# Installation

## Portable Windows build

Use the 64-bit Windows `NatureStudio` folder produced by the portable build. Keep `NatureStudio.exe` and its `_internal` folder together. No Python installation is required on the target computer.

Install FFmpeg with both `ffmpeg.exe` and `ffprobe.exe` available on PATH, or place both executables in the data home's `tools` folder. You may also set `NATURE_STUDIO_FFMPEG_DIR` to their directory. The portable build does not redistribute FFmpeg. Restart Studio after changing PATH.

Double-click `NatureStudio.exe`. By default, data is stored under `%LOCALAPPDATA%\NatureStudio`. To use a different home, launch with `--home "C:\path\to\home"`. The home contains `data\nature_studio.db`, media and exports. An optional `.env` and `config\studio.yaml` in the home override defaults. Keep credentials private.

To continue an existing project, back up its database and media first. Launch with `--home "C:\path\to\nature-studio"` to use that project's existing `data` and configuration. Check the project's `.env` for a remote database URL before launching. Remove that setting or set `DATABASE_URL` to the intended local SQLite URL if you want local storage.

## Updating or removing

Exit Studio using **Exit Studio** and confirm the worker has stopped. Back up the data home. Extract a new build into a separate folder and launch it against the same home. If startup is enabled, use **Settings & Audit → Repair Startup Registration** in the new build. Keep the old build until the update is verified.

To uninstall, disable startup in **Settings & Audit**, exit Studio and remove the portable application folder. Keep the data home and backups unless you deliberately want to remove production data.

## Rebuilding

Build on 64-bit Windows with the project's Python 3.12 environment and the pinned `requirements-windows-py312.lock` installed. Install `packaging/requirements-build.txt` into a separate build-tools directory. Run `packaging/build-portable.ps1 -OutputRoot "C:\path\outside\project" -BuildTools "C:\path\to\build-tools"`. The executable is created under `portable\NatureStudio` in the output directory. Build files stay outside the data home.
