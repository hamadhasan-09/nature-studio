# AI Nature Content Production Studio (Windows Desktop App)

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

---

## Architecture (Reused Backend)

- **Defaults:** Local **SQLite** (`data/nature_studio.db`) and local filesystem storage (`data/object_storage`). **Neon PostgreSQL** (`DATABASE_URL`) and **S3/R2** (`STORAGE_BACKEND=s3`) remain strictly optional.
- **Agents:** `ResearchAgent`, `MotionDirectorAgent`, `VideoProductionAgent`, `QualityInspectorAgent` + deterministic `MasterOrchestrator`.
- **Media & QA:** FFmpeg/FFprobe (`1080×1920`, `30 FPS`, `10–15s`, `-20 LUFS` ambient audio) + OpenCV optical-flow/RANSAC camera-lock checks (rejects panning, zooming, rotation, composition drift, filters, flicker, overlays).
- **Google Flow Workflow:** Creates a `MotionPlan` prompt (one-click **Copy Flow Prompt** in the GUI), shows the 9:16 source photo preview, and accepts your downloaded Google Flow clip via **Import Google Flow Clip…** (or dropping `<job_id>.mp4` into `data\manual_clips\`). Paid video APIs (`kling`, `veo`) are blocked unless `ALLOW_PAID_VIDEO_APIS=true`.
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
