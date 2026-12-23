# Pipeline và cấu hình

Trích từ README của repo nguồn `agent-document-review`. Lệnh `python -m src.main` trong các ví dụ tương đương
`python scripts/run_audit.py` trong skill (chạy từ thư mục `scripts/` thì lệnh gốc vẫn dùng được).

## Kiến trúc

```
                 ┌──────────── deterministic ────────────┐   ┌──────── LLM (song song, theo batch) ────────┐
file đầu vào ──> parsers ──> preprocess                    ──> sad / lld / sizing / cross_doc agent          ──> aggregate ──> report.json/.md
(.docx/.pdf/     (cây section,  ├ section_present             (mỗi tiêu chí 1 kết quả)                         (verdict, tóm tắt)
 .md/.xlsx)       bảng sizing)  └ sizing (tính lại số)             └─> kiểm chứng trích dẫn bằng code
```

- **Checklist theo mô hình C4** (`knowledge_base/checklists/*.yaml`, xem [knowledge_base/README.md](knowledge_base/README.md)):
  khoảng 90 tiêu chí, mỗi tiêu chí có mã, mức C4 (C1 Context, C2 Container, C3 Component, C4 Code, Deployment,
  xuyên suốt), điều kiện `pass_when`/`fail_when` kiểm được từ chữ trong tài liệu, severity và khuyến nghị cố định.
- **Agent không đi tìm vấn đề tự do**: mỗi lời gọi nhận một danh sách tiêu chí và phải trả đúng một kết quả cho mỗi
  tiêu chí (`PASS`/`FAIL`/`MISSING`/`NA`/`NEEDS_REVIEW`) kèm trích dẫn nguyên văn.
- **Chống hallucination bằng code** (`src/checklist/assess.py`): trích dẫn phải khớp nguyên văn tài liệu, vị trí do
  code xác định; PASS/FAIL không có trích dẫn khớp, MISSING mà tài liệu có từ khoá liên quan, NA không được phép,
  tiêu chí bị bỏ sót đều chuyển thành `NEEDS_REVIEW` để người thẩm định xem.
- **Deterministic trước, LLM sau**: section bắt buộc và số liệu sizing do code kết luận; LLM không tự tính.
- **Structured output**: `CriterionResult` trong `src/schemas/audit.py`; báo cáo Markdown gồm bảng tổng hợp theo
  tài liệu và theo mức C4, bảng tiêu chí không đạt kèm bằng chứng, checklist chi tiết.
- **Ngoại lệ theo dự án** (`projects/<mã>/waivers.yaml`, xem [projects/README.md](projects/README.md)): hội đồng
  chấp nhận tiêu chí không đạt có điều kiện và có hạn, hoặc quyết định tiêu chí không áp dụng. Code áp ngoại lệ sau
  khi chấm (không đưa vào prompt) và theo dõi qua các kỳ: còn hạn, quá hạn, cần xác nhận lại, đề xuất đóng.
- **Người thẩm định duyệt rồi chốt** (`src.review.cli`): xác nhận hoặc sửa kết luận của agent cho từng tiêu chí
  (bắt buộc có lý do và bằng chứng), không chốt được khi còn tiêu chí critical/high cần xem. Đợt đã chốt được ghi
  vào `projects/<mã>/audit_log.jsonl` để kỳ sau so sánh (hồi quy / đã khắc phục) và đo tỷ lệ agent bị sửa.
- **Điểm tuân thủ có trọng số** (theo severity, chỉnh được bằng `weight:`): theo dõi xu hướng giữa các kỳ, không
  quyết định verdict.
- **Verdict** (chỉ tính lỗi chưa được ngoại lệ miễn): tiêu chí critical FAIL/MISSING → FAIL; tiêu chí high
  FAIL/MISSING, critical/high cần xem, hoặc có lỗi đang được miễn có điều kiện → PASS_WITH_CONDITIONS; còn lại → PASS.

## Chọn cách gọi LLM

| `LLM_PROVIDER` | Xác thực | Tính phí | Dùng khi |
|---|---|---|---|
| `anthropic` (mặc định) | `ANTHROPIC_API_KEY`, hoặc `ant auth login` | Theo token, tài khoản Console | Thẩm định chính thức, chạy cho team, chạy định kỳ |
| `claude_cli` | Đăng nhập subscription trong Claude Code (`claude` → `/login`) | Trong hạn mức gói Pro/Max | Cá nhân sửa prompt, chạy eval trên máy mình |
| `openai` | `OPENAI_API_KEY` | Theo token | Endpoint OpenAI / tương thích |

