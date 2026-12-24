"""Quản lý ngoại lệ của dự án. Mọi thay đổi đều ghi thêm một sự kiện vào history của
ngoại lệ.

    python -m src.waivers.cli add --project ProjectX --criterion SAD-HA-02 \\
        --period 2026-H1 --expires 2027-H1 --reason "Chưa có ngân sách DC2" \\
        --condition "Triển khai DC2 trước 2027-H1" --approved-by "Hội đồng KT"
    python -m src.waivers.cli add --project ProjectX --criterion SAD-SEC-05 \\
        --type not_applicable --period 2026-H1 \\
        --reason "Hệ thống chỉ dùng nội bộ" --approved-by "Hội đồng KT"
    python -m src.waivers.cli extend --project ProjectX --id W-2026H1-001 \\
        --expires 2027-H2 --period 2027-H1 --by ... --note ...
    python -m src.waivers.cli close --project ProjectX --id W-2026H1-001 \\
        --period 2027-H1 --by ... --note "Đã có DC2"
    python -m src.waivers.cli revoke --project ProjectX --id W-2026H1-001 \\
        --period 2026-H2 --by ... --note ...
    python -m src.waivers.cli reconfirm --project ProjectX --id W-2026H1-001 \\
        --period 2026-H2 --by ... --note ...
    python -m src.waivers.cli list --project ProjectX [--period 2026-H2]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from src.checklist.models import get_checklist
from src.waivers.models import (
    PROJECTS_DIR,
    EventType,
    ProjectStore,
    Waiver,
    WaiverEvent,
    WaiverFile,
    WaiverStatus,
    period_key,
)


def _criterion(cid: str):
    c = get_checklist().get(cid)
    if c is None:
        raise SystemExit(f"Không có tiêu chí {cid} trong checklist")
    return c


def _next_id(wf: WaiverFile, period: str) -> str:
    prefix = f"W-{period.replace('-', '')}-"
    n = max(
        (
            int(w.id[len(prefix) :])
            for w in wf.waivers
            if w.id.startswith(prefix) and w.id[len(prefix) :].isdigit()
        ),
        default=0,
    )
    return f"{prefix}{n + 1:03d}"


def _active(wf: WaiverFile, waiver_id: str) -> Waiver:
    try:
        w = wf.get(waiver_id)
    except KeyError as e:
        raise SystemExit(str(e)) from e
    if w.status != "active":
        raise SystemExit(f"Ngoại lệ {waiver_id} đang ở trạng thái {w.status}")
    return w


def cmd_add(store: ProjectStore, a: argparse.Namespace) -> str:
    wf = store.load_waivers()
    c = _criterion(a.criterion)
    if any(w.criterion_id == c.id and w.status == "active" for w in wf.waivers):
        raise SystemExit(
            f"{c.id} đã có ngoại lệ active; dùng extend/reconfirm hoặc đóng ngoại "
            "lệ cũ trước"
        )
    w = Waiver(
        id=a.id or _next_id(wf, a.period),
        criterion_id=c.id,
        criterion_hash=c.content_hash,
        type=a.type,
        reason=a.reason,
        conditions=a.condition or [],
        approved_by=a.approved_by,
        approved_in=a.period,
        expires=a.expires,
        history=[
            WaiverEvent(
                period=a.period,
                event="created",
                by=a.approved_by,
                note=a.reason,
                expires=a.expires,
            )
        ],
    )
    wf.waivers.append(w)
    store.save_waivers(WaiverFile.model_validate(wf.model_dump()))
    return w.id


def cmd_extend(store: ProjectStore, a: argparse.Namespace) -> str:
    wf = store.load_waivers()
    w = _active(wf, a.id)
    if w.expires and period_key(a.expires) <= period_key(w.expires):
        raise SystemExit(f"Hạn mới {a.expires} phải sau hạn hiện tại {w.expires}")
    w.expires = a.expires
    w.history.append(
        WaiverEvent(
            period=a.period, event="extended", by=a.by, note=a.note, expires=a.expires
        )
    )
    store.save_waivers(WaiverFile.model_validate(wf.model_dump()))
    return w.id


def _set_status(
    store: ProjectStore,
    a: argparse.Namespace,
    status: WaiverStatus,
    event: EventType,
) -> str:
    wf = store.load_waivers()
    w = _active(wf, a.id)
    w.status = status
    w.history.append(WaiverEvent(period=a.period, event=event, by=a.by, note=a.note))
    store.save_waivers(wf)
    return w.id


def cmd_reconfirm(store: ProjectStore, a: argparse.Namespace) -> str:
    """Tiêu chí đã đổi nội dung: hội đồng xác nhận ngoại lệ vẫn đúng với phiên bản
    mới."""
    wf = store.load_waivers()
    w = _active(wf, a.id)
    w.history.append(
        WaiverEvent(
            period=a.period,
            event="reconfirmed",
            by=a.by,
            note=a.note,
            criterion_hash=_criterion(w.criterion_id).content_hash,
        )
    )
    store.save_waivers(wf)
    return w.id


def cmd_list(store: ProjectStore, a: argparse.Namespace) -> str:
    rows = []
    for w in store.load_waivers().waivers:
        c = get_checklist().get(w.criterion_id)
        state: str = w.status
        if a.period and w.status == "active":
            if c is None or c.content_hash != w.current_hash:
                state = "active (cần xác nhận lại: tiêu chí đã đổi)"
            elif w.expired_at(a.period):
                state = "active (QUÁ HẠN)"
            elif not w.in_effect(a.period):
                state = "active (chưa hiệu lực ở kỳ này)"
        rows.append(
            f"{w.id}  {w.criterion_id:<14} {w.type:<16} hạn={w.expires or '-':<8} "
            f"gia hạn={w.extensions}  {state}  – {w.reason}"
        )
    return "\n".join(rows) or "(chưa có ngoại lệ)"


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Quản lý ngoại lệ thẩm định theo dự án")
    p.add_argument("--projects-dir", type=Path, default=PROJECTS_DIR)
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp, need_id=True):
        sp.add_argument("--project", required=True)
        if need_id:
            sp.add_argument("--id", required=True)
        return sp

    add = common(sub.add_parser("add", help="Tạo ngoại lệ"), need_id=False)
    add.add_argument("--id", help="Mặc định tự sinh W-<kỳ>-NNN")
    add.add_argument("--criterion", required=True)
    add.add_argument(
        "--type",
        choices=["conditional_pass", "not_applicable"],
        default="conditional_pass",
    )
    add.add_argument("--reason", required=True)
    add.add_argument(
        "--condition",
        action="append",
        help="Điều kiện/cam kết khắc phục (lặp lại flag)",
    )
    add.add_argument("--approved-by", required=True)
    add.add_argument("--period", required=True, help="Kỳ phê duyệt, VD 2026-H1")
    add.add_argument(
        "--expires", help="Kỳ cuối còn hiệu lực (bắt buộc với conditional_pass)"
    )

    ext = common(sub.add_parser("extend", help="Gia hạn"))
    ext.add_argument("--expires", required=True)
    for name, help_ in (
        ("close", "Đóng (đã khắc phục)"),
        ("revoke", "Thu hồi"),
        ("reconfirm", "Xác nhận lại sau khi tiêu chí đổi nội dung"),
    ):
        common(sub.add_parser(name, help=help_))
    for name in ("extend", "close", "revoke", "reconfirm"):
        sp = sub.choices[name]
        sp.add_argument("--period", required=True)
        sp.add_argument("--by", required=True)
        sp.add_argument("--note", required=True)

    ls = common(sub.add_parser("list", help="Liệt kê"), need_id=False)
    ls.add_argument("--period", help="Đánh giá hiệu lực ở kỳ này")
    return p.parse_args(argv)


def main(argv=None) -> int:
    a = parse_args(argv)
    try:
        for attr in ("period", "expires"):
            if getattr(a, attr, None):
                period_key(getattr(a, attr))
        store = ProjectStore(a.project, a.projects_dir)
        handlers = {
            "add": cmd_add,
            "extend": cmd_extend,
            "reconfirm": cmd_reconfirm,
            "list": cmd_list,
            "close": lambda s, x: _set_status(s, x, "closed", "closed"),
            "revoke": lambda s, x: _set_status(s, x, "revoked", "revoked"),
        }
        out = handlers[a.cmd](store, a)
    except ValueError as e:  # gồm lỗi kiểm tra hợp lệ của pydantic
        print(f"Lỗi: {e}", file=sys.stderr)
        return 2
    print(out if a.cmd == "list" else f"{a.cmd}: {out} -> {store.waivers_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
