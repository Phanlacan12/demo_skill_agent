# Demo: quản lý phiên bản skill cho AI agent bằng MLflow

Tài liệu này viết cho người **chưa từng dùng MLflow**.

- Mục 1 và 2: demo làm gì, các khái niệm MLflow cần biết.
- Mục 3: một skill gồm những gì (chuẩn Agent Skills mà deepagents dùng) và agent dùng nó ra sao.
- Mục 4: hai luồng làm việc, **phát triển skill** và **đưa lên prod thành API**.
- Mục 5 đến 9: cài đặt và chạy thử lần đầu.
- Mục 10 trở đi: xem kết quả, chi tiết phần chấm điểm, tra cứu lệnh, kiến trúc code, chuẩn log, xử lý lỗi.

---

## 1. Demo này giải quyết bài toán gì?

Ta có một AI agent làm việc của văn thư: nhận trích yếu một văn bản đến, rồi cho biết văn bản đó cần chuyển
cho phòng ban nào. Ví dụ:

> "Báo cáo sự cố phần mềm eOffice không gửi được văn bản" → **Phòng Kỹ thuật - CNTT**

Agent biết cách phân loại nhờ một **skill**: một thư mục gồm file hướng dẫn `SKILL.md`, script Python, dữ liệu
và tài liệu tham khảo (xem mục 3). Muốn agent làm tốt hơn, ta sửa các file trong skill.

Sửa skill nhiều lần thì phát sinh mấy câu hỏi:

- Bản sửa mới có thật sự tốt hơn bản cũ không? Tốt hơn bao nhiêu?
- Bản nào đang chạy thật cho người dùng?
- Bản mới lỗi thì làm sao quay lại bản cũ nhanh?
- Ba tháng sau, làm sao biết bản đang chạy có nội dung gì và đã được chấm điểm ra sao?

Demo này trả lời các câu hỏi trên bằng **MLflow**.

## 2. MLflow là gì? Các khái niệm cần biết

**MLflow** là một phần mềm mã nguồn mở dùng để theo dõi và quản lý các mô hình AI. Ta cài nó thành một
**server**, có giao diện web. Code Python gửi dữ liệu lên server qua thư viện `mlflow`. Trong demo này ta dùng
hai phần của MLflow:

| Phần | Giống như | Dùng để |
|---|---|---|
| **Tracking** (theo dõi thí nghiệm) | sổ ghi chép kết quả thí nghiệm | lưu kết quả mỗi lần chấm điểm một bản skill |
| **Skill Registry** (kho skill) | kho lưu trữ có đánh số phiên bản | lưu từng bản skill, đánh dấu bản nào đang chạy |

### Thuật ngữ

| Thuật ngữ | Nghĩa | Trong demo này |
|---|---|---|
| **Tracking server** | Server MLflow nhận và lưu dữ liệu, có giao diện web | http://localhost:5001 |
| **Experiment** | Một "cuốn sổ" gom các lần thử cùng chủ đề | `skill-phan-loai-van-ban` |
| **Run** | Một lần thử, một trang trong cuốn sổ | mỗi lần chấm điểm một bản skill là một run |
| **Param** (tham số) | Thông tin đầu vào của lần thử | bản skill nào, model nào, bao nhiêu mẫu |
| **Metric** (chỉ số) | Con số kết quả | độ chính xác, độ trễ |
| **Artifact** | File đính kèm vào run | bảng kết quả chi tiết từng mẫu |
| **Skill Registry** | Kho lưu các bản skill | skill tên `phan-loai-van-ban` |
| **Skill version** | Một bản skill trong kho, được đánh số 1, 2, 3, ... tự động | `skills:/phan-loai-van-ban/2` là bản số 2 |
| **Alias** (bí danh) | Một cái tên gắn vào một version, chuyển sang version khác được | `@prod` = bản đang chạy thật |
| **Tag** (nhãn) | Ghi chú dạng `khóa = giá trị` gắn vào version | `accuracy = 1.0`, `stage = prod` |
| **Status** (trạng thái) | Tình trạng của version | `draft` (nháp), `active` (đang dùng), `deprecated` (đã thay) |
| **Digest** | "Dấu vân tay" của toàn bộ thư mục skill | hai version cùng digest thì nội dung giống hệt nhau |
| **Register** | Đưa một thư mục skill vào kho thành version mới | lệnh `register` |
| **Pull** | Tải nội dung một version từ kho về máy | agent và API đều pull skill từ kho |

Cách viết `skills:/phan-loai-van-ban/2` (theo số version) hoặc `skills:/phan-loai-van-ban@prod` (theo alias) là
"địa chỉ" của một skill trong kho.

### Luồng của demo

```mermaid
flowchart LR
    src["Thư mục skill<br/>skills/vN"] -->|"① register"| draft["Version mới trong kho<br/>status: draft"]
    draft -->|"② eval"| run["Run trong MLflow<br/>điểm + kết quả từng câu"]
    run --> gate{"③ promote<br/>đủ điểm?"}
    gate -->|"có"| prod["Gắn @prod, status: active<br/>bản @prod cũ → deprecated"]
    gate -->|"không"| rej["Giữ draft<br/>stage: rejected"]
    prod -->|"④ serve"| api["API tải bản @prod<br/>và trả lời người dùng"]
```

Điểm quan trọng: bản được chấm điểm và bản được đưa ra phục vụ là **cùng một version trong kho**. Nội dung
được kiểm "dấu vân tay" mỗi lần tải về, nên không thể có chuyện chấm bản này mà chạy bản khác.

> Skill Registry là tính năng mới, có từ MLflow 3.18 và vẫn đang ở giai đoạn thử nghiệm (experimental).
> Cách dùng có thể thay đổi ở các bản MLflow sau.

## 3. Một skill gồm những gì?

Skill theo chuẩn **Agent Skills** (chuẩn mà skill của Claude dùng, và deepagents hỗ trợ): một thư mục có file
`SKILL.md` ở gốc, kèm các thư mục phụ trợ.

```
skills/v3/phan-loai-van-ban/
├── SKILL.md                         # bắt buộc: phần đầu khai báo (frontmatter) + hướng dẫn cho agent
├── scripts/                         # code agent chạy được bằng tool execute
│   ├── phan_loai.py                 #   điểm vào: --text "..." → in một dòng JSON
│   └── chuan_hoa.py                 #   hàm phụ: chuẩn hóa văn bản trước khi so từ khóa
├── references/                      # tài liệu agent chỉ đọc khi cần
│   └── huong-dan-dinh-tuyen.md      #   chức năng từng phòng, quy tắc khi khớp nhiều phòng
└── assets/                          # dữ liệu, mẫu dùng trong lúc chạy
    ├── bang-dinh-tuyen.json         #   bảng "phòng nào, từ khóa nào", phòng mặc định
    └── output-schema.json           #   JSON Schema của kết quả
```

### Phần đầu `SKILL.md` (frontmatter)

```yaml
---
name: phan-loai-van-ban
description: Phân loại văn bản đến ... về đúng đơn vị xử lý. Dùng khi ...
license: Nội bộ
compatibility: Cần tool execute để chạy script Python 3.10+ (chỉ dùng thư viện chuẩn).
allowed-tools: read_file execute
metadata:
  version: "3"
  changelog: "..."
---
```

| Trường | Bắt buộc | Ý nghĩa |
|---|---|---|
| `name` | có | Tên skill: chữ thường, số, gạch nối. Cũng là tên skill trong kho MLflow |
| `description` | có | Skill làm gì và **khi nào** dùng. Agent dựa vào đây để quyết định có mở skill không |
| `license`, `compatibility` | không | Giấy phép, yêu cầu môi trường |
| `allowed-tools` | không | Tool mà skill cần. deepagents chỉ hiển thị cho agent xem, không dùng để chặn |
| `metadata` | không | Thông tin thêm. Demo dùng `version` (gắn vào tag `skill_version`) và `changelog` |

