import base64
import os
import re
from html import escape
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, StreamingResponse

from api.schemas.pipelines import (
    ActionTransferPipelineRequest,
    DigitalHumanPipelineRequest,
    GenericPipelineRequest,
    StandardPipelineRequest,
)
from api.generation_defaults import (
    apply_pipeline_generation_defaults,
    validate_pipeline_generation_defaults,
)
from config import BASE_DIR
from core.identity import CurrentUser, get_current_user
from core.media_refs import canonicalize_media_value
from core.ownership import assert_owner
from db.repositories.commits import CommitConflict
from models.config_model import get_models_by_type, model_availability, model_type_capabilities
from pipelines.api_media import list_api_workflows
from pipelines.events import task_event_stream
from pipelines.runner import PIPELINE_REGISTRY, run_pipeline_task
from pipelines.storage import create_task, delete_task, list_tasks, load_task
from pipelines.utils import TEMPLATE_FIELD_DEFAULTS, template_custom_fields, template_media_spec

router = APIRouter(tags=["Pipelines"])


def _split_abilities(ability: Optional[str]) -> Optional[list[str]]:
    """将 ability 查询参数解析为能力列表（支持逗号分隔的多能力 AND 过滤）。

    单能力与旧行为完全等价；空值返回 None（不过滤）。
    """
    if not ability:
        return None
    items = [item.strip() for item in ability.split(",") if item.strip()]
    return items or None


# 用户可控媒体字段：首选名 + 管线实际接受的别名（openspec: user-input-path-guard）。
# 别名的 HTTP 可达性当前不存在（typed 请求模型忽略额外字段），此处仍保留纵深防御，
# 其判定在守卫单元矩阵中断言。
_PIPELINE_MEDIA_KEYS = (
    "image_path",
    "image_asset",
    "video_path",
    "video_asset",
    "character_image_path",
    "character_asset",
    "goods_image_path",
    "goods_asset",
)




def _validate_video_dispatch_params(params: dict, *, needs_video: bool) -> None:
    mode = str(params.get("video_dispatch_mode") or "manual").lower()
    if mode not in ("auto", "manual"):
        raise HTTPException(400, detail="video_dispatch_mode 必须是 auto 或 manual")
    if needs_video and mode == "manual" and not str(params.get("video_model") or "").strip():
        raise HTTPException(400, detail="手动模式必须选择视频模型")

def _guard_pipeline_media_params(params: dict, user: CurrentUser) -> None:
    """在创建任务/复制文件之前校验媒体入参；失败抛 ValueError（路由转 400）。"""
    for key in _PIPELINE_MEDIA_KEYS:
        value = params.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        # Persist canonical values (public_path / remote / users/<owner_key>/...).
        # The runner materializes them to local files again.
        params[key] = str(canonicalize_media_value(value, user))


TEMPLATE_DIR = os.path.join(str(BASE_DIR), "templates")
DEMO_IMAGE_PATH = os.path.join(TEMPLATE_DIR, "demo", "default_image.png")
TEMPLATE_SIZES = {
    "1080x1920": {"ratio": "9:16", "width": 1080, "height": 1920},
    "1080x1080": {"ratio": "1:1", "width": 1080, "height": 1080},
    "1920x1080": {"ratio": "16:9", "width": 1920, "height": 1080},
}
PLACEHOLDER_IMAGE_FALLBACK = (
    "data:image/svg+xml;utf8,"
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 1024 1024'>"
    "<defs><linearGradient id='g' x1='0' y1='0' x2='1' y2='1'>"
    "<stop stop-color='%2388b7ff'/><stop offset='1' stop-color='%23f8d58a'/>"
    "</linearGradient></defs>"
    "<rect width='1024' height='1024' fill='url(%23g)'/>"
    "<circle cx='760' cy='220' r='110' fill='%23ffffff' fill-opacity='.45'/>"
    "<path d='M90 820 360 520l170 170 130-150 270 280Z' fill='%23ffffff' fill-opacity='.55'/>"
    "</svg>"
)


