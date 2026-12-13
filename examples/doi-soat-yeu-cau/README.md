# Ví dụ: skill đối soát URD ↔ SRS ↔ code trên skillops

Skill `doi-soat-yeu-cau` chấm từng yêu cầu SRS so với source code và gán một trong năm nhãn: Khớp, Khớp một phần,
Sai lệch, Chưa làm, Cần người kiểm tra. Ví dụ này đóng gói skill theo vòng đời của skillops: eval trên goldset,
register thành version, gate chặn bản kém, promote lên `@prod`.

Khác với [phan-loai-van-ban](../phan-loai-van-ban), skill này đọc cả SRS lẫn source code nên không chạy qua
deepagent "một câu text". Nó dùng [agent riêng](../../docs/phat-trien-skill.md#agent-riêng-của-skill-kế-thừa-skillopsbaseagent):
lớp `DoiSoatAgent` trong `scripts/doi_soat_agent.py` **kế thừa `skillops.BaseAgent`** và chỉ hiện thực
`predict(text)`, chấm một yêu cầu SRS mỗi lần gọi. Phần đo thời gian, dựng kết quả, ghi log là của skillops.

Giống skill gốc, **chạy skill** và **eval** là hai bước riêng:

1. `chay_skill.py` chạy skill của một version trên cả goldset, như lệnh `doisoat.py code` của skill gốc:
   mỗi yêu cầu một lời gọi Claude, **4 lời gọi song song**, có lượt kiểm tra ngược. Kết quả ghi ra
   `data/runs/<model>-<mã băm script>/srs_code.json`.
2. `skillops eval` (agent ở chế độ `replay:<model>`) chỉ **phát lại** file đó rồi so với nhãn, như `eval/src/eval.py`
   của skill gốc: **không gọi Claude**, eval lại bao nhiêu lần cũng không tốn quota.

v1 và v2 dùng chung `doisoat.py` + `ds.py` (cùng mã băm) nên chung một lần chạy skill; v2 khác ở bước kiểm tra ngược
`adversarial_heuristic.py` chạy lúc eval.

## Cấu trúc

```
phat-trien-skill/
  skillops.yaml               # kho, agent.class, scorer, gate
  doisoat_scorers.py          # chỉ số theo eval/src/eval.py của skill
  chuan_bi_du_lieu.py         # eval/labels.json -> data/goldset.jsonl + data/replay.json
  chay_skill.py               # chạy skill của một version trên goldset -> data/runs/<model>-<băm>/srs_code.json
  data/penalty_matrix.json    # ma trận phạt (chép từ skill)
  data/mau/                   # 8 yêu cầu bịa để test, không phải dữ liệu dự án
  data/goldset.jsonl          # KHÔNG commit (chứa trích đoạn SRS + code dự án)
  data/replay.json            # KHÔNG commit
  data/runs/                  # KHÔNG commit: kết quả chay_skill.py
  data/.llm_cache/            # KHÔNG commit: cache lời gọi Claude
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

## Các chế độ của agent

Chọn bằng biến `DOISOAT_MODEL` (khóa `agent.model`). Dùng biến riêng vì `.env` của repo đặt `SKILL_MODEL=offline`
cho ví dụ khác.

| `agent.model` | Agent làm gì | Gọi Claude | Cần |
|---|---|---|---|
| `replay:claude-cli:sonnet` (mặc định) | Phát lại `srs_code.json` mà `chay_skill.py --model claude-cli:sonnet` đã chạy cho script của version, rồi áp bước kiểm tra ngược | Không | Đã chạy `chay_skill.py` |
| `offline` | Phát lại nhận định thô có sẵn trong `data/replay.json` | Không | Không gì cả; dùng cho CI |
| `claude-cli:sonnet` | Chạy skill ngay trong eval: `scripts/doisoat.py` của version tìm code ứng viên trên graph, hỏi Claude Sonnet qua `claude -p` | Có, **tuần tự** từng yêu cầu (chậm) | `claude` đã đăng nhập, source code + graph (mặc định trỏ vào `hisl_source/`) |
| tên model API, vd `claude-sonnet-5-5` | Như trên nhưng gọi Anthropic API | Có, tuần tự | `ANTHROPIC_API_KEY` |

`chay_skill.py` dùng chế độ chạy thật (mặc định `claude-cli:sonnet`) nhưng chạy cả lô, song song.

Chế độ `claude-cli` gọi `claude -p --model sonnet --output-format json --json-schema ... --system-prompt ... --tools ""
--no-session-persistence` trong thư mục tạm rỗng: Claude không đọc file hay chạy lệnh, chỉ trả JSON theo schema. Mỗi
lời gọi được cache trong `data/.llm_cache` theo (model, prompt): chạy lại, hay chạy dở rồi chạy tiếp (vd khi chạm giới
hạn quota của tài khoản), chỉ gọi phần còn thiếu. Đường dẫn dữ liệu đổi bằng `DOISOAT_SRS`, `DOISOAT_SRC`,
`DOISOAT_GRAPH`.

## Chạy

```bash
docker compose up -d                       # ở gốc repo: MLflow :5001
cd examples/doi-soat-yeu-cau/phat-trien-skill
python chuan_bi_du_lieu.py --labels <thư mục skill>/eval/labels.json --out data --only-replayable

# 1. Chạy skill (gọi Claude Sonnet qua claude CLI, 4 luồng song song). Thử trước một phần: --limit 20
python chay_skill.py --skill skills/v2/doi-soat-yeu-cau --workers 4
# v1 cùng script với v2 nên dùng chung kết quả này; version đổi doisoat.py / ds.py thì chạy lại cho nó.

# 2. Eval: chỉ phát lại kết quả trên, không gọi Claude (mặc định DOISOAT_MODEL=replay:claude-cli:sonnet)
skillops --config skillops.yaml all --skill skills/v1/doi-soat-yeu-cau      # trượt gate, mã thoát 1
V=$(skillops --config skillops.yaml register --skill skills/v2/doi-soat-yeu-cau)
skillops --config skillops.yaml eval --version $V
skillops --config skillops.yaml promote --version $V                       # @prod = v2
```

Không có máy đăng nhập Claude (CI): `export DOISOAT_MODEL=offline` để phát lại `data/replay.json` thay cho bước 1.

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

## Xem kết quả trên MLflow

Mỗi lần eval là một **run** trong experiment `skill-doi-soat-yeu-cau` (http://localhost:5001 → **Experiments**).
Phân biệt các run bằng:

| Trường của run | Giá trị |
|---|---|
| param `model` | `replay:claude-cli:sonnet` (phát lại lần chạy skill bằng Sonnet), `offline` (phát lại `data/replay.json`) hoặc `claude-cli:sonnet` (gọi Claude ngay trong eval) |
| param `skill_uri` | `local:skills/v1/...` (eval thư mục trên máy) hoặc `skills:/doi-soat-yeu-cau/<n>` (version trong kho) |
| tag `eval_target` | `local` hoặc `registry` |

| Muốn xem | Ở đâu trong run |
|---|---|
| Các chỉ số (`accuracy`, `miss_rate_sai_lech`, `expected_cost`...) | Tab **Overview** → Metrics |
| Kết quả **từng yêu cầu SRS** | Tab **Artifacts** → `eval/results.json`: `inputs` (srs_id, title, quote), `expected` (nhãn chuyên gia), `output` (JSON `status`, `raw_status`, `evidence`, `note` của skill), điểm từng scorer |
| Cách eval (agent, model, scorer, gate) | `eval/recipe.json`, mã nguồn scorer trong `eval/scorers/` |
| Log của lần eval | `logs/eval.log` |
| Goldset đã dùng | `eval/dataset/` và mục **Datasets** (chứa trích đoạn SRS + code dự án: chỉ để trên MLflow nội bộ) |
| So sánh v1 và v2 | Tick hai run → **Compare** |
| Version nào đang `@prod`, điểm trên tag | **Skill Registry** → `doi-soat-yeu-cau` |

Lọc bằng Python, ví dụ các ca gold **Sai lệch** mà v2 (chạy thật) cho qua. Cần biến kết nối MinIO của `.env`
trong môi trường (`set -a; source .env; set +a` ở gốc repo) để tải được bảng kết quả:

```python
import json

import mlflow

mlflow.set_tracking_uri("http://localhost:5001")
mlflow.set_experiment("skill-doi-soat-yeu-cau")  # load_table tìm run trong experiment đang chọn
runs = mlflow.search_runs(
    filter_string="params.model = 'replay:claude-cli:sonnet' "
    "and params.skill_uri = 'skills:/doi-soat-yeu-cau/2'",
    order_by=["start_time DESC"],
    max_results=1,
)
df = mlflow.load_table("eval/results.json", run_ids=[runs.run_id[0]])
df["status"] = df["output"].map(lambda s: json.loads(s)["status"] if s else None)
lot = df[(df["expected"] == "Sai lệch") & df["status"].isin(["Khớp", "Khớp một phần"])]
print(len(lot), "ca Sai lệch bị bỏ lọt")
print(lot[["inputs", "status"]].to_string())
```

Log khi eval có `WARNING eval.sample.wrong` cho **mọi** yêu cầu, không chỉ yêu cầu sai nhãn: skillops báo một mẫu là
"chưa đạt" khi có điểm nào < 1, mà ở đây `expected_cost`, `miss_rate_*` (thấp là tốt), `diem_an_toan` và `file_recall`
thường < 1. Xem ca sai nhãn bằng cột `accuracy` = 0 trong `eval/results.json`.

Hướng dẫn chung về giao diện và truy vấn: [MLflow là gì, mục 7 và 8](../../docs/mlflow.md#7-xem-trên-giao-diện-web).

## Giới hạn

- Chế độ chạy thật cần yêu cầu SRS có `description` và `keywords`. Goldset chỉ lưu `srs_title`, `srs_quote`, nên
  agent lấy thêm từ `options.srs` (mặc định `hisl_source/ket_qua-DUOC-full/srs.json`, khớp 266/296 ca); ca không
  có thì dùng trích dẫn làm mô tả.
- Chạy skill thật trên 296 ca là khoảng 300 lời gọi `claude -p` (thêm lượt kiểm tra ngược cho một số ca), mỗi lời gọi
  khoảng 7 giây; với 4 luồng mất khoảng 10 phút. Lần đầu nên thử một phần (`--limit 20`). Lượng token chủ yếu nằm
  ở code ứng viên gửi kèm từng yêu cầu (khoảng 87% prompt), không phải phần hướng dẫn.
- Agent chấm từng yêu cầu bằng `match_code`, tương đương chế độ tự động của skill, không lần theo code như khi
  chạy trong Claude Code.
- Deploy lên API chưa làm trong ví dụ này: đối soát chạy theo lô trên cả bộ tài liệu, không hợp một API trả lời
  tức thì.
