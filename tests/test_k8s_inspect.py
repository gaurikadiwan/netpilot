"""k8s_inspect tests. The Kubernetes API is faked, so no cluster is needed."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from kubernetes import client as k8s
from kubernetes.client.exceptions import ApiException

from mcp_server.config import settings
from mcp_server.tools import k8s_inspect as module

URL = "/mcp/tools/k8s_inspect/call"


def deployment(name, desired, ready):
    return k8s.V1Deployment(
        metadata=k8s.V1ObjectMeta(name=name),
        spec=k8s.V1DeploymentSpec(
            replicas=desired,
            selector=k8s.V1LabelSelector(),
            template=k8s.V1PodTemplateSpec(),
        ),
        status=k8s.V1DeploymentStatus(ready_replicas=ready),
    )


def pod(name, phase="Running", ready=True, restarts=0, waiting=None, conditions=None):
    state = k8s.V1ContainerState(
        waiting=k8s.V1ContainerStateWaiting(reason=waiting) if waiting else None
    )
    status = k8s.V1ContainerStatus(
        name="c", image="i", image_id="", ready=ready, restart_count=restarts, state=state
    )
    return k8s.V1Pod(
        metadata=k8s.V1ObjectMeta(name=name),
        spec=k8s.V1PodSpec(
            containers=[
                k8s.V1Container(name="c", env=[k8s.V1EnvVar(name="PW", value="hunter2")])
            ]
        ),
        status=k8s.V1PodStatus(
            phase=phase,
            container_statuses=None if conditions else [status],
            conditions=conditions,
        ),
    )


@pytest.fixture
def cluster(monkeypatch):
    """Install a fake cluster; returns a function that sets its contents."""

    def install(deployments=(), pods=(), error=None):
        def read_namespace(name, **_):
            if error:
                raise error

        core = SimpleNamespace(
            read_namespace=read_namespace,
            list_namespaced_pod=lambda ns, **_: SimpleNamespace(items=list(pods)),
        )
        apps = SimpleNamespace(
            list_namespaced_deployment=lambda ns, **_: SimpleNamespace(items=list(deployments))
        )
        monkeypatch.setattr(module, "_load_clients", lambda: (core, apps))

    return install


def test_healthy_namespace(client, auth_headers, cluster):
    cluster([deployment("web", 2, 2)], [pod("web-1"), pod("web-2")])
    resp = client.post(URL, headers=auth_headers, json={"namespace": "demo"})
    assert resp.status_code == 200
    result = resp.json()
    assert result["namespace"] == "demo"
    assert result["healthy"] is True
    assert result["deployments"] == [
        {"name": "web", "desired_replicas": 2, "ready_replicas": 2, "healthy": True}
    ]


def test_reports_why_a_pod_is_unhealthy(client, auth_headers, cluster):
    cluster(
        [deployment("api", 1, None)],
        [pod("api-1", ready=False, restarts=7, waiting="CrashLoopBackOff")],
    )
    result = client.post(URL, headers=auth_headers, json={}).json()
    assert result["healthy"] is False
    assert result["deployments"][0]["healthy"] is False
    assert result["pods"][0]["restarts"] == 7
    assert result["pods"][0]["reason"] == "CrashLoopBackOff"


def test_unschedulable_pod_without_container_status(client, auth_headers, cluster):
    condition = k8s.V1PodCondition(type="PodScheduled", status="False", reason="Unschedulable")
    cluster(pods=[pod("big-1", phase="Pending", conditions=[condition])])
    result = client.post(URL, headers=auth_headers, json={}).json()
    assert result["healthy"] is False
    assert result["pods"][0]["reason"] == "Unschedulable"


def test_completed_job_pod_is_not_a_problem(client, auth_headers, cluster):
    cluster(pods=[pod("job-1", phase="Succeeded", ready=False)])
    result = client.post(URL, headers=auth_headers, json={}).json()
    assert result["healthy"] is True
    assert result["pods"][0]["reason"] is None


def test_env_vars_are_not_returned(client, auth_headers, cluster):
    cluster(pods=[pod("web-1")])
    assert "hunter2" not in client.post(URL, headers=auth_headers, json={}).text


def test_unknown_namespace_returns_422(client, auth_headers, cluster):
    cluster(error=ApiException(status=404))
    resp = client.post(URL, headers=auth_headers, json={"namespace": "nope"})
    assert resp.status_code == 422


def test_invalid_namespace_is_rejected(client, auth_headers):
    resp = client.post(URL, headers=auth_headers, json={"namespace": "../secrets"})
    assert resp.status_code == 422


def test_cluster_api_error_returns_503(client, auth_headers, cluster):
    cluster(error=ApiException(status=403))
    assert client.post(URL, headers=auth_headers, json={}).status_code == 503


def test_missing_context_returns_503(client, auth_headers, monkeypatch):
    monkeypatch.setattr(settings, "kube_context", "no-such-context")
    resp = client.post(URL, headers=auth_headers, json={})
    assert resp.status_code == 503
    assert "no-such-context" in resp.json()["detail"]


def test_requires_read_scope(client, auth_headers, monkeypatch):
    monkeypatch.setattr(settings, "netpilot_token_scopes", "plan")
    assert client.post(URL, headers=auth_headers, json={}).status_code == 403
