# Xử lý sự cố

| Hiện tượng | Nguyên nhân | Cách xử lý |
|---|---|---|
| `ImportError: DLL load failed ... An Application Control policy has blocked this file` | Windows Smart App Control / App Control chặn file `.pyd` chưa ký của một số gói (đã gặp: `uuid_utils`, `meteorjson`, `jiter`) | Tốt nhất: chạy trên máy/container Linux, hoặc nhờ IT cho phép thư mục venv. Tạm thời: thay gói bị chặn bằng bản pure-Python trong venv (xem bên dưới) |
| Mọi tiêu chí LLM thành `NEEDS_REVIEW`, cờ `agent_error`, lý do `UnicodeEncodeError: 'charmap' codec ...` | Bản code cũ gọi `claude -p` bằng codepage hệ thống trên Windows | Bản trong skill đã sửa (`encoding="utf-8"` trong `scripts/src/agents/llm.py`). Nếu gặp lại: kiểm tra mình đang chạy đúng bản code của skill |
| `Không tìm thấy Claude Code CLI` | `claude` không nằm trong PATH | Đặt `CLAUDE_CLI_PATH` tới file `claude`/`claude.exe`. Bản đi kèm extension VS Code: `~/.vscode/extensions/anthropic.claude-code-<phiên bản>/resources/native-binary/claude.exe` |
| `claude -p lỗi ...` (chưa đăng nhập / hết phiên) | | `claude auth login`, kiểm tra `claude auth status` |
| `claude -p lỗi ...` (hết hạn mức gói) | | Đợi hạn mức đặt lại rồi chạy lại đúng lệnh với cùng `--output-dir`: tiêu chí đã chấm được lấy từ cache |
| `TimeoutExpired` | Batch lớn với `claude_cli` | Tăng `CLAUDE_CLI_TIMEOUT_S` hoặc giảm `CHECKLIST_BATCH_SIZE` |
| Báo cáo ghi "N hình chưa đọc nội dung" | Provider `claude_cli` không gửi được ảnh; EMF vector mà máy không có LibreOffice/Inkscape | Dùng `anthropic_api`; cài LibreOffice (`soffice`) hoặc Inkscape, hoặc đặt `SOFFICE_PATH`/`INKSCAPE_PATH` |
| `SIZ-IN-01` thiếu cả 8 tham số, các tiêu chí `SIZ-*-01` thành NEEDS_REVIEW | File sizing không theo mô hình DAU/TPS mà parser hiểu (VD sizing theo người dùng đồng thời + throughput đo) | Không phải lỗi chương trình. Ghi rõ trong báo cáo cho người thẩm định; thêm tên tham số vào `ALIASES` trong `scripts/src/parsers/sizing_parser.py` nếu chỉ khác cách gọi |
| Dòng log UTF-8 bị vỡ trên console Windows | Console dùng cp1252 | `run_audit.py` đã tự chuyển stdout/stderr sang UTF-8; với lệnh khác đặt `PYTHONIOENCODING=utf-8` |

## Thay gói bị Windows chặn bằng bản pure-Python

Chỉ làm trong venv của skill, không sửa code của skill. Cài lại gói thì phải làm lại.

- `uuid_utils` (langchain-core, langsmith chỉ dùng `uuid_utils.compat.uuid7`): tạo gói `uuid_utils/` có hàm
  `uuid7(timestamp=None, nanos=None)` sinh UUIDv7 theo RFC 9562, và `uuid_utils/compat/__init__.py` re-export.
- `meteorjson` (langgraph-sdk, langsmith; API giống `orjson`): tạo gói `meteorjson/` có `dumps(obj, default=None,
  option=None) -> bytes`, `loads`, `JSONDecodeError`, `JSONEncodeError`, `Fragment` và các hằng `OPT_*`, dựa trên
  `json` chuẩn.

Đổi tên thư mục gói gốc (VD `meteorjson` → `../meteorjson_blocked_bak`) trước khi tạo bản thay. Kiểm tra:
`python -c "from src.agents.graph import build_graph"` chạy từ `scripts/`.
