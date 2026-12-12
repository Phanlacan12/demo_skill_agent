"""Agent A2A của skill phân loại văn bản đến, theo hợp đồng Agent Review `agent-a2a/v1` 1.8.0
(A2A 1.0, extension `urn:agent-review:review:v1`). Gọi LLM theo cách 2 (`llmAccess.modes: [direct]`, API B5):
agent tự gọi Anthropic Messages API bằng khoá của kết nối AI người chạy, nền tảng mã hoá giao trong
`directLlm.credential`. Không dùng LLM gateway (B4).

Lớp (phụ thuộc chỉ hướng vào trong), cùng cách chia với agent mẫu agent-urd-sample:
  domain.py          nghiệp vụ thuần: lỗi ar.error.v1, ItemResult, ResultDocument, báo cáo
  reader.py          bytes tệp đầu vào → văn bản (docx / md / txt), nhận dạng theo nội dung
  application.py     use case ClassifyDocs + cổng (ObjectIO, ModelFactory, Progress)
  infrastructure.py  URL ký sẵn (E1, E2), push notification (P3), khoá RSA mở phong bì (DirectKey)
  llm.py             B5: dựng ChatAnthropic từ directLlm cho deepagents, phân loại lỗi nhà cung cấp
  protocol.py        A0–A4: Agent Card, /health, JSON-RPC SendMessage / GetTask / CancelTask
  ../../agent/app.py gốc ghép: đọc môi trường + card + skill đóng sẵn, nối các lớp
"""

EXT = "urn:agent-review:review:v1"
