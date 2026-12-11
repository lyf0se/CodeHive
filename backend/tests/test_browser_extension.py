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
        # 1. browser_open（默认自动附带首屏截图）
        open_res = await reg.get("browser_open").execute({"target": "demo.html"}, ctx)  # type: ignore[union-attr]
        assert not open_res.is_error
        open_data = json.loads(open_res.content)
        assert open_data["ok"] is True
        assert open_data["title"] == "Browser E2E"
        assert open_data["error_count"] == 0
        assert open_data["screenshot_attached"] is True
        assert len(open_res.images) == 1
        assert open_res.images[0].mime_type == "image/png"

        # 显式传 screenshot=False 不附带截图
        open_no_shot = await reg.get("browser_open").execute(  # type: ignore[union-attr]
            {"target": "demo.html", "screenshot": False},
            ctx,
        )
        assert not open_no_shot.is_error
        assert "screenshot_attached" not in json.loads(open_no_shot.content)
        assert len(open_no_shot.images) == 0

        # 非视觉模型下 browser_open 自动降级省略图片
        non_vision_ctx = ExtensionContext(
            workspace_root=tmp_path,
            conversation_id="conv-browser-e2e",
            state={"supports_vision": False},
        )
        open_non_vision = await reg.get("browser_open").execute(  # type: ignore[union-attr]
            {"target": "demo.html"},
            non_vision_ctx,
        )
        assert not open_non_vision.is_error
        assert len(open_non_vision.images) == 0
        assert json.loads(open_non_vision.content)["image_omitted"] is True

        # 2. browser_screenshot（支持多模态 ImageBlock 回传）
        shot_res = await reg.get("browser_screenshot").execute({}, ctx)  # type: ignore[union-attr]
        assert not shot_res.is_error
        assert len(shot_res.images) == 1
        assert shot_res.images[0].mime_type == "image/png"
        assert len(shot_res.images[0].data) > 100

        # 非视觉模型降级测试
        no_img_res = await reg.get("browser_screenshot").execute(  # type: ignore[union-attr]
            {"region": {"x": 0, "y": 0, "width": 200, "height": 120}},
            non_vision_ctx,
        )
        assert not no_img_res.is_error
        assert len(no_img_res.images) == 0
        assert json.loads(no_img_res.content)["image_omitted"] is True

        # 3. browser_interact(..., screenshot=True) + browser_eval
        click_res = await reg.get("browser_interact").execute(  # type: ignore[union-attr]
            {"action": "click", "selector": "#btn", "screenshot": True},
            ctx,
        )
        assert not click_res.is_error
        click_data = json.loads(click_res.content)
        assert click_data["screenshot_attached"] is True
        assert len(click_res.images) == 1
        assert click_res.images[0].mime_type == "image/png"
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

        # 5. browser_resize(mobile)（默认附带调整后截图与错误统计）
        res_res = await reg.get("browser_resize").execute({"preset": "mobile"}, ctx)  # type: ignore[union-attr]
        res_data = json.loads(res_res.content)
        assert res_data["viewport"] == {"width": 390, "height": 844}
        assert res_data["error_count"] == 0
        assert res_data["screenshot_attached"] is True
        assert len(res_res.images) == 1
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