Phần còn lại của `SKILL.md` là hướng dẫn bằng ngôn ngữ thường: khi nào dùng, quy trình (chạy script nào, với
tham số gì), xử lý khi lỗi, định dạng đầu ra.

### Agent dùng skill như thế nào

deepagents làm theo kiểu "mở dần" (progressive disclosure): ban đầu agent chỉ thấy `name` và `description`,
đến khi cần mới đọc tiếp.

```mermaid
sequenceDiagram
    participant U as Người dùng / API
    participant A as Agent (deepagents)
    participant S as Thư mục skill
    U->>A: "Báo cáo sự cố phần mềm eOffice"
    Note over A: Lời nhắc hệ thống chỉ có name + description của skill
    A->>S: read_file /skills/phan-loai-van-ban/SKILL.md
    S-->>A: Quy trình: chạy scripts/phan_loai.py --text "..."
    A->>S: execute: python /skills/phan-loai-van-ban/scripts/phan_loai.py --text "..."
    S-->>A: {"don_vi": "Phòng Kỹ thuật - CNTT", "ly_do": "sự cố, phần mềm"}
    A-->>U: Trả về đúng JSON đó
```

Script lỗi thì `SKILL.md` hướng dẫn agent đọc `references/` rồi tự phân loại theo `assets/bang-dinh-tuyen.json`.

### Script được chạy an toàn đến đâu

Tool `execute` của agent **chỉ chạy được** lệnh dạng `python /skills/<skill>/scripts/<file>.py [tham số]`
(lớp `SkillScriptBackend` trong `skillops/agent.py`):

- Lệnh được tách thành từng phần rồi chạy thẳng bằng Python, **không qua shell**, nên các ký tự nối lệnh như
  `;`, `|`, `$( )` không có tác dụng. Mọi lệnh khác (`ls`, `curl`, đọc file ngoài skill...) đều bị từ chối.
- Script chạy với môi trường gần như rỗng (không thấy các biến trong `.env`), có giới hạn thời gian 30 giây.

Dù vậy, script vẫn là code chạy trên máy chủ API. **Ai đăng ký được skill vào kho thì coi như được quyền deploy
code**, nên cần phân quyền ghi vào kho như phân quyền deploy. Ở môi trường thật nên chạy script trong container
cô lập.

### Ba bản skill mẫu

Cả ba cùng cấu trúc trên, chỉ khác nội dung:

| Bản | Thay đổi | Điểm trên goldset 13 câu |
|---|---|---|
| `skills/v1` | 3 phòng: Tài chính - Kế toán, Tổ chức - Nhân sự, Văn phòng | 0.54 (trượt) |
| `skills/v2` | Thêm Phòng Kỹ thuật - CNTT, thêm từ khóa tạm ứng, chi phí, khen thưởng | 0.92 (đạt) |
| `skills/v3` | `chuan_hoa.py` chuẩn hóa Unicode và gộp khoảng trắng thừa (văn bản dán từ PDF) | 1.0 (đạt) |

*Goldset* là tập câu mẫu đã có đáp án đúng, dùng để chấm điểm skill (file `data/eval.jsonl`, xem mục 11).

## 4. Hai luồng làm việc

Có hai luồng, thường do hai vai khác nhau phụ trách:

| | Luồng A: phát triển skill | Luồng B: đưa lên prod thành API |
|---|---|---|
| Ai làm | Người viết skill (BA, dev) | Người vận hành, hoặc CI tự động |
| Làm gì | Sửa skill, chấm điểm, sửa tiếp đến khi đạt | Duyệt một version, gắn `@prod`, API phục vụ bản đó |
| Kết quả | Một version trong kho, có điểm | API trả lời người dùng bằng version đó |
| Ảnh hưởng người dùng | Không. Version mới chỉ ở trạng thái `draft` | Có, từ lúc API nạp bản mới |

**Nguyên tắc: mọi lần chạy thử skill đều được ghi lên MLflow.** Không có lệnh nào chạy thử skill mà không ghi
lại. Muốn thử thì chấm điểm bằng `eval`.

```mermaid
flowchart TB
    subgraph A["Luồng A: phát triển skill (bản draft, người dùng không bị ảnh hưởng)"]
        A1["A1. Tạo thư mục skills/vN"] --> A2["A2. Sửa SKILL.md, scripts, assets<br/>bổ sung goldset"]
        A2 --> A3["A3. eval --skill skills/vN<br/>chấm cả goldset, ghi run lên MLflow"]
        A3 --> Q{"Đạt ngưỡng gate?"}
        Q -->|"chưa"| A2
        Q -->|"đạt"| A4["A4. register<br/>→ version n, status: draft"]
        A4 --> A5["A5. eval --version n<br/>điểm chính thức, ghi lên version"]
    end

    subgraph B["Luồng B: đưa lên prod thành API"]
        B1{"B1. promote --version n<br/>qua gate?"}
        B1 -->|"đạt"| P["Gắn @prod, status: active<br/>bản @prod cũ → deprecated"]
        B1 -->|"trượt"| R["Giữ draft<br/>stage: rejected"]
        P --> B2["B2. API tải skills:/…@prod<br/>dựng agent, mở POST /v1/classify"]
        B2 --> B3["B3. Có bản mới:<br/>POST /admin/reload"]
        B2 -.->|"bản mới lỗi"| B4["B4. set-alias @prod về bản cũ<br/>+ POST /admin/reload"]
    end

    A5 -->|"chuyển version n"| B1
    R -.->|"sửa tiếp"| A2
```

Phải cài đặt xong các mục 5 đến 8 thì các lệnh bên dưới mới chạy được.

### Luồng A: phát triển skill

**A1. Tạo thư mục cho bản mới** bằng cách sao chép bản gần nhất:

```bash
cp -r skills/v3 skills/v4
```

**A2. Sửa skill và goldset.** Tùy thay đổi mà sửa file tương ứng trong `skills/v4/phan-loai-van-ban/`:

| Muốn | Sửa |
|---|---|
| Thêm phòng, thêm hay bớt từ khóa, đổi phòng mặc định | `assets/bang-dinh-tuyen.json` |
| Đổi cách xử lý (chuẩn hóa, cách chọn khi khớp nhiều phòng...) | `scripts/*.py` |
| Đổi quy trình, cách xử lý lỗi, định dạng đầu ra | `SKILL.md`, `assets/output-schema.json` |
| Thêm kiến thức để agent tra cứu khi cần | `references/*.md` |

Luôn làm thêm:

- Trong `SKILL.md`, tăng `version:` (ví dụ `"4"`) và ghi lý do vào `changelog:`. Giữ nguyên `name:`.
- Thêm phòng mới hoặc tình huống mới thì thêm câu tương ứng vào `data/eval.jsonl` (mục 11). Không có câu kiểm
  tra thì điểm sẽ không phản ánh phần vừa sửa.

**A3. Chấm điểm bản đang sửa trên cả goldset.** Lệnh này **luôn ghi kết quả lên MLflow**:

```bash
python pipeline.py eval --skill skills/v4/phan-loai-van-ban
```

Log in ra (mục 15 giải thích cách đọc), câu nào sai có một dòng `eval.sample.wrong`:

```
... INFO    pipeline eval.start run_id=4a60… skill_uri=local:skills/v4/phan-loai-van-ban eval_target=local ... | Bắt đầu chấm điểm
... WARNING pipeline eval.sample.wrong run_id=4a60… index=3 text="Đề nghị tạm ứng …" label="Phòng Tài chính - Kế toán" pred="Văn phòng" ... | Agent trả lời sai
... INFO    pipeline eval.done run_id=4a60… accuracy=1.0 valid_json_rate=1.0 correct=13 total=13 gate_passed=true | Chấm điểm xong
```

Mỗi lần chạy tạo một run trong experiment `skill-phan-loai-van-ban`. Run này:

