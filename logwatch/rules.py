"""Heuristic alert rules over per-(minute, service) features.

Rules are cheap, explainable and catch the failure modes we already know about.
They work on rolling windows of the zero-filled feature grid, so "last 5
minutes" is exactly 5 rows per service.

    error_spike    >= N errors AND >= R error rate in the rolling window
    keyword_spike  >= N messages with critical keywords (timeout, connection refused ...)
    silence        a normally busy service logged nothing for M consecutive minutes
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .config import RuleConfig

RULE_NAMES = ("error_spike", "keyword_spike", "silence")


def _rolling_sum(df: pd.DataFrame, column: str, window: int) -> pd.Series:
    return df.groupby("service", sort=False)[column].transform(lambda s: s.rolling(window, min_periods=1).sum())


def _zero_run_length(df: pd.DataFrame) -> pd.Series:
    """Number of consecutive minutes (ending at each row) with log_count == 0."""
    def run(series: pd.Series) -> pd.Series:
        zero = series.eq(0)
        groups = (~zero).cumsum()
        return zero.astype(int).groupby(groups).cumsum()

    return df.groupby("service", sort=False)["log_count"].transform(run)


def evaluate_rules(
    features: pd.DataFrame,
    config: RuleConfig | None = None,
    expected_rate: dict[str, float] | None = None,
) -> pd.DataFrame:
    """Return features with rule_<name> boolean columns, rule_flag, and window stats.

    expected_rate  mean logs/minute per service from the baseline; used by the
                   silence rule. If absent, each service's median in `features` is used.
    """
    cfg = config or RuleConfig()
    out = features.sort_values(["service", "timestamp"]).copy()
    if out.empty:
        for name in RULE_NAMES:
            out[f"rule_{name}"] = pd.Series(dtype=bool)
        out["rule_flag"] = pd.Series(dtype=bool)
        return out

    out["win_errors"] = _rolling_sum(out, "error_count", cfg.error_window)
    out["win_logs"] = _rolling_sum(out, "log_count", cfg.error_window)
    out["win_error_rate"] = np.where(out["win_logs"] > 0, out["win_errors"] / out["win_logs"].clip(lower=1), 0.0)
    out["rule_error_spike"] = (out["win_errors"] >= cfg.error_min_count) & (out["win_error_rate"] >= cfg.error_min_rate)

    out["win_keywords"] = _rolling_sum(out, "keyword_count", cfg.keyword_window)
    out["rule_keyword_spike"] = out["win_keywords"] >= cfg.keyword_min_count

    if expected_rate is None:
        expected_rate = out.groupby("service")["log_count"].median().to_dict()
    expected = out["service"].map(expected_rate).fillna(0.0)
    out["silent_minutes"] = _zero_run_length(out)
    out["rule_silence"] = (out["silent_minutes"] >= cfg.silence_minutes) & (expected >= cfg.silence_min_expected_rate)

    out["rule_flag"] = out[[f"rule_{n}" for n in RULE_NAMES]].any(axis=1)
    return out.sort_index()


def rule_alert_details(row: pd.Series, config: RuleConfig | None = None) -> list[dict]:
    """Human-readable alerts for the rules that fired on one row."""
    cfg = config or RuleConfig()
    alerts = []
    if row.get("rule_error_spike"):
        rate = float(row["win_error_rate"])
        alerts.append({
            "alert_name": "Error Spike",
            "severity": "CRITICAL" if rate >= cfg.error_critical_rate else "HIGH",
            "reason": f"{int(row['win_errors'])} errors ({rate:.0%} of logs) in the last {cfg.error_window} min",
        })
    if row.get("rule_keyword_spike"):
        alerts.append({
            "alert_name": "Critical Keyword Spike",
            "severity": "MEDIUM",
            "reason": f"{int(row['win_keywords'])} timeout/connection/critical messages in the last {cfg.keyword_window} min",
        })
    if row.get("rule_silence"):
        alerts.append({
            "alert_name": "Service Silent",
            "severity": "CRITICAL",
            "reason": f"no logs for {int(row['silent_minutes'])} consecutive minutes",
        })
    return alerts
