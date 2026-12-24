"""Kiểm agent trong image có thông với BE không: đóng vai BE (bộ kiểm hợp đồng A2A).

Các mục kiểm lấy từ skillops.a2a.conformance.Conformance, chính bộ dùng để chứng minh
tiến
trình agent và gateway "BE không phân biệt được". In bảng PASS / FAIL, FAIL kèm gợi ý
sửa;
mã thoát 0 khi mọi mục PASS.

    # 1. nhanh: không gọi AI; từ máy bất kỳ, qua đúng địa chỉ BE gọi (Ingress)
    python kiem_ket_noi.py nhanh --url https://agents.vnpt.vn/doi-soat-yeu-cau/1.0.3
    --key "$A2A_API_KEY" \
        [--so-sanh https://<gateway cũ>/doi-soat-yeu-cau/1.0.3]

    # 2. ra-ngoai: chạy TRONG Pod, kiểm đường agent gọi ra (BE, git, Anthropic) và môi
    # trường
    kubectl exec deploy/doi-soat-yeu-cau -- python /app/kiem-tra/kiem_ket_noi.py
    ra-ngoai \
        --be https://be.vnpt.vn --git https://gitlab.vnpt.vn [--goi-ai]

    # 3. day-du: một lượt thật như BE (tốn lời gọi AI), thường chạy thành Job trong
    # cluster
    python kiem_ket_noi.py day-du --url ... --key ... [--mau mau/doi-soat-yeu-cau]
    [--advertise <IP>]
"""

from __future__ import annotations

import argparse
import dataclasses
import functools
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
TIMEOUT_S = 15
RAM_FS = {"tmpfs", "ramfs"}
# card mà BE (hợp đồng 1.9.0) nhận: repo.access chỉ snapshot | pat
BE_REPO_ACCESS = {"snapshot", "pat"}

HINTS = {
    "A0": "health không tới được: kiểm Ingress (host, path /<skill>/<agentVersion>, "
    "rewrite /$2), Service, Pod Ready",
    "A1": "card sai: PUBLIC_URL là gốc BE gọi (không kèm /<skill>/<ver>); Ingress phải "
    "bỏ tiền tố trước khi tới agent; agent_version phải bằng bản BE đã đăng ký",
    "BE19": "card có repo.access ngoài snapshot/pat: BE hợp đồng 1.9.0 sẽ từ chối; "
    "đổi khai báo và tăng agentVersion",
    "ERR": "bảng mã lỗi / khoá: A2A_API_KEY trong Secret phải đúng khoá BE gửi "
    "(X-API-Key, >= 32 ký tự); Ingress không chặn POST /a2a, không đổi thân request "
    "(proxy-body-size > maxRequestBytes)",
    "SO-SANH": "card khác bản đang chạy qua gateway: cần cùng bundle @prod, cùng "
    "agent_version, cùng pem (Secret agent-llm.pem); khác thì BE phải đăng ký lại",
    "NET": "Pod không gọi ra được: mở egress (NetworkPolicy / HTTPS_PROXY) tới host",
    "ENV": "thiếu biến / tệp: kiểm Secret và volume trong k8s/base/deployment.yaml",
    "TOOL": "thiếu công cụ trong image: build lại bằng dong-goi-image/build.sh",
    "AI": "Claude CLI không gọi được AI: ANTHROPIC_API_KEY sai / hết hạn mức, hoặc bị "
    "chặn egress tới api.anthropic.com",
    "WORK": "không gian tạm phải là ổ đĩa (PVC), không tmpfs, đủ trống MIN_FREE_GB",
    "A2": "SendMessage lỗi: xem log Pod (kubectl logs), lệnh mẫu có hợp với card không",
    "A3": "GetTask lỗi: chỉ chạy 1 replica (task giữ trong bộ nhớ của Pod)",
    "P3": "agent không callback được về BE: mở egress từ Pod tới địa chỉ webhook "
    "(ở mức day-du là Pod của Job)",
    "E2": "agent không ghi được khe kết quả: mở egress tới URL ký sẵn của BE",
    "GIT": "agent không clone được bằng cloneUrl + PAT: egress tới git host, PAT có "
    "quyền read_repository",
}


