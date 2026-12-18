from datetime import datetime, timedelta

import pandas as pd

from logwatch.evaluation import false_alarm_episodes, incident_metrics, window_metrics
from logwatch.root_cause import IncidentTracker, group_incidents

T0 = pd.Timestamp("2026-03-01 10:00")


def results(flags: dict[str, list[int]]) -> pd.DataFrame:
    rows = []
    for service, values in flags.items():
        for minute, flag in enumerate(values):
            rows.append({
                "timestamp": T0 + pd.Timedelta(minutes=minute),
                "service": service,
                "anomaly": bool(flag),
                "model_ratio": float(flag) * 2,
                "top_feature": "error_rate",
                "top_z": 5.0,
                "severity": "HIGH" if flag else "",
            })
    return pd.DataFrame(rows)


def test_earliest_anomalous_service_is_root_cause():
    r = results({
        "DatabaseClient": [0, 1, 1, 1, 0, 0],
        "OrderService": [0, 0, 1, 1, 1, 0],
        "GatewayController": [0, 0, 0, 1, 1, 0],
    })
    [incident] = group_incidents(r)
    assert incident["root_service"] == "DatabaseClient"
    assert incident["services"] == ["DatabaseClient", "OrderService", "GatewayController"]


def test_gap_splits_incidents():
    r = results({"A": [1, 0, 0, 0, 0, 1]})
    assert len(group_incidents(r, gap_minutes=3)) == 2


def test_streaming_tracker_keeps_first_onset():
    tracker = IncidentTracker(gap_minutes=3)
    tracker.update(T0, ["DB"])
    state = tracker.update(T0 + pd.Timedelta(minutes=1), ["API", "DB"])
    assert state["root_service"] == "DB"
    state = tracker.update(T0 + pd.Timedelta(minutes=10), ["API"])
    assert state["root_service"] == "API" and state["incident"] == "LIVE-002"


def test_window_metrics():
    m = window_metrics(pd.Series([True, True, False, False]), pd.Series([True, False, True, False]))
    assert (m["precision"], m["recall"], m["f1"]) == (0.5, 0.5, 0.5)


def test_incident_recall_delay_and_false_alarms():
    r = results({"A": [0, 0, 1, 1, 0, 0, 0, 0, 1, 1]})
    incidents = [{
        "id": "INC-1", "type": "error_burst", "root_service": "A",
        "start": datetime(2026, 3, 1, 10, 1), "end": datetime(2026, 3, 1, 10, 4),
        "affected": [{"service": "A", "start": datetime(2026, 3, 1, 10, 1), "end": datetime(2026, 3, 1, 10, 4)}],
    }]
    m = incident_metrics(r, incidents, "anomaly")
    assert m["incident_recall"] == 1.0 and m["mean_delay_min"] == 1.0
    assert false_alarm_episodes(r, incidents, "anomaly") == 1  # the run at minutes 8-9
