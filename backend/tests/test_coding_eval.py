# ruff: noqa: E402
"""CodeHive Coding Agent Phase 3 Execution Pass@1 评测集与引擎验收测试。"""

from __future__ import annotations

import pytest

pytest.skip('基线验收测试：待 M2-M4 对应扩展迁回后解除跳过', allow_module_level=True)


import dataclasses
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from app.ai.gateway import ToolCall, ToolLLMResult
from app.ai import runtime as ai_runtime

REPO_ROOT = Path(__file__).resolve().parents[2]
DATASET_PATH = REPO_ROOT / "benchmarks" / "datasets" / "coding_tasks.json"
EVAL_SCRIPT_PATH = REPO_ROOT / "benchmarks" / "coding_eval.py"


def _load_coding_eval() -> Any:
    """按路径加载评测脚本，保持 benchmarks/ 无需安装包即可在单测中导入。"""
    assert EVAL_SCRIPT_PATH.is_file(), f"missing eval script: {EVAL_SCRIPT_PATH}"
    mod_name = "coding_eval_under_test"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, EVAL_SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


coding_eval = _load_coding_eval()


def test_dataset_schema_completeness_and_categories() -> None:
    """校验真实 coding_tasks.json 共 10 题、Schema 完整且覆盖 5 类典型编码任务。"""
    tasks = coding_eval.load_dataset(DATASET_PATH)
    assert len(tasks) == 10

    expected_ids = {f"ct-{idx:02d}" for idx in range(1, 11)}
    actual_ids = {task["id"] for task in tasks}
    assert actual_ids == expected_ids

    category_counts: dict[str, int] = {}
    for task in tasks:
        category = str(task["category"])
        category_counts[category] = category_counts.get(category, 0) + 1
        assert str(task["title"]).strip()
        assert str(task["prompt"]).strip()
        assert isinstance(task["files"], dict) and len(task["files"]) >= 2
        assert isinstance(task["fail_to_pass"], dict) and len(task["fail_to_pass"]) >= 1
        assert isinstance(task["pass_to_pass"], dict) and len(task["pass_to_pass"]) >= 1
        assert isinstance(task["reference_edits"], list) and len(task["reference_edits"]) >= 1
        for edit in task["reference_edits"]:
            assert edit["path"] in task["files"]
            assert edit["old_string"]
            assert "new_string" in edit

    assert category_counts == {
        "single_bugfix": 2,
        "boundary_edge": 2,
        "cross_file_signature": 2,
        "multi_module_flow": 2,
        "new_feature": 2,
    }


def test_reference_eval_all_tasks_pass_at_1() -> None:
    """全量 10 道题在 verify_baseline=True 下应用 reference_edits 后 10/10 Pass@1 且编辑首中率 1.0。"""
    tasks = coding_eval.load_dataset(DATASET_PATH)
    results = [
        coding_eval.evaluate_task(task, runner="reference", verify_baseline=True) for task in tasks
    ]

    for res in results:
        assert res["baseline_valid"] is True, f"{res['task_id']} baseline invalid: {res['error']}"
        assert res["baseline_pass_to_pass_ok"] is True
        assert res["baseline_fail_to_pass_ok"] is False
        assert res["passed"] is True, (
            f"{res['task_id']} failed: error={res['error']!r}\n"
            f"fail_to_pass={res['fail_to_pass_output']}\n"
            f"pass_to_pass={res['pass_to_pass_output']}"
        )
        assert res["fail_to_pass_ok"] is True
        assert res["pass_to_pass_ok"] is True
        assert res["edit_first_hit_rate"] == 1.0

    summary = coding_eval.aggregate_metrics(results)
    assert summary["total"] == 10
    assert summary["passed"] == 10
    assert summary["pass_at_1"] == 1.0
    assert summary["edit_first_hit_rate"] == 1.0
    assert summary["doom_loop_rate"] == 0.0


