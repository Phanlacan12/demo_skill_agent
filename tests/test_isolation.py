"""Hai vai trò cô lập: người deploy chỉ cần file project (+ lớp API của mình).

Chép riêng thư mục trien-khai/ của ví dụ sang thư mục tạm (không có skillops.yaml,
goldset, scorer hay skills/ của người phát triển skill) rồi deploy / status / serve
từ đó. Mọi lần đọc config của skill đều bị chặn để chắc không chỗ nào còn dựa vào.
"""

import shutil
from types import SimpleNamespace

import pytest
from fakes import FakeClock, FakeCluster, FakeRegistry, VersionFactory
from mlflow.exceptions import MlflowException

from skillops.api import SkillAPIFactory
from skillops.config import AGENT_TAG, AgentConfig, ConfigLoader
from skillops.deploy.deployer import Deployer
from skillops.deploy.deps import DeployDeps
from skillops.deploy.project import ProjectLoader
from skillops.deploy.registry import ProjectRegistry

SKILL = "phan-loai-van-ban"
EVALUATED = {"eval_run_id": "run-9", AGENT_TAG: AgentConfig().to_tag()}


@pytest.fixture
def deploy_dir(tmp_path, monkeypatch):
    """Chỉ những gì người deploy giữ: file project và lớp API, ở thư mục riêng."""
    from conftest import PROJECTS

    for name in ("van-thu.yaml", "thu-nghiem.yaml", "classify_api.py"):
        shutil.copy(PROJECTS / name, tmp_path / name)

    def no_skill_config(*_args, **_kwargs):
        """Người deploy không có (và không được cần) config của skill."""
        raise AssertionError("luồng deploy đã đọc config của người phát triển skill")

    monkeypatch.setattr(ConfigLoader, "load", no_skill_config)
    return tmp_path


@pytest.fixture
def project(deploy_dir):
    """Project van-thu nạp từ thư mục của người deploy."""
    return ProjectLoader().load(deploy_dir / "van-thu.yaml", env_file=False)


def test_deploy_with_project_only(project, project_store, deploy_dir):
    """deploy + status chỉ với file project; API của project nạp từ thư mục đó."""
    cluster, clock = FakeCluster(), FakeClock()
    v1 = VersionFactory.make(1, EVALUATED, status="active")
    deps = DeployDeps(
        state=StateFor.project(project, project_store),
        registry=FakeRegistry([v1], alias_version=1),
        launcher=cluster,
        http=cluster.client(),
        sleep=clock.sleep,
        clock=clock,
    )
    deployer = Deployer(project, deps)
    res = deployer.deploy(SKILL)
    assert res.ok and res.version == 1
    deps.state.skill(SKILL).traffic.heartbeat(res.deploy_id)
    status = deployer.status()
    assert status["warnings"] == []
    assert status["skills"][SKILL]["api"] == "classify_api:ClassifyAPI"
    api_cls = SkillAPIFactory().load_class(project.serve_config(SKILL))
    assert api_cls.invoke_path == "/v1/classify"
    assert api_cls.__module__ == "classify_api" and project.root == deploy_dir


def test_launcher_command_uses_project(project, deploy_dir):
    """Tiến trình API do deploy bật chạy bằng file project + tên skill."""
    from skillops.deploy.launcher import ProcessLauncher

    cmd = ProcessLauncher(project).command(SKILL, 8101)
    assert cmd[cmd.index("--project") + 1] == str(deploy_dir / "van-thu.yaml")
    assert cmd[cmd.index("--skill") + 1] == SKILL
    assert "--config" not in cmd


class StateFor:
    """StateStore của project (Redis giả của conftest) cho đúng project này."""

    @staticmethod
    def project(project, project_store):
        """StateStore cùng Redis giả, theo project đang test."""
        from skillops.deploy.state import StateStore

        StateStore.reset()
        return StateStore(project, client=project_store.r)


# ---------- ProjectRegistry: MLflow của project, không cần config của skill ------
class FakeClient:
    """MlflowClient giả: version, alias, run eval và artifact goldset."""

    def __init__(self, dataset_dir):
        """dataset_dir: thư mục "tải về" của eval/dataset."""
        self.dataset_dir = dataset_dir
        self.calls = []

    def get_skill_version(self, name, version):
        """Version theo số."""
        self.calls.append(("version", name, version))
        return VersionFactory.make(version, EVALUATED)

    def get_skill_version_by_alias(self, name, alias):
        """Chỉ có alias prod."""
        self.calls.append(("alias", name, alias))
        if alias != "prod":
            raise MlflowException("không có alias")
        return VersionFactory.make(2, EVALUATED)

    @staticmethod
    def get_run(run_id):
        """Run eval có param eval_input_field."""
        assert run_id == "run-9"
        return SimpleNamespace(
            data=SimpleNamespace(params={"eval_input_field": "text"})
        )

    def download_artifacts(self, run_id, path, dst):
        """Trả thư mục goldset đã chuẩn bị."""
        self.calls.append(("download", run_id, path, dst))
        return str(self.dataset_dir)


@pytest.fixture
def client(tmp_path):
    """Client giả với goldset 3 câu trong eval/dataset."""
    folder = tmp_path / "dataset"
    folder.mkdir()
    rows = [f'{{"text": "câu {i}", "label": "x"}}' for i in range(3)]
    (folder / "eval.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")
    return FakeClient(folder)


def test_registry_resolves_by_name(project, client):
    """resolve theo tên: --version, không thì alias khai báo trong project."""
    reg = ProjectRegistry(project, client=client)
    assert reg.resolve(SKILL).version == 2
    assert reg.resolve(SKILL, 5).version == 5
    assert ("alias", SKILL, "prod") in client.calls


def test_registry_missing_alias_is_none(project, client):
    """Alias chưa trỏ tới version nào -> None."""
    from dataclasses import replace

    from skillops.deploy.project import SkillPackaging

    staging = replace(project, skills={SKILL: SkillPackaging(alias="staging")})
    assert ProjectRegistry(staging, client=client).resolve(SKILL) is None


def test_eval_inputs_from_eval_run(project, client):
    """Câu smoke test lấy từ goldset đã lưu trong run eval của version."""
    reg = ProjectRegistry(project, client=client)
    sv = VersionFactory.make(1, EVALUATED)
    assert reg.eval_inputs(sv, 2) == ["câu 0", "câu 1"]
    assert reg.eval_inputs(VersionFactory.make(1), 2) == []  # chưa eval
    assert reg.eval_inputs(sv, 0) == []


def test_eval_inputs_when_artifact_missing(project, client, tmp_path):
    """Run eval không lưu goldset (log_dataset: false) -> []."""
    empty = tmp_path / "rong"
    empty.mkdir()
    client.dataset_dir = empty
    sv = VersionFactory.make(1, EVALUATED)
    assert not ProjectRegistry(project, client=client).eval_inputs(sv, 2)
    client.dataset_dir = tmp_path / "khong-co"
    assert not ProjectRegistry(project, client=client).eval_inputs(sv, 2)
