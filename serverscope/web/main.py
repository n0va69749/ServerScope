from __future__ import annotations

import html
import hmac
import json
import logging
import re
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlencode
from zoneinfo import ZoneInfo

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from .config import Settings
from .database import Base, build_database
from .discord_api import MANAGE_GUILD, ADMINISTRATOR
from .models import (
    AuditJob, AuditQuotaReservation, AuditRun, GuildAccess, PaymentSubscription, PlanUsage,
    RegisteredGuild, ScheduledAudit, User, UserPlan, WorkerGuild, WorkerState, utcnow,
)
from .plans import PLAN_LIMITS, ensure_user_plan, get_plan_usage, plan_context, settle_audit_quota
from .payment_routes import build_payment_router
from .recurring_billing import build_recurring_router

ROOT = Path(__file__).resolve().parent
logger = logging.getLogger("serverscope.oauth")
settings = Settings.from_env()

# A 429 response from Discord must not trigger a burst of repeated OAuth
# exchanges. Keep a per-process cooldown and honor Discord's retry hints.
_OAUTH_RATE_LIMIT_LOCK = threading.Lock()
_oauth_rate_limit_until = 0.0
_OAUTH_RATE_LIMIT_FALLBACK_SECONDS = 60.0


def _discord_retry_after(response: httpx.Response) -> float:
    for header_name in ("Retry-After", "X-RateLimit-Reset-After"):
        raw_value = response.headers.get(header_name)
        if raw_value:
            try:
                return max(1.0, float(raw_value))
            except (TypeError, ValueError):
                pass
    try:
        payload = response.json()
    except (ValueError, TypeError):
        payload = {}
    if isinstance(payload, dict) and payload.get("retry_after") is not None:
        try:
            return max(1.0, float(payload["retry_after"]))
        except (TypeError, ValueError):
            pass
    return _OAUTH_RATE_LIMIT_FALLBACK_SECONDS


def _record_discord_oauth_rate_limit(response: httpx.Response) -> int:
    global _oauth_rate_limit_until
    retry_after = _discord_retry_after(response)
    with _OAUTH_RATE_LIMIT_LOCK:
        _oauth_rate_limit_until = max(_oauth_rate_limit_until, time.monotonic() + retry_after)
    return int(retry_after + 0.999)


def _discord_oauth_cooldown_remaining() -> int:
    with _OAUTH_RATE_LIMIT_LOCK:
        return max(0, int(_oauth_rate_limit_until - time.monotonic() + 0.999))


def _discord_error_code(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except (ValueError, TypeError):
        return ""
    if not isinstance(payload, dict):
        return ""
    error = payload.get("error") or payload.get("code") or ""
    return str(error)[:80]


def _check_discord_response(response: httpx.Response, stage: str) -> None:
    if response.status_code == 429:
        retry_after = _record_discord_oauth_rate_limit(response)
        scope = response.headers.get("X-RateLimit-Scope", "unknown")
        is_global = (
            response.headers.get("X-RateLimit-Global", "").lower() == "true"
            or scope.lower() == "global"
            or "global rate limits" in response.text.lower()
        )
        logger.warning(
            "Discord OAuth rate limited: stage=%s scope=%s global=%s retry_after_seconds=%s",
            stage,
            scope,
            is_global,
            retry_after,
        )
        raise HTTPException(
            status_code=503,
            detail=(
                f"Discord에서 요청을 일시적으로 제한하고 있습니다. "
                f"약 {retry_after}초 후 로그인 화면에서 다시 시도해 주세요."
            ),
            headers={"Retry-After": str(retry_after), "Cache-Control": "no-store"},
        )
    if not response.is_success:
        logger.warning(
            "Discord OAuth rejected: stage=%s status=%s error=%s",
            stage,
            response.status_code,
            _discord_error_code(response) or "unspecified",
        )
        response.raise_for_status()



engine, SessionLocal = build_database(settings.database_url)

app = FastAPI(title="ServerScope", docs_url=None, redoc_url=None)
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.session_secret or secrets.token_urlsafe(48),
    session_cookie="serverscope_session",
    max_age=60 * 60 * 24 * 7,
    same_site="lax",
    https_only=settings.cookie_secure,
)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
templates = Jinja2Templates(directory=ROOT / "templates")
app.include_router(build_payment_router(settings, SessionLocal, templates))
app.include_router(build_recurring_router(settings, SessionLocal))


@app.on_event("startup")
def create_tables() -> None:
    if settings.cookie_secure and len(settings.session_secret) < 32:
        raise RuntimeError("운영 환경에서는 32자 이상의 SESSION_SECRET 설정이 필요합니다.")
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


def require_worker(request: Request) -> None:
    expected = settings.bot_api_secret
    supplied = request.headers.get("authorization", "")
    if not expected:
        raise HTTPException(status_code=503, detail="CoreLab 연동용 BOT_API_SECRET 설정이 필요합니다.")
    if not supplied.startswith("Bearer ") or not hmac.compare_digest(
        expected, supplied.removeprefix("Bearer ").strip()
    ):
        raise HTTPException(status_code=401, detail="작업자 인증에 실패했습니다.")


def _worker_online(db: Session) -> bool:
    state = db.get(WorkerState, "primary")
    if state is None:
        return False
    last_seen = state.last_seen_at
    if last_seen.tzinfo is None:
        last_seen = last_seen.replace(tzinfo=timezone.utc)
    return (utcnow() - last_seen).total_seconds() <= 30


def _user_plan_snapshot(db: Session, user: User) -> dict:
    context = plan_context(db, user.discord_id)
    limits = PLAN_LIMITS[context["plan"]]
    usage = get_plan_usage(db, user.discord_id, context["period_start"])
    registered = db.scalars(
        select(RegisteredGuild.guild_id).where(RegisteredGuild.user_id == user.discord_id)
    ).all()
    used = usage.used_audits if usage else 0
    reserved = usage.reserved_audits if usage else 0
    return {
        "plan": context["plan"],
        "plan_name": {"free": "FREE", "plus": "PLUS", "pro": "PRO"}.get(context["plan"], "FREE"),
        "billing_interval": context["billing_interval"],
        "limits": {
            "servers": limits["servers"],
            "audits": limits["audits"],
            "history_limit": limits["history_limit"],
            "history_days": limits["history_days"],
        },
        "usage": {
            "registered_servers": len(registered),
            "eligible_servers": min(len(registered), limits["servers"]),
            "servers_over_limit": max(0, len(registered) - limits["servers"]),
            "audits_used": used,
            "audits_reserved": reserved,
            "audits_remaining": max(0, limits["audits"] - used - reserved),
        },
        "period": {
            "start": context["period_start"].isoformat(),
            "end": context["period_end"].isoformat(),
        },
    }


