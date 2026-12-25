"""End-to-end Master Orchestrator tests covering gates, QA, export honesty, and stage history."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import get_settings, get_studio_config
from app.db.models import ExportBundle, MotionPlanRecord, QualityInspection, SourceAsset, StageRun
from app.db.session import get_session_factory
from app.orchestrator.engine import MasterOrchestrator
from app.providers.stock.base import RawPhotoCandidate
from app.schemas.domain import ApprovalDecisionType, JobStatus, WorkflowStage
from app.storage import get_storage
from tests.conftest import make_textured_nature_like_fixture


def test_full_pipeline_with_human_gates_and_export(isolated_env: Path):
    settings = get_settings()
    studio_cfg = get_studio_config()
    storage = get_storage()
    orch = MasterOrchestrator(settings, studio_cfg, storage)

    inbox = settings.resolve_path(settings.photos_inbox_dir) / "dark_forest"
    photo = make_textured_nature_like_fixture(inbox / "misty_pines_01.jpg", width=1080, height=1920)

    with get_session_factory()() as db:
        # 1. Start job -> runs Research -> pauses at Source Approval gate
        job = orch.create_job(
            db,
            title="Misty Pines at Dusk",
            category="dark_forest",
            video_provider="manual",
            target_duration_sec=11.0,
            dry_run=True,
            auto_advance=True,
        )
        assert job.current_stage == WorkflowStage.SOURCE_APPROVAL.value
        assert job.status == JobStatus.AWAITING_APPROVAL.value
        assert job.source_asset_id is not None

        # Cannot skip straight to human approval without source approval
        with pytest.raises(ValueError):
            orch.record_human_approval(db, job.id, ApprovalDecisionType.APPROVED)

        # 2. Approve source -> runs Motion Planning -> Video Generation (dry-run fixture) -> QA -> pauses at Human Approval
        job = orch.record_source_approval(db, job.id, ApprovalDecisionType.APPROVED, notes="Looks real")
        assert job.current_stage == WorkflowStage.HUMAN_APPROVAL.value
        assert job.status == JobStatus.AWAITING_APPROVAL.value

        plan = db.query(MotionPlanRecord).filter_by(job_id=job.id).first()
        assert plan is not None
        assert plan.plan_json["camera_lock"]["position"] == "completely_stationary"
        assert plan.plan_json["camera_lock"]["zoom_allowed"] is False

        qa = db.query(QualityInspection).filter_by(job_id=job.id).first()
        assert qa is not None
        assert qa.passed is True
        assert qa.report_json["is_synthetic_test_fixture"] is True

        # 3. Approve final output -> runs Export (NO auto-publishing)
        job = orch.record_human_approval(db, job.id, ApprovalDecisionType.APPROVED, notes="Ready to export")
        assert job.current_stage == WorkflowStage.EXPORT.value
        assert job.status == JobStatus.COMPLETED.value
        assert job.export_bundle_id is not None

        bundle = db.get(ExportBundle, job.export_bundle_id)
        assert bundle is not None
        assert bundle.manifest_json["auto_published"] is False
        assert bundle.manifest_json["video"]["is_synthetic_test_fixture"] is True
        assert "SYNTHETIC DRY-RUN TEST FIXTURE" in bundle.manifest_json["source_provenance"]["authenticity_disclaimer"]
        assert (Path(bundle.local_export_dir) / "video_9x16_1080x1920.mp4").exists()

        runs = db.query(StageRun).filter_by(job_id=job.id).all()
        stages_run = {r.stage for r in runs}
        assert stages_run == {"research", "motion_planning", "video_generation", "quality_inspection", "export"}


def test_ai_photo_never_claimed_real(isolated_env: Path):
    settings = get_settings()
    studio_cfg = get_studio_config()
    storage = get_storage()
    orch = MasterOrchestrator(settings, studio_cfg, storage)

    img = make_textured_nature_like_fixture(isolated_env / "ai_sample.jpg", width=1080, height=1920)
    cand = RawPhotoCandidate(
        origin="synthetic_fixture",
        local_path=img,
        category="cloudy_mountains",
        title="Synthetic Test Fixture",
        license_name="test_only",
        usage_permitted=False,
        is_ai_generated=True,
        is_synthetic_test_fixture=True,
        authenticity_verified=True,  # Intentionally try to lie -> agent must force False!
    )
    with get_session_factory()() as db:
        asset, err = orch.research_agent.ingest_single_file(db, img, cand)
        assert err is None
        assert asset is not None
        assert asset.authenticity_verified is False
        assert asset.is_ai_generated is True
        assert asset.is_synthetic_test_fixture is True
