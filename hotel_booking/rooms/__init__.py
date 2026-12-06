"""Rooms public contracts: room data, catalog and live front-desk serviceability."""
from typing import Protocol
from hotel_booking.rooms.catalog import Room, RoomCatalog

class FrontDesk(Protocol):
    def is_in_service(self, room_number: str) -> bool: ...

__all__=["Room","RoomCatalog","FrontDesk"]
