"""Phase 2 验证与闭环能力单元测试。

覆盖：
1. L1 自动 CLI 诊断（check_file_diagnostics_async、探测与缓存、ruff/pyright/eslint、静默降级）；
2. L2 测试报错降噪（summarize_test_failure 的多工具解析、噪音过滤、稳定指纹与预算截断）；
3. VerificationTracker（脏状态追踪、Doom Loop 熔断、单工具重复报错纠偏、交付软门禁）。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from app.agent.tools.diagnostics import (
    check_file_diagnostics,
    check_file_diagnostics_async,
    clear_diagnostics_cache,
    resolve_diagnostic_tool,
)
from app.agent.tools.verification import VerificationTracker, summarize_test_failure


class _FakeProcess:
    """用于模拟 asyncio.subprocess.Process 的轻量替身。"""

    def __init__(
        self,
        *,
        stdout: bytes = b"",
        stderr: bytes = b"",
        returncode: int = 0,
        timeout: bool = False,
    ) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode
        self._timeout = timeout
        self.killed = False

    async def communicate(self) -> tuple[bytes, bytes]:
        if self._timeout:
            await asyncio.sleep(5)
        return self._stdout, self._stderr

    def kill(self) -> None:
        self.killed = True


@pytest.fixture(autouse=True)
def _reset_diag_cache() -> Any:
    clear_diagnostics_cache()
    yield
    clear_diagnostics_cache()


def test_sync_check_file_diagnostics_backward_compatible() -> None:
    py_errs = check_file_diagnostics("broken.py", "def f(\n    pass\n")
    assert len(py_errs) == 1
    assert py_errs[0]["severity"] == "error"
    assert py_errs[0]["source"] == "ast"
    assert check_file_diagnostics("ok.py", "def f():\n    return 1\n") == []

    json_errs = check_file_diagnostics("cfg.json", '{"a": 1,}')
    assert len(json_errs) == 1
    assert json_errs[0]["source"] == "json"
    assert check_file_diagnostics("ok.json", '{"a": 1}') == []


async def test_diagnostics_async_short_circuits_on_syntax_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "bad.py"
    bad_code = "def broken(\n    return 1\n"
    target.write_text(bad_code, encoding="utf-8")

    called = False

    async def fake_exec(*_args: Any, **_kwargs: Any) -> _FakeProcess:
        nonlocal called
        called = True
        return _FakeProcess()

    monkeypatch.setattr("app.agent.tools.diagnostics.asyncio.create_subprocess_exec", fake_exec)

    diags = await check_file_diagnostics_async(target, bad_code, root=tmp_path)
    assert called is False
    assert len(diags) == 1
    assert diags[0]["source"] == "ast"
    assert diags[0]["severity"] == "error"


async def test_diagnostics_async_ruff_filters_warnings_and_caps_at_10(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_ruff = tmp_path / ".venv" / "bin" / "ruff"
    fake_ruff.parent.mkdir(parents=True, exist_ok=True)
    fake_ruff.write_text("", encoding="utf-8")

    target = tmp_path / "app.py"
    code = "x = 1\n"
    target.write_text(code, encoding="utf-8")

    payload: list[dict[str, Any]] = [
        {
            "code": "W291",
            "severity": "warning",
            "message": "Trailing whitespace",
            "location": {"row": 1, "column": 5},
        }
    ]
    for idx in range(12):
        payload.append(
            {
                "code": f"F82{idx}",
                "severity": "error",
                "message": f"Undefined name var_{idx}",
                "location": {"row": idx + 1, "column": 1},
            }
        )

    recorded_cmds: list[tuple[Any, ...]] = []

    async def fake_exec(*args: Any, **_kwargs: Any) -> _FakeProcess:
        recorded_cmds.append(args)
        return _FakeProcess(
            stdout=json.dumps(payload).encode("utf-8"),
            returncode=1,
        )

    monkeypatch.setattr("app.agent.tools.diagnostics.shutil.which", lambda _name: None)
    monkeypatch.setattr("app.agent.tools.diagnostics.asyncio.create_subprocess_exec", fake_exec)

    diags = await check_file_diagnostics_async(target, code, root=tmp_path)

    assert len(recorded_cmds) == 1
    cmd = list(recorded_cmds[0])
    assert cmd[0] == str(fake_ruff)
    assert cmd[1:5] == ["check", "--output-format", "json", "--no-fix"]
    assert cmd[5] == str(target.resolve())

    # warning 必须被过滤，且超过 10 条 error 被截断至 10 条
    assert len(diags) == 10
    assert all(d["severity"] == "error" for d in diags)
    assert all(d["source"] == "ruff" for d in diags)
    assert diags[0]["code"] == "F820"
    assert diags[0]["line"] == 1
    assert diags[0]["col"] == 1
    assert "Trailing whitespace" not in str(diags)


async def test_diagnostics_async_pyright_fallback_filters_errors_and_converts_coords(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_pyright = tmp_path / ".venv" / "Scripts" / "pyright.exe"
    fake_pyright.parent.mkdir(parents=True, exist_ok=True)
    fake_pyright.write_text("", encoding="utf-8")

    target = tmp_path / "typed.py"
    code = "a: int = 'bad'\n"
    target.write_text(code, encoding="utf-8")

    pyright_output = {
        "generalDiagnostics": [
            {
                "severity": "information",
                "message": "Unused note",
                "range": {"start": {"line": 0, "character": 0}},
            },
            {
                "severity": "error",
                "message": "Type 'Literal[\"bad\"]' is not assignable to type 'int'",
                "range": {"start": {"line": 0, "character": 9}},
                "rule": "reportAssignmentType",
            },
        ]
    }

    async def fake_exec(*args: Any, **_kwargs: Any) -> _FakeProcess:
        assert list(args) == [str(fake_pyright), "--outputjson", str(target.resolve())]
        return _FakeProcess(stdout=json.dumps(pyright_output).encode("utf-8"), returncode=1)

    monkeypatch.setattr("app.agent.tools.diagnostics.shutil.which", lambda _name: None)
    monkeypatch.setattr("app.agent.tools.diagnostics.asyncio.create_subprocess_exec", fake_exec)

    diags = await check_file_diagnostics_async(target, code, root=tmp_path)
    assert len(diags) == 1
    assert diags[0] == {
        "line": 1,
        "col": 10,
        "severity": "error",
        "message": "Type 'Literal[\"bad\"]' is not assignable to type 'int'",
        "source": "pyright",
        "code": "reportAssignmentType",
    }


async def test_diagnostics_async_eslint_extracts_severity_2_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_eslint = tmp_path / "node_modules" / ".bin" / "eslint.cmd"
    fake_eslint.parent.mkdir(parents=True, exist_ok=True)
    fake_eslint.write_text("", encoding="utf-8")

    target = tmp_path / "src" / "index.tsx"
    target.parent.mkdir(parents=True, exist_ok=True)
    code = "const x = unknownVar;\n"
    target.write_text(code, encoding="utf-8")

    eslint_output = [
        {
            "filePath": str(target),
            "messages": [
                {
                    "ruleId": "no-console",
                    "severity": 1,
                    "message": "Unexpected console statement.",
                    "line": 1,
                    "column": 1,
                },
                {
                    "ruleId": "no-undef",
                    "severity": 2,
                    "message": "'unknownVar' is not defined.",
                    "line": 1,
                    "column": 11,
                },
            ],
        }
    ]

    recorded: list[list[str]] = []

    async def fake_exec(*args: Any, **_kwargs: Any) -> _FakeProcess:
        recorded.append([str(a) for a in args])
        return _FakeProcess(stdout=json.dumps(eslint_output).encode("utf-8"), returncode=1)

    monkeypatch.setattr("app.agent.tools.diagnostics.shutil.which", lambda _name: None)
    monkeypatch.setattr("app.agent.tools.diagnostics.asyncio.create_subprocess_exec", fake_exec)

    diags = await check_file_diagnostics_async("src/index.tsx", code, root=tmp_path)
    assert recorded == [[str(fake_eslint), "--format", "json", "--no-color", str(target.resolve())]]
    assert diags == [
        {
            "line": 1,
            "col": 11,
            "severity": "error",
            "message": "'unknownVar' is not defined.",
            "source": "eslint",
            "code": "no-undef",
        }
    ]


async def test_diagnostics_async_degrades_gracefully_on_missing_timeout_and_bad_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "mod.py"
    code = "x = 1\n"
    target.write_text(code, encoding="utf-8")

    # 1. CLI 缺失时直接返回 []
    monkeypatch.setattr("app.agent.tools.diagnostics.shutil.which", lambda _name: None)
    assert await check_file_diagnostics_async(target, code, root=tmp_path) == []

    # 验证缓存命中后，即使 shutil.which 后续改变仍返回缓存结果，clear 后才重新探测
    which_calls = 0

    def fake_which(name: str) -> str | None:
        nonlocal which_calls
        which_calls += 1
        return f"/usr/bin/{name}" if name == "ruff" else None

    monkeypatch.setattr("app.agent.tools.diagnostics.shutil.which", fake_which)
    assert resolve_diagnostic_tool("ruff", root=tmp_path) is None  # 命中 None 缓存
    assert which_calls == 0

    clear_diagnostics_cache()
    assert resolve_diagnostic_tool("ruff", root=tmp_path) == "/usr/bin/ruff"
    assert which_calls == 1

    # 2. 超时静默降级并 kill 子进程
    timeout_proc = _FakeProcess(timeout=True)

    async def fake_timeout_exec(*_args: Any, **_kwargs: Any) -> _FakeProcess:
        return timeout_proc

    monkeypatch.setattr(
        "app.agent.tools.diagnostics.asyncio.create_subprocess_exec", fake_timeout_exec
    )
    assert await check_file_diagnostics_async(target, code, root=tmp_path, timeout_s=0.05) == []
    assert timeout_proc.killed is True

    # 3. 非法 JSON 静默降级
    async def fake_bad_json_exec(*_args: Any, **_kwargs: Any) -> _FakeProcess:
        return _FakeProcess(stdout=b"not-valid-json", returncode=2)

    monkeypatch.setattr(
        "app.agent.tools.diagnostics.asyncio.create_subprocess_exec", fake_bad_json_exec
    )
    assert await check_file_diagnostics_async(target, code, root=tmp_path) == []

    # 4. 启动 OSError 静默降级
    async def fake_os_error(*_args: Any, **_kwargs: Any) -> _FakeProcess:
        raise FileNotFoundError("missing binary")

    monkeypatch.setattr("app.agent.tools.diagnostics.asyncio.create_subprocess_exec", fake_os_error)
    assert await check_file_diagnostics_async(target, code, root=tmp_path) == []


def test_summarize_test_failure_pytest_filters_noise_and_stabilizes_fingerprint(
    tmp_path: Path,
) -> None:
    root_a = tmp_path / "run_a"
    root_b = tmp_path / "run_b"

    pytest_out_a = f"""
