from dataclasses import dataclass
from datetime import datetime
from time import monotonic
from uuid import UUID

from app.schemas.user import UserRead


@dataclass(frozen=True)
class CachedSession:
    user: UserRead
    session_expires_at: datetime


@dataclass(frozen=True)
class _CacheEntry:
    cached_until: float
    session: CachedSession


class SessionCache:
    """Short-lived in-process cache for active sessions with versioned invalidation."""

    def __init__(self, ttl_seconds: float = 30.0, max_entries: int = 1024) -> None:
        self._ttl_seconds = ttl_seconds
        self._max_entries = max_entries
        self._version = 0
        self._entries: dict[str, _CacheEntry] = {}

    @property
    def version(self) -> int:
        return self._version

    def get(self, digest: str, now: datetime) -> CachedSession | None:
        entry = self._entries.get(digest)
        if entry is None:
            return None
        if monotonic() >= entry.cached_until or entry.session.session_expires_at <= now:
            self._entries.pop(digest, None)
            return None
        return entry.session

    def set(
        self,
        digest: str,
        session: CachedSession,
        *,
        expected_version: int | None = None,
    ) -> None:
        if expected_version is not None and expected_version != self._version:
            return

        now_mono = monotonic()
        if digest in self._entries:
            self._entries.pop(digest, None)
        elif len(self._entries) >= self._max_entries:
            expired = [k for k, v in self._entries.items() if now_mono >= v.cached_until]
            for key in expired:
                self._entries.pop(key, None)
            if len(self._entries) >= self._max_entries:
                oldest = next(iter(self._entries))
                self._entries.pop(oldest, None)

        self._entries[digest] = _CacheEntry(
            cached_until=now_mono + self._ttl_seconds,
            session=session,
        )

    def invalidate_token(self, digest: str) -> None:
        self._version += 1
        self._entries.pop(digest, None)

    def invalidate_user(self, user_id: UUID) -> None:
        self._version += 1
        keys = [k for k, v in self._entries.items() if v.session.user.id == user_id]
        for key in keys:
            self._entries.pop(key, None)

    def clear(self) -> None:
        self._version += 1
        self._entries.clear()
