"""Complete local-only Flow workflow using a clearly marked synthetic fixture."""
from __future__ import annotations

import subprocess

from app.config import get_settings, get_studio_config
from app.db.models import ExportBundle, QualityInspection
from app.db.session import get_session_factory
from app.media.tools import find_media_tool
from app.orchestrator.engine import MasterOrchestrator
from app.schemas.domain import ApprovalDecisionType
from app.services.flow_handoff import latest_handoff, queue_flow_clip
from app.storage import get_storage
from tests.conftest import make_textured_nature_like_fixture


def test_local_flow_research_to_export(isolated_env, monkeypatch):
    settings, cfg, storage = get_settings(), get_studio_config(), get_storage()
    cfg.source_spec.min_width, cfg.source_spec.min_height = 180, 320
    cfg.video_spec.width, cfg.video_spec.height, cfg.video_spec.fps = 180, 320, 20
    image = settings.resolve_path(settings.photos_inbox_dir) / "dark_forest" / "forest.jpg"
    make_textured_nature_like_fixture(image, 360, 640)
    orch = MasterOrchestrator(settings, cfg, storage)
    research = orch.research_agent.run
    monkeypatch.setattr(orch.research_agent, "run", lambda db, category: research(
        db, category, include_local=True, include_pexels=False, include_unsplash=False))
    from app.providers.llm.gemini_client import GeminiVisionClient
    monkeypatch.setattr(GeminiVisionClient, "generate_json_from_images",
                        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("Unexpected paid call")))
    with get_session_factory()() as db:
        job = orch.create_job(db, title="Fixture forest", category="dark_forest", video_provider="google_flow",
                              target_duration_sec=10)
        assert job.status == "awaiting_approval" and job.current_stage == "source_approval"
        job = orch.record_source_approval(db, job.id, ApprovalDecisionType.APPROVED)
        assert job.status == "awaiting_dropin", job.last_error
        _, handoff = latest_handoff(db, job.id)
        clip = isolated_env / "flow-fixture.mp4"
        subprocess.run([find_media_tool("ffmpeg"), "-v", "error", "-y", "-loop", "1",
                        "-i", handoff["handoff"]["source_path"], "-t", "10", "-vf", "scale=720:1280",
                        "-r", "20", "-c:v", "libx264", "-preset", "ultrafast", "-threads", "2",
                        "-pix_fmt", "yuv420p", str(clip)], check=True)
        queue_flow_clip(db, settings, job.id, clip, received_upload=True)
        job = orch.advance_until_gate(db, job.id)
        assert job.status == "awaiting_approval", job.last_error
        qa = db.query(QualityInspection).filter_by(job_id=job.id).one()
        assert qa.passed, qa.report_json
        # The isolated fixture simulates a verified input for the Flow gate.
        # Mark it honestly before producing the test-only export.
        job.source_asset.is_synthetic_test_fixture = True
        job.source_asset.authenticity_verified = False
        db.commit()
        job = orch.record_human_approval(db, job.id, ApprovalDecisionType.APPROVED)
        assert job.status == "completed", job.last_error
        bundle = db.get(ExportBundle, job.export_bundle_id)
        assert bundle.integrity_status == "verified"
        assert bundle.manifest_json["auto_published"] is False
        assert bundle.manifest_json["source_provenance"]["is_synthetic_test_fixture"] is True
