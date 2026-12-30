from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI

from app.core.config import get_settings
from app.db.redis import create_redis
from app.db.s3 import create_s3
from app.db.session import create_database


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = getattr(app.state, "settings", None) or get_settings()
    app.state.settings = settings

    async with AsyncExitStack() as stack:
        database = create_database(settings)
        stack.push_async_callback(database.engine.dispose)
        app.state.engine = database.engine
        app.state.session_factory = database.session_factory

        redis = create_redis(settings)
        stack.push_async_callback(redis.close)
        app.state.redis = redis

        s3 = create_s3(settings)
        stack.callback(s3.close)
        app.state.s3 = s3

        yield
