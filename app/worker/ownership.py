"""Local OS locks and durable control requests without database schema changes.

Locks coordinate processes sharing the same local database directory. They are
released by the OS on process exit. Control files are written under a short lock.
"""
from __future__ import annotations

import hashlib
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy.orm import Session

from app.config import PROJECT_ROOT


def lock_directory(db: Session) -> Path:
    url = db.get_bind().url
    if url.get_backend_name() == 'sqlite' and url.database and url.database != ':memory:':
        root = Path(url.database).resolve().parent
    else:
        digest = hashlib.sha256(url.render_as_string(hide_password=False).encode()).hexdigest()[:20]
        root = PROJECT_ROOT / 'data' / 'worker-locks' / digest
    directory = root / '.nature-worker-locks'
    directory.mkdir(parents=True, exist_ok=True)
    return directory


class FileLease:
    def __init__(self, path: Path):
        self.path = path
        self.file = None

    def acquire(self, timeout: float = 0) -> bool:
        if self.file is not None:
            raise RuntimeError('Lease already acquired')
        handle = self.path.open('a+b')
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b'0')
            handle.flush()
        deadline = time.monotonic() + timeout
        while True:
            try:
                handle.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.file = handle
                return True
            except OSError:
                if time.monotonic() >= deadline:
                    handle.close()
                    return False
                time.sleep(0.01)

    def release(self) -> None:
        if self.file is not None:
            self.file.close()  # Closing the handle releases the OS lock.
            self.file = None


def job_paths(db: Session, job_id: str) -> tuple[Path, Path, Path]:
    key = hashlib.sha256(job_id.encode()).hexdigest()[:32]
    root = lock_directory(db)
    return root / f'{key}.run', root / f'{key}.guard', root / f'{key}.control'


@contextmanager
def state_guard(path: Path) -> Iterator[None]:
    lease = FileLease(path)
    if not lease.acquire(timeout=10):
        raise TimeoutError('Timed out acquiring job state lock')
    try:
        yield
    finally:
        lease.release()


def read_control(path: Path) -> str | None:
    try:
        return path.read_text(encoding='utf-8').strip() or None
    except FileNotFoundError:
        return None


def write_control(path: Path, action: str) -> None:
    # The caller holds the job guard, so a fixed temporary name is safe.
    temporary = path.with_suffix('.tmp')
    try:
        temporary.write_text(action, encoding='utf-8')
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def clear_control(path: Path) -> None:
    path.unlink(missing_ok=True)
