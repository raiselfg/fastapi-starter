from typing import BinaryIO

import boto3
from botocore.config import Config
from starlette.concurrency import run_in_threadpool

from app.core.config import Settings


class S3Client:
    # boto3 generates S3 client classes dynamically at runtime without bundled stubs.
    def __init__(self, client, health_client):
        self._client = client
        self._health_client = health_client

    async def upload(
        self,
        source: BinaryIO,
        bucket: str,
        key: str,
        extra_args: dict[str, str] | None = None,
    ) -> None:
        await run_in_threadpool(
            self._client.upload_fileobj, source, bucket, key, ExtraArgs=extra_args
        )

    async def delete(self, bucket: str, key: str) -> None:
        await run_in_threadpool(self._client.delete_object, Bucket=bucket, Key=key)

    async def head_bucket(self, bucket: str) -> None:
        await run_in_threadpool(self._health_client.head_bucket, Bucket=bucket)

    def close(self) -> None:
        try:
            self._client.close()
        finally:
            self._health_client.close()


def _create_boto_client(session: boto3.Session, settings: Settings, config: Config):
    return session.client(
        "s3",
        endpoint_url=settings.s3_endpoint_url,
        region_name=settings.s3_region,
        aws_access_key_id=settings.s3_access_key,
        aws_secret_access_key=settings.s3_secret_key,
        config=config,
    )


def create_s3(settings: Settings) -> S3Client:
    session = boto3.Session()
    client = _create_boto_client(
        session,
        settings,
        Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            max_pool_connections=32,
            connect_timeout=5,
            read_timeout=30,
            retries={"mode": "standard", "total_max_attempts": 3},
        ),
    )
    health_client = _create_boto_client(
        session,
        settings,
        Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            max_pool_connections=4,
            connect_timeout=2,
            read_timeout=2,
            retries={"mode": "standard", "total_max_attempts": 1},
        ),
    )
    return S3Client(client, health_client)
