"""单后端发送授权/配置替换的短闸门；不得覆盖网络、物化或等待。"""
from __future__ import annotations

import threading
from functools import wraps

# 只串行化最终数据库授权和有效配置替换，不提供远端分布式 fencing。
SEND_GATE = threading.RLock()


class InFlightConfigConflict(ValueError):
    error_code = "in_flight_dependency"

    def __init__(self, dependencies):
        super().__init__("受管实例仍有在途或未完成收尾，必须先排空")
        self.dependencies = list(dependencies)

    def payload(self):
        return {"code": "video_dispatch_error", "error_code": self.error_code,
                "reason": str(self), "dependencies": self.dependencies}


class EndpointBindingError(RuntimeError):
    error_code = "endpoint_binding_unknown"


def gated_write(function):
    @wraps(function)
    def guarded(*args, **kwargs):
        with SEND_GATE:
            return function(*args, **kwargs)
    return guarded


def guard_configuration(previous, candidate):
    from core.video_dispatch_runtime import get_dispatch_runtime
    runtime = get_dispatch_runtime()
    guard = getattr(runtime.service, "validate_config_change", None) if runtime else None
    if callable(guard):
        guard(previous, candidate)


def guard_pool(previous, candidate):
    from core.video_dispatch_runtime import get_dispatch_runtime
    runtime = get_dispatch_runtime()
    guard = getattr(runtime.service, "validate_pool_change", None) if runtime else None
    if callable(guard):
        guard(previous, candidate)
