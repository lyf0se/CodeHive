"""受影响测试：改动文件 → 反向依赖闭包 → 测试文件。

只沿已解析的 import / 符号关系走；未解析边不会让结果看起来更完整。
与 CodeGraph 的 `codegraph affected` 同一思路，但复用 CodeHive 的快照索引。
"""

from __future__ import annotations

import uuid
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.kb.registry import plugin_for_path
from app.models.index import FileImport, Relation, RepoFile, Symbol

MAX_DEPTH = 5
MAX_TESTS = 200


@dataclass(slots=True)
class AffectedTest:
    path: str
    distance: int
    via: str


def normalize_path(value: str) -> str:
    normalized = str(value or "").strip().replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized.strip("/")


def is_test_file(path: str) -> bool:
    plugin = plugin_for_path(path)
    if plugin is not None:
        return plugin.is_test_file(path)
    normalized = normalize_path(path)
    name = PurePosixPath(normalized).name
    return (
        "/tests/" in f"/{normalized}"
        or normalized.startswith("tests/")
        or name.startswith("test_")
        or name.endswith("_test.py")
        or name.endswith("Test.java")
        or "/src/test/" in f"/{normalized}"
    )


def _relative_to_root(raw: str, root: Path | None) -> str:
    value = normalize_path(raw)
    if not value:
        return ""
    candidate = Path(raw.replace("\\", "/"))
    if candidate.is_absolute() and root is not None:
        try:
            value = normalize_path(str(candidate.resolve().relative_to(root.resolve())))
        except (OSError, ValueError):
            return normalize_path(raw)
    if ".." in PurePosixPath(value).parts:
        return ""
    return value


async def analyse(
    db: AsyncSession,
    index_job_id: uuid.UUID,
    root: Path | None,
    changed_paths: Sequence[str],
    depth: int = 3,
) -> dict[str, Any]:
    depth = max(1, min(int(depth or 3), MAX_DEPTH))
    files = list(
        (await db.execute(select(RepoFile).where(RepoFile.index_job_id == index_job_id))).scalars()
    )
    file_by_id = {file.id: file for file in files}
    file_by_path = {normalize_path(file.path): file for file in files}

    changed: list[uuid.UUID] = []
    unmatched: list[str] = []
    for raw in changed_paths:
        normalized = _relative_to_root(raw, root)
        if not normalized:
            unmatched.append(str(raw))
            continue
        file = file_by_path.get(normalized)
        if file is None:
            unmatched.append(str(raw))
            continue
        if file.id not in changed:
            changed.append(file.id)

    if not changed:
        return {
            "index_job_id": index_job_id,
            "changed": [],
            "unmatched": unmatched,
            "tests": [],
            "truncated": False,
            "depth": depth,
        }

    symbol_files = dict(
        (
            await db.execute(
                select(Symbol.id, Symbol.file_id).where(Symbol.index_job_id == index_job_id)
            )
        ).all()
    )
    reverse: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    import_rows = (
        await db.execute(
            select(FileImport.file_id, FileImport.target_file_id).where(
                FileImport.index_job_id == index_job_id,
                FileImport.target_file_id.is_not(None),
            )
        )
    ).all()
    for source_file, target_file in import_rows:
        if target_file is not None and source_file != target_file:
            reverse[target_file].add(source_file)
    relation_rows = (
        await db.execute(
            select(Relation.source_symbol_id, Relation.target_symbol_id).where(
                Relation.index_job_id == index_job_id,
                Relation.target_symbol_id.is_not(None),
            )
        )
    ).all()
    for source_symbol, target_symbol in relation_rows:
        source_file = symbol_files.get(source_symbol)
        target_file = symbol_files.get(target_symbol)
        if source_file and target_file and source_file != target_file:
            reverse[target_file].add(source_file)

    tests: dict[str, AffectedTest] = {}
    for file_id in changed:
        file = file_by_id.get(file_id)
        if file is not None and is_test_file(file.path):
            tests[file.path] = AffectedTest(path=file.path, distance=0, via=file.path)

    visited = set(changed)
    queue: deque[tuple[uuid.UUID, int, str]] = deque(
        (file_id, 0, file_by_id[file_id].path if file_id in file_by_id else "")
        for file_id in changed
    )
    while queue:
        current, distance, via = queue.popleft()
        if distance >= depth:
            continue
        for dependency in sorted(reverse.get(current, ()), key=str):
            if dependency in visited:
                continue
            visited.add(dependency)
            file = file_by_id.get(dependency)
            if file is None:
                continue
            if is_test_file(file.path):
                tests[file.path] = AffectedTest(
                    path=file.path,
                    distance=distance + 1,
                    via=via,
                )
            queue.append((dependency, distance + 1, file.path))

    ordered = sorted(tests.values(), key=lambda item: (item.distance, item.path))
    return {
        "index_job_id": index_job_id,
        "changed": [file_by_id[file_id].path for file_id in changed if file_id in file_by_id],
        "unmatched": unmatched,
        "tests": [
            {"path": item.path, "distance": item.distance, "via": item.via}
            for item in ordered[:MAX_TESTS]
        ],
        "truncated": len(ordered) > MAX_TESTS,
        "depth": depth,
    }


def runner_target(tests: Sequence[dict[str, Any]], language: str) -> str | None:
    """把受影响测试收窄成一个沙箱 target；收不窄就返回 None（跑全量）。"""
    paths = [normalize_path(str(item.get("path") or "")) for item in tests]
    paths = [path for path in paths if path]
    if not paths:
        return None
    if language == "java":
        return PurePosixPath(paths[0]).stem if len(paths) == 1 else None
    if len(paths) == 1:
        return paths[0]
    parents = [str(PurePosixPath(path).parent) for path in paths]
    common = parents[0]
    for parent in parents[1:]:
        while common and not (parent == common or parent.startswith(common + "/")):
            common = str(PurePosixPath(common).parent)
            if common == ".":
                break
    return common if common and common != "." else None
