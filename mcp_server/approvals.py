"""Human approval endpoints.

Kept apart from the tool registry on purpose. An assistant that lists the
tools doesn't see these, and its token doesn't work here: approving takes
the separate `NETPILOT_APPROVER_TOKEN`, which only a person should hold.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Header

from mcp_server.audit import audit_call, audit_refusal
from mcp_server.auth import authenticate_approver
from mcp_server.errors import AuthenticationError
from mcp_server.remediation import RemediationSummary, get_request, summarise, transition
from network_sim.database import get_session
from network_sim.models import RemediationRequest

router = APIRouter(prefix="/approvals", tags=["approvals"])


@router.get("")
def list_pending(authorization: str = Header(default="")) -> list[RemediationSummary]:
    _authenticate(authorization, "approvals/list")
    with get_session() as session:
        pending = session.query(RemediationRequest).filter_by(status="pending")
        return [summarise(session, r) for r in pending.order_by(RemediationRequest.id)]


@router.post("/{request_id}/approve")
def approve(request_id: int, authorization: str = Header(default="")) -> RemediationSummary:
    return _decide(request_id, "approved", authorization)


@router.post("/{request_id}/reject")
def reject(request_id: int, authorization: str = Header(default="")) -> RemediationSummary:
    return _decide(request_id, "rejected", authorization)


def _decide(
    request_id: int, decision: Literal["approved", "rejected"], authorization: str
) -> RemediationSummary:
    action = "approvals/approve" if decision == "approved" else "approvals/reject"
    _authenticate(authorization, action)
    with audit_call(action, "approver", {"request_id": request_id}) as record:
        with get_session() as session:
            request = get_request(session, request_id)
            transition(session, request, "pending", decision)
            summary = summarise(session, request)
        record.result_summary = f"request {request_id} {decision}"
        return summary


def _authenticate(authorization: str, action: str) -> None:
    scheme, _, token = authorization.partition(" ")
    try:
        authenticate_approver(token.strip() if scheme.lower() == "bearer" else "")
    except AuthenticationError:
        audit_refusal(action, "not an approver", "approver")
        raise
