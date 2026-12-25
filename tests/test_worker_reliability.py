"""Phase 2 worker lifecycle, ownership, cancellation and Qt dispatch tests."""
from __future__ import annotations

import shutil
import threading
import time

import pytest

from app.config import get_settings, get_studio_config
from app.db.models import AuditEvent, ProductionJob, StageRun
from app.db.session import get_session_factory
from app.media.atomic_files import atomic_output
from app.orchestrator.engine import MasterOrchestrator
from app.schemas.domain import JobStatus, WorkflowStage
from app.storage import get_storage
from app.worker.cancellation import check_cancelled, run_media_process
from app.worker.service import BackgroundWorkerService
from app.worker.ownership import job_paths, state_guard, write_control


def wait_for(predicate, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    assert predicate(), 'Timed out waiting for condition'


def orchestrator():
    return MasterOrchestrator(get_settings(), get_studio_config(), get_storage())


def create_job():
    with get_session_factory()() as db:
        return orchestrator().create_job(db, 'Worker test', 'dark_forest', auto_advance=False).id


def job_state(job_id):
    with get_session_factory()() as db:
        job = db.get(ProductionJob, job_id)
        return job.status, job.current_stage


def install_slow_research(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    calls = []
    def research(self, db, job):
        calls.append(job.id)
        run, start = self._start_stage_run(db, job, 'research', 'test', {})
        job.status = JobStatus.RUNNING.value
        db.commit()
        entered.set()
        while not release.wait(0.01):
            check_cancelled()
        check_cancelled()
        self._finish_stage_run(db, run, start, 'succeeded')
        job.current_stage = WorkflowStage.SOURCE_APPROVAL.value
        job.status = JobStatus.AWAITING_APPROVAL.value
        db.commit()
    monkeypatch.setattr(MasterOrchestrator, '_run_research_stage', research)
    return entered, release, calls


def test_pause_active_job_and_resume_at_same_stage(isolated_env, monkeypatch):
    entered, release, calls = install_slow_research(monkeypatch)
    job_id = create_job()
    worker = BackgroundWorkerService(poll_interval_sec=0.05)
    worker.start()
    try:
        assert entered.wait(5)
        with get_session_factory()() as db:
            orchestrator().pause_job(db, job_id)
        wait_for(lambda: job_state(job_id) == ('paused', 'research'))
        with get_session_factory()() as db:
            assert db.query(StageRun).filter_by(job_id=job_id, status='interrupted').count() == 1
            assert db.query(AuditEvent).filter_by(job_id=job_id, event_type='job_paused').count() == 1
            orchestrator().resume_job(db, job_id)
        release.set()
        wait_for(lambda: job_state(job_id) == ('awaiting_approval', 'source_approval'))
        assert calls == [job_id, job_id]
    finally:
        release.set()
        assert worker.stop(5)


def test_stop_active_job_does_not_get_overwritten(isolated_env, monkeypatch):
    entered, release, calls = install_slow_research(monkeypatch)
    job_id = create_job()
    worker = BackgroundWorkerService(poll_interval_sec=0.05)
    worker.start()
    try:
        assert entered.wait(5)
        with get_session_factory()() as db:
            orchestrator().stop_job(db, job_id)
        wait_for(lambda: job_state(job_id) == ('stopped', 'research'))
        release.set()
        time.sleep(0.15)
        assert calls == [job_id]
        assert job_state(job_id) == ('stopped', 'research')
    finally:
        release.set()
        assert worker.stop(5)


def test_global_pause_and_resume_restarts_checkpoint(isolated_env, monkeypatch):
    entered, release, calls = install_slow_research(monkeypatch)
    job_id = create_job()
    worker = BackgroundWorkerService(poll_interval_sec=0.05)
    worker.start()
    try:
        assert entered.wait(5)
        worker.pause()
        wait_for(lambda: job_state(job_id) == ('pending', 'research'))
        assert worker.get_snapshot().state == 'paused'
        release.set()
        worker.resume()
        wait_for(lambda: job_state(job_id) == ('awaiting_approval', 'source_approval'))
        assert len(calls) == 2
    finally:
        release.set()
        assert worker.stop(5)


def test_stop_during_ffmpeg_preserves_previous_output(isolated_env, monkeypatch, tmp_path):
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        pytest.skip('FFmpeg is not on PATH')
    entered = threading.Event()
    output = tmp_path / 'published.mp4'
    output.write_bytes(b'previous completed output')
    def research(self, db, job):
        self._start_stage_run(db, job, 'research', 'test', {})
        job.status = JobStatus.RUNNING.value
        db.commit()
        with atomic_output(output) as temporary:
            entered.set()
            run_media_process([ffmpeg, '-y', '-re', '-f', 'lavfi', '-i', 'testsrc=size=320x240:rate=30',
                               '-t', '30', '-c:v', 'mpeg4', str(temporary)], capture_output=True, text=True)
    monkeypatch.setattr(MasterOrchestrator, '_run_research_stage', research)
    job_id = create_job()
    worker = BackgroundWorkerService(poll_interval_sec=0.05)
    worker.start()
    try:
        assert entered.wait(5)
        wait_for(lambda: bool(list(tmp_path.glob('.*.partial.mp4'))))
        time.sleep(0.3)
        with get_session_factory()() as db:
            orchestrator().stop_job(db, job_id)
        wait_for(lambda: job_state(job_id) == ('stopped', 'research'))
        assert output.read_bytes() == b'previous completed output'
        assert not list(tmp_path.glob('*.partial.mp4'))
        assert not list(tmp_path.glob('.*.partial.mp4'))
    finally:
        assert worker.stop(5)


def test_shutdown_timeout_keeps_live_thread_reference(isolated_env, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    worker = BackgroundWorkerService()
    monkeypatch.setattr(worker, '_loop', lambda: (entered.set(), release.wait(5)))
    worker.start()
    try:
        assert entered.wait(5)
        thread = worker._thread
        assert worker.stop(0.01) is False
        assert worker._thread is thread and thread.is_alive()
        assert worker.get_snapshot().state == 'stopping'
        worker.start()
        assert worker._thread is thread
    finally:
        release.set()
        assert worker.stop(5)
    assert worker._thread is None
    assert not thread.is_alive()


def test_duplicate_workers_and_job_owners_are_prevented(isolated_env, monkeypatch):
    entered, release, calls = install_slow_research(monkeypatch)
    job_id = create_job()
    first, second = BackgroundWorkerService(0.05), BackgroundWorkerService(0.05)
    first.start()
    try:
        assert entered.wait(5)
        first_thread = first._thread
        first.start()
        assert first._thread is first_thread
        second.start()
        wait_for(lambda: not second.is_alive())
        assert 'Another background worker' in second.get_snapshot().last_error
        with get_session_factory()() as db:
            result = orchestrator().advance_until_gate(db, job_id)
            assert result.status == 'running'
            with pytest.raises(ValueError, match='being processed'):
                orchestrator().retry_job(db, job_id, auto_advance=False)
        assert calls == [job_id]
        release.set()
        wait_for(lambda: job_state(job_id)[0] == 'awaiting_approval')
    finally:
        release.set()
        assert first.stop(5)
        assert second.stop(5)


def test_recovery_applies_control_left_at_a_gate(isolated_env):
    job_id = create_job()
    with get_session_factory()() as db:
        job = db.get(ProductionJob, job_id)
        job.current_stage = WorkflowStage.SOURCE_APPROVAL.value
        job.status = JobStatus.AWAITING_APPROVAL.value
        db.commit()
        _run, guard, control = job_paths(db, job_id)
        with state_guard(guard):
            write_control(control, 'stop')
        assert orchestrator().recover_interrupted_jobs(db) == []
        db.refresh(job)
        assert job.status == JobStatus.STOPPED.value
        assert not control.exists()
        assert db.query(AuditEvent).filter_by(job_id=job_id, event_type='job_stopped').count() == 1


def test_repeated_pause_resume_and_thread_cleanup(isolated_env, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    worker = BackgroundWorkerService()
    monkeypatch.setattr(worker, '_loop', lambda: (entered.set(), release.wait(5)))
    worker.start()
    try:
        assert entered.wait(5)
        def toggle():
            for _ in range(100):
                worker.pause()
                worker.resume()
        threads = [threading.Thread(target=toggle) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
            assert not thread.is_alive()
        assert worker.get_snapshot().state == 'running'
    finally:
        release.set()
        assert worker.stop(5)
    assert worker._thread is None


def test_gui_remains_responsive_during_background_action(isolated_env, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    from app.desktop.main_window import NatureStudioWindow
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    window = NatureStudioWindow(BackgroundWorkerService(), on_explicit_quit=lambda: None)
    entered, release, tick = threading.Event(), threading.Event(), threading.Event()
    results = []
    def operation():
        entered.set()
        assert release.wait(5)
        return threading.get_ident()
    try:
        window._submit(operation, lambda thread_id: results.append((thread_id, threading.get_ident())))
        assert entered.wait(3)
        QTimer.singleShot(0, tick.set)
        wait_for(lambda: (app.processEvents(), tick.is_set())[1])
        assert not results
        release.set()
        wait_for(lambda: (app.processEvents(), bool(results))[1])
        assert results[0][0] != results[0][1]
        assert results[0][1] == threading.get_ident()
    finally:
        release.set()
        window.prepare_for_quit()
        wait_for(window.tasks.is_idle)
        window.close()