class Bang:
    """Bảng kết quả: mỗi dòng (mã, tên, đạt, chi tiết)."""

    def __init__(self) -> None:
        """Chưa có dòng nào."""
        self.rows: list[tuple[str, str, bool, str]] = []

    def add(self, code: str, title: str, ok: bool, detail: str = "") -> None:
        """Thêm một dòng và in ngay (lượt dài vẫn thấy tiến độ)."""
        self.rows.append((code, title, ok, detail))
        tail = f": {detail}" if detail else ""
        print(f"{'PASS' if ok else 'FAIL'} {code:<7} {title}{tail}", flush=True)
        if not ok and code.split("-")[0] in HINTS:
            print(f"     → {HINTS[code.split('-')[0]]}", flush=True)

    def run(self, code: str, title: str, check: Callable[[], Any]) -> bool:
        """Chạy một mục; lỗi bất kỳ là FAIL của mục đó (kèm thông điệp)."""
        try:
            detail = check()
        except Exception as e:  # mọi lỗi của một mục đều là FAIL của mục đó, kiểm tiếp
            self.add(code, title, False, f"{type(e).__name__}: {e}"[:400])
            return False
        self.add(code, title, True, detail if isinstance(detail, str) else "")
        return True

    @property
    def ok(self) -> bool:
        """Mọi dòng PASS."""
        return all(r[2] for r in self.rows)

    def summary(self) -> int:
        """In dòng tổng, trả mã thoát."""
        bad = [r for r in self.rows if not r[2]]
        print(
            f"\n{len(self.rows) - len(bad)}/{len(self.rows)} mục PASS"
            + ("" if not bad else f", {len(bad)} FAIL")
        )
        return 0 if not bad else 1


def agent_of(url: str) -> tuple[str, str]:
    """(agentCode, agentVersion) từ URL BE gọi `<gốc>/<skill>/<agentVersion>`."""
    parts = urlparse(url).path.strip("/").split("/")
    if len(parts) < 2:
        raise SystemExit(
            f"--url phải có dạng <gốc>/<skill>/<agentVersion>, nhận {url!r}"
        )
    return parts[-2], parts[-1]


def conformance(url: str, keys: tuple[str, ...], spec: Any = None) -> Any:
    """Bộ kiểm hợp đồng của skillops nhắm vào `url`."""
    from skillops.a2a.conformance import Conformance, Target
    from skillops.a2a.testing import CommandSpec

    return Conformance(
        Target(url.rstrip("/"), keys, agent_of(url)), spec or CommandSpec()
    )


def get_card(url: str) -> dict[str, Any]:
    """Card của agent tại `url` (header bỏ trang cảnh báo của ngrok bản miễn phí)."""
    import httpx

    r = httpx.get(
        f"{url.rstrip('/')}/.well-known/agent-card.json",
        headers={"ngrok-skip-browser-warning": "1"},
        timeout=TIMEOUT_S,
        follow_redirects=True,
    )
    r.raise_for_status()
    return dict(r.json())


def repo_access(card: dict[str, Any]) -> set[str]:
    """Mọi giá trị repo.access trong declaration.inputs của card."""
    found: set[str] = set()
    for ext in (card.get("capabilities") or {}).get("extensions") or []:
        decl = (ext.get("params") or {}).get("declaration") or {}
        for item in decl.get("inputs") or []:
            found |= set(((item or {}).get("repo") or {}).get("access") or [])
    return found


def normalized(card: dict[str, Any]) -> dict[str, Any]:
    """Card bỏ host và agentVersion (so hai nơi phục vụ cùng một agent).

    agentVersion nằm ở `version`, `params.agentVersion`, `declaration.agentVersion`
    và đoạn cuối đường dẫn của supportedInterfaces[].url; thay bằng "*".
    """
    card = json.loads(json.dumps(card))
    version = str(card.get("version") or "")
    for iface in card.get("supportedInterfaces") or []:
        path = urlparse(iface.get("url") or "").path
        iface["url"] = path.replace(f"/{version}/", "/*/") if version else path
    card["version"] = "*"
    for ext in (card.get("capabilities") or {}).get("extensions") or []:
        params = ext.get("params") or {}
        for holder in (params, params.get("declaration") or {}):
            if "agentVersion" in holder:
                holder["agentVersion"] = "*"
    return card


def diff_keys(a: Any, b: Any, path: str = "") -> list[str]:
    """Các đường dẫn khác nhau giữa hai JSON (tối đa vài chục)."""
    if isinstance(a, dict) and isinstance(b, dict):
        out: list[str] = []
        for k in sorted(set(a) | set(b)):
            out += diff_keys(a.get(k), b.get(k), f"{path}/{k}")
        return out
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [
            d
            for n, (x, y) in enumerate(zip(a, b))
            for d in diff_keys(x, y, f"{path}/{n}")
        ]
    return [] if a == b else [path or "/"]


