"""Harness v2 H4 #1 收口 · node provider 的**真实 handler** 接入层。

``node_providers.py`` 只提供注册表与 runner 骨架，默认 handler 返回固定结构占位
输出。本模块把 planner / coder / tester / reviewer 四个角色换成接真实组件的
handler，coordinator 仍沿用占位实现：

- **coder**：走 ``chat_tool_bridge.run_search_code_via_pipeline``（ToolPipeline 的
  只读检索链，与 Chat ``search_code`` 同一条真实路径）做代码检索。无 DB 会话 /
  无索引 / 检索失败时降级为 ``{"summary": "no evidence", "result": {"citations": []}}``。
- **tester**：走 ``sandbox.SubprocessSandbox`` 跑一条**无副作用**命令
  （``python -c "print(1)"``，argv 列表 + ``shell=False``）；超时 / 启动失败 /
  注入 runner 异常时降级为 ``returncode=-1`` 的 summary，不抛。
- **planner**：不调 LLM，按输入 ``goal`` 生成确定性计划（可注入 ``planner``）。
- **reviewer**：确定性审批策略——上游 ``citations`` / ``evidence_pack_ids`` 非空
  则 ``approve``，否则 ``reject``（可注入 ``reviewer`` 策略函数）。
- **coordinator**：复用 ``node_providers.make_placeholder_handler("coordinator")``。

硬约束（与 ``node_providers`` 的 I8 结构性保证一致）：

- 所有 handler 只接收 ``(node, inputs)``、只返回 dict、**不抛异常**（内部
  try/except 降级），因此「检索不到证据」「测试跑不起来」不会被误结算成
  ``FAILED``；只有 handler 自身真抛异常时 ``build_node_runner`` 才转 FAILED。
- **不写真实工作区**：tester 只跑固定安全命令，不落盘、不改文件。
- **不接真实 LLM / 不落库 / 不发网络**：coder 的默认路径在 ``db is None`` 时
  不会导入 agents 层、不会触发 embedding 端点，直接 fail-closed 降级。

明确的未落地边界（不声称 H4 Phase 完成）：

- 真实 DB 会话 / 索引作业未在本模块内装配：``make_coder_handler(db=...)`` 才会
  解析 ``_search_code_core``，本刀的测试只覆盖注入 ``search_fn`` 与「无索引降级」
  两条路径；
- 检索返回的 citations 只有同时具备 ``snapshot_id`` + ``artifact_hash`` 时才能
  升格为契约要求的 ``NodeResult.citations``（``CitationRef``），否则保留在
  ``result.citations`` 里，由 reviewer 从上游 output 读取；
- 未做深层 schema 校验、未接 ``build_evidence_pack`` 生成 EvidencePack、
  未接真实 ApplyGate / PatchOverlay。
"""

from __future__ import annotations

import inspect
import logging
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from app.harness.chat_tool_bridge import run_search_code_via_pipeline
from app.harness.contracts import AgentNode, CitationRef, Enforcement
from app.harness.node_providers import (
    NodeHandler,
    NodeProviderRegistry,
    NodeProviderSpec,
    make_placeholder_handler,
)
from app.harness.sandbox import SubprocessSandbox

logger = logging.getLogger(__name__)

#: coder 默认检索的 top_k（与 ``run_search_code_via_pipeline`` 的 1..10 钳制兼容）。
DEFAULT_SEARCH_TOP_K = 5
#: tester 的安全命令：只打印一个数字，不读写文件、不联网、不留副作用。
DEFAULT_TEST_COMMAND: tuple[str, ...] = (sys.executable, "-c", "print(1)")
#: tester 的默认超时（秒）；超时由 ``SubprocessSandbox`` 转成 ``timed_out=True``。
DEFAULT_TEST_TIMEOUT_S = 10.0

