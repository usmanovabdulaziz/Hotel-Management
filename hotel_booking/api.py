from __future__ import annotations

from contextlib import AbstractContextManager
from datetime import date
from threading import Lock
from typing import Callable

from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse, Response

from hotel_booking.api_cache import AvailabilityCache
from hotel_booking.notifications import NotificationCounts
from hotel_booking.reservations import (
    BookingService, DateRange, Guest, Reservation, ReservationStore,
)
from hotel_booking.rooms import Room


class Stats:
    """Thread-safe counters for availability and reservation-store activity."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._values = {
            "searches": 0,
            "databaseQueries": 0,
            "cacheHits": 0,
            "cacheMisses": 0,
        }

    def increment(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._values[name] += amount

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return dict(self._values)


class CountingReservationStore:
    """Decorates a ReservationStore and counts each delegated store operation."""

    def __init__(self, wrapped: ReservationStore, stats: Stats) -> None:
        self._wrapped = wrapped
        self._stats = stats

    def _count(self):
        self._stats.increment("databaseQueries")

    def count(self) -> int:
        self._count()
        return self._wrapped.count()

    def next_reservation_id(self) -> str:
        self._count()
        return self._wrapped.next_reservation_id()

    def has_overlap(self, room: Room, stay: DateRange) -> bool:
        self._count()
        return self._wrapped.has_overlap(room, stay)

    def save(self, reservation: Reservation) -> None:
        self._count()
        self._wrapped.save(reservation)

    def find(self, reservation_id: str) -> Reservation | None:
        self._count()
        return self._wrapped.find(reservation_id)

    def count_confirmed(self, room: Room, stay: DateRange) -> int:
        self._count()
        return self._wrapped.count_confirmed(room, stay)


def _problem(status: int, title: str, detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        media_type="application/problem+json",
        content={
            "type": "about:blank",
            "title": title,
            "status": status,
            "detail": detail,
        },
    )


def create_app(
    rooms: list[Room],
    unit_of_work: Callable[[], AbstractContextManager[BookingService]],
    cache: AvailabilityCache,
    stats: Stats,
    notification_counts: Callable[[], NotificationCounts] | None = None,
) -> FastAPI:
    app = FastAPI(title="Hotel Booking API", version="1.2.0")

    @app.get("/stats")
    def get_stats():
        snapshot = stats.snapshot()
        if notification_counts is not None:
            notifications = notification_counts()
            snapshot.update({
                "notificationsAccepted": notifications.accepted,
                "notificationsRejected": notifications.rejected,
                "notificationsCompleted": notifications.completed,
                "notificationsQueued": notifications.queued,
            })
        return snapshot

    @app.get("/rooms/availability")
    def availability(
        checkIn: date = Query(...),
        checkOut: date = Query(...),
    ):
        stay = DateRange(checkIn, checkOut)
        if not stay.is_valid():
            return _problem(400, "InvalidDates", "Check-out must be after check-in.")

        stats.increment("searches")
        cached_room_numbers = cache.get(checkIn, checkOut)

        if cached_room_numbers is not None:
            stats.increment("cacheHits")
            available_numbers = set(cached_room_numbers)
            free = [room for room in rooms if room.number in available_numbers]
        else:
            stats.increment("cacheMisses")
            with unit_of_work() as service:
                free = service.find_free_rooms(stay)
            cache.set(checkIn, checkOut, [room.number for room in free])

        return [{"number": room.number, "type": room.type} for room in free]

    @app.post("/reservations")
    def create_reservation(request: dict):
        required = ("guestName", "email", "room", "checkIn", "checkOut")
        if not isinstance(request, dict) or not all(
            isinstance(request.get(field), str) and request[field]
            for field in required
        ):
            return _problem(
                400,
                "InvalidRequest",
                "guestName, email, room, checkIn and checkOut are required strings.",
            )

        try:
            check_in = date.fromisoformat(request["checkIn"])
            check_out = date.fromisoformat(request["checkOut"])
        except ValueError:
            return _problem(400, "InvalidDates", "Dates must use YYYY-MM-DD format.")

        stay = DateRange(check_in, check_out)
        if not stay.is_valid():
            return _problem(400, "InvalidDates", "Check-out must be after check-in.")

        room = next((item for item in rooms if item.number == request["room"]), None)
        if room is None:
            return _problem(404, "NotFound", "Room was not found.")

        with unit_of_work() as service:
            result = service.reserve(
                Guest(request["guestName"], request["email"]), room, stay
            )

        if result.outcome == "Unavailable":
            return _problem(409, "Unavailable", "The room is not available for these dates.")
        if result.outcome == "InvalidDates":
            return _problem(400, "InvalidDates", "Check-out must be after check-in.")

        # Invalidate only after the Unit of Work has committed successfully.
        if result.outcome == "Accepted":
            cache.invalidate()

        return JSONResponse(
            status_code=201,
            content={
                "id": result.reservation_id,
                "status": "Confirmed",
                "notificationFailed": result.notification_failed,
            },
        )

    @app.delete("/reservations/{reservation_id}", status_code=204)
    def cancel_reservation(reservation_id: str):
        with unit_of_work() as service:
            cancelled = service.cancel(reservation_id)

        if not cancelled:
            return _problem(404, "NotFound", "Reservation was not found.")

        # The database commit has completed before the cache version is raised.
        cache.invalidate()
        return Response(status_code=204)

    @app.get("/openapi.yaml", include_in_schema=False)
    def openapi_yaml():
        from pathlib import Path
        contract = Path(__file__).resolve().parent.parent / "docs" / "openapi.yaml"
        return Response(contract.read_text(encoding="utf-8"), media_type="application/yaml")

    return app
