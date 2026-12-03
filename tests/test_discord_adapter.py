import unittest
from unittest.mock import MagicMock

import discord

from serverscope.discord_adapter import build_snapshot


class DiscordAdapterTests(unittest.TestCase):
    def test_build_snapshot_counts_inaccessible_channels(self):
        visible = MagicMock(spec=discord.TextChannel)
        visible.id = 20
        visible.name = "general"
        visible.type = discord.ChannelType.text
        visible.category_id = None
        visible.nsfw = False
        visible.permissions_for.return_value = discord.Permissions(view_channel=True)
        visible.overwrites = {}

        hidden = MagicMock(spec=discord.TextChannel)
        hidden.id = 21
        hidden.name = "private"
        hidden.type = discord.ChannelType.text
        hidden.permissions_for.return_value = discord.Permissions(view_channel=False)

        guild = MagicMock(spec=discord.Guild)
        guild.id = 100
        guild.name = "Example"
        guild.roles = []
        guild.channels = [visible, hidden]
        guild.member_count = 5
        guild.verification_level = discord.VerificationLevel.low
        guild.explicit_content_filter = discord.ContentFilter.no_role
        guild.mfa_level = 0

        bot_member = MagicMock(spec=discord.Member)
        snapshot = build_snapshot(guild, bot_member)

        self.assertEqual(len(snapshot.channels), 1)
        self.assertEqual(snapshot.skipped_channels, 1)
        self.assertFalse(snapshot.collection_complete)
        self.assertEqual(len(snapshot.collection_notes), 1)

    def test_build_snapshot_collects_member_specific_overwrite(self):
        member = MagicMock(spec=discord.Member)
        member.id = 300
        member.display_name = "Nova"
        member.name = "nova"

        channel = MagicMock(spec=discord.TextChannel)
        channel.id = 20
        channel.name = "staff-room"
        channel.type = discord.ChannelType.text
        channel.category_id = None
        channel.nsfw = False
        channel.permissions_for.return_value = discord.Permissions(view_channel=True)
        channel.overwrites = {
            member: discord.PermissionOverwrite(
                manage_messages=True,
                manage_webhooks=False,
            )
        }

        guild = MagicMock(spec=discord.Guild)
        guild.id = 100
        guild.name = "Example"
        guild.roles = []
        guild.channels = [channel]
        guild.member_count = 5
        guild.verification_level = discord.VerificationLevel.low
        guild.explicit_content_filter = discord.ContentFilter.no_role
        guild.mfa_level = 0

        bot_member = MagicMock(spec=discord.Member)
        snapshot = build_snapshot(guild, bot_member)

        overwrite = snapshot.channels[0].overwrites[0]
        self.assertEqual(overwrite.target_id, 300)
        self.assertEqual(overwrite.target_type, "member")
        self.assertEqual(overwrite.target_name, "Nova")
        self.assertEqual(overwrite.allow, frozenset({"manage_messages"}))
        self.assertEqual(overwrite.deny, frozenset({"manage_webhooks"}))

    def test_build_snapshot_collects_member_overwrite_when_member_is_not_cached(self):
        uncached_member = discord.Object(id=301)
        uncached_member.type = "member"

        channel = MagicMock(spec=discord.TextChannel)
        channel.id = 20
        channel.name = "staff-room"
        channel.type = discord.ChannelType.text
        channel.category_id = None
        channel.nsfw = False
        channel.permissions_for.return_value = discord.Permissions(view_channel=True)
        channel.overwrites = {
            uncached_member: discord.PermissionOverwrite(manage_messages=True)
        }

        guild = MagicMock(spec=discord.Guild)
        guild.id = 100
        guild.name = "Example"
        guild.roles = []
        guild.channels = [channel]
        guild.member_count = 5
        guild.verification_level = discord.VerificationLevel.low
        guild.explicit_content_filter = discord.ContentFilter.no_role
        guild.mfa_level = 0

        snapshot = build_snapshot(guild, MagicMock(spec=discord.Member))
        overwrite = snapshot.channels[0].overwrites[0]

        self.assertEqual(overwrite.target_id, 301)
        self.assertEqual(overwrite.target_type, "member")
        self.assertIsNone(overwrite.target_name)
        self.assertEqual(overwrite.allow, frozenset({"manage_messages"}))

    def test_build_snapshot_collects_roles_and_visible_channels(self):
        everyone = MagicMock(spec=discord.Role)
        everyone.id = 1
        everyone.name = "@everyone"
        everyone.position = 0
        everyone.permissions = discord.Permissions.none()
        everyone.managed = False
        everyone.is_default.return_value = True

        channel = MagicMock(spec=discord.TextChannel)
        channel.id = 20
        channel.name = "general"
        channel.type = discord.ChannelType.text
        channel.category_id = None
        channel.nsfw = False
        channel.permissions_for.return_value = discord.Permissions(view_channel=True)
        channel.overwrites = {}

        guild = MagicMock(spec=discord.Guild)
        guild.id = 100
        guild.name = "Example"
        guild.roles = [everyone]
        guild.channels = [channel]
        guild.member_count = 5
        guild.verification_level = discord.VerificationLevel.low
        guild.explicit_content_filter = discord.ContentFilter.no_role
        guild.mfa_level = 0

        bot_member = MagicMock(spec=discord.Member)
        snapshot = build_snapshot(guild, bot_member)

        self.assertEqual(snapshot.guild_id, 100)
        self.assertEqual(len(snapshot.roles), 1)
        self.assertEqual(len(snapshot.channels), 1)
        self.assertTrue(snapshot.collection_complete)
        self.assertEqual(snapshot.verification_level, 1)
        self.assertEqual(snapshot.explicit_content_filter, 1)
        self.assertFalse(snapshot.two_factor_moderation)


if __name__ == "__main__":
    unittest.main()
