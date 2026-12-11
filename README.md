# Demo: quản lý phiên bản skill cho AI agent bằng MLflow

Tài liệu này dành cho người **chưa từng sử dụng MLflow**.

- Mục 1 và 2: demo làm gì, các khái niệm MLflow cần biết.

- Mục 3: một skill gồm những gì (chuẩn Agent Skills mà deepagents dùng) và agent dùng nó ra sao.

- Mục 4: hai luồng làm việc, **phát triển skill** và **đưa lên prod thành API**.

- Mục 5 đến 9: cài đặt và chạy thử lần đầu.

- Mục 10 trở đi: xem kết quả, chi tiết phần chấm điểm, tra cứu lệnh, kiến trúc code, chuẩn log, xử lý lỗi.

---

## 1. Demo này giải quyết bài toán gì?

Demo xây dựng một AI agent hỗ trợ công tác văn thư. Agent nhận trích yếu của văn bản đến và xác định phòng ban cần xử lý. Ví dụ:

> "Báo cáo sự cố phần mềm eOffice không gửi được văn bản" → **Phòng Kỹ thuật - CNTT**

Agent thực hiện việc phân loại dựa trên một **skill**. Skill là một thư mục chứa file hướng dẫn `SKILL.md`, các script Python, dữ liệu và tài liệu tham khảo (xem mục 3). Khi cần cải thiện khả năng phân loại, ta cập nhật nội dung trong thư mục skill.

Trong quá trình chỉnh sửa skill, có một số vấn đề cần giải quyết:

- Bản sửa mới có thật sự tốt hơn bản cũ không? Tốt hơn bao nhiêu?

- Bản nào đang chạy thật cho người dùng?

- Bản mới lỗi thì làm sao quay lại bản cũ nhanh?

- Ba tháng sau, làm sao biết bản đang chạy có nội dung gì và đã được chấm điểm ra sao?

Demo sử dụng **MLflow** để quản lý và giải quyết các vấn đề trên.

## 2. MLflow là gì? Các khái niệm cần biết

**MLflow** là nền tảng mã nguồn mở hỗ trợ theo dõi và quản lý vòng đời mô hình AI. Trong demo, MLflow được triển khai dưới dạng một **server** có giao diện web. Chương trình Python gửi dữ liệu đến server thông qua thư viện `mlflow`. Ta sử dụng hai thành phần chính:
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

Có thể tham chiếu đến skill trong kho bằng số phiên bản, chẳng hạn `skills:/phan-loai-van-ban/2`, hoặc bằng alias, chẳng hạn `skills:/phan-loai-van-ban@prod`.

### Luồng của demo

```mermaid

flowchart LR

    src["Thư mục skill<br/>skills/vN"] -->|"① register"| draft["Version mới trong kho<br/>status: draft"]

    draft -->|"② eval"| run["Run trong MLflow<br/>điểm + kết quả từng câu"]

    run --> gate{"③ promote<br/>đủ điểm?"}

    gate -->|"có"| prod["Gắn @prod, status: active<br/>bản @prod cũ → deprecated"]

    gate -->|"không"| rej["Giữ draft<br/>stage: rejected"]

    prod -->|"④ deploy"| api["API mới ghim bản @prod<br/>gateway chuyển traffic sang,<br/>tắt API cũ"]

```

Điểm quan trọng là bản được đánh giá và bản được đưa vào vận hành phải là **cùng một version trong kho**. MLflow kiểm tra dấu vân tay nội dung mỗi khi tải skill, nhờ đó tránh tình trạng đánh giá một bản nhưng lại triển khai một bản khác.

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

Dù vậy, script vẫn là code chạy trên máy chủ API. \*\*Ai đăng ký được skill vào kho thì coi như được quyền deploy

code\*\*, nên cần phân quyền ghi vào kho như phân quyền deploy. Ở môi trường thật nên chạy script trong container

cô lập.

### Ba bản skill mẫu

Cả ba cùng cấu trúc trên, chỉ khác nội dung:
| Bản | Thay đổi | Điểm trên goldset 13 câu |
|---|---|---|
| `skills/v1` | 3 phòng: Tài chính - Kế toán, Tổ chức - Nhân sự, Văn phòng | 0.54 (trượt) |
| `skills/v2` | Thêm Phòng Kỹ thuật - CNTT, thêm từ khóa tạm ứng, chi phí, khen thưởng | 0.92 (đạt) |
| `skills/v3` | `chuan_hoa.py` chuẩn hóa Unicode và gộp khoảng trắng thừa (văn bản dán từ PDF) | 1.0 (đạt) |

