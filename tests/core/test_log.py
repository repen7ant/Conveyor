import json

import pytest
import structlog

from conveyor.core.log import configure_logging


def test_log_fields(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("api")
    structlog.contextvars.bind_contextvars(job_id="j1")
    try:
        structlog.get_logger().info("job.created")
    finally:
        structlog.contextvars.clear_contextvars()
        structlog.reset_defaults()

    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])

    assert line["service"] == "api"
    assert line["event"] == "job.created"
    assert line["level"] == "info"
    assert line["job_id"] == "j1"
    assert line["ts"].endswith("Z")
