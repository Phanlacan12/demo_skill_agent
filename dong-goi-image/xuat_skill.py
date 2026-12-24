"""Kéo bản skill đã qua gate từ MLflow thành bundle để đóng vào image (máy dev).

    python dong-goi-image/xuat_skill.py doi-soat-yeu-cau            # bản @prod
    python dong-goi-image/xuat_skill.py doi-soat-yeu-cau --version 15

Ghi dong-goi-image/build/<skill>/{skill/, bundle.json} và in JSON tóm tắt (build.sh
đọc).
Chỉ ĐỌC MLflow (MLFLOW_TRACKING_URI, mặc định http://localhost:5001), không đổi gì trong
kho.
Từ chối bản chưa eval chính thức (thiếu tag agent), như SkillService khi deploy.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


def card_identity(skill_dir: Path) -> tuple[str, str]:
    """(agentCode, agentVersion) trong a2a/agent-card.yaml của skill (có thể trống)."""
    from skillops.a2a.card import EXT, load_declaration

    decl = load_declaration(skill_dir) or {}
    for ext in (decl.get("capabilities") or {}).get("extensions") or []:
        if ext.get("uri") == EXT:
            params = ext.get("params") or {}
            return str(params.get("agentCode") or ""), str(
                params.get("agentVersion") or ""
            )
    return "", ""


def export(
    skill: str,
    version: int | None,
    out: Path,
    project_file: Path,
    registry: Any = None,
) -> dict[str, Any]:
    """Xuất một version (None: alias của project) ra `out`; trả nội dung bundle.json.

    registry: bản giả khi test (mặc định SkillRegistry của skillops, đọc MLflow).
    """
    from skillops.config import AGENT_TAG
    from skillops.deploy.project import ProjectLoader

    project = ProjectLoader().load(project_file, env_file=False)
    cfg = project.serve_config(skill)
    if registry is None:
        from skillops.registry import SkillRegistry

        registry = SkillRegistry(cfg)
    sv = registry.get(version) if version is not None else registry.get_by_alias()
    if sv is None:
        raise SystemExit(f"Chưa có version nào mang {cfg.skill.uri()}: promote trước")
    tags = dict(sv.tags or {})
    if not tags.get(AGENT_TAG):
        raise SystemExit(
            f"{cfg.skill.uri(int(sv.version))} chưa eval chính thức "
            f"(thiếu tag {AGENT_TAG}): "
            "không đóng bản chưa qua gate"
        )
    pulled = Path(registry.pull(int(sv.version)))
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    shutil.copytree(
        pulled,
        out / "skill",
        ignore=shutil.ignore_patterns("__pycache__", ".llm_cache"),
    )
    if pulled.parent.name.startswith(
        "skillpull_"
    ):  # thư mục tạm của SkillRegistry.pull
        shutil.rmtree(pulled.parent, ignore_errors=True)
    a2a = cfg.a2a
    code, card_version = card_identity(out / "skill")
    meta = {
        "name": cfg.skill.name,
        "version": int(sv.version),
        "skill_version": tags.get("skill_version"),
        "digest": sv.digest or "",
        "alias": cfg.skill.alias if version is None else None,
        "tags": tags,
        "source_uri": cfg.skill.uri(int(sv.version)),
        "tracking_uri": cfg.mlflow.tracking_uri,
        "agent_code": a2a.agent_code,
        "agent_version": a2a.agent_version,
        "card_agent_version": card_version,
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    (out / "bundle.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    if (code, card_version) != (a2a.agent_code, a2a.agent_version):
        # như khi deploy qua gateway: định danh của file project thắng
        # (AgentCard.compose)
        print(
            f"Chú ý: card của skill ghi {code}@{card_version}, agent công bố "
            f"{a2a.agent_code}@{a2a.agent_version} theo {project_file.name}",
            file=sys.stderr,
        )
    return meta


def main(argv: list[str] | None = None) -> int:
    """Xuất rồi in JSON tóm tắt (một dòng)."""
    ap = argparse.ArgumentParser(
        description="Kéo skill từ MLflow thành bundle cho image"
    )
    ap.add_argument("skill")
    ap.add_argument(
        "--version", type=int, default=None, help="mặc định: bản mang alias (prod)"
    )
    ap.add_argument("--out", type=Path, default=None, help="mặc định build/<skill>")
    ap.add_argument(
        "--project", type=Path, default=None, help="mặc định agents/<skill>.yaml"
    )
    args = ap.parse_args(argv)
    project = args.project or HERE / "agents" / f"{args.skill}.yaml"
    if not project.is_file():
        ap.error(f"không có {project}")
    out = args.out or HERE / "build" / args.skill
    meta = export(args.skill, args.version, out, project)
    summary = {
        k: meta[k] for k in ("name", "version", "digest", "agent_code", "agent_version")
    }
    print(json.dumps({**summary, "out": str(out)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
