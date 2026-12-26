"""Official TikTok Commercial Music Library trending-track discovery."""
from __future__ import annotations

from datetime import date
from typing import Any

import httpx

from app.config import Settings
from app.providers.sound.base import DiscoveryBatch, SoundCandidate

CML_DOCS = "https://developers.tiktok.com/docs/en/content-posting-api-reference-get-popular-tracks"
TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
TRENDING_URL = "https://open.tiktokapis.com/v2/discovery/cml/trending_list/"
DATE_RANGES = {"1DAY", "7DAY", "30DAY", "90DAY"}


class TikTokCMLAdapter:
    """Reads TikTok CML only when the owner explicitly records approved app access."""

    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        self.settings = settings
        self.client = client

    def _post(self, url: str, **kwargs) -> httpx.Response:
        if self.client:
            return self.client.post(url, **kwargs)
        return httpx.post(url, timeout=20.0, **kwargs)

    def _get(self, url: str, **kwargs) -> httpx.Response:
        if self.client:
            return self.client.get(url, **kwargs)
        return httpx.get(url, timeout=20.0, **kwargs)

    def discover(self, country_code: str = "US", genre: str = "AMBIENT", date_range: str = "7DAY") -> DiscoveryBatch:
        filters = {"country_code": country_code.upper(), "genre": genre.upper(), "date_range": date_range.upper()}
        if not self.settings.tiktok_client_key or not self.settings.tiktok_client_secret:
            return DiscoveryBatch("TikTok", "missing_credentials", "TikTok CML credentials are not configured.",
                                  source_url=CML_DOCS, filters=filters)
        if not self.settings.tiktok_cml_approved:
            return DiscoveryBatch(
                "TikTok", "permission_required",
                "TikTok CML discovery is disabled until the app has approved discovery.cml.read and the "
                "Content Posting API product; set TIKTOK_CML_APPROVED only after approval.",
                source_url=CML_DOCS, filters=filters,
            )
        if (filters["country_code"] != "ALL" and len(filters["country_code"]) != 2) or filters["date_range"] not in DATE_RANGES:
            return DiscoveryBatch("TikTok", "invalid_filters", "Use a two-letter country code (or ALL) and a supported date range.",
                                  source_url=CML_DOCS, filters=filters)
        try:
            token_response = self._post(TOKEN_URL, data={
                "client_key": self.settings.tiktok_client_key,
                "client_secret": self.settings.tiktok_client_secret,
                "grant_type": "client_credentials",
            }, headers={"Content-Type": "application/x-www-form-urlencoded", "Cache-Control": "no-cache"})
            token_response.raise_for_status()
            token = token_response.json().get("access_token")
            if not token:
                raise ValueError("TikTok token response did not contain an access token.")
            response = self._get(TRENDING_URL, headers={"Authorization": f"Bearer {token}"}, params=filters)
            response.raise_for_status()
            payload = response.json()
            error = payload.get("error") or {}
            if error.get("code") not in (None, "ok"):
                code = error.get("code")
                status = "permission_required" if code in {"scope_not_authorized", "client_not_authorized"} else "unavailable"
                return DiscoveryBatch("TikTok", status, f"TikTok CML returned {code}.", source_url=CML_DOCS,
                                      filters={**filters, "error_code": code, "log_id": error.get("log_id")})
            candidates = []
            for item in (payload.get("data") or {}).get("list") or []:
                rank = _int(item.get("rank_position"))
                history = [{"date": row.get("date"), "rank": _int(row.get("rank_position_daily"))}
                           for row in item.get("trending_history", [])]
                clip = item.get("trending_song_clip") or item.get("full_duration_song_clip") or {}
                clip_id = str(clip.get("song_clip_id") or "") or None
                clip_preview = clip.get("preview_url") or item.get("preview_url")
                title = str(item.get("commercial_music_name") or "Untitled track")
                artist = str(item.get("artist") or "Unknown artist")
                candidates.append(SoundCandidate(
                    source_key=f"tiktok:{item.get('commercial_music_id')}:{clip_id or 'track'}",
                    source_type="tiktok_cml", platform="TikTok", sound_name=title, creator=artist,
                    preview_url=clip_preview, original_source_url=CML_DOCS,
                    platform_track_id=str(item.get("commercial_music_id") or clip_id or ""),
                    duration_sec=_float(clip.get("duration") or item.get("duration")),
                    license_name="TikTok Commercial Music Library (pre-cleared on TikTok)",
                    license_url="https://ads.tiktok.com/business/en-US/blog/audio-library-royalty-free-music",
                    usage_restrictions="Use through TikTok's permitted CML flow only; this is not a cross-platform music license.",
                    legal_platforms=["tiktok"],
                    popularity_text=f"TikTok CML rank {rank or 'unavailable'} for {filters['country_code']} ({filters['date_range']})",
                    popularity_value=float(rank) if rank is not None else None,
                    popularity_basis="rank_position" if rank is not None else "unavailable",
                    trending_rank=rank, statistics_date=date.today().isoformat(), ranking_history=history,
                    tags=[str(tag).lower().replace("_", " ") for tag in item.get("genres", [])],
                    metadata={"commercial_music_id": item.get("commercial_music_id"),
                              "song_clip_id": clip_id, "full_duration_song_clip": item.get("full_duration_song_clip"),
                              "trending_song_clip": item.get("trending_song_clip"), "thumbnail_url": item.get("thumbnail_url"),
                              "filters": filters},
                ))
            return DiscoveryBatch("TikTok", "available", f"Retrieved {len(candidates)} TikTok CML tracks.", candidates,
                                  CML_DOCS, None, filters)
        except httpx.HTTPStatusError as exc:
            code = "permission_or_api_error"
            try:
                code = str((exc.response.json().get("error") or {}).get("code") or code)
            except Exception:
                pass
            status = "permission_required" if code in {"scope_not_authorized", "client_not_authorized"} else "unavailable"
            return DiscoveryBatch("TikTok", status, f"TikTok CML request failed ({code}).", source_url=CML_DOCS,
                                  filters={**filters, "error_code": code})
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            return DiscoveryBatch("TikTok", "unavailable", f"TikTok CML discovery unavailable ({type(exc).__name__}).",
                                  source_url=CML_DOCS, filters=filters)


def _int(value: Any) -> int | None:
    try:
        return None if value in (None, "", "NULL") else int(value)
    except (TypeError, ValueError):
        return None


def _float(value: Any) -> float | None:
    try:
        return None if value in (None, "") else float(value)
    except (TypeError, ValueError):
        return None
