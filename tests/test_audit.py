from __future__ import annotations

import json
from pathlib import Path

import pytest

from mcp_server.config import settings

INVENTORY = "/mcp/tools/network_inventory/call"


@pytest.fixture
def new_lines():
    """Returns a function giving the audit lines written since the test began."""
    path = Path(settings.audit_log_path)
    start = len(path.read_text().splitlines())
    return lambda: [json.loads(line) for line in path.read_text().splitlines()[start:]]


def test_successful_call_is_logged_once(client, auth_headers, new_lines):
    client.post(INVENTORY, headers=auth_headers, json={})
    assert [line["status"] for line in new_lines()] == ["success"]


@pytest.mark.parametrize(
    ("headers", "reason"),
    [({}, "missing token"), ({"Authorization": "Bearer guessed-token"}, "wrong token")],
)
def test_unauthenticated_call_is_logged(client, new_lines, headers, reason):
    assert client.post(INVENTORY, headers=headers, json={}).status_code == 401
    [line] = new_lines()
    assert (line["tool"], line["status"], line["error"]) == ("network_inventory", "refused", reason)
    assert "guessed-token" not in json.dumps(line)


def test_unauthenticated_list_is_logged(client, new_lines):
    client.get("/mcp/tools")
    assert [(x["tool"], x["status"]) for x in new_lines()] == [("tools/list", "refused")]


def test_missing_scope_is_logged_once(client, auth_headers, new_lines, monkeypatch):
    monkeypatch.setattr(settings, "netpilot_token_scopes", "plan")
    resp = client.post(INVENTORY, headers=auth_headers, json={"site": "BNE-01"})
    assert resp.status_code == 403
    [line] = new_lines()
    assert (line["status"], line["error"]) == ("refused", "missing scope")
    assert line["scope_required"] == "read"
    assert line["argument_names"] == ["site"]
    assert "BNE-01" not in json.dumps(line)


def test_scope_is_checked_before_arguments(client, auth_headers, monkeypatch):
    monkeypatch.setattr(settings, "netpilot_token_scopes", "plan")
    resp = client.post("/mcp/tools/config_validate/call", headers=auth_headers, json={})
    assert resp.status_code == 403


def test_invalid_arguments_are_logged(client, auth_headers, new_lines):
    resp = client.post(
        "/mcp/tools/config_validate/call", headers=auth_headers, json={"node_id": "x"}
    )
    assert resp.status_code == 422
    assert [x["error"] for x in new_lines()] == ["invalid arguments"]


def test_unknown_tool_is_logged(client, auth_headers, new_lines):
    client.post("/mcp/tools/nope/call", headers=auth_headers, json={})
    [line] = new_lines()
    assert (line["tool"], line["error"]) == ("nope", "unknown tool")