### Chất lượng parse tài liệu

`.docx` được đọc thẳng từ XML: lấy cả chữ trong content control, text box, track changes chưa accept, bảng lồng;
nhận heading theo style `Heading N`, `outlineLvl` của đoạn hoặc style (kể cả style tuỳ biến kế thừa); bỏ mục lục.
Mỗi tài liệu có `parse_report` (trong `parsed_input.json`): độ phủ (chữ đọc được / chữ có trong file), số heading,
section lớn nhất, số hình, SmartArt, biểu đồ. Độ phủ < 98%, không nhận ra heading, hoặc PDF có trang không có chữ → cảnh báo ở đầu báo
cáo, và các tiêu chí MISSING trên tài liệu đó chuyển NEEDS_REVIEW (cờ `input_incomplete`). Nội dung hình/sơ đồ
được đọc như mô tả dưới đây.

### Đọc sơ đồ (hình)

Node đầu tiên của graph, `read_figures`, gửi từng hình PNG/JPEG/GIF/WebP trong SAD/LLD (kèm chú thích "Hình n: …",
alt text, tên section) cho model vision (`VISION_LLM_MODEL`, mặc định là model chính vì đọc sai sơ đồ dẫn tới kết luận
sai). Kết quả có cấu trúc: loại hình (C4 context/container/component, deployment, tuần tự, ERD…), thành phần (tên,
loại, công nghệ), quan hệ (nguồn → đích, nhãn, giao thức), chữ khác trên hình. Mô tả được chèn đúng vị trí hình trong
section, dạng khối `[HÌNH n – mô tả tự động …] … [/HÌNH n]`, nên định tuyến, đọc lướt và thẩm định đều dùng được nội
dung sơ đồ. Bằng chứng trích từ khối này có vị trí `… › Hình n (mô tả tự động)` và cờ `evidence_from_figure`: người
thẩm định cần đối chiếu hình gốc. Cache theo hash ảnh: hình không đổi thì không đọc lại.

Ảnh EMF/WMF (thường dán từ Visio), TIFF, BMP được chuyển sang PNG trước khi đọc (`IMAGE_CONVERTER=auto`):
LibreOffice (`soffice --headless --convert-to png`, rộng `CONVERT_WIDTH_PX`, giữ tỉ lệ khung EMF) → Inkscape → cách
dự phòng bằng Python, chỉ lấy được bitmap nhúng trong EMF. Sơ đồ Visio thường là EMF vector, nên cần cài một trong
hai công cụ: `brew install --cask libreoffice` (macOS) hoặc `apt-get install -y libreoffice-draw` (Linux), hoặc đặt
`SOFFICE_PATH`/`INKSCAPE_PATH`. Ảnh đã chuyển được cache trong `.cache/converted/` theo hash ảnh gốc. Báo cáo ghi
"Đã chuyển sang PNG để đọc: …" và lý do khi không chuyển được.

Không đọc được: EMF vector khi máy không có LibreOffice/Inkscape, icon/logo nhỏ, ảnh quá `MAX_IMAGE_BYTES`, biểu đồ
(chart), provider `claude_cli`. Hình chưa đọc vẫn để lại chỗ giữ trong nội dung, và báo
cáo ghi số hình theo từng lý do. Chữ trong SmartArt được lấy thẳng từ file, không cần model.

### Tài liệu dài: định tuyến theo section

Tài liệu vừa `MAX_DOC_CHARS` (mặc định 400k ký tự, ~SAD 100 trang) được gửi nguyên văn. Dài hơn (LLD vài trăm trang)
thì **định tuyến bằng code, không embedding** (`src/retrieval/router.py`): mỗi tiêu chí được chấm điểm với từng
section theo BM25 trên `keywords`/`section_keywords` (không dấu), cộng điểm khi từ khoá nằm trong tiêu đề và khi
tiêu đề khớp `look_in`. Section điểm cao nhất (tối đa `ROUTE_TOP_K`, trong `ROUTE_CRITERION_CHARS`) được chọn; chương
chỉ có tiêu đề thì lấy các section con. Tiêu chí được gom batch theo thứ tự checklist trong `ROUTE_BATCH_CHARS`.
Prompt: phần chung (được cache) là mục lục đầy đủ, phần riêng của batch là các section được chọn.

