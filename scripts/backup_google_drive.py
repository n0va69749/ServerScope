from __future__ import annotations

import json
import os
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

from cryptography.fernet import Fernet
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"
BACKUP_PREFIX = "serverscope-db-"


def required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"필수 환경변수가 설정되지 않았습니다: {name}")
    return value


def database_connection_env(database_url: str, password_file: Path) -> tuple[str, dict[str, str]]:
    normalized = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    parsed = urlparse(normalized)
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname or not parsed.path.strip("/"):
        raise RuntimeError("DATABASE_URL은 PostgreSQL 연결 주소여야 합니다.")

    password = unquote(parsed.password or "")
    if password:
        def escape_pgpass(value: str) -> str:
            return value.replace("\\", "\\\\").replace(":", "\\:")

        database = parsed.path.lstrip("/").split("?", 1)[0]
        password_file.write_text(
            ":".join([
                escape_pgpass(parsed.hostname),
                str(parsed.port or 5432),
                escape_pgpass(database),
                escape_pgpass(unquote(parsed.username or "")),
                escape_pgpass(password),
            ]) + "\n",
            encoding="utf-8",
        )
        password_file.chmod(0o600)

    env = os.environ.copy()
    env["PGPASSFILE"] = str(password_file)
    return normalized, env


def make_drive_service():
    raw = required_env("GOOGLE_SERVICE_ACCOUNT_JSON")
    try:
        info = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError("GOOGLE_SERVICE_ACCOUNT_JSON이 올바른 JSON이 아닙니다.") from exc

    credentials = service_account.Credentials.from_service_account_info(
        info, scopes=[DRIVE_SCOPE]
    )
    return build("drive", "v3", credentials=credentials, cache_discovery=False)


def upload_backup(service, file_path: Path, folder_id: str) -> str:
    metadata = {
        "name": file_path.name,
        "mimeType": "application/octet-stream",
        "parents": [folder_id],
        "description": "Encrypted ServerScope PostgreSQL automated backup",
    }
    media = MediaFileUpload(
        str(file_path), mimetype="application/octet-stream", resumable=True
    )
    created = service.files().create(
        body=metadata,
        media_body=media,
        fields="id,name,size,createdTime",
        supportsAllDrives=True,
    ).execute()
    if not created.get("id"):
        raise RuntimeError("Google Drive가 백업 파일 ID를 반환하지 않았습니다.")
    return created["id"]


def prune_old_backups(service, folder_id: str, retention_days: int) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    query = (
        f"'{folder_id}' in parents and trashed = false "
        f"and name contains '{BACKUP_PREFIX}'"
    )
    page_token = None
    deleted = 0
    while True:
        response = service.files().list(
            q=query,
            pageSize=100,
            pageToken=page_token,
            orderBy="createdTime",
            fields="nextPageToken,files(id,name,createdTime)",
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        ).execute()
        for item in response.get("files", []):
            name = item.get("name", "")
            created = item.get("createdTime")
            if not name.startswith(BACKUP_PREFIX) or not created:
                continue
            created_at = datetime.fromisoformat(created.replace("Z", "+00:00"))
            if created_at < cutoff:
                service.files().delete(
                    fileId=item["id"], supportsAllDrives=True
                ).execute()
                deleted += 1
        page_token = response.get("nextPageToken")
        if not page_token:
            break
    return deleted


def main() -> None:
    database_url = required_env("DATABASE_URL")
    folder_id = required_env("GOOGLE_DRIVE_FOLDER_ID")
    encryption_key = required_env("BACKUP_ENCRYPTION_KEY")
    retention_days = int(os.getenv("BACKUP_RETENTION_DAYS", "30"))
    if not 7 <= retention_days <= 365:
        raise RuntimeError("BACKUP_RETENTION_DAYS는 7~365 사이여야 합니다.")

    try:
        cipher = Fernet(encryption_key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise RuntimeError("BACKUP_ENCRYPTION_KEY 형식이 올바르지 않습니다.") from exc

    now = datetime.now(timezone.utc)
    filename = f"{BACKUP_PREFIX}{now:%Y%m%dT%H%M%SZ}.dump.enc"

    with tempfile.TemporaryDirectory(prefix="serverscope-backup-") as temp_dir:
        temp = Path(temp_dir)
        dump_path = temp / "database.dump"
        encrypted_path = temp / filename
        password_file = temp / ".pgpass"
        dbname, env = database_connection_env(database_url, password_file)

        subprocess.run(
            [
                "pg_dump",
                "--no-password",
                "--format=custom",
                "--compress=6",
                "--file",
                str(dump_path),
                "--dbname",
                dbname,
            ],
            env=env,
            check=True,
            timeout=60 * 60,
        )
        if not dump_path.is_file() or dump_path.stat().st_size == 0:
            raise RuntimeError("pg_dump 결과 파일이 비어 있습니다.")

        subprocess.run(
            ["pg_restore", "--list", str(dump_path)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=120,
        )

        encrypted_path.write_bytes(cipher.encrypt(dump_path.read_bytes()))
        encrypted_size = encrypted_path.stat().st_size

        drive = make_drive_service()
        file_id = upload_backup(drive, encrypted_path, folder_id)
        deleted = prune_old_backups(drive, folder_id, retention_days)

    print(
        f"BACKUP_SUCCESS name={filename} bytes={encrypted_size} "
        f"drive_file_id={file_id} old_backups_deleted={deleted}"
    )


if __name__ == "__main__":
    main()
