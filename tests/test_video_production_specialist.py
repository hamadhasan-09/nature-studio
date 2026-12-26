"""Stage 3: one durable motion and Flow production record per selected project photo."""
from __future__ import annotations

from pathlib import Path
import os
import time
from PIL import Image, ImageOps
import pytest

from app.config import get_settings, get_studio_config
from app.db.models import (
    ApprovalDecision, MotionPlanRecord, ProjectPhotoSelection, ProductionJob, QualityInspection,
    SourceAsset, VideoGeneration,
)
from app.db.session import get_session_factory
from app.orchestrator.engine import MasterOrchestrator
from app.providers.stock.base import RawPhotoCandidate
from app.schemas.agents import QACheckResult, QualityReport
from app.schemas.domain import JobStatus, RecommendedAction, WorkflowStage
from app.services import flow_handoff
from app.services.flow_handoff import latest_handoff, verify_handoff
from app.storage import get_storage
from tests.conftest import make_textured_nature_like_fixture


def _ingest_photo(orch, db, path: Path, *, title: str, category: str, description: str,
                  seed: int, invert: bool = False):
    make_textured_nature_like_fixture(path, width=360, height=640, seed=seed)
    if invert:
        with Image.open(path) as opened:
            ImageOps.invert(opened.convert("RGB")).save(path, format="JPEG", quality=95)
    candidate = RawPhotoCandidate(
        origin="manual_upload",
        local_path=path,
        category=category,
        title=title,
        description=description,
        license_name="user_owned_or_licensed",
        usage_permitted=True,
        authenticity_verified=True,
    )
    asset, error = orch.research_agent.ingest_single_file(db, path, candidate)
    assert error is None and asset is not None
    db.commit()
    return asset


def test_each_selected_photo_gets_an_independent_flow_handoff(isolated_env: Path):
    cfg = get_studio_config()
    cfg.source_spec.min_width = 180
    cfg.source_spec.min_height = 320
    orch = MasterOrchestrator(get_settings(), cfg, get_storage())
    with get_session_factory()() as db:
        forest = _ingest_photo(
            orch, db, isolated_env / "forest.jpg", title="Still Pines Beside a Lake",
            category="dark_forest", description="Pine trees and a calm lake under low fog", seed=11,
        )
        coast = _ingest_photo(
            orch, db, isolated_env / "coast.jpg", title="Quiet Ocean Waves",
            category="ocean_coastlines", description="Small waves and thin sea mist near a rocky shore",
            seed=12, invert=True,
        )
        project, initial_job = orch.create_project(db, "Two Quiet Scenes", "dark_forest", auto_advance=False)
        first_id, selected_ids = orch.select_project_photos(
            db, project.id, source_asset_ids=[forest.id, coast.id, forest.id]
        )
        assert selected_ids == [forest.id, coast.id]
        assert db.query(ProjectPhotoSelection).filter_by(project_id=project.id).count() == 2

        jobs = db.query(ProductionJob).filter_by(project_id=project.id).all()
        by_asset = {job.source_asset_id: job for job in jobs}
        assert set(by_asset) == {forest.id, coast.id}
        assert len({job.id for job in jobs}) == 2
        assert first_id == by_asset[forest.id].id == initial_job.id
        assert all(job.status == JobStatus.READY_FOR_PRODUCTION.value for job in jobs)

        # A repeated selection is idempotent, and selecting the same photo into another project is isolated.
        orch.select_project_photos(db, project.id, source_asset_ids=[forest.id, coast.id])
        assert db.query(ProductionJob).filter_by(project_id=project.id).count() == 2
        other_project, _ = orch.create_project(db, "Separate Project", "dark_forest", auto_advance=False)
        other_job_id, _ = orch.select_project_photos(db, other_project.id, source_asset_ids=[forest.id])
        assert other_job_id != by_asset[forest.id].id

        prepared = {}
        for asset_id, job in by_asset.items():
            result = orch.prepare_photo_flow_handoff(db, job.id)
            assert result.status == JobStatus.AWAITING_DROPIN.value, result.last_error
            plan = db.query(MotionPlanRecord).filter_by(job_id=job.id).one()
            generation = db.query(VideoGeneration).filter_by(job_id=job.id).one()
            assert generation.source_asset_id == asset_id
            assert plan.plan_json["source_asset_id"] == asset_id
            record, metadata = latest_handoff(db, job.id)
            assert record is not None and metadata is not None
            handoff = metadata["handoff"]
            assert handoff["project_id"] == project.id
            assert handoff["source_asset_id"] == asset_id
            assert Path(handoff["original_path"]).is_file()
            assert Path(handoff["source_path"]).is_file()
            verify_handoff(handoff, job.id)
            assert handoff["uses_unofficial_api"] is False
            assert handoff["paid_api_called"] is False
            prepared[asset_id] = handoff

        assert prepared[forest.id]["job_id"] != prepared[coast.id]["job_id"]
        assert prepared[forest.id]["source_path"] != prepared[coast.id]["source_path"]
        forest_prompt = prepared[forest.id]["prompt_text"].lower()
        coast_prompt = prepared[coast.id]["prompt_text"].lower()
        assert "still pines beside a lake" in forest_prompt and "pine trees" in forest_prompt
        assert "quiet ocean waves" in coast_prompt and "waves" in coast_prompt
        for prompt in (forest_prompt, coast_prompt):
            assert "photorealistic" in prompt
            assert "completely stationary" in prompt
            assert "no pan, tilt, zoom" in prompt
            assert "no transitions or cuts" in prompt
            assert "do not add" in prompt
        assert "camera movement" in by_asset[forest.id].motion_plans[0].negative_prompt_text

        # Preparing the same photo twice returns the saved handoff without creating another video record.
        orch.prepare_photo_flow_handoff(db, by_asset[forest.id].id)
        assert db.query(VideoGeneration).filter_by(job_id=by_asset[forest.id].id).count() == 1


