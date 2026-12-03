# -*- coding: utf-8 -*-
"""
阶段2: 角色/场景设计智能体
基于阶段1的剧本JSON生成角色4视图和场景全景图
支持单项重新生成、历史版本切换
图片以 character_id / setting_id 命名
"""

import asyncio
import contextvars
import json
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional

from core import script_revision
from core.asset_kind import (
    ASSET_KIND_BUILDING,
    ASSET_KIND_HUMAN,
    asset_eval_view_rule,
    asset_kind_focus,
    asset_kind_for,
    asset_kind_label,
    asset_view_requirement,
    item_asset_kind,
)
from core.image_generation_defaults import (
    GENERATION_IMAGE_RATIO,
    GENERATION_IMAGE_RESOLUTION,
)
from core.asset_quality import (
    EVALUATION_KEYS,
    asset_status,
    evaluation_payload,
)
from core.asset_quality import (
    existing_evaluations as _existing_evaluations_shared,
)
from prompts.loader import load_prompt

from .base_agent import AgentInterface

logger = logging.getLogger(__name__)


class CharacterDesignerAgent(AgentInterface):
    """角色/场景设计：从剧本JSON读取描述 → 生成角色4视图 + 场景全景图"""

    def __init__(self):
        super().__init__(name="CharacterDesigner")

    # ─── 提示词模板 ───

    @staticmethod
    def _char_prompt(name: str, desc: str, style: str, species: str = "",
                     asset_kind: str = "") -> str:
        """角色资产提示词：human 走人物四视图，非人物走通用资产视图。"""
        kind = asset_kind_for(asset_kind or species, container="characters")
        if kind == ASSET_KIND_HUMAN:
            human_template = load_prompt('character', 'character', 'zh')
            return human_template.format(name=name, desc=desc, style=style)
        asset_template = load_prompt('character', 'asset', 'zh')
        return asset_template.format(
            name=name, desc=desc, style=style,
            kind_label=asset_kind_label(kind), kind_focus=asset_kind_focus(kind),
            view_requirement=asset_view_requirement(kind),
        )

    @staticmethod
    def _setting_prompt(name: str, desc: str, style: str, asset_kind: str = "") -> str:
        """场景提示词：建筑走通用资产视图，其余沿用场景全景模板。"""
        kind = asset_kind_for(asset_kind, container="settings")
        if kind == ASSET_KIND_BUILDING:
            asset_template = load_prompt('character', 'asset', 'zh')
            return asset_template.format(
                name=name, desc=desc, style=style,
                kind_label=asset_kind_label(kind), kind_focus=asset_kind_focus(kind),
                view_requirement=asset_view_requirement(kind),
            )
        # 加载基础场景提示词模板
        template = load_prompt('setting', 'setting', 'zh')
        # 替换场景信息
        return template.format(name=name, desc=desc, style=style)

    @staticmethod
    def _apply_eval_feedback_to_prompt(base_prompt: str, eval_result: dict, iteration: int) -> str:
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
            return base_prompt

        return (
            f"{base_prompt}\n\n"
            f"【第{iteration + 1}轮VLM评估反馈】\n"
            f"上一轮生成未通过评估，请在下一轮生成时优先修正以下问题，同时保持原始角色/场景设定不变：\n"
            + "\n".join(f"- {line}" for line in feedback_lines)
        )

    # ─── 文件管理（基于唯一ID） ───

    _IMAGE_EXTS = ("png", "jpg", "jpeg", "webp", "bmp")

    def _asset_base(self, sid: str) -> str:
        return self._output_dir(os.path.join('code/result/image', str(sid), 'Assets'), 'Assets')

    def _local_versions(self, sid: str, asset_type: str, asset_id: str) -> List[str]:
        """本次执行（或旧结果目录）中已生成的本地文件，按时间排序。"""
        adir = os.path.join(self._asset_base(sid), asset_type)
        if self.execution_root:
            patterns = [p for ext in self._IMAGE_EXTS for p in (f"{asset_id}.{ext}", f"{asset_id}_v*.{ext}")]
        else:
            patterns = [f"{asset_id}*.{ext}" for ext in self._IMAGE_EXTS]
        return self._local_files(adir, patterns)

    def _list_versions(self, sid: str, asset_type: str, asset_id: str) -> List[str]:
        """某个素材的全部版本：DB 视图中的历史版本 + 本次执行的新文件
        文件命名: {asset_id}.png, {asset_id}_v2.png, {asset_id}_v3.png, ...
        """
        return self._merge_history(asset_type, asset_id, self._local_versions(sid, asset_type, asset_id))

    @staticmethod
    def _existing_selected(artifact: Dict, container: str) -> Dict[str, str]:
        """已存产物中的选中项（资产 ID → 路径）。

        作为 payload 底稿，避免未参与本轮生成的条目被 `versions[-1]` 覆盖（WF-03）。
        """
        selected: Dict[str, str] = {}
        items = artifact.get(container) if isinstance(artifact, dict) else None
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            value = str(item.get("selected") or "").strip()
            if value:
                # 保留原始键类型：_build_payload 用资产表自身的 key 取值，不能替它做 str 归一
                selected[item["id"]] = value
        return selected

    @staticmethod
    def _existing_evaluations(artifact: Dict, container: str) -> Dict[str, Any]:
        """已存产物里的 evaluation（白名单实现见 core.asset_quality）。"""
        return _existing_evaluations_shared(artifact, container)

    def _next_version_path(self, sid: str, asset_type: str, asset_id: str) -> str:
        """获取下一个版本的文件路径（只看本地目录，历史版本不占用本地文件名）"""
        adir = os.path.join(self._asset_base(sid), asset_type)
        os.makedirs(adir, exist_ok=True)

        existing = self._local_versions(sid, asset_type, asset_id)
        if not existing:
            return os.path.join(adir, f"{asset_id}.png")

        max_v = 1
        for fp in existing:
            bn = os.path.splitext(os.path.basename(fp))[0]
            m = re.search(r'_v(\d+)$', bn)
            if m:
                max_v = max(max_v, int(m.group(1)))

        return os.path.join(adir, f"{asset_id}_v{max_v + 1}.png")

    def _build_asset_info(self, sid: str, asset_type: str,
                          asset_id: str, name: str, desc: str,
                          selected_path: str = "", species: str = "",
                          asset_kind: str = "", description_owner: str = "model",
                          h3_description: str = "", voice_description: str = "") -> dict:
        """构建单个素材的信息（含所有历史版本）"""
        versions = self._list_versions(sid, asset_type, asset_id)
        if not selected_path and versions:
            selected_path = versions[-1]
        status = asset_status(versions, selected_path, stage_completed=True)
        item = {
            "id": asset_id,
            "name": name,
            "description": desc,
            "description_owner": script_revision.resolve_description_owner(
                {"description_owner": description_owner}
            ),
            "selected": selected_path,
            "versions": versions,
            "status": status,
            "asset_kind": asset_kind_for(asset_kind or species, container=asset_type),
            **({"species": species} if str(species or "").strip() else {}),
        }
        if str(h3_description or "").strip():
            item["h3_description"] = str(h3_description).strip()
        if str(voice_description or "").strip():
            item["voice_description"] = str(voice_description).strip()
        return item

    @staticmethod
    def _collect_rewrite_results(artifact: dict) -> dict:
        rewrite_results = {"characters": {}, "settings": {}}
        if not isinstance(artifact, dict):
            return rewrite_results
        for key in ("characters", "settings"):
            for item in artifact.get(key, []) if isinstance(artifact.get(key), list) else []:
                if isinstance(item, dict) and item.get("id") and item.get("rewrite_result"):
                    rewrite_results[key][item["id"]] = item["rewrite_result"]
        return rewrite_results

    # ─── 图片生成 ───

    def _generate_image_with_doctor(self, img_client, *, prompt: str, model: str,
                                    llm_model: str, context: dict, **kwargs) -> tuple:
        """Generate once; if prompt-related failure is diagnosed, rewrite and retry once."""
        try:
            paths = img_client.generate_image(prompt=prompt, model=model, **kwargs)
            if not paths:
                raise RuntimeError("Image generation returned no output")
            return paths, prompt, None
        except Exception as exc:
            from .doctor_agent import DoctorAgent

            doctor = DoctorAgent(llm_model=llm_model)
            rewrite, diagnosis, rewrite_result = doctor.maybe_rewrite_prompt(
                stage="character_design",
                model=model,
                prompt=prompt,
                error=str(exc),
                context=context,
            )
            if not rewrite:
                logger.info("Doctor skipped character prompt rewrite: %s", diagnosis.get("reason"))
                raise

            logger.info("Doctor rewrote character prompt: reason_type=%s reason=%s",
                        diagnosis.get("reason_type"), diagnosis.get("reason"))
            paths = img_client.generate_image(prompt=rewrite, model=model, **kwargs)
            if not paths:
                raise RuntimeError("Image generation returned no output after doctor rewrite")
            return paths, rewrite, rewrite_result

    def _build_preview(self, sid: str, chars_desc: dict, sets_desc: dict,
                       selected_map: Optional[Dict[str, Dict[str, str]]] = None) -> dict:
        """构建素材预览列表（含当前状态）用于前端实时显示。

        选中来源与 `_build_payload` 保持一致：先取已存产物里的选中，缺失再回退最新版本；
        不能两处各用一套口径（否则同一次执行内“预览选中 ≠ 最终选中”）。
        """
        selected_map = selected_map or {}
        preview = {"characters": [], "settings": []}
        for asset_id, info in chars_desc.items():
            existing = self._list_versions(sid, 'characters', asset_id)
            preview["characters"].append({
                "id": asset_id,
                "name": info.get("name", ""),
                "description": info.get("description", ""),
                "description_owner": script_revision.resolve_description_owner(info),
                "selected": (selected_map.get("characters") or {}).get(asset_id)
                            or (existing[-1] if existing else ""),
                "versions": existing,
                "status": asset_status(existing),
                "asset_kind": item_asset_kind(info, "characters"),
                **({"h3_description": str(info.get("h3_description") or "").strip()}
                   if str(info.get("h3_description") or "").strip() else {}),
                **({"voice_description": str(info.get("voice_description") or "").strip()}
                   if str(info.get("voice_description") or "").strip() else {}),
            })
        for asset_id, info in sets_desc.items():
            existing = self._list_versions(sid, 'settings', asset_id)
            name = info.get("name", "") if isinstance(info, dict) else ""
            desc = info.get("description", "") if isinstance(info, dict) else str(info)
            preview["settings"].append({
                "id": asset_id,
                "name": name,
                "description": desc,
                "description_owner": script_revision.resolve_description_owner(info if isinstance(info, dict) else {}),
                "selected": (selected_map.get("settings") or {}).get(asset_id)
                            or (existing[-1] if existing else ""),
                "versions": existing,
                "status": asset_status(existing),
                "asset_kind": item_asset_kind(info, "settings"),
            })
        return preview

    @staticmethod
    def _extract_json_object(raw: str) -> Optional[dict]:
        text = str(raw or "").strip()
        if not text:
            return None
        try:
            value = json.loads(text)
            return value if isinstance(value, dict) else None
        except (TypeError, ValueError):
            pass
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            return None
        try:
            value = json.loads(match.group())
            return value if isinstance(value, dict) else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _merge_existing_character_sheets(existing_artifact: dict, chars_desc: dict) -> None:
        """把已保存的 H3 角色卡补回本轮描述，避免重跑丢失。"""
        existing = {}
        for item in (existing_artifact or {}).get("characters") or []:
            if isinstance(item, dict) and str(item.get("name") or "").strip():
                existing[str(item["name"]).strip()] = item
        for info in (chars_desc or {}).values():
            if not isinstance(info, dict):
                continue
            old = existing.get(str(info.get("name") or "").strip())
            if not old:
                continue
            if (
                str(info.get("description") or "").strip()
                and str(old.get("description") or "").strip()
                and str(info.get("description") or "").strip()
                != str(old.get("description") or "").strip()
            ):
                continue
            for key in ("h3_description", "voice_description"):
                if not str(info.get(key) or "").strip() and str(old.get(key) or "").strip():
                    info[key] = str(old[key]).strip()

    async def _generate_character_sheets(self, chars_desc: dict, llm_model: str) -> dict:
        """生成全片复用的 H3 角色外观/音色卡；失败时返回空，不阻塞生图。"""
        if not str(llm_model or "").strip() or not chars_desc:
            return {}
        payload = []
        for asset_id, info in chars_desc.items():
            if not isinstance(info, dict):
                continue
            has_h3 = bool(str(info.get("h3_description") or "").strip())
            has_voice = bool(str(info.get("voice_description") or "").strip())
            kind = asset_kind_for(
                info.get("asset_kind") or info.get("species"), container="characters"
            )
            # 已有完整角色卡不重复生成；Logo 没有音色，有外观即可跳过。
            if has_h3 and (has_voice or kind == "logo"):
                continue
            payload.append({
                "name": str(info.get("name") or "").strip(),
                "description": str(info.get("description") or "").strip(),
                "species": str(info.get("species") or "").strip(),
                "asset_kind": str(info.get("asset_kind") or "").strip(),
                "id": str(asset_id),
            })
        if not payload:
            return {}
        try:
            from models.llm_client import LLM
            template = load_prompt("character", "h3_sheet", "zh")
            prompt = template.format(characters_json=json.dumps(payload, ensure_ascii=False))
            raw = await asyncio.to_thread(
                LLM().query, prompt, model=llm_model, safe_content=False,
            )
            parsed = self._extract_json_object(raw)
            return parsed if isinstance(parsed, dict) else {}
        except Exception as exc:  # noqa: BLE001 - 角色卡是增强项，不阻塞主流程
            logger.warning("角色 H3 一致性描述生成失败，回退原始描述: %s", exc)
            return {}

    @staticmethod
    def _apply_character_sheets(chars_desc: dict, sheet_payload: dict) -> None:
        rows = (sheet_payload or {}).get("characters") if isinstance(sheet_payload, dict) else None
        if not isinstance(rows, list):
            return
        by_name = {
            str(row.get("name") or "").strip(): row
            for row in rows
            if isinstance(row, dict) and str(row.get("name") or "").strip()
        }
        for info in (chars_desc or {}).values():
            if not isinstance(info, dict):
                continue
            row = by_name.get(str(info.get("name") or "").strip())
            if not row:
                continue
            for key in ("h3_description", "voice_description"):
                value = str(row.get(key) or "").strip()
                if value and not str(info.get(key) or "").strip():
                    info[key] = value

    def _generate_one(self, img_client, asset_id: str, name: str, desc: str,
                      asset_type: str, style: str, species: str, asset_kind: str,
                      t2i_model: str, vlm_model: str, sid: str,
                      llm_model: str = "", max_iterations: int = 3,
                      vlm_eval_enabled: Optional[bool] = None) -> tuple:
        """生成单个素材图并返回 (asset_id, path_or_None, eval_result)

        评估-生成循环：如果 VLM 评估发现问题，最多重新生成 max_iterations 次；
        评分关闭时首次成功生成后直接采纳，不调用 VLM。
        """
        if vlm_eval_enabled is None:
            from config import settings

            vlm_eval_enabled = bool(settings.IMAGE_QUALITY_VLM_EVAL_ENABLED)
        else:
            vlm_eval_enabled = bool(vlm_eval_enabled)
        iteration_limit = max_iterations if vlm_eval_enabled else 1
        self._check_cancel()

        # 初始提示词
        style_prompt = self._get_style_prompt(style)
        if asset_type == 'characters':
            base_prompt = self._char_prompt(name, desc, style_prompt, species, asset_kind)
        else:
            base_prompt = self._setting_prompt(name, desc, style_prompt, asset_kind)

        video_ratio = GENERATION_IMAGE_RATIO
        resolution = GENERATION_IMAGE_RESOLUTION
        current_prompt = base_prompt
        last_error = None

        for iteration in range(iteration_limit):
            self._check_cancel()

            save_path = self._next_version_path(sid, asset_type, asset_id)
            save_dir = os.path.dirname(save_path)

            try:
                paths, current_prompt, rewrite_result = self._generate_image_with_doctor(
                    img_client,
                    prompt=current_prompt, model=t2i_model,
                    llm_model=llm_model,
                    context={
                        "asset_id": asset_id,
                        "asset_name": name,
                        "asset_type": asset_type,
                        "description": desc,
                    },
                    session_id=str(sid), save_dir=save_dir, video_ratio=video_ratio, resolution=resolution,
                )

                gen = paths[0]
                if gen != save_path:
                    if os.path.exists(save_path):
                        os.remove(save_path)
                    os.rename(gen, save_path)

                if not vlm_eval_enabled:
                    return asset_id, save_path, {"evaluated": False, "eval_status": "disabled"}, rewrite_result

                # VLM 评估
                eval_result = self._evaluate_with_vlm(
                    save_path, desc, asset_type, vlm_model, species=species, asset_kind=asset_kind,
                )

                # 评估服务不可用（调用失败/输出不可解析）：保留本次图片并停止重试，
                # 不把评估故障变成额外的生图费用（WF-11）。
                if eval_result.get("evaluated") is False:
                    logger.warning(
                        f"[{asset_type}] {name} 评估不可用（{eval_result.get('eval_status')}），"
                        "保留本次图片并停止重试"
                    )
                    return asset_id, save_path, eval_result, rewrite_result

                score = eval_result.get('score', 0)
                issues = eval_result.get('issues', [])
                suggestion = eval_result.get('suggestion', '')
                hard_failures = eval_result.get('hard_failures') or []
                if 'is_acceptable' in eval_result:
                    is_acceptable = bool(eval_result.get('is_acceptable')) and not hard_failures
                else:
                    is_acceptable = not hard_failures and score >= 7

                if is_acceptable:
                    logger.info(f"[{asset_type}] {name} ✓ VLM评估通过 - 评分: {score}/10")
                else:
                    logger.warning(f"[{asset_type}] {name} ✗ VLM评估不通过 - 评分: {score}/10")
                    logger.warning(f"[{asset_type}] 问题: {issues}")
                    if hard_failures:
                        logger.warning(f"[{asset_type}] 硬性失败项: {hard_failures}")
                    if suggestion:
                        logger.warning(f"[{asset_type}] 建议: {suggestion}")

                # 检查是否需要重新生成
                if is_acceptable:
                    # 评估通过，返回结果
                    return asset_id, save_path, eval_result, rewrite_result
                else:
                    # 评估不通过，记录问题并继续循环
                    current_prompt = self._apply_eval_feedback_to_prompt(base_prompt, eval_result, iteration)
                    logger.info(f"[{asset_type}] {name} 下一轮将使用VLM反馈优化提示词")
                    # 报告进度
                    self._report_progress("角色设计", f"重新生成中 ({iteration + 2}/{max_iterations}): {name}", 0)

            except Exception as e:
                last_error = e
                logger.error(f"Asset gen failed for {asset_type} {name}({asset_id}): {e}")
                from models.custom_common import classify_model_unavailable

                if classify_model_unavailable(e):
                    # 模型级错误（鉴权/地址不可达等）：重试无意义，立即终止该条目的生成循环
                    logger.warning(f"Asset {asset_id}: model unavailable, skip remaining retries")
                    break

        # 达到最大迭代次数，尝试使用 VLM 选择最佳图片
        logger.warning(f"[{asset_type}] {name} reached max iterations ({max_iterations}), trying VLM selection")

        # 收集本次生成过的本地版本（历史版本未物化，不参与 VLM 挑选）
        all_versions = [path for path in self._local_versions(sid, asset_type, asset_id) if os.path.isfile(path)]
        if vlm_eval_enabled and len(all_versions) > 1:
            # 有多个版本，调用 VLM 选择最好的
            best_path, best_eval = self._select_best_with_vlm(
                all_versions, name, desc, asset_type, species, vlm_model
            )
            if best_path:
                logger.info(f"[{asset_type}] {name} VLM selected best version: {best_path}")
                return asset_id, best_path, best_eval, best_eval.get("rewrite_result") if isinstance(best_eval, dict) else None

        # 没有多个版本或 VLM 选择失败，返回最后一次结果
        # 失败标记：模型级错误（鉴权/模型不存在/连接失败等）→ error_type=model_unavailable，供前端弹窗与排障
        failure_marker = None
        if last_error is not None:
            from models.custom_common import classify_model_unavailable

            if classify_model_unavailable(last_error):
                failure_marker = {"error_type": "model_unavailable", "error": str(last_error)[:300]}
            else:
                failure_marker = {"error": str(last_error)[:300]}
        return (
            asset_id,
            save_path if os.path.exists(save_path) else None,
            eval_result if 'eval_result' in locals() else failure_marker,
            rewrite_result if 'rewrite_result' in locals() else None,
        )

    @classmethod
    def _eval_prompt_for(cls, description: str, asset_type: str,
                         species: str = "", asset_kind: str = "") -> str:
        """评估模板选路：人物用人体四视图标准；非人物/建筑用通用资产标准。"""
        kind = asset_kind_for(asset_kind or species, container=asset_type)
        if (asset_type == "characters" and kind != ASSET_KIND_HUMAN) or (
                asset_type != "characters" and kind == ASSET_KIND_BUILDING):
            return load_prompt('character', 'eval_asset', 'zh').format(
                kind_label=asset_kind_label(kind), kind_focus=asset_kind_focus(kind),
                view_requirement=asset_view_requirement(kind),
                view_failure=asset_eval_view_rule(kind),
                character_description=description,
            )
        if asset_type == 'characters':
            return load_prompt('character', 'eval_character', 'zh').format(
                character_description=description
            )
        return load_prompt('setting', 'eval_setting', 'zh').format(
            setting_description=description
        )

    def _evaluate_with_vlm(self, image_path: str, description: str, asset_type: str,
                           vlm_model: str = "qwen3.5-plus", species: str = "",
                           asset_kind: str = "") -> dict:
        """使用 VLM 评估生成的图片"""
        try:
            from models.vlm_client import VLM
            vlm = VLM()

            eval_prompt = self._eval_prompt_for(
                description, asset_type, species=species, asset_kind=asset_kind,
            )

            result = vlm.query(
                prompt=eval_prompt,
                image_paths=[image_path],
                model=vlm_model
            )

            # 解析结果
            if result and isinstance(result, list):
                result_text = result[0] if result else ""
            elif isinstance(result, str):
                result_text = result
            else:
                result_text = str(result)

            # 尝试提取 JSON
            import json
            try:
                # 找到 JSON 部分
                import re
                json_match = re.search(r'\{[^{}]*\}', result_text, re.DOTALL)
                if json_match:
                    eval_result = json.loads(json_match.group())
                    # 三态靠字段表达：能解析即为已评估；失败分支显式 evaluated=False
                    eval_result.setdefault("evaluated", True)
                    eval_result.setdefault("eval_status", "ok")
                    return eval_result
            except Exception:
                pass

            return {
                "evaluated": False,
                "eval_status": "parse_failed",
                "issues": ["评估解析失败"],
                "is_acceptable": False,
            }

        except Exception as e:
            logger.warning(f"VLM evaluation failed: {e}")
            return {
                "evaluated": False,
                "eval_status": "unavailable",
                "issues": [str(e)],
                "is_acceptable": False,
            }

    def _select_best_with_vlm(self, image_paths: List[str], name: str, description: str,
                               asset_type: str, species: str = "", vlm_model: str = "qwen3.5-plus") -> tuple:
        """使用 VLM 从多个版本中选择最好的一张"""

        from models.vlm_client import VLM

        if not image_paths:
            return None, None

        try:
            vlm = VLM()

            # 选择评估提示词
            if asset_type == 'characters':
                select_prompt = load_prompt('character', 'eval_select_best', 'zh').format(
                    num_images=len(image_paths),
                    num_images_minus_1=len(image_paths) - 1,
                    character_name=name,
                    character_description=description,
                    species=species,
                    images_list="\n".join([f"图片{i}: {p}" for i, p in enumerate(image_paths)])
                )
            else:
                select_prompt = load_prompt('setting', 'eval_select_best', 'zh').format(
                    num_images=len(image_paths),
                    num_images_minus_1=len(image_paths) - 1,
                    setting_name=name,
                    setting_description=description,
                    images_list="\n".join([f"图片{i}: {p}" for i, p in enumerate(image_paths)])
                )

            result = vlm.query(select_prompt, image_paths=image_paths, model=vlm_model)
            logger.info(f"[{asset_type}] {name} VLM selection result: {result}")

            # 解析 JSON 结果
            if result and isinstance(result, list):
                result_text = result[0] if result else ""
            elif isinstance(result, str):
                result_text = result
            else:
                result_text = str(result)

            logger.info(f"[{asset_type}] {name} VLM selection raw response: {result_text[:500]}")

            # 解析 JSON，提取 best_index
            best_index = 0
            try:
                # 找到 JSON 开始和结束
                json_start = result_text.find('{')
                json_end = result_text.rfind('}') + 1
                if json_start >= 0 and json_end > json_start:
                    json_str = result_text[json_start:json_end]
                    selection_result = json.loads(json_str)
                    best_index = selection_result.get('best_index', 0)
                    logger.info(f"[{asset_type}] {name} Parsed best_index: {best_index}")
            except Exception as e:
                logger.warning(f"[{asset_type}] {name} JSON parse failed: {e}, using last image")
                best_index = len(image_paths) - 1

            # 如果找到了 best_index，选择对应的图片
            if best_index is not None and 0 <= best_index < len(image_paths):
                best_path = image_paths[best_index]
                # 相对选优只说明“这几张里相对最好”，不代表达到质量门槛（WF-11）：
                # 不伪造绝对分数，也不把选优当成评估通过。
                best_eval = {
                    "evaluated": False,
                    "eval_status": "selection_only",
                    "selection": {
                        "source": "vlm_best",
                        "index": best_index,
                        "candidates": len(image_paths),
                    },
                    "issues": [],
                    "reason": f"VLM selected image {best_index + 1} of {len(image_paths)}",
                }
                logger.info(f"[{asset_type}] {name} Selected image: {best_path}")
                return best_path, best_eval
            else:
                logger.warning(f"[{asset_type}] {name} Invalid best_index: {best_index}, available images: {len(image_paths)}")

        except Exception as e:
            logger.warning(f"VLM selection failed: {e}")

        return None, None

    # ─── 从剧本JSON读取角色/场景数据 ───

    def _read_script_data(self, input_data: Dict) -> dict:
        """从编排器注入的 script_generation artifact 提取角色和场景数据。"""
        script_gen = self._session_artifact(input_data, "script_generation")
        chars = {}
        for c in script_gen.get("characters", []):
            # 与种子化同源：产物缺 character_id 时按名称派生主键，
            # 否则整段条目被当作空数据、阶段 2 直接报「未读取到角色或场景」。
            cid = script_revision.item_id(c, "character_id", "char")
            if cid:
                chars[cid] = {
                    "name": c.get("name", ""),
                    "description": c.get("description", ""),
                    "species": c.get("species", ""),
                    "asset_kind": c.get("asset_kind", ""),
                    "description_owner": script_revision.resolve_description_owner(c),
                    "h3_description": c.get("h3_description", ""),
                    "voice_description": c.get("voice_description", ""),
                }

        sets = {}
        for s in script_gen.get("settings", []):
            sid_val = script_revision.item_id(s, "setting_id", "set")
            if sid_val:
                sets[sid_val] = {
                    "name": s.get("name", ""),
                    "description": s.get("description", ""),
                    "asset_kind": s.get("asset_kind", ""),
                    "description_owner": script_revision.resolve_description_owner(s),
                }

        return {"characters": chars, "settings": sets}

    # ─── 核心流程 ───

    async def process(self, input_data: Any, intervention: Optional[Dict] = None) -> Dict:
        from config import settings
        from models.image_client import ImageClient

        sid = input_data["session_id"]
        style = input_data.get("style", "anime")
        t2i_model = self._require_input(input_data, "image_t2i_model")
        vlm_eval_enabled = bool(settings.IMAGE_QUALITY_VLM_EVAL_ENABLED)
        vlm_model = self._require_input(input_data, "vlm_model") if vlm_eval_enabled else (input_data.get("vlm_model") or "")
        llm_model = input_data.get("llm_model") or self._session_meta(input_data).get("llm_model") or ""
        # 根据 enable_concurrency 决定并发数
        enable_concurrency = input_data.get("enable_concurrency", True)
        logger.info(f"[CharacterAgent] enable_concurrency={enable_concurrency}")
        from models.config_model import get_max_concurrency
        max_concurrency = get_max_concurrency(t2i_model, enable_concurrency)
        logger.info(f"[CharacterAgent] 使用并发数={max_concurrency}")
        concurrency = max_concurrency

        img_client = ImageClient(
            dashscope_api_key=settings.DASHSCOPE_API_KEY,
            dashscope_base_url=settings.DASHSCOPE_BASE_URL,
            gpt_api_key=settings.OPENAI_API_KEY,
            gpt_base_url=settings.OPENAI_BASE_URL,
            proxy=settings.provider_proxy("openai"),
            ark_api_key=settings.ARK_API_KEY,
            ark_base_url=settings.ARK_BASE_URL,
        )
        existing_cd = self._session_artifact(input_data, "character_design") or {}
        rewrite_results = self._collect_rewrite_results(existing_cd)

        # ═══════════ 介入: 重新生成指定素材 ═══════════
        if intervention:
            regen_chars = intervention.get("regenerate_characters", [])   # list of asset_id
            regen_sets = intervention.get("regenerate_settings", [])      # list of asset_id
            select_chars = intervention.get("select_characters", {})      # {asset_id: path}
            select_sets = intervention.get("select_settings", {})         # {asset_id: path}
            update_descriptions = intervention.get("update_descriptions", {})  # {characters: {}, settings: {}}
            # 已存选中作为底稿：本次介入未改动的条目保持原选择（WF-03）
            selected_map = {
                "characters": {**self._existing_selected(existing_cd, "characters"), **(select_chars or {})},
                "settings": {**self._existing_selected(existing_cd, "settings"), **(select_sets or {})},
            }
            # 本轮评估结果（Q9）：按容器收集，由 _build_payload 收敛为白名单后落库
            evaluations: Dict[str, Dict[str, Any]] = {"characters": {}, "settings": {}}
            # 已存评估作为底稿：本轮未参与生成的条目保留历史状态
            existing_evaluations = {
                "characters": self._existing_evaluations(existing_cd, "characters"),
                "settings": self._existing_evaluations(existing_cd, "settings"),
            }

            # 优先从 input_data (artifacts) 中恢复当前状态，确保之前在界面上做的修改能保留
            chars_desc = {}
            sets_desc = {}
            
            # input_data.get("characters") 在正常流程中是 list，需转换为 dict 以便后续 .items() 使用
            input_chars = input_data.get("characters", [])
            if isinstance(input_chars, list):
                for c in input_chars:
                    if isinstance(c, dict) and "id" in c:
                        chars_desc[c["id"]] = {
                            "name": c.get("name", ""),
                            "description": c.get("description", ""),
                            "species": c.get("species", ""),
                            "asset_kind": c.get("asset_kind", ""),
                            "description_owner": script_revision.resolve_description_owner(c),
                            "h3_description": c.get("h3_description", ""),
                            "voice_description": c.get("voice_description", ""),
                        }
            elif isinstance(input_chars, dict):
                chars_desc = input_chars

            input_sets = input_data.get("settings", [])
            if isinstance(input_sets, list):
                for s in input_sets:
                    if isinstance(s, dict) and "id" in s:
                        sets_desc[s["id"]] = {
                            "name": s.get("name", ""),
                            "description": s.get("description", ""),
                            "asset_kind": s.get("asset_kind", ""),
                            "description_owner": script_revision.resolve_description_owner(s),
                        }
            elif isinstance(input_sets, dict):
                sets_desc = input_sets

            # 如果 input_data 为空（比如后端重启后的第一次介入），再读原始文件
            if not chars_desc and not sets_desc:
                script_data = self._read_script_data(input_data)
                chars_desc = script_data["characters"]
                sets_desc = script_data["settings"]

            # 处理描述更新
            if update_descriptions:
                updated_chars = update_descriptions.get("characters", {})
                updated_sets = update_descriptions.get("settings", {})

                # 更新角色描述 (支持两种格式：字符串或字典)
                for asset_id, info in updated_chars.items():
                    if asset_id in chars_desc:
                        if isinstance(info, dict):
                            if "name" in info:
                                chars_desc[asset_id]["name"] = info["name"]
                            if "description" in info:
                                if info["description"] != chars_desc[asset_id].get("description"):
                                    chars_desc[asset_id].pop("h3_description", None)
                                    chars_desc[asset_id].pop("voice_description", None)
                                chars_desc[asset_id]["description"] = info["description"]
                                chars_desc[asset_id]["description_owner"] = "user"
                            if "species" in info:
                                chars_desc[asset_id]["species"] = info["species"]
                            if "asset_kind" in info:
                                chars_desc[asset_id]["asset_kind"] = info["asset_kind"]
                        else:
                            # 简单字符串格式：直接更新 description
                            if str(info) != chars_desc[asset_id].get("description"):
                                chars_desc[asset_id].pop("h3_description", None)
                                chars_desc[asset_id].pop("voice_description", None)
                            chars_desc[asset_id]["description"] = str(info)
                            chars_desc[asset_id]["description_owner"] = "user"

                # 更新场景描述 (支持两种格式：字符串或字典)
                for asset_id, info in updated_sets.items():
                    if asset_id in sets_desc:
                        if isinstance(info, dict):
                            if "name" in info:
                                sets_desc[asset_id]["name"] = info["name"]
                            if "description" in info:
                                sets_desc[asset_id]["description"] = info["description"]
                                sets_desc[asset_id]["description_owner"] = "user"
                        else:
                            # 简单字符串格式：直接更新 description
                            sets_desc[asset_id]["description"] = str(info)
                            sets_desc[asset_id]["description_owner"] = "user"

                logger.info(f"[CharacterAgent] Updated descriptions for session {sid}")

            if regen_chars or regen_sets:
                self._report_progress("角色设计", "重新生成中...", 10)
                tasks = []
                for asset_id in regen_chars:
                    info = chars_desc.get(asset_id, {})
                    tasks.append(("characters", asset_id, info.get("name", ""), info.get("description", ""),
                                  info.get("species", ""), item_asset_kind(info, "characters")))
                for asset_id in regen_sets:
                    info = sets_desc.get(asset_id, {})
                    tasks.append(("settings", asset_id, info.get("name", ""), info.get("description", ""),
                                  "", item_asset_kind(info, "settings")))

                def regen_run():
                    total = len(tasks)
                    done = 0
                    with ThreadPoolExecutor(max_workers=concurrency) as executor:
                        futs = {}
                        for atype, aid, name, desc, species, kind in tasks:
                            existing_versions = self._list_versions(sid, atype, aid)
                            self._report_progress("角色设计", f"正在生成: {name}", 10, data={
                                "asset_complete": {
                                    "type": atype,
                                    "id": aid,
                                    "status": "running",
                                    "versions": existing_versions,
                                }
                            })
                            fut = executor.submit(contextvars.copy_context().run, 
                                self._generate_one, img_client,
                                aid, name, desc, atype, style, species, kind, t2i_model, vlm_model, sid, llm_model,
                                vlm_eval_enabled=vlm_eval_enabled,
                            )
                            futs[fut] = (atype, aid, name)
                        for fut in as_completed(futs):
                            atype, aid, fname = futs[fut]
                            _, result_path, eval_result, rewrite_result = fut.result()
                            done += 1
                            pct = 10 + int(85 * done / max(total, 1))
                            if rewrite_result:
                                rewrite_results[atype][aid] = rewrite_result
                            if isinstance(eval_result, dict):
                                evaluations[atype][aid] = eval_result
                            if result_path:
                                versions = self._list_versions(sid, atype, aid)
                                selected_map[atype][aid] = result_path
                                # 事件与产物同口径：原始 eval_result 不直接进入事件/工作层
                                evaluation_view = self._evaluation_payload(eval_result)
                                asset_complete = {
                                    "type": atype, "id": aid, "status": "done",
                                    "selected": result_path, "versions": versions,
                                }
                                if evaluation_view:
                                    asset_complete["evaluation"] = evaluation_view
                                if rewrite_result:
                                    asset_complete["rewrite_result"] = rewrite_result
                                self._report_progress("角色设计", f"完成: {fname}", pct, data={
                                    "asset_complete": asset_complete
                                })
                            else:
                                asset_complete = {
                                    "type": atype, "id": aid, "status": "failed",
                                    "selected": "", "versions": [],
                                }
                                if isinstance(eval_result, dict):
                                    if eval_result.get("error_type"):
                                        asset_complete["error_type"] = eval_result["error_type"]
                                    if eval_result.get("error"):
                                        asset_complete["error"] = eval_result["error"]
                                if rewrite_result:
                                    asset_complete["rewrite_result"] = rewrite_result
                                self._report_progress("角色设计", f"失败: {fname}", pct, data={
                                    "asset_complete": asset_complete
                                })

                await asyncio.to_thread(regen_run)

            if update_descriptions:
                self._apply_character_sheets(
                    chars_desc,
                    await self._generate_character_sheets(chars_desc, llm_model),
                )

            self._report_progress("角色设计", "完成", 100)
            return self._build_payload(
                sid, chars_desc, sets_desc,
                selected_chars=selected_map["characters"], selected_sets=selected_map["settings"],
                rewrite_results=rewrite_results, evaluations=evaluations,
                existing_evaluations=existing_evaluations,
            )

        # ═══════════ 正常流程: 全量首次生成 ═══════════
        self._report_progress("角色设计", "读取剧本数据...", 5)

        # 优先从 input_data 获取素材定义，如果没有再从原始剧本文件读取
        chars_desc, sets_desc = {}, {}
        if input_data and isinstance(input_data, dict):
            if "characters" in input_data:
                chars_desc = input_data["characters"]
            if "settings" in input_data:
                sets_desc = input_data["settings"]
        
        if not chars_desc and not sets_desc:
            script_data = self._read_script_data(input_data)
            chars_desc = script_data["characters"]
            sets_desc = script_data["settings"]

        if not chars_desc and not sets_desc:
            raise Exception("未能从剧本中读取到角色或场景描述数据")

        # 已存选中作为底稿：未参与本轮生成的条目保持原选择（WF-03）
        selected_map = {
            "characters": self._existing_selected(existing_cd, "characters"),
            "settings": self._existing_selected(existing_cd, "settings"),
        }
        # 本轮评估结果（Q9）：按容器收集，由 _build_payload 收敛为白名单后落库
        evaluations: Dict[str, Dict[str, Any]] = {"characters": {}, "settings": {}}
        # 已存评估作为底稿：本轮未参与生成的条目保留历史状态
        existing_evaluations = {
            "characters": self._existing_evaluations(existing_cd, "characters"),
            "settings": self._existing_evaluations(existing_cd, "settings"),
        }

        # 已保存的 H3 角色卡先补回，避免重跑/单资产重生成时丢失全片一致性描述
        self._merge_existing_character_sheets(existing_cd, chars_desc)
        # 发送素材预览（含所有素材和当前状态）——与 payload 同一选中口径
        preview = self._build_preview(sid, chars_desc, sets_desc, selected_map)
        self._report_progress("角色设计", "加载素材列表", 8, data={"assets_preview": preview})

        # H3 角色卡与图片生成并发；失败只回退原始描述，不影响生图
        sheet_task = asyncio.create_task(
            self._generate_character_sheets(chars_desc, llm_model)
        )

        def run():
            all_tasks = []
            # 失败条目即使留有历史版本也要重跑（重新配置模型后的恢复路径）
            existing_artifact = existing_cd
            failed_ids = {
                str(item.get("id"))
                for key in ("characters", "settings")
                for item in (existing_artifact.get(key) or [])
                if isinstance(item, dict) and item.get("status") == "failed"
            }
            for asset_id, info in chars_desc.items():
                existing = self._list_versions(sid, 'characters', asset_id)
                if existing and str(asset_id) not in failed_ids:
                    continue
                all_tasks.append(("characters", asset_id, info.get("name", ""), info.get("description", ""),
                                  info.get("species", ""), item_asset_kind(info, "characters")))

            for asset_id, info in sets_desc.items():
                desc = info.get("description", "") if isinstance(info, dict) else info
                existing = self._list_versions(sid, 'settings', asset_id)
                if existing and str(asset_id) not in failed_ids:
                    continue
                all_tasks.append(("settings", asset_id, info.get("name", "") if isinstance(info, dict) else "", desc,
                                  "", item_asset_kind(info, "settings")))

            if not all_tasks:
                self._report_progress("角色设计", "所有素材已存在", 95)
                return

            total = len(all_tasks)
            done = 0

            with ThreadPoolExecutor(max_workers=concurrency) as executor:
                futs = {}
                for atype, aid, name, desc, species, kind in all_tasks:
                    existing_versions = self._list_versions(sid, atype, aid)
                    self._report_progress("角色设计", f"正在生成: {name}", 10, data={
                        "asset_complete": {
                            "type": atype,
                            "id": aid,
                            "status": "running",
                            "versions": existing_versions,
                        }
                    })
                    fut = executor.submit(contextvars.copy_context().run, 
                        self._generate_one, img_client,
                        aid, name, desc, atype, style, species, kind, t2i_model, vlm_model, sid, llm_model,
                        vlm_eval_enabled=vlm_eval_enabled,
                    )
                    futs[fut] = (atype, aid, name)

                for fut in as_completed(futs):
                    atype, aid, fname = futs[fut]
                    _, result_path, failure_info, rewrite_result = fut.result()
                    done += 1
                    pct = 10 + int(85 * done / max(total, 1))
                    if rewrite_result:
                        rewrite_results[atype][aid] = rewrite_result
                    if isinstance(failure_info, dict):
                        evaluations[atype][aid] = failure_info
                    if result_path:
                        versions = self._list_versions(sid, atype, aid)
                        selected_map[atype][aid] = result_path
                        # 事件与产物同口径：原始评估结果不直接进入事件/工作层
                        evaluation_view = self._evaluation_payload(failure_info)
                        asset_complete = {
                            "type": atype, "id": aid, "status": "done",
                            "selected": result_path, "versions": versions,
                        }
                        if evaluation_view:
                            asset_complete["evaluation"] = evaluation_view
                        if rewrite_result:
                            asset_complete["rewrite_result"] = rewrite_result
                        self._report_progress("角色设计", f"完成: {fname}", pct, data={
                            "asset_complete": asset_complete
                        })
                    else:
                        asset_complete = {
                            "type": atype, "id": aid, "status": "failed",
                            "selected": "", "versions": self._list_versions(sid, atype, aid),
                        }
                        if isinstance(failure_info, dict):
                            if failure_info.get("error_type"):
                                asset_complete["error_type"] = failure_info["error_type"]
                            if failure_info.get("error"):
                                asset_complete["error"] = failure_info["error"]
                        if rewrite_result:
                            asset_complete["rewrite_result"] = rewrite_result
                        self._report_progress("角色设计", f"失败: {fname}", pct, data={
                            "asset_complete": asset_complete
                        })

            self._report_progress("角色设计", "完成", 100)

        try:
            await asyncio.to_thread(run)
        finally:
            self._apply_character_sheets(chars_desc, await sheet_task)

        return self._build_payload(
            sid, chars_desc, sets_desc,
            selected_chars=selected_map["characters"], selected_sets=selected_map["settings"],
            rewrite_results=rewrite_results, evaluations=evaluations,
            existing_evaluations=existing_evaluations,
        )

    # 评估状态落库白名单（Q9）：只存状态与相对选择，不存 VLM 原文
    _EVALUATION_KEYS = EVALUATION_KEYS

    @classmethod
    def _evaluation_payload(cls, evaluation: Any) -> Optional[Dict[str, Any]]:
        """把评估结果收敛为可落库的最小集（实现见 core.asset_quality）。"""
        return evaluation_payload(evaluation)

    def _build_payload(self, sid: str, chars_desc: dict, sets_desc: dict,
                       selected_chars: dict = None, selected_sets: dict = None,
                       rewrite_results: dict = None, evaluations: dict = None,
                       existing_evaluations: dict = None) -> dict:
        """构建返回给前端的 payload。

        `evaluations` 是本轮评估（Q9），`existing_evaluations` 是已存底稿：
        本轮未参与生成的条目保留历史评估状态，不能被“本轮没有”抹掉。
        两者均只落白名单字段，不存 VLM 原文。
        """
        selected_chars = selected_chars or {}
        selected_sets = selected_sets or {}
        rewrite_results = rewrite_results or {"characters": {}, "settings": {}}
        evaluations = evaluations or {"characters": {}, "settings": {}}
        existing_evaluations = existing_evaluations or {"characters": {}, "settings": {}}

        def _evaluation_for(container: str, asset_id: str) -> Optional[Dict[str, Any]]:
            """本轮有可落库评估则用本轮的，否则回退已存；都没有则不写键。

            注意“本轮返回了字典”不等于“可落库”：生成失败时 3rd 返回值是
            `{"error_type", "error"}`，白名单收敛后为空，此时必须回退已存评估，
            否则“有图但无评估”（与空跑抹历史同一类问题）。
            """
            current = self._evaluation_payload(evaluations.get(container, {}).get(asset_id))
            if current is not None:
                return current
            return self._evaluation_payload(existing_evaluations.get(container, {}).get(asset_id))

        characters = []
        for asset_id, info in chars_desc.items():
            desc = info.get("description", "") if isinstance(info, dict) else info
            name = info.get("name", "") if isinstance(info, dict) else ""
            sel = selected_chars.get(asset_id, "")
            info = chars_desc.get(asset_id) or {}
            item = self._build_asset_info(
                sid, 'characters', asset_id, name, desc, sel,
                species=str(info.get("species") or ""), asset_kind=str(info.get("asset_kind") or ""),
                description_owner=script_revision.resolve_description_owner(info),
                h3_description=str(info.get("h3_description") or ""),
                voice_description=str(info.get("voice_description") or ""),
            )
            if rewrite_results.get("characters", {}).get(asset_id):
                item["rewrite_result"] = rewrite_results["characters"][asset_id]
            evaluation = _evaluation_for("characters", asset_id)
            if evaluation:
                item["evaluation"] = evaluation
            characters.append(item)

        settings_list = []
        for asset_id, info in sets_desc.items():
            desc = info.get("description", "") if isinstance(info, dict) else info
            name = info.get("name", "") if isinstance(info, dict) else ""
            sel = selected_sets.get(asset_id, "")
            info = sets_desc.get(asset_id) if isinstance(sets_desc.get(asset_id), dict) else {}
            item = self._build_asset_info(
                sid, 'settings', asset_id, name, desc, sel,
                asset_kind=str(info.get("asset_kind") or ""),
                description_owner=script_revision.resolve_description_owner(info),
            )
            if rewrite_results.get("settings", {}).get(asset_id):
                item["rewrite_result"] = rewrite_results["settings"][asset_id]
            evaluation = _evaluation_for("settings", asset_id)
            if evaluation:
                item["evaluation"] = evaluation
            settings_list.append(item)

        # 图片生成完成即为阶段完成，用户选择图片只是更新数据
        return {
            "payload": {
                "session_id": sid,
                "characters": characters,
                "settings": settings_list,
            },
            "stage_completed": True,
        }
