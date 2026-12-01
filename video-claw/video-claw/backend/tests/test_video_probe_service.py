"""ProbeService：真实 HTTP 解析、singleflight、周期/退避与占位拒绝。"""
from __future__ import annotations

import threading
from types import SimpleNamespace

import httpx
import pytest

from core.video_dispatch_service import SharedObservationLedger
from core.video_instance_probe import ProbeObservation
from core.video_probe_service import ProbeService


class _Clock:
    def __init__(self, value: float = 1000.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


def _instance(
    *,
    instance_id: str = "i1",
    kind: str = "vllm_omni",
    jobs_url: str = "http://video-01.internal:8000/v1/videos",
    metrics_url: str = "",
    labels: dict | None = None,
):
    return SimpleNamespace(
        instance_id=instance_id,
        enabled=True,
        probe={
            "kind": kind,
            "jobs_url": jobs_url,
            "metrics_url": metrics_url,
            "labels": labels or {},
        },
    )


def _service(handler, *, clock: _Clock | None = None) -> tuple[ProbeService, _Clock]:
    moment = clock or _Clock()
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return (
        ProbeService(client=client, clock=moment, wall_clock=moment),
        moment,
    )


def test_vllm_sync_metric_busy_even_when_async_list_empty():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/metrics":
            return httpx.Response(200, text='vllm_omni:num_requests_running{model="h3"} 1\nvllm_omni:num_requests_waiting{model="h3"} 0\n')
        return httpx.Response(200, json={"data": [], "has_more": False})

    service, _ = _service(handler)
    instance = _instance(metrics_url="http://video-01.internal:8000/metrics", labels={"model": "h3"})
    observation = service.probe(instance)
    service.close()
    assert observation.state == "busy"
    assert observation.detail["sync_coverage"] is True
    assert calls == ["/v1/videos", "/metrics"]


def test_vllm_missing_or_invalid_sync_metric_is_not_idle():
    for text in ("", "vllm_omni:num_requests_running 0\n",
                 "vllm_omni:num_requests_running NaN\nvllm_omni:num_requests_waiting 0\n"):
        def handler(request, value=text):
            return httpx.Response(200, text=value) if request.url.path == "/metrics" else httpx.Response(
                200, json={"data": [], "has_more": False})
        service, _ = _service(handler)
        observation = service.probe(_instance(metrics_url="http://video-01.internal:8000/metrics"))
        service.close()
        assert observation.state == "unknown"
        assert observation.detail["sync_coverage"] is False


def test_final_observation_requires_new_network_round_after_boundary():
    calls = []

    def handler(request):
        calls.append(1)
        if request.url.path == "/metrics":
            return httpx.Response(200, text="vllm_omni:num_requests_running 0\nvllm_omni:num_requests_waiting 0\n")
        return httpx.Response(200, json={"data": [], "has_more": False})

    service, clock = _service(handler, clock=_Clock(1000.0))
    service._sleep = lambda seconds: setattr(clock, "value", clock.value + seconds)
    instance = _instance(metrics_url="http://video-01.internal:8000/metrics")
    service.probe(instance, waiting=True)
    assert len(calls) == 2
    clock.value = 1001
    sample = service.observe_final(instance, after_epoch=1001, deadline_epoch=1010)
    service.close()
    assert sample.state == "idle"
    assert 1005.0 <= sample.observed_at <= 1006.0
    assert len(calls) == 4


def test_final_observation_keeps_epoch_from_same_network_result():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/metrics":
            return httpx.Response(200, text="vllm_omni:num_requests_running 0\nvllm_omni:num_requests_waiting 0\n")
        return httpx.Response(200, json={"data": [], "has_more": False})

    service, clock = _service(handler, clock=_Clock(1000.0))
    service._sleep = lambda seconds: setattr(clock, "value", clock.value + seconds)
    instance = _instance(metrics_url="http://video-01.internal:8000/metrics")
    original_probe = service.probe
    captured = {}

    def interleaved_probe(*args, **kwargs):
        observation = original_probe(*args, **kwargs)
        captured["probe_epoch"] = observation.epoch
        clock.value += 10
        service.check(instance)
        captured["check_epoch"] = service.last_observation("i1")[1]
        return observation

    service.probe = interleaved_probe
    sample = service.observe_final(instance, after_epoch=1001, deadline_epoch=1020)
    service.close()
    assert sample.state == "idle"
    assert sample.observed_at == captured["probe_epoch"]
    assert captured["check_epoch"] > captured["probe_epoch"]
    assert len(calls) == 4


def test_vllm_pagination_busy_on_later_page():
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(dict(request.url.params))
        if "after" not in request.url.params:
            return httpx.Response(
                200,
                json={
                    "data": [{"id": "c1", "status": "completed"}],
                    "has_more": True,
                    "last_id": "c1",
                },
            )
        return httpx.Response(
            200,
            json={
                "data": [{"id": "b1", "status": "in_progress"}],
                "has_more": False,
            },
        )

    service, _ = _service(handler)
    observation = service.probe(_instance())
    service.close()

    assert observation.state == "busy"
    assert len(calls) == 2
    assert calls[1]["after"] == "c1"


def test_sglang_metrics_busy_html_404_and_missing_are_not_idle():
    metrics = (
        'sglang:diffusion_num_running_reqs{role="decode",replica="0"} 1\n'
        'sglang:diffusion_num_queue_reqs{role="decode",replica="0"} 0\n'
    )

    def bushy(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=metrics)

    service, _ = _service(bushy)
    instance = _instance(
        kind="sglang_diffusion",
        metrics_url="http://video-01.internal:30010/metrics",
        labels={"role": "decode", "replica": "0"},
    )
    assert service.probe(instance).state == "busy"
    service.close()

    for response in (
        httpx.Response(200, text="<html>not metrics</html>"),
        httpx.Response(404, text="missing"),
        httpx.Response(200, text=""),
    ):
        service, _ = _service(lambda request, resp=response: resp)
        observation = service.probe(instance)
        service.close()
        assert observation.state in ("unknown", "unreachable")
        assert observation.state != "idle"


def test_singleflight_only_one_http_call():
    started = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        started.set()
        assert release.wait(2)
        return httpx.Response(200, json={"data": [], "has_more": False})

    service, _ = _service(handler)
    instance = _instance()
    results: dict = {}

    def worker() -> None:
        results["first"] = service.probe(instance)

    thread = threading.Thread(target=worker)
    thread.start()
    assert started.wait(2)
    second = service.probe(instance)
    release.set()
    thread.join()
    service.close()

    assert second is None
    assert len(calls) == 1


def test_check_allows_different_instances_concurrently():
    started_one = threading.Event()
    started_two = threading.Event()
    release = threading.Event()
    errors = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/i1":
            started_one.set()
        elif request.url.path == "/i2":
            started_two.set()
        if not release.wait(2):
            raise TimeoutError("test did not release checks")
        return httpx.Response(200, json={"data": [], "has_more": False})

    service, _ = _service(handler)

    def check(instance_id: str) -> None:
        try:
            service.check(_instance(instance_id=instance_id, jobs_url=f"http://video-01.internal:8000/{instance_id}"))
        except BaseException as exc:
            errors.append(exc)

    first = threading.Thread(target=check, args=("i1",), daemon=True)
    second = threading.Thread(target=check, args=("i2",), daemon=True)
    first.start()
    assert started_one.wait(2)
    second.start()
    assert started_two.wait(1), "不同实例的 check 被全局锁误拒"
    release.set()
    first.join(3)
    second.join(3)
    service.close()
    assert not first.is_alive() and not second.is_alive()
    assert errors == []


def test_check_rejects_only_same_instance_and_releases_lock():
    started = threading.Event()
    release = threading.Event()

    def handler(request: httpx.Request) -> httpx.Response:
        started.set()
        if not release.wait(2):
            raise TimeoutError("test did not release check")
        return httpx.Response(200, json={"data": [], "has_more": False})

    service, _ = _service(handler)
    instance = _instance()

    def check() -> None:
        service.check(instance)

    thread = threading.Thread(target=check, daemon=True)
    thread.start()
    assert started.wait(2)
    with pytest.raises(RuntimeError, match="i1"):
        service.check(instance)
    release.set()
    thread.join(3)
    service.close()
    assert not thread.is_alive()
    assert service.check(instance).state in ("idle", "unknown")


def test_newer_check_result_is_not_overwritten_by_older_probe():
    started = threading.Event()
    release = threading.Event()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            started.set()
            if not release.wait(2):
                raise TimeoutError("test did not release old probe")
            return httpx.Response(200, json={
                "data": [{"id": "remote-old", "status": "in_progress"}], "has_more": False,
            })
        return httpx.Response(200, json={"data": [], "has_more": False})

    service, _ = _service(handler)
    old_instance = _instance(jobs_url="http://video-01.internal:8000/old")
    new_instance = _instance(jobs_url="http://video-01.internal:8000/new")
    errors = []

    def old_probe() -> None:
        try:
            service.probe(old_instance)
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=old_probe, daemon=True)
    thread.start()
    assert started.wait(2)
    assert service.check(new_instance).state == "idle"
    release.set()
    thread.join(3)
    service.close()
    assert not thread.is_alive() and errors == []
    assert service.last_observation("i1")[0].state == "idle"


