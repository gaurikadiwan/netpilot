"""Tool definition and registry.

A tool is a handler function plus a ToolSpec describing it. Handlers hold
only the tool's own logic: ToolRegistry.call is the single way in, and does
the scope check, argument validation and audit logging for all of them, so a
new tool can't forget one.

Nothing here knows about HTTP, so the same registry can later be served over
the real MCP protocol without changing any tool.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from mcp_server.audit import audit_call, audit_refusal
from mcp_server.auth import CallerContext, Scope
from mcp_server.errors import PermissionDeniedError, UnknownToolError


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    required_scope: Scope
    args_model: type[BaseModel]
    # Called with the fields of args_model as keyword arguments.
    handler: Callable[..., Any]
    # One line about a result, for the audit log.
    summarise: Callable[[Any], str]

    def input_schema(self) -> dict:
        return self.args_model.model_json_schema()


class ToolRegistry:
    def __init__(self, specs: Iterable[ToolSpec] = ()) -> None:
        self._tools: dict[str, ToolSpec] = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"Tool '{spec.name}' is already registered.")
        self._tools[spec.name] = spec

    def list(self) -> list[ToolSpec]:
        return sorted(self._tools.values(), key=lambda t: t.name)

    def call(self, name: str, ctx: CallerContext, args: dict[str, Any]) -> Any:
        """Run a tool. Writes exactly one audit line, whatever happens."""
        spec = self._tools.get(name)
        if spec is None:
            audit_refusal(name, "unknown tool", argument_names=sorted(args))
            raise UnknownToolError(f"Unknown tool: '{name}'")

        # Scope comes before validation, so a caller without permission
        # learns nothing about the tool's arguments.
        scope = spec.required_scope
        try:
            ctx.require_scope(scope)
        except PermissionDeniedError:
            audit_refusal(name, "missing scope", scope.value, sorted(args))
            raise
        try:
            parsed = spec.args_model.model_validate(args).model_dump()
        except ValidationError:
            audit_refusal(name, "invalid arguments", scope.value, sorted(args))
            raise

        with audit_call(name, scope.value, parsed) as record:
            result = spec.handler(**parsed)
            record.result_summary = spec.summarise(result)
            return result
