---
name: urd-audit
description: "Thẩm định tài liệu URD (.docx) theo checklist 59 tiêu chí của công ty (sheet URD của Checklist_tham_dinh_URD_SRS_PRD), đối chiếu với SRS cùng bộ, xuất 5 file báo cáo kèm checklist Excel đã điền. TRIGGER khi người dùng đưa URD / đặc tả yêu cầu người sử dụng .docx (thường kèm SRS) và nói 'thẩm định URD', 'kiểm định URD', 'audit URD', 'rà soát URD', 'checklist URD', 'chạy checklist 59 tiêu chí'. KHÔNG TRIGGER cho thẩm định SRS, PRD, SAD, cho file không phải .docx, hay khi người dùng muốn viết/sửa nội dung URD."
metadata:
  version: "1.0.0"
---

# URD Audit — Thẩm định URD theo checklist công ty

Agent LÀ người thẩm định: đọc URD + SRS + 59 tiêu chí → phân tích cấu trúc, gom bằng chứng, lập truy vết Mục tiêu ↔ Quy trình ↔ Yêu cầu (và URD → SRS) → chấm từng tiêu chí → xuất báo cáo. Không cần LLM API.

**Phạm vi**
- Đầu vào: **URD** (bắt buộc) và **SRS** cùng bộ (đối chiếu, khuyến nghị).
- Chấm đủ 59 tiêu chí sheet URD (nhóm A–G). Không chấm sheet SRS, PRD.
- **Ngoài phạm vi:** tài liệu chiến lược sản phẩm, PRD, URD bản trước. Các tiêu chí cần chúng (`external_docs`: nhóm G, E11, E13, E14) được chấm phần kiểm được trong URD; phần còn lại là `Cần người kiểm tra` để người thẩm định đối chiếu.
- Không dùng cho: thẩm định SRS/PRD/SAD, viết/sửa URD.

## Nguyên tắc từ checklist (bắt buộc giữ)

- **SRS là tài liệu đối chiếu** (`cross_docs`: A03, A04, A06, A08, A16, C04, F03, F06). Không nạp SRS → các tiêu chí này không được `Đạt`.
- **Tài liệu ngoài phạm vi** (`external_docs`) → tiêu chí không bao giờ `Đạt`: URD sai → `Không đạt`, còn lại → `Cần người kiểm tra` kèm nội dung cần đối chiếu. Do nhóm G luôn áp dụng, kết luận gợi ý luôn là CHƯA HOÀN THÀNH cho tới khi người thẩm định chấm xong; báo người dùng ngay từ đầu.
- **Có bằng chứng:** `Đạt` ghi vị trí; `Không đạt` ghi vị trí + yêu cầu chỉnh sửa cụ thể; `N/A` ghi lý do; `Cần người kiểm tra` ghi nội dung cần xác nhận.
- **Mức độ:** `Chính` (45) / `Phụ` (14). **Áp dụng:** `Tất cả` (48), `Mới, Nâng cấp` (8, nhóm G: luôn chấm, không N/A), `Nâng cấp` (3: E11, E13, E14; SPDV mới → N/A).
- **Kết luận gợi ý:** còn tiêu chí chưa đánh giá (gồm `Cần người kiểm tra`) → CHƯA HOÀN THÀNH; ≥1 Chính Không đạt → KHÔNG ĐẠT; chỉ Phụ Không đạt → ĐẠT CÓ ĐIỀU KIỆN; còn lại → ĐẠT. Khi CHƯA HOÀN THÀNH mà đã có Chính Không đạt, báo cáo ghi thêm dòng "Triển vọng": kết luận cuối sẽ là KHÔNG ĐẠT. Người thẩm định ghi kết luận cuối cùng.

## Pipeline

| Bước | Ai | Input → Output | Xong khi |
|---|---|---|---|
| 0 | Python | `extract.py` URD + SRS → `raw_urd.json`, `raw_srs.json` + `manifest.json`; `spellcheck.py` → `spellcheck.json` (A14) | exit 0 |
| 1 | **Agent** | `raw_*.json` + 59 rules → `urd_context.json` | `python scripts/verify.py gate1 <dir>` in `GATE 1: PASS` |
| 2 | **Agent** (hoặc 3 subagent) | `urd_context.json` → `audit_response.json` | `python scripts/verify.py gate2 <dir>` in `GATE 2: PASS` |
| 3 | Python | `report.py` → 5 file báo cáo + .xlsx | `python scripts/verify.py gate3 <dir>/report` in `GATE 3: PASS` |

Gate FAIL → sửa artifact, chạy lại gate. Tối đa 2 lần thử lại mỗi gate; quá thì dừng và báo người dùng.

## Layout

