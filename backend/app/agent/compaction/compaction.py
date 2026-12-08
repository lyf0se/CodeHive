"""对话上下文压缩：把较早的消息折叠成一段结构化工程摘要。

阈值按“窗口外的消息条数”计算，摘要会落库到 `conversations.summary`，下一轮
直接复用，不必每次重新总结。保留事实、工程坐标、关键文件与下一步，不保留工具输出原文。

本模块同时提供上下文压缩所需的公共能力：
- 消息级 token 估算与 ``keep_recent_tokens`` 反向扫描切点；
- 结构化 ``FileOps``（读取 / 修改 / 删除），支持从工具调用提取与跨压缩合并；
- LLM 增量摘要入口 ``summarize()``，支持透传自定义压缩指令。
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from app.ai.gateway import LLMGateway
from app.ai.types import AgentMessage
from app.agent.compaction.context_stats import approx_tokens

MAX_SUMMARY_CHARS = 4800
TRANSCRIPT_CHARS = 16000
CUSTOM_INSTRUCTIONS_CHARS = 2000
# 默认保留最近 20k token（与参考实现 Pi 的 keepRecentTokens 默认值一致）。
DEFAULT_KEEP_RECENT_TOKENS = 20_000
SUMMARY_SYSTEM = """你在为 CodeHive Coding Agent 编写可直接续跑的「工程工作现场交接单」。用中文输出结构化摘要，必须严格包含以下四段，严禁遗漏文件路径、符号坐标与失败记录：

1. 【核心目标与约束】：用户原始需求、业务/架构约束、用户偏好与已确认的结论及决策边界。
2. 【Todo 进度与已完成变更】：当前待办（Todo）状态、已完成修改的文件列表以及对应的 Checkpoint ID（如有）。
3. 【关键文件与符号坐标】：Working Set 中涉及的核心文件相对路径、关键类名、函数签名与行号范围（严禁省略具体路径）。
4. 【排障台账与下一步】：当前未解决报错、**已尝试但失败的方案（明确写清原因，避免后续重复踩坑）**，以及紧接着要执行的下一步行动。

