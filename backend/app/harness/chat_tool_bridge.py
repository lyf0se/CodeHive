"""H3 第二刀：Chat 只读工具与 ToolPipeline 的最小桥（先收编 search_code 一条完整链）。

docs/25 §7.2 的 ToolPipeline 固定 ``pre → guard → (approval) → execute → post →
settled``；本桥把 ``search_code``（只读检索工具）的真实执行面接进这条流水线，
同时**不改变** ``run_builtin("search_code")`` 的签名与返回形状：

- 输入仍是 ``arguments`` + ``db`` / ``index_job_id`` / ``root``；
- 输出仍是 ``(output, citations)``，``output`` 里仍是 ``ok / hits / stale /
  unchecked / warning``，``citations`` 仍是 path/start_line/end_line/score/
  symbol_name 字典列表——调用方（services/chat/tools.py 的 ``_execute_tool``、
  answer.py / stream.py 的 ``extra_citations``、subagents.py）完全不感知。

效果分类依据（``search_code_tool_effect`` 的 docstring 与 docs/50 §2 有完整论证）：
``search_code`` 只读 DB 与工作区文件（freshness 检查），不写任何位置、不启动进程；
但 vector 检索会调用 embedding 端点（``app/kb/embeddings.py``），配置了 rerank
时还会调用重排端点（``app/kb/rerank.py``），所以 ``network=allowlist`` 而非
``none``（hash embedder 下实际零网络，分类按最坏配置取保守值）。

明确的边界（docs/50 §4）：

- 只收编 ``search_code`` 一条链；``apply_patch`` / ``run_tests`` / ``write_file``
  等 workspace_write 工具需要审批编排，属后续刀；
- ``effect`` / ``policy`` 覆盖参数仅供测试与后续「按会话解析策略」的层使用，
  生产调用方（chat_tools）不传；
- 不写 ledger、不持久化审批、不实现 ReadOnlyView/PatchOverlay 等真实执行世界。
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.harness.contracts import (
    Enforcement,
    ExecutionPolicy,
    NetworkPolicy,
    SideEffectScope,
    ToolEffect,
)
from app.harness.tool_pipeline import FrozenToolResult, ToolCall, ToolPipeline

# search_code 检索核心的原生返回：(工具输出, 追加引用)。
SearchCodeCore = Callable[..., Awaitable[tuple[dict[str, Any], list[dict[str, Any]]]]]

#: 只读 effect 在 docs/25 §7.2 分类下对应的执行世界是 ReadOnlyView；
#: enforcement 与 executable 保持 not_applicable/False（不启动任何进程）。
_SEARCH_CODE_POLICY_ID = "policy-chat-search-code"


def search_code_tool_effect() -> ToolEffect:
    """``search_code`` 的效果分类（docs/25 §7.2 / §7.3 ReadOnlyView 世界）。

    - ``read_only=True`` + ``side_effect_scope=none``：只对 DB 与工作区文件做
      读取（hybrid_search 查询 chunks/symbols、freshness 只 stat 文件），不写
      任何位置，也不改记忆。
    - ``network=allowlist``：vector 模式会调用 embedding 端点；配置了 rerank
      时会调用重排端点。出口仅限这两类用户显式配置的端点；默认 hash embedder
      下实际零网络。按最坏配置取保守分类，而不是假设调用方一定用 hash。
    - ``needs_approval=False`` + ``executable=False`` +
      ``enforcement=not_applicable``：纯只读检索，不需要审批，不启动进程。
    """
    return ToolEffect(
        read_only=True,
        side_effect_scope=SideEffectScope.NONE,
        needs_approval=False,
        network=NetworkPolicy.ALLOWLIST,
        executable=False,
        enforcement=Enforcement.NOT_APPLICABLE,
    )


def search_code_execution_policy() -> ExecutionPolicy:
    """与 ``search_code_tool_effect`` 配套的执行策略。

    ``profile=read_only``：无 write_roots、无 exec_allowlist；
    ``approval=never``：只读工具不需要审批，也不产生审批请求（guard 对
    read_only effect 直接放行，见 ``evaluate_effect`` R1–R3）；
    ``network=allowlist``：与 effect 的网络声明对齐（R7 要求策略显式允许）。
    """
    return ExecutionPolicy.model_validate(
        {
            "policy_id": _SEARCH_CODE_POLICY_ID,
            "profile": "read_only",
            "fs_roots": ["${workspace_root}"],
            "write_roots": [],
            "network": "allowlist",
            "exec_allowlist": [],
            "env_allowlist": [],
            "approval": "never",
            "resources": {
                "cpu": 1,
                "memory_mb": 512,
                "timeout_seconds": 60,
                "max_output_bytes": 65536,
                "max_processes": 1,
            },
            "enforcement": "not_applicable",
        }
    )


async def run_search_code_via_pipeline(
    arguments: Mapping[str, Any],
    *,
    db: AsyncSession | None = None,
    index_job_id: uuid.UUID | None = None,
    root: Path | None = None,
    core: SearchCodeCore | None = None,
    pipeline: ToolPipeline | None = None,
    effect: ToolEffect | None = None,
    policy: ExecutionPolicy | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], FrozenToolResult]:
    """把一次 ``search_code`` 调用跑过 ToolPipeline，返回 ``(output, citations,
    frozen)``。

    流程：构造只读 effect / 只读 policy → 组 ``ToolCall(tool="search_code")``
    → ``ToolPipeline.run``（guard 拒绝时 executor 调用次数为 0）→ executor 闭包
    调用 ``core``（即 ``chat_tools._search_code_core``，真实检索）→ 把
    executor 返回的 ``{"result": ..., "citations": ...}`` 拆回原返回形状。

    终态映射（保证调用方拿到的仍是原形状）：

    - ``completed`` → ``(output, citations)``，与直接调用 core 完全一致；
    - ``denied`` / ``cancelled`` / ``needs_approval`` / ``failed`` →
      ``({"ok": False, "error": "..."}, [])``；真实检索（core）不会被调用
      （denied / needs_approval 时由 guard 保证，failed 时是 executor 自身
      异常，副作用声明见 FrozenToolResult.side_effects_applied）。

    ``db`` / ``index_job_id`` / ``root`` / ``core`` 由调用方（chat_tools）注入，
    避免 harness 层反向依赖 agents 层造成循环导入。``pipeline`` 参数允许测试
    注入带计数 executor 的流水线来证明 fail-closed；``effect`` / ``policy`` 仅
    供测试与后续策略解析层构造对照实验（如「写操作却无审批」的否决组）。
    """
    query = str(arguments.get("query") or "").strip()
    # 与原分支完全一致的 top_k 解析；非法值同样原样抛 ValueError。
    top_k = min(max(int(arguments.get("top_k") or 5), 1), 10)

    call = ToolCall(
        call_id=f"tool-call-{uuid.uuid4().hex[:12]}",
        tool="search_code",
        arguments={"query": query, "top_k": top_k},
        effect=effect or search_code_tool_effect(),
        policy=policy or search_code_execution_policy(),
    )

    async def _executor(tool_call: ToolCall) -> dict[str, Any]:
        if core is None:
            raise RuntimeError(
                "no search_code core callable provided; the tool is not executed"
            )
        payload = tool_call.arguments
        output, citations = await core(
            db,  # type: ignore[arg-type]
            index_job_id,
            root,  # type: ignore[arg-type]
            str(payload.get("query") or ""),
            int(payload.get("top_k") or 5),
        )
        return {"result": output, "citations": citations}

    runner = pipeline if pipeline is not None else ToolPipeline(executor=_executor)
    frozen = await runner.run(call)

    if frozen.status != "completed":
        error = frozen.error or f"tool pipeline settled as {frozen.status}"
        return (
            {"ok": False, "error": f"tool pipeline {frozen.status}: {error}"},
            [],
            frozen,
        )

    result = frozen.output.get("result")
    citations = frozen.output.get("citations")
    if not isinstance(result, dict) or not isinstance(citations, list):
        return (
            {
                "ok": False,
                "error": (
                    "tool pipeline completed with an unexpected executor payload: "
                    f"result={type(result).__name__}, "
                    f"citations={type(citations).__name__}"
                ),
            },
            [],
            frozen,
        )
    return result, citations, frozen
