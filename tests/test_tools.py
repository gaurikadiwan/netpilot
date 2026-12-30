from __future__ import annotations

import dataclasses
import subprocess
import sys

from fastapi.testclient import TestClient

from mcp_server.main import app, registry
from mcp_server.tools import config_validate
from network_sim.database import get_session
from network_sim.models import NetworkNode, NodeConfig


def test_list_tools_requires_auth(client):
    resp = client.get("/mcp/tools")
    assert resp.status_code == 401


def test_list_tools_rejects_bad_token(client):
    resp = client.get("/mcp/tools", headers={"Authorization": "Bearer wrong-token"})
    assert resp.status_code == 401


def test_list_tools_returns_registered_tools(client, auth_headers):
    resp = client.get("/mcp/tools", headers=auth_headers)
    assert resp.status_code == 200
    names = {tool["name"] for tool in resp.json()}
    assert names == {
        "apply_remediation",
        "config_validate",
        "k8s_inspect",
        "network_inventory",
        "propose_remediation",
        "tf_plan_analyze",
    }


def test_network_inventory_returns_all_nodes(client, auth_headers):
    resp = client.post("/mcp/tools/network_inventory/call", headers=auth_headers, json={})
    assert resp.status_code == 200
    nodes = resp.json()
    assert len(nodes) == 15  # 3 sites x 5 nodes, from seed()


def test_network_inventory_filters_by_site(client, auth_headers):
    resp = client.post(
        "/mcp/tools/network_inventory/call",
        headers=auth_headers,
        json={"site": "BNE-01"},
    )
    assert resp.status_code == 200
    nodes = resp.json()
    assert len(nodes) == 5
    assert all(n["site"] == "BNE-01" for n in nodes)


def test_network_inventory_filters_by_status(client, auth_headers):
    resp = client.post(
        "/mcp/tools/network_inventory/call",
        headers=auth_headers,
        json={"status": "degraded"},
    )
    assert resp.status_code == 200
    nodes = resp.json()
    # seed() injects exactly 3 drift cases, each marking its node "degraded"
    assert len(nodes) == 3
    assert all(n["status"] == "degraded" for n in nodes)


def test_config_validate_detects_known_drift(client, auth_headers):
    # seed() drifts node index 2 (BNE-01-gateway-002)'s firmware_version
    resp = client.post(
        "/mcp/tools/config_validate/call",
        headers=auth_headers,
        json={"node_id": 3},  # ids are 1-indexed
    )
    assert resp.status_code == 200
    result = resp.json()
    assert result["drifted"] is True
    assert any(d["key"] == "firmware_version" for d in result["drift"])


def test_config_validate_clean_node_has_no_drift(client, auth_headers):
    resp = client.post(
        "/mcp/tools/config_validate/call",
        headers=auth_headers,
        json={"node_id": 1},
    )
    assert resp.status_code == 200
    result = resp.json()
    assert result["drifted"] is False
    assert result["drift"] == []


def test_config_validate_unknown_node_returns_422(client, auth_headers):
    resp = client.post(
        "/mcp/tools/config_validate/call",
        headers=auth_headers,
        json={"node_id": 9999},
    )
    assert resp.status_code == 422


def test_unknown_tool_returns_404(client, auth_headers):
    resp = client.post("/mcp/tools/does_not_exist/call", headers=auth_headers, json={})
    assert resp.status_code == 404


def test_config_validate_reports_a_key_missing_from_the_current_config(client, auth_headers):
    with get_session() as session:
        node = NetworkNode(name="missing-key", site="TEST", node_type="router")
        node.configs = [NodeConfig(key="tls", value="1.2", is_baseline=True)]
        session.add(node)
        session.flush()
        node_id = node.id
    resp = client.post(
        "/mcp/tools/config_validate/call", headers=auth_headers, json={"node_id": node_id}
    )
    with get_session() as session:
        session.delete(session.get(NetworkNode, node_id))
    assert resp.status_code == 200
    assert resp.json()["drift"] == [
        {"key": "tls", "baseline_value": "1.2", "current_value": None}
    ]


def test_a_bug_in_a_tool_is_not_reported_as_a_caller_mistake(auth_headers, monkeypatch):
    def broken(**_):
        raise KeyError("bug")

    spec = dataclasses.replace(config_validate.SPEC, name="broken", handler=broken)
    monkeypatch.setitem(registry._tools, "broken", spec)
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.post("/mcp/tools/broken/call", headers=auth_headers, json={"node_id": 1})
    assert resp.status_code == 500


def test_simulator_does_not_import_the_server():
    code = "import sys, network_sim.seed; sys.exit('mcp_server' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0
