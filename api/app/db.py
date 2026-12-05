from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session

from app.config import get_settings


class Base(DeclarativeBase):
    pass


@lru_cache
def get_engine() -> Engine:
    return create_engine(get_settings().database_url.get_secret_value())


def get_session() -> Iterator[Session]:
    """FastAPI dependency: one session per request, closed when the response is sent."""
    with Session(get_engine()) as session:
        yield session