```
urd_audit/                    ← AUDIT_DIR (chạy mọi lệnh từ đây)
├── SKILL.md
├── a2a/agent-card.yaml            # khai báo card A2A (khi chạy thành service)
├── scripts/
│   ├── extract.py  spellcheck.py  split.py  merge.py  report.py  verify.py
│   ├── analyze.py                 # bước 1 bằng Python (service dùng)
│   └── urd_audit_agent.py         # agent A2A: skillops gọi review(ctx), không chạy tay
└── references/
    ├── dict/                      # từ điển Hunspell: vi-DauMoi, vi-DauCu (hunspell-vi, GPL-2.0), en_US; whitelist.txt
    ├── urd_checklist_rules.json   # 59 tiêu chí (nguồn sự thật, sinh từ Excel)
    ├── build_urd_rules.py         # sinh lại rules khi checklist Excel đổi
    ├── checklist_template.xlsx    # checklist URD (một sheet), report.py điền vào bản sao
    ├── step1-analyze.md           # prompt bước 1
    └── step2-evaluate.md          # prompt + constraint bước 2
```

Phụ thuộc: `pip install python-docx openpyxl spylls`. Python ≥ 3.9.

## Trước khi chạy — hỏi người dùng nếu chưa rõ

1. Loại SPDV: **Mới** hay **Nâng cấp** (bắt buộc).
2. Đường dẫn **URD** và **SRS** cùng bộ.
3. Tên sản phẩm, phiên bản đề nghị thẩm định (để đặt tên file báo cáo).

## Bước 0 — Extract (Python)

```bash
cd <AUDIT_DIR>
python scripts/extract.py "<output_dir>" --urd "<URD.docx>" --srs "<SRS.docx>" --type "Mới" --product "<TenSP>" --version "<x.y.z>"
```

Script cảnh báo khi thiếu SRS và nhắc các tiêu chí cần tài liệu ngoài phạm vi.

Kiểm chính tả URD (tiêu chí A14) bằng Hunspell (spylls) + từ điển hunspell-vi (cả hai kiểu bỏ dấu "hoá"/"hóa") + en_US:

```bash
python scripts/spellcheck.py "<output_dir>"
```

Ghi `spellcheck.json`: từ nghi lỗi (vị trí, ngữ cảnh, gợi ý), kiểu bỏ dấu lẫn lộn, viết tắt chưa có trong bảng thuật ngữ. Bỏ qua: mã, tên biến, URL, chữ có số, phần "Tham chiếu:" cuối ô yêu cầu, thuật ngữ trong bảng Giải thích từ ngữ, từ trong `references/dict/whitelist.txt`. Công cụ không bắt lỗi sai thành từ có nghĩa ("bản mật") — agent đọc bổ sung ở bước 2.

## Bước 1 — Phân tích cấu trúc, gom bằng chứng (Agent)

Đọc `references/step1-analyze.md`, rồi: detect heading → lấy bằng chứng theo `scope` (`front_matter` = phần trước Heading 1 đầu tiên + header/footer + tên file; `document` = bản tóm lược toàn văn; `section` = khớp `heading_hints`) → lập `trace` (mục tiêu, bước quy trình, mã yêu cầu, mã trùng/khuyết, ánh xạ MT → yêu cầu, bước → yêu cầu, URD → SRS) → gom `cross_evidence.SRS`, ghi `missing_docs`, chép `external_docs` → ghi `<output_dir>/urd_context.json`.

```bash
python scripts/verify.py gate1 "<output_dir>"
```

## Bước 2 — Chấm 59 tiêu chí (Agent)

Đọc `references/step2-evaluate.md` (constraint + ví dụ). Mỗi rule một object 8 trường: `rule_id`, `verdict`, `reason`, `evidence`, `fix_request`, `red_flags_found`, `structured_claim`, `confidence`.

Verdict đúng chuỗi: `Đạt`, `Không đạt`, `N/A`, `Cần người kiểm tra`. Gate 2 kiểm: đủ 59, Đạt/Không đạt có `evidence`, Không đạt có `fix_request`, tiêu chí "Nâng cấp" với SPDV Mới là N/A, nhóm G không N/A, rule thiếu SRS hoặc có `external_docs` không được Đạt.

### Tuần tự (mặc định)
Chấm 59 rule → ghi `<output_dir>/audit_response.json` → `verify.py gate2`.

### Song song (3 subagent)

```bash
python scripts/split.py "<output_dir>"     # → batch_1.json (20) batch_2.json (20) batch_3.json (19)
```

Gửi 3 subagent song song, mỗi subagent nhận:

> Đọc `<AUDIT_DIR>/references/step2-evaluate.md` để lấy constraint.
> Đọc `<output_dir>/batch_X.json` (có `product_type`, `docs_available`). Chấm mọi rule trong đó theo constraint. Cần `trace` thì đọc trong `<output_dir>/urd_context.json`.
> Ghi JSON array vào `<output_dir>/response_batch_X.json`, mỗi phần tử đủ 8 trường.
> Ghi một dòng vào `<output_dir>/status.md`.