def _history_scope(db: Session, user: User) -> tuple[str, datetime | None, list[str]]:
    context = plan_context(db, user.discord_id)
    if context["plan"] in {"plus", "pro"}:
        days = PLAN_LIMITS[context["plan"]]["history_days"]
        return context["plan"], utcnow() - timedelta(days=days), []
    ids = db.scalars(
        select(AuditRun.id)
        .where(AuditRun.user_id == user.discord_id)
        .order_by(AuditRun.created_at.desc())
        .limit(3)
    ).all()
    return "free", None, list(ids)


def _guild_access(db: Session, user: User, guild_id: str) -> GuildAccess:
    access = db.scalar(
        select(GuildAccess).where(
            GuildAccess.user_id == user.discord_id,
            GuildAccess.guild_id == guild_id,
        )
    )
    if access is None:
        raise HTTPException(status_code=404, detail="관리 권한이 있는 서버를 찾을 수 없습니다.")
    refreshed_at = access.updated_at
    if refreshed_at.tzinfo is None:
        refreshed_at = refreshed_at.replace(tzinfo=timezone.utc)
    if (utcnow() - refreshed_at).total_seconds() > 15 * 60:
        raise HTTPException(
            status_code=403,
            detail="Discord 서버 관리 권한 정보가 오래되었습니다. 다시 로그인하여 권한을 갱신해 주세요.",
        )
    return access


def _next_scheduled_audit_time(frequency: str, run_time: str, now: datetime | None = None) -> datetime:
    hour, minute = (int(part) for part in run_time.split(":"))
    local_now = (now or utcnow()).astimezone(ZoneInfo("Asia/Seoul"))
    candidate = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if frequency == "daily":
        if candidate <= local_now:
            candidate += timedelta(days=1)
    else:
        days_until_monday = (7 - local_now.weekday()) % 7
        candidate += timedelta(days=days_until_monday)
        if candidate <= local_now:
            candidate += timedelta(days=7)
    return candidate.astimezone(timezone.utc)


def _enqueue_due_scheduled_audits(db: Session, now: datetime) -> int:
    due = db.scalars(
        select(ScheduledAudit)
        .where(ScheduledAudit.active.is_(True), ScheduledAudit.next_run_at <= now)
        .order_by(ScheduledAudit.next_run_at.asc())
        .limit(50)
        .with_for_update(skip_locked=True)
    ).all()
    queued = 0
    for schedule in due:
        context = plan_context(db, schedule.user_id, now)
        if context["plan"] != "pro":
            schedule.active = False
            schedule.last_status = "pro_required"
            schedule.updated_at = now
            continue
        registered = db.scalar(select(RegisteredGuild).where(
            RegisteredGuild.user_id == schedule.user_id,
            RegisteredGuild.guild_id == schedule.guild_id,
        ))
        if registered is None:
            schedule.active = False
            schedule.last_status = "server_unregistered"
            schedule.updated_at = now
            continue
        if db.get(WorkerGuild, schedule.guild_id) is None:
            schedule.next_run_at = _next_scheduled_audit_time(schedule.frequency, schedule.run_time, now)
            schedule.last_status = "bot_unavailable"
            schedule.updated_at = now
            continue

        db.scalar(select(User).where(User.discord_id == schedule.user_id).with_for_update())
        usage = get_plan_usage(db, schedule.user_id, context["period_start"], create=True)
        limits = PLAN_LIMITS["pro"]
        if usage.used_audits + usage.reserved_audits >= limits["audits"]:
            schedule.next_run_at = context["period_end"]
            schedule.last_status = "quota_wait"
            schedule.updated_at = now
            continue

        job_id = str(uuid.uuid4())
        db.add(AuditJob(id=job_id, user_id=schedule.user_id, guild_id=schedule.guild_id))
        db.flush()
        db.add(AuditQuotaReservation(
            job_id=job_id,
            user_id=schedule.user_id,
            period_start=context["period_start"],
            status="reserved",
        ))
        usage.reserved_audits += 1
        schedule.current_job_id = job_id
        schedule.last_run_at = now
        schedule.next_run_at = _next_scheduled_audit_time(schedule.frequency, schedule.run_time, now)
        schedule.last_status = "queued"
        schedule.updated_at = now
        queued += 1
    return queued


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


def bot_invite_url() -> str:
    """Build a least-privilege guild-install link for the ServerScope bot."""
    if not settings.discord_client_id:
        return ""
    query = urlencode({
        "client_id": settings.discord_client_id,
        "scope": "bot applications.commands",
        "permissions": "1024",
        "integration_type": "0",
        "disable_guild_select": "false",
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
            "bot_invite_url": bot_invite_url(),
        },
    )


@app.get("/home", response_class=HTMLResponse)
def public_home(request: Request, db: Session = Depends(get_db)):
    # Show the public landing view without discarding or hiding an existing login session.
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
            "public_landing": True,
            "csrf": csrf_token(request),
            "oauth_ready": settings.oauth_ready,
            "bot_invite_url": bot_invite_url(),
        },
    )


@app.get("/about", response_class=HTMLResponse)
def about_page(request: Request, db: Session = Depends(get_db)):
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.get(User, str(user_id))
        if user is None:
            request.session.clear()
    return templates.TemplateResponse(
        request=request,
        name="about.html",
        context={"user": user, "csrf": csrf_token(request)},
    )


@app.get("/pricing", response_class=HTMLResponse)
def pricing(request: Request):
    user_id = request.session.get("user_id")
    return templates.TemplateResponse(
        request=request,
        name="pricing.html",
        context={"logged_in": bool(user_id), "bot_invite_url": bot_invite_url()},
    )




