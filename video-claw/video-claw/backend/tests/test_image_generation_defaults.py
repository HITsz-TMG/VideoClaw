"""生产文生图/图生图尺寸统一为 16:9、2K（2560*1440）。"""
from __future__ import annotations

from core.image_generation_defaults import GENERATION_IMAGE_SIZE
from models.custom_common import image_size


def test_generation_image_size_is_2560_by_1440():
    assert image_size("16:9", "2K") == GENERATION_IMAGE_SIZE == "2560*1440"


def test_generate_image_api_forces_generation_size(monkeypatch):
    from pipelines import api_media

    captured: dict = {}

    class FakeImageClient:
        def generate_image(self, **kwargs):
            captured.update(kwargs)
            return ["/tmp/generated.png"]

    monkeypatch.setattr(api_media, "parse_api_workflow", lambda model, kind: ("provider", model))
    monkeypatch.setattr(api_media, "ImageClient", FakeImageClient)

    result = api_media.generate_image_api(
        prompt="prompt",
        model="image-model",
        output_dir="/tmp",
        task_id="task",
        video_ratio="9:16",
        resolution="1080P",
    )
    assert result == "/tmp/generated.png"
    assert captured["video_ratio"] == "16:9"
    assert captured["resolution"] == "2K"