============================= test session starts =============================
platform linux -- Python 3.12.2, pytest-8.3.0
rootdir: {root_a}
collected 3 items

tests/test_calc.py .F.                                                 [100%]

================================== FAILURES ===================================
_________________________________ test_divide _________________________________

    def test_divide():
>       res = divide(10, 0)

{root_a}/tests/test_calc.py:14:
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _
{root_a}/app/calc.py:22: in divide
    return helper(a, b)
/usr/lib/python3.12/json/decoder.py:337: in decode
    obj, end = self.raw_decode(s)
{root_a}/.venv/lib/python3.12/site-packages/pydantic/main.py:193: in __init__
    pass
E   ZeroDivisionError: division by zero for <Calc at 0x7f1122334455>

=========================== short test summary info ===========================
FAILED tests/test_calc.py::test_divide - ZeroDivisionError: division by zero
========================= 1 failed, 2 passed in 0.14s =========================
"""

    pytest_out_b = f"""
============================= test session starts =============================
platform linux -- Python 3.12.2, pytest-8.3.0
rootdir: {root_b}
collected 3 items

tests/test_calc.py .F.                                                 [100%]

================================== FAILURES ===================================
_________________________________ test_divide _________________________________

    def test_divide():
>       res = divide(10, 0)

{root_b}/tests/test_calc.py:99:
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _
{root_b}/app/calc.py:88: in divide
    return helper(a, b)
