"""Không gian tạm của tiến trình agent và clone chỉ tệp cần dùng (đều TUỲ CHỌN).

skillops/a2a/workspace.py, GitRepoFetcher(paths=...), A2ACore(room_check=...),
A2AConfig.workspace / work_dir / min_free_gb. Không bật thì hành vi như cũ: các agent
đã chạy (urd-audit, doc-audit) không đổi gì.
"""

import subprocess
import sys

import pytest
from conftest import ROOT

from skillops.a2a.card import AgentCard, load_declaration
from skillops.a2a.core import A2ACore, RpcFault
from skillops.a2a.errors import AgentError
from skillops.a2a.io import GitRepoFetcher, PresignedObjectIO, PushNotifier
from skillops.a2a.testing import FakePlatform
from skillops.a2a.workspace import Workspace, pid_alive
from skillops.config import A2AConfig, ConfigLoader

SKILL = ROOT / "examples/doi-soat-yeu-cau/phat-trien-skill/skills/v4/doi-soat-yeu-cau"


def dead_pid() -> int:
    """pid của một tiến trình vừa kết thúc."""
    with subprocess.Popen([sys.executable, "-c", "pass"]) as proc:
        proc.wait()
    return proc.pid


# ---------- Workspace ----------
def test_workspace_dir_per_process(tmp_path):
    """Mỗi tiến trình một thư mục <skill>/<deploy_id>-<pid>, lượt là thư mục con."""
    ws = Workspace("doi-soat-yeu-cau", tmp_path, "v5-abc")
    assert ws.dir.parent == tmp_path / "skillops-work" / "doi-soat-yeu-cau"
    assert ws.dir.name.startswith("v5-abc-") and (ws.dir / ".pid").is_file()
    run = ws.new_run()
    assert run.parent == ws.dir and run.name.startswith("run-")


def test_reap_only_dead_processes(tmp_path):
    """Khởi động: xoá thư mục của tiến trình đã chết, giữ của tiến trình còn sống."""
    base = tmp_path / "skillops-work" / "s"
    dead, alive, junk = base / "v1-dead", base / "v2-alive", base / "khong-pid"
    for d, pid in ((dead, dead_pid()), (alive, None)):
        (d / "run-x" / "repos").mkdir(parents=True)
        if pid is not None:
            (d / ".pid").write_text(str(pid))
    import os

    (alive / ".pid").write_text(str(os.getppid()))
    junk.mkdir(parents=True)
    ws = Workspace("s", tmp_path, "v3")
    removed = ws.reap()
    assert set(removed) == {dead, junk}
    assert alive.is_dir() and ws.dir.is_dir() and not dead.exists()
    assert pid_alive(os.getpid()) and not pid_alive(dead_pid())


def test_close_removes_own_dir(tmp_path):
    """Tiến trình thoát bình thường: thư mục của nó bị xoá (đăng ký atexit)."""
    ws = Workspace("s", tmp_path, "v1")
    ws.new_run()
    ws.close()
    assert not ws.dir.exists()


def test_room_problem(tmp_path):
    """Đĩa trống dưới min_free_gb -> lý do; không đặt ngưỡng -> luôn nhận."""
    assert Workspace("s", tmp_path).room_problem() is None
    assert (
        "dưới mức tối thiểu"
        in Workspace("s", tmp_path, min_free_gb=10**6).room_problem()
    )


def test_config_is_opt_in(tmp_path):
    """Mặc định tắt; bật bằng workspace: true (cả chuỗi từ ${VAR}) hoặc work_dir."""
    assert not A2AConfig().uses_workspace
    load = ConfigLoader().build_a2a
    assert load({"workspace": "true"}).uses_workspace
    loaded = load({"work_dir": str(tmp_path), "min_free_gb": "20"})
    assert loaded.workspace.min_free_gb == 20.0
    assert not load({"workspace": "false", "work_dir": ""}).uses_workspace


def test_core_busy_when_no_room():
    """room_check báo thiếu chỗ -> SendMessage trả -32005 (nền tảng xếp hàng lại)."""
    card = AgentCard.compose(load_declaration(SKILL), "doi-soat-yeu-cau", "1.0.3")
    platform = FakePlatform()
    try:
        cmd = platform.command((card.code, card.version), {})
        core = A2ACore(card, lambda t: None, PushNotifier, room_check=lambda: "đĩa đầy")
        with pytest.raises(RpcFault) as e:
            core.send_message(platform.send_params(cmd))
        assert e.value.code == -32005
    finally:
        platform.close()


# ---------- clone chỉ tệp cần dùng ----------
@pytest.fixture
def remote(tmp_path):
    """Kho git cục bộ (file://) có tệp mã và tệp nặng không cần (.jar)."""
    src = tmp_path / "remote"
    (src / "src").mkdir(parents=True)
    (src / "lib").mkdir()
    (src / "src/a.js").write_text("function luuHoSo() {}\n")
    (src / "src/b.java").write_text("class B {}\n")
    (src / "lib/nang.jar").write_bytes(b"\x00" * 300_000)
    git = ["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", str(src)], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "v1"], check=True)
    for key in ("uploadpack.allowFilter", "uploadpack.allowAnySHA1InWant"):
        subprocess.run(["git", "-C", str(src), "config", key, "true"], check=True)
    out = subprocess.run(
        [*git, "rev-parse", "HEAD", "HEAD:lib/nang.jar"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    repo = {
        "subsystemCode": "ho-so",
        "repositoryPath": "ho-so",
        "commitV2": out[0],
        "cloneUrl": f"file://{src}",
        "credential": {"kind": "pat", "secret": "glpat-x"},
    }
    return repo, out[1]


def test_clone_only_wanted_files(tmp_path, remote):
    """paths: chỉ tệp khớp được ghi ra; nội dung .jar không được tải về."""
    repo, jar_blob = remote
    target = GitRepoFetcher(PresignedObjectIO()).fetch(
        repo, tmp_path / "repos", 50 << 20, paths=("*.js", "*.java")
    )
    files = sorted(
        str(p.relative_to(target))
        for p in target.rglob("*")
        if p.is_file() and ".git" not in p.parts
    )
    assert files == ["src/a.js", "src/b.java"]
    has_jar = subprocess.run(
        ["git", "-C", str(target), "cat-file", "-e", jar_blob],
        capture_output=True,
        env={"GIT_NO_LAZY_FETCH": "1", "PATH": "/usr/bin:/bin"},
        check=False,  # mã thoát là kết quả cần kiểm (blob có hay không)
    )
    assert has_jar.returncode != 0, "nội dung .jar không được có trong kho đã lấy"


def test_clone_size_limit(tmp_path, remote):
    """Vượt trần sau khi lọc -> INPUT-002, thư mục kho bị xoá."""
    repo, _ = remote
    with pytest.raises(AgentError) as e:
        GitRepoFetcher(PresignedObjectIO()).fetch(
            repo, tmp_path / "repos", 1000, paths=("*.js",)
        )
    assert e.value.to_document()["messageCode"] == "INPUT-002"
    assert not (tmp_path / "repos/ho-so").exists()


def test_clone_without_paths_unchanged(tmp_path, remote):
    """Không khai paths (agent cũ): lấy cả kho như trước."""
    repo, _ = remote
    target = GitRepoFetcher(PresignedObjectIO()).fetch(
        repo, tmp_path / "repos", 50 << 20
    )
    assert (target / "lib/nang.jar").is_file() and (target / "src/a.js").is_file()
