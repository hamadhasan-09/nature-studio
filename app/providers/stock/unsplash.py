"""Unsplash stock photo API adapter (real photographs with attribution tracking)."""
from __future__ import annotations

from pathlib import Path

import httpx

from app.providers.stock.base import RawPhotoCandidate, StockPhotoProvider


class UnsplashPhotoProvider(StockPhotoProvider):
    name = "unsplash"

    def __init__(self, access_key: str) -> None:
        self.access_key = access_key
        self.base_url = "https://api.unsplash.com"

    def discover(self, category: str, query: str, limit: int = 5, download_dir: Path | None = None) -> list[RawPhotoCandidate]:
        if not self.access_key:
            return []
        headers = {"Authorization": f"Client-ID {self.access_key}"}
        params = {"query": query, "orientation": "portrait", "per_page": min(limit, 15)}

        candidates: list[RawPhotoCandidate] = []
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(f"{self.base_url}/search/photos", headers=headers, params=params)
            resp.raise_for_status()
            photos = resp.json().get("results", [])
            for item in photos[:limit]:
                photo_id = str(item.get("id"))
                urls = item.get("urls") or {}
                if not (urls.get("small") or urls.get("regular")):
                    continue
                user = item.get("user") or {}
                photographer = user.get("name") or user.get("username") or "Unknown"
                page_url = (item.get("links") or {}).get("html")
                links = item.get("links") or {}
                profile_url = (user.get("links") or {}).get("html")
                candidates.append(
                    RawPhotoCandidate(
                        origin="unsplash",
                        external_id=photo_id,
                        local_path=None,
                        category=category,
                        title=(item.get("alt_description") or item.get("description") or f"Unsplash Nature {photo_id}")[:240],
                        source_url=page_url,
                        photographer=photographer,
                        license_name="Unsplash License",
                        license_url="https://unsplash.com/license",
                        usage_permitted=True,
                        attribution_required=True,
                        attribution_text=f"Photo by {photographer} on Unsplash ({page_url}); credit profile: {profile_url or 'Unsplash photographer profile'}.",
                        is_ai_generated=False,
                        is_synthetic_test_fixture=False,
                        authenticity_verified=False,
                        authenticity_notes="Returned by Unsplash' official photo API; API photo results are not forensic authenticity verification.",
                        preview_url=urls.get("small") or urls.get("regular"),
                        image_url=urls.get("raw") or urls.get("full") or urls.get("regular"),
                        download_location=links.get("download_location"),
                        creator_url=profile_url,
                        width=int(item.get("width") or 0),
                        height=int(item.get("height") or 0),
                        metadata={"urls": {k: urls.get(k) for k in ("small", "regular", "full")},
                                  "creator_url": profile_url},
                    )
                )
        return candidates
