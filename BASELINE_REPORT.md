# Nature Studio Phase 1 baseline

## Backup and version control

- Full project copy: `C:\Users\Hammad\.gemini\antigravity\scratch\nature-studio-backup-20261225-162041\project`.
- Copy result: 9,246 files, zero failures or skipped files. The copy includes the virtual environment, local data, and caches.
- A separate `consistent-nature_studio.db` snapshot was made from the copied SQLite files. Integrity check returned `ok`, and the recorded Alembic revision was `0001_initial_schema`.
- The backup contains local data and should be kept private. A temporary copy of the database also remains under `%TEMP%\nature-sqlite-snapshot-sxyyqkwc` after Windows prevented automatic cleanup.
- Git was initialized on `main`. The source baseline was committed as `3e4d1e0` using the local commit identity `Nature Studio Baseline <baseline@localhost>`. No global Git identity was changed.

## Sensitive files and exclusions

The project contains a SQLite database and its WAL/SHM files under `data/`, plus `.venv/`, Python caches, and pytest caches. These are excluded from Git. Only `.env.example` was found at the project root. Its database URL example is a placeholder. No live credential patterns were found in the scanned source files. This pattern scan cannot guarantee the absence of all secrets.

`.gitignore` was expanded to cover additional local environment files, credential files, SQLite variants, media, ZIP files, and logs. The initial commit includes source, configuration examples, tests, scripts, migrations, and the web dashboard archive.

## Environment and database

- Original environment: Python 3.12.10, pytest 8.4.2, SQLAlchemy 2.1.10, Alembic 1.20.1, FastAPI 0.168.4, OpenCV headless 5.1.0.95, NumPy 2.5.5, Pillow 13.0.0.
- `pip check` reported no broken requirements. PySide6 was nevertheless missing from the original environment.
- FFmpeg and FFprobe were found on PATH.
- The default database is local SQLite. `DATABASE_URL` can select PostgreSQL/Neon. No database URL or relevant API credential variables were present in the inspected process environment, and no root `.env` was present.
- Tests ran from a separate source copy with a sanitized environment, explicit temporary SQLite and local storage paths, disabled paid APIs, and no copied `.env`. The original database was not used for testing. No schema changes were made.

## Test results

The original environment ran all 11 tests. **10 passed, 1 failed, 1 warning** in 256.09 seconds.

| Module | Result |
| --- | --- |
| `test_api.py` | 1 passed |
| `test_desktop_app.py` | 1 passed, 1 failed |
| `test_media_and_qa.py` | 3 passed |
| `test_orchestrator.py` | 2 passed |
| `test_worker_and_recovery.py` | 3 passed |

The failure was `ModuleNotFoundError: No module named 'PySide6'` in the close-to-tray test. The warning was a `StarletteDeprecationWarning` about the `httpx` test client.

For a supplemental check, PySide6 6.12.1 was installed in the backup directory's `qt-dependencies/`, leaving the original virtual environment unchanged. With that directory available, both desktop tests passed. Offscreen launcher smoke checks passed in visible and minimized modes, with the worker running and clean exit in both cases. Physical tray interaction and Windows logon startup were not tested. No startup registration was changed.

## Evidence

The backup directory contains `baseline-test-run/pytest.log`, `baseline-test-run/results.xml`, `baseline-test-run/exit-code.txt`, `run-baseline-tests.py`, `verify-desktop.py`, and `desktop-*.log`.

## Next decision

Before normal desktop use, install the declared PySide6 dependency into the project's virtual environment. The separate verification installation is outside that environment. Phase 2 has not begun.
