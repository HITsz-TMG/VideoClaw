"""场次人物行与权威 characters 清单的一致性归一化测试。"""
from __future__ import annotations

from core.script_revision import normalize_scene_character_lines, normalize_script_text


def test_filters_to_parsed_cast_and_appends_visible_characters():
    episodes = [
        {
            "episode_number": 1,
            "content": "\n".join(
                [
                    "## 第1集",
                    "**第1集-第1场 日 内 银行网点**",
                    "人物：李大海, 手机银行APP, 王芳",
                    "李大海：大家好。",
                    "<action>王芳点头。</action>",
                    "**第1集-第2场 夜 外 街道**",
                    "人物：李经理, 路人",
                    "<action>李大海走过街道。</action>",
                    "旁白：李大海想起往事。",
                ]
            ),
        }
    ]
    characters = [{"name": "李大海"}, {"name": "王芳"}, {"name": "手机银行Logo"}]

    result, changes = normalize_scene_character_lines(episodes, characters)
    text = result[0]["content"]

    assert "人物：李大海, 王芳" in text
    assert "手机银行APP" not in text
    assert "李经理" not in text
    assert "路人" not in text
    # 第二场原人物行无有效角色，从 action 补回实际出镜的李大海
    assert "人物：李大海" in text
    assert changes["modified"] is True
    assert changes["scenes"] == 2
    assert changes["removed"] == {"手机银行APP": 1, "李经理": 1, "路人": 1}
    assert changes["added"] == ["李大海"]


def test_normalizes_alias_whitespace_and_deduplicates_names():
    episodes = [
        {
            "content": "\n".join(
                [
                    "**第1集-第1场 日 内 办公室**",
                    "人物：李大海（主角）, 李 大海, 王芳",
                    "李大海：开始吧。",
                ]
            )
        }
    ]

    result, changes = normalize_scene_character_lines(
        episodes, [{"name": "李大海"}, {"name": "王芳"}]
    )

    assert "人物：李大海, 王芳" in result[0]["content"]
    assert changes["removed"] == {}


def test_removes_empty_character_line_when_nothing_visible():
    episodes = [
        {
            "content": "\n".join(
                [
                    "**第1集-第1场 夜 内 家中**",
                    "人物：路人",
                    "<action>众人离开。</action>",
                    "旁白：李大海想起往事。",
                ]
            )
        }
    ]

    result, changes = normalize_scene_character_lines(
        episodes, [{"name": "李大海"}]
    )
    text = result[0]["content"]

    assert "人物：" not in text
    assert "路人" not in text
    assert changes["removed"] == {"路人": 1}


def test_no_cast_means_no_changes():
    episodes = [{"content": "人物：甲, 乙\n"}]

    result, changes = normalize_scene_character_lines(episodes, [])

    assert result == episodes
    assert changes["modified"] is False


def test_keeps_english_characters_label():
    episodes = [
        {
            "content": "\n".join(
                [
                    "**1-1 Day Int Office**",
                    "Characters: Alice, Product UI",
                    "Alice: Hello.",
                ]
            )
        }
    ]

    result, _ = normalize_scene_character_lines(episodes, [{"name": "Alice"}])

    assert "Characters: Alice" in result[0]["content"]
    assert "人物：" not in result[0]["content"]
    assert "Product UI" not in result[0]["content"]


def test_alias_speaker_and_action_are_synced_to_canonical_name():
    episodes = [
        {
            "content": "\n".join(
                [
                    "**第1集-第1场 日 内 银行网点**",
                    "人物：李经理",
                    "<action>李经理走进网点。</action>",
                    "李经理（严肃）：请坐。",
                ]
            )
        }
    ]

    result, changes = normalize_scene_character_lines(
        episodes, [{"name": "李大海", "aliases": ["李经理"]}]
    )
    text = result[0]["content"]

    assert "人物：李大海" in text
    assert "<action>李大海走进网点。</action>" in text
    assert "李大海（严肃）：请坐。" in text
    assert "李经理" not in text
    assert changes["rewritten"] == 2
    assert changes["modified"] is True
    assert changes["removed"] == {}


