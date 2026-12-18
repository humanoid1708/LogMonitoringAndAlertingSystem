"""LogWatch dashboard: streamlit run app.py"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import timedelta
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

from logwatch.alerting import AlertManager
from logwatch.config import GENERATED_DIR, MODELS_DIR, REPORTS_DIR, SAMPLE_DIR, ModelConfig
from logwatch.evaluation import evaluate, summary_table
from logwatch.features import build_features
from logwatch.ingestion import logs_to_frame, read_logs, read_text
from logwatch.models import ModelBundle
from logwatch.pipeline import STRATEGIES, detect
from logwatch.root_cause import group_incidents
from logwatch.severity import severity_rank
from logwatch.simulator import load_incidents
from logwatch.streaming import alerts_from_results

alt.data_transformers.disable_max_rows()
st.set_page_config(page_title="LogWatch", page_icon="📊", layout="wide")

SEVERITY_COLOURS = {"CRITICAL": "#dc2626", "HIGH": "#ea580c", "MEDIUM": "#ca8a04", "LOW": "#2563eb"}
LIVE_ALERTS = Path(os.getenv("LOGWATCH_LIVE_ALERTS", REPORTS_DIR / "live_alerts.jsonl"))


# ------------------------------------------------------------- bootstrap --
@st.cache_resource(show_spinner="First run: generating demo data and training models (about 2 minutes)...")
def load_bundle() -> ModelBundle:
    """Load trained models; if missing (fresh clone), run the full pipeline once."""
    needs_data = not (GENERATED_DIR / "holdout.log").exists()
    if ModelBundle.exists(MODELS_DIR) and not needs_data:
        try:
            return ModelBundle.load(MODELS_DIR)
        except Exception:  # noqa: BLE001 - e.g. models saved by another library version
            pass
    from logwatch.cli import main

    if ModelBundle.exists(MODELS_DIR) and needs_data:
        main(["generate"])
        try:
            return ModelBundle.load(MODELS_DIR)
        except Exception:  # noqa: BLE001
            pass
    main(["pipeline"])
    return ModelBundle.load(MODELS_DIR)


@st.cache_data(show_spinner="Parsing logs...")
def parse_file(path: str) -> pd.DataFrame:
    return logs_to_frame(read_logs(path))


@st.cache_data(show_spinner="Parsing upload...")
def parse_upload(content: bytes) -> pd.DataFrame:
    return logs_to_frame(read_text(content.decode("utf-8", errors="replace")))


@st.cache_resource(show_spinner="Fitting models on this file (unsupervised mode)...")
def fit_on_file(key: str, _features: pd.DataFrame, quantile: float, persistence: int, strategy: str) -> ModelBundle:
    bundle = ModelBundle(ModelConfig(threshold_quantile=quantile, min_consecutive=persistence)).fit(_features, source=key)
    bundle.strategy = strategy
    return bundle


@st.cache_data(show_spinner="Running detectors...")
def run_detection(key: str, _bundle: ModelBundle, _features: pd.DataFrame, quantile: float, persistence: int, strategy: str) -> pd.DataFrame:
    _bundle.set_quantile(quantile)
    _bundle.config.min_consecutive = persistence
    return detect(_features, _bundle, strategy=strategy)


def severity_badge(level: str) -> str:
    colour = SEVERITY_COLOURS.get(level, "#6b7280")
    return f"<span style='background:{colour};color:white;padding:2px 8px;border-radius:4px;font-size:0.8em'>{level}</span>"


# --------------------------------------------------------------- sidebar --
base_bundle = load_bundle()
st.sidebar.title("📊 LogWatch")

sources = {}
for name, label in (("holdout", "Holdout day (synthetic, labelled)"), ("test", "Test day (synthetic, labelled)")):
    if (GENERATED_DIR / f"{name}.log").exists():
        sources[label] = GENERATED_DIR / f"{name}.log"
if (SAMPLE_DIR / "sample-application.log").exists():
    sources["Assignment sample log"] = SAMPLE_DIR / "sample-application.log"
sources["Upload a log file"] = None

choice = st.sidebar.radio("Log source", list(sources))
labels_path = None
if sources[choice] is None:
    upload = st.sidebar.file_uploader("Spring Boot text logs or JSON", type=["log", "txt", "json", "jsonl"])
    if upload is None:
        st.info("Upload a log file to analyse it.")
        st.stop()
    content = upload.getvalue()
    logs = parse_upload(content)
    source_key = "upload:" + hashlib.sha1(content).hexdigest()
else:
    path = sources[choice]
    logs = parse_file(str(path))
    source_key = str(path)
    candidate = path.with_name(path.stem + "_incidents.json")
    labels_path = candidate if candidate.exists() else None

if logs.empty:
    st.error("No parsable log lines found.")
    st.stop()

st.sidebar.markdown("### Detection settings")
tuned = base_bundle.selection or {}
QUANTILES = {"99.0%": 0.99, "99.5%": 0.995, "99.9%": 0.999}
default_q = float(tuned.get("quantile", base_bundle.config.threshold_quantile))
quantile_label = st.sidebar.select_slider(
    "Threshold percentile (higher = fewer alerts)",
    options=list(QUANTILES),
    value=next((k for k, v in QUANTILES.items() if v == default_q), "99.5%"),
)
quantile = QUANTILES[quantile_label]
persistence = st.sidebar.slider("Minutes above threshold before flagging", 1, 3, int(tuned.get("persist_min", base_bundle.config.min_consecutive)))
strategy_names = list(STRATEGIES)
default_strategy = base_bundle.strategy or "rules+lstm"
strategy = st.sidebar.selectbox("Detector combination", strategy_names, index=strategy_names.index(default_strategy), key="strategy")
cooldown = st.sidebar.slider("Alert cooldown (minutes)", 0, 60, 15)
if tuned:
    st.sidebar.caption(f"Defaults tuned on validation data: `{tuned.get('strategy')}`, {tuned.get('quantile'):.1%}, {tuned.get('persist_min')} min.")

services_in_file = sorted(logs["service"].unique())
pretrained = set(services_in_file).issubset(base_bundle.services)
features = build_features(logs, services=base_bundle.services if pretrained else None)
if pretrained:
    bundle = base_bundle
    mode = "Pre-trained baseline (3 days of normal traffic)"
else:
    bundle = fit_on_file(source_key, features, quantile, persistence, strategy)
    mode = "Unsupervised: models fitted on this file (services differ from the trained baseline)"
st.sidebar.markdown("### Model")
st.sidebar.caption(mode)

results = run_detection(f"{source_key}|{mode}", bundle, features, quantile, persistence, strategy)
incidents = group_incidents(results)
manager = alerts_from_results(results, AlertManager(notifiers=[], cooldown=timedelta(minutes=cooldown)), strategy)

# ----------------------------------------------------------------- header --
st.title("LogWatch: log monitoring and alerting")
st.caption(f"Source: **{choice}**, {logs['timestamp'].min():%Y-%m-%d %H:%M} to {logs['timestamp'].max():%Y-%m-%d %H:%M}. Strategy: `{strategy}`.")

tabs = st.tabs(["Overview", "Anomaly detection", "Incidents & root cause", "Alerts", "Log explorer", "Evaluation", "Live monitor"])

# --------------------------------------------------------------- overview --
with tabs[0]:
    c = st.columns(6)
    c[0].metric("Log lines", f"{len(logs):,}")
    c[1].metric("Errors", f"{(logs['level'].isin(['ERROR', 'FATAL'])).sum():,}")
    c[2].metric("Services", len(services_in_file))
    c[3].metric("Anomalous service-minutes", int(results["anomaly"].sum()))
    c[4].metric("Incidents", len(incidents))
    c[5].metric("Alerts sent", len(manager.sent), delta=f"{manager.suppressed} suppressed", delta_color="off")

    per_minute = logs.assign(minute=logs["timestamp"].dt.floor("min")).groupby(["minute", "level"]).size().reset_index(name="count")
    st.subheader("Log volume by level")
    st.altair_chart(
        alt.Chart(per_minute).mark_line(strokeWidth=1).encode(x="minute:T", y="count:Q", color="level:N", tooltip=["minute:T", "level:N", "count:Q"]).properties(height=260),
        width="stretch",
    )
    st.subheader("Error rate by service")
    st.altair_chart(
        alt.Chart(results).mark_line(strokeWidth=1).encode(x="timestamp:T", y=alt.Y("error_rate:Q", axis=alt.Axis(format="%")), color="service:N", tooltip=["timestamp:T", "service:N", alt.Tooltip("error_rate:Q", format=".1%")]).properties(height=260),
        width="stretch",
    )

# ------------------------------------------------------- anomaly detection --
with tabs[1]:
    st.markdown("Each cell is one service-minute. Coloured cells were flagged by the selected detector combination.")
    heat = results.assign(state=results["severity"].where(results["anomaly"], "normal"))
    st.altair_chart(
        alt.Chart(heat).mark_rect().encode(
            x=alt.X("timestamp:T", title=None),
            y=alt.Y("service:N", title=None),
            color=alt.Color("state:N", scale=alt.Scale(domain=["normal", "MEDIUM", "HIGH", "CRITICAL"], range=["#e5e7eb", "#facc15", "#f97316", "#dc2626"])),
            tooltip=["timestamp:T", "service:N", "state:N", "log_count:Q", "error_count:Q", alt.Tooltip("avg_response_time:Q", format=".0f")],
        ).properties(height=40 + 28 * len(services_in_file)),
        width="stretch",
    )

    left, right = st.columns([1, 3])
    service = left.selectbox("Service", services_in_file)
    metric = left.selectbox("Feature", ["log_count", "error_count", "error_rate", "avg_response_time", "p95_response_time"])
    detector_counts = pd.DataFrame({
        "detector": ["rules", "zscore", "iforest", "lstm", f"combined ({strategy})"],
        "flagged service-minutes": [int(results["rule_flag"].sum()), int(results["zscore_flag"].sum()), int(results["iforest_flag"].sum()), int(results["lstm_flag"].sum()), int(results["anomaly"].sum())],
    })
    left.dataframe(detector_counts, hide_index=True, width="stretch")
    one = results[results["service"] == service]
    line = alt.Chart(one).mark_line(strokeWidth=1, color="#64748b").encode(x="timestamp:T", y=f"{metric}:Q")
    points = alt.Chart(one[one["anomaly"]]).mark_circle(size=40, color="#dc2626").encode(x="timestamp:T", y=f"{metric}:Q", tooltip=["timestamp:T", f"{metric}:Q", "severity:N"])
    right.altair_chart((line + points).properties(height=300, title=f"{service}: {metric} (red = flagged)"), width="stretch")

    st.subheader("Flagged service-minutes")
    cols = ["timestamp", "service", "severity", "log_count", "error_count", "error_rate", "avg_response_time", "rule_flag", "zscore_ratio", "iforest_ratio", "lstm_ratio", "top_feature", "top_z"]
    st.dataframe(results.loc[results["anomaly"], cols].sort_values("timestamp"), hide_index=True, width="stretch")

# ------------------------------------------------------------- incidents --
with tabs[2]:
    st.markdown(
        "Flagged minutes less than 3 minutes apart are grouped into one incident. The probable root cause is the service "
        "that became anomalous **first** (ties: highest score); the others are usually its callers reacting to it."
    )
    if not incidents:
        st.success("No incidents detected.")
    for inc in incidents:
        with st.expander(f"{inc['incident']}  {inc['start']:%H:%M}-{inc['end']:%H:%M}  ·  root cause: {inc['root_service']}  ·  {inc['severity']}"):
            st.markdown(severity_badge(inc["severity"]) + f"&nbsp; **Symptom:** {inc['symptom']}", unsafe_allow_html=True)
            onset = pd.DataFrame([{"service": s, "first anomalous minute": t} for s, t in inc["onsets"].items()])
            st.dataframe(onset, hide_index=True)
            st.caption(f"Rules fired: {', '.join(inc['rules']) or 'none'} · models fired: {', '.join(inc['detectors']) or 'none'} · {inc['duration_min']} min")

# ---------------------------------------------------------------- alerts --
with tabs[3]:
    st.markdown(f"Alerts after de-duplication: one alert per (alert type, service) per {cooldown} min, unless severity escalates.")
    c1, c2, c3 = st.columns(3)
    c1.metric("Sent", len(manager.sent))
    c2.metric("Suppressed duplicates", manager.suppressed)
    c3.metric("Critical", sum(a.severity == "CRITICAL" for a in manager.sent))
    for alert in sorted(manager.sent, key=lambda a: (a.timestamp, -severity_rank(a.severity))):
        root = alert.details.get("root_cause")
        root_text = f" · probable root cause **{root}**" if root and root != alert.service else ""
        st.markdown(
            f"{severity_badge(alert.severity)} &nbsp; `{alert.timestamp:%m-%d %H:%M}` **{alert.alert_name}** on **{alert.service}**: {alert.reason}{root_text}",
            unsafe_allow_html=True,
        )

# ------------------------------------------------------------ log explorer --
with tabs[4]:
    with st.form("filters"):
        f1, f2 = st.columns(2)
        level = f1.multiselect("Level", sorted(logs["level"].unique()), key="f_level")
        svc = f1.multiselect("Service", services_in_file, key="f_service")
        keyword = f1.text_input("Message contains", key="f_keyword")
        start_default, end_default = logs["timestamp"].min().to_pydatetime(), logs["timestamp"].max().to_pydatetime()
        window = f2.slider("Time window", min_value=start_default, max_value=end_default, value=(start_default, end_default), format="MM-DD HH:mm", key="f_window")
        regex = f2.checkbox("Keyword is a regular expression", key="f_regex")
        b1, b2, _ = st.columns([1, 1, 6])
        b1.form_submit_button("Apply")
        reset = b2.form_submit_button("Reset")
    if reset:
        for k in ("f_level", "f_service", "f_keyword", "f_window", "f_regex"):
            st.session_state.pop(k, None)
        st.rerun()

    view = logs[(logs["timestamp"] >= pd.Timestamp(window[0])) & (logs["timestamp"] <= pd.Timestamp(window[1]))]
    if level:
        view = view[view["level"].isin(level)]
    if svc:
        view = view[view["service"].isin(svc)]
    if keyword:
        try:
            view = view[view["message"].str.contains(keyword, case=False, regex=regex)]
        except Exception as exc:  # noqa: BLE001 - invalid regex typed by the user
            st.error(f"Invalid regular expression: {exc}")
    st.write(f"{len(view):,} matching lines (showing up to 2,000)")
    st.dataframe(view.head(2000), hide_index=True, width="stretch")
    st.download_button("Download matches as CSV", view.to_csv(index=False), "filtered_logs.csv", "text/csv")

# -------------------------------------------------------------- evaluation --
with tabs[5]:
    if labels_path is None:
        st.info("This source has no ground-truth labels. Pick a synthetic day to see precision / recall against injected incidents.")
    else:
        truth = load_incidents(labels_path)
        report = evaluate(results, truth)
        st.markdown(f"Ground truth: **{len(truth)} injected incidents** ({', '.join(sorted({i['type'] for i in truth}))}).")
        st.dataframe(summary_table(report), hide_index=True, width="stretch")
        st.caption("Window level: each service-minute is one sample. Incident recall: share of incidents flagged at least once. False alarms: flagged episodes overlapping no incident.")
        by_type = pd.DataFrame({s: m["recall_by_type"] for s, m in report.items()}).T
        st.subheader("Incident recall by type")
        st.dataframe(by_type.style.format("{:.0%}"), width="stretch")
        st.subheader(f"Per incident ({strategy})")
        st.dataframe(pd.DataFrame(report[strategy]["per_incident"]), hide_index=True, width="stretch")
    grid = REPORTS_DIR / "validation_grid.md"
    if grid.exists():
        with st.expander("How the default settings were chosen (validation grid)"):
            st.markdown(grid.read_text(encoding="utf-8"))

# ------------------------------------------------------------------ live --
with tabs[6]:
    st.markdown(
        "Start the real-time monitor in another terminal, then replay logs into it:\n\n"
        "```bash\npython -m logwatch monitor --file data/live/app.log\n"
        "python -m logwatch replay --log data/generated/holdout.log --to-file data/live/app.log --speed 120\n```\n"
        "or run the Kafka stack with `docker compose up`. Alerts appear below as they are sent."
    )

    @st.fragment(run_every=5)
    def live_feed() -> None:
        if not LIVE_ALERTS.exists():
            st.info(f"No live alerts yet (watching {LIVE_ALERTS}).")
            return
        rows = [json.loads(line) for line in LIVE_ALERTS.read_text(encoding="utf-8").splitlines()[-200:] if line.strip()]
        st.caption(f"{len(rows)} most recent alerts, refreshed every 5 s")
        for a in reversed(rows[-50:]):
            st.markdown(f"{severity_badge(a['severity'])} &nbsp; `{a['timestamp'][5:16]}` **{a['alert_name']}** on **{a['service']}**: {a['reason']}", unsafe_allow_html=True)

    live_feed()
