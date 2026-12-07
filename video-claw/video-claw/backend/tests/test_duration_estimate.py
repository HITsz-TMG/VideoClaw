# -*- coding: utf-8 -*-
"""时长估算与清洗回归：同步计时、旁白、纯画面、叠加层真实管线，以及审核发现的边界。"""
import asyncio
import json

import models.llm_client as llm_client
from models.file_reader import FileReader

from core import duration_target
from core import script_cleaning
from core.agents.script_agent import ScriptWriterAgent
from core.agents.storyboard_agent import StoryboardAgent


def _units(script, characters=None, settings=None, annotations=None, spans=None):
    return StoryboardAgent._annotate_episode_script(
        script,
        characters=characters or [],
        settings=settings or [],
        annotations=annotations,
        scene_spans=spans,
        line_offset=0 if annotations is not None else None,
        baseline_line_count=len(script.split("\n")) if annotations is not None else None,
    )[1]


def test_mixed_line_uses_max_of_action_and_spoken():
    # 动作 63 字（4s）与台词 8 字（2s）取较大者，不把动作当台词计时
    action = "小李看着手机屏幕，表情从惊讶逐渐变为欣喜，" * 3
    line = action + "小李（笑）：以前得听一下午！"
    units = _units(line, characters=[{"name": "小李"}])
    assert len(units) == 1
    assert units[0]["is_dialogue"] is True
    assert units[0]["duration"] == 4


def test_narration_uses_speech_rate():
    line = "旁白：两千两百年，合肥的底色，是包拯的清，也是逍遥津的烈。"
    units = _units(line)
    assert len(units) == 1
    assert units[0]["is_narration"] is True
    assert units[0]["duration"] == StoryboardAgent._spoken_seconds(line)


def test_scene_desc_merges_into_next_unit():
    script = "【画面描述】办公室全景，镜头缓慢推近。\n小陈：你好。"
    units = _units(script, characters=[{"name": "小陈"}])
    assert len(units) == 1
    assert units[0]["text"] == "小陈：你好。"


def test_speaker_not_in_roster_still_dialogue():
    # 行首形如人名（且不是标签）就按台词计时，不再退化成动作
    line = "小周：今天天气不错，我们去公园走走吧。"
    units = _units(line, characters=[])
    assert len(units) == 1
    assert units[0]["is_dialogue"] is True
    assert units[0]["duration"] >= StoryboardAgent._spoken_seconds("今天天气不错，我们去公园走走吧。")


def test_unannotated_overlay_lines_are_not_units():
    script = "字幕：限额是保护\n音效：提示音\n特效：图标弹出"
    units = _units(script)
    assert units == []


def test_isolated_speaker_merges_across_blank_line():
    text = "李大海（焦虑地）：\n\n现在生意这么难做，这月又逾期了。"
    result = script_cleaning.clean_script(text)
    kept = [line for line in result.clean_lines if line.strip()]
    assert kept == ["李大海（焦虑地）：现在生意这么难做，这月又逾期了。"]


def test_table_without_separator_keeps_body_rows():
    text = "\n".join([
        "| 时间 | 画面 |",
        "| 0—4s | 包公园晨雾。 |",
        "| 4-10s | 科学岛全景。 |",
    ])
    result = script_cleaning.clean_script(text)
    kept = [line for line in result.clean_lines if line.strip()]
    # 表头（短列名）剔除，正文行全部保留
    assert len(kept) == 2
    assert kept[0] == "包公园晨雾。"


def test_tail_advice_only_at_tail():
    text = "\n".join([
        "音乐：轻快的背景音乐",
        "小周：今天天气不错。",
    ])
    result = script_cleaning.clean_script(text)
    kept = [line for line in result.clean_lines if line.strip()]
    assert "小周：今天天气不错。" in kept


def test_tail_comment_only_at_tail():
    text = "\n".join([
        "如需了解更多，请前往网点办理。",
        "小周：好的。",
    ])
    result = script_cleaning.clean_script(text)
    kept = [line for line in result.clean_lines if line.strip()]
    assert "如需了解更多，请前往网点办理。" in kept


