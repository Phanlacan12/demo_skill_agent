"""Đóng gói API của người deploy cho project van-thu: kế thừa SkillAPI của skillops.

Chỉ đổi route gọi skill và response; phần base (lifespan nạp đúng version,
request_id, /health, /admin/reload, heartbeat) do skillops lo. Khai báo trong
van-thu.yaml (`skills.phan-loai-van-ban.api.class`), chạy bằng lệnh của skillops:

    skillops --project van-thu.yaml deploy --skill phan-loai-van-ban
    skillops --project van-thu.yaml serve --skill phan-loai-van-ban   # thử 1 tiến trình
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
