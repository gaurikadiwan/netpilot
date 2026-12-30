# NetPilot

An MCP-style infrastructure copilot backend: controlled, permission-scoped
tools an AI assistant can call to inspect a simulated network — without
being able to silently change anything.

This is a **personal portfolio project**. All network data, devices, and
"incidents" are simulated. No real infrastructure is touched.

## Why this exists

Infrastructure/network engineers increasingly want AI assistants that can
answer questions like *"which devices have config drift?"* — but handing
an LLM unrestricted tool access to production infrastructure is a real
risk. NetPilot is a small, honest demonstration of the pattern that makes
that safe: every tool declares an explicit permission level
(`read` / `plan` / `mutate`), mutating actions require a separate
approval token, and every call is audit-logged.

## Status: Milestone 3 — Changes with human approval

- [x] Simulated network inventory (Postgres)
- [x] `network_inventory` tool (read-only)
- [x] `config_validate` tool (read-only, flags config drift against baseline)
- [x] Token-based auth with per-tool permission scopes
- [x] Structured audit logging
- [x] `k8s_inspect` tool (read-only, deployment and pod health in a local kind cluster)
- [x] `tf_plan_analyze` tool (plan scope, flags risky changes in a Terraform plan)
- [x] `propose_remediation` and `apply_remediation` tools (a change needs human approval first)
- [x] MCP endpoint, so AI assistants can use the tools directly
- [ ] Milestone 4 — CI/CD pipeline, Prometheus metrics, demo

See [ARCHITECTURE.md](./ARCHITECTURE.md) for the full system design.

## Tech stack

| Layer | Choice |
|---|---|
| API | FastAPI |
| DB | PostgreSQL + SQLAlchemy 2.0 |
| Validation | Pydantic v2 |
| Auth | Bearer token, per-tool scopes |
| Tests | pytest |
| Lint/format | Ruff, Black |

## Tool interface

AI assistants connect over the [Model Context Protocol](https://modelcontextprotocol.io)
at `/mcp`. The same tools are also available as plain HTTP endpoints, which
are easier to try with curl. Both go through one registry
(`mcp_server/tools/base.py`), so permissions, validation and audit logging
are identical.

## Quickstart

```bash
# 1. Install deps
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# 2. Configure environment. The server won't start until you set a token.
cp .env.example .env
python -c "import secrets; print(secrets.token_hex(16))"   # paste into .env as NETPILOT_API_TOKEN
set -a; source .env; set +a   # lets the curl examples below use the token

# 3. Seed simulated network data
python -m network_sim.seed

# 4. Run the server
uvicorn mcp_server.main:app --reload
```

API docs: http://localhost:8000/docs

This uses SQLite, so there is nothing else to start. To use Postgres instead,
run `docker compose up -d` and set
`DATABASE_URL=postgresql+psycopg2://netpilot:netpilot@localhost:5432/netpilot` in `.env`.

## Example calls

```bash
curl -s http://localhost:8000/mcp/tools \
  -H "Authorization: Bearer $NETPILOT_API_TOKEN"

curl -s -X POST http://localhost:8000/mcp/tools/network_inventory/call \
  -H "Authorization: Bearer $NETPILOT_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"site": "BNE-01", "status": "degraded"}'

curl -s -X POST http://localhost:8000/mcp/tools/config_validate/call \
  -H "Authorization: Bearer $NETPILOT_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"node_id": 3}'
```

## Connecting an AI assistant

Start the server, then add it to any MCP client that supports HTTP servers.
Many clients take a config like this:

```json
{
  "mcpServers": {
    "netpilot": {
      "type": "http",
      "url": "http://localhost:8000/mcp",
      "headers": { "Authorization": "Bearer YOUR_NETPILOT_API_TOKEN" }
    }
  }
}
```

That file holds your token, so don't commit it. `.mcp.json` is git-ignored
here for that reason. Never give the assistant `NETPILOT_APPROVER_TOKEN`.

The assistant only sees the tools its token's scopes allow. The endpoint
only accepts requests addressed to `localhost`.

## Trying the Milestone 2 tools

`tf_plan_analyze` works straight away on the included sample plan:

```bash
curl -s -X POST http://localhost:8000/mcp/tools/tf_plan_analyze/call \
  -H "Authorization: Bearer $NETPILOT_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"plan_file": "sample.json"}'
```

To analyze a plan of your own from the sample module (LocalStack doesn't
need to be running for a first plan):

```bash
cd infra/terraform
terraform init
terraform plan -out demo.tfplan
terraform show -json demo.tfplan > ../plans/demo.json
```

Plan files can contain secrets in plain text, so everything in
`infra/plans/` except the sample is git-ignored.

To apply the module, start LocalStack first with
`docker compose --profile localstack up -d`.

`k8s_inspect` needs a local [kind](https://kind.sigs.k8s.io/) cluster:

```bash
kind create cluster --name netpilot
kubectl --context kind-netpilot apply -f infra/k8s/demo.yaml

curl -s -X POST http://localhost:8000/mcp/tools/k8s_inspect/call \
  -H "Authorization: Bearer $NETPILOT_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"namespace": "netpilot-demo"}'
```

It only uses the `kind-netpilot` kubeconfig context (`KUBE_CONTEXT`), so it
won't touch any other cluster you have configured.

## Fixing drift, with human approval

The assistant can propose a fix but can't approve it. To try both sides, set
these in `.env`, load it again with `set -a; source .env; set +a`, and restart
the server:

```bash
NETPILOT_TOKEN_SCOPES=read,plan,mutate
NETPILOT_APPROVER_TOKEN=   # a second token, different from NETPILOT_API_TOKEN
```

```bash
# Assistant: propose resetting node 3 to its baseline. Note the request_id.
curl -s -X POST http://localhost:8000/mcp/tools/propose_remediation/call \
  -H "Authorization: Bearer $NETPILOT_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"node_id": 3}'

# Person: review what's waiting, then approve it (or use /reject).
curl -s http://localhost:8000/approvals \
  -H "Authorization: Bearer $NETPILOT_APPROVER_TOKEN"
curl -s -X POST http://localhost:8000/approvals/1/approve \
  -H "Authorization: Bearer $NETPILOT_APPROVER_TOKEN"

# Assistant: apply it. Before approval, this returns 403.
curl -s -X POST http://localhost:8000/mcp/tools/apply_remediation/call \
  -H "Authorization: Bearer $NETPILOT_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"request_id": 1}'
```

## Testing

```bash
pytest -v
```

## Roadmap

See the Status checklist above — what's left is CI/CD
and observability.

## License

MIT
