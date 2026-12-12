"""Thông tin của một tiến trình API do `skillops deploy` dựng.

Launcher truyền qua biến môi trường cho tiến trình `skillops serve`:

    SKILLOPS_PIN_VERSION    version được ghim (không đi theo alias, không reload)
    SKILLOPS_DEPLOYMENT_ID  id của lần triển khai (heartbeat, /health)
    SKILLOPS_STATE_URL      Redis của project (heartbeat)
    SKILLOPS_STATE_PREFIX   tiền tố key của skill trong project (heartbeat)

Không đặt hai biến này bằng tay: `skillops serve` chạy tay thì đi theo alias.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

PIN_VERSION_ENV = "SKILLOPS_PIN_VERSION"
DEPLOYMENT_ID_ENV = "SKILLOPS_DEPLOYMENT_ID"
STATE_URL_ENV = "SKILLOPS_STATE_URL"
STATE_PREFIX_ENV = "SKILLOPS_STATE_PREFIX"


@dataclass(frozen=True)
class DeployRuntime:
    """Version được ghim, deployment_id, nơi gửi heartbeat.

    Mọi trường None khi chạy `serve` bằng tay.
    """

    pin_version: int | None = None
    deployment_id: str | None = None
    state_url: str | None = None
    state_prefix: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> DeployRuntime:
        """Đọc từ biến môi trường (mặc định os.environ)."""
        env = os.environ if env is None else env
        pinned = env.get(PIN_VERSION_ENV, "").strip()
        return cls(
            pin_version=int(pinned) if pinned else None,
            deployment_id=env.get(DEPLOYMENT_ID_ENV) or None,
            state_url=env.get(STATE_URL_ENV) or None,
            state_prefix=env.get(STATE_PREFIX_ENV) or None,
        )

    @property
    def pinned(self) -> bool:
        """Tiến trình được ghim một version."""
        return self.pin_version is not None

    @property
    def heartbeat(self) -> bool:
        """Đủ thông tin để gửi heartbeat vào Redis của project."""
        return bool(self.deployment_id and self.state_url and self.state_prefix)

    def as_env(self) -> dict[str, str]:
        """Biến môi trường để truyền cho tiến trình con."""
        values = {
            PIN_VERSION_ENV: self.pin_version,
            DEPLOYMENT_ID_ENV: self.deployment_id,
            STATE_URL_ENV: self.state_url,
            STATE_PREFIX_ENV: self.state_prefix,
        }
        return {k: str(v) for k, v in values.items() if v not in (None, "")}
