"""Agent A2A của skill doi-soat-yeu-cau: đối soát một bộ SRS (+ URD) với mã nguồn cho một
lệnh của nền tảng.

    agent:
      class: scripts/doi_soat_agent.py:DoiSoatAgent

`review(ctx)` (skillops gọi cho mỗi lệnh), dùng đúng các bước của scripts/doisoat.py:

    đọc       srs (+ urd): .docx / .pdf / .md / .txt -> read_doc + extract_items (AI),
              hoặc srs.json đã tách (SKILL.md bước 2) -> dùng nguyên, không gọi AI
    chọn      tuỳ chọn phan-he, ma-yeu-cau; vượt toi-da-yeu-cau -> TASK-400
    URD↔SRS   match_docs (khi có urd)
    chỉ mục   graph.json của lệnh, hoặc graphify (agent.options.graphify), hoặc tự quét
              (scripts/chi_muc_code.py) -> CodeIndex
    SRS↔code  match_code từng yêu cầu (`agent.options.workers` luồng song song): code
              ứng viên -> AI chấm -> AI kiểm tra ngược (pass 2) -> adversarial_heuristic
              (SKILL.md bước 5.6). Yêu cầu [NFR] không gửi AI: Chưa chấm, chuyển kiểm thử
    đầu ra    ItemResult mỗi yêu cầu SRS (S-xxx) và mỗi tính năng URD (U-xxx), ma trận
              Excel (artifact-1), tóm tắt Markdown (artifact-2)

LLM là `ctx.llm` của lượt (directLlm của lệnh, hoặc model của agent khi eval / serve thử
/ `a2a.llm: agent`), bọc thành `RunLlm` có cùng giao diện `call(user, tool, schema)` với
lớp LLM của doisoat.py. Giao thức A2A, tải tệp, lấy kho, usage, huỷ, ghi khe là việc của
skillops (TaskExecutor).

v1, v2 (eval kiểu text, phát lại kết quả chay_skill.py) vẫn dùng agent cũ trong thư mục
skill của chúng; xem skillops-text.yaml.
"""

from __future__ import annotations

import copy
import json
import re
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import cached_property
from pathlib import Path
from typing import Any

from skillops import BaseAgent
from skillops.a2a.errors import (
    AgentError,
    input_invalid,
    internal,
    invalid_command,
    replace_input,
)
from skillops.a2a.runtime import Artifact, Canceled, ReviewResult, RunContext
from skillops.utils import LogManager

log = LogManager().get_logger(__name__)

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DOC_FORMATS = (".docx", ".pdf", ".md", ".txt", ".json")
FORMATS = {
    "srs": DOC_FORMATS,
    "urd": DOC_FORMATS,
    "thuat-ngu": (".md", ".txt", ".docx"),
}
NAMES = {"srs": "SRS", "urd": "URD", "thuat-ngu": "bảng thuật ngữ"}
OK, PART, MISS, CONF, NONE = "Khớp", "Khớp một phần", "Thiếu", "Mâu thuẫn", "Chưa chấm"
VERDICTS = {OK: "pass", PART: "fail", MISS: "fail", CONF: "fail", NONE: "needs_human"}
NFR = re.compile(r"^\s*\[NFR\]", re.IGNORECASE)
NO_CANDIDATE = "Không tìm thấy code ứng viên"  # ghi chú của match_code khi không gọi AI
ID_SAFE = re.compile(r"[^\w.\-]")
RETRIES = 2
DEFAULT_LIMIT = 400


