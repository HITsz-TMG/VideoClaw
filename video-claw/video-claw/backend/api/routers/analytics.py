"""Backend-only analytics endpoints for monitoring user usage and dispatch status."""
from __future__ import annotations

from datetime import date as Date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool

from api.routers.video_resources import build_resource_summary
from core.identity import CurrentUser, require_admin
from db.repositories.analytics import AnalyticsRepo

router = APIRouter(prefix="/api/analytics", tags=["Analytics"])


def _parse_date(value: str, field_name: str) -> Date:
    try:
        return Date.fromisoformat(value.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"{field_name} 格式错误，应为 YYYY-MM-DD",
        ) from exc


def _resolve_date_range(
    date: Optional[str],
    start_date: Optional[str],
    end_date: Optional[str],
) -> tuple[Date, Date, int, int]:
    local_now = datetime.now().astimezone()
    tz = local_now.tzinfo
    if date:
        start = end = _parse_date(date, "date")
    elif start_date or end_date:
        start = _parse_date(start_date or end_date or "", "start_date")
        end = _parse_date(end_date or start_date or "", "end_date")
    else:
        start = end = local_now.date()
    if start > end:
        raise HTTPException(status_code=400, detail="start_date 不能晚于 end_date")
    start_dt = datetime(start.year, start.month, start.day, tzinfo=tz)
    end_dt = datetime(end.year, end.month, end.day, tzinfo=tz) + timedelta(days=1)
    return start, end, int(start_dt.timestamp() * 1000), int(end_dt.timestamp() * 1000)


@router.get("/usage")
async def get_usage_analytics(
    date: Optional[str] = Query(default=None, description="单日查询 YYYY-MM-DD，不传默认今天"),
    start_date: Optional[str] = Query(default=None, description="起始日期 YYYY-MM-DD（含）"),
    end_date: Optional[str] = Query(default=None, description="结束日期 YYYY-MM-DD（含）"),
    _: CurrentUser = Depends(require_admin),
):
    """按日期获取各用户生成量：工号、生成视频份数、生成视频段数。"""
    start, end, start_ms, end_ms = _resolve_date_range(date, start_date, end_date)
    summary = await run_in_threadpool(
        AnalyticsRepo().usage_by_date,
        start_ms=start_ms,
        end_ms=end_ms,
    )
    return {
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        **summary,
    }


@router.get("/running")
async def get_running_analytics(_: CurrentUser = Depends(require_admin)):
    """当前运行状态：正在运行的用户列表，含用户名、总任务数、总生成段数、已完成总段数。"""
    return await run_in_threadpool(AnalyticsRepo().running_summary)


@router.get("/queue")
async def get_queue_analytics(_: CurrentUser = Depends(require_admin)):
    """当前排队情况：排队人数、排队任务数、排队视频段数及按资源池拆分。"""
    return await run_in_threadpool(AnalyticsRepo().queue_summary)


@router.get("/resources")
async def get_resources_analytics(_: CurrentUser = Depends(require_admin)):
    """当前资源池运行情况：可用节点总数、空闲数、运行中、隔离中及按资源池拆分。"""
    return await run_in_threadpool(build_resource_summary)
