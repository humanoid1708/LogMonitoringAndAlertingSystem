import pandas as pd

from logwatch.features import build_features
from tests.conftest import START, make_records


def test_zero_fill_makes_silent_services_visible():
    records = make_records([
        (0, "INFO", "A", "ok duration=10ms"),
        (5, "INFO", "B", "ok duration=20ms"),
        (130, "INFO", "A", "ok duration=10ms"),  # minute 2; B silent in minutes 1 and 2
    ])
    features = build_features(records)
    assert len(features) == 3 * 2  # 3 minutes x 2 services
    b = features[features["service"] == "B"].set_index("timestamp")
    assert b.loc[pd.Timestamp(START) + pd.Timedelta(minutes=2), "log_count"] == 0
    assert b.loc[pd.Timestamp(START) + pd.Timedelta(minutes=2), "avg_response_time"] == 0.0


def test_known_services_are_included_even_if_absent():
    features = build_features(make_records([(0, "INFO", "A", "x")]), services=["A", "Z"])
    assert set(features["service"]) == {"A", "Z"}


def test_counts_rates_and_latency():
    records = make_records([
        (1, "ERROR", "A", "Request timeout duration=100ms"),
        (2, "ERROR", "A", "boom duration=300ms"),
        (3, "WARN", "A", "slow duration=200ms"),
        (4, "INFO", "A", "no latency"),
    ])
    row = build_features(records).iloc[0]
    assert row["log_count"] == 4
    assert row["error_count"] == 2
    assert row["warn_count"] == 1
    assert row["keyword_count"] == 1
    assert row["error_rate"] == 0.5
    assert row["avg_response_time"] == 200.0  # mean of 100/300/200, the line without latency is ignored


def test_explicit_range_for_empty_input():
    features = build_features([], services=["A"], start=START, end=START)
    assert len(features) == 1 and features.iloc[0]["log_count"] == 0