def test_aggregate_metrics_and_markdown_ablation_report() -> None:
    """校验 aggregate_metrics 计算口径及 render_markdown_report 的 graph vs grep 消融对比表。"""
    graph_results = [
        {
            "task_id": "ct-01",
            "title": "计价修复",
            "category": "single_bugfix",
            "runner": "agent",
            "mode": "graph",
            "baseline_valid": True,
            "passed": True,
            "edit_attempts": 2,
            "edit_first_hits": 2,
            "tool_rounds": 4,
            "self_heal_events": 1,
            "self_heal_opportunities": 1,
            "doom_loop_triggered": False,
            "tokens_in": 1200,
            "tokens_out": 300,
            "duration_s": 1.2,
            "error": "",
        },
        {
            "task_id": "ct-05",
            "title": "签名扩展",
            "category": "cross_file_signature",
            "runner": "agent",
            "mode": "graph",
            "baseline_valid": True,
            "passed": True,
            "edit_attempts": 4,
            "edit_first_hits": 3,
            "tool_rounds": 6,
            "self_heal_events": 0,
            "self_heal_opportunities": 0,
            "doom_loop_triggered": False,
            "tokens_in": 1800,
            "tokens_out": 450,
            "duration_s": 1.8,
            "error": "",
        },
    ]
    grep_results = [
        {
            "task_id": "ct-01",
            "title": "计价修复",
            "category": "single_bugfix",
            "runner": "agent",
            "mode": "grep",
            "baseline_valid": True,
            "passed": True,
            "edit_attempts": 2,
            "edit_first_hits": 1,
            "tool_rounds": 7,
            "self_heal_events": 1,
            "self_heal_opportunities": 2,
            "doom_loop_triggered": False,
            "tokens_in": 2000,
            "tokens_out": 500,
            "duration_s": 2.0,
            "error": "",
        },
        {
            "task_id": "ct-05",
            "title": "签名扩展",
            "category": "cross_file_signature",
            "runner": "agent",
            "mode": "grep",
            "baseline_valid": True,
            "passed": False,
            "edit_attempts": 2,
            "edit_first_hits": 1,
            "tool_rounds": 11,
            "self_heal_events": 0,
            "self_heal_opportunities": 1,
            "doom_loop_triggered": True,
            "tokens_in": 3200,
            "tokens_out": 700,
            "duration_s": 3.0,
            "error": "failed",
        },
    ]

    graph_summary = coding_eval.aggregate_metrics(graph_results)
    grep_summary = coding_eval.aggregate_metrics(grep_results)

    assert graph_summary["total"] == 2
    assert graph_summary["passed"] == 2
    assert graph_summary["pass_at_1"] == 1.0
    assert graph_summary["edit_first_hit_rate"] == round(5 / 6, 4)
    assert graph_summary["self_heal_rate"] == 1.0
    assert graph_summary["doom_loop_rate"] == 0.0
    assert graph_summary["avg_tool_rounds"] == 5.0
    assert graph_summary["total_tokens_in"] == 3000
    assert graph_summary["total_tokens_out"] == 750
    assert graph_summary["duration_s"] == 3.0

    assert grep_summary["pass_at_1"] == 0.5
    assert grep_summary["edit_first_hit_rate"] == 0.5
    assert grep_summary["self_heal_rate"] == round(1 / 3, 4)
    assert grep_summary["doom_loop_rate"] == 0.5
    assert grep_summary["avg_tool_rounds"] == 9.0

    report = coding_eval.render_markdown_report(
        graph_summary, graph_results, baseline_summary=grep_summary
    )
    assert "Execution Pass@1" in report
    assert "Code Graph 消融对比（graph vs grep）" in report
    assert "100.0%" in report
    assert "50.0%" in report
    assert "ct-01" in report and "ct-05" in report