def _demo_image_data_uri() -> str:
    if os.path.exists(DEMO_IMAGE_PATH):
        with open(DEMO_IMAGE_PATH, "rb") as f:
            encoded = base64.b64encode(f.read()).decode("ascii")
        return f"data:image/png;base64,{encoded}"
    return PLACEHOLDER_IMAGE_FALLBACK


def _template_label(filename: str) -> str:
    name = os.path.splitext(filename)[0]
    for prefix in ("image_", "static_", "video_", "asset_"):
        if name.startswith(prefix):
            name = name[len(prefix):]
            break
    return name.replace("_", " ").title()


def _template_path(size: str, filename: str) -> str:
    if size not in TEMPLATE_SIZES or "/" in filename or "\\" in filename or not filename.endswith(".html"):
        raise HTTPException(404, "Template not found")
    path = os.path.abspath(os.path.join(TEMPLATE_DIR, size, filename))
    root = os.path.abspath(os.path.join(TEMPLATE_DIR, size))
    if not path.startswith(root + os.sep) or not os.path.exists(path):
        raise HTTPException(404, "Template not found")
    return path


def _render_preview_html(raw: str) -> str:
    demo_image = _demo_image_data_uri()
    replacements = {
        **TEMPLATE_FIELD_DEFAULTS,
        "image": demo_image,
        "media": f'<img class="template-media" style="width:100%;height:100%;object-fit:cover;display:block;" src="{demo_image}" alt="">',
    }

    def repl(match: re.Match) -> str:
        token = match.group(1).strip()
        key = token.split(":", 1)[0].split("=", 1)[0].strip()
        if key in replacements:
            if key == "media":
                return replacements[key]
            return replacements[key]
        if "=" in token:
            return escape(token.split("=", 1)[1].strip())
        return ""

    return re.sub(r"\{\{\s*([^{}]+?)\s*\}\}", repl, raw)


def _start_task(
    background_tasks: BackgroundTasks, pipeline: str, params: dict, owner: str = ""
):
    if pipeline not in PIPELINE_REGISTRY:
        raise HTTPException(404, f"Pipeline not found: {pipeline}")
    metadata = create_task(pipeline=pipeline, input_params=params, owner=owner)
    background_tasks.add_task(run_pipeline_task, metadata["task_id"], pipeline, params)
    return {
        "task_id": metadata["task_id"],
        "pipeline": pipeline,
        "status": metadata["status"],
        "metadata_url": f"/api/tasks/{metadata['task_id']}",
        "output_dir": metadata["output_dir"],
    }


@router.get("/api/pipelines")
async def get_pipelines():
    return {
        "pipelines": [
            {
                "id": "standard",
                "aliases": ["quick_create"],
                "name": "Artistic Short Video",
                "description": "Split narration by periods, generate one image per segment, and assemble either an image-concat short video or dynamic image-to-video clips.",
            },
            {
                "id": "action_transfer",
                "name": "Action Transfer",
                "description": "Use an image, a reference video, and a prompt to call an API video-edit/action-transfer model.",
            },
            {
                "id": "digital_human",
                "name": "Digital Human",
                "description": "Generate a talking-head/product-promotion video with API reference-to-video models.",
            },
        ]
    }


@router.get("/api/pipelines/api-workflows")
async def get_api_workflows(
    media_type: Optional[str] = Query(None, pattern="^(image|video)$"),
    ability: Optional[str] = Query(None),
    verified_only: bool = False,
):
    required = _split_abilities(ability)
    return {
        "workflows": list_api_workflows(
            media_type=media_type,
            required_adapter_abilities=required,
            verified_only=verified_only,
        )
    }


