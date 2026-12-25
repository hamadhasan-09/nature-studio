# Troubleshooting

## Startup or missing files

Keep the entire portable folder together. If the window does not appear, check whether Studio is already in the tray. A second launch should raise the existing window. Check the configured home and its permissions.

## FFmpeg

Install FFmpeg or put both `ffmpeg.exe` and `ffprobe.exe` in the home’s `tools` folder. The tools must run on your Windows architecture. A local diagnostic can be run with `NatureStudio.exe --home "C:\path\to\test-home" --diagnostics "C:\path\to\diagnostics.json"`. Use a separate test home because diagnostics creates or upgrades its SQLite database.

## Jobs and exports

Inspect the job status, QA report and audit history. A failed QA result cannot be approved. A changed video requires a new version and fresh QA and approval. Interrupted exports are reconciled on startup. A damaged verified export is marked invalid. Keep its files for investigation and restore from a verified backup when needed.

## Startup registration

Use **Repair Startup Registration** after moving the executable. Verify the current-user Run entry points to the intended build and home. If Windows startup is disabled by policy, ask the machine administrator.
