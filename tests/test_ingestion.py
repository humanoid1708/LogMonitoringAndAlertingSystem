from datetime import datetime

from logwatch.config import SAMPLE_DIR
from logwatch.ingestion import LineParser, iter_records, parse_timestamp, read_logs, read_text


def test_parses_spring_boot_line():
    line = "2026-02-19 19:06:35.430  WARN 10000 --- [nio-8080-exec-17] c.n.p.service.MeshDataService      : Slow call duration=250ms"
    record = LineParser().feed(line)
    assert record["timestamp"] == datetime(2026, 2, 19, 19, 6, 35, 430000)
    assert record["level"] == "WARN"
    assert record["service"] == "MeshDataService"
    assert record["logger"] == "c.n.p.service.MeshDataService"
    assert record["message"] == "Slow call duration=250ms"
    assert record["response_time"] == 250.0


def test_missing_latency_is_none_not_zero():
    record = LineParser().feed("2026-02-19 19:06:35.430 INFO 1 --- [main] a.b.Svc : no timing here")
    assert record["response_time"] is None


def test_stack_trace_lines_are_appended_to_previous_record():
    lines = [
        "2026-03-01 10:00:00.000 ERROR 1 --- [main] a.b.PaymentService : Request failed",
        "java.net.SocketTimeoutException: Read timed out",
        "\tat com.demo.Client.call(Client.java:10)",
        "2026-03-01 10:00:01.000 INFO 1 --- [main] a.b.PaymentService : ok",
    ]
    parser = LineParser()
    records = list(iter_records(lines, parser))
    assert len(records) == 2
    assert "Read timed out" in records[0]["message"]
    assert parser.stats.continuation == 2


def test_unparsable_leading_lines_are_counted():
    parser = LineParser()
    assert list(iter_records(["garbage", "more garbage"], parser)) == []
    assert parser.stats.skipped == 2


def test_json_lines_and_iso_z_timestamps():
    line = '{"timestamp": "2026-02-19T10:15:30Z", "level": "warning", "service_name": "Auth", "message": "x", "response_time": 12}'
    record = LineParser().feed(line)
    assert record["timestamp"] == datetime(2026, 2, 19, 10, 15, 30)
    assert record["level"] == "WARN"
    assert record["service"] == "Auth"
    assert record["response_time"] == 12.0


def test_epoch_timestamp():
    assert parse_timestamp(0) == datetime.fromtimestamp(0)


def test_json_array_fixture(fixtures_dir):
    records = read_logs(fixtures_dir / "sample_logs.json")
    assert len(records) == 10
    assert {r["service"] for r in records} >= {"AuthController", "PaymentService"}


def test_spring_fixture_with_single_space_separator(fixtures_dir):
    records = read_logs(fixtures_dir / "spring_sample.log")
    assert len(records) == 20
    assert records[7]["response_time"] == 1450.0


def test_original_assignment_sample_parses_completely():
    parser = LineParser()
    records = read_logs(SAMPLE_DIR / "sample-application.log", parser)
    assert len(records) == 2000
    assert parser.stats.skipped == 0


def test_read_text_accepts_json_array():
    assert len(read_text('[{"timestamp": "2026-01-01T00:00:00", "level": "INFO", "service": "A", "message": "m"}]')) == 1
