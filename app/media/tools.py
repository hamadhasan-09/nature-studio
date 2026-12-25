"""Locate optional portable media tools before consulting the Windows PATH."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from app.config import PROJECT_ROOT, RESOURCE_ROOT


def find_media_tool(name: str) -> str | None:
    if name not in ("ffmpeg", "ffprobe"):
        raise ValueError("Unknown media tool.")
    filename = name + (".exe" if os.name == "nt" else "")
    roots = []
    if os.environ.get("NATURE_STUDIO_FFMPEG_DIR"):
        roots.append(Path(os.environ["NATURE_STUDIO_FFMPEG_DIR"]))
    roots.extend((PROJECT_ROOT / "tools", RESOURCE_ROOT / "tools"))
    for root in roots:
        candidate = root / filename
        if candidate.is_file():
            return str(candidate.resolve())
    return shutil.which(name)