@pytest.mark.asyncio
async def test_loop_guard_requires_interactive_verification_for_interactive_html(
    tmp_path: Path,
) -> None:
    """交互式 HTML 仅做静态打开/截图应触发交互验证提醒，完成 browser_interact 后不再触发，二次编辑需重验。"""

    async def _ok_write(args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        rel = str(args.get("path") or "index.html")
        content = str(args.get("content") or "")
        (tmp_path / rel).write_text(content, encoding="utf-8")
        return ToolExecutionResult.ok_json({"ok": True})

    async def _ok_edit(args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        rel = str(args.get("path") or "index.html")
        new_text = str(args.get("new_text") or "")
        if new_text:
            (tmp_path / rel).write_text(new_text, encoding="utf-8")
        return ToolExecutionResult.ok_json({"ok": True})

    async def _clean_browser(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True, "error_count": 0, "page_error_count": 0})

    def _make_registry() -> ToolRegistry:
        return ToolRegistry(
            [
                ToolDefinition(
                    "write_file", "write", {"type": "object"}, _ok_write, read_only=False
                ),
                ToolDefinition("edit_file", "edit", {"type": "object"}, _ok_edit, read_only=False),
                ToolDefinition(
                    "browser_open", "open", {"type": "object"}, _clean_browser, read_only=True
                ),
                ToolDefinition(
                    "browser_screenshot",
                    "shot",
                    {"type": "object"},
                    _clean_browser,
                    read_only=True,
                ),
                ToolDefinition(
                    "browser_interact",
                    "interact",
                    {"type": "object"},
                    _clean_browser,
                    read_only=True,
                ),
            ]
        )

    interactive_html = "<canvas id='gl'></canvas><button id='btn'>切色</button>"

    # 场景 A：仅 browser_open + browser_screenshot，未调用 browser_interact -> 触发交付前交互验证提醒
    p_a = _ScriptedProvider(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="wa",
                        name="write_file",
                        arguments={"path": "index.html", "content": interactive_html},
                    ),
                    ToolCallBlock(id="oa", name="browser_open", arguments={"target": "index.html"}),
                    ToolCallBlock(id="sa", name="browser_screenshot", arguments={}),
                ]
            ),
            AgentMessage.assistant(text="完成。"),
            AgentMessage.assistant(text="已补充交互验证。"),
        ]
    )
    rt_a = AgentRuntime(
        workspace_root=tmp_path,
        provider=p_a,
        registry=_make_registry(),
        extensions=[LoopGuardExtension()],
        conversation_id="conv-interactive-a",
    )
    _ = [ev async for ev in rt_a.prompt("生成可交互页面", approval_mode="auto")]
    seen_a = "\n".join(m.content for batch in p_a.seen_messages for m in batch)
    assert "交付前交互验证提醒" in seen_a

    # 场景 B：调用 browser_open + browser_interact（零报错）-> 不触发软门禁，2 轮结束
    p_b = _ScriptedProvider(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="wb",
                        name="write_file",
                        arguments={"path": "index.html", "content": interactive_html},
                    ),
                    ToolCallBlock(id="ob", name="browser_open", arguments={"target": "index.html"}),
                    ToolCallBlock(
                        id="ib",
                        name="browser_interact",
                        arguments={"action": "click", "selector": "#btn", "screenshot": True},
                    ),
                ]
            ),
            AgentMessage.assistant(text="已实测交互无误。"),
        ]
    )
    rt_b = AgentRuntime(
        workspace_root=tmp_path,
        provider=p_b,
        registry=_make_registry(),
        extensions=[LoopGuardExtension()],
        conversation_id="conv-interactive-b",
    )
    _ = [ev async for ev in rt_b.prompt("生成并实测交互页面", approval_mode="auto")]
    assert len(p_b.seen_messages) == 2

    # 场景 C：交互验证通过后再次 edit_file 修改该交互页面且仅调用 browser_open -> 仍触发提醒
    p_c = _ScriptedProvider(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="wc",
                        name="write_file",
                        arguments={"path": "index.html", "content": interactive_html},
                    ),
                    ToolCallBlock(
                        id="ic",
                        name="browser_interact",
                        arguments={"action": "click", "selector": "#btn"},
                    ),
                ]
            ),
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="ec",
                        name="edit_file",
                        arguments={
                            "path": "index.html",
                            "new_text": interactive_html + "<!-- v2 -->",
                        },
                    ),
                    ToolCallBlock(id="oc", name="browser_open", arguments={"target": "index.html"}),
                ]
            ),
            AgentMessage.assistant(text="二改完成。"),
            AgentMessage.assistant(text="已补测交互。"),
        ]
    )
    rt_c = AgentRuntime(
        workspace_root=tmp_path,
        provider=p_c,
        registry=_make_registry(),
        extensions=[LoopGuardExtension()],
        conversation_id="conv-interactive-c",
    )
    _ = [ev async for ev in rt_c.prompt("二改交互页面", approval_mode="auto")]
    seen_c = "\n".join(m.content for batch in p_c.seen_messages for m in batch)
    assert "交付前交互验证提醒" in seen_c


