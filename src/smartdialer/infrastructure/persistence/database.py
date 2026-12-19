"""Async database engine configuration, SQLite PRAGMA initialization, and session factories."""
import os
from typing import AsyncGenerator, Optional
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from smartdialer.domain.models.base import Base


def create_engine_for_url(
    database_url: Optional[str] = None,
    echo: bool = False,
    pool_pre_ping: bool = True,
) -> AsyncEngine:
    """
    Create an AsyncEngine configured with appropriate dialect settings and pragmas.
    Defaults to SQLite in-memory / WAL file if no URL is provided.
    """
    url = database_url or os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./smartdialer.db")

    if url.startswith("sqlite"):
        engine = create_async_engine(
            url,
            echo=echo,
            connect_args={"timeout": 30.0},
            poolclass=NullPool,
        )

        @event.listens_for(engine.sync_engine, "connect")
        def setup_sqlite_pragmas(dbapi_connection, connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.execute("PRAGMA busy_timeout=30000;")
            cursor.close()

        return engine

    elif url.startswith("postgresql"):
        # PostgreSQL with asyncpg
        engine = create_async_engine(
            url,
            echo=echo,
            pool_pre_ping=pool_pre_ping,
        )
        return engine

    else:
        return create_async_engine(url, echo=echo)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create a configured async_sessionmaker bound to the given engine."""
    return async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


async def init_db(engine: AsyncEngine) -> None:
    """Create all tables and partial unique indexes in the database."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def drop_db(engine: AsyncEngine) -> None:
    """Drop all tables in the database (used in testing)."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
