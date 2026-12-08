# -*- coding: utf-8 -*-
"""剧本时长估算与判定（openspec: storyboard-duration-alignment）。

纯确定性路径：不调用模型，供导入/生成结束时写入 `meta.duration_estimate` 与
`meta.duration_check`，以及手改正文后即时刷新。模型给出的逐行建议已由导入管线
合并进 `line_annotations`，这里统一按同步计时规则复算。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from core import duration_target


def _annotate_episode(artifact: Dict[str, Any], episode: Dict[str, Any]) -> List[dict]:
    from core.agents.storyboard_agent import StoryboardAgent

    meta = artifact.get("meta") if isinstance(artifact.get("meta"), dict) else {}
    baseline = str(meta.get("original_text") or "")
    _, units = StoryboardAgent._annotate_episode_script(
        str(episode.get("content") or ""),
        [item for item in (artifact.get("characters") or []) if isinstance(item, dict)],
        [item for item in (artifact.get("settings") or []) if isinstance(item, dict)],
        annotations=artifact.get("line_annotations"),
        scene_spans=artifact.get("scene_spans"),
        line_offset=episode.get("line_start"),
        baseline_line_count=len(baseline.split("\n")) if baseline else None,
    )
    return units


def estimate_artifact(artifact: Dict[str, Any], *, target_seconds: Optional[int] = None) -> Dict[str, Any]:
    """按当前正文估算总时长与最低可达；返回可写入 meta 的结构。"""
    if not isinstance(artifact, dict):
        return {"total": 0, "low": 0, "high": 0, "minimum": 0, "status": "unknown", "per_episode": []}
    episodes = [ep for ep in (artifact.get("episodes") or []) if isinstance(ep, dict)]
    per_episode: List[dict] = []
    total = 0
    minimum = 0
    for episode in episodes:
        units = _annotate_episode(artifact, episode)
        episode_total = sum(int(unit.get("duration") or 0) for unit in units)
        scene_count = len({unit.get("scene_key") for unit in units}) or 1
        # 最低可达不可能高于当前估算（切分后的逐片舍入会略抬高 floor）。
        episode_minimum = min(
            duration_target.minimum_reachable(units, scene_count), episode_total
        )
        total += episode_total
        minimum += episode_minimum
        per_episode.append({
            "episode_number": episode.get("episode_number"),
            "total": episode_total,
            "minimum": episode_minimum,
            "lines": len(units),
        })
    status = duration_target.classify_duration(total, target_seconds)
    return {
        "total": total,
        "low": int(total * 0.85),
        "high": int(total * 1.15),
        "minimum": minimum,
        "status": status,
        "per_episode": per_episode,
        "confidence": "rule",
    }


def refresh_artifact(artifact: Dict[str, Any]) -> Dict[str, Any]:
    """把手改后的估算与判定写回剧本 meta；返回写入的结构。"""
    if not isinstance(artifact, dict):
        return {}
    meta = artifact.setdefault("meta", {})
    target = duration_target.clamp_target_seconds(meta.get("target_duration_seconds"))
    estimate = estimate_artifact(artifact, target_seconds=target)
    meta["duration_estimate"] = estimate
    meta["duration_check"] = {
        "status": estimate["status"],
        "target_seconds": target,
        "target_source": str(meta.get("target_duration_source") or ""),
        "estimate_seconds": estimate["total"],
        "minimum_seconds": estimate["minimum"],
        "timecode_seconds": meta.get("target_duration_global_seconds"),
    }
    return estimate
