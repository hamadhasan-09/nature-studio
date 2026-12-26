"""Agent 3: sound discovery and matching for one approved Agent 2 video."""
from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.config import Settings
from app.db.base import utcnow
from app.db.models import (
    AmbientAudioAsset, AuditEvent, MotionPlanRecord, ProductionJob, QualityInspection,
    SoundRecommendation, SoundResearchRun, VideoGeneration,
)
from app.providers.sound.base import DiscoveryBatch, SoundCandidate, instagram_manual_discovery, youtube_manual_discovery
from app.providers.sound.tiktok_cml import TikTokCMLAdapter
from app.services.ambient_audio import scan_ambient_audio_folder
from app.storage.base import ObjectStorage

NATURE_TERMS = {
    "rain": ("rain", "drizzle", "storm", "shower"),
    "wind": ("wind", "breeze", "gust"),
    "forest ambience": ("forest", "woods", "woodland", "jungle", "trees", "leaves"),
    "ocean waves": ("ocean", "sea", "wave", "surf", "shore", "beach"),
    "birds": ("bird", "birds", "chirp", "songbird"),
    "water streams": ("stream", "creek", "river", "waterfall", "brook", "water"),
}
CALM_MUSIC_TERMS = ("ambient", "calm", "soft", "peaceful", "gentle", "instrumental", "piano", "chill", "classical")


