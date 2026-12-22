"""One function that runs every detector on a feature frame.

Batch evaluation, the dashboard and the streaming monitor all call detect(), so
there is a single code path from features to decisions (no train/serve skew).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .config import RuleConfig
from .models import DETECTORS, ModelBundle
from .rules import evaluate_rules, rule_alert_details
from .severity import classify_severity, max_severity

# Ways of combining detectors into one anomaly decision. "rules" is the rule
# engine alone; "+" means OR; "vote2" needs at least two of rules/iforest/lstm.
STRATEGIES = {
    "rules": lambda r: r["rule_flag"],
    "zscore": lambda r: r["zscore_flag"],
    "iforest": lambda r: r["iforest_flag"],
    "lstm": lambda r: r["lstm_flag"],
    "rules+zscore": lambda r: r["rule_flag"] | r["zscore_flag"],
    "rules+iforest": lambda r: r["rule_flag"] | r["iforest_flag"],
    "rules+lstm": lambda r: r["rule_flag"] | r["lstm_flag"],
    "rules+zscore+lstm": lambda r: r["rule_flag"] | r["zscore_flag"] | r["lstm_flag"],
    "rules+iforest+lstm": lambda r: r["rule_flag"] | r["iforest_flag"] | r["lstm_flag"],
    "vote2": lambda r: (r["rule_flag"].astype(int) + r["iforest_flag"].astype(int) + r["lstm_flag"].astype(int)) >= 2,
}

# Used only when a model bundle carries no tuned selection (see `logwatch tune`).
DEFAULT_STRATEGY = "rules+lstm"


def detect(
    features: pd.DataFrame,
    bundle: ModelBundle,
    rule_config: RuleConfig | None = None,
    strategy: str | None = None,
) -> pd.DataFrame:
    """Score, apply rules and combine. strategy=None uses the bundle's tuned strategy."""
    strategy = strategy or bundle.strategy or DEFAULT_STRATEGY
    scored = bundle.score(features)
    expected = {s: bundle.scaler.expected(s, "log_count") for s in scored["service"].unique()}
    out = evaluate_rules(scored, rule_config, expected)
    if out.empty:
        out["anomaly"] = pd.Series(dtype=bool)
        return out

    for name, combine in STRATEGIES.items():
        out[f"strategy_{name}"] = combine(out).astype(bool)
    out["anomaly"] = out[f"strategy_{strategy}"]

    used = [d for d in DETECTORS if d in strategy] if strategy != "vote2" else ["iforest", "lstm"]
    ratio_cols = [f"{d}_ratio" for d in used]
    out["model_ratio"] = out[ratio_cols].max(axis=1) if ratio_cols else 0.0

    z_cols = [f"z_{f}" for f in bundle.features]
    z = out[z_cols].to_numpy()
    top = np.abs(z).argmax(axis=1)
    out["top_feature"] = [bundle.features[i] for i in top]
    out["top_z"] = z[np.arange(len(z)), top]

    severities = []
    for row in out.itertuples(index=False):
        levels = []
        if row.model_ratio >= 1.0:
            levels.append(classify_severity(row.model_ratio))
        if row.rule_flag:
            levels.extend(a["severity"] for a in rule_alert_details(pd.Series(row._asdict()), rule_config))
        severities.append(max_severity(*levels) if row.anomaly else "")
    out["severity"] = severities
    return out


def describe_deviation(feature: str, z: float) -> str:
    arrow = "up" if z >= 0 else "down"
    return f"{feature} {arrow} {abs(z):.1f} sigma vs baseline"
