"""Manual drop-in video provider (+ explicit static dry-run fixture mode for testing)."""
from __future__ import annotations

import shutil
from pathlib import Path

from app.media.ffmpeg_ops import build_static_test_fixture_video
from app.providers.video.base import ProviderGenerationResult, VideoProvider
from app.schemas.agents import MotionPlan
from app.services.flow_handoff import FLOW_URL


class ManualDropInProvider(VideoProvider):
    """Accepts clips dropped into manual_clips_dir as `<job_id>.mp4` or uploaded via dashboard.

    When dry_run=True and allow_dry_run_fixtures=True, creates a clearly flagged stationary
    test-fixture MP4 so the full orchestrator & QA pipeline can be verified at zero API cost.
    """

    name = "manual"

    def __init__(self, dropin_dir: Path, allow_dry_run_fixtures: bool = True) -> None:
        self.dropin_dir = dropin_dir
        self.allow_dry_run_fixtures = allow_dry_run_fixtures

    def _find_dropin_file(self, job_id: str) -> Path | None:
        self.dropin_dir.mkdir(parents=True, exist_ok=True)
        for ext in (".mp4", ".mov", ".mkv", ".webm"):
            candidate = self.dropin_dir / f"{job_id}{ext}"
            if candidate.exists() and candidate.is_file():
                return candidate
        return None

    def generate(
        self,
        job_id: str,
        source_image_path: Path,
        motion_plan: MotionPlan,
        output_dir: Path,
        dry_run: bool = False,
    ) -> ProviderGenerationResult:
        output_dir.mkdir(parents=True, exist_ok=True)
        dropin = self._find_dropin_file(job_id)
        if dropin is not None:
            raw_path = output_dir / f"{job_id}_manual_raw{dropin.suffix.lower()}"
            shutil.copy2(dropin, raw_path)
            return ProviderGenerationResult(
                status="completed",
                raw_video_path=raw_path,
                external_task_id=f"dropin:{dropin.name}",
                is_synthetic_test_fixture=False,
                response_metadata={"source_dropin_file": str(dropin)},
            )

        if dry_run and self.allow_dry_run_fixtures:
            raw_path = output_dir / f"{job_id}_dryrun_static_fixture.mp4"
            build_static_test_fixture_video(
                cropped_source_image=source_image_path,
                output_path=raw_path,
                duration_sec=motion_plan.duration_sec,
            )
            return ProviderGenerationResult(
                status="completed",
                raw_video_path=raw_path,
                external_task_id=f"dry_run_fixture:{job_id}",
                is_synthetic_test_fixture=True,
                response_metadata={
                    "warning": (
                        "Synthetic static test-fixture MP4 generated strictly for dry-run "
                        "pipeline verification — NOT real animated footage."
                    )
                },
            )

        return ProviderGenerationResult(
            status="awaiting_dropin",
            response_metadata={
                "expected_path": str(self.dropin_dir / f"{job_id}.mp4"),
                "instruction": (
                    f"Generate a locked-camera 9:16 10-15s clip using the MotionPlan prompt and "
                    f"upload it in the dashboard or drop it at {self.dropin_dir / f'{job_id}.mp4'}."
                ),
            },
        )


class GoogleFlowManualProvider(ManualDropInProvider):
    """Manual-assisted Google Flow provider (NO unofficial APIs, NO paid video API calls).

    Prepares a clean handoff package (cropped 9:16 source photo path, locked-camera MotionPlan
    prompt for one-click copy into Google Flow UI, and expected drop-in clip path).
    When the user exports the clip from Google Flow and imports/drops it into manual_clips_dir
    as `<job_id>.mp4`, the studio automatically normalizes it to 1080x1920 30fps and runs QA.
    """

    name = "google_flow"

    def generate(
        self,
        job_id: str,
        source_image_path: Path,
        motion_plan: MotionPlan,
        output_dir: Path,
        dry_run: bool = False,
        *,
        handoff: dict | None = None,
        clip_path: Path | None = None,
    ) -> ProviderGenerationResult:
        output_dir.mkdir(parents=True, exist_ok=True)
        expected = self.dropin_dir / f'{job_id}.mp4'
        metadata = {
                "provider_mode": "manual_assisted_google_flow",
                "uses_unofficial_api": False,
                "paid_api_called": False,
                "expected_path": str(expected),
                "source_image_path": str(source_image_path),
                "flow_url": FLOW_URL,
                "prompt_text": motion_plan.prompt_text,
                "negative_prompt_text": motion_plan.negative_prompt_text,
                "handoff": handoff,
                "instruction": (
                    "Open Google Flow manually, upload the 9:16 source image, paste the MotionPlan "
                    f"prompt (locked camera, no zoom/pan/text), download the 10-15s clip, and "
                    f"import it here (or drop it at {expected})."
                ),
        }
        if clip_path is not None:
            raw = output_dir / f'{job_id}_flow_raw{clip_path.suffix.lower()}'
            shutil.copy2(clip_path, raw)
            return ProviderGenerationResult(status='completed', raw_video_path=raw,
                external_task_id=f'flow:{job_id}', response_metadata=metadata)
        if dry_run and self.allow_dry_run_fixtures:
            raw = output_dir / f'{job_id}_dryrun_static_fixture.mp4'
            build_static_test_fixture_video(source_image_path, raw, duration_sec=motion_plan.duration_sec)
            metadata['warning'] = 'Synthetic static test fixture. Do not publish.'
            return ProviderGenerationResult(status='completed', raw_video_path=raw,
                external_task_id=f'dry_run_fixture:{job_id}', is_synthetic_test_fixture=True,
                response_metadata=metadata)
        return ProviderGenerationResult(status='awaiting_dropin', response_metadata=metadata)