class SoundResearchAgent:
    """Matches local sound files and authorized TikTok CML data to each generated clip."""

    name = "sound_research_agent"

    def __init__(self, settings: Settings, storage: ObjectStorage) -> None:
        self.settings = settings
        self.storage = storage
        self.tiktok = TikTokCMLAdapter(settings)

    def recommend(
        self,
        db: Session,
        job_id: str,
        *,
        country_code: str = "US",
        genre: str = "AMBIENT",
        date_range: str = "7DAY",
        scan_local: bool = True,
        manual_sounds: list[dict[str, Any]] | None = None,
    ) -> SoundResearchRun:
        job = db.get(ProductionJob, job_id)
        if not job:
            raise ValueError("Production job was not found.")
        if not job.project_id or not job.source_asset_id:
            raise ValueError("Sound research requires a project photo production job.")
        videos = db.query(VideoGeneration).filter_by(job_id=job.id).order_by(
            VideoGeneration.created_at.desc(), VideoGeneration.id.desc()
        ).all()
        video = next((item for item in videos if item.status == "completed" and item.normalized_storage_key), None)
        if not video:
            raise ValueError("This project photo does not have a completed Agent 2 video yet.")
        if video.source_asset_id != job.source_asset_id:
            raise ValueError("The generated video is not associated with this project's selected photo.")
        qa = db.query(QualityInspection).filter_by(job_id=job.id, video_generation_id=video.id).order_by(
            QualityInspection.created_at.desc()
        ).first()
        if not qa or not qa.passed:
            raise ValueError("Sound research can start after the selected video passes quality inspection.")

        if scan_local:
            scan_ambient_audio_folder(db, self.storage)
        local_candidates = [self._local_candidate(item) for item in db.query(AmbientAudioAsset).all()]
        tiktok_batch = self.tiktok.discover(country_code=country_code, genre=genre, date_range=date_range)
        batches = [tiktok_batch, instagram_manual_discovery(), youtube_manual_discovery()]
        manual_candidates = [_manual_candidate(item) for item in (manual_sounds or [])]
        candidates = local_candidates + tiktok_batch.candidates + manual_candidates

        plan = db.query(MotionPlanRecord).filter_by(job_id=job.id).order_by(MotionPlanRecord.version.desc()).first()
        scene_context = _scene_context(job, video, plan, qa)
        ranked = sorted(
            (_score_candidate(candidate, scene_context, video.duration_sec or job.target_duration_sec) for candidate in candidates),
            key=lambda item: (-item[1], item[0].source_key),
        )
        unique: list[tuple[SoundCandidate, float, str, dict[str, Any]]] = []
        seen = set()
        for candidate, score, reason, analysis in ranked:
            if candidate.source_key in seen:
                continue
            seen.add(candidate.source_key)
            unique.append((candidate, score, reason, analysis))
        top = unique[:3]
        run = SoundResearchRun(
            job_id=job.id, project_id=job.project_id, video_generation_id=video.id,
            status="completed" if len(top) == 3 else "insufficient_candidates",
            candidate_count=len(unique),
            discovery_context_json={
                "video_generation_id": video.id,
                "source_asset_id": job.source_asset_id,
                "video_duration_sec": video.duration_sec,
                "video_dimensions": [video.width, video.height],
                "video_qa_score": qa.overall_score,
                "scene_context": scene_context,
                "statistics_snapshot_date": date.today().isoformat(),
                "discovery_sources": [_batch_output(batch) for batch in batches],
                "agent_4_handoff": "Select one recommendation; the selected row and rights metadata are stored on this run.",
            },
        )
        db.add(run)
        db.flush()
        for rank, (candidate, score, reason, analysis) in enumerate(top, start=1):
            db.add(SoundRecommendation(
                run_id=run.id, rank=rank, source_key=candidate.source_key, source_type=candidate.source_type,
                platform=candidate.platform, sound_name=candidate.sound_name[:256], creator=(candidate.creator or "Unknown creator")[:256],
                preview_url=candidate.preview_url, local_audio_asset_id=candidate.metadata.get("local_audio_asset_id"),
                original_source_url=candidate.original_source_url, platform_track_id=candidate.platform_track_id,
                duration_sec=candidate.duration_sec, license_name=candidate.license_name,
                license_url=candidate.license_url, attribution_required=candidate.attribution_required,
                attribution_text=candidate.attribution_text, usage_restrictions=candidate.usage_restrictions,
                legal_platforms=candidate.legal_platforms, popularity_text=candidate.popularity_text,
                popularity_value=candidate.popularity_value, popularity_basis=candidate.popularity_basis,
                trending_rank=candidate.trending_rank, statistics_date=candidate.statistics_date,
                ranking_history_json=candidate.ranking_history, analysis_json={**analysis, **candidate.metadata},
                suitability_score=score, suitability_explanation=reason,
            ))
        db.add(AuditEvent(
            job_id=job.id, actor=self.name, event_type="sound_recommendations_created",
            message=f"Created {len(top)} sound recommendations for generated video {video.id}.",
            payload_json={"project_id": job.project_id, "video_generation_id": video.id,
                          "run_id": run.id, "candidate_count": len(unique), "status": run.status},
        ))
        db.commit()
        db.refresh(run)
        return run

    @staticmethod
    def select(db: Session, run_id: str, recommendation_id: str) -> SoundResearchRun:
        run = db.get(SoundResearchRun, run_id)
        recommendation = db.get(SoundRecommendation, recommendation_id)
        if not run or not recommendation or recommendation.run_id != run.id:
            raise ValueError("Select one of the three sounds from this video’s recommendation run.")
        run.selected_recommendation_id = recommendation.id
        db.add(AuditEvent(
            job_id=run.job_id, actor=SoundResearchAgent.name, event_type="sound_recommendation_selected",
            message=f"Selected sound '{recommendation.sound_name}' for Agent 4 handoff.",
            payload_json={"project_id": run.project_id, "video_generation_id": run.video_generation_id,
                          "run_id": run.id, "recommendation_id": recommendation.id,
                          "platform": recommendation.platform, "license_name": recommendation.license_name,
                          "legal_platforms": recommendation.legal_platforms},
        ))
        db.commit()
        db.refresh(run)
        return run

    def _local_candidate(self, asset: AmbientAudioAsset) -> SoundCandidate:
        signal = (asset.audio_analysis_json or {}).get("signal") or {}
        source_path = asset.source_url or ""
        quality = signal.get("quality_score")
        return SoundCandidate(
            source_key=f"local:{asset.sha256}", source_type="local", platform="Local library",
            sound_name=asset.title, creator="Your local library", preview_url=self.storage.get_url(asset.storage_key),
            original_source_url=source_path or None,
            duration_sec=asset.duration_sec, license_name="User-provided; rights not independently verified",
            license_url=None, usage_restrictions=("Confirm ownership and destination-platform rights before use. "
                                                   "A local file or possession does not establish a license."),
            legal_platforms=[], popularity_text="No public popularity statistics (local file)",
            popularity_basis="unavailable", tags=[str(tag).lower() for tag in asset.category_tags or []],
            metadata={"local_audio_asset_id": asset.id, "sha256": asset.sha256, "quality_score": quality,
                      "audio_analysis": asset.audio_analysis_json or {}, "storage_key": asset.storage_key},
        )


