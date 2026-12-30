"""Centralised, typed configuration.

Everything the server needs at runtime is read here once, from the
environment, rather than scattered `os.environ` calls through the codebase.
This is the same pattern used in job-fit-tracker's core/config.py.
"""

from __future__ import annotations

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Bearer token(s) NetPilot will accept. In a real deployment this would
    # be replaced by short-lived tokens issued by an identity provider --
    # a single static token is intentional for a local portfolio project,
    # and is called out as a limitation in the README rather than hidden.
    netpilot_api_token: str = "change-me-local-dev-token"
    netpilot_token_scopes: str = "read,plan"

    # Held by a person, never by the assistant. Blank means nobody can approve
    # anything, so apply_remediation can't change anything either.
    netpilot_approver_token: str = ""
    approval_ttl_minutes: int = 15

    # k8s_inspect only ever uses this kubeconfig context. "kind-netpilot" is
    # the name kind gives a cluster called "netpilot".
    kube_context: str = "kind-netpilot"

    # tf_plan_analyze only reads files inside this directory.
    tf_plan_dir: str = "./infra/plans"

    log_level: str = "INFO"
    audit_log_path: str = "./audit.log"

    @property
    def token_scopes(self) -> set[str]:
        return {s.strip() for s in self.netpilot_token_scopes.split(",") if s.strip()}

    @model_validator(mode="after")
    def _tokens_must_differ(self) -> Settings:
        if self.netpilot_approver_token == self.netpilot_api_token:
            raise ValueError("NETPILOT_APPROVER_TOKEN must differ from NETPILOT_API_TOKEN")
        return self


settings = Settings()
