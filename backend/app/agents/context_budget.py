"""自适应长程上下文预算与语义微裁剪模块。

为 Coding Agent 的 30–50 轮工具循环提供两级上下文治理能力：
1. 语义微裁剪（``prune_tool_observations``）：去重过期 ``read_file``，并在达到低水位
   （默认 55%）时按信息价值从低到高折叠早期超长工具输出，同时保护每个活跃文件
   最新一次读取原文与最近未解决的错误现场；
2. 高水位摘要压缩（``compact_loop_messages``）：当循环消息达到高水位（默认 75%）时，
   在保持系统静态前缀稳定与 ``tool_calls``/``tool`` 配对完整的前提下，调用工程交接单
   压缩（或确定性兜底摘要）替换早期回合。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any

from app.agents import compaction
from app.agents.context_stats import approx_tokens

logger = logging.getLogger(__name__)

_DEFAULT_PRUNE_MIN_CHARS = 800
_MESSAGE_OVERHEAD_TOKENS = 4

_READ_TOOLS = frozenset({"read_file"})
_WRITE_OVERRIDE_TOOLS = frozenset({"edit_file", "write_file"})
_LOW_VALUE_TOOLS = frozenset(
    {
        "run_command",
        "pwsh",
        "run_tests",
        "grep",
        "search_code",
        "list_dir",
        "explore_code",
        "glob",
        "lsp_definition",
        "lsp_references",
        "find_affected_tests",
        "web_fetch",
    }
)
_PATH_SCOPED_TOOLS = frozenset({"read_file", "edit_file", "write_file"})
_SUMMARY_MARKER = "早期对话工程交接摘要"


def estimate_text_tokens(text: str | None) -> int:
    """按中英文混合经验快速估算文本 token 数，无需外部 tokenizer 依赖。"""
    if not text:
        return 0
    return max(1, approx_tokens(str(text)))


def _estimate_single_message_tokens(msg: dict[str, Any]) -> int:
    """估算单条消息（正文 + tool_calls + 元数据）占用的 token 数。"""
    tokens = _MESSAGE_OVERHEAD_TOKENS
    content = msg.get("content")
    if isinstance(content, str):
        tokens += estimate_text_tokens(content)
    elif content is not None:
        tokens += estimate_text_tokens(json.dumps(content, ensure_ascii=False))

    tool_calls = msg.get("tool_calls")
    if tool_calls:
        tokens += estimate_text_tokens(json.dumps(tool_calls, ensure_ascii=False))

    reasoning = msg.get("reasoning_content")
    if isinstance(reasoning, str) and reasoning:
        tokens += estimate_text_tokens(reasoning)

    return tokens


def estimate_messages_tokens(messages: Sequence[dict[str, Any]]) -> int:
    """估算整段对话消息列表的总 token 数。"""
    return sum(_estimate_single_message_tokens(msg) for msg in messages)


def _normalize_path_key(raw: str | None) -> str:
    """归一化相对路径键，便于跨工具比对同一目标文件。"""
    if not raw:
        return ""
    cleaned = str(raw).strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _parse_json_object(raw: Any) -> dict[str, Any] | None:
    """尝试将字符串解析为 JSON 对象字典；失败或非对象返回 None。"""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return None
    stripped = raw.strip()
    if not stripped.startswith("{"):
        return None
    try:
        parsed = json.loads(stripped)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _extract_tool_call_meta(
    messages: Sequence[dict[str, Any]],
) -> dict[str, tuple[str, dict[str, Any]]]:
    """收集所有 assistant 消息里的 tool_call_id -> (tool_name, args_dict)。"""
    mapping: dict[str, tuple[str, dict[str, Any]]] = {}
    for msg in messages:
        if msg.get("role") != "assistant":
            continue
        for call in msg.get("tool_calls") or []:
            if not isinstance(call, dict):
                continue
            call_id = str(call.get("id") or "")
            if not call_id:
                continue
            fn = call.get("function")
            if isinstance(fn, dict):
                name = str(fn.get("name") or call.get("name") or "").strip()
                raw_args = fn.get("arguments")
            else:
                name = str(call.get("name") or "").strip()
                raw_args = call.get("arguments")
            args = _parse_json_object(raw_args) or {}
            mapping[call_id] = (name, args)
    return mapping


def _extract_path_from_meta(
    args: dict[str, Any],
    parsed_result: dict[str, Any] | None,
) -> tuple[str, str]:
    """提取工具关联的原始展示路径与归一化路径键。"""
    raw_path = args.get("path") or args.get("file_path")
    if not raw_path and parsed_result is not None:
        raw_path = parsed_result.get("path")
        if not raw_path:
            paths = parsed_result.get("paths")
            if isinstance(paths, list) and len(paths) == 1:
                raw_path = paths[0]
    display = str(raw_path or "").strip()
    return display, _normalize_path_key(display)


def _error_scope_key(tool_name: str, path_key: str) -> tuple[str, str]:
    """构造错误解决判定的匹配键；文件工具按 (tool, path) 隔离。"""
    if tool_name in _PATH_SCOPED_TOOLS and path_key:
        return (tool_name, path_key)
    return (tool_name, "")


def _build_masked_content(
    *,
    ok: bool,
    summary: str,
    log_path: str | None = None,
) -> str:
    """构造带 _masked 标记的紧凑占位符 JSON。"""
    payload: dict[str, Any] = {
        "ok": ok,
        "_masked": True,
        "summary": summary,
    }
    if log_path:
        payload["log_path"] = log_path
    return json.dumps(payload, ensure_ascii=False)


def _format_folded_summary(
    tool_name: str,
    raw_content: str,
    parsed_result: dict[str, Any] | None,
) -> tuple[str, str | None]:
    """从原始工具输出提取简洁首行摘要与可选落盘日志路径。"""
    log_path = None
    preview_source = raw_content
    if parsed_result is not None:
        raw_log = parsed_result.get("log_path")
        if isinstance(raw_log, str) and raw_log.strip():
            log_path = raw_log.strip()
        for key in ("error", "summary", "stdout", "stderr", "content"):
            val = parsed_result.get(key)
            if isinstance(val, str) and val.strip():
                preview_source = val
                break

    first_line = ""
    for line in preview_source.splitlines():
        cleaned = line.strip()
        if cleaned:
            first_line = cleaned[:160]
            break
    prefix = f"[{tool_name}] " if tool_name else ""
    log_hint = f"; full log: {log_path}" if log_path else ""
    summary = (
        f"{prefix}{first_line}... "
        f"[Earlier tool output folded ({len(raw_content)} chars){log_hint}; re-read if exact lines needed]"
    )
    return summary, log_path


def prune_tool_observations(
    messages: list[dict[str, Any]],
    *,
    context_window: int = 128_000,
    keep_recent_rounds: int = 2,
    low_watermark: float = 0.55,
) -> int:
    """按水位线与信息价值对早于最近 N 轮的工具输出做语义微裁剪。

    - 重复读取去重：同一文件在后续轮次被再次 ``read_file`` 或 ``edit_file``/``write_file``
      成功覆盖后，早于 ``keep_recent_rounds`` 的旧 ``read_file`` 观察即使未达低水位也会被折叠；
    - 低水位之下（< ``low_watermark * context_window``）：保留唯一活跃源码与错误现场；
    - 超过低水位：按价值从低到高折叠超长输出（> 800 字符），保护区（每个活跃文件最新一次
      ``read_file`` 原文、最近未解决的 ``ok=False`` 错误输出）优先保留。
    """
    assistant_indices = [idx for idx, msg in enumerate(messages) if msg.get("role") == "assistant"]
    if keep_recent_rounds > 0:
        if len(assistant_indices) <= keep_recent_rounds:
            return 0
        cutoff_idx = assistant_indices[-keep_recent_rounds]
    else:
        cutoff_idx = len(messages)

    call_meta = _extract_tool_call_meta(messages)
    observations: list[dict[str, Any]] = []
    latest_read_by_path: dict[str, int] = {}
    latest_access_by_path: dict[str, int] = {}
    latest_success_by_scope: dict[tuple[str, str], int] = {}
    latest_unresolved_error_by_scope: dict[tuple[str, str], int] = {}

    for idx, msg in enumerate(messages):
        if msg.get("role") != "tool":
            continue
        content_str = str(msg.get("content") or "")
        parsed = _parse_json_object(content_str)
        already_masked = bool(parsed and parsed.get("_masked") is True)
        ok = True if parsed is None or parsed.get("ok") is not False else False
        call_id = str(msg.get("tool_call_id") or "")
        tool_name, args = call_meta.get(call_id, ("", {}))
        display_path, path_key = _extract_path_from_meta(args, parsed)

        obs = {
            "idx": idx,
            "tool_name": tool_name,
            "path": display_path,
            "path_key": path_key,
            "content": content_str,
            "parsed": parsed,
            "already_masked": already_masked,
            "ok": ok,
        }
        observations.append(obs)

        if ok and path_key:
            if tool_name in _READ_TOOLS:
                latest_read_by_path[path_key] = idx
                latest_access_by_path[path_key] = idx
            elif tool_name in _WRITE_OVERRIDE_TOOLS:
                latest_access_by_path[path_key] = idx

        if ok and tool_name:
            latest_success_by_scope[_error_scope_key(tool_name, path_key)] = idx

    # 识别未在后续被同类成功工具覆盖的最新未解决错误输出。
    for obs in observations:
        if obs["ok"] or not obs["tool_name"]:
            continue
        scope = _error_scope_key(obs["tool_name"], obs["path_key"])
        if latest_success_by_scope.get(scope, -1) < obs["idx"]:
            latest_unresolved_error_by_scope[scope] = obs["idx"]

    folded_count = 0

    # 第一步：重复读取去重（早于 keep_recent_rounds 的被覆盖 read_file 观察）。
    for obs in observations:
        idx = obs["idx"]
        if idx >= cutoff_idx or obs["already_masked"] or not obs["ok"]:
            continue
        if obs["tool_name"] not in _READ_TOOLS or not obs["path_key"]:
            continue
        if latest_access_by_path.get(obs["path_key"], -1) > idx:
            display = obs["path"] or obs["path_key"]
            messages[idx]["content"] = _build_masked_content(
                ok=True,
                summary=f"Earlier read of {display} superseded by newer read/edit",
            )
            obs["already_masked"] = True
            folded_count += 1

    watermark_tokens = int(max(0, context_window) * low_watermark)
    current_tokens = estimate_messages_tokens(messages)
    if current_tokens < watermark_tokens:
        return folded_count

    # 第二步：超过低水位时，按价值从低到高裁剪早于 keep_recent_rounds 的超长输出。
    protected_indices: set[int] = set(latest_read_by_path.values())
    protected_indices.update(latest_unresolved_error_by_scope.values())

    candidates: list[tuple[int, int, dict[str, Any]]] = []
    for obs in observations:
        idx = obs["idx"]
        if idx >= cutoff_idx or obs["already_masked"]:
            continue
        if idx in protected_indices:
            continue
        if len(obs["content"]) <= _DEFAULT_PRUNE_MIN_CHARS:
            continue

        tool_name = obs["tool_name"]
        if obs["ok"] and tool_name in _LOW_VALUE_TOOLS:
            priority = 0
        elif not obs["ok"]:
            # 已解决的旧错误或被更新失败替代的早期失败
            priority = 1
        else:
            priority = 2
        candidates.append((priority, idx, obs))

    candidates.sort(key=lambda item: (item[0], item[1]))

    for _, idx, obs in candidates:
        if current_tokens < watermark_tokens:
            break
        before_tokens = _estimate_single_message_tokens(messages[idx])
        summary, log_path = _format_folded_summary(obs["tool_name"], obs["content"], obs["parsed"])
        messages[idx]["content"] = _build_masked_content(
            ok=obs["ok"],
            summary=summary,
            log_path=log_path,
        )
        after_tokens = _estimate_single_message_tokens(messages[idx])
        current_tokens = max(0, current_tokens - max(0, before_tokens - after_tokens))
        folded_count += 1

    return folded_count


def _extract_system_prefix(
    messages: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], str, int]:
    """分离开头静态 system 前缀与可能存在的前一次循环交接摘要。"""
    end = 0
    while end < len(messages) and messages[end].get("role") == "system":
        end += 1

    prefix = list(messages[:end])
    previous_summary = ""
    if prefix and _SUMMARY_MARKER in str(prefix[-1].get("content") or ""):
        raw = str(prefix[-1]["content"])
        _, _, tail_text = raw.partition("\n")
        previous_summary = tail_text.strip() or raw.strip()
        prefix.pop()
    return prefix, previous_summary, end


def _split_atomic_groups(
    messages: Sequence[dict[str, Any]],
    start_idx: int,
) -> list[tuple[int, int]]:
    """将 ``messages[start_idx:]`` 切分为不破坏 ``tool_calls``/``tool`` 配对的原子块。

    返回闭开区间 ``[(group_start, group_end), ...]``；任意区间边界都不可能出现
    孤立的 ``role == 'tool'`` 消息。
    """
    groups: list[tuple[int, int]] = []
    idx = start_idx
    total = len(messages)
    while idx < total:
        role = messages[idx].get("role")
        if role == "assistant" and messages[idx].get("tool_calls"):
            end = idx + 1
            while end < total and messages[end].get("role") == "tool":
                end += 1
            groups.append((idx, end))
            idx = end
            continue
        # 单独的 user / 普通 assistant / 兜底孤立 tool 归入紧前或独立区间
        if role == "tool" and groups:
            prev_start, _ = groups[-1]
            groups[-1] = (prev_start, idx + 1)
        else:
            groups.append((idx, idx + 1))
        idx += 1
    return groups


def _to_compaction_rows(
    segment: Sequence[dict[str, Any]],
    call_meta: dict[str, tuple[str, dict[str, Any]]],
) -> list[SimpleNamespace]:
    """将工具循环消息列表转为 ``compaction.render_transcript`` 可消费的行对象。"""
    rows: list[SimpleNamespace] = []
    for msg in segment:
        role = str(msg.get("role") or "user")
        content = str(msg.get("content") or "").strip()
        if role == "assistant" and msg.get("tool_calls"):
            call_descs: list[str] = []
            for call in msg.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                fn = call.get("function") if isinstance(call.get("function"), dict) else call
                cname = str(fn.get("name") or "")
                cargs = str(fn.get("arguments") or "")[:240]
                call_descs.append(f"{cname}({cargs})")
            calls_note = "调用工具: " + "; ".join(call_descs) if call_descs else ""
            combined = f"{content}\n{calls_note}".strip() if content else calls_note
            if combined:
                rows.append(SimpleNamespace(role="assistant", content=combined))
            continue

        if role == "tool":
            call_id = str(msg.get("tool_call_id") or "")
            tname, args = call_meta.get(call_id, ("tool", {}))
            path_hint = str(args.get("path") or args.get("command") or "")
            label = f"{tname}({path_hint})" if path_hint else tname
            rows.append(
                SimpleNamespace(
                    role="tool",
                    content=f"[{label}] {content[:800]}",
                )
            )
            continue

        if content:
            rows.append(SimpleNamespace(role=role, content=content))
    return rows


def _deterministic_loop_summary(
    segment: Sequence[dict[str, Any]],
    previous_summary: str,
    call_meta: dict[str, tuple[str, dict[str, Any]]],
) -> str:
    """无可用网关或摘要调用失败时的确定性四段工程交接单兜底。"""
    goals: list[str] = []
    edited_files: list[str] = []
    read_files: list[str] = []
    unresolved_errors: list[str] = []
    todos: list[str] = []

    for msg in segment:
        role = msg.get("role")
        if role == "user":
            text = " ".join(str(msg.get("content") or "").split())
            if text and len(goals) < 3:
                goals.append(text[:240])
            continue
        if role != "tool":
            continue

        call_id = str(msg.get("tool_call_id") or "")
        tname, args = call_meta.get(call_id, ("", {}))
        parsed = _parse_json_object(msg.get("content"))
        display_path, _ = _extract_path_from_meta(args, parsed)
        ok = True if parsed is None or parsed.get("ok") is not False else False

        if tname in _WRITE_OVERRIDE_TOOLS or tname == "apply_patch":
            if ok and display_path:
                cp = str((parsed or {}).get("checkpoint_id") or "")
                entry = f"{display_path} (checkpoint={cp})" if cp else display_path
                if entry not in edited_files:
                    edited_files.append(entry)
        if tname in _READ_TOOLS and display_path and display_path not in read_files:
            read_files.append(display_path)
        if tname == "todo_write" and ok and isinstance((parsed or {}).get("items"), list):
            todos = [
                f"- [{item.get('status', 'pending')}] {item.get('content', '')}"
                for item in (parsed or {})["items"][:8]
                if isinstance(item, dict)
            ]
        if not ok:
            err = str((parsed or {}).get("error") or msg.get("content") or "")[:200]
            unresolved_errors.append(f"{tname or 'tool'}: {err}")

    prev_note = f"历史交接背景：{previous_summary[:600]}\n" if previous_summary else ""
    sec1 = prev_note + ("\n".join(f"- {g}" for g in goals) if goals else "- 延续当前会话编码任务")
    sec2_parts = list(todos)
    if edited_files:
        sec2_parts.append("已修改文件：" + "、".join(edited_files[:12]))
    sec2 = "\n".join(sec2_parts) if sec2_parts else "- 暂无已落盘文件修改记录"
    sec3 = "、".join(read_files[:16]) if read_files else "见近期保留回合上下文"
    sec4 = (
        "已遭遇失败记录（避免重复尝试相同无效参数）：\n"
        + "\n".join(f"- {err}" for err in unresolved_errors[-4:])
        if unresolved_errors
        else "- 暂无未解决报错，继续执行当前验证或修改步骤"
    )
    return (
        f"1. 【核心目标与约束】\n{sec1}\n\n"
        f"2. 【Todo 进度与已完成变更】\n{sec2}\n\n"
        f"3. 【关键文件与符号坐标】\n{sec3}\n\n"
        f"4. 【排障台账与下一步】\n{sec4}"
    )[: compaction.MAX_SUMMARY_CHARS]


async def compact_loop_messages(
    gateway: Any,
    messages: list[dict[str, Any]],
    *,
    context_window: int,
    high_watermark: float = 0.75,
    keep_recent_rounds: int = 4,
) -> tuple[list[dict[str, Any]], bool]:
    """当循环消息达到高水位（默认 75%）时，压缩早段对话为工程交接单。

    压缩边界严格落在不会拆散 ``assistant(tool_calls)`` 与后续 ``role="tool"``
    消息的回合边界上，并完整保留开头的静态 ``system`` 前缀以命中 Prompt Cache。
    """
    threshold = int(max(0, context_window) * high_watermark)
    if estimate_messages_tokens(messages) < threshold:
        return messages, False

    static_prefix, previous_summary, body_start = _extract_system_prefix(messages)
    groups = _split_atomic_groups(messages, body_start)
    if not groups:
        return messages, False

    # 从尾部保留包含最近 keep_recent_rounds 个 assistant 回合（或至少 keep_recent_rounds 个原子块）的区间。
    assistant_group_positions = [
        gi for gi, (g_start, _) in enumerate(groups) if messages[g_start].get("role") == "assistant"
    ]
    if keep_recent_rounds <= 0:
        split_group_idx = len(groups)
    elif len(assistant_group_positions) > keep_recent_rounds:
        split_group_idx = assistant_group_positions[-keep_recent_rounds]
    elif len(groups) > keep_recent_rounds:
        split_group_idx = len(groups) - keep_recent_rounds
    else:
        return messages, False

    if split_group_idx <= 0:
        return messages, False

    # 若边界前紧邻是一条 user 提问且前面仍有其他可压缩内容，优先把该 user 归入保留段首部。
    tail_start = groups[split_group_idx][0]
    if (
        split_group_idx > 1
        and messages[tail_start].get("role") != "user"
        and messages[groups[split_group_idx - 1][0]].get("role") == "user"
    ):
        tail_start = groups[split_group_idx - 1][0]

    compactable = messages[body_start:tail_start]
    tail = messages[tail_start:]
    if len(compactable) < 2:
        return messages, False

    call_meta = _extract_tool_call_meta(messages)
    summary_text = ""
    can_call_llm = (
        gateway is not None
        and callable(getattr(gateway, "complete", None))
        and bool(getattr(gateway, "configured", True))
    )
    if can_call_llm:
        rows = _to_compaction_rows(compactable, call_meta)
        if rows:
            try:
                res = await compaction.summarize(gateway, previous_summary, rows)
                summary_text = (res.text or "").strip()
            except Exception:
                logger.warning(
                    "loop compaction LLM summarize failed; using deterministic fallback",
                    exc_info=True,
                )

    if not summary_text:
        summary_text = _deterministic_loop_summary(compactable, previous_summary, call_meta)

    compacted = [*static_prefix, compaction.summary_message(summary_text), *tail]
    return compacted, True
