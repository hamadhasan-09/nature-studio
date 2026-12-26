"""Windows desktop lifecycle, registration and dependency checks."""
from __future__ import annotations

import importlib.metadata
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.platform import win_startup


@pytest.fixture(scope='module')
def qt_app():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    yield app


def wait_for(app, condition, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return
        time.sleep(0.01)
    assert condition()


def test_pyside_is_pinned_in_project_and_windows_lock():
    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / 'pyproject.toml').read_text(encoding='utf-8'))
    lock = (root / 'requirements-windows-py312.lock').read_text(encoding='utf-8').splitlines()
    version = importlib.metadata.version('PySide6')
    pin = f'PySide6=={version}'
    assert pin in project['project']['dependencies']
    assert pin in lock
    for dependency in ('PySide6_Addons', 'PySide6_Essentials', 'shiboken6'):
        assert f'{dependency}=={version}' in lock


def test_instance_lock_and_window_activation(qt_app, tmp_path):
    from app.desktop.instance import DesktopInstance
    first = DesktopInstance(tmp_path)
    received = []
    first.show_requested.connect(lambda: received.append(True))
    try:
        assert first.acquire()
        # A second process can send while the first process services its Qt event loop.
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "from pathlib import Path; from PySide6.QtCore import QCoreApplication; "
            "from app.desktop.instance import DesktopInstance; app=QCoreApplication([]); "
            "instance=DesktopInstance(Path(sys.argv[2])); assert not instance.acquire()"
        )
        child = subprocess.Popen([sys.executable, '-B', '-c', code, str(Path(__file__).resolve().parents[1]), str(tmp_path)])
        wait_for(qt_app, lambda: bool(received))
        assert child.wait(timeout=5) == 0
    finally:
        first.close()
    third = DesktopInstance(tmp_path)
    try:
        assert third.acquire()
    finally:
        third.close()


def test_missing_tray_keeps_window_accessible(qt_app, isolated_env):
    from app.desktop.main_window import NatureStudioWindow
    from app.worker.service import BackgroundWorkerService
    worker = BackgroundWorkerService(poll_interval_sec=0.1)
    window = NatureStudioWindow(worker, on_explicit_quit=lambda: None, defer_refresh=True)
    try:
        window.set_tray_available(False)
        window.show()
        window.close()
        qt_app.processEvents()
        assert window.isVisible() and window.isMinimized()
    finally:
        window.prepare_for_quit()
        window.close()


def test_hidden_window_keeps_worker_running_and_stops_cleanly(qt_app, isolated_env):
    from app.desktop.main_window import NatureStudioWindow
    from app.worker.service import BackgroundWorkerService
    worker = BackgroundWorkerService(poll_interval_sec=0.1)
    window = NatureStudioWindow(worker, on_explicit_quit=lambda: None, defer_refresh=True)
    try:
        window.set_tray_available(True)
        window.show()
        worker.start()
        wait_for(qt_app, lambda: worker.get_snapshot().state == 'running')
        window.close()
        assert not window.isVisible() and worker.is_alive()
        worker.pause()
        assert worker.get_snapshot().state == 'paused'
        worker.resume()
        assert worker.get_snapshot().state == 'running'
    finally:
        window.prepare_for_quit()
        assert worker.stop(timeout_sec=5)
        window.close()
    assert not worker.is_alive()


def test_tray_menu_actions_and_status(qt_app):
    from app.desktop.theme import create_studio_icon
    from app.desktop.tray import StudioTrayIcon
    from app.worker.service import WorkerSnapshot
    calls = []
    tray = StudioTrayIcon(create_studio_icon(), lambda: calls.append('open'),
                          lambda: calls.append('toggle'), lambda: calls.append('stop'),
                          lambda: calls.append('approvals'), lambda: calls.append('exit'))
    tray.update_from_snapshot(WorkerSnapshot(state='running', awaiting_approval_count=2, pending_source_count=1))
    assert '3' in tray.action_approvals.text()
    tray.action_open.trigger()
    tray.action_approvals.trigger()
    tray.action_toggle_pause.trigger()
    tray.action_stop_worker.trigger()
    tray.update_from_snapshot(WorkerSnapshot(state='paused'))
    assert tray.action_toggle_pause.text() == 'Resume Worker'
    tray.action_toggle_pause.trigger()
    tray.action_quit.trigger()
    assert calls == ['open', 'approvals', 'toggle', 'stop', 'toggle', 'exit']
    tray.update_from_snapshot(WorkerSnapshot(state='stopping'))
    assert not tray.action_toggle_pause.isEnabled()
    tray.hide()


