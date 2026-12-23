"""Chỉ mục mã nguồn cho agent A2A: graph.json cùng khuôn graphify, để `CodeIndex` của
doisoat.py dùng như khi có graph của graphify.

Ba nguồn, theo thứ tự agent thử (scripts/doi_soat_agent.py):

    normalize_graph  graph.json BE gửi kèm lệnh (graphify chạy trên đúng kho mã): đổi
                     source_file về đường dẫn tính theo thư mục chứa các kho của lượt
    run_graphify     graphify trên máy chạy agent (agent.options.graphify: true)
    build_graph      không có hai thứ trên: tự quét symbol bằng biểu thức chính quy
                     (hàm, lớp, thủ tục SQL...), cạnh `contains` (tệp -> symbol) và
                     `calls` (thân symbol gọi tên symbol khác)

Mọi đường dẫn trong graph trả về có dạng "<thư mục kho>/<đường dẫn trong kho>", tính
theo `root` (thư mục chứa các kho), nên `CodeIndex(graph, root)` tìm được tệp.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any

CODE_EXT = {
    ".py": "py",
    ".js": "js",
    ".jsx": "js",
    ".mjs": "js",
    ".cjs": "js",
    ".ts": "js",
    ".tsx": "js",
    ".vue": "js",
    ".jsp": "js",
    ".html": "js",
    ".htm": "js",
    ".cshtml": "js",
    ".php": "js",
    ".java": "jvm",
    ".kt": "jvm",
    ".cs": "jvm",
    ".scala": "jvm",
    ".go": "go",
    ".rb": "rb",
    ".sql": "sql",
    ".pls": "sql",
    ".pkb": "sql",
    ".pks": "sql",
    ".prc": "sql",
    ".fnc": "sql",
    ".xml": "text",
    ".properties": "text",
}
SKIP_DIRS = {
    ".git",
    ".svn",
    "node_modules",
    "bower_components",
    "vendor",
    "dist",
    "build",
    "target",
    "out",
    "__pycache__",
    ".venv",
    "venv",
    "coverage",
    ".idea",
    ".vscode",
    "graphify-out",
}
NOT_NAMES = {
    "if",
    "for",
    "while",
    "switch",
    "catch",
    "return",
    "function",
    "else",
    "new",
    "typeof",
    "do",
    "try",
    "with",
    "elif",
    "constructor",
}
IDENT = r"[A-Za-z_$][\w$]*"
# (biểu thức, là lớp?) theo ngôn ngữ; nhóm 1 là tên
PATTERNS: dict[str, list[tuple[re.Pattern[str], bool]]] = {
    "py": [
        (re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\("), False),
        (re.compile(r"^\s*class\s+([A-Za-z_]\w*)"), True),
    ],
    "js": [
        (re.compile(rf"\bfunction\s*\*?\s+({IDENT})\s*\("), False),
        (
            re.compile(
                rf"\b(?:const|let|var)\s+({IDENT})\s*=\s*(?:async\s+)?"
                rf"(?:function\b|\([^)]*\)\s*=>|{IDENT}\s*=>)"
            ),
            False,
        ),
        (
            re.compile(
                rf"^\s*(?:{IDENT}\.)*({IDENT})\s*[:=]\s*(?:async\s+)?function\b"
            ),
            False,
        ),
        (re.compile(rf"^\s*(?:static\s+|async\s+)*({IDENT})\s*\([^)]*\)\s*\{{"), False),
        (re.compile(rf"\bclass\s+({IDENT})"), True),
    ],
    "jvm": [
        (
            re.compile(r"\b(?:class|interface|enum|record|object)\s+([A-Za-z_]\w*)"),
            True,
        ),
        (re.compile(r"\bfun\s+(?:<[^>]*>\s*)?(?:\w+\.)?([A-Za-z_]\w*)\s*\("), False),
        (
            re.compile(
                r"^\s*(?:@\w+\s+)*(?:(?:public|private|protected|internal|static|final|"
                r"abstract|synchronized|override|virtual|async|sealed|native)\s+)+"
                r"[\w<>\[\],.?\s]*?\b([A-Za-z_]\w*)\s*\("
            ),
            False,
        ),
    ],
    "go": [
        (re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*\("), False),
        (re.compile(r"^\s*type\s+([A-Za-z_]\w*)\s+(?:struct|interface)\b"), True),
    ],
    "rb": [
        (re.compile(r"^\s*def\s+(?:self\.)?([A-Za-z_]\w*[?!]?)"), False),
        (re.compile(r"^\s*(?:class|module)\s+([A-Z]\w*)"), True),
    ],
    "sql": [
        (
            re.compile(
                r"(?i)\bcreate\s+(?:or\s+replace\s+)?(?:procedure|function|trigger)\s+"
                r'(?:[\w"]+\.)?"?([\w$#]+)'
            ),
            False,
        ),
        (
            re.compile(
                r"(?i)\bcreate\s+(?:or\s+replace\s+)?(?:view|table|package(?:\s+body)?)\s+"
                r'(?:[\w"]+\.)?"?([\w$#]+)'
            ),
            True,
        ),
        (re.compile(r"(?i)^\s*(?:procedure|function)\s+([\w$#]+)"), False),
    ],
    "text": [],
}
CALL = re.compile(rf"({IDENT})\s*\(")


def _code_files(repo: Path, max_bytes: int) -> list[Path]:
    """Tệp mã đọc được trong kho (bỏ thư mục build / thư viện, tệp nén, tệp quá cỡ)."""
    out = []
    for path in sorted(repo.rglob("*")):
        rel = path.relative_to(repo)
        if any(p in SKIP_DIRS for p in rel.parts[:-1]) or not path.is_file():
            continue
        if path.is_symlink() or path.suffix.lower() not in CODE_EXT:
            continue
        if path.name.endswith((".min.js", ".bundle.js")):
            continue
        try:
            size = path.stat().st_size
            if size == 0 or size > max_bytes or b"\0" in path.read_bytes()[:4096]:
                continue
        except OSError:
            continue
        out.append(path)
    return out


def _symbols(lines: list[str], lang: str) -> list[tuple[int, str, bool]]:
    """(dòng, tên, là lớp?) của các định nghĩa trong tệp."""
    found = []
    for n, line in enumerate(lines, 1):
        if len(line) > 1000:  # dòng dài: dữ liệu / mã đã nén
            continue
        for rx, is_class in PATTERNS[lang]:
            m = rx.search(line)
            if m and m.group(1) not in NOT_NAMES:
                found.append((n, m.group(1), is_class))
                break
    return found


def build_graph(root: Path, repos: list[Path], max_bytes: int = 1_000_000) -> dict:
    """graph.json tự quét từ các kho (xem docstring của module)."""
    nodes: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    bodies: list[tuple[str, str]] = []  # (id symbol, thân symbol) để tìm lời gọi
    by_name: dict[str, list[str]] = defaultdict(list)
    for repo in repos:
        for path in _code_files(repo, max_bytes):
            sf = path.relative_to(root).as_posix()
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            file_id = f"{sf}::"
            nodes.append(
                {
                    "id": file_id,
                    "label": path.stem,
                    "source_file": sf,
                    "source_location": "L1",
                    "file_type": "code",
                    "_callable": False,
                }
            )
            syms = _symbols(lines, CODE_EXT[path.suffix.lower()])
            for i, (line, name, is_class) in enumerate(syms):
                node_id = f"{sf}::{name}@{line}"
                nodes.append(
                    {
                        "id": node_id,
                        "label": name if is_class else f"{name}()",
                        "source_file": sf,
                        "source_location": f"L{line}",
                        "file_type": "code",
                        "_callable": True,
                        "_callable_class": is_class,
                    }
                )
                links.append(
                    {"source": file_id, "target": node_id, "relation": "contains"}
                )
                by_name[name].append(node_id)
                end = syms[i + 1][0] - 1 if i + 1 < len(syms) else len(lines)
                bodies.append((node_id, "\n".join(lines[line:end])))
    for node_id, body in bodies:
        called = {m.group(1) for m in CALL.finditer(body)}
        for name in called:
            targets = by_name.get(name) or []
            if 0 < len(targets) <= 5:  # tên trùng quá nhiều nơi: không đoán
                for target in targets:
                    if target != node_id:
                        links.append(
                            {"source": node_id, "target": target, "relation": "calls"}
                        )
    return {"directed": True, "nodes": nodes, "links": links, "source": "skill"}


def normalize_graph(graph: dict, root: Path, repos: list[Path]) -> tuple[dict, int]:
    """graph.json của graphify -> source_file tính theo `root`; trả (graph, số tệp tìm
    thấy). Tệp không có trong kho nào bị bỏ (CodeIndex cũng bỏ)."""
    cache: dict[str, str | None] = {}

    def resolve(sf: str) -> str | None:
        if sf in cache:
            return cache[sf]
        parts = Path(sf.replace("\\", "/")).parts
        found = None
        if ".." not in parts and not Path(sf).is_absolute():
            for i in range(len(parts)):  # bỏ dần thư mục đầu: graph dựng ở thư mục cha
                rel = Path(*parts[i:])
                for repo in repos:
                    if (repo / rel).is_file():
                        found = (repo / rel).relative_to(root).as_posix()
                        break
                if found:
                    break
        cache[sf] = found
        return found

    nodes = []
    for n in graph.get("nodes") or []:
        sf = n.get("source_file")
        if n.get("file_type") != "code" or not sf:
            continue
        real = resolve(str(sf))
        if real is not None:
            nodes.append({**n, "source_file": real})
    out = {**graph, "nodes": nodes}
    return out, len({n["source_file"] for n in nodes})


def run_graphify(repo: Path, timeout_s: int = 900) -> dict | None:
    """graphify trên một kho (cần lệnh `graphify` trên máy); None nếu không chạy được."""
    if shutil.which("graphify") is None:
        return None
    try:
        proc = subprocess.run(
            ["graphify", "update", repo.name],
            cwd=repo.parent,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    path = repo / "graphify-out" / "graph.json"
    if proc.returncode != 0 or not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def merge(graphs: list[dict]) -> dict:
    """Gộp graph của nhiều kho (id node đã khác nhau theo đường dẫn)."""
    nodes, links = [], []
    for n, g in enumerate(graphs):
        prefix = f"r{n}:"
        for node in g.get("nodes") or []:
            nodes.append({**node, "id": prefix + str(node["id"])})
        for e in g.get("links") or g.get("edges") or []:
            links.append(
                {
                    **e,
                    "source": prefix + str(e["source"]),
                    "target": prefix + str(e["target"]),
                }
            )
    return {"directed": True, "nodes": nodes, "links": links}
