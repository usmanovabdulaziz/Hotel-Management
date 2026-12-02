from contextlib import contextmanager
from datetime import date
import unittest

from fastapi.testclient import TestClient

from hotel_booking.api import create_app
from hotel_booking.notifications.internal import EmailNotificationSender
from hotel_booking.reservations import BookingService
from hotel_booking.reservations.internal import InMemoryReservationStore
from hotel_booking.rooms import Room

R7 = Room("R7", "Standard")
R8 = Room("R8", "Deluxe")
SEARCH = "/rooms/availability?checkIn=2026-11-12&checkOut=2026-11-14"
MAYA = {
    "guestName": "Maya",
    "email": "maya@example.com",
    "room": "R7",
    "checkIn": "2026-11-12",
    "checkOut": "2026-11-14",
}
OMAR = {
    "guestName": "Omar",
    "email": "omar@example.com",
    "room": "R7",
    "checkIn": "2026-11-13",
    "checkOut": "2026-11-15",
}


def new_client():
    store = InMemoryReservationStore()
    service = BookingService([R7, R8], store, EmailNotificationSender())

    @contextmanager
    def unit_of_work():
        yield service

    return TestClient(create_app([R7, R8], unit_of_work))


class ApiTests(unittest.TestCase):
    def test_availability_returns_both_rooms(self):
        with new_client() as client:
            response = client.get(SEARCH)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [
            {"number": "R7", "type": "Standard"},
            {"number": "R8", "type": "Deluxe"},
        ])

    def test_booking_is_created_and_overlapping_booking_is_rejected(self):
        with new_client() as client:
            created = client.post("/reservations", json=MAYA)
            rejected = client.post("/reservations", json=OMAR)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json(), {
            "id": "R101", "status": "Confirmed", "notificationFailed": False
        })
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(rejected.json()["title"], "Unavailable")

    def test_invalid_dates_return_problem_details(self):
        payload = {**MAYA, "checkIn": "2026-11-15", "checkOut": "2026-11-15"}
        with new_client() as client:
            response = client.post("/reservations", json=payload)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.headers["content-type"], "application/problem+json")
        self.assertEqual(response.json(), {
            "type": "about:blank",
            "title": "InvalidDates",
            "status": 400,
            "detail": "Check-out must be after check-in.",
        })

    def test_cancel_is_idempotently_not_found_on_second_attempt(self):
        with new_client() as client:
            created = client.post("/reservations", json=MAYA)
            reservation_id = created.json()["id"]
            first = client.delete(f"/reservations/{reservation_id}")
            second = client.delete(f"/reservations/{reservation_id}")
        self.assertEqual(first.status_code, 204)
        self.assertEqual(second.status_code, 404)
        self.assertEqual(second.json()["title"], "NotFound")


if __name__ == "__main__":
    unittest.main()
