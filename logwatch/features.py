"""Turn individual log records into per-(minute, service) feature rows.

Every service gets a row for every minute in the time range, even when it logged
nothing. That zero-fill is what makes "service went silent" visible to the
models: a crashed service produces no logs, so without it the outage would simply
not appear in the data.
"""

from __future__ import annotations

import re

import numpy as np
import pandas as pd

from .config import CRITICAL_KEYWORDS, ERROR_LEVELS
from .ingestion import logs_to_frame

COUNT_COLUMNS = ["log_count", "error_count", "warn_count", "keyword_count"]
LATENCY_COLUMNS = ["avg_response_time", "p95_response_time"]
FEATURE_COLUMNS = COUNT_COLUMNS + ["error_rate"] + LATENCY_COLUMNS

_KEYWORD_REGEX = "|".join(re.escape(k) for k in CRITICAL_KEYWORDS)


def build_features(
    logs,
    freq: str = "1min",
    services: list[str] | None = None,
    start=None,
    end=None,
) -> pd.DataFrame:
    """Aggregate logs into one row per (timestamp bucket, service).

    logs      list of records from ingestion, or a DataFrame from logs_to_frame
    services  services to include even if absent from logs (e.g. known from training)
    start/end first and last bucket to emit (inclusive); default: range of the data
    """
    df = logs if isinstance(logs, pd.DataFrame) else logs_to_frame(logs)

    if df.empty and (start is None or not services):
        return pd.DataFrame(columns=["timestamp", "service", *FEATURE_COLUMNS])

    if not df.empty:
        df = df.copy()
        df["timestamp"] = pd.to_datetime(df["timestamp"])
        df["bucket"] = df["timestamp"].dt.floor(freq)
        df["is_error"] = df["level"].isin(ERROR_LEVELS).astype(int)
        df["is_warn"] = (df["level"] == "WARN").astype(int)
        df["is_keyword"] = df["message"].str.contains(_KEYWORD_REGEX, case=False, regex=True).astype(int)

        grouped = df.groupby(["bucket", "service"])
        agg = grouped.agg(
            log_count=("level", "size"),
            error_count=("is_error", "sum"),
            warn_count=("is_warn", "sum"),
            keyword_count=("is_keyword", "sum"),
            avg_response_time=("response_time", "mean"),
        )
        agg["p95_response_time"] = grouped["response_time"].quantile(0.95)
    else:
        agg = pd.DataFrame(columns=COUNT_COLUMNS + LATENCY_COLUMNS, dtype=float)

    all_services = sorted(set(services or []) | set(df["service"].unique() if not df.empty else []))
    first = pd.Timestamp(start).floor(freq) if start is not None else df["bucket"].min()
    last = pd.Timestamp(end).floor(freq) if end is not None else df["bucket"].max()
    buckets = pd.date_range(first, last, freq=freq)

    grid = pd.MultiIndex.from_product([buckets, all_services], names=["bucket", "service"])
    out = agg.reindex(grid)
    out[COUNT_COLUMNS] = out[COUNT_COLUMNS].fillna(0).astype(int)
    # No latency data in a bucket (silent service, or one that never logs
    # durations) is represented as 0 ms.
    out[LATENCY_COLUMNS] = out[LATENCY_COLUMNS].astype(float).fillna(0.0)
    with np.errstate(divide="ignore", invalid="ignore"):
        out["error_rate"] = np.where(out["log_count"] > 0, out["error_count"] / out["log_count"], 0.0)

    out = out.reset_index().rename(columns={"bucket": "timestamp"})
    return out[["timestamp", "service", *FEATURE_COLUMNS]].sort_values(["service", "timestamp"]).reset_index(drop=True)
