"""Hạ tầng I/O của agent A2A: E1/E2 URL ký sẵn, lấy kho mã, P3 push notification.

So với agent mẫu (`agent-urd-sample/urd_agent/infrastructure.py`), sửa các điểm
trong bảng "Giới hạn cần biết" của README mẫu:

- trần cỡ theo từng ô input (`maxMb` của card), không dùng chung 50 MiB;
- tải theo luồng ra tệp tạm, băm sha256 dần (không giữ cả tệp trong RAM);
- PAT truyền cho git qua biến môi trường GIT_CONFIG_* (không nằm trong argv, `ps`
  không thấy);
- nhận bản chụp `.zip` (hợp đồng 1.10.0, `archiveFormat: zip`), giải nén phòng thủ;
  vi phạm -> INPUT-004.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

import httpx

from skillops.a2a.errors import input_invalid, internal
from skillops.utils import LogManager

log = LogManager().get_logger(__name__)

CHUNK = 1 << 16
DEFAULT_MAX_BYTES = 50 << 20
# giới hạn giải nén của hợp đồng 1.10.0 (áp cho cả zip và tar.gz)
MAX_EXTRACT_BYTES = 1 << 30
MAX_EXTRACT_FILES = 2000
DRIVE = re.compile(r"^[A-Za-z]:")
SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]")


class PresignedObjectIO:
    """GET / PUT tệp bằng URL ký sẵn của nền tảng; kiểm cỡ và sha256 khi tải."""

    def __init__(self, timeout: float = 60) -> None:
        """timeout: giây cho mỗi lần GET / PUT."""
        self.timeout = timeout

    def download(
        self, ref: dict[str, Any], dest: Path, max_bytes: int = DEFAULT_MAX_BYTES
    ) -> Path:
        """Tải `ref.url` về `dest` theo luồng; vượt cỡ hoặc lệch sha256 -> INPUT-002.

        HTTP khác 200 -> INPUT-003 (thử lại được: URL có thể đã hết hạn).
        """
        digest = hashlib.sha256()
        size = 0
        dest.parent.mkdir(parents=True, exist_ok=True)
        with (
            httpx.stream("GET", str(ref["url"]), timeout=self.timeout) as r,
            dest.open("wb") as out,
        ):
            if r.status_code != 200:
                raise input_invalid(
                    "INPUT-003",
                    f"Không tải được tệp (HTTP {r.status_code})",
                    retryable=True,
                )
            for chunk in r.iter_bytes(CHUNK):
                size += len(chunk)
                if size > max_bytes:
                    raise input_invalid(
                        "INPUT-002", f"Tệp vượt cỡ cho phép ({max_bytes >> 20} MB)"
                    )
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != ref.get("sha256"):
            raise input_invalid("INPUT-002", "sha256 của tệp không khớp")
        return dest

    def get(self, ref: dict[str, Any], max_bytes: int = DEFAULT_MAX_BYTES) -> bytes:
        """Tải về bộ nhớ (tệp nhỏ); kiểm như download."""
        with tempfile.TemporaryDirectory(prefix="skillops-get-") as tmp:
            return self.download(ref, Path(tmp) / "f", max_bytes).read_bytes()

    def put(self, url: str, data: bytes, media: str) -> None:
        """PUT một khe đầu ra; lỗi HTTP -> AGT-001 thử lại được."""
        r = httpx.put(
            url, content=data, headers={"Content-Type": media}, timeout=self.timeout
        )
        if r.status_code >= 300:
            raise internal(
                f"Không ghi được đầu ra (HTTP {r.status_code})", retryable=True
            )


class SafeExtractor:
    """Giải nén phòng thủ (hợp đồng 1.10.0): đếm byte thật, chặn đường dẫn xấu."""

    def __init__(
        self, max_bytes: int = MAX_EXTRACT_BYTES, max_files: int = MAX_EXTRACT_FILES
    ) -> None:
        """max_bytes / max_files: trần tổng giải nén."""
        self.max_bytes = max_bytes
        self.max_files = max_files

    @staticmethod
    def bad(detail: str) -> Exception:
        """Lỗi INPUT-004 (không thử lại)."""
        return input_invalid("INPUT-004", detail)

    def check_name(self, name: str, seen: set[str]) -> PurePosixPath:
        """Tên mục hợp lệ -> đường dẫn tương đối; vi phạm -> INPUT-004."""
        if "\\" in name or name.startswith("/") or DRIVE.match(name):
            raise self.bad(f"Tên mục không hợp lệ: {name[:120]}")
        path = PurePosixPath(name)
        if ".." in path.parts:
            raise self.bad(f"Tên mục chứa '..': {name[:120]}")
        key = str(path).casefold()
        if key in seen:
            raise self.bad(f"Hai mục trùng tên: {name[:120]}")
        seen.add(key)
        return path

    def extract_zip(self, archive: Path, target: Path) -> int:
        """Giải nén .zip theo thư mục trung tâm; trả số tệp."""
        try:
            with zipfile.ZipFile(archive) as zf:
                return self._zip_members(zf, target)
        except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError) as e:
            raise self.bad(f"Tệp .zip hỏng: {type(e).__name__}") from None

    def _zip_members(self, zf: zipfile.ZipFile, target: Path) -> int:
        """Kiểm và ghi từng mục của zip."""
        seen: set[str] = set()
        budget = [self.max_bytes]
        files = 0
        for info in zf.infolist():
            path = self.check_name(info.filename, seen)
            if info.flag_bits & 0x1:
                raise self.bad(f"Mục mã hoá: {info.filename[:120]}")
            if self._special_zip_entry(info):
                raise self.bad(f"Mục không phải tệp thường: {info.filename[:120]}")
            if info.is_dir():
                (target / path).mkdir(parents=True, exist_ok=True)
                continue
            files += 1
            if files > self.max_files:
                raise self.bad(f"Quá {self.max_files} tệp")
            # zf.open kiểm local header khớp thư mục trung tâm (BadZipFile nếu lệch)
            with zf.open(info) as src:
                self._write(src, target / path, budget)
        return files

    @staticmethod
    def _special_zip_entry(info: zipfile.ZipInfo) -> bool:
        """Mục zip tạo trên Unix có bit loại tệp khác tệp thường / thư mục
        (symlink, thiết bị, FIFO...). Bit loại bằng 0 (chỉ có quyền) là tệp thường."""
        if info.create_system != 3:
            return False
        kind = stat.S_IFMT(info.external_attr >> 16)
        return kind not in (0, stat.S_IFREG, stat.S_IFDIR)

    def extract_tar(self, archive: Path, target: Path) -> int:
        """Giải nén tar.gz (filter "data": chặn ../, symlink ra ngoài, thiết bị)."""
        seen: set[str] = set()
        budget = [self.max_bytes]
        files = 0
        try:
            with tarfile.open(archive, mode="r:gz") as tf:
                for member in tf:
                    path = self.check_name(member.name, seen)
                    if member.isdir():
                        continue
                    if not member.isfile():
                        raise self.bad(
                            f"Mục không phải tệp thường: {member.name[:120]}"
                        )
                    files += 1
                    if files > self.max_files:
                        raise self.bad(f"Quá {self.max_files} tệp")
                    tarfile.data_filter(member, str(target))
                    src = tf.extractfile(member)
                    if src is not None:
                        with src:
                            self._write(src, target / path, budget)
        except (tarfile.TarError, EOFError, OSError) as e:
            raise self.bad(f"Bản chụp tar.gz hỏng: {type(e).__name__}") from None
        return files

    def _write(self, src: Any, dest: Path, budget: list[int]) -> None:
        """Chép luồng ra tệp, trừ dần ngân sách byte (đếm byte thật)."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("wb") as out:
            while chunk := src.read(CHUNK):
                budget[0] -= len(chunk)
                if budget[0] < 0:
                    raise self.bad(f"Tổng giải nén vượt {self.max_bytes >> 20} MB")
                out.write(chunk)


