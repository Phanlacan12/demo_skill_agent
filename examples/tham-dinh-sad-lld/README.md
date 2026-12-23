# Ví dụ: agent thẩm định SAD / LLD / Sizing theo chuẩn A2A

Skill `doc-audit` (checklist C4 96 tiêu chí: SAD 44, LLD 32, Sizing 13, đối chiếu liên tài liệu 7; pipeline LangGraph)
đóng gói thành **một service agent** theo hợp đồng `agent-a2a/v1` 1.10.0. BE của nền tảng quản lý văn bản chỉ biết một
địa chỉ và một agent `doc-audit@0.2.0`; các bản build, canary, rollback nằm sau gateway.

```
BE ──A0 health / A1 card / A2–A4 /a2a──▶ gateway :8020 /doc-audit/0.2.0/ ──▶ bản build stable
                                                  (nội bộ)                └─▶ bản canary x%
```

Nguồn: `source_skill/doc-audit-skill.7z`, giải nén ở `source_skill/doc-audit-skill/` (bản gốc, giữ nguyên để so sánh).
Bản trong [phat-trien-skill/skills/v1/doc-audit](phat-trien-skill/skills/v1/doc-audit) là bản gốc cộng ba thay đổi:

| Thay đổi | Vì sao |
|---|---|
| `scripts/doc_audit_agent.py` (mới): `DocAuditAgent.review(ctx)` | skillops gọi cho mỗi lệnh của BE |
| `a2a/agent-card.yaml` (mới): tách từ khối card trong SKILL.md | Card gốc sai hợp đồng ở 3 chỗ: `requirement: optional`, `askGranularity: batch`, `masking.by: none` (sửa thành `recommended`, `criterion`, `agent` + `kinds: []`); thêm khe `artifact-2` |
| `scripts/src/agents/{nodes,llm}.py`: `state["llm_run"]` (`RunLlm`) | Pipeline gốc lấy LLM từ `Settings` toàn cục; service cần LLM **của từng lệnh** (khoá, model của `directLlm`), hai lượt chạy song song. Không có `llm_run` thì chạy như cũ: `run_audit.py` cho kết quả giống hệt bản gốc |

## Một lượt chạy

| Bước | Ai làm | Việc |
|---|---|---|
| Đọc | Python | `parse_document` (SAD, LLD: .docx / .pdf / .md), `parse_sizing` (.xlsx / .docx), `waivers.yaml` của lệnh |
| Đọc hình | AI (chỉ `anthropic_api`) | Sơ đồ C4 / deployment thành text; `claude_cli` không gửi được ảnh, hình được ghi là "chưa đọc" |
| Deterministic | Python | 19 tiêu chí: section bắt buộc, tính lại TPS / CPU / RAM / lưu trữ từ tham số sizing |
| Chấm | 4 reviewer song song | sad, lld, sizing, cross; tối đa 20 tiêu chí mỗi lời gọi, code kiểm trích dẫn với nguyên văn |
| Tổng hợp | Python + 1 lời gọi AI | Ngoại lệ, verdict PASS / PASS_WITH_CONDITIONS / FAIL, tóm tắt điều hành |

| Skill | `ItemResult.verdict` | Kèm theo |
|---|---|---|
| PASS | `pass` | `evidence` (`citationValid` = code tìm thấy trích dẫn) |
| FAIL, MISSING | `fail` | `evidence`, `fixSuggestion` (khuyến nghị của checklist); `redLight` nếu lỗi còn hiệu lực mức critical |
| NA | `na` | `reason` |
| NEEDS_REVIEW | `needs_human` | `needsHumanDetail` (cờ: `evidence_unverified`, `agent_error`, …) |
| thiếu tài liệu cần cho tiêu chí | `not_reviewed` | `missingInputs` (`sad` / `lld` / `sizing`) |
| chạy `khong-llm` | `not_evaluated` | `reason` |

`evidenceGrade`: A do code kết luận, B có trích dẫn đã kiểm, C còn lại.

**Lệnh của BE:** ô `sad` (bắt buộc, ô `subject` duy nhất của card), `lld`, `sizing` (nên có, `reference`), `waivers` (yaml, tuỳ chọn); tuỳ chọn `ma-du-an` (bắt buộc),
`ky` (`YYYY-H1|H2`, mặc định kỳ hiện tại), `khong-llm`. Khe: `result`, `artifact-1` (báo cáo .md), `artifact-2`
(AuditReport .json: verdict chung, điểm tuân thủ, sizing tính lại). AI dùng kết nối của người chạy (`directLlm`:
`anthropic_api` hoặc `claude_cli`); mọi vai (chấm, đọc lướt, đọc hình) dùng đúng model của kết nối.

