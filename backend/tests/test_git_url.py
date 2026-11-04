from __future__ import annotations

import pytest

from app.core.security import validate_git_url


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/psf/requests",
        "https://gitee.com/mirrors/Spring-Boot.git",
        "https://github.com/owner/repo.git",
    ],
)
def test_accepts_public_https(url: str) -> None:
    assert validate_git_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/psf/requests",
        "git@github.com:psf/requests.git",
        "https://user:token@github.com/owner/repo",
        "https://localhost/repo",
        "https://127.0.0.1/repo",
        # 审计发现 6：尾点写法此前能绕过 IP 字面量检查（词法层修复）。
        "https://127.0.0.1./repo",
        "https://localhost./repo",
        "https://192.168.1.10/repo",
        "https://github.com:8443/owner/repo",
        "https://github.com/owner/repo?token=abc",
    ],
)
def test_rejects_unsafe_urls(url: str) -> None:
    with pytest.raises(ValueError):
        validate_git_url(url)
