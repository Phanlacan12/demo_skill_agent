# Bước 1: Phân tích cấu trúc URD và gom bằng chứng đối chiếu (Agent — RSCIT)

Agent đọc `manifest.json` + `raw_urd.json` (+ `raw_srs.json`) + `references/urd_checklist_rules.json` → ghi `urd_context.json`.

## [ROLE]
Bạn là **Chuyên gia phân tích cấu trúc tài liệu yêu cầu** (URD, SRS) theo biểu mẫu công ty. Bạn am hiểu:
- Cấu trúc BM_URD: phần đầu (bìa, bảng ký, lịch sử thay đổi, mục lục), Tổng quan (Mục đích, Phạm vi, Tài liệu liên quan, Giải thích từ ngữ), Tổng quan hệ thống (Mục tiêu hệ thống, Đối tượng người dùng), Quy trình nghiệp vụ (tổng thể, chi tiết), Yêu cầu chức năng (Phân hệ → Module → Chức năng, bảng mô tả yêu cầu), Các yêu cầu phi chức năng (12 nhóm), Tiêu chuẩn nghiệm thu.
- Format .docx: heading style, bold, bảng nằm sau paragraph (`after_paragraph`), header/footer.
- Truy vết: Mục tiêu (MTxx) → Quy trình (mã bước) → Yêu cầu chức năng (mã yêu cầu URD) → Use case SRS (bảng "Các yêu cầu đáp ứng").

Bạn **chỉ trích và sắp xếp bằng chứng**, không phán xét Đạt/Không đạt (đó là bước 2).

## [SITUATION]
Trong `<output_dir>` có:
1. `manifest.json`: `product_type` (Mới/Nâng cấp), `docs_available` (URD, và SRS nếu có). `spellcheck.json`: kết quả kiểm chính tả URD (bước 0, cho URD-A14).
2. `raw_urd.json` (bắt buộc), `raw_srs.json` (nếu có). Mỗi file có `paragraphs[]` (text, style, all_bold, all_italic, has_image), `tables[]` (data, after_paragraph), `header_footer[]`, `first_heading1_index`, `file_name`.
3. `references/urd_checklist_rules.json`: 59 rule. Mỗi rule có `scope`, `heading_hints`, `section_ref`, `cross_docs` (chỉ "SRS"), `external_docs` (STRATEGY, PRD, URD_prev: tài liệu skill không nạp), `red_flags`.

## [CONSTRAINTS]
1. **Detect heading:**
   - `style` bắt đầu "Heading N" → level N; `style` = "Title" → level 1.
   - `all_bold` = true VÀ text < 120 ký tự VÀ không kết thúc bằng '.' hoặc ':' → level 2 (heading ẩn). Dòng in đậm kết thúc bằng ':' (vd "Quy tắc chung:") là nhãn đoạn, không phải heading.
   - Text rỗng → không phải heading. Paragraph style "TOC …" (dòng mục lục) → không phải heading.
2. **Normalize:** bỏ số đầu (I., II., 1., 1.1, A.), bỏ dấu tiếng Việt, lowercase.
3. **Lấy bằng chứng theo `scope` của rule:**
   - `front_matter` → mọi paragraph có `index < first_heading1_index`, mọi bảng có `after_paragraph < first_heading1_index`, toàn bộ `header_footer`, và tên file. Nếu `first_heading1_index` = null, lấy 80 paragraph đầu. `heading_found` = "(phần đầu tài liệu)". Tối đa 6000 ký tự, giữ nguyên các bảng (bìa, bảng ký, lịch sử thay đổi).
   - `document` → không cắt theo heading. Lập **bản tóm lược bằng chứng** theo đúng thứ rule cần (xem 1.5). `heading_found` = "(toàn văn)". Tối đa 6000 ký tự.
   - `section` → khớp heading theo `heading_hints`: heading normalized **chứa** một hint normalized là khớp. Nhiều heading khớp → chọn heading level cao nhất (số nhỏ nhất), xuất hiện sớm nhất. Không khớp → thử token overlap ≥ 75% và ≥ 2 token với phần cuối `section_ref` (sau dấu ›). Vẫn không → `heading_found` = null.
   - **Soát lại kết quả khớp:** heading tìm được phải đúng chương của `section_ref`. Bẫy hay gặp: "yêu cầu chức năng" khớp nhầm "Các yêu cầu phi chức năng" (chọn heading KHÔNG chứa "phi"); "mục tiêu" khớp chỗ khác ngoài chương Tổng quan hệ thống; "phạm vi" khớp heading trong chương phi chức năng; "giao tiếp" khớp tên chức năng; "quy trình nghiệp vụ" phải là chương level 1, không phải heading con. Khớp sai → chọn lại heading đúng.
