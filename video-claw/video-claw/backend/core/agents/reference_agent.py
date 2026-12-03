# -*- coding: utf-8 -*-
"""
阶段4: 参考图生成智能体
- 基于阶段3分镜(shots)，为每个分镜生成「首帧图像提示词」，再据此生成参考图
- 首帧提示词由 LLM 根据 shot 的 plot、visual_prompt、duration 生成
- 阶段5生视频时使用阶段3的原始分镜描述，而非首帧提示词
- 支持逐项实时预览、重新生成、多版本管理
"""

import asyncio
import contextvars
import json
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional

from core.asset_quality import (
    asset_status,
    evaluation_for,
    evaluation_payload,
    existing_evaluations,
)
from core.image_generation_defaults import (
    GENERATION_IMAGE_RATIO,
    GENERATION_IMAGE_RESOLUTION,
)
from prompts.loader import load_prompt

from .base_agent import AgentInterface

logger = logging.getLogger(__name__)


def ratio_to_size(ratio: str) -> str:
    """将视频比例转换为图像尺寸"""
    size_map = {
        "16:9": "1920*1080",
        "9:16": "1080*1920",
        "1:1": "1024*1024",
        "4:3": "1024*768",
        "3:4": "768*1024",
        "21:9": "2560*1080",
    }
    return size_map.get(ratio, "1920*1080")


