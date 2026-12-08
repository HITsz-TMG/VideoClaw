"""新执行的选池策略：显式偏好、管理员推荐、first_ready 与不兼容分离。"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Iterable, Mapping, Optional, Sequence

MAX_STRICT_INT_DIGITS = 18
MAX_STRICT_INT_VALUE = 10 ** MAX_STRICT_INT_DIGITS - 1
INTEGER_PARAMETER_ALIASES = {
    "duration": ("duration", "video_duration"),
    "fps": ("fps", "video_fps"),
    "short_edge": ("short_edge", "video_short_edge"),
}

REASONS = (
    "none",
    "no_default",
    "default_not_ready",
    "default_incompatible",
    "no_ready_pool",
    "no_compatible_pool",
)


@dataclass(frozen=True)
class PoolChoice:
    profile_id: Optional[str]
    source: Optional[str]  # user/admin_default/first_ready
    recommendation_reason: str
    error: str  # "" / selected_pool_not_ready / no_ready_pool / no_compatible_pool


@dataclass(frozen=True)
class PreparedVideoContract:
    """执行快照里的固定池与有效参数；不写回会话的 video_*_model。"""

    profile_id: Optional[str]
    revision: int
    mode: str
    selection_source: Optional[str]
    recommendation_reason: str
    parameters: Mapping[str, object]
    contract: Mapping[str, object] = field(default_factory=dict)

    def to_snapshot(self) -> dict:
        return {
            "profile_id": self.profile_id,
            "revision": self.revision,
            "mode": self.mode,
            "selection_source": self.selection_source,
            "recommendation_reason": self.recommendation_reason,
            "parameters": dict(self.parameters),
            "contract": dict(self.contract),
        }


def choose_pool(
    *,
    mode: str,
    explicit_profile_id: Optional[str],
    default_profiles: Mapping[str, str],
    ready_profiles: Iterable[str],
    compatible_profiles: Iterable[str],
    profile_order: Optional[Iterable[str]] = None,
) -> PoolChoice:
    """只做纯选择；busy 不参与过滤，ready 池仍可被推荐并排队。"""
    ready = {str(item) for item in ready_profiles}
    compatible = {str(item) for item in compatible_profiles}
    ordered = [str(item) for item in (profile_order or []) if str(item) in ready and str(item) in compatible]
    ordered.extend(sorted((ready & compatible) - set(ordered)))

    if explicit_profile_id:
        chosen = str(explicit_profile_id)
        if chosen not in ready or chosen not in compatible:
            return PoolChoice(chosen, "user", "none", "selected_pool_not_ready")
        return PoolChoice(chosen, "user", "none", "")

    default_id = str(default_profiles.get(mode) or "")
    if default_id:
        if default_id in ready and default_id in compatible:
            return PoolChoice(default_id, "admin_default", "none", "")
        reason = "default_not_ready" if default_id not in ready else "default_incompatible"
        fallback = ordered[0] if ordered else None
        if fallback:
            return PoolChoice(fallback, "first_ready", reason, "")
        return PoolChoice(None, None, reason, _error_for(reason))

    fallback = ordered[0] if ordered else None
    if fallback:
        return PoolChoice(fallback, "first_ready", "no_default", "")
    if ready:
        return PoolChoice(None, None, "no_compatible_pool", "no_compatible_pool")
    return PoolChoice(None, None, "no_ready_pool", "no_ready_pool")


def parse_strict_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if abs(value) <= MAX_STRICT_INT_VALUE else None
    if isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
        text = value.strip()
        digits = text.lstrip("+-")
        if len(digits) > MAX_STRICT_INT_DIGITS:
            return None
        try:
            number = int(text)
        except ValueError:
            return None
        return number if abs(number) <= MAX_STRICT_INT_VALUE else None
    return None


def strict_integer_issues(values: Optional[Mapping[str, Any]]) -> list[dict[str, str]]:
    """所有视频整数入口共用的前置校验；先于池状态与 int() 转换。"""
    data = dict(values or {})
    issues: list[dict[str, str]] = []
    for field, names in INTEGER_PARAMETER_ALIASES.items():
        supplied = next((data[name] for name in names if data.get(name) not in (None, "")), None)
        if supplied is not None and parse_strict_int(supplied) is None:
            issues.append({
                "field": names[-1], "code": "parameter_invalid",
                "reason": f"{field} 必须为严格整数且不超过 {MAX_STRICT_INT_DIGITS} 位",
            })
    return issues


def resolve_contract_parameters(
    mode: str, contract: Mapping[str, Any], parameters: Optional[Mapping[str, Any]] = None
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """纯参数适配：显式值不降参，省略值只取明确缺省或唯一契约值。"""
    values = dict(parameters or {})
    normalized: dict[str, Any] = {}
    issues: list[dict[str, str]] = []
    expected_task = {"first_frame": "fl2va", "start_end_frame": "fl2va", "reference": "ref2va", "t2va": "t2va"}.get(mode)
    if expected_task and contract.get("task") != expected_task:
        issues.append({"field": "video_generation_mode", "code": "task_not_supported",
                       "reason": f"{mode} 需要 {expected_task} 契约"})
    aliases = {
        "ratio": ("ratio", "video_ratio"),
        "resolution": ("resolution", "video_resolution"),
        **INTEGER_PARAMETER_ALIASES,
    }
    for field, names in aliases.items():
        supplied = next((values[name] for name in names if values.get(name) not in (None, "")), None)
        if field == "duration":
            spec = contract.get("duration") or {}
            if supplied is not None:
                number = parse_strict_int(supplied)
                if number is None:
                    issues.append({"field": names[-1], "code": "parameter_invalid",
                                   "reason": f"{field} 必须为严格整数"})
                    continue
                if not int(spec.get("min", 0)) <= number <= int(spec.get("max", 0)):
                    issues.append({"field": names[-1], "code": "duration_incompatible",
                                   "reason": f"时长不在 {spec.get('min')}~{spec.get('max')} 秒契约内"})
                else:
                    normalized[field] = number
            elif "min" in spec and spec.get("min") == spec.get("max"):
                normalized[field] = int(spec["min"])
            continue
        allowed = contract.get({"ratio": "ratios", "resolution": "resolutions"}.get(field, field))
        if field == "short_edge" and isinstance(allowed, Mapping):
            selected_resolution = str(normalized.get("resolution") or "").strip().upper()
            allowed_map = {
                str(key).strip().upper(): int(value) for key, value in allowed.items()
            }
            if supplied is not None:
                number = parse_strict_int(supplied)
                if number is None:
                    issues.append({"field": names[-1], "code": "parameter_invalid",
                                   "reason": f"{field} 必须为严格整数"})
                    continue
                if selected_resolution and selected_resolution in allowed_map:
                    if allowed_map[selected_resolution] != number:
                        issues.append({
                            "field": names[-1],
                            "code": "short_edge_incompatible",
                            "reason": (
                                f"short_edge {number} 与 resolution "
                                f"{selected_resolution} 的映射 {allowed_map[selected_resolution]} 不一致"
                            ),
                        })
                        continue
                elif number not in allowed_map.values():
                    issues.append({"field": names[-1], "code": "short_edge_incompatible",
                                   "reason": f"参数不在池契约 {allowed} 内"})
                    continue
                normalized[field] = number
            elif selected_resolution and selected_resolution in allowed_map:
                normalized[field] = allowed_map[selected_resolution]
            # 未选择 resolution 或映射缺项时不注入；适配层会按 ratio+resolution 推导。
            continue
        allowed_values = allowed if isinstance(allowed, (list, tuple, set)) else ([] if allowed is None else [allowed])
        if supplied is not None:
            comparable = parse_strict_int(supplied) if field in ("fps", "short_edge") else str(supplied)
            if field in ("fps", "short_edge") and comparable is None:
                issues.append({"field": names[-1], "code": "parameter_invalid",
                               "reason": f"{field} 必须为严格整数"})
                continue
            if comparable not in allowed_values:
                issues.append({"field": names[-1], "code": f"{field}_incompatible",
                               "reason": f"参数不在池契约 {allowed} 内"})
            else:
                normalized[field] = comparable
        elif isinstance(allowed, list) and len(allowed) == 1:
            normalized[field] = allowed[0]
        elif field == "short_edge" and allowed is not None:
            normalized[field] = allowed
        elif len(allowed_values) > 1:
            issues.append({"field": names[-1], "code": "parameter_ambiguous",
                           "reason": f"{field} 契约允许多个值，必须显式选择"})
    return normalized, issues


def _error_for(reason: str) -> str:
    if reason == "default_incompatible":
        return "no_compatible_pool"
    if reason == "default_not_ready":
        return "no_ready_pool"
    return "no_ready_pool"


__all__ = ["PoolChoice", "PreparedVideoContract", "REASONS", "choose_pool", "parse_strict_int", "resolve_contract_parameters"]