# ---------- mức 1: nhanh ----------
def nhanh(args: argparse.Namespace, bang: Bang) -> None:
    """A0, A1, tương thích BE 1.9.0, bảng mã lỗi, khoá; tuỳ chọn so card với gateway."""
    keys = tuple(k for k in (args.key, args.key_cu) if k)
    if not keys:
        raise SystemExit("cần --key (X-API-Key BE dùng), hoặc biến A2A_API_KEY")
    conf = conformance(args.url, keys)
    try:
        bang.run("A0", "health không cần khoá trả status UP", conf.health)
        bang.run(
            "A1",
            "card đúng schema, URL /a2a khớp địa chỉ gọi, đúng định danh, "
            "không lộ khoá bí mật",
            conf.agent_card,
        )

        def be19() -> str:
            access = repo_access(get_card(args.url))
            extra = access - BE_REPO_ACCESS
            if extra:
                raise AssertionError(f"repo.access có {sorted(extra)}")
            return f"repo.access {sorted(access) or '—'}"

        bang.run("BE19", "card hợp với BE đang chạy hợp đồng 1.9.0", be19)
        bang.run(
            "ERR",
            "bảng mã lỗi JSON-RPC (-32700, -32600/-32601, -32602, 413)",
            conf.rpc_errors,
        )
        bang.run(
            "ERR-KEY",
            "X-API-Key sai / thiếu → 401 -32001, khoá đúng được nhận",
            conf.auth,
        )
    finally:
        conf.client.close()
    if args.so_sanh:

        def so_sanh() -> str:
            card_mine, card_theirs = get_card(args.url), get_card(args.so_sanh)
            diff = diff_keys(normalized(card_theirs), normalized(card_mine))
            if diff:
                raise AssertionError(f"khác ở {diff[:8]}")
            v_mine, v_theirs = card_mine.get("version"), card_theirs.get("version")
            note = (
                "chỉ khác host"
                if v_mine == v_theirs
                else f"chỉ khác host và agentVersion {v_theirs} -> {v_mine}"
            )
            host = urlparse(args.so_sanh).netloc
            return f"khai báo, khoá trùng card của {host} ({note})"

        bang.run("SO-SANH", "card giống bản BE đang dùng qua gateway", so_sanh)


# ---------- mức 2: ra-ngoai ----------
def reach(url: str) -> str:
    """Kết nối HTTPS tới được (mã HTTP bất kỳ đều là thông)."""
    import httpx

    t0 = time.monotonic()
    r = httpx.get(url, timeout=TIMEOUT_S, follow_redirects=False)
    return f"HTTP {r.status_code}, {round((time.monotonic() - t0) * 1000)} ms"


def tool_version(argv: list[str]) -> Callable[[], str]:
    """Kiểm một công cụ dòng lệnh chạy được; trả dòng phiên bản."""

    def check() -> str:
        if shutil.which(argv[0]) is None:
            raise FileNotFoundError(f"không có {argv[0]} trên PATH")
        out = subprocess.run(
            argv, capture_output=True, text=True, timeout=60, check=True
        )
        return (out.stdout or out.stderr).strip().splitlines()[0][:80]

    return check


def mount_type(path: Path) -> str:
    """Loại hệ tệp chứa `path` (đọc /proc/mounts; máy không có thì 'không rõ')."""
    mounts = Path("/proc/mounts")
    if not mounts.is_file():
        return "không rõ"
    best, kind = "", "không rõ"
    target = str(path.resolve())
    for line in mounts.read_text().splitlines():
        parts = line.split()
        if len(parts) >= 3 and (
            target == parts[1] or target.startswith(parts[1].rstrip("/") + "/")
        ):
            if len(parts[1]) > len(best):
                best, kind = parts[1], parts[2]
    return kind


