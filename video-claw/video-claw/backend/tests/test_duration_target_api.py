# -*- coding: utf-8 -*-
"""项目创建接口：每集目标时长的落库与范围校验。"""
from __future__ import annotations

from api.dependencies import workflow_engine


def _headers() -> dict:
    return {"X-User-Login-Name": "admin"}


def _body(**overrides) -> dict:
    body = {
        "idea": "一个 20 秒的街景短片",
        "llm_model": "llm",
        "vlm_model": "vlm",
        "image_t2i_model": "t2i",
        "image_it2i_model": "i2i",
        "video_dispatch_mode": "auto",
    }
    body.update(overrides)
    return body


def test_start_without_target_does_not_write_meta(client):
    response = client.post("/api/project/start", headers=_headers(), json=_body())
    assert response.status_code == 200, response.text
    state = workflow_engine.get_state(response.json()["session_id"])
    assert state is not None
    assert "target_duration_seconds" not in state.meta
    assert "target_duration_source" not in state.meta


def test_start_with_target_writes_user_source(client):
    response = client.post(
        "/api/project/start", headers=_headers(), json=_body(target_duration_seconds=45)
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["params"]["target_duration_seconds"] == 45
    assert payload["params"]["target_duration_source"] == "user"
    state = workflow_engine.get_state(payload["session_id"])
    assert state is not None
    assert state.meta["target_duration_seconds"] == 45
    assert state.meta["target_duration_source"] == "user"


def test_start_rejects_out_of_range_target(client):
    for value in (4, 121, 601):
        response = client.post(
            "/api/project/start", headers=_headers(), json=_body(target_duration_seconds=value)
        )
        assert response.status_code == 422, response.text
