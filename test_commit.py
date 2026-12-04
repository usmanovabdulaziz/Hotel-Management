from datetime import date
from decimal import Decimal
import unittest

from hotel_booking.notifications import Confirmation
from hotel_booking.api_commit import TwoPhaseCommit
from hotel_booking.payments import PaymentStatus
from hotel_booking.reservations import (
    BookingService, DateRange, DepositDeclined, Guest, PaymentsUnavailable,
)
from hotel_booking.reservations.internal import InMemoryReservationStore
from hotel_booking.rooms import Room

R7 = Room("R7", "Standard")
MAYA = Guest("Maya", "maya@example.com")
STAY = DateRange(date(2026, 11, 12), date(2026, 11, 14))

class FakeNotifications:
    def send_confirmation(self, confirmation: Confirmation) -> None:
        pass

class FakePayments:
    def __init__(self, status=PaymentStatus.PAID):
        self.status = status
        self.calls = []
    def take_deposit(self, reservation_id, guest_email, amount):
        self.calls.append((reservation_id, guest_email, amount))
        return self.status

class FakeSession:
    def __init__(self, name, events):
        self.name, self.events = name, events
    def execute(self, statement):
        self.events.append((self.name, str(statement).strip().splitlines()[0]))

class FakeConnection:
    def __init__(self, name, events):
        self.name, self.events = name, events
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def execution_options(self, **kwargs):
        return self
    def exec_driver_sql(self, statement):
        self.events.append((self.name, statement))
    def execute(self, statement, params):
        self.events.append((self.name, "DECISION " + params["decision"]))

class FakeEngine:
    def __init__(self, name, events):
        self.name, self.events = name, events
    def begin(self):
        return FakeConnection(self.name, self.events)
    def connect(self):
        return FakeConnection(self.name, self.events)

class TwoPhaseBookingTests(unittest.TestCase):
    def test_two_night_booking_requests_240_euro_deposit(self):
        payments = FakePayments()
        store = InMemoryReservationStore()
        service = BookingService([R7], store, FakeNotifications(), payments=payments)
        result = service.reserve(MAYA, R7, STAY)
        self.assertEqual(result.reservation_id, "R101")
        self.assertEqual(payments.calls, [("R101", "maya@example.com", Decimal("240.00"))])
        self.assertEqual(store.count(), 1)

    def test_declined_deposit_does_not_save_booking(self):
        payments = FakePayments(PaymentStatus.DECLINED)
        store = InMemoryReservationStore()
        service = BookingService([R7], store, FakeNotifications(), payments=payments)
        with self.assertRaises(DepositDeclined):
            service.reserve(MAYA, R7, STAY)
        self.assertEqual(store.count(), 0)

    def test_unavailable_payments_database_does_not_save_booking(self):
        payments = FakePayments(PaymentStatus.UNAVAILABLE)
        store = InMemoryReservationStore()
        service = BookingService([R7], store, FakeNotifications(), payments=payments)
        with self.assertRaises(PaymentsUnavailable):
            service.reserve(MAYA, R7, STAY)
        self.assertEqual(store.count(), 0)

    def test_coordinator_orders_prepare_decision_and_both_commits(self):
        events = []
        coordinator = TwoPhaseCommit(FakeEngine("hotel", events), FakeEngine("payments", events))
        coordinator.commit("R101", FakeSession("hotel", events), FakeSession("payments", events))
        self.assertIn(("hotel", "PREPARE TRANSACTION 'booking-R101'"), events)
        self.assertIn(("payments", "PREPARE TRANSACTION 'payment-R101'"), events)
        decision_index = events.index(("hotel", "DECISION commit"))
        hotel_commit_index = events.index(("hotel", "COMMIT PREPARED 'booking-R101'"))
        payment_commit_index = events.index(("payments", "COMMIT PREPARED 'payment-R101'"))
        self.assertLess(decision_index, hotel_commit_index)
        self.assertLess(decision_index, payment_commit_index)

if __name__ == "__main__":
    unittest.main()
