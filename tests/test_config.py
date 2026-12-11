# pylint: disable=protected-access  # test cần thay instance Singleton
import pytest

from skillops.config import OFFLINE_MODEL, Settings


@pytest.fixture
def fresh_settings():
    """Settings mới đọc lại biến môi trường; trả lại instance cũ sau test để không ảnh hưởng test khác."""
    old = Settings._instances.get(Settings)
    Settings.reset()
    yield Settings
    Settings.reset()
    if old is not None:
        Settings._instances[Settings] = old


def test_skill_uri_alias_and_version():
    s = Settings()
    assert s.skill_uri() == "skills:/phan-loai-van-ban@prod"
    assert s.skill_uri("staging") == "skills:/phan-loai-van-ban@staging"
    assert s.skill_uri(7) == "skills:/phan-loai-van-ban/7"
    assert s.skill_uri("7") == "skills:/phan-loai-van-ban/7"


def test_env_overrides(fresh_settings, monkeypatch):
    monkeypatch.setenv("MLFLOW_SKILL_NAME", "skill-khac")
    monkeypatch.setenv("MLFLOW_SKILL_ALIAS", "staging")
    s = fresh_settings()
    assert s.skill_name == "skill-khac"
    assert s.skill_uri() == "skills:/skill-khac@staging"


def test_tests_run_with_offline_model():
    assert Settings().skill_model == OFFLINE_MODEL


def test_log_fields_have_no_secrets():
    fields = Settings().as_log_fields()
    assert set(fields) == {"tracking_uri", "experiment", "skill", "model", "pinned_version", "deployment_id"}
    assert "AWS" not in repr(Settings())


@pytest.mark.parametrize(
    "raw, steps",
    [("10,50,100", [10, 50, 100]), (" 5, 25 ", [5, 25, 100]), ("100", [100])],
)
def test_parse_canary_steps(raw, steps):
    from skillops.config import parse_canary_steps

    assert parse_canary_steps(raw) == steps


@pytest.mark.parametrize("raw", ["", "50,10", "0,50", "10,150", "10,10,100"])
def test_parse_canary_steps_invalid(raw):
    from skillops.config import parse_canary_steps

    with pytest.raises(ValueError, match="CANARY_STEPS"):
        parse_canary_steps(raw)
