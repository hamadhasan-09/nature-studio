"""Independent background production worker decoupled from the PySide6 GUI.

Key properties:
- Runs in its own dedicated daemon=False Python thread with clean shutdown join().
- On startup, automatically recovers jobs left in 'running' status from a prior crash or Windows restart.
- Supports Pause / Resume / Stop without closing the app or losing DB state.
- Keeps processing pending jobs even when the desktop window is closed/hidden to the system tray.
- Never triggers paid video APIs or automatic publishing.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.config import get_settings, get_studio_config
from app.db.models import ProductionJob, SourceAsset
from app.db.session import get_session_factory, init_db
from app.orchestrator.engine import MasterOrchestrator
from app.schemas.domain import JobStatus, WorkflowStage
from app.services.flow_handoff import FlowDropInMonitor
from app.services.publishing import PublishingPerformanceAgent
from app.services.schedule_service import compute_schedule_status
from app.storage import get_storage
from app.worker.ownership import FileLease, lock_directory
from app.worker.cancellation import WorkInterrupted, cancellation_scope


@dataclass
class WorkerSnapshot:
    state: str = "stopped"  # stopped | running | paused | stopping
    active_job_id: str | None = None
    active_job_title: str | None = None
    recovered_on_start: int = 0
    jobs_processed: int = 0
    last_error: str | None = None
    last_tick_at: str | None = None
    pending_count: int = 0
    awaiting_approval_count: int = 0
    awaiting_dropin_count: int = 0
    pending_source_count: int = 0
    schedule: dict[str, Any] = field(default_factory=dict)


class BackgroundWorkerService:
    """Thread-safe background worker driving MasterOrchestrator jobs."""

    def __init__(
        self,
        poll_interval_sec: float = 1.5,
        on_snapshot: Callable[[WorkerSnapshot], None] | None = None,
        on_notification: Callable[[str, str], None] | None = None,
    ) -> None:
        self.poll_interval_sec = poll_interval_sec
        self._on_snapshot = on_snapshot
        self._on_notification = on_notification

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._run_event = threading.Event()  # set = active, clear = paused
        self._thread: threading.Thread | None = None
        self._last_alert_key: str | None = None
        self._snapshot = WorkerSnapshot(state="stopped")

    def get_snapshot(self) -> WorkerSnapshot:
        with self._lock:
            return WorkerSnapshot(
                state=self._snapshot.state,
                active_job_id=self._snapshot.active_job_id,
                active_job_title=self._snapshot.active_job_title,
                recovered_on_start=self._snapshot.recovered_on_start,
                jobs_processed=self._snapshot.jobs_processed,
                last_error=self._snapshot.last_error,
                last_tick_at=self._snapshot.last_tick_at,
                pending_count=self._snapshot.pending_count,
                awaiting_approval_count=self._snapshot.awaiting_approval_count,
                awaiting_dropin_count=self._snapshot.awaiting_dropin_count,
                pending_source_count=self._snapshot.pending_source_count,
                schedule=dict(self._snapshot.schedule),
            )

    def _emit_snapshot(self, **updates: Any) -> None:
        with self._lock:
            if updates.get('state') == 'running':
                if self._stop_event.is_set():
                    updates['state'] = 'stopping'
                elif not self._run_event.is_set():
                    updates['state'] = 'paused'
            for k, v in updates.items():
                setattr(self._snapshot, k, v)
            snap = WorkerSnapshot(
                state=self._snapshot.state,
                active_job_id=self._snapshot.active_job_id,
                active_job_title=self._snapshot.active_job_title,
                recovered_on_start=self._snapshot.recovered_on_start,
                jobs_processed=self._snapshot.jobs_processed,
                last_error=self._snapshot.last_error,
                last_tick_at=self._snapshot.last_tick_at,
                pending_count=self._snapshot.pending_count,
                awaiting_approval_count=self._snapshot.awaiting_approval_count,
                awaiting_dropin_count=self._snapshot.awaiting_dropin_count,
                pending_source_count=self._snapshot.pending_source_count,
                schedule=dict(self._snapshot.schedule),
            )
        if self._on_snapshot:
            try:
                self._on_snapshot(snap)
            except Exception:
                pass

    def _notify(self, title: str, message: str) -> None:
        if self._on_notification:
            try:
                self._on_notification(title, message)
            except Exception:
                pass

    def is_alive(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def is_paused(self) -> bool:
        return not self._run_event.is_set() and not self._stop_event.is_set()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                if not self._stop_event.is_set():
                    self.resume()
                return
            self._stop_event.clear()
            self._run_event.set()
            self._thread = threading.Thread(target=self._run, name="NatureStudioWorker", daemon=False)
            self._emit_snapshot(state="running", last_error=None)
            self._thread.start()

    def pause(self) -> None:
        with self._lock:
            if not self.is_alive() or self._stop_event.is_set():
                return
            self._run_event.clear()
            self._emit_snapshot(state="paused")

    def resume(self) -> None:
        with self._lock:
            if not self.is_alive():
                self.start()
                return
            if self._stop_event.is_set():
                return
            self._run_event.set()
            self._emit_snapshot(state="running")

    def request_stop(self) -> None:
        """Signal shutdown without blocking the caller."""
        with self._lock:
            self._stop_event.set()
            self._run_event.set()
            if self.is_alive():
                self._emit_snapshot(state="stopping")

    def stop(self, timeout_sec: float = 10.0) -> bool:
        """Return False on timeout and retain ownership of the live thread."""
        with self._lock:
            self.request_stop()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout_sec)
        with self._lock:
            if thread is not None and thread.is_alive():
                return False
            if self._thread is thread:
                self._thread = None
                self._emit_snapshot(state="stopped", active_job_id=None, active_job_title=None)
            return True

    def _run(self) -> None:
        lease = None
        try:
            init_db()
            with get_session_factory()() as db:
                lease = FileLease(lock_directory(db) / 'worker.lock')
                if not lease.acquire():
                    self._emit_snapshot(last_error='Another background worker owns this database.')
                    return
            self._loop()
        except Exception as exc:
            self._emit_snapshot(last_error=f'Worker error: {exc}')
        finally:
            if lease is not None:
                lease.release()
            self._emit_snapshot(state='stopped', active_job_id=None, active_job_title=None)

    def _loop(self) -> None:
        settings = get_settings()
        studio_cfg = get_studio_config()
        storage = get_storage()
        orch = MasterOrchestrator(settings, studio_cfg, storage)
        session_factory = get_session_factory()
        flow_monitor = FlowDropInMonitor(settings)
        publishing = PublishingPerformanceAgent(settings, storage)

        # Startup restart recovery: any job left in 'running' after crash/reboot returns to 'pending'
        try:
            with session_factory() as db:
                from app.orchestrator.export_integrity import recover_exports
                problems = recover_exports(db, settings, storage)
                if problems:
                    self._emit_snapshot(last_error="Export recovery: " + "; ".join(problems))
                recovered = orch.recover_interrupted_jobs(db)
                publish_recovery = publishing.recover_after_restart(db)
                if recovered:
                    self._emit_snapshot(recovered_on_start=len(recovered))
                    self._notify(
                        "Nature Studio — Recovered Jobs",
                        f"Recovered {len(recovered)} unfinished job(s) after restart.",
                    )
                if publish_recovery["ambiguous"] or publish_recovery["overdue"]:
                    self._notify(
                        "Nature Studio — Publishing Needs Review",
                        f"{publish_recovery['ambiguous']} uncertain upload(s) need platform verification; "
                        f"{publish_recovery['overdue']} overdue schedule(s) need reconfirmation.",
                    )
        except Exception as exc:
            self._emit_snapshot(last_error=f"Recovery error: {exc}")

        while not self._stop_event.is_set():
            if not self._run_event.is_set():
                self._emit_snapshot(
                    state="paused",
                    active_job_id=None,
                    active_job_title=None,
                    last_tick_at=datetime.now(timezone.utc).isoformat(),
                )
                time.sleep(0.25)
                continue

            try:
                with session_factory() as db:
                    with cancellation_scope(lambda: 'worker_stop' if self._stop_event.is_set() else
                                            ('worker_pause' if not self._run_event.is_set() else None)):
                        flow_monitor.scan(db)
                        publishing.tick(db)
                    pending_count = db.query(ProductionJob).filter_by(status=JobStatus.PENDING.value).count()
                    awaiting_approval = db.query(ProductionJob).filter_by(status=JobStatus.AWAITING_APPROVAL.value).count()
                    awaiting_dropin = db.query(ProductionJob).filter_by(status=JobStatus.AWAITING_DROPIN.value).count()
                    pending_sources = db.query(SourceAsset).filter_by(approval_status="pending").count()
                    sched = compute_schedule_status()

                    self._emit_snapshot(
                        state="running",
                        pending_count=pending_count,
                        awaiting_approval_count=awaiting_approval,
                        awaiting_dropin_count=awaiting_dropin,
                        pending_source_count=pending_sources,
                        schedule=sched,
                        last_tick_at=datetime.now(timezone.utc).isoformat(),
                    )

                    # Notify once per state change when approval window is active or new approvals wait
                    action_total = awaiting_approval + awaiting_dropin + pending_sources
                    alert_key = f"{sched['next_post_slot']}:{sched['approval_due_now']}:{awaiting_approval}:{awaiting_dropin}:{pending_sources}"
                    if (sched["approval_due_now"] or action_total > 0) and alert_key != self._last_alert_key:
                        if action_total > 0 or sched["approval_due_now"]:
                            self._last_alert_key = alert_key
                            self._notify(
                                "Nature Studio — Action Needed",
                                f"Pending approvals: {awaiting_approval}, sources: {pending_sources}, Flow drop-ins: {awaiting_dropin}. "
                                f"Slot: {sched['daily_post_time']} {sched['timezone']}.",
                            )

                    next_job = (
                        db.query(ProductionJob)
                        .filter_by(status=JobStatus.PENDING.value)
                        .order_by(ProductionJob.created_at.asc())
                        .first()
                    )
                    if next_job is not None:
                        job_id = next_job.id
                        job_title = next_job.title
                        self._emit_snapshot(active_job_id=job_id, active_job_title=job_title)
                        result_job = orch.advance_until_gate(
                            db,
                            job_id,
                            should_pause=lambda: (not self._run_event.is_set()) and (not self._stop_event.is_set()),
                            should_stop=lambda: self._stop_event.is_set(),
                        )
                        processed = self.get_snapshot().jobs_processed + 1
                        self._emit_snapshot(
                            active_job_id=None,
                            active_job_title=None,
                            jobs_processed=processed,
                        )
                        if result_job.status == JobStatus.AWAITING_APPROVAL.value:
                            gate_label = (
                                "Source Approval"
                                if result_job.current_stage == WorkflowStage.SOURCE_APPROVAL.value
                                else "Final Human Approval"
                            )
                            self._notify("Nature Studio — Approval Gate", f"'{job_title}' awaits {gate_label}.")
                        elif result_job.status == JobStatus.AWAITING_DROPIN.value:
                            self._notify(
                                "Nature Studio — Google Flow Clip Needed",
                                f"'{job_title}' is ready for manual Google Flow clip import.",
                            )
                        continue
            except WorkInterrupted:
                continue
            except Exception as exc:
                self._emit_snapshot(active_job_id=None, active_job_title=None, last_error=str(exc))

            # Interruptible sleep so Stop / Pause responds promptly
            self._stop_event.wait(timeout=self.poll_interval_sec)

        # The wrapper releases the process lease and publishes the final state.
