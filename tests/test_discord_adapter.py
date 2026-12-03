import unittest
from unittest.mock import MagicMock

import discord

from serverscope.discord_adapter import build_snapshot


class DiscordAdapterTests(unittest.TestCase):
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