class DoiSoatAgent(BaseAgent):
    """Đối soát URD ↔ SRS ↔ mã nguồn (xem docstring của module)."""

    # ---------- thành phần của skill ----------
    @cached_property
    def ds(self) -> Any:
        """scripts/doisoat.py CỦA VERSION NÀY."""
        return self.load_script("doisoat.py")

    @cached_property
    def index_tools(self) -> Any:
        """scripts/chi_muc_code.py: graph.json khi không có graphify."""
        return self.load_script("chi_muc_code.py")

    @cached_property
    def post(self) -> Any:
        """scripts/adversarial_heuristic.py (bước 5.6), nếu version có."""
        path = self.skill_dir / "scripts" / "adversarial_heuristic.py"
        return self.load_script(path.name) if path.is_file() else None

    @cached_property
    def model(self) -> Any:
        """Chat model của agent.model, cho eval / serve thử (deploy: directLlm, hoặc
        model này khi project khai `a2a.llm: agent`)."""
        name = self.config.model
        prefix, _, model = name.partition(":")
        if prefix == "claude-cli":
            from skillops.claude_cli import ClaudeCliChatModel

            opts = self.options
            return ClaudeCliChatModel(
                model=model or None,
                timeout_s=int(opts.get("cli_timeout_s", 600)),
                cache_dir=(
                    str(self.option_path("cache_dir"))
                    if opts.get("cache_dir")
                    else None
                ),
            )
        if prefix in ("offline", "replay"):
            return None
        from langchain.chat_models import init_chat_model

        return init_chat_model(name)

    def predict(self, text: str) -> dict[str, Any]:
        """Không hỗ trợ: bản này nhận SRS + kho mã, chỉ chạy qua A2A."""
        raise NotImplementedError(
            "doi-soat-yeu-cau v3 chỉ chạy qua A2A (review); eval dùng eval.mode: a2a. "
            "Eval kiểu text của v1, v2: skillops-text.yaml"
        )

    # ---------- một lượt ----------
    def review(self, ctx: RunContext) -> ReviewResult:
        """Đối soát một bộ SRS (+ URD) với mã nguồn."""
        serialize_progress(ctx)
        workers = max(1, int(self.options.get("workers", 4)))
        srs_file = ctx.file("srs")
        if srs_file is None:
            raise input_invalid(
                "INPUT-001",
                "Thiếu tài liệu SRS",
                user_action=replace_input(
                    "srs",
                    "Tải lên SRS cần đối soát",
                    "Nhận .docx, .pdf, .md, .txt hoặc srs.json đã tách.",
                ),
            )
        urd_file = ctx.file("urd")
        glossary = self._glossary(ctx)
        repos = ctx.repos
        if not repos and urd_file is None:
            raise input_invalid(
                "INPUT-001",
                "Cần kho mã nguồn hoặc URD để đối soát với SRS",
                user_action=replace_input(
                    "code",
                    "Chọn kho mã nguồn",
                    "Có kho mã thì đối soát SRS ↔ code; có URD thì đối soát URD ↔ SRS.",
                ),
            )
        limit = self._limit(ctx)
        llm = RunLlm(ctx, self.ds.SYSTEM)

        srs_all = self._requirements(ctx, "srs", srs_file, llm, glossary, workers)
        urd = (
            self._requirements(ctx, "urd", urd_file, llm, glossary, workers)
            if urd_file
            else None
        )
        srs = select(srs_all, ctx.options)
        if len(srs) > limit:
            raise invalid_command(
                f"SRS có {len(srs)} yêu cầu cần đối soát, vượt toi-da-yeu-cau = {limit}: "
                "chọn phan-he (hoặc ma-yeu-cau) để chia nhỏ lượt"
            )
        got = f"Đã tách {len(srs_all)} yêu cầu SRS"
        if urd is not None:
            got += f", {len(urd)} tính năng URD"
        ctx.progress("read_completed", got)

        docs = None
        if urd:
            ctx.check()
            ctx.progress("scoring_started", "Đối soát URD ↔ SRS")
            docs = self.ds.match_docs(
                llm,
                urd,
                srs_all,
                glossary,
                int(self.options.get("batch", 8)),
                workers,
            )
        code, idx = None, None
        if repos and srs:
            idx = self._index(ctx, repos)
            ctx.progress("scoring_started", f"Đối soát {len(srs)} yêu cầu SRS ↔ code")
            rows = self._match_code(ctx, llm, srs, idx, glossary, workers)
            if self.post is not None:
                rows, _ = self.post.run_adversarial(rows)
            code = {"rows": rows, "unmapped": self.ds.find_unmapped(idx, rows)}
        llm.raise_if_all_failed()

        items = [
            self._srs_item(ctx, req, row, idx)
            for req, row in zip(srs, (code or {}).get("rows") or [None] * len(srs))
        ]
        if docs:
            titles = {s["id"]: s.get("title", "") for s in srs_all}
            by_id = {u["id"]: u for u in urd or []}
            items += [
                self._urd_item(ctx, by_id[r["urd_id"]], r, titles) for r in docs["rows"]
            ]
        if not items:
            raise invalid_command("Không có yêu cầu nào để đối soát sau khi lọc")
        artifacts = self._artifacts(ctx, urd, srs_all if docs else srs, docs, code)
        log.info(
            "doisoat.done",
            "Xong lượt",
            srs=len(srs),
            urd=len(urd or []),
            items=dict(Counter(i["verdict"] for i in items)),
            llm_calls=ctx.usage.calls,
            llm_failed=ctx.usage.failed,
        )
        return ReviewResult(items, artifacts=artifacts)

    # ---------- đầu vào ----------
    def _limit(self, ctx: RunContext) -> int:
        """toi-da-yeu-cau của lệnh (mặc định của card)."""
        raw = ctx.options.get("toi-da-yeu-cau")
        try:
            value = int(float(raw)) if raw not in (None, "") else DEFAULT_LIMIT
        except (TypeError, ValueError):
            raise invalid_command("toi-da-yeu-cau phải là số") from None
        if value < 1:
            raise invalid_command("toi-da-yeu-cau phải ≥ 1")
        return value

    def _local(self, ctx: RunContext, key: str, path: Path) -> Path:
        """Tệp của ô `key` mang đúng đuôi theo định dạng (read_doc chọn theo đuôi)."""
        fmt = file_format(ctx.file_format(key), ctx.cmd.file(key), path)
        if fmt not in FORMATS[key]:
            raise input_invalid(
                "INPUT-002",
                f"Tệp {NAMES[key]} có định dạng {fmt or '(không nhận ra)'} không hỗ trợ",
                user_action=replace_input(
                    key,
                    f"Tải lại tệp {NAMES[key]}",
                    f"Cần một trong {', '.join(FORMATS[key])}.",
                ),
            )
        if path.suffix.lower() != fmt:
            path = path.rename(path.with_name(f"{path.stem}{fmt}"))
        return path

    def _read(self, ctx: RunContext, key: str, path: Path) -> str:
        """Nội dung văn bản của tệp; hỏng / rỗng -> INPUT-002."""
        try:
            text = self.ds.read_doc(path)
        except Exception as e:  # python-docx / pypdf ném nhiều loại lỗi
            raise input_invalid(
                "INPUT-002",
                f"Không đọc được tệp {NAMES[key]} ({type(e).__name__})",
                user_action=replace_input(
                    key,
                    f"Tải lại tệp {NAMES[key]}",
                    "Tệp phải mở được bằng Word / trình đọc PDF.",
                ),
            ) from e
        if not text.strip():
            raise input_invalid(
                "INPUT-002",
                f"Tệp {NAMES[key]} không có nội dung đọc được",
                user_action=replace_input(
                    key,
                    f"Tải lại tệp {NAMES[key]}",
                    "PDF dạng ảnh cần OCR trước khi tải lên.",
                ),
            )
        return text

    def _glossary(self, ctx: RunContext) -> str:
        """Bảng thuật ngữ của lệnh ("" nếu không có)."""
        path = ctx.file("thuat-ngu")
        if path is None:
            return ""
        return self._read(ctx, "thuat-ngu", self._local(ctx, "thuat-ngu", path))[
            :20_000
        ]

    def _requirements(
        self,
        ctx: RunContext,
        key: str,
        path: Path,
        llm: RunLlm,
        glossary: str,
        workers: int,
    ) -> list[dict[str, Any]]:
        """Danh sách yêu cầu (SRS: S-xxx) hoặc tính năng (URD: U-xxx) của tài liệu."""
        path = self._local(ctx, key, path)
        prefix = "S" if key == "srs" else "U"
        if path.suffix == ".json":
            items = json_items(path, prefix)
        else:
            text = self._read(ctx, key, path)
            ctx.progress("read_started", f"Tách yêu cầu từ {NAMES[key]}")
            items = self.ds.extract_items(
                llm,
                text,
                key.upper(),
                prefix,
                glossary,
                int(self.options.get("chunk_chars", 12000)),
                workers,
            )
        if not items:
            raise input_invalid(
                "INPUT-002",
                f"Không tách được yêu cầu nào từ {NAMES[key]}",
                user_action=replace_input(
                    key,
                    f"Kiểm tra tệp {NAMES[key]}",
                    "Tài liệu cần có mục yêu cầu chức năng; hoặc tải srs.json đã tách.",
                ),
            )
        ctx.check()
        return items

    # ---------- chỉ mục code ----------
    def _index(self, ctx: RunContext, repos: list[Path]) -> Any:
        """CodeIndex trên các kho của lượt (graph của lệnh, graphify hoặc tự quét)."""
        tools = self.index_tools
        root = repos[0].parent
        graph, source = None, ""
        if graph_file := ctx.file("graph"):
            try:
                raw = json.loads(graph_file.read_text(encoding="utf-8"))
            except (ValueError, UnicodeDecodeError) as e:
                raise input_invalid(
                    "INPUT-002",
                    "graph.json không phải JSON hợp lệ",
                    user_action=replace_input(
                        "graph",
                        "Tải lại graph.json",
                        "Tệp graphify-out/graph.json của graphify.",
                    ),
                ) from e
            graph, files = tools.normalize_graph(raw, root, repos)
            source = "graph của lệnh"
            if not files:
                log.warning(
                    "doisoat.graph.unmatched",
                    "graph.json không khớp tệp nào trong kho: tự lập chỉ mục",
                )
                graph = None
        if graph is None and self.options.get("graphify"):
            found = [
                g
                for repo in repos
                if (
                    g := tools.run_graphify(
                        repo, int(self.options.get("graphify_timeout_s", 900))
                    )
                )
            ]
            if found:
                graph, _ = tools.normalize_graph(tools.merge(found), root, repos)
                source = "graphify"
        if graph is None:
            graph = tools.build_graph(
                root, repos, int(self.options.get("max_file_bytes", 1_000_000))
            )
            source = "tự quét"
        ctx.check()
        path = ctx.work / "graph.json"
        path.write_text(json.dumps(graph, ensure_ascii=False), encoding="utf-8")
        idx = self.ds.CodeIndex(path, root)
        if not idx.files:
            raise input_invalid(
                "INPUT-002",
                "Không tìm thấy tệp mã nguồn đọc được trong kho",
                user_action=replace_input(
                    "code",
                    "Chọn đúng kho mã nguồn",
                    "Kho cần có tệp mã (.java, .js, .py, .cs, .sql...).",
                ),
            )
        ctx.progress(
            "read_completed",
            f"Đã lập chỉ mục {len(idx.nodes)} symbol trong {len(idx.files)} tệp ({source})",
        )
        return idx

    # ---------- SRS ↔ code ----------
    def _match_code(
        self,
        ctx: RunContext,
        llm: RunLlm,
        srs: list[dict[str, Any]],
        idx: Any,
        glossary: str,
        workers: int,
    ) -> list[dict[str, Any]]:
        """match_code của skill cho từng yêu cầu; lỗi AI của một yêu cầu -> Chưa chấm."""
        ds = self.ds
        lookup = NoUnmapped(idx)  # "code chưa map" tính một lần cho cả lượt
        total, done, lock = len(srs), [0], threading.Lock()

        def one(req: dict[str, Any]) -> dict[str, Any]:
            llm.stop_if_fatal()
            ctx.check()
            if NFR.match(str(req.get("title") or "")):
                row = {
                    "srs_id": req["id"],
                    "status": NONE,
                    "evidence": [],
                    "evidence_ok": False,
                    "note": "Phi chức năng - chuyển kiểm thử.",
                    "rule": "nfr",
                }
            else:
                try:
                    row = ds.match_code(llm, [req], lookup, glossary, 1)["rows"][0]
                except (AgentError, Canceled):
                    raise
                except ctx.env.auth_errors:
                    raise
                except (
                    Exception
                ) as e:  # AI lỗi sau khi đã thử lại: chỉ hỏng yêu cầu này
                    log.warning(
                        "doisoat.requirement.failed",
                        "Không chấm được một yêu cầu",
                        srs_id=req["id"],
                        error_type=type(e).__name__,
                    )
                    row = {
                        "srs_id": req["id"],
                        "status": NONE,
                        "evidence": [],
                        "evidence_ok": False,
                        "note": "AI không trả được kết luận cho yêu cầu này; cần người đối soát.",
                        "agent_error": True,
                    }
            with lock:
                done[0] += 1
                ctx.progress(
                    "scoring_progress",
                    f"Đã đối soát {done[0]}/{total} yêu cầu SRS",
                    done[0],
                    total,
                )
            return row

        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(one, srs))

    # ---------- đầu ra ----------
    def _srs_item(
        self, ctx: RunContext, req: dict[str, Any], row: dict[str, Any] | None, idx: Any
    ) -> dict[str, Any]:
        """Một yêu cầu SRS -> ItemResult (row None: không có kho mã, Chưa xét)."""
        mask = ctx.mask
        doc_ev = quote_evidence(ctx, "srs", req)
        if row is None:
            return {
                "criterionCode": req["id"],
                "verdict": "not_reviewed",
                "source": "rule",
                "reason": f"Chưa xét: lệnh không có kho mã nguồn. {req.get('title', '')}"[
                    :4000
                ],
                "evidence": doc_ev,
                "evidenceGrade": "C",
                "missingInputs": [
                    {
                        "inputKey": "code",
                        "label": "Mã nguồn",
                        "reason": "Cần kho mã nguồn để đối soát yêu cầu SRS với code",
                    }
                ],
            }
        status = row.get("status") or NONE
        verdict = VERDICTS.get(status, "needs_human")
        note = mask(str(row.get("note") or ""))
        code_ev = [
            {
                "docRef": "code",
                "location": f"{e['file']}:{e['line_start']}-{e['line_end']}"[:300],
                "quote": mask(snippet(idx, e))[:2000] or e["file"],
                "citationValid": True,
            }
            for e in row.get("evidence") or []
        ]
        evidence = code_ev + doc_ev
        if verdict in ("pass", "fail") and not code_ev:
            # Thiếu: không có dòng code nào làm căn cứ; ghi điều đã tìm
            evidence = [
                {
                    "docRef": "code",
                    "location": "Kho mã nguồn (tìm theo từ khoá của yêu cầu)",
                    "quote": note[:2000] or "Không tìm thấy code hiện thực",
                    "citationValid": False,
                }
            ] + doc_ev
        if row.get("agent_error"):
            source = "human_pending"
        elif row.get("rule") or str(row.get("note") or "").startswith(NO_CANDIDATE):
            source = "rule"  # không gọi AI: [NFR], hoặc không có code ứng viên
        else:
            source = "ai"
        item: dict[str, Any] = {
            "criterionCode": req["id"],
            "verdict": verdict,
            "source": source,
            "reason": f"{status}. {note}"[:4000],
            "redLight": status == CONF,
            "evidenceGrade": "B" if code_ev else "C",
            "evidence": evidence,
        }
        if verdict == "fail":
            item["fixSuggestion"] = fix_suggestion(status, row, note)[:4000]
        if verdict == "needs_human":
            item["needsHumanDetail"] = {
                "decisionNeeded": f"Kết luận yêu cầu {req['id']}: {req.get('title', '')}"[
                    :1000
                ],
                "documentSays": mask(
                    str(req.get("quote") or req.get("description") or "")
                )[:2000]
                or "Không có trích dẫn",
                "unclear": note[:1000] or "Agent không đủ căn cứ",
                "suggestion": (
                    "Chuyển kiểm thử phi chức năng"
                    if row.get("rule") == "nfr"
                    else "Đối chiếu code (dẫn chứng nếu có) với yêu cầu rồi chốt kết luận"
                ),
            }
        return item

    @staticmethod
    def _urd_item(
        ctx: RunContext,
        feat: dict[str, Any],
        row: dict[str, Any],
        titles: dict[str, str],
    ) -> dict[str, Any]:
        """Một tính năng URD (kết quả match_docs) -> ItemResult."""
        status = row.get("status") or NONE
        verdict = VERDICTS.get(status, "needs_human")
        note = ctx.mask(str(row.get("note") or ""))
        ids = list(row.get("srs_ids") or [])
        evidence = quote_evidence(ctx, "urd", feat)
        if ids:
            evidence.append(
                {
                    "docRef": "srs",
                    "location": f"SRS {', '.join(ids)}"[:300],
                    "quote": ctx.mask(
                        "; ".join(f"{i}: {titles.get(i, '')}" for i in ids)
                    )[:2000],
                    "citationValid": True,
                }
            )
        if verdict in ("pass", "fail") and not evidence:
            evidence = [
                {
                    "docRef": "srs",
                    "location": "SRS (cả tài liệu)",
                    "quote": note[:2000] or "Không có yêu cầu SRS tương ứng",
                    "citationValid": False,
                }
            ]
        item: dict[str, Any] = {
            "criterionCode": feat["id"],
            "verdict": verdict,
            "source": "ai",
            "reason": f"{status}. {note}"[:4000],
            "redLight": status == CONF,
            "evidenceGrade": "B" if ids else "C",
            "evidence": evidence,
        }
        if verdict == "fail":
            item["fixSuggestion"] = (
                f"Bổ sung / sửa SRS cho tính năng URD {feat['id']}: {note}"
            )[:4000]
        if verdict == "needs_human":
            item["needsHumanDetail"] = {
                "decisionNeeded": f"Kết luận tính năng URD {feat['id']}: {feat.get('title', '')}"[
                    :1000
                ],
                "documentSays": ctx.mask(
                    str(feat.get("quote") or feat.get("description") or "")
                )[:2000]
                or "Không có trích dẫn",
                "unclear": note[:1000] or "Agent không đủ căn cứ",
                "suggestion": "Đối chiếu URD với SRS rồi chốt kết luận",
            }
        return item

    def _artifacts(
        self,
        ctx: RunContext,
        urd: list[dict[str, Any]] | None,
        srs: list[dict[str, Any]],
        docs: dict[str, Any] | None,
        code: dict[str, Any] | None,
    ) -> dict[str, Artifact]:
        """Ma trận Excel của skill (write_report) và tóm tắt Markdown."""
        out = ctx.work / "ket_qua"
        out.mkdir(parents=True, exist_ok=True)
        xlsx = self.ds.write_report(out, urd, srs, docs, code)
        summary = summarize(self.ds, srs, docs, code)
        return {
            "artifact-1": Artifact(xlsx.read_bytes(), XLSX),
            "artifact-2": Artifact.text(ctx.mask(summary)),
        }