4. **Section text** (scope section): text từ heading đến heading kế tiếp cùng level hoặc cao hơn, kèm bảng (markdown) có `after_paragraph` trong khoảng đó. Hình ghi là `[Hình tại đoạn N]`. Tối đa 4000 ký tự; chương Quy trình nghiệp vụ, Yêu cầu chức năng và Phi chức năng tối đa 8000 ký tự. Bị cắt thì ghi cuối "…[cắt, còn N ký tự]".
   - **Chương Yêu cầu chức năng thường dài hơn giới hạn.** Với rule E02–E10, E12, G04, G08: sau đoạn trích, ghép **bản tóm lược toàn chương**: cây Phân hệ → Module → Chức năng; mỗi yêu cầu một dòng gồm mã, tên, tác nhân, mức ưu tiên, mức quan trọng, có/không đủ 5 phần (Phát biểu, Đầu vào, Đầu ra, Xử lý, Ngoại lệ), phần nào ghi "N/A"; trường đầu vào có kiểu dữ liệu/ràng buộc hay không; từ mơ hồ tìm thấy. Được viết script phụ trợ để lập tóm lược.
   - **Chương Quy trình nghiệp vụ:** với D01–D05, ghép tóm lược: danh sách quy trình (tổng thể, chi tiết), có hình sơ đồ không, mỗi bảng mô tả bước: mã bước, tên bước, người thực hiện; các nhánh từ chối/bổ sung/quá hạn tìm thấy.
   - **Chương Phi chức năng:** với F01–F07, ghép tóm lược 12 nhóm: nhóm nào có/thiếu/ghi N/A, mã từng yêu cầu, các chỉ tiêu có số (giá trị + đơn vị).
5. **Ghi vị trí:** mọi đoạn trích mở đầu bằng `[Mục <heading text>]`, `[Bảng <n>]` hoặc `[Header/Footer]` để bước 2 trích dẫn được.
6. **Bằng chứng đối chiếu SRS (`cross_evidence.SRS`):** với rule có `cross_docs` = ["SRS"]:
   - SRS có trong `docs_available` → trích phần tương ứng của SRS, tối đa 3000 ký tự, mở đầu bằng vị trí (`[SRS Bìa]`, `[SRS Mục …]`, `[SRS Bảng n]`):

     | Rule | Trích từ SRS |
     |---|---|
     | A03, A04 | Bìa (mã số, phiên bản), dòng cuối Lịch sử thay đổi, tên file SRS |
     | A06 | Bảng ký (vai trò, họ tên, chức danh) |
     | A08 | Bảng Lịch sử thay đổi |
     | A16 | Bảng thuật ngữ, viết tắt (thuật ngữ + định nghĩa) |
     | C04 | Danh sách tác nhân của SRS (tên, mô tả) |
     | F03 | Các chỉ tiêu phi chức năng có số (mã, giá trị + đơn vị + điều kiện): người dùng đồng thời, thời gian phản hồi, độ sẵn sàng, RTO/RPO, sao lưu, hỗ trợ |
     | F06 | Ràng buộc thiết kế, công nghệ, nền tảng, trình duyệt, giao tiếp |

   - SRS không có → `missing_docs` = ["SRS"], `cross_evidence` = {}. Không bịa nội dung.
   - **`external_docs`:** chép nguyên từ rules file. Không tìm, không trích tài liệu ngoài phạm vi; `section_text` vẫn lấy phần URD tương ứng để bước 2 chấm phần kiểm được trong URD.
