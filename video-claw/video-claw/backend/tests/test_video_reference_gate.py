"""视频请求参考图门禁：最多 4 张，仅影响请求参数。"""
from __future__ import annotations

from core.video_generation_service import BatchVideoItem
from core.video_reference_gate import limit_reference_images


def test_limit_reference_images_keeps_order_and_dedupes():
    assert limit_reference_images(["a", "b", "a", "c", "", "d", "e"]) == ["a", "b", "c", "d"]


def test_batch_video_item_caps_reference_images_in_request():
    item = BatchVideoItem(
        item_id="seg_01_01",
        prompt="prompt",
        save_path="/tmp/out.mp4",
        reference_image_paths=["s1.png", "c1.png", "c2.png", "c3.png", "c4.png"],
        canonical_reference_image_paths=["s1.png", "c1.png", "c2.png", "c3.png", "c4.png"],
    )
    assert item.to_request()["reference_image_paths"] == ["s1.png", "c1.png", "c2.png", "c3.png"]
    assert item.canonical_media()["reference_image_paths"] == ["s1.png", "c1.png", "c2.png", "c3.png"]


def test_limit_reference_images_zero_returns_empty():
    assert limit_reference_images(["a", "b"], limit=0) == []
