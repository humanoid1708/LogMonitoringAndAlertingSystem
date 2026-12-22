"""Per-service, seasonal standardisation.

Each service has its own normal: a gateway logging 30 lines a minute and a
payment service logging 5 should not share one mean. Traffic also follows a
daily cycle, so 12 lines/min from the payment service is normal at noon but a
5x surge at 4 am. The scaler therefore stores mean and std per
(service, hour of day) from the baseline and turns features into z-scores
relative to "this service at this hour".

Fallbacks, used when a bucket has too little baseline data (short files):
    (service, hour)  ->  service  ->  all services pooled
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .config import MIN_STD, MODEL_FEATURES

MIN_ROWS_PER_HOUR = 30  # baseline rows needed before an hourly bucket is trusted


class ServiceScaler:
    def __init__(self, features: list[str] | None = None, seasonal: bool = True) -> None:
        self.features = list(features or MODEL_FEATURES)
        self.seasonal = seasonal
        self.stats: dict[str, dict[str, np.ndarray]] = {}
        self.hourly: dict[str, dict[str, np.ndarray]] = {}  # key "service|hour"
        self.global_stats: dict[str, np.ndarray] = {}

    def _floor(self, std: np.ndarray) -> np.ndarray:
        floors = np.array([MIN_STD.get(f, 1e-6) for f in self.features])
        return np.maximum(np.nan_to_num(std, nan=0.0), floors)

    def _summary(self, frame: pd.DataFrame) -> dict[str, np.ndarray]:
        values = frame[self.features].astype(float)
        return {"mean": values.mean().to_numpy(), "std": self._floor(values.std(ddof=0).to_numpy())}

    def fit(self, df: pd.DataFrame) -> "ServiceScaler":
        self.global_stats = self._summary(df)
        self.stats = {str(s): self._summary(g) for s, g in df.groupby("service")}
        self.hourly = {}
        if self.seasonal:
            hours = pd.to_datetime(df["timestamp"]).dt.hour
            for (service, hour), g in df.groupby([df["service"], hours]):
                if len(g) >= MIN_ROWS_PER_HOUR:
                    self.hourly[f"{service}|{hour}"] = self._summary(g)
        return self

    @property
    def services(self) -> list[str]:
        return sorted(self.stats)

    def expected(self, service: str, feature: str) -> float:
        stats = self.stats.get(service, self.global_stats)
        return float(stats["mean"][self.features.index(feature)])

    def _lookup(self, service: str, hour: int) -> dict[str, np.ndarray]:
        return self.hourly.get(f"{service}|{hour}") or self.stats.get(service) or self.global_stats

    def transform(self, df: pd.DataFrame) -> np.ndarray:
        values = df[self.features].to_numpy(dtype=float)
        means = np.empty_like(values)
        stds = np.empty_like(values)
        keys = pd.DataFrame({
            "service": df["service"].astype(str).to_numpy(),
            "hour": pd.to_datetime(df["timestamp"]).dt.hour.to_numpy(),
        })
        for (service, hour), idx in keys.groupby(["service", "hour"]).indices.items():
            stats = self._lookup(service, int(hour))
            means[idx] = stats["mean"]
            stds[idx] = stats["std"]
        return (values - means) / stds

    def to_dict(self) -> dict:
        def encode(table):
            return {k: {kk: vv.tolist() for kk, vv in d.items()} for k, d in table.items()}

        return {
            "features": self.features,
            "seasonal": self.seasonal,
            "stats": encode(self.stats),
            "hourly": encode(self.hourly),
            "global_stats": {k: v.tolist() for k, v in self.global_stats.items()},
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ServiceScaler":
        def decode(table):
            return {k: {kk: np.array(vv) for kk, vv in d.items()} for k, d in table.items()}

        scaler = cls(data["features"], data.get("seasonal", False))
        scaler.stats = decode(data["stats"])
        scaler.hourly = decode(data.get("hourly", {}))
        scaler.global_stats = {k: np.array(v) for k, v in data["global_stats"].items()}
        return scaler
