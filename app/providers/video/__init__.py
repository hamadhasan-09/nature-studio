"""Video provider registry (Google Flow manual-assisted default; paid APIs disabled by default)."""
from __future__ import annotations

from app.config import Settings
from app.providers.video.base import VideoProvider
from app.providers.video.manual import GoogleFlowManualProvider, ManualDropInProvider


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
        raise RuntimeError("Paid video APIs are disabled. Use 'google_flow' (manual-assisted).")
    if name == "veo":
        raise RuntimeError("Paid video APIs are disabled. Use 'google_flow' (manual-assisted).")
    raise ValueError(f"Unknown video provider: {provider_name}")
