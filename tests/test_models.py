import numpy as np
import pandas as pd

from logwatch.models import ModelBundle
from logwatch.pipeline import detect


def with_spike(features: pd.DataFrame, service: str, minutes: int, **changes) -> pd.DataFrame:
    """Copy of the last 30 minutes with `changes` applied to the final `minutes` rows of one service."""
    recent = features[features["timestamp"] >= features["timestamp"].max() - pd.Timedelta(minutes=29)].copy()
    last = sorted(recent["timestamp"].unique())[-minutes:]
    mask = (recent["service"] == service) & recent["timestamp"].isin(last)
    for column, value in changes.items():
        recent.loc[mask, column] = value
    return recent.reset_index(drop=True), mask.to_numpy()


def test_thresholds_are_finite_and_calibrated(small_bundle):
    assert all(np.isfinite(v) and v > 0 for v in small_bundle.thresholds.values())
    assert small_bundle.trained_on["calibration_rows"] > 0
    assert small_bundle.lstm.history["train_loss"], "LSTM must actually be trained"


def test_lstm_training_reduces_loss(small_bundle):
    losses = small_bundle.lstm.history["train_loss"]
    assert losses[-1] < losses[0]


def test_obvious_anomaly_is_flagged_by_all_models(small_bundle, normal_features):
    frame, mask = with_spike(normal_features, "GatewayController", 3, error_count=12, error_rate=0.7, avg_response_time=900.0, p95_response_time=2000.0)
    scored = small_bundle.score(frame)
    for name in ("zscore", "iforest", "lstm"):
        assert scored.loc[mask, f"{name}_raw_flag"].any(), name
    normal_rows = scored.loc[~mask]
    assert normal_rows["zscore_raw_flag"].mean() < 0.05


def test_persistence_ignores_single_minute_blips(small_bundle, normal_features):
    frame, mask = with_spike(normal_features, "OrderService", 1, avg_response_time=2000.0, p95_response_time=4000.0)
    scored = small_bundle.score(frame)
    assert scored.loc[mask, "zscore_raw_flag"].all()
    assert not scored.loc[mask, "zscore_flag"].any()  # needs 2 consecutive minutes


def test_save_and_load_give_identical_scores(small_bundle, normal_features, tmp_path):
    small_bundle.save(tmp_path)
    restored = ModelBundle.load(tmp_path)
    sample = normal_features.tail(120)
    a, b = small_bundle.score(sample), restored.score(sample)
    for name in ("zscore", "iforest", "lstm"):
        assert np.allclose(a[f"{name}_score"], b[f"{name}_score"], equal_nan=True)
    assert restored.strategy == small_bundle.strategy


def test_higher_quantile_means_higher_threshold(small_bundle):
    small_bundle.set_quantile(0.99)
    low = small_bundle.thresholds["zscore"]
    small_bundle.set_quantile(0.999)
    assert small_bundle.thresholds["zscore"] >= low
    small_bundle.set_quantile(0.995)


def test_detect_adds_decision_columns(small_bundle, normal_features):
    out = detect(normal_features.tail(300), small_bundle)
    for column in ("anomaly", "rule_flag", "severity", "top_feature", "strategy_rules+lstm"):
        assert column in out
