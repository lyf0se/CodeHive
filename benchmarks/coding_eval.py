#!/usr/bin/env python3
"""CodeHive Coding Agent Phase 3：Execution Pass@1 编码评测引擎。

支持两种运行模式：
1. `--runner reference`：离线按 `edit_file` 四级容错引擎（`fuzzy_replace`）应用参考补丁，
   验证评测数据集本身 100% 合法可解（含初始基线 Fail-to-Pass 与 Pass-to-Pass 校验）；
2. `--runner agent`：构造本地临时工具环境调用真实 `app.agents.chat_tools` 与
   `app.services.chat.tools._run_tool_loop`，支持 `mode="graph"` 与 `mode="grep"` 消融对比
   以及注入离线 `gateway` 做可复现回归测试。

兼容从仓库根目录或 `backend/` 目录直接运行：
    uv run python ../benchmarks/coding_eval.py --runner reference --no-write
    python benchmarks/coding_eval.py --runner reference --no-write
"""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    # 保证无论从仓库根目录还是 backend/ 目录运行都能导入 app.* 模块。
    sys.path.insert(0, str(BACKEND_DIR))

from app.agent.agent import AgentRuntime  # noqa: E402
from app.agent.events import (  # noqa: E402
    MessageEndEvent,
    ToolExecutionEndEvent,
)
from app.agent.extensions.builtin import create_default_extensions  # noqa: E402
from app.agent.extensions.builtin.guard_ext import clear_read_records  # noqa: E402
from app.agent.tools.file_editing import fuzzy_replace  # noqa: E402
from app.ai.gateway import LLMGateway  # noqa: E402
from app.ai.stream import ModelProvider  # noqa: E402
from app.ai.types import (  # noqa: E402
    AgentMessage,
    LLMMessage,
    StreamEnd,
    StreamStart,
    TextDelta,
    ToolCallBlock,
    Usage,
)
from app.core.security import (  # noqa: E402
    is_binary_bytes,
    is_sensitive_relative_path,
    resolve_within,
    should_ignore_path,
)
from app.kb.hot_graph import get_hot_graph  # noqa: E402
from app.services.chat.prepare import SYSTEM_PROMPT  # noqa: E402
from app.services.chat.tools import BUILTIN_SCHEMAS  # noqa: E402

DEFAULT_DATASET = REPO_ROOT / "benchmarks" / "datasets" / "coding_tasks.json"
DEFAULT_RESULTS_DIR = REPO_ROOT / "benchmarks" / "results" / "coding_eval"

_VALID_RUNNERS = ("reference", "agent")
_VALID_MODES = ("graph", "grep")
_REQUIRED_TASK_FIELDS = (
    "id",
    "title",
    "category",
    "prompt",
    "files",
    "fail_to_pass",
    "pass_to_pass",
    "reference_edits",
)
# 离线编码评测沙箱禁用人工交互与数据库长期记忆工具，防止无流模式下阻塞等待用户回答。
_ALWAYS_EXCLUDED_TOOLS = frozenset({"ask_user", "remember", "search_memory", "get_memory"})
_GRAPH_ONLY_TOOLS = frozenset({"explore_code", "search_code", "find_affected_tests"})
_WRITE_TOOLS = frozenset({"edit_file", "write_file", "apply_patch"})
_EXEC_TOOLS = frozenset({"run_tests", "run_command"})

# 保护模块级 SessionLocal 临时替换，避免同进程多线程并发调用 run_agent_task 时互相踩踏。
_SESSION_PATCH_LOCK = threading.RLock()


class _NoopScalarResult:
    """兼容 SQLAlchemy ScalarResult 迭代与 .all()/.first() 的空结果集桩。"""

    def __iter__(self):
        return iter(())

    def all(self) -> list[Any]:
        return []

    def first(self) -> None:
        return None

    def one_or_none(self) -> None:
        return None


class _NoopExecuteResult:
    """兼容 SQLAlchemy Result 的空执行结果桩。"""

    def scalars(self) -> _NoopScalarResult:
        return _NoopScalarResult()

    def all(self) -> list[Any]:
        return []

    def first(self) -> None:
        return None

    def scalar(self) -> int:
        return 0


class _NoopNestedTx:
    """兼容 ``async with db.begin_nested():`` 的空事务上下文。"""

    async def __aenter__(self) -> _NoopNestedTx:
        return self

    async def __aexit__(self, *_args: Any) -> None:
        return None


