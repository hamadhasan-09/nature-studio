"""Master Orchestrator — deterministic state machine coordinating all 4 specialized agents.

Workflow:
  Research -> Source Approval (HUMAN GATE) -> Motion Planning -> Video Generation
           -> Quality Inspection -> Human Approval (HUMAN GATE) -> Export

Engineering invariants:
- Pure deterministic Python state machine (no flaky LLM orchestrator loop).
- Records every stage attempt, input/output JSON, duration, and error in stage_runs + audit_events.
- Enforces bounded retries and explicit failure states.
- NEVER bypasses Source Approval or Human Approval.
- NEVER auto-publishes in MVP (Export creates manual platform-ready packages only).
"""
from __future__ import annotations

import hashlib
import tempfile
import time
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.agents.motion_director import MotionDirectorAgent
from app.agents.quality_inspector import QualityInspectorAgent
from app.agents.research_agent import ResearchAgent
from app.agents.video_production import VideoProductionAgent
from app.config import Settings, StudioYamlConfig
from app.db.base import utcnow
from app.db.models import (
    ApprovalDecision,
    AuditEvent,
    ExportBundle,
    MotionPlanRecord,
    PhotoRecommendation,
    ProjectPhotoSelection,
    ProductionProject,
    ProductionJob,
    ProjectSlot,
    QualityInspection,
    SourceAsset,
    StageRun,
    VideoGeneration,
)
from app.orchestrator.exporter import build_export_bundle
from app.orchestrator.export_integrity import publication_scope, verify_bundle
from app.schemas.agents import MotionPlan
from app.schemas.domain import ApprovalDecisionType, JobStatus, RecommendedAction, WorkflowStage
from app.services.ambient_audio import match_ambient_audio
from app.services.media_integrity import reviewed_video_hash, storage_sha256
from app.services.schedule_service import compute_schedule_status
from app.storage.base import ObjectStorage
from app.worker.cancellation import WorkInterrupted, cancellation_scope, check_cancelled
from app.worker.ownership import (
    FileLease, clear_control, job_paths, read_control, state_guard, write_control,
)


