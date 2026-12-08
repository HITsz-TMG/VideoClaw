"""选池策略：默认 busy 仍等、fallback 不粘会话、无推荐正常。"""
from __future__ import annotations

import sys

import pytest

from core.video_pool_selection import (
    MAX_STRICT_INT_DIGITS,
    PreparedVideoContract,
    choose_pool,
    parse_strict_int,
    resolve_contract_parameters,
    strict_integer_issues,
)


def _choose(**overrides):
    payload = {
        "mode": "first_frame",
        "explicit_profile_id": None,
        "default_profiles": {"first_frame": "default-pool"},
        "ready_profiles": {"default-pool", "other-pool"},
        "compatible_profiles": {"default-pool", "other-pool"},
    }
    payload.update(overrides)
    return choose_pool(**payload)


def test_explicit_ready_pool_is_user_source():
    choice = _choose(explicit_profile_id="other-pool")
    assert choice.profile_id == "other-pool"
    assert choice.source == "user"


def test_explicit_unavailable_pool_does_not_silently_fallback():
    choice = _choose(explicit_profile_id="offline-pool")
    assert choice.profile_id == "offline-pool"
    assert choice.error == "selected_pool_not_ready"


def test_default_ready_is_selected_even_if_busy():
    choice = _choose()
    assert choice.profile_id == "default-pool"
    assert choice.source == "admin_default"
    assert choice.error == ""


def test_default_not_ready_falls_back_to_first_ready_with_reason():
    choice = _choose(ready_profiles={"other-pool"})
    assert choice.profile_id == "other-pool"
    assert choice.source == "first_ready"
    assert choice.recommendation_reason == "default_not_ready"


def test_no_default_is_normal_not_an_error():
    choice = _choose(default_profiles={})
    assert choice.profile_id == "default-pool"
    assert choice.source == "first_ready"
    assert choice.recommendation_reason == "no_default"
    assert choice.error == ""


def test_no_ready_or_no_compatible_are_distinct():
    no_ready = _choose(ready_profiles=set(), compatible_profiles=set())
    assert no_ready.error == "no_ready_pool"
    assert no_ready.recommendation_reason == "default_not_ready"

    no_compatible = _choose(
        default_profiles={},
        ready_profiles={"other-pool"},
        compatible_profiles=set(),
    )
    assert no_compatible.error == "no_compatible_pool"
    assert no_compatible.recommendation_reason == "no_compatible_pool"


def test_prepared_contract_snapshot_is_self_contained():
    contract = PreparedVideoContract(
        profile_id="other-pool",
        revision=3,
        mode="first_frame",
        selection_source="first_ready",
        recommendation_reason="default_not_ready",
        parameters={"duration": 8, "resolution": "768P"},
    )
    snapshot = contract.to_snapshot()
    assert snapshot["profile_id"] == "other-pool"
    assert snapshot["parameters"] == {"duration": 8, "resolution": "768P"}
    assert "video_first_frame_model" not in snapshot


def test_fallback_preserves_admin_profile_order():
    choice = _choose(default_profiles={}, ready_profiles={"a", "b"}, compatible_profiles={"a", "b"},
                    profile_order=["b", "a"])
    assert choice.profile_id == "b"


def test_contract_parameters_reject_explicit_mismatch_and_keep_mode():
    contract = {"task": "fl2va", "ratios": ["16:9"], "resolutions": ["720P"],
                "fps": [24], "short_edge": 720, "duration": {"min": 4, "max": 15}}
    normalized, issues = resolve_contract_parameters("start_end_frame", contract,
                                                     {"video_ratio": "9:16", "video_duration": 20})
    assert normalized == {"resolution": "720P", "fps": 24, "short_edge": 720}
    assert {item["field"] for item in issues} == {"video_ratio", "video_duration"}
    normalized, issues = resolve_contract_parameters("start_end_frame", contract, {})
    assert issues == []
    assert normalized == {"ratio": "16:9", "resolution": "720P", "fps": 24, "short_edge": 720}
    normalized, issues = resolve_contract_parameters("start_end_frame", contract,
                                                     {"video_short_edge": 720, "video_fps": 24})
    assert issues == []
    assert normalized["short_edge"] == 720
    assert normalized["fps"] == 24


