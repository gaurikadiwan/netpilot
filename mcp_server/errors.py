"""Every error a caller can be told about, with the HTTP status it maps to.

Code that detects a problem raises one of these and doesn't think about HTTP.
main.py turns them into responses in one place. Anything else that escapes is
a bug, and shows up as a 500 instead of passing for a caller mistake.
"""

from __future__ import annotations


class NetPilotError(Exception):
    status_code = 500


class AuthenticationError(NetPilotError):
    """The bearer token is missing or wrong."""

    status_code = 401


class PermissionDeniedError(NetPilotError):
    """The token is valid but doesn't hold the scope a tool needs."""

    status_code = 403


class UnknownToolError(NetPilotError):
    """No tool is registered under that name."""

    status_code = 404


class ConflictError(NetPilotError):
    """The target is no longer in a state that allows the action."""

    status_code = 409


class ToolInputError(NetPilotError):
    """The arguments are well-formed, but the tool can't act on them."""

    status_code = 422


class ToolUnavailableError(NetPilotError):
    """Something a tool depends on (e.g. a cluster) can't be reached."""

    status_code = 503
