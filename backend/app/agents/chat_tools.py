"""问答里内置的 Agent 工具：检索、读文件、列目录、grep、任务清单、记忆、apply_patch。"""



from __future__ import annotations



import json
import logging
import re
import time
import uuid
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import memory_store as archival_memory
from app.agents.diagnostics import check_file_diagnostics_async
from app.agents.memory import MEMORY_KINDS, MemoryDraft, append_memory
from app.agents.verification import summarize_test_failure
from app.core.config import settings
from app.core.security import (
    PathEscapeError,
    is_binary_bytes,
    is_sensitive_relative_path,
    redact_secrets,
    resolve_within,
    should_ignore_path,
)
from app.harness.chat_tool_bridge import run_search_code_via_pipeline
from app.harness.contracts import ApprovalDecision, ApprovalOutcome
from app.harness.sandbox import (
    ApplyFailedError,
    ApplyGate,
    ApplyPathEscapeError,
    PatchOverlay,
    ReadOnlyView,
    SandboxUnavailableError,
)
from app.harness.write_gate_bridge import run_apply_patch_via_pipeline
from app.kb.explore import explore
from app.kb.freshness import FreshnessReport, check_files
from app.kb.hot_graph import _norm_path, get_hot_graph, get_index_scheduler
from app.kb.registry import detect_languages
from app.kb.retrieval import hybrid_search, rerank_preferred
from app.models.index import RepoFile
from app.services import affected_service



logger = logging.getLogger(__name__)



MAX_READ_LINES = 120

MAX_READ_CHARS = 20_000

MAX_TODO_ITEMS = 12

MAX_GREP_FILES = 2000

MAX_GREP_RESULTS = 50

MAX_GREP_BYTES = 1_000_000



TODO_STATUSES = {"pending", "in_progress", "completed"}



TOOL_OUTPUT_CHARS = {"explore_code": 30000}





def tool_message_content(name: str, output: dict[str, Any]) -> str:

    """工具结果进入模型上下文前的截断；explore_code 需要比普通工具更宽。"""

    text = json.dumps(output, ensure_ascii=False)

    # 工具输出可能携带工作区文件内容（read_file/grep），进上下文前先脱敏。

    return redact_secrets(text)[: TOOL_OUTPUT_CHARS.get(name, 6000)]





BUILTIN_SCHEMAS: list[dict[str, Any]] = [

    {

        "type": "function",

        "function": {

            "name": "explore_code",

            "description": (

                "结构性问题优先用这个工具：一次返回相关符号的带行号源码、调用路径和影响面。"

                "适合“X 在哪 / 怎么工作 / 改它会坏什么 / A 到 B 怎么走”。"

                "返回的源码带行号且来自当前工作区，视为已经读过，不要再用 read_file 验证；"

                "只有它报告文件过期或未返回源码时，才用 read_file 补读。"

            ),

            "parameters": {

                "type": "object",

                "properties": {

                    "query": {

                        "type": "string",

                        "description": "自然语言问题，或符号/文件名的组合",

                    },

                    "symbols": {

                        "type": "array",

                        "items": {"type": "string"},

                        "description": "可选的精确符号名/限定名，例如 AuthService.login",

                    },

                    "path": {

                        "type": "string",

                        "description": "可选的文件或目录",

                    },

                    "from_symbol": {

                        "type": "string",

                        "description": "可选：调用路径起点",

                    },

                    "to_symbol": {

                        "type": "string",

                        "description": "可选：调用路径终点",

                    },

                    "depth": {

                        "type": "integer",

                        "minimum": 0,

                        "maximum": 3,

                        "default": 2,

                    },

                    "include_source": {"type": "boolean", "default": True},

                    "token_budget": {

                        "type": "integer",

                        "minimum": 1000,

                        "maximum": 16000,

                        "default": 6000,

                    },

                },

                "required": [],

            },

        },

    },

    {

        "type": "function",

        "function": {

            "name": "search_code",

            "description": "在当前代码知识库中混合检索，返回文件、行号、符号和片段摘要。",

            "parameters": {

                "type": "object",

                "properties": {

                    "query": {"type": "string"},

                    "top_k": {"type": "integer", "minimum": 1, "maximum": 10},

                },

                "required": ["query"],

            },

        },

    },

    {

        "type": "function",

        "function": {

            "name": "read_file",

            "description": "读取工作区内文件的一段行（默认前 120 行）。",

            "parameters": {

                "type": "object",

                "properties": {

                    "path": {"type": "string"},

                    "start": {"type": "integer", "minimum": 1},

                    "end": {"type": "integer", "minimum": 1},

                },

                "required": ["path"],

            },

        },

    },

    {

        "type": "function",

        "function": {

            "name": "list_dir",

            "description": "列出工作区内某个目录的子项，可指定 depth 查看子层级结构。",

            "parameters": {

                "type": "object",

                "properties": {

                    "path": {"type": "string", "description": "工作区内的相对目录路径，如 '.' 或 'src'"},

                    "depth": {"type": "integer", "minimum": 1, "maximum": 3, "default": 1, "description": "遍历深度，默认为 1"},

                },

            },

        },

    },

    {

        "type": "function",

        "function": {

            "name": "glob",

            "description": "按通配符模式检索工作区内的文件路径，例如 '**/*.py'、'*.json'、'.codehive/skills/**/SKILL.md'。适合快速定位文件。",

            "parameters": {

                "type": "object",

                "properties": {

                    "pattern": {"type": "string", "description": "通配符模式"},

                    "path": {"type": "string", "description": "可选的搜索起始目录，默认为工作区根目录"},

                    "max_results": {"type": "integer", "minimum": 1, "maximum": 100, "default": 30},

                },

                "required": ["pattern"],

            },

        },

    },

    {

        "type": "function",

        "function": {

            "name": "list_skills",

            "description": "列出当前工作区中所有可用的技能（Skills）及其名称、描述和参数。",

            "parameters": {

                "type": "object",

                "properties": {},

            },

        },

    },

    {

        "type": "function",

        "function": {

            "name": "grep",

            "description": "在工作区文件里按正则搜索文本，返回文件、行号和命中行。适合找符号、字符串。",

            "parameters": {

                "type": "object",

                "properties": {

                    "pattern": {"type": "string"},

                    "path": {"type": "string", "description": "可选的目录或文件前缀"},

                    "ignore_case": {"type": "boolean"},

                    "max_results": {"type": "integer", "minimum": 1, "maximum": 50},

                },

                "required": ["pattern"],

            },

        },

    },

    {

        "type": "function",

        "function": {

            "name": "todo_write",

            "description": "创建或更新任务清单，用于向用户展示当前计划与进度。",

            "parameters": {

                "type": "object",

                "properties": {

                    "items": {

                        "type": "array",

                        "items": {

                            "type": "object",

                            "properties": {

                                "content": {"type": "string"},

                                "status": {

                                    "type": "string",

                                    "enum": ["pending", "in_progress", "completed"],

                                },

                            },

                            "required": ["content"],

                        },

                    }

                },

                "required": ["items"],

            },

        },

    },

    {

        "type": "function",

        "function": {

            "name": "ask_user",

            "description": (

                "当信息不足、需要在多个方案之间选择、或需要用户确认偏好时，向用户提问。"

                "不要猜测用户的意图；问题要具体，可以给出 2-4 个选项。"

            ),

            "parameters": {

                "type": "object",

                "properties": {

                    "question": {"type": "string"},

                    "options": {"type": "array", "items": {"type": "string"}},

                    "allow_free_text": {"type": "boolean"},

                },

                "required": ["question"],

            },

        },

    },

    {

        "type": "function",

        "function": {

            "name": "remember",

            "description": (

                "把一条长期有效的偏好、约束或事实写入本工作区的长期记忆。"

                "pinned=true 会进入 core memory；跨工作区的全局记忆由用户在界面里管理，模型不可写。"

            ),

            "parameters": {

                "type": "object",

                "properties": {

                    "text": {"type": "string"},

                    "kind": {

                        "type": "string",

                        "enum": [

                            kind for kind in MEMORY_KINDS if kind != "episode"

                        ],

                    },

                    "scope": {

                        "type": "string",

                        "enum": ["project"],

                    },

                    "pinned": {"type": "boolean"},

                },

                "required": ["text"],

            },

        },

    },

    {

        "type": "function",

        "function": {

            "name": "search_memory",

            "description": (

                "检索项目与全局长期记忆，返回紧凑索引（ID、类型、标题、日期、来源）。"

                "需要完整内容时再用 get_memory 按 ID 读取。"

            ),

            "parameters": {

                "type": "object",

                "properties": {

                    "query": {"type": "string"},

                    "kind": {"type": "string", "enum": list(MEMORY_KINDS)},

                    "scope": {

                        "type": "string",

                        "enum": ["project", "global"],

                    },

                    "file": {"type": "string", "description": "可选的当前文件路径"},

                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},

                },

                "required": ["query"],

            },

        },

    },

    {

        "type": "function",

        "function": {

            "name": "apply_patch",

            "description": (

                "把补丁应用到当前工作区（支持新增文件与整文件替换）。"

                "Requires human approval before any disk write: "

                "调用本工具不会立即写盘——它会先进入待审批状态并返回 request_id，"

                "用户批准（allowed-once）后才会真正落盘；未批准前零副作用。"

                "补丁格式不支持或与当前文件内容冲突时会被直接拒绝。"

            ),

            "parameters": {

                "type": "object",

                "properties": {

                    "patch": {

                        "type": "string",

                        "description": (

                            "补丁全文，格式为 *** Begin Patch / "

                            "*** Update File | *** Add File / *** End Patch"

                        ),

                    },

                },

                "required": ["patch"],

            },

        },

    },

    {

        "type": "function",

        "function": {

            "name": "get_memory",

            "description": "按 ID 读取完整记忆，最多 5 条；先用 search_memory 获得 ID。",

            "parameters": {

                "type": "object",

                "properties": {

                    "ids": {

                        "type": "array",

                        "items": {"type": "string"},

                        "minItems": 1,

                        "maxItems": 5,

                    }

                },

                "required": ["ids"],

            },

        },

    },

    {
        "type": "function",
        "function": {
            "name": "run_tests",
            "description": (
                "在受限沙箱中运行项目的自动化测试套件（如 pytest / npm test），验证代码行为与修复结果。"
                "在本地执行命令并返回 stdout/stderr 及执行状态。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "测试命令 argv，例如 ['pytest', 'tests/test_foo.py'] 或 ['npm', 'test']",
                    },
                    "timeout_s": {
                        "type": "number",
                        "default": 60.0,
                        "description": "最大运行超时（秒），默认 60s",
                    },
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": (
                "对工作区现有文件执行局部精准代码块替换（支持缩进容错）。"
                "必须先使用 read_file 阅读过该文件以确保上下文准确。"
                "old_string 必须包含足够的上下文行以确保在文件中唯一匹配。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "目标文件相对路径"},
                    "old_string": {"type": "string", "description": "被替换的原代码片段（含周围几行上下文保证唯一匹配）"},
                    "new_string": {"type": "string", "description": "替换后的新代码片段"},
                    "replace_all": {"type": "boolean", "default": False, "description": "是否替换文件中所有匹配项，默认 False"},
                },
                "required": ["path", "old_string", "new_string"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": (
                "创建新文件或完全重写现有文件。对于现有文件的局部修改，请优先使用 edit_file。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "目标文件相对路径"},
                    "content": {"type": "string", "description": "文件完整内容"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": (
                "在工作区受限沙箱中运行开发与探查命令（如 git status, pip list, python -m py_compile 等）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "命令与参数列表，例如 ['git', 'status']",
                    },
                    "timeout_s": {
                        "type": "number",
                        "default": 30.0,
                        "description": "超时时间（秒），默认 30s",
                    },
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_affected_tests",
            "description": (
                "根据改动文件路径反向分析受影响的测试文件。"
                "优先利用知识图谱中的符号与导入依赖闭环分析受影响测试，"
                "当无索引或图谱未命中时自动退化为命名约定磁盘探测（test_*.py、*_test.py、*Test.java、*.test.ts* 等）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "改动的工作区相对文件路径列表",
                    },
                    "depth": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 5,
                        "default": 3,
                        "description": "反向依赖分析最大深度（1-5，默认 3）",
                    },
                },
                "required": ["paths"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lsp_definition",
            "description": (
                "当工作区存在可用 Language Server 时，精准跳转到指定位置符号的定义位置（1-based 行列）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "相对工作区的文件路径",
                    },
                    "line": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "1-based 行号（>= 1）",
                    },
                    "col": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "1-based 列号（>= 1）",
                    },
                },
                "required": ["path", "line", "col"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lsp_references",
            "description": (
                "当工作区存在可用 Language Server 时，查找指定位置符号在工作区内的跨文件引用位置（1-based 行列）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "相对工作区的文件路径",
                    },
                    "line": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "1-based 行号（>= 1）",
                    },
                    "col": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "1-based 列号（>= 1）",
                    },
                    "include_declaration": {
                        "type": "boolean",
                        "default": False,
                        "description": "是否包含符号定义本身位置，默认 False",
                    },
                },
                "required": ["path", "line", "col"],
            },
        },
    },
]



