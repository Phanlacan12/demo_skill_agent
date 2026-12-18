"""So agent A2A với skill bản md trên cùng tài liệu, cùng model.

    python so_sanh_ban_cu.py baseline [--ca ioc-2.8] [--lan 2]   # skill bản md
    python so_sanh_ban_cu.py agent    [--ca ioc-2.8]             # agent, đúng đường A2A
    python so_sanh_ban_cu.py bao-cao                             # bảng chênh + chỉ số
    python so_sanh_ban_cu.py goldset                             # đáp án cho eval

`baseline` và `agent` gọi Claude thật (tài khoản `claude` đang đăng nhập). Kết quả ở
kiem-thu/ket-qua/<ca>/ (không commit): cu-1/, cu-2/ là các lần chạy bản md, moi.json là
agent. Hai lần chạy bản md cho biết chính nó dao động bao nhiêu: agent không thể giống
bản cũ hơn mức bản cũ giống chính nó.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import yaml

from skillops.agent import AgentFactory, load_file_module
from skillops.config import ConfigLoader
from skillops.evaluation.a2a_eval import A2AEvalAgent

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
DEV = HERE.parent / "phat-trien-skill"
SKILL = DEV / "skills/v1/urd-audit"
SKILL_MD = REPO / "source_skill/urd_audit"
OUT = HERE / "ket-qua"
MAX_LAT = 2
PYTHON = os.path.abspath(sys.executable)
VERDICTS = {
    "Đạt": "pass",
    "Không đạt": "fail",
    "N/A": "na",
    "Cần người kiểm tra": "needs_human",
}
PROMPT = (HERE / "prompt_ban_cu.txt").read_text(encoding="utf-8")
RESUME = (
    "Chưa có audit_response.json qua gate 2. Làm tiếp: batch nào chưa có "
    "response_batch thì chấm nốt (foreground), rồi merge, gate 2, report, gate 3."
)
MAX_RESUME = 4
SCORERS = load_file_module(DEV / "urd_scorers.py")


def cases(only: str | None) -> dict[str, dict[str, Any]]:
    """Các ca trong tai_lieu.yaml có đủ tệp trên máy."""
    data = yaml.safe_load((HERE / "tai_lieu.yaml").read_text(encoding="utf-8"))
    root = Path(os.environ.get("URD_TAI_LIEU") or HERE / data["goc"]).resolve()
    found = {}
    for name, case in data["ca"].items():
        if only and name != only:
            continue
        paths = {k: str(root / case[k]) for k in ("urd", "srs") if case.get(k)}
        if missing := [p for p in paths.values() if not Path(p).is_file()]:
            print(f"BỎ QUA {name}: không thấy {missing}")
            continue
        found[name] = {**case, **paths}
    return found


def verdicts_of(path: Path) -> dict[str, str]:
    """{mã: verdict hợp đồng} từ audit_response.json của bản md hoặc moi.json."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        return {i["criterionCode"]: i["verdict"] for i in data["result"]["items"]}
    return {i["rule_id"]: VERDICTS[i["verdict"]] for i in data}


