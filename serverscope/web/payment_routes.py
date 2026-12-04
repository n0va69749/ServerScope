from __future__ import annotations

import secrets
import uuid
from datetime import timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session
from urllib.parse import quote

from .models import PaymentRecord, PaymentSubscription, User, utcnow
from .payments import (
    PRO_MONTHLY_DAYS,
    PRO_MONTHLY_ORDER_NAME,
    PRO_MONTHLY_PRICE,
    create_order_id,
    ensure_test_credentials,
    toss_basic_auth,
    verify_pro_monthly_amount,
)
from .plans import ensure_user_plan, plan_context


def _as_utc(value):
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def build_payment_router(settings, session_factory, templates: Jinja2Templates) -> APIRouter:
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

    def require_test_mode() -> None:
        try:
            ensure_test_credentials(settings.toss_client_key, settings.toss_secret_key, settings.toss_mode)
        except ValueError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    def apply_manual_pro(db: Session, user_id: str, payment: PaymentRecord, provider_payment: dict) -> None:
        now = utcnow()
        plan = ensure_user_plan(db, user_id)
        paid_period_start = now
        active_period_start = now
        if (
            plan.plan == "pro"
            and plan.subscription_status == "active"
            and plan.current_period_end is not None
        ):
            existing_end = _as_utc(plan.current_period_end)
            if existing_end > now:
                paid_period_start = existing_end
                active_period_start = (
                    _as_utc(plan.current_period_start)
                    if plan.current_period_start is not None else now
                )
        end = paid_period_start + timedelta(days=PRO_MONTHLY_DAYS)

        payment.status = "approved"
        payment.provider_status = str(provider_payment.get("status", "DONE"))[:30]
        payment.approved_at = now
        payment.period_start = paid_period_start
        payment.period_end = end

        plan.plan = "pro"
        plan.billing_interval = "monthly"
        plan.subscription_status = "active"
        # Keep the active period's original start when a pass extends its end.
        plan.current_period_start = active_period_start
        plan.current_period_end = end
        plan.updated_at = now

    @router.post("/api/payments/orders")
    def create_manual_order(
        request: Request,
        db: Session = Depends(get_db),
        _: None = Depends(require_csrf),
    ):
        user = signed_in_user(request, db)
        require_test_mode()
        recurring = db.get(PaymentSubscription, user.discord_id)
        if recurring and recurring.status in {"active", "processing", "pending_first_charge", "pending_auth", "issuing_key"}:
            raise HTTPException(status_code=409, detail="자동 갱신 구독이 등록되어 있습니다. 먼저 구독 상태를 확인해 주세요.")

        order_id = create_order_id()
        record = PaymentRecord(
            id=str(uuid.uuid4()),
            user_id=user.discord_id,
            order_id=order_id,
            payment_type="one_time",
            amount=PRO_MONTHLY_PRICE,
            order_name=PRO_MONTHLY_ORDER_NAME,
            status="pending",
        )
        db.add(record)
        db.commit()

        base_url = settings.public_base_url.rstrip("/")
        return {
            "clientKey": settings.toss_client_key,
            "customerKey": "ss_" + secrets.token_urlsafe(24),
            "orderId": order_id,
            "orderName": PRO_MONTHLY_ORDER_NAME,
            "amount": {"value": PRO_MONTHLY_PRICE, "currency": "KRW"},
            "successUrl": base_url + "/billing/success",
            "failUrl": base_url + "/billing?payment=failed",
        }

    @router.get("/billing/success", response_class=HTMLResponse)
    def payment_success_page(request: Request):
        if not request.session.get("user_id"):
            return RedirectResponse("/auth/login", status_code=303)
        csrf = request.session.get("csrf_token", "")
        return templates.TemplateResponse(
            request=request,
            name="billing_success.html",
            context={"csrf": csrf},
        )

    @router.post("/api/payments/confirm")
    async def confirm_manual_payment(
        request: Request,
        db: Session = Depends(get_db),
        _: None = Depends(require_csrf),
    ):
        user = signed_in_user(request, db)
        require_test_mode()

        try:
            payload = await request.json()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="결제 승인 요청 형식이 올바르지 않습니다.") from exc

        payment_key = payload.get("paymentKey") if isinstance(payload, dict) else None
        order_id = payload.get("orderId") if isinstance(payload, dict) else None
        amount = payload.get("amount") if isinstance(payload, dict) else None
        if not isinstance(payment_key, str) or not payment_key or len(payment_key) > 200:
            raise HTTPException(status_code=400, detail="결제 식별 정보가 올바르지 않습니다.")
        if not isinstance(order_id, str) or not order_id:
            raise HTTPException(status_code=400, detail="주문 정보가 올바르지 않습니다.")
        if not verify_pro_monthly_amount(amount):
            raise HTTPException(status_code=400, detail="결제 금액이 올바르지 않습니다.")

        payment = db.scalar(
            select(PaymentRecord)
            .where(PaymentRecord.order_id == order_id, PaymentRecord.user_id == user.discord_id)
            .with_for_update()
        )
        if payment is None:
            raise HTTPException(status_code=404, detail="유효한 주문을 찾을 수 없습니다.")
        if payment.payment_type != "one_time":
            raise HTTPException(status_code=400, detail="일반 결제 주문이 아닙니다.")
        if payment.amount != amount or payment.amount != PRO_MONTHLY_PRICE:
            raise HTTPException(status_code=400, detail="주문 금액이 일치하지 않습니다.")
        if payment.status == "approved":
            if payment.payment_key != payment_key:
                raise HTTPException(status_code=409, detail="이미 다른 결제 정보로 처리된 주문입니다.")
            return {"success": True, "status": "DONE", "alreadyApproved": True}
        order_age_seconds = (utcnow() - _as_utc(payment.created_at)).total_seconds()
        if order_age_seconds > 30 * 60 and payment.status == "pending":
            payment.status = "expired"
            db.commit()
            raise HTTPException(status_code=410, detail="주문 유효 시간이 지났습니다. 새 주문을 만들어 주세요.")
        if order_age_seconds > 30 * 60 and payment.status != "confirming":
            raise HTTPException(status_code=410, detail="주문 유효 시간이 지났습니다. 새 주문을 만들어 주세요.")
        if payment.status not in {"pending", "confirming"}:
            raise HTTPException(status_code=409, detail="이미 처리할 수 없는 주문입니다.")
        if payment.payment_key and payment.payment_key != payment_key:
            raise HTTPException(status_code=409, detail="주문에 연결된 결제 정보가 다릅니다.")

        payment.payment_key = payment_key
        payment.status = "confirming"
        db.commit()

        auth_header = toss_basic_auth(settings.toss_secret_key)
        provider_payment = None
        async with httpx.AsyncClient(timeout=15.0) as client:
            try:
                response = await client.post(
                    "https://api.tosspayments.com/v1/payments/confirm",
                    json={"paymentKey": payment_key, "orderId": order_id, "amount": payment.amount},
                    headers={
                        "Authorization": auth_header,
                        "Content-Type": "application/json",
                        "Idempotency-Key": payment.id,
                    },
                )
                if response.is_success:
                    provider_payment = response.json()
                else:
                    # A non-2xx confirmation can still be ambiguous. Only a
                    # verified DONE payment may grant Pro; otherwise preserve
                    # the same order/payment key for a safe retry or review.
                    query = await client.get(
                        "https://api.tosspayments.com/v1/payments/" + quote(payment_key, safe=""),
                        headers={"Authorization": auth_header},
                    )
                    if query.is_success:
                        query_payload = query.json()
                        provider_payment = query_payload if isinstance(query_payload, dict) else None
                    else:
                        provider_payment = None
            except (httpx.HTTPError, ValueError):
                # The initial request may have succeeded at Toss even when the
                # response was lost. Keep the committed confirming state and
                # allow the same order/payment key to be reconciled later.
                db.expire_all()
                return JSONResponse(
                    status_code=202,
                    content={"success": False, "status": "pending_reconciliation"},
                )

        if (
            not isinstance(provider_payment, dict)
            or provider_payment.get("status") != "DONE"
            or provider_payment.get("orderId") != order_id
            or provider_payment.get("paymentKey") != payment_key
            or provider_payment.get("totalAmount") != payment.amount
        ):
            # A missing lookup result or a non-final provider state is not
            # proof that the charge failed. Do not release this order for a
            # second payment and do not mark it failed prematurely.
            provider_status = str((provider_payment or {}).get("status", ""))[:30]
            if provider_status not in {"CANCELED", "ABORTED", "EXPIRED"}:
                db.expire_all()
                return JSONResponse(
                    status_code=202,
                    content={"success": False, "status": "pending_reconciliation"},
                )
            payment.status = "failed"
            payment.provider_status = provider_status
            db.commit()
            raise HTTPException(status_code=400, detail="결제가 완료되지 않았습니다. 새 주문을 만들어 주세요.")

        apply_manual_pro(db, user.discord_id, payment, provider_payment)
        db.commit()
        return {
            "success": True,
            "status": "DONE",
            "plan": plan_context(db, user.discord_id)["plan"],
            "periodEnd": payment.period_end.isoformat() if payment.period_end else None,
        }

    return router
