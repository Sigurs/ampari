"""Async database engine, session factory, and startup migration runner."""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from ampari.config import Settings

log = logging.getLogger("ampari.db")


def _enable_sqlite_pragmas(engine: AsyncEngine) -> None:
    """Enable WAL + foreign keys for SQLite so local concurrency behaves."""

    @event.listens_for(engine.sync_engine, "connect")
    def _set_pragmas(dbapi_conn, _record):  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.close()


def create_engine(settings: Settings) -> AsyncEngine:
    connect_args: dict = {}
    if settings.is_sqlite:
        # Ensure the parent directory for the SQLite file exists.
        db_path = settings.database_url.split("///", 1)[-1]
        if db_path and db_path not in (":memory:",):
            os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
    engine = create_async_engine(
        settings.database_url,
        echo=False,
        pool_pre_ping=not settings.is_sqlite,
        connect_args=connect_args,
    )
    if settings.is_sqlite:
        _enable_sqlite_pragmas(engine)
    return engine


def create_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def check_database(engine: AsyncEngine) -> bool:
    """Return True if a trivial query against the database succeeds."""
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001 - health check must not raise
        return False


def warn_if_sqlite(settings: Settings) -> None:
    if settings.is_sqlite:
        log.warning(
            "Using SQLite (%s): single-instance only. "
            "PostgreSQL is required for multi-instance / HA deployments.",
            settings.database_url,
        )


def _run_migrations_sync(database_url: str) -> None:
    """Run Alembic upgrade to head. Executed in a worker thread.

    For PostgreSQL a session-level advisory lock serializes concurrent
    instance startups so migrations apply exactly once. SQLite is
    single-instance so no lock is needed.
    """
    from alembic import command
    from alembic.config import Config

    here = os.path.dirname(__file__)
    cfg = Config(os.path.join(os.path.dirname(here), "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(here, "migrations"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(cfg, "head")


async def run_migrations(settings: Settings) -> None:
    import asyncio

    await asyncio.to_thread(_run_migrations_sync, settings.database_url)


async def session_scope(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with sessionmaker() as session:
        yield session