def test_multivalue_contract_requires_explicit_choice():
    contract = {"task": "fl2va", "ratios": ["16:9", "9:16"],
                "resolutions": ["720P", "1080P"], "fps": [24, 30],
                "short_edge": 720, "duration": {"min": 4, "max": 15}}
    normalized, issues = resolve_contract_parameters("first_frame", contract, {"duration": 5})
    assert normalized == {"duration": 5, "short_edge": 720}
    assert {(item["field"], item["code"]) for item in issues} == {
        ("video_ratio", "parameter_ambiguous"),
        ("video_resolution", "parameter_ambiguous"),
        ("video_fps", "parameter_ambiguous"),
    }


@pytest.mark.parametrize("value", ["abc", 24.5, True])
def test_integer_parameters_reject_invalid_values(value):
    contract = {"task": "fl2va", "ratios": ["16:9"], "resolutions": ["720P"],
                "fps": [24], "short_edge": 720, "duration": {"min": 4, "max": 15}}
    normalized, issues = resolve_contract_parameters(
        "first_frame", contract,
        {"duration": value, "fps": value, "short_edge": value},
    )
    assert normalized == {"ratio": "16:9", "resolution": "720P"}
    assert {(item["field"], item["code"]) for item in issues} == {
        ("video_duration", "parameter_invalid"),
        ("video_fps", "parameter_invalid"),
        ("video_short_edge", "parameter_invalid"),
    }


@pytest.mark.parametrize("digits", [4301, 5000])
def test_parse_strict_int_rejects_python_conversion_limit(digits):
    assert parse_strict_int("9" * digits) is None


def test_explicit_digit_limit_does_not_depend_on_interpreter_configuration():
    get_limit = getattr(sys, "get_int_max_str_digits", None)
    set_limit = getattr(sys, "set_int_max_str_digits", None)
    previous = get_limit() if get_limit is not None else None
    if set_limit is not None:
        set_limit(0)
    try:
        accepted = "9" * MAX_STRICT_INT_DIGITS
        rejected = "9" * (MAX_STRICT_INT_DIGITS + 1)
        assert parse_strict_int(accepted) == int(accepted)
        assert parse_strict_int("-" + accepted) == -int(accepted)
        assert parse_strict_int(rejected) is None
        assert parse_strict_int(int(rejected)) is None
        issues = strict_integer_issues({"video_fps": rejected})
        assert issues[0]["field"] == "video_fps"
        assert issues[0]["code"] == "parameter_invalid"
    finally:
        if set_limit is not None and previous is not None:
            set_limit(previous)


def test_integer_parameters_accept_integer_strings_without_truncation():
    contract = {"task": "fl2va", "ratios": ["16:9"], "resolutions": ["720P"],
                "fps": [24], "short_edge": 720, "duration": {"min": 4, "max": 15}}
    normalized, issues = resolve_contract_parameters(
        "first_frame", contract, {"duration": "5", "fps": "24", "short_edge": "720"},
    )
    assert issues == []
    assert normalized["duration"] == 5
    assert normalized["fps"] == 24
    assert normalized["short_edge"] == 720


def test_fallback_is_not_sticky_for_next_execution():
    first = _choose(ready_profiles={"other-pool"})
    assert first.profile_id == "other-pool"
    second = _choose()
    assert second.profile_id == "default-pool"
    assert second.source == "admin_default"


def _short_edge_map_contract():
    return {
        "task": "fl2va",
        "ratios": ["16:9", "9:16"],
        "resolutions": ["480P", "768P"],
        "short_edge": {"480P": 480, "768P": 768},
        "fps": [24],
        "duration": {"min": 5, "max": 15},
    }


def test_short_edge_mapping_follows_selected_resolution():
    normalized, issues = resolve_contract_parameters(
        "first_frame",
        _short_edge_map_contract(),
        {"ratio": "16:9", "resolution": "480P", "duration": 5},
    )
    assert issues == []
    assert normalized["short_edge"] == 480

    normalized, issues = resolve_contract_parameters(
        "first_frame",
        _short_edge_map_contract(),
        {"ratio": "16:9", "resolution": "768P", "duration": 5},
    )
    assert issues == []
    assert normalized["short_edge"] == 768


def test_short_edge_mapping_rejects_explicit_mismatch():
    normalized, issues = resolve_contract_parameters(
        "first_frame",
        _short_edge_map_contract(),
        {"ratio": "16:9", "resolution": "480P", "short_edge": 768, "duration": 5},
    )
    assert "short_edge" not in normalized
    assert any(item["code"] == "short_edge_incompatible" for item in issues)
