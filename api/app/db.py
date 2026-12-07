from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine, inspect
from sqlalchemy.orm import DeclarativeBase, Session

from app.config import get_settings


class Base(DeclarativeBase):
    pass


@lru_cache
def get_engine() -> Engine:
    # pre_ping: a pooled connection that a Postgres restart killed is replaced, not raised.
    return create_engine(get_settings().database_url.get_secret_value(), pool_pre_ping=True)


def get_session() -> Iterator[Session]:
    """FastAPI dependency: one session per request, closed when the response is sent."""
    with Session(get_engine()) as session:
        yield session


def schema_problems(engine: Engine) -> list[str]:
    """How tables already in the database differ from the models. create_all never changes an
    existing table, so a missing column fails at the first query that names it, and an extra
    NOT NULL column without a default fails at the first insert."""
    found = inspect(engine)
    problems = []
    for table in Base.metadata.sorted_tables:
        if not found.has_table(table.name):
            continue
        columns = found.get_columns(table.name)
        have = {c["name"] for c in columns}
        missing = [c.name for c in table.columns if c.name not in have]
        blocking = [
            c["name"]
            for c in columns
            if c["name"] not in table.columns and not c["nullable"] and c.get("default") is None
        ]
        if not missing and not blocking:
            continue
        parts = [f"lacks {', '.join(missing)}"] if missing else []
        parts += [f"has {', '.join(blocking)}, which the API never writes"] if blocking else []
        problems.append(f"{table.name} {', and '.join(parts)}")
    return problems
