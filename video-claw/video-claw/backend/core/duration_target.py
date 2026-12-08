"""每集目标时长的解析与来源判定（openspec: storyboard-duration-alignment）。

纯函数模块：只依赖标准库与 `script_import.parse_duration_seconds`，不读取会话或产物。
分镜与剧本阶段通过 `resolve_target_duration` 得到统一的 {seconds, source}。
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, Optional, Tuple

from core.script_import import parse_duration_seconds

DEFAULT_TARGET_SECONDS = 20
MIN_TARGET_SECONDS = 5
MAX_TARGET_SECONDS = 120

SOURCE_USER = "user"
SOURCE_IDEA = "idea"
SOURCE_SCRIPT_LABEL = "script_label"
SOURCE_DEFAULT = "default"

# 行首（容忍内联加粗）的时长标签；长标签必须排在短标签前（视频总时长/本片时长）。
_DURATION_LABEL_RE = re.compile(
    r"(?:^|[\s，,；;])(?:\*\*)?(?:视频总时长|本片时长|影片时长|总片长|视频时长|片长|总时长|时长|Duration|Runtime)(?:\*\*)?\s*[:：]\s*",
    re.IGNORECASE,
)
# 下一个标签的起点，用于把同一行的多个标签切开。
_NEXT_LABEL_RE = re.compile(
    r"(?:\*\*)?(?:视频总时长|本片时长|影片时长|总片长|视频时长|片长|总时长|时长|视频基调|基调|风格|类型|Duration|Runtime|Title|标题)(?:\*\*)?\s*[:：]",
    re.IGNORECASE,
)

# idea 中的时长：先「分+秒」，再「分钟」，其次「秒/s」；年份、集数、人数、评分不匹配。
_IDEA_MINUTE_SECOND_RE = re.compile(r"(\d+)\s*分\s*(\d+)\s*秒")
_IDEA_MINUTE_RE = re.compile(
    r"(\d+)\s*(?:分钟|min(?:ute)?s?(?![a-zA-Z])|(?<![评得打分])分(?!\s*(?:钟|的|析|享|镜)))",
    re.IGNORECASE,
)
_IDEA_SECOND_RE = re.compile(r"(\d+)\s*(?:秒钟|秒|s(?![a-zA-Z])|sec(?:ond)?s?(?![a-zA-Z]))", re.IGNORECASE)


def clamp_target_seconds(value: Any) -> Optional[int]:
    """把候选目标换算成合法整数秒；越界或非法返回 None。"""
    try:
        seconds = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return None
    if seconds < MIN_TARGET_SECONDS:
        return None
    # 超过上限时截断到上限（剧本标注可能写着 180s，目标仍按 120s 处理）
    return min(seconds, MAX_TARGET_SECONDS)


def parse_idea_duration(idea: str) -> Optional[int]:
    """从 idea 文本中解析每集时长（秒）；不识别年份、集数、人数。"""
    text = str(idea or "")
    if not text:
        return None
    match = _IDEA_MINUTE_SECOND_RE.search(text)
    if match:
        seconds = int(match.group(1)) * 60 + int(match.group(2))
        return clamp_target_seconds(seconds)
    match = _IDEA_MINUTE_RE.search(text)
    if match:
        seconds = int(match.group(1)) * 60
        return clamp_target_seconds(seconds)
    match = _IDEA_SECOND_RE.search(text)
    if match:
        return clamp_target_seconds(int(match.group(1)))
    return None


def _label_values(line: str) -> Iterable[Tuple[str, str]]:
    """解析一行中出现的所有「标签：值」；值在下一个标签前截止。"""
    normalized = str(line or "").replace("**", "")
    for match in _DURATION_LABEL_RE.finditer(normalized):
        start = match.end()
        rest = normalized[start:]
        next_match = _NEXT_LABEL_RE.search(rest)
        value = rest[: next_match.start()] if next_match else rest
        yield match.group(0), value.strip()


def parse_script_duration_labels(lines: Iterable[str]) -> Optional[int]:
    """从剧本行中解析时长标注；返回第一个可识别的时长（秒）。"""
    for line in lines:
        for _label, value in _label_values(line):
            seconds = parse_duration_seconds(value)
            if seconds:
                return clamp_target_seconds(seconds)
    return None


def parse_script_duration_with_scope(lines: Iterable[str]) -> Tuple[Optional[int], str]:
    """解析剧本时长标注，返回 (秒, scope)。

    scope 固定为 ``global``：多集折算由调用方按集数处理。每集各自标注的
    精细支持在清洗后按集标题定位（见 script-import-cleaning）。
    """
    seconds = parse_script_duration_labels(lines)
    return seconds, "global"


def parse_timecode_seconds(value: str) -> Optional[int]:
    """解析单行时间码（如 0—4s / 4-10s）；只有起点时返回 None 交给调用方推算。"""
    text = str(value or "").replace("**", "").strip()
    match = re.search(
        r"(\d+)\s*(?:s|S|秒)?\s*[—\-–~至到]\s*(\d+)\s*(?:s|S|秒)?",
        text,
    )
    if not match:
        return None
    start, end = int(match.group(1)), int(match.group(2))
    if end <= start:
        return None
    return clamp_target_seconds(end - start) or end - start


def resolve_target_duration(
    *,
    user_value: Any = None,
    idea_value: Any = None,
    script_label_value: Any = None,
    script_label_units: int = 1,
    default_seconds: int = DEFAULT_TARGET_SECONDS,
) -> Dict[str, Any]:
    """按优先级判定每集目标：用户填写 > idea > 剧本标注 > 默认。

    剧本标注是全局标注时，多集上传按集数折算；折算结果仍按 5–600 约束。
    """
    user_seconds = clamp_target_seconds(user_value)
    if user_seconds is not None:
        return {"seconds": user_seconds, "source": SOURCE_USER}

    idea_seconds = clamp_target_seconds(idea_value)
    if idea_seconds is not None:
        return {"seconds": idea_seconds, "source": SOURCE_IDEA}

    # 剧本标注（可能是全剧总时长）：先按集折算，再对每集目标套上限（审核：2 集 200s → 100s）
    try:
        raw_label = int(float(script_label_value)) if script_label_value is not None else 0
    except (TypeError, ValueError):
        raw_label = 0
    if raw_label >= MIN_TARGET_SECONDS:
        units = max(1, int(script_label_units or 1))
        per_episode = max(MIN_TARGET_SECONDS, int(round(raw_label / units)))
        return {
            "seconds": min(MAX_TARGET_SECONDS, per_episode),
            "source": SOURCE_SCRIPT_LABEL,
            "global_seconds": raw_label,
            "units": units,
        }

    return {"seconds": clamp_target_seconds(default_seconds) or DEFAULT_TARGET_SECONDS, "source": SOURCE_DEFAULT}


def target_for_episode(meta: Dict[str, Any], episode_number: Any) -> Dict[str, Any]:
    """从剧本/会话 meta 读取某集的目标；支持按集的覆盖表。"""
    meta = meta if isinstance(meta, dict) else {}
    try:
        ep_number = int(episode_number)
    except (TypeError, ValueError):
        ep_number = None
    by_episode = meta.get("target_duration_by_episode")
    if isinstance(by_episode, dict) and ep_number is not None:
        entry = by_episode.get(str(ep_number)) or by_episode.get(ep_number)
        if isinstance(entry, dict) and clamp_target_seconds(entry.get("seconds")) is not None:
            return {
                "seconds": clamp_target_seconds(entry.get("seconds")),
                "source": str(entry.get("source") or SOURCE_SCRIPT_LABEL),
            }
    seconds = clamp_target_seconds(meta.get("target_duration_seconds"))
    if seconds is None:
        return {"seconds": None, "source": None}
    return {"seconds": seconds, "source": str(meta.get("target_duration_source") or "")}


def unit_speech_floor(unit: Dict[str, Any]) -> int:
    """单元语速下限：只按台词/旁白片段计算（不含说话人前缀、动作描述与引号）。"""
    if not isinstance(unit, dict):
        return 2
    if not (unit.get("is_dialogue") or unit.get("is_narration")):
        return 2
    spoken = unit.get("spoken_text")
    if spoken is None:
        # 兼容旧数据：没有台词片段时退回整行（会偏保守，新单元均带 spoken_text）
        spoken = unit.get("text")
    visible = re.sub(r"\s+", "", str(spoken or ""))
    return max(2, (len(visible) + 4) // 5) if visible else 2


def minimum_reachable(units: Iterable[Dict[str, Any]], scene_count: int = 1) -> int:
    """最低可达时长：max(语速下限之和, 5 秒 × 最少片段数)。"""
    units = list(units or [])
    speech_floor = sum(unit_speech_floor(unit) for unit in units)
    if speech_floor <= 0:
        return 0
    try:
        scenes = max(1, int(scene_count or 1))
    except (TypeError, ValueError):
        scenes = 1
    segments = max(-(-speech_floor // 15), scenes)
    return max(speech_floor, 5 * segments)


def classify_duration(total: int, target: Any) -> str:
    """判定：ok / over / under / unknown（无目标）。"""
    try:
        target_seconds = int(target or 0)
    except (TypeError, ValueError):
        target_seconds = 0
    if target_seconds <= 0:
        return "unknown"
    if total > target_seconds * 1.2:
        return "over"
    if total < target_seconds * 0.8:
        return "under"
    return "ok"


def normalize_to_target(units: List[Dict[str, Any]], target: Any) -> List[Dict[str, Any]]:
    """容差内归一：高于目标按比例缩短（不低于语速下限）；低于目标只补非台词停留。"""
    try:
        target_seconds = int(target or 0)
    except (TypeError, ValueError):
        target_seconds = 0
    if target_seconds <= 0 or not units:
        return units
    total = sum(int(unit.get("duration") or 0) for unit in units)
    if total <= 0:
        return units
    if total > target_seconds:
        ratio = target_seconds / total
        for unit in units:
            duration = int(unit.get("duration") or 0)
            scaled = max(2, int(round(duration * ratio)))
            if unit.get("is_dialogue") or unit.get("is_narration"):
                scaled = max(scaled, unit_speech_floor(unit))
            unit["duration"] = scaled
        return units
    deficit = target_seconds - total
    if deficit <= 0:
        return units
    # 只补非台词停留（动作/画面），单个单元不超过 15 秒。
    candidates = [
        unit for unit in units
        if not (unit.get("is_dialogue") or unit.get("is_narration"))
        and int(unit.get("duration") or 0) < 15
    ]
    if not candidates:
        return units
    for unit in candidates:
        if deficit <= 0:
            break
        add = min(deficit, 15 - int(unit.get("duration") or 0))
        unit["duration"] = int(unit.get("duration") or 0) + add
        deficit -= add
    return units
