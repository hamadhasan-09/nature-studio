"""Stage 4: local sound analysis, official discovery limits, and video-bound sound handoff."""
from __future__ import annotations

import math
import hashlib
import struct
import wave
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agents.sound_researcher import SoundResearchAgent, sound_research_output
from app.config import Settings, get_settings
from app.db.models import (
    AmbientAudioAsset, ProductionJob, ProductionProject, QualityInspection,
    SoundRecommendation, SoundResearchRun, SourceAsset, VideoGeneration,
)
from app.db.session import get_session_factory
from app.providers.sound.base import instagram_manual_discovery, youtube_manual_discovery
from app.providers.sound.tiktok_cml import TikTokCMLAdapter
from app.providers.sound.base import SoundCandidate
from app.agents.sound_researcher import _score_candidate
from app.services.ambient_audio import analyze_local_audio, scan_ambient_audio_folder
from app.storage import get_storage
from app.main import app


def _make_wav(path: Path, *, frequency: int, duration: float = 2.0, rate: int = 16000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(rate)
        frames = bytearray()
        for index in range(int(rate * duration)):
            value = int(2800 * math.sin(2 * math.pi * frequency * index / rate))
            frames.extend(struct.pack("<h", value))
        target.writeframes(bytes(frames))
    return path


def _make_video_job(db, *, title="Rainy pines and birds beside a stream", project_title="Sound Project"):
    project = ProductionProject(title=project_title, category="dark_forest")
    db.add(project)
    db.flush()
    source = SourceAsset(
        origin="manual_upload", category="dark_forest", title="Rainy Pine Forest",
        storage_key=f"photos/{project.id}.jpg", sha256=hashlib.sha256(project_title.encode()).hexdigest(),
        width=1080, height=1920, license_name="user_provided", usage_permitted=True,
    )
    db.add(source)
    db.flush()
    job = ProductionJob(
        project_id=project.id, source_asset_id=source.id, title=title,
        category="dark_forest", status="awaiting_sound", current_stage="sound_research",
        target_duration_sec=12.0,
    )
    db.add(job)
    db.flush()
    video = VideoGeneration(
        job_id=job.id, source_asset_id=source.id, provider="google_flow", status="completed",
        normalized_storage_key=f"videos/{project.id}.mp4", sha256=hashlib.sha256((project_title + " video").encode()).hexdigest(),
        duration_sec=12.0, width=1080, height=1920,
    )
    db.add(video)
    db.flush()
    db.add(QualityInspection(
        job_id=job.id, video_generation_id=video.id, passed=True, overall_score=94,
        recommended_action="approve_ready", inspector_backend="cv_deterministic",
    ))
    db.commit()
    return project, job, video


def test_local_recursive_scan_extracts_metadata_categories_and_skips_duplicate_bytes(isolated_env: Path):
    root = get_settings().resolve_path(get_settings().ambient_audio_dir)
    rain = _make_wav(root / "Rain" / "steady_rain.wav", frequency=240)
    duplicate = root / "nested" / "copy.wav"
    duplicate.parent.mkdir(parents=True, exist_ok=True)
    duplicate.write_bytes(rain.read_bytes())
    piano = _make_wav(root / "Piano" / "soft_piano.wav", frequency=440)
    before = rain.read_bytes()

    metadata = analyze_local_audio(rain, root)
    assert metadata["duration_sec"] == pytest.approx(2.0, abs=0.05)
    assert metadata["sample_rate"] == 16000
    assert metadata["channels"] == 1
    assert "rain" in metadata["category_tags"]
    assert metadata["signal"]["available"] is True
    assert "noise_floor_dbfs" in metadata["signal"]
    assert "estimated_rms_dbfs" in metadata["signal"]

    with get_session_factory()() as db:
        added = scan_ambient_audio_folder(db, get_storage())
        assert len(added) == 2
        assert scan_ambient_audio_folder(db, get_storage()) == []
        assert db.query(AmbientAudioAsset).count() == 2
        assert any("piano" in tag for asset in added for tag in asset.category_tags)
        assert all(asset.license_name == "user_provided_unverified" for asset in added)
    assert rain.read_bytes() == before
    assert piano.is_file()


def test_audio_category_rules_cover_common_nature_and_music_sounds(isolated_env: Path):
    root = get_settings().resolve_path(get_settings().ambient_audio_dir)
    expected = {
        "wind_in_pines.wav": "wind", "forest_birds.wav": "birds",
        "ocean_waves.wav": "ocean waves", "water_stream.wav": "water streams",
        "ambient_music.wav": "ambient music", "calm_instrumental.wav": "calm instrumental music",
    }
    for name, category in expected.items():
        path = _make_wav(root / name, frequency=350)
        assert category in analyze_local_audio(path, root)["category_tags"]


def test_tiktok_official_adapter_requires_credentials_and_explicit_app_approval(isolated_env: Path):
    settings = Settings(tiktok_client_key="key", tiktok_client_secret="secret", tiktok_cml_approved=False)
    result = TikTokCMLAdapter(settings).discover(country_code="GB", genre="AMBIENT", date_range="30DAY")
    assert result.status == "permission_required"
    assert result.candidates == []
    missing = TikTokCMLAdapter(Settings(tiktok_client_key="", tiktok_client_secret="")).discover()
    assert missing.status == "missing_credentials"


def test_tiktok_adapter_records_official_rank_history_preview_and_platform_scope(isolated_env: Path):
    requests: list[httpx.Request] = []
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/oauth/token/"):
            return httpx.Response(200, json={"access_token": "clt.test", "expires_in": 7200})
        return httpx.Response(200, json={"data": {"list": [{
            "rank_position": "4", "commercial_music_id": "12345", "commercial_music_name": "Quiet Dawn",
            "artist": "Example Artist", "duration": 60, "genres": ["AMBIENT"],
            "preview_url": "https://cdn.example/track.mp3", "trending_history": [
                {"date": "2026-12-23", "rank_position_daily": "7"},
                {"date": "2026-12-24", "rank_position_daily": "4"},
            ], "trending_song_clip": {"song_clip_id": "789", "preview_url": "https://cdn.example/clip.mp3", "duration": 18},
        }]}, "error": {"code": "ok"}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    settings = Settings(tiktok_client_key="key", tiktok_client_secret="secret", tiktok_cml_approved=True)
    result = TikTokCMLAdapter(settings, client).discover(country_code="GB", genre="AMBIENT", date_range="30DAY")
    client.close()
    assert result.status == "available"
    assert requests[1].url.params["country_code"] == "GB"
    assert requests[1].url.params["date_range"] == "30DAY"
    track = result.candidates[0]
    assert track.trending_rank == 4
    assert track.ranking_history[0] == {"date": "2026-12-23", "rank": 7}
    assert track.preview_url == "https://cdn.example/clip.mp3"
    assert track.platform_track_id == "12345"
    assert track.legal_platforms == ["tiktok"]
    assert "not a cross-platform" in track.usage_restrictions


def test_tiktok_platform_permission_failure_is_reported_without_fallback_stats(isolated_env: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/token/"):
            return httpx.Response(200, json={"access_token": "clt.test"})
        return httpx.Response(200, json={"data": {"list": []},
                                       "error": {"code": "scope_not_authorized", "log_id": "test-log"}})
    client = httpx.Client(transport=httpx.MockTransport(handler))
    settings = Settings(tiktok_client_key="key", tiktok_client_secret="secret", tiktok_cml_approved=True)
    result = TikTokCMLAdapter(settings, client).discover()
    client.close()
    assert result.status == "permission_required"
    assert result.candidates == []
    assert result.filters["error_code"] == "scope_not_authorized"


def test_scene_matching_prefers_relevant_calm_sound_and_duration(isolated_env: Path):
    context = {"environment_tags": ["rain", "forest ambience"], "scene_summary": "Rain falling in a forest",
               "category": "dark_forest", "movable_elements": ["leaves", "rain"]}
    relevant, relevant_score, _, _ = _score_candidate(
        SoundCandidate(source_key="rain", source_type="local", platform="Local library", sound_name="Rain",
                       duration_sec=14, tags=["rain", "forest ambience"]), context, 12
    )
    unrelated, unrelated_score, _, _ = _score_candidate(
        SoundCandidate(source_key="piano", source_type="local", platform="Local library", sound_name="Piano",
                       duration_sec=8, tags=["piano"]), context, 12
    )
    assert relevant_score > unrelated_score
    assert relevant_score > 0


def test_instagram_and_youtube_manual_fallbacks_do_not_invent_sound_statistics(isolated_env: Path):
    instagram = instagram_manual_discovery()
    youtube = youtube_manual_discovery()
    assert instagram.status == youtube.status == "manual_fallback"
    assert instagram.candidates == youtube.candidates == []
    assert "sound-level" in youtube.message
    assert youtube.source_url == "https://support.google.com/youtube/answer/3376882"


def test_manually_found_platform_sound_keeps_unknown_statistics_and_source_rights(isolated_env: Path):
    with get_session_factory()() as db:
        _project, job, _video = _make_video_job(db)
        run = SoundResearchAgent(get_settings(), get_storage()).recommend(
            db, job.id, scan_local=False, manual_sounds=[{
                "platform": "YouTube Shorts", "sound_name": "Quiet Forest Piano", "creator": "Example Creator",
                "source_url": "https://www.youtube.com/audiolibrary", "preview_url": "https://example.test/preview",
                "duration_sec": 14, "license_name": "YouTube Audio Library license",
                "license_url": "https://support.google.com/youtube/answer/3376882",
                "attribution_required": True, "attribution_text": "Credit the creator as required by the selected track.",
                "legal_platforms": ["youtube_shorts"],
            }],
        )
        assert len(run.recommendations) == 1
        sound = run.recommendations[0]
        assert sound.platform == "YouTube Shorts"
        assert sound.popularity_value is None and sound.statistics_date is None
        assert "No authorized sound-level" in sound.popularity_text
        assert sound.original_source_url == "https://www.youtube.com/audiolibrary"
        assert sound.legal_platforms == ["youtube_shorts"]
        assert sound.attribution_required is True


def test_three_recommendations_are_video_bound_and_selection_creates_agent4_handoff(isolated_env: Path):
    root = get_settings().resolve_path(get_settings().ambient_audio_dir)
    _make_wav(root / "Rain" / "gentle_rain.wav", frequency=220)
    _make_wav(root / "Forest" / "forest_birds.wav", frequency=330)
    _make_wav(root / "Music" / "ambient_piano.wav", frequency=440)
    with get_session_factory()() as db:
        project, job, video = _make_video_job(db)
        agent = SoundResearchAgent(get_settings(), get_storage())
        run = agent.recommend(db, job.id, country_code="US", genre="AMBIENT", date_range="7DAY")
        assert run.project_id == project.id
        assert run.video_generation_id == video.id
        assert run.status == "completed"
        assert len(run.recommendations) == 3
        assert all(item.local_audio_asset_id for item in run.recommendations)
        assert all(item.statistics_date is None for item in run.recommendations)
        assert all(item.popularity_text.startswith("No public") for item in run.recommendations)
        assert all(item.legal_platforms == [] for item in run.recommendations)

        selected = run.recommendations[0]
        selected_id = selected.id
        SoundResearchAgent.select(db, run.id, selected_id)
        handoff = sound_research_output(db.get(SoundResearchRun, run.id))
        assert handoff["selected_sound"]["recommendation_id"] == selected_id
        assert handoff["selected_sound"]["local_audio_asset_id"] == selected.local_audio_asset_id
        assert handoff["selected_sound"]["usage_restrictions"]

        # A new run preserves the earlier recommendation and selected-sound history.
        later = agent.recommend(db, job.id, scan_local=False)
        assert later.id != run.id
        assert db.query(SoundResearchRun).filter_by(job_id=job.id).count() == 2
        assert db.query(SoundRecommendation).filter_by(run_id=run.id).count() == 3
        assert db.get(SoundResearchRun, run.id).selected_recommendation_id == selected_id


def test_project_and_video_isolation_and_insufficient_candidates_are_explicit(isolated_env: Path):
    root = get_settings().resolve_path(get_settings().ambient_audio_dir)
    _make_wav(root / "Rain" / "single_rain.wav", frequency=250)
    with get_session_factory()() as db:
        first_project, first_job, first_video = _make_video_job(db, project_title="First Project")
        second_project, second_job, second_video = _make_video_job(
            db, title="Ocean surf at dusk", project_title="Second Project"
        )
        agent = SoundResearchAgent(get_settings(), get_storage())
        first = agent.recommend(db, first_job.id)
        second = agent.recommend(db, second_job.id, scan_local=False)
        assert first.project_id == first_project.id and first.video_generation_id == first_video.id
        assert second.project_id == second_project.id and second.video_generation_id == second_video.id
        assert first.status == second.status == "insufficient_candidates"
        assert len(first.recommendations) == len(second.recommendations) == 1
        assert first.recommendations[0].id != second.recommendations[0].id


def test_api_lists_and_selects_persistent_sound_handoff(isolated_env: Path):
    root = get_settings().resolve_path(get_settings().ambient_audio_dir)
    for index, name in enumerate(("rain", "birds", "piano")):
        _make_wav(root / f"{name}.wav", frequency=200 + index * 80)
    with get_session_factory()() as db:
        _project, job, _video = _make_video_job(db)
        job_id = job.id
    client = TestClient(app)
    response = client.post(f"/api/v1/jobs/{job_id}/sound-research", json={"scan_local": True})
    assert response.status_code == 200, response.text
    run = response.json()
    assert len(run["recommendations"]) == 3
    selected_id = run["recommendations"][0]["id"]
    selected = client.post(f"/api/v1/sound-research/{run['run_id']}/select", json={"recommendation_id": selected_id})
    assert selected.status_code == 200, selected.text
    assert selected.json()["selected_sound"]["recommendation_id"] == selected_id
    history = client.get(f"/api/v1/jobs/{job_id}/sound-research")
    assert history.status_code == 200
    assert len(history.json()["runs"]) == 1
    assert history.json()["runs"][0]["selected_recommendation_id"] == selected_id


def test_agent_rejects_uninspected_or_missing_video(isolated_env: Path):
    with get_session_factory()() as db:
        _project, job, video = _make_video_job(db)
        qa = db.query(QualityInspection).filter_by(video_generation_id=video.id).one()
        qa.passed = False
        db.commit()
        with pytest.raises(ValueError, match="passes quality inspection"):
            SoundResearchAgent(get_settings(), get_storage()).recommend(db, job.id, scan_local=False)
