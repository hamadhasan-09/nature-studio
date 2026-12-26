"""Local audio library discovery, metadata analysis, deduplication, and scene matching."""
from __future__ import annotations

import json
import math
import mimetypes
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy.orm import Session

from app.config import get_settings, get_studio_config
from app.db.models import AmbientAudioAsset
from app.media.ffmpeg_ops import probe_video
from app.media.image_ops import sha256_file
from app.media.tools import find_media_tool
from app.storage.base import ObjectStorage

AUDIO_EXTENSIONS = {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".aac", ".opus", ".aiff", ".wma"}
CATEGORIES = {
    "rain": ("rain", "drizzle", "downpour", "storm", "shower"),
    "wind": ("wind", "breeze", "gust", "leaves rustle"),
    "forest ambience": ("forest", "woods", "woodland", "jungle", "forest ambience"),
    "ocean waves": ("ocean", "sea", "wave", "surf", "shore", "beach"),
    "birds": ("bird", "birds", "songbird", "chirp", "dawn chorus"),
    "water streams": ("stream", "creek", "river", "waterfall", "brook", "water"),
    "piano": ("piano", "keys", "keyboard"),
    "ambient music": ("ambient", "atmosphere", "drone", "soundscape"),
    "calm instrumental music": ("instrumental", "calm music", "relaxing music", "meditation", "soft music"),
}


def _audio_stream(path: Path) -> dict[str, Any]:
    ffprobe = find_media_tool("ffprobe")
    if not ffprobe:
        raise RuntimeError("ffprobe was not found.")
    proc = subprocess.run(
        [ffprobe, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if proc.returncode:
        raise RuntimeError(proc.stderr.strip() or "ffprobe could not read audio metadata.")
    payload = json.loads(proc.stdout or "{}")
    stream = next((item for item in payload.get("streams", []) if item.get("codec_type") == "audio"), {})
    fmt = payload.get("format", {})
    return {
        "duration_sec": float(fmt.get("duration") or stream.get("duration") or 0.0),
        "sample_rate": int(stream.get("sample_rate") or 0),
        "channels": int(stream.get("channels") or 0),
        "bitrate": int(stream.get("bit_rate") or fmt.get("bit_rate") or 0),
        "codec": stream.get("codec_name") or "unknown",
        "format": (fmt.get("format_name") or path.suffix.lstrip(".") or "unknown")[:32],
        "size_bytes": int(fmt.get("size") or path.stat().st_size),
    }


def _signal_analysis(path: Path) -> dict[str, Any]:
    """Estimate levels and noise from at most two minutes of mono PCM; retain source bytes untouched."""
    ffmpeg = find_media_tool("ffmpeg")
    if not ffmpeg:
        return {"available": False, "reason": "ffmpeg_unavailable"}
    proc = subprocess.run(
        [ffmpeg, "-v", "error", "-t", "120", "-i", str(path), "-vn", "-ac", "1", "-ar", "8000", "-f", "f32le", "pipe:1"],
        capture_output=True, timeout=45, check=False,
    )
    if proc.returncode or not proc.stdout:
        return {"available": False, "reason": "audio_decode_failed"}
    samples = np.frombuffer(proc.stdout, dtype="<f4").copy()
    if not samples.size:
        return {"available": False, "reason": "audio_decode_empty"}
    samples = np.nan_to_num(samples, copy=False)
    absolute = np.abs(samples)
    peak = float(absolute.max(initial=0.0))
    rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))
    db = lambda value: round(20.0 * math.log10(max(float(value), 1e-8)), 1)
    chunk_size = 4000
    chunk_rms = [float(np.sqrt(np.mean(np.square(samples[i:i + chunk_size], dtype=np.float64))))
                 for i in range(0, samples.size, chunk_size) if samples[i:i + chunk_size].size]
    active = [value for value in chunk_rms if value > 1e-5]
    noise = float(np.percentile(active, 10)) if active else 0.0
    rms_db = db(rms)
    noise_db = db(noise)
    snr_estimate = round(rms_db - noise_db, 1)
    clipped_ratio = float(np.mean(absolute >= 0.999))
    quality = max(0.0, min(100.0, 60.0 + min(snr_estimate, 40.0) - clipped_ratio * 1200.0))
    return {
        "available": True,
        "estimated_rms_dbfs": rms_db,
        "peak_dbfs": db(peak),
        "noise_floor_dbfs": noise_db,
        "estimated_snr_db": snr_estimate,
        "clipped_sample_ratio": round(clipped_ratio, 6),
        "quality_score": round(quality, 1),
        "measurement_note": ("Estimated from up to 120 seconds of decoded mono audio. The noise-floor value is "
                             "the lower decile of 0.5-second window RMS levels; neither it nor RMS is a calibrated LUFS measurement."),
    }