# ---------- LLM của lượt ----------
class RunLlm:
    """`ctx.llm` với giao diện `call(user, tool, schema) -> dict` của doisoat.LLM.

    Structured output (`with_structured_output(method="json_schema")`: ChatAnthropic ->
    output_config.format, ClaudeCliChatModel -> --json-schema). Mỗi luồng một bản sao
    model (ClaudeCliChatModel giữ usage của lần gọi cuối). Lỗi tạm thời: thử lại
    `RETRIES` lần. Lỗi không cứu được (thiếu kết nối AI, khoá sai, huỷ): ghi lại để mọi
    luồng dừng, rồi ném cho TaskExecutor (AGT-004, AGT-003...).
    """

    def __init__(self, ctx: RunContext, system: str) -> None:
        """ctx: lượt đang chạy; system: system prompt của skill (doisoat.SYSTEM)."""
        self.ctx = ctx
        self.system = system
        self.local = threading.local()
        self.lock = threading.Lock()
        self.fatal: BaseException | None = None
        self.calls = 0
        self.failed = 0

    def _model(self) -> Any:
        """Model riêng của luồng hiện tại."""
        model = getattr(self.local, "llm", None)
        if model is None:
            with self.lock:  # ctx.llm dựng một lần
                base = self.ctx.llm
            if base is None:
                raise internal("Agent chưa có model để gọi AI (agent.model: offline)")
            model = self.local.llm = own_llm(base)
        return model

    def stop_if_fatal(self) -> None:
        """Một luồng đã gặp lỗi không cứu được: các luồng khác dừng theo."""
        if self.fatal is not None:
            raise self.fatal

    def call(self, user: str, tool: str, schema: dict[str, Any]) -> dict[str, Any]:
        """Một câu hỏi, câu trả lời dict theo `schema`."""
        last: BaseException | None = None
        for _ in range(RETRIES + 1):
            self.stop_if_fatal()
            self.ctx.check()
            try:
                runnable = self._model().with_structured_output(
                    strict_schema(schema, tool), method="json_schema"
                )
                data = runnable.invoke([("system", self.system), ("human", user)])
            except (AgentError, Canceled) as e:
                self.fatal = e
                raise
            except self.ctx.env.auth_errors as e:
                self.fatal = e
                raise
            except Exception as e:  # mạng, quá tải, JSON sai schema: thử lại
                last = e
                continue
            if hasattr(data, "model_dump"):
                data = data.model_dump()
            if isinstance(data, dict):
                with self.lock:
                    self.calls += 1
                return data
            last = ValueError("AI không trả JSON theo schema")
        with self.lock:
            self.failed += 1
        raise RuntimeError(
            f"Gọi AI thất bại sau {RETRIES + 1} lần: {type(last).__name__}"
        )

    def raise_if_all_failed(self) -> None:
        """Có gọi AI mà không lần nào thành công: lỗi của agent, nền tảng thử lại."""
        self.ctx.check()
        if self.failed and not self.calls:
            raise internal("Mọi lời gọi AI đều lỗi", retryable=True)


