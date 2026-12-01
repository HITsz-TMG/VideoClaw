from fastapi import APIRouter

from config import Config

router = APIRouter(tags=["Stages"])

# 全量阶段定义；prompt_rewrite 与 reference_generation 按各自开关过滤
_ALL_STAGES = [
    {"id": "script_generation", "name": "剧本生成", "order": 1, "description": "将灵感转化为结构化剧本"},
    {"id": "character_design", "name": "角色/场景设计", "order": 2, "description": "生成角色设计图和场景背景"},
    {"id": "storyboard", "name": "分镜设计", "order": 3, "description": "设计镜头语言和分镜脚本"},
    {"id": "reference_generation", "name": "参考图生成", "order": 4, "description": "生成高精度参考图"},
    {"id": "prompt_rewrite", "name": "提示词改写", "order": 5, "description": "将分镜描述改写为 MiniMax H3 规范提示词（原生实现，本地 LLM 调用）"},
    {"id": "video_generation", "name": "视频生成", "order": 6, "description": "将参考图/分镜图生成视频"},
    {"id": "post_production", "name": "后期剪辑", "order": 7, "description": "拼接视频片段为最终成片"},
]
_PROMPT_REWRITE_ID = "prompt_rewrite"
_REFERENCE_GENERATION_ID = "reference_generation"

# 只保存 Config 属性名，调用时读取，避免模块级冻结热更新布尔值。
_OPTIONAL_STAGE_CONFIG_KEYS = {
    _PROMPT_REWRITE_ID: "H3_REWRITE_ENABLED",
    _REFERENCE_GENERATION_ID: "REFERENCE_GENERATION_ENABLED",
}


def _enabled_stages() -> list:
    """按两个可选阶段开关过滤并重排 order。"""
    stages = [
        dict(stage)
        for stage in _ALL_STAGES
        if stage["id"] not in _OPTIONAL_STAGE_CONFIG_KEYS
        or getattr(Config, _OPTIONAL_STAGE_CONFIG_KEYS[stage["id"]])
    ]
    for index, stage in enumerate(stages, start=1):
        stage["order"] = index
    return stages


@router.get("/api/stages")
async def list_stages():
    return {
        "stages": _enabled_stages(),
        "prompt_rewrite_enabled": bool(Config.H3_REWRITE_ENABLED),
        "reference_generation_enabled": bool(Config.REFERENCE_GENERATION_ENABLED),
    }
