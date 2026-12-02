"""工作区时光机与检查点回滚服务（Workspace Checkpoint Service）。

为每次代码写入（edit_file / write_file / apply_patch）提供毫秒级、零侵入的
修改前现场快照，支持按轮次或步骤一键无损撤销还原文件。
快照存放于工作区的 ``.codehive/checkpoints/<conversation_id>/`` 目录中，不污染 Git 历史。
"""

from __future__ import annotations

import json
import logging
import os
import posixpath
import re
import tempfile
import threading
import time
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from app.core.security import (
    PathEscapeError,
    is_binary_bytes,
    is_write_protected_relative_path,
    resolve_within,
)

logger = logging.getLogger(__name__)

# 保护同一轮次检查点并发读写时的原子更新，防止首写前快照被竞态覆盖。
_TURN_LOCK = threading.RLock()


@dataclass(frozen=True)
class FileSnapshot:
    """单个文件在检查点时刻的磁盘快照。"""

    path: str
    existed: bool
    content: str = ""


# 仅允许安全字母数字与连字符/下划线检查点 ID，阻断任何路径字符（. / \ 等）穿越
_VALID_CHECKPOINT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{2,80}$")


def _checkpoint_dir(root: Path, conversation_id: str) -> Path:
    directory = root / ".codehive" / "checkpoints" / str(conversation_id)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _resolve_checkpoint_file(root: Path, conversation_id: str, checkpoint_id: str) -> Path:
    cleaned = str(checkpoint_id or "").strip()
    if not _VALID_CHECKPOINT_ID_RE.match(cleaned):
        raise ValueError(f"invalid checkpoint_id: {checkpoint_id!r}")
    cp_dir = _checkpoint_dir(root, conversation_id)
    try:
        return resolve_within(cp_dir, f"{cleaned}.json")
    except PathEscapeError as exc:
        raise ValueError(f"invalid checkpoint_id: {checkpoint_id!r}") from exc


def _normalize_rel_path(rel_path: str) -> str:
    """规范化相对路径：统一使用 ``/`` 分隔符并去除前导 ``./``。

    保留前导 ``/`` 与 ``..`` 段，以便后续 ``resolve_within`` 仍能准确拦截越界路径。
    """
    cleaned = str(rel_path or "").strip().replace("\\", "/")
    if not cleaned:
        return ""
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned:
        return ""
    if "\x00" in cleaned:
        return cleaned
    normalized = posixpath.normpath(cleaned)
    if normalized in ("", "."):
        return ""
    return normalized


def _capture_file_snapshot(root: Path, rel_path: str) -> FileSnapshot | None:
    """安全读取工作区内指定路径此刻的磁盘快照，越界或读取失败时返回 None。"""
    try:
        resolved_root = root.expanduser().resolve()
        target = resolve_within(root, rel_path)
        if target == resolved_root or target.is_dir():
            return None
        if target.exists() and target.is_file():
            raw_bytes = target.read_bytes()
            if is_binary_bytes(raw_bytes):
                return None
            # 按原始字节解码读取，避免跨平台文本模式将 CRLF 隐式改写为 LF。
            try:
                content = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                return None
            return FileSnapshot(path=rel_path, existed=True, content=content)
        return FileSnapshot(path=rel_path, existed=False, content="")
    except (PathEscapeError, OSError) as exc:
        logger.warning("failed to snapshot %s: %s", rel_path, exc)
        return None


def _read_checkpoint_json(cp_file: Path) -> dict[str, Any]:
    """读取并解析检查点 JSON 文件。"""
    try:
        data = json.loads(cp_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Failed to read checkpoint: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"Invalid checkpoint payload in {cp_file.name}")
    return data


