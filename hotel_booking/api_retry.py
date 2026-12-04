"""Deadline-bounded exponential backoff with full jitter for transient failures."""
from __future__ import annotations

import random
import time
from typing import Callable, TypeVar

BASE_MS = 100
CEILING_MS = 3200
T = TypeVar("T")


def with_backoff(
    operation: Callable[[], T],
    deadline_ms: int,
    wait: Callable[[int], int] | None = None,
    sleep: Callable[[int], None] | None = None,
    now: Callable[[], float] | None = None,
    retryable: Callable[[Exception], bool] | None = None,
) -> T:
    """Retry transient operation failures until the monotonic deadline.

    ``wait`` implements full jitter by choosing [0, ceiling]. ``now`` returns
    milliseconds. Attempt time as well as sleep time consumes the deadline.
    By default only timeouts and connection errors are retried; callers may
    provide a predicate for their own transient error types (for example 503).
    """
    wait = wait or (lambda ceiling: random.randint(0, ceiling))
    sleep = sleep or (lambda milliseconds: time.sleep(milliseconds / 1000))
    now = now or (lambda: time.monotonic() * 1000)
    retryable = retryable or (lambda error: isinstance(error, (TimeoutError, ConnectionError)))

    if deadline_ms < 0:
        raise ValueError("deadline_ms must be non-negative")

    started = now()
    ceiling = BASE_MS
    while True:
        try:
            return operation()
        except Exception as error:
            if not retryable(error):
                raise
            pause = wait(ceiling)
            if not 0 <= pause <= ceiling:
                raise ValueError("wait must return a value between zero and the ceiling") from error
            elapsed = now() - started
            if elapsed >= deadline_ms or elapsed + pause > deadline_ms:
                raise
            sleep(pause)
            ceiling = min(ceiling * 2, CEILING_MS)
