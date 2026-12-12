"""CLI của skillops.

Phát triển skill (người viết skill):

    skillops eval     --skill skills/v3/phan-loai-van-ban   # chấm thư mục local
    skillops register --skill skills/v3/phan-loai-van-ban   # in version (draft)
    skillops eval     --version <n>                         # pull rồi chấm

Ship lên prod (người deploy / CI):

    skillops promote  --version <n>          # exit 1 nếu không lên alias
    skillops all      --skill <dir>          # register + eval + promote
    skillops gateway                         # điểm vào cố định cho client
    skillops deploy   [--version <n>] [--strategy bluegreen|canary]
    skillops status | rollback | undeploy    # in JSON ra stdout
    skillops serve    [--host 0.0.0.0] [--port 8000]   # 1 tiến trình, theo alias

--config (đặt trước tên lệnh) mặc định: biến SKILLOPS_CONFIG, không có thì
./skillops.yaml. `python -m skillops` tương đương. Đường dẫn --skill tương đối
tính theo thư mục hiện tại.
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
    RolloutStrategy,
    SkillOpsConfig,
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
    DEPLOY_COMMANDS: ClassVar[tuple[str, ...]] = (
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
        """Nạp config, cấu hình log, chạy lệnh; lỗi -> log + exit 2."""
        args = self.parser.parse_args(argv)
        try:
            cfg = ConfigLoader().load(args.config)
        except self.ERRORS:
            LogManager().setup()
            log.exception(
                "pipeline.config.invalid", "Không nạp được config", config=args.config
            )
            sys.exit(2)
        LogManager().setup(cfg.log.level, cfg.log.format)
        config_path = str(Path(args.config).resolve())
        log.info(
            "pipeline.start",
            "",
            command=args.cmd,
            config=config_path,
            **cfg.as_log_fields(),
        )
        try:
            code = self.dispatch(cfg, args)
        except self.ERRORS:
            log.exception("pipeline.failed", "Lệnh thất bại", command=args.cmd)
            sys.exit(2)
        if code:
            sys.exit(code)

    def dispatch(self, cfg: SkillOpsConfig, args: argparse.Namespace) -> int:
        """Chạy một lệnh; trả về mã thoát (stdout chỉ in kết quả của lệnh)."""
        if args.cmd == "serve":
            self.serve(cfg, args.host, args.port)
            return 0
        if args.cmd == "gateway":
            self.gateway(cfg, args.host, args.port)
            return 0
        if args.cmd in self.DEPLOY_COMMANDS:
            return self.deploy_command(cfg, args)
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
    def serve(cfg: SkillOpsConfig, host: str | None, port: int | None) -> None:
        """Dựng app qua SkillAPIFactory (lớp kế thừa SkillAPI) rồi chạy uvicorn."""
        import uvicorn

        from skillops.api import SkillAPIFactory

        app = SkillAPIFactory().create_app(cfg)
        # log_config=None: uvicorn dùng chung cấu hình log; access log do middleware ghi
        uvicorn.run(
            app,
            host=host or cfg.api.host,
            port=port or cfg.api.port,
            log_config=None,
            access_log=False,
        )

    @staticmethod
    def deploy_command(cfg: SkillOpsConfig, args: argparse.Namespace) -> int:
        """deploy / rollback / status / undeploy: in JSON, 0 ok, 1 không đạt / khóa."""
        from skillops.deploy.deployer import Deployer, RolloutError
        from skillops.deploy.state import RolloutLocked

        deployer = Deployer(cfg)
        out: dict
        code = 0
        try:
            if args.cmd == "status":
                out = deployer.status()
            elif args.cmd == "undeploy":
                out = {"stopped": deployer.undeploy_all()}
            elif args.cmd == "deploy":
                res = deployer.deploy(args.version, args.strategy)
                out, code = res.as_dict(), 0 if res.ok else 1
            else:
                res = deployer.rollback(args.strategy)
                out, code = res.as_dict(), 0 if res.ok else 1
        except (RolloutError, RolloutLocked) as e:
            log.error(f"{args.cmd}.refused", str(e))
            out, code = {"ok": False, "message": str(e)}, 1
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return code

    @staticmethod
    def gateway(cfg: SkillOpsConfig, host: str | None, port: int | None) -> None:
        """Chạy gateway (GatewayApp) bằng uvicorn."""
        import uvicorn

        from skillops.deploy.gateway import GatewayApp

        app = GatewayApp(cfg).build()
        uvicorn.run(
            app,
            host=host or cfg.deploy.gateway_host,
            port=port or cfg.deploy.gateway_port,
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
            default=os.getenv("SKILLOPS_CONFIG", DEFAULT_CONFIG_FILE),
            help="file YAML cấu hình (mặc định: $SKILLOPS_CONFIG hoặc ./skillops.yaml)",
        )
        sub = ap.add_subparsers(dest="cmd", required=True)
        register = sub.add_parser("register", help="đăng ký thư mục skill (draft)")
        register.add_argument("--skill", required=True)
        run_all = sub.add_parser("all", help="register + eval + promote")
        run_all.add_argument("--skill", required=True)
        evaluate = sub.add_parser(
            "eval", help="chấm skill trên goldset, ghi run MLflow"
        )
        group = evaluate.add_mutually_exclusive_group(required=True)
        group.add_argument("--skill", help="thư mục skill trên máy (luồng dev)")
        group.add_argument("--version", type=int, help="version trong Skill Registry")
        promote = sub.add_parser("promote", help="đưa version lên alias nếu đạt gate")
        promote.add_argument("--version", type=int, required=True)
        serve = sub.add_parser(
            "serve", help="chạy API một tiến trình (lớp trong api.class)"
        )
        serve.add_argument("--host", default=None)
        serve.add_argument("--port", type=int, default=None)
        SkillOpsCLI._add_deploy_parsers(sub)
        return ap

    @staticmethod
    def _add_deploy_parsers(sub: Any) -> None:
        """Parser của gateway / deploy / rollback / status / undeploy."""
        strategies = [s.value for s in RolloutStrategy]
        gateway = sub.add_parser("gateway", help="chạy gateway (điểm vào cho client)")
        gateway.add_argument(
            "--host", default=None, help="mặc định deploy.gateway_host"
        )
        gateway.add_argument(
            "--port", type=int, default=None, help="mặc định deploy.gateway_port"
        )
        deploy = sub.add_parser(
            "deploy", help="dựng API mới, kiểm tra, chuyển traffic, tắt bản cũ"
        )
        deploy.add_argument(
            "--version", type=int, help="mặc định: version đang mang alias"
        )
        deploy.add_argument(
            "--strategy", choices=strategies, help="mặc định deploy.strategy"
        )
        rollback = sub.add_parser("rollback", help="dựng lại version phục vụ trước đó")
        rollback.add_argument("--strategy", choices=strategies)
        sub.add_parser("status", help="trạng thái service (JSON)")
        sub.add_parser("undeploy", help="tắt mọi API đã deploy")
