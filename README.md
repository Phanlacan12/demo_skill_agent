# skillops: quản lý phiên bản skill của AI agent trên MLflow

`skillops` là thư viện Python để **chấm điểm, đăng ký, xét duyệt và phục vụ** skill của AI agent
(deepagents) bằng MLflow Skill Registry. Người dùng tự cấu hình:

- **MLflow**: tracking server, experiment, biến môi trường cho kho file (S3/MinIO);
- **skill và agent**: tên skill trong kho, alias được phục vụ, model, system prompt;
- **cách chấm**: goldset (file dữ liệu có đáp án), scorer (có sẵn, tự viết, hoặc scorer của MLflow), ngưỡng gate;
- **API**: lớp kế thừa `SkillAPI` của skillops, chỉ được tùy biến qua các hook.

Mọi thứ khai báo trong một file YAML (`skillops.yaml`) hoặc bằng Python. Thư mục
[examples/phan-loai-van-ban](examples/phan-loai-van-ban) là ví dụ đầy đủ: agent văn thư phân loại văn bản đến
về đúng phòng ban.

Mục lục: 1. Khái niệm · 2. Một skill gồm những gì · 3. Cài đặt · 4. Chạy ví dụ · 5. File config ·
6. CLI · 7. Python API · 8. Chấm điểm · 9. Những gì được ghi lên MLflow · 10. API · 11. Promote ·
12. Dùng model thật · 13. Kiến trúc code và chuẩn code · 14. Chuẩn log · 15. Gặp lỗi

---

## 1. Khái niệm

**MLflow** là phần mềm mã nguồn mở để theo dõi và quản lý mô hình AI, chạy thành một server có giao diện web.
skillops dùng hai phần:

| Phần | Dùng để |
|---|---|
| **Tracking** | lưu kết quả mỗi lần chấm điểm một bản skill (một *run*) |
| **Skill Registry** | lưu từng bản skill thành *version*, đánh dấu bản đang chạy bằng *alias* |

| Thuật ngữ | Nghĩa | Trong ví dụ |
|---|---|---|
| **Experiment** | "Cuốn sổ" gom các run cùng chủ đề | `skill-phan-loai-van-ban` |
| **Run** | Một lần chấm điểm: param, metric, artifact | mỗi lần `skillops eval` |
| **Param / Metric / Artifact** | Thông tin đầu vào / con số kết quả / file đính kèm của run | `model`, `accuracy`, `eval/results.json` |
| **Skill version** | Một bản skill trong kho, đánh số tự động | `skills:/phan-loai-van-ban/2` |
| **Alias** | Tên gắn vào một version, chuyển được sang version khác | `@prod` = bản đang chạy thật |
| **Tag / Status** | Nhãn `khóa = giá trị` / trạng thái của version | `accuracy = 1.0`; `draft`, `active`, `deprecated` |
| **Digest** | "Dấu vân tay" của cả thư mục skill | hai version cùng digest thì nội dung giống hệt |
| **Goldset** | Tập câu mẫu có đáp án đúng, dùng để chấm | `examples/phan-loai-van-ban/data/eval.jsonl` |
| **Gate** | Ngưỡng điểm tối thiểu để được lên alias | `accuracy >= 0.85` |

```mermaid
flowchart LR
    src["Thư mục skill"] -->|"① register"| draft["Version mới<br/>status: draft"]
    draft -->|"② eval"| run["Run MLflow<br/>điểm + công thức chấm + mô tả API"]
    run --> gate{"③ promote<br/>đạt gate?"}
    gate -->|"có"| prod["Gắn @prod, active<br/>bản cũ → deprecated"]
    gate -->|"không"| rej["Giữ draft<br/>stage: rejected"]
    prod -->|"④ serve"| api["SkillAPI tải bản @prod<br/>và trả lời người dùng"]
```

Bản được chấm và bản được phục vụ là **cùng một version trong kho** (kiểm digest mỗi lần tải về).

> Skill Registry có từ MLflow 3.18 và còn ở giai đoạn thử nghiệm; skillops ghim `mlflow==3.18.1`. Đăng ký skill
> cần tracking server HTTP bật `--serve-artifacts` (không dùng thẳng `sqlite:///` được).