@pytest.mark.asyncio
async def test_agent_loop_low_budget_reminder(tmp_path: Path) -> None:
    """max_rounds >= 15 在剩余 <= 6 轮时注入恰好一次低预算预警；短轮次不触发。"""

    async def _noop_tool(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True})

    reg = ToolRegistry(
        [ToolDefinition("noop_tool", "noop", {"type": "object"}, _noop_tool, read_only=True)]
    )

    # 1. max_rounds=16：连续调用 12 轮后结束，round_idx=10（remaining=6）触发一次，不重复
    responses_long = [
        AgentMessage.assistant(
            tool_calls=[ToolCallBlock(id=f"c{i}", name="noop_tool", arguments={})]
        )
        for i in range(12)
    ] + [AgentMessage.assistant(text="已完成总结。")]
    p_long = _ScriptedProvider(responses_long)
    rt_long = AgentRuntime(
        workspace_root=tmp_path,
        provider=p_long,
        registry=reg,
        max_rounds=16,
        conversation_id="conv-budget-long",
    )
    _ = [ev async for ev in rt_long.prompt("执行多轮任务", approval_mode="auto")]
    last_batch_texts = [
        m.content for m in p_long.seen_messages[-1] if "工具轮次预警" in (m.content or "")
    ]
    assert len(last_batch_texts) == 1
    assert "仅剩 6 轮（上限 16 轮）" in last_batch_texts[0]

    # 2. max_rounds=5（小于 _LOW_BUDGET_MIN_LIMIT）：不触发低预算预警
    responses_short = [
        AgentMessage.assistant(
            tool_calls=[ToolCallBlock(id=f"s{i}", name="noop_tool", arguments={})]
        )
        for i in range(3)
    ] + [AgentMessage.assistant(text="短任务完成。")]
    p_short = _ScriptedProvider(responses_short)
    rt_short = AgentRuntime(
        workspace_root=tmp_path,
        provider=p_short,
        registry=reg,
        max_rounds=5,
        conversation_id="conv-budget-short",
    )
    _ = [ev async for ev in rt_short.prompt("短任务", approval_mode="auto")]
    all_short_texts = "\n".join(m.content for batch in p_short.seen_messages for m in batch)
    assert "工具轮次预警" not in all_short_texts


