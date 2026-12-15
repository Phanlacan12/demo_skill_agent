"""SkillOps: register -> eval -> promote một skill trên MLflow Skill Registry.

    from skillops import ConfigLoader, SkillOps

    ops = SkillOps(ConfigLoader().load("skillops.yaml"))
    skill = "skills/v3/phan-loai-van-ban"
    ops.eval_local(skill)    # dev: chấm thư mục local, ghi run
    v = ops.register(skill)  # version mới (draft)
    ops.eval_version(v)      # pull rồi chấm, ghi điểm lên version
    ops.promote(v)           # True nếu lên alias (mặc định @prod)
    ops.run_all(skill)       # register + eval + promote

Đường dẫn skill tương đối tính theo thư mục chứa file config.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from skillops.a2a.card import (
    DECLARATION_FILE,
    DIGEST_TAG,
    AgentCard,
    check_declaration,
    load_declaration,
)
from skillops.config import AGENT_TAG, SkillOpsConfig
from skillops.evaluation import EvalTarget, Evaluator, Gate, SkillMeta
from skillops.utils import ConfigSingleton, LogManager

log = LogManager().get_logger(__name__)


class SkillOps(metaclass=ConfigSingleton):
    """Singleton: register / eval / promote dùng chung một registry, một evaluator.

    registry, evaluator: truyền bản thay thế khi test (vd registry giả, không gọi
    MLflow).
    """

    def __init__(
        self, cfg: SkillOpsConfig, registry: Any = None, evaluator: Any = None
    ):
        """Mặc định dùng SkillRegistry(cfg) và Evaluator(cfg) (cũng là singleton)."""
        self.cfg = cfg
        if registry is None:
            from skillops.registry import SkillRegistry

            registry = SkillRegistry(cfg)
        self.registry = registry
        self.evaluator = evaluator if evaluator is not None else Evaluator(cfg)

    @property
    def gate(self) -> Gate:
        """Gate của evaluator (lấy từ cfg.eval)."""
        return self.evaluator.gate

    def skill_dir(self, skill: str | Path) -> Path:
        """Đường dẫn tuyệt đối của skill; cảnh báo khi tên trong SKILL.md khác config"""
        skill_dir = self.cfg.resolve(skill)
        meta = SkillMeta.from_dir(skill_dir)
        if meta.name != self.cfg.skill.name:
            log.warning(
                "skill.name.mismatch",
                "Tên trong SKILL.md khác skill.name trong config; kho dùng skill.name",
                skill_md_name=meta.name,
                skill_name=self.cfg.skill.name,
            )
        return skill_dir

    # ---------- eval ----------
    def eval_local(self, skill: str | Path) -> str:
        """Luồng dev: chấm thư mục skill đang sửa, chưa đăng ký. Trả về run_id."""
        from mlflow.genai.skill_content.digest import compute_tree_digest

        skill_dir = self.skill_dir(skill)
        rel = self.cfg.relpath(skill_dir)
        meta = SkillMeta.from_dir(skill_dir)
        target = EvalTarget(
            target="local",
            run_name=f"{self.registry.name}-local-v{meta.version}",
            params={"skill_uri": f"local:{rel}", "skill_dir": rel},
            digest=compute_tree_digest(skill_dir),  # cùng cách tính với Skill Registry
            log_source=self.cfg.eval.log_source,
        )
        return str(self.evaluator.evaluate(skill_dir, target).run_id)

    def eval_version(self, version: int) -> str:
        """Pull một version trong kho rồi eval, ghi lên version cho promote / deploy.

        Tag ghi lên version: từng metric, eval_run_id và `agent` (agent đã eval:
        deploy phục vụ version bằng đúng agent này).
        """
        version = int(version)
        sv = self.registry.get(version)
        skill_dir = self.registry.pull(version)
        meta = SkillMeta.from_dir(skill_dir)
        target = EvalTarget(
            target="registry",
            run_name=f"{self.registry.name}-r{version}-v{meta.version}",
            params={
                "skill_uri": self.registry.uri(version),
                "skill_registry_version": version,
            },
            digest=sv.digest or "",
        )
        outcome = self.evaluator.evaluate(skill_dir, target)
        tags = {k: round(v, 4) for k, v in outcome.metrics.items()}
        self.registry.set_tags(
            version,
            tags | {"eval_run_id": outcome.run_id, AGENT_TAG: self.cfg.agent.to_tag()},
        )
        return str(outcome.run_id)

    # ---------- register / promote ----------
    def register(self, skill: str | Path) -> int:
        """Đăng ký thư mục skill thành version mới (draft, stage=candidate)."""
        skill_dir = self.skill_dir(skill)
        meta = SkillMeta.from_dir(skill_dir)
        digest = self.declaration_digest(skill_dir)
        sv = self.registry.register(skill_dir)
        tags = {
            "skill_version": meta.version,
            "source_dir": self.cfg.relpath(skill_dir),
            "stage": "candidate",
        }
        if digest:
            tags[DIGEST_TAG] = digest
        self.registry.set_tags(sv.version, tags)
        return int(sv.version)

    @staticmethod
    def declaration_digest(skill_dir: Path) -> str | None:
        """Digest phần khai báo A2A của skill (a2a/agent-card.yaml).

        Không có khai báo: None (skill chưa deploy thành agent A2A được, chỉ cảnh
        báo). Khai báo sai schema hợp đồng: ValueError, không register.
        """
        decl = load_declaration(skill_dir)
        if decl is None:
            log.warning(
                "register.a2a.missing",
                "Skill chưa có a2a/agent-card.yaml: chưa deploy thành agent A2A được",
                skill_dir=str(skill_dir),
            )
            return None
        if errors := check_declaration(decl):
            raise ValueError(
                f"{skill_dir / DECLARATION_FILE} sai hợp đồng A2A: " + "; ".join(errors)
            )
        return AgentCard.compose(decl, "", "").digest

    def promote(self, version: int) -> bool:
        """Lên alias nếu đạt gate và không kém bản hiện tại theo compare_metric."""
        version = int(version)
        with LogManager.bind_context(skill_uri=self.registry.uri(version)):
            return self._promote(version)

    def _promote(self, version: int) -> bool:
        """Phần thân của promote, chạy trong context log có skill_uri."""
        reg, gate = self.registry, self.gate
        sv = reg.get(version)
        required = [*gate.metrics, "eval_run_id", AGENT_TAG]
        if missing := [k for k in required if k not in sv.tags]:
            log.error(
                "promote.no_eval",
                "Version chưa được chấm hoặc thiếu metric, chạy: "
                f"skillops eval --version {version}",
                missing=missing,
            )
            return False
        score = {k: float(sv.tags[k]) for k in gate.metrics}
        if failed := gate.failures(score):
            reg.set_tags(version, {"stage": "rejected"})
            log.warning(
                "promote.rejected",
                "Không đạt ngưỡng gate, giữ draft",
                **score,
                gate_failed=failed,
                gate=gate.as_dict(),
            )
            return False
        current = reg.get_by_alias()
        if self._worse_than_current(sv, current):
            return False
        self._switch_alias(sv, current)
        log.info(
            "promote.done",
            "Đã đưa version lên alias",
            alias=self.cfg.skill.alias,
            **score,
            previous_version=current.version if current else None,
        )
        return True

    def _worse_than_current(self, sv: Any, current: Any) -> bool:
        """Bản mới thấp hơn bản đang mang alias theo compare_metric (không so: False)"""
        metric = self.gate.compare_metric
        if not (current and metric and current.version != sv.version):
            return False
        new_value = float(sv.tags.get(metric, 0))
        current_value = float(current.tags.get(metric, 0))
        if current_value <= new_value:
            return False
        log.warning(
            "promote.kept_current",
            f"{metric} thấp hơn bản đang mang alias, giữ nguyên",
            metric=metric,
            value=new_value,
            current_version=current.version,
            current_value=current_value,
        )
        return True

    def _switch_alias(self, sv: Any, current: Any) -> None:
        """Gắn alias cho sv (active, stage prod); bản cũ thành deprecated / archived."""
        reg = self.registry
        if str(sv.status) != "active":
            reg.set_status(sv.version, "active")
        reg.set_alias(sv.version)
        reg.set_tags(sv.version, {"stage": "prod"})
        if current and current.version != sv.version:
            reg.set_status(current.version, "deprecated")
            reg.set_tags(current.version, {"stage": "archived"})

    def run_all(self, skill: str | Path) -> bool:
        """register + eval_version + promote."""
        version = self.register(skill)
        self.eval_version(version)
        return self.promote(version)