@app.get("/plan-comparison", response_class=HTMLResponse)
def plan_comparison(request: Request):
    user_id = request.session.get("user_id")
    return templates.TemplateResponse(
        request=request,
        name="plan_comparison.html",
        context={"logged_in": bool(user_id), "bot_invite_url": bot_invite_url()},
    )

@app.get("/billing", response_class=HTMLResponse)
def billing_page(request: Request, db: Session = Depends(get_db)):
    user_id = request.session.get("user_id")
    if not user_id:
        return RedirectResponse("/auth/login", status_code=303)
    user = db.get(User, str(user_id))
    if user is None:
        request.session.clear()
        return RedirectResponse("/auth/login", status_code=303)

    record = ensure_user_plan(db, user.discord_id)
    context = plan_context(db, user.discord_id)
    db.commit()
    is_pro = context["plan"] == "pro"
    payment_subscription = db.get(PaymentSubscription, user.discord_id)
    recurring_status = payment_subscription.status if payment_subscription else "none"
    recurring_next_billing = payment_subscription.next_billing_at if payment_subscription else None
    return templates.TemplateResponse(
        request=request,
        name="billing.html",
        context={
            "user": user,
            "csrf": csrf_token(request),
            "plan_name": "PRO" if is_pro else "FREE",
            "plan_status": "이용 중" if is_pro else "기본 요금제 이용 중",
            "billing_interval": "월간" if record.billing_interval == "monthly" else "연간",
            "period_end": context["period_end"].astimezone(ZoneInfo("Asia/Seoul")).strftime("%Y년 %m월 %d일"),
            "subscription_connected": is_pro and record.subscription_status == "active",
            "payment_ready": settings.toss_test_ready,
            "recurring_ready": settings.toss_billing_ready,
            "recurring_status": recurring_status,
            "recurring_next_billing": (recurring_next_billing.astimezone(ZoneInfo("Asia/Seoul")).strftime("%Y년 %m월 %d일") if recurring_next_billing else None),
        },
    )


@app.get("/invite", response_class=HTMLResponse)
def invite_page(request: Request):
    invite_url = bot_invite_url()
    return templates.TemplateResponse(
        request=request,
        name="invite.html",
        context={
            "csrf": csrf_token(request),
            "invite_ready": bool(invite_url),
            "error": None,
        },
    )


@app.post("/invite/continue")
async def invite_continue(request: Request):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/x-www-form-urlencoded":
        raise HTTPException(status_code=415, detail="지원하지 않는 초대 요청 형식입니다.")
    body = await request.body()
    if len(body) > 8192:
        raise HTTPException(status_code=413, detail="초대 요청이 너무 큽니다.")
    form = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
    expected = request.session.get("csrf_token", "")
    supplied = form.get("csrf", [""])[0]
    if not expected or not supplied or not hmac.compare_digest(expected, supplied):
        raise HTTPException(status_code=403, detail="요청 검증에 실패했습니다. 페이지를 새로고침해 주세요.")

    if form.get("invite_ack", [""])[0] != "accepted":
        return templates.TemplateResponse(
            request=request,
            name="invite.html",
            context={
                "csrf": csrf_token(request),
                "invite_ready": bool(bot_invite_url()),
                "error": "봇이 요청하는 권한 안내를 확인해 주세요.",
            },
            status_code=400,
        )

    invite_url = bot_invite_url()
    if not invite_url:
        raise HTTPException(status_code=503, detail="Discord 봇 초대 설정이 완료되지 않았습니다.")
    return RedirectResponse(invite_url, status_code=302)


@app.get("/auth/login", response_class=HTMLResponse)
def login(request: Request, db: Session = Depends(get_db)):
    user_id = request.session.get("user_id")
    if user_id:
        if db.get(User, str(user_id)) is not None:
            return RedirectResponse("/", status_code=303)
        request.session.clear()
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "csrf": csrf_token(request),
            "oauth_ready": settings.oauth_ready,
            "error": None,
        },
    )


@app.post("/auth/login")
async def login_continue(request: Request):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/x-www-form-urlencoded":
        raise HTTPException(status_code=415, detail="지원하지 않는 로그인 요청 형식입니다.")
    body = await request.body()
    if len(body) > 8192:
        raise HTTPException(status_code=413, detail="로그인 요청이 너무 큽니다.")
    form = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
    expected = request.session.get("csrf_token", "")
    supplied = form.get("csrf", [""])[0]
    if not expected or not supplied or not hmac.compare_digest(expected, supplied):
        raise HTTPException(status_code=403, detail="요청 검증에 실패했습니다. 페이지를 새로고침해 주세요.")

    if form.get("consent", [""])[0] != "accepted":
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={
                "csrf": csrf_token(request),
                "oauth_ready": settings.oauth_ready,
                "error": "계속하려면 서비스 이용 안내와 개인정보 처리 안내를 확인해 주세요.",
            },
            status_code=400,
        )

    if not settings.oauth_ready:
        raise HTTPException(status_code=503, detail="Discord OAuth 설정이 완료되지 않았습니다.")

    state = secrets.token_urlsafe(32)
    request.session["oauth_state"] = state
    return RedirectResponse(oauth_url(state), status_code=302)


@app.get("/terms", response_class=HTMLResponse)
def terms_page(request: Request):
    sections = [
        {
            "title": "서비스 목적",
            "body": "ServerScope는 Discord 서버의 역할, 채널, 권한 구성과 같은 기술적 설정을 읽기 전용으로 점검하고 결과를 제공하는 서비스입니다.",
        },
        {
            "title": "정당한 이용 권한",
            "body": "이용자는 자신이 소유하거나 관리 권한을 보유한 Discord 서버만 연결하고 검사해야 합니다. 타인의 서버에 무단으로 접근하거나 서비스 기능을 악용해서는 안 됩니다.",
        },
        {
            "title": "검사 결과의 한계",
            "body": "검사 결과는 자동화된 설정 점검을 바탕으로 한 참고 정보이며, 서버의 안전이나 보안 상태를 보증하지 않습니다. 중요한 설정을 변경하기 전에는 서버 관리자가 직접 내용을 확인해야 합니다.",
        },
        {
            "title": "서비스 운영",
            "body": "서비스 점검, 장애 대응 또는 기능 개선을 위해 일부 기능이 일시적으로 제한될 수 있습니다. 서비스의 주요 기능이나 운영 방식이 바뀌면 이 안내도 함께 갱신됩니다.",
        },
    ]
    return templates.TemplateResponse(
        request=request,
        name="legal.html",
        context={"title": "서비스 이용약관", "eyebrow": "TERMS OF SERVICE", "sections": sections},
    )