def test_project_clip_import_keeps_photo_association_and_rejects_stale_or_duplicate(
    isolated_env: Path, monkeypatch,
):
    cfg = get_studio_config()
    cfg.source_spec.min_width = 180
    cfg.source_spec.min_height = 320
    orch = MasterOrchestrator(get_settings(), cfg, get_storage())
    with get_session_factory()() as db:
        first = _ingest_photo(
            orch, db, isolated_env / "first.jpg", title="First Forest",
            category="dark_forest", description="Evergreen trees in fog", seed=19,
        )
        second = _ingest_photo(
            orch, db, isolated_env / "second.jpg", title="Second Forest",
            category="dark_forest", description="Pine forest in light rain", seed=20, invert=True,
        )
        project, _ = orch.create_project(db, "Import Association", "dark_forest", auto_advance=False)
        orch.select_project_photos(db, project.id, source_asset_ids=[first.id, second.id])
        jobs = {job.source_asset_id: job for job in db.query(ProductionJob).filter_by(project_id=project.id).all()}
        for job in jobs.values():
            orch.prepare_photo_flow_handoff(db, job.id)

        monkeypatch.setattr(flow_handoff, "validate_flow_video", lambda _path: {
            "has_video": True, "duration_sec": 12, "video_duration_sec": 12,
            "width": 1080, "height": 1920, "fps": 30,
        })
        clip = isolated_env / "manual-flow.mp4"
        clip.write_bytes(b"validated test clip")
        os.utime(clip, (time.time(), time.time()))
        flow_handoff.queue_flow_clip(db, get_settings(), jobs[first.id].id, clip, received_upload=True)
        imported = db.query(VideoGeneration).filter_by(
            job_id=jobs[first.id].id, status="awaiting_dropin"
        ).order_by(VideoGeneration.created_at.desc()).first()
        assert imported is not None and imported.source_asset_id == first.id
        metadata = imported.provider_response_json or {}
        assert metadata["flow_import"]["job_id"] == jobs[first.id].id
        assert metadata["handoff"]["source_asset_id"] == first.id

        with pytest.raises(ValueError, match="already been imported"):
            flow_handoff.queue_flow_clip(db, get_settings(), jobs[second.id].id, clip, received_upload=True)

        stale = isolated_env / "stale.mp4"
        stale.write_bytes(b"different validated clip")
        old_time = (time.time_ns() - 30_000_000_000) / 1_000_000_000
        os.utime(stale, (old_time, old_time))
        with pytest.raises(ValueError, match="predates"):
            flow_handoff.queue_flow_clip(db, get_settings(), jobs[second.id].id, stale, received_upload=True)
        assert jobs[second.id].status == JobStatus.AWAITING_DROPIN.value


def test_corrupt_flow_download_is_rejected_before_import(isolated_env: Path, monkeypatch):
    cfg = get_studio_config()
    cfg.source_spec.min_width = 180
    cfg.source_spec.min_height = 320
    orch = MasterOrchestrator(get_settings(), cfg, get_storage())
    with get_session_factory()() as db:
        photo = _ingest_photo(
            orch, db, isolated_env / "corrupt-source.jpg", title="Corrupt Check",
            category="dark_forest", description="Evergreen trees", seed=43,
        )
        project, _ = orch.create_project(db, "Corrupt Clip", "dark_forest", auto_advance=False)
        job_id, _ = orch.select_project_photos(db, project.id, source_asset_ids=[photo.id])
        job = orch.prepare_photo_flow_handoff(db, job_id)
        clip = isolated_env / "corrupt.mp4"
        clip.write_bytes(b"not an encoded video")
        monkeypatch.setattr(flow_handoff, "probe_video", lambda _path: (_ for _ in ()).throw(RuntimeError("bad mp4")))
        with pytest.raises(ValueError, match="FFprobe"):
            flow_handoff.queue_flow_clip(db, get_settings(), job.id, clip, received_upload=True)
        record, metadata = latest_handoff(db, job.id)
        assert record is not None and metadata is not None
        assert "flow_import" not in metadata
        assert db.query(VideoGeneration).filter_by(job_id=job.id).count() == 1
        assert job.status == JobStatus.AWAITING_DROPIN.value


