"""Phase 4 测试：基于 ExecutionRoot 的 Git Worktree 会话隔离生命周期服务。"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import uuid
from collections.abc import Generator
from pathlib import Path

import pytest

from app.core.errors import AppError
from app.kb.hot_graph import get_hot_graph
from app.services import git_service
from app.services.execution_root import (
    clear_execution_roots,
    get_bound_execution_root,
    resolve_execution_root,
)
from app.services.worktree_session import (
    clear_worktree_sessions,
    discard_conversation_worktree,
    enable_conversation_worktree,
    get_conversation_worktree_status,
    get_worktree_session_info,
    merge_conversation_worktree,
)

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None,
    reason="git is not installed",
)


def _git(repo: Path, *args: str) -> str:
    """在指定仓库目录同步执行 git 命令并返回标准输出。"""
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout


@pytest.fixture(autouse=True)
def _cleanup_registries(tmp_path: Path) -> Generator[None, None, None]:
    """每个用例前后清理会话 Worktree 注册表、ExecutionRoot 与热层图谱缓存。"""
    clear_worktree_sessions()
    clear_execution_roots()
    get_hot_graph().clear_workspace(tmp_path)
    yield
    clear_worktree_sessions()
    clear_execution_roots()
    get_hot_graph().clear_workspace(tmp_path)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """创建包含 app.py 与 README.md 初始提交的临时 Git 仓库。"""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.name", "CodeHive Tester")
    _git(root, "config", "user.email", "tester@codehive.local")
    _git(root, "config", "core.autocrlf", "false")
    (root / "app.py").write_text(
        'def greet() -> str:\n    return "base"\n',
        encoding="utf-8",
        newline="\n",
    )
    (root / "README.md").write_text("# Demo Repo\n", encoding="utf-8", newline="\n")
    _git(root, "add", "app.py", "README.md")
    _git(root, "commit", "-q", "-m", "init commit")
    return root


@pytest.mark.asyncio
async def test_enable_worktree_and_idempotent_reentry(
    repo: Path,
    tmp_path: Path,
) -> None:
    wt_root = tmp_path / "wt_root"
    ws_id = uuid.uuid4()
    conv_id = uuid.uuid4()

    first = await enable_conversation_worktree(
        repo,
        conv_id,
        workspace_id=ws_id,
        worktree_root=wt_root,
    )
    assert first["active"] is True
    assert first["kind"] == "worktree"
    assert Path(first["workspace_root"]) == repo.resolve()
    wt_path = Path(first["root_path"])
    assert wt_path.is_dir()
    assert wt_path.is_relative_to(wt_root.resolve())
    assert first["branch"].startswith("codehive/chat-")
    assert len(first["base_commit"]) >= 7
    assert first["changed_files"] == []
    assert first["diff"] == ""
    assert first["diff_truncated"] is False
    assert isinstance(first["created_at"], float)

    # 验证 ExecutionRoot 与会话元数据注册表同步绑定，且支持大小写/hex UUID 规范化查询
    bound = get_bound_execution_root(str(conv_id).upper())
    assert bound is not None
    assert bound.kind == "worktree"
    assert bound.root_path == wt_path
    assert bound.workspace_id == ws_id
    assert bound.conversation_id == conv_id
    assert bound.branch == first["branch"]
    assert resolve_execution_root(repo, workspace_id=ws_id, conversation_id=conv_id) == bound

    info = get_worktree_session_info(conv_id.hex)
    assert info is not None
    assert info.worktree_path == wt_path
    assert info.base_commit == first["base_commit"]

    # 幂等重入：不新增工作树，返回一致状态
    second = await enable_conversation_worktree(
        repo,
        conv_id.hex,
        workspace_id=ws_id,
        worktree_root=wt_root,
    )
    assert second["active"] is True
    assert second["kind"] == "worktree"
    assert second["root_path"] == first["root_path"]
    assert second["branch"] == first["branch"]
    assert second["base_commit"] == first["base_commit"]

    listed = await git_service.list_worktrees(repo, worktree_root=wt_root)
    managed_wts = [item for item in listed if item["managed"]]
    assert len(managed_wts) == 1

    # 若磁盘上的 Worktree 目录被外部误删，再次开启应自动清理残留并重建有效 Worktree
    shutil.rmtree(wt_path)
    recreated = await enable_conversation_worktree(
        repo,
        conv_id,
        workspace_id=ws_id,
        worktree_root=wt_root,
    )
    assert recreated["active"] is True
    assert Path(recreated["root_path"]).is_dir()
    assert recreated["root_path"] != first["root_path"]


@pytest.mark.asyncio
async def test_concurrent_multi_session_isolation(
    repo: Path,
    tmp_path: Path,
) -> None:
    wt_root = tmp_path / "wt_root"
    conv_a = uuid.uuid4()
    conv_b = uuid.uuid4()

    res_a, res_b = await asyncio.gather(
        enable_conversation_worktree(repo, conv_a, name="sess-a", worktree_root=wt_root),
        enable_conversation_worktree(repo, conv_b, name="sess-b", worktree_root=wt_root),
    )

    wt_a = Path(res_a["root_path"])
    wt_b = Path(res_b["root_path"])
    assert wt_a != wt_b
    assert res_a["branch"] != res_b["branch"]

    # 两会话各自修改同一文件 app.py 并新增各自独立文件
    (wt_a / "app.py").write_text(
        'def greet() -> str:\n    return "session-a"\n',
        encoding="utf-8",
        newline="\n",
    )
    (wt_a / "feature_a.py").write_text("A = 1\n", encoding="utf-8", newline="\n")

    (wt_b / "app.py").write_text(
        'def greet() -> str:\n    return "session-b"\n',
        encoding="utf-8",
        newline="\n",
    )
    (wt_b / "feature_b.py").write_text("B = 2\n", encoding="utf-8", newline="\n")

    # 主工作区全程不受污染，且两会话目录互不干扰
    assert 'return "base"' in (repo / "app.py").read_text(encoding="utf-8")
    assert not (repo / "feature_a.py").exists()
    assert not (repo / "feature_b.py").exists()
    assert not (wt_a / "feature_b.py").exists()
    assert not (wt_b / "feature_a.py").exists()
    assert 'return "session-a"' in (wt_a / "app.py").read_text(encoding="utf-8")
    assert 'return "session-b"' in (wt_b / "app.py").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_status_and_diff_filters_internal_files_and_supports_reconnect(
    repo: Path,
    tmp_path: Path,
) -> None:
    wt_root = tmp_path / "wt_root"
    conv_id = uuid.uuid4()

    enabled = await enable_conversation_worktree(repo, conv_id, worktree_root=wt_root)
    wt_path = Path(enabled["root_path"])

    # 1) 已提交改动（app.py）
    (wt_path / "app.py").write_text(
        'def greet() -> str:\n    return "committed-in-wt"\n',
        encoding="utf-8",
        newline="\n",
    )
    _git(wt_path, "add", "app.py")
    _git(wt_path, "commit", "-q", "-m", "update app in worktree")

    # 2) 未提交改动（README.md）与未追踪新文件（helper.py）
    (wt_path / "README.md").write_text("# Demo Repo\nUpdated\n", encoding="utf-8", newline="\n")
    (wt_path / "helper.py").write_text(
        "def add(x, y):\n    return x + y\n", encoding="utf-8", newline="\n"
    )

    # 3) 内部目录 .codehive/ 与缓存/敏感文件应当被过滤
    (wt_path / ".codehive" / "checkpoints").mkdir(parents=True, exist_ok=True)
    (wt_path / ".codehive" / "checkpoints" / "cp-1.json").write_text("{}", encoding="utf-8")
    (wt_path / "__pycache__").mkdir(exist_ok=True)
    (wt_path / "__pycache__" / "app.cpython-312.pyc").write_bytes(b"\x00\x01\x02")
    (wt_path / ".env.local").write_text("SECRET=123\n", encoding="utf-8")

    status = await get_conversation_worktree_status(repo, conv_id)
    assert status["active"] is True
    assert status["kind"] == "worktree"
    assert status["changed_files"] == [
        {"path": "README.md", "status": "M", "committed": False},
        {"path": "app.py", "status": "M", "committed": True},
        {"path": "helper.py", "status": "?", "committed": False},
    ]

    diff = status["diff"]
    assert status["diff_truncated"] is False
    assert "app.py" in diff
    assert '+    return "committed-in-wt"' in diff
    assert "README.md" in diff
    assert "+Updated" in diff
    assert "--- /dev/null" in diff
    assert "+++ b/helper.py" in diff
    assert "@@ -0,0 +1,2 @@" in diff
    assert "+def add(x, y):" in diff
    assert ".codehive" not in diff
    assert "__pycache__" not in diff
    assert ".env.local" not in diff

    # include_diff=False 不返回 diff 正文，但保留文件列表
    no_diff_status = await get_conversation_worktree_status(repo, conv_id, include_diff=False)
    assert no_diff_status["diff"] == ""
    assert no_diff_status["diff_truncated"] is False
    assert len(no_diff_status["changed_files"]) == 3

    # max_diff_chars 截断保护
    truncated_status = await get_conversation_worktree_status(repo, conv_id, max_diff_chars=60)
    assert truncated_status["diff_truncated"] is True
    assert len(truncated_status["diff"]) == 60

    # 模拟重连场景：仅 ExecutionRoot 存在而内存 _WORKTREE_SESSIONS 被清空，仍可安全推断并查询
    clear_worktree_sessions()
    reconnected = await get_conversation_worktree_status(repo, conv_id)
    assert reconnected["active"] is True
    assert reconnected["base_commit"] == enabled["base_commit"]
    assert [item["path"] for item in reconnected["changed_files"]] == [
        "README.md",
        "app.py",
        "helper.py",
    ]


@pytest.mark.asyncio
async def test_merge_success_and_conflict_fail_closed(
    repo: Path,
    tmp_path: Path,
) -> None:
    wt_root = tmp_path / "wt_root"
    conv_a = uuid.uuid4()
    conv_b = uuid.uuid4()

    res_a = await enable_conversation_worktree(repo, conv_a, name="sess-a", worktree_root=wt_root)
    res_b = await enable_conversation_worktree(repo, conv_b, name="sess-b", worktree_root=wt_root)
    wt_a = Path(res_a["root_path"])
    wt_b = Path(res_b["root_path"])

    # 会话 A：修改 app.py 同一行，新增 only_a.py，并产生 .codehive/ 内部文件（不得合入主工作区）
    (wt_a / "app.py").write_text(
        'def greet() -> str:\n    return "from-a"\n',
        encoding="utf-8",
        newline="\n",
    )
    (wt_a / "only_a.py").write_text("VALUE = 'a'\n", encoding="utf-8", newline="\n")
    (wt_a / ".codehive" / "checkpoints").mkdir(parents=True, exist_ok=True)
    (wt_a / ".codehive" / "checkpoints" / "turn.json").write_text("{}", encoding="utf-8")

    # 预热 Worktree A 的热层图谱以验证合入后的缓存失效与主工作区更新
    hot_graph = get_hot_graph()
    hot_graph.update_file(wt_a, "app.py")
    assert hot_graph.dirty_paths(wt_a) == {"app.py"}

    # 会话 B：修改 app.py 同一行制造必然冲突
    (wt_b / "app.py").write_text(
        'def greet() -> str:\n    return "from-b"\n',
        encoding="utf-8",
        newline="\n",
    )
    (wt_b / "only_b.py").write_text("VALUE = 'b'\n", encoding="utf-8", newline="\n")

    # 1) 合入会话 A 成功
    merged_a = await merge_conversation_worktree(repo, conv_a)
    assert merged_a["merged"] is True
    assert merged_a["cleaned_up"] is True
    assert merged_a["branch"] == res_a["branch"]
    assert merged_a["changed_files"] == ["app.py", "only_a.py"]
    assert len(merged_a["commit"]) >= 7

    # 验证主工作区生效且无 .codehive 泄漏，Worktree A 目录/分支/ExecutionRoot 全部清理干净
    assert 'return "from-a"' in (repo / "app.py").read_text(encoding="utf-8")
    assert (repo / "only_a.py").is_file()
    assert not (repo / ".codehive").exists()
    assert not wt_a.exists()
    assert _git(repo, "branch", "--list", res_a["branch"]).strip() == ""
    assert get_bound_execution_root(conv_a) is None
    assert get_worktree_session_info(conv_a) is None
    assert hot_graph.dirty_paths(wt_a) == set()
    assert hot_graph.get_file(repo, "app.py") is not None

    # 2) 合入冲突的会话 B：触发 AppError(409, "worktree_merge_conflict") 并 Fail-Closed 回滚
    with pytest.raises(AppError) as exc_info:
        await merge_conversation_worktree(repo, conv_b)

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "worktree_merge_conflict"
    assert "app.py" in exc_info.value.details.get("conflicts", [])

    # 主工作区必须完全干净，无冲突标记、无 MERGE_HEAD、无会话 B 新增文件
    repo_app = (repo / "app.py").read_text(encoding="utf-8")
    assert "<<<<<<<" not in repo_app
    assert "=======" not in repo_app
    assert ">>>>>>>" not in repo_app
    assert 'return "from-a"' in repo_app
    assert not (repo / "only_b.py").exists()
    assert _git(repo, "status", "--porcelain").strip() == ""
    assert not (repo / ".git" / "MERGE_HEAD").exists()

    # Worktree B 与绑定状态完整保留，供人工介入或丢弃
    assert wt_b.is_dir()
    assert get_bound_execution_root(conv_b) is not None
    assert get_worktree_session_info(conv_b) is not None

    # 人工选择丢弃会话 B，清理完毕
    discarded_b = await discard_conversation_worktree(repo, conv_b)
    assert discarded_b["discarded"] is True
    assert not wt_b.exists()
    assert _git(repo, "branch", "--list", res_b["branch"]).strip() == ""


@pytest.mark.asyncio
async def test_merge_fails_closed_when_workspace_dirty(
    repo: Path,
    tmp_path: Path,
) -> None:
    wt_root = tmp_path / "wt_root"
    conv_id = uuid.uuid4()

    res = await enable_conversation_worktree(repo, conv_id, worktree_root=wt_root)
    wt_path = Path(res["root_path"])
    (wt_path / "app.py").write_text(
        'def greet() -> str:\n    return "clean-wt"\n',
        encoding="utf-8",
        newline="\n",
    )

    # 主工作区存在未提交修改时，必须拒绝合入且不破坏任何状态
    (repo / "README.md").write_text("# Dirty Main Workspace\n", encoding="utf-8", newline="\n")

    with pytest.raises(AppError) as exc_info:
        await merge_conversation_worktree(repo, conv_id)

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "workspace_dirty"
    assert "README.md" in exc_info.value.details.get("dirty_files", [])
    assert wt_path.is_dir()
    assert get_bound_execution_root(conv_id) is not None
    assert 'return "base"' in (repo / "app.py").read_text(encoding="utf-8")

    # 恢复主工作区正常文件，仅保留主工作区 .codehive/ 内部文件不应触发脏校验拦截
    _git(repo, "checkout", "--", "README.md")
    (repo / ".codehive").mkdir(exist_ok=True)
    (repo / ".codehive" / "local.json").write_text("{}", encoding="utf-8")

    merged = await merge_conversation_worktree(repo, conv_id)
    assert merged["merged"] is True
    assert 'return "clean-wt"' in (repo / "app.py").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_discard_and_empty_worktree_edge_cases(
    repo: Path,
    tmp_path: Path,
) -> None:
    wt_root = tmp_path / "wt_root"
    conv_id = uuid.uuid4()

    # 未开启 Worktree 时的边界行为
    inactive_status = await get_conversation_worktree_status(repo, conv_id)
    assert inactive_status == {
        "active": False,
        "kind": "workspace",
        "root_path": str(repo.resolve()),
        "branch": "",
        "base_commit": "",
        "changed_files": [],
        "diff": "",
        "diff_truncated": False,
    }
    with pytest.raises(AppError) as not_active_err:
        await merge_conversation_worktree(repo, conv_id)
    assert not_active_err.value.status_code == 404
    assert not_active_err.value.code == "worktree_not_active"

    noop_discard = await discard_conversation_worktree(repo, conv_id)
    assert noop_discard["discarded"] is False
    assert noop_discard["branch"] == ""

    # 非 Git 目录禁止启用 Worktree
    plain_dir = tmp_path / "plain_dir"
    plain_dir.mkdir()
    with pytest.raises(AppError) as non_git_err:
        await enable_conversation_worktree(plain_dir, conv_id, worktree_root=wt_root)
    assert non_git_err.value.status_code == 400
    assert non_git_err.value.code == "not_a_git_repo"

    # 空 Worktree（仅含 .codehive/ 内部文件）合入：cleanup=False 保留，cleanup=True 清理
    enabled = await enable_conversation_worktree(repo, conv_id, worktree_root=wt_root)
    wt_path = Path(enabled["root_path"])
    (wt_path / ".codehive").mkdir(exist_ok=True)
    (wt_path / ".codehive" / "scratch.json").write_text("{}", encoding="utf-8")

    empty_keep = await merge_conversation_worktree(repo, conv_id, cleanup=False)
    assert empty_keep["merged"] is False
    assert empty_keep["changed_files"] == []
    assert empty_keep["cleaned_up"] is False
    assert wt_path.is_dir()
    assert get_bound_execution_root(conv_id) is not None

    empty_clean = await merge_conversation_worktree(repo, conv_id, cleanup=True)
    assert empty_clean["merged"] is False
    assert empty_clean["changed_files"] == []
    assert empty_clean["cleaned_up"] is True
    assert not wt_path.exists()
    assert _git(repo, "branch", "--list", enabled["branch"]).strip() == ""
    assert get_bound_execution_root(conv_id) is None
    assert get_worktree_session_info(conv_id) is None

    # 丢弃脏 Worktree 后再次调用应幂等返回 discarded=False
    conv_dirty = uuid.uuid4()
    dirty_res = await enable_conversation_worktree(repo, conv_dirty, worktree_root=wt_root)
    dirty_wt = Path(dirty_res["root_path"])
    (dirty_wt / "untracked.py").write_text("X = 1\n", encoding="utf-8", newline="\n")
    get_hot_graph().update_file(dirty_wt, "untracked.py")

    discarded = await discard_conversation_worktree(repo, conv_dirty)
    assert discarded["discarded"] is True
    assert discarded["branch"] == dirty_res["branch"]
    assert not dirty_wt.exists()
    assert _git(repo, "branch", "--list", dirty_res["branch"]).strip() == ""
    assert get_bound_execution_root(conv_dirty) is None
    assert get_worktree_session_info(conv_dirty) is None
    assert get_hot_graph().dirty_paths(dirty_wt) == set()

    again = await discard_conversation_worktree(repo, conv_dirty)
    assert again["discarded"] is False