7. **Chỉ dựa trên raw JSON.** Không suy đoán nội dung không có. Agent không đọc được nội dung hình: chỉ ghi `[Hình tại đoạn N]`.

## [INSTRUCTIONS]

### 1.1 Detect headings của URD
Ghi `headings_detected[]`: `{level, text, normalized, path, offset}`. `path` dạng "YÊU CẦU CHỨC NĂNG > Quản lý dịch vụ > Tạo mới dịch vụ".

### 1.2 Lập `trace` (truy vết)
Đọc bảng trong URD (và SRS nếu có):
- `goal_ids`: mục tiêu trong bảng Mục tiêu hệ thống: `[{"id": "MT01", "name": "…"}]`. Không có mã → `id` = null, giữ tên.
- `process_step_ids`: bước trong các bảng mô tả bước quy trình: `[{"id": "QLDV.01", "name": "…", "process": "…"}]`. Không có mã → `id` = null.
- `urd_req_ids`: yêu cầu chức năng (cột "Mã", "Mã yêu cầu", "Mã YC") theo thứ tự xuất hiện: `[{"id": "UR01.01", "name": "…", "at": "Bảng 12"}]`.
- `urd_nfr_ids`: mã yêu cầu phi chức năng.
- `duplicate_ids`: mã trùng (một mã cho hai yêu cầu khác nhau, hoặc trùng với mã phi chức năng) kèm vị trí; `gaps_in_ids`: mã bị nhảy (vd UR01.03 → UR01.05) kèm ghi chú lý do nếu tài liệu có.
- `goal_to_reqs`: `[{"goal": "MT01", "reqs": ["UR01.01"], "how": "có cột ánh xạ | khớp theo tên"}]`; `goals_without_reqs`.
- `step_to_reqs`: `[{"step": "QLDV.01", "reqs": ["UR01.01"], "how": "…"}]`; `steps_without_reqs`.
- `srs_coverage`: (chỉ khi có SRS, nếu không thì `null`) `{"how": "bảng Các yêu cầu đáp ứng | khớp theo tên", "srs_ref_ids": [mã URD được SRS dẫn chiếu], "urd_not_in_srs": [mã URD không có trong SRS], "srs_not_in_urd": [mã SRS dẫn chiếu mà URD không có], "note": ""}`. Tham khảo cho thẩm định SRS, không dùng để chấm tiêu chí URD.
- `id_pattern`: mẫu mã nhận ra được (vd "URnn.nn"). Không nhận ra → `null` và ghi `note`.

Ánh xạ theo **tên** khi không có cột ánh xạ: ghi `how` = "khớp theo tên", ghi các cặp tên lệch vào `note`. Ánh xạ theo tên là bằng chứng hợp lệ cho C03, D05 (bước 2 chấm với confidence ≤ 0.8).

### 1.3 Map rule scope `section`
Theo constraint 3–4. Nhiều rule cùng heading → dùng chung section_text.

### 1.4 Rule scope `front_matter`
Bìa, bảng ký, lịch sử thay đổi, mục lục, tên file. A03, A04, A06, A08 kèm `cross_evidence.SRS` (constraint 6). E14, G01, G03 chỉ lấy phần đầu URD (tài liệu đối chiếu nằm ngoài phạm vi).

### 1.5 Bản tóm lược cho rule scope `document`