@app.get("/privacy", response_class=HTMLResponse)
def privacy_page(request: Request):
    sections = [
        {
            "title": "처리하는 Discord 계정 정보",
            "body": "로그인 및 계정 확인을 위해 Discord 계정 고유 ID, 사용자명, 표시 이름, 프로필 이미지 정보를 처리합니다. Discord OAuth를 통해 확인되는 서버 목록 중 이용자가 소유하거나 관리 권한을 가진 서버의 ID, 이름, 아이콘, 소유 여부 및 권한 정보도 처리합니다.",
        },
        {
            "title": "서버 검사 정보",
            "body": "검사 기능 제공을 위해 서버의 역할·채널 구성, 권한 설정, 개별 멤버의 채널 권한 덮어쓰기 등 기술적 설정과 검사 결과를 처리합니다. 메시지 내용, DM, 첨부파일은 수집하거나 검사하지 않습니다.",
        },
        {
            "title": "처리 목적",
            "body": "처리 정보는 Discord 계정 인증, 관리 가능한 서버 표시, 서버 설정 검사, 검사 결과 및 이용 횟수 관리에 사용됩니다. ServerScope는 Discord 계정 비밀번호를 받거나 저장하지 않습니다.",
        },
        {
            "title": "보관 및 삭제 관련 안내",
            "body": "계정 정보, 서버 설정 정보 및 검사 기록은 서비스 기능 제공을 위해 데이터베이스에 저장됩니다. 현재 버전에는 이용자가 직접 계정이나 검사 기록을 삭제하는 기능이 없습니다. 구체적인 보관 기간과 삭제 요청 창구는 운영 정책으로 별도 확정·고지해야 합니다.",
        },
        {
            "title": "외부 서비스 이용",
            "body": "로그인 인증은 Discord OAuth를 통해 진행됩니다. 웹 서비스와 검사 작업 처리를 위해 호스팅 및 데이터베이스 사업자의 인프라를 이용할 수 있습니다.",
        },
    ]
    return templates.TemplateResponse(
        request=request,
        name="legal.html",
        context={"title": "개인정보 처리방침", "eyebrow": "PRIVACY NOTICE", "sections": sections},
    )


@app.get("/auth/callback")
def oauth_callback(request: Request, code: str = "", state: str = "", db: Session = Depends(get_db)):
    expected = request.session.pop("oauth_state", "")
    if not code or not state or not expected or not hmac.compare_digest(expected, state):
        raise HTTPException(status_code=400, detail="OAuth state 검증에 실패했습니다. 다시 로그인해 주세요.")

    remaining_cooldown = _discord_oauth_cooldown_remaining()
    if remaining_cooldown:
        raise HTTPException(
            status_code=503,
            detail=(
                f"Discord 요청 제한이 아직 해제되지 않았습니다. "
                f"약 {remaining_cooldown}초 후 로그인 화면에서 다시 시도해 주세요."
            ),
            headers={"Retry-After": str(remaining_cooldown), "Cache-Control": "no-store"},
        )

    oauth_stage = "token_exchange"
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
            headers={
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": "ServerScope (https://serverscope.onrender.com)",
            },
            timeout=httpx.Timeout(12.0, connect=5.0),
        )
        _check_discord_response(token_response, oauth_stage)
        token_payload = token_response.json()
        access_token = token_payload.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            logger.error("Discord OAuth token response omitted access_token")
            raise HTTPException(
                status_code=502,
                detail="Discord 인증 응답을 확인하지 못했습니다. 다시 로그인해 주세요.",
            )
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "User-Agent": "ServerScope (https://serverscope.onrender.com)",
        }

        oauth_stage = "profile_lookup"
        profile_response = httpx.get(
            "https://discord.com/api/v10/users/@me",
            headers=headers,
            timeout=httpx.Timeout(12.0, connect=5.0),
        )
        _check_discord_response(profile_response, oauth_stage)

        oauth_stage = "guild_lookup"
        guild_response = httpx.get(
            "https://discord.com/api/v10/users/@me/guilds",
            headers=headers,
            timeout=httpx.Timeout(12.0, connect=5.0),
        )
        _check_discord_response(guild_response, oauth_stage)

        profile = profile_response.json()
        guilds = guild_response.json()
        if not isinstance(profile, dict) or not profile.get("id") or not isinstance(guilds, list):
            logger.error("Discord OAuth returned an unexpected profile or guild response")
            raise HTTPException(
                status_code=502,
                detail="Discord 계정 정보를 올바르게 확인하지 못했습니다. 다시 로그인해 주세요.",
            )
    except httpx.HTTPStatusError as exc:
        logger.exception("Discord OAuth failed during %s with HTTP %s", oauth_stage, exc.response.status_code)
        raise HTTPException(
            status_code=502,
            detail=f"Discord 인증 단계({oauth_stage})에서 거부됐습니다. 잠시 후 다시 시도해 주세요.",
        ) from exc
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        logger.exception("Discord OAuth failed during %s (%s)", oauth_stage, type(exc).__name__)
        raise HTTPException(
            status_code=502,
            detail=f"Discord 인증 단계({oauth_stage})에서 통신 또는 응답 오류가 발생했습니다.",
        ) from exc

    user_id = str(profile["id"])
    user = db.get(User, user_id)
    if user is None:
        user = User(discord_id=user_id, username=profile.get("username", "Discord user"))
        db.add(user)
    user.username = profile.get("username", "Discord user")
    user.global_name = profile.get("global_name")
    user.avatar = profile.get("avatar")
    user.updated_at = utcnow()

    # Persist the parent user row before inserting GuildAccess rows that
    # reference it. Without this flush, SQLAlchemy may emit the child INSERTs
    # first because these models do not define an ORM relationship.
    db.flush()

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
                updated_at=utcnow(),
            ))
    db.commit()

    request.session.clear()
    request.session["user_id"] = user_id
    csrf_token(request)
    return RedirectResponse("/", status_code=303)


