import base64
from dataclasses import replace
import json
import os
import re
import httpx
import tempfile
import unittest
from unittest.mock import PropertyMock, patch
from datetime import timedelta

from itsdangerous import TimestampSigner
from cryptography.fernet import Fernet

_db_file = tempfile.NamedTemporaryFile(prefix="serverscope-test-", suffix=".db", delete=False)
_db_file.close()
os.environ["DATABASE_URL"] = "sqlite:///" + _db_file.name
os.environ["COOKIE_SECURE"] = "false"

from fastapi import HTTPException
from fastapi.testclient import TestClient
from serverscope.web.main import SessionLocal, _check_discord_response, _discord_oauth_cooldown_remaining, _enqueue_due_scheduled_audits, _guild_access, _next_scheduled_audit_time, app, settings
from serverscope.web.models import AuditJob, AuditQuotaReservation, GuildAccess, PaymentRecord, PaymentSubscription, PlanUsage, RegisteredGuild, ScheduledAudit, User, UserPlan, WorkerGuild, WorkerState, utcnow


class WebApplicationTests(unittest.TestCase):
    def test_scheduled_audits_are_pro_only(self):
        user_id = "100000000000000071"
        csrf = "scheduled-free-csrf"
        with TestClient(app) as client:
            with SessionLocal() as db:
                db.merge(User(discord_id=user_id, username="free-schedule-test"))
                db.commit()
            session_data = base64.b64encode(
                json.dumps({"user_id": user_id, "csrf_token": csrf}).encode("utf-8")
            )
            secret = settings.session_secret or "development-only-change-this-secret-please"
            client.cookies.set("serverscope_session", TimestampSigner(secret).sign(session_data).decode("utf-8"))
            response = client.post(
                "/api/scheduled-audits/123456789012345678",
                json={"frequency": "weekly", "run_time": "09:00"},
                headers={"X-CSRF-Token": csrf},
            )
        self.assertEqual(response.status_code, 403)
        self.assertIn("PRO 전용", response.json()["detail"])

    def test_pro_user_can_create_scheduled_audit(self):
        user_id = "100000000000000072"
        guild_id = "123456789012345678"
        csrf = "scheduled-pro-csrf"
        now = utcnow()
        with TestClient(app) as client:
            with SessionLocal() as db:
                db.merge(User(discord_id=user_id, username="pro-schedule-test"))
                db.merge(UserPlan(
                    user_id=user_id, plan="pro", billing_interval="monthly",
                    subscription_status="active",
                    current_period_start=now - timedelta(days=1),
                    current_period_end=now + timedelta(days=29),
                ))
                db.add(GuildAccess(
                    user_id=user_id, guild_id=guild_id, name="Scheduled Test Guild",
                    owner=True, permissions="32", updated_at=now,
                ))
                db.add(RegisteredGuild(user_id=user_id, guild_id=guild_id, name="Scheduled Test Guild"))
                db.merge(WorkerState(id="primary", last_seen_at=now))
                db.add(WorkerGuild(guild_id=guild_id, name="Scheduled Test Guild"))
                db.commit()
            session_data = base64.b64encode(
                json.dumps({"user_id": user_id, "csrf_token": csrf}).encode("utf-8")
            )
            secret = settings.session_secret or "development-only-change-this-secret-please"
            client.cookies.set("serverscope_session", TimestampSigner(secret).sign(session_data).decode("utf-8"))
            with patch("serverscope.web.main._worker_online", return_value=True):
                response = client.post(
                    f"/api/scheduled-audits/{guild_id}",
                    json={"frequency": "weekly", "run_time": "09:30"},
                    headers={"X-CSRF-Token": csrf},
                )
                listing = client.get("/api/scheduled-audits")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(listing.status_code, 200)
        schedules = listing.json()["schedules"]
        self.assertEqual(len(schedules), 1)
        self.assertEqual(schedules[0]["frequency"], "weekly")
        self.assertEqual(schedules[0]["run_time"], "09:30")
        self.assertTrue(schedules[0]["active"])


    def test_scheduled_audit_time_uses_korea_timezone_and_weekly_monday(self):
        from datetime import datetime, timezone
        from zoneinfo import ZoneInfo

        # 2026-12-06 is Sunday in Korea. The next weekly 09:30 run is Monday.
        now = datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc)
        result = _next_scheduled_audit_time("weekly", "09:30", now)
        local = result.astimezone(ZoneInfo("Asia/Seoul"))
        self.assertEqual((local.year, local.month, local.day), (2026, 12, 7))
        self.assertEqual((local.hour, local.minute), (9, 30))

    def test_due_pro_schedule_creates_job_and_reserves_one_quota(self):
        user_id = "100000000000000081"
        guild_id = "123456789012345681"
        now = utcnow()
        with SessionLocal() as db:
            db.merge(User(discord_id=user_id, username="scheduled-queue-test"))
            db.merge(UserPlan(
                user_id=user_id, plan="pro", billing_interval="monthly",
                subscription_status="active",
                current_period_start=now - timedelta(days=1),
                current_period_end=now + timedelta(days=29),
            ))
            db.add(RegisteredGuild(
                user_id=user_id, guild_id=guild_id, name="Queue Test Guild",
            ))
            db.add(WorkerGuild(guild_id=guild_id, name="Queue Test Guild"))
            db.add(ScheduledAudit(
                id="scheduled-queue-test-id",
                user_id=user_id,
                guild_id=guild_id,
                guild_name="Queue Test Guild",
                frequency="daily",
                run_time="09:00",
                next_run_at=now - timedelta(minutes=1),
                active=True,
                last_status="waiting",
            ))
            db.commit()

            queued = _enqueue_due_scheduled_audits(db, now)
            db.commit()

            job = db.query(AuditJob).filter_by(user_id=user_id, guild_id=guild_id).one()
            reservation = db.query(AuditQuotaReservation).filter_by(job_id=job.id).one()
            usage = db.query(PlanUsage).filter_by(user_id=user_id).one()
            schedule = db.get(ScheduledAudit, "scheduled-queue-test-id")

            self.assertEqual(queued, 1)
            self.assertEqual(job.status, "queued")
            self.assertEqual(reservation.status, "reserved")
            self.assertEqual(usage.reserved_audits, 1)
            self.assertEqual(schedule.current_job_id, job.id)
            self.assertEqual(schedule.last_status, "queued")
            self.assertGreater(schedule.next_run_at, now.replace(tzinfo=None))

    def test_due_schedule_is_disabled_when_pro_plan_has_expired(self):
        user_id = "100000000000000082"
        guild_id = "123456789012345682"
        now = utcnow()
        with SessionLocal() as db:
            db.merge(User(discord_id=user_id, username="expired-schedule-test"))
            db.merge(UserPlan(
                user_id=user_id, plan="pro", billing_interval="monthly",
                subscription_status="active",
                current_period_start=now - timedelta(days=40),
                current_period_end=now - timedelta(days=1),
            ))
            db.add(RegisteredGuild(
                user_id=user_id, guild_id=guild_id, name="Expired Test Guild",
            ))
            db.add(WorkerGuild(guild_id=guild_id, name="Expired Test Guild"))
            db.add(ScheduledAudit(
                id="scheduled-expired-test-id",
                user_id=user_id,
                guild_id=guild_id,
                guild_name="Expired Test Guild",
                frequency="daily",
                run_time="09:00",
                next_run_at=now - timedelta(minutes=1),
                active=True,
                last_status="waiting",
            ))
            db.commit()

            queued = _enqueue_due_scheduled_audits(db, now)
            db.commit()
            schedule = db.get(ScheduledAudit, "scheduled-expired-test-id")
            jobs = db.query(AuditJob).filter_by(user_id=user_id, guild_id=guild_id).count()

            self.assertEqual(queued, 0)
            self.assertFalse(schedule.active)
            self.assertEqual(schedule.last_status, "pro_required")
            self.assertEqual(jobs, 0)

    def test_health_route(self):
        with TestClient(app) as client:
            response = client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

    def test_dashboard_renders_without_oauth_configuration(self):
        with TestClient(app) as client:
            response = client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("대시보드", response.text)
        self.assertIn('id="menu-toggle"', response.text)
        self.assertIn('id="site-drawer"', response.text)
        self.assertNotIn('href="/#servers"', response.text)
        self.assertNotIn('href="/#history"', response.text)
        self.assertIn("디스코드 연결 설정 대기 중", response.text)


    def test_public_home_always_renders_landing_view(self):
        with TestClient(app) as client:
            response = client.get("/home")
        self.assertEqual(response.status_code, 200)
        self.assertIn("DISCORD SERVER REVIEW", response.text)
        self.assertIn("디스코드 연결 설정 대기 중", response.text)
        self.assertNotIn('id="server-count"', response.text)

    def test_public_home_route_renders_public_landing(self):
        with TestClient(app) as client:
            response = client.get("/home")
        self.assertEqual(response.status_code, 200)
        self.assertIn("DISCORD SERVER REVIEW", response.text)

    def test_public_home_preserves_authenticated_session(self):
        user_id = "100000000000000001"
        with TestClient(app) as client:
            with SessionLocal() as db:
                db.merge(User(
                    discord_id=user_id,
                    username="landing-test",
                    global_name="Landing Test User",
                ))
                db.commit()

            session_data = base64.b64encode(
                json.dumps({"user_id": user_id}).encode("utf-8")
            )
            secret = settings.session_secret or "development-only-change-this-secret-please"
            signed_cookie = TimestampSigner(secret).sign(session_data).decode("utf-8")
            client.cookies.set("serverscope_session", signed_cookie)

            landing = client.get("/home")
            dashboard = client.get("/")

        self.assertEqual(landing.status_code, 200)
        self.assertIn("Landing Test User", landing.text)
        self.assertIn("로그아웃", landing.text)
        self.assertIn("대시보드로 이동", landing.text)
        self.assertNotIn('id="server-count"', landing.text)
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn("Landing Test User", dashboard.text)
        self.assertIn('id="server-count"', dashboard.text)


    def test_login_route_shows_interstitial_before_discord_oauth(self):
        with TestClient(app) as client:
            response = client.get("/auth/login", follow_redirects=False)
        self.assertEqual(response.status_code, 200)
        self.assertIn("ServerScope에 로그인", response.text)
        self.assertIn('name="consent"', response.text)
        self.assertLess(response.text.index('id="login-consent"'), response.text.index('class="auth-discord-button"'))
        self.assertEqual(response.text.count('class="auth-discord-button"'), 1)
        self.assertIn('href="/terms"', response.text)
        self.assertIn('href="/privacy"', response.text)
        self.assertNotIn("discord.com/oauth2/authorize", response.headers.get("location", ""))

    def test_oauth_readiness_rejects_localhost_redirect_in_production(self):
        candidate = replace(
            settings,
            discord_client_id="test-client",
            discord_client_secret="test-secret",
            discord_redirect_uri="http://localhost:8000/auth/callback",
            session_secret="x" * 48,
            cookie_secure=True,
        )
        self.assertFalse(candidate.oauth_ready)

    def test_oauth_readiness_accepts_https_callback(self):
        candidate = replace(
            settings,
            discord_client_id="test-client",
            discord_client_secret="test-secret",
            discord_redirect_uri="https://serverscope.onrender.com/auth/callback",
            session_secret="x" * 48,
            cookie_secure=True,
        )
        self.assertTrue(candidate.oauth_ready)

    def test_logout_accepts_csrf_token_from_html_form(self):
        user_id = "100000000000000099"
        csrf = "logout-test-csrf-token"
        with TestClient(app) as client:
            with SessionLocal() as db:
                db.merge(User(discord_id=user_id, username="logout-test", global_name="Logout Test"))
                db.commit()
            session_data = base64.b64encode(
                json.dumps({"user_id": user_id, "csrf_token": csrf}).encode("utf-8")
            )
            secret = settings.session_secret or "development-only-change-this-secret-please"
            signed_cookie = TimestampSigner(secret).sign(session_data).decode("utf-8")
            client.cookies.set("serverscope_session", signed_cookie)
            response = client.post("/auth/logout", data={"csrf": csrf}, follow_redirects=False)
            me = client.get("/api/me")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/")
        self.assertEqual(me.status_code, 200)
        self.assertIn("serverscope_session", response.headers.get("set-cookie", ""))
        self.assertIn("Max-Age=0", response.headers.get("set-cookie", ""))

    def test_logout_rejects_invalid_csrf_token(self):
        with TestClient(app) as client:
            page = client.get("/auth/login")
            csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
            response = client.post("/auth/logout", data={"csrf": "invalid"}, follow_redirects=False)
        self.assertEqual(response.status_code, 403)

    def test_login_post_requires_csrf_and_consent(self):
        with TestClient(app) as client:
            page = client.get("/auth/login")
            csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
            response = client.post("/auth/login", data={"csrf": csrf}, follow_redirects=False)
        self.assertEqual(response.status_code, 400)
        self.assertIn("확인해 주세요", response.text)

    def test_login_redirects_to_discord_only_after_consent(self):
        with TestClient(app) as client:
            page = client.get("/auth/login")
            import re
            csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
            with patch.object(type(settings), "oauth_ready", new_callable=PropertyMock, return_value=True):
                with patch("serverscope.web.main.oauth_url", return_value="https://discord.example/oauth"):
                    response = client.post(
                        "/auth/login",
                        data={"csrf": csrf, "consent": "accepted"},
                        follow_redirects=False,
                    )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["location"], "https://discord.example/oauth")


    def test_login_legal_notice_pages_render(self):
        with TestClient(app) as client:
            terms = client.get("/terms")
            privacy = client.get("/privacy")
        self.assertEqual(terms.status_code, 200)
        self.assertIn("서비스 이용약관", terms.text)
        self.assertEqual(privacy.status_code, 200)
        self.assertIn("개인정보 처리방침", privacy.text)
        self.assertIn("메시지 내용, DM, 첨부파일", privacy.text)


    def test_invite_route_shows_first_party_explanation(self):
        with TestClient(app) as client:
            with patch("serverscope.web.main.bot_invite_url", return_value="https://discord.com/oauth2/authorize?client_id=123&scope=bot"):
                response = client.get("/invite")
        self.assertEqual(response.status_code, 200)
        self.assertIn("서버와", response.text)
        self.assertIn("채널 보기", response.text)
        self.assertIn("텍스트 채널을 볼 수 있는 권한", response.text)
        self.assertIn("메시지 본문, DM, 첨부파일", response.text)
        self.assertIn('action="/invite/continue"', response.text)

    def test_invite_post_requires_csrf_and_acknowledgement(self):
        with TestClient(app) as client:
            page = client.get("/invite")
            csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
            with patch("serverscope.web.main.bot_invite_url", return_value="https://discord.example/bot"):
                response = client.post("/invite/continue", data={"csrf": csrf}, follow_redirects=False)
        self.assertEqual(response.status_code, 400)
        self.assertIn("권한 안내", response.text)

    def test_invite_redirects_only_after_acknowledgement(self):
        invite_url = "https://discord.example/authorize?scope=bot&permissions=1024"
        with TestClient(app) as client:
            page = client.get("/invite")
            csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
            with patch("serverscope.web.main.bot_invite_url", return_value=invite_url):
                response = client.post(
                    "/invite/continue",
                    data={"csrf": csrf, "invite_ack": "accepted"},
                    follow_redirects=False,
                )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["location"], invite_url)

    def test_stale_guild_access_requires_reauthentication(self):
        user = User(discord_id="100000000000000002", username="stale-access")
        stale_access = GuildAccess(
            user_id=user.discord_id,
            guild_id="100000000000000003",
            name="Stale Guild",
            owner=False,
            permissions="32",
            updated_at=utcnow() - timedelta(minutes=16),
        )
        with SessionLocal() as db:
            db.merge(user)
            db.add(stale_access)
            db.commit()
            with self.assertRaises(HTTPException) as raised:
                _guild_access(db, user, stale_access.guild_id)
        self.assertEqual(raised.exception.status_code, 403)
        self.assertIn("다시 로그인", raised.exception.detail)

    def test_billing_page_shows_recurring_disabled_by_default(self):
        user_id = "100000000000000091"
        with TestClient(app) as client:
            with SessionLocal() as db:
                db.merge(User(
                    discord_id=user_id,
                    username="billing-test",
                    global_name="Billing Test User",
                ))
                db.commit()

            session_data = base64.b64encode(
                json.dumps({"user_id": user_id}).encode("utf-8")
            )
            secret = settings.session_secret or "development-only-change-this-secret-please"
            signed_cookie = TimestampSigner(secret).sign(session_data).decode("utf-8")
            client.cookies.set("serverscope_session", signed_cookie)
            response = client.get("/billing")

        self.assertEqual(response.status_code, 200)
        self.assertIn("자동 갱신 구독", response.text)
        self.assertIn("자동결제 비활성화", response.text)
        self.assertIn("운영 설정에서는 비활성화", response.text)

    def test_recurring_auth_stays_disabled_without_provider_setup(self):
        user_id = "100000000000000092"
        with TestClient(app) as client:
            with SessionLocal() as db:
                db.merge(User(
                    discord_id=user_id,
                    username="recurring-disabled-test",
                    global_name="Recurring Disabled Test",
                ))
                db.commit()

            session_data = base64.b64encode(
                json.dumps({"user_id": user_id}).encode("utf-8")
            )
            secret = settings.session_secret or "development-only-change-this-secret-please"
            signed_cookie = TimestampSigner(secret).sign(session_data).decode("utf-8")
            client.cookies.set("serverscope_session", signed_cookie)

            page = client.get("/billing")
            csrf = re.search(
                r'<meta name="csrf-token" content="([^"]+)"',
                page.text,
            ).group(1)
            response = client.post(
                "/api/billing/subscription/auth",
                headers={"X-CSRF-Token": csrf},
            )

        self.assertEqual(page.status_code, 200)
        self.assertEqual(response.status_code, 503)
        self.assertIn("테스트 API 키", response.json()["detail"])

    def test_recurring_auth_and_first_charge_activate_only_verified_billing_payment(self):
        user_id = "100000000000000093"
        encryption_key = Fernet.generate_key().decode("ascii")

        class StubResponse:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self.is_success = 200 <= status_code < 300
                self._payload = payload

            def json(self):
                return self._payload

        class StubAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def get(self, url, **kwargs):
                # First-charge reconciliation must query before issuing a charge.
                self.get_called = True
                return StubResponse(404, {"code": "NOT_FOUND_PAYMENT"})

            async def post(self, url, json=None, **kwargs):
                if url.endswith("/v1/billing/authorizations/issue"):
                    return StubResponse(200, {
                        "billingKey": "billing_key_for_test",
                        "customerKey": json["customerKey"],
                    })
                if "/v1/billing/" in url:
                    return StubResponse(200, {
                        "status": "DONE",
                        "type": "BILLING",
                        "card": {"number": "123456******1234"},
                        "orderId": json["orderId"],
                        "paymentKey": "payment_key_for_test",
                        "totalAmount": json["amount"],
                    })
                raise AssertionError("Unexpected mocked Toss endpoint: " + url)

        with TestClient(app) as client:
            with SessionLocal() as db:
                db.merge(User(
                    discord_id=user_id,
                    username="recurring-flow-test",
                    global_name="Recurring Flow Test",
                ))
                db.commit()

            session_data = base64.b64encode(
                json.dumps({"user_id": user_id}).encode("utf-8")
            )
            secret = settings.session_secret or "development-only-change-this-secret-please"
            signed_cookie = TimestampSigner(secret).sign(session_data).decode("utf-8")
            client.cookies.set("serverscope_session", signed_cookie)

            page = client.get("/billing")
            csrf = re.search(
                r'<meta name="csrf-token" content="([^"]+)"',
                page.text,
            ).group(1)

            with (
                patch.object(
                    type(settings), "toss_billing_ready",
                    new_callable=PropertyMock, return_value=True,
                ),
                patch.object(
                    type(settings), "billing_encryption_key",
                    new_callable=PropertyMock, return_value=encryption_key,
                ),
                patch("serverscope.web.recurring_billing.ensure_test_credentials"),
                patch("serverscope.web.recurring_billing.toss_basic_auth", return_value="Basic test"),
                patch("serverscope.web.recurring_billing.httpx.AsyncClient", StubAsyncClient),
            ):
                auth = client.post(
                    "/api/billing/subscription/auth",
                    headers={"X-CSRF-Token": csrf},
                )
                self.assertEqual(auth.status_code, 200)
                customer_key = auth.json()["customerKey"]

                finish = client.get(
                    "/billing/recurring/success",
                    params={"authKey": "one-time-auth-key", "customerKey": customer_key},
                    follow_redirects=False,
                )

        self.assertEqual(finish.status_code, 303)
        self.assertEqual(finish.headers["location"], "/billing?recurring=active")

        with SessionLocal() as db:
            subscription = db.get(PaymentSubscription, user_id)
            plan = db.get(UserPlan, user_id)
            payment = db.query(PaymentRecord).filter_by(user_id=user_id).one()
            self.assertEqual(subscription.status, "active")
            self.assertIsNotNone(subscription.next_billing_at)
            self.assertNotIn("billing_key_for_test", subscription.billing_key_encrypted)
            self.assertEqual(plan.plan, "pro")
            self.assertEqual(payment.payment_type, "recurring_initial")
            self.assertEqual(payment.status, "approved")
            self.assertEqual(payment.provider_status, "DONE")

    def test_failed_provider_key_deletion_still_stops_future_renewals(self):
        user_id = "100000000000000094"
        encryption_key = Fernet.generate_key().decode("ascii")
        billing_key_encrypted = Fernet(encryption_key).encrypt(b"billing_key_for_cancel_test").decode("ascii")
        cron_secret = "cancel-test-cron-secret-" + ("x" * 32)

        class StubResponse:
            status_code = 503
            is_success = False

        class StubAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def delete(self, url, **kwargs):
                return StubResponse()

        with TestClient(app) as client:
            with SessionLocal() as db:
                db.merge(User(
                    discord_id=user_id,
                    username="cancel-pending-test",
                    global_name="Cancel Pending Test",
                ))
                db.add(PaymentSubscription(
                    user_id=user_id,
                    customer_key="ss_customer_key_for_cancel_test_123456",
                    billing_key_encrypted=billing_key_encrypted,
                    status="active",
                    next_billing_at=utcnow() - timedelta(days=1),
                ))
                db.commit()

            session_data = base64.b64encode(
                json.dumps({"user_id": user_id}).encode("utf-8")
            )
            secret = settings.session_secret or "development-only-change-this-secret-please"
            signed_cookie = TimestampSigner(secret).sign(session_data).decode("utf-8")
            client.cookies.set("serverscope_session", signed_cookie)
            page = client.get("/billing")
            csrf = re.search(
                r'<meta name="csrf-token" content="([^"]+)"',
                page.text,
            ).group(1)

            with (
                patch.object(
                    type(settings), "toss_billing_ready",
                    new_callable=PropertyMock, return_value=True,
                ),
                patch.object(
                    type(settings), "billing_encryption_key",
                    new_callable=PropertyMock, return_value=encryption_key,
                ),
                patch.object(
                    type(settings), "billing_cron_secret",
                    new_callable=PropertyMock, return_value=cron_secret,
                ),
                patch("serverscope.web.recurring_billing.ensure_test_credentials"),
                patch("serverscope.web.recurring_billing.toss_basic_auth", return_value="Basic test"),
                patch("serverscope.web.recurring_billing.httpx.AsyncClient", StubAsyncClient),
            ):
                cancel = client.post(
                    "/api/billing/subscription/cancel",
                    headers={"X-CSRF-Token": csrf},
                )
                renewal = client.post(
                    "/internal/billing/renew-due",
                    headers={"Authorization": "Bearer " + cron_secret},
                )

        self.assertEqual(cancel.status_code, 502)
        self.assertEqual(renewal.status_code, 200)
        self.assertEqual(renewal.json()["processed"], 0)
        with SessionLocal() as db:
            subscription = db.get(PaymentSubscription, user_id)
            self.assertEqual(subscription.status, "cancel_pending")
            self.assertEqual(subscription.billing_key_encrypted, billing_key_encrypted)
            self.assertIsNone(subscription.next_billing_at)

    def test_renewal_endpoint_is_disabled_by_default(self):
        with TestClient(app) as client:
            response = client.post("/internal/billing/renew-due")
        self.assertEqual(response.status_code, 503)

    def test_ambiguous_manual_payment_confirmation_stays_pending(self):
        user_id = "100000000000000095"
        order_id = "ss_test_ambiguous_order_123456"
        payment_key = "test_payment_key_ambiguous"

        class StubAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def post(self, *args, **kwargs):
                raise httpx.ReadTimeout("simulated lost Toss response")

        with TestClient(app) as client:
            with SessionLocal() as db:
                db.merge(User(
                    discord_id=user_id,
                    username="ambiguous-payment-test",
                    global_name="Ambiguous Payment Test",
                ))
                db.add(PaymentRecord(
                    id="ambiguous-payment-record-id",
                    user_id=user_id,
                    order_id=order_id,
                    payment_key=payment_key,
                    payment_type="one_time",
                    amount=4900,
                    order_name="ServerScope Pro 월간 이용권",
                    status="confirming",
                    # A confirming order must remain reconcilable even after the
                    # ordinary 30-minute checkout window has elapsed.
                    created_at=utcnow() - timedelta(hours=1),
                ))
                db.commit()

            session_data = base64.b64encode(
                json.dumps({"user_id": user_id}).encode("utf-8")
            )
            secret = settings.session_secret or "development-only-change-this-secret-please"
            signed_cookie = TimestampSigner(secret).sign(session_data).decode("utf-8")
            client.cookies.set("serverscope_session", signed_cookie)
            page = client.get("/billing")
            csrf = re.search(
                r'<meta name="csrf-token" content="([^"]+)"',
                page.text,
            ).group(1)

            with (
                patch("serverscope.web.payment_routes.ensure_test_credentials"),
                patch("serverscope.web.payment_routes.toss_basic_auth", return_value="Basic test"),
                patch("serverscope.web.payment_routes.httpx.AsyncClient", StubAsyncClient),
            ):
                response = client.post(
                    "/api/payments/confirm",
                    headers={"X-CSRF-Token": csrf},
                    json={"paymentKey": payment_key, "orderId": order_id, "amount": 4900},
                )

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["status"], "pending_reconciliation")
        with SessionLocal() as db:
            payment = db.get(PaymentRecord, "ambiguous-payment-record-id")
            self.assertEqual(payment.status, "confirming")
            self.assertEqual(payment.payment_key, payment_key)
            plan = db.get(UserPlan, user_id)
            self.assertTrue(plan is None or plan.plan == "free")

    def test_private_api_requires_login(self):
        with TestClient(app) as client:
            response = client.get("/api/me")
        self.assertEqual(response.status_code, 401)


    def test_discord_oauth_429_honors_retry_after_and_starts_cooldown(self):
        response = httpx.Response(
            429,
            headers={
                "Retry-After": "3",
                "X-RateLimit-Scope": "global",
                "X-RateLimit-Global": "true",
            },
            json={"message": "temporarily blocked"},
        )
        with patch("serverscope.web.main._oauth_rate_limit_until", 0.0):
            with self.assertRaises(HTTPException) as raised:
                _check_discord_response(response, "token_exchange")

            self.assertEqual(raised.exception.status_code, 503)
            self.assertEqual(raised.exception.headers["Retry-After"], "3")
            self.assertIn("3초", raised.exception.detail)
            self.assertGreaterEqual(_discord_oauth_cooldown_remaining(), 2)

    def test_discord_oauth_429_uses_json_retry_after_when_header_is_missing(self):
        response = httpx.Response(
            429,
            json={"message": "rate limited", "retry_after": 4.5},
        )
        with patch("serverscope.web.main._oauth_rate_limit_until", 0.0):
            with self.assertRaises(HTTPException) as raised:
                _check_discord_response(response, "guild_lookup")

            self.assertEqual(raised.exception.status_code, 503)
            self.assertEqual(raised.exception.headers["Retry-After"], "5")
            self.assertGreaterEqual(_discord_oauth_cooldown_remaining(), 4)



if __name__ == "__main__":
    unittest.main()
