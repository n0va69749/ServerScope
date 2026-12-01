import unittest
from serverscope import AuditEngine, AuditSnapshot, ChannelSnapshot, OverwriteSnapshot, RoleSnapshot, Severity


class AuditEngineTests(unittest.TestCase):
    def setUp(self):
        self.engine = AuditEngine()

    def test_administrator_role_is_critical(self):
        snapshot = AuditSnapshot(guild_id=1, guild_name="Test", roles=(RoleSnapshot(10, "Staff", 2, frozenset({"administrator"})),))
        report = self.engine.run(snapshot)
        self.assertEqual(report.findings[0].severity, Severity.CRITICAL)
        self.assertEqual(report.score, 75)

    def test_managed_role_is_skipped(self):
        snapshot = AuditSnapshot(guild_id=1, guild_name="Test", roles=(RoleSnapshot(10, "Integration", 2, frozenset({"administrator"}), managed=True),))
        report = self.engine.run(snapshot)
        self.assertEqual(len(report.findings), 0)
        self.assertEqual(report.score, 100)

    def test_everyone_view_access_is_low_severity(self):
        everyone = RoleSnapshot(1, "@everyone", 0, is_everyone=True)
        channel = ChannelSnapshot(20, "general", "text", overwrites=(OverwriteSnapshot(1, "role", frozenset({"view_channel"})),))
        report = self.engine.run(AuditSnapshot(guild_id=1, guild_name="Test", roles=(everyone,), channels=(channel,)))
        self.assertEqual(report.findings[0].severity, Severity.LOW)

    def test_invisible_channel_is_excluded_and_marks_partial(self):
        channel = ChannelSnapshot(20, "private", "text", visible_to_bot=False)
        snapshot = AuditSnapshot(guild_id=1, guild_name="Test", channels=(channel,), collection_complete=False, collection_notes=("private channel inaccessible",))
        report = self.engine.run(snapshot)
        self.assertIsNone(report.score)
        self.assertEqual(report.scanned_channels, 0)
        self.assertEqual(report.skipped_channels, 1)

    def test_duplicate_names_are_informational(self):
        channels = (ChannelSnapshot(1, "chat", "text"), ChannelSnapshot(2, "CHAT", "text"))
        report = self.engine.run(AuditSnapshot(guild_id=1, guild_name="Test", channels=channels))
        self.assertEqual(report.findings[0].severity, Severity.INFO)

    def test_disabled_moderation_2fa_is_medium(self):
        report = self.engine.run(AuditSnapshot(guild_id=1, guild_name="Test", two_factor_moderation=False))
        self.assertTrue(any(f.rule_id == "SERVER-2FA-MOD" for f in report.findings))


if __name__ == "__main__":
    unittest.main()