def test_project_flow_quality_waits_for_sound_before_approval(isolated_env: Path, monkeypatch):
    cfg = get_studio_config()
    cfg.source_spec.min_width = 180
    cfg.source_spec.min_height = 320
    orch = MasterOrchestrator(get_settings(), cfg, get_storage())
    photo_path = make_textured_nature_like_fixture(isolated_env / "quality-source.jpg", 360, 640, seed=31)
    with get_session_factory()() as db:
        asset = _ingest_photo(
            orch, db, photo_path, title="Quality Forest", category="dark_forest",
            description="Pines and mist", seed=31,
        )
        project, _ = orch.create_project(db, "Quality Gate", "dark_forest", auto_advance=False)
        job_id, _ = orch.select_project_photos(db, project.id, source_asset_ids=[asset.id])
        job = db.get(ProductionJob, job_id)
        assert job is not None
        video_bytes = isolated_env / "normalized.mp4"
        video_bytes.write_bytes(b"normalized preview fixture bytes")
        get_storage().put_file(video_bytes, "videos/normalized/quality-gate.mp4", content_type="video/mp4")
        video = VideoGeneration(
            job_id=job.id,
            source_asset_id=asset.id,
            provider="google_flow",
            status="completed",
            normalized_storage_key="videos/normalized/quality-gate.mp4",
        )
        db.add(video)
        job.current_stage = WorkflowStage.QUALITY_INSPECTION.value
        job.status = JobStatus.PENDING.value
        db.commit()
        db.refresh(video)

        def set_report(passed: bool):
            return QualityReport(
                inspector_backend="test_cv",
                video_generation_id=video.id,
                passed=passed,
                overall_score=88 if passed else 35,
                recommended_action=RecommendedAction.APPROVE_READY if passed else RecommendedAction.MANUAL_REVIEW,
                checks=[QACheckResult(name="camera_stationary_pan", passed=passed, measured=0 if passed else 18)],
                defects=[] if passed else [{"code": "camera_pan_detected", "severity": "critical",
                                            "description": "Global camera movement exceeded the lock limit."}],
                metrics={"max_camera_pan_px": 0 if passed else 18},
                summary="Motion checks passed." if passed else "Camera movement detected.",
            )

        report_holder = {"report": set_report(True)}
        monkeypatch.setattr(orch.quality_inspector, "run", lambda *args, **kwargs: report_holder["report"])
        orch._run_quality_inspection_stage(db, job)
        assert job.current_stage == WorkflowStage.SOUND_RESEARCH.value
        assert job.status == JobStatus.AWAITING_SOUND.value
        assert db.query(QualityInspection).filter_by(job_id=job.id).one().passed is True
        assert db.query(ApprovalDecision).filter_by(job_id=job.id, gate="human_approval").count() == 0

        # A second photo/job shows a detected camera move as a rejection and never opens final approval.
        second_photo = _ingest_photo(
            orch, db, isolated_env / "quality-source-two.jpg", title="Second Quality Forest",
            category="dark_forest", description="Trees in fog", seed=32, invert=True,
        )
        second_project, _ = orch.create_project(db, "Rejected Quality Gate", "dark_forest", auto_advance=False)
        second_job_id, _ = orch.select_project_photos(db, second_project.id, source_asset_ids=[second_photo.id])
        second_job = db.get(ProductionJob, second_job_id)
        assert second_job is not None
        second_video = VideoGeneration(
            job_id=second_job.id, source_asset_id=second_photo.id, provider="google_flow", status="completed",
            normalized_storage_key="videos/normalized/quality-gate.mp4",
        )
        db.add(second_video)
        second_job.current_stage = WorkflowStage.QUALITY_INSPECTION.value
        second_job.status = JobStatus.PENDING.value
        db.commit()
        db.refresh(second_video)
        report_holder["report"] = QualityReport(
            inspector_backend="test_cv",
            video_generation_id=second_video.id,
            passed=False,
            overall_score=35,
            recommended_action=RecommendedAction.MANUAL_REVIEW,
            checks=[QACheckResult(name="camera_stationary_pan", passed=False, measured=18,
                                  details="Camera pan detected.")],
            defects=[],
            metrics={"max_camera_pan_px": 18},
            summary="Camera movement detected.",
        )
        orch._run_quality_inspection_stage(db, second_job)
        assert second_job.status == JobStatus.FAILED.value
        assert "Camera movement" in second_job.last_error
        assert db.query(ApprovalDecision).filter_by(job_id=second_job.id, gate="human_approval").count() == 0