*\*Goldset\** là tập câu mẫu đã có đáp án đúng, dùng để chấm điểm skill (file `data/eval.jsonl`, xem mục 11).

## 4. Hai luồng làm việc

Có hai luồng, thường do hai vai khác nhau phụ trách:
| | Luồng A: phát triển skill | Luồng B: đưa lên prod thành API |
|---|---|---|
| Ai làm | Người viết skill (BA, dev) | Người vận hành, hoặc CI tự động |
| Làm gì | Sửa skill, chấm điểm, sửa tiếp đến khi đạt | Duyệt một version, gắn `@prod`, API phục vụ bản đó |
| Kết quả | Một version trong kho, có điểm | API trả lời người dùng bằng version đó |
| Ảnh hưởng người dùng | Không. Version mới chỉ ở trạng thái `draft` | Có, từ lúc gateway chuyển traffic sang API của bản mới |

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

        P --> B3["B3. deploy: dựng API mới ghim version n<br/>health + digest + smoke test"]

        B3 -->|"đạt"| SW["Gateway chuyển traffic<br/>blue-green hoặc canary"]

        SW --> OFF["Chờ request cũ xong<br/>tắt API cũ"]

        B3 -.->|"không đạt"| KEEP["Tắt API mới<br/>API cũ vẫn phục vụ"]

        OFF -.->|"bản mới có vấn đề"| B4["B4. rollback<br/>dựng lại version trước"]

        OFF --> B5["B5. status<br/>trạng thái service trong Redis"]

    end

    A5 -->|"chuyển version n"| B1

    R -.->|"sửa tiếp"| A2

```

Hoàn thành các bước cài đặt ở mục 5–8 trước khi thực hiện những lệnh trong phần này.

### Luồng A: phát triển skill

**A1. Tạo thư mục cho bản mới** bằng cách sao chép bản gần nhất:

```bash

cp -r skills/v3 skills/v4

```

**A2. Sửa skill và goldset.** Tùy thay đổi mà sửa file tương ứng trong `skills/v4/phan-loai-van-ban/`:
| Muốn | Sửa |
|---|---|
| Thêm phòng, thêm hay bớt từ khóa, đổi phòng mặc định | `assets/bang-dinh-tuyen.json` |
| Đổi cách xử lý (chuẩn hóa, cách chọn khi khớp nhiều phòng...) | `scripts/\*.py` |
| Đổi quy trình, cách xử lý lỗi, định dạng đầu ra | `SKILL.md`, `assets/output-schema.json` |
| Thêm kiến thức để agent tra cứu khi cần | `references/\*.md` |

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

\# 8                                         ← stdout: số version, ví dụ 8

\# ... INFO skillops.registry registry.register skill_uri=skills:/phan-loai-van-ban/8 status=draft ... (log)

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

API (`api.py`) **không đóng gói sẵn nội dung skill**. Khi khởi động, API thực hiện các bước sau:

1. Xác định version cần phục vụ: version được ghim qua biến `SKILL_VERSION` (khi do lệnh `deploy` dựng), hoặc

   version mà `@prod` đang trỏ tới (khi tự bật bằng `serve`).

2. Tải đúng version đó từ kho về, gồm cả scripts và assets (MLflow kiểm dấu vân tay nội dung).

3. Dựng agent với skill vừa tải và mở các endpoint.
| Endpoint | Dùng để |
|---|---|
| `POST /v1/classify` | Gửi `{"text": "..."}`, nhận `{"don_vi", "ly_do", "skill_version"}` |
| `GET /health` | Xem API đang chạy version nào, digest nào, `deployment_id` nào |
| `POST /admin/reload` | Chỉ dùng ở chế độ một tiến trình (xem cuối mục này). API do `deploy` dựng trả `409` |

Vì vậy, máy chạy API chỉ cần code (`api.py`, `skillops/`), thư viện (`requirements.txt`) và file `.env` trỏ tới

MLflow server và Redis. Không cần thư mục `skills/`. Đổi bản skill, kể cả đổi script, không cần build lại gì.

Client **không gọi thẳng API** mà gọi **gateway** (`gateway.py`, cổng 8000). Gateway đọc trong Redis xem bản

nào đang phục vụ rồi chuyển request tới đó. Mỗi version được đóng gói thành **một tiến trình API riêng** (cổng

trong khoảng `API_PORT_RANGE`, chỉ mở cho máy nội bộ):

```mermaid

