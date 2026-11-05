from __future__ import annotations

import ipaddress
import re
import socket
from pathlib import Path
from urllib.parse import urlsplit

from app.core.config import settings

SECRET_PATTERNS = [
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"ghp_[A-Za-z0-9]{36}"),
    re.compile(r"-----BEGIN (RSA|EC|OPENSSH) PRIVATE KEY-----"),
]

IGNORED_DIRS = {
    ".git",
    ".svn",
    ".hg",
    "node_modules",
    "vendor",
    "third_party",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "target",
    "build",
    "dist",
    "out",
    "bin",
    "obj",
    ".idea",
    ".vscode",
    ".gradle",
    "coverage",
    ".next",
    ".nuxt",
}

IGNORED_SUFFIXES = {
    ".min.js",
    ".map",
    ".lock",
    ".class",
    ".jar",
    ".war",
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".ico",
    ".pdf",
    ".zip",
    ".tar",
    ".gz",
    ".pem",
    ".key",
    ".p12",
    ".jks",
}

IGNORED_FILENAMES = {
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "poetry.lock",
    "uv.lock",
}


class PathEscapeError(ValueError):
    pass


def resolve_within(root: Path, relative: str | Path) -> Path:
    """Resolve *relative* under *root* and reject any escape."""
    root = root.expanduser().resolve()
    raw = str(relative)
    if "\x00" in raw:
        raise PathEscapeError("path contains a null byte")

    candidate = (root / raw).expanduser().resolve()
    if candidate != root and root not in candidate.parents:
        raise PathEscapeError(f"path escapes workspace root: {relative}")
    return candidate


def validate_workspace_path(path: str | Path, roots: list[Path]) -> Path:
    candidate = Path(path).expanduser().resolve(strict=True)
    if not candidate.is_dir():
        raise ValueError("workspace path is not a directory")
    for root in roots:
        root = root.expanduser().resolve()
        if candidate == root or root in candidate.parents:
            return candidate
    raise PathEscapeError(
        f"workspace path is outside allowed roots: {candidate}"
    )


def validate_git_url(value: str) -> str:
    raw = (value or "").strip()
    if not raw:
        raise ValueError("git url must not be blank")

    parts = urlsplit(raw)
    if parts.scheme.lower() != "https":
        raise ValueError("only https git urls are supported")
    if parts.username or parts.password:
        raise ValueError("git url must not contain credentials")
    if parts.query or parts.fragment:
        raise ValueError("git url must not contain query or fragment")
    if not parts.hostname:
        raise ValueError("git url must contain a host")
    if parts.port not in (None, 443):
        raise ValueError("git url must use port 443")
    if not parts.path or parts.path == "/":
        raise ValueError("git url must contain a repository path")

    host = parts.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        raise ValueError("git url must reference a public host")

    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None and (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_unspecified
    ):
        raise ValueError("git url must reference a public host")

    return raw


def assert_public_clone_host(
    url: str,
    *,
    resolve_hosts: bool = True,
    private_allowlist: set[str] | frozenset[str] = frozenset(),
) -> None:
    """Second clone-target gate: the host must resolve to public addresses.

    validate_git_url is purely lexical; this check resolves the hostname and
    fails closed on resolution errors. IP literals are classified directly.
    Operators behind fake-IP proxies (every name resolves into 198.18.0.0/15)
    can set clone_resolve_hosts=false — the lexical gate still applies — and
    internal git servers can be named in clone_private_host_allowlist.
    """
    host = (urlsplit(url).hostname or "").rstrip(".")
    if not host:
        return
    allowlist = {item.strip().lower().rstrip(".") for item in private_allowlist if item.strip()}
    if host in allowlist:
        return
    try:
        literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None = (
            ipaddress.ip_address(host)
        )
    except ValueError:
        literal = None
    if literal is not None:
        candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [literal]
    elif not resolve_hosts:
        return
    else:
        try:
            infos = socket.getaddrinfo(host, None)
            candidates = list(
                dict.fromkeys(ipaddress.ip_address(info[4][0]) for info in infos)
            )
        except (OSError, ValueError) as exc:
            raise ValueError(
                f"clone host could not be resolved: {host}"
            ) from exc
    for ip in candidates:
        if (
            ip.is_loopback
            or ip.is_private
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise ValueError(
                f"clone host resolves to a non-public address ({ip}): {host}"
            )


def is_binary_bytes(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def contains_secret(text: str) -> bool:
    sample = text[:65536]
    return any(pattern.search(sample) for pattern in SECRET_PATTERNS)


def redact_secrets(text: str) -> str:
    """Mask credential-looking spans so tool output can enter the LLM context."""
    for pattern in SECRET_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    return text


SENSITIVE_PATH_PARTS = {".git", ".svn", ".hg"}


def is_sensitive_relative_path(relative: str) -> bool:
    """True for VCS metadata and dot-env files the product keeps off-limits.

    Single source of truth shared by the HTTP file API, the agent read tools
    and the patch writer (audit finding: the agent tools bypassed the policy
    that file_service enforced). Comparison is case-insensitive with trailing
    dots/spaces stripped, matching Windows/macOS path semantics.
    """
    parts = [part.rstrip(". ").lower() for part in re.split(r"[\\/]", relative)]
    if any(part in SENSITIVE_PATH_PARTS for part in parts):
        return True
    if parts[-2:] == [".codehive", "trusted"]:
        # 执行配置信任标记：模型/文件 API 不得读写，否则可以自我授权。
        return True
    return bool(parts) and parts[-1].startswith(".env")


def is_repo_exec_config_trusted(root: str | Path) -> bool:
    """信任门（审计发现 7/8/9）：全局 allow，或该工作区已有信任标记文件。

    标记文件 `<root>/.codehive/TRUSTED` 由"信任此仓库执行配置"端点创建/删除，
    文件 API、agent 工具与模型 diff 都被禁止改写它。
    """
    if settings.workspace_exec_config_allows_repo:
        return True
    return (Path(root) / ".codehive" / "TRUSTED").is_file()


def should_ignore_path(name: str, suffix: str = "", is_dir: bool = False) -> bool:
    parts = re.split(r"[\\/]", name)
    if any(part in IGNORED_DIRS for part in parts):
        return True
    if is_dir:
        return False
    filename = parts[-1] if parts else name
    if filename in IGNORED_FILENAMES or filename.startswith(".env"):
        return True
    if suffix:
        return suffix in IGNORED_SUFFIXES
    return any(filename.endswith(item) for item in IGNORED_SUFFIXES)


def truncate_text(value: str, limit: int = 65536) -> tuple[str, bool]:
    if len(value) <= limit:
        return value, False
    return value[:limit], True


def mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}...{value[-4:]}"
