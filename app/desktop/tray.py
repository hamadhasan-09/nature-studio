"""System tray icon and menu allowing background worker operation while window is closed."""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Slot
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from app.worker.service import WorkerSnapshot


class StudioTrayIcon(QSystemTrayIcon):
    def __init__(
        self,
        icon: QIcon,
        on_open: Callable[[], None],
        on_toggle_pause: Callable[[], None],
        on_stop_worker: Callable[[], None],
        on_open_approvals: Callable[[], None],
        on_quit: Callable[[], None],
        parent=None,
    ) -> None:
        super().__init__(icon, parent)
        self.setToolTip("Nature Studio — Background Worker")

        self._menu = QMenu()
        self.action_open = QAction("Open Nature Studio", self._menu)
        self.action_open.triggered.connect(on_open)
        self._menu.addAction(self.action_open)

        self.action_approvals = QAction("Pending Approvals", self._menu)
        self.action_approvals.triggered.connect(on_open_approvals)
        self._menu.addAction(self.action_approvals)

        self._menu.addSeparator()

        self.action_status = QAction("Worker: starting…", self._menu)
        self.action_status.setEnabled(False)
        self._menu.addAction(self.action_status)

        self.action_toggle_pause = QAction("Pause Worker", self._menu)
        self.action_toggle_pause.triggered.connect(on_toggle_pause)
        self._menu.addAction(self.action_toggle_pause)

        self.action_stop_worker = QAction("Stop Worker", self._menu)
        self.action_stop_worker.triggered.connect(on_stop_worker)
        self._menu.addAction(self.action_stop_worker)

        self._menu.addSeparator()

        self.action_quit = QAction("Quit Studio (Stop All)", self._menu)
        self.action_quit.triggered.connect(on_quit)
        self._menu.addAction(self.action_quit)

        self.setContextMenu(self._menu)
        self.activated.connect(self._on_activated)
        self._on_open = on_open

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._on_open()

    @Slot(object)
    def update_from_snapshot(self, snap: WorkerSnapshot) -> None:
        label = f"Worker: {snap.state}"
        if snap.active_job_title:
            label += f" ({snap.active_job_title[:24]})"
        self.action_status.setText(label)
        self.action_approvals.setText(
            f"Pending Approvals ({snap.awaiting_approval_count + snap.pending_source_count})"
        )
        if snap.state == "running":
            self.action_toggle_pause.setText("Pause Worker")
            self.action_toggle_pause.setEnabled(True)
            self.action_stop_worker.setEnabled(True)
        elif snap.state == "paused":
            self.action_toggle_pause.setText("Resume Worker")
            self.action_toggle_pause.setEnabled(True)
            self.action_stop_worker.setEnabled(True)
        elif snap.state == 'stopping':
            self.action_toggle_pause.setEnabled(False)
            self.action_stop_worker.setEnabled(False)
        else:
            self.action_toggle_pause.setText("Start Worker")
            self.action_toggle_pause.setEnabled(True)
            self.action_stop_worker.setEnabled(False)
        self.setToolTip(f"Nature Studio — {label}")

    @Slot(str, str)
    def show_notification(self, title: str, message: str) -> None:
        if self.isVisible():
            self.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, 6000)