flowchart TB

    C["Client"] -->|"POST /v1/classify"| G["Gateway :8000"]

    subgraph APIS["Tiến trình API: mỗi version một tiến trình, chỉ mở cho máy nội bộ"]

        direction LR

        OLD["API v2 · bản đang chạy<br/>cổng 8101 · SKILL_VERSION=2"]

        NEW["API v3 · bản mới<br/>cổng 8102 · SKILL_VERSION=3"]

    end

    G -->|"stable: phần traffic còn lại"| OLD

    G -.->|"canary: x% traffic"| NEW

    G -->|"mỗi request: đọc routing,<br/>đếm request đang chạy và lỗi"| R[("Redis<br/>trạng thái service")]

    OLD -.->|"heartbeat 5s"| R

    NEW -.->|"heartbeat 5s"| R

    D["pipeline.py deploy"] -->|"① bật, health check, smoke test"| NEW

    D -->|"② đổi routing"| R

    D -->|"③ chờ request cũ xong, tắt"| OLD

```

Đọc sơ đồ:

- **Đường request**: Client → Gateway → API. Gateway hỏi Redis xem bản nào đang nhận traffic rồi chuyển tiếp.

  Với `bluegreen` không có nhánh canary: toàn bộ traffic đi tới một bản.

- **Đường triển khai**: lệnh `deploy` chạy theo thứ tự ① → ② → ③. Bản mới hỏng ở ① thì dừng luôn, không có ② và ③.

- **Heartbeat** (nét đứt tới Redis): mỗi API tự báo còn sống. `status` dùng nó để phát hiện API đã chết.

Bật gateway (để chạy nền, hoặc ở một Terminal riêng):

```bash

python pipeline.py gateway                # cổng lấy từ GATEWAY_PORT (mặc định 8000)

```

**B3. Đưa bản @prod mới vào phục vụ không gián đoạn**

Thao tác `promote` **không tự động đổi API**: nó chỉ chuyển alias trong kho. Sau khi promote, chạy:

```bash

python pipeline.py deploy                       # chiến lược lấy từ ROLLOUT_STRATEGY trong .env

python pipeline.py deploy --strategy canary     # ghi đè chiến lược cho lần này

python pipeline.py deploy --version 7           # triển khai một version cụ thể thay vì @prod

```

Lệnh `deploy` làm lần lượt:
| Bước | Làm gì | Hỏng thì |
|---|---|---|
| 1. Khóa | Lấy khóa `lock:rollout` trong Redis: mỗi lúc chỉ một lần triển khai | Từ chối, mã thoát 1 |
| 2. Đóng gói | Bật tiến trình API mới, ghim version đích (`SKILL_VERSION`), log ra `logs/<deploy_id>.log` | |
| 3. Health check | Chờ `GET /health` trả đúng **version và digest** như trong kho (bản đã chấm = bản chạy), tối đa `DEPLOY_HEALTH_TIMEOUT_S` | Tắt API mới, routing giữ nguyên, mã thoát 1 |
| 4. Smoke test | Gọi thẳng `POST /v1/classify` của API mới với `SMOKE_SAMPLES` câu đầu của goldset | Như trên |
| 5. Chuyển traffic | `bluegreen`: chuyển 100% một lần. `canary`: chuyển dần theo `CANARY_STEPS` (mặc định 10% → 50% → 100%), mỗi bước chờ `CANARY_STEP_INTERVAL_S` và theo dõi tỉ lệ lỗi | Canary lỗi vượt `CANARY_MAX_ERROR_RATE`: rút traffic về bản cũ, tắt API mới, mã thoát 1 |
| 6. Drain | Bản cũ đã ra khỏi routing; chờ các request gateway đang chuyển tới nó chạy xong (tối đa `DRAIN_TIMEOUT_S`) | Hết giờ thì vẫn tắt, ghi `WARNING deploy.drain.timeout` |
| 7. Tắt API cũ | Gửi SIGTERM (uvicorn tắt êm), quá 10 giây thì SIGKILL | |

Lệnh in kết quả dạng JSON ra stdout, ví dụ `{"ok": true, "version": 3, "deploy_id": "v3-1a2b3c", ...}`.

Nguyên tắc: **bản mới chưa đạt thì bản cũ không bị đụng tới.** Routing chỉ đổi sau khi bản mới qua bước 3 và 4.

Lần đầu triển khai (chưa có bản cũ) hoặc khi bản cũ không còn trả lời thì `canary` được chuyển thẳng 100%, vì chia

traffic với một bản đã chết chỉ sinh lỗi.

Gateway đổi bản ngay ở request kế tiếp sau khi routing trong Redis đổi, không cần khởi động lại. Nếu kết nối tới

một bản bị từ chối (bản canary vừa chết, hoặc bản cũ vừa tắt), gateway thử lại một lần sang bản stable mới nhất.

Header `X-Upstream-Deployment`, `X-Upstream-Version` trong câu trả lời cho biết bản nào đã trả lời:

```bash