def test_waiting_cadence_and_idle_cadence_are_separate():
    calls: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1.0)
        return httpx.Response(200, json={"data": [], "has_more": False})

    service, clock = _service(handler)
    instance = _instance()
    service.probe(instance, waiting=True)
    clock.value += 4.9
    assert len(calls) == 1
    clock.value += 0.1
    service.probe(instance, waiting=True)
    assert len(calls) == 2
    service.close()

    calls.clear()
    service, clock = _service(handler)
    service.probe(instance, waiting=False)
    clock.value += 29.9
    assert len(calls) == 1
    clock.value += 0.1
    service.probe(instance, waiting=False)
    assert len(calls) == 2
    service.close()


def test_on_demand_is_limited_to_five_seconds():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json={"data": [], "has_more": False})

    service, clock = _service(handler)
    instance = _instance()
    service.probe(instance, waiting=False)
    clock.value += 3
    service.probe(instance, on_demand=True)
    assert len(calls) == 1
    clock.value += 2
    service.probe(instance, on_demand=True)
    assert len(calls) == 2
    service.close()


def test_failure_backoff_15_30_60():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(500, text="boom")

    service, clock = _service(handler)
    instance = _instance()
    service.probe(instance, waiting=True)  # unknown, next allowed +15
    clock.value += 14.9
    service.probe(instance, waiting=True)
    assert len(calls) == 1
    clock.value += 0.1
    service.probe(instance, waiting=True)  # +30
    assert len(calls) == 2
    clock.value += 29.9
    service.probe(instance, waiting=True)
    assert len(calls) == 2
    clock.value += 0.1
    service.probe(instance, waiting=True)  # +60
    assert len(calls) == 3
    service.close()


