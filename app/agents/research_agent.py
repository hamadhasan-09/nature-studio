"""Agent 1: Research Agent — discovers real nature photos, checks permissions, records metadata."""
from __future__ import annotations

import tempfile
from pathlib import Path

from sqlalchemy.orm import Session

from app.config import Settings, StudioYamlConfig
from app.db.models import SourceAsset
from app.media.image_ops import inspect_image, prepare_vertical_source_image
from app.providers.stock.base import RawPhotoCandidate, StockPhotoProvider
from app.providers.stock.local_folder import LocalFolderPhotoProvider
from app.providers.stock.pexels import PexelsPhotoProvider
from app.providers.stock.unsplash import UnsplashPhotoProvider
from app.schemas.agents import ResearchAgentOutput
from app.storage.base import ObjectStorage


def _dhash_distance(h1: str | None, h2: str | None) -> int:
    if not h1 or not h2 or len(h1) != len(h2):
        return 64
    return (int(h1, 16) ^ int(h2, 16)).bit_count()


class ResearchAgent:
    """Finds suitable real nature photographs, verifies source/usage metadata, and dedups assets."""

    name = "research_agent"

    def __init__(self, settings: Settings, studio_cfg: StudioYamlConfig, storage: ObjectStorage) -> None:
        self.settings = settings
        self.studio_cfg = studio_cfg
        self.storage = storage

    def _build_providers(
        self,
        include_local: bool,
        include_pexels: bool,
        include_unsplash: bool,
        user_attested_real: bool,
    ) -> list[StockPhotoProvider]:
        providers: list[StockPhotoProvider] = []
        if include_local:
            providers.append(
                LocalFolderPhotoProvider(
                    root_dir=self.settings.resolve_path(self.settings.photos_inbox_dir),
                    allowed_extensions=self.studio_cfg.source_spec.allowed_extensions,
                    user_attested_real=user_attested_real,
                )
            )
        if include_pexels and self.settings.pexels_api_key:
            providers.append(PexelsPhotoProvider(self.settings.pexels_api_key))
        if include_unsplash and self.settings.unsplash_access_key:
            providers.append(UnsplashPhotoProvider(self.settings.unsplash_access_key))
        return providers

    def ingest_single_file(
        self,
        db: Session,
        local_path: Path,
        candidate: RawPhotoCandidate,
        allow_small_for_test: bool = False,
    ) -> tuple[SourceAsset | None, str | None]:
        """Validate, deduplicate, crop-prepare, store, and register one candidate photo."""
        try:
            info = inspect_image(local_path)
        except Exception as exc:
            return None, f"unreadable_image: {exc}"

        exif = info["exif_summary"]
        if exif.get("ai_software_marker_detected"):
            return None, "rejected_ai_software_exif_marker"

        # Exact SHA-256 deduplication
        existing = db.query(SourceAsset).filter_by(sha256=info["sha256"]).first()
        if existing:
            return existing, "duplicate_sha256"

        # Near-duplicate dHash check (hamming distance <= 4)
        for prior in db.query(SourceAsset.dhash).filter(SourceAsset.dhash.is_not(None)).all():
            if _dhash_distance(info["dhash"], prior[0]) <= 4:
                return None, "duplicate_perceptual_dhash"

        spec = self.studio_cfg.source_spec
        if not allow_small_for_test:
            if info["width"] < spec.min_width or info["height"] < spec.min_height:
                # Allow landscape photos only if crop retention is sufficient and height meets min_height
                if info["height"] < spec.min_height or info["crop_retention_ratio"] < spec.min_crop_retention:
                    return None, f"resolution_or_crop_below_min ({info['width']}x{info['height']}, retention={info['crop_retention_ratio']})"

        if not candidate.usage_permitted and not candidate.is_synthetic_test_fixture:
            return None, "usage_not_permitted"

        ext = local_path.suffix.lower() or ".jpg"
        storage_key = f"sources/original/{info['sha256'][:16]}{ext}"
        cropped_key = f"sources/cropped_9x16/{info['sha256'][:16]}.jpg"

        self.storage.put_file(local_path, storage_key, content_type=info["mime_type"])
        with tempfile.TemporaryDirectory() as tmp:
            crop_tmp = Path(tmp) / "cropped_9x16.jpg"
            prepare_vertical_source_image(
                local_path,
                crop_tmp,
                target_width=self.studio_cfg.video_spec.width,
                target_height=self.studio_cfg.video_spec.height,
            )
            self.storage.put_file(crop_tmp, cropped_key, content_type="image/jpeg")

        # Never claim AI-generated or synthetic fixture images are real photographs
        authenticity_verified = (
            False
            if (candidate.is_ai_generated or candidate.is_synthetic_test_fixture)
            else candidate.authenticity_verified
        )

        asset = SourceAsset(
            origin=candidate.origin,
            external_id=candidate.external_id,
            source_url=candidate.source_url,
            photographer=candidate.photographer,
            license_name=candidate.license_name,
            license_url=candidate.license_url,
            usage_permitted=candidate.usage_permitted,
            attribution_required=candidate.attribution_required,
            attribution_text=candidate.attribution_text,
            is_ai_generated=candidate.is_ai_generated,
            is_synthetic_test_fixture=candidate.is_synthetic_test_fixture,
            authenticity_verified=authenticity_verified,
            authenticity_notes=candidate.authenticity_notes,
            category=candidate.category,
            title=candidate.title[:256],
            description=candidate.description,
            storage_key=storage_key,
            cropped_storage_key=cropped_key,
            sha256=info["sha256"],
            dhash=info["dhash"],
            width=info["width"],
            height=info["height"],
            mime_type=info["mime_type"],
            file_size_bytes=info["file_size_bytes"],
            crop_retention_ratio=info["crop_retention_ratio"],
            exif_summary=exif,
            metadata_json=candidate.metadata,
            approval_status="pending",
        )
        db.add(asset)
        db.flush()
        return asset, None

    def run(
        self,
        db: Session,
        category: str,
        include_local: bool = True,
        include_pexels: bool = True,
        include_unsplash: bool = True,
        max_per_provider: int = 5,
        user_attested_real: bool = True,
    ) -> ResearchAgentOutput:
        cat_cfg = self.studio_cfg.get_category(category)
        if not cat_cfg:
            raise ValueError(f"Unknown category '{category}'")

        query = cat_cfg.search_queries[0] if cat_cfg.search_queries else cat_cfg.label
        providers = self._build_providers(include_local, include_pexels, include_unsplash, user_attested_real)

        found = 0
        ingested_ids: list[str] = []
        duplicates = 0
        rejected: list[dict[str, str]] = []
        queried_names: list[str] = []

        with tempfile.TemporaryDirectory() as dl_tmp:
            dl_dir = Path(dl_tmp)
            for provider in providers:
                queried_names.append(provider.name)
                try:
                    raw_candidates = provider.discover(
                        category=category,
                        query=query,
                        limit=max_per_provider,
                        download_dir=dl_dir / provider.name,
                    )
                except Exception as exc:
                    rejected.append({"provider": provider.name, "reason": f"provider_error: {exc}"})
                    continue

                found += len(raw_candidates)
                for cand in raw_candidates:
                    asset, err = self.ingest_single_file(db, cand.local_path, cand)
                    if err in ("duplicate_sha256", "duplicate_perceptual_dhash"):
                        duplicates += 1
                    elif err:
                        rejected.append({"file": cand.local_path.name, "reason": err})
                    elif asset:
                        ingested_ids.append(asset.id)

        db.commit()

        # Select newest pending or approved asset in category if caller runs via orchestrator
        selected_id: str | None = ingested_ids[0] if ingested_ids else None
        if selected_id is None:
            existing_asset = (
                db.query(SourceAsset)
                .filter(SourceAsset.category == category, SourceAsset.approval_status.in_(["pending", "approved"]))
                .order_by(SourceAsset.created_at.desc())
                .first()
            )
            if existing_asset:
                selected_id = existing_asset.id

        return ResearchAgentOutput(
            category=category,
            providers_queried=queried_names,
            candidates_found=found,
            candidates_ingested=len(ingested_ids),
            duplicates_skipped=duplicates,
            rejected_reasons=rejected,
            ingested_asset_ids=ingested_ids,
            selected_asset_id=selected_id,
        )
