from contextlib import suppress

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings


class RedisClient:
    def __init__(self, client: Redis):
        self._client = client

    async def get(self, key: str) -> str | None:
        try:
            value = await self._client.get(key)
            if isinstance(value, bytes):
                return value.decode("utf-8")
            return value
        except (RedisError, OSError, UnicodeDecodeError):
            return None

    async def set(self, key: str, value: str, ttl: int | None = None) -> bool:
        if ttl is not None and ttl <= 0:
            return False
        try:
            return bool(await self._client.set(key, value, ex=ttl))
        except (RedisError, OSError):
            return False

    async def delete(self, *keys: str) -> int:
        if not keys:
            return 0
        try:
            return int(await self._client.delete(*keys))
        except (RedisError, OSError):
            return 0

    async def ping(self) -> bool:
        try:
            return bool(await self._client.ping())
        except (RedisError, OSError):
            return False

    async def close(self) -> None:
        with suppress(RedisError, OSError):
            await self._client.aclose()


def create_redis(settings: Settings) -> RedisClient:
    client = Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        password=settings.redis_password,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
        health_check_interval=30,
    )
    return RedisClient(client)
