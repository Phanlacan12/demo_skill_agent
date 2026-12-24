"""Cấu hình tập trung: model LLM, ngưỡng sizing, đường dẫn. Đọc từ biến môi trường /
file .env."""

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict

# Bản đóng gói skill: ROOT_DIR = <skill>/scripts, checklist ở <skill>/assets/checklists.
# Thư mục skill có thể chỉ đọc: kết quả (--out), cache (CACHE_DIR) và dữ liệu dự án
# (--projects-dir) do scripts/run_audit.py đặt ra thư mục làm việc.
ROOT_DIR = Path(__file__).resolve().parent.parent
SKILL_DIR = ROOT_DIR.parent
KB_DIR = Path(os.environ.get("DOC_AUDIT_KB_DIR") or SKILL_DIR / "assets")
RUNS_DIR = Path.cwd() / "runs"


class SizingThresholds(BaseModel):
    headroom_min: float = 0.30  # SIZ-HR-01
    cpu_util_warn: float = 0.70  # SIZ-HR-02
    ram_util_warn: float = 0.75  # SIZ-HR-02
    deviation_tolerance: float = 0.10  # SIZ-DEV-01: thiếu > 10% => HIGH
    overprovision_tolerance: float = 0.50  # SIZ-DEV-01: dư > 50% => LOW
    planning_years: int = 3  # SIZ-PLAN-01
    default_peak_factor: float = 3.0
    default_write_ratio: float = 0.3


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT_DIR / ".env",
        env_nested_delimiter="__",
        extra="ignore",
        # biến để trống (VD `LLM_EFFORT=`) -> dùng giá trị mặc định
        env_ignore_empty=True,
    )

    # anthropic | openai: gọi API (API key / profile `ant auth login`)
    # claude_cli: gọi `claude -p` bằng subscription Claude (Pro/Max) đã đăng nhập
    #             trong Claude Code. CHỈ dùng cho cá nhân thử nghiệm/sửa prompt — xem
    #             README mục "Dùng subscription".
    llm_provider: Literal["anthropic", "openai", "claude_cli"] = "anthropic"
    llm_model: str = "claude-sonnet-5-5"
    # Mức suy nghĩ của Claude (low|medium|high|xhigh|max). None = mặc định của model.
    llm_effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    # Chỉ áp dụng cho OpenAI. API Anthropic hiện tại từ chối temperature/top_p/top_k nên
    # không gửi.
    llm_temperature: float | None = None
    llm_max_tokens: int = (
        16_000  # gồm cả token suy nghĩ (adaptive thinking) -> đừng đặt quá thấp
    )
    # Giới hạn ký tự của MỘT tài liệu trong prompt (~2,5-3 ký tự/token với tiếng Việt).
    # 400k ký tự ~ 130-160k token: đủ cho SAD ~100 trang. Vượt giới hạn -> cắt theo
    # section, liệt kê phần bị lược, báo cáo cảnh báo và mọi kết luận MISSING của tài
    # liệu đó chuyển NEEDS_REVIEW. Giảm nếu dùng model/provider có context nhỏ.
    max_doc_chars: int = 400_000
    # Định tuyến tài liệu dài (> max_doc_chars): mỗi tiêu chí chỉ đọc các section liên
    # quan + mục lục (src/retrieval/router.py). Tắt -> cắt tài liệu, MISSING của tài
    # liệu đó chuyển NEEDS_REVIEW.
    routing: bool = True
    route_top_k: int = (
        8  # số section điểm cao nhất lấy cho mỗi tiêu chí (chưa kể section con)
    )
    route_criterion_chars: int = 40_000  # ngân sách nội dung cho MỘT tiêu chí
    route_batch_chars: int = (
        150_000  # ngân sách nội dung (hợp các tiêu chí) cho MỘT lời gọi LLM
    )
    toc_max_chars: int = 30_000  # mục lục quá dài thì chỉ giữ các cấp nông hơn
    # Model phụ, rẻ cho tài liệu dài: đọc lướt từng section (tóm tắt 1 dòng + trích sự
    # kiện có trích dẫn) và chọn section qua mục lục cho tiêu chí không khớp từ khoá
    # nào. Để trống: claude-haiku-5-5 với anthropic/claude_cli, model chính với openai.
    aux_llm_model: str | None = None
    aux_llm_effort: Literal["low", "medium", "high", "xhigh", "max"] | None = "low"
    # Ký tự mỗi lượt đọc lướt (~70k token): giữ prompt Haiku 5.5 dưới 100k token (trên
    # mức đó giá input gấp 5).
    notes_chunk_chars: int = 200_000
    # Đọc hình (sơ đồ C4, deployment, tuần tự...) bằng model vision, mô tả chèn vào text
    # section. Mặc định dùng model chính vì đọc sai sơ đồ dẫn tới kết luận sai; đặt
    # VISION_LLM_MODEL=claude-haiku-5-5 để rẻ hơn. Không áp dụng cho provider claude_cli
    # (không gửi được ảnh).
    figures: bool = True
    vision_llm_model: str | None = None
    vision_llm_effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    figures_max_per_doc: int = 300
    # EMF/WMF (Visio), TIFF, BMP -> PNG trước khi đọc: auto = LibreOffice, rồi Inkscape,
    # rồi trích bitmap nhúng trong EMF (Python thuần, không đọc được sơ đồ vector). none
    # = không chuyển.
    image_converter: Literal["auto", "libreoffice", "inkscape", "builtin", "none"] = (
        "auto"
    )
    soffice_path: str | None = None
    inkscape_path: str | None = None
    convert_width_px: int = 1600  # chiều (cạnh dài) ảnh PNG xuất từ sơ đồ vector
    convert_timeout_s: int = 120
    max_image_bytes: int = 5_000_000
    llm_router: bool = (
        True  # chọn section bằng model phụ cho tiêu chí route yếu (không khớp từ khoá)
    )
    router_toc_chars: int = (
        200_000  # mục lục kèm tóm tắt đưa cho model phụ khi chọn section
    )
    facts_max_chars: int = (
        60_000  # bảng sự kiện của MỘT tài liệu đưa cho agent đối chiếu
    )
    # Cache trên đĩa: tóm tắt/sự kiện theo nội dung từng section, lựa chọn section, và
    # câu trả lời của LLM theo (tiêu chí, prompt, model, nội dung đầu vào) -> chạy lại
    # khi tài liệu chỉ sửa vài section thì chỉ gọi LLM cho phần bị ảnh hưởng. Tắt dùng
    # lại câu trả lời: RESULT_CACHE=false hoặc --no-cache (eval luôn tắt).
    cache_dir: Path = (
        Path.cwd() / ".cache"
    )  # bản skill: theo thư mục làm việc (hoặc CACHE_DIR)
    result_cache: bool = True
    # Số tiêu chí tối đa trong một lời gọi LLM; agent có nhiều tiêu chí hơn được chia
    # batch chạy song song. Batch nhỏ: kết quả ổn định hơn, ít bị bỏ sót tiêu chí, nhưng
    # nhiều lời gọi hơn (tài liệu gửi lại mỗi batch).
    checklist_batch_size: int = 20
    # Prompt caching (provider anthropic): system prompt (giao thức + tiêu chí
    # checklist) giống nhau giữa các lần chạy -> phần đọc từ cache tính ~10% giá input.
    prompt_cache: bool = True

    claude_cli_path: str = "claude"
    claude_cli_timeout_s: int = 600

    anthropic_api_key: str | None = None
    openai_api_key: str | None = None
    openai_base_url: str | None = None

    mlflow_tracking_uri: str | None = None
    mlflow_experiment: str = "doc-audit-agent"

    sizing: SizingThresholds = SizingThresholds()


@lru_cache
def get_settings() -> Settings:
    return Settings()
