"""The tools this server offers. To add one, write its module and list it here."""

from __future__ import annotations

from mcp_server.tools import config_validate, k8s_inspect, network_inventory, tf_plan_analyze
from mcp_server.tools.base import ToolRegistry


def build_registry() -> ToolRegistry:
    return ToolRegistry(
        [
            config_validate.SPEC,
            k8s_inspect.SPEC,
            network_inventory.SPEC,
            tf_plan_analyze.SPEC,
        ]
    )
