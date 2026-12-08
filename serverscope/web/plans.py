from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import AuditQuotaReservation, PlanUsage, UserPlan


PLAN_LIMITS = {
    "free": {"servers": 1, "audits": 3, "history_limit": 3, "history_days": None},
    "plus": {"servers": 2, "audits": 12, "history_limit": None, "history_days": 30},
    "pro": {"servers": 5, "audits": 30, "history_limit": None, "history_days": 90},
}


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def free_period(now: datetime | None = None) -> tuple[datetime, datetime]:
    current = as_utc(now or datetime.now(timezone.utc)).astimezone(ZoneInfo("Asia/Seoul"))
    start = current.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if start.month == 12:
        end = start.replace(year=start.year + 1, month=1)
    else:
        end = start.replace(month=start.month + 1)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def ensure_user_plan(db: Session, user_id: str) -> UserPlan:
    plan = db.get(UserPlan, user_id)
    if plan is None:
        plan = UserPlan(user_id=user_id, plan="free", billing_interval="monthly",
                        subscription_status="inactive")
        db.add(plan)
        db.flush()
    return plan


def plan_context(db: Session, user_id: str, now: datetime | None = None) -> dict:
    current = as_utc(now or datetime.now(timezone.utc))
    record = ensure_user_plan(db, user_id)
    if (
        record.plan in {"plus", "pro"}
        and record.subscription_status == "active"
        and record.current_period_start is not None
        and record.current_period_end is not None
    ):
        start = as_utc(record.current_period_start)
        end = as_utc(record.current_period_end)
        if start <= current < end:
            return {
                "plan": record.plan,
                "billing_interval": record.billing_interval,
                "period_start": start,
                "period_end": end,
            }
    start, end = free_period(current)
    return {
        "plan": "free",
        "billing_interval": "monthly",
        "period_start": start,
        "period_end": end,
    }


def get_plan_usage(db: Session, user_id: str, period_start: datetime, create: bool = False) -> PlanUsage | None:
    usage = db.scalar(
        select(PlanUsage).where(
            PlanUsage.user_id == user_id,
            PlanUsage.period_start == period_start,
        )
    )
    if usage is None and create:
        usage = PlanUsage(user_id=user_id, period_start=period_start,
                          used_audits=0, reserved_audits=0)
        db.add(usage)
        db.flush()
    return usage


def settle_audit_quota(db: Session, job_id: str, consume: bool) -> None:
    reservation = db.get(AuditQuotaReservation, job_id)
    if reservation is None or reservation.status != "reserved":
        return
    usage = get_plan_usage(db, reservation.user_id, reservation.period_start)
    if usage is not None:
        usage.reserved_audits = max(0, usage.reserved_audits - 1)
        if consume:
            usage.used_audits += 1
    reservation.status = "consumed" if consume else "released"
