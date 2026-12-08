import time
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from psycopg import OperationalError

from api.dependencies import workflow_engine
from api.generation_defaults import (
    apply_generation_defaults_for_non_admin,
    strip_generation_fields,
)
from api.media_paths import resolve_uploaded_document
from api.routers.files import merge_uploaded_file_into_idea
from api.schemas.project import (
    CastReparseAcceptStaleRequest,
    CastReparseRetryRequest,
    CastReparseStopRequest,
    CastSuggestionApplyRequest,
    InterventionRequest,
    ProjectStartRequest,
)
from api.services.project_helpers import (
    make_cancellation,
    make_progress_channel,
    stream_workflow_task,
)
from config import Config, settings
from core.artifact_publisher import PublicationError
from core.identity import CurrentUser, get_current_user
from core.media_refs import MediaInputError, MediaNotFound, canonicalize_media_payload, canonicalize_media_value
from core.orchestrator import validate_upload_identifier
from core.ownership import assert_session_owner
from core.script_errors import (
    CastReparseNotReadyError,
    CastReparseStateError,
    InternalMetaWriteError,
    PromptRewriteFailedItemsError,
    PromptRewriteIncompleteError,
    ReferenceInputNotReadyError,
    ReferenceStageModeConflictError,
    ScriptActionNotSupportedError,
    ScriptFieldNotWritableError,
    ScriptLockedError,
    StageDisabledError,
    StoryboardIncompleteError,
)
from db.database import DatabaseUnavailable
from db.repositories.commits import CommitConflict

router = APIRouter(tags=["Workflow"])


async def current_owner_session(
    session_id: str, user: CurrentUser = Depends(get_current_user)
) -> CurrentUser:
    await run_in_threadpool(assert_session_owner, workflow_engine, session_id, user)
    return user


