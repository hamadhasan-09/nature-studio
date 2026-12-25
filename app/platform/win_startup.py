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
    if getattr(sys, "frozen", False):
        flag = " --minimized" if minimized else ""
        return f'"{Path(sys.executable).resolve()}" --home "{root}"{flag}'
    venv_pythonw = root / ".venv" / "Scripts" / "pythonw.exe"
    venv_python = root / ".venv" / "Scripts" / "python.exe"
    launcher = venv_pythonw if venv_pythonw.exists() else (venv_python if venv_python.exists() else Path(sys.executable))
    script = root / "desktop_app.py"
    flag = " --minimized" if minimized else ""
    return f'"{launcher}" "{script}"{flag}'


def _is_windows() -> bool:
    return sys.platform == "win32"


def _belongs_to_studio(name: str, value: str) -> bool:
    script = str((PROJECT_ROOT / 'desktop_app.py').resolve()).casefold()
    return name == APP_VALUE_NAME or script in value.casefold()


def startup_command_valid(command: str) -> bool:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).is_file() and command == build_startup_command(True)
    launcher = PROJECT_ROOT / '.venv' / 'Scripts' / 'pythonw.exe'
    return launcher.is_file() and (PROJECT_ROOT / 'desktop_app.py').is_file() and command == build_startup_command(True)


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
                if _belongs_to_studio(name, str(value)):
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
        raise OSError('Windows startup registration is unavailable on this platform.')
    if not startup_command_valid(cmd) and minimized:
        raise OSError('The project Python window launcher or desktop script is missing.')
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, APP_VALUE_NAME, 0, winreg.REG_SZ, cmd)
        for name in list_matching_entries():
            if name != APP_VALUE_NAME:
                winreg.DeleteValue(key, name)
    if list_matching_entries().get(APP_VALUE_NAME) != cmd:
        raise OSError('Windows startup registration could not be verified.')
    return cmd


def disable_startup() -> None:
    """Remove the NatureStudio HKCU\\...\\Run entry if present."""
    if not _is_windows():
        return
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
            for name in list_matching_entries():
                winreg.DeleteValue(key, name)
    except FileNotFoundError:
        pass