- có tag `eval_target = local` và param `skill_uri = local:skills/v4/phan-loai-van-ban`,
- lưu kèm **toàn bộ thư mục skill đã chấm** (thư mục `skill_src` trong Artifacts), vì bản này chưa nằm trong kho,
- lưu kèm log của lần chấm (`logs/eval.log` trong Artifacts),
- có param `skill_digest` là dấu vân tay nội dung, tính giống hệt cách của kho.

Dòng `eval.done` cho biết điểm đã **đạt ngưỡng gate** hay chưa (`gate_passed`). Ở đây chỉ báo trước, chưa đổi gì
trong kho.

- Chưa đạt: xem các dòng `eval.sample.wrong`, hoặc file `eval/results.json` trên giao diện web (mục 10), quay lại A2 sửa
  tiếp rồi chạy lại A3. Mọi lần thử đều nằm trên MLflow để so sánh với nhau, và không tạo version thừa trong kho.
- Đạt: sang A4.

**A4. Đăng ký vào kho**

```bash
python pipeline.py register --skill skills/v4/phan-loai-van-ban
# 8                                         ← stdout: số version, ví dụ 8
# ... INFO skillops.registry registry.register skill_uri=skills:/phan-loai-van-ban/8 status=draft ... (log)
```

Lệnh chỉ in số version ra stdout (log đi ra stderr), nên script có thể lấy thẳng: `V=$(python pipeline.py register --skill ...)`.

Cả thư mục (SKILL.md, scripts, references, assets) được đóng gói thành một version, trạng thái `draft`.
**API không bị ảnh hưởng**, vì API chỉ dùng bản mang `@prod`. Nếu không sửa gì sau A3, digest của version này
trùng với param `skill_digest` của run A3.

**A5. Chấm điểm chính thức version trong kho**

```bash
python pipeline.py eval --version 8
```

Khác A3 ở chỗ: lệnh tải version 8 **từ kho** về rồi mới chấm, tạo một run có tag `eval_target = registry`, và ghi
điểm lên chính version 8. Bước promote (B1) chỉ đọc điểm này, nên không thể đưa lên prod một bản chưa được chấm
từ kho.

Đạt (`accuracy` ≥ 0.85, `valid_json_rate` = 1, không thấp hơn bản `@prod` hiện tại): báo số version cho người
làm luồng B.

Gộp A4 và A5 thành một lệnh: `python pipeline.py all --skill skills/v4/phan-loai-van-ban`. Lệnh này chạy tiếp
cả B1, tức tự lên `@prod` nếu đạt.

### Luồng B: đưa lên prod thành API

**B1. Xét duyệt version**

```bash
python pipeline.py promote --version 8
```

Lệnh đọc điểm đã chấm ở A5 và kiểm tra:

| Kết quả | Dòng log | Mã thoát |
|---|---|---|
| Chưa được chấm | `ERROR promote.no_eval` | 1 |
| Không đạt ngưỡng: giữ `draft`, gắn tag `stage=rejected` | `WARNING promote.rejected` | 1 |
| Đạt nhưng điểm thấp hơn bản `@prod` hiện tại: giữ nguyên | `WARNING promote.kept_current` | 1 |
| Đạt: version 8 thành `active`, gắn `@prod`, bản `@prod` cũ thành `deprecated` | `INFO promote.done` | 0 |

Nhờ mã lỗi, có thể đặt lệnh này trong CI làm bước chặn tự động.

**B2. API được đóng gói thế nào**

API (`api.py`) **không chứa sẵn skill**. Khi khởi động, nó:

1. Hỏi MLflow xem `@prod` đang trỏ tới version nào.
2. Tải đúng version đó từ kho về, gồm cả scripts và assets (MLflow kiểm dấu vân tay nội dung).
3. Dựng agent với skill vừa tải và mở các endpoint.

| Endpoint | Dùng để |
|---|---|
| `POST /v1/classify` | Gửi `{"text": "..."}`, nhận `{"don_vi", "ly_do", "skill_version"}` |
| `GET /health` | Xem API đang chạy version nào, digest nào |
| `POST /admin/reload` | Nạp lại bản `@prod` mới nhất mà không cần tắt API |

Vì vậy, máy chạy API chỉ cần code (`api.py`, `skillops/`), thư viện (`requirements.txt`) và file `.env` trỏ tới
MLflow server. Không cần thư mục `skills/`. Đổi bản skill, kể cả đổi script, không cần build hay deploy lại API.

Bật API:

```bash
python pipeline.py serve --port 8000
# hoặc gọi thẳng uvicorn (hay dùng khi deploy):
uvicorn api:app --host 0.0.0.0 --port 8000
```

Kiểm tra:

```bash
curl localhost:8000/health
# {"skill":"skills:/phan-loai-van-ban@prod","version":8,"skill_version":"4","digest":"..."}
curl -X POST localhost:8000/v1/classify -H 'Content-Type: application/json' \
  -d '{"text":"Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'
# {"don_vi":"Phòng Kỹ thuật - CNTT","ly_do":"sự cố, phần mềm","skill_version":8}
```

**B3. Cập nhật bản mới khi API đang chạy.** Sau khi promote một version mới:

```bash
curl -X POST localhost:8000/admin/reload
```

Promote **không tự báo** cho API. Phải gọi reload (hoặc khởi động lại API) thì API mới dùng bản mới. Trong lúc
reload, các request đang chạy vẫn dùng bản cũ cho tới khi xong. Chạy nhiều bản API cùng lúc thì gọi reload cho
từng bản.

**B4. Quay lại bản cũ khi bản mới có vấn đề**

```bash
set -a; source .env; set +a
mlflow skills set-alias skills:/phan-loai-van-ban --alias prod --version 7
curl -X POST localhost:8000/admin/reload
```

Lệnh `set-alias` chuyển thẳng `@prod`, không qua bước kiểm điểm.

> Lưu ý khi đưa ra môi trường thật: endpoint `/admin/reload` trong demo **không có xác thực**. Ai gọi được API
> cũng gọi được endpoint này. Cần chặn nó lại (đặt sau mạng nội bộ hoặc thêm khóa bảo vệ) trước khi mở API
> ra ngoài. Các lời gọi `/v1/classify` hiện không được ghi lên MLflow.

### Luồng C: đưa lên nền tảng Agent Review (agent A2A)

Nền tảng Agent Review không gọi `/v1/classify`. Nó chỉ tích hợp agent theo hợp đồng A2A `agent-a2a/v1` 1.8.0
(extension `urn:agent-review:review:v1`). Bản `@prod` vì vậy được **đóng gói thành image agent A2A**. Agent gọi LLM
theo cách 2 (`direct`): tự gọi Anthropic API bằng khoá của kết nối AI người chạy, không qua LLM gateway.

```bash
python pipeline.py all --skill skills/v3/phan-loai-van-ban   # register → eval → promote → package, in 1.<N>.0
make agent-image V=<N>                                       # package + docker build agent-phan-loai-van-ban:1.<N>.0
```

Khác Luồng B: skill **đóng cứng vào image** (`agent/build/`), image không gọi MLflow và không có `/admin/reload`.
Mỗi bản skill N là một phiên bản agent `1.N.0` riêng, đăng ký và phê duyệt riêng trên nền tảng. Chi tiết (biến
môi trường, khoá RSA, triển khai, đăng ký, đối chiếu từng API của hợp đồng): [agent/README.md](agent/README.md).

---

## 5. Chuẩn bị máy

| Cần có | Ghi chú |
|---|---|
| **Docker Desktop** | Dùng để chạy MLflow server mà không phải cài tay. Cài từ trang của Docker |
| **Python 3.11** | Đã chạy thử với 3.11. Python 3.14 hiện chưa cài được đủ thư viện |
| **uv** | Công cụ tạo môi trường Python và cài thư viện mà `make venv` dùng. Cài: `curl -LsSf https://astral.sh/uv/install.sh \| sh`. Nếu máy chưa có Python 3.11, uv tự tải về |
| Các cổng 5001, 5432, 9000, 9001 chưa bị chương trình khác dùng | Trên macOS, cổng 5000 bị AirPlay chiếm nên MLflow dùng cổng 5001 |

