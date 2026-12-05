from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "web_users"

    discord_id: Mapped[str] = mapped_column(String(24), primary_key=True)
    username: Mapped[str] = mapped_column(String(100), nullable=False)
    global_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    avatar: Mapped[str | None] = mapped_column(String(128), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class GuildAccess(Base):
    __tablename__ = "web_guild_access"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("web_users.discord_id", ondelete="CASCADE"), index=True)
    guild_id: Mapped[str] = mapped_column(String(24), index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    icon: Mapped[str | None] = mapped_column(String(128), nullable=True)
    owner: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    permissions: Mapped[str] = mapped_column(String(32), default="0", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class AuditRun(Base):
    __tablename__ = "web_audit_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("web_users.discord_id", ondelete="CASCADE"), index=True)
    guild_id: Mapped[str] = mapped_column(String(24), index=True)
    guild_name: Mapped[str] = mapped_column(String(100), nullable=False)
    score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    result_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class AuditJob(Base):
    __tablename__ = "web_audit_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("web_users.discord_id", ondelete="CASCADE"), index=True)
    guild_id: Mapped[str] = mapped_column(String(24), index=True)
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True, nullable=False)
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ScheduledAudit(Base):
    __tablename__ = "web_scheduled_audits"
    __table_args__ = (UniqueConstraint("user_id", "guild_id", name="uq_scheduled_audit_user_guild"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("web_users.discord_id", ondelete="CASCADE"), index=True)
    guild_id: Mapped[str] = mapped_column(String(24), index=True)
    guild_name: Mapped[str] = mapped_column(String(100), nullable=False)
    frequency: Mapped[str] = mapped_column(String(10), default="weekly", nullable=False)
    run_time: Mapped[str] = mapped_column(String(5), default="09:00", nullable=False)
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str] = mapped_column(String(20), default="waiting", nullable=False)
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    current_job_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class WorkerState(Base):
    __tablename__ = "web_worker_state"

    id: Mapped[str] = mapped_column(String(20), primary_key=True, default="primary")
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class WorkerGuild(Base):
    __tablename__ = "web_worker_guilds"

    guild_id: Mapped[str] = mapped_column(String(24), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class UserPlan(Base):
    __tablename__ = "web_user_plans"

    user_id: Mapped[str] = mapped_column(ForeignKey("web_users.discord_id", ondelete="CASCADE"), primary_key=True)
    plan: Mapped[str] = mapped_column(String(12), default="free", nullable=False)
    billing_interval: Mapped[str] = mapped_column(String(12), default="monthly", nullable=False)
    subscription_status: Mapped[str] = mapped_column(String(20), default="inactive", nullable=False)
    current_period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class RegisteredGuild(Base):
    __tablename__ = "web_registered_guilds"
    __table_args__ = (UniqueConstraint("user_id", "guild_id", name="uq_registered_user_guild"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("web_users.discord_id", ondelete="CASCADE"), index=True)
    guild_id: Mapped[str] = mapped_column(String(24), index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    registered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class PlanUsage(Base):
    __tablename__ = "web_plan_usage"
    __table_args__ = (UniqueConstraint("user_id", "period_start", name="uq_plan_usage_user_period"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("web_users.discord_id", ondelete="CASCADE"), index=True)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_audits: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    reserved_audits: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class AuditQuotaReservation(Base):
    __tablename__ = "web_audit_quota_reservations"

    job_id: Mapped[str] = mapped_column(ForeignKey("web_audit_jobs.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("web_users.discord_id", ondelete="CASCADE"), index=True)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="reserved", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class PaymentRecord(Base):
    __tablename__ = "web_payment_records"
    __table_args__ = (UniqueConstraint("order_id", name="uq_payment_order_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("web_users.discord_id", ondelete="CASCADE"), index=True)
    order_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    payment_key: Mapped[str | None] = mapped_column(String(200), unique=True, nullable=True)
    payment_type: Mapped[str] = mapped_column(String(20), nullable=False)
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    order_name: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True, nullable=False)
    provider: Mapped[str] = mapped_column(String(20), default="tosspayments", nullable=False)
    provider_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class PaymentSubscription(Base):
    __tablename__ = "web_payment_subscriptions"

    user_id: Mapped[str] = mapped_column(ForeignKey("web_users.discord_id", ondelete="CASCADE"), primary_key=True)
    provider: Mapped[str] = mapped_column(String(20), default="tosspayments", nullable=False)
    customer_key: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    billing_key_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending_auth", nullable=False)
    next_billing_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    renewal_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    renewal_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
