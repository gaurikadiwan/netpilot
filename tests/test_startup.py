from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine

from mcp_server.config import Settings
from network_sim import database

GOOD = "a-long-enough-token"


def make(api=GOOD, approver=""):
    return Settings(_env_file=None, netpilot_api_token=api, netpilot_approver_token=approver)


def test_starts_with_a_good_token():
    assert make().netpilot_api_token == GOOD


@pytest.mark.parametrize(
    ("tokens", "message"),
    [
        ({"api": ""}, "is not set"),
        ({"api": "change-me-local-dev-token"}, "public example value"),
        ({"api": "too-short"}, "at least 16"),
        ({"approver": "change-me-local-dev-token"}, "public example value"),
        ({"approver": "too-short"}, "at least 16"),
        ({"approver": GOOD}, "must differ"),
    ],
)
def test_refuses_to_start_with_an_unsafe_token(tokens, message):
    with pytest.raises(ValidationError, match=message):
        make(**tokens)


def test_startup_error_does_not_print_tokens():
    with pytest.raises(ValidationError) as caught:
        make(approver="oops-short")
    assert GOOD not in str(caught.value)
    assert "oops-short" not in str(caught.value)


def test_ready_when_database_works(client):
    resp = client.get("/ready")
    assert (resp.status_code, resp.json()) == (200, {"status": "ready"})


@pytest.mark.parametrize("url", ["sqlite:////no/such/dir/x.db", "sqlite://"])
def test_not_ready_without_a_usable_database(client, monkeypatch, url):
    # The first can't be opened; the second is empty, so it has no tables.
    monkeypatch.setattr(database, "engine", create_engine(url))
    resp = client.get("/ready")
    assert (resp.status_code, resp.json()) == (503, {"status": "not ready"})
    assert client.get("/health").status_code == 200
