"""CLI của skillops: eval local -> register -> eval -> promote -> serve.

    skillops eval     --skill skills/v3/phan-loai-van-ban   # dev: chấm thư mục local
    skillops register --skill skills/v3/phan-loai-van-ban   # in version (draft)
    skillops eval     --version <n>                         # pull rồi chấm
    skillops promote  --version <n>                         # exit 1 nếu không lên alias
    skillops all      --skill skills/v3/phan-loai-van-ban   # register + eval + promote
    skillops serve    [--host 0.0.0.0] [--port 8000]        # API (lớp trong api.class)

--config (đặt trước tên lệnh) mặc định: biến SKILLOPS_CONFIG, không có thì
./skillops.yaml. `python -m skillops` tương đương. Đường dẫn --skill tương đối
tính theo thư mục hiện tại.
Log ra stderr; stdout chỉ in kết quả của lệnh (số version với register, run_id với eval)
để script/CI lấy được: V=$(skillops register --skill ...).
Mã thoát: 0 thành công, 1 không lên alias, 2 lỗi.
"""

import argparse
import os
import sys
from pathlib import Path
from typing import ClassVar

import yaml
from mlflow.exceptions import MlflowException

from skillops.config import DEFAULT_CONFIG_FILE, ConfigLoader, SkillOpsConfig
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
    def _build_parser() -> argparse.ArgumentParser:
        """Parser của các lệnh register / all / eval / promote / serve."""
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
        serve = sub.add_parser("serve", help="chạy API (lớp trong api.class)")
        serve.add_argument("--host", default=None)
        serve.add_argument("--port", type=int, default=None)
        return ap
