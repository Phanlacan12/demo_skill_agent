# Luồng phát triển skill

[← README](../README.md)

Dành cho **người phát triển skill** (BA, dev). Bạn chỉ lo hai thứ: **skill** (SKILL.md, scripts, assets) và
**eval** (goldset, scorer, gate). Eval tới khi đạt, promote lên `@prod`; bàn giao cho người deploy chỉ là
**tên skill + version**. Đóng gói API, project, gateway là việc của [người deploy](ship-len-prod.md).

| | |
|---|---|
| Cần cài | `pip install -e ".[api]"` ([Cài đặt](../README.md#cài-đặt)) |
| Cần chạy | MLflow server ([Chạy thử ví dụ](../README.md#chạy-thử-ví-dụ)); **không** cần Redis |
| Config | `skillops.yaml` của skill ([mục 9](#9-file-config-của-skill-skillopsyaml)), không có phần API |
| Thư mục làm việc | Ví dụ: `examples/phan-loai-van-ban/phat-trien-skill/` (skills, goldset, scorer, config) |
| Đầu ra | Version `n` mang `@prod` trong Skill Registry: điểm và agent đã eval nằm trên tag của version |
| Ảnh hưởng người dùng | Không: chỉ khi người deploy chạy `deploy` thì traffic mới sang bản mới |

Chưa quen MLflow (experiment, run, version, alias)? Đọc [MLflow là gì](mlflow.md) trước.

**Nguyên tắc: mọi lần chạy thử skill đều được ghi lên MLflow.** Muốn thử thì chạy `eval`, không có lệnh
chạy thử nào mà không ghi lại.

```mermaid
flowchart LR
    A1["Sửa skill, goldset,<br/>scorer"] --> A2["eval --skill<br/>thư mục trên máy"]
    A2 -->|"chưa đạt"| A1
    A2 -->|"đạt"| A3["register<br/>→ version n (draft)"]
    A3 --> A4["eval --version n<br/>điểm + agent ghi lên version"]
    A4 --> A5{"promote n<br/>đạt gate?"}
    A5 -->|"đạt"| A6["@prod = n<br/>bàn giao: tên skill + n"]
    A5 -.->|"trượt"| A1
```

**Mục lục:** [1. Một skill gồm những gì](#1-một-skill-gồm-những-gì) · [2. Vòng lặp phát triển](#2-vòng-lặp-phát-triển) · [3. Eval](#3-eval) · [4. Những gì được ghi lên MLflow](#4-những-gì-được-ghi-lên-mlflow) · [5. Thử skill qua API](#5-thử-skill-qua-api) · [6. Python API](#6-python-api) · [7. Dùng model thật](#7-dùng-model-thật) · [8. Bàn giao cho người deploy](#8-bàn-giao-cho-người-deploy) · [9. File config của skill](#9-file-config-của-skill-skillopsyaml)

---

## 1. Một skill gồm những gì

Skill theo chuẩn **Agent Skills** (deepagents hỗ trợ): thư mục có `SKILL.md` ở gốc và các thư mục phụ trợ.

```
examples/phan-loai-van-ban/phat-trien-skill/skills/v3/phan-loai-van-ban/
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

Bốn bản skill của ví dụ (agent `claude-cli:sonnet`, cùng goldset 17 câu, gate `accuracy >= 0.70`):

| Bản | Thay đổi | accuracy |
|---|---|---|
| `skills/v1` | 3 phòng: Tài chính - Kế toán, Tổ chức - Nhân sự, Văn phòng | 0.47 (trượt gate) |
| `skills/v2` | Thêm Phòng Kỹ thuật - CNTT và một số từ khóa | 0.76 (đạt) |
| `skills/v3` | `chuan_hoa.py` chuẩn hóa Unicode, gộp khoảng trắng, thay từ nội bộ theo `tu_dien` trong bảng định tuyến | 0.82 (đạt) |
| `skills/v4` | Chỉ sửa `SKILL.md` + `references/`: script không khớp từ khóa thì agent suy luận theo chức năng | 1.0 (đạt; với `offline` bằng v3) |

## 2. Vòng lặp phát triển

Chạy trong thư mục chứa `skillops.yaml` (hoặc đặt `SKILLOPS_CONFIG`):

```bash
cd examples/phan-loai-van-ban/phat-trien-skill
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
| Thêm trường hợp cần eval | `data/eval.jsonl` (goldset, dùng chung cho mọi bản) |
| Đổi cách eval, ngưỡng | mục `eval:` trong `skillops.yaml` ([Eval](#3-eval)) |
| Đổi model, system prompt | mục `agent:` ([Dùng model thật](#7-dùng-model-thật)) |

**3. Eval thư mục trên máy** (chưa đăng ký gì vào kho):

```bash
skillops eval --skill skills/v4/phan-loai-van-ban     # in run_id; log có metric và gate_passed
```

Run có tag `eval_target=local` và bản sao thư mục skill (`skill_src/`). Mẫu chưa đạt được log
`WARNING eval.sample.wrong` kèm câu, đáp án và câu trả lời. Chưa đạt gate thì quay lại bước 2.

**4. Đăng ký và eval chính thức** khi đã đạt:

```bash
V=$(skillops register --skill skills/v4/phan-loai-van-ban)   # version mới, status draft, stage=candidate
skillops eval --version "$V"                                 # tải đúng version đó về, eval, gắn lên tag
```

Điểm chính thức là điểm của **bản trong kho** (đã kiểm digest), không phải thư mục trên máy. `eval --version`
gắn lên version: từng metric, `eval_run_id` và tag `agent` (agent đã dùng để eval). `promote` chỉ tin các tag
này; `deploy` phục vụ version bằng đúng agent trong tag `agent`.

**5. Promote** lên `@prod`: đạt gate (và không kém bản đang mang alias theo `compare_metric`) thì chuyển alias.

```bash
skillops promote --version "$V"      # mã thoát 0: đã lên @prod; 1: gate chặn / @prod đang tốt hơn
skillops all --skill skills/v4/phan-loai-van-ban     # gộp bước 4 + 5: register + eval + promote
```

**6. Bàn giao** cho người deploy: tên skill + version ([Bàn giao cho người deploy](#8-bàn-giao-cho-người-deploy)).

## 3. Eval

### Goldset

Mỗi dòng một mẫu; cột `eval.input_field` đưa cho agent, cột `eval.expected_field` là đáp án (cả dòng được giữ
trong `case.row` để scorer tự viết dùng thêm cột khác):

```json
{"text": "Báo cáo sự cố phần mềm eOffice không gửi được văn bản", "label": "Phòng Kỹ thuật - CNTT"}
```

Đọc được `.jsonl`, `.json` (mảng object), `.csv`, `.parquet`. Thiếu cột input, thiếu cột đáp án (khi đã khai báo
`expected_field`), file rỗng hoặc đuôi lạ đều báo lỗi. Mẫu không có đáp án vẫn được các scorer không cần đáp án
eval (`valid_json`, `json_schema`, scorer tự viết). Goldset được lưu vào run eval (`eval/dataset/`); khi deploy,
nếu project không khai báo câu smoke test, vài câu đầu của bản lưu này được dùng làm smoke test
([Deploy skill vào project](ship-len-prod.md#5-deploy-skill-vào-project-blue-green-canary)).

### Scorer

Metric của run = trung bình điểm các mẫu (bỏ mẫu không eval được), tên metric là `name` của scorer.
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

`output_key`: eval `output[output_key]` thay cho cả câu trả lời. Mọi loại đều nhận `name` để đặt tên metric.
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
`None` (không eval mẫu này). `setup(skill_dir)` được gọi một lần trước khi eval một thư mục skill. Thêm type mới
dùng được trong YAML: `ScorerFactory().register("ten_type", LopScorer)`. Trong Python, `EvalConfig.scorers` nhận
luôn instance `Scorer`, hàm Python hoặc scorer của `mlflow.genai.scorers`.

Scorer của MLflow (LLM judge như `Correctness`, `Guidelines`) được gọi trực tiếp với
`inputs={"request": <input>}`, `outputs=<câu trả lời>`, `expectations={"expected_response": <đáp án>}`, không
cần trace; judge cần model và API key theo tài liệu MLflow.

Một scorer lỗi ở một mẫu (lỗi Python thông thường) chỉ làm mẫu đó không có điểm, kèm cảnh báo
`eval.scorer.failed` và lý do trong cột `<name>_rationale`; các scorer khác vẫn eval.

### Gate và compare_metric

`gate`: metric nào cần đạt ngưỡng nào. Thiếu metric cũng tính là không đạt. Gate rỗng thì chỉ cần version đã
được eval. `compare_metric`: khi đã có bản mang alias, bản mới **thấp hơn** theo metric này thì bị giữ lại
(bằng hoặc cao hơn thì thay). Bỏ trống thì đạt gate là thay. Người phát triển đặt gate trong YAML và `promote`
áp đúng gate đó.

### Promote

```bash
skillops promote --version 8
```

`promote` chỉ đụng tới kho (chuyển alias), không cần project hay Redis. Nó đọc các tag mà `eval --version` đã
gắn và lần lượt kiểm:

| Kết quả | Dòng log | Mã thoát |
|---|---|---|
| Chưa eval chính thức (thiếu tag của metric trong gate, `eval_run_id` hoặc `agent`) | `ERROR promote.no_eval` | 1 |
| Không đạt gate: giữ `draft`, gắn `stage=rejected` | `WARNING promote.rejected` | 1 |
| Đạt nhưng kém bản đang mang alias theo `compare_metric`: giữ nguyên | `WARNING promote.kept_current` | 1 |
| Đạt: version 8 thành `active`, `stage=prod`, gắn `@prod`; bản cũ thành `deprecated`, `stage=archived` | `INFO promote.done` | 0 |

Promote lại bản đang mang alias không đổi gì. **`promote` không đổi API đang chạy**: người deploy phải `deploy`
vào từng project ([Deploy skill vào project](ship-len-prod.md#5-deploy-skill-vào-project-blue-green-canary)) thì
người dùng của project đó mới nhận bản mới.

| Status | Khi nào | Tag `stage` |
|---|---|---|
| `draft` | vừa đăng ký, hoặc trượt gate | `candidate` / `rejected` |
| `active` | đang mang alias | `prod` |
| `deprecated` | bị bản mới thay | `archived` |

Xem kho trên giao diện web (**Skill Registry**) hoặc bằng lệnh `mlflow skills ...`:
[MLflow là gì, mục 8](mlflow.md#8-truy-vấn-bằng-python-và-cli).

## 4. Những gì được ghi lên MLflow

Mỗi lần eval (`eval --skill`, `eval --version`, `all`) là **một run** trong experiment của config, tag
`eval_target = local | registry`. Run ghi đủ để trả lời "đã eval bản nào, trên dữ liệu nào, eval thế nào",
kể cả khi config hay code đổi sau đó. Run không có gì về API: đóng gói API là việc của người deploy.

**Params**

| Nhóm | Param |
|---|---|
| Skill | `skill_name`, `skill_version`, `skill_uri` (`local:<thư mục>` hoặc `skills:/<tên>/<n>`), `skill_dir` / `skill_registry_version`, `skill_digest` |
| Goldset | `eval_data`, `eval_data_digest` (sha256), `eval_size`, `eval_input_field`, `eval_expected_field` |
| Cách eval | `model`, `agent_output`, `scorers`, `gate`, `compare_metric` |

**Metrics**: mỗi scorer một metric (tên = `name`), cộng `latency_p50_ms`.

**Artifacts**

| Đường dẫn | Nội dung |
|---|---|
| `eval/results.json` | Bảng từng mẫu: `inputs`, `expected`, `output`, `valid_json`, `latency_ms`, điểm từng scorer, `<scorer>_rationale` |
| `eval/recipe.json` | **Công thức eval**: goldset (đường dẫn, digest, cột), agent (model, system prompt, timeout, output), từng scorer (lớp, tham số, file nguồn), spec scorer gốc trong YAML, gate, compare_metric |
| `eval/scorers/*.py` | Mã nguồn scorer tự viết (`custom`, `callable`); scorer có sẵn của skillops / MLflow không cần lưu |
| `eval/dataset/<file>` | Bản sao goldset; run cũng có mục **Datasets** (`mlflow.log_input`, context `eval`); `deploy` lấy vài câu đầu làm smoke test. Tắt: `eval.log_dataset: false` |
| `logs/eval.log` | Log của lần eval (đã gắn `run_id`, `skill_uri`) |
| `skill_src/` | Chỉ với eval local (`log_source: true`): nội dung thư mục skill lúc eval |

**Tag trên skill version**: `register` gắn `skill_version`, `source_dir`, `stage=candidate`; `eval --version`
gắn mọi metric (làm tròn 4 chữ số), `eval_run_id` (trỏ về run ở trên) và `agent` (JSON: model, system prompt,
timeout, output đã dùng khi eval); `promote` gắn `stage`.

Xem các run trên giao diện web hoặc truy vấn bằng Python: [MLflow là gì, mục 7 và 8](mlflow.md#7-xem-trên-giao-diện-web).

## 5. Thử skill qua API

Đóng gói skill thành API (route, body, response) là **việc của người deploy**, khai báo theo từng project
([Đóng gói API cho từng project](ship-len-prod.md#3-đóng-gói-skill-thành-api-cho-từng-project)). Người phát triển
không viết hay khai báo API. Muốn gọi thử bản đang mang alias qua HTTP, dùng API gốc của skillops (agent trong
`skillops.yaml`, route `POST /v1/invoke`):

```bash
skillops serve --port 8000
curl -X POST localhost:8000/v1/invoke -H 'Content-Type: application/json' \
  -d '{"text":"Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'
# {"output": {"don_vi": ..., "ly_do": ...}, "raw": "...", "valid_json": true, "skill_version": 3}
```

Việc cần thống nhất với người deploy chỉ là **định dạng đầu ra của skill** (ở ví dụ: JSON có `don_vi`, `ly_do`,
mô tả trong `assets/output-schema.json`): lớp API của người deploy đọc `output` này để trả lời client.

## 6. Python API

```python
from skillops import ConfigLoader, SkillOps

cfg = ConfigLoader().load("examples/phan-loai-van-ban/phat-trien-skill/skillops.yaml")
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

Eval mà không cần MLflow (notebook, test):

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

Ví dụ dùng `agent.model: ${SKILL_MODEL:-claude-cli:sonnet}`: Claude qua Claude Code CLI, không cần API key
(xem [Hai nhánh của deepagent](#hai-nhánh-của-deepagent-api-key-hoặc-claude-cli)). `SKILL_MODEL=offline` dùng
**model giả lập** (`skillops/offline_model.py`, mặc định của thư viện khi không khai báo): không cần gì, làm đúng các
bước của agent thật (đọc `SKILL.md`, gọi `execute` chạy script mà SKILL.md chỉ tới, trả kết quả), nên sửa script hay
`assets/` thì điểm đổi thật; nhưng nó không suy luận, nên sửa *hướng dẫn* trong SKILL.md (như v4 của ví dụ) không
đổi điểm. Dùng model qua API key:

```bash
SKILL_MODEL=anthropic:claude-sonnet-4-5     # trong .env; YAML đọc qua ${SKILL_MODEL:-claude-cli:sonnet}
ANTHROPIC_API_KEY=<key>
```

Tên model là tên model LangChain dạng `<provider>:<model>`, được chuyển nguyên cho deepagents
(`ModelFactory().create(name)`). Param `model` của mỗi run cho biết lần eval đó dùng model nào. Model (cùng cả
agent) được ghi vào tag `agent` của version khi `eval --version`, nên prod chạy đúng model đã eval; người deploy
chỉ cần API key của provider đó (hoặc chủ động thay model ở file project, xem
[Đóng gói API cho từng project](ship-len-prod.md#3-đóng-gói-skill-thành-api-cho-từng-project)).

### Hai nhánh của deepagent: API key hoặc Claude CLI

`SkillAgent` là lớp gốc chung của deepagent (copy skill vào sandbox, đọc frontmatter SKILL.md, giới hạn tool,
dựng `create_deep_agent`). `agent.model` chọn một trong hai nhánh con, chỉ khác nhau ở model đưa cho deepagent:

| `agent.model` | Nhánh | Model |
|---|---|---|
| `offline` | `ApiSkillAgent` | model giả lập, không cần key |
| `anthropic:claude-sonnet-4-5` (`<provider>:<model>`) | `ApiSkillAgent` | model LangChain, cần API key của provider |
| `api` | `ApiSkillAgent` | lấy `model:` trong SKILL.md (phải là tên LangChain) |
| `claude-cli:sonnet` (`claude-cli:<model>`) | `ClaudeCliSkillAgent` | `claude -p --model sonnet` (Claude Code đã đăng nhập, không cần key) |
| `claude-cli` | `ClaudeCliSkillAgent` | lấy `model:` trong SKILL.md; không có thì model mặc định của tài khoản |

Nhánh Claude CLI vẫn là deepagent: mỗi lượt của model là một lời gọi `claude -p` với tool của Claude Code bị tắt
(`--tools ""`) và `--json-schema` ép câu trả lời thành `{"text", "tool_calls"}`; deepagent chạy tool call qua
sandbox như nhánh API rồi gửi kết quả ở lượt sau (`skillops/claude_cli.py`: `ClaudeCli`, `ClaudeCliChatModel`).
Tham số trong `agent.options`: `cli_path` (mặc định `claude`), `cli_timeout_s` (600), `cli_args`, `cache_dir`
(cache lời gọi, eval lại không tốn thêm). Mỗi lượt là một tiến trình `claude`, nên chậm hơn API (vài giây/lượt);
model nhỏ (haiku) có thể bỏ qua skill và tự trả lời, nên dùng sonnet trở lên.

Skill chỉ định model và tool trong frontmatter SKILL.md (được đánh version cùng skill):

```yaml
---
name: phan-loai-van-ban
model: sonnet                       # dùng khi agent.model là "claude-cli" hoặc "api"
allowed-tools: read_file execute    # hoặc tên của Claude Code: Read Grep Bash(python:*)
---
```

`allowed-tools` giới hạn tool deepagent đưa cho model ở **cả hai nhánh** (`read_file` luôn có để đọc SKILL.md);
tool call tới tool khác bị trả lỗi, không chạy. Không khai báo: mọi tool của deepagent (`ls`, `read_file`,
`write_file`, `edit_file`, `delete`, `glob`, `grep`, `execute`, `task`).

### Agent riêng của skill: kế thừa `skillops.BaseAgent`

Mọi agent trong skillops kế thừa lớp gốc `skillops.BaseAgent`. Agent mặc định là `SkillAgent`: mỗi mẫu goldset là
một câu text đưa cho deepagent, chạy script trong sandbox. Có skill không hợp kiểu đó, ví dụ skill đối soát đọc
cả SRS lẫn source code. Khi đó dev viết agent riêng bằng cách **kế thừa `BaseAgent` và hiện thực một hàm
`predict`**, giống cách người deploy kế thừa `SkillAPI`:

```python
# skills/v2/doi-soat-yeu-cau/scripts/doi_soat_agent.py
from skillops.agent import BaseAgent, Prediction


class DoiSoatAgent(BaseAgent):
    def predict(self, text: str) -> dict | str | Prediction:
        ds = self.load_script("doisoat.py")        # script CỦA VERSION NÀY
        ...
        return {"status": "Khớp", "evidence": [...]}
```

```yaml
agent:
  class: scripts/doi_soat_agent.py:DoiSoatAgent   # file TRONG thư mục skill, lớp kế thừa BaseAgent
  model: ${SKILL_MODEL:-claude-cli:sonnet}
  options:                                        # tham số tự do; đường dẫn tương đối theo thư mục YAML
    replay: data/replay.json
```

- `predict` trả `dict` (output JSON), `str` (câu trả lời, base tách JSON nếu `output: json`) hoặc
  `Prediction(value, steps)`. `invoke` là phần base, không được ghi đè: đo thời gian, dựng `AgentResult`, ghi log
  như nhau cho mọi agent, nên eval và serve không phân biệt agent mặc định hay agent riêng.
- Lớp con có sẵn `skill_dir`, `config`, `root`, `options`, `option_path(key)` và `load_script("file.py")`.
- skillops gọi `Lop(skill_dir, agent_config, root=<thư mục YAML>)`. Lớp không kế thừa `BaseAgent` bị từ chối.
- File nằm trong thư mục skill (đặt trong `scripts/` theo [đặc tả Agent Skills](https://agentskills.io/specification))
  nên được register, đánh version và kiểm digest cùng skill; prod chạy đúng code đã eval. Mỗi version được nạp
  thành module riêng, v1 và v2 cùng tên file không lẫn nhau.
- `class` và `options` được ghi vào tag `agent` như các trường khác.
- Ví dụ đầy đủ: [examples/doi-soat-yeu-cau](../examples/doi-soat-yeu-cau/README.md).

## 8. Bàn giao cho người deploy

Bàn giao chỉ là **tên skill + version** trong Skill Registry. Không gửi file nào: người deploy không cần
`skillops.yaml`, goldset, scorer hay thư mục `skills/`. Trước khi bàn giao version `n`:

- [ ] `skillops eval --version n` đã chạy (version có tag metric, `eval_run_id`, `agent`), và
      `skillops promote --version n` đã đưa `n` lên `@prod`. Version thiếu tag `agent` thì `deploy` từ chối.
- [ ] Thay đổi của skill, goldset, scorer, `skillops.yaml` đã được commit (để eval lại được về sau).
- [ ] Đổi **định dạng đầu ra** của skill (trường JSON, ví dụ `don_vi`, `ly_do`) thì báo người deploy: lớp API của
      các project đọc các trường này.
- [ ] Gửi tên skill và số version `n` (và link run `eval_run_id` trên MLflow nếu cần).
- [ ] `skill.name` dùng được làm đường dẫn trên gateway (chữ thường, số, `-`, `_`): client sẽ gọi
      `/<skill.name>/...` trên gateway của project.

Người deploy chọn **project** để deploy skill vào và **cách đóng gói API** cho từng project; người phát triển
không cần biết hạ tầng đó.

## 9. File config của skill (skillops.yaml)

Mỗi skill có một file YAML (`skillops.yaml`) do **người phát triển** giữ, ở thư mục làm việc của mình (ví dụ:
`examples/phan-loai-van-ban/phat-trien-skill/`). Người deploy **không dùng** file này: họ có file project riêng
([Ship lên prod](ship-len-prod.md#2-project-file-config-và-gateway-riêng)), skill lấy từ kho theo tên + version.
Đường dẫn tương đối tính theo **thư mục chứa file YAML**. Giá trị `${VAR}` / `${VAR:-mặc định}` được nội suy từ
biến môi trường; trước đó skillops nạp `.env` (không ghi đè biến đã có): `.env` cạnh file YAML, không có thì tìm
từ thư mục hiện tại đi lên.

| Mục | Nội dung | Chi tiết |
|---|---|---|
| `mlflow` | Tracking server, experiment, biến môi trường cho mlflow/boto | dưới đây |
| `skill` | Tên skill trong kho (người deploy dùng đúng tên này, cũng là tiền tố đường dẫn trên gateway), alias mà promote gắn | dưới đây |
| `agent` | Model, system prompt, timeout script, kiểu output; `eval --version` ghi vào tag `agent` của version | [Dùng model thật](#7-dùng-model-thật) |
| `eval` | Goldset, scorer, gate, compare_metric | [Eval](#3-eval) |
| `log` | Mức log, định dạng | [Chuẩn log](chuan-log.md) |

```yaml
mlflow:
  tracking_uri: ${MLFLOW_TRACKING_URI:-http://localhost:5001}
  experiment: skill-phan-loai-van-ban
  env:                                   # tùy chọn: biến cho mlflow/boto, đặt vào môi trường khi chạy
    MLFLOW_S3_ENDPOINT_URL: ${MLFLOW_S3_ENDPOINT_URL:-http://localhost:9000}

skill:
  name: phan-loai-van-ban                # tên trong Skill Registry (bắt buộc)
  alias: prod                            # alias mà promote gắn khi đạt gate (mặc định prod)

agent:                                   # agent dùng khi eval; prod chạy đúng agent này (tag `agent`)
  model: ${SKILL_MODEL:-claude-cli:sonnet}   # claude-cli:<model> | offline | "<provider>:<model>" của LangChain
  system_prompt: "Bạn là trợ lý văn thư. ..."
  script_timeout_s: 30
  output: json                           # json: tách JSON trong câu trả lời; text: giữ nguyên
  # class: scripts/agent.py:Lop          # tùy chọn: agent riêng kế thừa skillops.BaseAgent (mục 7)
  options:                               # tham số tự do, ghi vào tag `agent` cùng model
    cache_dir: .llm_cache                # nhánh claude-cli: cache lời gọi claude -p
    cli_timeout_s: 180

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
    accuracy: 0.70
    valid_json_rate: 1.0
  compare_metric: accuracy               # bản mới thấp hơn bản đang mang alias thì giữ bản cũ
  log_source: true                       # eval local: lưu thư mục skill đã eval vào run (skill_src/)
  log_dataset: true                      # lưu goldset vào run (eval/dataset/); deploy lấy vài câu smoke test
  trace: false                           # true: mỗi mẫu một trace (MLflow Tracing, tab Traces của run)

log:
  level: ${LOG_LEVEL:-INFO}
  format: ${LOG_FORMAT:-text}
```

Config được kiểm ngay lúc nạp, lỗi báo rõ ràng: thiếu `skill.name` / `eval.dataset`, mục hoặc khóa lạ, scorer
`type` lạ, tên scorer trùng, `gate` hoặc `compare_metric` tham chiếu metric không có scorer nào sinh ra. Config của
skill **không có** mục `api` hay `deploy` (có thì báo lỗi chỉ sang file project): đóng gói API, deploy vào đâu,
theo chiến lược nào là việc của người deploy.

`.env` chỉ giữ thông tin kết nối và secret (`MLFLOW_TRACKING_URI`, `MLFLOW_S3_ENDPOINT_URL`,
`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `SKILL_MODEL`, API key của model, `LOG_LEVEL`, `LOG_FORMAT`), xem
`.env.example`. Mọi thứ khác nằm trong YAML.
