from contextlib import asynccontextmanager, closing

import boto3
from botocore.config import Config
from fastapi import FastAPI

from app.core import config
from app.db.session import create_database


@asynccontextmanager
async def lifespan(app: FastAPI):
    database = create_database()
    app.state.engine = database.engine
    app.state.session_factory = database.session_factory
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
                connect_timeout=5,
                read_timeout=30,
                retries={"mode": "standard", "total_max_attempts": 3},
            ),
        )
        with closing(s3_client):
            app.state.s3 = s3_client
            yield
    finally:
        await database.engine.dispose()
