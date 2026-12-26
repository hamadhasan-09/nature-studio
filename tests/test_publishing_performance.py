"""Stage 6: mocked OAuth, explicit publishing, recovery, and real-metric records."""
from __future__ import annotations

import json
import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from app.config import get_settings, get_studio_config
from app.db.models import (
    AmbientAudioAsset, FinalEditRecord, FinalVideoApproval, FinalVideoVariant,
    ProductionJob, ProductionProject, PublishingMonitorTask, PublishingRecord,
    SocialAccount, SoundRecommendation, SoundResearchRun, SourceAsset, VideoGeneration,
)
from app.db.session import get_session_factory
from app.main import app
from app.providers.publishing.adapters import (
    InstagramAdapter, MetricsResult, OAuthTokens, ProviderFailure, TikTokAdapter, YouTubeAdapter,
)
from app.services.publishing import PublishingError, PublishingPerformanceAgent
from app.services.token_vault import TokenVault
from app.storage import get_storage


class TestVault:
    @staticmethod
    def seal(value: str) -> str:
        return "test:" + value

    @staticmethod
    def open(value: str) -> str:
        assert value.startswith("test:")
        return value[5:]


class FakeAdapter:
    def __init__(self, *, result=None, metrics=None):
        self.result = result or {"status": "published", "post_id": "mock-post-1",
                                 "url": "https://example.invalid/post/mock-post-1",
                                 "provider_result": {"mock": True}}
        self.metrics = metrics or MetricsResult("mock_official_api", {"views": 81, "likes": 9},
                                                {"shares": "Not returned by this mocked permission set."})

    def authorization_url(self, state):
        return "https://provider.invalid/authorize?state=" + state

    def exchange(self, _code):
        return OAuthTokens("mock-access", "mock-refresh", 3600, 86400,
                           ["user.info.basic"], "mock-user", "Mock Nature Account", {"open_id": "mock-user"})

    def refresh(self, _refresh):
        return OAuthTokens("mock-access-refreshed", "mock-refresh", 3600, 86400,
                           ["user.info.basic"], "mock-user", "Mock Nature Account", {"open_id": "mock-user"})

    def publish(self, _record, _path, _account, _token):
        return self.result

    def poll_publication(self, record, _account, _token):
        return {"status": record.status, "post_id": record.platform_post_id}

    def collect_metrics(self, _record, _account, _token):
        return self.metrics


