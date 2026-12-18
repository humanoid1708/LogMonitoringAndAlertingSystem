import threading
import time
from datetime import timedelta

from logwatch.alerting import AlertManager
from logwatch.cli import main
from logwatch.simulator import SERVICES, generate_logs
from logwatch.streaming import StreamingMonitor, follow_file
from tests.conftest import START, spring_line


def silent_payment_lines():
    """40 minutes of normal traffic, then PaymentService stops logging for 8 minutes."""
    lines, _ = generate_logs(START, 60, incidents=0, seed=3)
    out = []
    for line in lines:
        minute = int(line[14:16])
        if 40 <= minute < 48 and "PaymentService" in line:
            continue
        out.append(line)
    return out


def test_monitor_detects_silence_in_real_time(small_bundle):
    manager = AlertManager(notifiers=[], cooldown=timedelta(minutes=15))
    monitor = StreamingMonitor(small_bundle, manager)
    for line in silent_payment_lines():
        monitor.process_line(line)
    monitor.flush()
    silent = [a for a in manager.sent if a.alert_name == "Service Silent"]
    assert silent and silent[0].service == "PaymentService"
    assert 41 <= silent[0].timestamp.minute <= 43  # around the third silent minute
    assert monitor.stats()["minutes_closed"] == 60


def test_minutes_close_only_after_watermark(small_bundle):
    monitor = StreamingMonitor(small_bundle, AlertManager(notifiers=[]), allowed_lateness=timedelta(seconds=10))
    monitor.process_line(spring_line(START, "INFO", "OrderService", "a"))
    monitor.process_line(spring_line(START.replace(second=59), "INFO", "OrderService", "b"))
    monitor.process_line(spring_line(START + timedelta(minutes=1, seconds=5), "INFO", "OrderService", "c"))
    assert monitor.minutes_closed == 0  # 10:01:05 - 10 s lateness has not passed 10:01:00
    monitor.process_line(spring_line(START + timedelta(minutes=1, seconds=11), "INFO", "OrderService", "d"))
    assert monitor.minutes_closed == 1


def test_late_records_are_dropped(small_bundle):
    monitor = StreamingMonitor(small_bundle, AlertManager(notifiers=[]))
    monitor.process_line(spring_line(START + timedelta(minutes=5), "INFO", "OrderService", "now"))
    monitor.process_line(spring_line(START + timedelta(minutes=7), "INFO", "OrderService", "later"))
    monitor.process_line(spring_line(START + timedelta(minutes=5, seconds=1), "INFO", "OrderService", "too late"))
    assert monitor.late_records == 1


def test_follow_file_sees_appended_lines(tmp_path):
    path = tmp_path / "app.log"
    path.write_text("old line\n")
    received, stop = [], threading.Event()

    def reader():
        for line in follow_file(path, from_start=False, poll_interval=0.05, should_stop=stop.is_set):
            received.append(line.strip())

    thread = threading.Thread(target=reader)
    thread.start()
    time.sleep(0.2)
    with path.open("a") as handle:
        handle.write("new line 1\nnew ")
        handle.flush()
        time.sleep(0.2)
        handle.write("line 2\n")
    time.sleep(0.3)
    stop.set()
    thread.join(timeout=2)
    assert received == ["new line 1", "new line 2"]


def test_replay_to_file(tmp_path):
    source = tmp_path / "in.log"
    lines, _ = generate_logs(START, 5, seed=1)
    source.write_text("\n".join(lines) + "\n")
    target = tmp_path / "out.log"
    main(["replay", "--log", str(source), "--to-file", str(target), "--speed", "0"])
    assert target.read_text().splitlines() == lines
    assert len(SERVICES) == 6
