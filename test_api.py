from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import unittest
import time
from datetime import date, datetime, timedelta, timezone

from fastapi.testclient import TestClient

from hotel_booking.api import CountingReservationStore, Stats, create_app
from hotel_booking.api_cache import AvailabilityCache
from hotel_booking.api_reads import ReadAnswer, ReadFrom, ReadYourWrites, READ_FROM_HEADER
from hotel_booking.notifications import Confirmation
from hotel_booking.notifications.internal import EmailNotificationSender, QueuedNotificationSender
from hotel_booking.reservations import BookingService
from hotel_booking.reservations.internal import InMemoryIdempotencyStore
from hotel_booking.api_retry import with_backoff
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


def new_app(store=None, slow_step_seconds=0, notification_counts=None,
            replica_is_behind=False, clock=None):
    """Build an in-memory app with an optional deliberately stale replica."""
    store = store or InMemoryReservationStore()
    replica_store = InMemoryReservationStore() if replica_is_behind else store
    keys = InMemoryIdempotencyStore()
    stats = Stats()
    cache = AvailabilityCache(InMemoryKeyValueStore())
    notifications = EmailNotificationSender()

    def make_service(source, delay=0):
        return BookingService([R7, R8], CountingReservationStore(source, stats), notifications,
                              slow_step_seconds=delay)

    def unit_of_work(work):
        return work(make_service(store, slow_step_seconds), keys)

    def reads(wanted, work):
        source = store if wanted == ReadFrom.PRIMARY else replica_store
        return ReadAnswer(work(make_service(source)), wanted)

    own_writes = ReadYourWrites(clock or (lambda: datetime.now(timezone.utc)), timedelta(seconds=5))
    app = create_app([R7, R8], unit_of_work, cache, stats,
                     notification_counts, reads, own_writes)
    return app, store