@pytest.mark.asyncio
async def test_loop_guard_silent_probe_spin_triggers_and_resets(tmp_path: Path) -> None:
    """连续 5 次无报错 browser_eval（即使穿插 browser_open）应触发无报错空转预警；read_file/edit_file 后重置计数。"""

    async def _clean_probe(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True, "error_count": 0, "page_error_count": 0})

    async def _ok_read(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True, "content": "1: const x = 1;"})

    reg = ToolRegistry(
        [
            ToolDefinition(
                "browser_eval", "eval", {"type": "object"}, _clean_probe, read_only=True
            ),
            ToolDefinition(
                "browser_open", "open", {"type": "object"}, _clean_probe, read_only=True
            ),
            ToolDefinition("read_file", "read", {"type": "object"}, _ok_read, read_only=True),
        ]
    )

    # 连续 5 次 browser_eval（第 3 次穿插 browser_open）-> 触发 silent_spin_guard，之后 read_file 清零再 eval 3 次不再触发
    provider = _ScriptedProvider(
        [
            AgentMessage.assistant(
                tool_calls=[ToolCallBlock(id="e1", name="browser_eval", arguments={"script": "1"})]
            ),
            AgentMessage.assistant(
                tool_calls=[ToolCallBlock(id="e2", name="browser_eval", arguments={"script": "2"})]
            ),
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id="o1", name="browser_open", arguments={"target": "index.html"})
                ]
            ),
            AgentMessage.assistant(
                tool_calls=[ToolCallBlock(id="e3", name="browser_eval", arguments={"script": "3"})]
            ),
            AgentMessage.assistant(
                tool_calls=[ToolCallBlock(id="e4", name="browser_eval", arguments={"script": "4"})]
            ),
            AgentMessage.assistant(
                tool_calls=[ToolCallBlock(id="e5", name="browser_eval", arguments={"script": "5"})]
            ),
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id="r1", name="read_file", arguments={"path": "index.html"})
                ]
            ),
            AgentMessage.assistant(
                tool_calls=[ToolCallBlock(id="e6", name="browser_eval", arguments={"script": "6"})]
            ),
            AgentMessage.assistant(
                tool_calls=[ToolCallBlock(id="e7", name="browser_eval", arguments={"script": "7"})]
            ),
            AgentMessage.assistant(
                tool_calls=[ToolCallBlock(id="e8", name="browser_eval", arguments={"script": "8"})]
            ),
            AgentMessage.assistant(text="完成定位并结束。"),
        ]
    )
    rt = AgentRuntime(
        workspace_root=tmp_path,
        provider=provider,
        registry=reg,
        extensions=[LoopGuardExtension()],
        conversation_id="conv-silent-spin",
    )
    _ = [ev async for ev in rt.prompt("排查渲染问题", approval_mode="auto")]

    # 第 5 次 eval 之后发出的下一轮请求中必须带有“无报错空转预警”
    warn_batches = [
        batch
        for batch in provider.seen_messages
        if any("无报错空转预警" in (m.content or "") for m in batch)
    ]
    assert len(warn_batches) >= 1
    warn_msgs = [m for m in provider.seen_messages[-1] if "无报错空转预警" in (m.content or "")]
    assert len(warn_msgs) == 1


@pytest.mark.asyncio
async def test_browser_cdn_subresource_allowlist_and_blocked_reporting(tmp_path: Path) -> None:
    """校验静态 CDN 只读子资源放行、非白名单外域拦截透传与真实 Chrome 加载 Three.js。"""
    from collections import deque

    from app.agent.tools.browser import BrowserSession, BrowserSessionManager

    mgr = BrowserSessionManager()
    blocked_urls: deque[str] = deque(maxlen=30)
    handler = mgr._build_route_handler(
        tmp_path, trusted=False, allow_external=False, blocked_urls=blocked_urls
    )

    actions: list[str] = []

    class _FakeRequest:
        def __init__(
            self, url: str, *, method: str = "GET", res_type: str = "script", nav: bool = False
        ):
            self.url = url
            self.method = method
            self.resource_type = res_type
            self._nav = nav

        def is_navigation_request(self) -> bool:
            return self._nav

    class _FakeRoute:
        def __init__(self, req: _FakeRequest):
            self.request = req

        async def continue_(self) -> None:
            actions.append(f"continue:{self.request.url}")

        async def abort(self, reason: str = "") -> None:
            actions.append(f"abort:{reason}:{self.request.url}")

    # 1. 白名单 GET script（非导航，即使未信任工作区）-> 放行
    await handler(
        _FakeRoute(_FakeRequest("https://cdn.jsdelivr.net/npm/three@0.160.0/build/three.module.js"))
    )
    assert actions[-1].startswith("continue:")

    # 2. 白名单域名但 POST 或导航请求 -> 拦截并记录
    await handler(_FakeRoute(_FakeRequest("https://cdn.jsdelivr.net/api", method="POST")))
    await handler(
        _FakeRoute(
            _FakeRequest("https://cdn.jsdelivr.net/page.html", res_type="document", nav=True)
        )
    )
    assert len(blocked_urls) == 2

    # 3. 非白名单外域脚本 -> 拦截并透传 blocked_external_urls + 提示
    await handler(_FakeRoute(_FakeRequest("https://evil.example.com/tracker.js")))
    assert actions[-1].startswith("abort:blockedbyclient:")
    assert "https://evil.example.com/tracker.js" in blocked_urls

    fake_sess = BrowserSession(
        session_id="s-blocked",
        workspace_root=tmp_path,
        trusted=False,
        context=None,
        page=None,
        blocked_urls=blocked_urls,
    )
    payload = BrowserSessionManager._blocked_payload(fake_sess)
    assert "https://evil.example.com/tracker.js" in payload["blocked_external_urls"]
    assert "山寨" in payload["blocked_external_hint"]

    # 4. 真实无头 Chrome（未信任工作区）通过模块 script 加载 Three.js CDN 成功且无报错
    (tmp_path / "three_cdn.html").write_text(
        """<!doctype html><html><body>
<script type="module">
import * as THREE from 'https://cdnjs.cloudflare.com/ajax/libs/three.js/0.160.0/three.module.min.js';
window.THREE_VER = String(THREE.REVISION);
</script>
</body></html>""",
        encoding="utf-8",
    )
    try:
        open_res = await mgr.open(
            "cdn-real", target="three_cdn.html", workspace_root=tmp_path, wait_ms=1500
        )
        assert open_res["error_count"] == 0
        assert "blocked_external_urls" not in open_res
        eval_res = await mgr.eval_js("cdn-real", script="window.THREE_VER")
        assert eval_res["result"] == "160"
    finally:
        await mgr.shutdown_all()


