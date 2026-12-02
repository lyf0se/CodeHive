"""防死循环熔断与交付前测试软门禁扩展（LoopGuardExtension）。

能力：
1. 维护单次运行的 ``VerificationTracker``（写盘登记脏文件、验证命令记录）；
2. 连续 3 次同报错指纹或同工具同目标连续报错时，注入尾部 ``steering`` 提醒触发熔断；
3. 改过代码但本轮未执行任何验证时，在 ``turn_end`` 触发一次性 ``follow_up`` 软门禁提醒补跑检查。
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.agent.extensions.api import Extension, ExtensionAPI, ExtensionContext
from app.agent.tools.verification import VerificationTracker
from app.ai.types import AgentMessage, ToolCallBlock, ToolResultBlock

_VERIFY_CMD_RE = re.compile(
    r"(?:^|\s|/|\\)(?:pytest|py\.test|unittest|ruff|mypy|pyright|flake8|tsc|eslint|"
    r"vitest|jest|cargo\s+test|go\s+test|mvn\s+test|npm\s+(?:run\s+)?test|"
    r"pnpm\s+(?:run\s+)?test|yarn\s+test)(?:\s|$)",
    re.IGNORECASE,
)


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

            if call.name in {"write_file", "edit_file", "apply_patch"} and not result.is_error:
                tracker.record_edit(target or call.name)
                tracker.clear_tool_error(call.name, target)
                return None

            if call.name in {"bash", "run_command", "pwsh", "run_tests"}:
                cmd_str = _command_to_str(call.arguments.get("command") or call.name)
                if call.name == "run_tests" or _is_verification_command(cmd_str):
                    v_stdout = result.content
                    v_stderr = ""
                    try:
                        parsed = json.loads(result.content)
                    except (ValueError, TypeError):
                        parsed = None
                    if isinstance(parsed, dict):
                        fs = parsed.get("failure_summary")
                        fs_text = (
                            str(fs.get("compact_summary") or "")
                            if isinstance(fs, dict)
                            else ""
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
                    )
                    if nudge and ctx.queue_steer is not None:
                        ctx.queue_steer(
                            AgentMessage.reminder(nudge, source="doom_loop")
                        )
                    if not result.is_error:
                        tracker.clear_tool_error(call.name, target)
                    return None

            if result.is_error:
                nudge = tracker.record_tool_error(
                    call.name, target, result.content[:400]
                )
                if nudge and ctx.queue_steer is not None:
                    ctx.queue_steer(
                        AgentMessage.reminder(nudge, source="tool_doom_loop")
                    )
            else:
                tracker.clear_tool_error(call.name, target)
            return None

        async def _on_turn_end(
            _turn_messages: list[AgentMessage], ctx: ExtensionContext
        ) -> None:
            if ctx.plan_mode:
                return None
            if ctx.abort_event is not None and ctx.abort_event.is_set():
                return None
            if ctx.state.get("soft_gate_triggered"):
                return None
            tracker = _get_tracker(ctx)
            nudge = tracker.soft_completion_nudge()
            if nudge and ctx.queue_follow_up is not None:
                ctx.state["soft_gate_triggered"] = True
                ctx.queue_follow_up(
                    AgentMessage.reminder(nudge, source="soft_verify_gate")
                )
            return None

        api.on("tool_result", _on_tool_result, name="loop_guard_tool_result")
        api.on("turn_end", _on_turn_end, name="loop_guard_turn_end")
