"""FastAPI request and response schemas."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.schemas.domain import ApprovalDecisionType, VideoProviderName


class ResearchRunRequest(BaseModel):
    category: str
    include_local: bool = True
    include_pexels: bool = True
    include_unsplash: bool = True
    max_per_provider: int = Field(default=5, ge=1, le=20)
    user_attested_real_photos: bool = True


class SourceApprovalRequest(BaseModel):
    decision: ApprovalDecisionType
    notes: str = ""
    reviewer: str = "human"


class CreateJobRequest(BaseModel):
    title: str = Field(min_length=2, max_length=256)
    category: str
    source_asset_id: str | None = None
    video_provider: VideoProviderName = VideoProviderName.MANUAL
    target_duration_sec: float = Field(default=12.0, ge=10.0, le=15.0)
    dry_run: bool = False
    auto_advance: bool = True


class GateDecisionRequest(BaseModel):
    decision: ApprovalDecisionType
    notes: str = ""
    reviewer: str = "human"


class RetryJobRequest(BaseModel):
    from_stage: str | None = None
    video_provider: VideoProviderName | None = None
    notes: str = ""


class RegisterAudioRequest(BaseModel):
    title: str
    category_tags: list[str] = Field(default_factory=list)
    license_name: str = "user_owned"
    source_url: str | None = None
    is_original_recording: bool = True


class SourceAssetOut(BaseModel):
    id: str
    origin: str
    source_url: str | None
    photographer: str | None
    license_name: str
    usage_permitted: bool
    attribution_required: bool
    attribution_text: str | None
    is_ai_generated: bool
    is_synthetic_test_fixture: bool
    authenticity_verified: bool
    authenticity_notes: str | None
    category: str
    title: str
    width: int
    height: int
    crop_retention_ratio: float
    approval_status: str
    approval_notes: str | None
    storage_key: str
    preview_url: str | None = None
    cropped_preview_url: str | None = None
    created_at: datetime


class JobSummaryOut(BaseModel):
    id: str
    title: str
    category: str
    source_asset_id: str | None
    current_stage: str
    status: str
    video_provider: str
    target_duration_sec: float
    dry_run: bool
    scheduled_post_for: datetime | None
    last_error: str | None
    final_video_url: str | None = None
    thumbnail_url: str | None = None
    export_bundle_id: str | None = None
    latest_qa_passed: bool | None = None
    latest_qa_score: float | None = None
    created_at: datetime
    updated_at: datetime


class DashboardStatsOut(BaseModel):
    total_sources: int
    pending_source_approvals: int
    approved_sources: int
    total_jobs: int
    awaiting_source_approval_jobs: int
    awaiting_human_approval_jobs: int
    awaiting_dropin_jobs: int
    completed_exports: int
    failed_jobs: int
    ambient_audio_count: int
    schedule_status: dict[str, Any]
    providers: dict[str, Any]
