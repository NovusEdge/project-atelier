import json
import logging

import structlog

from app.config import get_settings
from app.logs import configure


def test_json_lines_from_stdlib_and_structlog_loggers(monkeypatch, capsys):
    root = logging.getLogger()
    saved = root.handlers[:], root.level
    monkeypatch.setenv("LOG_FORMAT", "json")
    get_settings.cache_clear()
    try:
        configure()
        configure()
        with structlog.contextvars.bound_contextvars(run_id="r1"):
            logging.getLogger("httpx").warning("from a library")
            structlog.get_logger().info("from the app", count=2)
    finally:
        root.handlers[:], root.level = saved
        get_settings.cache_clear()

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(x["event"], x["level"], x["run_id"]) for x in lines] == [
        ("from a library", "warning", "r1"),
        ("from the app", "info", "r1"),
    ]
    assert lines[1]["count"] == 2