def _scene_context(job: ProductionJob, video: VideoGeneration, plan: MotionPlanRecord | None,
                   qa: QualityInspection) -> dict[str, Any]:
    data = plan.plan_json if plan else {}
    movable = data.get("movable_elements") or []
    elements = [str(item.get("element") or item) if isinstance(item, dict) else str(item) for item in movable]
    tags = [str(item).lower() for item in data.get("ambient_audio_tags", [])]
    scene_text = " ".join([
        job.title, job.category, str(data.get("scene_summary") or ""),
        str(data.get("lighting_and_atmosphere") or ""), " ".join(elements), " ".join(tags),
    ]).lower()
    environment = [category for category, terms in NATURE_TERMS.items() if any(term in scene_text for term in terms)]
    if not environment and any(term in scene_text for term in ("music", "piano", "ambient")):
        environment = ["ambient music"]
    return {
        "video_generation_id": video.id,
        "source_asset_id": video.source_asset_id,
        "video_status": video.status,
        "video_duration_sec": video.duration_sec,
        "video_width": video.width,
        "video_height": video.height,
        "video_has_audio": video.has_audio,
        "video_sha256": video.sha256,
        "video_provider": video.provider,
        "video_qa_score": qa.overall_score,
        "video_qa_metrics": (qa.report_json or {}).get("metrics", {}),
        "analysis_source": "Agent 2 motion plan matched to this generated video, its FFprobe metadata, and its passing QA report.",
        "scene_summary": data.get("scene_summary") or job.title,
        "category": job.category,
        "movable_elements": elements,
        "ambient_audio_tags": tags,
        "environment_tags": environment,
    }


def _score_candidate(candidate: SoundCandidate, context: dict[str, Any], target_duration: float) -> tuple[SoundCandidate, float, str, dict[str, Any]]:
    tags = set(str(tag).lower() for tag in candidate.tags)
    environment = set(context.get("environment_tags") or [])
    flat_context = " ".join([str(context.get("scene_summary") or ""), str(context.get("category") or ""),
                             " ".join(context.get("movable_elements") or []), " ".join(environment)]).lower()
    overlap = sorted(tag for tag in tags if tag in flat_context or any(tag in term or term in tag for term in environment))
    score = min(12.0, 3.0 * len(overlap))
    why = [f"Matches the generated video's scene tags: {', '.join(overlap)}." if overlap else
           "Selected for a gentle, unobtrusive sound bed that can fit nature footage."]
    duration_fit = None
    if candidate.duration_sec is not None:
        duration_fit = round(candidate.duration_sec - target_duration, 2)
        if candidate.duration_sec >= target_duration:
            score += 2.0
            why.append(f"The available {candidate.duration_sec:g}-second length can cover the {target_duration:g}-second video.")
        else:
            score -= min(3.0, (target_duration - candidate.duration_sec) * 0.5)
            why.append("The available sound is shorter than the video and may need a seamless loop.")
    quality = candidate.metadata.get("quality_score")
    if isinstance(quality, (int, float)):
        score += max(0.0, min(3.0, float(quality) / 33.4))
    if candidate.trending_rank is not None:
        score += max(0.0, 4.0 - candidate.trending_rank / 25.0)
        why.append(f"TikTok CML reports current rank #{candidate.trending_rank} with dated rank history.")
    if any(term in " ".join([*tags, *overlap, flat_context]) for term in CALM_MUSIC_TERMS):
        score += 1.0
    analysis = {"scene_environment_tags": sorted(environment), "matched_tags": overlap,
                "duration_difference_sec": duration_fit, "quality_score": quality}
    return candidate, round(score, 2), " ".join(why), analysis


