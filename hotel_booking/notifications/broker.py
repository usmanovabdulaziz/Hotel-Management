"""Redis Streams broker adapter for durable confirmation delivery."""
from __future__ import annotations
import json
from typing import Protocol
from hotel_booking.notifications import Confirmation

class MessageBroker(Protocol):
    def publish(self, message: Confirmation) -> str: ...
    def read(self, consumer: str, count: int = 10, block_ms: int = 1000): ...
    def acknowledge(self, message_id: str) -> None: ...

class RedisStreamBroker:
    def __init__(self, redis, stream: str = "hotel:confirmations", group: str = "email-workers"):
        self.redis, self.stream, self.group = redis, stream, group
        try:
            redis.xgroup_create(stream, group, id="0", mkstream=True)
        except Exception as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    def publish(self, message: Confirmation) -> str:
        return self.redis.xadd(self.stream, {"payload": json.dumps({
            "reservation_id": message.reservation_id, "guest_email": message.guest_email,
            "room_number": message.room_number, "check_in": message.check_in.isoformat(),
            "check_out": message.check_out.isoformat(),
        })})

    def read(self, consumer: str, count: int = 10, block_ms: int = 1000):
        # Recover entries left pending by a worker that crashed before ACK.
        if hasattr(self.redis, "xautoclaim"):
            claimed = self.redis.xautoclaim(self.stream, self.group, consumer,
                                            min_idle_time=30000, start_id="0-0", count=count)
            if len(claimed) > 1 and claimed[1]:
                return [(self.stream, claimed[1])]
        return self.redis.xreadgroup(self.group, consumer, {self.stream: ">"}, count=count, block=block_ms)

    def acknowledge(self, message_id: str) -> None:
        self.redis.xack(self.stream, self.group, message_id)

    @staticmethod
    def decode(payload: str) -> Confirmation:
        from datetime import date
        item = json.loads(payload)
        return Confirmation(item["reservation_id"], item["guest_email"], item["room_number"],
                            date.fromisoformat(item["check_in"]), date.fromisoformat(item["check_out"]))
