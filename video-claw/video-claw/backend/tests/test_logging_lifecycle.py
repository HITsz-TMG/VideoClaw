"""日志队列收尾：停止幂等、退出前刷新、停止后写日志不抛异常。"""
from __future__ import annotations

import logging

from api import logging_config


def test_stop_concurrent_logging_is_idempotent(monkeypatch):
    calls = []

    class FakeListener:
        def stop(self):
            calls.append(1)

    monkeypatch.setattr(logging_config, "_listener", FakeListener())
    logging_config.stop_concurrent_logging()
    logging_config.stop_concurrent_logging()
    assert calls == [1]
    logging.getLogger("vc.after_stop").info("after stop must not raise")


def test_setup_and_stop_flush_pending_records(monkeypatch, capsys):
    monkeypatch.setattr(logging_config, "_listener", None)
    root = logging.getLogger()
    old_handlers = list(root.handlers)
    old_level = root.level
    try:
        logging_config.setup_concurrent_logging()
        logging.getLogger("vc.flush").info("before-stop-marker")
        logging_config.stop_concurrent_logging()
        logging.getLogger("vc.flush").info("after-stop-marker")
    finally:
        root.handlers[:] = old_handlers
        root.setLevel(old_level)
        logging_config._listener = None
    output = capsys.readouterr().out
    assert "before-stop-marker" in output


def test_listener_is_recreated_after_stop(monkeypatch, capsys):
    monkeypatch.setattr(logging_config, "_listener", None)
    root = logging.getLogger()
    old_handlers = list(root.handlers)
    old_level = root.level
    try:
        logging_config.setup_concurrent_logging()
        logging.getLogger("vc.first").info("first-lifespan-marker")
        logging_config.stop_concurrent_logging()
        logging_config.setup_concurrent_logging()
        logging.getLogger("vc.second").info("second-lifespan-marker")
        logging_config.stop_concurrent_logging()
    finally:
        root.handlers[:] = old_handlers
        root.setLevel(old_level)
        logging_config._listener = None
    output = capsys.readouterr().out
    assert "first-lifespan-marker" in output
    assert "second-lifespan-marker" in output