BUILTIN_NAMES = {schema["function"]["name"] for schema in BUILTIN_SCHEMAS}



# 子代理工具由 chat_service 单独调度（需要 gateway 与并发），不放进 run_builtin。

SUBAGENT_SCHEMA: dict[str, Any] = {

    "type": "function",

    "function": {

        "name": "run_subagent",

        "description": (

            "把一个独立的调研/分析任务交给只读子代理，它有自己的上下文，"

            "可以多轮检索与读文件，只把结论返回给你。适合并行核对多个模块；"

            "子代理不能修改文件、不能调用 MCP、也不能向用户提问。"

        ),

        "parameters": {

            "type": "object",

            "properties": {
                "description": {"type": "string", "description": "一句话说明子任务目标"},
                "prompt": {"type": "string", "description": "子代理需要完成的具体问题"},
                "agent_type": {
                    "type": "string",
                    "enum": ["explorer", "locator", "verifier"],
                    "default": "explorer",
                    "description": "子代理角色类型：'explorer'（架构与全景探索）、'locator'（精确定位符号与行号）、'verifier'（方案校验与边界验证）",
                },
            },

            "required": ["description", "prompt"],

        },

    },

}





async def _freshness_for_paths(

    db: AsyncSession | None,

    index_job_id: uuid.UUID | None,

    paths: list[str],

    root: Path,

) -> FreshnessReport:

    if db is None or index_job_id is None or not paths:

        return FreshnessReport()

    unique = list(dict.fromkeys(path for path in paths if path))

    if not unique:

        return FreshnessReport()

    rows = list(

        (

            await db.execute(

                select(RepoFile).where(

                    RepoFile.index_job_id == index_job_id,

                    RepoFile.path.in_(unique),

                )

            )

        ).scalars()

    )

    return await check_files(root, rows)





def tool_summary(output: dict[str, Any]) -> str:

    if not output.get("ok"):

        return str(output.get("error") or "failed")[:160]

    if "context" in output:

        return str(output.get("summary") or f"{len(str(output['context']))} chars")[:160]

    if "hits" in output:

        return f"{len(output['hits'])} hits"

    if "matches" in output:

        return f"{len(output['matches'])} matches"

    if "entries" in output:

        return f"{len(output['entries'])} entries"

    if "files" in output:

        return f"{len(output['files'])} files"

    if "tests" in output:

        return f"{len(output['tests'])} affected tests"

    if "locations" in output:

        return f"{len(output['locations'])} locations"

    if "skills" in output:

        return f"{len(output['skills'])} skills"

    if "path" in output and "content" in output:

        return f"{output.get('start')}-{output.get('end')} of {output.get('total_lines')}"

    if "items" in output:

        return f"{len(output['items'])} items"

    if "content" in output:

        return f"{len(str(output['content']))} chars"

    if "text" in output:

        return "saved"

    return "ok"







def summarize_arguments(raw: str, limit: int = 80) -> str:

    try:

        payload = json.loads(raw or "{}")

    except json.JSONDecodeError:

        return raw[:limit]

    if not isinstance(payload, dict):

        return raw[:limit]

    parts = [f"{key}={value}" for key, value in payload.items()]

    text = ", ".join(parts)

    return text[:limit]





