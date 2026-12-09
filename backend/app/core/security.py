from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import re
import socket
import stat
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from app.ai.http import redact_url_credentials
from app.core.config import settings

SECRET_PATTERNS = [
    # PEM / PKCS#8 / RSA / EC / OPENSSH 私钥整块（含 Base64 正文与 END 尾行；截断尾部亦覆盖）
    re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)"
    ),
    # 先匹配带 Secret / SessionToken 的完整 AWS 凭据串，再兜底裸 Access Key ID
    re.compile(r"""\b(?:AKIA|ASIA)[0-9A-Z]{16}:[^\s"';,]+"""),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bABSK[A-Za-z0-9+/=_-]{16,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\bya29\.[0-9A-Za-z._-]{16,}"),
    re.compile(r"\b(?:gh[opsu]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    # 覆盖 OpenAI (sk-proj-/sk-svcacct-)、Anthropic (sk-ant-)、OpenRouter (sk-or-v1-) 等密钥
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\b"),
    # JSON / Python dict 引号形态与普通请求头形态（顺序在先避免吞掉同对象后续字段）
    re.compile(
        r"""(?i)["'](?:authorization|proxy-authorization)["']\s*[:=]\s*["'][^"'\r\n]*["']"""
    ),
    re.compile(
        r"""(?i)\b(?:authorization|proxy-authorization)\s*[:=]\s*(?:(?:bearer|basic|token)\s+)?[^\r\n,;\"']+"""
    ),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{12,}", re.IGNORECASE),
    re.compile(
        r"""(?i)["'](?:x-api-key|x-api-token|x-auth-token|x-amz-security-token|api-key|set-cookie|cookie)["']\s*[:=]\s*["'][^"'\r\n]*["']"""
    ),
    re.compile(
        r"""(?i)\b(?:x-api-key|x-api-token|x-auth-token|x-amz-security-token|api-key|set-cookie|cookie)\s*[:=]\s*[^\r\n]+"""
    ),
]

_GROUP_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # URL Query 敏感参数（保留参数名仅脱敏参数值）
    (
        re.compile(
            r"(?i)([?&](?:token|access_token|refresh_token|id_token|code|api_key|apikey|key|secret|password)=)[^&\s#\"'<>]+"
        ),
        r"\1[REDACTED]",
    ),
)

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


