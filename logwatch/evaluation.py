"""Measure detectors against injected, labelled incidents.

Three views, because each answers a different question:

  window level    every (minute, service) row is a sample: precision, recall, F1
  incident level  was each incident caught at all, and how many minutes late?
  false alarms    flagged episodes that overlap no incident, per day - what the
                  on-call engineer actually experiences as noise
"""

from __future__ import annotations

import pandas as pd

from .pipeline import STRATEGIES
from .root_cause import group_incidents
from .simulator import label_features

GRACE_MINUTES = 2  # flags just after an incident ends still count as "about" it


def window_metrics(y_true: pd.Series, y_pred: pd.Series) -> dict:
    tp = int((y_true & y_pred).sum())
    fp = int((~y_true & y_pred).sum())
    fn = int((y_true & ~y_pred).sum())
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"precision": precision, "recall": recall, "f1": f1, "tp": tp, "fp": fp, "fn": fn}


def _grace_mask(results: pd.DataFrame, incidents: list[dict]) -> pd.Series:
    """Rows inside any incident's affected window extended by GRACE_MINUTES."""
    mask = pd.Series(False, index=results.index)
    for inc in incidents:
        for a in inc["affected"]:
            mask |= (
                (results["service"] == a["service"])
                & (results["timestamp"] >= pd.Timestamp(a["start"]))
                & (results["timestamp"] < pd.Timestamp(a["end"]) + pd.Timedelta(minutes=GRACE_MINUTES))
            )
    return mask


def incident_metrics(results: pd.DataFrame, incidents: list[dict], flag_col: str) -> dict:
    per_incident = []
    for inc in incidents:
        mask = pd.Series(False, index=results.index)
        for a in inc["affected"]:
            mask |= (
                (results["service"] == a["service"])
                & (results["timestamp"] >= pd.Timestamp(a["start"]))
                & (results["timestamp"] < pd.Timestamp(a["end"]) + pd.Timedelta(minutes=GRACE_MINUTES))
            )
        hits = results.loc[mask & results[flag_col], "timestamp"]
        detected = not hits.empty
        delay = (hits.min() - pd.Timestamp(inc["start"])).total_seconds() / 60 if detected else None
        per_incident.append({"id": inc["id"], "type": inc["type"], "root": inc["root_service"], "detected": detected, "delay_min": delay})

    df = pd.DataFrame(per_incident)
    detected = df[df["detected"]]
    by_type = df.groupby("type")["detected"].mean().to_dict() if not df.empty else {}
    return {
        "incident_recall": float(df["detected"].mean()) if not df.empty else 0.0,
        "mean_delay_min": float(detected["delay_min"].mean()) if not detected.empty else None,
        "recall_by_type": {k: float(v) for k, v in by_type.items()},
        "per_incident": per_incident,
    }


def false_alarm_episodes(results: pd.DataFrame, incidents: list[dict], flag_col: str) -> int:
    """Contiguous flagged runs per service that overlap no (grace-extended) incident."""
    near_incident = _grace_mask(results, incidents)
    count = 0
    for _, g in results.sort_values("timestamp").groupby("service"):
        flags = g[flag_col].to_numpy()
        near = near_incident.loc[g.index].to_numpy()
        in_run, run_near = False, False
        for f, n in zip(flags, near):
            if f and not in_run:
                in_run, run_near = True, bool(n)
            elif f:
                run_near |= bool(n)
            elif in_run:
                count += 0 if run_near else 1
                in_run = False
        if in_run and not run_near:
            count += 1
    return count


def root_cause_accuracy(results: pd.DataFrame, incidents: list[dict], flag_col: str) -> dict:
    predicted = group_incidents(results, flag_col)
    checked, correct, cascade_checked, cascade_correct = 0, 0, 0, 0
    for inc in incidents:
        start = pd.Timestamp(inc["start"])
        end = pd.Timestamp(inc["end"]) + pd.Timedelta(minutes=GRACE_MINUTES)
        affected = {a["service"] for a in inc["affected"]}
        matches = [p for p in predicted if p["start"] <= end and p["end"] >= start and affected & set(p["services"])]
        if not matches:
            continue
        guess = matches[0]["root_service"]
        checked += 1
        correct += guess == inc["root_service"]
        if inc["type"] == "cascade":
            cascade_checked += 1
            cascade_correct += guess == inc["root_service"]
    return {
        "root_cause_accuracy": correct / checked if checked else None,
        "cascade_root_cause_accuracy": cascade_correct / cascade_checked if cascade_checked else None,
        "incidents_matched": checked,
        "predicted_incidents": len(predicted),
    }


def evaluate(results: pd.DataFrame, incidents: list[dict], strategies=None) -> dict:
    labelled = label_features(results, incidents)
    days = max(1e-9, (labelled["timestamp"].max() - labelled["timestamp"].min()).total_seconds() / 86400)
    report = {}
    for name in strategies or STRATEGIES:
        col = f"strategy_{name}"
        metrics = window_metrics(labelled["is_anomaly"], labelled[col])
        metrics.update(incident_metrics(labelled, incidents, col))
        metrics["false_alarms_per_day"] = false_alarm_episodes(labelled, incidents, col) / days
        metrics.update(root_cause_accuracy(labelled, incidents, col))
        report[name] = metrics
    return report


def summary_table(report: dict) -> pd.DataFrame:
    rows = []
    for name, m in report.items():
        rows.append({
            "strategy": name,
            "precision": round(m["precision"], 3),
            "recall": round(m["recall"], 3),
            "f1": round(m["f1"], 3),
            "incident_recall": round(m["incident_recall"], 3),
            "mean_delay_min": None if m["mean_delay_min"] is None else round(m["mean_delay_min"], 2),
            "false_alarms_per_day": round(m["false_alarms_per_day"], 1),
            "root_cause_acc": None if m["root_cause_accuracy"] is None else round(m["root_cause_accuracy"], 3),
        })
    return pd.DataFrame(rows)
