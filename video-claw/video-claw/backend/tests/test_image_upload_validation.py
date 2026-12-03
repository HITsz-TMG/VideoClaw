"""用户上传图片规格校验：宽高比 1:4~4:1，长边≤2560/短边≤1440。"""
from __future__ import annotations

import io

import pytest
from PIL import Image

from core.image_upload_validation import MAX_IMAGE_BYTES, validate_uploaded_image


def _png(width: int, height: int) -> io.BytesIO:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(buffer, format="PNG")
    buffer.seek(0)
    return buffer


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (2560, 1440),
        (1440, 2560),
        (2560, 640),
        (640, 2560),
        (100, 400),
    ],
)
def test_upload_accepts_allowed_aspect_and_size(width: int, height: int):
    buffer = _png(width, height)
    assert validate_uploaded_image(buffer) == (width, height)
    assert buffer.tell() == 0


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (2561, 1440),
        (2560, 1441),
        (2560, 600),
        (600, 2560),
        (100, 401),
    ],
)
def test_upload_rejects_oversize_or_extreme_aspect(width: int, height: int):
    with pytest.raises(ValueError):
        validate_uploaded_image(_png(width, height))


def test_upload_rejects_invalid_image_bytes():
    with pytest.raises(ValueError, match="不是有效图片"):
        validate_uploaded_image(io.BytesIO(b"not-an-image"))


def test_upload_media_endpoint_rejects_invalid_aspect(client):
    response = client.post(
        "/api/upload_media",
        headers={"X-User-Login-Name": "alice"},
        files={"file": ("wide.png", _png(2560, 600).getvalue(), "image/png")},
    )
    assert response.status_code == 400
    assert "宽高比" in response.json()["detail"]


def test_upload_rejects_oversize_file_before_decoding():
    with pytest.raises(ValueError, match="20MB"):
        validate_uploaded_image(io.BytesIO(b"x" * (MAX_IMAGE_BYTES + 1)))


def test_artifact_upload_endpoint_rejects_invalid_aspect(client):
    from api.dependencies import workflow_engine

    workflow_engine.create_session("image-upload-spec", {"idea": "x"}, owner="alice")
    response = client.post(
        "/api/project/image-upload-spec/artifact/character_design/upload_image",
        headers={"X-User-Login-Name": "alice"},
        data={"item_type": "characters", "item_id": "c1"},
        files={"file": ("wide.png", _png(2560, 600).getvalue(), "image/png")},
    )
    assert response.status_code == 400
    assert "宽高比" in response.json()["detail"]


def test_upload_rejects_non_seekable_stream_instead_of_bypassing_size_limit():
    class NonSeekable:
        def seek(self, *args, **kwargs):
            raise OSError("not seekable")

    with pytest.raises(ValueError, match="不可定位"):
        validate_uploaded_image(NonSeekable())
