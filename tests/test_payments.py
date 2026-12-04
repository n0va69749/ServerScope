import unittest

from cryptography.fernet import Fernet

from serverscope.web.payments import (
    PRO_MONTHLY_PRICE,
    decrypt_billing_key,
    encrypt_billing_key,
    ensure_test_credentials,
    toss_basic_auth,
    verify_pro_monthly_amount,
)


class PaymentHelpersTests(unittest.TestCase):
    def test_test_mode_rejects_live_keys_and_live_mode(self):
        ensure_test_credentials("test_client", "test_secret", "test")
        with self.assertRaises(ValueError):
            ensure_test_credentials("live_client", "live_secret", "test")
        with self.assertRaises(ValueError):
            ensure_test_credentials("test_client", "test_secret", "live")

    def test_amount_must_match_server_price_exactly(self):
        self.assertTrue(verify_pro_monthly_amount(PRO_MONTHLY_PRICE))
        self.assertFalse(verify_pro_monthly_amount(1))
        self.assertFalse(verify_pro_monthly_amount(True))
        self.assertFalse(verify_pro_monthly_amount("4900"))

    def test_toss_basic_auth_format(self):
        self.assertTrue(toss_basic_auth("test_secret").startswith("Basic "))
        with self.assertRaises(ValueError):
            toss_basic_auth("")

    def test_billing_key_is_encrypted_at_rest(self):
        key = Fernet.generate_key().decode("ascii")
        encrypted = encrypt_billing_key("billing-secret-value", key)
        self.assertNotIn("billing-secret-value", encrypted)
        self.assertEqual(decrypt_billing_key(encrypted, key), "billing-secret-value")
        with self.assertRaises(ValueError):
            decrypt_billing_key(encrypted, Fernet.generate_key().decode("ascii"))


if __name__ == "__main__":
    unittest.main()
