"""Shared records for sound discovery adapters."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class SoundCandidate:
    source_key: str
    source_type: str
    platform: str
    sound_name: str
    creator: str = "Unknown creator"
    preview_url: str | None = None
    original_source_url: str | None = None
    platform_track_id: str | None = None
    duration_sec: float | None = None
    license_name: str = "unknown"
    license_url: str | None = None
    attribution_required: bool = False
    attribution_text: str | None = None
    usage_restrictions: str = ""
    legal_platforms: list[str] = field(default_factory=list)
    popularity_text: str = "Unavailable"
    popularity_value: float | None = None
    popularity_basis: str = "unavailable"
    trending_rank: int | None = None
    statistics_date: str | None = None
    ranking_history: list[dict[str, Any]] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class DiscoveryBatch:
    platform: str
    status: str
    message: str
    candidates: list[SoundCandidate] = field(default_factory=list)
    source_url: str | None = None
    manual_discovery_url: str | None = None
    filters: dict[str, Any] = field(default_factory=dict)


def instagram_manual_discovery() -> DiscoveryBatch:
    return DiscoveryBatch(
        platform="Instagram Reels", status="manual_fallback",
        message=("No public official sound-trending discovery endpoint was found. Search audio in the Instagram "
                 "Reels creation interface; sound-use permissions depend on the account, region, and license."),
        source_url="https://www.instagram.com/reels/",
        manual_discovery_url="https://www.instagram.com/reels/",
    )


def youtube_manual_discovery() -> DiscoveryBatch:
    return DiscoveryBatch(
        platform="YouTube Shorts", status="manual_fallback",
        message=("YouTube's official Audio Library is a manual music/SFX source. Public sound-level usage "
                 "statistics are unavailable here; video views are not used as sound popularity."),
        source_url="https://support.google.com/youtube/answer/3376882",
        manual_discovery_url="https://studio.youtube.com/",
    )