Mọi lệnh bên dưới gõ trong Terminal, tại thư mục `skill-pipeline-demo/`.

## 6. Bật MLflow server

```bash
docker compose up -d
```

Lệnh này bật 3 chương trình chạy nền (khai báo trong file `docker-compose.yml`):

| Chương trình | Vai trò | Địa chỉ |
|---|---|---|
| **MLflow** (bản 3.18.1) | Server chính và giao diện web | http://localhost:5001 |
| **Postgres** | Cơ sở dữ liệu: lưu danh sách run, version, alias, tag | localhost:5432 (tài khoản `mlflow` / `mlflow`) |
| **MinIO** | Kho file: lưu nội dung skill và file kết quả | http://localhost:9001 (tài khoản `minioadmin` / `minioadmin`) |

**Lần đầu** mất khoảng vài phút, vì chương trình MLflow phải tự tải và cài đặt. Kiểm tra đã sẵn sàng chưa:

```bash
curl localhost:5001/health     # in ra OK là xong
curl localhost:5001/version    # in ra 3.18.1
```

Nếu chưa thấy `OK`, xem server đang làm gì bằng `docker logs -f mlflow_server` (bấm Ctrl+C để thoát).

Khi đã có `OK`, mở http://localhost:5001 trên trình duyệt sẽ thấy giao diện web của MLflow, lúc này còn trống.

## 7. Cài thư viện Python

```bash
make venv                         # tạo .venv bằng Python 3.11 (qua uv) và cài thư viện
source .venv/bin/activate         # bật môi trường đó (mỗi lần mở Terminal mới phải chạy lại lệnh này)
```

`make venv` cài cả `requirements.txt` (mlflow, deepagents, fastapi, ...) lẫn `requirements-dev.txt` (công cụ
kiểm tra code, xem mục 14). Chạy lại bao nhiêu lần cũng được: lệnh chỉ cài lại khi file requirements thay đổi, và
tự tạo lại `.venv` nếu nó đang dùng Python khác 3.11.

Không dùng uv thì cài tay:

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
```

## 8. Tạo file cấu hình `.env`

```bash
cp .env.example .env
```

File `.env` cho code biết server MLflow ở đâu và các thông tin khác. Thường **không cần sửa gì**. Chỉ sửa khi
đổi địa chỉ, cổng hay mật khẩu.

| Biến | Giá trị mặc định | Ý nghĩa |
|---|---|---|
| `MLFLOW_TRACKING_URI` | `http://localhost:5001` | Địa chỉ server MLflow |
| `MLFLOW_EXPERIMENT_NAME` | `skill-phan-loai-van-ban` | Tên "cuốn sổ" ghi kết quả chấm điểm |
| `MLFLOW_SKILL_NAME` | `phan-loai-van-ban` | Tên skill trong kho |
| `MLFLOW_SKILL_ALIAS` | `prod` | Alias của bản được đưa ra phục vụ |
| `MLFLOW_S3_ENDPOINT_URL` | `http://localhost:9000` | Địa chỉ kho file MinIO |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | `minioadmin` | Tài khoản MinIO (dùng chuẩn đặt tên của Amazon S3, nên tên biến có chữ AWS) |
| `AWS_DEFAULT_REGION` | `us-east-1` | Thư viện bắt buộc phải có, MinIO không dùng tới |
| `SKILL_MODEL` | `offline` | AI model mà agent dùng (xem mục 13). Bỏ trống thì lấy `DEFAULT_SKILL_MODEL` trong `skillops/config.py` |
| `LOG_LEVEL` | `INFO` | Mức log: `DEBUG`, `INFO`, `WARNING`, `ERROR` (mục 15) |
| `LOG_FORMAT` | `text` | `text` để đọc bằng mắt, `json` để đưa vào hệ thống gom log (mục 15) |
| `MLFLOW_DISABLE_AGENT_HINT` | `1` | Tắt một dòng gợi ý MLflow in ra mỗi lần chạy |
| `MLFLOW_SUPPRESS_PRINTING_URL_TO_STDOUT` | `true` | Không cho MLflow in đường link ra stdout (stdout chỉ dành cho kết quả lệnh) |

## 9. Chạy thử toàn bộ

```bash
bash run_demo.sh
```

Script này làm lần lượt:

1. Skill **v1**: đăng ký, chấm điểm, xét duyệt. Kết quả: **trượt**, chỉ đúng 54%.
2. Skill **v2**: đăng ký, chấm điểm, xét duyệt. Kết quả: **đạt** 92%, được gắn `@prod`.
3. Skill **v3**: chấm thử thư mục trên máy (luồng A), rồi đăng ký, chấm chính thức, xét duyệt. Kết quả: đạt
   100%, **thay v2** ở `@prod`.
4. Bật API, hỏi thử một câu. API trả lời bằng cách chạy script của v3.

Các dòng log quan trọng (lần chạy đầu trên server mới, đã bỏ cột thời gian và một số trường):

```
INFO    skillops.registry registry.register skill_uri=skills:/phan-loai-van-ban/1 status=draft ...  ← v1 thành version 1
INFO    pipeline eval.done skill_uri=skills:/phan-loai-van-ban/1 accuracy=0.5385 correct=7 total=13 gate_passed=false
WARNING pipeline promote.rejected skill_uri=skills:/phan-loai-van-ban/1 accuracy=0.5385 gate_failed=["accuracy"]
INFO    skillops.registry registry.register skill_uri=skills:/phan-loai-van-ban/2 status=draft ...  ← v2 thành version 2
INFO    pipeline eval.done skill_uri=skills:/phan-loai-van-ban/2 accuracy=0.9231 correct=12 total=13 gate_passed=true
INFO    skillops.registry registry.alias.set alias=prod skill_uri=skills:/phan-loai-van-ban/2      ← version 2 lên prod
INFO    pipeline eval.done skill_uri=local:skills/v3/phan-loai-van-ban accuracy=1.0 gate_passed=true  ← v3 chấm trên máy
INFO    skillops.registry registry.register skill_uri=skills:/phan-loai-van-ban/3 status=draft ...
INFO    pipeline eval.done skill_uri=skills:/phan-loai-van-ban/3 accuracy=1.0 correct=13 total=13 gate_passed=true
INFO    pipeline promote.done skill_uri=skills:/phan-loai-van-ban/3 alias=prod previous_version=2   ← version 3 thay version 2
INFO    skillops.service service.reload skill=skills:/phan-loai-van-ban@prod version=3 ...           ← API nạp bản @prod
INFO    skillops.service service.classify request_id=2f3f92a72bc9 skill_version=3 text_len=53 don_vi="Phòng Kỹ thuật - CNTT"
INFO    api http.request request_id=2f3f92a72bc9 method=POST path=/v1/classify status=200 duration_ms=33.9
{"don_vi":"Phòng Kỹ thuật - CNTT","ly_do":"sự cố, phần mềm","skill_version":3}                     ← API trả lời
```

> "v1/v2/v3" là tên thư mục skill do ta đặt. "version 1, 2, 3..." là số MLflow tự đánh khi đăng ký. Chạy lại
> script sẽ được version 4, 5, ... vì mỗi lần đăng ký là một version mới, kể cả khi nội dung không đổi. Từ
> lần chạy thứ hai, v2 sẽ báo "kém hơn @prod hiện tại" vì `@prod` đang là bản v3 (100%). Đó là đúng thiết kế.

## 10. Xem kết quả trên giao diện web

Mở http://localhost:5001.

**Kết quả chấm điểm**

