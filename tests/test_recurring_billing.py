import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from serverscope.web.config import Settings
from serverscope.web.payments import PRO_MONTHLY_PRICE
from serverscope.web.recurring_billing import _payment_matches, add_calendar_month


KST = ZoneInfo("Asia/Seoul")


def settings(**overrides):
    values = {
        "discord_client_id": "",
        "discord_client_secret": "",
        "discord_redirect_uri": "",
        "session_secret": "",
        "database_url": "sqlite:///:memory:",
        "cookie_secure": False,
        "bot_api_secret": "",
    }
    values.update(overrides)
    return Settings(**values)


class RecurringBillingHelperTests(unittest.TestCase):
    def test_calendar_month_clamps_january_31_to_february_end(self):
        value = datetime(2027, 1, 31, 12, 0, tzinfo=KST)
        result = add_calendar_month(value).astimezone(KST)
        self.assertEqual((result.year, result.month, result.day), (2027, 2, 28))
        self.assertEqual((result.hour, result.minute), (12, 0))

    def test_calendar_month_handles_leap_february_and_year_rollover(self):
        leap = add_calendar_month(datetime(2028, 1, 31, 9, 0, tzinfo=KST)).astimezone(KST)
        year_end = add_calendar_month(datetime(2027, 12, 31, 9, 0, tzinfo=KST)).astimezone(KST)
        self.assertEqual((leap.year, leap.month, leap.day), (2028, 2, 29))
        self.assertEqual((year_end.year, year_end.month, year_end.day), (2028, 1, 31))

    def test_payment_response_must_match_order_status_and_fixed_amount(self):
        valid = {
            "status": "DONE",
            "orderId": "order_123456",
            "totalAmount": PRO_MONTHLY_PRICE,
            "paymentKey": "payment_key",
            "type": "BILLING",
            "card": {"number": "123456******1234"},
        }
        self.assertTrue(_payment_matches(valid, "order_123456"))
        self.assertFalse(_payment_matches(valid, "another_order"))
        self.assertFalse(_payment_matches({**valid, "totalAmount": PRO_MONTHLY_PRICE + 1}, "order_123456"))
        self.assertFalse(_payment_matches({**valid, "status": "IN_PROGRESS"}, "order_123456"))
        self.assertFalse(_payment_matches({**valid, "paymentKey": ""}, "order_123456"))
        self.assertFalse(_payment_matches({**valid, "type": "NORMAL"}, "order_123456"))
        self.assertFalse(_payment_matches({**valid, "card": None}, "order_123456"))

    def test_recurring_is_disabled_by_default(self):
        self.assertFalse(settings().toss_billing_ready)

    def test_recurring_requires_test_keys_storage_flag_and_cron_secret(self):
        from cryptography.fernet import Fernet

        key = Fernet.generate_key().decode("ascii")
        ready = settings(
            toss_client_key="test_client",
            toss_secret_key="test_sk_demo",
            toss_mode="test",
            billing_encryption_key=key,
            toss_billing_enabled=True,
            billing_cron_secret="x" * 40,
        )
        self.assertTrue(ready.toss_billing_ready)

        no_cron_secret = settings(
            toss_client_key="test_client",
            toss_secret_key="test_sk_demo",
            toss_mode="test",
            billing_encryption_key=key,
            toss_billing_enabled=True,
            billing_cron_secret="short",
        )
        self.assertFalse(no_cron_secret.toss_billing_ready)

        unsupported_gsk = settings(
            toss_client_key="test_client",
            toss_secret_key="test_gsk_demo",
            toss_mode="test",
            billing_encryption_key=key,
            toss_billing_enabled=True,
            billing_cron_secret="x" * 40,
        )
        self.assertFalse(unsupported_gsk.toss_billing_ready)


if __name__ == "__main__":
    unittest.main()
