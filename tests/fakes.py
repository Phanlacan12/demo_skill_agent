"""Bản giả của SkillRegistry (MLflow) và Evaluator, giữ trạng thái trong bộ nhớ."""

from types import SimpleNamespace

from skillops.config import SkillConfig
from skillops.evaluation import EvalOutcome


class VersionFactory:
    """Tạo SkillVersion giả (version, tags, status, digest)."""

    @staticmethod
    def make(version, tags=None, status="draft", digest="abc123def4567890"):
        """Một SkillVersion giả; tags được copy để test sửa không ảnh hưởng nhau."""
        return SimpleNamespace(
            version=version, tags=dict(tags or {}), status=status, digest=digest
        )


class FakeRegistry:
    """Cùng giao diện với SkillRegistry, ghi lại các lời gọi vào `calls`."""

    def __init__(self, versions=(), alias_version=None, pull_dir=None, skill=None):
        """versions: các SkillVersion giả; pull_dir: thư mục trả về khi pull."""
        self.skill = skill or SkillConfig("phan-loai-van-ban")
        self.name = self.skill.name
        self.tracking_uri = "http://127.0.0.1:9"
        self.versions = {v.version: v for v in versions}
        self.alias_version = alias_version
        self.pull_dir = pull_dir
        self.calls = []

    def uri(self, ref=None):
        """URI của skill như SkillRegistry.uri."""
        return self.skill.uri(ref)

    def register(self, skill_dir, *, status="draft"):
        """Thêm version mới, số tiếp theo."""
        version = max(self.versions, default=0) + 1
        self.versions[version] = VersionFactory.make(version, status=status)
        self.calls.append(("register", str(skill_dir)))
        return self.versions[version]

    def get(self, version):
        """Version theo số."""
        return self.versions[int(version)]

    def get_by_alias(self, alias=None):
        """Version đang mang alias (chỉ có alias của config)."""
        if alias not in (None, self.skill.alias):
            return None
        return self.versions.get(self.alias_version)

    def pull(self, version):
        """Trả về pull_dir, ghi lại lời gọi."""
        self.calls.append(("pull", version))
        return self.pull_dir

    def set_tags(self, version, tags):
        """Gắn tag (giá trị thành chuỗi như MLflow)."""
        self.calls.append(("set_tags", version, tags))
        self.versions[version].tags.update({k: str(v) for k, v in tags.items()})

    def set_status(self, version, status):
        """Đổi status của version."""
        self.calls.append(("set_status", version, status))
        self.versions[version].status = status

    def set_alias(self, version, alias=None):
        """Chuyển alias của config sang version."""
        self.calls.append(("set_alias", version, alias))
        self.alias_version = version


class FakeEvaluator:
    """Evaluator không gọi MLflow: trả metric cho trước, giữ gate thật của config."""

    def __init__(self, gate, metrics):
        """gate: Gate thật; metrics: metric trả về cho mọi lần chấm."""
        self.gate, self.metrics, self.calls = gate, metrics, []

    def evaluate(self, skill_dir, target):
        """Ghi lại lời gọi, trả EvalOutcome với metric cho trước."""
        self.calls.append((skill_dir, target))
        failed = self.gate.failures(self.metrics)
        return EvalOutcome("run-1", dict(self.metrics), [], failed)
