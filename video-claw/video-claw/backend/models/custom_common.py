"""自定义模型协议适配共享工具（openai / vllm-omni / sglang）。

包含：协议常量、尺寸映射、base_url 规范化、httpx 客户端工厂（零鉴权兼容）、
本地文件 → data URL、模型级错误分类。
"""

import base64
import logging
import mimetypes
import os
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

models_dir = os.path.dirname(os.path.abspath(__file__))
backend_dir = os.path.dirname(models_dir)
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

import httpx  # noqa: E402 - sys.path 引导后导入

from config import Config  # noqa: E402 - sys.path 引导后导入

logger = logging.getLogger(__name__)

PROTOCOLS = ("openai", "vllm-omni", "sglang")

# 列表型能力参数（tasks）分隔符：前后端共享口径（英文逗号/竖线/中文逗号/顿号）。
TASK_LIST_SEPARATORS = re.compile(r"[,，|、]+")


def parse_task_list(raw: Any) -> List[str]:
    """解析 tasks 等列表型能力参数：去空白、去重、保序（大小写归一为小写）。"""
    if isinstance(raw, (list, tuple, set)):
        parts = [str(item) for item in raw]
    else:
        parts = TASK_LIST_SEPARATORS.split(str(raw or ""))
    parsed: List[str] = []
    seen = set()
    for part in parts:
        token = part.strip().lower()
        if token and token not in seen:
            seen.add(token)
            parsed.append(token)
    return parsed


# 视频任务类型合法值（对应推理服务的 DiT partition / `--task-type`）。
VIDEO_TASK_VALUES = ("t2va", "fl2va", "ref2va")


class TaskDeclarationError(ValueError):
    """capabilities.tasks 存在但全部非法：配置错误（error_code=tasks_invalid）。"""


class TaskNotSupportedError(ValueError):
    """推断 task 不在声明集合内且未获显式授权降级（error_code=task_not_supported）。"""


def parse_task_decl(caps: Optional[Dict[str, Any]]) -> Tuple[str, List[str]]:
    """解析 `capabilities.tasks` 的三态（video-parameter-mapping D4）。

    返回 (state, tasks)：
    - ("missing", [])：字段缺失或为 None —— 行为与旧版一致，不做任务对齐；
    - ("invalid", [])：字段存在但拆分后没有任何合法值 —— 配置错误，MUST NOT 退化为未声明；
    - ("declared", [...])：至少一个合法值，去重保序（仅保留 t2va / fl2va / ref2va）。

    传输层（models/custom_video.py）与阶段预检（api/routers/workflow.py）MUST 共用本函数，
    否则“声明为空/全非法”的判定会在两处出现分叉。
    """
    if not isinstance(caps, dict) or caps.get("tasks") is None:
        return "missing", []
    valid = [item for item in parse_task_list(caps.get("tasks")) if item in VIDEO_TASK_VALUES]
    if not valid:
        return "invalid", []
    return "declared", valid


def frame_as_reference_enabled(caps: Optional[Dict[str, Any]]) -> bool:
    """`capabilities.allow_frame_as_reference`：仅显式布尔 true 生效（默认 false）。

    非布尔声明（如手写 YAML 的 "true" 字符串）同样视为 false，但记 warning：
    本变更的目标是消除静默，不能让“开关写错”变成无提示地不生效。
    """
    if not isinstance(caps, dict):
        return False
    raw = caps.get("allow_frame_as_reference")
    if raw is None:
        return False
    if isinstance(raw, bool):
        return raw
    logger.warning(
        "capabilities.allow_frame_as_reference ignored: expected boolean, got %r", raw
    )
    return False


# LLM/VLM 推理调用的统一默认读取超时（秒）。
# 导入剧本解析、质检、改写、分镜等阶段未显式指定时都沿用此值。
DEFAULT_LLM_TIMEOUT = 600.0
# 通用 HTTP 客户端工厂兜底（图片/视频生成客户端会显式传自己的时长）
DEFAULT_HTTP_TIMEOUT = 300.0
DEFAULT_VIDEO_POLL_INTERVAL = 5.0
DEFAULT_VIDEO_POLL_TIMEOUT = 1800.0
VIDEO_JOB_SUCCESS_STATES = {"completed", "succeeded", "success", "done"}
VIDEO_JOB_FAILURE_STATES = {"failed", "error", "cancelled", "canceled"}

# 图生图 multipart 字段名按协议适配时使用的回退状态码（这些码尝试下一个字段名/编码）
RETRYABLE_STATUS_CODES = {400, 404, 405, 415, 422}