@router.get("/api/models")
async def get_api_models(
    response: Response,
    media_type: Optional[str] = Query(None, pattern="^(image|video)$"),
    model_type: Optional[str] = Query(None, pattern="^(llm|vlm|t2i|i2i|video)$"),
    ability: Optional[str] = Query(None),
    verified_only: bool = False,
):
    # 模型列表随配置变更实时变化，禁止任何层缓存（浏览器/代理）
    response.headers["Cache-Control"] = "no-store"
    if model_type:
        models = []
        for model in get_models_by_type(model_type):
            # 仅返回当前环境可用的模型：未注册/供应商缺失或不完整/缺 Key（如已注释的内置供应商）
            # 的模型不出现在可选列表；恢复注释或补齐凭据后自动回归。
            if not model_availability(model["id"]).get("available"):
                continue
            capabilities = model_type_capabilities(model_type, model)
            models.append({
                "id": model["id"],
                "label": model.get("name") or model["id"],
                "provider": model.get("provider"),
                "provider_label": model.get("provider_label") or model.get("provider"),
                "family": model.get("family"),
                "model_type": model_type,
                "type": model.get("type", []),
                "concurrency": model.get("concurrency"),
                "ability_type": capabilities.get("ability_type"),
                "ability_types": capabilities.get("ability_types", []),
                "adapter_ability_types": capabilities.get("adapter_ability_types", []),
                "input_modalities": capabilities.get("input_modalities", []),
                "adapter_input_modalities": capabilities.get("adapter_input_modalities", []),
                "api_contract_verified": capabilities.get("api_contract_verified", False),
                "capabilities": capabilities,
            })
        return {
            "models": models
        }

    required = _split_abilities(ability)
    workflows = [
        workflow
        for workflow in list_api_workflows(
            media_type=media_type,
            required_adapter_abilities=required,
            verified_only=verified_only,
        )
        # 同上：仅返回当前环境可用的模型（未配置的内置模型会被过滤）
        if model_availability(workflow["model"]).get("available")
    ]
    return {
        "models": [
            {
                "id": workflow["model"],
                "label": workflow.get("display_name") or workflow["model"],
                "provider": workflow.get("provider"),
                "provider_label": workflow.get("provider_label") or workflow.get("provider"),
                "family": workflow.get("family"),
                "media_type": workflow.get("media_type"),
                "ability_type": workflow.get("ability_type"),
                "ability_types": workflow.get("ability_types", []),
                "adapter_ability_types": workflow.get("adapter_ability_types", []),
                "input_modalities": workflow.get("input_modalities", []),
                "adapter_input_modalities": workflow.get("adapter_input_modalities", []),
                "api_contract_verified": workflow.get("api_contract_verified", False),
                "capabilities": workflow.get("capabilities", {}),
            }
            for workflow in workflows
        ]
    }


@router.get("/api/pipelines/standard/templates")
async def get_standard_templates():
    templates = []
    for size, meta in TEMPLATE_SIZES.items():
        folder = os.path.join(TEMPLATE_DIR, size)
        if not os.path.isdir(folder):
            continue
        for filename in sorted(os.listdir(folder)):
            if not filename.endswith(".html"):
                continue
            template_id = f"{size}/{filename}"
            try:
                media = template_media_spec(template_id)
            except Exception:
                continue
            encoded_filename = quote(filename)
            templates.append({
                "id": template_id,
                "name": os.path.splitext(filename)[0],
                "label": _template_label(filename),
                "size": size,
                "ratio": meta["ratio"],
                "width": meta["width"],
                "height": meta["height"],
                **media,
                "fields": template_custom_fields(template_id),
                "preview_url": f"/api/pipelines/standard/templates/{size}/{encoded_filename}/preview",
            })
    return {"templates": templates}


@router.get("/api/pipelines/standard/templates/{size}/{filename}/preview", response_class=HTMLResponse)
async def preview_standard_template(size: str, filename: str):
    path = _template_path(size, filename)
    with open(path, "r", encoding="utf-8") as f:
        return HTMLResponse(_render_preview_html(f.read()))


@router.post("/api/pipelines/standard/tasks")
async def start_standard_pipeline(
    req: StandardPipelineRequest,
    background_tasks: BackgroundTasks,
    user: CurrentUser = Depends(get_current_user),
):
    params = req.model_dump(exclude_none=True)
    needs_video = (
        str(params.get("video_mode") or "image_concat") == "dynamic_video"
        or bool(params.get("generate_videos"))
        or str(params.get("template_media_kind") or "image") == "video"
    )
    if not user.is_admin:
        params = apply_pipeline_generation_defaults(params, "standard")
        try:
            validate_pipeline_generation_defaults(params, "standard", needs_video=needs_video)
        except ValueError as exc:
            raise HTTPException(400, detail=str(exc)) from exc
    _validate_video_dispatch_params(params, needs_video=needs_video)
    return _start_task(background_tasks, "standard", params, user.login)


