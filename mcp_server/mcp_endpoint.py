"""Serves the tool registry over the Model Context Protocol, at /mcp.

This is what an AI assistant connects to. It uses the same token, scopes,
validation and audit log as the plain HTTP routes, because every call still
goes through ToolRegistry.call.

The approval endpoints are deliberately not reachable from here.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from anyio.to_thread import run_sync
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import MCPError
from mcp_types import (
    INVALID_PARAMS,
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
    ToolAnnotations,
)
from pydantic import ValidationError
from pydantic_core import to_jsonable_python
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import Receive, Send
from starlette.types import Scope as AsgiScope

from mcp_server.auth import CallerContext, Scope, authenticate_request
from mcp_server.errors import AuthenticationError, NetPilotError, UnknownToolError
from mcp_server.tools.base import ToolRegistry, ToolSpec

# A web page must not be able to reach this server through the user's browser,
# so only requests addressed to this machine are accepted.
_LOCAL_ONLY = TransportSecuritySettings(
    allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"],
    allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"],
)


class McpEndpoint:
    """ASGI app that authenticates a request, then hands it to the MCP SDK."""

    def __init__(self, registry: ToolRegistry, version: str) -> None:
        self._registry = registry
        self._server = Server(
            "netpilot",
            version=version,
            on_list_tools=self._list_tools,
            on_call_tool=self._call_tool,
        )
        self._sessions: StreamableHTTPSessionManager | None = None

    @asynccontextmanager
    async def run(self) -> AsyncIterator[None]:
        """Must be active while requests are served."""
        # Stateless: each request carries its token, and nothing is kept
        # between requests that another caller could pick up.
        self._sessions = StreamableHTTPSessionManager(
            self._server, stateless=True, json_response=True, security_settings=_LOCAL_ONLY
        )
        async with self._sessions.run():
            yield
        self._sessions = None

    async def __call__(self, scope: AsgiScope, receive: Receive, send: Send) -> None:
        if self._sessions is None:
            raise RuntimeError("McpEndpoint.run() is not active")
        request = Request(scope)
        try:
            # Read back by the handlers below through the same request state.
            request.state.caller = authenticate_request(
                request.headers.get("authorization", ""), "mcp"
            )
        except AuthenticationError as exc:
            response = JSONResponse(
                {"detail": str(exc)},
                status_code=exc.status_code,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return
        await self._sessions.handle_request(scope, receive, send)

    async def _list_tools(
        self, ctx: ServerRequestContext, params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        # Only offer what this token can use, so an assistant doesn't plan
        # around tools that would refuse it.
        granted = _caller(ctx).granted_scopes
        return ListToolsResult(
            tools=[
                _describe(spec)
                for spec in self._registry.list()
                if spec.required_scope.value in granted
            ]
        )

    async def _call_tool(
        self, ctx: ServerRequestContext, params: CallToolRequestParams
    ) -> CallToolResult:
        try:
            # Handlers block on the database or network, so keep them off the event loop.
            result = await run_sync(
                self._registry.call, params.name, _caller(ctx), params.arguments or {}
            )
        except UnknownToolError as exc:
            raise MCPError(INVALID_PARAMS, str(exc)) from exc
        except (NetPilotError, ValidationError) as exc:
            # Reported as a result, so the assistant can read it and adjust.
            return CallToolResult(content=[TextContent(text=str(exc))], is_error=True)

        data = to_jsonable_python(result)
        return CallToolResult(
            content=[TextContent(text=json.dumps(data))],
            # Most protocol versions only allow an object here, not a list.
            structured_content=data if isinstance(data, dict) else {"result": data},
        )


def _caller(ctx: ServerRequestContext) -> CallerContext:
    assert ctx.request is not None  # always set by the HTTP transport
    return ctx.request.state.caller


def _describe(spec: ToolSpec) -> Tool:
    return Tool(
        name=spec.name,
        description=spec.description,
        input_schema=spec.input_schema(),
        annotations=ToolAnnotations(
            read_only_hint=spec.required_scope is Scope.READ,
            destructive_hint=spec.required_scope is Scope.MUTATE,
        ),
    )
