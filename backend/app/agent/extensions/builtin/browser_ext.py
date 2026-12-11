"""内置无头浏览器验证扩展（BrowserExtension）。

为 Agent 提供后台无头浏览器自检闭环：
`browser_open` / `browser_screenshot` / `browser_console` / `browser_eval` /
`browser_interact` / `browser_resize` / `browser_close`。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.agent.extensions.api import Extension, ExtensionAPI, ExtensionContext
from app.agent.tools.base import ToolDefinition, ToolExecutionResult
from app.agent.tools.browser import get_browser_manager
from app.agent.tools.image import process_image
from app.core.config import settings


def _session_key(ctx: ExtensionContext) -> str:
    return str(ctx.conversation_id or "default")


def _workspace_root(ctx: ExtensionContext) -> Path:
    return Path(ctx.workspace_root).expanduser().resolve()


def _trust_root(ctx: ExtensionContext) -> Path:
    return (
        Path(getattr(ctx, "workspace_root_origin", None) or ctx.workspace_root)
        .expanduser()
        .resolve()
    )


async def _maybe_attach_screenshot(
    res: dict[str, Any],
    *,
    session_key: str,
    want_screenshot: bool,
    ctx: ExtensionContext,
    full_page: bool = False,
    region: dict[str, Any] | None = None,
    image_name: str = "browser_screenshot.png",
) -> ToolExecutionResult:
    """按需为浏览器动作结果直接附带截图，减少额外截图轮次消耗。"""
    if not want_screenshot:
        return ToolExecutionResult.ok_json(res)

    state = getattr(ctx, "state", None)
    supports_vision = state.get("supports_vision", True) if isinstance(state, dict) else True
    if not supports_vision:
        res["image_omitted"] = True
        res["note"] = (
            "当前模型不支持图片输入，已仅返回页面状态与错误统计；请结合 browser_eval/browser_console 检查。"
        )
        return ToolExecutionResult.ok_json(res)

    png_bytes, shot_meta = await get_browser_manager().screenshot(
        session_key,
        full_page=full_page,
        region=region,
        wait_ms=0,
    )
    for key in ("console_error_count", "page_error_count", "error_count", "recent_errors"):
        if key in shot_meta:
            res[key] = shot_meta[key]
    res["screenshot_attached"] = True

    processed = process_image(png_bytes, name=image_name)
    if not processed.ok:
        res["screenshot_error"] = processed.message or "截图编码失败"
        return ToolExecutionResult.ok_json(res)
    if processed.hints:
        res["image_hints"] = list(processed.hints)
    return ToolExecutionResult(
        content=json.dumps(res, ensure_ascii=False),
        details={"image": True, "mime_type": processed.mime_type},
        images=(processed.to_block(),),
    )


async def _exec_browser_open(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    if not settings.browser_enabled:
        return ToolExecutionResult.error_json(
            "内置浏览器工具已在系统配置中禁用（browser_enabled=false）"
        )
    target = str((args or {}).get("target") or "").strip()
    if not target:
        return ToolExecutionResult.error_json("target is required")
    session_key = _session_key(ctx)
    want_screenshot = bool((args or {}).get("screenshot", True))
    full_page = bool((args or {}).get("full_page", False))
    try:
        res = await get_browser_manager().open(
            session_key,
            target=target,
            workspace_root=_workspace_root(ctx),
            trust_root=_trust_root(ctx),
            viewport_preset=(args or {}).get("viewport"),
            width=(args or {}).get("width"),
            height=(args or {}).get("height"),
            wait_ms=int((args or {}).get("wait_ms") or 300),
            timeout_ms=int((args or {}).get("timeout_ms") or 15000),
        )
        return await _maybe_attach_screenshot(
            res,
            session_key=session_key,
            want_screenshot=want_screenshot,
            ctx=ctx,
            full_page=full_page,
            image_name="browser_open.png",
        )
    except Exception as exc:
        return ToolExecutionResult.error_json(str(exc))


async def _exec_browser_screenshot(
    args: dict[str, Any], ctx: ExtensionContext
) -> ToolExecutionResult:
    if not settings.browser_enabled:
        return ToolExecutionResult.error_json(
            "内置浏览器工具已在系统配置中禁用（browser_enabled=false）"
        )
    try:
        png_bytes, meta = await get_browser_manager().screenshot(
            _session_key(ctx),
            full_page=bool((args or {}).get("full_page", False)),
            region=(args or {}).get("region"),
            wait_ms=int((args or {}).get("wait_ms") or 0),
        )
    except Exception as exc:
        return ToolExecutionResult.error_json(str(exc))

    state = getattr(ctx, "state", None)
    supports_vision = state.get("supports_vision", True) if isinstance(state, dict) else True
    if not supports_vision:
        meta["image_omitted"] = True
        meta["note"] = (
            "当前模型不支持图片输入，已仅返回页面状态与错误统计；请结合 browser_eval/browser_console 检查。"
        )
        return ToolExecutionResult.ok_json(meta)

    processed = process_image(png_bytes, name="browser_screenshot.png")
    if not processed.ok:
        return ToolExecutionResult.error_json(processed.message or "截图编码失败")
    if processed.hints:
        meta["image_hints"] = list(processed.hints)
    return ToolExecutionResult(
        content=json.dumps(meta, ensure_ascii=False),
        details={"image": True, "mime_type": processed.mime_type},
        images=(processed.to_block(),),
    )


async def _exec_browser_console(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    if not settings.browser_enabled:
        return ToolExecutionResult.error_json(
            "内置浏览器工具已在系统配置中禁用（browser_enabled=false）"
        )
    try:
        res = await get_browser_manager().console(
            _session_key(ctx),
            only_errors=bool((args or {}).get("only_errors", False)),
            limit=int((args or {}).get("limit") or 50),
            clear=bool((args or {}).get("clear", False)),
        )
        return ToolExecutionResult.ok_json(res)
    except Exception as exc:
        return ToolExecutionResult.error_json(str(exc))


async def _exec_browser_eval(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    if not settings.browser_enabled:
        return ToolExecutionResult.error_json(
            "内置浏览器工具已在系统配置中禁用（browser_enabled=false）"
        )
    script = str((args or {}).get("script") or "").strip()
    if not script:
        return ToolExecutionResult.error_json("script is required")
    try:
        res = await get_browser_manager().eval_js(
            _session_key(ctx),
            script=script,
            timeout_ms=int((args or {}).get("timeout_ms") or 10000),
        )
        return ToolExecutionResult.ok_json(res)
    except Exception as exc:
        return ToolExecutionResult.error_json(str(exc))


async def _exec_browser_interact(
    args: dict[str, Any], ctx: ExtensionContext
) -> ToolExecutionResult:
    if not settings.browser_enabled:
        return ToolExecutionResult.error_json(
            "内置浏览器工具已在系统配置中禁用（browser_enabled=false）"
        )
    raw_args = args or {}
    session_key = _session_key(ctx)
    want_screenshot = bool(raw_args.get("screenshot", False))
    full_page = bool(raw_args.get("full_page", False))
    region = raw_args.get("region")
    state = getattr(ctx, "state", None)
    supports_vision = state.get("supports_vision", True) if isinstance(state, dict) else True

    if "actions" in raw_args and raw_args.get("actions") is not None:
        raw_actions = raw_args.get("actions")
        if not isinstance(raw_actions, list) or not raw_actions:
            return ToolExecutionResult.error_json("actions must be a non-empty list")
        any_mid_shot = any(
            isinstance(item, dict) and bool(item.get("screenshot")) for item in raw_actions
        )
        try:
            res, raw_shots = await get_browser_manager().interact_batch(
                session_key,
                actions=raw_actions,
                capture_final_screenshot=want_screenshot and supports_vision,
                full_page=full_page,
                region=region if isinstance(region, dict) else None,
                max_screenshots=2 if supports_vision else 0,
            )
        except Exception as exc:
            return ToolExecutionResult.error_json(str(exc))

        if not supports_vision and (want_screenshot or any_mid_shot):
            res["image_omitted"] = True
            res["note"] = (
                "当前模型不支持图片输入，已仅返回批量交互结果与错误统计；请结合 browser_eval/browser_console 检查。"
            )
            return ToolExecutionResult.ok_json(res)

        if not raw_shots:
            res["screenshot_attached"] = False
            res["screenshots_captured"] = 0
            return ToolExecutionResult.ok_json(res)

        image_blocks = []
        image_hints: list[str] = []
        shot_errors: list[str] = []
        for shot_name, png_bytes in raw_shots:
            processed = process_image(png_bytes, name=shot_name)
            if not processed.ok:
                shot_errors.append(processed.message or f"{shot_name}: 截图编码失败")
                continue
            image_blocks.append(processed.to_block())
            image_hints.extend(processed.hints)
        res["screenshot_attached"] = bool(image_blocks)
        res["screenshots_captured"] = len(image_blocks)
        if image_hints:
            res["image_hints"] = image_hints
        if shot_errors:
            res["screenshot_error"] = "; ".join(shot_errors)
        if not image_blocks:
            return ToolExecutionResult.ok_json(res)
        return ToolExecutionResult(
            content=json.dumps(res, ensure_ascii=False),
            details={
                "image": True,
                "mime_type": image_blocks[-1].mime_type,
                "count": len(image_blocks),
            },
            images=tuple(image_blocks),
        )

    action = str(raw_args.get("action") or "").strip()
    if not action:
        return ToolExecutionResult.error_json("action or actions is required")
    try:
        res = await get_browser_manager().interact(
            session_key,
            action=action,
            selector=raw_args.get("selector"),
            x=raw_args.get("x"),
            y=raw_args.get("y"),
            to_x=raw_args.get("to_x")
            if raw_args.get("to_x") is not None
            else raw_args.get("end_x"),
            to_y=raw_args.get("to_y")
            if raw_args.get("to_y") is not None
            else raw_args.get("end_y"),
            text=raw_args.get("text")
            if raw_args.get("text") is not None
            else raw_args.get("value"),
            key=raw_args.get("key"),
            delta_x=raw_args.get("delta_x"),
            delta_y=raw_args.get("delta_y"),
            wait_ms=int(raw_args.get("wait_ms") if raw_args.get("wait_ms") is not None else 200),
            steps=int(raw_args.get("steps") or 12),
        )
        return await _maybe_attach_screenshot(
            res,
            session_key=session_key,
            want_screenshot=want_screenshot,
            ctx=ctx,
            full_page=full_page,
            region=region,
            image_name="browser_interact.png",
        )
    except Exception as exc:
        return ToolExecutionResult.error_json(str(exc))


async def _exec_browser_resize(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    if not settings.browser_enabled:
        return ToolExecutionResult.error_json(
            "内置浏览器工具已在系统配置中禁用（browser_enabled=false）"
        )
    session_key = _session_key(ctx)
    want_screenshot = bool((args or {}).get("screenshot", True))
    full_page = bool((args or {}).get("full_page", False))
    wait_ms = int((args or {}).get("wait_ms") if (args or {}).get("wait_ms") is not None else 150)
    try:
        res = await get_browser_manager().resize(
            session_key,
            preset=(args or {}).get("preset"),
            width=(args or {}).get("width"),
            height=(args or {}).get("height"),
            wait_ms=wait_ms,
        )
        return await _maybe_attach_screenshot(
            res,
            session_key=session_key,
            want_screenshot=want_screenshot,
            ctx=ctx,
            full_page=full_page,
            image_name="browser_resize.png",
        )
    except Exception as exc:
        return ToolExecutionResult.error_json(str(exc))


async def _exec_browser_close(_args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    if not settings.browser_enabled:
        return ToolExecutionResult.error_json(
            "内置浏览器工具已在系统配置中禁用（browser_enabled=false）"
        )
    try:
        res = await get_browser_manager().close_session(_session_key(ctx))
        return ToolExecutionResult.ok_json(res)
    except Exception as exc:
        return ToolExecutionResult.error_json(str(exc))


class BrowserExtension(Extension):
    """内置无头浏览器自检扩展（提供打开、多模态截图、控制台、JS 探针、交互与视口缩放）。"""

    name = "browser"

    def setup(self, api: ExtensionAPI) -> None:
        if not settings.browser_enabled:
            return
        api.register_tool(
            ToolDefinition(
                name="browser_open",
                label="打开预览页面",
                read_only=True,
                description=(
                    "在后台无头浏览器中打开工作区内 HTML 文件（如 index.html）或受信任本地服务 URL，"
                    "自动捕获控制台日志与脚本异常；默认自动附带首屏截图与错误统计，省去单独调用 browser_screenshot；"
                    "如只需加载页面无需看图可设 screenshot=false。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "target": {
                            "type": "string",
                            "description": "工作区相对路径（如 index.html）或本地回环 URL",
                        },
                        "viewport": {
                            "type": "string",
                            "enum": ["desktop", "mobile"],
                            "description": "可选预设视口：desktop (1280x800) 或 mobile (390x844)",
                        },
                        "width": {"type": "integer", "description": "自定义视口宽度（200-3840）"},
                        "height": {"type": "integer", "description": "自定义视口高度（200-3840）"},
                        "wait_ms": {"type": "integer", "description": "加载后等待毫秒数，默认 300"},
                        "timeout_ms": {
                            "type": "integer",
                            "description": "导航超时毫秒数，默认 15000",
                        },
                        "screenshot": {
                            "type": "boolean",
                            "description": "是否默认附带首屏截图，默认 true",
                        },
                        "full_page": {
                            "type": "boolean",
                            "description": "附带截图时是否整页长截图，默认 false",
                        },
                    },
                    "required": ["target"],
                },
                execute=_exec_browser_open,
                source="builtin",
            )
        )
        api.register_tool(
            ToolDefinition(
                name="browser_screenshot",
                label="页面截图",
                read_only=True,
                description=(
                    "对当前无头浏览器页面截图并直接回传图片给视觉模型查看，支持 full_page 或 region 局部放大。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "full_page": {
                            "type": "boolean",
                            "description": "是否整页长截图，默认 false",
                        },
                        "region": {
                            "type": "object",
                            "description": "可选局部裁剪放大区域 {x, y, width, height}",
                            "properties": {
                                "x": {"type": "number"},
                                "y": {"type": "number"},
                                "width": {"type": "number"},
                                "height": {"type": "number"},
                            },
                        },
                        "wait_ms": {"type": "integer", "description": "截图前等待毫秒数，默认 0"},
                    },
                },
                execute=_exec_browser_screenshot,
                source="builtin",
            )
        )
        api.register_tool(
            ToolDefinition(
                name="browser_console",
                label="读取控制台",
                read_only=True,
                description="读取当前页面记录的控制台日志与未捕获 pageerror 异常。",
                parameters={
                    "type": "object",
                    "properties": {
                        "only_errors": {
                            "type": "boolean",
                            "description": "是否仅返回 error/warning，默认 false",
                        },
                        "limit": {"type": "integer", "description": "最多返回条数，默认 50"},
                        "clear": {
                            "type": "boolean",
                            "description": "读取后是否清空缓冲区，默认 false",
                        },
                    },
                },
                execute=_exec_browser_console,
                source="builtin",
            )
        )
        api.register_tool(
            ToolDefinition(
                name="browser_eval",
                label="执行页面 JS",
                read_only=True,
                description="在当前无头浏览器页面上下文执行 JavaScript 探针并返回 JSON 结果。",
                parameters={
                    "type": "object",
                    "properties": {
                        "script": {
                            "type": "string",
                            "description": "要执行的 JS 表达式或函数体（如 () => document.title）",
                        },
                        "timeout_ms": {
                            "type": "integer",
                            "description": "执行超时毫秒数，默认 10000",
                        },
                    },
                    "required": ["script"],
                },
                execute=_exec_browser_eval,
                source="builtin",
            )
        )
        api.register_tool(
            ToolDefinition(
                name="browser_interact",
                label="页面交互",
                read_only=True,
                description=(
                    "在当前无头页面执行单步或批量鼠标/键盘交互（click、drag、fill、press、hover、select、wheel、wait）。"
                    "多步链路推荐传入 actions=[...] 一次串行执行并配合 screenshot=true 回传终态截图（整次调用最多 2 张图）。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": [
                                "click",
                                "drag",
                                "fill",
                                "press",
                                "hover",
                                "select",
                                "wheel",
                                "wait",
                            ],
                            "description": "单步交互动作类型；使用 actions 批量序列时可省略",
                        },
                        "actions": {
                            "type": "array",
                            "maxItems": 15,
                            "description": "批量顺序执行的动作列表（最多 15 步），每项可包含单步动作字段与可选 screenshot=true",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "action": {
                                        "type": "string",
                                        "enum": [
                                            "click",
                                            "drag",
                                            "fill",
                                            "press",
                                            "hover",
                                            "select",
                                            "wheel",
                                            "wait",
                                        ],
                                    },
                                    "selector": {"type": "string"},
                                    "x": {"type": "number"},
                                    "y": {"type": "number"},
                                    "to_x": {"type": "number"},
                                    "to_y": {"type": "number"},
                                    "end_x": {"type": "number"},
                                    "end_y": {"type": "number"},
                                    "text": {"type": "string"},
                                    "value": {"type": "string"},
                                    "key": {"type": "string"},
                                    "delta_x": {"type": "number"},
                                    "delta_y": {"type": "number"},
                                    "wait_ms": {"type": "integer"},
                                    "steps": {"type": "integer"},
                                    "screenshot": {"type": "boolean"},
                                },
                                "required": ["action"],
                            },
                        },
                        "selector": {"type": "string", "description": "可选 CSS/文本选择器"},
                        "x": {"type": "number", "description": "起点或目标 X 坐标（CSS 像素）"},
                        "y": {"type": "number", "description": "起点或目标 Y 坐标（CSS 像素）"},
                        "to_x": {"type": "number", "description": "drag 终点 X 坐标"},
                        "to_y": {"type": "number", "description": "drag 终点 Y 坐标"},
                        "text": {"type": "string", "description": "fill 或 select 的文本值"},
                        "key": {
                            "type": "string",
                            "description": "press 的按键名（如 Enter、u、R）",
                        },
                        "delta_x": {"type": "number", "description": "wheel 水平滚动像素增量"},
                        "delta_y": {
                            "type": "number",
                            "description": "wheel 垂直滚动/缩放像素增量（负值放大、正值缩小）",
                        },
                        "wait_ms": {"type": "integer", "description": "交互后等待毫秒数，默认 200"},
                        "steps": {"type": "integer", "description": "drag 平滑插值步数，默认 12"},
                        "screenshot": {
                            "type": "boolean",
                            "description": "全部交互完成后是否直接返回终态截图，默认 false",
                        },
                        "full_page": {
                            "type": "boolean",
                            "description": "附带截图时是否整页长截图，默认 false",
                        },
                        "region": {
                            "type": "object",
                            "description": "附带截图时的可选局部裁剪区域 {x, y, width, height}",
                            "properties": {
                                "x": {"type": "number"},
                                "y": {"type": "number"},
                                "width": {"type": "number"},
                                "height": {"type": "number"},
                            },
                        },
                    },
                },
                execute=_exec_browser_interact,
                source="builtin",
            )
        )
        api.register_tool(
            ToolDefinition(
                name="browser_resize",
                label="调整视口",
                read_only=True,
                description=(
                    "切换无头浏览器视口大小（desktop/mobile 预设或自定义宽高），用于响应式验收；"
                    "默认附带调整后截图与错误统计。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "preset": {
                            "type": "string",
                            "enum": ["desktop", "mobile"],
                            "description": "视口预设：desktop (1280x800) 或 mobile (390x844)",
                        },
                        "width": {"type": "integer", "description": "自定义宽度（200-3840）"},
                        "height": {"type": "integer", "description": "自定义高度（200-3840）"},
                        "wait_ms": {
                            "type": "integer",
                            "description": "调整后等待重绘毫秒数，默认 150",
                        },
                        "screenshot": {
                            "type": "boolean",
                            "description": "调整后是否默认附带截图，默认 true",
                        },
                        "full_page": {
                            "type": "boolean",
                            "description": "附带截图时是否整页长截图，默认 false",
                        },
                    },
                },
                execute=_exec_browser_resize,
                source="builtin",
            )
        )
        api.register_tool(
            ToolDefinition(
                name="browser_close",
                label="关闭浏览器",
                read_only=True,
                description="关闭当前会话的无头浏览器上下文以释放内存。",
                parameters={"type": "object", "properties": {}},
                execute=_exec_browser_close,
                source="builtin",
            )
        )
