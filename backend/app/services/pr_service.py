"""从 AgentRun 生成 PR 草稿，并在用户确认后调用 GitHub CLI 创建 PR。

只做“草稿 → gh pr create”，不自动 push、不自动 merge；分支必须已经提交并推送，
且当前工作区的 origin 指向 GitHub。CI 状态展示不在这个服务里。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

from app.core.errors import AppError
from app.kb.patch import diff_file_changes
from app.models.agent import AgentRun
from app.models.workspace import Workspace
from app.services import git_service

PR_URL_RE = re.compile(r"https?://\S+/pull/(\d+)")
GH_TIMEOUT_SECONDS = 120
GH_CHECKS_TIMEOUT_SECONDS = 60
FINAL_CHECKS = {
    "SUCCESS",
    "FAILURE",
    "NEUTRAL",
    "CANCELLED",
    "SKIPPED",
    "TIMED_OUT",
    "ACTION_REQUIRED",
}
PENDING_CHECKS = {"PENDING", "QUEUED", "IN_PROGRESS", "WAITING"}


def _text(value: Any, limit: int = 500) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


def _patch(run: AgentRun) -> dict[str, Any]:
    patch = (run.result or {}).get("patch")
    return patch if isinstance(patch, dict) else {}


def _patch_files(run: AgentRun) -> list[str]:
    patch = _patch(run)
    diff = str(patch.get("diff") or "")
    files = (
        [item["path"] for item in diff_file_changes(diff)]
        if diff
        else [str(item) for item in (patch.get("files") or [])]
    )
    result: list[str] = []
    for path in files:
        if path and path not in result:
            result.append(path)
    return result


def pr_title(run: AgentRun) -> str:
    spec = (run.result or {}).get("spec") or {}
    raw = spec.get("goal") if isinstance(spec, dict) else ""
    title = " ".join(str(raw or run.goal or "").split())[:72]
    return title or f"CodeHive run {str(run.id)[:8]}"


def build_pr_body(run: AgentRun) -> str:
    result = run.result or {}
    spec = result.get("spec") if isinstance(result.get("spec"), dict) else {}
    lines: list[str] = []

    goal = _text(spec.get("goal") or run.goal)
    if goal:
        lines += ["## 目标", goal, ""]

    acceptance = spec.get("acceptance") or []
    if isinstance(acceptance, list) and acceptance:
        lines.append("## 验收")
        for item in acceptance[:20]:
            if not isinstance(item, dict):
                continue
            behavior = _text(item.get("behavior"))
            test = _text(item.get("test"), 200)
            if behavior:
                suffix = f" — `{test}`" if test else ""
                lines.append(f"- [ ] {behavior}{suffix}")
        lines.append("")

    files = _patch_files(run)
    if files:
        lines += ["## 改动文件"]
        lines += [f"- `{path}`" for path in files[:50]]
        lines.append("")

    report = result.get("test_report") or {}
    if isinstance(report, dict) and report:
        status = _text(report.get("status"), 64) or "unknown"
        passed = "通过" if report.get("passed") else "未通过"
        lines += [
            "## 测试",
            f"- 状态：{status} · {passed}",
        ]
        if report.get("exit_code") is not None:
            lines.append(f"- exit code：{report.get('exit_code')}")
        lines.append("")

    review = result.get("review") or {}
    if isinstance(review, dict) and review:
        lines.append("## 评审")
        verdict = _text(review.get("verdict"), 64)
        if verdict:
            lines.append(f"- 结论：{verdict}")
        findings = review.get("findings") or []
        if isinstance(findings, list):
            for finding in findings[:10]:
                if isinstance(finding, dict):
                    issue = _text(finding.get("issue"))
                    if issue:
                        lines.append(f"- {issue}")
        lines.append("")

    lines.append(f"Run: `{run.id}`")
    return "\n".join(lines).strip()


def _note(run: AgentRun, files: list[str], applied: bool, remote: str, gh: str) -> str:
    if not files:
        return "这次运行没有可提交的 patch"
    if not applied:
        return "改动尚未应用；先应用 diff、提交并推送后再创建 PR"
    if not remote:
        return "工作区没有 origin 远程仓库"
    if not gh:
        return "未安装 GitHub CLI (gh)"
    return "创建前请先提交并推送当前分支；CodeHive 不会自动 push 或 merge"


async def build_pr_draft(run: AgentRun, workspace: Workspace) -> dict[str, Any]:
    root = Path(workspace.root_path)
    files = _patch_files(run)
    applied = bool((run.result or {}).get("applied"))
    branch = await git_service.branch_name(root)
    base = await git_service.default_base(root)
    remote = await git_service.remote_url(root)
    gh = shutil.which("gh") or ""
    pr = (run.result or {}).get("pr") or {}
    pr_url = str(pr.get("url") or "") if isinstance(pr, dict) else ""
    pr_number = pr.get("number") if isinstance(pr, dict) else None
    return {
        "title": pr_title(run),
        "body": build_pr_body(run),
        "branch": branch,
        "base": base,
        "remote": remote,
        "files": files,
        "can_create": bool(gh and remote and applied and files),
        "note": _note(run, files, applied, remote, gh),
        "pr_url": pr_url,
        "pr_number": pr_number if isinstance(pr_number, int) else None,
    }


def _parse_pr(stdout: str) -> tuple[str, int | None]:
    match = PR_URL_RE.search(stdout)
    if not match:
        return "", None
    url = match.group(0).rstrip(").,;")
    number_match = re.search(r"/pull/(\d+)", url)
    return url, int(number_match.group(1)) if number_match else None


def build_pr_create_args(
    title: str,
    body: str,
    base: str,
    branch: str,
    draft: bool = False,
) -> list[str]:
    args = [
        "pr",
        "create",
        "--title",
        title.strip()[:200],
        "--body",
        body,
        "--base",
        base,
        # 显式指定 head：浅克隆或未设置 upstream 时 gh 无法自动推断当前分支。
        "--head",
        branch,
    ]
    if draft:
        args.append("--draft")
    return args


async def create_pull_request(
    run: AgentRun,
    workspace: Workspace,
    title: str,
    body: str,
    base: str,
    draft: bool = False,
) -> dict[str, Any]:
    if not (run.result or {}).get("applied"):
        raise AppError(409, "patch_not_applied", "改动尚未应用，不能创建 PR")
    if not _patch_files(run):
        raise AppError(409, "no_patch", "这次运行没有可提交的 patch")
    if shutil.which("gh") is None:
        raise AppError(400, "gh_missing", "未安装 GitHub CLI (gh)")
    root = Path(workspace.root_path)
    remote = await git_service.remote_url(root)
    if not remote:
        raise AppError(400, "no_remote", "工作区没有 origin 远程仓库")
    branch = await git_service.branch_name(root)
    if not branch or branch == "HEAD":
        raise AppError(400, "no_branch", "当前不是命名分支")
    base_ref = (base or "main").strip()
    if base_ref.startswith("-") or not git_service.REF_PATTERN.match(base_ref):
        raise AppError(400, "invalid_git_base", "invalid PR base")

    args = build_pr_create_args(
        title.strip()[:200] or pr_title(run), body, base_ref, branch, draft
    )
    environment = os.environ.copy()
    environment["GH_PROMPT_DISABLED"] = "1"
    process = await asyncio.create_subprocess_exec(
        "gh",
        *args,
        cwd=str(root),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=environment,
    )
    try:
        stdout, stderr = await asyncio.wait_for(
            process.communicate(), timeout=GH_TIMEOUT_SECONDS
        )
    except asyncio.TimeoutError as exc:
        process.kill()
        await process.wait()
        raise AppError(504, "pr_timeout", "gh pr create timed out") from exc
    if process.returncode != 0:
        message = stderr.decode("utf-8", "replace").strip()
        raise AppError(
            400, "pr_create_failed", (message or "gh pr create failed")[:500]
        )
    url, number = _parse_pr(stdout.decode("utf-8", "replace"))
    if not url:
        raise AppError(502, "pr_url_missing", "gh did not return a pull request URL")
    return {"url": url, "number": number, "branch": branch}


def parse_pr_checks(payload: Any) -> list[dict[str, str]]:
    if not isinstance(payload, list):
        return []
    checks: list[dict[str, str]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        name = _text(item.get("name"), 200)
        if not name:
            continue
        state = str(item.get("state") or "").upper()
        conclusion = state.lower() if state in FINAL_CHECKS else ""
        status = (
            "completed"
            if conclusion
            else "in_progress"
            if state in PENDING_CHECKS
            else state.lower()
        )
        checks.append(
            {
                "name": name,
                "status": status,
                "conclusion": conclusion,
                "url": str(item.get("link") or ""),
                "started_at": str(item.get("startedAt") or ""),
                "completed_at": str(item.get("completedAt") or ""),
            }
        )
    return checks


async def get_pr_checks(run: AgentRun, workspace: Workspace) -> dict[str, Any]:
    pr = (run.result or {}).get("pr") or {}
    url = str(pr.get("url") or "") if isinstance(pr, dict) else ""
    if not url:
        return {
            "available": False,
            "url": "",
            "checks": [],
            "note": "还没有创建 PR",
        }
    if shutil.which("gh") is None:
        return {
            "available": False,
            "url": url,
            "checks": [],
            "note": "未安装 GitHub CLI (gh)",
        }
    environment = os.environ.copy()
    environment["GH_PROMPT_DISABLED"] = "1"
    try:
        process = await asyncio.create_subprocess_exec(
            "gh",
            "pr",
            "checks",
            url,
            "--json",
            "name,state,link,startedAt,completedAt",
            cwd=workspace.root_path or None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=environment,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(), timeout=GH_CHECKS_TIMEOUT_SECONDS
            )
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            return {
                "available": False,
                "url": url,
                "checks": [],
                "note": "读取 CI 状态超时",
            }
    except OSError as exc:
        return {
            "available": False,
            "url": url,
            "checks": [],
            "note": str(exc)[:300],
        }

    text = stdout.decode("utf-8", "replace").strip()
    if text:
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, list):
            checks = parse_pr_checks(payload)
            return {
                "available": True,
                "url": url,
                "checks": checks,
                "note": "" if checks else "还没有 CI 检查",
            }
    message = stderr.decode("utf-8", "replace").strip()
    return {
        "available": False,
        "url": url,
        "checks": [],
        "note": (message or "无法读取 CI 状态")[:300],
    }
