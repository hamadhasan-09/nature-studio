"""Local-only tests for manual Google Flow handoffs and imports."""
from __future__ import annotations

import json
import asyncio
import io
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from app.config import get_settings, get_studio_config
from app.db.models import AuditEvent, QualityInspection, SourceAsset
from app.db.session import get_session_factory
from app.orchestrator.engine import MasterOrchestrator
from app.providers.video import build_video_provider
from app.schemas.domain import ApprovalDecisionType, JobStatus
from app.services import flow_handoff as flow
from app.storage import get_storage
from tests.conftest import make_textured_nature_like_fixture


@pytest.fixture()
def handoff_job(isolated_env):
    settings, cfg, storage = get_settings(), get_studio_config(), get_storage()
    image = make_textured_nature_like_fixture(isolated_env / 'source.jpg', width=180, height=320)
    storage.put_file(image, 'photos/original.jpg')
    storage.put_file(image, 'photos/crop.jpg')
    orch = MasterOrchestrator(settings, cfg, storage)
    with get_session_factory()() as db:
        asset = SourceAsset(origin='manual_upload', category='dark_forest', title='Misty pine forest',
                            description='Pines and low mist over the forest floor',
                            storage_key='photos/original.jpg', cropped_storage_key='photos/crop.jpg',
                            sha256=flow.file_sha256(image), width=180, height=320,
                            usage_permitted=True, authenticity_verified=True, approval_status='approved')
        db.add(asset)
        db.commit()
        job = orch.create_job(db, title='Misty pines', category='dark_forest', source_asset_id=asset.id,
                              video_provider='google_flow', target_duration_sec=10)
        assert job.status == JobStatus.AWAITING_DROPIN.value, job.last_error
        _, metadata = flow.latest_handoff(db, job.id)
        return job.id, metadata['handoff'], orch


def age_handoff(db, job_id):
    record, metadata = flow.latest_handoff(db, job_id)
    metadata = dict(metadata)
    handoff = dict(metadata['handoff'], created_ns=time.time_ns() - 60_000_000_000)
    metadata['handoff'] = handoff
    record.provider_response_json = metadata
    db.commit()
    (Path(handoff['source_path']).parent / 'handoff.json').write_text(json.dumps(handoff), encoding='utf-8')


def download(path, content=b'clip bytes', age=5):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    timestamp = time.time() - age
    os.utime(path, (timestamp, timestamp))
    return path


@pytest.fixture
def validated_queue_clip(monkeypatch):
    """Keep import-state tests focused while other cases exercise FFprobe directly."""
    monkeypatch.setattr(flow, 'validate_flow_video', lambda _path: {
        'has_video': True, 'duration_sec': 12.0, 'video_duration_sec': 12.0,
        'width': 1080, 'height': 1920, 'fps': 30.0,
    })


def test_source_persists_after_temporary_cleanup(handoff_job):
    job_id, handoff, _ = handoff_job
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / 'source_9x16.jpg').write_bytes(b'temporary')
    source = flow.verify_handoff(handoff, job_id)
    assert source.is_file()
    assert Path(handoff['original_path']).is_file()
    assert flow.file_sha256(source) == handoff['source_sha256']


def test_handoff_metadata_and_scene_prompt_persist(handoff_job):
    job_id, handoff, _ = handoff_job
    manifest = Path(handoff['source_path']).parent / 'handoff.json'
    assert json.loads(manifest.read_text(encoding='utf-8')) == handoff
    assert handoff['job_id'] == job_id
    prompt = handoff['prompt_text'].lower()
    for phrase in ('misty pine forest', 'composition', 'stationary camera', 'no transitions', 'captions'):
        assert phrase in prompt
    assert handoff['negative_prompt_text']
    assert handoff['flow_url'] == flow.FLOW_URL


def test_tampered_source_is_rejected(handoff_job):
    job_id, handoff, _ = handoff_job
    Path(handoff['source_path']).write_bytes(b'changed')
    with pytest.raises(ValueError, match='checksum'):
        flow.verify_handoff(handoff, job_id)


def test_monitor_waits_for_stable_new_clip(handoff_job, validated_queue_clip):
    job_id, _, _ = handoff_job
    settings = get_settings()
    with get_session_factory()() as db:
        age_handoff(db, job_id)
        path = download(settings.resolve_path(settings.manual_clips_dir) / f'{job_id}.mp4')
        monitor = flow.FlowDropInMonitor(settings)
        monitor.scan(db, now=0)
        assert flow.latest_handoff(db, job_id)[1].get('flow_import') is None
        path.write_bytes(b'writing')
        os.utime(path, (time.time() - 5, time.time() - 5))
        monitor.scan(db, now=4)
        assert flow.latest_handoff(db, job_id)[1].get('flow_import') is None
        monitor.scan(db, now=8)
        assert flow.latest_handoff(db, job_id)[1]['flow_import']['automatic'] is True
        assert db.query(AuditEvent).filter_by(job_id=job_id, event_type='flow_clip_queued').count() == 1


