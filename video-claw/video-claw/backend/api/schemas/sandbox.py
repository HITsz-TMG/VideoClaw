from typing import Any, List, Optional

from pydantic import BaseModel


class SandboxLLMRequest(BaseModel):
    model: str
    prompt: str
    temperature: Optional[float] = 0.7
    web_search: Optional[bool] = False


class SandboxVLMRequest(BaseModel):
    model: str
    prompt: str
    images: List[str]


class SandboxT2IRequest(BaseModel):
    model: str
    prompt: str
    style: Optional[str] = "anime"
    ratio: Optional[str] = "16:9"


class SandboxI2IRequest(BaseModel):
    model: str
    prompt: str
    image: str
    ratio: Optional[str] = "16:9"


class SandboxVideoRequest(BaseModel):
    model: str = ""
    prompt: str
    # auto 由后端按池契约选实例；manual 才要求具体 model
    video_dispatch_mode: Optional[str] = "manual"
    video_profile_id: Optional[str] = None
    async_job: Optional[bool] = False
    client_submission_id: Optional[str] = None
    image: Optional[str] = None
    ratio: Optional[str] = "16:9"
    resolution: Optional[str] = "768P"
    duration: Optional[Any] = 5
    fps: Optional[Any] = None
    short_edge: Optional[Any] = None
    # 音频参考：HTTP(S)/data: URL 或本地已上传文件路径（后者转换为服务端可访问 URL）
    audio_url: Optional[str] = None
    # 参考视频：已上传媒体文件路径（以 input_references multipart 上传）
    reference_videos: Optional[List[str]] = None
