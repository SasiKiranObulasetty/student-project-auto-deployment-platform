"""SQLAlchemy database engine, session management, and schema initialization."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from backend.config import get_settings


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None
_current_db_url: str | None = None


def _attach_sqlite_pragmas(engine: Engine) -> None:
    if not str(engine.url).startswith("sqlite"):
        return

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_conn: Any, _connection_record: Any) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def configure_database(database_url: str | None = None) -> Engine:
    """Configure or reconfigure the global SQLAlchemy engine and session factory."""
    global _engine, _SessionLocal, _current_db_url

    target_url = database_url or get_settings().database_url
    if _engine is not None and _current_db_url == target_url:
        return _engine

    if _engine is not None:
        _engine.dispose()

    connect_args: dict[str, Any] = {}
    if target_url.startswith("sqlite"):
        connect_args["check_same_thread"] = False

    _engine = create_engine(target_url, connect_args=connect_args, future=True)
    _attach_sqlite_pragmas(_engine)
    _SessionLocal = sessionmaker(
        bind=_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    _current_db_url = target_url
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    """Return the active sessionmaker, initializing with default config if needed."""
    if _SessionLocal is None:
        configure_database()
    assert _SessionLocal is not None
    return _SessionLocal


def init_db(database_url: str | None = None) -> None:
    """Create all database tables idempotently."""
    import backend.models  # noqa: F401  Ensure ORM models are registered on Base.metadata

    engine = configure_database(database_url)
    Base.metadata.create_all(bind=engine)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a scoped SQLAlchemy session."""
    session_factory = get_session_factory()
    db = session_factory()
    try:
        yield db
    finally:
        db.close()
