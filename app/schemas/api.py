"""FastAPI request and response schemas."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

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


class PhotoResearchRequest(BaseModel):
    category: str
    include_local: bool = True
    include_pexels: bool = False
    include_unsplash: bool = False
    max_per_provider: int = Field(default=40, ge=1, le=250)
    user_attested_real: bool = True


class CreateProjectRequest(BaseModel):
    title: str = Field(min_length=2, max_length=256)
    category: str
    video_provider: VideoProviderName = VideoProviderName.MANUAL
    target_duration_sec: float = Field(default=12.0, ge=10.0, le=15.0)
    dry_run: bool = False


class ProjectPhotoSelectRequest(BaseModel):
    recommendation_ids: list[str] = Field(default_factory=list, max_length=100)
    source_asset_ids: list[str] = Field(default_factory=list, max_length=100)


class PhotoRecommendationOut(BaseModel):
    id: str
    origin: str
    external_id: str
    source_asset_id: str | None
    category: str
    title: str
    description: str
    source_url: str | None
    photographer: str | None
    creator_url: str | None
    license_name: str
    license_url: str | None
    usage_permitted: bool
    attribution_required: bool
    attribution_text: str | None
    is_ai_generated: bool
    authenticity_verified: bool
    preview_url: str | None
    width: int
    height: int
    analysis_json: dict[str, Any]
    overall_score: float
    explanation: str
    created_at: datetime


class ProjectPhotoSelectionOut(BaseModel):
    id: str
    project_id: str
    source_asset_id: str
    title: str
    category: str
    origin: str
    source_url: str | None
    photographer: str | None
    license_name: str
    license_url: str | None
    attribution_required: bool
    attribution_text: str | None
    preview_url: str | None
    width: int
    height: int
    analysis_json: dict[str, Any]
    is_agent_2_input: bool = False
    creator_url: str | None = None
    production_job_id: str | None = None
    production_status: str | None = None
    motion_plan_status: str | None = None
    google_flow_status: str | None = None
    video_preview_url: str | None = None
    quality_passed: bool | None = None
    quality_score: float | None = None
    created_at: datetime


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


class ManualSoundInput(BaseModel):
    platform: Literal["Instagram Reels", "YouTube Shorts"]
    sound_name: str = Field(min_length=1, max_length=256)
    creator: str = Field(default="Unknown creator", max_length=256)
    source_url: str = Field(min_length=8, max_length=2048)
    preview_url: str | None = Field(default=None, max_length=2048)
    duration_sec: float | None = Field(default=None, ge=0, le=3600)
    license_name: str = Field(default="Not confirmed", max_length=128)
    license_url: str | None = Field(default=None, max_length=2048)
    attribution_required: bool = False
    attribution_text: str | None = Field(default=None, max_length=2048)
    usage_restrictions: str = "Manually entered candidate; verify license and account/region availability before use."
    legal_platforms: list[str] = Field(default_factory=list, max_length=10)


class SoundResearchRequest(BaseModel):
    country_code: str = Field(default="US", min_length=2, max_length=3)
    genre: str = Field(default="AMBIENT", max_length=64)
    date_range: str = Field(default="7DAY", pattern="^(1DAY|7DAY|30DAY|90DAY)$")
    scan_local: bool = True
    manual_sounds: list[ManualSoundInput] = Field(default_factory=list, max_length=20)


class SoundSelectionRequest(BaseModel):
    recommendation_id: str


class FinalEditRequest(BaseModel):
    sound_overrides: dict[str, str] = Field(default_factory=dict, max_length=3)
    rights_attested_platforms: list[str] = Field(default_factory=list, max_length=3)
    sound_research_run_id: str | None = None


class FinalVideoDecisionRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    reviewer: str = Field(default="human", max_length=128)
    notes: str = Field(default="", max_length=2048)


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
    analysis_json: dict[str, Any] = Field(default_factory=dict)
    approval_status: str
    approval_notes: str | None
    storage_key: str
    preview_url: str | None = None
    cropped_preview_url: str | None = None
    thumbnail_url: str | None = None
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
