"""CLI của skillops: hai vai trò, mỗi vai một loại config.

Người phát triển skill, --config (skillops.yaml: kho, agent, eval):

    skillops eval     --skill skills/v3/phan-loai-van-ban   # eval thư mục local
    skillops register --skill skills/v3/phan-loai-van-ban   # in version (draft)
    skillops eval     --version <n>                         # eval chính thức
    skillops promote  --version <n>          # đạt gate -> alias; exit 1 nếu không
    skillops all      --skill <dir>          # register + eval + promote
    skillops serve    [--port 8000]          # thử nhanh qua API gốc, theo alias

Người deploy, --project (file project: MLflow, Redis, gateway, đóng gói API):

    skillops --project P gateway                         # gateway của project
    skillops --project P deploy --skill <tên> [--version <n>] [--strategy ...]
    skillops --project P rollback --skill <tên>
    skillops --project P status | undeploy [--skill <tên>]   # bỏ trống: cả project
    skillops --project P serve --skill <tên>   # một tiến trình, API của project

Bàn giao giữa hai vai trò chỉ là tên skill + version trong MLflow.
--config mặc định: biến SKILLOPS_CONFIG, không có thì ./skillops.yaml.
--project mặc định: biến SKILLOPS_PROJECT, không có thì ./project.yaml.
Cả hai đặt trước tên lệnh. `python -m skillops` tương đương. Với lệnh của người
phát triển, --skill là thư mục skill (tương đối theo thư mục hiện tại); với lệnh
của người deploy, --skill là tên skill trong Skill Registry.
Log ra stderr; stdout chỉ in kết quả của lệnh (số version với register, run_id với
eval, JSON với deploy / rollback / status / undeploy) để script/CI lấy được:
V=$(skillops register --skill ...).
Mã thoát: 0 thành công, 1 không lên alias / bản mới không đạt / đang bị khóa, 2 lỗi.
"""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, ClassVar

import yaml
from mlflow.exceptions import MlflowException

from skillops.config import (
    DEFAULT_CONFIG_FILE,
    ConfigLoader,
    ServeConfig,
    SkillOpsConfig,
)
from skillops.deploy.project import (
    DEFAULT_PROJECT_FILE,
    ProjectConfig,
    ProjectLoader,
    RolloutStrategy,
)
from skillops.utils import LogManager, Singleton

log = LogManager().get_logger("skillops.cli")


