"""Tests for Google Flow manual provider, paid API guards, pause/resume/stop, and restart recovery."""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from app.config import get_settings, get_studio_config
from app.db.models import AuditEvent, ProductionJob
from app.db.session import get_session_factory
from app.orchestrator.engine import MasterOrchestrator
from app.providers.video import build_video_provider
from app.schemas.domain import ApprovalDecisionType, JobStatus, WorkflowStage
from app.storage import get_storage
from app.worker.service import BackgroundWorkerService
from tests.conftest import make_textured_nature_like_fixture


def test_paid_video_apis_blocked_by_default(isolated_env: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ALLOW_PAID_VIDEO_APIS", "false")
    get_settings.cache_clear()
    settings = get_settings()

    with pytest.raises(RuntimeError, match="Paid video APIs are disabled"):
        build_video_provider("kling", settings)
    with pytest.raises(RuntimeError, match="Paid video APIs are disabled"):
        build_video_provider("veo", settings)

    # Google Flow manual-assisted provider works with zero paid/unofficial APIs
    provider = build_video_provider("google_flow", settings)
    assert provider.name == "google_flow"


def test_google_flow_handoff_no_paid_or_unofficial_api(isolated_env: Path):
    settings = get_settings()
    studio_cfg = get_studio_config()
    storage = get_storage()
    orch = MasterOrchestrator(settings, studio_cfg, storage)

    inbox = settings.resolve_path(settings.photos_inbox_dir) / "foggy_roads"
    make_textured_nature_like_fixture(inbox / "foggy_road_01.jpg", width=1080, height=1920, seed=9)

    with get_session_factory()() as db:
        job = orch.create_job(
            db,
            title="Foggy Forest Road",
            category="foggy_roads",
            video_provider="google_flow",
            target_duration_sec=12.0,
            dry_run=False,
            auto_advance=True,
        )
        assert job.current_stage == WorkflowStage.SOURCE_APPROVAL.value

        job = orch.record_source_approval(db, job.id, ApprovalDecisionType.APPROVED, notes="Approved real photo")
        assert job.current_stage == WorkflowStage.VIDEO_GENERATION.value
        assert job.status == JobStatus.AWAITING_DROPIN.value

        # Verify handoff metadata explicitly guarantees no paid/unofficial API was used
        vg = job.video_generations[0]
        meta = vg.provider_response_json
        assert meta["provider_mode"] == "manual_assisted_google_flow"
        assert meta["uses_unofficial_api"] is False
        assert meta["paid_api_called"] is False
        assert job.id in meta["expected_path"]


def test_pause_resume_stop_and_restart_recovery(isolated_env: Path):
    settings = get_settings()
    studio_cfg = get_studio_config()
    storage = get_storage()
    orch = MasterOrchestrator(settings, studio_cfg, storage)

    inbox = settings.resolve_path(settings.photos_inbox_dir) / "dark_forest"
    make_textured_nature_like_fixture(inbox / "forest_rec_01.jpg", width=1080, height=1920, seed=11)

    with get_session_factory()() as db:
        job = orch.create_job(
            db,
            title="Recovery Test Forest",
            category="dark_forest",
            video_provider="google_flow",
            dry_run=True,
            auto_advance=False,
        )
        job_id = job.id

        # Pause -> Resume -> Stop -> Resume
        job = orch.pause_job(db, job_id)
        assert job.status == JobStatus.PAUSED.value
        job = orch.resume_job(db, job_id)
        assert job.status == JobStatus.PENDING.value
        job = orch.stop_job(db, job_id)
        assert job.status == JobStatus.STOPPED.value
        job = orch.resume_job(db, job_id)
        assert job.status == JobStatus.PENDING.value

        # Simulate unclean shutdown / Windows reboot while job was 'running'
        job.status = JobStatus.RUNNING.value
        db.commit()

    # Start background worker -> must automatically recover stuck job and advance it to source_approval
    worker = BackgroundWorkerService(poll_interval_sec=0.2)
    worker.start()
    try:
        deadline = time.time() + 10.0
        while time.time() < deadline:
            with get_session_factory()() as db:
                refreshed = db.get(ProductionJob, job_id)
                if refreshed and refreshed.status == JobStatus.AWAITING_APPROVAL.value:
                    break
            time.sleep(0.2)

        snap = worker.get_snapshot()
        assert snap.recovered_on_start == 1

        # Verify pause / resume / clean stop
        worker.pause()
        time.sleep(0.4)
        assert worker.get_snapshot().state == "paused"
        worker.resume()
        time.sleep(0.4)
        assert worker.get_snapshot().state == "running"
    finally:
        worker.stop(timeout_sec=5.0)

    assert not worker.is_alive()
    assert worker.get_snapshot().state == "stopped"

    with get_session_factory()() as db:
        refreshed = db.get(ProductionJob, job_id)
        assert refreshed is not None
        assert refreshed.current_stage == WorkflowStage.SOURCE_APPROVAL.value
        assert refreshed.status == JobStatus.AWAITING_APPROVAL.value
        rec_event = db.query(AuditEvent).filter_by(job_id=job_id, event_type="job_recovered_after_restart").first()
        assert rec_event is not None
