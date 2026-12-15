"""Hai vai trò cô lập: người deploy chỉ cần file project.

Chép riêng thư mục trien-khai/ của ví dụ sang thư mục tạm (không có skillops.yaml,
goldset, scorer hay skills/ của người phát triển skill) rồi deploy / status / serve
từ đó. Mọi lần đọc config của skill đều bị chặn để chắc không chỗ nào còn dựa vào.
"""

import shutil

import pytest
from fakes import FakeClock, FakeCluster, FakeRegistry, VersionFactory
from mlflow.exceptions import MlflowException

from skillops.a2a.card import DIGEST_TAG
from skillops.config import AGENT_TAG, AgentConfig, ConfigLoader
from skillops.deploy.deployer import Deployer
from skillops.deploy.deps import DeployDeps
from skillops.deploy.project import ProjectLoader
from skillops.deploy.registry import ProjectRegistry

SKILL = "phan-loai-van-ban"
GROUP = f"{SKILL}@1.0.0"
EVALUATED = {
    "eval_run_id": "run-9",
    AGENT_TAG: AgentConfig().to_tag(),
    DIGEST_TAG: "d" * 64,
}


@pytest.fixture
def deploy_dir(tmp_path, monkeypatch):
    """Chỉ những gì người deploy giữ: các file project, ở thư mục riêng."""
    from conftest import PROJECTS

    for name in ("van-thu.yaml", "thu-nghiem.yaml"):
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
    """deploy + status chỉ với file project (định danh agent lấy từ đó)."""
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
    deps.state.skill(GROUP).traffic.heartbeat(res.deploy_id)
    status = deployer.status()
    assert status["warnings"] == []
    assert status["skills"][GROUP]["agent"] == GROUP
    assert project.root == deploy_dir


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
    """MlflowClient giả: version theo số và theo alias."""

    def __init__(self):
        """Chưa có lời gọi nào."""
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


@pytest.fixture
def client():
    """MlflowClient giả."""
    return FakeClient()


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