Card ghi rõ các yêu cầu này trong `description` của từng ô (BE hiện dưới ô nhập). Agent loại động phải có
đúng một ô tệp `purpose: subject` (BE từ chối khai báo khác; `check_declaration` của skillops kiểm luật này lúc
register): ô đó là `sad`. Hợp đồng không có mức `optional` (waivers khai `recommended`), cũng không có `pattern` cho
tuỳ chọn: các luật đó agent kiểm lúc chạy.

Lỗi: thiếu SAD → `INPUT-001`; tệp hỏng / sai định dạng / waivers sai hoặc của dự án khác → `INPUT-002`
(kèm ô cần thay); thiếu hoặc sai `ma-du-an`, `ky` → `TASK-400`; lệnh không có kết nối AI mà không bật `khong-llm` →
`AGT-004`; nhà cung cấp từ chối khoá → `AGT-003`; mọi lời gọi AI đều lỗi → `AGT-001` (retryable).

## Cài

```bash
pip install -e ".[api,deploy]" && pip install -r examples/tham-dinh-sad-lld/requirements.txt
docker compose up -d          # MLflow + Redis
```

## Người phát triển skill

```bash
cd examples/tham-dinh-sad-lld/kiem-thu
python so_sanh_ban_cu.py baseline     # bản gốc run_audit.py, claude_cli, 2 lần (tài liệu khai ở tai_lieu.yaml)
python so_sanh_ban_cu.py agent        # agent, đúng đường A2A, cùng model
python so_sanh_ban_cu.py bao-cao      # chỉ số + bảng chênh từng tiêu chí
python so_sanh_ban_cu.py goldset      # verdict bản gốc -> phat-trien-skill/data/goldset.jsonl
cd ../phat-trien-skill
skillops --config skillops.yaml all --skill skills/v1/doc-audit    # register + eval + promote
skillops --config skillops.yaml serve                              # thử một agent, không qua gateway
```

Sửa [a2a/agent-card.yaml](phat-trien-skill/skills/v1/doc-audit/a2a/agent-card.yaml) là đổi khai báo: tăng `version`,
`agentVersion` trong card và `agent_version` trong file project, BE đăng ký phiên bản mới.

## Người deploy

```bash
cd examples/tham-dinh-sad-lld/trien-khai
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out agent-llm.pem
export DOC_A2A_KEY=$(openssl rand -hex 24)                     # X-API-Key giao cho BE
export DOC_LLM_PRIVATE_KEY_FILE=agent-llm.pem
claude auth status                                             # llm: agent cần claude đã đăng nhập trên máy này
skillops --project tham-dinh.yaml gateway                      # terminal riêng
skillops --project tham-dinh.yaml deploy --skill doc-audit     # hoặc --strategy canary
skillops --project tham-dinh.yaml status
```

BE đăng ký `http://<gateway>:8020/doc-audit/0.2.0/` với `X-API-Key` ở trên.

**Một gateway, hai agent.** [tham-dinh.yaml](trien-khai/tham-dinh.yaml) phục vụ cả `urd-audit` của
[examples/tham-dinh-urd](../tham-dinh-urd) trên cùng gateway `:8020`, nên một tunnel ngrok (một domain) đủ cho cả hai:
`<domain>/doc-audit/0.2.0/` (khoá `DOC_A2A_KEY`) và `<domain>/urd-audit/0.1.0/` (khoá `URD_A2A_KEY`, giữ đúng địa chỉ BE
đã đăng ký ở gateway `:8011` cũ của URD, cùng khoá RSA nên `keyId` trong card không đổi). `public_ngrok.sh` deploy mọi
skill trong file project và kiểm từng địa chỉ; [ngrok-policy.yml](trien-khai/ngrok-policy.yml) mở `/doc-audit/` và
`/urd-audit/`. Smoke của URD: [smoke/urd-lenh-cli.yaml](trien-khai/smoke/urd-lenh-cli.yaml).

**AI của mỗi lượt** (`skills.doc-audit.a2a.llm` trong file project):

