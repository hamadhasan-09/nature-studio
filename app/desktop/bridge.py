"""Thread-safe Qt signal bridge between BackgroundWorkerService and PySide6 GUI."""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal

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
