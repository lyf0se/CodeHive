from __future__ import annotations

import pytest

from app.sandbox.base import parse_summary, status_for, validate_target


def test_pytest_summary() -> None:
    stdout = "..............                                                           [100%]\n14 passed, 1 warning in 0.21s\n"

    summary = parse_summary("python", stdout, "", 0)

    assert summary["passed"] == 14
    assert summary["failed"] == 0


def test_pytest_failures() -> None:
    output = "1 failed, 2 passed in 0.10s\n"

    summary = parse_summary("python", output, "", 1)

    assert summary["passed"] == 2
    assert summary["failed"] == 1


def test_maven_uses_aggregate_summary() -> None:
    stdout = """
[INFO] Tests run: 9, Failures: 0, Errors: 0, Skipped: 0 -- in OrderServiceTest
[INFO] Tests run: 4, Failures: 0, Errors: 0, Skipped: 0 -- in DiscountTest
[INFO] Tests run: 13, Failures: 0, Errors: 0, Skipped: 0
"""

    summary = parse_summary("java", stdout, "", 0)

    assert summary["total"] == 13
    assert summary["passed"] == 13
    assert summary["failed"] == 0


def test_validate_target_accepts_workspace_relative_ids() -> None:
    assert validate_target(None) is None
    assert validate_target("  ") is None
    assert validate_target("tests/test_discount.py") == "tests/test_discount.py"
    assert (
        validate_target("tests/test_discount.py::test_best_discount")
        == "tests/test_discount.py::test_best_discount"
    )
    assert validate_target("OrderServiceTest#createsOrder") == "OrderServiceTest#createsOrder"
    assert validate_target("OrderServiceTest") == "OrderServiceTest"


@pytest.mark.parametrize(
    "target",
    [
        "../outside.py",
        "tests/../../outside.py",
        "/etc/passwd",
        "\\windows\\system32",
        "C:\\Windows\\System32",
        "tests/test_a.py; rm -rf /",
        "tests/test_a.py && calc",
        "tests/$(whoami)",
        "tests/test a.py",
        "x" * 301,
    ],
)
def test_validate_target_rejects_escapes_and_shell_metacharacters(target: str) -> None:
    with pytest.raises(ValueError):
        validate_target(target)


def test_maven_command_is_resolvable_on_windows() -> None:
    from app.sandbox.subprocess_runner import build_command

    command = build_command("java", "OrderServiceTest")
    assert "test" in command
    assert "OrderServiceTest" in command[-1] or "-Dtest=OrderServiceTest" in command


def test_status_distinguishes_environment_failure() -> None:
    assert status_for(0, False) == "passed"
    assert status_for(1, False) == "failed"
    assert status_for(127, False) == "error"
    assert status_for(137, False) == "error"
    assert status_for(-1, True) == "timeout"
