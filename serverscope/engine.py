from __future__ import annotations

from collections import Counter

from .models import AuditFinding, AuditReport, AuditSnapshot, ChannelSnapshot, OverwriteSnapshot, RoleSnapshot, Severity
from .scoring import calculate_score

SCORING_VERSION = "1.4"
CHANNEL_HIGH_RISK_BY_KIND = {
    # These channel-scoped permissions are available across text, voice, and stage channels.
    "base": frozenset({
        "manage_channels", "manage_roles", "manage_webhooks",
        "manage_messages", "mention_everyone",
    }),
    "text": frozenset({"manage_threads", "pin_messages"}),
    "voice": frozenset({"mute_members", "deafen_members", "move_members"}),
    # Discord documents DEAFEN_MEMBERS for voice channels, not stage channels.
    "stage_voice": frozenset({"mute_members", "move_members"}),
}


def _channel_overwrite_permissions(channel_kind: str) -> frozenset[str]:
    """Return only permissions Discord applies to this channel type's overwrites."""
    kind = channel_kind.casefold()
    permissions = set(CHANNEL_HIGH_RISK_BY_KIND["base"])
    if kind in {"text", "news", "forum", "media", "category"}:
        permissions.update(CHANNEL_HIGH_RISK_BY_KIND["text"])
    if kind in {"voice", "category"}:
        permissions.update(CHANNEL_HIGH_RISK_BY_KIND["voice"])
    if kind in {"stage_voice", "category"}:
        permissions.update(CHANNEL_HIGH_RISK_BY_KIND["stage_voice"])
    return frozenset(permissions)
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


PERMISSION_LABELS = {
    "administrator": "관리자",
    "manage_guild": "서버 관리",
    "manage_roles": "역할 관리",
    "manage_channels": "채널 관리",
    "ban_members": "멤버 차단",
    "kick_members": "멤버 추방",
    "moderate_members": "멤버 타임아웃",
    "manage_webhooks": "웹후크 관리",
    "manage_messages": "메시지 관리",
    "view_audit_log": "감사 로그 보기",
    "mention_everyone": "@everyone 및 @here 멘션",
    "manage_threads": "스레드 관리",
    "pin_messages": "메시지 고정",
    "mute_members": "멤버 음소거",
    "deafen_members": "멤버 헤드셋 해제",
    "move_members": "음성 채널 멤버 이동",
}


def _permission_labels(permissions: list[str]) -> list[str]:
    return [PERMISSION_LABELS.get(name, name) for name in permissions]


