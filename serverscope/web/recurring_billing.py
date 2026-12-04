from __future__ import annotations

import calendar
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from .models import PaymentRecord, PaymentSubscription, User, utcnow
from .payments import (
    PRO_MONTHLY_ORDER_NAME,
    PRO_MONTHLY_PRICE,
    create_order_id,
    decrypt_billing_key,
    encrypt_billing_key,
    ensure_test_credentials,
    toss_basic_auth,
)
from .plans import ensure_user_plan


SEOUL = ZoneInfo("Asia/Seoul")
TOSS_API = "https://api.tosspayments.com"
RECONCILE_AFTER = timedelta(minutes=5)


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def add_calendar_month(value: datetime) -> datetime:
    """Add one calendar month in Korea time, clamping at the month's last day."""
    local = as_utc(value).astimezone(SEOUL)
    month_index = local.year * 12 + local.month
    year, month_zero = divmod(month_index, 12)
    month = month_zero + 1
    day = min(local.day, calendar.monthrange(year, month)[1])
    return local.replace(year=year, month=month, day=day).astimezone(timezone.utc)


def _payment_matches(payload: object, order_id: str) -> bool:
    return bool(
        isinstance(payload, dict)
        and payload.get("status") == "DONE"
        and payload.get("orderId") == order_id
        and payload.get("totalAmount") == PRO_MONTHLY_PRICE
        and payload.get("type") == "BILLING"
        and isinstance(payload.get("card"), dict)
        and isinstance(payload.get("paymentKey"), str)
        and payload.get("paymentKey")
    )


