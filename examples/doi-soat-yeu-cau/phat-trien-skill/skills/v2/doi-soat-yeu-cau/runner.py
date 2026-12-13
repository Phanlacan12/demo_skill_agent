"""Runner skillops cho skill doi-soat-yeu-cau: chấm MỘT yêu cầu SRS mỗi lần gọi.

Skill đối soát đọc cả SRS lẫn source code, nên không chạy được theo kiểu "một câu
text qua sandbox" của deepagent. skillops nạp file này thay cho deepagent khi
skillops.yaml có:

    agent:
      runner: runner.py:DoiSoatRunner
      options: {...}

File nằm TRONG thư mục skill: được đăng ký, đánh version và kiểm digest cùng skill,
nên prod chạy đúng code đã eval.

Mỗi lần `invoke(text)`: `text` là JSON của một yêu cầu SRS
    {"srs_id": "S-008", "title": "...", "description": "...", "keywords": [...]}
Trả về AgentResult với output {"status", "evidence", "note"}; status theo bộ nhãn
của goldset: Khớp, Khớp một phần, Sai lệch, Chưa làm, Cần người kiểm tra.

Hai chế độ, chọn bằng agent.model:
- "offline": PHÁT LẠI nhận định thô đã có (options.replay, theo srs_id). Không gọi
  LLM, không cần source code; dùng cho demo và CI.
- tên model Claude (vd "claude-sonnet-5-5"): chạy thật bằng scripts/doisoat.py của
  chính version này (CodeIndex trên options.src + options.graph, gọi Claude).

Sau nhận định thô, nếu version có scripts/adversarial_heuristic.py thì chạy bước
kiểm tra ngược (SKILL.md mục 5.6). Nhờ vậy v1 và v2 khác nhau đúng ở code của skill,
kể cả khi phát lại cùng một nhận định thô.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import time
from pathlib import Path
from typing import Any

from skillops.agent import AgentResult

# Nhãn trong srs_code.json của skill -> nhãn của goldset (eval/src/eval.py: SKILL_MAP)
STATUS_MAP = {
    "Khớp": "Khớp",
    "Khớp một phần": "Khớp một phần",
    "Thiếu": "Chưa làm",
    "Chưa làm": "Chưa làm",
    "Mâu thuẫn": "Sai lệch",
    "Sai lệch": "Sai lệch",
    "Chưa chấm": "Cần người kiểm tra",
    "Cần người kiểm tra": "Cần người kiểm tra",
}


def _load_module(path: Path) -> Any:
    """Nạp một file .py thành module riêng (theo đường dẫn, không đụng sys.path)."""
    key = hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:12]
    spec = importlib.util.spec_from_file_location(f"{path.stem}_{key}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Không nạp được {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    old_flag, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # giữ skill sạch
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = old_flag
    return module


class DoiSoatRunner:
    """Agent của skillops cho skill đối soát (xem docstring của module)."""

    def __init__(self, skill_dir: Path, config: Any, root: Path | None = None):
        """skill_dir: version đang chấm; config: AgentConfig; root: thư mục config."""
        self.skill_dir = Path(skill_dir)
        self.config = config
        self.root = Path(root) if root else Path.cwd()
        self.options = dict(getattr(config, "options", None) or {})
        post = self.skill_dir / "scripts" / "adversarial_heuristic.py"
        self.post = _load_module(post) if post.is_file() else None
        if self.offline:
            self.replay = self._load_replay(self._path("replay"))
        else:
            self._init_live()

    @property
    def offline(self) -> bool:
        """agent.model = offline: phát lại, không gọi LLM."""
        return self.config.model == "offline"

    # ---------- dựng ----------
    def _path(self, key: str) -> Path:
        """options[key] thành đường dẫn tuyệt đối (tương đối: theo thư mục config)."""
        raw = self.options.get(key)
        if not raw:
            raise ValueError(f"agent.options.{key} chưa khai báo")
        p = Path(str(raw)).expanduser()
        return p if p.is_absolute() else (self.root / p).resolve()

    @staticmethod
    def _load_replay(path: Path) -> dict[str, dict]:
        """srs_code.json ({"rows": [...]}) hoặc {srs_id: row} -> {srs_id: row}."""
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "rows" in data:
            return {r["srs_id"]: r for r in data["rows"] if r.get("srs_id")}
        if isinstance(data, dict):
            return data
        return {r["srs_id"]: r for r in data if r.get("srs_id")}

    def _init_live(self) -> None:
        """Chạy thật: dùng scripts/doisoat.py CỦA VERSION NÀY."""
        self.ds = _load_module(self.skill_dir / "scripts" / "doisoat.py")
        model = self.config.model.split(":", 1)[-1]  # nhận cả "anthropic:<model>"
        cache = self.root / str(self.options.get("cache_dir", ".llm_cache"))
        self.llm = self.ds.LLM(model, cache)
        self.index = self.ds.CodeIndex(self._path("graph"), self._path("src"))
        glossary = self.options.get("glossary")
        self.glossary = (
            self._path("glossary").read_text(encoding="utf-8") if glossary else ""
        )

    # ---------- gọi ----------
    def judge(self, req: dict) -> dict:
        """Nhận định thô cho một yêu cầu (trạng thái theo nhãn của skill)."""
        if self.offline:
            row = self.replay.get(req["srs_id"])
            if row is None:
                return {
                    "srs_id": req["srs_id"],
                    "status": "Chưa chấm",
                    "evidence": [],
                    "note": "Không có nhận định để phát lại cho yêu cầu này",
                }
            return dict(row)
        return self.ds.match_code(self.llm, [req], self.index, self.glossary, 1)[
            "rows"
        ][0]

    def invoke(self, text: str) -> AgentResult:
        """Chấm một yêu cầu SRS (text là JSON của yêu cầu, hoặc chỉ srs_id)."""
        t0 = time.perf_counter()
        try:
            req = json.loads(text)
        except json.JSONDecodeError:
            req = {"srs_id": text.strip()}
        if not isinstance(req, dict) or not req.get("srs_id"):
            raise ValueError("Input phải là JSON có srs_id")
        req.setdefault("id", req["srs_id"])
        req.setdefault("title", "")
        req.setdefault("description", req.get("quote") or req["title"])
        row = self.judge(req)
        row.setdefault("srs_id", req["srs_id"])
        steps = 1
        if self.post is not None:
            [row], _ = self.post.run_adversarial([row])
            steps += 1
        output = {
            "status": STATUS_MAP.get(row.get("status", ""), row.get("status")),
            "raw_status": row.get("status"),
            "evidence": row.get("evidence") or [],
            "note": row.get("note", ""),
        }
        return AgentResult(
            text=json.dumps(output, ensure_ascii=False),
            output=output,
            valid_json=True,
            latency_ms=round((time.perf_counter() - t0) * 1000, 1),
            steps=steps,
        )