def _iter_source_files(base: Path, root: Path) -> Any:

    """遍历工作区里的源码文件，跳过忽略目录与二进制/锁文件。"""

    if base.is_file():

        try:

            relative = base.relative_to(root).as_posix()

        except ValueError:

            return

        # 指定单文件时也走同一敏感路径策略，防止 grep(path='.env') 直读。

        if not is_sensitive_relative_path(relative):

            yield base

        return

    stack = [base]

    seen = 0

    while stack and seen < MAX_GREP_FILES:

        current = stack.pop()

        try:

            entries = sorted(current.iterdir())

        except OSError:

            continue

        for entry in entries:

            try:

                relative = entry.relative_to(root)

            except ValueError:

                continue

            if entry.is_dir():

                if should_ignore_path(str(relative), is_dir=True):

                    continue

                stack.append(entry)

                continue

            if should_ignore_path(str(relative), suffix=entry.suffix.lower()):

                continue

            yield entry

            seen += 1

            if seen >= MAX_GREP_FILES:

                return





async def _search_code_core(

    db: AsyncSession | None,

    index_job_id: uuid.UUID | None,

    root: Path | None,

    query: str,

    top_k: int,

) -> tuple[dict[str, Any], list[dict[str, Any]]]:

    """search_code 的真实检索核心（H3 第二刀抽出，行为与原分支逐行一致）。



    被 ``app.harness.chat_tool_bridge.run_search_code_via_pipeline`` 作为

    executor 的底层调用；签名带 ``db`` / ``index_job_id`` / ``root`` 依赖，

    由 pipeline executor 闭包捕获。

    """

    hits = await hybrid_search(

        db,  # type: ignore[arg-type]

        index_job_id,  # type: ignore[arg-type]

        query,

        top_k=top_k,

        rerank=rerank_preferred(),

    )

    citations = [

        {

            "path": hit.path,

            "start_line": hit.start_line,

            "end_line": hit.end_line,

            "score": round(hit.score, 4),

            "symbol_name": hit.symbol_name,

        }

        for hit in hits

    ]

    freshness = await _freshness_for_paths(

        db, index_job_id, [hit.path for hit in hits], root  # type: ignore[arg-type]

    )

    output: dict[str, Any] = {

        "ok": True,

        "hits": [

            {

                "path": hit.path,

                "start_line": hit.start_line,

                "end_line": hit.end_line,

                "symbol_name": hit.symbol_name,

                "preview": hit.preview[:400],

            }

            for hit in hits

        ],

    }

    if freshness.stale:

        output["stale"] = freshness.stale[:20]

        output["warning"] = freshness.notice()

    if freshness.unchecked:

        output["unchecked"] = freshness.unchecked[:20]

    return output, citations





def _safe_int(val: Any, default: int) -> int:
    """安全解析整型参数，防御模型返回的 1140_null / false / None 等脏数据。"""
    if val is None or val is False or val is True:
        return default
    if isinstance(val, int):
        return val
    try:
        s = re.sub(r"[^\d-]", "", str(val))
        return int(s) if s else default
    except Exception:
        return default



# ---------------------------------------------------------------------------
# Read-Before-Edit 乐观锁守卫状态记录
# ---------------------------------------------------------------------------
_SESSION_READ_RECORDS: dict[str, dict[str, int]] = {}


def record_file_read(session_key: str, path: str, mtime_ns: int) -> None:
    if session_key not in _SESSION_READ_RECORDS:
        _SESSION_READ_RECORDS[session_key] = {}
    _SESSION_READ_RECORDS[session_key][path] = mtime_ns


def check_file_read(session_key: str, path: str, current_mtime_ns: int) -> tuple[bool, str]:
    reads = _SESSION_READ_RECORDS.get(session_key, {})
    if path not in reads:
        return False, (
            f"Stale or unread file: please call read_file on '{path}' first before editing "
            "to verify the current content."
        )
    last_mtime = reads[path]
    if current_mtime_ns > last_mtime + 50_000_000:
        return False, (
            f"File '{path}' has been modified externally since last read; please re-read it "
            "before making changes."
        )
    return True, ""


# ---------------------------------------------------------------------------
# Phase 2 联动辅助：热层/冷层联动、异步 CLI 诊断、路径记忆去重、受影响测试启发式探测
# ---------------------------------------------------------------------------
_SESSION_RECALLED_PATHS: dict[str, set[str]] = {}


def clear_path_recall_cache(session_key: str | None = None) -> None:
    """清理路径即时记忆会话去重缓存（不传参时清空全部，供测试隔离使用）。"""
    if session_key is None:
        _SESSION_RECALLED_PATHS.clear()
    else:
        _SESSION_RECALLED_PATHS.pop(session_key, None)


def _on_files_written(
    root: Path,
    paths: Sequence[str],
    *,
    workspace_id: uuid.UUID | None = None,
) -> None:
    """文件写盘后同步刷新热层代码图谱并向冷层防抖调度器登记脏路径。"""
    hot = get_hot_graph()
    scheduler = get_index_scheduler() if workspace_id is not None else None
    for raw_path in paths:
        rel_path = _norm_path(str(raw_path or ""))
        if not rel_path:
            continue
        try:
            hot.update_file(root, rel_path)
        except Exception:
            logger.warning("hot graph update failed for %s", rel_path, exc_info=True)
        if scheduler is not None and workspace_id is not None:
            try:
                scheduler.mark_dirty(workspace_id, root, rel_path)
            except Exception:
                logger.warning("index scheduler mark_dirty failed for %s", rel_path, exc_info=True)


