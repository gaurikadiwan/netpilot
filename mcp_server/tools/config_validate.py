"""config_validate -- read-only tool.

Compares a node's current config values against its recorded baseline and
reports any drift.
"""

from __future__ import annotations

from pydantic import BaseModel

from mcp_server.auth import Scope
from mcp_server.errors import ToolInputError
from mcp_server.tools.base import ToolSpec
from network_sim.database import get_session
from network_sim.models import NetworkNode, NodeConfig


class ConfigValidateArgs(BaseModel):
    node_id: int


class DriftEntry(BaseModel):
    key: str
    baseline_value: str
    current_value: str | None  # None: the key is missing from the current config


class ConfigValidateResult(BaseModel):
    node_name: str
    drifted: bool
    drift: list[DriftEntry]


def config_validate(node_id: int) -> ConfigValidateResult:
    with get_session() as session:
        node = session.get(NetworkNode, node_id)
        if node is None:
            raise ToolInputError(f"No node with id={node_id}")

        baseline: dict[str, str] = {}
        current: dict[str, str] = {}
        for config in session.query(NodeConfig).filter_by(node_id=node_id):
            (baseline if config.is_baseline else current)[config.key] = config.value

        drift = [
            DriftEntry(key=key, baseline_value=value, current_value=current.get(key))
            for key, value in baseline.items()
            if current.get(key) != value
        ]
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
