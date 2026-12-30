import asyncio
import socket
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import FastAPI
from sqlalchemy.exc import SQLAlchemyError

import app.api.routers.health as health_module
from app.api.routers.health import router
from app.db.redis import create_redis
from app.db.session import create_database
from tests.fakes import make_settings


def _unused_local_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def make_health_app(engine=None, redis=None, s3=None, settings=None) -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    if engine is None:
        connection = AsyncMock()
        engine = Mock()
        engine.connect.return_value.__aenter__ = AsyncMock(return_value=connection)
        engine.connect.return_value.__aexit__ = AsyncMock(return_value=False)
    if redis is None:
        redis = AsyncMock()
        redis.ping.return_value = True
    if s3 is None:
        s3 = Mock()
        s3.head_bucket.return_value = {}
    if settings is None:
        settings = make_settings()
    app.state.engine = engine
    app.state.redis = redis
    app.state.s3 = s3
    app.state.settings = settings
    return app


async def test_health_returns_200_when_all_dependencies_ready():
    settings = make_settings(s3_bucket="health-bucket")
    s3 = Mock()
    s3.head_bucket.return_value = {}
    app = make_health_app(s3=s3, settings=settings)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "checks": {"database": "ok", "redis": "ok", "s3": "ok"},
    }
    s3.head_bucket.assert_called_once_with(Bucket="health-bucket")


async def test_ready_route_removed():
    app = make_health_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/ready")
    assert response.status_code == 404


@pytest.mark.parametrize(
    "error",
    [ConnectionRefusedError(), OSError(), TimeoutError(), SQLAlchemyError()],
)
async def test_health_reports_database_connection_errors(error):
    engine = Mock()
    engine.connect.side_effect = error
    app = make_health_app(engine=engine)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/health")
    assert response.status_code == 503
    assert response.json() == {
        "status": "error",
        "checks": {"database": "error", "redis": "ok", "s3": "ok"},
    }


async def test_health_reports_real_asyncpg_connection_refusal():
    port = _unused_local_port()
    settings = make_settings(postgres_host="127.0.0.1", postgres_port=port)
    database = create_database(settings)
    app = make_health_app(engine=database.engine, settings=settings)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/health")
        assert response.status_code == 503
        assert response.json() == {
            "status": "error",
            "checks": {"database": "error", "redis": "ok", "s3": "ok"},
        }
    finally:
        await database.engine.dispose()


async def test_health_reports_redis_ping_false():
    redis = AsyncMock()
    redis.ping.return_value = False
    app = make_health_app(redis=redis)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/health")
    assert response.status_code == 503
    assert response.json() == {
        "status": "error",
        "checks": {"database": "ok", "redis": "error", "s3": "ok"},
    }


async def test_health_reports_real_redis_connection_refusal():
    port = _unused_local_port()
    settings = make_settings(redis_host="127.0.0.1", redis_port=port)
    redis = create_redis(settings)
    app = make_health_app(redis=redis, settings=settings)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/health")
        assert response.status_code == 503
        assert response.json() == {
            "status": "error",
            "checks": {"database": "ok", "redis": "error", "s3": "ok"},
        }
    finally:
        await redis.close()


@pytest.mark.parametrize(
    "error",
    [
        ClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "HeadBucket"),
        BotoCoreError(),
        OSError(),
    ],
)
async def test_health_reports_s3_errors(error):
    s3 = Mock()
    s3.head_bucket.side_effect = error
    app = make_health_app(s3=s3)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/health")
    assert response.status_code == 503
    assert response.json() == {
        "status": "error",
        "checks": {"database": "ok", "redis": "ok", "s3": "error"},
    }


async def test_health_returns_503_on_slow_database(monkeypatch):
    monkeypatch.setattr(health_module, "HEALTH_TIMEOUT_SECONDS", 0.05)

    async def slow_enter(*args):
        await asyncio.sleep(0.2)
        return AsyncMock()

    engine = Mock()
    engine.connect.return_value.__aenter__ = slow_enter
    engine.connect.return_value.__aexit__ = AsyncMock(return_value=False)
    app = make_health_app(engine=engine)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/health")

    assert response.status_code == 503
    assert response.json() == {
        "status": "error",
        "checks": {"database": "error", "redis": "ok", "s3": "ok"},
    }


async def test_health_returns_503_when_app_state_not_initialized():
    app = FastAPI()
    app.include_router(router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/health")
    assert response.status_code == 503
    assert response.json() == {
        "status": "error",
        "checks": {"database": "error", "redis": "error", "s3": "error"},
    }