def ra_ngoai(args: argparse.Namespace, bang: Bang) -> None:
    """Môi trường của Pod và các đường agent gọi ra."""

    mode = os.environ.get("A2A_LLM_MODE") or "direct"

    def env() -> str:
        # direct: API key đến trong từng lệnh của BE, Pod không cần ANTHROPIC_API_KEY
        need = ["PUBLIC_URL", "A2A_API_KEY"]
        if mode == "agent":
            need.append("ANTHROPIC_API_KEY")
        missing = [k for k in need if not os.environ.get(k)]
        if missing:
            raise AssertionError(f"thiếu {missing}")
        if len(os.environ["A2A_API_KEY"]) < 32:
            raise AssertionError("A2A_API_KEY ngắn hơn 32 ký tự")
        pem = Path(
            os.environ.get("A2A_PRIVATE_KEY_FILE") or "/run/secrets/a2a/agent-llm.pem"
        )
        if not pem.is_file() or b"PRIVATE KEY" not in pem.read_bytes():
            raise AssertionError(f"không đọc được khoá RSA ở {pem}")
        return f"llm: {mode}, PUBLIC_URL={os.environ['PUBLIC_URL']}"

    bang.run("ENV", "biến môi trường và khoá RSA của agent", env)
    tools = [["claude", "--version"], ["git", "--version"]]
    if args.skill == "doi-soat-yeu-cau" or shutil.which("graphify"):
        tools.append(["graphify", "--version"])
    for argv in tools:
        bang.run(f"TOOL-{argv[0]}", f"{argv[0]} chạy được", tool_version(argv))
    targets = [("api.anthropic.com", "https://api.anthropic.com")]
    targets += [(urlparse(u).netloc or u, u) for u in args.be or []]
    targets += [(urlparse(u).netloc or u, u) for u in args.git or []]
    for name, url in targets:
        bang.run(f"NET-{name}", f"gọi ra được {url}", functools.partial(reach, url))
    if args.goi_ai:
        bang.run(
            "AI",
            "Claude CLI gọi được AI bằng ANTHROPIC_API_KEY (1 lời gọi rất ngắn)",
            goi_ai,
        )
    # doi-soat clone kho vào work_dir (agents/doi-soat-yeu-cau.yaml: ${WORK_DIR:-/work})
    default_work = "/work" if args.skill == "doi-soat-yeu-cau" else None
    work = args.work or os.environ.get("WORK_DIR") or default_work
    if work:

        def workspace() -> str:
            path = Path(work)
            path.mkdir(parents=True, exist_ok=True)
            probe = path / ".kiem-tra-ghi"
            probe.write_text("ok")
            probe.unlink()
            kind = mount_type(path)
            if kind in RAM_FS:
                raise AssertionError(f"{path} nằm trên {kind} (RAM)")
            free = shutil.disk_usage(path).free / (1 << 30)
            need_gb = float(args.min_free_gb or os.environ.get("MIN_FREE_GB") or 0)
            if free < need_gb:
                raise AssertionError(f"còn {free:.1f} GB < {need_gb:g} GB")
            return f"{path} ({kind}), trống {free:.1f} GB"

        bang.run("WORK", "không gian tạm trên ổ đĩa, ghi được, đủ trống", workspace)


def goi_ai() -> str:
    """Một lời gọi `claude -p` rất ngắn, cô lập như agent gọi ở chế độ direct.

    Khoá: ANTHROPIC_API_KEY đặt riêng cho lệnh kiểm này (direct: Pod không giữ khoá,
    truyền tạm bằng `kubectl exec ... env ANTHROPIC_API_KEY=... python ...`). Tiến trình
    `claude` chỉ nhận PATH, HOME và khoá đó, như ClaudeCliChatModel của lượt direct.
    """
    secret = os.environ.get("ANTHROPIC_API_KEY") or ""
    if not secret:
        raise AssertionError("cần ANTHROPIC_API_KEY cho lời gọi thử")
    var = (
        "CLAUDE_CODE_OAUTH_TOKEN"
        if secret.startswith("sk-ant-oat")
        else "ANTHROPIC_API_KEY"
    )
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if os.environ.get(k)}
    env[var] = secret
    argv = [
        "claude",
        "-p",
        "Trả lời đúng một từ: OK",
        "--output-format",
        "json",
        "--setting-sources",
        "",
        "--strict-mcp-config",
        "--no-session-persistence",
    ]
    out = subprocess.run(
        argv, capture_output=True, text=True, timeout=120, check=False, env=env
    )
    try:
        doc = json.loads(out.stdout)
    except ValueError:
        raise AssertionError((out.stderr or out.stdout).strip()[:300]) from None
    if doc.get("is_error"):
        raise AssertionError(str(doc.get("result"))[:300])
    return (
        f"trả lời {str(doc.get('result')).strip()[:20]!r}, {doc.get('duration_ms')} ms"
    )


