"""Stage 5: rights-aware final editing, QA, approvals, and Agent 5 input manifest."""
from __future__ import annotations

import hashlib
import math
import struct
import wave
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw
from fastapi.testclient import TestClient

from app.agents.final_video_editor import FinalVideoEditorAgent
from app.config import get_settings, get_studio_config
from app.db.models import (
    AmbientAudioAsset, FinalEditRecord, FinalVideoVariant, MotionPlanRecord, ProductionJob,
    ProductionProject, QualityInspection, SoundRecommendation, SoundResearchRun, SourceAsset,
    VideoGeneration,
)
from app.db.session import get_session_factory
from app.media.ffmpeg_ops import build_static_test_fixture_video, probe_video
from app.media.image_ops import sha256_file
from app.schemas.domain import JobStatus
from app.storage import get_storage
from app.main import app


def _make_photo(path: Path) -> Path:
    seed = int.from_bytes(hashlib.sha256(path.name.encode("utf-8")).digest()[:4], "little")
    rng = np.random.default_rng(seed)
    gradient = np.linspace(0, 1, 1920, dtype=np.float32)[:, None]
    noise = rng.normal(0, 8, size=(1920, 1080, 3))
    base = np.zeros((1920, 1080, 3), dtype=np.float32)
    base[:, :, 0] = 30 + 28 * (1 - gradient)
    base[:, :, 1] = 46 + 36 * (1 - gradient)
    base[:, :, 2] = 35 + 30 * (1 - gradient)
    image = Image.fromarray((base + noise).clip(0, 255).astype(np.uint8), "RGB")
    draw = ImageDraw.Draw(image)
    for index in range(24):
        x = 25 + index * 46
        y = 520 + (index % 5) * 90
        draw.rectangle((x, y, x + 14 + index % 5 * 3, 1920), fill=(17, 27, 22))
        draw.line((x + 6, y + 70, x - 22, y + 145), fill=(25, 39, 30), width=5)
        draw.line((x + 8, y + 115, x + 38, y + 175), fill=(26, 41, 31), width=5)
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="JPEG", quality=95)
    return path