def _approved_video(db, tmp_path: Path, platform: str = "instagram_reels"):
    cfg = get_studio_config()
    cfg.schedule.target_platforms = [platform]
    storage = get_storage()
    project = ProductionProject(title="Approved Publishing", category="dark_forest")
    db.add(project); db.flush()
    source_bytes = b"approved source photo placeholder"
    source_key = f"stage6/{project.id}/source.jpg"
    storage.put_bytes(source_bytes, source_key, "image/jpeg")
    source = SourceAsset(origin="manual_upload", category="dark_forest", title="Source photo",
                         storage_key=source_key, sha256=hashlib.sha256(source_bytes).hexdigest(),
                         width=1080, height=1920, license_name="user provided", usage_permitted=True,
                         approval_status="approved")
    db.add(source); db.flush()
    job = ProductionJob(project_id=project.id, source_asset_id=source.id, title="Approved Publishing",
                        category="dark_forest", status="ready_for_agent_5", current_stage="agent_5_handoff",
                        video_provider="google_flow")
    db.add(job); db.flush()
    video_bytes = b"mock final-stage source video bytes"
    video_key = f"stage6/{project.id}/agent2.mp4"
    storage.put_bytes(video_bytes, video_key, "video/mp4")
    video = VideoGeneration(job_id=job.id, source_asset_id=source.id, provider="google_flow", status="completed",
                            normalized_storage_key=video_key, sha256=hashlib.sha256(video_bytes).hexdigest(),
                            duration_sec=12, width=1080, height=1920, fps=30, is_synthetic_test_fixture=False)
    db.add(video); db.flush()
    audio_bytes = b"mock local sound bytes"
    audio_key = f"stage6/{project.id}/sound.wav"
    storage.put_bytes(audio_bytes, audio_key, "audio/wav")
    audio = AmbientAudioAsset(title="Forest stream", category_tags=["forest"], storage_key=audio_key,
                              sha256=hashlib.sha256(audio_bytes).hexdigest(), duration_sec=12,
                              license_name="user provided")
    db.add(audio); db.flush()
    sound_run = SoundResearchRun(job_id=job.id, project_id=project.id, video_generation_id=video.id,
                                 status="completed", candidate_count=1)
    db.add(sound_run); db.flush()
    recommendation = SoundRecommendation(
        run_id=sound_run.id, rank=1, source_key=f"local:{project.id}:1", source_type="local",
        platform="Local library", sound_name="Forest stream", creator="User library",
        local_audio_asset_id=audio.id, original_source_url="local", duration_sec=12,
        license_name="user provided", legal_platforms=[platform], usage_restrictions="User-provided",
    )
    db.add(recommendation); db.flush()
    edit = FinalEditRecord(job_id=job.id, project_id=project.id, video_generation_id=video.id,
                           sound_research_run_id=sound_run.id, status="ready_for_agent_5")
    db.add(edit); db.flush()
    final_bytes = b"mock approved Agent 4 final video bytes"
    final_key = f"stage6/{project.id}/final.mp4"
    thumbnail_key = f"stage6/{project.id}/thumb.jpg"
    storage.put_bytes(final_bytes, final_key, "video/mp4")
    storage.put_bytes(b"mock thumbnail", thumbnail_key, "image/jpeg")
    digest = hashlib.sha256(final_bytes).hexdigest()
    variant = FinalVideoVariant(
        final_edit_id=edit.id, job_id=job.id, video_generation_id=video.id,
        sound_recommendation_id=recommendation.id, ambient_audio_asset_id=audio.id,
        platform=platform, status="ready_for_approval", final_video_storage_key=final_key,
        thumbnail_storage_key=thumbnail_key, final_video_sha256=digest,
        source_video_sha256=video.sha256, source_audio_sha256=audio.sha256,
        duration_sec=12, width=1080, height=1920, fps=30,
        video_quality_report_json={"passed": True}, audio_quality_report_json={"passed": True},
        rights_basis="source_declared", legal_platforms=[platform],
        license_metadata_json={"license_name": "user provided"},
    )
    db.add(variant); db.flush()
    db.add(FinalVideoApproval(job_id=job.id, final_video_variant_id=variant.id,
                              final_video_sha256=digest, decision="approved", reviewer="Test User"))
    db.commit()
    return project, job, variant


def test_preview_requires_exact_approved_checksum_and_platform_rights(isolated_env: Path):
    with get_session_factory()() as db:
        _project, _job, variant = _approved_video(db, isolated_env)
        agent = PublishingPerformanceAgent(get_settings(), get_storage(), vault=TestVault)
        preview = agent.create_preview(db, variant_id=variant.id, platform="instagram_reels",
                                       title="Quiet forest", description="A calm forest stream.")
        assert preview.status == "preview"
        assert preview.final_video_sha256 == variant.final_video_sha256
        duplicate = agent.create_preview(db, variant_id=variant.id, platform="instagram_reels", title="Updated preview")
        assert duplicate.id == preview.id
        assert duplicate.title == "Updated preview"
        with pytest.raises(PublishingError, match="platform"):
            agent.create_preview(db, variant_id=variant.id, platform="tiktok")


def test_explicit_confirmation_publishes_mocked_post_and_creates_monitor_windows(isolated_env: Path, monkeypatch):
    settings = get_settings()
    settings.instagram_content_publishing_enabled = True
    fake = FakeAdapter()
    with get_session_factory()() as db:
        _project, _job, variant = _approved_video(db, isolated_env)
        account = SocialAccount(platform="instagram", platform_account_id="mock-user", account_name="Mock",
                                status="connected", permission_status="ready", scopes_json=["instagram_business_content_publishing"],
                                access_token_encrypted=TestVault.seal("access"))
        db.add(account)
        db.commit()
        agent = PublishingPerformanceAgent(settings, get_storage(), vault=TestVault)
        agent._adapter = lambda _platform: fake
        preview = agent.create_preview(db, variant_id=variant.id, platform="instagram_reels", title="Forest stream")
        with pytest.raises(PublishingError, match="explicit user confirmation"):
            agent.confirm(db, preview.id, confirmed=False)
        published = agent.confirm(db, preview.id, confirmed=True)
        assert published.status == "published"
        assert published.platform_post_id == "mock-post-1"
        assert published.final_video_sha256 == variant.final_video_sha256
        tasks = db.query(PublishingMonitorTask).filter_by(publishing_record_id=published.id).all()
        assert {task.window_key for task in tasks} == {"1h", "24h", "7d", "30d"}
        assert len(tasks) == 4