## 2. Một skill gồm những gì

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

## 3. Cài đặt

Cần **Python 3.11**, **Docker** (để bật MLflow server của ví dụ) và **uv** (`make venv` dùng; cài:
`curl -LsSf https://astral.sh/uv/install.sh | sh`).

Thư viện đóng gói bằng `setup.py`:

```bash
pip install -e .              # lõi: config, agent, eval, registry, CLI `skillops`
pip install -e ".[api]"       # thêm SkillAPI (fastapi, uvicorn)
pip install -e ".[api,dev]"   # thêm công cụ dev: black, isort, flake8, mypy, pylint, pytest
```

Trong repo này chỉ cần:

```bash
make venv                     # xóa .venv cũ, tạo lại từ đầu (Python 3.11, qua uv), cài -e ".[api,dev]"
source .venv/bin/activate
```

`make venv` lần nào cũng tạo lại `.venv` từ đầu. `make style` / `make test` thì không: chúng chỉ cài khi
`.venv` chưa có, `setup.py` / `requirements*.txt` vừa đổi, hoặc `.venv` dùng Python khác 3.11 / được chép từ
thư mục khác. Terminal mới của VS Code tự chạy `source .venv/bin/activate`, không chạy `make venv`.

Phụ thuộc lõi ở `requirements.txt`, extra `api` ở `requirements-api.txt`, extra `dev` ở
`requirements-dev.txt`. Build gói: `python setup.py sdist bdist_wheel` (wheel chỉ chứa `skillops/`).

## 4. Chạy ví dụ

```bash
docker compose up -d          # MLflow 3.18.1 (http://localhost:5001) + Postgres + MinIO (http://localhost:9001)
curl localhost:5001/health    # in OK là xong (lần đầu mất vài phút)
cp .env.example .env          # thông tin kết nối và secret; thường không cần sửa
bash examples/phan-loai-van-ban/run_demo.sh
```

`run_demo.sh` chạy lần lượt:

1. `skillops all --skill skills/v1/...`: đăng ký, chấm, xét duyệt v1 → **trượt gate** (accuracy 0.54, mã thoát 1).
2. `skillops all --skill skills/v2/...` → **lên @prod** (0.92).
3. `skillops eval --skill skills/v3/...` (chấm thư mục trên máy) rồi `skillops all` → v3 (1.0) **thay v2**.
4. `skillops serve` rồi gọi thử `POST /v1/classify`:

```
{"don_vi":"Phòng Kỹ thuật - CNTT","ly_do":"sự cố, phần mềm","skill_version":3}
```

Chạy lại script sẽ được version 4, 5...; từ lần hai, v2 bị giữ lại (`promote.kept_current`) vì `@prod` đang là
bản tốt hơn. Đó là đúng thiết kế.

Xem kết quả trên http://localhost:5001: mục **Experiments** → `skill-phan-loai-van-ban` (mỗi dòng một run, tick
nhiều run rồi **Compare** để so), mục **Skill Registry** cho các version. File thật nằm trong bucket `mlflow` của
MinIO.

## 5. File config

Mỗi dự án dùng skillops có một file YAML. Đường dẫn tương đối tính theo **thư mục chứa file YAML**. Giá trị
`${VAR}` / `${VAR:-mặc định}` được nội suy từ biến môi trường. Trước khi nội suy, skillops nạp `.env` (không ghi
đè biến đã có): `.env` cạnh file YAML, không có thì tìm từ thư mục hiện tại đi lên.

