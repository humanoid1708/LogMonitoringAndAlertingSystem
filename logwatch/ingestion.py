"""Parse raw log lines (Spring Boot text format or JSON) into structured records.

A record is a plain dict:
    {"timestamp": datetime, "level": str, "service": str, "logger": str,
     "message": str, "response_time": float | None}

The same LineParser is used for batch files and for the streaming monitor, so a
line is parsed identically in both paths.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable, Iterator

import pandas as pd

# 2026-02-19 19:06:35.430  WARN 10000 --- [nio-8080-exec-17] c.n.p.service.X : message
SPRING_PATTERN = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?)\s+"
    r"(?P<level>TRACE|DEBUG|INFO|WARN|WARNING|ERROR|FATAL)\s+"
    r"(?:\d+\s+)?---\s+\[(?P<thread>[^\]]*)\]\s+"
    r"(?P<logger>[\w.$\-]+)\s*:\s"
    r"(?P<message>.*)$"
)

# duration=120ms, latency: 85 ms, took 40ms, response_time=12.5ms
LATENCY_PATTERN = re.compile(
    r"(?:duration|latency|took|response_time|elapsed)\s*[=:]?\s*(\d+(?:\.\d+)?)\s*ms",
    re.IGNORECASE,
)

LEVEL_ALIASES = {"WARNING": "WARN"}


def parse_timestamp(value) -> datetime:
    """Accept ISO strings (with or without 'Z'/offset), comma millis, or epoch seconds."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value)
    text = str(value).strip().replace(",", ".")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    ts = datetime.fromisoformat(text)
    # Mixed naive/aware timestamps cannot be compared; normalise to naive.
    return ts.replace(tzinfo=None) if ts.tzinfo else ts


def extract_latency(message: str) -> float | None:
    match = LATENCY_PATTERN.search(message)
    return float(match.group(1)) if match else None


def short_service(logger: str) -> str:
    """com.shop.service.PaymentService -> PaymentService"""
    return logger.rsplit(".", 1)[-1] if logger else "unknown"


def _make_record(timestamp, level, logger, message, response_time=None) -> dict:
    level = LEVEL_ALIASES.get(str(level).upper(), str(level).upper())
    if response_time is None:
        response_time = extract_latency(message)
    return {
        "timestamp": parse_timestamp(timestamp),
        "level": level,
        "service": short_service(logger),
        "logger": logger,
        "message": message,
        "response_time": float(response_time) if response_time is not None else None,
    }


def parse_json_record(obj: dict) -> dict | None:
    """Map a JSON log object onto a record. Returns None if required keys are missing."""
    try:
        logger = obj.get("service") or obj.get("service_name") or obj.get("logger") or obj.get("component") or "unknown"
        return _make_record(
            obj["timestamp"],
            obj.get("level", "INFO"),
            str(logger),
            str(obj.get("message", "")),
            obj.get("response_time"),
        )
    except (KeyError, ValueError, TypeError):
        return None


@dataclass
class ParseStats:
    parsed: int = 0
    continuation: int = 0
    skipped: int = 0
    skipped_examples: list = field(default_factory=list)


class LineParser:
    """Stateful line parser.

    Lines that do not start a new record (for example Java stack-trace lines) are
    appended to the previous record's message, so "Caused by: ...Timeout" still
    counts towards keyword detection. The previous record is mutated in place,
    which works for streaming too because records are only aggregated once their
    minute is closed.
    """

    def __init__(self) -> None:
        self.stats = ParseStats()
        self._last: dict | None = None

    def feed(self, line: str) -> dict | None:
        line = line.rstrip("\r\n")
        if not line.strip():
            return None

        stripped = line.lstrip()
        if stripped.startswith("{"):
            try:
                record = parse_json_record(json.loads(stripped))
            except json.JSONDecodeError:
                record = None
            if record is not None:
                return self._accept(record)

        match = SPRING_PATTERN.match(line)
        if match:
            try:
                record = _make_record(
                    match.group("timestamp"),
                    match.group("level"),
                    match.group("logger"),
                    match.group("message"),
                )
            except ValueError:
                record = None
            if record is not None:
                return self._accept(record)

        if self._last is not None:
            self._last["message"] += "\n" + line
            self.stats.continuation += 1
        else:
            self.stats.skipped += 1
            if len(self.stats.skipped_examples) < 5:
                self.stats.skipped_examples.append(line[:200])
        return None

    def _accept(self, record: dict) -> dict:
        self._last = record
        self.stats.parsed += 1
        return record


def iter_records(lines: Iterable[str], parser: LineParser | None = None) -> Iterator[dict]:
    parser = parser or LineParser()
    for line in lines:
        record = parser.feed(line)
        if record is not None:
            yield record


def read_logs(path: str | Path, parser: LineParser | None = None) -> list[dict]:
    """Read a .log/.txt (Spring format or JSON lines) or a .json array file."""
    path = Path(path)
    parser = parser or LineParser()
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        if path.suffix.lower() == ".json":
            content = handle.read()
            try:
                data = json.loads(content)
            except json.JSONDecodeError:
                data = None
            if isinstance(data, list):
                records = [r for r in (parse_json_record(o) for o in data if isinstance(o, dict)) if r]
                parser.stats.parsed += len(records)
                parser.stats.skipped += len(data) - len(records)
                return records
            return list(iter_records(content.splitlines(), parser))
        return list(iter_records(handle, parser))


def read_text(text: str) -> list[dict]:
    """Parse logs held in memory (used for dashboard uploads)."""
    stripped = text.lstrip()
    if stripped.startswith("["):
        try:
            data = json.loads(stripped)
            return [r for r in (parse_json_record(o) for o in data if isinstance(o, dict)) if r]
        except json.JSONDecodeError:
            pass
    return list(iter_records(text.splitlines()))


def logs_to_frame(logs: list[dict]) -> pd.DataFrame:
    columns = ["timestamp", "level", "service", "logger", "message", "response_time"]
    df = pd.DataFrame(logs, columns=columns)
    if df.empty:
        return df
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df["response_time"] = pd.to_numeric(df["response_time"], errors="coerce")
    return df.sort_values("timestamp", kind="stable").reset_index(drop=True)
