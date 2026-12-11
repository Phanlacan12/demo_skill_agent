"""Thông tin của một tiến trình API do `skillops deploy` dựng.

Launcher truyền qua biến môi trường cho tiến trình `skillops serve`:

    SKILLOPS_PIN_VERSION    version được ghim (không đi theo alias, không reload)
    SKILLOPS_DEPLOYMENT_ID  id của lần triển khai (heartbeat, /health)

Không đặt hai biến này bằng tay: `skillops serve` chạy tay thì đi theo alias.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

PIN_VERSION_ENV = "SKILLOPS_PIN_VERSION"
DEPLOYMENT_ID_ENV = "SKILLOPS_DEPLOYMENT_ID"


@dataclass(frozen=True)
class DeployRuntime:
    """Version được ghim và deployment_id; cả hai None khi chạy `serve` bằng tay."""

    pin_version: int | None = None
    deployment_id: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> DeployRuntime:
        """Đọc từ biến môi trường (mặc định os.environ)."""
        env = os.environ if env is None else env
        pinned = env.get(PIN_VERSION_ENV, "").strip()
        return cls(
            pin_version=int(pinned) if pinned else None,
            deployment_id=env.get(DEPLOYMENT_ID_ENV) or None,
        )

    @property
    def pinned(self) -> bool:
        """Tiến trình được ghim một version."""
        return self.pin_version is not None

    def as_env(self) -> dict[str, str]:
        """Biến môi trường để truyền cho tiến trình con."""
        env = {}
        if self.pin_version is not None:
            env[PIN_VERSION_ENV] = str(self.pin_version)
        if self.deployment_id:
            env[DEPLOYMENT_ID_ENV] = self.deployment_id
        return env
