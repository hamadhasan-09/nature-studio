"""Offscreen PySide6 desktop GUI, close-to-tray, and Windows startup helper tests."""
from __future__ import annotations

import os
from pathlib import Path

from app.platform.win_startup import build_startup_command


def test_startup_command_uses_minimized_flag():
    cmd = build_startup_command(minimized=True)
    assert "desktop_app.py" in cmd
    assert "--minimized" in cmd


def test_desktop_window_close_hides_to_tray_without_stopping_worker(isolated_env: Path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from app.desktop.bridge import WorkerBridge
    from app.desktop.main_window import NatureStudioWindow
    from app.desktop.theme import create_studio_icon
    from app.desktop.tray import StudioTrayIcon
    from app.worker.service import BackgroundWorkerService

    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)

    worker = BackgroundWorkerService(poll_interval_sec=0.3)
    bridge = WorkerBridge(worker)
    win = NatureStudioWindow(worker, on_explicit_quit=lambda: None)
    tray = StudioTrayIcon(
        icon=create_studio_icon(),
        on_open=win.showNormal,
        on_toggle_pause=lambda: None,
        on_stop_worker=worker.stop,
        on_open_approvals=win.showNormal,
        on_quit=lambda: None,
    )
    bridge.snapshot_updated.connect(win.apply_worker_snapshot)
    bridge.snapshot_updated.connect(tray.update_from_snapshot)

    worker.start()
    try:
        win.show()
        assert win.isVisible() is True
        assert worker.is_alive() is True

        # Clicking X (closeEvent) must hide to tray and NOT kill the background worker
        win.close()
        app.processEvents()
        assert win.isVisible() is False
        assert worker.is_alive() is True
        assert worker.get_snapshot().state in ("running", "paused")
    finally:
        win.prepare_for_quit()
        worker.stop(timeout_sec=5.0)
        win.close()

    assert not worker.is_alive()
