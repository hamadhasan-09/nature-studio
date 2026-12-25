"""Native Windows desktop launcher for AI Nature Content Production Studio.

Usage:
    python desktop_app.py              # Opens window + starts background worker + system tray
    python desktop_app.py --minimized  # Starts minimized to system tray (used by Windows startup)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from app.config import get_settings
from app.db.session import init_db
from app.desktop.bridge import WorkerBridge
from app.desktop.main_window import NatureStudioWindow
from app.desktop.theme import DARK_QSS, create_studio_icon
from app.desktop.tray import StudioTrayIcon
from app.worker.service import BackgroundWorkerService

INSTANCE_SERVER_NAME = "NatureStudioDesktopInstance"


def _notify_existing_instance() -> bool:
    """Return True if another instance is already running (and ask it to raise its window)."""
    sock = QLocalSocket()
    sock.connectToServer(INSTANCE_SERVER_NAME)
    if sock.waitForConnected(250):
        sock.write(b"SHOW\n")
        sock.flush()
        sock.waitForBytesWritten(250)
        sock.disconnectFromServer()
        return True
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Nature Studio Desktop Application")
    parser.add_argument("--minimized", action="store_true", help="Start minimized to the system tray.")
    args = parser.parse_args(argv)

    settings = get_settings()
    settings.ensure_local_dirs()
    init_db()

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Nature Studio")
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(DARK_QSS)
    icon = create_studio_icon()
    app.setWindowIcon(icon)

    if _notify_existing_instance():
        return 0

    QLocalServer.removeServer(INSTANCE_SERVER_NAME)
    ipc_server = QLocalServer()
    ipc_server.listen(INSTANCE_SERVER_NAME)

    worker = BackgroundWorkerService(poll_interval_sec=1.5)
    bridge = WorkerBridge(worker)

    def explicit_quit() -> None:
        window.prepare_for_quit()
        worker.request_stop()
        def finish_shutdown() -> None:
            if worker.is_alive() or not window.tasks.is_idle():
                QTimer.singleShot(100, finish_shutdown)
                return
            worker.stop(timeout_sec=0)
            tray.hide()
            ipc_server.close()
            app.quit()
        QTimer.singleShot(0, finish_shutdown)

    window = NatureStudioWindow(worker, on_explicit_quit=explicit_quit)

    def show_window() -> None:
        window.showNormal()
        window.raise_()
        window.activateWindow()

    def open_approvals() -> None:
        window.tabs.setCurrentIndex(0)
        show_window()

    def toggle_pause() -> None:
        snap = worker.get_snapshot()
        if snap.state == "running":
            worker.pause()
        elif snap.state == "paused":
            worker.resume()
        else:
            worker.start()

    tray = StudioTrayIcon(
        icon=icon,
        on_open=show_window,
        on_toggle_pause=toggle_pause,
        on_stop_worker=worker.request_stop,
        on_open_approvals=open_approvals,
        on_quit=explicit_quit,
    )

    bridge.snapshot_updated.connect(window.apply_worker_snapshot)
    bridge.snapshot_updated.connect(tray.update_from_snapshot)
    bridge.notification_requested.connect(
        lambda title, msg: tray.showMessage(title, msg, QSystemTrayIcon.MessageIcon.Information, 6000)
    )

    def on_new_ipc_connection() -> None:
        conn = ipc_server.nextPendingConnection()
        if conn:
            conn.readyRead.connect(lambda: (show_window(), conn.disconnectFromServer()))

    ipc_server.newConnection.connect(on_new_ipc_connection)

    if QSystemTrayIcon.isSystemTrayAvailable():
        tray.show()

    worker.start()

    if not args.minimized:
        window.show()
    elif QSystemTrayIcon.isSystemTrayAvailable():
        tray.showMessage(
            "Nature Studio",
            "Running in the system tray. Background worker active.",
            QSystemTrayIcon.MessageIcon.Information,
            3000,
        )

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
