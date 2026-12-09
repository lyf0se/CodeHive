"""工作区文件树图片展示与原始图片/SVG 安全预览接口测试。"""

from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.core.config import settings
from app.core.db import get_db
from app.main import app
from app.services import file_service

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _fake_workspace(root: Path) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        name="test",
        root_path=str(root),
    )


async def test_build_tree_includes_previewable_images_and_still_ignores_sensitive_files(
    tmp_path: Path,
) -> None:
    workspace = _fake_workspace(tmp_path)
    (tmp_path / "gamepad-bicycle-pelican.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>',
        encoding="utf-8",
    )
    (tmp_path / "preview.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (tmp_path / "app.exe").write_bytes(b"MZ")
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_text("", encoding="utf-8")

    tree = await file_service.build_tree(workspace)  # type: ignore[arg-type]
    names = {child.name for child in (tree.children or [])}
    assert "gamepad-bicycle-pelican.svg" in names
    assert "preview.png" in names
    assert ".env" not in names
    assert "app.exe" not in names
    assert ".git" not in names


async def test_raw_image_endpoint_serves_svg_png_security_headers_and_token_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _fake_workspace(tmp_path)
    png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    svg_text = '<svg xmlns="http://www.w3.org/2000/svg"><circle cx="5" cy="5" r="4"/></svg>'
    (tmp_path / "preview.png").write_bytes(png_bytes)
    (tmp_path / "icon.svg").write_text(svg_text, encoding="utf-8")
    (tmp_path / "main.py").write_text("print('ok')\n", encoding="utf-8")

    async def _override_db():
        yield None

    async def _fake_get_workspace(_db, _workspace_id):
        return workspace

    app.dependency_overrides[get_db] = _override_db
    monkeypatch.setattr("app.api.files.workspace_service.get_workspace", _fake_get_workspace)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            # 1. PNG 预览返回原字节、image/png 与安全响应头
            png_resp = await client.get(
                f"/api/workspaces/{workspace.id}/file/raw",
                params={"path": "preview.png"},
            )
            assert png_resp.status_code == 200
            assert png_resp.content == png_bytes
            assert png_resp.headers["content-type"].startswith("image/png")
            assert png_resp.headers["x-content-type-options"] == "nosniff"
            assert png_resp.headers["cache-control"] == "no-store"

            # 2. SVG 预览额外携带 Content-Security-Policy: sandbox 阻止直接打开时脚本执行
            svg_resp = await client.get(
                f"/api/workspaces/{workspace.id}/file/raw",
                params={"path": "icon.svg"},
            )
            assert svg_resp.status_code == 200
            assert svg_resp.text == svg_text
            assert svg_resp.headers["content-type"].startswith("image/svg+xml")
            assert svg_resp.headers["content-security-policy"] == "sandbox"

            # 3. 不存在的图片返回 404，非图片扩展名与路径逃逸返回 400
            missing = await client.get(
                f"/api/workspaces/{workspace.id}/file/raw",
                params={"path": "missing.png"},
            )
            assert missing.status_code == 404

            non_img = await client.get(
                f"/api/workspaces/{workspace.id}/file/raw",
                params={"path": "main.py"},
            )
            assert non_img.status_code == 400
            assert non_img.json()["error"]["code"] == "unsupported_preview_type"

            escape = await client.get(
                f"/api/workspaces/{workspace.id}/file/raw",
                params={"path": "../outside.png"},
            )
            assert escape.status_code == 400
            assert escape.json()["error"]["code"] == "path_escape"

            # 4. 开启 API_TOKEN 后支持通过 ?token= 查询参数加载（供 <img> 标签直接访问）
            monkeypatch.setattr(settings, "api_token", "secret-img-token")
            unauth = await client.get(
                f"/api/workspaces/{workspace.id}/file/raw",
                params={"path": "preview.png"},
            )
            assert unauth.status_code == 401

            authed = await client.get(
                f"/api/workspaces/{workspace.id}/file/raw",
                params={"path": "preview.png", "token": "secret-img-token"},
            )
            assert authed.status_code == 200
            assert authed.content == png_bytes
    finally:
        app.dependency_overrides.pop(get_db, None)
