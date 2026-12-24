"""Định danh phiên bản prompt để so sánh kết quả giữa các lần sửa prompt.

- prompt_version: hash của TẤT CẢ template trong prompts.py + toàn bộ checklist
  (knowledge_base/checklists/*.yaml). Sửa bất kỳ chữ nào trong prompt hoặc checklist ->
  version đổi.
- agent_hashes: hash riêng cho prompt thực tế của từng agent (template + COMMON_RULES
  + DOC_TEMPLATE + TASK_TEMPLATE + CRITERION_TEMPLATE + checklist agent đó dùng) -> biết
  chính xác agent nào bị ảnh hưởng bởi một thay đổi.
- checklist_version: hash riêng của các file checklist (đổi tiêu chí mà không đổi prompt
  vẫn nhận ra).
- code_version: git sha, vì sửa validators/parser cũng làm thay đổi kết quả.
"""

import hashlib
import json
import subprocess

from src.agents import prompts
from src.checklist.models import CHECKLIST_DIR, CHECKLIST_FILES
from src.config import ROOT_DIR


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def prompt_manifest() -> dict:
    templates = {
        n: v for n, v in vars(prompts).items() if n.isupper() and isinstance(v, str)
    }
    kb = {
        doc: (CHECKLIST_DIR / f).read_text(encoding="utf-8")
        for doc, f in CHECKLIST_FILES.items()
    }
    shared = "".join(
        templates[k]
        for k in ("COMMON_RULES", "DOC_TEMPLATE", "TASK_TEMPLATE", "CRITERION_TEMPLATE")
    )

    agent_hashes = {
        agent: _sha(templates[tpl] + shared + "".join(kb[d] for d in docs))
        for agent, (tpl, docs) in prompts.AGENT_PROMPTS.items()
    }
    return {
        "prompt_version": _sha(
            json.dumps(
                {"templates": templates, "kb": kb}, sort_keys=True, ensure_ascii=False
            )
        ),
        "checklist_version": _sha(json.dumps(kb, sort_keys=True, ensure_ascii=False)),
        "agent_hashes": agent_hashes,
        "template_hashes": {n: _sha(v) for n, v in templates.items()},
        "checklist_hashes": {CHECKLIST_FILES[d]: _sha(v) for d, v in kb.items()},
        "code_version": git_version(),
        "templates": templates,  # lưu nguyên văn để dựng lại được prompt của run cũ
    }


def git_version() -> str | None:
    """Bản đóng gói skill không có git: dùng scripts/VERSION (phiên bản + commit của
    repo nguồn)."""
    version_file = ROOT_DIR / "VERSION"
    if version_file.exists():
        return version_file.read_text(encoding="utf-8").strip()

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args],
            cwd=ROOT_DIR,
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        ).stdout.strip()

    try:
        sha = git("rev-parse", "--short", "HEAD")
        dirty = git("status", "--porcelain", "--", "src", "knowledge_base")
    except (OSError, subprocess.SubprocessError):
        return None
    return sha + ("-dirty" if dirty else "")
