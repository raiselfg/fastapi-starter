import asyncio

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

router = APIRouter(tags=["health"])

HEALTH_TIMEOUT_SECONDS = 2

async def _check_database(request: Request) -> bool:
    engine = getattr(request.app.state, "engine", None)
    if engine is None:
        return False
    try:
        async with asyncio.timeout(HEALTH_TIMEOUT_SECONDS):
            async with engine.connect() as connection:
                stmt = text("SELECT 1")
                await connection.execute(stmt)
        return True
    except (SQLAlchemyError, OSError, TimeoutError):
        return False


async def _check_redis(request: Request) -> bool:
    redis = getattr(request.app.state, "redis", None)
    if redis is None:
        return False
    try:
        async with asyncio.timeout(HEALTH_TIMEOUT_SECONDS):
            return bool(await redis.ping())
    except (OSError, TimeoutError):
        return False


async def _check_s3(request: Request) -> bool:
    s3 = getattr(request.app.state, "s3", None)
    settings = getattr(request.app.state, "settings", None)
    if s3 is None or settings is None:
        return False
    try:
        async with asyncio.timeout(HEALTH_TIMEOUT_SECONDS):
            await run_in_threadpool(s3.head_bucket, Bucket=settings.s3_bucket)
        return True
    except (BotoCoreError, ClientError, OSError, TimeoutError):
        return False


@router.get("/health")
async def health(request: Request):
    db_ok, redis_ok, s3_ok = await asyncio.gather(
        _check_database(request),
        _check_redis(request),
        _check_s3(request),
    )
    checks = {
        "database": "ok" if db_ok else "error",
        "redis": "ok" if redis_ok else "error",
        "s3": "ok" if s3_ok else "error",
    }
    if db_ok and redis_ok and s3_ok:
        return {"status": "ok", "checks": checks}
    return JSONResponse({"status": "error", "checks": checks}, status_code=503)