curl -i -X POST localhost:8000/v1/classify -H 'Content-Type: application/json' \

  -d '{"text":"Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'

# X-Upstream-Deployment: v3-1a2b3c

# X-Upstream-Version: 3

# {"don_vi":"Phòng Kỹ thuật - CNTT","ly_do":"sự cố, phần mềm","skill_version":3}

```

**B4. Quay lại bản cũ khi bản mới có vấn đề**

```bash

python pipeline.py rollback

```

Lệnh dựng lại version phục vụ ngay trước bản hiện tại (`previous_version` trong Redis) theo đúng các bước của

`deploy`, vì API của bản cũ đã bị tắt. Lệnh này **không đổi alias** `@prod`, nên `status` sẽ cảnh báo "`@prod`

là vN nhưng đang phục vụ vM". Muốn chốt việc quay lại trong kho thì chuyển alias:

```bash

set -a; source .env; set +a

mlflow skills set-alias skills:/phan-loai-van-ban --alias prod --version 7

```

Lệnh `set-alias` chuyển thẳng `@prod`, không qua bước kiểm điểm.

**B5. Kiểm tra trạng thái service**

```bash

python pipeline.py status        # in JSON ra stdout

curl localhost:8000/gateway/status   # cùng nội dung, hỏi qua gateway

```
| Mục | Nội dung |
|---|---|
| `prod_version` | Version `@prod` đang trỏ tới trong kho |
| `routing` | Bản `stable` và `canary` đang nhận traffic, tỉ lệ canary, `previous_version` |
| `rollout` | Lần triển khai gần nhất: chiến lược, từ/tới version, giai đoạn (`launch`, `health`, `smoke`, `canary`, `switch`, `drain`, `done`, `failed`), lỗi |
| `deployments` | Các API đang chạy: trạng thái, pid, tiến trình còn sống không, heartbeat cuối, số request đang chạy, số request / lỗi, kết quả gọi `/health` ngay lúc đó |
| `history` | Vài bản đã tắt hoặc hỏng gần nhất |
| `warnings` | Bất thường cần xử lý: chưa có bản nào phục vụ, bản stable không trả lời, mất heartbeat, bản đang phục vụ khác `@prod`, đang có lần triển khai chạy |

Trạng thái lưu trong **Redis** (service `redis` trong `docker-compose.yml`), mọi key có tiền tố

`skillops:<tên skill>:`:
| Key | Kiểu | Ai ghi | Nội dung |
|---|---|---|---|
| `routing` | hash | `deploy` | `stable`, `canary` (deploy_id, url, version), `canary_weight`, `previous_version` |
| `deploy:<id>` | hash | `deploy` | Một tiến trình API: version, digest, cổng, pid, trạng thái, thời điểm bật/tắt, lỗi |
| `deploys` | set | `deploy` | Các deploy_id đã biết |
| `alive:<id>` | string, hết hạn sau 15 giây | chính API, 5 giây một lần | Heartbeat: còn key là API còn sống |
| `inflight:<id>`, `req:<id>`, `err:<id>` | counter | gateway | Request đang chạy (cho drain), tổng request và số lỗi (cho canary) |
| `rollout` | hash | `deploy` | Lần triển khai gần nhất |
| `lock:rollout` | string, có hạn | `deploy` | Khóa: mỗi lúc một lần triển khai |
| `events` | stream (giữ ~1000) | `deploy` | Lịch sử sự kiện triển khai |

Trạng thái của một API (`deploy:<id>` → `status`):
| Trạng thái | Nghĩa |
|---|---|
| `starting` | Vừa bật, chưa qua health check |
| `healthy` | Qua health check và smoke test, chưa nhận traffic |
| `canary` | Đang nhận một phần traffic |
| `live` | Bản stable, nhận toàn bộ traffic |
| `draining` | Đã rút khỏi routing, chờ request đang chạy xong |
| `stopped` | Đã tắt |
| `failed` | Hỏng khi triển khai, đã tắt; bản cũ vẫn phục vụ |

Xem lịch sử sự kiện bằng `redis-cli`:

```bash

