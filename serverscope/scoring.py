from .models import AuditFinding, Severity

# Configuration-health indicator only; not a security guarantee.
WEIGHTS = {Severity.CRITICAL: 25, Severity.HIGH: 15, Severity.MEDIUM: 7, Severity.LOW: 3, Severity.INFO: 0}


def calculate_score(findings: tuple[AuditFinding, ...]) -> int:
    penalty = sum(WEIGHTS[item.severity] for item in findings)
    return max(0, 100 - min(100, penalty))
