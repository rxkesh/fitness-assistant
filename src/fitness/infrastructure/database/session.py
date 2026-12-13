from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from fitness.config import get_settings


@lru_cache
def get_engine() -> Engine:
    # Sessions run in UTC so timestamps always come back as UTC, whatever the server's zone.
    return create_engine(
        get_settings().database_url,
        pool_pre_ping=True,
        connect_args={"options": "-c timezone=utc"},
    )


@lru_cache
def get_sessionmaker() -> sessionmaker[Session]:
    return sessionmaker(get_engine(), expire_on_commit=False)


def get_session() -> Iterator[Session]:
    """Request-scoped session.

    Domain services never commit; the caller (an API route today, an approved agent
    action later) owns the transaction boundary and commits explicitly.
    """
    with get_sessionmaker()() as session:
        yield session
