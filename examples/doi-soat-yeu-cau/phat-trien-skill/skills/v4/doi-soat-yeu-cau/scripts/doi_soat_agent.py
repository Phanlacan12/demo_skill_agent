"""Agent A2A của skill doi-soat-yeu-cau: đối soát một SRS với mã nguồn cho một lệnh của
nền tảng.

    agent:
      class: scripts/doi_soat_agent.py:DoiSoatAgent

Đầu vào của lệnh chỉ có hai ô (a2a/agent-card.yaml): `srs` (tệp) và `code` (kho mã).
`review(ctx)` (skillops gọi cho mỗi lệnh), dùng đúng các bước của scripts/doisoat.py:

    đọc       srs: .docx / .pdf / .md / .txt -> read_doc + extract_items (AI), hoặc
              srs.json đã tách (SKILL.md bước 2) -> dùng nguyên, không gọi AI
    chọn      tuỳ chọn phan-he, ma-yeu-cau (không giới hạn số yêu cầu; người vận hành
              đặt trần bằng agent.options.max_requirements nếu cần)
    graph     agent tự chạy `graphify update <kho> --no-cluster` trên từng kho của lượt
              (scripts/chi_muc_code.py: chỉ trích AST, môi trường không có khoá API)
              -> CodeIndex
    SRS↔code  match_code từng yêu cầu (`agent.options.workers` luồng song song): code
              ứng viên -> AI chấm -> AI kiểm tra ngược (pass 2) -> adversarial_heuristic
              (SKILL.md bước 5.6). Yêu cầu [NFR] không gửi AI: Chưa chấm, chuyển kiểm thử
    đầu ra    ItemResult mỗi yêu cầu SRS (S-xxx), ma trận Excel (artifact-1), tóm tắt
              Markdown (artifact-2)

LLM là `ctx.llm` của lượt (directLlm của lệnh, hoặc model của agent khi eval / serve thử
/ `a2a.llm: agent`), bọc thành `RunLlm` có cùng giao diện `call(user, tool, schema)` với
lớp LLM của doisoat.py. Giao thức A2A, tải tệp, lấy kho, usage, huỷ, ghi khe là việc của
skillops (TaskExecutor).

agent.options: workers (4: số nhóm / yêu cầu đối soát song song), batch_size (6: số yêu
cầu cùng phân hệ chấm trong một lời gọi AI; 1 = từng yêu cầu như match_code của skill),
extract_workers (8: số phần SRS tách song song, mọi phân hệ một đợt), chunk_chars (30000: cỡ mỗi phần gửi AI khi tách), graphify (true; false = tự quét symbol, chỉ dùng cho test /
CI không có graphify), graphify_cli ("graphify"), graphify_timeout_s (900), graphify_max_file_bytes (1500000:
tệp lớn hơn / *.min.js bị bỏ trước graphify), repo_sparse
(true: khi clone chỉ tải tệp khớp CODE_PATHS / repo_paths), repo_paths.

Kho mã, graph, kết quả trung gian nằm trong thư mục của lượt (skillops tạo, xoá khi lượt
xong); bật không gian tạm riêng cho tiến trình bằng `a2a.workspace` / `a2a.work_dir` /
`a2a.min_free_gb` trong file project (skillops/a2a/workspace.py).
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
FORMATS = {"srs": (".docx", ".pdf", ".md", ".txt", ".json")}
NAMES = {"srs": "SRS"}
OK, PART, MISS, CONF, NONE = "Khớp", "Khớp một phần", "Thiếu", "Mâu thuẫn", "Chưa chấm"
VERDICTS = {OK: "pass", PART: "fail", MISS: "fail", CONF: "fail", NONE: "needs_human"}
NFR = re.compile(r"^\s*\[NFR\]", re.IGNORECASE)
NO_CANDIDATE = "Không tìm thấy code ứng viên"  # ghi chú của match_code khi không gọi AI
# claude -p không nạp settings, CLAUDE.md, MCP, hook của máy chạy agent (như doc-audit):
# mỗi lời gọi cô lập, không chậm vì khởi động MCP của người dùng
CLI_ISOLATION = [
    "--setting-sources",
    "",
    "--strict-mcp-config",
    "--settings",
    '{"disableAllHooks": true}',
]
ID_SAFE = re.compile(r"[^\w.\-]")
RETRIES = 2
SPLIT_DEPTH = 2  # một phần SRS AI không tách được: chia đôi tối đa 2 lần
# cách lấy JSON từ model, theo thứ tự ưu tiên (RunLlm tự chuyển khi model không hỗ trợ)
METHODS = ("json_schema", "function_calling", "text")
MAX_MISS_SHOWN = 10  # số yêu cầu Thiếu liệt kê trong tóm tắt (Mâu thuẫn: liệt kê hết)
DEFAULT_LIMIT = 400
# tệp cần lấy từ kho (mẫu kiểu gitignore): mã nguồn graphify đọc được + tệp giao diện,
# cấu hình mà yêu cầu SRS hay nhắc tới. Bỏ .jar, ảnh, báo cáo .jasper... (phần nặng
# của kho): clone chỉ tải nội dung các tệp khớp (agent.options.repo_paths ghi đè)
CODE_PATHS = tuple(
    f"*.{ext}"
    for ext in (
        "java kt scala cs go py rb php js jsx mjs cjs ts tsx vue jsp html htm cshtml "
        "sql pls pkb pks prc fnc xml properties"
    ).split()
)


class DoiSoatAgent(BaseAgent):
    """Đối soát SRS ↔ mã nguồn (xem docstring của module)."""

    # ---------- thành phần của skill ----------
    @cached_property
    def ds(self) -> Any:
        """scripts/doisoat.py CỦA VERSION NÀY."""
        return self.load_script("doisoat.py")

    @cached_property
    def index_tools(self) -> Any:
        """scripts/chi_muc_code.py: chạy graphify, chuẩn hoá graph."""
        return self.load_script("chi_muc_code.py")

    @cached_property
    def ai(self) -> Any:
        """scripts/chuan_hoa_ai.py: ép câu trả lời của AI về đúng schema (mọi model)."""
        return self.load_script("chuan_hoa_ai.py")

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
                extra_args=CLI_ISOLATION,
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
        """Đối soát một SRS với mã nguồn."""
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
        if self.options.get("repo_sparse", True):
            paths = self.options.get("repo_paths") or CODE_PATHS
            ctx.repo_paths = tuple(str(p) for p in paths)
        if not ctx.cmd.repositories:  # kiểm ngay trên lệnh, không cần clone
            raise input_invalid(
                "INPUT-001",
                "Thiếu kho mã nguồn để đối soát với SRS",
                user_action=replace_input(
                    "code",
                    "Chọn kho mã nguồn",
                    "Kho mã nguồn bắt buộc, cùng phiên bản với SRS.",
                ),
            )
        llm = RunLlm(ctx, self.ds.SYSTEM, self.ai)

        # HAI LUỒNG SONG SONG từ đầu lượt:
        #   luồng mã nguồn (nền): clone kho -> graphify -> CodeIndex
        #   luồng SRS (chính)   : tải SRS -> AI tách yêu cầu
        bg = ThreadPoolExecutor(max_workers=1, thread_name_prefix="doisoat-code")
        graph_job = bg.submit(lambda: self._index(ctx, ctx.repos))
        try:
            srs_all, scoped = self._requirements(ctx, srs_file, llm)
        except BaseException:
            bg.shutdown(wait=False, cancel_futures=True)
            raise
        # đã cắt SRS theo phan-he thì mọi yêu cầu thuộc phân hệ đó: không lọc lại
        srs = select(srs_all, {**ctx.options, "phan-he": ""} if scoped else ctx.options)
        # trần nội bộ của người vận hành (agent.options.max_requirements, 0 = không giới hạn);
        # BE không còn tham số giới hạn số yêu cầu (card 1.0.3)
        cap = int(self.options.get("max_requirements", 0) or 0)
        if cap and len(srs) > cap:
            raise too_many(srs, cap)
        ctx.progress("read_completed", f"Đã tách {len(srs_all)} yêu cầu SRS")

        try:
            idx = graph_job.result()
        finally:
            bg.shutdown(wait=False)
        ctx.progress("scoring_started", f"Đối soát {len(srs)} yêu cầu SRS ↔ code")
        rows = self._match_code(ctx, llm, srs, idx, "", workers)
        if self.post is not None:
            rows, _ = self.post.run_adversarial(rows)
        code = {"rows": rows, "unmapped": self.ds.find_unmapped(idx, rows)}
        llm.raise_if_all_failed()

        items = [self._srs_item(ctx, req, row, idx) for req, row in zip(srs, rows)]
        artifacts = self._artifacts(ctx, srs, code)
        log.info(
            "doisoat.done",
            "Xong lượt",
            srs=len(srs),
            items=dict(Counter(i["verdict"] for i in items)),
            llm_calls=ctx.usage.calls,
            llm_failed=ctx.usage.failed,
        )
        return ReviewResult(items, artifacts=artifacts)

    # ---------- đầu vào ----------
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

    def _requirements(
        self, ctx: RunContext, path: Path, llm: RunLlm
    ) -> tuple[list[dict[str, Any]], bool]:
        """Yêu cầu SRS (S-xxx) của tài liệu; True nếu đã cắt theo phan-he.

        Như khi chạy skill trong Claude Code (references/chia-phan-he.md): có phan-he thì
        chỉ tách yêu cầu trong mục "PHÂN HỆ <tên>" của SRS, không tách cả tài liệu. Mỗi
        phần gửi AI tối đa `chunk_chars` ký tự, `extract_workers` phần song song.
        """
        path = self._local(ctx, "srs", path)
        if path.suffix == ".json":
            return self._non_empty(json_items(path, "S")), False
        text = self._read(ctx, "srs", path)
        names = split_opt(ctx.options.get("phan-he"))
        # không chọn phân hệ: vẫn tách theo từng mục "PHÂN HỆ ..." (gắn module), phần còn
        # lại (quy tắc chung, phi chức năng) tách như một mục không tên
        sections = all_sections(text)
        if names:
            sections = phan_he_sections(text, names)
            if not sections:
                found = (
                    ", ".join(phan_he_titles(text)[:30])
                    or "(không có tiêu đề PHÂN HỆ ...)"
                )
                raise invalid_command(
                    f"Không thấy mục phân hệ {', '.join(names)} trong SRS. "
                    f"Các phân hệ có trong SRS: {found}"[:1000]
                )
        chunk = int(self.options.get("chunk_chars", 30000))
        workers = max(1, int(self.options.get("extract_workers", 8)))
        size = sum(len(body) for _, body in sections)
        parts = sum(len(self.ds.chunk_text(body, chunk)) for _, body in sections)
        log.info(
            "doisoat.extract",
            "Tách yêu cầu SRS",
            sections=[title[:80] for title, _ in sections],
            chars=size,
            parts=parts,
            workers=workers,
        )
        ctx.progress(
            "read_started",
            f"Tách yêu cầu từ {len(sections)} mục SRS ({size:,} ký tự, {parts} phần)",
        )
        # MỘT đợt: mọi phần của mọi mục phân hệ vào chung một nhóm luồng (không chờ
        # nhau theo mục); mỗi phần gắn phân hệ của mục chứa nó
        tasks = [
            (title, ch)
            for title, body in sections
            for ch in self.ds.chunk_text(body, chunk)
        ]

        def extract(ch: str, depth: int = 0) -> list[dict[str, Any]]:
            """Tách một phần; AI không trả lời được (vd model giới hạn đầu ra nhỏ, câu
            trả lời bị cắt) thì chia đôi phần đó rồi tách lại, tối đa SPLIT_DEPTH lần.
            """
            llm.stop_if_fatal()
            ctx.check()
            try:
                return self.ds.extract_items(llm, ch, "SRS", "S", "", len(ch) + 1, 1)
            except (AgentError, Canceled):
                raise
            except ctx.env.auth_errors:
                raise
            except Exception as e:
                halves = self.ds.chunk_text(ch, len(ch) // 2 + 1)
                if depth >= SPLIT_DEPTH or len(halves) < 2:
                    raise
                log.warning(
                    "doisoat.extract.split",
                    "Không tách được một phần SRS, chia nhỏ rồi tách lại",
                    chars=len(ch),
                    parts=len(halves),
                    error_type=type(e).__name__,
                )
                return [it for h in halves for it in extract(h, depth + 1)]

        def one(task: tuple[str, str]) -> list[dict[str, Any]]:
            title, ch = task
            got = [c for c in (clean_req(it) for it in extract(ch)) if c]
            for it in got:
                if title:
                    it["module"] = title
            return got

        with ThreadPoolExecutor(max_workers=workers) as pool:
            items = [it for got in pool.map(one, tasks) for it in got]
        for n, it in enumerate(items, 1):  # đánh mã lại liên tục qua các mục
            it["id"] = f"S-{n:03d}"
        return self._non_empty(items), bool(names)

    def _non_empty(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Không tách được yêu cầu nào -> INPUT-002."""
        if not items:
            raise input_invalid(
                "INPUT-002",
                "Không tách được yêu cầu nào từ SRS",
                user_action=replace_input(
                    "srs",
                    "Kiểm tra tệp SRS",
                    "Tài liệu cần có mục yêu cầu chức năng; hoặc tải srs.json đã tách.",
                ),
            )
        return items

    # ---------- graph mã nguồn ----------
    def _index(self, ctx: RunContext, repos: list[Path]) -> Any:
        """Agent tự dựng graph: graphify trên từng kho -> CodeIndex."""
        tools = self.index_tools
        root = repos[0].parent
        opts = self.options
        if opts.get("graphify", True):
            ctx.progress("read_started", "Dựng graph mã nguồn bằng graphify")
            graphs = []
            for repo in repos:
                ctx.check()
                pruned = tools.prune_repo(
                    repo, int(opts.get("graphify_max_file_bytes", 1_500_000))
                )
                if pruned:
                    log.info(
                        "doisoat.graphify.pruned",
                        "Bỏ thư viện nén / tệp quá lớn trước khi chạy graphify",
                        repo=repo.name,
                        count=len(pruned),
                        biggest=[f"{n} ({b // 1024} KB)" for n, b in pruned[:5]],
                    )
                graph, error = tools.run_graphify(
                    repo,
                    str(opts.get("graphify_cli") or "graphify"),
                    int(opts.get("graphify_timeout_s", 900)),
                )
                if graph is None:
                    log.error(
                        "doisoat.graphify.failed",
                        "graphify lỗi",
                        repo=repo.name,
                        error=error,
                    )
                    raise internal(f"Không dựng được graph mã nguồn: {error}")
                graphs.append(graph)
            graph, _ = tools.normalize_graph(tools.merge(graphs), root, repos)
            source = "graphify"
        else:
            graph = tools.build_graph(
                root, repos, int(opts.get("max_file_bytes", 1_000_000))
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
        log.info(
            "doisoat.graph",
            "Đã dựng graph mã nguồn",
            source=source,
            repos=len(repos),
            symbols=len(idx.nodes),
            files=len(idx.files),
        )
        ctx.progress(
            "read_completed",
            f"Đã dựng graph {len(idx.nodes)} symbol trong {len(idx.files)} tệp ({source})",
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
        """match_code của skill cho từng yêu cầu (batch_size 1), hoặc chấm theo NHÓM
        (scripts/cham_theo_nhom.py, mặc định 6 yêu cầu cùng phân hệ một lời gọi); mọi nhóm
        chạy song song `workers` luồng; lỗi AI của một nhóm -> các yêu cầu đó Chưa chấm.
        """
        size = max(1, int(self.options.get("batch_size", 6)))
        if size > 1:
            return self._match_groups(ctx, llm, srs, idx, glossary, workers, size)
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

    def _judge(
        self,
        nhom: Any,
        llm: RunLlm,
        group: list[dict[str, Any]],
        idx: Any,
        glossary: str,
        ctx: RunContext,
    ) -> list[dict[str, Any]]:
        """Chấm một nhóm; nhóm lỗi (AI trả lệch, lỗi sau khi đã thử lại) thì chấm lại TỪNG
        yêu cầu một; yêu cầu vẫn lỗi -> Chưa chấm (chỉ hỏng yêu cầu đó, không hỏng lượt).
        """
        try:
            return nhom.judge_group(self.ds, llm, group, idx, glossary, ctx.check)
        except (AgentError, Canceled):
            raise
        except ctx.env.auth_errors:
            raise
        except Exception as e:
            log.warning(
                "doisoat.group.failed",
                "Không chấm được một nhóm yêu cầu, chấm lại từng yêu cầu",
                srs_ids=[r["id"] for r in group],
                error_type=type(e).__name__,
                where=where(e),
            )
        if len(group) == 1:
            return [not_judged(group[0])]
        out = []
        for req in group:
            llm.stop_if_fatal()
            ctx.check()
            try:
                out += nhom.judge_group(self.ds, llm, [req], idx, glossary, ctx.check)
            except (AgentError, Canceled):
                raise
            except ctx.env.auth_errors:
                raise
            except Exception as e:
                log.warning(
                    "doisoat.req.failed",
                    "Không chấm được một yêu cầu",
                    srs_id=req["id"],
                    error_type=type(e).__name__,
                    where=where(e),
                )
                out.append(not_judged(req))
        return out

    def _match_groups(
        self,
        ctx: RunContext,
        llm: RunLlm,
        srs: list[dict[str, Any]],
        idx: Any,
        glossary: str,
        workers: int,
        size: int,
    ) -> list[dict[str, Any]]:
        """Chấm theo nhóm: [NFR] không gọi AI; các yêu cầu còn lại gom nhóm theo phân hệ."""
        nhom = self.load_script("cham_theo_nhom.py")
        rows: dict[str, dict[str, Any]] = {}
        for req in srs:
            if NFR.match(str(req.get("title") or "")):
                rows[req["id"]] = {
                    "srs_id": req["id"],
                    "status": NONE,
                    "evidence": [],
                    "evidence_ok": False,
                    "note": "Phi chức năng - chuyển kiểm thử.",
                    "rule": "nfr",
                }
        todo = nhom.groups([r for r in srs if r["id"] not in rows], size)
        total, done, lock = len(srs), [len(rows)], threading.Lock()

        def one(group: list[dict[str, Any]]) -> list[dict[str, Any]]:
            llm.stop_if_fatal()
            ctx.check()
            got = self._judge(nhom, llm, group, idx, glossary, ctx)
            with lock:
                done[0] += len(group)
                ctx.progress(
                    "scoring_progress",
                    f"Đã đối soát {done[0]}/{total} yêu cầu SRS",
                    done[0],
                    total,
                )
            return got

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for got in pool.map(one, todo):
                for row in got:
                    rows[row["srs_id"]] = row
        log.info(
            "doisoat.groups",
            "Chấm theo nhóm",
            groups=len(todo),
            size=size,
            statuses=nhom.summary(list(rows.values())),
        )
        return [rows[r["id"]] for r in srs]

    # ---------- đầu ra ----------
    def _srs_item(
        self, ctx: RunContext, req: dict[str, Any], row: dict[str, Any], idx: Any
    ) -> dict[str, Any]:
        """Một yêu cầu SRS -> ItemResult."""
        mask = ctx.mask
        doc_ev = quote_evidence(ctx, "srs", req)
        status = row.get("status") or NONE
        verdict = VERDICTS.get(status, "needs_human")
        note = mask(str(row.get("note") or ""))
        code_ev = [
            {
                "docRef": "code",
                "location": clip(f"{e['file']}:{e['line_start']}-{e['line_end']}", 300),
                "quote": clip(mask(snippet(idx, e)), 2000) or e["file"],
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
                    "quote": clip(note, 2000) or "Không tìm thấy code hiện thực",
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
            "reason": clip(f"{status}. {note}", 4000),
            "redLight": status == CONF,
            "evidenceGrade": "B" if code_ev else "C",
            "evidence": evidence,
        }
        if verdict == "fail":
            item["fixSuggestion"] = clip(fix_suggestion(status, row, note), 4000)
        if verdict == "needs_human":
            item["needsHumanDetail"] = {
                "decisionNeeded": clip(
                    f"Kết luận yêu cầu {req['id']}: {req.get('title', '')}", 1000
                ),
                "documentSays": clip(
                    mask(str(req.get("quote") or req.get("description") or "")), 2000
                )
                or "Không có trích dẫn",
                "unclear": clip(note, 1000) or "Agent không đủ căn cứ",
                "suggestion": (
                    "Chuyển kiểm thử phi chức năng"
                    if row.get("rule") == "nfr"
                    else "Đối chiếu code (dẫn chứng nếu có) với yêu cầu rồi chốt kết luận"
                ),
            }
        return item

    def _artifacts(
        self, ctx: RunContext, srs: list[dict[str, Any]], code: dict[str, Any]
    ) -> dict[str, Artifact]:
        """Ma trận Excel của skill (write_report) và tóm tắt Markdown."""
        out = ctx.work / "ket_qua"
        out.mkdir(parents=True, exist_ok=True)
        xlsx = self.ds.write_report(out, None, srs, None, code)
        return {
            "artifact-1": Artifact(xlsx.read_bytes(), XLSX),
            "artifact-2": Artifact.text(ctx.mask(summarize(self.ds, srs, code))),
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

    def __init__(self, ctx: RunContext, system: str, ai: Any = None) -> None:
        """ctx: lượt đang chạy; system: system prompt của skill (doisoat.SYSTEM);
        ai: scripts/chuan_hoa_ai.py (conform, json_from_text) để chạy được mọi model."""
        self.ctx = ctx
        self.system = system
        self.ai = ai
        # cách lấy JSON, thử lần lượt; model không hỗ trợ cách nào thì chuyển cách sau
        # (dùng chung cho cả lượt: một lần biết model không hỗ trợ là đủ)
        self.methods = list(METHODS)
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
        attempts = 0
        while attempts <= RETRIES:
            self.stop_if_fatal()
            self.ctx.check()
            method = self.methods[0]
            try:
                data = self._ask(method, user, tool, schema)
            except (AgentError, Canceled) as e:
                self.fatal = e
                raise
            except self.ctx.env.auth_errors as e:
                self.fatal = e
                raise
            except Exception as e:  # mạng, quá tải, JSON sai schema: thử lại
                last = e
                if unsupported(e) and len(self.methods) > 1:
                    with (
                        self.lock
                    ):  # model không hỗ trợ cách này: đổi cách, không tính lượt
                        if self.methods and self.methods[0] == method:
                            self.methods.pop(0)
                    log.warning(
                        "doisoat.llm.method",
                        "Model không hỗ trợ cách lấy JSON này, chuyển cách khác",
                        method=method,
                        next=self.methods[0],
                        error_type=type(e).__name__,
                    )
                    continue
                attempts += 1
                continue
            if hasattr(data, "model_dump"):
                data = data.model_dump()
            if isinstance(data, dict):
                with self.lock:
                    self.calls += 1
                # mọi model: đủ trường bắt buộc, đúng kiểu, enum hợp lệ trước khi dùng
                return self.ai.conform(data, schema) if self.ai else data
            attempts += 1
            last = ValueError("AI không trả JSON theo schema")
        with self.lock:
            self.failed += 1
        raise RuntimeError(
            f"Gọi AI thất bại sau {RETRIES + 1} lần: {type(last).__name__}"
        )

    def _ask(self, method: str, user: str, tool: str, schema: dict[str, Any]) -> Any:
        """Một lần hỏi theo `method`: json_schema | function_calling (tool use) | text."""
        messages = [("system", self.system), ("human", user)]
        if method != "text":
            runnable = self._model().with_structured_output(
                strict_schema(schema, tool), method=method
            )
            return runnable.invoke(messages)
        if self.ai is None:
            raise ValueError("không có bộ đọc JSON cho câu trả lời dạng chữ")
        ask = (
            f"{user}\n\nChỉ trả về DUY NHẤT một đối tượng JSON (không giải thích) đúng "
            f"JSON Schema sau:\n{json.dumps(schema, ensure_ascii=False)}"
        )
        reply = self._model().invoke([("system", self.system), ("human", ask)])
        content = getattr(reply, "content", reply)
        if isinstance(content, list):  # khối nội dung của Messages API
            content = "".join(
                str(b.get("text", "")) if isinstance(b, dict) else str(b)
                for b in content
            )
        return self.ai.json_from_text(content)

    def raise_if_all_failed(self) -> None:
        """Có gọi AI mà không lần nào thành công: lỗi của agent, nền tảng thử lại."""
        self.ctx.check()
        if self.failed and not self.calls:
            raise internal("Mọi lời gọi AI đều lỗi", retryable=True)


def not_judged(req: dict[str, Any]) -> dict[str, Any]:
    """Dòng Chưa chấm cho một yêu cầu AI không chấm được."""
    return {
        "srs_id": req["id"],
        "status": NONE,
        "evidence": [],
        "evidence_ok": False,
        "note": "AI không trả được kết luận cho yêu cầu này; cần người đối soát.",
        "agent_error": True,
    }


def where(e: BaseException) -> str:
    """Tệp:dòng nơi lỗi xảy ra (khung cuối của traceback) để chẩn đoán qua log."""
    import traceback

    frames = traceback.extract_tb(e.__traceback__)
    if not frames:
        return ""
    last = frames[-1]
    return f"{Path(last.filename).name}:{last.lineno} {last.name}: {str(e)[:200]}"


def unsupported(e: BaseException) -> bool:
    """Lỗi vì model / nhà cung cấp không hỗ trợ cách lấy JSON (không phải lỗi tạm thời):
    chưa hiện thực, hoặc Messages API trả 400 cho output_config / tool."""
    if isinstance(e, (NotImplementedError, TypeError)):
        return True
    status = getattr(e, "status_code", None) or getattr(
        getattr(e, "response", None), "status_code", None
    )
    text = str(e).lower()
    return status == 400 and any(
        k in text
        for k in ("output_config", "json_schema", "output_format", "tool", "schema")
    )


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
        item = clean_req({**raw, "id": rid})
        if item is not None:
            items.append(item)
    return items


def clean_req(raw: Any) -> dict[str, Any] | None:
    """Một yêu cầu đủ trường, đúng kiểu (srs.json, hoặc AI tách ra: model nào cũng có thể
    bỏ trường / trả sai kiểu); không có cả tên lẫn mô tả -> None (bỏ)."""
    if not isinstance(raw, dict):
        return None

    def text(key: str) -> str:
        value = raw.get(key)
        return "" if value is None else str(value).strip()

    title, desc, quote = text("title"), text("description"), text("quote")
    if not (title or desc or quote):
        return None
    words = raw.get("keywords") or []
    if isinstance(words, str):  # "a, b" thay vì ["a", "b"]
        words = re.split(r"[,;\n]", words)
    if not isinstance(words, list):
        words = [words]
    return {
        **raw,
        "id": text("id"),
        "ref": text("ref"),
        "title": title or (desc or quote)[:120],
        "description": desc or quote or title,
        "section": text("section"),
        "quote": quote,
        "keywords": [str(k).strip() for k in words if str(k or "").strip()],
        "quote_ok": bool(raw.get("quote_ok", False)),
    }


HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
PHAN_HE = re.compile(r"^(?:[\dIVXLC]+[.)]?\s*)*phan\s+he\s+", re.IGNORECASE)


def fold(text: str) -> str:
    """Chữ thường, bỏ dấu tiếng Việt (đ -> d), gộp khoảng trắng: để so tên phân hệ."""
    import unicodedata

    text = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", text).strip()


def phan_he_titles(text: str) -> list[str]:
    """Tiêu đề "PHÂN HỆ ..." có trong SRS (để báo khi không tìm thấy)."""
    out = []
    for line in text.splitlines():
        m = HEADING.match(line)
        if m and PHAN_HE.match(fold(m.group(2))):
            out.append(m.group(2))
    return out


def phan_he_sections(text: str, names: list[str]) -> list[tuple[str, str]]:
    """(tiêu đề, nội dung) của các mục phân hệ `names` (xem phan_he_spans)."""
    lines = text.splitlines()
    return [
        (title, "\n".join(lines[a:b])) for title, a, b in phan_he_spans(text, names)
    ]


def phan_he_spans(text: str, names: list[str]) -> list[tuple[str, int, int]]:
    """Các mục SRS của phân hệ `names`: (tiêu đề, nội dung tới tiêu đề cùng cấp kế tiếp).

    Ưu tiên tiêu đề khớp ĐÚNG tên ("PHÂN HỆ DƯỢC" với "Dược"); tên nào không có tiêu đề
    khớp đúng thì lấy các tiêu đề "PHÂN HỆ ..." chứa tên đó (vd "Dược lâm sàng")."""
    lines = text.splitlines()
    heads = []
    for i, line in enumerate(lines):
        m = HEADING.match(line)
        if m:
            heads.append((i, len(m.group(1)), m.group(2)))
    chosen: list[int] = []
    for name in names:
        want = fold(name)
        want = PHAN_HE.sub("", want) or want
        exact = [
            k
            for k, (_, _, title) in enumerate(heads)
            if PHAN_HE.sub("", fold(title)) == want
        ]
        loose = [
            k
            for k, (_, _, title) in enumerate(heads)
            if PHAN_HE.match(fold(title)) and want in fold(title)
        ]
        for k in exact or loose:
            if k not in chosen:
                chosen.append(k)
    out = []
    for k in sorted(chosen):
        start, level, title = heads[k]
        end = next((i for i, lv, _ in heads[k + 1 :] if lv <= level), len(lines))
        out.append(
            (title, start, end)
        )  # dòng [start, end): đúng vị trí tiêu đề, không lẫn mục lục
    return out


def all_sections(text: str) -> list[tuple[str, str]]:
    """Mọi mục "PHÂN HỆ ..." của SRS và phần còn lại ("" ở đầu); không có mục phân hệ
    nào thì [("", cả tài liệu)]."""
    titles = phan_he_titles(text)
    if not titles:
        return [("", text)]
    lines = text.splitlines()
    spans = phan_he_spans(text, titles)
    taken = {i for _, a, b in spans for i in range(a, b)}
    rest = "\n".join(line for i, line in enumerate(lines) if i not in taken)
    sections = [(title, "\n".join(lines[a:b])) for title, a, b in spans]
    return ([("", rest)] if rest.strip() else []) + sections


def too_many(srs: list[dict[str, Any]], limit: int) -> AgentError:
    """TASK-400 khi vượt trần max_requirements, kèm số yêu cầu từng phân hệ và việc cần làm."""
    from skillops.a2a.errors import AgentError as _Err

    by_mod = Counter(str(s.get("module") or "") for s in srs)
    named = [(m, n) for m, n in by_mod.most_common() if m]
    lines = "; ".join(f"{m.title()}: {n}" for m, n in named[:12])
    fits = [m for m, n in named if n <= limit]
    hint = (
        f"Chạy lại với 'Phân hệ cần đối soát' = một phân hệ ≤ {limit} yêu cầu "
        f"(vd {fits[-1].title()}), hoặc nhờ người vận hành nâng trần max_requirements."
        if fits
        else "Chọn mã yêu cầu cụ thể, hoặc nhờ người vận hành nâng trần max_requirements."
    )
    detail = f"SRS có {len(srs)} yêu cầu, vượt trần {limit} yêu cầu một lượt của agent."
    if lines:
        detail += f" Theo phân hệ: {lines}."
    return _Err(
        "invalid_command",
        "TASK-400",
        "score",
        detail,
        user_action={
            "kind": "fix_document",
            "actor": "runner",
            "title": "Chọn phân hệ hoặc tăng Số yêu cầu tối đa",
            "detail": hint[:1000],
            "items": [
                {"location": m.title()[:300], "issue": f"{n} yêu cầu"}
                for m, n in named[:50]
            ],
        },
    )


def clip(text: str, limit: int) -> str:
    """Giữ nguyên văn bản; chỉ khi vượt trần độ dài của hợp đồng (ItemResult) mới cắt, ở
    ranh giới từ, kết thúc bằng "…"."""
    text = str(text or "")
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    space = cut.rfind(" ")
    return (cut[:space] if space > limit * 0.8 else cut).rstrip() + "…"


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
            "location": clip(where, 300),
            "quote": clip(ctx.mask(quote), 2000),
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
            diffs
        )
    if status == MISS:
        return (
            "Hiện thực yêu cầu; nếu code đã có, bổ sung từ khoá (keywords) của yêu cầu "
            "để agent tìm thấy rồi chạy lại. " + note
        )
    return "Bổ sung phần còn thiếu so với SRS: " + note


def summarize(ds: Any, srs: list[dict[str, Any]], code: dict[str, Any]) -> str:
    """Tóm tắt Markdown theo mẫu báo cáo của SKILL.md (bước 6, 7)."""
    order = [OK, PART, MISS, CONF, NONE]
    rows = code["rows"]
    c = Counter(r["status"] for r in rows)
    lines = [
        "# Tóm tắt đối soát SRS ↔ code",
        "",
        f"- SRS ↔ Code ({len(rows)} yêu cầu): "
        + " · ".join(f"{s} {c[s]}" for s in order),
    ]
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
    # mọi Mâu thuẫn + tối đa MAX_MISS_SHOWN yêu cầu Thiếu; ghi chú ĐẦY ĐỦ, không cắt chữ
    conflicts = [r for r in rows if r["status"] == CONF]
    missing = [r for r in rows if r["status"] == MISS]
    if conflicts or missing:
        lines += ["", "## Đáng chú ý nhất", ""]
        for r in conflicts + missing[:MAX_MISS_SHOWN]:
            title = by_id.get(r["srs_id"], {}).get("title", "")
            note = " ".join(str(r.get("note") or "").split())
            lines.append(f"- **{r['srs_id']}** {title} ({r['status']}): {note}")
        if len(missing) > MAX_MISS_SHOWN:
            lines.append(
                f"- … và {len(missing) - MAX_MISS_SHOWN} yêu cầu Thiếu khác: xem sheet "
                "SRS-Code trong ma trận Excel."
            )
    lines += [
        "",
        f"Cần người rà: {sum(1 for r in rows if r['status'] != OK)} yêu cầu không phải Khớp.",
        "",
        "Giới hạn: SRS chưa cập nhật theo change request thì nhiều dòng lệch là do tài liệu cũ; "
        "Thiếu có thể do từ khoá chưa đúng, cần rà tay.",
    ]
    return "\n".join(lines) + "\n"