/usr/lib/python3.12/json/decoder.py:337: in decode
    obj, end = self.raw_decode(s)
{root_b}/.venv/lib/python3.12/site-packages/pydantic/main.py:193: in __init__
    pass
E   ZeroDivisionError: division by zero for <Calc at 0x000001ABCDEF1234>

=========================== short test summary info ===========================
FAILED tests/test_calc.py::test_divide - ZeroDivisionError: division by zero
========================= 1 failed, 2 passed in 2.89s =========================
"""

    summary_a = summarize_test_failure(pytest_out_a, "", root=root_a)
    summary_b = summarize_test_failure(pytest_out_b, "", root=root_b)

    assert summary_a["failed_cases"] == ["tests/test_calc.py::test_divide"]
    assert summary_a["workspace_frames"] == ["tests/test_calc.py:14", "app/calc.py:22"]
    assert not any("site-packages" in frame for frame in summary_a["workspace_frames"])
    assert not any("python3.12/json" in frame for frame in summary_a["workspace_frames"])

    assert summary_a["error_fingerprint"] == summary_b["error_fingerprint"]
    assert "tests/test_calc.py::test_divide" in summary_a["compact_summary"]
    assert "ZeroDivisionError" in summary_a["compact_summary"]

    different_err = summarize_test_failure(
        "FAILED tests/test_calc.py::test_divide - ValueError: negative input",
        "",
        root=root_a,
    )
    assert different_err["error_fingerprint"] != summary_a["error_fingerprint"]


def test_summarize_test_failure_vitest_and_max_chars() -> None:
    vitest_stdout = """
 ❯ src/utils/format.test.ts (2 tests | 1 failed) 15ms
   ✓ formats currency
   × formats date 12ms
     → AssertionError: expected '2026-01-01' to be '2026/01/01'
       at src/utils/format.test.ts:14:25
       at Object.<anonymous> (/repo/src/utils/date.ts:8:12)
       at processTicksAndRejections (node:internal/process/task_queues:95:5)
       at /repo/node_modules/@vitest/runner/dist/index.js:123:11

 FAIL  src/utils/format.test.ts > formats date
