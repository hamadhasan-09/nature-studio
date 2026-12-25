"""Ambient field-recording audio library scanner and category matcher."""
from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from app.config import get_settings, get_studio_config
from app.db.models import AmbientAudioAsset
from app.media.ffmpeg_ops import probe_video
from app.media.image_ops import sha256_file
from app.storage.base import ObjectStorage

AUDIO_EXTENSIONS = {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".aac"}


def scan_ambient_audio_folder(db: Session, storage: ObjectStorage) -> list[AmbientAudioAsset]:
    """Scan local ambient audio directory and register new field recordings."""
    settings = get_settings()
    audio_dir = settings.resolve_path(settings.ambient_audio_dir)
    audio_dir.mkdir(parents=True, exist_ok=True)
    added: list[AmbientAudioAsset] = []

    for path in sorted(audio_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in AUDIO_EXTENSIONS:
            continue
        digest = sha256_file(path)
        existing = db.query(AmbientAudioAsset).filter_by(sha256=digest).first()
        if existing:
            continue
        try:
            info = probe_video(path)
            duration = info["duration_sec"]
            sample_rate = info["audio_sample_rate"] or 48000
        except Exception:
            duration = 0.0
            sample_rate = 48000

        stem_words = [w.lower() for w in path.stem.replace("-", "_").split("_") if len(w) >= 3]
        parent_tag = path.parent.name.lower() if path.parent != audio_dir else ""
        tags = sorted(set(stem_words + ([parent_tag] if parent_tag else [])))
        key = f"audio/{digest[:16]}_{path.name}"
        storage.put_file(path, key, content_type="audio/mpeg" if path.suffix.lower() == ".mp3" else "audio/wav")

        asset = AmbientAudioAsset(
            title=path.stem.replace("_", " ").replace("-", " ").title(),
            category_tags=tags,
            storage_key=key,
            sha256=digest,
            duration_sec=duration,
            sample_rate=sample_rate,
            license_name="user_owned",
            is_original_recording=True,
        )
        db.add(asset)
        db.flush()
        added.append(asset)

    db.commit()
    return added


def match_ambient_audio(db: Session, category_id: str, extra_tags: list[str] | None = None) -> AmbientAudioAsset | None:
    """Pick the best-matching real ambient field recording for a scene category."""
    cfg = get_studio_config()
    cat = cfg.get_category(category_id)
    target_tags = set(t.lower() for t in (cat.ambient_tags if cat else []))
    target_tags.update(t.lower() for t in (extra_tags or []))
    if not target_tags:
        return None

    assets = db.query(AmbientAudioAsset).all()
    best: tuple[int, AmbientAudioAsset] | None = None
    for a in assets:
        asset_tags = set(str(t).lower() for t in (a.category_tags or []))
        overlap = len(target_tags & asset_tags)
        if overlap > 0 and (best is None or overlap > best[0]):
            best = (overlap, a)
    return best[1] if best else None
