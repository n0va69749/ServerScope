from __future__ import annotations

import discord

from .models import (
    AuditSnapshot,
    ChannelSnapshot,
    OverwriteSnapshot,
    RoleSnapshot,
)


def _enum_int(value: object) -> int | None:
    """Read discord.py enum values across supported enum representations."""
    raw_value = getattr(value, "value", value)
    try:
        return int(raw_value)
    except (TypeError, ValueError):
        return None


def _permission_names(permissions: discord.Permissions) -> frozenset[str]:
    return frozenset(name for name, enabled in permissions if enabled)


def _overwrite_snapshot(
    target: object, overwrite: discord.PermissionOverwrite
) -> OverwriteSnapshot | None:
    if isinstance(target, discord.Role):
        target_type = "role"
    elif isinstance(target, discord.Member):
        target_type = "member"
    elif isinstance(target, discord.Object):
        # discord.py returns a type-aware Object when a role/member is not cached.
        object_type = getattr(target, "type", None)
        if object_type not in {"role", "member"}:
            return None
        target_type = object_type
    else:
        return None

    allowed: set[str] = set()
    denied: set[str] = set()
    for name, value in overwrite:
        if value is True:
            allowed.add(name)
        elif value is False:
            denied.add(name)

    target_name = None
    if target_type == "member":
        display_name = getattr(target, "display_name", None)
        username = getattr(target, "name", None)
        if isinstance(display_name, str) and display_name.strip():
            target_name = display_name.strip()
        elif isinstance(username, str) and username.strip():
            target_name = username.strip()

    return OverwriteSnapshot(
        target_id=target.id,
        target_type=target_type,
        allow=frozenset(allowed),
        deny=frozenset(denied),
        target_name=target_name,
    )


def build_snapshot(guild: discord.Guild, bot_member: discord.Member) -> AuditSnapshot:
    """Convert a discord.py guild into the audit engine's normalized snapshot.

    Only metadata and permission configuration are collected; message content is
    never read. Channels the bot cannot view are excluded and mark coverage partial.
    """
    roles = tuple(
        RoleSnapshot(
            id=role.id,
            name=role.name,
            position=role.position,
            permissions=_permission_names(role.permissions),
            managed=role.managed,
            is_everyone=role.is_default(),
        )
        for role in guild.roles
    )

    channels: list[ChannelSnapshot] = []
    inaccessible: list[str] = []

    for channel in guild.channels:
        try:
            can_view = channel.permissions_for(bot_member).view_channel
        except (AttributeError, TypeError):
            can_view = False

        if not can_view:
            inaccessible.append(f"Channel #{channel.name} ({channel.id}) is not visible to the bot.")
            continue

        overwrite_items: list[OverwriteSnapshot] = []
        for target, overwrite in channel.overwrites.items():
            item = _overwrite_snapshot(target, overwrite)
            if item is not None:
                overwrite_items.append(item)

        category_id = getattr(channel, "category_id", None)
        kind = getattr(channel.type, "name", str(channel.type))
        channels.append(
            ChannelSnapshot(
                id=channel.id,
                name=channel.name,
                kind=kind,
                category_id=category_id,
                overwrites=tuple(overwrite_items),
                visible_to_bot=True,
                is_nsfw=bool(getattr(channel, "nsfw", False)),
            )
        )

    mfa_level = _enum_int(getattr(guild, "mfa_level", None))
    two_factor_moderation = None if mfa_level is None else mfa_level > 0

    return AuditSnapshot(
        guild_id=guild.id,
        guild_name=guild.name,
        roles=roles,
        channels=tuple(channels),
        skipped_channels=len(inaccessible),
        member_count=guild.member_count,
        verification_level=_enum_int(guild.verification_level),
        explicit_content_filter=_enum_int(guild.explicit_content_filter),
        two_factor_moderation=two_factor_moderation,
        collection_complete=not inaccessible,
        collection_notes=tuple(inaccessible),
    )
