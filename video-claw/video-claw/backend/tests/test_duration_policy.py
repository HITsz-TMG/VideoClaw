# -*- coding: utf-8 -*-
"""分镜时长策略：待决判定、三种策略与状态判据（openspec: storyboard-duration-policy）。"""
import asyncio

from core import duration_target, script_revision
from core.agents.storyboard_agent import StoryboardAgent
from core.workflow_store import artifact_has_pending


def _script(lines, target=30):
    return {
        "episodes": [{"episode_number": 1, "content": lines}],
        "meta": {
            "target_duration_seconds": target,
            "target_duration_source": "user",
            "original_text": lines,
        },
        "characters": [{"name": "小陈"}],
        "settings": [],
    }


def test_storyboard_falls_back_to_keep_without_policy(monkeypatch):
    """用户决定：分镜阶段不弹窗；无策略时按保留内容生成。"""
    lines = "\n".join(f"小陈：第{i}句话说完了。" for i in range(25))
    script = _script(lines)
    agent = StoryboardAgent()

    async def fake_design(*args, **kwargs):
        return []

    monkeypatch.setattr(agent, "_design_episode_storyboard", fake_design)
    result = asyncio.run(agent.process({
        "session_id": "s1",
        "llm_model": "m1",
        "_session_meta": {"target_duration_seconds": 30},
        "_session_artifacts": {"script_generation": script},
    }))
    assert result.get("requires_intervention") is not True
    assert "pending_duration_policy" not in result["payload"]


def test_storyboard_does_not_wait_with_valid_policy(monkeypatch):
    lines = "\n".join(f"小陈：第{i}句话说完了。" for i in range(25))
    script = _script(lines, target=60)
    fingerprint = script_revision.structure_fingerprint(script, scope="body")
    agent = StoryboardAgent()

    async def fake_design(*args, **kwargs):
        return []

    monkeypatch.setattr(agent, "_design_episode_storyboard", fake_design)
    result = asyncio.run(agent.process({
        "session_id": "s2",
        "llm_model": "m1",
        "_session_meta": {
            "target_duration_seconds": 60,
            "duration_policy": {"policy": "keep", "base_version": fingerprint, "target": 60},
        },
        "_session_artifacts": {"script_generation": script},
    }))
    assert result.get("requires_intervention") is not True
    assert "pending_duration_policy" not in result["payload"]


def test_stale_policy_does_not_apply_and_falls_back_to_keep(monkeypatch):
    lines = "\n".join(f"小陈：第{i}句话说完了。" for i in range(25))
    script = _script(lines, target=30)
    agent = StoryboardAgent()

    async def fake_design(*args, **kwargs):
        return []

    monkeypatch.setattr(agent, "_design_episode_storyboard", fake_design)
    result = asyncio.run(agent.process({
        "session_id": "s3",
        "llm_model": "m1",
        "_session_meta": {
            "target_duration_seconds": 30,
            "duration_policy": {"policy": "keep", "base_version": "stale-fingerprint", "target": 30},
        },
        "_session_artifacts": {"script_generation": script},
    }))
    # 过期策略不生效，但分镜也不弹窗，直接按保留内容生成
    assert result.get("requires_intervention") is not True
    assert "pending_duration_policy" not in result["payload"]


def test_apply_duration_budget_keep_compress_pad():
    speech = "一二三四五六七八九十" * 3  # 30 字 → 语速下限 6 秒
    keep_units = [
        {"duration": 10, "is_dialogue": True, "text": speech},
        {"duration": 10, "is_dialogue": False, "text": "动作" * 20},
    ]
    StoryboardAgent._apply_duration_budget(keep_units, 10, 1, None, advisory=False, policy="keep")
    assert [unit["duration"] for unit in keep_units] == [10, 10]

    compress_units = [
        {"duration": 10, "is_dialogue": True, "text": speech},
        {"duration": 10, "is_dialogue": False, "text": "动作" * 20},
    ]
    StoryboardAgent._apply_duration_budget(compress_units, 10, 1, None, advisory=False, policy="compress")
    assert compress_units[0]["duration"] == 6  # 不低于语速下限
    assert compress_units[1]["duration"] == 5

    pad_units = [
        {"duration": 10, "is_dialogue": True, "text": speech},
        {"duration": 10, "is_dialogue": False, "text": "动作" * 20},
    ]
    StoryboardAgent._apply_duration_budget(pad_units, 30, 1, None, advisory=False, policy="pad")
    assert pad_units[0]["duration"] == 10
    assert pad_units[1]["duration"] == 15


def test_artifact_has_pending_uses_body_fingerprint():
    storyboard = {"episodes": [{"segments": [{"shots": []}]}], "pending_duration_policy": {"base_version": "fp1"}}
    assert artifact_has_pending("storyboard", storyboard, "fp1") is True
    assert artifact_has_pending("storyboard", storyboard, "fp2") is False
    # 无指纹时保守视为待处理
    assert artifact_has_pending("storyboard", storyboard) is True