#: 可注入的检索入口：``query -> (search_code output, citations)``（异步）。
SearchFn = Callable[[str], Awaitable[tuple[dict[str, Any], list[dict[str, Any]]]]]
#: 可注入的测试执行器：``argv -> CommandResult``（同步或异步均可）。
TestRunner = Callable[[list[str]], Any]
#: 可注入的计划生成器：``goal -> 步骤列表``（同步或异步均可）。
PlannerFn = Callable[[str], Any]
#: 可注入的审查策略：``evidence -> bool``（True 表示 approve，同步或异步均可）。
ReviewerFn = Callable[[dict[str, Any]], Any]


# ---------------------------------------------------------------------------
# 公共小工具
# ---------------------------------------------------------------------------


async def _awaited(value: Any) -> Any:
    """统一消费同步 / 异步返回值（注入点两种都支持）。"""

    if inspect.isawaitable(value):
        return await value
    return value


def _run_inputs(inputs: Mapping[str, Any]) -> Mapping[str, Any]:
    value = inputs.get("run_inputs") if isinstance(inputs, Mapping) else None
    return value if isinstance(value, Mapping) else {}


def _goal_text(inputs: Mapping[str, Any], *, limit: int = 200) -> str:
    """从 ``inputs["run_inputs"]`` 取 goal（兼容 ``query``），只做确定性截断。"""

    run_inputs = _run_inputs(inputs)
    for key in ("goal", "query"):
        value = run_inputs.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:limit]
    return ""


def _as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _enforcement_value(value: Any) -> str:
    if isinstance(value, Enforcement):
        return value.value
    if isinstance(value, str) and value:
        return value
    return Enforcement.NOT_APPLICABLE.value


def _no_evidence_output() -> dict[str, Any]:
    """无可信证据时的统一降级输出（**不抛**，由 runner 结算为 COMPLETED）。"""

    return {"summary": "no evidence", "result": {"citations": []}}


# ---------------------------------------------------------------------------
# coder：真实检索（chat_tool_bridge.run_search_code_via_pipeline）
# ---------------------------------------------------------------------------


def _contract_citation(item: Any) -> dict[str, Any] | None:
    """只有能通过 ``CitationRef`` 校验的引用才升格为 ``NodeResult.citations``。

    ``search_code`` 的原生 citation 是 path/start_line/end_line/score，没有
    ``snapshot_id`` / ``artifact_hash``；这类引用留在 ``result.citations`` 里，
    **不伪造**快照与哈希去凑契约。
    """

    if not isinstance(item, Mapping):
        return None
    payload = {
        "path": item.get("path"),
        "start_line": item.get("start_line"),
        "end_line": item.get("end_line"),
        "snapshot_id": item.get("snapshot_id"),
        "artifact_hash": item.get("artifact_hash"),
        "symbol_id": item.get("symbol_id"),
        "chunk_id": item.get("chunk_id"),
    }
    try:
        return CitationRef.model_validate(payload).model_dump(mode="json")
    except Exception:  # noqa: BLE001 - 单条引用不合契约只降级这条，不影响整体
        return None


def _preview_of(citations: Sequence[Any]) -> str:
    if not citations:
        return ""
    first = citations[0]
    if not isinstance(first, Mapping):
        return ""
    path = first.get("path")
    if not isinstance(path, str) or not path:
        return ""
    return f"{path}:{first.get('start_line')}-{first.get('end_line')}"


def _resolve_default_core(db: Any) -> Any:
    """解析真实检索核心 ``_search_code_core``；无 DB 会话时 fail-closed 返回 None。

    ``db is None`` 意味着没有可检索的索引：此时**不导入** agents 层、不触发
    embedding / rerank 端点，直接让 ToolPipeline 走「无 core」的失败分支，由
    coder handler 降级为空证据。
    """

    if db is None:
        return None
    try:
        from app.agents.chat_tools import _search_code_core

        return _search_code_core
    except Exception as exc:  # noqa: BLE001 - 解析失败只降级，不打断 Run
        logger.warning("search_code core unavailable: %s", exc)
        return None


