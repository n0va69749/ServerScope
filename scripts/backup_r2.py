#!/usr/bin/env python3
"""Create an encrypted PostgreSQL custom-format backup and upload it to Cloudflare R2."""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit
from uuid import uuid4

import boto3
from botocore.config import Config
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

LOG = logging.getLogger("serverscope.backup")
MAGIC = b"SSB1"
CHUNK_SIZE = 1024 * 1024


def required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Required environment variable is missing: {name}")
    return value


def pg_connection() -> tuple[str, str]:
    raw = required_env("DATABASE_URL")
    parsed = urlsplit(raw)
    if parsed.scheme not in {"postgres", "postgresql", "postgresql+psycopg"}:
        raise RuntimeError("DATABASE_URL must be a PostgreSQL connection URL")
    if not parsed.hostname or not parsed.path.strip("/"):
        raise RuntimeError("DATABASE_URL must include a database host and name")

    password = unquote(parsed.password or "")
    username = unquote(parsed.username or "")
    host = parsed.hostname
    port = str(parsed.port or 5432)
    database = unquote(parsed.path.lstrip("/").split("/", 1)[0])

    # pg_dump uses libpq, so remove SQLAlchemy's driver suffix and the password.
    query = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True)
             if key.lower() != "password"]
    safe_url = urlunsplit((
        "postgresql",
        f"{quote(username, safe='')}@{host}:{port}" if username else f"{host}:{port}",
        "/" + quote(database, safe=""),
        urlencode(query),
        "",
    ))

    def pgpass_escape(value: str) -> str:
        return value.replace("\\", "\\\\").replace(":", "\\:")

    pgpass_line = ":".join(pgpass_escape(part) for part in
                           (host, port, database, username, password))
    return safe_url, pgpass_line


def run(command: list[str], *, env: dict[str, str] | None = None) -> None:
    LOG.info("Running: %s", command[0])
    subprocess.run(command, check=True, env=env, stdout=subprocess.PIPE,
                   stderr=subprocess.PIPE, text=True)


def encrypt_file(source: Path, destination: Path, key: bytes) -> str:
    """Stream AES-256-GCM encryption; return SHA-256 of the encrypted file."""
    key_bytes = base64.urlsafe_b64decode(key)
    if len(key_bytes) != 32:
        raise RuntimeError("BACKUP_ENCRYPTION_KEY must decode to exactly 32 bytes")

    nonce = os.urandom(12)
    encryptor = Cipher(algorithms.AES(key_bytes), modes.GCM(nonce)).encryptor()
    with source.open("rb") as src, destination.open("wb") as dst:
        dst.write(MAGIC)
        dst.write(nonce)
        while chunk := src.read(CHUNK_SIZE):
            dst.write(encryptor.update(chunk))
        dst.write(encryptor.finalize())
        dst.write(encryptor.tag)

    digest = hashlib.sha256()
    with destination.open("rb") as encrypted_file:
        while chunk := encrypted_file.read(CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(message)s",
    )

    endpoint = required_env("R2_ENDPOINT_URL").rstrip("/")
    access_key = required_env("R2_ACCESS_KEY_ID")
    secret_key = required_env("R2_SECRET_ACCESS_KEY")
    bucket = required_env("R2_BUCKET_NAME")
    encryption_key = required_env("BACKUP_ENCRYPTION_KEY").encode("ascii")
    retention_days = int(os.environ.get("BACKUP_RETENTION_DAYS", "30"))
    prefix = os.environ.get("R2_PREFIX", "serverscope/postgres").strip("/")
    if not 7 <= retention_days <= 365:
        raise RuntimeError("BACKUP_RETENTION_DAYS must be between 7 and 365")

    database_url, pgpass_line = pg_connection()
    now = datetime.now(timezone.utc)
    object_key = (
        f"{prefix}/{now:%Y/%m/%d}/"
        f"serverscope-{now:%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}.dump.enc"
    )

    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="auto",
        config=Config(
            signature_version="s3v4",
            retries={"max_attempts": 5, "mode": "standard"},
            connect_timeout=15,
            read_timeout=120,
        ),
    )

    with tempfile.TemporaryDirectory(prefix="serverscope-backup-") as temp_dir:
        temp = Path(temp_dir)
        dump_path = temp / "database.dump"
        encrypted_path = temp / "database.dump.enc"
        pgpass_path = temp / ".pgpass"
        pgpass_path.write_text(pgpass_line + "\n", encoding="utf-8")
        pgpass_path.chmod(0o600)

        command_env = os.environ.copy()
        command_env["PGPASSFILE"] = str(pgpass_path)
        run([
            "pg_dump", "--no-password", "--format=custom", "--compress=6",
            "--file", str(dump_path), "--dbname", database_url,
        ], env=command_env)
        run(["pg_restore", "--list", str(dump_path)])

        digest = encrypt_file(dump_path, encrypted_path, encryption_key)

        LOG.info("Uploading encrypted backup to R2: %s", object_key)
        client.upload_file(
            str(encrypted_path),
            bucket,
            object_key,
            ExtraArgs={
                "ContentType": "application/octet-stream",
                "Metadata": {"sha256": digest, "format": "aes-256-gcm-stream-v1"},
            },
        )

        # Do not run retention cleanup unless the newly uploaded object is verified.
        uploaded = client.head_object(Bucket=bucket, Key=object_key)
        if uploaded.get("ContentLength") != encrypted_path.stat().st_size:
            raise RuntimeError("R2 upload verification failed: object size mismatch")
        if uploaded.get("Metadata", {}).get("sha256") != digest:
            raise RuntimeError("R2 upload verification failed: checksum metadata mismatch")

    LOG.info("Backup uploaded and verified: %s", object_key)

    cutoff = now - timedelta(days=retention_days)
    paginator = client.get_paginator("list_objects_v2")
    expired: list[str] = []
    for page in paginator.paginate(Bucket=bucket, Prefix=f"{prefix}/"):
        for item in page.get("Contents", []):
            key = item.get("Key", "")
            modified = item.get("LastModified")
            if key.endswith(".dump.enc") and key != object_key and modified and modified < cutoff:
                expired.append(key)

    # Delete in small batches. R2's DeleteObjects endpoint accepts up to 1000 keys.
    for offset in range(0, len(expired), 1000):
        batch = expired[offset:offset + 1000]
        response = client.delete_objects(
            Bucket=bucket,
            Delete={"Objects": [{"Key": key} for key in batch], "Quiet": False},
        )
        errors = response.get("Errors", [])
        if errors:
            # Do not report a successful retention cleanup when R2 rejected deletions.
            failed_keys = [item.get("Key", "<unknown>") for item in errors]
            raise RuntimeError(
                "R2 retention cleanup failed for "
                f"{len(errors)} object(s): {', '.join(failed_keys[:10])}"
            )
    LOG.info("Retention cleanup complete; deleted %d expired backup(s)", len(expired))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        LOG.exception("PostgreSQL backup failed")
        raise
