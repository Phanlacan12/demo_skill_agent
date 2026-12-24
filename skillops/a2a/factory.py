"""App A2A của một tiến trình agent (deployment): thay cho REST `/v1/invoke` cũ.

    skillops --project P serve --skill S      # tiến trình do `deploy` dựng (ghim)
    skillops --config skillops.yaml serve     # người viết skill thử (agent + model)
    uvicorn skillops.a2a.factory:DeploymentAppFactory.factory --factory

Ghép các phần (docs/chuan-hoa-a2a.md):

- `SkillService` nạp bản build (version ghim hoặc alias, kiểm digest), dựng agent;
- card = phần khai báo của skill (`a2a/agent-card.yaml`) + định danh của project
  (`skills.<tên>.a2a`) + khoá công khai (khoá bí mật dùng chung của agent);
- `TaskExecutor` chạy từng lượt; LLM: directLlm của lệnh (deploy) hoặc model của
  agent (dev thử);
- heartbeat vào Redis của project kèm số task (gateway / deployer dùng để drain);
- `/health` = `{status: UP, version, digest, deployment_id, agentVersion, tasks}`.
"""

# Không dùng `from __future__ import annotations`: FastAPI cần annotation thật.

import asyncio
import os
import secrets
import shutil
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import FastAPI

from skillops.a2a.card import AgentCard, load_declaration
from skillops.a2a.core import A2ACore, Task
from skillops.a2a.envelope import DirectKey, generate_keypair
from skillops.a2a.io import PushNotifier
from skillops.a2a.llm import AUTH_ERRORS, DirectLlmFactory, FixedLlmFactory
from skillops.a2a.runtime import BuildInfo, RunEnv, TaskExecutor
from skillops.a2a.server import A2AServer, ServerSettings
from skillops.config import ConfigLoader, ServeConfig
from skillops.service import LoadedSkill, SkillService
from skillops.utils import LogManager, Singleton

log = LogManager().get_logger(__name__)

HEARTBEAT_EVERY_S = 5
DEV_KEY_ENV = "SKILLOPS_A2A_KEY"


