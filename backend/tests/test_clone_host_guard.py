from __future__ import annotations

import ipaddress
import socket

import pytest

from app.core.security import assert_public_clone_host, validate_git_url


def _resolve_to(monkeypatch: pytest.MonkeyPatch, *ips: str) -> None:
    addresses = [ipaddress.ip_address(ip) for ip in ips]

    def fake_getaddrinfo(host, port, *args, **kwargs):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (str(addr), 0))
            for addr in addresses
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)


def test_rejects_private_ip_literal() -> None:
    with pytest.raises(ValueError, match="non-public"):
        assert_public_clone_host("https://10.0.0.5/repo.git", resolve_hosts=False)


def test_rejects_link_local_metadata_literal() -> None:
    with pytest.raises(ValueError, match="non-public"):
        assert_public_clone_host(
            "https://169.254.169.254/repo.git", resolve_hosts=False
        )


def test_rejects_loopback_literal() -> None:
    with pytest.raises(ValueError, match="non-public"):
        assert_public_clone_host("https://127.0.0.1/repo.git", resolve_hosts=False)


def test_allows_public_ip_literal() -> None:
    assert_public_clone_host("https://140.82.112.3/repo.git", resolve_hosts=False)


def test_hostname_resolving_private_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolve_to(monkeypatch, "192.168.1.10")
    with pytest.raises(ValueError, match="non-public"):
        assert_public_clone_host("https://intranet.example/repo.git")


def test_hostname_resolving_public_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolve_to(monkeypatch, "140.82.112.3")
    assert_public_clone_host("https://github.example/repo.git")


def test_allowlisted_private_host_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolve_to(monkeypatch, "10.0.0.20")
    assert_public_clone_host(
        "https://git.internal/repo.git",
        private_allowlist={"git.internal"},
    )


def test_resolution_failure_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_getaddrinfo(*args, **kwargs):
        raise socket.gaierror(11001, "getaddrinfo failed")

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ValueError, match="could not be resolved"):
        assert_public_clone_host("https://nope.example/repo.git")


def test_decimal_ip_spelling_rejected_via_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """'2130706433' 不是可解析的 IP 字面量；解析后落到环回（glibc）或解析失败（Windows）都必须拒绝。"""
    _resolve_to(monkeypatch, "127.0.0.1")
    with pytest.raises(ValueError):
        assert_public_clone_host("https://2130706433/repo.git")


def test_resolve_disabled_skips_hostname_check(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_getaddrinfo(*args, **kwargs):
        raise AssertionError("resolution must not run when disabled")

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    assert_public_clone_host("https://anything.example/repo.git", resolve_hosts=False)


@pytest.mark.asyncio(loop_scope="session")
async def test_service_wiring_rejects_private_clone(db_session, monkeypatch) -> None:
    """create_clone 在 clone 之前调用宿主检查（接线测试）。"""
    from app.core.config import settings
    from app.core.errors import AppError
    from app.schemas.workspace import WorkspaceCloneCreate
    from app.services import workspace_service

    async def fake_clone(url, destination, branch=None):  # pragma: no cover
        raise AssertionError("clone must not run when the host check fails")

    monkeypatch.setattr(workspace_service.git_service, "clone_repo", fake_clone)
    monkeypatch.setattr(settings, "clone_resolve_hosts", True)

    def fake_getaddrinfo(*args, **kwargs):
        return [(socket.AF_INET, None, None, "", ("10.9.9.9", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

    payload = WorkspaceCloneCreate(git_url="https://intranet.example/repo.git")
    with pytest.raises(AppError) as excinfo:
        await workspace_service.create_clone(db_session, payload)
    assert excinfo.value.code == "clone_host_forbidden"


def test_workspace_clone_create_payload_still_lexical() -> None:
    from pydantic import ValidationError

    from app.schemas.workspace import WorkspaceCloneCreate

    with pytest.raises(ValidationError):
        WorkspaceCloneCreate(git_url="https://127.0.0.1./repo.git")


def test_validate_git_url_trailing_dot_private_rejected() -> None:
    with pytest.raises(ValueError):
        validate_git_url("https://sub.local./repo")