def own_llm(llm: Any) -> Any:
    """Bản sao riêng cho một luồng: ClaudeCliChatModel giữ usage của lần gọi cuối trong
    bộ gọi CLI, dùng chung giữa các luồng thì usage bị gán nhầm."""
    from skillops.claude_cli import ClaudeCliChatModel

    if isinstance(llm, ClaudeCliChatModel):
        llm = llm.model_copy()
        llm.model_post_init(None)  # dựng lại bộ gọi CLI riêng cho bản sao
    return llm


def strict_schema(schema: dict[str, Any], tool: str) -> dict[str, Any]:
    """Schema của skill cho structured output: có title (tên công cụ của skill), mọi
    object `additionalProperties: false` (Messages API đòi)."""
    out = copy.deepcopy(schema)

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object":
                node.setdefault("additionalProperties", False)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(out)
    out.setdefault("title", tool)
    out.setdefault("description", "Ghi kết quả phân tích.")
    return out


def serialize_progress(ctx: RunContext) -> None:
    """Callback tiến độ / usage gửi lần lượt khi nhiều luồng cùng gọi LLM (usage cộng
    dồn không được giảm). Gọi trước khi dùng ctx.llm."""
    lock = threading.RLock()
    for name in ("progress", "report_usage"):
        send = getattr(ctx, name)

        def locked(*args: Any, _send: Any = send, **kwargs: Any) -> None:
            with lock:
                _send(*args, **kwargs)

        setattr(ctx, name, locked)


