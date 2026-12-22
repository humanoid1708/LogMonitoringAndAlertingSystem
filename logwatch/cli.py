"""Command line entry point: python -m logwatch <command> --help"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from .config import GENERATED_DIR, MODELS_DIR, REPORTS_DIR, ROOT_DIR, ModelConfig

TRAIN_START = datetime(2026, 3, 1)
TRAIN_DAYS = 3
VAL_START = TRAIN_START + timedelta(days=TRAIN_DAYS)
TEST_START = VAL_START + timedelta(days=1)
HOLDOUT_START = TEST_START + timedelta(days=1)
# val      selects thresholds / strategy (logwatch tune)
# test     development test set; it was looked at while designing, so it is not a clean estimate
# holdout  generated after all design decisions and never used for any of them: the number to quote
SEEDS = {"train": 11, "val": 22, "test": 33, "holdout": 44}
INCIDENTS_PER_DAY = 18


def display_path(path) -> str:
    """Repo-relative path for reports and model metadata (no machine-specific prefixes)."""
    path = Path(path).resolve()
    try:
        return path.relative_to(ROOT_DIR).as_posix()
    except ValueError:
        return path.name


def load_features(path: Path, services=None):
    from .features import build_features
    from .ingestion import read_logs

    logs = read_logs(path)
    if not logs:
        raise SystemExit(f"no parsable log lines in {path}")
    return build_features(logs, services=services)


# ---------------------------------------------------------------- commands --
def cmd_generate(args) -> None:
    from .simulator import generate_logs, write_dataset

    out = Path(args.out)
    plan = [
        ("train", TRAIN_START, TRAIN_DAYS, 0),
        ("val", VAL_START, 1, INCIDENTS_PER_DAY),
        ("test", TEST_START, 1, INCIDENTS_PER_DAY),
        ("holdout", HOLDOUT_START, 1, INCIDENTS_PER_DAY),
    ]
    for name, start, days, incidents in plan:
        lines, labels = generate_logs(start, days * 1440, incidents=incidents * days, seed=SEEDS[name] + args.seed_offset)
        write_dataset(out / f"{name}.log", lines, labels if incidents else None)
        print(f"{name:7s}: {len(lines):>7,} lines, {len(labels):>2} incidents -> {display_path(out / (name + '.log'))}")


def cmd_train(args) -> None:
    from .models import ModelBundle
    from .simulator import SERVICES

    t0 = time.time()
    features = load_features(Path(args.log), services=list(SERVICES) if args.demo_services else None)
    bundle = ModelBundle(ModelConfig(threshold_quantile=args.quantile, min_consecutive=args.min_consecutive)).fit(features, source=display_path(args.log))
    bundle.save(args.models)
    print(f"trained on {len(features):,} rows in {time.time() - t0:.0f}s -> {args.models}")
    print("thresholds:", {k: round(v, 4) for k, v in bundle.thresholds.items()})
    print("details:", bundle.trained_on)


def _evaluate(log_path: Path, labels_path: Path, models: Path):
    from .models import ModelBundle
    from .pipeline import detect
    from .simulator import load_incidents

    bundle = ModelBundle.load(models)
    features = load_features(log_path, services=bundle.services)
    return bundle, features, detect(features, bundle), load_incidents(labels_path)


def cmd_evaluate(args) -> None:
    from .evaluation import evaluate, summary_table
    from .streaming import resolve_strategy

    log_path = Path(args.log)
    labels = Path(args.labels) if args.labels else log_path.with_name(log_path.stem + "_incidents.json")
    bundle, features, results, incidents = _evaluate(log_path, labels, Path(args.models))
    report = evaluate(results, incidents)
    table = summary_table(report)
    print(table.to_string(index=False))
    write_report(Path(args.out), args.name, report, table, incidents, bundle, resolve_strategy(None, bundle))


def cmd_tune(args) -> None:
    """Grid over threshold quantile and persistence on the validation day."""
    from .evaluation import evaluate, summary_table
    from .pipeline import detect

    log_path = Path(args.log)
    labels = log_path.with_name(log_path.stem + "_incidents.json")
    bundle, features, _, incidents = _evaluate(log_path, labels, Path(args.models))
    rows = []
    for q in (0.99, 0.995, 0.999):
        for k in (1, 2, 3):
            bundle.set_quantile(q)
            bundle.config.min_consecutive = k
            table = summary_table(evaluate(detect(features, bundle), incidents))
            table.insert(0, "persist_min", k)
            table.insert(0, "quantile", q)
            rows.append(table)
    grid = pd.concat(rows, ignore_index=True)

    # Rules-first architecture: the rule layer is always on (explainable, catches
    # known failure modes such as silence); tuning chooses which models to add.
    candidates = grid if args.allow_ml_only else grid[grid["strategy"].str.startswith("rules")]
    eligible = candidates[(candidates["incident_recall"] >= 1.0) & (candidates["false_alarms_per_day"] <= args.max_false_alarms)]
    pool = eligible if not eligible.empty else candidates
    best = pool.sort_values(["f1", "false_alarms_per_day"], ascending=[False, True]).iloc[0]

    bundle.set_quantile(float(best["quantile"]))
    bundle.config.min_consecutive = int(best["persist_min"])
    bundle.strategy = str(best["strategy"])
    bundle.selection = {
        "strategy": bundle.strategy,
        "quantile": float(best["quantile"]),
        "persist_min": int(best["persist_min"]),
        "selected_on": display_path(log_path),
        "rule": f"strategy includes rules; incident_recall == 1.0 and false_alarms_per_day <= {args.max_false_alarms}; then max F1",
        "validation_metrics": {k: (None if pd.isna(v) else float(v)) for k, v in best.items() if k not in ("strategy",)},
    }
    bundle.save(args.models)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    grid.to_csv(out / "validation_grid.csv", index=False)
    lines = [
        "# Validation grid (selection data, not the test set)",
        "",
        f"Rule: among strategies that include the rule layer{' (or any, --allow-ml-only)' if args.allow_ml_only else ''}, "
        f"catch every incident (incident recall = 1.0), at most {args.max_false_alarms} false alarms/day, then highest window F1.",
        "",
        f"**Selected:** quantile={best['quantile']}, persist={int(best['persist_min'])} min, strategy=`{best['strategy']}` "
        f"(F1 {best['f1']}, incident recall {best['incident_recall']}, {best['false_alarms_per_day']} false alarms/day)",
        "",
        grid.to_markdown(index=False),
    ]
    (out / "validation_grid.md").write_text("\n".join(lines), encoding="utf-8")
    print(grid.to_string(index=False))
    print("\nselected:", dict(best))


def write_report(out: Path, name: str, report: dict, table: pd.DataFrame, incidents: list, bundle, strategy: str) -> None:
    out.mkdir(parents=True, exist_ok=True)
    serialisable = json.loads(json.dumps(report, default=str))
    (out / f"evaluation_{name}.json").write_text(json.dumps(serialisable, indent=2), encoding="utf-8")

    chosen = report[strategy]
    types = sorted({t for m in report.values() for t in m["recall_by_type"]})
    by_type = pd.DataFrame(
        [{"strategy": s, **{t: round(m["recall_by_type"].get(t, 0.0), 2) for t in types}} for s, m in report.items()]
    )
    per_incident = pd.DataFrame(chosen["per_incident"])
    lines = [
        f"# Evaluation on `{name}`",
        "",
        f"{len(incidents)} injected incidents. Models trained on `{bundle.trained_on.get('source', '')}` "
        f"(thresholds at the {bundle.config.threshold_quantile:.1%} quantile of held-out baseline scores, "
        f"{bundle.config.min_consecutive}-minute persistence). Default strategy: `{strategy}`.",
        "",
        "## Summary",
        "",
        table.to_markdown(index=False),
        "",
        "Window level = every (minute, service) row is one sample. Incident recall = share of incidents with at least",
        "one flagged row. Delay = minutes from incident start to first flag. False alarms = flagged episodes that",
        "overlap no incident, per day.",
        "",
        "## Incident recall by type",
        "",
        by_type.to_markdown(index=False),
        "",
        f"## Incidents ({strategy})",
        "",
        per_incident.to_markdown(index=False),
    ]
    (out / f"evaluation_{name}.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"report -> {display_path(out / f'evaluation_{name}.md')}")


def cmd_analyze(args) -> None:
    from .alerting import AlertManager, ConsoleNotifier
    from .models import ModelBundle
    from .pipeline import detect
    from .root_cause import group_incidents
    from .streaming import alerts_from_results

    bundle = ModelBundle.load(args.models)
    features = load_features(Path(args.log), services=None)
    if not set(features["service"]).issubset(bundle.services) or args.fit_on_file:
        print("services differ from the trained baseline - fitting models on this file (unsupervised mode)")
        strategy, selection = bundle.strategy, bundle.selection
        bundle = ModelBundle(ModelConfig(threshold_quantile=bundle.config.threshold_quantile, min_consecutive=bundle.config.min_consecutive)).fit(features, source=display_path(args.log))
        bundle.strategy, bundle.selection = strategy, selection
    results = detect(features, bundle)
    from .streaming import resolve_strategy

    manager = alerts_from_results(results, AlertManager([ConsoleNotifier()], timedelta(minutes=args.cooldown)), resolve_strategy(None, bundle))
    print(f"\n{len(manager.sent)} alerts sent, {manager.suppressed} duplicates suppressed")
    for inc in group_incidents(results):
        print(f"{inc['incident']} {inc['start']:%H:%M}-{inc['end']:%H:%M} root={inc['root_service']} ({inc['symptom']}) services={inc['services']}")


def cmd_monitor(args) -> None:
    from .alerting import AlertManager, notifiers_from_env
    from .models import ModelBundle
    from .streaming import StreamingMonitor, follow_file, kafka_lines

    bundle = ModelBundle.load(args.models)
    manager = AlertManager(notifiers_from_env(args.history), cooldown=timedelta(minutes=args.cooldown))
    monitor = StreamingMonitor(bundle, manager)
    if args.kafka_topic:
        source = kafka_lines(args.kafka_topic, args.bootstrap, from_beginning=args.from_start)
        print(f"consuming kafka topic {args.kafka_topic} @ {args.bootstrap}")
    else:
        source = follow_file(args.file, from_start=args.from_start)
        print(f"following {args.file}")
    try:
        for line in source:
            monitor.process_line(line)
    except KeyboardInterrupt:
        pass
    finally:
        monitor.flush()
        print(json.dumps(monitor.stats(), indent=2))


def cmd_replay(args) -> None:
    """Write a log file's lines to a file or Kafka topic at N x real time."""
    from .ingestion import LineParser

    lines = Path(args.log).read_text(encoding="utf-8").splitlines()
    parser = LineParser()
    sink_file = producer = None
    if args.kafka_topic:
        from kafka import KafkaProducer

        for attempt in range(30):  # broker may still be starting (docker compose)
            try:
                producer = KafkaProducer(bootstrap_servers=args.bootstrap.split(","), linger_ms=20)
                break
            except Exception as exc:  # noqa: BLE001
                print(f"waiting for kafka ({exc})")
                time.sleep(2)
        if producer is None:
            raise SystemExit("kafka not reachable")
    else:
        Path(args.to_file).parent.mkdir(parents=True, exist_ok=True)
        sink_file = open(args.to_file, "a", encoding="utf-8")

    previous = None
    sent = 0
    try:
        for line in lines[: args.limit or None]:
            record = parser.feed(line)
            if record is not None and previous is not None and args.speed > 0:
                gap = (record["timestamp"] - previous).total_seconds() / args.speed
                if gap > 0:
                    time.sleep(min(gap, 5.0))
            if record is not None:
                previous = record["timestamp"]
            if producer:
                producer.send(args.kafka_topic, value=line.encode("utf-8"))
            else:
                sink_file.write(line + "\n")
                sink_file.flush()
            sent += 1
    finally:
        if producer:
            producer.flush()
            producer.close()
        if sink_file:
            sink_file.close()
    print(f"replayed {sent:,} lines")