def test_model_non_content_is_written_to_summary():
    result = script_cleaning.clean_script("第一句话。\n第二句话。\n第三句话。")
    script_cleaning.apply_model_decisions(result, [
        {"line": 1, "kind": "non_content"},
        {"line": 0, "kind": "action", "spoken_text": "", "action_text": "第一句话。", "duration": 2},
    ])
    removed = result.summary["removed"]
    assert any(item["kind"] == "non_content" and item["text"] == "第二句话。" for item in removed)


def test_extended_duration_labels():
    assert duration_target.parse_script_duration_labels(["视频总时长：90秒"]) == 90
    assert duration_target.parse_script_duration_labels(["本片时长：60秒"]) == 60
    assert duration_target.parse_script_duration_labels(["影片时长：2分钟"]) == 120


def test_idea_duration_edge_cases():
    assert duration_target.parse_idea_duration("做一个1分30秒的短片") == 90
    assert duration_target.parse_idea_duration("评分9分的创意短片") is None
    assert duration_target.parse_idea_duration("20s的街景") == 20


def _import_with_stub(monkeypatch, script_text: str):
    meta_reply = json.dumps({
        "title": "测试剧本",
        "logline": "一句话",
        "genre": [],
        "mood": "",
        "film_type": "介绍",
        "subject_mode": "人物故事",
        "characters": [],
        "settings": [],
    }, ensure_ascii=False)
    agent = ScriptWriterAgent()

    def fake_query(llm, prompt, *args):
        if "剧本清洗与时长估算" in prompt:
            return "[]"
        return meta_reply

    monkeypatch.setattr(ScriptWriterAgent, "_resolve_uploaded_document", staticmethod(lambda path, owner: "/tmp/fake.txt"))
    monkeypatch.setattr(FileReader, "extract_text", staticmethod(lambda path: script_text))
    monkeypatch.setattr(llm_client, "LLM", lambda: object())
    monkeypatch.setattr(agent, "_cancellable_query", fake_query)
    monkeypatch.setattr(agent, "_save_result", lambda *args, **kwargs: None)
    return asyncio.run(agent._run_import_script({
        "session_id": "s-est",
        "llm_model": "m1",
        "_session_owner": "alice",
        "_session_meta": {"language": "zh", "file_path": "fake.txt"},
    }))["payload"]


def test_overlay_lines_through_real_import_pipeline(monkeypatch):
    script = "小陈：你好。\n字幕：限额是保护\n音效：提示音"
    artifact = _import_with_stub(monkeypatch, script)
    episode = artifact["episodes"][0]
    units = _units(
        episode["content"],
        characters=artifact.get("characters") or [],
        settings=artifact.get("settings") or [],
        annotations=artifact.get("line_annotations"),
        spans=artifact.get("scene_spans"),
    )
    assert [unit["text"] for unit in units] == ["小陈：你好。"]
    types = {item.get("type") for item in artifact["line_annotations"]}
    assert {"subtitle", "sfx"} <= types


def test_advisory_budget_does_not_compress_after_target():
    # 审核 A：目标存在但未选择策略时不得压缩（25 行 75 秒保持原样）。
    units = [{"duration": 3} for _ in range(25)]
    StoryboardAgent._apply_duration_budget(units, 30, 1, None, advisory=True)
    assert sum(unit["duration"] for unit in units) == 75


def test_timecode_sum_becomes_target_when_no_label(monkeypatch):
    script = "| 时间 | 画面 |\n|---|---|\n| 0—4s | 晨雾。 |\n| 4-10s | 全景。 |"
    artifact = _import_with_stub(monkeypatch, script)
    assert artifact["meta"]["target_duration_seconds"] == 10
    assert artifact["meta"]["target_duration_source"] == "script_label"


def test_per_episode_duration_labels(monkeypatch):
    script = "\n".join([
        "第1集 开端", "时长：20秒", "小陈：第一集。",
        "第2集 转折", "时长：45秒", "小陈：第二集。",
    ])
    artifact = _import_with_stub(monkeypatch, script)
    per_episode = artifact["meta"].get("target_duration_by_episode") or {}
    assert per_episode.get("1", {}).get("seconds") == 20
    assert per_episode.get("2", {}).get("seconds") == 45
