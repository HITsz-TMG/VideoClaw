"""文生图/图生图生产链路统一尺寸。

所有面向最终视频的 T2I/I2I 调用固定为 16:9、1080P，最终像素尺寸为
1920*1080；底层 ImageClient/CustomImageClient 仍保留接受其他尺寸的能力，
供评估、模板或测试等非生产链路使用。模型侧的对齐声明（如 Qwen-Image-2.1
基础版的 size_alignment=32）可能使实际产物为 1920*1056，按模型原生结果记录。
"""

GENERATION_IMAGE_RATIO = "16:9"
GENERATION_IMAGE_RESOLUTION = "1080P"
GENERATION_IMAGE_SIZE = "1920*1080"

__all__ = [
    "GENERATION_IMAGE_RATIO",
    "GENERATION_IMAGE_RESOLUTION",
    "GENERATION_IMAGE_SIZE",
]
