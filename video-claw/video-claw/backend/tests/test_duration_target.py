# -*- coding: utf-8 -*-
"""每集目标时长：来源判定、标签解析与按集读取（openspec: storyboard-duration-alignment）。"""
import pytest

from core import duration_target as dt


def test_idea_duration_seconds_and_minutes():
    assert dt.parse_idea_duration("生成一个20s的厦门街景剧本") == 20
    assert dt.parse_idea_duration("做一个 30 秒的城市宣传片") == 30
    assert dt.parse_idea_duration("生成一个1分钟的短片") == 60
    assert dt.parse_idea_duration("时长约45秒钟") == 45


def test_idea_duration_ignores_year_and_counts():
    assert dt.parse_idea_duration("生成一个20s的2026年厦门街景剧本") == 20
    assert dt.parse_idea_duration("2026年的厦门街景，3个人出镜") is None
    assert dt.parse_idea_duration("第3集，一家人") is None


def test_script_label_variants():
    assert dt.parse_script_duration_labels(["片长：30秒"]) == 30
    assert dt.parse_script_duration_labels(["总时长：1分30秒"]) == 90
    assert dt.parse_script_duration_labels(["视频时长：约90秒"]) == 90
    assert dt.parse_script_duration_labels(["时长: 45s"]) == 45
    assert dt.parse_script_duration_labels(["**片长**：30秒"]) == 30
    assert dt.parse_script_duration_labels(["Duration: 30s"]) == 30
    assert dt.parse_script_duration_labels(["Runtime: 2分钟"]) == 120


def test_script_label_multiple_labels_on_one_line():
    # 同一行有两个标签：时长被识别，基调不影响时长
    assert dt.parse_script_duration_labels(["视频时长： 约90秒 视频基调： 专业科技感"]) == 90


def test_script_label_not_confused_by_body_text():
    lines = ["小李：字幕组今天没来。", "老周：完美，全部匹配。"]
    assert dt.parse_script_duration_labels(lines) is None


def test_resolve_priority_user_over_idea_over_label():
    assert dt.resolve_target_duration(user_value=30, idea_value=20, script_label_value=90) == {
        "seconds": 30,
        "source": dt.SOURCE_USER,
    }
    assert dt.resolve_target_duration(idea_value=20, script_label_value=90) == {
        "seconds": 20,
        "source": dt.SOURCE_IDEA,
    }


def test_resolve_label_divides_across_episodes():
    resolved = dt.resolve_target_duration(script_label_value=120, script_label_units=2)
    assert resolved["seconds"] == 60
    assert resolved["source"] == dt.SOURCE_SCRIPT_LABEL
    assert resolved["global_seconds"] == 120
    assert resolved["units"] == 2


def test_resolve_default_is_20():
    assert dt.resolve_target_duration() == {"seconds": 20, "source": dt.SOURCE_DEFAULT}


def test_target_bounds():
    assert dt.clamp_target_seconds(4) is None
    # 上限 120s：超过上限截断（剧本标注可能写 180s）
    assert dt.clamp_target_seconds(601) == 120
    assert dt.clamp_target_seconds(180) == 120
    assert dt.clamp_target_seconds("30") == 30
    # 越界的用户值不生效，回落到下一优先级
    assert dt.resolve_target_duration(user_value=4, idea_value=20) == {
        "seconds": 20,
        "source": dt.SOURCE_IDEA,
    }


def test_target_for_episode_prefers_override():
    meta = {
        "target_duration_seconds": 30,
        "target_duration_source": "default",
        "target_duration_by_episode": {"2": {"seconds": 45, "source": "script_label"}},
    }
    assert dt.target_for_episode(meta, 1) == {"seconds": 30, "source": "default"}
    assert dt.target_for_episode(meta, 2) == {"seconds": 45, "source": "script_label"}
    assert dt.target_for_episode({}, 1) == {"seconds": None, "source": None}


def test_timecode_duration():
    assert dt.parse_timecode_seconds("0—4s") == 4
    assert dt.parse_timecode_seconds("**4-10s**") == 6
    assert dt.parse_timecode_seconds("24—30s") == 6
    assert dt.parse_timecode_seconds("只有起点 12s") is None

def test_label_units_divide_before_cap():
    # 2 集总标注 200s：先折算成每集 100s，再套 120s 上限（不得先截成 120 再 /2）
    resolved = dt.resolve_target_duration(script_label_value=200, script_label_units=2)
    assert resolved["seconds"] == 100
    assert resolved["global_seconds"] == 200
