"""工作区时光机与检查点回滚服务（Workspace Checkpoint Service）。

为每次代码写入（edit_file / write_file / apply_patch）提供毫秒级、零侵入的
修改前现场快照，支持按轮次或步骤一键无损撤销还原文件。
快照存放于工作区的 ``.codehive/checkpoints/<conversation_id>/`` 目录中，不污染 Git 历史。
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from app.core.security import PathEscapeError, resolve_within

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FileSnapshot:
    path: str
    existed: bool
    content: str = ""


@dataclass(frozen=True)
class Checkpoint:
    id: str
    conversation_id: str
    created_at: float
    label: str
    files: list[FileSnapshot]


def _checkpoint_dir(root: Path, conversation_id: str) -> Path:
    directory = root / ".codehive" / "checkpoints" / str(conversation_id)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def create_checkpoint(
    root: Path,
    conversation_id: str,
    paths: list[str],
    label: str = "",
) -> str:
    """在文件修改前记录受影响文件的现场快照。
    
    返回 checkpoint_id。
    """
    cp_id = f"cp-{uuid.uuid4().hex[:10]}"
    snapshots: list[FileSnapshot] = []

    for rel_path in sorted(dict.fromkeys(paths)):
        try:
            target = resolve_within(root, rel_path)
            if target.exists() and target.is_file():
                content = target.read_text(encoding="utf-8", errors="replace")
                snapshots.append(FileSnapshot(path=rel_path, existed=True, content=content))
            else:
                snapshots.append(FileSnapshot(path=rel_path, existed=False, content=""))
        except (PathEscapeError, OSError) as exc:
            logger.warning("failed to snapshot %s: %s", rel_path, exc)

    data = {
        "id": cp_id,
        "conversation_id": str(conversation_id),
        "created_at": time.time(),
        "label": label or f"Modified {len(paths)} file(s)",
        "files": [asdict(s) for s in snapshots],
    }

    cp_file = _checkpoint_dir(root, conversation_id) / f"{cp_id}.json"
    try:
        cp_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        logger.error("failed to save checkpoint %s: %s", cp_id, exc)

    return cp_id


def restore_checkpoint(
    root: Path,
    conversation_id: str,
    checkpoint_id: str,
) -> list[str]:
    """将工作区恢复至指定快照点的现场。
    
    返回恢复的文件路径列表。
    """
    cp_file = _checkpoint_dir(root, conversation_id) / f"{checkpoint_id}.json"
    if not cp_file.exists():
        raise FileNotFoundError(f"Checkpoint not found: {checkpoint_id}")

    try:
        data = json.loads(cp_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Failed to read checkpoint: {exc}") from exc

    restored: list[str] = []
    files_data = data.get("files", [])

    for entry in files_data:
        rel_path = entry.get("path")
        existed = entry.get("existed", False)
        content = entry.get("content", "")
        if not rel_path:
            continue

        try:
            target = resolve_within(root, rel_path)
            if existed:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
                restored.append(rel_path)
            elif target.exists():
                target.unlink()
                restored.append(rel_path)
        except (PathEscapeError, OSError) as exc:
            logger.error("failed to restore file %s from checkpoint: %s", rel_path, exc)

    return restored


def list_checkpoints(root: Path, conversation_id: str) -> list[dict[str, Any]]:
    """列出当前会话的所有历史检查点（按时间降序）。"""
    cp_dir = _checkpoint_dir(root, conversation_id)
    results: list[dict[str, Any]] = []

    try:
        for file in sorted(cp_dir.glob("cp-*.json"), reverse=True):
            try:
                item = json.loads(file.read_text(encoding="utf-8"))
                results.append({
                    "id": item.get("id"),
                    "created_at": item.get("created_at"),
                    "label": item.get("label"),
                    "file_count": len(item.get("files", [])),
                    "files": [f.get("path") for f in item.get("files", [])],
                })
            except Exception:
                continue
    except OSError:
        pass

    return results
