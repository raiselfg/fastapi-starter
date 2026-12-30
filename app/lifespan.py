from contextlib import asynccontextmanager, closing

import boto3
from botocore.config import Config
from fastapi import FastAPI

from app.core.config import get_settings
from app.db.redis import create_redis
from app.db.session import create_database


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = getattr(app.state, "settings", None) or get_settings()
    app.state.settings = settings

    database = create_database(settings)
    app.state.engine = database.engine
    app.state.session_factory = database.session_factory
    redis = create_redis(settings)
    app.state.redis = redis
    try:
        s3_client = boto3.Session().client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            region_name=settings.s3_region,
            aws_access_key_id=settings.s3_access_key,
            aws_secret_access_key=settings.s3_secret_key,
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
        await redis.close()
        await database.engine.dispose()
