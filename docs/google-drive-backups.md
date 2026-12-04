# Google Drive PostgreSQL backups

A Render Cron Job creates an encrypted PostgreSQL backup every day and uploads it to a private Google Drive folder.

## 1. Google Drive setup

1. Create a Google Cloud project and enable the Google Drive API.
2. Create a service account and generate a JSON key.
3. Create a private Google Drive folder dedicated to ServerScope backups.
4. Share that folder with the service account's `client_email` as **Editor**.
5. Copy the folder ID from the folder URL.

Keep the service-account JSON key private. Never commit it, paste it into chat, or store it in the repository.

## 2. Create the encryption key

Generate a Fernet key on your own computer. Do not send it to anyone or commit it:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Save the output in a password manager. If this key is lost, the uploaded backups cannot be decrypted.

## 3. Render Cron Job

Create a new Cron Job in the same Render region as the ServerScope database.

- Repository: `n0va69749/ServerScope`
- Branch: `main` (after this change is merged)
- Runtime: Docker
- Dockerfile Path: `./Dockerfile.backup`
- Schedule: `30 18 * * *` (03:30 Korea Standard Time daily; Render schedules use UTC)
- Command: leave empty to use the Dockerfile CMD

Add these environment variables to the Cron Job:

- `DATABASE_URL`: the same private PostgreSQL connection string used by the web service
- `GOOGLE_SERVICE_ACCOUNT_JSON`: the complete service-account JSON key
- `GOOGLE_DRIVE_FOLDER_ID`: the destination folder ID
- `BACKUP_ENCRYPTION_KEY`: the generated Fernet key
- `BACKUP_RETENTION_DAYS`: `30` (optional; allowed range 7–365)

Add secrets only in the Render Cron Job's Environment page. Do not add them to GitHub. Prefer the private database URL when the Cron Job is in the same Render region.

## 4. Behavior

- Uses PostgreSQL 18 `pg_dump` in custom archive format.
- Validates the archive with `pg_restore --list`.
- Encrypts the dump with Fernet before uploading it.
- Uploads the encrypted `.dump.enc` file to the selected Drive folder.
- Only after a successful upload, deletes this tool's own backup files older than the retention window.
- Exits with an error if dump, validation, encryption, upload, or retention fails.

The Drive folder should be dedicated to ServerScope. Cleanup only targets files in that folder whose names begin with `serverscope-db-`.

## 5. Restore test

Download a `.dump.enc` file from Drive. On a trusted computer with Python and `cryptography` installed, decrypt it using the same key:

```python
from cryptography.fernet import Fernet

key = input("Backup encryption key: ").encode()
with open("serverscope-db.dump.enc", "rb") as source:
    encrypted = source.read()
with open("serverscope-db.dump", "wb") as target:
    target.write(Fernet(key).decrypt(encrypted))
```

Restore into a separate/new PostgreSQL 18 database, never directly into production:

```bash
pg_restore --clean --if-exists --no-owner --no-privileges --dbname="$RESTORE_DATABASE_URL" serverscope-db.dump
```

A backup is not considered proven until a restore test succeeds. Keep the encryption key separate from Google Drive and the Render service.
