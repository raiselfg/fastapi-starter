from collections.abc import AsyncIterator
from typing import NamedTuple

from fastapi import Request
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings


class Database(NamedTuple):
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]


def create_database(
    settings: Settings,
    command_timeout: float | None = 30,
) -> Database:
    connect_args: dict[str, float] = {"timeout": 5}
    if command_timeout is not None:
        connect_args["command_timeout"] = command_timeout
    engine = create_async_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=10,
        pool_timeout=10,
        pool_recycle=1800,
        hide_parameters=True,
        connect_args=connect_args,
    )
    return Database(engine, async_sessionmaker(engine, expire_on_commit=False))


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.session_factory() as session:
        yield session