class NoUnmapped:
    """CodeIndex cho match_code từng yêu cầu: không tính "code chưa map" mỗi lần gọi
    (agent tính một lần cho cả lượt)."""

    by_file: dict[str, list[dict[str, Any]]] = {}

    def __init__(self, idx: Any) -> None:
        """idx: CodeIndex thật."""
        self._idx = idx

    def __getattr__(self, name: str) -> Any:
        """Mọi thứ khác lấy từ CodeIndex thật."""
        return getattr(self._idx, name)


# ---------- tiện ích ----------
def file_format(declared: str, entry: dict[str, Any] | None, path: Path) -> str:
    """Đuôi tệp theo thứ tự tin cậy: `format` của lệnh, đuôi của `name`, đuôi tệp đã tải,
    chữ ký đầu tệp (BE có thể gửi tên không đuôi)."""
    known = {f for formats in FORMATS.values() for f in formats}
    candidates = [
        f".{declared.strip().lower().lstrip('.')}" if declared else "",
        Path(str((entry or {}).get("name") or "")).suffix.lower(),
        path.suffix.lower(),
    ]
    for fmt in candidates:
        if fmt in known:
            return fmt
    return sniff(path) or next((c for c in candidates if c), "")


def sniff(path: Path) -> str:
    """Đuôi tệp theo nội dung: PDF, .docx, JSON, văn bản UTF-8 (.md)."""
    import zipfile

    head = path.read_bytes()[:4096]
    if head.startswith(b"%PDF"):
        return ".pdf"
    if head.startswith(b"PK"):
        try:
            names = set(zipfile.ZipFile(path).namelist())
        except zipfile.BadZipFile:
            return ""
        return ".docx" if "word/document.xml" in names else ""
    try:
        text = head.decode("utf-8").lstrip()
    except UnicodeDecodeError:
        return ""
    if text.startswith(("[", "{")):
        return ".json"
    return ".md" if text else ""


