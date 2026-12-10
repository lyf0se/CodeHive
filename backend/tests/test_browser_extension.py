"""内置无头浏览器扩展（BrowserExtension）、安全静态预览端点与软门禁联动测试。"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.agent.agent import AgentRuntime
from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.builtin.browser_ext import BrowserExtension
from app.agent.extensions.builtin.loop_guard_ext import LoopGuardExtension
from app.agent.extensions.runner import ExtensionRunner
from app.agent.tools.base import ToolDefinition, ToolExecutionResult, ToolRegistry
from app.agent.tools.browser import reset_browser_manager, resolve_browser_target
from app.ai.types import AgentMessage, ToolCallBlock
from app.core.db import get_db
from app.main import app
from tests.test_agent_m2_extensions import _ScriptedProvider


def test_resolve_browser_target_security_boundaries(tmp_path: Path) -> None:
    """校验本地路径、路径逃逸、敏感文件、未信任回环拦截与外网访问控制。"""
    (tmp_path / "index.html").write_text("<h1>Hello</h1>", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")

    # 1. 工作区内 HTML 允许打开
    url, kind = resolve_browser_target(
        "index.html",
        workspace_root=tmp_path,
        trusted=False,
        allow_external=False,
    )
    assert kind == "local_file"
    assert url.startswith("file://")
    assert url.endswith("/index.html")

    # 2. 路径穿越与敏感文件均拒绝
    with pytest.raises(ValueError, match="escapes workspace root"):
        resolve_browser_target("../outside.html", workspace_root=tmp_path, trusted=True)

    with pytest.raises(ValueError, match="sensitive path"):
        resolve_browser_target(".env", workspace_root=tmp_path, trusted=True)

    with pytest.raises(ValueError, match="disallowed URL scheme"):
        resolve_browser_target("javascript:alert(1)", workspace_root=tmp_path, trusted=True)

    # 3. 未信任工作区禁止访问宿主机回环服务
    with pytest.raises(ValueError, match="未信任工作区"):
        resolve_browser_target("http://127.0.0.1:5173", workspace_root=tmp_path, trusted=False)

    # 4. 受信任工作区允许访问回环服务，但默认拦截外网 URL
    loop_url, loop_kind = resolve_browser_target(
        "http://127.0.0.1:5173/app",
        workspace_root=tmp_path,
        trusted=True,
        allow_external=False,
    )
    assert loop_kind == "url"
    assert loop_url == "http://127.0.0.1:5173/app"

    with pytest.raises(ValueError, match="外部网络"):
        resolve_browser_target(
            "https://example.com",
            workspace_root=tmp_path,
            trusted=True,
            allow_external=False,
        )

    ext_url, ext_kind = resolve_browser_target(
        "https://example.com",
        workspace_root=tmp_path,
        trusted=True,
        allow_external=True,
    )
    assert ext_kind == "url"
    assert ext_url == "https://example.com"


@pytest.mark.asyncio
async def test_workspace_static_preview_endpoint_and_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 /api/workspaces/{wid}/preview/{path} 正常服务 HTML 且拦截越界与敏感文件。"""
    workspace = SimpleNamespace(id=uuid.uuid4(), name="preview-ws", root_path=str(tmp_path))
    html_text = "<!doctype html><html><body><h1>Hi</h1></body></html>"
    (tmp_path / "index.html").write_text(html_text, encoding="utf-8")
    (tmp_path / ".env").write_text("API_KEY=secret\n", encoding="utf-8")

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
            ok_resp = await client.get(f"/api/workspaces/{workspace.id}/preview/index.html")
            assert ok_resp.status_code == 200
            assert ok_resp.text == html_text
            assert ok_resp.headers["content-type"].startswith("text/html")
            assert ok_resp.headers["cache-control"] == "no-store"

            env_resp = await client.get(f"/api/workspaces/{workspace.id}/preview/.env")
            assert env_resp.status_code == 403

            esc_resp = await client.get(
                f"/api/workspaces/{workspace.id}/preview/%2e%2e/outside.html"
            )
            assert esc_resp.status_code == 400
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.mark.asyncio
async def test_loop_guard_recognizes_browser_verification(tmp_path: Path) -> None:
    """browser_* 工具零报错通过后不触发 soft_verify_gate；存在错误时仍触发软门禁。"""

    async def _ok_write(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True})

    async def _shot_clean(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True, "error_count": 0, "page_error_count": 0})

    async def _shot_dirty(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True, "error_count": 1, "page_error_count": 1})

    # 1. 浏览器零报错验证 -> 2 轮即结束，无软门禁续轮
    reg1 = ToolRegistry(
        [
            ToolDefinition("write_file", "write", {"type": "object"}, _ok_write, read_only=False),
            ToolDefinition(
                "browser_screenshot", "shot", {"type": "object"}, _shot_clean, read_only=True
            ),
        ]
    )
    p1 = _ScriptedProvider(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="w1",
                        name="write_file",
                        arguments={"path": "index.html", "content": "<h1>ok</h1>"},
                    ),
                    ToolCallBlock(id="b1", name="browser_screenshot", arguments={}),
                ]
            ),
            AgentMessage.assistant(text="页面已实测无误。"),
        ]
    )
    rt1 = AgentRuntime(
        workspace_root=tmp_path,
        provider=p1,
        registry=reg1,
        extensions=[LoopGuardExtension()],
        conversation_id="conv-browser-clean",
    )
    _ = [ev async for ev in rt1.prompt("写页面", approval_mode="auto")]
    assert len(p1.seen_messages) == 2

    # 2. 浏览器捕获到 error_count=1 -> 仍触发 soft_verify_gate
    reg2 = ToolRegistry(
        [
            ToolDefinition("write_file", "write", {"type": "object"}, _ok_write, read_only=False),
            ToolDefinition(
                "browser_screenshot", "shot", {"type": "object"}, _shot_dirty, read_only=True
            ),
        ]
    )
    p2 = _ScriptedProvider(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="w2",
                        name="write_file",
                        arguments={"path": "index.html", "content": "<script>oops()</script>"},
                    ),
                    ToolCallBlock(id="b2", name="browser_screenshot", arguments={}),
                ]
            ),
            AgentMessage.assistant(text="完成。"),
            AgentMessage.assistant(text="已补充说明。"),
        ]
    )
    rt2 = AgentRuntime(
        workspace_root=tmp_path,
        provider=p2,
        registry=reg2,
        extensions=[LoopGuardExtension()],
        conversation_id="conv-browser-err",
    )
    _ = [ev async for ev in rt2.prompt("写有报错页面", approval_mode="auto")]
    all_seen = "\n".join(m.content for batch in p2.seen_messages for m in batch)
    assert "交付前验证提醒" in all_seen