docker exec skillops_redis redis-cli XREVRANGE skillops:phan-loai-van-ban:events + - COUNT 10

```

Redis gặp sự cố thì gateway vẫn chuyển request theo routing đọc được lần cuối, API vẫn phục vụ (chỉ mất

heartbeat); riêng `deploy` và `status` không chạy được cho tới khi Redis trở lại.

**Chế độ một tiến trình (không gateway, không Redis)**

Dùng khi chạy thử nhanh hoặc khi đã có hạ tầng khác lo việc chuyển traffic. API tự đi theo `@prod`:

```bash

python pipeline.py serve --port 8000

# có bản @prod mới thì nạp lại tại chỗ, các request đang xử lý vẫn dùng bản cũ cho tới khi xong:

curl -X POST localhost:8000/admin/reload

```

Có nhiều instance thì phải gọi reload trên từng instance; không có trạng thái chung nào cho biết instance nào

đang chạy bản nào. Đó là lý do có gateway và Redis ở trên.

> Lưu ý khi đưa ra môi trường thật: endpoint `/admin/reload` và `/gateway/status` trong demo **không có xác

> thực**. Cần chặn lại (đặt sau mạng nội bộ hoặc thêm khóa bảo vệ) trước khi mở ra ngoài. Lệnh `deploy` bật

> tiến trình API trên chính máy chạy lệnh; khi chạy nhiều máy hay trên Kubernetes, bước "đóng gói" sẽ là

> container, còn gateway, Redis và quy trình kiểm tra giữ nguyên. Các lời gọi `/v1/classify` hiện không được

> ghi lên MLflow.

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

Lệnh này bật 4 chương trình chạy nền (khai báo trong file `docker-compose.yml`):
| Chương trình | Vai trò | Địa chỉ |
|---|---|---|
| **MLflow** (bản 3.18.1) | Server chính và giao diện web | http://localhost:5001 |
| **Postgres** | Cơ sở dữ liệu: lưu danh sách run, version, alias, tag | localhost:5432 (tài khoản `mlflow` / `mlflow`) |
| **MinIO** | Kho file: lưu nội dung skill và file kết quả | http://localhost:9001 (tài khoản `minioadmin` / `minioadmin`) |
| **Redis** | Trạng thái service: API nào đang phục vụ, routing của gateway, heartbeat (mục 4, B5) | localhost:6379 |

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
| `REDIS_URL` | `redis://localhost:6379/0` | Redis lưu trạng thái service (B5) |
| `GATEWAY_PORT` | `8000` | Cổng gateway, client gọi vào đây |
| `API_PORT_RANGE` | `8101-8199` | Khoảng cổng cho các tiến trình API do `deploy` bật |
| `ROLLOUT_STRATEGY` | `bluegreen` | `bluegreen` (chuyển 100% một lần) hoặc `canary` (chuyển dần) (B3) |
| `CANARY_STEPS` | `10,50,100` | Các mức % traffic của canary, tăng dần, bước cuối luôn là 100 |
| `CANARY_STEP_INTERVAL_S` | `30` | Mỗi bước canary theo dõi bao nhiêu giây |
| `CANARY_MAX_ERROR_RATE`, `CANARY_MIN_REQUESTS` | `0.05`, `5` | Tỉ lệ lỗi tối đa của bản canary, chỉ xét khi đã có đủ số request |
| `DEPLOY_HEALTH_TIMEOUT_S` | `120` | Chờ API mới sẵn sàng tối đa bao lâu |
| `SMOKE_SAMPLES` | `3` | Số câu goldset gọi thử API mới trước khi chuyển traffic |
| `DRAIN_TIMEOUT_S` | `30` | Chờ request đang chạy trên bản cũ xong tối đa bao lâu rồi tắt |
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

