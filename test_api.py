from contextlib import contextmanager
import unittest

from fastapi.testclient import TestClient

from hotel_booking.api import CountingReservationStore, Stats, create_app
from hotel_booking.api_cache import AvailabilityCache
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
BOTH_FREE = (
    '[{"number":"R7","type":"Standard"},{"number":"R8","type":"Deluxe"}]'
)
ONLY_R8 = '[{"number":"R8","type":"Deluxe"}]'


class InMemoryKeyValueStore:
    def __init__(self):
        self.values: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def set(self, key: str, value: str, ttl_seconds: int) -> None:
        self.values[key] = value

    def increment(self, key: str) -> int:
        value = int(self.values.get(key, "0")) + 1
        self.values[key] = str(value)
        return value


def new_client():
    store = InMemoryReservationStore()
    stats = Stats()
    cache = AvailabilityCache(InMemoryKeyValueStore())
    counting_store = CountingReservationStore(store, stats)
    service = BookingService([R7, R8], counting_store, EmailNotificationSender())

    @contextmanager
    def unit_of_work():
        yield service

    return TestClient(create_app([R7, R8], unit_of_work, cache, stats))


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

    def test_the_second_search_is_answered_by_the_cache(self):
        with new_client() as client:
            first = client.get(SEARCH)
            second = client.get(SEARCH)
            stats = client.get("/stats")
        self.assertEqual(first.text, second.text)
        self.assertEqual(
            stats.text,
            '{"searches":2,"databaseQueries":2,"cacheHits":1,"cacheMisses":1}',
        )

    def test_a_booking_and_a_cancel_make_the_next_search_fresh(self):
        with new_client() as client:
            self.assertEqual(BOTH_FREE, client.get(SEARCH).text)
            self.assertEqual(201, client.post("/reservations", json=MAYA).status_code)
            self.assertEqual(ONLY_R8, client.get(SEARCH).text)
            self.assertEqual(204, client.delete("/reservations/R101").status_code)
            self.assertEqual(BOTH_FREE, client.get(SEARCH).text)


if __name__ == "__main__":
    unittest.main()