def _categorize(path: Path, root: Path) -> tuple[list[str], str]:
    text = " ".join(part.lower().replace("_", " ").replace("-", " ") for part in path.relative_to(root).parts)
    found = [label for label, terms in CATEGORIES.items() if any(term in text for term in terms)]
    if not found:
        found = ["ambient music" if any(x in text for x in ("music", "song", "melody")) else "uncategorized"]
    if any(x in text for x in ("calm", "soft", "peaceful", "gentle")):
        atmosphere = "peaceful"
    elif any(x in text for x in ("storm", "heavy", "loud", "dramatic")):
        atmosphere = "intense"
    else:
        atmosphere = "natural and unobtrusive"
    return found, atmosphere


def analyze_local_audio(path: Path, root: Path | None = None) -> dict[str, Any]:
    """Return reusable discovery metadata without changing or transcoding the original file."""
    info = _audio_stream(path)
    categories, atmosphere = _categorize(path, root or path.parent)
    signal = _signal_analysis(path)
    info.update({"category_tags": categories, "atmosphere": atmosphere, "signal": signal})
    return info


def scan_ambient_audio_folder(db: Session, storage: ObjectStorage) -> list[AmbientAudioAsset]:
    """Recursively index configured local sounds; exact-byte duplicates are skipped."""
    settings = get_settings()
    audio_dir = settings.resolve_path(settings.ambient_audio_dir)
    audio_dir.mkdir(parents=True, exist_ok=True)
    added: list[AmbientAudioAsset] = []
    for path in sorted(audio_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in AUDIO_EXTENSIONS:
            continue
        digest = sha256_file(path)
        if db.query(AmbientAudioAsset.id).filter_by(sha256=digest).first():
            continue
        try:
            metadata = analyze_local_audio(path, audio_dir)
        except Exception as exc:
            metadata = {
                "duration_sec": 0.0, "sample_rate": 0, "channels": 0, "bitrate": 0,
                "format": path.suffix.lstrip(".") or "unknown", "codec": "unknown", "size_bytes": path.stat().st_size,
                "category_tags": _categorize(path, audio_dir)[0], "atmosphere": "unknown",
                "signal": {"available": False, "reason": f"metadata_analysis_failed: {type(exc).__name__}"},
            }
        key = f"audio/{digest[:16]}_{path.name}"
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        storage.put_file(path, key, content_type=content_type)
        asset = AmbientAudioAsset(
            title=path.stem.replace("_", " ").replace("-", " ").title(),
            category_tags=metadata["category_tags"], storage_key=key, sha256=digest,
            duration_sec=metadata["duration_sec"], sample_rate=metadata["sample_rate"],
            channels=metadata["channels"], bitrate=metadata["bitrate"],
            file_format=metadata["format"], audio_analysis_json=metadata,
            license_name="user_provided_unverified", source_url=str(path), is_original_recording=False,
        )
        db.add(asset)
        db.flush()
        added.append(asset)
    db.commit()
    return added


def match_ambient_audio(db: Session, category_id: str, extra_tags: list[str] | None = None) -> AmbientAudioAsset | None:
    """Pick the best matching local sound for an existing production scene."""
    cfg = get_studio_config()
    cat = cfg.get_category(category_id)
    target_tags = set(t.lower() for t in (cat.ambient_tags if cat else []))
    target_tags.update(t.lower() for t in (extra_tags or []))
    if not target_tags:
        return None
    best: tuple[int, AmbientAudioAsset] | None = None
    for asset in db.query(AmbientAudioAsset).all():
        asset_tags = set(str(t).lower() for t in (asset.category_tags or []))
        overlap = len(target_tags & asset_tags)
        if overlap > 0 and (best is None or overlap > best[0]):
            best = (overlap, asset)
    return best[1] if best else None
