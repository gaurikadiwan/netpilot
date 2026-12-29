"""tf_plan_analyze -- plan-scoped tool.

Reads a `terraform show -json` document and reports what the plan would do
and which changes deserve a closer look. It never runs Terraform.

Requires the `plan` scope: nothing is changed, but a plan describes the
infrastructure in detail. For the same reason only attribute *names* are
returned, never values -- plan JSON stores secrets in plain text, including
the ones Terraform's own output masks as sensitive.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from mcp_server.auth import Scope
from mcp_server.config import settings
from mcp_server.errors import ToolInputError
from mcp_server.tools.base import ToolSpec

_MAX_PLAN_BYTES = 10 * 1024 * 1024
_ANYWHERE = {"0.0.0.0/0", "::/0"}
_PUBLIC_ACLS = {"public-read", "public-read-write"}

# Losing one of these loses data, not just a resource that can be recreated.
_STATEFUL_TYPES = {
    "aws_db_instance",
    "aws_dynamodb_table",
    "aws_ebs_volume",
    "aws_efs_file_system",
    "aws_rds_cluster",
    "aws_s3_bucket",
}

Action = Literal["create", "update", "delete", "replace"]


class TfPlanAnalyzeArgs(BaseModel):
    plan_file: str = Field(
        min_length=1,
        max_length=255,
        description="Plan JSON file name, relative to the server's plan directory.",
    )


class ResourceChange(BaseModel):
    address: str
    action: Action
    changed_attributes: list[str]


class Risk(BaseModel):
    severity: Literal["high", "medium"]
    address: str
    message: str


class TfPlanAnalyzeResult(BaseModel):
    plan_file: str
    summary: dict[Action, int]
    changes: list[ResourceChange]
    risks: list[Risk]


def _load_plan(plan_file: str) -> dict[str, Any]:
    """Read a plan from the configured directory, and from nowhere else."""
    root = Path(settings.tf_plan_dir).resolve()
    try:
        # resolve() follows symlinks and "..", so this checks the real target.
        path = (root / plan_file).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ToolInputError(f"No plan file named '{plan_file}'")
        if path.stat().st_size > _MAX_PLAN_BYTES:
            raise ToolInputError("Plan file is larger than the 10 MB limit")
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ToolInputError(
            "Plan file is not JSON. Create it with `terraform show -json`."
        ) from exc
    except (OSError, ValueError) as exc:  # ValueError: a null byte in the name
        raise ToolInputError(f"Can't read plan file '{plan_file}'") from exc

    if not isinstance(plan, dict) or "format_version" not in plan:
        raise ToolInputError("File is not a Terraform plan. Create it with `terraform show -json`.")
    return plan


def _classify(actions: list[str]) -> Action | None:
    if set(actions) == {"create", "delete"}:
        return "replace"
    if actions == ["create"]:
        return "create"
    if actions == ["update"]:
        return "update"
    if actions == ["delete"]:
        return "delete"
    return None  # no-op, read, forget: nothing in the infrastructure changes


def _changed_attributes(change: dict[str, Any]) -> list[str]:
    before = change.get("before") or {}
    after = change.get("after") or {}
    unknown = change.get("after_unknown") or {}
    changed = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    # Values only known after apply are missing from `after`.
    changed |= {k for k, v in unknown.items() if v is True}
    return sorted(changed)


def _open_to_anywhere(rule: dict[str, Any]) -> bool:
    cidrs = [
        *(rule.get("cidr_blocks") or []),
        *(rule.get("ipv6_cidr_blocks") or []),
        rule.get("cidr_ipv4"),
        rule.get("cidr_ipv6"),
    ]
    return any(cidr in _ANYWHERE for cidr in cidrs)


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def _allows_everything(policy_json: Any) -> bool:
    """True if a policy allows every action on every resource."""
    try:
        policy = json.loads(policy_json)
    except (TypeError, json.JSONDecodeError):
        return False  # unknown until apply, or not a policy document
    if not isinstance(policy, dict):
        return False
    return any(
        isinstance(statement, dict)
        and statement.get("Effect") == "Allow"
        and "*" in _as_list(statement.get("Action"))
        and "*" in _as_list(statement.get("Resource"))
        for statement in _as_list(policy.get("Statement"))
    )


def _find_risks(address: str, type_: str, action: Action, after: dict[str, Any]) -> list[Risk]:
    risks: list[Risk] = []

    def add(severity: Literal["high", "medium"], message: str) -> None:
        risks.append(Risk(severity=severity, address=address, message=message))

    if action in ("delete", "replace"):
        verb = "deletes" if action == "delete" else "destroys and recreates"
        if type_ in _STATEFUL_TYPES:
            add("high", f"Plan {verb} a resource that stores data")
        else:
            add("medium", f"Plan {verb} this resource")

    if type_ == "aws_security_group":
        if any(_open_to_anywhere(rule) for rule in after.get("ingress") or []):
            add("high", "Inbound traffic is allowed from any address")
    elif type_ == "aws_vpc_security_group_ingress_rule" or (
        type_ == "aws_security_group_rule" and after.get("type") == "ingress"
    ):
        if _open_to_anywhere(after):
            add("high", "Inbound traffic is allowed from any address")
    elif type_ in ("aws_s3_bucket", "aws_s3_bucket_acl"):
        if after.get("acl") in _PUBLIC_ACLS:
            add("high", "Bucket ACL makes objects public")
    elif type_.startswith("aws_iam_") and _allows_everything(after.get("policy")):
        add("high", "IAM policy allows every action on every resource")

    return risks


def tf_plan_analyze(plan_file: str) -> TfPlanAnalyzeResult:
    plan = _load_plan(plan_file)

    summary: dict[Action, int] = {"create": 0, "update": 0, "delete": 0, "replace": 0}
    changes: list[ResourceChange] = []
    risks: list[Risk] = []

    try:
        for resource in plan.get("resource_changes") or []:
            change = resource["change"]
            action = _classify(change["actions"])
            if action is None:
                continue
            address = resource["address"]
            summary[action] += 1
            changes.append(
                ResourceChange(
                    address=address,
                    action=action,
                    changed_attributes=_changed_attributes(change),
                )
            )
            risks += _find_risks(
                address, resource["type"], action, change.get("after") or {}
            )
    except (KeyError, TypeError, AttributeError) as exc:
        raise ToolInputError("Plan file does not have the expected Terraform structure") from exc

    risks.sort(key=lambda r: (r.severity != "high", r.address))
    return TfPlanAnalyzeResult(plan_file=plan_file, summary=summary, changes=changes, risks=risks)


SPEC = ToolSpec(
    name="tf_plan_analyze",
    description="Summarise a Terraform plan JSON file and flag risky changes.",
    required_scope=Scope.PLAN,
    args_model=TfPlanAnalyzeArgs,
    handler=tf_plan_analyze,
    summarise=lambda r: f"{len(r.changes)} change(s), {len(r.risks)} risk(s)",
)
