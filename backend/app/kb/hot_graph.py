"""双速实时代码知识图谱：热层内存叠加（Hot Graph Overlay）与防抖冷层调度器。

在 Coding Agent 改完代码的毫秒级时间内，用 tree-sitter 同步刷新单文件符号与出边关系，
让紧随其后的 ``explore()`` 调用立即看到最新行号、新增符号与未入库新文件；同时通过
``DebouncedIndexScheduler`` 将高频写盘事件防抖合并，异步触发冷层完整入库刷新。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from app.core.config import settings
from app.core.security import PathEscapeError, is_binary_bytes, resolve_within
from app.kb.models import ParsedFile, ParsedRelation
from app.kb.registry import plugin_for_path

logger = logging.getLogger(__name__)

# 固定命名空间，保证热层文件与符号 ID 跨次解析完全确定。
_HOT_UUID_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://codehive.dev/hot-graph")


def _norm_root(root: Path | str) -> str:
    """将工作区根路径规范化为统一的 POSIX 字符串表示。"""
    raw = str(root or "").strip()
    if not raw:
        return "."
    try:
        resolved = Path(raw).expanduser().resolve()
        text = resolved.as_posix()
    except OSError:
        text = raw.replace("\\", "/")
    # 根目录 "/" 保留单个斜杠，其余路径去掉末尾多余斜杠。
    return "/" if text == "/" else text.rstrip("/")


def _norm_path(path: str) -> str:
    """将相对路径规范化为统一 POSIX 格式，去除前导 ``./`` 与多余斜杠。"""
    cleaned = str(path or "").strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.lstrip("/")
    # 保留 ".." 片段，使后续 resolve_within 仍能正确拦截越权逃逸路径。
    parts = [part for part in cleaned.split("/") if part and part != "."]
    return "/".join(parts)


def _decode_bytes(data: bytes) -> str:
    """按 UTF-8 -> GBK -> UTF-8(replace) 顺序解码源码字节流。"""
    for encoding in ("utf-8", "gbk"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _normalized_text_hash(text: str) -> str:
    """计算消除 CRLF/LF 差异后的源码文本哈希，兼容跨平台换行写盘。"""
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def _path_matches_filter(file_path: str, filter_path: str) -> bool:
    """判断规范化文件路径是否命中给定路径或目录前缀过滤条件。"""
    if not filter_path:
        return True
    prefix = filter_path.rstrip("/")
    return (
        file_path == prefix
        or file_path.endswith("/" + prefix)
        or file_path.startswith(prefix + "/")
    )


def _coerce_uuid(value: uuid.UUID | str) -> uuid.UUID:
    """将工作区标识统一转换为 UUID 实例。"""
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


@dataclass(slots=True)
class HotFileSnapshot:
    """单文件在热层中的最新快照。"""

    path: str
    mtime_ns: int
    content_hash: str
    parsed: ParsedFile | None
    updated_at: float


@dataclass(slots=True)
class HotSymbol:
    """热层解析出的内存符号，属性接口兼容 ``app.models.index.Symbol``。"""

    id: uuid.UUID
    file_id: uuid.UUID
    name: str
    qualified_name: str
    kind: str
    start_line: int
    end_line: int
    signature: str | None = None
    docstring: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    language: str = ""
    index_job_id: uuid.UUID = field(default_factory=lambda: uuid.UUID(int=0))
    parent_symbol_id: uuid.UUID | None = None
    is_hot: bool = True


def _build_hot_symbols(
    ws_key: str,
    norm_path: str,
    parsed: ParsedFile | None,
) -> list[HotSymbol]:
    """从有效解析结果构造带有确定性 UUID5 的热层符号列表。"""
    if parsed is None or parsed.error is not None:
        return []
    file_id = uuid.uuid5(_HOT_UUID_NAMESPACE, f"file:{ws_key}:{norm_path}")
    symbols: list[HotSymbol] = []
    # 同文件同限定名（如 Java 重载方法）出现多次时附加序号保证 ID 唯一。
    seen_qualified: dict[str, int] = {}
    for sym in parsed.symbols:
        occurrence = seen_qualified.get(sym.qualified_name, 0)
        seen_qualified[sym.qualified_name] = occurrence + 1
        suffix = "" if occurrence == 0 else f"#{occurrence}"
        sym_id = uuid.uuid5(
            _HOT_UUID_NAMESPACE,
            f"symbol:{ws_key}:{norm_path}:{sym.qualified_name}{suffix}",
        )
        symbols.append(
            HotSymbol(
                id=sym_id,
                file_id=file_id,
                name=sym.name,
                qualified_name=sym.qualified_name,
                kind=sym.kind,
                start_line=sym.start_line,
                end_line=sym.end_line,
                signature=sym.signature,
                docstring=sym.docstring,
                meta=dict(sym.meta or {}),
                language=parsed.language,
                is_hot=True,
            )
        )
    return symbols


def _match_rank(symbol: HotSymbol, term: str, simple: str) -> int | None:
    """计算符号对搜索词的相关度分级（数值越小越相关），不匹配返回 None。"""
    if symbol.qualified_name == term:
        return 0
    if symbol.qualified_name.endswith("." + term):
        return 1
    if symbol.name == term:
        return 2
    if symbol.name == simple:
        return 3

    term_lower = term.lower()
    simple_lower = simple.lower()
    name_lower = symbol.name.lower()
    qname_lower = symbol.qualified_name.lower()

    if qname_lower == term_lower or name_lower == simple_lower:
        return 4
    if name_lower.startswith(simple_lower):
        return 5
    if simple_lower in name_lower or term_lower in qname_lower:
        return 6
    return None


class HotGraphOverlay:
    """按工作区隔离维护的热层代码知识图谱叠加层。"""

    def __init__(self) -> None:
        self._workspaces: dict[str, dict[str, HotFileSnapshot]] = {}
        self._symbols: dict[str, dict[str, list[HotSymbol]]] = {}
        self._text_hashes: dict[str, dict[str, str]] = {}
        self._lock = threading.RLock()

    def update_file(
        self,
        root: Path | str,
        rel_path: str,
        content: str | None = None,
    ) -> HotFileSnapshot:
        """同步读取并解析单个修改文件，更新热层快照与符号表。"""
        ws_key = _norm_root(root)
        norm_path = _norm_path(rel_path)
        if not norm_path:
            raise ValueError("rel_path must not be empty")

        root_path = Path(root)
        target = resolve_within(root_path, norm_path)

        parsed: ParsedFile | None = None
        text_hash = ""
        if content is None:
            if not target.is_file():
                raise FileNotFoundError(f"file does not exist: {norm_path}")
            stat = target.stat()
            mtime_ns = stat.st_mtime_ns
            data = target.read_bytes()[: settings.max_file_bytes]
            content_hash = hashlib.sha256(data).hexdigest()
            if not is_binary_bytes(data):
                text = _decode_bytes(data)
                text_hash = _normalized_text_hash(text)
                plugin = plugin_for_path(norm_path)
                if plugin is not None:
                    parsed = plugin.parse(norm_path, text)
        else:
            data = content.encode("utf-8")
            content_hash = hashlib.sha256(data).hexdigest()
            text_hash = _normalized_text_hash(content)
            mtime_ns = 0
            try:
                if target.is_file():
                    mtime_ns = target.stat().st_mtime_ns
            except OSError:
                mtime_ns = 0
            plugin = plugin_for_path(norm_path)
            if plugin is not None:
                parsed = plugin.parse(norm_path, content)

        snapshot = HotFileSnapshot(
            path=norm_path,
            mtime_ns=mtime_ns,
            content_hash=content_hash,
            parsed=parsed,
            updated_at=time.time(),
        )
        hot_symbols = _build_hot_symbols(ws_key, norm_path, parsed)

        with self._lock:
            ws_files = self._workspaces.setdefault(ws_key, {})
            ws_syms = self._symbols.setdefault(ws_key, {})
            ws_thashes = self._text_hashes.setdefault(ws_key, {})
            ws_files[norm_path] = snapshot
            ws_syms[norm_path] = hot_symbols
            if text_hash:
                ws_thashes[norm_path] = text_hash
            else:
                ws_thashes.pop(norm_path, None)
        return snapshot

    def remove_file(self, root: Path | str, rel_path: str) -> None:
        """从工作区热层移除已删除文件快照及其符号。"""
        ws_key = _norm_root(root)
        norm_path = _norm_path(rel_path)
        with self._lock:
            ws_files = self._workspaces.get(ws_key)
            if ws_files is not None:
                ws_files.pop(norm_path, None)
            ws_syms = self._symbols.get(ws_key)
            if ws_syms is not None:
                ws_syms.pop(norm_path, None)
            ws_thashes = self._text_hashes.get(ws_key)
            if ws_thashes is not None:
                ws_thashes.pop(norm_path, None)

    def clear_workspace(self, root: Path | str) -> None:
        """清空指定工作区在热层中的全部状态（如冷层全量索引完成后）。"""
        ws_key = _norm_root(root)
        with self._lock:
            self._workspaces.pop(ws_key, None)
            self._symbols.pop(ws_key, None)
            self._text_hashes.pop(ws_key, None)

    def dirty_paths(self, root: Path | str) -> set[str]:
        """返回工作区当前登记在热层中的所有脏文件相对路径集合。"""
        ws_key = _norm_root(root)
        with self._lock:
            ws_files = self._workspaces.get(ws_key)
            return set(ws_files.keys()) if ws_files else set()

    def get_file(self, root: Path | str, rel_path: str) -> HotFileSnapshot | None:
        """获取工作区内指定相对路径的热层快照。"""
        ws_key = _norm_root(root)
        norm_path = _norm_path(rel_path)
        with self._lock:
            ws_files = self._workspaces.get(ws_key)
            return ws_files.get(norm_path) if ws_files else None

    def has_valid_parsed(self, root: Path | str, rel_path: str) -> bool:
        """判断文件是否在热层拥有无语法错误的有效解析快照。"""
        snap = self.get_file(root, rel_path)
        return snap is not None and snap.parsed is not None and snap.parsed.error is None

    def is_snapshot_fresh(self, root: Path | str, rel_path: str) -> bool:
        """校验文件是否拥有有效热层快照且与当前磁盘内容一致。"""
        ws_key = _norm_root(root)
        norm_path = _norm_path(rel_path)
        with self._lock:
            snap = (self._workspaces.get(ws_key) or {}).get(norm_path)
            expected_text_hash = (self._text_hashes.get(ws_key) or {}).get(norm_path, "")
        if snap is None or snap.parsed is None or snap.parsed.error is not None:
            return False
        try:
            target = resolve_within(Path(root), snap.path)
        except (PathEscapeError, OSError, ValueError):
            return False
        if not target.is_file():
            return False
        try:
            data = target.read_bytes()[: settings.max_file_bytes]
        except OSError:
            return False
        if hashlib.sha256(data).hexdigest() == snap.content_hash:
            return True
        if expected_text_hash and not is_binary_bytes(data):
            return _normalized_text_hash(_decode_bytes(data)) == expected_text_hash
        return False

    def find_symbol_in_file(
        self,
        root: Path | str,
        rel_path: str,
        qualified_name: str,
    ) -> HotSymbol | None:
        """在指定热层有效文件中按限定名精确查找符号。"""
        ws_key = _norm_root(root)
        norm_path = _norm_path(rel_path)
        with self._lock:
            ws_syms = self._symbols.get(ws_key)
            if not ws_syms:
                return None
            file_syms = ws_syms.get(norm_path, [])
            for sym in file_syms:
                if sym.qualified_name == qualified_name:
                    return sym
        return None

    def lookup_symbols(
        self,
        root: Path | str,
        term: str,
        *,
        path: str | None = None,
        limit: int = 12,
    ) -> list[tuple[HotSymbol, str]]:
        """按精确限定名、短名及大小写不敏感子串检索热层符号，支持路径过滤。"""
        cleaned = str(term or "").strip().strip("`'\"")
        if not cleaned or limit <= 0:
            return []
        ws_key = _norm_root(root)
        norm_filter = _norm_path(path) if path else ""
        simple = cleaned.rsplit(".", 1)[-1]

        matches: list[tuple[int, str, int, HotSymbol, str]] = []
        with self._lock:
            ws_syms = self._symbols.get(ws_key)
            if not ws_syms:
                return []
            snapshot_items = list(ws_syms.items())

        for file_path, sym_list in snapshot_items:
            if norm_filter and not _path_matches_filter(file_path, norm_filter):
                continue
            for sym in sym_list:
                rank = _match_rank(sym, cleaned, simple)
                if rank is not None:
                    matches.append((rank, sym.qualified_name, sym.start_line, sym, file_path))

        matches.sort(key=lambda item: (item[0], item[1], item[2]))
        return [(item[3], item[4]) for item in matches[:limit]]

    def symbols_for_path(
        self,
        root: Path | str,
        path_prefix: str,
        *,
        limit: int = 60,
    ) -> list[tuple[HotSymbol, str]]:
        """按路径或目录前缀返回热层有效文件中的最新符号列表。"""
        norm_prefix = _norm_path(path_prefix)
        if not norm_prefix or limit <= 0:
            return []
        ws_key = _norm_root(root)

        collected: list[tuple[str, int, str, HotSymbol]] = []
        with self._lock:
            ws_syms = self._symbols.get(ws_key)
            if not ws_syms:
                return []
            snapshot_items = list(ws_syms.items())

        for file_path, sym_list in snapshot_items:
            if not _path_matches_filter(file_path, norm_prefix):
                continue
            for sym in sym_list:
                collected.append((file_path, sym.start_line, sym.qualified_name, sym))

        collected.sort(key=lambda item: (item[0], item[1], item[2]))
        return [(item[3], item[0]) for item in collected[:limit]]

    def file_relations(self, root: Path | str, rel_path: str) -> list[ParsedRelation]:
        """返回指定热层有效文件最新解析出的出边关系列表。"""
        snap = self.get_file(root, rel_path)
        if snap is None or snap.parsed is None or snap.parsed.error is not None:
            return []
        return list(snap.parsed.relations)


class DebouncedIndexScheduler:
    """防抖冷层索引调度器：合并高频改写并异步触发冷层增量入库。"""

    def __init__(
        self,
        *,
        on_flush: Callable[[uuid.UUID, Path, set[str]], Awaitable[None]] | None = None,
    ) -> None:
        self._on_flush = on_flush
        self._pending: dict[uuid.UUID, set[str]] = {}
        self._roots: dict[uuid.UUID, Path] = {}
        self._timers: dict[uuid.UUID, asyncio.TimerHandle] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._lock = threading.Lock()

    def set_on_flush(
        self,
        callback: Callable[[uuid.UUID, Path, set[str]], Awaitable[Any]] | None,
    ) -> None:
        """动态挂载或卸载防抖到期时的冷层增量刷新回调。"""
        with self._lock:
            self._on_flush = callback

    def mark_dirty(
        self,
        workspace_id: uuid.UUID | str,
        root: Path | str,
        rel_path: str,
        *,
        delay_s: float = 4.0,
    ) -> None:
        """登记工作区待刷新脏路径并重置防抖定时器。"""
        ws_id = _coerce_uuid(workspace_id)
        norm_path = _norm_path(rel_path)
        if not norm_path:
            return
        try:
            root_path = Path(root).expanduser().resolve()
        except OSError:
            root_path = Path(root)

        with self._lock:
            self._pending.setdefault(ws_id, set()).add(norm_path)
            self._roots[ws_id] = root_path
            old_timer = self._timers.pop(ws_id, None)
            if old_timer is not None:
                old_timer.cancel()

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # 同步上下文或无活跃事件循环时安全跳过定时调度，保留待刷新路径。
            return

        delay = max(0.0, float(delay_s))
        handle = loop.call_later(delay, self._schedule_flush, ws_id)
        with self._lock:
            # 若并发期间已被清空或重新取消，则避免覆盖或泄漏句柄。
            if ws_id in self._pending:
                old_after = self._timers.pop(ws_id, None)
                if old_after is not None:
                    old_after.cancel()
                self._timers[ws_id] = handle
            else:
                handle.cancel()

    def _schedule_flush(self, ws_id: uuid.UUID) -> None:
        """在事件循环定时器到期时派发异步 flush 任务。"""
        with self._lock:
            self._timers.pop(ws_id, None)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self.flush_now(ws_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def flush_now(self, workspace_id: uuid.UUID | str) -> set[str]:
        """取消定时器并原子取出待刷新脏路径，执行 ``on_flush`` 回调。"""
        ws_id = _coerce_uuid(workspace_id)
        with self._lock:
            handle = self._timers.pop(ws_id, None)
            if handle is not None:
                handle.cancel()
            paths = self._pending.pop(ws_id, set())
            root_path = self._roots.pop(ws_id, None)
            on_flush = self._on_flush

        if not paths:
            return set()

        if on_flush is None:
            logger.debug(
                "未配置 on_flush 回调，跳过冷层刷新: workspace=%s paths=%s",
                ws_id,
                sorted(paths),
            )
            return set(paths)

        target_root = root_path if root_path is not None else Path(".")
        try:
            await on_flush(ws_id, target_root, set(paths))
        except Exception:
            logger.warning(
                "防抖冷层刷新回调失败: workspace=%s paths=%s",
                ws_id,
                sorted(paths),
                exc_info=True,
            )
        return set(paths)

    def pending_paths(self, workspace_id: uuid.UUID | str) -> set[str]:
        """返回指定工作区当前排队等待冷层刷新的路径集合副本。"""
        ws_id = _coerce_uuid(workspace_id)
        with self._lock:
            return set(self._pending.get(ws_id, set()))

    def clear(self, workspace_id: uuid.UUID | str) -> None:
        """取消定时器并丢弃工作区的待刷新记录。"""
        ws_id = _coerce_uuid(workspace_id)
        with self._lock:
            handle = self._timers.pop(ws_id, None)
            if handle is not None:
                handle.cancel()
            self._pending.pop(ws_id, None)
            self._roots.pop(ws_id, None)


_hot_graph: HotGraphOverlay | None = None
_index_scheduler: DebouncedIndexScheduler | None = None
_global_lock = threading.Lock()


def get_hot_graph() -> HotGraphOverlay:
    """获取进程内全局共享的热层代码图谱叠加层单例。"""
    global _hot_graph
    if _hot_graph is None:
        with _global_lock:
            if _hot_graph is None:
                _hot_graph = HotGraphOverlay()
    return _hot_graph


def get_index_scheduler() -> DebouncedIndexScheduler:
    """获取进程内全局共享的防抖冷层索引调度器单例。"""
    global _index_scheduler
    if _index_scheduler is None:
        with _global_lock:
            if _index_scheduler is None:
                _index_scheduler = DebouncedIndexScheduler()
    return _index_scheduler