def baseline(name: str, case: dict[str, Any], times: int) -> None:
    """Chạy skill bản md `times` lần bằng Claude Code (bỏ qua lần đã có)."""
    for n in range(1, times + 1):
        out = OUT / name / f"cu-{n}"
        if (out / "audit_response.json").exists():
            print(f"{name} cu-{n}: đã có")
            continue
        out.mkdir(parents=True, exist_ok=True)
        loai = "Nâng cấp" if case["loai"] == "nang-cap" else "Mới"
        prompt = PROMPT.format(
            skill=SKILL_MD,
            python=PYTHON,
            out=out,
            **{**case, "srs": case.get("srs") or "không có", "loai": loai},
        )
        tools = f"Read,Write,Edit,Glob,Grep,Task,Agent,Bash({PYTHON}:*)"
        tools += ",Bash(cd:*),Bash(ls:*),Bash(cat:*),Bash(python3:*),Bash(echo:*)"
        # tiến trình riêng, không thừa hưởng phiên Claude Code đang gọi script này
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        cmd = ["claude", "-p", "--model", "sonnet", "--output-format", "json"]
        cmd += ["--allowedTools", tools, "--add-dir", str(SKILL_MD), str(out)]
        cmd += [str(Path(case["urd"]).parent)]
        t0 = time.time()
        done, session = False, ""
        for turn in range(MAX_RESUME + 1):
            # phiên headless có khi kết thúc lúc subagent nền chưa xong: nối lại
            proc = subprocess.run(
                [*cmd, "--resume", session] if session else cmd,
                input=RESUME if session else prompt,
                cwd=out,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            log = out / f"claude-{turn}.json"
            log.write_text(proc.stdout + proc.stderr, encoding="utf-8")
            done = (out / "audit_response.json").exists()
            if done or proc.returncode:
                break
            session = json.loads(proc.stdout)["session_id"]
        state = "xong" if done else f"HỎNG, xem {out}/claude-*.json"
        print(f"{name} cu-{n}: {state} sau {time.time() - t0:.0f}s", flush=True)


def command(case: dict[str, Any]) -> dict[str, Any]:
    """Lệnh mẫu A2A của một ca."""
    inputs = {k: [case[k]] for k in ("urd", "srs") if case.get(k)}
    options = {
        "loai-spdv": case["loai"],
        "san-pham": case["san_pham"],
        "phien-ban": case["phien_ban"],
    }
    return {"inputs": inputs, "options": options}


def run_agent(name: str, case: dict[str, Any]) -> None:
    """Chạy agent như một lượt A2A (A2AEvalAgent), model theo skillops.yaml."""
    cfg = ConfigLoader().load(DEV / "skillops.yaml")
    agent = AgentFactory().build(SKILL, cfg.agent, cfg.root)
    runner = A2AEvalAgent(agent, SKILL, cfg.root)
    t0 = time.time()
    try:
        answer = runner.invoke(json.dumps(command(case), ensure_ascii=False)).output
    finally:
        runner.close()
    assert answer is not None
    path = OUT / name / "moi.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(answer, ensure_ascii=False, indent=1), encoding="utf-8")
    usage = (answer["result"] or {}).get("usage", {})
    print(
        f"{name} agent: {answer['state']} sau {time.time() - t0:.0f}s, "
        f"{usage.get('calls')} lần gọi AI {answer['error'] or ''}",
        flush=True,
    )


def without(verdicts: dict[str, str], case: dict[str, Any]) -> dict[str, str]:
    """Bỏ các tiêu chí đã xác minh là bản md kết luận sai (`ban_cu_sai`)."""
    wrong = case.get("ban_cu_sai") or {}
    return {code: v for code, v in verdicts.items() if code not in wrong}


def report(name: str, case: dict[str, Any]) -> bool:
    """In chỉ số và bảng chênh của một ca; True nếu trong ngưỡng."""
    folder = OUT / name
    runs = sorted(folder.glob("cu-*/audit_response.json"))
    if not runs or not (folder / "moi.json").exists():
        print(f"\n## {name}: chưa đủ kết quả ({len(runs)} lần bản cũ)")
        return False
    old = [without(verdicts_of(p), case) for p in runs]
    new = without(verdicts_of(folder / "moi.json"), case)
    main = SCORERS.main_rules()
    noise = [SCORERS.SoSanh(a, b) for i, a in enumerate(old) for b in old[i + 1 :]]
    own = min((s.khop() for s in noise), default=0.0)
    own_main = min((s.khop(main) for s in noise), default=0.0)
    best = max((SCORERS.SoSanh(o, new) for o in old), key=lambda s: s.khop())
    floor, floor_main = max(0.80, own - 0.05), max(0.85, own_main - 0.05)
    same = best.ket_luan(best.cu) == best.ket_luan(new)
    rows = [
        ("khớp mọi tiêu chí", best.khop(), f">= {floor:.2f}", best.khop() >= floor),
        (
            "khớp tiêu chí Chính",
            best.khop(main),
            f">= {floor_main:.2f}",
            best.khop(main) >= floor_main,
        ),
        (
            "lật Đạt/Không đạt (Chính)",
            len(best.lat),
            f"<= {MAX_LAT}",
            len(best.lat) <= MAX_LAT,
        ),
        (
            "trùng lỗi Chính (Jaccard)",
            best.jaccard_loi_chinh,
            ">= 0.75",
            best.jaccard_loi_chinh >= 0.75,
        ),
        ("cùng kết luận cuối", best.ket_luan(new), best.ket_luan(best.cu), same),
    ]
    stable = f"{own:.2f}" if noise else "chưa đo (cần 2 lần)"
    print(f"\n## {name}: {len(runs)} lần bản cũ; bản cũ tự khớp {stable}")
    for label, value, limit, ok in rows:
        shown = f"{value:.2f}" if isinstance(value, float) else value
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: {shown} ({limit})")
    print(f"  lật: {best.lat}")
    for code, why in (case.get("ban_cu_sai") or {}).items():
        print(f"  không tính {code}: bản cũ sai, {why}")
    for code in sorted(new):
        seen = [o.get(code) for o in old]
        if new[code] not in seen:
            print(f"  {code}: cũ {'/'.join(map(str, seen))} -> mới {new[code]}")
    return all(ok for *_, ok in rows)


def goldset(names: list[str], found: dict[str, dict[str, Any]]) -> None:
    """data/goldset.jsonl: lệnh mẫu + verdict của lần chạy bản md đầu tiên."""
    lines = []
    for name in names:
        first = OUT / name / "cu-1/audit_response.json"
        if first.exists():
            expected = without(verdicts_of(first), found[name])
            row = {"command": command(found[name]), "expected": expected}
            lines.append(json.dumps({"ca": name, **row}, ensure_ascii=False))
    path = DEV / "data/goldset.jsonl"
    path.parent.mkdir(exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{path}: {len(lines)} ca")


def main() -> int:
    """Chạy một việc cho mọi ca (hoặc --ca)."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("viec", choices=("baseline", "agent", "bao-cao", "goldset"))
    ap.add_argument("--ca", help="chỉ một ca trong tai_lieu.yaml")
    ap.add_argument("--lan", type=int, default=2, help="số lần chạy bản md")
    args = ap.parse_args()
    found = cases(args.ca)
    if args.viec == "goldset":
        goldset(list(found), found)
        return 0
    if args.viec == "bao-cao":
        return 0 if False not in [report(*item) for item in found.items()] else 1
    for name, case in found.items():
        if args.viec == "baseline":
            baseline(name, case, args.lan)
        else:
            run_agent(name, case)
    return 0


if __name__ == "__main__":
    sys.exit(main())