def test_monitor_recovers_after_restart_without_importing_a_partial_clip(handoff_job, validated_queue_clip):
    job_id, _, _ = handoff_job
    settings = get_settings()
    with get_session_factory()() as db:
        age_handoff(db, job_id)
        path = download(settings.resolve_path(settings.manual_clips_dir) / f'{job_id}.mp4')
        before_restart = flow.FlowDropInMonitor(settings, stable_seconds=3)
        before_restart.scan(db, now=0)

        after_restart = flow.FlowDropInMonitor(settings, stable_seconds=3)
        after_restart.scan(db, now=2)
        assert flow.latest_handoff(db, job_id)[1].get('flow_import') is None
        after_restart.scan(db, now=6)
        assert flow.latest_handoff(db, job_id)[1]['flow_import']['automatic'] is True


def test_stale_clip_rejected(handoff_job, isolated_env):
    job_id, _, _ = handoff_job
    path = download(isolated_env / 'old.mp4', age=120)
    with get_session_factory()() as db, pytest.raises(ValueError, match='predates'):
        flow.queue_flow_clip(db, get_settings(), job_id, path)


def test_ambiguous_downloads_require_manual_selection(handoff_job, validated_queue_clip):
    job_id, _, _ = handoff_job
    settings = get_settings()
    folder = settings.resolve_path(settings.manual_clips_dir)
    with get_session_factory()() as db:
        age_handoff(db, job_id)
        download(folder / f'{job_id}.mp4')
        download(folder / f'{job_id}.mov', content=b'other clip')
        monitor = flow.FlowDropInMonitor(settings)
        monitor.scan(db, now=0)
        monitor.scan(db, now=10)
        assert flow.latest_handoff(db, job_id)[1].get('flow_import') is None
        flow.queue_flow_clip(db, settings, job_id, folder / f'{job_id}.mp4')
        assert flow.latest_handoff(db, job_id)[1]['flow_import']['automatic'] is False


def test_duplicate_and_wrong_job_rejected(handoff_job, isolated_env, validated_queue_clip):
    job_id, _, orch = handoff_job
    with get_session_factory()() as db:
        first = db.get(SourceAsset, flow.latest_handoff(db, job_id)[1]['handoff']['source_asset_id'])
        second = orch.create_job(db, title='Second', category='dark_forest', source_asset_id=first.id,
                                 video_provider='google_flow', target_duration_sec=10)
        second_id = second.id
        age_handoff(db, job_id)
        age_handoff(db, second_id)
        wrong = download(isolated_env / f'{second_id}.mp4')
        with pytest.raises(ValueError, match='different production job'):
            flow.queue_flow_clip(db, get_settings(), job_id, wrong)
        clip = download(isolated_env / 'download.mp4')
        flow.queue_flow_clip(db, get_settings(), job_id, clip)
        with pytest.raises(ValueError, match='already been imported'):
            flow.queue_flow_clip(db, get_settings(), second_id, clip)


@pytest.mark.parametrize(('changes', 'message'), [
    ({'duration_sec': 9.9}, '10–15'),
    ({'duration_sec': 15.1}, '10–15'),
    ({'video_duration_sec': 2}, '10–15'),
    ({'width': 1920, 'height': 1080}, 'vertical'),
    ({'width': 360, 'height': 640}, 'vertical'),
    ({'fps': 12}, 'frame rate'),
])
def test_invalid_video_specs_rejected(monkeypatch, tmp_path, changes, message):
    info = dict(has_video=True, duration_sec=12, width=1080, height=1920, fps=30)
    info.update(changes)
    monkeypatch.setattr(flow, 'probe_video', lambda _: info)
    with pytest.raises(ValueError, match=message):
        flow.validate_flow_video(tmp_path / 'clip.mp4')


def test_corrupt_video_rejected(tmp_path):
    path = tmp_path / 'bad.mp4'
    path.write_bytes(b'not a video')
    with pytest.raises(ValueError, match='FFprobe'):
        flow.validate_flow_video(path)


def test_decode_errors_rejected(monkeypatch, tmp_path):
    from types import SimpleNamespace
    monkeypatch.setattr(flow, 'probe_video', lambda _: dict(has_video=True, duration_sec=12,
                                                          width=1080, height=1920, fps=30))
    monkeypatch.setattr(flow.shutil, 'which', lambda _: 'ffmpeg')
    monkeypatch.setattr(flow, 'run_media_process', lambda *a, **kw: SimpleNamespace(returncode=1, stderr='truncated'))
    with pytest.raises(ValueError, match='full video decoding'):
        flow.validate_flow_video(tmp_path / 'truncated.mp4')


