"""Deterministic image inspection, deduplication, EXIF extraction, and 9:16 crop prep."""
from __future__ import annotations

import hashlib
import mimetypes
from pathlib import Path
from typing import Any

from PIL import ExifTags, Image, ImageOps


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def compute_dhash(image: Image.Image, hash_size: int = 8) -> str:
    """Compute a 64-bit difference hash (dHash) for near-duplicate photo detection."""
    gray = ImageOps.grayscale(image).resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
    if hasattr(gray, "get_flattened_data"):
        pixels = list(gray.get_flattened_data())
    else:
        pixels = list(gray.getdata())
    bits = 0
    for row in range(hash_size):
        row_start = row * (hash_size + 1)
        for col in range(hash_size):
            bits = (bits << 1) | (1 if pixels[row_start + col] > pixels[row_start + col + 1] else 0)
    return f"{bits:0{hash_size * hash_size // 4}x}"


def extract_exif_summary(image: Image.Image) -> dict[str, Any]:
    """Extract safe JSON-serializable camera metadata from EXIF tags."""
    summary: dict[str, Any] = {}
    try:
        raw_exif = image.getexif()
        if not raw_exif:
            return {"has_exif": False}
        tag_map = {ExifTags.TAGS.get(k, str(k)): v for k, v in raw_exif.items()}
        summary["has_exif"] = True
        for key in ("Make", "Model", "DateTimeOriginal", "DateTime", "Software", "LensModel"):
            val = tag_map.get(key)
            if val is not None:
                summary[key] = str(val)[:128]
        # Flag obvious AI generator hints in EXIF Software field
        software_val = str(tag_map.get("Software", "")).lower()
        ai_markers = ("midjourney", "stable diffusion", "dall-e", "firefly", "flux", "comfyui", "automatic1111")
        summary["ai_software_marker_detected"] = any(m in software_val for m in ai_markers)
    except Exception:
        return {"has_exif": False}
    return summary


def compute_9x16_crop_box(width: int, height: int) -> tuple[int, int, int, int]:
    """Compute a centered 9:16 crop box preserving original composition."""
    target_ratio = 9.0 / 16.0
    src_ratio = width / float(height)
    if src_ratio > target_ratio:
        crop_w = max(1, int(round(height * target_ratio)))
        left = (width - crop_w) // 2
        return (left, 0, left + crop_w, height)
    crop_h = max(1, int(round(width / target_ratio)))
    top = (height - crop_h) // 2
    return (0, top, width, top + crop_h)


def compute_crop_retention(width: int, height: int) -> float:
    left, top, right, bottom = compute_9x16_crop_box(width, height)
    crop_area = (right - left) * (bottom - top)
    total_area = max(1, width * height)
    return round(crop_area / total_area, 4)


def inspect_image(path: Path) -> dict[str, Any]:
    """Inspect a photograph on disk and return technical metadata."""
    with Image.open(path) as img:
        oriented = ImageOps.exif_transpose(img)
        width, height = oriented.size
        mime_type = mimetypes.guess_type(path.name)[0] or f"image/{(img.format or 'jpeg').lower()}"
        exif = extract_exif_summary(img)
        dhash = compute_dhash(oriented)
        retention = compute_crop_retention(width, height)
    return {
        "width": width,
        "height": height,
        "mime_type": mime_type,
        "file_size_bytes": path.stat().st_size,
        "sha256": sha256_file(path),
        "dhash": dhash,
        "crop_retention_ratio": retention,
        "exif_summary": exif,
    }


def prepare_vertical_source_image(
    src_path: Path,
    dest_path: Path,
    target_width: int = 1080,
    target_height: int = 1920,
) -> Path:
    """Center-crop and resize real photo to exact 9:16 composition without filters or grading."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src_path) as img:
        oriented = ImageOps.exif_transpose(img).convert("RGB")
        box = compute_9x16_crop_box(oriented.width, oriented.height)
        cropped = oriented.crop(box)
        if cropped.size != (target_width, target_height):
            cropped = cropped.resize((target_width, target_height), Image.Resampling.LANCZOS)
        cropped.save(dest_path, format="JPEG", quality=95, optimize=True)
    return dest_path


def prepare_photo_thumbnail(src_path: Path, dest_path: Path, max_size: tuple[int, int] = (360, 640)) -> Path:
    """Write a compact, EXIF-corrected thumbnail from the vertical source crop."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src_path) as img:
        thumb = ImageOps.exif_transpose(img).convert("RGB")
        thumb.thumbnail(max_size, Image.Resampling.LANCZOS)
        thumb.save(dest_path, format="JPEG", quality=86, optimize=True)
    return dest_path
