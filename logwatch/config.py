"""Central configuration: paths, feature names and default thresholds."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
GENERATED_DIR = DATA_DIR / "generated"
SAMPLE_DIR = DATA_DIR / "sample"
MODELS_DIR = ROOT_DIR / "models"
REPORTS_DIR = ROOT_DIR / "reports"

# Features the anomaly models see, computed per (minute, service).
MODEL_FEATURES = [
    "log_count",
    "error_count",
    "error_rate",
    "avg_response_time",
    "p95_response_time",
]

# Smallest standard deviation allowed per feature when scaling. Without a floor a
# feature that is almost constant in the baseline (e.g. 0 errors) produces huge
# z-scores for tiny changes, which turns every single error into an "anomaly".
MIN_STD = {
    "log_count": 1.0,
    "error_count": 0.5,
    "error_rate": 0.02,
    "avg_response_time": 5.0,
    "p95_response_time": 10.0,
}

# Messages containing any of these (case-insensitive) count towards keyword_count.
CRITICAL_KEYWORDS = (
    "timeout",
    "timed out",
    "connection refused",
    "database down",
    "outofmemory",
    "critical",
)

ERROR_LEVELS = ("ERROR", "FATAL")


@dataclass
class RuleConfig:
    """Thresholds for the heuristic rules. All windows are in minutes."""

    error_window: int = 5
    error_min_count: int = 5
    error_min_rate: float = 0.20
    error_critical_rate: float = 0.50
    keyword_window: int = 5
    keyword_min_count: int = 5
    silence_minutes: int = 3
    silence_min_expected_rate: float = 2.0


@dataclass
class ModelConfig:
    """Hyper-parameters for the anomaly models."""

    threshold_quantile: float = 0.995
    calibration_fraction: float = 1 / 3  # last third of the baseline sets thresholds
    min_consecutive: int = 2  # minutes above threshold before a model flag counts
    iforest_estimators: int = 200
    lstm_window: int = 10
    lstm_hidden: int = 32
    lstm_epochs: int = 80
    lstm_batch_size: int = 128
    lstm_lr: float = 3e-3
    lstm_patience: int = 8
    z_clip: float = 10.0
    seed: int = 42
