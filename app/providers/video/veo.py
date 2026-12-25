"""Google Gemini / Veo image-to-video provider adapter."""
from __future__ import annotations

import base64
import time
from pathlib import Path
from typing import Any

import httpx

from app.providers.video.base import ProviderGenerationResult, VideoProvider
from app.schemas.agents import MotionPlan


class VeoVideoProvider(VideoProvider):
    """Calls Gemini API Veo predictLongRunning endpoint for 9:16 image-to-video generation."""

    name = "veo"

    def __init__(
        self,
        api_key: str,
        model: str = "veo-2.0-generate-001",
        poll_interval_sec: float = 10.0,
        max_wait_sec: float = 420.0,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.base_url = "https://generativelanguage.googleapis.com/v1beta"
        self.poll_interval_sec = poll_interval_sec
        self.max_wait_sec = max_wait_sec

    def generate(
        self,
        job_id: str,
        source_image_path: Path,
        motion_plan: MotionPlan,
        output_dir: Path,
        dry_run: bool = False,
    ) -> ProviderGenerationResult:
        if not self.api_key:
            return ProviderGenerationResult(
                status="failed",
                error_message="Veo provider selected but GEMINI_API_KEY is not configured.",
            )
        output_dir.mkdir(parents=True, exist_ok=True)
        suffix = source_image_path.suffix.lower()
        mime = "image/png" if suffix == ".png" else "image/jpeg"
        img_b64 = base64.b64encode(source_image_path.read_bytes()).decode("ascii")
        duration_int = int(round(max(5, min(8, motion_plan.duration_sec))))

        payload: dict[str, Any] = {
            "instances": [
                {
                    "prompt": motion_plan.prompt_text,
                    "image": {"bytesBase64Encoded": img_b64, "mimeType": mime},
                }
            ],
            "parameters": {
                "aspectRatio": "9:16",
                "negativePrompt": motion_plan.negative_prompt_text,
                "personGeneration": "dont_allow",
                "durationSeconds": duration_int,
            },
        }
        try:
            with httpx.Client(timeout=60.0) as client:
                start_resp = client.post(
                    f"{self.base_url}/models/{self.model}:predictLongRunning",
                    params={"key": self.api_key},
                    json=payload,
                )
                start_resp.raise_for_status()
                op_name = start_resp.json().get("name")
                if not op_name:
                    return ProviderGenerationResult(
                        status="failed",
                        error_message="Veo API did not return a long-running operation name.",
                    )

                deadline = time.time() + self.max_wait_sec
                while time.time() < deadline:
                    time.sleep(self.poll_interval_sec)
                    poll_resp = client.get(f"{self.base_url}/{op_name}", params={"key": self.api_key})
                    poll_resp.raise_for_status()
                    body = poll_resp.json()
                    if not body.get("done"):
                        continue
                    if body.get("error"):
                        return ProviderGenerationResult(
                            status="failed",
                            external_task_id=op_name,
                            response_metadata=body,
                            error_message=str(body["error"]),
                        )
                    samples = (
                        body.get("response", {})
                        .get("generateVideoResponse", {})
                        .get("generatedSamples", [])
                    )
                    uri = (samples[0].get("video") or {}).get("uri") if samples else None
                    if not uri:
                        return ProviderGenerationResult(
                            status="failed",
                            external_task_id=op_name,
                            response_metadata=body,
                            error_message="Veo operation completed with no video URI.",
                        )
                    dl = client.get(uri, params={"key": self.api_key}, follow_redirects=True, timeout=120.0)
                    dl.raise_for_status()
                    raw_path = output_dir / f"{job_id}_veo_raw.mp4"
                    raw_path.write_bytes(dl.content)
                    return ProviderGenerationResult(
                        status="completed",
                        raw_video_path=raw_path,
                        external_task_id=op_name,
                        response_metadata={
                            "model": self.model,
                            "api_duration_sec": duration_int,
                            "requested_duration_sec": motion_plan.duration_sec,
                        },
                    )
                return ProviderGenerationResult(
                    status="failed",
                    external_task_id=op_name,
                    error_message=f"Veo operation timed out after {self.max_wait_sec}s.",
                )
        except Exception as exc:
            return ProviderGenerationResult(status="failed", error_message=f"Veo provider error: {exc}")
