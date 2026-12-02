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
