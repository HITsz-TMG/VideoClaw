"""自定义视频客户端：OpenAI Videos 风格异步任务（openai / vllm-omni / sglang）。

三段式时序：POST 创建任务（multipart 为主形态，多图字段按候选回退）→ 轮询
`GET /v1/videos/{id}`（失败回退列表）→ `GET /v1/videos/{id}/content` 下载为 mp4。
支持文生视频 / 首帧生视频（input_reference）/ 首尾帧（last_frame 等候选字段）/ 参考图
（多图字段候选）；与内置 VideoClient 约定一致：内容写入 `save_path` 并返回远端标识；
轮询有超时上限；失败时尽力取消任务。
"""

import hashlib
import json
import logging
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

models_dir = os.path.dirname(os.path.abspath(__file__))
backend_dir = os.path.dirname(models_dir)
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

import httpx  # noqa: E402 - sys.path 引导后导入

from api.media_paths import remote_media_kind  # noqa: E402 - sys.path 引导后导入
from config import Config  # noqa: E402 - sys.path 引导后导入
from core.video_job_lifecycle import (  # noqa: E402 - sys.path 引导后导入
    SUBMIT_UNKNOWN,
    classify_submit_exception,
)
from models.custom_common import (  # noqa: E402 - sys.path 引导后导入
    DEFAULT_VIDEO_POLL_INTERVAL,
    RETRYABLE_STATUS_CODES,
    VIDEO_JOB_FAILURE_STATES,
    VIDEO_JOB_SUCCESS_STATES,
    TaskDeclarationError,
    TaskNotSupportedError,
    build_custom_client_kwargs,
    connection_hint,
    frame_as_reference_enabled,
    guess_mime_type,
    make_http_client,
    parse_task_decl,
    video_dimensions,
    video_size,
)

logger = logging.getLogger(__name__)


class VideoSubmissionUnknown(RuntimeError):
    """提交结果未知（可能已被远端受理）；禁止换创建形态重发。"""


class VideoSubmissionRejected(RuntimeError):
    """明确的 4xx 拒绝：服务端证明未受理，可安全释放槽位。"""

    def __init__(self, message: str, *, status_code: int = 0) -> None:
        super().__init__(message)
        self.status_code = int(status_code or 0)


_FORM_LABELS = {
    "http://": "http",
    "https://": "https",
    "data:": "data",
    "oss://": "oss",
}

# 协议能力矩阵：参考输入支持哪些远程形态（local 恒支持，不列入）。
# sglang 仅图片参考的 http(s) 经真机确认可作 conditions[].uri；视频条件 type 语义未取证，
# 远程视频参考一律前置拒绝，不得以 type:image 下发。
_VIDEO_REFERENCE_FORMS = {
    "sglang": {"image": {"http", "https"}, "video": set()},
    "vllm-omni": {"image": set(), "video": set()},
    "openai": {"image": set(), "video": set()},
}


def _reference_form(value: str) -> str:
    """参考输入形态：local / http / https / data / oss。"""
    kind = remote_media_kind(value)
    return _FORM_LABELS.get(kind, "local") if kind else "local"


