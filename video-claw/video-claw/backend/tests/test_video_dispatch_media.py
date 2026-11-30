"""4.9：派发时 canonical 物化、签名刷新和发布回调的链路测试。"""
from __future__ import annotations

import hashlib
import io
from types import SimpleNamespace

import pytest

from core.identity import owner_key
from core import video_dispatch_media as media
from core.video_dispatch_media import prepare_dispatch_job, publish_dispatch_result


def test_sha256_helpers_do_not_require_file_digest(tmp_path, monkeypatch):
    payload = b"python-39-compatible-media" * 100_000
    expected = hashlib.sha256(payload).hexdigest()
    path = tmp_path / "media.bin"
    path.write_bytes(payload)
    monkeypatch.delattr(media.hashlib, "file_digest", raising=False)
    assert media.sha256_file(str(path)) == expected
    assert media.sha256_stream(io.BytesIO(payload)) == expected


def test_content_addressed_publish_repairs_partial_and_is_atomic_on_failure(tmp_path, monkeypatch):
    from core.video_dispatch_media import _file_digest, _publish_content_addressed

    source = tmp_path / "source.png"
    source.write_bytes(b"complete-media")
    digest = _file_digest(str(source))
    target = tmp_path / "dispatch" / f"{digest}.png"
    target.parent.mkdir()
    target.write_bytes(b"partial")

    _publish_content_addressed(str(source), str(target), digest)
    assert target.read_bytes() == b"complete-media"

    failed_target = target.parent / f"failed-{digest}.png"
    original = media.shutil.copyfileobj

    def partial_copy(input_stream, output_stream):
        output_stream.write(b"half")
        raise OSError("simulated copy crash")

    monkeypatch.setattr(media.shutil, "copyfileobj", partial_copy)
    with pytest.raises(OSError, match="simulated copy crash"):
        _publish_content_addressed(str(source), str(failed_target), digest)
    assert not failed_target.exists()
    assert list(target.parent.glob(".dispatch-media-*")) == []

    monkeypatch.setattr(media.shutil, "copyfileobj", original)
    _publish_content_addressed(str(source), str(failed_target), digest)
    assert failed_target.read_bytes() == b"complete-media"


def test_prepare_dispatch_job_copies_canonical_inputs_to_job_dir(
    tmp_path, monkeypatch
):
    source = tmp_path / "source.png"
    source.write_bytes(b"image")
    work_root = tmp_path / "work"
    monkeypatch.setattr(media, "execution_work_root", lambda *args: str(work_root))
    monkeypatch.setattr(
        media.media_refs,
        "materialize",
        lambda value, user: SimpleNamespace(local_path=str(source)),
    )
    monkeypatch.setattr(media, "build_media_reference", lambda value, user: SimpleNamespace(
        local_path=str(source), candidates=lambda: ["http://minio.test/media.png"]
    ))
    job = {
        "job_id": "job-1",
        "owner": owner_key("alice"),
        "source_kind": "workflow",
        "source_id": "sid-1",
        "execution_id": "ex-1",
        "snapshot_json": {
            "owner_login": "alice",
            "request": {"image_path": "/old/runtime.png", "save_path": str(work_root / "out.mp4")},
            "canonical_media": {
                "image_path": f"users/{owner_key('alice')}/scene.png",
                "reference_video_paths": [f"users/{owner_key('alice')}/ref.mp4"],
            },
        },
    }
    prepared = prepare_dispatch_job(job, {"attempt_id": "a1"})
    request = prepared["snapshot_json"]["request"]
    assert request["image_path"].startswith(str(work_root / "inputs" / "job-1"))
    assert request["image_path"] != "/old/runtime.png"
    assert open(request["image_path"], "rb").read() == b"image"
    assert request["reference_video_paths"][0].startswith(
        str(work_root / "inputs" / "job-1")
    )
    assert "canonical_media" in prepared["snapshot_json"]
    assert "users/" not in str(request)
    assert isinstance(request["image_path"], media.media_refs.ResolvedMedia)
    assert request["image_path"].trusted
    assert request["image_path"].reference.candidates() == ["http://minio.test/media.png"]


