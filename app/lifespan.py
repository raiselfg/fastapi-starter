import asyncio
import logging
from contextlib import asynccontextmanager, closing, suppress
from datetime import UTC, datetime

import boto3
from botocore.config import Config
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import config
from app.db.session import create_database
from app.repository.session import SessionRepository
from app.services.session_cache import SessionCache

logger = logging.getLogger(__name__)


async def cleanup_expired_sessions(sessions: async_sessionmaker[AsyncSession]) -> None:
    await asyncio.sleep(60)
    while True:
        try:
            async with sessions() as db:
                await SessionRepository(db).delete_expired(datetime.now(UTC))
                await db.commit()
        except Exception:
            logger.exception("Could not clean up expired sessions")
        await asyncio.sleep(3600)


@asynccontextmanager
async def lifespan(app: FastAPI):
    database = create_database()
    session_cache = SessionCache()
    app.state.engine = database.engine
    app.state.session_factory = database.session_factory
    app.state.session_cache = session_cache
    session_cleanup_task = asyncio.create_task(cleanup_expired_sessions(database.session_factory))
    try:
        settings = config.get_settings()
        s3_client = boto3.Session().client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            region_name=settings.rustfs_region,
            aws_access_key_id=settings.rustfs_access_key,
            aws_secret_access_key=settings.rustfs_secret_key,
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                max_pool_connections=32,
                connect_timeout=5,
                read_timeout=30,
                retries={"mode": "standard", "total_max_attempts": 3},
            ),
        )
        with closing(s3_client):
            app.state.s3 = s3_client
            yield
    finally:
        session_cleanup_task.cancel()
        with suppress(asyncio.CancelledError):
            await session_cleanup_task
        session_cache.clear()
        await database.engine.dispose()