class SkillOpsCLI(metaclass=Singleton):
    """Singleton: parser và các lệnh của CLI `skillops`."""

    # lỗi được báo bằng log + mã thoát 2 (không in traceback thô của Python)
    ERRORS: ClassVar[tuple[type[Exception], ...]] = (
        AttributeError,
        ImportError,
        LookupError,
        MlflowException,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
        yaml.YAMLError,
    )
    # lệnh của người deploy: chỉ cần config của project
    PROJECT_COMMANDS: ClassVar[tuple[str, ...]] = (
        "gateway",
        "deploy",
        "rollback",
        "status",
        "undeploy",
    )

    def __init__(self) -> None:
        """Dựng parser một lần."""
        self.parser = self._build_parser()

    @staticmethod
    def main(argv: list[str] | None = None) -> None:
        """Điểm vào của lệnh `skillops` (console_scripts) và `python -m skillops`."""
        SkillOpsCLI().run(argv)

    def run(self, argv: list[str] | None = None) -> None:
        """Nạp config của skill hoặc của project, cấu hình log, chạy lệnh.

        Lỗi -> log + exit 2.
        """
        args = self.parser.parse_args(argv)
        try:
            project, cfg = self.load_configs(args)
        except self.ERRORS:
            LogManager().setup()
            log.exception(
                "pipeline.config.invalid",
                "Không nạp được config",
                config=args.config,
                project=args.project,
            )
            sys.exit(2)
        part: ProjectConfig | SkillOpsConfig | None = project or cfg
        if part is not None:
            LogManager().setup(part.log.level, part.log.format)
            log.info("pipeline.start", "", command=args.cmd, **part.as_log_fields())
        try:
            if project is not None:
                code = self.project_command(project, args)
            elif cfg is not None:
                code = self.dispatch(cfg, args)
            else:
                raise RuntimeError(f"Lệnh {args.cmd} không có config")
        except self.ERRORS:
            log.exception("pipeline.failed", "Lệnh thất bại", command=args.cmd)
            sys.exit(2)
        if code:
            sys.exit(code)

    def load_configs(
        self, args: argparse.Namespace
    ) -> tuple[ProjectConfig | None, SkillOpsConfig | None]:
        """(config của project, config của skill): lệnh chỉ cần một trong hai.

        Lệnh của người deploy (và `serve --skill <tên>`): project. Còn lại: skill.
        """
        if args.cmd in self.PROJECT_COMMANDS or self.serves_project(args):
            return ProjectLoader().load(args.project), None
        return None, ConfigLoader().load(args.config)

    @staticmethod
    def serves_project(args: argparse.Namespace) -> bool:
        """`serve --skill <tên>`: phục vụ skill theo cách đóng gói của project."""
        return args.cmd == "serve" and bool(args.skill)

    def dispatch(self, cfg: SkillOpsConfig, args: argparse.Namespace) -> int:
        """Chạy một lệnh chỉ cần config của skill; trả về mã thoát."""
        if args.cmd == "serve":
            self.serve(cfg.serving(), args.host, args.port)
            return 0
        from skillops.pipeline import SkillOps

        ops = SkillOps(cfg)
        if args.cmd == "register":
            print(ops.register(self.skill_path(args.skill)))
        elif args.cmd == "eval" and args.skill:
            print(ops.eval_local(self.skill_path(args.skill)))
        elif args.cmd == "eval":
            print(ops.eval_version(args.version))
        elif args.cmd == "promote":
            return 0 if ops.promote(args.version) else 1
        elif args.cmd == "all":
            return 0 if ops.run_all(self.skill_path(args.skill)) else 1
        return 0

    @staticmethod
    def skill_path(arg: str) -> Path:
        """--skill tương đối tính theo thư mục hiện tại."""
        return Path(arg).resolve()

    @staticmethod
    def serve(cfg: ServeConfig, host: str | None, port: int | None) -> None:
        """Dựng app agent A2A (DeploymentAppFactory) rồi chạy uvicorn."""
        import uvicorn

        from skillops.a2a.factory import DeploymentAppFactory

        app = DeploymentAppFactory().create_app(cfg)
        # log_config=None: uvicorn dùng chung cấu hình log; access log do middleware ghi
        uvicorn.run(
            app,
            host=host or cfg.api.host,
            port=port or cfg.api.port,
            log_config=None,
            access_log=False,
        )

    def project_command(self, project: ProjectConfig, args: argparse.Namespace) -> int:
        """gateway / serve / deploy / rollback / status / undeploy của một project.

        In JSON; mã thoát 0 ok, 1 không đạt / đang khóa.
        """
        if args.cmd == "gateway":
            self.gateway(project, args.host, args.port)
            return 0
        if args.cmd == "serve":
            self.serve(project.serve_config(args.skill), args.host, args.port)
            return 0
        from skillops.deploy.deployer import Deployer, RolloutError
        from skillops.deploy.state import RolloutLocked

        deployer = Deployer(project)
        out: dict[str, Any]
        code = 0
        try:
            if args.cmd == "status":
                out = deployer.status(args.skill)
            elif args.cmd == "undeploy":
                out = {
                    "project": project.project,
                    "stopped": deployer.undeploy(args.skill),
                }
            elif args.cmd == "deploy":
                res = deployer.deploy(args.skill, args.version, args.strategy)
                out, code = res.as_dict(), 0 if res.ok else 1
            else:
                res = deployer.rollback(args.skill, args.strategy)
                out, code = res.as_dict(), 0 if res.ok else 1
        except (RolloutError, RolloutLocked) as e:
            log.error(f"{args.cmd}.refused", str(e))
            out, code = {"ok": False, "message": str(e)}, 1
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return code

    @staticmethod
    def gateway(project: ProjectConfig, host: str | None, port: int | None) -> None:
        """Chạy gateway (GatewayApp) của project bằng uvicorn."""
        import uvicorn

        from skillops.deploy.gateway import GatewayApp

        app = GatewayApp(project).build()
        uvicorn.run(
            app,
            host=host or project.gateway.host,
            port=port or project.gateway.port,
            log_config=None,
            access_log=False,
        )

    @staticmethod
    def _build_parser() -> argparse.ArgumentParser:
        """Parser của các lệnh phát triển skill và ship lên prod."""
        ap = argparse.ArgumentParser(
            prog="skillops", description="Quản lý phiên bản skill của agent trên MLflow"
        )
        ap.add_argument(
            "--config",
            default=os.getenv("SKILLOPS_CONFIG"),
            help="config của skill, người phát triển (mặc định: $SKILLOPS_CONFIG "
            f"hoặc ./{DEFAULT_CONFIG_FILE})",
        )
        ap.add_argument(
            "--project",
            default=os.getenv("SKILLOPS_PROJECT"),
            help="config của project, người deploy (mặc định: $SKILLOPS_PROJECT "
            f"hoặc ./{DEFAULT_PROJECT_FILE})",
        )
        sub = ap.add_subparsers(dest="cmd", required=True)
        register = sub.add_parser("register", help="đăng ký thư mục skill (draft)")
        register.add_argument("--skill", required=True)
        run_all = sub.add_parser("all", help="register + eval + promote")
        run_all.add_argument("--skill", required=True)
        evaluate = sub.add_parser("eval", help="eval skill trên goldset (run MLflow)")
        group = evaluate.add_mutually_exclusive_group(required=True)
        group.add_argument("--skill", help="thư mục skill trên máy (luồng dev)")
        group.add_argument("--version", type=int, help="version trong Skill Registry")
        promote = sub.add_parser("promote", help="đưa version lên alias nếu đạt gate")
        promote.add_argument("--version", type=int, required=True)
        serve = sub.add_parser(
            "serve",
            help="chạy agent A2A một tiến trình: --config (thử) hoặc --project "
            "+ --skill (tiến trình của project)",
        )
        serve.add_argument("--skill", help="tên skill trong project (người deploy)")
        serve.add_argument("--host", default=None)
        serve.add_argument("--port", type=int, default=None)
        SkillOpsCLI._add_deploy_parsers(sub)
        return ap

    @staticmethod
    def _add_deploy_parsers(sub: Any) -> None:
        """Parser của luồng ship: gateway / deploy / rollback / status / undeploy."""
        strategies = [s.value for s in RolloutStrategy]
        gateway = sub.add_parser("gateway", help="chạy gateway riêng của project")
        gateway.add_argument("--host", default=None, help="mặc định gateway.host")
        gateway.add_argument(
            "--port", type=int, default=None, help="mặc định gateway.port"
        )
        deploy = sub.add_parser(
            "deploy",
            help="deploy skill vào project: dựng API mới, kiểm tra, chuyển traffic",
        )
        deploy.add_argument(
            "--version", type=int, help="mặc định: version đang mang alias"
        )
        deploy.add_argument(
            "--strategy", choices=strategies, help="mặc định rollout.strategy"
        )
        deploy.add_argument("--skill", required=True, help="tên skill")
        rollback = sub.add_parser("rollback", help="dựng lại version phục vụ trước đó")
        rollback.add_argument("--skill", required=True, help="tên skill")
        rollback.add_argument("--strategy", choices=strategies)
        status = sub.add_parser("status", help="trạng thái project / skill (JSON)")
        status.add_argument("--skill", help="tên skill (bỏ trống: cả project)")
        undeploy = sub.add_parser("undeploy", help="tắt API và gỡ skill khỏi project")
        undeploy.add_argument("--skill", help="tên skill (bỏ trống: cả project)")
