"""文生图/图生图生产链路统一尺寸。

所有面向最终视频的 T2I/I2I 调用固定为 16:9、2K，最终像素尺寸为
2560*1440；底层 ImageClient/CustomImageClient 仍保留接受其他尺寸的能力，
供评估、模板或测试等非生产链路使用。
"""

GENERATION_IMAGE_RATIO = "16:9"
GENERATION_IMAGE_RESOLUTION = "2K"
GENERATION_IMAGE_SIZE = "2560*1440"

__all__ = [
    "GENERATION_IMAGE_RATIO",
    "GENERATION_IMAGE_RESOLUTION",
    "GENERATION_IMAGE_SIZE",
]