def test_missing_permissions_become_manual_handoff_and_never_fake_publication(isolated_env: Path):
    with get_session_factory()() as db:
        _project, _job, variant = _approved_video(db, isolated_env)
        agent = PublishingPerformanceAgent(get_settings(), get_storage(), vault=TestVault)
        preview = agent.create_preview(db, variant_id=variant.id, platform="instagram_reels", title="Quiet woods")
        result = agent.confirm(db, preview.id, confirmed=True)
        assert result.status == "manual_handoff"
        assert result.platform_post_id is None
        assert "no platform status is claimed" in result.last_error
        queue = agent.queue(db)
        assert queue[0]["status"] == "manual_handoff"
        assert queue[0]["handoff_url"] == "https://www.instagram.com/"


def test_oauth_state_is_single_use_and_account_scopes_are_recorded(isolated_env: Path):
    settings = get_settings()
    settings.tiktok_client_key = "mock-key"
    settings.tiktok_client_secret = "mock-secret"
    agent = PublishingPerformanceAgent(settings, get_storage(), vault=TestVault)
    fake = FakeAdapter()
    agent._adapter = lambda _platform: fake
    with get_session_factory()() as db:
        url = agent.oauth_start(db, "tiktok")
        state = parse_qs(urlparse(url).query)["state"][0]
        account = agent.oauth_callback(db, "tiktok", state, "mock-code")
        assert account.platform_account_id == "mock-user"
        assert account.access_token_encrypted == "test:mock-access"
        assert "user.info.basic" in account.scopes_json
        with pytest.raises(PublishingError, match="expired or was already used"):
            agent.oauth_callback(db, "tiktok", state, "mock-code")


