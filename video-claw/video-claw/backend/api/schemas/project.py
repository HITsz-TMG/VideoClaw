from typing import Any, Dict, List, Optional

from pydantic import BaseModel, field_validator

from core.language import normalize_language
from core.video_pool_selection import parse_strict_int


class ProjectStartRequest(BaseModel):
    idea: str
    file_path: Optional[str] = None
    # 剧本来源：idea=按灵感生成（默认）；upload=保真导入上传剧本
    script_source: Optional[str] = "idea"
    # 显式语言（zh/en）；缺省时由会话在首次阶段执行前统一推断并落库
    language: Optional[str] = None
    style: Optional[str] = None
    video_ratio: Optional[str] = "16:9"
    video_resolution: Optional[str] = "768P"
    video_duration: Optional[int] = None
    video_fps: Optional[int] = None
    video_short_edge: Optional[int] = None
    # 音频参考（可选）：透传至自定义视频模型 ref2va（audio_reference.audio_url）；
    # 未提供时行为与现状完全一致
    audio_reference_url: Optional[str] = None
    expand_idea: Optional[bool] = True
    llm_model: Optional[str] = None
    vlm_model: Optional[str] = None
    image_t2i_model: Optional[str] = None
    image_it2i_model: Optional[str] = None
    video_model: Optional[str] = None
    video_first_frame_model: Optional[str] = None
    video_start_end_model: Optional[str] = None
    video_reference_model: Optional[str] = None
    video_generation_mode: Optional[str] = "first_frame"
    # 资源池：缺省 auto；manual 只由高级入口显式设置，不因具体模型字段为空推断。
    video_dispatch_mode: Optional[str] = "auto"
    video_profile_id: Optional[str] = None
    enable_concurrency: Optional[bool] = True
    web_search: Optional[bool] = False
    episodes: Optional[int] = None
    # 每集目标时长（秒）：仅用户明确填写时传入；未传时由剧本标注/idea/默认值推导
    target_duration_seconds: Optional[int] = None

    @field_validator("target_duration_seconds", mode="before")
    @classmethod
    def _validate_target_duration(cls, value: Any) -> Optional[int]:
        if value is None or value == "":
            return None
        try:
            parsed = int(float(value))
        except (TypeError, ValueError, OverflowError):
            raise ValueError("parameter_invalid: target_duration_seconds 必须为整数")
        if parsed < 5 or parsed > 120:
            raise ValueError("parameter_invalid: target_duration_seconds 必须在 5-120 之间")
        return parsed

    @field_validator("video_duration", "video_fps", "video_short_edge", mode="before")
    @classmethod
    def _validate_strict_video_integer(cls, value: Any) -> Optional[int]:
        if value is None:
            return None
        parsed = parse_strict_int(value)
        if parsed is None:
            raise ValueError("parameter_invalid: 必须为严格整数且位数受限")
        return parsed

    @field_validator("video_dispatch_mode")
    @classmethod
    def _validate_dispatch_mode(cls, value: Optional[str]) -> str:
        if value is None:
            return "auto"
        text = str(value).strip().lower()
        if text not in {"auto", "manual"}:
            raise ValueError("video_dispatch_mode 必须是 auto 或 manual")
        return text

    @field_validator("episodes")
    @classmethod
    def _validate_episodes(cls, value: Optional[int]) -> Optional[int]:
        if value is None:
            return None
        if isinstance(value, bool) or not 1 <= int(value) <= 2:
            raise ValueError("episodes 必须是 1 到 2 的整数")
        return int(value)

    @field_validator("language")
    @classmethod
    def _validate_language(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not str(value).strip():
            return None
        normalized = normalize_language(value)
        if not normalized:
            raise ValueError("language 必须是 zh 或 en")
        return normalized


class InterventionRequest(BaseModel):
    stage: str
    modifications: Dict[str, Any]


class CastReparseRetryRequest(BaseModel):
    attempt: int
    base_version: str


class CastReparseAcceptStaleRequest(BaseModel):
    accepted_attempt: int
    accepted_base_version: str


class CastReparseStopRequest(BaseModel):
    attempt: int | None = None
    base_version: str | None = None


class CastSuggestionApplyRequest(BaseModel):
    ids: List[str]
    base_version: str
