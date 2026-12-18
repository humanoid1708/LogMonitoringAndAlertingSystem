"""Group anomalous rows into incidents and rank the probable root cause.

Heuristic: in a cascading failure the service that breaks first is usually the
cause and the others are its callers reacting to it. So within an incident the
root-cause candidate is the service with the earliest anomalous minute; ties are
broken by the highest anomaly score. The deviation that stands out most at that
moment (largest |z|) is reported as the symptom.

This is correlation by time, not proven causality. A service dependency graph
would make it stronger (prefer the most downstream anomalous dependency).
"""

from __future__ import annotations

import pandas as pd

from .pipeline import describe_deviation
from .severity import max_severity


def group_incidents(results: pd.DataFrame, flag_col: str = "anomaly", gap_minutes: int = 3) -> list[dict]:
    flagged = results[results[flag_col]].sort_values("timestamp")
    if flagged.empty:
        return []

    gap = pd.Timedelta(minutes=gap_minutes)
    incident_no = (flagged["timestamp"].diff() > gap).cumsum()
    incidents = []
    for no, rows in flagged.groupby(incident_no):
        incidents.append(_summarise(rows, len(incidents) + 1))
    return incidents


def _summarise(rows: pd.DataFrame, number: int) -> dict:
    score_col = "model_ratio" if "model_ratio" in rows else None
    onsets = []
    for service, g in rows.groupby("service"):
        first = g.sort_values("timestamp").iloc[0]
        peak = float(g[score_col].max()) if score_col else 0.0
        onsets.append((first["timestamp"], -peak, service, first, peak))
    onsets.sort(key=lambda item: (item[0], item[1]))
    _, _, root, root_row, _ = onsets[0]

    rules = sorted({c[5:] for c in rows.columns if c.startswith("rule_") and c != "rule_flag" and rows[c].any()})
    detectors = sorted({d for d in ("zscore", "iforest", "lstm") if f"{d}_flag" in rows and rows[f"{d}_flag"].any()})
    severity = max_severity(*rows.get("severity", pd.Series(dtype=str)).tolist())

    return {
        "incident": f"P-{number:03d}",
        "start": rows["timestamp"].min(),
        "end": rows["timestamp"].max(),
        "duration_min": int((rows["timestamp"].max() - rows["timestamp"].min()).total_seconds() // 60) + 1,
        "root_service": root,
        "symptom": _symptom(root_row, rules),
        "services": [s for _, _, s, _, _ in onsets],
        "onsets": {s: t for t, _, s, _, _ in onsets},
        "rules": rules,
        "detectors": detectors,
        "severity": severity,
        "rows": int(len(rows)),
    }


def _symptom(row: pd.Series, rules: list[str]) -> str:
    """Largest deviation from baseline; if that is unremarkable, name the rules that fired instead."""
    if "top_feature" not in row:
        return ""
    if abs(row["top_z"]) < 3 and rules:
        return "rules fired: " + ", ".join(rules)
    return describe_deviation(row["top_feature"], row["top_z"])


class IncidentTracker:
    """Streaming version: keeps the currently open incident and its service onsets."""

    def __init__(self, gap_minutes: int = 3) -> None:
        self.gap = pd.Timedelta(minutes=gap_minutes)
        self.onsets: dict[str, pd.Timestamp] = {}
        self.last_flag: pd.Timestamp | None = None
        self.count = 0

    def update(self, minute: pd.Timestamp, flagged_services: list[str]) -> dict | None:
        if not flagged_services:
            return None
        if self.last_flag is None or minute - self.last_flag > self.gap:
            self.onsets = {}
            self.count += 1
        for service in flagged_services:
            self.onsets.setdefault(service, minute)
        self.last_flag = minute
        root = min(self.onsets, key=lambda s: self.onsets[s])
        return {"incident": f"LIVE-{self.count:03d}", "root_service": root, "services": sorted(self.onsets, key=self.onsets.get)}
