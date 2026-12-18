"""Real-time monitoring.

Sources yield raw log lines as they are written:
    follow_file()   tail -f on a log file (handles partial lines, truncation, rotation)
    kafka_lines()   consume a Kafka topic whose messages are log lines

StreamingMonitor turns lines into alerts:
  * records are bucketed by their own timestamp (event time), not arrival time;
  * a minute is "closed" once the watermark (newest timestamp seen minus an
    allowed lateness) passes its end. Records arriving after their minute closed
    are counted as late and dropped;
  * when a minute closes, every known service gets a feature row for it, even
    with zero logs (so silence is visible), and detect() runs on a rolling
    history window - the exact function used in batch evaluation.
"""

from __future__ import annotations

import logging
import os
import time
from collections import defaultdict
from datetime import timedelta
from pathlib import Path
from typing import Callable, Iterator

import pandas as pd

from .alerting import Alert, AlertManager
from .config import RuleConfig
from .features import build_features
from .ingestion import LineParser
from .models import DETECTORS, ModelBundle
from .pipeline import DEFAULT_STRATEGY, describe_deviation, detect
from .root_cause import IncidentTracker
from .rules import rule_alert_details
from .severity import classify_severity

log = logging.getLogger("logwatch.streaming")


# ---------------------------------------------------------------- sources --
def follow_file(
    path: str | Path,
    from_start: bool = False,
    poll_interval: float = 0.5,
    should_stop: Callable[[], bool] = lambda: False,
) -> Iterator[str]:
    path = Path(path)
    while not path.exists():
        if should_stop():
            return
        time.sleep(poll_interval)

    handle = path.open("r", encoding="utf-8", errors="replace")
    inode = os.stat(path).st_ino
    if not from_start:
        handle.seek(0, os.SEEK_END)
    buffer = ""
    try:
        while not should_stop():
            chunk = handle.readline()
            if chunk:
                buffer += chunk
                if buffer.endswith("\n"):  # only emit complete lines
                    yield buffer
                    buffer = ""
                continue
            time.sleep(poll_interval)
            try:
                stat = os.stat(path)
            except FileNotFoundError:
                continue  # mid-rotation; wait for the new file
            if stat.st_ino != inode or stat.st_size < handle.tell():
                handle.close()  # rotated or truncated: start again from the top
                handle = path.open("r", encoding="utf-8", errors="replace")
                inode = stat.st_ino
                buffer = ""
    finally:
        handle.close()


def kafka_lines(topic: str, bootstrap_servers: str, group_id: str = "logwatch-monitor", from_beginning: bool = False) -> Iterator[str]:
    from kafka import KafkaConsumer  # optional dependency, imported lazily

    consumer = KafkaConsumer(
        topic,
        bootstrap_servers=bootstrap_servers.split(","),
        group_id=group_id,
        auto_offset_reset="earliest" if from_beginning else "latest",
        enable_auto_commit=True,
        value_deserializer=lambda v: v.decode("utf-8", errors="replace"),
    )
    try:
        for message in consumer:
            for line in message.value.splitlines():
                yield line
    finally:
        consumer.close()


# ------------------------------------------------------------ alert rules --
def resolve_strategy(strategy: str | None, bundle: ModelBundle) -> str:
    return strategy or bundle.strategy or DEFAULT_STRATEGY


def detectors_in(strategy: str) -> list[str]:
    if strategy == "vote2":
        return ["iforest", "lstm"]
    return [d for d in DETECTORS if d in strategy]


def alerts_for_row(row: pd.Series, strategy: str, rule_config: RuleConfig | None, root: dict | None) -> list[Alert]:
    if not row["anomaly"]:
        return []
    timestamp = pd.Timestamp(row["timestamp"]).to_pydatetime()
    details = {
        "root_cause": root["root_service"] if root else row["service"],
        "incident": root["incident"] if root else None,
        "symptom": describe_deviation(row["top_feature"], row["top_z"]),
    }
    alerts = []
    for a in rule_alert_details(row, rule_config):
        alerts.append(Alert(a["alert_name"], row["service"], a["severity"], a["reason"], timestamp, "rule", dict(details)))
    fired = [d for d in detectors_in(strategy) if row.get(f"{d}_flag")]
    if fired:
        ratio = max(float(row[f"{d}_ratio"]) for d in fired)
        names = {"lstm": "LSTM autoencoder", "iforest": "Isolation Forest", "zscore": "z-score"}
        reason = f"{' + '.join(names[d] for d in fired)} score {ratio:.1f}x threshold; {details['symptom']}"
        alerts.append(Alert("Anomalous Behaviour", row["service"], classify_severity(ratio), reason, timestamp, "model", dict(details)))
    return alerts


