"""视频生成请求的参考图门禁。"""
from __future__ import annotations

from typing import Iterable, List, Optional

MAX_VIDEO_REFERENCE_IMAGES = 4


def limit_reference_images(paths: Optional[Iterable[str]], limit: int = MAX_VIDEO_REFERENCE_IMAGES) -> List[str]:
    """按原顺序去重并截断参考图列表；仅用于模型请求参数，不改写正文。

    兜底只负责数量上限；场景优先移除的语义由
    ``VideoDirectorAgent._get_segment_reference_assets`` 在带类型的工作流侧完成。
    """
    if limit <= 0:
        return []
    result: List[str] = []
    seen = set()
    for value in paths or []:
        path = str(value or "").strip()
        if not path or path in seen:
            continue
        seen.add(path)
        result.append(path)
        if len(result) >= limit:
            break
    return result


__all__ = ["MAX_VIDEO_REFERENCE_IMAGES", "limit_reference_images"]