@pytest.mark.asyncio
async def test_loop_guard_unresolved_browser_error_and_premature_stop(tmp_path: Path) -> None:
    """浏览器错误未清零或助手仅输出过渡语且无工具调用时应触发相应软门禁提醒。"""

    async def _clean_bash(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True, "stdout": "done"})

    async def _browser_err(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json(
            {
                "ok": True,
                "error_count": 1,
                "page_error_count": 0,
                "recent_errors": [{"level": "error", "text": "Fragment shader is not compiled."}],
            }
        )

    async def _browser_clean(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True, "error_count": 0, "page_error_count": 0})

    # 场景 A：仅 bash 改完未走 edit_file，但浏览器最后一次检查 error_count > 0 -> 触发未清零提醒
    reg_a = ToolRegistry(
        [
            ToolDefinition("bash", "bash", {"type": "object"}, _clean_bash, read_only=False),
            ToolDefinition(
                "browser_open", "open", {"type": "object"}, _browser_err, read_only=True
            ),
        ]
    )
    p_a = _ScriptedProvider(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id="ba1", name="bash", arguments={"command": "python build.py"}),
                    ToolCallBlock(
                        id="oa1", name="browser_open", arguments={"target": "index.html"}
                    ),
                ]
            ),
            AgentMessage.assistant(text="暂未完成。"),
            AgentMessage.assistant(text="已补充修复并归零错误。"),
        ]
    )
    rt_a = AgentRuntime(
        workspace_root=tmp_path,
        provider=p_a,
        registry=reg_a,
        extensions=[LoopGuardExtension()],
        conversation_id="conv-err-pending",
    )
    _ = [ev async for ev in rt_a.prompt("跑页面", approval_mode="auto")]
    seen_a = "\n".join(m.content for batch in p_a.seen_messages for m in batch)
    assert "交付前浏览器报错未清零提醒" in seen_a
    assert "Fragment shader is not compiled" in seen_a

    # 场景 B：写入静态 HTML 且 browser_open 零报错，但助手仅输出“继续处理中…”且未调工具 -> 触发未完成续跑提醒
    async def _ok_write(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True})

    reg_b = ToolRegistry(
        [
            ToolDefinition("write_file", "write", {"type": "object"}, _ok_write, read_only=False),
            ToolDefinition(
                "browser_open", "open", {"type": "object"}, _browser_clean, read_only=True
            ),
        ]
    )
    p_b = _ScriptedProvider(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="wb1",
                        name="write_file",
                        arguments={"path": "index.html", "content": "<h1>hi</h1>"},
                    ),
                    ToolCallBlock(
                        id="ob1", name="browser_open", arguments={"target": "index.html"}
                    ),
                ]
            ),
            AgentMessage.assistant(text="继续处理中——接下来我先排查白屏问题。"),
            AgentMessage.assistant(text="已全部完成验证。"),
        ]
    )
    rt_b = AgentRuntime(
        workspace_root=tmp_path,
        provider=p_b,
        registry=reg_b,
        extensions=[LoopGuardExtension()],
        conversation_id="conv-premature-stop",
    )
    _ = [ev async for ev in rt_b.prompt("做页面", approval_mode="auto")]
    seen_b = "\n".join(m.content for batch in p_b.seen_messages for m in batch)
    assert "未完成续跑提醒" in seen_b


