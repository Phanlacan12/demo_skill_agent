"""SkillScriptBackend, ModelFactory, AgentResult và SkillAgent (model offline)."""

import asyncio
import shutil
import textwrap

import pytest

from skillops.agent import AgentResult, ModelFactory, SkillAgent, SkillScriptBackend
from skillops.config import AgentConfig
from skillops.offline_model import OfflineSkillModel

SCRIPT = "/skills/phan-loai-van-ban/scripts/phan_loai.py"
TEXT = "Báo cáo sự cố phần mềm eOffice không gửi được văn bản"


@pytest.fixture
def backend(tmp_path, skill_dir):
    """Backend có skill ví dụ và skill thử /skills/thu/ với vài script tự viết."""
    shutil.copytree(skill_dir, tmp_path / "skills" / "phan-loai-van-ban")
    scripts = tmp_path / "skills" / "thu" / "scripts"
    scripts.mkdir(parents=True)
    files = {
        scripts / "env.py": "import os, json; print(json.dumps(sorted(os.environ)))",
        scripts / "ngu.py": "import time; time.sleep(5)",
        scripts / "loi.py": "import sys; print('hỏng', file=sys.stderr); sys.exit(3)",
        tmp_path / "skills" / "thu" / "khong_phai_script.py": "print(1)",
        tmp_path / "ngoai.py": "print('thoát ra ngoài')",
    }
    for path, code in files.items():
        path.write_text(code, encoding="utf-8")
    return SkillScriptBackend(root_dir=tmp_path, timeout=10)


# ---------- SkillScriptBackend: chỉ chạy script của skill ----------
def test_runs_skill_script(backend):
    """Script trong scripts/ của skill chạy được."""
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
        # .py nhưng không nằm trong scripts/
        "python /skills/thu/khong_phai_script.py",
        # thoát khỏi /skills/
        "python /skills/../ngoai.py",
        "python /skills/khong-ton-tai/scripts/x.py",
        "python",
    ],
)
def test_denies_everything_else(backend, command):
    """Mọi lệnh khác bị từ chối với mã 126."""
    res = backend.execute(command)
    assert res.exit_code == 126
    assert "Từ chối" in res.output


@pytest.mark.parametrize(
    "payload", ["sự cố; echo PWNED", "sự cố $(echo PWNED)", "sự cố | echo PWNED"]
)
def test_shell_metacharacters_are_plain_text(backend, payload):
    """Không qua shell: `;`, `$()`, `|` chỉ là chữ trong tham số --text."""
    res = backend.execute(f"python {SCRIPT} --text '{payload}'")
    assert res.exit_code == 0
    # đúng một dòng JSON, không có dòng PWNED
    assert res.output.strip().splitlines() == [res.output.strip()]
    assert res.output.lstrip().startswith("{")


def test_unparsable_command(backend):
    """Lệnh không tách được bằng shlex -> mã 2."""
    assert backend.execute("python 'thiếu nháy").exit_code == 2


def test_script_env_is_minimal(backend, monkeypatch):
    """Script không thấy biến bí mật của tiến trình."""
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "bi-mat")
    res = backend.execute("python /skills/thu/scripts/env.py")
    assert res.exit_code == 0
    assert "AWS_SECRET_ACCESS_KEY" not in res.output


def test_script_timeout(backend):
    """Quá timeout -> mã 124."""
    res = backend.execute("python /skills/thu/scripts/ngu.py", timeout=1)
    assert res.exit_code == 124


def test_script_error_is_returned(backend):
    """Mã lỗi và stderr của script được trả về."""
    res = backend.execute("python /skills/thu/scripts/loi.py")
    assert res.exit_code == 3
    assert "hỏng" in res.output


def test_aexecute(backend):
    """Bản async chạy được."""
    res = asyncio.run(backend.aexecute(f"python {SCRIPT} --text 'sự cố'"))
    assert res.exit_code == 0


# ---------- ModelFactory ----------
def test_model_factory():
    """offline -> model giả lập; tên khác trả nguyên cho deepagents."""
    factory = ModelFactory()
    assert factory is ModelFactory()
    assert isinstance(factory.create(), OfflineSkillModel)
    assert isinstance(factory.create("offline"), OfflineSkillModel)
    name = "anthropic:claude-sonnet-4-5"
    assert factory.create(name) == name


# ---------- AgentResult.parse_json ----------
@pytest.mark.parametrize(
    "content, expected",
    [
        ('{"a": 1}', {"a": 1}),
        ('Kết quả:\n```json\n{"a": "b"}\n```', {"a": "b"}),
        ("không có json", None),
        ("{hỏng}", None),
        ("[1, 2]", None),
    ],
)
def test_parse_json(content, expected):
    """Tách JSON object trong câu trả lời; không có / hỏng -> None."""
    assert AgentResult.parse_json(content) == expected


# ---------- SkillAgent (model offline, không cần API key) ----------
def test_agent_returns_skill_output(skill_dir):
    """Agent đọc SKILL.md, chạy script, trả JSON của skill."""
    res = SkillAgent(skill_dir, AgentConfig()).invoke(TEXT)
    assert res.valid_json is True
    assert res.output["don_vi"] == "Phòng Kỹ thuật - CNTT"
    assert res.value is res.output
    assert res.latency_ms >= 0 and res.steps > 1


def test_agent_uses_config(skill_dir):
    """AgentConfig được giữ trên agent."""
    config = AgentConfig(system_prompt="Prompt riêng", script_timeout_s=5)
    assert SkillAgent(skill_dir, config).config.system_prompt == "Prompt riêng"


def test_agent_text_output_mode(skill_dir):
    """output=text: không tách JSON, value là câu trả lời."""
    res = SkillAgent(skill_dir, AgentConfig(output="text")).invoke(TEXT)
    assert res.output is None and res.valid_json is False
    assert '"don_vi"' in res.text and res.value == res.text


def test_agent_rejects_invalid_skill_dir(tmp_path):
    """Thiếu scripts/ -> ValueError."""
    (tmp_path / "SKILL.md").write_text("---\nname: x\n---\n", encoding="utf-8")
    with pytest.raises(ValueError, match="không đúng cấu trúc skill"):
        SkillAgent(tmp_path)


def test_agent_non_json_answer(tmp_path):
    """SKILL.md không chỉ tới script: câu trả lời không phải JSON."""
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
    res = SkillAgent(skill).invoke("Báo cáo sự cố")
    assert res.valid_json is False
    assert res.output is None
    assert "không chỉ tới script" in res.text