**Đọc lướt bằng model phụ** (`AUX_LLM_MODEL`, mặc định `claude-haiku-5-5`): trước các agent, node `index_docs` cho
model phụ đọc lướt tài liệu dài theo từng lượt ~200k ký tự (dưới 100k token, mức giá thấp của Haiku 5.5): mỗi section
một dòng tóm tắt (đưa vào mục lục) và các sự kiện có trích dẫn nguyên văn (công nghệ, CSDL, thành phần, tích hợp,
triển khai, NFR, bảo mật). Trích dẫn được code kiểm chứng; sai thì bỏ. Agent đối chiếu chéo nhận **bảng sự kiện**
của tài liệu dài, nên so được công nghệ/số node giữa SAD và LLD mà không cần đọc lại cả tài liệu.
Tiêu chí mà không section nào chứa từ khoá (route yếu) được model phụ **chọn section qua mục lục có tóm tắt**
(`LLM_ROUTER`), các section này được lấy trước section theo điểm.

**Chạy tăng dần** (`RESULT_CACHE`, thư mục `.cache/`): tóm tắt/sự kiện cache theo nội dung từng section; câu trả lời
của LLM cho mỗi tiêu chí cache theo (tiêu chí, prompt, model, nội dung tiêu chí đó được đọc: cả tài liệu nếu gửi
nguyên văn, hoặc các section trong route nếu định tuyến). Tài liệu sửa vài section thì lần sau chỉ đọc lướt lại các
section đó và chỉ chấm lại tiêu chí có section bị sửa trong route. Câu trả lời được dùng lại vẫn qua bước kiểm chứng
trích dẫn trên tài liệu hiện tại. Báo cáo ghi số tiêu chí dùng lại. `--no-cache` để chấm lại toàn bộ; eval luôn tắt.

Kiểm chứng sự vắng mặt: LLM kết luận MISSING mà toàn bộ tài liệu có từ khoá của tiêu chí → code chuyển NEEDS_REVIEW
như trước, và nếu các section chứa từ khoá chưa được đưa vào prompt thì chạy thêm **một lượt kiểm chứng**
(`<agent>#recheckN`) cho đọc các section đó. Danh sách section từng lượt: `llm_calls/*.json`, trường `sections`.

Xem và đo định tuyến trên tài liệu thật, không gọi LLM:

```bash
python -m src.retrieval.cli --doc path/lld.docx --kind lld                     # mỗi tiêu chí đọc section nào
python -m src.retrieval.cli --doc path/lld.docx --kind lld --labels labels.yaml # recall so với nhãn của người
```

`labels.yaml`: mã tiêu chí → các đoạn tên section chứa bằng chứng đúng (VD `LLD-RES-01: ["Cơ chế thử lại"]`).
Recall thấp ở tiêu chí nào thì bổ sung `keywords`/`look_in` cho tiêu chí đó trong checklist.

### Tối ưu chi phí API (`anthropic`)

- **Prompt caching** (`PROMPT_CACHE=true`, mặc định bật): prompt xếp theo thứ tự ổn định → thay đổi:
  system (vai trò + giao thức, cố định theo agent) → **tài liệu** (giống nhau giữa các batch) → tiêu chí của batch.
  Hai phần đầu được đánh dấu cache. Batch đầu của mỗi agent chạy trước để ghi cache, các batch còn lại chạy song song
  và đọc tài liệu từ cache. Phần đọc từ cache tính khoảng 10% giá input (Sonnet 5.5: 1/20), lần ghi đầu khoảng 125%.
  Cache sống 5 phút. Đừng chèn tiêu chí hay giá trị thay đổi theo batch vào trước tài liệu.
  Theo dõi qua `cache_read_tokens` trong `audit_report.json`, `eval_summary.md` và metric `llm_cache_read_tokens` trên MLflow.
  Đừng đưa giá trị thay đổi theo lần chạy (ngày giờ, run_id) vào system prompt, vì như vậy cache sẽ không bao giờ trúng.
- **Effort** (`LLM_EFFORT`): `low`/`medium` rẻ hơn và nhanh hơn. Hạ effort thì chạy eval để kiểm tra recall có giảm không.
- **Model**: mặc định `claude-sonnet-5-5`. Đổi model cũng nên chạy eval để so sánh.
