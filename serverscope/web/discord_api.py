from __future__ import annotations

from typing import Any

import discord
import httpx

from serverscope.models import AuditSnapshot, ChannelSnapshot, OverwriteSnapshot, RoleSnapshot

API_BASE = "https://discord.com/api/v10"
MANAGE_GUILD = 1 << 5
ADMINISTRATOR = 1 << 3


class DiscordAPIError(RuntimeError):
    pass


class DiscordBotClient:
    def __init__(self, token: str, timeout: float = 12.0):
        if not token:
            raise DiscordAPIError("DISCORD_BOT_TOKEN is not configured.")
        self.client = httpx.Client(
            base_url=API_BASE,
            headers={"Authorization": f"Bot {token}", "User-Agent": "ServerScope/0.2"},
            timeout=timeout,
        )

    def close(self) -> None:
        self.client.close()

    def get(self, path: str) -> Any:
        response = self.client.get(path)
        if response.status_code == 404:
            raise DiscordAPIError("봇이 서버에 없거나 서버를 찾을 수 없습니다.")
        if response.status_code == 403:
            raise DiscordAPIError("봇이 서버 설정을 읽을 권한이 없습니다.")
        if response.status_code == 429:
            raise DiscordAPIError("Discord API 요청이 제한되었습니다. 잠시 후 다시 시도해 주세요.")
        if response.is_error:
            raise DiscordAPIError(f"Discord API 오류 ({response.status_code})")
        return response.json()

    def bot_user(self) -> dict[str, Any]:
        return self.get("/users/@me")

    def bot_guild_member(self, guild_id: str, bot_id: str) -> dict[str, Any]:
        return self.get(f"/guilds/{guild_id}/members/{bot_id}")

    def is_in_guild(self, guild_id: str) -> bool:
        response = self.client.get(f"/guilds/{guild_id}")
        if response.status_code in (403, 404):
            return False
        if response.is_error:
            raise DiscordAPIError(f"Discord API 오류 ({response.status_code})")
        return True

    def build_snapshot(self, guild_id: str) -> AuditSnapshot:
        guild = self.get(f"/guilds/{guild_id}?with_counts=true")
        raw_roles = self.get(f"/guilds/{guild_id}/roles")
        raw_channels = self.get(f"/guilds/{guild_id}/channels")
        bot = self.bot_user()
        bot_member = self.bot_guild_member(guild_id, str(bot["id"]))

        everyone_id = str(guild_id)
        roles_by_id = {str(role["id"]): role for role in raw_roles}
        bot_role_ids = {str(role_id) for role_id in bot_member.get("roles", [])}
        bot_role_ids.add(everyone_id)

        roles = tuple(
            RoleSnapshot(
                id=int(role["id"]),
                name=role["name"],
                position=int(role.get("position", 0)),
                permissions=_permission_names(int(role.get("permissions", "0"))),
                managed=bool(role.get("managed", False)),
                is_everyone=str(role["id"]) == everyone_id,
            )
            for role in raw_roles
        )

        base = discord.Permissions.none()
        for role_id in bot_role_ids:
            role = roles_by_id.get(role_id)
            if role:
                base.value |= int(role.get("permissions", "0"))

        channels: list[ChannelSnapshot] = []
        inaccessible: list[str] = []
        for channel in raw_channels:
            overwrites = channel.get("permission_overwrites", [])
            parsed_overwrites: list[OverwriteSnapshot] = []
            for item in overwrites:
                target_type = "role" if int(item.get("type", 0)) == 0 else "member"
                allow = int(item.get("allow", "0"))
                deny = int(item.get("deny", "0"))
                parsed_overwrites.append(
                    OverwriteSnapshot(
                        target_id=int(item["id"]),
                        target_type=target_type,
                        allow=_permission_names(allow),
                        deny=_permission_names(deny),
                    )
                )

            can_view = base.administrator or _can_view_channel(
                base.value, overwrites, bot_role_ids, everyone_id, str(bot["id"])
            )
            if not can_view:
                inaccessible.append(f"#{channel.get('name', 'unknown')} ({channel['id']})")

            channels.append(
                ChannelSnapshot(
                    id=int(channel["id"]),
                    name=channel.get("name", "unknown"),
                    kind=str(channel.get("type", "unknown")),
                    category_id=int(channel["parent_id"]) if channel.get("parent_id") else None,
                    overwrites=tuple(parsed_overwrites),
                    visible_to_bot=can_view,
                    is_nsfw=bool(channel.get("nsfw", False)),
                )
            )

        verification = _optional_int(guild.get("verification_level"))
        content_filter = _optional_int(guild.get("explicit_content_filter"))
        mfa_level = _optional_int(guild.get("mfa_level"))
        return AuditSnapshot(
            guild_id=int(guild["id"]),
            guild_name=guild["name"],
            roles=roles,
            channels=tuple(channels),
            member_count=guild.get("approximate_member_count"),
            verification_level=verification,
            explicit_content_filter=content_filter,
            two_factor_moderation=None if mfa_level is None else mfa_level > 0,
            collection_complete=not inaccessible,
            collection_notes=tuple(f"봇이 볼 수 없는 채널: {name}" for name in inaccessible[:30]),
        )


def _optional_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _permission_names(value: int) -> frozenset[str]:
    permissions = discord.Permissions(value=value)
    return frozenset(name for name, enabled in permissions if enabled)


def _can_view_channel(
    base_value: int,
    overwrites: list[dict[str, Any]],
    bot_role_ids: set[str],
    everyone_id: str,
    bot_user_id: str,
) -> bool:
    permissions = discord.Permissions(value=base_value)

    # Discord applies the @everyone overwrite first.
    everyone = next(
        (item for item in overwrites
         if int(item.get("type", 0)) == 0 and str(item["id"]) == everyone_id),
        None,
    )
    if everyone:
        permissions.handle_overwrite(
            allow=int(everyone.get("allow", "0")),
            deny=int(everyone.get("deny", "0")),
        )

    # Role overwrites are merged: all denies, then all allows.
    role_allow = 0
    role_deny = 0
    for item in overwrites:
        if int(item.get("type", 0)) == 0 and str(item["id"]) in bot_role_ids and str(item["id"]) != everyone_id:
            role_allow |= int(item.get("allow", "0"))
            role_deny |= int(item.get("deny", "0"))
    permissions.handle_overwrite(allow=role_allow, deny=role_deny)

    # A member-specific overwrite takes precedence over role overwrites.
    member_overwrite = next(
        (item for item in overwrites
         if int(item.get("type", 0)) == 1 and str(item["id"]) == bot_user_id),
        None,
    )
    if member_overwrite:
        permissions.handle_overwrite(
            allow=int(member_overwrite.get("allow", "0")),
            deny=int(member_overwrite.get("deny", "0")),
        )
    return permissions.view_channel