# ---------- mức 3: day-du ----------
def day_du(args: argparse.Namespace, bang: Bang) -> None:
    """Một lượt thật: SendMessage, messageId lặp, GetTask, callback, khe, clone."""
    from nen_tang import NenTangMo

    from skillops.a2a import conformance as conformance_module
    from skillops.a2a.testing import CommandSpec

    keys = tuple(k for k in (args.key, args.key_cu) if k)
    if not keys:
        raise SystemExit("cần --key (X-API-Key BE dùng), hoặc biến A2A_API_KEY")
    code, _ = agent_of(args.url)
    mau = Path(args.mau) if args.mau else HERE / "mau" / code
    spec = goc = CommandSpec.load(mau / "lenh.yaml")
    if args.khong_ai:
        # lượt A2 không gọi AI (tuỳ chọn boolean của card, vd khong-llm): không cần khoá
        options = {**spec.options, args.khong_ai: True}
        spec = dataclasses.replace(spec, options=options)
    elif args.llm == "direct":
        # như BE: khoá AI của lượt đóng phong bì bằng khoá công khai trong card, gửi
        # trong directLlm.credential; agent mở bằng agent-llm.pem, `claude -p` chỉ
        # nhận khoá này
        secret = os.environ.get("ANTHROPIC_API_KEY") or ""
        if not secret:
            raise SystemExit(
                "llm direct: đặt ANTHROPIC_API_KEY (khoá BE sẽ gửi cho agent) "
                "cho lệnh kiểm"
            )
        llm = {
            "provider": args.provider,
            "model": args.model,
            "api_key": secret,
            "base_url": args.base_url,
        }
        spec = dataclasses.replace(spec, direct_llm=llm)
    conformance_module.WAIT_S = (
        args.timeout
    )  # một lượt thật lâu hơn nhiều so với AI giả
    conf = conformance(args.url, keys, spec)
    conf.client.platform.close()
    platform = NenTangMo(
        port=args.port, advertise=args.advertise or os.environ.get("POD_IP")
    )
    conf.client.platform = platform
    print(
        f"Nền tảng giả (agent gọi về): {platform.base}; "
        f"chờ tối đa {args.timeout}s mỗi lượt",
        flush=True,
    )

    def submit() -> str:
        """A2 như Conformance.submit, giữ lại lượt cho các mục sau (một lượt thật)."""
        need, client = conformance_module.need, conf.client
        params, reply = client.send(client.command())
        need("result" in reply, f"SendMessage lỗi: {reply.get('error')}")
        task_id, state = str(reply["result"]["id"]), reply["result"]["status"]["state"]
        need(state in ("TASK_STATE_SUBMITTED", "TASK_STATE_WORKING"), f"trả {state}")
        again = client.rpc("SendMessage", params)[1]
        need(again["result"]["id"] == task_id, "messageId lặp tạo task mới")
        t0 = time.monotonic()
        run = client.finish(params, task_id)
        doc = platform.read_json(f"{run.command_id}/error.json")
        need(run.state == "COMPLETED", f"lượt kết thúc {run.state}: {doc}")
        setattr(conf, "_good", run)  # Conformance.good dùng lại lượt này cho A3, P3, E2
        return f"COMPLETED sau {round(time.monotonic() - t0)}s"

    def no_key() -> str:
        """B5: lệnh gốc (cần AI) không mang directLlm phải FAILED AGT-004."""
        client = conf.client
        a2_spec, client.spec = client.spec, goc
        try:
            doc = client.failed(client.command(none=True))
        finally:
            client.spec = a2_spec
        got = doc.get("messageCode")
        conformance_module.need(got == "AGT-004", f"nhận {got}, mong AGT-004")
        return "AGT-004 kèm userAction" if doc.get("userAction") else "AGT-004"

    try:
        bang.run("A0", "health", conf.health)
        if args.llm == "direct":
            bang.run("B5", "lệnh không mang API key của BE bị từ chối AGT-004", no_key)
        if not bang.run(
            "A2",
            "SendMessage trả task ngay, messageId lặp trả task cũ, lượt COMPLETED",
            submit,
        ):
            return
        bang.run("A3", "GetTask task đã xong, id lạ -32001", conf.get_task)

        def callbacks() -> str | None:
            """P3 của Conformance; lượt không gọi AI (--khong-ai) thì không có usage.

            Mục usage là kiểm cuối cùng của Conformance.callbacks: tới đó khuôn,
            Bearer, mốc, một final đều đã qua."""
            try:
                conf.callbacks()
            except AssertionError as e:
                if args.khong_ai and "không callback nào mang usage" in str(e):
                    return "khuôn, Bearer, mốc, final đúng; không gọi AI: không usage"
                raise
            return None

        bang.run(
            "P3",
            "callback về BE: đúng khuôn, Bearer của task, đúng một final",
            callbacks,
        )
        bang.run("E2", "result + artifact ghi vào khe trước callback cuối", conf.slots)
        if spec.repositories:

            def git() -> str:
                ok = platform.git_auth_ok()
                if ok is None:
                    raise AssertionError("agent không gọi git tới kho của lệnh")
                if not ok:
                    raise AssertionError("git của agent không gửi PAT của lệnh")
                return "clone bằng cloneUrl + PAT, đúng PAT"

            bang.run("GIT", "agent tự clone kho bằng cloneUrl + PAT", git)
    finally:
        conf.client.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Ba mức kiểm, mỗi mức một lệnh con."""
    ap = argparse.ArgumentParser(
        description="Kiểm agent trong image có thông với BE không"
    )
    sub = ap.add_subparsers(dest="muc", required=True)
    for name in ("nhanh", "day-du"):
        p = sub.add_parser(name)
        p.add_argument(
            "--url", required=True, help="<gốc BE gọi>/<skill>/<agentVersion>"
        )
        p.add_argument(
            "--key",
            default=os.environ.get("A2A_API_KEY"),
            help="X-API-Key (mặc định $A2A_API_KEY)",
        )
        p.add_argument(
            "--key-cu",
            default=os.environ.get("A2A_API_KEY_OLD"),
            help="khoá đang xoay (nếu có)",
        )
    sub.choices["nhanh"].add_argument(
        "--so-sanh", help="URL cùng agent đang chạy qua gateway, để so card"
    )
    p = sub.choices["day-du"]
    p.add_argument("--mau", help="thư mục lệnh mẫu (mặc định mau/<skill>)")
    p.add_argument(
        "--advertise", help="host agent gọi về (mặc định $POD_IP hoặc IP máy này)"
    )
    p.add_argument(
        "--port", type=int, default=int(os.environ.get("KIEM_TRA_PORT", "0"))
    )
    p.add_argument(
        "--timeout", type=int, default=1800, help="giây chờ mỗi lượt (mặc định 1800)"
    )
    p.add_argument(
        "--llm",
        choices=("direct", "agent"),
        default=os.environ.get("A2A_LLM_MODE") or "direct",
        help="direct (mặc định): gửi ANTHROPIC_API_KEY trong directLlm như BE",
    )
    p.add_argument(
        "--provider",
        choices=("claude_cli", "anthropic_api"),
        default="claude_cli",
        help="providerType BE chọn (mặc định claude_cli: agent chạy claude -p)",
    )
    p.add_argument("--model", default="claude-sonnet-5-5", help="model BE chọn")
    p.add_argument(
        "--khong-ai",
        metavar="TUY_CHON",
        help="lượt A2 bật tuỳ chọn boolean này của card (vd khong-llm, sizing-audit), "
        "không gửi directLlm: trọn một lượt không gọi AI, không cần ANTHROPIC_API_KEY; "
        "B5 vẫn kiểm bằng lệnh gốc",
    )
    p.add_argument(
        "--base-url",
        default="https://api.anthropic.com",
        help="baseUrl của directLlm (anthropic_api); test dùng nhà cung cấp giả",
    )
    p = sub.add_parser("ra-ngoai")
    p.add_argument("--skill", default=os.environ.get("AGENT_SKILL"))
    p.add_argument("--be", action="append", help="URL BE (tải tệp, callback); lặp được")
    p.add_argument(
        "--git", action="append", help="URL git host (doi-soat clone); lặp được"
    )
    p.add_argument("--goi-ai", action="store_true", help="thêm một lời gọi AI rất ngắn")
    p.add_argument("--work", help="không gian tạm (mặc định $WORK_DIR)")
    p.add_argument("--min-free-gb", type=float, default=None)
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Chạy mức được chọn, in bảng, trả mã thoát."""
    args = parse_args(argv)
    bang = Bang()
    {"nhanh": nhanh, "ra-ngoai": ra_ngoai, "day-du": day_du}[args.muc](args, bang)
    return bang.summary()


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
    sys.exit(main())
