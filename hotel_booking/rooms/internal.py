from __future__ import annotations

from sqlalchemy import text

from hotel_booking.rooms.catalog import Room


class InMemoryRoomCatalog:
    """List-based catalog used by demos and tests."""

    def __init__(self, rooms: list[Room]) -> None:
        self._rooms = list(rooms)

    def all(self) -> list[Room]:
        return list(self._rooms)


class PostgresRoomCatalog:
    """PostgreSQL-backed room catalog; SQL stays inside the Rooms module."""

    def __init__(self, engine) -> None:
        self.engine = engine

    def all(self) -> list[Room]:
        with self.engine.connect() as connection:
            rows = connection.execute(
                text("SELECT number, room_type FROM rooms ORDER BY number")
            ).mappings().all()
        return [Room(row["number"], row["room_type"]) for row in rows]

class PostgresFrontDesk:
    """Reads live room serviceability from the hotel database."""
    def __init__(self, session): self.session=session
    def is_in_service(self, room_number: str) -> bool:
        from sqlalchemy import text
        row=self.session.execute(text("SELECT in_service FROM rooms WHERE number=:room"),{"room":room_number}).first()
        return bool(row and row[0])

class InMemoryFrontDesk:
    def __init__(self, rooms=None): self.status={room:True for room in (rooms or [])}
    def is_in_service(self, room_number): return self.status.get(room_number,False)
    def set_in_service(self, room_number, value): self.status[room_number]=bool(value)