AssertionError: expected '2026-01-01' to be '2026/01/01'
 ❯ src/utils/format.test.ts:14:25

 Test Files  1 failed (1)
      Tests  1 failed | 1 passed (2)
   Duration  312ms
"""
    summary = summarize_test_failure(vitest_stdout, "", root="/repo", max_chars=240)
    assert summary["failed_cases"] == ["src/utils/format.test.ts > formats date"]
    assert summary["workspace_frames"] == [
        "src/utils/format.test.ts:14",
        "src/utils/date.ts:8",
    ]
    assert not any("node_modules" in f for f in summary["workspace_frames"])
    assert not any("node:internal" in f for f in summary["workspace_frames"])
    assert len(summary["compact_summary"]) <= 240
    assert "src/utils/format.test.ts" in summary["compact_summary"]


def test_verification_tracker_edit_verify_and_doom_loop() -> None:
    tracker = VerificationTracker()
    assert tracker.verified_after_last_edit is True
    assert tracker.dirty_files == []

    tracker.record_edit(
        "app/calc.py",
        diagnostics=[
            {"line": 1, "col": 1, "severity": "warning", "message": "style", "source": "ruff"},
            {"line": 5, "col": 3, "severity": "error", "message": "Undefined x", "source": "ruff"},
        ],
    )
    tracker.record_edit("app/calc.py", diagnostics=[])
    assert tracker.dirty_files == ["app/calc.py"]
    assert tracker.verified_after_last_edit is False
    assert tracker.pending_diagnostics == {}

    # 1. 相同错误指纹连续 2 次触发熔断
    fail_1 = "FAILED tests/test_calc.py::test_add\nE   AssertionError: 1 != 2\nin 0.11s"
    fail_2 = "FAILED tests/test_calc.py::test_add\nE   AssertionError: 1 != 2\nin 0.98s"
    assert tracker.record_verification("run_tests", "pytest", ok=False, stdout=fail_1) is None
    nudge = tracker.record_verification("run_tests", "pytest", ok=False, stdout=fail_2)
    assert nudge is not None
    assert "Doom Loop" in nudge
    assert "read_file" in nudge
    assert "ask_user" in nudge

    # 2. 验证成功后重置计数并转净
    assert tracker.record_verification("run_tests", "pytest", ok=True, stdout="1 passed") is None
    assert tracker.verified_after_last_edit is True

    # 3. 不同错误连续 3 次触发总失败熔断
    diff_1 = "FAILED tests/test_a.py::test_1\nE   KeyError: 'a'"
    diff_2 = "FAILED tests/test_b.py::test_2\nE   TypeError: bad operand"
    diff_3 = "FAILED tests/test_c.py::test_3\nE   ValueError: invalid"
    assert tracker.record_verification("run_tests", "pytest", ok=False, stdout=diff_1) is None
    assert tracker.record_verification("run_tests", "pytest", ok=False, stdout=diff_2) is None
    nudge_diff = tracker.record_verification("run_tests", "pytest", ok=False, stdout=diff_3)
    assert nudge_diff is not None
    assert "连续失败 3 次" in nudge_diff


def test_verification_tracker_tool_errors_and_soft_completion_nudge() -> None:
    tracker = VerificationTracker()

    # 未改任何文件时软门禁不提醒
    assert tracker.soft_completion_nudge() is None

    # 同一工具同一目标连续报错 3 次触发纠偏
    assert tracker.record_tool_error("edit_file", "app/foo.py", "old_string not found") is None
    assert tracker.record_tool_error("edit_file", "app/foo.py", "old_string not found") is None
    err_nudge = tracker.record_tool_error("edit_file", "app/foo.py", "old_string not found")
    assert err_nudge is not None
    assert "read_file" in err_nudge

    # 成功后清零计数，再次失败 1 次不再触发
    tracker.clear_tool_error("edit_file", "app/foo.py")
    assert tracker.record_tool_error("edit_file", "app/foo.py", "new error") is None

    # 修改文件但未验证：软门禁仅触发 1 次
    tracker.record_edit("app/foo.py")
    soft = tracker.soft_completion_nudge()
    assert soft is not None
    assert "app/foo.py" in soft
    assert "find_affected_tests" in soft
    assert "run_tests" in soft
    # 再次调用（即使未验证或再次编辑）返回 None，避免死循环
    assert tracker.soft_completion_nudge() is None
    tracker.record_edit("app/bar.py")
    assert tracker.soft_completion_nudge() is None

    # 已验证场景返回 None
    tracker_verified = VerificationTracker()
    tracker_verified.record_edit("app/ok.py")
    tracker_verified.record_verification("run_tests", "pytest", ok=True)
    assert tracker_verified.soft_completion_nudge() is None


async def test_diagnostics_async_skips_when_disabled_or_missing_on_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called = False

    async def fake_exec(*_args: Any, **_kwargs: Any) -> _FakeProcess:
        nonlocal called
        called = True
        return _FakeProcess()

    monkeypatch.setattr("app.agent.tools.diagnostics.asyncio.create_subprocess_exec", fake_exec)

    # 文件尚未落盘时不调用 CLI
    assert await check_file_diagnostics_async(tmp_path / "ghost.py", "x = 1\n", root=tmp_path) == []
    assert called is False

    # enable_cli=False 时也不调用 CLI
    real_file = tmp_path / "real.py"
    real_file.write_text("x = 1\n", encoding="utf-8")
    assert (
        await check_file_diagnostics_async(real_file, "x = 1\n", root=tmp_path, enable_cli=False)
        == []
    )
    assert called is False


def test_summarize_test_failure_unittest_and_tsc_stability() -> None:
    unittest_stderr = """