class AuditEngine:
    """Deterministic, read-only audit logic over normalized Discord snapshots."""

    def run(self, snapshot: AuditSnapshot) -> AuditReport:
        findings: list[AuditFinding] = []
        role_by_id = {role.id: role for role in snapshot.roles}
        scanned_channels = sorted(
            (channel for channel in snapshot.channels if channel.visible_to_bot),
            key=lambda channel: channel.id,
        )
        skipped_channels = snapshot.skipped_channels + len(snapshot.channels) - len(scanned_channels)
        total_channels = len(scanned_channels) + skipped_channels
        channel_coverage_percent = (
            round(len(scanned_channels) * 100 / total_channels)
            if total_channels else None
        )

        self._check_privileged_roles(snapshot.roles, findings)
        self._check_channel_overwrites(scanned_channels, role_by_id, findings)
        self._check_structure(scanned_channels, findings)
        self._check_server_settings(snapshot, findings)

        if not snapshot.collection_complete:
            findings.append(AuditFinding(
                "SCAN-PARTIAL", "검사 범위가 완전하지 않음",
                "봇이 일부 서버 항목을 확인하지 못했습니다.",
                "아래 검사 제한 사항을 확인하세요. 이 결과를 서버 전체 검사 결과로 해석하면 안 됩니다.",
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
            channel_coverage_percent=channel_coverage_percent,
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
            label = "@everyone 역할" if role.is_everyone else "역할"
            findings.append(AuditFinding(
                "ROLE-ELEVATED-PERMISSIONS", "높은 권한이 부여된 역할",
                f"{label} '{role.name}'에 높은 권한이 부여되어 있습니다: {', '.join(_permission_labels(elevated))}.",
                "이 역할에 각 권한이 꼭 필요한지 확인하세요. 필요한 권한만 부여하고 신뢰할 수 있는 운영진으로 할당 대상을 제한하는 것이 좋습니다.",
                severity, "role", role.id, role.name,
                {"permissions": elevated, "managed_role": role.managed, "is_everyone": role.is_everyone},
            ))

    def _check_channel_overwrites(
        self, channels: list[ChannelSnapshot], roles: dict[int, RoleSnapshot], findings: list[AuditFinding]
    ) -> None:
        for channel in channels:
            for overwrite in sorted(channel.overwrites, key=lambda item: (item.target_type, item.target_id)):
                if overwrite.target_type == "member":
                    self._check_member_channel_overwrite(channel, overwrite, findings)
                    continue
                if overwrite.target_type != "role":
                    continue
                role = roles.get(overwrite.target_id)
                if role is None:
                    continue

                allowed = overwrite.allow
                denied = overwrite.deny
                if role.is_everyone and "view_channel" in allowed:
                    findings.append(AuditFinding(
                        "CHANNEL-EVERYONE-VIEW", "@everyone이 볼 수 있는 채널",
                        f"채널 '{channel.name}'에서 @everyone 역할에 채널 보기 권한을 명시적으로 허용하고 있습니다.",
                        "이 채널을 공개할 의도인지 확인하세요. 공지 또는 커뮤니티 채널이라면 공개 설정이 적절할 수 있습니다.",
                        Severity.LOW, "channel", channel.id, channel.name,
                        {"allowed_permissions": ["view_channel"], "target_role": role.name},
                    ))

                channel_permissions = _channel_overwrite_permissions(channel.kind)
                elevated = sorted(allowed & channel_permissions)
                if elevated:
                    findings.append(AuditFinding(
                        "CHANNEL-ELEVATED-OVERWRITE", "채널에 높은 권한이 부여됨",
                        f"채널 '{channel.name}'에서 역할 '{role.name}'에 높은 권한을 부여하고 있습니다: {', '.join(_permission_labels(elevated))}.",
                        "이 역할에 채널 단위의 해당 권한이 필요한지 확인하고, 의도한 운영진에게만 접근 권한이 부여되는지 점검하세요.",
                        Severity.HIGH, "channel", channel.id, channel.name,
                        {"permissions": elevated, "target_role": role.name,
                         "denied_permissions": sorted(denied & channel_permissions)},
                    ))

    def _check_member_channel_overwrite(
        self, channel: ChannelSnapshot, overwrite: OverwriteSnapshot, findings: list[AuditFinding]
    ) -> None:
        # Only flags that Discord documents as applicable to channel overwrites
        # are considered. Administrator and guild-wide permissions are excluded.
        channel_permissions = _channel_overwrite_permissions(channel.kind)
        elevated = sorted(overwrite.allow & channel_permissions)
        if not elevated:
            return

        member_name = overwrite.target_name or f"ID {overwrite.target_id}"
        findings.append(AuditFinding(
            "CHANNEL-MEMBER-ELEVATED-OVERWRITE",
            "특정 멤버에게 개별 채널 권한이 부여됨",
            f"채널 '{channel.name}'에서 멤버 '{member_name}'에게 높은 권한을 개별적으로 허용하고 있습니다: {', '.join(_permission_labels(elevated))}.",
            "해당 멤버에게만 별도로 부여한 권한인지 확인하세요. 임시 권한이라면 사용 기간을 정하고, 필요하지 않은 권한은 제거하는 것이 좋습니다.",
            Severity.HIGH, "member", overwrite.target_id, member_name,
            {
                "permissions": elevated,
                "target_member_id": overwrite.target_id,
                "target_member_name": overwrite.target_name,
            },
        ))

    def _check_structure(self, channels: list[ChannelSnapshot], findings: list[AuditFinding]) -> None:
        groups: dict[str, list[ChannelSnapshot]] = {}
        for channel in channels:
            groups.setdefault(channel.name.casefold(), []).append(channel)
        for name, group in sorted(groups.items()):
            if len(group) > 1:
                findings.append(AuditFinding(
                    "STRUCTURE-DUPLICATE-CHANNEL-NAME", "중복된 채널 이름",
                    f"확인 가능한 채널 {len(group)}개의 이름이 '{name}'(으)로 중복됩니다.",
                    "서버 구성원이 채널을 쉽게 구분할 수 있도록 이름을 더 명확하게 지정하세요.",
                    Severity.INFO, "channel_group", None, name,
                    {"channel_ids": sorted(channel.id for channel in group)},
                ))

    def _check_server_settings(self, snapshot: AuditSnapshot, findings: list[AuditFinding]) -> None:
        if snapshot.verification_level == 0:
            findings.append(AuditFinding(
                "SERVER-VERIFICATION-NONE", "멤버 인증 수준이 비활성화됨",
                "현재 서버는 별도의 인증 수준을 요구하지 않고 멤버의 참여를 허용합니다.",
                "커뮤니티 규모와 운영 위험에 맞는 인증 수준을 설정하는 것을 권장합니다.",
                Severity.LOW, "server", snapshot.guild_id, snapshot.guild_name,
                {"verification_level": snapshot.verification_level},
            ))
        if snapshot.explicit_content_filter == 0:
            findings.append(AuditFinding(
                "SERVER-CONTENT-FILTER-OFF", "미디어 콘텐츠 필터가 비활성화됨",
                "서버의 노골적인 미디어 콘텐츠 필터가 비활성화되어 있습니다.",
                "서버의 미디어 관리 설정을 확인하고 적절한 필터링 수준을 선택하세요.",
                Severity.LOW, "server", snapshot.guild_id, snapshot.guild_name,
                {"explicit_content_filter": snapshot.explicit_content_filter},
            ))
        if snapshot.two_factor_moderation is False:
            findings.append(AuditFinding(
                "SERVER-2FA-MOD", "관리 작업의 2단계 인증 요구가 비활성화됨",
                "서버에서 관리 작업을 수행할 때 2단계 인증을 요구하지 않습니다.",
                "서버의 관리 보안 설정을 확인하고 필요한 경우 2단계 인증 요구를 활성화하세요.",
                Severity.MEDIUM, "server", snapshot.guild_id, snapshot.guild_name,
            ))
