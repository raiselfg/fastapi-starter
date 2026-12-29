import asyncio

from sqlalchemy import text

from alembic import context
from app import models  # noqa: F401 -- register all mapped tables
from app.core.config import get_settings
from app.db.base import Base
from app.db.session import create_database

target_metadata = Base.metadata


def offline():
    context.configure(
        url=get_settings().database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


MIGRATION_LOCK_ID = 7421903118542019


def migrate(connection):
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        if connection.dialect.name == "postgresql":
            stmt = text("SELECT pg_advisory_xact_lock(:lock_id)")
            connection.execute(stmt, {"lock_id": MIGRATION_LOCK_ID})
        context.run_migrations()


async def online():
    engine, _ = create_database(get_settings(), command_timeout=None)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(migrate)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    offline()
else:
    asyncio.run(online())
