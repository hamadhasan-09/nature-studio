"""Local folder photo provider for user-provided real nature photographs."""
from __future__ import annotations

from pathlib import Path

from app.providers.stock.base import RawPhotoCandidate, StockPhotoProvider


class LocalFolderPhotoProvider(StockPhotoProvider):
    name = "local_folder"

    def __init__(self, root_dir: Path, allowed_extensions: list[str], user_attested_real: bool = True) -> None:
        self.root_dir = root_dir
        self.allowed_extensions = {ext.lower() for ext in allowed_extensions}
        self.user_attested_real = user_attested_real

    def discover(self, category: str, query: str, limit: int = 5, download_dir: Path | None = None) -> list[RawPhotoCandidate]:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        cat_dir = self.root_dir / category
        if cat_dir.exists():
            search_files = list(cat_dir.rglob("*")) + [p for p in self.root_dir.iterdir() if p.is_file()]
        else:
            search_files = list(self.root_dir.rglob("*"))

        results: list[RawPhotoCandidate] = []
        seen: set[Path] = set()
        for path in sorted(search_files):
            if not path.is_file() or path in seen:
                continue
            if path.suffix.lower() not in self.allowed_extensions:
                continue
            seen.add(path)
            results.append(
                RawPhotoCandidate(
                    origin="local_folder",
                    local_path=path,
                    category=category,
                    title=path.stem.replace("_", " ").replace("-", " ").strip().title() or path.name,
                    source_url=f"local://{path.relative_to(self.root_dir).as_posix()}",
                    photographer="User Library",
                    license_name="user_owned_or_licensed",
                    usage_permitted=self.user_attested_real,
                    attribution_required=False,
                    is_ai_generated=False,
                    is_synthetic_test_fixture=False,
                    authenticity_verified=self.user_attested_real,
                    authenticity_notes="Supplied via the configurable local photo folder; user attestation is not forensic verification.",
                    metadata={"local_relative_path": path.relative_to(self.root_dir).as_posix()},
                )
            )
            if len(results) >= limit:
                return results
        return results
