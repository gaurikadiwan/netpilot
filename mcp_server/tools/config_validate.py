"""config_validate -- read-only tool.

Compares a node's current config values against its recorded baseline and
reports any drift.
"""

from __future__ import annotations

from pydantic import BaseModel

from mcp_server.auth import Scope
from mcp_server.drift import DriftEntry, find_drift
from mcp_server.errors import ToolInputError
from mcp_server.tools.base import ToolSpec
from network_sim.database import get_session
from network_sim.models import NetworkNode


class ConfigValidateArgs(BaseModel):
    node_id: int


class ConfigValidateResult(BaseModel):
    node_name: str
    drifted: bool
    drift: list[DriftEntry]


def config_validate(node_id: int) -> ConfigValidateResult:
    with get_session() as session:
        node = session.get(NetworkNode, node_id)
        if node is None:
            raise ToolInputError(f"No node with id={node_id}")

        drift = find_drift(session, node_id)
        return ConfigValidateResult(node_name=node.name, drifted=bool(drift), drift=drift)


def _summarise(result: ConfigValidateResult) -> str:
    return f"{len(result.drift)} drifted key(s)" if result.drift else "no drift detected"


SPEC = ToolSpec(
    name="config_validate",
    description="Check a node's live config against its baseline and report drift.",
    required_scope=Scope.READ,
    args_model=ConfigValidateArgs,
    handler=config_validate,
    summarise=_summarise,
)