def test_classify_and_minimum_reachable():
    units = [
        {"duration": 6, "is_dialogue": True, "text": "一二三四五六七八九十" * 3},
        {"duration": 2, "is_dialogue": False, "text": "动作"},
    ]
    assert duration_target.classify_duration(34, 30) == "ok"
    assert duration_target.classify_duration(37, 30) == "over"
    assert duration_target.classify_duration(23, 30) == "under"
    assert duration_target.classify_duration(30, None) == "unknown"
    assert duration_target.minimum_reachable(units, 1) == 8


def test_speech_floor_uses_spoken_text_only():
    unit = {
        "is_dialogue": True,
        "text": "老周停好车，擦擦额头的汗，大声应和：晓得了！",
        "spoken_text": "晓得了！",
    }
    # 只按台词 4 字计算，不把动作与说话人前缀算成台词
    assert duration_target.unit_speech_floor(unit) == 2


def test_multi_episode_compares_per_episode(monkeypatch):
    lines = "\n".join(f"小陈：第{i}句话。" for i in range(8))
    script = {
        "episodes": [
            {"episode_number": 1, "content": lines},
            {"episode_number": 2, "content": lines},
        ],
        "meta": {"target_duration_seconds": 30, "target_duration_source": "user", "original_text": lines},
        "characters": [{"name": "小陈"}],
        "settings": [],
    }
    agent = StoryboardAgent()

    async def fake_design(*args, **kwargs):
        return []

    monkeypatch.setattr(agent, "_design_episode_storyboard", fake_design)
    result = asyncio.run(agent.process({
        "session_id": "s4",
        "llm_model": "m1",
        "_session_meta": {"target_duration_seconds": 30},
        "_session_artifacts": {"script_generation": script},
    }))
    # 每集约 16s，远低于 30s 目标：不得弹窗
    assert result.get("requires_intervention") is not True


def test_unannotated_mixed_line_kept_as_action():
    line = "老周停好车，擦擦额头的汗，大声应和：晓得了！让你妈准备好鱼票！"
    units = StoryboardAgent._annotate_episode_script(
        line, characters=[{"name": "老周"}], settings=[],
    )[1]
    assert len(units) == 1
    assert units[0]["is_dialogue"] is False


def test_normalize_to_target_tolerance():
    high = [{"duration": 34, "is_dialogue": False, "text": "动作"}]
    duration_target.normalize_to_target(high, 30)
    assert 30 <= high[0]["duration"] <= 32
    # 多个非台词单元：只补停留，单个不超过 15s
    low = [
        {"duration": 13, "is_dialogue": False, "text": "动作"},
        {"duration": 13, "is_dialogue": False, "text": "动作"},
    ]
    duration_target.normalize_to_target(low, 30)
    assert sum(unit["duration"] for unit in low) == 30


def test_pending_policy_shared_predicate(monkeypatch):
    from core.workflow_store import pending_duration_policy_valid

    art = {"pending_duration_policy": {"base_version": "fp1"}}
    assert pending_duration_policy_valid(art, "fp1") is True
    assert pending_duration_policy_valid(art, "fp2") is False
    assert pending_duration_policy_valid(art) is True
    assert pending_duration_policy_valid({}) is False

def test_policy_target_does_not_override_session_target(monkeypatch):
    """审核 B：会话目标 90s 时，策略里记录的 60s 不得覆盖。"""
    lines = "\n".join(f"小陈：第{i}句话说完了。" for i in range(25))
    script = _script(lines, target=90)
    fingerprint = script_revision.structure_fingerprint(script, scope="body")
    agent = StoryboardAgent()
    captured = {}

    async def fake_design(*args, **kwargs):
        captured.update(kwargs.get("script_context") or {})
        return []

    monkeypatch.setattr(agent, "_design_episode_storyboard", fake_design)
    asyncio.run(agent.process({
        "session_id": "s5",
        "llm_model": "m1",
        "_session_meta": {
            "target_duration_seconds": 90,
            "duration_policy": {"policy": "compress", "base_version": fingerprint, "target": 60},
        },
        "_session_artifacts": {"script_generation": script},
    }))
    assert captured.get("target_duration_seconds") == 90


def test_compress_falls_back_to_keep_near_speech_floor():
    """审核 C：台词接近语速下限时压缩不会更短，直接按保留内容处理。"""
    speech = "一二三四五六七八九十" * 18  # 180 字 → 语速下限 36 秒
    units = [{"duration": 36, "is_dialogue": True, "text": speech, "spoken_text": speech}]
    StoryboardAgent._apply_duration_budget(units, 10, 1, None, advisory=False, policy="compress")
    assert units[0]["duration"] == 36