class CustomVideoClient:
    """自定义文生视频/图生视频客户端（协议差异在内部适配）。"""

    def __init__(
        self,
        meta: Dict[str, Any],
        poll_interval: float = DEFAULT_VIDEO_POLL_INTERVAL,
        poll_timeout: Optional[float] = None,
        timeout: Optional[float] = None,
        adjustments: Optional[List[str]] = None,
    ):
        self._meta = meta
        self._model = str(meta.get("request_model") or meta.get("id") or "")
        self._protocol = str(meta.get("protocol") or "")
        # vLLM-Omni 默认异步；只有显式 sync 才走池外同步排障路径。
        self._api_mode = str(
            meta.get("video_api_mode")
            or ("async" if self._protocol == "vllm-omni" else "")
        ).strip().lower()
        self._base_url = str(meta.get("base_url") or "")
        self._poll_interval = poll_interval
        # 生成与轮询超时：默认取 Config.TIMEOUT_VIDEO（.env VC_TIMEOUT_VIDEO，缺省 3 小时）
        resolved_timeout = float(timeout if timeout is not None else Config.TIMEOUT_VIDEO)
        self._poll_timeout = float(poll_timeout if poll_timeout is not None else Config.TIMEOUT_VIDEO)
        # 参数夹取/忽略记录：外部传入列表时同步写入（供 API 响应透出），否则仅内部收集
        self._adjustments = adjustments if adjustments is not None else []
        self._managed = bool(meta.get("managed"))
        self._client = make_http_client(**build_custom_client_kwargs(meta, timeout=resolved_timeout))

    # 与内置 VideoClient.generate_video 保持签名/约定一致（调用方零改动）
    def generate_video(
        self,
        prompt: str,
        image_path: Optional[str],
        save_path: str,
        model: str = "",
        duration: int = 5,
        shot_type: str = "multi",
        sound: str = "",
        video_ratio: str = "16:9",
        resolution: Optional[str] = None,
        last_image_path: Optional[str] = None,
        first_clip_path: Optional[str] = None,
        reference_image_path: Optional[str] = None,
        reference_image_paths: Optional[List[str]] = None,
        reference_video_paths: Optional[List[str]] = None,
        reference_audio_path: Optional[str] = None,
        audio_reference_url: Optional[str] = None,
        audio_path: Optional[str] = None,
        negative_prompt: Optional[str] = None,
        prompt_extend: Optional[bool] = None,
        watermark: Optional[bool] = None,
        seed: Optional[int] = None,
        mode: str = "pro",
        cfg_scale: float = 0.5,
        generate_audio: Optional[bool] = None,
        audio: Optional[bool] = None,
        fps: Optional[int] = None,
        short_edge: Optional[int] = None,
        dispatch_grant: Any = None,
        dispatch_job_id: Optional[str] = None,
        **_ignored: Any,
    ) -> str:
        """生成视频：写入 save_path 并返回远端标识（视频 URL/任务下载地址）。

        统一参数：duration（秒）、video_ratio、resolution、fps（可选）、short_edge（可选）。
        fps/short_edge 为高级参数：仅在显式提供或模型能力声明触发时注入协议字段；
        缺省时请求与既有实现完全一致（向后兼容）。
        """
        if self._managed:
            self._require_managed_grant(dispatch_grant, dispatch_job_id=dispatch_job_id)
            if self._api_mode == "sync":
                # 受管实例固定 async；改 sync 必须先排空并退出池，不能靠一次请求降级。
                raise RuntimeError(
                    "受管视频实例不允许 sync 协议；请改回 async 并重新完成资格验证"
                )
        prepared = self._prepare_request(
            prompt=prompt,
            image_path=image_path,
            last_image_path=last_image_path,
            reference_image_paths=reference_image_paths,
            reference_video_paths=reference_video_paths,
            audio_reference_url=audio_reference_url,
            duration=duration,
            video_ratio=video_ratio,
            resolution=resolution,
            fps=fps,
            short_edge=short_edge,
        )
        prompt = prepared["prompt"]
        image_path = prepared["image_path"]
        last_image_path = prepared["last_image_path"]
        reference_image_paths = prepared["reference_image_paths"]
        reference_video_paths = prepared["reference_video_paths"]
        audio_reference = prepared["audio_reference"]
        size = prepared["size"]
        duration = prepared["duration"]
        protocol_fields = prepared["protocol_fields"]
        json_fields = prepared["json_fields"]
        drop_size = prepared["drop_size"]
        # vllm-omni：默认异步；仅显式 sync 才尝试 /videos/sync（池外排障）。
        # 只有 404/405 或连接阶段明确未发出才允许回退 async；读超时/断连/5xx
        # 属于未知提交，必须直接失败，不能再 POST 一个异步任务。
        if self._protocol == "vllm-omni" and self._api_mode == "sync":
            sync_error = self._try_sync_generate(
                prompt=prompt,
                image_path=image_path,
                last_image_path=last_image_path,
                reference_image_paths=reference_image_paths,
                reference_video_paths=reference_video_paths,
                audio_reference=audio_reference,
                size=size,
                duration=duration,
                negative_prompt=negative_prompt,
                seed=seed,
                save_path=save_path,
                protocol_fields=protocol_fields,
                drop_size=drop_size,
            )
            if sync_error is None:
                return self._sync_remote_identifier(save_path)
            logger.info("vllm-omni sync unavailable (%s); falling back to async job flow", sync_error)
        job = self._create_job(
            prompt=prompt,
            image_path=image_path,
            last_image_path=last_image_path,
            reference_image_paths=reference_image_paths,
            reference_video_paths=reference_video_paths,
            audio_reference=audio_reference,
            size=size,
            duration=duration,
            negative_prompt=negative_prompt,
            seed=seed,
            protocol_fields=protocol_fields,
            json_fields=json_fields,
            drop_size=drop_size,
        )
        job_id = self._extract_job_id(job)
        logger.info(
            "Custom video job created: protocol=%s model=%s job=%s size=%s duration=%ss",
            self._protocol,
            self._model,
            job_id,
            size,
            duration,
        )
        try:
            final = self._wait_for_job(job_id)
        except Exception:
            self._cancel_job(job_id)  # 尽力取消，避免遗留任务
            raise
        remote_url = self._extract_remote_url(job_id, final) or self._content_endpoint(job_id)
        self._download_content(job_id, save_path, remote_url)
        return remote_url

    # ── 异步生命周期公开入口（调度器只经这些方法操作远端） ──

    def submit_job(
        self,
        *,
        dispatch_grant: Any = None,
        dispatch_job_id: Optional[str] = None,
        prompt: str,
        image_path: Optional[str] = None,
        save_path: Optional[str] = None,
        last_image_path: Optional[str] = None,
        reference_image_paths: Optional[List[str]] = None,
        reference_video_paths: Optional[List[str]] = None,
        reference_audio_path: Optional[str] = None,
        audio_reference_url: Optional[str] = None,
        audio_path: Optional[str] = None,
        negative_prompt: Optional[str] = None,
        seed: Optional[int] = None,
        duration: int = 5,
        video_ratio: str = "16:9",
        resolution: Optional[str] = None,
        fps: Optional[int] = None,
        short_edge: Optional[int] = None,
        **legacy: Any,
    ) -> Dict[str, Any]:
        """受管实例的异步提交：与 generate_video 共用参数/媒体映射后再创建任务。

        ``save_path`` 仅为调用方签名对称保留；下载阶段由 download_job 使用。
        未声明的旧单数字段（如 reference_image_path）按“忽略”处理，不参与
        异步准备；调用方应迁移到 reference_image_paths。
        """
        if legacy:
            logger.warning(
                "submit_job ignored legacy fields: %s", sorted(legacy)
            )
        self._require_managed_grant(dispatch_grant, dispatch_job_id=dispatch_job_id)
        prepared = self._prepare_request(
            prompt=prompt,
            image_path=image_path,
            last_image_path=last_image_path,
            reference_image_paths=reference_image_paths,
            reference_video_paths=reference_video_paths,
            audio_reference_url=audio_reference_url,
            duration=duration,
            video_ratio=video_ratio,
            resolution=resolution,
            fps=fps,
            short_edge=short_edge,
        )
        return self._create_job(
            prompt=prepared["prompt"],
            image_path=prepared["image_path"],
            last_image_path=prepared["last_image_path"],
            reference_image_paths=prepared["reference_image_paths"],
            reference_video_paths=prepared["reference_video_paths"],
            audio_reference=prepared["audio_reference"],
            size=prepared["size"],
            duration=prepared["duration"],
            negative_prompt=negative_prompt,
            seed=seed,
            protocol_fields=prepared["protocol_fields"],
            json_fields=prepared["json_fields"],
            drop_size=prepared["drop_size"],
        )

    def _require_managed_grant(
        self, dispatch_grant: Any, *, dispatch_job_id: Optional[str] = None
    ) -> None:
        if not self._managed:
            return
        from core.video_generation_service import GrantError, default_grant_service

        job_id = str(self._meta.get("dispatch_job_id") or "")
        if not job_id:
            raise GrantError("受管客户端缺少 dispatch_job_id，不能只凭实例配置发送")
        if not dispatch_job_id:
            raise GrantError("受管调用缺少 attempt/job 标识，不能由 grant 自填")
        if str(dispatch_job_id) != job_id:
            raise GrantError("调度作业与 attempt 记录不一致，拒绝发送")
        default_grant_service().require(
            dispatch_grant,
            job_id=job_id,
            instance_id=str(self._meta.get("managed_instance_id") or ""),
            resource_key=str(self._meta.get("managed_resource_key") or ""),
        )

    def get_job(self, job_id: str) -> Dict[str, Any]:
        return self._get_job(job_id)

    def download_job(self, job_id: str, save_path: str, remote_url: str = "") -> None:
        self._download_content(job_id, save_path, remote_url)

    def cancel_job(self, job_id: str) -> None:
        self._cancel_job(job_id)

    # ── 参数准备（generate_video / submit_job 共用） ──

    def _prepare_request(
        self,
        *,
        prompt: str,
        image_path: Optional[str],
        last_image_path: Optional[str],
        reference_image_paths: Optional[List[str]],
        reference_video_paths: Optional[List[str]] = None,
        audio_reference_url: Optional[str] = None,
        duration: int = 5,
        video_ratio: str = "16:9",
        resolution: Optional[str] = None,
        fps: Optional[int] = None,
        short_edge: Optional[int] = None,
    ) -> Dict[str, Any]:
        """统一参数/媒体映射：同步包装与异步 submit 共用同一份准备结果。"""
        duration = self._clamp_duration(duration)
        # 参考输入按协议能力矩阵前置分流：不支持远程形态时在任何 open()/HTTP 前失败
        self._assert_reference_support(
            image_path, last_image_path, reference_image_paths, reference_video_paths
        )
        # 服务实例可能只加载单个 DiT partition（vllm-omni `--task-type fl2va|ref2va`）：
        # 按能力声明的支持任务收敛输入布局，避免 task 与 partition 不符被服务端 500 拒绝
        image_path, last_image_path, reference_image_paths = self._align_task_to_partitions(
            image_path, last_image_path, reference_image_paths, reference_video_paths
        )
        size = video_size(video_ratio, resolution)
        # 音频参考 → vllm-omni 的 audio_reference 表单字段（URL 形态，D1）
        audio_reference = self._audio_reference_field(audio_reference_url)
        # 统一参数 → 协议字段（单点映射构造器，防多链路漂移）
        protocol_fields, json_fields, drop_size = self._map_protocol_params(
            duration=duration,
            video_ratio=video_ratio,
            resolution=resolution,
            fps=fps,
            short_edge=short_edge,
            has_image=bool(image_path or last_image_path or reference_image_paths),
        )
        return {
            "prompt": prompt,
            "image_path": image_path,
            "last_image_path": last_image_path,
            "reference_image_paths": reference_image_paths,
            "reference_video_paths": reference_video_paths,
            "audio_reference": audio_reference,
            "size": size,
            "duration": duration,
            "protocol_fields": protocol_fields,
            "json_fields": json_fields,
            "drop_size": drop_size,
        }

    @staticmethod
    def _sync_remote_identifier(save_path: str) -> str:
        """vllm-omni sync 直出成功后的本地标识（M2）。

        同步直出已一次写入完整字节、无远端可重取地址，因此不返回指向 POST 端点的伪 URL；
        以内容摘要构成可解释的本地标识 `sync://<sha1>`（读取失败时退回文件名）。
        """
        try:
            digest = hashlib.sha1()
            with open(save_path, "rb") as handle:
                for chunk in iter(lambda: handle.read(65536), b""):
                    digest.update(chunk)
            return f"sync://{digest.hexdigest()[:16]}"
        except OSError:
            return f"sync://{os.path.basename(save_path)}"

    def _capabilities(self) -> Dict[str, Any]:
        caps = self._meta.get("capabilities")
        return caps if isinstance(caps, dict) else {}

    def _record_adjustment(self, message: str) -> None:
        """记录参数夹取/忽略事实：写入日志与 adjustments 列表（可用时随响应透出）。"""
        logger.info("Custom video param adjusted: model=%s %s", self._model, message)
        if message not in self._adjustments:
            self._adjustments.append(message)

    def _clamp_duration(self, duration: int) -> int:
        """按模型 capabilities.duration{min,max} 夹取时长（统一入口，单点实现）。"""
        contract = self._capabilities().get("duration") or {}
        try:
            minimum = int(contract.get("min", 1))
            maximum = int(contract.get("max", duration))
        except (TypeError, ValueError):
            minimum, maximum = 1, duration
        if maximum < minimum:
            maximum = minimum
        clamped = min(max(int(duration), minimum), maximum)
        if clamped != int(duration):
            self._record_adjustment(
                f"duration {duration}s -> {clamped}s（模型能力范围 {minimum}-{maximum}s）"
            )
        return clamped

    def _resolve_fps(self, fps: Optional[int]) -> Optional[int]:
        """解析 fps 注入值：模型声明 fps 支持列表时夹取到最近支持值；未声明则不注入。"""
        if fps is None:
            return None
        try:
            requested = int(fps)
        except (TypeError, ValueError):
            return None
        supported_raw = self._capabilities().get("fps")
        if not isinstance(supported_raw, (list, tuple)) or not supported_raw:
            # 模型未声明 fps 支持：沿用服务端默认，不注入字段（记录忽略事实）
            self._record_adjustment(f"fps {requested} 已忽略（模型未声明 fps 支持）")
            return None
        supported: List[int] = []
        for value in supported_raw:
            try:
                supported.append(int(value))
            except (TypeError, ValueError):
                continue
        if not supported:
            self._record_adjustment(f"fps {requested} 已忽略（模型 fps 声明无效）")
            return None
        if requested in supported:
            return requested
        nearest = min(supported, key=lambda value: (abs(value - requested), value))
        self._record_adjustment(f"fps {requested} -> {nearest}（模型支持 {supported}）")
        return nearest

    def _short_edge_value(self, short_edge: Optional[int]) -> Optional[int]:
        """解析 short_edge 注入值：优先模型声明值，用户显式值仅在未声明时生效；均无则 None。"""
        declared_raw = self._capabilities().get("short_edge")
        try:
            declared = int(declared_raw) if declared_raw else None
        except (TypeError, ValueError):
            declared = None
        try:
            requested = int(short_edge) if short_edge is not None else None
        except (TypeError, ValueError):
            requested = None
        if declared is not None:
            if requested is not None and requested != declared:
                self._record_adjustment(
                    f"short_edge {requested} -> {declared}（模型声明值）"
                )
            return declared
        return requested

    def _map_protocol_params(
        self,
        duration: int,
        video_ratio: str,
        resolution: Optional[str],
        fps: Optional[int],
        short_edge: Optional[int],
        has_image: bool = False,
    ) -> Tuple[Dict[str, str], Dict[str, Any], bool]:
        """统一参数 → 协议字段（单点映射构造器，D1 映射矩阵）。

        返回 (protocol_fields, json_fields, drop_size)：
        - protocol_fields：标量字段（multipart / JSON 编码通用）；
        - json_fields：结构化字段（JSON 编码原样下发；multipart 序列化为 JSON 字符串）；
        - drop_size：True 时不下发 size，改用协议标准宽高字段避免冲突（D2）。
        兼容策略（D5）：未显式提供 fps/short_edge 且模型未声明 short_edge 时返回空，
        请求与既有实现完全一致。时长由同一 clamped 值派生（extra_params.duration /
        seconds / target.duration_seconds 一致，D3）。
        """
        protocol_fields: Dict[str, str] = {}
        json_fields: Dict[str, Any] = {}
        drop_size = False
        sampling = self._sampling_decl()
        steps = sampling.get("num_inference_steps")
        flow_shift = sampling.get("flow_shift")
        audio_shift = sampling.get("audio_flow_shift")
        if sampling.get("fast_h3") and (flow_shift is not None or audio_shift is not None):
            # FastH3 用自己的 sigma 阶梯，手册明确要求不传 flow_shift / audio_flow_shift
            logger.info("flow_shift/audio_flow_shift dropped for FastH3 artifact (adapter owns the sigma ladder)")
            flow_shift = None
            audio_shift = None
        if self._protocol == "vllm-omni":
            fps_value = self._resolve_fps(fps)
            short_edge_value = self._short_edge_value(short_edge)
            if short_edge_value is not None:
                # 模型声明 short_edge（或用户显式指定）→ short_edge + aspect_ratio
                protocol_fields["short_edge"] = str(short_edge_value)
                protocol_fields["aspect_ratio"] = video_ratio or "16:9"
                drop_size = True
            elif fps_value is not None or short_edge is not None:
                # 用户显式设置高级参数 → 由 ratio+resolution 推导 width/height
                width, height = video_dimensions(video_ratio, resolution)
                protocol_fields["width"] = str(width)
                protocol_fields["height"] = str(height)
                drop_size = True
            if fps_value is not None:
                protocol_fields["fps"] = str(fps_value)
            # 调度参数：vllm-omni 为顶层表单字段（audio_flow_shift 例外，归入 extra_params）
            if steps is not None:
                protocol_fields["num_inference_steps"] = str(int(steps))
            if flow_shift is not None:
                protocol_fields["flow_shift"] = self._fmt_scalar(flow_shift)
        elif self._protocol == "sglang":
            # MiniMax-H3 服务端将 target 视为必填对象（缺失即 400），因此无条件注入
            target = self._sglang_target(duration, video_ratio, short_edge, resolution, has_image)
            json_fields["target"] = target
            # 调度参数：sglang 三者均为 JSON 顶层字段
            if steps is not None:
                json_fields["num_inference_steps"] = int(steps)
            if flow_shift is not None:
                json_fields["flow_shift"] = flow_shift
            if audio_shift is not None:
                json_fields["audio_flow_shift"] = audio_shift
        # openai 兼容：沿用 size/seconds，不注入新字段
        return protocol_fields, json_fields, drop_size

    def _sglang_target(
        self,
        duration: int,
        video_ratio: str,
        short_edge: Optional[int],
        resolution: Optional[str],
        has_image: bool = False,
    ) -> Dict[str, Any]:
        """sglang 官方 cookbook 的 target 结构：short_edge/aspect_ratio/duration_seconds。

        short_edge 优先取模型声明/用户显式值，否则由 ratio+resolution 推导的短边兜底
        （服务端必填，不可省略）；aspect_ratio 在有参考图时用 auto（服务端按帧推导）。
        duration_seconds 与顶层 seconds 由同一 clamped duration 派生，保证一致（D3）。
        """
        short_edge_value = self._short_edge_value(short_edge)
        if short_edge_value is None:
            try:
                width_str, height_str = video_size(video_ratio, resolution).split("x", 1)
                short_edge_value = min(int(width_str), int(height_str))
            except (ValueError, AttributeError):
                short_edge_value = 768
        return {
            "short_edge": int(short_edge_value),
            "aspect_ratio": "auto" if has_image else (video_ratio or "16:9"),
            "duration_seconds": int(duration),
        }

    def _audio_reference_field(self, audio_reference_url: Optional[str]) -> Optional[str]:
        """音频参考 → vllm-omni 的 audio_reference 表单字段（JSON 字符串，含 audio_url）。

        audio_url 接受 HTTP(S) URL 或 data: URL（MiniMax-H3 recipes）；
        非 vllm-omni 协议不支持媒体参考字段：显式记录忽略事实，绝不静默丢弃（D4）。
        """
        if not audio_reference_url:
            return None
        if self._protocol != "vllm-omni":
            self._record_adjustment("audio_reference 已忽略（协议不支持音频参考）")
            return None
        return json.dumps({"audio_url": audio_reference_url})

    def _task_declaration(self) -> Tuple[str, List[str]]:
        """`capabilities.tasks` 的三态解析（与阶段预检共用 custom_common.parse_task_decl）。"""
        return parse_task_decl(self._capabilities())

    def _supported_tasks(self) -> List[str]:
        """模型声明的本服务实例支持的任务集合（capabilities.tasks，对应推理服务的 --task-type partition）。

        未声明返回空；声明存在但全非法属配置错误，明确报错而不是退化为“未声明”。
        生成路径已改为直接消费 `_task_declaration()` 的三态；本方法供配置自检脚本与测试使用。
        """
        state, tasks = self._task_declaration()
        if state == "invalid":
            raise TaskDeclarationError(self._tasks_invalid_message())
        return tasks

    def _task_mismatch_message(self, task: str, supported: List[str]) -> str:
        """任务与分区不匹配的可操作错误文案（三条路径，见 video-parameter-mapping）。"""
        return (
            f"自定义视频模型 {self._meta.get('id')} 任务类型与服务实例不匹配："
            f"当前请求为 {task}，而该服务声明仅支持 {'/'.join(supported)}。"
            "请任选其一处理：① 修正模型 capabilities.tasks（对应推理服务的 --task-type）；"
            "② 改选与实例匹配的生成方式或其他视频模型（含媒体请求不会静默去掉图片生成）；"
            "③ 若要以参考图语义使用首/尾帧图，在模型 capabilities 显式声明 allow_frame_as_reference: true"
        )

    def _tasks_invalid_message(self) -> str:
        """tasks 声明存在但全部非法的配置错误文案（独立 error_code=tasks_invalid）。"""
        raw = self._capabilities().get("tasks")
        return (
            f"自定义视频模型 {self._meta.get('id')} 的 capabilities.tasks 声明无效："
            f"解析后没有任何合法值（当前声明：{raw!r}），合法取值为 t2va / fl2va / ref2va。"
            "请修正该声明后重试；字段存在但全非法不会被当作未声明而放行"
        )

    def _align_task_to_partitions(
        self,
        image_path: Optional[str],
        last_image_path: Optional[str],
        reference_image_paths: Optional[List[str]],
        reference_video_paths: Optional[List[str]],
    ) -> Tuple[Optional[str], Optional[str], Optional[List[str]]]:
        """按声明的支持任务收敛输入布局（video-parameter-mapping: 任务类型与服务实例对齐）。

        - 未声明 tasks：零改动（向后兼容）；
        - 声明存在但全非法：按配置错误拒绝（tasks_invalid），MUST NOT 当作未声明放行；
        - 推断 task 不在声明集合内：默认明确失败；仅当模型显式声明
          allow_frame_as_reference=true 且集合含 ref2va 时才降级为首/尾帧图并入参考图
          （图在前、保持传入顺序，并记录调整）；
        - task 本来就是 ref2va 时，首/尾帧图并入参考图属字段归一，不因本变更被拒绝。
        """
        state, supported = self._task_declaration()
        if state == "missing":
            return image_path, last_image_path, reference_image_paths
        if state == "invalid":
            raise TaskDeclarationError(self._tasks_invalid_message())
        refs = self._media_reference_paths(reference_image_paths, reference_video_paths)
        task = self._task_for_input(image_path, last_image_path, refs)
        target_task = task if task in supported else None
        if target_task is None:
            # 显式授权的降级：只解决任务与分区匹配，不改变上游提示词结构（design D6）
            has_media = bool(image_path or last_image_path or refs)
            if has_media and "ref2va" in supported and frame_as_reference_enabled(self._capabilities()):
                target_task = "ref2va"
                self._record_adjustment(
                    f"task {task} -> ref2va（模型显式声明 allow_frame_as_reference，"
                    "首/尾帧图改按参考图使用；提示词仍按当前生成方式生成）"
                )
            else:
                raise TaskNotSupportedError(self._task_mismatch_message(task, supported))
        # 最终走 ref2va 时把首/尾帧图统一并入参考图，避免与首帧字段混用导致服务端校验失败
        if target_task == "ref2va" and (image_path or last_image_path):
            if task == "ref2va":
                self._record_adjustment("首/尾帧图并入参考图下发（任务为 ref2va，不混用首帧字段）")
            frame_paths = [path for path in (image_path, last_image_path) if path]
            return None, None, frame_paths + list(reference_image_paths or [])
        return image_path, last_image_path, reference_image_paths

    def _media_reference_paths(
        self,
        reference_image_paths: Optional[List[str]],
        reference_video_paths: Optional[List[str]],
    ) -> List[str]:
        """媒体参考列表：图片参考在前、视频参考在后，按传入顺序合并（D2）。"""
        images = [path for path in (reference_image_paths or []) if path]
        videos = [path for path in (reference_video_paths or []) if path]
        return images + videos

    def _task_for_input(
        self,
        image_path: Optional[str],
        last_image_path: Optional[str],
        refs: List[str],
    ) -> str:
        """按输入推断 MiniMax-H3 的任务类型（t2va / fl2va / ref2va）。"""
        if refs:
            return "ref2va"
        if image_path or last_image_path:
            return "fl2va"  # 首帧 / 尾帧 / 首尾帧
        return "t2va"

    def _sampling_decl(self) -> Dict[str, Any]:
        """读取 capabilities 声明的调度参数（D6）；非法/非正值忽略并记录，不影响生成。"""
        caps = self._capabilities()
        result: Dict[str, Any] = {}
        casters = (("num_inference_steps", int), ("flow_shift", float), ("audio_flow_shift", float))
        for key, caster in casters:
            raw = caps.get(key)
            if raw is None or raw == "":
                continue
            try:
                value = caster(raw)
            except (TypeError, ValueError):
                logger.warning("capabilities.%s ignored: invalid value %r", key, raw)
                continue
            if value <= 0:
                logger.warning("capabilities.%s ignored: non-positive value %r", key, raw)
                continue
            result[key] = value
        result["fast_h3"] = bool(caps.get("fast_h3"))
        return result

    @staticmethod
    def _fmt_scalar(value: Any) -> str:
        """表单字段取值：整数值不带小数点（与手册示例 flow_shift=12 一致）。"""
        number = float(value)
        return str(int(number)) if number.is_integer() else str(number)

    def _extra_params(self, task: str, duration: int, frame_indices: Optional[List[int]] = None) -> str:
        """vllm-omni 的 extra_params 表单字段（JSON 字符串）。

        按手册形式，`audio_flow_shift` 归入 extra_params 而非顶层字段；FastH3 不携带调度偏移。
        """
        payload: Dict[str, Any] = {"task": task, "duration": float(duration)}
        if frame_indices:
            payload["frame_indices"] = frame_indices
        sampling = self._sampling_decl()
        if not sampling.get("fast_h3") and sampling.get("audio_flow_shift") is not None:
            payload["audio_flow_shift"] = float(sampling["audio_flow_shift"])
        return json.dumps(payload)

    def _assert_reference_support(
        self,
        image_path: Optional[str],
        last_image_path: Optional[str],
        reference_image_paths: Optional[List[str]],
        reference_video_paths: Optional[List[str]],
    ) -> None:
        """按协议能力矩阵前置拒绝不支持的远程参考形态（custom-adapter-remote-inputs）。"""
        forms = _VIDEO_REFERENCE_FORMS.get(self._protocol)
        if forms is None:
            return
        images = [p for p in [image_path, last_image_path, *(reference_image_paths or [])] if p]
        videos = [p for p in (reference_video_paths or []) if p]
        for value in images:
            form = _reference_form(value)
            if form == "local" or form in forms["image"]:
                continue
            if self._protocol == "sglang":
                raise ValueError(
                    f"自定义视频模型 {self._model}（sglang）不支持 {form} 形态的参考图输入；"
                    "请上传本地文件，或改用支持该形态的协议"
                )
            raise ValueError(
                f"自定义视频模型 {self._model}（{self._protocol}）不支持 URL 参考输入；"
                "请上传本地文件或改用支持 URL 引用的协议"
            )
        for value in videos:
            form = _reference_form(value)
            if form == "local" or form in forms["video"]:
                continue
            if self._protocol == "sglang":
                raise ValueError(
                    "当前未支持远程视频参考条件（conditions[].type 仅支持 image）；"
                    "请上传本地视频文件，或改用支持参考视频的协议"
                )
            raise ValueError(
                f"自定义视频模型 {self._model}（{self._protocol}）不支持 URL 参考输入；"
                "请上传本地文件或改用支持 URL 引用的协议"
            )

    def _file_uri(self, path: str) -> str:
        """将本地路径转为 file:// URI（sglang conditions 的服务端可见引用形态）。"""
        if path.startswith("file://"):
            return path
        return "file://" + os.path.abspath(path)

    def _reference_uris(self, path: str) -> List[str]:
        """推理服务端可见的引用候选：core 准备的 HTTP URI（受管对象预签名/暂存）优先，file:// 兜底。

        路径值由 core 物化并附带 `reference`（models.media_types.MediaReference）；本模块不查 DB/存储，
        也不再把 CODE_DIR 内的文件拼成裸 `/code/...` 网关 URL（缺身份参数会被网关拒绝）。
        """
        uris: List[str] = []
        if remote_media_kind(path):
            # 远程形态保留原始 URL，不拼接 file:// 伪 URI，形态数量为 1
            return [path]
        reference = getattr(path, "reference", None)
        if reference is not None:
            from models.media_types import HTTP_SCHEMES, scheme_of

            try:
                uris.extend(uri for uri in reference.candidates() if scheme_of(uri) in HTTP_SCHEMES)
            except Exception as exc:  # noqa: BLE001 - 候选准备失败时保留 file:// 形态
                logger.warning("reference uri candidates unavailable for %s: %s", path, exc)
        uris.append(self._file_uri(path))
        return list(dict.fromkeys(uris))

    def _reference_uri_at(self, path: str, index: int) -> str:
        """取第 index 种引用形态（超出则退化到最后一种兼容形态）。"""
        uris = self._reference_uris(path)
        return uris[min(max(index, 0), len(uris) - 1)]

    def _reference_uri_forms(self, sample_path: str) -> int:
        """可用引用形态数量（1=仅 file://，2=HTTP+file）。"""
        return len(self._reference_uris(sample_path))

    @staticmethod
    def _reference_hint(error_text: str) -> str:
        """服务端读不到引用资源时给可执行提示（跨机部署最常见的失败原因，不应让人猜）。"""
        lowered = (error_text or "").lower()
        markers = ("does not exist", "not a file", "no such file", "cannot open", "failed to fetch", "download")
        if not any(marker in lowered for marker in markers):
            return ""
        return (
            "；服务端无法读取引用的媒体资源（file:// 路径仅在同机或共享挂载下可用）。"
            "跨机部署请配置 .env 的 VC_STORAGE__PUBLIC_ENDPOINT 为推理服务可访问的对象存储地址，"
            "使参考图以预签名 HTTP URL 供推理服务拉取"
        )

    def _sglang_conditions_variant(
        self,
        image_path: Optional[str],
        last_image_path: Optional[str],
        refs: List[str],
        task: str,
        uri_index: int = 0,
    ) -> Tuple[str, List[Tuple[str, str]], Dict[str, Any]]:
        """sglang 官方 cookbook 形态（JSON + conditions，服务端可见 uri：HTTP 优先、file:// 兜底）。"""
        conditions: List[Dict[str, Any]] = []
        if refs:
            conditions = [
                {"type": "image", "uri": self._reference_uri_at(path, uri_index), "role": "reference"} for path in refs
            ]
        elif image_path and last_image_path:
            conditions = [
                {"type": "image", "uri": self._reference_uri_at(image_path, uri_index), "role": "keyframe", "frame_index": 0},
                {"type": "image", "uri": self._reference_uri_at(last_image_path, uri_index), "role": "keyframe", "frame_index": -1},
            ]
        elif last_image_path:
            conditions = [
                {"type": "image", "uri": self._reference_uri_at(last_image_path, uri_index), "role": "keyframe", "frame_index": -1}
            ]
        else:
            conditions = [
                {"type": "image", "uri": self._reference_uri_at(image_path or "", uri_index), "role": "keyframe", "frame_index": 0}
            ]
        return ("json", [], {"task": task, "conditions": conditions})

    def _image_file_specs(
        self,
        image_path: Optional[str],
        last_image_path: Optional[str],
        reference_image_paths: Optional[List[str]],
        reference_video_paths: Optional[List[str]] = None,
    ) -> List[List[Tuple[str, str]]]:
        """构造文件字段候选方案：每种方案为 [(字段名, 媒体路径), ...] 列表。

        按协议给出主形态优先、失败回退的候选：
        - vllm-omni（MiniMax-H3 recipes）：单文件 `input_reference`，多文件 `input_references` 重复；
          视频参考（mp4/quicktime/webm 等）与图片参考按顺序合并到同一序列（D2）
        - sglang（MiniMax-H3 cookbook）：顺序双帧用同名 `input_reference` 重复
        - openai 兼容：沿用常见字段命名回退
        """
        refs = self._media_reference_paths(reference_image_paths, reference_video_paths)
        if refs:
            specs: List[List[Tuple[str, str]]] = []
            if self._protocol == "vllm-omni":
                if len(refs) == 1:
                    specs.append([("input_reference", refs[0])])
                else:
                    specs.append([("input_references", path) for path in refs])
            specs.append([("input_reference", path) for path in refs])
            specs.append([("reference_images", path) for path in refs])
            specs.append([("image[]", path) for path in refs])
            return specs
        if image_path and last_image_path:
            specs = []
            if self._protocol == "vllm-omni":
                # H3 首尾帧：同名 input_references 重复 + extra_params.frame_indices=[0,-1]
                specs.append([("input_references", image_path), ("input_references", last_image_path)])
            if self._protocol == "sglang":
                # H3 顺序双帧：同名 input_reference 按序重复
                specs.append([("input_reference", image_path), ("input_reference", last_image_path)])
            specs.append([("input_reference", image_path), ("last_frame", last_image_path)])
            specs.append([("input_reference", image_path), ("last_image", last_image_path)])
            specs.append([("input_reference", image_path), ("tail_image", last_image_path)])
            specs.append([("input_reference", image_path), ("input_reference", last_image_path)])
            return specs
        if last_image_path and not image_path:
            # 仅尾帧（frame_index=-1）：单 input_reference + extra_params.frame_indices=[-1]
            return [[("input_reference", last_image_path)]]
        if image_path:
            return [[("input_reference", image_path)]]
        return [[]]

    def _create_variants(
        self,
        image_specs: List[List[Tuple[str, str]]],
        task: str,
        duration: int,
        tail_only: bool = False,
    ) -> List[Tuple[str, List[Tuple[str, str]], Dict[str, Any]]]:
        """返回 (编码, 文件字段方案, 附加表单字段) 尝试序列。

        协议差异：
        - vllm-omni：extra_params（task/duration/frame_indices）为首选形态，失败回退旧形态（保障兼容）
        - sglang：task 为 MiniMax-H3 必填（t2va/fl2va/ref2va）
        - openai：保持原始形态（无附加字段）
        - 含文件仅 multipart（JSON 无法携带文件，避免退化为“无图生成”）
        """
        variants: List[Tuple[str, List[Tuple[str, str]], Dict[str, Any]]] = []
        for field_spec in image_specs:
            if field_spec:
                if self._protocol == "vllm-omni":
                    if task != "fl2va":
                        frame_indices = None
                    elif tail_only:
                        frame_indices = [-1]
                    elif len(field_spec) == 2 and all(name == "input_references" for name, _ in field_spec):
                        frame_indices = [0, -1]
                    else:
                        frame_indices = None
                    variants.append(("multipart", field_spec, {"extra_params": self._extra_params(task, duration, frame_indices)}))
                    variants.append(("multipart", field_spec, {}))
                elif self._protocol == "sglang":
                    variants.append(("multipart", field_spec, {"task": task}))
                else:
                    variants.append(("multipart", field_spec, {}))
            elif self._protocol == "sglang":
                variants.extend([("json", [], {"task": task, "conditions": []}), ("multipart", [], {"task": task})])
            elif self._protocol == "vllm-omni":
                variants.extend([
                    ("multipart", [], {"extra_params": self._extra_params(task, duration)}),
                    ("multipart", [], {}),
                    ("json", [], {}),
                ])
            else:
                variants.extend([("multipart", [], {}), ("json", [], {})])
        # 去重（多个候选方案可能与纯文本序列重复）
        seen = set()
        unique: List[Tuple[str, List[Tuple[str, str]], Dict[str, str]]] = []
        for item in variants:
            marker = (item[0], tuple(item[1]), json.dumps(item[2], sort_keys=True, default=str))
            if marker not in seen:
                seen.add(marker)
                unique.append(item)
        return unique

    def _try_sync_generate(
        self,
        prompt: str,
        image_path: Optional[str],
        last_image_path: Optional[str],
        reference_image_paths: Optional[List[str]],
        size: str,
        duration: int,
        negative_prompt: Optional[str],
        seed: Optional[int],
        save_path: str,
        reference_video_paths: Optional[List[str]] = None,
        audio_reference: Optional[str] = None,
        protocol_fields: Optional[Dict[str, str]] = None,
        drop_size: bool = False,
    ) -> Optional[str]:
        """尝试 vllm-omni 的 /videos/sync 同步端点：成功落盘返回 None，否则返回错误信息（供回退异步）。"""
        refs = self._media_reference_paths(reference_image_paths, reference_video_paths)
        task = self._task_for_input(image_path, last_image_path, refs)
        tail_only = bool(last_image_path) and not image_path
        last_error = ""
        for field_spec in self._image_file_specs(image_path, last_image_path, reference_image_paths, reference_video_paths):
            if task != "fl2va":
                frame_indices = None
            elif tail_only:
                frame_indices = [-1]
            elif len(field_spec) == 2 and all(name == "input_references" for name, _ in field_spec):
                frame_indices = [0, -1]
            else:
                frame_indices = None
            form_extra = {"extra_params": self._extra_params(task, duration, frame_indices)}
            try:
                response = self._post_sync(
                    prompt, field_spec, size, duration, negative_prompt, seed, form_extra,
                    audio_reference=audio_reference,
                    protocol_fields=protocol_fields,
                    drop_size=drop_size,
                )
            except (httpx.HTTPError, OSError) as exc:
                if classify_submit_exception(exc) == SUBMIT_UNKNOWN:
                    raise VideoSubmissionUnknown(
                        f"vllm-omni sync 提交结果未知（{type(exc).__name__}），"
                        "禁止自动改发异步任务"
                    ) from exc
                last_error = str(exc)
                continue
            if response.status_code >= 400:
                last_error = f"HTTP {response.status_code}: {response.text[:200]}"
                if response.status_code in (404, 405):
                    return last_error  # 端点不存在：可安全回退异步
                if response.status_code >= 500:
                    raise VideoSubmissionUnknown(
                        f"vllm-omni sync 创建返回 {response.status_code}，"
                        "无法判断是否已受理，禁止自动改发异步任务"
                    )
                response.raise_for_status()  # 明确 4xx 拒绝：不回退、不重发
            content_type = response.headers.get("content-type", "")
            if "video" in content_type or "octet-stream" in content_type:
                with open(save_path, "wb") as handle:
                    handle.write(response.content)
                return None
            raise VideoSubmissionUnknown(
                f"vllm-omni sync 返回成功但无视频内容（content-type={content_type or 'empty'}），"
                "提交结果未知"
            )
        return last_error or "sync endpoint unavailable"

    def _post_sync(
        self,
        prompt: str,
        field_spec: List[Tuple[str, str]],
        size: str,
        duration: int,
        negative_prompt: Optional[str],
        seed: Optional[int],
        form_extra: Optional[Dict[str, str]] = None,
        audio_reference: Optional[str] = None,
        protocol_fields: Optional[Dict[str, str]] = None,
        drop_size: bool = False,
    ) -> httpx.Response:
        base_fields: Dict[str, Any] = {"prompt": prompt, "model": self._model}
        if not drop_size:
            base_fields["size"] = size
        if protocol_fields:
            base_fields.update(protocol_fields)
        if negative_prompt:
            base_fields["negative_prompt"] = negative_prompt
        if seed is not None:
            base_fields["seed"] = str(seed)
        if audio_reference:
            base_fields["audio_reference"] = audio_reference
        data = dict(base_fields)
        data["seconds"] = str(duration)
        if form_extra:
            data.update({key: value for key, value in form_extra.items() if isinstance(value, (str, int, float))})
        if field_spec:
            opened: List[Any] = []
            try:
                files = []
                for field_name, path in field_spec:
                    handle = open(path, "rb")
                    opened.append(handle)
                    files.append((field_name, (os.path.basename(path), handle, guess_mime_type(path))))
                return self._client.post("/videos/sync", data=data, files=files)
            finally:
                for handle in opened:
                    handle.close()
        return self._client.post("/videos/sync", files={key: (None, str(value)) for key, value in data.items()})

    def _create_job(
        self,
        prompt: str,
        image_path: Optional[str],
        last_image_path: Optional[str],
        reference_image_paths: Optional[List[str]],
        size: str,
        duration: int,
        negative_prompt: Optional[str],
        seed: Optional[int],
        reference_video_paths: Optional[List[str]] = None,
        audio_reference: Optional[str] = None,
        protocol_fields: Optional[Dict[str, str]] = None,
        json_fields: Optional[Dict[str, Any]] = None,
        drop_size: bool = False,
    ) -> Dict[str, Any]:
        refs = self._media_reference_paths(reference_image_paths, reference_video_paths)
        task = self._task_for_input(image_path, last_image_path, refs)
        tail_only = bool(last_image_path) and not image_path
        file_specs = self._image_file_specs(
            image_path, last_image_path, reference_image_paths, reference_video_paths
        )
        if self._protocol == "sglang" and any(
            remote_media_kind(p)
            for p in [image_path, last_image_path, *(reference_image_paths or []), *(reference_video_paths or [])]
            if p
        ):
            # 远程形态无法用 multipart 承载；conditions 变体已覆盖全部引用
            file_specs = []
        variants = self._create_variants(
            file_specs,
            task,
            duration,
            tail_only=tail_only,
        )
        if self._protocol == "sglang" and (refs or image_path or last_image_path):
            # 手册依据（SGLang Cookbook L638）：H3 只消费 conditions[].uri，通用上传字段（video_path/video_url
            # 与顶层上传）不会被 lowered 进 H3 参考条件 → 含图时 conditions 必须是首选形态而非最后回退
            # （否则 multipart “成功”只会生成与输入不符的无参考视频）。
            # uri 形态按可达性排序：HTTP（core 准备的预签名/受管暂存，跨机可用）→ file://（同机/共享挂载）。
            sample_path = next(path for path in [image_path, last_image_path, *(refs or [])] if path)
            forms = self._reference_uri_forms(sample_path)
            conditions_variants = [
                self._sglang_conditions_variant(image_path, last_image_path, refs, task, uri_index=index)
                for index in range(forms)
            ]
            variants = conditions_variants + variants
        last_error = ""
        last_exc: Optional[Exception] = None
        last_status = 0
        for encoding, field_spec, form_extra in variants:
            try:
                response = self._post_create(
                    encoding, prompt, field_spec, size, duration, negative_prompt, seed, form_extra,
                    audio_reference=audio_reference,
                    protocol_fields=protocol_fields,
                    json_fields=json_fields,
                    drop_size=drop_size,
                )
            except (httpx.HTTPError, OSError) as exc:
                outcome = classify_submit_exception(exc)
                if outcome == SUBMIT_UNKNOWN:
                    raise VideoSubmissionUnknown(
                        f"自定义视频模型 {self._model} 提交结果未知（{type(exc).__name__}），"
                        "禁止自动换创建形态重发"
                    ) from exc
                last_error = str(exc)
                last_exc = exc
                continue

            if 200 <= response.status_code < 300:
                try:
                    job = response.json()
                except ValueError as exc:
                    raise VideoSubmissionUnknown(
                        f"自定义视频接口返回非 JSON 内容，提交结果未知: {response.text[:200]}"
                    ) from exc
                if not isinstance(job, dict) or not any(
                    job.get(key) for key in ("id", "video_id", "task_id", "job_id")
                ):
                    raise VideoSubmissionUnknown(
                        f"自定义视频接口成功响应缺少任务 id，提交结果未知: {str(job)[:200]}"
                    )
                return job

            last_status = int(response.status_code)
            last_error = f"HTTP {response.status_code}: {response.text[:200]}"
            logger.warning(
                "Custom video create via %s%s failed (%s), trying fallback",
                encoding,
                "+params" if form_extra else "",
                response.status_code,
            )
            if response.status_code >= 500:
                raise VideoSubmissionUnknown(
                    f"自定义视频模型 {self._model} 创建任务返回 {response.status_code}，"
                    "无法判断是否已受理"
                )
            if response.status_code not in RETRYABLE_STATUS_CODES:
                raise VideoSubmissionRejected(
                    f"自定义视频模型 {self._model} 创建任务被拒绝（HTTP {response.status_code}）: "
                    f"{response.text[:200]}",
                    status_code=response.status_code,
                )
        if 400 <= last_status < 500:
            raise VideoSubmissionRejected(
                f"自定义视频模型 {self._model} 创建任务被拒绝（HTTP {last_status}）: {last_error}",
                status_code=last_status,
            )
        raise RuntimeError(
            f"自定义视频模型 {self._model} 创建任务失败（目标 {self._base_url}/videos）: {last_error}"
            f"{connection_hint(last_exc or Exception(last_error), self._base_url)}"
            f"{self._reference_hint(last_error)}"
        )

    def _post_create(
        self,
        encoding: str,
        prompt: str,
        field_spec: List[Tuple[str, str]],
        size: str,
        duration: int,
        negative_prompt: Optional[str],
        seed: Optional[int],
        form_extra: Optional[Dict[str, str]] = None,
        audio_reference: Optional[str] = None,
        protocol_fields: Optional[Dict[str, str]] = None,
        json_fields: Optional[Dict[str, Any]] = None,
        drop_size: bool = False,
    ) -> httpx.Response:
        base_fields: Dict[str, Any] = {"prompt": prompt, "model": self._model}
        if not drop_size:
            base_fields["size"] = size
        if protocol_fields:
            base_fields.update(protocol_fields)
        if negative_prompt:
            base_fields["negative_prompt"] = negative_prompt
        if seed is not None:
            base_fields["seed"] = str(seed)
        if audio_reference:
            base_fields["audio_reference"] = audio_reference

        if encoding == "json":
            fields = dict(base_fields)
            fields["seconds"] = str(duration)
            for key, value in (json_fields or {}).items():
                fields[key] = value
            if form_extra:
                fields.update(form_extra)
            return self._client.post("/videos", json=fields)

        data = dict(base_fields)
        data["seconds"] = str(duration)
        for key, value in (json_fields or {}).items():
            # multipart 表单仅承载标量：结构化字段（如 sglang target）序列化为 JSON 字符串
            data[key] = value if isinstance(value, str) else json.dumps(value)
        if form_extra:
            # 仅标量字段可由 multipart 表单承载（如 task/extra_params；conditions 等结构化字段仅 JSON）
            data.update({key: value for key, value in form_extra.items() if isinstance(value, (str, int, float))})
        if field_spec:
            opened: List[Any] = []
            try:
                files = []
                for field_name, path in field_spec:
                    handle = open(path, "rb")
                    opened.append(handle)
                    files.append((field_name, (os.path.basename(path), handle, guess_mime_type(path))))
                return self._client.post("/videos", data=data, files=files)
            finally:
                for handle in opened:
                    handle.close()
        # 无文件时也强制 multipart：以文本字段（filename=None）走 files 通道
        return self._client.post("/videos", files={key: (None, str(value)) for key, value in data.items()})

    @staticmethod
    def _extract_job_id(job: Dict[str, Any]) -> str:
        for key in ("id", "video_id", "task_id", "job_id"):
            value = job.get(key)
            if value:
                return str(value)
        raise RuntimeError(f"自定义视频接口未返回任务 id: {str(job)[:200]}")

    # ── 轮询 ──

    def _get_job(self, job_id: str) -> Dict[str, Any]:
        response = self._client.get(f"/videos/{job_id}")
        if response.status_code < 400:
            try:
                data = response.json()
                if isinstance(data, dict):
                    return data
            except ValueError:
                pass
        # 回退：列表查询（部分实现只提供 GET /v1/videos）
        list_response = self._client.get("/videos")
        list_response.raise_for_status()
        try:
            payload = list_response.json()
        except ValueError as exc:
            raise RuntimeError(f"自定义视频列表接口返回非 JSON: {list_response.text[:200]}") from exc
        items = payload.get("data") if isinstance(payload, dict) else payload
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and str(item.get("id")) == job_id:
                    return item
        raise RuntimeError(f"自定义视频任务 {job_id} 查询不到状态")

    def _wait_for_job(self, job_id: str) -> Dict[str, Any]:
        deadline = time.time() + self._poll_timeout
        while time.time() < deadline:
            data = self._get_job(job_id)
            status = str(data.get("status") or "").strip().lower()
            if status in VIDEO_JOB_SUCCESS_STATES:
                return data
            if status in VIDEO_JOB_FAILURE_STATES:
                reason = (
                    data.get("error")
                    or data.get("detail")
                    or data.get("message")
                    or status
                )
                raise RuntimeError(f"自定义视频任务 {job_id} 失败: {reason}")
            time.sleep(self._poll_interval)
        raise RuntimeError(
            f"自定义视频任务 {job_id} 轮询超时（上限 {int(self._poll_timeout)}s）"
        )

    @staticmethod
    def _extract_remote_url(job_id: str, job_data: Dict[str, Any]) -> str:
        for key in ("url", "content_url", "video_url", "output_url"):
            value = job_data.get(key)
            if value:
                return str(value)
        output = job_data.get("output")
        if isinstance(output, dict):
            for key in ("url", "video_url", "content_url"):
                if output.get(key):
                    return str(output[key])
        return ""

    def _content_endpoint(self, job_id: str) -> str:
        base = str(self._client.base_url)
        if not base.endswith("/"):
            base += "/"
        return urljoin(base, f"videos/{job_id}/content")

    def _cancel_job(self, job_id: str) -> None:
        """尽力取消任务（vllm-omni 支持 DELETE；不支持时忽略）。"""
        try:
            self._client.delete(f"/videos/{job_id}")
        except Exception:  # pragma: no cover - 取消失败不影响主流程
            logger.debug("Best-effort cancel failed for job %s", job_id, exc_info=True)

    # ── 下载 ─

    def _download_content(self, job_id: str, save_path: str, remote_url: str) -> None:
        content: Optional[bytes] = None
        try:
            response = self._client.get(f"videos/{job_id}/content")
            if response.status_code < 400:
                content = response.content
        except httpx.HTTPError:
            content = None
        if content is None and remote_url.startswith("http"):
            try:
                response = self._client.get(remote_url)
                response.raise_for_status()
                content = response.content
            except httpx.HTTPError as exc:
                raise RuntimeError(
                    f"自定义视频模型 {self._model} 下载结果失败（目标 {self._base_url}）: {remote_url} -> {exc}"
                    f"{connection_hint(exc, self._base_url)}"
                ) from exc
        if content is None:
            raise RuntimeError(f"自定义视频模型 {self._model} 无法下载任务 {job_id} 的内容")

        target_dir = os.path.dirname(os.path.abspath(save_path))
        os.makedirs(target_dir, exist_ok=True)
        with open(save_path, "wb") as f:
            f.write(content)

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:  # pragma: no cover
            pass