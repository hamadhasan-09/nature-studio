"""FastAPI endpoint integration tests."""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from tests.conftest import make_textured_nature_like_fixture


def test_api_health_config_and_upload_flow(isolated_env: Path):
    client = TestClient(app)

    r_health = client.get("/api/v1/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"
    assert r_health.json()["providers"]["publishing"]["auto_publish_enabled"] is False

    r_cfg = client.get("/api/v1/config")
    assert r_cfg.status_code == 200
    assert len(r_cfg.json()["categories"]) == 8
    assert r_cfg.json()["schedule"]["timezone"] == "Asia/Karachi"
    assert r_cfg.json()["schedule"]["daily_post_time"] == "22:00"

    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "Nature Studio" in r_home.text

    # Upload a source photo and run job through approval gates via HTTP
    img_path = make_textured_nature_like_fixture(isolated_env / "lake.jpg", width=1080, height=1920, seed=42)
    with img_path.open("rb") as f:
        r_up = client.post(
            "/api/v1/sources/upload",
            files={"file": ("lake.jpg", f, "image/jpeg")},
            data={
                "title": "Quiet Morning Lake",
                "category": "quiet_lakes_rivers",
                "attest_real_photograph": "true",
            },
        )
    assert r_up.status_code == 200, r_up.text
    asset_id = r_up.json()["id"]

    # Create job (awaits source approval)
    r_job = client.post("/api/v1/jobs", json={
        "title": "Morning Lake Reflection",
        "category": "quiet_lakes_rivers",
        "source_asset_id": asset_id,
        "video_provider": "manual",
        "target_duration_sec": 11.0,
        "dry_run": True,
        "auto_advance": True,
    })
    assert r_job.status_code == 200, r_job.text
    job_id = r_job.json()["id"]
    assert r_job.json()["current_stage"] == "source_approval"

    # Pending approvals endpoint reports it
    r_pend = client.get("/api/v1/approvals/pending")
    assert r_pend.status_code == 200
    assert len(r_pend.json()["source_approval_jobs"]) == 1

    # Approve source -> QA passes -> awaits human approval
    r_sa = client.post(f"/api/v1/jobs/{job_id}/source-approval", json={"decision": "approved"})
    assert r_sa.status_code == 200, r_sa.text
    assert r_sa.json()["current_stage"] == "human_approval"
    assert r_sa.json()["latest_qa_passed"] is True

    # Approve final -> export completes
    r_ha = client.post(f"/api/v1/jobs/{job_id}/human-approval", json={"decision": "approved"})
    assert r_ha.status_code == 200, r_ha.text
    assert r_ha.json()["status"] == "completed"
    assert r_ha.json()["export_bundle_id"] is not None

    # New project workflow goes directly from photo selection to Agent 2's input stage.
    r_project = client.post("/api/v1/projects", json={
        "title": "Second Lake Project",
        "category": "quiet_lakes_rivers",
        "video_provider": "manual",
        "dry_run": True,
    })
    assert r_project.status_code == 201, r_project.text
    project_id = r_project.json()["project_id"]
    assert r_project.json()["current_stage"] == "photo_selection"
    r_select = client.post(f"/api/v1/projects/{project_id}/photos/select", json={
        "source_asset_ids": [asset_id],
    })
    assert r_select.status_code == 200, r_select.text
    assert r_select.json()["handoff_stage"] == "motion_planning"
    assert r_select.json()["job_ids"] == [r_select.json()["job_id"]]
    r_project_photos = client.get(f"/api/v1/projects/{project_id}/photos")
    assert r_project_photos.status_code == 200, r_project_photos.text
    assert len(r_project_photos.json()) == 1
    assert r_project_photos.json()[0]["is_agent_2_input"] is True
    assert r_project_photos.json()[0]["production_job_id"] == r_select.json()["job_id"]
    assert r_project_photos.json()[0]["motion_plan_status"] == "Not prepared"
\n\ndef test_storage_diagnostics_reports_directory_state(isolated_env: Path):
    client = TestClient(app)
    response = client.get("/api/v1/diagnostics/storage")

    assert response.status_code == 200
    data = response.json()
    assert data["storage_backend"]
    assert set(data["directories"]) == {"photos_inbox", "ambient_audio", "manual_clips", "exports"}
    assert isinstance(data["all_directories_available"], bool)
    assert all(set(item) == {"exists", "is_directory"} for item in data["directories"].values())


