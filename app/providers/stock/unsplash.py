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
        target_dir = download_dir or Path("data/tmp_downloads/unsplash")
        target_dir.mkdir(parents=True, exist_ok=True)
        headers = {"Authorization": f"Client-ID {self.access_key}"}
        params = {"query": query, "orientation": "portrait", "per_page": min(limit, 15)}

        candidates: list[RawPhotoCandidate] = []
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(f"{self.base_url}/search/photos", headers=headers, params=params)
            resp.raise_for_status()
            photos = resp.json().get("results", [])
            for item in photos[:limit]:
                photo_id = str(item.get("id"))
                raw_url = (item.get("urls") or {}).get("raw")
                if not raw_url:
                    continue
                dl_url = f"{raw_url}&w=1440&q=90" if "?" in raw_url else f"{raw_url}?w=1440&q=90"
                img_path = target_dir / f"unsplash_{photo_id}.jpg"
                if not img_path.exists():
                    img_resp = client.get(dl_url)
                    img_resp.raise_for_status()
                    img_path.write_bytes(img_resp.content)
                user = item.get("user") or {}
                photographer = user.get("name") or user.get("username") or "Unknown"
                page_url = (item.get("links") or {}).get("html")
                candidates.append(
                    RawPhotoCandidate(
                        origin="unsplash",
                        external_id=photo_id,
                        local_path=img_path,
                        category=category,
                        title=(item.get("alt_description") or item.get("description") or f"Unsplash Nature {photo_id}")[:240],
                        source_url=page_url,
                        photographer=photographer,
                        license_name="Unsplash License (Free commercial use; credit photographer recommended)",
                        license_url="https://unsplash.com/license",
                        usage_permitted=True,
                        attribution_required=True,
                        attribution_text=f"Photo by {photographer} on Unsplash ({page_url})",
                        is_ai_generated=False,
                        is_synthetic_test_fixture=False,
                        authenticity_verified=False,
                        authenticity_notes=(
                            "Fetched from Unsplash API; verify during Source Approval gate "
                            "that image is a genuine photograph and note Unsplash API attribution terms."
                        ),
                    )
                )
        return candidates
