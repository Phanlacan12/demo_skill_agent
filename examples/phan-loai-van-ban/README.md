# Ví dụ: phân loại văn bản đến

[← README](../../README.md)

Agent **văn thư** đọc một văn bản đến (tờ trình, báo cáo, đề nghị...) và cho biết văn bản cần chuyển về **phòng
ban nào**, kèm lý do. Ví dụ chia theo **hai vai**, mỗi vai một thư mục, không vai nào cần file của vai kia:

| Thư mục | Vai | Lo gì |
|---|---|---|
| [phat-trien-skill/](phat-trien-skill) | Người phát triển skill | **Skill** (ba bản v1 → v3) và **eval** (goldset, scorer, gate) |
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
├── run_demo.sh                  # đóng cả hai vai, mỗi vai chạy trong thư mục của mình
├── phat-trien-skill/            # NGƯỜI PHÁT TRIỂN SKILL
│   ├── skillops.yaml            #   mlflow, skill, agent, eval (không có API)
│   ├── data/eval.jsonl          #   goldset: 13 văn bản có đáp án (text, label)
│   ├── phan_loai_scorers.py     #   scorer tự viết CoLyDo: câu trả lời có nêu lý do không
│   └── skills/
│       ├── v1/phan-loai-van-ban/    # 3 phòng ban                      → accuracy 0.54 (trượt gate)
│       ├── v2/phan-loai-van-ban/    # + Phòng Kỹ thuật - CNTT, từ khóa → accuracy 0.92 (đạt)
│       └── v3/phan-loai-van-ban/    # + chuẩn hóa Unicode, khoảng trắng → accuracy 1.0  (đạt)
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

Mặc định agent dùng **model giả lập** (`agent.model: offline`, không cần API key): nó làm đúng các bước của agent
thật (đọc `SKILL.md`, chạy script mà `SKILL.md` chỉ tới), nên sửa skill thì điểm đổi thật.

## Người phát triển skill: `phat-trien-skill/`

### Cách eval

Mục `eval:` trong `skillops.yaml`:

| Scorer | Metric | Eval gì |
|---|---|---|
| `valid_json` | `valid_json_rate` | Câu trả lời là JSON hợp lệ |
| `exact_match` (`output_key: don_vi`) | `accuracy` | `don_vi` đúng bằng đáp án `label` |
| `json_schema` (`assets/output-schema.json`) | `schema_valid` | Kết quả khớp schema đi kèm skill |
| `custom` (`phan_loai_scorers:CoLyDo`) | `co_ly_do` | Có nêu từ khóa đã khớp (không rơi vào phòng mặc định) |

Gate để lên `@prod`: `accuracy >= 0.85` và `valid_json_rate = 1.0`; bản mới có `accuracy` thấp hơn bản đang chạy
thì bị giữ lại (`compare_metric: accuracy`).

### Lệnh

Chạy trong `phat-trien-skill/` (cần MLflow, xem [Chạy thử ví dụ](../../README.md#chạy-thử-ví-dụ)):

```bash
cd examples/phan-loai-van-ban/phat-trien-skill
export SKILLOPS_CONFIG=skillops.yaml

skillops eval --skill skills/v3/phan-loai-van-ban            # eval thư mục trên máy, in run_id
V=$(skillops register --skill skills/v3/phan-loai-van-ban)   # đăng ký → version mới (draft)
skillops eval --version "$V"                                 # eval chính thức: ghi điểm + agent lên version
skillops promote --version "$V"                              # đạt gate → @prod (bàn giao)

skillops serve --port 8000                                   # thử nhanh qua API gốc, không cần Redis
curl -X POST localhost:8000/v1/invoke -H 'Content-Type: application/json' \
  -d '{"text":"Đề nghị thanh toán kinh phí tổ chức hội thảo quý IV"}'
```

Muốn thử một thay đổi: `cp -r skills/v3 skills/v4`, sửa `assets/bang-dinh-tuyen.json` (thêm phòng / từ khóa) hoặc
`scripts/*.py`, rồi `skillops eval --skill skills/v4/phan-loai-van-ban`. Chi tiết:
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

## Chạy cả hai vai một lần

```bash
bash examples/phan-loai-van-ban/run_demo.sh                                    # blue-green, project van-thu
ROLLOUT_STRATEGY=canary CANARY_STEP_INTERVAL_S=5 bash examples/phan-loai-van-ban/run_demo.sh
DEMO_SECOND_PROJECT=1 bash examples/phan-loai-van-ban/run_demo.sh             # thêm project thu-nghiem
```

| Bước | Vai | Kết quả |
|---|---|---|
| 1 | phát triển | v1 trượt gate (accuracy 0.54), mã thoát 1 |
| 2 | phát triển | v2 lên `@prod` (0.92): bàn giao `phan-loai-van-ban` |
| 3 | deploy | Bật gateway của `van-thu`, `deploy --skill phan-loai-van-ban` → API v2 (`/v1/classify`) |
| 4 | phát triển | v3 (1.0) thay v2 trên `@prod` |
| 5 | deploy | Deploy v3 vào `van-thu` trong lúc có traffic: client không gặp lỗi, API v2 tắt |
| 5b | deploy | (`DEMO_SECOND_PROJECT=1`) deploy v3 vào `thu-nghiem`, gateway `:8001`, API gốc `/v1/invoke` |
| 6 | deploy | `status` của `van-thu` |

Script tự `undeploy` và tắt gateway khi kết thúc. Chạy lại sẽ được version 4, 5...; từ lần hai, v2 bị giữ lại
(`promote.kept_current`) vì `@prod` đang là bản tốt hơn. Đó là đúng thiết kế.
