"""NetPilot server entrypoint.

Puts the app together and serves the tool registry over plain HTTP, which is
handy for curl and for the API docs page. AI assistants use the MCP endpoint
in mcp_endpoint.py instead. Both run the same registry.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Body, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.routing import Route

from mcp_server.approvals import router as approvals_router
from mcp_server.auth import authenticate_request
from mcp_server.errors import NetPilotError
from mcp_server.mcp_endpoint import McpEndpoint
from mcp_server.tools.catalog import build_registry
from network_sim.database import check_db, init_db

logger = logging.getLogger("netpilot")

VERSION = "0.1.0"
registry = build_registry()
mcp_endpoint = McpEndpoint(registry, VERSION)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    async with mcp_endpoint.run():
        yield


app = FastAPI(
    title="NetPilot",
    description="MCP-style infrastructure inspection tools with permission "
    "boundaries and audit logging.",
    version=VERSION,
    lifespan=lifespan,
)
app.include_router(approvals_router)
app.router.routes.append(Route("/mcp", endpoint=mcp_endpoint))


@app.exception_handler(NetPilotError)
def _handle_netpilot_error(_: Request, exc: NetPilotError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": str(exc)})


@app.get("/health")
def health() -> dict:
    """Whether the process is up. Doesn't check anything it depends on."""
    return {"status": "ok"}


@app.get("/ready")
def ready() -> JSONResponse:
    """Whether the server can do its job: 503 while the database can't be used."""
    try:
        check_db()
    except SQLAlchemyError:
        # The details can include the database address, so they stay in the log.
        logger.exception("Readiness check failed")
        return JSONResponse(status_code=503, content={"status": "not ready"})
    return JSONResponse({"status": "ready"})


@app.get("/mcp/tools")
def list_tools(authorization: str = Header(default="")) -> list[dict]:
    authenticate_request(authorization, "tools/list")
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
    ctx = authenticate_request(authorization, tool_name)
    try:
        return registry.call(tool_name, ctx, args)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
