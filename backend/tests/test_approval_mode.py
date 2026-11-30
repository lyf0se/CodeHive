# ruff: noqa: E402
from __future__ import annotations

import pytest

pytest.skip('基线验收测试：待 M2-M4 对应扩展迁回后解除跳过', allow_module_level=True)


from app.schemas.chat import ChatRequest
from app.services.chat_service import _approval_required, _tool_is_read_only

MAPPING = {"read_records": (object(), None), "delete_record": (object(), None)}


def test_request_defaults_to_ask() -> None:
    assert ChatRequest(message="hi").approval_mode == "ask"
    assert ChatRequest(message="hi", approval_mode="full").approval_mode == "full"


def test_ask_requires_approval_for_every_mcp_tool() -> None:
    assert _approval_required("read_records", MAPPING, "ask")
    assert _approval_required("delete_record", MAPPING, "ask")


def test_auto_only_gates_risky_tools() -> None:
    assert not _approval_required("read_records", MAPPING, "auto")
    assert _approval_required("delete_record", MAPPING, "auto")


def test_full_never_gates() -> None:
    assert not _approval_required("read_records", MAPPING, "full")
    assert not _approval_required("delete_record", MAPPING, "full")


def test_builtin_tools_are_never_gated() -> None:
    assert not _approval_required("read_file", {}, "ask")


def test_read_only_heuristic() -> None:
    assert _tool_is_read_only("get_user")
    assert _tool_is_read_only("list_files")
    assert _tool_is_read_only("filesystem__read_file")
    assert not _tool_is_read_only("database__delete_record")
    assert not _tool_is_read_only("update_record")
