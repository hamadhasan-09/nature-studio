"""Video provider registry (Google Flow manual-assisted default; paid APIs disabled by default)."""
from __future__ import annotations

from app.config import Settings
from app.providers.video.base import VideoProvider
from app.providers.video.kling import KlingVideoProvider
from app.providers.video.manual import GoogleFlowManualProvider, ManualDropInProvider
from app.providers.video.veo import VeoVideoProvider


def build_video_provider(provider_name: str, settings: Settings) -> VideoProvider:
    name = provider_name.lower()
    if name == "google_flow":
        return GoogleFlowManualProvider(
            dropin_dir=settings.resolve_path(settings.manual_clips_dir),
            allow_dry_run_fixtures=settings.allow_dry_run_fixtures,
        )
    if name == "manual":
        return ManualDropInProvider(
            dropin_dir=settings.resolve_path(settings.manual_clips_dir),
            allow_dry_run_fixtures=settings.allow_dry_run_fixtures,
        )
    if name == "kling":
        if not settings.allow_paid_video_apis:
            raise RuntimeError(
                "Paid video APIs are disabled. Use 'google_flow' (manual-assisted) "
                "or explicitly set ALLOW_PAID_VIDEO_APIS=true."
            )
        return KlingVideoProvider(
            access_key=settings.kling_access_key,
            secret_key=settings.kling_secret_key,
            api_base=settings.kling_api_base,
        )
    if name == "veo":
        if not settings.allow_paid_video_apis:
            raise RuntimeError(
                "Paid video APIs are disabled. Use 'google_flow' (manual-assisted) "
                "or explicitly set ALLOW_PAID_VIDEO_APIS=true."
            )
        return VeoVideoProvider(
            api_key=settings.gemini_api_key,
            model=settings.veo_model,
        )
    raise ValueError(f"Unknown video provider: {provider_name}")