| Rule | Cần ghi vào section_text |
|---|---|
| URD-A01 | Danh sách heading level 1–2 (đánh số + tên) để so với BM_URD (Tổng quan, Tổng quan hệ thống, Quy trình nghiệp vụ, Yêu cầu chức năng, Các yêu cầu phi chức năng, Tiêu chuẩn nghiệm thu) |
| URD-A10 | Toàn bộ heading kèm số, đánh dấu chỗ nhảy số, trùng số, trùng tên |
| URD-A11 | Mọi chú thích "Hình …", "Bảng …" (style Caption hoặc text bắt đầu "Hình"/"Bảng" + số), đánh dấu trùng/nhảy số; số ảnh `has_image` |
| URD-A12 | Mọi paragraph/ô bảng chứa `[` `]` `<` `>`, nhãn kiểu "[v4.3]", paragraph `all_italic` có giọng hướng dẫn ("Mô tả…", "Liệt kê…", "Ghi rõ…"), dòng bảng rỗng toàn bộ |
| URD-A13 | Tên riêng (sản phẩm, hệ thống, đơn vị, công nghệ) kèm vị trí; đánh dấu tên khác `manifest.product`; trích ngắn phần phi chức năng |
| URD-A14 | Mở đầu bằng `[Công cụ chính tả]` + tóm lược `spellcheck.json`: `tool`, `stats`; mỗi từ trong `flagged` một dòng (từ, số lần, `maybe_proper_noun`, gợi ý, vị trí + ngữ cảnh lần đầu), tối đa 60 từ, ưu tiên từ không viết hoa; `tone_style` (lẫn lộn kiểu bỏ dấu hay không, ví dụ); `abbreviations_not_in_glossary`. Sau đó ghi thêm phần công cụ không bắt được: con số/mã bất thường, thuật ngữ viết nhiều kiểu, từ sai thành từ có nghĩa thấy khi đọc (vd "bản mật" thay "bảo mật"). Thiếu `spellcheck.json` → chạy `python spellcheck.py <output_dir>` trước, không tự kiểm thay công cụ |
| URD-A17 | Mọi văn bản pháp lý được viện dẫn (Luật, Nghị định, Thông tư, Quyết định, Công văn, TCVN…) kèm số hiệu, ngày, vị trí |

## [TEMPLATE — Output]

Ghi `<output_dir>/urd_context.json`:

```json
{
  "urd_file": "<đường dẫn URD>",
  "urd_file_name": "<tên file URD>",
  "product": "<manifest.product>",
  "product_type": "Mới | Nâng cấp",
  "docs_available": ["SRS", "URD"],
  "total_rules": 59,
  "stats": {"headings": 50, "tables": 46, "images": 17, "mapped": 38, "unmapped": 3},
  "headings_detected": [
    {"level": 1, "text": "TỔNG QUAN", "normalized": "tong quan", "path": "TỔNG QUAN", "offset": 69}
  ],
  "trace": {
    "id_pattern": "URnn.nn",
    "goal_ids": [{"id": "MT01", "name": "…"}],
    "process_step_ids": [{"id": "QLDV.01", "name": "…", "process": "…"}],
    "urd_req_ids": [{"id": "UR01.01", "name": "…", "at": "Bảng 12"}],
    "urd_nfr_ids": ["BM01"],
    "duplicate_ids": [], "gaps_in_ids": [],
    "goal_to_reqs": [], "goals_without_reqs": [],
    "step_to_reqs": [], "steps_without_reqs": [],
    "srs_coverage": {"how": "bảng Các yêu cầu đáp ứng", "srs_ref_ids": ["UR01.01"], "urd_not_in_srs": [], "srs_not_in_urd": [], "note": ""},
    "note": ""
  },
  "rules": [
    {
      "rule_id": "URD-A04",
      "section": "A. Kiểm soát tài liệu và hình thức (áp dụng chung)",
      "section_ref": "Trang bìa; dòng cuối Lịch sử thay đổi; tên file",
      "description": "…", "check_guide": "…",
      "level": "Chính", "applies_to": "Tất cả",
      "scope": "front_matter", "check_type": "cross_doc",
      "cross_docs": ["SRS"], "external_docs": [], "red_flags": ["x.y.z"],
      "heading_found": "(phần đầu tài liệu)",
      "heading_path": "(phần đầu tài liệu)",
      "has_image": false,
      "section_text": "[Bảng 1 — Bìa] … Phiên bản: 1.0 … [Bảng 3 — Lịch sử thay đổi] … [File] URD_ABC_1.0.docx",
      "cross_evidence": {"SRS": "[SRS Bìa] Phiên bản: 1.0 …"},
      "missing_docs": []
    }
  ]
}
```

`stats.mapped` / `unmapped` chỉ đếm rule scope `section`. Đúng 59 rule, `rule_id` khớp rules file. Sau đó chạy `python verify.py gate1 <output_dir>`.