class DeploymentApp:
    """Một tiến trình agent A2A: card, lõi task, executor, heartbeat."""

    def __init__(self, cfg: ServeConfig, service: SkillService | None = None) -> None:
        """Nạp bản build ngay (cần card để dựng app); service: bản giả khi test."""
        self.cfg = cfg
        self.service = service if service is not None else SkillService(cfg)
        self.loaded: LoadedSkill = self.service.reload()
        self.key = self._direct_key()
        self.card = self._card()
        factory = self._llm_factory()
        self.env = RunEnv(
            self.card,
            BuildInfo(cfg.skill.name, self.loaded.version, self.loaded.digest or ""),
            llm_factory=factory,
            auth_errors=AUTH_ERRORS,
            model_name=self._fixed_model_name(factory),
            workspace=self._workspace(),
        )
        self.executor = TaskExecutor(self.env, self.loaded.skill_dir)
        room = self.env.workspace.room_problem if self.env.workspace else None
        self.core = A2ACore(self.card, self._run, PushNotifier, room_check=room)

    # ---------- dựng ----------
    def _workspace(self) -> Any:
        """Không gian tạm riêng của tiến trình (chỉ khi project khai
        `a2a.workspace: true` hoặc `a2a.work_dir`); dọn thư mục của tiến trình đã chết.
        """
        a2a = self.cfg.a2a
        if not a2a.uses_workspace:
            return None
        from skillops.a2a.workspace import Workspace

        ws_cfg = a2a.workspace

        ws = Workspace(
            self.cfg.skill.name,
            self.cfg.resolve(ws_cfg.work_dir) if ws_cfg.work_dir else None,
            self.service.runtime.deployment_id,
            ws_cfg.min_free_gb,
        )
        ws.reap()
        log.info(
            "a2a.workspace.ready",
            "Không gian tạm của tiến trình",
            dir=str(ws.dir),
            free_gb=round(ws.free_bytes() / (1 << 30), 1),
            min_free_gb=ws_cfg.min_free_gb,
        )
        return ws

    @property
    def dev(self) -> bool:
        """Người viết skill chạy thử (agent trong config, không ghim version)."""
        return self.cfg.agent is not None and not self.service.runtime.pinned

    def _direct_key(self) -> DirectKey:
        """Khoá bí mật mở directLlm; dev không có tệp khoá thì sinh khoá tạm."""
        path = self.cfg.a2a.private_key_file
        if path:
            return DirectKey.from_file(self.cfg.resolve(path))
        if not self.dev:
            raise RuntimeError(
                "Thiếu skills.<tên>.a2a.private_key_file: agent tự gọi LLM (direct) "
                "cần khoá bí mật để mở directLlm.credential"
            )
        log.warning(
            "a2a.dev.ephemeral_key",
            "Không có private_key_file: dùng khoá tạm (chỉ để thử)",
        )
        return DirectKey(generate_keypair()[0])

    def _card(self) -> AgentCard:
        """Card của agent: khai báo của bản build + định danh + khoá công khai."""
        decl = load_declaration(self.loaded.skill_dir)
        if decl is None:
            raise RuntimeError(
                f"{self.service.registry.uri(self.loaded.version)} không có "
                "a2a/agent-card.yaml: chưa chạy được thành agent A2A"
            )
        a2a = self.cfg.a2a
        card = AgentCard.compose(decl, a2a.agent_code, a2a.agent_version)
        if a2a.max_active_tasks:
            limits = card.params.setdefault("limits", {})
            limits["maxActiveTasks"] = int(a2a.max_active_tasks)
        cli = shutil.which("claude") is not None
        return card.with_direct_key(self.key.key_id, self.key.public_jwk, cli)

    def _llm_factory(self) -> Any:
        """Dev: model của agent (FixedLlmFactory); deploy: directLlm của lệnh, hoặc
        model của agent khi project khai `a2a.llm: agent` (vd Claude CLI của máy)."""
        model = getattr(self.loaded.agent, "model", None)
        if self.dev:
            return FixedLlmFactory(model, "dev")
        if self.cfg.a2a.llm == "agent":
            if model is None:
                raise RuntimeError(
                    "a2a.llm: agent nhưng agent không có model (agent.model: offline?)"
                )
            from skillops.claude_cli import ClaudeCliChatModel

            provider = (
                "claude_cli" if isinstance(model, ClaudeCliChatModel) else "agent"
            )
            if provider == "claude_cli" and model.cache_dir:
                # cache của người viết skill (eval) giữ nguyên văn tài liệu và trả lại
                # câu trả lời cũ: service gọi Claude thật mỗi lượt, không lưu tài liệu
                model = model.model_copy(update={"cache_dir": None})
                model.model_post_init(None)
            log.info(
                "a2a.llm.agent_model",
                "Dùng model của agent cho mọi lượt, bỏ qua directLlm của lệnh",
                provider=provider,
                model=self.loaded.model,
            )
            return FixedLlmFactory(model, provider)
        return DirectLlmFactory(
            self.key,
            self.card.direct_providers,
            self.cfg.a2a.max_output_tokens,
        )

    def _fixed_model_name(self, factory: Any) -> str:
        """Tên model ghi vào ItemResult khi mọi lượt dùng model của agent."""
        if self.dev or self.cfg.a2a.llm != "agent":
            return ""
        model = getattr(factory, "model", None)
        name = getattr(model, "model", None) or getattr(model, "model_name", None)
        return str(name or self.loaded.model or "")

    def _run(self, task: Task) -> Any:
        """Runner của A2ACore: một lượt của bản đang nạp."""
        return self.executor.run(self.loaded.agent, task)

    def settings(self) -> ServerSettings:
        """Khoá API nhận + địa chỉ công bố; dev không có khoá thì sinh khoá tạm."""
        keys = self.cfg.a2a.api_keys
        if not keys and self.dev:
            keys = (os.environ.get(DEV_KEY_ENV) or secrets.token_urlsafe(32),)
            log.warning(
                "a2a.dev.api_key",
                f"Không có api_keys: dùng X-API-Key tạm (đặt {DEV_KEY_ENV} để cố định)",
                api_key=keys[0],
            )
        url = self.cfg.a2a.public_url or f"http://localhost:{self.cfg.api.port}"
        return ServerSettings(url, keys)

    # ---------- chạy ----------
    def health(self) -> dict[str, Any]:
        """Trường thêm của /health: bản đang phục vụ (deployer kiểm version, digest)."""
        runtime = self.service.runtime
        return {
            "skill": self.service.registry.uri(self.loaded.version),
            "version": self.loaded.version,
            "skill_version": self.loaded.skill_version,
            "digest": self.loaded.digest,
            "model": self.loaded.model,
            "pinned": runtime.pinned,
            "deployment_id": runtime.deployment_id,
        }

    async def _heartbeat(self) -> None:
        """Báo còn sống + số task vào Redis của project mỗi HEARTBEAT_EVERY_S giây.

        Redis lỗi chỉ ghi WARNING (lần đầu của chuỗi lỗi), agent vẫn phục vụ.
        """
        import redis

        from skillops.deploy.state import RedisClients, SkillState

        runtime = self.service.runtime
        deploy_id = str(runtime.deployment_id)
        failing = False
        while True:
            try:
                client = RedisClients().get(str(runtime.state_url))
                state = SkillState(client, str(runtime.state_prefix))
                stats = self.core.registry.stats()
                await asyncio.to_thread(state.traffic.heartbeat, deploy_id, stats)
                failing = False
            except (redis.RedisError, OSError) as e:
                if not failing:
                    log.warning(
                        "a2a.heartbeat.failed",
                        "Không gửi được heartbeat vào Redis",
                        error=str(e),
                    )
                failing = True
            await asyncio.sleep(HEARTBEAT_EVERY_S)

    @asynccontextmanager
    async def lifespan(self, _: FastAPI):
        """Bật heartbeat (tiến trình do deploy dựng) trong suốt vòng đời app."""
        runtime = self.service.runtime
        log.info(
            "a2a.startup",
            "Agent A2A khởi động",
            version=self.loaded.version,
            deployment_id=runtime.deployment_id,
            **self.cfg.as_log_fields(),
        )
        task = asyncio.create_task(self._heartbeat()) if runtime.heartbeat else None
        yield
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        log.info("a2a.shutdown", "Agent A2A dừng")

    def build(self) -> FastAPI:
        """App JSON-RPC: A0, A1, A2–A4 (skillops.a2a.server)."""
        server = A2AServer(self.settings(), self.core, self.health)
        return server.build(f"SkillOps agent: {self.cfg.a2a.group}", self.lifespan)


class DeploymentAppFactory(metaclass=Singleton):
    """Singleton: nơi duy nhất dựng app agent từ ServeConfig."""

    def create_app(self, cfg: ServeConfig | None = None) -> FastAPI:
        """Cấu hình log, dựng DeploymentApp. cfg bỏ trống: self.from_env()."""
        cfg = cfg or self.from_env()
        LogManager().setup(cfg.log.level, cfg.log.format)
        return DeploymentApp(cfg).build()

    @staticmethod
    def from_env() -> ServeConfig:
        """SKILLOPS_PROJECT + SKILLOPS_SKILL (người deploy), không: SKILLOPS_CONFIG."""
        skill = os.getenv("SKILLOPS_SKILL")
        if skill and os.getenv("SKILLOPS_PROJECT"):
            from skillops.deploy.project import ProjectLoader

            return ProjectLoader().load().serve_config(skill)
        return ConfigLoader().load().serving()

    @classmethod
    def factory(cls) -> FastAPI:
        """Cho `uvicorn skillops.a2a.factory:DeploymentAppFactory.factory --factory`."""
        return cls().create_app()