1. Vào mục **Experiments**, chọn `skill-phan-loai-van-ban`. Mỗi dòng là một run, tức một lần chấm điểm.
2. Bấm vào một run để xem:
   - **Parameters**: bản skill nào được chấm (`skill_uri`, `skill_registry_version`), model nào, bao nhiêu mẫu.
   - **Metrics**: `accuracy`, `valid_json_rate`, `latency_p50_ms`.
   - **Artifacts** → `eval/results.json`: từng câu hỏi, đáp án đúng, câu trả lời của agent, đúng hay sai.
   - **Artifacts** → `logs/eval.log`: log của lần chấm đó.
     Run chấm trên máy (A3) còn có thư mục `skill_src`, là nội dung skill tại lúc chấm.
3. Muốn so sánh nhiều bản: tick chọn nhiều run rồi bấm **Compare**.

**Kho skill**: mở mục **Skill Registry** trên giao diện, hoặc dùng lệnh ở mục 12.

**File thật trong kho**: mở MinIO tại http://localhost:9001, vào bucket `mlflow`. Thư mục `skills/` chứa nội
dung các bản skill (đủ scripts, references, assets), các thư mục còn lại chứa file kết quả của run.

## 11. Phần chấm điểm (eval) chi tiết

### Goldset

**Goldset** là tập dữ liệu mẫu đã có đáp án đúng do người kiểm tra, dùng làm chuẩn để chấm skill. Trong demo,
goldset là file `data/eval.jsonl` (13 câu), mỗi dòng một văn bản kèm phòng ban đúng (`label`):

```json
{"text": "Đề nghị thanh toán kinh phí tổ chức hội thảo quý IV", "label": "Phòng Tài chính - Kế toán"}
```

`label` phải viết giống hệt tên phòng trong `assets/bang-dinh-tuyen.json` của skill.

### Hai kiểu chấm

| | `eval --skill <thư mục>` (bước A3) | `eval --version <n>` (bước A5) |
|---|---|---|
| Chấm cái gì | Thư mục skill đang sửa trên máy | Version `<n>` tải từ kho về |
| Ghi run lên MLflow | **Có**, tag `eval_target = local` | **Có**, tag `eval_target = registry` |
| `skill_uri` của run | `local:skills/vN/phan-loai-van-ban` | `skills:/phan-loai-van-ban/<n>` |
| Lưu kèm nội dung skill | Có, thư mục `skill_src` trong Artifacts | Không cần, nội dung đã nằm trong kho |
| Ghi điểm lên version trong kho | Không | Có, để bước promote đọc |
| Dùng để | Sửa đi sửa lại cho tới khi đạt | Lấy điểm chính thức trước khi promote |

Cả hai kiểu đều làm cùng các bước:

1. Cho agent dùng skill trả lời lần lượt từng câu trong goldset (agent đọc SKILL.md rồi chạy script).
2. So câu trả lời với đáp án và đo thời gian trả lời từng câu.
3. Ghi một run vào MLflow gồm params, metrics và file kết quả chi tiết.
4. In điểm, kèm cho biết đã đạt ngưỡng gate hay chưa.

### Các chỉ số

| Chỉ số | Ý nghĩa | Điều kiện để được lên `@prod` |
|---|---|---|
| `accuracy` | Tỷ lệ câu trả lời đúng phòng (0 đến 1) | Từ 0.85 trở lên, **và** không thấp hơn bản `@prod` hiện tại |
| `valid_json_rate` | Tỷ lệ câu trả lời đúng định dạng JSON mà hệ thống đọc được | Phải bằng 1, tức 100% |
| `latency_p50_ms` | Thời gian trả lời "điển hình" (trung vị), tính bằng mili giây | Chỉ để theo dõi |

Ngưỡng điểm nằm ở dòng `GATE = {...}` trong `pipeline.py`.

> Khi so với bản `@prod`, pipeline dùng điểm đã ghi trên version đó. Nếu goldset vừa thay đổi, nên chấm lại bản
> `@prod` (`eval --version <n>`) trước khi promote bản mới, để hai bên được chấm trên cùng một goldset.

### Bản kết quả còn lưu lại những gì

| Ở đâu | Có gì |
|---|---|
| Tag của run | `eval_target`: `local` (chấm thư mục trên máy) hoặc `registry` (chấm version trong kho) |
| Params của run | `skill_uri`, `skill_digest`, `skill_name`, `skill_version` (số trong `SKILL.md`), `model`, `eval_data`, `eval_size`. Chấm local có thêm `skill_dir`, chấm trong kho có thêm `skill_registry_version` |
| Thư mục `skill_src` của run | Chỉ có khi chấm local: nội dung skill tại thời điểm chấm |
| File `logs/eval.log` của run | Log của lần chấm, theo chuẩn log (mục 15) |
| Metrics của run | `accuracy`, `valid_json_rate`, `latency_p50_ms` |
| File `eval/results.json` của run | Từng câu: `text`, `label` (đáp án), `pred` (agent trả lời), `ly_do`, `valid_json`, `correct`, `latency_ms` |
| Tag trên skill version | `accuracy`, `valid_json_rate`, `latency_p50_ms`, `eval_run_id` (mã của run chấm điểm) |

Tra cứu qua lại:

- Từ một version trong kho, xem tag `eval_run_id` để tìm run chấm chính thức.
- Từ một run, xem param `skill_uri` để biết nó chấm thư mục nào hoặc version nào.
- Run chấm local và version trong kho có cùng `skill_digest` nghĩa là nội dung giống hệt nhau.

### So sánh các bản bằng Python

```python
import mlflow
import skillops.config  # đọc file .env

runs = mlflow.search_runs(
    experiment_names=["skill-phan-loai-van-ban"],
    filter_string="tags.eval_target = 'registry'",   # 'local' để xem các lần thử ở bước A3
    order_by=["metrics.accuracy DESC"],
)
print(runs[["params.skill_registry_version", "params.skill_version",
            "metrics.accuracy", "metrics.valid_json_rate", "metrics.latency_p50_ms"]])

# xem những câu agent trả lời sai ở run điểm thấp nhất
results = mlflow.load_table("eval/results.json", run_ids=[runs.run_id.iloc[-1]])
print(results[~results.correct])
```

Muốn chấm lại một bản cũ (ví dụ sau khi thêm câu vào goldset hoặc đổi AI model), chạy
`python pipeline.py eval --version <n>`. Lần chấm mới tạo thêm một run và cập nhật điểm trên version đó.

### Muốn sửa cách chấm thì sửa ở đâu

Toàn bộ phần chấm nằm trong `pipeline.py`, chủ yếu ở hàm `SkillPipeline._evaluate`. Bảng dưới liệt kê từng chỗ:

| Muốn đổi | Sửa ở đâu |
|---|---|
| Thêm, bớt câu trong goldset | File `data/eval.jsonl`, mỗi dòng `{"text": ..., "label": ...}` |
| Dùng file goldset khác | Tham số `data` của `SkillPipeline.__init__` (mặc định `"data/eval.jsonl"`) |
| Ngưỡng để được lên prod | Dòng `GATE = {...}` |
| Thế nào là một câu "đúng" | Dòng `"correct": pred["don_vi"] == r_.label` trong `_evaluate` |
| Thêm chỉ số mới | Dict `metrics = {...}` trong `_evaluate` |
| Thêm cột vào bảng kết quả `eval/results.json` | Dict `row = {...}` trong `_evaluate` |
| So với bản `@prod` theo chỉ số khác `accuracy` | Đoạn `if cur and float(cur.tags.get("accuracy", 0)) > score["accuracy"]` trong `_promote` |
| AI model dùng để chấm | `SKILL_MODEL` trong `.env` (mục 13) |
| Cách đọc câu trả lời của agent thành JSON | `SkillAgent.invoke` trong `skillops/agent.py` |

**Ví dụ 1: so đúng/sai không phân biệt hoa thường và khoảng trắng thừa.** Trong `_evaluate`, đổi dòng `correct`:

```python
"correct": (pred["don_vi"] or "").strip().lower() == r_.label.strip().lower(),
```

**Ví dụ 2: thêm chỉ số `latency_p95_ms`.** Thêm một dòng vào `metrics`:

