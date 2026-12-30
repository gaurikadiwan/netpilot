"""Who is calling, and what they may do.

This is the permission boundary the whole project exists to demonstrate:
every tool declares the scope it needs, and ToolRegistry.call rejects a
caller without it before the tool touches any data.

Scopes, low to high privilege:
  read   -- inspect state (inventory, config, metrics)
  plan   -- compute a proposed change without applying it (e.g. a Terraform plan)
  mutate -- apply a change. Holding it is not enough: apply_remediation also
            needs a request approved with the separate approver token.
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from enum import Enum

from mcp_server.audit import audit_refusal
from mcp_server.config import settings
from mcp_server.errors import AuthenticationError, PermissionDeniedError


class Scope(str, Enum):
    READ = "read"
    PLAN = "plan"
    MUTATE = "mutate"


@dataclass(frozen=True)
class CallerContext:
    granted_scopes: frozenset[str]

    def require_scope(self, scope: Scope) -> None:
        if scope.value not in self.granted_scopes:
            raise PermissionDeniedError(
                f"Token does not hold the '{scope.value}' scope required for this tool."
            )


def _matches(token: str, expected: str) -> bool:
    """Compare in constant time. A blank expected token matches nothing."""
    return bool(expected) and hmac.compare_digest(token.encode(), expected.encode())


def authenticate(token: str) -> CallerContext:
    """Validate a bearer token and return the scopes it's been granted.

    The error doesn't say what was wrong with the token. The audit log does.
    """
    if not _matches(token, settings.netpilot_api_token):
        raise AuthenticationError("Invalid or missing API token.")
    return CallerContext(granted_scopes=frozenset(settings.token_scopes))


def authenticate_request(authorization: str, action: str) -> CallerContext:
    """Authenticate an Authorization header, and log the attempt if it fails."""
    if not authorization.lower().startswith("bearer "):
        audit_refusal(action, "missing token")
        raise AuthenticationError("Missing or malformed Authorization header.")
    try:
        return authenticate(authorization.split(" ", 1)[1].strip())
    except AuthenticationError:
        audit_refusal(action, "wrong token")
        raise


def authenticate_approver(token: str) -> None:
    """Check the token a person uses to approve changes."""
    if not _matches(token, settings.netpilot_approver_token):
        raise AuthenticationError("Invalid or missing approver token.")
