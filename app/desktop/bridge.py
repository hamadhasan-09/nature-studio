"""Thread-safe Qt signal bridge between BackgroundWorkerService and PySide6 GUI."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Lock

from PySide6.QtCore import QObject, Signal, Slot

from app.worker.service import BackgroundWorkerService, WorkerSnapshot


class WorkerBridge(QObject):
    snapshot_updated = Signal(object)  # WorkerSnapshot
    notification_requested = Signal(str, str)  # title, message

    def __init__(self, worker: BackgroundWorkerService, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.worker = worker
        self.worker._on_snapshot = self._forward_snapshot
        self.worker._on_notification = self._forward_notification

    def _forward_snapshot(self, snap: WorkerSnapshot) -> None:
        self.snapshot_updated.emit(snap)

    def _forward_notification(self, title: str, message: str) -> None:
        self.notification_requested.emit(title, message)


class DesktopTaskRunner(QObject):
    """Run desktop actions off the Qt thread and deliver results to Qt slots."""

    completed = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix='NatureStudioAction')
        self._controls = ThreadPoolExecutor(max_workers=1, thread_name_prefix='NatureStudioControl')
        self._lock = Lock()
        self._pending = set()
        self._closing = False
        self.completed.connect(self._deliver)

    def submit(self, operation, on_success, on_error, *, control: bool = False) -> None:
        with self._lock:
            if self._closing:
                return
            future = (self._controls if control else self._pool).submit(operation)
            self._pending.add(future)

        def finished(done):
            with self._lock:
                self._pending.discard(done)
                closing = self._closing
            if not closing:
                try:
                    result = done.result()
                except Exception as exc:
                    self.completed.emit((on_error, str(exc)))
                else:
                    self.completed.emit((on_success, result))

        future.add_done_callback(finished)

    @Slot(object)
    def _deliver(self, payload) -> None:
        if not self._closing:
            callback, value = payload
            callback(value)

    def begin_shutdown(self) -> None:
        with self._lock:
            self._closing = True
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._controls.shutdown(wait=False, cancel_futures=True)

    def is_idle(self) -> bool:
        with self._lock:
            return not self._pending
