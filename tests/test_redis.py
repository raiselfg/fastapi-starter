from unittest.mock import AsyncMock, Mock, patch

import pytest
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.db.redis import RedisClient, create_redis
from tests.fakes import make_settings


def make_raw_redis() -> Mock:
    # redis.asyncio command methods inherit sync stubs from CoreCommands, so AsyncMock(spec=Redis)
    # wraps them as MagicMock; attach AsyncMock explicitly to match runtime awaitables.
    raw = Mock(spec=Redis)
    for name in ("get", "set", "delete", "ping", "aclose"):
        setattr(raw, name, AsyncMock())
    return raw


def test_create_redis_uses_settings():
    settings = make_settings(
        redis_host="redis.internal",
        redis_port=6380,
        redis_password="secret",
    )
    with patch("app.db.redis.Redis") as redis_cls:
        wrapper = create_redis(settings)

    assert isinstance(wrapper, RedisClient)
    redis_cls.assert_called_once_with(
        host="redis.internal",
        port=6380,
        password="secret",
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
        health_check_interval=30,
    )


async def test_get_and_set():
    raw = make_raw_redis()
    raw.get.return_value = "value"
    raw.set.return_value = True
    client = RedisClient(raw)

    assert await client.get("k") == "value"
    raw.get.assert_awaited_once_with("k")

    assert await client.set("k", "v", ttl=60) is True
    raw.set.assert_awaited_once_with("k", "v", ex=60)


async def test_get_decodes_utf8_bytes_and_handles_invalid_bytes():
    raw = make_raw_redis()
    client = RedisClient(raw)

    raw.get.return_value = b"value"
    assert await client.get("k") == "value"

    raw.get.return_value = b"\xff\xfe"
    assert await client.get("k") is None


@pytest.mark.parametrize("bad_ttl", [0, -10])
async def test_set_skips_non_positive_ttl(bad_ttl):
    raw = make_raw_redis()
    client = RedisClient(raw)

    assert await client.set("k", "v", ttl=bad_ttl) is False
    raw.set.assert_not_awaited()


async def test_delete_ping_and_close():
    raw = make_raw_redis()
    raw.delete.return_value = 2
    raw.ping.return_value = True
    client = RedisClient(raw)

    assert await client.delete() == 0
    raw.delete.assert_not_awaited()

    assert await client.delete("a", "b") == 2
    raw.delete.assert_awaited_once_with("a", "b")

    assert await client.ping() is True
    raw.ping.assert_awaited_once()

    await client.close()
    raw.aclose.assert_awaited_once()


@pytest.mark.parametrize("error", [RedisError("redis down"), OSError("network down")])
async def test_methods_fall_back_gracefully_on_errors(error):
    raw = make_raw_redis()
    for name in ("get", "set", "delete", "ping", "aclose"):
        getattr(raw, name).side_effect = error
    client = RedisClient(raw)

    assert await client.get("k") is None
    assert await client.set("k", "v", ttl=60) is False
    assert await client.delete("k") == 0
    assert await client.ping() is False
    await client.close()
