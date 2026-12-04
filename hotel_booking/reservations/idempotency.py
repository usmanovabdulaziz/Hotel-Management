"""Public contract for reservation idempotency keys."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class KeyClaim:
    claimed: bool
    stored_hash: str | None = None
    stored_reservation_id: str | None = None


class IdempotencyStore(Protocol):
    def claim(self, key: str, request_hash: str) -> KeyClaim: ...
    def complete(self, key: str, reservation_id: str) -> None: ...
    def release(self, key: str) -> None: ...