async def _engine_call(fn, *args, **kwargs):
    """引擎写入走线程池（DB/MinIO I/O 不占用事件循环），并把提交类错误映射为 HTTP。"""
    try:
        return await run_in_threadpool(fn, *args, **kwargs)
    except KeyError as exc:
        raise HTTPException(404, "Session not found") from exc
    except PublicationError as exc:
        raise HTTPException(400, detail=f"媒体引用无法发布: {exc}") from exc
    except CommitConflict as exc:
        raise HTTPException(409, detail=f"会话已被并发修改，请刷新后重试: {exc}") from exc
    except (ScriptLockedError, CastReparseNotReadyError, CastReparseStateError) as exc:
        raise HTTPException(
            409,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    except ScriptActionNotSupportedError as exc:
        raise HTTPException(
            400,
            detail={"code": exc.code, "message": str(exc), "action": exc.action},
        ) from exc
    except (ScriptFieldNotWritableError, InternalMetaWriteError) as exc:
        raise HTTPException(
            400,
            detail={"code": exc.code, "message": str(exc), "fields": exc.fields},
        ) from exc
    except StageDisabledError as exc:
        raise HTTPException(
            400,
            detail={"code": exc.code, "message": str(exc), "stage": exc.stage},
        ) from exc
    except ReferenceStageModeConflictError as exc:
        raise HTTPException(
            400,
            detail={"code": exc.code, "message": str(exc), "mode": exc.mode},
        ) from exc
    except ReferenceInputNotReadyError as exc:
        raise HTTPException(
            409,
            detail={"code": exc.code, "message": str(exc), "assessment": exc.assessment},
        ) from exc


def _canonical_payload(body: dict, session_id: str, user: CurrentUser) -> dict:
    try:
        return canonicalize_media_payload(body, user, session_id)
    except MediaNotFound as exc:
        raise HTTPException(404, detail=f"媒体不属于当前会话或用户: {exc}") from exc
    except MediaInputError as exc:
        raise HTTPException(400, detail=str(exc)) from exc

REQUIRED_MODEL_FIELDS = (
    "llm_model",
    "vlm_model",
    "image_t2i_model",
    "image_it2i_model",
)

VIDEO_MODE_TO_MODEL_FIELD = {
    "first_frame": "video_first_frame_model",
    "start_end_frame": "video_start_end_model",
    "reference": "video_reference_model",
}


_DEFAULT_VIDEO_MODEL_ATTR = {
    "video_first_frame_model": "VIDEO_FIRST_FRAME_MODEL",
    "video_start_end_model": "VIDEO_START_END_MODEL",
    "video_reference_model": "VIDEO_REFERENCE_MODEL",
}


def _video_mode_field(values: dict) -> str:
    """当前 video_generation_mode 对应的模型字段名（唯一的 mode→field 映射使用点）。"""
    mode = values.get("video_generation_mode") or "first_frame"
    return VIDEO_MODE_TO_MODEL_FIELD.get(mode, "video_first_frame_model")


def _active_video_model_field(values: dict) -> str:
    """_active_video_model 实际取到值的字段名。

    取值顺序与 _active_video_model 严格一致（含 legacy `video_model` 回退），
    因此预检报错的 field 一定等于本次真正会使用的模型来源（避免“检 A 用 B”）。
    """
    field = _video_mode_field(values)
    if not values.get(field) and values.get("video_model"):
        return "video_model"
    return field


def _active_video_model(values: dict) -> str:
    model_field = _video_mode_field(values)
    default_attr = _DEFAULT_VIDEO_MODEL_ATTR.get(model_field, "VIDEO_MODEL")
    # Legacy session compatibility: fall back to the old single video_model field when mode-specific fields are absent.
    return values.get(model_field) or values.get("video_model") or getattr(settings, default_attr, "") or ""


def _is_auto_dispatch(values: dict) -> bool:
    # 会话/请求缺省即 auto；只有显式 manual 才走具体模型链，未知值按默认 auto 处理。
    return str(values.get("video_dispatch_mode") or "auto").strip().lower() != "manual"


def _preflight_auto_video_pool(stage: str, values: dict) -> None:
    """auto 只判池配置，不读具体模型字段，也不回退 settings 默认模型。

    拒绝统一返回 VideoDispatchDetail：code 固定 video_dispatch_error，
    error_code 区分未就绪/不兼容/所选池未就绪/下线/运维停用。
    """
    from core.video_dispatch_errors import (
        ACTION_CONFIGURE_POOL,
        ACTION_EDIT_PARAMETERS,
        ACTION_RETRY,
        ACTION_SELECT_POOL,
        ACTION_USE_MANUAL_ONCE,
        DISPATCH_DISABLED,
        POOL_CONFIGURATION_ERROR,
        POOL_DRAINING,
        QUEUE_FULL,
        POOL_INCOMPATIBLE,
        PARAMETER_INVALID,
        POOL_NOT_READY,
        POOL_UNAVAILABLE,
        SELECTED_POOL_NOT_READY,
        VideoDispatchDetail,
        missing_item,
    )
    from core.video_pool_config import VideoPoolConfigError, load_pool_config
    from core.video_pool_selection import strict_integer_issues

    mode = str(values.get("video_generation_mode") or "first_frame").strip()
    if mode not in ("first_frame", "start_end_frame", "reference"):
        mode = "first_frame"
    explicit = str(values.get("video_profile_id") or "").strip() or None
    invalid_parameters = strict_integer_issues(values)
    if invalid_parameters:
        raise HTTPException(
            status_code=400,
            detail=VideoDispatchDetail(
                error_code=PARAMETER_INVALID,
                reason="输入参数不合法",
                mode="auto",
                stage=stage,
                missing=invalid_parameters,
                actions=[ACTION_EDIT_PARAMETERS],
            ).payload(),
        )

    from core.video_dispatch_runtime import get_dispatch_runtime

    runtime = get_dispatch_runtime()
    service = runtime.service if runtime is not None else None
    if service is not None and service.stopped:
        raise HTTPException(
            status_code=409,
            detail=VideoDispatchDetail(
                error_code=DISPATCH_DISABLED,
                reason="资源池调度已由管理员停用；请使用高级手动模型或联系管理员",
                mode="auto",
                stage=stage,
                field_name="VC_VIDEO_DISPATCH__ENABLED",
                profile_id=explicit,
                actions=[ACTION_USE_MANUAL_ONCE],
            ).payload(),
        )
    if service is not None:
        try:
            from db.repositories.video_dispatch import VideoDispatchRepo

            runtime_view = service.runtime()
            if VideoDispatchRepo().count_queued() >= runtime_view.max_queued_jobs:
                raise HTTPException(
                    status_code=429,
                    detail=VideoDispatchDetail(
                        error_code=QUEUE_FULL,
                        reason="视频调度队列已满，请稍后重试",
                        mode="auto",
                        stage=stage,
                        field_name="video_profile_id",
                        profile_id=explicit,
                        actions=[ACTION_RETRY],
                    ).payload(),
                )
        except HTTPException:
            raise
        except (OperationalError, DatabaseUnavailable) as exc:
            raise HTTPException(status_code=503, detail="视频调度账本不可用，请稍后重试") from exc
    if service is not None and explicit and explicit in service.draining_profiles:
        raise HTTPException(
            status_code=409,
            detail=VideoDispatchDetail(
                error_code=POOL_DRAINING,
                reason="所选资源池正在排空，暂不接单",
                mode="auto",
                stage=stage,
                field_name="video_profile_id",
                profile_id=explicit,
                actions=[ACTION_SELECT_POOL],
            ).payload(),
        )

    if not bool(getattr(settings, "VIDEO_DISPATCH_ENABLED", True)):
        raise HTTPException(
            status_code=409,
            detail=VideoDispatchDetail(
                error_code=DISPATCH_DISABLED,
                reason="资源池调度已由运维停用；请使用高级手动模型或联系管理员",
                mode="auto",
                stage=stage,
                field_name="VC_VIDEO_DISPATCH__ENABLED",
                profile_id=explicit,
                actions=[ACTION_USE_MANUAL_ONCE],
            ).payload(),
        )
    path = Path(str(getattr(settings, "VIDEO_PROFILES_FILE", "") or ""))
    try:
        snapshot = load_pool_config(path)
    except VideoPoolConfigError as exc:
        raise HTTPException(
            status_code=400,
            detail=VideoDispatchDetail(
                error_code=POOL_CONFIGURATION_ERROR,
                reason=f"池配置不合法：{exc}",
                mode="auto",
                stage=stage,
                field_name="video_profiles",
                profile_id=explicit,
                actions=[ACTION_CONFIGURE_POOL],
            ).payload(),
        ) from exc
    from core.video_pool_selection import resolve_contract_parameters
    from core.video_qualification import qualification_is_valid
    from core.video_async_impact import (
        ASYNC_CONFIRM_KEY,
        collect_async_impact,
        parse_confirmed_models,
        unconfirmed_async_models,
    )
    from db.repositories.video_dispatch import VideoDispatchRepo

    repo = VideoDispatchRepo()
    config_values = settings.CONFIG if isinstance(settings.CONFIG, dict) else {}
    providers = config_values.get("api_providers") if isinstance(config_values.get("api_providers"), dict) else {}
    models = {
        str(item.get("id")): item
        for item in config_values.get("custom_models") or []
        if isinstance(item, dict) and item.get("id")
    }
    confirmed_async = parse_confirmed_models(repo.get_system_meta(ASYNC_CONFIRM_KEY))
    impacts = collect_async_impact(
        snapshot.data,
        models=models,
        providers=providers,
        confirmed_models=confirmed_async,
    )
    blocked_models = set(
        unconfirmed_async_models(impacts, confirmed_models=confirmed_async)
    )
    qualified_instances: set[str] = set()
    instance_by_id: dict[str, dict] = {}
    for row in snapshot.data.get("video_instances") or []:
        instance_id = str(row.get("instance_id") or "")
        if not instance_id:
            continue
        instance_by_id[instance_id] = row
        if not row.get("enabled"):
            continue
        if str(row.get("model_id") or "") in blocked_models:
            continue
        evidence = repo.get_qualification(
            instance_id=instance_id,
            resource_key=str(row.get("resource_key") or ""),
        )
        if qualification_is_valid(
            evidence,
            config_revision=snapshot.revision,
            boot_id=str(getattr(settings, "BOOT_ID", "")),
            now=time.time(),
        ):
            qualified_instances.add(instance_id)
    profiles = [
        profile
        for profile in snapshot.data.get("video_profiles") or []
        if isinstance(profile, dict) and profile.get("id")
    ]

    def ready_members(profile: dict) -> list[str]:
        return [
            member
            for member in profile.get("instances") or []
            if member in qualified_instances and instance_by_id.get(member, {}).get("enabled")
        ]

    if explicit:
        profile = next((item for item in profiles if item.get("id") == explicit), None)
        if profile is None or not profile.get("enabled", True):
            raise HTTPException(
                status_code=409,
                detail=VideoDispatchDetail(
                    error_code=POOL_UNAVAILABLE,
                    reason="所选择的资源池不存在或已由管理员下线",
                    mode="auto",
                    stage=stage,
                    profile_id=explicit,
                    missing=[
                        missing_item(
                            f"video_profiles.{explicit}",
                            "not_found" if profile is None else "disabled",
                            "请改选其他池或清空显式偏好",
                        )
                    ],
                    actions=[ACTION_SELECT_POOL, ACTION_USE_MANUAL_ONCE],
                ).payload(),
            )
        if not ready_members(profile):
            raise HTTPException(
                status_code=409,
                detail=VideoDispatchDetail(
                    error_code=SELECTED_POOL_NOT_READY,
                    reason="所选择的资源池暂无已启用且资格有效的实例",
                    mode="auto",
                    stage=stage,
                    profile_id=explicit,
                    missing=[
                        missing_item(
                            f"video_profiles.{explicit}.instances",
                            "no_qualified_member",
                            "请完成实例配置及资格验证，或改选其他池",
                        )
                    ],
                    actions=[ACTION_CONFIGURE_POOL, ACTION_SELECT_POOL, ACTION_USE_MANUAL_ONCE],
                ).payload(),
            )
        contract = (profile.get("contracts") or {}).get(mode)
        if contract is None:
            raise HTTPException(
                status_code=409,
                detail=VideoDispatchDetail(
                    error_code=POOL_INCOMPATIBLE,
                    reason=f"所选资源池未声明 {mode} 生成契约",
                    mode="auto",
                    stage=stage,
                    field_name="video_generation_mode",
                    profile_id=explicit,
                    missing=[
                        missing_item(
                            f"video_profiles.{explicit}.contracts.{mode}",
                            "mode_not_supported",
                            "请改选兼容池或调整生成方式",
                        )
                    ],
                    actions=[ACTION_SELECT_POOL, ACTION_EDIT_PARAMETERS],
                ).payload(),
            )
        _params, issues = resolve_contract_parameters(mode, contract, values)
        if issues:
            invalid = any(item.get("code") == "parameter_invalid" for item in issues)
            raise HTTPException(
                status_code=400 if invalid else 409,
                detail=VideoDispatchDetail(
                    error_code=PARAMETER_INVALID if invalid else POOL_INCOMPATIBLE,
                    reason="输入参数不合法" if invalid else "所选资源池与本次输出参数不兼容",
                    mode="auto", stage=stage, profile_id=explicit, missing=issues,
                    actions=[ACTION_EDIT_PARAMETERS, ACTION_SELECT_POOL],
                ).payload(),
            )
        return

    ready_profiles = [profile for profile in profiles if profile.get("enabled", True) and ready_members(profile)]
    if not ready_profiles:
        raise HTTPException(
            status_code=409,
            detail=VideoDispatchDetail(
                error_code=POOL_NOT_READY,
                reason="资源池已开启但暂无就绪实例",
                mode="auto",
                stage=stage,
                missing=[
                    missing_item(
                        "video_instances",
                        "no_enabled_qualified_member",
                        "请完成实例配置及资格验证",
                    )
                ],
                actions=[ACTION_CONFIGURE_POOL, ACTION_USE_MANUAL_ONCE],
            ).payload(),
        )
    compatible = []
    all_issues = []
    for profile in ready_profiles:
        _params, issues = resolve_contract_parameters(mode, (profile.get("contracts") or {}).get(mode) or {}, values)
        all_issues.extend(issues)
        if not issues:
            compatible.append(profile)
    invalid_issues = [item for item in all_issues if item.get("code") == "parameter_invalid"]
    if invalid_issues:
        raise HTTPException(
            status_code=400,
            detail=VideoDispatchDetail(
                error_code=PARAMETER_INVALID,
                reason="输入参数不合法",
                mode="auto",
                stage=stage,
                missing=invalid_issues,
                actions=[ACTION_EDIT_PARAMETERS],
            ).payload(),
        )
    if not compatible:
        raise HTTPException(
            status_code=409,
            detail=VideoDispatchDetail(
                error_code=POOL_INCOMPATIBLE,
                reason=f"当前没有支持 {mode} 及本次输出参数的就绪资源池",
                mode="auto",
                stage=stage,
                field_name="video_generation_mode",
                missing=[
                    missing_item(
                        "video_profiles",
                        "no_compatible_pool",
                        "请管理员配置对应生成契约，或调整本次生成方式",
                    )
                ],
                actions=[ACTION_EDIT_PARAMETERS, ACTION_USE_MANUAL_ONCE],
            ).payload(),
        )


def _require_model_fields(values: dict) -> None:
    # 图片评分关闭时不需要 VLM；H3 grounding 无 VLM 时按既有契约降级 text_only。
    required = tuple(
        field for field in REQUIRED_MODEL_FIELDS
        if field != "vlm_model" or settings.IMAGE_QUALITY_VLM_EVAL_ENABLED
    )
    mode = str(values.get("video_generation_mode") or "first_frame")
    if mode == "reference":
        # reference 模式参考图阶段跳过（不生成分镜图），图生图模型非必需；
        # 文生图仍必需（角色/场景设计依赖）。本函数无阶段参数，故按会话模式放行。
        required = tuple(field for field in required if field != "image_it2i_model")
    missing = [field for field in required if not values.get(field)]
    if not _is_auto_dispatch(values) and not _active_video_model(values):
        missing.append("video_model")
    if missing:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Missing required model configuration: {', '.join(missing)}"
                "（默认模型未配置：请管理员在「设置 → Default Models」完成配置）"
            ),
        )