@pytest.mark.asyncio
async def test_browser_extension_end_to_end_real_headless_chromium(tmp_path: Path) -> None:
    """使用真实无头 Chrome/Edge 实测 open/screenshot/interact/eval/console/resize/close 全闭环。"""
    html = """<!doctype html>
<html>
<head><meta charset="utf-8"><title>Browser E2E</title></head>
<body style="margin:0;background:#f4f7f2;">
  <button id="btn" style="padding:12px 20px;font-size:16px;">点我</button>
  <span id="status">init</span>
  <canvas id="cv" width="240" height="120"></canvas>
  <script>
    console.log("BOOT_OK");
    const cv = document.getElementById("cv");
    const ctx = cv.getContext("2d");
    ctx.fillStyle = "#48a868";
    ctx.fillRect(10, 10, 100, 60);
    document.getElementById("btn").addEventListener("click", () => {
      document.getElementById("status").textContent = "clicked";
      console.log("BTN_CLICKED");
    });
  </script>
</body>
</html>
"""
    (tmp_path / "demo.html").write_text(html, encoding="utf-8")

    reg = ToolRegistry()
    ExtensionRunner(reg, [BrowserExtension()])
    ctx = ExtensionContext(
        workspace_root=tmp_path,
        conversation_id="conv-browser-e2e",
        state={"supports_vision": True},
    )

    try:
        # 1. browser_open
        open_res = await reg.get("browser_open").execute({"target": "demo.html"}, ctx)  # type: ignore[union-attr]
        assert not open_res.is_error
        open_data = json.loads(open_res.content)
        assert open_data["ok"] is True
        assert open_data["title"] == "Browser E2E"
        assert open_data["error_count"] == 0

        # 2. browser_screenshot（支持多模态 ImageBlock 回传）
        shot_res = await reg.get("browser_screenshot").execute({}, ctx)  # type: ignore[union-attr]
        assert not shot_res.is_error
        assert len(shot_res.images) == 1
        assert shot_res.images[0].mime_type == "image/png"
        assert len(shot_res.images[0].data) > 100

        # 非视觉模型降级测试
        non_vision_ctx = ExtensionContext(
            workspace_root=tmp_path,
            conversation_id="conv-browser-e2e",
            state={"supports_vision": False},
        )
        no_img_res = await reg.get("browser_screenshot").execute(  # type: ignore[union-attr]
            {"region": {"x": 0, "y": 0, "width": 200, "height": 120}},
            non_vision_ctx,
        )
        assert not no_img_res.is_error
        assert len(no_img_res.images) == 0
        assert json.loads(no_img_res.content)["image_omitted"] is True

        # 3. browser_interact + browser_eval
        click_res = await reg.get("browser_interact").execute(  # type: ignore[union-attr]
            {"action": "click", "selector": "#btn"},
            ctx,
        )
        assert not click_res.is_error
        eval_res = await reg.get("browser_eval").execute(  # type: ignore[union-attr]
            {"script": "document.getElementById('status').textContent"},
            ctx,
        )
        assert not eval_res.is_error
        assert json.loads(eval_res.content)["result"] == "clicked"

        # 4. browser_console
        con_res = await reg.get("browser_console").execute({}, ctx)  # type: ignore[union-attr]
        con_data = json.loads(con_res.content)
        assert con_data["error_count"] == 0
        texts = [item["text"] for item in con_data["console_logs"]]
        assert "BOOT_OK" in texts and "BTN_CLICKED" in texts

        # 5. browser_resize(mobile)
        res_res = await reg.get("browser_resize").execute({"preset": "mobile"}, ctx)  # type: ignore[union-attr]
        assert json.loads(res_res.content)["viewport"] == {"width": 390, "height": 844}
        w_eval = await reg.get("browser_eval").execute({"script": "window.innerWidth"}, ctx)  # type: ignore[union-attr]
        assert json.loads(w_eval.content)["result"] == 390

        # 6. browser_close
        close_res = await reg.get("browser_close").execute({}, ctx)  # type: ignore[union-attr]
        assert json.loads(close_res.content)["closed"] is True
    finally:
        await reset_browser_manager()


