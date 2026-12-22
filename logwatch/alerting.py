"""Alert delivery with de-duplication, cooldown and escalation.

An incident that lasts 10 minutes is flagged on 10 consecutive minutes. Paging
someone 10 times is noise, so the AlertManager:

  * keys alerts by (alert_name, service),
  * suppresses repeats of a key within the cooldown window,
  * lets an alert through anyway if its severity is higher than the last one
    sent for that key (escalation: MEDIUM -> CRITICAL must not be swallowed).

Time is the alert's event time (the log timestamp), not the wall clock, so the
behaviour is identical when replaying a day of logs at 60x speed and when
running live.

Notifiers are pluggable. A failing notifier (Slack down, bad SMTP password) is
logged and never stops the pipeline.
"""

from __future__ import annotations

import json
import logging
import os
import smtplib
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from email.message import EmailMessage
from pathlib import Path

from .severity import severity_rank

log = logging.getLogger("logwatch.alerting")

SEVERITY_EMOJI = {"LOW": ":large_blue_circle:", "MEDIUM": ":large_yellow_circle:", "HIGH": ":large_orange_circle:", "CRITICAL": ":red_circle:"}


@dataclass
class Alert:
    alert_name: str
    service: str
    severity: str
    reason: str
    timestamp: datetime
    source: str  # "rule" or "model"
    details: dict = field(default_factory=dict)

    @property
    def key(self) -> tuple[str, str]:
        return (self.alert_name, self.service)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["timestamp"] = self.timestamp.isoformat()
        return data

    def text(self) -> str:
        root = self.details.get("root_cause")
        suffix = f" | probable root cause: {root}" if root and root != self.service else ""
        return f"[{self.severity}] {self.alert_name} on {self.service} at {self.timestamp:%Y-%m-%d %H:%M} - {self.reason}{suffix}"


class Notifier:
    name = "notifier"

    def send(self, alert: Alert) -> None:  # pragma: no cover - interface
        raise NotImplementedError


class ConsoleNotifier(Notifier):
    name = "console"

    def send(self, alert: Alert) -> None:
        print(alert.text(), flush=True)


class JsonlNotifier(Notifier):
    """Appends alerts to a JSON-lines file; the dashboard's Live tab reads it."""

    name = "jsonl"

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def send(self, alert: Alert) -> None:
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(alert.to_dict()) + "\n")


class SlackNotifier(Notifier):
    """Posts to a Slack incoming webhook (https://api.slack.com/messaging/webhooks)."""

    name = "slack"

    def __init__(self, webhook_url: str, timeout: float = 5.0) -> None:
        self.webhook_url = webhook_url
        self.timeout = timeout

    def payload(self, alert: Alert) -> dict:
        return {"text": f"{SEVERITY_EMOJI.get(alert.severity, '')} {alert.text()}"}

    def send(self, alert: Alert) -> None:
        request = urllib.request.Request(
            self.webhook_url,
            data=json.dumps(self.payload(alert)).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            response.read()


class EmailNotifier(Notifier):
    name = "email"

    def __init__(self, host: str, port: int, sender: str, recipients: list[str], username: str | None = None, password: str | None = None) -> None:
        self.host, self.port = host, port
        self.sender, self.recipients = sender, recipients
        self.username, self.password = username, password

    def build_message(self, alert: Alert) -> EmailMessage:
        message = EmailMessage()
        message["Subject"] = f"[LogWatch][{alert.severity}] {alert.alert_name} - {alert.service}"
        message["From"] = self.sender
        message["To"] = ", ".join(self.recipients)
        message.set_content(alert.text() + "\n\n" + json.dumps(alert.details, indent=2, default=str))
        return message

    def send(self, alert: Alert) -> None:
        with smtplib.SMTP(self.host, self.port, timeout=10) as smtp:
            smtp.starttls()
            if self.username:
                smtp.login(self.username, self.password or "")
            smtp.send_message(self.build_message(alert))


def notifiers_from_env(history_path: str | Path | None = None, console: bool = True) -> list[Notifier]:
    """Build notifiers from environment variables (see .env.example)."""
    notifiers: list[Notifier] = []
    if console:
        notifiers.append(ConsoleNotifier())
    if history_path:
        notifiers.append(JsonlNotifier(history_path))
    if os.getenv("SLACK_WEBHOOK_URL"):
        notifiers.append(SlackNotifier(os.environ["SLACK_WEBHOOK_URL"]))
    if os.getenv("SMTP_HOST") and os.getenv("ALERT_EMAIL_TO"):
        notifiers.append(EmailNotifier(
            host=os.environ["SMTP_HOST"],
            port=int(os.getenv("SMTP_PORT", "587")),
            sender=os.getenv("ALERT_EMAIL_FROM", "logwatch@localhost"),
            recipients=[r.strip() for r in os.environ["ALERT_EMAIL_TO"].split(",") if r.strip()],
            username=os.getenv("SMTP_USERNAME"),
            password=os.getenv("SMTP_PASSWORD"),
        ))
    return notifiers


class AlertManager:
    def __init__(self, notifiers: list[Notifier] | None = None, cooldown: timedelta = timedelta(minutes=15)) -> None:
        self.notifiers = notifiers if notifiers is not None else [ConsoleNotifier()]
        self.cooldown = cooldown
        self._last_sent: dict[tuple[str, str], tuple[datetime, str]] = {}
        self.sent: list[Alert] = []
        self.suppressed = 0
        self.failures: dict[str, int] = {}

    def should_send(self, alert: Alert) -> bool:
        previous = self._last_sent.get(alert.key)
        if previous is None:
            return True
        last_time, last_severity = previous
        if alert.timestamp - last_time >= self.cooldown:
            return True
        return severity_rank(alert.severity) > severity_rank(last_severity)

    def submit(self, alert: Alert) -> bool:
        """Deliver the alert unless it is a duplicate within the cooldown. Returns True if sent."""
        if not self.should_send(alert):
            self.suppressed += 1
            return False
        self._last_sent[alert.key] = (alert.timestamp, alert.severity)
        self.sent.append(alert)
        for notifier in self.notifiers:
            try:
                notifier.send(alert)
            except Exception as exc:  # noqa: BLE001 - a notifier must never crash the monitor
                self.failures[notifier.name] = self.failures.get(notifier.name, 0) + 1
                log.warning("notifier %s failed: %s", notifier.name, exc)
        return True
