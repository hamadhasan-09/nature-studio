"""Validate production relationships and keep review history append-only."""
from __future__ import annotations

import re

from sqlalchemy import event
from sqlalchemy.orm import Session

from app.db.models import (
    ApprovalDecision, AuditEvent, ExportBundle, MotionPlanRecord, ProductionJob,
    QualityInspection, SourceAsset, StageRun, VideoGeneration,
)


def _get(session: Session, model, identifier):
    if not identifier:
        return None
    return next((item for item in session.new if isinstance(item, model) and item.id == identifier),
                None) or session.get(model, identifier)


def _require_job(session: Session, item) -> None:
    if not _get(session, ProductionJob, item.job_id):
        raise ValueError("Production record refers to a missing job.")


@event.listens_for(Session, "before_flush")
def validate_production_records(session: Session, _context, _instances) -> None:
    protected = (ProductionJob, SourceAsset, VideoGeneration, QualityInspection,
                 ApprovalDecision, ExportBundle, StageRun, MotionPlanRecord, AuditEvent)
    if any(isinstance(item, protected) for item in session.deleted):
        raise ValueError("Production records and audit history cannot be deleted.")
    for item in session.dirty:
        if isinstance(item, (ApprovalDecision, AuditEvent)) and session.is_modified(item):
            raise ValueError("Approval and audit history are append-only.")
    for job in (item for item in session.new.union(session.dirty) if isinstance(item, ProductionJob)):
        if job.export_bundle_id:
            bundle = _get(session, ExportBundle, job.export_bundle_id)
            if not bundle or bundle.job_id != job.id:
                raise ValueError("Job export refers to another job's bundle or a missing bundle.")
    for item in session.new:
        if isinstance(item, (VideoGeneration, QualityInspection, ApprovalDecision,
                             ExportBundle, StageRun, MotionPlanRecord)):
            _require_job(session, item)
        if isinstance(item, VideoGeneration) and item.motion_plan_id:
            plan = _get(session, MotionPlanRecord, item.motion_plan_id)
            if not plan or plan.job_id != item.job_id:
                raise ValueError("Video motion plan belongs to another job or is missing.")
        if isinstance(item, QualityInspection) and item.video_generation_id:
            video = _get(session, VideoGeneration, item.video_generation_id)
            if not video or video.job_id != item.job_id:
                raise ValueError("Quality inspection refers to another job's video or a missing video.")
        if isinstance(item, ApprovalDecision) and item.gate == "human_approval" and item.decision == "approved":
            video = _get(session, VideoGeneration, item.video_generation_id)
            qa = _get(session, QualityInspection, item.quality_inspection_id)
            if (not video or video.job_id != item.job_id or not qa or qa.job_id != item.job_id
                    or qa.video_generation_id != video.id or not qa.passed
                    or not item.video_sha256 or not re.fullmatch(r"[0-9a-f]{64}", item.video_sha256)
                    or qa.video_sha256 != item.video_sha256 or video.sha256 != item.video_sha256):
                raise ValueError("Final approval must reference a passing, checksum-bound review for this job.")
        if isinstance(item, ExportBundle) and item.integrity_status == "verified":
            approval = _get(session, ApprovalDecision, item.approval_id)
            if (not approval or approval.job_id != item.job_id or approval.decision != "approved"
                    or approval.video_generation_id != item.video_generation_id
                    or not item.video_sha256 or approval.video_sha256 != item.video_sha256):
                raise ValueError("Export must reference the matching approved video version.")
        if isinstance(item, AuditEvent) and item.job_id:
            _require_job(session, item)
