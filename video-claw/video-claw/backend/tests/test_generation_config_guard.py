"""生成配置管理员统一管理：非管理员请求收口回归测试。"""
from __future__ import annotations

from api.dependencies import workflow_engine
from api.generation_defaults import strip_generation_fields
from api.routers import pipelines as pipelines_router
from config import settings
from models.custom_common import video_size


def _headers(login: str) -> dict[str, str]:
    return {"X-User-Login-Name": login}


def _set_global_generation(monkeypatch) -> None:
    monkeypatch.setattr(settings, "LLM_MODEL", "global-llm")
    monkeypatch.setattr(settings, "VLM_MODEL", "global-vlm")
    monkeypatch.setattr(settings, "IMAGE_T2I_MODEL", "global-t2i")
    monkeypatch.setattr(settings, "IMAGE_IT2I_MODEL", "global-i2i")
    monkeypatch.setattr(settings, "VIDEO_FIRST_FRAME_MODEL", "global-first")
    monkeypatch.setattr(settings, "VIDEO_START_END_MODEL", "global-end")
    monkeypatch.setattr(settings, "VIDEO_REFERENCE_MODEL", "global-ref")
    monkeypatch.setattr(settings, "STYLE", "anime")
    monkeypatch.setattr(settings, "VIDEO_RATIO", "1:1")
    monkeypatch.setattr(settings, "VIDEO_RESOLUTION", "1080P")
    monkeypatch.setattr(settings, "VIDEO_GENERATION_MODE", "first_frame")
    monkeypatch.setattr(settings, "VIDEO_DISPATCH_MODE", "auto")
    monkeypatch.setattr(settings, "VIDEO_DURATION", 7)
    monkeypatch.setattr(settings, "VIDEO_FPS", 24)
    monkeypatch.setattr(settings, "VIDEO_PROFILE_ID", "pool-a")
    monkeypatch.setattr(settings, "ENABLE_CONCURRENCY", False)
    raw = dict(settings.CONFIG or {})
    generation = dict(raw.get("generation") or {})
    generation["video_dispatch_mode"] = "auto"
    raw["generation"] = generation
    monkeypatch.setattr(settings, "CONFIG", raw)


def _start_body() -> dict:
    return {
        "idea": "生成配置收口测试",
        "style": "comic-book",
        "video_ratio": "3:2",
        "video_resolution": "480P",
        "llm_model": "user-llm",
        "vlm_model": "user-vlm",
        "image_t2i_model": "user-t2i",
        "image_it2i_model": "user-i2i",
        "video_first_frame_model": "user-first",
        "video_generation_mode": "start_end_frame",
        "video_dispatch_mode": "manual",
        "video_short_edge": 720,
        "enable_concurrency": False,
    }


def test_non_admin_start_keeps_editable_generation_and_uses_global_models(client, monkeypatch):
    _set_global_generation(monkeypatch)

    response = client.post("/api/project/start", headers=_headers("alice"), json=_start_body())

    assert response.status_code == 200, response.text
    state = workflow_engine.get_state(response.json()["session_id"])
    assert state is not None
    # 普通成员明确提交的五项可编辑设置保留
    assert state.meta["style"] == "comic-book"
    assert state.meta["video_ratio"] == "3:2"
    assert state.meta["video_resolution"] == "480P"
    assert state.meta["video_generation_mode"] == "start_end_frame"
    assert state.meta["enable_concurrency"] is False
    # 模型、时长、FPS、调度、资源池强制使用管理员全局值
    assert state.meta["llm_model"] == "global-llm"
    assert state.meta["vlm_model"] == "global-vlm"
    assert state.meta["image_t2i_model"] == "global-t2i"
    assert state.meta["image_it2i_model"] == "global-i2i"
    assert state.meta["video_duration"] == 7
    assert state.meta["video_fps"] == 24
    assert state.meta["video_dispatch_mode"] == "auto"
    assert state.meta["video_profile_id"] == "pool-a"
    # 普通成员不能通过 API 覆盖 short_edge
    assert state.meta.get("video_short_edge") is None
    # auto 不落具体视频模型
    assert not state.meta.get("video_model")
    # 剧集默认值收紧为 1（最大 2）
    assert state.meta["episodes"] == 1


def test_project_start_rejects_more_than_two_episodes(client):
    response = client.post(
        "/api/project/start",
        headers=_headers("alice"),
        json={"idea": "剧集上限测试", "episodes": 3},
    )

    assert response.status_code == 422


