# Ví dụ: phân loại văn bản đến

[← README](../../README.md)

Agent **văn thư** đọc một văn bản đến (tờ trình, báo cáo, đề nghị...) và cho biết văn bản cần chuyển về **phòng
ban nào**, kèm lý do. Agent là deepagent chạy bằng **Claude qua Claude Code CLI** (`claude -p`, không cần API key).
Ví dụ chia theo **hai vai**, mỗi vai một thư mục, không vai nào cần file của vai kia:

**Kịch bản demo đầy đủ, từng màn, kèm ảnh giao diện MLflow: [KICH-BAN-DEMO.md](KICH-BAN-DEMO.md).**

| Thư mục | Vai | Lo gì |
|---|---|---|
| [phat-trien-skill/](phat-trien-skill) | Người phát triển skill | **Skill** (bốn bản v1 → v4) và **eval** (goldset, scorer, gate) |
| [trien-khai/](trien-khai) | Người deploy | **Config project** (gateway, Redis, rollout) và **đóng gói skill thành API** cho từng project |

Bàn giao giữa hai vai chỉ là **tên skill + version** trong MLflow (`phan-loai-van-ban@prod`).

```
POST :8000/phan-loai-van-ban/v1/classify   {"text": "Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}
→ {"don_vi": "Phòng Kỹ thuật - CNTT", "ly_do": "sự cố, phần mềm", "skill_version": 3}      # project van-thu

POST :8001/phan-loai-van-ban/v1/invoke     {"text": "..."}
→ {"output": {"don_vi": ..., "ly_do": ...}, "raw": "...", "valid_json": true, "skill_version": 3}   # thu-nghiem
```

## Có gì trong thư mục

```
phan-loai-van-ban/
├── KICH-BAN-DEMO.md             # kịch bản demo end-to-end, ảnh trong hinh/
├── run_demo.sh                  # chạy demo từng màn (a1..a7, b1..b7) hoặc tat-ca
├── phat-trien-skill/            # NGƯỜI PHÁT TRIỂN SKILL
│   ├── skillops.yaml            #   mlflow, skill, agent (claude-cli:sonnet), eval (không có API)
│   ├── data/eval.jsonl          #   goldset duy nhất: 17 văn bản (text, label, nhom)
│   ├── phan_loai_scorers.py     #   scorer tự viết CoLyDo: câu trả lời có nêu lý do không
│   └── skills/                  #   accuracy trên goldset, gate accuracy >= 0.70:
│       ├── v1/phan-loai-van-ban/    # 3 phòng ban                              → 0.47 (trượt gate)
│       ├── v2/phan-loai-van-ban/    # + Phòng Kỹ thuật - CNTT, từ khóa         → 0.76 (đạt)
│       ├── v3/phan-loai-van-ban/    # + chuẩn hóa, từ điển nội bộ (Sen Vàng...) → 0.82 (đạt)
│       └── v4/phan-loai-van-ban/    # chỉ sửa SKILL.md + references: không khớp
│                                    # từ khóa thì Claude suy luận theo chức năng → 1.0  (đạt)
│           ├── SKILL.md                         # hướng dẫn cho agent: khi nào dùng, chạy script nào
│           ├── scripts/phan_loai.py             # --text "..." → in một dòng JSON {don_vi, ly_do}
│           ├── scripts/chuan_hoa.py             # chuẩn hóa văn bản trước khi so từ khóa
│           ├── references/huong-dan-dinh-tuyen.md
│           └── assets/bang-dinh-tuyen.json      # phòng ban + từ khóa; phòng mặc định "Văn phòng"
│               assets/output-schema.json        # định dạng đầu ra (scorer json_schema dùng; API đọc theo)
└── trien-khai/                  # NGƯỜI DEPLOY
    ├── van-thu.yaml             #   project van-thu (:8000): đóng gói bằng ClassifyAPI, câu smoke test riêng
    ├── thu-nghiem.yaml          #   project thu-nghiem (:8001): API gốc của skillops, smoke từ run eval
    └── classify_api.py          #   lớp API của van-thu: kế thừa SkillAPI, route /v1/classify
```

