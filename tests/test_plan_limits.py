import asyncio
import json
import unittest
import uuid
from dataclasses import replace
from unittest.mock import patch
from datetime import timedelta

from fastapi import HTTPException
from starlette.requests import Request

from serverscope.web.database import Base
from serverscope.web import main as web_main
from serverscope.web.main import SessionLocal, engine, register_guild, run_audit
from serverscope.web.models import (
    AuditJob, AuditQuotaReservation, AuditRun, GuildAccess, PlanUsage, RegisteredGuild,
    User, UserPlan, WorkerGuild, WorkerState, utcnow,
)
from serverscope.web.plans import PLAN_LIMITS, free_period, get_plan_usage, plan_context, settle_audit_quota


def make_request(method="POST", path="/api/test"):
    return Request({
        "type": "http",
        "http_version": "1.1",
        "method": method,
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(b"x-csrf-token", b"test-csrf")],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 443),
        "session": {"csrf_token": "test-csrf"},
    })



def make_worker_request(path, payload):
    raw_body = json.dumps(payload).encode("utf-8")
    body_sent = False

    async def receive():
        nonlocal body_sent
        if body_sent:
            return {"type": "http.request", "body": b"", "more_body": False}
        body_sent = True
        return {"type": "http.request", "body": raw_body, "more_body": False}

    return Request({
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(b"authorization", b"Bearer test-worker-secret")],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 443),
    }, receive)


