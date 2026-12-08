"""Read-only analytics queries over existing dispatch and business tables."""
from __future__ import annotations

from typing import Any, Dict, List

from db.database import transaction


class AnalyticsRepo:
    def usage_by_date(self, *, start_ms: int, end_ms: int) -> Dict[str, Any]:
        """按时间区间 [start_ms, end_ms) 统计各用户生成量：工号、生成视频份数、生成视频段数。"""
        with transaction() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        j.owner,
                        COALESCE(MAX(NULLIF(j.snapshot_json->>'owner_login', '')), j.owner) AS employee_id,
                        COUNT(DISTINCT COALESCE(NULLIF(j.execution_id, ''), j.batch_id))    AS video_count,
                        COUNT(*)                                                            AS segment_count
                    FROM video_dispatch_jobs j
                    LEFT JOIN (
                        SELECT job_id, MAX(finished_at) AS finished_at
                        FROM video_dispatch_attempts
                        GROUP BY job_id
                    ) a ON a.job_id = j.job_id
                    WHERE j.state = 'succeeded'
                      AND j.source_kind <> 'qualification'
                      AND COALESCE(a.finished_at, j.accepted_at) >= %s
                      AND COALESCE(a.finished_at, j.accepted_at) < %s
                    GROUP BY j.owner
                    ORDER BY segment_count DESC, video_count DESC, employee_id ASC
                    """,
                    (int(start_ms), int(end_ms)),
                )
                users: List[Dict[str, Any]] = [
                    {
                        "employee_id": str(row["employee_id"]),
                        "video_count": int(row["video_count"] or 0),
                        "segment_count": int(row["segment_count"] or 0),
                    }
                    for row in cur.fetchall()
                ]
        return {
            "total_users": len(users),
            "total_videos": sum(item["video_count"] for item in users),
            "total_segments": sum(item["segment_count"] for item in users),
            "users": users,
        }

    def queue_summary(self) -> Dict[str, Any]:
        """统计当前排队队列：排队人数、排队任务数（按 execution_id 兜底 batch_id）、排队视频段数及按池拆分。"""
        with transaction() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        COUNT(DISTINCT owner) AS queued_users,
                        COUNT(DISTINCT COALESCE(NULLIF(execution_id, ''), batch_id)) AS queued_tasks,
                        COUNT(*) AS queued_segments
                    FROM video_dispatch_jobs
                    WHERE state = 'queued'
                      AND source_kind <> 'qualification'
                    """
                )
                total = cur.fetchone() or {}
                cur.execute(
                    """
                    SELECT
                        COALESCE(profile_id, '') AS profile_id,
                        COUNT(DISTINCT owner) AS queued_users,
                        COUNT(DISTINCT COALESCE(NULLIF(execution_id, ''), batch_id)) AS queued_tasks,
                        COUNT(*) AS queued_segments
                    FROM video_dispatch_jobs
                    WHERE state = 'queued'
                      AND source_kind <> 'qualification'
                    GROUP BY COALESCE(profile_id, '')
                    ORDER BY queued_segments DESC, profile_id ASC
                    """
                )
                by_profile: List[Dict[str, Any]] = [
                    {
                        "profile_id": str(row["profile_id"]),
                        "queued_users": int(row["queued_users"] or 0),
                        "queued_tasks": int(row["queued_tasks"] or 0),
                        "queued_segments": int(row["queued_segments"] or 0),
                    }
                    for row in cur.fetchall()
                ]
        return {
            "queued_users": int(total.get("queued_users") or 0),
            "queued_tasks": int(total.get("queued_tasks") or 0),
            "queued_segments": int(total.get("queued_segments") or 0),
            "by_profile": by_profile,
        }

    def running_summary(self) -> Dict[str, Any]:
        """统计当前正在运行的用户生成状态：用户名、总任务数、总生成段数、已完成总段数等。"""
        with transaction() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        owner,
                        COALESCE(MAX(owner_login), owner) AS username,
                        COUNT(*)                          AS total_tasks,
                        SUM(seg_total)                    AS total_segments,
                        SUM(seg_done)                     AS completed_segments,
                        SUM(seg_running)                  AS running_segments,
                        SUM(seg_queued)                   AS queued_segments,
                        SUM(seg_failed)                   AS failed_segments
                    FROM (
                        SELECT
                            owner,
                            MAX(NULLIF(snapshot_json->>'owner_login', '')) AS owner_login,
                            COUNT(*)                                       AS seg_total,
                            COUNT(*) FILTER (WHERE state = 'succeeded')    AS seg_done,
                            COUNT(*) FILTER (
                                WHERE state NOT IN ('queued', 'succeeded', 'failed', 'cancelled')
                            )                                              AS seg_running,
                            COUNT(*) FILTER (WHERE state = 'queued')       AS seg_queued,
                            COUNT(*) FILTER (WHERE state = 'failed')       AS seg_failed
                        FROM video_dispatch_jobs
                        WHERE source_kind <> 'qualification'
                        GROUP BY owner, COALESCE(NULLIF(execution_id, ''), batch_id)
                        HAVING COUNT(*) FILTER (
                                   WHERE state NOT IN ('queued', 'succeeded', 'failed', 'cancelled')
                               ) > 0
                            OR (
                                   COUNT(*) FILTER (WHERE state = 'succeeded') > 0
                               AND COUNT(*) FILTER (WHERE state = 'queued') > 0
                               )
                    ) t
                    GROUP BY owner
                    ORDER BY running_segments DESC, total_segments DESC, username ASC
                    """
                )
                users: List[Dict[str, Any]] = [
                    {
                        "username": str(row["username"]),
                        "total_tasks": int(row["total_tasks"] or 0),
                        "total_segments": int(row["total_segments"] or 0),
                        "completed_segments": int(row["completed_segments"] or 0),
                        "running_segments": int(row["running_segments"] or 0),
                        "queued_segments": int(row["queued_segments"] or 0),
                        "failed_segments": int(row["failed_segments"] or 0),
                    }
                    for row in cur.fetchall()
                ]
        return {
            "running_users": len(users),
            "users": users,
        }
