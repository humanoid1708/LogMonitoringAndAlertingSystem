"""Anomaly detectors and the bundle that trains, saves and applies them.

All detectors follow the same recipe:
  1. fit on the first part of a baseline period that is assumed to be normal,
  2. produce a score per (minute, service) row where higher = more unusual,
  3. set the threshold at a high percentile (default 99.5th) of the scores on
     the held-out last part of the baseline (the calibration split). Using
     held-out data matters: a model scores its own training data lower than new
     data, so thresholds taken from training scores are too tight,
  4. flag a row only if the score has been above threshold for
     `min_consecutive` minutes in a row (debounce against one-minute blips).

No labelled anomalies are needed to train or to set thresholds.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import torch
from sklearn.ensemble import IsolationForest
from torch import nn

from .config import MODEL_FEATURES, ModelConfig
from .scaling import ServiceScaler

DETECTORS = ("zscore", "iforest", "lstm")


class ZScoreDetector:
    """Baseline kept from the first version: L2 norm of the per-service z-scores."""

    name = "zscore"

    def __init__(self) -> None:
        self.threshold = float("inf")

    def fit(self, z: np.ndarray) -> "ZScoreDetector":
        return self  # nothing to learn beyond the scaler's mean / std

    def score(self, z: np.ndarray) -> np.ndarray:
        return np.linalg.norm(z, axis=1)


class IsolationForestDetector:
    """Isolation Forest on the z-scored feature vector of each row.

    Anomalies are isolated by fewer random splits, so they have a shorter average
    path length. score = -score_samples, so higher means more anomalous.
    """

    name = "iforest"

    def __init__(self, n_estimators: int = 200, seed: int = 42) -> None:
        self.model = IsolationForest(
            n_estimators=n_estimators, max_samples=256, contamination="auto", random_state=seed
        )
        self.threshold = float("inf")

    def fit(self, z: np.ndarray) -> "IsolationForestDetector":
        self.model.set_params(max_samples=min(256, len(z)))
        self.model.fit(z)
        return self

    def score(self, z: np.ndarray) -> np.ndarray:
        if len(z) == 0:
            return np.array([])
        return -self.model.score_samples(z)


class LSTMAutoEncoder(nn.Module):
    """Sequence autoencoder: encode a window of minutes into a small latent vector,
    then reconstruct the window from it. Trained only on normal traffic, so it
    reconstructs normal patterns well and unusual ones badly."""

    def __init__(self, n_features: int, hidden: int = 32, latent: int = 8) -> None:
        super().__init__()
        self.encoder = nn.LSTM(n_features, hidden, batch_first=True)
        self.to_latent = nn.Linear(hidden, latent)
        self.from_latent = nn.Linear(latent, hidden)
        self.decoder = nn.LSTM(hidden, hidden, batch_first=True)
        self.output = nn.Linear(hidden, n_features)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        _, (h, _) = self.encoder(x)
        latent = self.to_latent(h[-1])
        repeated = self.from_latent(latent).unsqueeze(1).repeat(1, x.size(1), 1)
        decoded, _ = self.decoder(repeated)
        return self.output(decoded)


class LSTMAutoencoderDetector:
    """Scores a row by how badly its minute is reconstructed when the model sees
    that minute together with the previous window-1 minutes of the same service.

    Only the last step's error is used, so the score is causal (needs no future
    data, which the streaming monitor cannot have) and does not keep firing for
    window-1 minutes after an incident ends.
    """

    name = "lstm"

    def __init__(self, config: ModelConfig, n_features: int) -> None:
        self.config = config
        torch.manual_seed(config.seed)  # weight initialisation must be seeded too, for reproducible runs
        self.model = LSTMAutoEncoder(n_features, config.lstm_hidden)
        self.threshold = float("inf")
        self.history: dict[str, list[float]] = {"train_loss": [], "val_loss": []}

    # -- data preparation -------------------------------------------------
    def _windows(self, z: np.ndarray, services: np.ndarray, order: np.ndarray):
        """Build sliding windows per service. Returns (windows, row index of each window's last step)."""
        w = self.config.lstm_window
        windows, targets = [], []
        for service in pd.unique(services):
            idx = order[services[order] == service]
            if len(idx) < w:
                continue
            series = z[idx]
            view = np.lib.stride_tricks.sliding_window_view(series, (w, series.shape[1]))[:, 0]
            windows.append(view)
            targets.append(idx[w - 1:])
        if not windows:
            return np.empty((0, w, z.shape[1]), dtype=np.float32), np.array([], dtype=int)
        return np.concatenate(windows).astype(np.float32), np.concatenate(targets)

    # -- training -------------------------------------------------------------
    def fit(self, z: np.ndarray, services: np.ndarray, timestamps: np.ndarray):
        cfg = self.config
        torch.manual_seed(cfg.seed)
        np.random.seed(cfg.seed)
        order = np.lexsort((timestamps, services))
        x, ends = self._windows(z, services, order)
        if len(x) < 20:
            raise ValueError("not enough data to train the LSTM (need at least window+20 minutes)")

        # Chronological split on window end time: the last 10 % of time is used for
        # validation / early stopping (a random split would leak, since
        # neighbouring windows overlap by window-1 minutes).
        end_ns = timestamps[ends].astype("datetime64[ns]").astype(np.int64)
        is_val = end_ns > np.quantile(end_ns, 0.9)
        if is_val.sum() == 0 or (~is_val).sum() == 0:
            is_val = np.zeros(len(x), dtype=bool)
            is_val[-max(1, len(x) // 10):] = True
        x_train, x_val = torch.from_numpy(x[~is_val]), torch.from_numpy(x[is_val])

        optimiser = torch.optim.Adam(self.model.parameters(), lr=cfg.lstm_lr)
        loss_fn = nn.MSELoss()
        generator = torch.Generator().manual_seed(cfg.seed)
        best_state, best_val, stale = None, float("inf"), 0

        for _ in range(cfg.lstm_epochs):
            self.model.train()
            perm = torch.randperm(len(x_train), generator=generator)
            total = 0.0
            for start in range(0, len(x_train), cfg.lstm_batch_size):
                batch = x_train[perm[start:start + cfg.lstm_batch_size]]
                optimiser.zero_grad()
                loss = loss_fn(self.model(batch), batch)
                loss.backward()
                nn.utils.clip_grad_norm_(self.model.parameters(), 1.0)
                optimiser.step()
                total += loss.item() * len(batch)
            self.model.eval()
            with torch.no_grad():
                val_loss = loss_fn(self.model(x_val), x_val).item()
            self.history["train_loss"].append(total / len(x_train))
            self.history["val_loss"].append(val_loss)
            if val_loss < best_val - 1e-5:
                best_val, stale = val_loss, 0
                best_state = {k: v.detach().clone() for k, v in self.model.state_dict().items()}
            else:
                stale += 1
                if stale >= cfg.lstm_patience:
                    break

        if best_state is not None:
            self.model.load_state_dict(best_state)
        return self

    # -- inference -------------------------------------------------------
    def score(self, z: np.ndarray, services: np.ndarray, timestamps: np.ndarray) -> np.ndarray:
        """Per-row score; NaN for the first window-1 minutes of each service."""
        out = np.full(len(z), np.nan)
        if len(z) == 0:
            return out
        order = np.lexsort((timestamps, services))
        x, targets = self._windows(z, services, order)
        if len(x) == 0:
            return out
        self.model.eval()
        with torch.no_grad():
            recon = self.model(torch.from_numpy(x)).numpy()
        out[targets] = ((recon[:, -1, :] - x[:, -1, :]) ** 2).mean(axis=1)
        return out


class ModelBundle:
    """Scaler + all detectors, trained together on the same baseline."""

    def __init__(self, config: ModelConfig | None = None) -> None:
        self.config = config or ModelConfig()
        self.features = list(MODEL_FEATURES)
        self.scaler = ServiceScaler(self.features)
        self.zscore = ZScoreDetector()
        self.iforest = IsolationForestDetector(self.config.iforest_estimators, self.config.seed)
        self.lstm = LSTMAutoencoderDetector(self.config, len(self.features))
        self.trained_on: dict = {}
        self.calibration_scores: dict[str, np.ndarray] = {}
        # Detector combination chosen on validation data by `logwatch tune`.
        self.strategy: str | None = None
        self.selection: dict = {}

    @property
    def services(self) -> list[str]:
        return self.scaler.services

    @property
    def thresholds(self) -> dict[str, float]:
        return {"zscore": self.zscore.threshold, "iforest": self.iforest.threshold, "lstm": self.lstm.threshold}

    def _z(self, features: pd.DataFrame) -> np.ndarray:
        clip = self.config.z_clip
        return np.clip(self.scaler.transform(features), -clip, clip)

    def fit(self, features: pd.DataFrame, source: str = "") -> "ModelBundle":
        """Fit on the earlier part of `features`, calibrate thresholds on the rest."""
        cfg = self.config
        features = features.sort_values(["service", "timestamp"]).reset_index(drop=True)
        times = features["timestamp"]
        cutoff = times.min() + (times.max() - times.min()) * (1 - cfg.calibration_fraction)
        fit_part = features[times <= cutoff]
        calibrate_on_fit = len(features) - len(fit_part) < 50  # too little data to hold out
        if calibrate_on_fit:
            fit_part = features

        self.scaler.fit(fit_part)
        z_fit = self._z(fit_part)
        self.zscore.fit(z_fit)
        self.iforest.fit(z_fit)
        self.lstm.fit(z_fit, fit_part["service"].to_numpy(), fit_part["timestamp"].to_numpy())

        # Score the whole baseline (so LSTM windows at the split have history),
        # then take thresholds from the calibration rows only.
        self.zscore.threshold = self.iforest.threshold = self.lstm.threshold = float("inf")
        scored = self.score(features)
        calibration = scored if calibrate_on_fit else scored[scored["timestamp"] > cutoff]
        self.calibration_scores = {
            name: calibration[f"{name}_score"].dropna().to_numpy(dtype=float) for name in DETECTORS
        }
        self.set_quantile(cfg.threshold_quantile)

        self.trained_on = {
            "source": source,
            "rows": int(len(features)),
            "start": str(times.min()),
            "end": str(times.max()),
            "fit_until": str(cutoff if not calibrate_on_fit else times.max()),
            "calibration_rows": int(len(calibration)),
            "lstm_epochs_run": len(self.lstm.history["train_loss"]),
        }
        return self

    def set_quantile(self, quantile: float) -> None:
        """Re-derive thresholds from stored calibration scores (no retraining)."""
        self.config.threshold_quantile = quantile
        for name in DETECTORS:
            getattr(self, name).threshold = float(np.quantile(self.calibration_scores[name], quantile))

    def score(self, features: pd.DataFrame) -> pd.DataFrame:
        """Return features plus z_<feature>, <detector>_score / _ratio / _raw_flag / _flag columns.

        `<detector>_flag` applies the persistence debounce: the score must have
        been above threshold for `min_consecutive` consecutive minutes.
        """
        out = features.reset_index(drop=True).copy()
        if out.empty:
            for name in DETECTORS:
                for suffix in ("score", "ratio", "raw_flag", "flag"):
                    out[f"{name}_{suffix}"] = pd.Series(dtype=float if suffix in ("score", "ratio") else bool)
            return out
        z = self._z(out)
        for i, feature in enumerate(self.features):
            out[f"z_{feature}"] = z[:, i]
        scores = {
            "zscore": self.zscore.score(z),
            "iforest": self.iforest.score(z),
            "lstm": self.lstm.score(z, out["service"].to_numpy(), out["timestamp"].to_numpy()),
        }
        order = np.lexsort((out["timestamp"].to_numpy(), out["service"].to_numpy()))
        k = max(1, self.config.min_consecutive)
        for name, values in scores.items():
            threshold = self.thresholds[name]
            out[f"{name}_score"] = values
            out[f"{name}_ratio"] = np.nan_to_num(values / threshold if np.isfinite(threshold) and threshold > 0 else 0.0, nan=0.0)
            raw = np.nan_to_num(values, nan=-np.inf) > threshold
            out[f"{name}_raw_flag"] = raw
            if k == 1:
                out[f"{name}_flag"] = raw
                continue
            ordered = pd.Series(raw[order])
            services = out["service"].to_numpy()[order]
            persistent = ordered.groupby(services).transform(lambda s: s.astype(int).rolling(k, min_periods=k).sum() >= k)
            flags = np.zeros(len(out), dtype=bool)
            flags[order] = persistent.fillna(False).to_numpy(dtype=bool)
            out[f"{name}_flag"] = flags
        return out

    # -- persistence -------------------------------------------------------
    def save(self, directory: str | Path) -> None:
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        meta = {
            "config": asdict(self.config),
            "features": self.features,
            "thresholds": self.thresholds,
            "trained_on": self.trained_on,
            "lstm_history": self.lstm.history,
            "scaler": self.scaler.to_dict(),
            "calibration_scores": {k: np.round(v, 6).tolist() for k, v in self.calibration_scores.items()},
            "strategy": self.strategy,
            "selection": self.selection,
        }
        (directory / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        joblib.dump(self.iforest.model, directory / "iforest.joblib")
        torch.save(self.lstm.model.state_dict(), directory / "lstm.pt")

    @classmethod
    def load(cls, directory: str | Path) -> "ModelBundle":
        directory = Path(directory)
        meta = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
        bundle = cls(ModelConfig(**meta["config"]))
        bundle.features = meta["features"]
        bundle.scaler = ServiceScaler.from_dict(meta["scaler"])
        bundle.zscore.threshold = meta["thresholds"]["zscore"]
        bundle.iforest.model = joblib.load(directory / "iforest.joblib")
        bundle.iforest.threshold = meta["thresholds"]["iforest"]
        bundle.lstm.model.load_state_dict(torch.load(directory / "lstm.pt", weights_only=True))
        bundle.lstm.threshold = meta["thresholds"]["lstm"]
        bundle.lstm.history = meta.get("lstm_history", {})
        bundle.trained_on = meta.get("trained_on", {})
        bundle.calibration_scores = {k: np.array(v) for k, v in meta.get("calibration_scores", {}).items()}
        bundle.strategy = meta.get("strategy")
        bundle.selection = meta.get("selection", {})
        return bundle

    @staticmethod
    def exists(directory: str | Path) -> bool:
        directory = Path(directory)
        return all((directory / f).exists() for f in ("meta.json", "iforest.joblib", "lstm.pt"))