def is_link(path: Path) -> bool:
    """识别 symlink 与 Windows junction（后者 ``is_symlink()`` 为 False）。

    全项目唯一实现：技能/提示词/指令/包/项目设置五处曾各自复制同一份逻辑。
    """
    if path.is_symlink():
        return True
    if os.name == "nt":
        try:
            return bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        except (OSError, AttributeError):
            return False
    return False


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
    raise PathEscapeError(f"workspace path is outside allowed roots: {candidate}")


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
        literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [literal]
    elif not resolve_hosts:
        return
    else:
        try:
            infos = socket.getaddrinfo(host, None)
            candidates = list(dict.fromkeys(ipaddress.ip_address(info[4][0]) for info in infos))
        except (OSError, ValueError) as exc:
            raise ValueError(f"clone host could not be resolved: {host}") from exc
    for ip in candidates:
        if (
            ip.is_loopback
            or ip.is_private
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise ValueError(f"clone host resolves to a non-public address ({ip}): {host}")


def is_binary_bytes(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def _path_prefix_pattern(raw_path: Path) -> re.Pattern[str] | None:
    """构造同时匹配正反斜杠（Windows 下大小写不敏感）的宿主机路径前缀正则。"""
    text = str(raw_path.resolve()).rstrip("\\/")
    if not text or text in {"/", "\\"}:
        return None
    parts = [re.escape(part) for part in re.split(r"[\\/]+", text) if part]
    if not parts:
        return None
    # Windows 盘符开头（如 D:\...）或 POSIX 根路径（/...）
    if text.startswith(("/", "\\")):
        pattern_str = r"[\\/]+" + r"[\\/]+".join(parts)
    else:
        pattern_str = r"[\\/]+".join(parts)
    flags = re.IGNORECASE if os.name == "nt" else 0
    return re.compile(pattern_str, flags)


def sanitize_host_paths(text: str) -> str:
    """将文本中的项目根目录与用户主目录路径替换为 ``<APP_ROOT>`` / ``<HOME>``。"""
    result = str(text)
    app_root = Path(__file__).resolve().parents[3]
    home_dir = Path.home()
    for target_path, placeholder in ((app_root, "<APP_ROOT>"), (home_dir, "<HOME>")):
        try:
            pattern = _path_prefix_pattern(target_path)
        except Exception:
            pattern = None
        if pattern is not None:
            result = pattern.sub(placeholder, result)
    return result


def redact_secrets(text: str) -> str:
    """Mask credential-looking spans so tool output can enter the LLM context."""
    for pattern in SECRET_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    for pattern, replacement in _GROUP_REDACT_PATTERNS:
        text = pattern.sub(replacement, text)
    # 代理/URL 账密常出现在命令输出与异常文案中，必须与 token 一并脱敏；
    # 统一复用 http.redact_url_credentials，避免各模块维护多份正则。
    return redact_url_credentials(text)


SENSITIVE_PATH_PARTS = {".git", ".svn", ".hg"}


def _normalized_parts(relative: str) -> list[str]:
    """按 Windows/APFS 语义拆分路径并归一化大小写与尾随点/空格。"""
    return [part.rstrip(". ").lower() for part in re.split(r"[\\/]", relative)]


def is_sensitive_relative_path(relative: str) -> bool:
    """True for VCS metadata and dot-env files the product keeps off-limits.

    Single source of truth shared by the HTTP file API, the agent read tools
    and the patch writer (audit finding: the agent tools bypassed the policy
    that file_service enforced). Comparison is case-insensitive with trailing
    dots/spaces stripped, matching Windows/macOS path semantics.
    """
    parts = _normalized_parts(relative)
    if any(part in SENSITIVE_PATH_PARTS for part in parts):
        return True
    if parts[-2:] == [".codehive", "trusted"]:
        # 执行配置信任标记：模型/文件 API 不得读写，否则可以自我授权。
        return True
    return bool(parts) and parts[-1].startswith(".env")


def is_write_protected_relative_path(relative: str) -> bool:
    """写入侧策略：在敏感路径之外，agent 记忆文件同样不可由补丁改写。

    与 `app/kb/patch.py::_clean_path` 保持同一口径（unified diff 与
    `*** Begin Patch` 两条写入路径必须遵守同一套规则）。
    """
    if is_sensitive_relative_path(relative):
        return True
    return _normalized_parts(relative)[-2:] == [".codehive", "memory.md"]


_PROC_CREDENTIAL_PATH = re.compile(r"^/proc/(?:self|\d+)/(?:environ|cmdline)$")


def sensitive_read_target(token: str, workspace_root: str | Path) -> str | None:
    """判断单个命令行参数是否指向命令不可读取的敏感路径。

    返回命中的原始参数（用于错误消息）；不敏感或无法判定时返回 None。
    工作区内的路径复用统一敏感策略，工作区外只拦最明确的凭据文件与
    /proc 下的进程环境（避免误伤扫码/构建等正常命令）。
    """
    raw = token.strip()
    if not raw:
        return None
    cleaned = raw.strip("'\"").replace("\\", "/")
    if _PROC_CREDENTIAL_PATH.match(cleaned):
        return token
    try:
        root = Path(workspace_root).expanduser().resolve()
        candidate = Path(cleaned).expanduser()
        resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    try:
        relative = resolved.relative_to(root).as_posix()
    except ValueError:
        parts = _normalized_parts(resolved.as_posix())
        return token if parts and parts[-1].startswith(".env") else None
    return token if is_sensitive_relative_path(relative) else None


def find_sensitive_read_argument(argv: Iterable[str], workspace_root: str | Path) -> str | None:
    """扫描 argv 中的路径参数，返回第一个命中的敏感读取目标。"""
    for token in argv:
        candidate = token
        if candidate.startswith("-"):
            # `--flag=value` 形式取等号右侧；纯开关（-n、--color）跳过。
            if "=" not in candidate:
                continue
            candidate = candidate.split("=", 1)[1]
        hit = sensitive_read_target(candidate, workspace_root)
        if hit is not None:
            return hit
    return None


TRUST_MARKER_VERSION = "v1"
TRUST_KEY_FILENAME = "trust.key"


def _trust_key_path() -> Path:
    """签名密钥位置：默认与 clone 根同级（`~/.codehive/trust.key`）。"""
    return Path(settings.clone_root).expanduser().parent / TRUST_KEY_FILENAME


@lru_cache(maxsize=8)
def _load_trust_key(key_path: str) -> bytes:
    """读取（或首次生成）本机信任签名密钥。

    密钥不属于仓库内容，克隆来的工作区无法读取它，因此无法自签信任标记。
    """
    path = Path(key_path)
    try:
        data = path.read_bytes().strip()
        if data:
            return data
    except OSError:
        pass
    key = os.urandom(32)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(key)
        os.chmod(path, 0o600)
    except OSError:
        # 只读文件系统等场景退化为进程内密钥：本次运行仍可用，重启需重新信任。
        return key
    return key


def _trust_signature(root: Path, key: bytes) -> str:
    payload = f"{TRUST_MARKER_VERSION}:{root}".encode("utf-8")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def trust_marker_content(root: str | Path) -> str:
    """生成绑定工作区绝对路径的签名标记内容。

    只有本机密钥持有者（即操作员）能为某个根目录生成合法签名。
    """
    resolved = Path(root).expanduser().resolve()
    key = _load_trust_key(str(_trust_key_path()))
    return f"{TRUST_MARKER_VERSION}:{_trust_signature(resolved, key)}\n"


def is_repo_exec_config_trusted(root: str | Path) -> bool:
    """信任门（审计发现 7/8/9）：全局 allow，或该工作区持有合法签名标记。

    标记文件 `<root>/.codehive/TRUSTED` 由"信任此仓库执行配置"端点创建/删除，
    文件 API、agent 工具与模型 diff 都被禁止改写它。仅判断"文件存在"不足以
    区分操作员确认与仓库自带内容，故要求内容是对该根目录的 HMAC 签名：
    克隆进来的仓库即使自带 `TRUSTED` 也无法通过校验（fail-closed）。
    """
    if settings.workspace_exec_config_allows_repo:
        return True
    marker = Path(root) / ".codehive" / "TRUSTED"
    try:
        content = marker.read_text(encoding="utf-8").strip()
        expected = trust_marker_content(root).strip()
    except (OSError, UnicodeDecodeError):
        return False
    return hmac.compare_digest(content, expected)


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
