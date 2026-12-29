"""network_inventory -- read-only tool.

Lists nodes in the simulated network, optionally filtered by site and/or
status.
"""

from __future__ import annotations

from pydantic import BaseModel

from mcp_server.auth import Scope
from mcp_server.tools.base import ToolSpec
from network_sim.database import get_session
from network_sim.models import NetworkNode


class NetworkInventoryArgs(BaseModel):
    site: str | None = None
    status: str | None = None


class NodeSummary(BaseModel):
    name: str
    site: str
    node_type: str
    status: str


def network_inventory(site: str | None, status: str | None) -> list[NodeSummary]:
    with get_session() as session:
        query = session.query(NetworkNode)
        if site:
            query = query.filter(NetworkNode.site == site)
        if status:
            query = query.filter(NetworkNode.status == status)
        return [
            NodeSummary(name=n.name, site=n.site, node_type=n.node_type, status=n.status)
            for n in query.order_by(NetworkNode.name)
        ]


SPEC = ToolSpec(
    name="network_inventory",
    description="List simulated network nodes, optionally filtered by site/status.",
    required_scope=Scope.READ,
    args_model=NetworkInventoryArgs,
    handler=network_inventory,
    summarise=lambda nodes: f"{len(nodes)} node(s) matched",
)
