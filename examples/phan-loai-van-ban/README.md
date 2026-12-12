# Ví dụ: phân loại văn bản đến

[← README](../../README.md)

Agent **văn thư** đọc một văn bản đến (tờ trình, báo cáo, đề nghị...) và cho biết văn bản cần chuyển về **phòng
ban nào**, kèm lý do. Ví dụ này đi qua đủ hai luồng của skillops:

- **Phát triển** (thư mục này): ba bản skill v1 → v3, goldset, cách eval, API riêng, config `skillops.yaml`.
- **Ship lên prod**: deploy skill vào một project ở [../projects](../projects), mỗi project một gateway.

```
POST :8000/phan-loai-van-ban/v1/classify   {"text": "Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}
→ {"don_vi": "Phòng Kỹ thuật - CNTT", "ly_do": "sự cố, phần mềm", "skill_version": 3}
```

## Có gì trong thư mục

```
phan-loai-van-ban/
├── skillops.yaml            # config của skill (luồng phát triển): MLflow, agent, goldset, scorer, gate, API
├── data/eval.jsonl          # goldset: 13 văn bản có đáp án (text, label)
├── phan_loai_scorers.py     # scorer tự viết CoLyDo: câu trả lời có nêu lý do không
├── classify_api.py          # API riêng: kế thừa SkillAPI, route /v1/classify
├── run_demo.sh              # chạy cả hai luồng từ đầu đến cuối
└── skills/
    ├── v1/phan-loai-van-ban/    # 3 phòng ban                      → accuracy 0.54 (trượt gate)
    ├── v2/phan-loai-van-ban/    # + Phòng Kỹ thuật - CNTT, từ khóa → accuracy 0.92 (đạt)
    └── v3/phan-loai-van-ban/    # + chuẩn hóa Unicode, khoảng trắng → accuracy 1.0  (đạt)
        ├── SKILL.md                         # hướng dẫn cho agent: khi nào dùng, chạy script nào
        ├── scripts/phan_loai.py             # --text "..." → in một dòng JSON {don_vi, ly_do}
        ├── scripts/chuan_hoa.py             # chuẩn hóa văn bản trước khi so từ khóa
        ├── references/huong-dan-dinh-tuyen.md
        └── assets/bang-dinh-tuyen.json      # phòng ban + từ khóa; phòng mặc định "Văn phòng"
            assets/output-schema.json        # JSON Schema của kết quả (scorer json_schema dùng)
```

Mặc định agent dùng **model giả lập** (`agent.model: offline`, không cần API key): nó làm đúng các bước của agent
thật (đọc `SKILL.md`, chạy script mà `SKILL.md` chỉ tới), nên sửa skill thì điểm đổi thật.

## Cách eval

Mục `eval:` trong `skillops.yaml`:

| Scorer | Metric | Eval gì |
|---|---|---|
| `valid_json` | `valid_json_rate` | Câu trả lời là JSON hợp lệ |
| `exact_match` (`output_key: don_vi`) | `accuracy` | `don_vi` đúng bằng đáp án `label` |
| `json_schema` (`assets/output-schema.json`) | `schema_valid` | Kết quả khớp schema đi kèm skill |
| `custom` (`phan_loai_scorers:CoLyDo`) | `co_ly_do` | Có nêu từ khóa đã khớp (không rơi vào phòng mặc định) |

Gate để lên `@prod`: `accuracy >= 0.85` và `valid_json_rate = 1.0`; bản mới có `accuracy` thấp hơn bản đang chạy
thì bị giữ lại (`compare_metric: accuracy`).

## Luồng phát triển

Chạy trong thư mục này (cần MLflow, xem [Chạy thử ví dụ](../../README.md#chạy-thử-ví-dụ)):

```bash
cd examples/phan-loai-van-ban
export SKILLOPS_CONFIG=skillops.yaml

skillops eval --skill skills/v3/phan-loai-van-ban        # eval thư mục trên máy, in run_id
V=$(skillops register --skill skills/v3/phan-loai-van-ban)   # đăng ký → version mới (draft)
skillops eval --version "$V"                               # eval chính thức bản trong kho
skillops promote --version "$V"                            # đạt gate → @prod

skillops serve --port 8000                                 # thử API (theo @prod), không cần Redis
curl -X POST localhost:8000/v1/classify -H 'Content-Type: application/json' \
  -d '{"text":"Đề nghị thanh toán kinh phí tổ chức hội thảo quý IV"}'
```

Muốn thử một thay đổi: `cp -r skills/v3 skills/v4`, sửa `assets/bang-dinh-tuyen.json` (thêm phòng / từ khóa) hoặc
`scripts/*.py`, rồi `skillops eval --skill skills/v4/phan-loai-van-ban`. Chi tiết:
[Luồng phát triển skill](../../docs/phat-trien-skill.md).

## Luồng ship: deploy vào project

Người deploy chọn project. Hai project mẫu ở [../projects](../projects) dùng chung một Redis, mỗi project một
gateway:

```bash
cd examples/phan-loai-van-ban
skillops --project ../projects/van-thu.yaml gateway &                         # gateway của van-thu :8000
skillops --config skillops.yaml --project ../projects/van-thu.yaml deploy      # deploy @prod vào van-thu
curl -X POST localhost:8000/phan-loai-van-ban/v1/classify -H 'Content-Type: application/json' \
  -d '{"text":"Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'

skillops --project ../projects/thu-nghiem.yaml gateway &                      # project khác :8001
skillops --config skillops.yaml --project ../projects/thu-nghiem.yaml deploy

skillops --project ../projects/van-thu.yaml status                            # trạng thái project
skillops --project ../projects/van-thu.yaml undeploy                          # tắt API, gỡ skill
```

Chi tiết: [Luồng ship lên prod](../../docs/ship-len-prod.md).

## Chạy cả hai luồng một lần

```bash
bash examples/phan-loai-van-ban/run_demo.sh                                    # blue-green, project van-thu
ROLLOUT_STRATEGY=canary CANARY_STEP_INTERVAL_S=5 bash examples/phan-loai-van-ban/run_demo.sh
DEMO_SECOND_PROJECT=1 bash examples/phan-loai-van-ban/run_demo.sh             # thêm project thu-nghiem
```

| Bước | Luồng | Kết quả |
|---|---|---|
| 1 | phát triển | v1 trượt gate (accuracy 0.54), mã thoát 1 |
| 2 | phát triển | v2 lên `@prod` (0.92) |
| 3 | ship | Bật gateway của `van-thu`, deploy v2 vào `van-thu` |
| 4 | phát triển | v3 (1.0) thay v2 trên `@prod` |
| 5 | ship | Deploy v3 vào `van-thu` trong lúc có traffic: client không gặp lỗi, API v2 tắt |
| 5b | ship | (`DEMO_SECOND_PROJECT=1`) deploy v3 vào `thu-nghiem`, gateway `:8001` |
| 6 | ship | `status` của `van-thu` |

Script tự `undeploy` và tắt gateway khi kết thúc. Chạy lại sẽ được version 4, 5...; từ lần hai, v2 bị giữ lại
(`promote.kept_current`) vì `@prod` đang là bản tốt hơn. Đó là đúng thiết kế.
