"""Runs the server for real and talks to it with the official MCP client."""

from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path

import anyio
import httpx2
import pytest
import uvicorn
from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError

from mcp_server.config import settings
from mcp_server.main import app

HEADERS = {"Authorization": "Bearer test-api-token-1234"}


@pytest.fixture(scope="module")
def url():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning"))
    thread = threading.Thread(target=server.run)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert thread.is_alive() and time.monotonic() < deadline, "server did not start"
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    thread.join()


@pytest.fixture
def with_client(url):
    """Returns a function that runs `action(client)` in a connected session."""

    def run(action, mode="auto"):
        async def main():
            async with (
                httpx2.AsyncClient(headers=HEADERS) as http,
                Client(streamable_http_client(url, http_client=http), mode=mode) as client,
            ):
                try:
                    return await action(client)
                except MCPError as exc:
                    # Raised here, it would come out wrapped in an ExceptionGroup.
                    return exc

        result = anyio.run(main)
        if isinstance(result, MCPError):
            raise result
        return result

    return run


@pytest.fixture
def audit_lines():
    path = Path(settings.audit_log_path)
    start = len(path.read_text().splitlines())
    return lambda: [json.loads(line) for line in path.read_text().splitlines()[start:]]


# "legacy" is the handshake that clients from before the 2026-07 protocol use.
@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_call_a_tool(with_client, audit_lines, mode):
    result = with_client(lambda c: c.call_tool("config_validate", {"node_id": 3}), mode)
    assert not result.is_error
    assert result.structured_content["node_name"] == "BNE-01-gateway-002"
    assert json.loads(result.content[0].text) == result.structured_content
    assert [(x["tool"], x["status"]) for x in audit_lines()] == [("config_validate", "success")]


def test_list_result_is_wrapped_in_an_object(with_client):
    result = with_client(lambda c: c.call_tool("network_inventory", {"site": "BNE-01"}))
    assert len(result.structured_content["result"]) == 5


def test_only_usable_tools_are_listed(with_client):
    tools = {t.name: t for t in with_client(lambda c: c.list_tools()).tools}
    assert "apply_remediation" not in tools  # the test token has no mutate scope
    assert "propose_remediation" in tools
    assert tools["network_inventory"].annotations.read_only_hint is True
    assert tools["config_validate"].input_schema["required"] == ["node_id"]


def test_mutating_tool_is_marked_destructive(with_client, monkeypatch):
    monkeypatch.setattr(settings, "netpilot_token_scopes", "mutate")
    [tool] = with_client(lambda c: c.list_tools()).tools
    assert tool.name == "apply_remediation"
    assert tool.annotations.destructive_hint is True


def test_unlisted_tool_is_still_refused(with_client, audit_lines):
    result = with_client(lambda c: c.call_tool("apply_remediation", {"request_id": 1}))
    assert result.is_error
    assert "'mutate' scope" in result.content[0].text
    assert [x["error"] for x in audit_lines()] == ["missing scope"]


def test_tool_errors_are_readable(with_client):
    result = with_client(lambda c: c.call_tool("config_validate", {"node_id": 9999}))
    assert result.is_error
    assert result.content[0].text == "No node with id=9999"
    assert with_client(lambda c: c.call_tool("config_validate", {})).is_error


def test_unknown_tool_is_a_protocol_error(with_client):
    with pytest.raises(MCPError, match="Unknown tool"):
        with_client(lambda c: c.call_tool("nope", {}))


def test_a_bug_in_a_tool_does_not_leak_details(with_client, monkeypatch):
    def broken(*_):
        raise RuntimeError("postgres://user:hunter2@db")

    monkeypatch.setattr("mcp_server.tools.base.ToolRegistry.call", broken)
    with pytest.raises(MCPError) as caught:
        with_client(lambda c: c.call_tool("config_validate", {"node_id": 1}))
    assert "hunter2" not in str(caught.value)


@pytest.mark.parametrize("token", [None, "Bearer wrong", "Bearer test-approver-token"])
def test_token_is_required(url, audit_lines, token):
    headers = {"Authorization": token} if token else {}
    resp = httpx2.post(url, headers=headers, json={})
    assert resp.status_code == 401
    [line] = audit_lines()
    assert (line["tool"], line["status"]) == ("mcp", "refused")


@pytest.mark.parametrize("header", [{"Host": "evil.example"}, {"Origin": "http://evil.example"}])
def test_requests_from_other_sites_are_refused(url, header):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    accept = {"Accept": "application/json, text/event-stream"}
    resp = httpx2.post(url, headers={**HEADERS, **accept, **header}, json=body)
    assert resp.status_code in (403, 421)
