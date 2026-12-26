"""Native Windows desktop launcher. Use --minimized for startup."""
from __future__ import annotations

import argparse
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

from app.config import get_settings
from app.db.session import init_db
from app.desktop.bridge import WorkerBridge
from app.desktop.instance import DesktopInstance
from app.desktop.callback_server import LocalCallbackServer
from app.desktop.main_window import NatureStudioWindow
from app.desktop.theme import DARK_QSS, create_studio_icon
from app.desktop.tray import StudioTrayIcon
from app.worker.service import BackgroundWorkerService


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Nature Studio Desktop Application')
    parser.add_argument('--minimized', action='store_true', help='Start in the system tray when available.')
    args = parser.parse_args(argv)

    app = QApplication(sys.argv[:1])
    app.setApplicationName('Nature Studio')
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(DARK_QSS)
    app.setWindowIcon(create_studio_icon())
    instance = DesktopInstance()
    try:
        if not instance.acquire():
            return 0
    except Exception as exc:
        instance.close()
        QMessageBox.critical(None, 'Nature Studio could not start', str(exc))
        return 1

    worker = BackgroundWorkerService(poll_interval_sec=1.5)
    callback_server = LocalCallbackServer(get_settings())
    callback_ready = callback_server.start()
    bridge = WorkerBridge(worker)
    quitting = False

    def explicit_quit() -> None:
        nonlocal quitting
        if quitting:
            return
        quitting = True
        window.prepare_for_quit()
        worker.request_stop()
        window.status_bar.showMessage('Stopping background work safely...')
        def finish_shutdown() -> None:
            if worker.is_alive() or not window.tasks.is_idle():
                QTimer.singleShot(100, finish_shutdown)
                return
            worker.stop(timeout_sec=0)
            callback_server.stop()
            tray.hide()
            instance.close()
            app.quit()
        QTimer.singleShot(0, finish_shutdown)

    window = NatureStudioWindow(worker, on_explicit_quit=explicit_quit, defer_refresh=True,
                                oauth_callback_ready=callback_ready,
                                oauth_callback_error=callback_server.error)
    window.show_initializing()

    def show_window() -> None:
        window.showNormal()
        window.raise_()
        window.activateWindow()
        window.refresh_all()

    def open_approvals() -> None:
        window.tabs.setCurrentIndex(0)
        show_window()

    def toggle_pause() -> None:
        state = worker.get_snapshot().state
        if state == 'running':
            worker.pause()
        elif state == 'paused':
            worker.resume()
        elif state == 'stopped':
            worker.start()

    tray = StudioTrayIcon(
        icon=create_studio_icon(), on_open=show_window, on_toggle_pause=toggle_pause,
        on_stop_worker=worker.request_stop, on_open_approvals=open_approvals, on_quit=explicit_quit,
    )
    window.set_worker_menu(tray.contextMenu())
    bridge.snapshot_updated.connect(window.apply_worker_snapshot)
    bridge.snapshot_updated.connect(tray.update_from_snapshot)
    bridge.notification_requested.connect(tray.show_notification)
    instance.show_requested.connect(show_window)
    app.aboutToQuit.connect(instance.close)

    tray_available = QSystemTrayIcon.isSystemTrayAvailable()
    window.set_tray_available(tray_available)
    if tray_available:
        tray.show()
    tray.update_from_snapshot(worker.get_snapshot())

    def check_tray() -> None:
        nonlocal tray_available
        available = QSystemTrayIcon.isSystemTrayAvailable()
        if available != tray_available:
            tray_available = available
            window.set_tray_available(available)
            if available:
                tray.show()
            else:
                tray.hide()

    tray_timer = QTimer(app)
    tray_timer.timeout.connect(check_tray)
    tray_timer.start(5000)
    def initialize() -> None:
        get_settings().ensure_local_dirs()
        init_db()

    def ready(_result) -> None:
        worker.start()
        window.mark_desktop_ready()

    def startup_failed(message: str) -> None:
        QMessageBox.critical(window, 'Nature Studio could not start', message)
        explicit_quit()

    window.tasks.submit(initialize, ready, startup_failed)
    if not args.minimized or not tray_available:
        window.show()
    elif tray.supportsMessages():
        tray.showMessage('Nature Studio', 'Background worker is running in the system tray.',
                         QSystemTrayIcon.MessageIcon.Information, 3000)
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