def test_run_agent_task_end_to_end_self_heal_with_fake_gateway() -> None:
    """离线注入 FakeGateway 端到端走通真实工具循环：先触发诊断/测试失败 → 自愈改对 → Pass@1。"""
    tasks = coding_eval.load_dataset(DATASET_PATH)
    ct01 = next(t for t in tasks if t["id"] == "ct-01")

    class SelfHealFakeGateway:
        def __init__(self) -> None:
            self.turn = 0
            self.seen_tool_names: list[str] = []
            self.saw_explore_source = False
            self.saw_l1_diagnostic = False
            self.saw_l2_test_failure = False

        async def complete_with_tools(self, messages, tools, **_kwargs):
            self.turn += 1
            if not self.seen_tool_names:
                self.seen_tool_names = [t["function"]["name"] for t in tools]

            if self.turn == 1:
                # 1. graph 模式下先用 explore_code 探查热图谱，再用 read_file 满足 Read-Before-Edit 守卫
                return ToolLLMResult(
                    content="",
                    tokens_in=150,
                    tokens_out=40,
                    tool_calls=[
                        ToolCall(
                            id="tc_explore",
                            name="explore_code",
                            arguments=json.dumps({"symbols": ["calculate_invoice"]}),
                        ),
                        ToolCall(
                            id="tc_read",
                            name="read_file",
                            arguments=json.dumps({"path": "pricing/calculator.py"}),
                        ),
                    ],
                )

            if self.turn == 2:
                # 校验 HotGraphOverlay 在离线环境下已支撑 explore_code 返回源码
                explore_msg = next(
                    (m["content"] for m in messages if m.get("tool_call_id") == "tc_explore"),
                    "",
                )
                assert '"found": true' in explore_msg
                assert "calculate_invoice" in explore_msg
                self.saw_explore_source = True

                # 2. 故意写入语法错误触发 L1 diagnostics 报错
                return ToolLLMResult(
                    content="",
                    tokens_in=180,
                    tokens_out=55,
                    tool_calls=[
                        ToolCall(
                            id="tc_edit_syntax_err",
                            name="edit_file",
                            arguments=json.dumps(
                                {
                                    "path": "pricing/calculator.py",
                                    "old_string": "    return round(total, 2)",
                                    "new_string": "    return apply_tax(total, tax_rate",
                                }
                            ),
                        )
                    ],
                )

            if self.turn == 3:
                syntax_msg = next(
                    (
                        m["content"]
                        for m in messages
                        if m.get("tool_call_id") == "tc_edit_syntax_err"
                    ),
                    "",
                )
                assert "diagnostics" in syntax_msg
                self.saw_l1_diagnostic = True

                # 3. 修正语法错误但故意保留逻辑错误（+ 1.0），触发后续 L2 测试失败
                return ToolLLMResult(
                    content="",
                    tokens_in=200,
                    tokens_out=60,
                    tool_calls=[
                        ToolCall(
                            id="tc_edit_buggy_logic",
                            name="edit_file",
                            arguments=json.dumps(
                                {
                                    "path": "pricing/calculator.py",
                                    "old_string": "    return apply_tax(total, tax_rate",
                                    "new_string": "    return round(total + 1.0, 2)",
                                }
                            ),
                        )
                    ],
                )

            if self.turn == 4:
                # 4. 使用 find_affected_tests + run_tests 运行回归测试，预期失败触发 L2 降噪摘要
                return ToolLLMResult(
                    content="",
                    tokens_in=220,
                    tokens_out=45,
                    tool_calls=[
                        ToolCall(
                            id="tc_affected",
                            name="find_affected_tests",
                            arguments=json.dumps({"paths": ["pricing/calculator.py"]}),
                        ),
                        ToolCall(
                            id="tc_test_fail",
                            name="run_tests",
                            arguments=json.dumps(
                                {"command": ["pytest", "-q", "tests/test_regression_ct01.py"]}
                            ),
                        ),
                    ],
                )

            if self.turn == 5:
                fail_msg = next(
                    (m["content"] for m in messages if m.get("tool_call_id") == "tc_test_fail"),
                    "",
                )
                assert '"ok": false' in fail_msg
                assert "failure_summary" in fail_msg
                assert "AssertionError" in fail_msg
                self.saw_l2_test_failure = True

                # 5. 根据报错自愈并写入正确实现
                correct_body = (
                    "    discounted = sum(item.unit_price * item.quantity for item in items)\n"
                    "    fixed_coupons: list[Coupon] = []\n"
                    "    percent_coupons: list[Coupon] = []\n"
                    "    for coupon in coupons or []:\n"
                    '        if coupon.kind == "fixed":\n'
                    "            fixed_coupons.append(coupon)\n"
                    '        elif coupon.kind == "percent":\n'
                    "            percent_coupons.append(coupon)\n"
                    "        else:\n"
                    '            raise ValueError(f"unsupported coupon kind: {coupon.kind}")\n'
                    "    for coupon in fixed_coupons:\n"
                    "        discounted = max(0.0, discounted - coupon.value)\n"
                    "    for coupon in percent_coupons:\n"
                    "        discounted = max(0.0, discounted * (1.0 - (coupon.value / 100.0)))\n"
                    "    return apply_tax(discounted, tax_rate)"
                )
                old_block = (
                    "    subtotal = sum(item.unit_price * item.quantity for item in items)\n"
                    "    total = apply_tax(subtotal, tax_rate)\n"
                    "    for coupon in coupons or []:\n"
                    '        if coupon.kind == "fixed":\n'
                    "            total -= coupon.value\n"
                    '        elif coupon.kind == "percent":\n'
                    "            total *= 1.0 - (coupon.value / 100.0)\n"
                    "        else:\n"
                    '            raise ValueError(f"unsupported coupon kind: {coupon.kind}")\n'
                    "    return round(total + 1.0, 2)"
                )
                return ToolLLMResult(
                    content="",
                    tokens_in=260,
                    tokens_out=95,
                    tool_calls=[
                        ToolCall(
                            id="tc_edit_fix",
                            name="edit_file",
                            arguments=json.dumps(
                                {
                                    "path": "pricing/calculator.py",
                                    "old_string": old_block,
                                    "new_string": correct_body,
                                }
                            ),
                        )
                    ],
                )

            if self.turn == 6:
                # 6. 复跑测试通过
                return ToolLLMResult(
                    content="",
                    tokens_in=210,
                    tokens_out=35,
                    tool_calls=[
                        ToolCall(
                            id="tc_test_pass",
                            name="run_tests",
                            arguments=json.dumps(
                                {"command": ["pytest", "-q", "tests/test_regression_ct01.py"]}
                            ),
                        )
                    ],
                )

            pass_msg = next(
                (m["content"] for m in messages if m.get("tool_call_id") == "tc_test_pass"),
                "",
            )
            assert '"ok": true' in pass_msg
            return ToolLLMResult(
                content="已修复折扣与计税顺序及负值截断缺陷，回归测试全部通过。",
                tokens_in=190,
                tokens_out=30,
            )

    gw = SelfHealFakeGateway()
    res = coding_eval.evaluate_task(
        ct01,
        runner="agent",
        mode="graph",
        gateway=gw,
        verify_baseline=True,
    )

    assert "explore_code" in gw.seen_tool_names
    assert "find_affected_tests" in gw.seen_tool_names
    assert gw.saw_explore_source is True
    assert gw.saw_l1_diagnostic is True
    assert gw.saw_l2_test_failure is True

    assert res["baseline_valid"] is True
    assert res["passed"] is True
    assert res["fail_to_pass_ok"] is True
    assert res["pass_to_pass_ok"] is True
    assert res["edit_attempts"] == 3
    assert res["edit_first_hits"] == 3
    assert res["self_heal_events"] == 2
    assert res["self_heal_opportunities"] == 2
    assert res["doom_loop_triggered"] is False
    assert res["tool_rounds"] == 7
    assert res["tokens_in"] == 1410
    assert res["tokens_out"] == 360