# 需要图像模型可用性预检的阶段（模型字段，按阶段）。
# 视频生成阶段（video_generation）的字段随 video_generation_mode 变化，在 _preflight_stage_models 内
# 复用 _active_video_model_field / _active_video_model 解析，不在此重复列一份映射。
PREFLIGHT_STAGE_MODEL_FIELDS = {
    "character_design": ("image_t2i_model",),
    "reference_generation": ("image_t2i_model", "image_it2i_model"),
}

# 视频任务能力预检的严格推导集合（video-parameter-mapping D2）：取主流程唯一可能下发的 task。
# t2va 不纳入——缺首帧图/参考素材时由视频阶段前置失败（missing_input_image /
# missing_reference_images），主流程不会下发 t2va；t2va 仅对沙盒/ Pipeline /连通测试等直调入口可达。
VIDEO_MODE_TO_TASKS = {
    "reference": ("ref2va",),
    "start_end_frame": ("fl2va",),
    "first_frame": ("fl2va",),
}

_VIDEO_MODE_LABELS = {
    "reference": "参考图生视频",
    "start_end_frame": "首尾帧生视频",
    "first_frame": "首帧生视频",
}


def _preflight_video_task_capability(stage: str, field: str, model: str, values: dict) -> None:
    """视频任务能力预检：推导会话模式在主流程中可能下发的 task，与模型声明集合比对。

    只读本地配置与会话参数，MUST NOT 发起网络探测、连通性检查或任何生成类调用（design D2）。
    判定顺序 MUST 为先授权后交集：显式授权降级（allow_frame_as_reference）优先于交集判定。
    未声明 tasks 或非自定义模型一律放行（行为与变更前一致）。
    """
    from models.config_model import resolve_model_entry
    from models.custom_common import frame_as_reference_enabled, parse_task_decl

    kind, metadata = resolve_model_entry(model)
    if kind != "custom":
        return
    caps = metadata.get("capabilities")
    caps = caps if isinstance(caps, dict) else {}
    state, declared = parse_task_decl(caps)
    if state == "missing":
        return
    if state == "invalid":
        raise HTTPException(
            status_code=409,
            detail={
                "code": "model_unavailable",
                "stage": stage,
                "field": field,
                "model": model,
                "reason": (
                    f"模型 {model} 的 capabilities.tasks 声明无效：解析后没有任何合法值"
                    f"（当前声明：{caps.get('tasks')!r}）；合法取值为 t2va / fl2va / ref2va，请修正后重试"
                ),
                "error_code": "tasks_invalid",
            },
        )
    mode = values.get("video_generation_mode") or "first_frame"
    if mode != "reference" and frame_as_reference_enabled(caps) and "ref2va" in declared:
        # 先授权后交集：降级已被显式授权，不得以“交集为空”为由拒绝（tasks:['t2va','ref2va'] 场景）
        return
    expected = VIDEO_MODE_TO_TASKS.get(mode, VIDEO_MODE_TO_TASKS["first_frame"])
    if set(expected) & set(declared):
        return
    raise HTTPException(
        status_code=409,
        detail={
            "code": "model_unavailable",
            "stage": stage,
            "field": field,
            "model": model,
            "reason": (
                f"会话选择{_VIDEO_MODE_LABELS.get(mode, mode)}，需要任务 {'/'.join(expected)}，"
                f"而模型声明的 capabilities.tasks 仅支持 {'/'.join(declared)}。"
                "请任选其一：① 改选与实例匹配的生成方式；"
                "② 修正模型的 capabilities.tasks（对应推理服务的 --task-type）；"
                "③ 若要以参考图语义使用首/尾帧图，在模型 capabilities 显式声明 allow_frame_as_reference: true"
            ),
            "error_code": "task_not_supported",
        },
    )


