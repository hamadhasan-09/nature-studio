"""Deterministic photo quality and subtle-animation suitability heuristics."""
from __future__ import annotations

from io import BytesIO
import math
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageOps

from app.config import StudioYamlConfig


def _clamp(value: float) -> float:
    return round(max(0.0, min(100.0, value)), 1)


def analyze_photo(
    *,
    category: str,
    studio_cfg: StudioYamlConfig,
    width: int,
    height: int,
    crop_retention_ratio: float,
    is_ai_generated: bool = False,
    is_synthetic_test_fixture: bool = False,
    authenticity_verified: bool = False,
    origin: str = "unknown",
    title: str = "",
    description: str = "",
    path: Path | None = None,
    image_bytes: bytes | None = None,
) -> dict[str, Any]:
    """Score image signals without claiming automated proof of photographic authenticity."""
    if path is not None:
        with Image.open(path) as opened:
            image = ImageOps.exif_transpose(opened).convert("RGB")
            image.thumbnail((420, 720), Image.Resampling.LANCZOS)
            rgb = np.asarray(image, dtype=np.float32) / 255.0
    elif image_bytes is not None:
        with Image.open(BytesIO(image_bytes)) as opened:
            image = ImageOps.exif_transpose(opened).convert("RGB")
            image.thumbnail((420, 720), Image.Resampling.LANCZOS)
            rgb = np.asarray(image, dtype=np.float32) / 255.0
    else:
        raise ValueError("Photo analysis requires an image path or preview bytes.")

    gray = np.mean(rgb, axis=2)
    dx = np.diff(gray, axis=1)
    dy = np.diff(gray, axis=0)
    edge_strength = float((np.mean(np.abs(dx)) + np.mean(np.abs(dy))) / 2.0)
    laplace = (
        np.roll(gray, 1, 0) + np.roll(gray, -1, 0)
        + np.roll(gray, 1, 1) + np.roll(gray, -1, 1) - (4.0 * gray)
    )
    sharpness_variance = float(np.var(laplace))
    luma = 0.2126 * rgb[:, :, 0] + 0.7152 * rgb[:, :, 1] + 0.0722 * rgb[:, :, 2]
    brightness = float(np.mean(luma))
    contrast = float(np.std(luma))
    shadow_fraction = float(np.mean(luma < 0.035))
    highlight_fraction = float(np.mean(luma > 0.97))

    pixels = max(1, width * height)
    resolution_score = min(100.0, math.sqrt(pixels / (1080.0 * 1920.0)) * 100.0)
    sharpness_score = min(100.0, math.log1p(sharpness_variance * 1_000_000) * 12.0)
    quality_score = _clamp(0.72 * resolution_score + 0.28 * sharpness_score)

    # A well-retained vertical crop and readable visual anchors suit the stationary framing.
    grid_edges = []
    h, w = gray.shape
    for row in range(3):
        for col in range(3):
            tile = gray[row * h // 3:(row + 1) * h // 3, col * w // 3:(col + 1) * w // 3]
            grid_edges.append(float(np.std(tile)))
    grid_variation = float(np.std(grid_edges)) if grid_edges else 0.0
    composition_score = _clamp(
        70.0 * crop_retention_ratio + 20.0 * min(1.0, grid_variation * 5.0)
        + 10.0 * min(1.0, edge_strength * 10.0)
    )

    brightness_fit = max(0.0, 1.0 - abs(brightness - 0.52) / 0.52)
    contrast_fit = max(0.0, 1.0 - abs(contrast - 0.20) / 0.38)
    clipping_penalty = min(60.0, (shadow_fraction + highlight_fraction) * 150.0)
    lighting_score = _clamp(55.0 * brightness_fit + 45.0 * contrast_fit - clipping_penalty)

    if is_ai_generated or is_synthetic_test_fixture:
        realism_score = 0.0
        realism_note = "Marked as AI-generated or synthetic; excluded from real-photo production."
    elif authenticity_verified:
        realism_score = 95.0
        realism_note = "Source is user-attested or otherwise marked authentic; this is not forensic verification."
    elif origin in {"pexels", "unsplash"}:
        realism_score = 78.0
        realism_note = "Returned by a photography source API; visual authenticity still needs human judgment."
    else:
        realism_score = 62.0
        realism_note = "No AI marker was found, but the source does not independently verify authenticity."

    category_config = studio_cfg.get_category(category)
    movable = list(category_config.movable_elements if category_config else [])
    scene_text = f"{title} {description} {category_config.label if category_config else category}".lower()
    motion_terms = ("water", "river", "stream", "wave", "rain", "snow", "mist", "cloud", "leaf", "foliage", "grass", "tree", "flower", "wind")
    scene_cue = any(term in scene_text for term in motion_terms)
    motion_score = 86.0 if movable else 58.0
    if scene_cue:
        motion_score = min(100.0, motion_score + 8.0)
    motion_score = _clamp(motion_score)
    video_score = _clamp(
        0.34 * composition_score + 0.28 * quality_score + 0.20 * lighting_score + 0.18 * motion_score
    )
    overall_score = _clamp(
        0.30 * quality_score + 0.25 * composition_score + 0.20 * lighting_score
        + 0.10 * realism_score + 0.15 * video_score
    )

    best_movable = ", ".join(movable[:3]) if movable else "subtle scene movement"
    reasons = [
        f"{width}×{height} source with {crop_retention_ratio:.0%} retained in a 9:16 crop.",
        f"Lighting and composition heuristics score {lighting_score:.0f} and {composition_score:.0f}.",
        f"A locked-camera animation could keep the scene stable while allowing {best_movable} to move gently.",
        realism_note,
    ]
    return {
        "scores": {
            "image_quality": quality_score,
            "composition": composition_score,
            "lighting": lighting_score,
            "realism": realism_score,
            "subtle_video_suitability": video_score,
            "overall": overall_score,
        },
        "signals": {
            "brightness_mean": round(brightness, 3),
            "contrast_stddev": round(contrast, 3),
            "edge_strength": round(edge_strength, 4),
            "shadow_fraction": round(shadow_fraction, 4),
            "highlight_fraction": round(highlight_fraction, 4),
            "possible_movable_elements": movable,
            "motion_cue_from_category_or_listing": scene_cue,
        },
        "explanation": " ".join(reasons),
        "method": "deterministic_image_heuristics",
    }