Agent mặc định là `claude-cli:sonnet` (`SKILL_MODEL` trong `.env`): máy chạy cần `claude` đã đăng nhập; mỗi lời gọi
được cache trong `.llm_cache/`. Không có `claude` (CI): `SKILL_MODEL=offline`, model giả lập làm đúng các bước của
agent (đọc `SKILL.md`, chạy script) nhưng không suy luận được, nên v4 có điểm như v3.

Goldset `data/eval.jsonl` có cột `nhom`: `co-tu-khoa` (13 câu có từ khóa của đơn vị), `khong-tu-khoa` (3 câu diễn đạt
khác, chỉ v4 với model thật làm đúng), `doi-chung` (1 câu đúng là Văn phòng, chặn bản mới đẩy nhầm). Mọi bản eval
trên cùng goldset nên so sánh được trên MLflow.

## Người phát triển skill: `phat-trien-skill/`

### Cách eval

Mục `eval:` trong `skillops.yaml`:

| Scorer | Metric | Eval gì |
|---|---|---|
| `valid_json` | `valid_json_rate` | Câu trả lời là JSON hợp lệ |
| `exact_match` (`output_key: don_vi`) | `accuracy` | `don_vi` đúng bằng đáp án `label` |
| `json_schema` (`assets/output-schema.json`) | `schema_valid` | Kết quả khớp schema đi kèm skill |
| `custom` (`phan_loai_scorers:CoLyDo`) | `co_ly_do` | Có nêu căn cứ (từ khóa đã khớp hoặc "suy luận: ..."), không rơi vào phòng mặc định |