def _preflight_stage_models(stage: str, values: dict) -> None:
    """阶段执行前的模型可用性预检；不可用时返回 409 结构化错误（不启动生成）。

    范围声明：本预检只判定**配置层面**的可用性（未注册 / 供应商缺失或不完整 / 凭据未配），
    MUST NOT 被当成实时连通性检查——模型配置齐备但服务不可达时预检会放行，
    该类故障由运行期逐条失败分类呈现（openspec: video-stage-model-unavailable-fallback design D5）。
    """
    if stage == "reference_generation" and str(values.get("video_generation_mode") or "first_frame") == "reference":
        # reference 模式下参考图阶段跳过（reference-mode-skip-scene-images）：不校验图像模型字段
        return
    if stage == "video_generation":
        if _is_auto_dispatch(values):
            _preflight_auto_video_pool(stage, values)
            return
        # 只校验本次生成方式实际会用的那一个视频模型（含 legacy 回退后的真实来源）
        field_pairs = ((_active_video_model_field(values), _active_video_model(values)),)
    else:
        fields = PREFLIGHT_STAGE_MODEL_FIELDS.get(stage)
        if not fields:
            return
        field_pairs = tuple((field, values.get(field) or "") for field in fields)
    from models.config_model import model_availability

    for field, model in field_pairs:
        availability = model_availability(model)
        if not availability["available"]:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "model_unavailable",
                    "stage": stage,
                    "field": field,
                    "model": model,
                    "reason": availability["reason"],
                    "error_code": availability["code"],
                },
            )

    if stage == "video_generation":
        # 任务能力预检（video-parameter-mapping）：只读本地配置，位于可用性判定之后。
        # 插入点：`reference_generation` 的模式放行分支（reference-mode-skip-scene-images）
        # 应在下面的视频分支之外单独追加，两个变更互不覆盖。
        for field, model in field_pairs:
            _preflight_video_task_capability(stage, field, model, values)


def _validate_video_parameter_values(values: dict) -> None:
    for field in ("video_duration", "video_fps", "video_short_edge"):
        raw = values.get(field)
        if raw is None or raw == "":
            continue
        try:
            if isinstance(raw, bool):
                raise ValueError
            if isinstance(raw, float) and not raw.is_integer():
                raise ValueError
            int(str(raw).strip())
        except (TypeError, ValueError):
            raise HTTPException(
                400,
                detail={"code": "parameter_invalid", "field": field, "message": f"{field} 必须为整数"},
            )


