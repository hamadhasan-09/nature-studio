"""Isolated migration, review, publication and recovery regression tests."""
from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic import command
from PIL import Image
from sqlalchemy import create_engine, text

from app.config import get_settings, get_studio_config
from app.db.migrations import MigrationError, migration_config, upgrade_database
from app.db.models import (
    ApprovalDecision, AuditEvent, ExportBundle, ProductionJob, QualityInspection,
    SourceAsset, VideoGeneration,
)
from app.db.session import get_session_factory
from app.media.image_ops import sha256_file
from app.orchestrator.engine import MasterOrchestrator
from app.orchestrator.export_integrity import ExportPublication, recover_exports, verify_bundle
from app.orchestrator.exporter import build_export_bundle
from app.schemas.domain import ApprovalDecisionType, RecommendedAction
from app.storage import get_storage


def test_empty_and_legacy_sqlite_migration_preserve_records(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'legacy.db').as_posix()}")
    with engine.begin() as conn:
        command.upgrade(migration_config(conn), "0001_initial_schema")
        conn.execute(text("INSERT INTO audit_events (id, actor, event_type, message, payload_json, created_at) "
                          "VALUES ('old', 'human', 'test', 'keep', '{}', '2026-01-01')"))
        conn.exec_driver_sql("DROP TABLE alembic_version")
    upgrade_database(engine)
    upgrade_database(engine)
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar() == "0008_publishing_performance"
        assert conn.exec_driver_sql("SELECT message FROM audit_events WHERE id='old'").scalar() == "keep"
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
    empty = create_engine(f"sqlite:///{(tmp_path / 'empty.db').as_posix()}")
    upgrade_database(empty)
    with empty.connect() as conn:
        assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar() == "0008_publishing_performance"
        from alembic.autogenerate import compare_metadata
        from alembic.migration import MigrationContext
        from app.db.base import Base
        assert compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata) == []
    engine.dispose()
    empty.dispose()


def test_migration_failure_rolls_back_ddl(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'failure.db').as_posix()}")
    def fail(config, revision):
        config.attributes["connection"].exec_driver_sql("CREATE TABLE partial (id INTEGER)")
        raise RuntimeError("simulated migration failure")
    monkeypatch.setattr("app.db.migrations.command.upgrade", fail)
    with pytest.raises(MigrationError, match="migration failed"):
        upgrade_database(engine)
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == []
    engine.dispose()


def test_unknown_legacy_schema_is_not_stamped(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'unknown.db').as_posix()}")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE unknown (id INTEGER)")
    with pytest.raises(MigrationError, match="Unrecognized legacy"):
        upgrade_database(engine)
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [("unknown",)]
    engine.dispose()


@pytest.fixture
def reviewed_job(isolated_env, monkeypatch):
    from app.orchestrator import exporter
    monkeypatch.setattr(exporter, "probe_video", lambda path: {
        "has_video": True, "width": 1080, "height": 1920, "fps": 30, "duration_sec": 12,
    })
    storage = get_storage()
    source_file = isolated_env / "source.jpg"
    Image.new("RGB", (32, 48), "green").save(source_file)
    cover_file = isolated_env / "cover.jpg"
    Image.new("RGB", (32, 48), "blue").save(cover_file)
    video_file = isolated_env / "video.mp4"
    video_file.write_bytes(b"test video bytes")
    for file, key in ((source_file, "source.jpg"), (cover_file, "cover.jpg"), (video_file, "video.mp4")):
        storage.put_file(file, key)
    digest = sha256_file(video_file)
    with get_session_factory()() as db:
        source = SourceAsset(origin="local_folder", category="dark_forest", title="Source",
                             storage_key="source.jpg", sha256=sha256_file(source_file),
                             width=32, height=48, approval_status="approved", usage_permitted=True)
        db.add(source)
        db.flush()
        job = ProductionJob(title="Integrity", category="dark_forest", source_asset_id=source.id,
                            current_stage="human_approval", status="awaiting_approval", video_provider="google_flow",
                            final_video_storage_key="video.mp4")
        db.add(job)
        db.flush()
        video = VideoGeneration(job_id=job.id, provider="google_flow", status="completed",
                                normalized_storage_key="video.mp4", thumbnail_storage_key="cover.jpg",
                                sha256=digest, width=1080, height=1920, fps=30, duration_sec=12)
        db.add(video)
        db.flush()
        qa = QualityInspection(job_id=job.id, video_generation_id=video.id, video_sha256=digest,
                               passed=True, recommended_action="approve_ready")
        db.add(qa)
        db.commit()
        return job.id, video.id, qa.id, storage


