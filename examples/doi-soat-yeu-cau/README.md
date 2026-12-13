# Ví dụ: skill đối soát URD ↔ SRS ↔ code trên skillops

Skill `doi-soat-yeu-cau` chấm từng yêu cầu SRS so với source code và gán một trong năm nhãn: Khớp, Khớp một phần,
Sai lệch, Chưa làm, Cần người kiểm tra. Ví dụ này đóng gói skill theo vòng đời của skillops: eval trên goldset,
register thành version, gate chặn bản kém, promote lên `@prod`.

Khác với [phan-loai-van-ban](../phan-loai-van-ban), skill này đọc cả SRS lẫn source code nên không chạy qua
deepagent "một câu text". Nó dùng [agent riêng](../../docs/phat-trien-skill.md#agent-riêng-của-skill-kế-thừa-skillopsbaseagent):
lớp `DoiSoatAgent` trong `scripts/doi_soat_agent.py` **kế thừa `skillops.BaseAgent`** và chỉ hiện thực
`predict(text)`, chấm một yêu cầu SRS mỗi lần gọi. Phần đo thời gian, dựng kết quả, ghi log là của skillops.

## Cấu trúc

```
phat-trien-skill/
  skillops.yaml               # kho, agent.class, scorer, gate
  doisoat_scorers.py          # chỉ số theo eval/src/eval.py của skill
  chuan_bi_du_lieu.py         # eval/labels.json -> data/goldset.jsonl + data/replay.json
  data/penalty_matrix.json    # ma trận phạt (chép từ skill)
  data/mau/                   # 8 yêu cầu bịa để test, không phải dữ liệu dự án
  data/goldset.jsonl          # KHÔNG commit (chứa trích đoạn SRS + code dự án)
  data/replay.json            # KHÔNG commit
  skills/v1/doi-soat-yeu-cau/ # baseline: SKILL.md bỏ mục "Quy trình adversarial"
  skills/v2/doi-soat-yeu-cau/ # v1 + quy trình adversarial + bước 5.6 kiểm tra ngược ghi chú
```

Mỗi version theo [đặc tả Agent Skills](https://agentskills.io/specification#directory-structure):

```
doi-soat-yeu-cau/             # tên thư mục = trường name trong frontmatter
  SKILL.md                    # frontmatter (name, description, compatibility, metadata.version) + quy trình
  scripts/                    # code chạy được: doisoat.py, ds.py, ... và doi_soat_agent.py (agent cho skillops)
  references/                 # chi tiết tách khỏi SKILL.md: phien-ban-code.md, chia-phan-he.md, van-hanh.md
```

v2 có thêm `scripts/adversarial_heuristic.py`: agent thấy file này thì chạy bước kiểm tra ngược sau nhận định thô.

## Ba chế độ chạy

| `agent.model` | Agent làm gì | Cần |
|---|---|---|
| `claude-cli:sonnet` (mặc định) | Gọi `scripts/doisoat.py` của chính version đó: tìm code ứng viên trên graph, hỏi Claude Sonnet qua lệnh `claude -p` | `claude` đã đăng nhập trên máy, source code + graph (mặc định trỏ vào `hisl_source/`) |
| tên model API, vd `claude-sonnet-5-5` | Như trên nhưng gọi Anthropic API | `ANTHROPIC_API_KEY` |
| `offline` | Phát lại nhận định thô trong `data/replay.json`, rồi áp bước kiểm tra ngược của version | Không gì cả; dùng cho CI |

Chế độ `claude-cli` gọi `claude -p --model sonnet --output-format json --json-schema ... --tools "" --no-session-persistence`
trong thư mục tạm rỗng: Claude không đọc file hay chạy lệnh, chỉ trả JSON theo schema. Mỗi lời gọi được cache trong
`data/.llm_cache`, chạy lại không tốn thêm. Đường dẫn dữ liệu đổi bằng `DOISOAT_SRS`, `DOISOAT_SRC`, `DOISOAT_GRAPH`.

## Chạy

```bash
docker compose up -d                       # ở gốc repo: MLflow :5001
cd examples/doi-soat-yeu-cau/phat-trien-skill
python chuan_bi_du_lieu.py --labels <thư mục skill>/eval/labels.json --out data --only-replayable

export SKILL_MODEL=offline                 # bỏ dòng này để chấm thật bằng Claude Sonnet (claude CLI)
skillops --config skillops.yaml all --skill skills/v1/doi-soat-yeu-cau      # trượt gate, mã thoát 1
V=$(skillops --config skillops.yaml register --skill skills/v2/doi-soat-yeu-cau)
skillops --config skillops.yaml eval --version $V
skillops --config skillops.yaml promote --version $V                       # @prod = v2
```

`--only-replayable` chỉ giữ yêu cầu có nhận định thô để phát lại (296 ca trong goldset v1, gồm đủ 57 ca Sai lệch).
Có `srs_code.json` của lần chạy khớp với goldset thì truyền thêm `--srs-code` để phát lại cả dẫn chứng.

Kết quả chạy thử offline trên 296 ca đó (MLflow 3.18.1 local):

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

- Chế độ chạy thật cần yêu cầu SRS có `description` và `keywords`. Goldset chỉ lưu `srs_title`, `srs_quote`, nên
  agent lấy thêm từ `options.srs` (mặc định `hisl_source/ket_qua-DUOC-full/srs.json`, khớp 266/296 ca); ca không
  có thì dùng trích dẫn làm mô tả.
- Chấm thật 296 ca là 296 lần gọi `claude -p` tuần tự, mất khá lâu: lần đầu nên thử một phần goldset.
- Agent chấm từng yêu cầu bằng `match_code`, tương đương chế độ tự động của skill, không lần theo code như khi
  chạy trong Claude Code.
- Deploy lên API chưa làm trong ví dụ này: đối soát chạy theo lô trên cả bộ tài liệu, không hợp một API trả lời
  tức thì.
