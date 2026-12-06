"""Transactional outbox writer and relay. The outbox row is committed with the booking."""
from __future__ import annotations
from sqlalchemy import text
from hotel_booking.notifications import Confirmation

class PostgresOutbox:
    def __init__(self, session): self.session = session

    def enqueue(self, message: Confirmation) -> None:
        self.session.execute(text("""INSERT INTO outbox
          (id, reservation_id, guest_email, room_number, check_in, check_out)
          VALUES (:id,:rid,:email,:room,:ci,:co) ON CONFLICT (id) DO NOTHING"""), {
            "id": f"confirmation-{message.reservation_id}", "rid": message.reservation_id,
            "email": message.guest_email, "room": message.room_number,
            "ci": message.check_in, "co": message.check_out})

    def pending(self, limit: int = 100):
        return self.session.execute(text("""SELECT id,reservation_id,guest_email,room_number,check_in,check_out
          FROM outbox WHERE sent_at IS NULL ORDER BY created_at LIMIT :limit FOR UPDATE SKIP LOCKED"""),
          {"limit": limit}).mappings().all()

    def mark_sent(self, message_id: str) -> None:
        self.session.execute(text("UPDATE outbox SET sent_at=now() WHERE id=:id"), {"id": message_id})

class OutboxRelay:
    def __init__(self, session_factory, broker): self.session_factory, self.broker = session_factory, broker
    def relay_once(self, limit: int = 100) -> int:
        from datetime import date
        from hotel_booking.notifications import Confirmation
        sent = 0
        with self.session_factory() as session, session.begin():
            rows = PostgresOutbox(session).pending(limit)
            for row in rows:
                self.broker.publish(Confirmation(row["reservation_id"], row["guest_email"], row["room_number"], row["check_in"], row["check_out"]))
                PostgresOutbox(session).mark_sent(row["id"])
                sent += 1
        return sent
