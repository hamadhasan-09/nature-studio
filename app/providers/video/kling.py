"""Kling AI image-to-video provider adapter (pluggable REST client)."""
from __future__ import annotations

import base64
import time
from pathlib import Path
from typing import Any

import httpx
import jwt

from app.providers.video.base import ProviderGenerationResult, VideoProvider
from app.schemas.agents import MotionPlan


class KlingVideoProvider(VideoProvider):
    """Calls Kling AI image2video API with locked-camera settings and polls until complete."""

    name = "kling"

    def __init__(
        self,
        access_key: str,
        secret_key: str,
        api_base: str = "https://api.klingai.com",
        model_name: str = "kling-v2-master",
        poll_interval_sec: float = 8.0,
        max_wait_sec: float = 420.0,
    ) -> None:
        self.access_key = access_key
        self.secret_key = secret_key
        self.api_base = api_base.rstrip("/")
        self.model_name = model_name
        self.poll_interval_sec = poll_interval_sec
        self.max_wait_sec = max_wait_sec

    def _build_token(self) -> str:
        now = int(time.time())
        payload = {"iss": self.access_key, "exp": now + 1800, "nbf": now - 5}
        return jwt.encode(payload, self.secret_key, algorithm="HS256", headers={"typ": "JWT"})

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._build_token()}", "Content-Type": "application/json"}

    def generate(
        self,
        job_id: str,
        source_image_path: Path,
        motion_plan: MotionPlan,
        output_dir: Path,
        dry_run: bool = False,
    ) -> ProviderGenerationResult:
        if not (self.access_key and self.secret_key):
            return ProviderGenerationResult(
                status="failed",
                error_message="Kling provider selected but KLING_ACCESS_KEY / KLING_SECRET_KEY are not configured.",
            )
        output_dir.mkdir(parents=True, exist_ok=True)
        image_b64 = base64.b64encode(source_image_path.read_bytes()).decode("ascii")
        # Kling standard durations are typically 5 or 10 seconds per call; request longest supported
        api_duration = "10" if motion_plan.duration_sec >= 8 else "5"
        payload: dict[str, Any] = {
            "model_name": self.model_name,
            "mode": "pro",
            "duration": api_duration,
            "image": image_b64,
            "prompt": motion_plan.prompt_text,
            "negative_prompt": motion_plan.negative_prompt_text,
            "cfg_scale": 0.5,
            "camera_control": {"type": "simple", "config": {"horizontal": 0, "vertical": 0, "pan": 0, "tilt": 0, "roll": 0, "zoom": 0}},
        }
        try:
            with httpx.Client(timeout=60.0) as client:
                create_resp = client.post(
                    f"{self.api_base}/v1/videos/image2video",
                    headers=self._headers(),
                    json=payload,
                )
                create_resp.raise_for_status()
                create_body = create_resp.json()
                task_id = (create_body.get("data") or {}).get("task_id")
                if not task_id:
                    return ProviderGenerationResult(
                        status="failed",
                        response_metadata=create_body,
                        error_message="Kling API did not return a task_id.",
                    )

                deadline = time.time() + self.max_wait_sec
                while time.time() < deadline:
                    time.sleep(self.poll_interval_sec)
                    poll_resp = client.get(
                        f"{self.api_base}/v1/videos/image2video/{task_id}",
                        headers=self._headers(),
                    )
                    poll_resp.raise_for_status()
                    poll_body = poll_resp.json()
                    data = poll_body.get("data") or {}
                    task_status = data.get("task_status")
                    if task_status == "succeed":
                        videos = (data.get("task_result") or {}).get("videos") or []
                        video_url = videos[0].get("url") if videos else None
                        if not video_url:
                            return ProviderGenerationResult(
                                status="failed",
                                external_task_id=task_id,
                                response_metadata=poll_body,
                                error_message="Kling task succeeded but returned no video URL.",
                            )
                        raw_path = output_dir / f"{job_id}_kling_raw.mp4"
                        dl = client.get(video_url, timeout=120.0)
                        dl.raise_for_status()
                        raw_path.write_bytes(dl.content)
                        return ProviderGenerationResult(
                            status="completed",
                            raw_video_path=raw_path,
                            external_task_id=task_id,
                            response_metadata={
                                "requested_duration_sec": motion_plan.duration_sec,
                                "kling_duration_arg": api_duration,
                                "note": (
                                    "Kling returned native clip length; configure extension/model upgrade "
                                    "if strict 10-15s native duration is required."
                                ),
                            },
                        )
                    if task_status == "failed":
                        return ProviderGenerationResult(
                            status="failed",
                            external_task_id=task_id,
                            response_metadata=poll_body,
                            error_message=data.get("task_status_msg") or "Kling generation failed.",
                        )
                return ProviderGenerationResult(
                    status="failed",
                    external_task_id=task_id,
                    error_message=f"Kling task {task_id} timed out after {self.max_wait_sec}s.",
                )
        except Exception as exc:
            return ProviderGenerationResult(status="failed", error_message=f"Kling provider error: {exc}")
