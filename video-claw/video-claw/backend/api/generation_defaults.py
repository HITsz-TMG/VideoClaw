"""全局生成配置的解析与权限收口。

非管理员不能通过请求参数改写生成配置：创建项目时使用 config.yaml 的
models/generation 快照；阶段执行与干预时剥离生成字段，让会话 meta 生效；
Pipeline 创建任务时按管线语义套用全局默认。

管理员保留请求值优先的既有行为。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable

from config import settings

# 会话 meta / 项目请求 / 阶段请求中属于“生成配置”的字段。
GENERATION_CONFIG_KEYS = frozenset(
    {
        "style",
        "video_ratio",
        "video_resolution",
        "video_duration",
        "video_fps",
        "video_short_edge",
        "video_generation_mode",
        "video_dispatch_mode",
        "video_profile_id",
        "enable_concurrency",
        "llm_model",
        "vlm_model",
        "image_t2i_model",
        "image_it2i_model",
        "video_model",
        "video_first_frame_model",
        "video_start_end_model",
        "video_reference_model",
    }
)

# 普通成员可在开始页修改的生成配置；其余字段（模型、时长、FPS、调度/资源池）
# 只能使用管理员保存的全局值。
USER_EDITABLE_GENERATION_KEYS = frozenset(
    {
        "style",
        "video_ratio",
        "video_resolution",
        "video_generation_mode",
        "enable_concurrency",
    }
)

_VIDEO_MODE_FIELD = {
    "first_frame": "VIDEO_FIRST_FRAME_MODEL",
    "start_end_frame": "VIDEO_START_END_MODEL",
    "reference": "VIDEO_REFERENCE_MODEL",
}


def _attr(name: str, default: Any = None) -> Any:
    value = getattr(settings, name, default)
    return default if value is None else value


def _as_bool(value: Any, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if not text:
            return default
        return text not in {"0", "false", "no", "off"}
    if value is None:
        return default
    return bool(value)


def _as_optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        if isinstance(value, bool):
            return None
        if isinstance(value, float) and not value.is_integer():
            return None
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def normalize_video_mode(value: Any) -> str:
    mode = str(value or "").strip()
    return mode if mode in _VIDEO_MODE_FIELD else "first_frame"


def normalize_dispatch_mode(value: Any) -> str:
    return "manual" if str(value or "").strip().lower() == "manual" else "auto"


def resolve_generation_defaults() -> Dict[str, Any]:
    """当前全局生成配置（管理员在设置页保存的 config.yaml 值）。"""
    mode = normalize_video_mode(_attr("VIDEO_GENERATION_MODE"))
    dispatch = normalize_dispatch_mode(_attr("VIDEO_DISPATCH_MODE", "auto"))
    video_model = ""
    if dispatch == "manual":
        video_model = str(_attr(_VIDEO_MODE_FIELD[mode], "") or "")

    defaults = {
        "llm_model": str(_attr("LLM_MODEL", "") or ""),
        "vlm_model": str(_attr("VLM_MODEL", "") or ""),
        "image_t2i_model": str(_attr("IMAGE_T2I_MODEL", "") or ""),
        "image_it2i_model": str(_attr("IMAGE_IT2I_MODEL", "") or ""),
        "video_first_frame_model": str(_attr("VIDEO_FIRST_FRAME_MODEL", "") or ""),
        "video_start_end_model": str(_attr("VIDEO_START_END_MODEL", "") or ""),
        "video_reference_model": str(_attr("VIDEO_REFERENCE_MODEL", "") or ""),
        "video_model": video_model,
        "style": _attr("STYLE", "realistic") or "realistic",
        "video_ratio": _attr("VIDEO_RATIO", "16:9") or "16:9",
        "video_resolution": _attr("VIDEO_RESOLUTION", "768P") or "768P",
        "video_duration": _as_optional_int(_attr("VIDEO_DURATION", None)),
        "video_fps": _as_optional_int(_attr("VIDEO_FPS", None)),
        "video_short_edge": None,
        "video_generation_mode": mode,
        "video_dispatch_mode": dispatch,
        "video_profile_id": _attr("VIDEO_PROFILE_ID", "") or "",
        "enable_concurrency": _as_bool(_attr("ENABLE_CONCURRENCY", True)),
    }
    if dispatch == "auto":
        # 与既有语义一致：auto 不落具体视频模型；manual 才由全局槽位解析。
        defaults["video_first_frame_model"] = ""
        defaults["video_start_end_model"] = ""
        defaults["video_reference_model"] = ""
        defaults["video_model"] = ""
    return defaults


def apply_generation_defaults_for_non_admin(
    values: Dict[str, Any],
    *,
    explicit_fields: Iterable[str] | None = None,
) -> Dict[str, Any]:
    """用全局配置覆盖非管理员请求中的生成字段。

    普通成员明确提交的五个可编辑字段保留；未提交时回退管理员默认值。
    模型、时长、FPS、调度与资源池始终使用全局值。
    """
    merged = dict(values)
    defaults = resolve_generation_defaults()
    explicit = set(explicit_fields or ())
    for key, value in defaults.items():
        if key in USER_EDITABLE_GENERATION_KEYS and key in explicit:
            continue
        merged[key] = value
    return merged


def strip_generation_fields(values: Any) -> Any:
    """移除请求载荷中的生成字段，避免非管理员在阶段执行/干预时覆盖会话快照。"""
    if not isinstance(values, dict):
        return values
    return {key: value for key, value in values.items() if key not in GENERATION_CONFIG_KEYS}


def apply_pipeline_generation_defaults(params: Dict[str, Any], pipeline: str) -> Dict[str, Any]:
    """按 Pipeline 语义套用全局生成配置。

    不同 Pipeline 的 image_model 语义不同：standard 用文生图，
    digital_human 用图生图；action_transfer 不需要图片模型。
    """
    merged = dict(params)
    dispatch = normalize_dispatch_mode(_attr("VIDEO_DISPATCH_MODE", "auto"))
    raw_root = getattr(settings, "CONFIG", None)
    raw_generation = raw_root.get("generation") if isinstance(raw_root, dict) else None
    if isinstance(raw_generation, dict) and "video_dispatch_mode" in raw_generation:
        merged["video_dispatch_mode"] = dispatch
    else:
        # Pipeline 历史默认是 manual；管理员未显式设置时保持请求默认，避免
        # 现有部署（未配置资源池）因自动调度不可用而无法创建任务。
        merged["video_dispatch_mode"] = normalize_dispatch_mode(
            merged.get("video_dispatch_mode") or "manual"
        )
    if not str(merged.get("video_ratio") or "").strip():
        merged["video_ratio"] = _attr("VIDEO_RATIO", "16:9") or "16:9"
    if not str(merged.get("video_resolution") or "").strip():
        merged["video_resolution"] = _attr("VIDEO_RESOLUTION", "768P") or "768P"
    profile_id = str(_attr("VIDEO_PROFILE_ID", "") or "")
    if profile_id:
        merged["video_profile_id"] = profile_id
    else:
        merged.pop("video_profile_id", None)
    duration = _as_optional_int(_attr("VIDEO_DURATION", None))
    if duration is not None:
        merged["duration"] = duration

    llm_model = str(_attr("LLM_MODEL", "") or "")
    if pipeline in {"standard", "digital_human"} or "llm_model" in merged:
        if llm_model:
            merged["llm_model"] = llm_model
        else:
            merged.pop("llm_model", None)

    if pipeline == "standard":
        image_model = str(_attr("IMAGE_T2I_MODEL", "") or "")
        video_field = "VIDEO_FIRST_FRAME_MODEL"
    elif pipeline == "digital_human":
        image_model = str(_attr("IMAGE_IT2I_MODEL", "") or "")
        video_field = "VIDEO_REFERENCE_MODEL"
    else:
        image_model = ""
        video_field = "VIDEO_REFERENCE_MODEL"

    if image_model:
        merged["image_model"] = image_model
    elif pipeline in {"standard", "digital_human"}:
        merged.pop("image_model", None)

    video_model = str(_attr(video_field, "") or "")
    if video_model:
        merged["video_model"] = video_model
    else:
        merged.pop("video_model", None)
    return merged


def validate_pipeline_generation_defaults(
    params: Dict[str, Any], pipeline: str, *, needs_video: bool
) -> None:
    """非管理员 Pipeline 任务的全局配置前置校验，缺失时返回明确中文错误。"""
    missing: list[str] = []
    if pipeline in {"standard", "digital_human"} and not str(params.get("llm_model") or "").strip():
        missing.append("llm_model")
    if pipeline == "standard" and not str(params.get("image_model") or "").strip():
        missing.append("image_model")
    if (
        pipeline == "digital_human"
        and str(params.get("mode") or "customize") == "customize"
        and not str(params.get("image_model") or "").strip()
    ):
        missing.append("image_model")
    if needs_video and normalize_dispatch_mode(params.get("video_dispatch_mode")) == "manual":
        if not str(params.get("video_model") or "").strip():
            missing.append("video_model")
    if missing:
        raise ValueError(
            "管理员尚未完成该 Pipeline 的生成配置：缺少 " + "、".join(missing)
        )