def _authoritative_session_mode(state) -> str:
    """执行/干预的模式只认会话 meta；请求体不得覆盖。"""
    meta = getattr(state, "meta", None) or {}
    return str(meta.get("video_generation_mode") or getattr(settings, "VIDEO_GENERATION_MODE", None) or "first_frame")


def _preflight_reference_mode_dependency(
    stage: str,
    values: dict,
    *,
    state=None,
) -> None:
    """参数错误 → 阶段禁用 → 参考图未就绪 → 模型/资源池。"""
    _validate_video_parameter_values(values)

    # 模式耦合只作用于创建项目与视频执行；执行/干预的 values 已由路由层用会话 meta 覆盖。
    if stage not in ("project_start", "video_generation"):
        return

    mode = str(values.get("video_generation_mode") or settings.VIDEO_GENERATION_MODE or "first_frame")
    if not Config.REFERENCE_GENERATION_ENABLED:
        if mode != "reference":
            raise HTTPException(
                409 if stage == "video_generation" else 400,
                detail={
                    "code": "reference_stage_disabled",
                    "stage": stage,
                    "mode": mode,
                    "message": str(ReferenceStageModeConflictError(mode)),
                },
            )
        return

    if stage == "video_generation" and mode != "reference" and state is not None:
        from core.reference_stage import assess_reference_stage

        assessment = assess_reference_stage(
            artifacts=state.artifacts,
            meta=state.meta,
            status=state.status,
            stage_progress=state.stage_progress,
            enabled=True,
        )
        if assessment["health"] in ("missing", "incomplete", "stale"):
            raise HTTPException(
                409,
                detail={
                    "code": "reference_input_not_ready",
                    "stage": stage,
                    "mode": mode,
                    "message": str(ReferenceInputNotReadyError(assessment)),
                    "assessment": assessment,
                },
            )


@router.post("/api/project/start")
async def start_project(req: ProjectStartRequest, user: CurrentUser = Depends(get_current_user)):
    script_source = (req.script_source or "idea").strip().lower()
    if script_source not in {"idea", "upload"}:
        raise HTTPException(400, detail="script_source 必须是 idea 或 upload")
    if script_source == "upload":
        if not req.file_path:
            raise HTTPException(400, detail="导入剧本必须上传文件")
        # 创建入口与消费入口共用同一守卫：只接受 TEMP_DIR 内、本人 owner 前缀下的文档
        try:
            resolve_uploaded_document(str(req.file_path), user.owner_key)
        except ValueError as exc:
            raise HTTPException(400, detail=str(exc)) from exc
        # 导入模式：文件内容由剧本阶段保真解析，不拼进 idea
        final_idea = req.idea or ""
    else:
        try:
            final_idea = merge_uploaded_file_into_idea(req.idea, req.file_path, user.owner_key)
        except ValueError as exc:
            raise HTTPException(400, detail=str(exc)) from exc
    values = req.model_dump()
    effective_mode = req.video_generation_mode or getattr(settings, "VIDEO_GENERATION_MODE", "first_frame") or "first_frame"
    effective_values = {**values, "video_generation_mode": effective_mode}
    if not user.is_admin:
        # 普通成员可改五项生成设置；模型/时长/调度等仍强制使用管理员全局值。
        effective_values = apply_generation_defaults_for_non_admin(
            effective_values, explicit_fields=req.model_fields_set
        )
        effective_mode = str(effective_values.get("video_generation_mode") or "first_frame")

    from core.video_dispatch_errors import ACTION_EDIT_PARAMETERS, PARAMETER_INVALID, VideoDispatchDetail
    from core.video_pool_selection import strict_integer_issues

    invalid_parameters = strict_integer_issues(values)
    if invalid_parameters:
        raise HTTPException(
            status_code=400,
            detail=VideoDispatchDetail(
                error_code=PARAMETER_INVALID,
                reason="输入参数不合法",
                mode=str(values.get("video_dispatch_mode") or "auto"),
                stage="project_start",
                missing=invalid_parameters,
                actions=[ACTION_EDIT_PARAMETERS],
            ).payload(),
        )
    _preflight_reference_mode_dependency("project_start", effective_values)
    _require_model_fields(effective_values)

    session_id = str(int(time.time() * 1000))
    dispatch_mode = str(effective_values.get("video_dispatch_mode") or "auto").strip().lower()
    if dispatch_mode not in {"auto", "manual"}:
        dispatch_mode = "auto"
    auto_dispatch = dispatch_mode == "auto"
    meta = {
        "idea": final_idea,
        "user_textbox_input": req.idea,
        "script_source": script_source,
        "style": effective_values.get("style") or getattr(settings, "STYLE", None) or "realistic",
        "video_ratio": effective_values.get("video_ratio") or "16:9",
        "video_resolution": effective_values.get("video_resolution") or "768P",
        "video_duration": effective_values.get("video_duration"),
        "video_fps": effective_values.get("video_fps"),
        "video_short_edge": effective_values.get("video_short_edge"),
        "audio_reference_url": req.audio_reference_url,
        "expand_idea": req.expand_idea if req.expand_idea is not None else True,
        "llm_model": effective_values.get("llm_model"),
        "vlm_model": effective_values.get("vlm_model"),
        "image_t2i_model": effective_values.get("image_t2i_model"),
        "image_it2i_model": effective_values.get("image_it2i_model"),
        # auto 不落具体视频模型；manual 才走设置链/全局配置。
        "video_first_frame_model": effective_values.get("video_first_frame_model")
        or effective_values.get("video_model")
        or ("" if auto_dispatch else getattr(settings, "VIDEO_FIRST_FRAME_MODEL", "")),
        "video_start_end_model": effective_values.get("video_start_end_model")
        or ("" if auto_dispatch else getattr(settings, "VIDEO_START_END_MODEL", "")),
        "video_reference_model": effective_values.get("video_reference_model")
        or ("" if auto_dispatch else getattr(settings, "VIDEO_REFERENCE_MODEL", "")),
        "video_generation_mode": effective_mode,
        "video_dispatch_mode": dispatch_mode,
        "video_profile_id": effective_values.get("video_profile_id"),
        "video_model": effective_values.get("video_model"),
        "enable_concurrency": (
            effective_values.get("enable_concurrency")
            if effective_values.get("enable_concurrency") is not None
            else True
        ),
        "web_search": req.web_search if req.web_search is not None else False,
        "episodes": req.episodes if req.episodes is not None else 1,
    }
    # 每集目标时长：仅用户明确填写时落库；未填时由剧本阶段按 idea/剧本标注/默认值推导。
    if req.target_duration_seconds is not None:
        meta["target_duration_seconds"] = int(req.target_duration_seconds)
        meta["target_duration_source"] = "user"
    if script_source == "upload":
        meta["file_path"] = req.file_path
    from core.language import resolve_language

    if req.language:
        resolved = resolve_language(explicit=req.language)
    elif script_source == "idea":
        resolved = resolve_language(instruction=req.idea or "", body=final_idea)
    else:
        resolved = None
    if resolved:
        meta["language"] = resolved["language"]
        meta["language_source"] = resolved["source"]
    if meta.get("audio_reference_url"):
        try:
            meta["audio_reference_url"] = str(
                canonicalize_media_value(str(meta["audio_reference_url"]), user)
            )
        except MediaNotFound as exc:
            raise HTTPException(404, detail=f"音频参考不属于当前用户: {exc}") from exc
        except MediaInputError as exc:
            raise HTTPException(400, detail=str(exc)) from exc
    # auto 不消费也不回写具体 video_model；仅 manual 才从设置链解析具体模型。
    if not _is_auto_dispatch(meta):
        meta["video_model"] = _active_video_model(meta)
    session = await _engine_call(workflow_engine.create_session, session_id, meta, owner=user.login)

    return {
        "session_id": session_id,
        "status": session["status"],
        "params": {
            "idea": final_idea,
            "file_path": req.file_path,
            "style": meta["style"],
            "llm_model": meta["llm_model"],
            "vlm_model": meta["vlm_model"],
            "image_t2i_model": meta["image_t2i_model"],
            "image_it2i_model": meta["image_it2i_model"],
            "video_first_frame_model": meta["video_first_frame_model"],
            "video_start_end_model": meta["video_start_end_model"],
            "video_reference_model": meta["video_reference_model"],
            "video_generation_mode": meta["video_generation_mode"],
            "video_dispatch_mode": meta["video_dispatch_mode"],
            "video_profile_id": meta["video_profile_id"],
            "video_model": meta["video_model"],
            "video_duration": meta["video_duration"],
            "video_fps": meta["video_fps"],
            "enable_concurrency": meta["enable_concurrency"],
            "episodes": meta["episodes"],
            "video_ratio": meta["video_ratio"],
            "video_resolution": meta["video_resolution"],
            "target_duration_seconds": meta.get("target_duration_seconds"),
            "target_duration_source": meta.get("target_duration_source"),
        }
    }


