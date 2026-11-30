"""Phase 3 单元测试：会话级同类放行、UIBridge 交互调度、Plan 转执行引擎。"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from app.agent.compaction.plan_transition import build_execute_plan_prompt, extract_plan_todos
from app.agent.extensions.builtin.approval import (
    ApprovalRule,
    SessionApprovalRegistry,
    derive_session_rule,
    get_session_approvals,
)
from app.agent.extensions.ui_bridge import UIBridge


def _args(**kwargs: Any) -> str:
    return json.dumps(kwargs, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 1. SessionApprovalRegistry & derive_session_rule
# ---------------------------------------------------------------------------


def test_command_prefix_derivation_and_session_matching() -> None:
    registry = SessionApprovalRegistry()
    conv = "conv-cmd-1"

    rule = registry.allow_for_session(conv, "run_command", _args(command="pytest"))
    assert isinstance(rule, ApprovalRule)
    assert rule.scope == "command_prefix"
    assert rule.pattern == "pytest"
    assert rule.to_dict()["scope"] == "command_prefix"

    # 同类安全子参数自动放行
    assert registry.is_allowed_in_session(conv, "run_command", _args(command="pytest -q")) is True
    assert (
        registry.is_allowed_in_session(
            conv, "run_tests", _args(command=["pytest", "tests/test_demo.py"])
        )
        is True
    )

    # 非同一前缀或带风险连接符绝不放行
    assert registry.is_allowed_in_session(conv, "run_command", _args(command="pytest-cov")) is False
    assert registry.is_allowed_in_session(conv, "run_command", _args(command="ruff check")) is False
    assert (
        registry.is_allowed_in_session(conv, "run_command", _args(command="pytest && rm -rf /"))
        is False
    )
    assert (
        registry.is_allowed_in_session(conv, "run_command", _args(command="pytest && echo ok"))
        is False
    )
    assert (
        registry.is_allowed_in_session(conv, "run_command", _args(command=["pytest", "|", "cat"]))
        is False
    )
    # 不同会话互不污染
    assert (
        registry.is_allowed_in_session("conv-other", "run_command", _args(command="pytest -q"))
        is False
    )


def test_command_prefix_multi_token_variants() -> None:
    registry = SessionApprovalRegistry()
    conv = "conv-multi"

    uv_rule = registry.allow_for_session(
        conv, "run_tests", _args(command=["uv", "run", "pytest", "-q"])
    )
    assert uv_rule is not None and uv_rule.pattern == "uv run pytest"
    assert (
        registry.is_allowed_in_session(
            conv, "run_command", _args(command="uv run pytest tests/test_a.py")
        )
        is True
    )
    assert (
        registry.is_allowed_in_session(conv, "run_command", _args(command="uv run ruff check"))
        is False
    )

    py_rule = registry.allow_for_session(
        conv, "run_command", _args(command="python -m pytest tests/test_x.py")
    )
    assert py_rule is not None and py_rule.pattern == "python -m pytest"
    assert (
        registry.is_allowed_in_session(conv, "run_command", _args(command="python -m pytest -q"))
        is True
    )
    assert (
        registry.is_allowed_in_session(conv, "run_command", _args(command="python -m http.server"))
        is False
    )

    npm_rule = derive_session_rule("run_tests", _args(command="npm test -- --watch=false"))
    pnpm_rule = derive_session_rule("run_tests", _args(command=["pnpm", "test"]))
    assert npm_rule is not None and npm_rule.pattern == "npm test"
    assert pnpm_rule is not None and pnpm_rule.pattern == "pnpm test"


@pytest.mark.parametrize(
    "dangerous_cmd",
    [
        "rm -rf /",
        "rm -rf tmp_dir",
        "git push",
        "git push --force origin main",
        "git reset --hard",
        "echo hi | sh",
        "pytest && rm -rf /",
        ["sh", "-c", "rm -rf /"],
        "",
    ],
)
def test_dangerous_or_unparseable_commands_never_allow_session(
    dangerous_cmd: str | list[str],
) -> None:
    registry = SessionApprovalRegistry()
    raw_args = _args(command=dangerous_cmd)

    assert derive_session_rule("run_command", raw_args) is None
    assert registry.can_allow_session("run_command", raw_args) is False
    assert registry.allow_for_session("conv-redline", "run_command", raw_args) is None
    assert registry.is_allowed_in_session("conv-redline", "run_command", raw_args) is False


def test_write_dir_isolation_and_apply_patch_common_parent() -> None:
    registry = SessionApprovalRegistry()
    conv = "conv-write"

    rule = registry.allow_for_session(
        conv, "edit_file", _args(path="backend/tests/test_alpha.py", old_string="a", new_string="b")
    )
    assert rule is not None
    assert rule.scope == "write_dir"
    assert rule.pattern == "backend/tests"

    # 同目录与子目录放行
    assert (
        registry.is_allowed_in_session(
            conv, "write_file", _args(path="backend/tests/test_beta.py", content="x")
        )
        is True
    )
    assert (
        registry.is_allowed_in_session(
            conv, "edit_file", _args(path="backend/tests/unit/test_gamma.py")
        )
        is True
    )

    # 禁止越界到父目录、兄弟目录、同名 prefix 目录或路径穿越
    assert (
        registry.is_allowed_in_session(conv, "edit_file", _args(path="backend/app/main.py"))
        is False
    )
    assert (
        registry.is_allowed_in_session(conv, "write_file", _args(path="backend/conftest.py"))
        is False
    )
    assert (
        registry.is_allowed_in_session(
            conv, "write_file", _args(path="backend/tests_extra/test_evil.py")
        )
        is False
    )
    assert registry.is_allowed_in_session(conv, "write_file", _args(path="../outside.py")) is False

    # 多文件 apply_patch 要求所有受影响文件目录都在白名单内
    ok_patch = (
        "*** Begin Patch\n"
        "*** Add File: backend/tests/new_case.py\n"
        "+pass\n"
        "*** Update File: backend/tests/sub/helper.py\n"
        "+pass\n"
        "*** End Patch"
    )
    mixed_patch = (
        "*** Begin Patch\n"
        "*** Update File: backend/tests/new_case.py\n"
        "+pass\n"
        "*** Update File: backend/app/core/config.py\n"
        "+pass\n"
        "*** End Patch"
    )
    assert registry.is_allowed_in_session(conv, "apply_patch", _args(patch=ok_patch)) is True
    assert registry.is_allowed_in_session(conv, "apply_patch", _args(patch=mixed_patch)) is False

    # 根级文件提取 "." 且多目录公共父目录提取准确
    root_rule = derive_session_rule("write_file", _args(path="README.md", content="hi"))
    assert root_rule is not None and root_rule.pattern == "."

    patch_rule = derive_session_rule("apply_patch", _args(patch=ok_patch))
    assert patch_rule is not None and patch_rule.pattern == "backend/tests"

    unified_patch = "--- a/backend/tests/u1.py\n+++ b/backend/tests/u1.py\n@@ -1 +1 @@\n-a\n+b\n"
    unified_rule = derive_session_rule("apply_patch", _args(patch=unified_patch))
    assert unified_rule is not None and unified_rule.pattern == "backend/tests"


def test_tool_scope_dedup_list_clear_and_singleton() -> None:
    registry = SessionApprovalRegistry()
    conv = "conv-tools"

    r1 = registry.allow_for_session(conv, "github__create_issue", _args(title="bug"))
    r2 = registry.allow_for_session(conv, "github__create_issue", _args(title="another"))
    assert r1 is not None and r2 is not None
    assert r1.scope == "tool" and r1.pattern == "github__create_issue"
    assert len(registry.list_rules(conv)) == 1

    r3 = registry.allow_for_session(conv, "remember", _args(text="prefer pytest"))
    assert r3 is not None and r3.scope == "tool"
    assert len(registry.list_rules(conv)) == 2
    assert registry.is_allowed_in_session(conv, "remember", _args(text="anything")) is True

    registry.clear(conv)
    assert registry.list_rules(conv) == []
    assert registry.is_allowed_in_session(conv, "remember", _args(text="anything")) is False

    # 全局单例与 clear() 全清
    global_reg = get_session_approvals()
    assert global_reg is get_session_approvals()
    global_reg.allow_for_session("conv-global", "remember", "{}")
    assert len(global_reg.list_rules("conv-global")) == 1
    global_reg.clear()
    assert global_reg.list_rules("conv-global") == []

    # 并发读写不崩溃且正确去重
    def _worker(idx: int) -> None:
        registry.allow_for_session("conv-concurrent", "run_command", _args(command="pytest -q"))
        registry.is_allowed_in_session(
            "conv-concurrent", "run_command", _args(command=f"pytest -k case_{idx}")
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(_worker, range(16)))
    assert len(registry.list_rules("conv-concurrent")) == 1


# ---------------------------------------------------------------------------
# 2. interactions：会话绑定、list_pending、scope 透传与安全双写持久化
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_interactions_list_pending_scope_and_cleanup() -> None:
    bridge = UIBridge()
    conv_a = "conv-inter-a"
    conv_b = "conv-inter-b"
    item_a = bridge.create(
        "approval",
        {"tool": "run_command", "args": '{"command": "pytest"}'},
        conversation_id=conv_a,
        workspace_id="ws-1",
        request_id="req-fixed-1",
    )
    item_b = bridge.create(
        "question",
        {"question": "是否继续？"},
        conversation_id=conv_b,
        workspace_id="ws-1",
    )
    try:
        assert item_a.id == "req-fixed-1"
        assert item_a.conversation_id == conv_a
        assert item_a.workspace_id == "ws-1"
        assert item_a.created_at > 0

        pending_a = bridge.list_pending(conv_a)
        assert len(pending_a) == 1
        assert pending_a[0]["id"] == "req-fixed-1"
        assert pending_a[0]["kind"] == "approval"
        assert pending_a[0]["payload"]["tool"] == "run_command"
        assert "created_at" in pending_a[0]

        assert len(bridge.list_pending(conv_b)) == 1
        assert bridge.list_pending("conv-none") == []

        # resolve 透传 scope="session" 且待等唤醒后退出 list_pending
        assert bridge.resolve(item_a.id, approved=True, scope="session") is True
        decision_a = await bridge.wait(item_a, timeout=1)
        assert decision_a == {"approved": True, "answer": None, "scope": "session"}
        assert bridge.list_pending(conv_a) == []

        # 不传 scope 时保持原有返回结构
        assert bridge.resolve(item_b.id, approved=False, answer="取消") is True
        decision_b = await bridge.wait(item_b, timeout=1)
        assert decision_b == {"approved": False, "answer": "取消"}
        assert bridge.list_pending(conv_b) == []

        # 会话中断时 cancel_conversation 取消挂起请求
        item_c = bridge.create("approval", {"tool": "bash"}, conversation_id=conv_a)
        assert bridge.cancel_conversation(conv_a) == 1
        assert bridge.list_pending(conv_a) == []
        assert item_c.decision == {"approved": False, "answer": "", "cancelled": True}
    finally:
        bridge.clear()


# ---------------------------------------------------------------------------
# 3. plan_transition：Markdown 计划解析 Todo 与 Execute Plan 提示词生成
# ---------------------------------------------------------------------------


def test_extract_plan_todos_formats_dedup_cleanup_and_limit() -> None:
    plan_md = """
