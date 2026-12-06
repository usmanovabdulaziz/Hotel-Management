from __future__ import annotations

from threading import Condition, Lock

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from hotel_booking.reservations.idempotency import IdempotencyStore, KeyClaim

from hotel_booking.reservations.booking import OverlapRejected
from hotel_booking.reservations.domain import (
    DateRange, Guest, Reservation, ReservationStatus,
)
from hotel_booking.rooms import Room


class InMemoryReservationStore:
    """List store with an atomic check-and-append for the single-process demo."""

    def __init__(self) -> None:
        self._rows: list[Reservation] = []
        self._lock = Lock()
        self._next_id = 101

    def count(self) -> int:
        with self._lock:
            return len(self._rows)

    def next_reservation_id(self) -> str:
        with self._lock:
            reservation_id = f"R{self._next_id}"
            self._next_id += 1
            return reservation_id

    def has_overlap(self, room: Room, stay: DateRange) -> bool:
        with self._lock:
            return any(row.blocks(room, stay) for row in self._rows)

    def save(self, reservation: Reservation) -> None:
        # The check and append must be one critical section. A pre-check in
        # BookingService alone is not safe when two threads run concurrently.
        with self._lock:
            if any(row.blocks(reservation.room, reservation.stay) for row in self._rows):
                raise OverlapRejected(
                    f"{reservation.room.number} already has a confirmed reservation for these nights."
                )
            self._rows.append(reservation)

    def find(self, reservation_id: str) -> Reservation | None:
        with self._lock:
            return next((row for row in self._rows if row.id == reservation_id), None)

    def count_confirmed(self, room: Room, stay: DateRange) -> int:
        with self._lock:
            return sum(1 for row in self._rows if row.status == ReservationStatus.CONFIRMED and row.room == room and row.stay.overlaps(stay))


class PostgresReservationStore:
    """PostgreSQL implementation of the Reservations module's store contract."""

    def __init__(self, session, rooms: list[Room]) -> None:
        self.session = session
        self.rooms = {room.number: room for room in rooms}
        self._loaded: dict[str, Reservation] = {}

    def count(self) -> int:
        return int(self.session.execute(
            text("SELECT COUNT(*) FROM reservations")
        ).scalar_one())

    def next_reservation_id(self) -> str:
        value = self.session.execute(
            text("SELECT nextval('reservation_ids')")
        ).scalar_one()
        return f"R{value}"

    def has_overlap(self, room: Room, stay: DateRange) -> bool:
        result = self.session.execute(
            text("""
                SELECT EXISTS (
                    SELECT 1 FROM reservations
                    WHERE room = :room
                      AND status IN ('Pending','Confirmed')
                      AND check_in < :check_out
                      AND :check_in < check_out
                )
            """),
            {"room": room.number, "check_in": stay.check_in, "check_out": stay.check_out},
        ).scalar_one()
        return bool(result)

    def save(self, reservation: Reservation) -> None:
        try:
            # A savepoint keeps the outer P11 transaction usable when PostgreSQL
            # rejects an overlapping reservation (SQLSTATE 23P01).
            with self.session.begin_nested():
                self.session.execute(
                    text("""
                        INSERT INTO reservations
                            (id, guest_name, guest_email, room, check_in, check_out, status)
                        VALUES
                            (:id, :guest_name, :guest_email, :room, :check_in, :check_out, :status)
                    """),
                    {
                        "id": reservation.id,
                        "guest_name": reservation.guest.name,
                        "guest_email": reservation.guest.email,
                        "room": reservation.room.number,
                        "check_in": reservation.stay.check_in,
                        "check_out": reservation.stay.check_out,
                        "status": reservation.status.value,
                    },
                )
        except IntegrityError as exc:
            constraint_name = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            sqlstate = getattr(exc.orig, "sqlstate", None)
            if sqlstate == "23P01" and constraint_name == "reservations_no_overlap":
                raise OverlapRejected(
                    f"{reservation.room.number} already has a confirmed reservation for these nights."
                ) from exc
            raise
        self._loaded[reservation.id] = reservation

    def find(self, reservation_id: str) -> Reservation | None:
        row = self.session.execute(
            text("""
                SELECT id, guest_name, guest_email, room, check_in, check_out, status, special_request, version
                FROM reservations WHERE id = :id
            """),
            {"id": reservation_id},
        ).mappings().first()
        if row is None:
            return None

        reservation = Reservation(
            row["id"],
            Guest(row["guest_name"], row["guest_email"]),
            self.rooms[row["room"]],
            DateRange(row["check_in"], row["check_out"]),
        )
        reservation.status = ReservationStatus(row["status"])
        reservation.special_request = row["special_request"] or ""
        reservation.version = dict(row["version"] or {})
        self._loaded[reservation.id] = reservation
        return reservation

    def count_confirmed(self, room: Room, stay: DateRange) -> int:
        return int(self.session.execute(
            text("""
                SELECT COUNT(*) FROM reservations
                WHERE room = :room AND status = 'Confirmed'
                  AND check_in < :check_out AND :check_in < check_out
            """),
            {"room": room.number, "check_in": stay.check_in, "check_out": stay.check_out},
        ).scalar_one())

    def save_changes(self) -> None:
        # Flush state changes into the caller-owned P11 transaction. The unit
        # of work, not this repository, decides whether that transaction commits.
        for reservation in self._loaded.values():
            self.session.execute(
                text("UPDATE reservations SET status = :status, special_request=:special_request, version=CAST(:version AS jsonb) WHERE id = :id"),
                {"status": reservation.status.value, "special_request": reservation.special_request,
                 "version": __import__("json").dumps(reservation.version), "id": reservation.id},
            )


