"""参考图阶段纯读健康评估。

该模块只根据当前会话快照判断参考图是否可被下游消费，不访问数据库、对象存储或本地文件。
文件可读性仍由既有 D14 消费物化负责。
"""
from __future__ import annotations

from typing import Any, Dict, List

REFERENCE_STAGE = "reference_generation"


def _storyboard_segments(artifacts: Dict[str, Any]) -> List[Dict[str, Any]]:
    storyboard = artifacts.get("storyboard")
    if not isinstance(storyboard, dict):
        return []
    episodes = storyboard.get("episodes")
    segments: List[Dict[str, Any]] = []
    if isinstance(episodes, list):
        for episode in episodes:
            if not isinstance(episode, dict):
                continue
            current = episode.get("segments")
            if isinstance(current, list):
                segments.extend(item for item in current if isinstance(item, dict))
    if not segments and isinstance(storyboard.get("segments"), list):
        segments.extend(item for item in storyboard["segments"] if isinstance(item, dict))
    return segments


def assess_reference_stage(
    *,
    artifacts: Dict[str, Any],
    meta: Dict[str, Any] | None = None,
    status: Dict[str, Any] | None = None,
    stage_progress: Dict[str, Any] | None = None,
    enabled: bool = True,
) -> Dict[str, Any]:
    """按固定优先级返回 not_required/missing/incomplete/stale/ready。"""
    meta = meta if isinstance(meta, dict) else {}
    status = status if isinstance(status, dict) else {}
    stage_progress = stage_progress if isinstance(stage_progress, dict) else {}
    mode = str(meta.get("video_generation_mode") or "first_frame")
    if not enabled or mode == "reference":
        return {
            "health": "not_required",
            "enabled": bool(enabled),
            "mode": mode,
            "expected_ids": [],
            "missing_ids": [],
            "orphan_ids": [],
            "stale_episodes": [],
            "reasons": ["stage_disabled" if not enabled else "reference_mode"],
        }

    segments = _storyboard_segments(artifacts)
    expected_ids: List[str] = []
    for segment in segments:
        segment_id = str(segment.get("segment_id") or "").strip()
        if segment_id and segment_id not in expected_ids:
            expected_ids.append(segment_id)

    artifact = artifacts.get(REFERENCE_STAGE)
    if not isinstance(artifact, dict) or not artifact:
        return {
            "health": "missing",
            "enabled": True,
            "mode": mode,
            "expected_ids": expected_ids,
            "missing_ids": expected_ids,
            "orphan_ids": [],
            "stale_episodes": [],
            "reasons": ["artifact_missing"],
        }

    scenes = artifact.get("scenes")
    scenes = scenes if isinstance(scenes, list) else []
    scene_map: Dict[str, Dict[str, Any]] = {}
    orphan_ids: List[str] = []
    expected_set = set(expected_ids)
    for scene in scenes:
        if not isinstance(scene, dict):
            continue
        scene_id = str(scene.get("id") or "").strip()
        if not scene_id:
            continue
        scene_map[scene_id] = scene
        if scene_id not in expected_set and scene_id not in orphan_ids:
            orphan_ids.append(scene_id)

    missing_ids = [
        segment_id
        for segment_id in expected_ids
        if segment_id not in scene_map or not str(scene_map[segment_id].get("selected") or "").strip()
    ]
    progress = stage_progress.get(REFERENCE_STAGE)
    progress = progress if isinstance(progress, dict) else {}
    stale_episodes = [
        int(value)
        for value in (progress.get("stale_episodes") or [])
        if isinstance(value, int) and not isinstance(value, bool)
    ]
    stale_reasons: List[str] = []
    if status.get(REFERENCE_STAGE) == "reconfirm":
        stale_reasons.append("reconfirm")
    if progress.get("stale") is True:
        stale_reasons.append("stale")
    if stale_episodes:
        stale_reasons.append("stale_episodes")
    if progress.get("hidden_stale") is True:
        stale_reasons.append("hidden_stale")

    if not expected_ids:
        health = "incomplete"
        reasons = ["storyboard_not_ready"]
    elif missing_ids:
        health = "incomplete"
        reasons = ["missing_selected"]
    elif stale_reasons:
        health = "stale"
        reasons = stale_reasons
    else:
        health = "ready"
        reasons = []

    return {
        "health": health,
        "enabled": True,
        "mode": mode,
        "expected_ids": expected_ids,
        "missing_ids": missing_ids,
        "orphan_ids": orphan_ids,
        "stale_episodes": stale_episodes,
        "reasons": reasons,
    }


__all__ = ["assess_reference_stage", "REFERENCE_STAGE"]