@pytest.mark.asyncio
async def test_preview_token_query_and_stream_disconnect_retry_patterns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 /preview/ 路由支持 ?token= 鉴权，且流式断连异常文案被判定为可自动重试。"""
    from app.ai.stream import is_retryable_provider_error
    from app.core.config import settings

    workspace = SimpleNamespace(id=uuid.uuid4(), name="token-ws", root_path=str(tmp_path))
    (tmp_path / "hello.html").write_text("<h1>Token OK</h1>", encoding="utf-8")

    async def _override_db():
        yield None

    async def _fake_get_workspace(_db, _workspace_id):
        return workspace

    app.dependency_overrides[get_db] = _override_db
    monkeypatch.setattr("app.api.files.workspace_service.get_workspace", _fake_get_workspace)
    monkeypatch.setattr(settings, "api_token", "preview-secret-tok")

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            no_tok = await client.get(f"/api/workspaces/{workspace.id}/preview/hello.html")
            assert no_tok.status_code == 401

            with_tok = await client.get(
                f"/api/workspaces/{workspace.id}/preview/hello.html",
                params={"token": "preview-secret-tok"},
            )
            assert with_tok.status_code == 200
            assert with_tok.text == "<h1>Token OK</h1>"
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert is_retryable_provider_error("httpx.RemoteProtocolError: incomplete chunked read")
    assert is_retryable_provider_error("peer closed connection without sending complete message")
    assert is_retryable_provider_error("ReadError: unexpected EOF while reading")