| `llm` | AI | BE phải gửi | Smoke khi deploy |
|---|---|---|---|
| `agent` (mặc định của [tham-dinh.yaml](trien-khai/tham-dinh.yaml), `DOC_LLM_MODE`) | Model của agent đã register: `claude-cli:claude-sonnet-5-5` = `ClaudeCliChatModel` ([skillops/claude_cli.py](../../skillops/claude_cli.py)) với đăng nhập `claude` của máy chạy agent | Không cần kết nối AI; `directLlm` nếu có bị bỏ qua | [smoke/lenh-cli.yaml](trien-khai/smoke/lenh-cli.yaml), gọi Claude thật |
| `direct` | `directLlm` của từng lệnh (khoá của người chạy) | Kết nối Anthropic API hoặc Claude CLI có khoá / token | [smoke/lenh-1.yaml](trien-khai/smoke/lenh-1.yaml), cần `SMOKE_ANTHROPIC_KEY` |

Ở chế độ `agent`, service tắt cache câu trả lời của người viết skill (`agent.options.cache_dir`): mỗi lượt gọi Claude
thật, không lưu nguyên văn tài liệu; `ItemResult.model` ghi model của agent. Card vẫn khai `llmAccess: direct` (hợp
đồng chưa có cách khai "agent tự lo AI"), nên một số mục B5 của bộ kiểm hợp đồng (thiếu kết nối AI → `AGT-004`) không
áp dụng cho chế độ này. Mọi lượt dùng chung gói Claude của tài khoản đăng nhập trên máy: hạn mức của gói là hạn mức
của cả service.

| File project | Gateway | Địa chỉ BE | Khi deploy |
|---|---|---|---|
| [tham-dinh.yaml](trien-khai/tham-dinh.yaml) | `:8020` | `/doc-audit/0.2.0/` | Chạy thử một lệnh với Claude CLI của máy (`llm: agent`) |
| [thu-nghiem.yaml](trien-khai/thu-nghiem.yaml) | `:8021` | `/doc-audit/0.0.1/` | Chỉ kiểm health + card, không cần khoá AI |

Deploy từ chối version chưa eval chính thức (`deploy.refused`). Ngrok: `bash trien-khai/public_ngrok.sh [file project]`,
`... stop`; chỉ `/doc-audit/` được mở ([ngrok-policy.yml](trien-khai/ngrok-policy.yml)). Script dừng nếu đã có ngrok
khác giữ `localhost:4040` (VD tunnel của agent URD), vì nó đọc địa chỉ công khai từ đó.

## Kiểm thử

| Tầng | Lệnh | Cần |
|---|---|---|
| Agent, offline | `pytest tests/test_doc_audit_agent.py` | — |
| Giao thức BE, một tiến trình agent | `pytest tests/test_a2a_conformance.py -k doc_audit` | — |
| Structured output của `claude -p` | `pytest tests/test_claude_cli.py` | — |
| Qua gateway đang chạy | `DOC_A2A_KEY=... python kiem-thu/kiem_gateway.py --url http://localhost:8021/doc-audit/0.0.1` | gateway + deploy |
| So với bản gốc | `python kiem-thu/so_sanh_ban_cu.py ...` | `claude` đã đăng nhập, tài liệu dự án |

`kiem_gateway.py` đóng vai BE: bộ kiểm hợp đồng (A0–A4, ERR, P3, E1, E2, B5) rồi một lượt đủ 3 tài liệu, AI giả
([fake_anthropic_doc.py](kiem-thu/fake_anthropic_doc.py), structured output qua `output_config.format`).

### So với bản gốc (GenSlide, claude-sonnet-5-5 qua `claude -p`)

| Chỉ số | Giá trị |
|---|---|
| Bản gốc tự khớp giữa 2 lần chạy | 0,93 (critical / high 0,95) |
| Agent khớp bản gốc | 0,95 (critical / high 0,95) |
| Lật pass ↔ fail mức critical / high | 1 (`SAD-HA-01`) |
| Kết luận chung | FAIL / FAIL |

Điểm cao nghĩa là *không chênh bản gốc*, chưa phải *chấm đúng*: chưa có nhãn của người thẩm định. Agent gọi `claude -p`
với cùng cờ cách ly như bản gốc (`--setting-sources ""`, `--strict-mcp-config`, tắt hook); lần chạy không cách ly khớp
0,90. Một ca, một lần chạy agent: con số còn dao động.