def test_admin_start_keeps_request_generation_config(client, monkeypatch):
    _set_global_generation(monkeypatch)

    response = client.post("/api/project/start", headers=_headers("admin"), json=_start_body())

    assert response.status_code == 200, response.text
    state = workflow_engine.get_state(response.json()["session_id"])
    assert state is not None
    assert state.meta["llm_model"] == "user-llm"
    assert state.meta["image_t2i_model"] == "user-t2i"
    assert state.meta["style"] == "comic-book"
    assert state.meta["video_ratio"] == "3:2"
    assert state.meta["video_resolution"] == "480P"
    assert state.meta["video_generation_mode"] == "start_end_frame"
    assert state.meta["video_dispatch_mode"] == "manual"
    assert state.meta["video_first_frame_model"] == "user-first"
    assert state.meta["video_short_edge"] == 720


def test_non_admin_cannot_update_session_models(client):
    workflow_engine.create_session("guard_sid", {"idea": "x"}, owner="alice")

    response = client.patch(
        "/api/project/guard_sid/models",
        headers=_headers("alice"),
        json={"llm_model": "user-llm"},
    )

    assert response.status_code == 403
    assert "管理员" in response.json()["detail"]


def test_non_admin_execute_strips_generation_fields(client, monkeypatch):
    from types import SimpleNamespace

    from api.routers import workflow as workflow_router

    captured: dict = {}

    def fake_prepare(session_id, stage, body):
        captured["body"] = dict(body)
        state = SimpleNamespace(artifacts={}, meta={}, status={}, stage_progress={})
        return state, {"stage": stage, **body}

    monkeypatch.setattr(workflow_engine, "prepare_stage_execution", fake_prepare)
    # 该预检函数由另一条参考图改动引入；当前提交不依赖它，不存在时跳过。
    monkeypatch.setattr(
        workflow_router, "_preflight_reference_mode_dependency", lambda *a, **k: None, raising=False
    )
    monkeypatch.setattr(workflow_router, "_require_model_fields", lambda *a, **k: None)
    monkeypatch.setattr(workflow_router, "_preflight_stage_models", lambda *a, **k: None)
    monkeypatch.setattr(workflow_router, "make_cancellation", lambda *a, **k: (lambda: False, None))
    monkeypatch.setattr(workflow_router, "make_progress_channel", lambda: (None, None, None))
    monkeypatch.setattr(workflow_router, "stream_workflow_task", lambda **k: iter([b"ok"]))

    workflow_engine.create_session("guard_exec", {"idea": "x"}, owner="alice")
    response = client.post(
        "/api/project/guard_exec/execute/script_generation",
        headers=_headers("alice"),
        json={"llm_model": "user-llm", "video_ratio": "9:16", "note": "keep"},
    )

    assert response.status_code == 200, response.text
    assert captured["body"] == {"note": "keep"}


def test_strip_generation_fields_keeps_non_generation_keys():
    payload = {
        "idea": "keep",
        "llm_model": "drop",
        "video_ratio": "drop",
        "video_short_edge": 720,
        "video_generation_mode": "drop",
        "modifications": {"script": "keep"},
    }

    assert strip_generation_fields(payload) == {
        "idea": "keep",
        "modifications": {"script": "keep"},
    }


def test_non_admin_pipeline_uses_global_generation_config(client, monkeypatch):
    _set_global_generation(monkeypatch)
    captured: dict = {}

    def fake_start_task(background_tasks, pipeline, params, owner=""):
        captured.update(params)
        return {"task_id": "fake", "pipeline": pipeline, "status": "pending"}

    monkeypatch.setattr(pipelines_router, "_start_task", fake_start_task)

    response = client.post(
        "/api/pipelines/standard/tasks",
        headers=_headers("alice"),
        json={
            "text": "测试文案",
            "llm_model": "user-llm",
            "image_model": "user-image",
            "video_ratio": "9:16",
            "video_resolution": "480P",
            "video_dispatch_mode": "manual",
            "video_mode": "image_concat",
        },
    )

    assert response.status_code == 200, response.text
    assert captured["llm_model"] == "global-llm"
    assert captured["image_model"] == "global-t2i"
    # 普通成员可改画幅/分辨率；模型与调度仍使用全局值
    assert captured["video_ratio"] == "9:16"
    assert captured["video_resolution"] == "480P"
    assert captured["video_dispatch_mode"] == "auto"
    assert captured["duration"] == 7


def test_pika_resolution_buckets_cover_native_resolutions_and_ratios():
    # 适配 Pika-H3-Flex：480P/768P 与 11 种画幅的尺寸取自打包分辨率桶。
    assert video_size("16:9", "480P") == "832x480"
    assert video_size("16:9", "768P") == "1344x768"
    assert video_size("3:2", "768P") == "1152x768"
    assert video_size("21:9", "768P") == "1536x672"
    assert video_size("9:21", "768P") == "672x1536"
