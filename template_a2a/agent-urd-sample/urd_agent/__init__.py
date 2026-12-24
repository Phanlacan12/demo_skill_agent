"""agent-urd-sample — agent mẫu theo hợp đồng A2A agent-a2a/v1 1.8.0 và llm-gateway/v1
1.1.0 (agent-review/nguon/hop-dong/).

Lớp (phụ thuộc chỉ hướng vào trong):
  domain.py          nghiệp vụ thuần: cấu trúc mục URD, đối chiếu biểu mẫu, hạng căn
                     cứ / độ tin cậy, kết quả, báo cáo
  application.py     use case ReviewUrd + cổng (ObjectIO, RepoFetcher, Progress)
  infrastructure.py  hiện thực cổng: URL ký sẵn (S3), git, push notification
  a2a.py             giao tiếp A2A: Agent Card (agent-card.yaml /
                     agent-card-gateway.yaml), JSON-RPC, task
  ../app.py          gốc ghép (composition root): đọc env + YAML, nối các lớp
"""

EXT = "urn:agent-review:review:v1"