def test_restart_marks_ambiguous_requests_and_overdue_local_schedules_for_review(isolated_env: Path):
    settings = get_settings()
    settings.instagram_content_publishing_enabled = True
    with get_session_factory()() as db:
        _project, _job, variant = _approved_video(db, isolated_env)
        db.add(SocialAccount(platform="instagram", platform_account_id="schedule-account", account_name="Mock",
                             status="connected", permission_status="ready",
                             scopes_json=["instagram_business_content_publishing"],
                             access_token_encrypted=TestVault.seal("access")))
        db.commit()
        agent = PublishingPerformanceAgent(settings, get_storage(), vault=TestVault)
        scheduled = agent.create_preview(db, variant_id=variant.id, platform="instagram_reels", mode="scheduled",
                                         scheduled_at=datetime.now(timezone.utc) + timedelta(hours=1),
                                         scheduled_timezone="UTC")
        agent.confirm(db, scheduled.id, confirmed=True)
        db.execute(update(PublishingRecord).where(PublishingRecord.id == scheduled.id).values(
            scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
        db.commit()
        recovered = agent.recover_after_restart(db)
        assert recovered == {"ambiguous": 0, "overdue": 1}
        assert db.get(PublishingRecord, scheduled.id).status == "needs_reconfirmation"
        requeued = agent.reschedule(db, scheduled.id,
                                    scheduled_at=datetime.now(timezone.utc) + timedelta(hours=2),
                                    scheduled_timezone="UTC", confirmed=True)
        assert requeued.status == "scheduled_local"
        # Model an in-flight provider request that was interrupted by a process restart.
        db.execute(update(PublishingRecord).where(PublishingRecord.id == scheduled.id).values(status="publishing"))
        db.commit()
        recovered = agent.recover_after_restart(db)
        assert recovered == {"ambiguous": 1, "overdue": 0}
        assert db.get(PublishingRecord, scheduled.id).status == "reconciliation_required"


def test_actual_metric_observation_preserves_missing_metric_reason(isolated_env: Path):
    settings = get_settings()
    settings.instagram_content_publishing_enabled = True
    fake = FakeAdapter()
    with get_session_factory()() as db:
        _project, _job, variant = _approved_video(db, isolated_env)
        db.add(SocialAccount(platform="instagram", platform_account_id="mock-user", account_name="Mock",
                             status="connected", permission_status="ready",
                             scopes_json=["instagram_business_content_publishing"],
                             access_token_encrypted=TestVault.seal("access")))
        db.commit()
        agent = PublishingPerformanceAgent(settings, get_storage(), vault=TestVault)
        agent._adapter = lambda _platform: fake
        preview = agent.create_preview(db, variant_id=variant.id, platform="instagram_reels", title="Forest")
        post = agent.confirm(db, preview.id, confirmed=True)
        task = db.query(PublishingMonitorTask).filter_by(publishing_record_id=post.id, window_key="1h").one()
        task.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
        agent._collect_due_metrics(db, datetime.now(timezone.utc))
        output = agent.performance(db)
        row = next(value for value in output["observations"] if value["post_id"] == post.id)
        assert row["metrics"] == {"views": 81, "likes": 9}
        assert row["unavailable"]["shares"].startswith("Not returned")
        assert row["status"] == "partial"
        assert output["recommendations"][0].startswith("Not enough actual")


def test_youtube_scheduled_upload_uses_private_publish_at_and_mocked_transport(tmp_path: Path):
    settings = get_settings()
    settings.youtube_client_id = "mock-client"
    settings.youtube_client_secret = "mock-secret"
    seen = {}

    def handler(request):
        if request.method == "POST" and request.url.path.endswith("/youtube/v3/videos"):
            seen["metadata"] = json.loads(request.content)
            return httpx.Response(200, headers={"Location": "https://upload.example.invalid/session"}, json={})
        if request.method == "PUT" and "session" in request.url.path:
            return httpx.Response(200, json={"id": "mock-youtube-id"})
        raise AssertionError(f"Unexpected mocked provider request: {request.method} {request.url}")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = YouTubeAdapter(settings, client)
    video = tmp_path / "approved.mp4"
    video.write_bytes(b"mock video bytes")
    scheduled = datetime(2030, 1, 2, 3, 4, tzinfo=timezone.utc)
    record = SimpleNamespace(mode="scheduled", scheduled_at=scheduled, title="Quiet creek",
                             description="Peaceful forest", hashtags_json=[], privacy_status="private")
    account = SimpleNamespace(scopes_json=["https://www.googleapis.com/auth/youtube.upload"])
    output = adapter.publish(record, video, account, "mock-token")
    assert output["status"] == "scheduled_remote"
    assert output["post_id"] == "mock-youtube-id"
    assert seen["metadata"]["status"] == {"privacyStatus": "private", "publishAt": "2030-01-02T03:04:00Z"}
    client.close()


def test_tiktok_draft_uses_official_inbox_endpoint_and_mocked_media_transfer(tmp_path: Path):
    settings = get_settings()
    settings.tiktok_client_key = "mock-key"
    settings.tiktok_client_secret = "mock-secret"
    calls = []

    def handler(request):
        calls.append((request.method, str(request.url)))
        if request.method == "POST" and request.url.path.endswith("/post/publish/inbox/video/init/"):
            return httpx.Response(200, json={"data": {"publish_id": "mock-publish-id",
                                                        "upload_url": "https://upload.example.invalid/tiktok"},
                                        "error": {"code": "ok"}})
        if request.method == "PUT" and "upload.example.invalid" in request.url.host:
            return httpx.Response(201)
        raise AssertionError(f"Unexpected mocked provider request: {request.method} {request.url}")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = TikTokAdapter(settings, client)
    video = tmp_path / "approved.mp4"
    video.write_bytes(b"mock video bytes")
    record = SimpleNamespace(mode="draft", title="Forest stream", description="Calm creek",
                             hashtags_json=[], privacy_status=None, interaction_settings_json={})
    account = SimpleNamespace(scopes_json=["video.upload"])
    output = adapter.publish(record, video, account, "mock-token")
    assert output["status"] == "processing"
    assert output["remote_publish_id"] == "mock-publish-id"
    assert calls[0][1].endswith("/post/publish/inbox/video/init/")
    assert calls[1][0] == "PUT"
    client.close()


def test_tiktok_direct_post_audit_and_permission_failures_are_explicit():
    settings = get_settings()
    settings.tiktok_client_key = "mock-key"
    settings.tiktok_client_secret = "mock-secret"
    called = []

    def handler(request):
        called.append(request.url.path)
        return httpx.Response(200, json={"data": {"privacy_level_options": ["PUBLIC_TO_EVERYONE", "SELF_ONLY"]},
                                        "error": {"code": "ok"}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = TikTokAdapter(settings, client)
    video = Path("unused.mp4")
    record = SimpleNamespace(mode="direct", title="Forest", description="Creek", hashtags_json=[],
                             privacy_status="PUBLIC_TO_EVERYONE", interaction_settings_json={})
    account = SimpleNamespace(scopes_json=["video.publish"])
    with pytest.raises(ProviderFailure, match="private viewing"):
        adapter.publish(record, video, account, "mock-token")
    assert len(called) == 1
    with pytest.raises(ProviderFailure, match="video.publish"):
        adapter.publish(record, video, SimpleNamespace(scopes_json=[]), "mock-token")
    client.close()


def test_instagram_reels_uses_mocked_container_and_publish_calls(tmp_path: Path):
    settings = get_settings()
    settings.instagram_app_id = "mock-app"
    settings.instagram_app_secret = "mock-secret"
    settings.instagram_content_publishing_enabled = True
    settings.s3_public_base_url = "https://media.example.invalid"
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.method == "POST" and request.url.path.endswith("/instagram-user/media"):
            assert request.url.params.get("media_type") == "REELS"
            assert request.url.params.get("video_url") == "https://media.example.invalid/videos/final.mp4"
            return httpx.Response(200, json={"id": "mock-container"})
        if request.method == "GET" and request.url.path.endswith("/mock-container"):
            return httpx.Response(200, json={"status_code": "FINISHED"})
        if request.method == "POST" and request.url.path.endswith("/instagram-user/media_publish"):
            return httpx.Response(200, json={"id": "mock-instagram-post"})
        raise AssertionError(f"Unexpected mocked provider request: {request.method} {request.url}")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = InstagramAdapter(settings, client)
    video = tmp_path / "approved.mp4"
    video.write_bytes(b"mock video bytes")
    record = SimpleNamespace(mode="direct", title="Quiet forest", description="Forest creek",
                             hashtags_json=[], final_video_storage_key="videos/final.mp4")
    account = SimpleNamespace(scopes_json=["instagram_business_content_publishing"], platform_account_id="instagram-user")
    output = adapter.publish(record, video, account, "mock-token")
    assert output["status"] == "published"
    assert output["post_id"] == "mock-instagram-post"
    assert len(calls) == 3
    client.close()


def test_instagram_without_insights_scope_labels_metrics_unavailable():
    settings = get_settings()
    adapter = InstagramAdapter(settings, httpx.Client(transport=httpx.MockTransport(
        lambda _request: (_ for _ in ()).throw(AssertionError("No request expected without permission")))))
    record = SimpleNamespace(platform_post_id="mock-post")
    account = SimpleNamespace(scopes_json=["instagram_business_basic"])
    result = adapter.collect_metrics(record, account, "mock-token")
    assert not result.metrics
    assert "Instagram insights permission is unavailable" in result.unavailable["views"]
    adapter.client.close()


def test_publishing_overview_api_returns_empty_local_first_state(isolated_env: Path):
    with TestClient(app) as client:
        response = client.get("/api/v1/publishing/overview")
    assert response.status_code == 200
    assert response.json()["accounts"] == []
    assert response.json()["queue"] == []
    assert response.json()["eligible_videos"] == []


def test_token_vault_round_trip_on_windows():
    sealed = TokenVault.seal("mock-sensitive-token")
    assert sealed.startswith("dpapi:")
    assert TokenVault.open(sealed) == "mock-sensitive-token"
