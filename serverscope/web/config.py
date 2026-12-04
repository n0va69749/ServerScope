from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlparse


@dataclass(frozen=True)
class Settings:
    discord_client_id: str
    discord_client_secret: str
    discord_redirect_uri: str
    session_secret: str
    database_url: str
    cookie_secure: bool
    bot_api_secret: str
    toss_client_key: str = ""
    toss_secret_key: str = ""
    toss_mode: str = "test"
    billing_encryption_key: str = ""
    public_base_url: str = "https://serverscope.onrender.com"
    toss_billing_enabled: bool = False
    billing_cron_secret: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            discord_client_id=os.getenv("DISCORD_CLIENT_ID", ""),
            discord_client_secret=os.getenv("DISCORD_CLIENT_SECRET", ""),
            discord_redirect_uri=os.getenv("DISCORD_REDIRECT_URI", "").strip(),
            session_secret=os.getenv("SESSION_SECRET", ""),
            database_url=os.getenv("DATABASE_URL", "sqlite:///./serverscope.db"),
            cookie_secure=os.getenv("COOKIE_SECURE", "true").lower() in {"1", "true", "yes"},
            bot_api_secret=os.getenv("BOT_API_SECRET", ""),
            toss_client_key=os.getenv("TOSS_PAYMENTS_CLIENT_KEY", ""),
            toss_secret_key=os.getenv("TOSS_PAYMENTS_SECRET_KEY", ""),
            toss_mode=os.getenv("TOSS_PAYMENTS_MODE", "test").strip().lower(),
            billing_encryption_key=os.getenv("BILLING_ENCRYPTION_KEY", ""),
            public_base_url=os.getenv("PUBLIC_BASE_URL", "https://serverscope.onrender.com").rstrip("/"),
            toss_billing_enabled=os.getenv("TOSS_BILLING_ENABLED", "false").strip().lower() in {"1", "true", "yes"},
            billing_cron_secret=os.getenv("BILLING_CRON_SECRET", ""),
        )

    @property
    def toss_test_ready(self) -> bool:
        # This first implementation deliberately refuses live keys and live mode.
        return bool(
            self.toss_mode == "test"
            and self.toss_client_key.startswith("test_")
            and self.toss_secret_key.startswith("test_")
        )

    @property
    def billing_storage_ready(self) -> bool:
        if not self.billing_encryption_key:
            return False
        try:
            from cryptography.fernet import Fernet
            Fernet(self.billing_encryption_key.encode("ascii"))
            return True
        except (ValueError, TypeError, UnicodeEncodeError):
            return False

    @property
    def toss_billing_ready(self) -> bool:
        return bool(
            self.toss_test_ready
            and self.toss_billing_enabled
            and self.toss_secret_key.startswith("test_sk")
            and self.billing_storage_ready
            and len(self.billing_cron_secret) >= 32
        )

    @property
    def oauth_ready(self) -> bool:
        redirect = urlparse(self.discord_redirect_uri)
        secure_redirect = redirect.scheme == "https" and bool(redirect.hostname)
        local_dev_redirect = (
            not self.cookie_secure
            and redirect.scheme == "http"
            and redirect.hostname in {"localhost", "127.0.0.1"}
        )
        valid_redirect = (
            redirect.path == "/auth/callback"
            and not redirect.username
            and not redirect.password
            and not redirect.fragment
            and (secure_redirect or local_dev_redirect)
        )
        return bool(
            self.discord_client_id
            and self.discord_client_secret
            and valid_redirect
            and len(self.session_secret) >= 32
        )
