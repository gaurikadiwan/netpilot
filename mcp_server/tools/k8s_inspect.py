"""k8s_inspect -- read-only tool.

Summarises deployments and pods in one namespace of the local cluster and
points out what looks unhealthy.

Two deliberate limits:
  - The kubeconfig context is fixed by server config (`KUBE_CONTEXT`), never
    taken from the caller or from kubectl's current context, so the tool
    can't end up inspecting whichever real cluster you last switched to.
  - Pod specs are not returned. Env vars, args and annotations often hold
    credentials, and nothing here needs them.
"""

from __future__ import annotations

from typing import Any

from kubernetes import client, config
from kubernetes.client.exceptions import ApiException
from kubernetes.config.config_exception import ConfigException
from pydantic import BaseModel, Field
from urllib3.exceptions import HTTPError

from mcp_server.auth import Scope
from mcp_server.config import settings
from mcp_server.errors import ToolInputError, ToolUnavailableError
from mcp_server.tools.base import ToolSpec

_REQUEST_TIMEOUT_SECONDS = 5


class K8sInspectArgs(BaseModel):
    # The pattern is Kubernetes' own rule for namespace names.
    namespace: str = Field(
        default="default", max_length=63, pattern=r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$"
    )


class DeploymentSummary(BaseModel):
    name: str
    desired_replicas: int
    ready_replicas: int
    healthy: bool


class PodSummary(BaseModel):
    name: str
    phase: str
    ready: bool
    restarts: int
    reason: str | None = None


class K8sInspectResult(BaseModel):
    namespace: str
    healthy: bool
    deployments: list[DeploymentSummary]
    pods: list[PodSummary]


def _load_clients() -> tuple[Any, Any]:
    """Return (CoreV1Api, AppsV1Api) for the configured context."""
    # retries=False: otherwise an absent cluster is retried by urllib3.
    configuration = client.Configuration()
    config.load_kube_config(context=settings.kube_context, client_configuration=configuration)
    configuration.retries = False
    api_client = client.ApiClient(configuration)
    return client.CoreV1Api(api_client), client.AppsV1Api(api_client)


def _summarise_deployment(deployment: Any) -> DeploymentSummary:
    desired = deployment.spec.replicas if deployment.spec.replicas is not None else 1
    ready = deployment.status.ready_replicas or 0
    return DeploymentSummary(
        name=deployment.metadata.name,
        desired_replicas=desired,
        ready_replicas=ready,
        healthy=ready >= desired,
    )


def _problem_reason(pod: Any, statuses: list[Any]) -> str | None:
    """The most specific explanation Kubernetes gives for a pod not being ready."""
    for status in statuses:
        state = status.state
        if state and state.waiting and state.waiting.reason:
            return state.waiting.reason  # e.g. CrashLoopBackOff, ImagePullBackOff
        if state and state.terminated and state.terminated.reason:
            return state.terminated.reason  # e.g. OOMKilled, Error
    for condition in pod.status.conditions or []:
        if condition.status == "False" and condition.reason:
            return condition.reason  # e.g. Unschedulable
    return pod.status.reason


def _summarise_pod(pod: Any) -> PodSummary:
    statuses = pod.status.container_statuses or []
    completed = pod.status.phase == "Succeeded"
    ready = bool(statuses) and all(s.ready for s in statuses)
    return PodSummary(
        name=pod.metadata.name,
        phase=pod.status.phase or "Unknown",
        ready=ready,
        restarts=sum(s.restart_count for s in statuses),
        reason=None if ready or completed else _problem_reason(pod, statuses),
    )


def k8s_inspect(namespace: str) -> K8sInspectResult:
    try:
        core, apps = _load_clients()
        # Listing a missing namespace returns an empty list, which would
        # read as "all healthy", so check that it exists first.
        core.read_namespace(namespace, _request_timeout=_REQUEST_TIMEOUT_SECONDS)
        deployments = apps.list_namespaced_deployment(
            namespace, _request_timeout=_REQUEST_TIMEOUT_SECONDS
        ).items
        pods = core.list_namespaced_pod(
            namespace, _request_timeout=_REQUEST_TIMEOUT_SECONDS
        ).items
    except ApiException as exc:
        if exc.status == 404:
            raise ToolInputError(f"No namespace named '{namespace}'") from exc
        raise ToolUnavailableError(
            f"Kubernetes API returned an error (HTTP {exc.status})."
        ) from exc
    except (ConfigException, HTTPError, OSError) as exc:
        # Generic on purpose: the original message can include the API
        # server address or local file paths.
        raise ToolUnavailableError(
            f"Can't reach the Kubernetes cluster for context '{settings.kube_context}'."
        ) from exc

    deployment_summaries = [_summarise_deployment(d) for d in deployments]
    pod_summaries = [_summarise_pod(p) for p in pods]
    return K8sInspectResult(
        namespace=namespace,
        healthy=_count_unhealthy(deployment_summaries, pod_summaries) == 0,
        deployments=deployment_summaries,
        pods=pod_summaries,
    )


def _count_unhealthy(deployments: list[DeploymentSummary], pods: list[PodSummary]) -> int:
    return sum(not d.healthy for d in deployments) + sum(
        not p.ready and p.phase != "Succeeded" for p in pods
    )


def _summarise(result: K8sInspectResult) -> str:
    return (
        f"{len(result.deployments)} deployment(s), {len(result.pods)} pod(s), "
        f"{_count_unhealthy(result.deployments, result.pods)} unhealthy"
    )


SPEC = ToolSpec(
    name="k8s_inspect",
    description="Summarise deployment and pod health in one Kubernetes namespace.",
    required_scope=Scope.READ,
    args_model=K8sInspectArgs,
    handler=k8s_inspect,
    summarise=_summarise,
)
