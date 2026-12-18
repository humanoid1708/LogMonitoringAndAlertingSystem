"""Synthetic Spring-Boot style logs for a small microservice system, with
labelled fault injection.

The original assignment only shipped ~30 minutes of randomly generated logs with
no ground truth, so there was no way to say whether a detector was right. This
module generates days of realistic traffic (daily traffic cycle, a nightly batch
job, background business errors) and injects known incidents. Each incident is
written to a JSON label file, which the evaluation harness uses to compute
precision, recall and detection delay.

Incident types
    error_burst     error rate jumps to 40-70 %, many timeout / connection errors
    latency_spike   response times x4-8
    silence         the service stops logging entirely (crash / hang)
    traffic_surge   x4-6 traffic with retry warnings (retry storm)
    latency_drift   latency grows gradually from x1 to x4-6 (memory leak, GC)
    cascade         a dependency fails and its callers degrade 1-3 minutes later
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class ServiceSpec:
    logger: str
    rate: float  # mean log lines per minute at average traffic
    latency_ms: float  # median response time
    path: str


SERVICES: dict[str, ServiceSpec] = {
    "GatewayController": ServiceSpec("com.logwatch.demo.api.GatewayController", 16, 80, "/api/checkout"),
    "AuthService": ServiceSpec("com.logwatch.demo.service.AuthService", 6, 35, "/auth/token"),
    "OrderService": ServiceSpec("com.logwatch.demo.service.OrderService", 8, 60, "/orders"),
    "PaymentService": ServiceSpec("com.logwatch.demo.service.PaymentService", 5, 120, "/payments"),
    "InventoryService": ServiceSpec("com.logwatch.demo.service.InventoryService", 5, 30, "/inventory"),
    "DatabaseClient": ServiceSpec("com.logwatch.demo.db.DatabaseClient", 10, 8, "jdbc:postgresql"),
}

# caller -> services it calls
DEPENDENCIES: dict[str, list[str]] = {
    "GatewayController": ["AuthService", "OrderService"],
    "AuthService": ["DatabaseClient"],
    "OrderService": ["PaymentService", "InventoryService", "DatabaseClient"],
    "PaymentService": ["DatabaseClient"],
    "InventoryService": ["DatabaseClient"],
    "DatabaseClient": [],
}

INCIDENT_TYPES = ["error_burst", "latency_spike", "silence", "traffic_surge", "latency_drift", "cascade"]
CASCADE_ROOTS = ["DatabaseClient", "PaymentService", "InventoryService"]

NORMAL_ERROR_P = 0.02
NORMAL_WARN_P = 0.06
NORMAL_DEBUG_P = 0.15
BATCH_START_MINUTE = 2 * 60  # nightly batch job 02:00-02:20
BATCH_LENGTH = 20


def callers_of(service: str) -> list[str]:
    return [caller for caller, callees in DEPENDENCIES.items() if service in callees]


@dataclass
class Effect:
    """How an incident modifies one service during [start, end)."""

    service: str
    start: datetime
    end: datetime
    kind: str
    magnitude: float

    def active(self, minute: datetime) -> bool:
        return self.start <= minute < self.end

    def progress(self, minute: datetime) -> float:
        total = (self.end - self.start).total_seconds()
        return min(1.0, max(0.0, (minute - self.start).total_seconds() / total)) if total else 1.0


def _plan_incidents(rng: np.random.Generator, day_start: datetime, minutes: int, count: int) -> list[dict]:
    types = (INCIDENT_TYPES * math.ceil(count / len(INCIDENT_TYPES)))[:count]
    rng.shuffle(types)
    incidents: list[dict] = []
    taken: list[tuple[int, int]] = []
    services = list(SERVICES)

    for idx, kind in enumerate(types):
        duration = int(rng.integers(20, 31)) if kind == "latency_drift" else int(rng.integers(4, 13))
        span = duration + 4  # cascades extend a few minutes into callers
        for _ in range(500):
            start = int(rng.integers(30, minutes - span - 5))
            if all(start + span + 30 <= s or start >= e + 30 for s, e in taken):
                break
        else:
            raise RuntimeError("could not place incident; reduce the incident count")
        taken.append((start, start + span))

        start_dt = day_start + timedelta(minutes=start)
        end_dt = start_dt + timedelta(minutes=duration)
        if kind == "cascade":
            root = str(rng.choice(CASCADE_ROOTS))
            affected = [{"service": root, "start": start_dt, "end": end_dt, "effect": "cascade_root"}]
            frontier, lag, seen = [root], 0, {root}
            while frontier:
                lag += int(rng.integers(1, 3))
                nxt = []
                for svc in frontier:
                    for caller in callers_of(svc):
                        if caller not in seen:
                            seen.add(caller)
                            nxt.append(caller)
                            affected.append({
                                "service": caller,
                                "start": start_dt + timedelta(minutes=lag),
                                "end": end_dt + timedelta(minutes=min(lag, 3)),
                                "effect": "cascade_downstream",
                            })
                frontier = nxt
        else:
            root = str(rng.choice(services))
            affected = [{"service": root, "start": start_dt, "end": end_dt, "effect": kind}]

        incidents.append({
            "id": f"INC-{idx + 1:03d}",
            "type": kind,
            "root_service": root,
            "start": start_dt,
            "end": max(a["end"] for a in affected),
            "affected": affected,
        })
    incidents.sort(key=lambda i: i["start"])
    for idx, inc in enumerate(incidents):
        inc["id"] = f"INC-{idx + 1:03d}"
    return incidents


def _effects(incidents: list[dict], rng: np.random.Generator) -> list[Effect]:
    effects = []
    for inc in incidents:
        for a in inc["affected"]:
            kind = a["effect"]
            magnitude = {
                "error_burst": rng.uniform(0.4, 0.7),
                "latency_spike": rng.uniform(4, 8),
                "silence": 0.0,
                "traffic_surge": rng.uniform(4, 6),
                "latency_drift": rng.uniform(4, 6),
                "cascade_root": rng.uniform(0.5, 0.8),
                "cascade_downstream": rng.uniform(2.5, 4),
            }[kind]
            effects.append(Effect(a["service"], a["start"], a["end"], kind, magnitude))
    return effects


_NORMAL_MESSAGES = {
    "INFO": [
        "Request completed path={path} status=200 duration={ms}ms",
        "Processed request for orderId={id} duration={ms}ms",
        "Handled call from client userId={id} duration={ms}ms",
    ],
    "DEBUG": [
        "Cache lookup key=entity:{id} hit=true",
        "Prepared statement reused for id={id}",
    ],
    "WARN": [
        "Slow downstream call path={path} duration={ms}ms",
        "Request payload close to size limit for id={id} duration={ms}ms",
    ],
    "ERROR": [
        "Validation failed for orderId={id}: missing field 'currency' duration={ms}ms",
        "Business rule rejected request id={id} status=422 duration={ms}ms",
        "Request timeout to upstream for id={id} duration={ms}ms",
    ],
}

_FAILURE_MESSAGES = [
    "Request failed path={path} status=504 upstream timeout after {ms}ms",
    "Connection refused by db-primary:5432 while handling id={id} duration={ms}ms",
    "Unhandled exception processing id={id} status=500 duration={ms}ms",
    "Circuit breaker OPEN for {path} after consecutive failures duration={ms}ms",
]

_STACK_TRACE = (
    "java.net.SocketTimeoutException: Read timed out\n"
    "\tat java.base/sun.nio.ch.NioSocketImpl.timedRead(NioSocketImpl.java:288)\n"
    "\tat com.logwatch.demo.client.HttpClient.execute(HttpClient.java:142)"
)


def generate_logs(
    start: datetime,
    minutes: int,
    incidents: int = 0,
    seed: int = 0,
) -> tuple[list[str], list[dict]]:
    """Return (log lines sorted by time, incident labels)."""
    rng = np.random.default_rng(seed)
    planned = _plan_incidents(rng, start, minutes, incidents) if incidents else []
    effects = _effects(planned, rng)
    by_service: dict[str, list[Effect]] = {}
    for e in effects:
        by_service.setdefault(e.service, []).append(e)

    entries: list[tuple[float, str]] = []
    pids = {svc: 4100 + i * 17 for i, svc in enumerate(SERVICES)}

    for m in range(minutes):
        minute = start + timedelta(minutes=m)
        hour = minute.hour + minute.minute / 60
        diurnal = 1.0 + 0.5 * math.sin(2 * math.pi * (hour - 8) / 24)
        minute_of_day = minute.hour * 60 + minute.minute
        in_batch = BATCH_START_MINUTE <= minute_of_day < BATCH_START_MINUTE + BATCH_LENGTH

        for svc, spec in SERVICES.items():
            rate = spec.rate * diurnal
            latency_mult = 1.0
            error_p = NORMAL_ERROR_P
            failure_share = 0.0  # share of errors that are infrastructure failures
            retry_warn_p = 0.0
            if in_batch and svc in ("InventoryService", "DatabaseClient"):
                rate *= 3
                latency_mult *= 1.5

            silent = False
            for e in by_service.get(svc, []):
                if not e.active(minute):
                    continue
                if e.kind == "error_burst":
                    error_p, failure_share = e.magnitude, 0.8
                elif e.kind == "latency_spike":
                    latency_mult *= e.magnitude
                elif e.kind == "silence":
                    silent = True
                elif e.kind == "traffic_surge":
                    rate *= e.magnitude
                    retry_warn_p, error_p, failure_share = 0.35, 0.06, 0.6
                elif e.kind == "latency_drift":
                    latency_mult *= 1 + (e.magnitude - 1) * e.progress(minute)
                elif e.kind == "cascade_root":
                    error_p, failure_share = e.magnitude, 0.9
                    latency_mult *= 3
                elif e.kind == "cascade_downstream":
                    latency_mult *= e.magnitude
                    error_p, failure_share = 0.18, 0.7
            if silent:
                continue

            n = int(rng.poisson(rate))
            if n == 0:
                continue
            seconds = np.sort(rng.uniform(0, 60, n))
            latencies = rng.lognormal(math.log(spec.latency_ms * latency_mult), 0.35, n)
            draws = rng.random(n)
            for sec, ms, u in zip(seconds, latencies, draws):
                ts = minute + timedelta(seconds=float(sec))
                trace = ""
                if u < error_p:
                    level = "ERROR"
                    if rng.random() < failure_share:
                        template = _FAILURE_MESSAGES[int(rng.integers(len(_FAILURE_MESSAGES)))]
                        if rng.random() < 0.3:
                            trace = "\n" + _STACK_TRACE
                    else:
                        template = _NORMAL_MESSAGES["ERROR"][int(rng.integers(3))]
                elif u < error_p + retry_warn_p:
                    level = "WARN"
                    template = "Retrying request attempt={attempt} for id={id} duration={ms}ms"
                else:
                    r = rng.random()
                    level = "WARN" if r < NORMAL_WARN_P else "DEBUG" if r < NORMAL_WARN_P + NORMAL_DEBUG_P else "INFO"
                    options = _NORMAL_MESSAGES[level]
                    template = options[int(rng.integers(len(options)))]
                message = template.format(
                    path=spec.path, id=int(rng.integers(1000, 99999)), ms=int(ms), attempt=int(rng.integers(2, 5))
                )
                thread = f"http-nio-8080-exec-{int(rng.integers(1, 40))}"
                line = (
                    f"{ts:%Y-%m-%d %H:%M:%S}.{ts.microsecond // 1000:03d} {level:>5} {pids[svc]} --- "
                    f"[{thread:>21}] {spec.logger:<45} : {message}{trace}"
                )
                entries.append((ts.timestamp(), line))

    entries.sort(key=lambda item: item[0])
    return [line for _, line in entries], planned


def write_dataset(path: Path, lines: list[str], incidents: list[dict] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if incidents is not None:
        save_incidents(path.with_name(path.stem + "_incidents.json"), incidents)


def save_incidents(path: Path, incidents: list[dict]) -> None:
    def encode(obj):
        if isinstance(obj, datetime):
            return obj.isoformat()
        raise TypeError(type(obj))

    path.write_text(json.dumps(incidents, indent=2, default=encode), encoding="utf-8")


def load_incidents(path: str | Path) -> list[dict]:
    incidents = json.loads(Path(path).read_text(encoding="utf-8"))
    for inc in incidents:
        inc["start"] = datetime.fromisoformat(inc["start"])
        inc["end"] = datetime.fromisoformat(inc["end"])
        for a in inc["affected"]:
            a["start"] = datetime.fromisoformat(a["start"])
            a["end"] = datetime.fromisoformat(a["end"])
    return incidents


def label_features(features: pd.DataFrame, incidents: list[dict]) -> pd.DataFrame:
    """Add is_anomaly / incident_id / incident_type columns to a feature frame."""
    out = features.copy()
    out["is_anomaly"] = False
    out["incident_id"] = ""
    out["incident_type"] = ""
    for inc in incidents:
        for a in inc["affected"]:
            mask = (
                (out["service"] == a["service"])
                & (out["timestamp"] >= pd.Timestamp(a["start"]))
                & (out["timestamp"] < pd.Timestamp(a["end"]))
            )
            out.loc[mask, "is_anomaly"] = True
            out.loc[mask, "incident_id"] = inc["id"]
            out.loc[mask, "incident_type"] = inc["type"]
    return out
