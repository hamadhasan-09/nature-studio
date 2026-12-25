"""Portable runtime paths, media tools and startup command regression checks."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_frozen_resources_and_data_home_are_separate(tmp_path):
    home = tmp_path / "persistent"
    resources = tmp_path / "bundle"
    env = os.environ.copy()
    env["NATURE_STUDIO_HOME"] = str(home)
    script = (
        "import sys; "
        f"sys.frozen=True; sys._MEIPASS={str(resources)!r}; "
        "from app.config import PROJECT_ROOT, RESOURCE_ROOT; "
        "print(PROJECT_ROOT); print(RESOURCE_ROOT)"
    )
    result = subprocess.run([sys.executable, "-B", "-c", script], env=env,
                            capture_output=True, text=True, check=True)
    assert result.stdout.splitlines() == [str(home.resolve()), str(resources)]


def test_portable_startup_command_uses_executable_and_home(tmp_path, monkeypatch):
    from app.platform import win_startup
    exe = tmp_path / "NatureStudio.exe"
    exe.touch()
    home = tmp_path / "data-home"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(win_startup, "PROJECT_ROOT", home)
    command = win_startup.build_startup_command()
    assert command == f'"{exe.resolve()}" --home "{home.resolve()}" --minimized'
    assert win_startup.startup_command_valid(command)
    assert not win_startup.startup_command_valid(command + " --bad")


def test_media_tools_prefer_explicit_directory(tmp_path, monkeypatch):
    from app.media import tools
    name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    binary = tmp_path / name
    binary.touch()
    monkeypatch.setenv("NATURE_STUDIO_FFMPEG_DIR", str(tmp_path))
    assert tools.find_media_tool("ffmpeg") == str(binary.resolve())
    with pytest.raises(ValueError):
        tools.find_media_tool("other")


@pytest.mark.parametrize("provider", ["kling", "veo"])
def test_paid_video_providers_remain_blocked(provider):
    from app.config import Settings
    from app.providers.video import build_video_provider
    with pytest.raises(RuntimeError, match="Paid video APIs are disabled"):
        build_video_provider(provider, Settings(allow_paid_video_apis=True))
