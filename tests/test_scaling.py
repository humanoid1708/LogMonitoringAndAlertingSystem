import numpy as np
import pandas as pd

from logwatch.config import MIN_STD, MODEL_FEATURES
from logwatch.scaling import ServiceScaler


def frame(service: str, log_counts, start="2026-03-01 00:00"):
    n = len(log_counts)
    return pd.DataFrame({
        "timestamp": pd.date_range(start, periods=n, freq="1min"),
        "service": service,
        "log_count": log_counts,
        "error_count": 0,
        "error_rate": 0.0,
        "avg_response_time": 50.0,
        "p95_response_time": 80.0,
    })


def test_each_service_has_its_own_baseline():
    df = pd.concat([frame("busy", [100, 104] * 30), frame("quiet", [5, 7] * 30)])
    scaler = ServiceScaler(seasonal=False).fit(df)
    z = scaler.transform(pd.concat([frame("busy", [102]), frame("quiet", [6])]))
    assert np.allclose(z[:, MODEL_FEATURES.index("log_count")], 0.0)


def test_std_floor_prevents_exploding_z_scores():
    scaler = ServiceScaler(seasonal=False).fit(frame("a", [10] * 60))
    z = scaler.transform(frame("a", [11]))
    assert z[0, MODEL_FEATURES.index("log_count")] == 1 / MIN_STD["log_count"]


def test_unknown_service_uses_global_stats():
    scaler = ServiceScaler(seasonal=False).fit(frame("a", [10, 20] * 30))
    z = scaler.transform(frame("never-seen", [15]))
    assert np.isfinite(z).all()


def test_seasonal_buckets_compare_against_same_hour():
    night = frame("svc", [2, 3] * 30, start="2026-03-01 03:00")
    day = frame("svc", [20, 22] * 30, start="2026-03-01 12:00")
    scaler = ServiceScaler(seasonal=True).fit(pd.concat([night, day]))
    z_night = scaler.transform(frame("svc", [12], start="2026-03-02 03:10"))[0, 0]
    z_day = scaler.transform(frame("svc", [12], start="2026-03-02 12:10"))[0, 0]
    assert z_night > 5 and z_day < -5  # 12/min is a surge at night and a drop at noon


def test_round_trip():
    scaler = ServiceScaler().fit(frame("a", list(range(60))))
    restored = ServiceScaler.from_dict(scaler.to_dict())
    probe = frame("a", [30])
    assert np.allclose(scaler.transform(probe), restored.transform(probe))
