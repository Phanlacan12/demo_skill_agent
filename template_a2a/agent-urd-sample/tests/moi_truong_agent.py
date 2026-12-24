"""Môi trường chạy agent cho test: app.py (gốc ghép) đọc môi trường ngay lúc import,
nên module này đặt môi trường khi được import, và test lấy module app qua `nap_app()`
(import app chỉ sau khi môi trường đã đặt xong).
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from types import ModuleType

from urd_agent.llm_envelope import generate_keypair

os.environ["AR_API_KEY"] = "khoa-thu-32-ky-tu-xxxxxxxxxxxxxxxx"
_PRIV = generate_keypair(3072)[0]
_KEYFILE = Path(tempfile.mkdtemp(prefix="urd-key-")) / "agent-llm.pem"
_KEYFILE.write_bytes(_PRIV)
# bật chế độ directLlm (khoá bí mật của agent)
os.environ["AGENT_LLM_PRIVATE_KEY_FILE"] = str(_KEYFILE)
# Claude CLI giả (1.4.0 direct claude_cli): ghi lại argv / token nhận được (calls.jsonl
# cạnh tệp chạy), trả JSON như `claude -p --output-format json`
_CLI_DIR = Path(tempfile.mkdtemp(prefix="urd-cli-"))
_CLI_LOG = _CLI_DIR / "calls.jsonl"
_CLI = _CLI_DIR / "claude"
_CLI.write_text(f"""#!{sys.executable}
import json, os, sys
prompt = sys.stdin.read()
with open({str(_CLI_LOG)!r}, "a") as f:
    f.write(json.dumps({{"argv": sys.argv[1:],
                        "oauth": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"),
                        "apikey": os.environ.get("ANTHROPIC_API_KEY"),
                        "prompt": prompt}}) + "\\n")
print(json.dumps({{"type": "result", "is_error": False, "session_id": "cli-sess-1",
                  "result": "",
                  "structured_output": {{"items": []}},
                  "usage": {{"input_tokens": 7, "output_tokens": 300,
                            "cache_read_input_tokens": 0,
                            "cache_creation_input_tokens": 5000}},
                  "modelUsage": {{"claude-sonnet-5-5": {{}}}},
                  "total_cost_usd": 0.02}}))
""")
_CLI.chmod(0o755)
os.environ["AGENT_CLAUDE_CLI"] = str(_CLI)
# đăng nhập riêng trong môi trường: agent không được dùng
os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = "sk-ant-oat-cua-agent-khong-duoc-lo"


def nap_app() -> ModuleType:
    """Module app.py, import sau khi môi trường ở trên đã đặt xong."""
    import app

    return app
