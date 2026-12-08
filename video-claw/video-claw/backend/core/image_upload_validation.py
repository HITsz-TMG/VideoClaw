"""用户上传图片的尺寸/宽高比校验。

统一规则：宽高比必须在 1:4 ~ 4:1 之间；长边不超过 1920、短边不超过 1080
（等价于最大 1920*1080 的横向/纵向规格）；文件不超过 20MB。校验后不保留
图片内容，只返回宽高。
"""
from __future__ import annotations

import io
from typing import BinaryIO, Tuple

from PIL import Image, UnidentifiedImageError

MAX_IMAGE_LONG_EDGE = 1920
MAX_IMAGE_SHORT_EDGE = 1080
# 与 frontend/components/ImageUploadRules.tsx 的 MAX_IMAGE_BYTES 保持一致。
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MIN_IMAGE_ASPECT = 1 / 4
MAX_IMAGE_ASPECT = 4


def _reject(message: str) -> ValueError:
    return ValueError(message)


def validate_uploaded_image(file_obj: BinaryIO) -> Tuple[int, int]:
    """校验用户上传图片并返回 (width, height)。

    失败抛出 ValueError，由 API 层转换为 400。文件指针会在结束后复位。
    """
    if file_obj is None:
        raise _reject("上传文件为空")
    try:
        # 先限制文件大小，再交给 Pillow 解码；不可定位的流直接拒绝，
        # 避免绕过 20MB 上限后触发无界内存分配。
        file_obj.seek(0, io.SEEK_END)
        size = file_obj.tell()
        file_obj.seek(0)
        if size > MAX_IMAGE_BYTES:
            raise _reject(f"图片文件不能超过 {MAX_IMAGE_BYTES // (1024 * 1024)}MB")
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001 - 当前 API 入口均为可 seek 的临时文件
        raise _reject("上传文件不可定位，无法校验图片大小") from exc
    try:
        file_obj.seek(0)
        with Image.open(file_obj) as image:
            width, height = image.size
            image.load()
            # 手机照片可能带 EXIF 旋转；按可见方向判断宽高比。
            try:
                orientation = image.getexif().get(274)
            except Exception:  # noqa: BLE001 - EXIF 损坏不阻断尺寸校验
                orientation = None
            if orientation in (5, 6, 7, 8):
                width, height = height, width
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise _reject("上传文件不是有效图片") from exc
    finally:
        try:
            file_obj.seek(0)
        except Exception:  # noqa: BLE001 - 文件对象复位失败不应掩盖原始错误
            pass

    if width <= 0 or height <= 0:
        raise _reject("图片尺寸无效")
    long_edge = max(width, height)
    short_edge = min(width, height)
    aspect = width / height
    if aspect < MIN_IMAGE_ASPECT or aspect > MAX_IMAGE_ASPECT:
        raise _reject("图片宽高比必须在 1:4 ~ 4:1 之间")
    if long_edge > MAX_IMAGE_LONG_EDGE or short_edge > MAX_IMAGE_SHORT_EDGE:
        raise _reject("图片最大分辨率不能超过 1920*1080（长边≤1920，短边≤1080）")
    return width, height


__all__ = [
    "MAX_IMAGE_BYTES",
    "MAX_IMAGE_LONG_EDGE",
    "MAX_IMAGE_SHORT_EDGE",
    "validate_uploaded_image",
]
