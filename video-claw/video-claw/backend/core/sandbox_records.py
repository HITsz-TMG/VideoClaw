"""Sandbox 记录发布与原子提交，供同步 router 和异步收尾器共同复用。"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Tuple

from core.resource_publisher import ResourcePublisher
from db.repositories.resource_commits import commit_sandbox_record


def replace_paths(node: Any, mapping: Mapping[str, str]) -> Any:
    if isinstance(node, dict):
        return {key: replace_paths(value, mapping) for key, value in node.items()}
    if isinstance(node, list):
        return [replace_paths(value, mapping) for value in node]
    if isinstance(node, str) and node in mapping:
        return mapping[node]
    return node


def record_view(row: Mapping[str, Any]) -> Dict[str, Any]:
    from datetime import datetime

    try:
        created = datetime.fromtimestamp(int(row.get("created_at") or 0) / 1000).isoformat()
    except (TypeError, ValueError):
        created = ""
    return {
        "id": str(row["record_id"]),
        "owner": str(row.get("owner") or ""),
        "tool": str(row.get("tool") or ""),
        "model": str(row.get("model") or ""),
        "input": row.get("input_json") or {},
        "output": row.get("output_json") or {},
        "files": list(row.get("files_json") or []),
        "created_at": created,
    }


def publish_sandbox_record(
    publisher: ResourcePublisher,
    *,
    tool: str,
    model: str,
    input_data: dict,
    output_data: dict,
    media: List[Tuple[str, str]] = (),
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """发布输出后，将记录、文件行和路径索引在同一事务中提交。"""
    result, rows, mapping = publisher.publish(media)
    output = replace_paths(output_data, mapping)
    public_files = [str(row["public_path"]) for row in rows]
    try:
        row = commit_sandbox_record(
            record={
                "record_id": publisher.resource_id,
                "owner": publisher.owner,
                "tool": tool,
                "model": model,
                "input": input_data,
                "output": output,
                "files": public_files,
            },
            files=rows,
            retained=(result or {}).get("operation_ids") or [],
            paths=public_files,
        )
    except BaseException:
        publisher.abort(result)
        raise
    publisher.mark_committed(result)
    return record_view(row), mapping


__all__ = ["publish_sandbox_record", "record_view", "replace_paths"]
