# Kịch bản demo: SkillOps với agent Claude CLI, từ viết skill tới chạy trên prod

[← Ví dụ phân loại văn bản](README.md) · Slide: `SkillOps_phát_triển_và_ship_skill_agent_lên_prod_bằng_MLflow.pdf`

Tài liệu cho **người trình bày** (và đồng nghiệp muốn chạy lại): chuẩn bị máy thế nào, từng màn gõ lệnh gì, nói gì,
**mở màn hình nào trên MLflow UI**, và kiểm tra thế nào là thành công. Mọi kết quả được xem trên giao diện web của
MLflow (Experiments, Traces, Artifacts, Skills) hoặc trên trình duyệt (gateway); terminal chỉ dùng để chạy lệnh.

> **Về hình ảnh.** Các ảnh trong tài liệu nằm ở `hinh/` và được chụp trong buổi **tổng duyệt** (mục 1.4). Mỗi chỗ có
> ảnh đều ghi rõ *chụp màn hình nào, khung nào*; danh sách đầy đủ ở [Phụ lục A](#phụ-lục-a-danh-sách-ảnh-cần-chụp).
> Ảnh chưa chụp sẽ hiện thành liên kết hỏng: chụp xong, đặt đúng tên file là ảnh hiện ra.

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

| Bản | Thay đổi | accuracy (kỳ vọng) | Gate (≥ 0.70) | Kết cục |
|---|---|---|---|---|
| v1 | 3 phòng: Tài chính - Kế toán, Tổ chức - Nhân sự, Văn phòng | 0.47 | trượt | `draft`, `stage=rejected` |
| v2 | + Phòng Kỹ thuật - CNTT, thêm từ khóa | 0.76 | đạt | `@prod`, deploy lần đầu |
| v3 | + chuẩn hóa Unicode, gộp khoảng trắng (văn bản dán từ PDF) | 0.82 | đạt | `@prod`, deploy blue-green |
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

| Màn | Vai | Nội dung | Lệnh | Thời lượng | Painpoint |
|---|---|---|---|---|---|
| A1 | Dev | Skill theo chuẩn, agent Claude dùng skill thế nào | `run_demo.sh a1` | 4' | 4, 5 |
| A2 | Dev | Goldset: xây thế nào | (mở file) | 4' | 2, 3 |
| A3 | Dev | Eval: scorer, gate, trace | (mở file) | 4' | 2, 3 |
| A4 | Dev | v1 trượt gate, xem run trên MLflow UI | `run_demo.sh a2` | 5' | 1, 2, 7 |
| A5 | Dev | v2 lên `@prod`, so sánh run, Skill Registry | `run_demo.sh a3` | 4' | 1, 4, 8, 9 |
| B1 | Deploy | Dựng project, deploy lần đầu, kiểm tra | `run_demo.sh b1` | 5' | 6, 10, 12 |
| A6 | Dev | v3 lên `@prod` | `run_demo.sh a4` | 1' | 1 |
| B2 | Deploy | Blue-green trong lúc có traffic | `run_demo.sh b2` | 2' | 11 |
| A7 | Dev | Phân tích lỗi trên UI: nhóm "không khớp từ khóa" | `run_demo.sh a5` | 3' | 2, 7 |
| A8 | Dev | v4: sửa SKILL.md, đọc Traces, lên `@prod` | `run_demo.sh a6` | 4' | 1, 2, 3 |
| B3 | Deploy | Canary v4 trong lúc có traffic | `run_demo.sh b3` | 3' | 11 |
| B4 | Deploy | Nghiệm thu sau deploy | `run_demo.sh b4` | 3' | 12 |
| B5, B6 | Deploy | Rollback; version chưa eval không deploy được | `run_demo.sh b5`, `b6` | 3' | 8, 11 |
| QL | Quản lý | Ba màn hình cho quản lý | (MLflow UI) | 3' | 7, 9, 12 |

Tùy chọn khi còn giờ: **A9** đổi model haiku (`run_demo.sh a7`, painpoint 3), **B7** cùng skill vào project thứ hai
(`run_demo.sh b7`, painpoint 12).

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
bash examples/phan-loai-van-ban/run_demo.sh chuan-bi
```

`chuan-bi` kiểm lần lượt: Python, `skillops`, `claude -p` gọi được, MLflow, Redis, Skill Registry còn trống, cache
Claude đã có chưa. Đạt khi mã thoát 0 và không có dòng nào bắt đầu bằng "Cần", "Chưa cài", "... chưa chạy" hay báo
lỗi. Hai dòng cuối là thông tin: "Skill Registry: chưa có version nào" là đúng ý (kho sạch); "Cache Claude: ... 0 lời
gọi" nghĩa là chưa tổng duyệt.

![1.1 Kết quả run_demo.sh chuan-bi](hinh/00-chuan-bi.png)

> **Ảnh cần chụp:** terminal sau `run_demo.sh chuan-bi`, đủ các dòng `>>` màu vàng.

### 1.2 Một file config cho người phát triển, một file cho người deploy

| Vai | File | Nội dung chính |
|---|---|---|
| Phát triển | `phat-trien-skill/skillops.yaml` | MLflow, tên skill, **agent** (`claude-cli:sonnet`, cache), **eval** (goldset, scorer, gate, trace) |
| Deploy | `trien-khai/van-thu.yaml` | MLflow, Redis, gateway `:8000`, dải cổng API, **rollout** (blue-green / canary), cách đóng gói API |

Hai file không đọc gì của nhau. Bàn giao giữa hai vai chỉ là **tên skill + version** trong Skill Registry.

### 1.3 Làm sạch kho trước buổi demo

Số version trên màn hình phải chạy từ 1 và `@prod` chưa trỏ đi đâu, nếu không `promote` sẽ so với bản cũ còn sót.

```bash
bash examples/phan-loai-van-ban/run_demo.sh don-dep     # tắt API, gateway nếu còn
docker compose down -v && docker compose up -d          # XÓA toàn bộ dữ liệu MLflow + Redis của stack này
```

> **Cảnh báo:** `down -v` xóa mọi experiment, run, skill trong MLflow của stack. Nếu stack đang có dữ liệu cần giữ,
> dùng một máy khác cho buổi demo.

Cache lời gọi Claude nằm ở `phat-trien-skill/.llm_cache/` và `trien-khai/.llm_cache/` (file trên đĩa), **không bị
xóa** bởi lệnh trên: đó là điều ta muốn ở bước sau.

### 1.4 Tổng duyệt (hôm trước): làm nóng cache và chụp ảnh

```bash
bash examples/phan-loai-van-ban/run_demo.sh tat-ca      # chạy A1 → B6 theo thứ tự rồi dọn dẹp
```

- Lần đầu mỗi bản skill gọi Claude thật: khoảng 17 câu × 3 lượt `claude -p` × vài giây, **4 đến 6 phút mỗi bản**,
  cả buổi tổng duyệt khoảng 30 phút. Cuối mỗi màn script in thời gian chạy.
- Mỗi lời gọi được cache theo nội dung (model, prompt, kết quả tool). `eval --version` sau `eval --skill` cùng nội
  dung nên **không gọi lại Claude**. Buổi demo thật chạy lại đúng các lệnh này sẽ lấy từ cache: mỗi màn vài giây.
- **Chụp ảnh trong lúc tổng duyệt** (theo [Phụ lục A](#phụ-lục-a-danh-sách-ảnh-cần-chụp)): đây là lần duy nhất
  `latency_p50_ms` phản ánh thời gian thật của Claude (lần chạy từ cache gần như 0 ms).
- Ghi lại accuracy thật của từng bản. Claude thường làm đúng như bảng ở mục 0; nếu lệch, dùng số thật cho slide 13 - 15.

Tổng duyệt xong: làm sạch kho lần nữa (mục 1.3) để buổi demo bắt đầu từ version 1; giữ nguyên `.llm_cache/`.

### 1.5 Bố trí màn hình khi trình bày

| Cửa sổ | Mở sẵn |
|---|---|
| Terminal (chữ to) | `cd demo_skill_agent && source .venv/bin/activate` |
| Trình duyệt tab 1 | `http://localhost:5001` → Experiments |
| Trình duyệt tab 2 | `http://localhost:5001` → Skills |
| Trình duyệt tab 3 | `http://localhost:8000/gateway/status` (sẽ có sau màn B1) |
| Editor | `examples/phan-loai-van-ban/phat-trien-skill/` |

---

## 2. Phần A: Luồng phát triển skill

### A1. Skill theo chuẩn SkillOps (4 phút)

**Lời dẫn:** "Skill là một thư mục theo chuẩn Agent Skills. Không phải prompt dán trong chat, không phải zip gửi qua
Telegram. Thư mục đó được eval, được cất vào kho, được deploy nguyên vẹn."

```bash
bash examples/phan-loai-van-ban/run_demo.sh a1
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

> **Ảnh cần chụp:** editor, cây thư mục `skills/v3/phan-loai-van-ban/` bên trái, `SKILL.md` mở bên phải (thấy cả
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
{"text": "Đề nghị xử lý sự   cố phần  mềm kế toán (văn bản dán từ PDF)", "label": "Phòng Kỹ thuật - CNTT", "nhom": "co-tu-khoa"}
{"text": "Công văn về việc rà soát hợp đồng lao động thời vụ năm 2027", "label": "Phòng Tổ chức - Nhân sự", "nhom": "khong-tu-khoa"}
{"text": "Đề nghị đóng dấu và phát hành văn bản của Ban Giám đốc", "label": "Văn phòng", "nhom": "doi-chung"}
```

![A2. Goldset eval.jsonl trong editor](hinh/a2-goldset.png)

> **Ảnh cần chụp:** editor mở `data/eval.jsonl`, thấy đủ 17 dòng và cột `nhom`.

**Cách xây goldset** (áp dụng cho skill khác):

| Nguyên tắc | Trong ví dụ |
|---|---|
| **Mỗi lớp đáp án đều có mặt**, không để một lớp áp đảo | 4 đơn vị, mỗi đơn vị 3 đến 6 câu |
| **Ca bình thường** lấy từ dữ liệu thật (trích yếu văn bản đã xử lý) | 13 câu `co-tu-khoa` |
| **Ca khó / ca biên** có chủ đích: định dạng xấu, diễn đạt khác | câu dán từ PDF thừa khoảng trắng; 3 câu `khong-tu-khoa` (hợp đồng lao động, tài khoản VPN, hóa đơn tiền điện) |
| **Ca đối chứng**: chặn việc sửa một chỗ làm hỏng chỗ khác | 1 câu `doi-chung`: không có từ khóa nào và đúng là Văn phòng; bản "thông minh hơn" không được đẩy nhầm đi nơi khác |
| Thêm **cột mô tả nhóm** (`nhom`, nguồn, độ khó) | `nhom` không dùng để chấm nhưng được giữ trong kết quả, scorer tự viết đọc được |
| **Đáp án do người nghiệp vụ gán**, viết đúng chính tả như đầu ra | `"Phòng Kỹ thuật - CNTT"` đúng như trong bảng định tuyến |
| Lỗi người dùng báo trên prod → **thêm vào goldset**, eval lại mọi bản | 3 câu `khong-tu-khoa` chính là loại văn bản người dùng phàn nàn bị đẩy hết về Văn phòng |
| Goldset đổi thì mọi điểm cũ hết so sánh được: đổi có chủ đích, eval lại bản đang chạy | MLflow ghi `eval_data_digest` cho mỗi run, nhìn là biết hai run có cùng goldset không |
| Nhỏ mà đúng hơn lớn mà sai: bắt đầu 15 đến 50 câu, lớn dần theo lỗi thật | 17 câu |

Định dạng: `.jsonl`, `.json`, `.csv`, `.parquet`; cột đưa cho agent và cột đáp án khai báo trong `skillops.yaml`
(`input_field: text`, `expected_field: label`). Mỗi lần eval, goldset được **lưu kèm run** (mục *Datasets* và
`eval/dataset/`): sau này goldset trên máy có đổi thì vẫn biết bản cũ đã eval trên dữ liệu nào.

### A3. Viết eval: scorer, gate, trace (4 phút)

**Lời dẫn:** "'Đủ tốt' phải là một con số, và con số đó do máy kiểm, không do người duyệt nhớ."

Mở mục `eval:` của `phat-trien-skill/skillops.yaml`:

```yaml
eval:
  dataset: data/eval.jsonl
  input_field: text
  expected_field: label
  scorers:
    - valid_json                                                  # valid_json_rate: câu trả lời là JSON
    - {type: exact_match, output_key: don_vi, name: accuracy}     # accuracy: don_vi đúng đáp án
    - {type: json_schema, schema: assets/output-schema.json}      # schema_valid: đúng schema đi kèm skill
    - {type: custom, target: "phan_loai_scorers:CoLyDo"}          # co_ly_do: có nêu căn cứ, không rơi về mặc định
  gate:
    accuracy: 0.70
    valid_json_rate: 1.0
  compare_metric: accuracy     # bản mới thấp hơn bản đang @prod thì không thay
  log_dataset: true            # lưu goldset vào run
  trace: true                  # mỗi câu một trace: agent đọc gì, chạy gì, trả gì
```

![A3. Mục eval trong skillops.yaml và scorer CoLyDo](hinh/a3-eval-config.png)

> **Ảnh cần chụp:** editor chia đôi: trái `skillops.yaml` (mục `agent:` và `eval:`), phải `phan_loai_scorers.py`.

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

```bash
bash examples/phan-loai-van-ban/run_demo.sh a2
# $ skillops --config skillops.yaml all --skill skills/v1/phan-loai-van-ban
#   register → eval --version 1 → promote 1
```

Terminal: các dòng `WARNING eval.sample.wrong` (mỗi câu sai một dòng, có `text`, `expected`, `output`), rồi
`eval.done accuracy=0.4706 ... gate_passed=False`, `WARNING promote.rejected`, **mã thoát 1**.

![A4.1 Terminal: v1 trượt gate](hinh/a4-1-terminal-v1.png)

> **Ảnh cần chụp:** terminal cuối màn a2: dòng `eval.done` và `promote.rejected`, dòng `>> mã thoát 1`.

**Trên MLflow UI** (tab 1): *Experiments* → `skill-phan-loai-van-ban`. Danh sách run có
`phan-loai-van-ban-r1-v1` (eval version 1 trong kho; `-local-` là eval thư mục trên máy).

![A4.2 Danh sách run trong experiment](hinh/a4-2-experiment-runs.png)

> **Ảnh cần chụp:** trang experiment `skill-phan-loai-van-ban`, danh sách run, bật cột `accuracy`, `model`,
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

> **Ảnh cần chụp:** run `phan-loai-van-ban-r1-v1`, tab Overview, thấy Parameters (đặc biệt `model`,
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

> **Ảnh cần chụp:** tab Artifacts, chọn `eval/results.json`, cuộn tới một câu CNTT bị sai
> (`"expected": "Phòng Kỹ thuật - CNTT"`, `output` là Văn phòng, `"accuracy": 0`).

![A4.5 Run v1: eval/recipe.json](hinh/a4-5-recipe-json.png)

> **Ảnh cần chụp:** tab Artifacts, `eval/recipe.json`, thấy khối `agent` (`model: claude-cli:sonnet`) và `gate`.

Tab **Traces**: 17 trace, mỗi câu một trace. Mở trace của câu *"Báo cáo sự cố mất kết nối mạng tại tòa nhà B"*: cây
span `LangGraph` → `model` (`ClaudeCliChatModel`) → `tools` / `read_file` (đọc `SKILL.md`) → `model` → `execute`
(chạy `phan_loai.py`, kết quả `{"don_vi": "Văn phòng", "ly_do": "không khớp, dùng mặc định"}`) → `model` (trả JSON).
Thấy ngay: **agent làm đúng quy trình, sai là do skill v1 chưa có phòng CNTT**, không phải do Claude.

![A4.6 Run v1: Traces, một câu sai](hinh/a4-6-trace-v1.png)

> **Ảnh cần chụp:** tab Traces, mở một trace câu CNTT, cây span bên trái, span `execute` được chọn để thấy input
> (lệnh `python .../phan_loai.py --text ...`) và output (JSON của script).

**Skills** (tab 2) → `phan-loai-van-ban` → **Version 1**: status **Draft**, Metadata có `stage = rejected`,
`accuracy = 0.4706`, `eval_run_id`. Không có alias: bản này không bao giờ tới tay người deploy.

![A4.7 Skill Registry: version 1 bị từ chối](hinh/a4-7-registry-v1.png)

> **Ảnh cần chụp:** trang Skills → `phan-loai-van-ban`, chọn Version 1, khung Details (Status, Metadata).

### A5. v2: eval trên máy, release, lên `@prod` (4 phút)

**Lời dẫn:** "v2 thêm phòng CNTT. Quy trình chuẩn: eval thư mục trên máy trước, đạt mới cất vào kho, eval lại đúng
bản trong kho, rồi promote."

```bash
bash examples/phan-loai-van-ban/run_demo.sh a3
# $ diff -u skills/v1/.../bang-dinh-tuyen.json skills/v2/.../bang-dinh-tuyen.json
# $ skillops --config skillops.yaml eval --skill skills/v2/phan-loai-van-ban      # run -local-v2
# $ skillops --config skillops.yaml register --skill skills/v2/phan-loai-van-ban  # → version 2 (draft)
# $ skillops --config skillops.yaml eval --version 2                              # tải đúng version 2, kiểm digest
# $ skillops --config skillops.yaml promote --version 2                           # promote.done → @prod = 2
```

| Lệnh | Làm gì | Ghi lên MLflow |
|---|---|---|
| `eval --skill <thư mục>` | Eval bản đang sửa, chưa đăng ký | run `-local-v2`, tag `eval_target=local`, lưu kèm `skill_src/` |
| `register` | Cất cả thư mục thành version mới, **không sửa được nữa** | Skill version 2, `draft`, `stage=candidate`, content digest |
| `eval --version 2` | Tải **đúng** version 2 từ kho (kiểm digest), eval | run `-r2-v2`; tag lên version: điểm, `eval_run_id`, **`agent`** (model, system prompt...) |
| `promote --version 2` | Đạt gate và không kém `@prod` hiện tại → chuyển alias | version 2 `active`, `stage=prod`, alias `@prod` |

**MLflow UI**: Experiments → tick `phan-loai-van-ban-r1-v1` và `phan-loai-van-ban-r2-v2` → **Compare**: accuracy 0.47
→ 0.76, cùng `eval_data_digest` (cùng goldset nên so được).

![A5.1 Compare v1 và v2](hinh/a5-1-compare-v1-v2.png)

> **Ảnh cần chụp:** màn Compare hai run: bảng Parameters (dòng `eval_data_digest` giống nhau, `skill_uri` khác) và
> Metrics (accuracy, co_ly_do).

**Skills** → `phan-loai-van-ban` → **Version 2**: **Active**, alias **@prod**, Metadata: `accuracy`, `valid_json_rate`,
`eval_run_id` (bấm được về run), `agent` (JSON: `model: claude-cli:sonnet`, system prompt, timeout), `stage = prod`;
*Content digest*; *Reference URIs* `skills:/phan-loai-van-ban/2`, `skills:/phan-loai-van-ban@prod`.

![A5.2 Skill Registry: version 2 mang @prod](hinh/a5-2-registry-v2-prod.png)

> **Ảnh cần chụp:** Skills → `phan-loai-van-ban`, Version 2 được chọn: cột Versions bên trái (v1 Draft, v2 Active
> @prod), khung Details bên phải đủ Status, Aliases, Metadata, Content digest.

**Lời dẫn khi chỉ vào tag `agent`:** "Người deploy không cần file config của tôi. Version 2 tự mang theo agent đã qua
gate: prod sẽ chạy đúng Claude Sonnet, đúng system prompt này." Bàn giao: *`phan-loai-van-ban`, version 2*.

> Chuyển sang **Phần B, màn B1** (deploy lần đầu), rồi quay lại A6.

### A6. v3: chuẩn hóa văn bản, lên `@prod` (1 phút)

```bash
bash examples/phan-loai-van-ban/run_demo.sh a4      # eval --skill v3 → release v3: accuracy 0.82, @prod = 3
```

**Skills**: Version 3 **Active @prod**, Version 2 chuyển **Deprecated** (`stage = archived`). Lịch sử còn nguyên:
bản nào, ai đưa lên, dựa trên run nào.

![A6. Skill Registry sau khi v3 lên @prod](hinh/a6-registry-v3.png)

> **Ảnh cần chụp:** Skills → `phan-loai-van-ban`, cột Versions: v3 Active @prod, v2 Deprecated, v1 Draft.

> Chuyển sang **B2** (deploy v3 trong lúc có traffic), rồi quay lại A7.

### A7. Phân tích lỗi trên UI: tìm nhóm câu sai (3 phút)

**Lời dẫn:** "v3 đạt gate nhưng 3 câu vẫn sai. Người dùng phàn nàn: văn bản viết kiểu khác là bị đẩy hết về Văn
phòng. Tìm nguyên nhân trên UI, không đoán."

```bash
bash examples/phan-loai-van-ban/run_demo.sh a5      # in các bước cần làm trên UI, gọi thử câu khó qua gateway
```

1. **Skills** → Version 3 → Metadata `eval_run_id` → bấm sang run `phan-loai-van-ban-r3-v3`.
2. **Artifacts** → `eval/results.json`: ba câu `accuracy: 0` đều có `ly_do: "không khớp, dùng mặc định"`: script
   không thấy từ khóa nào. Đó là nhóm `khong-tu-khoa` trong goldset.
3. **Traces** → trace câu *"Công văn về việc rà soát hợp đồng lao động..."*: agent làm đúng quy trình v3, script trả
   Văn phòng, agent trả nguyên. Thêm từ khóa thì chạy theo mãi không hết; cần agent **hiểu chức năng** các đơn vị.

![A7.1 results.json của v3: ba câu sai](hinh/a7-1-results-v3.png)

> **Ảnh cần chụp:** run `-r3-v3`, Artifacts → `eval/results.json`, cuộn tới câu "hợp đồng lao động" (`accuracy: 0`,
> `ly_do` "không khớp, dùng mặc định").

![A7.2 Trace của v3 cho câu không khớp từ khóa](hinh/a7-2-trace-v3.png)

> **Ảnh cần chụp:** run `-r3-v3`, Traces → trace câu "hợp đồng lao động", span `execute` chọn sẵn (output của script).

### A8. v4: chỉ sửa SKILL.md, đọc Traces, lên `@prod` (4 phút)

**Lời dẫn:** "v4 không đụng một dòng code. Tôi chỉ sửa hướng dẫn cho agent: khi script không khớp, đọc tài liệu chức
năng các đơn vị rồi tự quyết. Thay đổi này chỉ có ý nghĩa với agent thật, và chỉ eval mới cho biết nó tốt hay hỏng."

```bash
bash examples/phan-loai-van-ban/run_demo.sh a6
# $ diff -u skills/v3/.../SKILL.md skills/v4/.../SKILL.md
# $ skillops --config skillops.yaml eval --skill skills/v4/phan-loai-van-ban
# register → eval --version 4 → promote 4: accuracy 1.0 > 0.82 → @prod = 4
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

> **Ảnh cần chụp:** editor ở chế độ so sánh `skills/v3/.../SKILL.md` với `skills/v4/.../SKILL.md` (VS Code: chọn hai
> file → *Compare Selected*).

**Traces** của run `phan-loai-van-ban-r4-v4`, câu "hợp đồng lao động": thêm một nhánh so với v3: sau `execute` (script
trả "không khớp"), agent gọi `read_file` `references/huong-dan-dinh-tuyen.md`, rồi trả
`{"don_vi": "Phòng Tổ chức - Nhân sự", "ly_do": "suy luận: ..."}`. Câu đối chứng (đóng dấu, phát hành văn bản) vẫn
là Văn phòng: bản mới không làm hỏng chỗ cũ.

![A8.2 Trace v4: agent đọc tài liệu và suy luận](hinh/a8-2-trace-v4.png)

> **Ảnh cần chụp:** run `-r4-v4`, Traces → trace câu "hợp đồng lao động", cây span có thêm `read_file` sau `execute`,
> span `model` cuối được chọn để thấy câu trả lời "suy luận: ...".

**Experiments** → tick bốn run `-r1-v1` … `-r4-v4` → **Compare** (hoặc chế độ biểu đồ của danh sách run):
accuracy **0.47 → 0.76 → 0.82 → 1.0**, `co_ly_do` tăng theo, `valid_json_rate` luôn 1.0, và `latency_p50_ms` của v4
cao hơn (thêm một lượt đọc tài liệu): đánh đổi được ghi lại bằng số.

![A8.3 So sánh bốn bản](hinh/a8-3-compare-v1-v4.png)

> **Ảnh cần chụp:** Compare 4 run registry: biểu đồ cột accuracy và latency_p50_ms, bảng Parameters cùng
> `eval_data_digest`.

**Skills**: Version 4 **Active @prod**, Version 3 **Deprecated**.

![A8.4 Skill Registry: version 4 mang @prod](hinh/a8-4-registry-v4.png)

> **Ảnh cần chụp:** Skills → `phan-loai-van-ban`, Version 4 chọn sẵn: Metadata (`accuracy 1.0`, `agent`, `stage prod`),
> Content digest.

> Chuyển sang **B3** (canary v4).

### A9. (Tùy chọn) Cùng skill, khác model: tái lập được kết quả (2 phút)

```bash
bash examples/phan-loai-van-ban/run_demo.sh a7      # SKILL_MODEL=claude-cli:haiku, eval --skill v4
```

Compare run v4 (sonnet) với v4 (haiku): Parameters khác đúng một dòng `model`; accuracy và latency khác. Vì model là
một phần của kết quả, `eval --version` ghi model lên version, và prod chạy đúng model đó.

![A9. Sonnet và Haiku trên cùng skill v4](hinh/a9-compare-model.png)

> **Ảnh cần chụp:** Compare hai run `-local-v4`: Parameters (dòng `model` khác nhau), Metrics.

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

> **Ảnh cần chụp:** editor chia đôi: `trien-khai/van-thu.yaml` và `trien-khai/classify_api.py`.

### B1. Deploy lần đầu và kiểm tra (5 phút)

**Lời dẫn:** "Người deploy nhận đúng một câu: *phan-loai-van-ban, version 2*. Không zip, không config."

```bash
bash examples/phan-loai-van-ban/run_demo.sh b1
# $ skillops --project van-thu.yaml gateway &            # một lần cho project
# $ skillops --project van-thu.yaml deploy --skill phan-loai-van-ban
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

> **Ảnh cần chụp:** terminal màn b1: các dòng `deploy.launch`, `deploy.health.ok`, `deploy.smoke.ok`, `deploy.switch`,
> `deploy.done` và JSON `"ok": true`.

**Kiểm tra deploy đã thành công** (làm đủ, theo thứ tự):

| # | Kiểm | Ở đâu | Đạt khi |
|---|---|---|---|
| 1 | Mã thoát và JSON của `deploy` | Terminal | Mã 0, `"ok": true`, `version` đúng bản bàn giao |
| 2 | Gateway sống, skill đã vào project | Trình duyệt `http://localhost:8000/gateway/health` | `"ok": true`, `skills` có `phan-loai-van-ban`, `stable.version` = 2 |
| 3 | Trạng thái chi tiết | Trình duyệt `http://localhost:8000/gateway/status` (hoặc `skillops --project van-thu.yaml status`) | `prod_version` = `routing.stable.version`; `deployments[].status = live`, `process_running: true`, `last_heartbeat` có giá trị, `health.ok: true`; **`warnings: []`** |
| 4 | Client gọi được, đúng bản | `curl -i` qua gateway (script in sẵn) | HTTP 200; header `X-Upstream-Version: 2`, `X-Upstream-Deployment: v2-...`; body có `don_vi`, `skill_version: 2` |
| 5 | Đúng bản đã eval | So `health.digest` trong `/gateway/status` với **Content digest** của Version 2 trên Skills | 12 ký tự đầu trùng nhau |
| 6 | Log của tiến trình API | `trien-khai/logs/<deploy_id>.log` | Có `service.reload` (đã nạp version 2) và các request, không có ERROR |

![B1.2 /gateway/status trên trình duyệt](hinh/b1-2-gateway-status.png)

> **Ảnh cần chụp:** trình duyệt mở `http://localhost:8000/gateway/status` (bật chế độ xem JSON đẹp của trình duyệt),
> thấy `prod_version`, `routing.stable`, `deployments[0].health`, `warnings: []`.

![B1.3 Content digest trên Skill Registry](hinh/b1-3-digest.png)

> **Ảnh cần chụp:** Skills → Version 2, khung Content digest (để đặt cạnh ảnh B1.2 khi trình bày mục 5).

### B2. Blue-green trong lúc có traffic (2 phút)

Sau màn A6 (`@prod` = 3):

```bash
bash examples/phan-loai-van-ban/run_demo.sh b2
```

Script bật một client giả gọi liên tục qua gateway, chạy `deploy`, rồi in thống kê client nhận được:

```
>> client nhận được trong lúc chuyển bản (số lần | mã | version | đơn vị):
     14 HTTP 200 v2 Phòng Kỹ thuật - CNTT
     21 HTTP 200 v3 Phòng Kỹ thuật - CNTT
```

**Đạt khi:** chỉ có `HTTP 200` (không có 5xx, không có `LỖI`), version chuyển 2 → 3. Bản v2 bị rút khỏi routing, chờ
request đang chạy xong (drain) rồi mới tắt.

![B2. Client không lỗi khi chuyển v2 → v3](hinh/b2-bluegreen.png)

> **Ảnh cần chụp:** terminal cuối màn b2: bảng đếm `HTTP 200 v2 / v3` và dòng `X-Upstream-Version: 3`.

### B3. Canary v4 trong lúc có traffic (3 phút)

Sau màn A8 (`@prod` = 4). Client giả lần này gọi **câu khó** ("hợp đồng lao động"), nên câu trả lời đổi theo bản:

```bash
bash examples/phan-loai-van-ban/run_demo.sh b3      # deploy --strategy canary: 10% → 50% → 100%
```

```
>> client nhận được trong lúc chuyển bản (số lần | mã | version | đơn vị):
     19 HTTP 200 v3 Văn phòng
     23 HTTP 200 v4 Phòng Tổ chức - Nhân sự
```

Trong lúc chạy, mở `/gateway/status`: `routing.canary` có v4, `canary_weight` tăng dần, `rollout.phase = canary`. Lỗi
của bản mới vượt `max_error_rate` thì skillops tự rút traffic về v3 và tắt v4 (`deploy.failed`, mã thoát 1).

![B3.1 Canary đang chạy](hinh/b3-1-canary-status.png)

> **Ảnh cần chụp:** trình duyệt `/gateway/status` giữa lúc canary: `routing.stable` v3, `routing.canary` v4,
> `canary_weight` 10 hoặc 50, `rollout.phase: canary`.

![B3.2 Kết quả client trong lúc canary](hinh/b3-2-canary-client.png)

> **Ảnh cần chụp:** terminal cuối màn b3: bảng đếm v3 Văn phòng / v4 Phòng Tổ chức - Nhân sự.

### B4. Nghiệm thu sau deploy (3 phút)

```bash
bash examples/phan-loai-van-ban/run_demo.sh b4      # status + gọi thử câu dễ và câu khó
```

Đi lại bảng kiểm tra ở B1 với version 4, cộng thêm: câu khó trả `"ly_do": "suy luận: ..."` (đúng hành vi của v4), và
**version mang `@prod` trên Skills = `X-Upstream-Version`**: bản có điểm tốt nhất chính là bản đang phục vụ.

![B4. Nghiệm thu: status và header](hinh/b4-nghiem-thu.png)

> **Ảnh cần chụp:** terminal màn b4: JSON `status` (`prod_version: 4`, `warnings: []`) và hai lần gọi có
> `X-Upstream-Version: 4`.

### B5. Diễn tập rollback (2 phút)

```bash
bash examples/phan-loai-van-ban/run_demo.sh b5
# $ skillops --project van-thu.yaml rollback --skill phan-loai-van-ban   # dựng lại v3 theo đúng các bước deploy
# $ skillops --project van-thu.yaml status --skill phan-loai-van-ban
# $ skillops --project van-thu.yaml deploy --skill phan-loai-van-ban     # quay về @prod (v4)
```

Sau `rollback`, `status` có cảnh báo **"@prod là v4 nhưng đang phục vụ v3"**: hệ thống không để lệch âm thầm. Rollback
không đổi alias; muốn chốt quay lại trong kho thì người phát triển chuyển alias.

![B5. Cảnh báo sau rollback](hinh/b5-rollback.png)

> **Ảnh cần chụp:** `/gateway/status` hoặc terminal ngay sau rollback, dòng `warnings` có cảnh báo lệch `@prod`.

### B6. Cổng kiểm soát: bản chưa eval không lên prod được (1 phút)

```bash
bash examples/phan-loai-van-ban/run_demo.sh b6
# register thêm version 5 (draft, KHÔNG eval) rồi thử: deploy --skill phan-loai-van-ban --version 5
```

`deploy` từ chối ngay, không dựng gì: *"skills:/phan-loai-van-ban/5 chưa eval chính thức (thiếu tag agent)..."*, mã
thoát 1; bản v4 vẫn phục vụ.

![B6. Từ chối deploy version chưa eval](hinh/b6-tu-choi.png)

> **Ảnh cần chụp:** terminal màn b6: dòng lỗi "chưa eval chính thức" và `>> mã thoát 1`.

### B7. (Tùy chọn) Cùng skill, project thứ hai, API khác

```bash
bash examples/phan-loai-van-ban/run_demo.sh b7      # thu-nghiem.yaml: gateway :8001, API gốc POST /v1/invoke
```

Cùng version 4 trong kho, project `thu-nghiem` đóng gói bằng API gốc (`{"output", "raw", "valid_json",
"skill_version"}`) trên gateway riêng; deploy vào project này không đụng tới `van-thu`.

### Dọn dẹp sau buổi demo

```bash
bash examples/phan-loai-van-ban/run_demo.sh don-dep     # undeploy, tắt gateway
docker compose down                                     # thêm -v nếu muốn xóa cả dữ liệu MLflow
```

---

## 4. Góc nhìn quản lý (3 phút)

Ba màn hình, không cần hỏi ai (ứng với slide 15):

| Màn hình | Trả lời câu hỏi | Ảnh |
|---|---|---|
| **Experiments → danh sách run** (lọc theo `params.model`, sắp theo `accuracy`, cột Created by) | Ai đang thử gì, bản nào đạt, tiến độ ra sao | A4.2 |
| **Compare** bốn run registry | Mỗi bản cải thiện bao nhiêu, đổi gì (model, goldset), đánh đổi latency | A8.3 |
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
| Gateway `:8000` đã bị chiếm | Gateway của lần trước còn chạy | `run_demo.sh don-dep`, hoặc tắt tiến trình đang giữ cổng |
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
register / promote trên MLflow server, đưa `deploy` vào CI/CD (slide 17).

**Lời gọi của người dùng trên prod có lên MLflow không?** Chưa: Traces hiện chỉ có cho lần eval. Bật MLflow Tracing cho
API là bước mở rộng (slide 17).

---

## Phụ lục A. Danh sách ảnh cần chụp

Chụp trong buổi tổng duyệt (mục 1.4), lưu vào `examples/phan-loai-van-ban/hinh/` đúng tên file. Gợi ý: cửa sổ trình
duyệt 1440 × 900, zoom 90%; terminal chữ 16pt, nền tối.

| File | Màn | Chụp gì | Chụp lúc |
|---|---|---|---|
| `00-chuan-bi.png` | 1.1 | Terminal `run_demo.sh chuan-bi` | Trước `tat-ca` |
| `a1-cau-truc-skill.png` | A1 | Editor: cây `skills/v3/...` + `SKILL.md` | Bất kỳ |
| `a2-goldset.png` | A2 | Editor: `data/eval.jsonl` | Bất kỳ |
| `a3-eval-config.png` | A3 | Editor: `skillops.yaml` + `phan_loai_scorers.py` | Bất kỳ |
| `a4-1-terminal-v1.png` | A4 | Terminal: `eval.done`, `promote.rejected`, mã thoát 1 | Sau màn a2 |
| `a4-2-experiment-runs.png` | A4 | Experiment: danh sách run, cột accuracy / model | Cuối tổng duyệt (đủ run) |
| `a4-3-run-overview.png` | A4 | Run `-r1-v1`: Overview | Sau màn a2 |
| `a4-4-results-json.png` | A4 | Run `-r1-v1`: Artifacts `eval/results.json`, câu CNTT sai | Sau màn a2 |
| `a4-5-recipe-json.png` | A4 | Run `-r1-v1`: Artifacts `eval/recipe.json` | Sau màn a2 |
| `a4-6-trace-v1.png` | A4 | Run `-r1-v1`: Traces, span `execute` của câu CNTT | Sau màn a2 |
| `a4-7-registry-v1.png` | A4 | Skills: Version 1 Draft, `stage=rejected` | Sau màn a2 |
| `a5-1-compare-v1-v2.png` | A5 | Compare `-r1-v1` và `-r2-v2` | Sau màn a3 |
| `a5-2-registry-v2-prod.png` | A5 | Skills: Version 2 Active @prod, Metadata | Sau màn a3 |
| `a6-registry-v3.png` | A6 | Skills: v3 @prod, v2 Deprecated | Sau màn a4 |
| `a7-1-results-v3.png` | A7 | Run `-r3-v3`: `results.json`, câu "hợp đồng lao động" | Sau màn a4 |
| `a7-2-trace-v3.png` | A7 | Run `-r3-v3`: Traces câu "hợp đồng lao động" | Sau màn a4 |
| `a8-1-diff-skill-md.png` | A8 | Editor: so sánh SKILL.md v3 và v4 | Bất kỳ |
| `a8-2-trace-v4.png` | A8 | Run `-r4-v4`: Traces câu "hợp đồng lao động", có `read_file` tài liệu | Sau màn a6 |
| `a8-3-compare-v1-v4.png` | A8 | Compare bốn run registry | Sau màn a6 |
| `a8-4-registry-v4.png` | A8 | Skills: Version 4 Active @prod | Sau màn a6 |
| `a9-compare-model.png` | A9 | Compare `-local-v4` sonnet và haiku | Sau `run_demo.sh a7` (tùy chọn) |
| `b0-project-config.png` | B0 | Editor: `van-thu.yaml` + `classify_api.py` | Bất kỳ |
| `b1-1-terminal-deploy.png` | B1 | Terminal: các bước deploy + JSON | Sau màn b1 |
| `b1-2-gateway-status.png` | B1 | Trình duyệt `/gateway/status` | Sau màn b1 |
| `b1-3-digest.png` | B1 | Skills: Content digest Version 2 | Sau màn b1 |
| `b2-bluegreen.png` | B2 | Terminal: đếm HTTP 200 v2 / v3 | Sau màn b2 |
| `b3-1-canary-status.png` | B3 | Trình duyệt `/gateway/status` giữa lúc canary | **Trong** màn b3 (bấm F5 khi đang chạy) |
| `b3-2-canary-client.png` | B3 | Terminal: đếm v3 Văn phòng / v4 Nhân sự | Sau màn b3 |
| `b4-nghiem-thu.png` | B4 | Terminal: status + header | Sau màn b4 |
| `b5-rollback.png` | B5 | Cảnh báo lệch `@prod` sau rollback | Trong màn b5 |
| `b6-tu-choi.png` | B6 | Terminal: từ chối version chưa eval | Sau màn b6 |

`tat-ca` chạy liền một mạch; để có thời gian chụp, chạy **từng màn** theo thứ tự ở mục 0 thay vì `tat-ca`
(`chuan-bi`, `a1`, `a2`, `a3`, `b1`, `a4`, `b2`, `a5`, `a6`, `b3`, `b4`, `b5`, `b6`, rồi `don-dep`).
