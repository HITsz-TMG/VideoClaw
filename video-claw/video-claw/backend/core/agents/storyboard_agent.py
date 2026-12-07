# -*- coding: utf-8 -*-
"""
阶段3: 分镜智能体
基于剧本JSON，逐场景拆分为带时长标签的分镜（shots），按幕分组输出。
支持 Segment -> Shots 嵌套结构。
"""

import asyncio
import copy
import json
import logging
import re
import time
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

from .. import duration_target
from .base_agent import AgentInterface, heartbeat_ascent

logger = logging.getLogger(__name__)

# 分镜阶段的进度口径（openspec 之外的展示层语义，单一进度源见 _StoryboardProgress）
STORYBOARD_PHASE = "分镜设计"
HEARTBEAT_INTERVAL_SECONDS = 8.0     # 长耗时模型调用期间的心跳间隔
PROGRESS_MIN_EVENT_INTERVAL = 4.0    # 心跳事件节流窗口：并发多集时不让 tick 放大成事件洪水


def _get_storyboard_prompt(name: str, lang: str = "zh") -> str:
    from prompts.loader import load_prompt_with_fallback
    return load_prompt_with_fallback("storyboard", name, lang, "zh")


class _StoryboardProgress:
    """分镜阶段的唯一进度源：工作量加权 + 单调夹逼 + 运行期整数封顶 95 + 心跳续命。

    记账单位 = 一次模型调用步（片段规划 1、每个片段设计 1、站位连续性检查 1）。
    `done` / `total` 始终是真实步数，任何修正 MUST NOT 改 `done`：把 done 往上重定基
    会让 percent 在真实工作还没做完时就摸到 95（95 必须等价于“记账步全部跑完”）。

    权重按「增量式」登记：先用「标注 + 确定性打包」估算每集片段数把分母做准，规划返回
    真实片段数后按差值**双向**修正：
      - 偏小（分母变大）：记住一个「已挣得比例下限」，让档位只停、不回退；
      - 偏大（分母收回）：当场收到位（下限 `done + 1`），不做假平滑——小 total 下「正常完成
        一步」天然就能跳 11–21 个百分点（实测 total=4 时 52→73），只封顶收缩反而不自洽；
        跳幅作为已知特征披露，靠不变量守住正确性（单调、95% 等价于真做完、finish 只差一档）。

    心跳只允许预支「下一步量程」的一部分，并在量程耗尽后继续按节流间隔更新消息（附
    已等待时长）；长调用期间不得静默，也不得提前显示完成档。

    percent 只在这里计算并发送，调用方 MUST NOT 自行换算档位（原「按已完成集数推进」
    的第二进度源就是进度条钉在 10% 的根因：所有集并发跑，完成时刻挤在末尾）。
    """

    START_PERCENT = 5      # 阶段启动第一报（沿用原值）
    FLOOR_PERCENT = 10     # 运行期下限（沿用原值）
    RUN_CAP = 95           # 运行期整数封顶，最后的 100 只由 finish 报
    RUN_SPAN = RUN_CAP - FLOOR_PERCENT
    HEARTBEAT_SPEND = 0.5  # 心跳最多预支下一步量程的一半，不提前摸到完成档
    WAIT_HINT_AFTER = 20.0  # 超过这个时长后，心跳消息附「已等待」计时，保证文字仍在动
    CAP_RATIO = 0.999         # 未完全部记账步时的进度比上限（保证 95% 等价于真做完）

    def __init__(self, report: Callable[..., None], *, min_interval: float = 0.0,
                 clock: Callable[[], float] = time.monotonic):
        """`report(message, percent, data=None)` 由调用方接入（阶段名在接入点给定）。"""
        self._report = report
        self._min_interval = max(0.0, float(min_interval))
        self._clock = clock
        self.done = 0
        self.total = 0
        self.percent = self.START_PERCENT
        self._last_tick_at: Optional[float] = None
        self._last_message: Optional[str] = None
        self._earned_floor = 0.0                   # 已挣得比例下限：只防回落，不改真实步数
        self._wait_started: Dict[str, float] = {}  # 按步隔离的等待起点

    # ─────────── 记账 ───────────

    def add_total(self, count: int) -> None:
        """双向修正分母；只动 `total`，不动 `done`（done 虚增会提前报 95）。"""
        try:
            growth = int(count)
        except (TypeError, ValueError):
            return
        if growth == 0:
            return
        if growth > 0:
            # 发现更多工作：用比例下限防回落，不用重定基虚增已完成步数
            if self.total > 0 and self.done > 0:
                self._earned_floor = max(self._earned_floor, self.done / self.total)
            self.total += growth
            return
        # 收缩：当场收到目标，下限 `done + 1`（至少留一步未完成，免得把没做完的事报成做完）
        # 不做逐步释放：那只会把同一个真实修正推迟到更晚、更容易变成收尾大跳
        self.total = max(self.done + 1, self.total + growth)

    def complete(self, count: int = 1, message: str = "", data: Optional[dict] = None,
                 key: Optional[str] = None) -> int:
        """登记已完成的调用步；带消息时按新档位立即上报（里程碑不节流）。"""
        try:
            moved = int(count)
        except (TypeError, ValueError):
            moved = 0
        if moved > 0:
            self.done = min(self.total, self.done + moved)
        if key is not None:
            self._wait_started.pop(key, None)   # 本步已完成：下一个同类等待从 0 起算
        if message:
            self._emit(message, self._target(), data=data, key=key)
        return self.percent

    # ─────────── 上报 ───────────

    def begin(self, message: str) -> int:
        return self._emit(message, self.START_PERCENT)

    def note(self, message: str, data: Optional[dict] = None,
             key: Optional[str] = None) -> int:
        return self._emit(message, self._target(), data=data, key=key)

    def finish(self, message: str = "完成") -> int:
        return self._emit(message, 100)

    def beat(self, message: str, suggested: Optional[float] = None,
             key: Optional[str] = None) -> bool:
        """心跳上报：只受节流窗口约束，percent 不变也照发（消息带该步自己的等待时长）。"""
        now = self._clock()
        if self._min_interval > 0 and self._last_tick_at is not None \
                and now - self._last_tick_at < self._min_interval:
            return False
        self._last_tick_at = now

        # 心跳与里程碑共用同一运行期下限，避免两套口径（否则会出现心跳低于里程碑档位）
        base = max(float(self.percent), float(self._target()))
        ceiling = max(base, float(self._beat_ceiling()))
        if suggested is None:
            target = heartbeat_ascent(base, ceiling)
        else:
            target = float(suggested)
        target = int(min(max(target, base), ceiling, float(self.RUN_CAP)))

        # 等待起点按 key 维护：并发多集时，别的集的里程碑不得把本步的计时归零
        waited = now - self._wait_started.setdefault(key or message, now)
        text = message if waited < self.WAIT_HINT_AFTER \
            else f"{message}，已等待 {self._format_wait(waited)}"
        self._emit(text, target, repeat=True)
        return True

    def heartbeat_window(self) -> Tuple[float, float]:
        """给 `_await_with_heartbeat` 的量程：当前档位 → 本步允许预支到的档位。"""
        base = max(float(self.percent), float(self._target()))
        return base, max(base, float(self._beat_ceiling()))

    # ─────────── 内部 ───────────

    def _ratio(self, done: Optional[int] = None) -> float:
        """进度比：真实已完成步数为基准，已挣得比例作下限。

        未完成全部记账步时上限压到 `CAP_RATIO`（=0.999），所以 95% 只会在
        `done >= total` 时出现，不会因分母放大或收缩而提前报成完成。
        """
        if self.total <= 0:
            return 0.0
        moved = self.done if done is None else done
        value = max(min(moved / self.total, 1.0), self._earned_floor)
        return value if moved >= self.total else min(value, self.CAP_RATIO)

    def _band(self, done: Optional[int] = None) -> int:
        if self.total <= 0:
            return self.FLOOR_PERCENT
        return min(self.RUN_CAP, self.FLOOR_PERCENT + int(self.RUN_SPAN * self._ratio(done)))

    def _next_band(self) -> int:
        """当前等待中的那一步完成后应到的档位。"""
        if self.total <= 0:
            return self.FLOOR_PERCENT
        return self._band(min(self.done + 1, self.total))

    def _beat_ceiling(self) -> int:
        """心跳可预支的上限：只吃掉下一步量程的一半，最后一步也不会提前显示 95%。"""
        band = self._band()
        return band + int((self._next_band() - band) * self.HEARTBEAT_SPEND)

    def _target(self) -> int:
        return max(self.FLOOR_PERCENT, self._band())

    @staticmethod
    def _format_wait(seconds: float) -> str:
        whole = int(seconds)
        if whole < 60:
            return f"{whole} 秒"
        return f"{whole // 60} 分 {whole % 60:02d} 秒"

    def _emit(self, message: str, percent: int, data: Optional[dict] = None,
              repeat: bool = False, key: Optional[str] = None) -> int:
        # 单一进度源的三条不变量：整数、只前进、运行期不越过 95（100 只来自 finish）。
        resolved = int(max(self.percent, min(100, int(percent))))
        if resolved > self.RUN_CAP and 100 != resolved:
            resolved = self.RUN_CAP
        if not repeat and data is None and resolved == self.percent and message == self._last_message:
            return self.percent      # 里程碑的重复上报去重（心跳走 repeat=True，不受此限）
        self.percent = resolved
        self._last_message = message
        if not repeat and key is not None:
            # 只有本步自己的里程碑才重置该步计时；并发跑的其它集不受影响
            self._wait_started.pop(key, None)
        self._report(message, resolved, data)
        return resolved


