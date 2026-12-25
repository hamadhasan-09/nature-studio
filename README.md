# AI Nature Content Production Studio (Windows Desktop App)

For the portable Windows build, see [Installation](INSTALLATION.md), [Windows startup](WINDOWS_STARTUP.md), [Google Flow](GOOGLE_FLOW_GUIDE.md), [Troubleshooting](TROUBLESHOOTING.md) and [Backup and recovery](BACKUP_AND_RECOVERY.md).

A modular native **PySide6 Windows desktop application** for turning real nature photographs into minimalist, stationary-camera **9:16 vertical (`1080×1920`, `30 FPS`, `10–15s`, MP4)** reels for Instagram Reels, YouTube Shorts, and TikTok.

> **MVP Guardrails:**
> - **No browser or FastAPI server required:** Launch directly via `desktop_app.py`.
> - **Google Flow manual-assisted default:** No paid video APIs or unofficial Google Flow APIs.
> - **Export-only:** Automatic publishing is disabled.
> - **Human gates enforced:** `Source Approval` and `Human Approval` cannot be bypassed.
> - **Strict honesty:** Synthetic dry-run test fixtures and AI-generated images are never claimed to be real photographs.

---

## Launch (Windows Desktop)

```powershell
cd C:\Users\Hammad\.gemini\antigravity\scratch\nature-studio
.\.venv\Scripts\python.exe desktop_app.py
```

Start minimized directly to the system tray (also used by Windows startup):

```powershell
.\.venv\Scripts\pythonw.exe desktop_app.py --minimized
```

### Desktop Behavior

- **System Tray:** Closing the window (`X`) minimizes to the tray so the background worker keeps processing jobs. Use **Quit Studio (Stop All)** in the tray menu to stop workers and exit cleanly.
- **Worker Controls:** **Pause**, **Resume**, and **Stop** are available in both the window header and the system tray menu, as well as per job in **Production Jobs**.
- **Restart Recovery:** On startup, the background worker automatically recovers any job left in `running` state after a crash, forced shutdown, or Windows restart back to `pending` and records an audit event.
- **Windows Startup Registration:** Toggled under **Settings & Audit → Start Nature Studio automatically with Windows (minimized to system tray)** (`HKCU\Software\Microsoft\Windows\CurrentVersion\Run\NatureStudio`, deduplicated, no admin required).
- **Single-Instance Protection:** Launching `desktop_app.py` a second time raises the existing window instead of spawning a second worker.
- **Tray unavailable:** A minimized launch opens the window. Closing it minimizes to the taskbar, and **Exit Studio** remains available in the header.
- **Worker Menu:** The window provides the same menu as the tray, including pending approvals and clean exit.
- **Startup repair:** Settings shows whether the current-user entry points to the project launcher. Use **Repair Startup Registration** after moving the project or replacing its environment.
- **Responsiveness:** Database refreshes, preview decoding, startup initialization and media actions run off the GUI thread. Job actions wait for the selected job's details to load.

---

## Architecture (Reused Backend)

- **Defaults:** Local **SQLite** (`data/nature_studio.db`) and local filesystem storage (`data/object_storage`). **Neon PostgreSQL** (`DATABASE_URL`) and **S3/R2** (`STORAGE_BACKEND=s3`) remain strictly optional.
- **Agents:** `ResearchAgent`, `MotionDirectorAgent`, `VideoProductionAgent`, `QualityInspectorAgent` + deterministic `MasterOrchestrator`.
- **Media & QA:** FFmpeg/FFprobe (`1080×1920`, `30 FPS`, `10–15s`, `-20 LUFS` ambient audio) + OpenCV optical-flow/RANSAC camera-lock checks (rejects panning, zooming, rotation, composition drift, filters, flicker, overlays).
- **Google Flow Workflow:** Manual-assisted handoff with persistent source images, prompt copying, local clip validation and OpenCV QA. Paid video providers are disabled.
- **Archived Web Dashboard:** The previous HTML/CSS/JS dashboard is archived intact under `archive/web_dashboard/`.

---

## Tests

```powershell
.\.venv\Scripts\pytest.exe -v
```

## Reproducible Windows environment

For the verified Windows Python 3.12 environment, install the exact package versions
into a fresh virtual environment with the lock file.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-windows-py312.lock
.\.venv\Scripts\python.exe -m pip check
```

FFmpeg and FFprobe must also be on `PATH`. The lock file records package versions
for Windows and Python 3.12. It does not pin the external FFmpeg executable.

## Worker controls

The background worker owns each active job using local operating-system locks.
Pause and stop requests are applied at a workflow checkpoint. FFmpeg subprocesses
are interrupted and reaped when cancellation is requested. Resuming restarts the
interrupted stage. Completed local video files are published by atomic rename.
The locks coordinate processes on the same machine that share the same local
database directory. They do not provide distributed locking for remote databases.

### Manual Google Flow workflow

1. Create a Google Flow job and approve its real, permitted source photograph.
2. Select the job and use **Open Source Image**, **Copy Flow Prompt** and **Open Google Flow**. Upload the image and paste the prompt in Flow. Use **Copy Negative Prompt** if the interface offers a negative prompt field.
3. Download a 10–15 second, stationary-camera, 9:16 clip. Use **Import Google Flow Clip…** to select it explicitly, or save it as `<job_id>.mp4` in the configured manual clips folder. Automatic matching requires the exact job ID and a stable file for at least three seconds. Ambiguous names require manual selection.
4. The background worker checks the clip, normalizes it with FFmpeg and runs OpenCV QA. Review the result and approve export after QA passes. Publishing remains manual.

Handoffs and checksums are saved beside the configured manual clips directory in a `flow/<job_id>/` folder. Originals remain in local object storage. Imports must be newer than their handoff and cannot reuse the same clip content. Google Flow is opened through its public website and requires the user's own access. The studio does not automate sign-in or call a Flow API.

## Database and export integrity

Startup runs Alembic upgrades against the configured database. SQLite remains the default. Back up the local database before upgrading, including its WAL state by using SQLite's backup facility or by closing the application first. Keep media and export backups separately.

Unversioned SQLite schemas from earlier releases are adopted only when their structure matches the initial migration. An unknown schema or failed migration stops startup. Restore a verified backup or review the schema before retrying. The integrity migration retains historical approvals without treating them as checksum-bound. For an unfinished legacy job, use Retry to rerun quality inspection, then approve the current video again.

New exports are staged and verified before their database record is committed. Startup reconciles interrupted publications and marks damaged verified packages invalid. Existing exports remain available as legacy unverified records. An additional package for an approved version requires an explicit request through `MasterOrchestrator.request_additional_export`. Publishing remains manual.
