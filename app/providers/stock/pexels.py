"""Pexels stock photo API adapter (real photographs with license tracking)."""
from __future__ import annotations

from pathlib import Path

import httpx

from app.providers.stock.base import RawPhotoCandidate, StockPhotoProvider


class PexelsPhotoProvider(StockPhotoProvider):
    name = "pexels"

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key
        self.base_url = "https://api.pexels.com/v1"

    def discover(self, category: str, query: str, limit: int = 5, download_dir: Path | None = None) -> list[RawPhotoCandidate]:
        if not self.api_key:
            return []
        target_dir = download_dir or Path("data/tmp_downloads/pexels")
        target_dir.mkdir(parents=True, exist_ok=True)
        headers = {"Authorization": self.api_key}
        params = {"query": query, "orientation": "portrait", "per_page": min(limit, 15)}

        candidates: list[RawPhotoCandidate] = []
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(f"{self.base_url}/search", headers=headers, params=params)
            resp.raise_for_status()
            photos = resp.json().get("photos", [])
            for item in photos[:limit]:
                photo_id = str(item.get("id"))
                src_url = (item.get("src") or {}).get("original") or (item.get("src") or {}).get("large2x")
                src = item.get("src") or {}
                if not src_url:
                    continue
                img_path = target_dir / f"pexels_{photo_id}.jpg"
                if not img_path.exists():
                    img_resp = client.get(src_url)
                    img_resp.raise_for_status()
                    img_path.write_bytes(img_resp.content)
                photographer = item.get("photographer") or "Unknown"
                candidates.append(
                    RawPhotoCandidate(
                        origin="pexels",
                        external_id=photo_id,
                        local_path=img_path,
                        category=category,
                        title=(item.get("alt") or f"Pexels Nature {photo_id}")[:240],
                        source_url=item.get("url"),
                        photographer=photographer,
                        license_name="Pexels API photo license",
                        license_url="https://www.pexels.com/license/",
                        usage_permitted=True,
                        attribution_required=True,
                        attribution_text=f"Photo by {photographer} on Pexels ({item.get('url')})",
                        is_ai_generated=False,
                        is_synthetic_test_fixture=False,
                        authenticity_verified=False,
                        authenticity_notes="Returned by Pexels' official photo API; API photo results are not forensic authenticity verification.",
                        metadata={"pexels_avg_color": item.get("avg_color"),
                                  "creator_url": item.get("photographer_url")},
                        preview_url=src.get("medium") or src.get("small"),
                        image_url=src_url,
                        creator_url=item.get("photographer_url"),
                        width=int(item.get("width") or 0),
                        height=int(item.get("height") or 0),
                    )
                )
        return candidates
