# Ví dụ: agent thẩm định URD theo chuẩn A2A

Skill `urd-audit` (checklist 59 tiêu chí, đối chiếu SRS) đóng gói thành **một service agent** theo hợp đồng
`agent-a2a/v1` 1.10.0. BE của nền tảng chỉ biết một địa chỉ và một agent `urd-audit@1.0.0`; các bản build,
canary, rollback nằm sau gateway.

```
BE ──A0 health / A1 card / A2–A4 /a2a──▶ gateway :8010 /urd-audit/1.0.0/ ──▶ bản build stable
                                                  (nội bộ)                └─▶ bản canary x%
```

## Một lượt chạy

`UrdAuditAgent.review(ctx)` ([urd_audit_agent.py](phat-trien-skill/skills/v1/urd-audit/scripts/urd_audit_agent.py)):

| Bước | Ai làm | Việc |
|---|---|---|
| 0 | Python | Đọc .docx (cả mã đánh số tự động của Word), kiểm chính tả |
| 1 | Python + 1 lời gọi AI | Gom bằng chứng cho 59 tiêu chí; AI ánh xạ mục tiêu / bước quy trình → yêu cầu |
| 2 | **Subagent song song** | 8 lô tiêu chí, mỗi lô một hội thoại AI độc lập, chạy cùng lúc tối đa 4 (`agent.options.subagents`) |
| 3 | Python | Báo cáo `.md` (`artifact-1`), checklist `.xlsx` (`artifact-2`) |

Luật cứng do code áp, không giao cho AI: tiêu chí "Nâng cấp" với SPDV mới là N/A; thiếu SRS hoặc cần tài liệu ngoài
phạm vi (chiến lược, PRD, URD bản trước) thì không được Đạt; nhóm G không được N/A. Câu trả lời sai định dạng được hỏi
lại 2 lần, vẫn sai thì tiêu chí đó là "cần người kiểm tra".

| Checklist | `ItemResult.verdict` | Kèm theo |
|---|---|---|
| Đạt | `pass` | `evidence` |
| Không đạt | `fail` | `evidence`, `fixSuggestion`; `redLight` nếu mức Chính |
| N/A | `na` | `reason` |
| Cần người kiểm tra | `needs_human` | `needsHumanDetail` |

`evidenceGrade` do code đối chiếu trích dẫn với tài liệu: A dẫn mã có thật, B trích nguyên văn / tên mục / số bảng có
thật, C không kiểm được.

**Lệnh của BE:** ô `urd` (.docx, bắt buộc), ô `srs` (.docx, khuyến nghị); tuỳ chọn `loai-spdv` (`moi` | `nang-cap`),
`san-pham`, `phien-ban`. AI dùng kết nối của người chạy (`directLlm`: `anthropic_api` hoặc `claude_cli`).

## Cài

```bash
pip install -e ".[api,deploy]" && pip install -r examples/tham-dinh-urd/requirements.txt
docker compose up -d          # MLflow + Redis
```

## Người phát triển skill

```bash
cd examples/tham-dinh-urd/phat-trien-skill
skillops --config skillops.yaml all --skill skills/v1/urd-audit    # register + eval + promote
skillops --config skillops.yaml serve                              # thử một agent, không qua gateway
```

Eval cần `data/goldset.jsonl`: dựng ở mục [So với skill bản md](#so-với-skill-bản-md).

Sửa [a2a/agent-card.yaml](phat-trien-skill/skills/v1/urd-audit/a2a/agent-card.yaml) là đổi khai báo: tăng `version`,
`agentVersion` trong card và `agent_version` trong file project, BE đăng ký phiên bản mới. Sửa phần khác của skill thì
BE không thấy gì.

## Người deploy

```bash
cd examples/tham-dinh-urd/trien-khai
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out agent-llm.pem
export URD_A2A_KEY=$(openssl rand -base64 32 | tr '+/' '-_' | tr -d '=')   # X-API-Key giao cho BE
export URD_LLM_PRIVATE_KEY_FILE=agent-llm.pem SMOKE_ANTHROPIC_KEY=...      # khoá AI cho lệnh chạy thử
skillops --project tham-dinh.yaml gateway                                  # chạy ở terminal riêng
skillops --project tham-dinh.yaml deploy --skill urd-audit                 # hoặc --strategy canary
skillops --project tham-dinh.yaml status
```

BE đăng ký `http://<gateway>:8010/urd-audit/1.0.0/` với `X-API-Key` ở trên.

| File project | Gateway | Địa chỉ BE | Khi deploy |
|---|---|---|---|
| [tham-dinh.yaml](trien-khai/tham-dinh.yaml) | `:8010` | `/urd-audit/1.0.0/` | Chạy thử một lệnh với AI thật, cần `SMOKE_ANTHROPIC_KEY` |
| [thu-nghiem.yaml](trien-khai/thu-nghiem.yaml) | `:8011` | `/urd-audit/0.1.0/` | Chỉ kiểm health + card, không cần khoá AI |

### Mở ra Internet bằng ngrok

```bash
ngrok config add-authtoken <token>      # một lần, token ở dashboard.ngrok.com
bash trien-khai/public_ngrok.sh         # in địa chỉ BE đăng ký; thêm tham-dinh.yaml để dùng project thật
bash trien-khai/public_ngrok.sh stop
```

Script sinh khoá lần đầu (`URD_A2A_KEY` ghi vào `.env`), ghi địa chỉ ngrok vào card. Chỉ `/urd-audit/` được mở; trang nội bộ
`/gateway/*` bị chặn ở ngrok ([ngrok-policy.yml](trien-khai/ngrok-policy.yml)).

## Kiểm thử

| Tầng | Lệnh | Cần |
|---|---|---|
| Agent, offline | `pytest tests/test_urd_audit_agent.py` | — |
| Giao thức BE | `pytest tests/test_a2a_conformance.py` | — |
| Service, canary | `python kiem-thu/chay_service.py` | MLflow, Redis |
| So với bản md | `python kiem-thu/so_sanh_ban_cu.py ...` | `claude` đã đăng nhập, tài liệu dự án |

**Giao thức:** [skillops/a2a/conformance.py](../../skillops/a2a/conformance.py) đóng vai BE, kiểm A0–A4, E1, E2, P3, B5 và
bảng mã lỗi của `template_a2a`. Cùng bộ kiểm chạy vào agent mẫu `agent-urd-sample`, một tiến trình URD, và gateway đang
canary 50%: kết quả phải như nhau.

### So với skill bản md

```bash
python kiem-thu/so_sanh_ban_cu.py baseline   # chạy source_skill/urd_audit bằng Claude Code, 2 lần mỗi ca
python kiem-thu/so_sanh_ban_cu.py agent      # agent trên cùng tài liệu, cùng model
python kiem-thu/so_sanh_ban_cu.py bao-cao    # chỉ số và bảng chênh từng tiêu chí
python kiem-thu/so_sanh_ban_cu.py goldset    # lấy verdict bản md làm đáp án cho eval
```

Điểm cao nghĩa là *không chênh bản md*, chưa phải *chấm đúng*: chưa có nhãn của người thẩm định. Tài liệu so sánh khai ở
[kiem-thu/tai_lieu.yaml](kiem-thu/tai_lieu.yaml), không commit.
