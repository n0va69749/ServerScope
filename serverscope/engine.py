from __future__ import annotations

from collections import Counter

from .models import AuditFinding, AuditReport, AuditSnapshot, ChannelSnapshot, RoleSnapshot, Severity
from .scoring import calculate_score

SCORING_VERSION = "1.1"
HIGH_RISK_PERMISSIONS = frozenset({
    "administrator", "manage_guild", "manage_roles", "manage_channels",
    "ban_members", "kick_members", "moderate_members", "manage_webhooks",
    "manage_messages", "view_audit_log", "mention_everyone",
})
_SEVERITY_ORDER = {
    Severity.CRITICAL: 0,
    Severity.HIGH: 1,
    Severity.MEDIUM: 2,
    Severity.LOW: 3,
    Severity.INFO: 4,
}


class AuditEngine:
    """Deterministic, read-only audit logic over normalized Discord snapshots."""

    def run(self, snapshot: AuditSnapshot) -> AuditReport:
        findings: list[AuditFinding] = []
        role_by_id = {role.id: role for role in snapshot.roles}
        scanned_channels = sorted(
            (channel for channel in snapshot.channels if channel.visible_to_bot),
            key=lambda channel: channel.id,
        )
        skipped_channels = len(snapshot.channels) - len(scanned_channels)

        self._check_privileged_roles(snapshot.roles, findings)
        self._check_channel_overwrites(scanned_channels, role_by_id, findings)
        self._check_structure(scanned_channels, findings)
        self._check_server_settings(snapshot, findings)

        if not snapshot.collection_complete:
            findings.append(AuditFinding(
                "SCAN-PARTIAL", "Audit coverage is incomplete",
                "Some server resources could not be inspected by this bot.",
                "Review the listed collection limitations. Do not interpret this report as a complete server audit.",
                Severity.INFO, "server", snapshot.guild_id, snapshot.guild_name,
                {"notes": list(snapshot.collection_notes)},
            ))

        findings.sort(key=lambda item: (
            _SEVERITY_ORDER[item.severity],
            item.rule_id,
            item.resource_id if item.resource_id is not None else -1,
            item.title.casefold(),
        ))
        counts = Counter(finding.severity.value for finding in findings)
        score = calculate_score(tuple(findings)) if snapshot.collection_complete else None

        return AuditReport(
            guild_id=snapshot.guild_id,
            guild_name=snapshot.guild_name,
            score=score,
            findings=tuple(findings),
            counts={severity.value: counts.get(severity.value, 0) for severity in Severity},
            scanned_roles=len(snapshot.roles),
            scanned_channels=len(scanned_channels),
            skipped_channels=skipped_channels,
            collection_complete=snapshot.collection_complete,
            collection_notes=snapshot.collection_notes,
            scoring_version=SCORING_VERSION,
        )

    def _check_privileged_roles(self, roles: tuple[RoleSnapshot, ...], findings: list[AuditFinding]) -> None:
        for role in sorted(roles, key=lambda item: item.id):
            if role.managed:
                continue
            elevated = sorted(role.permissions & HIGH_RISK_PERMISSIONS)
            if not elevated:
                continue
            severity = Severity.CRITICAL if "administrator" in elevated else Severity.HIGH
            label = "@everyone role" if role.is_everyone else "role"
            findings.append(AuditFinding(
                "ROLE-ELEVATED-PERMISSIONS", "Role has elevated permissions",
                f"The {label} '{role.name}' has elevated permissions: {', '.join(elevated)}.",
                "Confirm that this role genuinely needs each listed permission. Prefer narrower permissions and limit assignment to trusted staff.",
                severity, "role", role.id, role.name,
                {"permissions": elevated, "managed_role": role.managed, "is_everyone": role.is_everyone},
            ))

    def _check_channel_overwrites(
        self, channels: list[ChannelSnapshot], roles: dict[int, RoleSnapshot], findings: list[AuditFinding]
    ) -> None:
        for channel in channels:
            for overwrite in sorted(channel.overwrites, key=lambda item: (item.target_type, item.target_id)):
                if overwrite.target_type != "role":
                    continue
                role = roles.get(overwrite.target_id)
                if role is None:
                    continue

                allowed = overwrite.allow
                denied = overwrite.deny
                if role.is_everyone and "view_channel" in allowed:
                    findings.append(AuditFinding(
                        "CHANNEL-EVERYONE-VIEW", "Channel is visible to @everyone",
                        f"Channel '{channel.name}' explicitly grants @everyone view access.",
                        "Check whether this channel is intended to be public. Public visibility can be appropriate for announcement or community channels.",
                        Severity.LOW, "channel", channel.id, channel.name,
                        {"allowed_permissions": ["view_channel"], "target_role": role.name},
                    ))

                elevated = sorted(allowed & HIGH_RISK_PERMISSIONS)
                if elevated:
                    findings.append(AuditFinding(
                        "CHANNEL-ELEVATED-OVERWRITE", "Channel grants elevated permissions",
                        f"Channel '{channel.name}' grants elevated permissions to role '{role.name}': {', '.join(elevated)}.",
                        "Verify that this role needs these channel-level permissions and that the access is limited to the intended staff.",
                        Severity.HIGH, "channel", channel.id, channel.name,
                        {"permissions": elevated, "target_role": role.name,
                         "denied_permissions": sorted(denied & HIGH_RISK_PERMISSIONS)},
                    ))

    def _check_structure(self, channels: list[ChannelSnapshot], findings: list[AuditFinding]) -> None:
        groups: dict[str, list[ChannelSnapshot]] = {}
        for channel in channels:
            groups.setdefault(channel.name.casefold(), []).append(channel)
        for name, group in sorted(groups.items()):
            if len(group) > 1:
                findings.append(AuditFinding(
                    "STRUCTURE-DUPLICATE-CHANNEL-NAME", "Duplicate channel names",
                    f"{len(group)} visible channels share the name '{name}'.",
                    "Consider clearer names so members can distinguish channels.",
                    Severity.INFO, "channel_group", None, name,
                    {"channel_ids": sorted(channel.id for channel in group)},
                ))

    def _check_server_settings(self, snapshot: AuditSnapshot, findings: list[AuditFinding]) -> None:
        if snapshot.verification_level == 0:
            findings.append(AuditFinding(
                "SERVER-VERIFICATION-NONE", "Member verification level is disabled",
                "The server allows members to join without a verification-level requirement.",
                "Consider selecting a verification level appropriate for the community's size and risk.",
                Severity.LOW, "server", snapshot.guild_id, snapshot.guild_name,
                {"verification_level": snapshot.verification_level},
            ))
        if snapshot.explicit_content_filter == 0:
            findings.append(AuditFinding(
                "SERVER-CONTENT-FILTER-OFF", "Explicit media content filter is disabled",
                "The server's explicit media content filter is disabled.",
                "Review the server's media moderation settings and select a suitable filtering level.",
                Severity.LOW, "server", snapshot.guild_id, snapshot.guild_name,
                {"explicit_content_filter": snapshot.explicit_content_filter},
            ))
        if snapshot.two_factor_moderation is False:
            findings.append(AuditFinding(
                "SERVER-2FA-MOD", "Moderation 2FA requirement is disabled",
                "The server does not require two-factor authentication for moderation actions.",
                "Review the server's moderation security settings and enable the requirement where appropriate.",
                Severity.MEDIUM, "server", snapshot.guild_id, snapshot.guild_name,
            ))
