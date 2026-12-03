from __future__ import annotations

import html
import hmac
import json
import secrets
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from serverscope import AuditEngine
from .config import Settings
from .database import Base, build_database
from .discord_api import DiscordAPIError, DiscordBotClient, MANAGE_GUILD, ADMINISTRATOR
from .models import AuditRun, GuildAccess, User

ROOT = Path(__file__).resolve().parent
settings = Settings.from_env()
engine, SessionLocal = build_database(settings.database_url)

app = FastAPI(title="ServerScope", docs_url=None, redoc_url=None)
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.session_secret or "development-only-change-this-secret-please",
    session_cookie="serverscope_session",
    max_age=60 * 60 * 24 * 7,
    same_site="lax",
    https_only=settings.cookie_secure,
)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
templates = Jinja2Templates(directory=ROOT / "templates")


@app.on_event("startup")
def create_tables() -> None:
    Base.metadata.create_all(bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    user_id = request.session.get("user_id")
    if not user_id:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    user = db.get(User, str(user_id))
    if user is None:
        request.session.clear()
        raise HTTPException(status_code=401, detail="세션이 만료되었습니다.")
    return user


def csrf_token(request: Request) -> str:
    token = request.session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf_token"] = token
    return token


def require_csrf(request: Request) -> None:
    expected = request.session.get("csrf_token", "")
    supplied = request.headers.get("x-csrf-token", "")
    if not expected or not supplied or not hmac.compare_digest(expected, supplied):
        raise HTTPException(status_code=403, detail="요청 검증에 실패했습니다. 페이지를 새로고침해 주세요.")


def oauth_url(state: str) -> str:
    query = urlencode({
        "client_id": settings.discord_client_id,
        "redirect_uri": settings.discord_redirect_uri,
        "response_type": "code",
        "scope": "identify guilds",
        "state": state,
        "prompt": "consent",
    })
    return f"https://discord.com/oauth2/authorize?{query}"


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db)):
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.get(User, str(user_id))
        if user is None:
            request.session.clear()
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "user": user,
            "csrf": csrf_token(request),
            "oauth_ready": settings.oauth_ready,
        },
    )


@app.get("/auth/login")
def login(request: Request):
    if not settings.oauth_ready:
        raise HTTPException(status_code=503, detail="Discord OAuth 설정이 완료되지 않았습니다.")
    state = secrets.token_urlsafe(32)
    request.session["oauth_state"] = state
    return RedirectResponse(oauth_url(state), status_code=302)


