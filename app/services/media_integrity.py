"""Verify stored media before binding it to a review or export."""
from __future__ import annotations

import tempfile
from pathlib import Path

from app.db.models import ProductionJob, QualityInspection, VideoGeneration
from app.media.image_ops import sha256_file
from app.storage.base import ObjectStorage


def storage_sha256(storage: ObjectStorage, key: str | None) -> str:
    if not key:
        raise ValueError("Media reference is missing.")
    # Local storage can hash in place. Other backends download to an isolated file.
    from app.storage.local import LocalObjectStorage
    if isinstance(storage, LocalObjectStorage):
        path = storage.resolve_local_path(key)
        if not path.is_file():
            raise ValueError(f"Referenced media is missing: {key}")
        return sha256_file(path)
    with tempfile.TemporaryDirectory() as directory:
        return sha256_file(storage.get_to_path(key, Path(directory) / "media"))


def reviewed_video_hash(storage: ObjectStorage, job: ProductionJob,
                        video: VideoGeneration | None, qa: QualityInspection | None) -> str:
    if not video or video.job_id != job.id or video.status != "completed":
        raise ValueError("The current job has no completed video.")
    if not qa or qa.job_id != job.id or qa.video_generation_id != video.id or not qa.passed:
        raise ValueError("The current video must pass quality inspection before approval or export.")
    if not job.final_video_storage_key or job.final_video_storage_key != video.normalized_storage_key:
        raise ValueError("The job's displayed video does not match the current video version.")
    digest = storage_sha256(storage, video.normalized_storage_key)
    if not video.sha256 or video.sha256 != digest or qa.video_sha256 != digest:
        raise ValueError("Video changed or lacks a checksum-bound QA review. Run quality inspection again.")
    return digest
