from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from logwatch.features import build_features
from logwatch.ingestion import iter_records
from logwatch.simulator import SERVICES, generate_logs

FIXTURES = Path(__file__).parent / "fixtures"
START = datetime(2026, 3, 1)


def spring_line(ts: datetime, level: str, service: str, message: str) -> str:
    return f"{ts:%Y-%m-%d %H:%M:%S}.{ts.microsecond // 1000:03d}  {level} 1234 --- [main] com.demo.{service} : {message}"


def make_records(spec: list[tuple[int, str, str, str]], start: datetime = START) -> list[dict]:
    """spec: (second offset, level, service, message)"""
    lines = [spring_line(start + timedelta(seconds=s), lvl, svc, msg) for s, lvl, svc, msg in spec]
    return list(iter_records(lines))


@pytest.fixture(scope="session")
def normal_features() -> pd.DataFrame:
    lines, _ = generate_logs(START, 8 * 60, incidents=0, seed=5)
    return build_features(list(iter_records(lines)), services=list(SERVICES))


@pytest.fixture(scope="session")
def small_bundle(normal_features):
    from logwatch.config import ModelConfig
    from logwatch.models import ModelBundle

    config = ModelConfig(lstm_epochs=4, lstm_patience=2, iforest_estimators=50)
    bundle = ModelBundle(config).fit(normal_features, source="tests")
    bundle.strategy = "rules+zscore+lstm"
    return bundle


@pytest.fixture
def fixtures_dir() -> Path:
    return FIXTURES
