"""Local-only checks for the portable build. Results are written to a requested file."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from app.config import PROJECT_ROOT, RESOURCE_ROOT, get_settings, get_studio_config
from app.db.session import get_engine, init_db
from app.media.tools import find_media_tool


def run_diagnostics(output: Path) -> int:
    result = {"home": str(PROJECT_ROOT), "resources": str(RESOURCE_ROOT), "checks": {}}
    checks = result["checks"]
    try:
        import cv2
        import numpy
        import PySide6
        checks["dependencies"] = {"qt": PySide6.__version__, "opencv": cv2.__version__, "numpy": numpy.__version__}
        get_settings().ensure_local_dirs()
        checks["categories"] = len(get_studio_config().categories)
        init_db()
        with get_engine().connect() as connection:
            checks["database"] = connection.exec_driver_sql("PRAGMA integrity_check").scalar()
            checks["revision"] = connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar()
        for name in ("ffmpeg", "ffprobe"):
            tool = find_media_tool(name)
            if not tool:
                raise RuntimeError(f"{name} is unavailable. Install FFmpeg or place both tools in the data home's tools folder.")
            process = subprocess.run([tool, "-version"], capture_output=True, text=True, timeout=15, check=True)
            checks[name] = process.stdout.splitlines()[0]
        result["ok"] = True
    except Exception as exc:
        result["ok"] = False
        result["error"] = str(exc)
    finally:
        get_engine().dispose()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return 0 if result["ok"] else 1
