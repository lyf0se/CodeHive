from __future__ import annotations


def test_create_run_route_exposes_conversation_fields() -> None:
    from app.main import app

    spec = app.openapi()
    operation = spec["paths"]["/api/workspaces/{workspace_id}/agent-runs"]["post"]
    assert operation["summary"] == "Create Run"
    ref = operation["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    name = ref.rsplit("/", 1)[-1]
    fields = spec["components"]["schemas"][name]["properties"]
    assert {"conversation_id", "attach_conversation"} <= set(fields)
