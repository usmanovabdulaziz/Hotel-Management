from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta, timezone
from threading import Lock
from typing import Callable

from fastapi import FastAPI, Header, Query, Request
from fastapi.responses import JSONResponse, Response

from hotel_booking.api_cache import AvailabilityCache
from hotel_booking.api_reads import ReadAnswer, ReadFrom, ReadYourWrites, Reads, with_read_header
from hotel_booking.notifications import NotificationCounts
from hotel_booking.reservations import (
    BookingService, DateRange, DepositDeclined, Guest, IdempotencyStore, PaymentsUnavailable, Reservation, ReservationStore,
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
    unit_of_work: Callable[[Callable[[BookingService, IdempotencyStore], Response]], Response],
    cache: AvailabilityCache,
    stats: Stats,
    notification_counts: Callable[[], NotificationCounts] | None = None,
    reads: Reads | None = None,
    own_writes: ReadYourWrites | None = None,
    version_updates: Callable[[str, str, str, dict], object] | None = None,
    saga_booking: Callable[[dict, str | None, str], Response] | None = None,
) -> FastAPI:
    app = FastAPI(title="Hotel Booking API", version="1.6.0")
    if own_writes is None:
        own_writes = ReadYourWrites(lambda: datetime.now(timezone.utc), timedelta(seconds=5))
    if reads is None:
        # Backward-compatible in-memory adapter: both read targets share the same store.
        def reads(wanted, work):
            raise RuntimeError("A reads adapter must be configured")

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
        request: Request,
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
            answer = reads(own_writes.choose(request), lambda service: service.find_free_rooms(stay))
            free = answer.result
            cache.set(checkIn, checkOut, [room.number for room in free])
            response = JSONResponse(
                [{"number": room.number, "type": room.type} for room in free],
                headers={"Hotel-Read-From": answer.read_from.value},
            )
            return response

        return [{"number": room.number, "type": room.type} for room in free]

    @app.post("/reservations")
    def create_reservation(
        request: dict,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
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
        if idempotency_key is not None and not idempotency_key.strip():
            return _problem(400, "InvalidRequest", "Idempotency-Key must not be empty.")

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

        # P11 defines this exact canonical field order for the request hash.
        canonical = "|".join((
            request["guestName"], request["email"], request["room"],
            request["checkIn"], request["checkOut"],
        ))
        request_hash = hashlib.md5(canonical.encode("utf-8")).hexdigest()
        if saga_booking is not None:
            answer = saga_booking(request, idempotency_key, request_hash)
            if answer.status_code == 201:
                if answer.headers.get("X-Idempotent-Replay") != "true":
                    cache.invalidate()
                own_writes.remember(answer)
            return answer
        created_new_booking = False

        def book(service: BookingService, keys: IdempotencyStore):
            nonlocal created_new_booking
            if idempotency_key is not None:
                claim = keys.claim(idempotency_key, request_hash)
                if not claim.claimed:
                    if claim.stored_hash != request_hash:
                        return _problem(
                            422,
                            "IdempotencyKeyReused",
                            "This key was used for a different request.",
                        )
                    if claim.stored_reservation_id is None:
                        return _problem(
                            503,
                            "IdempotencyResultPending",
                            "The original request has not finished. Retry with the same key.",
                        )
                    return JSONResponse(
                        status_code=201,
                        content={
                            "id": claim.stored_reservation_id,
                            "status": "Confirmed",
                            "notificationFailed": False,
                        },
                    )

            try:
                result = service.reserve(Guest(request["guestName"], request["email"]), room, stay)
            except DepositDeclined:
                if idempotency_key is not None:
                    keys.release(idempotency_key)
                return _problem(402, "DepositDeclined", "The guest account is missing or has insufficient funds.")
            except PaymentsUnavailable:
                if idempotency_key is not None:
                    keys.release(idempotency_key)
                return _problem(503, "NotBooked", "The payments service is unavailable; no booking was made.")
            if result.outcome == "Unavailable":
                if idempotency_key is not None:
                    keys.release(idempotency_key)
                return _problem(409, "Unavailable", "The room is not available for these dates.")
            if result.outcome == "InvalidDates":
                if idempotency_key is not None:
                    keys.release(idempotency_key)
                return _problem(400, "InvalidDates", "Check-out must be after check-in.")

            if result.outcome == "Accepted":
                if idempotency_key is not None and result.reservation_id is not None:
                    keys.complete(idempotency_key, result.reservation_id)
                created_new_booking = True
                return JSONResponse(
                    status_code=201,
                    content={
                        "id": result.reservation_id,
                        "status": "Confirmed",
                        "notificationFailed": result.notification_failed,
                    },
                )
            return _problem(500, "InternalError", "The booking could not be completed.")

        answer = unit_of_work(book)
        # The UOW commits before returning. A retry does not create another
        # booking and therefore does not need another cache-version bump.
        if created_new_booking:
            cache.invalidate()
        if answer.status_code == 201:
            own_writes.remember(answer)
        return answer

    @app.delete("/reservations/{reservation_id}", status_code=204)
    def cancel_reservation(reservation_id: str):
        cancelled = unit_of_work(lambda service, _keys: service.cancel(reservation_id))
        if not cancelled:
            return _problem(404, "NotFound", "Reservation was not found.")
        cache.invalidate()
        answer = Response(status_code=204)
        own_writes.remember(answer)
        return answer

    @app.get("/reservations/{reservation_id}")
    def get_reservation(request: Request, reservation_id: str):
        def find(service: BookingService):
            found = service.find_reservation(reservation_id)
            if found is None:
                return _problem(404, "NotFound", f"There is no reservation {reservation_id}.")
            return JSONResponse({
                "id": found.id,
                "room": found.room.number,
                "checkIn": found.stay.check_in.isoformat(),
                "checkOut": found.stay.check_out.isoformat(),
                "status": found.status.value,
                "specialRequest": found.special_request,
                "version": found.version,
            })

        return with_read_header(reads(own_writes.choose(request), find))

    @app.put("/reservations/{reservation_id}/special-request")
    def update_special_request(reservation_id: str, request: dict):
        required = ("text", "machine", "basedOn")
        if not isinstance(request, dict) or not all(key in request for key in required):
            return _problem(400, "InvalidRequest", "text, machine and basedOn are required.")
        if not isinstance(request["text"], str) or not isinstance(request["machine"], str) or not isinstance(request["basedOn"], dict):
            return _problem(400, "InvalidRequest", "text and machine must be strings; basedOn must be a version object.")
        if any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in request["basedOn"].values()):
            return _problem(400, "InvalidRequest", "Version counters must be non-negative integers.")
        if version_updates is None:
            return _problem(503, "NotConfigured", "Special-request version storage is not configured.")
        try:
            result = version_updates(reservation_id, request["text"], request["machine"], request["basedOn"])
        except Exception as exc:
            from hotel_booking.reservations.versions import InvalidVersion
            if isinstance(exc, InvalidVersion):
                return _problem(400, "InvalidRequest", str(exc))
            raise
        if result is None:
            return _problem(404, "NotFound", "Reservation was not found.")
        outcome = getattr(result, "outcome", "")
        if outcome == "VersionStale":
            return JSONResponse(status_code=409, content={"title":"VersionStale", "version":result.version})
        if outcome == "EditClash":
            return JSONResponse(status_code=409, content={"title":"EditClash", "version":result.version})
        answer = JSONResponse(status_code=200, content={"status":"Applied", "version":result.version})
        own_writes.remember(answer)
        return answer

    @app.get("/openapi.yaml", include_in_schema=False)
    def openapi_yaml():
        from pathlib import Path
        contract = Path(__file__).resolve().parent.parent / "docs" / "openapi.yaml"
        return Response(contract.read_text(encoding="utf-8"), media_type="application/yaml")

    return app
