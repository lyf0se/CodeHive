"""从一轮对话中提取长期记忆观察（Phase 1）。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from app.agents import memory_store
from app.ai.runtime import current as current_ai
from app.agents.gateway import LLMGateway
from app.agents.memory import MEMORY_KINDS, MemoryDraft
from app.agents.prompt_guard import wrap_untrusted
from app.core.config import settings
from app.core.db import SessionLocal
from app.models.chat import Conversation, Message
from app.models.memory import MemoryJob
from app.models.workspace import Workspace

logger = logging.getLogger(__name__)

SEARCH_TOOLS = {"search_code", "grep", "list_dir"}
_WRITE_TOOLS = frozenset({"write_file", "edit_file", "apply_patch", "patch"})
_VERIFY_TOOLS = frozenset(
    {"run_tests", "run_command", "pwsh", "run_python", "shell", "skill_command"}
)
_COMPLETED_STATUSES = frozenset({"", "completed", "done", "ok", "success", "passed"})
_BLOCKED_OR_PENDING_STATUSES = frozenset(
    {"running", "pending", "skipped", "cancelled", "canceled", "blocked"}
)
_BUILD_CONFIG_FILENAMES = frozenset(
    {
        "pyproject.toml",
        "package.json",
        "package-lock.json",
        "pnpm-lock.yaml",
        "uv.lock",
        "poetry.lock",
        "makefile",
        "gnumakefile",
        "pytest.ini",
        "tox.ini",
        "setup.py",
        "setup.cfg",
        "conftest.py",
        "alembic.ini",
        "ruff.toml",
        ".ruff.toml",
        "mypy.ini",
        ".flake8",
        "tsconfig.json",
        "vite.config.ts",
        "vite.config.js",
        "vitest.config.ts",
        "vitest.config.js",
        "jest.config.js",
        "jest.config.ts",
        "dockerfile",
        "docker-compose.yml",
        "docker-compose.yaml",
        "compose.yml",
        "compose.yaml",
        "cargo.toml",
        "go.mod",
        ".env.example",
        ".pre-commit-config.yaml",
    }
)
_VERIFY_KEYWORDS = (
    "pytest",
    "vitest",
    "jest",
    "unittest",
    "npm test",
    "pnpm test",
    "uv run",
    "ruff",
    "mypy",
    "tsc",
    "alembic",
    "passed",
    "failed",
    "assertion",
    "通过",
    "失败",
    "用例",
    "构建",
    "测试",
    "迁移",
)
TRIGGER_WORDS = (
    "记住",
    "以后",
    "不要",
    "必须",
    "约定",
    "偏好",
    "决策",
    "统一",
    "禁止",
    "总是",
    "永远",
)
MAX_TITLE_CHARS = 40
MAX_CONTENT_CHARS = 300
MAX_FILES = 10
MAX_TAGS = 8

_PRIVATE_RE = re.compile(r"<private>.*?</private>", re.IGNORECASE | re.DOTALL)
_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsk-[A-Za-z0-9_-]{4,}\b"), "[REDACTED]"),
    (re.compile(r"\bghp_[A-Za-z0-9]{3,}\b"), "[REDACTED]"),
    (
        re.compile(
            r"(?i)\b(password|passwd|pwd|token|secret|api[_-]?key)\s*[:=]\s*\S+"
        ),
        r"\1=[REDACTED]",
    ),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]+"), "Bearer [REDACTED]"),
)

EXTRACT_SYSTEM = """你在整理一个 Coding Agent 的长期工程记忆。输入是一轮对话、工具步骤、涉及文件和已有记忆标题。
请优先提取对后续开发有长期复用价值的高 ROI 工程信息，没有值得长期保留的内容就返回空数组。

重点提取：
- 项目构建、运行、测试与迁移命令（如 `uv run pytest`、`pnpm test`、`alembic upgrade`）及环境前提；
- 必须遵守的工程硬约束、接口/目录规范与防踩坑约定；
- 架构取舍、实现决策及其理由；
- 已确认的 Bug 根因、定位结论与修复经验；
- 用户偏好与明确的长期未完成事项（todo）。

