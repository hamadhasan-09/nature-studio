# Phase 4 — Windows desktop integration

## Result

The existing six-tab PySide6 application was hardened on `phase-4-desktop-integration`. The Phase 1–3 history is preserved. The database schema, agents, Google Flow workflow and archived web dashboard were left unchanged.

## Changes

- Installed the existing `PySide6==6.12.1` pin into the original project `.venv`, where it was missing. The project configuration and Windows lock already contained the pin.
- Moved startup initialization, database refreshes and image preview decoding off the GUI thread. Qt signals deliver results to the window. The header shows worker state and activity, and job actions remain disabled until the selected job's details load.
- Added a per-user instance lock and local activation channel. A second launch opens the existing window.
- Added a shared worker menu, pending source counts in tray notifications, a visible Exit action and a taskbar fallback when the tray is unavailable.
- Made startup registration idempotent and scoped to the application. Settings shows whether the current-user entry is valid and provides a repair control.

## Automated verification

| Check | Result |
| --- | --- |
| Baseline before changes | 38 passed, 1 warning, 185.89 seconds |
| Final complete suite | 47 passed, 1 warning, 194.35 seconds |
| New desktop tests | 9 passed |
| Original environment | PySide6 6.12.1 imports successfully; `pip check` passed |
| Clean lock installation | All locked packages installed into a clean package target. Isolated imports of Qt, SQLAlchemy, OpenCV, NumPy and pytest passed. The final suite used that target first. |

The single warning is the existing Starlette HTTPX test-client deprecation. No additional virtual environment was created. Test logs and JUnit results are in the backup directory under `p4release/pytest.log` and `p4release/results.xml`.

An early desktop test used two instances in one Qt process and failed to model separate-process activation. A subsequent run encountered a Qt access violation during socket cleanup. The test now uses a second process and socket lifetimes are explicitly managed. The final suite passed.

## Windows acceptance

The live Windows application was launched with an isolated local database. Normal and minimized launches, all six tabs, pause and resume, worker stop, close-to-tray, activation by a second launch and explicit exit were observed. The shared worker menu was opened and clicked in the live application for pause, resume, pending approvals, stop and exit.

The Settings control created one valid `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\NatureStudio` entry. The command points to the project `pythonw.exe` and `desktop_app.py --minimized`. Registration remains enabled.

The available desktop interface did not expose the Windows notification-area icon for a direct physical click. The application used the native tray path during close and minimized launch, and the same menu was exercised from the window. A physical notification-area click and a full Windows sign-out/sign-in cycle remain unverified.

Phase 5 has not started.