def test_does_not_match_substring_relationship():
    episodes = [
        {
            "content": "\n".join(
                [
                    "**第1集-第1场 日 内 家中**",
                    "人物：小明的爸爸",
                    "<action>小明的爸爸坐下。</action>",
                ]
            )
        }
    ]

    result, changes = normalize_scene_character_lines(episodes, [{"name": "小明"}])
    text = result[0]["content"]

    # 人物行不因“小明”是“小明的爸爸”的子串而误配
    assert "人物：" not in text
    assert "小明的爸爸" in text
    assert changes["removed"] == {"小明的爸爸": 1}


def test_bold_line_with_int_substring_does_not_end_scene_scan():
    episodes = [
        {
            "content": "\n".join(
                [
                    "**第1集-第1场 日 内 办公室**",
                    "人物：路人",
                    "**Printer**",
                    "<action>李大海走进。</action>",
                ]
            )
        }
    ]

    result, _ = normalize_scene_character_lines(episodes, [{"name": "李大海"}])

    # **Printer** 不是场次标题，扫描不能提前截断
    assert "人物：李大海" in result[0]["content"]
    assert "路人" not in result[0]["content"]


def test_preserves_chinese_role_label():
    episodes = [
        {
            "content": "\n".join(
                [
                    "**第1集-第1场 日 内 办公室**",
                    "角色：李大海",
                    "李大海：开始吧。",
                ]
            )
        }
    ]

    result, _ = normalize_scene_character_lines(episodes, [{"name": "李大海"}])

    assert "角色：李大海" in result[0]["content"]
    assert "人物：" not in result[0]["content"]


def test_full_script_text_is_normalized_consistently_with_episodes():
    characters = [{"name": "李大海", "aliases": ["李经理"]}]
    episode = {
        "episode_number": 1,
        "content": "\n".join(
            [
                "**第1集-第1场 日 内 银行网点**",
                "人物：李经理",
                "<action>李经理走进网点。</action>",
                "李经理：请坐。",
            ]
        ),
    }
    full_text = "## 第1集\n" + episode["content"]

    normalized_episodes, _ = normalize_scene_character_lines([episode], characters)
    normalized_text, changes = normalize_script_text(full_text, characters)

    assert changes["modified"] is True
    assert "李经理" not in normalized_text
    assert "人物：李大海" in normalized_text
    assert "<action>李大海走进网点。</action>" in normalized_text
    assert "李大海：请坐。" in normalized_text
    assert normalized_episodes[0]["content"] in normalized_text


def test_alias_action_replacement_respects_possessive_mentions():
    episodes = [
        {
            "content": "\n".join(
                [
                    "**第1集-第1场 日 内 家门口**",
                    "人物：小明",
                    "<action>小明的爸爸走进来。</action>",
                    "<action>小明坐下。</action>",
                ]
            )
        }
    ]

    result, changes = normalize_scene_character_lines(
        episodes, [{"name": "李大海", "aliases": ["小明"]}]
    )
    text = result[0]["content"]

    # “小明的爸爸”是领属关系，不得改成“李大海的爸爸”；独立的小明才同步
    assert "小明的爸爸走进来" in text
    assert "李大海的爸爸" not in text
    assert "<action>李大海坐下。</action>" in text
    assert changes["rewritten"] == 1


def test_colon_chinese_scene_heading_stops_cross_scene_scan():
    episodes = [
        {
            "content": "\n".join(
                [
                    "**第1集-第1场：办公室**",
                    "人物：李大海",
                    "<action>李大海坐下。</action>",
                    "**第2集-第1场：街道**",
                    "<action>王芳走过。</action>",
                ]
            )
        }
    ]

    result, _ = normalize_scene_character_lines(
        episodes, [{"name": "李大海"}, {"name": "王芳"}]
    )
    text = result[0]["content"]

    assert "人物：李大海" in text
    # 第二场标题必须被识别，不能把王芳补到第一场人物行
    assert "人物：李大海, 王芳" not in text
