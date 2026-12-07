# -*- coding: utf-8 -*-
"""
阶段5: 视频生成智能体
- 从编排器注入的 artifacts["storyboard"] 读取拍摄片段(Segments)
- 视频提示词：风格控制 + 人物列表 + 分镜列表(分镜1: [时长] content...)
- 参考图：从 artifacts["reference_generation"] 读取
- 支持逐项并发生成、实时预览、重新生成
"""

import asyncio
import contextvars
import logging
import os
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional

from config import Config
from core.asset_quality import asset_status
from core.h3_modes import (
    collect_segments,
    current_fingerprint,
    resolve_grounding_model,
    resolve_style_key,
)
from core.identity import owner_key
from core.observability import current_call_context
from core.prompt_source import resolve_effective_prompt
from core.video_dispatch_runtime import get_dispatch_runtime
from core.video_generation_service import BatchVideoItem
from core.video_params import resolve_effective_duration
from core.video_reference_gate import MAX_VIDEO_REFERENCE_IMAGES, limit_reference_images
from starlette.concurrency import run_in_threadpool

from .base_agent import AgentInterface

logger = logging.getLogger(__name__)


class VideoDirectorAgent(AgentInterface):
    """视频生成：拍摄片段(Segments) → 组装提示词 → 视频片段"""

    def __init__(self):
        super().__init__(name="VideoDirector")
        # 时长夹取记录（Q2）：按片段 ID 收集，随条目事件透出
        self._duration_adjustments: dict = {}
        # 有效正文解析结果（Q1）：按片段 ID 收集，随产物透出
        self._prompt_sources: dict = {}

    # ─── 版本管理 ───

    def _video_base(self, sid: str) -> str:
        return self._output_dir(os.path.join('code/result/video', str(sid)), 'clips')

    def _local_versions(self, sid: str, segment_id: str) -> List[str]:
        video_dir = self._video_base(sid)
        if self.execution_root:
            patterns = [f"{segment_id}.mp4", f"{segment_id}_v*.mp4"]
        else:
            patterns = [f"{segment_id}*.mp4"]
        return self._local_files(video_dir, patterns, exclude_suffix='_final.mp4')

    def _list_versions(self, sid: str, segment_id: str) -> List[str]:
        """某个片段视频的全部版本：DB 视图中的历史版本 + 本次执行的新文件"""
        return self._merge_history("clips", segment_id, self._local_versions(sid, segment_id))

    def _next_version_path(self, sid: str, segment_id: str) -> str:
        """获取下一个版本路径（只看本地目录）"""
        video_dir = self._video_base(sid)
        os.makedirs(video_dir, exist_ok=True)

        existing = self._local_versions(sid, segment_id)
        if not existing:
            return os.path.join(video_dir, f"{segment_id}.mp4")

        max_v = 1
        for fp in existing:
            bn = os.path.splitext(os.path.basename(fp))[0]
            m = re.search(r'_v(\d+)$', bn)
            if m:
                max_v = max(max_v, int(m.group(1)))

        return os.path.join(video_dir, f"{segment_id}_v{max_v + 1}.mp4")

    # ─── 视频生成 ───

    def _generate_video_with_doctor(self, client, *, prompt: str, model: str,
                                    llm_model: str, context: dict, **kwargs) -> tuple:
        """Generate once; retry with a doctor-rewrite prompt only for prompt issues."""
        try:
            client.generate_video(prompt=prompt, model=model, **kwargs)
            return prompt, None, None
        except Exception as exc:
            from .doctor_agent import DoctorAgent

            doctor = DoctorAgent(llm_model=llm_model)
            rewrite, diagnosis, rewrite_result = doctor.maybe_rewrite_prompt(
                stage="video_generation",
                model=model,
                prompt=prompt,
                error=str(exc),
                context=context,
            )
            if not rewrite:
                logger.info("Doctor skipped video prompt rewrite: %s", diagnosis.get("reason"))
                raise

            logger.info("Doctor rewrote video prompt: reason_type=%s reason=%s",
                        diagnosis.get("reason_type"), diagnosis.get("reason"))
            client.generate_video(prompt=rewrite, model=model, **kwargs)
            return rewrite, diagnosis, rewrite_result

    @staticmethod
    def _optional_int(value: Any) -> Optional[int]:
        """严格转换可选正整型；非法值不得截断或静默降级为空。"""
        if value is None or value == "":
            return None
        from core.video_pool_selection import parse_strict_int

        parsed = parse_strict_int(value)
        if parsed is None or parsed <= 0:
            raise ValueError("parameter_invalid: 视频整数参数必须为正整数")
        return parsed

    def _generate_one(self, sid: str, segment_id: str, prompt: str,
                      img_path: Optional[str], video_model: str,
                      duration: int = 10, sound: str = "",
                      shot_type: str = "multi",
                      video_ratio: str = "16:9",
                      video_resolution: str = "768P",
                      video_generation_mode: str = "first_frame",
                      last_image_path: Optional[str] = None,
                      reference_image_paths: Optional[List[str]] = None,
                      llm_model: str = "",
                      video_duration: Optional[int] = None,
                      video_fps: Optional[int] = None,
                      video_short_edge: Optional[int] = None,
                      audio_reference_url: Optional[str] = None) -> tuple:
        """生成单个视频片段，返回 (segment_id, path_or_None, rewrite_result_or_None, failure_or_None)。

        failure 为该片段未成功时的**可判别原因**（openspec: video-stage-model-unavailable-fallback）：
        模型/服务不可用→ {"error_type": "model_unavailable", "error": ...}；
        取消与缺图→ 各自的非模型类别；其他异常→ 只带 error 不带 error_type。
        成功或未开始尝试时为 None。

        video_duration 为会话级时长覆盖（未设置时沿用分镜时长）；
        video_fps/video_short_edge 为会话级高级参数（未设置时不注入）；
        audio_reference_url 为会话级音频参考（未设置时行为与现状一致）。
        """
        if self.cancellation_check and self.cancellation_check():
            logger.info("[video_generation] item cancelled session=%s item=%s", sid, segment_id)
            return segment_id, None, None, {"error_type": "cancelled", "error": "用户取消"}

        reference_image_paths = reference_image_paths or []
        # 最终请求门禁：任何调用路径最多携带 4 张参考图；场景优先移除由上层完成。
        reference_image_paths = limit_reference_images(reference_image_paths)
        if video_generation_mode == "reference":
            missing_refs = [path for path in reference_image_paths if not os.path.exists(path)]
            if not reference_image_paths or missing_refs:
                logger.warning("Reference images missing for %s: %s", segment_id, missing_refs or reference_image_paths)
                return segment_id, None, None, {
                    "error_type": "missing_reference_images",
                    "error": f"参考图缺失: {(missing_refs or reference_image_paths)[:2]}"
                }
        elif not img_path or not os.path.exists(img_path):
            logger.warning(f"Image missing for {segment_id}: {img_path}")
            return segment_id, None, None, {
                "error_type": "missing_input_image",
                "error": f"输入图缺失: {img_path}"
            }

        save_path = self._next_version_path(sid, segment_id)
        # 时长单点解析（Q2）：会话覆盖 > 分镜 > 默认，再按模型能力夹取；
        # 与 H3 改写阶段同源，夹取事实记录供事件透出
        duration, adjustments = resolve_effective_duration(duration, video_duration, video_model)
        if adjustments:
            self._duration_adjustments[segment_id] = adjustments
            for message in adjustments:
                logger.info("VideoDirectorAgent: %s %s", segment_id, message)
        failure_marker: Optional[dict] = None
        started = time.monotonic()
        logger.info(
            "[video_generation] item start session=%s item=%s model=%s mode=%s duration=%s",
            sid, segment_id, video_model, video_generation_mode, duration,
        )
        try:
            from core.video_managed_bridge import is_managed_video_model, managed_video_sync
            if is_managed_video_model(video_model):
                context = current_call_context()
                owner_login = str(context.get("owner") or getattr(self, "_managed_owner", "") or "")
                execution_id = str(context.get("execution_id") or getattr(self, "_managed_execution", "") or "")
                if not owner_login or not execution_id:
                    raise PermissionError("受管 manual 缺少可信 owner/执行上下文")
                runtime_map = getattr(self, "_managed_runtime_map", {})
                managed_video_sync(
                    model=video_model, prompt=prompt, save_path=save_path,
                    owner=owner_login, session_id=sid, source_id=sid,
                    execution_id=execution_id, source_kind="workflow", dispatch_mode="manual",
                    item_id=segment_id, request_key=execution_id,
                    mode=video_generation_mode, duration=duration, video_ratio=video_ratio,
                    resolution=video_resolution, fps=video_fps, short_edge=video_short_edge,
                    image_path=img_path,
                    last_image_path=last_image_path if video_generation_mode == "start_end_frame" else None,
                    reference_image_paths=reference_image_paths if video_generation_mode == "reference" else None,
                    audio_reference_url=audio_reference_url,
                    canonical_image_path=runtime_map.get(str(img_path), img_path) if img_path else None,
                    canonical_last_image_path=runtime_map.get(str(last_image_path), last_image_path)
                    if last_image_path and video_generation_mode == "start_end_frame" else None,
                    canonical_reference_image_paths=[runtime_map.get(str(path), path) for path in reference_image_paths]
                    if video_generation_mode == "reference" else None,
                    canonical_audio_reference_url=runtime_map.get(str(audio_reference_url), audio_reference_url)
                    if audio_reference_url else None,
                    cancel_check=self.cancellation_check,
                )
                logger.info(
                    "[video_generation] item done session=%s item=%s path=%s elapsed=%.1fs",
                    sid, segment_id, os.path.basename(save_path), time.monotonic() - started,
                )
                return segment_id, save_path, None, None
            from models.video_client import VideoClient
            client = VideoClient()
            _, _, rewrite_result = self._generate_video_with_doctor(
                client,
                prompt=prompt,
                model=video_model,
                llm_model=llm_model,
                context={
                    "segment_id": segment_id,
                    "video_generation_mode": video_generation_mode,
                    "duration": duration,
                    "video_ratio": video_ratio,
                    "video_resolution": video_resolution,
                    "video_fps": video_fps,
                    "video_short_edge": video_short_edge,
                    "audio_reference_url": audio_reference_url,
                },
                image_path=img_path,
                save_path=save_path,
                duration=duration,
                sound=sound,
                shot_type=shot_type,
                video_ratio=video_ratio,
                resolution=video_resolution,
                last_image_path=last_image_path if video_generation_mode == "start_end_frame" else None,
                reference_image_paths=reference_image_paths if video_generation_mode == "reference" else None,
                fps=video_fps,
                short_edge=video_short_edge,
                audio_reference_url=audio_reference_url,
            )
            logger.info(
                "[video_generation] item done session=%s item=%s path=%s elapsed=%.1fs",
                sid, segment_id, os.path.basename(save_path), time.monotonic() - started,
            )
            return segment_id, save_path, rewrite_result, None
        except Exception as e:
            logger.error(
                "[video_generation] item failed session=%s item=%s model=%s mode=%s error=%s",
                sid, segment_id, video_model, video_generation_mode, str(e)[:300],
                exc_info=True,
            )
            if os.path.exists(save_path):
                try:
                    os.remove(save_path)
                except Exception:
                    pass
            # 失败标记：模型级错误（鉴权/模型不存在/连接失败/超时等）→ error_type=model_unavailable，供前端弹窗与排障
            # 分类必须在现场做：异常一旦在这里被吞掉，外层就再也拿不到它（openspec design D1）
            from models.custom_common import classify_model_unavailable

            if classify_model_unavailable(e):
                failure_marker = {"error_type": "model_unavailable", "error": str(e)[:300]}
            else:
                failure_marker = {"error": str(e)[:300]}
        return segment_id, None, None, failure_marker

    # ─── 提示词组装 ───

    def _format_shot_section(self, segment: dict) -> str:
        prompt = "分镜列表："
        shots = segment.get("shots", [])
        for i, shot in enumerate(shots, 1):
            dur = shot.get("duration", 5)
            content = shot.get("content", "").strip()
            prompt += f"\n分镜{i}：[{dur}秒] {content}"
        return prompt

    @staticmethod
    def _extract_shot_section(prompt: str) -> str:
        text = (prompt or "").strip()
        if not text:
            return "分镜列表："
        marker = "分镜列表："
        alt_marker = "分镜列表:"
        if marker in text:
            text = text[text.index(marker):].strip()
        elif alt_marker in text:
            text = marker + text[text.index(alt_marker) + len(alt_marker):].strip()
        else:
            text = f"{marker}\n{text}"
        no_caption_marker = "\n不要生成字幕或水印"
        if no_caption_marker in text:
            text = text[:text.index(no_caption_marker)].rstrip()
        return text

    def _display_prompt(self, segment: dict, video_data: Optional[dict] = None) -> str:
        """前端只展示可编辑的分镜列表；风格和人物信息在调用视频模型前即时拼接。"""
        if video_data and video_data.get("description"):
            return self._extract_shot_section(video_data["description"])
        return self._format_shot_section(segment)

    def _build_character_section(self, segment: dict, character_artifact: Optional[dict]) -> str:
        characters = character_artifact.get("characters", []) if isinstance(character_artifact, dict) else []
        if not characters:
            return "人物列表：无"

        character_map = self._build_name_asset_map(characters)
        selected_assets = []
        seen = set()

        for character_name in segment.get("characters") or []:
            asset = self._match_asset_by_name(str(character_name), characters, character_map)
            asset_key = str(asset.get("id") or asset.get("name") or "") if asset else ""
            if asset and asset_key not in seen:
                selected_assets.append(asset)
                seen.add(asset_key)

        lines = []
        for asset in selected_assets:
            name = str(asset.get("name") or asset.get("id") or "").strip()
            desc = str(asset.get("description") or "").strip()
            if name and desc:
                lines.append(f"- {name}：{desc}")
            elif name:
                lines.append(f"- {name}")

        return "人物列表：\n" + "\n".join(lines) if lines else "人物列表：无"

    def _assemble_prompt(self, segment: dict, style_prompt: str,
                         character_artifact: Optional[dict] = None,
                         video_data: Optional[dict] = None) -> str:
        """组装视频提示词
        格式：
        风格控制：用户选择的风格提示词, 电影质感
        人物列表：从角色/场景设计阶段人物描述读取
        分镜列表：分镜1:[时长] content... 分镜2:[时长] content...
        """
        if video_data and "description" in video_data:
            # 前端修改后的提示词会存入 artifacts.video_generation.clips.description。
            # 兼容旧格式：保留用户修改过的分镜部分，重新补齐最新风格和人物列表。
            shot_section = self._extract_shot_section(video_data["description"])
        else:
            shot_section = self._format_shot_section(segment)

        return (
            f"风格控制：{style_prompt}\n"
            f"{self._build_character_section(segment, character_artifact)}\n"
            f"{shot_section}\n"
            "不要生成字幕或水印"
        )

    @staticmethod
    def _lookup_rewritten_prompt(prompt_rewrite_art: Optional[dict], seg_id: str) -> str:
        """从提示词改写产物中取该分镜的改写结果（仅 status=done 且文本非空）。"""
        if not isinstance(prompt_rewrite_art, dict):
            return ""
        items = prompt_rewrite_art.get("items", [])
        if not isinstance(items, list):
            return ""
        for item in items:
            if isinstance(item, dict) and item.get("id") == seg_id \
                    and item.get("status") == "done" and str(item.get("rewritten_prompt") or "").strip():
                return str(item["rewritten_prompt"]).strip()
        return ""

    def _final_prompt(self, segment: dict, style_prompt: str, character_artifact: Optional[dict],
                      video_data: Optional[dict], prompt_rewrite_art: Optional[dict],
                      seg_id: str, resolution: Optional[dict] = None) -> str:
        """视频模型最终提示词。

        Q1 之后只负责消费 `resolve_effective_prompt` 的结果：
        - `h3` / `manual`：逐字使用完整正文；
        - `description`：继续走 `_assemble_prompt`（风格/人物/分镜/负向约束），
          不得退化成一句分镜描述。
        `resolution=None` 仅测试/兼容旧调用。
        """
        if resolution is not None:
            source = str(resolution.get("source") or "")
            if source in ("h3", "manual"):
                return str(resolution.get("text") or "")
            return self._assemble_prompt(segment, style_prompt, character_artifact, video_data=video_data)
        rewritten = self._lookup_rewritten_prompt(prompt_rewrite_art, seg_id)
        if rewritten:
            return rewritten
        return self._assemble_prompt(segment, style_prompt, character_artifact, video_data=video_data)

    def _prompt_resolution(self, seg_id: str, video_generation_mode: str,
                           h3_segment_by_id: dict, h3_segments: list,
                           scene_map: dict, artifacts: dict, style: str,
                           grounding_model: str, clip: Optional[dict],
                           prompt_rewrite_art: Optional[dict]) -> dict:
        """当前输入指纹 + 有效正文解析（模式与输入逐字复现 H3 侧，见 Q1 契约）。"""
        h3_segment = h3_segment_by_id.get(seg_id) or {
            "id": seg_id, "shot_content": "", "duration": 0, "characters": [], "location": "",
        }
        _mode, fingerprint, dimensions = current_fingerprint(
            seg_id, video_generation_mode, h3_segments, scene_map, artifacts,
            style=style, grounding_model=grounding_model,
        )
        items = prompt_rewrite_art.get("items") if isinstance(prompt_rewrite_art, dict) else []
        h3_item = next(
            (item for item in items or [] if isinstance(item, dict) and item.get("id") == seg_id),
            None,
        )
        resolution = resolve_effective_prompt(
            h3_segment, h3_item, clip or {},
            current_fingerprint=fingerprint, current_dimensions=dimensions,
        )
        # WF-04：读时派生需要事后重判，必须落本次实际使用的指纹与维度
        resolution["fingerprint"] = fingerprint
        resolution["dimensions"] = dimensions
        return resolution

    def _get_style_keywords(self, session_data: dict) -> str:
        """从会话数据获取风格关键词"""
        style = session_data.get('style', 'realistic').lower()
        
        STYLE_MAP = {
            "anime": "anime style, vibrant colors, clean lines,",
            "realistic": "photorealistic, cinematic lighting, high-detail textures,",
            "cartoon": "cartoon style, thick outlines, bold colors,",
            "3d-disney": "3D CGI animation, Disney/Pixar style, smooth textures,",
            "oil-painting": "oil painting, artistic brushstrokes, rich textures,",
            "chinese-ink": "Chinese ink wash painting, traditional style, soft strokes,"
        }
        return STYLE_MAP.get(style, "cinematic, high quality,")

    # ─── 参考图获取 ───

    def _get_reference_image(self, sid: str, segment_id: str, scene_map: dict) -> str:
        """获取参考图路径：只认编排器按消费计划物化后的本地选中图。

        选中为空时的“最新已索引版本”回退由消费计划完成；不再扫描磁盘目录。
        """
        if segment_id in scene_map and scene_map[segment_id].get("selected"):
            path = scene_map[segment_id]["selected"]
            if os.path.exists(path):
                return path
        return ""

    def _get_next_reference_image(self, sid: str, segment_index: int, segments: list, scene_map: dict) -> Optional[str]:
        """首尾帧模式下，优先用下一个片段参考图作为尾帧。"""
        if segment_index + 1 >= len(segments):
            return None
        next_segment_id = segments[segment_index + 1].get("segment_id")
        if not next_segment_id:
            return None
        path = self._get_reference_image(sid, next_segment_id, scene_map)
        return path if path and os.path.exists(path) else None

    @staticmethod
    def _asset_selected_path(asset: dict) -> str:
        selected = asset.get("selected") or ""
        if selected and os.path.exists(selected):
            return selected
        # Legacy session compatibility: some old artifacts only have versions and no selected field.
        for path in reversed(asset.get("versions") or []):
            if path and os.path.exists(path):
                return path
        return ""

    @staticmethod
    def _build_name_asset_map(assets: list[dict]) -> dict[str, dict]:
        """Build name -> asset mapping from character_design characters/settings."""
        mapping = {}
        for asset in assets:
            name = str(asset.get("name") or "").strip()
            asset_id = str(asset.get("id") or "").strip()
            if name:
                mapping[name] = asset
            if asset_id:
                mapping[asset_id] = asset
        return mapping

    @staticmethod
    def _match_asset_by_name(name: str, assets: list[dict], asset_map: Optional[dict[str, dict]] = None) -> Optional[dict]:
        clean_name = (name or "").strip()
        if not clean_name:
            return None
        if asset_map and clean_name in asset_map:
            return asset_map[clean_name]
        for asset in assets:
            asset_name = str(asset.get("name") or "").strip()
            if asset_name and asset_name == clean_name:
                return asset
        for asset in assets:
            asset_name = str(asset.get("name") or "").strip()
            if asset_name and (asset_name in clean_name or clean_name in asset_name):
                return asset
        return None

    def _get_segment_reference_assets(self, segment: dict, character_artifact: dict) -> List[str]:
        """参考图生视频：按 segment.characters/location 读取角色/场景设计阶段用户选中的人物图和场景图。

        模型请求最多携带 MAX_VIDEO_REFERENCE_IMAGES 张参考图：超限时优先移除
        场景/地点类参考图，再截断人物类；只影响请求 image 参数，不改写正文。
        """
        characters = character_artifact.get("characters", []) if isinstance(character_artifact, dict) else []
        settings = character_artifact.get("settings", []) if isinstance(character_artifact, dict) else []
        character_map = self._build_name_asset_map(characters)
        setting_map = self._build_name_asset_map(settings)
        ordered: List[tuple[str, str]] = []
        seen = set()

        def add_asset(kind: str, asset: Optional[dict]) -> None:
            if not asset:
                return
            path = self._asset_selected_path(asset)
            if path and path not in seen:
                ordered.append((kind, path))
                seen.add(path)

        location = str(segment.get("location") or "").strip()
        add_asset("setting", self._match_asset_by_name(location, settings, setting_map))
        for character_name in segment.get("characters") or []:
            add_asset(
                "character",
                self._match_asset_by_name(str(character_name), characters, character_map),
            )

        if len(ordered) > MAX_VIDEO_REFERENCE_IMAGES:
            # 优先移除场景/地点，再保留前 N 个人物；保持原有顺序。
            ordered = [item for item in ordered if item[0] != "setting"]
            ordered = ordered[:MAX_VIDEO_REFERENCE_IMAGES]
        return [path for _, path in ordered]

    @staticmethod
    def _select_video_model(input_data: dict, session_meta: dict) -> tuple[str, str]:
        mode = (
            input_data.get("video_generation_mode")
            or session_meta.get("video_generation_mode")
            or "first_frame"
        )
        model_key = {
            "first_frame": "video_first_frame_model",
            "start_end_frame": "video_start_end_model",
            "reference": "video_reference_model",
        }.get(mode, "video_first_frame_model")
        model = input_data.get(model_key) or session_meta.get(model_key)
        if not model:
            # Legacy session compatibility: sessions created before mode-specific video models only have video_model.
            model = input_data.get("video_model") or session_meta.get("video_model")
        if not model:
            raise ValueError("Missing required model configuration: video_model")
        return mode, model

    # ─── 预览 / Payload ───

    @staticmethod
    def _collect_rewrite_results(video_clips: Optional[list]) -> dict:
        results = {}
        for clip in video_clips or []:
            if isinstance(clip, dict) and clip.get("id") and clip.get("rewrite_result"):
                results[clip["id"]] = clip["rewrite_result"]
        return results

    @staticmethod
    def _carry_over_selected(prev_clip: Optional[dict], versions: list) -> str:
        """预览/产物共用的选中规则：本轮新增版本优先，否则沿用已存选中。"""
        prev = prev_clip if isinstance(prev_clip, dict) else {}
        prev_versions = prev.get("versions") if isinstance(prev.get("versions"), list) else []
        if len(versions) > len(prev_versions):
            return versions[-1] if versions else ""
        return str(prev.get("selected") or (versions[-1] if versions else ""))

    @staticmethod
    def _carry_over_item(item: dict, prev_clip: Optional[dict], versions: list) -> dict:
        """产物重建时继承已存字段（本次没算出来就沿用，算出来则覆盖）。

        - `selected`：已存选中优先，否则最新版本（避免每次重建重置为 versions[-1]）；
        - `prompt_source` / `submitted_prompt` / `duration_adjustment` /
          `manual_prompt*`：跳过重生成的片段不会重算，必须继承。
        """
        prev = prev_clip if isinstance(prev_clip, dict) else {}
        # 选中规则只保留一处实现（避免两份逻辑漂移）
        item["selected"] = VideoDirectorAgent._carry_over_selected(prev, versions)
        for field in (
            "prompt_source", "submitted_prompt", "submitted_prompt_truncated",
            "duration_adjustment", "resolved_fingerprint", "resolved_dimensions",
            "manual_prompt", "manual_prompt_fingerprint", "manual_prompt_dimensions",
        ):
            if field not in item and field in prev:
                item[field] = prev[field]
        return item

    def _build_preview(self, sid: str, segments: list, scene_map: dict,
                       video_clips: Optional[list] = None) -> list:
        preview = []
        clip_map = {c.get("id"): c for c in (video_clips or []) if isinstance(c, dict) and c.get("id")}
        existing_rewrite_results = self._collect_rewrite_results(video_clips)
        for idx, seg in enumerate(segments, 1):
            segment_id = seg["segment_id"]
            versions = self._list_versions(sid, segment_id)
            ep_n = seg.get('episode_number', 1)
            seg_n = seg.get('segment_number', idx)
            item = {
                "id": segment_id,
                "name": f"第{ep_n}集-片段{seg_n}",
                "episode": ep_n,
                "index": seg_n,
                "description": self._display_prompt(seg, clip_map.get(segment_id)),
                "duration": seg.get('total_duration', 10),
                "selected": self._carry_over_selected(clip_map.get(segment_id), versions),
                "versions": versions,
                "status": asset_status(versions),
            }
            if existing_rewrite_results.get(segment_id):
                item["rewrite_result"] = existing_rewrite_results[segment_id]
            preview.append(item)
        return preview

    def _build_payload(self, sid: str, segments: list, video_clips: Optional[list] = None,
                       rewrite_results: Optional[dict] = None,
                       failure_markers: Optional[dict] = None) -> dict:
        clips = []
        clip_map = {c.get("id"): c for c in (video_clips or []) if isinstance(c, dict) and c.get("id")}
        failure_markers = failure_markers or {}
        existing_rewrite_results = self._collect_rewrite_results(video_clips)
        rewrite_results = rewrite_results or {}
        for idx, seg in enumerate(segments, 1):
            segment_id = seg["segment_id"]
            versions = self._list_versions(sid, segment_id)
            ep_n = seg.get('episode_number', 1)
            seg_n = seg.get('segment_number', idx)
            item = {
                "id": segment_id,
                "name": f"第{ep_n}集-片段{seg_n}",
                "episode": ep_n,
                "index": seg_n,
                "description": self._display_prompt(seg, clip_map.get(segment_id)),
                "duration": seg.get('total_duration', 10),
                "selected": versions[-1] if versions else "",
                "versions": versions,
                "status": asset_status(versions, stage_completed=True),
            }
            item = self._carry_over_item(item, clip_map.get(segment_id), versions)
            rewrite_result = rewrite_results.get(segment_id) or existing_rewrite_results.get(segment_id)
            if rewrite_result:
                item["rewrite_result"] = rewrite_result
            adjustment = self._duration_adjustments.get(segment_id)
            if adjustment:
                # Q2：夹取事实随产物透出（值来自 resolve_effective_duration）
                item["duration_adjustment"] = adjustment
            resolution = self._prompt_sources.get(segment_id)
            if resolution:
                # Q1：解析链摘要 + 实际提交正文（限长，避免产物膨胀）
                item["prompt_source"] = {
                    "source": str(resolution.get("source") or ""),
                    "freshness": str(resolution.get("freshness") or ""),
                    "stale_reasons": list(resolution.get("stale_reasons") or []),
                }
                submitted = str(resolution.get("submitted_prompt") or "")
                # 本轮有解析结果就以本轮为准（为空则清旧值，避免显示上次提交正文）
                item["submitted_prompt"] = submitted[:1000]
                if len(submitted) > 1000:
                    item["submitted_prompt_truncated"] = True
                else:
                    item.pop("submitted_prompt_truncated", None)
                item["resolved_fingerprint"] = str(resolution.get("fingerprint") or "")
                item["resolved_dimensions"] = dict(resolution.get("dimensions") or {})
            # 拷回失败原因：优先用本次执行的 marker，其次沿用已存 clip 上的字段（如“改选版本”重建路径）。
            # 仅在该片段仍为失败态时拷贝，避免已成功片段带着陈旧原因。
            if item["status"] == "failed":
                marker = failure_markers.get(segment_id)
                if not marker:
                    prev_clip = clip_map.get(segment_id) or {}
                    if prev_clip.get("error_type") or prev_clip.get("error"):
                        marker = {"error_type": prev_clip.get("error_type"), "error": prev_clip.get("error")}
                if marker:
                    if marker.get("error_type"):
                        item["error_type"] = marker["error_type"]
                    if marker.get("error"):
                        item["error"] = marker["error"]
            clips.append(item)
        return {
            "payload": {
                "session_id": sid,
                "clips": clips,
            },
            "stage_completed": True,
        }

    def _update_session_video_data(self, sid: str, segments: list, style_prompt: str) -> None:
        """保留兼容入口；session 状态统一由 WorkflowEngine 持久化。"""
        return

    async def _process_auto(self, input_data: Dict, intervention: Optional[Dict]) -> Dict:
        """auto 路径：一次轻量入队整批片段，由统一调度器派发；不按单模型并发排队。"""
        stage_started = time.monotonic()
        sid = input_data["session_id"]
        session_meta = self._session_meta(input_data)
        video_generation_mode = str(
            input_data.get("video_generation_mode")
            or session_meta.get("video_generation_mode")
            or "first_frame"
        )
        if video_generation_mode not in ("first_frame", "start_end_frame", "reference"):
            video_generation_mode = "first_frame"
        enable_concurrency = bool(input_data.get("enable_concurrency", True))
        video_ratio = input_data.get("video_ratio", "16:9")
        video_resolution = input_data.get("video_resolution", "768P")
        video_duration = self._optional_int(input_data.get("video_duration"))
        video_fps = self._optional_int(input_data.get("video_fps"))
        video_short_edge = self._optional_int(input_data.get("video_short_edge"))
        audio_reference_url = str(input_data.get("audio_reference_url") or "").strip() or None
        owner_login = str(
            input_data.get("_session_owner")
            or session_meta.get("owner")
            or "local"
        )
        runtime_map = input_data.get("_runtime_map") or {}

        def canonical_media(value):
            if value is None:
                return None
            return str(runtime_map.get(str(value), str(value)))

        artifacts = self._session_artifacts(input_data)
        episodes = artifacts.get("storyboard", {}).get("episodes", [])
        segments: List[dict] = []
        for episode in episodes:
            segments.extend(episode.get("segments", []))
        video_clips = artifacts.get("video_generation", {}).get("clips", [])
        logger.info(
            "[video_generation] start dispatch=auto session=%s mode=%s owner=%s segments=%d existing_clips=%d",
            sid, video_generation_mode, owner_login, len(segments), len(video_clips),
        )
        if not segments:
            raise Exception("未找到分镜片段数据，请先完成阶段3")
        clip_map = {
            clip["id"]: clip for clip in video_clips if isinstance(clip, dict) and clip.get("id")
        }
        ref_art = artifacts.get("reference_generation", {})
        scene_map = {s["id"]: s for s in ref_art.get("scenes", []) if "id" in s}
        character_art = artifacts.get("character_design", {})
        prompt_rewrite_art = artifacts.get("prompt_rewrite", {})

        h3_artifacts = {"character_design": character_art, "reference_generation": ref_art}
        h3_style = resolve_style_key(input_data, session_meta)
        h3_grounding_model = resolve_grounding_model(input_data, session_meta)
        style_zh = input_data.get("style") or session_meta.get("style") or "realistic"
        style_prompt = self._get_style_prompt(style_zh)

        runtime = get_dispatch_runtime()
        if runtime is None:
            logger.error("[video_generation] dispatch runtime unavailable session=%s", sid)
            raise RuntimeError("视频资源池调度尚未启动，不能执行 auto 生成")
        parameters = {
            "duration": video_duration,
            "ratio": video_ratio,
            "resolution": video_resolution,
            "fps": video_fps,
            "short_edge": video_short_edge,
        }
        explicit_profile = input_data.get("video_profile_id") or session_meta.get("video_profile_id")
        resolution = runtime.service.resolve_execution_pool(
            mode=video_generation_mode,
            explicit_profile_id=str(explicit_profile) if explicit_profile else None,
            parameters=parameters,
        )
        if resolution.error:
            logger.warning(
                "[video_generation] pool resolve failed session=%s mode=%s explicit_profile=%s reason=%s",
                sid, video_generation_mode, explicit_profile or "", resolution.error,
            )
            raise RuntimeError(
                f"video_dispatch_error:{resolution.error}: 无法为新执行选择兼容且就绪的资源池"
            )
        effective_parameters = resolution.contract.parameters
        video_ratio = effective_parameters.get("ratio", video_ratio)
        video_resolution = effective_parameters.get("resolution", video_resolution)
        video_fps = effective_parameters.get("fps", video_fps)
        video_short_edge = effective_parameters.get("short_edge", video_short_edge)
        if effective_parameters.get("duration") is not None:
            video_duration = effective_parameters["duration"]
        pool_runtime = runtime.service.runtime()
        profile = pool_runtime.profiles.get(str(resolution.contract.profile_id or ""))
        concurrency_cap = profile.max_concurrency_per_execution if profile else 8
        logger.info(
            "[video_generation] pool selected session=%s profile=%s revision=%s members=%s concurrency=%s",
            sid, resolution.contract.profile_id, resolution.contract.revision,
            ",".join(resolution.members) or "-", concurrency_cap,
        )
        h3_segments = collect_segments(
            artifacts.get("storyboard", {}),
            model="",
            session_override=video_duration,
            contract=resolution.contract.contract,
        )
        h3_segment_by_id = {item["id"]: item for item in h3_segments}

        regen_ids = set((intervention or {}).get("regenerate_clips") or [])
        targets = [
            segment
            for segment in segments
            if not regen_ids or segment.get("segment_id") in regen_ids
        ]
        items: List[BatchVideoItem] = []
        skipped_failures: Dict[str, dict] = {}
        for seg_index, seg in enumerate(segments):
            if seg not in targets:
                continue
            seg_id = seg["segment_id"]
            if not regen_ids and self._list_versions(sid, seg_id):
                logger.debug(
                    "[video_generation] item skipped session=%s item=%s reason=already_generated",
                    sid, seg_id,
                )
                continue
            clip = clip_map.get(seg_id)
            prompt_resolution = self._prompt_resolution(
                seg_id,
                video_generation_mode,
                h3_segment_by_id,
                h3_segments,
                scene_map,
                h3_artifacts,
                h3_style,
                h3_grounding_model,
                clip,
                prompt_rewrite_art,
            )
            self._prompt_sources[seg_id] = prompt_resolution
            prompt = self._final_prompt(
                seg,
                style_prompt,
                character_art,
                video_data=clip,
                prompt_rewrite_art=prompt_rewrite_art,
                seg_id=seg_id,
                resolution=prompt_resolution,
            )
            prompt_resolution["submitted_prompt"] = prompt

            image_path = None
            reference_paths: List[str] = []
            if video_generation_mode == "reference":
                reference_paths = self._get_segment_reference_assets(seg, character_art)
                if not reference_paths:
                    skipped_failures[seg_id] = {
                        "error_type": "missing_reference_images",
                        "error": "参考图缺失",
                    }
                    logger.warning(
                        "[video_generation] item skipped session=%s item=%s reason=missing_reference_images",
                        sid, seg_id,
                    )
                    continue
            else:
                image_path = self._get_reference_image(sid, seg_id, scene_map)
                if not image_path or not os.path.exists(image_path):
                    skipped_failures[seg_id] = {
                        "error_type": "missing_input_image",
                        "error": f"输入图缺失: {image_path}",
                    }
                    logger.warning(
                        "[video_generation] item skipped session=%s item=%s reason=missing_input_image image=%s",
                        sid, seg_id, os.path.basename(image_path) if image_path else "",
                    )
                    continue
            last_image_path = (
                self._get_next_reference_image(sid, seg_index, segments, scene_map)
                if video_generation_mode == "start_end_frame"
                else None
            )
            duration, adjustments = resolve_effective_duration(
                seg.get("total_duration", 10),
                video_duration,
                "",
                contract=resolution.contract.contract,
            )
            if adjustments:
                self._duration_adjustments[seg_id] = adjustments
            items.append(
                BatchVideoItem(
                    item_id=seg_id,
                    prompt=prompt,
                    save_path=self._next_version_path(sid, seg_id),
                    image_path=image_path,
                    last_image_path=last_image_path,
                    reference_image_paths=reference_paths or None,
                    duration=duration,
                    video_ratio=video_ratio,
                    resolution=video_resolution,
                    fps=video_fps,
                    short_edge=video_short_edge,
                    audio_reference_url=audio_reference_url,
                    canonical_image_path=canonical_media(image_path),
                    canonical_last_image_path=canonical_media(last_image_path),
                    canonical_reference_image_paths=[
                        canonical_media(path) for path in reference_paths
                    ] or None,
                    canonical_audio_reference_url=canonical_media(audio_reference_url),
                )
            )

        clip_failures_map: Dict[str, dict] = dict(skipped_failures)
        if not items:
            logger.info(
                "[video_generation] nothing to enqueue session=%s targets=%d skipped=%d",
                sid, len(targets), len(skipped_failures),
            )
            self._report_progress("视频生成", "没有需要生成的片段", 95)
            return self._build_payload(
                sid, segments, video_clips, {}, clip_failures_map
            )

        owner = owner_key(owner_login)
        execution_id = str(current_call_context().get("execution_id") or "")
        if not execution_id:
            execution_id = f"{sid}-{uuid.uuid4().hex[:8]}"
        from core.artifact_publisher import execution_work_root

        expected_root = execution_work_root(owner, "sessions", sid, execution_id)
        publish_result = bool(self.execution_root) and os.path.realpath(
            self.execution_root
        ) == os.path.realpath(expected_root)
        logger.info(
            "[video_generation] enqueue session=%s items=%d profile=%s mode=%s",
            sid, len(items), resolution.contract.profile_id, video_generation_mode,
        )
        try:
            handle = runtime.generation.submit(
                owner=owner,
                session_id=sid,
                execution_id=execution_id,
                batch_id=f"{execution_id}-{uuid.uuid4().hex[:8]}",
                contract=resolution.contract,
                members=list(resolution.members),
                items=items,
                enable_concurrency=enable_concurrency,
                max_concurrency_per_execution=concurrency_cap,
                queue_timeout_seconds=pool_runtime.queue_timeout_seconds,
                max_queued_jobs=pool_runtime.max_queued_jobs,
                owner_login=owner_login,
                publish_result=publish_result,
            )
        except Exception as exc:  # noqa: BLE001 - 预检后容量竞态必须转片段错误
            from core.video_dispatch_service import DispatchUnavailable

            if not isinstance(exc, DispatchUnavailable):
                logger.exception(
                    "[video_generation] enqueue failed session=%s items=%d",
                    sid, len(items),
                )
                raise
            error_code = str(getattr(exc, "error_code", "queue_full"))
            logger.warning(
                "[video_generation] dispatch rejected session=%s code=%s items=%d reason=%s",
                sid, error_code, len(items), str(exc)[:300],
            )
            for item in items:
                clip_failures_map[item.item_id] = {
                    "error_type": error_code,
                    "error": str(exc),
                }
            self._report_progress(
                "视频生成", f"调度拒绝: {error_code}", 5,
                data={
                    "video_dispatch_error": {
                        "error_code": error_code,
                        "reason": str(exc),
                    }
                },
            )
            return self._build_payload(
                sid, segments, video_clips, {}, clip_failures_map
            )

        logger.info(
            "[video_generation] dispatched session=%s batch=%s jobs=%s",
            sid, handle.batch_id,
            ",".join(f"{item_id}:{job_id}" for item_id, job_id in handle.job_ids.items()),
        )

        done = 0
        item_started: Dict[str, float] = {}

        def on_event(event: Dict) -> None:
            nonlocal done
            state = str(event.get("state") or "")
            seg_id = str(event.get("item_id") or "")
            job_id = str(handle.job_ids.get(seg_id) or "")
            if seg_id:
                item_started.setdefault(seg_id, time.monotonic())
            if state not in ("done", "failed"):
                logger.info(
                    "[video_generation] item state session=%s item=%s job=%s state=%s",
                    sid, seg_id, job_id, state,
                )
                return
            done += 1
            elapsed = time.monotonic() - item_started.get(seg_id, stage_started)
            percent = 5 + int(90 * done / max(1, len(items)))
            if state == "done":
                save_path = str(event.get("save_path") or "")
                logger.info(
                    "[video_generation] item done session=%s item=%s job=%s elapsed=%.1fs path=%s",
                    sid, seg_id, job_id, elapsed, os.path.basename(save_path),
                )
                versions = self._list_versions(sid, seg_id)
                self._report_progress(
                    "视频生成",
                    f"完成: {seg_id}",
                    percent,
                    data={
                        "asset_complete": {
                            "type": "clips",
                            "id": seg_id,
                            "status": "done",
                            "selected": save_path,
                            "versions": versions,
                        }
                    },
                )
                return
            error = event.get("error") if isinstance(event.get("error"), dict) else {}
            marker = {
                "error_type": str(error.get("error_type") or error.get("error_code") or "video_dispatch_error"),
                "error": str(error.get("reason") or error.get("error") or error)[:300],
            }
            clip_failures_map[seg_id] = marker
            log = logger.info if marker["error_type"] == "cancelled" else logger.warning
            log(
                "[video_generation] item failed session=%s item=%s job=%s elapsed=%.1fs error_type=%s code=%s reason=%s",
                sid, seg_id, job_id, elapsed, marker["error_type"],
                str(error.get("error_code") or ""), marker["error"],
            )
            self._report_progress(
                "视频生成",
                f"失败: {seg_id}",
                percent,
                data={
                    "asset_complete": {
                        "type": "clips",
                        "id": seg_id,
                        "status": "failed",
                        "selected": "",
                        "versions": [],
                        **marker,
                    }
                },
            )

        wait_timeout = (
            float(pool_runtime.queue_timeout_seconds)
            + float(getattr(Config, "TIMEOUT_VIDEO", 10800) or 10800)
            + 600.0
        )
        logger.info(
            "[video_generation] waiting session=%s items=%d timeout=%.0fs",
            sid, len(items), wait_timeout,
        )
        try:
            results = await run_in_threadpool(
                runtime.generation.wait,
                handle,
                on_event=on_event,
                cancel_check=self.cancellation_check,
                timeout=wait_timeout,
            )
        except Exception:
            logger.exception(
                "[video_generation] wait aborted session=%s items=%d done=%d",
                sid, len(items), done,
            )
            raise
        states = [str((result or {}).get("state") or "") for result in (results or {}).values()]
        succeeded = sum(1 for state in states if state == "succeeded")
        cancelled = sum(1 for state in states if state == "cancelled")
        failed = len(states) - succeeded - cancelled
        logger.info(
            "[video_generation] finished session=%s items=%d succeeded=%d failed=%d cancelled=%d elapsed=%.1fs",
            sid, len(items), succeeded, failed, cancelled, time.monotonic() - stage_started,
        )
        self._report_progress("视频生成", "完成", 100)
        return self._build_payload(sid, segments, video_clips, {}, clip_failures_map)


    # ─── 核心流程 ───

    async def process(self, input_data: Any, intervention: Optional[Dict] = None) -> Dict:
        
        input_data = self._merge_session_params(input_data)
        sid = input_data["session_id"]
        
        # ═══ 介入：用户选择指定版本 ═══
        if intervention and "selected_clips" in intervention:
            selected_clips = intervention["selected_clips"] # Dict[segment_id, path]
            logger.info(f"[VideoAgent] 用户更新片段选择: {selected_clips}")

            # 返回当前状态
            artifacts = self._session_artifacts(input_data)
            episodes = artifacts.get('storyboard', {}).get('episodes', [])
            segments = []
            for ep in episodes:
                segments.extend(ep.get("segments", []))
            video_clips = artifacts.get('video_generation', {}).get('clips', [])
            payload = self._build_payload(sid, segments, video_clips)
            for clip in payload.get("payload", {}).get("clips", []):
                clip_id = clip.get("id")
                if clip_id in selected_clips:
                    clip["selected"] = selected_clips[clip_id]
            return payload

        session_meta = self._session_meta(input_data)
        dispatch_mode = str(
            input_data.get("video_dispatch_mode")
            or session_meta.get("video_dispatch_mode")
            or ""
        ).strip().lower()
        if dispatch_mode == "auto":
            return await self._process_auto(input_data, intervention)
        video_generation_mode, video_model = self._select_video_model(input_data, session_meta)
        logger.info(
            "[video_generation] start dispatch=manual session=%s mode=%s model=%s",
            sid, video_generation_mode, video_model,
        )
        self._managed_owner = str(input_data.get("_session_owner") or session_meta.get("owner") or "")
        self._managed_execution = str(current_call_context().get("execution_id") or f"{sid}-{uuid.uuid4().hex}")
        self._managed_runtime_map = dict(input_data.get("_runtime_map") or {})
        llm_model = input_data.get("llm_model") or session_meta.get("llm_model") or ""
        enable_concurrency = input_data.get("enable_concurrency", True)
        from models.config_model import get_max_concurrency
        concurrency = get_max_concurrency(video_model, enable_concurrency)
        
        video_ratio = input_data.get("video_ratio", "16:9")
        video_resolution = input_data.get("video_resolution", "768P")
        video_duration = self._optional_int(input_data.get("video_duration"))
        video_fps = self._optional_int(input_data.get("video_fps"))
        video_short_edge = self._optional_int(input_data.get("video_short_edge"))
        audio_reference_url = str(input_data.get("audio_reference_url") or "").strip() or None
        video_sound = "on"
        video_shot_type = "multi"

        artifacts = self._session_artifacts(input_data)
        
        # 1. 获取拍摄片段列表 (从 Storyboard)
        episodes = artifacts.get('storyboard', {}).get('episodes', [])
        segments = []
        for ep in episodes:
            segments.extend(ep.get("segments", []))
        if not segments:
            raise Exception("未找到分镜片段数据，请先完成阶段3")
        
        video_clips = artifacts.get('video_generation', {}).get('clips', [])
        clip_map = {clip['id']: clip for clip in video_clips if isinstance(clip, dict) and clip.get('id')}
        rewrite_results_map = self._collect_rewrite_results(video_clips)
        # 逐片段失败原因（segment_id → {error_type?, error?}），随最终产物一并落盘（openspec design D1）
        clip_failures_map: dict = {}

        # 2. 获取参考图路径映射 (从 Reference Generation)
        ref_art = artifacts.get('reference_generation', {})
        scene_list = ref_art.get('scenes', [])
        scene_map = {s['id']: s for s in scene_list if 'id' in s}
        character_art = artifacts.get('character_design', {})
        prompt_rewrite_art = artifacts.get('prompt_rewrite', {})

        # Q1：H3 归一化分镜与指纹输入（一次计算，避免逐片段重算）
        h3_segments = collect_segments(
            artifacts.get("storyboard", {}), model=video_model, session_override=video_duration
        )
        h3_segment_by_id = {item["id"]: item for item in h3_segments}
        h3_artifacts = {"character_design": character_art, "reference_generation": ref_art}
        h3_style = resolve_style_key(input_data, session_meta)
        h3_grounding_model = resolve_grounding_model(input_data, session_meta)
        
        style_zh = input_data.get('style') or session_meta.get('style') or 'realistic'
        style_prompt = self._get_style_prompt(style_zh)

        # ═══ 介入：重新生成指定片段 ═══
        if intervention:
            regen_ids = intervention.get("regenerate_clips", [])
            if regen_ids:
                self._report_progress("视频生成", "重新生成中...", 5)
                segment_map = {s['segment_id']: s for s in segments}
                
                def regen_run():
                    done = 0
                    with ThreadPoolExecutor(max_workers=concurrency) as executor:
                        futs = {}
                        for seg_id in regen_ids:
                            seg = segment_map.get(seg_id)
                            clip = clip_map.get(seg_id) if clip_map.get(seg_id) else None
                            if not seg:
                                continue
                            resolution = self._prompt_resolution(
                                seg_id, video_generation_mode, h3_segment_by_id, h3_segments,
                                scene_map, h3_artifacts, h3_style, h3_grounding_model,
                                clip, prompt_rewrite_art,
                            )
                            self._prompt_sources[seg_id] = resolution
                            prompt = self._final_prompt(seg, style_prompt, character_art, video_data=clip,
                                                        prompt_rewrite_art=prompt_rewrite_art, seg_id=seg_id,
                                                        resolution=resolution)
                            resolution["submitted_prompt"] = prompt

                            reference_image_paths = None
                            if video_generation_mode == "reference":
                                img_path = None
                                reference_image_paths = self._get_segment_reference_assets(seg, character_art)
                                if not reference_image_paths:
                                    logger.warning("VideoDirectorAgent: %s 参考图模式未匹配到角色/场景设计阶段人物/场景图", seg_id)
                            else:
                                img_path = self._get_reference_image(sid, seg_id, scene_map)
                            duration = seg.get("total_duration", 10)
                            seg_index = segments.index(seg)
                            last_img_path = self._get_next_reference_image(sid, seg_index, segments, scene_map)
                            if video_generation_mode == "start_end_frame" and not last_img_path:
                                logger.warning("VideoDirectorAgent: %s 首尾帧模式缺少尾帧，回退为首帧生视频入参", seg_id)
                            existing_versions = self._list_versions(sid, seg_id)
                            self._report_progress("视频生成", f"启动生成: {seg_id}", 5, data={
                                "asset_complete": {
                                    "type": "clips", "id": seg_id,
                                    "status": "running",
                                    "versions": existing_versions,
                                }
                            })
                            fut = executor.submit(contextvars.copy_context().run, 
                                self._generate_one, sid, seg_id, prompt,
                                img_path, video_model, duration,
                                video_sound, video_shot_type, video_ratio, video_resolution,
                                video_generation_mode, last_img_path, reference_image_paths, llm_model,
                                video_duration, video_fps, video_short_edge, audio_reference_url
                            )
                            futs[fut] = seg_id
                        for fut in as_completed(futs):
                            sid_done = futs[fut]
                            failure = None
                            try:
                                _, res_path, rewrite_result, failure = fut.result()
                                if rewrite_result:
                                    rewrite_results_map[sid_done] = rewrite_result
                            except Exception as e:
                                logger.error(f"Regen future error for {sid_done}: {e}")
                                res_path = None
                                # 任务本身抛异常（非 _generate_one 内部已分类的路径）时在此分类，口径与现场一致
                                from models.custom_common import classify_model_unavailable

                                if classify_model_unavailable(e):
                                    failure = {"error_type": "model_unavailable", "error": str(e)[:300]}
                                else:
                                    failure = {"error": str(e)[:300]}
                            done += 1
                            pct = 5 + int(90 * done / max(1, len(regen_ids)))
                            if res_path:
                                versions = self._list_versions(sid, sid_done)
                                asset_complete = {
                                    "type": "clips", "id": sid_done,
                                    "status": "done",
                                    "selected": res_path,
                                    "versions": versions,
                                }
                                if rewrite_results_map.get(sid_done):
                                    asset_complete["rewrite_result"] = rewrite_results_map[sid_done]
                                self._report_progress("视频生成", f"完成: {sid_done}", pct, data={
                                    "asset_complete": asset_complete
                                })
                            else:
                                asset_complete = {
                                    "type": "clips", "id": sid_done,
                                    "status": "failed",
                                    "selected": "", "versions": [],
                                }
                                if failure:
                                    clip_failures_map[sid_done] = failure
                                    asset_complete.update(
                                        {k: v for k, v in failure.items() if k in ("error_type", "error")}
                                    )
                                if rewrite_results_map.get(sid_done):
                                    asset_complete["rewrite_result"] = rewrite_results_map[sid_done]
                                self._report_progress("视频生成", f"失败: {sid_done}", pct, data={
                                    "asset_complete": asset_complete
                                })
                loop = asyncio.get_running_loop()
                await asyncio.to_thread(regen_run)
                
                # 同步到 session artifacts
                self._update_session_video_data(sid, segments, style_prompt)
                
                return self._build_payload(sid, segments, video_clips, rewrite_results_map, clip_failures_map)

        # ═══ 正常流程：全量生成 ═══
        self._report_progress("视频生成", "正在准备数据...", 2)
        preview = self._build_preview(sid, segments, scene_map, video_clips)
        self._report_progress("视频生成", "加载视频列表", 5, data={"assets_preview": {"clips": preview}})

        def run():
            tasks = []
            for seg_index, seg in enumerate(segments):
                seg_id = seg["segment_id"]
                existing = self._list_versions(sid, seg_id)
                if existing:
                    continue
                resolution = self._prompt_resolution(
                    seg_id, video_generation_mode, h3_segment_by_id, h3_segments,
                    scene_map, h3_artifacts, h3_style, h3_grounding_model,
                    clip_map.get(seg_id), prompt_rewrite_art,
                )
                self._prompt_sources[seg_id] = resolution
                prompt = self._final_prompt(seg, style_prompt, character_art, video_data=None,
                                            prompt_rewrite_art=prompt_rewrite_art, seg_id=seg_id,
                                            resolution=resolution)
                resolution["submitted_prompt"] = prompt
                reference_image_paths = None
                if video_generation_mode == "reference":
                    img_path = None
                    reference_image_paths = self._get_segment_reference_assets(seg, character_art)
                    if not reference_image_paths:
                        logger.warning("VideoDirectorAgent: %s 参考图模式未匹配到角色/场景设计阶段人物/场景图", seg_id)
                else:
                    img_path = self._get_reference_image(sid, seg_id, scene_map)
                duration = seg.get("total_duration", 10)
                last_img_path = self._get_next_reference_image(sid, seg_index, segments, scene_map)
                if video_generation_mode == "start_end_frame" and not last_img_path:
                    logger.warning("VideoDirectorAgent: %s 首尾帧模式缺少尾帧，回退为首帧生视频入参", seg_id)
                tasks.append((seg_id, prompt, img_path, duration, last_img_path, reference_image_paths))
            if not tasks:
                self._report_progress("视频生成", "所有视频片段已存在", 95)
                return
            done = 0
            with ThreadPoolExecutor(max_workers=concurrency) as executor:
                futs = {}
                for seg_id, prompt, img_path, dur, last_img_path, reference_image_paths in tasks:
                    # 提交前立即发送正在运行的状态，让前端 UI 更新
                    self._report_progress("视频生成", f"启动生成: {seg_id}", 5, data={
                        "asset_complete": {
                            "type": "clips", "id": seg_id,
                            "status": "running"
                        }
                    })
                    fut = executor.submit(contextvars.copy_context().run, 
                        self._generate_one, sid, seg_id, prompt,
                        img_path, video_model, dur,
                        video_sound, video_shot_type, video_ratio, video_resolution,
                        video_generation_mode, last_img_path, reference_image_paths, llm_model,
                        video_duration, video_fps, video_short_edge, audio_reference_url
                    )
                    futs[fut] = seg_id
                for fut in as_completed(futs):
                    sid_done = futs[fut]
                    failure = None
                    try:
                        _, res_path, rewrite_result, failure = fut.result()
                        if rewrite_result:
                            rewrite_results_map[sid_done] = rewrite_result
                    except Exception as e:
                        logger.error(f"Video future error for {sid_done}: {e}")
                        res_path = None
                        from models.custom_common import classify_model_unavailable

                        if classify_model_unavailable(e):
                            failure = {"error_type": "model_unavailable", "error": str(e)[:300]}
                        else:
                            failure = {"error": str(e)[:300]}
                    done += 1
                    pct = 5 + int(90 * done / max(1, len(tasks)))
                    if res_path:
                        versions = self._list_versions(sid, sid_done)
                        asset_complete = {
                            "type": "clips", "id": sid_done,
                            "status": "done",
                            "selected": res_path,
                            "versions": versions,
                        }
                        if rewrite_results_map.get(sid_done):
                            asset_complete["rewrite_result"] = rewrite_results_map[sid_done]
                        self._report_progress("视频生成", f"完成: {sid_done}", pct, data={
                            "asset_complete": asset_complete
                        })
                    else:
                        asset_complete = {
                            "type": "clips", "id": sid_done,
                            "status": "failed",
                            "selected": "", "versions": [],
                        }
                        if failure:
                            clip_failures_map[sid_done] = failure
                            asset_complete.update(
                                {k: v for k, v in failure.items() if k in ("error_type", "error")}
                            )
                        if rewrite_results_map.get(sid_done):
                            asset_complete["rewrite_result"] = rewrite_results_map[sid_done]
                        self._report_progress("视频生成", f"失败: {sid_done}", pct, data={
                            "asset_complete": asset_complete
                        })
                    if self.cancellation_check and self.cancellation_check():
                        for f in futs:
                            if not f.done():
                                f.cancel()
                        break
        loop = asyncio.get_running_loop()
        await asyncio.to_thread(run)
        
        # 同步到 session artifacts
        self._update_session_video_data(sid, segments, style_prompt)
        
        self._report_progress("视频生成", "完成", 100)
        return self._build_payload(sid, segments, video_clips, rewrite_results_map, clip_failures_map)
