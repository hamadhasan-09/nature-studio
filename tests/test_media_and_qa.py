"""Tests verifying FFmpeg normalization and CV QA camera-lock detection (pan/zoom/filter rejection)."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from app.config import get_studio_config
from app.media.cv_inspector import analyze_video_metrics
from app.media.ffmpeg_ops import build_static_test_fixture_video, normalize_video_to_spec, probe_video
from app.media.image_ops import prepare_vertical_source_image
from tests.conftest import make_textured_nature_like_fixture


def _build_panned_test_clip(src_img: Path, out_mp4: Path, duration_sec: float = 10.0) -> None:
    """Deliberately pan horizontally across the image to confirm QA rejects camera movement."""
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg
    cmd = [
        ffmpeg, "-y",
        "-loop", "1",
        "-framerate", "30",
        "-i", str(src_img),
        "-t", str(duration_sec),
        "-vf", "scale=1400:2488,crop=1080:1920:x='t*26':y=200,fps=30,setsar=1",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        str(out_mp4),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr


def _build_zoomed_test_clip(src_img: Path, out_mp4: Path, duration_sec: float = 10.0) -> None:
    """Deliberately zoom in smoothly to confirm QA rejects zooming."""
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg
    cmd = [
        ffmpeg, "-y",
        "-i", str(src_img),
        "-t", str(duration_sec),
        "-vf", "zoompan=z='1.0+0.0012*on':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=300:s=1080x1920:fps=30",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        str(out_mp4),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr


def _build_silent_wav(out_wav: Path, duration_sec: float = 4.0) -> None:
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg
    cmd = [
        ffmpeg, "-y", "-f", "lavfi", "-i", "anoisesrc=color=pink:amplitude=0.05",
        "-t", str(duration_sec), "-ar", "48000", "-ac", "2", str(out_wav),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr


def test_stationary_clip_passes_and_spec_matches(tmp_path: Path):
    spec = get_studio_config().video_spec
    th = get_studio_config().qa_thresholds
    raw_img = make_textured_nature_like_fixture(tmp_path / "src.jpg", width=1600, height=2000)
    cropped = prepare_vertical_source_image(raw_img, tmp_path / "cropped.jpg", 1080, 1920)
    static_raw = build_static_test_fixture_video(cropped, tmp_path / "static_raw.mp4", duration_sec=11.0)
    ambient = tmp_path / "rain_forest.wav"
    _build_silent_wav(ambient, duration_sec=4.0)

    normalized = tmp_path / "normalized.mp4"
    info = normalize_video_to_spec(static_raw, normalized, spec, target_duration_sec=11.0, ambient_audio_path=ambient)
    assert info["width"] == 1080
    assert info["height"] == 1920
    assert abs(info["fps"] - 30.0) <= 0.1
    assert 10.5 <= info["duration_sec"] <= 11.5
    assert info["has_audio"] is True

    metrics = analyze_video_metrics(normalized, cropped)
    assert metrics["max_camera_pan_px"] <= th.max_camera_pan_px
    assert metrics["max_zoom_scale_drift"] <= th.max_zoom_scale_drift
    assert metrics["min_composition_similarity"] >= th.min_composition_similarity


def test_panned_clip_fails_camera_lock(tmp_path: Path):
    th = get_studio_config().qa_thresholds
    raw_img = make_textured_nature_like_fixture(tmp_path / "src.jpg", width=1080, height=1920)
    cropped = prepare_vertical_source_image(raw_img, tmp_path / "cropped.jpg", 1080, 1920)
    panned = tmp_path / "panned.mp4"
    _build_panned_test_clip(cropped, panned, duration_sec=10.0)

    metrics = analyze_video_metrics(panned, cropped)
    assert metrics["max_camera_pan_px"] > th.max_camera_pan_px


def test_zoomed_clip_fails_zoom_lock(tmp_path: Path):
    th = get_studio_config().qa_thresholds
    raw_img = make_textured_nature_like_fixture(tmp_path / "src.jpg", width=1080, height=1920)
    cropped = prepare_vertical_source_image(raw_img, tmp_path / "cropped.jpg", 1080, 1920)
    zoomed = tmp_path / "zoomed.mp4"
    _build_zoomed_test_clip(cropped, zoomed, duration_sec=10.0)

    metrics = analyze_video_metrics(zoomed, cropped)
    assert metrics["max_zoom_scale_drift"] > th.max_zoom_scale_drift
