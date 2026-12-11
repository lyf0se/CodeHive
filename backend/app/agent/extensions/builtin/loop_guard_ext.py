"""防死循环熔断与交付前测试软门禁扩展（LoopGuardExtension）。

能力：
1. 维护单次运行的 ``VerificationTracker``（写盘登记脏文件、验证命令记录）；
2. 连续 3 次同报错指纹或同工具同目标连续报错时，注入尾部 ``steering`` 提醒触发熔断；
3. 改过代码但本轮未执行任何验证时，在 ``turn_end`` 触发一次性 ``follow_up`` 软门禁提醒补跑检查。
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from app.agent.extensions.api import Extension, ExtensionAPI, ExtensionContext
from app.agent.tools.verification import VerificationTracker
from app.ai.types import AgentMessage, ToolCallBlock, ToolResultBlock
from app.core.security import PathEscapeError, resolve_within

_VERIFY_CMD_RE = re.compile(
    r"(?:^|\s|/|\\)(?:pytest|py\.test|unittest|ruff|mypy|pyright|flake8|tsc|eslint|"
    r"vitest|jest|cargo\s+test|go\s+test|mvn\s+test|npm\s+(?:run\s+)?(?:test|lint|typecheck|build|check)|"
    r"pnpm\s+(?:run\s+)?(?:test|lint|typecheck|build|check)|yarn\s+(?:test|lint|typecheck|build|check)|"
    r"ego-browser|playwright|node\s+--check|python3?\s+-m\s+(?:py_compile|unittest))(?:\s|$)",
    re.IGNORECASE,
)

_STATIC_ASSET_EXTS = frozenset(
    {".html", ".htm", ".css", ".svg", ".md", ".txt", ".json", ".yaml", ".yml"}
)
_STATIC_CHECK_RUNNER_RE = re.compile(
    r"(?:^|\s|/|\\)(?:python3?|node|deno|bun|ego-browser|playwright)(?:\s|$)",
    re.IGNORECASE,
)
_BROWSER_VERIFY_TOOLS = frozenset(
    {
        "browser_open",
        "browser_screenshot",
        "browser_console",
        "browser_eval",
        "browser_interact",
        "browser_resize",
    }
)
_HTML_EXTS = frozenset({".html", ".htm"})
_INTERACTIVE_HTML_RE = re.compile(
    r"(?:<(?:button|input|select|textarea|canvas)\b"
    r"|addEventListener\s*\("
    r"|\bon(?:click|input|change|submit|pointerdown|mousedown|touchstart|keydown)\s*=)",
    re.IGNORECASE,
)
_INTERACTIVE_VERIFY_CMD_RE = re.compile(
    r"(?:playwright|ego-browser|pytest|py\.test|unittest|vitest|jest)",
    re.IGNORECASE,
)
_SILENT_PROBE_TOOLS = frozenset({"browser_eval", "browser_console"})
_PROBE_RESET_TOOLS = frozenset(
    {
        "read_file",
        "write_file",
        "edit_file",
        "apply_patch",
        "browser_interact",
        "bash",
        "run_command",
        "pwsh",
        "run_tests",
    }
)


def _is_interactive_html_edit(call: ToolCallBlock, target: str, ctx: ExtensionContext) -> bool:
    """判断本次写入/编辑是否为包含交互控件或画布的 HTML 页面。"""
    norm_target = str(target or "").strip().replace("\\", "/")
    if PurePosixPath(norm_target).suffix.lower() not in _HTML_EXTS:
        return False

    sample_text = ""
    ws_root = getattr(ctx, "workspace_root", None)
    if ws_root and norm_target:
        try:
            resolved = resolve_within(Path(ws_root).expanduser().resolve(), norm_target)
            if resolved.is_file():
                with resolved.open("r", encoding="utf-8", errors="ignore") as f:
                    sample_text = f.read(256 * 1024)
        except (OSError, ValueError, PathEscapeError):
            sample_text = ""

    if not sample_text:
        args = call.arguments if isinstance(call.arguments, dict) else {}
        parts = [str(args.get(k) or "") for k in ("content", "new_text", "patch")]
        sample_text = "\n".join(parts)

    return bool(_INTERACTIVE_HTML_RE.search(sample_text))


def _is_internal_scratch_path(path: str) -> bool:
    """判断路径是否位于工作区内置临时/元数据目录 `.codehive/` 下。"""
    norm = str(path or "").strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.lstrip("/")
    return norm == ".codehive" or norm.startswith(".codehive/")


def _is_static_asset_verification(command_str: str, dirty_files: Sequence[str]) -> bool:
    """当脏文件全为静态资源且成功运行了脚本/浏览器校验器时，认定已完成验证。"""
    if not dirty_files or not command_str.strip():
        return False
    for raw_path in dirty_files:
        suffix = PurePosixPath(str(raw_path).replace("\\", "/")).suffix.lower()
        if suffix not in _STATIC_ASSET_EXTS:
            return False
    return bool(_STATIC_CHECK_RUNNER_RE.search(command_str))


def _command_to_str(raw: Any) -> str:
    if isinstance(raw, list):
        return " ".join(str(item) for item in raw)
    return str(raw or "")


def _is_verification_command(command_str: str) -> bool:
    if not command_str.strip():
        return False
    return bool(_VERIFY_CMD_RE.search(command_str))


def _get_tracker(ctx: ExtensionContext) -> VerificationTracker:
    tracker = ctx.state.get("verification_tracker")
    if isinstance(tracker, VerificationTracker):
        return tracker
    tracker = VerificationTracker()
    ctx.state["verification_tracker"] = tracker
    return tracker


def _extract_target(call: ToolCallBlock) -> str:
    for key in ("path", "command", "query", "url"):
        val = call.arguments.get(key)
        if val:
            return _command_to_str(val)
    return call.name


class LoopGuardExtension(Extension):
    """Doom Loop 熔断与交付前验证软门禁扩展。"""

    name = "loop_guard"

    def setup(self, api: ExtensionAPI) -> None:
        async def _on_tool_result(
            call: ToolCallBlock, result: ToolResultBlock, ctx: ExtensionContext
        ) -> None:
            if result.details.get("blocked"):
                return None

            tracker = _get_tracker(ctx)
            target = _extract_target(call)

            if not result.is_error:
                if call.name in _SILENT_PROBE_TOOLS:
                    spin_nudge = tracker.record_probe_activity(call.name, is_probe=True)
                    if spin_nudge and ctx.queue_steer is not None:
                        ctx.queue_steer(
                            AgentMessage.reminder(spin_nudge, source="silent_spin_guard")
                        )
                elif call.name in _PROBE_RESET_TOOLS:
                    tracker.record_probe_activity(call.name, is_probe=False, resets_probe=True)

            if call.name in {"write_file", "edit_file", "apply_patch"} and not result.is_error:
                if not _is_internal_scratch_path(target):
                    tracker.record_edit(
                        target or call.name,
                        interactive_html=_is_interactive_html_edit(call, target, ctx),
                    )
                tracker.clear_tool_error(call.name, target)
                return None

            if call.name in _BROWSER_VERIFY_TOOLS and not result.is_error:
                try:
                    parsed_browser = json.loads(result.content)
                except (ValueError, TypeError):
                    parsed_browser = None
                if isinstance(parsed_browser, dict):
                    err_cnt = int(parsed_browser.get("error_count") or 0) + int(
                        parsed_browser.get("page_error_count") or 0
                    )
                    tracker.record_browser_status(
                        error_count=err_cnt,
                        recent_errors=parsed_browser.get("recent_errors") or (),
                    )
                    if err_cnt == 0:
                        tracker.record_verification(
                            call.name,
                            target,
                            ok=True,
                            interactive=(call.name == "browser_interact"),
                        )
                tracker.clear_tool_error(call.name, target)
                return None

            if call.name in {"bash", "run_command", "pwsh", "run_tests"}:
                cmd_str = _command_to_str(call.arguments.get("command") or call.name)
                if (
                    call.name == "run_tests"
                    or _is_verification_command(cmd_str)
                    or (
                        not result.is_error
                        and _is_static_asset_verification(cmd_str, tracker.dirty_files)
                    )
                ):
                    v_stdout = result.content
                    v_stderr = ""
                    try:
                        parsed = json.loads(result.content)
                    except (ValueError, TypeError):
                        parsed = None
                    if isinstance(parsed, dict):
                        fs = parsed.get("failure_summary")
                        fs_text = (
                            str(fs.get("compact_summary") or "") if isinstance(fs, dict) else ""
                        )
                        v_stdout = str(
                            parsed.get("stdout") or parsed.get("output") or fs_text or ""
                        )
                        v_stderr = str(parsed.get("stderr") or parsed.get("error") or "")
                        if not v_stdout and not v_stderr:
                            stripped_payload = {
                                k: v
                                for k, v in parsed.items()
                                if k not in {"duration_s", "elapsed_s", "duration_ms", "log_path"}
                            }
                            v_stdout = json.dumps(
                                stripped_payload, ensure_ascii=False, sort_keys=True
                            )
                    nudge = tracker.record_verification(
                        call.name,
                        cmd_str,
                        ok=not result.is_error,
                        stdout=v_stdout,
                        stderr=v_stderr,
                        interactive=(
                            call.name == "run_tests"
                            or bool(_INTERACTIVE_VERIFY_CMD_RE.search(cmd_str))
                        ),
                    )
                    if nudge and ctx.queue_steer is not None:
                        ctx.queue_steer(AgentMessage.reminder(nudge, source="doom_loop"))
                    if not result.is_error:
                        tracker.clear_tool_error(call.name, target)
                    return None

            if result.is_error:
                nudge = tracker.record_tool_error(call.name, target, result.content[:400])
                if nudge and ctx.queue_steer is not None:
                    ctx.queue_steer(AgentMessage.reminder(nudge, source="tool_doom_loop"))
            else:
                tracker.clear_tool_error(call.name, target)
            return None

        async def _on_turn_end(_turn_messages: list[AgentMessage], ctx: ExtensionContext) -> None:
            if ctx.plan_mode:
                return None
            if ctx.abort_event is not None and ctx.abort_event.is_set():
                return None
            if ctx.state.get("soft_gate_triggered"):
                return None
            last_asst_text = ""
            for msg in reversed(_turn_messages):
                if getattr(msg, "role", "") == "assistant":
                    last_asst_text = (
                        msg.text_content()
                        if hasattr(msg, "text_content")
                        else str(getattr(msg, "content", "") or "")
                    )
                    break
            tracker = _get_tracker(ctx)
            nudge = tracker.soft_completion_nudge(last_assistant_text=last_asst_text)
            if nudge and ctx.queue_follow_up is not None:
                ctx.state["soft_gate_triggered"] = True
                ctx.queue_follow_up(AgentMessage.reminder(nudge, source="soft_verify_gate"))
            return None

        api.on("tool_result", _on_tool_result, name="loop_guard_tool_result")
        api.on("turn_end", _on_turn_end, name="loop_guard_turn_end")
