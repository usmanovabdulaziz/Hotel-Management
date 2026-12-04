from __future__ import annotations
from decimal import Decimal
from threading import Lock
from sqlalchemy import text
from hotel_booking.payments import PaymentStatus

class SimulatedPaymentService:
    def __init__(self, balances: dict[str, Decimal] | None = None) -> None:
        defaults = {
            "maya@example.com": Decimal("500.00"),
            "omar@example.com": Decimal("500.00"),
            "nora@example.com": Decimal("500.00"),
            "ali@example.com": Decimal("100.00"),
        }
        self.balances = dict(defaults if balances is None else balances)
        self.taken: dict[str, tuple[str, Decimal]] = {}
        self._lock = Lock()
    def take_deposit(self, reservation_id: str, guest_email: str, amount: Decimal) -> PaymentStatus:
        with self._lock:
            if amount <= 0 or guest_email not in self.balances or self.balances[guest_email] < amount:
                return PaymentStatus.DECLINED
            self.balances[guest_email] -= amount
            self.taken[reservation_id] = (guest_email, amount)
            return PaymentStatus.PAID

class PostgresPaymentService:
    """Writes within the caller-owned payments transaction; coordinator commits it."""
    def __init__(self, session) -> None:
        self.session = session
        self.did_take_payment = False
    def take_deposit(self, reservation_id: str, guest_email: str, amount: Decimal) -> PaymentStatus:
        row = self.session.execute(text("""
            UPDATE accounts SET balance = balance - :amount
            WHERE guest_email = :email AND balance >= :amount
            RETURNING guest_email
        """), {"amount": amount, "email": guest_email}).first()
        if row is None:
            return PaymentStatus.DECLINED
        self.session.execute(text("""
            INSERT INTO payments (reservation_id, guest_email, amount)
            VALUES (:reservation_id, :email, :amount)
        """), {"reservation_id": reservation_id, "email": guest_email, "amount": amount})
        self.did_take_payment = True
        return PaymentStatus.PAID
