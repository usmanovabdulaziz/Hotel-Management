"""P12 read routing: keep a guest's own recent writes visible across replicas."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Callable, TypeVar

from fastapi import Request
from fastapi.responses import Response

from hotel_booking.reservations import BookingService

COOKIE_NAME = "hotel-wrote-at"
READ_FROM_HEADER = "Hotel-Read-From"
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MAX_MS = int((datetime.max.replace(tzinfo=timezone.utc) - _EPOCH).total_seconds() * 1000)
_WHOLE_MS = re.compile(rf"[0-9]{{1,{len(str(_MAX_MS))}}}")


class ReadFrom(Enum):
    REPLICA = "replica"
    PRIMARY = "primary"


@dataclass(frozen=True)
class ReadAnswer:
    result: object
    read_from: ReadFrom


ReadCallback = Callable[[BookingService], object]
Reads = Callable[[ReadFrom, ReadCallback], ReadAnswer]


class ReadYourWrites:
    """Routes reads to primary during a short, client-carried write window."""

    def __init__(self, now: Callable[[], datetime], window: timedelta) -> None:
        if window.total_seconds() < 0:
            raise ValueError("window must not be negative")
        self._now = now
        self.window = window

    def remember(self, response: Response) -> None:
        now = self._now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        wrote_at_ms = int((now.astimezone(timezone.utc) - _EPOCH).total_seconds() * 1000)
        response.set_cookie(
            COOKIE_NAME, str(wrote_at_ms),
            max_age=max(0, int(self.window.total_seconds())), path="/",
            samesite="lax", httponly=True,
        )

    def choose(self, request: Request) -> ReadFrom:
        raw = request.cookies.get(COOKIE_NAME)
        if raw is None or not _WHOLE_MS.fullmatch(raw):
            return ReadFrom.REPLICA
        stamp = int(raw)
        if stamp > _MAX_MS:
            return ReadFrom.REPLICA
        now = self._now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        age = now.astimezone(timezone.utc) - (_EPOCH + timedelta(milliseconds=stamp))
        # Future-dated cookies are untrusted and cannot force an indefinite primary route.
        if age < timedelta(0):
            return ReadFrom.REPLICA
        return ReadFrom.PRIMARY if age < self.window else ReadFrom.REPLICA


def with_read_header(answer: ReadAnswer) -> Response:
    response = answer.result
    if isinstance(response, Response):
        response.headers[READ_FROM_HEADER] = answer.read_from.value
        return response
    # Most read callbacks return Response objects; this branch is intentionally
    # defensive for adapters that return a plain value.
    from fastapi.responses import JSONResponse
    return JSONResponse(response, headers={READ_FROM_HEADER: answer.read_from.value})
