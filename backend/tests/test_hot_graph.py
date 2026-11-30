"""双速实时代码知识图谱（HotGraphOverlay + DebouncedIndexScheduler + explore 叠加）单元测试。"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.security import PathEscapeError
from app.kb import explore as explore_mod
from app.kb.explore import explore
from app.kb.hot_graph import (
    DebouncedIndexScheduler,
    HotFileSnapshot,
    HotGraphOverlay,
    HotSymbol,
    _norm_path,
    _norm_root,
    get_hot_graph,
    get_index_scheduler,
)
from app.models.index import Relation, RepoFile, Symbol


# ---------------------------------------------------------------------------
# 内存 Fake AsyncSession：完整支撑 explore() 内部 SQLAlchemy 查询
# ---------------------------------------------------------------------------


class _FakeResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return list(self._rows)

    def scalars(self) -> list[Any]:
        return list(self._rows)


@dataclass
class _FakeMemoryStore:
    """保存模拟 DB 表行，供 FakeAsyncSession 按查询意图返回真实记录。"""

    files: list[RepoFile] = field(default_factory=list)
    symbols: list[Symbol] = field(default_factory=list)
    relations: list[Relation] = field(default_factory=list)


class FakeAsyncSession:
    """轻量内存 AsyncSession 桩，覆盖 explore() 使用的所有 ORM 查询模式。"""

    def __init__(self, store: _FakeMemoryStore) -> None:
        self.store = store
        self.queries: list[str] = []

    def _file_map(self) -> dict[uuid.UUID, RepoFile]:
        return {item.id: item for item in self.store.files}

    def _symbol_map(self) -> dict[uuid.UUID, Symbol]:
        return {item.id: item for item in self.store.symbols}

    async def execute(self, statement: Any) -> _FakeResult:
        compiled = statement.compile()
        sql = str(compiled)
        params = dict(compiled.params or {})
        self.queries.append(sql)

        descs = getattr(statement, "column_descriptions", [])
        entities = [desc.get("entity") for desc in descs]
        exprs = [desc.get("name") for desc in descs]

        # 1. _lookup_symbols 或 explicit_path 的 select(Symbol, RepoFile.path)
        if len(entities) == 2 and entities[0] is Symbol and exprs[1] == "path":
            files_by_id = self._file_map()
            rows: list[tuple[Symbol, str]] = []
            # 从编译参数提取检索条件。
            if "file_id" in sql:
                allowed_ids = {
                    val
                    for key, val in params.items()
                    if key.startswith("file_id") and val is not None
                }
                # 兼容 IN 多参数展开
                for key, val in params.items():
                    if "file_id" in key:
                        if isinstance(val, (list, tuple, set)):
                            allowed_ids.update(val)
                        elif val is not None:
                            allowed_ids.add(val)
                for sym in self.store.symbols:
                    if sym.file_id in allowed_ids and sym.file_id in files_by_id:
                        rows.append((sym, files_by_id[sym.file_id].path))
                rows.sort(key=lambda item: item[0].start_line)
                return _FakeResult(rows)

            if "qualified_name" in sql and "ILIKE" not in sql.upper() and "LIKE" not in sql.upper():
                q_term = str(params.get("qualified_name_1", ""))
                n_term = str(params.get("name_1", ""))
                for sym in self.store.symbols:
                    if sym.qualified_name == q_term or sym.name == n_term:
                        file_row = files_by_id.get(sym.file_id)
                        if file_row is not None:
                            rows.append((sym, file_row.path))
                rows.sort(
                    key=lambda item: (
                        0 if item[0].qualified_name == q_term else 1,
                        item[0].qualified_name,
                    )
                )
                return _FakeResult(rows)

            # 模糊 LIKE/ILIKE 查询
            like_values = [
                str(val).strip("%").lower()
                for key, val in params.items()
                if ("name" in key or "qualified_name" in key) and isinstance(val, str)
            ]
            for sym in self.store.symbols:
                if any(
                    pattern in sym.name.lower() or pattern in sym.qualified_name.lower()
                    for pattern in like_values
                    if pattern
                ):
                    file_row = files_by_id.get(sym.file_id)
                    if file_row is not None:
                        rows.append((sym, file_row.path))
            rows.sort(key=lambda item: (item[0].name, item[0].qualified_name))
            return _FakeResult(rows)

        # 2. symbol_paths: select(Symbol.id, RepoFile.path)
        if len(exprs) == 2 and exprs == ["id", "path"]:
            files_by_id = self._file_map()
            target_ids = _extract_uuid_params(params)
            rows_p = [
                (sym.id, files_by_id[sym.file_id].path)
                for sym in self.store.symbols
                if (not target_ids or sym.id in target_ids) and sym.file_id in files_by_id
            ]
            return _FakeResult(rows_p)

        # 3. select(Symbol) (load_symbols)
        if entities == [Symbol]:
            target_ids = _extract_uuid_params(params)
            matched = [sym for sym in self.store.symbols if not target_ids or sym.id in target_ids]
            return _FakeResult(matched)

        # 4. select(RepoFile) (explicit_path 或 _freshness)
        if entities == [RepoFile]:
            str_vals = [
                val for key, val in params.items() if "path" in key and isinstance(val, str)
            ]
            # 如果是 path.in_(unique_paths) 或 explicit_path 匹配
            matched_files: list[RepoFile] = []
            for rf in self.store.files:
                if not str_vals:
                    matched_files.append(rf)
                    continue
                for val in str_vals:
                    clean = val.strip("%").rstrip("/")
                    if (
                        rf.path == val
                        or rf.path.endswith("/" + clean)
                        or rf.path.startswith(clean + "/")
                    ):
                        matched_files.append(rf)
                        break
            return _FakeResult(matched_files)

        # 5. select(Relation) (fetch_relations)
        if entities == [Relation]:
            target_ids = _extract_uuid_params(params, exclude_keys={"index_job_id_1"})
            matched_rels = [
                rel
                for rel in self.store.relations
                if (
                    rel.source_symbol_id in target_ids
                    or (rel.target_symbol_id is not None and rel.target_symbol_id in target_ids)
                )
            ]
            return _FakeResult(matched_rels)

        return _FakeResult([])


def _extract_uuid_params(
    params: dict[str, Any], *, exclude_keys: set[str] | None = None
) -> set[uuid.UUID]:
    excluded = exclude_keys or set()
    ids: set[uuid.UUID] = set()
    for key, val in params.items():
        if key in excluded or "index_job_id" in key:
            continue
        if isinstance(val, uuid.UUID):
            ids.add(val)
        elif isinstance(val, (list, tuple, set)):
            for item in val:
                if isinstance(item, uuid.UUID):
                    ids.add(item)
    return ids


def _make_repo_file(
    workspace_id: uuid.UUID,
    index_job_id: uuid.UUID,
    path: str,
    raw_bytes: bytes,
    mtime_ns: int,
) -> RepoFile:
    return RepoFile(
        id=uuid.uuid4(),
        index_job_id=index_job_id,
        workspace_id=workspace_id,
        path=path,
        language="python",
        size_bytes=len(raw_bytes),
        line_count=max(1, raw_bytes.decode("utf-8").count("\n") + 1),
        content_hash=hashlib.sha256(raw_bytes).hexdigest(),
        is_binary=False,
        indexed=True,
        meta={"mtime_ns": mtime_ns},
    )


def _make_symbol(
    index_job_id: uuid.UUID,
    file_id: uuid.UUID,
    *,
    name: str,
    qualified_name: str,
    kind: str = "function",
    start_line: int = 1,
    end_line: int = 2,
    signature: str | None = None,
) -> Symbol:
    return Symbol(
        id=uuid.uuid4(),
        index_job_id=index_job_id,
        file_id=file_id,
        name=name,
        qualified_name=qualified_name,
        kind=kind,
        language="python",
        start_line=start_line,
        end_line=end_line,
        signature=signature or f"def {name}():",
        docstring=None,
        meta={},
    )


# ---------------------------------------------------------------------------
# 1. HotGraphOverlay 基础与热解析能力测试
# ---------------------------------------------------------------------------


def test_path_and_root_normalization(tmp_path: Path) -> None:
    assert _norm_path("./app//sub\\service.py") == "app/sub/service.py"
    assert _norm_path("/app/service.py") == "app/service.py"
    assert _norm_path("  ./a/./b.py  ") == "a/b.py"
    assert _norm_root(tmp_path) == _norm_root(str(tmp_path) + "/")


def test_hot_graph_update_lookup_relations_and_lifecycle(tmp_path: Path) -> None:
    overlay = HotGraphOverlay()
    (tmp_path / "app").mkdir()
    target = tmp_path / "app" / "calc.py"

    # 初始版本：包含 add 与 legacy_sub
    v1 = "def add(a, b):\n    return helper(a + b)\n\ndef legacy_sub(a, b):\n    return a - b\n"
    target.write_text(v1, encoding="utf-8")

    snap1 = overlay.update_file(tmp_path, "./app\\calc.py")
    assert isinstance(snap1, HotFileSnapshot)
    assert snap1.path == "app/calc.py"
    assert snap1.parsed is not None
    assert snap1.parsed.error is None
    assert snap1.mtime_ns > 0
    assert overlay.dirty_paths(tmp_path) == {"app/calc.py"}

    add_hits = overlay.lookup_symbols(tmp_path, "add")
    assert add_hits and add_hits[0][0].name == "add"
    assert add_hits[0][0].start_line == 1
    assert add_hits[0][0].is_hot is True
    first_add_id = add_hits[0][0].id

    rels1 = overlay.file_relations(tmp_path, "app/calc.py")
    assert any(
        r.source_qualified_name == "app.calc.add" and r.target_name == "helper" for r in rels1
    )

    # 第二版本：顶部插入多行注释导致 add 行号下移，删除 legacy_sub，新增 multiply 并新增调用
    v2 = (
        "# header line 1\n"
        "# header line 2\n"
        "# header line 3\n"
        "def add(a, b):\n"
        "    return normalize(a + b)\n"
        "\n"
        "def multiply(a, b):\n"
        "    return add(a, b)\n"
    )
    target.write_text(v2, encoding="utf-8")
    snap2 = overlay.update_file(tmp_path, "app/calc.py")
    assert snap2.parsed is not None

    # 行号偏移后，同一限定名确定性 uuid5 保持一致，行号实时变为 4..5
    add_hits_v2 = overlay.lookup_symbols(tmp_path, "app.calc.add")
    assert len(add_hits_v2) == 1
    assert add_hits_v2[0][0].start_line == 4
    assert add_hits_v2[0][0].end_line == 5
    assert add_hits_v2[0][0].id == first_add_id

    # 新增函数可立即查出；已删除函数不再存在
    assert overlay.lookup_symbols(tmp_path, "multiply")[0][0].start_line == 7
    assert overlay.lookup_symbols(tmp_path, "legacy_sub") == []

    # 出边关系实时更新：helper 消失，normalize 与 add 出现
    rels2 = overlay.file_relations(tmp_path, "app/calc.py")
    targets_v2 = {(r.source_qualified_name, r.target_name) for r in rels2}
    assert ("app.calc.add", "helper") not in targets_v2
    assert ("app.calc.add", "normalize") in targets_v2
    assert ("app.calc.multiply", "add") in targets_v2

    # 大小写不敏感子串搜索 + 相关度排序 + path 前缀过滤
    sub_hits = overlay.lookup_symbols(tmp_path, "MULTI")
    assert len(sub_hits) == 1 and sub_hits[0][0].name == "multiply"
    assert overlay.lookup_symbols(tmp_path, "add", path="app/") != []
    assert overlay.lookup_symbols(tmp_path, "add", path="other/") == []

    # 非支持语言文件仍记录为脏，但 parsed=None
    md_file = tmp_path / "README.md"
    md_file.write_text("# Doc\n", encoding="utf-8")
    md_snap = overlay.update_file(tmp_path, "README.md")
    assert md_snap.parsed is None
    assert "README.md" in overlay.dirty_paths(tmp_path)
    assert overlay.file_relations(tmp_path, "README.md") == []

    # 工作区隔离验证
    other_root = tmp_path / "other_ws"
    other_root.mkdir()
    assert overlay.dirty_paths(other_root) == set()
    assert overlay.lookup_symbols(other_root, "add") == []

    # remove_file 与 clear_workspace 验证
    overlay.remove_file(tmp_path, "app/calc.py")
    assert overlay.get_file(tmp_path, "app/calc.py") is None
    assert overlay.lookup_symbols(tmp_path, "add") == []
    assert overlay.dirty_paths(tmp_path) == {"README.md"}

    overlay.clear_workspace(tmp_path)
    assert overlay.dirty_paths(tmp_path) == set()


def test_hot_graph_rejects_path_escape_and_handles_syntax_error(tmp_path: Path) -> None:
    overlay = HotGraphOverlay()
    with pytest.raises(PathEscapeError):
        overlay.update_file(tmp_path, "../outside.py", content="def bad(): pass\n")

    bad_file = tmp_path / "broken.py"
    bad_file.write_text("def broken(:\n    pass\n", encoding="utf-8")
    snap = overlay.update_file(tmp_path, "broken.py")
    assert snap.parsed is not None
    assert snap.parsed.error is not None
    # 存在语法错误的快照不应产出有效热层符号或关系
    assert overlay.lookup_symbols(tmp_path, "broken") == []
    assert overlay.symbols_for_path(tmp_path, "broken.py") == []
    assert overlay.file_relations(tmp_path, "broken.py") == []


# ---------------------------------------------------------------------------
# 2. explore() 与热层叠加集成测试（FakeAsyncSession）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_explore_overlays_hot_symbols_and_suppresses_stale_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hot = get_hot_graph()
    hot.clear_workspace(tmp_path)
    try:
        (tmp_path / "app").mkdir()
        svc_file = tmp_path / "app" / "service.py"

        old_source = (
            "class AuthService:\n"
            "    def login(self, name):\n"
            "        return self._issue(name)\n"
            "\n"
            "    def legacy_cleanup(self):\n"
            "        return True\n"
        )
        svc_file.write_text(old_source, encoding="utf-8")
        old_bytes = old_source.encode("utf-8")
        old_mtime = svc_file.stat().st_mtime_ns

        ws_id = uuid.uuid4()
        job_id = uuid.uuid4()
        rf = _make_repo_file(ws_id, job_id, "app/service.py", old_bytes, old_mtime)
        sym_cls = _make_symbol(
            job_id,
            rf.id,
            name="AuthService",
            qualified_name="app.service.AuthService",
            kind="class",
            start_line=1,
            end_line=6,
            signature="class AuthService",
        )
        sym_login = _make_symbol(
            job_id,
            rf.id,
            name="login",
            qualified_name="app.service.AuthService.login",
            kind="method",
            start_line=2,
            end_line=3,
            signature="def login(self, name)",
        )
        sym_legacy = _make_symbol(
            job_id,
            rf.id,
            name="legacy_cleanup",
            qualified_name="app.service.AuthService.legacy_cleanup",
            kind="method",
            start_line=5,
            end_line=6,
            signature="def legacy_cleanup(self)",
        )

        store = _FakeMemoryStore(files=[rf], symbols=[sym_cls, sym_login, sym_legacy])
        db = FakeAsyncSession(store)

        # 关闭 hybrid_search 的真实数据库向量查询，聚焦图谱锚点与热层叠加逻辑
        async def _no_hits(*args, **kwargs):
            return []

        monkeypatch.setattr(explore_mod, "hybrid_search", _no_hits)

        # 磁盘改动文件：下移 login 行号到 6..8，删除 legacy_cleanup，新增 refresh_token 与新调用
        new_source = (
            "# line 1\n"
            "# line 2\n"
            "# line 3\n"
            "class AuthService:\n"
            "    def login(self, name):\n"
            "        return verify_user(name)\n"
            "\n"
            "    def refresh_token(self, token):\n"
            "        return sign_jwt(token)\n"
        )
        svc_file.write_text(new_source, encoding="utf-8")
        hot.update_file(tmp_path, "app/service.py")

        # 1) 按旧名称查 login：应命中热层新行号（5..6）而非 DB 旧行号（2..3），且无过期警告
        res_login = await explore(
            db,  # type: ignore[arg-type]
            job_id,
            tmp_path,
            symbols=["AuthService.login"],
            depth=1,
        )
        assert res_login.found is True
        assert res_login.freshness.stale == []
        assert res_login.freshness.checked >= 1
        assert res_login.freshness.has_issues is False
        assert "结果可能过期" not in res_login.context
        assert "app/service.py:5-6" in res_login.context
        assert "verify_user" in res_login.context
        assert "实时调用与引用（热层）" in res_login.context
        assert all(
            isinstance(a.symbol, HotSymbol) for a in res_login.anchors if a.path == "app/service.py"
        )

        # 2) 按新增符号查 refresh_token：虽然 DB 没有，热层依然可直接命中
        res_new = await explore(
            db,  # type: ignore[arg-type]
            job_id,
            tmp_path,
            symbols=["refresh_token"],
            depth=0,
        )
        assert res_new.found is True
        assert "def refresh_token(self, token):" in res_new.context
        assert "sign_jwt" in res_new.context

        # 3) 按已删除符号查 legacy_cleanup：DB 旧符号被热层过滤，不应再出现幽灵命中
        res_deleted = await explore(
            db,  # type: ignore[arg-type]
            job_id,
            tmp_path,
            symbols=["legacy_cleanup"],
            depth=0,
        )
        assert res_deleted.found is False

        # 4) 如果热层同步之后磁盘再次改动且未通知热层，FreshnessReport 必须如实报 stale
        time.sleep(0.01)
        svc_file.write_text(new_source + "\n# dirty again without hot update\n", encoding="utf-8")
        res_stale = await explore(
            db,  # type: ignore[arg-type]
            job_id,
            tmp_path,
            symbols=["AuthService.login"],
            depth=0,
        )
        assert res_stale.freshness.stale == ["app/service.py"]
        assert "结果可能过期" in res_stale.context
    finally:
        hot.clear_workspace(tmp_path)


@pytest.mark.asyncio
async def test_explore_finds_brand_new_unindexed_file_and_hot_neighbours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hot = get_hot_graph()
    hot.clear_workspace(tmp_path)
    try:

        async def _no_hits(*args, **kwargs):
            return []

        monkeypatch.setattr(explore_mod, "hybrid_search", _no_hits)

        # 完全空的冷层 DB
        db = FakeAsyncSession(_FakeMemoryStore())
        job_id = uuid.uuid4()

        (tmp_path / "app" / "billing").mkdir(parents=True)
        new_file = tmp_path / "app" / "billing" / "invoice.py"
        new_file.write_text(
            "def compute_total(items):\n"
            "    return apply_tax(sum(items))\n"
            "\n"
            "def apply_tax(amount):\n"
            "    return amount * 1.1\n",
            encoding="utf-8",
        )
        hot.update_file(tmp_path, "app/billing/invoice.py")

        # 通过 symbols 查刚新建的未入库文件，且 depth=1 自动探索同文件热层调用邻居 apply_tax
        by_sym = await explore(
            db,  # type: ignore[arg-type]
            job_id,
            tmp_path,
            symbols=["compute_total"],
            depth=1,
        )
        assert by_sym.found is True
        assert "app/billing/invoice.py" in by_sym.context
        assert "def compute_total" in by_sym.context
        assert "apply_tax" in by_sym.context
        anchor_names = {a.symbol.name for a in by_sym.anchors}
        assert {"compute_total", "apply_tax"} <= anchor_names
        assert by_sym.freshness.stale == []
        assert by_sym.freshness.checked == 1

        # 通过 path 参数直查未入库新建文件
        by_path = await explore(
            db,  # type: ignore[arg-type]
            job_id,
            tmp_path,
            path="app/billing/invoice.py",
            depth=0,
        )
        assert by_path.found is True
        assert "def apply_tax" in by_path.context
        assert by_path.citations and by_path.citations[0]["path"] == "app/billing/invoice.py"

        # 通过自然语言 query 命中标识符
        by_query = await explore(
            db,  # type: ignore[arg-type]
            job_id,
            tmp_path,
            query="compute_total 如何计算税费？",
            depth=0,
        )
        assert by_query.found is True
        assert "compute_total" in by_query.context
    finally:
        hot.clear_workspace(tmp_path)


# ---------------------------------------------------------------------------
# 3. DebouncedIndexScheduler 防抖与容错测试
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_debounced_scheduler_merges_burst_writes_and_handles_flush(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    flushed_calls: list[tuple[uuid.UUID, Path, set[str]]] = []

    async def on_flush(ws_id: uuid.UUID, root: Path, paths: set[str]) -> None:
        flushed_calls.append((ws_id, root, set(paths)))

    scheduler = DebouncedIndexScheduler(on_flush=on_flush)
    ws_id = uuid.uuid4()

    # 短时间内多次 mark_dirty，应防抖合并为 1 次回调且路径去重规范化
    scheduler.mark_dirty(str(ws_id), tmp_path, "./app/a.py", delay_s=0.05)
    scheduler.mark_dirty(ws_id, tmp_path, "app\\b.py", delay_s=0.05)
    scheduler.mark_dirty(ws_id, tmp_path, "app/a.py", delay_s=0.05)

    assert scheduler.pending_paths(ws_id) == {"app/a.py", "app/b.py"}

    await asyncio.sleep(0.15)
    assert len(flushed_calls) == 1
    called_ws, called_root, called_paths = flushed_calls[0]
    assert called_ws == ws_id
    assert called_root == tmp_path.resolve()
    assert called_paths == {"app/a.py", "app/b.py"}
    assert scheduler.pending_paths(ws_id) == set()

    # flush_now 立即取消定时器并触发回调
    scheduler.mark_dirty(ws_id, tmp_path, "app/c.py", delay_s=10.0)
    flushed_now = await scheduler.flush_now(ws_id)
    assert flushed_now == {"app/c.py"}
    assert len(flushed_calls) == 2
    assert scheduler.pending_paths(ws_id) == set()
    # 再次 flush_now 应为空集合且不重复调用回调
    assert await scheduler.flush_now(ws_id) == set()
    assert len(flushed_calls) == 2

    # clear 应取消挂起任务
    scheduler.mark_dirty(ws_id, tmp_path, "app/d.py", delay_s=0.05)
    scheduler.clear(ws_id)
    assert scheduler.pending_paths(ws_id) == set()
    await asyncio.sleep(0.08)
    assert len(flushed_calls) == 2

    # 回调抛异常时只记 warning，绝不外抛阻断调用方
    async def failing_flush(ws: uuid.UUID, root: Path, paths: set[str]) -> None:
        raise RuntimeError("cold indexer offline")

    err_scheduler = DebouncedIndexScheduler(on_flush=failing_flush)
    err_scheduler.mark_dirty(ws_id, tmp_path, "app/err.py", delay_s=5.0)
    with caplog.at_level(logging.WARNING):
        paths = await err_scheduler.flush_now(ws_id)
    assert paths == {"app/err.py"}
    assert any("防抖冷层刷新回调失败" in rec.message for rec in caplog.records)

    # 未配置 on_flush 时默认安全日志跳过
    noop_scheduler = DebouncedIndexScheduler()
    noop_scheduler.mark_dirty(ws_id, tmp_path, "app/noop.py", delay_s=5.0)
    assert await noop_scheduler.flush_now(ws_id) == {"app/noop.py"}


def test_scheduler_mark_dirty_without_running_loop_and_singletons(tmp_path: Path) -> None:
    scheduler = DebouncedIndexScheduler()
    ws_id = uuid.uuid4()
    # 在无运行中事件循环的同步上下文调用，不应崩溃
    scheduler.mark_dirty(ws_id, tmp_path, "app/sync.py", delay_s=4.0)
    assert scheduler.pending_paths(ws_id) == {"app/sync.py"}
    scheduler.clear(ws_id)
    assert scheduler.pending_paths(ws_id) == set()

    assert get_hot_graph() is get_hot_graph()
    assert get_index_scheduler() is get_index_scheduler()


@pytest.mark.asyncio
async def test_explore_hybrid_search_and_from_to_with_hot_overlay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    hot = get_hot_graph()
    hot.clear_workspace(tmp_path)
    try:
        (tmp_path / "app").mkdir()
        target = tmp_path / "app" / "flow.py"
        old_code = "def step_a():\n    return 1\n\ndef obsolete_step():\n    return 0\n"
        target.write_text(old_code, encoding="utf-8")

        ws_id = uuid.uuid4()
        job_id = uuid.uuid4()
        rf = _make_repo_file(
            ws_id, job_id, "app/flow.py", old_code.encode("utf-8"), target.stat().st_mtime_ns
        )
        sym_a = _make_symbol(
            job_id,
            rf.id,
            name="step_a",
            qualified_name="app.flow.step_a",
            start_line=1,
            end_line=2,
            signature="def step_a()",
        )
        sym_obs = _make_symbol(
            job_id,
            rf.id,
            name="obsolete_step",
            qualified_name="app.flow.obsolete_step",
            start_line=4,
            end_line=5,
            signature="def obsolete_step()",
        )
        db = FakeAsyncSession(_FakeMemoryStore(files=[rf], symbols=[sym_a, sym_obs]))

        # 磁盘上 step_a 下移到 3..4，新增 step_b，删除 obsolete_step，并用 content 参数直传热层
        new_code = (
            "# shifted\n"
            "# shifted\n"
            "def step_a():\n"
            "    return step_b()\n"
            "\n"
            "def step_b():\n"
            "    return 42\n"
        )
        target.write_text(new_code, encoding="utf-8")
        hot.update_file(tmp_path, "app/flow.py", content=new_code)

        async def _fake_hybrid_search(*args, **kwargs):
            return [
                SimpleNamespace(
                    path="app/flow.py",
                    start_line=1,
                    end_line=2,
                    score=0.9,
                    symbol_id=sym_a.id,
                    symbol_name="step_a",
                    content="old",
                ),
                SimpleNamespace(
                    path="app/flow.py",
                    start_line=4,
                    end_line=5,
                    score=0.8,
                    symbol_id=sym_obs.id,
                    symbol_name="obsolete_step",
                    content="old",
                ),
            ]

        monkeypatch.setattr(explore_mod, "hybrid_search", _fake_hybrid_search)

        res = await explore(
            db,  # type: ignore[arg-type]
            job_id,
            tmp_path,
            query="流程入口在哪",
            from_symbol="step_a",
            to_symbol="step_b",
            depth=1,
        )
        assert res.found is True
        assert "app/flow.py:3-4" in res.context
        assert "app/flow.py:6-7" in res.context
        assert "obsolete_step" not in res.context
        assert res.freshness.stale == []
    finally:
        hot.clear_workspace(tmp_path)


@pytest.mark.asyncio
async def test_scheduler_set_on_flush_and_trigger_incremental_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services import index_service

    ws_id = uuid.uuid4()
    other_dir = tmp_path / "worktree-copy"
    other_dir.mkdir()

    # 1. DebouncedIndexScheduler.set_on_flush 支持动态挂载与卸载
    calls: list[tuple[uuid.UUID, Path, set[str]]] = []

    async def _cb(wid: uuid.UUID, r: Path, paths: set[str]) -> None:
        calls.append((wid, r, paths))

    scheduler = DebouncedIndexScheduler()
    scheduler.set_on_flush(_cb)
    scheduler.mark_dirty(ws_id, tmp_path, "a.py", delay_s=60.0)
    flushed = await scheduler.flush_now(ws_id)
    assert flushed == {"a.py"}
    assert len(calls) == 1
    scheduler.set_on_flush(None)

    # 2. trigger_incremental_refresh 校验：无索引跳过、worktree 路径不一致跳过、有索引且路径一致才触发
    state: dict[str, Any] = {
        "workspace": SimpleNamespace(
            id=ws_id,
            root_path=str(tmp_path),
            active_index_job_id=None,
        ),
        "started": [],
        "ran": [],
    }

    class _FakeSession:
        async def __aenter__(self) -> Any:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, _model: Any, target_id: uuid.UUID) -> Any:
            return state["workspace"] if target_id == ws_id else None

    async def _fake_start_index(_db: Any, ws: Any, *, force: bool = False) -> Any:
        state["started"].append((ws.id, force))
        return SimpleNamespace(id=uuid.uuid4())

    async def _fake_run_index_job(job_id: uuid.UUID) -> None:
        state["ran"].append(job_id)

    monkeypatch.setattr(index_service, "SessionLocal", lambda: _FakeSession())
    monkeypatch.setattr(index_service, "start_index", _fake_start_index)
    monkeypatch.setattr(index_service, "run_index_job", _fake_run_index_job)

    # 无 active_index_job_id 不触发
    assert await index_service.trigger_incremental_refresh(ws_id, tmp_path, {"a.py"}) is False
    assert state["started"] == []

    # 有索引但路径落在 worktree 副本，不触发
    state["workspace"].active_index_job_id = uuid.uuid4()
    assert await index_service.trigger_incremental_refresh(ws_id, other_dir, {"a.py"}) is False
    assert state["started"] == []

    # 路径匹配且有索引，触发非强制增量刷新
    assert await index_service.trigger_incremental_refresh(ws_id, tmp_path, {"a.py"}) is True
    await asyncio.sleep(0)
    assert state["started"] == [(ws_id, False)]
    assert len(state["ran"]) == 1