```python
metrics = {
    "accuracy": res.correct.mean(),
    "valid_json_rate": res.valid_json.mean(),
    "latency_p50_ms": statistics.median(res.latency_ms),
    "latency_p95_ms": float(res.latency_ms.quantile(0.95)),  # mới
}
```

Chỉ số mới tự được ghi lên run, ghi thành tag trên version khi `eval --version`, và hiện trong log `eval.done`.
Không cần sửa chỗ nào khác.

**Ví dụ 3: dùng chỉ số làm điều kiện lên prod.** Thêm chỉ số vào `GATE`, ví dụ
`GATE = {"accuracy": 0.9, "valid_json_rate": 1.0}`. Cần lưu ý:

- Mỗi chỉ số trong `GATE` phải có trong `metrics`. `promote` đọc điểm từ tag của version, nên các version chấm từ
  trước khi thêm chỉ số sẽ bị báo "chưa được chấm" cho tới khi chạy lại `eval --version <n>`.
- `gate_failures` hiểu mọi chỉ số theo kiểu **càng cao càng tốt** (đạt khi điểm ≥ ngưỡng). Với chỉ số càng thấp
  càng tốt, như thời gian trả lời, phải sửa thêm `gate_failures`, ví dụ:

  ```python
  LOWER_IS_BETTER = {"latency_p95_ms"}

  def gate_failures(score: dict) -> list[str]:
      return [k for k, th in GATE.items() if (score[k] > th if k in LOWER_IS_BETTER else score[k] < th)]
  ```

**Sau khi sửa:**

1. Chạy `make test`. Test của phần chấm nằm ở `tests/test_pipeline.py` (`GATE`, `gate_failures`, các nhánh
   `promote`) và `tests/test_skill_scripts.py` (v1 phải trượt gate, v2 và v3 phải đạt). Đổi ngưỡng hay goldset thì
   sửa các test này cho khớp kỳ vọng mới.
2. Chấm thử bằng `python pipeline.py eval --skill <thư mục>` để xem điểm trước khi đụng vào kho.
3. Chấm lại bản `@prod` hiện tại (`eval --version <n>`), để bản cũ và bản mới được so trên cùng một cách chấm.

## 12. Tra cứu nhanh các lệnh

Các bước cụ thể của từng luồng ở mục 4. Mục này chỉ gom các lệnh để tra cứu.

### Pipeline

```bash
python pipeline.py eval     --skill skills/v3/phan-loai-van-ban   # chấm thư mục trên máy, ghi run (A3)
python pipeline.py register --skill skills/v3/phan-loai-van-ban   # đăng ký, in ra số version <n> (A4)
python pipeline.py eval     --version <n>                         # chấm chính thức version <n> (A5)
python pipeline.py promote  --version <n>                         # xét duyệt version <n> (B1)
python pipeline.py all      --skill skills/v3/phan-loai-van-ban   # A4 + A5 + B1 một lần
python pipeline.py serve    --port 8000                           # bật API (B2)
```

stdout chỉ in kết quả của lệnh (`register` in số version, `eval` in `run_id`), log đi ra stderr. Khi không được
lên `@prod`, `promote` và `all` kết thúc với mã lỗi 1; lỗi bất ngờ trả mã 2. Nhờ vậy dùng được trong CI:

```bash
V=$(python pipeline.py register --skill skills/v3/phan-loai-van-ban)
python pipeline.py eval --version "$V" > /dev/null
python pipeline.py promote --version "$V" || echo "version $V không lên prod"
```

### Gọi API

```bash
curl localhost:8000/health        # đang chạy version nào
curl -X POST localhost:8000/v1/classify -H 'Content-Type: application/json' \
  -d '{"text":"Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'
curl -X POST localhost:8000/admin/reload   # nạp lại bản @prod mới nhất, không cần tắt API
```

### Xem kho skill bằng lệnh

Các lệnh `mlflow skills` cần đọc `.env` trước:

```bash
set -a; source .env; set +a

mlflow skills search-versions skills:/phan-loai-van-ban             # liệt kê các version và trạng thái
mlflow skills get-version skills:/phan-loai-van-ban@prod --output json   # bản đang chạy là bản nào
mlflow skills pull skills:/phan-loai-van-ban/2 -d /tmp/skill-v2      # tải bản 2 về để đọc
```

### Trạng thái của một version

| Trạng thái | Khi nào | Tag `stage` |
|---|---|---|
| `draft` (nháp) | vừa đăng ký, hoặc chấm điểm trượt | `candidate` (chờ duyệt) / `rejected` (bị loại) |
| `active` (đang dùng) | được xét duyệt lên `@prod` | `prod` |
| `deprecated` (đã thay) | bị bản mới thay khỏi `@prod` | `archived` |

## 13. Dùng AI model thật

Mặc định (`SKILL_MODEL=offline`), agent dùng một **model giả lập** để chạy được mà không cần API key hay tốn
tiền. Model này làm đúng các bước của một AI thật: đọc `SKILL.md`, gọi tool `execute` chạy script mà SKILL.md chỉ
định, rồi trả về kết quả của script. Nhờ vậy, sửa `SKILL.md`, script hay dữ liệu trong `assets/` thì điểm thay đổi
thật.

Để dùng AI model thật, sửa `.env`:

```bash
SKILL_MODEL=anthropic:claude-sonnet-4-5
ANTHROPIC_API_KEY=<key của bạn>
```

Model thật tự đọc SKILL.md và tự quyết định gọi script, nên điểm có thể khác model giả lập. Param `model` của mỗi
run cho biết lần chấm đó dùng model nào.

Tên model được khai báo thành hằng số trong `skillops/config.py`:

| Hằng số | Giá trị | Ý nghĩa |
|---|---|---|
| `OFFLINE_MODEL` | `"offline"` | Giá trị của `SKILL_MODEL` để dùng model giả lập |
| `DEFAULT_SKILL_MODEL` | `OFFLINE_MODEL` | Model dùng khi `.env` không đặt `SKILL_MODEL` |

Trong code, `make_model(name)` (file `skillops/agent.py`) nhận tên model qua tham số `name`; bỏ trống thì lấy
`SKILL_MODEL` trong `.env`.

## 14. Kiến trúc code

### Các thành phần dùng chung là singleton

Các lớp dưới đây dùng `metaclass=Singleton` (`skillops/utils/singleton.py`): gọi `Settings()`, `SkillRegistry()`...
ở đâu cũng nhận về **cùng một instance** trong một tiến trình. Việc tạo instance an toàn khi nhiều thread gọi
cùng lúc. `Lớp.reset()` xóa instance, dùng khi viết test.

| Lớp | File | Giữ gì | Ai dùng |
|---|---|---|---|
| `Settings` | `skillops/config.py` | Cấu hình đọc từ `.env` (nạp đúng một lần) | mọi nơi |
| `SkillRegistry` | `skillops/registry.py` | Một `MlflowClient`; register, pull, tag, alias, status | pipeline, API |
| `SkillPipeline` | `pipeline.py` | Các bước eval, register, promote | CLI `pipeline.py` |
| `SkillService` | `skillops/service.py` | Agent của bản `@prod` đang phục vụ; `reload()` tráo bản mới an toàn | API |

`SkillAgent` (`skillops/agent.py`) **không** phải singleton: mỗi thư mục skill là một agent riêng, vì bước eval
cần dựng agent cho nhiều bản khác nhau.

### Các file

