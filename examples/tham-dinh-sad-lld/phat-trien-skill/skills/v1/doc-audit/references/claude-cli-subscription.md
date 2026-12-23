# Chạy bằng subscription Claude (`claude_cli`)

Trích từ README của repo nguồn.


Chạy bằng gói Claude Pro/Max, không cần API key. Đọc phần **Giới hạn** ở cuối mục này trước khi dùng.

**1. Cài Claude Code và đăng nhập** (một lần)

```bash
npm install -g @anthropic-ai/claude-code
claude auth login              # chọn tài khoản Claude có gói Pro/Max
claude auth status             # cần thấy "loggedIn": true và "authMethod": "claude.ai"
```

**2. Cài project** (cần Python ≥ 3.11; macOS: `brew install python@3.12`)

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

**3. Tạo file `.env`** ở thư mục gốc với nội dung sau, thay cho bước `cp .env.example .env`:

```bash
LLM_PROVIDER=claude_cli
LLM_MODEL=claude-sonnet-5-5
```

Các biến khác dùng giá trị mặc định trong `src/config.py`, MLflow tắt. Nếu vẫn muốn copy từ `.env.example`: đặt
`LLM_PROVIDER=claude_cli`, và để trống `MLFLOW_TRACKING_URI` nếu không chạy server MLflow.

**4. Chạy thử trên bộ mẫu**

```bash
python -m src.main --project Demo --period 2026-H1 \
  --sad samples/sample_project_01/sad.docx \
  --lld samples/sample_project_01/lld.docx \
  --sizing samples/sample_project_01/sizing.xlsx

# Hoặc chấm điểm prompt theo đáp án
python -m src.evaluation.runner --sample sample_project_01 --label "thử prompt mới"
```

**5. Kiểm tra kết quả**: mở `runs/2026-H1_Demo/audit_report.md`. Lời gọi LLM bị lỗi không làm chương trình dừng; các
tiêu chí liên quan chuyển thành `NEEDS_REVIEW`. Liệt kê các lời gọi lỗi:

```bash
grep '"error": "' runs/2026-H1_Demo/llm_calls/*.json    # không in gì = không có lỗi
```

| Hiện tượng | Cách xử lý |
|---|---|
| `Không tìm thấy Claude Code CLI` | Đặt `CLAUDE_CLI_PATH` trong `.env` bằng đường dẫn từ `which claude` |
| `claude -p lỗi …` do chưa đăng nhập hoặc phiên hết hạn | Chạy lại `claude auth login` |
| `claude -p lỗi …` do chạm hạn mức gói | Đợi hạn mức được đặt lại rồi chạy lại đúng lệnh cũ: `src.main` dùng lại kết quả các tiêu chí đã chấm xong (cache) |
| `TimeoutExpired` | Tăng `CLAUDE_CLI_TIMEOUT_S` (mặc định 600 giây) hoặc giảm `CHECKLIST_BATCH_SIZE` |

Muốn dùng ít hạn mức hơn: đặt `LLM_EFFORT=low` hoặc `medium`, chạy `--no-llm` khi chỉ cần kiểm tra lớp deterministic.

**Cách hoạt động:** mỗi lần gọi agent chạy `claude -p` trong một thư mục tạm, không tool, không MCP/hook/settings của máy, không lưu
session, trả kết quả theo JSON schema. `ANTHROPIC_API_KEY` bị loại khỏi môi trường của tiến trình con: nếu để lại,
Claude Code sẽ dùng key đó và tính tiền API thay vì dùng subscription.

> **Giới hạn: đọc trước khi dùng**
> - **Điều khoản:** theo [điều khoản của Claude Code](https://code.claude.com/docs/en/legal-and-compliance),
>   subscription dành cho việc dùng cá nhân thông thường. Sản phẩm hay dịch vụ phải dùng API key. Chỉ dùng
>   `claude_cli` khi **bạn tự chạy trên máy mình**; không dùng cho đợt thẩm định chính thức, không dùng làm dịch vụ
>   cho người khác, không chia sẻ tài khoản.
> - **Dữ liệu:** gói Pro/Max chịu Consumer Terms; dữ liệu có được dùng để huấn luyện hay không phụ thuộc cài đặt
>   "Help improve Claude" của tài khoản. Kiểm tra quy định nội bộ trước khi đưa tài liệu dự án thật vào. `sample_project_01` là dữ liệu tự tạo, không vấn đề. `sample_project_02/sad.docx` là tài liệu nội bộ thật; eval mặc định chạy mọi sample, nên thêm `--sample sample_project_01` nếu chưa được phép gửi tài liệu này đi.
> - **Hạn mức:** mỗi lần thẩm định có khoảng 7 lần gọi với `CHECKLIST_BATCH_SIZE=20` (SAD và LLD mỗi tài liệu 2 batch, sizing 1, cross 1, tóm tắt 1; các batch chạy song song); `--repeat` nhân lên, dễ chạm giới hạn 5 giờ của gói.
> - **Khác API:** không đọc được hình/sơ đồ (báo cáo có ghi số hình chưa đọc); `LLM_MAX_TOKENS`, `LLM_TEMPERATURE` và `PROMPT_CACHE` không có tác dụng; `total_cost_usd` trong `llm_calls/` chỉ là ước tính theo giá API, không phải tiền bị trừ.
