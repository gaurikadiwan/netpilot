"""Tool registry.

Each tool is a plain Python callable with a declared required scope and a
Pydantic model describing its arguments. Keeping the registry independent of
any transport (HTTP today, real MCP protocol later) means the tool
logic itself never has to change when the transport does.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from mcp_server.audit import audit_refusal
from mcp_server.auth import CallerContext, PermissionError, Scope, require_scope


class ToolUnavailableError(Exception):
    """Raised when something a tool depends on (e.g. a cluster) can't be reached."""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    required_scope: Scope
    args_model: type[BaseModel]
    handler: Callable[..., Any]

    def input_schema(self) -> dict:
        return self.args_model.model_json_schema()


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"Tool '{spec.name}' is already registered.")
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def list(self) -> list[ToolSpec]:
        return sorted(self._tools.values(), key=lambda t: t.name)

    def call(self, name: str, ctx: CallerContext, args: dict) -> Any:
        spec = self.get(name)
        if spec is None:
            audit_refusal(name, "unknown tool", argument_names=sorted(args))
            raise KeyError(f"Unknown tool: '{name}'")

        # Handlers check their scope too. Checking here first means a refused
        # call is logged, and learns nothing about the tool's arguments.
        scope = spec.required_scope
        try:
            require_scope(ctx, scope)
        except PermissionError:
            audit_refusal(name, "missing scope", scope.value, sorted(args))
            raise
        try:
            parsed = spec.args_model.model_validate(args)
        except ValidationError:
            audit_refusal(name, "invalid arguments", scope.value, sorted(args))
            raise
        return spec.handler(ctx, **parsed.model_dump())