@pytest.mark.asyncio
async def test_browser_interact_batch_actions_and_wheel(tmp_path: Path) -> None:
    """browser_interact 支持批量 actions 序列、wheel 滚轮动作且最多附带 2 张截图。"""
    html = """<!doctype html>
<html>
<head><meta charset="utf-8"><title>Batch Interact</title></head>
<body>
  <button id="go">Go</button>
  <div id="box" style="width:120px;height:120px;background:#88c;">box</div>
  <div id="log">init</div>
  <script>
    const state = { clicks: 0, wheelY: 0, keys: [] };
    const sync = () => {
      document.getElementById("log").textContent = JSON.stringify(state);
    };
    document.getElementById("go").addEventListener("click", () => {
      state.clicks += 1;
      sync();
    });
    document.getElementById("box").addEventListener("wheel", (e) => {
      state.wheelY += e.deltaY;
      sync();
    }, { passive: true });
    window.addEventListener("keydown", (e) => {
      state.keys.push(e.key);
      sync();
    });
  </script>
</body>
</html>
"""
    (tmp_path / "batch.html").write_text(html, encoding="utf-8")

    reg = ToolRegistry()
    ExtensionRunner(reg, [BrowserExtension()])
    ctx = ExtensionContext(
        workspace_root=tmp_path,
        conversation_id="conv-browser-batch",
        state={"supports_vision": True},
    )

    try:
        open_res = await reg.get("browser_open").execute(  # type: ignore[union-attr]
            {"target": "batch.html", "screenshot": False},
            ctx,
        )
        assert not open_res.is_error

        batch_res = await reg.get("browser_interact").execute(  # type: ignore[union-attr]
            {
                "actions": [
                    {"action": "click", "selector": "#go", "wait_ms": 20, "screenshot": True},
                    {
                        "action": "wheel",
                        "selector": "#box",
                        "delta_y": -120,
                        "wait_ms": 20,
                        "screenshot": True,
                    },
                    {"action": "press", "key": "u", "wait_ms": 20, "screenshot": True},
                    {"action": "wait", "wait_ms": 20},
                ],
                "screenshot": True,
            },
            ctx,
        )
        assert not batch_res.is_error
        payload = json.loads(batch_res.content)
        assert payload["ok"] is True
        assert payload["actions_count"] == 4
        assert payload["screenshot_attached"] is True
        assert payload["screenshots_captured"] == 2
        assert len(batch_res.images) == 2
        assert all(img.mime_type == "image/png" for img in batch_res.images)

        eval_res = await reg.get("browser_eval").execute(  # type: ignore[union-attr]
            {"script": "JSON.parse(document.getElementById('log').textContent)"},
            ctx,
        )
        assert not eval_res.is_error
        state = json.loads(eval_res.content)["result"]
        assert state["clicks"] == 1
        assert state["wheelY"] == -120
        assert state["keys"] == ["u"]
    finally:
        await reset_browser_manager()
