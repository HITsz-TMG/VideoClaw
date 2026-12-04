"""资源池管理操作日志：格式、拒绝告警与脱敏边界。"""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from api.routers import video_resources


def _admin(login: str = "alice"):
    return SimpleNamespace(login=login)


def _messages(caplog):
    return [record.getMessage() for record in caplog.records]


def test_pool_admin_log_format_and_reason_truncation(caplog):
    with caplog.at_level(logging.INFO):
        video_resources._log_pool_admin(
            "drain_profile", _admin(), "p1", reason="x" * 400
        )
    message = next(text for text in _messages(caplog) if text.startswith("[video_pool_admin]"))
    assert "action=drain_profile" in message
    assert "actor=alice" in message
    assert "target=p1" in message
    assert "result=ok" in message
    assert len(message.split("reason=", 1)[1]) == 300


def test_pool_admin_rejection_is_warning(caplog):
    with caplog.at_level(logging.INFO):
        with pytest.raises(HTTPException):
            with video_resources._admin_action("drain_instance", _admin("bob"), "i1"):
                raise HTTPException(
                    status_code=409,
                    detail={
                        "error_code": "revision_conflict",
                        "reason": "配置修订已变化",
                        "missing": ["revision"],
                    },
                )
    record = next(
        record for record in caplog.records if "result=rejected" in record.getMessage()
    )
    message = record.getMessage()
    assert record.levelno == logging.WARNING
    assert "action=drain_instance" in message
    assert "actor=bob" in message
    assert "target=i1" in message
    assert "error_code=revision_conflict" in message
    assert "missing=revision" in message


def test_pool_admin_actor_falls_back_to_unknown(caplog):
    with caplog.at_level(logging.INFO):
        video_resources._log_pool_admin("reload_profiles", None, "profiles")
    message = next(text for text in _messages(caplog) if "actor=" in text)
    assert "actor=unknown" in message


@pytest.mark.asyncio
async def test_release_quarantine_logs_success(monkeypatch, caplog):
    class FakeRepo:
        def release_quarantine(self, **kwargs):
            return {"resource_key": kwargs["resource_key"], "released": True}

    monkeypatch.setattr(video_resources, "VideoDispatchRepo", lambda: FakeRepo())
    req = video_resources.QuarantineReleaseRequest(
        resource_key="gpu-1", reason="manual", expected_attempt_id="a1"
    )
    with caplog.at_level(logging.INFO):
        result = await video_resources.release_video_quarantine(req, user=_admin())
    assert result["resource_key"] == "gpu-1"
    message = next(
        text for text in _messages(caplog) if "action=release_quarantine " in text
    )
    assert "actor=alice" in message
    assert "target=gpu-1" in message
    assert "result=ok" in message


@pytest.mark.asyncio
async def test_release_safe_logs_one_summary(monkeypatch, caplog):
    rows = [
        {"resource_key": f"gpu-{index}", "active_attempt_id": f"a{index}",
         "submission_state": "prepared", "remote_job_id": None}
        for index in range(3)
    ]
    rows.append({"resource_key": "gpu-x", "remote_job_id": "remote-1"})
    rows.append({"resource_key": "gpu-y", "submission_state": "submitted"})

    class FakeRepo:
        def list_quarantined(self):
            return rows

        def release_quarantine(self, **kwargs):
            return {"resource_key": kwargs["resource_key"]}

    monkeypatch.setattr(video_resources, "VideoDispatchRepo", lambda: FakeRepo())
    req = video_resources.QuarantineReleaseSafeRequest(confirmed=True, reason="batch")
    with caplog.at_level(logging.INFO):
        result = await video_resources.release_safe_quarantine(req, user=_admin())
    assert len(result["released"]) == 3
    assert len(result["skipped"]) == 2
    lines = [
        text for text in _messages(caplog)
        if "[video_pool_admin]" in text and "action=release_quarantine_safe" in text
    ]
    assert len(lines) == 1
    assert "released=3" in lines[0]
    assert "skipped=2" in lines[0]
    assert "skipped_reasons=" in lines[0]