def test_prepare_dispatch_job_refreshes_audio_candidates(tmp_path, monkeypatch):
    work_root = tmp_path / "work"
    monkeypatch.setattr(media, "execution_work_root", lambda *args: str(work_root))
    calls = []

    class FakeRef:
        def candidates(self):
            calls.append(1)
            return [f"https://inference/audio?sig={len(calls)}"]

    monkeypatch.setattr(media, "build_media_reference", lambda value, user: FakeRef())
    job = {
        "job_id": "job-2",
        "owner": owner_key("alice"),
        "source_kind": "workflow",
        "source_id": "sid-1",
        "execution_id": "ex-1",
        "snapshot_json": {
            "owner_login": "alice",
            "request": {"audio_reference_url": "https://old?sig=0"},
            "canonical_media": {"audio_reference_url": "users/abc/a.mp3"},
        },
    }
    first = prepare_dispatch_job(job, {"attempt_id": "a1"})["snapshot_json"]["request"]
    second = prepare_dispatch_job(job, {"attempt_id": "a2"})["snapshot_json"]["request"]
    assert first["audio_reference_url"] != second["audio_reference_url"]
    assert "sig=1" in first["audio_reference_url"]
    assert "sig=2" in second["audio_reference_url"]


def test_prepare_dispatch_job_rejects_foreign_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(media, "execution_work_root", lambda *args: str(tmp_path))
    monkeypatch.setattr(
        media.media_refs,
        "materialize",
        lambda value, user: (_ for _ in ()).throw(media.media_refs.MediaNotFound(value)),
    )
    job = {
        "job_id": "job-foreign",
        "owner": owner_key("bob"),
        "source_kind": "workflow",
        "source_id": "sid-1",
        "execution_id": "ex-1",
        "snapshot_json": {
            "owner_login": "bob",
            "request": {},
            "canonical_media": {"image_path": "/code/result/alice/secret.png"},
        },
    }
    with pytest.raises(media.media_refs.MediaNotFound):
        prepare_dispatch_job(job, {"attempt_id": "a1"})


def test_prepare_dispatch_job_rejects_missing_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(media, "execution_work_root", lambda *args: str(tmp_path))
    job = {
        "job_id": "job-3",
        "source_kind": "workflow",
        "source_id": "sid-1",
        "execution_id": "ex-1",
        "snapshot_json": {
            "request": {},
            "canonical_media": {"image_path": "users/abc/a.png"},
        },
    }
    with pytest.raises(RuntimeError):
        prepare_dispatch_job(job, {"attempt_id": "a1"})


def test_publish_dispatch_result_uses_existing_publisher(monkeypatch, tmp_path):
    called = {}

    class FakePublisher:
        def __init__(self, **kwargs):
            called["init"] = kwargs

        def publish(self, payloads, carried):
            called["payloads"] = payloads
            return payloads, {"published": [{"public_path": "result/p.png"}]}

    monkeypatch.setattr(media, "ExecutionPublisher", FakePublisher)
    job = {
        "source_kind": "workflow",
        "source_id": "sid-1",
        "execution_id": "ex-1",
        "snapshot_json": {
            "owner_login": "alice",
            "publish_result": True,
        },
    }
    published = publish_dispatch_result(
        job, {"attempt_id": "a1"}, {"save_path": str(tmp_path / "out.mp4")}
    )
    assert published["published"][0]["public_path"] == "result/p.png"
    clip = called["payloads"]["video_generation"]["clips"][0]
    assert clip["selected"].endswith("out.mp4")
    assert called["init"]["session_id"] == "sid-1"
    assert called["init"]["execution_id"] == "ex-1"


def test_materialized_reference_is_visible_to_sglang_adapter(tmp_path, monkeypatch):
    from models.custom_video import CustomVideoClient

    source = tmp_path / "source.png"
    source.write_bytes(b"image")
    work_root = tmp_path / "work"
    monkeypatch.setattr(media, "execution_work_root", lambda *args: str(work_root))
    monkeypatch.setattr(media, "canonical_dispatch_media", lambda value, **kwargs: value)
    monkeypatch.setattr(
        media.media_refs,
        "materialize",
        lambda value, user: SimpleNamespace(local_path=str(source)),
    )
    monkeypatch.setattr(
        media,
        "build_media_reference",
        lambda value, user: SimpleNamespace(candidates=lambda: ["http://minio.test/assets/scene.png"]),
    )
    job = {
        "job_id": "job-2",
        "owner": owner_key("alice"),
        "source_kind": "workflow",
        "source_id": "sid-1",
        "execution_id": "ex-2",
        "snapshot_json": {
            "owner_login": "alice",
            "request": {"save_path": str(work_root / "out.mp4")},
            "canonical_media": {"image_path": "/code/result/_media/assets/scene.png"},
        },
    }
    request = prepare_dispatch_job(job, {"attempt_id": "a2"})["snapshot_json"]["request"]
    value = request["image_path"]
    assert value.reference.candidates() == ["http://minio.test/assets/scene.png"]

    class Adapter:
        def _file_uri(self, path):
            return "file://" + str(path)

    uris = CustomVideoClient._reference_uris(Adapter(), value)
    assert uris[0] == "http://minio.test/assets/scene.png"
    assert uris[1].startswith("file://")
