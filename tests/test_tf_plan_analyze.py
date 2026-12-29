from __future__ import annotations

import json

import pytest

from mcp_server.auth import CallerContext
from mcp_server.auth import PermissionError as NetPilotPermissionError
from mcp_server.config import settings
from mcp_server.tools.tf_plan_analyze import tf_plan_analyze

URL = "/mcp/tools/tf_plan_analyze/call"
CTX = CallerContext(token="t", granted_scopes={"plan"})


@pytest.fixture
def plan_dir(tmp_path, monkeypatch):
    directory = tmp_path / "plans"
    directory.mkdir()
    monkeypatch.setattr(settings, "tf_plan_dir", str(directory))
    return directory


def write_plan(directory, *resources, name="plan.json"):
    changes = [
        {
            "address": f"{type_}.this",
            "type": type_,
            "change": {"actions": actions, "before": before, "after": after},
        }
        for type_, actions, before, after in resources
    ]
    (directory / name).write_text(
        json.dumps({"format_version": "1.2", "resource_changes": changes})
    )


def test_sample_plan_from_real_terraform(client, auth_headers):
    resp = client.post(URL, headers=auth_headers, json={"plan_file": "sample.json"})
    assert resp.status_code == 200
    result = resp.json()
    assert result["summary"] == {"create": 3, "update": 0, "delete": 0, "replace": 0}
    assert {(r["severity"], r["address"]) for r in result["risks"]} == {
        ("high", "aws_iam_policy.automation"),
        ("high", "aws_security_group.mgmt"),
    }


def test_requires_plan_scope():
    read_only = CallerContext(token="t", granted_scopes={"read"})
    with pytest.raises(NetPilotPermissionError):
        tf_plan_analyze(read_only, plan_file="sample.json")


def test_missing_scope_returns_403(client, auth_headers, monkeypatch):
    monkeypatch.setattr(settings, "netpilot_token_scopes", "read")
    resp = client.post(URL, headers=auth_headers, json={"plan_file": "sample.json"})
    assert resp.status_code == 403


def test_attribute_values_never_leave_the_tool(plan_dir):
    write_plan(
        plan_dir,
        (
            "aws_db_instance",
            ["update"],
            {"password": "old-secret", "port": 5432},
            {"password": "new-secret", "port": 5432},
        ),
    )
    result = tf_plan_analyze(CTX, plan_file="plan.json")
    assert result.changes[0].changed_attributes == ["password"]
    assert "secret" not in result.model_dump_json()


@pytest.mark.parametrize("actions", [["delete", "create"], ["create", "delete"]])
def test_replacing_stateful_resource_is_high_risk(plan_dir, actions):
    write_plan(plan_dir, ("aws_db_instance", actions, {"engine": "a"}, {"engine": "b"}))
    result = tf_plan_analyze(CTX, plan_file="plan.json")
    assert result.summary["replace"] == 1
    assert result.risks[0].severity == "high"


def test_deleting_stateless_resource_is_medium_risk(plan_dir):
    write_plan(plan_dir, ("aws_instance", ["delete"], {"ami": "a"}, None))
    result = tf_plan_analyze(CTX, plan_file="plan.json")
    assert result.summary["delete"] == 1
    assert [r.severity for r in result.risks] == ["medium"]


def test_no_op_and_read_are_ignored(plan_dir):
    write_plan(
        plan_dir,
        ("aws_instance", ["no-op"], {"ami": "a"}, {"ami": "a"}),
        ("aws_ami", ["read"], None, {"id": "x"}),
    )
    result = tf_plan_analyze(CTX, plan_file="plan.json")
    assert result.changes == []
    assert result.risks == []


@pytest.mark.parametrize(
    ("type_", "after"),
    [
        ("aws_security_group", {"ingress": [{"ipv6_cidr_blocks": ["::/0"]}]}),
        ("aws_security_group_rule", {"type": "ingress", "cidr_blocks": ["0.0.0.0/0"]}),
        ("aws_vpc_security_group_ingress_rule", {"cidr_ipv4": "0.0.0.0/0"}),
        ("aws_s3_bucket_acl", {"acl": "public-read"}),
        (
            "aws_iam_role_policy",
            {
                "policy": json.dumps(
                    {"Statement": {"Effect": "Allow", "Action": ["*"], "Resource": "*"}}
                )
            },
        ),
    ],
)
def test_flags_risky_settings(plan_dir, type_, after):
    write_plan(plan_dir, (type_, ["create"], None, after))
    assert [r.severity for r in tf_plan_analyze(CTX, plan_file="plan.json").risks] == ["high"]


@pytest.mark.parametrize(
    ("type_", "after"),
    [
        ("aws_security_group", {"ingress": [{"cidr_blocks": ["10.0.0.0/8"]}]}),
        ("aws_security_group_rule", {"type": "egress", "cidr_blocks": ["0.0.0.0/0"]}),
        ("aws_iam_policy", {"policy": None}),
    ],
)
def test_does_not_flag_safe_settings(plan_dir, type_, after):
    write_plan(plan_dir, (type_, ["create"], None, after))
    assert tf_plan_analyze(CTX, plan_file="plan.json").risks == []


def test_cannot_read_outside_plan_dir(client, auth_headers, plan_dir):
    outside = plan_dir.parent
    write_plan(outside, name="outside.json")
    (plan_dir / "link.json").symlink_to(outside / "outside.json")

    for path in ("../outside.json", str(outside / "outside.json"), "link.json"):
        resp = client.post(URL, headers=auth_headers, json={"plan_file": path})
        assert resp.status_code == 422, path
        assert "No plan file" in resp.json()["detail"]


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[]",
        "{}",
        '{"format_version": "1.2", "resource_changes": [{}]}',
        '{"format_version": "1.2", "resource_changes": "nope"}',
    ],
)
def test_malformed_plan_returns_422(client, auth_headers, plan_dir, content):
    (plan_dir / "bad.json").write_text(content)
    resp = client.post(URL, headers=auth_headers, json={"plan_file": "bad.json"})
    assert resp.status_code == 422


def test_null_byte_in_name_returns_422(client, auth_headers):
    resp = client.post(URL, headers=auth_headers, json={"plan_file": "a\x00b"})
    assert resp.status_code == 422