def cmd_pipeline(args) -> None:
    gen = argparse.Namespace(out=args.data, seed_offset=0)
    cmd_generate(gen)
    data = Path(args.data)
    cmd_train(argparse.Namespace(log=data / "train.log", models=args.models, quantile=0.995, min_consecutive=2, demo_services=True))
    cmd_tune(argparse.Namespace(log=data / "val.log", models=args.models, out=args.out, max_false_alarms=5, allow_ml_only=False))
    for name in ("val", "test", "holdout"):
        cmd_evaluate(argparse.Namespace(log=data / f"{name}.log", labels=None, models=args.models, out=args.out, name=name))


# ------------------------------------------------------------------ parser --
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="logwatch", description="Log monitoring and alerting")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("generate", help="generate synthetic train/val/test logs with labelled incidents")
    p.add_argument("--out", default=str(GENERATED_DIR))
    p.add_argument("--seed-offset", type=int, default=0)
    p.set_defaults(func=cmd_generate)

    p = sub.add_parser("train", help="train scaler, Isolation Forest and LSTM autoencoder on normal logs")
    p.add_argument("--log", default=str(GENERATED_DIR / "train.log"))
    p.add_argument("--models", default=str(MODELS_DIR))
    p.add_argument("--quantile", type=float, default=0.995)
    p.add_argument("--min-consecutive", type=int, default=2)
    p.add_argument("--demo-services", action="store_true", help="include all simulator services even if absent")
    p.set_defaults(func=cmd_train)

    p = sub.add_parser("tune", help="grid-search threshold quantile / persistence on the validation day")
    p.add_argument("--log", default=str(GENERATED_DIR / "val.log"))
    p.add_argument("--models", default=str(MODELS_DIR))
    p.add_argument("--out", default=str(REPORTS_DIR))
    p.add_argument("--max-false-alarms", type=float, default=5)
    p.add_argument("--allow-ml-only", action="store_true", help="also consider strategies without the rule layer")
    p.set_defaults(func=cmd_tune)

    p = sub.add_parser("evaluate", help="precision / recall / delay against labelled incidents")
    p.add_argument("--log", default=str(GENERATED_DIR / "test.log"))
    p.add_argument("--labels", default=None)
    p.add_argument("--models", default=str(MODELS_DIR))
    p.add_argument("--out", default=str(REPORTS_DIR))
    p.add_argument("--name", default="test")
    p.set_defaults(func=cmd_evaluate)

    p = sub.add_parser("analyze", help="batch-analyse any log file and print alerts")
    p.add_argument("log")
    p.add_argument("--models", default=str(MODELS_DIR))
    p.add_argument("--cooldown", type=int, default=15)
    p.add_argument("--fit-on-file", action="store_true")
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("monitor", help="real-time monitoring of a log file or Kafka topic")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--file")
    src.add_argument("--kafka-topic")
    p.add_argument("--bootstrap", default="localhost:9092")
    p.add_argument("--from-start", action="store_true")
    p.add_argument("--models", default=str(MODELS_DIR))
    p.add_argument("--history", default=str(REPORTS_DIR / "live_alerts.jsonl"))
    p.add_argument("--cooldown", type=int, default=15)
    p.set_defaults(func=cmd_monitor)

    p = sub.add_parser("replay", help="replay a log file into a file or Kafka topic at N x speed")
    p.add_argument("--log", default=str(GENERATED_DIR / "test.log"))
    dst = p.add_mutually_exclusive_group(required=True)
    dst.add_argument("--to-file")
    dst.add_argument("--kafka-topic")
    p.add_argument("--bootstrap", default="localhost:9092")
    p.add_argument("--speed", type=float, default=60.0, help="60 = one hour of logs per minute; 0 = as fast as possible")
    p.add_argument("--limit", type=int, default=0)
    p.set_defaults(func=cmd_replay)

    p = sub.add_parser("pipeline", help="generate -> train -> tune (val) -> evaluate (val, test, holdout)")
    p.add_argument("--data", default=str(GENERATED_DIR))
    p.add_argument("--models", default=str(MODELS_DIR))
    p.add_argument("--out", default=str(REPORTS_DIR))
    p.set_defaults(func=cmd_pipeline)
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main(sys.argv[1:])