def orchestrator():
    return MasterOrchestrator(get_settings(), get_studio_config(), get_storage())


def test_replacement_and_modified_video_invalidate_approval(reviewed_job):
    job_id, video_id, qa_id, storage = reviewed_job
    orch = orchestrator()
    with get_session_factory()() as db:
        orch.record_human_approval(db, job_id, ApprovalDecisionType.APPROVED, auto_advance=False)
        decision = db.query(ApprovalDecision).filter_by(job_id=job_id).one()
        assert decision.video_generation_id == video_id and decision.quality_inspection_id == qa_id
        storage.put_bytes(b"changed video", "video.mp4")
        job = orch.advance_until_gate(db, job_id)
        assert job.status == "awaiting_approval" and job.export_bundle_id is None
        with pytest.raises(ValueError, match="checksum"):
            orch.record_human_approval(db, job_id, ApprovalDecisionType.APPROVED)
        db.add(VideoGeneration(job_id=job_id, provider="google_flow", status="completed",
                               normalized_storage_key="video.mp4"))
        db.commit()
        with pytest.raises(ValueError, match="quality inspection"):
            orch.record_human_approval(db, job_id, ApprovalDecisionType.APPROVED)
        assert db.query(ApprovalDecision).filter_by(job_id=job_id).count() == 1


def test_failed_qa_and_cross_job_records_rejected(reviewed_job):
    job_id, video_id, qa_id, _ = reviewed_job
    with get_session_factory()() as db:
        db.get(QualityInspection, qa_id).passed = False
        db.commit()
        with pytest.raises(ValueError, match="quality inspection"):
            orchestrator().record_human_approval(db, job_id, ApprovalDecisionType.APPROVED)
        other = ProductionJob(title="Other", category="dark_forest")
        db.add(other)
        db.flush()
        db.add(QualityInspection(job_id=other.id, video_generation_id=video_id, passed=True,
                                 recommended_action="approve_ready"))
        with pytest.raises(ValueError, match="another job"):
            db.commit()
        db.rollback()


def test_duplicate_exports_and_explicit_request(reviewed_job):
    job_id, _, _, storage = reviewed_job
    orch = orchestrator()
    with get_session_factory()() as db:
        job = orch.record_human_approval(db, job_id, ApprovalDecisionType.APPROVED)
        assert job.status == "completed", job.last_error
        first = job.export_bundle_id
        verify_bundle(db.get(ExportBundle, first), storage)
        job.status = "pending"
        db.commit()
        job = orch.advance_until_gate(db, job_id)
        assert job.export_bundle_id == first
        assert db.query(ExportBundle).filter_by(job_id=job_id).count() == 1
        assert db.query(AuditEvent).filter_by(job_id=job_id, event_type="export_completed").count() == 1
        job = orch.request_additional_export(db, job_id)
        assert job.status == "completed", job.last_error
        assert job.export_bundle_id != first
        assert db.query(ExportBundle).filter_by(job_id=job_id).count() == 2


def test_interrupted_publication_is_cleaned_without_touching_media(reviewed_job):
    job_id, video_id, qa_id, storage = reviewed_job
    settings = get_settings()
    with get_session_factory()() as db:
        orchestrator().record_human_approval(db, job_id, ApprovalDecisionType.APPROVED, auto_advance=False)
        job = db.get(ProductionJob, job_id)
        approval = db.query(ApprovalDecision).filter_by(job_id=job_id).one()
        root = settings.resolve_path(settings.exports_dir)
        publication = ExportPublication(root, job_id, 1, storage)
        build_export_bundle(db, job, job.source_asset, db.get(VideoGeneration, video_id),
                            db.get(QualityInspection, qa_id), settings, get_studio_config(),
                            storage, publication, approval, "a" * 64)
        db.rollback()  # Simulate a crash before the database commit.
        assert publication.directory.exists() and publication.stage.exists()
        assert recover_exports(db, settings, storage) == []
        assert not publication.directory.exists() and not publication.zip_path.exists()
        assert not publication.stage.exists() and not storage.exists(publication.key)
        assert storage.exists("video.mp4") and storage.exists("source.jpg")
        assert recover_exports(db, settings, storage) == []


