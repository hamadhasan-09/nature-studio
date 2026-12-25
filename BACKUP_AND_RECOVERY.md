# Backup and recovery

Exit Studio before copying data. Back up the entire data home, including the database, object storage, handoffs, source images, generated videos and exports. Also back up any external directories configured in `.env`. Keep backups outside the application folder.

For a live SQLite backup, use SQLite’s backup API so committed WAL records are included. Copying just the database file while the app is running can omit recent changes. Test backups on a separate home before relying on them.

To recover, stop Studio and preserve the current home for investigation. Restore the verified backup into a separate directory. Launch with `--home` pointing to that directory. Check jobs, audit history and exports before changing startup registration.

Studio upgrades SQLite using Alembic at startup. Migration failures stop startup. Legacy approvals need a new QA review before they can authorize a new export. Do not delete source media to resolve an export error.