class _NoopAsyncSession:
    """脱离 Postgres 的零依赖异步会话桩，供离线沙箱工具循环使用。"""

    async def execute(self, *_args: Any, **_kwargs: Any) -> _NoopExecuteResult:
        return _NoopExecuteResult()

    async def scalars(self, *_args: Any, **_kwargs: Any) -> _NoopScalarResult:
        return _NoopScalarResult()

    async def scalar(self, *_args: Any, **_kwargs: Any) -> int:
        return 0

    async def get(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def begin_nested(self) -> _NoopNestedTx:
        return _NoopNestedTx()

    def add(self, _obj: Any) -> None:
        return None

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


class _NoopSessionContext:
    """替代 ``SessionLocal()`` 返回的异步上下文管理器。"""

    async def __aenter__(self) -> _NoopAsyncSession:
        return _NoopAsyncSession()

    async def __aexit__(self, *_args: Any) -> None:
        return None


def _noop_session_factory() -> _NoopSessionContext:
    return _NoopSessionContext()


class _InstrumentedGateway:
    """透明网关包装器：精确记录 LLM 调用轮次与完整工具参数，不改变原有能力探测语义。"""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.rounds = 0
        self.tokens_in = 0
        self.tokens_out = 0
        self.call_meta_by_id: dict[str, tuple[str, str]] = {}

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def _record_result(self, result: Any, *, count_round: bool = True) -> None:
        if count_round:
            self.rounds += 1
        self.tokens_in += int(getattr(result, "tokens_in", 0) or 0)
        self.tokens_out += int(getattr(result, "tokens_out", 0) or 0)
        for call in getattr(result, "tool_calls", None) or []:
            call_id = str(getattr(call, "id", "") or "")
            if call_id:
                self.call_meta_by_id[call_id] = (
                    str(getattr(call, "name", "") or ""),
                    str(getattr(call, "arguments", "") or ""),
                )

    async def complete_with_tools(
        self,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
        tool_choice: str | dict[str, Any] = "auto",
        temperature: float | None = None,
        max_tokens: int | None = None,
        role: str | None = None,
    ) -> Any:
        result = await self._inner.complete_with_tools(
            messages,
            tools,
            tool_choice=tool_choice,
            temperature=temperature,
            max_tokens=max_tokens,
            role=role,
        )
        # 仅将正式工具循环轮次计入 tool_rounds；轮次耗尽后的 tool_choice="none" 兜底不重复计数。
        self._record_result(result, count_round=(tool_choice != "none"))
        return result


class _StreamingInstrumentedGateway(_InstrumentedGateway):
    """仅在底层网关确实实现 ``stream_with_tools`` 时暴露该接口，防止对最小 FakeGateway 误判。"""

    async def stream_with_tools(
        self,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
        tool_choice: str | dict[str, Any] = "auto",
        temperature: float | None = None,
        max_tokens: int | None = None,
        role: str | None = None,
    ):
        yielded_result = False
        async for kind, data in self._inner.stream_with_tools(
            messages,
            tools,
            tool_choice=tool_choice,
            temperature=temperature,
            max_tokens=max_tokens,
            role=role,
        ):
            if kind == "result":
                yielded_result = True
                self._record_result(data, count_round=(tool_choice != "none"))
            yield kind, data
        if not yielded_result:
            # 若流式未产出结果，_run_tool_loop 会立即回退调用 complete_with_tools，由那边计数。
            return


def _wrap_gateway(inner: Any) -> _InstrumentedGateway:
    """按底层网关是否实现流式接口选择对应透明代理。"""
    if hasattr(inner, "stream_with_tools"):
        return _StreamingInstrumentedGateway(inner)
    return _InstrumentedGateway(inner)


class _GatewayToProviderAdapter(ModelProvider):
    """把旧 ``LLMGateway`` / 测试 ``FakeGateway`` 适配为内核 ``ModelProvider``。"""

    def __init__(self, gw_proxy: _InstrumentedGateway) -> None:
        self._gw = gw_proxy

    @property
    def configured(self) -> bool:
        return bool(getattr(self._gw, "configured", True))

    @staticmethod
    def _to_openai_messages(
        system_prompt: str, messages: Sequence[LLMMessage]
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if system_prompt:
            out.append({"role": "system", "content": system_prompt})
        for msg in messages:
            if msg.role == "tool":
                out.append(
                    {
                        "role": "tool",
                        "tool_call_id": msg.tool_call_id,
                        "name": msg.tool_name,
                        "content": msg.content,
                    }
                )
            elif msg.role == "assistant" and msg.tool_calls:
                out.append(
                    {
                        "role": "assistant",
                        "content": msg.content,
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {
                                    "name": tc.name,
                                    "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                                },
                            }
                            for tc in msg.tool_calls
                        ],
                    }
                )
            else:
                out.append({"role": msg.role, "content": msg.content})
        return out

    @staticmethod
    def _parse_calls(raw_calls: Sequence[Any]) -> list[ToolCallBlock]:
        parsed: list[ToolCallBlock] = []
        for tc in raw_calls:
            raw_args = getattr(tc, "arguments", "{}")
            if isinstance(raw_args, dict):
                arg_dict = dict(raw_args)
                raw_str = json.dumps(raw_args, ensure_ascii=False)
            else:
                raw_str = str(raw_args or "{}")
                try:
                    loaded = json.loads(raw_str)
                    arg_dict = loaded if isinstance(loaded, dict) else {}
                except json.JSONDecodeError:
                    arg_dict = {}
            parsed.append(
                ToolCallBlock(
                    id=str(getattr(tc, "id", "") or ""),
                    name=str(getattr(tc, "name", "") or ""),
                    arguments=arg_dict,
                    raw_arguments=raw_str,
                )
            )
        return parsed

    async def stream(
        self,
        messages: Sequence[LLMMessage],
        *,
        system_prompt: str = "",
        tools: Sequence[dict[str, Any]] | None = None,
        tool_choice: str | None = "auto",
        temperature: float | None = 0.0,
        max_tokens: int | None = None,
        role: str | None = "chat",
        abort_event: asyncio.Event | None = None,
    ):
        del abort_event
        openai_msgs = self._to_openai_messages(system_prompt, messages)
        yield StreamStart(model="eval-adapter")
        result = await self._gw.complete_with_tools(
            openai_msgs,
            list(tools or []),
            tool_choice=tool_choice or "auto",
            temperature=temperature,
            max_tokens=max_tokens,
            role=role,
        )
        content = str(getattr(result, "content", "") or "")
        calls = self._parse_calls(getattr(result, "tool_calls", None) or [])
        if content:
            yield TextDelta(delta=content)
        usage = Usage(
            input_tokens=int(getattr(result, "tokens_in", 0) or 0),
            output_tokens=int(getattr(result, "tokens_out", 0) or 0),
        )
        yield StreamEnd(
            message=AgentMessage.assistant(text=content, tool_calls=calls),
            usage=usage,
            model="eval-adapter",
        )


def _run_coro(coro: Any) -> Any:
    """在同步函数中安全执行协程；若当前线程已存在运行中事件循环则切至独立线程执行。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def load_dataset(path: Path | str) -> list[dict[str, Any]]:
    """从 JSON 文件加载并校验编码评测任务列表。"""
    dataset_path = Path(path)
    if not dataset_path.is_file():
        raise FileNotFoundError(f"dataset not found: {dataset_path}")
    payload = json.loads(dataset_path.read_text(encoding="utf-8"))
    if isinstance(payload, list):
        tasks = payload
    elif isinstance(payload, dict):
        tasks = payload.get("tasks") if "tasks" in payload else payload.get("items")
    else:
        tasks = None
    if not isinstance(tasks, list) or not tasks:
        raise ValueError(f"dataset {dataset_path} must contain a non-empty task list")

    validated: list[dict[str, Any]] = []
    for idx, task in enumerate(tasks):
        if not isinstance(task, dict):
            raise ValueError(f"task at index {idx} must be an object")
        missing = [field for field in _REQUIRED_TASK_FIELDS if field not in task]
        if missing:
            raise ValueError(f"task {task.get('id', idx)!r} missing required fields: {missing}")
        validated.append(task)
    return validated


def _write_file_map(workdir: Path, file_map: dict[str, str]) -> list[str]:
    """将 ``{相对路径: 内容}`` 安全写入临时工作目录，返回写入的相对路径列表。"""
    written: list[str] = []
    for rel_path, content in file_map.items():
        target = resolve_within(workdir, rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(str(content).encode("utf-8"))
        written.append(rel_path)
    return written


def _remove_file_map(workdir: Path, file_map: dict[str, str]) -> None:
    """在 Agent 推理阶段移除隐藏验收测试文件，避免模型偷看断言。"""
    for rel_path in file_map:
        try:
            target = resolve_within(workdir, rel_path)
        except Exception:
            continue
        if target.is_file():
            target.unlink()


def run_pytest_subset(
    workdir: Path,
    test_files: list[str],
    *,
    timeout_s: float = 15.0,
) -> tuple[bool, int, str]:
    """在工作目录内使用当前解释器运行指定 pytest 测试子集。

    返回 ``(passed, returncode, combined_output)``。
    """
    if not test_files:
        return True, 0, ""

    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{workdir}{os.pathsep}{existing_pp}" if existing_pp else str(workdir)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-o",
        "addopts=",
        "--rootdir=.",
        *test_files,
    ]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(workdir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        err = (exc.stderr or "") if isinstance(exc.stderr, str) else ""
        combined = f"pytest timed out after {timeout_s}s\n{out}\n{err}".strip()
        return False, -1, combined

    combined = "\n".join(part for part in (proc.stdout.strip(), proc.stderr.strip()) if part)
    return proc.returncode == 0, proc.returncode, combined


def run_reference_task(task: dict[str, Any], workdir: Path) -> dict[str, Any]:
    """按参考补丁依次调用 ``fuzzy_replace`` 修改工作区源码并统计编辑命中情况。"""
    started = time.perf_counter()
    edits = task.get("reference_edits") or []
    edit_attempts = 0
    edit_first_hits = 0
    error = ""

    for idx, edit in enumerate(edits):
        edit_attempts += 1
        rel_path = str(edit.get("path") or "").strip()
        old_string = str(edit.get("old_string") or "")
        new_string = str(edit.get("new_string") or "")
        replace_all = bool(edit.get("replace_all", False))
        try:
            target = resolve_within(workdir, rel_path)
            if not target.is_file():
                raise FileNotFoundError(f"target file not found: {rel_path}")
            original = target.read_bytes().decode("utf-8")
            updated = fuzzy_replace(
                original,
                old_string,
                new_string,
                replace_all=replace_all,
                path=rel_path,
            )
            target.write_bytes(updated.encode("utf-8"))
            edit_first_hits += 1
        except Exception as exc:
            error = f"reference_edit[{idx}] ({rel_path}) failed: {exc}"
            break

    return {
        "edit_attempts": edit_attempts,
        "edit_first_hits": edit_first_hits,
        "tool_rounds": 0,
        "self_heal_events": 0,
        "self_heal_opportunities": 0,
        "doom_loop_triggered": False,
        "tokens_in": 0,
        "tokens_out": 0,
        "duration_s": round(time.perf_counter() - started, 4),
        "error": error,
        "final_answer": "",
    }


def _warm_hot_graph(workdir: Path) -> None:
    """在 graph 消融模式下预热临时工作区全部源码文件的内存 AST 热图谱。"""
    hot = get_hot_graph()
    hot.clear_workspace(workdir)
    for file_path in sorted(workdir.rglob("*")):
        if not file_path.is_file():
            continue
        try:
            rel = file_path.relative_to(workdir).as_posix()
        except ValueError:
            continue
        if should_ignore_path(rel, suffix=file_path.suffix.lower()):
            continue
        if is_sensitive_relative_path(rel):
            continue
        try:
            data = file_path.read_bytes()
        except OSError:
            continue
        if is_binary_bytes(data):
            continue
        try:
            hot.update_file(workdir, rel)
        except Exception:
            continue


def _build_eval_tools(mode: str) -> list[dict[str, Any]]:
    """按消融模式裁剪工具集：grep 模式屏蔽图谱探索与受影响测试工具。"""
    excluded = set(_ALWAYS_EXCLUDED_TOOLS)
    if mode == "grep":
        excluded.update(_GRAPH_ONLY_TOOLS)
    return [
        schema
        for schema in BUILTIN_SCHEMAS
        if schema["function"]["name"] not in excluded
    ]


def _build_eval_system_prompt(mode: str) -> str:
    """根据消融模式构造系统提示词，保持真实 Coding Agent 工程闭环约束。"""
    if mode == "graph":
        return (
            f"{SYSTEM_PROMPT}\n\n"
            "【离线评测模式约束】你当前运行在独立临时工作区中，所有需求已明确给出，"
            "请直接检索、阅读、修改源码并运行测试验证直至通过，最终输出 concise 总结。"
        )
    return (
        "你是 CodeHive Coding Agent（软件工程结对智能体，纯 Grep/Read 基线模式），"
        "负责代码理解、缺陷定位、精准修改与验证交付。\n\n"
        "工程闭环工作流：\n"
        "1. 定位与精读：使用 `list_dir`、`glob`、`grep` 查找文件与符号，修改前必须先调用 `read_file` 阅读真实源码。\n"
        "2. 精准修改：使用 `edit_file`、`write_file` 或 `apply_patch` 修改代码；遇到诊断报错请根据反馈立即修复。\n"
        "3. 验证与自愈：修改后主动调用 `run_tests` 或 `run_command` 运行 `pytest` 验证，"
        "若测试失败请定位根因并继续修复直至通过。"
    )


def _extract_target_key(tool_name: str, raw_args: str) -> str:
    """从完整工具参数 JSON 中提取稳定的目标文件路径键。"""
    if tool_name == "apply_patch":
        return "__patch__"
    try:
        parsed = json.loads(raw_args or "{}")
    except (ValueError, TypeError):
        return ""
    if not isinstance(parsed, dict):
        return ""
    return str(parsed.get("path") or parsed.get("file_path") or "").strip().replace("\\", "/")


def _has_error_diagnostics(diagnostics: Any) -> bool:
    """判断写文件后返回的诊断列表中是否包含 Error 级问题。"""
    if not isinstance(diagnostics, list):
        return False
    return any(
        isinstance(item, dict)
        and str(item.get("severity", "error")).strip().lower() == "error"
        for item in diagnostics
    )


def _resolve_agent_gateway(gateway: Any | None, model: str | None) -> tuple[Any | None, str]:
    """解析可用网关；当未注入且未配置真实 LLM 时返回可读错误信息而不抛异常。"""
    if gateway is not None:
        return gateway, ""

    from app.ai.runtime import current

    cfg = current()
    if model:
        cfg = dataclasses.replace(cfg, llm_model=model)
    gw = LLMGateway(config=cfg)
    if not gw.configured:
        return (
            None,
            "未配置真实 LLM（未检测到有效 llm_api_key）；"
            "请配置 LLM_API_KEY 或注入测试用 gateway 后再运行 --runner agent。",
        )
    return gw, ""


async def _execute_agent_loop(
    task: dict[str, Any],
    workdir: Path,
    *,
    mode: str,
    gateway: Any,
) -> dict[str, Any]:
    """在隔离的本地临时环境中异步执行真实 ``AgentRuntime`` 并收集过程指标。"""
    conv_id = uuid.uuid4()
    index_job_id: Any = uuid.uuid4() if mode == "graph" else None
    hot = get_hot_graph()

    if mode == "graph":
        _warm_hot_graph(workdir)
    else:
        hot.clear_workspace(workdir)

    tools = _build_eval_tools(mode)
    allowed_names = [t["function"]["name"] for t in tools]
    gw_proxy = _wrap_gateway(gateway)
    provider = _GatewayToProviderAdapter(gw_proxy)
    runtime = AgentRuntime(
        workspace_root=workdir,
        provider=provider,
        extensions=create_default_extensions(),
        system_prompt=_build_eval_system_prompt(mode),
        conversation_id=str(conv_id),
    )

    edit_attempts = 0
    edit_first_hits = 0
    pending_retry_files: set[str] = set()
    pending_l1_error = False
    pending_l2_error = False
    edited_since_l2_error = False
    self_heal_events = 0
    self_heal_opportunities = 0
    doom_loop_triggered = False
    final_answer = ""
    error = ""

    with _SESSION_PATCH_LOCK:
        orig_pythonpath = os.environ.get("PYTHONPATH")
        orig_path = os.environ.get("PATH")
        # 让 SubprocessSandbox 中裸调 `pytest`（如 find_affected_tests 推荐命令）
        # 能稳定导入临时工作区根包并命中当前虚拟环境工具链。
        os.environ["PYTHONPATH"] = (
            f"{workdir}{os.pathsep}{orig_pythonpath}" if orig_pythonpath else str(workdir)
        )
        exe_dir = str(Path(sys.executable).parent)
        os.environ["PATH"] = f"{exe_dir}{os.pathsep}{orig_path}" if orig_path else exe_dir
        try:
            async for ev in runtime.prompt(
                str(task["prompt"]),
                approval_mode="full",
                allow_dangerous_commands=True,
                allowed_tools=allowed_names,
                persist_user_to_session=False,
                db=_NoopAsyncSession(),
                index_job_id=index_job_id,
            ):
                if isinstance(ev, MessageEndEvent):
                    txt = ev.message.text_content()
                    if txt:
                        final_answer = txt
                    continue
                if not isinstance(ev, ToolExecutionEndEvent):
                    continue

                tool_name = ev.tool_call.name
                step_id = ev.tool_call.id
                meta_name, raw_args = gw_proxy.call_meta_by_id.get(step_id, (tool_name, ""))
                effective_tool = meta_name or tool_name
                is_err = ev.result.is_error

                if effective_tool in _WRITE_TOOLS:
                    edit_attempts += 1
                    target_key = _extract_target_key(effective_tool, raw_args)
                    if not is_err:
                        if target_key not in pending_retry_files:
                            edit_first_hits += 1
                        else:
                            pending_retry_files.discard(target_key)

                        if _has_error_diagnostics(ev.result.details.get("diagnostics")):
                            if not pending_l1_error:
                                pending_l1_error = True
                                self_heal_opportunities += 1
                        elif pending_l1_error:
                            self_heal_events += 1
                            pending_l1_error = False

                        if pending_l2_error:
                            edited_since_l2_error = True
                    else:
                        pending_retry_files.add(target_key)

                elif effective_tool in _EXEC_TOOLS:
                    if is_err:
                        if not pending_l2_error:
                            pending_l2_error = True
                            edited_since_l2_error = False
                            self_heal_opportunities += 1
                    elif pending_l2_error and edited_since_l2_error:
                        self_heal_events += 1
                        pending_l2_error = False
                        edited_since_l2_error = False

                if runtime._steering_queue:
                    doom_loop_triggered = True
        except Exception as exc:
            error = f"agent loop failed: {exc}"
        finally:
            if orig_pythonpath is None:
                os.environ.pop("PYTHONPATH", None)
            else:
                os.environ["PYTHONPATH"] = orig_pythonpath
            if orig_path is None:
                os.environ.pop("PATH", None)
            else:
                os.environ["PATH"] = orig_path
            clear_read_records(str(conv_id))
            hot.clear_workspace(workdir)
            if isinstance(gateway, LLMGateway):
                from app.ai import http as ai_http

                try:
                    await ai_http.close_http_client()
                except Exception:
                    ai_http._client = None

    tokens_in = int(gw_proxy.tokens_in)
    tokens_out = int(gw_proxy.tokens_out)
    return {
        "edit_attempts": edit_attempts,
        "edit_first_hits": edit_first_hits,
        "tool_rounds": gw_proxy.rounds,
        "self_heal_events": self_heal_events,
        "self_heal_opportunities": self_heal_opportunities,
        "doom_loop_triggered": doom_loop_triggered,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "error": error,
        "final_answer": final_answer,
    }


def run_agent_task(
    task: dict[str, Any],
    workdir: Path,
    *,
    mode: str = "graph",
    gateway: Any | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """在本地临时工作目录上运行 Coding Agent 工具循环，支持 graph/grep 消融与自定义 gateway。"""
    if mode not in _VALID_MODES:
        raise ValueError(f"unsupported mode: {mode!r}, expected one of {_VALID_MODES}")

    started = time.perf_counter()
    resolved_gw, gw_error = _resolve_agent_gateway(gateway, model)
    if gw_error or resolved_gw is None:
        return {
            "edit_attempts": 0,
            "edit_first_hits": 0,
            "tool_rounds": 0,
            "self_heal_events": 0,
            "self_heal_opportunities": 0,
            "doom_loop_triggered": False,
            "tokens_in": 0,
            "tokens_out": 0,
            "duration_s": round(time.perf_counter() - started, 4),
            "error": gw_error,
            "final_answer": "",
        }

    outcome = _run_coro(
        _execute_agent_loop(
            task,
            workdir,
            mode=mode,
            gateway=resolved_gw,
        )
    )
    outcome["duration_s"] = round(time.perf_counter() - started, 4)
    return outcome


def evaluate_task(
    task: dict[str, Any],
    *,
    runner: str = "reference",
    mode: str = "graph",
    gateway: Any | None = None,
    verify_baseline: bool = True,
    model: str | None = None,
    hide_fail_to_pass: bool = True,
) -> dict[str, Any]:
    """在独立临时目录中执行单题完整端到端评测（基线验证 → 修复执行 → 双集复跑判定）。"""
    if runner not in _VALID_RUNNERS:
        raise ValueError(f"unsupported runner: {runner!r}, expected one of {_VALID_RUNNERS}")
    if mode not in _VALID_MODES:
        raise ValueError(f"unsupported mode: {mode!r}, expected one of {_VALID_MODES}")

    started = time.perf_counter()
    files = task.get("files") or {}
    pass_map = task.get("pass_to_pass") or {}
    fail_map = task.get("fail_to_pass") or {}

    with tempfile.TemporaryDirectory(prefix=f"codehive_eval_{task['id']}_") as tmp_dir:
        workdir = Path(tmp_dir)
        _write_file_map(workdir, files)
        pass_files = _write_file_map(workdir, pass_map)
        fail_files = _write_file_map(workdir, fail_map)

        baseline_pass_ok = True
        baseline_fail_ok = False
        baseline_valid = True
        if verify_baseline:
            baseline_pass_ok, _, base_pass_out = run_pytest_subset(workdir, pass_files)
            baseline_fail_ok, _, base_fail_out = run_pytest_subset(workdir, fail_files)
            baseline_valid = baseline_pass_ok and (not baseline_fail_ok)
            if not baseline_valid:
                problems: list[str] = []
                if not baseline_pass_ok:
                    problems.append(f"initial pass_to_pass failed:\n{base_pass_out}")
                if baseline_fail_ok:
                    problems.append(f"initial fail_to_pass unexpectedly passed:\n{base_fail_out}")
                return {
                    "task_id": task["id"],
                    "title": task["title"],
                    "category": task["category"],
                    "runner": runner,
                    "mode": mode,
                    "baseline_valid": False,
                    "baseline_pass_to_pass_ok": baseline_pass_ok,
                    "baseline_fail_to_pass_ok": baseline_fail_ok,
                    "passed": False,
                    "fail_to_pass_ok": False,
                    "pass_to_pass_ok": False,
                    "fail_to_pass_output": "",
                    "pass_to_pass_output": "",
                    "edit_attempts": 0,
                    "edit_first_hits": 0,
                    "edit_first_hit_rate": 0.0,
                    "tool_rounds": 0,
                    "self_heal_events": 0,
                    "self_heal_opportunities": 0,
                    "doom_loop_triggered": False,
                    "tokens_in": 0,
                    "tokens_out": 0,
                    "duration_s": round(time.perf_counter() - started, 4),
                    "error": "; ".join(problems),
                    "final_answer": "",
                }

        if runner == "reference":
            run_res = run_reference_task(task, workdir)
        else:
            if hide_fail_to_pass:
                _remove_file_map(workdir, fail_map)
            run_res = run_agent_task(
                task,
                workdir,
                mode=mode,
                gateway=gateway,
                model=model,
            )

        # 复跑前强制覆写标准测试文件，确保验收测试在 Agent 隐身/防篡改条件下完整运行。
        pass_files = _write_file_map(workdir, pass_map)
        fail_files = _write_file_map(workdir, fail_map)
        fail_ok, _, fail_out = run_pytest_subset(workdir, fail_files)
        pass_ok, _, pass_out = run_pytest_subset(workdir, pass_files)

        edit_attempts = int(run_res.get("edit_attempts") or 0)
        edit_first_hits = int(run_res.get("edit_first_hits") or 0)
        hit_rate = round(edit_first_hits / edit_attempts, 4) if edit_attempts > 0 else 0.0
        runner_error = str(run_res.get("error") or "")
        passed = bool(fail_ok and pass_ok and not runner_error)

        return {
            "task_id": task["id"],
            "title": task["title"],
            "category": task["category"],
            "runner": runner,
            "mode": mode,
            "baseline_valid": baseline_valid,
            "baseline_pass_to_pass_ok": baseline_pass_ok,
            "baseline_fail_to_pass_ok": baseline_fail_ok,
            "passed": passed,
            "fail_to_pass_ok": fail_ok,
            "pass_to_pass_ok": pass_ok,
            "fail_to_pass_output": fail_out,
            "pass_to_pass_output": pass_out,
            "edit_attempts": edit_attempts,
            "edit_first_hits": edit_first_hits,
            "edit_first_hit_rate": hit_rate,
            "tool_rounds": int(run_res.get("tool_rounds") or 0),
            "self_heal_events": int(run_res.get("self_heal_events") or 0),
            "self_heal_opportunities": int(run_res.get("self_heal_opportunities") or 0),
            "doom_loop_triggered": bool(run_res.get("doom_loop_triggered")),
            "tokens_in": int(run_res.get("tokens_in") or 0),
            "tokens_out": int(run_res.get("tokens_out") or 0),
            "duration_s": round(time.perf_counter() - started, 4),
            "error": runner_error,
            "final_answer": str(run_res.get("final_answer") or ""),
        }


def aggregate_metrics(results: list[dict[str, Any]]) -> dict[str, Any]:
    """汇总编码评测结果集合的核心通过率与过程健康度指标。"""
    total = len(results)
    passed = sum(1 for r in results if r.get("passed"))
    pass_at_1 = round(passed / total, 4) if total > 0 else 0.0

    edit_attempts = sum(int(r.get("edit_attempts") or 0) for r in results)
    edit_first_hits = sum(int(r.get("edit_first_hits") or 0) for r in results)
    edit_first_hit_rate = round(edit_first_hits / edit_attempts, 4) if edit_attempts > 0 else 0.0

    self_heal_events = sum(int(r.get("self_heal_events") or 0) for r in results)
    self_heal_opportunities = sum(int(r.get("self_heal_opportunities") or 0) for r in results)
    if self_heal_opportunities > 0:
        self_heal_rate = round(min(1.0, self_heal_events / self_heal_opportunities), 4)
    elif self_heal_events > 0 and total > 0:
        # 兼容调用方仅传 self_heal_events 合成字典而省略 opportunities 的单测场景。
        healed_tasks = sum(1 for r in results if int(r.get("self_heal_events") or 0) > 0)
        self_heal_rate = round(healed_tasks / total, 4)
    else:
        self_heal_rate = 0.0

    doom_count = sum(1 for r in results if r.get("doom_loop_triggered"))
    doom_loop_rate = round(doom_count / total, 4) if total > 0 else 0.0
    avg_tool_rounds = (
        round(sum(float(r.get("tool_rounds") or 0) for r in results) / total, 2)
        if total > 0
        else 0.0
    )
    total_tokens_in = sum(int(r.get("tokens_in") or 0) for r in results)
    total_tokens_out = sum(int(r.get("tokens_out") or 0) for r in results)
    duration_s = round(sum(float(r.get("duration_s") or 0.0) for r in results), 4)

    by_category: dict[str, dict[str, Any]] = {}
    for row in results:
        cat = str(row.get("category") or "unknown")
        bucket = by_category.setdefault(cat, {"total": 0, "passed": 0})
        bucket["total"] += 1
        if row.get("passed"):
            bucket["passed"] += 1
    for bucket in by_category.values():
        bucket["pass_at_1"] = (
            round(bucket["passed"] / bucket["total"], 4) if bucket["total"] > 0 else 0.0
        )

    modes = {str(r.get("mode")) for r in results if r.get("mode")}
    runners = {str(r.get("runner")) for r in results if r.get("runner")}
    return {
        "total": total,
        "passed": passed,
        "pass_at_1": pass_at_1,
        "edit_first_hit_rate": edit_first_hit_rate,
        "self_heal_rate": self_heal_rate,
        "doom_loop_rate": doom_loop_rate,
        "avg_tool_rounds": avg_tool_rounds,
        "total_tokens_in": total_tokens_in,
        "total_tokens_out": total_tokens_out,
        "duration_s": duration_s,
        "edit_attempts": edit_attempts,
        "edit_first_hits": edit_first_hits,
        "self_heal_events": self_heal_events,
        "self_heal_opportunities": self_heal_opportunities,
        "by_category": by_category,
        "mode": next(iter(modes)) if len(modes) == 1 else "",
        "runner": next(iter(runners)) if len(runners) == 1 else "",
    }


def _fmt_pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def _fmt_delta(cur: float, base: float, *, is_pct: bool = False, decimals: int = 2) -> str:
    diff = cur - base
    if is_pct:
        sign = "+" if diff > 0 else ""
        return f"{sign}{diff * 100:.1f}pp"
    sign = "+" if diff > 0 else ""
    return f"{sign}{diff:.{decimals}f}"


def render_markdown_report(
    summary: dict[str, Any],
    results: list[dict[str, Any]],
    *,
    baseline_summary: dict[str, Any] | None = None,
) -> str:
    """渲染 Execution Pass@1 评测报告，支持单跑视图及 graph vs grep 消融对比表。"""
    lines: list[str] = ["# CodeHive Coding Agent Execution Pass@1 评测报告", ""]
    runner_label = summary.get("runner") or "unknown"
    mode_label = summary.get("mode") or "unknown"
    lines.append(f"- **Runner**: `{runner_label}` | **Mode**: `{mode_label}` | **Tasks**: {summary['passed']}/{summary['total']}")
    lines.append("")

    lines.extend(
        [
            "## 核心指标汇总",
            "",
            "| 指标 | 数值 |",
            "|---|---:|",
            f"| Execution Pass@1 | {_fmt_pct(summary['pass_at_1'])} ({summary['passed']}/{summary['total']}) |",
            f"| Edit First-Hit Rate | {_fmt_pct(summary['edit_first_hit_rate'])} |",
            f"| Self-Heal Rate | {_fmt_pct(summary['self_heal_rate'])} |",
            f"| Doom Loop Rate | {_fmt_pct(summary['doom_loop_rate'])} |",
            f"| Avg Tool Rounds | {summary['avg_tool_rounds']:.2f} |",
            f"| Total Tokens (In / Out) | {summary['total_tokens_in']} / {summary['total_tokens_out']} |",
            f"| Duration (s) | {summary['duration_s']:.3f}s |",
            "",
        ]
    )

    if baseline_summary is not None:
        cur_label = summary.get("mode") or "graph"
        base_label = baseline_summary.get("mode") or "grep"
        cur_total_tok = int(summary["total_tokens_in"]) + int(summary["total_tokens_out"])
        base_total_tok = int(baseline_summary["total_tokens_in"]) + int(baseline_summary["total_tokens_out"])
        lines.extend(
            [
                f"## Code Graph 消融对比（{cur_label} vs {base_label}）",
                "",
                f"| 指标 | {cur_label} | {base_label} | Delta ({cur_label} - {base_label}) |",
                "|---|---:|---:|---:|",
                f"| Execution Pass@1 | {_fmt_pct(summary['pass_at_1'])} | {_fmt_pct(baseline_summary['pass_at_1'])} | {_fmt_delta(summary['pass_at_1'], baseline_summary['pass_at_1'], is_pct=True)} |",
                f"| Edit First-Hit Rate | {_fmt_pct(summary['edit_first_hit_rate'])} | {_fmt_pct(baseline_summary['edit_first_hit_rate'])} | {_fmt_delta(summary['edit_first_hit_rate'], baseline_summary['edit_first_hit_rate'], is_pct=True)} |",
                f"| Self-Heal Rate | {_fmt_pct(summary['self_heal_rate'])} | {_fmt_pct(baseline_summary['self_heal_rate'])} | {_fmt_delta(summary['self_heal_rate'], baseline_summary['self_heal_rate'], is_pct=True)} |",
                f"| Doom Loop Rate | {_fmt_pct(summary['doom_loop_rate'])} | {_fmt_pct(baseline_summary['doom_loop_rate'])} | {_fmt_delta(summary['doom_loop_rate'], baseline_summary['doom_loop_rate'], is_pct=True)} |",
                f"| Avg Tool Rounds | {summary['avg_tool_rounds']:.2f} | {baseline_summary['avg_tool_rounds']:.2f} | {_fmt_delta(summary['avg_tool_rounds'], baseline_summary['avg_tool_rounds'])} |",
                f"| Total Tokens | {cur_total_tok} | {base_total_tok} | {_fmt_delta(float(cur_total_tok), float(base_total_tok), decimals=0)} |",
                f"| Duration (s) | {summary['duration_s']:.3f}s | {baseline_summary['duration_s']:.3f}s | {_fmt_delta(summary['duration_s'], baseline_summary['duration_s'], decimals=3)}s |",
                "",
            ]
        )

    by_category = summary.get("by_category") or {}
    if by_category:
        lines.extend(
            [
                "## 分类统计",
                "",
                "| 分类 | 通过 / 总数 | Pass@1 |",
                "|---|---:|---:|",
            ]
        )
        for cat, bucket in sorted(by_category.items()):
            lines.append(
                f"| {cat} | {bucket['passed']} / {bucket['total']} | {_fmt_pct(bucket['pass_at_1'])} |"
            )
        lines.append("")

    if results:
        lines.extend(
            [
                "## 逐题明细",
                "",
                "| ID | 题目 | 分类 | 基线有效 | Pass@1 | 编辑首中 | 轮次 | 自愈 | 熔断 | Tokens (In/Out) | 耗时(s) | 备注 |",
                "|---|---|---|---|---|---|---:|---:|---|---|---:|---|",
            ]
        )
        for row in results:
            status_str = "PASS" if row.get("passed") else "FAIL"
            base_str = "YES" if row.get("baseline_valid", True) else "NO"
            doom_str = "YES" if row.get("doom_loop_triggered") else "NO"
            edit_str = f"{row.get('edit_first_hits', 0)}/{row.get('edit_attempts', 0)}"
            tokens_str = f"{row.get('tokens_in', 0)}/{row.get('tokens_out', 0)}"
            note = str(row.get("error") or "").replace("\n", " ")[:100]
            lines.append(
                f"| {row['task_id']} | {row['title']} | {row['category']} | "
                f"{base_str} | {status_str} | {edit_str} | {row.get('tool_rounds', 0)} | "
                f"{row.get('self_heal_events', 0)} | {doom_str} | {tokens_str} | "
                f"{float(row.get('duration_s') or 0.0):.3f} | {note} |"
            )
        lines.append("")

    return "\n".join(lines)


def _write_outputs(
    output_dir: Path,
    summary: dict[str, Any],
    results: list[dict[str, Any]],
    report: str,
) -> None:
    """将汇总指标、逐题结果与 Markdown 报告落盘到指定目录。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (output_dir / "results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (output_dir / "report.md").write_text(report, encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    """Execution Pass@1 编码评测 CLI 入口。"""
    parser = argparse.ArgumentParser(description="CodeHive Coding Agent Execution Pass@1 评测")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET, help="评测数据集 JSON 路径")
    parser.add_argument(
        "--runner",
        choices=list(_VALID_RUNNERS),
        default="reference",
        help="执行模式：reference（离线参考补丁）或 agent（真实工具循环）",
    )
    parser.add_argument(
        "--mode",
        choices=list(_VALID_MODES),
        default="graph",
        help="检索消融配置：graph（explore_code + 热层图谱）或 grep（纯 grep/read 基线）",
    )
    parser.add_argument("--model", default=None, help="可选覆盖模型名称（仅 agent runner 生效）")
    parser.add_argument("--output-dir", type=Path, default=None, help="评测结果落盘目录")
    parser.add_argument("--no-write", action="store_true", help="仅打印报告，不落盘写入文件")
    parser.add_argument("--task", action="append", default=[], help="按题目 id 过滤，可重复传入")
    parser.add_argument(
        "--no-verify-baseline",
        action="store_true",
        help="跳过初始态基线双检（默认始终检查 pass_to_pass 全过且 fail_to_pass 必挂）",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    dataset_path = args.dataset if args.dataset.is_absolute() else Path(args.dataset).resolve()
    tasks = load_dataset(dataset_path)
    if args.task:
        wanted = set(args.task)
        tasks = [t for t in tasks if t["id"] in wanted]
        if not tasks:
            print(f"error: no tasks matched filter {sorted(wanted)}", file=sys.stderr)
            return 2

    if args.runner == "agent":
        gw, gw_error = _resolve_agent_gateway(None, args.model)
        if gw_error or gw is None:
            print(f"error: {gw_error}", file=sys.stderr)
            return 1

    results = [
        evaluate_task(
            task,
            runner=args.runner,
            mode=args.mode,
            model=args.model,
            verify_baseline=not args.no_verify_baseline,
        )
        for task in tasks
    ]
    summary = aggregate_metrics(results)
    summary["runner"] = args.runner
    summary["mode"] = args.mode
    summary["dataset"] = str(dataset_path)
    summary["created_at"] = datetime.now(timezone.utc).isoformat()
    if args.model:
        summary["model"] = args.model

    report = render_markdown_report(summary, results)
    print(report)

    if not args.no_write:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_dir = args.output_dir or (DEFAULT_RESULTS_DIR / f"{stamp}-{args.runner}-{args.mode}")
        _write_outputs(out_dir, summary, results, report)
        print(f"results saved to: {out_dir}")

    if args.runner == "reference" and summary["passed"] != summary["total"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
