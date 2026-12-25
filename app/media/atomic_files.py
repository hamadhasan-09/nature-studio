"""Publish completed files with an atomic rename on the destination volume."""
from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app.worker.cancellation import check_cancelled


@contextmanager
def atomic_output(destination: Path) -> Iterator[Path]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Keep temporary names short for Windows paths containing job UUIDs.
    temporary = destination.with_name(f'.{uuid.uuid4().hex[:12]}.partial{destination.suffix}')
    try:
        yield temporary
        check_cancelled()
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
