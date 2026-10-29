#!/usr/bin/env python
"""一键验收检查：测试、构建、示例仓库状态、后端健康。

用法：

    python scripts/verify_all.py
    python scripts/verify_all.py --skip-build     # 只跑后端测试与状态检查
    python scripts/verify_all.py --base-url http://127.0.0.1:8000

每一项独立执行，失败不中断，最后统一汇总并以非零码退出。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"

# Windows 控制台默认 GBK，构建输出里的 ✓ 等字符会让 print 抛 UnicodeEncodeError。
for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")

results: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}{(' · ' + detail) if detail else ''}")


def python_exe() -> str:
    for candidate in (BACKEND / ".venv/Scripts/python.exe", BACKEND / ".venv/bin/python"):
        if candidate.exists():
            return str(candidate)
    return sys.executable


def _resolve(command: list[str]) -> list[str]:
    """Windows 上 npm / npx 是 .cmd，CreateProcess 不能直接启动批处理。"""
    executable = shutil.which(command[0]) or command[0]
    if os.name == "nt" and executable.lower().endswith((".cmd", ".bat")):
        comspec = os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe")
        return [comspec, "/d", "/c", executable, *command[1:]]
    return [executable, *command[1:]]


def run(name: str, command: list[str], cwd: Path, timeout: int = 600) -> None:
    try:
        completed = subprocess.run(
            _resolve(command),
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            shell=False,
        )
    except FileNotFoundError as exc:
        record(name, False, f"command not found: {exc}")
        return
    except subprocess.TimeoutExpired:
        record(name, False, f"timeout after {timeout}s")
        return

    if completed.returncode == 0:
        tail = (completed.stdout or "").strip().splitlines()[-1:] or [""]
        record(name, True, tail[0][:100])
        return
    detail = (completed.stderr or completed.stdout or "").strip().splitlines()
    record(name, False, (detail[-1] if detail else f"exit {completed.returncode}")[:160])


def check_examples_clean() -> None:
    try:
        completed = subprocess.run(
            ["git", "status", "--porcelain", "--", "examples/"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        record("examples clean", False, str(exc)[:120])
        return
    dirty = [line for line in completed.stdout.splitlines() if line.strip()]
    record(
        "examples clean",
        not dirty,
        "no changes" if not dirty else f"{len(dirty)} file(s) changed — run: git checkout -- examples/",
    )


def check_health(base_url: str) -> None:
    try:
        with urllib.request.urlopen(f"{base_url}/api/health", timeout=5) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
        record("backend health", False, f"{base_url} unreachable: {exc}")
        return

    ok = payload.get("status") == "ok" and payload.get("database") == "up"
    record("backend health", ok, f"db={payload.get('database')} llm={payload.get('llm_configured')}")

    embedding = payload.get("embedding_model") or payload.get("embedding_provider") or "unknown"
    record("embedding configured", bool(payload.get("embedding_model")), str(embedding))


def main() -> int:
    parser = argparse.ArgumentParser(description="CodeHive 一键验收")
    parser.add_argument("--skip-build", action="store_true", help="跳过前端构建")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()

    run("backend tests", [python_exe(), "-m", "pytest", "-q"], BACKEND)
    run("frontend typecheck", ["npx", "tsc", "--noEmit"], FRONTEND, timeout=300)
    if not args.skip_build:
        run("frontend build", ["npm", "run", "build"], FRONTEND, timeout=600)

    check_examples_clean()
    check_health(args.base_url)

    failed = [item for item in results if not item[1]]
    print("\n" + "-" * 60)
    print(f"总计 {len(results)} 项，通过 {len(results) - len(failed)} 项，失败 {len(failed)} 项")
    for name, _, detail in failed:
        print(f"  FAIL {name}: {detail}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