```yaml
mlflow:
  tracking_uri: ${MLFLOW_TRACKING_URI:-http://localhost:5001}
  experiment: skill-phan-loai-van-ban
  env:                                   # tùy chọn: biến cho mlflow/boto, đặt vào môi trường khi chạy
    MLFLOW_S3_ENDPOINT_URL: ${MLFLOW_S3_ENDPOINT_URL:-http://localhost:9000}

skill:
  name: phan-loai-van-ban                # tên trong Skill Registry (bắt buộc)
  alias: prod                            # alias được promote / serve (mặc định prod)

agent:
  model: ${SKILL_MODEL:-offline}         # offline hoặc "<provider>:<model>" của LangChain
  system_prompt: "Bạn là trợ lý văn thư. ..."
  script_timeout_s: 30
  output: json                           # json: tách JSON trong câu trả lời; text: giữ nguyên

eval:
  dataset: data/eval.jsonl               # goldset (bắt buộc): .jsonl | .json | .csv | .parquet
  input_field: text                      # cột đưa cho agent
  expected_field: label                  # cột đáp án (null: goldset không có đáp án)
  scorers:                               # bỏ trống: valid_json + exact_match
    - valid_json
    - {type: exact_match, output_key: don_vi, name: accuracy}
    - {type: json_schema, schema: assets/output-schema.json}
    - {type: custom, target: "phan_loai_scorers:CoLyDo"}
  gate:                                  # số = tối thiểu, hoặc {min: .., max: ..}
    accuracy: 0.85
    valid_json_rate: 1.0
    # latency_p50_ms: {max: 2000}
  compare_metric: accuracy               # bản mới thấp hơn bản đang mang alias thì giữ bản cũ
  log_source: true                       # eval local: lưu thư mục skill đã chấm vào run (skill_src/)
  log_dataset: true                      # lưu goldset vào run (eval/dataset/ + mục Datasets)

api:
  class: "classify_api:ClassifyAPI"      # bỏ trống: SkillAPI gốc
  host: 0.0.0.0
  port: 8000

log:
  level: ${LOG_LEVEL:-INFO}
  format: ${LOG_FORMAT:-text}
```

Config được kiểm ngay lúc nạp, lỗi báo rõ ràng: thiếu `skill.name` / `eval.dataset`, mục hoặc khóa lạ, scorer
`type` lạ, tên scorer trùng, `gate` hoặc `compare_metric` tham chiếu metric không có scorer nào sinh ra.

