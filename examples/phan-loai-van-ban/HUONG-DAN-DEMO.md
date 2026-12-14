# Kịch bản demo: SkillOps với agent Claude CLI, từ viết skill tới chạy trên prod

[← Ví dụ phân loại văn bản](README.md) · Slide: `SkillOps_phát_triển_và_ship_skill_agent_lên_prod_bằng_MLflow.pdf`

Tài liệu cho **người trình bày** (và đồng nghiệp muốn chạy lại): chuẩn bị máy thế nào, từng màn gõ lệnh gì, nói gì,
**mở màn hình nào trên MLflow UI**, và kiểm tra thế nào là thành công. Mọi kết quả được xem trên giao diện web của
MLflow (Experiments, Traces, Artifacts, Skills) hoặc trên trình duyệt (gateway); terminal chỉ dùng để chạy lệnh.

Mọi bước được gõ trực tiếp bằng **lệnh của `skillops`** (`skillops --config skillops.yaml ...` cho người phát triển,
`skillops --project van-thu.yaml ...` cho người deploy) và vài lệnh shell phụ (`curl`, `diff`), để khán giả thấy đúng
lệnh mà mỗi vai sẽ dùng hằng ngày. Cách mở terminal và thư mục chạy lệnh: [mục 1.5](#15-bố-trí-màn-hình-và-terminal).

> **Về hình ảnh.** 36 ảnh trong `hinh/` được chụp trong buổi **tổng duyệt ngày 14/12/2026** (6 ảnh A10 chụp sau khi
> bổ sung token, evaluation dataset và assessment, trên MLflow làm sạch rồi chạy lại): chạy thật từng màn bằng
> `claude-cli:sonnet` trên stack sạch (version 1 → 5), số liệu trong ảnh là số thật. Ảnh MLflow UI chụp bằng Chrome
> (1440 × 900); ảnh terminal dựng từ output có màu của chính các lệnh (vài ảnh lược bớt phần giữa, có ghi
> `... (lược bớt) ...`); ảnh editor dựng từ nội dung file thật trong khung kiểu VS Code; ảnh `/gateway/status` là JSON
> thật của gateway trong khung trình duyệt, các khóa cần chỉ được tô vàng. Ảnh terminal có thêm vài dòng chú thích
> (`$ ...` màu xám, `>> ...` màu vàng) của lần tổng duyệt; lệnh `skillops` và output của nó giống hệt khi gõ tay theo
> tài liệu này. Dưới mỗi ảnh là *cách chụp lại*; danh sách
> đầy đủ ở [Phụ lục A](#phụ-lục-a-danh-sách-ảnh-cần-chụp).

**Mục lục**
[0. Tổng quan](#0-tổng-quan) ·
[1. Chuẩn bị](#1-chuẩn-bị-trước-buổi-demo) ·
[2. Phần A: phát triển skill](#2-phần-a-luồng-phát-triển-skill) ·
[3. Phần B: deploy](#3-phần-b-luồng-deploy) ·
[4. Góc nhìn quản lý](#4-góc-nhìn-quản-lý-3-phút) ·
[5. 12 painpoint](#5-12-painpoint-ứng-với-màn-nào) ·
[6. Sự cố và dự phòng](#6-sự-cố-thường-gặp-và-phương-án-dự-phòng) ·
[7. Câu hỏi hay gặp](#7-câu-hỏi-khán-giả-hay-hỏi) ·
[Phụ lục A](#phụ-lục-a-danh-sách-ảnh-cần-chụp)

---

## 0. Tổng quan

### Câu chuyện

Phòng văn thư cần một agent đọc **văn bản đến** và trả lời *chuyển cho đơn vị nào*: `{"don_vi", "ly_do"}`. Agent là
**deepagent chạy bằng Claude** qua Claude Code CLI (`claude -p`, không cần API key): Claude đọc `SKILL.md`, chạy
script của skill, trả JSON. Skill đi qua bốn bản, mọi bản eval trên **cùng một goldset 17 câu**:

| Bản | Thay đổi | accuracy (tổng duyệt) | Gate (≥ 0.70) | Kết cục |
|---|---|---|---|---|
| v1 | 3 phòng: Tài chính - Kế toán, Tổ chức - Nhân sự, Văn phòng | 0.47 | trượt | `draft`, `stage=rejected` |
| v2 | + Phòng Kỹ thuật - CNTT, thêm từ khóa | 0.76 | đạt | `@prod`, deploy lần đầu |
| v3 | + chuẩn hóa văn bản và **từ điển nội bộ** ("Sen Vàng" là phần mềm nội bộ → phần mềm) | 0.82 | đạt | `@prod`, deploy blue-green |
| v4 | **chỉ sửa `SKILL.md` + tài liệu tham khảo**: khi script không khớp từ khóa, Claude tự suy luận theo chức năng | 1.0 | đạt | `@prod`, deploy canary |

v4 là điểm nhấn: script và bảng từ khóa **giữ nguyên**, chỉ đổi hướng dẫn cho agent, điểm tăng từ 0.82 lên 1.0. Chỉ
agent thật (Claude) mới làm được; model giả lập `offline` cho v4 cùng điểm với v3. Đó là lý do skill cần eval bằng
chính agent sẽ chạy trên prod, và vì sao agent đã eval được ghi kèm version.

### Hai vai, MLflow ở giữa

```mermaid
flowchart LR
    subgraph DEV["Người phát triển skill · phat-trien-skill/ · skillops.yaml"]
        D1["Viết skill<br/>SKILL.md, scripts/, assets/, references/"] --> D2["eval --skill<br/>(chạy trên máy)"]
        D2 --> D3["register → version n"]
        D3 --> D4["eval --version n"]
        D4 --> D5{"promote n<br/>gate?"}
    end
    subgraph ML["MLflow :5001"]
        M1["Experiment: mỗi lần eval một run<br/>params, metrics, results.json, Traces"]
        M2["Skill Registry: version bất biến,<br/>digest, tag, alias @prod"]
    end
    subgraph OPS["Người deploy · trien-khai/ · van-thu.yaml"]
        O1["deploy --skill tên"] --> O2["health + smoke"] --> O3["chuyển traffic<br/>blue-green / canary"]
        O3 --> O4["status · rollback"]
    end
    D2 -.-> M1
    D4 -.-> M1
    D3 --> M2
    D5 -->|"đạt: @prod = n"| M2
    M2 -->|"tên skill + version"| O1
```

### Lịch trình (khoảng 40 phút)

Cột *Lệnh* ghi lệnh `skillops` chính của màn (bỏ phần `--config skillops.yaml` / `--project van-thu.yaml`); lệnh đầy
đủ ở từng màn bên dưới.

| Màn | Vai | Nội dung | Lệnh | Thời lượng | Painpoint |
|---|---|---|---|---|---|
| A1 | Dev | Skill theo chuẩn, agent Claude dùng skill thế nào | (mở thư mục skill) | 4' | 4, 5 |
| A2 | Dev | Goldset: xây thế nào | (mở file) | 4' | 2, 3 |
| A3 | Dev | Eval: scorer, gate, trace | (mở file) | 4' | 2, 3 |
| A4 | Dev | v1 trượt gate, xem run trên MLflow UI | `all --skill skills/v1/...` | 5' | 1, 2, 7 |
| A5 | Dev | v2 lên `@prod`, so sánh run, Skill Registry | `eval --skill` → `register` → `eval --version 2` → `promote` | 4' | 1, 4, 8, 9 |
| B1 | Deploy | Dựng project, deploy lần đầu, kiểm tra | `gateway`, `deploy --skill`, `status` | 5' | 6, 10, 12 |
| A6 | Dev | v3 lên `@prod` | `eval --skill` → `register` → `eval --version 3` → `promote` | 1' | 1 |
| B2 | Deploy | Blue-green trong lúc có traffic | `deploy --skill` | 2' | 11 |
| A7 | Dev | Phân tích lỗi trên UI: nhóm "không khớp từ khóa" | (MLflow UI), `curl` | 3' | 2, 7 |
| A8 | Dev | v4: sửa SKILL.md, đọc Traces, lên `@prod` | `eval --skill` → `register` → `eval --version 4` → `promote` | 4' | 1, 2, 3 |
| B3 | Deploy | Canary v4 trong lúc có traffic | `deploy --skill --strategy canary` | 3' | 11 |
| B4 | Deploy | Nghiệm thu sau deploy | `status --skill`, `curl` | 3' | 12 |
| B5, B6 | Deploy | Rollback; version chưa eval không deploy được | `rollback`, `deploy`; `register` + `deploy --version 5` | 3' | 8, 11 |
| A10 | Dev | Mọi chỉ số trên GenAI: Datasets, Evaluation runs, token, Compare | (MLflow UI) | 3' | 2, 3, 7 |
| QL | Quản lý | Ba màn hình cho quản lý | (MLflow UI) | 3' | 7, 9, 12 |

Tùy chọn khi còn giờ: **A9** đổi model haiku (`SKILL_MODEL=claude-cli:haiku skillops ... eval`, painpoint 3), **B7**
cùng skill vào project thứ hai (`skillops --project thu-nghiem.yaml deploy`, painpoint 12).

---

## 1. Chuẩn bị (trước buổi demo)

### 1.1 Máy chạy demo

| Cần | Vì sao | Kiểm |
|---|---|---|
| Linux, macOS hoặc **WSL2** trên Windows | `deploy` bật/tắt tiến trình API theo process group (`os.killpg`), Windows thuần không có | `uname -a` |
| Python **3.11** + venv của repo | `skillops` yêu cầu 3.11 | `python -V` |
| **Claude Code CLI** đã đăng nhập | Agent gọi `claude -p`; cả lúc eval lẫn lúc API chạy trên prod | `claude --version`, rồi `claude` một lần để đăng nhập |
| Docker | MLflow 3.18.1 + Postgres + MinIO + Redis | `docker compose version` |
| Trình duyệt | MLflow UI `http://localhost:5001`, gateway `http://localhost:8000` | |

```bash
cd demo_skill_agent
make venv && source .venv/bin/activate          # hoặc: python3.11 -m venv .venv && pip install -e ".[api,deploy]"
cp .env.example .env                            # SKILL_MODEL=claude-cli:sonnet là mặc định
docker compose up -d && until curl -sf localhost:5001/health; do sleep 3; done
```

Kiểm máy trước buổi demo (chạy ở gốc repo, venv đang bật):

```bash
python -V                                   # Python 3.11.x
skillops --help | head -3                   # có lệnh skillops: register, all, eval, promote, gateway, deploy...
claude --version
echo 'Trả lời đúng một chữ: ok' | claude -p --model sonnet --tools "" \
  --no-session-persistence --output-format json      # có "is_error":false: đã đăng nhập, gọi được
curl -sf localhost:5001/health && echo " MLflow OK"
docker exec skillops_redis redis-cli ping            # PONG
ls examples/phan-loai-van-ban/phat-trien-skill/.llm_cache | wc -l   # số lời gọi Claude đã cache (dev)
ls examples/phan-loai-van-ban/trien-khai/.llm_cache | wc -l         # số lời gọi Claude đã cache (deploy)
```

Đạt khi: Python 3.11, có `skillops`, `claude -p` trả `"is_error":false`, MLflow trả `OK`, Redis trả `PONG`. Mở MLflow UI
→ **Skills**: chưa có `phan-loai-van-ban` (kho sạch, số version sẽ khớp slide; nếu đã có, xem mục 1.3). Số file cache
bằng 0 nghĩa là chưa tổng duyệt: eval sẽ chậm (mục 1.4).

`skillops` tự nạp `.env` (tìm từ thư mục chứa file YAML đi lên tới gốc repo), không cần `source .env`. Nếu shell đang
đặt `SKILLOPS_CONFIG` hoặc `SKILLOPS_PROJECT` thì `unset` trước, để mọi lệnh dùng đúng file `--config` / `--project`
ghi trong tài liệu.

### 1.2 Một file config cho người phát triển, một file cho người deploy

| Vai | File | Nội dung chính |
|---|---|---|
| Phát triển | `phat-trien-skill/skillops.yaml` | MLflow, tên skill, **agent** (`claude-cli:sonnet`, cache), **eval** (goldset, scorer, gate, trace) |
| Deploy | `trien-khai/van-thu.yaml` | MLflow, Redis, gateway `:8000`, dải cổng API, **rollout** (blue-green / canary), cách đóng gói API |

Hai file không đọc gì của nhau. Bàn giao giữa hai vai chỉ là **tên skill + version** trong Skill Registry.

### 1.3 Làm sạch kho trước buổi demo

Số version trên màn hình phải chạy từ 1 và `@prod` chưa trỏ đi đâu, nếu không `promote` sẽ so với bản cũ còn sót.

Trước tiên gỡ skill khỏi các project và tắt gateway nếu còn từ lần trước ([Dọn dẹp](#dọn-dẹp-sau-buổi-demo)), rồi:

```bash
docker compose down -v && docker compose up -d          # XÓA toàn bộ dữ liệu MLflow + Redis của stack này
```

> **Cảnh báo:** `down -v` xóa mọi experiment, run, skill trong MLflow của stack. Nếu stack đang có dữ liệu cần giữ,
> dùng một máy khác cho buổi demo.

Cache lời gọi Claude nằm ở `phat-trien-skill/.llm_cache/` và `trien-khai/.llm_cache/` (file trên đĩa), **không bị
xóa** bởi lệnh trên: đó là điều ta muốn ở bước sau.

### 1.4 Tổng duyệt (hôm trước): làm nóng cache và chụp ảnh

Gõ lần lượt đúng các lệnh của mục 2 và 3 theo **thứ tự trình bày** (A1 → A5, B1, A6, B2, A7, A8, B3 → B6), rồi
[dọn dẹp](#dọn-dẹp-sau-buổi-demo). Muốn biết mỗi lệnh mất bao lâu thì thêm `time` phía trước, vd
`time skillops --config skillops.yaml eval --skill skills/v2/phan-loai-van-ban`.

- Lần đầu mỗi bản skill gọi Claude thật: khoảng 17 câu × 3 lượt `claude -p` × vài giây, **4 đến 6 phút mỗi bản**,
  cả buổi tổng duyệt khoảng 30 phút.
- Mỗi lời gọi được cache theo nội dung (model, prompt, kết quả tool). `eval --version` sau `eval --skill` cùng nội
  dung nên **không gọi lại Claude**. Buổi demo thật chạy lại đúng các lệnh này sẽ lấy từ cache: mỗi màn vài giây.
- **Chụp ảnh trong lúc tổng duyệt** (theo [Phụ lục A](#phụ-lục-a-danh-sách-ảnh-cần-chụp)): đây là lần duy nhất
  `latency_p50_ms` phản ánh thời gian thật của Claude (lần chạy từ cache gần như 0 ms).
- Ghi lại accuracy thật của từng bản. Claude thường làm đúng như bảng ở mục 0; nếu lệch, dùng số thật cho các slide demo (slide 13 - 25).

Tổng duyệt xong: làm sạch kho lần nữa (mục 1.3) để buổi demo bắt đầu từ version 1; giữ nguyên `.llm_cache/`.

### 1.5 Bố trí màn hình và terminal

Mỗi vai một terminal riêng, đứng sẵn ở thư mục của vai đó (chữ to, venv đã bật trong mọi terminal):

| Cửa sổ | Mở sẵn | Dùng ở màn |
|---|---|---|
| **Terminal Dev** | `cd demo_skill_agent/examples/phan-loai-van-ban/phat-trien-skill && source ../../../.venv/bin/activate` | A1 → A9, B6 (register) |
| **Terminal Deploy** | `cd demo_skill_agent/examples/phan-loai-van-ban/trien-khai && source ../../../.venv/bin/activate` | B1 → B7, A7 (gọi thử) |
| **Terminal Gateway** | như Terminal Deploy; chạy `skillops --project van-thu.yaml gateway` ở màn B1 rồi để nguyên | B1 → hết |
| **Terminal Client** | như Terminal Deploy; client giả gọi liên tục ở B2, B3 | B2, B3 |
| Trình duyệt tab 1 | `http://localhost:5001` → Experiments | |
| Trình duyệt tab 2 | `http://localhost:5001` → Skills | |
| Trình duyệt tab 3 | `http://localhost:8000/gateway/status` (sẽ có sau màn B1) | |
| Editor | `examples/phan-loai-van-ban/phat-trien-skill/` | |

Quy ước lệnh trong tài liệu:

- Mọi lệnh của **người phát triển** chạy trong Terminal Dev, dạng `skillops --config skillops.yaml <lệnh>`. Đường dẫn
  skill tương đối theo `phat-trien-skill/`, vd `--skill skills/v2/phan-loai-van-ban`.
- Mọi lệnh của **người deploy** chạy trong Terminal Deploy, dạng `skillops --project van-thu.yaml <lệnh>`.
- Gọi thử qua gateway bằng `curl`. Đặt sẵn một lần trong Terminal Deploy và Terminal Client:

  ```bash
  export URL=http://localhost:8000/phan-loai-van-ban/v1/classify
  ```

  Hai câu dùng xuyên suốt: câu **dễ** `Báo cáo sự cố phần mềm eOffice không gửi được văn bản` (khớp từ khóa CNTT) và
  câu **khó** `Công văn về việc rà soát hợp đồng lao động thời vụ năm 2027` (không khớp từ khóa nào, đáp án Phòng Tổ
  chức - Nhân sự).

---

## 2. Phần A: Luồng phát triển skill

### A1. Skill theo chuẩn SkillOps (4 phút)

**Lời dẫn:** "Skill là một thư mục theo chuẩn Agent Skills. Không phải prompt dán trong chat, không phải zip gửi qua
Telegram. Thư mục đó được eval, được cất vào kho, được deploy nguyên vẹn."

Terminal Dev (hoặc mở thẳng trong editor):

```bash
find skills/v3/phan-loai-van-ban -type f -not -path '*/__pycache__/*'
sed -n '1,10p' skills/v3/phan-loai-van-ban/SKILL.md          # frontmatter
```

```
skills/v3/phan-loai-van-ban/
├── SKILL.md                         # frontmatter + quy trình cho agent (bắt buộc)
├── scripts/phan_loai.py             # code chạy được: --text "..." → một dòng JSON
├── scripts/chuan_hoa.py
├── assets/bang-dinh-tuyen.json      # dữ liệu: đơn vị + từ khóa (sửa file này, không sửa code)
├── assets/output-schema.json        # hợp đồng đầu ra, scorer json_schema dùng lại
└── references/huong-dan-dinh-tuyen.md   # tài liệu chỉ đọc khi cần
```

![A1. Cấu trúc skill và frontmatter SKILL.md trong editor](hinh/a1-cau-truc-skill.png)

> **Cách chụp lại:** editor, cây thư mục `skills/v3/phan-loai-van-ban/` bên trái, `SKILL.md` mở bên phải (thấy cả
> frontmatter và mục "Quy trình").

**Chuẩn SkillOps cho một skill** (điểm cần nói):

| Quy tắc | Trong ví dụ | Vì sao |
|---|---|---|
| Tên thư mục = `name` trong frontmatter = tên trong Skill Registry | `phan-loai-van-ban` | Người deploy gọi đúng tên này; gateway dùng làm đường dẫn `/<tên>/...` |
| Frontmatter đủ `name`, `description`, `allowed-tools`, `metadata.version`, `metadata.changelog` | `allowed-tools: read_file execute` | `description` để agent biết khi nào dùng; `allowed-tools` giới hạn tool agent được gọi (cả khi chạy trên prod); `changelog` hiện trong kho |
| Việc xác định được → `scripts/`; dữ liệu → `assets/`; giải thích dài → `references/` | bảng từ khóa là JSON, không nằm trong code | Agent chỉ đọc thêm khi cần (tiết kiệm token); sửa dữ liệu không cần sửa code |
| Định dạng đầu ra có schema đi kèm | `assets/output-schema.json` | Eval kiểm được, API phía sau đọc được |
| Script chỉ dùng thư viện chuẩn, nhận tham số, in kết quả ra stdout | `python scripts/phan_loai.py --text "..."` | Agent chạy trong sandbox: chỉ được `python /skills/<skill>/scripts/<file>.py`, không shell, không biến môi trường |
| Mỗi bản một thư mục `skills/vN/` khi phát triển | `skills/v1` … `skills/v4` | So sánh, eval lại bản cũ bất cứ lúc nào; trong kho mỗi bản là một version bất biến |

**Agent Claude dùng skill thế nào:** `agent.model: claude-cli:sonnet` trong `skillops.yaml`. Mỗi lượt suy nghĩ của
agent là một lời gọi `claude -p` (Claude Code đã đăng nhập, tool có sẵn của Claude Code bị tắt). Claude chỉ *đề xuất*
tool call; deepagent chạy tool trong sandbox rồi đưa kết quả lại. Với một văn bản, agent thường đi ba lượt:
`read_file SKILL.md` → `execute python .../phan_loai.py --text "..."` → trả JSON. Từng lượt này sẽ thấy trên tab
**Traces** của MLflow ở màn A4.

### A2. Xây goldset (4 phút)

**Lời dẫn:** "Không có goldset thì 'thấy ổn' chỉ là cảm giác. Goldset là bộ câu có đáp án đúng, cố định, mọi bản
skill đều eval trên đúng bộ này nên mới so sánh được."

Mở `phat-trien-skill/data/eval.jsonl` (17 dòng):

```json
{"text": "Đề nghị thanh toán kinh phí tổ chức hội thảo quý IV", "label": "Phòng Tài chính - Kế toán", "nhom": "co-tu-khoa"}
{"text": "Báo cáo tiến độ dự án   Sen Vàng tháng 11 (văn bản dán từ PDF)", "label": "Phòng Kỹ thuật - CNTT", "nhom": "co-tu-khoa"}
{"text": "Công văn về việc rà soát hợp đồng lao động thời vụ năm 2027", "label": "Phòng Tổ chức - Nhân sự", "nhom": "khong-tu-khoa"}
{"text": "Đề nghị đóng dấu và phát hành văn bản của Ban Giám đốc", "label": "Văn phòng", "nhom": "doi-chung"}
```

![A2. Goldset eval.jsonl trong editor](hinh/a2-goldset.png)

> **Cách chụp lại:** editor mở `data/eval.jsonl`, thấy đủ 17 dòng và cột `nhom`.

**Cách xây goldset** (áp dụng cho skill khác):

| Nguyên tắc | Trong ví dụ |
|---|---|
| **Mỗi lớp đáp án đều có mặt**, không để một lớp áp đảo | 4 đơn vị, mỗi đơn vị 3 đến 6 câu |
| **Ca bình thường** lấy từ dữ liệu thật (trích yếu văn bản đã xử lý) | 13 câu `co-tu-khoa` |
| **Ca khó / ca biên** có chủ đích: định dạng xấu, diễn đạt khác | câu dán từ PDF chỉ nhắc tên hệ thống nội bộ "Sen Vàng"; 3 câu `khong-tu-khoa` (hợp đồng lao động, tài khoản VPN, hóa đơn tiền điện) |
| **Ca đối chứng**: chặn việc sửa một chỗ làm hỏng chỗ khác | 1 câu `doi-chung`: không có từ khóa nào và đúng là Văn phòng; bản "thông minh hơn" không được đẩy nhầm đi nơi khác |
| Thêm **cột mô tả nhóm** (`nhom`, nguồn, độ khó) | `nhom` không dùng để chấm; nằm trong bản sao goldset lưu kèm run, scorer tự viết đọc được (`case.row`) |
| **Đáp án do người nghiệp vụ gán**, viết đúng chính tả như đầu ra | `"Phòng Kỹ thuật - CNTT"` đúng như trong bảng định tuyến |
| Lỗi người dùng báo trên prod → **thêm vào goldset**, eval lại mọi bản | 3 câu `khong-tu-khoa` chính là loại văn bản người dùng phàn nàn bị đẩy hết về Văn phòng |
| Goldset đổi thì mọi điểm cũ hết so sánh được: đổi có chủ đích, eval lại bản đang chạy | MLflow ghi `eval_data_digest` cho mỗi run, nhìn là biết hai run có cùng goldset không |
| Nhỏ mà đúng hơn lớn mà sai: bắt đầu 15 đến 50 câu, lớn dần theo lỗi thật | 17 câu |

#### Định dạng file goldset

Goldset là một **bảng**: mỗi mẫu là một dòng, mỗi dòng có nhiều **cột** (key). skillops chỉ cần biết hai cột, và
**tên hai cột do bạn đặt**: `text` và `label` trong ví dụ không phải từ khóa bắt buộc, chỉ là tên đã chọn. Tên cột
nào được dùng thì khai báo đúng tên đó trong mục `eval:` của `skillops.yaml`:

```yaml
eval:
  dataset: data/eval.jsonl   # đường dẫn file goldset, tương đối theo thư mục chứa skillops.yaml
  input_field: text          # TÊN CỘT chứa câu hỏi / văn bản đưa cho agent      → ở đây là key "text"
  expected_field: label      # TÊN CỘT chứa đáp án đúng để scorer so             → ở đây là key "label"
```

Nghĩa là giá trị điền vào `input_field` / `expected_field` chính là **tên key** trong từng dòng goldset, không phải
nội dung. Với dòng `{"text": "Đề nghị thanh toán...", "label": "Phòng Tài chính - Kế toán", "nhom": "co-tu-khoa"}`:

| Cột | Khai báo ở | Dùng làm gì |
|---|---|---|
| `text` | `input_field: text` | Nội dung cột này (chuyển thành chuỗi) là **thứ duy nhất đưa cho agent**, giống như người dùng gửi tin nhắn |
| `label` | `expected_field: label` | Đáp án đúng. Scorer `exact_match` so `output["don_vi"]` (do `output_key: don_vi`) với giá trị này; ghi vào `results.json` thành trường `expected` |
| `nhom` | (không khai báo) | Không đưa cho agent, không dùng để chấm. Scorer tự viết đọc được qua `case.row["nhom"]` (cả dòng goldset được giữ trong `case.row`) |

Đổi tên cột thì chỉ cần đổi hai dòng trong YAML, ví dụ goldset dùng tên cột theo nghiệp vụ:

```jsonl
{"trich_yeu": "Đề nghị thanh toán kinh phí tổ chức hội thảo quý IV", "don_vi_xu_ly": "Phòng Tài chính - Kế toán"}
```

```yaml
  input_field: trich_yeu
  expected_field: don_vi_xu_ly
```

Không khai báo hai dòng này thì skillops dùng mặc định `input_field: text`, `expected_field: label`.

#### Goldset nhiều cột: nhiều cột đầu vào, nhiều cột đáp án

Goldset **không bị giới hạn ở hai cột**. Cả `input_field` lẫn `expected_field` nhận **một tên cột** hoặc **danh sách
tên cột**; cột không khai báo ở đâu (như `nhom`) vẫn được giữ trong `case.row` cho scorer tự viết và trong bản sao
goldset của run, không cần cấu hình gì.

| Khai báo | Agent nhận / đáp án là | Dùng khi |
|---|---|---|
| `input_field: text` | Nguyên giá trị cột `text` | Đầu vào là một đoạn văn bản (ví dụ này) |
| `input_field: [tieu_de, noi_dung]` | **Một JSON object** `{"tieu_de": "...", "noi_dung": "..."}`, khóa theo đúng thứ tự khai báo | Đầu vào gồm nhiều phần |
| `expected_field: label` | Giá trị cột `label` | Một đáp án |
| `expected_field: [don_vi, do_khan]` | Dict `{"don_vi": ..., "do_khan": ...}` theo tên cột | Agent trả nhiều trường, tên cột goldset trùng tên trường đầu ra |
| `expected_field: {don_vi: label, do_khan: muc_khan}` | Dict `{"don_vi": <cột label>, "do_khan": <cột muc_khan>}` | Như trên nhưng tên cột goldset khác tên trường đầu ra |
| `expected_field: null` | Không có đáp án | Chỉ chấm định dạng, scorer tự viết |

Danh sách một phần tử (`[text]`) tương đương một cột. Ô trống của một cột đáp án là `null`: mẫu đó không được chấm ở
cột ấy (điểm `None`, không tính vào trung bình), các cột khác vẫn chấm.

**Chấm khi có nhiều cột đáp án.** `exact_match` và `contains` có thêm tham số `expected_key`: khóa nào của đáp án đem
so (mặc định bằng `output_key`). Mỗi trường muốn có metric riêng thì thêm một scorer; muốn một metric "đúng cả bản ghi"
thì bỏ trống cả `output_key` lẫn `expected_key`:

```jsonl
{"tieu_de": "Đề nghị xử lý gấp", "noi_dung": "Mất kết nối mạng tòa nhà B từ sáng nay", "label": "Phòng Kỹ thuật - CNTT", "muc_khan": "khẩn", "nhom": "co-tu-khoa"}
```

```yaml
eval:
  dataset: data/eval.jsonl
  input_field: [tieu_de, noi_dung]                     # agent nhận {"tieu_de": ..., "noi_dung": ...}
  expected_field: {don_vi: label, do_khan: muc_khan}   # đáp án {"don_vi": ..., "do_khan": ...}
  scorers:
    - valid_json
    - {type: exact_match, output_key: don_vi, name: accuracy}          # so với đáp án["don_vi"] (cột label)
    - {type: exact_match, output_key: do_khan, name: do_khan_accuracy} # so với đáp án["do_khan"] (cột muc_khan)
    - {type: exact_match, name: dung_ca_ban_ghi}                       # mọi khóa của đáp án đều đúng mới được 1
  gate:
    accuracy: 0.70
    do_khan_accuracy: 0.80                             # metric nào cũng đặt gate được
```

Khi tên khóa đáp án khác tên trường đầu ra (ví dụ dùng `expected_field: [label, muc_khan]`), chỉ rõ cặp so:
`{type: exact_match, output_key: don_vi, expected_key: label}`. `contains` bỏ trống hai khóa thì kiểm mọi giá trị đáp
án đều nằm trong câu trả lời. Đáp án nhiều cột hiện trong `results.json` thành một chuỗi JSON ở cột `expected`; mục
*Datasets* của run chỉ đánh dấu được một cột target nên để trống khi có nhiều cột.

**Đầu vào nhiều cột thì phía skill và phía API cũng phải theo.** `SKILL.md` cần nói rõ agent nhận một JSON object
gồm các khóa nào. Trên prod, người deploy khai báo cùng danh sách trong file project:
`api: {input_field: [tieu_de, noi_dung]}`: request `POST /v1/invoke {"tieu_de": "...", "noi_dung": "..."}` được ghép
thành **đúng chuỗi JSON** agent đã nhận lúc eval, và smoke test lúc deploy tự tách câu trong goldset thành các trường.

**Bốn định dạng file** (chọn theo đuôi file):

| Đuôi | Cấu trúc | Lưu ý |
|---|---|---|
| `.jsonl` | Mỗi dòng một JSON object (như ví dụ) | Dòng trống bị bỏ qua; nên dùng cho goldset sửa tay vì diff từng dòng dễ đọc |
| `.json` | **Một mảng** JSON object: `[{"text": "...", "label": "..."}, ...]` | File là object (không phải mảng) thì báo lỗi |
| `.csv` | Dòng đầu là tiêu đề cột: `text,label,nhom` | UTF-8; **mọi giá trị đọc thành chuỗi** (số `1` thành `"1"`), nên đáp án phải là chuỗi |
| `.parquet` | Bảng, đọc bằng pandas | Ô trống (NaN) được coi như không có giá trị |

**Quy tắc kiểm khi nạp** (sai thì eval dừng ngay, báo đúng số dòng):

- Mỗi dòng phải có **mọi** cột trong `input_field` và các cột đó không rỗng: thiếu thì lỗi *"dòng N thiếu cột input
  'text'"*.
- Khi đã khai báo `expected_field`, **mỗi dòng phải có (mọi) cột đó** (giá trị được phép `null`): thiếu cột thì lỗi
  *"dòng N thiếu cột expected 'label'"*. Mẫu có đáp án `null` vẫn được chạy, `exact_match` bỏ qua mẫu đó (điểm
  `None`, không tính vào trung bình), các scorer định dạng (`valid_json`, `json_schema`) vẫn chấm.
- `expected_field: null`: goldset không có đáp án, chỉ chấm được định dạng và scorer tự viết.
- File rỗng, đuôi khác bốn loại trên, hoặc không tìm thấy file: báo lỗi.

**Viết đáp án sao cho chấm được:** `exact_match` so **nguyên văn**, phân biệt hoa thường và dấu: `"Phòng Kỹ thuật -
CNTT"` khác `"Phòng kỹ thuật - CNTT"`. Đáp án phải viết đúng như đầu ra của skill (ở đây: đúng tên đơn vị trong
`assets/bang-dinh-tuyen.json`). Muốn bỏ qua hoa thường, khoảng trắng thừa và dạng Unicode thì thêm `normalize: true`
vào scorer: `{type: exact_match, output_key: don_vi, name: accuracy, normalize: true}`.

**Goldset đi theo run.** Mỗi lần eval, MLflow ghi `eval_data_digest` (sha256 của file), `eval_size`,
`eval_input_field`, `eval_expected_field` vào Parameters, và lưu **bản sao goldset** kèm run (mục *Datasets* và
`eval/dataset/`): sau này goldset trên máy có đổi thì vẫn biết bản cũ đã eval trên dữ liệu nào. Lưu ý: cột
`input_field` của goldset không liên quan tới `api.input_field` trong file project của người deploy (đó là tên trường
trong body request HTTP).

### A3. Viết eval: scorer, gate, trace (4 phút)

**Lời dẫn:** "'Đủ tốt' phải là một con số, và con số đó do máy kiểm, không do người duyệt nhớ."

Mở mục `eval:` của `phat-trien-skill/skillops.yaml`:

```yaml
eval:
  dataset: data/eval.jsonl     # goldset: .jsonl | .json | .csv | .parquet (xem "Định dạng file goldset" ở A2)
  input_field: text            # tên cột đưa cho agent
  expected_field: label        # tên cột đáp án
  scorers:
    - valid_json                                                  # valid_json_rate: câu trả lời là JSON
    - {type: exact_match, output_key: don_vi, name: accuracy}     # accuracy: don_vi đúng đáp án
    - {type: json_schema, schema: assets/output-schema.json}      # schema_valid: đúng schema đi kèm skill
    - {type: custom, target: "phan_loai_scorers:CoLyDo"}          # co_ly_do: có nêu căn cứ, không rơi về mặc định
  gate:
    accuracy: 0.70
    valid_json_rate: 1.0
  compare_metric: accuracy     # bản mới thấp hơn bản đang @prod thì không thay
  log_dataset: true            # goldset: bản sao trong run + evaluation dataset (tab Datasets của GenAI)
  trace: true                  # mỗi câu một trace (token, điểm từng scorer): xem ở GenAI, mục A10
```

![A3. Mục eval trong skillops.yaml và scorer CoLyDo](hinh/a3-eval-config.png)

> **Cách chụp lại:** editor chia đôi: trái `skillops.yaml` (mục `agent:` và `eval:`), phải `phan_loai_scorers.py`.

**Bốn loại scorer, chọn thế nào:**

| Muốn kiểm | Dùng | Ví dụ |
|---|---|---|
| Đầu ra đúng định dạng | `valid_json`, `json_schema` | Gate `valid_json_rate = 1.0`: API phía sau không bao giờ nhận chữ tự do |
| Trường chính đúng đáp án | `exact_match` (`output_key`), `contains` | `accuracy` trên `don_vi` |
| Quy tắc nghiệp vụ riêng | `custom`: lớp kế thừa `skillops.evaluation.Scorer`, trả 0..1 hoặc `None` (bỏ qua mẫu) | `CoLyDo` |
| Chất lượng câu chữ tự do | `mlflow`: LLM judge của MLflow (`Correctness`, `Guidelines`) | (không dùng trong ví dụ) |

Scorer tự viết, 10 dòng (`phat-trien-skill/phan_loai_scorers.py`):

```python
class CoLyDo(Scorer):
    name = "co_ly_do"

    def score(self, result, case):
        if result.output is None:
            return Score(0.0, "không phải JSON")
        ly_do = str(result.output.get("ly_do", "")).strip()
        if not ly_do or ly_do.startswith("không khớp"):
            return Score(0.0, "dùng đơn vị mặc định")
        return Score(1.0)
```

Metric của run = trung bình điểm các câu. **Gate** là ngưỡng tối thiểu để được `promote`; **compare_metric** chặn
regression: bản mới đạt gate nhưng thấp hơn bản đang chạy thì vẫn bị giữ lại. Cả công thức eval (agent, model, system
prompt, scorer, gate, mã nguồn scorer tự viết) được lưu vào run thành `eval/recipe.json`, nên eval lại được đúng như cũ.

### A4. v1: eval, trượt gate, đọc kết quả trên MLflow UI (5 phút)

**Lời dẫn:** "Bản đầu tiên chưa có phòng CNTT. Ta không hỏi 'chạy thử thấy ổn không', ta để máy chấm."

Terminal Dev:

```bash
skillops --config skillops.yaml all --skill skills/v1/phan-loai-van-ban    # register → eval --version 1 → promote 1
echo "mã thoát $?"
```

`all` gộp ba bước `register` → `eval --version` → `promote` trong một lệnh. Terminal: các dòng
`WARNING eval.sample.wrong` (mỗi câu sai một dòng, có `text`, `expected`, `output`), rồi
`eval.done accuracy=0.4706 ... gate_passed=False`, `WARNING promote.rejected`, **mã thoát 1**: gate chặn, v1 không
lên `@prod` (đúng kỳ vọng).

![A4.1 Terminal: v1 trượt gate](hinh/a4-1-terminal-v1.png)

> **Cách chụp lại:** Terminal Dev sau lệnh `all` của v1: dòng `eval.done` và `promote.rejected`, dòng `mã thoát 1`.

**Trên MLflow UI** (tab 1): *Experiments* → `skill-phan-loai-van-ban`. Danh sách run có
`phan-loai-van-ban-r1-v1` (eval version 1 trong kho; `-local-` là eval thư mục trên máy).

![A4.2 Danh sách run trong experiment](hinh/a4-2-experiment-runs.png)

> **Cách chụp lại:** trang experiment `skill-phan-loai-van-ban`, danh sách run, bật cột `accuracy`, `model`,
> `eval_target`.

Mở run `phan-loai-van-ban-r1-v1`, tab **Overview**:

| Khung | Đọc gì | Painpoint |
|---|---|---|
| Created by, Created at | Ai chạy, lúc nào | 7, 9 |
| Parameters | `skill_uri = skills:/phan-loai-van-ban/1`, `model = claude-cli:sonnet`, `eval_data_digest`, `eval_size = 17`, `gate` | 1, 3 |
| Metrics | `accuracy 0.47`, `valid_json_rate 1.0`, `schema_valid`, `co_ly_do`, `latency_p50_ms` | 2 |
| Datasets | `eval.jsonl` đã dùng | 3 |
| Tags | `eval_target = registry` | |

![A4.3 Run v1: Overview](hinh/a4-3-run-overview.png)

> **Cách chụp lại:** run `phan-loai-van-ban-r1-v1`, tab Overview, thấy Parameters (đặc biệt `model`,
> `eval_data_digest`), Metrics, Datasets.

Tab **Artifacts**:

| File | Nội dung |
|---|---|
| `eval/results.json` | Từng câu: `inputs`, `expected`, `output`, điểm từng scorer, lý do (`*_rationale`) |
| `eval/recipe.json` | Công thức eval: goldset (đường dẫn, digest), agent (model, system prompt), scorer, gate |
| `eval/scorers/phan_loai_scorers.py` | Mã nguồn scorer tự viết đúng lúc eval |
| `eval/dataset/eval.jsonl` | Bản sao goldset |
| `logs/eval.log` | Log của lần eval |

![A4.4 Run v1: eval/results.json](hinh/a4-4-results-json.png)

> **Trong ảnh:** tab Artifacts, `eval/results.json` (bỏ tick *View as table*), cuộn tới câu CNTT bị sai. MLflow lưu
> file dạng bảng: đầu file là `columns`, mỗi mẫu là một mảng giá trị theo đúng thứ tự `inputs`, `expected`,
> `output`, `valid_json`, `latency_ms`, `valid_json_rate`, `accuracy`, `schema_valid`, `co_ly_do`,
> `co_ly_do_rationale` (run eval từ bản skillops có token thêm cột `trace_id`, `input_tokens`, `output_tokens`,
> `total_tokens`). Câu "Báo cáo sự cố mất kết nối mạng": đáp án `Phòng Kỹ thuật - CNTT`, output `Văn phòng`
> (`không khớp, dùng mặc định`), `accuracy = 0`, `co_ly_do = 0`. Bật *View as table* để xem dạng bảng có tên cột.

![A4.5 Run v1: eval/recipe.json](hinh/a4-5-recipe-json.png)

> **Trong ảnh:** tab Artifacts, `eval/recipe.json`: khối `dataset` (đường dẫn, digest, `input_field`, `expected_field`),
> `agent` (`model: claude-cli:sonnet`, system prompt) và đầu danh sách `scorers`; khối `gate` ở cuối file.

Tab **Traces**: 17 trace, mỗi câu một trace. Mở trace của câu *"Báo cáo sự cố mất kết nối mạng tại tòa nhà B"*: cây
span `LangGraph` → `model` (`ClaudeCliChatModel`) → `tools` / `read_file` (đọc `SKILL.md`) → `model` → `execute`
(chạy `phan_loai.py`, kết quả `{"don_vi": "Văn phòng", "ly_do": "không khớp, dùng mặc định"}`) → `model` (trả JSON).
Thấy ngay: **agent làm đúng quy trình, sai là do skill v1 chưa có phòng CNTT**, không phải do Claude.

![A4.6 Run v1: Traces, một câu sai](hinh/a4-6-trace-v1.png)

> **Cách chụp lại:** tab Traces, mở một trace câu CNTT, cây span bên trái, span `execute` được chọn để thấy input
> (lệnh `python .../phan_loai.py --text ...`) và output (JSON của script).

**Skills** (tab 2) → `phan-loai-van-ban` → **Version 1**: status **Draft**, Metadata có `stage = rejected`,
`accuracy = 0.4706`, `eval_run_id`. Không có alias: bản này không bao giờ tới tay người deploy.

![A4.7 Skill Registry: version 1 bị từ chối](hinh/a4-7-registry-v1.png)

> **Cách chụp lại:** trang Skills → `phan-loai-van-ban`, chọn Version 1, khung Details (Status, Metadata).

### A5. v2: eval trên máy, release, lên `@prod` (4 phút)

**Lời dẫn:** "v2 thêm phòng CNTT. Quy trình chuẩn: eval thư mục trên máy trước, đạt mới cất vào kho, eval lại đúng
bản trong kho, rồi promote."

Terminal Dev:

```bash
diff -u skills/v1/phan-loai-van-ban/assets/bang-dinh-tuyen.json \
        skills/v2/phan-loai-van-ban/assets/bang-dinh-tuyen.json | head -40     # v2 thêm phòng CNTT
skillops --config skillops.yaml eval --skill skills/v2/phan-loai-van-ban      # eval trên máy: run -local-v2
skillops --config skillops.yaml register --skill skills/v2/phan-loai-van-ban  # in ra số version: 2 (draft)
skillops --config skillops.yaml eval --version 2                              # tải đúng version 2, kiểm digest
skillops --config skillops.yaml promote --version 2                           # promote.done → @prod = 2
```

`register` in ra **số version** vừa tạo; các lệnh sau dùng đúng số đó (kho sạch thì là 2).

| Lệnh | Làm gì | Ghi lên MLflow |
|---|---|---|
| `eval --skill <thư mục>` | Eval bản đang sửa, chưa đăng ký | run `-local-v2`, tag `eval_target=local`, lưu kèm `skill_src/` |
| `register` | Cất cả thư mục thành version mới, **không sửa được nữa** | Skill version 2, `draft`, `stage=candidate`, content digest |
| `eval --version 2` | Tải **đúng** version 2 từ kho (kiểm digest), eval | run `-r2-v2`; tag lên version: điểm, `eval_run_id`, **`agent`** (model, system prompt...) |
| `promote --version 2` | Đạt gate và không kém `@prod` hiện tại → chuyển alias | version 2 `active`, `stage=prod`, alias `@prod` |

**MLflow UI**: Experiments → tick `phan-loai-van-ban-r1-v1` và `phan-loai-van-ban-r2-v2` → **Compare**: accuracy 0.47
→ 0.76, cùng `eval_data_digest` (cùng goldset nên so được).

![A5.1 Compare v1 và v2](hinh/a5-1-compare-v1-v2.png)

> **Cách chụp lại:** màn Compare hai run (thu gọn *Visualizations*): Run details, bảng Parameters (dòng
> `eval_data_digest` giống nhau) và Metrics (accuracy 0.471 → 0.765, co_ly_do). Bật *Show diff only* ở Parameters để
> chỉ còn các dòng khác nhau (`skill_uri`, `skill_digest`...).

**Skills** → `phan-loai-van-ban` → **Version 2**: **Active**, alias **@prod**, Metadata: `accuracy`, `valid_json_rate`,
`eval_run_id` (bấm được về run), `agent` (JSON: `model: claude-cli:sonnet`, system prompt, timeout), `stage = prod`;
*Content digest*; *Reference URIs* `skills:/phan-loai-van-ban/2`, `skills:/phan-loai-van-ban@prod`.

![A5.2 Skill Registry: version 2 mang @prod](hinh/a5-2-registry-v2-prod.png)

> **Cách chụp lại:** Skills → `phan-loai-van-ban`, Version 2 được chọn: cột Versions bên trái (v1 Draft, v2 Active
> @prod), khung Details bên phải đủ Status, Aliases, Metadata, Content digest.

**Lời dẫn khi chỉ vào tag `agent`:** "Người deploy không cần file config của tôi. Version 2 tự mang theo agent đã qua
gate: prod sẽ chạy đúng Claude Sonnet, đúng system prompt này." Bàn giao: *`phan-loai-van-ban`, version 2*.

> Chuyển sang **Phần B, màn B1** (deploy lần đầu), rồi quay lại A6.

### A6. v3: chuẩn hóa văn bản, lên `@prod` (1 phút)

Terminal Dev, cùng bốn bước như v2:

```bash
skillops --config skillops.yaml eval --skill skills/v3/phan-loai-van-ban      # run -local-v3: accuracy 0.82
skillops --config skillops.yaml register --skill skills/v3/phan-loai-van-ban  # → 3
skillops --config skillops.yaml eval --version 3
skillops --config skillops.yaml promote --version 3                           # 0.82 > 0.76 → @prod = 3
```

v3 thêm **từ điển nội bộ** `tu_dien` vào `assets/bang-dinh-tuyen.json` (sửa dữ liệu, không đụng bảng từ khóa) và cho
`chuan_hoa.py` thay từ nội bộ bằng từ chuẩn trước khi so: *"Báo cáo tiến độ dự án Sen Vàng tháng 11"* ("Sen Vàng" là
tên phần mềm quản lý nội bộ) thành "... dự án phần mềm ...", khớp Phòng Kỹ thuật - CNTT. accuracy 0.76 → 0.82.

> **Bài học từ tổng duyệt: cải tiến nào agent tự làm được thì không đo ra điểm.** Hai thiết kế đầu của v3 đều cho v2
> **cùng điểm** v3 khi eval bằng Claude thật:
>
> 1. Chỉ gộp khoảng trắng cho câu dán từ PDF (`"sự   cố phần  mềm"`): khi viết lệnh `phan_loai.py --text "..."`,
>    Claude tự gộp khoảng trắng nên script v2 vẫn khớp.
> 2. Mở viết tắt `ATTT`: Claude tự nhận ra "ATTT = an toàn thông tin", bỏ qua kết quả "Văn phòng" của script v2 và
>    trả CNTT (lý do: *"Script không nhận ra từ viết tắt này..."*), dù SKILL.md v2 dặn trả nguyên JSON.
>
> Model giả lập `offline` thì vẫn cho v2 thấp hơn v3 ở cả hai cách. Cải tiến có giá trị đo được là **kiến thức riêng
> của tổ chức** mà model không thể biết (tên hệ thống, dự án nội bộ). Và chỉ eval bằng chính agent chạy trên prod mới
> phân biệt được hai loại cải tiến này.

**Skills**: Version 3 **Active @prod**, Version 2 chuyển **Deprecated** (`stage = archived`). Lịch sử còn nguyên:
bản nào, ai đưa lên, dựa trên run nào.

![A6. Skill Registry sau khi v3 lên @prod](hinh/a6-registry-v3.png)

> **Cách chụp lại:** Skills → `phan-loai-van-ban`, cột Versions: v3 Active @prod, v2 Deprecated, v1 Draft.

> Chuyển sang **B2** (deploy v3 trong lúc có traffic), rồi quay lại A7.

### A7. Phân tích lỗi trên UI: tìm nhóm câu sai (3 phút)

**Lời dẫn:** "v3 đạt gate nhưng 3 câu vẫn sai. Người dùng phàn nàn: văn bản viết kiểu khác là bị đẩy hết về Văn
phòng. Tìm nguyên nhân trên UI, không đoán."

Terminal Dev: các câu thuộc nhóm `khong-tu-khoa` và `doi-chung` trong goldset:

```bash
grep -n '"nhom": "khong-tu-khoa"\|"nhom": "doi-chung"' data/eval.jsonl
```

Terminal Deploy: gọi câu khó vào bản đang chạy (v3) qua gateway: trả `Văn phòng`, lý do "không khớp, dùng mặc định":

```bash
curl -i -X POST $URL -H 'Content-Type: application/json' \
  -d '{"text": "Công văn về việc rà soát hợp đồng lao động thời vụ năm 2027"}'
```

Rồi trên MLflow UI:

1. **Skills** → Version 3 → Metadata `eval_run_id` → bấm sang run `phan-loai-van-ban-r3-v3`.
2. **Artifacts** → `eval/results.json`: ba câu `accuracy: 0` đều có `ly_do: "không khớp, dùng mặc định"`: script
   không thấy từ khóa nào. Đó là nhóm `khong-tu-khoa` trong goldset.
3. **Traces** → trace câu *"Công văn về việc rà soát hợp đồng lao động..."*: agent làm đúng quy trình v3, script trả
   Văn phòng, agent trả nguyên. Thêm từ khóa thì chạy theo mãi không hết; cần agent **hiểu chức năng** các đơn vị.

![A7.1 results.json của v3: ba câu sai](hinh/a7-1-results-v3.png)

> **Cách chụp lại:** run `-r3-v3`, Artifacts → `eval/results.json`, cuộn tới câu "hợp đồng lao động" (`accuracy: 0`,
> `ly_do` "không khớp, dùng mặc định").

![A7.2 Trace của v3 cho câu không khớp từ khóa](hinh/a7-2-trace-v3.png)

> **Cách chụp lại:** run `-r3-v3`, Traces → trace câu "hợp đồng lao động", span `execute` chọn sẵn (output của script).

### A8. v4: chỉ sửa SKILL.md, đọc Traces, lên `@prod` (4 phút)

**Lời dẫn:** "v4 không đụng một dòng code. Tôi chỉ sửa hướng dẫn cho agent: khi script không khớp, đọc tài liệu chức
năng các đơn vị rồi tự quyết. Thay đổi này chỉ có ý nghĩa với agent thật, và chỉ eval mới cho biết nó tốt hay hỏng."

Terminal Dev:

```bash
diff -u skills/v3/phan-loai-van-ban/SKILL.md skills/v4/phan-loai-van-ban/SKILL.md
skillops --config skillops.yaml eval --skill skills/v4/phan-loai-van-ban      # run -local-v4: accuracy 1.0
skillops --config skillops.yaml register --skill skills/v4/phan-loai-van-ban  # → 4
skillops --config skillops.yaml eval --version 4
skillops --config skillops.yaml promote --version 4                           # 1.0 > 0.82 → @prod = 4
```

Diff của `SKILL.md` (đoạn chính):

```diff
-2. Script in ra đúng một dòng JSON theo `assets/output-schema.json`. Trả về nguyên JSON đó, không thêm chữ nào khác.
+2. Script in ra đúng một dòng JSON theo `assets/output-schema.json`. Xem trường `ly_do`:
+   - **Không** bắt đầu bằng `không khớp`: script đã khớp từ khóa. Trả về nguyên JSON đó, không thêm chữ nào khác.
+   - Bắt đầu bằng `không khớp`: ... **Không trả ngay**, làm tiếp bước 3.
+3. Đọc `references/huong-dan-dinh-tuyen.md` (mục "Khi script không khớp từ khóa") rồi tự xác định đơn vị phụ trách
+   theo **chức năng** của từng đơn vị: ... `ly_do`: `suy luận: <căn cứ>`;
+   chỉ chọn `Văn phòng` khi văn bản thuộc chức năng của Văn phòng, hoặc thật sự không thuộc đơn vị nào.
```

![A8.1 Diff SKILL.md v3 → v4](hinh/a8-1-diff-skill-md.png)

> **Cách chụp lại:** editor ở chế độ so sánh `skills/v3/.../SKILL.md` với `skills/v4/.../SKILL.md` (VS Code: chọn hai
> file → *Compare Selected*).

**Traces** của run `phan-loai-van-ban-r4-v4`, câu "hợp đồng lao động": thêm một nhánh so với v3: sau `execute` (script
trả "không khớp"), agent gọi `read_file` `references/huong-dan-dinh-tuyen.md`, rồi trả
`{"don_vi": "Phòng Tổ chức - Nhân sự", "ly_do": "suy luận: ..."}`. Câu đối chứng (đóng dấu, phát hành văn bản) vẫn
là Văn phòng: bản mới không làm hỏng chỗ cũ.

![A8.2 Trace v4: agent đọc tài liệu và suy luận](hinh/a8-2-trace-v4.png)

> **Cách chụp lại:** run `-r4-v4`, Traces → trace câu "hợp đồng lao động", cây span có thêm `read_file` sau `execute`,
> span `model` cuối được chọn để thấy câu trả lời "suy luận: ...".

**Experiments** → tick bốn run `-r1-v1` … `-r4-v4` → **Compare** (hoặc chế độ biểu đồ của danh sách run):
accuracy **0.47 → 0.76 → 0.82 → 1.0**, `co_ly_do` tăng theo (0.41 → 0.71 → 0.76 → 1.0), `valid_json_rate` luôn 1.0,
cùng `eval_data_digest`. `latency_p50_ms` của v4 (9.3 s) nhỉnh hơn v2, v3 (9.0 s): câu không khớp từ khóa tốn thêm một
lượt đọc tài liệu; trung vị chỉ tăng nhẹ vì phần lớn câu vẫn khớp từ khóa. Đánh đổi được ghi lại bằng số.

![A8.3 So sánh bốn bản](hinh/a8-3-compare-v1-v4.png)

> **Cách chụp lại:** Compare 4 run registry (thu gọn *Visualizations*): Run details (tên run), bảng Parameters cùng
> `eval_data_digest`, bảng Metrics (accuracy, co_ly_do, latency_p50_ms). Muốn biểu đồ cột thì dùng chế độ biểu đồ của
> danh sách run.

**Skills**: Version 4 **Active @prod**, Version 3 **Deprecated**.

![A8.4 Skill Registry: version 4 mang @prod](hinh/a8-4-registry-v4.png)

> **Cách chụp lại:** Skills → `phan-loai-van-ban`, Version 4 chọn sẵn: Metadata (`accuracy 1.0`, `agent`, `stage prod`),
> Content digest.

> Chuyển sang **B3** (canary v4).

### A9. (Tùy chọn) Cùng skill, khác model: tái lập được kết quả (2 phút)

Terminal Dev: cùng lệnh eval, chỉ đổi model qua biến môi trường (`agent.model: ${SKILL_MODEL:-...}` trong
`skillops.yaml`):

```bash
SKILL_MODEL=claude-cli:haiku skillops --config skillops.yaml eval --skill skills/v4/phan-loai-van-ban
```

Compare run v4 (sonnet) với v4 (haiku): Parameters khác đúng một dòng `model`; Metrics khác hẳn. Tổng duyệt: Sonnet
accuracy 1.0, Haiku **0.29** (`valid_json_rate` cũng 0.29: Haiku thường trả lời bằng câu chữ thay vì đúng một JSON như
`SKILL.md` yêu cầu), latency p50 8.8 s so với 7.0 s. Cùng skill, cùng goldset, đổi model là đổi kết quả: vì vậy
`eval --version` ghi model lên version, và prod chạy đúng model đó.

![A9. Sonnet và Haiku trên cùng skill v4](hinh/a9-compare-model.png)

> **Cách chụp lại:** Compare hai run `-local-v4`: Parameters (dòng `model` khác nhau), Metrics.

### A10. Mọi chỉ số trên chế độ GenAI: Datasets, Evaluation runs, Compare (3 phút)

Mỗi lần eval (`log_dataset: true`, `trace: true`), skillops ghi kết quả cho **cả hai chế độ** của MLflow UI (công tắc
*GenAI / Model training* góc trên bên trái):

| Ghi gì | Xem ở đâu |
|---|---|
| Goldset thành **evaluation dataset** `<skill>-<file>-<digest>` (vd `phan-loai-van-ban-eval-c1a85ee2`): mỗi câu một bản ghi `inputs` (`text`), `expectations` (`label`), `tags` (`nhom`). Goldset đổi nội dung là dataset mới | GenAI → **Datasets** |
| Run log dataset đó làm input (như `mlflow.genai.evaluate`), cùng bảng `eval.jsonl` như trước | GenAI → Evaluation runs (cột Dataset); Model training → Runs (cột Dataset) |
| Mỗi câu một trace có span gốc `skill_agent` (input = văn bản, output = JSON trả lời) và **token** từng lượt Claude (`usage` của `claude -p`, gồm cả prompt cache) | Cột *Input / Output / Duration / Tokens* của từng run |
| Điểm từng câu thành **assessment** trên trace: expectation `label`; feedback `valid_json_rate`, `accuracy`, `schema_valid`, `co_ly_do` (kèm lý do), `latency_ms` | Cột assessment trong run (dòng *AVG* trên đầu cột), biểu đồ Evaluation runs, Compare |
| Metric của run: các metric cũ + `input_tokens`, `output_tokens`, `total_tokens`, `tokens_per_sample`; tag `gate_passed`, `gate_failed`, `eval_dataset` | Run Details (GenAI); cột Metrics của Runs (Model training), Compare cũ |

**GenAI → Datasets** → `phan-loai-van-ban-eval-c1a85ee2`: 17 bản ghi, nút **Evaluation Runs** mở các run đã chấm trên
dataset này.

![A10.1 Evaluation dataset trên tab Datasets](hinh/a10-1-genai-dataset.png)

> **Cách chụp lại:** GenAI → Datasets → bấm tên dataset.

**GenAI → Evaluation runs**: biểu đồ các assessment theo run (accuracy 0.47 → 0.76 → 0.82 → 1.0, run Haiku tụt xuống
0.24), bảng run có cột từng scorer.

![A10.2 Danh sách Evaluation runs](hinh/a10-2-genai-evaluation-runs.png)

> **Cách chụp lại:** GenAI → Evaluation runs.

Bấm một run (vd `-r4-v4`): mỗi câu một dòng với *Input*, *Output* (JSON), *Duration*, **Tokens**, cột `accuracy` (kéo
ngang để thấy các scorer khác); bên phải là *Run stats* (**Total tokens**), *Scorers (5)*, tag `gate_passed`. Bấm một
dòng để mở trace: cây span và các assessment (điểm + lý do) của câu đó.

![A10.3 Một run eval trên GenAI: token và điểm từng câu](hinh/a10-3-genai-run-detail.png)

> **Cách chụp lại:** GenAI → Evaluation runs → bấm `phan-loai-van-ban-r4-v4`.

**Compare**: trong run `-r4-v4`, *Select runs to compare* → `-r3-v3` → **Compare**. Tab *Overview* so Total tokens
(565.533 so với 592.035) và từng scorer (accuracy 1 so với 0.82, `co_ly_do`, `latency_ms`); tab *Details* so **từng
câu cùng input**: output của hai bản đặt cạnh nhau, duration và token (AVG, chênh lệch); *Display* để bật thêm cột
scorer.

![A10.4 Compare hai run: tổng quan](hinh/a10-4-genai-compare.png)

![A10.5 Compare hai run: từng câu](hinh/a10-5-genai-compare-rows.png)

> **Cách chụp lại:** như trên; ảnh A10.5 là tab *Details*.

Chế độ **Model training** vẫn giữ nguyên: Runs có cột Dataset (`eval.jsonl` và evaluation dataset), metric `accuracy`,
`total_tokens`, `tokens_per_sample`...; Compare, biểu đồ metric như các màn trước.

![A10.6 Model training: Runs với cột Dataset và metric token](hinh/a10-6-model-training-runs.png)

> **Cách chụp lại:** Model training → Runs → *Columns*: bật `accuracy`, `total_tokens`, `tokens_per_sample`, `model`.

Token được ghi kể cả khi lời gọi lấy từ cache `.llm_cache/` (cache lưu kèm usage của lời gọi gốc): số token là lượng
mà model đã xử lý cho câu đó, không phải chi phí của lần chạy lại. File cache cũ (trước khi có token) được gọi lại một
lần để bổ sung.

---

## 3. Phần B: Luồng deploy

Người deploy làm việc trong `trien-khai/`, **không mở gì trong `phat-trien-skill/`**. Họ cần: file project, lớp đóng
gói API của project, Redis, và trên máy chạy API: **Claude Code CLI đã đăng nhập** (vì agent đã eval là
`claude-cli:sonnet`, ghi trong tag `agent` của version).

### B0. Thiết lập project (trình bày cùng B1)

`trien-khai/van-thu.yaml`:

```yaml
project: van-thu                   # tiền tố key trong Redis
mlflow: {tracking_uri: ...}        # Skill Registry để tải skill
redis_url: redis://localhost:6379/0
gateway: {host: 0.0.0.0, port: 8000}   # client gọi :8000/<tên skill>/...
api_port_range: 8101-8199          # mỗi version một tiến trình API, chỉ mở 127.0.0.1
rollout:
  strategy: bluegreen              # hoặc canary: steps [10, 50, 100], max_error_rate 0.05
  health_timeout_s: 120
  smoke_samples: 3
  drain_timeout_s: 30
  request_timeout_s: 120           # agent Claude CLI: mỗi request vài lượt claude -p
skills:
  phan-loai-van-ban:
    alias: prod                    # deploy bản mang @prod khi không chỉ --version
    api: {class: "classify_api:ClassifyAPI", input_field: text}    # POST /v1/classify → {don_vi, ly_do, skill_version}
    smoke_texts: ["Báo cáo sự cố phần mềm eOffice không gửi được văn bản", "..."]
```

`classify_api.py`: lớp kế thừa `SkillAPI`, chỉ khai báo route `/v1/classify` và hình dạng response; nạp đúng version,
`/health`, heartbeat, log request đều do skillops lo.

![B0. File project van-thu.yaml và classify_api.py](hinh/b0-project-config.png)

> **Cách chụp lại:** editor chia đôi: `trien-khai/van-thu.yaml` và `trien-khai/classify_api.py`.

### B1. Deploy lần đầu và kiểm tra (5 phút)

**Lời dẫn:** "Người deploy nhận đúng một câu: *phan-loai-van-ban, version 2*. Không zip, không config."

**Terminal Gateway**: bật gateway riêng của project, một lần cho cả buổi, để chạy nguyên (log request hiện ở đây):

```bash
skillops --project van-thu.yaml gateway
```

**Terminal Deploy**:

```bash
sed -n '/^rollout:/,/^log:/p' van-thu.yaml                    # cách rollout + đóng gói API của project
curl -s localhost:8000/gateway/health; echo                   # gateway đã sống
skillops --project van-thu.yaml deploy --skill phan-loai-van-ban          # không chỉ --version: bản mang @prod
curl -i -X POST $URL -H 'Content-Type: application/json' \
  -d '{"text": "Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'
skillops --project van-thu.yaml status --skill phan-loai-van-ban
```

`deploy` in log từng bước rồi in JSON kết quả ra stdout:

| Bước | Dòng log | Ý nghĩa |
|---|---|---|
| 0 | `deploy.start` | Version đích (`@prod` = 2) có tag `agent`: đã eval chính thức |
| 1 | (khóa `lock:rollout`) | Mỗi lúc một lần triển khai |
| 2 | `deploy.launch` | Bật `skillops serve` ghim version 2, cổng 8101, log `logs/<deploy_id>.log` |
| 3 | `deploy.health.ok` | `/health` trả đúng `deployment_id`, version, **digest như trong kho** |
| 4 | `deploy.smoke.ok` | Gọi thử `smoke_texts`: HTTP 200, đúng `skill_version` |
| 5 | `deploy.switch` | Gateway chuyển 100% traffic (blue-green) |
| 6 - 8 | `deploy.done` | Đăng ký skill vào project; bản cũ (nếu có) drain rồi tắt |

```json
{"project": "van-thu", "skill": "phan-loai-van-ban", "ok": true, "version": 2,
 "deploy_id": "v2-1a2b3c", "message": "đã triển khai"}
```

![B1.1 Terminal: deploy lần đầu](hinh/b1-1-terminal-deploy.png)

> **Cách chụp lại:** Terminal Deploy sau lệnh `deploy`: các dòng `deploy.launch`, `deploy.health.ok`, `deploy.smoke.ok`, `deploy.switch`,
> `deploy.done` và JSON `"ok": true`.

**Kiểm tra deploy đã thành công** (làm đủ, theo thứ tự):

| # | Kiểm | Ở đâu | Đạt khi |
|---|---|---|---|
| 1 | Mã thoát và JSON của `deploy` | Terminal | Mã 0, `"ok": true`, `version` đúng bản bàn giao |
| 2 | Gateway sống, skill đã vào project | Trình duyệt `http://localhost:8000/gateway/health` | `"ok": true`, `skills` có `phan-loai-van-ban`, `stable.version` = 2 |
| 3 | Trạng thái chi tiết | Trình duyệt `http://localhost:8000/gateway/status` (hoặc `skillops --project van-thu.yaml status`) | `prod_version` = `routing.stable.version`; `deployments[].status = live`, `process_running: true`, `last_heartbeat` có giá trị, `health.ok: true`; **`warnings: []`** |
| 4 | Client gọi được, đúng bản | `curl -i -X POST $URL ...` qua gateway (lệnh ở trên) | HTTP 200; header `X-Upstream-Version: 2`, `X-Upstream-Deployment: v2-...`; body có `don_vi`, `skill_version: 2` |
| 5 | Đúng bản đã eval | So `health.digest` trong `/gateway/status` với **Content digest** của Version 2 trên Skills | 12 ký tự đầu trùng nhau |
| 6 | Log của tiến trình API | `trien-khai/logs/<deploy_id>.log` | Có `service.reload` (đã nạp version 2) và các request, không có ERROR |

![B1.2 /gateway/status trên trình duyệt](hinh/b1-2-gateway-status.png)

> **Cách chụp lại:** trình duyệt mở `http://localhost:8000/gateway/status` (bật chế độ xem JSON đẹp của trình duyệt),
> thấy `prod_version`, `routing.stable`, `deployments[0].health`, `warnings: []`.

![B1.3 Content digest trên Skill Registry](hinh/b1-3-digest.png)

> **Cách chụp lại:** Skills → Version 2, khung Content digest (để đặt cạnh ảnh B1.2 khi trình bày mục 5).

### B2. Blue-green trong lúc có traffic (2 phút)

Sau màn A6 (`@prod` = 3):

**1. Terminal Client**: bật một client giả gọi liên tục câu dễ qua gateway, mỗi dòng là một response kèm mã HTTP, đồng
thời ghi vào `logs/client.log`:

```bash
while true; do
  curl -s -m 180 -X POST $URL -H 'Content-Type: application/json' \
    -d '{"text": "Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}' -w ' HTTP %{http_code}\n'
  sleep 0.3
done | tee logs/client.log
```

**2. Terminal Deploy**: deploy bản `@prod` mới (rollout mặc định của project là blue-green):

```bash
skillops --project van-thu.yaml deploy --skill phan-loai-van-ban
```

**3.** Để client gọi thêm khoảng 20 giây sau `deploy.done` (thấy `"skill_version":3` xuất hiện), rồi `Ctrl+C` ở Terminal
Client và đếm những gì client đã nhận (số lần | mã | version | đơn vị):

```bash
sed -E 's/^\{"don_vi":"([^"]*)".*"skill_version":([0-9]+)\} HTTP ([0-9]+)$/HTTP \3 v\2 \1/' logs/client.log | sort | uniq -c
```

```
      3 HTTP 200 v2 Phòng Kỹ thuật - CNTT
      2 HTTP 200 v3 Phòng Kỹ thuật - CNTT
```

Dòng nào không phải response JSON (lỗi, `HTTP 000` khi mất kết nối, 5xx) được giữ nguyên trong bảng đếm nên thấy ngay.
Mỗi request gọi Claude thật mất vài giây nên số lần ít; muốn bảng đếm dày hơn thì để client chạy lâu hơn trước khi
`Ctrl+C`. Cuối cùng gọi một lần ở Terminal Deploy để xem header:

```bash
curl -i -X POST $URL -H 'Content-Type: application/json' \
  -d '{"text": "Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'     # X-Upstream-Version: 3
```

**Đạt khi:** chỉ có `HTTP 200` (không có 5xx, không có `HTTP 000`), version chuyển 2 → 3. Bản v2 bị rút khỏi routing, chờ
request đang chạy xong (drain) rồi mới tắt.

![B2. Client không lỗi khi chuyển v2 → v3](hinh/b2-bluegreen.png)

> **Cách chụp lại:** sau bước 3 của B2: bảng đếm `HTTP 200 v2 / v3` và dòng `X-Upstream-Version: 3`.

### B3. Canary v4 trong lúc có traffic (3 phút)

Sau màn A8 (`@prod` = 4). Client giả lần này gọi **câu khó** ("hợp đồng lao động"), nên câu trả lời đổi theo bản:

**1. Terminal Client**: cùng vòng lặp như B2, đổi sang câu khó:

```bash
while true; do
  curl -s -m 180 -X POST $URL -H 'Content-Type: application/json' \
    -d '{"text": "Công văn về việc rà soát hợp đồng lao động thời vụ năm 2027"}' -w ' HTTP %{http_code}\n'
  sleep 0.3
done | tee logs/client.log
```

**2. Terminal Deploy**: deploy bằng canary 10% → 50% → 100%. Mỗi bước mặc định chờ 30 giây (`step_interval_s` trong
`van-thu.yaml`); khi trình bày rút xuống 10 giây:

```bash
CANARY_STEP_INTERVAL_S=10 skillops --project van-thu.yaml deploy --skill phan-loai-van-ban --strategy canary
```

**3.** Chờ thêm khoảng 20 giây sau `deploy.done`, `Ctrl+C` ở Terminal Client, đếm bằng đúng lệnh `sed ... | uniq -c`
của B2, rồi gọi câu khó một lần ở Terminal Deploy (`X-Upstream-Version: 4`, `"ly_do": "suy luận: ..."`):

```
      2 HTTP 200 v3 Văn phòng
      1 HTTP 200 v4 Phòng Tổ chức - Nhân sự
```

Trong lúc chạy, mở `/gateway/status`: `routing.canary` có v4, `canary_weight` tăng dần, `rollout.phase = canary`. Lỗi
của bản mới vượt `max_error_rate` thì skillops tự rút traffic về v3 và tắt v4 (`deploy.failed`, mã thoát 1).

![B3.1 Canary đang chạy](hinh/b3-1-canary-status.png)

> **Cách chụp lại:** trình duyệt `/gateway/status` giữa lúc lệnh `deploy --strategy canary` đang chạy: `routing.stable` v3, `routing.canary` v4,
> `canary_weight` 10 hoặc 50, `rollout.phase: canary`.

![B3.2 Kết quả client trong lúc canary](hinh/b3-2-canary-client.png)

> **Cách chụp lại:** sau bước 3 của B3: bảng đếm v3 Văn phòng / v4 Phòng Tổ chức - Nhân sự.

### B4. Nghiệm thu sau deploy (3 phút)

Terminal Deploy:

```bash
skillops --project van-thu.yaml status --skill phan-loai-van-ban
curl -i -X POST $URL -H 'Content-Type: application/json' \
  -d '{"text": "Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'      # câu dễ
curl -i -X POST $URL -H 'Content-Type: application/json' \
  -d '{"text": "Công văn về việc rà soát hợp đồng lao động thời vụ năm 2027"}' # câu khó
```

Đi lại bảng kiểm tra ở B1 với version 4, cộng thêm: câu khó trả `"ly_do": "suy luận: ..."` (đúng hành vi của v4), và
**version mang `@prod` trên Skills = `X-Upstream-Version`**: bản có điểm tốt nhất chính là bản đang phục vụ.

![B4. Nghiệm thu: status và header](hinh/b4-nghiem-thu.png)

> **Cách chụp lại:** Terminal Deploy sau các lệnh B4: JSON `status` (`prod_version: 4`, `warnings: []`) và hai lần gọi có
> `X-Upstream-Version: 4`.

### B5. Diễn tập rollback (2 phút)

Terminal Deploy:

```bash
skillops --project van-thu.yaml rollback --skill phan-loai-van-ban   # dựng lại v3 theo đúng các bước deploy
skillops --project van-thu.yaml status --skill phan-loai-van-ban     # warnings: "@prod là v4 nhưng đang phục vụ v3"
curl -i -X POST $URL -H 'Content-Type: application/json' \
  -d '{"text": "Công văn về việc rà soát hợp đồng lao động thời vụ năm 2027"}'   # v3: Văn phòng
skillops --project van-thu.yaml deploy --skill phan-loai-van-ban     # quay về @prod (v4)
curl -i -X POST $URL -H 'Content-Type: application/json' \
  -d '{"text": "Công văn về việc rà soát hợp đồng lao động thời vụ năm 2027"}'   # v4: suy luận
```

Sau `rollback`, `status` có cảnh báo **"@prod là v4 nhưng đang phục vụ v3"**: hệ thống không để lệch âm thầm. Rollback
không đổi alias; muốn chốt quay lại trong kho thì người phát triển chuyển alias.

![B5. Cảnh báo sau rollback](hinh/b5-rollback.png)

> **Cách chụp lại:** `/gateway/status` hoặc terminal ngay sau rollback, dòng `warnings` có cảnh báo lệch `@prod`.

### B6. Cổng kiểm soát: bản chưa eval không lên prod được (1 phút)

Terminal Dev: đăng ký thêm một version nhưng **không** eval:

```bash
skillops --config skillops.yaml register --skill skills/v4/phan-loai-van-ban   # → 5 (draft, chưa có tag agent / điểm)
```

Terminal Deploy: thử deploy đúng version đó:

```bash
skillops --project van-thu.yaml deploy --skill phan-loai-van-ban --version 5
echo "mã thoát $?"
```

`deploy` từ chối ngay, không dựng gì: *"skills:/phan-loai-van-ban/5 chưa eval chính thức (thiếu tag agent)..."*, mã
thoát 1; bản v4 vẫn phục vụ.

![B6. Từ chối deploy version chưa eval](hinh/b6-tu-choi.png)

> **Cách chụp lại:** Terminal Deploy sau lệnh `deploy --version 5`: dòng lỗi "chưa eval chính thức" và `mã thoát 1`.

### B7. (Tùy chọn) Cùng skill, project thứ hai, API khác

Một terminal mới (thư mục `trien-khai/`): bật gateway của project `thu-nghiem` ở cổng 8001, để chạy nguyên:

```bash
skillops --project thu-nghiem.yaml gateway
```

Terminal Deploy:

```bash
skillops --project thu-nghiem.yaml deploy --skill phan-loai-van-ban
curl -s -X POST http://localhost:8001/phan-loai-van-ban/v1/invoke -H 'Content-Type: application/json' \
  -d '{"text": "Công văn về việc rà soát hợp đồng lao động thời vụ năm 2027"}'; echo
```

Cùng version 4 trong kho, project `thu-nghiem` đóng gói bằng API gốc (`{"output", "raw", "valid_json",
"skill_version"}`) trên gateway riêng; deploy vào project này không đụng tới `van-thu`.

### Dọn dẹp sau buổi demo

Terminal Deploy: gỡ skill khỏi các project (tắt các tiến trình API):

```bash
skillops --project van-thu.yaml undeploy
skillops --project thu-nghiem.yaml undeploy          # nếu đã chạy B7
```

Rồi `Ctrl+C` ở Terminal Gateway (và terminal gateway của `thu-nghiem` nếu có). Cuối cùng, ở gốc repo:

```bash
docker compose down                                  # thêm -v nếu muốn xóa cả dữ liệu MLflow
```

---

## 4. Góc nhìn quản lý (3 phút)

Ba màn hình, không cần hỏi ai (ứng với slide 26):

| Màn hình | Trả lời câu hỏi | Ảnh |
|---|---|---|
| **Experiments → danh sách run** (lọc theo `params.model`, sắp theo `accuracy`, cột Created by), hoặc **GenAI → Evaluation runs** (biểu đồ điểm theo run) | Ai đang thử gì, bản nào đạt, tiến độ ra sao | A4.2, A10.2 |
| **Compare** bốn run registry, hoặc **Compare của GenAI** (token, từng câu) | Mỗi bản cải thiện bao nhiêu, đổi gì (model, goldset), đánh đổi latency / token | A8.3, A10.4 |
| **Skills → phan-loai-van-ban** | Bản nào đang chạy thật, ai duyệt dựa trên run nào, các bản cũ bị thay khi nào | A8.4 |

Kết hợp với `/gateway/status` của từng project: `@prod` trong kho và bản đang phục vụ phải trùng nhau.

---

## 5. 12 painpoint ứng với màn nào

| # | Painpoint | Thấy ở màn | Bằng chứng trên màn hình |
|---|---|---|---|
| 1 | Mất lịch sử phát triển | A4, A5, A8 | Mỗi lần eval một run; Skills có v1 → v4, mỗi bản một content digest |
| 2 | Không có tiêu chí "đủ tốt" | A3, A4, A8 | Gate trong YAML, `promote.rejected`; compare_metric chặn bản kém hơn |
| 3 | Không tái lập được | A3, A4, A9 | `eval/recipe.json`, `eval_data_digest`, param `model`, tag `agent` |
| 4 | Khó chia sẻ skill | A5 | Reference URI `skills:/phan-loai-van-ban@prod`, digest được kiểm khi tải |
| 5 | Trùng lặp công sức | A1 | Skills là danh mục chung, skill đóng gói theo một chuẩn |
| 6 | Vai trò lẫn lộn | B0, B1 | Hai thư mục, hai file config; bàn giao = tên + version |
| 7 | Khó theo dõi thí nghiệm | A4, A7, mục 4 | Danh sách run, Compare, Traces |
| 8 | Ai được đưa lên prod | A4, B6 | Gate chặn v1; version chưa eval không deploy được |
| 9 | Không có audit trail | A5, A6 | Tag `stage`, `eval_run_id`, status Active / Deprecated, Created by |
| 10 | Không có deploy chung | B0, B1, B7 | `SkillAPI` + gateway + `skillops deploy`, cùng lệnh cho mọi skill |
| 11 | Gián đoạn, rollback chậm | B2, B3, B5 | Client toàn HTTP 200 khi đổi bản; canary; rollback một lệnh |
| 12 | Không biết prod chạy gì | B1, B4 | `/gateway/status`, header `X-Upstream-Version`, digest trùng kho |

---

## 6. Sự cố thường gặp và phương án dự phòng

| Hiện tượng | Nguyên nhân | Xử lý tại chỗ |
|---|---|---|
| Eval chạy rất lâu (vài phút một bản) | Cache chưa có cho bản này (chưa tổng duyệt, hoặc vừa sửa skill / goldset / model) | Nói trước "lần đầu gọi Claude thật"; trong lúc chờ, mở Traces của run trước. Phương án B: mở sẵn các run đã chụp trong tổng duyệt |
| `claude CLI lỗi` / `Gọi claude CLI thất bại sau 3 lần` | Hết hạn đăng nhập, chạm giới hạn quota | `claude` một lần để đăng nhập lại; quota: chờ hoặc chuyển `SKILL_MODEL=claude-cli:haiku` (ghi rõ trên run) |
| v1 không trượt / v4 không đạt 1.0 | Claude trả khác kỳ vọng ở vài câu | Đọc Traces câu đó ngay trên màn hình: đó cũng là nội dung demo. Số liệu chuẩn lấy từ lần tổng duyệt |
| `promote.kept_current` ở v2 | Kho chưa sạch, `@prod` đang là bản cũ tốt hơn | Làm sạch kho (mục 1.3) |
| `deploy` báo smoke test timeout | Request đầu tiên tới API mới gọi Claude thật, chậm | `rollout.request_timeout_s` đã là 120; tổng duyệt để có cache trong `trien-khai/.llm_cache` |
| Gateway `:8000` đã bị chiếm | Gateway của lần trước còn chạy | `skillops --project van-thu.yaml undeploy`, `Ctrl+C` ở terminal gateway cũ; không còn terminal đó thì `lsof -i :8000` rồi `kill <PID>` |
| `status` có cảnh báo heartbeat | Tiến trình API chết (máy ngủ, bị kill) | `deploy --skill ...` lại; xem `trien-khai/logs/<deploy_id>.log` |
| Không thấy tab Traces có dữ liệu | Run eval chạy trước khi bật `trace: true` | Eval lại; trace chỉ có ở run mới |

Thêm: [Xử lý sự cố](../../docs/xu-ly-su-co.md).

---

## 7. Câu hỏi khán giả hay hỏi

**Sao không thêm từ khóa vào bảng cho v4?** Thêm được, và nên làm khi có từ khóa rõ. Nhưng văn bản thật diễn đạt vô
hạn kiểu; v4 cho thấy một thay đổi *chỉ ở hướng dẫn* cũng đo được bằng cùng quy trình, và chỉ eval bằng agent thật mới
thấy được tác dụng.

**Claude trả lời không cố định, điểm có nhảy không?** Có thể lệch một hai câu giữa các lần. Vì vậy: goldset cố định,
mọi lần eval đều ghi lại, gate có biên an toàn, và cache giữ đúng câu trả lời đã chấm. Cần đo độ dao động thì eval lại
không dùng cache và so các run.

**Prod có dùng cache của lúc eval không?** Không. Cache của người deploy nằm ở thư mục project
(`trien-khai/.llm_cache`), chỉ giúp câu hỏi lặp lại trả nhanh. Muốn tắt trên prod thì bỏ `cache_dir` trong
`agent.options` trước khi eval version đó.

**Máy chạy API cần gì?** Đúng runtime của agent đã eval: ở đây là Claude Code CLI đã đăng nhập. Dùng API key thì eval
với `SKILL_MODEL=anthropic:<model>`; project cũng có thể thay model bằng `skills.<tên>.model` (status và `/health` sẽ
ghi rõ model đang chạy).

**Ai được promote?** Hiện ai chạy được `promote` với MLflow là promote được nếu đạt gate. Hướng tiếp theo: phân quyền
register / promote trên MLflow server, đưa `deploy` vào CI/CD (slide 28).

**Lời gọi của người dùng trên prod có lên MLflow không?** Chưa: Traces hiện chỉ có cho lần eval. Bật MLflow Tracing cho
API là bước mở rộng (slide 28).

---

## Phụ lục A. Danh sách ảnh cần chụp

Đã chụp đủ trong buổi tổng duyệt 14/12/2026 (mục 1.4). Chụp lại thì lưu vào `examples/phan-loai-van-ban/hinh/` đúng
tên file. Gợi ý: cửa sổ trình duyệt 1440 × 900; terminal chữ 16pt, nền tối. Ảnh trên MLflow UI phải chụp **đúng lúc**
ghi ở cột cuối: trạng thái Skill Registry và `/gateway/status` đổi theo từng màn.

| File | Màn | Chụp gì | Chụp lúc |
|---|---|---|---|
| `a1-cau-truc-skill.png` | A1 | Editor: cây `skills/v3/...` + `SKILL.md` | Bất kỳ |
| `a2-goldset.png` | A2 | Editor: `data/eval.jsonl` | Bất kỳ |
| `a3-eval-config.png` | A3 | Editor: `skillops.yaml` + `phan_loai_scorers.py` | Bất kỳ |
| `a4-1-terminal-v1.png` | A4 | Terminal: `eval.done`, `promote.rejected`, mã thoát 1 | Sau màn A4 |
| `a4-2-experiment-runs.png` | A4 | Experiment: danh sách run, cột accuracy / model | Cuối tổng duyệt (đủ run) |
| `a4-3-run-overview.png` | A4 | Run `-r1-v1`: Overview | Sau màn A4 |
| `a4-4-results-json.png` | A4 | Run `-r1-v1`: Artifacts `eval/results.json`, câu CNTT sai | Sau màn A4 |
| `a4-5-recipe-json.png` | A4 | Run `-r1-v1`: Artifacts `eval/recipe.json` | Sau màn A4 |
| `a4-6-trace-v1.png` | A4 | Run `-r1-v1`: Traces, span `execute` của câu CNTT | Sau màn A4 |
| `a4-7-registry-v1.png` | A4 | Skills: Version 1 Draft, `stage=rejected` | Sau màn A4 |
| `a5-1-compare-v1-v2.png` | A5 | Compare `-r1-v1` và `-r2-v2` | Sau màn A5 |
| `a5-2-registry-v2-prod.png` | A5 | Skills: Version 2 Active @prod, Metadata | Sau màn A5 |
| `a6-registry-v3.png` | A6 | Skills: v3 @prod, v2 Deprecated | Sau màn A6 |
| `a7-1-results-v3.png` | A7 | Run `-r3-v3`: `results.json`, câu "hợp đồng lao động" | Sau màn A6 |
| `a7-2-trace-v3.png` | A7 | Run `-r3-v3`: Traces câu "hợp đồng lao động" | Sau màn A6 |
| `a8-1-diff-skill-md.png` | A8 | Editor: so sánh SKILL.md v3 và v4 | Bất kỳ |
| `a8-2-trace-v4.png` | A8 | Run `-r4-v4`: Traces câu "hợp đồng lao động", có `read_file` tài liệu | Sau màn A8 |
| `a8-3-compare-v1-v4.png` | A8 | Compare bốn run registry | Sau màn A8 |
| `a8-4-registry-v4.png` | A8 | Skills: Version 4 Active @prod | Sau màn A8 |
| `a9-compare-model.png` | A9 | Compare `-local-v4` sonnet và haiku | Sau A9: eval v4 với `SKILL_MODEL=claude-cli:haiku` (tùy chọn) |
| `b0-project-config.png` | B0 | Editor: `van-thu.yaml` + `classify_api.py` | Bất kỳ |
| `b1-1-terminal-deploy.png` | B1 | Terminal: các bước deploy + JSON | Sau màn B1 |
| `b1-2-gateway-status.png` | B1 | Trình duyệt `/gateway/status` | Sau màn B1 |
| `b1-3-digest.png` | B1 | Skills: Content digest Version 2 | Sau màn B1 |
| `b2-bluegreen.png` | B2 | Terminal: đếm HTTP 200 v2 / v3 | Sau màn B2 |
| `b3-1-canary-status.png` | B3 | Trình duyệt `/gateway/status` giữa lúc canary | **Trong** màn B3 (bấm F5 khi đang chạy) |
| `b3-2-canary-client.png` | B3 | Terminal: đếm v3 Văn phòng / v4 Nhân sự | Sau màn B3 |
| `b4-nghiem-thu.png` | B4 | Terminal: status + header | Sau màn B4 |
| `b5-rollback.png` | B5 | Cảnh báo lệch `@prod` sau rollback | Trong màn B5 |
| `b6-tu-choi.png` | B6 | Terminal: từ chối version chưa eval | Sau màn B6 |
| `a10-1-genai-dataset.png` | A10 | GenAI → Datasets: evaluation dataset | Sau màn A4 |
| `a10-2-genai-evaluation-runs.png` | A10 | GenAI → Evaluation runs: biểu đồ + bảng | Cuối (đủ run) |
| `a10-3-genai-run-detail.png` | A10 | GenAI → run `-r4-v4`: token, điểm từng câu | Sau màn A8 |
| `a10-4-genai-compare.png` | A10 | Compare `-r4-v4` với `-r3-v3`: Overview | Sau màn A8 |
| `a10-5-genai-compare-rows.png` | A10 | Compare: tab Details (từng câu) | Sau màn A8 |
| `a10-6-model-training-runs.png` | A10 | Model training → Runs: Dataset, metric token | Cuối (đủ run) |

Gõ lệnh **từng màn** theo thứ tự ở mục 0 (A1 → A5, B1, A6, B2, A7, A8, B3 → B6, rồi dọn dẹp) và dừng lại chụp sau
mỗi màn, đúng thời điểm ghi ở cột *Chụp lúc*.
