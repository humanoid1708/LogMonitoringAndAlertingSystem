from collections import Counter

from logwatch.features import build_features
from logwatch.ingestion import iter_records
from logwatch.simulator import INCIDENT_TYPES, SERVICES, callers_of, generate_logs, label_features, load_incidents, save_incidents
from tests.conftest import START


def test_generation_is_deterministic():
    a, inc_a = generate_logs(START, 120, incidents=2, seed=9)
    b, inc_b = generate_logs(START, 120, incidents=2, seed=9)
    assert a == b and inc_a == inc_b


def test_every_incident_type_is_injected():
    _, incidents = generate_logs(START, 1440, incidents=12, seed=1)
    assert Counter(i["type"] for i in incidents) == {t: 2 for t in INCIDENT_TYPES}


def test_silence_really_removes_logs():
    lines, incidents = generate_logs(START, 1440, incidents=12, seed=1)
    silence = next(i for i in incidents if i["type"] == "silence")
    features = build_features(list(iter_records(lines)), services=list(SERVICES))
    labelled = label_features(features, [silence])
    assert (labelled.loc[labelled["is_anomaly"], "log_count"] == 0).all()


def test_cascade_hits_callers_later():
    _, incidents = generate_logs(START, 1440, incidents=12, seed=1)
    cascade = next(i for i in incidents if i["type"] == "cascade")
    root = cascade["affected"][0]
    assert root["service"] == cascade["root_service"]
    downstream = cascade["affected"][1:]
    assert downstream and all(d["start"] > root["start"] for d in downstream)
    assert {d["service"] for d in downstream} >= set(callers_of(root["service"]))


def test_incident_labels_round_trip(tmp_path):
    _, incidents = generate_logs(START, 600, incidents=3, seed=2)
    path = tmp_path / "inc.json"
    save_incidents(path, incidents)
    assert load_incidents(path) == incidents
