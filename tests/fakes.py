"""Bản giả của SkillRegistry (MLflow), giữ trạng thái trong bộ nhớ."""

# pylint: disable=unused-argument  # giữ đúng chữ ký của SkillRegistry

from types import SimpleNamespace

from skillops.config import Settings


def make_version(version, tags=None, status="draft", digest="abc123def4567890"):
    return SimpleNamespace(version=version, tags=dict(tags or {}), status=status, digest=digest)


class FakeRegistry:
    def __init__(self, versions=(), alias_version=None, pull_dir=None):
        self.settings = Settings()
        self.name = self.settings.skill_name
        self.versions = {v.version: v for v in versions}
        self.alias_version = alias_version
        self.pull_dir = pull_dir
        self.calls = []

    def uri(self, ref=None):
        return self.settings.skill_uri(ref)

    def get(self, version):
        return self.versions[int(version)]

    def get_by_alias(self, alias=None):
        return self.versions.get(self.alias_version)

    def pull(self, version):
        self.calls.append(("pull", version))
        return self.pull_dir

    def set_tags(self, version, tags):
        self.calls.append(("set_tags", version, tags))
        self.versions[version].tags.update({k: str(v) for k, v in tags.items()})

    def set_status(self, version, status):
        self.calls.append(("set_status", version, status))
        self.versions[version].status = status

    def set_alias(self, version, alias=None):
        self.calls.append(("set_alias", version))
        self.alias_version = version
