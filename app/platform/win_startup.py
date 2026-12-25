"""Windows HKCU startup registration helper (single non-duplicated Run entry, no admin required)."""
from __future__ import annotations

import sys
from pathlib import Path

from app.config import PROJECT_ROOT

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_VALUE_NAME = "NatureStudio"
LEGACY_VALUE_PREFIXES = ("NatureStudio", "Nature Social Studio")


def build_startup_command(minimized: bool = True, project_root: Path | None = None) -> str:
    """Build the exact quoted launch command using pythonw.exe when available."""
    root = (project_root or PROJECT_ROOT).resolve()
    venv_pythonw = root / ".venv" / "Scripts" / "pythonw.exe"
    venv_python = root / ".venv" / "Scripts" / "python.exe"
    launcher = venv_pythonw if venv_pythonw.exists() else (venv_python if venv_python.exists() else Path(sys.executable))
    script = root / "desktop_app.py"
    flag = " --minimized" if minimized else ""
    return f'"{launcher}" "{script}"{flag}'


def _is_windows() -> bool:
    return sys.platform == "win32"


def list_matching_entries() -> dict[str, str]:
    """Return any NatureStudio-related values currently under HKCU\\...\\Run."""
    if not _is_windows():
        return {}
    import winreg

    matches: dict[str, str] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            idx = 0
            while True:
                try:
                    name, value, _kind = winreg.EnumValue(key, idx)
                except OSError:
                    break
                idx += 1
                if name == APP_VALUE_NAME or any(name.startswith(p) for p in LEGACY_VALUE_PREFIXES):
                    matches[name] = str(value)
    except FileNotFoundError:
        return {}
    return matches


def is_startup_enabled() -> bool:
    return APP_VALUE_NAME in list_matching_entries()


def enable_startup(minimized: bool = True) -> str:
    """Register a single HKCU\\...\\Run entry and remove any duplicate legacy entries."""
    cmd = build_startup_command(minimized=minimized)
    if not _is_windows():
        return cmd
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        # Remove duplicates / legacy names pointing to this app
        to_delete: list[str] = []
        idx = 0
        while True:
            try:
                name, value, _kind = winreg.EnumValue(key, idx)
            except OSError:
                break
            idx += 1
            if name != APP_VALUE_NAME and (
                name.startswith("NatureStudio")
                or "desktop_app.py" in str(value) and "nature-studio" in str(value).lower()
            ):
                to_delete.append(name)
        for dup_name in to_delete:
            try:
                winreg.DeleteValue(key, dup_name)
            except OSError:
                pass
        winreg.SetValueEx(key, APP_VALUE_NAME, 0, winreg.REG_SZ, cmd)
    return cmd


def disable_startup() -> None:
    """Remove the NatureStudio HKCU\\...\\Run entry if present."""
    if not _is_windows():
        return
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
            for name in list(list_matching_entries().keys()):
                try:
                    winreg.DeleteValue(key, name)
                except OSError:
                    pass
    except FileNotFoundError:
        pass