def _write_checkpoint_json(cp_file: Path, data: dict[str, Any]) -> None:
    """将检查点数据以同目录临时文件 + 原子替换的方式落盘，避免崩溃半写入。"""
    cp_file.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{cp_file.stem}.",
        suffix=".tmp",
        dir=str(cp_file.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fp:
            fp.write(payload)
            fp.flush()
        os.replace(tmp_path, cp_file)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _sync_hot_graph(root: Path, rel_path: str, *, existed: bool) -> None:
    """恢复单个文件后安全同步热层知识图谱，热层异常绝不阻断文件恢复流程。"""
    try:
        from app.kb.hot_graph import get_hot_graph

        hot_graph = get_hot_graph()
        if existed:
            hot_graph.update_file(root, rel_path)
        else:
            hot_graph.remove_file(root, rel_path)
    except Exception as exc:
        logger.warning("failed to sync hot graph after restoring %s: %s", rel_path, exc)


def create_checkpoint(
    root: Path,
    conversation_id: str,
    paths: list[str],
    label: str = "",
) -> str:
    """在文件修改前记录受影响文件的步骤级（step）现场快照。

    返回 checkpoint_id。
    """
    cp_id = f"cp-{uuid.uuid4().hex[:10]}"
    snapshots: list[FileSnapshot] = []

    for rel_path in sorted(dict.fromkeys(paths)):
        snapshot = _capture_file_snapshot(root, rel_path)
        if snapshot is not None:
            snapshots.append(snapshot)

    data: dict[str, Any] = {
        "id": cp_id,
        "conversation_id": str(conversation_id),
        "kind": "step",
        "created_at": time.time(),
        "label": label or f"Modified {len(paths)} file(s)",
        "files": [asdict(s) for s in snapshots],
    }

    cp_file = _checkpoint_dir(root, conversation_id) / f"{cp_id}.json"
    try:
        _write_checkpoint_json(cp_file, data)
    except OSError as exc:
        logger.error("failed to save checkpoint %s: %s", cp_id, exc)

    return cp_id


def start_turn_checkpoint(
    root: Path,
    conversation_id: str,
    *,
    turn_id: str | None = None,
    label: str = "",
) -> str:
    """开启一轮（Turn）级别的增量检查点，初始文件快照列表为空。

    返回 ``cp-turn-...`` 检查点标识。
    """
    cp_id = f"cp-turn-{uuid.uuid4().hex[:8]}"
    resolved_turn_id = turn_id or uuid.uuid4().hex[:10]
    data: dict[str, Any] = {
        "id": cp_id,
        "conversation_id": str(conversation_id),
        "kind": "turn",
        "turn_id": resolved_turn_id,
        "created_at": time.time(),
        "label": label,
        "files": [],
    }

    cp_file = _checkpoint_dir(root, conversation_id) / f"{cp_id}.json"
    try:
        _write_checkpoint_json(cp_file, data)
    except OSError as exc:
        logger.error("failed to save turn checkpoint %s: %s", cp_id, exc)

    return cp_id


def record_turn_file_before_write(
    root: Path,
    conversation_id: str,
    turn_checkpoint_id: str,
    paths: Sequence[str],
) -> list[str]:
    """在轮次内写入文件前追加未记录过的原始现场，保持首写前状态不被后续修改覆盖。

    返回本轮截至目前累计记录的相对路径列表。
    """
    cp_file = _resolve_checkpoint_file(root, conversation_id, turn_checkpoint_id)
    with _TURN_LOCK:
        if not cp_file.exists():
            raise FileNotFoundError(f"Checkpoint not found: {turn_checkpoint_id}")

        data = _read_checkpoint_json(cp_file)
        raw_files = data.get("files")
        files_data: list[dict[str, Any]] = (
            [entry for entry in raw_files if isinstance(entry, dict)]
            if isinstance(raw_files, list)
            else []
        )
        # 基于规范化路径建立去重索引，保证同一文件多次编辑仅保留第 1 次写入前的现场。
        recorded_paths = {
            _normalize_rel_path(str(entry["path"])) for entry in files_data if entry.get("path")
        }

        changed = False
        for raw_path in paths:
            norm_path = _normalize_rel_path(raw_path)
            if not norm_path or norm_path in recorded_paths:
                continue
            snapshot = _capture_file_snapshot(root, norm_path)
            if snapshot is None:
                continue
            files_data.append(asdict(snapshot))
            recorded_paths.add(norm_path)
            changed = True

        if changed:
            data["files"] = files_data
            try:
                _write_checkpoint_json(cp_file, data)
            except OSError as exc:
                logger.error("failed to update turn checkpoint %s: %s", turn_checkpoint_id, exc)

        return [str(entry["path"]) for entry in files_data if entry.get("path")]


def restore_checkpoint(
    root: Path,
    conversation_id: str,
    checkpoint_id: str,
) -> list[str]:
    """将工作区恢复至指定快照点的现场（兼容 step 与 turn 检查点）。

    返回恢复的文件路径列表。
    """
    cp_file = _resolve_checkpoint_file(root, conversation_id, checkpoint_id)
    if not cp_file.exists():
        raise FileNotFoundError(f"Checkpoint not found: {checkpoint_id}")

    data = _read_checkpoint_json(cp_file)

    restored: list[str] = []
    files_data = data.get("files", [])

    for entry in files_data:
        if not isinstance(entry, dict):
            continue
        rel_path = entry.get("path")
        existed = bool(entry.get("existed", False))
        content = entry.get("content", "")
        if not rel_path:
            continue

        try:
            target = resolve_within(root, rel_path)
            # 快照文件可以被仓库内工具写入：恢复前必须同时校验快照里记录的
            # 原始路径与解析后的真实相对路径，避免借快照改写 .env/.git 等。
            resolved_rel = target.relative_to(root.resolve()).as_posix()
            if is_write_protected_relative_path(rel_path) or is_write_protected_relative_path(
                resolved_rel
            ):
                logger.warning(
                    "skip restoring protected path %s from checkpoint %s",
                    rel_path,
                    checkpoint_id,
                )
                continue
            if existed:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8", newline="")
                restored.append(rel_path)
                _sync_hot_graph(root, rel_path, existed=True)
            elif target.exists():
                target.unlink()
                restored.append(rel_path)
                _sync_hot_graph(root, rel_path, existed=False)
        except (PathEscapeError, OSError, ValueError) as exc:
            logger.error("failed to restore file %s from checkpoint: %s", rel_path, exc)

    return restored


def list_checkpoints(
    root: Path,
    conversation_id: str,
    *,
    kind: str | None = None,
) -> list[dict[str, Any]]:
    """列出当前会话的所有历史检查点（按 created_at 降序，同时间戳按文件名降序）。"""
    cp_dir = _checkpoint_dir(root, conversation_id)
    collected: list[tuple[float, str, dict[str, Any]]] = []

    try:
        for file in cp_dir.glob("cp-*.json"):
            try:
                item = json.loads(file.read_text(encoding="utf-8"))
                if not isinstance(item, dict):
                    continue
                item_kind = item.get("kind") or "step"
                if kind is not None and item_kind != kind:
                    continue
                raw_files = item.get("files") or []
                file_paths = [
                    f.get("path") for f in raw_files if isinstance(f, dict) and f.get("path")
                ]
                created_at = item.get("created_at")
                sort_ts = float(created_at) if isinstance(created_at, (int, float)) else 0.0
                collected.append(
                    (
                        sort_ts,
                        file.name,
                        {
                            "id": item.get("id"),
                            "created_at": created_at,
                            "label": item.get("label"),
                            "file_count": len(raw_files),
                            "files": file_paths,
                            "kind": item_kind,
                            "turn_id": item.get("turn_id"),
                        },
                    )
                )
            except Exception:
                continue
    except OSError:
        pass

    collected.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
    return [entry for _, _, entry in collected]
