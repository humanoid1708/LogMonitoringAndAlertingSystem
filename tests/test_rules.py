import pandas as pd

from logwatch.config import RuleConfig
from logwatch.rules import evaluate_rules, rule_alert_details


def grid(log_counts, error_counts=None, keyword_counts=None, service="svc"):
    n = len(log_counts)
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-03-01", periods=n, freq="1min"),
        "service": service,
        "log_count": log_counts,
        "error_count": error_counts or [0] * n,
        "keyword_count": keyword_counts or [0] * n,
    })


def test_error_spike_needs_count_and_rate():
    # 6 errors in 50 logs: enough errors but only a 12 % rate -> no alert
    out = evaluate_rules(grid([10] * 5, [0, 0, 2, 2, 2]))
    assert not out["rule_error_spike"].any()
    # minute 4: 8 errors / 40 logs = 20 %; minute 5: 12 / 50 = 24 % -> both alert
    out = evaluate_rules(grid([10] * 5, [0, 0, 4, 4, 4]))
    assert out["rule_error_spike"].tolist() == [False, False, False, True, True]
    # high rate but too few errors -> no alert
    out = evaluate_rules(grid([1] * 5, [1, 1, 1, 1, 0]), RuleConfig(error_min_count=5))
    assert not out["rule_error_spike"].any()


def test_keyword_spike():
    out = evaluate_rules(grid([10] * 3, keyword_counts=[2, 2, 2]))
    assert out["rule_keyword_spike"].tolist() == [False, False, True]


def test_silence_after_three_minutes():
    out = evaluate_rules(grid([10, 10, 0, 0, 0, 10]), expected_rate={"svc": 10})
    assert out["rule_silence"].tolist() == [False, False, False, False, True, False]


def test_silence_ignored_for_naturally_quiet_services():
    out = evaluate_rules(grid([0, 0, 0, 0, 1]), expected_rate={"svc": 0.5})
    assert not out["rule_silence"].any()


def test_alert_details_severity():
    out = evaluate_rules(grid([10] * 5, [6, 6, 6, 6, 6]), expected_rate={"svc": 10})
    alerts = rule_alert_details(out.iloc[-1])
    assert alerts[0]["alert_name"] == "Error Spike"
    assert alerts[0]["severity"] == "CRITICAL"  # 60 % error rate