def test_interrupted_journal_creation_cleans_only_known_staging_files(isolated_env):
    root = get_settings().resolve_path(get_settings().exports_dir)
    early = root / (".nature-export-" + uuid.uuid4().hex)
    early.mkdir()
    (early / ".nature-export.tmp").write_text("partial", encoding="utf-8")
    unknown = root / (".nature-export-" + uuid.uuid4().hex)
    unknown.mkdir()
    (unknown / "keep.txt").write_text("unrelated", encoding="utf-8")
    with get_session_factory()() as db:
        assert recover_exports(db, get_settings(), get_storage()) == []
    assert not early.exists() and (unknown / "keep.txt").is_file()


def test_corrupted_export_is_not_successful_and_audit_is_not_duplicated(reviewed_job):
    job_id, _, _, storage = reviewed_job
    with get_session_factory()() as db:
        job = orchestrator().record_human_approval(db, job_id, ApprovalDecisionType.APPROVED)
        assert job.status == "completed", job.last_error
        bundle = db.get(ExportBundle, job.export_bundle_id)
        (Path(bundle.local_export_dir) / "cover.jpg").write_bytes(b"corrupt")
        assert recover_exports(db, get_settings(), storage)
        assert bundle.integrity_status == "invalid" and job.status == "failed"
        recover_exports(db, get_settings(), storage)
        assert db.query(AuditEvent).filter_by(job_id=job_id, event_type="export_integrity_failed").count() == 1


def test_missing_media_and_append_only_history(reviewed_job):
    job_id, _, _, storage = reviewed_job
    with get_session_factory()() as db:
        storage.delete("video.mp4")
        with pytest.raises(ValueError, match="missing"):
            orchestrator().record_human_approval(db, job_id, ApprovalDecisionType.APPROVED)
        event = AuditEvent(job_id=job_id, actor="test", event_type="test", message="original")
        db.add(event)
        db.commit()
        event.message = "changed"
        with pytest.raises(ValueError, match="append-only"):
            db.commit()
        db.rollback()


def test_export_write_failure_rolls_back_and_cleans_staging(reviewed_job, monkeypatch):
    job_id, _, _, storage = reviewed_job
    original = storage.put_file
    def fail_export(path, key, **kwargs):
        if key.startswith("exports/"):
            raise OSError("disk full")
        return original(path, key, **kwargs)
    monkeypatch.setattr(storage, "put_file", fail_export)
    with get_session_factory()() as db:
        job = orchestrator().record_human_approval(db, job_id, ApprovalDecisionType.APPROVED)
        assert job.status == "failed" and "disk full" in job.last_error
        assert db.query(ExportBundle).filter_by(job_id=job_id).count() == 0
        root = get_settings().resolve_path(get_settings().exports_dir)
        assert not list(root.glob(".nature-export-*"))
        assert not list(root.glob(f"{job_id}_v*"))
        assert storage.exists("video.mp4")


def test_export_database_failure_rolls_back_publication(reviewed_job):
    job_id, _, _, storage = reviewed_job
    with get_session_factory()() as db:
        db.execute(text("CREATE TRIGGER fail_export BEFORE INSERT ON export_bundles "
                        "BEGIN SELECT RAISE(ABORT, 'simulated transaction failure'); END"))
        db.commit()
        job = orchestrator().record_human_approval(db, job_id, ApprovalDecisionType.APPROVED)
        assert job.status == "failed"
        assert "simulated transaction failure" in job.last_error
        assert db.query(ExportBundle).filter_by(job_id=job_id).count() == 0
        root = get_settings().resolve_path(get_settings().exports_dir)
        assert not list(root.glob(f"{job_id}_v*"))
        assert not storage.exists(f"exports/{job_id}/bundle_v1.zip")


def test_quality_transaction_failure_is_reported_without_partial_review(reviewed_job, monkeypatch):
    job_id, _, _, _ = reviewed_job
    orch = orchestrator()
    report = SimpleNamespace(
        passed=True, inspector_backend="test", overall_score=90,
        recommended_action=RecommendedAction.APPROVE_READY, model_dump=lambda: {},
    )
    monkeypatch.setattr(orch.quality_inspector, "run", lambda *args, **kwargs: report)
    with get_session_factory()() as db:
        db.execute(text("CREATE TRIGGER fail_qa BEFORE INSERT ON quality_inspections "
                        "BEGIN SELECT RAISE(ABORT, 'review write failed'); END"))
        job = db.get(ProductionJob, job_id)
        job.current_stage = "quality_inspection"
        job.status = "pending"
        db.commit()
        job = orch.advance_until_gate(db, job_id)
        assert job.status == "failed" and "review write failed" in job.last_error
        assert db.query(QualityInspection).filter_by(job_id=job_id).count() == 1
