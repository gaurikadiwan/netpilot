"""apply_remediation -- the only tool that changes the (simulated) network.

The `mutate` scope is necessary but not sufficient. The call names a request
that a human has approved, and applies exactly the changes in it:

  - each approval works once, and only for a limited time
  - if the node's config has changed since the proposal, nothing is applied
  - all changes succeed together or none do
"""

from __future__ import annotations

from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlalchemy.orm import Session

from mcp_server.auth import Scope
from mcp_server.drift import DriftEntry, find_drift
from mcp_server.errors import ConflictError, PermissionDeniedError
from mcp_server.remediation import approval_expired, get_request, transition
from mcp_server.tools.base import ToolSpec
from network_sim.database import get_session
from network_sim.models import NetworkNode, NodeConfig


class ApplyRemediationArgs(BaseModel):
    request_id: int = Field(description="Id of a remediation request a human has approved.")


class ApplyRemediationResult(BaseModel):
    request_id: int
    node_name: str
    node_status: str
    applied: list[DriftEntry]


def _apply_change(session: Session, node_id: int, change: DriftEntry) -> None:
    live = (
        NodeConfig.node_id == node_id,
        NodeConfig.key == change.key,
        NodeConfig.is_baseline.is_(False),
    )
    if change.current_value is None:
        unchanged = session.query(NodeConfig).filter(*live).count() == 0
        if unchanged:
            session.add(NodeConfig(node_id=node_id, key=change.key, value=change.baseline_value))
    else:
        updated = session.execute(
            update(NodeConfig)
            .where(*live, NodeConfig.value == change.current_value)
            .values(value=change.baseline_value)
        )
        unchanged = updated.rowcount == 1  # type: ignore[attr-defined]
    if not unchanged:
        raise ConflictError(
            f"'{change.key}' changed after this was proposed. Nothing was applied; "
            "make a new proposal."
        )


def apply_remediation(request_id: int) -> ApplyRemediationResult:
    # Any exception below rolls the whole session back.
    with get_session() as session:
        request = get_request(session, request_id)
        if request.status == "pending":
            raise PermissionDeniedError(f"Request {request_id} has not been approved by a human.")
        if request.status == "approved" and approval_expired(request):
            raise ConflictError(f"The approval for request {request_id} has expired.")
        transition(session, request, "approved", "applied")

        node = session.get(NetworkNode, request.node_id)
        if node is None:
            raise ConflictError("The node no longer exists.")
        changes = [DriftEntry.model_validate(c) for c in request.changes]
        for change in changes:
            _apply_change(session, node.id, change)
        session.flush()

        # In this simulation drift is what degrades a node. A node that
        # is down is down for some other reason, so leave that alone.
        if node.status == "degraded" and not find_drift(session, node.id):
            node.status = "healthy"

        return ApplyRemediationResult(
            request_id=request_id,
            node_name=node.name,
            node_status=node.status,
            applied=changes,
        )


SPEC = ToolSpec(
    name="apply_remediation",
    description="Apply a remediation request that a human has already approved.",
    required_scope=Scope.MUTATE,
    args_model=ApplyRemediationArgs,
    handler=apply_remediation,
    summarise=lambda r: f"{len(r.applied)} change(s) applied to {r.node_name}",
)