@app.get("/auth/callback")
def oauth_callback(request: Request, code: str = "", state: str = "", db: Session = Depends(get_db)):
    expected = request.session.pop("oauth_state", "")
    if not code or not state or not expected or not hmac.compare_digest(expected, state):
        raise HTTPException(status_code=400, detail="OAuth state 검증에 실패했습니다. 다시 로그인해 주세요.")

    try:
        token_response = httpx.post(
            "https://discord.com/api/v10/oauth2/token",
            data={
                "client_id": settings.discord_client_id,
                "client_secret": settings.discord_client_secret,
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": settings.discord_redirect_uri,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=12.0,
        )
        token_response.raise_for_status()
        access_token = token_response.json()["access_token"]
        headers = {"Authorization": f"Bearer {access_token}"}
        profile_response = httpx.get("https://discord.com/api/v10/users/@me", headers=headers, timeout=12.0)
        guild_response = httpx.get("https://discord.com/api/v10/users/@me/guilds", headers=headers, timeout=12.0)
        profile_response.raise_for_status()
        guild_response.raise_for_status()
        profile = profile_response.json()
        guilds = guild_response.json()
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Discord 계정을 확인하지 못했습니다. 잠시 후 다시 시도해 주세요.") from exc

    user_id = str(profile["id"])
    user = db.get(User, user_id)
    if user is None:
        user = User(discord_id=user_id, username=profile.get("username", "Discord user"))
        db.add(user)
    user.username = profile.get("username", "Discord user")
    user.global_name = profile.get("global_name")
    user.avatar = profile.get("avatar")
    user.updated_at = datetime.now(timezone.utc)

    db.execute(delete(GuildAccess).where(GuildAccess.user_id == user_id))
    for guild in guilds:
        permissions = int(guild.get("permissions", "0"))
        if guild.get("owner") or permissions & (MANAGE_GUILD | ADMINISTRATOR):
            db.add(GuildAccess(
                user_id=user_id,
                guild_id=str(guild["id"]),
                name=guild.get("name", "Unknown server"),
                icon=guild.get("icon"),
                owner=bool(guild.get("owner")),
                permissions=str(permissions),
                updated_at=datetime.now(timezone.utc),
            ))
    db.commit()

    request.session.clear()
    request.session["user_id"] = user_id
    csrf_token(request)
    return RedirectResponse("/", status_code=303)


@app.post("/auth/logout")
def logout(request: Request):
    require_csrf(request)
    request.session.clear()
    return RedirectResponse("/", status_code=303)


@app.get("/api/me")
def api_me(user: User = Depends(current_user)):
    avatar_url = (
        f"https://cdn.discordapp.com/avatars/{user.discord_id}/{user.avatar}.png?size=96"
        if user.avatar else None
    )
    return {"id": user.discord_id, "username": user.global_name or user.username, "avatar": avatar_url}


def _guild_access(db: Session, user: User, guild_id: str) -> GuildAccess:
    access = db.scalar(
        select(GuildAccess).where(
            GuildAccess.user_id == user.discord_id,
            GuildAccess.guild_id == guild_id,
        )
    )
    if access is None:
        raise HTTPException(status_code=404, detail="관리 권한이 있는 서버를 찾을 수 없습니다.")
    return access


def _bot_client() -> DiscordBotClient:
    try:
        return DiscordBotClient(settings.discord_bot_token)
    except DiscordAPIError as exc:
        raise HTTPException(status_code=503, detail="봇 토큰 설정이 필요합니다.") from exc


@app.get("/api/guilds")
def api_guilds(user: User = Depends(current_user), db: Session = Depends(get_db)):
    guilds = db.scalars(
        select(GuildAccess).where(GuildAccess.user_id == user.discord_id).order_by(GuildAccess.name)
    ).all()
    client = None
    try:
        if settings.discord_bot_token:
            client = _bot_client()
        result = []
        for guild in guilds:
            installed = client.is_in_guild(guild.guild_id) if client else False
            result.append({
                "id": guild.guild_id,
                "name": guild.name,
                "icon": (
                    f"https://cdn.discordapp.com/icons/{guild.guild_id}/{guild.icon}.png?size=128"
                    if guild.icon else None
                ),
                "owner": guild.owner,
                "bot_installed": installed,
            })
        return {"guilds": result}
    except DiscordAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        if client:
            client.close()


def _serialize_report(report) -> dict:
    return {
        "guild_id": str(report.guild_id),
        "guild_name": report.guild_name,
        "score": report.score,
        "scoring_version": report.scoring_version,
        "collection_complete": report.collection_complete,
        "collection_notes": list(report.collection_notes),
        "scanned_roles": report.scanned_roles,
        "scanned_channels": report.scanned_channels,
        "skipped_channels": report.skipped_channels,
        "counts": report.counts,
        "findings": [
            {
                "rule_id": item.rule_id,
                "title": item.title,
                "description": item.description,
                "recommendation": item.recommendation,
                "severity": item.severity.value,
                "resource_type": item.resource_type,
                "resource_id": item.resource_id,
                "resource_name": item.resource_name,
                "evidence": item.evidence,
            }
            for item in report.findings
        ],
    }


@app.post("/api/guilds/{guild_id}/audit")
def run_audit(
    guild_id: str,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    require_csrf(request)
    _guild_access(db, user, guild_id)
    client = _bot_client()
    try:
        snapshot = client.build_snapshot(guild_id)
        report = AuditEngine().run(snapshot)
    except DiscordAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        client.close()

    payload = _serialize_report(report)
    run = AuditRun(
        id=str(uuid.uuid4()),
        user_id=user.discord_id,
        guild_id=guild_id,
        guild_name=report.guild_name,
        score=report.score,
        result_json=json.dumps(payload, ensure_ascii=False),
    )
    db.add(run)
    db.commit()
    return {"id": run.id, "created_at": run.created_at.isoformat(), "report": payload}


@app.get("/api/guilds/{guild_id}/audits")
def guild_audit_history(
    guild_id: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    _guild_access(db, user, guild_id)
    runs = db.scalars(
        select(AuditRun)
        .where(AuditRun.user_id == user.discord_id, AuditRun.guild_id == guild_id)
        .order_by(AuditRun.created_at.desc())
        .limit(20)
    ).all()
    return {
        "audits": [
            {"id": run.id, "guild_name": run.guild_name, "score": run.score, "created_at": run.created_at.isoformat()}
            for run in runs
        ]
    }


@app.get("/api/audits/{audit_id}")
def get_audit(
    audit_id: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    run = db.get(AuditRun, audit_id)
    if run is None or run.user_id != user.discord_id:
        raise HTTPException(status_code=404, detail="검사 기록을 찾을 수 없습니다.")
    return {"id": run.id, "report": json.loads(run.result_json)}


@app.get("/health")
def health():
    return {"status": "ok", "service": "serverscope-web"}


@app.exception_handler(HTTPException)
async def http_error_handler(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api/"):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    message = html.escape(str(exc.detail))
    return HTMLResponse(
        f"""<!doctype html><html lang="ko"><meta charset="utf-8"><title>ServerScope</title>
        <body style="font:16px system-ui;background:#111116;color:#eee;padding:48px">
        <h1>요청을 처리하지 못했습니다</h1><p>{message}</p><a href="/" style="color:#b6a0ff">대시보드로 돌아가기</a></body></html>""",
        status_code=exc.status_code,
    )