`.env` chỉ giữ thông tin kết nối và secret (`MLFLOW_TRACKING_URI`, `MLFLOW_S3_ENDPOINT_URL`,
`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `SKILL_MODEL`, API key của model, `LOG_LEVEL`, `LOG_FORMAT`), xem
`.env.example`. Mọi thứ khác (experiment, tên skill, alias, goldset, scorer, gate) nằm trong YAML.

## 6. CLI

```bash
skillops [--config skillops.yaml] <lệnh>     # hoặc: python -m skillops ...
```

`--config` đặt **trước** tên lệnh; bỏ trống thì lấy biến `SKILLOPS_CONFIG`, không có thì `./skillops.yaml`.

| Lệnh | Làm gì | stdout |
|---|---|---|
| `eval --skill <thư mục>` | Chấm thư mục skill trên máy (chưa đăng ký), ghi run | `run_id` |
| `register --skill <thư mục>` | Đăng ký thành version mới (draft, `stage=candidate`) | số version |
| `eval --version <n>` | Tải version `<n>` về, chấm, ghi điểm lên tag của version | `run_id` |
| `promote --version <n>` | Xét duyệt `<n>` lên alias (mục 11) | |
| `gateway`, `deploy`, `rollback`, `status`, `undeploy` | Triển khai qua gateway (mục 12) | JSON (trừ `gateway`) |
| `all --skill <thư mục>` | `register` + `eval --version` + `promote` | |
| `serve [--host] [--port]` | Bật API (lớp trong `api.class`) | |

Log ra **stderr**, stdout chỉ in kết quả để script/CI lấy được:

```bash
V=$(skillops register --skill skills/v4/phan-loai-van-ban)
skillops eval --version "$V" > /dev/null
skillops promote --version "$V" || echo "version $V không lên prod"
```

Mã thoát: `0` thành công, `1` không lên alias, `2` lỗi (config sai, lỗi kết nối...; chi tiết trong log, không in
traceback thô). Đường dẫn `--skill` tương đối tính theo thư mục hiện tại.

## 7. Python API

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

**Singleton.** `SkillOps`, `Evaluator`, `SkillRegistry`, `SkillService`, `SkillAPI` giữ một config: lần đầu tạo
với `cfg`, lần sau gọi không tham số (hoặc cùng config) trả về đúng instance đó; gọi với config **khác** thì báo
`RuntimeError`, muốn đổi thì `SkillOps.reset()` (hoặc `ConfigSingleton.reset_all()`) rồi tạo lại.
`ConfigLoader`, `ScorerFactory`, `GoldsetLoader`, `ModelFactory`, `SkillAPIFactory`, `LogManager`,
`SkillOpsCLI` là singleton thường. Muốn thay registry/evaluator (ví dụ bản giả khi test):
`SkillOps(cfg, registry=..., evaluator=...)`.

## 8. Chấm điểm

### Goldset

Mỗi dòng một mẫu; cột `eval.input_field` đưa cho agent, cột `eval.expected_field` là đáp án (cả dòng được giữ
trong `case.row` để scorer tự viết dùng thêm cột khác):

```json
{"text": "Báo cáo sự cố phần mềm eOffice không gửi được văn bản", "label": "Phòng Kỹ thuật - CNTT"}
```

Đọc được `.jsonl`, `.json` (mảng object), `.csv`, `.parquet`. Thiếu cột input, thiếu cột đáp án (khi đã khai báo
`expected_field`), file rỗng hoặc đuôi lạ đều báo lỗi. Mẫu không có đáp án vẫn được các scorer không cần đáp án
chấm (`valid_json`, `json_schema`, scorer tự viết).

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
(bằng hoặc cao hơn thì thay). Bỏ trống thì đạt gate là thay.

## 9. Những gì được ghi lên MLflow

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

So sánh các run bằng Python:

```python
import mlflow
runs = mlflow.search_runs(experiment_names=["skill-phan-loai-van-ban"], order_by=["metrics.accuracy DESC"])
print(runs[["params.skill_uri", "metrics.accuracy", "metrics.valid_json_rate"]])
recipe = mlflow.artifacts.load_dict(f"runs:/{runs.run_id[0]}/eval/recipe.json")
```

## 10. API

API là phần base nằm trong skillops (`skillops.api.SkillAPI`, cần extra `[api]`). Người dùng chỉ **kế thừa và
dùng hook**; phần base luôn có và không ghi đè được (ghi đè `build`, `_lifespan`, `_health`... báo `TypeError`
ngay khi định nghĩa lớp):

- **lifespan**: khi khởi động nạp bản đang mang alias (`SkillService`, kiểm digest khi tải);
- **middleware**: mỗi request một `request_id` (lấy header `X-Request-ID` nếu có, trả lại trong response), gắn
  vào mọi dòng log, log `http.request`;
- **route**: `GET /health` (bản đang phục vụ), `POST /admin/reload` (nạp lại bản mang alias, không cần khởi động
  lại), `POST {invoke_path}` (gọi skill, mặc định `/v1/invoke`).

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

Khai báo `api: {class: "classify_api:ClassifyAPI"}` trong YAML. **Chỉ chạy qua lệnh của skillops**: lớp trong
`api.class` phải kế thừa `SkillAPI` (không thì `skillops serve` thoát mã 2):

```bash
skillops --config skillops.yaml serve --port 8000
# deploy bằng uvicorn: vẫn đi qua factory của skillops, config lấy từ SKILLOPS_CONFIG
SKILLOPS_CONFIG=skillops.yaml uvicorn skillops.api:SkillAPIFactory.factory --factory --host 0.0.0.0 --port 8000
```

```bash
curl localhost:8000/health
curl -X POST localhost:8000/v1/classify -H 'Content-Type: application/json' \
  -d '{"text":"Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'
curl -X POST localhost:8000/admin/reload
```

API **không chứa sẵn skill**: máy chạy API chỉ cần cài skillops, file YAML và `.env` trỏ tới MLflow. Promote
bản mới xong thì gọi `/admin/reload`; request đang chạy vẫn dùng bản cũ tới khi xong. Văn bản người dùng gửi lên
chỉ được ghi độ dài ở mức INFO (`text_len`), nội dung rút gọn chỉ có ở DEBUG.

## 11. Promote

`promote --version <n>` lần lượt kiểm:

1. Version đã được chấm chưa (có tag của các metric trong gate, hoặc `eval_run_id` khi gate rỗng). Chưa thì từ
   chối (`promote.no_eval`).
2. Đạt gate chưa. Trượt thì giữ draft, `stage=rejected` (`promote.rejected`), mã thoát 1.
3. Có kém bản đang mang alias theo `compare_metric` không. Kém thì giữ bản cũ (`promote.kept_current`).
4. Gắn alias cho version mới (`active`, `stage=prod`); bản cũ thành `deprecated`, `stage=archived`.
   Promote lại bản đang mang alias không đổi gì.

| Status | Khi nào | Tag `stage` |
|---|---|---|
| `draft` | vừa đăng ký, hoặc trượt gate | `candidate` / `rejected` |
| `active` | đang mang alias | `prod` |
| `deprecated` | bị bản mới thay | `archived` |

Xem kho bằng lệnh của MLflow (cần biến của `.env`: `set -a; source .env; set +a`):

```bash
mlflow skills search-versions skills:/phan-loai-van-ban
mlflow skills get-version skills:/phan-loai-van-ban@prod --output json
mlflow skills pull skills:/phan-loai-van-ban/2 -d /tmp/skill-v2
```

**Quay lại bản cũ**: `skillops promote --version <bản cũ>` với gate / compare_metric cho phép, hoặc đặt alias
bằng MLflow, rồi gọi `/admin/reload`.

## 12. Triển khai qua gateway (blue-green, canary)

`promote` chỉ chuyển alias trong kho. Muốn bản `@prod` mới phục vụ người dùng **không gián đoạn** thì dùng gateway
và lệnh `deploy` (cần extra `[deploy]` và Redis: service `redis` trong `docker-compose.yml`). Mỗi version được
đóng gói thành **một tiến trình API riêng** (`skillops serve` ghim version, cổng trong `deploy.api_port_range`,
chỉ mở 127.0.0.1); client chỉ gọi gateway:

```mermaid
flowchart TB
    C["Client"] -->|"POST /v1/classify"| G["Gateway :8000"]
    subgraph APIS["Tiến trình API: mỗi version một tiến trình, chỉ mở cho máy nội bộ"]
        direction LR
        OLD["API v2 · bản đang chạy<br/>cổng 8101 · ghim version 2"]
        NEW["API v3 · bản mới<br/>cổng 8102 · ghim version 3"]
    end
    G -->|"stable: phần traffic còn lại"| OLD
    G -.->|"canary: x% traffic"| NEW
    G -->|"mỗi request: đọc routing,<br/>đếm request đang chạy và lỗi"| R[("Redis<br/>trạng thái service")]
    OLD -.->|"heartbeat 5s"| R
    NEW -.->|"heartbeat 5s"| R
    D["skillops deploy"] -->|"① bật, health check, smoke test"| NEW
    D -->|"② đổi routing"| R
    D -->|"③ chờ request cũ xong, tắt"| OLD
```

Đọc sơ đồ:

- **Đường request**: Client → Gateway → API. Gateway hỏi Redis xem bản nào đang nhận traffic rồi chuyển tiếp.
  Với `bluegreen` không có nhánh canary: toàn bộ traffic đi tới một bản.
- **Đường triển khai**: lệnh `deploy` chạy theo thứ tự ① → ② → ③. Bản mới hỏng ở ① thì dừng luôn, không có ② và ③.
- **Heartbeat** (nét đứt tới Redis): mỗi API tự báo còn sống. `status` dùng nó để phát hiện API đã chết.

```bash
skillops gateway                          # điểm vào cố định (deploy.gateway_port, mặc định 8000)
skillops deploy                           # chiến lược lấy từ deploy.strategy
skillops deploy --strategy canary         # ghi đè chiến lược cho lần này
skillops deploy --version 7               # một version cụ thể thay vì @prod
skillops rollback                         # dựng lại version phục vụ trước đó
skillops status                           # JSON trạng thái service (cũng có ở GET /gateway/status)
skillops undeploy                         # tắt mọi API đã deploy
```

`deploy` lần lượt: lấy khóa `lock:rollout` (mỗi lúc một lần triển khai) → bật tiến trình API mới, log ra
`<deploy.log_dir>/<deploy_id>.log` → chờ `/health` trả đúng **version và digest** như trong kho → smoke test
`deploy.smoke_samples` câu đầu của goldset → chuyển traffic (`bluegreen`: 100% một lần; `canary`: theo
`deploy.canary.steps`, lỗi vượt `max_error_rate` thì rút lại) → chờ request đang chạy trên bản cũ xong → tắt bản
cũ. **Bản mới chưa đạt thì bản cũ không bị đụng tới**; mã thoát 1, routing giữ nguyên.

Cấu hình trong mục `deploy:` của YAML:

```yaml
deploy:
  redis_url: ${REDIS_URL:-redis://localhost:6379/0}
  strategy: bluegreen          # bluegreen | canary
  gateway_port: 8000
  api_port_range: 8101-8199
  canary: {steps: [10, 50, 100], step_interval_s: 30, max_error_rate: 0.05, min_requests: 5}
  health_timeout_s: 120
  smoke_samples: 3
  drain_timeout_s: 30
  log_dir: logs
```

Tiến trình API do `deploy` dựng được ghim version: `POST /admin/reload` trả `409`, mỗi 5 giây gửi heartbeat vào
Redis. Hook `smoke_request(cfg, text)` của `SkillAPI` đổi body smoke test khi `request_model` khác mặc định.

## 13. Dùng model thật

Mặc định `agent.model: offline` dùng **model giả lập** (`skillops/offline_model.py`), không cần API key: nó làm
đúng các bước của agent thật (đọc `SKILL.md`, gọi `execute` chạy script mà SKILL.md chỉ tới, trả kết quả), nên
sửa SKILL.md, script hay `assets/` thì điểm đổi thật. Dùng model thật:

```bash
SKILL_MODEL=anthropic:claude-sonnet-4-5     # trong .env; YAML đọc qua ${SKILL_MODEL:-offline}
ANTHROPIC_API_KEY=<key>
```

Tên model là tên model LangChain dạng `<provider>:<model>`, được chuyển nguyên cho deepagents
(`ModelFactory().create(name)`). Param `model` của mỗi run cho biết lần chấm đó dùng model nào.

## 14. Kiến trúc code và chuẩn code

| File | Nội dung |
|---|---|
| `skillops/config.py` | Dataclass config (`SkillOpsConfig`, `MlflowConfig`, `SkillConfig`, `AgentConfig`, `EvalConfig`, `ApiConfig`, `LogConfig`), `ConfigLoader` |
| `skillops/agent.py` | `SkillScriptBackend`, `ModelFactory`, `AgentResult`, `SkillAgent` |
| `skillops/offline_model.py` | Model giả lập |
| `skillops/registry.py` | `SkillRegistry`: thao tác với Skill Registry |
| `skillops/evaluation/` | `dataset.py` (goldset), `scorers.py`, `gate.py`, `runner.py` (`Evaluator`), `recipe.py` (ghi công thức chấm + mô tả API) |
| `skillops/pipeline.py` | `SkillOps`: register / eval / promote |
| `skillops/service.py` | `SkillService`: giữ agent của bản mang alias |
| `skillops/api.py` | `SkillAPI` (base), `SkillAPIFactory` |
| `skillops/cli.py`, `__main__.py` | `SkillOpsCLI`: lệnh `skillops` |
| `skillops/utils/` | `log.py` (chuẩn log), `singleton.py`, `imports.py` (`ObjectImporter`: nạp `module:attr`) |
| `examples/phan-loai-van-ban/` | Ví dụ: `skillops.yaml`, `skills/v1..v3`, `data/eval.jsonl`, `phan_loai_scorers.py`, `classify_api.py`, `run_demo.sh` |
| `tests/` | pytest, không cần MLflow server hay API key (registry / evaluator / mlflow giả lập) |
| `setup.py`, `MANIFEST.in`, `requirements*.txt` | Đóng gói |
| `pyproject.toml`, `.flake8`, `Makefile` | Cấu hình công cụ, lệnh `make` |
| `docker-compose.yml`, `.env.example` | MLflow server cho ví dụ, mẫu file `.env` |

**Chuẩn code** (áp dụng cho mọi file Python, kể cả test, ví dụ và script của skill):

- Thành phần dùng chung là **singleton** (`metaclass=Singleton` / `ConfigSingleton`), logic đặt trong lớp, hạn
  chế hàm rời. Dataclass giá trị (config, `AgentResult`, `Score`), scorer và `SkillAgent` (mỗi skill một agent)
  cố ý không phải singleton. Script trong skill là chương trình độc lập agent chạy, giữ dạng hàm.
- Mỗi dòng tối đa **88 ký tự**; mỗi file tối đa **800 dòng**.
- **Mọi module, lớp, hàm, phương thức** (kể cả private, `__init__`, hàm test) có docstring.
- Không tắt kiểm tra bằng comment: không `# noqa`, `# pylint: disable`, `# type: ignore`. Bắt lỗi theo danh sách
  lỗi cụ thể, không `except Exception` trừ chỗ ghi log rồi ném lại.

```bash
make style    # black + isort (88 ký tự) và flake8
make test     # flake8 + mypy + pytest + pylint (phải 10/10); script của từng bản skill được mypy/pylint riêng
make clean    # xóa cache
```

pylint chỉ tắt toàn cục 3 cảnh báo, ghi trong `pyproject.toml`: `too-few-public-methods`,
`import-outside-toplevel` (import trễ có chủ đích: mlflow, deepagents, uvicorn nặng) và `redefined-outer-name`
(cách dùng fixture của pytest).

## 15. Chuẩn log

Cài đặt trong `skillops/utils/log.py`.

1. **Không dùng `print`** để ghi log; lấy logger bằng `LogManager().get_logger(__name__)`. CLI chỉ in kết quả lệnh
   ra stdout, log ra stderr.
2. **Mỗi dòng log là một sự kiện**: `log.info("eval.done", "Chấm điểm xong", accuracy=1.0)`. Tên sự kiện
   `<miền>.<hành động>[.<kết quả>]`, chữ thường không dấu; tên trường `snake_case`.
3. **Mức log**: DEBUG chi tiết để gỡ lỗi; INFO mốc nghiệp vụ; WARNING bất thường nhưng vẫn chạy tiếp; ERROR thao
   tác thất bại (`log.exception` trong khối `except` để kèm traceback).
4. **Trường chung** cho mọi dòng trong một phạm vi: `with LogManager.bind_context(request_id=...):`. Mỗi lần
   chấm có `run_id` + `skill_uri`, mỗi request API có `request_id`.
5. **Đo thời gian**: `with log.duration("skill.pull", version=7) as f:` sinh `skill.pull` kèm `duration_ms`, lỗi
   thì sinh `skill.pull.failed` (ERROR, kèm traceback) rồi ném lại lỗi.
6. **Bảo vệ dữ liệu**: trường có tên chứa `password`, `secret`, `token`, `api_key`, `access_key`,
   `authorization` bị che thành `***`. Văn bản người dùng: INFO chỉ ghi độ dài. Câu trong goldset không phải dữ
   liệu người dùng nên `eval.sample.wrong` ghi đủ nội dung.
7. **Thư viện ngoài** (mlflow, urllib3, langchain...) chỉ hiện từ WARNING, cùng định dạng.
8. Điểm vào mới (CLI, worker) gọi `LogManager().setup(level, fmt)` một lần lúc khởi động.

`LOG_FORMAT=text` (mặc định), cột ngăn cách bằng ` | `, có màu khi in ra terminal (`NO_COLOR=1` tắt,
`FORCE_COLOR=1` ép bật; file log không bao giờ có màu):

```
2026-12-10T10:35:21.302+07:00 | INFO    | skillops.evaluation.runner | eval.done | run_id=4a60… accuracy=1.0 total=13 gate_passed=true | Chấm điểm xong
```

`LOG_FORMAT=json`: mỗi dòng một JSON (`ts`, `level`, `logger`, `event`, `message` và các trường) để đưa vào hệ
thống gom log. Xem từng bước của agent: `LOG_LEVEL=DEBUG skillops eval --skill ...`.

| Sự kiện | Mức | Ý nghĩa |
|---|---|---|
| `pipeline.start`, `pipeline.failed`, `pipeline.config.invalid` | INFO / ERROR | Bắt đầu lệnh CLI / lệnh lỗi / config lỗi (mã thoát 2) |
| `eval.start`, `eval.done` | INFO | Bắt đầu, kết thúc một lần chấm (metric, `gate_passed`) |
| `eval.sample`, `eval.sample.wrong` | DEBUG / WARNING | Một mẫu đạt / chưa đạt |
| `eval.scorer.failed` | WARNING | Scorer lỗi ở một mẫu |
| `eval.recipe.logged`, `eval.api_spec.skipped` | DEBUG / WARNING | Đã ghi công thức chấm / không mô tả được API |
| `promote.done`, `promote.rejected`, `promote.kept_current`, `promote.no_eval` | INFO / WARNING / ERROR | Kết quả xét duyệt |
| `skill.name.mismatch` | WARNING | Tên trong SKILL.md khác `skill.name` |
| `registry.register`, `registry.pull`, `registry.tags.set`, `registry.status.set`, `registry.alias.set`, `registry.alias.missing` | INFO / DEBUG | Thao tác với kho |
| `agent.build`, `agent.invoke`, `agent.output.invalid_json`, `agent.build.invalid_skill` | DEBUG / WARNING / ERROR | Dựng agent, một lần agent trả lời |
| `skill.script.run`, `skill.script.failed`, `skill.script.denied`, `skill.script.timeout` | DEBUG / WARNING / ERROR | Chạy script của skill |
| `model.offline.step`, `model.offline.no_script` | DEBUG / WARNING | Model giả lập |
| `service.reload`, `service.invoke`, `service.invoke.input` | INFO / DEBUG | API nạp bản mang alias, một lần gọi skill |
| `http.request`, `http.request.failed`, `api.startup`, `api.shutdown` | INFO / WARNING / ERROR | Request HTTP, API bật / tắt |

## 16. Gặp lỗi

| Hiện tượng | Cách xử lý |
|---|---|
| `curl localhost:5001/health` không trả lời | Server đang cài (lần đầu vài phút): `docker logs -f mlflow_server` |
| `Local skill uploads require an HTTP tracking server with --serve-artifacts` | `tracking_uri` phải là server HTTP có `--serve-artifacts` (xem `docker-compose.yml`) |
| Lỗi kết nối `localhost:9000` khi chấm | Thiếu / sai thông tin MinIO trong `.env` hoặc `mlflow.env` |
| `Config ...` / `Mục ... có khóa không hỗ trợ` / `eval.gate dùng metric ...` (mã thoát 2) | Sửa file YAML theo thông báo (mục 5) |
| `... không đúng cấu trúc skill: cần SKILL.md và thư mục scripts/` | Thư mục skill thiếu `SKILL.md` hoặc `scripts/` |
| `valid_json: false`, câu trả lời chứa `Từ chối: chỉ được chạy ...` | SKILL.md hướng dẫn chạy lệnh không phải `python /skills/<skill>/scripts/<file>.py` |
| `promote` báo chưa có kết quả eval | Chạy `skillops eval --version <n>` trước |
| API báo lỗi khi bật | Chưa có version nào mang alias: chạy `run_demo.sh` hoặc `promote` trước |
| `api.class=... phải là lớp kế thừa skillops.api.SkillAPI` | Lớp API phải `class X(SkillAPI)` |
| `... đã được khởi tạo với config khác` | Singleton giữ config cũ: `Lop.reset()` / `ConfigSingleton.reset_all()` rồi tạo lại |
| `ModuleNotFoundError: No module named 'skillops'` khi chạy lệnh trong `.venv/bin` | `.venv` được chép từ thư mục khác nên shebang trỏ sai: chạy `make venv` để tạo lại từ đầu |
| `make test` dừng ở flake8 / pylint | `make style` để tự sửa định dạng, phần còn lại sửa theo dòng được báo |

Tắt MLflow server: `docker compose stop` (giữ dữ liệu), `docker compose down -v` (xóa luôn dữ liệu, không khôi
phục được).