| File | Vai trò |
|---|---|
| `docker-compose.yml` | Khai báo 3 chương trình MLflow, Postgres, MinIO |
| `.env.example` | Mẫu cấu hình, sao chép thành `.env` |
| `skills/v1`, `skills/v2`, `skills/v3` | Ba bản skill mẫu, cùng cấu trúc chuẩn (mục 3) |
| `data/eval.jsonl` | Goldset dùng để chấm điểm |
| `pipeline.py` | `SkillPipeline` và CLI: eval / register / promote / all / serve |
| `api.py` | FastAPI: các endpoint, gọi `SkillService` |
| `skillops/utils/singleton.py` | Metaclass `Singleton` |
| `skillops/utils/log.py` | Chuẩn log: `get_logger`, `setup_logging`, `bind_context`, `log_duration`, `capture_logs` (mục 15) |
| `skillops/config.py` | `Settings` |
| `skillops/registry.py` | `SkillRegistry` |
| `skillops/service.py` | `SkillService` |
| `skillops/agent.py` | `SkillAgent` (deepagents) và `SkillScriptBackend` (chỉ cho chạy script của skill) |
| `skillops/offline_model.py` | Model giả lập |
| `run_demo.sh` | Chạy thử toàn bộ |
| `Makefile` | `make venv`, `make style`, `make test` (xem phần ngay dưới) |
| `requirements-dev.txt` | Thư viện chạy demo + công cụ kiểm tra code: black, isort, flake8, mypy, pylint, pytest |
| `pyproject.toml`, `.flake8` | Cấu hình các công cụ trên (độ dài dòng 120 ký tự) |
| `tests/` | Test bằng pytest, không cần MLflow server hay API key |

### Kiểm tra code: `make style`, `make test`

```bash
make style   # sửa định dạng code: black, isort; rồi báo lỗi còn lại bằng flake8
make test    # flake8 + mypy + pytest + pylint, dừng ở bước đầu tiên có lỗi
make help    # liệt kê các lệnh
```

| Lệnh | Công cụ | Làm gì |
|---|---|---|
| `make style` | **black** | Định dạng lại code (thụt lề, xuống dòng, dấu nháy). **Sửa file** |
| | **isort** | Sắp xếp các dòng `import`. **Sửa file** |
| | **flake8** | Báo lỗi còn lại mà black không tự sửa được (biến không dùng, dòng quá dài...) |
| `make test` | **flake8** | Như trên |
| | **mypy** | Kiểm tra kiểu dữ liệu, ví dụ dùng giá trị có thể là `None` mà không kiểm tra trước |
| | **pytest** | Chạy các test trong `tests/` |
| | **pylint** | Kiểm tra chất lượng code, phải đạt 10/10 |

Nên chạy `make style` rồi `make test` trước mỗi lần commit. Hai lệnh **bỏ qua** các thư mục `.venv`, `skills`,
`mlruns`, `data`. Riêng `skills/` cố ý không bị format: nội dung skill được đăng ký lên MLflow kèm digest, nên chỉ
cần đổi một dấu cách cũng thành một bản skill khác.

Test chạy hoàn toàn trên máy, khoảng vài giây: dùng model giả lập (`SKILL_MODEL=offline`) và một kho skill giả
thay cho MLflow. Các file test:

| File | Kiểm tra |
|---|---|
| `tests/test_skill_scripts.py` | Script của skill v1, v2, v3 trên goldset: v1 phải trượt gate, v2 và v3 phải đạt; đầu ra đúng `output-schema.json` |
| `tests/test_agent.py` | `SkillScriptBackend` chỉ cho chạy `python /skills/<skill>/scripts/<file>.py`, từ chối mọi lệnh khác, có timeout, không lộ biến môi trường; `SkillAgent` chạy đủ các bước với model giả lập |
| `tests/test_pipeline.py` | Ngưỡng gate và các nhánh của `promote` (chưa chấm, trượt gate, lên prod, giữ bản @prod tốt hơn) |
| `tests/test_service_api.py` | `SkillService` và các endpoint `/health`, `/v1/classify`, `/admin/reload` |
| `tests/test_config.py`, `test_log.py`, `test_singleton.py` | `Settings`, chuẩn log (mục 15), `Singleton` |

Chạy một phần test bằng pytest trực tiếp:

```bash
.venv/bin/python -m pytest tests/test_agent.py        # một file
.venv/bin/python -m pytest -k promote -x              # các test có chữ "promote", dừng ở lỗi đầu tiên
```

## 15. Chuẩn log

Mọi đoạn code trong `pipeline.py`, `api.py` và `skillops/` ghi log theo cùng một chuẩn, cài đặt trong
`skillops/utils/log.py`.

### Quy tắc

1. **Không dùng `print`** để ghi log. Lấy logger bằng `get_logger(__name__)`. Riêng CLI in kết quả lệnh ra stdout.
2. **Log ra stderr, kết quả ra stdout.** `register` in số version, `eval` in `run_id`, ngoài ra không in gì khác.
3. **Mỗi dòng log là một sự kiện**, gồm tên sự kiện, các trường dữ liệu và một câu mô tả tiếng Việt:
   ```python
   log.info("eval.done", "Chấm điểm xong", accuracy=1.0, correct=13, total=13)
   ```
   - Tên sự kiện: `<miền>.<hành động>[.<kết quả>]`, chữ thường không dấu, ví dụ `promote.rejected`.
   - Tên trường: `snake_case`. Dùng lại tên đã có: `skill_uri`, `run_id`, `request_id`, `duration_ms`, `version`.
4. **Chọn mức log:**

   | Mức | Khi nào | Ví dụ |
   |---|---|---|
   | `DEBUG` | Chi tiết để gỡ lỗi, mặc định không hiện | từng bước của agent, từng lần chạy script |
   | `INFO` | Mốc nghiệp vụ | đăng ký, chấm xong, lên prod, mỗi request API |
   | `WARNING` | Bất thường nhưng vẫn chạy tiếp | câu trả lời sai, trượt gate, lệnh bị từ chối |
   | `ERROR` | Thao tác thất bại | script quá thời gian, lệnh lỗi (kèm traceback) |

5. **Trường chung tự động gắn** cho mọi dòng trong một phạm vi bằng `bind_context`: mỗi lần chấm có
   `run_id` + `skill_uri`; mỗi request API có `request_id` (lấy từ header `X-Request-ID` nếu có, và được trả lại
   trong header của response).
6. **Bảo vệ dữ liệu:**
   - Trường có tên chứa `password`, `secret`, `token`, `api_key`, `access_key`, `authorization` bị che thành `***`.
   - Văn bản người dùng gửi lên API: mức INFO chỉ ghi độ dài (`text_len`), nội dung rút gọn chỉ có ở DEBUG.
   - Câu trong goldset không phải dữ liệu người dùng, nên `eval.sample.wrong` ghi đủ nội dung để sửa skill.
7. **Thư viện ngoài** (mlflow, urllib3, langchain...) chỉ hiện từ mức WARNING và đi qua cùng định dạng.
8. **Script trong skill** chạy ở tiến trình riêng, không dùng logger này: in kết quả JSON ra stdout, lỗi ra stderr.
   Hệ thống ghi lại mỗi lần chạy script (`skill.script.run`, `skill.script.failed`, `skill.script.denied`).
9. **Mỗi lần chấm điểm đính kèm log của nó** vào run MLflow (`logs/eval.log`).

### Định dạng

`LOG_FORMAT=text` (mặc định), để đọc bằng mắt:

```
<thời gian>                   | <MỨC>   | <logger>          | <sự kiện>            | <trường=giá trị ...> | <mô tả>
2026-12-10T10:35:21.077+07:00 | INFO    | pipeline          | eval.start           | run_id=4a60ae3a… eval_target=local | Bắt đầu chấm điểm
2026-12-10T10:35:21.118+07:00 | DEBUG   | skillops.agent    | skill.script.run     | run_id=4a60ae3a… exit_code=0 duration_ms=41.2 | Đã chạy script
2026-12-10T10:35:21.301+07:00 | WARNING | pipeline          | eval.sample.wrong    | run_id=4a60ae3a… index=3 pred="Văn phòng" | Agent trả lời sai
2026-12-10T10:35:21.302+07:00 | INFO    | pipeline          | eval.done            | run_id=4a60ae3a… accuracy=1.0 correct=13 total=13 gate_passed=true | Chấm điểm xong
```