def test_grep_mode_filters_graph_tools_and_missing_llm_fails_gracefully(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """校验 grep 消融模式屏蔽图谱工具，且未配置 LLM 时返回清晰错误信息不崩溃。"""
    tasks = coding_eval.load_dataset(DATASET_PATH)
    ct01 = next(t for t in tasks if t["id"] == "ct-01")

    class GrepInspectGateway:
        def __init__(self) -> None:
            self.tool_names: list[str] = []

        async def complete_with_tools(self, messages, tools, **_kwargs):
            self.tool_names = [t["function"]["name"] for t in tools]
            return ToolLLMResult(content="仅检查工具集。")

    gw = GrepInspectGateway()
    grep_res = coding_eval.run_agent_task(ct01, tmp_path, mode="grep", gateway=gw)
    assert grep_res["error"] == ""
    assert "explore_code" not in gw.tool_names
    assert "search_code" not in gw.tool_names
    assert "find_affected_tests" not in gw.tool_names
    assert "grep" in gw.tool_names
    assert "read_file" in gw.tool_names
    assert "edit_file" in gw.tool_names

    unconfigured = dataclasses.replace(
        ai_runtime.env_config(), llm_provider="openai", llm_api_key=""
    )
    monkeypatch.setattr(ai_runtime, "_current", unconfigured)
    no_llm_res = coding_eval.run_agent_task(ct01, tmp_path, mode="graph", gateway=None)
    assert "未配置真实 LLM" in no_llm_res["error"]
    assert no_llm_res["tool_rounds"] == 0


def test_cli_main_writes_report_and_respects_no_write(tmp_path: Path) -> None:
    """校验 CLI main 支持 --task 过滤、--output-dir 落盘与 --no-write 模式。"""
    out_dir = tmp_path / "eval_out"
    rc_write = coding_eval.main(
        [
            "--dataset",
            str(DATASET_PATH),
            "--runner",
            "reference",
            "--task",
            "ct-01",
            "--output-dir",
            str(out_dir),
        ]
    )
    assert rc_write == 0
    assert (out_dir / "summary.json").is_file()
    assert (out_dir / "results.json").is_file()
    assert (out_dir / "report.md").is_file()

    saved_summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
    assert saved_summary["total"] == 1
    assert saved_summary["passed"] == 1
    assert saved_summary["pass_at_1"] == 1.0

    no_write_dir = tmp_path / "should_not_exist"
    rc_nowrap = coding_eval.main(
        [
            "--dataset",
            str(DATASET_PATH),
            "--runner",
            "reference",
            "--task",
            "ct-02",
            "--output-dir",
            str(no_write_dir),
            "--no-write",
        ]
    )
    assert rc_nowrap == 0
    assert not no_write_dir.exists()