def _default_search_fn(
    *,
    db: Any,
    index_job_id: Any,
    root: Path | None,
    core: Any,
) -> SearchFn:
    """默认检索入口：真实走 ToolPipeline 的 ``search_code`` 链。"""

    async def search(query: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        active_core = core if core is not None else _resolve_default_core(db)
        output, citations, _frozen = await run_search_code_via_pipeline(
            {"query": query, "top_k": DEFAULT_SEARCH_TOP_K},
            db=db,
            index_job_id=index_job_id,
            root=root,
            core=active_core,
        )
        if not isinstance(output, dict):
            return {}, []
        return output, [item for item in citations if isinstance(item, dict)]

    return search


def make_coder_handler(
    *,
    search_fn: SearchFn | None = None,
    db: Any = None,
    index_job_id: Any = None,
    root: Path | None = None,
    core: Any = None,
) -> NodeHandler:
    """真实 coder handler：检索代码 → citations；无证据时降级为 ``no evidence``。

    输入约定与 ``RunEngineCore._node_input`` 一致：``inputs["run_inputs"]["goal"]``
    作为检索 query，缺省回退到 ``node.node_id``。

    输出：

    - 成功：``{"summary", "citations"?, "result": {"citations", "preview", "query"}}``，
      其中 ``citations`` 顶层键只在引用能通过 ``CitationRef`` 时出现（
      ``build_node_runner`` 会把它拆进 ``NodeResult.citations``）；
    - 无索引 / 检索失败 / ``ok=False``：``{"summary": "no evidence",
      "result": {"citations": []}}``，**不抛**。
    """

    search = (
        search_fn
        if search_fn is not None
        else _default_search_fn(db=db, index_job_id=index_job_id, root=root, core=core)
    )

    async def handler(node: AgentNode, inputs: dict[str, Any]) -> dict[str, Any]:
        query = _goal_text(inputs) or node.node_id
        try:
            output, raw_citations = await search(query)
        except Exception as exc:  # noqa: BLE001 - 检索失败必须降级，不能打断 Run
            logger.warning("coder search failed for %r: %s", query, exc)
            return _no_evidence_output()
        if not isinstance(output, Mapping) or not output.get("ok", False):
            return _no_evidence_output()

        citations = [dict(item) for item in raw_citations if isinstance(item, Mapping)]
        contract_citations = [
            upgraded for item in citations if (upgraded := _contract_citation(item))
        ]
        payload: dict[str, Any] = {
            "summary": f"search_code returned {len(citations)} citation(s)",
            "result": {
                "citations": citations,
                "preview": _preview_of(citations),
                "query": query,
            },
        }
        if contract_citations:
            payload["citations"] = contract_citations
        return payload

    return handler


# ---------------------------------------------------------------------------
# tester：SubprocessSandbox（无副作用命令）
# ---------------------------------------------------------------------------


def _command_payload(result: Any) -> dict[str, Any]:
    returncode = getattr(result, "returncode", -1)
    duration = getattr(result, "duration_s", 0.0)
    timed_out = bool(getattr(result, "timed_out", False))
    safe_returncode = (
        returncode
        if isinstance(returncode, int) and not isinstance(returncode, bool)
        else -1
    )
    safe_duration = (
        float(duration)
        if isinstance(duration, (int, float)) and not isinstance(duration, bool)
        else 0.0
    )
    return {
        "returncode": safe_returncode,
        "duration_s": safe_duration,
        "enforcement": _enforcement_value(getattr(result, "enforcement", None)),
        "timed_out": timed_out,
        "ok": safe_returncode == 0 and not timed_out,
    }


def make_tester_handler(*, runner: TestRunner | None = None) -> NodeHandler:
    """真实 tester handler：``SubprocessSandbox`` 跑一条安全命令。

    ``runner`` 可注入（同步 / 异步），签名 ``argv -> CommandResult``，供测试用
    固定结果替换真实子进程。默认命令是 ``python -c "print(1)"``，不读写文件、
    不联网。超时 / 启动失败 / 注入 runner 抛异常 → ``returncode=-1`` 的降级
    summary，**不抛**。
    """

    async def handler(node: AgentNode, inputs: dict[str, Any]) -> dict[str, Any]:
        del node, inputs  # 本刀 tester 不消费上游输入，只跑固定安全命令
        command = list(DEFAULT_TEST_COMMAND)
        try:
            if runner is None:
                result = await SubprocessSandbox().run_command(
                    command, timeout_s=DEFAULT_TEST_TIMEOUT_S
                )
            else:
                result = await _awaited(runner(command))
        except Exception as exc:  # noqa: BLE001 - 执行失败必须降级，不能打断 Run
            reason = f"{type(exc).__name__}: {exc}"[:300]
            logger.warning("tester execution failed: %s", reason)
            return {
                "summary": f"test execution degraded: {reason}",
                "result": {
                    "returncode": -1,
                    "duration_s": 0.0,
                    "enforcement": Enforcement.NOT_APPLICABLE.value,
                    "timed_out": False,
                    "ok": False,
                },
            }

        payload = _command_payload(result)
        if payload["timed_out"]:
            summary = f"test command timed out after {DEFAULT_TEST_TIMEOUT_S:g}s"
        elif payload["ok"]:
            summary = "test command exited 0"
        else:
            summary = f"test command exited {payload['returncode']}"
        return {"summary": summary, "result": payload}

    return handler


# ---------------------------------------------------------------------------
# planner：确定性计划（不调 LLM）
# ---------------------------------------------------------------------------

_DEFAULT_PLAN_STEPS: tuple[str, ...] = (
    "locate relevant code for the goal",
    "collect evidence and citations",
    "draft the change set",
    "run tests in the sandbox",
    "review evidence before merge",
)


def make_planner_handler(*, planner: PlannerFn | None = None) -> NodeHandler:
    """确定性 planner handler：不调 LLM，按 ``goal`` 派生固定步骤。

    注入 ``planner``（``goal -> [str]``，同步 / 异步）时用其返回值；注入失败或
    返回空列表时回退到默认步骤，**不抛**。
    """

    async def handler(node: AgentNode, inputs: dict[str, Any]) -> dict[str, Any]:
        del node  # 计划只由输入 goal 决定，保持确定性
        goal = _goal_text(inputs)
        steps: list[str] = []
        if planner is not None:
            try:
                produced = await _awaited(planner(goal))
                if isinstance(produced, (list, tuple)):
                    steps = [str(step) for step in produced if str(step).strip()]
            except Exception as exc:  # noqa: BLE001 - 注入策略失败只回退，不抛
                logger.warning("planner hook failed: %s", exc)
        if not steps:
            label = goal or "(unspecified goal)"
            steps = [f"restate goal: {label}", *_DEFAULT_PLAN_STEPS]
        return {
            "summary": f"plan with {len(steps)} step(s)",
            "result": {"goal": goal, "steps": steps},
        }

    return handler


# ---------------------------------------------------------------------------
# reviewer：结构化与确定性审批策略
# ---------------------------------------------------------------------------


class ReviewSeverity:
    BLOCKER = "BLOCKER"
    MAJOR = "MAJOR"
    MINOR = "MINOR"
    NIT = "NIT"
    CLEAN = "CLEAN"


_SEVERITY_ORDER = {
    ReviewSeverity.BLOCKER: 4,
    ReviewSeverity.MAJOR: 3,
    ReviewSeverity.MINOR: 2,
    ReviewSeverity.NIT: 1,
    ReviewSeverity.CLEAN: 0,
}


def _collect_evidence(inputs: Mapping[str, Any]) -> dict[str, Any]:
    """从上游 ``NodeResult`` 投影里收集 citations / evidence_pack_ids / test_results。

    读两处：``NodeResult.citations``（契约字段）与 ``NodeResult.output.result``
    里的同名键（coder 未带 snapshot/hash 时引用只存在于这里）。按 node_id 排序
    遍历，保证确定性。
    """

    citations: list[Any] = []
    pack_ids: list[Any] = []
    test_results: list[dict[str, Any]] = []
    upstream = inputs.get("upstream")
    if not isinstance(upstream, Mapping):
        return {
            "citations": citations,
            "evidence_pack_ids": pack_ids,
            "test_results": test_results,
        }
    for node_id in sorted(upstream, key=str):
        entry = upstream[node_id]
        if not isinstance(entry, Mapping):
            continue
        citations.extend(_as_list(entry.get("citations")))
        pack_ids.extend(_as_list(entry.get("evidence_pack_ids")))
        output = entry.get("output")
        if isinstance(output, Mapping):
            result = output.get("result")
            source = result if isinstance(result, Mapping) else output
            citations.extend(_as_list(source.get("citations")))
            pack_ids.extend(_as_list(source.get("evidence_pack_ids")))
            if "returncode" in source:
                test_results.append({
                    "node_id": str(node_id),
                    "returncode": source.get("returncode"),
                    "ok": bool(source.get("ok", False)),
                    "timed_out": bool(source.get("timed_out", False)),
                    "enforcement": source.get("enforcement"),
                })
    return {
        "citations": citations,
        "evidence_pack_ids": pack_ids,
        "test_results": test_results,
    }


def make_reviewer_handler(*, reviewer: ReviewerFn | None = None) -> NodeHandler:
    """结构化确定性 reviewer handler：结合硬测试证据与结构化 severity 判定。

    判定规则：
    1. **硬测试证据优先**：若上游包含失败的测试（returncode != 0 或 timed_out），
       直接判定为 BLOCKER，必须 reject。
    2. **结构化分级（BLOCKER/MAJOR/MINOR/NIT）**：
       - BLOCKER / MAJOR：阻断合并（verdict = reject）
       - MINOR / NIT：软建议与代码风格改进，不阻断合并（verdict = approve）
       - 彻底消除传统子串模糊匹配（如 'null', 'style'）导致的误报误杀。
    3. **向后兼容**：保留 output.result.verdict / reasons，并扩充 issues / severity / evidence_summary。
    """

    async def handler(node: AgentNode, inputs: dict[str, Any]) -> dict[str, Any]:
        del node  # 结论只由上游证据决定
        try:
            evidence = _collect_evidence(inputs)
        except Exception as exc:  # noqa: BLE001 - 证据结构异常按无证据处理，不抛
            logger.warning("reviewer evidence scan failed: %s", exc)
            evidence = {"citations": [], "evidence_pack_ids": [], "test_results": []}

        citations = evidence.get("citations", [])
        pack_ids = evidence.get("evidence_pack_ids", [])
        test_results = evidence.get("test_results", [])
        reasons: list[str] = []
        issues: list[dict[str, Any]] = []

        # 1. 硬证据优先：检查测试执行是否通过
        for test in test_results:
            if not test.get("ok", False):
                issues.append({
                    "severity": ReviewSeverity.BLOCKER,
                    "category": "test_failure",
                    "message": (
                        f"Upstream test on node '{test.get('node_id')}' failed "
                        f"(returncode={test.get('returncode')}, timed_out={test.get('timed_out')})"
                    ),
                    "node_id": test.get("node_id"),
                })
                reasons.append(f"upstream test on node '{test.get('node_id')}' failed")
            else:
                reasons.append(f"upstream test on node '{test.get('node_id')}' passed")

        # 2. 外部审查策略评估
        if reviewer is not None:
            try:
                res = await _awaited(reviewer(dict(evidence)))
                if isinstance(res, Mapping):
                    # 结构化返回策略
                    custom_issues = res.get("issues")
                    if isinstance(custom_issues, (list, tuple)):
                        for issue in custom_issues:
                            if isinstance(issue, Mapping):
                                issues.append(dict(issue))
                    custom_reasons = res.get("reasons")
                    if isinstance(custom_reasons, (list, tuple)):
                        reasons.extend(str(r) for r in custom_reasons)
                    if "verdict" in res and res["verdict"] == "reject" and not custom_issues:
                        issues.append({
                            "severity": ReviewSeverity.MAJOR,
                            "category": "policy",
                            "message": "Review policy rejected without specific issues",
                        })
                elif isinstance(res, bool):
                    if not res:
                        issues.append({
                            "severity": ReviewSeverity.MAJOR,
                            "category": "policy",
                            "message": "Reviewer policy returned false",
                        })
                    reasons.append(f"reviewer policy returned {res}")
            except Exception as exc:  # noqa: BLE001 - 策略失败按 reject 处理，不抛
                issues.append({
                    "severity": ReviewSeverity.MAJOR,
                    "category": "policy_error",
                    "message": f"Reviewer policy raised {type(exc).__name__}: {exc}"[:300],
                })
                reasons.append(f"reviewer policy raised {type(exc).__name__}: {exc}"[:300])
        else:
            # 默认证据检查：有 citations 或 evidence_pack_ids
            has_evidence = bool(citations or pack_ids)
            reasons.append(f"upstream citations={len(citations)}")
            reasons.append(f"upstream evidence_pack_ids={len(pack_ids)}")
            if not has_evidence and not test_results:
                issues.append({
                    "severity": ReviewSeverity.MAJOR,
                    "category": "missing_evidence",
                    "message": "No upstream citations or evidence_pack_ids found",
                })
                reasons.append("no upstream citations or evidence_pack_ids")

        # 3. 统计最高 severity 并得出 verdict
        highest_severity = ReviewSeverity.CLEAN
        for issue in issues:
            sev = issue.get("severity", ReviewSeverity.MAJOR)
            if _SEVERITY_ORDER.get(sev, 0) > _SEVERITY_ORDER.get(highest_severity, 0):
                highest_severity = sev

        # BLOCKER / MAJOR 阻断合并；MINOR / NIT / CLEAN 允许通过
        approved = _SEVERITY_ORDER.get(highest_severity, 0) < _SEVERITY_ORDER[ReviewSeverity.MAJOR]
        verdict = "approve" if approved else "reject"

        evidence_summary = {
            "citations_count": len(citations),
            "evidence_pack_count": len(pack_ids),
            "tests_count": len(test_results),
            "tests_passed": all(t.get("ok", False) for t in test_results) if test_results else None,
        }

        return {
            "summary": f"review verdict: {verdict} (severity={highest_severity})",
            "result": {
                "verdict": verdict,
                "severity": highest_severity,
                "passed": approved,
                "issues": issues,
                "reasons": reasons,
                "evidence_summary": evidence_summary,
            },
        }

    return handler


# ---------------------------------------------------------------------------
# 注册表
# ---------------------------------------------------------------------------

#: 真实注册表的 role 集合：(role, requires_evidence)，与 ``node_providers`` 对齐。
_REAL_ROLES: tuple[tuple[str, bool], ...] = (
    ("planner", False),
    ("coder", True),
    ("tester", True),
    ("reviewer", True),
    ("coordinator", False),
)


def build_real_registry(
    *,
    search_fn: SearchFn | None = None,
    runner: TestRunner | None = None,
    planner: PlannerFn | None = None,
    reviewer: ReviewerFn | None = None,
) -> NodeProviderRegistry:
    """用四个真实 handler + coordinator 占位注册 5 个 role。

    schema 名沿用占位口径（``TurnInput`` / ``TurnOutput``），与
    ``node_providers.default_in_memory_registry`` 一致，便于直接替换进
    ``run_graph_with_providers``。

    所有 ``*_fn`` 参数都是**测试 / 装配注入点**：不传时走真实组件（且无索引时
    自动降级），传入时以注入实现为准。
    """

    handlers: dict[str, NodeHandler] = {
        "planner": make_planner_handler(planner=planner),
        "coder": make_coder_handler(search_fn=search_fn),
        "tester": make_tester_handler(runner=runner),
        "reviewer": make_reviewer_handler(reviewer=reviewer),
        "coordinator": make_placeholder_handler("coordinator"),
    }

    registry = NodeProviderRegistry()
    for role, requires_evidence in _REAL_ROLES:
        registry.register(
            NodeProviderSpec(
                role=role,
                input_schema="TurnInput",
                output_schema="TurnOutput",
                handler=handlers[role],
                requires_evidence=requires_evidence,
            )
        )
    return registry
