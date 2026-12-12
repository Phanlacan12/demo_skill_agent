# Luồng phát triển skill

[← README](../README.md)

Dành cho **người viết skill** (BA, dev): sửa skill, goldset, cách chấm và API cho tới khi đạt, rồi bàn giao
một **version** đã chấm cho người deploy.

| | |
|---|---|
| Cần cài | `pip install -e ".[api]"` ([Cài đặt](../README.md#cài-đặt)) |
| Cần chạy | MLflow server ([Chạy thử ví dụ](../README.md#chạy-thử-ví-dụ)); **không** cần Redis |
| Config | `skillops.yaml` của skill ([mục 9](#9-file-config-của-skill-skillopsyaml)) |
| Đầu ra | Version `n` trong Skill Registry, đã có điểm trên tag |
| Ảnh hưởng người dùng | Không: version mới chỉ ở trạng thái `draft`, chưa API nào phục vụ nó |

Chưa quen MLflow (experiment, run, version, alias)? Đọc [MLflow là gì](mlflow.md) trước.

**Nguyên tắc: mọi lần chạy thử skill đều được ghi lên MLflow.** Muốn thử thì chấm bằng `eval`, không có lệnh
chạy thử nào mà không ghi lại.

```mermaid
flowchart LR
    A1["Sửa skill, goldset,<br/>scorer, API"] --> A2["eval --skill<br/>chấm thư mục trên máy"]
    A2 -->|"chưa đạt"| A1
    A2 -->|"đạt"| A3["register<br/>→ version n (draft)"]
    A3 --> A4["eval --version n<br/>điểm chính thức"]
    A4 --> A5["bàn giao version n"]
```

**Mục lục:** [1. Một skill gồm những gì](#1-một-skill-gồm-những-gì) · [2. Vòng lặp phát triển](#2-vòng-lặp-phát-triển) · [3. Chấm điểm](#3-chấm-điểm) · [4. Những gì được ghi lên MLflow](#4-những-gì-được-ghi-lên-mlflow) · [5. Viết API cho skill](#5-viết-api-cho-skill) · [6. Python API](#6-python-api) · [7. Dùng model thật](#7-dùng-model-thật) · [8. Bàn giao cho người deploy](#8-bàn-giao-cho-người-deploy) · [9. File config của skill](#9-file-config-của-skill-skillopsyaml)

---

## 1. Một skill gồm những gì

Skill theo chuẩn **Agent Skills** (deepagents hỗ trợ): thư mục có `SKILL.md` ở gốc và các thư mục phụ trợ.

```
examples/phan-loai-van-ban/skills/v3/phan-loai-van-ban/
├── SKILL.md                     # bắt buộc: frontmatter (name, description, metadata.version) + hướng dẫn
├── scripts/                     # bắt buộc: code agent chạy bằng tool execute
│   ├── phan_loai.py             #   --text "..." → in một dòng JSON
│   └── chuan_hoa.py
├── references/huong-dan-dinh-tuyen.md   # tài liệu agent đọc khi cần
└── assets/                      # dữ liệu dùng lúc chạy
    ├── bang-dinh-tuyen.json
    └── output-schema.json       # JSON Schema của kết quả (scorer json_schema dùng file này)
```

Frontmatter: `name` (tên skill, chữ thường và gạch nối), `description` (skill làm gì, khi nào dùng),
`metadata.version` (ghi vào param/tag `skill_version`). Tên trong `SKILL.md` khác `skill.name` của config thì
skillops cảnh báo `skill.name.mismatch` và dùng `skill.name`.

**Agent dùng skill**: agent ban đầu chỉ thấy `name` + `description`, khi cần thì đọc `SKILL.md`, rồi gọi tool
`execute` chạy script mà SKILL.md chỉ định.

**Script chạy an toàn đến đâu** (`SkillScriptBackend` trong `skillops/agent.py`): tool `execute` chỉ chạy được
`python /skills/<skill>/scripts/<file>.py [tham số]`. Lệnh được tách bằng `shlex` và chạy thẳng, **không qua
shell** (`;`, `|`, `$( )` chỉ là chữ). Mọi lệnh khác bị từ chối. Script chạy với môi trường gần như rỗng (không
thấy biến của `.env`), có timeout (`agent.script_timeout_s`, mặc định 30 giây). Dù vậy script vẫn là code chạy trên
máy chủ: **ai đăng ký được skill vào kho thì coi như có quyền deploy code**.

Ba bản skill của ví dụ:

| Bản | Thay đổi | Điểm trên goldset 13 câu |
|---|---|---|
| `skills/v1` | 3 phòng: Tài chính - Kế toán, Tổ chức - Nhân sự, Văn phòng | 0.54 (trượt gate) |
| `skills/v2` | Thêm Phòng Kỹ thuật - CNTT và một số từ khóa | 0.92 (đạt) |
| `skills/v3` | `chuan_hoa.py` chuẩn hóa Unicode và gộp khoảng trắng | 1.0 (đạt) |

## 2. Vòng lặp phát triển

Chạy trong thư mục chứa `skillops.yaml` (hoặc đặt `SKILLOPS_CONFIG`):

```bash
cd examples/phan-loai-van-ban
export SKILLOPS_CONFIG=skillops.yaml
```

**1. Tạo bản mới** từ bản gần nhất:

```bash
cp -r skills/v3 skills/v4
```

**2. Sửa skill và goldset.** Tùy thay đổi mà sửa file tương ứng trong `skills/v4/phan-loai-van-ban/`:

| Muốn | Sửa |
|---|---|
| Thêm phòng, thêm / bớt từ khóa, đổi phòng mặc định | `assets/bang-dinh-tuyen.json` |
| Đổi cách xử lý (chuẩn hóa, chọn khi khớp nhiều phòng...) | `scripts/*.py` |
| Đổi quy trình, cách xử lý lỗi, định dạng đầu ra | `SKILL.md`, `assets/output-schema.json` |
| Thêm trường hợp cần chấm | `data/eval.jsonl` (goldset, dùng chung cho mọi bản) |
| Đổi cách chấm, ngưỡng | mục `eval:` trong `skillops.yaml` ([Chấm điểm](#3-chấm-điểm)) |
| Đổi model, system prompt | mục `agent:` ([Dùng model thật](#7-dùng-model-thật)) |

**3. Chấm thư mục trên máy** (chưa đăng ký gì vào kho):

```bash
skillops eval --skill skills/v4/phan-loai-van-ban     # in run_id; log có metric và gate_passed
```

Run có tag `eval_target=local` và bản sao thư mục skill (`skill_src/`). Mẫu chưa đạt được log
`WARNING eval.sample.wrong` kèm câu, đáp án và câu trả lời. Chưa đạt gate thì quay lại bước 2.

**4. Đăng ký và chấm chính thức** khi đã đạt:

```bash
V=$(skillops register --skill skills/v4/phan-loai-van-ban)   # version mới, status draft, stage=candidate
skillops eval --version "$V"                                 # tải đúng version đó về, chấm, gắn điểm lên tag
```

Điểm chính thức là điểm của **bản trong kho** (đã kiểm digest), không phải thư mục trên máy. `promote` chỉ tin
điểm này.

**5. Bàn giao** version `$V` cho người deploy ([Bàn giao cho người deploy](#8-bàn-giao-cho-người-deploy)). Nếu chính bạn được phép
promote thì `skillops all --skill ...` làm cả bước 4 và promote.

## 3. Chấm điểm

### Goldset

Mỗi dòng một mẫu; cột `eval.input_field` đưa cho agent, cột `eval.expected_field` là đáp án (cả dòng được giữ
trong `case.row` để scorer tự viết dùng thêm cột khác):

```json
{"text": "Báo cáo sự cố phần mềm eOffice không gửi được văn bản", "label": "Phòng Kỹ thuật - CNTT"}
```

Đọc được `.jsonl`, `.json` (mảng object), `.csv`, `.parquet`. Thiếu cột input, thiếu cột đáp án (khi đã khai báo
`expected_field`), file rỗng hoặc đuôi lạ đều báo lỗi. Mẫu không có đáp án vẫn được các scorer không cần đáp án
chấm (`valid_json`, `json_schema`, scorer tự viết). Vài câu đầu của goldset còn được `deploy` dùng làm smoke
test ([Deploy skill vào project](ship-len-prod.md#5-deploy-skill-vào-project-blue-green-canary)).

### Scorer

Metric của run = trung bình điểm các mẫu (bỏ mẫu không chấm được), tên metric là `name` của scorer.
`latency_p50_ms` luôn có.

| Loại | Spec trong YAML | Metric mặc định |
|---|---|---|
| `valid_json` | `valid_json` | `valid_json_rate` |
| `exact_match` | `{type: exact_match, output_key: don_vi, normalize: false}` | `accuracy` |
| `contains` | `{type: contains, output_key: ...}`: đáp án nằm trong câu trả lời | `contains` |
| `json_schema` | `{type: json_schema, schema: assets/output-schema.json}`: đường dẫn tính theo thư mục skill, hoặc schema inline | `schema_valid` |
| `custom` | `{type: custom, target: "module:Lop", args: {...}, name: ...}`: lớp kế thừa `Scorer` | `Lop.name` |
| `callable` | `{type: callable, target: "module:ham"}`: `ham(output, expected, case)` | tên hàm |
| `mlflow` | `{type: mlflow, scorer: Correctness, args: {...}, output_key: ...}` hoặc `target:` tới hàm `@scorer` | tên scorer |

`output_key`: chấm `output[output_key]` thay cho cả câu trả lời. Mọi loại đều nhận `name` để đặt tên metric.
`target` dạng `module:attr`; module nằm cạnh file YAML import được luôn.

Scorer tự viết (rút gọn từ `examples/phan-loai-van-ban/phan_loai_scorers.py`):

```python
from skillops.evaluation import Score, Scorer

class CoLyDo(Scorer):
    """1 nếu agent nêu được từ khóa đã khớp (không rơi vào đơn vị mặc định)."""

    name = "co_ly_do"

    def score(self, result, case):
        """result: AgentResult (text, output, valid_json, ...); case: EvalCase (inputs, expected, row)."""
        if result.output is None:
            return Score(0.0, "không phải JSON")
        return Score(1.0) if result.output.get("ly_do") else Score(0.0, "thiếu lý do")
```

`score` trả số trong [0, 1], `bool`, `Score(value, rationale)`, `"yes"`/`"no"`, `Feedback` của MLflow, hoặc
`None` (không chấm mẫu này). `setup(skill_dir)` được gọi một lần trước khi chấm một thư mục skill. Thêm type mới
dùng được trong YAML: `ScorerFactory().register("ten_type", LopScorer)`. Trong Python, `EvalConfig.scorers` nhận
luôn instance `Scorer`, hàm Python hoặc scorer của `mlflow.genai.scorers`.

Scorer của MLflow (LLM judge như `Correctness`, `Guidelines`) được gọi trực tiếp với
`inputs={"request": <input>}`, `outputs=<câu trả lời>`, `expectations={"expected_response": <đáp án>}`, không
cần trace; judge cần model và API key theo tài liệu MLflow.

Một scorer lỗi ở một mẫu (lỗi Python thông thường) chỉ làm mẫu đó không có điểm, kèm cảnh báo
`eval.scorer.failed` và lý do trong cột `<name>_rationale`; các scorer khác vẫn chấm.

### Gate và compare_metric

`gate`: metric nào cần đạt ngưỡng nào. Thiếu metric cũng tính là không đạt. Gate rỗng thì chỉ cần version đã
được chấm. `compare_metric`: khi đã có bản mang alias, bản mới **thấp hơn** theo metric này thì bị giữ lại
(bằng hoặc cao hơn thì thay). Bỏ trống thì đạt gate là thay. Người phát triển đặt gate trong YAML; `promote`
(luồng B) áp đúng gate đó.

## 4. Những gì được ghi lên MLflow

Mỗi lần chấm (`eval --skill`, `eval --version`, `all`) là **một run** trong experiment của config, tag
`eval_target = local | registry`. Run ghi đủ để trả lời "đã chấm bản nào, trên dữ liệu nào, chấm thế nào, và
API phục vụ nó ra sao", kể cả khi config hay code đổi sau đó.

**Params**

| Nhóm | Param |
|---|---|
| Skill | `skill_name`, `skill_version`, `skill_uri` (`local:<thư mục>` hoặc `skills:/<tên>/<n>`), `skill_dir` / `skill_registry_version`, `skill_digest` |
| Goldset | `eval_data`, `eval_data_digest` (sha256), `eval_size`, `eval_input_field`, `eval_expected_field` |
| Cách chấm | `model`, `agent_output`, `scorers`, `gate`, `compare_metric` |
| API | `api_class`, `api_invoke_path` |

**Metrics**: mỗi scorer một metric (tên = `name`), cộng `latency_p50_ms`.

**Artifacts**

| Đường dẫn | Nội dung |
|---|---|
| `eval/results.json` | Bảng từng mẫu: `inputs`, `expected`, `output`, `valid_json`, `latency_ms`, điểm từng scorer, `<scorer>_rationale` |
| `eval/recipe.json` | **Công thức chấm**: goldset (đường dẫn, digest, cột), agent (model, system prompt, timeout, output), từng scorer (lớp, tham số, file nguồn), spec scorer gốc trong YAML, gate, compare_metric |
| `eval/scorers/*.py` | Mã nguồn scorer tự viết (`custom`, `callable`); scorer có sẵn của skillops / MLflow không cần lưu |
| `eval/dataset/<file>` | Bản sao goldset; run cũng có mục **Datasets** (`mlflow.log_input`, context `eval`). Tắt: `eval.log_dataset: false` |
| `api/spec.json` | **Cách dựng API**: lớp API, lớp base, title, `invoke_path`, route base, danh sách route |
| `api/openapi.json` | OpenAPI đầy đủ của app: schema request / response của từng route |
| `api/src/*.py` | Mã nguồn lớp API tùy biến (`api.class`) |
| `logs/eval.log` | Log của lần chấm (đã gắn `run_id`, `skill_uri`) |
| `skill_src/` | Chỉ với eval local (`log_source: true`): nội dung thư mục skill lúc chấm |

Mô tả API được dựng bằng cách lắp app (không chạy server, không tải skill). Thiếu extra `[api]` hoặc
`api.class` lỗi thì run vẫn được ghi, chỉ thiếu phần `api/` (cảnh báo `eval.api_spec.skipped`).

**Tag trên skill version**: `register` gắn `skill_version`, `source_dir`, `stage=candidate`, `api_class`;
`eval --version` gắn mọi metric (làm tròn 4 chữ số) và `eval_run_id` (trỏ về run ở trên); `promote` gắn `stage`.

Xem các run trên giao diện web hoặc truy vấn bằng Python: [MLflow là gì, mục 7 và 8](mlflow.md#7-xem-trên-giao-diện-web).

## 5. Viết API cho skill

Người phát triển quyết định **API trả lời người dùng thế nào**; người deploy chỉ chạy nó. API là phần base nằm
trong skillops (`skillops.api.SkillAPI`, cần extra `[api]`). Người dùng chỉ **kế thừa và dùng hook**; phần base
luôn có và không ghi đè được (ghi đè `build`, `_lifespan`, `_health`, `_heartbeat`... báo `TypeError` ngay khi
định nghĩa lớp):

- **lifespan**: khi khởi động nạp bản đang mang alias, hoặc đúng version được ghim nếu tiến trình do `deploy`
  dựng (`SkillService`, kiểm digest khi tải); tiến trình do `deploy` dựng còn gửi heartbeat vào Redis của
  project;
- **middleware**: mỗi request một `request_id` (lấy header `X-Request-ID` nếu có, trả lại trong response), gắn
  vào mọi dòng log, log `http.request`;
- **route**: `GET /health` (version, digest, `deployment_id` đang phục vụ), `POST /admin/reload` (nạp lại bản
  mang alias; tiến trình ghim version trả `409`), `POST {invoke_path}` (gọi skill, mặc định `/v1/invoke`).

| Hook | Mặc định | Dùng để |
|---|---|---|
| `title` | `"SkillOps API"` | Tên app |
| `invoke_path` | `"/v1/invoke"` | Đường dẫn route gọi skill (không được trùng route base) |
| `request_model` | `None`: model một trường chuỗi tên `eval.input_field` | Body của request (phải có trường đó nếu tự khai báo) |
| `response_model` | `InvokeResponse` (`output`, `raw`, `valid_json`, `skill_version`) | Body trả về; `None` để không kiểm |
| `to_input(req)` | lấy trường `eval.input_field` | Body → văn bản đưa cho agent |
| `to_response(result)` | trả nguyên kết quả `SkillService.invoke` | Kết quả → body trả về |
| `extra_routes(router)` | không thêm | Thêm route riêng (trùng route base → `ValueError`) |
| `on_startup()`, `on_shutdown()` | không làm gì | Việc riêng khi bật / tắt |
| `smoke_request(cfg, text)` (classmethod) | `{eval.input_field: text}` | Body `deploy` gửi khi smoke test bản mới; đổi khi `request_model` khác mặc định |

Response nên giữ trường `skill_version`: smoke test của `deploy` dùng nó để chắc API mới phục vụ đúng version.

API của ví dụ (`examples/phan-loai-van-ban/classify_api.py`):

```python
from pydantic import BaseModel
from skillops.api import SkillAPI

class ClassifyResponse(BaseModel):
    don_vi: str | None
    ly_do: str
    skill_version: int

class ClassifyAPI(SkillAPI):
    title = "Skill API: phân loại văn bản"
    invoke_path = "/v1/classify"
    response_model = ClassifyResponse

    def to_response(self, result):
        out = result["output"] or {}
        return ClassifyResponse(don_vi=out.get("don_vi"), ly_do=str(out.get("ly_do", result["raw"])),
                                skill_version=result["skill_version"])
```

Khai báo `api: {class: "classify_api:ClassifyAPI"}` trong YAML (file `classify_api.py` nằm cạnh YAML). Lớp
trong `api.class` phải kế thừa `SkillAPI` (không thì lệnh thoát mã 2). Thử API trên máy với bản đang mang alias:

```bash
skillops serve --port 8000
curl localhost:8000/health
curl -X POST localhost:8000/v1/classify -H 'Content-Type: application/json' \
  -d '{"text":"Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'
```

Mỗi lần chấm đã ghi `api/spec.json` và `api/openapi.json` vào run ([Những gì được ghi lên MLflow](#4-những-gì-được-ghi-lên-mlflow)), nên
người deploy xem được API của version sẽ ship trông thế nào trước khi deploy. Văn bản người dùng gửi lên chỉ được
ghi độ dài ở mức INFO (`text_len`), nội dung rút gọn chỉ có ở DEBUG.

## 6. Python API

```python
from skillops import ConfigLoader, SkillOps

cfg = ConfigLoader().load("examples/phan-loai-van-ban/skillops.yaml")
ops = SkillOps(cfg)

run_id = ops.eval_local("skills/v3/phan-loai-van-ban")   # đường dẫn tương đối theo thư mục của YAML
v = ops.register("skills/v3/phan-loai-van-ban")
ops.eval_version(v)
ops.promote(v)                                           # True nếu lên alias
ops.run_all("skills/v3/phan-loai-van-ban")               # register + eval + promote
```

Tạo config không cần YAML, hoặc đổi vài trường:

```python
from skillops import EvalConfig, SkillConfig, SkillOpsConfig

cfg = SkillOpsConfig(skill=SkillConfig("x"), eval=EvalConfig(dataset="gold.csv"))
strict = cfg.with_overrides(eval={"gate": {"accuracy": 0.95}})
cfg = ConfigLoader().load("skillops.yaml", overrides={"agent": {"model": "anthropic:claude-sonnet-4-5"}})
```

Chấm mà không cần MLflow (notebook, test):

```python
from skillops import Evaluator, SkillAgent

ev = Evaluator(cfg)
rows, metrics = ev.score_cases(SkillAgent("path/to/skill", cfg.agent), ev.load_cases())
ev.gate.failures(metrics)      # [] nếu đạt gate
```

**Singleton.** `SkillOps`, `Evaluator`, `SkillRegistry`, `SkillService`, `SkillAPI`, `Deployer`, `StateStore`,
`Gateway` giữ một config: lần đầu tạo với `cfg`, lần sau gọi không tham số (hoặc cùng config) trả về đúng instance
đó; gọi với config **khác** thì báo `RuntimeError`, muốn đổi thì `SkillOps.reset()` (hoặc
`ConfigSingleton.reset_all()`) rồi tạo lại. `ConfigLoader`, `ScorerFactory`, `GoldsetLoader`, `ModelFactory`,
`SkillAPIFactory`, `LogManager`, `SkillOpsCLI` là singleton thường. Muốn thay registry/evaluator (ví dụ bản giả
khi test): `SkillOps(cfg, registry=..., evaluator=...)`.

## 7. Dùng model thật

Mặc định `agent.model: offline` dùng **model giả lập** (`skillops/offline_model.py`), không cần API key: nó làm
đúng các bước của agent thật (đọc `SKILL.md`, gọi `execute` chạy script mà SKILL.md chỉ tới, trả kết quả), nên
sửa SKILL.md, script hay `assets/` thì điểm đổi thật. Dùng model thật:

```bash
SKILL_MODEL=anthropic:claude-sonnet-4-5     # trong .env; YAML đọc qua ${SKILL_MODEL:-offline}
ANTHROPIC_API_KEY=<key>
```

Tên model là tên model LangChain dạng `<provider>:<model>`, được chuyển nguyên cho deepagents
(`ModelFactory().create(name)`). Param `model` của mỗi run cho biết lần chấm đó dùng model nào. Máy chạy API ở
luồng ship cũng cần đúng `SKILL_MODEL` và API key đó.

## 8. Bàn giao cho người deploy

Trước khi bàn giao version `n`:

- [ ] `skillops eval --version n` đã chạy, đạt gate (log `eval.done ... gate_passed=true`).
- [ ] Thay đổi của `skillops.yaml` (scorer, gate, `api:`) và module đi kèm (`classify_api.py`,
      `phan_loai_scorers.py`, goldset) đã được commit: người deploy chạy với **đúng file config đó**.
- [ ] Đổi API (route, body) thì báo trước cho bên gọi API; xem `api/openapi.json` trong run.
- [ ] Gửi số version `n` (và link run `eval_run_id` trên MLflow nếu cần).
- [ ] `skill.name` dùng được làm đường dẫn trên gateway (chữ thường, số, `-`, `_`): client sẽ gọi
      `/<skill.name>/...` trên gateway của project.

Người deploy chọn **project** để deploy skill vào (mỗi project một gateway riêng); người phát triển không cần
biết hạ tầng đó. Người deploy **không cần** thư mục `skills/`: API tải skill từ kho theo version.

## 9. File config của skill (skillops.yaml)

Mỗi skill có một file YAML (`skillops.yaml`) do người phát triển giữ. Người deploy dùng lại đúng file này khi
deploy skill vào một project (cấu hình của project là file riêng, xem
[Ship lên prod](ship-len-prod.md#2-project-file-config-và-gateway-riêng)). Đường dẫn tương đối tính theo **thư
mục chứa file YAML**. Giá trị `${VAR}` / `${VAR:-mặc định}` được nội suy từ biến môi trường; trước đó skillops
nạp `.env` (không ghi đè biến đã có): `.env` cạnh file YAML, không có thì tìm từ thư mục hiện tại đi lên.

| Mục | Ai dùng | Nội dung | Chi tiết |
|---|---|---|---|
| `mlflow` | cả hai (API khi deploy tải skill từ đây) | Tracking server, experiment, biến môi trường cho mlflow/boto | dưới đây |
| `skill` | cả hai | Tên skill trong kho (cũng là tiền tố đường dẫn trên gateway), alias được phục vụ | dưới đây |
| `agent` | phát triển | Model, system prompt, timeout script, kiểu output | [Vòng lặp phát triển](phat-trien-skill.md#2-vòng-lặp-phát-triển), [Dùng model thật](phat-trien-skill.md#7-dùng-model-thật) |
| `eval` | phát triển (ship đọc lại khi promote, smoke test) | Goldset, scorer, gate, compare_metric | [Chấm điểm](phat-trien-skill.md#3-chấm-điểm) |
| `api` | phát triển viết lớp, ship chạy | Lớp API kế thừa `SkillAPI`, host, port (chế độ một tiến trình) | [Viết API cho skill](phat-trien-skill.md#5-viết-api-cho-skill) |
| `log` | cả hai | Mức log, định dạng | [Chuẩn log](chuan-log.md) |

```yaml
mlflow:
  tracking_uri: ${MLFLOW_TRACKING_URI:-http://localhost:5001}
  experiment: skill-phan-loai-van-ban
  env:                                   # tùy chọn: biến cho mlflow/boto, đặt vào môi trường khi chạy
    MLFLOW_S3_ENDPOINT_URL: ${MLFLOW_S3_ENDPOINT_URL:-http://localhost:9000}

skill:
  name: phan-loai-van-ban                # tên trong Skill Registry (bắt buộc)
  alias: prod                            # alias được promote / serve / deploy (mặc định prod)

agent:
  model: ${SKILL_MODEL:-offline}         # offline hoặc "<provider>:<model>" của LangChain
  system_prompt: "Bạn là trợ lý văn thư. ..."
  script_timeout_s: 30
  output: json                           # json: tách JSON trong câu trả lời; text: giữ nguyên

eval:
  dataset: data/eval.jsonl               # goldset (bắt buộc): .jsonl | .json | .csv | .parquet
  input_field: text                      # cột đưa cho agent (cũng là trường body mặc định của API)
  expected_field: label                  # cột đáp án (null: goldset không có đáp án)
  scorers:                               # bỏ trống: valid_json + exact_match
    - valid_json
    - {type: exact_match, output_key: don_vi, name: accuracy}
    - {type: json_schema, schema: assets/output-schema.json}
    - {type: custom, target: "phan_loai_scorers:CoLyDo"}
  gate:                                  # số = tối thiểu, hoặc {min: .., max: ..}
    accuracy: 0.85
    valid_json_rate: 1.0
  compare_metric: accuracy               # bản mới thấp hơn bản đang mang alias thì giữ bản cũ
  log_source: true                       # eval local: lưu thư mục skill đã chấm vào run (skill_src/)
  log_dataset: true                      # lưu goldset vào run (eval/dataset/ + mục Datasets)

api:
  class: "classify_api:ClassifyAPI"      # bỏ trống: SkillAPI gốc
  host: 0.0.0.0                          # host / port của `skillops serve` (chế độ một tiến trình)
  port: 8000

log:
  level: ${LOG_LEVEL:-INFO}
  format: ${LOG_FORMAT:-text}
```

Config được kiểm ngay lúc nạp, lỗi báo rõ ràng: thiếu `skill.name` / `eval.dataset`, mục hoặc khóa lạ, scorer
`type` lạ, tên scorer trùng, `gate` hoặc `compare_metric` tham chiếu metric không có scorer nào sinh ra. Config của skill
không có mục `deploy`: deploy vào đâu, theo chiến lược nào là việc của file project.

`.env` chỉ giữ thông tin kết nối và secret (`MLFLOW_TRACKING_URI`, `MLFLOW_S3_ENDPOINT_URL`,
`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `SKILL_MODEL`, API key của model, `LOG_LEVEL`, `LOG_FORMAT`; luồng
ship thêm `REDIS_URL`, `ROLLOUT_STRATEGY`), xem `.env.example`. Mọi thứ khác nằm trong YAML.
