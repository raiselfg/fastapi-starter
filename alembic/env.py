import asyncio

from sqlalchemy import text

from alembic import context
from app import models  # noqa: F401 -- register all mapped tables
from app.core.config import get_database_url
from app.db.base import Base
from app.db.session import create_database

target_metadata = Base.metadata


def offline():
    context.configure(
        url=get_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


MIGRATION_LOCK_ID = 7421903118542019


def migrate(connection):
    locked = connection.dialect.name == "postgresql"
    if locked:
        stmt = text(f"SELECT pg_advisory_lock({MIGRATION_LOCK_ID})")
        connection.execute(stmt)
        connection.commit()
    try:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()
    finally:
        if locked:
            stmt = text(f"SELECT pg_advisory_unlock({MIGRATION_LOCK_ID})")
            connection.execute(stmt)
            connection.commit()


async def online():
    engine, _ = create_database(command_timeout=None)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(migrate)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    offline()
else:
    asyncio.run(online())
