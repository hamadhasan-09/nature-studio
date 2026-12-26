"""Application configuration loaded from .env and config/studio.yaml."""
from __future__ import annotations

from functools import lru_cache
import os
import sys
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
if getattr(sys, "frozen", False):
    default_home = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "NatureStudio"
    PROJECT_ROOT = Path(os.environ.get("NATURE_STUDIO_HOME", default_home)).resolve()
else:
    PROJECT_ROOT = Path(__file__).resolve().parent.parent


class CategoryConfig(BaseModel):
    id: str
    label: str
    search_queries: list[str] = Field(default_factory=list)
    movable_elements: list[str] = Field(default_factory=list)
    static_elements: list[str] = Field(default_factory=list)
    ambient_tags: list[str] = Field(default_factory=list)


class VideoSpec(BaseModel):
    width: int = 1080
    height: int = 1920
    aspect_ratio: str = "9:16"
    fps: int = 30
    min_duration_sec: float = 10.0
    max_duration_sec: float = 15.0
    default_duration_sec: float = 12.0
    container: str = "mp4"
    video_codec: str = "libx264"
    audio_codec: str = "aac"
    pixel_format: str = "yuv420p"
    audio_target_lufs: float = -20.0
    crf: int = 18


class SourceSpec(BaseModel):
    min_width: int = 720
    min_height: int = 1080
    min_crop_retention: float = 0.35
    allowed_extensions: list[str] = Field(
        default_factory=lambda: [".jpg", ".jpeg", ".png", ".webp"]
    )


class QAThresholds(BaseModel):
    max_camera_pan_px: float = 2.5
    max_zoom_scale_drift: float = 0.015
    max_rotation_deg: float = 0.6
    min_composition_similarity: float = 0.78
    max_color_drift_delta: float = 16.0
    max_exposure_drift: float = 18.0
    max_flicker_score: float = 6.5
    max_motion_spike_ratio: float = 4.5
    min_mean_motion_score: float = 0.08
    max_mean_motion_score: float = 8.5
    min_pass_score: float = 75.0


class OrchestratorConfig(BaseModel):
    max_retries_per_stage: int = 2
    retry_backoff_seconds: int = 3
    require_source_approval: bool = True
    require_human_approval: bool = True
    auto_publish_enabled: bool = False


class ScheduleConfig(BaseModel):
    timezone: str = "Asia/Karachi"
    daily_post_time: str = "22:00"
    approval_lead_minutes_min: int = 30
    approval_lead_minutes_max: int = 60
    target_platforms: list[str] = Field(
        default_factory=lambda: ["instagram_reels", "youtube_shorts", "tiktok"]
    )


class BrandConfig(BaseModel):
    name: str = "Nature Studio"
    identity: str = "Photorealistic minimalist atmospheric nature footage"
    creative_rules: list[str] = Field(default_factory=list)


