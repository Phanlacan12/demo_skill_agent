"""Nền tảng giả của mức `day-du`: phía BE mà agent gọi ra (tệp, khe, callback, git).

Khác `RecordingPlatform` của bộ kiểm hợp đồng (skillops.a2a.conformance) ở hai điểm, để
agent chạy ở Pod/container khác gọi tới được và nhận kho mã y như BE thật gửi:

- nghe trên `0.0.0.0`, công bố địa chỉ `advertise` (IP Pod của Job, lấy qua downward
API);
- `repositories` là `cloneUrl` + PAT (card `repo.access: [pat]`), kho phục vụ bằng
  `git http-backend` (smart HTTP: fetch theo commit, `--depth 1`, `--filter=blob:none`)
  thay
  cho bản chụp tar.gz. Header Authorization mà git của agent gửi được ghi lại để kiểm
  PAT.

Không sửa thư viện: chỉ kế thừa và thay server HTTP sau khi lớp cha dựng xong.
"""

from __future__ import annotations

import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
from datetime import UTC, datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

from skillops.a2a.conformance import RecordingPlatform

GIT_PREFIX = "/git/"
PAT_USER = "oauth2"


def local_ip() -> str:
    """IP của máy/Pod này (đường ra mặc định), dùng khi không chỉ định advertise."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))
            return str(s.getsockname()[0])
        except OSError:
            return "127.0.0.1"


class NenTangMo(RecordingPlatform):
    """RecordingPlatform nghe 0.0.0.0, kho mã giao bằng cloneUrl + PAT."""

    def __init__(
        self, bind: str = "0.0.0.0", port: int = 0, advertise: str | None = None
    ) -> None:
        """advertise: host trong URL ký sẵn / webhook / cloneUrl (mặc định IP máy)."""
        self.git_root = Path(tempfile.mkdtemp(prefix="kiem-tra-git-"))
        self.pat = "kiem-tra-pat-" + secrets.token_hex(8)
        super().__init__()
        self.server.shutdown()  # server 127.0.0.1 của lớp cha
        self.server.server_close()
        self.server = ThreadingHTTPServer((bind, port), self._handler())
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://{advertise or local_ip()}:{self.server.server_port}"

    def close(self) -> None:
        """Tắt server, xoá các kho tạm."""
        super().close()
        shutil.rmtree(self.git_root, ignore_errors=True)

    # ---------- HTTP ----------
    def _handler(self) -> Any:
        """Handler của lớp cha; đường dẫn /git/... chuyển cho git http-backend."""
        base = super()._handler()
        platform = self

        def wrap(method: str) -> Any:
            """do_<METHOD>: /git/ -> CGI git, còn lại như cũ."""
            serve = getattr(base, f"do_{method}")

            def do(handler: Any) -> None:
                """Một request."""
                if handler.path.startswith(GIT_PREFIX):
                    auth = handler.headers.get("Authorization") or ""
                    platform.events.append((method, handler.path, auth))
                    platform.serve_git(handler, method)
                else:
                    serve(handler)

            return do

        return type(
            "NenTangHandler", (base,), {"do_GET": wrap("GET"), "do_POST": wrap("POST")}
        )

    def serve_git(self, handler: Any, method: str) -> None:
        """Chạy `git http-backend` (CGI) cho một request của git client."""
        path, _, query = handler.path[len(GIT_PREFIX) - 1 :].partition("?")
        n = int(handler.headers.get("Content-Length") or 0)
        body = handler.rfile.read(n) if n else b""
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "GIT_PROJECT_ROOT": str(self.git_root),
            "GIT_HTTP_EXPORT_ALL": "1",
            "GIT_CONFIG_NOSYSTEM": "1",
            "REQUEST_METHOD": method,
            "PATH_INFO": path,
            "QUERY_STRING": query,
            "CONTENT_TYPE": handler.headers.get("Content-Type") or "",
            "CONTENT_LENGTH": str(len(body)),
            "REMOTE_ADDR": handler.client_address[0],
        }
        for header, var in (
            ("Git-Protocol", "GIT_PROTOCOL"),
            ("Content-Encoding", "HTTP_CONTENT_ENCODING"),
        ):
            if handler.headers.get(header):
                env[var] = handler.headers[header]
        try:
            out = subprocess.run(
                ["git", "http-backend"],
                input=body,
                env=env,
                capture_output=True,
                timeout=300,
                check=False,
            ).stdout
        except (OSError, subprocess.TimeoutExpired):
            handler.send_response(502)
            handler.end_headers()
            return
        # đầu ra CGI: các header, một dòng trống, rồi thân
        head, _, payload = out.partition(b"\r\n\r\n" if b"\r\n\r\n" in out else b"\n\n")
        status, headers = 200, []
        for line in head.decode("latin-1").splitlines():
            name, _, value = line.partition(":")
            if name.lower() == "status":
                status = int(value.strip().split()[0])
            elif name:
                headers.append((name.strip(), value.strip()))
        handler.send_response(status)
        for name, value in headers:
            handler.send_header(name, value)
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    # ---------- kho mã ----------
    def publish_repo(self, code: str, src: Path) -> tuple[str, str]:
        """Thư mục mã -> kho bare ở /git/<code>.git; trả (cloneUrl, commit)."""
        work = Path(tempfile.mkdtemp(prefix="kiem-tra-src-"))
        try:
            shutil.copytree(src, work / "src", ignore=shutil.ignore_patterns(".git"))
            git = [
                "git",
                "-C",
                str(work / "src"),
                "-c",
                "user.name=kiem-tra",
                "-c",
                "user.email=kiem-tra@local",
            ]
            for argv in (
                ["init", "-q", "-b", "main"],
                ["add", "-A"],
                ["commit", "-qm", "mau kiem tra"],
            ):
                subprocess.run([*git, *argv], check=True, capture_output=True)
            sha = subprocess.run(
                [*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True
            ).stdout.strip()
            bare = self.git_root / f"{code}.git"
            subprocess.run(
                ["git", "clone", "-q", "--bare", str(work / "src"), str(bare)],
                check=True,
                capture_output=True,
            )
        finally:
            shutil.rmtree(work, ignore_errors=True)
        for key in (
            "uploadpack.allowAnySHA1InWant",
            "uploadpack.allowFilter",
            "http.receivepack",
        ):
            value = "false" if key == "http.receivepack" else "true"
            subprocess.run(["git", "-C", str(bare), "config", key, value], check=True)
        return f"{self.base}{GIT_PREFIX}{code}.git", sha

    def repositories(
        self, cmd: dict[str, Any], repos: dict[str, Path]
    ) -> list[dict[str, Any]]:
        """`repositories` như BE gửi khi card khai `repo.access: [pat]`."""
        out = []
        expires = (
            (datetime.now(UTC) + timedelta(hours=4)).isoformat().replace("+00:00", "Z")
        )
        for code, path in repos.items():
            url, sha = self.publish_repo(code, Path(path))
            out.append(
                {
                    "subsystemCode": code,
                    "scmConnectionId": "kiem-tra",
                    "repositoryPath": f"kiem-tra/{code}",
                    "commitV2": sha,
                    "cloneUrl": url,
                    "scm": {"provider": "gitlab"},
                    "credential": {
                        "kind": "pat",
                        "secret": self.pat,
                        "expiresAt": expires,
                    },
                }
            )
        return out

    def git_auth_ok(self) -> bool | None:
        """git của agent có gửi đúng PAT không (None: chưa có request git nào)."""
        import base64

        auths = {a for m, p, a in self.events if p.startswith(GIT_PREFIX)}
        if not auths:
            return None
        good = "Basic " + base64.b64encode(f"{PAT_USER}:{self.pat}".encode()).decode()
        return good in auths