Gate để lên `@prod`: `accuracy >= 0.70` và `valid_json_rate = 1.0`; bản mới có `accuracy` thấp hơn bản đang chạy
thì bị giữ lại (`compare_metric: accuracy`). `trace: true`: mỗi câu của goldset một trace trên tab **Traces** của run
(agent đọc file nào, chạy script nào, trả gì, bao nhiêu token), điểm từng scorer ghi lên trace. Goldset được đăng ký
thành evaluation dataset: chế độ **GenAI** của MLflow (Datasets, Evaluation runs, Compare) xem được mọi chỉ số, chế độ
**Model training** vẫn như cũ. Xem [KICH-BAN-DEMO.md, mục A10](KICH-BAN-DEMO.md#a10-mọi-chỉ-số-trên-chế-độ-genai-datasets-evaluation-runs-compare-3-phút).

### Lệnh

Chạy trong `phat-trien-skill/` (cần MLflow, xem [Chạy thử ví dụ](../../README.md#chạy-thử-ví-dụ)):

```bash
cd examples/phan-loai-van-ban/phat-trien-skill
export SKILLOPS_CONFIG=skillops.yaml

skillops eval --skill skills/v4/phan-loai-van-ban            # eval thư mục trên máy, in run_id
V=$(skillops register --skill skills/v4/phan-loai-van-ban)   # đăng ký → version mới (draft)
skillops eval --version "$V"                                 # eval chính thức: ghi điểm + agent lên version
skillops promote --version "$V"                              # đạt gate → @prod (bàn giao)

skillops serve --port 8000                                   # thử nhanh qua API gốc, không cần Redis
curl -X POST localhost:8000/v1/invoke -H 'Content-Type: application/json' \
  -d '{"text":"Đề nghị thanh toán kinh phí tổ chức hội thảo quý IV"}'
```

Muốn thử một thay đổi: `cp -r skills/v4 skills/v5`, sửa `SKILL.md`, `references/`, `assets/bang-dinh-tuyen.json`
hoặc `scripts/*.py`, rồi `skillops eval --skill skills/v5/phan-loai-van-ban` và xem run mới trên MLflow. Chi tiết:
[Luồng phát triển skill](../../docs/phat-trien-skill.md).

## Người deploy: `trien-khai/`

Hai project dùng chung một Redis, mỗi project một gateway và **một cách đóng gói API**:

| File | Project | Gateway | Cổng API | Đóng gói skill `phan-loai-van-ban` |
|---|---|---|---|---|
| [van-thu.yaml](trien-khai/van-thu.yaml) | `van-thu` | `:8000` | `8101-8199` | `ClassifyAPI` (`POST /v1/classify` → `don_vi`, `ly_do`), 2 câu smoke test riêng |
| [thu-nghiem.yaml](trien-khai/thu-nghiem.yaml) | `thu-nghiem` | `:8001` | `8201-8299` | API gốc (`POST /v1/invoke`), smoke test lấy goldset trong run eval |

Không lệnh nào ở đây cần `skillops.yaml`, goldset, scorer hay `skills/`: skill lấy từ MLflow theo tên, agent đã
eval nằm trong tag của version.

```bash
cd examples/phan-loai-van-ban/trien-khai

skillops --project van-thu.yaml gateway &                              # gateway của van-thu :8000
skillops --project van-thu.yaml deploy --skill phan-loai-van-ban       # deploy @prod vào van-thu
curl -X POST localhost:8000/phan-loai-van-ban/v1/classify -H 'Content-Type: application/json' \
  -d '{"text":"Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'

skillops --project thu-nghiem.yaml gateway &                           # project khác :8001
skillops --project thu-nghiem.yaml deploy --skill phan-loai-van-ban
curl -X POST localhost:8001/phan-loai-van-ban/v1/invoke -H 'Content-Type: application/json' \
  -d '{"text":"Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'

skillops --project van-thu.yaml status                                 # trạng thái project
skillops --project van-thu.yaml rollback --skill phan-loai-van-ban     # quay lại version trước
skillops --project van-thu.yaml undeploy                               # tắt API, gỡ skill
```

Log của các tiến trình API nằm trong `trien-khai/logs/` (`log.dir`). Chi tiết:
[Luồng ship lên prod](../../docs/ship-len-prod.md).

## Chạy demo

```bash
bash examples/phan-loai-van-ban/run_demo.sh chuan-bi    # kiểm tra máy
bash examples/phan-loai-van-ban/run_demo.sh a1          # từng màn: a1..a7 (phát triển), b1..b7 (deploy)
bash examples/phan-loai-van-ban/run_demo.sh tat-ca      # chạy hết theo thứ tự rồi dọn dẹp (tổng duyệt)
bash examples/phan-loai-van-ban/run_demo.sh don-dep     # undeploy, tắt gateway
```

| Màn | Vai | Kết quả |
|---|---|---|
| a1 | phát triển | Cấu trúc skill theo chuẩn |
| a2 | phát triển | v1 trượt gate (accuracy 0.47), mã thoát 1 |
| a3 | phát triển | v2 (0.76) lên `@prod`: bàn giao `phan-loai-van-ban` |
| b1 | deploy | Bật gateway `van-thu`, deploy `@prod` → API v2 (`/v1/classify`), kiểm tra `status` |
| a4 | phát triển | v3 (0.82) thay v2 trên `@prod` |
| b2 | deploy | Deploy v3 (blue-green) trong lúc có traffic: client không lỗi |
| a5 | phát triển | Đọc kết quả từng mẫu của `@prod` trên MLflow UI: nhóm lỗi là văn bản không khớp từ khóa |
| a6 | phát triển | v4 (chỉ sửa SKILL.md, 1.0) thay v3 trên `@prod` |
| a7 | phát triển | (tùy chọn) cùng v4, model haiku |
| b3 | deploy | Deploy v4 bằng canary trong lúc có traffic: câu trả lời đổi theo version |
| b4 | deploy | Nghiệm thu: `status`, header `X-Upstream-Version` |
| b5 | deploy | Rollback rồi deploy lại |
| b6 | deploy | Version chưa eval bị từ chối deploy |
| b7 | deploy | (tùy chọn) cùng skill vào `thu-nghiem` (:8001, API gốc `/v1/invoke`) |

Muốn số version bắt đầu từ 1 và `@prod` chưa trỏ đi đâu: làm sạch kho trước
([Kịch bản, mục 1.3](KICH-BAN-DEMO.md#13-làm-sạch-kho-trước-buổi-demo)). Phần deploy cần Linux, macOS hoặc WSL2.