def alerts_from_results(results: pd.DataFrame, manager: AlertManager, strategy: str, rule_config: RuleConfig | None = None) -> AlertManager:
    """Replay batch detection results through an AlertManager, minute by minute."""
    tracker = IncidentTracker()
    for minute, rows in results.sort_values("timestamp").groupby("timestamp", sort=True):
        flagged = rows[rows["anomaly"]]
        root = tracker.update(minute, flagged["service"].tolist())
        for _, row in flagged.iterrows():
            for alert in alerts_for_row(row, strategy, rule_config, root):
                manager.submit(alert)
    return manager


# --------------------------------------------------------------- monitor --
class StreamingMonitor:
    def __init__(
        self,
        bundle: ModelBundle,
        manager: AlertManager,
        strategy: str | None = None,
        rule_config: RuleConfig | None = None,
        freq: str = "1min",
        allowed_lateness: timedelta = timedelta(seconds=10),
        history_minutes: int = 30,
    ) -> None:
        self.bundle = bundle
        self.manager = manager
        self.strategy = resolve_strategy(strategy, bundle)
        self.rule_config = rule_config or RuleConfig()
        self.freq = pd.Timedelta(freq)
        self.lateness = pd.Timedelta(allowed_lateness)
        needed = max(bundle.config.lstm_window, self.rule_config.error_window, self.rule_config.silence_minutes) + bundle.config.min_consecutive
        self.history_minutes = max(history_minutes, needed)

        self.parser = LineParser()
        self.pending: dict[pd.Timestamp, list[dict]] = defaultdict(list)
        self.history = pd.DataFrame()
        self.services: set[str] = set(bundle.services)
        self.tracker = IncidentTracker()
        self.watermark: pd.Timestamp | None = None
        self.next_minute: pd.Timestamp | None = None
        self.late_records = 0
        self.minutes_closed = 0
        self.last_results = pd.DataFrame()

    def process_line(self, line: str) -> list[Alert]:
        record = self.parser.feed(line)
        return self.process_record(record) if record else []

    def process_record(self, record: dict) -> list[Alert]:
        ts = pd.Timestamp(record["timestamp"])
        minute = ts.floor(self.freq)
        if self.next_minute is None:
            self.next_minute = minute
        if minute < self.next_minute:
            self.late_records += 1
            return []
        self.services.add(record["service"])
        self.pending[minute].append(record)
        self.watermark = ts - self.lateness if self.watermark is None else max(self.watermark, ts - self.lateness)
        return self._close_ready_minutes()

    def flush(self) -> list[Alert]:
        """Close every pending minute (end of input)."""
        if not self.pending:
            return []
        self.watermark = max(self.pending) + self.freq
        return self._close_ready_minutes()

    def _close_ready_minutes(self) -> list[Alert]:
        alerts: list[Alert] = []
        while self.next_minute is not None and self.watermark is not None and self.next_minute + self.freq <= self.watermark:
            alerts.extend(self._close_minute(self.next_minute))
            self.next_minute += self.freq
        return alerts

    def _close_minute(self, minute: pd.Timestamp) -> list[Alert]:
        records = self.pending.pop(minute, [])
        features = build_features(records, services=sorted(self.services), start=minute, end=minute)
        self.history = pd.concat([self.history, features], ignore_index=True) if not self.history.empty else features
        cutoff = minute - self.freq * (self.history_minutes - 1)
        self.history = self.history[self.history["timestamp"] >= cutoff].reset_index(drop=True)
        self.minutes_closed += 1

        results = detect(self.history, self.bundle, self.rule_config, self.strategy)
        current = results[results["timestamp"] == minute]
        self.last_results = current
        flagged = current[current["anomaly"]]
        root = self.tracker.update(minute, flagged["service"].tolist())

        sent = []
        for _, row in flagged.iterrows():
            for alert in alerts_for_row(row, self.strategy, self.rule_config, root):
                if self.manager.submit(alert):
                    sent.append(alert)
        return sent

    def stats(self) -> dict:
        return {
            "minutes_closed": self.minutes_closed,
            "records_parsed": self.parser.stats.parsed,
            "late_records_dropped": self.late_records,
            "alerts_sent": len(self.manager.sent),
            "alerts_suppressed": self.manager.suppressed,
            "services": sorted(self.services),
        }