class PlanLimitTests(unittest.TestCase):
    def setUp(self):
        Base.metadata.create_all(bind=engine)
        self.db = SessionLocal()
        self.user_id = "test" + uuid.uuid4().hex[:16]
        self.guild_base = 800000000000000000 + (uuid.uuid4().int % 100000000000000000)
        self.guild_ids = [str(self.guild_base + index) for index in range(1, 7)]
        self.user = User(discord_id=self.user_id, username="Plan test")
        self.db.add(self.user)
        self.db.merge(WorkerState(id="primary", last_seen_at=utcnow()))
        for index, guild_id in enumerate(self.guild_ids, start=1):
            self.db.add(GuildAccess(
                user_id=self.user_id, guild_id=guild_id, name=f"Test guild {index}",
                owner=True, permissions="0",
            ))
            self.db.add(WorkerGuild(guild_id=guild_id, name=f"Test guild {index}"))
        self.db.commit()

    def tearDown(self):
        self.db.rollback()
        self.db.close()

    def test_free_server_registration_cap(self):
        result = register_guild(
            self.guild_ids[0], make_request(), self.user, self.db
        )
        self.assertTrue(result["registered"])
        with self.assertRaises(HTTPException) as raised:
            register_guild(self.guild_ids[1], make_request(), self.user, self.db)
        self.assertEqual(raised.exception.status_code, 403)
        self.assertEqual(PLAN_LIMITS["free"]["servers"], 1)

    def test_free_audit_quota_reserves_inflight_jobs(self):
        register_guild(self.guild_ids[0], make_request(), self.user, self.db)
        jobs = []
        for _ in range(3):
            jobs.append(run_audit(
                self.guild_ids[0], make_request(), self.user, self.db
            )["job_id"])
        with self.assertRaises(HTTPException) as raised:
            run_audit(self.guild_ids[0], make_request(), self.user, self.db)
        self.assertEqual(raised.exception.status_code, 429)

        # A job that fails before generating a report releases its reservation.
        settle_audit_quota(self.db, jobs[0], consume=False)
        self.db.commit()
        run_audit(self.guild_ids[0], make_request(), self.user, self.db)
        context = plan_context(self.db, self.user_id)
        usage = get_plan_usage(self.db, self.user_id, context["period_start"])
        self.assertEqual(usage.used_audits, 0)
        self.assertEqual(usage.reserved_audits, 3)

        settle_audit_quota(self.db, jobs[1], consume=True)
        self.db.commit()
        self.assertEqual(usage.used_audits, 1)
        self.assertEqual(usage.reserved_audits, 2)

    def _create_processing_job(self):
        context = plan_context(self.db, self.user_id)
        usage = get_plan_usage(self.db, self.user_id, context["period_start"], create=True)
        usage.reserved_audits += 1
        job_id = str(uuid.uuid4())
        self.db.add(AuditJob(
            id=job_id, user_id=self.user_id, guild_id=self.guild_ids[0], status="processing"
        ))
        self.db.flush()
        self.db.add(AuditQuotaReservation(
            job_id=job_id, user_id=self.user_id,
            period_start=context["period_start"], status="reserved",
        ))
        self.db.commit()
        return job_id, usage

    def test_partial_report_completion_consumes_one_audit(self):
        job_id, usage = self._create_processing_job()
        report = {
            "guild_id": self.guild_ids[0],
            "guild_name": "Partial test server",
            "score": None,
            "collection_complete": False,
            "collection_notes": ["일부 채널을 확인할 수 없습니다."],
            "findings": [],
        }
        request = make_worker_request(
            f"/internal/worker/jobs/{job_id}/complete", {"report": report}
        )
        with patch.object(
            web_main, "settings",
            replace(web_main.settings, bot_api_secret="test-worker-secret"),
        ):
            result = asyncio.run(web_main.worker_complete(job_id, request, self.db))

        self.assertEqual(result["status"], "completed")
        self.db.refresh(usage)
        reservation = self.db.get(AuditQuotaReservation, job_id)
        saved = self.db.get(AuditRun, job_id)
        self.assertEqual(reservation.status, "consumed")
        self.assertEqual(usage.used_audits, 1)
        self.assertEqual(usage.reserved_audits, 0)
        self.assertIsNotNone(saved)
        self.assertFalse(json.loads(saved.result_json)["collection_complete"])

    def test_worker_failure_without_report_releases_reservation(self):
        job_id, usage = self._create_processing_job()
        request = make_worker_request(
            f"/internal/worker/jobs/{job_id}/complete", {"error": "worker test failure"}
        )
        with patch.object(
            web_main, "settings",
            replace(web_main.settings, bot_api_secret="test-worker-secret"),
        ):
            result = asyncio.run(web_main.worker_complete(job_id, request, self.db))

        self.assertEqual(result["status"], "failed")
        self.db.refresh(usage)
        reservation = self.db.get(AuditQuotaReservation, job_id)
        self.assertEqual(reservation.status, "released")
        self.assertEqual(usage.used_audits, 0)
        self.assertEqual(usage.reserved_audits, 0)

    def test_account_history_includes_saved_reports_when_worker_is_offline(self):
        now = utcnow()
        run_ids = []
        for index in range(4):
            run_id = str(uuid.uuid4())
            run_ids.append(run_id)
            report = {
                "guild_id": self.guild_ids[index],
                "guild_name": f"History test {index}",
                "score": 90 - index,
                "findings": [],
            }
            self.db.add(AuditRun(
                id=run_id,
                user_id=self.user_id,
                guild_id=self.guild_ids[index],
                guild_name=f"History test {index}",
                score=90 - index,
                result_json=json.dumps(report, ensure_ascii=False),
                created_at=now - timedelta(hours=4 - index),
            ))
        state = self.db.get(WorkerState, "primary")
        state.last_seen_at = now - timedelta(minutes=5)
        self.db.commit()

        result = web_main.account_audit_history(self.user, self.db)
        self.assertEqual([item["id"] for item in result["audits"]], list(reversed(run_ids[1:])))
        detail = web_main.get_audit(run_ids[-1], self.user, self.db)
        self.assertEqual(detail["report"]["guild_name"], "History test 3")

    def test_pro_server_and_audit_limits(self):
        now = utcnow()
        self.db.add(UserPlan(
            user_id=self.user_id, plan="pro", billing_interval="monthly",
            subscription_status="active",
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=29),
        ))
        self.db.commit()
        for index in range(1, 6):
            register_guild(
                self.guild_ids[index - 1], make_request(), self.user, self.db
            )
        with self.assertRaises(HTTPException) as raised:
            register_guild(self.guild_ids[5], make_request(), self.user, self.db)
        self.assertEqual(raised.exception.status_code, 403)

        for _ in range(30):
            run_audit(self.guild_ids[0], make_request(), self.user, self.db)
        with self.assertRaises(HTTPException) as raised:
            run_audit(self.guild_ids[0], make_request(), self.user, self.db)
        self.assertEqual(raised.exception.status_code, 429)
        self.assertEqual(PLAN_LIMITS["pro"]["audits"], 30)

    def test_pro_audit_comparison_groups_new_resolved_and_unchanged_findings(self):
        now = utcnow()
        self.db.add(UserPlan(
            user_id=self.user_id, plan="pro", billing_interval="monthly",
            subscription_status="active",
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=29),
        ))
        old_report = {
            "guild_id": self.guild_ids[0], "guild_name": "Compare Test", "score": 70,
            "collection_complete": True,
            "findings": [
                {"rule_id": "RULE-A", "resource_type": "role", "resource_id": 1,
                 "title": "기존 문제", "severity": "high", "description": "old"},
                {"rule_id": "RULE-B", "resource_type": "channel", "resource_id": 2,
                 "title": "유지 문제", "severity": "medium", "description": "same"},
            ],
        }
        new_report = {
            "guild_id": self.guild_ids[0], "guild_name": "Compare Test", "score": 85,
            "collection_complete": True,
            "findings": [
                {"rule_id": "RULE-B", "resource_type": "channel", "resource_id": 2,
                 "title": "유지 문제", "severity": "medium", "description": "same"},
                {"rule_id": "RULE-C", "resource_type": "role", "resource_id": 3,
                 "title": "새 문제", "severity": "high", "description": "new"},
            ],
        }
        old_id, new_id = str(uuid.uuid4()), str(uuid.uuid4())
        self.db.add_all([
            AuditRun(id=old_id, user_id=self.user_id, guild_id=self.guild_ids[0],
                     guild_name="Compare Test", score=70,
                     result_json=json.dumps(old_report), created_at=now - timedelta(hours=2)),
            AuditRun(id=new_id, user_id=self.user_id, guild_id=self.guild_ids[0],
                     guild_name="Compare Test", score=85,
                     result_json=json.dumps(new_report), created_at=now - timedelta(hours=1)),
        ])
        self.db.commit()
        result = web_main.compare_audit(new_id, self.user, self.db)
        self.assertEqual(result["score_delta"], 15)
        self.assertEqual(result["counts"]["new"], 1)
        self.assertEqual(result["counts"]["resolved"], 1)
        self.assertEqual(result["counts"]["unchanged"], 1)

    def test_free_plan_cannot_compare_audit_results(self):
        now = utcnow()
        run_id = str(uuid.uuid4())
        self.db.add(AuditRun(
            id=run_id, user_id=self.user_id, guild_id=self.guild_ids[0],
            guild_name="Free Test", score=80, result_json=json.dumps({"findings": []}),
            created_at=now,
        ))
        self.db.commit()
        with self.assertRaises(HTTPException) as raised:
            web_main.compare_audit(run_id, self.user, self.db)
        self.assertEqual(raised.exception.status_code, 403)

    def test_expired_pro_falls_back_to_free(self):
        now = utcnow()
        self.db.add(UserPlan(
            user_id=self.user_id, plan="pro", billing_interval="yearly",
            subscription_status="active",
            current_period_start=now - timedelta(days=400),
            current_period_end=now - timedelta(days=1),
        ))
        self.db.commit()
        context = plan_context(self.db, self.user_id)
        self.assertEqual(context["plan"], "free")


if __name__ == "__main__":
    unittest.main()
