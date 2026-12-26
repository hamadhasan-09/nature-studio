"""Stock photo provider interface."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class RawPhotoCandidate:
    origin: str
    local_path: Path | None
    category: str
    title: str
    external_id: str | None = None
    source_url: str | None = None
    photographer: str | None = None
    license_name: str = "unknown"
    license_url: str | None = None
    usage_permitted: bool = False
    attribution_required: bool = False
    attribution_text: str | None = None
    is_ai_generated: bool = False
    is_synthetic_test_fixture: bool = False
    authenticity_verified: bool = False
    authenticity_notes: str = ""
    description: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    preview_url: str | None = None
    image_url: str | None = None
    download_location: str | None = None
    creator_url: str | None = None
    width: int = 0
    height: int = 0


class StockPhotoProvider(ABC):
    name: str

    @abstractmethod
    def discover(self, category: str, query: str, limit: int = 5, download_dir: Path | None = None) -> list[RawPhotoCandidate]:
        """Discover real nature photographs matching category/query."""