# 实施计划

```python
# 代码块里的假列表项不应被提取
1. fake_code_step
```

### Step 1: 调研 `approval_session.py` 现有契约
1. 新增 **会话规则推导** 与 `SessionApprovalRegistry`
2) 补充 `interactions.py` 的 `list_pending` 与双写持久化
- [ ] 新增 **会话规则推导** 与 `SessionApprovalRegistry`
- [x] 实现 `plan_transition.py` 解析函数
### 第二步：运行 `pytest` 回归验证

1. 这是一条非常非常长的步骤描述：""" + ("详情" * 150)

    todos = extract_plan_todos(plan_md, max_items=5)
    assert len(todos) == 5
    assert all(item["status"] == "pending" for item in todos)
    contents = [item["content"] for item in todos]

    assert contents[0] == "调研 approval_session.py 现有契约"
    assert contents[1] == "新增 会话规则推导 与 SessionApprovalRegistry"
    assert contents[2] == "补充 interactions.py 的 list_pending 与双写持久化"
    # 与第 2 条去重后直接来到 checkbox 第 2 项
    assert contents[3] == "实现 plan_transition.py 解析函数"
    assert contents[4] == "运行 pytest 回归验证"
    assert all("fake_code_step" not in c for c in contents)
    assert all("**" not in c and "`" not in c for c in contents)

    # 长度限制与 max_items=12 验证
    long_todos = extract_plan_todos(plan_md, max_items=12)
    assert len(long_todos[-1]["content"]) <= 200
    assert long_todos[-1]["content"].endswith("...")


def test_extract_plan_todos_paragraph_fallback_and_empty() -> None:
    assert extract_plan_todos("   \n  ") == []
    assert extract_plan_todos("1. step", max_items=0) == []

    plain_plan = "## 整体思路\n\n直接更新 `interactions.py` 中的挂起表结构并补全单元测试。"
    todos = extract_plan_todos(plain_plan)
    assert todos == [
        {
            "content": "直接更新 interactions.py 中的挂起表结构并补全单元测试。",
            "status": "pending",
        }
    ]

    bullet_plan = "- 第一步梳理契约\n- 第二步编写实现\n"
    assert extract_plan_todos(bullet_plan) == [
        {"content": "第一步梳理契约", "status": "pending"},
        {"content": "第二步编写实现", "status": "pending"},
    ]


def test_build_execute_plan_prompt_with_and_without_feedback() -> None:
    plan_md = "1. 修改核心模块\n2. 补充单测验证"
    todos = extract_plan_todos(plan_md)

    prompt_no_fb = build_execute_plan_prompt(plan_md, todos)
    assert "修改核心模块" in prompt_no_fb
    assert "1. [pending] 修改核心模块" in prompt_no_fb
    assert "直接开始" in prompt_no_fb
    assert "补充修改意见" not in prompt_no_fb

    prompt_with_fb = build_execute_plan_prompt(
        plan_md,
        todos,
        feedback="请顺便保留向后兼容的默认值。",
    )
    assert "补充修改意见" in prompt_with_fb
    assert "请顺便保留向后兼容的默认值。" in prompt_with_fb
    assert "2. [pending] 补充单测验证" in prompt_with_fb
