# NetPilot architecture

NetPilot is a FastAPI service that exposes a small set of infrastructure
inspection tools over HTTP. Tools are registered in a transport-agnostic
registry so the same handlers can later be served over a real MCP
transport without rewriting tool logic.

This document describes the system **as it exists today** (Milestone 2).
Milestone 3 will add the one mutating tool (`apply_remediation`) behind a
human-approval gate; nothing in that work is implemented yet.

## Code layout

| Module | Responsibility |
|---|---|
| `mcp_server/main.py` | HTTP only: routes, reading the bearer token, turning errors into responses |
| `mcp_server/tools/base.py` | `ToolSpec` and `ToolRegistry`: the checks every tool call goes through |
| `mcp_server/tools/catalog.py` | The list of tools this server offers |
| `mcp_server/tools/<tool>.py` | One tool: its arguments, result, handler and `SPEC` |
| `mcp_server/auth.py` | Tokens and scopes |
| `mcp_server/audit.py` | The audit log |
| `mcp_server/errors.py` | Errors a caller can be told about, and their HTTP status |
| `mcp_server/config.py` | Server settings |
| `network_sim/` | The simulated network and its database |

Dependencies point one way: `main` uses the registry, the registry runs the
tools, and tools use `network_sim`. The simulator never imports the server,
and tools never import anything from HTTP.

## Tool registry

A tool is a handler function plus a `ToolSpec`:

- `name` / `description`
- `required_scope` (`read`, `plan`, or `mutate`)
- `args_model` (Pydantic), used both to validate arguments and for the
  `input_schema()` advertised to clients
- `handler`, called as `handler(**validated_args)`
- `summarise`, which turns a result into one line for the audit log

`ToolRegistry.call` is the only way to run a tool. In order, it:

1. finds the tool
2. checks the caller holds the required scope
3. validates the arguments
4. runs the handler and writes the audit line

Handlers contain none of this, so a new tool can't forget a check. To add
one, write its module with a `SPEC` and list it in `catalog.py`.

`mcp_server/main.py` exposes the registry through two endpoints:

| HTTP | Purpose |
|---|---|
| `GET /mcp/tools` | Authenticated list of tools and their input schemas |
| `POST /mcp/tools/{tool_name}/call` | Authenticate, then hand over to `ToolRegistry.call` |

Swapping HTTP for MCP later means changing this file, not the tools.

## Auth and scopes

`mcp_server/auth.py` is the permission boundary. A caller presents a Bearer
token; `authenticate()` maps it to a `CallerContext` with a set of granted
scopes (from `NETPILOT_TOKEN_SCOPES`). A mismatch is a generic
"invalid or missing token" error — the audit log can distinguish unknown
vs wrong token; the HTTP response does not.

Scopes, low to high privilege:

| Scope | Meaning | Tools today |
|---|---|---|
| `read` | Inspect state | `network_inventory`, `config_validate`, `k8s_inspect` |
| `plan` | Compute or analyze a proposed change without applying it | `tf_plan_analyze` |
| `mutate` | Apply a change | none (reserved for Milestone 3) |

The scope check is exact: a token must hold the scope the
tool declares. `tf_plan_analyze` requires `plan` even though it does not
mutate anything, because Terraform plan JSON can leak infrastructure
topology.

Milestone 3 will keep this same model and add a **human-approval gate**
on the one mutating tool: holding `mutate` will not be enough by itself
to apply a change.

## Audit logging

`mcp_server/audit.py` writes one JSON line per tool call to
`AUDIT_LOG_PATH` (success or failure). Each line includes the tool name,
required scope, arguments, status, a short result summary, any error, and
duration. The registry wraps every handler in
`audit_call`, a context manager that records exceptions and re-raises them.

Calls turned away before a tool runs are logged too, with status `refused`
and a reason: `missing token`, `wrong token`, `missing scope`,
`unknown tool` or `invalid arguments`. These lines hold argument names but
not values, and never the token that was presented.

This is independent of chat history. After the fact you can answer "what
did the AI layer actually call" from the log file alone.

## Request path

```mermaid
flowchart LR
    Client["Client<br/>(curl / AI assistant)"]
    API["FastAPI<br/>mcp_server/main.py"]
    Auth["authenticate +<br/>CallerContext"]
    Registry["ToolRegistry"]
    Tools["Tool handlers"]
    PG["Postgres / SQLite<br/>network inventory"]
    Kind["kind cluster<br/>kubeconfig"]
    TF["Terraform plan JSON<br/>on disk"]

    Client -->|"Bearer token + JSON args"| API
    API --> Auth
    Auth --> Registry
    Registry --> Tools
    Tools --> PG
    Tools --> Kind
    Tools --> TF
```

- `network_inventory` / `config_validate` read the simulated network from
  SQLAlchemy (`DATABASE_URL`: SQLite by default, Postgres via
  `docker-compose`).
- `k8s_inspect` uses the official Kubernetes Python client against one fixed
  kubeconfig context, `KUBE_CONTEXT` (default `kind-netpilot`, a local `kind`
  cluster). It ignores the current `kubectl` context, so it can't inspect
  another cluster by accident. The server does not create the cluster.
- `tf_plan_analyze` parses an existing `terraform show -json` document.
  It never runs Terraform, only reads files inside `TF_PLAN_DIR`, and returns
  attribute names but never values. The sample module in `infra/terraform/`
  targets LocalStack (also in `docker-compose.yml`).

## What is explicitly out of scope until Milestone 3

- Any tool that writes to the cluster, Terraform state, or the
  simulated network
- A human-approval / second-token gate for mutations
- A real MCP protocol transport (the registry is already shaped for it)