def new_client(store=None, slow_step_seconds=0, notification_counts=None):
    app, _ = new_app(store, slow_step_seconds, notification_counts)
    return TestClient(app)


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


    def test_two_simultaneous_bookings_on_one_instance_return_one_201_and_one_409(self):
        with new_client(slow_step_seconds=0.15) as client:
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(client.post, "/reservations", json=MAYA)
                second = pool.submit(client.post, "/reservations", json={**MAYA, "guestName": "Omar", "email": "omar@example.com"})
                responses = [first.result(), second.result()]
        self.assertEqual(sorted(response.status_code for response in responses), [201, 409])

    def test_two_app_instances_sharing_the_store_cannot_double_book(self):
        shared_store = InMemoryReservationStore()
        with new_client(shared_store, slow_step_seconds=0.15) as first_client, \
             new_client(shared_store, slow_step_seconds=0.15) as second_client:
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(first_client.post, "/reservations", json=MAYA)
                second = pool.submit(second_client.post, "/reservations", json={**MAYA, "guestName": "Omar", "email": "omar@example.com"})
                responses = [first.result(), second.result()]
        self.assertEqual(sorted(response.status_code for response in responses), [201, 409])


    def test_a_booking_can_be_read_back(self):
        with new_client() as client:
            booked = client.post("/reservations", json=MAYA)
            reservation_id = booked.json()["id"]
            page = client.get(f"/reservations/{reservation_id}")
            missing = client.get("/reservations/R999")
        self.assertEqual(201, booked.status_code)
        self.assertEqual(200, page.status_code)
        self.assertEqual({"id": "R101", "room": "R7", "checkIn": "2026-11-12",
                          "checkOut": "2026-11-14", "status": "Confirmed", "specialRequest": "", "version": {}}, page.json())
        self.assertEqual(404, missing.status_code)

    def test_a_guest_sees_her_own_booking_while_the_replica_is_behind(self):
        app, _store = new_app(replica_is_behind=True)
        with TestClient(app) as client:
            booked = client.post("/reservations", json=MAYA)
            page = client.get(f"/reservations/{booked.json()['id']}")
        self.assertEqual(200, page.status_code)
        self.assertEqual("primary", page.headers[READ_FROM_HEADER])

    def test_someone_who_has_not_written_reads_the_replica(self):
        app, _store = new_app(replica_is_behind=True)
        with TestClient(app) as client:
            client.post("/reservations", json=MAYA)
            client.cookies.clear()
            page = client.get("/reservations/R101")
        self.assertEqual(404, page.status_code)
        self.assertEqual("replica", page.headers[READ_FROM_HEADER])

    def test_her_reads_go_back_to_the_replica_when_the_window_ends(self):
        class TestClock:
            def __init__(self):
                self.now = datetime(2026, 11, 12, 9, 0, tzinfo=timezone.utc)
            def __call__(self):
                return self.now

        clock = TestClock()
        app, _store = new_app(replica_is_behind=True, clock=clock)
        with TestClient(app) as client:
            booked = client.post("/reservations", json=MAYA)
            self.assertEqual("primary", client.get("/reservations/R101").headers[READ_FROM_HEADER])
            clock.now += timedelta(seconds=5.1)
            client.cookies.clear()
            cookie = booked.headers["set-cookie"].split(";")[0]
            page = client.get("/reservations/R101", headers={"Cookie": cookie})
        self.assertEqual(404, page.status_code)
        self.assertEqual("replica", page.headers[READ_FROM_HEADER])

    @staticmethod
    def _confirmation(number: int) -> Confirmation:
        return Confirmation(
            reservation_id=f"R{number}",
            guest_email=f"guest{number}@example.com",
            room_number="R7",
            check_in=date(2026, 12, 1),
            check_out=date(2026, 12, 2),
        )


    def test_the_same_key_twice_makes_one_booking_and_returns_the_same_id(self):
        app, store = new_app()
        with TestClient(app) as client:
            first = client.post("/reservations", json=MAYA,
                                headers={"Idempotency-Key": "k-7f3a"})
            # Deliberately ignore the first answer, as if it was lost in transit.
            retry = client.post("/reservations", json=MAYA,
                                headers={"Idempotency-Key": "k-7f3a"})
        self.assertEqual(201, first.status_code)
        self.assertEqual(201, retry.status_code)
        self.assertEqual(first.content, retry.content)
        self.assertEqual(1, store.count(), "the retry must not create a second reservation")

    def test_reusing_a_key_for_a_different_request_returns_422(self):
        with new_client() as client:
            first = client.post("/reservations", json=MAYA,
                                headers={"Idempotency-Key": "k-7f3a"})
            different_request = {**MAYA, "room": "R8"}
            second = client.post("/reservations", json=different_request,
                                 headers={"Idempotency-Key": "k-7f3a"})
        self.assertEqual(201, first.status_code)
        self.assertEqual(422, second.status_code)
        self.assertEqual("IdempotencyKeyReused", second.json()["title"])

    def test_two_different_keys_can_make_two_independent_bookings(self):
        with new_client() as client:
            first = client.post("/reservations", json=MAYA,
                                headers={"Idempotency-Key": "booking-maya-1"})
            second = client.post(
                "/reservations",
                json={**MAYA, "guestName": "Omar", "email": "omar@example.com", "room": "R8"},
                headers={"Idempotency-Key": "booking-omar-1"},
            )
        self.assertEqual(201, first.status_code)
        self.assertEqual(201, second.status_code)
        self.assertNotEqual(first.json()["id"], second.json()["id"])

    def test_retry_helper_stops_at_its_deadline(self):
        attempts = 0
        slept = 0
        clock = 0
        attempt_ms = 0

        def operation():
            nonlocal attempts, clock
            attempts += 1
            clock += attempt_ms
            raise RuntimeError("the server never answered")

        def sleep(milliseconds):
            nonlocal slept, clock
            slept += milliseconds
            clock += milliseconds

        with self.assertRaisesRegex(RuntimeError, "the server never answered"):
            with_backoff(
                operation,
                deadline_ms=1000,
                wait=lambda ceiling: ceiling,
                sleep=sleep,
                now=lambda: clock,
                retryable=lambda _error: True,
            )
        self.assertEqual(4, attempts)
        self.assertEqual(700, slept)

        attempts, slept, clock, attempt_ms = 0, 0, 0, 300
        with self.assertRaises(RuntimeError):
            with_backoff(
                operation,
                deadline_ms=1000,
                wait=lambda ceiling: ceiling,
                sleep=sleep,
                now=lambda: clock,
                retryable=lambda _error: True,
            )
        self.assertEqual(3, attempts)
        self.assertEqual(300, slept)

    def test_booking_hands_off_a_slow_confirmation_without_waiting(self):
        slow = EmailNotificationSender(send_seconds=1)
        notifications = QueuedNotificationSender(slow, capacity=10, workers=1)
        self.addCleanup(notifications.close, False)

        started = time.monotonic()
        notifications.send_confirmation(self._confirmation(1))
        elapsed = time.monotonic() - started

        self.assertLess(elapsed, 0.1)
        self.assertEqual(0, slow.sent)
        self.assertEqual(1, notifications.counts().accepted)

    def test_burst_is_bounded_and_queue_counters_are_published(self):
        notifications = QueuedNotificationSender(
            EmailNotificationSender(send_seconds=1), capacity=10, workers=1
        )
        self.addCleanup(notifications.close, False)
        for number in range(30):
            notifications.send_confirmation(self._confirmation(number))

        counts = notifications.counts()
        self.assertEqual(30, counts.accepted + counts.rejected)
        self.assertLessEqual(counts.queued, 10)
        self.assertGreater(counts.rejected, 0)
        in_flight = counts.accepted - counts.completed - counts.queued
        self.assertGreaterEqual(in_flight, 0)
        self.assertLessEqual(in_flight, 1)

        with new_client(notification_counts=notifications.counts) as client:
            published = client.get("/stats").json()
        self.assertEqual(30, published["notificationsAccepted"] + published["notificationsRejected"])
        self.assertLessEqual(published["notificationsQueued"], 10)
        published_in_flight = (
            published["notificationsAccepted"]
            - published["notificationsCompleted"]
            - published["notificationsQueued"]
        )
        self.assertGreaterEqual(published_in_flight, 0)
        self.assertLessEqual(published_in_flight, 1)

    def test_drained_shutdown_finishes_every_accepted_confirmation(self):
        slow = EmailNotificationSender(send_seconds=0.02)
        notifications = QueuedNotificationSender(slow, capacity=10, workers=1)
        for number in range(10):
            notifications.send_confirmation(self._confirmation(number))

        notifications.close(drain=True)
        counts = notifications.counts()
        self.assertEqual(10, counts.accepted)
        self.assertEqual(10, counts.completed)
        self.assertEqual(0, counts.queued)
        self.assertEqual(10, slow.sent)



if __name__ == "__main__":
    unittest.main()