# 图像能力声明的完整集合（openspec: custom-image-adapter-fidelity D6.1）。
# 声明值 MAY 以数值字符串书写，因此先强制转换再做范围校验；非法项忽略并记录，等同未声明。
IMAGE_DECL_KEYS = (
    "num_inference_steps", "true_cfg_scale", "seed", "sigmas",
    "max_reference_images", "size_alignment", "turbo",
)


def _as_int(raw: Any) -> Optional[int]:
    if isinstance(raw, bool):
        return None
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


def _as_float(raw: Any) -> Optional[float]:
    if isinstance(raw, bool):
        return None
    try:
        return float(str(raw).strip())
    except (TypeError, ValueError):
        return None


def _ignore_image_decl(key: str, value: Any, reason: str) -> None:
    """记录被忽略的图像能力声明（与视频侧 sampling 声明同一取向：不影响生成）。"""
    logger.warning("capabilities.%s ignored: %s (value=%r)", key, reason, value)


def parse_image_decl(caps: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """校验图像模型的能力声明，只返回合法项；非法/越界项忽略并记录原因。

    这里只处理“声明值非法”（等同未声明）；“参数合法但结果非法”（如取整后
    尺寸低于协议最小值）属于发送前拒绝，由调用方处理，不在此忽略。
    """
    result: Dict[str, Any] = {}
    if not isinstance(caps, dict):
        return result

    if caps.get("num_inference_steps") is not None:
        steps = _as_int(caps.get("num_inference_steps"))
        if steps is None:
            _ignore_image_decl("num_inference_steps", caps.get("num_inference_steps"), "not an integer")
        elif steps <= 0:
            _ignore_image_decl("num_inference_steps", steps, "non-positive value")
        else:
            result["num_inference_steps"] = steps

    if caps.get("true_cfg_scale") is not None:
        cfg = _as_float(caps.get("true_cfg_scale"))
        if cfg is None:
            _ignore_image_decl("true_cfg_scale", caps.get("true_cfg_scale"), "not a number")
        elif cfg <= 0:
            _ignore_image_decl("true_cfg_scale", cfg, "non-positive value")
        else:
            result["true_cfg_scale"] = cfg

    if caps.get("seed") is not None:
        seed = _as_int(caps.get("seed"))
        if seed is None:
            _ignore_image_decl("seed", caps.get("seed"), "not an integer")
        elif seed < 0:
            _ignore_image_decl("seed", seed, "negative value")
        else:
            result["seed"] = seed

    if caps.get("sigmas") is not None:
        raw_sigmas = caps.get("sigmas")
        items = list(raw_sigmas) if isinstance(raw_sigmas, (list, tuple)) else None
        if items is None:
            _ignore_image_decl("sigmas", raw_sigmas, "must be a list of numbers")
        elif not items:
            _ignore_image_decl("sigmas", raw_sigmas, "empty list")
        else:
            values = [_as_float(item) for item in items]
            if any(value is None for value in values):
                _ignore_image_decl("sigmas", raw_sigmas, "non-numeric entries")
            elif any(value < 0 or value > 1 for value in values):
                _ignore_image_decl("sigmas", values, "entries outside [0, 1]")
            elif any(values[i] < values[i + 1] for i in range(len(values) - 1)):
                _ignore_image_decl("sigmas", values, "schedule must be non-increasing")
            else:
                result["sigmas"] = values

    if caps.get("max_reference_images") is not None:
        limit = _as_int(caps.get("max_reference_images"))
        if limit is None:
            _ignore_image_decl("max_reference_images", caps.get("max_reference_images"), "not an integer")
        elif limit <= 0:
            _ignore_image_decl("max_reference_images", limit, "non-positive value")
        else:
            result["max_reference_images"] = limit

    if caps.get("size_alignment") is not None:
        alignment = _as_int(caps.get("size_alignment"))
        if alignment is None:
            _ignore_image_decl("size_alignment", caps.get("size_alignment"), "not an integer")
        elif alignment <= 0 or alignment & (alignment - 1):
            _ignore_image_decl("size_alignment", alignment, "must be a positive power of two")
        else:
            result["size_alignment"] = alignment

    if "turbo" in caps:
        if isinstance(caps.get("turbo"), bool):
            if caps["turbo"]:
                result["turbo"] = True
        else:
            _ignore_image_decl("turbo", caps.get("turbo"), "must be a boolean")

    return result


def filter_image_decl_keys(caps: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """供注册表使用：只保留合法声明项（非法项已被 parse_image_decl 记录并丢弃）。"""
    return parse_image_decl(caps)


class ModelNotRegisteredError(RuntimeError):
    """模型既不在内置注册表、也不在自定义模型列表。"""

    def __init__(self, model: str):
        super().__init__(f"模型 {model} 未注册（可在设置页注册为自定义模型，或检查模型名称）")
        self.model = model


_IMAGE_SIZE_MAP: Dict[str, Dict[str, str]] = {
    "16:9": {"720P": "1280*720", "1080P": "1920*1080", "2K": "2560*1440", "4K": "3840*2160"},
    "9:16": {"720P": "720*1280", "1080P": "1080*1920", "2K": "1440*2560", "4K": "2160*3840"},
    "4:3": {"720P": "960*720", "1080P": "1440*1080", "2K": "2560*1920", "4K": "3840*2880"},
    "3:4": {"720P": "720*960", "1080P": "1080*1440", "2K": "1920*2560", "4K": "2880*3840"},
    "1:1": {"720P": "720*720", "1080P": "1080*1080", "2K": "2560*2560", "4K": "3840*3840"},
}

_VIDEO_SIZE_MAP: Dict[str, Dict[str, str]] = {
    # 适配 Pika-H3-Flex 模型：480P/768P 与 11 种画幅的尺寸取自打包分辨率桶
    # （Pika-H3-Flex src/pika_h3/core/buckets.yaml）；720P/1080P 保留给其他模型。
    "21:9": {"480P": "960x416", "768P": "1536x672", "720P": "1680x720", "1080P": "2520x1080"},
    "16:9": {
        "480P": "832x480",
        "768P": "1344x768",
        "720P": "1280x720",
        "1080P": "1920x1080",
        "2K": "2560x1440",
        "4K": "3840x2160",
    },
    "3:2": {"480P": "704x480", "768P": "1152x768", "720P": "1080x720", "1080P": "1620x1080"},
    "4:3": {"480P": "640x480", "768P": "1024x768", "720P": "960x720", "1080P": "1440x1080"},
    "5:4": {"480P": "608x480", "768P": "960x768", "720P": "900x720", "1080P": "1350x1080"},
    "1:1": {"480P": "480x480", "768P": "768x768", "720P": "720x720", "1080P": "1080x1080"},
    "4:5": {"480P": "480x608", "768P": "768x960", "720P": "720x900", "1080P": "1080x1350"},
    "3:4": {"480P": "480x640", "768P": "768x1024", "720P": "720x960", "1080P": "1080x1440"},
    "2:3": {"480P": "480x704", "768P": "768x1152", "720P": "720x1080", "1080P": "1080x1620"},
    "9:16": {
        "480P": "480x832",
        "768P": "768x1344",
        "720P": "720x1280",
        "1080P": "1080x1920",
        "2K": "1440x2560",
        "4K": "2160x3840",
    },
    "9:21": {"480P": "416x960", "768P": "672x1536", "720P": "720x1680", "1080P": "1080x2520"},
}

_SIZE_PATTERN = re.compile(r"^\d+[x*]\d+$")

# 模型级错误标记：鉴权失败 / 模型不存在 / 连接失败 / 超时等
_MODEL_UNAVAILABLE_MARKERS = (
    "401",
    "403",
    "unauthorized",
    "forbidden",
    "authentication",
    "api key",
    "invalid key",
    "no permission",
    "insufficient",
    "认证",
    "鉴权",
    "密钥",
    "model not found",
    "model_not_found",
    "model does not exist",
    "unknown model",
    "模型不存在",
    "connection",
    "connect error",
    "refused",
    "timed out",
    "timeout",
    "time out",
    "name resolution",
    "无法连接",
    "连接失败",
    "连接超时",
    "连接被拒",
)


def image_size(video_ratio: str, resolution: str) -> str:
    """ratio + resolution → 图像尺寸（`W*H`）；支持直接传入 `WxH`/`W*H`。"""
    if isinstance(resolution, str) and _SIZE_PATTERN.match(resolution):
        return resolution.replace("x", "*")
    ratio_map = _IMAGE_SIZE_MAP.get(video_ratio or "", _IMAGE_SIZE_MAP["16:9"])
    return ratio_map.get(resolution or "", "1920*1080")


def video_size(video_ratio: str, resolution: Optional[str]) -> str:
    """ratio + resolution → 视频尺寸（`WxH`）；支持直接传入 `WxH`/`W*H`。"""
    if isinstance(resolution, str) and _SIZE_PATTERN.match(resolution):
        return resolution.replace("*", "x")
    ratio_map = _VIDEO_SIZE_MAP.get(video_ratio or "", _VIDEO_SIZE_MAP["16:9"])
    return ratio_map.get((resolution or "768P").upper(), "1344x768")


def video_dimensions(video_ratio: str, resolution: Optional[str]) -> tuple:
    """ratio + resolution → (width, height) 数值；供需要独立宽高字段的协议使用。"""
    width_str, height_str = video_size(video_ratio, resolution).split("x", 1)
    return int(width_str), int(height_str)


def normalize_base_url(base_url: str) -> str:
    return str(base_url or "").strip().rstrip("/")


def make_http_client(
    base_url: str,
    api_key: str = "",
    timeout: float = DEFAULT_HTTP_TIMEOUT,
    proxy: str = "",
) -> httpx.Client:
    """创建 httpx 客户端；`api_key` 为空时不发送 Authorization 头（兼容零鉴权本地服务）。"""
    headers: Dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    # 连接阶段独立短超时：目标不可达（地址写错/服务未启动等）时快速失败，
    # 避免连接挂起占满整个读取超时（生成类服务常见 600s）而长期阻塞工作流。
    connect_timeout = min(15.0, float(timeout))
    kwargs: Dict[str, Any] = {
        "base_url": normalize_base_url(base_url),
        "headers": headers,
        "timeout": httpx.Timeout(timeout, connect=connect_timeout),
    }
    if proxy:
        try:
            return httpx.Client(proxy=proxy, **kwargs)
        except TypeError:  # 兼容旧版 httpx
            kwargs["proxies"] = proxy
    return httpx.Client(**kwargs)


def guess_mime_type(path: str) -> str:
    mime, _ = mimetypes.guess_type(path or "")
    return mime or "application/octet-stream"


def to_data_url(path_or_url: str, default_mime: str = "image/png") -> str:
    """本地路径 → data URL；已是 http(s)/data URL 则原样返回。"""
    value = str(path_or_url or "")
    if value.startswith(("http://", "https://", "data:")):
        return value
    local_path = value
    if local_path.startswith("file://"):
        local_path = local_path[len("file://"):]
        if re.match(r"^/[A-Za-z]:", local_path):
            local_path = local_path[1:]
    with open(local_path, "rb") as f:
        payload = base64.b64encode(f.read()).decode("ascii")
    return f"data:{guess_mime_type(local_path) or default_mime};base64,{payload}"


def resolve_custom_meta(model: str) -> Dict[str, Any]:
    """解析自定义模型条目；非自定义（内置/未注册）时抛出 ModelNotRegisteredError。"""
    from models.config_model import resolve_model_entry

    kind, metadata = resolve_model_entry(model)
    if kind != "custom":
        raise ModelNotRegisteredError(model)
    return metadata


def classify_model_unavailable(exc: Exception) -> bool:
    """模型级错误识别：鉴权失败 / 模型不存在 / 连接失败 / 超时 → True。"""
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code if exc.response is not None else 0
        if status in (401, 403):
            return True
        if status == 404 and "model" in str(exc).lower():
            return True
    if isinstance(
        exc,
        (
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.ReadTimeout,
            httpx.WriteTimeout,
            httpx.PoolTimeout,
            httpx.TimeoutException,
            httpx.ProxyError,
        ),
    ):
        return True
    message = str(exc).lower()
    return any(marker in message for marker in _MODEL_UNAVAILABLE_MARKERS)


def connection_hint(exc: Exception, base_url: str) -> str:
    """连接类失败且目标为回环地址时，提示 Docker 容器网络的典型陷阱。"""
    if not isinstance(
        exc,
        (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.TimeoutException, httpx.ProxyError),
    ):
        return ""
    lowered = str(base_url or "").lower()
    if any(host in lowered for host in ("127.0.0.1", "localhost", "::1")):
        return "（提示：后端运行在 Docker 容器中时，容器内的 127.0.0.1/localhost 指向容器自身，请改用宿主机局域网 IP）"
    return ""


def build_custom_client_kwargs(meta: Dict[str, Any], timeout: float = DEFAULT_HTTP_TIMEOUT) -> Dict[str, Any]:
    """根据注册表条目组装 httpx 客户端参数（含供应商代理）。"""
    provider_key = str(meta.get("provider") or "")
    return {
        "base_url": meta.get("base_url", ""),
        "api_key": meta.get("api_key", ""),
        "timeout": timeout,
        "proxy": Config.provider_proxy(provider_key) if provider_key else "",
    }