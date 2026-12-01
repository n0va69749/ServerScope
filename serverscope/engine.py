from collections import Counter
from .models import AuditFinding, AuditReport, AuditSnapshot, ChannelSnapshot, RoleSnapshot, Severity
from .scoring import calculate_score

HIGH_RISK_PERMISSIONS = {"administrator", "manage_guild", "manage_roles", "manage_channels", "ban_members", "kick_members", "manage_webhooks", "mention_everyone"}
BROAD_ACCESS_PERMISSIONS = {"view_channel", "send_messages", "connect"}


class AuditEngine:
    """Pure audit logic over normalized snapshots, independent of Discord API objects."""

    def run(self, snapshot: AuditSnapshot) -> AuditReport:
        findings: list[AuditFinding] = []
        role_by_id = {role.id: role for role in snapshot.roles}
        scanned_channels = [c for c in snapshot.channels if c.visible_to_bot]
        skipped_channels = len(snapshot.channels) - len(scanned_channels)
        self._check_privileged_roles(snapshot.roles, findings)
        self._check_channel_overwrites(scanned_channels, role_by_id, findings)
        self._check_structure(scanned_channels, findings)
        if snapshot.two_factor_moderation is False:
            findings.append(AuditFinding("SERVER-2FA-MOD", "Moderation 2FA requirement is disabled", "The server does not require two-factor authentication for moderation actions.", "Review the server's moderation security settings and enable the requirement where appropriate.", Severity.MEDIUM, "server", snapshot.guild_id, snapshot.guild_name))
        if not snapshot.collection_complete:
            findings.append(AuditFinding("SCAN-PARTIAL", "Audit coverage is incomplete", "Some server resources could not be inspected by this bot.", "Review the listed collection limitations. Do not interpret this report as a complete server audit.", Severity.INFO, "server", snapshot.guild_id, snapshot.guild_name, {"notes": list(snapshot.collection_notes)}))
        counts = Counter(f.severity.value for f in findings)
        score = calculate_score(tuple(findings)) if snapshot.collection_complete else None
        return AuditReport(snapshot.guild_id, snapshot.guild_name, score, tuple(findings), {s.value: counts.get(s.value, 0) for s in Severity}, len(snapshot.roles), len(scanned_channels), skipped_channels, snapshot.collection_complete, snapshot.collection_notes)

    def _check_privileged_roles(self, roles: tuple[RoleSnapshot, ...], findings: list[AuditFinding]) -> None:
        for role in roles:
            if role.managed:
                continue
            elevated = sorted(role.permissions & HIGH_RISK_PERMISSIONS)
            if not elevated:
                continue
            severity = Severity.CRITICAL if "administrator" in elevated else Severity.HIGH
            label = "@everyone role" if role.is_everyone else "role"
            findings.append(AuditFinding("ROLE-ELEVATED-PERMISSIONS", "Role has elevated permissions", f"The {label} '{role.name}' has elevated permissions: {', '.join(elevated)}.", "Confirm that this role genuinely needs each listed permission. Prefer narrower permissions and limit assignment to trusted staff.", severity, "role", role.id, role.name, {"permissions": elevated, "managed_role": role.managed}))

    def _check_channel_overwrites(self, channels: list[ChannelSnapshot], roles: dict[int, RoleSnapshot], findings: list[AuditFinding]) -> None:
        for channel in channels:
            for overwrite in channel.overwrites:
                if overwrite.target_type != "role":
                    continue
                role = roles.get(overwrite.target_id)
                if role is None:
                    continue
                allowed = sorted(overwrite.allow & BROAD_ACCESS_PERMISSIONS)
                if role.is_everyone and "view_channel" in allowed:
                    findings.append(AuditFinding("CHANNEL-EVERYONE-VIEW", "Channel is visible to @everyone", f"Channel '{channel.name}' explicitly grants @everyone view access.", "Check whether this channel is intended to be public. Public visibility can be appropriate for announcement or community channels.", Severity.LOW, "channel", channel.id, channel.name, {"allowed_permissions": allowed, "target_role": role.name}))

    def _check_structure(self, channels: list[ChannelSnapshot], findings: list[AuditFinding]) -> None:
        groups: dict[str, list[ChannelSnapshot]] = {}
        for channel in channels:
            groups.setdefault(channel.name.casefold(), []).append(channel)
        for name, group in groups.items():
            if len(group) > 1:
                findings.append(AuditFinding("STRUCTURE-DUPLICATE-CHANNEL-NAME", "Duplicate channel names", f"{len(group)} visible channels share the name '{name}'.", "Consider clearer names so members can distinguish channels.", Severity.INFO, "channel_group", None, name, {"channel_ids": [c.id for c in group]}))
