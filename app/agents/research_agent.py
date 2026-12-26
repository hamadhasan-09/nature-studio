"""Agent 1: Research Agent — discovers real nature photos, checks permissions, records metadata."""
from __future__ import annotations

import tempfile
from pathlib import Path
from urllib.parse import urlparse

import httpx
from sqlalchemy.orm import Session

from app.config import Settings, StudioYamlConfig
from app.agents.photo_scoring import analyze_photo
from app.db.models import PhotoRecommendation, SourceAsset
from app.media.image_ops import inspect_image, prepare_photo_thumbnail, prepare_vertical_source_image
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
            if local_path is None:
                return None, "remote_photo_must_be_selected_before_download"
            info = inspect_image(local_path)
        except Exception as exc:
            return None, f"unreadable_image: {exc}"

        exif = info["exif_summary"]
        if exif.get("ai_software_marker_detected"):
            return None, "rejected_ai_software_exif_marker"

        # Exact SHA-256 deduplication
        existing = db.query(SourceAsset).filter_by(sha256=info["sha256"]).first()
        if existing:
            metadata = existing.metadata_json or {}
            if not metadata.get("thumbnail_storage_key"):
                with tempfile.TemporaryDirectory() as tmp:
                    crop_tmp = Path(tmp) / "crop.jpg"
                    thumb_tmp = Path(tmp) / "thumbnail.jpg"
                    prepare_vertical_source_image(
                        local_path, crop_tmp,
                        target_width=self.studio_cfg.video_spec.width,
                        target_height=self.studio_cfg.video_spec.height,
                    )
                    prepare_photo_thumbnail(crop_tmp, thumb_tmp)
                    thumb_key = f"sources/thumbnails/{info['sha256'][:16]}.jpg"
                    self.storage.put_file(thumb_tmp, thumb_key, content_type="image/jpeg")
                existing.metadata_json = {**metadata, "thumbnail_storage_key": thumb_key}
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
            thumbnail_tmp = Path(tmp) / "thumbnail.jpg"
            prepare_vertical_source_image(
                local_path,
                crop_tmp,
                target_width=self.studio_cfg.video_spec.width,
                target_height=self.studio_cfg.video_spec.height,
            )
            prepare_photo_thumbnail(crop_tmp, thumbnail_tmp)
            self.storage.put_file(crop_tmp, cropped_key, content_type="image/jpeg")
            thumbnail_key = f"sources/thumbnails/{info['sha256'][:16]}.jpg"
            self.storage.put_file(thumbnail_tmp, thumbnail_key, content_type="image/jpeg")

        # Never claim AI-generated or synthetic fixture images are real photographs.
        authenticity_verified = (
            False
            if (candidate.is_ai_generated or candidate.is_synthetic_test_fixture)
            else candidate.authenticity_verified
        )

        analysis = analyze_photo(
            category=candidate.category,
            studio_cfg=self.studio_cfg,
            width=info["width"],
            height=info["height"],
            crop_retention_ratio=info["crop_retention_ratio"],
            is_ai_generated=candidate.is_ai_generated,
            is_synthetic_test_fixture=candidate.is_synthetic_test_fixture,
            authenticity_verified=authenticity_verified,
            origin=candidate.origin,
            title=candidate.title,
            description=candidate.description,
            path=local_path,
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
            metadata_json={**candidate.metadata, "thumbnail_storage_key": thumbnail_key, "photo_analysis": analysis},
            approval_status="pending",
        )
        db.add(asset)
        db.flush()
        return asset, None

    def _upsert_recommendation(
        self,
        db: Session,
        candidate: RawPhotoCandidate,
        analysis: dict,
        *,
        source_asset: SourceAsset | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> PhotoRecommendation:
        external_id = candidate.external_id or (source_asset.id if source_asset else candidate.source_url or candidate.title)
        row = db.query(PhotoRecommendation).filter_by(origin=candidate.origin, external_id=str(external_id)).first()
        if row is None:
            row = PhotoRecommendation(origin=candidate.origin, external_id=str(external_id))
            db.add(row)
        row.source_asset_id = source_asset.id if source_asset else None
        row.category = candidate.category
        row.title = candidate.title[:256]
        row.description = candidate.description or ""
        row.source_url = candidate.source_url
        row.photographer = candidate.photographer
        row.creator_url = candidate.creator_url
        row.license_name = candidate.license_name
        row.license_url = candidate.license_url
        row.usage_permitted = candidate.usage_permitted
        row.attribution_required = candidate.attribution_required
        row.attribution_text = candidate.attribution_text
        row.is_ai_generated = candidate.is_ai_generated
        row.authenticity_verified = candidate.authenticity_verified
        row.preview_url = candidate.preview_url
        row.image_url = candidate.image_url
        row.download_location = candidate.download_location
        row.width = width if width is not None else candidate.width
        row.height = height if height is not None else candidate.height
        row.analysis_json = analysis
        row.overall_score = float((analysis.get("scores") or {}).get("overall", 0.0))
        row.explanation = str(analysis.get("explanation") or "")
        db.flush()
        return row

    def recommend_photos(
        self,
        db: Session,
        category: str,
        include_local: bool = True,
        include_pexels: bool = False,
        include_unsplash: bool = False,
        max_per_provider: int = 40,
        user_attested_real: bool = True,
    ) -> list[PhotoRecommendation]:
        """Scan the configured library and official photo APIs, then return ranked photo options."""
        if not self.studio_cfg.get_category(category):
            raise ValueError(f"Unknown category '{category}'")
        providers = self._build_providers(include_local, include_pexels, include_unsplash, user_attested_real)
        if not providers:
            return []
        cat_cfg = self.studio_cfg.get_category(category)
        query = cat_cfg.search_queries[0] if cat_cfg.search_queries else cat_cfg.label

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for provider in providers:
                try:
                    candidates = provider.discover(
                        category=category,
                        query=query,
                        limit=max(1, min(max_per_provider, 250)),
                        download_dir=root / provider.name,
                    )
                except Exception:
                    # A provider outage should not hide local or other-provider results.
                    continue
                for candidate in candidates:
                    if candidate.local_path is not None:
                        asset, error = self.ingest_single_file(db, candidate.local_path, candidate)
                        if asset is None or error not in (None, "duplicate_sha256"):
                            continue
                        analysis = (asset.metadata_json or {}).get("photo_analysis") or analyze_photo(
                            category=category,
                            studio_cfg=self.studio_cfg,
                            width=asset.width,
                            height=asset.height,
                            crop_retention_ratio=asset.crop_retention_ratio,
                            is_ai_generated=asset.is_ai_generated,
                            is_synthetic_test_fixture=asset.is_synthetic_test_fixture,
                            authenticity_verified=asset.authenticity_verified,
                            origin=candidate.origin,
                            title=candidate.title,
                            description=candidate.description,
                            path=candidate.local_path,
                        )
                        if error == "duplicate_sha256":
                            asset.metadata_json = {**(asset.metadata_json or {}), "photo_analysis": analysis}
                        self._upsert_recommendation(db, candidate, analysis, source_asset=asset,
                                                    width=asset.width, height=asset.height)
                        continue

                    # Unsplash results stay remote and hotlinked while they are recommendations.
                    # Full source bytes are fetched only after a user chooses the photo.
                    if candidate.origin != "unsplash" or not candidate.preview_url:
                        continue
                    try:
                        response = httpx.get(candidate.preview_url, timeout=20.0, follow_redirects=True)
                        response.raise_for_status()
                        if len(response.content) > 8 * 1024 * 1024:
                            continue
                        analysis = analyze_photo(
                            category=category,
                            studio_cfg=self.studio_cfg,
                            width=candidate.width,
                            height=candidate.height,
                            crop_retention_ratio=(
                                min((9 / 16) / (candidate.width / candidate.height),
                                    (candidate.width / candidate.height) / (9 / 16))
                                if candidate.width and candidate.height else 0.5
                            ),
                            is_ai_generated=candidate.is_ai_generated,
                            authenticity_verified=candidate.authenticity_verified,
                            origin=candidate.origin,
                            title=candidate.title,
                            description=candidate.description,
                            image_bytes=response.content,
                        )
                    except Exception:
                        continue
                    self._upsert_recommendation(db, candidate, analysis)
        db.commit()
        return (
            db.query(PhotoRecommendation)
            .filter_by(category=category)
            .order_by(PhotoRecommendation.overall_score.desc(), PhotoRecommendation.created_at.desc())
            .all()
        )

    def materialize_recommendation(self, db: Session, recommendation_id: str) -> SourceAsset:
        """Return the selected source asset; Unsplash is downloaded only after an explicit user choice."""
        row = db.get(PhotoRecommendation, recommendation_id)
        if not row:
            raise ValueError("Photo recommendation was not found. Run discovery again.")
        if row.source_asset_id:
            asset = db.get(SourceAsset, row.source_asset_id)
            if asset:
                return asset
        if row.origin != "unsplash" or not row.image_url or not row.download_location:
            raise ValueError("This recommendation no longer has a usable photo source. Run discovery again.")
        if not self.settings.unsplash_access_key:
            raise ValueError("Configure the Unsplash access key before selecting this photo.")
        download_host = urlparse(row.download_location).hostname or ""
        image_host = urlparse(row.image_url).hostname or ""
        if download_host != "api.unsplash.com" or image_host != "images.unsplash.com":
            raise ValueError("The returned photo URLs did not match the official Unsplash hosts.")

        headers = {"Authorization": f"Client-ID {self.settings.unsplash_access_key}"}
        with httpx.Client(timeout=30.0, follow_redirects=True) as client:
            # Unsplash requires this event when a user chooses a photo for a creative use.
            event_response = client.get(row.download_location, headers=headers)
            event_response.raise_for_status()
            image_response = client.get(row.image_url)
            image_response.raise_for_status()
        if not image_response.headers.get("content-type", "").lower().startswith("image/"):
            raise ValueError("Unsplash returned a non-image response.")
        if len(image_response.content) > 50 * 1024 * 1024:
            raise ValueError("The selected photo is too large to import safely.")

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / f"unsplash_{row.external_id}.jpg"
            path.write_bytes(image_response.content)
            candidate = RawPhotoCandidate(
                origin=row.origin,
                local_path=path,
                category=row.category,
                title=row.title,
                external_id=row.external_id,
                source_url=row.source_url,
                photographer=row.photographer,
                license_name=row.license_name,
                license_url=row.license_url,
                usage_permitted=row.usage_permitted,
                attribution_required=row.attribution_required,
                attribution_text=row.attribution_text,
                authenticity_verified=row.authenticity_verified,
                description=row.description,
                creator_url=row.creator_url,
                preview_url=row.preview_url,
                image_url=row.image_url,
                download_location=row.download_location,
                width=row.width,
                height=row.height,
            )
            asset, error = self.ingest_single_file(db, path, candidate)
            if error not in (None, "duplicate_sha256") or not asset:
                raise ValueError(error or "Could not import the selected photo.")
        row.source_asset_id = asset.id
        db.commit()
        return asset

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
                    if cand.local_path is None:
                        rejected.append({"provider": provider.name, "reason": "photo selection required before import"})
                        continue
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
