import asyncio
import socket
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.exc import SQLAlchemyError

import app.api.routers.health as health_module
import app.core.config as config_module
from app.api.routers.health import router
from app.db.session import create_database
from tests.fakes import make_settings


@pytest.mark.parametrize(
    "error",
    [ConnectionRefusedError(), OSError(), TimeoutError(), SQLAlchemyError()],
)
async def test_readiness_reports_database_connection_errors(error):
    app = FastAPI()
    app.include_router(router)
    app.state.engine = Mock()
    app.state.engine.connect.side_effect = error
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready"}


async def test_readiness_reports_real_asyncpg_connection_refusal(monkeypatch):
    # Reserve a local port without listening: no connection can be accepted.
    with socket.socket() as unused_port:
        unused_port.bind(("127.0.0.1", 0))
        port = unused_port.getsockname()[1]
        settings = make_settings(
            postgres_host="127.0.0.1",
            postgres_port=port,
            postgres_user="test",
            postgres_password="test",
            postgres_db="test",
            allowed_origins=["http://localhost:3000"],
            allow_insecure_cookies=True,
            session_ttl_seconds=60,
        )
        monkeypatch.setattr(config_module, "get_settings", lambda: settings)
        config_module.get_database_url.cache_clear()
        database = create_database()
        app = FastAPI()
        app.include_router(router)
        app.state.engine = database.engine
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.get("/ready")
            assert response.status_code == 503
            assert response.json() == {"status": "not_ready"}
        finally:
            config_module.get_database_url.cache_clear()
            await database.engine.dispose()


async def test_readiness_requires_only_database():
    app = FastAPI()
    app.include_router(router)
    connection = AsyncMock()
    app.state.engine = Mock()
    app.state.engine.connect.return_value.__aenter__ = AsyncMock(return_value=connection)
    app.state.engine.connect.return_value.__aexit__ = AsyncMock(return_value=False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


async def test_readiness_returns_503_on_slow_database(monkeypatch):
    app = FastAPI()
    app.include_router(router)
    original_timeout = asyncio.timeout
    monkeypatch.setattr(health_module.asyncio, "timeout", lambda _: original_timeout(0.01))

    async def slow_enter(*args):
        await asyncio.sleep(0.2)
        return AsyncMock()

    app.state.engine = Mock()
    app.state.engine.connect.return_value.__aenter__ = slow_enter
    app.state.engine.connect.return_value.__aexit__ = AsyncMock(return_value=False)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {"status": "not_ready"}
