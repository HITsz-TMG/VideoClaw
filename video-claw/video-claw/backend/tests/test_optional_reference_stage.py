"""参考图阶段可选化（openspec: reference-stage-optional-gating）。

覆盖 T1—T19：阶段发现热更新、严格模式闸、隐藏产物生命周期、健康评估、
继续语义、错误优先级、env 覆盖、i2i 可选与跨 change 协调。
只允许在既有后端容器内执行（详见 tests/conftest.py）。
"""
from __future__ import annotations

import asyncio
import copy
import io
import os
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException

import config as config_module
from api.dependencies import workflow_engine
from api.routers.stages import _enabled_stages
from api.routers.workflow import _preflight_reference_mode_dependency, _require_model_fields
from config import Config, settings
from core.agents.reference_agent import ReferenceGeneratorAgent
from core.orchestrator import WorkflowStage, get_stage_order
from core.reference_stage import assess_reference_stage
from core.script_errors import (
    ReferenceInputNotReadyError,
    ReferenceStageModeConflictError,
    StageDisabledError,
)

OWNER = "alice"
MODELS = {
    "llm_model": "test-llm",
    "vlm_model": "test-vlm",
    "image_t2i_model": "test-t2i",
    "video_dispatch_mode": "auto",
}


@pytest.fixture(autouse=True)
def isolated_roots(tmp_path, monkeypatch):
    code_root = tmp_path / "code"
    for path in (
        code_root / "result",
        code_root / "temp",
        code_root / "work" / "executions",
        tmp_path / "sessions",
    ):
        path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings, "CODE_DIR", str(code_root))
    monkeypatch.setattr(settings, "RESULT_DIR", str(code_root / "result"))
    monkeypatch.setattr(settings, "TEMP_DIR", str(code_root / "temp"))
    refs_root = code_root / "work" / "_refs"
    refs_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("core.media_refs._REFS_ROOT", refs_root)
    monkeypatch.setattr(workflow_engine, "_session_dir", str(tmp_path / "sessions"))
    yield tmp_path


def _new_session(mode: str = "first_frame") -> str:
    sid = f"ors{uuid.uuid4().hex[:10]}"
    workflow_engine.create_session(
        sid,
        {"idea": "参考图可选化测试", "video_generation_mode": mode},
        owner=OWNER,
    )
    return sid


def _seed(sid: str, fn) -> None:
    workflow_engine._mutate(sid, fn)


def _storyboard(*segment_ids: str) -> dict:
    return {
        "episodes": [
            {
                "episode_number": 1,
                "segments": [
                    {
                        "segment_id": segment_id,
                        "shots": [{"content": f"content-{segment_id}", "visual_prompt": f"prompt-{segment_id}"}],
                    }
                    for segment_id in segment_ids
                ],
            }
        ]
    }


def _reference_artifact(*segment_ids: str) -> dict:
    return {
        "scenes": [
            {
                "id": segment_id,
                "selected": f"https://example.invalid/{segment_id}.png",
                "versions": [f"https://example.invalid/{segment_id}.png"],
                "status": "done",
            }
            for segment_id in segment_ids
        ]
    }


# ─────────────── T1/T2：阶段发现与四种组合 ───────────────


def test_t1_stage_discovery_reads_config_at_call_time(monkeypatch):
    monkeypatch.setattr(Config, "H3_REWRITE_ENABLED", True)
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", True)
    first = _enabled_stages()
    assert [item["id"] for item in first] == [stage.value for stage in get_stage_order()]

    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", False)
    second = _enabled_stages()
    assert "reference_generation" not in [item["id"] for item in second]
    assert [item["id"] for item in second] == [stage.value for stage in get_stage_order()]
    assert [item["order"] for item in second] == list(range(1, len(second) + 1))


@pytest.mark.parametrize(
    "reference_enabled,h3_enabled,expected",
    [
        (True, True, ["script_generation", "character_design", "storyboard", "reference_generation", "prompt_rewrite", "video_generation", "post_production"]),
        (True, False, ["script_generation", "character_design", "storyboard", "reference_generation", "video_generation", "post_production"]),
        (False, True, ["script_generation", "character_design", "storyboard", "prompt_rewrite", "video_generation", "post_production"]),
        (False, False, ["script_generation", "character_design", "storyboard", "video_generation", "post_production"]),
    ],
)
def test_t2_stage_order_combinations(monkeypatch, reference_enabled, h3_enabled, expected):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", reference_enabled)
    monkeypatch.setattr(Config, "H3_REWRITE_ENABLED", h3_enabled)
    assert [stage.value for stage in get_stage_order()] == expected


