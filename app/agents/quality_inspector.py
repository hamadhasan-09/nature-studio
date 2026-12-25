"""Agent 4: Quality Inspector Agent — deterministic CV/FFprobe QA + optional Gemini VLM review."""
from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from app.config import Settings, StudioYamlConfig
from app.db.models import VideoGeneration
from app.media.cv_inspector import analyze_video_metrics
from app.media.ffmpeg_ops import extract_sample_frames, probe_video
from app.providers.llm.gemini_client import GeminiVisionClient
from app.schemas.agents import QACheckResult, QualityDefect, QualityReport
from app.schemas.domain import RecommendedAction
from app.storage.base import ObjectStorage


class QualityInspectorAgent:
    """Reviews generated videos for camera motion, zooming, effects, distortions, and scene drift."""

    name = "quality_inspector"

    def __init__(self, settings: Settings, studio_cfg: StudioYamlConfig, storage: ObjectStorage) -> None:
        self.settings = settings
        self.studio_cfg = studio_cfg
        self.storage = storage

    def _optional_vlm_review(self, source_img: Path, frames: list[Path]) -> dict[str, Any] | None:
        if not self.settings.gemini_api_key or not frames:
            return None
        try:
            client = GeminiVisionClient(self.settings.gemini_api_key, self.settings.gemini_model)
            prompt = """
Compare frame 0 (the approved real photograph) against subsequent frames sampled from an animated nature video.
Return ONLY JSON with keys:
- "looks_authentic_nature_footage": boolean
- "camera_appears_stationary": boolean
- "unwanted_text_or_watermark_detected": boolean
- "unwanted_filter_or_effects_detected": boolean
- "artificial_morphing_or_distortion_detected": boolean
- "scene_matches_original_photo": boolean
- "issues": array of short strings
- "confidence": number 0.0 to 1.0
"""
            return client.generate_json_from_images(prompt.strip(), [source_img] + frames[:4], temperature=0.1)
        except Exception as exc:
            return {"error": str(exc)}

    def run(
        self,
        vg: VideoGeneration,
        cropped_source_key: str,
        use_vision: bool = True,
    ) -> QualityReport:
        if not vg.normalized_storage_key:
            raise ValueError(f"VideoGeneration {vg.id} has no normalized video to inspect.")

        spec = self.studio_cfg.video_spec
        th = self.studio_cfg.qa_thresholds
        checks: list[QACheckResult] = []
        defects: list[QualityDefect] = []

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            video_path = self.storage.get_to_path(vg.normalized_storage_key, tmp_dir / "video.mp4")
            src_img = self.storage.get_to_path(cropped_source_key, tmp_dir / "source_9x16.jpg")

            info = probe_video(video_path)
            metrics = analyze_video_metrics(video_path, src_img)
            sample_frames = extract_sample_frames(video_path, tmp_dir / "frames", count=5)
            vlm_review = self._optional_vlm_review(src_img, sample_frames) if use_vision else None

        # 1. Hard technical specification checks
        res_ok = info["width"] == spec.width and info["height"] == spec.height
        checks.append(QACheckResult(
            name="resolution_9x16",
            passed=res_ok,
            measured=f"{info['width']}x{info['height']}",
            threshold=f"{spec.width}x{spec.height}",
            details="Output must match exact 9:16 1080x1920 vertical specification.",
        ))
        if not res_ok:
            defects.append(QualityDefect(code="bad_resolution", severity="critical", description=f"Got {info['width']}x{info['height']} instead of {spec.width}x{spec.height}."))

        fps_ok = abs(info["fps"] - spec.fps) <= 0.5
        checks.append(QACheckResult(
            name="frame_rate",
            passed=fps_ok,
            measured=info["fps"],
            threshold=f"{spec.fps} fps (±0.5)",
            details="Consistent frame rate required for smooth playback.",
        ))
        if not fps_ok:
            defects.append(QualityDefect(code="bad_fps", severity="major", description=f"Got {info['fps']} fps instead of {spec.fps}."))

        dur_ok = spec.min_duration_sec - 0.15 <= info["duration_sec"] <= spec.max_duration_sec + 0.15
        checks.append(QACheckResult(
            name="duration_range",
            passed=dur_ok,
            measured=info["duration_sec"],
            threshold=f"{spec.min_duration_sec}s - {spec.max_duration_sec}s",
            details="Video duration must be 10-15 seconds.",
        ))
        if not dur_ok:
            defects.append(QualityDefect(code="bad_duration", severity="major", description=f"Duration {info['duration_sec']}s is outside 10-15s spec."))

        # 2. Hard camera-lock checks (pan, zoom, rotation)
        pan_ok = metrics["max_camera_pan_px"] <= th.max_camera_pan_px
        checks.append(QACheckResult(
            name="camera_stationary_pan",
            passed=pan_ok,
            measured=metrics["max_camera_pan_px"],
            threshold=f"<= {th.max_camera_pan_px} px",
            details="Measures dominant global camera pan/tilt across frames (360x640 analysis scale).",
        ))
        if not pan_ok:
            defects.append(QualityDefect(code="camera_pan_detected", severity="critical", description=f"Global camera translation {metrics['max_camera_pan_px']}px exceeds {th.max_camera_pan_px}px limit."))

        zoom_ok = metrics["max_zoom_scale_drift"] <= th.max_zoom_scale_drift
        checks.append(QACheckResult(
            name="camera_stationary_zoom",
            passed=zoom_ok,
            measured=metrics["max_zoom_scale_drift"],
            threshold=f"<= {th.max_zoom_scale_drift}",
            details="Measures global zoom/scale drift relative to frame 0.",
        ))
        if not zoom_ok:
            defects.append(QualityDefect(code="camera_zoom_detected", severity="critical", description=f"Zoom/scale drift {metrics['max_zoom_scale_drift']} exceeds {th.max_zoom_scale_drift} limit."))

        rot_ok = metrics["max_rotation_deg"] <= th.max_rotation_deg
        checks.append(QACheckResult(
            name="camera_stationary_rotation",
            passed=rot_ok,
            measured=metrics["max_rotation_deg"],
            threshold=f"<= {th.max_rotation_deg} deg",
            details="Measures global horizon tilt / Dutch-angle drift.",
        ))
        if not rot_ok:
            defects.append(QualityDefect(code="camera_rotation_detected", severity="major", description=f"Rotation drift {metrics['max_rotation_deg']} deg exceeds limit."))

        # 3. Composition, color, exposure preservation relative to approved source photo
        comp_ok = metrics["min_composition_similarity"] >= th.min_composition_similarity
        checks.append(QACheckResult(
            name="source_composition_preserved",
            passed=comp_ok,
            measured=metrics["min_composition_similarity"],
            threshold=f">= {th.min_composition_similarity}",
            details="Structural & luminance similarity to the approved 9:16 source photo crop.",
        ))
        if not comp_ok:
            defects.append(QualityDefect(code="scene_changed", severity="critical", description=f"Minimum composition similarity {metrics['min_composition_similarity']} dropped below {th.min_composition_similarity}."))

        color_ok = metrics["max_color_drift_delta"] <= th.max_color_drift_delta and metrics["max_exposure_drift"] <= th.max_exposure_drift
        checks.append(QACheckResult(
            name="no_filter_or_grade_shift",
            passed=color_ok,
            measured=f"chroma={metrics['max_color_drift_delta']}, luma={metrics['max_exposure_drift']}",
            threshold=f"chroma <= {th.max_color_drift_delta}, luma <= {th.max_exposure_drift}",
            details="Checks for unwanted filters, artificial grading, or lighting shifts.",
        ))
        if not color_ok:
            defects.append(QualityDefect(code="color_or_exposure_shift", severity="major", description="Color/exposure drifted significantly from the original photo."))

        # 4. Flicker & unnatural motion spikes
        flicker_ok = metrics["flicker_score"] <= th.max_flicker_score
        checks.append(QACheckResult(
            name="no_strobe_flicker",
            passed=flicker_ok,
            measured=metrics["flicker_score"],
            threshold=f"<= {th.max_flicker_score}",
            details="Detects artificial frame-to-frame exposure strobe or AI flicker.",
        ))
        if not flicker_ok:
            defects.append(QualityDefect(code="flicker_detected", severity="major", description=f"Luminance jump {metrics['flicker_score']} exceeded limit."))

        motion_val = metrics["mean_motion_score"]
        too_high = motion_val > th.max_mean_motion_score or metrics["motion_spike_ratio"] > th.max_motion_spike_ratio
        if too_high:
            checks.append(QACheckResult(
                name="natural_motion_range",
                passed=False,
                severity="hard",
                measured=f"mean={motion_val}, spike={metrics['motion_spike_ratio']}",
                threshold=f"mean <= {th.max_mean_motion_score}, spike <= {th.max_motion_spike_ratio}",
                details="Motion is too aggressive or contains sudden jumps/cuts.",
            ))
            defects.append(QualityDefect(code="excessive_or_spiky_motion", severity="major", description="Detected exaggerated movement or abrupt transitions/cuts."))
        elif motion_val < th.min_mean_motion_score and not vg.is_synthetic_test_fixture:
            checks.append(QACheckResult(
                name="natural_motion_range",
                passed=False,
                severity="warning",
                measured=motion_val,
                threshold=f">= {th.min_mean_motion_score}",
                details="Clip appears nearly static; verify natural subtle movement is actually visible.",
            ))
            defects.append(QualityDefect(code="near_static_clip", severity="minor", description="Very low pixel motion detected; confirm environment visibly moves."))
        else:
            checks.append(QACheckResult(
                name="natural_motion_range",
                passed=True,
                severity="warning" if vg.is_synthetic_test_fixture else "hard",
                measured=motion_val,
                threshold=f"{th.min_mean_motion_score} - {th.max_mean_motion_score}",
                details="Static test fixture allowed during dry_run verification." if vg.is_synthetic_test_fixture else "Subtle natural motion intensity within target band.",
            ))

        # 5. Burned-in text/caption/watermark edge check
        overlay_ok = metrics["persistent_new_edge_ratio"] <= 0.015
        checks.append(QACheckResult(
            name="no_added_text_or_overlay",
            passed=overlay_ok,
            measured=metrics["persistent_new_edge_ratio"],
            threshold="<= 0.015",
            details="Detects persistent crisp new edges absent from source photo (text, watermarks, borders).",
        ))
        if not overlay_ok:
            defects.append(QualityDefect(code="persistent_overlay_edges", severity="major", description="New persistent sharp edges detected relative to source photo."))

        # 6. Optional VLM visual realism review
        inspector_backend = "cv_deterministic"
        if isinstance(vlm_review, dict) and "error" not in vlm_review and vlm_review:
            inspector_backend = "cv_deterministic+gemini_vlm"
            vlm_ok = (
                bool(vlm_review.get("looks_authentic_nature_footage", True))
                and bool(vlm_review.get("camera_appears_stationary", True))
                and not bool(vlm_review.get("unwanted_text_or_watermark_detected", False))
                and not bool(vlm_review.get("artificial_morphing_or_distortion_detected", False))
                and bool(vlm_review.get("scene_matches_original_photo", True))
            )
            checks.append(QACheckResult(
                name="vlm_realism_review",
                passed=vlm_ok,
                severity="hard",
                measured=vlm_ok,
                threshold="true",
                details="; ".join(str(x) for x in vlm_review.get("issues", [])) or "No visual defects reported by VLM.",
            ))
            if not vlm_ok:
                defects.append(QualityDefect(
                    code="vlm_visual_defect",
                    severity="critical",
                    description="Multimodal review flagged: " + ", ".join(str(x) for x in vlm_review.get("issues", ["visual anomaly"])),
                ))

        hard_checks = [c for c in checks if c.severity == "hard"]
        passed_hard = sum(1 for c in hard_checks if c.passed)
        score = round((passed_hard / max(1, len(hard_checks))) * 100.0, 1)
        all_hard_passed = all(c.passed for c in hard_checks)
        passed = all_hard_passed and score >= th.min_pass_score

        if passed:
            action = RecommendedAction.APPROVE_READY
            summary = f"Passed all {len(hard_checks)} hard QA checks (score {score}/100). Ready for human approval."
        elif any(d.code in ("camera_pan_detected", "camera_zoom_detected", "excessive_or_spiky_motion", "flicker_detected", "scene_changed") for d in defects):
            action = RecommendedAction.RETRY_GENERATION
            summary = f"Failed QA (score {score}/100): {', '.join(d.code for d in defects)}. Retry generation recommended."
        else:
            action = RecommendedAction.MANUAL_REVIEW
            summary = f"QA requires review (score {score}/100): {', '.join(d.code for d in defects)}."

        return QualityReport(
            inspector_backend=inspector_backend,
            video_generation_id=vg.id,
            passed=passed,
            overall_score=score,
            recommended_action=action,
            checks=checks,
            defects=defects,
            metrics=metrics,
            vlm_review=vlm_review,
            is_synthetic_test_fixture=vg.is_synthetic_test_fixture,
            summary=summary,
        )
