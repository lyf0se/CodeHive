"""工作执行根目录（ExecutionRoot）抽象与会话级绑定注册表。

为 Coding Agent 的工具执行、检查点回滚与热层知识图谱提供统一的工作目录抽象，
支持主工作区（workspace）与会话隔离分支工作树（worktree）的透明切换与路径防逃逸校验。
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from app.core.security import resolve_within

# 会话绑定的全局内存注册表及可重入互斥锁（支持多线程/异步并发读写）。
_REGISTRY_LOCK = threading.RLock()
_EXECUTION_ROOTS: dict[str, ExecutionRoot] = {}


def _normalize_conversation_id(conversation_id: uuid.UUID | str) -> str:
    """将会话标识规范化为稳定的注册表键字符串。

    对可解析为 UUID 的字符串统一标准化为连字符小写格式，避免 UUID 实例与不同字符串形式产生键漂移；
    对非 UUID 测试标识则保留去空白后的原始文本。
    """
    if isinstance(conversation_id, uuid.UUID):
        return str(conversation_id)
    raw = str(conversation_id).strip()
    if not raw:
        raise ValueError("conversation_id 不能为空")
    try:
        return str(uuid.UUID(raw))
    except ValueError:
        return raw


def _coerce_optional_uuid(value: uuid.UUID | str | None) -> uuid.UUID | None:
    """尽可能将会话或工作区标识转为 UUID，非 UUID 字符串安全返回 None。"""
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return value
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class ExecutionRoot:
    """Coding Agent 单次执行所绑定的工作根目录描述。"""

    root_path: Path
    kind: Literal["workspace", "worktree"] = "workspace"
    workspace_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    branch: str = ""

    def __post_init__(self) -> None:
        # 兼容调用方传入字符串路径的场景，确保持有 Path 实例以适配 resolve_within。
        if not isinstance(self.root_path, Path):
            object.__setattr__(self, "root_path", Path(self.root_path))
        if self.kind not in ("workspace", "worktree"):
            raise ValueError(f"不支持的执行根目录类型: {self.kind!r}")

    def resolve(self, rel_path: str) -> Path:
        """在当前执行根目录下解析相对路径，并拒绝任何路径逃逸。"""
        return resolve_within(self.root_path, rel_path)

    def as_str(self) -> str:
        """返回执行根目录的字符串路径表示。"""
        return str(self.root_path)

    def exists(self) -> bool:
        """检查执行根目录是否存在且为有效目录。"""
        return self.root_path.exists() and self.root_path.is_dir()

    def to_dict(self) -> dict[str, Any]:
        """导出可 JSON 序列化的执行根目录描述字典。"""
        return {
            "root_path": str(self.root_path),
            "kind": self.kind,
            "workspace_id": str(self.workspace_id) if self.workspace_id is not None else None,
            "conversation_id": (
                str(self.conversation_id) if self.conversation_id is not None else None
            ),
            "branch": self.branch,
            "exists": self.exists(),
        }


def bind_execution_root(
    conversation_id: uuid.UUID | str,
    execution_root: ExecutionRoot,
) -> ExecutionRoot:
    """将指定会话绑定到给定的工作执行根目录。"""
    key = _normalize_conversation_id(conversation_id)
    with _REGISTRY_LOCK:
        _EXECUTION_ROOTS[key] = execution_root
    return execution_root


def unbind_execution_root(conversation_id: uuid.UUID | str) -> bool:
    """解除指定会话的执行根目录绑定，若此前存在绑定则返回 True。"""
    raw = str(conversation_id).strip() if conversation_id is not None else ""
    if not raw:
        return False
    key = _normalize_conversation_id(raw)
    with _REGISTRY_LOCK:
        return _EXECUTION_ROOTS.pop(key, None) is not None


def get_bound_execution_root(conversation_id: uuid.UUID | str) -> ExecutionRoot | None:
    """查询指定会话当前绑定的执行根目录，未绑定时返回 None。"""
    raw = str(conversation_id).strip() if conversation_id is not None else ""
    if not raw:
        return None
    key = _normalize_conversation_id(raw)
    with _REGISTRY_LOCK:
        return _EXECUTION_ROOTS.get(key)


def clear_execution_roots() -> None:
    """清空全部会话执行根目录绑定记录（主要用于测试隔离清理）。"""
    with _REGISTRY_LOCK:
        _EXECUTION_ROOTS.clear()


def resolve_execution_root(
    workspace_root: Path | str,
    *,
    workspace_id: uuid.UUID | None = None,
    conversation_id: uuid.UUID | str | None = None,
) -> ExecutionRoot:
    """解析当前应当使用的工作执行根目录。

    若 ``conversation_id`` 已绑定且目标目录仍存在于磁盘，则返回绑定的隔离根（如 worktree）；
    否则安全回退至指向 ``workspace_root`` 的主工作区 ``ExecutionRoot``。
    """
    if conversation_id is not None:
        bound = get_bound_execution_root(conversation_id)
        if bound is not None and bound.exists():
            return bound

    return ExecutionRoot(
        root_path=Path(workspace_root),
        kind="workspace",
        workspace_id=workspace_id,
        conversation_id=_coerce_optional_uuid(conversation_id),
        branch="",
    )
