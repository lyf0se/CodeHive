#!/usr/bin/env python
"""Smoke-test a running CodeHive backend against a bundled example.

Usage:
    backend/.venv/Scripts/python.exe scripts/e2e_check.py
    backend/.venv/Scripts/python.exe scripts/e2e_check.py --project examples/sample-java
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]


def fail(message: str) -> None:
    print(f"\n[FAIL] {message}")
    sys.exit(1)


def step(message: str) -> None:
    print(f"[e2e] {message}")


def poll(client: httpx.Client, url: str, done: set[str], timeout: float = 240.0) -> dict:
    deadline = time.time() + timeout
    last_phase = None
    while time.time() < deadline:
        payload = client.get(url).json()
        status = payload.get("status")
        phase = (payload.get("stats") or {}).get("phase")
        if phase != last_phase:
            print(f"      status={status} phase={phase}")
            last_phase = phase
        if status in done:
            return payload
        if status == "failed":
            fail(f"job failed: {payload.get('error_message') or payload}")
        time.sleep(1.5)
    fail(f"timed out waiting for {url}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000/api")
    parser.add_argument("--project", default=str(ROOT / "examples" / "sample-python"))
    parser.add_argument("--name", default="")
    args = parser.parse_args()

    project = Path(args.project).resolve()
    name = args.name or f"e2e-{project.name}"
    client = httpx.Client(base_url=args.base_url, timeout=120.0)

    health = client.get("/health")
    health.raise_for_status()
    payload = health.json()
    step(f"health: {payload['status']} · db={payload['database']} · llm={payload['llm_configured']}")
    if payload["database"] != "up":
        fail("database is not reachable")

    step(f"register workspace: {project}")
    response = client.post("/workspaces/local", json={"path": str(project), "name": name})
    if response.status_code == 409:
        workspaces = client.get("/workspaces").json()
        target = os.path.normcase(str(project))
        match = next(
            (item for item in workspaces if os.path.normcase(item["root_path"]) == target),
            None,
        )
        if match is None:
            fail(f"workspace already exists but was not found: {response.text}")
        workspace = match
        step(f"reusing workspace {workspace['id']}")
    else:
        response.raise_for_status()
        workspace = response.json()

    workspace_id = workspace["id"]

    step("start index")
    response = client.post(f"/workspaces/{workspace_id}/index", json={"force": True})
    if response.status_code == 409:
        jobs = client.get(f"/workspaces/{workspace_id}/index/jobs").json()
        if not jobs:
            fail("index conflict but no job found")
        job = jobs[0]
    else:
        response.raise_for_status()
        job = response.json()

    job = poll(
        client,
        f"/workspaces/{workspace_id}/index/jobs/{job['id']}",
        {"completed", "failed"},
    )
    if job["status"] != "completed":
        fail(f"index failed: {job.get('error_message')}")

    stats = client.get(f"/workspaces/{workspace_id}/index").json()
    step(
        f"index: files={stats['files']} symbols={stats['symbols']} "
        f"chunks={stats['chunks']} relations={stats['relations']}"
    )
    if stats["symbols"] <= 0 or stats["chunks"] <= 0:
        fail("index produced no symbols or chunks")

    tree = client.get(f"/workspaces/{workspace_id}/tree", params={"path": "", "depth": 1})
    tree.raise_for_status()
    node = tree.json()
    if not node.get("children"):
        fail("file tree is empty")
    step(f"tree: {len(node['children'])} root entries")

    if project.name.endswith("java"):
        order_service = next(project.rglob("OrderService.java"), None)
        if order_service is None:
            fail(f"OrderService.java not found under {project}")
        target_file = order_service.relative_to(project).as_posix()
    else:
        target_file = "app/service.py"
    file_response = client.get(
        f"/workspaces/{workspace_id}/file", params={"path": target_file}
    )
    file_response.raise_for_status()
    if "class OrderService" not in file_response.json()["content"]:
        fail(f"unexpected content for {target_file}")
    step(f"file read: {target_file}")

    hits = client.get(
        f"/workspaces/{workspace_id}/search", params={"q": "order discount", "top_k": 5}
    )
    hits.raise_for_status()
    hit_rows = hits.json()
    if not hit_rows:
        fail("hybrid search returned no hits")
    step(f"search: {len(hit_rows)} hits, top={hit_rows[0]['path']}:{hit_rows[0]['start_line']}")

    chat = client.post(
        f"/workspaces/{workspace_id}/chat",
        json={"message": "订单折扣是在哪里计算的？", "top_k": 6},
    )
    chat.raise_for_status()
    chat_payload = chat.json()
    if not chat_payload.get("citations"):
        fail("chat answer has no citations")
    if not chat_payload.get("content"):
        fail("chat answer is empty")
    step(f"chat: {len(chat_payload['citations'])} citations")

    step("agent run")
    run_response = client.post(
        f"/workspaces/{workspace_id}/agent-runs",
        json={"goal": "分析下单流程中的并发风险，并指出需要修改的位置", "task_type": "analysis"},
    )
    run_response.raise_for_status()
    run = run_response.json()
    detail = poll(client, f"/agent-runs/{run['id']}", {"completed", "failed", "cancelled"})
    if detail["status"] != "completed":
        fail(f"agent run did not complete: {detail['status']} {detail.get('result')}")
    if len(detail["steps"]) < 4:
        fail(f"expected at least 4 agent steps, got {len(detail['steps'])}")
    step(
        f"agent: {len(detail['steps'])} steps, "
        f"{len(detail['result'].get('citations', []))} citations, "
        f"verdict={detail['result'].get('review', {}).get('verdict')}"
    )

    step("sandbox test run")
    test_response = client.post(
        f"/workspaces/{workspace_id}/tests/run",
        json={"timeout_seconds": 180},
    )
    test_response.raise_for_status()
    test = test_response.json()
    step(f"tests: status={test['status']} exit={test['exit_code']} {test.get('summary')}")
    if test["status"] != "passed":
        fail(f"test run failed: {test.get('stderr')}\n{test.get('stdout')}")
    if not test["summary"].get("passed"):
        fail(f"test summary could not be parsed: {test.get('stdout')}")

    overview = client.get("/metrics/overview", params={"workspace_id": workspace_id})
    overview.raise_for_status()
    metrics = overview.json()
    step(
        f"metrics: runs={metrics['runs']['total']} tests={metrics['tests']['total']} "
        f"languages={metrics['languages']}"
    )

    print("\n[e2e] PASS — workspace, index, tree, search, chat, agent, tests, metrics")
    print(f"[e2e] open http://localhost:5173/w/{workspace_id}/overview")


if __name__ == "__main__":
    main()
