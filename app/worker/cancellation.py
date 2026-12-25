"""Cooperative cancellation for a workflow and its child media processes."""
from __future__ import annotations

import subprocess
from contextlib import contextmanager
from contextvars import ContextVar
from collections.abc import Callable, Iterator
from typing import Any


class WorkInterrupted(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


_cancel_reason: ContextVar[Callable[[], str | None] | None] = ContextVar('cancel_reason', default=None)


@contextmanager
def cancellation_scope(check: Callable[[], str | None]) -> Iterator[None]:
    token = _cancel_reason.set(check)
    try:
        yield
    finally:
        _cancel_reason.reset(token)


def check_cancelled() -> None:
    check = _cancel_reason.get()
    reason = check() if check else None
    if reason:
        raise WorkInterrupted(reason)


def run_media_process(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
    """Drain pipes while polling cancellation; always reap the child on interruption."""
    check_cancelled()
    capture = kwargs.pop('capture_output', False)
    check = kwargs.pop('check', False)
    if capture:
        kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with subprocess.Popen(args, **kwargs) as proc:
        try:
            while True:
                try:
                    stdout, stderr = proc.communicate(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    check_cancelled()
            check_cancelled()
        except BaseException:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.communicate(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate()
            raise
        result = subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)
        if check:
            result.check_returncode()
        return result