class StoryboardAgent(AgentInterface):
    def __init__(self):
        super().__init__(name="Storyboard")

    MIN_SHOT_DURATION = 2
    MIN_UNIT_DURATION = 2
    MIN_SEGMENT_DURATION = 5
    MAX_SEGMENT_DURATION = 15
    LONG_DIALOGUE_CHARS = 60
    LONG_ACTION_CHARS = 120
    DIALOGUE_CHUNK_TARGET_CHARS = 60
    DIALOGUE_CHUNK_MAX_CHARS = 75
    ACTION_CHUNK_TARGET_CHARS = 120
    ACTION_CHUNK_MAX_CHARS = 400
    SHOT_DIALOGUE_TARGET_CHARS = 30
    SHOT_ACTION_TARGET_CHARS = 60
    OPENING_SHOT_TYPES = {"中景", "全景"}
    # 形如名字、但不是说话人的标签词（字幕/音效等不能被当成台词行）
    SPEAKER_STOPWORDS = {
        "字幕", "字幕叠加", "音效", "音乐", "特效", "转场", "画面", "镜头",
        "人物", "角色", "场景", "地点", "时间", "标题", "片名", "主题",
        "说明", "备注", "总结", "建议", "旁白", "背景", "道具", "服装", "化妆",
        "特写", "近景", "中景", "全景", "空镜", "动作", "台词",
    }

    @staticmethod
    def _extract_json_array(text: str) -> Optional[List[dict]]:
        text = text.strip()
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
        try:
            result = json.loads(text)
            if isinstance(result, list):
                return result
        except json.JSONDecodeError:
            pass
        m = re.search(r"\[.*\]", text, re.DOTALL)
        if m:
            try:
                result = json.loads(m.group())
                if isinstance(result, list):
                    return result
            except json.JSONDecodeError:
                pass
        return None

    @staticmethod
    def _extract_json_object(text: str) -> Optional[dict]:
        text = text.strip()
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
        try:
            result = json.loads(text)
            if isinstance(result, dict):
                return result
        except json.JSONDecodeError:
            pass
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            try:
                result = json.loads(text[start:end + 1])
                if isinstance(result, dict):
                    return result
            except json.JSONDecodeError:
                pass
        return None

    @staticmethod
    def _clean_script_line(line: str) -> str:
        line = line.strip()
        line = re.sub(r"^[-*•]\s*", "", line)
        line = re.sub(r"^<action>\s*", "", line, flags=re.I)
        line = re.sub(r"\s*</action>$", "", line, flags=re.I)
        line = re.sub(r"\s+", " ", line)
        return line.strip()

    @staticmethod
    def _strip_markup(text: str) -> str:
        text = re.sub(r"^[#>\s]+", "", text.strip())
        text = text.strip("*_` \t")
        return text.strip()

    @staticmethod
    def _character_names(characters: List[dict]) -> List[str]:
        names = []
        for item in characters:
            name = str(item.get("name", "")).strip()
            if name:
                names.append(name)
        return sorted(set(names), key=len, reverse=True)

    @staticmethod
    def _setting_names(settings: List[dict]) -> List[str]:
        names = []
        for item in settings:
            name = str(item.get("name", "")).strip()
            if name:
                names.append(name)
            # 导入产物可能带别名（同一地点的其他叫法）
            for alias in item.get("aliases") or []:
                text = str(alias).strip()
                if text:
                    names.append(text)
        return sorted(set(names), key=len, reverse=True)

    @classmethod
    def _match_characters(cls, text: str, character_names: List[str]) -> List[str]:
        """Only use the existing character list as keywords; never invent names."""
        return [name for name in character_names if name and name in text]

    @staticmethod
    def _setting_matches_text(setting_name: str, text: str) -> bool:
        if setting_name in text:
            return True
        normalized = re.sub(r"[（）()【】\[\]\s]", "", setting_name)
        text_normalized = re.sub(r"\s", "", text)
        if normalized and normalized in text_normalized:
            return True
        base_name = re.sub(r"[（(].*?[）)]", "", setting_name).strip()
        return bool(base_name and base_name in text)

    @classmethod
    def _resolve_location(
        cls,
        text: str,
        current_location: str,
        setting_names: List[str],
        alias_map: Optional[Dict[str, str]] = None,
    ) -> str:
        mapping = alias_map or {}
        for name in setting_names:
            if cls._setting_matches_text(name, text):
                # 别名只用于匹配，落盘地点必须回规范名，否则下游取不到场景参考图
                return mapping.get(name, name)
        if current_location:
            return current_location
        fallback = setting_names[0] if setting_names else ""
        return mapping.get(fallback, fallback)

    @staticmethod
    def _alias_map(settings: List[dict]) -> Dict[str, str]:
        """别名 -> 规范场景名；规范名自身也映射到自己。"""
        mapping: Dict[str, str] = {}
        for item in settings:
            if not isinstance(item, dict):
                continue
            canonical = str(item.get("name", "")).strip()
            if not canonical:
                continue
            mapping[canonical] = canonical
            for alias in item.get("aliases") or []:
                text = str(alias).strip()
                if text:
                    mapping[text] = canonical
        return mapping

    @staticmethod
    def _canonical_location(location: str, alias_map: Dict[str, str]) -> str:
        text = str(location or "").strip()
        return alias_map.get(text, text)

    @classmethod
    def _parse_scene_header_parts(cls, line: str, setting_names: List[str]) -> Optional[dict]:
        clean = cls._strip_markup(line)
        if not clean:
            return None

        # Examples:
        # **第1集-第1场 日 内 高二三班教室**
        # **1-1 夜 内 锐创科技办公室**
        header_patterns = [
            r"^第\d+集\s*[-—]\s*第\d+场\s+(日|夜|晨|傍晚|深夜)\s+(内|外)\s+(.+)$",
            r"^\d+\s*[-—_]\s*\d+\s+(日|夜|晨|傍晚|深夜)\s+(内|外)\s+(.+)$",
            # 英文场志：Episode 1 - Scene 1 Day INT Office / Episode 1, Scene 1 … / Scene 1 …
            r"^(?:Episode\s+\d+\s*[-—,]\s*)?Scene\s+\d+\s+(day|night|morning|evening|dawn|dusk)\s+(INT\.?|EXT\.?|INT\.?/EXT\.?)\s+(.+)$",
            # 简写：1-1 Day INT Office
            r"^\d+\s*[-—]\s*\d+\s+(day|night|morning|evening|dawn|dusk)\s+(INT\.?|EXT\.?)\s+(.+)$",
        ]
        english_time = {
            "day": "日", "night": "夜", "morning": "晨",
            "evening": "傍晚", "dawn": "晨", "dusk": "傍晚",
        }
        english_space = {
            "int": "内", "ext": "外", "int/ext": "内/外",
        }
        for pattern in header_patterns:
            match = re.match(pattern, clean, flags=re.I)
            if not match:
                continue
            time_of_day = match.group(1).strip()
            scene_space = match.group(2).strip()
            time_of_day = english_time.get(time_of_day.lower(), time_of_day)
            scene_space_key = scene_space.lower().replace(".", "")
            scene_space = english_space.get(scene_space_key, scene_space)
            candidate = match.group(3).strip()
            for name in setting_names:
                if cls._setting_matches_text(name, candidate):
                    return {
                        "location": name,
                        "scene_time": time_of_day,
                        "scene_space": scene_space,
                        "scene_context": clean,
                    }
            return {
                "location": candidate[:40] or clean[:40],
                "scene_time": time_of_day,
                "scene_space": scene_space,
                "scene_context": clean,
            }
        return None

    @classmethod
    def _parse_scene_header(cls, line: str, setting_names: List[str]) -> Optional[str]:
        parts = cls._parse_scene_header_parts(line, setting_names)
        if not parts:
            return None
        return parts.get("location")

    @staticmethod
    def _is_metadata_line(line: str) -> bool:
        return bool(re.match(
            r"^(?:剧本名称|时长|风格|类型|标题|Title|Duration|Genre|Style)\s*[:：]",
            line, flags=re.I,
        ))

    @staticmethod
    def _is_end_marker(line: str) -> bool:
        return bool(re.match(r"^[（(]?(?:第.+集\s*)?完[）)]?$|^\(?THE END\)?$", line.strip(), flags=re.I))

    @staticmethod
    def _dialogue_parts(line: str) -> Optional[Tuple[str, str, str]]:
        """Return speaker, tone/action, dialogue when a line looks like dialogue."""
        match = re.match(r"^([^:：]{1,24}?)(?:[（(]([^）)]{0,40})[）)])?[:：]\s*(.+)$", line)
        if not match:
            return None
        speaker = match.group(1).strip()
        tone = (match.group(2) or "").strip()
        dialogue = match.group(3).strip()
        if not dialogue:
            return None
        # Avoid treating section labels as dialogue.
        if speaker in {"人物", "场景", "画面", "镜头", "地点", "时间"}:
            return None
        return speaker, tone, dialogue

    @classmethod
    def _annotation_duration(
        cls, annotation: Optional[dict], text: str = "", is_dialogue: bool = False
    ) -> Optional[int]:
        """导入质检给出的行级建议时长优先；对话/旁白取与字数估算的较大者，避免压短。"""
        if not isinstance(annotation, dict):
            return None
        try:
            seconds = int(float(annotation.get("duration")))
        except (TypeError, ValueError, OverflowError):
            return None
        seconds = max(cls.MIN_UNIT_DURATION, seconds)
        # 台词/旁白必须保证足够表达时间，时长只可上调不可因建议被压短；
        # 旁白传入的 is_dialogue 为 False，必须显式按字数估算，否则下限会退化成 2 秒
        if str(annotation.get("type") or "") in ("dialogue", "narration"):
            return max(seconds, cls._duration_for_script_unit(text, True))
        return seconds

    @classmethod
    def _duration_for_script_unit(
        cls, text: str, is_dialogue: bool, *, speaker: Optional[str] = None
    ) -> int:
        if not is_dialogue:
            visible_text = re.sub(r"\s+", "", text)
            return max(cls.MIN_UNIT_DURATION, 3 + len(visible_text) // 34)
        dialogue = cls._dialogue_parts(text)
        if speaker is None:
            dialogue_text = dialogue[2] if dialogue else text
        else:
            dialogue_text = dialogue[2] if dialogue and dialogue[0] == speaker else text
        visible_text = re.sub(r"\s+", "", dialogue_text)
        duration = (len(visible_text) + 4) // 5
        return max(cls.MIN_UNIT_DURATION, duration)

    @staticmethod
    def _visible_length(text: str) -> int:
        return len(re.sub(r"\s+", "", text))

    @staticmethod
    def _looks_like_speaker_name(speaker: str) -> bool:
        """角色名单为空时的兜底：纯名字才算说话人，序号/括号/加粗标记不算。"""
        return bool(re.fullmatch(r"[\u4e00-\u9fffA-Za-z·]{1,8}", str(speaker or "").strip()))

    @staticmethod
    def _spoken_seconds(text: str) -> int:
        visible = re.sub(r"\s+", "", str(text or ""))
        return (len(visible) + 4) // 5 if visible else 0

    @staticmethod
    def _action_seconds(text: str) -> int:
        visible = re.sub(r"\s+", "", str(text or ""))
        return 3 + len(visible) // 34 if visible else 0

    @classmethod
    def _annotation_suggestion(cls, annotation: Optional[dict]) -> Optional[int]:
        """模型给出的行级时长建议；非数字/非正数视为无建议。"""
        if not isinstance(annotation, dict):
            return None
        try:
            seconds = int(float(annotation.get("duration")))
        except (TypeError, ValueError, OverflowError):
            return None
        if seconds <= 0:
            return None
        return max(cls.MIN_UNIT_DURATION, min(cls.MAX_SEGMENT_DURATION, seconds))

    @classmethod
    def _split_action_dialogue(
        cls,
        line: str,
        character_names: List[str],
        *,
        annotation: Optional[dict] = None,
        is_narration: bool = False,
    ) -> Tuple[str, str, str, str]:
        """把一行拆成（动作, 台词, 说话人, 语气）；动作与台词各算各的时长。"""
        if is_narration:
            # 旁白整行按语速计时；「旁白」不作为可见说话人
            return "", line, "", ""
        if isinstance(annotation, dict):
            spoken = str(annotation.get("spoken_text") or "")
            action = str(annotation.get("action_text") or "")
            if spoken or action:
                if (not spoken or spoken in line) and (not action or action in line):
                    return action, spoken, str(annotation.get("speaker") or ""), str(annotation.get("tone") or "")
        dialogue = cls._dialogue_parts(line)
        if dialogue:
            speaker, tone, spoken = dialogue
            if speaker in character_names or (
                cls._looks_like_speaker_name(speaker) and speaker not in cls.SPEAKER_STOPWORDS
            ):
                index = line.find(spoken)
                action = line[:index].rstrip("：: ").strip() if index > 0 else ""
                if action == speaker.strip():
                    # 行首说话人前缀不是动作部分（纯台词行）
                    action = ""
                return action, spoken, speaker, tone
        # 行内回找：动作在前、台词在后（如「（动作）老周推着车…老周（笑）：小玲…」）
        for name in character_names:
            match = re.search(rf"{re.escape(name)}\s*(?:[（(][^）)]{{0,40}}[）)])?\s*[:：]", line)
            if not match:
                continue
            spoken = line[match.end():].strip()
            if spoken:
                return line[:match.start()].strip(), spoken, name, ""
        # 行内旁白（如表格行的「画面，旁白：…」）：之后按语速计时
        narration = re.search(r"(?:旁白|Narration|VO|V\.O\.)\s*[:：]", line)
        if narration and narration.start() > 0:
            spoken = line[narration.end():].strip()
            if spoken:
                return line[:narration.start()].strip(), spoken, "", ""
        # 引语：冒号后是引号包裹的文字（不要求引号在行尾）
        quote = re.search(r"[:：]\s*[“\"]([^”\"]{1,200})[”\"]", line)
        if quote:
            return line[:quote.start()].strip(), quote.group(1).strip(), "", ""
        return line, "", "", ""

    @classmethod
    def _split_text_by_width(cls, text: str, target_chars: int, max_chars: int) -> List[str]:
        """按可见字符宽度切分，优先句末/逗号/空白，硬切时仍逐字还原。"""
        if cls._visible_length(text) <= target_chars:
            return [text]
        parts: List[str] = []
        remaining = text
        while cls._visible_length(remaining) > target_chars:
            prefix = [0]
            sentence_ends: List[int] = []
            comma_ends: List[int] = []
            space_ends: List[int] = []
            for index, char in enumerate(remaining, 1):
                prefix.append(prefix[-1] + (0 if char.isspace() else 1))
                if prefix[-1] > max_chars:
                    break
                if char in "。！？!?；;\n":
                    sentence_ends.append(index)
                elif char in "，,、":
                    comma_ends.append(index)
                elif char.isspace():
                    space_ends.append(index)
            cut = None
            for candidates in (sentence_ends, comma_ends, space_ends):
                eligible = [index for index in candidates if prefix[index] <= target_chars]
                if eligible:
                    cut = eligible[-1]
                    break
            if cut is None:
                cut = next((index for index, count in enumerate(prefix) if count >= max_chars), len(remaining))
            cut = max(1, min(cut, len(remaining)))
            parts.append(remaining[:cut])
            remaining = remaining[cut:]
            if not remaining:
                break
        if remaining:
            parts.append(remaining)
        assert "".join(parts) == text
        assert all(parts), "非空原文不得产生空分片"
        return parts

    @classmethod
    def _split_unit_text(cls, text: str, is_speech: bool) -> List[str]:
        if is_speech:
            return cls._split_text_by_width(
                text, cls.DIALOGUE_CHUNK_TARGET_CHARS, cls.DIALOGUE_CHUNK_MAX_CHARS
            )
        return cls._split_text_by_width(
            text, cls.ACTION_CHUNK_TARGET_CHARS, cls.ACTION_CHUNK_MAX_CHARS
        )

    @classmethod
    def _is_entry_action(cls, text: str, character_names: List[str]) -> bool:
        if cls._dialogue_parts(text):
            return False
        if character_names and not cls._match_characters(text, character_names):
            return False
        return bool(re.search(
            r"(走进|走入|进入|进来|推门而入|推门进|冲进|闯进|踏进|来到|回到|走向(?:教室|办公室|会议室|厕所|房间|门口))",
            text,
        ))

    @classmethod
    def _annotate_episode_script(
        cls,
        script_text: str,
        characters: List[dict],
        settings: List[dict],
        annotations: Optional[List[dict]] = None,
        scene_spans: Optional[List[dict]] = None,
        line_offset: Optional[int] = None,
        baseline_line_count: Optional[int] = None,
    ) -> Tuple[str, List[dict]]:
        character_names = cls._character_names(characters)
        setting_names = cls._setting_names(settings)
        raw_lines = script_text.replace("\r\n", "\n").split("\n")

        alias_map = cls._alias_map(settings)
        # 画面描述行不单独成镜头：它的停留建议合并到同场景下一个动作/台词
        pending_scene_duration = 0

        # 导入标注是全局行号：只有标注未越界时整体启用，否则回退正则
        annotation_by_line: Dict[int, dict] = {}
        if isinstance(annotations, list) and annotations and line_offset is not None:
            try:
                max_line = max(
                    int(item.get("line", -1))
                    for item in annotations
                    if isinstance(item, dict)
                )
            except (TypeError, ValueError):
                max_line = -1
            if baseline_line_count is None or max_line < int(baseline_line_count):
                for item in annotations:
                    if not isinstance(item, dict):
                        continue
                    try:
                        annotation_by_line[int(item.get("line"))] = item
                    except (TypeError, ValueError):
                        continue
        use_annotations = bool(annotation_by_line)

        span_by_line: Dict[int, dict] = {}
        if use_annotations and isinstance(scene_spans, list):
            for span in scene_spans:
                if not isinstance(span, dict):
                    continue
                try:
                    from_line = int(span.get("from_line"))
                    to_line = int(span.get("to_line"))
                except (TypeError, ValueError):
                    continue
                for line_no in range(from_line, min(to_line, from_line + 2000) + 1):
                    span_by_line[line_no] = span

        annotated_lines: List[str] = []
        units: List[dict] = []
        current_location = cls._canonical_location(
            setting_names[0] if setting_names else "", alias_map
        )
        current_scene_time = ""
        current_scene_space = ""
        current_scene_context = ""
        scene_characters: List[str] = []
        scene_key = 0

        def append_unit_chunks(
            *, line: str, line_number: int, duration: int,
            is_dialogue: bool, is_narration: bool, speaker: str, tone: str,
            unit_characters: List[str], is_entry: bool, split_as_speech: bool = True,
            timecode: int = 0, spoken_text: str = "",
        ) -> None:
            nonlocal pending_scene_duration
            fragments = cls._split_unit_text(line, split_as_speech)
            part_count = len(fragments)
            source_unit_id = f"SRC{line_number:04d}"
            if part_count == 1:
                chunk_durations = [duration]
            else:
                # 固定预算按可见字数比例分配：同步计时后的 duration 已经是整行预算，
                # 不得再用逐片估算把总时长抬回去。
                budget = max(int(duration or 0), part_count * cls.MIN_UNIT_DURATION)
                budget = min(budget, part_count * cls.MAX_SEGMENT_DURATION)
                remaining = budget - part_count * cls.MIN_UNIT_DURATION
                weights = [max(1, cls._visible_length(fragment)) for fragment in fragments]
                weight_total = sum(weights)
                chunk_durations = [
                    cls.MIN_UNIT_DURATION + int(remaining * value / weight_total)
                    for value in weights
                ]
                leftover = budget - sum(chunk_durations)
                order = sorted(
                    range(part_count),
                    key=lambda index: (remaining * weights[index] / weight_total) % 1,
                    reverse=True,
                )
                for index in order:
                    if leftover <= 0:
                        break
                    if chunk_durations[index] < cls.MAX_SEGMENT_DURATION:
                        chunk_durations[index] += 1
                        leftover -= 1
                while leftover > 0:
                    index = max(range(part_count), key=lambda i: cls.MAX_SEGMENT_DURATION - chunk_durations[i])
                    add = min(leftover, cls.MAX_SEGMENT_DURATION - chunk_durations[index])
                    chunk_durations[index] += add
                    leftover -= add
            for part_index, fragment in enumerate(fragments, 1):
                chunk_duration = chunk_durations[part_index - 1]
                if part_index == 1 and pending_scene_duration:
                    chunk_duration = max(chunk_duration, pending_scene_duration)
                    pending_scene_duration = 0
                unit_id = f"U{len(units) + 1:03d}"
                units.append({
                    "unit_id": unit_id,
                    "source_unit_id": source_unit_id,
                    "part_index": part_index,
                    "part_count": part_count,
                    "original_text": line,
                    "source_text": fragment,
                    "line_number": line_number,
                    "text": fragment,
                    "duration": chunk_duration,
                    "is_dialogue": is_dialogue,
                    "is_narration": is_narration,
                    "speaker": speaker,
                    "tone": tone,
                    "characters": unit_characters[:],
                    "scene_characters": scene_characters[:],
                    "scene_key": scene_key,
                    "location": cls._resolve_location(
                        line, current_location, setting_names, alias_map
                    ),
                    "scene_time": current_scene_time,
                    "scene_space": current_scene_space,
                    "scene_context": current_scene_context,
                    "is_entry": is_entry and part_index == 1,
                    "timecode": int(timecode or 0),
                    "spoken_text": fragment if split_as_speech else spoken_text,
                })
                annotated_lines.append(f"[{chunk_duration}秒][{unit_id}] {fragment}")

        for line_number, raw_line in enumerate(raw_lines, 1):
            stripped = raw_line.strip()
            line = cls._clean_script_line(cls._strip_markup(stripped))
            if not line:
                continue
            global_line = (line_offset or 0) + (line_number - 1)
            annotation = annotation_by_line.get(global_line) if use_annotations else None
            if use_annotations:
                span = span_by_line.get(global_line)
                if span:
                    span_setting = str(span.get("setting") or "").strip()
                    if span_setting and span_setting != current_location:
                        current_location = span_setting
                        scene_key += 1
                        pending_scene_duration = 0
                        scene_characters = cls._match_characters(line, character_names)
            if annotation and annotation.get("type") in {
                "heading",
                "meta",
                "cast_block",
                "subtitle",
                "end_card",
            }:
                if annotation.get("type") == "heading":
                    # 场景标题即边界：上一场的画面描述停留不得泄漏到新场景
                    pending_scene_duration = 0
                    span = span_by_line.get(global_line) if use_annotations else None
                    # scene_spans 缺失或未覆盖该标题时，回退既有场景头解析
                    if not span:
                        header_parts = cls._parse_scene_header_parts(stripped, setting_names)
                        if header_parts:
                            scene_key += 1
                            current_location = cls._canonical_location(
                                header_parts.get("location", current_location), alias_map
                            )
                            current_scene_time = header_parts.get("scene_time", "")
                            current_scene_space = header_parts.get("scene_space", "")
                            current_scene_context = header_parts.get(
                                "scene_context", cls._strip_markup(stripped)
                            )
                            scene_characters = cls._match_characters(line, character_names)
                annotated_lines.append(line)
                continue
            if annotation and annotation.get("type") == "placeholder":
                duration = cls._annotation_duration(annotation) or 2
                append_unit_chunks(
                    line=line, line_number=line_number, duration=duration,
                    is_dialogue=False, is_narration=False, speaker="", tone="",
                    unit_characters=cls._match_characters(line, character_names), is_entry=False,
                )
                continue
            if cls._is_metadata_line(line) or cls._is_end_marker(line):
                annotated_lines.append(line)
                continue
            # 无行标注的旧产物/手改正文：叠加层行也不能被当成台词单元。
            if re.match(
                r"^(?:字幕|字幕叠加|音效|音乐|特效|转场)\s*(?:[（(][^）)]{0,20}[）)])?\s*[:：]",
                stripped, flags=re.I,
            ):
                annotated_lines.append(line)
                continue

            header_parts = cls._parse_scene_header_parts(stripped, setting_names)
            if header_parts:
                scene_key += 1
                pending_scene_duration = 0
                current_location = cls._canonical_location(
                    header_parts.get("location", current_location), alias_map
                )
                current_scene_time = header_parts.get("scene_time", "")
                current_scene_space = header_parts.get("scene_space", "")
                current_scene_context = header_parts.get("scene_context", cls._strip_markup(stripped))
                scene_characters = cls._match_characters(line, character_names)
                annotated_lines.append(cls._strip_markup(stripped))
                continue

            if re.match(r"^(?:人物|Characters)\s*[:：]", line, flags=re.I):
                scene_characters = cls._match_characters(line, character_names)
                annotated_lines.append(line)
                continue

            if annotation and annotation.get("type") in (
                "subtitle", "sfx", "effect", "transition", "caption", "ui_text", "non_content"
            ):
                # 叠加层与界面文字不产生剧本单元，只保留给分镜作为镜头描述上下文。
                annotated_lines.append(line)
                continue

            is_narration = bool(annotation and annotation.get("type") == "narration") or bool(
                re.match(r"^(?:旁白|Narration|VO|V\.O\.)\s*[:：]", stripped, flags=re.I)
            )
            is_action = bool(re.match(r"^<action>", stripped, flags=re.I)) or bool(re.search(r"</action>$", stripped, flags=re.I))
            if annotation and annotation.get("type") == "action":
                # 保真导入把普通动作正文标为 action，不能要求原文自带 <action> 标签
                is_action = True
            if annotation and annotation.get("type") == "scene_desc":
                # 画面描述不单独成 unit：文字并入相邻 unit 的动作部分取较大者。
                scene_desc_duration = cls._annotation_duration(annotation, line, False) or cls._action_seconds(line)
                if scene_desc_duration:
                    pending_scene_duration = max(pending_scene_duration, scene_desc_duration)
                annotated_lines.append(line)
                continue
            action_text, spoken_text, speaker, tone = cls._split_action_dialogue(
                line, character_names, annotation=annotation, is_narration=is_narration
            )
            has_spoken = bool(spoken_text)
            is_dialogue = has_spoken and not is_narration
            if not has_spoken and annotation and annotation.get("type") == "dialogue":
                # 导入标注为台词但规则拆不出台词（如纯动作行被误标）：按动作计时，不丢行。
                is_action = True
            if not has_spoken and not is_action and not is_narration:
                # 纯画面行不单独成 unit；其余「既不是台词也不是显式动作」的行按动作保留，
                # 不得整行丢弃（无行标注的生成/手改正文靠这条兜底）。
                if re.match(
                    r"^(?:【\s*画面描述\s*】|特写|近景|中景|全景|空镜|镜头|画面)\s*[:：]?",
                    stripped, flags=re.I,
                ):
                    annotated_lines.append(line)
                    continue
                is_action = True

            # 同步计时：动作与台词各算各的，取较大者；台词不低于语速下限。
            spoken_seconds = cls._spoken_seconds(spoken_text) if has_spoken else 0
            action_seconds = cls._action_seconds(action_text if has_spoken else line)
            duration = max(cls.MIN_UNIT_DURATION, spoken_seconds, action_seconds)
            suggestion = cls._annotation_suggestion(annotation)
            if suggestion is not None:
                if has_spoken:
                    duration = max(duration, suggestion, spoken_seconds)
                else:
                    duration = max(cls.MIN_UNIT_DURATION, min(cls.MAX_SEGMENT_DURATION, suggestion))
            if pending_scene_duration:
                duration = max(duration, pending_scene_duration)
                pending_scene_duration = 0
            # 旁白不自动创建可见人物（即使正文出现了人名）
            matched_chars = [] if is_narration else cls._match_characters(line, character_names)
            unit_chars = matched_chars[:]
            if is_dialogue and speaker:
                speaker_matches = cls._match_characters(speaker, character_names)
                if speaker_matches:
                    unit_chars = list(dict.fromkeys(speaker_matches + unit_chars))

            append_unit_chunks(
                line=line, line_number=line_number, duration=duration,
                is_dialogue=is_dialogue, is_narration=is_narration,
                speaker=speaker, tone=tone, unit_characters=unit_chars,
                is_entry=cls._is_entry_action(line, character_names),
                # 纯台词/旁白行按台词宽度切分；动作+台词同行默认不拆 unit，
                # 但整行超过单片段上限时必须切分，否则规划阶段必然超 15s 失败。
                split_as_speech=bool(spoken_text) and (
                    not action_text or int(duration or 0) > cls.MAX_SEGMENT_DURATION
                ),
                timecode=int(annotation.get("timecode") or 0) if isinstance(annotation, dict) else 0,
                spoken_text=spoken_text,
            )

        return "\n".join(annotated_lines), units

    @classmethod
    def _segment_plan_from_units(
        cls, ep_n: int, segment_number: int, items: List[dict], min_shot_duration: int = 2
    ) -> dict:
        characters: List[str] = []
        for item in items:
            for name in item.get("characters") or item.get("scene_characters") or []:
                if name not in characters:
                    characters.append(name)
        return {
            "episode_number": ep_n,
            "segment_number": segment_number,
            "location": items[0].get("location", "") if items else "",
            "scene_time": items[0].get("scene_time", "") if items else "",
            "scene_space": items[0].get("scene_space", "") if items else "",
            "scene_context": items[0].get("scene_context", "") if items else "",
            "characters": characters,
            "total_duration": sum(int(item.get("duration") or 0) for item in items),
            "min_shot_duration": max(2, int(min_shot_duration or 2)),
            "items": items,
        }

    @classmethod
    def _extract_plan_unit_ids(cls, seg: dict) -> List[str]:
        ids: List[str] = []
        for value in seg.get("unit_ids") or []:
            if isinstance(value, str) and re.match(r"^U\d{3,}$", value):
                ids.append(value)
        for item in seg.get("items") or []:
            if isinstance(item, dict):
                unit_id = item.get("unit_id")
                if isinstance(unit_id, str) and re.match(r"^U\d{3,}$", unit_id):
                    ids.append(unit_id)
        if not ids:
            raw = json.dumps(seg, ensure_ascii=False)
            ids = re.findall(r"\bU\d{3,}\b", raw)
        return list(dict.fromkeys(ids))

    @classmethod
    def _validate_segment_plan(
        cls,
        ep_n: int,
        raw_plan: List[dict],
        units: List[dict],
        *,
        min_shot_duration: int = 2,
        max_segments: Optional[int] = None,
    ) -> List[dict]:
        unit_by_id = {item["unit_id"]: item for item in units}
        source_ids = [item["unit_id"] for item in units]
        source_groups: Dict[str, List[dict]] = {}
        for item in units:
            source_id = str(item.get("source_unit_id") or item["unit_id"])
            source_groups.setdefault(source_id, []).append(item)
        for source_id, group in source_groups.items():
            expected = list(range(1, len(group) + 1))
            actual = [int(item.get("part_index") or 0) for item in group]
            if actual != expected or any(int(item.get("part_count") or 0) != len(group) for item in group):
                raise ValueError(f"来源分片编号不连续: {source_id}, parts={actual}")
        flat_ids: List[str] = []
        plans: List[dict] = []

        for seg in raw_plan:
            if not isinstance(seg, dict):
                raise ValueError("片段规划包含非对象元素")
            ids = cls._extract_plan_unit_ids(seg)
            if not ids:
                raise ValueError("片段缺少 unit_ids")
            for unit_id in ids:
                if unit_id not in unit_by_id:
                    raise ValueError(f"片段包含未知 unit_id: {unit_id}")
                if unit_id in flat_ids:
                    raise ValueError(f"片段重复引用 unit_id: {unit_id}")

            items = [unit_by_id[unit_id] for unit_id in ids]
            scene_keys = {item.get("scene_key") for item in items}
            if len(scene_keys) > 1:
                raise ValueError("片段跨场景，场景切换必须分片段")
            for idx, item in enumerate(items):
                if item.get("is_entry") and idx != 0:
                    raise ValueError(f"{item['unit_id']} 是入场动作，必须作为片段开头")

            for item in items:
                if int(item.get("duration") or 0) > cls.MAX_SEGMENT_DURATION:
                    raise ValueError(f"{item['unit_id']} 时长超出单片段上限 {cls.MAX_SEGMENT_DURATION}s")
            duration = sum(int(item.get("duration") or 0) for item in items)
            if duration > cls.MAX_SEGMENT_DURATION:
                raise ValueError(f"片段时长 {duration}s 超出上限 {cls.MAX_SEGMENT_DURATION}s")

            flat_ids.extend(ids)
            plans.append(
                cls._segment_plan_from_units(ep_n, len(plans) + 1, items, min_shot_duration)
            )

        if max_segments is not None and len(plans) > max_segments:
            raise ValueError(f"片段数 {len(plans)} 超过上限 {max_segments}")

        if flat_ids != source_ids:
            missing = [unit_id for unit_id in source_ids if unit_id not in flat_ids]
            extra = [unit_id for unit_id in flat_ids if unit_id not in source_ids]
            raise ValueError(f"片段规划动作/台词缺漏或乱序，missing={missing}, extra={extra}")
        flat_items = [unit_by_id[unit_id] for unit_id in flat_ids]
        for source_id, group in source_groups.items():
            positions = [
                index for index, item in enumerate(flat_items)
                if (item.get("source_unit_id") or item["unit_id"]) == source_id
            ]
            if positions != list(range(positions[0], positions[0] + len(group))):
                raise ValueError(f"来源分片被其他 unit 交叉插队: {source_id}")
            actual_parts = [int(flat_items[index].get("part_index") or 0) for index in positions]
            if actual_parts != list(range(1, len(group) + 1)):
                raise ValueError(f"来源分片顺序错误: {source_id}, parts={actual_parts}")
        return cls._merge_short_segments(plans)

    @classmethod
    def _merge_short_segments(cls, plans: List[dict]) -> List[dict]:
        """合并可合并的不足 5s 短片段（同场景、合并后不超 15s）。

        普通短片段向前并入；首项是入场动作的短片段只向后并入下一片段。
        """
        merged: List[dict] = []
        index = 0
        while index < len(plans):
            plan = plans[index]
            items = plan.get("items") or []
            if not items:
                index += 1
                continue
            duration = sum(int(item.get("duration") or 0) for item in items)
            # 入场短片只能向后并入：与下一片段同场景且合并后不超 15s
            if (
                duration < cls.MIN_SEGMENT_DURATION
                and items[0].get("is_entry")
                and index + 1 < len(plans)
                and plans[index + 1].get("items")
            ):
                nxt = plans[index + 1]
                nxt_items = nxt["items"]
                nxt_duration = sum(int(item.get("duration") or 0) for item in nxt_items)
                if (
                    nxt_items[0].get("scene_key") == items[-1].get("scene_key")
                    and duration + nxt_duration <= cls.MAX_SEGMENT_DURATION
                ):
                    plan["items"] = items + nxt_items
                    plan["total_duration"] = duration + nxt_duration
                    for name in nxt.get("characters") or []:
                        if name not in plan.setdefault("characters", []):
                            plan["characters"].append(name)
                    merged.append(plan)
                    index += 2
                    continue
            if (
                duration < cls.MIN_SEGMENT_DURATION
                and merged
                and not items[0].get("is_entry")
                and merged[-1]["items"][-1].get("scene_key") == items[0].get("scene_key")
                and sum(int(item.get("duration") or 0) for item in merged[-1]["items"]) + duration
                <= cls.MAX_SEGMENT_DURATION
            ):
                merged[-1]["items"].extend(items)
                merged[-1]["total_duration"] = sum(
                    int(item.get("duration") or 0) for item in merged[-1]["items"]
                )
                for name in plan.get("characters") or []:
                    if name not in merged[-1].get("characters", []):
                        merged[-1].setdefault("characters", []).append(name)
                index += 1
                continue
            merged.append(plan)
            index += 1
        for plan_index, plan in enumerate(merged, 1):
            plan["segment_number"] = plan_index
        return merged

    @classmethod
    def _fallback_segment_plan(cls, ep_n: int, units: List[dict]) -> List[dict]:
        plans: List[dict] = []
        current: List[dict] = []

        def flush_current():
            nonlocal current
            if not current:
                return
            plans.append(cls._segment_plan_from_units(ep_n, len(plans) + 1, current))
            current = []

        for unit in units:
            current_duration = sum(int(item.get("duration") or 0) for item in current)
            scene_changed = current and unit.get("scene_key") != current[-1].get("scene_key")
            entry_boundary = current and unit.get("is_entry")
            would_overflow = current and current_duration + int(unit.get("duration") or 0) > cls.MAX_SEGMENT_DURATION

            if scene_changed or entry_boundary or would_overflow:
                flush_current()
            current.append(unit)

        flush_current()
        return plans

    @staticmethod
    def _scene_item_payload(items: List[dict]) -> List[dict]:
        return [
            {
                "unit_id": item["unit_id"],
                "source_unit_id": item.get("source_unit_id", item["unit_id"]),
                "part_index": item.get("part_index", 1),
                "part_count": item.get("part_count", 1),
                "duration": item["duration"],
                "text": item["text"],
                "source_text": item.get("source_text", item["text"]),
                "original_text": item.get("original_text", item["text"]),
                "speaker": item.get("speaker", ""),
                "tone": item.get("tone", ""),
                "is_dialogue": item.get("is_dialogue", False),
                "is_narration": item.get("is_narration", False),
                "characters": item.get("characters", []),
                "is_entry": item.get("is_entry", False),
                "scene_context": item.get("scene_context", ""),
            }
            for item in items
        ]

    @classmethod
    def _review_context(
        cls, script_data: dict, script_meta: dict
    ) -> Tuple[List[dict], Optional[int]]:
        """返回可分镜消费的质检问题与建议总时长。

        - 正文修改后（stale）旧行号与旧时长都不可信，一律不注入；
        - 长文质检截断时问题清单仍可用，但总时长只代表节选，不得折算成每集目标。
        """
        review = script_data.get("import_review") if isinstance(script_data, dict) else None
        if not isinstance(review, dict) or review.get("stale"):
            return [], None
        issues = review.get("issues") if isinstance(review.get("issues"), list) else []
        coverage = review.get("coverage") if isinstance(review.get("coverage"), dict) else {}
        if coverage.get("truncated"):
            return issues, None
        return issues, (script_meta or {}).get("suggested_total_seconds")

    @classmethod
    def _episode_suggested_seconds(cls, script_context: dict) -> Optional[int]:
        """把全篇建议总时长折算成本集参考值；无建议时返回 None。"""
        try:
            suggested = int(script_context.get("suggested_total_seconds") or 0)
        except (TypeError, ValueError):
            suggested = 0
        if suggested <= 0:
            return None
        try:
            episode_count = max(1, int(script_context.get("episode_count") or 1))
        except (TypeError, ValueError):
            episode_count = 1
        return max(5, int(round(suggested / episode_count)))

    @classmethod
    def _build_planning_hint(cls, script_context: dict) -> str:
        """把目标时长、策略、片段上限与质检要点转成分镜规划提示。"""
        parts: List[str] = []
        target_seconds = script_context.get("target_duration_seconds")
        if target_seconds:
            policy_label = {
                "keep": "保留内容（不压缩）",
                "compress": "按目标压缩（台词不低于语速下限）",
                "pad": "补足到目标（只补非台词停留）",
            }.get(str(script_context.get("duration_policy") or ""), "仅提示不压缩")
            parts.append(
                f"本集目标时长约 {int(target_seconds)} 秒（策略：{policy_label}）；"
                f"片段总时长按此目标控制，不得为压缩删减台词或动作。"
            )
            max_segments = script_context.get("max_segments")
            if max_segments:
                parts.append(f"片段数量不得超过 {int(max_segments)} 个。")
            speech_floor = script_context.get("speech_floor")
            if speech_floor:
                parts.append(f"台词按正常语速合计约需 {int(speech_floor)} 秒，不得删减台词。")
        else:
            episode_seconds = cls._episode_suggested_seconds(script_context)
            if episode_seconds:
                parts.append(
                    f"本集建议总时长约 {episode_seconds} 秒（按内容完整与节奏舒适优先，可上下浮动）；"
                    f"请在 5-15 秒片段约束内合理规划片段数量，不要为凑时长删减或压缩内容。"
                )
        issues = script_context.get("review_issues")
        line_start = script_context.get("line_start")
        line_end = script_context.get("line_end")
        coords_ready = isinstance(line_start, int) and isinstance(line_end, int)
        # 坐标缺失时 fail-closed：宁可不用问题清单，也不把别集/全局行号注入
        if isinstance(issues, list) and issues and coords_ready:
            hints: List[str] = []
            for issue in issues:
                if not isinstance(issue, dict):
                    continue
                line_no = issue.get("line")
                # 多集时只注入本集行范围内的问题，避免把别集问题带进来
                if isinstance(line_no, int) and not (line_start <= line_no <= line_end):
                    continue
                problem = str(issue.get("problem") or "").strip()
                if not problem:
                    continue
                suggestion = str(issue.get("suggestion") or "").strip()
                # 单集正文没有行号标注，hint 不携带全局行号，避免跨集误映射
                suffix = f"（建议：{suggestion}）" if suggestion else ""
                hints.append(f"- {problem}{suffix}")
                if len(hints) >= 6:
                    break
            if hints:
                parts.append("剧本质检要点（分段与镜头设计时请规避）：\n" + "\n".join(hints))
        return "\n".join(parts) if parts else "无额外约束。"

    @classmethod
    def _build_segmentation_prompt(
        cls,
        ep_n: int,
        ep_t: str,
        annotated_script: str,
        characters: List[dict],
        settings: List[dict],
        retry_error: str = "",
        planning_hint: str = "",
    ) -> str:
        template = _get_storyboard_prompt("segment_plan", "zh")
        retry_feedback = ""
        if retry_error:
            retry_feedback = f"上一次输出未通过校验，错误原因：{retry_error}\n请根据这个错误修正输出。"
        from prompts.loader import format_prompt
        return format_prompt(
            template,
            episode_number=ep_n,
            episode_title=ep_t,
            annotated_script=annotated_script,
            asset_characters=json.dumps(characters, ensure_ascii=False),
            asset_settings=json.dumps(settings, ensure_ascii=False),
            retry_feedback=retry_feedback,
            planning_hint=planning_hint or "无额外约束。",
        )

    @classmethod
    def _build_segment_design_prompt(
        cls,
        ep_n: int,
        ep_t: str,
        plan: dict,
        style: str,
        retry_error: str = "",
        planning_hint: str = "",
    ) -> str:
        items_payload = cls._scene_item_payload(plan.get("items", []))
        segment_total = sum(int(item.get("duration") or 0) for item in plan.get("items", []))
        output_total = max(cls.MIN_SEGMENT_DURATION, segment_total)
        template = _get_storyboard_prompt("segment_design", "zh")
        retry_feedback = ""
        if retry_error:
            retry_feedback = f"上一次输出未通过校验，错误原因：{retry_error}\n请根据这个错误修正输出。"
        from prompts.loader import format_prompt
        return format_prompt(
            template,
            episode_number=ep_n,
            episode_title=ep_t,
            segment_number=plan.get("segment_number"),
            location=plan.get("location", ""),
            scene_time=plan.get("scene_time", ""),
            scene_space=plan.get("scene_space", ""),
            scene_context=plan.get("scene_context", ""),
            characters=json.dumps(plan.get("characters", []), ensure_ascii=False),
            total_duration=output_total,
            items=json.dumps(items_payload, ensure_ascii=False),
            style=style,
            retry_feedback=retry_feedback,
            planning_hint=planning_hint or "无额外约束。",
        )

    async def _query_json_array_with_retries(
        self,
        prompt: str,
        llm_model: str,
        sid: str,
        *,
        label: str,
        max_retries: int = 3,
    ) -> List[dict]:
        from models.llm_client import LLM

        loop = asyncio.get_running_loop()
        last_error: Optional[Exception] = None
        raw = ""
        for attempt in range(max_retries):
            try:
                llm = LLM()
                raw = await asyncio.to_thread(
                    self._cancellable_query,
                    llm,
                    prompt,
                    [],
                    llm_model,
                    False,
                    sid,
                    False,
                )
                extracted = self._extract_json_array(raw)
                if extracted is not None:
                    return extracted
                raise ValueError("模型输出不是 JSON 数组")
            except Exception as exc:
                last_error = exc
                logger.warning("[Storyboard] %s attempt %d failed: %s", label, attempt + 1, exc)
        logger.error("[Storyboard] %s failed after retries. Last raw: %s", label, raw[:2000])
        raise last_error or ValueError(f"{label} 失败")

    async def _query_json_object_with_retries(
        self,
        prompt: str,
        llm_model: str,
        sid: str,
        *,
        label: str,
        max_retries: int = 3,
    ) -> dict:
        from models.llm_client import LLM

        loop = asyncio.get_running_loop()
        last_error: Optional[Exception] = None
        raw = ""
        for attempt in range(max_retries):
            try:
                llm = LLM()
                raw = await asyncio.to_thread(
                    self._cancellable_query,
                    llm,
                    prompt,
                    [],
                    llm_model,
                    False,
                    sid,
                    False,
                )
                extracted = self._extract_json_object(raw)
                if extracted is not None:
                    return extracted
                raise ValueError("模型输出不是 JSON 对象")
            except Exception as exc:
                last_error = exc
                logger.warning("[Storyboard] %s attempt %d failed: %s", label, attempt + 1, exc)
        logger.error("[Storyboard] %s failed after retries. Last raw: %s", label, raw[:2000])
        raise last_error or ValueError(f"{label} 失败")

    @classmethod
    def _normalize_shot_type(cls, value: Any, *, first: bool = False) -> str:
        text = str(value or "")
        if "全景" in text:
            shot_type = "全景"
        elif "中景" in text:
            shot_type = "中景"
        elif "近景" in text or "特写" in text:
            shot_type = "近景"
        else:
            shot_type = "中景"
        # 取消首镜头强制：不再把片段首个 shot 改写成中景/全景（first 仅为兼容旧调用点）
        return shot_type

    @staticmethod
    def _coalesce_shot_fragments(fragments: List[dict], max_count: int) -> List[dict]:
        merged = [dict(fragment) for fragment in fragments]
        while len(merged) > max_count:
            pair_index = min(
                range(len(merged) - 1),
                key=lambda index: (
                    StoryboardAgent._visible_length(merged[index]["source_text"])
                    + StoryboardAgent._visible_length(merged[index + 1]["source_text"])
                ),
            )
            left, right = merged[pair_index], merged[pair_index + 1]
            merged_source = left["source_text"] + right["source_text"]
            merged[pair_index:pair_index + 2] = [{
                "source_text": merged_source,
                "content": f"{left['content']} {right['content']} 原文：{merged_source}",
                "shot_type": left.get("shot_type", "中景"),
            }]
        return merged

    @classmethod
    def _allocate_item_shot_durations(
        cls, item: dict, fragments: List[dict], min_shot_duration: int = 2
    ) -> List[int]:
        budget = max(cls.MIN_SHOT_DURATION, int(item.get("duration") or cls.MIN_SHOT_DURATION))
        floor = max(cls.MIN_SHOT_DURATION, int(min_shot_duration or cls.MIN_SHOT_DURATION))
        fragments = cls._coalesce_shot_fragments(fragments, max(1, budget // floor))
        count = len(fragments)
        remaining = budget - count * cls.MIN_SHOT_DURATION
        weights = [max(1, cls._visible_length(fragment["source_text"])) for fragment in fragments]
        weight_total = sum(weights)
        durations = [cls.MIN_SHOT_DURATION + int(remaining * weight / weight_total) for weight in weights]
        durations[-1] += budget - sum(durations)
        return durations

    @classmethod
    def _opening_camera_prefix(cls, shot_type: str, characters: List[str]) -> str:
        subject = "、".join(characters) if characters else "片段中的所有人物"
        return f"{shot_type}，平视机位，镜头同时拍到{subject}，站位：主要人物面向镜头或彼此成自然对话关系分布。"

    @classmethod
    def _normalize_segment_design(cls, ep_n: int, plan: dict, raw_design: dict) -> dict:
        items = plan.get("items", [])
        raw_shots = raw_design.get("shots") if isinstance(raw_design, dict) else None
        if not isinstance(raw_shots, list) or not raw_shots:
            raise ValueError("片段设计缺少 shots")
        if any(not isinstance(shot, dict) for shot in raw_shots):
            raise ValueError("片段设计包含非对象 shot")

        expected_ids = [item["unit_id"] for item in items]
        has_unit_ids = [isinstance(shot.get("unit_id"), str) and bool(shot.get("unit_id")) for shot in raw_shots]
        if any(has_unit_ids) and not all(has_unit_ids):
            raise ValueError("片段设计 unit_id 部分缺失")

        grouped: List[tuple] = []
        positional_legacy = not all(has_unit_ids)
        if all(has_unit_ids):
            seen = set()
            current_id = None
            for raw_shot in raw_shots:
                unit_id = raw_shot["unit_id"]
                if unit_id not in expected_ids:
                    raise ValueError(f"片段设计包含未知 unit_id: {unit_id}")
                if unit_id != current_id:
                    if unit_id in seen:
                        raise ValueError(f"同一 item 的 shots 不连续: {unit_id}")
                    seen.add(unit_id)
                    current_id = unit_id
                    grouped.append((unit_id, []))
                grouped[-1][1].append(raw_shot)
            if [unit_id for unit_id, _ in grouped] != expected_ids:
                raise ValueError("片段设计 unit_id 缺失或乱序")
        else:
            if len(raw_shots) != len(items):
                raise ValueError("片段设计 shots 数量与 items 不一致")
            grouped = [(item["unit_id"], [raw_shot]) for item, raw_shot in zip(items, raw_shots)]

        shots: List[dict] = []
        characters = plan.get("characters", [])
        for item, (_, raw_group) in zip(items, grouped):
            fragments: List[dict] = []
            for raw_shot in raw_group:
                source_text = str(raw_shot.get("source_text") or ("" if not positional_legacy else item.get("source_text", item["text"])))
                content = str(raw_shot.get("content") or "").strip()
                if not source_text.strip():
                    raise ValueError(f"{item['unit_id']} 的 shot 缺少 source_text")
                if not content or source_text not in content:
                    raise ValueError(f"{item['unit_id']} 的 content 未包含 source_text")
                fragments.append({
                    "source_text": source_text,
                    "content": content,
                    "shot_type": cls._normalize_shot_type(raw_shot.get("shot_type")),
                })
            if "".join(fragment["source_text"] for fragment in fragments) != item.get("source_text", item["text"]):
                raise ValueError(f"{item['unit_id']} 的 source_text 拼接与原文不一致")
            durations = cls._allocate_item_shot_durations(
                item, fragments, int(plan.get("min_shot_duration") or 2)
            )
            fragments = cls._coalesce_shot_fragments(fragments, len(durations))
            for fragment, duration in zip(fragments, durations):
                shots.append({
                    "shot_number": len(shots) + 1,
                    "unit_id": item["unit_id"],
                    "source_unit_id": item.get("source_unit_id", item["unit_id"]),
                    "part_index": item.get("part_index", 1),
                    "part_count": item.get("part_count", 1),
                    "source_text": fragment["source_text"],
                    "shot_type": cls._normalize_shot_type(fragment.get("shot_type"), first=(len(shots) == 0)),
                    "duration": duration,
                    "content": fragment["content"],
                })

        return cls._segment_from_shots(
            ep_n,
            int(plan.get("segment_number") or 1),
            plan.get("location", ""),
            shots,
            characters,
            plan.get("scene_time", ""),
            plan.get("scene_space", ""),
            plan.get("scene_context", ""),
        )

    @classmethod
    def _fallback_design_segment(cls, ep_n: int, plan: dict) -> dict:
        characters = plan.get("characters", [])
        shots: List[dict] = []
        for item in plan.get("items", []):
            is_speech = bool(item.get("is_dialogue") or item.get("is_narration"))
            target = cls.SHOT_DIALOGUE_TARGET_CHARS if is_speech else cls.SHOT_ACTION_TARGET_CHARS
            max_chars = cls.DIALOGUE_CHUNK_MAX_CHARS if is_speech else cls.ACTION_CHUNK_MAX_CHARS
            source_fragments = cls._split_text_by_width(item.get("source_text", item["text"]), target, max_chars)
            fragments: List[dict] = []
            for source_text in source_fragments:
                global_index = len(shots) + len(fragments)
                shot_type = "中景" if global_index == 0 or is_speech else "全景"
                content = cls._make_shot_content(
                    shot_type=shot_type,
                    line=source_text,
                    characters=item.get("characters") or characters,
                    is_dialogue=bool(item.get("is_dialogue")),
                    speaker=item.get("speaker") or "角色",
                    tone=item.get("tone") or "",
                )
                fragments.append({"source_text": source_text, "content": content, "shot_type": shot_type})
            durations = cls._allocate_item_shot_durations(
                item, fragments, int(plan.get("min_shot_duration") or 2)
            )
            fragments = cls._coalesce_shot_fragments(fragments, len(durations))
            for fragment, duration in zip(fragments, durations):
                shots.append({
                    "shot_number": len(shots) + 1,
                    "unit_id": item["unit_id"],
                    "source_unit_id": item.get("source_unit_id", item["unit_id"]),
                    "part_index": item.get("part_index", 1),
                    "part_count": item.get("part_count", 1),
                    "source_text": fragment["source_text"],
                    "shot_type": cls._normalize_shot_type(fragment.get("shot_type"), first=(len(shots) == 0)),
                    "duration": duration,
                    "content": fragment["content"],
                })
        return cls._segment_from_shots(
            ep_n,
            int(plan.get("segment_number") or 1),
            plan.get("location", ""),
            shots,
            characters,
            plan.get("scene_time", ""),
            plan.get("scene_space", ""),
            plan.get("scene_context", ""),
        )

    @staticmethod
    def _staging_continuity_payload(segments: List[dict]) -> List[dict]:
        payload: List[dict] = []
        for seg in segments:
            payload.append({
                "segment_number": seg.get("segment_number"),
                "location": seg.get("location", ""),
                "scene_context": seg.get("scene_context", ""),
                "scene_space": seg.get("scene_space", ""),
                "characters": seg.get("characters", []),
                "shots": [
                    {
                        "shot_number": shot.get("shot_number"),
                        "shot_type": shot.get("shot_type", ""),
                        "content": shot.get("content", ""),
                    }
                    for shot in seg.get("shots", [])
                    if isinstance(shot, dict)
                ],
            })
        return payload

    @classmethod
    def _build_staging_continuity_prompt(
        cls,
        ep_n: int,
        ep_t: str,
        segments: List[dict],
        retry_error: str = "",
    ) -> str:
        template = _get_storyboard_prompt("staging_continuity", "zh")
        retry_feedback = ""
        if retry_error:
            retry_feedback = f"上一次输出未通过校验，错误原因：{retry_error}\n请根据这个错误修正输出。"
        from prompts.loader import format_prompt
        return format_prompt(
            template,
            episode_number=ep_n,
            episode_title=ep_t,
            segments=json.dumps(cls._staging_continuity_payload(segments), ensure_ascii=False, indent=2),
            retry_feedback=retry_feedback,
        )

    @staticmethod
    def _apply_staging_continuity_patches(segments: List[dict], review: dict) -> int:
        patches = review.get("patches") if isinstance(review, dict) else None
        if not isinstance(patches, list):
            raise ValueError("站位连续性检查输出缺少 patches 数组")

        segment_by_number = {
            int(seg.get("segment_number") or 0): seg
            for seg in segments
            if isinstance(seg, dict)
        }
        updates: List[Tuple[dict, str]] = []
        for patch in patches:
            if not isinstance(patch, dict):
                raise ValueError("站位连续性补丁包含非对象元素")
            try:
                segment_number = int(patch.get("segment_number"))
                shot_number = int(patch.get("shot_number"))
            except (TypeError, ValueError):
                raise ValueError(f"站位连续性补丁编号无效: {patch}")
            content = str(patch.get("content") or "").strip()
            if not content:
                raise ValueError(f"站位连续性补丁 content 为空: {patch}")

            seg = segment_by_number.get(segment_number)
            if not seg:
                raise ValueError(f"站位连续性补丁引用未知片段: {segment_number}")
            shot = next(
                (item for item in seg.get("shots", []) if int(item.get("shot_number") or 0) == shot_number),
                None,
            )
            if not shot:
                raise ValueError(f"站位连续性补丁引用未知分镜: segment={segment_number}, shot={shot_number}")
            updates.append((shot, content))

        for shot, content in updates:
            shot["content"] = content
        return len(updates)

    async def _fix_episode_staging_continuity(
        self,
        ep_n: int,
        ep_t: str,
        segments: List[dict],
        llm_model: str,
        sid: str,
        *,
        progress: Optional["_StoryboardProgress"] = None,
        heartbeat: Optional[Callable[..., Awaitable[Any]]] = None,
    ) -> List[dict]:
        last_error: Optional[Exception] = None
        for attempt in range(2):
            if attempt and progress is not None:
                # 重试是多出来的工作量：先登记权重，再发一条可观察的消息（不改重试/重试预算）
                # 重试从 0 起算等待时长，所以带上本步的 key
                progress.add_total(1)
                progress.note(f"第 {ep_n} 集人物站位连续性检查重试（第 {attempt + 1}/2 次）",
                              key=f"ep{ep_n}:continuity")
            try:
                prompt = self._build_staging_continuity_prompt(
                    ep_n,
                    ep_t,
                    segments,
                    retry_error=str(last_error) if last_error else "",
                )
                query = self._query_json_object_with_retries(
                    prompt,
                    llm_model,
                    sid,
                    label=f"第 {ep_n} 集人物站位连续性检查",
                    max_retries=1,
                )
                review = await (heartbeat(query, f"第 {ep_n} 集正在检查人物站位连续性，模型仍在返回",
                                         f"ep{ep_n}:continuity")
                                if heartbeat else query)
                applied = self._apply_staging_continuity_patches(segments, review)
                issues = review.get("issues") if isinstance(review, dict) else []
                if applied:
                    logger.info("[Storyboard] Episode %s staging continuity fixed %d shots. issues=%s", ep_n, applied, issues)
                else:
                    logger.info("[Storyboard] Episode %s staging continuity passed.", ep_n)
                return segments
            except Exception as exc:
                last_error = exc
                logger.warning("[Storyboard] Episode %s staging continuity attempt %d failed: %s", ep_n, attempt + 1, exc)
            finally:
                # 一次尝试就是一步工作量：无论成功、模型失败还是校验失败都要记账，
                # 否则收尾的档位会被未记账的失败尝试留在 95 以下。
                if progress is not None:
                    progress.complete(1, key=f"ep{ep_n}:continuity")
        logger.warning("[Storyboard] Episode %s staging continuity check skipped after retries: %s", ep_n, last_error)
        return segments

    async def _plan_episode_segments(
        self,
        ep_n: int,
        ep_t: str,
        annotated_script: str,
        units: List[dict],
        characters: List[dict],
        settings: List[dict],
        llm_model: str,
        sid: str,
        planning_hint: str = "",
        min_shot_duration: int = 2,
        max_segments: Optional[int] = None,
    ) -> List[dict]:
        last_error: Optional[Exception] = None
        for attempt in range(3):
            try:
                prompt = self._build_segmentation_prompt(
                    ep_n,
                    ep_t,
                    annotated_script,
                    characters,
                    settings,
                    retry_error=str(last_error) if last_error else "",
                    planning_hint=planning_hint,
                )
                raw_plan = await self._query_json_array_with_retries(
                    prompt,
                    llm_model,
                    sid,
                    label=f"第 {ep_n} 集片段规划",
                    max_retries=1,
                )
                return self._validate_segment_plan(
                    ep_n, raw_plan, units,
                    min_shot_duration=min_shot_duration, max_segments=max_segments,
                )
            except Exception as exc:
                last_error = exc
                logger.warning("[Storyboard] Episode %s segment plan validation attempt %d failed: %s", ep_n, attempt + 1, exc)

        logger.warning("[Storyboard] Episode %s falling back to deterministic segment plan: %s", ep_n, last_error)
        return self._fallback_segment_plan(ep_n, units)

    async def _design_one_segment(
        self,
        ep_n: int,
        ep_t: str,
        plan: dict,
        style: str,
        llm_model: str,
        sid: str,
        planning_hint: str = "",
    ) -> dict:
        last_error: Optional[Exception] = None
        for attempt in range(3):
            try:
                prompt = self._build_segment_design_prompt(
                    ep_n,
                    ep_t,
                    plan,
                    style,
                    retry_error=str(last_error) if last_error else "",
                    planning_hint=planning_hint,
                )
                raw_design = await self._query_json_object_with_retries(
                    prompt,
                    llm_model,
                    sid,
                    label=f"第 {ep_n} 集片段 {plan.get('segment_number')} 分镜设计",
                    max_retries=1,
                )
                return self._normalize_segment_design(ep_n, plan, raw_design)
            except Exception as exc:
                last_error = exc
                logger.warning(
                    "[Storyboard] Episode %s segment %s design attempt %d failed: %s",
                    ep_n,
                    plan.get("segment_number"),
                    attempt + 1,
                    exc,
                )

        logger.warning(
            "[Storyboard] Episode %s segment %s falling back to deterministic design: %s",
            ep_n,
            plan.get("segment_number"),
            last_error,
        )
        return self._fallback_design_segment(ep_n, plan)

    @staticmethod
    def _render_annotated_script(annotated_script: str, units: List[dict]) -> str:
        """预算缩放后重渲染规划输入：只替换 unit 行的时长，不重新标注。"""
        by_id = {str(unit.get("unit_id")): unit for unit in units}
        rendered: List[str] = []
        for line in str(annotated_script or "").split("\n"):
            match = re.match(r"^\[(\d+)秒\]\[(U\d+)\]\s*(.*)$", line)
            if match and match.group(2) in by_id:
                unit = by_id[match.group(2)]
                rendered.append(
                    f"[{int(unit.get('duration') or 0)}秒][{unit.get('unit_id')}] {unit.get('text')}"
                )
            else:
                rendered.append(line)
        return "\n".join(rendered)

    @classmethod
    def _apply_timecode_floor(cls, units: List[dict], target_seconds: Any) -> None:
        """时间码只作参考：unit 取 max(内容, 时间码)；会把总时长拉超目标 1.2 倍时不用。"""
        if not units or not any(int(unit.get("timecode") or 0) for unit in units):
            return
        content_total = sum(int(unit.get("duration") or 0) for unit in units)
        floored_total = sum(
            max(int(unit.get("duration") or 0), int(unit.get("timecode") or 0)) for unit in units
        )
        try:
            target = int(target_seconds or 0)
        except (TypeError, ValueError):
            target = 0
        if target > 0 and floored_total > target * 1.2 and content_total <= target * 1.2:
            # 时间码会把总时长拉超；按内容估算，差距由时长提示展示。
            return
        for unit in units:
            timecode = int(unit.get("timecode") or 0)
            if timecode > int(unit.get("duration") or 0):
                unit["duration"] = timecode

    @staticmethod
    def _apply_duration_budget(
        units: List[dict],
        target_seconds: Any,
        ep_n: int,
        progress_note: Optional[Callable[[str], None]] = None,
        advisory: bool = False,
        policy: Optional[str] = None,
    ) -> List[dict]:
        """按用户策略处理单元时长；advisory/keep 只提示，compress 按比例，pad 只补非台词。"""
        try:
            target = int(target_seconds or 0)
        except (TypeError, ValueError):
            target = 0
        if target <= 0 or not units:
            return units
        total = sum(int(unit.get("duration") or 0) for unit in units)
        if policy == "pad":
            # 补足策略在低于目标时也要生效：只增加非台词停留。
            duration_target.normalize_to_target(units, target)
            if progress_note:
                progress_note(f"第 {ep_n} 集已按目标补足非台词停留（台词不变）")
            return units
        if policy == "compress":
            # 台词接近语速下限时压缩只会因片段补时变长：直接按保留内容处理（审核 C）。
            speech_floor = sum(duration_target.unit_speech_floor(unit) for unit in units)
            minimum = max(speech_floor, 5 * max(1, -(-speech_floor // 15)))
            if minimum >= total * 0.95:
                if progress_note:
                    progress_note(
                        f"第 {ep_n} 集内容已接近语速下限（最低可达约 {minimum}s），按保留内容生成"
                    )
                return units
        if total <= target * 1.2:
            return units
        if advisory or policy == "keep":
            if progress_note:
                progress_note(
                    f"第 {ep_n} 集按内容需要约 {total}s，超出目标 {target}s，按叙事完整优先保留"
                )
            return units
        if policy == "pad":
            duration_target.normalize_to_target(units, target)
            if progress_note:
                progress_note(f"第 {ep_n} 集已按目标补足非台词停留（台词不变）")
            return units
        ratio = target / total if total else 1
        for unit in units:
            scaled = max(2, int(round(int(unit.get("duration") or 2) * ratio)))
            if unit.get("is_dialogue") or unit.get("is_narration"):
                scaled = max(scaled, duration_target.unit_speech_floor(unit))
            unit["duration"] = scaled
        scaled = sum(int(unit.get("duration") or 0) for unit in units)
        if scaled > target * 1.2 and progress_note:
            progress_note(
                f"第 {ep_n} 集内容超出目标时长（{scaled}s > {target}s），已按语速下限压缩"
            )
        return units

    async def _design_episode_storyboard(
        self,
        ep_n: int,
        ep_t: str,
        ep_c: str,
        characters: List[dict],
        settings: List[dict],
        style: str,
        llm_model: str,
        sid: str,
        progress_note: Optional[Callable[[str], None]] = None,
        script_context: Optional[dict] = None,
        *,
        progress: Optional["_StoryboardProgress"] = None,
    ) -> List[dict]:
        context = script_context or {}

        async def _heartbeat(step: Awaitable, message: str, key: str):
            """长耗时步骤期间的心跳推进；量程与等待计时都由单一进度源掌管。"""
            if progress is None:
                return await step
            start, cap = progress.heartbeat_window()
            return await self._await_with_heartbeat(
                step,
                start=start,
                cap=cap,
                message=message,
                log=lambda percent, beat_message: progress.beat(beat_message, percent, key),
                interval=HEARTBEAT_INTERVAL_SECONDS,
            )

        annotated_script, units = self._annotate_episode_script(
            ep_c,
            characters,
            settings,
            annotations=context.get("annotations"),
            scene_spans=context.get("scene_spans"),
            line_offset=context.get("line_start"),
            baseline_line_count=context.get("baseline_line_count"),
        )
        if not units:
            raise Exception(f"第 {ep_n} 集未能识别出动作或台词")
        target_seconds = int(context.get("target_duration_seconds") or 0)
        self._apply_timecode_floor(units, context.get("target_duration_seconds"))
        self._apply_duration_budget(
            units,
            context.get("target_duration_seconds"),
            ep_n,
            progress_note,
            advisory=bool(context.get("duration_budget_advisory")),
            policy=context.get("duration_policy"),
        )
        # 容差内归一：无策略且总时长在 0.8–1.2 倍之间时轻量归一到目标（不弹窗）。
        if not context.get("duration_policy") and target_seconds:
            total_now = sum(int(unit.get("duration") or 0) for unit in units)
            if 0.8 * target_seconds <= total_now <= 1.2 * target_seconds:
                duration_target.normalize_to_target(units, target_seconds)
        # 预算缩放后重新渲染规划输入（F12）：不再调用标注函数，避免时长被算回原值。
        annotated_script = self._render_annotated_script(annotated_script, units)

        logger.info("[Storyboard] Episode %s annotated %d script units", ep_n, len(units))
        if progress_note:
            progress_note(f"第 {ep_n} 集已完成时长标注，正在划分片段")
        # 有目标时单个镜头不少于 3 秒；片段数上限按实际总时长（不是目标）与场景数取大。
        has_target = bool(context.get("target_duration_seconds"))
        min_shot_duration = 3 if has_target else 2
        scene_count = len({unit.get("scene_key") for unit in units}) or 1
        total_after_budget = sum(int(unit.get("duration") or 0) for unit in units)
        max_segments = (
            max(total_after_budget // self.MIN_SEGMENT_DURATION, scene_count)
            if total_after_budget else None
        )
        planning_hint = self._build_planning_hint({
            **context,
            "max_segments": max_segments,
            "speech_floor": sum(duration_target.unit_speech_floor(unit) for unit in units),
        })
        plans = await _heartbeat(
            self._plan_episode_segments(
                ep_n,
                ep_t,
                annotated_script,
                units,
                characters,
                settings,
                llm_model,
                sid,
                planning_hint=planning_hint,
                min_shot_duration=min_shot_duration,
                max_segments=max_segments,
            ),
            f"第 {ep_n} 集正在划分片段，模型仍在返回",
            f"ep{ep_n}:plan",
        )
        if not plans:
            raise Exception(f"第 {ep_n} 集片段规划失败")
        if progress is not None:
            # 真实片段数此时才已知：先双向修正分母，再为本步记账（key 交回该步的等待计时）
            progress.add_total(len(plans) - int(context.get("estimated_segments") or 0))
            progress.complete(1, f"第 {ep_n} 集已规划 {len(plans)} 个片段，正在设计分镜",
                              key=f"ep{ep_n}:plan")
        elif progress_note:
            progress_note(f"第 {ep_n} 集已规划 {len(plans)} 个片段，正在设计分镜")

        logger.info("[Storyboard] Episode %s planned %d segments; designing in parallel", ep_n, len(plans))

        async def _tagged(index: int, awaitable) -> Tuple[int, dict]:
            return index, await awaitable

        tasks = [
            _tagged(index, self._design_one_segment(
                ep_n, ep_t, plan, style, llm_model, sid, planning_hint=planning_hint
            ))
            for index, plan in enumerate(plans)
        ]
        # 片段设计并发跑、但完成时刻各不相同：按完成逐个推进进度（gather 只能等全部返完）。
        # 每一项都经 _heartbeat 等待，长时间没有片段返回时进度也会渐近推进。
        # 输出顺序仍按 segment_number（同值时按原输入序）→ 与 gather 时代逐字一致。
        designed: List[Tuple[int, int, dict]] = []
        for finished in asyncio.as_completed(tasks):
            plan_index, segment = await _heartbeat(
                finished,
                f"第 {ep_n} 集分镜设计中（已返回 {len(designed)}/{len(plans)}），模型仍在返回",
                f"ep{ep_n}:segments",
            )
            designed.append((int(segment.get("segment_number") or 0), plan_index, segment))
            if progress is not None:
                progress.complete(
                    1,
                    f"第 {ep_n} 集分镜已设计完 {len(designed)}/{len(plans)} 个片段",
                    key=f"ep{ep_n}:segments",   # 每个片段返回后重新起算下一个片段的等待时长
                )
            elif progress_note:
                progress_note(f"第 {ep_n} 集分镜已设计完 {len(designed)}/{len(plans)} 个片段")
        designed.sort(key=lambda item: (item[0], item[1]))
        segments = [item[2] for item in designed]
        self._validate_episode_source_coverage(ep_n, segments, units)
        pre_continuity = copy.deepcopy(segments)
        logger.info("[Storyboard] Episode %s checking staging continuity", ep_n)
        if progress is not None:
            # 连续性检查从 0 起算等待时长（上一阶段的计时到此作废）
            progress.note(f"第 {ep_n} 集正在检查人物站位连续性", key=f"ep{ep_n}:continuity")
        elif progress_note:
            progress_note(f"第 {ep_n} 集正在检查人物站位连续性")
        segments = await self._fix_episode_staging_continuity(
            ep_n, ep_t, segments, llm_model, sid, progress=progress, heartbeat=_heartbeat
        )
        try:
            self._validate_episode_source_coverage(ep_n, segments, units)
        except ValueError as exc:
            logger.warning("[Storyboard] Episode %s continuity result rejected: %s", ep_n, exc)
            segments = pre_continuity
            self._validate_episode_source_coverage(ep_n, segments, units)
        return segments

    @classmethod
    def _estimate_duration(cls, text: str, is_dialogue: bool) -> int:
        """Legacy heuristic duration in seconds."""
        visible_text = re.sub(r"[“”\"'，。！？、,.!?；;：:\s]", "", text)
        if is_dialogue:
            duration = 3 + len(visible_text) // 18
        else:
            duration = 3 + len(visible_text) // 34
        return max(cls.MIN_SHOT_DURATION, min(duration, cls.MAX_SEGMENT_DURATION))

    @staticmethod
    def _infer_shot_type(text: str, is_dialogue: bool) -> str:
        if re.search(r"城市|办公室|窗外|全景|拉远|场景|夜景|两台电脑|屏幕并排", text):
            return "全景"
        if re.search(r"特写|屏幕|手机|键盘|终端|报表|手指|代码|PASS|眼睛|嘴角|表情", text):
            return "近景"
        if is_dialogue:
            return "中景"
        return "中景"

    @classmethod
    def _normalize_first_shot_type(cls, shots: List[dict]) -> None:
        # 取消强制开场镜头：站位一致性交给站位连续性检查，不再改写首镜头景别/描述。
        return

    @classmethod
    def _ensure_segment_duration(cls, shots: List[dict]) -> int:
        total = sum(int(shot.get("duration") or cls.MIN_SHOT_DURATION) for shot in shots)
        if shots and total < cls.MIN_SEGMENT_DURATION:
            shots[-1]["duration"] += cls.MIN_SEGMENT_DURATION - total
            total = cls.MIN_SEGMENT_DURATION
        if total > cls.MAX_SEGMENT_DURATION:
            raise ValueError(f"片段总时长 {total}s 超出上限 {cls.MAX_SEGMENT_DURATION}s")
        return total

    @classmethod
    def _make_shot_content(
        cls,
        *,
        shot_type: str,
        line: str,
        characters: List[str],
        is_dialogue: bool,
        speaker: str = "",
        tone: str = "",
    ) -> str:
        if is_dialogue:
            tone_text = tone or "自然、贴合当下情绪"
            speaker_name = speaker or "角色"
            dialogue_line = line
            if not re.match(rf"^{re.escape(speaker_name)}\s*[:：]", line):
                dialogue_line = f"{speaker_name}：{line}"
            return f"{shot_type}，镜头对准{speaker_name}，呈现动作与表情变化。{dialogue_line}。音色：{tone_text}。"
        subject = "、".join(characters) if characters else "场景主体"
        return f"{shot_type}，镜头呈现{subject}。{line}"

    @classmethod
    def _segment_from_shots(
        cls,
        ep_n: int,
        segment_number: int,
        location: str,
        shots: List[dict],
        characters: List[str],
        scene_time: str = "",
        scene_space: str = "",
        scene_context: str = "",
    ) -> dict:
        for idx, shot in enumerate(shots, 1):
            shot["shot_number"] = idx
            duration = int(shot.get("duration") or cls.MIN_SHOT_DURATION)
            if duration > cls.MAX_SEGMENT_DURATION:
                raise ValueError(f"单个镜头时长 {duration}s 超出上限 {cls.MAX_SEGMENT_DURATION}s")
            shot["duration"] = max(cls.MIN_SHOT_DURATION, duration)
        cls._normalize_first_shot_type(shots)
        total_duration = cls._ensure_segment_duration(shots)
        for shot in shots:
            source_text = str(shot.get("source_text") or "")
            if source_text and source_text not in str(shot.get("content") or ""):
                raise ValueError(f"镜头 {shot.get('shot_number')} content 未包含 source_text")
        segment = {
            "segment_id": f"seg_{ep_n:02d}_{segment_number:02d}",
            "segment_number": segment_number,
            "total_duration": total_duration,
            "location": location,
            "characters": characters,
            "shots": shots,
            "episode_number": ep_n,
        }
        if scene_time:
            segment["scene_time"] = scene_time
        if scene_space:
            segment["scene_space"] = scene_space
        if scene_context:
            segment["scene_context"] = scene_context
        return segment

    @classmethod
    def _validate_episode_source_coverage(cls, ep_n: int, segments: List[dict], units: List[dict]) -> None:
        prefix = f"第 {ep_n} 集："
        expected: Dict[str, dict] = {}
        for unit in units:
            source_id = str(unit.get("source_unit_id") or unit["unit_id"])
            expected[source_id] = {
                "original_text": unit.get("original_text", unit["text"]),
                "part_count": int(unit.get("part_count") or 1),
            }
        actual: Dict[str, List[dict]] = {}
        for segment in segments:
            total = sum(int(shot.get("duration") or 0) for shot in segment.get("shots", []))
            if total != int(segment.get("total_duration") or 0):
                raise ValueError(prefix + "片段 total_duration 与 shot.duration 之和不一致")
            for shot in segment.get("shots", []):
                source_text = str(shot.get("source_text") or "")
                if not source_text or source_text not in str(shot.get("content") or ""):
                    raise ValueError(prefix + "连续性后处理破坏原文 source_text")
                source_id = str(shot.get("source_unit_id") or shot.get("unit_id") or "")
                if not source_id:
                    raise ValueError(prefix + "镜头缺少 source_unit_id")
                actual.setdefault(source_id, []).append(shot)
        for source_id, source in expected.items():
            shots = actual.get(source_id) or []
            if "".join(str(shot.get("source_text") or "") for shot in shots) != source["original_text"]:
                raise ValueError(prefix + f"原文覆盖不完整或顺序错误: {source_id}")
            parts: List[int] = []
            for shot in shots:
                part_index = int(shot.get("part_index") or 0)
                if not parts or parts[-1] != part_index:
                    parts.append(part_index)
            if parts != list(range(1, source["part_count"] + 1)):
                raise ValueError(prefix + f"来源分片顺序错误: {source_id}, parts={parts}")

    @classmethod
    def _estimate_segment_count(
        cls, ep_n: int, script_text: str, characters: List[dict], settings: List[dict]
    ) -> int:
        """进度权重用的片段数估算：标注 + 确定性打包，全程不调模型。

        口径与 `_plan_episode_segments` 的兜底路径同源（同一份单元拆分 + 同一套 15s 打包规则），
        所以在模型返回之前就能给出贴近真实片段数的分母。7 个已跑过模型的历史会话实测：
        本估算平均偏差 -0.4 个片段（范围 -7…+4，3 次命中），而沿用正则拆分是
        平均 -6.1（范围 -16…+5）——分母估小会把收尾档位拉到 95 以下、给 finish 留下大跳，
        故不用后者。估算只影响进度精度，任何异常一律兜底为 1，不得影响本轮执行。
        """
        try:
            _, units = cls._annotate_episode_script(script_text, characters, settings)
            if not units:
                return 1
            count = len(cls._fallback_segment_plan(ep_n, units))
        except Exception as exc:  # noqa: BLE001 - 估算不参与产物构造，不得抹掉本轮执行
            logger.warning("[Storyboard] Episode %s segment estimate failed: %s", ep_n, exc)
            count = 0
        return max(1, count)

    @classmethod
    def _build_segments_by_regex(
        cls,
        ep_n: int,
        script_text: str,
        characters: List[dict],
        settings: List[dict],
    ) -> List[dict]:
        """Deterministically parse script text into model-ready segments.

        This path intentionally mirrors the LLM prompt output:
        segment_number, total_duration, location, characters, shots[].
        If it cannot extract useful shots, the caller falls back to LLM.
        """
        character_names = cls._character_names(characters)
        setting_names = cls._setting_names(settings)
        alias_map = cls._alias_map(settings)
        raw_lines = [cls._strip_markup(line) for line in script_text.replace("\r\n", "\n").split("\n")]

        atomic_shots: List[dict] = []
        current_location = cls._canonical_location(
            setting_names[0] if setting_names else "", alias_map
        )
        current_scene_time = ""
        current_scene_space = ""
        current_scene_context = ""
        scene_characters: List[str] = []
        scene_key = 0
        found_scene_header = False

        for raw_line in raw_lines:
            line = cls._clean_script_line(raw_line)
            if not line or cls._is_metadata_line(line) or cls._is_end_marker(line):
                continue
            if re.match(r"^第?\d+集$", line):
                continue

            header_parts = cls._parse_scene_header_parts(line, setting_names)
            if header_parts:
                found_scene_header = True
                scene_key += 1
                current_location = cls._canonical_location(
                    header_parts.get("location", current_location), alias_map
                )
                current_scene_time = header_parts.get("scene_time", "")
                current_scene_space = header_parts.get("scene_space", "")
                current_scene_context = header_parts.get("scene_context", line)
                matched = cls._match_characters(line, character_names)
                if matched:
                    scene_characters = matched
                continue

            if re.match(r"^(?:人物|Characters)\s*[:：]", line, flags=re.I):
                scene_characters = cls._match_characters(line, character_names)
                continue

            matched_chars = cls._match_characters(line, character_names)
            shot_chars = matched_chars or scene_characters
            dialogue = cls._dialogue_parts(line)
            is_dialogue = dialogue is not None
            speaker = ""
            tone = ""
            shot_text = line
            if dialogue:
                speaker, tone, shot_text = dialogue
                speaker_matches = cls._match_characters(speaker, character_names)
                if speaker_matches:
                    shot_chars = list(dict.fromkeys(speaker_matches + shot_chars))
                elif speaker in {"旁白", "独白", "画外音"}:
                    shot_chars = shot_chars or scene_characters

            shot_type = cls._infer_shot_type(line, is_dialogue)
            duration = cls._estimate_duration(shot_text, is_dialogue)
            location = cls._resolve_location(line, current_location, setting_names)

            atomic_shots.append({
                "scene_key": scene_key,
                "location": location,
                "scene_time": current_scene_time,
                "scene_space": current_scene_space,
                "scene_context": current_scene_context,
                "characters": shot_chars,
                "shot": {
                    "shot_number": 0,
                    "shot_type": shot_type,
                    "duration": duration,
                    "content": cls._make_shot_content(
                        shot_type=shot_type,
                        line=shot_text,
                        characters=shot_chars,
                        is_dialogue=is_dialogue,
                        speaker=speaker,
                        tone=tone,
                    ),
                },
            })

        if not found_scene_header or not atomic_shots:
            return []

        segments: List[dict] = []
        current_items: List[dict] = []
        current_scene_key: Optional[int] = None
        current_location = ""
        current_scene_time = ""
        current_scene_space = ""
        current_scene_context = ""
        current_chars: List[str] = []

        def flush_current():
            nonlocal current_items, current_scene_key, current_location
            nonlocal current_scene_time, current_scene_space, current_scene_context, current_chars
            if not current_items:
                return
            shots = [item["shot"] for item in current_items]
            chars: List[str] = []
            for item in current_items:
                for name in item["characters"]:
                    if name not in chars:
                        chars.append(name)
            if not chars:
                chars = current_chars
            segments.append(cls._segment_from_shots(
                ep_n,
                len(segments) + 1,
                current_location,
                shots,
                chars,
                current_scene_time,
                current_scene_space,
                current_scene_context,
            ))
            current_items = []
            current_scene_key = None
            current_location = ""
            current_scene_time = ""
            current_scene_space = ""
            current_scene_context = ""
            current_chars = []

        for item in atomic_shots:
            item_duration = int(item["shot"]["duration"])
            current_duration = sum(int(existing["shot"]["duration"]) for existing in current_items)
            scene_changed = current_items and (
                item["scene_key"] != current_scene_key or item["location"] != current_location
            )
            would_overflow = current_items and current_duration + item_duration > cls.MAX_SEGMENT_DURATION

            # A scene switch always starts a new video-model call. Otherwise greedily
            # pack shots until the next one would exceed the 15s upper bound.
            if scene_changed or would_overflow:
                flush_current()

            current_items.append(item)
            current_scene_key = item["scene_key"]
            current_location = item["location"]
            current_scene_time = item.get("scene_time", "")
            current_scene_space = item.get("scene_space", "")
            current_scene_context = item.get("scene_context", "")
            for name in item["characters"]:
                if name not in current_chars:
                    current_chars.append(name)

        flush_current()
        return segments

    @classmethod
    def _normalize_llm_segments(cls, ep_n: int, extracted: List[dict]) -> List[dict]:
        valid_segments = []
        for seg in extracted:
            if not isinstance(seg, dict):
                continue

            shots = seg.get("shots", [])
            pending_shots = []
            for s in shots:
                if not isinstance(s, dict):
                    continue
                dur = s.get("duration", cls.MIN_SHOT_DURATION)
                try:
                    dur = int(dur)
                except (TypeError, ValueError):
                    dur = cls.MIN_SHOT_DURATION
                pending_shots.append({
                    "shot_number": 0,
                    "shot_type": s.get("shot_type", "中景"),
                    "duration": max(cls.MIN_SHOT_DURATION, dur),
                    "content": s.get("content", "")
                })

            if not pending_shots:
                continue

            chunk: List[dict] = []

            def flush_chunk():
                nonlocal chunk
                if not chunk:
                    return
                valid_segments.append(cls._segment_from_shots(
                    ep_n,
                    len(valid_segments) + 1,
                    seg.get("location", ""),
                    chunk,
                    seg.get("characters", []),
                ))
                chunk = []

            for shot in pending_shots:
                chunk_duration = sum(int(item.get("duration") or cls.MIN_SHOT_DURATION) for item in chunk)
                if chunk and chunk_duration + int(shot["duration"]) > cls.MAX_SEGMENT_DURATION:
                    flush_chunk()
                chunk.append(shot)
            flush_chunk()
        return valid_segments

    @staticmethod
    def _validate_episodes(episodes: List[dict]) -> List[dict]:
        """验证嵌套的 Episode -> Segment -> Shots 结构"""
        valid_episodes = []
        for ep in episodes:
            if not isinstance(ep, dict):
                continue
            
            segments = ep.get("segments", [])
            valid_segments = []
            for idx, seg in enumerate(segments, 1):
                if not isinstance(seg, dict):
                    continue
                
                shots = seg.get("shots", [])
                valid_shots = []
                calc_total_duration = 0
                
                for s in shots:
                    if not isinstance(s, dict):
                        continue
                    dur = s.get("duration", 5)
                    calc_total_duration += dur
                    valid_shots.append({
                        "shot_number": s.get("shot_number", len(valid_shots) + 1),
                        "shot_type": s.get("shot_type", "中景"),
                        "duration": dur,
                        "content": s.get("content", "")
                    })
                
                valid_segments.append({
                    "segment_id": seg.get("segment_id", f"seg_{str(idx).zfill(8)}"),
                    "segment_number": seg.get("segment_number", len(valid_segments) + 1),
                    "total_duration": seg.get("total_duration", calc_total_duration),
                    "location": seg.get("location", ""),
                    "scene_time": seg.get("scene_time", ""),
                    "scene_space": seg.get("scene_space", ""),
                    "scene_context": seg.get("scene_context", ""),
                    "characters": seg.get("characters", []),
                    "shots": valid_shots
                })
            
            episode_payload = {
                "episode_number": ep.get("episode_number", len(valid_episodes) + 1),
                "episode_title": ep.get("episode_title", ""),
                "segments": valid_segments,
            }
            if ep.get("suggested_total_seconds") is not None:
                episode_payload["suggested_total_seconds"] = ep["suggested_total_seconds"]
            valid_episodes.append(episode_payload)
        return valid_episodes

    @staticmethod
    def _as_episode_number(value: Any) -> Optional[int]:
        """集号归一：非法值返回 None（重跑集合不参与匹配，不抛错）。"""
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _rerun_episode_numbers(intervention: Optional[Dict]) -> Set[int]:
        """显式重跑集号（openspec: script-manual-edit-resync）。

        分镜正文手改后 `ready_eps` 会跳过已有 segments 的集，用户无法靠「继续生成」重做
        该集；因此剧本页提供显式「重跑第 N 集分镜」，经 `/intervene` 以 `regenerate_episodes`
        传入。非法集号静默忽略（不阻断本次执行）。
        """
        values = (intervention or {}).get("regenerate_episodes")
        if not isinstance(values, list):
            return set()
        numbers = {StoryboardAgent._as_episode_number(value) for value in values}
        return {number for number in numbers if number is not None}

    async def process(self, input_data: Any, intervention: Optional[Dict] = None) -> Dict:
        input_data = self._merge_session_params(input_data)
        sid = input_data.get("session_id")
        if not sid:
            raise Exception("Missing session_id")
        artifacts = self._session_artifacts(input_data)
        session_meta = self._session_meta(input_data)
            
        llm_model = input_data.get("llm_model") or session_meta.get("llm_model")
        if not llm_model:
            raise ValueError("Missing required model configuration: llm_model")
        style = input_data.get("style") or session_meta.get("style") or "anime"
        
        # 处理人工干预/修改
        if intervention and "modified_storyboard" in intervention:
            modified_episodes = intervention["modified_storyboard"]
            if isinstance(modified_episodes, str):
                modified_episodes = json.loads(modified_episodes)
            return {
                "payload": {
                    "session_id": sid,
                    "episodes": modified_episodes,
                    "user_modified": True,
                    "updated_at": datetime.now().isoformat(),
                },
                "stage_completed": True,
            }
        
        script_data = artifacts.get("script_generation", {})
        if not script_data:
            raise Exception("未找到剧本数据")
        
        episodes = script_data.get("episodes", [])
        if not episodes:
            raise Exception("剧本数据中不包含有效集数列表(episodes)")

        # 时长策略：用户选择绑定剧本正文指纹。分镜阶段不弹窗（剧本已锁定，改了也没用）：
        # 有效策略按策略生成；没有有效策略时按「保留内容」生成，只在进度里提示超出目标。
        from core import script_revision
        body_fingerprint = script_revision.structure_fingerprint(script_data, scope="body")
        raw_policy = session_meta.get("duration_policy") if isinstance(session_meta, dict) else None
        valid_policy: Optional[dict] = None
        if isinstance(raw_policy, dict):
            candidate = str(raw_policy.get("policy") or "")
            if candidate in ("keep", "compress", "pad") and raw_policy.get("base_version") == body_fingerprint:
                valid_policy = raw_policy
        if valid_policy:
            logger.info("[Storyboard] duration policy applied: %s", valid_policy.get("policy"))
        elif isinstance(raw_policy, dict):
            logger.info("[Storyboard] duration policy expired; falling back to keep")

        # 检查是否有已存在的分镜数据，识别需要生成的集数
        existing_storyboard = artifacts.get("storyboard", {})
        existing_story_eps = existing_storyboard.get("episodes", [])
        
        # 建立已生成的 segments 索引
        ready_eps = {e["episode_number"] for e in existing_story_eps if e.get("segments")}
        
        # 确定需要处理的集数：该集还没有 segments，或该集被显式要求重跑；
        # 时长策略变更时重跑全部分镜（否则已有 segments 的集会被跳过，策略不生效）。
        rerun_eps = self._rerun_episode_numbers(intervention)
        force_policy_rerun = bool(intervention and "duration_policy" in intervention)
        episodes_to_proc = [
            ep for ep in episodes
            if force_policy_rerun
            or ep.get("episode_number") not in ready_eps
            or self._as_episode_number(ep.get("episode_number")) in rerun_eps
        ]
        if rerun_eps:
            logger.info("[Storyboard] 显式重跑集：%s", sorted(rerun_eps))
        
        if not episodes_to_proc:
            logger.info("[Storyboard] All episodes already have storyboard segments. Skipping generation.")
            return {"payload": {"session_id": sid, "episodes": existing_story_eps}, "stage_completed": True}

        chars = script_data.get("characters", [])
        sets = script_data.get("settings", [])

        total_to_process = len(episodes_to_proc)
        completed_count = 0
        # 单一进度源：运行期的 percent 只由 _StoryboardProgress 计算与发送，
        # 调用方不再自行换算档位（原先「只按已完成集数推进」就是进度钉在 10% 的根因）。
        progress = _StoryboardProgress(
            lambda message, percent, data=None: self._report_progress(
                STORYBOARD_PHASE, message, percent, data
            ),
            min_interval=PROGRESS_MIN_EVENT_INTERVAL,
        )
        # 初始权重：每集 1 次片段规划 + 估算片段数 + 1 次站位连续性。
        # 估算走已有的纯文本拆分路径（不调模型），把分母做准，真实片段数返回后只增不减地补齐。
        estimates = [
            self._estimate_segment_count(
                self._as_episode_number(ep.get("episode_number")) or 0,
                ep.get("content", ""),
                chars,
                sets,
            )
            for ep in episodes_to_proc
        ]
        progress.add_total(sum(2 + estimate for estimate in estimates))
        progress.begin(f"开始设计 {total_to_process} 集的分镜...")

        async def proc_ep(ep, estimated: int):
            ep_n = ep.get("episode_number", 1)
            ep_t = ep.get("act_title", f"第{ep_n}集")
            ep_c = ep.get("content", "")
            script_meta = script_data.get("meta") if isinstance(script_data.get("meta"), dict) else {}
            baseline_text = str(script_meta.get("original_text") or "")
            review_issues, suggested_total_seconds = self._review_context(script_data, script_meta)
            # 每集目标：会话（用户填写/弹窗修改）优先，其次剧本产物；支持按集覆盖。
            effective_target: Optional[int] = None
            for target_source in (session_meta, script_meta):
                if not isinstance(target_source, dict):
                    continue
                entry = duration_target.target_for_episode(target_source, ep_n)
                if entry.get("seconds") is not None:
                    effective_target = int(entry["seconds"])
                    break
            # 目标以会话/剧本为准；策略里记录的目标只在两者都没有时兜底（审核 B）。
            if effective_target is None:
                effective_target = duration_target.clamp_target_seconds((valid_policy or {}).get("target"))
            script_context = {
                "annotations": script_data.get("line_annotations"),
                "scene_spans": script_data.get("scene_spans"),
                "line_start": ep.get("line_start"),
                "line_end": ep.get("line_end"),
                "baseline_line_count": len(baseline_text.split("\n")) if baseline_text else None,
                "target_duration_seconds": effective_target,
                # 无有效策略时只提示不压缩；压缩/补足由用户选择后启用。
                "duration_budget_advisory": valid_policy is None,
                "duration_policy": str(valid_policy.get("policy")) if valid_policy else None,
                # 质检建议只软引导分段规划；stale/截断时上游已返回空值
                "suggested_total_seconds": suggested_total_seconds,
                "episode_count": len(episodes),
                "review_issues": review_issues,
                # 进度权重补登记用的估算值：规划返回真实片段数后由进度源算差量
                "estimated_segments": estimated,
            }
            progress.note(f"正在处理第 {ep_n} 集分镜")
            segments = await self._design_episode_storyboard(
                ep_n,
                ep_t,
                ep_c,
                chars,
                sets,
                style,
                llm_model,
                sid,
                progress_note=lambda message: progress.note(message),
                script_context=script_context,
                progress=progress,
            )

            return {
                "episode_number": ep_n,
                "episode_title": ep_t,
                "segments": segments,
                "suggested_total_seconds": self._episode_suggested_seconds(script_context),
            }

        # 核心：支持流式推送增量产物，让前端能看到实时进度
        updated_ep_map = {e["episode_number"]: e for e in existing_story_eps}
        
        # 报告一次进度，带上 assets_preview 让编排器更新内存中的初步数据
        progress.note("准备生成分镜...", data={
            "assets_preview": {
                "session_id": sid,
                "episodes": sorted(updated_ep_map.values(), key=lambda x: x["episode_number"]),
                "created_at": datetime.now().isoformat(),
            },
            "persist": True,
        })

        results_queue = [
            asyncio.create_task(proc_ep(ep, estimates[index]))
            for index, ep in enumerate(episodes_to_proc)
        ]

        for coro in asyncio.as_completed(results_queue):
            res = await coro
            completed_count += 1
            updated_ep_map[res["episode_number"]] = res

            # 每完成一集分镜，通过编排器更新内存并受控持久化
            temp_eps = sorted(updated_ep_map.values(), key=lambda x: x["episode_number"])

            # 集完成仍作为可持久化的里程碑（落库节奏与改动前逐字一致）；
            # 档位的推进已不依赖它，MUST NOT 在这里另算一套 percent。
            progress.note(
                f"已完成 {completed_count}/{total_to_process} 集分镜：第 {res['episode_number']} 集",
                data={
                    "assets_preview": {
                        "session_id": sid,
                        "episodes": temp_eps,
                        "created_at": datetime.now().isoformat(),
                    },
                    "persist": True,
                },
            )

        final_all_episodes = sorted(updated_ep_map.values(), key=lambda x: x["episode_number"])

        progress.finish()
        return {"payload": {"session_id": sid, "episodes": final_all_episodes}, "stage_completed": True}
