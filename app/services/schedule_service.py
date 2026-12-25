"""Daily 10:00 PM Asia/Karachi posting slot & 30-60 min pre-post approval window calculator."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.config import get_studio_config


def compute_schedule_status(now: datetime | None = None) -> dict[str, Any]:
    cfg = get_studio_config().schedule
    tz = ZoneInfo(cfg.timezone)
    local_now = (now.astimezone(tz) if now else datetime.now(tz))

    hour, minute = [int(x) for x in cfg.daily_post_time.split(":", 1)]
    post_today = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    window_open = post_today - timedelta(minutes=cfg.approval_lead_minutes_max)
    window_late = post_today - timedelta(minutes=cfg.approval_lead_minutes_min)

    if local_now < window_open:
        next_post = post_today
        state = "before_approval_window"
        approval_due_now = False
    elif window_open <= local_now <= post_today:
        next_post = post_today
        state = "approval_window_active"
        approval_due_now = True
    else:
        next_post = post_today + timedelta(days=1)
        state = "missed_or_after_post_slot"
        approval_due_now = False

    minutes_until_post = int((next_post - local_now).total_seconds() // 60)
    return {
        "timezone": cfg.timezone,
        "local_now_iso": local_now.isoformat(),
        "daily_post_time": cfg.daily_post_time,
        "approval_lead_minutes": [cfg.approval_lead_minutes_min, cfg.approval_lead_minutes_max],
        "today_approval_window_start": window_open.isoformat(),
        "today_approval_window_ideal_cutoff": window_late.isoformat(),
        "next_post_slot": next_post.isoformat(),
        "minutes_until_next_post": minutes_until_post,
        "state": state,
        "approval_due_now": approval_due_now,
        "target_platforms": cfg.target_platforms,
    }