def test_flow_never_calls_paid_vision_or_video(handoff_job, monkeypatch):
    from app.providers.llm.gemini_client import GeminiVisionClient
    from app.providers.video.kling import KlingVideoProvider
    from app.providers.video.veo import VeoVideoProvider
    def forbidden(*args, **kwargs):
        pytest.fail('A paid API was called')
    monkeypatch.setattr(GeminiVisionClient, 'generate_json_from_images', forbidden)
    monkeypatch.setattr(KlingVideoProvider, 'generate', forbidden)
    monkeypatch.setattr(VeoVideoProvider, 'generate', forbidden)
    settings = get_settings()
    settings.gemini_api_key = 'test-key'
    settings.allow_paid_video_apis = True
    for provider in ('kling', 'veo'):
        with pytest.raises(RuntimeError, match='disabled'):
            build_video_provider(provider, settings)
    job_id, handoff, orch = handoff_job
    with get_session_factory()() as db:
        job = orch.create_job(db, title='No API calls', category='dark_forest',
                              source_asset_id=handoff['source_asset_id'], video_provider='google_flow')
        assert job.status == JobStatus.AWAITING_DROPIN.value, job.last_error


def test_api_upload_keeps_flow_provider_and_advances(handoff_job, monkeypatch, validated_queue_clip):
    from types import SimpleNamespace
    from fastapi import UploadFile
    from app.api import routes
    from app.db.models import ProductionJob
    job_id, _, _ = handoff_job
    calls = []
    def advance(db, selected_id):
        calls.append(selected_id)
        return db.get(ProductionJob, selected_id)
    monkeypatch.setattr(routes, '_orch', lambda: SimpleNamespace(advance_until_gate=advance))
    with get_session_factory()() as db:
        upload = UploadFile(file=io.BytesIO(b'uploaded clip'), filename='download.mp4')
        asyncio.run(routes.upload_manual_clip(job_id, upload, db))
        assert calls == [job_id]
        assert db.get(ProductionJob, job_id).video_provider == 'google_flow'
        assert flow.latest_handoff(db, job_id)[1]['flow_import']['sha256']


def test_import_normalizes_runs_existing_qa_and_requires_approval(handoff_job, isolated_env, monkeypatch):
    from app.providers.llm.gemini_client import GeminiVisionClient
    monkeypatch.setattr(get_settings(), 'gemini_api_key', 'test-key')
    monkeypatch.setattr(GeminiVisionClient, 'generate_json_from_images',
                        lambda *args, **kwargs: pytest.fail('Paid vision must not run for Flow'))
    job_id, handoff, orch = handoff_job
    ffmpeg = shutil.which('ffmpeg')
    assert ffmpeg, 'FFmpeg is required for the media integration test'
    clip = isolated_env / 'download.mp4'
    subprocess.run([ffmpeg, '-v', 'error', '-y', '-loop', '1', '-i', handoff['source_path'],
                    '-t', '10', '-vf', 'scale=720:1280', '-r', '20', '-c:v', 'libx264',
                    '-preset', 'ultrafast', '-threads', '2', '-pix_fmt', 'yuv420p', str(clip)], check=True)
    info = flow.validate_flow_video(clip)
    assert info['width'] == 720 and info['duration_sec'] == 10
    # Keep this integration test small while exercising the real normalization and OpenCV QA.
    cfg = get_studio_config()
    cfg.video_spec.width, cfg.video_spec.height, cfg.video_spec.fps = 180, 320, 20
    with get_session_factory()() as db:
        flow.queue_flow_clip(db, get_settings(), job_id, clip, received_upload=True)
        job = orch.advance_until_gate(db, job_id)
        assert job.status == JobStatus.AWAITING_APPROVAL.value, job.last_error
        qa = db.query(QualityInspection).filter_by(job_id=job_id).one()
        checks = {item['name'] for item in qa.report_json['checks']}
        assert {'camera_stationary_pan', 'camera_stationary_zoom', 'camera_stationary_rotation'} <= checks
        qa.passed = False
        db.commit()
        with pytest.raises(ValueError, match='pass quality'):
            orch.record_human_approval(db, job_id, ApprovalDecisionType.APPROVED)
        # Simulate a passing review, then invalidate it before export.
        qa.passed = True
        db.commit()
        orch.record_human_approval(db, job_id, ApprovalDecisionType.APPROVED, auto_advance=False)
        qa.passed = False
        db.commit()
        job = orch.advance_until_gate(db, job_id)
        assert job.status == JobStatus.AWAITING_APPROVAL.value
        assert job.export_bundle_id is None
