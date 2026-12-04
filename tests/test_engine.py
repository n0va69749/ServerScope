import unittest

from serverscope import AuditEngine, AuditSnapshot, ChannelSnapshot, OverwriteSnapshot, RoleSnapshot, Severity


class AuditEngineTests(unittest.TestCase):
    def setUp(self):
        self.engine = AuditEngine()

    def test_administrator_role_is_critical(self):
        snapshot = AuditSnapshot(guild_id=1, guild_name="Test", roles=(
            RoleSnapshot(10, "Staff", 2, frozenset({"administrator"})),
        ))
        report = self.engine.run(snapshot)
        self.assertEqual(report.findings[0].severity, Severity.CRITICAL)
        self.assertEqual(report.score, 75)
        self.assertEqual(report.scoring_version, "1.4")

    def test_finding_text_is_korean_and_permissions_are_translated(self):
        snapshot = AuditSnapshot(guild_id=1, guild_name="Test", roles=(
            RoleSnapshot(10, "Staff", 2, frozenset({"administrator", "manage_roles"})),
        ))
        finding = self.engine.run(snapshot).findings[0]
        self.assertEqual(finding.title, "높은 권한이 부여된 역할")
        self.assertIn("관리자", finding.description)
        self.assertIn("역할 관리", finding.description)

    def test_managed_role_is_skipped(self):
        snapshot = AuditSnapshot(guild_id=1, guild_name="Test", roles=(
            RoleSnapshot(10, "Integration", 2, frozenset({"administrator"}), managed=True),
        ))
        report = self.engine.run(snapshot)
        self.assertEqual(len(report.findings), 0)
        self.assertEqual(report.score, 100)

    def test_everyone_view_access_is_low_severity(self):
        everyone = RoleSnapshot(1, "@everyone", 0, is_everyone=True)
        channel = ChannelSnapshot(20, "general", "text", overwrites=(
            OverwriteSnapshot(1, "role", frozenset({"view_channel"})),
        ))
        report = self.engine.run(AuditSnapshot(
            guild_id=1, guild_name="Test", roles=(everyone,), channels=(channel,),
        ))
        self.assertTrue(any(
            item.rule_id == "CHANNEL-EVERYONE-VIEW" and item.severity == Severity.LOW
            for item in report.findings
        ))

    def test_invisible_channel_is_excluded_and_marks_partial(self):
        channel = ChannelSnapshot(20, "private", "text", visible_to_bot=False)
        snapshot = AuditSnapshot(
            guild_id=1, guild_name="Test", channels=(channel,),
            collection_complete=False, collection_notes=("private channel inaccessible",),
        )
        report = self.engine.run(snapshot)
        self.assertIsNone(report.score)
        self.assertEqual(report.scanned_channels, 0)
        self.assertEqual(report.skipped_channels, 1)
        self.assertEqual(report.channel_coverage_percent, 0)
        self.assertIn("SCAN-PARTIAL", {item.rule_id for item in report.findings})

    def test_partial_scan_keeps_confirmed_findings_and_reports_channel_coverage(self):
        everyone = RoleSnapshot(1, "@everyone", 0, is_everyone=True)
        visible = ChannelSnapshot(20, "general", "text", overwrites=(
            OverwriteSnapshot(1, "role", frozenset({"view_channel"})),
        ))
        snapshot = AuditSnapshot(
            guild_id=1, guild_name="Test", roles=(everyone,), channels=(visible,),
            skipped_channels=3, collection_complete=False,
            collection_notes=("3개 채널에 접근할 수 없습니다.",),
        )
        report = self.engine.run(snapshot)
        self.assertIsNone(report.score)
        self.assertEqual(report.channel_coverage_percent, 25)
        self.assertEqual(report.skipped_channels, 3)
        self.assertIn("CHANNEL-EVERYONE-VIEW", {item.rule_id for item in report.findings})
        self.assertIn("SCAN-PARTIAL", {item.rule_id for item in report.findings})

    def test_duplicate_names_are_informational(self):
        channels = (ChannelSnapshot(1, "chat", "text"), ChannelSnapshot(2, "CHAT", "text"))
        report = self.engine.run(AuditSnapshot(guild_id=1, guild_name="Test", channels=channels))
        finding = next(item for item in report.findings if item.rule_id == "STRUCTURE-DUPLICATE-CHANNEL-NAME")
        self.assertEqual(finding.severity, Severity.INFO)
        self.assertEqual(finding.evidence["channel_ids"], [1, 2])

    def test_disabled_moderation_2fa_is_medium(self):
        report = self.engine.run(AuditSnapshot(guild_id=1, guild_name="Test", two_factor_moderation=False))
        finding = next(item for item in report.findings if item.rule_id == "SERVER-2FA-MOD")
        self.assertEqual(finding.severity, Severity.MEDIUM)

    def test_disabled_verification_level_is_reported(self):
        report = self.engine.run(AuditSnapshot(guild_id=1, guild_name="Test", verification_level=0))
        self.assertIn("SERVER-VERIFICATION-NONE", {item.rule_id for item in report.findings})

    def test_disabled_explicit_content_filter_is_reported(self):
        report = self.engine.run(AuditSnapshot(guild_id=1, guild_name="Test", explicit_content_filter=0))
        self.assertIn("SERVER-CONTENT-FILTER-OFF", {item.rule_id for item in report.findings})

    def test_channel_level_elevated_permission_is_reported(self):
        staff = RoleSnapshot(2, "Staff", 2)
        channel = ChannelSnapshot(20, "staff-room", "text", overwrites=(
            OverwriteSnapshot(2, "role", frozenset({"manage_messages"})),
        ))
        report = self.engine.run(AuditSnapshot(
            guild_id=1, guild_name="Test", roles=(staff,), channels=(channel,),
        ))
        finding = next(item for item in report.findings if item.rule_id == "CHANNEL-ELEVATED-OVERWRITE")
        self.assertEqual(finding.severity, Severity.HIGH)
        self.assertEqual(finding.evidence["permissions"], ["manage_messages"])


    def test_guild_wide_permissions_in_role_channel_overwrite_are_not_reported(self):
        staff = RoleSnapshot(2, "Staff", 2)
        channel = ChannelSnapshot(20, "staff-room", "text", overwrites=(
            OverwriteSnapshot(
                2, "role",
                frozenset({
                    "administrator", "manage_guild", "ban_members",
                    "kick_members", "moderate_members", "view_audit_log",
                }),
            ),
        ))
        report = self.engine.run(AuditSnapshot(
            guild_id=1, guild_name="Test", roles=(staff,), channels=(channel,),
        ))
        self.assertNotIn(
            "CHANNEL-ELEVATED-OVERWRITE",
            {item.rule_id for item in report.findings},
        )

    def test_role_channel_overwrite_permissions_follow_text_channel_type(self):
        staff = RoleSnapshot(2, "Staff", 2)
        channel = ChannelSnapshot(20, "staff-room", "text", overwrites=(
            OverwriteSnapshot(
                2, "role",
                frozenset({
                    "manage_messages", "manage_threads", "pin_messages",
                    "mute_members", "deafen_members", "move_members",
                    "ban_members", "manage_guild",
                }),
            ),
        ))
        report = self.engine.run(AuditSnapshot(
            guild_id=1, guild_name="Test", roles=(staff,), channels=(channel,),
        ))
        finding = next(
            item for item in report.findings
            if item.rule_id == "CHANNEL-ELEVATED-OVERWRITE"
        )
        self.assertEqual(
            finding.evidence["permissions"],
            ["manage_messages", "manage_threads", "pin_messages"],
        )

    def test_stage_voice_overwrite_does_not_report_deafen_members(self):
        staff = RoleSnapshot(2, "Stage Staff", 2)
        channel = ChannelSnapshot(20, "stage", "stage_voice", overwrites=(
            OverwriteSnapshot(
                2, "role",
                frozenset({"mute_members", "deafen_members", "move_members"}),
            ),
        ))
        report = self.engine.run(AuditSnapshot(
            guild_id=1, guild_name="Test", roles=(staff,), channels=(channel,),
        ))
        finding = next(
            item for item in report.findings
            if item.rule_id == "CHANNEL-ELEVATED-OVERWRITE"
        )
        self.assertEqual(
            finding.evidence["permissions"],
            ["move_members", "mute_members"],
        )

    def test_voice_overwrite_can_report_deafen_members(self):
        staff = RoleSnapshot(2, "Voice Staff", 2)
        channel = ChannelSnapshot(20, "voice", "voice", overwrites=(
            OverwriteSnapshot(2, "role", frozenset({"deafen_members"})),
        ))
        report = self.engine.run(AuditSnapshot(
            guild_id=1, guild_name="Test", roles=(staff,), channels=(channel,),
        ))
        finding = next(
            item for item in report.findings
            if item.rule_id == "CHANNEL-ELEVATED-OVERWRITE"
        )
        self.assertEqual(finding.evidence["permissions"], ["deafen_members"])

    def test_denied_channel_permission_is_not_reported_as_granted(self):
        staff = RoleSnapshot(2, "Staff", 2)
        channel = ChannelSnapshot(20, "staff-room", "text", overwrites=(
            OverwriteSnapshot(2, "role", deny=frozenset({"manage_messages"})),
        ))
        report = self.engine.run(AuditSnapshot(
            guild_id=1, guild_name="Test", roles=(staff,), channels=(channel,),
        ))
        self.assertNotIn("CHANNEL-ELEVATED-OVERWRITE", {item.rule_id for item in report.findings})

    def test_member_specific_elevated_channel_permission_is_reported(self):
        channel = ChannelSnapshot(20, "staff-room", "text", overwrites=(
            OverwriteSnapshot(
                300, "member",
                allow=frozenset({"manage_messages", "mention_everyone"}),
                target_name="Nova",
            ),
        ))
        report = self.engine.run(AuditSnapshot(
            guild_id=1, guild_name="Test", channels=(channel,),
        ))
        finding = next(
            item for item in report.findings
            if item.rule_id == "CHANNEL-MEMBER-ELEVATED-OVERWRITE"
        )
        self.assertEqual(finding.severity, Severity.HIGH)
        self.assertEqual(finding.resource_type, "member")
        self.assertEqual(finding.resource_id, 300)
        self.assertEqual(finding.resource_name, "Nova")
        self.assertEqual(
            finding.evidence["permissions"],
            ["manage_messages", "mention_everyone"],
        )
        self.assertIn("Nova", finding.description)

    def test_denied_member_specific_channel_permission_is_not_reported(self):
        channel = ChannelSnapshot(20, "staff-room", "text", overwrites=(
            OverwriteSnapshot(
                300, "member",
                deny=frozenset({"manage_messages"}),
                target_name="Nova",
            ),
        ))
        report = self.engine.run(AuditSnapshot(
            guild_id=1, guild_name="Test", channels=(channel,),
        ))
        self.assertNotIn(
            "CHANNEL-MEMBER-ELEVATED-OVERWRITE",
            {item.rule_id for item in report.findings},
        )

    def test_guild_wide_permissions_are_not_treated_as_channel_member_overwrites(self):
        channel = ChannelSnapshot(20, "staff-room", "text", overwrites=(
            OverwriteSnapshot(
                300, "member",
                allow=frozenset({"administrator", "manage_guild", "ban_members"}),
                target_name="Nova",
            ),
        ))
        report = self.engine.run(AuditSnapshot(
            guild_id=1, guild_name="Test", channels=(channel,),
        ))
        self.assertNotIn(
            "CHANNEL-MEMBER-ELEVATED-OVERWRITE",
            {item.rule_id for item in report.findings},
        )

    def test_findings_have_deterministic_order(self):
        snapshot = AuditSnapshot(guild_id=1, guild_name="Test", roles=(
            RoleSnapshot(12, "Admin", 2, frozenset({"manage_roles"})),
            RoleSnapshot(10, "Owner", 3, frozenset({"administrator"})),
        ))
        report = self.engine.run(snapshot)
        self.assertEqual([item.severity for item in report.findings], [Severity.CRITICAL, Severity.HIGH])


if __name__ == "__main__":
    unittest.main()
