"""Remediation requests: the record a human approves before anything changes.

A request moves through these states and never goes back:

    pending -> approved -> applied
            -> rejected

The changes are fixed when the request is created, so what gets applied is
exactly what the approver saw. State changes are conditional UPDATEs, so two
simultaneous calls can't both succeed.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from pydantic import BaseModel
from sqlalchemy import update
from sqlalchemy.orm import Session

from mcp_server.config import settings
from mcp_server.drift import DriftEntry
from mcp_server.errors import ConflictError, ToolInputError
from network_sim.models import NetworkNode, RemediationRequest


class RemediationSummary(BaseModel):
    request_id: int
    node_id: int
    node_name: str
    status: str
    changes: list[DriftEntry]


def get_request(session: Session, request_id: int) -> RemediationRequest:
    request = session.get(RemediationRequest, request_id)
    if request is None:
        raise ToolInputError(f"No remediation request with id={request_id}")
    return request


def summarise(session: Session, request: RemediationRequest) -> RemediationSummary:
    node = session.get(NetworkNode, request.node_id)
    return RemediationSummary(
        request_id=request.id,
        node_id=request.node_id,
        node_name=node.name if node else "(deleted)",
        status=request.status,
        changes=[DriftEntry.model_validate(c) for c in request.changes],
    )


def transition(session: Session, request: RemediationRequest, old: str, new: str) -> None:
    """Move a request from one state to the next, or raise if it already moved."""
    values: dict = {"status": new}
    if new in ("approved", "rejected"):
        values["decided_at"] = datetime.now(UTC)
    changed = session.execute(
        update(RemediationRequest)
        .where(RemediationRequest.id == request.id, RemediationRequest.status == old)
        .values(**values)
    )
    session.refresh(request)
    if changed.rowcount != 1:  # type: ignore[attr-defined]
        raise ConflictError(f"Request {request.id} is already {request.status}.")


def approval_expired(request: RemediationRequest) -> bool:
    decided_at = request.decided_at
    if decided_at is None:
        return True
    if decided_at.tzinfo is None:  # SQLite drops the time zone
        decided_at = decided_at.replace(tzinfo=UTC)
    return datetime.now(UTC) - decided_at > timedelta(minutes=settings.approval_ttl_minutes)
