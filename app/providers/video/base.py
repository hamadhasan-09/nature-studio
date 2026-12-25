"""Pluggable image-to-video provider interface."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from app.schemas.agents import MotionPlan


@dataclass
class ProviderGenerationResult:
    status: Literal["completed", "awaiting_dropin", "failed"]
    raw_video_path: Path | None = None
    external_task_id: str | None = None
    is_synthetic_test_fixture: bool = False
    response_metadata: dict[str, Any] = field(default_factory=dict)
    error_message: str | None = None


class VideoProvider(ABC):
    name: str

    @abstractmethod
    def generate(
        self,
        job_id: str,
        source_image_path: Path,
        motion_plan: MotionPlan,
        output_dir: Path,
        dry_run: bool = False,
    ) -> ProviderGenerationResult:
        """Generate or acquire a raw vertical animated nature video from the source photo."""
