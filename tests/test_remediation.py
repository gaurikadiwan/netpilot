from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from mcp_server.config import Settings, settings
from network_sim.database import get_session
from network_sim.models import NetworkNode, NodeConfig, RemediationRequest

APPROVER = {"Authorization": "Bearer test-approver-token"}


@pytest.fixture(autouse=True)
def _mutate_scope(monkeypatch):
    monkeypatch.setattr(settings, "netpilot_token_scopes", "read,plan,mutate")


@pytest.fixture
def node_id():
    """A node of its own per test, so the shared seed data stays as it was."""
    with get_session() as session:
        node = NetworkNode(name="fixme", site="TEST", node_type="router", status="degraded")
        session.add(node)
        session.flush()
        for key, baseline, current in [("tls", "1.2", "1.0"), ("log", "INFO", "DEBUG")]:
            session.add(NodeConfig(node_id=node.id, key=key, value=baseline, is_baseline=True))
            session.add(NodeConfig(node_id=node.id, key=key, value=current, is_baseline=False))
        id_ = node.id
    yield id_
    with get_session() as session:
        session.query(RemediationRequest).filter_by(node_id=id_).delete()
        session.delete(session.get(NetworkNode, id_))


@pytest.fixture
def call(client, auth_headers):
    return lambda tool, **args: client.post(
        f"/mcp/tools/{tool}/call", headers=auth_headers, json=args
    )


@pytest.fixture
def propose(call, node_id):
    return lambda: call("propose_remediation", node_id=node_id).json()["request_id"]


def live_config(node_id):
    with get_session() as session:
        rows = session.query(NodeConfig).filter_by(node_id=node_id, is_baseline=False)
        return {c.key: c.value for c in rows}


DRIFTED = {"tls": "1.0", "log": "DEBUG"}
FIXED = {"tls": "1.2", "log": "INFO"}


def test_full_flow(client, call, node_id):
    proposal = call("propose_remediation", node_id=node_id).json()
    assert proposal["status"] == "pending"
    assert {c["key"] for c in proposal["changes"]} == {"tls", "log"}
    assert live_config(node_id) == DRIFTED  # proposing changes nothing

    request_id = proposal["request_id"]
    pending = client.get("/approvals", headers=APPROVER).json()
    assert proposal in pending
    approved = client.post(f"/approvals/{request_id}/approve", headers=APPROVER)
    assert approved.json()["status"] == "approved"
    assert live_config(node_id) == DRIFTED  # nor does approving

    resp = call("apply_remediation", request_id=request_id)
    assert resp.status_code == 200
    assert resp.json()["node_status"] == "healthy"
    assert live_config(node_id) == FIXED
    assert call("config_validate", node_id=node_id).json()["drifted"] is False


def test_mutate_scope_alone_is_not_enough(call, propose, node_id):
    resp = call("apply_remediation", request_id=propose())
    assert resp.status_code == 403
    assert live_config(node_id) == DRIFTED


def test_approval_without_mutate_scope_is_not_enough(client, call, propose, node_id, monkeypatch):
    request_id = propose()
    client.post(f"/approvals/{request_id}/approve", headers=APPROVER)
    monkeypatch.setattr(settings, "netpilot_token_scopes", "read,plan")
    assert call("apply_remediation", request_id=request_id).status_code == 403
    assert live_config(node_id) == DRIFTED


@pytest.mark.parametrize("header", [None, "Bearer ", "Bearer test-token", "test-approver-token"])
def test_only_the_approver_token_can_approve(client, call, propose, header):
    request_id = propose()
    headers = {"Authorization": header} if header else {}
    assert client.get("/approvals", headers=headers).status_code == 401
    assert client.post(f"/approvals/{request_id}/approve", headers=headers).status_code == 401
    assert client.post(f"/approvals/{request_id}/reject", headers=headers).status_code == 401
    assert call("apply_remediation", request_id=request_id).status_code == 403


def test_approver_token_cannot_call_tools(client):
    assert client.get("/mcp/tools", headers=APPROVER).status_code == 401


