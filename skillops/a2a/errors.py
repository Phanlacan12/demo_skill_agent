"""Lỗi nghiệp vụ của agent -> ErrorDocument (`ar.error.v1`, khe `errorOutput`).

Mã theo hợp đồng A2A v1: `errorCode` (loại), `messageCode` (INPUT-00x, AGT-00x,
MASK-001, TASK-400…), `stage` (read | score | write), `retryable`, `deleteOriginal`,
`userAction` (việc người dùng cần làm), `usage` (token đã tốn trước khi lỗi).
"""

from __future__ import annotations

from typing import Any

from skillops.a2a import ERROR_SCHEMA
from skillops.a2a.usage import Usage

MAX_DETAIL = 500


class AgentError(Exception):
    """Lỗi có mã của hợp đồng; agent ném ra, skillops ghi error.json và báo FAILED."""

    def __init__(
        self,
        code: str,
        message_code: str,
        stage: str,
        detail: str,
        **flags: Any,
    ) -> None:
        """flags: retryable, delete_original (bool), user_action (dict)."""
        super().__init__(detail)
        self.code = code
        self.message_code = message_code
        self.stage = stage
        self.detail = detail[:MAX_DETAIL]
        self.retryable = bool(flags.get("retryable", False))
        self.delete_original = bool(flags.get("delete_original", False))
        self.user_action: dict[str, Any] | None = flags.get("user_action")
        self.usage: Usage | None = None

    def to_document(self) -> dict[str, Any]:
        """ErrorDocument; có `usage` khi đã gọi LLM (kể cả chỉ có lần lỗi)."""
        doc: dict[str, Any] = {
            "schema": ERROR_SCHEMA,
            "errorCode": self.code,
            "messageCode": self.message_code,
            "stage": self.stage,
            "retryable": self.retryable,
            "deleteOriginal": self.delete_original,
            "detail": self.detail,
        }
        if self.user_action:
            doc["userAction"] = self.user_action
        if self.usage is not None and not self.usage.empty:
            doc["usage"] = self.usage.to_dict()
        return doc


def internal(detail: str, *, retryable: bool = False) -> AgentError:
    """Lỗi nội bộ của agent (AGT-001), không lộ chi tiết kỹ thuật."""
    return AgentError("internal", "AGT-001", "score", detail, retryable=retryable)


def invalid_command(detail: str) -> AgentError:
    """Lệnh ar.run.v1 thiếu / sai phần agent cần (TASK-400)."""
    return AgentError("invalid_command", "TASK-400", "score", detail)


def input_invalid(code: str, detail: str, **flags: Any) -> AgentError:
    """Đầu vào không dùng được: INPUT-001 thiếu, 002 cỡ / sha256, 003 không tải
    được, 004 gói nén vi phạm."""
    return AgentError("input_invalid", code, "read", detail, **flags)


def replace_input(input_key: str, title: str, detail: str) -> dict[str, Any]:
    """userAction: người chạy thay tệp ở ô `input_key` rồi chạy lại."""
    return {
        "kind": "replace_input",
        "actor": "runner",
        "inputKey": input_key,
        "title": title,
        "detail": detail,
    }


def need_ai_key(detail: str) -> AgentError:
    """Lệnh không mang kết nối AI dùng được (directLlm / credential): AGT-004."""
    return AgentError(
        "invalid_command",
        "AGT-004",
        "score",
        detail,
        user_action={
            "kind": "contact_admin",
            "actor": "runner",
            "title": "Chọn kết nối AI có khoá API",
            "detail": (
                "Agent này tự gọi mô hình AI bằng khoá API của kết nối AI bạn chọn "
                "(không qua LLM gateway). Chọn kết nối loại Anthropic API hoặc "
                "Claude CLI có lưu khoá / token rồi chạy lại; nếu chưa có, khai ở "
                "Cấu hình AI › Nhà cung cấp AI."
            ),
        },
    )


def bad_ai_key(detail: str) -> AgentError:
    """Nhà cung cấp từ chối khoá của kết nối AI (401 / 403): AGT-003."""
    return AgentError(
        "provider_not_allowed",
        "AGT-003",
        "score",
        detail,
        user_action={
            "kind": "contact_admin",
            "actor": "runner",
            "title": "Kiểm tra khoá API của kết nối AI",
            "detail": (
                "Nhà cung cấp AI từ chối khoá API của kết nối AI đã chọn. Cập nhật "
                "khoá ở Cấu hình AI rồi chạy lại."
            ),
        },
    )


def secret_document(detail: str) -> AgentError:
    """Tài liệu mang nhãn MẬT: MASK-001, nền tảng xoá bản gốc."""
    return AgentError(
        "secret_document", "MASK-001", "read", detail, delete_original=True
    )