@app.post("/auth/logout")
async def logout(request: Request):
    # The drawer submits a standard HTML form, so its CSRF token is in the
    # URL-encoded body rather than the X-CSRF-Token request header.
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/x-www-form-urlencoded":
        raise HTTPException(status_code=415, detail="지원하지 않는 로그아웃 요청 형식입니다.")
    body = await request.body()
    if len(body) > 8192:
        raise HTTPException(status_code=413, detail="로그아웃 요청이 너무 큽니다.")
    form = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
    expected = request.session.get("csrf_token", "")
    supplied = form.get("csrf", [""])[0]
    if not expected or not supplied or not hmac.compare_digest(expected, supplied):
        raise HTTPException(status_code=403, detail="요청 검증에 실패했습니다. 페이지를 새로고침해 주세요.")
    request.session.clear()
    response = RedirectResponse("/", status_code=303)
    # Explicitly expire the browser cookie as well as clearing server-side
    # request state, so stale client cookies cannot keep the account signed in.
    response.delete_cookie(
        key="serverscope_session",
        path="/",
        secure=settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/me")
def api_me(user: User = Depends(current_user)):
    avatar_url = (
        f"https://cdn.discordapp.com/avatars/{user.discord_id}/{user.avatar}.png?size=96"
        if user.avatar else None
    )
    return {"id": user.discord_id, "username": user.global_name or user.username, "avatar": avatar_url}


@app.get("/api/plan")
def api_plan(user: User = Depends(current_user), db: Session = Depends(get_db)):
    snapshot = _user_plan_snapshot(db, user)
    db.commit()
    return snapshot


@app.get("/api/guilds")
def api_guilds(user: User = Depends(current_user), db: Session = Depends(get_db)):
    guilds = db.scalars(
        select(GuildAccess).where(GuildAccess.user_id == user.discord_id).order_by(GuildAccess.name)
    ).all()
    online = _worker_online(db)
    installed_ids = set()
    if online:
        installed_ids = set(db.scalars(select(WorkerGuild.guild_id)).all())
    plan_record = db.get(UserPlan, user.discord_id)
    effective_plan = plan_context(db, user.discord_id)["plan"] if plan_record else "free"
    server_limit = PLAN_LIMITS[effective_plan]["servers"]
    registered_rows = db.scalars(
        select(RegisteredGuild)
        .where(RegisteredGuild.user_id == user.discord_id)
        .order_by(RegisteredGuild.registered_at.asc(), RegisteredGuild.id.asc())
    ).all()
    registered_ids = {row.guild_id for row in registered_rows}
    eligible_ids = {row.guild_id for row in registered_rows[:server_limit]}
    return {
        "guilds": [
            {
                "id": guild.guild_id,
                "name": guild.name,
                "icon": (
                    f"https://cdn.discordapp.com/icons/{guild.guild_id}/{guild.icon}.png?size=128"
                    if guild.icon else None
                ),
                "owner": guild.owner,
                "bot_installed": online and guild.guild_id in installed_ids,
                "registered": guild.guild_id in registered_ids,
                "plan_eligible": guild.guild_id in eligible_ids,
            }
            for guild in guilds
        ],
        "worker_online": online,
    }


@app.post("/api/guilds/{guild_id}/register")
def register_guild(
    guild_id: str,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    require_csrf(request)
    access = _guild_access(db, user, guild_id)
    db.scalar(select(User).where(User.discord_id == user.discord_id).with_for_update())
    existing = db.scalar(select(RegisteredGuild).where(
        RegisteredGuild.user_id == user.discord_id,
        RegisteredGuild.guild_id == guild_id,
    ))
    if existing:
        return {"ok": True, "registered": True}
    if not _worker_online(db):
        raise HTTPException(status_code=503, detail="CoreLab 봇 연결을 확인한 뒤 서버를 등록해 주세요.")
    if db.get(WorkerGuild, guild_id) is None:
        raise HTTPException(status_code=409, detail="이 서버에 ServerScope 봇이 설치되어 있지 않습니다.")
    context = plan_context(db, user.discord_id)
    limit = PLAN_LIMITS[context["plan"]]["servers"]
    registered_count = len(db.scalars(select(RegisteredGuild.guild_id).where(
        RegisteredGuild.user_id == user.discord_id
    )).all())
    if registered_count >= limit:
        raise HTTPException(
            status_code=403,
            detail=f"{context['plan'].upper()} 요금제는 서버를 최대 {limit}개까지 등록할 수 있습니다. 요금제를 확인해 주세요.",
        )
    db.add(RegisteredGuild(
        user_id=user.discord_id,
        guild_id=guild_id,
        name=access.name,
        registered_at=utcnow(),
    ))
    db.commit()
    return {"ok": True, "registered": True}


@app.delete("/api/guilds/{guild_id}/register")
def unregister_guild(
    guild_id: str,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    require_csrf(request)
    registered = db.scalar(select(RegisteredGuild).where(
        RegisteredGuild.user_id == user.discord_id,
        RegisteredGuild.guild_id == guild_id,
    ))
    if registered is None:
        raise HTTPException(status_code=404, detail="등록된 서버를 찾을 수 없습니다.")
    db.delete(registered)
    db.commit()
    return {"ok": True, "registered": False}


@app.post("/internal/worker/poll")
async def worker_poll(request: Request, db: Session = Depends(get_db)):
    require_worker(request)
    try:
        payload = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="잘못된 JSON 요청입니다.") from exc

    raw_guilds = payload.get("guilds", []) if isinstance(payload, dict) else []
    if not isinstance(raw_guilds, list) or len(raw_guilds) > 2500:
        raise HTTPException(status_code=400, detail="서버 목록 형식이 올바르지 않습니다.")

    now = utcnow()
    state = db.get(WorkerState, "primary")
    if state is None:
        state = WorkerState(id="primary", last_seen_at=now)
        db.add(state)
    else:
        state.last_seen_at = now

    normalized_guilds: dict[str, str] = {}
    for item in raw_guilds:
        if not isinstance(item, dict):
            continue
        guild_id = str(item.get("id", ""))
        name = str(item.get("name", "알 수 없는 서버"))[:100]
        if guild_id.isdigit():
            normalized_guilds[guild_id] = name

    db.execute(delete(WorkerGuild))
    for guild_id, name in normalized_guilds.items():
        db.add(WorkerGuild(guild_id=guild_id, name=name, updated_at=now))

    stale_before = now - timedelta(minutes=2)
    stale_jobs = db.scalars(
        select(AuditJob).where(
            AuditJob.status == "processing",
            AuditJob.claimed_at.is_not(None),
            AuditJob.claimed_at < stale_before,
        )
    ).all()
    for stale_job in stale_jobs:
        stale_job.status = "queued"
        stale_job.claimed_at = None
        stale_job.updated_at = now

    _enqueue_due_scheduled_audits(db, now)

    job = db.scalar(
        select(AuditJob).where(AuditJob.status == "queued").order_by(AuditJob.created_at).limit(1)
    )
    if job is not None:
        job.status = "processing"
        job.claimed_at = now
        job.updated_at = now

    db.commit()
    if job is None:
        return {"job": None}
    return {"job": {"id": job.id, "guild_id": job.guild_id}}


@app.post("/internal/worker/jobs/{job_id}/complete")
async def worker_complete(job_id: str, request: Request, db: Session = Depends(get_db)):
    require_worker(request)
    job = db.get(AuditJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="검사 작업을 찾을 수 없습니다.")
    if job.status == "completed":
        return {"ok": True, "status": "completed"}
    if job.status != "processing":
        raise HTTPException(status_code=409, detail="현재 처리 중인 작업이 아닙니다.")

    try:
        payload = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="잘못된 JSON 요청입니다.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="요청 형식이 올바르지 않습니다.")

    error = payload.get("error")
    if error:
        job.status = "failed"
        job.error = str(error)[:500]
        job.updated_at = utcnow()
        settle_audit_quota(db, job.id, consume=False)
        schedule = db.scalar(select(ScheduledAudit).where(ScheduledAudit.current_job_id == job.id))
        if schedule is not None:
            schedule.current_job_id = None
            if schedule.active and schedule.retry_count < 1:
                schedule.retry_count += 1
                schedule.next_run_at = utcnow() + timedelta(minutes=10)
                schedule.last_status = "retry_pending"
            else:
                schedule.retry_count = 0
                schedule.last_status = "failed"
            schedule.updated_at = utcnow()
        db.commit()
        return {"ok": True, "status": "failed"}

    report = payload.get("report")
    if not isinstance(report, dict) or str(report.get("guild_id", "")) != job.guild_id:
        raise HTTPException(status_code=400, detail="검사 결과의 서버 정보가 일치하지 않습니다.")
    guild_name = str(report.get("guild_name", "알 수 없는 서버"))[:100]
    score = report.get("score")
    if score is not None and (not isinstance(score, int) or not 0 <= score <= 100):
        raise HTTPException(status_code=400, detail="검사 점수 형식이 올바르지 않습니다.")

    job.status = "completed"
    job.result_json = json.dumps(report, ensure_ascii=False)
    job.error = None
    job.updated_at = utcnow()
    db.add(AuditRun(
        id=job.id,
        user_id=job.user_id,
        guild_id=job.guild_id,
        guild_name=guild_name,
        score=score,
        result_json=job.result_json,
    ))
    # Any valid report consumes one audit, including partial coverage.
    # Only jobs that fail before producing a report release the reservation.
    settle_audit_quota(db, job.id, consume=True)
    schedule = db.scalar(select(ScheduledAudit).where(ScheduledAudit.current_job_id == job.id))
    if schedule is not None:
        schedule.current_job_id = None
        schedule.retry_count = 0
        schedule.last_status = "completed"
        schedule.updated_at = utcnow()
    db.commit()
    return {"ok": True, "status": "completed"}


@app.post("/api/guilds/{guild_id}/audit")
def run_audit(
    guild_id: str,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    require_csrf(request)
    _guild_access(db, user, guild_id)
    registered = db.scalar(select(RegisteredGuild).where(
        RegisteredGuild.user_id == user.discord_id,
        RegisteredGuild.guild_id == guild_id,
    ))
    if registered is None:
        raise HTTPException(status_code=403, detail="먼저 이 서버를 등록해 주세요.")
    if not _worker_online(db):
        raise HTTPException(status_code=503, detail="CoreLab 검사 봇이 연결되지 않았습니다. 잠시 후 다시 시도해 주세요.")

    # Serialize per-account quota reservations on PostgreSQL to prevent parallel requests exceeding the cap.
    db.scalar(select(User).where(User.discord_id == user.discord_id).with_for_update())
    context = plan_context(db, user.discord_id)
    limits = PLAN_LIMITS[context["plan"]]
    eligible_rows = db.scalars(
        select(RegisteredGuild)
        .where(RegisteredGuild.user_id == user.discord_id)
        .order_by(RegisteredGuild.registered_at.asc(), RegisteredGuild.id.asc())
        .limit(limits["servers"])
    ).all()
    if guild_id not in {row.guild_id for row in eligible_rows}:
        raise HTTPException(
            status_code=403,
            detail="현재 요금제의 서버 등록 한도를 초과한 서버입니다. 등록을 해제하거나 상위 요금제를 이용해 주세요.",
        )
    usage = get_plan_usage(db, user.discord_id, context["period_start"], create=True)
    if usage.used_audits + usage.reserved_audits >= limits["audits"]:
        raise HTTPException(
            status_code=429,
            detail=f"이번 달 검사 횟수 {limits['audits']}회를 모두 사용했습니다. 다음 이용 기간에 초기화되거나 상위 요금제를 이용할 수 있습니다.",
        )

    job_id = str(uuid.uuid4())
    db.add(AuditJob(id=job_id, user_id=user.discord_id, guild_id=guild_id))
    db.flush()
    db.add(AuditQuotaReservation(
        job_id=job_id,
        user_id=user.discord_id,
        period_start=context["period_start"],
        status="reserved",
    ))
    usage.reserved_audits += 1
    db.commit()
    return {"job_id": job_id, "status": "queued"}


@app.get("/api/audit-jobs/{job_id}")
def audit_job_status(
    job_id: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    job = db.get(AuditJob, job_id)
    if job is None or job.user_id != user.discord_id:
        raise HTTPException(status_code=404, detail="검사 작업을 찾을 수 없습니다.")
    if job.status == "failed":
        return {"status": "failed", "detail": job.error or "검사에 실패했습니다."}
    if job.status == "completed":
        return {"status": "completed", "report": json.loads(job.result_json or "{}")}
    return {"status": job.status}


@app.get("/api/scheduled-audits")
def list_scheduled_audits(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    context = plan_context(db, user.discord_id)
    rows = db.scalars(
        select(ScheduledAudit)
        .where(ScheduledAudit.user_id == user.discord_id)
        .order_by(ScheduledAudit.created_at.asc())
    ).all()
    return {
        "enabled": context["plan"] == "pro",
        "schedules": [{
            "id": row.id,
            "guild_id": row.guild_id,
            "guild_name": row.guild_name,
            "frequency": row.frequency,
            "run_time": row.run_time,
            "next_run_at": row.next_run_at.isoformat(),
            "last_run_at": row.last_run_at.isoformat() if row.last_run_at else None,
            "last_status": row.last_status,
            "active": row.active,
        } for row in rows],
    }


@app.post("/api/scheduled-audits/{guild_id}")
async def save_scheduled_audit(
    guild_id: str,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    require_csrf(request)
    context = plan_context(db, user.discord_id)
    if context["plan"] != "pro":
        raise HTTPException(status_code=403, detail="자동 정기 검사는 PRO 전용 기능입니다.")
    try:
        payload = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="설정 형식이 올바르지 않습니다.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="설정 형식이 올바르지 않습니다.")
    frequency = str(payload.get("frequency", "weekly"))
    run_time = str(payload.get("run_time", "09:00"))
    if frequency not in {"daily", "weekly"}:
        raise HTTPException(status_code=400, detail="검사 주기는 매일 또는 매주만 선택할 수 있습니다.")
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", run_time):
        raise HTTPException(status_code=400, detail="검사 시간은 HH:MM 형식이어야 합니다.")
    _guild_access(db, user, guild_id)
    registered = db.scalar(select(RegisteredGuild).where(
        RegisteredGuild.user_id == user.discord_id,
        RegisteredGuild.guild_id == guild_id,
    ))
    if registered is None:
        raise HTTPException(status_code=403, detail="먼저 이 서버를 등록해 주세요.")
    if not _worker_online(db) or db.get(WorkerGuild, guild_id) is None:
        raise HTTPException(status_code=503, detail="검사 봇이 해당 서버에 연결된 뒤 예약할 수 있습니다.")
    db.scalar(select(User).where(User.discord_id == user.discord_id).with_for_update())
    eligible = db.scalars(
        select(RegisteredGuild)
        .where(RegisteredGuild.user_id == user.discord_id)
        .order_by(RegisteredGuild.registered_at.asc(), RegisteredGuild.id.asc())
        .limit(PLAN_LIMITS["pro"]["servers"])
    ).all()
    if guild_id not in {row.guild_id for row in eligible}:
        raise HTTPException(status_code=403, detail="현재 요금제에서 검사할 수 있는 서버가 아닙니다.")
    row = db.scalar(select(ScheduledAudit).where(
        ScheduledAudit.user_id == user.discord_id,
        ScheduledAudit.guild_id == guild_id,
    ))
    now = utcnow()
    if row is None:
        row = ScheduledAudit(
            id=str(uuid.uuid4()),
            user_id=user.discord_id,
            guild_id=guild_id,
            guild_name=registered.name,
            frequency=frequency,
            run_time=run_time,
            next_run_at=_next_scheduled_audit_time(frequency, run_time, now),
            active=True,
            last_status="waiting",
        )
        db.add(row)
    else:
        row.guild_name = registered.name
        row.frequency = frequency
        row.run_time = run_time
        row.next_run_at = _next_scheduled_audit_time(frequency, run_time, now)
        row.active = True
        row.last_status = "waiting"
        row.updated_at = now
    db.commit()
    return {"ok": True, "guild_id": guild_id, "frequency": frequency, "run_time": run_time}


@app.delete("/api/scheduled-audits/{guild_id}")
def pause_scheduled_audit(
    guild_id: str,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    require_csrf(request)
    row = db.scalar(select(ScheduledAudit).where(
        ScheduledAudit.user_id == user.discord_id,
        ScheduledAudit.guild_id == guild_id,
    ))
    if row is None:
        raise HTTPException(status_code=404, detail="정기 검사 예약을 찾을 수 없습니다.")
    row.active = False
    row.last_status = "paused"
    row.updated_at = utcnow()
    db.commit()
    return {"ok": True, "active": False}


@app.get("/api/guilds/{guild_id}/audits")
def guild_audit_history(
    guild_id: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    _guild_access(db, user, guild_id)
    plan, cutoff, allowed_ids = _history_scope(db, user)
    query = select(AuditRun).where(
        AuditRun.user_id == user.discord_id,
        AuditRun.guild_id == guild_id,
    )
    if plan in {"plus", "pro"}:
        query = query.where(AuditRun.created_at >= cutoff)
    elif not allowed_ids:
        return {"audits": []}
    else:
        query = query.where(AuditRun.id.in_(allowed_ids))
    runs = db.scalars(query.order_by(AuditRun.created_at.desc()).limit(20)).all()
    reservation_rows = db.scalars(
        select(AuditQuotaReservation).where(
            AuditQuotaReservation.job_id.in_([run.id for run in runs])
        )
    ).all() if runs else []
    quota_status = {row.job_id: row.status for row in reservation_rows}
    return {
        "audits": [
            {
                "id": run.id,
                "guild_name": run.guild_name,
                "score": run.score,
                "created_at": run.created_at.isoformat(),
                "quota_status": quota_status.get(run.id, "unknown"),
            }
            for run in runs
        ]
    }


@app.get("/api/audit-history")
def account_audit_history(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Return the signed-in user's recent reports without depending on worker presence."""
    plan, cutoff, allowed_ids = _history_scope(db, user)
    query = select(AuditRun).where(AuditRun.user_id == user.discord_id)
    if plan == "pro":
        query = query.where(AuditRun.created_at >= cutoff)
    elif not allowed_ids:
        return {"audits": []}
    else:
        query = query.where(AuditRun.id.in_(allowed_ids))

    runs = db.scalars(query.order_by(AuditRun.created_at.desc()).limit(8)).all()
    reservation_rows = db.scalars(
        select(AuditQuotaReservation).where(
            AuditQuotaReservation.job_id.in_([run.id for run in runs])
        )
    ).all() if runs else []
    quota_status = {row.job_id: row.status for row in reservation_rows}
    return {
        "audits": [
            {
                "id": run.id,
                "guild_id": run.guild_id,
                "guild_name": run.guild_name,
                "score": run.score,
                "created_at": run.created_at.isoformat(),
                "quota_status": quota_status.get(run.id, "unknown"),
            }
            for run in runs
        ]
    }


def _finding_identity(item: dict) -> tuple[str, str, str]:
    return (
        str(item.get("rule_id", "")),
        str(item.get("resource_type", "")),
        str(item.get("resource_id", "")),
    )


@app.get("/api/audits/{audit_id}/compare")
def compare_audit(
    audit_id: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    context = plan_context(db, user.discord_id)
    if context["plan"] != "pro":
        raise HTTPException(status_code=403, detail="검사 결과 비교는 PRO 전용 기능입니다.")

    current = db.get(AuditRun, audit_id)
    if current is None or current.user_id != user.discord_id:
        raise HTTPException(status_code=404, detail="검사 기록을 찾을 수 없습니다.")
    cutoff = utcnow() - timedelta(days=90)
    current_created_at = current.created_at
    if current_created_at.tzinfo is None:
        current_created_at = current_created_at.replace(tzinfo=timezone.utc)
    if current_created_at < cutoff:
        raise HTTPException(status_code=404, detail="90일 보관 기간이 지난 검사 기록입니다.")

    previous = db.scalar(
        select(AuditRun)
        .where(
            AuditRun.user_id == user.discord_id,
            AuditRun.guild_id == current.guild_id,
            AuditRun.created_at < current.created_at,
            AuditRun.created_at >= cutoff,
        )
        .order_by(AuditRun.created_at.desc())
        .limit(1)
    )
    if previous is None:
        raise HTTPException(status_code=404, detail="같은 서버의 이전 검사 기록이 없어 비교할 수 없습니다.")

    old_report = json.loads(previous.result_json or "{}")
    new_report = json.loads(current.result_json or "{}")
    old_items = old_report.get("findings", [])
    new_items = new_report.get("findings", [])
    old_map = {_finding_identity(item): item for item in old_items if isinstance(item, dict)}
    new_map = {_finding_identity(item): item for item in new_items if isinstance(item, dict)}

    changes = []
    for identity in sorted(set(old_map) | set(new_map)):
        before = old_map.get(identity)
        after = new_map.get(identity)
        if before and after:
            status = "unchanged"
            item = after
        elif after:
            status = "new"
            item = after
        else:
            # An incomplete latest scan cannot prove that a previous finding was fixed.
            status = "not_confirmed" if not new_report.get("collection_complete", True) else "resolved"
            item = before
        changes.append({
            "status": status,
            "rule_id": identity[0],
            "resource_type": identity[1],
            "resource_id": identity[2],
            "title": item.get("title", "검사 항목"),
            "severity": item.get("severity", "info"),
            "description": item.get("description", ""),
            "recommendation": item.get("recommendation", ""),
            "resource_name": item.get("resource_name"),
        })

    old_score = old_report.get("score")
    new_score = new_report.get("score")
    score_delta = (
        new_score - old_score
        if isinstance(old_score, int) and isinstance(new_score, int)
        else None
    )
    counts = {
        status: sum(1 for item in changes if item["status"] == status)
        for status in ("new", "resolved", "unchanged", "not_confirmed")
    }
    return {
        "guild_id": current.guild_id,
        "guild_name": current.guild_name,
        "previous": {"id": previous.id, "created_at": previous.created_at.isoformat(), "score": old_score},
        "current": {"id": current.id, "created_at": current.created_at.isoformat(), "score": new_score},
        "score_delta": score_delta,
        "previous_complete": old_report.get("collection_complete", True),
        "current_complete": new_report.get("collection_complete", True),
        "counts": counts,
        "changes": changes,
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
    plan, cutoff, allowed_ids = _history_scope(db, user)
    if plan in {"plus", "pro"} and run.created_at < cutoff:
        raise HTTPException(status_code=404, detail="이 검사 기록은 현재 요금제의 보관 기간이 지났습니다.")
    if plan == "free" and audit_id not in allowed_ids:
        raise HTTPException(status_code=404, detail="FREE 요금제에서는 최근 검사 기록 3건만 조회할 수 있습니다.")
    reservation = db.get(AuditQuotaReservation, run.id)
    return {
        "id": run.id,
        "report": json.loads(run.result_json),
        "quota_status": reservation.status if reservation else "unknown",
    }


@app.get("/health")
def health():
    return {"status": "ok", "service": "serverscope-web"}


@app.exception_handler(HTTPException)
async def http_error_handler(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api/") or request.url.path.startswith("/internal/"):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    message = html.escape(str(exc.detail))
    return HTMLResponse(
        f"""<!doctype html><html lang="ko"><meta charset="utf-8"><title>ServerScope</title>
        <body style="font:16px system-ui;background:#111116;color:#eee;padding:48px">
        <h1>요청을 처리하지 못했습니다</h1><p>{message}</p><a href="/" style="color:#b6a0ff">대시보드로 돌아가기</a></body></html>""",
        status_code=exc.status_code,
    )