def test_blank_approver_token_disables_approval(client, propose, monkeypatch):
    request_id = propose()
    monkeypatch.setattr(settings, "netpilot_approver_token", "")
    for headers in ({}, {"Authorization": "Bearer "}, APPROVER):
        assert client.post(f"/approvals/{request_id}/approve", headers=headers).status_code == 401


def test_the_two_tokens_must_differ():
    with pytest.raises(ValidationError, match="must differ"):
        Settings(netpilot_api_token="same", netpilot_approver_token="same")


def test_approval_works_once(client, call, propose, node_id):
    request_id = propose()
    client.post(f"/approvals/{request_id}/approve", headers=APPROVER)
    assert call("apply_remediation", request_id=request_id).status_code == 200
    with get_session() as session:
        session.query(NodeConfig).filter_by(
            node_id=node_id, key="tls", is_baseline=False
        ).one().value = "1.0"
    assert call("apply_remediation", request_id=request_id).status_code == 409
    assert live_config(node_id)["tls"] == "1.0"


def test_rejected_request_cannot_be_applied_or_approved(client, call, propose, node_id):
    request_id = propose()
    assert client.post(f"/approvals/{request_id}/reject", headers=APPROVER).status_code == 200
    assert client.post(f"/approvals/{request_id}/approve", headers=APPROVER).status_code == 409
    assert call("apply_remediation", request_id=request_id).status_code == 409
    assert live_config(node_id) == DRIFTED


def test_approval_expires(client, call, propose, node_id):
    request_id = propose()
    client.post(f"/approvals/{request_id}/approve", headers=APPROVER)
    with get_session() as session:
        request = session.get(RemediationRequest, request_id)
        request.decided_at = datetime.now(UTC) - timedelta(minutes=16)
    resp = call("apply_remediation", request_id=request_id)
    assert resp.status_code == 409
    assert "expired" in resp.json()["detail"]
    assert live_config(node_id) == DRIFTED


def test_nothing_is_applied_if_config_changed_since_proposal(client, call, propose, node_id):
    request_id = propose()
    client.post(f"/approvals/{request_id}/approve", headers=APPROVER)
    # "log" is the second change, so "tls" has already been written by then
    # and must be rolled back.
    with get_session() as session:
        session.query(NodeConfig).filter_by(
            node_id=node_id, key="log", is_baseline=False
        ).one().value = "TRACE"
    assert call("apply_remediation", request_id=request_id).status_code == 409
    assert live_config(node_id) == {"tls": "1.0", "log": "TRACE"}


def test_missing_key_is_reported_and_restored(client, call, propose, node_id):
    with get_session() as session:
        session.query(NodeConfig).filter_by(
            node_id=node_id, key="tls", is_baseline=False
        ).delete()
    drift = call("config_validate", node_id=node_id).json()["drift"]
    assert {"key": "tls", "baseline_value": "1.2", "current_value": None} in drift
    request_id = propose()
    client.post(f"/approvals/{request_id}/approve", headers=APPROVER)
    assert call("apply_remediation", request_id=request_id).status_code == 200
    assert live_config(node_id) == FIXED


def test_nothing_to_propose_for_a_clean_node(call):
    assert call("propose_remediation", node_id=1).status_code == 422


def test_unknown_request(client, call):
    assert call("apply_remediation", request_id=9999).status_code == 422
    assert client.post("/approvals/9999/approve", headers=APPROVER).status_code == 422


def test_every_step_is_audited(client, call, propose):
    path = Path(settings.audit_log_path)
    start = len(path.read_text().splitlines())
    request_id = propose()
    call("apply_remediation", request_id=request_id)
    client.post(f"/approvals/{request_id}/approve", headers={"Authorization": "Bearer nope"})
    client.post(f"/approvals/{request_id}/approve", headers=APPROVER)
    call("apply_remediation", request_id=request_id)
    lines = [json.loads(x) for x in path.read_text().splitlines()[start:]]
    assert [(x["tool"], x["status"]) for x in lines] == [
        ("propose_remediation", "success"),
        ("apply_remediation", "error"),
        ("approvals/approve", "refused"),
        ("approvals/approve", "success"),
        ("apply_remediation", "success"),
    ]
