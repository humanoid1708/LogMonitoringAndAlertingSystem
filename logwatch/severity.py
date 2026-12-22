"""Severity levels shared by rule and model alerts."""

from __future__ import annotations

SEVERITY_ORDER = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}


def classify_severity(ratio: float) -> str:
    """Map score / threshold to a severity. ratio >= 1 means the threshold was crossed."""
    if ratio >= 3.0:
        return "CRITICAL"
    if ratio >= 1.5:
        return "HIGH"
    if ratio >= 1.0:
        return "MEDIUM"
    return "LOW"


def max_severity(*levels: str) -> str:
    levels = [lvl for lvl in levels if lvl]
    return max(levels, key=lambda lvl: SEVERITY_ORDER.get(lvl, -1)) if levels else "LOW"


def severity_rank(level: str) -> int:
    return SEVERITY_ORDER.get(level, -1)
