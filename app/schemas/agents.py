"""Strict structured JSON contracts exchanged between agents and orchestrator."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.domain import RecommendedAction


class ResearchCandidate(BaseModel):
    origin: str
    external_id: str | None = None
    source_url: str | None = None
    photographer: str | None = None
    license_name: str
    license_url: str | None = None
    usage_permitted: bool
    attribution_required: bool = False
    attribution_text: str | None = None
    is_ai_generated: bool = False
    is_synthetic_test_fixture: bool = False
    authenticity_verified: bool = False
    authenticity_notes: str = ""
    category: str
    title: str
    description: str = ""
    width: int
    height: int
    mime_type: str = "image/jpeg"
    crop_retention_ratio: float
    sha256: str
    dhash: str | None = None
    exif_summary: dict[str, Any] = Field(default_factory=dict)
    storage_key: str
    cropped_storage_key: str | None = None


class ResearchAgentOutput(BaseModel):
    agent: str = "research_agent"
    category: str
    providers_queried: list[str]
    candidates_found: int
    candidates_ingested: int
    duplicates_skipped: int
    rejected_reasons: list[dict[str, str]] = Field(default_factory=list)
    ingested_asset_ids: list[str] = Field(default_factory=list)
    selected_asset_id: str | None = None


class MovableElementSpec(BaseModel):
    element: str
    motion_type: str = Field(
        description="Subtle natural motion e.g. gentle sway, slow drift, soft ripples, steady light rain"
    )
    intensity: Literal["very_subtle", "subtle", "gentle"] = "subtle"
    direction_hint: str = "natural ambient direction"


class CameraLockSpec(BaseModel):
    position: Literal["completely_stationary"] = "completely_stationary"
    zoom_allowed: Literal[False] = False
    pan_allowed: Literal[False] = False
    tilt_allowed: Literal[False] = False
    shake_allowed: Literal[False] = False
    transitions_allowed: Literal[False] = False
    text_or_captions_allowed: Literal[False] = False
    filters_or_color_grade_allowed: Literal[False] = False


class MotionPlan(BaseModel):
    agent: str = "motion_director"
    planner_backend: Literal["gemini_vision", "deterministic_rules"]
    category: str
    source_asset_id: str
    scene_summary: str
    lighting_and_atmosphere: str
    movable_elements: list[MovableElementSpec]
    static_locked_elements: list[str]
    camera_lock: CameraLockSpec = Field(default_factory=CameraLockSpec)
    duration_sec: float = Field(ge=10.0, le=15.0, default=12.0)
    aspect_ratio: Literal["9:16"] = "9:16"
    ambient_audio_tags: list[str] = Field(default_factory=list)
    prompt_text: str
    negative_prompt_text: str
    authenticity_preservation_notes: str


class VideoGenerationOutput(BaseModel):
    agent: str = "video_production"
    provider: str
    status: Literal["completed", "awaiting_dropin", "failed"]
    video_generation_id: str
    external_task_id: str | None = None
    raw_storage_key: str | None = None
    normalized_storage_key: str | None = None
    thumbnail_storage_key: str | None = None
    duration_sec: float | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    has_audio: bool = False
    is_synthetic_test_fixture: bool = False
    ffprobe_summary: dict[str, Any] = Field(default_factory=dict)
    notes: str = ""


class QACheckResult(BaseModel):
    name: str
    passed: bool
    severity: Literal["hard", "warning"] = "hard"
    measured: float | str | bool | None = None
    threshold: str = ""
    details: str = ""


class QualityDefect(BaseModel):
    code: str
    severity: Literal["critical", "major", "minor"]
    description: str


class QualityReport(BaseModel):
    agent: str = "quality_inspector"
    inspector_backend: str
    video_generation_id: str
    passed: bool
    overall_score: float = Field(ge=0.0, le=100.0)
    recommended_action: RecommendedAction
    checks: list[QACheckResult]
    defects: list[QualityDefect] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    vlm_review: dict[str, Any] | None = None
    is_synthetic_test_fixture: bool = False
    summary: str
