import logging
import sys

import structlog

from app.config import get_settings

# Loggers that ship their own handlers. uvicorn installs its handlers before the app module is
# imported, and DBOS sets propagate=False and adds a console handler of its own, so each is
# stripped and left to propagate to the root handler. DBOS keeps a NullHandler: it adds its
# console handler again, and turns propagation off, whenever its logger has no handler.
_LIBRARY_LOGGERS = ("dbos", "uvicorn", "uvicorn.access", "uvicorn.error", "httpx", "sqlalchemy")


def configure() -> None:
    """Routes structlog and every stdlib logger through one stdout handler. Safe to call twice."""
    shared = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
    ]
    renderer = (
        structlog.processors.JSONRenderer()
        if get_settings().log_format == "json"
        else structlog.dev.ConsoleRenderer()
    )
    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            # Records from stdlib loggers skip the structlog chain above; foreign_pre_chain
            # gives them the same fields.
            foreign_pre_chain=[structlog.stdlib.add_logger_name, *shared],
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.format_exc_info,
                renderer,
            ],
        )
    )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    for name in _LIBRARY_LOGGERS:
        library = logging.getLogger(name)
        library.handlers[:] = [logging.NullHandler()] if name == "dbos" else []
        library.propagate = True