@router.post("/api/pipelines/action_transfer/tasks")
async def start_action_transfer_pipeline(
    req: ActionTransferPipelineRequest,
    background_tasks: BackgroundTasks,
    user: CurrentUser = Depends(get_current_user),
):
    params = req.model_dump(exclude_none=True)
    if not user.is_admin:
        params = apply_pipeline_generation_defaults(params, "action_transfer")
        try:
            validate_pipeline_generation_defaults(params, "action_transfer", needs_video=True)
        except ValueError as exc:
            raise HTTPException(400, detail=str(exc)) from exc
    try:
        _guard_pipeline_media_params(params, user)
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from exc
    _validate_video_dispatch_params(params, needs_video=True)
    return _start_task(background_tasks, "action_transfer", params, user.login)


@router.post("/api/pipelines/digital_human/tasks")
async def start_digital_human_pipeline(
    req: DigitalHumanPipelineRequest,
    background_tasks: BackgroundTasks,
    user: CurrentUser = Depends(get_current_user),
):
    params = req.model_dump(exclude_none=True)
    if not user.is_admin:
        params = apply_pipeline_generation_defaults(params, "digital_human")
        try:
            validate_pipeline_generation_defaults(params, "digital_human", needs_video=True)
        except ValueError as exc:
            raise HTTPException(400, detail=str(exc)) from exc
    try:
        _guard_pipeline_media_params(params, user)
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from exc
    _validate_video_dispatch_params(params, needs_video=True)
    return _start_task(background_tasks, "digital_human", params, user.login)


@router.post("/api/pipelines/{pipeline}/tasks")
async def start_generic_pipeline(
    pipeline: str,
    req: GenericPipelineRequest,
    background_tasks: BackgroundTasks,
    user: CurrentUser = Depends(get_current_user),
):
    normalized = "standard" if pipeline == "quick_create" else pipeline
    params = req.params
    if not user.is_admin:
        params = apply_pipeline_generation_defaults(params, normalized)
    try:
        _guard_pipeline_media_params(params, user)
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from exc
    return _start_task(background_tasks, normalized, params, user.login)


@router.get("/api/tasks")
async def get_tasks(
    limit: int = Query(100, ge=1, le=500), user: CurrentUser = Depends(get_current_user)
):
    return {"tasks": list_tasks(limit=limit, owner=user.login)}


@router.get("/api/tasks/{task_id}")
async def get_task(task_id: str, user: CurrentUser = Depends(get_current_user)):
    metadata = load_task(task_id)
    if not metadata:
        raise HTTPException(404, "Task not found")
    assert_owner(metadata.get("owner"), user, not_found="Task not found")
    return metadata


@router.delete("/api/tasks/{task_id}")
async def remove_task(task_id: str, user: CurrentUser = Depends(get_current_user)):
    metadata = load_task(task_id)
    if not metadata:
        raise HTTPException(404, "Task not found")
    assert_owner(metadata.get("owner"), user, not_found="Task not found")
    if metadata.get("status") in ("pending", "running"):
        raise HTTPException(409, "任务运行中，暂不支持删除")
    try:
        deleted = await run_in_threadpool(delete_task, task_id, str(metadata.get("owner") or ""))
    except CommitConflict as exc:
        # 读取与删除之间任务又被重新占用：仍按运行中拒绝，runner 继续
        raise HTTPException(409, "任务运行中，暂不支持删除") from exc
    if not deleted:
        raise HTTPException(404, "Task not found")
    return {"success": True}


@router.get("/api/tasks/{task_id}/events")
async def subscribe_task_events(
    task_id: str, user: CurrentUser = Depends(get_current_user)
):
    metadata = load_task(task_id)
    if not metadata:
        raise HTTPException(404, "Task not found")
    assert_owner(metadata.get("owner"), user, not_found="Task not found")
    initial_event = {
        "type": "snapshot",
        "task_id": task_id,
        "status": metadata.get("status"),
        "progress": metadata.get("progress", 0),
    }
    return StreamingResponse(
        task_event_stream(task_id, initial_event=initial_event),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
