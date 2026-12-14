"""Tra các skill của một project trên MLflow Skill Registry (người deploy).

Chỉ cần file project: tracking server lấy từ mục `mlflow` của project, alias từ
`skills.<tên>.alias`. Không đọc gì của người viết skill: câu smoke test lấy từ
goldset đã lưu trong run eval của version (eval/dataset/).
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from mlflow.exceptions import MlflowException

from skillops.deploy.project import ProjectConfig
from skillops.utils import ConfigSingleton, LogManager

log = LogManager().get_logger(__name__)

DATASET_ARTIFACT = "eval/dataset"


class ProjectRegistry(metaclass=ConfigSingleton):
    """Singleton: một MlflowClient tới tracking server của project.

    client: chỉ truyền khi test.
    """

    def __init__(self, cfg: ProjectConfig, client: Any = None) -> None:
        """Chưa tạo client (tạo khi cần)."""
        self.cfg = cfg
        self._client = client

    @property
    def client(self) -> Any:
        """MlflowClient tới cfg.mlflow.tracking_uri (tạo lần đầu)."""
        if self._client is None:
            from mlflow import MlflowClient

            self.cfg.mlflow.apply()
            self._client = MlflowClient(tracking_uri=self.cfg.mlflow.tracking_uri)
        return self._client

    def resolve(self, name: str, version: int | None = None) -> Any:
        """SkillVersion cần phục vụ: `version` nếu có, không thì version mang alias.

        None nếu alias chưa trỏ tới version nào.
        """
        if version is not None:
            return self.client.get_skill_version(name=name, version=int(version))
        alias = self.cfg.packaging(name).alias
        try:
            return self.client.get_skill_version_by_alias(name=name, alias=alias)
        except MlflowException:
            return None

    def eval_inputs(self, sv: Any, limit: int) -> list[str]:
        """Tối đa `limit` câu đầu của goldset trong run eval của version.

        Run eval: tag `eval_run_id`; cột input: param `eval_input_field`. Không đọc
        được (chưa eval, eval không lưu goldset, MLflow lỗi) -> [].
        """
        from skillops.evaluation.dataset import GoldsetLoader

        run_id = sv.tags.get("eval_run_id")
        if not run_id or limit <= 0:
            return []
        try:
            run = self.client.get_run(run_id)
            spec = GoldsetLoader.parse_field_param(
                run.data.params.get("eval_input_field", "text")
            )
            field = spec if isinstance(spec, (str, list)) else "text"
            dest = tempfile.mkdtemp(prefix="skillops_smoke_")
            folder = Path(
                self.client.download_artifacts(run_id, DATASET_ARTIFACT, dest)
            )
            files = sorted(p for p in folder.iterdir() if p.is_file())
            if not files:
                return []
            cases = GoldsetLoader().load(files[0], field, expected_field=None)
        except (MlflowException, OSError, ValueError) as e:
            log.warning(
                "deploy.smoke.no_goldset",
                "Không lấy được goldset từ run eval",
                run_id=run_id,
                error=str(e)[:200],
            )
            return []
        return [c.inputs for c in cases[:limit]]
