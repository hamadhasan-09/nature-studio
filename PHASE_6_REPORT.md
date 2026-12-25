# Phase 6 verification report

## Delivery

The portable 64-bit Windows build is in `C:\Users\Hammad\.gemini\antigravity\scratch\nature-studio-portable\NatureStudio.exe`. Keep `_internal` beside the executable. The application includes Python and its required packages. FFmpeg and FFprobe remain external tools and must be available on PATH, in the data home's `tools` folder, or through `NATURE_STUDIO_FFMPEG_DIR`.

The `phase-6-final-verification` branch preserves the Phase 1–5 history. The development application and web dashboard archive remain in place. The existing current-user startup entry now points to the portable executable with `--home` set to the original project directory and `--minimized`. The prior entry is backed up in `nature-studio-p6-verification\startup-registration-before.json` beside the project. No other startup entries were changed.

## Verification

| Check | Result |
| --- | --- |
| Existing suite before changes | 60 passed, 1 warning, 180.00 s |
| Complete suite after changes | 66 passed, 1 warning, 285.08 s |
| Additional tests | One local research-to-export integration test and five portable runtime/provider cases |
| Local Flow fixture | Research, source approval, handoff, clip import, FFmpeg normalization, OpenCV QA, human approval and verified export passed. The fixture is synthetic and marked as such before export. No real Flow generation occurred. |
| Database migration | A SQLite backup of the existing database was upgraded in a separate home. All original columns and rows matched across 10 tables and 7 rows. Integrity check passed with zero foreign-key violations. The original database was not migrated during testing. |
| Portable runtime | Released copy passed diagnostics with development Python removed from PATH. Qt 6.12.1, OpenCV 5.1.0, NumPy 2.5.5, SQLite revision `0002_integrity`, FFmpeg and FFprobe were detected. |
| Safety audit | Paid video providers remain blocked, including when the old enable flag is set. Automatic publishing remains disabled and human approval remains required. |

Both suite runs emitted the existing Starlette HTTPX deprecation warning. The build also reported optional or platform-specific imports missing, including optional HTTP and database integrations. Local desktop diagnostics and the workflow tests passed. PyInstaller build logs and pytest XML and text results are in `nature-studio-p6-verification` beside the project.

An initial integration test failed because the real-photo gate correctly rejected the synthetic fixture. The test now simulates a verified input only within the isolated fixture and marks it synthetic before export. An early packaged diagnostic failed on an unnecessary Alembic logging import, which was removed. An early minimized-instance activation attempt exposed a connection timing issue. The activation handshake now waits for acknowledgment, and the released build passed the repeat check.

A temporary test seed was initially created under `C:\Users\Hammad\data` due to a shell variable collision. It contained only the new test fixture. The seed and its sidecar files were archived in the verification folder. Empty test directories remain at that location. The existing project database was unaffected.

## Windows acceptance

| Check | Evidence |
| --- | --- |
| Normal and minimized launch | Observed on the actual Windows desktop with isolated data. |
| Six tabs | Opened Overview, Sources Research, Production Jobs, Exports, Ambient Audio and Settings Audit in the packaged application. |
| Close-to-tray and reopen | Closing hid the window while the process remained running. A second launch raised the existing window. Repeated on the released copy. |
| Pause, resume and stop | Clicked the desktop controls and observed worker state changes in the packaged application. |
| Hidden processing and restart recovery | An isolated queued job advanced while the window was hidden. An interrupted running job was recovered on startup with one recovery audit event. |
| Single instance and exit | Second launch exited successfully while the first remained running. Exit Studio closed the isolated application. |
| Startup registration | The current-user Run value was updated and read back with the portable executable, original data home and minimized flag. The executable and existing home were checked. |
| Physical tray menu | Direct notification-area icon and menu interaction were not verified. Window controls and close-to-tray were exercised. |
| Windows sign-out and sign-in | Not performed. Automatic launch after a real sign-in remains unverified. |

## Installation and remaining checks

See `INSTALLATION.md` for portable installation, updates and removal, `WINDOWS_STARTUP.md` for startup controls, `GOOGLE_FLOW_GUIDE.md` for a real manual Flow acceptance run, `TROUBLESHOOTING.md` for diagnostics and `BACKUP_AND_RECOVERY.md` for safe backups.

Before the next production launch, retain the database backup and back up the full data home, including media. The first normal launch against the original home will apply the integrity migration. Legacy approvals require fresh QA and approval before a new export.

Save other work, sign out and sign back in to verify automatic minimized launch and recovery on this machine. Open the actual tray icon and exercise its menu. Complete the manual Google Flow guide using your own subscription. These checks were not performed as part of this verification. No Neon connection, paid API call or automatic publishing was used.