class MasterOrchestrator:
    """Deterministic coordinator for the AI Nature Content Production Studio."""

    name = "master_orchestrator"

    def __init__(self, settings: Settings, studio_cfg: StudioYamlConfig, storage: ObjectStorage) -> None:
        self.settings = settings
        self.studio_cfg = studio_cfg
        self.storage = storage
        self.research_agent = ResearchAgent(settings, studio_cfg, storage)
        self.motion_director = MotionDirectorAgent(settings, studio_cfg)
        self.video_production = VideoProductionAgent(settings, studio_cfg, storage)
        self.quality_inspector = QualityInspectorAgent(settings, studio_cfg, storage)

    def _audit(
        self,
        db: Session,
        event_type: str,
        message: str,
        job_id: str | None = None,
        actor: str = "master_orchestrator",
        payload: dict[str, Any] | None = None,
    ) -> None:
        db.add(AuditEvent(
            job_id=job_id,
            actor=actor,
            event_type=event_type,
            message=message,
            payload_json=payload or {},
        ))

    def _start_stage_run(
        self, db: Session, job: ProductionJob, stage: str, agent_name: str, input_json: dict[str, Any]
    ) -> tuple[StageRun, float]:
        counts = dict(job.attempt_counts or {})
        attempt = counts.get(stage, 0) + 1
        counts[stage] = attempt
        job.attempt_counts = counts
        run = StageRun(
            job_id=job.id,
            stage=stage,
            agent_name=agent_name,
            attempt=attempt,
            status="running",
            input_json=input_json,
        )
        db.add(run)
        db.commit()
        return run, time.monotonic()

    def _finish_stage_run(
        self,
        db: Session,
        run: StageRun,
        t0: float,
        status: str,
        output_json: dict[str, Any] | None = None,
        error_message: str | None = None,
        commit: bool = True,
    ) -> None:
        run.status = status
        run.output_json = output_json or {}
        run.error_message = error_message
        run.finished_at = utcnow()
        run.duration_ms = int((time.monotonic() - t0) * 1000)
        if commit:
            db.commit()

    @contextmanager
    def _gate_lock(self, db: Session, job_id: str):
        run_path, guard_path, _ = job_paths(db, job_id)
        lease = FileLease(run_path)
        with state_guard(guard_path):
            if not lease.acquire():
                raise ValueError("This job is currently being processed.")
        try:
            db.expire_all()
            yield
        except BaseException:
            db.rollback()
            raise
        finally:
            lease.release()

    def create_job(
        self,
        db: Session,
        title: str,
        category: str,
        source_asset_id: str | None = None,
        video_provider: str = "google_flow",
        target_duration_sec: float = 12.0,
        dry_run: bool = False,
        auto_advance: bool = True,
        project_id: str | None = None,
    ) -> ProductionJob:
        if not self.studio_cfg.get_category(category):
            raise ValueError(f"Unknown category '{category}'")
        if project_id:
            project = db.get(ProductionProject, project_id)
            if not project or project.status != "active":
                raise ValueError("The selected project is missing or is no longer active.")
            if project.category != category:
                raise ValueError("The job category must match its project category.")

        sched = compute_schedule_status()
        tz = ZoneInfo(sched["timezone"])
        scheduled_post = datetime.fromisoformat(sched["next_post_slot"]).astimezone(tz)

        job = ProductionJob(
            project_id=project_id,
            title=title,
            category=category,
            source_asset_id=source_asset_id,
            current_stage=WorkflowStage.RESEARCH.value,
            status=JobStatus.PENDING.value,
            video_provider=video_provider,
            target_duration_sec=max(10.0, min(15.0, target_duration_sec)),
            dry_run=dry_run,
            scheduled_post_for=scheduled_post,
            max_retries=self.studio_cfg.orchestrator.max_retries_per_stage,
            attempt_counts={},
        )
        db.add(job)
        db.commit()
        db.refresh(job)

        self._audit(
            db,
            "job_created",
            f"Created production job '{job.title}' ({category})",
            job_id=job.id,
            payload={"video_provider": video_provider, "dry_run": dry_run, "source_asset_id": source_asset_id,
                     "project_id": project_id},
        )
        db.commit()

        if auto_advance:
            return self.advance_until_gate(db, job.id)
        return job

    def create_project(
        self,
        db: Session,
        title: str,
        category: str,
        source_asset_id: str | None = None,
        video_provider: str = "google_flow",
        target_duration_sec: float = 12.0,
        dry_run: bool = False,
        auto_advance: bool = True,
    ) -> tuple[ProductionProject, ProductionJob]:
        """Create a project waiting for photo choice, or attach an explicitly supplied source."""
        if not self.studio_cfg.get_category(category):
            raise ValueError(f"Unknown category '{category}'")

        slot = (
            db.query(ProjectSlot)
            .filter(ProjectSlot.project_id.is_(None))
            .order_by(ProjectSlot.slot_number.asc())
            .with_for_update(skip_locked=True)
            .first()
        )
        if slot is None:
            raise ValueError("All three active project slots are in use. Complete or archive a project first.")

        project = ProductionProject(title=title, category=category, status="active")
        db.add(project)
        db.flush()
        slot.project_id = project.id
        asset = db.get(SourceAsset, source_asset_id) if source_asset_id else None
        if source_asset_id and (not asset or not asset.usage_permitted or asset.is_ai_generated or asset.is_synthetic_test_fixture):
            raise ValueError("The selected source photo is missing or is not permitted for production.")
        sched = compute_schedule_status()
        tz = ZoneInfo(sched["timezone"])
        scheduled_post = datetime.fromisoformat(sched["next_post_slot"]).astimezone(tz)
        job = ProductionJob(
            project_id=project.id,
            title=title,
            category=category,
            source_asset_id=asset.id if asset else None,
            current_stage=WorkflowStage.MOTION_PLANNING.value if asset else WorkflowStage.PHOTO_SELECTION.value,
            status=JobStatus.READY_FOR_PRODUCTION.value if asset else JobStatus.AWAITING_SELECTION.value,
            video_provider=video_provider,
            target_duration_sec=max(10.0, min(15.0, target_duration_sec)),
            dry_run=dry_run,
            scheduled_post_for=scheduled_post,
            max_retries=self.studio_cfg.orchestrator.max_retries_per_stage,
            attempt_counts={},
        )
        db.add(job)
        db.flush()
        if asset:
            db.add(ProjectPhotoSelection(project_id=project.id, source_asset_id=asset.id))
        self._audit(
            db,
            "project_created",
            f"Created project '{project.title}' ({category}).",
            job_id=job.id,
            payload={"project_id": project.id, "selected_asset_id": asset.id if asset else None},
        )
        db.commit()
        db.refresh(project)
        db.refresh(job)
        # A selected source starts at Agent 2's existing motion-planning handoff.
        return project, job

    def select_project_photos(
        self,
        db: Session,
        project_id: str,
        *,
        recommendation_ids: list[str] | None = None,
        source_asset_ids: list[str] | None = None,
    ) -> tuple[str, list[str]]:
        """Attach chosen photos and give every project photo its own production job."""
        project = db.get(ProductionProject, project_id)
        if not project or project.status != "active":
            raise ValueError("The selected project is missing or is no longer active.")
        template_job = (
            db.query(ProductionJob)
            .filter_by(project_id=project_id)
            .order_by(ProductionJob.created_at.desc(), ProductionJob.id.desc())
            .first()
        )
        if not template_job:
            raise ValueError("The project has no production job.")

        assets: list[SourceAsset] = []
        seen: set[str] = set()
        recommendation_by_asset: dict[str, str] = {}
        for asset_id in source_asset_ids or []:
            asset = db.get(SourceAsset, asset_id)
            if not asset:
                raise ValueError(f"Selected photo was not found: {asset_id}")
            if asset.id not in seen:
                assets.append(asset)
                seen.add(asset.id)
        for recommendation_id in recommendation_ids or []:
            recommendation = db.get(PhotoRecommendation, recommendation_id)
            if not recommendation:
                raise ValueError("A selected photo recommendation expired. Run discovery again.")
            asset = self.research_agent.materialize_recommendation(db, recommendation.id)
            recommendation_by_asset[asset.id] = recommendation.id
            if asset.id not in seen:
                assets.append(asset)
                seen.add(asset.id)
        if not assets:
            raise ValueError("Select at least one photo for this project.")
        if any(not asset.usage_permitted or asset.is_ai_generated or asset.is_synthetic_test_fixture for asset in assets):
            raise ValueError("Only permitted, non-synthetic photographs can be selected for production.")

        photo_jobs: list[ProductionJob] = []
        for asset in assets:
            already = db.query(ProjectPhotoSelection).filter_by(
                project_id=project.id, source_asset_id=asset.id
            ).first()
            if not already:
                db.add(ProjectPhotoSelection(
                    project_id=project.id,
                    source_asset_id=asset.id,
                    recommendation_id=recommendation_by_asset.get(asset.id),
                ))

            job = db.query(ProductionJob).filter_by(
                project_id=project.id, source_asset_id=asset.id
            ).first()
            if not job:
                unassigned = db.query(ProductionJob).filter_by(
                    project_id=project.id, source_asset_id=None,
                    status=JobStatus.AWAITING_SELECTION.value,
                ).order_by(ProductionJob.created_at.asc(), ProductionJob.id.asc()).first()
                if unassigned:
                    job = unassigned
                    job.source_asset_id = asset.id
                    job.title = f"{project.title} — {asset.title}"[:256]
                    job.category = asset.category
                    job.current_stage = WorkflowStage.MOTION_PLANNING.value
                    job.status = JobStatus.READY_FOR_PRODUCTION.value
                else:
                    job = ProductionJob(
                        project_id=project.id,
                        title=f"{project.title} — {asset.title}"[:256],
                        category=asset.category,
                        source_asset_id=asset.id,
                        current_stage=WorkflowStage.MOTION_PLANNING.value,
                        status=JobStatus.READY_FOR_PRODUCTION.value,
                        video_provider=template_job.video_provider,
                        target_duration_sec=template_job.target_duration_sec,
                        dry_run=template_job.dry_run,
                        scheduled_post_for=template_job.scheduled_post_for,
                        max_retries=template_job.max_retries,
                        attempt_counts={},
                    )
                    db.add(job)
                    db.flush()
            photo_jobs.append(job)
            # Flush the assigned photo before looking for another unassigned project job.
            db.flush()

        db.flush()
        if not photo_jobs:
            raise ValueError("Select at least one photo for this project.")
        first_job = photo_jobs[0]
        self._audit(
            db,
            "project_photos_selected",
            f"Prepared {len(assets)} independent photo production record(s) for project '{project.title}'.",
            job_id=first_job.id,
            payload={"project_id": project.id, "source_asset_ids": [asset.id for asset in assets],
                     "job_ids": [item.id for item in photo_jobs]},
        )
        db.commit()
        return first_job.id, [asset.id for asset in assets]

    def prepare_photo_flow_handoff(self, db: Session, job_id: str) -> ProductionJob:
        """Run motion planning for one selected photo and persist its manual Flow package."""
        job = db.get(ProductionJob, job_id, populate_existing=True)
        if not job or not job.project_id or not job.source_asset_id:
            raise ValueError("Select a project photo before preparing a Google Flow prompt.")
        if job.video_provider != "google_flow":
            raise ValueError("This project photo is not configured for Google Flow.")
        if job.status == JobStatus.AWAITING_DROPIN.value:
            return job
        if job.status != JobStatus.READY_FOR_PRODUCTION.value or job.current_stage != WorkflowStage.MOTION_PLANNING.value:
            raise ValueError("This photo is not waiting for its first motion prompt.")
        result = self.advance_until_gate(db, job.id)
        if result.status != JobStatus.AWAITING_DROPIN.value:
            raise ValueError(result.last_error or "Could not prepare the Google Flow handoff.")
        return result

    @staticmethod
    def _finish_project(db: Session, job: ProductionJob, status: str) -> None:
        if not job.project_id:
            return
        project = db.get(ProductionProject, job.project_id)
        jobs = db.query(ProductionJob).filter_by(project_id=job.project_id).all()
        if not jobs or any(item.status not in (JobStatus.COMPLETED.value, JobStatus.CANCELLED.value)
                           for item in jobs):
            return
        if project:
            project.status = (
                "completed" if all(item.status == JobStatus.COMPLETED.value for item in jobs)
                else "cancelled" if all(item.status == JobStatus.CANCELLED.value for item in jobs)
                else status
            )
        slot = db.query(ProjectSlot).filter_by(project_id=job.project_id).first()
        if slot:
            slot.project_id = None

    def recover_interrupted_jobs(self, db: Session) -> list[str]:
        """Recover jobs left in 'running' status after a crash, forced shutdown, or Windows restart."""
        candidates = db.query(ProductionJob).filter(ProductionJob.status.notin_([
            JobStatus.COMPLETED.value, JobStatus.CANCELLED.value,
        ])).all()
        recovered_ids: list[str] = []
        for job in candidates:
            run_path, guard_path, control_path = job_paths(db, job.id)
            if job.status != JobStatus.RUNNING.value and not control_path.exists():
                continue
            with state_guard(guard_path):
                lease = FileLease(run_path)
                if not lease.acquire():
                    continue  # Another process still owns this job.
                try:
                    db.refresh(job)
                    action = read_control(control_path)
                    if job.status != JobStatus.RUNNING.value and not action:
                        continue
                    if job.status == JobStatus.RUNNING.value:
                        self._interrupt_runs(db, job.id, 'Recovered after restart')
                        job.status = JobStatus.PENDING.value
                        job.last_error = "Recovered automatically after interrupted run / restart."
                        self._audit(db, 'job_recovered_after_restart',
                                    f"Recovered interrupted job '{job.title}' at stage '{job.current_stage}'.",
                                    job_id=job.id, payload={'stage': job.current_stage})
                        recovered_ids.append(job.id)
                    if action in ('pause', 'stop'):
                        self._apply_control(db, job, action, 'Recovered control request')
                    db.commit()
                    clear_control(control_path)
                finally:
                    lease.release()
        return recovered_ids

    def _interrupt_runs(self, db: Session, job_id: str, reason: str) -> None:
        for run in db.query(StageRun).filter_by(job_id=job_id, status='running').all():
            run.status = 'interrupted'
            run.error_message = reason
            run.finished_at = utcnow()

    def _apply_control(self, db: Session, job: ProductionJob, action: str, notes: str) -> None:
        if job.status in (JobStatus.COMPLETED.value, JobStatus.CANCELLED.value):
            return
        if action == 'resume':
            job.status = JobStatus.PENDING.value
            job.last_error = None
            event = 'job_resumed'
        elif action == 'pause':
            job.status = JobStatus.PAUSED.value
            event = 'job_paused'
        elif action == 'stop':
            job.status = JobStatus.STOPPED.value
            job.last_error = notes or 'Stopped by user.'
            event = 'job_stopped'
        else:
            raise ValueError(f'Unknown control: {action}')
        self._audit(db, event, f"Job {action} at stage '{job.current_stage}'. {notes}".strip(),
                    job_id=job.id, actor='human')

    def _request_control(self, db: Session, job_id: str, action: str, notes: str) -> ProductionJob:
        run_path, guard_path, control_path = job_paths(db, job_id)
        with state_guard(guard_path):
            job = db.get(ProductionJob, job_id, populate_existing=True)
            if not job:
                raise ValueError(f'Job not found: {job_id}')
            if job.status in (JobStatus.COMPLETED.value, JobStatus.CANCELLED.value):
                raise ValueError(f"Cannot {action} job in status '{job.status}'.")
            lease = FileLease(run_path)
            if not lease.acquire():
                # Only the owner writes workflow state while a stage is active.
                if action == 'resume':
                    clear_control(control_path)
                else:
                    write_control(control_path, action)
                return job
            try:
                if action == 'resume' and job.status not in (
                    JobStatus.PAUSED.value, JobStatus.STOPPED.value, JobStatus.FAILED.value,
                ):
                    raise ValueError(f"Cannot resume job in status '{job.status}'.")
                self._apply_control(db, job, action, notes)
                db.commit()
                clear_control(control_path)
                return job
            finally:
                lease.release()

    def pause_job(self, db: Session, job_id: str, notes: str = "") -> ProductionJob:
        return self._request_control(db, job_id, 'pause', notes)

    def resume_job(self, db: Session, job_id: str, notes: str = "") -> ProductionJob:
        return self._request_control(db, job_id, 'resume', notes)

    def stop_job(self, db: Session, job_id: str, notes: str = "") -> ProductionJob:
        return self._request_control(db, job_id, 'stop', notes)

    def advance_until_gate(
        self,
        db: Session,
        job_id: str,
        max_steps: int = 8,
        should_pause: Callable[[], bool] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> ProductionJob:
        """Own a job across stage execution and apply controls at a safe checkpoint."""
        run_path, guard_path, control_path = job_paths(db, job_id)
        lease = FileLease(run_path)
        with state_guard(guard_path):
            if not lease.acquire():
                job = db.get(ProductionJob, job_id, populate_existing=True)
                if not job:
                    raise ValueError(f'Job not found: {job_id}')
                return job
        interrupted = None
        def reason() -> str | None:
            with state_guard(guard_path):
                control = read_control(control_path)
            return (control or ('worker_stop' if should_stop and should_stop() else None)
                    or ('worker_pause' if should_pause and should_pause() else None))
        try:
            with cancellation_scope(reason):
                try:
                    self._advance_owned(db, job_id, max_steps)
                except WorkInterrupted as exc:
                    interrupted = exc.reason
                    db.rollback()
                except BaseException:
                    db.rollback()
                    raise
        finally:
            with state_guard(guard_path):
                try:
                    job = db.get(ProductionJob, job_id, populate_existing=True)
                    action = read_control(control_path)
                    if job and interrupted:
                        self._interrupt_runs(db, job_id, interrupted)
                        if job.status == JobStatus.RUNNING.value:
                            job.status = JobStatus.PENDING.value
                        self._audit(db, 'stage_interrupted', f'Work interrupted: {interrupted}', job_id=job_id)
                    if job and action in ('pause', 'stop'):
                        self._apply_control(db, job, action, 'Requested during processing')
                    db.commit()
                    if action:
                        clear_control(control_path)
                finally:
                    lease.release()
        return db.get(ProductionJob, job_id, populate_existing=True)  # type: ignore[return-value]

    def _advance_owned(self, db: Session, job_id: str, max_steps: int) -> ProductionJob:
        """Advance a job through automated stages until a human gate, drop-in pause, completion, failure, or worker pause/stop."""
        for _ in range(max_steps):
            check_cancelled()
            job = db.get(ProductionJob, job_id)
            if not job:
                raise ValueError(f"Job not found: {job_id}")
            if job.status in (
                JobStatus.AWAITING_APPROVAL.value,
                JobStatus.AWAITING_DROPIN.value,
                JobStatus.AWAITING_SOUND.value,
                JobStatus.PAUSED.value,
                JobStatus.STOPPED.value,
                JobStatus.COMPLETED.value,
                JobStatus.FAILED.value,
                JobStatus.CANCELLED.value,
            ):
                return job

            stage = job.current_stage
            if stage == WorkflowStage.RESEARCH.value:
                self._run_research_stage(db, job)
            elif stage == WorkflowStage.SOURCE_APPROVAL.value:
                job.status = JobStatus.AWAITING_APPROVAL.value
                db.commit()
                return job
            elif stage == WorkflowStage.MOTION_PLANNING.value:
                self._run_motion_planning_stage(db, job)
            elif stage == WorkflowStage.VIDEO_GENERATION.value:
                self._run_video_generation_stage(db, job)
            elif stage == WorkflowStage.QUALITY_INSPECTION.value:
                self._run_quality_inspection_stage(db, job)
            elif stage == WorkflowStage.HUMAN_APPROVAL.value:
                job.status = JobStatus.AWAITING_APPROVAL.value
                db.commit()
                return job
            elif stage == WorkflowStage.EXPORT.value:
                self._run_export_stage(db, job)
            else:
                job.status = JobStatus.FAILED.value
                job.last_error = f"Unknown workflow stage: {stage}"
                db.commit()
                return job

        return db.get(ProductionJob, job_id)  # type: ignore[return-value]

    def _run_research_stage(self, db: Session, job: ProductionJob) -> None:
        run, t0 = self._start_stage_run(
            db, job, WorkflowStage.RESEARCH.value, "photography_researcher",
            {"category": job.category, "preset_source_asset_id": job.source_asset_id},
        )
        try:
            job.status = JobStatus.RUNNING.value
            db.commit()

            if job.source_asset_id:
                asset = db.get(SourceAsset, job.source_asset_id)
                if not asset:
                    raise RuntimeError(f"Assigned source asset not found: {job.source_asset_id}")
                out = {"mode": "assigned_source", "selected_asset_id": asset.id, "origin": asset.origin}
                self._finish_stage_run(db, run, t0, "succeeded", out)
            else:
                res = self.research_agent.run(db, category=job.category)
                if not res.selected_asset_id:
                    raise RuntimeError(
                        f"No eligible real nature photos found for category '{job.category}'. "
                        f"Place images in {self.settings.photos_inbox_dir} or configure Pexels/Unsplash keys."
                    )
                job.source_asset_id = res.selected_asset_id
                asset = db.get(SourceAsset, res.selected_asset_id)
                self._finish_stage_run(db, run, t0, "succeeded", res.model_dump())

            # Project jobs use their own exact-photo decision; legacy jobs retain library-level behavior.
            project_decision = None
            if asset and job.project_id:
                project_decision = db.query(ApprovalDecision).filter_by(
                    job_id=job.id, gate=WorkflowStage.SOURCE_APPROVAL.value
                ).order_by(ApprovalDecision.decided_at.desc(), ApprovalDecision.id.desc()).first()
            already_approved = (
                bool(project_decision and project_decision.source_asset_id == asset.id
                     and project_decision.decision == ApprovalDecisionType.APPROVED.value)
                if job.project_id else bool(asset and asset.approval_status == "approved")
            )
            # Hard human gate: Source Approval.
            if asset and already_approved:
                self._audit(
                    db, "source_gate_preapproved",
                    f"Source asset '{asset.title}' was already approved; advancing to motion_planning.",
                    job_id=job.id,
                )
                job.current_stage = WorkflowStage.MOTION_PLANNING.value
                job.status = JobStatus.PENDING.value
            else:
                job.current_stage = WorkflowStage.SOURCE_APPROVAL.value
                job.status = JobStatus.AWAITING_APPROVAL.value
                self._audit(
                    db, "awaiting_source_approval",
                    f"Job paused at Source Approval gate for asset '{asset.title if asset else ''}'.",
                    job_id=job.id,
                )
            job.last_error = None
            db.commit()
        except WorkInterrupted:
            raise
        except Exception as exc:
            db.rollback()
            self._finish_stage_run(db, run, t0, "failed", error_message=str(exc))
            job.status = JobStatus.FAILED.value
            job.last_error = str(exc)
            self._audit(db, "stage_failed", f"Research stage failed: {exc}", job_id=job.id)
            db.commit()

    def record_source_approval(
        self,
        db: Session,
        job_id: str,
        decision: ApprovalDecisionType,
        notes: str = "",
        reviewer: str = "human",
        auto_advance: bool = True,
    ) -> ProductionJob:
        with self._gate_lock(db, job_id):
            job = self._record_source_approval(db, job_id, decision, notes, reviewer, False)
        if auto_advance and job.status == JobStatus.PENDING.value:
            return self.advance_until_gate(db, job_id)
        return job

    def _record_source_approval(
        self, db: Session, job_id: str, decision: ApprovalDecisionType,
        notes: str, reviewer: str, auto_advance: bool,
    ) -> ProductionJob:
        job = db.get(ProductionJob, job_id)
        if not job:
            raise ValueError(f"Job not found: {job_id}")
        if job.current_stage != WorkflowStage.SOURCE_APPROVAL.value or job.status != JobStatus.AWAITING_APPROVAL.value:
            raise ValueError(f"Job is at stage '{job.current_stage}', not '{WorkflowStage.SOURCE_APPROVAL.value}'.")
        asset = db.get(SourceAsset, job.source_asset_id) if job.source_asset_id else None
        if not asset:
            raise ValueError("Job has no source asset assigned.")
        if decision == ApprovalDecisionType.APPROVED:
            if storage_sha256(self.storage, asset.storage_key) != asset.sha256:
                raise ValueError("Source photograph checksum changed. Review the source again.")

        db.add(ApprovalDecision(
            job_id=job.id,
            source_asset_id=asset.id,
            gate=WorkflowStage.SOURCE_APPROVAL.value,
            decision=decision.value,
            reviewer=reviewer,
            notes=notes,
        ))
        self._audit(
            db, "source_approval_decision",
            f"Source approval '{decision.value}' by {reviewer}.",
            job_id=job.id, actor=reviewer, payload={"asset_id": asset.id, "notes": notes},
        )

        if decision == ApprovalDecisionType.APPROVED:
            if not job.project_id:
                asset.approval_status = "approved"
                asset.approval_notes = notes
                asset.approved_at = utcnow()
            job.current_stage = WorkflowStage.MOTION_PLANNING.value
            job.status = JobStatus.PENDING.value
            db.commit()
            return self.advance_until_gate(db, job.id) if auto_advance else job

        if not job.project_id:
            asset.approval_status = "rejected"
            asset.approval_notes = notes
        job.status = JobStatus.CANCELLED.value
        job.last_error = f"Source rejected: {notes}" if notes else "Source rejected by human."
        self._finish_project(db, job, "cancelled")
        db.commit()
        return job

    def _run_motion_planning_stage(self, db: Session, job: ProductionJob) -> None:
        asset = db.get(SourceAsset, job.source_asset_id) if job.source_asset_id else None
        selected_for_project = bool(
            job.project_id and asset and db.query(ProjectPhotoSelection).filter_by(
                project_id=job.project_id, source_asset_id=asset.id
            ).first()
        )
        permitted_project_photo = bool(
            selected_for_project and asset and asset.usage_permitted
            and not asset.is_ai_generated and not asset.is_synthetic_test_fixture
        )
        if not asset or (job.project_id and not permitted_project_photo) or (
            not job.project_id and asset.approval_status != "approved"
        ):
            job.current_stage = WorkflowStage.SOURCE_APPROVAL.value
            job.status = JobStatus.AWAITING_APPROVAL.value
            db.commit()
            return

        run, t0 = self._start_stage_run(
            db, job, WorkflowStage.MOTION_PLANNING.value, "video_production_specialist",
            {"source_asset_id": asset.id, "duration_sec": job.target_duration_sec},
        )
        try:
            job.status = JobStatus.RUNNING.value
            db.commit()
            cropped_key = asset.cropped_storage_key or asset.storage_key
            with tempfile.TemporaryDirectory() as tmp:
                local_img = self.storage.get_to_path(cropped_key, Path(tmp) / "source_9x16.jpg")
                plan = self.motion_director.run(
                    asset, local_img, duration_sec=job.target_duration_sec,
                    use_vision=job.video_provider != 'google_flow',
                )

            version = db.query(MotionPlanRecord).filter_by(job_id=job.id).count() + 1
            rec = MotionPlanRecord(
                job_id=job.id,
                version=version,
                planner_backend=plan.planner_backend,
                plan_json=plan.model_dump(),
                prompt_text=plan.prompt_text,
                negative_prompt_text=plan.negative_prompt_text,
                duration_sec=plan.duration_sec,
            )
            db.add(rec)
            db.flush()

            # Match natural field-recorded ambient audio if not already assigned
            if not job.ambient_audio_id:
                audio = match_ambient_audio(db, job.category, extra_tags=plan.ambient_audio_tags)
                if audio:
                    job.ambient_audio_id = audio.id

            self._finish_stage_run(db, run, t0, "succeeded", plan.model_dump())
            job.current_stage = WorkflowStage.VIDEO_GENERATION.value
            job.status = JobStatus.PENDING.value
            job.last_error = None
            db.commit()
        except WorkInterrupted:
            raise
        except Exception as exc:
            db.rollback()
            self._finish_stage_run(db, run, t0, "failed", error_message=str(exc))
            job.status = JobStatus.FAILED.value
            job.last_error = str(exc)
            db.commit()

    def _run_video_generation_stage(self, db: Session, job: ProductionJob) -> None:
        asset = db.get(SourceAsset, job.source_asset_id) if job.source_asset_id else None
        plan_rec = (
            db.query(MotionPlanRecord)
            .filter_by(job_id=job.id)
            .order_by(MotionPlanRecord.version.desc())
            .first()
        )
        if not asset or not plan_rec:
            job.status = JobStatus.FAILED.value
            job.last_error = "Missing approved source asset or motion plan."
            db.commit()
            return

        plan = MotionPlan.model_validate(plan_rec.plan_json)
        run, t0 = self._start_stage_run(
            db, job, WorkflowStage.VIDEO_GENERATION.value, "video_production_specialist",
            {"provider": job.video_provider, "dry_run": job.dry_run, "motion_plan_id": plan_rec.id},
        )
        try:
            job.status = JobStatus.RUNNING.value
            db.commit()
            audio = None
            if job.ambient_audio_id:
                from app.db.models import AmbientAudioAsset
                audio = db.get(AmbientAudioAsset, job.ambient_audio_id)

            vg, out = self.video_production.run(
                db=db,
                job=job,
                motion_plan=plan,
                motion_plan_record=plan_rec,
                cropped_source_key=asset.cropped_storage_key or asset.storage_key,
                ambient_audio=audio,
            )

            if out.status == "awaiting_dropin":
                self._finish_stage_run(db, run, t0, "awaiting_human", out.model_dump())
                job.status = JobStatus.AWAITING_DROPIN.value
                self._audit(db, "awaiting_dropin", out.notes, job_id=job.id)
                db.commit()
                return

            if out.status == "failed":
                self._finish_stage_run(db, run, t0, "failed", out.model_dump(), error_message=out.notes)
                job.status = JobStatus.FAILED.value
                job.last_error = out.notes
                db.commit()
                return

            job.final_video_storage_key = vg.normalized_storage_key
            job.thumbnail_storage_key = vg.thumbnail_storage_key
            job.current_stage = WorkflowStage.QUALITY_INSPECTION.value
            job.status = JobStatus.PENDING.value
            job.last_error = None
            self._finish_stage_run(db, run, t0, "succeeded", out.model_dump())
            db.commit()
        except WorkInterrupted:
            raise
        except Exception as exc:
            db.rollback()
            self._finish_stage_run(db, run, t0, "failed", error_message=str(exc))
            job.status = JobStatus.FAILED.value
            job.last_error = str(exc)
            db.commit()

    def _run_quality_inspection_stage(self, db: Session, job: ProductionJob) -> None:
        asset = db.get(SourceAsset, job.source_asset_id) if job.source_asset_id else None
        vg = (
            db.query(VideoGeneration)
            .filter_by(job_id=job.id, status="completed")
            .order_by(VideoGeneration.created_at.desc())
            .first()
        )
        if not asset or not vg:
            job.status = JobStatus.FAILED.value
            job.last_error = "Missing source asset or completed video generation for QA."
            db.commit()
            return

        run, t0 = self._start_stage_run(
            db, job, WorkflowStage.QUALITY_INSPECTION.value, "quality_inspection_service",
            {"video_generation_id": vg.id},
        )
        try:
            job.status = JobStatus.RUNNING.value
            db.commit()
            digest = storage_sha256(self.storage, vg.normalized_storage_key)
            if vg.sha256 and vg.sha256 != digest:
                raise ValueError("Video changed since generation. Create a new video version.")
            report = self.quality_inspector.run(
                vg, asset.cropped_storage_key or asset.storage_key,
                use_vision=job.video_provider != 'google_flow',
            )
            if storage_sha256(self.storage, vg.normalized_storage_key) != digest:
                raise ValueError("Video changed during quality inspection.")
            vg.sha256 = digest

            qi = QualityInspection(
                job_id=job.id,
                video_generation_id=vg.id,
                video_sha256=digest,
                inspector_backend=report.inspector_backend,
                passed=report.passed,
                overall_score=report.overall_score,
                recommended_action=report.recommended_action.value,
                report_json=report.model_dump(),
            )
            db.add(qi)
            db.flush()
            self._finish_stage_run(db, run, t0, "succeeded", report.model_dump(), commit=False)

            # Project Flow videos hand off to sound work; the final approval gate belongs after that stage.
            if job.project_id:
                if report.passed:
                    job.current_stage = WorkflowStage.SOUND_RESEARCH.value
                    job.status = JobStatus.AWAITING_SOUND.value
                    job.last_error = None
                    self._audit(
                        db, "video_ready_for_sound",
                        "Video passed motion and integrity inspection; waiting for sound work.",
                        job_id=job.id,
                        payload={"video_generation_id": vg.id, "quality_score": report.overall_score},
                    )
                else:
                    job.status = JobStatus.FAILED.value
                    job.last_error = report.summary
                    self._audit(
                        db, "project_video_rejected_by_quality",
                        "Video failed motion or visual integrity inspection.",
                        job_id=job.id,
                        payload={"video_generation_id": vg.id, "quality_score": report.overall_score,
                                 "report": report.model_dump()},
                    )
                db.commit()
                return

            # Bounded automatic retry if QA recommends retry AND provider is automated (not manual / google_flow drop-in)
            gen_attempts = (job.attempt_counts or {}).get(WorkflowStage.VIDEO_GENERATION.value, 0)
            if (
                not report.passed
                and report.recommended_action == RecommendedAction.RETRY_GENERATION
                and job.video_provider not in ("manual", "google_flow")
                and gen_attempts < job.max_retries + 1
            ):
                self._audit(
                    db, "qa_auto_retry",
                    f"QA failed ({report.overall_score}); retrying video_generation (attempt {gen_attempts + 1}).",
                    job_id=job.id, payload={"summary": report.summary},
                )
                job.current_stage = WorkflowStage.VIDEO_GENERATION.value
                job.status = JobStatus.PENDING.value
                db.commit()
                return

            # Hard human gate: Human Approval always required before export
            job.current_stage = WorkflowStage.HUMAN_APPROVAL.value
            job.status = JobStatus.AWAITING_APPROVAL.value
            job.last_error = None if report.passed else report.summary
            self._audit(
                db, "awaiting_human_approval",
                f"QA finished (passed={report.passed}, score={report.overall_score}). Awaiting human approval.",
                job_id=job.id, payload={"qa_passed": report.passed, "qa_score": report.overall_score},
            )
            db.commit()
        except WorkInterrupted:
            raise
        except Exception as exc:
            db.rollback()
            self._finish_stage_run(db, run, t0, "failed", error_message=str(exc))
            job.status = JobStatus.FAILED.value
            job.last_error = str(exc)
            db.commit()

    def record_human_approval(
        self,
        db: Session,
        job_id: str,
        decision: ApprovalDecisionType,
        notes: str = "",
        reviewer: str = "human",
        auto_advance: bool = True,
    ) -> ProductionJob:
        with self._gate_lock(db, job_id):
            job = self._record_human_approval(db, job_id, decision, notes, reviewer)
        if auto_advance and job.status == JobStatus.PENDING.value:
            return self.advance_until_gate(db, job_id)
        return job

    def _record_human_approval(
        self, db: Session, job_id: str, decision: ApprovalDecisionType,
        notes: str, reviewer: str,
    ) -> ProductionJob:
        job = db.get(ProductionJob, job_id)
        if not job:
            raise ValueError(f"Job not found: {job_id}")
        if job.current_stage != WorkflowStage.HUMAN_APPROVAL.value or job.status != JobStatus.AWAITING_APPROVAL.value:
            raise ValueError(f"Job is at stage '{job.current_stage}', not '{WorkflowStage.HUMAN_APPROVAL.value}'.")

        review = {}
        if decision == ApprovalDecisionType.APPROVED:
            vg, qa = self._current_review(db, job.id)
            digest = reviewed_video_hash(self.storage, job, vg, qa)
            review = {'video_generation_id': vg.id, 'quality_inspection_id': qa.id, 'video_sha256': digest}

        db.add(ApprovalDecision(
            job_id=job.id,
            gate=WorkflowStage.HUMAN_APPROVAL.value,
            decision=decision.value,
            reviewer=reviewer,
            notes=notes,
            video_generation_id=review.get('video_generation_id'),
            quality_inspection_id=review.get('quality_inspection_id'),
            video_sha256=review.get('video_sha256'),
        ))
        self._audit(
            db, "human_approval_decision",
            f"Final human approval '{decision.value}' by {reviewer}.",
            job_id=job.id, actor=reviewer, payload={'notes': notes, 'decision': decision.value, **review},
        )

        if decision == ApprovalDecisionType.APPROVED:
            job.current_stage = WorkflowStage.EXPORT.value
            job.status = JobStatus.PENDING.value
            db.commit()
            return job

        if decision == ApprovalDecisionType.REQUEST_RETRY:
            job.current_stage = WorkflowStage.VIDEO_GENERATION.value
            job.status = JobStatus.PENDING.value
            job.last_error = None
            db.commit()
            return job

        job.status = JobStatus.CANCELLED.value
        job.last_error = f"Rejected at final approval: {notes}" if notes else "Rejected by human."
        db.commit()
        return job

    def _current_review(self, db: Session, job_id: str):
        vg = db.query(VideoGeneration).filter_by(job_id=job_id).order_by(
            VideoGeneration.created_at.desc(), VideoGeneration.id.desc()).first()
        if not vg or vg.status != 'completed':
            return None, None
        qa = db.query(QualityInspection).filter_by(job_id=job_id, video_generation_id=vg.id).order_by(
            QualityInspection.created_at.desc(), QualityInspection.id.desc()).first()
        return vg, qa

    def _run_export_stage(self, db: Session, job: ProductionJob, allow_duplicate: bool = False) -> None:
        current, inspection = self._current_review(db, job.id)
        approval = db.query(ApprovalDecision).filter_by(
            job_id=job.id, gate=WorkflowStage.HUMAN_APPROVAL.value
        ).order_by(ApprovalDecision.decided_at.desc(), ApprovalDecision.id.desc()).first()
        try:
            digest = reviewed_video_hash(self.storage, job, current, inspection)
            if (not approval or approval.decision != ApprovalDecisionType.APPROVED.value
                    or approval.video_generation_id != current.id
                    or approval.quality_inspection_id != inspection.id
                    or approval.video_sha256 != digest):
                raise ValueError("The current video requires a fresh human approval.")
        except (ValueError, OSError) as exc:
            job.current_stage = WorkflowStage.HUMAN_APPROVAL.value
            job.status = JobStatus.AWAITING_APPROVAL.value
            job.last_error = str(exc)
            db.commit()
            return

        asset = db.get(SourceAsset, job.source_asset_id) if job.source_asset_id else None
        if not asset:
            job.status = JobStatus.FAILED.value
            job.last_error = "Source asset is missing."
            db.commit()
            return

        run, t0 = self._start_stage_run(
            db, job, WorkflowStage.EXPORT.value, self.name,
            {"video_generation_id": current.id, "auto_publish_enabled": False},
        )
        key = hashlib.sha256(f"{job.id}:{current.id}:{digest}".encode()).hexdigest()
        try:
            existing = db.query(ExportBundle).filter_by(idempotency_key=key).first()
            if existing and not allow_duplicate:
                if existing.integrity_status != "verified":
                    raise ValueError("Existing export failed integrity checks. Request a replacement explicitly.")
                verify_bundle(existing, self.storage)
                job.export_bundle_id = existing.id
                job.status = JobStatus.COMPLETED.value
                job.last_error = None
                self._finish_project(db, job, "completed")
                self._finish_stage_run(db, run, t0, "succeeded", {
                    "export_bundle_id": existing.id, "reused": True,
                }, commit=False)
                db.commit()
                return

            from sqlalchemy import func
            version = (db.query(func.max(ExportBundle.version)).filter_by(job_id=job.id).scalar() or 0) + 1
            with publication_scope(db, self.settings, self.storage, job.id, version) as publication:
                bundle = build_export_bundle(
                    db=db, job=job, source_asset=asset, vg=current, qa=inspection,
                    settings=self.settings, studio_cfg=self.studio_cfg, storage=self.storage,
                    publication=publication, approval=approval, idempotency_key=None if allow_duplicate else key,
                )
                job.export_bundle_id = bundle.id
                job.status = JobStatus.COMPLETED.value
                job.last_error = None
                self._finish_project(db, job, "completed")
                self._finish_stage_run(db, run, t0, "succeeded", {
                    "export_bundle_id": bundle.id, "version": bundle.version,
                    "zip_storage_key": bundle.zip_storage_key, "local_export_dir": bundle.local_export_dir,
                    "auto_published": False,
                }, commit=False)
                self._audit(db, "export_completed",
                            f"Export bundle v{bundle.version} created (manual publishing only).",
                            job_id=job.id, payload={"export_bundle_id": bundle.id})
                db.commit()
        except WorkInterrupted:
            db.rollback()
            raise
        except Exception as exc:
            db.rollback()
            self._finish_stage_run(db, run, t0, "failed", error_message=str(exc), commit=False)
            job.status = JobStatus.FAILED.value
            job.last_error = f"Export failed: {exc}"
            db.commit()

    def request_additional_export(self, db: Session, job_id: str) -> ProductionJob:
        """Explicitly request another package for the currently approved video."""
        with self._gate_lock(db, job_id):
            job = db.get(ProductionJob, job_id)
            if not job or job.status != JobStatus.COMPLETED.value:
                raise ValueError("Only completed jobs can request an additional export.")
            job.current_stage = WorkflowStage.EXPORT.value
            self._audit(db, "additional_export_requested", "Human requested an additional export.",
                        job_id=job.id, actor="human")
            self._run_export_stage(db, job, allow_duplicate=True)
            return job

    def retry_job(
        self,
        db: Session,
        job_id: str,
        from_stage: str | None = None,
        video_provider: str | None = None,
        notes: str = "",
        auto_advance: bool = True,
    ) -> ProductionJob:
        run_path, guard_path, control_path = job_paths(db, job_id)
        with state_guard(guard_path):
            lease = FileLease(run_path)
            if not lease.acquire():
                raise ValueError('Cannot retry a job while it is being processed.')
            try:
                job = db.get(ProductionJob, job_id, populate_existing=True)
                if not job:
                    raise ValueError(f"Job not found: {job_id}")
                if from_stage and from_stage not in {s.value for s in WorkflowStage}:
                    raise ValueError(f"Invalid stage: {from_stage}")
                if video_provider:
                    job.video_provider = video_provider
                if not from_stage and job.current_stage in (
                    WorkflowStage.HUMAN_APPROVAL.value, WorkflowStage.EXPORT.value,
                ):
                    video, qa = self._current_review(db, job.id)
                    if video and qa and (not video.sha256 or not qa.video_sha256):
                        # Legacy reviews are retained, but must be rerun before a new approval.
                        from_stage = WorkflowStage.QUALITY_INSPECTION.value
                if from_stage:
                    job.current_stage = from_stage
                job.status = JobStatus.PENDING.value
                job.last_error = None
                self._audit(db, 'job_retry_requested',
                            f"Manual retry from stage '{job.current_stage}'. {notes}".strip(),
                            job_id=job.id, actor='human')
                clear_control(control_path)
                db.commit()
            finally:
                lease.release()
        return self.advance_until_gate(db, job.id) if auto_advance else job
