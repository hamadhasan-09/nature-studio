"""Domain enums and canonical workflow stage order."""
from __future__ import annotations

from enum import StrEnum


class WorkflowStage(StrEnum):
    RESEARCH = "research"
    PHOTO_SELECTION = "photo_selection"
    SOURCE_APPROVAL = "source_approval"
    MOTION_PLANNING = "motion_planning"
    VIDEO_GENERATION = "video_generation"
    QUALITY_INSPECTION = "quality_inspection"
    SOUND_RESEARCH = "sound_research"
    HUMAN_APPROVAL = "human_approval"
    EXPORT = "export"


WORKFLOW_ORDER: list[WorkflowStage] = [
    WorkflowStage.RESEARCH,
    WorkflowStage.SOURCE_APPROVAL,
    WorkflowStage.MOTION_PLANNING,
    WorkflowStage.VIDEO_GENERATION,
    WorkflowStage.QUALITY_INSPECTION,
    WorkflowStage.SOUND_RESEARCH,
    WorkflowStage.HUMAN_APPROVAL,
    WorkflowStage.EXPORT,
]


class JobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPED = "stopped"
    AWAITING_APPROVAL = "awaiting_approval"
    AWAITING_SELECTION = "awaiting_selection"
    READY_FOR_PRODUCTION = "ready_for_production"
    AWAITING_SOUND = "awaiting_sound"
    AWAITING_DROPIN = "awaiting_dropin"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class ApprovalDecisionType(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"
    REQUEST_RETRY = "request_retry"


class SourceOrigin(StrEnum):
    LOCAL_FOLDER = "local_folder"
    PEXELS = "pexels"
    UNSPLASH = "unsplash"
    MANUAL_UPLOAD = "manual_upload"
    SYNTHETIC_FIXTURE = "synthetic_fixture"


class VideoProviderName(StrEnum):
    GOOGLE_FLOW = "google_flow"
    MANUAL = "manual"
    KLING = "kling"
    VEO = "veo"


class RecommendedAction(StrEnum):
    APPROVE_READY = "approve_ready"
    RETRY_GENERATION = "retry_generation"
    MANUAL_REVIEW = "manual_review"
