#!/usr/bin/env python3
"""将 VideoClaw 工作流默认视频模式迁移为 reference。

默认只读检查；实际写入必须同时显式传入 --apply --confirm。
两份运行配置均被 gitignore，脚本只打印字段前后值，不输出文件其它内容。
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
TARGETS = (
    ROOT / "video-claw" / "video-claw" / "backend" / "config.yaml",
    ROOT / "data" / "config" / "config.yaml",
)
MODE_LINE = re.compile(r"^(\s*video_generation_mode:\s*)([A-Za-z0-9_]+)(\s*(?:#.*)?)$")
BACKUP_NAMES = {
    str(TARGETS[0]): "backend-config.yaml",
    str(TARGETS[1]): "data-config.yaml",
}


def _backup_path(path: Path, backup_dir: Optional[Path], stamp: str) -> Path:
    target_dir = backup_dir or path.parent
    label = BACKUP_NAMES.get(str(path.resolve()), path.name)
    return target_dir / f"{label}.bak-{stamp}"


def _migrate(path: Path, *, apply: bool, backup_dir: Optional[Path] = None) -> Optional[bool]:
    if not path.exists():
        print(f"SKIP {path}: 文件不存在")
        return False
    original = path.read_text(encoding="utf-8")
    lines = original.splitlines(keepends=True)
    matches = []
    in_generation = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not line[0].isspace():
            in_generation = stripped.startswith("generation:")
            continue
        if not in_generation:
            continue
        match = MODE_LINE.match(line.rstrip("\r\n"))
        if match:
            matches.append((index, match))
    if len(matches) > 1:
        print(f"ERROR {path}: generation 段内匹配到 {len(matches)} 处 video_generation_mode，拒绝自动迁移")
        return None
    changed = 0
    for index, match in matches:
        if match.group(2) == "reference":
            continue
        line = lines[index]
        lines[index] = f"{match.group(1)}reference{match.group(3)}"
        if line.endswith("\r\n"):
            lines[index] += "\r\n"
        elif line.endswith("\n"):
            lines[index] += "\n"
        changed += 1
    if not changed:
        print(f"OK   {path}: generation.video_generation_mode 已是 reference 或未找到字段")
        return False

    backup = _backup_path(path, backup_dir, datetime.now().strftime("%Y%m%d%H%M%S"))
    print(f"{'APPLY' if apply else 'DRY-RUN'} {path}: video_generation_mode -> reference (backup: {backup})")
    if not apply:
        return True

    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, backup)
    path.write_text("".join(lines), encoding="utf-8")
    print(f"BACKUP {backup}")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="迁移工作流默认视频模式为 reference")
    parser.add_argument("--apply", action="store_true", help="实际写入运行配置")
    parser.add_argument("--confirm", action="store_true", help="确认已备份并同意修改运行配置")
    parser.add_argument("--backup-dir", default="", help="备份目录；默认放在配置文件同目录，目录不可写时可指定可写路径")
    args = parser.parse_args()
    if args.apply and not args.confirm:
        parser.error("实际写入必须同时传入 --apply --confirm")
    backup_dir = Path(args.backup_dir).expanduser().resolve() if args.backup_dir else None
    results = [_migrate(target, apply=args.apply, backup_dir=backup_dir) for target in TARGETS]
    if any(result is None for result in results):
        return 2
    if not any(results):
        print("无需迁移")
    return 0


if __name__ == "__main__":
    sys.exit(main())
