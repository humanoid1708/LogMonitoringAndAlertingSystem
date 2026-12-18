# LogWatch: Log Monitoring & Alerting

[![CI](https://github.com/humanoid1708/LogMonitoringAndAlertingSystem/actions/workflows/ci.yml/badge.svg)](https://github.com/humanoid1708/LogMonitoringAndAlertingSystem/actions/workflows/ci.yml)

LogWatch ingests application logs (Spring Boot text format or JSON), turns them into per-service, per-minute
metrics and detects incidents with a layered engine: heuristic rules, a seasonal z-score baseline, an
Isolation Forest and an LSTM autoencoder. Detections are grouped into incidents with a probable root cause,
de-duplicated and delivered to Slack, email or the dashboard. It runs in batch over a file or in real time
over a growing log file or a Kafka topic.

Every detector is measured against labelled, injected faults, and the default configuration was chosen on
a validation day and reported on a separate holdout day.

## Results (holdout day, never used for any decision)

18 injected incidents across 6 microservices: error bursts, latency spikes, gradual latency drift, service
silence, traffic surges and cascading failures.

| Detector combination | Precision | Recall | F1 | Incidents caught | Mean delay | False alarms / day |
|---|---:|---:|---:|---:|---:|---:|
| Rules only | 0.82 | 0.35 | 0.49 | 61 % | 2.3 min | 1 |
| Isolation Forest only | 1.00 | 0.41 | 0.59 | 89 % | 3.4 min | 0 |
| LSTM autoencoder only | 0.86 | 0.58 | 0.69 | 94 % | 3.9 min | 7 |
| Seasonal z-score only | 0.99 | 0.61 | 0.75 | 94 % | 2.5 min | 1 |
| **Rules + z-score (selected default)** | **0.89** | **0.69** | **0.78** | **94 % (17/18)** | **2.1 min** | **2** |
| Rules + LSTM | 0.83 | 0.68 | 0.75 | 100 % | 3.6 min | 8 |
| Rules + Isolation Forest + LSTM | 0.83 | 0.70 | 0.76 | 100 % | 3.2 min | 8 |

Precision, recall and F1 are computed per (minute, service) window. Root-cause ranking named the right
service for 16 of the 17 detected incidents. Full reports: [reports/](reports/).

What the numbers say:
- **Rules and models are complementary.** Rules alone miss every latency problem; the models alone miss
  most service-silence incidents, which the silence rule catches.
- **A simple, well-engineered baseline is hard to beat.** With per-service, per-hour standardisation, the
  z-score detector beat the Isolation Forest and the LSTM on F1 for this data.
- **The LSTM buys recall with noise.** Every combination that adds the LSTM to the rules caught all 18
  incidents, including the gradual drift the default missed, but with 8-9 false alarms per day instead
  of 2. The validation rule (at most 5 per day) therefore chose rules + z-score.
- **Caveat:** the data is synthetic. The numbers show the pipeline and the methodology work; they are not
  a claim about production traffic.

## Architecture

```mermaid
flowchart LR
    A[Log file / Kafka topic] --> B[LineParser<br/>Spring Boot + JSON,<br/>stack traces]
    B --> C[Feature builder<br/>per service per minute,<br/>zero-filled]
    C --> D[Seasonal scaler<br/>z-scores per service and hour]
    C --> R[Rules<br/>error spike, keyword spike, silence]
    D --> Z[z-score]
    D --> I[Isolation Forest]
    D --> L[LSTM autoencoder]
    R & Z & I & L --> E[Ensemble + 2-minute persistence]
    E --> F[Incidents & root cause<br/>earliest-onset ranking]
    F --> G[AlertManager<br/>dedup, cooldown, escalation]
    G --> H[Slack / email / console / JSONL]
    G --> S[Streamlit dashboard]
```

| Stage | Module | Key decisions |
|---|---|---|
| Ingestion | [logwatch/ingestion.py](logwatch/ingestion.py) | One stateful parser for batch and streaming; stack-trace lines are attached to their record; missing latency is `None`, not `0`. |
| Features | [logwatch/features.py](logwatch/features.py) | Every service gets a row for every minute, so a crashed service shows up as zeros instead of disappearing. |
| Scaling | [logwatch/scaling.py](logwatch/scaling.py) | Mean/std per (service, hour of day) with std floors; fallback to per-service, then global, statistics. |
| Rules | [logwatch/rules.py](logwatch/rules.py) | Rolling windows over the feature grid; error spike needs both a count and a rate. |
| Models | [logwatch/models.py](logwatch/models.py) | Fit on the first 2 baseline days, thresholds from the 99th-99.9th percentile of scores on the held-out 3rd day; LSTM trained with early stopping. |
| Pipeline | [logwatch/pipeline.py](logwatch/pipeline.py) | One `detect()` used by evaluation, dashboard and streaming, so there is no train/serve skew. |
| Root cause | [logwatch/root_cause.py](logwatch/root_cause.py) | The service that became anomalous first is the candidate; the symptom is the largest deviation. |
| Alerting | [logwatch/alerting.py](logwatch/alerting.py) | Dedup key (alert, service), cooldown in event time, escalation bypasses cooldown, a failing notifier never stops the pipeline. |
| Streaming | [logwatch/streaming.py](logwatch/streaming.py) | Event-time minutes closed by a watermark with 10 s allowed lateness; late records are counted and dropped. |
| Evaluation | [logwatch/evaluation.py](logwatch/evaluation.py) | Window-level P/R/F1, incident recall, detection delay, false-alarm episodes per day, root-cause accuracy. |
| Simulator | [logwatch/simulator.py](logwatch/simulator.py) | Seeded traffic with a daily cycle, a nightly batch job and 6 incident types, written with JSON labels. |

## Quick start

```bash
pip install -r requirements.txt     # for a CPU-only torch: pip install torch --index-url https://download.pytorch.org/whl/cpu
python -m logwatch pipeline          # generate data -> train -> tune on val -> evaluate val/test/holdout (~2 min)
streamlit run app.py                 # dashboard at http://localhost:8501
```

Trained models are committed in `models/`, so the dashboard works right after `python -m logwatch generate`.
If they are missing, the dashboard runs the pipeline on first start.

### Command line

```bash
python -m logwatch generate                      # train (3 normal days), val, test, holdout logs + labels
python -m logwatch train --demo-services         # fit scaler, Isolation Forest, LSTM; calibrate thresholds
python -m logwatch tune                          # choose threshold / persistence / combination on val
python -m logwatch evaluate --log data/generated/holdout.log --name holdout
python -m logwatch analyze path/to/any.log       # batch alerts for any file (fits on the file if services are new)
```

### Real time

```bash
# terminal 1: follow a file (or --kafka-topic app-logs --bootstrap localhost:9092)
python -m logwatch monitor --file data/live/app.log
# terminal 2: replay a day of logs into it at 120x speed
python -m logwatch replay --log data/generated/holdout.log --to-file data/live/app.log --speed 120
```

The full Kafka stack (broker, producer, monitor, dashboard) runs with:

```bash
docker compose up --build      # then open the "Live monitor" tab at http://localhost:8501
```

Slack and email delivery are switched on by environment variables; see [.env.example](.env.example).

## Methodology

1. **Data.** The original assignment shipped 30 minutes of randomly generated logs with no ground truth,
   so nothing could be measured. The simulator generates realistic traffic for 6 services with a call graph
   (Gateway → Auth/Order → Payment/Inventory → Database) and injects 18 incidents per evaluation day.
2. **Splits.** 3 normal days for training (2 to fit, 1 to calibrate thresholds), a validation day for
   choosing settings, a test day used during development, and a holdout day generated after the last design
   change. Only holdout numbers are reported above.
3. **Selection rule** ([reports/validation_grid.md](reports/validation_grid.md)): among combinations that
   keep the rule layer, catch every validation incident with at most 5 false alarms per day, then maximise
   F1. Result: rules + z-score, 99th percentile, 2-minute persistence.
4. **Why thresholds come from held-out data.** A model scores its own training data lower than new data,
   so percentiles of training scores give thresholds that are too tight and produce extra false alarms
   (the LSTM, which fits its training data most closely, suffered most).

## Known limitations

- Synthetic data: real logs have messier formats, more services and labels that are rarely available.
- Root cause is earliest-onset correlation, not causality; a service dependency graph would improve it.
- One model for all services and a single Kafka partition; scaling out would partition by service.
- The std floors that prevent false alarms also hide small absolute changes on very fast services (the
  one missed holdout incident was a latency drift on an 8 ms database client).
- Baselines are static after training; production use would need periodic retraining or online updates.

## Project layout

```
app.py                  Streamlit dashboard
logwatch/               package: ingestion, features, scaling, rules, models, pipeline,
                        root_cause, alerting, streaming, evaluation, simulator, cli
models/                 trained bundle (scaler, Isolation Forest, LSTM, thresholds, tuned selection)
reports/                validation grid and evaluation reports (val / test / holdout)
data/sample/            original assignment sample log
tests/                  pytest suite (54 tests)
Dockerfile, docker-compose.yml, .github/workflows/ci.yml
```

## Credits

Started as a five-person team assignment in February 2026 (ingestion, rules, first ML/DL prototypes and
the first dashboard; see the commit history for contributors). Version 2 reworked it into the package
above: trained and evaluated models, seasonal baselines, real-time streaming, alert delivery, tests and
deployment.
