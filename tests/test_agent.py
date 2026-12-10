import asyncio
import shutil
import textwrap

import pytest

from skillops.agent import SkillAgent, SkillScriptBackend, make_model
from skillops.offline_model import OfflineSkillModel

SCRIPT = "/skills/phan-loai-van-ban/scripts/phan_loai.py"


@pytest.fixture
def backend(tmp_path, skill_dir):
    """Backend có gốc ảo /skills/phan-loai-van-ban + một skill thử nghiệm /skills/thu/ với script tự viết."""
    shutil.copytree(skill_dir, tmp_path / "skills" / "phan-loai-van-ban")
    scripts = tmp_path / "skills" / "thu" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "env.py").write_text("import os, json; print(json.dumps(sorted(os.environ)))", encoding="utf-8")
    (scripts / "ngu.py").write_text("import time; time.sleep(5)", encoding="utf-8")
    (scripts / "loi.py").write_text("import sys; print('hỏng', file=sys.stderr); sys.exit(3)", encoding="utf-8")
    (tmp_path / "skills" / "thu" / "khong_phai_script.py").write_text("print(1)", encoding="utf-8")
    (tmp_path / "ngoai.py").write_text("print('thoát ra ngoài')", encoding="utf-8")
    return SkillScriptBackend(root_dir=tmp_path, timeout=10)


# ---------- SkillScriptBackend: chỉ chạy script của skill ----------
def test_runs_skill_script(backend):
    res = backend.execute(f"python {SCRIPT} --text 'Báo cáo sự cố phần mềm'")
    assert res.exit_code == 0
    assert '"don_vi": "Phòng Kỹ thuật - CNTT"' in res.output


@pytest.mark.parametrize(
    "command",
    [
        "ls -la",
        "python -c 'print(1)'",
        "bash /skills/thu/scripts/env.py",
        "python /skills/phan-loai-van-ban/SKILL.md",
        "python /skills/thu/khong_phai_script.py",  # .py nhưng không nằm trong scripts/
        "python /skills/../ngoai.py",  # thoát khỏi /skills/
        "python /skills/khong-ton-tai/scripts/x.py",
        "python",
    ],
)
def test_denies_everything_else(backend, command):
    res = backend.execute(command)
    assert res.exit_code == 126
    assert "Từ chối" in res.output


@pytest.mark.parametrize("payload", ["sự cố; echo PWNED", "sự cố $(echo PWNED)", "sự cố | echo PWNED"])
def test_shell_metacharacters_are_plain_text(backend, payload):
    """Không qua shell: `;`, `$()`, `|` chỉ là chữ trong tham số --text."""
    res = backend.execute(f"python {SCRIPT} --text '{payload}'")
    assert res.exit_code == 0
    assert res.output.strip().splitlines() == [res.output.strip()]  # đúng một dòng JSON, không có dòng PWNED
    assert res.output.lstrip().startswith("{")


def test_unparsable_command(backend):
    res = backend.execute("python 'thiếu nháy")
    assert res.exit_code == 2


def test_script_env_is_minimal(backend, monkeypatch):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "bi-mat")
    res = backend.execute("python /skills/thu/scripts/env.py")
    assert res.exit_code == 0
    assert "AWS_SECRET_ACCESS_KEY" not in res.output


def test_script_timeout(backend):
    res = backend.execute("python /skills/thu/scripts/ngu.py", timeout=1)
    assert res.exit_code == 124


def test_script_error_is_returned(backend):
    res = backend.execute("python /skills/thu/scripts/loi.py")
    assert res.exit_code == 3
    assert "hỏng" in res.output


def test_aexecute(backend):
    res = asyncio.run(backend.aexecute(f"python {SCRIPT} --text 'sự cố'"))
    assert res.exit_code == 0


# ---------- make_model ----------
def test_make_model():
    assert isinstance(make_model(), OfflineSkillModel)  # SKILL_MODEL=offline trong conftest
    assert make_model("anthropic:claude-sonnet-4-5") == "anthropic:claude-sonnet-4-5"


# ---------- SkillAgent (model offline, không cần API key) ----------
def test_agent_classifies(skill_dir):
    out = SkillAgent(skill_dir).invoke("Báo cáo sự cố phần mềm eOffice không gửi được văn bản")
    assert out["valid_json"] is True
    assert out["don_vi"] == "Phòng Kỹ thuật - CNTT"


def test_agent_rejects_invalid_skill_dir(tmp_path):
    (tmp_path / "SKILL.md").write_text("---\nname: x\n---\n", encoding="utf-8")  # thiếu scripts/
    with pytest.raises(ValueError, match="không đúng cấu trúc skill"):
        SkillAgent(tmp_path)


def test_agent_non_json_answer(tmp_path):
    skill = tmp_path / "khong-script"
    (skill / "scripts").mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        textwrap.dedent("""\
            ---
            name: khong-script
            description: Skill thử, không chỉ tới script nào.
            ---
            # Không có hướng dẫn chạy script
            """),
        encoding="utf-8",
    )
    out = SkillAgent(skill).invoke("Báo cáo sự cố")
    assert out["valid_json"] is False
    assert out["don_vi"] is None
