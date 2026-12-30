"""propose_remediation -- plan-scoped tool.

Works out which config values would have to change to bring a node back to
its baseline, and files that as a request for a human to approve. The node
itself is not touched.
"""

from __future__ import annotations

from pydantic import BaseModel

from mcp_server.auth import Scope
from mcp_server.drift import find_drift
from mcp_server.errors import ToolInputError
from mcp_server.remediation import RemediationSummary, summarise
from mcp_server.tools.base import ToolSpec
from network_sim.database import get_session
from network_sim.models import NetworkNode, RemediationRequest


class ProposeRemediationArgs(BaseModel):
    node_id: int


def propose_remediation(node_id: int) -> RemediationSummary:
    with get_session() as session:
        node = session.get(NetworkNode, node_id)
        if node is None:
            raise ToolInputError(f"No node with id={node_id}")
        drift = find_drift(session, node_id)
        if not drift:
            raise ToolInputError(f"{node.name} already matches its baseline")

        request = RemediationRequest(
            node_id=node_id, changes=[entry.model_dump() for entry in drift]
        )
        session.add(request)
        session.flush()  # assign id
        return summarise(session, request)


SPEC = ToolSpec(
    name="propose_remediation",
    description="Propose resetting a drifted node to its baseline. A human must approve it.",
    required_scope=Scope.PLAN,
    args_model=ProposeRemediationArgs,
    handler=propose_remediation,
    summarise=lambda r: f"request {r.request_id} filed with {len(r.changes)} change(s)",
)