class ReferenceGeneratorAgent(AgentInterface):
    """参考图生成：分镜(阶段3) → 首帧提示词(LLM) → 参考图(图像模型)"""

    def __init__(self):
        super().__init__(name="ReferenceGenerator")

    @staticmethod
    def check_enabled() -> None:
        from config import Config
        from core.script_errors import StageDisabledError

        if not Config.REFERENCE_GENERATION_ENABLED:
            raise StageDisabledError("reference_generation")

    @staticmethod
    def _first_shot_content(segment: dict) -> str:
        shots = segment.get("shots") if isinstance(segment, dict) else None
        if not isinstance(shots, list) or not shots or not isinstance(shots[0], dict):
            return ""
        return str(shots[0].get("content") or "")

    # ─── 版本管理 ───

    _IMAGE_EXTS = ("jpg", "jpeg", "png", "webp", "bmp")

    def _scenes_base(self, sid: str) -> str:
        return self._output_dir(os.path.join('code/result/image', str(sid), 'Scenes'), 'Scenes')

    def _local_versions(self, sid: str, shot_id: str) -> List[str]:
        scenes_dir = self._scenes_base(sid)
        if self.execution_root:
            patterns = [p for ext in self._IMAGE_EXTS for p in (f"{shot_id}.{ext}", f"{shot_id}_v*.{ext}")]
        else:
            patterns = [f"{shot_id}*.{ext}" for ext in self._IMAGE_EXTS]
        return self._local_files(scenes_dir, patterns)

    def _list_versions(self, sid: str, shot_id: str) -> List[str]:
        """某个分镜的全部版本：DB 视图中的历史版本 + 本次执行的新文件
        命名: shot_001_01.jpg, shot_001_01_v2.jpg, ...
        """
        return self._merge_history("scenes", shot_id, self._local_versions(sid, shot_id))

    def _next_version_path(self, sid: str, shot_id: str) -> str:
        """获取下一个版本路径（只看本地目录）"""
        scenes_dir = self._scenes_base(sid)
        os.makedirs(scenes_dir, exist_ok=True)

        existing = self._local_versions(sid, shot_id)
        if not existing:
            return os.path.join(scenes_dir, f"{shot_id}.jpg")

        max_v = 1
        for fp in existing:
            bn = os.path.splitext(os.path.basename(fp))[0]
            m = re.search(r'_v(\d+)$', bn)
            if m:
                max_v = max(max_v, int(m.group(1)))

        return os.path.join(scenes_dir, f"{shot_id}_v{max_v + 1}.jpg")

    # ─── 素材匹配 ───

    @staticmethod
    def _build_asset_map(character_design: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
        """从阶段2生成的素材数据中构建映射，不再直接扫描磁盘"""
        am: Dict[str, Dict[str, str]] = {'characters': {}, 'settings': {}}
        
        # 处理角色
        for char in character_design.get('characters', []):
            cid = char.get('id') or char.get('character_id')
            selected = char.get('selected')
            if cid and selected:
                am['characters'][cid] = selected
                
        # 处理场景
        for setting in character_design.get('settings', []):
            sid = setting.get('id') or setting.get('setting_id')
            selected = setting.get('selected')
            if sid and selected:
                am['settings'][sid] = selected
                
        return am

    @staticmethod
    def _script_original_text(script_json: Any) -> str:
        """首帧提示词使用的剧本原文。

        标准生成与保真导入产物都把完整基线存在 `meta.original_text`；
        早期产物可能只有顶层 `original_text`，仅作兼容读取。
        """
        if not isinstance(script_json, dict):
            return ""
        meta = script_json.get("meta")
        if isinstance(meta, dict):
            text = str(meta.get("original_text") or "").strip()
            if text:
                return text
        return str(script_json.get("original_text") or "").strip()

    def _collect_refs(self, segment: dict, asset_map: dict,
                      char_id_map: dict, setting_id_map: dict) -> List[str]:
        """为一个片段(Segment)收集参考原图路径（角色 + 场景素材）"""
        refs = []
        # 1. 角色匹配
        for cn in segment.get('characters', []):
            cid = char_id_map.get(cn)
            # 如果名称不直接匹配，尝试模糊匹配（部分包含）
            if not cid:
                for name, _id in char_id_map.items():
                    if name in cn or cn in name:
                        cid = _id
                        break
            
            if cid and cid in asset_map['characters']:
                refs.append(os.path.abspath(asset_map['characters'][cid]))
                logger.info(f"[{segment.get('segment_id', '')}] 添加角色参考图: {cn} -> {cid}")

        # 2. 场景匹配
        loc = segment.get('location', '')
        set_id = setting_id_map.get(loc)
        # 如果名称不直接匹配，尝试模糊匹配
        if not set_id and loc:
            for name, _id in setting_id_map.items():
                if name in loc or loc in name:
                    set_id = _id
                    logger.info(f"[{segment.get('segment_id', '')}] 场景模糊匹配成功: {loc} -> {name} ({set_id})")
                    break

        if set_id and set_id in asset_map['settings']:
            refs.append(os.path.abspath(asset_map['settings'][set_id]))
            logger.info(f"[{segment.get('segment_id', '')}] 添加场景参考图: {loc} -> {set_id}")
        else:
            logger.warning(f"[{segment.get('segment_id', '')}] 未找到场景参考图: location={loc}, set_id={set_id}, available_settings={list(asset_map['settings'].keys())}")
        
        logger.info(f"[{segment.get('segment_id', '')}] 共收集 {len(refs)} 张参考图")
        # 上限 10 是模型侧（Qwen 官方模型卡）口径；后端实现上限（如 vllm-omni 只接受 4 张）
        # 由图像适配层按 capabilities.max_reference_images 收敛并记录，本处不再自行裁剪
        # （openspec: custom-image-adapter-fidelity D1）。
        return refs[:10]

    def _get_descriptions(self, segment: dict, char_id_map: dict, setting_id_map: dict,
                          character_json: dict) -> tuple:
        """获取片段中涉及的角色和场景描述

        Returns:
            (character_description, setting_description)
        """
        # 角色描述
        char_descs = []
        for cn in segment.get('characters', []):
            cid = char_id_map.get(cn, '')
            if cid:
                for c in character_json.get('characters', []):
                    if (c.get('id') or c.get('character_id')) == cid:
                        desc = c.get('h3_description') or c.get('description', '')
                        if desc:
                            char_descs.append(f"{cn}: {desc}")
                        break

        # 场景描述
        loc = segment.get('location', '')
        set_id = setting_id_map.get(loc)
        setting_desc = ""
        if set_id:
            for s in character_json.get('settings', []):
                if (s.get('id') or s.get('setting_id')) == set_id:
                    setting_desc = s.get('description', '')
                    break

        return "； ".join(char_descs), setting_desc

    # ─── 首帧提示词生成 ───

    # ─── 预览构建 ───

    def _build_preview(self, sid: str, segments: list, session_data: dict = None) -> list:
        """构建片段预览列表（含当前状态）"""
        preview = []

        # 建立 scene_id 到 selected 路径的映射
        selected_map = {}
        if session_data and "artifacts" in session_data:
            ref_gen = session_data["artifacts"].get("reference_generation", {})
            for scene in ref_gen.get("scenes", []):
                sid_in_json = scene.get("id")
                if sid_in_json:
                    selected_map[sid_in_json] = scene.get("selected", "")

        for idx, seg in enumerate(segments, 1):
            segment_id = seg.get('segment_id', f'seg_unk_{idx}')
            versions = self._list_versions(sid, segment_id)

            # 优先从 artifacts 中读取 selected 字段，如果没有则回退到最后一个版本
            selected_path = selected_map.get(segment_id)
            if not selected_path:
                selected_path = versions[-1] if versions else ""

            # 获取该段下第一个镜头的 content 作为片段描述
            plot = ReferenceGeneratorAgent._first_shot_content(seg)
            ep_n = seg.get('episode_number', 1)
            seg_n = seg.get('segment_number', idx)

            preview.append({
                "id": segment_id,
                "name": f"第{ep_n}集-片段{seg_n}",
                "episode": ep_n,
                "index": seg_n,
                "description": plot,
                "selected": selected_path,
                "versions": versions,
                "status": asset_status(versions),
            })
        return preview

    # ─── 单张生成 ───

    def _generate_image_with_doctor(self, img_client, *, prompt: str, model: str,
                                    llm_model: str, context: dict, **kwargs) -> tuple:
        """Generate once; if doctor rewrites a prompt-related failure, retry once."""
        try:
            paths = img_client.generate_image(prompt=prompt, model=model, **kwargs)
            if not paths:
                raise RuntimeError("Image generation returned no output")
            return paths, prompt, None
        except Exception as exc:
            from .doctor_agent import DoctorAgent

            doctor = DoctorAgent(llm_model=llm_model)
            rewrite, diagnosis, rewrite_result = doctor.maybe_rewrite_prompt(
                stage="reference_generation",
                model=model,
                prompt=prompt,
                error=str(exc),
                context=context,
            )
            if not rewrite:
                logger.info("Doctor skipped reference prompt rewrite: %s", diagnosis.get("reason"))
                raise

            logger.info("Doctor rewrote reference prompt: reason_type=%s reason=%s",
                        diagnosis.get("reason_type"), diagnosis.get("reason"))
            paths = img_client.generate_image(prompt=rewrite, model=model, **kwargs)
            if not paths:
                raise RuntimeError("Image generation returned no output after doctor rewrite")
            return paths, rewrite, rewrite_result

    @staticmethod
    def _apply_eval_feedback_to_visual_prompt(current_prompt: str, eval_result: dict, version: int) -> str:
        suggested_prompt = (eval_result.get('suggested_prompt') or '').strip()
        if suggested_prompt:
            return suggested_prompt

        hard_failures = eval_result.get('hard_failures') or []
        soft_issues = eval_result.get('soft_issues') or []
        issues = eval_result.get('issues') or []
        suggestion = (eval_result.get('suggestion') or '').strip()

        feedback_lines = []
        if hard_failures:
            feedback_lines.append("硬性失败项：" + "；".join(map(str, hard_failures)))
        if issues:
            feedback_lines.append("主要问题：" + "；".join(map(str, issues)))
        if soft_issues:
            feedback_lines.append("软性问题：" + "；".join(map(str, soft_issues)))
        if suggestion:
            feedback_lines.append("修改建议：" + suggestion)
        if not feedback_lines:
            return current_prompt

        return (
            f"{current_prompt}\n\n"
            f"【第{version + 1}轮VLM评估反馈】\n"
            f"上一轮参考图未通过评估，请在下一轮生成时优先修正以下问题；不要改变角色核心外貌和场景核心设定：\n"
            + "\n".join(f"- {line}" for line in feedback_lines)
        )

    def _generate_one(self, img_client, sid: str, segment: dict,
                      first_frame_prompt: str, refs: List[str],
                      style: str, it2i_model: str, t2i_model: str,
                      video_ratio: str = "16:9", resolution: str = "1080P", vlm_model: str = "qwen3.5-plus",
                      character_description: str = "", setting_description: str = "",
                      llm_model: str = "",
                      max_versions: int = 3,
                      vlm_eval_enabled: Optional[bool] = None) -> tuple:
        """生成单个片段参考图，返回 (segment_id, path_or_None, eval_result)

        最多生成 max_versions 个版本，如果所有版本都没有达到硬性合格标准，
        使用 VLM 选择最好的一张作为最终参考图；评分关闭时首次成功生成后直接采纳。
        """
        # 生产参考图/首帧严格固定 16:9 / 2K（2560*1440）；调用方传入值仅保留兼容。
        video_ratio = GENERATION_IMAGE_RATIO
        resolution = GENERATION_IMAGE_RESOLUTION
        if vlm_eval_enabled is None:
            from config import settings

            vlm_eval_enabled = bool(settings.IMAGE_QUALITY_VLM_EVAL_ENABLED)
        else:
            vlm_eval_enabled = bool(vlm_eval_enabled)
        version_limit = max_versions if vlm_eval_enabled else 1
        segment_id = segment.get('segment_id', '')

        # 仅提取第一个镜头的描述作为当前 Plot
        plot = ReferenceGeneratorAgent._first_shot_content(segment)
        current_visual_prompt = first_frame_prompt

        # 取消时直接跳过，不抛异常，以保留已生成的部分结果
        if self.cancellation_check and self.cancellation_check():
            logger.info(f"ReferenceGeneratorAgent: {segment_id} 跳过（用户取消）")
            return segment_id, None, None, None

        model = it2i_model if refs else t2i_model
        logger.info(f"[{segment_id}] 使用模型: {model}, 参考图数量: {len(refs) if refs else 0}")
        if refs:
            for i, r in enumerate(refs):
                logger.info(f"[{segment_id}] 参考图[{i}]: {r}")

        # 收集所有生成的版本
        all_versions = []
        all_eval_results = []
        last_error = None

        for version in range(version_limit):
            self._check_cancel()

            style_prompt = self._get_style_prompt(style)
            full_prompt = f"{style_prompt}, {current_visual_prompt}"

            save_path = self._next_version_path(sid, segment_id)
            save_dir = os.path.dirname(save_path)

            try:
                paths, used_prompt, rewrite_result = self._generate_image_with_doctor(
                    img_client,
                    prompt=full_prompt,
                    model=model,
                    llm_model=llm_model,
                    context={
                        "segment_id": segment_id,
                        "location": segment.get("location", ""),
                        "characters": segment.get("characters", []),
                        "plot": plot,
                    },
                    image_paths=refs if refs else None,
                    session_id=str(sid),
                    save_dir=save_dir,
                    video_ratio=video_ratio,
                    resolution=resolution,
                )

                gen = paths[0]
                if gen != save_path:
                    if os.path.exists(save_path):
                        os.remove(save_path)
                    os.rename(gen, save_path)

                if not vlm_eval_enabled:
                    eval_result = {"evaluated": False, "eval_status": "disabled", "final_visual_prompt": current_visual_prompt}
                    if rewrite_result:
                        eval_result["rewrite_result"] = rewrite_result
                    return segment_id, save_path, eval_result, rewrite_result

                # VLM 评估
                eval_result = self._evaluate_with_vlm(save_path, segment, plot, current_visual_prompt,
                                                      character_description=character_description,
                                                      setting_description=setting_description,
                                                      vlm_model=vlm_model)

                # 评估服务不可用：保留本次图片并停止重试，不把评估故障变成多次生图（WF-11）。
                if eval_result.get("evaluated") is False:
                    logger.warning(
                        "[%s] 评估不可用（%s），保留本次图片并停止重试",
                        segment_id, eval_result.get("eval_status"),
                    )
                    eval_result["final_visual_prompt"] = current_visual_prompt
                    return segment_id, save_path, eval_result, rewrite_result

                score = eval_result.get('score', 0)
                hard_failures = eval_result.get('hard_failures') or []
                if 'is_acceptable' in eval_result:
                    is_acceptable = bool(eval_result.get('is_acceptable')) and not hard_failures
                else:
                    is_acceptable = not hard_failures and score >= 7

                logger.info(f"[{segment_id}] 版本{version + 1}: 评分 {score}/10, {'✓通过' if is_acceptable else '✗不通过'}")
                if hard_failures:
                    logger.warning(f"[{segment_id}] 硬性失败项: {hard_failures}")

                # 记录版本信息
                eval_result["final_visual_prompt"] = current_visual_prompt
                if used_prompt != full_prompt:
                    eval_result["doctor_rewrite_prompt"] = used_prompt
                if rewrite_result:
                    eval_result["rewrite_result"] = rewrite_result
                all_versions.append(save_path)
                all_eval_results.append(eval_result)

                # 如果 VLM 判定达到硬性标准，立即返回
                if is_acceptable:
                    return segment_id, save_path, eval_result, rewrite_result

                # 报告进度
                if version < version_limit - 1:
                    current_visual_prompt = self._apply_eval_feedback_to_visual_prompt(current_visual_prompt, eval_result, version)
                    logger.info(f"[{segment_id}] 下一轮将使用VLM反馈优化首帧提示词")
                    self._report_progress("参考图", f"重新生成中 ({version + 2}/{max_versions}): {segment_id}", 0)

            except Exception as e:
                last_error = e
                logger.error(f"Segment {segment_id} image generation failed: {e}")
                from models.custom_common import classify_model_unavailable

                if classify_model_unavailable(e):
                    # 模型级错误（鉴权/地址不可达等）：重试无意义，立即终止该片段的生成循环
                    logger.warning(f"Segment {segment_id}: model unavailable, skip remaining retries")
                    break

        # 所有版本都没有达到硬性标准，使用 VLM 选择最好的
        if vlm_eval_enabled and all_versions:
            logger.warning(f"[{segment_id}] 所有版本都未达到硬性合格标准，使用VLM选择最佳...")
            best_path, best_eval = self._select_best_with_vlm(
                all_versions, segment, plot, current_visual_prompt,
                character_description=character_description,
                setting_description=setting_description,
                vlm_model=vlm_model
            )
            if best_path and isinstance(best_eval, dict):
                best_eval["final_visual_prompt"] = current_visual_prompt
                hard_failures = best_eval.get("hard_failures") or []
                is_acceptable = bool(best_eval.get("is_acceptable")) and not hard_failures
                if is_acceptable:
                    return segment_id, best_path, best_eval, best_eval.get("rewrite_result") if isinstance(best_eval, dict) else None
                if hard_failures:
                    logger.warning(
                        "[%s] VLM选择的最佳图仍有硬性失败项，保留为候选图供人工确认: %s",
                        segment_id,
                        hard_failures,
                    )
                    return segment_id, best_path, best_eval, best_eval.get("rewrite_result") if isinstance(best_eval, dict) else None
                # 低分但已有候选图属于可人工确认的软失败，保留最佳图作为候选，避免把阶段误标为 failed。
                logger.warning(
                    "[%s] VLM选择的最佳图未达分数阈值，仍作为低分候选图保留: %s",
                    segment_id,
                    best_eval.get("issues", []),
                )
                return segment_id, best_path, best_eval, best_eval.get("rewrite_result") if isinstance(best_eval, dict) else None

        # 如果没有任何生成成功
        logger.warning(f"[{segment_id}] 没有成功生成任何图片")
        if all_eval_results and isinstance(all_eval_results[-1], dict):
            all_eval_results[-1]["final_visual_prompt"] = current_visual_prompt
        # 失败标记：模型级错误（鉴权/模型不存在/连接失败等）→ error_type=model_unavailable，供前端弹窗与排障
        failure_marker = None
        if last_error is not None:
            from models.custom_common import classify_model_unavailable

            if classify_model_unavailable(last_error):
                failure_marker = {"error_type": "model_unavailable", "error": str(last_error)[:300]}
            else:
                failure_marker = {"error": str(last_error)[:300]}
        return segment_id, None, failure_marker, None

    def _select_best_with_vlm(self, image_paths: List[str], segment: dict, plot: str, visual_prompt: str,
                              character_description: str = "", setting_description: str = "",
                              vlm_model: str = "qwen3.5-plus") -> tuple:
        """使用 VLM 从多个版本中选择最好的一张"""
        from models.vlm_client import VLM

        if not image_paths:
            return None, None

        segment_id = segment.get('segment_id', '')

        # 加载评估提示词
        select_prompt = load_prompt('reference', 'eval_select_best', 'zh').format(
            num_images=len(image_paths),
            num_images_minus_1=len(image_paths) - 1,
            plot=plot,
            visual_prompt=visual_prompt,
            character_description=character_description,
            setting_description=setting_description,
            images_list="\n".join([f"图片{i}: {p}" for i, p in enumerate(image_paths)])
        )

        try:
            vlm = VLM()
            result = vlm.query(select_prompt, image_paths=image_paths, model=vlm_model)
            logger.info(f"[{segment_id}] VLM选择结果: {result}")

            # 解析 JSON 结果
            import re
            json_match = re.search(r'\{[^{}]*\}', result, re.DOTALL)
            if json_match:
                selected = json.loads(json_match.group())
                selected_idx = selected.get('selected_index', 0)
                if 0 <= selected_idx < len(image_paths):
                    best_path = image_paths[selected_idx]
                    logger.info(f"[{segment_id}] VLM选择第{selected_idx + 1}张作为最佳图片")
                    hard_failures = selected.get('hard_failures') or []
                    score = selected.get('score', 5)
                    # 构建评估结果
                    best_eval = {
                        "score": score,
                        "hard_failures": hard_failures,
                        "soft_issues": selected.get('soft_issues', []),
                        "issues": selected.get('issues', []),
                        "is_acceptable": not hard_failures and score >= 7,
                        "selected_by_vlm": True,
                        "reason": selected.get('reason', '')
                    }
                    return best_path, best_eval

        except Exception as e:
            logger.error(f"[{segment_id}] VLM选择最佳图片失败: {e}")

        # 如果 VLM 选择失败，仍保留第一张候选图，避免“已有参考图”被误标成失败。
        return image_paths[0], {
            "evaluated": False,
            "eval_status": "selection_unavailable",
            "score": 0,
            "hard_failures": ["VLM选择最佳图片失败，无法确认硬性标准"],
            "issues": ["VLM选择最佳图片失败"],
            "is_acceptable": False,
            "selected_by_vlm": False,
        }

    def _evaluate_with_vlm(self, image_path: str, segment: dict, plot: str, visual_prompt: str,
                          character_description: str = "", setting_description: str = "",
                          vlm_model: str = "qwen3.5-plus") -> dict:
        """使用 VLM 评估首帧参考图"""
        try:
            from models.vlm_client import VLM
            vlm = VLM()

            eval_prompt = load_prompt('reference', 'eval_first_frame', 'zh').format(
                plot=plot,
                visual_prompt=visual_prompt,
                character_description=character_description,
                setting_description=setting_description
            )

            result = vlm.query(
                prompt=eval_prompt,
                image_paths=[image_path],
                model=vlm_model
            )

            if result and isinstance(result, list):
                result_text = result[0] if result else ""
            elif isinstance(result, str):
                result_text = result
            else:
                result_text = str(result)

            import json
            try:
                import re
                json_match = re.search(r'\{[^{}]*\}', result_text, re.DOTALL)
                if json_match:
                    eval_result = json.loads(json_match.group())
                    # 能解析即为已评估；失败分支显式 evaluated=False
                    eval_result.setdefault("evaluated", True)
                    eval_result.setdefault("eval_status", "ok")
                    return eval_result
            except Exception:
                pass

            return {
                "evaluated": False,
                "eval_status": "parse_failed",
                "score": 0,
                "hard_failures": ["VLM评估解析失败，无法确认硬性标准"],
                "issues": ["评估解析失败"],
                "is_acceptable": False,
            }

        except Exception as e:
            logger.warning(f"VLM evaluation failed: {e}")
            return {
                "evaluated": False,
                "eval_status": "unavailable",
                "score": 0,
                "hard_failures": ["VLM评估失败，无法确认硬性标准"],
                "issues": [str(e)],
                "is_acceptable": False,
            }

    # ─── 构建最终 payload ───

    def _build_payload(
        self,
        sid: str,
        segments: list,
        session_data: dict = None,
        prompts_map: dict = None,
        selected_images: dict = None,
        rewrite_results: dict = None,
        evaluations: dict = None,
        existing_evaluation_map: dict = None,
    ) -> dict:
        """构建最终 payload"""
        scenes = []
        if prompts_map is None:
            prompts_map = {}
        if selected_images is None:
            selected_images = {}
        rewrite_results = rewrite_results or {}
        evaluations = evaluations or {}
        if existing_evaluation_map is None:
            existing_evaluation_map = {}
            if session_data and "artifacts" in session_data:
                existing_evaluation_map = existing_evaluations(
                    (session_data["artifacts"] or {}).get("reference_generation") or {}, "scenes"
                )

        # 建立 scene_id 到 selected 路径的映射
        selected_map = {}
        existing_prompts = {}
        existing_rewrite_results = {}
        if session_data and "artifacts" in session_data:
            ref_gen = session_data["artifacts"].get("reference_generation", {})
            for scene in ref_gen.get("scenes", []):
                sid_in_json = scene.get("id")
                if sid_in_json:
                    selected_map[sid_in_json] = scene.get("selected", "")
                    existing_prompts[sid_in_json] = scene.get("visual_prompt", "")
                    if scene.get("rewrite_result"):
                        existing_rewrite_results[sid_in_json] = scene.get("rewrite_result")

        for idx, seg in enumerate(segments, 1):
            segment_id = seg.get('segment_id', f'seg_unk_{idx}')
            versions = self._list_versions(sid, segment_id)
            
            # 优先从本轮生成的 selected_images 中读取，如果找不到，再从 session 的 artifacts 中读取 selected 字段
            selected_path = selected_images.get(segment_id)
            if not selected_path:
                selected_path = selected_map.get(segment_id)
            if not selected_path:
                selected_path = versions[-1] if versions else ""

            # 获取该段下第一个镜头的 content 作为片段描述
            shots_summary = ReferenceGeneratorAgent._first_shot_content(seg)
            
            # 取提示词
            visual_prompt = prompts_map.get(segment_id) or existing_prompts.get(segment_id) or ""

            # 最终 payload 表示阶段已跑完；仍没有图片的片段应标记为 failed，避免覆盖实时失败状态。
            status = asset_status(versions, selected_path, stage_completed=True)
            item = {
                "id": segment_id,
                "name": f"第{seg.get('episode_number', 1)}集-片段{seg.get('segment_number', idx)}",
                "index": idx,
                "description": shots_summary,
                "visual_prompt": visual_prompt,
                "selected": selected_path,
                "versions": versions,
                "status": status,
            }
            rewrite_result = rewrite_results.get(segment_id) or existing_rewrite_results.get(segment_id)
            if rewrite_result:
                item["rewrite_result"] = rewrite_result
            evaluation = evaluation_for(evaluations, existing_evaluation_map, segment_id)
            if evaluation is not None:
                item["evaluation"] = evaluation
            scenes.append(item)
        return {
            "payload": {
                "session_id": sid,
                "scenes": scenes,
            },
            "stage_completed": True,
        }

    # ─── 核心流程 ───

    async def process(self, input_data: Any, intervention: Optional[Dict] = None) -> Dict:
        from config import settings
        from models.image_client import ImageClient
        from models.llm_client import LLM

        self.check_enabled()
        # 从编排器注入的 session 快照补齐缺失参数，避免各阶段直接读取 session JSON。
        input_data = self._merge_session_params(input_data)

        sid = input_data["session_id"]
        mode = str(input_data.get("video_generation_mode") or "first_frame").strip().lower()
        if mode == "reference":
            # reference 模式：视频与改写 grounding 直接消费角色/场景资产，分镜图不被消费。
            # 在构造任何客户端、收集分镜之前短路（design D2）：零图像生成、零评估、零文件产出。
            from core.reference_skip import build_reference_skip

            regen_scenes = (intervention or {}).get("regenerate_scenes") if isinstance(intervention, dict) else None
            if regen_scenes:
                logger.info(
                    "[ReferenceAgent] reference 模式忽略单条重生成请求（本阶段不生成分镜图）: %s",
                    regen_scenes,
                )
            logger.info("[ReferenceAgent] reference 模式跳过参考图生成: session=%s", sid)
            self._report_progress("参考图", "本模式不生成参考图", 100)
            return {
                "payload": {
                    "session_id": sid,
                    "scenes": [],
                    "skip": build_reference_skip(mode),
                },
                "stage_completed": True,
            }

        style = input_data.get("style", "anime")
        video_ratio = GENERATION_IMAGE_RATIO
        resolution = GENERATION_IMAGE_RESOLUTION
        llm_model = self._require_input(input_data, "llm_model")
        t2i = self._require_input(input_data, "image_t2i_model")
        it2i = self._require_input(input_data, "image_it2i_model")
        vlm_eval_enabled = bool(settings.IMAGE_QUALITY_VLM_EVAL_ENABLED)
        vlm_model = self._require_input(input_data, "vlm_model") if vlm_eval_enabled else (input_data.get("vlm_model") or "")
        # 根据 enable_concurrency 决定并发数
        enable_concurrency = input_data.get("enable_concurrency", True)
        logger.info(f"[ReferenceAgent] enable_concurrency={enable_concurrency}")
        # 取 t2i 和 it2i 中的最大并发数
        from models.config_model import get_max_concurrency
        max_t2i = get_max_concurrency(t2i, enable_concurrency)
        max_it2i = get_max_concurrency(it2i, enable_concurrency)
        concurrency = max(max_t2i, max_it2i)
        logger.info(f"[ReferenceAgent] 使用并发数={concurrency}")

        artifacts = self._session_artifacts(input_data)
        session_data = {
            "meta": self._session_meta(input_data),
            "artifacts": artifacts,
        }
        
        # 提取已经存在于 session 中的 visual_prompts
        session_visual_prompts = {}
        ref_gen = artifacts.get("reference_generation", {})
        for scene in ref_gen.get("scenes", []):
            sid_in_json = scene.get("id")
            vp = scene.get("visual_prompt")
            if sid_in_json and vp:
                session_visual_prompts[sid_in_json] = vp

        img_client = ImageClient(
            dashscope_api_key=settings.DASHSCOPE_API_KEY,
            dashscope_base_url=settings.DASHSCOPE_BASE_URL,
            gpt_api_key=settings.OPENAI_API_KEY,
            gpt_base_url=settings.OPENAI_BASE_URL,
            proxy=settings.provider_proxy("openai"),
            ark_api_key=settings.ARK_API_KEY,
            ark_base_url=settings.ARK_BASE_URL,
        )

        episodes = artifacts.get('storyboard', {}).get('episodes', [])
        if not episodes:
            raise Exception("未找到分镜剧集数据，请先完成阶段3")

        segments = []
        for ep in episodes:
            for seg in ep.get("segments", []):
                segments.append(seg)
                
        if not segments:
            raise Exception("未找到分镜片段数据，请先完成阶段3")

        logger.info(f"[ReferenceAgent] 解析到 {len(segments)} 个拍摄片段")

        script_json = artifacts.get('script_generation', {})
        character_json = artifacts.get('character_design', {})

        # 判断中英文
        is_zh = self._session_language(
            input_data, title=script_json.get("title", ""),
            body=(script_json.get("meta") or {}).get("original_text", "") if isinstance(script_json.get("meta"), dict) else "",
        ) == "zh"

        # 构建 name → id 映射（用于素材匹配）
        char_id_map = {}
        for c in character_json.get('characters', []):
            chara_id = c.get('id') or c.get('character_id') or ''
            char_id_map[c['name']] = chara_id

        setting_id_map = {}
        for s in character_json.get('settings', []):
            set_id = s.get('id') or s.get('setting_id') or ''
            setting_id_map[s['name']] = set_id

        asset_map = self._build_asset_map(character_json)

        # ═══ 介入：重新生成指定分段 ═══
        if intervention:
            regen_scenes = intervention.get("regenerate_scenes", [])

            if regen_scenes:
                self._report_progress("参考图", "重新生成中...", 2)

                fresh_episodes = artifacts.get('storyboard', {}).get('episodes', [])
                
                fresh_segments = []
                for ep in fresh_episodes:
                    fresh_segments.extend(ep.get("segments", []))
                    
                fresh_segment_map = {s['segment_id']: s for s in fresh_segments}

                selected_images = {}
                prompt_map = {}  # segment_id → first_frame_prompt
                rewrite_results_map = {}
                evaluations_map: Dict[str, Any] = {}

                def regen_run():
                    total = len(regen_scenes)
                    done = 0
                    nonlocal selected_images
                    nonlocal prompt_map

                    def calc_pct_regen(completed: int) -> int:
                        return min(95, 5 + int(90 * completed / max(total, 1)))

                    def regen_segment_run(segment_id: str, index: int):
                        existing_versions = self._list_versions(sid, segment_id)
                        self._report_progress("参考图", f"正在生成: {segment_id}", 5, data={
                            "asset_complete": {
                                "type": "scenes",
                                "id": segment_id,
                                "status": "running",
                                "versions": existing_versions,
                            }
                        })
                        seg = fresh_segment_map.get(segment_id, {})
                        plot = ReferenceGeneratorAgent._first_shot_content(seg)
                        char_desc, set_desc = self._get_descriptions(seg, char_id_map, setting_id_map, character_json)

                        existing_vp = session_visual_prompts.get(segment_id)
                        if existing_vp:
                            ff_prompt = existing_vp
                            logger.info(f"[{segment_id}] 重新生成时命中已有提示词，复用原提示词...")
                        else:
                            ff_prompt_tpl = load_prompt('reference', 'first_frame', 'zh' if is_zh else 'en')
                            try:
                                local_llm = LLM()
                                ff_prompt_resp = self._cancellable_query(
                                    local_llm,
                                    prompt=ff_prompt_tpl.format(
                                        original_text=self._script_original_text(script_json),
                                        plot=plot,
                                        character_description=char_desc,
                                        setting_description=set_desc
                                    ),
                                    model=llm_model
                                )
                                if hasattr(ff_prompt_resp, 'content'):
                                    ff_prompt = ff_prompt_resp.content.strip()
                                else:
                                    ff_prompt = str(ff_prompt_resp).strip()
                            except Exception as e:
                                logger.error(f"Error generating first-frame prompt for {segment_id}: {e}")
                                ff_prompt = plot[:200]

                        logger.info(f"[{segment_id}] first-frame prompt: {ff_prompt}...")

                        refs = self._collect_refs(seg, asset_map, char_id_map, setting_id_map)
                        char_desc, set_desc = self._get_descriptions(
                            seg, char_id_map, setting_id_map, character_json
                        )
                        result_segment_id, result_path, eval_result, rewrite_result = self._generate_one(
                            img_client, sid,
                            seg, ff_prompt, refs,
                            style, it2i, t2i, video_ratio, resolution, vlm_model,
                            character_description=char_desc, setting_description=set_desc,
                            llm_model=llm_model,
                            vlm_eval_enabled=vlm_eval_enabled,
                        )
                        final_prompt = ff_prompt
                        if isinstance(eval_result, dict):
                            final_prompt = eval_result.get("final_visual_prompt") or ff_prompt
                        return result_segment_id, result_path, eval_result, final_prompt, rewrite_result

                    # 并发生成提示词与图像
                    self._report_progress("参考图", f"生成参考图... 0/{total}", 5)
                    with ThreadPoolExecutor(max_workers=concurrency) as executor:
                        futs = {}
                        for i, segment_id in enumerate(regen_scenes):
                            fut = executor.submit(contextvars.copy_context().run, regen_segment_run, segment_id, i)
                            futs[fut] = segment_id
                        for fut in as_completed(futs):
                            segment_id_done = futs[fut]
                            eval_result = None
                            try:
                                _, result_path, eval_result, ff_prompt, rewrite_result = fut.result()
                                prompt_map[segment_id_done] = ff_prompt
                                if isinstance(eval_result, dict):
                                    evaluations_map[segment_id_done] = eval_result
                                if rewrite_result:
                                    rewrite_results_map[segment_id_done] = rewrite_result
                            except Exception as e:
                                logger.error(f"Regen future error for {segment_id_done}: {e}")
                                result_path = None
                            done += 1
                            pct = calc_pct_regen(done)
                            if result_path:
                                selected_images[segment_id_done] = result_path
                                versions = self._list_versions(sid, segment_id_done)
                                asset_complete = {
                                    "type": "scenes", "id": segment_id_done,
                                    "status": "done",
                                    "selected": result_path,
                                    "versions": versions,
                                }
                                if rewrite_results_map.get(segment_id_done):
                                    asset_complete["rewrite_result"] = rewrite_results_map[segment_id_done]
                                evaluation_view = evaluation_payload(eval_result)
                                if evaluation_view is not None:
                                    asset_complete["evaluation"] = evaluation_view
                                self._report_progress("参考图", f"完成: {segment_id_done}", pct, data={
                                    "asset_complete": asset_complete
                                })
                            else:
                                versions = self._list_versions(sid, segment_id_done)
                                fallback_path = versions[-1] if versions else ""
                                if fallback_path:
                                    selected_images[segment_id_done] = fallback_path
                                asset_complete = {
                                    "type": "scenes", "id": segment_id_done,
                                    "status": "done" if fallback_path else "failed",
                                    "selected": fallback_path,
                                    "versions": versions,
                                }
                                if (not fallback_path) and isinstance(eval_result, dict):
                                    if eval_result.get("error_type"):
                                        asset_complete["error_type"] = eval_result["error_type"]
                                    if eval_result.get("error"):
                                        asset_complete["error"] = eval_result["error"]
                                if rewrite_results_map.get(segment_id_done):
                                    asset_complete["rewrite_result"] = rewrite_results_map[segment_id_done]
                                evaluation_view = evaluation_payload(eval_result)
                                if evaluation_view is not None:
                                    asset_complete["evaluation"] = evaluation_view
                                message = f"完成: {segment_id_done}" if fallback_path else f"失败: {segment_id_done}"
                                self._report_progress("参考图", message, pct, data={
                                    "asset_complete": asset_complete
                                })
                            # 检查取消
                            if self.cancellation_check and self.cancellation_check():
                                logger.info("ReferenceGeneratorAgent: 用户取消重新生成，停止等待剩余任务")
                                for f in futs:
                                    if not f.done():
                                        f.cancel()
                                break

                loop = asyncio.get_running_loop()
                await asyncio.to_thread(regen_run)

                self._report_progress("参考图", "完成", 100)
                return self._build_payload(sid, fresh_segments, session_data, prompt_map, selected_images, rewrite_results_map, evaluations_map)

        # ═══ 正常流程：全量生成 ═══
        self._report_progress("参考图", "加载分镜数据...", 5)

        # 发送预览列表
        preview = self._build_preview(sid, segments, session_data)
        self._report_progress("参考图", "加载分镜列表", 8, data={"assets_preview": {"scenes": preview}})

        first_frame_prompts = {}  # 提升作用域，用于最后写回结果文件
        selected_images_map = {}  # 提升作用域，记录本轮新生成且 VLM 挑选出来的图片路径
        rewrite_results_map = {}
        evaluations_map: Dict[str, Any] = {}

        def run():
            nonlocal first_frame_prompts
            nonlocal selected_images_map
            nonlocal rewrite_results_map
            # 筛选需要生成的（跳过已有图的；失败条目即使留有历史版本也要重跑）
            existing_artifact = self._session_artifact(input_data, "reference_generation") or {}
            failed_ids = {
                str(scene.get("id"))
                for scene in (existing_artifact.get("scenes") or [])
                if isinstance(scene, dict) and scene.get("status") == "failed"
            }
            pending_segments = []
            for seg in segments:
                segment_id = seg['segment_id']
                existing = self._list_versions(sid, segment_id)
                if existing and str(segment_id) not in failed_ids:
                    continue
                pending_segments.append(seg)

            if not pending_segments:
                self._report_progress("参考图", "所有分镜图已存在", 95)
                return

            total = len(pending_segments)

            def calc_pct(completed: int) -> int:
                """并发阶段只按完成数量推进，避免提交任务时进度虚高。"""
                return min(95, 10 + int(85 * completed / max(total, 1)))

            done = 0

            # 步骤2-6(每片段)：流式生成提示词并立即开始图像生成
            self._report_progress("参考图", f"开始生成... 0/{total}", calc_pct(0))
            
            with ThreadPoolExecutor(max_workers=concurrency) as executor:
                futs = {}
                done = 0
                
                def segment_run(seg: dict, index: int):
                    segment_id = seg['segment_id']

                    self._report_progress("参考图", f"正在生成: {segment_id}", calc_pct(done), data={
                        "asset_complete": {
                            "type": "scenes", "id": segment_id,
                            "status": "running"
                        }
                    })

                    plot = ReferenceGeneratorAgent._first_shot_content(seg)
                    char_desc, set_desc = self._get_descriptions(seg, char_id_map, setting_id_map, character_json)

                    existing_vp = session_visual_prompts.get(segment_id)
                    if existing_vp:
                        ff_prompt = existing_vp
                        logger.info(f"[{segment_id}] 命中已有提示词，复用原提示词...")
                    else:
                        ff_prompt_tpl = load_prompt('reference', "first_frame", 'zh' if is_zh else 'en')
                        try:
                            local_llm = LLM()
                            ff_prompt_resp = self._cancellable_query(
                                local_llm,
                                prompt=ff_prompt_tpl.format(
                                    original_text=self._script_original_text(script_json),
                                    plot=plot,
                                    character_description=char_desc,
                                    setting_description=set_desc
                                ),
                                model=llm_model
                            )
                            if hasattr(ff_prompt_resp, 'content'):
                                ff_prompt = ff_prompt_resp.content.strip()
                            else:
                                ff_prompt = str(ff_prompt_resp).strip()
                        except Exception as e:
                            logger.error(f"Error generating first-frame prompt for {segment_id}: {e}")
                            ff_prompt = plot[:200]

                    logger.info(f"[{segment_id}] Prompt ready, starting image generation...")

                    refs = self._collect_refs(seg, asset_map, char_id_map, setting_id_map)
                    char_desc, set_desc = self._get_descriptions(seg, char_id_map, setting_id_map, character_json)
                    result_segment_id, result_path, eval_result, rewrite_result = self._generate_one(
                        img_client, sid,
                        seg, ff_prompt, refs,
                        style, it2i, t2i, video_ratio, resolution, vlm_model,
                        character_description=char_desc, setting_description=set_desc,
                        llm_model=llm_model,
                        vlm_eval_enabled=vlm_eval_enabled,
                    )
                    final_prompt = ff_prompt
                    if isinstance(eval_result, dict):
                        final_prompt = eval_result.get("final_visual_prompt") or ff_prompt
                    return result_segment_id, result_path, eval_result, final_prompt, rewrite_result

                for i, seg in enumerate(pending_segments):
                    segment_id = seg['segment_id']
                    fut = executor.submit(contextvars.copy_context().run, segment_run, seg, i)
                    futs[fut] = segment_id

                # 4. 等待所有任务完成
                cancelled = False
                for fut in as_completed(futs):
                    segment_id_done = futs[fut]
                    eval_result = None
                    try:
                        _, result_path, eval_result, ff_prompt, rewrite_result = fut.result()
                        first_frame_prompts[segment_id_done] = ff_prompt
                        if isinstance(eval_result, dict):
                            evaluations_map[segment_id_done] = eval_result
                        if rewrite_result:
                            rewrite_results_map[segment_id_done] = rewrite_result
                    except Exception as e:
                        logger.error(f"Image future error for {segment_id_done}: {e}")
                        result_path = None
                    
                    done += 1
                    pct = calc_pct(done)
                    
                    if result_path:
                        selected_images_map[segment_id_done] = result_path
                        versions = self._list_versions(sid, segment_id_done)
                        asset_complete = {
                            "type": "scenes", "id": segment_id_done,
                            "status": "done",
                            "selected": result_path,
                            "versions": versions,
                        }
                        if rewrite_results_map.get(segment_id_done):
                            asset_complete["rewrite_result"] = rewrite_results_map[segment_id_done]
                        evaluation_view = evaluation_payload(eval_result)
                        if evaluation_view is not None:
                            asset_complete["evaluation"] = evaluation_view
                        self._report_progress("参考图", f"完成: {segment_id_done}", pct, data={
                            "asset_complete": asset_complete
                        })
                    else:
                        versions = self._list_versions(sid, segment_id_done)
                        fallback_path = versions[-1] if versions else ""
                        if fallback_path:
                            selected_images_map[segment_id_done] = fallback_path
                        asset_complete = {
                            "type": "scenes", "id": segment_id_done,
                            "status": "done" if fallback_path else "failed",
                            "selected": fallback_path,
                            "versions": versions,
                        }
                        if (not fallback_path) and isinstance(eval_result, dict):
                            if eval_result.get("error_type"):
                                asset_complete["error_type"] = eval_result["error_type"]
                            if eval_result.get("error"):
                                asset_complete["error"] = eval_result["error"]
                        if rewrite_results_map.get(segment_id_done):
                            asset_complete["rewrite_result"] = rewrite_results_map[segment_id_done]
                        evaluation_view = evaluation_payload(eval_result)
                        if evaluation_view is not None:
                            asset_complete["evaluation"] = evaluation_view
                        message = f"完成: {segment_id_done}" if fallback_path else f"失败: {segment_id_done}"
                        self._report_progress("参考图", message, pct, data={
                            "asset_complete": asset_complete
                        })
                    
                    # 检查取消
                    if self.cancellation_check and self.cancellation_check():
                        logger.info("ReferenceGeneratorAgent: 用户取消，停止等待剩余任务")
                        for f in futs:
                            if not f.done():
                                f.cancel()
                        cancelled = True
                        break

            if cancelled:
                self._report_progress("参考图", "已取消（保留已完成图片）", 96)
            else:
                self._report_progress("参考图", "保存结果...", 96)

        loop = asyncio.get_running_loop()
        try:
            await asyncio.to_thread(run)
        except Exception as e:
            if "cancel" in str(e).lower():
                logger.info("ReferenceGeneratorAgent: 用户取消，返回已完成部分结果")
                self._report_progress("参考图", "已取消（保留已完成图片）", 100)
                return self._build_payload(sid, segments, session_data, first_frame_prompts, selected_images_map, rewrite_results_map, evaluations_map)
            raise

        self._report_progress("参考图", "完成", 100)
        return self._build_payload(sid, segments, session_data, first_frame_prompts, selected_images_map, rewrite_results_map, evaluations_map)