# ─────────────── T3/T4：继续与隐藏阶段 ───────────────


def test_t3_hidden_current_stage_uses_full_order_fallback(monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", False)
    monkeypatch.setattr(Config, "H3_REWRITE_ENABLED", False)
    sid = _new_session()

    def seed(state):
        state.current_stage = WorkflowStage.REFERENCE_GENERATION
        state.status["reference_generation"] = "waiting"

    _seed(sid, seed)
    result = asyncio.run(workflow_engine.continue_workflow(sid))
    assert result["status"] == "ready"
    assert result["next_stage"] == "video_generation"
    assert workflow_engine.get_state(sid).status["reference_generation"] == "waiting"


def test_t4_explicit_disabled_stage_is_rejected_without_commit(monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", False)
    sid = _new_session()
    before = workflow_engine.get_state(sid).revision
    result = asyncio.run(workflow_engine.continue_workflow(sid, "reference_generation"))
    assert result["status"] == "error"
    assert result["code"] == "stage_disabled"
    assert workflow_engine.get_state(sid).revision == before


def test_t4_unknown_stage_keeps_legacy_fallback(monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", True)
    sid = _new_session()

    def seed(state):
        state.current_stage = WorkflowStage.STORYBOARD
        state.status["storyboard"] = "completed"
        state.artifacts["script_generation"] = {"episodes": [{"episode_number": 1, "content": "x"}]}
        state.artifacts["storyboard"] = _storyboard("s1")

    _seed(sid, seed)
    result = asyncio.run(workflow_engine.continue_workflow(sid, "not_a_stage"))
    assert result["status"] == "ready"
    assert result["next_stage"] == "reference_generation"


def test_t4_explicit_continue_accepts_stale_and_clears_hidden_marker(monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", True)
    monkeypatch.setattr(Config, "H3_REWRITE_ENABLED", False)
    sid = _new_session()

    def seed(state):
        state.current_stage = WorkflowStage.REFERENCE_GENERATION
        state.artifacts["storyboard"] = _storyboard("s1")
        state.artifacts["reference_generation"] = _reference_artifact("s1")
        state.status["reference_generation"] = "reconfirm"
        state.stage_progress["reference_generation"] = {"hidden_stale": True, "stale_episodes": [1]}

    _seed(sid, seed)
    result = asyncio.run(workflow_engine.continue_workflow(sid, "reference_generation"))
    assert result["status"] == "ready"
    state = workflow_engine.get_state(sid)
    assert state.status["reference_generation"] == "completed"
    assert "hidden_stale" not in state.stage_progress.get("reference_generation", {})


def test_t4_incomplete_reference_is_rejected(monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", True)
    sid = _new_session()

    def seed(state):
        state.current_stage = WorkflowStage.REFERENCE_GENERATION
        state.artifacts["storyboard"] = _storyboard("s1", "s2")
        state.artifacts["reference_generation"] = _reference_artifact("s1")
        state.status["reference_generation"] = "waiting"

    _seed(sid, seed)
    result = asyncio.run(workflow_engine.continue_workflow(sid, "reference_generation"))
    assert result["status"] == "error"
    assert result["code"] == "reference_input_not_ready"
    assert result["assessment"]["missing_ids"] == ["s2"]


# ─────────────── T5/T6：隐藏产物生命周期 ───────────────


def test_t5_disabled_without_artifact_does_not_create_placeholder(monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", False)
    sid = _new_session()
    payload = _storyboard("s1")

    def apply(state):
        workflow_engine._sync_artifacts_cross_stages(state, WorkflowStage.STORYBOARD, payload)

    _seed(sid, apply)
    assert "reference_generation" not in workflow_engine.get_state(sid).artifacts


def test_t6_disabled_with_artifact_cleans_orphans_and_marks_stale(monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", False)
    sid = _new_session()

    def seed(state):
        state.artifacts["storyboard"] = _storyboard("s1", "s2")
        state.artifacts["reference_generation"] = _reference_artifact("s1", "s2")
        state.status["reference_generation"] = "completed"

    _seed(sid, seed)
    payload = _storyboard("s1")
    payload["episodes"][0]["segments"][0]["shots"][0]["visual_prompt"] = "new-prompt"

    def apply(state):
        workflow_engine._sync_artifacts_cross_stages(state, WorkflowStage.STORYBOARD, payload)

    _seed(sid, apply)
    state = workflow_engine.get_state(sid)
    scenes = state.artifacts["reference_generation"]["scenes"]
    assert [scene["id"] for scene in scenes] == ["s1"]
    assert scenes[0]["selected"] == "https://example.invalid/s1.png"
    assert scenes[0]["description"] == "new-prompt"
    assert state.stage_progress["reference_generation"]["hidden_stale"] is True
    assert state.status["reference_generation"] == "reconfirm"


# ─────────────── T7/T8：健康评估与只读 ───────────────


def test_t7_health_assessment_priority_and_coverage():
    artifacts = {
        "storyboard": _storyboard("s1", "s2"),
        "reference_generation": _reference_artifact("s1"),
    }
    assessment = assess_reference_stage(
        artifacts=artifacts,
        meta={"video_generation_mode": "first_frame"},
        status={},
        stage_progress={"reference_generation": {"hidden_stale": True}},
        enabled=True,
    )
    assert assessment["health"] == "incomplete"
    assert assessment["missing_ids"] == ["s2"]

    artifacts["reference_generation"] = _reference_artifact("s1", "s2")
    stale = assess_reference_stage(
        artifacts=artifacts,
        meta={"video_generation_mode": "first_frame"},
        status={},
        stage_progress={"reference_generation": {"hidden_stale": True}},
        enabled=True,
    )
    assert stale["health"] == "stale"

    ready = assess_reference_stage(
        artifacts=artifacts,
        meta={"video_generation_mode": "first_frame"},
        status={},
        stage_progress={"reference_generation": {"stale_episodes": []}},
        enabled=True,
    )
    assert ready["health"] == "ready"


def test_t8_status_snapshot_health_annotation_does_not_write(monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", True)
    sid = _new_session()

    def seed(state):
        state.artifacts["storyboard"] = _storyboard("s1")
        state.artifacts["reference_generation"] = _reference_artifact("s1")
        state.status["reference_generation"] = "completed"

    _seed(sid, seed)
    before = workflow_engine.get_state(sid).revision
    snapshot = workflow_engine.get_status_snapshot(sid)
    assert snapshot["reference_stage_health"]["health"] == "ready"
    assert workflow_engine.get_state(sid).revision == before


# ─────────────── T9：配置切换重算 ───────────────


def test_t9_recalculate_loaded_sessions_restores_reconfirmation(monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", False)
    sid = _new_session()

    def seed(state):
        state.artifacts["storyboard"] = _storyboard("s1")
        state.artifacts["reference_generation"] = _reference_artifact("s1")
        state.status["reference_generation"] = "completed"
        state.stage_progress["reference_generation"] = {"hidden_stale": True}

    _seed(sid, seed)
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", True)
    workflow_engine.recalculate_loaded_sessions()
    assert workflow_engine.get_state(sid).status["reference_generation"] == "reconfirm"


# ─────────────── T10/T17：入口防线与非目标审计 ───────────────


def test_t10_disabled_stage_entry_points_raise_before_side_effects(monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", False)
    sid = _new_session()
    with pytest.raises(StageDisabledError):
        workflow_engine.prepare_stage_execution(sid, "reference_generation", {})
    with pytest.raises(StageDisabledError):
        workflow_engine.prepare_intervention_execution(sid, "reference_generation", {})
    with pytest.raises(StageDisabledError):
        workflow_engine.update_artifact(sid, "reference_generation", {"scenes": []})
    with pytest.raises(StageDisabledError):
        workflow_engine.upload_artifact_image(
            sid, "reference_generation", "scenes", "s1", io.BytesIO(b"x"), "x.png"
        )
    with pytest.raises(StageDisabledError):
        ReferenceGeneratorAgent.check_enabled()
    assert not workflow_engine.get_state(sid).executions.get("reference_generation")


def test_t17_pipeline_and_sandbox_do_not_reference_reference_agent():
    root = Path(__file__).resolve().parents[1]
    targets = list((root / "pipelines").rglob("*.py")) + [root / "api" / "routers" / "sandbox.py"]
    for path in targets:
        if path.exists():
            assert "ReferenceGeneratorAgent" not in path.read_text(encoding="utf-8")


# ─────────────── T11/T12/T13/T19：模式闸、有效模式与错误优先级 ───────────────


def test_t11_disabled_mode_conflict_precedes_missing_models(monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", False)
    with pytest.raises(HTTPException) as excinfo:
        _preflight_reference_mode_dependency("video_generation", {"video_generation_mode": "first_frame"})
    assert excinfo.value.status_code == 409
    assert excinfo.value.detail["code"] == "reference_stage_disabled"


def test_t12_effective_mode_matrix(monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", True)
    monkeypatch.setattr(settings, "VIDEO_GENERATION_MODE", "reference")
    # omitted 由 Pydantic 默认 first_frame；显式 null 回退 settings；显式值优先。
    assert _preflight_reference_mode_dependency("project_start", {"video_generation_mode": "first_frame"}) is None
    assert _preflight_reference_mode_dependency("project_start", {"video_generation_mode": None}) is None
    assert _preflight_reference_mode_dependency("project_start", {"video_generation_mode": "reference"}) is None


def test_mode_gate_scope_skips_non_video_stages(monkeypatch):
    """参考图禁用时，存量 first_frame 会话的剧本/角色等阶段不得被模式闸误拦。"""
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", False)
    monkeypatch.setattr(settings, "VIDEO_GENERATION_MODE", "first_frame")
    for stage in ("script_generation", "character_design", "storyboard", "prompt_rewrite", "post_production"):
        assert _preflight_reference_mode_dependency(stage, {"video_generation_mode": "first_frame"}) is None
    # /models 的模式冲突由引擎 update_session_meta 只在模式实际变化时判定。
    assert _preflight_reference_mode_dependency("models", {"video_generation_mode": "first_frame"}) is None


def test_t13_error_classes_have_distinct_codes():
    assert StageDisabledError("reference_generation").code == "stage_disabled"
    assert ReferenceStageModeConflictError("first_frame").code == "reference_stage_disabled"
    assert ReferenceInputNotReadyError({"health": "incomplete", "missing_ids": ["s1"]}).code == "reference_input_not_ready"


def test_t19_parameter_invalid_precedes_stage_disabled(monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", False)
    with pytest.raises(HTTPException) as excinfo:
        _preflight_reference_mode_dependency(
            "video_generation",
            {"video_generation_mode": "first_frame", "video_duration": "not-an-int"},
        )
    assert excinfo.value.status_code == 400
    assert excinfo.value.detail["code"] == "parameter_invalid"


def _admin_session(mode: str = "first_frame") -> str:
    sid = f"admin{uuid.uuid4().hex[:10]}"
    workflow_engine.create_session(
        sid,
        {"idea": "管理员模式闸测试", "video_generation_mode": mode, **MODELS},
        owner="admin",
    )
    return sid


def test_admin_execute_body_mode_cannot_override_session_meta(client, monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", False)
    monkeypatch.setattr(settings, "VIDEO_GENERATION_MODE", "first_frame")
    sid = _admin_session("first_frame")

    response = client.post(
        f"/api/project/{sid}/execute/video_generation",
        headers={"X-User-Login-Name": "admin"},
        json={"video_generation_mode": "reference"},
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "reference_stage_disabled"
    assert workflow_engine.get_state(sid).meta["video_generation_mode"] == "first_frame"


def test_admin_intervene_body_mode_cannot_override_session_meta(client, monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", False)
    monkeypatch.setattr(settings, "VIDEO_GENERATION_MODE", "first_frame")
    sid = _admin_session("first_frame")

    response = client.post(
        f"/api/project/{sid}/intervene",
        headers={"X-User-Login-Name": "admin"},
        json={"stage": "video_generation", "modifications": {"video_generation_mode": "reference"}},
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "reference_stage_disabled"
    assert workflow_engine.get_state(sid).meta["video_generation_mode"] == "first_frame"


def test_models_same_mode_allowed_and_mode_change_gated(client, monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", False)
    monkeypatch.setattr(settings, "VIDEO_GENERATION_MODE", "first_frame")
    sid = _admin_session("first_frame")
    headers = {"X-User-Login-Name": "admin"}

    same = client.patch(
        f"/api/project/{sid}/models",
        headers=headers,
        json={"style": "anime", "video_generation_mode": "first_frame"},
    )
    assert same.status_code == 200, same.text
    assert workflow_engine.get_state(sid).meta["style"] == "anime"

    switch = client.patch(
        f"/api/project/{sid}/models",
        headers=headers,
        json={"video_generation_mode": "reference"},
    )
    assert switch.status_code == 200, switch.text
    assert workflow_engine.get_state(sid).meta["video_generation_mode"] == "reference"

    back = client.patch(
        f"/api/project/{sid}/models",
        headers=headers,
        json={"video_generation_mode": "first_frame"},
    )
    assert back.status_code == 400, back.text
    assert back.json()["detail"]["code"] == "reference_stage_disabled"
    assert workflow_engine.get_state(sid).meta["video_generation_mode"] == "reference"


def test_hidden_reference_empty_storyboard_clears_orphans_and_marks_stale(monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", False)
    sid = _new_session()

    def seed(state):
        state.artifacts["storyboard"] = _storyboard("s1")
        state.artifacts["reference_generation"] = _reference_artifact("s1")
        state.status["reference_generation"] = "completed"

    _seed(sid, seed)
    _seed(
        sid,
        lambda state: workflow_engine._sync_artifacts_cross_stages(
            state, WorkflowStage.STORYBOARD, {"episodes": []}
        ),
    )

    state = workflow_engine.get_state(sid)
    assert state.artifacts["reference_generation"]["scenes"] == []
    assert state.stage_progress["reference_generation"]["hidden_stale"] is True
    assert state.status["reference_generation"] == "reconfirm"


def test_hidden_reference_noop_sync_does_not_refresh_stale(monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", False)
    sid = _new_session()

    def seed(state):
        state.artifacts["storyboard"] = _storyboard("s1")
        state.artifacts["reference_generation"] = _reference_artifact("s1")
        state.status["reference_generation"] = "completed"

    _seed(sid, seed)
    calls: list[str] = []
    original = type(workflow_engine)._mark_hidden_reference_stale

    def _spy(self, state, **kwargs):
        calls.append(str(kwargs.get("reason") or ""))
        return original(self, state, **kwargs)

    monkeypatch.setattr(type(workflow_engine), "_mark_hidden_reference_stale", _spy)
    payload = _storyboard("s1")
    payload["episodes"][0]["segments"][0]["shots"][0]["visual_prompt"] = "new-prompt"
    _seed(sid, lambda state: workflow_engine._sync_artifacts_cross_stages(state, WorkflowStage.STORYBOARD, payload))
    assert calls == ["storyboard_sync"]

    _seed(sid, lambda state: workflow_engine._sync_artifacts_cross_stages(state, WorkflowStage.STORYBOARD, payload))
    assert calls == ["storyboard_sync"], "空操作保存不得刷新 hidden_stale"


def test_reference_generation_section_without_enable_defaults_true():
    clean = config_module._coerce_config({"reference_generation": {}})
    assert clean["reference_generation"]["enable"] is True


# ─────────────── T14/T15/T16/T18 ───────────────


def test_t14_config_toggle_does_not_cancel_inflight_run(monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", True)
    sid = _new_session()
    stop_event = workflow_engine.get_stop_event(sid)
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", False)
    workflow_engine.recalculate_loaded_sessions()
    assert not stop_event.is_set()
    with pytest.raises(StageDisabledError):
        workflow_engine.prepare_stage_execution(sid, "reference_generation", {})


def test_t15_env_override_and_commented_example(monkeypatch):
    base = copy.deepcopy(Config.CONFIG)
    monkeypatch.setattr(config_module, "_load_env_sources", lambda: {"VC_REFERENCE_GENERATION__ENABLE": "false"})
    effective, info = config_module._apply_env_overrides(base)
    assert effective["reference_generation"]["enable"] is False
    assert "reference_generation.enable" in info["fields"]

    candidates = [
        Path.cwd() / ".env.example",
        Path("/tmp/vc/.env.example"),
        *(parent / ".env.example" for parent in Path(__file__).resolve().parents),
    ]
    explicit = os.environ.get("VIDEOCLAW_ENV_EXAMPLE", "").strip()
    env_example = Path(explicit) if explicit else next((path for path in candidates if path.exists()), candidates[0])
    text = env_example.read_text(encoding="utf-8")
    assert "# VC_REFERENCE_GENERATION__ENABLE=true" in text
    assert not any(line.startswith("VC_REFERENCE_GENERATION__ENABLE=") for line in text.splitlines())


def test_t16_reference_mode_skip_still_works_when_enabled(monkeypatch):
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", True)
    result = asyncio.run(
        ReferenceGeneratorAgent().process({"session_id": "sid-skip", "video_generation_mode": "reference"})
    )
    assert result["stage_completed"] is True
    assert result["payload"]["skip"]["mode"] == "reference"


def test_t18_reference_mode_does_not_require_i2i_but_requires_t2i(monkeypatch):
    monkeypatch.setattr(settings, "IMAGE_QUALITY_VLM_EVAL_ENABLED", False)
    values = {
        "llm_model": "llm",
        "vlm_model": "vlm",
        "image_t2i_model": "t2i",
        "video_dispatch_mode": "auto",
        "video_generation_mode": "reference",
    }
    _require_model_fields(values)
    values["image_t2i_model"] = ""
    with pytest.raises(HTTPException) as excinfo:
        _require_model_fields(values)
    assert excinfo.value.status_code == 400
