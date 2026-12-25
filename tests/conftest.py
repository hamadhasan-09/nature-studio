"""Shared pytest fixtures creating isolated temp storage, DB, and realistic textured test images."""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from app.config import get_settings, get_studio_config
from app.db.session import init_db, reset_engine
from app.storage import reset_storage


def make_textured_nature_like_fixture(path: Path, width: int = 1080, height: int = 1920, seed: int = 7) -> Path:
    """Create a rich, textured synthetic image strictly for automated unit testing (NOT real photo)."""
    rng = np.random.default_rng(seed)
    # Multi-layer gradient sky/water + high-frequency deterministic foliage-like texture for LK tracking features
    y = np.linspace(0, 1, height, dtype=np.float32)[:, None]
    x = np.linspace(0, 1, width, dtype=np.float32)[None, :]
    r = np.clip(28 + 30 * (1 - y) + 18 * np.sin(x * 11), 0, 255)
    g = np.clip(45 + 48 * (1 - y) + 22 * np.cos(y * 9 + x * 6), 0, 255)
    b = np.clip(42 + 40 * (1 - y) + 15 * np.sin((x + y) * 14), 0, 255)
    noise = rng.normal(0, 10, size=(height, width))
    arr = np.stack([r + noise, g + noise, b + noise], axis=-1).clip(0, 255).astype(np.uint8)
    img = Image.fromarray(arr, mode="RGB")
    draw = ImageDraw.Draw(img)
    # Draw crisp static silhouettes/rocks/trunks so optical flow has plenty of corner features
    for i in range(18):
        tx = int((i + 0.5) * width / 18)
        tw = 14 + (i % 5) * 6
        top_y = int(height * (0.28 + (i % 4) * 0.08))
        draw.rectangle([tx - tw // 2, top_y, tx + tw // 2, height], fill=(16, 26, 22))
        for b_idx in range(6):
            by = top_y + 40 + b_idx * 90
            draw.line([tx, by, tx - 55, by + 28], fill=(22, 36, 30), width=4)
            draw.line([tx, by + 12, tx + 55, by + 40], fill=(22, 36, 30), width=4)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="JPEG", quality=95)
    return path


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_studio.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file.as_posix()}")
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path / "storage"))
    monkeypatch.setenv("PHOTOS_INBOX_DIR", str(tmp_path / "photos_inbox"))
    monkeypatch.setenv("AMBIENT_AUDIO_DIR", str(tmp_path / "ambient_audio"))
    monkeypatch.setenv("MANUAL_CLIPS_DIR", str(tmp_path / "manual_clips"))
    monkeypatch.setenv("EXPORTS_DIR", str(tmp_path / "exports"))
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("PEXELS_API_KEY", "")
    monkeypatch.setenv("UNSPLASH_ACCESS_KEY", "")
    monkeypatch.setenv("KLING_ACCESS_KEY", "")
    monkeypatch.setenv("KLING_SECRET_KEY", "")
    monkeypatch.setenv("ALLOW_DRY_RUN_FIXTURES", "true")

    get_settings.cache_clear()
    get_studio_config.cache_clear()
    reset_storage()
    settings = get_settings()
    settings.ensure_local_dirs()
    reset_engine(settings.effective_database_url)
    init_db()
    yield tmp_path
    get_settings.cache_clear()
    get_studio_config.cache_clear()
    reset_storage()