- Các cột ngăn cách bằng ` | `, mỗi cột rộng vừa đủ: cột logger bằng tên logger dài nhất của chương trình, cột sự
  kiện 20 ký tự. Gặp tên dài hơn thì cột tự nới ra (tối đa 28 ký tự; tên dài hơn nữa, như logger của thư viện
  ngoài, chỉ tràn ở dòng đó). Dòng không có trường hoặc mô tả thì bỏ luôn cột đó.
- **Có màu khi in ra terminal**: mức log tô theo màu (DEBUG xanh ngọc, INFO xanh lá, WARNING vàng, ERROR đỏ), tên
  trường màu xanh dương, sự kiện in đậm, thời gian và logger in mờ. Dòng WARNING trở lên tô luôn phần mô tả.
- Không có màu khi ghi ra file (như `logs/eval.log` đính kèm vào run) hoặc khi chuyển hướng ra file/pipe
  (`python pipeline.py ... 2> log.txt`), nên file log không lẫn mã màu.
- Tắt màu: `NO_COLOR=1`. Ép bật màu (ví dụ CI có hỗ trợ màu): `FORCE_COLOR=1`.

`LOG_FORMAT=json`, mỗi dòng một JSON, để đưa vào hệ thống gom log (ELK, Loki...):

```json
{"ts": "2026-12-10T10:35:21.077+07:00", "level": "INFO", "logger": "pipeline", "event": "eval.done", "message": "Chấm điểm xong", "run_id": "4a60ae3a…", "accuracy": 1.0, "correct": 13, "total": 13, "gate_passed": true}
```

Xem chi tiết từng bước của agent: `LOG_LEVEL=DEBUG python pipeline.py eval --skill skills/v3/phan-loai-van-ban`.

### Danh mục sự kiện

| Sự kiện | Mức | Ở đâu | Ý nghĩa |
|---|---|---|---|
| `pipeline.start` | INFO | `pipeline.py` | Bắt đầu một lệnh CLI, kèm cấu hình đang dùng |
| `pipeline.failed` | ERROR | `pipeline.py` | Lệnh lỗi bất ngờ (mã thoát 2) |
| `eval.start`, `eval.done` | INFO | `pipeline.py` | Bắt đầu, kết thúc một lần chấm (điểm, `gate_passed`) |
| `eval.sample` / `eval.sample.wrong` | DEBUG / WARNING | `pipeline.py` | Một câu đúng / sai trong goldset |
| `promote.done` | INFO | `pipeline.py` | Version lên `@prod` |
| `promote.rejected`, `promote.kept_current` | WARNING | `pipeline.py` | Trượt gate / kém bản `@prod` hiện tại |
| `promote.no_eval` | ERROR | `pipeline.py` | Version chưa được chấm |
| `registry.register` | INFO | `skillops/registry.py` | Đăng ký version mới |
| `registry.pull` | DEBUG | `skillops/registry.py` | Tải một version về |
| `registry.alias.set`, `registry.status.set` | INFO | `skillops/registry.py` | Chuyển alias, đổi trạng thái version |
| `agent.build`, `agent.invoke` | DEBUG | `skillops/agent.py` | Dựng agent, một lần agent trả lời |
| `agent.output.invalid_json` | WARNING | `skillops/agent.py` | Agent trả lời không phải JSON |
| `skill.script.run` | DEBUG | `skillops/agent.py` | Đã chạy một script của skill |
| `skill.script.failed`, `skill.script.denied` | WARNING | `skillops/agent.py` | Script trả mã lỗi / lệnh bị từ chối |
| `skill.script.timeout` | ERROR | `skillops/agent.py` | Script chạy quá 30 giây |
| `model.offline.step` | DEBUG | `skillops/offline_model.py` | Từng bước của model giả lập |
| `service.reload` | INFO | `skillops/service.py` | API nạp bản `@prod` (version, version trước đó) |
| `service.classify` | INFO | `skillops/service.py` | Một lần phân loại (độ dài văn bản, kết quả) |
| `http.request` | INFO / WARNING | `api.py` | Một request HTTP (mức WARNING nếu status ≥ 400) |
| `api.startup`, `api.shutdown` | INFO | `api.py` | API bật, tắt |
| `*.failed` | ERROR | mọi nơi dùng `log_duration` | Thao tác được đo thời gian bị lỗi, kèm traceback |

### Dùng trong code mới

```python
from skillops.utils import bind_context, get_logger, log_duration

log = get_logger(__name__)

def xu_ly(version: int):
    with bind_context(skill_uri=f"skills:/phan-loai-van-ban/{version}"):     # gắn cho mọi dòng bên trong
        log.info("xu_ly.start", "Bắt đầu xử lý")
        with log_duration(log, "xu_ly.tai_du_lieu", "Đã tải dữ liệu") as f:  # tự thêm duration_ms, lỗi → .failed
            f["so_dong"] = 120
        try:
            ...
        except Exception:
            log.exception("xu_ly.failed", "Xử lý thất bại")                # ERROR kèm traceback
            raise
```

Điểm vào mới (CLI, worker...) phải gọi `setup_logging()` một lần lúc khởi động.

## 16. Gặp lỗi?

| Hiện tượng | Cách xử lý |
|---|---|
| `curl localhost:5001/health` không trả lời | Server còn đang cài đặt (lần đầu mất vài phút). Xem tiến độ bằng `docker logs -f mlflow_server` |
| `container name "/mlflow_minio" is already in use` | Đã có chương trình trùng tên do một file compose khác bật. Xem nó thuộc thư mục nào: `docker inspect mlflow_minio` |
| `This MLflow server does not serve artifacts` khi register | Server thiếu cấu hình kho file. Kiểm tra trong `docker-compose.yml` có `--serve-artifacts --artifacts-destination s3://mlflow` |
| Lỗi kết nối `localhost:9000` khi chấm điểm | Chưa có hoặc sai thông tin MinIO trong `.env` (mục 8) |
| `... không đúng cấu trúc skill: cần SKILL.md và thư mục scripts/` | Thư mục skill thiếu `SKILL.md` hoặc `scripts/`. Xem cấu trúc ở mục 3 |
| Kết quả có `"valid_json": false`, `ly_do` chứa `Từ chối: chỉ được chạy ...` | SKILL.md hướng dẫn chạy lệnh không phải `python /skills/<skill>/scripts/<file>.py`. Sửa lại quy trình trong SKILL.md |
| `promote` báo "chưa có kết quả eval" | Chạy `python pipeline.py eval --version <n>` trước |
| API báo lỗi khi bật | Chưa có version nào được gắn `@prod`. Chạy `bash run_demo.sh` hoặc `promote` trước |
| `ModuleNotFoundError: No module named 'mlflow'` | Chưa bật môi trường Python: `source .venv/bin/activate`. Chưa có `.venv` thì chạy `make venv` |
| `make: uv: command not found` hoặc `Chưa có uv` | Cài uv (mục 5), hoặc cài thư viện bằng tay (mục 7) |
| `make test` dừng ở flake8 / pylint | Chạy `make style` để tự sửa định dạng, lỗi còn lại sửa tay theo dòng được báo |
| Cần biết agent đã làm gì ở từng bước | Chạy lại với `LOG_LEVEL=DEBUG` (mục 15) |

## 17. Tắt và dọn dẹp

```bash
docker compose stop      # tắt, giữ nguyên dữ liệu (bật lại: docker compose up -d)
docker compose down      # xóa chương trình, vẫn giữ dữ liệu
docker compose down -v   # xóa luôn dữ liệu: mất toàn bộ run, version và file. Không khôi phục được
```

## 18. Tìm hiểu thêm

- Tài liệu MLflow: https://mlflow.org/docs/latest/
- Cách deepagents nạp skill: phần mô tả đầu file `deepagents/middleware/skills.py` trong thư viện đã cài.
- Muốn hiểu rõ cách làm, đọc `SkillPipeline` trong `pipeline.py` theo thứ tự `eval_local` → `register` →
  `eval_version` → `promote`, rồi đến `SkillService` trong `skillops/service.py` và `api.py`.
