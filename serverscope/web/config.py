from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    discord_client_id: str
    discord_client_secret: str
    discord_redirect_uri: str
    discord_bot_token: str
    session_secret: str
    database_url: str
    cookie_secure: bool
    bot_api_secret: str

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            discord_client_id=os.getenv("DISCORD_CLIENT_ID", ""),
            discord_client_secret=os.getenv("DISCORD_CLIENT_SECRET", ""),
            discord_redirect_uri=os.getenv("DISCORD_REDIRECT_URI", "http://localhost:8000/auth/callback"),
            discord_bot_token=os.getenv("DISCORD_BOT_TOKEN", ""),
            session_secret=os.getenv("SESSION_SECRET", ""),
            database_url=os.getenv("DATABASE_URL", "sqlite:///./serverscope.db"),
            cookie_secure=os.getenv("COOKIE_SECURE", "true").lower() in {"1", "true", "yes"},
            bot_api_secret=os.getenv("BOT_API_SECRET", ""),
        )

    @property
    def oauth_ready(self) -> bool:
        return bool(
            self.discord_client_id
            and self.discord_client_secret
            and self.discord_redirect_uri
            and len(self.session_secret) >= 32
        )
