# Google Drive PostgreSQL backups

This repository includes a Render Cron Job image for daily PostgreSQL backups.

## Required Google Drive setup

1. Create a Google Cloud project and enable the Google Drive API.
2. Create a service account and generate a JSON key.
3. Create a private Google Drive folder for backups.
4. Share that folder with the service account's `client_email` as **Editor**.
5. Copy the folder ID from the Drive folder URL.

The service account key is a secret. Do not commit it, paste it into chat, or add it to a repository file.

## Render Cron Job

Create a new Cron Job in the same Render region as the ServerScope database.

- Repository: `n0va69749/ServerScope`
- Branch: `main` (after this change is merged)
- Runtime: Docker
- Dockerfile Path: `./Dockerfile.backup`
- Schedule: `30 18 * * *` (03:30 Korea Standard Time, daily; Render schedules use UTC)
- Command: leave empty to use the Dockerfile CMD

Add these environment variables to the Cron Job:

- `DATABASE_URL`: use the same private PostgreSQL connection string as the web service
- `GOOGLE_SERVICE_ACCOUNT_JSON`: the complete service-account JSON key as one environment-variable value
- `GOOGLE_DRIVE_FOLDER_ID`: the destination folder ID
- `BACKUP_RETENTION_DAYS`: `30` (optional; allowed range 7–365)

Do not add the service account JSON to GitHub. Do not use the public database URL if the Cron Job can use the private connection string.

## Behavior

- Creates a PostgreSQL custom-format dump using PostgreSQL 18 client tools.
- Validates the dump with `pg_restore --list` before upload.
- Uploads the file to the selected Drive folder.
- Only after a successful upload, deletes this backup tool's own files older than the retention window.
- Fails the Cron Job run on any dump, validation, upload, or retention error.

The Drive folder should be dedicated to ServerScope backups. The retention cleanup only targets files in that folder whose names begin with `serverscope-db-`.

## Restore

Download a `.dump` file from Drive and restore it into a separate/new PostgreSQL database with PostgreSQL 18 client tools:

```bash
pg_restore --clean --if-exists --no-owner --no-privileges --dbname="$RESTORE_DATABASE_URL" serverscope-db-YYYYMMDDTHHMMSSZ.dump
```

Test restores against a separate database, never directly against the live production database.
