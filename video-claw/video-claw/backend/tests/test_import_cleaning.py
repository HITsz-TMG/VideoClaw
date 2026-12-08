# -*- coding: utf-8 -*-
"""上传剧本清洗：规则层、结构性处理、表格与模型护栏（openspec: script-import-cleaning）。"""
from core import script_cleaning
from core.agents.storyboard_agent import StoryboardAgent


def _clean(text: str):
    return script_cleaning.clean_script(text)


def test_non_content_is_removed_and_body_is_verbatim():
    text = "\n".join([
        "# 原剧本",
        "视频时长：约60秒",
        "人物：",
        "老周：约50岁，穿着蓝色工作服。",
        "小玲：约10岁，扎着羊角辫。",
        "剧本正文：",
        "老周：小玲，回家吃饭了。",
        "（画面渐黑，剧终）",
    ])
    result = _clean(text)
    kept = [line for line in result.clean_lines if line.strip()]
    assert kept == ["老周：小玲，回家吃饭了。"]
    removed_kinds = {item["kind"] for item in result.summary["removed"]}
    assert {"title", "meta", "cast_block", "label", "end_card"} <= removed_kinds
    assert result.meta["duration_seconds"] == 60


def test_opening_and_tail_comment_and_tail_advice():
    text = "\n".join([
        "好的，为你创作一个20秒的短剧本。",
        "《弄堂口的傍晚》",
        "老周：小玲，回家吃饭了。",
        "这个剧本聚焦了三个核心矛盾。",
        "选角/配音建议：旁白建议用中低音男声。",
        "以上是全部内容。",
    ])
    result = _clean(text)
    kept = [line for line in result.clean_lines if line.strip()]
    assert kept == ["老周：小玲，回家吃饭了。"]
    reasons = {item["kind"] for item in result.summary["removed"]}
    assert {"opening", "title", "tail_comment", "tail_advice"} <= reasons


def test_table_rows_and_timecodes():
    text = "\n".join([
        "| 时间 | 画面 | 旁白 |",
        "|---|---|---|",
        "| **0—4s** | 包公园晨雾。 | **旁白**：两千两百年。 |",
        "| **4-10s** | 科学岛全景。 | **旁白**：但今天，合肥把硬核写进空气里。 |",
    ])
    result = _clean(text)
    kept = [line for line in result.clean_lines if line.strip()]
    assert len(kept) == 2
    assert "包公园晨雾。旁白：两千两百年。" == kept[0]
    infos = [result.line_info[pos] for pos in sorted(result.line_info)]
    assert [info.get("timecode") for info in infos] == [4, 6]


def test_isolated_speaker_merges_with_next_line():
    text = "李大海（焦虑地）：\n现在生意这么难做，这月又逾期了。\n"
    result = _clean(text)
    kept = [line for line in result.clean_lines if line.strip()]
    assert kept == ["李大海（焦虑地）：现在生意这么难做，这月又逾期了。"]
    assert result.summary["merged_lines"] == 1


def test_glued_subtitles_are_split():
    text = "字幕：第一句 字幕：第二句 字幕：第三句\n小陈：你好。"
    result = _clean(text)
    subtitles = [item for item in result.summary["overlays"] if item["kind"] == "subtitle"]
    assert len(subtitles) == 3
    assert result.summary["split_lines"] == 2


def test_overlay_lines_do_not_produce_units():
    text = "小陈：你好。\n字幕：限额是保护\n音效：提示音\n特效：图标弹出"
    result = _clean(text)
    clean_text = "\n".join(result.clean_lines)
    # 模拟导入管线把清洗层的 kind 合并进行标注
    annotations = script_cleaning_annotations(result)
    _, units = StoryboardAgent._annotate_episode_script(
        clean_text, characters=[{"name": "小陈"}], settings=[], annotations=annotations,
        line_offset=0, baseline_line_count=len(clean_text.split("\n")),
    )
    assert len(units) == 1
    assert units[0]["text"] == "小陈：你好。"


def script_cleaning_annotations(result):
    """把清洗层的 kind 合成行标注（与导入管线的合并口径一致）。"""
    annotations = []
    for position in sorted(result.line_info):
        info = result.line_info[position]
        kind = info.get("kind")
        annotation = {"line": position}
        if kind in ("subtitle", "sfx", "effect", "transition"):
            annotation["type"] = kind
        elif kind == "scene_desc":
            annotation["type"] = "scene_desc"
        elif kind == "placeholder":
            annotation["type"] = "placeholder"
        elif kind == "heading":
            annotation["type"] = "heading"
        elif kind == "narration":
            annotation["type"] = "narration"
        else:
            annotation["type"] = "action"
        annotations.append(annotation)
    return annotations


def test_multiepisode_starts_are_remapped_to_clean_lines():
    from core import script_import

    lines = ["# 标题", "第1集 开端", "小陈：第一集。", "第2集 开端", "小陈：第二集。"]
    result = _clean("\n".join(lines))
    assert 0 not in result.line_map  # 标题行被剔除
    clean_starts = [result.line_map[index] for index in (1, 3)]
    artifact = script_import.build_import_artifact(
        "\n".join(result.clean_lines), session_id="probe", llm_start_lines=clean_starts
    )
    assert len(artifact["episodes"]) == 2
    assert artifact["episodes"][1]["content"].startswith("第2集")


def test_model_decisions_guardrails():
    result = _clean("小陈：你好。\n<action>小陈挥手。</action>")
    # 片段必须逐字覆盖整行
    bad = script_cleaning.apply_model_decisions(result, [
        {"line": 0, "kind": "dialogue", "spoken_text": "改写过的台词", "action_text": "", "duration": 5},
    ])
    assert bad["applied"] is False or bad["accepted"] == 0
    # 合法裁决
    good_result = _clean("小陈：你好。\n<action>小陈挥手。</action>")
    applied = script_cleaning.apply_model_decisions(good_result, [
        {"line": 0, "kind": "dialogue", "spoken_text": "你好。", "action_text": "小陈：", "duration": 2},
        {"line": 1, "kind": "action", "spoken_text": "", "action_text": "<action>小陈挥手。</action>", "duration": 2},
    ])
    assert applied["applied"] is True
    assert applied["accepted"] == 2


def test_model_non_content_majority_falls_back():
    text = "\n".join([f"小陈：第{i}句台词。" for i in range(4)])
    result = _clean(text)
    decisions = [{"line": i, "kind": "non_content"} for i in range(4)]
    applied = script_cleaning.apply_model_decisions(result, decisions)
    assert applied["applied"] is False
    assert applied["reason"] == "too_many_non_content"
    assert len([line for line in result.clean_lines if line.strip()]) == 4


def test_model_non_content_single_line_is_dropped_and_remapped():
    result = _clean("第一句话。\n第二句话。\n第三句话。")
    applied = script_cleaning.apply_model_decisions(result, [
        {"line": 1, "kind": "non_content"},
        {"line": 0, "kind": "action", "spoken_text": "", "action_text": "第一句话。", "duration": 2},
        {"line": 2, "kind": "action", "spoken_text": "", "action_text": "第三句话。", "duration": 2},
    ])
    assert applied["applied"] is True
    kept = [line for line in result.clean_lines if line.strip()]
    assert kept == ["第一句话。", "第三句话。"]
    assert result.summary["kept_lines"] == 2