明确抑制（不要提取）：
- 一次性报错堆栈原文、长日志或命令原始输出；
- 临时调试命令、一次性文件路径试探或偶发状态；
- 无复用意图的过程流水账、代码片段原文、寒暄、密钥或内部思考。

只输出 JSON，不要 markdown：
{"observations":[{"kind":"preference|constraint|decision|fact|bugfix|todo",\
"title":"不超过40字","content":"不超过300字","files":["相对路径"],\
"tags":["主题"],"confidence":0.0,"importance":1,"evidence":"依据"}]}

要求：
1. 每次最多 3 条；title 和 content 必须简洁、可独立阅读，尽量包含关键路径或命令；
2. files 只写相对工作区根的路径，没有就写空数组；
3. confidence 取 0–1，importance 取 1–5；
4. 不要编造输入里没有的信息；不确定就不要写。"""


@dataclass(slots=True)
class ExtractionInput:
    user_message: str
    assistant_message: str
    steps: list[dict[str, Any]] = field(default_factory=list)
    changed_files: list[str] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)
    summary: str = ""
    existing_titles: list[str] = field(default_factory=list)


def strip_private(text: str | None) -> str:
    return _PRIVATE_RE.sub("", str(text or ""))


def redact_secrets(text: str | None) -> str:
    value = str(text or "")
    for pattern, replacement in _SECRET_PATTERNS:
        value = pattern.sub(replacement, value)
    return value


def _normalize(value: Any) -> str:
    return " ".join(str(value or "").split())


def _is_build_or_config_path(path: Any) -> bool:
    """判断路径是否指向构建、测试、迁移或工程配置文件。"""
    norm = str(path or "").strip().replace("\\", "/").lower()
    while norm.startswith("./"):
        norm = norm[2:]
    if not norm:
        return False
    name = norm.rsplit("/", 1)[-1]
    if name in _BUILD_CONFIG_FILENAMES:
        return True
    parts = [part for part in norm.split("/") if part]
    if "alembic" in parts or "migrations" in parts:
        return True
    if ".github" in parts and "workflows" in parts:
        return True
    if name.startswith(("pyproject", "tsconfig", "dockerfile", "compose.")):
        return True
    if name.startswith("requirements") and name.endswith(".txt"):
        return True
    return False


def _paths_from_step_args(arguments: Any) -> list[str]:
    """从单条工具步骤的 args 中抽取涉及的文件路径。"""
    files: list[str] = []
    if isinstance(arguments, str):
        match = re.search(r"(?:^|,\s*)path=([^,\s]+)", arguments)
        if match:
            files.append(match.group(1))
        return files
    if not isinstance(arguments, dict):
        return files
    for key in ("path", "file", "target_file"):
        value = arguments.get(key)
        if isinstance(value, str) and value.strip() and value.strip() not in files:
            files.append(value.strip())
    raw_files = arguments.get("files")
    if isinstance(raw_files, list):
        for item in raw_files:
            if isinstance(item, str) and item.strip() and item.strip() not in files:
                files.append(item.strip())
    return files


def _paths_from_step(step: dict[str, Any]) -> list[str]:
    """收集工具步骤里显式携带的修改/目标文件路径。"""
    files = _paths_from_step_args(step.get("args"))
    for key in ("changed_files", "files"):
        raw = step.get(key)
        if isinstance(raw, list):
            for item in raw:
                value = item.get("path") if isinstance(item, dict) else item
                if isinstance(value, str) and value.strip() and value.strip() not in files:
                    files.append(value.strip())
    return files


def _step_has_verify_conclusion(step: dict[str, Any]) -> bool:
    """判断失败/报错的测试或执行步骤中是否包含有价值的验证结论。"""
    summary = str(step.get("summary") or "").lower()
    if "blocked by hook" in summary:
        return False
    args = step.get("args")
    cmd = ""
    if isinstance(args, dict):
        cmd = str(args.get("command") or "").lower()
    elif isinstance(args, str):
        cmd = args.lower()
    combined = f"{cmd} {summary}"
    return any(keyword in combined for keyword in _VERIFY_KEYWORDS)


def _step_triggers_extract(step: dict[str, Any], assistant_len: int) -> bool:
    """判断单条工具步骤是否具备高 ROI 记忆提取价值。"""
    if not isinstance(step, dict):
        return False
    tool = str(step.get("tool") or step.get("name") or "").strip().lower()
    status = str(step.get("status") or "").strip().lower()
    if status in _BLOCKED_OR_PENDING_STATUSES:
        return False

    step_files = _paths_from_step(step)
    if not tool:
        # 无 tool 名但显式带出了已改写文件（尤其是构建/配置/测试文件）时也应提取。
        has_changed = bool(step.get("changed_files")) or any(
            _is_build_or_config_path(path) for path in step_files
        )
        return has_changed and status in _COMPLETED_STATUSES

    if tool in SEARCH_TOOLS:
        return False
    if tool == "read_file":
        # 单纯读文件很常见；只有回答足够长、可能包含结论时才提取。
        return status in _COMPLETED_STATUSES and assistant_len >= 200

    if tool in _WRITE_TOOLS or tool in {"edit", "write"}:
        if status in _COMPLETED_STATUSES:
            return True
        return any(_is_build_or_config_path(path) for path in step_files) and status not in {
            "error",
            "failed",
        }

    if tool in _VERIFY_TOOLS or tool in {"run", "bash"}:
        if status in _COMPLETED_STATUSES:
            return True
        if status in {"failed", "error"}:
            return _step_has_verify_conclusion(step)
        return False

    return status in _COMPLETED_STATUSES


def should_extract(
    *,
    user_message: str,
    assistant_message: str,
    steps: list[dict[str, Any]] | None = None,
    changed_files: list[str] | None = None,
    user_requested: bool = False,
    turns_since_last: int = 0,
) -> bool:
    """启发式判断本轮对话是否值得触发长期记忆提取。"""
    user = strip_private(user_message).strip()
    assistant = strip_private(assistant_message).strip()
    if not user or not assistant:
        return False
    if user_requested or "/remember" in user:
        return True
    # 改写了任意文件（含构建/测试/配置/迁移文件如 pyproject.toml、alembic 等）直接触发提取。
    if changed_files:
        return True
    lowered = user.lower()
    if any(word in lowered for word in TRIGGER_WORDS):
        return True
    if turns_since_last >= 5 and len(assistant) >= 200:
        return True
    assistant_len = len(assistant)
    for step in steps or []:
        if _step_triggers_extract(step, assistant_len):
            return True
    return False


def _strip_fence(text: str) -> str:
    value = text.strip()
    if not value.startswith("```"):
        return value
    value = re.sub(r"^```[A-Za-z0-9_-]*\s*", "", value)
    if value.endswith("```"):
        value = value[:-3]
    return value.strip()


def _clamp_float(value: Any, default: float = 1.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, number))


def _clamp_int(value: Any, default: int = 3) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, min(5, number))


def _string_list(value: Any, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        text = _normalize(item)
        if text and text not in result:
            result.append(text[:200])
        if len(result) >= limit:
            break
    return result


def parse_observations(
    text: str, *, existing_titles: list[str] | None = None
) -> list[MemoryDraft]:
    try:
        payload = json.loads(_strip_fence(text))
    except (json.JSONDecodeError, TypeError):
        return []
    items = payload.get("observations") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return []

    existing = {_normalize(title).lower() for title in (existing_titles or [])}
    drafts: list[MemoryDraft] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip().lower()
        if kind not in MEMORY_KINDS or kind == "episode":
            continue
        title = redact_secrets(_normalize(item.get("title")))[:MAX_TITLE_CHARS]
        content = redact_secrets(_normalize(item.get("content")))[:MAX_CONTENT_CHARS]
        if not title or not content:
            continue
        if title.lower() in existing:
            continue
        drafts.append(
            MemoryDraft(
                kind=kind,
                title=title,
                content=content,
                files=_string_list(item.get("files"), MAX_FILES),
                tags=_string_list(item.get("tags"), MAX_TAGS),
                confidence=_clamp_float(item.get("confidence")),
                importance=_clamp_int(item.get("importance")),
                evidence=redact_secrets(_normalize(item.get("evidence")))[:500],
            )
        )
        if len(drafts) >= 3:
            break
    return drafts


def build_extract_messages(payload: ExtractionInput) -> list[dict[str, str]]:
    steps: list[str] = []
    for step in payload.steps[:20]:
        tool = _normalize(step.get("tool"))
        summary = redact_secrets(_normalize(step.get("summary")))[:200]
        if tool:
            steps.append(f"- {tool}: {summary}" if summary else f"- {tool}")
    titles = "\n".join(f"- {title}" for title in payload.existing_titles[:30])
    transcript = [
        f"用户：{strip_private(payload.user_message)[:2000]}",
        f"助手：{redact_secrets(strip_private(payload.assistant_message))[:3000]}",
    ]
    if payload.summary:
        transcript.append(f"会话摘要：{strip_private(payload.summary)[:800]}")
    if steps:
        transcript.append("工具步骤：\n" + "\n".join(steps))
    if payload.changed_files:
        transcript.append("涉及文件：\n" + "\n".join(payload.changed_files[:20]))
    if payload.citations:
        transcript.append("引用文件：\n" + "\n".join(payload.citations[:20]))
    if titles:
        transcript.append("已有记忆标题：\n" + titles)
    raw = "\n\n".join(transcript)
    if len(raw) > settings.memory_extract_max_chars:
        raw = raw[: settings.memory_extract_max_chars]
    return [
        {"role": "system", "content": EXTRACT_SYSTEM},
        {"role": "user", "content": wrap_untrusted(raw, label="turn")},
    ]


async def extract_observations(
    gateway: Any, payload: ExtractionInput
) -> list[MemoryDraft]:
    if not getattr(gateway, "configured", False):
        return []
    try:
        result = await gateway.complete(
            build_extract_messages(payload),
            temperature=0,
            max_tokens=600,
            json_mode=True,
        )
    except Exception:
        logger.warning("memory extraction failed", exc_info=True)
        return []
    return parse_observations(
        result.content or "", existing_titles=payload.existing_titles
    )


def _as_uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _changed_files_from_steps(steps: list[dict[str, Any]]) -> list[str]:
    files: list[str] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        for path in _paths_from_step_args(step.get("args")):
            if path not in files:
                files.append(path)
    return files


def _changed_files_from_records(records: Any) -> list[str]:
    files: list[str] = []
    for item in records or []:
        value = item.get("path") if isinstance(item, dict) else item
        if isinstance(value, str) and value.strip() and value not in files:
            files.append(value.strip())
    return files


def _citation_paths(citations: Any) -> list[str]:
    paths: list[str] = []
    for item in citations or []:
        if not isinstance(item, dict):
            continue
        path = item.get("file_path") or item.get("path")
        if isinstance(path, str) and path.strip() and path not in paths:
            paths.append(path.strip())
    return paths


async def _finish_job(
    db: Any,
    job: MemoryJob,
    status: str,
    *,
    error: str = "",
    attempts: int | None = None,
) -> None:
    job.status = status
    job.error = (error or "")[:2000]
    job.finished_at = datetime.now(timezone.utc)
    if attempts is not None:
        job.attempts = attempts
    await db.commit()


async def run_extract_job(job_id: uuid.UUID) -> None:
    """执行一条 `extract_turn` 任务；失败只影响记忆，不影响聊天。"""
    async with SessionLocal() as db:
        job = await db.get(MemoryJob, job_id)
        if job is None or job.status not in {"pending", "running"}:
            return
        job.status = "running"
        job.started_at = job.started_at or datetime.now(timezone.utc)
        await db.commit()

        try:
            payload = dict(job.payload or {})
            conversation_id = _as_uuid(payload.get("conversation_id"))
            user_message_id = _as_uuid(payload.get("user_message_id"))
            assistant_message_id = _as_uuid(payload.get("assistant_message_id"))
            workspace = (
                await db.get(Workspace, job.workspace_id)
                if job.workspace_id is not None
                else None
            )
            assistant = (
                await db.get(Message, assistant_message_id)
                if assistant_message_id is not None
                else None
            )
            user = (
                await db.get(Message, user_message_id)
                if user_message_id is not None
                else None
            )
            conversation = (
                await db.get(Conversation, conversation_id)
                if conversation_id is not None
                else None
            )
            if workspace is None or assistant is None:
                await _finish_job(db, job, "skipped", error="missing source")
                return

            config = current_ai()
            if settings.memory_extract_model:
                config = replace(config, llm_model=settings.memory_extract_model)
            gateway = LLMGateway(config)
            if not gateway.configured:
                await _finish_job(db, job, "skipped", error="llm_not_configured")
                return

            steps = list(assistant.steps or [])
            # 优先用逐轮快照记录的真实改动，旧消息再退回工具参数里的路径。
            changed_files = _changed_files_from_records(
                assistant.changed_files
            ) or _changed_files_from_steps(steps)
            citations = _citation_paths(assistant.citations)
            extraction = ExtractionInput(
                user_message=user.content if user is not None else "",
                assistant_message=assistant.content,
                steps=steps,
                changed_files=changed_files,
                citations=citations,
                summary=conversation.summary if conversation is not None else "",
                existing_titles=await memory_store.existing_titles(
                    db, workspace.id
                ),
            )
            if not should_extract(
                user_message=extraction.user_message,
                assistant_message=extraction.assistant_message,
                steps=extraction.steps,
                changed_files=extraction.changed_files,
                user_requested="/remember" in extraction.user_message,
            ):
                await _finish_job(db, job, "skipped", error="heuristic")
                return

            drafts = await extract_observations(gateway, extraction)
            if drafts:
                await memory_store.persist_observations(
                    db,
                    workspace.id,
                    drafts,
                    source="auto",
                    conversation_id=conversation.id if conversation else None,
                    message_id=assistant.id,
                )
                await db.commit()
                try:
                    await memory_store.refresh_core_memory(
                        db, workspace.id, workspace.root_path
                    )
                    await db.commit()
                except Exception:
                    logger.warning(
                        "could not refresh core memory", exc_info=True
                    )
            await _finish_job(db, job, "done")
        except Exception as exc:
            logger.exception("memory extraction job %s failed", job_id)
            await db.rollback()
            failed = await db.get(MemoryJob, job_id)
            if failed is not None:
                await _finish_job(
                    db,
                    failed,
                    "failed",
                    error=str(exc),
                    attempts=(failed.attempts or 0) + 1,
                )


async def schedule_turn_extraction(
    *,
    workspace_id: uuid.UUID | None,
    conversation_id: uuid.UUID,
    user_message_id: uuid.UUID,
    assistant_message_id: uuid.UUID,
    root: str,
) -> uuid.UUID | None:
    """回答落库后调用；只负责入队和调度，不阻塞响应。"""
    if not settings.memory_v2_enabled or not settings.memory_auto_extract_enabled:
        return None
    if workspace_id is None:
        return None
    async with SessionLocal() as db:
        job = await memory_store.enqueue_job(
            db,
            workspace_id,
            "extract_turn",
            {
                "conversation_id": str(conversation_id),
                "user_message_id": str(user_message_id),
                "assistant_message_id": str(assistant_message_id),
                "root": root,
            },
            dedupe_key=f"extract_turn:{assistant_message_id}",
        )
        await db.commit()
        job_id = job.id
    try:
        asyncio.create_task(run_extract_job(job_id))
    except RuntimeError:
        logger.debug("no running loop for memory extraction job")
    return job_id


async def recover_pending_jobs(limit: int = 20) -> None:
    """启动时恢复未完成的提取任务。"""
    if not settings.memory_v2_enabled:
        return
    jobs: list[uuid.UUID] = []
    async with SessionLocal() as db:
        rows = (
            await db.scalars(
                select(MemoryJob)
                .where(MemoryJob.status.in_(["pending", "running"]))
                .order_by(MemoryJob.created_at)
                .limit(limit)
            )
        ).all()
        now = datetime.now(timezone.utc)
        retired_changed = False
        for row in rows:
            if row.kind == "extract_run":
                # extract_run 历史任务类型已随 AgentRun episode 退役，置为 done 安全跳过。
                logger.debug(
                    "extract_run 历史任务类型已随 AgentRun episode 退役而跳过 (job_id=%s)",
                    row.id,
                )
                row.status = "done"
                row.error = "retired: extract_run episode 已退役"
                row.finished_at = now
                retired_changed = True
            else:
                jobs.append(row.id)
        if retired_changed:
            await db.commit()
    for job_id in jobs:
        asyncio.create_task(run_extract_job(job_id))
