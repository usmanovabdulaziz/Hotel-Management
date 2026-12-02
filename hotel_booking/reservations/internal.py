from __future__ import annotations

from sqlalchemy import text

from hotel_booking.reservations.domain import (
    DateRange, Guest, Reservation, ReservationStatus,
)
from hotel_booking.rooms import Room


class InMemoryReservationStore:
    """List-based store used by demos and tests."""

    def __init__(self) -> None:
        self._rows: list[Reservation] = []

    def count(self) -> int:
        return len(self._rows)

    def has_overlap(self, room: Room, stay: DateRange) -> bool:
        return any(row.blocks(room, stay) for row in self._rows)

    def save(self, reservation: Reservation) -> None:
        self._rows.append(reservation)

    def find(self, reservation_id: str) -> Reservation | None:
        return next((row for row in self._rows if row.id == reservation_id), None)

    def count_confirmed(self, room: Room, stay: DateRange) -> int:
        return sum(1 for row in self._rows if row.blocks(room, stay))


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

    def has_overlap(self, room: Room, stay: DateRange) -> bool:
        result = self.session.execute(
            text("""
                SELECT EXISTS (
                    SELECT 1 FROM reservations
                    WHERE room = :room
                      AND status = 'Confirmed'
                      AND check_in < :check_out
                      AND :check_in < check_out
                )
            """),
            {"room": room.number, "check_in": stay.check_in, "check_out": stay.check_out},
        ).scalar_one()
        return bool(result)

    def save(self, reservation: Reservation) -> None:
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
        self._loaded[reservation.id] = reservation

    def find(self, reservation_id: str) -> Reservation | None:
        row = self.session.execute(
            text("""
                SELECT id, guest_name, guest_email, room, check_in, check_out, status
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
        for reservation in self._loaded.values():
            self.session.execute(
                text("UPDATE reservations SET status = :status WHERE id = :id"),
                {"status": reservation.status.value, "id": reservation.id},
            )
        self.session.commit()
