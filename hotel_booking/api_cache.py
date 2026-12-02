from __future__ import annotations

from datetime import date
from typing import Protocol


TTL_SECONDS = 30
VERSION_KEY = "availability:version"


class KeyValueStore(Protocol):
    def get(self, key: str) -> str | None: ...
    def set(self, key: str, value: str, ttl_seconds: int) -> None: ...
    def increment(self, key: str) -> int: ...


class RedisKeyValueStore:
    """Adapter around redis-py; the Redis client is injected by the composition root."""

    def __init__(self, client) -> None:
        self._client = client

    def get(self, key: str) -> str | None:
        return self._client.get(key)

    def set(self, key: str, value: str, ttl_seconds: int) -> None:
        self._client.set(key, value, ex=ttl_seconds)

    def increment(self, key: str) -> int:
        return int(self._client.incr(key))


class AvailabilityCache:
    """Cache-aside store for free-room search results only."""

    def __init__(self, store: KeyValueStore) -> None:
        self._store = store

    def key(self, check_in: date, check_out: date) -> str:
        version = self._store.get(VERSION_KEY) or "0"
        return (
            f"availability:v{version}:"
            f"{check_in.isoformat()}:{check_out.isoformat()}"
        )

    def get(self, check_in: date, check_out: date) -> list[str] | None:
        value = self._store.get(self.key(check_in, check_out))
        if value is None:
            return None
        return value.split(",") if value else []

    def set(self, check_in: date, check_out: date, room_numbers: list[str]) -> None:
        value = ",".join(sorted(room_numbers))
        self._store.set(self.key(check_in, check_out), value, TTL_SECONDS)

    def invalidate(self) -> None:
        self._store.increment(VERSION_KEY)