def json_items(path: Path, prefix: str) -> list[dict[str, Any]]:
    """srs.json / urd.json đã tách (mảng, {"items": [...]} hoặc {"rows": [...]})."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise input_invalid("INPUT-002", "Tệp .json không phải JSON hợp lệ") from e
    if isinstance(data, dict):
        data = data.get("items") or data.get("rows") or []
    if not isinstance(data, list):
        raise input_invalid("INPUT-002", "Tệp .json phải là danh sách yêu cầu")
    items, seen = [], set()
    for n, raw in enumerate(data, 1):
        if not isinstance(raw, dict):
            continue
        rid = str(
            raw.get("id")
            or raw.get("srs_id")
            or raw.get("urd_id")
            or f"{prefix}-{n:03d}"
        )
        rid = ID_SAFE.sub("_", rid)[:32]
        if rid in seen:
            continue
        seen.add(rid)
        title = str(raw.get("title") or "")
        items.append(
            {
                **raw,
                "id": rid,
                "ref": str(raw.get("ref") or ""),
                "title": title,
                "description": str(raw.get("description") or raw.get("quote") or title),
                "section": str(raw.get("section") or ""),
                "quote": str(raw.get("quote") or ""),
                "keywords": [str(k) for k in raw.get("keywords") or []],
                "quote_ok": bool(raw.get("quote_ok", False)),
            }
        )
    return items


def split_opt(value: Any) -> list[str]:
    """ "a, b" -> ["a", "b"]."""
    return [p.strip() for p in str(value or "").split(",") if p.strip()]


def select(srs: list[dict[str, Any]], options: dict[str, Any]) -> list[dict[str, Any]]:
    """Yêu cầu SRS theo ma-yeu-cau, phan-he (không phân biệt hoa / thường)."""
    ids = {i.lower() for i in split_opt(options.get("ma-yeu-cau"))}
    mods = [m.lower() for m in split_opt(options.get("phan-he"))]
    out = srs
    if ids:
        out = [
            s
            for s in out
            if s["id"].lower() in ids or str(s.get("ref") or "").lower() in ids
        ]
    if mods:
        out = [
            s for s in out if any(m in str(s.get("module") or "").lower() for m in mods)
        ]
    if (ids or mods) and not out:
        raise invalid_command(
            "Không có yêu cầu SRS nào khớp ma-yeu-cau / phan-he của lệnh"
        )
    return out


def quote_evidence(
    ctx: RunContext, key: str, req: dict[str, Any]
) -> list[dict[str, Any]]:
    """Trích dẫn tài liệu của yêu cầu (nếu có)."""
    quote = str(req.get("quote") or "").strip()
    if not quote:
        return []
    where = f"{key.upper()} {req.get('section') or ''}".strip()
    return [
        {
            "docRef": key,
            "location": where[:300],
            "quote": ctx.mask(quote)[:2000],
            "citationValid": bool(req.get("quote_ok")),
        }
    ]


def snippet(idx: Any, e: dict[str, Any]) -> str:
    """Các dòng code của một dẫn chứng (có số dòng)."""
    lines = (idx.files.get(e["file"]) if idx is not None else None) or []
    a, b = int(e["line_start"]), int(e["line_end"])
    return "\n".join(
        f"{i:>5}| {lines[i - 1]}" for i in range(a, min(b, len(lines)) + 1)
    )


def fix_suggestion(status: str, row: dict[str, Any], note: str) -> str:
    """Gợi ý sửa cho kết luận không đạt."""
    diffs = [
        f"SRS: {c.get('srs_detail')} → Code: {c.get('code_behavior')}"
        for c in row.get("contradictions") or []
        if c.get("srs_detail")
    ]
    if status == CONF and diffs:
        return "Sửa code (hoặc cập nhật SRS nếu SRS đã cũ) cho khớp: " + "; ".join(
            diffs[:5]
        )
    if status == MISS:
        return (
            "Hiện thực yêu cầu; nếu code đã có, bổ sung từ khoá (keywords) của yêu cầu "
            "để agent tìm thấy rồi chạy lại. " + note
        )
    return "Bổ sung phần còn thiếu so với SRS: " + note


def summarize(
    ds: Any,
    srs: list[dict[str, Any]],
    docs: dict[str, Any] | None,
    code: dict[str, Any] | None,
) -> str:
    """Tóm tắt Markdown theo mẫu báo cáo của SKILL.md (bước 6, 7)."""
    lines = ["# Tóm tắt đối soát", ""]
    order = [OK, PART, MISS, CONF, NONE]
    if docs:
        c = Counter(r["status"] for r in docs["rows"])
        lines.append(
            f"- URD ↔ SRS ({len(docs['rows'])} tính năng): "
            + " · ".join(f"{s} {c[s]}" for s in order)
            + f" · Ngoài phạm vi {len(docs.get('srs_extra') or [])}"
        )
    if code:
        rows = code["rows"]
        c = Counter(r["status"] for r in rows)
        lines.append(
            f"- SRS ↔ Code ({len(rows)} yêu cầu): "
            + " · ".join(f"{s} {c[s]}" for s in order)
        )
        by_id = {s["id"]: s for s in srs}
        lines += [
            "",
            "## Đánh giá theo phân hệ",
            "",
            "| Phân hệ | Mức | Khớp / tổng |",
            "|---|---|---|",
        ]
        mods: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            mods.setdefault(ds.mod_of(by_id.get(r["srs_id"], {})), []).append(r)
        for mod, rs in mods.items():
            basis = Counter(r["status"] for r in rs)
            level = ds.verdict(len(rs), basis, basis[CONF], basis[MISS])
            lines.append(f"| {mod} | {level} | {basis[OK]}/{len(rs)} |")
        worst = [r for r in rows if r["status"] == CONF] + [
            r for r in rows if r["status"] == MISS
        ]
        if worst:
            lines += ["", "## Đáng chú ý nhất", ""]
            for r in worst[:10]:
                title = by_id.get(r["srs_id"], {}).get("title", "")
                lines.append(
                    f"- **{r['srs_id']}** {title} ({r['status']}): {str(r.get('note') or '')[:300]}"
                )
        review = sum(1 for r in rows if r["status"] != OK)
        lines += ["", f"Cần người rà: {review} yêu cầu không phải Khớp."]
    lines += [
        "",
        "Giới hạn: SRS chưa cập nhật theo change request thì nhiều dòng lệch là do tài liệu cũ; "
        "Thiếu có thể do từ khoá chưa đúng, cần rà tay.",
    ]
    return "\n".join(lines) + "\n"