def test_snapshot_reads_off_gui_thread(qt_app, isolated_env, monkeypatch):
    from app.desktop import main_window
    from app.worker.service import BackgroundWorkerService
    original = main_window.read_desktop_snapshot
    threads = []
    def read(*args):
        threads.append(threading.get_ident())
        return original(*args)
    monkeypatch.setattr(main_window, 'read_desktop_snapshot', read)
    window = main_window.NatureStudioWindow(BackgroundWorkerService(), on_explicit_quit=lambda: None)
    try:
        wait_for(qt_app, lambda: bool(window._snapshot.schedule))
        assert threads and all(t != threading.get_ident() for t in threads)
        assert window.tabs.count() == 7
        assert "PERFORMANCE" in [window.tabs.tabText(index) for index in range(window.tabs.count())]
    finally:
        window.prepare_for_quit()
        wait_for(qt_app, window.tasks.is_idle)
        window.close()


def test_job_actions_disabled_until_selected_job_is_loaded(qt_app, isolated_env, monkeypatch):
    from app.desktop.main_window import NatureStudioWindow
    from app.worker.service import BackgroundWorkerService
    window = NatureStudioWindow(BackgroundWorkerService(), on_explicit_quit=lambda: None, defer_refresh=True)
    monkeypatch.setattr(window, '_request_refresh', lambda: None)
    try:
        window.btn_job_approve_final.setEnabled(True)
        window._select_job('another-job')
        assert not window.btn_job_approve_final.isEnabled()
        assert not window.btn_job_approve_src.isEnabled()
        assert 'Loading' in window.job_detail_header.text()
    finally:
        window.prepare_for_quit()
        window.close()


class FakeRegistry:
    HKEY_CURRENT_USER = object()
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(self):
        self.values = {'OtherApp': 'other.exe', 'NatureStudioUnrelated': 'unrelated.exe'}

    def OpenKey(self, *args):
        return self

    def CreateKeyEx(self, *args):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def EnumValue(self, key, index):
        if index >= len(self.values):
            raise OSError()
        name, value = list(self.values.items())[index]
        return name, value, self.REG_SZ

    def SetValueEx(self, key, name, reserved, kind, value):
        self.values[name] = value

    def DeleteValue(self, key, name):
        del self.values[name]


def test_startup_registration_is_idempotent_and_scoped(tmp_path, monkeypatch):
    launcher = tmp_path / '.venv' / 'Scripts' / 'pythonw.exe'
    launcher.parent.mkdir(parents=True)
    launcher.touch()
    (tmp_path / 'desktop_app.py').touch()
    registry = FakeRegistry()
    registry.values['Old Studio'] = f'"{tmp_path / "desktop_app.py"}"'
    monkeypatch.setitem(sys.modules, 'winreg', registry)
    monkeypatch.setattr(win_startup, '_is_windows', lambda: True)
    monkeypatch.setattr(win_startup, 'PROJECT_ROOT', tmp_path)
    command = win_startup.enable_startup()
    assert command == f'"{launcher}" "{tmp_path / "desktop_app.py"}" --minimized'
    assert win_startup.startup_command_valid(command)
    assert win_startup.enable_startup() == command
    assert list(win_startup.list_matching_entries()) == [win_startup.APP_VALUE_NAME]
    assert 'Old Studio' not in registry.values
    win_startup.disable_startup()
    assert not win_startup.is_startup_enabled()
    assert registry.values == {'OtherApp': 'other.exe', 'NatureStudioUnrelated': 'unrelated.exe'}


def test_invalid_startup_launcher_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(win_startup, 'PROJECT_ROOT', tmp_path)
    assert not win_startup.startup_command_valid(win_startup.build_startup_command())
