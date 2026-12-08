from copy import deepcopy
import logging
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from api.logging_config import apply_access_log_setting, apply_log_level_setting
from config import CONFIG_PATH, Config
from core.identity import CurrentUser, get_current_user, require_admin
from core.video_send_gate import InFlightConfigConflict

router = APIRouter(tags=["Configuration"])
logger = logging.getLogger(__name__)


class ConfigUpdateRequest(BaseModel):
    values: Dict[str, Any] = Field(default_factory=dict)


def _redact_config(config: Dict[str, Any], is_admin: bool) -> Dict[str, Any]:
    """Never return credentials to non-admins; admins still need edit access."""
    data = deepcopy(config)
    if is_admin:
        return data
    sensitive = {"api_key", "secret_key", "access_key", "dsn"}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in sensitive and value:
                    node[key] = "***"
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data)
    return data


@router.get("/api/config")
async def get_config(user: CurrentUser = Depends(get_current_user)):
    return {
        "config": _redact_config(Config.as_dict(), user.is_admin),
        "path": str(CONFIG_PATH),
        # env 覆盖信息：fields 为被环境变量覆盖的点路径，providers/models 为仅 env 引入的条目
        "env_overrides": Config.ENV_OVERRIDES,
    }


@router.put("/api/config")
async def update_config(req: ConfigUpdateRequest, _: CurrentUser = Depends(require_admin)):
    before_stages = (bool(Config.H3_REWRITE_ENABLED), bool(Config.REFERENCE_GENERATION_ENABLED))
    try:
        config = Config.update_config(req.values)
    except InFlightConfigConflict as exc:
        raise HTTPException(status_code=409, detail=exc.payload()) from exc
    except ValueError as exc:
        # 硬校验失败：返回 400 与具体原因，不落盘
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    apply_log_level_setting()
    apply_access_log_setting()
    after_stages = (bool(Config.H3_REWRITE_ENABLED), bool(Config.REFERENCE_GENERATION_ENABLED))
    if after_stages != before_stages:
        from api.dependencies import workflow_engine

        try:
            await run_in_threadpool(workflow_engine.recalculate_loaded_sessions)
        except Exception:  # noqa: BLE001 - 重算失败不阻断配置保存，health/写路径兜底
            logger.exception("配置阶段集合变化后，已加载会话状态重算失败")
    return {
        "config": _redact_config(config, True),
        "path": str(CONFIG_PATH),
        "env_overrides": Config.ENV_OVERRIDES,
    }
