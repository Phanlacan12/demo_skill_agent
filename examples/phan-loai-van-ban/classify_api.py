"""API của ví dụ: kế thừa SkillAPI của skillops, chỉ đổi route gọi skill và response.

Phần base (lifespan nạp @prod, request_id, /health, /admin/reload) do skillops lo.
Chạy bằng lệnh của skillops:

    skillops --config skillops.yaml serve
"""

from typing import Any

from pydantic import BaseModel

from skillops.api import SkillAPI


class ClassifyResponse(BaseModel):
    """Response của /v1/classify."""

    don_vi: str | None
    ly_do: str
    skill_version: int


class ClassifyAPI(SkillAPI):
    """POST /v1/classify: {"text"} -> {"don_vi", "ly_do", "skill_version"}."""

    title = "Skill API: phân loại văn bản"
    invoke_path = "/v1/classify"
    response_model = ClassifyResponse

    def to_response(self, result: dict[str, Any]) -> ClassifyResponse:
        """Lấy don_vi, ly_do từ output JSON; agent không trả JSON thì trả nguyên văn."""
        out = result["output"] or {}
        return ClassifyResponse(
            don_vi=out.get("don_vi"),
            ly_do=str(out.get("ly_do", result["raw"])),
            skill_version=result["skill_version"],
        )