3. Bật gateway, `deploy` bản `@prod` (v2) thành API đầu tiên, hỏi thử một câu qua gateway.

4. Skill **v3**: chấm thử thư mục trên máy (luồng A), rồi đăng ký, chấm chính thức, xét duyệt. Kết quả: đạt

   100%, **thay v2** ở `@prod`.

5. `deploy` bản v3 trong lúc một vòng lặp liên tục gửi request qua gateway: dựng API v3, kiểm tra, chuyển traffic,

   tắt API v2. Script in ra các mã HTTP client đã nhận trong lúc chuyển (kỳ vọng toàn `200`), hỏi lại một câu

   (header `X-Upstream-Version` đổi sang bản mới).

6. In `status`. Khi script kết thúc: tắt các API đã deploy (`undeploy`) và gateway.

Muốn xem canary: `ROLLOUT_STRATEGY=canary CANARY_STEP_INTERVAL_S=5 bash run_demo.sh`.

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

```

Bước `deploy` sinh lần lượt các sự kiện `deploy.start` → `deploy.launch` → `deploy.health.ok` → `deploy.smoke.ok`

→ (`deploy.canary.step` …) → `deploy.switch` → `deploy.stop` (tắt API cũ) → `deploy.done`. Log của từng tiến

trình API nằm ở `logs/<deploy_id>.log`.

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

**Goldset** là tập dữ liệu mẫu có đáp án chuẩn do người kiểm tra xác định. Tập dữ liệu này được dùng làm cơ sở đánh giá chất lượng skill. Trong demo,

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

\# xem những câu agent trả lời sai ở run điểm thấp nhất

results = mlflow.load_table("eval/results.json", run_ids=[runs.run_id.iloc[-1]])

print(results[\~results.correct])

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

python pipeline.py gateway                                        # bật gateway :8000 (B2)

python pipeline.py deploy   [--version <n>] [--strategy bluegreen|canary]   # đóng gói @prod thành API mới, chuyển traffic, tắt API cũ (B3)

python pipeline.py rollback                                       # dựng lại version phục vụ trước đó (B4)

python pipeline.py status                                         # trạng thái service, JSON (B5)

python pipeline.py undeploy                                       # tắt mọi API đã deploy, xóa routing

python pipeline.py serve    --port 8000                           # chế độ một tiến trình, không gateway (B5)

```

stdout chỉ in kết quả của lệnh (`register` in số version, `eval` in `run_id`), log đi ra stderr. Khi không được

lên `@prod`, `promote` và `all` kết thúc với mã lỗi 1; `deploy`/`rollback` trả mã 1 khi bản mới không đạt hoặc

đang có lần triển khai khác; lỗi bất ngờ trả mã 2. Nhờ vậy dùng được trong CI:

```bash

V=$(python pipeline.py register --skill skills/v3/phan-loai-van-ban)

python pipeline.py eval --version "$V" > /dev/null

python pipeline.py promote --version "$V" && python pipeline.py deploy

```

### Gọi API

