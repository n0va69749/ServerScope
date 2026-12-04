# Cloudflare R2 PostgreSQL backups

ServerScope uses a separate Render Cron Job to create encrypted PostgreSQL custom-format backups and upload them to a private Cloudflare R2 bucket. The backup job is isolated from the web service and Discord worker.

## What it does

- Runs `pg_dump --format=custom --compress=6` against the Render PostgreSQL database.
- Checks that the dump can be read by `pg_restore --list`.
- Encrypts the dump with streaming AES-256-GCM before it leaves the Render job container; database size does not determine encryption memory use.
- Uploads the encrypted file to R2 using its S3-compatible API.
- Verifies the uploaded object's size and SHA-256 metadata before retention cleanup.
- Deletes only expired `.dump.enc` objects under the configured ServerScope prefix, after a successful verified upload.
- Keeps 30 days by default. Configure 7–365 days with `BACKUP_RETENTION_DAYS`.

The job does not change application tables or data. Render Cron Jobs have no persistent disk, so the temporary dump is removed when the job exits.

## 1. Create an R2 bucket and API token

In Cloudflare Dashboard, open **Storage & databases → R2 Object Storage** and create a private bucket, for example `serverscope-db-backups`. Do not enable public access or publish an `r2.dev` URL.

Create an R2 API token with **Object Read & Write** permissions, scoped to this bucket only. Save the Access Key ID and Secret Access Key securely; Cloudflare only shows the secret at creation time.

Record:
- Account ID
- Bucket name
- Access Key ID
- Secret Access Key
- S3 endpoint: `https://<ACCOUNT_ID>.r2.cloudflarestorage.com`

Use the S3 endpoint shown by Cloudflare for the bucket's jurisdiction, if applicable.

## 2. Generate the encryption key

Generate a Fernet-compatible 32-byte key on a trusted local machine where it will not be committed to Git:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

The backup uses the decoded 32-byte key with streaming AES-256-GCM. Keep this key separately from the R2 credentials. Store it in a password manager or another secure location. If the key is lost, the backup files cannot be decrypted. Never put it in GitHub, source code, screenshots, or chat.

## 3. Create a Render Cron Job

After this change is merged to `main`, create a Cron Job in the same Render workspace and region as the PostgreSQL database:

- Runtime: Docker
- Repository: `n0va69749/ServerScope`
- Branch: `main`
- Dockerfile path: `./Dockerfile.backup`
- Schedule: `30 18 * * *` (03:30 Korea Standard Time)
- No persistent disk

Set these environment variables on the Cron Job:

| Variable | Value |
|---|---|
| `DATABASE_URL` | Private PostgreSQL URL from the existing ServerScope web service |
| `R2_ENDPOINT_URL` | `https://<ACCOUNT_ID>.r2.cloudflarestorage.com` |
| `R2_ACCESS_KEY_ID` | R2 Access Key ID |
| `R2_SECRET_ACCESS_KEY` | R2 Secret Access Key |
| `R2_BUCKET_NAME` | Bucket name |
| `BACKUP_ENCRYPTION_KEY` | Locally generated key |
| `R2_PREFIX` | `serverscope/postgres` |
| `BACKUP_RETENTION_DAYS` | `30` |

Use the database's **internal/private** connection string because the Cron Job is in the same Render region. Do not copy the database URL into GitHub or chat. Do not reuse the web service's public URL.

## 4. Test before relying on scheduled backups

Trigger one manual run. Confirm:
1. The Render run exits successfully.
2. A new `.dump.enc` object appears under `serverscope/postgres/` in R2.
3. The log says the upload was verified.
4. A restore test succeeds against a separate, disposable PostgreSQL database.

A successful upload alone does not prove that a restore will work. Do not test restoration against the live production database.

## Restore procedure

1. Download the required `.dump.enc` object from the private R2 bucket to a trusted local machine.
2. Decrypt it locally with the original key:

```python
import base64
from pathlib import Path
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

key = base64.urlsafe_b64decode(input("Backup key: ").strip().encode("ascii"))
encrypted_path = Path("backup.dump.enc")
output_path = Path("backup.dump")

with encrypted_path.open("rb") as src:
    if src.read(4) != b"SSB1":
        raise ValueError("Unknown backup format")
    nonce = src.read(12)
    src.seek(-16, 2)
    tag = src.read(16)
    src.seek(16)
    remaining = encrypted_path.stat().st_size - 32
    decryptor = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
    with output_path.open("wb") as dst:
        while remaining:
            chunk = src.read(min(1024 * 1024, remaining))
            if not chunk:
                raise ValueError("Unexpected end of encrypted backup")
            remaining -= len(chunk)
            dst.write(decryptor.update(chunk))
        dst.write(decryptor.finalize())
```

3. Restore into a new, empty PostgreSQL database using a compatible PostgreSQL client:

```bash
pg_restore --no-owner --no-privileges --dbname="<DISPOSABLE_DATABASE_URL>" backup.dump
```

Keep the encryption key separate from the bucket and its credentials. Periodically perform a restore test, and rotate R2 credentials if they are exposed.

## Cost and retention

R2 Standard currently includes 10 GB-month of storage, 1 million Class A operations, and 10 million Class B operations per month; internet egress is free. Usage above the free allowance is billed. Actual cost depends on backup size and retained history. See the [R2 pricing documentation](https://developers.cloudflare.com/r2/pricing/).

Render Cron Jobs have a minimum charge of US$1 per month per Cron Job service, even if actual runtime is brief. Confirm the current pricing before creating the service. Cloudflare may also require R2 activation and billing details before issuing S3 credentials. Any billing or payment setup should be handled with a parent or guardian.

This backup job is not active until the PR is merged, the Render Cron Job is configured, and a manual backup plus restore test succeeds.