@router.post("/api/project/{session_id}/execute/{stage}")
async def execute_stage(
    session_id: str, stage: str, request: Request, user: CurrentUser = Depends(current_owner_session)
):
    try:
        validate_upload_identifier(session_id, "session_id")
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from exc
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = _canonical_payload(body if isinstance(body, dict) else {}, session_id, user)
    if not user.is_admin:
        # 非管理员在阶段执行时不得覆盖创建时的生成配置快照。
        body = strip_generation_fields(body)

    state, input_data = await _engine_call(workflow_engine.prepare_stage_execution, session_id, stage, body)
    # 生成模式以会话 meta 为唯一权威：管理员 body 也不得覆盖，避免绕过模式闸/健康检查。
    input_data["video_generation_mode"] = _authoritative_session_mode(state)
    _preflight_reference_mode_dependency(stage, input_data, state=state)
    _require_model_fields(input_data)
    _preflight_stage_models(stage, input_data)

    cancellation_check, on_disconnect = make_cancellation(workflow_engine, session_id)
    progress_events, event_trigger, progress_callback = make_progress_channel()

    return StreamingResponse(
        stream_workflow_task(
            request=request,
            workflow_engine=workflow_engine,
            state=state,
            stage=stage,
            input_data=input_data,
            cancellation_check=cancellation_check,
            progress_callback=progress_callback,
            progress_events=progress_events,
            event_trigger=event_trigger,
            include_payload_summary=True,
            on_disconnect=on_disconnect,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.get("/api/project/{session_id}/status")
async def get_project_status(session_id: str, user: CurrentUser = Depends(current_owner_session)):
    snapshot = await run_in_threadpool(workflow_engine.get_status_snapshot, session_id)
    if not snapshot:
        raise HTTPException(404, "Session not found")
    return snapshot


@router.get("/api/project/{session_id}/status/from_disk")
async def get_project_status_from_disk(
    session_id: str, user: CurrentUser = Depends(current_owner_session)
):
    # 兼容旧前端路由名；实际读取统一走 WorkflowEngine 的 DB 读模型。
    snapshot = await run_in_threadpool(workflow_engine.get_status_snapshot, session_id)
    if not snapshot:
        raise HTTPException(404, "Session not found")
    return snapshot


@router.get("/api/project/{session_id}/artifact/{stage}")
async def get_artifact(
    session_id: str, stage: str, user: CurrentUser = Depends(current_owner_session)
):
    artifact = await _engine_call(workflow_engine.get_artifact_snapshot, session_id, stage)

    if artifact is not None:
        return {"stage": stage, "artifact": artifact}

    raise HTTPException(404, f"Artifact for stage '{stage}' not found")


@router.patch("/api/project/{session_id}/models")
async def update_models(
    session_id: str, request: Request, user: CurrentUser = Depends(current_owner_session)
):
    if not user.is_admin:
        raise HTTPException(403, detail="生成配置由管理员统一管理")
    body = await request.json()
    body = _canonical_payload(body if isinstance(body, dict) else {}, session_id, user)
    if "video_dispatch_mode" in body:
        mode = str(body.get("video_dispatch_mode") or "auto").strip().lower()
        if mode not in {"auto", "manual"}:
            raise HTTPException(400, detail="video_dispatch_mode 必须是 auto 或 manual")
        body["video_dispatch_mode"] = mode
    allowed_keys = (
        "llm_model",
        "vlm_model",
        "image_t2i_model",
        "image_it2i_model",
        "video_model",
        "video_first_frame_model",
        "video_start_end_model",
        "video_reference_model",
        "video_generation_mode",
        "video_dispatch_mode",
        "video_profile_id",
        "video_ratio",
        "video_resolution",
        "video_duration",
        "video_fps",
        "video_short_edge",
        "audio_reference_url",
        "style",
        "enable_concurrency",
    )
    # /models 的参数错误仍优先；模式冲突由 update_session_meta 仅在模式实际变化 时判定。
    _validate_video_parameter_values(body if isinstance(body, dict) else {})
    return await _engine_call(
        workflow_engine.update_session_meta, session_id, body if isinstance(body, dict) else {}, allowed_keys,
    )


@router.patch("/api/project/{session_id}/preferences")
async def update_preferences(
    session_id: str, request: Request, user: CurrentUser = Depends(current_owner_session)
):
    """会话级偏好：时长策略与每集目标（会话所有者可用）。"""
    try:
        validate_upload_identifier(session_id, "session_id")
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from exc
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, detail="偏好必须是对象")
    updates: dict = {}
    policy_changed = False
    if "target_duration_seconds" in body:
        try:
            target = int(body["target_duration_seconds"])
        except (TypeError, ValueError):
            raise HTTPException(400, detail="target_duration_seconds 必须是整数")
        if target < 5 or target > 120:
            raise HTTPException(400, detail="target_duration_seconds 必须在 5-120 之间")
        updates["target_duration_seconds"] = target
        updates["target_duration_source"] = "user"
    if "duration_policy" in body:
        policy = body["duration_policy"]
        if isinstance(policy, str):
            policy = {"policy": policy}
        if not isinstance(policy, dict) or str(policy.get("policy")) not in {"keep", "compress", "pad"}:
            raise HTTPException(400, detail="duration_policy 必须是 keep/compress/pad")
        # 偏好接口直接写入策略时，由后端补剧本正文指纹与目标（分镜靠它判定有效性）。
        from core import script_revision

        current_state = workflow_engine.get_state(session_id)
        script_art = current_state.artifacts.get("script_generation") if current_state else {}
        base_version = (
            script_revision.structure_fingerprint(script_art, scope="body")
            if isinstance(script_art, dict) else ""
        )
        script_meta = (
            script_art.get("meta")
            if isinstance(script_art, dict) and isinstance(script_art.get("meta"), dict) else {}
        )
        policy.setdefault("base_version", base_version)
        policy.setdefault(
            "target",
            updates.get("target_duration_seconds") or script_meta.get("target_duration_seconds"),
        )
        policy.setdefault("decided_at", time.time())
        existing_policy = (
            current_state.meta.get("duration_policy")
            if current_state is not None and isinstance(current_state.meta, dict) else None
        )
        # 重复提交同一策略时不标记「待重新确认」
        policy_changed = not (
            isinstance(existing_policy, dict)
            and str(existing_policy.get("policy")) == str(policy["policy"])
        )
        updates["duration_policy"] = policy
    if not updates:
        raise HTTPException(400, detail="没有可更新的偏好字段")
    result = await _engine_call(
        workflow_engine.update_session_meta, session_id, updates, tuple(updates.keys()),
    )
    if ("duration_policy" in updates and policy_changed) or "target_duration_seconds" in updates:
        # 策略实际变化或目标变化后，已有分镜需要重新生成（审核 A）。
        await _engine_call(workflow_engine.mark_storyboard_reconfirm, session_id)
    return result


@router.post("/api/project/{session_id}/artifact/{stage}/upload_image")
async def upload_artifact_image(
    session_id: str,
    stage: str,
    item_type: str = Form(...),
    item_id: str = Form(...),
    file: UploadFile = File(...),
    user: CurrentUser = Depends(current_owner_session),
):
    """Upload a user-provided image into a stage artifact and commit it."""
    try:
        from core.image_upload_validation import validate_uploaded_image

        validate_uploaded_image(file.file)
        return await _engine_call(
            workflow_engine.upload_artifact_image,
            session_id=session_id,
            stage=stage,
            item_type=item_type,
            item_id=item_id,
            file_obj=file.file,
            filename=file.filename or "",
        )
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(500, detail=str(exc)) from exc


@router.patch("/api/project/{session_id}/artifact/{stage}")
async def update_artifact(
    session_id: str, stage: str, request: Request, user: CurrentUser = Depends(current_owner_session)
):
    """保存用户在某阶段的选择/修改：同一事务提交到 DB，并刷新读模型缓存。"""
    body = await request.json()
    body = _canonical_payload(body if isinstance(body, dict) else {}, session_id, user)
    return await _engine_call(
        workflow_engine.update_artifact, session_id, stage, body if isinstance(body, dict) else {},
    )


@router.post("/api/project/{session_id}/intervene")
async def intervene(
    session_id: str,
    req: InterventionRequest,
    request: Request,
    user: CurrentUser = Depends(current_owner_session),
):
    modifications = _canonical_payload(req.modifications, session_id, user)
    if not user.is_admin:
        # 非管理员干预请求不得携带生成配置；沿用会话 meta 快照。
        modifications = strip_generation_fields(modifications)
    # 分镜时长策略：先写入会话 meta（绑定当前剧本正文指纹），再执行分镜。
    if req.stage == "storyboard" and isinstance(modifications, dict) and (
        "duration_policy" in modifications or "target_duration_seconds" in modifications
    ):
        from core import script_revision

        preference_updates: dict = {}
        if "target_duration_seconds" in modifications:
            try:
                target = int(modifications["target_duration_seconds"])
            except (TypeError, ValueError):
                raise HTTPException(400, detail="target_duration_seconds 必须是整数")
            if target < 5 or target > 120:
                raise HTTPException(400, detail="target_duration_seconds 必须在 5-120 之间")
            preference_updates["target_duration_seconds"] = target
            preference_updates["target_duration_source"] = "user"
        if "duration_policy" in modifications:
            policy = modifications["duration_policy"]
            if isinstance(policy, str):
                policy = {"policy": policy}
            if not isinstance(policy, dict) or str(policy.get("policy")) not in {"keep", "compress", "pad"}:
                raise HTTPException(400, detail="duration_policy 必须是 keep/compress/pad")
            current_state = workflow_engine.get_state(session_id)
            script_art = current_state.artifacts.get("script_generation") if current_state else {}
            base_version = (
                script_revision.structure_fingerprint(script_art, scope="body")
                if isinstance(script_art, dict) else ""
            )
            script_meta = (
                script_art.get("meta")
                if isinstance(script_art, dict) and isinstance(script_art.get("meta"), dict) else {}
            )
            preference_updates["duration_policy"] = {
                "policy": policy["policy"],
                "base_version": base_version,
                "target": preference_updates.get("target_duration_seconds")
                or script_meta.get("target_duration_seconds"),
                "decided_at": time.time(),
            }
        if preference_updates:
            await _engine_call(
                workflow_engine.update_session_meta, session_id, preference_updates,
                tuple(preference_updates.keys()),
            )
    state, input_data = await _engine_call(
        workflow_engine.prepare_intervention_execution,
        session_id=session_id,
        stage=req.stage,
        modifications=modifications,
    )
    # 介入请求同样不得覆盖会话模式；否则管理员可绕过模式闸与健康检查。
    input_data["video_generation_mode"] = _authoritative_session_mode(state)
    _preflight_reference_mode_dependency(req.stage, input_data, state=state)
    _preflight_stage_models(req.stage, input_data)

    cancellation_check, on_disconnect = make_cancellation(workflow_engine, session_id)
    progress_events, event_trigger, progress_callback = make_progress_channel()

    return StreamingResponse(
        stream_workflow_task(
            request=request,
            workflow_engine=workflow_engine,
            state=state,
            stage=req.stage,
            input_data=input_data,
            cancellation_check=cancellation_check,
            progress_callback=progress_callback,
            progress_events=progress_events,
            event_trigger=event_trigger,
            intervention=modifications,
            on_disconnect=on_disconnect,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.post("/api/project/{session_id}/continue")
async def continue_workflow(
    session_id: str, request: Request, user: CurrentUser = Depends(current_owner_session)
):
    # 可选 body `{"stage": "..."}`：从哪个阶段点确认就只确认哪个阶段；无 body / 非 JSON 时保持旧行为
    stage = None
    allow_failed_items = False
    if (request.headers.get("content-type") or "").startswith("application/json"):
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 - 请求体不可解析不是错误：按旧行为继续
            body = None
        if isinstance(body, dict) and isinstance(body.get("stage"), str):
            stage = body["stage"].strip() or None
        if isinstance(body, dict) and "allow_failed_items" in body:
            if not isinstance(body["allow_failed_items"], bool):
                raise HTTPException(400, detail="allow_failed_items 必须是布尔值")
            allow_failed_items = body["allow_failed_items"]
    if not await run_in_threadpool(workflow_engine.get_status_snapshot, session_id):
        raise HTTPException(404, "Session not found")
    # 与其他写入端点同一错误口径：提交冲突不能以 500 泄给前端（否则无法区分“未确认”与“服务异常”）
    try:
        return await workflow_engine.continue_workflow(session_id, stage, allow_failed_items)
    except CommitConflict as exc:
        raise HTTPException(409, detail=f"会话已被并发修改，请刷新后重试: {exc}") from exc
    except (ScriptLockedError, CastReparseNotReadyError) as exc:
        raise HTTPException(409, detail={"code": exc.code, "message": str(exc)}) from exc
    except (PromptRewriteIncompleteError, PromptRewriteFailedItemsError) as exc:
        raise HTTPException(409, detail={
            "code": exc.code,
            "message": str(exc),
            "assessment": exc.assessment,
        }) from exc
    except StoryboardIncompleteError as exc:
        raise HTTPException(409, detail={
            "code": exc.code,
            "message": str(exc),
            "missing_episodes": exc.missing_episodes,
            "empty_episodes": exc.empty_episodes,
        }) from exc


@router.post("/api/project/{session_id}/cast-reparse/retry")
async def retry_cast_reparse(
    session_id: str,
    req: CastReparseRetryRequest,
    user: CurrentUser = Depends(current_owner_session),
):
    record = await _engine_call(
        workflow_engine.retry_cast_reparse,
        session_id,
        attempt=req.attempt,
        base_version=req.base_version,
    )
    return {"status": "ok", "cast_reparse": record}


@router.post("/api/project/{session_id}/cast-reparse/accept-stale")
async def accept_cast_reparse_stale(
    session_id: str,
    req: CastReparseAcceptStaleRequest,
    user: CurrentUser = Depends(current_owner_session),
):
    record = await _engine_call(
        workflow_engine.accept_cast_reparse_stale,
        session_id,
        accepted_attempt=req.accepted_attempt,
        accepted_base_version=req.accepted_base_version,
        user=user.login,
    )
    return {"status": "ok", "cast_reparse": record}


@router.post("/api/project/{session_id}/cast-suggestions/apply")
async def apply_cast_suggestions(
    session_id: str,
    req: CastSuggestionApplyRequest,
    user: CurrentUser = Depends(current_owner_session),
):
    result = await _engine_call(
        workflow_engine.apply_cast_suggestions,
        session_id,
        ids=req.ids,
        base_version=req.base_version,
        user=user.login,
    )
    return {"status": "ok", **result}


@router.post("/api/project/{session_id}/cast-reparse/stop")
async def stop_cast_reparse(
    session_id: str,
    req: CastReparseStopRequest | None = None,
    user: CurrentUser = Depends(current_owner_session),
):
    record = await _engine_call(
        workflow_engine.stop_cast_reparse,
        session_id,
        attempt=req.attempt if req else None,
        base_version=req.base_version if req else None,
    )
    return {"status": "ok", "cast_reparse": record}


@router.post("/api/project/{session_id}/stop")
async def stop_project(
    session_id: str, user: CurrentUser = Depends(current_owner_session)
):
    await _engine_call(workflow_engine.stop_session, session_id)
    return {"status": "stopped", "session_id": session_id}


@router.get("/api/project/{session_id}/scene/{scene_number}/assets")
async def check_scene_assets(
    session_id: str, scene_number: int, user: CurrentUser = Depends(current_owner_session)
):
    return await _engine_call(workflow_engine.get_scene_asset_counts, session_id, scene_number)
