# Phase 5 — Database and export integrity

## Scope and safety

Work is on `phase-5-data-export-integrity`, based on the approved Phase 4 commit. The local SQLite database was backed up using SQLite's backup API with a read-only source connection. The backup passed `integrity_check`. No migration was run against the production database, and no Neon connection was made.

The backup and test logs are in the sibling directory `nature-studio-phase5-backup-20261225-181228`. The backup is outside Git. Media files were not removed.

## Database

- Startup now runs Alembic upgrades in an explicit SQLite transaction. Migration failures stop startup and report an error.
- Unversioned SQLite databases are adopted only after a structural comparison with the initial migration. Unknown schemas are left untouched.
- Revision `0002_integrity` adds video and QA checksums, approval and export references, export integrity status and idempotency protection. Historical records remain intact.
- ORM validation checks job relationships and prevents edits or deletion of approval and audit history through application sessions.
- A copy of the existing database upgraded from `0001_initial_schema` to `0002_integrity`. Every original row and column matched across all 10 production tables. SQLite integrity and foreign-key checks passed. Alembic's model comparison reported no differences.
- Empty and unversioned legacy SQLite databases were also verified. The original Phase 4 ORM schema was tested separately for adoption.

## Reviews and exports

- Final approval requires passing QA for the current job and video, a matching displayed video reference, and the same SHA-256 checksum. Modified media must be recorded as a new video version and reviewed and approved again.
- Exports are staged, validated, journaled and published before the database transaction commits. Video, cover, manifest, ZIP entries and stored ZIP checksums are checked.
- Failed writes and database transactions roll back publication. Restart recovery removes identified incomplete operations and marks damaged verified exports invalid without deleting source media.
- Repeated requests reuse the verified export for the approved version. An additional export requires an explicit request.
- Existing approvals and exports remain available as legacy records. Legacy approvals cannot authorize new exports without a fresh QA review and approval. Use Retry on an unfinished legacy job to rerun QA.

## Verification

- Baseline before changes: 47 passed, 1 warning, 202.63 seconds.
- Added 13 integrity tests covering migration, preservation, rollback, review invalidation, missing media, export failures, recovery, duplicate prevention and audit history.
- Final complete suite: 60 passed, 1 warning, 199.55 seconds. The full log and JUnit results are `complete.log` and `complete.xml` in the backup directory.
- The existing Starlette HTTPX test-client deprecation warning remains.
- PostgreSQL/Neon and remote object storage were not tested. No paid APIs or publishing were used.

Phase 6 has not started.