Traceback (most recent call last):
  File "/ws/tests/test_math.py", line 18, in test_sub
    self.assertEqual(sub(5, 3), 1)
  File "/usr/lib/python3.12/unittest/case.py", line 885, in assertEqual
    assertion_func(first, second, msg=msg)
  File "/ws/app/math.py", line 7, in sub
    return a - b + 1
AssertionError: 3 != 2

======================================================================
FAIL: test_sub (tests.test_math.TestMath.test_sub)
----------------------------------------------------------------------
Ran 1 test in 0.005s

FAILED (failures=1)
"""
    ut_summary = summarize_test_failure("", unittest_stderr, root="/ws")
    assert ut_summary["failed_cases"] == ["test_sub (tests.test_math.TestMath.test_sub)"]
    assert ut_summary["workspace_frames"] == ["tests/test_math.py:18", "app/math.py:7"]
    assert "AssertionError: 3 != 2" in ut_summary["compact_summary"]

    tsc_a = "src/index.ts(22,9): error TS2322: Type 'number' is not assignable to type 'string'."
    tsc_b = "src/index.ts(88,1): error TS2322: Type 'number' is not assignable to type 'string'."
    sum_a = summarize_test_failure(tsc_a, "")
    sum_b = summarize_test_failure(tsc_b, "")
    assert sum_a["workspace_frames"] == ["src/index.ts:22"]
    assert sum_a["error_fingerprint"] == sum_b["error_fingerprint"]