```bash

curl -i -X POST localhost:8000/v1/classify -H 'Content-Type: application/json' \\

  -d '{"text":"Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'   # header X-Upstream-*: bản nào trả lời

curl localhost:8000/health              # /health của bản stable (gateway chuyển tiếp)

curl localhost:8000/gateway/health      # gateway còn sống không, routing đang đọc được

curl localhost:8000/gateway/status      # như pipeline.py status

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
| `SkillService` | `skillops/service.py` | Agent của bản đang phục vụ (ghim `SKILL_VERSION` hoặc theo `@prod`); `reload()` tráo bản mới an toàn | API |
| `StateStore` | `skillops/state.py` | Một kết nối Redis; routing, deployment, heartbeat, bộ đếm, khóa, sự kiện | deploy, gateway, API |
| `Deployer` | `skillops/deployer.py` | Quy trình deploy / rollback / status | CLI `pipeline.py`, gateway |

`SkillAgent` (`skillops/agent.py`) **không** phải singleton: mỗi thư mục skill là một agent riêng, vì bước eval

cần dựng agent cho nhiều bản khác nhau.

### Các file
| File | Vai trò |
|---|---|
| `docker-compose.yml` | Khai báo 4 chương trình MLflow, Postgres, MinIO, Redis |
| `.env.example` | Mẫu cấu hình, sao chép thành `.env` |
| `skills/v1`, `skills/v2`, `skills/v3` | Ba bản skill mẫu, cùng cấu trúc chuẩn (mục 3) |
| `data/eval.jsonl` | Goldset dùng để chấm điểm |
| `pipeline.py` | `SkillPipeline` và CLI: eval / register / promote / all / serve / gateway / deploy / rollback / status / undeploy |
| `gateway.py` | FastAPI: chuyển request tới bản stable / canary theo routing trong Redis, đếm request và lỗi |
| `api.py` | FastAPI: các endpoint, gọi `SkillService` |
| `skillops/utils/singleton.py` | Metaclass `Singleton` |
| `skillops/utils/log.py` | Chuẩn log: `get_logger`, `setup_logging`, `bind_context`, `log_duration`, `capture_logs` (mục 15) |
| `skillops/config.py` | `Settings` |
| `skillops/registry.py` | `SkillRegistry` |
| `skillops/service.py` | `SkillService` |
| `skillops/state.py` | `StateStore`: trạng thái service trong Redis |
| `skillops/launcher.py` | `ProcessLauncher`: bật / tắt tiến trình API ghim một version |
| `skillops/deployer.py` | `Deployer`: dựng API mới → kiểm tra → chuyển traffic → tắt API cũ; `status()` |
| `skillops/agent.py` | `SkillAgent` (deepagents) và `SkillScriptBackend` (chỉ cho chạy script của skill) |
| `skillops/offline_model.py` | Model giả lập |
| `run_demo.sh` | Chạy thử toàn bộ |
| `Makefile` | `make venv`, `make style`, `make test` (xem phần ngay dưới) |
| `requirements-dev.txt` | Thư viện chạy demo + công cụ kiểm tra code: black, isort, flake8, mypy, pylint, pytest |
| `pyproject.toml`, `.flake8` | Cấu hình các công cụ trên (độ dài dòng 120 ký tự) |
| `tests/` | Test bằng pytest, không cần MLflow server, Redis hay API key |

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

thay cho MLflow, Redis giả trong bộ nhớ (`fakeredis`), tiến trình API và HTTP giả. Các file test:
| File | Kiểm tra |
|---|---|
| `tests/test_skill_scripts.py` | Script của skill v1, v2, v3 trên goldset: v1 phải trượt gate, v2 và v3 phải đạt; đầu ra đúng `output-schema.json` |
| `tests/test_agent.py` | `SkillScriptBackend` chỉ cho chạy `python /skills/<skill>/scripts/<file>.py`, từ chối mọi lệnh khác, có timeout, không lộ biến môi trường; `SkillAgent` chạy đủ các bước với model giả lập |
| `tests/test_pipeline.py` | Ngưỡng gate và các nhánh của `promote` (chưa chấm, trượt gate, lên prod, giữ bản @prod tốt hơn) |
| `tests/test_service_api.py` | `SkillService` và các endpoint `/health`, `/v1/classify`, `/admin/reload`; ghim `SKILL_VERSION`, heartbeat |
| `tests/test_state.py` | `StateStore`: routing, khóa rollout, heartbeat, bộ đếm, sự kiện |
| `tests/test_deployer.py` | Blue-green, canary đủ bước, canary lỗi bị rút lại, bản mới hỏng (không lên / thoát / sai digest / smoke lỗi) thì giữ bản cũ, khóa, rollback, `status` |
| `tests/test_gateway.py` | Chọn bản theo tỉ lệ canary, chưa có bản nào → 503, canary chết → thử lại sang stable, Redis lỗi → dùng routing cũ |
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

   - Trường có tên chứa `password`, `secret`, `token`, `api_key`, `access_key`, `authorization` bị che thành `\*\*\*`.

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
| `api.heartbeat.failed` | WARNING | `api.py` | Không gửi được heartbeat vào Redis (API vẫn phục vụ) |
| `deploy.start`, `deploy.launch`, `deploy.health.ok`, `deploy.smoke.ok` | INFO | `skillops/deployer.py`, `launcher.py` | Các bước dựng và kiểm tra API mới |
| `deploy.canary.step`, `deploy.canary.ok` | INFO | `skillops/deployer.py` | Một bước canary (mức %), bước đạt |
| `deploy.canary.low_traffic`, `deploy.canary.skipped` | WARNING | `skillops/deployer.py` | Ít request để đánh giá canary / không có bản cũ khỏe nên chuyển thẳng |
| `deploy.switch`, `deploy.stop`, `deploy.done` | INFO | `skillops/deployer.py` | Chuyển 100% traffic, tắt API cũ, xong |
| `deploy.drain.timeout`, `deploy.stop.kill` | WARNING | `skillops/deployer.py`, `launcher.py` | Hết giờ chờ request cũ / phải SIGKILL |
| `deploy.failed` | ERROR | `skillops/deployer.py` | Bản mới không đạt, đã tắt, bản cũ vẫn phục vụ |
| `deploy.refused`, `rollback.refused` | ERROR | `pipeline.py` | Đang có lần triển khai khác, hoặc không có version để triển khai |
| `state.routing.set`, `state.deploy.status` | INFO | `skillops/state.py` | Đổi routing, đổi trạng thái một API |
| `gateway.request` | INFO / WARNING | `gateway.py` | Một request qua gateway, kèm `upstream` đã trả lời |
| `gateway.upstream.failed`, `gateway.redis.failed` | WARNING | `gateway.py` | Không kết nối được API phía sau / không đọc được Redis |
| `\*.failed` | ERROR | mọi nơi dùng `log_duration` | Thao tác được đo thời gian bị lỗi, kèm traceback |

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
| `Error 61 connecting to localhost:6379` | Redis chưa bật: `docker compose up -d redis`, kiểm tra `REDIS_URL` trong `.env` |
| `deploy` báo "Đang có lần triển khai khác giữ khóa" | Chờ lần kia xong. Nếu lần kia đã bị ngắt giữa chừng, khóa tự hết hạn; xem `rollout` trong `status` |
| `deploy` báo "API mới không sẵn sàng sau ...s" | Xem log của tiến trình đó ở `logs/<deploy_id>.log`. Thường do MLflow không tới được hoặc tải skill chậm: tăng `DEPLOY_HEALTH_TIMEOUT_S` |
| Gọi gateway nhận `503 Chưa có bản API nào đang phục vụ` | Chưa `deploy` lần nào, hoặc đã `undeploy`. Chạy `python pipeline.py deploy` |
| `status` cảnh báo "không còn gửi heartbeat" / "không trả lời /health" | Tiến trình API đã chết. Chạy lại `python pipeline.py deploy` (bản chết bị thay, không chia canary với nó) |
| `ModuleNotFoundError: No module named 'mlflow'` | Chưa bật môi trường Python: `source .venv/bin/activate`. Chưa có `.venv` thì chạy `make venv` |
| `make: uv: command not found` hoặc `Chưa có uv` | Cài uv (mục 5), hoặc cài thư viện bằng tay (mục 7) |
| `make test` dừng ở flake8 / pylint | Chạy `make style` để tự sửa định dạng, lỗi còn lại sửa tay theo dòng được báo |
| Cần biết agent đã làm gì ở từng bước | Chạy lại với `LOG_LEVEL=DEBUG` (mục 15) |

## 17. Tắt và dọn dẹp

```bash

python pipeline.py undeploy   # tắt các tiến trình API do deploy bật (trước khi tắt Redis)

docker compose stop      # tắt, giữ nguyên dữ liệu (bật lại: docker compose up -d)

docker compose down      # xóa chương trình, vẫn giữ dữ liệu

docker compose down -v   # xóa luôn dữ liệu: mất toàn bộ run, version và file. Không khôi phục được

```

## 18. Tìm hiểu thêm

- Tài liệu MLflow: https://mlflow.org/docs/latest/

- Cách deepagents nạp skill: phần mô tả đầu file `deepagents/middleware/skills.py` trong thư viện đã cài.

- Muốn hiểu rõ cách làm, đọc `SkillPipeline` trong `pipeline.py` theo thứ tự `eval_local` → `register` →

  `eval_version` → `promote`, rồi đến `SkillService` trong `skillops/service.py` và `api.py`, cuối cùng là

  `Deployer.deploy` trong `skillops/deployer.py` và `Gateway.forward` trong `gateway.py`.
