"""Các phụ thuộc của Deployer: truyền bản giả được khi test.

Redis giả (fakeredis), launcher giả, HTTP giả (httpx.MockTransport), đồng hồ giả.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from skillops.deploy.launcher import ProcessLauncher
from skillops.deploy.project import ProjectConfig
from skillops.deploy.registry import ProjectRegistry
from skillops.deploy.state import StateStore


@dataclass
class DeployDeps:
    """state, registry, launcher, http, sleep, clock của một Deployer."""

    state: StateStore
    registry: Any
    launcher: Any
    http: httpx.Client
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic

    @classmethod
    def default(cls, cfg: ProjectConfig) -> DeployDeps:
        """Phụ thuộc thật: Redis, MLflow Skill Registry, tiến trình trên máy này."""
        return cls(
            state=StateStore(cfg),
            registry=ProjectRegistry(cfg),
            launcher=ProcessLauncher(cfg),
            http=httpx.Client(
                timeout=httpx.Timeout(cfg.rollout.request_timeout_s, connect=2)
            ),
        )