def test_placeholder_address_never_sends_http():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise AssertionError("占位地址不得访问")

    service, _ = _service(handler)
    instance = _instance(jobs_url="http://video.example/v1/videos")
    observation = service.probe(instance)
    service.close()

    assert observation.state == "unknown"
    assert calls == []


def test_cached_observation_cannot_forge_second_idle():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [], "has_more": False})

    service, clock = _service(handler, clock=_Clock(1000.0))
    instance = _instance()
    first = service.observe_shared(instance)
    clock.value += 1
    second = service.observe_shared(instance)
    service.close()

    assert first is not None and second is not None
    assert first.state == "unknown"  # 缺sync指标时列表空闲也不构成shared idle
    assert first.observed_at == second.observed_at
    ledger = SharedObservationLedger()
    ledger.add("i1", first)
    ledger.add("i1", second)
    assert len(ledger.recent("i1", now=clock.value)) == 1
    assert ledger.two_idle("i1", now=clock.value) is False

def test_tick_probes_pool_members_concurrently():
    import time

    service = ProbeService()
    instances = [_instance(instance_id=f"i{index}") for index in range(4)]

    def slow_probe(instance, *, waiting=False, on_demand=False):
        time.sleep(0.15)
        return ProbeObservation("idle", "now", "complete")

    service.probe = slow_probe
    try:
        started = time.monotonic()
        results = service.tick(instances)
        elapsed = time.monotonic() - started
    finally:
        service.close()
    assert set(results) == {"i0", "i1", "i2", "i3"}
    assert elapsed < 0.5
