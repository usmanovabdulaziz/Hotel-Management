"""Idempotent email consumer; duplicate stream delivery cannot duplicate an email record."""
from __future__ import annotations
import json
from sqlalchemy import text
from hotel_booking.notifications.broker import RedisStreamBroker

class PostgresEmailService:
    def __init__(self, session_factory, broker, sender=None):
        self.session_factory, self.broker, self.sender = session_factory, broker, sender or (lambda _message: None)

    def process_once(self, consumer: str = "worker-1", count: int = 10, block_ms: int = 1000) -> int:
        processed = 0
        for _stream, messages in self.broker.read(consumer, count, block_ms):
            for message_id, fields in messages:
                confirmation = RedisStreamBroker.decode(fields["payload"])
                with self.session_factory() as session, session.begin():
                    exists = session.execute(text("SELECT 1 FROM emails WHERE note_id=:id"), {"id": confirmation.reservation_id}).first()
                    if exists is None:
                        self.sender(confirmation)
                        session.execute(text("INSERT INTO emails(note_id,guest_email,sent_at) VALUES (:id,:email,now())"),
                                        {"id": confirmation.reservation_id, "email": confirmation.guest_email})
                self.broker.acknowledge(message_id)
                processed += 1
        return processed
