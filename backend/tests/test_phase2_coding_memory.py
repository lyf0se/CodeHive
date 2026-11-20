"""Coding Agent Phase 2：Memory v2 编码化调优单元测试。"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.agents.memory_extract import EXTRACT_SYSTEM, should_extract
from app.agents.memory_store import (
    STALE_MEMORY_MARKER,
    recall_for_path,
    render_memory_index,
)


class _FakeScalarResult:
    def __init__(self, items: list[object]) -> None:
        self._items = items

    def all(self) -> list[object]:
        return list(self._items)


class _FakeAsyncSession:
    """轻量伪 AsyncSession，仅用于脱离外部数据库验证查询后过滤、排序与组装。"""

    def __init__(self, entries: list[object]) -> None:
        self._entries = entries
        self.statements: list[object] = []

    async def scalars(self, statement: object) -> _FakeScalarResult:
        self.statements.append(statement)
        return _FakeScalarResult(self._entries)


def _make_entry(
    *,
    kind: str = "constraint",
    title: str = "测试条目",
    content: str = "条目正文。",
    files: list[str] | None = None,
    importance: int = 4,
    use_count: int = 0,
    created_at: datetime | None = None,
    superseded_by: uuid.UUID | None = None,
    archived_at: datetime | None = None,
    scope: str = "project",
    workspace_id: uuid.UUID | None = None,
    content_hash: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        kind=kind,
        title=title,
        content=content,
        files=list(files or []),
        importance=importance,
        use_count=use_count,
        created_at=created_at or datetime(2026, 11, 1, tzinfo=timezone.utc),
        superseded_by=superseded_by,
        archived_at=archived_at,
        scope=scope,
        workspace_id=workspace_id,
        content_hash=content_hash or uuid.uuid4().hex,
    )


def test_extract_system_guides_high_roi_coding_memories() -> None:
    for required in (
        "uv run pytest",
        "pnpm test",
        "硬约束",
        "防踩坑",
        "架构取舍",
        "根因",
        "一次性报错堆栈原文",
        "临时调试命令",
        "寒暄",
        "preference|constraint|decision|fact|bugfix|todo",
        "不超过40字",
        "不超过300字",
    ):
        assert required in EXTRACT_SYSTEM


@pytest.mark.parametrize(
    "path",
    [
        "pyproject.toml",
        "backend/pyproject.toml",
        "package.json",
        "Makefile",
        "pytest.ini",
        "backend/alembic/versions/001_init.py",
        "alembic.ini",
    ],
)
def test_should_extract_detects_build_config_and_migration_changes(path: str) -> None:
    assert (
        should_extract(
            user_message="更新工程配置",
            assistant_message="已调整。",
            steps=[],
            changed_files=[path],
        )
        is True
    )
    assert (
        should_extract(
            user_message="更新工程配置",
            assistant_message="已调整。",
            steps=[
                {
                    "tool": "edit_file",
                    "args": {"path": f"./{path}"},
                    "status": "ok",
                }
            ],
            changed_files=[],
        )
        is True
    )


def test_should_extract_detects_test_verification_steps_and_preserves_skips() -> None:
    # 失败但包含测试验证结论的工具步骤应触发提取
    assert (
        should_extract(
            user_message="跑一下测试",
            assistant_message="有两条用例失败。",
            steps=[
                {
                    "tool": "run_tests",
                    "status": "failed",
                    "summary": "2 failed, 10 passed in pytest",
                }
            ],
            changed_files=[],
        )
        is True
    )
    assert (
        should_extract(
            user_message="检查迁移状态",
            assistant_message="迁移校验报错。",
            steps=[
                {
                    "tool": "run_command",
                    "args": {"command": "alembic upgrade head"},
                    "status": "error",
                    "summary": "迁移失败: target database is not up to date",
                }
            ],
            changed_files=[],
        )
        is True
    )

    # 无触发条件的闲聊、纯读取配置文件短答、hook 拦截失败均不触发提取
    assert (
        should_extract(
            user_message="今天进展如何？",
            assistant_message="一切正常。",
            steps=[],
            changed_files=[],
        )
        is False
    )
    assert (
        should_extract(
            user_message="看看 pyproject.toml 里的依赖",
            assistant_message="包含 fastapi 和 sqlalchemy。",
            steps=[
                {
                    "tool": "read_file",
                    "args": {"path": "pyproject.toml"},
                    "status": "completed",
                }
            ],
            changed_files=[],
        )
        is False
    )
    assert (
        should_extract(
            user_message="执行危险命令",
            assistant_message="被策略拦截。",
            steps=[
                {
                    "tool": "run_command",
                    "status": "error",
                    "summary": "blocked by hook: forbidden",
                }
            ],
            changed_files=[],
        )
        is False
    )


def test_render_memory_index_marks_stale_paths_with_normalization_and_budget() -> None:
    created = datetime(2026, 11, 10, tzinfo=timezone.utc)
    hit_primary = _make_entry(
        kind="constraint",
        title="流式协议禁止随意改字段",
        files=["backend/app/api/chat.py"],
        created_at=created,
    )
    hit_secondary = _make_entry(
        kind="bugfix",
        title="修复 SSE 心跳断连",
        files=["backend/app/core/db.py", "./backend\\app\\services\\chat\\stream.py"],
        created_at=created,
    )
    clean_entry = _make_entry(
        kind="decision",
        title="保留 pgvector 索引",
        files=["backend/app/kb/index.py"],
        created_at=created,
    )

    baseline = render_memory_index([hit_primary, clean_entry])
    assert STALE_MEMORY_MARKER not in baseline
    assert render_memory_index([hit_primary, clean_entry], stale_paths=None) == baseline

    marked = render_memory_index(
        [hit_primary, hit_secondary, clean_entry],
        stale_paths=[".\\backend\\app\\api\\chat.py", "./backend/app/services/chat/stream.py"],
    )
    lines = marked.splitlines()
    assert len(lines) == 3
    assert lines[0].endswith(STALE_MEMORY_MARKER)
    assert lines[1].endswith(STALE_MEMORY_MARKER)
    assert STALE_MEMORY_MARKER not in lines[2]

    # 严格遵守 max_chars 预算（含首条超长条目场景）
    long_stale = _make_entry(
        kind="constraint",
        title="超长工程约束标题" * 15,
        files=["backend/app/api/chat.py"],
        created_at=created,
    )
    budgeted = render_memory_index(
        [long_stale, clean_entry],
        max_chars=90,
        stale_paths=["backend/app/api/chat.py"],
    )
    assert len(budgeted) <= 90
    assert "[关联代码已变更，参考前请核实]" in budgeted


@pytest.mark.asyncio
async def test_recall_for_path_ranks_filters_truncates_and_marks_stale() -> None:
    ws_id = uuid.uuid4()
    other_ws_id = uuid.uuid4()
    now = datetime(2026, 11, 15, tzinfo=timezone.utc)

    exact_low_imp = _make_entry(
        kind="constraint",
        title="prepare 注入必须包 untrusted",
        content="记忆片段注入上下文前必须通过 wrap_untrusted 包裹。其余说明略。",
        files=["./backend\\app\\services\\chat\\prepare.py"],
        importance=3,
        use_count=1,
        created_at=now - timedelta(days=5),
        workspace_id=ws_id,
    )
    same_dir_high_imp = _make_entry(
        kind="decision",
        title="chat 服务目录统一走 SSE",
        content="chat 目录下流式输出遵循统一事件结构。",
        files=["backend/app/services/chat/"],
        importance=5,
        use_count=10,
        created_at=now,
        workspace_id=ws_id,
    )
    same_parent_sibling = _make_entry(
        kind="bugfix",
        title="修复 stream 取消竞争",
        content="取消流时需保留已持久化消息。",
        files=["backend/app/services/chat/stream.py"],
        importance=4,
        use_count=2,
        created_at=now - timedelta(days=1),
        workspace_id=ws_id,
    )
    ancestor_dir = _make_entry(
        kind="constraint",
        title="services 层禁止直接响应 HTTPException",
        content="应抛出领域异常由 API 层映射。",
        files=["backend/app/services/"],
        importance=5,
        use_count=20,
        created_at=now,
        workspace_id=ws_id,
    )
    low_importance = _make_entry(
        kind="constraint",
        title="低重要性注释习惯",
        content="补充 docstring。",
        files=["backend/app/services/chat/prepare.py"],
        importance=2,
        workspace_id=ws_id,
    )
    wrong_kind = _make_entry(
        kind="fact",
        title="prepare 文件行数事实",
        content="约 600 行。",
        files=["backend/app/services/chat/prepare.py"],
        importance=5,
        workspace_id=ws_id,
    )
    superseded = _make_entry(
        kind="constraint",
        title="已被取代的约束",
        content="旧约束。",
        files=["backend/app/services/chat/prepare.py"],
        importance=5,
        superseded_by=uuid.uuid4(),
        workspace_id=ws_id,
    )
    other_workspace = _make_entry(
        kind="constraint",
        title="别的项目约束",
        content="不应出现。",
        files=["backend/app/services/chat/prepare.py"],
        importance=5,
        workspace_id=other_ws_id,
    )
    unrelated_dir = _make_entry(
        kind="constraint",
        title="api 目录约束",
        content="无关路径。",
        files=["backend/app/api/chat.py"],
        importance=5,
        workspace_id=ws_id,
    )

    session = _FakeAsyncSession(
        [
            unrelated_dir,
            other_workspace,
            superseded,
            wrong_kind,
            low_importance,
            ancestor_dir,
            same_parent_sibling,
            same_dir_high_imp,
            exact_low_imp,
        ]
    )

    # 验证精确匹配优先于同直接父目录、限流截断、以及 stale 标记与紧凑结构
    recalled = await recall_for_path(
        session,
        ws_id,
        ".\\backend\\app\\services\\chat\\prepare.py",
        limit=2,
        stale_paths=["./backend/app/services/chat/prepare.py"],
    )

    assert len(recalled) == 2
    assert recalled[0]["id"] == str(exact_low_imp.id)
    assert recalled[0]["kind"] == "constraint"
    assert recalled[0]["title"] == "prepare 注入必须包 untrusted"
    assert recalled[0]["stale"] is True
    assert "关联代码已变更，参考前请核实" in recalled[0]["hint"]

    assert recalled[1]["id"] == str(same_dir_high_imp.id)
    assert recalled[1]["stale"] is False
    assert set(recalled[1].keys()) == {
        "id",
        "kind",
        "title",
        "content",
        "files",
        "stale",
        "hint",
    }

    # 扩大 limit 验证次序：精确 -> 同直接父目录(importance=5 -> importance=4) -> 祖先目录前缀
    all_recalled = await recall_for_path(
        session,
        ws_id,
        "backend/app/services/chat/prepare.py",
        limit=10,
    )
    assert [item["id"] for item in all_recalled] == [
        str(exact_low_imp.id),
        str(same_dir_high_imp.id),
        str(same_parent_sibling.id),
        str(ancestor_dir.id),
    ]

    # 验证自定义 kinds 与 content 300 字截断
    long_fact = _make_entry(
        kind="fact",
        title="超长事实",
        content="长" * 450,
        files=["backend/app/services/chat/prepare.py"],
        importance=4,
        workspace_id=ws_id,
    )
    fact_session = _FakeAsyncSession([long_fact])
    fact_hits = await recall_for_path(
        fact_session,
        ws_id,
        "backend/app/services/chat/prepare.py",
        kinds=("fact",),
        limit=2,
    )
    assert len(fact_hits) == 1
    assert len(fact_hits[0]["content"]) == 300

    # 空路径 / 非正 limit 返回空列表
    assert await recall_for_path(session, ws_id, "./") == []
    assert (
        await recall_for_path(session, ws_id, "backend/app/services/chat/prepare.py", limit=0)
        == []
    )
