"""Deterministic FFmpeg / FFprobe operations for 9:16 minimalist nature MP4 output."""
from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path
from typing import Any

from app.config import VideoSpec
from app.media.atomic_files import atomic_output
from app.media.tools import find_media_tool
from app.worker.cancellation import run_media_process


def _require_bin(name: str) -> str:
    path = find_media_tool(name)
    if not path:
        raise RuntimeError(f"Required tool '{name}' was not found. Install FFmpeg or place both tools in the data home's tools folder.")
    return path


def _parse_fps(rate_str: str | None) -> float:
    if not rate_str or rate_str in ("0/0", "N/A"):
        return 0.0
    try:
        return float(Fraction(rate_str))
    except (ValueError, ZeroDivisionError):
        return 0.0


def probe_video(path: Path) -> dict[str, Any]:
    """Run ffprobe and return a clean summary plus raw stream metadata."""
    ffprobe = _require_bin("ffprobe")
    cmd = [
        ffprobe,
        "-v", "quiet",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    proc = run_media_process(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path}: {proc.stderr.strip()}")
    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams", [])
    fmt = data.get("format", {})
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    duration = float(fmt.get("duration") or (v_stream or {}).get("duration") or 0.0)
    try:
        video_duration = float((v_stream or {}).get("duration") or duration)
    except (TypeError, ValueError):
        video_duration = duration
    fps = _parse_fps((v_stream or {}).get("avg_frame_rate") or (v_stream or {}).get("r_frame_rate"))
    return {
        "duration_sec": round(duration, 3),
        "video_duration_sec": round(video_duration, 3),
        "format_name": fmt.get("format_name", ""),
        "size_bytes": int(fmt.get("size") or path.stat().st_size),
        "has_video": v_stream is not None,
        "video_codec": (v_stream or {}).get("codec_name", ""),
        "pix_fmt": (v_stream or {}).get("pix_fmt", ""),
        "width": int((v_stream or {}).get("width") or 0),
        "height": int((v_stream or {}).get("height") or 0),
        "fps": round(fps, 3),
        "has_audio": a_stream is not None,
        "audio_codec": (a_stream or {}).get("codec_name", "") if a_stream else None,
        "audio_sample_rate": int((a_stream or {}).get("sample_rate") or 0) if a_stream else 0,
        "raw": {
            "format": {k: v for k, v in fmt.items() if k != "tags"},
            "video_stream_codec": (v_stream or {}).get("codec_name"),
            "audio_stream_codec": (a_stream or {}).get("codec_name") if a_stream else None,
        },
    }


def normalize_video_to_spec(
    raw_video_path: Path,
    output_path: Path,
    spec: VideoSpec,
    target_duration_sec: float | None = None,
    ambient_audio_path: Path | None = None,
) -> dict[str, Any]:
    """Normalize a video clip strictly without zoom, pan, filters, transitions, or captions."""
    ffmpeg = _require_bin("ffmpeg")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    raw_info = probe_video(raw_video_path)
    if not raw_info["has_video"]:
        raise RuntimeError(f"Input file has no video stream: {raw_video_path}")

    desired_dur = target_duration_sec or spec.default_duration_sec
    actual_dur = raw_info["duration_sec"]
    # Trim cleanly if longer than max_duration_sec or desired duration; never stretch/ping-pong
    trim_dur = min(actual_dur, spec.max_duration_sec) if actual_dur >= spec.min_duration_sec else actual_dur
    if actual_dur >= desired_dur and spec.min_duration_sec <= desired_dur <= spec.max_duration_sec:
        trim_dur = desired_dur

    # Preserve composition via exact scale-to-cover + static center crop + exact FPS
    vf = (
        f"scale={spec.width}:{spec.height}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={spec.width}:{spec.height},"
        f"fps={spec.fps},setsar=1"
    )

    cmd: list[str] = [ffmpeg, "-y", "-i", str(raw_video_path)]
    if ambient_audio_path is not None and ambient_audio_path.exists():
        fade_out_start = max(0.0, trim_dur - 0.5)
        cmd += [
            "-stream_loop", "-1",
            "-i", str(ambient_audio_path),
            "-map", "0:v:0",
            "-map", "1:a:0",
            "-af", (
                f"loudnorm=I={spec.audio_target_lufs}:TP=-2.0:LRA=11,"
                f"afade=t=in:st=0:d=0.4,afade=t=out:st={fade_out_start:.3f}:d=0.5"
            ),
            "-c:a", spec.audio_codec,
            "-ar", "48000",
            "-ac", "2",
            "-b:a", "192k",
            "-shortest",
        ]
    elif raw_info["has_audio"]:
        cmd += [
            "-map", "0:v:0",
            "-map", "0:a:0",
            "-af", f"loudnorm=I={spec.audio_target_lufs}:TP=-2.0:LRA=11",
            "-c:a", spec.audio_codec,
            "-ar", "48000",
            "-ac", "2",
            "-b:a", "192k",
        ]
    else:
        cmd += ["-map", "0:v:0", "-an"]

    if trim_dur > 0:
        cmd += ["-t", f"{trim_dur:.3f}"]

    cmd += [
        "-vf", vf,
        "-c:v", spec.video_codec,
        "-preset", "medium",
        "-crf", str(spec.crf),
        "-pix_fmt", spec.pixel_format,
        "-movflags", "+faststart",
        str(output_path),
    ]

    with atomic_output(output_path) as temporary:
        cmd[-1] = str(temporary)
        proc = run_media_process(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg normalization failed: {proc.stderr[-1500:]}")
        probe_video(temporary)
    return probe_video(output_path)


def extract_thumbnail(video_path: Path, dest_path: Path, at_sec: float = 1.0) -> Path:
    ffmpeg = _require_bin("ffmpeg")
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    info = probe_video(video_path)
    ts = min(at_sec, max(0.0, info["duration_sec"] * 0.25))
    cmd = [
        ffmpeg, "-y",
        "-ss", f"{ts:.3f}",
        "-i", str(video_path),
        "-frames:v", "1",
        "-q:v", "2",
        str(dest_path),
    ]
    with atomic_output(dest_path) as temporary:
        cmd[-1] = str(temporary)
        proc = run_media_process(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0 or not temporary.exists():
            raise RuntimeError(f"Failed to extract thumbnail: {proc.stderr[-600:]}")
    return dest_path


def extract_sample_frames(video_path: Path, dest_dir: Path, count: int = 5) -> list[Path]:
    ffmpeg = _require_bin("ffmpeg")
    dest_dir.mkdir(parents=True, exist_ok=True)
    info = probe_video(video_path)
    dur = max(0.5, info["duration_sec"])
    frames: list[Path] = []
    for idx in range(count):
        frac = idx / max(1, count - 1)
        ts = min(max(0.0, dur - 0.1), dur * frac)
        out = dest_dir / f"frame_{idx:02d}.jpg"
        cmd = [
            ffmpeg, "-y",
            "-ss", f"{ts:.3f}",
            "-i", str(video_path),
            "-frames:v", "1",
            "-q:v", "3",
            str(out),
        ]
        proc = run_media_process(cmd, capture_output=True, text=True, check=False)
        if proc.returncode == 0 and out.exists():
            frames.append(out)
    return frames


def build_static_test_fixture_video(
    cropped_source_image: Path,
    output_path: Path,
    duration_sec: float = 12.0,
    fps: int = 30,
    width: int = 1080,
    height: int = 1920,
) -> Path:
    """Create a strictly stationary test-fixture MP4 for dry-run pipeline verification ONLY.

    Always flagged is_synthetic_test_fixture=True by callers — never presented as animated footage.
    """
    ffmpeg = _require_bin("ffmpeg")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={width}:{height},fps={fps},setsar=1"
    )
    cmd = [
        ffmpeg, "-y",
        "-loop", "1",
        "-framerate", str(fps),
        "-i", str(cropped_source_image),
        "-t", f"{duration_sec:.3f}",
        "-vf", vf,
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "20",
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        str(output_path),
    ]
    with atomic_output(output_path) as temporary:
        cmd[-1] = str(temporary)
        proc = run_media_process(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"Failed to build dry-run test fixture video: {proc.stderr[-800:]}")
    return output_path
