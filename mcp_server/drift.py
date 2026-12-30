"""Baseline comparison shared by config_validate and the remediation tools."""

from __future__ import annotations

from pydantic import BaseModel
from sqlalchemy.orm import Session

from network_sim.models import NodeConfig


class DriftEntry(BaseModel):
    key: str
    baseline_value: str
    current_value: str | None  # None: the key is missing from the live config


def find_drift(session: Session, node_id: int) -> list[DriftEntry]:
    baseline: dict[str, str] = {}
    current: dict[str, str] = {}
    for config in session.query(NodeConfig).filter_by(node_id=node_id).order_by(NodeConfig.id):
        (baseline if config.is_baseline else current)[config.key] = config.value
    return [
        DriftEntry(key=key, baseline_value=value, current_value=current.get(key))
        for key, value in baseline.items()
        if current.get(key) != value
    ]
