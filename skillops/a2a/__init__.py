"""Agent A2A theo hợp đồng Agent Review `agent-a2a/v1` (docs/chuan-hoa-a2a.md).

Các module:

    contract/a2a.schema.json  schema của hợp đồng (1.10.0), kèm trong gói
    schema.py    kiểm tài liệu theo schema (ContractSchema)
    errors.py    lỗi nghiệp vụ -> ErrorDocument (ar.error.v1)
    usage.py     usage LLM theo model (Usage)
    command.py   đọc lệnh ar.run.v1 (RunCommand)
    card.py      Agent Card và phần khai báo (AgentCard)
    core.py      task, hàng task, SendMessage / GetTask / CancelTask (A2ACore)
    io.py        URL ký sẵn, lấy kho mã, push notification
    server.py    JSON-RPC của một deployment (create_app)

Lõi (`core.py`) không biết kiểu truyền: JSON-RPC (server.py, theo template) và gRPC
(gateway của project) cùng gọi nó.
"""

EXT = "urn:agent-review:review:v1"
RUN_SCHEMA = "ar.run.v1"
ERROR_SCHEMA = "ar.error.v1"
CONTRACT_VERSION = "1.10.0"

__all__ = ["CONTRACT_VERSION", "ERROR_SCHEMA", "EXT", "RUN_SCHEMA"]
