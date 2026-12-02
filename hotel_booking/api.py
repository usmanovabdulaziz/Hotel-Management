from __future__ import annotations

from contextlib import AbstractContextManager
from datetime import date
from typing import Callable

from fastapi import Depends, FastAPI, Query
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from hotel_booking.reservations import BookingService, DateRange, Guest
from hotel_booking.rooms import Room


class ReservationRequest(BaseModel):
    guestName: str
    email: str
    room: str
    checkIn: date
    checkOut: date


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
) -> FastAPI:
    app = FastAPI(title="Hotel Booking API", version="1.0.0")

    def service_dependency():
        with unit_of_work() as service:
            yield service

    @app.get("/rooms/availability")
    def availability(
        checkIn: date = Query(...),
        checkOut: date = Query(...),
        service: BookingService = Depends(service_dependency),
    ):
        stay = DateRange(checkIn, checkOut)
        if not stay.is_valid():
            return _problem(400, "InvalidDates", "Check-out must be after check-in.")
        free = service.find_free_rooms(stay)
        return [{"number": room.number, "type": room.type} for room in free]

    @app.post("/reservations")
    def create_reservation(
        request: ReservationRequest,
        service: BookingService = Depends(service_dependency),
    ):
        stay = DateRange(request.checkIn, request.checkOut)
        if not stay.is_valid():
            return _problem(400, "InvalidDates", "Check-out must be after check-in.")

        room = next((item for item in rooms if item.number == request.room), None)
        if room is None:
            return _problem(404, "NotFound", "Room was not found.")

        result = service.reserve(
            Guest(request.guestName, request.email), room, stay
        )
        if result.outcome == "Unavailable":
            return _problem(409, "Unavailable", "The room is not available for these dates.")
        if result.outcome == "InvalidDates":
            return _problem(400, "InvalidDates", "Check-out must be after check-in.")

        return JSONResponse(
            status_code=201,
            content={
                "id": result.reservation_id,
                "status": "Confirmed",
                "notificationFailed": result.notification_failed,
            },
        )

    @app.delete("/reservations/{reservation_id}", status_code=204)
    def cancel_reservation(
        reservation_id: str,
        service: BookingService = Depends(service_dependency),
    ):
        if not service.cancel(reservation_id):
            return _problem(404, "NotFound", "Reservation was not found.")
        return Response(status_code=204)

    @app.get("/openapi.yaml", include_in_schema=False)
    def openapi_yaml():
        from pathlib import Path
        contract = Path(__file__).resolve().parent.parent / "docs" / "openapi.yaml"
        return Response(contract.read_text(encoding="utf-8"), media_type="application/yaml")

    return app