MB_BYTES = 1 << 20


class GitRepoFetcher:
    """Lấy kho đúng commit: bản chụp `archiveV2` (tar.gz / zip) hoặc clone bằng PAT."""

    def __init__(
        self, objects: PresignedObjectIO, extractor: SafeExtractor | None = None
    ) -> None:
        """objects: kênh tải URL ký sẵn; extractor: giải nén phòng thủ."""
        self.objects = objects
        self.extractor = extractor or SafeExtractor()

    def fetch(
        self,
        repo: dict[str, Any],
        dest: Path,
        max_bytes: int,
        paths: tuple[str, ...] = (),
    ) -> Path:
        """Lấy một kho vào `dest/<subsystemCode>`; trả thư mục đã lấy.

        paths (tuỳ chọn, mẫu kiểu gitignore như "*.java"): clone chỉ tải các tệp
        khớp (partial clone + sparse checkout) rồi kiểm tổng dung lượng ≤ max_bytes.
        Rỗng: lấy cả kho như cũ.
        """
        name = SAFE_NAME.sub("_", str(repo.get("subsystemCode") or "repo"))
        target = dest / name
        target.mkdir(parents=True, exist_ok=True)
        if repo.get("archiveV2"):
            self._extract(repo, target, max_bytes)
        elif repo.get("cloneUrl") and paths:
            self._clone_paths(repo, target, paths)
            self._check_size(repo, target, max_bytes)
        elif repo.get("cloneUrl"):
            self._clone(repo, target)
        else:
            raise input_invalid(
                "INPUT-001", "Kho mã không có bản chụp hay địa chỉ clone"
            )
        return target

    @staticmethod
    def label(repo: dict[str, Any]) -> str:
        """`đường/dẫn @commit7` để ghi tiến độ."""
        commit = str(repo.get("commitV2") or "")[:7]
        return f"{repo.get('repositoryPath', '')} @{commit}"

    def _extract(self, repo: dict[str, Any], target: Path, max_bytes: int) -> None:
        """Tải bản chụp rồi giải nén theo `archiveFormat` (mặc định tar.gz)."""
        fmt = str(repo.get("archiveFormat") or "tar.gz")
        with tempfile.TemporaryDirectory(prefix="skillops-repo-") as tmp:
            archive = self.objects.download(
                repo["archiveV2"], Path(tmp) / f"archive.{fmt}", max_bytes
            )
            if fmt == "zip":
                self.extractor.extract_zip(archive, target)
            else:
                self.extractor.extract_tar(archive, target)

    @staticmethod
    def _git_env(repo: dict[str, Any]) -> dict[str, str]:
        """Môi trường của git: PAT trong GIT_CONFIG_* (không argv, không log, không
        ghi .git/config)."""
        cred = repo.get("credential") or {}
        user = cred.get("username") or "oauth2"
        basic = base64.b64encode(f"{user}:{cred.get('secret', '')}".encode()).decode()
        return {
            **os.environ,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.extraHeader",
            "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
        }

    def _run_git(
        self, repo: dict[str, Any], steps: list[tuple[list[str], int]]
    ) -> None:
        """Chạy lần lượt các lệnh git; lỗi / quá giờ -> INPUT-003 (thử lại được)."""
        env = self._git_env(repo)
        try:
            for argv, timeout in steps:
                subprocess.run(
                    argv, check=True, capture_output=True, timeout=timeout, env=env
                )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            raise input_invalid(
                "INPUT-003",
                f"Không lấy được kho {self.label(repo)}",
                retryable=True,
            ) from None

    def _clone_paths(
        self, repo: dict[str, Any], target: Path, paths: tuple[str, ...]
    ) -> None:
        """Chỉ tải các tệp khớp `paths` tại commitV2: `--filter=blob:none` (không tải
        nội dung tệp lúc fetch) + sparse checkout (checkout chỉ tải nội dung tệp khớp).
        Máy chủ không hỗ trợ filter thì git tải đủ, sparse checkout vẫn chỉ ghi ra
        các tệp khớp."""
        git = ["git", "-C", str(target)]
        self._run_git(
            repo,
            [
                (["git", "init", "-q", str(target)], 30),
                ([*git, "remote", "add", "origin", str(repo["cloneUrl"])], 30),
                ([*git, "config", "core.sparseCheckout", "true"], 30),
                ([*git, "config", "core.sparseCheckoutCone", "false"], 30),
            ],
        )
        info = target / ".git" / "info"
        info.mkdir(parents=True, exist_ok=True)
        (info / "sparse-checkout").write_text("\n".join(paths) + "\n", "utf-8")
        self._run_git(
            repo,
            [
                (
                    [
                        *git,
                        "fetch",
                        "-q",
                        "--depth",
                        "1",
                        "--filter=blob:none",
                        "origin",
                        str(repo.get("commitV2") or ""),
                    ],
                    600,
                ),
                ([*git, "checkout", "-q", "FETCH_HEAD"], 1800),
            ],
        )

    def _check_size(self, repo: dict[str, Any], target: Path, max_bytes: int) -> None:
        """Tổng dung lượng kho đã lấy (kể cả .git) ≤ max_bytes, không thì INPUT-002."""
        total = 0
        for path in target.rglob("*"):
            if path.is_file() and not path.is_symlink():
                total += path.stat().st_size
        if total > max_bytes:
            remove_tree(target)
            raise input_invalid(
                "INPUT-002",
                f"Kho {self.label(repo)} sau khi lọc tệp cần dùng vẫn "
                f"{total / MB_BYTES:.0f} MB, vượt trần {max_bytes / MB_BYTES:.0f} MB: "
                "tách kho theo phân hệ",
            )

    def _clone(self, repo: dict[str, Any], target: Path) -> None:
        """git fetch đúng commitV2, PAT trong GIT_CONFIG_* (không argv, không log)."""
        env = self._git_env(repo)
        git = ["git", "-C", str(target)]
        steps = [
            (["git", "init", "-q", str(target)], 30),
            (
                [
                    *git,
                    "fetch",
                    "-q",
                    "--depth",
                    "1",
                    str(repo["cloneUrl"]),
                    str(repo.get("commitV2") or ""),
                ],
                600,
            ),
            ([*git, "checkout", "-q", "FETCH_HEAD"], 120),
        ]
        try:
            for argv, timeout in steps:
                subprocess.run(
                    argv, check=True, capture_output=True, timeout=timeout, env=env
                )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            raise input_invalid(
                "INPUT-003",
                f"Không lấy được kho {self.label(repo)}",
                retryable=True,
            ) from None