class StudioYamlConfig(BaseModel):
    brand: BrandConfig = Field(default_factory=BrandConfig)
    categories: list[CategoryConfig] = Field(default_factory=list)
    video_spec: VideoSpec = Field(default_factory=VideoSpec)
    source_spec: SourceSpec = Field(default_factory=SourceSpec)
    qa_thresholds: QAThresholds = Field(default_factory=QAThresholds)
    orchestrator: OrchestratorConfig = Field(default_factory=OrchestratorConfig)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)

    def get_category(self, category_id: str) -> CategoryConfig | None:
        for cat in self.categories:
            if cat.id == category_id:
                return cat
        return None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Database (Neon PostgreSQL primary; local SQLite fallback when unset)
    database_url: str = ""

    # Object storage
    storage_backend: str = "local"
    local_storage_dir: str = "data/object_storage"
    s3_bucket: str = ""
    s3_endpoint_url: str = ""
    s3_region: str = "auto"
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_public_base_url: str = ""

    # Local media directories
    photos_inbox_dir: str = "data/photos_inbox"
    ambient_audio_dir: str = "data/ambient_audio"
    manual_clips_dir: str = "data/manual_clips"
    exports_dir: str = "data/exports"

    # External APIs (all optional for local MVP)
    pexels_api_key: str = ""
    unsplash_access_key: str = ""
    tiktok_client_key: str = ""
    tiktok_client_secret: str = ""
    # Must be set only after TikTok approves discovery.cml.read for this application.
    tiktok_cml_approved: bool = False
    tiktok_oauth_redirect_uri: str = "http://127.0.0.1:8000/api/v1/publishing/oauth/tiktok/callback"
    tiktok_content_posting_enabled: bool = False
    tiktok_direct_post_audited: bool = False
    instagram_app_id: str = ""
    instagram_app_secret: str = ""
    instagram_oauth_redirect_uri: str = "http://127.0.0.1:8000/api/v1/publishing/oauth/instagram/callback"
    instagram_api_version: str = "v24.0"
    instagram_content_publishing_enabled: bool = False
    instagram_insights_enabled: bool = False
    youtube_client_id: str = ""
    youtube_client_secret: str = ""
    youtube_oauth_redirect_uri: str = "http://127.0.0.1:8000/api/v1/publishing/oauth/youtube/callback"
    youtube_analytics_enabled: bool = False
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"

    video_provider: str = "google_flow"
    allow_paid_video_apis: bool = False
    kling_access_key: str = ""
    kling_secret_key: str = ""
    kling_api_base: str = "https://api.klingai.com"
    veo_model: str = "veo-2.0-generate-001"

    studio_config_path: str = "config/studio.yaml"
    studio_api_base: str = "http://127.0.0.1:8000"
    log_level: str = "INFO"
    allow_dry_run_fixtures: bool = True

    def resolve_path(self, rel_or_abs: str) -> Path:
        p = Path(rel_or_abs)
        return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()

    @property
    def effective_database_url(self) -> str:
        raw = self.database_url.strip()
        if not raw:
            db_path = self.resolve_path("data/nature_studio.db")
            db_path.parent.mkdir(parents=True, exist_ok=True)
            return f"sqlite:///{db_path.as_posix()}"
        # Normalize postgres:// or postgresql:// URLs to SQLAlchemy psycopg v3 driver
        if raw.startswith("postgres://"):
            return "postgresql+psycopg://" + raw[len("postgres://") :]
        if raw.startswith("postgresql://") and "+psycopg" not in raw and "+asyncpg" not in raw:
            return "postgresql+psycopg://" + raw[len("postgresql://") :]
        return raw

    @property
    def is_postgres(self) -> bool:
        return self.effective_database_url.startswith("postgresql")

    def ensure_local_dirs(self) -> None:
        for attr in (
            "local_storage_dir",
            "photos_inbox_dir",
            "ambient_audio_dir",
            "manual_clips_dir",
            "exports_dir",
        ):
            self.resolve_path(getattr(self, attr)).mkdir(parents=True, exist_ok=True)

    def provider_status(self) -> dict[str, Any]:
        return {
            "database": {
                "backend": "neon_postgresql" if self.is_postgres else "sqlite_local_fallback",
                "configured_env": bool(self.database_url.strip()),
            },
            "storage": {
                "backend": self.storage_backend,
                "s3_configured": bool(
                    self.s3_bucket and self.s3_access_key_id and self.s3_secret_access_key
                ),
            },
            "stock": {
                "local_folder": True,
                "pexels": bool(self.pexels_api_key),
                "unsplash": bool(self.unsplash_access_key),
            },
            "llm": {
                "gemini": bool(self.gemini_api_key),
                "model": self.gemini_model,
            },
            "video": {
                "active_provider": self.video_provider,
                "google_flow": True,
                "manual": True,
                "paid_video_apis_enabled": False,
                "kling": False,
                "veo": False,
            },
            "sound_discovery": {
                "tiktok_cml_credentials_configured": bool(
                    self.tiktok_client_key and self.tiktok_client_secret
                ),
                "tiktok_cml_approved": self.tiktok_cml_approved,
                "instagram_audio_discovery": "manual_official_fallback",
                "youtube_sound_stats": "not_available_from_official_public_discovery",
            },
            "publishing": {
                "auto_publish_enabled": False,
                "oauth": {
                    "tiktok_configured": bool(self.tiktok_client_key and self.tiktok_client_secret),
                    "tiktok_content_posting_enabled": self.tiktok_content_posting_enabled,
                    "tiktok_direct_post_audited": self.tiktok_direct_post_audited,
                    "instagram_configured": bool(self.instagram_app_id and self.instagram_app_secret),
                    "instagram_content_publishing_enabled": self.instagram_content_publishing_enabled,
                    "instagram_insights_enabled": self.instagram_insights_enabled,
                    "youtube_configured": bool(self.youtube_client_id and self.youtube_client_secret),
                    "youtube_analytics_enabled": self.youtube_analytics_enabled,
                },
                "note": "Only a checksum-approved Agent 4 final video can be published, after explicit user confirmation.",
            },
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_local_dirs()
    return settings


@lru_cache(maxsize=1)
def get_studio_config() -> StudioYamlConfig:
    settings = get_settings()
    cfg_path = settings.resolve_path(settings.studio_config_path)
    if not cfg_path.exists() and settings.studio_config_path == "config/studio.yaml":
        cfg_path = RESOURCE_ROOT / "config" / "studio.yaml"
    if not cfg_path.exists():
        return StudioYamlConfig()
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    return StudioYamlConfig.model_validate(data)
