# NetPilot architecture

NetPilot is a FastAPI service that exposes a small set of infrastructure
inspection tools to AI assistants over the Model Context Protocol (MCP), and
over plain HTTP for people. Both serve the same registry of tools, which
knows nothing about either.

This document describes the system **as it exists today** (Milestone 3).

## Code layout

| Module | Responsibility |
|---|---|
| `mcp_server/main.py` | Puts the app together and serves the tools over plain HTTP |
| `mcp_server/mcp_endpoint.py` | Serves the tools over MCP |
| `mcp_server/tools/base.py` | `ToolSpec` and `ToolRegistry`: the checks every tool call goes through |
| `mcp_server/tools/catalog.py` | The list of tools this server offers |
| `mcp_server/tools/<tool>.py` | One tool: its arguments, result, handler and `SPEC` |
| `mcp_server/approvals.py` | HTTP endpoints a person uses to approve or reject a change |
| `mcp_server/remediation.py` | The states a remediation request moves through |
| `mcp_server/drift.py` | Comparing a node with its baseline |
| `mcp_server/auth.py` | Tokens and scopes |
| `mcp_server/audit.py` | The audit log |
| `mcp_server/errors.py` | Errors a caller can be told about, and their HTTP status |
| `mcp_server/config.py` | Server settings |
| `network_sim/` | The simulated network and its database |

Dependencies point one way: `main` and `mcp_endpoint` use the registry, the
registry runs the tools, and tools use `network_sim`. The simulator never
imports the server, and tools never import anything from HTTP or MCP.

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

The registry is served in two ways:

| Endpoint | Purpose |
|---|---|
| `/mcp` | MCP over streamable HTTP, for AI assistants |
| `GET /mcp/tools` | Authenticated list of tools and their input schemas |
| `POST /mcp/tools/{tool_name}/call` | Authenticate, then hand over to `ToolRegistry.call` |

`GET /health` says the process is up. `GET /ready` returns 503 unless the
database can be reached and has its tables. Neither needs a token.

The MCP endpoint differs from the plain routes in a few ways:

- It lists only the tools the token's scopes allow. Calling any other tool is
  still refused and logged.
- Tool errors come back as readable results, so the assistant can adjust.
  Details of unexpected errors stay in the server log.
- It keeps no sessions, and checks the token on every request.
- It only accepts requests addressed to `localhost`, so a web page can't reach
  it through someone's browser.
- The approval endpoints can't be reached through it.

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
| `plan` | Compute or analyze a proposed change without applying it | `tf_plan_analyze`, `propose_remediation` |
| `mutate` | Apply a change | `apply_remediation`, with human approval |

The server refuses to start if the API token is missing, shorter than 16
characters, or the example value this repo once shipped with.

The scope check is exact: a token must hold the scope the
tool declares. `tf_plan_analyze` requires `plan` even though it does not
mutate anything, because Terraform plan JSON can leak infrastructure
topology.

## Human approval

`apply_remediation` is the only tool that changes anything, and holding
`mutate` is not enough to use it. A fix takes three steps:

1. The assistant calls `propose_remediation` (`plan` scope). It stores the
   exact changes as a pending request and touches nothing else.
2. A person reviews the request at `GET /approvals` and approves or rejects
   it. These endpoints take `NETPILOT_APPROVER_TOKEN`, are not in the tool
   list, and refuse the assistant's token. The server won't start if the two
   tokens are the same, and nothing can be approved while the approver
   token is blank.
3. The assistant calls `apply_remediation` with the request id.

An approval covers only the changes in that request, works once, and expires
after `APPROVAL_TTL_MINUTES` (default 15). If the node's config has changed
since the proposal, the call fails and nothing is applied.

The changes are made to the simulated network in the database. There is one
shared approver token, so the audit log shows that a request was approved
but not which person approved it.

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
    AI["AI assistant"]
    Client["curl / API docs"]
    MCP["MCP endpoint<br/>/mcp"]
    Person["Person<br/>(approver token)"]
    API["FastAPI<br/>mcp_server/main.py"]
    Auth["authenticate +<br/>CallerContext"]
    Registry["ToolRegistry"]
    Tools["Tool handlers"]
    PG["Postgres / SQLite<br/>network inventory"]
    Kind["kind cluster<br/>kubeconfig"]
    TF["Terraform plan JSON<br/>on disk"]

    Client -->|"Bearer token + JSON args"| API
    Person -->|"approve / reject"| API
    API -->|"/approvals"| PG
    AI -->|"Bearer token + MCP"| MCP
    MCP --> Auth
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
- `propose_remediation`, `apply_remediation` and the approval endpoints use the
  same database.
- `k8s_inspect` uses the official Kubernetes Python client against one fixed
  kubeconfig context, `KUBE_CONTEXT` (default `kind-netpilot`, a local `kind`
  cluster). It ignores the current `kubectl` context, so it can't inspect
  another cluster by accident. The server does not create the cluster.
- `tf_plan_analyze` parses an existing `terraform show -json` document.
  It never runs Terraform, only reads files inside `TF_PLAN_DIR`, and returns
  attribute names but never values. The sample module in `infra/terraform/`
  targets LocalStack (also in `docker-compose.yml`).

## What is explicitly out of scope today

- Any tool that writes to the cluster or Terraform state
- Separate accounts for approvers
- Reaching the MCP endpoint from another machine
