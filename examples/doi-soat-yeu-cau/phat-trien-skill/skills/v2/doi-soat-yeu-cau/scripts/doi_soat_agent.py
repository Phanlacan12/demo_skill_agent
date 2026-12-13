"""Agent của skillops cho skill doi-soat-yeu-cau: chấm MỘT yêu cầu SRS mỗi lần gọi.

`DoiSoatAgent` kế thừa `skillops.BaseAgent` và chỉ hiện thực `predict(text)`;
phần đo thời gian, dựng AgentResult, ghi log là của skillops. Skill đối soát đọc cả
SRS lẫn source code, nên không chạy được theo kiểu "một câu text qua sandbox" của
agent mặc định (SkillAgent). skillops dùng lớp này khi skillops.yaml có:

    agent:
      class: scripts/doi_soat_agent.py:DoiSoatAgent
      options: {...}

File nằm TRONG thư mục skill: được đăng ký, đánh version và kiểm digest cùng skill,
nên prod chạy đúng code đã eval.

Mỗi lần gọi, `text` là JSON của một yêu cầu SRS
    {"srs_id": "S-008", "title": "...", "description": "...", "keywords": [...]}
Output: {"status", "raw_status", "evidence", "note", "cost_usd"}; status theo bộ
nhãn của goldset: Khớp, Khớp một phần, Sai lệch, Chưa làm, Cần người kiểm tra.

Giống skill gốc, CHẠY skill và EVAL là hai bước riêng: chay_skill.py chạy skill một
lần trên cả goldset (match_code của doisoat.py, nhiều lời gọi song song, như lệnh
`doisoat.py code` của skill) và ghi srs_code.json; bước eval chỉ PHÁT LẠI kết quả đó,
không gọi LLM. Các chế độ, chọn bằng agent.model:
- "replay:<model>" (vd "replay:claude-code:sonnet", mặc định của ví dụ): phát lại
  srs_code.json mà chay_skill.py đã chạy bằng <model> với đúng skill của version này
  (options.runs_dir/<model>-<mã băm>/srs_code.json). <model> là:
    claude-code:<m>  như skill gốc trong Claude Code: subagent đọc SKILL.md, tự lần
                     theo code bằng Read/Grep (mã băm gồm cả SKILL.md)
    claude-cli:<m>   chế độ tự động match_code (mã băm: doisoat.py + ds.py)
- "offline": phát lại nhận định thô có sẵn (options.replay, theo srs_id); dùng cho
  CI và dữ liệu mẫu.
- "claude-cli:<model>" (vd "claude-cli:sonnet"): chạy skill bằng Claude qua lệnh
  `claude -p` (tài khoản Claude Code đã đăng nhập, không cần API key). chay_skill.py
  dùng chế độ này; eval trực tiếp bằng nó thì mỗi yêu cầu một lời gọi, tuần tự.
- tên model API (vd "claude-sonnet-5-5"): như trên nhưng gọi Anthropic API bằng lớp
  LLM của doisoat.py (cần ANTHROPIC_API_KEY).

Chạy thật cần options.src + options.graph (CodeIndex) và nên có options.srs: file
srs.json của skill để bổ sung description, keywords cho yêu cầu trong goldset.

Sau nhận định thô, nếu version có scripts/adversarial_heuristic.py thì chạy bước
kiểm tra ngược (SKILL.md mục 5.6). Nhờ vậy v1 và v2 khác nhau đúng ở code của skill.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

from skillops.agent import AgentResult, BaseAgent, Prediction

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


class ClaudeCliLLM:
    """Thay cho doisoat.LLM: gọi Claude qua `claude -p`, cùng giao diện call().

    Dùng --json-schema để ép đầu ra đúng schema, --tools "" để Claude không đọc file
    hay chạy lệnh, chạy trong thư mục tạm rỗng. Kết quả cache theo (model, prompt)
    như doisoat.LLM; chi phí lời gọi gần nhất ở `last_cost_usd`.
    """

    def __init__(self, model: str, cache_dir: Path, system: str, options: dict):
        """model: tên/alias của claude CLI (sonnet, opus...); options: cli_path, ..."""
        self.model, self.system, self.cache_dir = model, system, cache_dir
        self.cli = str(options.get("cli_path", "claude"))
        self.timeout = int(options.get("cli_timeout_s", 600))
        self.extra = [str(a) for a in options.get("cli_args", [])]
        self.last_cost_usd = 0.0
        self.total_cost_usd = 0.0  # cộng dồn, an toàn khi gọi song song
        self._lock = threading.Lock()
        cache_dir.mkdir(parents=True, exist_ok=True)

    def command(self, schema: dict) -> list[str]:
        """Lệnh claude -p (prompt đi qua stdin)."""
        return [
            self.cli,
            "-p",
            "--model",
            self.model,
            "--output-format",
            "json",
            "--json-schema",
            json.dumps(schema, ensure_ascii=False),
            "--system-prompt",
            self.system,
            "--tools",
            "",
            "--no-session-persistence",
            *self.extra,
        ]

    @staticmethod
    def parse(stdout: str) -> tuple[dict, float]:
        """stdout của --output-format json -> (kết quả theo schema, chi phí USD)."""
        outer = json.loads(stdout)
        if outer.get("is_error"):
            raise RuntimeError(f"claude CLI lỗi: {str(outer.get('result'))[:300]}")
        data = outer.get("structured_output")
        if not isinstance(data, dict):
            data = AgentResult.parse_json(str(outer.get("result", "")))
        if not isinstance(data, dict):
            raise RuntimeError("claude CLI không trả JSON theo schema")
        return data, float(outer.get("total_cost_usd") or 0.0)

    def call(self, user: str, tool: str, schema: dict) -> dict:
        """Cùng chữ ký với doisoat.LLM.call: prompt -> dict theo schema."""
        key = json.dumps([self.model, self.system, user, tool, schema], sort_keys=True)
        cached = self.cache_dir / f"{hashlib.sha256(key.encode()).hexdigest()}.json"
        if cached.exists():
            self.last_cost_usd = 0.0
            return json.loads(cached.read_text(encoding="utf-8"))
        last: Exception | None = None
        for _ in range(3):
            try:
                with tempfile.TemporaryDirectory(prefix="doisoat_cli_") as cwd:
                    proc = subprocess.run(
                        self.command(schema),
                        input=user,
                        cwd=cwd,
                        capture_output=True,
                        text=True,
                        timeout=self.timeout,
                        check=False,
                    )
                data, self.last_cost_usd = self.parse(proc.stdout)
                with self._lock:
                    self.total_cost_usd += self.last_cost_usd
                cached.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
                return data
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as e:
                last = e
        raise RuntimeError(f"Gọi claude CLI thất bại sau 3 lần: {last}")


class DoiSoatAgent(BaseAgent):
    """Agent đối soát (xem docstring của module). Chỉ hiện thực predict()."""

    def __init__(self, skill_dir: Path, config: Any = None, root: Path | None = None):
        """skill_dir: version đang chấm; config: AgentConfig; root: thư mục config."""
        super().__init__(skill_dir, config, root)
        post = self.skill_dir / "scripts" / "adversarial_heuristic.py"
        self.post = self.load_script(post.name) if post.is_file() else None
        if self.offline:
            self.replay = self._load_rows(self.option_path("replay"))
        elif self.replay_model:
            self.replay = self._load_run(self.replay_model)
        else:
            self._init_live()

    @property
    def offline(self) -> bool:
        """agent.model = offline: phát lại nhận định có sẵn, không gọi LLM."""
        return self.config.model == "offline"

    @property
    def replay_model(self) -> str | None:
        """agent.model = replay:<model> -> <model>; chế độ khác -> None."""
        model = self.config.model
        return model.split(":", 1)[1] if model.startswith("replay:") else None

    @property
    def replaying(self) -> bool:
        """Đang phát lại (offline hoặc replay:<model>), không gọi LLM."""
        return self.offline or self.replay_model is not None

    # ---------- kết quả chạy skill ----------
    def scripts_hash(self, model: str = "") -> str:
        """Mã băm của phần skill quyết định nhận định thô khi chạy bằng `model`.

        Luôn gồm scripts/doisoat.py + ds.py (tìm code ứng viên, chấm tự động);
        chế độ claude-code thêm SKILL.md (hướng dẫn mà subagent làm theo). Hai
        version cùng mã băm cho cùng nhận định thô, dùng chung một lần chạy.
        """
        files = [self.skill_dir / "scripts" / n for n in ("doisoat.py", "ds.py")]
        if model.startswith("claude-code"):
            files.append(self.skill_dir / "SKILL.md")
        h = hashlib.sha256()
        for f in files:
            h.update(f.read_bytes())
        return h.hexdigest()[:12]

    def run_file(self, model: str) -> Path:
        """srs_code.json của lần chạy skill bằng `model` với skill của version này."""
        slug = re.sub(r"[^A-Za-z0-9.]+", "-", model).strip("-")
        runs = self.root / str(self.options.get("runs_dir", "data/runs"))
        return runs / f"{slug}-{self.scripts_hash(model)}" / "srs_code.json"

    def _load_run(self, model: str) -> dict[str, dict]:
        """Nhận định thô của lần chạy skill; chưa chạy -> báo lệnh cần chạy."""
        path = self.run_file(model)
        if not path.is_file():
            raise FileNotFoundError(
                f"Chưa chạy skill bằng {model} cho script của version này ({path}). "
                f"Chạy: python chay_skill.py --skill {self.skill_dir} --model {model}"
            )
        return self._load_rows(path)

    # ---------- dựng ----------
    @staticmethod
    def _load_rows(path: Path) -> dict[str, dict]:
        """srs.json / srs_code.json ({"rows": [...]}, list) hoặc {srs_id: row}."""
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "rows" in data:
            data = data["rows"]
        if isinstance(data, dict):
            return data
        return {
            r.get("srs_id") or r.get("id"): r
            for r in data
            if r.get("srs_id") or r.get("id")
        }

    def _init_live(self) -> None:
        """Chạy thật: dùng scripts/doisoat.py CỦA VERSION NÀY."""
        self.ds = self.load_script("doisoat.py")
        provider, _, name = self.config.model.rpartition(":")
        cache = self.root / str(self.options.get("cache_dir", ".llm_cache"))
        if provider == "claude-cli":
            self.llm = ClaudeCliLLM(name, cache, self.ds.SYSTEM, self.options)
        else:  # tên model API, nhận cả "anthropic:<model>"
            self.llm = self.ds.LLM(name, cache)
        self.index = self.ds.CodeIndex(
            self.option_path("graph"), self.option_path("src")
        )
        self.glossary = (
            self.option_path("glossary").read_text(encoding="utf-8")
            if self.options.get("glossary")
            else ""
        )
        self.srs = (
            self._load_rows(self.option_path("srs")) if self.options.get("srs") else {}
        )

    # ---------- chạy skill ----------
    def prepare(self, req: dict) -> dict:
        """Bổ sung title, description, keywords... của yêu cầu từ srs.json."""
        known = self.srs.get(req["srs_id"], {})
        req.setdefault("id", req["srs_id"])
        for key in ("title", "description", "keywords", "ref", "module"):
            if not req.get(key) and known.get(key):
                req[key] = known[key]
        req.setdefault("title", "")
        if not req.get("description"):
            req["description"] = req.get("quote") or req["title"]
        return req

    def run_skill(self, reqs: list[dict], workers: int = 4) -> list[dict]:
        """Chạy skill trên nhiều yêu cầu như `doisoat.py code`: match_code cả lô,
        `workers` lời gọi LLM song song, có lượt kiểm tra ngược (pass 2)."""
        if self.replaying:
            raise RuntimeError("run_skill cần model chạy thật (claude-cli:<model>)")
        prepared = [self.prepare(dict(r)) for r in reqs]
        return self.ds.match_code(
            self.llm, prepared, self.index, self.glossary, workers
        )["rows"]

    # ---------- chấm ----------
    def judge(self, req: dict) -> dict:
        """Nhận định thô cho một yêu cầu (trạng thái theo nhãn của skill)."""
        if self.replaying:
            row = self.replay.get(req["srs_id"])
            if row is None:
                return {
                    "srs_id": req["srs_id"],
                    "status": "Chưa chấm",
                    "evidence": [],
                    "note": "Không có nhận định để phát lại cho yêu cầu này",
                }
            return dict(row)
        rows = self.ds.match_code(
            self.llm, [self.prepare(req)], self.index, self.glossary, 1
        )["rows"]
        row = rows[0]
        row["cost_usd"] = getattr(self.llm, "last_cost_usd", None)
        return row

    def predict(self, text: str) -> Prediction:
        """Chấm một yêu cầu SRS (text là JSON của yêu cầu, hoặc chỉ srs_id)."""
        try:
            req = json.loads(text)
        except json.JSONDecodeError:
            req = {"srs_id": text.strip()}
        if not isinstance(req, dict) or not req.get("srs_id"):
            raise ValueError("Input phải là JSON có srs_id")
        req.setdefault("id", req["srs_id"])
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
            "cost_usd": row.get("cost_usd"),
        }
        return Prediction(output, steps)
