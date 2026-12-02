"""会话树 UTF-8 JSONL 持久化存储。"""

from __future__ import annotations

import json
import logging
import threading
import uuid
from pathlib import Path
from typing import Any

from app.core.config import settings

from .tree import EntryKind, SessionEntry, SessionTree

logger = logging.getLogger(__name__)


def default_session_file(session_id: str, *, workspace_root: Path | None = None) -> Path:
    """解析会话 JSONL 文件路径（优先落在工作区 ``.codehive/sessions``）。"""
    safe_id = "".join(ch for ch in str(session_id) if ch.isalnum() or ch in {"-", "_"}) or "default"
    if workspace_root is not None:
        return Path(workspace_root).resolve() / ".codehive" / "sessions" / f"{safe_id}.jsonl"
    return Path(settings.data_dir).resolve() / "sessions" / f"{safe_id}.jsonl"


class JsonlSessionStore:
    """Append-Only JSONL 会话存储，支持崩溃恢复、树状分支与并发写保护。"""

    def __init__(self, path: Path, *, session_id: str = "") -> None:
        self.path = Path(path)
        self.session_id = session_id or self.path.stem
        self._lock = threading.RLock()
        self.tree = SessionTree(session_id=self.session_id)
        self._load_existing()

    def _load_existing(self) -> None:
        with self._lock:
            if not self.path.is_file():
                return
            for raw_line in self.path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(data, dict) or not str(data.get("id") or "").strip():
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
                try:
                    entry = SessionEntry.from_dict(data)
                except (KeyError, TypeError, ValueError):
                    continue
                self.tree.load_entry(entry)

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
        with self.path.open("a", encoding="utf-8", newline="\n") as fp:
            fp.write(line)
            fp.flush()