async def _collect_written_diagnostics(
    root: Path,
    paths: Sequence[str],
    *,
    contents: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """对刚落盘的单个或多个文件异步运行 L1 语法与单文件 CLI 诊断。"""
    collected: list[dict[str, Any]] = []
    content_map = contents or {}
    multi_file = len(paths) > 1
    for raw_path in paths:
        rel_path = _norm_path(str(raw_path or ""))
        if not rel_path:
            continue
        try:
            target = resolve_within(root, rel_path)
            text = content_map.get(rel_path)
            if text is None:
                text = content_map.get(str(raw_path))
            if text is None and target.is_file():
                text = target.read_text("utf-8", errors="replace")
            if text is None:
                continue
            diags = await check_file_diagnostics_async(target, text, root=root)
        except Exception:
            logger.debug("async diagnostics failed for %s", rel_path, exc_info=True)
            continue
        for item in diags:
            if multi_file and "path" not in item:
                collected.append({**item, "path": rel_path})
            else:
                collected.append(item)
            if len(collected) >= 10:
                return collected
    return collected


async def _recall_path_hints(
    session_key: str,
    db: AsyncSession | None,
    workspace_id: uuid.UUID | None,
    root: Path,
    rel_path: str,
) -> list[dict[str, Any]]:
    """按路径即时召回高价值历史记忆，同会话同路径仅提醒一次且异常静默降级。"""
    if not settings.memory_v2_enabled or db is None or workspace_id is None:
        return []
    norm_path = archival_memory._normalize_rel_path(rel_path)
    if not norm_path:
        return []
    seen = _SESSION_RECALLED_PATHS.get(session_key)
    if seen and norm_path in seen:
        return []
    try:
        stale_paths = get_hot_graph().dirty_paths(root)
        hints = await archival_memory.recall_for_path(
            db,
            workspace_id,
            norm_path,
            stale_paths=stale_paths,
        )
    except Exception:
        logger.debug("path memory recall failed for %s", norm_path, exc_info=True)
        return []
    if hints:
        _SESSION_RECALLED_PATHS.setdefault(session_key, set()).add(norm_path)
    return hints


def _candidate_test_filenames(changed_rel: str) -> list[str]:
    """根据源码相对路径的命名与扩展名生成约定测试文件名候选列表。"""
    posix_path = PurePosixPath(changed_rel)
    suffix = posix_path.suffix.lower()
    stem = posix_path.stem
    if stem == "__init__" and posix_path.parent.name:
        stem = posix_path.parent.name
    if not stem:
        return []

    stems = [stem]
    if "." in stem:
        base = stem.split(".", 1)[0]
        if len(base) >= 2 and base not in stems:
            stems.append(base)

    names: list[str] = []
    for item in stems:
        if suffix == ".py":
            names.extend([f"test_{item}.py", f"{item}_test.py"])
        elif suffix == ".java":
            cap = item[:1].upper() + item[1:]
            names.extend([f"{cap}Test.java", f"{cap}Tests.java", f"Test{cap}.java", f"{cap}IT.java"])
        elif suffix in {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}:
            for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
                names.extend([f"{item}.test{ext}", f"{item}.spec{ext}"])
        elif suffix:
            names.extend([f"test_{item}{suffix}", f"{item}_test{suffix}", f"{item}Test{suffix}"])
    return list(dict.fromkeys(names))


def _heuristic_affected_tests(root: Path, changed_paths: Sequence[str]) -> list[dict[str, Any]]:
    """无索引或图谱未命中时，按语言测试命名约定在工作区内探测关联测试文件。"""
    root_resolved = root.expanduser().resolve()
    hits: dict[str, dict[str, Any]] = {}
    name_to_source: dict[str, str] = {}
    probe_dirs: list[str] = ["", "tests", "test", "backend/tests", "src/test", "src/tests", "__tests__"]

    for raw_rel in changed_paths:
        rel = _norm_path(raw_rel)
        if not rel:
            continue
        try:
            target = resolve_within(root_resolved, rel)
        except PathEscapeError:
            continue
        if affected_service.is_test_file(rel) and target.is_file() and not is_sensitive_relative_path(rel):
            hits.setdefault(rel, {"path": rel, "distance": 0, "via": f"self:{rel}"})
            continue

        parent_str = str(PurePosixPath(rel).parent)
        if parent_str and parent_str != ".":
            for sub in (parent_str, f"{parent_str}/tests", f"{parent_str}/__tests__"):
                if sub not in probe_dirs:
                    probe_dirs.append(sub)

        candidates = _candidate_test_filenames(rel)
        for cand in candidates:
            name_to_source.setdefault(cand.lower(), rel)
            for directory in probe_dirs:
                cand_rel = f"{directory}/{cand}" if directory else cand
                if should_ignore_path(cand_rel) or is_sensitive_relative_path(cand_rel):
                    continue
                try:
                    cand_target = resolve_within(root_resolved, cand_rel)
                except PathEscapeError:
                    continue
                if cand_target.is_file():
                    norm_cand = cand_target.relative_to(root_resolved).as_posix()
                    hits.setdefault(
                        norm_cand,
                        {"path": norm_cand, "distance": 1, "via": f"heuristic:{rel}"},
                    )

    if name_to_source:
        for file_path in _iter_source_files(root_resolved, root_resolved):
            source_rel = name_to_source.get(file_path.name.lower())
            if not source_rel:
                continue
            try:
                rel_test = file_path.relative_to(root_resolved).as_posix()
                resolve_within(root_resolved, rel_test)
            except (ValueError, PathEscapeError):
                continue
            if should_ignore_path(rel_test, suffix=file_path.suffix.lower()) or is_sensitive_relative_path(rel_test):
                continue
            hits.setdefault(
                rel_test,
                {"path": rel_test, "distance": 1, "via": f"heuristic:{source_rel}"},
            )

    ordered = sorted(hits.values(), key=lambda item: (item["distance"], item["path"]))
    return ordered[: affected_service.MAX_TESTS]


def _hot_affected_tests(root: Path, changed_paths: Sequence[str]) -> list[dict[str, Any]]:
    """利用热层图谱中的新修改/未入库测试文件出边补充受影响测试。"""
    hot = get_hot_graph()
    dirty = hot.dirty_paths(root)
    if not dirty:
        return []

    changed_tokens: dict[str, str] = {}
    for raw_rel in changed_paths:
        rel = _norm_path(raw_rel)
        if not rel:
            continue
        stem = PurePosixPath(rel).stem
        module_name = rel.rsplit(".", 1)[0].replace("/", ".")
        for token in (stem, module_name):
            if token:
                changed_tokens.setdefault(token, rel)
        for sym, _ in hot.symbols_for_path(root, rel, limit=60):
            if sym.kind != "module":
                changed_tokens.setdefault(sym.name, rel)
                changed_tokens.setdefault(sym.qualified_name, rel)

    if not changed_tokens:
        return []

    results: list[dict[str, Any]] = []
    for dirty_path in sorted(dirty):
        if not affected_service.is_test_file(dirty_path):
            continue
        for relation in hot.file_relations(root, dirty_path):
            target = str(relation.target_name or "").strip()
            if not target:
                continue
            matched_source = changed_tokens.get(target)
            if matched_source is None:
                short_target = target.rsplit(".", 1)[-1]
                matched_source = changed_tokens.get(short_target)
            if matched_source is None:
                for token, src in changed_tokens.items():
                    if target == token or target.endswith(f".{token}"):
                        matched_source = src
                        break
            if matched_source is not None:
                results.append(
                    {"path": dirty_path, "distance": 1, "via": f"hot:{matched_source}"}
                )
                break
    return results


def _infer_affected_language(paths: Sequence[str]) -> str:
    """从测试路径或改动路径推断主语言，用于计算 runner_target。"""
    counts = detect_languages(paths)
    if counts:
        return max(counts.items(), key=lambda item: item[1])[0]
    for path in paths:
        suffix = PurePosixPath(str(path)).suffix.lower()
        if suffix in {".ts", ".tsx"}:
            return "typescript"
        if suffix in {".js", ".jsx", ".mjs", ".cjs"}:
            return "javascript"
    return "python"


def _recommended_test_command(target: str | None, language: str) -> list[str] | None:
    """根据 runner_target 与语言构造精简测试命令建议。"""
    if not target:
        return None
    if language == "java":
        return ["mvn", "test", f"-Dtest={target}"]
    if language in {"typescript", "javascript"}:
        return ["npx", "vitest", "run", target]
    return ["pytest", target]


async def _run_exec_tool(
    arguments: dict[str, Any],
    *,
    root: Path,
    origin: Any,
    default_timeout: float,
    error_prefix: str,
    workspace_root: Path | None = None,
    require_isolation: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """统一执行 run_tests / run_command，收口命令解析、沙箱调用与结果字段。"""
    from app.harness.execution import (
        ExecutionRequest,
        get_execution_service,
        normalize_command,
    )

    raw_cmd = arguments.get("command")
    if not isinstance(raw_cmd, (str, list)):
        return {"ok": False, "error": "command must be a list of strings or string"}, []

    try:
        cmd = normalize_command(raw_cmd)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, []

    try:
        timeout_s = float(arguments.get("timeout_s") or default_timeout)
    except (ValueError, TypeError):
        timeout_s = default_timeout
    timeout_s = min(max(timeout_s, 1.0), 300.0)

    try:
        exec_res = await get_execution_service().execute(
            ExecutionRequest(
                command=cmd,
                cwd=root,
                origin=origin,
                timeout_s=timeout_s,
                workspace_root=workspace_root or root,
                require_isolation=require_isolation,
            )
        )
        sandbox_mode = getattr(exec_res, "sandbox_mode", None)
        if sandbox_mode is None:
            sandbox_mode = (
                "docker"
                if getattr(getattr(exec_res, "enforcement", None), "value", None) == "full"
                else "subprocess"
            )
        isolation_reason = getattr(exec_res, "isolation_reason", None)
        result: dict[str, Any] = {
            "ok": exec_res.ok,
            "returncode": exec_res.returncode,
            "stdout": exec_res.stdout[:5000],
            "stderr": exec_res.stderr[:3000],
            "timed_out": exec_res.timed_out,
            "enforcement": exec_res.enforcement.value,
            "sandbox_mode": sandbox_mode,
            "duration_s": exec_res.duration_s,
            "warning": exec_res.warning,
            "risk_level": exec_res.risk_level.value,
        }
        if isolation_reason is not None:
            result["isolation_reason"] = isolation_reason
        if exec_res.log_path is not None:
            result["log_path"] = exec_res.log_path
        # 失败时（非无输出超时）注入 L2 高信噪比报错摘要，辅助模型快速定位根因。
        if not exec_res.ok and (not exec_res.timed_out or exec_res.stdout or exec_res.stderr):
            try:
                summary_dict = summarize_test_failure(
                    exec_res.stdout, exec_res.stderr, root=root
                )
                if summary_dict.get("compact_summary") or summary_dict.get("failed_cases"):
                    result["failure_summary"] = summary_dict
            except Exception:
                logger.debug("summarize_test_failure failed", exc_info=True)
        return result, []
    except SandboxUnavailableError as exc:
        return {
            "ok": False,
            "error": f"{error_prefix}: {exc}",
            "error_code": "sandbox_unavailable",
            "isolation_required": True,
        }, []
    except Exception as exc:
        return {"ok": False, "error": f"{error_prefix}: {exc}"}, []


def _record_pre_write_checkpoints(
    root: Path,
    session_key: str,
    paths: Sequence[str],
    *,
    label: str,
    turn_checkpoint_id: str | None = None,
) -> str:
    """在写盘前登记单步快照与轮次首写前快照，任一异常绝不阻断写入。"""
    from app.services.checkpoint_service import (
        create_checkpoint,
        record_turn_file_before_write,
    )

    cp_id = ""
    try:
        cp_id = create_checkpoint(root, session_key, list(paths), label=label)
    except Exception:
        logger.warning("create_checkpoint failed for %s", paths, exc_info=True)
    if turn_checkpoint_id:
        try:
            record_turn_file_before_write(
                root, session_key, turn_checkpoint_id, list(paths)
            )
        except Exception:
            logger.warning(
                "record_turn_file_before_write failed for turn=%s paths=%s",
                turn_checkpoint_id,
                paths,
                exc_info=True,
            )
    return cp_id


_LSP_EMPTY_HINT = "当前语言暂无活跃 LSP Server 或未找到符号位置，可改用 explore_code / grep"


def _parse_positive_int(val: Any) -> int | None:
    """严格解析 >= 1 的正整数行列坐标；bool 或非正数返回 None。"""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val if val >= 1 else None
    if isinstance(val, float):
        if val.is_integer():
            parsed = int(val)
            return parsed if parsed >= 1 else None
        return None
    if isinstance(val, str):
        text = val.strip()
        if text.isdigit():
            parsed = int(text)
            return parsed if parsed >= 1 else None
        return None
    return None


async def _run_lsp_navigation(
    name: str,
    arguments: dict[str, Any],
    *,
    root: Path,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """执行 lsp_definition / lsp_references 只读符号导航。"""
    raw_path = str(arguments.get("path") or arguments.get("file_path") or "").strip()
    if not raw_path:
        return {"ok": False, "error": "path is required"}, []

    try:
        resolved_root = root.expanduser().resolve()
        target = resolve_within(resolved_root, raw_path)
    except PathEscapeError as exc:
        return {"ok": False, "error": str(exc)}, []

    rel_path = (
        target.relative_to(resolved_root).as_posix()
        if target != resolved_root
        else "."
    )
    if is_sensitive_relative_path(raw_path) or is_sensitive_relative_path(rel_path):
        return {"ok": False, "error": f"sensitive path is not accessible: {raw_path}"}, []

    if not target.exists():
        return {"ok": False, "error": f"file not found: {raw_path}"}, []
    if target.is_dir():
        return {
            "ok": False,
            "error": f"path is a directory, not a file: {raw_path}",
        }, []
    if not target.is_file():
        return {"ok": False, "error": f"not a regular file: {raw_path}"}, []

    line = _parse_positive_int(arguments.get("line"))
    col = _parse_positive_int(arguments.get("col"))
    if line is None or col is None:
        return {"ok": False, "error": "line and col must be integers >= 1"}, []

    locs: list[dict[str, Any]] = []
    if settings.lsp_enabled:
        try:
            from app.agents.lsp_client import get_lsp_manager

            manager = get_lsp_manager()
            if name == "lsp_definition":
                raw_locs = await manager.goto_definition(resolved_root, target, line, col)
            else:
                include_decl = bool(arguments.get("include_declaration", False))
                raw_locs = await manager.find_references(
                    resolved_root,
                    target,
                    line,
                    col,
                    include_declaration=include_decl,
                )
            locs = [
                loc
                for loc in raw_locs
                if isinstance(loc, dict)
                and not is_sensitive_relative_path(str(loc.get("path") or ""))
            ]
        except Exception:  # noqa: BLE001
            logger.debug("LSP navigation %s failed", name, exc_info=True)
            locs = []

    result: dict[str, Any] = {
        "ok": True,
        "locations": locs,
        "count": len(locs),
    }
    if not locs:
        result["hint"] = _LSP_EMPTY_HINT
    return result, []


async def run_builtin(

    name: str,

    arguments: dict[str, Any],

    *,

    db: AsyncSession,

    index_job_id: uuid.UUID | None,

    root: Path,

    workspace_id: uuid.UUID | None = None,
    conversation_id: uuid.UUID | str | None = None,
    human_gate_passed: bool = False,
    turn_checkpoint_id: str | None = None,
    workspace_root: Path | None = None,
    require_isolation: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:

    """返回 (工具结果, 追加的引用)。"""

    if name == "explore_code":

        if index_job_id is None:

            return {"ok": False, "error": "workspace has no active index"}, []

        query = str(arguments.get("query") or "").strip()

        raw_symbols = arguments.get("symbols") or []

        if isinstance(raw_symbols, str):

            raw_symbols = [raw_symbols]

        symbols = [str(item).strip() for item in raw_symbols if str(item).strip()][:12]

        path = str(arguments.get("path") or "").strip() or None

        from_symbol = str(arguments.get("from_symbol") or "").strip() or None

        to_symbol = str(arguments.get("to_symbol") or "").strip() or None

        if not query and not symbols and not path and not (from_symbol and to_symbol):

            return {

                "ok": False,

                "error": "query, symbols, path, or from_symbol+to_symbol is required",

            }, []

        depth = min(max(_safe_int(arguments.get("depth"), 2), 0), 3)

        token_budget = min(max(_safe_int(arguments.get("token_budget"), 6000), 1000), 16000)

        try:

            result = await explore(

                db,

                index_job_id,

                root,

                query=query,

                symbols=symbols,

                path=path,

                from_symbol=from_symbol,

                to_symbol=to_symbol,

                depth=depth,

                include_source=bool(arguments.get("include_source", True)),

                token_budget=token_budget,

            )

        except Exception as exc:

            logger.exception("explore_code failed")

            return {"ok": False, "error": f"explore failed: {exc}"}, []

        summary = (

            f"{len(result.anchors)} symbols / {len(result.citations)} source ranges"

            if result.found

            else "no matching symbol"

        )

        output: dict[str, Any] = {

            "ok": True,

            "query": query,

            "found": result.found,

            "summary": summary,

            "context": result.context,

            "truncated": result.truncated,

        }

        if result.omitted:

            output["omitted"] = result.omitted[:20]

        if result.freshness.stale:

            output["stale"] = result.freshness.stale[:20]

        if result.freshness.unchecked:

            output["unchecked"] = result.freshness.unchecked[:20]

        return output, result.citations



    if name == "search_code":

        # H3 第二刀：分发路径改为「先评估 effect → 走 ToolPipeline → 取 output」。

        # 前置参数检查保持原顺序与原文案；真实检索只在 pipeline EXECUTE 阶段发生。

        if index_job_id is None:

            return {"ok": False, "error": "workspace has no active index"}, []

        query = str(arguments.get("query") or "").strip()

        if not query:

            return {"ok": False, "error": "query is required"}, []

        output, citations, _frozen = await run_search_code_via_pipeline(

            arguments,

            db=db,

            index_job_id=index_job_id,

            root=root,

            core=_search_code_core,

        )

        return output, citations



    if name == "apply_patch":
        patch_text = str(arguments.get("patch") or "").strip()
        if not patch_text:
            return {"ok": False, "error": "patch is required"}, []

        try:
            overlay = PatchOverlay(base=ReadOnlyView(root))
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": str(exc)}, []

        if not human_gate_passed:
            try:
                frozen, request_id = await run_apply_patch_via_pipeline(
                    patch_text,
                    overlay=overlay,
                    workspace_root=root,
                )
            except (ValueError, OSError) as exc:
                return {"ok": False, "error": f"patch rejected: {exc}"}, []

            if frozen.status != "needs_approval":
                return {
                    "ok": False,
                    "error": frozen.error or f"apply_patch {frozen.status}",
                }, []

            return {
                "ok": False,
                "pending_approval": True,
                "request_id": request_id,
                "tool": "apply_patch",
                "paths": overlay.changed_paths(),
                "error": frozen.error or "approval required before apply_patch writes the workspace",
            }, []

        try:
            overlay.apply_patch(patch_text)
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": f"patch rejected: {exc}"}, []

        session_key = str(conversation_id or workspace_id or root)
        target_paths = overlay.changed_paths()
        cp_id = _record_pre_write_checkpoints(
            root,
            session_key,
            target_paths,
            label=f"Apply patch ({len(target_paths)} file(s))",
            turn_checkpoint_id=turn_checkpoint_id,
        )

        decision = ApprovalDecision(
            request_id=str(uuid.uuid4()),
            outcome=ApprovalOutcome.ALLOWED_ONCE,
            decided_seq=1,
            actor="human",
            reason="human approval passed in chat session",
            decided_at=time.time(),
        )
        gate = ApplyGate(overlay, workspace_root=root)
        try:
            written = gate.apply(decision, human_gate_passed=True)
            _on_files_written(root, written, workspace_id=workspace_id)
            diagnostics = await _collect_written_diagnostics(root, written)
            res: dict[str, Any] = {
                "ok": True,
                "paths": written,
                "summary": f"Successfully applied patch to {len(written)} file(s)",
            }
            if cp_id:
                res["checkpoint_id"] = cp_id
            if diagnostics:
                res["diagnostics"] = diagnostics
                res["warning"] = "Syntax/linter issues detected in patched file(s); please fix them."
            return res, []
        except (ApplyPathEscapeError, ApplyFailedError, RuntimeError) as exc:
            logger.error("ApplyGate failed to apply patch", exc_info=True)
            return {"ok": False, "error": f"apply failed: {exc}"}, []


    if name == "read_file":

        raw_path = str(arguments.get("path") or arguments.get("file_path") or "").strip()

        if not raw_path:

            return {"ok": False, "error": "path is required"}, []

        try:

            target = resolve_within(root, raw_path)

        except PathEscapeError as exc:

            return {"ok": False, "error": str(exc)}, []

        if is_sensitive_relative_path(raw_path):

            # 与 HTTP 文件 API（file_service._guard）同一策略：VCS 元数据与

            # .env* 不对模型开放（审计发现 ReadFile.SensitivePathPolicyBypass）。

            return {"ok": False, "error": f"sensitive path is not accessible: {raw_path}"}, []

        if not target.exists():

            return {"ok": False, "error": f"file not found: {raw_path}"}, []

        if target.is_dir():

            return {

                "ok": False,

                "error": f"path is a directory, not a file: {raw_path}. Use list_dir to inspect directory contents.",

            }, []

        if not target.is_file():

            return {"ok": False, "error": f"not a regular file: {raw_path}"}, []

        try:

            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()

        except OSError as exc:

            return {"ok": False, "error": str(exc)}, []

        total = len(lines)
        session_key = str(conversation_id or workspace_id or root)

        if total == 0:
            try:
                record_file_read(session_key, raw_path, target.stat().st_mtime_ns)
            except OSError:
                pass
            hints = await _recall_path_hints(session_key, db, workspace_id, root, raw_path)
            empty_res: dict[str, Any] = {
                "ok": True,
                "path": raw_path,
                "start": 1,
                "end": 0,
                "total_lines": 0,
                "content": "",
            }
            if hints:
                empty_res["memory_hints"] = hints
            return empty_res, []

        start = max(_safe_int(arguments.get("start") or arguments.get("start_line"), 1), 1)

        if start > total:

            return {

                "ok": False,

                "error": f"start line {start} exceeds file length ({total} lines in {raw_path})",

                "total_lines": total,

            }, []

        default_end = start + MAX_READ_LINES - 1

        end = min(

            _safe_int(arguments.get("end") or arguments.get("end_line"), default_end),

            start + MAX_READ_LINES - 1,

            total,

        )

        selected = "\n".join(lines[start - 1 : end])

        try:
            record_file_read(session_key, raw_path, target.stat().st_mtime_ns)
        except OSError:
            pass

        hints = await _recall_path_hints(session_key, db, workspace_id, root, raw_path)
        res: dict[str, Any] = {
            "ok": True,
            "path": raw_path,
            "start": start,
            "end": end,
            "total_lines": len(lines),
            "content": selected[:MAX_READ_CHARS],
        }
        if hints:
            res["memory_hints"] = hints
        return res, []



    if name == "list_dir":

        raw_path = str(arguments.get("path") or arguments.get("dir") or "").strip()

        try:

            target = resolve_within(root, raw_path or ".")

        except PathEscapeError as exc:

            return {"ok": False, "error": str(exc)}, []

        if not target.exists():

            return {"ok": False, "error": f"directory not found: {raw_path or '.'}"}, []

        if target.is_file():

            return {

                "ok": False,

                "error": f"path is a file, not a directory: {raw_path or '.'}. Use read_file to inspect file contents.",

            }, []

        if not target.is_dir():

            return {"ok": False, "error": f"not a directory: {raw_path or '.'}"}, []

        depth = min(max(_safe_int(arguments.get("depth"), 1), 1), 3)

        entries: list[dict[str, str]] = []

        try:

            if depth == 1:

                items = sorted(target.iterdir(), key=lambda item: (item.is_file(), item.name))

                for item in items[:200]:

                    entries.append({"name": item.name, "type": "dir" if item.is_dir() else "file"})

            else:

                def _walk(curr: Path, d: int, prefix: str):

                    if d > depth or len(entries) >= 200:

                        return

                    try:

                        sub_items = sorted(curr.iterdir(), key=lambda item: (item.is_file(), item.name))

                    except OSError:

                        return

                    for item in sub_items:

                        if len(entries) >= 200:

                            break

                        rel = f"{prefix}/{item.name}" if prefix else item.name

                        if should_ignore_path(rel, is_dir=item.is_dir()):

                            continue

                        is_d = item.is_dir()

                        entries.append({"name": rel, "type": "dir" if is_d else "file"})

                        if is_d:

                            _walk(item, d + 1, rel)



                _walk(target, 1, "")

        except OSError as exc:

            return {"ok": False, "error": str(exc)}, []

        return {

            "ok": True,

            "path": raw_path or ".",

            "entries": entries,

        }, []



    if name == "glob":

        pattern = str(arguments.get("pattern") or "").strip()

        if not pattern:

            return {"ok": False, "error": "pattern is required"}, []

        raw_path = str(arguments.get("path") or "").strip()

        try:

            base = resolve_within(root, raw_path or ".")

        except PathEscapeError as exc:

            return {"ok": False, "error": str(exc)}, []

        if not base.exists():

            return {"ok": False, "error": f"path not found: {raw_path}"}, []

        max_results = min(max(_safe_int(arguments.get("max_results"), 30), 1), 100)



        import fnmatch

        matches: list[str] = []

        try:

            for file_path in _iter_source_files(base, root):

                try:

                    rel = file_path.relative_to(root).as_posix()

                except ValueError:

                    continue

                if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(file_path.name, pattern):

                    matches.append(rel)

                    if len(matches) >= max_results:

                        break

        except Exception as exc:

            return {"ok": False, "error": f"glob failed: {exc}"}, []



        return {

            "ok": True,

            "pattern": pattern,

            "count": len(matches),

            "files": matches,

        }, []



    if name == "list_skills":

        from app.skills.registry import discover_skills as get_skills



        available = get_skills(root)

        return {

            "ok": True,

            "count": len(available),

            "skills": [

                {

                    "name": s.name,

                    "description": s.description,

                    "allowed_tools": s.allowed_tools,

                    "context": s.context,

                }

                for s in available

            ],

        }, []



    if name == "grep":

        raw_pattern = str(arguments.get("pattern") or "").strip()

        if not raw_pattern:

            return {"ok": False, "error": "pattern is required"}, []

        flags = re.IGNORECASE if arguments.get("ignore_case") else 0

        try:

            regex = re.compile(raw_pattern[:200], flags)

        except re.error as exc:

            return {"ok": False, "error": f"invalid pattern: {exc}"}, []

        raw_path = str(arguments.get("path") or "").strip()

        try:

            base = resolve_within(root, raw_path or ".")

        except PathEscapeError as exc:

            return {"ok": False, "error": str(exc)}, []

        if not base.exists():

            return {"ok": False, "error": f"path not found: {raw_path}"}, []

        limit = min(max(_safe_int(arguments.get("max_results"), 20), 1), MAX_GREP_RESULTS)

        matches: list[dict[str, Any]] = []

        truncated = False

        for file_path in _iter_source_files(base, root):

            try:

                data = file_path.read_bytes()

            except OSError:

                continue

            if len(data) > MAX_GREP_BYTES or is_binary_bytes(data):

                continue

            text = data.decode("utf-8", errors="replace")

            relative = file_path.relative_to(root).as_posix()

            for line_no, line in enumerate(text.splitlines(), start=1):

                if regex.search(line):

                    matches.append(

                        {"path": relative, "line": line_no, "text": line.strip()[:200]}

                    )

                    if len(matches) >= limit:

                        truncated = True

                        break

            if truncated:

                break

        return {

            "ok": True,

            "matches": matches,

            "truncated": truncated,

            "pattern": raw_pattern[:200],

        }, []



    if name == "todo_write":

        raw_items = arguments.get("items")

        if not isinstance(raw_items, list):

            return {"ok": False, "error": "items must be an array"}, []

        items: list[dict[str, str]] = []

        for item in raw_items[:MAX_TODO_ITEMS]:

            if not isinstance(item, dict):

                continue

            content = " ".join(str(item.get("content") or "").split()).strip()

            if not content:

                continue

            status = str(item.get("status") or "pending")

            items.append(

                {

                    "content": content[:200],

                    "status": status if status in TODO_STATUSES else "pending",

                }

            )

        return {"ok": True, "items": items}, []



    if name == "remember":

        text = str(arguments.get("text") or "").strip()

        if not text:

            return {"ok": False, "error": "text is required"}, []

        kind = str(arguments.get("kind") or "preference").strip().lower()

        scope = str(arguments.get("scope") or "project").strip().lower()

        pinned = bool(arguments.get("pinned", True))

        if kind not in MEMORY_KINDS or kind == "episode":

            return {"ok": False, "error": f"unknown kind: {kind}"}, []

        if scope != "project":

            return {

                "ok": False,

                "error": "scope must be 'project': cross-workspace memories are operator-managed",

            }, []

        try:

            path = append_memory(root, text, scope=scope)

        except (OSError, ValueError) as exc:

            return {"ok": False, "error": str(exc)}, []

        entry_id: str | None = None

        if db is not None and workspace_id is not None and settings.memory_v2_enabled:

            try:

                entry = await archival_memory.create_memory(

                    db,

                    workspace_id,

                    MemoryDraft(

                        kind=kind,

                        title=text[:40],

                        content=text[:1500],

                    ),

                    scope=scope,

                    # 模型发起的写入不再伪装成用户输入；core memory 晋升

                    # 只接受 source="user"（见 memory_store.refresh_core_memory）。

                    source="model",

                    pinned=pinned,

                )

                await db.commit()

                entry_id = str(entry.id)

                if pinned:

                    try:

                        if scope == "global":

                            await archival_memory.refresh_global_core_memory(

                                db

                            )

                        else:

                            await archival_memory.refresh_core_memory(

                                db, workspace_id, root

                            )

                        await db.commit()

                    except Exception:

                        logger.warning(

                            "could not refresh core memory", exc_info=True

                        )

            except Exception:

                logger.warning(

                    "could not persist remember tool memory", exc_info=True

                )

                await db.rollback()

        return {

            "ok": True,

            "path": str(path),

            "text": text,

            "id": entry_id,

        }, []



    if name == "search_memory":

        if not settings.memory_v2_enabled:

            return {"ok": False, "error": "memory v2 is disabled"}, []

        if db is None or workspace_id is None:

            return {"ok": False, "error": "memory search needs a workspace"}, []

        query = str(arguments.get("query") or "").strip()

        if not query:

            return {"ok": False, "error": "query is required"}, []

        kind = str(arguments.get("kind") or "").strip().lower() or None

        if kind and kind not in MEMORY_KINDS:

            return {"ok": False, "error": f"unknown kind: {kind}"}, []

        scope = str(arguments.get("scope") or "").strip().lower() or None

        if scope and scope not in {"project", "global"}:

            return {"ok": False, "error": f"unknown scope: {scope}"}, []

        try:

            limit = int(arguments.get("limit") or 8)

        except (TypeError, ValueError):

            limit = 8

        limit = min(max(limit, 1), 20)

        file_path = str(arguments.get("file") or "").strip() or None

        hits = await archival_memory.search_entries(

            db,

            workspace_id,

            query,

            limit=limit,

            kind=kind,

            scope=scope,

            path=file_path,

        )

        rows = [hit.entry for hit in hits]

        return {

            "ok": True,

            "entries": [archival_memory.entry_index_dict(row) for row in rows],

            "index": archival_memory.render_memory_index(rows),

        }, []



    if name == "get_memory":

        if not settings.memory_v2_enabled:

            return {"ok": False, "error": "memory v2 is disabled"}, []

        if db is None or workspace_id is None:

            return {"ok": False, "error": "memory read needs a workspace"}, []

        raw_ids = arguments.get("ids")

        if isinstance(raw_ids, str):

            raw_ids = [x.strip() for x in raw_ids.replace(",", " ").split() if x.strip()]

        if not isinstance(raw_ids, list) or not raw_ids:

            return {"ok": False, "error": "ids is required"}, []

        if len(raw_ids) > 5:

            return {"ok": False, "error": "at most 5 ids per call"}, []

        cleaned_ids: list[str] = []

        for raw in raw_ids:

            val = str(raw or "").lstrip("#").strip()

            if val:

                cleaned_ids.append(val)

        if not cleaned_ids:

            return {"ok": False, "error": "no valid ids provided"}, []

        rows = await archival_memory.get_entries_by_ids(

            db, workspace_id, cleaned_ids

        )

        return {

            "ok": True,

            "entries": [archival_memory.entry_full_dict(row) for row in rows],

        }, []



    if name == "run_tests":
        from app.harness.execution import ExecutionOrigin

        return await _run_exec_tool(
            arguments,
            root=root,
            origin=ExecutionOrigin.TEST,
            default_timeout=60.0,
            error_prefix="test execution failed",
            workspace_root=workspace_root,
            require_isolation=require_isolation,
        )

    if name == "edit_file":
        raw_path = str(arguments.get("path") or "").strip()
        old_string = str(arguments.get("old_string") or "")
        new_string = str(arguments.get("new_string") or "")
        replace_all = bool(arguments.get("replace_all", False))
        if not raw_path or not old_string:
            return {"ok": False, "error": "path and old_string are required"}, []

        try:
            target = resolve_within(root, raw_path)
        except PathEscapeError as exc:
            return {"ok": False, "error": str(exc)}, []

        if is_sensitive_relative_path(raw_path):
            return {"ok": False, "error": f"sensitive path is not accessible: {raw_path}"}, []

        if not target.exists() or not target.is_file():
            return {"ok": False, "error": f"file not found: {raw_path}. Use write_file to create new files."}, []

        session_key = str(conversation_id or workspace_id or root)
        ok_read, read_err = check_file_read(session_key, raw_path, target.stat().st_mtime_ns)
        if not ok_read:
            return {"ok": False, "error": read_err}, []

        try:
            overlay = PatchOverlay(base=ReadOnlyView(root))
            diff_text = overlay.edit(raw_path, old_string, new_string, replace_all=replace_all)
        except Exception as exc:
            # 完整保留 EditMatchError / PatchConflictError 的诊断信息（行号列表与最接近片段），不截断。
            return {"ok": False, "error": f"edit failed: {exc}"}, []

        if not human_gate_passed:
            return {
                "ok": False,
                "pending_approval": True,
                "tool": "edit_file",
                "paths": [raw_path],
                "diff": diff_text,
                "error": "approval required before writing to workspace",
            }, []

        cp_id = _record_pre_write_checkpoints(
            root,
            session_key,
            [raw_path],
            label=f"Edit {raw_path}",
            turn_checkpoint_id=turn_checkpoint_id,
        )
        gate = ApplyGate(overlay, workspace_root=root)
        decision = ApprovalDecision(
            request_id=str(uuid.uuid4()),
            outcome=ApprovalOutcome.ALLOWED_ONCE,
            decided_seq=1,
            actor="human",
            reason="human approval passed in chat session",
            decided_at=time.time(),
        )
        try:
            written = gate.apply(decision, human_gate_passed=True)
            try:
                record_file_read(session_key, raw_path, target.stat().st_mtime_ns)
            except OSError:
                pass
            _on_files_written(root, written, workspace_id=workspace_id)
            diagnostics = await _collect_written_diagnostics(root, written)
            hints = await _recall_path_hints(session_key, db, workspace_id, root, raw_path)
            res: dict[str, Any] = {
                "ok": True,
                "paths": written,
                "checkpoint_id": cp_id,
                "summary": f"Successfully edited {raw_path}",
                "diff": diff_text,
            }
            if diagnostics:
                res["diagnostics"] = diagnostics
                res["warning"] = "Syntax/linter issues detected in modified file; please fix them."
            if hints:
                res["memory_hints"] = hints
            return res, []
        except Exception as exc:
            return {"ok": False, "error": f"apply failed: {exc}"}, []

    if name == "write_file":
        raw_path = str(arguments.get("path") or "").strip()
        new_content = str(arguments.get("content") or "")
        if not raw_path:
            return {"ok": False, "error": "path is required"}, []

        try:
            target = resolve_within(root, raw_path)
        except PathEscapeError as exc:
            return {"ok": False, "error": str(exc)}, []

        if is_sensitive_relative_path(raw_path):
            return {"ok": False, "error": f"sensitive path is not accessible: {raw_path}"}, []

        session_key = str(conversation_id or workspace_id or root)
        if target.exists() and target.is_file():
            ok_read, read_err = check_file_read(session_key, raw_path, target.stat().st_mtime_ns)
            if not ok_read:
                return {"ok": False, "error": read_err}, []

        try:
            overlay = PatchOverlay(base=ReadOnlyView(root))
            overlay.write(raw_path, new_content)
            diff_text = overlay.unified_diff()
        except Exception as exc:
            return {"ok": False, "error": f"write failed: {exc}"}, []

        if not human_gate_passed:
            return {
                "ok": False,
                "pending_approval": True,
                "tool": "write_file",
                "paths": [raw_path],
                "diff": diff_text,
                "error": "approval required before writing to workspace",
            }, []

        cp_id = _record_pre_write_checkpoints(
            root,
            session_key,
            [raw_path],
            label=f"Write {raw_path}",
            turn_checkpoint_id=turn_checkpoint_id,
        )
        gate = ApplyGate(overlay, workspace_root=root)
        decision = ApprovalDecision(
            request_id=str(uuid.uuid4()),
            outcome=ApprovalOutcome.ALLOWED_ONCE,
            decided_seq=1,
            actor="human",
            reason="human approval passed in chat session",
            decided_at=time.time(),
        )
        try:
            written = gate.apply(decision, human_gate_passed=True)
            try:
                record_file_read(session_key, raw_path, target.stat().st_mtime_ns)
            except OSError:
                pass
            _on_files_written(root, written, workspace_id=workspace_id)
            norm_written = _norm_path(raw_path)
            diagnostics = await _collect_written_diagnostics(
                root,
                written,
                contents={norm_written: new_content, raw_path: new_content},
            )
            res = {
                "ok": True,
                "paths": written,
                "checkpoint_id": cp_id,
                "summary": f"Successfully wrote {raw_path}",
                "diff": diff_text,
            }
            if diagnostics:
                res["diagnostics"] = diagnostics
                res["warning"] = "Syntax/linter issues detected in written file; please fix them."
            return res, []
        except Exception as exc:
            return {"ok": False, "error": f"apply failed: {exc}"}, []

    if name == "find_affected_tests":
        raw_paths = arguments.get("paths")
        if isinstance(raw_paths, str):
            raw_paths = [raw_paths]
        if not isinstance(raw_paths, list):
            return {"ok": False, "error": "paths is required"}, []

        root_resolved = root.expanduser().resolve()
        norm_paths: list[str] = []
        for item in raw_paths:
            text_path = str(item or "").strip()
            if not text_path:
                continue
            try:
                resolved_target = resolve_within(root_resolved, text_path)
            except PathEscapeError as exc:
                return {"ok": False, "error": str(exc)}, []
            if resolved_target == root_resolved:
                continue
            rel_path = resolved_target.relative_to(root_resolved).as_posix()
            if rel_path and rel_path not in norm_paths:
                norm_paths.append(rel_path)

        if not norm_paths:
            return {"ok": False, "error": "paths is required"}, []

        depth = min(max(_safe_int(arguments.get("depth"), 3), 1), affected_service.MAX_DEPTH)
        merged_by_path: dict[str, dict[str, Any]] = {}
        changed_list = list(norm_paths)
        unmatched_list: list[str] = []
        truncated = False
        used_graph = False

        if db is not None and index_job_id is not None:
            try:
                graph_res = await affected_service.analyse(
                    db, index_job_id, root, norm_paths, depth=depth
                )
                used_graph = True
                changed_list = list(graph_res.get("changed") or norm_paths)
                unmatched_list = list(graph_res.get("unmatched") or [])
                truncated = bool(graph_res.get("truncated", False))
                for item in graph_res.get("tests") or []:
                    test_path = _norm_path(str(item.get("path") or ""))
                    if test_path:
                        merged_by_path[test_path] = {
                            "path": test_path,
                            "distance": int(item.get("distance", 1)),
                            "via": str(item.get("via") or ""),
                        }
            except Exception:
                logger.warning("affected_service.analyse failed; falling back to heuristic scan", exc_info=True)

        # 热层中尚未入库的测试文件关系与图谱未命中/无索引时的磁盘命名约定兜底
        for item in _hot_affected_tests(root, norm_paths):
            merged_by_path.setdefault(item["path"], item)

        heuristic_inputs: list[str] = []
        if not used_graph or not merged_by_path:
            heuristic_inputs = norm_paths
        elif unmatched_list:
            heuristic_inputs = unmatched_list

        if heuristic_inputs:
            for item in _heuristic_affected_tests(root, heuristic_inputs):
                merged_by_path.setdefault(item["path"], item)

        ordered_tests = sorted(
            merged_by_path.values(),
            key=lambda item: (int(item.get("distance", 1)), str(item.get("path") or "")),
        )
        if len(ordered_tests) > affected_service.MAX_TESTS:
            truncated = True
            ordered_tests = ordered_tests[: affected_service.MAX_TESTS]

        test_paths = [item["path"] for item in ordered_tests]
        language = _infer_affected_language(test_paths or norm_paths)
        recommended_target = affected_service.runner_target(ordered_tests, language)
        mode = (
            "hybrid"
            if (used_graph and heuristic_inputs and ordered_tests)
            else ("graph" if used_graph else "heuristic")
        )
        res_affected: dict[str, Any] = {
            "ok": True,
            "changed": changed_list,
            "unmatched": unmatched_list,
            "tests": ordered_tests,
            "language": language,
            "recommended_target": recommended_target,
            "mode": mode,
            "depth": depth,
            "truncated": truncated,
        }
        rec_cmd = _recommended_test_command(recommended_target, language)
        if rec_cmd is not None:
            res_affected["recommended_command"] = rec_cmd
        return res_affected, []

    if name in {"lsp_definition", "lsp_references"}:
        return await _run_lsp_navigation(name, arguments, root=root)

    if name == "run_command":
        from app.harness.execution import ExecutionOrigin

        return await _run_exec_tool(
            arguments,
            root=root,
            origin=ExecutionOrigin.COMMAND,
            default_timeout=30.0,
            error_prefix="command execution failed",
            workspace_root=workspace_root,
            require_isolation=require_isolation,
        )


    return {"ok": False, "error": f"unknown tool: {name}"}, []

