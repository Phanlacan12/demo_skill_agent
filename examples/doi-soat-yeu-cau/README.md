# Ví dụ: skill đối soát URD ↔ SRS ↔ code trên skillops

Skill `doi-soat-yeu-cau` chấm từng yêu cầu SRS so với source code và gán một trong năm nhãn: Khớp, Khớp một phần,
Sai lệch, Chưa làm, Cần người kiểm tra. Ví dụ này đóng gói skill theo vòng đời của skillops: eval trên goldset,
register thành version, gate chặn bản kém, promote lên `@prod`.

Khác với [phan-loai-van-ban](../phan-loai-van-ban), skill này đọc cả SRS lẫn source code nên không chạy qua
deepagent "một câu text". Nó dùng [`agent.runner`](../../docs/phat-trien-skill.md#7-dùng-model-thật): file
`runner.py` nằm trong thư mục skill, chấm một yêu cầu SRS mỗi lần gọi.

## Cấu trúc

```
phat-trien-skill/
  skillops.yaml               # kho, agent.runner, scorer, gate
  doisoat_scorers.py          # chỉ số theo eval/src/eval.py của skill
  chuan_bi_du_lieu.py         # eval/labels.json -> data/goldset.jsonl + data/replay.json
  data/penalty_matrix.json    # ma trận phạt (chép từ skill)
  data/mau/                   # 8 yêu cầu bịa để test, không phải dữ liệu dự án
  data/goldset.jsonl          # KHÔNG commit (chứa trích đoạn SRS + code dự án)
  data/replay.json            # KHÔNG commit
  skills/v1/doi-soat-yeu-cau/ # baseline: SKILL.md bỏ mục "Quy trình adversarial"
  skills/v2/doi-soat-yeu-cau/ # v1 + quy trình adversarial + bước 5.6 kiểm tra ngược ghi chú
```

Mỗi version gồm `SKILL.md`, `scripts/` (chép nguyên từ skill gốc, không lint ở repo này) và `runner.py`.
v2 có thêm `scripts/adversarial_heuristic.py`: runner thấy file này thì chạy bước kiểm tra ngược sau nhận định thô.

## Hai chế độ chạy

| `agent.model` | Runner làm gì | Cần |
|---|---|---|
| `offline` (mặc định) | Phát lại nhận định thô đã có trong `data/replay.json`, rồi áp bước kiểm tra ngược của version | Không cần API key, không cần source |
| tên model Claude, vd `claude-sonnet-5-5` | Gọi `scripts/doisoat.py` của chính version đó: tìm code ứng viên trên graph, hỏi Claude | `ANTHROPIC_API_KEY`, `DOISOAT_SRC`, `DOISOAT_GRAPH` |

Chế độ offline vẫn so được v1 với v2, vì hai bản khác nhau ở code của skill (bước kiểm tra ngược), giống cách bản
adversarial được tạo ra trong báo cáo eval của skill.

## Chạy

```bash
docker compose up -d                       # ở gốc repo: MLflow :5001
cd examples/doi-soat-yeu-cau/phat-trien-skill
python chuan_bi_du_lieu.py --labels <thư mục skill>/eval/labels.json --out data --only-replayable

skillops --config skillops.yaml all --skill skills/v1/doi-soat-yeu-cau      # trượt gate, mã thoát 1
V=$(skillops --config skillops.yaml register --skill skills/v2/doi-soat-yeu-cau)
skillops --config skillops.yaml eval --version $V
skillops --config skillops.yaml promote --version $V                       # @prod = v2
```

`--only-replayable` chỉ giữ yêu cầu có nhận định thô để phát lại (296 ca trong goldset v1, gồm đủ 57 ca Sai lệch).
Có `srs_code.json` của lần chạy khớp với goldset thì truyền thêm `--srs-code` để phát lại cả dẫn chứng.

Kết quả chạy thử trên 296 ca đó (MLflow 3.18.1 local):

| Version | accuracy | miss_rate_sai_lech | expected_cost | Gate |
|---|---|---|---|---|
| v1 | 0,642 | 0,860 | 2,392 | trượt cả ba ngưỡng |
| v2 | 0,703 | 0,491 | 1,652 | đạt, lên `@prod` |

Tập 296 ca nhiều Sai lệch hơn goldset đầy đủ (19% so với 5%), nên điểm thấp hơn báo cáo trên 1.046 ca.

## Chỉ số

| Metric | Nghĩa | Gate |
|---|---|---|
| `accuracy` | Nhãn skill trùng nhãn chuyên gia | ≥ 0,65 |
| `miss_rate_sai_lech` | Trên ca gold Sai lệch, tỷ lệ skill cho qua (Khớp, Khớp một phần) | ≤ 0,60 |
| `miss_rate_khong_dat` | Như trên, cho cả Sai lệch và Chưa làm | |
| `false_rejection_rate` | Trên ca gold Khớp / Khớp một phần, tỷ lệ skill báo không đạt | |
| `expected_cost` | Điểm phạt trung bình theo `penalty_matrix.json` (0–10) | ≤ 2,0 |
| `diem_an_toan` | 1 − expected_cost / 10, cao hơn là tốt hơn | `compare_metric` |
| `file_recall` | Tỷ lệ file trong dẫn chứng chuyên gia mà skill cũng chỉ ra | |

Tỷ lệ "trên một nhóm" viết được thành scorer từng mẫu vì skillops lấy trung bình và bỏ qua mẫu trả `None`.

## Giới hạn

- Chế độ chạy thật cần yêu cầu SRS có `description` và `keywords` như `srs.json` của skill. Goldset hiện chỉ lưu
  `srs_title`, `srs_quote`, nên runner dùng trích dẫn làm mô tả và không có từ khóa: nên ghép thêm `srs.json` của
  lần chạy đã sinh ra goldset trước khi chạy thật.
- Runner chấm từng yêu cầu bằng `match_code`, tương đương chế độ tự động của skill, không lần theo code như khi
  chạy trong Claude Code.
- Deploy lên API chưa làm trong ví dụ này: đối soát chạy theo lô trên cả bộ tài liệu, không hợp một API trả lời
  tức thì.
