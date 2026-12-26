"""Project isolation and the five-role product architecture."""
from pathlib import Path

import pytest

from app.agents.registry import AGENT_REGISTRY, PERFORMANCE_AGENT_IDS, PROJECT_AGENT_IDS
from app.config import get_settings, get_studio_config
from app.db.models import ApprovalDecision, ProjectPhotoSelection, ProjectSlot, SourceAsset
from app.db.session import get_session_factory
from app.orchestrator.engine import MasterOrchestrator
from app.providers.stock.base import RawPhotoCandidate
from app.schemas.domain import JobStatus, WorkflowStage
from app.storage import get_storage
from tests.conftest import make_textured_nature_like_fixture


def test_agent_registry_has_exactly_five_specialist_roles():
    assert len(AGENT_REGISTRY) == 5
    assert len(PROJECT_AGENT_IDS) == 4
    assert len(PERFORMANCE_AGENT_IDS) == 1
    video = next(agent for agent in AGENT_REGISTRY if agent.id == "video_production_specialist")
    assert video.implementation == ("MotionDirectorAgent", "VideoProductionAgent")


def test_active_project_limit_and_photo_selection_are_project_local(isolated_env: Path):
    settings = get_settings()
    orch = MasterOrchestrator(settings, get_studio_config(), get_storage())
    photo = make_textured_nature_like_fixture(isolated_env / "source.jpg")
    candidate = RawPhotoCandidate(
        origin="manual_upload",
        local_path=photo,
        category="dark_forest",
        title="Shared Library Photo",
        license_name="user_owned_or_licensed",
        usage_permitted=True,
        authenticity_verified=True,
    )

    with get_session_factory()() as db:
        asset, error = orch.research_agent.ingest_single_file(db, photo, candidate)
        assert error is None and asset is not None
        db.commit()

        first_project, first_job = orch.create_project(db, "Project One", "dark_forest", auto_advance=True)
        assert first_job.current_stage == WorkflowStage.PHOTO_SELECTION.value
        assert first_job.status == JobStatus.AWAITING_SELECTION.value

        job_id, selected_ids = orch.select_project_photos(
            db, first_project.id, source_asset_ids=[asset.id, asset.id]
        )
        assert job_id == first_job.id
        assert selected_ids == [asset.id]
        assert first_job.current_stage == WorkflowStage.MOTION_PLANNING.value
        assert first_job.status == JobStatus.READY_FOR_PRODUCTION.value
        assert first_job.source_asset_id == asset.id
        assert db.get(SourceAsset, asset.id).approval_status == "pending"
        assert db.query(ProjectPhotoSelection).filter_by(project_id=first_project.id).count() == 1
        assert db.query(ApprovalDecision).filter_by(job_id=first_job.id, gate="source_approval").count() == 0

        second_project, second_job = orch.create_project(
            db, "Project Two", "dark_forest", auto_advance=True
        )
        assert second_job.current_stage == WorkflowStage.PHOTO_SELECTION.value
        assert second_job.status == JobStatus.AWAITING_SELECTION.value
        third_project, _ = orch.create_project(db, "Project Three", "dark_forest", auto_advance=False)
        assert [first_project.id, second_project.id, third_project.id]
        assert db.query(ProjectSlot).filter(ProjectSlot.project_id.is_not(None)).count() == 3

        with pytest.raises(ValueError, match="All three active project slots"):
            orch.create_project(db, "Project Four", "dark_forest", auto_advance=False)

        assert first_job.project_id == first_project.id
        assert second_job.project_id == second_project.id