不要编造未出现过的内容或测试结论，不要输出废话，直接输出四段正文。"""


@dataclass(slots=True)
class SummaryResult:
    text: str
    covered: int


# ---------------------------------------------------------------------------
# 结构化文件操作台账
# ---------------------------------------------------------------------------


def _clean_path(value: Any) -> str:
    """归一化工具参数里的文件路径，空值与明显占位符直接丢弃。"""
    path = str(value or "").strip().strip('"').strip("'")
    if not path or path in {".", "./"}:
        return ""
    return path


_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _raw_diff_path(raw: str) -> str:
    """保留 diff 头原始路径（含 ``a/`` / ``b/`` 前缀），用于判断是否为文件头。"""
    return raw.strip().split("\t", 1)[0].strip().strip('"')


def _diff_path(raw: str) -> str:
    """从 unified diff 的 ``---`` / ``+++`` 行里提取路径；``/dev/null`` 返回空串。"""
    text = _raw_diff_path(raw)
    if text == "/dev/null":
        return ""
    if text.startswith(("a/", "b/")):
        text = text[2:]
    return text.strip()


def _diff_header_path_ok(raw_path: str, plain_allowed: bool) -> bool:
    """判断 ``---`` / ``+++`` 后的路径是否像文件头，排除正文行伪装的形态。"""
    if raw_path == "/dev/null":
        return True
    if raw_path.startswith(("a/", "b/")):
        return True
    if not plain_allowed:
        return False
    # 无 a/ b/ 前缀的 plain diff：只接受不含空白的单 token 路径；
    # 正文里的 ``-- old comment`` 会得到 "old comment"，因此被排除。
    return bool(raw_path) and not re.search(r"\s", raw_path)


@dataclass(slots=True)
class FileOps:
    """压缩区间内累积的结构化文件操作（读取 / 修改 / 删除）。

    集合语义：读取只记录未修改、未删除的文件；同一文件先修改后删除时以删除为准，
    先删除后重新写入时以最新写入为准。多次压缩之间通过 ``merge()`` 累积。
    """

    read: set[str] = field(default_factory=set)
    modified: set[str] = field(default_factory=set)
    deleted: set[str] = field(default_factory=set)

    def copy(self) -> FileOps:
        return FileOps(read=set(self.read), modified=set(self.modified), deleted=set(self.deleted))

    def mark_read(self, path: str) -> None:
        path = _clean_path(path)
        if path:
            self.read.add(path)

    def mark_modified(self, path: str) -> None:
        path = _clean_path(path)
        if not path:
            return
        self.modified.add(path)
        # 文件被重新写入后不再属于“已删除”。
        self.deleted.discard(path)

    def mark_deleted(self, path: str) -> None:
        path = _clean_path(path)
        if not path:
            return
        self.deleted.add(path)
        self.modified.discard(path)
        self.read.discard(path)

    def record_patch(self, patch: str) -> None:
        """从 ``*** Begin Patch`` 或 unified diff 文本中提取增删改路径。

        - star patch 的 ``***`` 头只在未 strip 的列 0 识别，缩进正文行不会误判；
        - unified diff 用 ``diff --git`` / ``@@`` 状态机判断文件头，进入 hunk 后
          形如 ``--- old comment`` / ``+++ new comment`` 的正文行不再被当作文件头。
        """
        text = patch or ""
        pending_old = ""
        # ``--- /dev/null`` 的路径为空，必须用独立标记区分“无 pending”。
        pending_old_valid = False
        pending_plain_allowed = False

        if any(raw_line.startswith("*** Begin Patch") for raw_line in text.splitlines()):
            for raw_line in text.splitlines():
                raw = raw_line.rstrip("\r\n")
                if raw.startswith(("*** Add File:", "*** Update File:")):
                    self.mark_modified(raw.split(":", 1)[1])
                elif raw.startswith("*** Delete File:"):
                    self.mark_deleted(raw.split(":", 1)[1])
            return

        in_hunk = False
        hunk_old_remaining = 0
        hunk_new_remaining = 0
        diff_context = False
        allow_plain_header = True
        for raw_line in text.splitlines():
            raw = raw_line.rstrip("\r\n")
            if raw.startswith("diff --git "):
                in_hunk = False
                diff_context = True
                allow_plain_header = False
                pending_old = ""
                pending_old_valid = False
                continue
            if raw.startswith("@@"):
                match = _HUNK_HEADER_RE.match(raw)
                in_hunk = True
                allow_plain_header = False
                pending_old = ""
                pending_old_valid = False
                if match:
                    # 用 hunk 声明的行数精确判断正文结束，避免正文里的
                    # ---/+++ 伪装成文件头，同时支持无 diff --git 的多文件 plain diff。
                    hunk_old_remaining = int(match.group(2) or 1)
                    hunk_new_remaining = int(match.group(4) or 1)
                else:
                    hunk_old_remaining = -1
                    hunk_new_remaining = -1
                continue
            if in_hunk:
                if hunk_old_remaining >= 0 and hunk_new_remaining >= 0:
                    if raw.startswith("\\"):
                        pass
                    elif raw.startswith("+"):
                        hunk_new_remaining -= 1
                    elif raw.startswith("-"):
                        hunk_old_remaining -= 1
                    else:
                        hunk_old_remaining -= 1
                        hunk_new_remaining -= 1
                    if hunk_old_remaining <= 0 and hunk_new_remaining <= 0:
                        in_hunk = False
                        # plain diff 的后续文件段没有 diff --git 标记。
                        allow_plain_header = not diff_context
                continue
            if raw.startswith("\\"):
                # "\ No newline at end of file" 不影响文件头状态。
                continue
            if raw.startswith("--- "):
                raw_path = _raw_diff_path(raw[4:])
                # git diff 的 ``---`` 行只认 ``a/`` / ``b/`` / ``/dev/null`` 前缀；
                # 裸路径仅允许出现在没有 ``diff --git`` 的 plain diff 中。
                plain_allowed = allow_plain_header
                if _diff_header_path_ok(raw_path, plain_allowed):
                    pending_old = _diff_path(raw[4:])
                    pending_old_valid = True
                    pending_plain_allowed = plain_allowed
                else:
                    pending_old = ""
                    pending_old_valid = False
                    pending_plain_allowed = False
                allow_plain_header = False
                continue
            if raw.startswith("+++ "):
                if pending_old_valid:
                    raw_path = _raw_diff_path(raw[4:])
                    new_path = _diff_path(raw[4:])
                    if new_path and _diff_header_path_ok(raw_path, pending_plain_allowed):
                        self.mark_modified(new_path)
                    elif not new_path:
                        # ``--- /dev/null`` + ``+++ b/new.py`` = 新建文件（pending_old 为空）；
                        # ``--- a/old.py`` + ``+++ /dev/null`` = 删除旧文件。
                        if pending_old:
                            self.mark_deleted(pending_old)
                pending_old = ""
                pending_old_valid = False
                pending_plain_allowed = False
                continue
            if raw.strip():
                allow_plain_header = False
            pending_old = ""
            pending_old_valid = False
            pending_plain_allowed = False

    def record_tool_call(self, tool_name: str, arguments: dict[str, Any] | None) -> None:
        args = arguments if isinstance(arguments, dict) else {}
        if tool_name == "read_file":
            self.mark_read(str(args.get("path") or ""))
        elif tool_name in {"write_file", "edit_file"}:
            self.mark_modified(str(args.get("path") or ""))
        elif tool_name == "apply_patch":
            self.record_patch(str(args.get("patch") or ""))

    def record_messages(self, messages: Sequence[AgentMessage]) -> FileOps:
        """按时间顺序从 assistant 工具调用中提取文件操作，返回自身便于链式调用。

        先按 ``tool_call_id`` 配对 tool_result，跳过执行失败（含人审拒绝、steering
        跳过）的调用；被 ``context_edit`` 省略的失败尝试同样不贡献文件台账。
        """
        error_call_ids = {
            result.tool_call_id
            for message in messages
            if message.model_visible and message.role == "tool_result"
            for result in message.tool_results()
            if result.is_error and result.tool_call_id
        }
        for message in messages:
            if not message.model_visible:
                continue
            for call in message.tool_calls():
                if call.id and call.id in error_call_ids:
                    continue
                self.record_tool_call(call.name, call.arguments)
        return self

    def merge(self, other: FileOps) -> FileOps:
        """并入另一份更早的台账；冲突时以较新的写入/删除为准。

        ``self`` 视为较新台账：其中已记录的 ``modified`` 不会被 ``other`` 的旧
        ``deleted`` 反杀（先删后写以最新写入为准）；而 ``self.deleted`` 是较新
        删除，仍优先于 ``other`` 的旧写入与旧读取。
        """
        newer_modified = set(self.modified)
        self.read |= other.read
        self.modified |= other.modified
        self.deleted |= other.deleted
        # 较新的写入优先于旧台账的删除记录。
        self.deleted -= newer_modified
        self.modified |= newer_modified
        # 较新的删除仍优先于并入的旧修改与旧读取。
        self.modified -= self.deleted
        self.read -= self.deleted
        return self

    def final_lists(self) -> tuple[list[str], list[str], list[str]]:
        """返回稳定排序的 (只读文件, 修改文件, 删除文件)。"""
        modified = sorted(self.modified - self.deleted)
        read_only = sorted(self.read - self.modified - self.deleted)
        deleted = sorted(self.deleted)
        return read_only, modified, deleted

    def to_dict(self) -> dict[str, list[str]]:
        read_only, modified, deleted = self.final_lists()
        return {"read": read_only, "modified": modified, "deleted": deleted}

    @classmethod
    def from_dict(cls, raw: Any) -> FileOps:
        ops = cls()
        if not isinstance(raw, dict):
            return ops
        for key, target in (
            ("read", ops.read),
            ("modified", ops.modified),
            ("deleted", ops.deleted),
        ):
            values = raw.get(key)
            if isinstance(values, (list, tuple, set)):
                for value in values:
                    path = _clean_path(value)
                    if path:
                        target.add(path)
        return ops

    @classmethod
    def from_messages(cls, messages: Sequence[AgentMessage]) -> FileOps:
        return cls().record_messages(messages)


# ---------------------------------------------------------------------------
# Token 估算与切点
# ---------------------------------------------------------------------------


def message_tokens(message: AgentMessage) -> int:
    """估算单条消息的 token 数，口径与上下文用量条保持一致。"""
    if not message.model_visible:
        return 0
    total = approx_tokens(message.text_content())
    # 思维链与图片同样占用上下文窗口，漏算会让用量条与切点预算系统性偏低。
    total += approx_tokens(message.thinking_content())
    for image in message.images():
        if image.data:
            # 图片按 base64 数据量粗略折算视觉 token（1KB→1 个、钳制在 1024~4096），
            # 仅供上下文用量与切点估算参考，不影响任何正确性判定。
            total += max(1024, min(4096, len(image.data) // 1024))
    for call in message.tool_calls():
        total += approx_tokens(call.name)
        total += approx_tokens(json.dumps(call.arguments, ensure_ascii=False))
    for result in message.tool_results():
        total += approx_tokens(result.content)
    return total


def find_token_cut_index(
    messages: Sequence[AgentMessage],
    keep_recent_tokens: int,
) -> int:
    """从最新消息反向累加 token，返回保留最近约 ``keep_recent_tokens`` 的切点下标。

    ``keep_recent_tokens`` 是近似目标而非硬上限：合法切点只能落在 model 可见的
    user / assistant 消息上，绝不撕裂 tool_call 与 tool_result。反向累加首次达到
    预算后，优先取该位置之后最近的合法切点；若其后没有合法切点（典型场景是末尾
    巨型 tool_result 本身超预算），只能退回其前一条 assistant 工具调用，此时保留
    后缀会超过预算，这是维持工具配对合法的必要代价。

    可见 token 总量未达到预算时返回 ``0``（不压缩），绝不预设为最早切点，
    否则会压缩掉零条有效消息却插入交接单，形成空转循环锚点。
    """
    if not messages:
        return 0
    budget = max(1, int(keep_recent_tokens))
    cut_points = [
        idx
        for idx, message in enumerate(messages)
        if message.model_visible and message.role in {"user", "assistant"}
    ]
    if not cut_points:
        return 0

    accumulated = 0
    cut_index = 0
    for idx in range(len(messages) - 1, -1, -1):
        tokens = message_tokens(messages[idx])
        if tokens <= 0:
            continue
        accumulated += tokens
        if accumulated >= budget:
            cut_index = next((point for point in cut_points if point >= idx), cut_points[-1])
            break
    return cut_index


# ---------------------------------------------------------------------------
# LLM 摘要
# ---------------------------------------------------------------------------


def render_transcript(rows: list[Any]) -> str:
    lines: list[str] = []
    for row in rows:
        # 被 context_edit 省略的失败尝试与扩展内部消息不得泄露进摘要提示词。
        if not getattr(row, "model_visible", True):
            continue
        if str(getattr(row, "role", "") or "") == "custom":
            continue
        role = str(getattr(row, "role", "user") or "user")
        text_fn = getattr(row, "text_content", None)
        if callable(text_fn):
            parts: list[str] = []
            text_val = str(text_fn() or "").strip()
            if text_val:
                parts.append(text_val)
            if hasattr(row, "tool_calls") and callable(row.tool_calls):
                calls = row.tool_calls()
                if calls:
                    call_briefs = [
                        f"{tc.name}({tc.arguments.get('path') or tc.arguments.get('command') or ''})"
                        for tc in calls
                    ]
                    parts.append(f"[调用工具: {', '.join(call_briefs)}]")
            if hasattr(row, "tool_results") and callable(row.tool_results):
                for tr in row.tool_results():
                    status_tag = "错误" if tr.is_error else "成功"
                    snippet = str(tr.content or "").strip()[:1200]
                    parts.append(f"[工具结果 {tr.tool_name}({status_tag})]: {snippet}")
            content = "\n".join(parts).strip()
        else:
            content = str(getattr(row, "content", "") or "").strip()
        if not content:
            continue
        label = "用户" if role == "user" else "工具" if role in {"tool", "tool_result"} else "助手"
        lines.append(f"{label}：{content[:2000]}")
    text = "\n".join(lines)
    if len(text) > TRANSCRIPT_CHARS:
        text = text[-TRANSCRIPT_CHARS:]
    return text


async def summarize(
    gateway: LLMGateway,
    previous: str,
    rows: list[Any],
    *,
    custom_instructions: str = "",
    session_id: str = "",
) -> SummaryResult:
    """把 `previous` 摘要与更早的消息合并成新摘要；失败时抛异常由调用方兜底。

    ``custom_instructions`` 会作为额外关注点写入提示词，供 ``/compact <instructions>``
    与上层自定义压缩场景透传，长度超限时截断。
    """
    transcript = render_transcript(rows)
    if not transcript:
        return SummaryResult(text=previous[:MAX_SUMMARY_CHARS], covered=0)
    parts = []
    if previous:
        parts.append(f"已有摘要：\n{previous[:MAX_SUMMARY_CHARS]}")
    parts.append(f"新的对话片段：\n{transcript}")
    focus = (custom_instructions or "").strip()[:CUSTOM_INSTRUCTIONS_CHARS]
    if focus:
        parts.append(f"额外关注点（必须优先覆盖）：\n{focus}")
    result = await gateway.complete(
        [
            {"role": "system", "content": SUMMARY_SYSTEM},
            {"role": "user", "content": "\n\n".join(parts)},
        ],
        temperature=0,
        max_tokens=1600,
        role="compaction",
        reason="compaction",
        session_id=session_id,
    )
    text = (result.content or "").strip()
    return SummaryResult(text=text[:MAX_SUMMARY_CHARS], covered=len(rows) if text else 0)


def summary_message(summary: str) -> dict[str, str]:
    """将压缩摘要包装为普通 user 消息置于对话流中，避免破坏顶层系统提示前缀缓存。"""
    return {
        "role": "user",
        "content": f"早期对话工程交接摘要（更早的消息已压缩，按需向用户确认细节）：\n{summary}",
    }
