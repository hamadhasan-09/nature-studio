"""Deterministic OpenCV + NumPy video quality inspector.

Detects:
- Camera movement (pan, tilt, zoom scale drift, rotation) via optical flow + RANSAC affine estimation
- Composition drift relative to the approved source photo crop
- Color/exposure grading shifts (unwanted filters)
- Luminance flicker and sudden motion spikes/cuts/warping
- Static high-contrast overlay/text edges added relative to the original photo
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import cv2
import numpy as np


ANALYSIS_W = 360
ANALYSIS_H = 640


def _resize_analysis(img: np.ndarray) -> np.ndarray:
    return cv2.resize(img, (ANALYSIS_W, ANALYSIS_H), interpolation=cv2.INTER_AREA)


def _edge_map(gray: np.ndarray) -> np.ndarray:
    return cv2.Canny(gray, 80, 180)


def _composition_similarity(ref_gray: np.ndarray, frame_gray: np.ndarray) -> float:
    """Fast structural similarity combining normalized correlation and soft edge overlap (0..1)."""
    a = ref_gray.astype(np.float32)
    b = frame_gray.astype(np.float32)
    a_std = float(np.std(a))
    b_std = float(np.std(b))
    if a_std < 1e-4 or b_std < 1e-4:
        return 1.0 if abs(float(np.mean(a)) - float(np.mean(b))) < 1.0 else 0.0
    corr = float(np.mean(((a - np.mean(a)) / a_std) * ((b - np.mean(b)) / b_std)))
    corr = max(0.0, min(1.0, (corr + 1.0) / 2.0 if corr < 0 else corr))

    ref_blur = cv2.GaussianBlur(ref_gray, (5, 5), 0).astype(np.float32)
    frm_blur = cv2.GaussianBlur(frame_gray, (5, 5), 0).astype(np.float32)
    mad_sim = max(0.0, 1.0 - float(np.mean(np.abs(ref_blur - frm_blur))) / 128.0)

    return round(0.65 * corr + 0.35 * mad_sim, 4)


def _estimate_global_transform(
    prev_gray: np.ndarray, curr_gray: np.ndarray
) -> tuple[float, float, float, int]:
    """Return (pan_px, scale_drift, rotation_deg, inlier_count) via sparse LK flow + RANSAC."""
    pts0 = cv2.goodFeaturesToTrack(
        prev_gray,
        maxCorners=300,
        qualityLevel=0.015,
        minDistance=12,
        blockSize=5,
    )
    if pts0 is None or len(pts0) < 12:
        # Fallback for ultra-minimal low-texture scenes: FFT phase correlation for pure translation
        shift, _resp = cv2.phaseCorrelate(np.float32(prev_gray), np.float32(curr_gray))
        pan = float(math.hypot(shift[0], shift[1]))
        return pan, 0.0, 0.0, 0

    pts1, status, _err = cv2.calcOpticalFlowPyrLK(
        prev_gray, curr_gray, pts0, None, winSize=(21, 21), maxLevel=3
    )
    if pts1 is None or status is None:
        return 0.0, 0.0, 0.0, 0

    good0 = pts0[status.ravel() == 1]
    good1 = pts1[status.ravel() == 1]
    if len(good0) < 10:
        return 0.0, 0.0, 0.0, len(good0)

    matrix, inliers = cv2.estimateAffinePartial2D(
        good0, good1, method=cv2.RANSAC, ransacReprojThreshold=2.0, maxIters=500
    )
    if matrix is None:
        return 0.0, 0.0, 0.0, len(good0)

    inlier_count = int(np.sum(inliers)) if inliers is not None else len(good0)
    if inlier_count < 8:
        return 0.0, 0.0, 0.0, inlier_count

    a, b, tx = float(matrix[0, 0]), float(matrix[0, 1]), float(matrix[0, 2])
    c, d, ty = float(matrix[1, 0]), float(matrix[1, 1]), float(matrix[1, 2])
    scale_x = math.hypot(a, c)
    scale_y = math.hypot(b, d)
    scale_drift = abs(((scale_x + scale_y) / 2.0) - 1.0)
    rotation_deg = abs(math.degrees(math.atan2(c, a)))
    # Measure displacement of frame center (captures zoom-induced edge shift + translation)
    cx, cy = ANALYSIS_W / 2.0, ANALYSIS_H / 2.0
    ncx = a * cx + b * cy + tx
    ncy = c * cx + d * cy + ty
    pan_px = math.hypot(ncx - cx, ncy - cy)
    return pan_px, scale_drift, rotation_deg, inlier_count


def _detect_added_overlay_ratio(ref_gray: np.ndarray, frames_gray: list[np.ndarray]) -> float:
    """Estimate persistent crisp edges absent in the original photo (burned-in captions/watermarks)."""
    if not frames_gray:
        return 0.0
    ref_edges = cv2.dilate(_edge_map(ref_gray), np.ones((5, 5), np.uint8)) > 0
    persistent_new = np.zeros_like(ref_gray, dtype=np.float32)
    for fg in frames_gray:
        f_edges = _edge_map(fg) > 0
        new_edges = f_edges & (~ref_edges)
        persistent_new += new_edges.astype(np.float32)
    persistent_mask = persistent_new >= max(2, len(frames_gray) * 0.7)
    return round(float(np.mean(persistent_mask)), 5)


def analyze_video_metrics(
    video_path: Path,
    source_cropped_image_path: Path,
    sample_count: int = 16,
) -> dict[str, Any]:
    """Sample frames from the rendered MP4 and compute deterministic realism metrics."""
    src_bgr = cv2.imread(str(source_cropped_image_path))
    if src_bgr is None:
        raise FileNotFoundError(f"Could not read reference source image: {source_cropped_image_path}")
    src_small = _resize_analysis(src_bgr)
    src_gray = cv2.cvtColor(src_small, cv2.COLOR_BGR2GRAY)
    src_lab = cv2.cvtColor(src_small, cv2.COLOR_BGR2LAB).astype(np.float32)
    src_lab_mean = np.mean(src_lab, axis=(0, 1))

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV could not open video: {video_path}")

    try:
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total_frames < 2:
            raise RuntimeError(f"Video has too few frames ({total_frames}) for motion analysis.")
        indices = np.linspace(0, total_frames - 1, num=min(sample_count, total_frames), dtype=int)
        frames_small: list[np.ndarray] = []
        frames_gray: list[np.ndarray] = []
        for idx in indices:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(idx))
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            small = _resize_analysis(frame)
            frames_small.append(small)
            frames_gray.append(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
    finally:
        cap.release()

    if len(frames_gray) < 2:
        raise RuntimeError("Could not decode enough frames for QA inspection.")

    # Compare cumulative drift from frame 0 AND frame-to-frame step drift
    first_gray = frames_gray[0]
    max_pan_px = 0.0
    max_zoom_drift = 0.0
    max_rotation_deg = 0.0

    # Also measure cumulative pan/zoom across pairs spaced further apart to catch slow creeping pans/zooms
    for fg in frames_gray[1:]:
        pan, zoom_d, rot, _inl = _estimate_global_transform(first_gray, fg)
        max_pan_px = max(max_pan_px, pan)
        max_zoom_drift = max(max_zoom_drift, zoom_d)
        max_rotation_deg = max(max_rotation_deg, rot)

    step_diffs: list[float] = []
    luma_means: list[float] = []
    comp_sims: list[float] = []
    color_deltas: list[float] = []
    exposure_deltas: list[float] = []

    for i, (bgr, gray) in enumerate(zip(frames_small, frames_gray)):
        luma_means.append(float(np.mean(gray)))
        comp_sims.append(_composition_similarity(src_gray, gray))
        lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
        lab_mean = np.mean(lab, axis=(0, 1))
        color_deltas.append(float(np.linalg.norm(lab_mean[1:] - src_lab_mean[1:])))
        exposure_deltas.append(abs(float(lab_mean[0] - src_lab_mean[0])))
        if i > 0:
            diff = np.mean(np.abs(gray.astype(np.float32) - frames_gray[i - 1].astype(np.float32)))
            step_diffs.append(float(diff))
            step_pan, step_zoom, step_rot, _inl = _estimate_global_transform(frames_gray[i - 1], gray)
            max_pan_px = max(max_pan_px, step_pan)
            max_zoom_drift = max(max_zoom_drift, step_zoom)
            max_rotation_deg = max(max_rotation_deg, step_rot)

    mean_motion = float(np.mean(step_diffs)) if step_diffs else 0.0
    max_motion = float(np.max(step_diffs)) if step_diffs else 0.0
    median_motion = float(np.median(step_diffs)) if step_diffs else 0.0
    motion_spike_ratio = (max_motion / max(median_motion, 0.25)) if step_diffs else 1.0

    # Flicker = standard deviation + max consecutive jump in global mean luminance
    luma_jumps = [abs(luma_means[i] - luma_means[i - 1]) for i in range(1, len(luma_means))]
    flicker_score = max(luma_jumps) if luma_jumps else 0.0

    overlay_ratio = _detect_added_overlay_ratio(src_gray, frames_gray)

    return {
        "sampled_frames": len(frames_gray),
        "total_frames": total_frames,
        "max_camera_pan_px": round(max_pan_px, 3),
        "max_zoom_scale_drift": round(max_zoom_drift, 5),
        "max_rotation_deg": round(max_rotation_deg, 3),
        "min_composition_similarity": round(min(comp_sims), 4),
        "mean_composition_similarity": round(float(np.mean(comp_sims)), 4),
        "max_color_drift_delta": round(max(color_deltas), 3),
        "max_exposure_drift": round(max(exposure_deltas), 3),
        "flicker_score": round(flicker_score, 3),
        "mean_motion_score": round(mean_motion, 4),
        "max_motion_score": round(max_motion, 4),
        "motion_spike_ratio": round(motion_spike_ratio, 3),
        "persistent_new_edge_ratio": overlay_ratio,
    }
