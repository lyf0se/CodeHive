"""会话树 UTF-8 JSONL 持久化存储。

文件格式（Header v3）::

    {"type": "session_header", "version": 3, "session_id": "...",
     "conversation_id": "...", "workspace_id": "...", "created_at": 1700000000.0}
    {"id": "ent-...", "parent_id": null, "seq": 1, "kind": "message", ...}

旧版文件（v1：无 header；v2：header 字段不全）在首次加载时只在内存中补齐
v3 必需字段，不立即改写磁盘；下一次追加节点时再把 header 重写为 v3。这样
既保证旧文件可继续回放，也避免只读打开就产生写放大。v3 文件不会重复迁移。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from app.core.config import settings

from .tree import EntryKind, SessionEntry, SessionTree

logger = logging.getLogger(__name__)

# Header 行标识与当前版本。任何 header 版本 < 3 或缺少必需字段都会在内存中
# 补齐，并在下一次追加时写回为 v3。
HEADER_TYPE = "session_header"
HEADER_VERSION = 3
HEADER_REQUIRED_FIELDS = ("version", "created_at", "conversation_id", "workspace_id")


def _is_header_record(data: Any) -> bool:
    """识别 header 行：显式 type，或旧版“只有 version 没有 id”的裸 header。"""
    if not isinstance(data, dict):
        return False
    if data.get("type") == HEADER_TYPE:
        return True
    if data.get("kind") in {"header", HEADER_TYPE}:
        return True
    # 兼容早期 v2 可能的裸 header（版本字段存在且不是节点）。
    return "version" in data and "id" not in data


def default_session_file(session_id: str, *, workspace_root: Path | None = None) -> Path:
    """解析会话 JSONL 文件路径（优先落在工作区 ``.codehive/sessions``）。"""
    safe_id = "".join(ch for ch in str(session_id) if ch.isalnum() or ch in {"-", "_"}) or "default"
    if workspace_root is not None:
        return Path(workspace_root).resolve() / ".codehive" / "sessions" / f"{safe_id}.jsonl"
    return Path(settings.data_dir).resolve() / "sessions" / f"{safe_id}.jsonl"


class JsonlSessionStore:
    """Append-Only JSONL 会话存储，支持崩溃恢复、树状分支与并发写保护。"""

    def __init__(
        self,
        path: Path,
        *,
        session_id: str = "",
        conversation_id: str = "",
        workspace_id: str = "",
    ) -> None:
        self.path = Path(path)
        self.session_id = session_id or self.path.stem
        self._lock = threading.RLock()
        self.tree = SessionTree(session_id=self.session_id)
        # Header 在内存中的权威副本；对外返回真实版本 3 视图。
        self._header: dict[str, Any] = {}
        # 磁盘上是否已有 header 行。
        self._header_persisted = False
        # 当前磁盘 header 是否需要在下一次追加时重写（v1/v2/字段缺失）。
        self._header_needs_rewrite = False
        self._provided_conversation_id = str(conversation_id or "")
        self._provided_workspace_id = str(workspace_id or "")
        self._load_existing()

    # ------------------------------------------------------------------
    # Header
    # ------------------------------------------------------------------
    def current_header(self) -> dict[str, Any]:
        """返回当前 header 的内存视图（始终为补齐后的 v3 形态）。"""
        with self._lock:
            return dict(self._header)

    @property
    def header(self) -> dict[str, Any]:
        """``current_header()`` 的属性别名，便于内部只读访问。"""
        return self.current_header()

    def _default_created_at(self) -> float:
        """旧文件没有 header 时，用文件 mtime 兜底创作时间。"""
        try:
            return float(self.path.stat().st_mtime)
        except OSError:
            return time.time()

    def _build_header(
        self,
        raw: dict[str, Any] | None,
        *,
        first_entry_created_at: float | None,
    ) -> dict[str, Any]:
        """把任意版本的 header 归一化为 v3，并补齐缺失字段。"""
        source = raw if isinstance(raw, dict) else {}
        try:
            raw_version = int(source.get("version") or 0)
        except (TypeError, ValueError):
            raw_version = 0
        created_at = source.get("created_at")
        try:
            created_at_value = float(created_at) if created_at is not None else 0.0
        except (TypeError, ValueError):
            created_at_value = 0.0
        if created_at_value <= 0:
            created_at_value = first_entry_created_at or self._default_created_at()
        return {
            "type": HEADER_TYPE,
            # 已知版本最高到 3；未来版本保留原版本号，避免只读端降级。
            "version": max(raw_version, HEADER_VERSION),
            "session_id": str(source.get("session_id") or self.session_id),
            "conversation_id": str(
                source.get("conversation_id") or self._provided_conversation_id or self.session_id
            ),
            "workspace_id": str(source.get("workspace_id") or self._provided_workspace_id or ""),
            "created_at": created_at_value,
        }

    def _header_requires_rewrite(self, raw: dict[str, Any] | None) -> bool:
        """判断磁盘 header 是否需要写回 v3（旧版本或必需字段缺失）。"""
        if not isinstance(raw, dict):
            return True
        try:
            version = int(raw.get("version") or 0)
        except (TypeError, ValueError):
            version = 0
        if version < HEADER_VERSION:
            return True
        return any(field not in raw for field in HEADER_REQUIRED_FIELDS)

    def _load_existing(self) -> None:
        with self._lock:
            first_entry_created_at: float | None = None
            raw_header: dict[str, Any] | None = None
            saw_content = False
            if self.path.is_file():
                text = self.path.read_text(encoding="utf-8", errors="replace")
                saw_content = bool(text.strip())
                for raw_line in text.splitlines():
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        # 崩溃恢复：损坏行跳过，不影响其余节点回放。
                        saw_content = True
                        continue
                    if not isinstance(data, dict):
                        saw_content = True
                        continue
                    # Header 行不参与节点树，只记录首个 header 作为迁移输入。
                    if _is_header_record(data):
                        if raw_header is None:
                            raw_header = data
                        continue
                    if not str(data.get("id") or "").strip():
                        saw_content = True
                        continue
                    payload = data.get("payload")
                    if (
                        data.get("kind") == "custom"
                        and isinstance(payload, dict)
                        and payload.get("type") == "branch_cursor"
                    ):
                        try:
                            raw_target = payload.get("target_entry_id")
                            if raw_target is None:
                                self.tree.branch(None)
                            elif isinstance(raw_target, str) and raw_target.strip():
                                self.tree.branch(raw_target)
                            else:
                                raise ValueError(f"invalid target_entry_id: {raw_target!r}")
                        except (KeyError, TypeError, ValueError) as exc:
                            logger.warning("Skip corrupted branch_cursor in %s: %s", self.path, exc)
                        continue
                    # 节点书签是元数据记录：回放时只恢复 label，不进入树列表，
                    # 也不移动活跃游标（与写入端语义一致）。
                    if (
                        data.get("kind") == "custom"
                        and isinstance(payload, dict)
                        and payload.get("type") == "node_label"
                    ):
                        target = str(payload.get("target_entry_id") or "")
                        if target:
                            self.tree.apply_label(target, payload.get("label"))
                        continue
                    try:
                        entry = SessionEntry.from_dict(data)
                    except (KeyError, TypeError, ValueError):
                        saw_content = True
                        continue
                    if first_entry_created_at is None:
                        first_entry_created_at = entry.created_at
                    # session_info 是会话/里程碑注释，不属于当前分支。
                    self.tree.load_entry(entry, advance_leaf=entry.kind != "session_info")

            self._header = self._build_header(
                raw_header, first_entry_created_at=first_entry_created_at
            )
            if raw_header is None:
                self._header_persisted = False
                # 空文件无需迁移；已有内容但缺 header 时下次追加前补写。
                self._header_needs_rewrite = saw_content
            else:
                self._header_persisted = True
                self._header_needs_rewrite = self._header_requires_rewrite(raw_header)

    def _rewrite_with_header_v3(self) -> None:
        """在不丢节点的前提下把磁盘文件重写为首行 v3 header。

        采用“同目录临时文件 + ``os.replace``”原子替换，避免迁移过程中崩溃
        留下半截文件；迁移只在追加路径发生，且受实例锁保护。
        """
        kept_lines: list[str] = []
        if self.path.is_file():
            for raw_line in self.path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    kept_lines.append(raw_line)
                    continue
                if _is_header_record(data):
                    continue
                kept_lines.append(raw_line)
        header_line = json.dumps(self._header, ensure_ascii=False)
        temp_path = self.path.with_name(f"{self.path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with temp_path.open("w", encoding="utf-8", newline="\n") as fp:
                fp.write(header_line + "\n")
                for line in kept_lines:
                    fp.write(line + "\n")
                fp.flush()
                os.fsync(fp.fileno())
            os.replace(temp_path, self.path)
        finally:
            if temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:
                    logger.warning("could not remove temp session file %s", temp_path)
        self._header_persisted = True
        self._header_needs_rewrite = False

    def _ensure_header_on_disk(self) -> None:
        """保证磁盘首行为 v3 header（新文件首写或旧文件迁移）。"""
        if self._header_persisted and not self._header_needs_rewrite:
            return
        if not self.path.is_file() or self.path.stat().st_size <= 0:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("w", encoding="utf-8", newline="\n") as fp:
                fp.write(json.dumps(self._header, ensure_ascii=False) + "\n")
                fp.flush()
                os.fsync(fp.fileno())
            self._header_persisted = True
            self._header_needs_rewrite = False
            return
        self._rewrite_with_header_v3()

    # ------------------------------------------------------------------
    # 节点写入
    # ------------------------------------------------------------------
    def append(
        self,
        kind: EntryKind,
        payload: dict[str, Any],
        *,
        parent_id: str | None = None,
        entry_id: str | None = None,
    ) -> SessionEntry:
        with self._lock:
            entry = self.tree.append(kind, payload, parent_id=parent_id, entry_id=entry_id)
            self._write_line(entry)
            return entry

    def append_message(self, message: Any, *, parent_id: str | None = None) -> SessionEntry:
        with self._lock:
            entry = self.tree.append_message(message, parent_id=parent_id)
            self._write_line(entry)
            return entry

    def append_compaction(
        self,
        *,
        summary: str,
        first_kept_entry_id: str,
        tokens_before: int = 0,
        file_ops: dict[str, Any] | None = None,
        parent_id: str | None = None,
    ) -> SessionEntry:
        with self._lock:
            entry = self.tree.append_compaction(
                summary=summary,
                first_kept_entry_id=first_kept_entry_id,
                tokens_before=tokens_before,
                file_ops=file_ops,
                parent_id=parent_id,
            )
            self._write_line(entry)
            return entry

    def append_context_edit(
        self,
        *,
        target_message_id: str,
        replacement: str | None = None,
        parent_id: str | None = None,
    ) -> SessionEntry:
        """持久化一条 append-only 上下文编辑（``replacement=None`` 表示省略）。"""
        with self._lock:
            entry = self.tree.append_context_edit(
                target_message_id=target_message_id,
                replacement=replacement,
                parent_id=parent_id,
            )
            self._write_line(entry)
            return entry

    def append_session_info(
        self,
        *,
        title: Any,
        description: Any = "",
        parent_id: str | None = None,
    ) -> SessionEntry:
        """追加命名节点（会话/里程碑），返回新节点。"""
        with self._lock:
            entry = self.tree.append_session_info(
                title=title, description=description, parent_id=parent_id
            )
            self._write_line(entry)
            return entry

    # ------------------------------------------------------------------
    # 节点书签
    # ------------------------------------------------------------------
    def set_entry_label(self, entry_id: str, label: Any) -> str:
        """设置或清除节点书签；``label`` 为空表示清除。返回规范化后的标签。"""
        with self._lock:
            target = str(entry_id or "")
            if not self.tree.has_entry(target):
                raise KeyError(f"entry not found: {target}")
            record = self.tree.append_label_record(target, label)
            self._write_line(record)
            return self.tree.label_for(target)

    def entry_label(self, entry_id: str) -> str:
        """读取节点当前书签（无书签返回空串）。"""
        with self._lock:
            return self.tree.label_for(entry_id)

    def branch(self, target_entry_id: str | None) -> str | None:
        with self._lock:
            leaf = self.tree.branch(target_entry_id)
            cursor_entry = SessionEntry(
                id=f"br-{uuid.uuid4().hex[:10]}",
                parent_id=leaf,
                seq=len(self.tree.entries) + 1,
                kind="custom",
                payload={"type": "branch_cursor", "target_entry_id": leaf},
            )
            self._write_line(cursor_entry)
            return leaf

    def _write_line(self, entry: SessionEntry) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(entry.to_dict(), ensure_ascii=False) + "\n"
        with self._lock:
            # 首次写入或旧版本迁移：先保证文件以 v3 header 开头，再追加节点。
            self._ensure_header_on_disk()
            with self.path.open("a", encoding="utf-8", newline="\n") as fp:
                fp.write(line)
                fp.flush()
