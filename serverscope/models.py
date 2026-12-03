from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Severity(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


@dataclass(frozen=True)
class RoleSnapshot:
    id: int
    name: str
    position: int
    permissions: frozenset[str] = frozenset()
    managed: bool = False
    is_everyone: bool = False


@dataclass(frozen=True)
class OverwriteSnapshot:
    target_id: int
    target_type: str
    allow: frozenset[str] = frozenset()
    deny: frozenset[str] = frozenset()
    target_name: Optional[str] = None


@dataclass(frozen=True)
class ChannelSnapshot:
    id: int
    name: str
    kind: str
    category_id: Optional[int] = None
    overwrites: tuple[OverwriteSnapshot, ...] = ()
    visible_to_bot: bool = True
    is_nsfw: bool = False


@dataclass(frozen=True)
class AuditSnapshot:
    guild_id: int
    guild_name: str
    roles: tuple[RoleSnapshot, ...] = ()
    channels: tuple[ChannelSnapshot, ...] = ()
    skipped_channels: int = 0
    member_count: Optional[int] = None
    verification_level: Optional[int] = None
    explicit_content_filter: Optional[int] = None
    two_factor_moderation: Optional[bool] = None
    collection_complete: bool = True
    collection_notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class AuditFinding:
    rule_id: str
    title: str
    description: str
    recommendation: str
    severity: Severity
    resource_type: str
    resource_id: Optional[int] = None
    resource_name: Optional[str] = None
    evidence: dict = field(default_factory=dict)


@dataclass(frozen=True)
class AuditReport:
    guild_id: int
    guild_name: str
    score: Optional[int]
    findings: tuple[AuditFinding, ...]
    counts: dict[str, int]
    scanned_roles: int
    scanned_channels: int
    skipped_channels: int
    channel_coverage_percent: Optional[int]
    collection_complete: bool
    collection_notes: tuple[str, ...]
    scoring_version: str = "1.0"
