import json
from datetime import datetime, timedelta

from logwatch.alerting import (
    Alert,
    AlertManager,
    EmailNotifier,
    JsonlNotifier,
    Notifier,
    SlackNotifier,
    notifiers_from_env,
)

T0 = datetime(2026, 3, 1, 10, 0)


def alert(minute=0, severity="HIGH", name="Error Spike", service="PaymentService"):
    return Alert(name, service, severity, "reason", T0 + timedelta(minutes=minute), "rule", {"root_cause": "DatabaseClient"})


class Recorder(Notifier):
    name = "recorder"

    def __init__(self):
        self.received = []

    def send(self, a):
        self.received.append(a)


class Broken(Notifier):
    name = "broken"

    def send(self, a):
        raise ConnectionError("slack is down")


def test_duplicates_within_cooldown_are_suppressed():
    rec = Recorder()
    manager = AlertManager([rec], cooldown=timedelta(minutes=15))
    results = [manager.submit(alert(m)) for m in range(10)]
    assert results == [True] + [False] * 9
    assert manager.suppressed == 9 and len(rec.received) == 1


def test_alert_repeats_after_cooldown():
    manager = AlertManager([Recorder()], cooldown=timedelta(minutes=15))
    assert manager.submit(alert(0))
    assert not manager.submit(alert(14))
    assert manager.submit(alert(15))


def test_escalation_bypasses_cooldown():
    manager = AlertManager([Recorder()], cooldown=timedelta(minutes=15))
    assert manager.submit(alert(0, "MEDIUM"))
    assert manager.submit(alert(1, "CRITICAL"))
    assert not manager.submit(alert(2, "HIGH"))  # lower than the last sent severity


def test_different_services_are_independent():
    manager = AlertManager([Recorder()])
    assert manager.submit(alert(0, service="A"))
    assert manager.submit(alert(0, service="B"))


def test_failing_notifier_does_not_stop_others():
    rec = Recorder()
    manager = AlertManager([Broken(), rec])
    assert manager.submit(alert())
    assert len(rec.received) == 1 and manager.failures == {"broken": 1}


def test_jsonl_history(tmp_path):
    path = tmp_path / "alerts.jsonl"
    AlertManager([JsonlNotifier(path)]).submit(alert())
    row = json.loads(path.read_text().strip())
    assert row["service"] == "PaymentService" and row["timestamp"].startswith("2026-03-01T10:00")


def test_slack_payload_and_email_message():
    a = alert()
    assert "probable root cause: DatabaseClient" in SlackNotifier("https://hooks.example").payload(a)["text"]
    msg = EmailNotifier("smtp.example", 587, "from@example.com", ["oncall@example.com"]).build_message(a)
    assert msg["Subject"] == "[LogWatch][HIGH] Error Spike - PaymentService"


def test_notifiers_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.example")
    monkeypatch.delenv("SMTP_HOST", raising=False)
    names = [n.name for n in notifiers_from_env(tmp_path / "h.jsonl")]
    assert names == ["console", "jsonl", "slack"]
