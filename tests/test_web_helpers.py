import unittest

from serverscope.web.config import Settings
from serverscope.web.discord_api import _can_view_channel, _permission_names


class WebHelperTests(unittest.TestCase):
    def test_permission_names_decode_discord_bitfield(self):
        names = _permission_names((1 << 3) | (1 << 5))
        self.assertIn("administrator", names)
        self.assertIn("manage_guild", names)

    def test_everyone_overwrite_can_grant_view(self):
        result = _can_view_channel(0, [
            {"id": "100", "type": 0, "allow": str(1 << 10), "deny": "0"}
        ], {"100"}, "100", "999")
        self.assertTrue(result)

    def test_everyone_overwrite_can_deny_view(self):
        result = _can_view_channel(1 << 10, [
            {"id": "100", "type": 0, "allow": "0", "deny": str(1 << 10)}
        ], {"100"}, "100", "999")
        self.assertFalse(result)

    def test_role_allow_overrides_another_role_deny(self):
        result = _can_view_channel(1 << 10, [
            {"id": "100", "type": 0, "allow": "0", "deny": "0"},
            {"id": "200", "type": 0, "allow": str(1 << 10), "deny": "0"},
            {"id": "300", "type": 0, "allow": "0", "deny": str(1 << 10)},
        ], {"100", "200", "300"}, "100", "999")
        self.assertTrue(result)

    def test_member_overwrite_is_applied_last(self):
        result = _can_view_channel(1 << 10, [
            {"id": "100", "type": 0, "allow": "0", "deny": "0"},
            {"id": "999", "type": 1, "allow": "0", "deny": str(1 << 10)},
        ], {"100"}, "100", "999")
        self.assertFalse(result)

    def test_missing_oauth_settings_are_not_ready(self):
        settings = Settings("", "", "", "", "sqlite:///./test.db", False, "")
        self.assertFalse(settings.oauth_ready)

    def test_short_session_secret_is_not_ready(self):
        settings = Settings(
            "client", "secret", "https://example.com/callback",
            "short", "sqlite:///./test.db", True, "",
        )
        self.assertFalse(settings.oauth_ready)

    def test_payment_settings_default_to_sandbox_disabled(self):
        settings = Settings("", "", "", "", "sqlite:///./test.db", False, "")
        self.assertFalse(settings.toss_test_ready)
        self.assertEqual(settings.toss_mode, "test")
        self.assertEqual(settings.public_base_url, "https://serverscope.onrender.com")


if __name__ == "__main__":
    unittest.main()
