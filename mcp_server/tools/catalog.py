"""The tools this server offers. To add one, write its module and list it here."""

from __future__ import annotations

from mcp_server.tools import (
    apply_remediation,
    config_validate,
    k8s_inspect,
    network_inventory,
    propose_remediation,
    tf_plan_analyze,
)
from mcp_server.tools.base import ToolRegistry


def build_registry() -> ToolRegistry:
    return ToolRegistry(
        [
            apply_remediation.SPEC,
            config_validate.SPEC,
            k8s_inspect.SPEC,
            network_inventory.SPEC,
            propose_remediation.SPEC,
            tf_plan_analyze.SPEC,
        ]
    )