def count_files(root: Path) -> int:
    """Số tệp trong thư mục (bỏ .git)."""
    return sum(1 for p in root.rglob("*") if p.is_file() and ".git" not in p.parts)


def remove_tree(path: Path) -> None:
    """Xoá thư mục, bỏ qua lỗi (dọn thư mục tạm của lượt chạy)."""
    shutil.rmtree(path, ignore_errors=True)


class PushNotifier:
    """Callback P3: gửi ít nhất một lần, thử lại có giới hạn.

    Mất callback thì nền tảng đối soát bằng GetTask, nên lỗi không ném ra.
    """

    def __init__(
        self, config: dict[str, Any], attempts: int = 3, timeout: float = 10
    ) -> None:
        """config: `pushNotificationConfig` của SendMessage."""
        self.url = str(config.get("url") or "")
        auth = config.get("authentication") or {}
        self.token = str(auth.get("credentials") or config.get("token") or "")
        self.attempts = attempts
        self.timeout = timeout

    def send(self, body: dict[str, Any]) -> None:
        """POST body tới webhook; 5xx / lỗi mạng thì thử lại (1 s, 3 s...)."""
        if not self.url:
            return
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/a2a+json",
        }
        for n in range(self.attempts):
            try:
                r = httpx.post(
                    self.url, json=body, headers=headers, timeout=self.timeout
                )
                if r.status_code < 500:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(1 + n * 2)
        log.warning(
            "a2a.callback.failed",
            "Không gửi được callback, nền tảng sẽ đối soát bằng GetTask",
            attempts=self.attempts,
        )
