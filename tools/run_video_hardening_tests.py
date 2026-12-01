"""只负责调度既有 Docker 测试镜像，不在宿主机导入或执行后端测试。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid


def main() -> int:
    parser = argparse.ArgumentParser(description="视频调度修正的隔离 Docker 测试入口")
    parser.add_argument("--source", type=Path)
    parser.add_argument("pytest_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    source = (args.source or root / "tmp_verify/dispatch_hardening_worktree/video-claw/video-claw/backend").resolve()
    fixture_config = root / "tmp_verify/dispatch_hardening/config.yaml"
    if not source.is_dir() or not fixture_config.is_file():
        parser.error("隔离源码或无供应商测试配置不存在，拒绝使用生产默认目录")

    # 只在内存中继承连接既有 PostgreSQL/MinIO 必需的环境；不落秘密文件、不打印值。
    inspected = subprocess.run(
        ["docker", "inspect", "video-claw-backend", "--format", "{{json .Config.Env}}"],
        check=True, capture_output=True, text=True,
    )
    inherited = {}
    for entry in json.loads(inspected.stdout):
        key, _, value = entry.partition("=")
        if key.startswith(("VC_DATABASE__", "VC_STORAGE__")):
            inherited[key] = value
    if not inherited.get("VC_DATABASE__DSN"):
        parser.error("无法取得既有数据库连接，拒绝猜测或使用宿主机后端")
    inherited.update({
        "VC_STORAGE__BUCKET": "videoclaw-test",
        "VC_STORAGE__SAVED_BUCKET": "videoclaw-test-saved",
        "VC_VIDEO_PROFILES_FILE": "/app/temp/hardening/video_profiles.yaml",
        "VC_VIDEO_DISPATCH__ENABLED": "true",
        "VC_USERS__MODE": "guip",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
    })
    network_info = subprocess.run(
        ["docker", "inspect", "video-claw-backend", "--format", "{{json .NetworkSettings.Networks}}"],
        check=True, capture_output=True, text=True,
    )
    networks = json.loads(network_info.stdout)
    if not networks:
        parser.error("既有后端没有可复用的 Compose 网络")
    environment = {**os.environ, **inherited}
    command = [
        "docker", "run", "--rm", "--pull=never",
        "--name", f"vc-hardening-tests-{uuid.uuid4().hex[:10]}",
        "--network", next(iter(networks)),
        "--tmpfs", "/app/code:rw", "--tmpfs", "/app/temp:rw", "--tmpfs", "/app/data:rw",
        "--workdir", "/app",
    ]
    for key in inherited:
        command.extend(["--env", key])
    for entry in (
        "api", "core", "db", "storage", "models", "pipelines", "prompts", "templates", "tests",
        "config.py", "session.py", "__init__.py", "api_server.py", "config.yaml.example",
    ):
        command.extend(["--mount", f"type=bind,source={source / entry},target=/app/{entry},readonly"])
    command.extend(["--mount", f"type=bind,source={fixture_config},target=/app/config.yaml,readonly"])
    env_example = root / ".env.example"
    if env_example.is_file():
        command.extend(["--mount", f"type=bind,source={env_example},target=/app/.env.example,readonly"])
    pytest_args = args.pytest_args
    if pytest_args[:1] == ["--"]:
        pytest_args = pytest_args[1:]
    if not pytest_args:
        parser.error("必须明确指定容器内测试文件或收集命令")
    command.extend([
        "--entrypoint", "/app/.venv/bin/python", "video-claw-backend-test:latest",
        "-B", "-m", "pytest", "-p", "no:cacheprovider", "-p", "pytest_asyncio.plugin",
        *pytest_args,
    ])
    print("已有测试镜像；隔离源码；临时code/temp/data；仅测试桶；所有pytest在Docker内执行", flush=True)
    return subprocess.run(command, env=environment).returncode


if __name__ == "__main__":
    sys.exit(main())