def _make_wav(path: Path, *, frequency: int, duration: float = 13.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    rate = 48000
    with wave.open(str(path), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(rate)
        frames = bytearray()
        for index in range(int(rate * duration)):
            value = int(5000 * math.sin(2 * math.pi * frequency * index / rate))
            frames.extend(struct.pack("<h", value))
        target.writeframes(bytes(frames))
    return path


def _project_with_video_and_sounds(db, tmp_path: Path, *, name: str = "Quiet forest", sound_scopes=None):
    storage = get_storage()
    project = ProductionProject(title=name, category="dark_forest")
    db.add(project)
    db.flush()
    photo_path = _make_photo(tmp_path / f"{project.id}_photo.jpg")
    photo_key = f"photos/{project.id}/source.jpg"
    storage.put_file(photo_path, photo_key, content_type="image/jpeg")
    source = SourceAsset(
        origin="manual_upload", category="dark_forest", title=f"{name} photograph",
        storage_key=photo_key, sha256=sha256_file(photo_path), width=1080, height=1920,
        license_name="user provided", usage_permitted=True,
    )
    db.add(source)
    db.flush()
    job = ProductionJob(
        project_id=project.id, source_asset_id=source.id, title=name, category="dark_forest",
        status=JobStatus.AWAITING_SOUND.value, current_stage="sound_research", target_duration_sec=12.0,
    )
    db.add(job)
    db.flush()
    raw_path = build_static_test_fixture_video(photo_path, tmp_path / f"{project.id}_agent2.mp4", duration_sec=12.0)
    video_key = f"videos/agent2/{project.id}.mp4"
    storage.put_file(raw_path, video_key, content_type="video/mp4")
    probe = probe_video(raw_path)
    video = VideoGeneration(
        job_id=job.id, source_asset_id=source.id, provider="google_flow", status="completed",
        normalized_storage_key=video_key, sha256=sha256_file(raw_path), duration_sec=probe["duration_sec"],
        width=probe["width"], height=probe["height"], fps=probe["fps"],
        is_synthetic_test_fixture=True,
    )
    db.add(video)
    db.flush()
    db.add(QualityInspection(
        job_id=job.id, video_generation_id=video.id, passed=True, overall_score=98,
        inspector_backend="cv_deterministic", recommended_action="approve_ready",
        report_json={"passed": True},
    ))
    plan = MotionPlanRecord(
        job_id=job.id, version=1, planner_backend="test", prompt_text="quiet trees and water",
        negative_prompt_text="camera movement", duration_sec=12.0,
        plan_json={"scene_summary": "A calm forest with a stream", "ambient_audio_tags": ["forest", "water streams"]},
    )
    db.add(plan)
    db.flush()
    run = SoundResearchRun(
        job_id=job.id, project_id=project.id, video_generation_id=video.id,
        status="completed", candidate_count=3,
        discovery_context_json={"scene_context": {
            "scene_summary": "A calm forest with a stream", "category": "dark_forest",
            "environment_tags": ["forest ambience", "water streams"],
            "ambient_audio_tags": ["forest", "water streams"],
            "analysis_source": "Agent 2 motion plan and passing video inspection",
        }},
    )
    db.add(run)
    db.flush()
    scopes = sound_scopes or [
        ["instagram_reels"], ["instagram_reels"], ["tiktok"],
    ]
    recs = []
    for index, (frequency, title, tags, score) in enumerate((
        (220, "Windy meadow", ["wind"], 7.0),
        (320, "Forest stream", ["forest ambience", "water streams"], 15.0),
        (440, "Piano", ["piano"], 12.0),
    )):
        wav_path = _make_wav(
            tmp_path / f"{project.id}_{index}.wav",
            frequency=frequency + int(project.id[:2], 16),
        )
        audio_key = f"audio/{project.id}_{index}.wav"
        storage.put_file(wav_path, audio_key, content_type="audio/wav")
        audio = AmbientAudioAsset(
            title=title, category_tags=tags, storage_key=audio_key, sha256=sha256_file(wav_path),
            duration_sec=13.0, sample_rate=48000, channels=1, bitrate=768000, file_format="wav",
            audio_analysis_json={"atmosphere": "natural and unobtrusive", "signal": {"quality_score": 91}},
            license_name="User-provided; rights not independently verified", source_url=str(wav_path),
        )
        db.add(audio)
        db.flush()
        rec = SoundRecommendation(
            run_id=run.id, rank=index + 1, source_key=f"local:{project.id}:{index}", source_type="local",
            platform="Local library", sound_name=title, creator="Your local library",
            local_audio_asset_id=audio.id, original_source_url=str(wav_path), duration_sec=13.0,
            license_name="User-provided; rights not independently verified",
            usage_restrictions="Only use where the user confirms rights.", legal_platforms=scopes[index],
            popularity_text="Unavailable", popularity_basis="unavailable", ranking_history_json=[],
            analysis_json={"scene_environment_tags": ["forest ambience", "water streams"],
                           "matched_tags": tags},
            suitability_score=score, suitability_explanation="Matched against this generated video's scene.",
        )
        db.add(rec)
        recs.append(rec)
    db.flush()
    run.selected_recommendation_id = recs[0].id
    db.commit()
    return project, job, source, video, run, recs


def test_final_edit_preserves_source_normalizes_sound_and_hands_off_approved_checksum(isolated_env: Path):
    cfg = get_studio_config()
    cfg.schedule.target_platforms = ["instagram_reels"]
    storage = get_storage()
    with get_session_factory()() as db:
        project, job, _source, video, run, recommendations = _project_with_video_and_sounds(db, isolated_env)
        original_bytes = storage.resolve_local_path(video.normalized_storage_key).read_bytes()
        assert len(recommendations) == 3

        editor = FinalVideoEditorAgent(get_settings(), cfg, storage)
        edit = editor.edit_job(db, job.id, sound_research_run_id=run.id)
        assert edit.status == "awaiting_final_approval", edit.summary
        assert len(edit.variants) == 1
        variant = edit.variants[0]
        assert variant.sound_recommendation_id == recommendations[1].id
        assert variant.platform == "instagram_reels"
        assert variant.status == "ready_for_approval"
        assert variant.legal_platforms == ["instagram_reels"]
        assert variant.video_quality_report_json["passed"] is True
        assert variant.audio_quality_report_json["passed"] is True
        assert storage.resolve_local_path(video.normalized_storage_key).read_bytes() == original_bytes

        final_path = storage.resolve_local_path(variant.final_video_storage_key)
        final_info = probe_video(final_path)
        assert final_info["has_video"] and final_info["has_audio"]
        assert 10 <= final_info["duration_sec"] <= 15
        assert (final_info["width"], final_info["height"]) == (1080, 1920)
        assert final_info["fps"] == pytest.approx(30, abs=0.5)
        assert variant.final_video_sha256 == sha256_file(final_path)
        assert variant.source_video_sha256 == video.sha256
        sound_asset = db.get(AmbientAudioAsset, recommendations[1].local_audio_asset_id)
        assert variant.source_audio_sha256 == sound_asset.sha256

        approval, handoff = editor.approve_variant(db, variant.id, "approved", reviewer="Hammad")
        assert approval.final_video_sha256 == variant.final_video_sha256
        assert handoff is not None
        assert handoff.status == "ready_for_agent_5"
        assert handoff.handoff_json["project_id"] == project.id
        assert handoff.handoff_json["permitted_platforms"] == ["instagram_reels"]
        assert handoff.handoff_json["automatic_publishing"] is False
        assert handoff.handoff_json["variants"][0]["approved_video_sha256"] == variant.final_video_sha256
        assert job.status == "ready_for_agent_5"
        assert job.current_stage == "agent_5_handoff"


def test_platform_rights_and_user_override_never_cross_license_scope(isolated_env: Path):
    cfg = get_studio_config()
    cfg.schedule.target_platforms = ["instagram_reels", "youtube_shorts", "tiktok"]
    with get_session_factory()() as db:
        _project, job, _source, _video, run, recs = _project_with_video_and_sounds(
            db, isolated_env, sound_scopes=[["tiktok"], [], ["youtube_shorts"]]
        )
        editor = FinalVideoEditorAgent(get_settings(), cfg, get_storage())
        blocked = editor._choose_sound(
            [recs[0]], "instagram_reels", 12.0, db, override_id=recs[0].id,
            user_attested=True, scene_context=run.discovery_context_json["scene_context"],
        )
        assert blocked["status"] == "not_eligible"
        assert "excludes instagram_reels" in blocked["reason"]

        unknown_blocked = editor._choose_sound(
            [recs[1]], "instagram_reels", 12.0, db, override_id=recs[1].id,
            user_attested=False, scene_context=run.discovery_context_json["scene_context"],
        )
        assert unknown_blocked["status"] == "not_eligible"
        attested = editor._choose_sound(
            [recs[1]], "instagram_reels", 12.0, db, override_id=recs[1].id,
            user_attested=True, scene_context=run.discovery_context_json["scene_context"],
        )
        assert attested[0].id == recs[1].id
        assert attested[2] == "user_attested"
        assert attested[3] and "did not independently verify" in attested[3]

        tiktok_only = editor._choose_sound(
            [recs[0]], "tiktok", 12.0, db, override_id=recs[0].id,
            user_attested=False, scene_context=run.discovery_context_json["scene_context"],
        )
        assert tiktok_only[0].id == recs[0].id
        assert tiktok_only[2] == "source_declared"

        unavailable_asset = db.get(AmbientAudioAsset, recs[2].local_audio_asset_id)
        get_storage().resolve_local_path(unavailable_asset.storage_key).unlink()
        unavailable = editor._choose_sound(
            [recs[2]], "youtube_shorts", 12.0, db, override_id=recs[2].id,
            user_attested=False, scene_context=run.discovery_context_json["scene_context"],
        )
        assert unavailable["status"] == "not_eligible"
        assert "local audio file is missing" in unavailable["reason"]


def test_failed_qa_and_changed_final_bytes_cannot_be_approved(isolated_env: Path):
    cfg = get_studio_config()
    cfg.schedule.target_platforms = ["instagram_reels"]
    storage = get_storage()
    with get_session_factory()() as db:
        _project, job, _source, video, run, recs = _project_with_video_and_sounds(db, isolated_env)
        edit = FinalEditRecord(
            job_id=job.id, project_id=job.project_id, video_generation_id=video.id,
            sound_research_run_id=run.id, status="awaiting_final_approval",
            input_json={"target_platforms": ["instagram_reels"]},
        )
        db.add(edit)
        db.flush()
        bad = FinalVideoVariant(
            final_edit_id=edit.id, job_id=job.id, video_generation_id=video.id,
            sound_recommendation_id=recs[0].id, ambient_audio_asset_id=recs[0].local_audio_asset_id,
            platform="instagram_reels", status="quality_failed", final_video_storage_key="bad/final.mp4",
            thumbnail_storage_key="bad/thumb.jpg", final_video_sha256="0" * 64,
            source_video_sha256=video.sha256, source_audio_sha256="1" * 64,
            duration_sec=12.0, width=1080, height=1920, fps=30,
            video_quality_report_json={"passed": False}, audio_quality_report_json={"passed": False},
            legal_platforms=["instagram_reels"], rights_basis="source_declared",
        )
        db.add(bad)
        db.commit()
        editor = FinalVideoEditorAgent(get_settings(), cfg, storage)
        with pytest.raises(ValueError, match="not ready for final approval"):
            editor.approve_variant(db, bad.id, "approved")

        good_edit = FinalEditRecord(
            job_id=job.id, project_id=job.project_id, video_generation_id=video.id,
            sound_research_run_id=run.id, status="awaiting_final_approval",
            input_json={"target_platforms": ["instagram_reels"]},
        )
        db.add(good_edit)
        db.flush()
        stale_path = isolated_env / "stale_final.mp4"
        stale_path.write_bytes(b"inspected final bytes")
        stale_key = "final/stale.mp4"
        storage.put_file(stale_path, stale_key, content_type="video/mp4")
        good = FinalVideoVariant(
            final_edit_id=good_edit.id, job_id=job.id, video_generation_id=video.id,
            sound_recommendation_id=recs[0].id, ambient_audio_asset_id=recs[0].local_audio_asset_id,
            platform="instagram_reels", status="ready_for_approval", final_video_storage_key=stale_key,
            thumbnail_storage_key="final/stale_thumb.jpg", final_video_sha256=hashlib.sha256(b"old bytes").hexdigest(),
            source_video_sha256=video.sha256, source_audio_sha256="1" * 64,
            duration_sec=12.0, width=1080, height=1920, fps=30,
            video_quality_report_json={"passed": True}, audio_quality_report_json={"passed": True},
            legal_platforms=["instagram_reels"], rights_basis="source_declared",
        )
        db.add(good)
        db.commit()
        with pytest.raises(ValueError, match="changed since inspection"):
            editor.approve_variant(db, good.id, "approved")


def test_projects_keep_independent_final_edit_records(isolated_env: Path):
    cfg = get_studio_config()
    cfg.schedule.target_platforms = ["instagram_reels"]
    with get_session_factory()() as db:
        first = _project_with_video_and_sounds(db, isolated_env, name="First project", sound_scopes=[[], [], []])
        second = _project_with_video_and_sounds(db, isolated_env, name="Second project", sound_scopes=[[], [], []])
        editor = FinalVideoEditorAgent(get_settings(), cfg, get_storage())
        first_edit = editor.edit_job(db, first[1].id, sound_research_run_id=first[4].id)
        second_edit = editor.edit_job(db, second[1].id, sound_research_run_id=second[4].id)
        assert first_edit.status == second_edit.status == "awaiting_licensed_audio"
        assert first_edit.id != second_edit.id
        assert first_edit.job_id != second_edit.job_id
        assert first_edit.project_id == first[0].id
        assert second_edit.project_id == second[0].id
        assert first_edit.video_generation_id != second_edit.video_generation_id
        assert db.query(FinalEditRecord).filter_by(job_id=first[1].id).count() == 1
        assert db.query(FinalEditRecord).filter_by(job_id=second[1].id).count() == 1


def test_final_edit_api_persists_history_and_reuses_same_pending_request(isolated_env: Path):
    cfg = get_studio_config()
    cfg.schedule.target_platforms = ["instagram_reels"]
    with get_session_factory()() as db:
        _project, job, _source, _video, run, _recs = _project_with_video_and_sounds(
            db, isolated_env, sound_scopes=[[], [], []]
        )
        job_id, run_id = job.id, run.id
    client = TestClient(app)
    first = client.post(f"/api/v1/jobs/{job_id}/final-edits", json={"sound_research_run_id": run_id})
    assert first.status_code == 200, first.text
    first_payload = first.json()
    assert first_payload["status"] == "awaiting_licensed_audio"
    repeated = client.post(f"/api/v1/jobs/{job_id}/final-edits", json={"sound_research_run_id": run_id})
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["id"] == first_payload["id"]
    history = client.get(f"/api/v1/jobs/{job_id}/final-edits")
    assert history.status_code == 200, history.text
    assert [item["id"] for item in history.json()["final_edits"]] == [first_payload["id"]]

    regenerated = client.post(f"/api/v1/final-edits/{first_payload['id']}/regenerate")
    assert regenerated.status_code == 200, regenerated.text
    assert regenerated.json()["id"] != first_payload["id"]
    history = client.get(f"/api/v1/jobs/{job_id}/final-edits")
    assert len(history.json()["final_edits"]) == 2