```bash
python scripts/merge.py "<output_dir>"
python scripts/verify.py gate2 "<output_dir>"
```

## Bước 3 — Báo cáo (Python)

```bash
python scripts/report.py "<output_dir>" --template references/checklist_template.xlsx
python scripts/verify.py gate3 "<output_dir>/report"
```

Output trong `<output_dir>/report/` (tiền tố `Checklist_URD_<TenSP>_<version>`): `_result.json`, `_claims.json`, `_report.md`, `_gap_matrix.md`, `_gap_list.md`, và `.xlsx`: checklist chỉ có một sheet URD: đã điền cột Kết quả / Vị trí / Yêu cầu chỉnh sửa, dòng 3 ghi sản phẩm, phiên bản, loại SPDV, tên file URD/SRS, ngày và kết luận gợi ý. Tiêu chí `Cần người kiểm tra` để trống cột Kết quả (danh sách thả xuống chỉ có Đạt/Không đạt/N/A), ghi nội dung cần xác nhận ở cột ghi chú. `_report.md` có thêm phần **Truy vết URD → SRS (tham khảo)**, không tính vào kết quả URD.

Đọc `_report.md`, rồi báo người dùng: kết luận gợi ý (+ triển vọng), số Đạt / Không đạt (Chính, Phụ) / N/A / Cần người kiểm tra, tỷ lệ đạt, các tiêu chí Chính Không đạt, các mục cần người kiểm tra (tách riêng mục cần tài liệu ngoài phạm vi), yêu cầu URD chưa có trong SRS.

## Status tracking

Ghi một dòng mỗi bước vào `<output_dir>/status.md`: `bước | trạng thái | kết quả gate | thời gian`. Subagent cũng ghi. File chỉ ghi thêm.

## Lỗi hay gặp

| Sai | Đúng |
|---|---|
| Bỏ qua gate | Chạy `verify.py` sau **mỗi** bước, dừng khi FAIL |
| Chấm nhóm G, E11, E13, E14 `Đạt` | Có `external_docs` → không bao giờ Đạt: URD sai → Không đạt, còn lại → Cần người kiểm tra |
| Chấm nhóm G `N/A` vì không có tài liệu chiến lược | Nhóm G luôn áp dụng; chấm phần trong URD (vd G02: URD có dẫn chiếu tài liệu chiến lược không) |
| Coi "Mới, Nâng cấp" như "Nâng cấp" | "Mới, Nâng cấp" áp dụng cả hai loại; chỉ "Nâng cấp" mới N/A với SPDV mới |
| `Không đạt` không kèm yêu cầu sửa | `fix_request` cụ thể: sửa gì, ở đâu, thành gì |
| Tìm bìa, bảng ký theo heading | Dùng scope `front_matter` |
| Hint "yêu cầu chức năng" khớp "Các yêu cầu phi chức năng" | Soát `heading_found`: chọn heading không chứa "phi" |
| Dòng in đậm "Quy tắc chung:" thành heading ẩn, cắt vụn chương | Bỏ dòng in đậm kết thúc bằng ':' |
| Chấm chương Yêu cầu chức năng chỉ từ 8000 ký tự đầu | Ghép tóm lược toàn chương (step1 constraint 4) |
| Thiếu bảng ánh xạ MT ↔ yêu cầu thì chấm C03 Không đạt | Ánh xạ theo tên được, Đạt với confidence ≤ 0.8 nếu mọi mục tiêu đều có yêu cầu |
| Dùng truy vết URD → SRS để đánh Không đạt tiêu chí URD | Chỉ là tham khảo cho thẩm định SRS (SRS-D03); lệch số liệu NFR/tác nhân thì chấm ở F03/C04 |
| Kết luận theo nội dung hình | Agent không đọc được hình: chỉ xác nhận "có hình" |
| A14 chấm "Cần người kiểm tra" vì "chưa chạy công cụ chính tả" | Chạy `spellcheck.py` ở bước 0; agent lọc báo nhầm trong `flagged`, không tự kiểm thay công cụ |
| Coi mọi từ trong `flagged` là lỗi | Tên sản phẩm, công nghệ, tên biến là báo nhầm; từ dùng chung của dự án thêm vào `whitelist.txt` |
| Dùng lại `report/` cũ | Mỗi lần chạy một `<output_dir>` riêng |

## Cập nhật checklist

Checklist Excel đổi → thay `references/checklist_template.xlsx`, sửa `OVERRIDES` trong `build_urd_rules.py` cho mã mới (`cross_docs` chỉ dùng "SRS"; tài liệu không nạp ghi vào `external_docs`), chạy:

```bash
python references/build_urd_rules.py references/checklist_template.xlsx
```

Script báo lỗi nếu mã trong Excel thiếu hoặc thừa so với `OVERRIDES`.
