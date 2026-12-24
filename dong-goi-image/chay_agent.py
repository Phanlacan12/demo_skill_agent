"""Chạy một agent A2A từ bundle trong image: không MLflow, không gateway, không Redis.

Bundle do xuat_skill.py kéo từ MLflow (bản @prod đã qua gate) lúc build image:

    <bundle>/bundle.json   số version, digest, tag (agent đã eval) của bản trong MLflow
    <bundle>/skill/        thư mục skill

App dựng đúng như tiến trình `skillops serve` sau gateway (DeploymentApp +
SkillService),
chỉ thay nguồn skill: BundleRegistry đọc bundle thay cho SkillRegistry (MLflow). Card,
mã
lỗi, xác thực X-API-Key, chạy lượt là code của skillops, nên BE thấy cùng một agent.

    python chay_agent.py [--project agents/<skill>.yaml] [--skill <tên>] [--bundle
    build/<skill>]

Mặc định lấy từ biến môi trường AGENT_PROJECT, AGENT_SKILL, AGENT_BUNDLE (Dockerfile đặt
sẵn).
PUBLIC_URL bắt buộc (gốc URL BE gọi, vd https://agents.vnpt.vn): card trỏ
<PUBLIC_URL>/<skill>/<agentVersion>/a2a.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

BUNDLE_FILE = "bundle.json"
SKILL_DIR = "skill"
# cache của người viết skill (eval): giữ nguyên văn tài liệu khách hàng trên đĩa, trả
# lại câu
# trả lời cũ; agent phục vụ BE gọi AI thật mỗi lượt và không lưu tài liệu
CACHE_OPTIONS = ("cache_dir", "pipeline_cache_dir")


class BundleRegistry:
    """Registry đọc bundle, cùng giao diện SkillService dùng (uri, get, pull...)."""

    def __init__(self, bundle_dir: str | Path, skill: Any) -> None:
        """skill: SkillConfig (tên + alias) của project; tên phải khớp bundle."""
        self.dir = Path(bundle_dir)
        self.meta = json.loads((self.dir / BUNDLE_FILE).read_text(encoding="utf-8"))
        self.skill = skill
        self.name = skill.name
        self.tracking_uri = f"bundle:{self.dir}"
        if self.meta.get("name") != self.name:
            raise RuntimeError(
                f"bundle {self.dir} là skill {self.meta.get('name')!r}, "
                f"project cần {self.name!r}"
            )
        if not (self.dir / SKILL_DIR).is_dir():
            raise RuntimeError(f"bundle {self.dir} thiếu thư mục {SKILL_DIR}/")

    @property
    def version(self) -> int:
        """Số version trong MLflow của bản đã đóng."""
        return int(self.meta["version"])

    def uri(self, ref: str | int | None = None) -> str:
        """skills:/<tên>/<version> như SkillRegistry (ghi vào /health, log)."""
        return str(self.skill.uri(ref))

    def _record(self) -> SimpleNamespace:
        """Bản ghi kiểu SkillVersion của MLflow; bỏ các tuỳ chọn cache của agent."""
        from skillops.config import AGENT_TAG

        tags = dict(self.meta.get("tags") or {})
        if tags.get(AGENT_TAG):
            agent = json.loads(tags[AGENT_TAG])
            options = agent.get("options") or {}
            agent["options"] = {
                k: v for k, v in options.items() if k not in CACHE_OPTIONS
            }
            tags[AGENT_TAG] = json.dumps(agent, ensure_ascii=False)
        return SimpleNamespace(
            version=self.version,
            digest=self.meta.get("digest") or "",
            tags=tags,
            status="active",
        )

    def get(self, version: int) -> SimpleNamespace:
        """Version theo số: chỉ có đúng bản đã đóng trong image."""
        if int(version) != self.version:
            raise LookupError(
                f"image chỉ chứa {self.uri(self.version)}, không có version {version}"
            )
        return self._record()

    def get_by_alias(self, alias: str | None = None) -> SimpleNamespace | None:
        """Bản đã đóng (mang alias của project lúc xuất)."""
        return self._record() if alias in (None, self.skill.alias) else None

    def pull(self, version: int) -> Path:
        """Thư mục skill trong bundle (không tải gì)."""
        self.get(version)
        return self.dir / SKILL_DIR


def clear_workspace(cfg: Any) -> None:
    """Xoá thư mục tạm của lượt trước (Pod khởi động lại giữa lượt).

    Mỗi container chỉ một tiến trình agent, nên mọi thứ dưới
    work_dir/skillops-work/<skill>
    là rác của lần chạy trước (pid trong container lặp lại nên không dựa được vào pid).
    """
    a2a = cfg.a2a
    if not a2a.uses_workspace or not a2a.work_dir:
        return
    from skillops.a2a.workspace import SAFE

    base = cfg.resolve(a2a.work_dir) / "skillops-work" / SAFE.sub("_", cfg.skill.name)
    shutil.rmtree(base, ignore_errors=True)


def build_app(project_file: str | Path, skill: str, bundle: str | Path) -> Any:
    """App FastAPI: DeploymentApp + SkillService đọc bundle (ghim đúng version đó)."""
    from skillops.a2a.factory import DeploymentApp
    from skillops.deploy.project import ProjectLoader
    from skillops.deploy.runtime import DeployRuntime
    from skillops.service import SkillService
    from skillops.utils import LogManager

    project = ProjectLoader().load(project_file, env_file=False)
    cfg = project.serve_config(skill)
    LogManager().setup(cfg.log.level, cfg.log.format)
    registry = BundleRegistry(bundle, cfg.skill)
    digest = (registry.meta.get("digest") or "")[:6]
    runtime = DeployRuntime(
        pin_version=registry.version,
        deployment_id=os.environ.get("DEPLOYMENT_ID")
        or f"image-v{registry.version}-{digest}",
    )
    clear_workspace(cfg)
    app = DeploymentApp(cfg, SkillService(cfg, registry, runtime)).build()
    # BE gọi <PUBLIC_URL>/<code>/<version>/...: agent nhận cả dạng có tiền tố (mở
    # thẳng bằng NodePort) lẫn dạng gốc / (sau Ingress rewrite, probe /health)
    a2a = cfg.a2a
    return StripPrefix(app, f"/{a2a.agent_code}/{a2a.agent_version}")


class StripPrefix:
    """ASGI: bỏ tiền tố `/<code>/<version>` khỏi đường dẫn rồi chuyển cho app agent."""

    def __init__(self, app: Any, prefix: str) -> None:
        """prefix: `/<agentCode>/<agentVersion>` (không có / ở cuối)."""
        self.app = app
        self.prefix = prefix.rstrip("/")

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        """Một request (lifespan đi thẳng)."""
        path = scope.get("path") or ""
        if scope["type"] == "http" and (
            path == self.prefix or path.startswith(self.prefix + "/")
        ):
            rest = path[len(self.prefix) :] or "/"
            scope = {**scope, "path": rest, "raw_path": rest.encode()}
        await self.app(scope, receive, send)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Tham số dòng lệnh; mặc định từ biến môi trường của image."""
    ap = argparse.ArgumentParser(description="Chạy agent A2A từ bundle (không MLflow)")
    ap.add_argument("--project", default=os.environ.get("AGENT_PROJECT"))
    ap.add_argument("--skill", default=os.environ.get("AGENT_SKILL"))
    ap.add_argument("--bundle", default=os.environ.get("AGENT_BUNDLE"))
    ap.add_argument("--host", default=os.environ.get("AGENT_HOST", "0.0.0.0"))
    ap.add_argument(
        "--port", type=int, default=int(os.environ.get("AGENT_PORT", "8080"))
    )
    args = ap.parse_args(argv)
    missing = [k for k in ("project", "skill", "bundle") if not getattr(args, k)]
    if missing:
        ap.error(f"thiếu {', '.join('--' + k for k in missing)} (hoặc biến AGENT_*)")
    return args


def main(argv: list[str] | None = None) -> int:
    """Kiểm biến bắt buộc rồi chạy uvicorn."""
    args = parse_args(argv)
    if not os.environ.get("PUBLIC_URL"):
        print(
            "Thiếu PUBLIC_URL: gốc địa chỉ BE gọi (vd https://agents.vnpt.vn). "
            f"Card trỏ <PUBLIC_URL>/{args.skill}/<agentVersion>/a2a; "
            "sai thì BE không gọi được agent.",
            file=sys.stderr,
        )
        return 2
    import uvicorn

    app = build_app(args.project, args.skill, args.bundle)
    uvicorn.run(app, host=args.host, port=args.port, log_config=None, access_log=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
