"""Startup & pre-post (9:00-9:30 PM PKT for 10:00 PM slot) approval reminder checker.

Queries either the running FastAPI backend (/api/v1/approvals/pending) or the local DB directly,
prints a crisp status summary, and optionally displays a native Windows toast notification when
action is required (on PC logon or 30-60 minutes before the daily 22:00 Asia/Karachi slot).
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx

from app.config import get_settings
from app.db.models import ProductionJob, SourceAsset
from app.db.session import get_session_factory, init_db
from app.schemas.domain import JobStatus, WorkflowStage
from app.services.schedule_service import compute_schedule_status


def _fetch_pending_summary() -> dict:
    settings = get_settings()
    try:
        with httpx.Client(timeout=4.0) as client:
            resp = client.get(f"{settings.studio_api_base.rstrip('/')}/api/v1/approvals/pending")
            if resp.status_code == 200:
                return resp.json()
    except Exception:
        pass

    # Fallback: read DB directly if server isn't running yet
    init_db()
    with get_session_factory()() as db:
        src_jobs = db.query(ProductionJob).filter_by(
            current_stage=WorkflowStage.SOURCE_APPROVAL.value, status=JobStatus.AWAITING_APPROVAL.value
        ).all()
        fin_jobs = db.query(ProductionJob).filter_by(
            current_stage=WorkflowStage.HUMAN_APPROVAL.value, status=JobStatus.AWAITING_APPROVAL.value
        ).all()
        drop_jobs = db.query(ProductionJob).filter_by(status=JobStatus.AWAITING_DROPIN.value).all()
        pending_sources = db.query(SourceAsset).filter_by(approval_status="pending").count()
        return {
            "schedule": compute_schedule_status(),
            "pending_source_assets": pending_sources,
            "source_approval_jobs": [{"id": j.id, "title": j.title} for j in src_jobs],
            "human_approval_jobs": [{"id": j.id, "title": j.title} for j in fin_jobs],
            "awaiting_dropin_jobs": [{"id": j.id, "title": j.title} for j in drop_jobs],
            "total_action_required": pending_sources + len(src_jobs) + len(fin_jobs) + len(drop_jobs),
        }


def _windows_balloon_notify(title: str, body: str) -> None:
    if sys.platform != "win32":
        return
    safe_title = title.replace("'", "''")
    safe_body = body.replace("'", "''")
    ps = f"""
Add-Type -AssemblyName System.Windows.Forms
$n = New-Object System.Windows.Forms.NotifyIcon
$n.Icon = [System.Drawing.SystemIcons]::Information
$n.BalloonTipTitle = '{safe_title}'
$n.BalloonTipText = '{safe_body}'
$n.Visible = $true
$n.ShowBalloonTip(9000)
Start-Sleep -Seconds 2
$n.Dispose()
"""
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=False)


def main() -> int:
    summary = _fetch_pending_summary()
    sched = summary["schedule"]
    total = int(summary["total_action_required"])
    print(json.dumps(summary, indent=2))

    if total > 0 or sched["approval_due_now"]:
        msg = (
            f"Daily slot: {sched['daily_post_time']} {sched['timezone']} "
            f"({sched['minutes_until_next_post']} min left). "
            f"Pending — source approvals: {len(summary['source_approval_jobs'])}, "
            f"final approvals: {len(summary['human_approval_jobs'])}, "
            f"drop-ins: {len(summary['awaiting_dropin_jobs'])}, "
            f"unreviewed photos: {summary['pending_source_assets']}."
        )
        _windows_balloon_notify("Nature Studio — Approval Reminder", msg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