class InMemoryIdempotencyStore:
    """Thread-safe test implementation of the Reservations idempotency contract."""

    def __init__(self) -> None:
        self._keys: dict[str, tuple[str, str | None]] = {}
        self._condition = Condition(Lock())

    def claim(self, key: str, request_hash: str) -> KeyClaim:
        with self._condition:
            if key not in self._keys:
                self._keys[key] = (request_hash, None)
                return KeyClaim(True)
            stored_hash, reservation_id = self._keys[key]
            # In tests, a concurrent duplicate waits for the first claimant to
            # complete or release, mirroring the database primary-key wait.
            while reservation_id is None and key in self._keys:
                self._condition.wait(timeout=5)
                stored_hash, reservation_id = self._keys.get(key, (stored_hash, None))
            if key not in self._keys:
                self._keys[key] = (request_hash, None)
                return KeyClaim(True)
            return KeyClaim(False, stored_hash, reservation_id)

    def complete(self, key: str, reservation_id: str) -> None:
        with self._condition:
            request_hash, _ = self._keys[key]
            self._keys[key] = (request_hash, reservation_id)
            self._condition.notify_all()

    def release(self, key: str) -> None:
        with self._condition:
            self._keys.pop(key, None)
            self._condition.notify_all()


class PostgresIdempotencyStore:
    """Key store sharing the exact SQLAlchemy session/transaction with reservations."""

    UNIQUE_VIOLATION = "23505"
    DEADLOCK_DETECTED = "40P01"

    def __init__(self, session) -> None:
        self.session = session

    def claim(self, key: str, request_hash: str) -> KeyClaim:
        # A failed PostgreSQL statement aborts its transaction. The nested
        # transaction supplies a savepoint so we can read the existing row.
        for attempt in range(2):
            try:
                with self.session.begin_nested():
                    self.session.execute(
                        text("""
                            INSERT INTO idempotency_keys (key, request_hash)
                            VALUES (:key, :request_hash)
                        """),
                        {"key": key, "request_hash": request_hash},
                    )
                return KeyClaim(True)
            except IntegrityError as exc:
                sqlstate = getattr(exc.orig, "sqlstate", None)
                if sqlstate == self.UNIQUE_VIOLATION:
                    stored = self.session.execute(
                        text("""
                            SELECT request_hash, reservation_id
                            FROM idempotency_keys WHERE key = :key
                        """),
                        {"key": key},
                    ).mappings().one()
                    return KeyClaim(False, stored["request_hash"], stored["reservation_id"])
                if sqlstate == self.DEADLOCK_DETECTED and attempt == 0:
                    continue
                raise
        raise RuntimeError("Idempotency key claim could not be completed")

    def complete(self, key: str, reservation_id: str) -> None:
        self.session.execute(
            text("UPDATE idempotency_keys SET reservation_id = :reservation_id WHERE key = :key"),
            {"key": key, "reservation_id": reservation_id},
        )

    def release(self, key: str) -> None:
        self.session.execute(text("DELETE FROM idempotency_keys WHERE key = :key"), {"key": key})

class PostgresSagaReservationActions:
    """Minimal reservation operations used by the saga; caller owns the transaction."""
    def __init__(self, session, rooms):
        self.session=session; self.rooms={room.number:room for room in rooms}
    def hold(self, reservation_id, guest_email, room_number, stay, guest_name="Guest"):
        from sqlalchemy import text
        self.session.execute(text("""INSERT INTO reservations(id,guest_name,guest_email,room,check_in,check_out,status)
          VALUES (:id,:name,:email,:room,:ci,:co,'Pending')"""),
          {"id":reservation_id,"name":guest_name,"email":guest_email,"room":room_number,"ci":stay.check_in,"co":stay.check_out})
    def confirm(self,reservation_id):
        from sqlalchemy import text
        changed=self.session.execute(text("UPDATE reservations SET status='Confirmed' WHERE id=:id AND status='Pending'"),{"id":reservation_id}).rowcount
        if changed != 1: raise RuntimeError("reservation is not pending")
    def release(self,reservation_id):
        from sqlalchemy import text
        self.session.execute(text("UPDATE reservations SET status='Cancelled' WHERE id=:id AND status IN ('Pending','Confirmed')"),{"id":reservation_id})