def _batch_output(batch: DiscoveryBatch) -> dict[str, Any]:
    return {"platform": batch.platform, "status": batch.status, "message": batch.message,
            "source_url": batch.source_url, "manual_discovery_url": batch.manual_discovery_url,
            "filters": batch.filters, "candidates_returned": len(batch.candidates)}


def _manual_candidate(item: dict[str, Any]) -> SoundCandidate:
    platform = item.get("platform")
    if platform not in {"Instagram Reels", "YouTube Shorts"}:
        raise ValueError("Manual sound candidates must come from Instagram Reels or YouTube Shorts.")
    source_url = str(item.get("source_url") or "")
    if not source_url.startswith(("https://", "http://")):
        raise ValueError("Manual sound source links must use http or https.")
    preview_url = item.get("preview_url")
    if preview_url and not str(preview_url).startswith(("https://", "http://")):
        raise ValueError("Manual sound preview links must use http or https.")
    name = str(item.get("sound_name") or "").strip()
    if not name:
        raise ValueError("Manual sound candidates require a sound name.")
    tags = [part.lower() for part in name.replace("-", " ").replace("_", " ").split() if len(part) > 2]
    return SoundCandidate(
        source_key=f"manual:{platform.lower().replace(' ', '_')}:{source_url}:{name.lower()}",
        source_type="manual", platform=platform, sound_name=name,
        creator=str(item.get("creator") or "Unknown creator"), preview_url=preview_url,
        original_source_url=source_url, duration_sec=item.get("duration_sec"),
        license_name=str(item.get("license_name") or "Not confirmed"),
        license_url=item.get("license_url"), attribution_required=bool(item.get("attribution_required")),
        attribution_text=item.get("attribution_text"),
        usage_restrictions=str(item.get("usage_restrictions") or
                               "Manually entered candidate; verify license and account/region availability before use."),
        legal_platforms=[str(value).lower() for value in item.get("legal_platforms") or []],
        popularity_text="No authorized sound-level popularity statistics entered",
        popularity_basis="unavailable", tags=tags,
        metadata={"manual_entry": True, "user_entered_license": True},
    )


def sound_research_output(run: SoundResearchRun) -> dict[str, Any]:
    """Stable Agent 4 handoff shape; selected recommendation carries all rights and source data."""
    selected = next((item for item in run.recommendations if item.id == run.selected_recommendation_id), None)
    return {
        "agent": "sound_research_agent", "run_id": run.id, "job_id": run.job_id,
        "project_id": run.project_id, "video_generation_id": run.video_generation_id,
        "status": run.status, "selected_recommendation_id": run.selected_recommendation_id,
        "selected_sound": ({"recommendation_id": selected.id, "sound_name": selected.sound_name,
                            "platform": selected.platform, "creator": selected.creator,
                            "preview_url": selected.preview_url, "source_url": selected.original_source_url,
                            "license_name": selected.license_name, "license_url": selected.license_url,
                            "attribution_required": selected.attribution_required,
                            "attribution_text": selected.attribution_text,
                            "usage_restrictions": selected.usage_restrictions,
                            "legal_platforms": selected.legal_platforms,
                            "local_audio_asset_id": selected.local_audio_asset_id,
                            "platform_track_id": selected.platform_track_id,
                            "duration_sec": selected.duration_sec} if selected else None),
    }