def build_recurring_router(settings, session_factory) -> APIRouter:
    router = APIRouter()

    def get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    def signed_in_user(request: Request, db: Session) -> User:
        user_id = request.session.get("user_id")
        if not user_id:
            raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
        user = db.get(User, str(user_id))
        if user is None:
            request.session.clear()
            raise HTTPException(status_code=401, detail="세션이 만료되었습니다.")
        return user

    def require_csrf(request: Request) -> None:
        expected = request.session.get("csrf_token", "")
        supplied = request.headers.get("x-csrf-token", "")
        if not expected or not supplied or not secrets.compare_digest(expected, supplied):
            raise HTTPException(status_code=403, detail="요청 검증에 실패했습니다. 페이지를 새로고침해 주세요.")

    def require_billing_ready() -> None:
        try:
            ensure_test_credentials(settings.toss_client_key, settings.toss_secret_key, settings.toss_mode)
        except ValueError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if not settings.toss_billing_ready:
            raise HTTPException(
                status_code=503,
                detail="자동결제 테스트 설정이 완료되지 않았습니다. 테스트 키, 암호화 키, 예약 작업 비밀값과 별도 빌링 계약 확인이 필요합니다.",
            )

    def auth_headers() -> dict[str, str]:
        return {
            "Authorization": toss_basic_auth(settings.toss_secret_key),
            "Content-Type": "application/json",
        }

    async def find_payment_by_order(client: httpx.AsyncClient, order_id: str) -> dict | None:
        try:
            response = await client.get(
                f"{TOSS_API}/v1/payments/orders/{quote(order_id, safe='')}",
                headers=auth_headers(),
            )
            if response.is_success:
                payload = response.json()
                return payload if isinstance(payload, dict) else None
        except (httpx.HTTPError, ValueError):
            return None
        return None

    async def charge_billing_key(
        client: httpx.AsyncClient,
        billing_key: str,
        customer_key: str,
        order_id: str,
    ) -> tuple[dict | None, str]:
        # Reconcile the stable order ID before retrying an ambiguous charge.
        existing = await find_payment_by_order(client, order_id)
        if existing is not None:
            status = existing.get("status")
            if status in {"CANCELED", "PARTIAL_CANCELED", "ABORTED", "EXPIRED"}:
                return existing, "rejected"
            if _payment_matches(existing, order_id):
                return existing, "found"
            return existing, "unknown"
        try:
            response = await client.post(
                f"{TOSS_API}/v1/billing/{quote(billing_key, safe='')}",
                json={
                    "customerKey": customer_key,
                    "amount": PRO_MONTHLY_PRICE,
                    "orderId": order_id,
                    "orderName": PRO_MONTHLY_ORDER_NAME,
                },
                headers=auth_headers(),
                timeout=70.0,
            )
            if response.is_success:
                payload = response.json()
                if not isinstance(payload, dict):
                    return None, "unknown"
                if _payment_matches(payload, order_id):
                    return payload, "response"
                if payload.get("status") in {"CANCELED", "PARTIAL_CANCELED", "ABORTED", "EXPIRED"}:
                    return payload, "rejected"
                return payload, "unknown"
            if 400 <= response.status_code < 500 and response.status_code != 409:
                try:
                    error_payload = response.json()
                except ValueError:
                    error_payload = {"status": "FAILED", "code": "PROVIDER_REJECTED"}
                return error_payload, "rejected"
        except (httpx.HTTPError, ValueError):
            pass

        # Never create a fresh order after a timeout or conflict: query using the original ID.
        recovered = await find_payment_by_order(client, order_id)
        if recovered is not None:
            return recovered, "recovered"
        return None, "unknown"

    def activate_subscription(
        db: Session,
        subscription: PaymentSubscription,
        payment: PaymentRecord,
        provider_payment: dict,
    ) -> None:
        now = utcnow()
        plan = ensure_user_plan(db, subscription.user_id)
        period_start = now
        active_period_start = now

        if (
            plan.plan == "pro"
            and plan.subscription_status == "active"
            and plan.current_period_end is not None
        ):
            existing_end = as_utc(plan.current_period_end)
            if existing_end > now:
                period_start = existing_end
                active_period_start = (
                    as_utc(plan.current_period_start)
                    if plan.current_period_start is not None else now
                )

        period_end = add_calendar_month(period_start)
        payment.payment_key = provider_payment["paymentKey"]
        payment.status = "approved"
        payment.provider_status = str(provider_payment.get("status", "DONE"))[:30]
        payment.approved_at = now
        payment.period_start = period_start
        payment.period_end = period_end

        plan.plan = "pro"
        plan.billing_interval = "monthly"
        plan.subscription_status = "active"
        plan.current_period_start = active_period_start
        plan.current_period_end = period_end
        plan.updated_at = now

        subscription.status = "active"
        subscription.next_billing_at = period_end
        subscription.renewal_order_id = None
        subscription.renewal_started_at = None
        subscription.updated_at = now

    @router.post("/api/billing/subscription/auth")
    def start_billing_auth(
        request: Request,
        db: Session = Depends(get_db),
        _: None = Depends(require_csrf),
    ):
        user = signed_in_user(request, db)
        require_billing_ready()
        subscription = db.get(PaymentSubscription, user.discord_id)

        if subscription and subscription.status in {
            "active", "processing", "pending_first_charge", "pending_auth"
        }:
            raise HTTPException(status_code=409, detail="이미 자동결제 등록이 진행 중이거나 활성화되어 있습니다.")
        if subscription and subscription.billing_key_encrypted:
            raise HTTPException(
                status_code=409,
                detail="기존 결제수단을 먼저 해지한 뒤 새 카드를 등록해 주세요.",
            )

        customer_key = "ss_" + secrets.token_urlsafe(32)
        if subscription is None:
            subscription = PaymentSubscription(
                user_id=user.discord_id,
                customer_key=customer_key,
                billing_key_encrypted=None,
                status="pending_auth",
            )
            db.add(subscription)
        else:
            subscription.customer_key = customer_key
            subscription.billing_key_encrypted = None
            subscription.status = "pending_auth"
            subscription.next_billing_at = None
            subscription.cancel_at_period_end = False
            subscription.renewal_order_id = None
            subscription.renewal_started_at = None
            subscription.updated_at = utcnow()
        db.commit()

        base_url = settings.public_base_url.rstrip("/")
        return {
            "clientKey": settings.toss_client_key,
            "customerKey": customer_key,
            "successUrl": base_url + "/billing/recurring/success",
            "failUrl": base_url + "/billing/recurring/fail",
        }

    @router.get("/billing/recurring/success")
    async def finish_billing_auth(
        request: Request,
        authKey: str = "",
        customerKey: str = "",
        db: Session = Depends(get_db),
    ):
        user_id = request.session.get("user_id")
        if not user_id:
            return RedirectResponse("/auth/login", status_code=303)
        try:
            require_billing_ready()
        except HTTPException:
            return RedirectResponse("/billing?recurring=unavailable", status_code=303)

        if not authKey or len(authKey) > 300 or not customerKey or len(customerKey) > 255:
            return RedirectResponse("/billing?recurring=invalid", status_code=303)

        subscription = db.scalar(
            select(PaymentSubscription)
            .where(PaymentSubscription.user_id == str(user_id))
            .with_for_update()
        )
        if subscription is None or not secrets.compare_digest(subscription.customer_key, customerKey):
            return RedirectResponse("/billing?recurring=invalid", status_code=303)

        if subscription.status == "active":
            return RedirectResponse("/billing?recurring=active", status_code=303)
        if subscription.status in {"processing", "issuing_key"}:
            return RedirectResponse("/billing?recurring=pending", status_code=303)

        if subscription.status == "pending_auth":
            # Claim the one-time authKey before contacting Toss. If the response
            # is ambiguous, do not replay the authKey or issue a second key.
            subscription.status = "issuing_key"
            subscription.renewal_started_at = utcnow()
            subscription.updated_at = utcnow()
            db.commit()

            try:
                async with httpx.AsyncClient(timeout=20.0) as client:
                    response = await client.post(
                        f"{TOSS_API}/v1/billing/authorizations/issue",
                        json={"authKey": authKey, "customerKey": customerKey},
                        headers=auth_headers(),
                    )
                if not response.is_success:
                    subscription.status = "payment_failed"
                    subscription.renewal_started_at = None
                    subscription.updated_at = utcnow()
                    db.commit()
                    return RedirectResponse("/billing?recurring=provider-rejected", status_code=303)

                billing_data = response.json()
                billing_key = billing_data.get("billingKey") if isinstance(billing_data, dict) else None
                issued_customer_key = billing_data.get("customerKey") if isinstance(billing_data, dict) else None
                if (
                    not isinstance(billing_key, str)
                    or not billing_key
                    or not isinstance(issued_customer_key, str)
                    or not secrets.compare_digest(issued_customer_key, customerKey)
                ):
                    subscription.status = "payment_failed"
                    subscription.renewal_started_at = None
                    subscription.updated_at = utcnow()
                    db.commit()
                    return RedirectResponse("/billing?recurring=invalid", status_code=303)

                encrypted_key = encrypt_billing_key(billing_key, settings.billing_encryption_key)
                order_id = create_order_id()
                payment = PaymentRecord(
                    id=str(uuid.uuid4()),
                    user_id=str(user_id),
                    order_id=order_id,
                    payment_type="recurring_initial",
                    amount=PRO_MONTHLY_PRICE,
                    order_name=PRO_MONTHLY_ORDER_NAME,
                    status="processing",
                )
                db.add(payment)
                subscription.billing_key_encrypted = encrypted_key
                subscription.status = "processing"
                subscription.renewal_order_id = order_id
                subscription.renewal_started_at = utcnow()
                subscription.updated_at = utcnow()
                db.commit()

            except (httpx.HTTPError, ValueError):
                # The provider may have issued a key before the connection failed.
                # Keep issuing_key so this one-time authKey cannot be replayed.
                db.commit()
                return RedirectResponse("/billing?recurring=pending", status_code=303)

        if subscription.status != "processing" or not subscription.renewal_order_id:
            return RedirectResponse("/billing?recurring=invalid", status_code=303)

        payment = db.scalar(
            select(PaymentRecord).where(
                PaymentRecord.order_id == subscription.renewal_order_id,
                PaymentRecord.user_id == str(user_id),
            )
        )
        if payment is None or not subscription.billing_key_encrypted:
            return RedirectResponse("/billing?recurring=invalid", status_code=303)

        # The processing status and lease are committed before the external charge.
        # A duplicate browser redirect cannot start a second request.
        if subscription.renewal_started_at is None:
            subscription.renewal_started_at = utcnow()
            db.commit()

        try:
            billing_key = decrypt_billing_key(
                subscription.billing_key_encrypted, settings.billing_encryption_key
            )
            async with httpx.AsyncClient(timeout=70.0) as client:
                provider_payment, outcome = await charge_billing_key(
                    client, billing_key, subscription.customer_key, payment.order_id
                )
        except (ValueError, httpx.HTTPError):
            return RedirectResponse("/billing?recurring=pending", status_code=303)

        if not _payment_matches(provider_payment, payment.order_id):
            if outcome != "unknown":
                payment.status = "failed"
                payment.provider_status = str((provider_payment or {}).get("status", "FAILED"))[:30]
                subscription.status = "payment_failed"
                subscription.renewal_order_id = None
                subscription.renewal_started_at = None
                subscription.updated_at = utcnow()
                db.commit()
                return RedirectResponse("/billing?recurring=charge-failed", status_code=303)
            return RedirectResponse("/billing?recurring=pending", status_code=303)

        activate_subscription(db, subscription, payment, provider_payment)
        db.commit()
        return RedirectResponse("/billing?recurring=active", status_code=303)

    @router.get("/billing/recurring/fail")
    def billing_auth_failed(request: Request, db: Session = Depends(get_db)):
        user_id = request.session.get("user_id")
        if not user_id:
            return RedirectResponse("/auth/login", status_code=303)
        subscription = db.get(PaymentSubscription, str(user_id))
        if subscription and subscription.status == "pending_auth":
            subscription.status = "payment_failed"
            subscription.updated_at = utcnow()
            db.commit()
        return RedirectResponse("/billing?recurring=cancelled", status_code=303)

    @router.post("/api/billing/subscription/cancel")
    async def cancel_subscription(
        request: Request,
        db: Session = Depends(get_db),
        _: None = Depends(require_csrf),
    ):
        user = signed_in_user(request, db)
        # Cancellation remains available even when new recurring enrollment is disabled.
        try:
            ensure_test_credentials(settings.toss_client_key, settings.toss_secret_key, settings.toss_mode)
        except ValueError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        subscription = db.scalar(
            select(PaymentSubscription)
            .where(PaymentSubscription.user_id == user.discord_id)
            .with_for_update()
        )
        allowed_states = {"active", "pending_auth", "payment_failed", "past_due", "cancel_pending"}
        if subscription is None or subscription.status not in allowed_states:
            raise HTTPException(status_code=404, detail="해지할 자동결제 구독을 찾을 수 없습니다.")

        # Stop future scheduler charges first. Keep the encrypted key until Toss
        # confirms deletion, so a failed deletion can be retried safely.
        subscription.status = "cancel_pending"
        subscription.cancel_at_period_end = True
        subscription.next_billing_at = None
        subscription.renewal_order_id = None
        subscription.renewal_started_at = None
        subscription.updated_at = utcnow()
        db.commit()

        if subscription.billing_key_encrypted:
            try:
                billing_key = decrypt_billing_key(
                    subscription.billing_key_encrypted, settings.billing_encryption_key
                )
                async with httpx.AsyncClient(timeout=20.0) as client:
                    response = await client.delete(
                        f"{TOSS_API}/v1/billing/{quote(billing_key, safe='')}",
                        headers=auth_headers(),
                    )
                # A 404 means the provider no longer has this key, which is
                # already the intended result of cancellation.
                if not response.is_success and response.status_code != 404:
                    raise HTTPException(
                        status_code=502,
                        detail="자동결제는 먼저 중단했지만 결제수단 삭제 확인이 지연되고 있습니다. 잠시 후 다시 시도해 주세요.",
                    )
            except (httpx.HTTPError, ValueError) as exc:
                raise HTTPException(
                    status_code=502,
                    detail="자동결제는 먼저 중단했지만 결제수단 삭제를 확인하지 못했습니다. 잠시 후 다시 시도해 주세요.",
                ) from exc

        subscription.status = "canceled"
        subscription.billing_key_encrypted = None
        subscription.updated_at = utcnow()
        db.commit()
        return {"success": True, "status": "canceled"}

    @router.post("/internal/billing/renew-due")
    async def renew_due_subscriptions(request: Request, db: Session = Depends(get_db)):
        if not settings.toss_billing_ready:
            raise HTTPException(status_code=503, detail="자동결제 예약 작업 설정이 완료되지 않았습니다.")
        supplied = request.headers.get("authorization", "")
        expected = "Bearer " + settings.billing_cron_secret
        if not supplied or not secrets.compare_digest(expected, supplied):
            raise HTTPException(status_code=401, detail="작업 인증에 실패했습니다.")

        now = utcnow()
        stale_before = now - RECONCILE_AFTER
        due = db.scalars(
            select(PaymentSubscription)
            .where(
                or_(
                    and_(
                        PaymentSubscription.status == "active",
                        PaymentSubscription.cancel_at_period_end.is_(False),
                        PaymentSubscription.next_billing_at.is_not(None),
                        PaymentSubscription.next_billing_at <= now,
                    ),
                    and_(
                        PaymentSubscription.status == "processing",
                        PaymentSubscription.renewal_started_at.is_not(None),
                        PaymentSubscription.renewal_started_at <= stale_before,
                    ),
                )
            )
            .order_by(PaymentSubscription.next_billing_at.asc())
            .limit(20)
            .with_for_update(skip_locked=True)
        ).all()

        claimed: list[tuple[PaymentSubscription, PaymentRecord, str]] = []
        for subscription in due:
            if subscription.status == "active":
                if not subscription.billing_key_encrypted:
                    subscription.status = "past_due"
                    subscription.updated_at = now
                    continue
                order_id = create_order_id()
                payment = PaymentRecord(
                    id=str(uuid.uuid4()),
                    user_id=subscription.user_id,
                    order_id=order_id,
                    payment_type="recurring_renewal",
                    amount=PRO_MONTHLY_PRICE,
                    order_name=PRO_MONTHLY_ORDER_NAME,
                    status="processing",
                )
                db.add(payment)
                subscription.status = "processing"
                subscription.renewal_order_id = order_id
            else:
                order_id = subscription.renewal_order_id or ""
                payment = db.scalar(
                    select(PaymentRecord).where(
                        PaymentRecord.order_id == order_id,
                        PaymentRecord.user_id == subscription.user_id,
                    )
                ) if order_id else None
                if payment is None:
                    subscription.status = "past_due"
                    subscription.renewal_order_id = None
                    subscription.renewal_started_at = None
                    subscription.updated_at = now
                    continue

            subscription.renewal_started_at = now
            subscription.updated_at = now
            claimed.append((subscription, payment, order_id))

        # Claim all selected subscriptions before any network call, so another
        # scheduler invocation cannot pick up the same due work.
        db.commit()

        processed = 0
        failed = 0
        pending = 0
        for subscription, payment, order_id in claimed:
            if not subscription.billing_key_encrypted:
                subscription.status = "past_due"
                payment.status = "failed"
                payment.provider_status = "MISSING_BILLING_KEY"
                subscription.renewal_order_id = None
                subscription.renewal_started_at = None
                subscription.updated_at = utcnow()
                db.commit()
                failed += 1
                continue

            try:
                billing_key = decrypt_billing_key(
                    subscription.billing_key_encrypted, settings.billing_encryption_key
                )
                async with httpx.AsyncClient(timeout=70.0) as client:
                    provider_payment, outcome = await charge_billing_key(
                        client, billing_key, subscription.customer_key, order_id
                    )
            except (ValueError, httpx.HTTPError):
                pending += 1
                continue

            if _payment_matches(provider_payment, order_id):
                activate_subscription(db, subscription, payment, provider_payment)
                db.commit()
                processed += 1
            elif outcome == "unknown":
                # Keep the same order ID. It can only be reconciled, never replaced.
                pending += 1
            else:
                payment.status = "failed"
                payment.provider_status = str((provider_payment or {}).get("status", "FAILED"))[:30]
                subscription.status = "past_due"
                subscription.renewal_order_id = None
                subscription.renewal_started_at = None
                subscription.updated_at = utcnow()
                db.commit()
                failed += 1

        return {"processed": processed, "failed": failed, "pending_reconciliation": pending}

    return router
