"""NetPilot server entrypoint: serves the tool registry over HTTP.

This file only translates between HTTP and the registry. Serving the same
tools over a real MCP transport later means adding a sibling to this file,
not changing anything it calls.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import Body, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from mcp_server.approvals import router as approvals_router
from mcp_server.audit import audit_refusal
from mcp_server.auth import CallerContext, authenticate
from mcp_server.errors import AuthenticationError, NetPilotError
from mcp_server.tools.catalog import build_registry
from network_sim.database import init_db


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="NetPilot",
    description="MCP-style infrastructure inspection tools with permission "
    "boundaries and audit logging.",
    version="0.1.0",
    lifespan=lifespan,
)
app.include_router(approvals_router)
registry = build_registry()


@app.exception_handler(NetPilotError)
def _handle_netpilot_error(_: Request, exc: NetPilotError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": str(exc)})


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/ready")
def ready() -> dict:
    return {"status": "ready"}


@app.get("/mcp/tools")
def list_tools(authorization: str = Header(default="")) -> list[dict]:
    _authenticate(authorization, "tools/list")
    return [
        {
            "name": spec.name,
            "description": spec.description,
            "required_scope": spec.required_scope.value,
            "input_schema": spec.input_schema(),
        }
        for spec in registry.list()
    ]


@app.post("/mcp/tools/{tool_name}/call")
def call_tool(
    tool_name: str,
    args: dict[str, Any] = Body(default_factory=dict),
    authorization: str = Header(default=""),
) -> Any:
    ctx = _authenticate(authorization, tool_name)
    try:
        return registry.call(tool_name, ctx, args)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _authenticate(authorization: str, tool_name: str) -> CallerContext:
    if not authorization.lower().startswith("bearer "):
        audit_refusal(tool_name, "missing token")
        raise AuthenticationError("Missing or malformed Authorization header.")
    token = authorization.split(" ", 1)[1].strip()
    try:
        return authenticate(token)
    except AuthenticationError:
        audit_refusal(tool_name, "wrong token")
        raise
