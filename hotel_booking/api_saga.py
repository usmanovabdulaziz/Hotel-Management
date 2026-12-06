"""HTTP-facing PostgreSQL saga coordinator for reservation plus external deposit."""
from __future__ import annotations
import os
from datetime import date
from decimal import Decimal
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError

from hotel_booking.notifications import Confirmation
from hotel_booking.notifications.internal import OutboxNotificationSender
from hotel_booking.payments.internal import PostgresCardCompany
from hotel_booking.payments import ChargeStatus, RefundStatus
from hotel_booking.reservations import DateRange
from hotel_booking.reservations.internal import PostgresIdempotencyStore, PostgresSagaReservationActions
from hotel_booking.reservations.saga import PostgresSagaRepository, SagaState
from hotel_booking.rooms.internal import PostgresFrontDesk


def _problem(status: int, title: str, detail: str):
    return JSONResponse(status_code=status, media_type="application/problem+json", content={
        "type":"about:blank", "title":title, "status":status, "detail":detail,
    })

class PostgresSagaCoordinator:
    """Coordinates short hotel transactions around independently committed card operations."""
    def __init__(self, hotel_sessions, payment_sessions, rooms):
        self.hotel_sessions, self.payment_sessions, self.rooms = hotel_sessions, payment_sessions, rooms

    def finish(self, reservation_id: str, after_charge: bool = False) -> None:
        with self.hotel_sessions() as session:
            row=session.execute(text("SELECT * FROM saga_runs WHERE reservation_id=:id"),{"id":reservation_id}).mappings().first()
            if row is None: return
            row=dict(row)
        state=row["state"]
        if state in ("room_reserved","charged"):
            try:
                with self.payment_sessions() as ps, ps.begin():
                    charge=PostgresCardCompany(ps).charge(row["charge_request"],reservation_id,row["guest_email"],row["amount"])
            except OperationalError:
                # The card outcome may be unknown. Move to compensation; the refund
                # request will either refund the charge or void its stable request ID.
                with self.hotel_sessions() as hs, hs.begin():
                    hs.execute(text("UPDATE reservations SET status='Cancelled' WHERE id=:id AND status IN ('Pending','Confirmed')"),{"id":reservation_id})
                    PostgresSagaRepository(hs).transition(reservation_id,SagaState(state),SagaState.COMPENSATING,detail="card service unavailable")
                state="compensating"
            if state != "compensating" and after_charge and os.getenv("HOTEL_CRASH_AFTER_CHARGE")=="1": os._exit(1)
            if state == "compensating":
                pass
            elif charge.status==ChargeStatus.DECLINED:
                with self.hotel_sessions() as hs, hs.begin():
                    hs.execute(text("UPDATE reservations SET status='Cancelled' WHERE id=:id AND status='Pending'"),{"id":reservation_id})
                    PostgresSagaRepository(hs).transition(reservation_id,SagaState(state),SagaState.COMPENSATED,detail="deposit declined")
                    hs.execute(text("DELETE FROM idempotency_keys WHERE key=(SELECT idempotency_key FROM saga_runs WHERE reservation_id=:id) AND (SELECT idempotency_key FROM saga_runs WHERE reservation_id=:id) IS NOT NULL"),{"id":reservation_id})
                return
            elif charge.status==ChargeStatus.UNAVAILABLE:
                with self.hotel_sessions() as hs, hs.begin():
                    hs.execute(text("UPDATE reservations SET status='Cancelled' WHERE id=:id AND status='Pending'"),{"id":reservation_id})
                    PostgresSagaRepository(hs).transition(reservation_id,SagaState(state),SagaState.COMPENSATING,detail="card service unavailable")
                state="compensating"
            elif state == "room_reserved":
                with self.hotel_sessions() as hs, hs.begin():
                    PostgresSagaRepository(hs).transition(reservation_id,SagaState.ROOM_RESERVED,SagaState.CHARGED)
                state="charged"
        if state=="charged":
            with self.hotel_sessions() as hs, hs.begin():
                room_ok=PostgresFrontDesk(hs).is_in_service(row["room_number"])
                if room_ok:
                    hs.execute(text("UPDATE reservations SET status='Confirmed' WHERE id=:id AND status='Pending'"),{"id":reservation_id})
                    reservation_row=hs.execute(text("SELECT id,guest_email,room,check_in,check_out FROM reservations WHERE id=:id"),{"id":reservation_id}).mappings().one()
                    OutboxNotificationSender(hs).send_confirmation(Confirmation(reservation_row["id"],reservation_row["guest_email"],reservation_row["room"],reservation_row["check_in"],reservation_row["check_out"]))
                    PostgresSagaRepository(hs).transition(reservation_id,SagaState.CHARGED,SagaState.DONE)
                    hs.execute(text("UPDATE idempotency_keys SET reservation_id=:id WHERE key=(SELECT idempotency_key FROM saga_runs WHERE reservation_id=:id) AND (SELECT idempotency_key FROM saga_runs WHERE reservation_id=:id) IS NOT NULL"),{"id":reservation_id})
                    return
                hs.execute(text("UPDATE reservations SET status='Cancelled' WHERE id=:id AND status IN ('Pending','Confirmed')"),{"id":reservation_id})
                PostgresSagaRepository(hs).transition(reservation_id,SagaState.CHARGED,SagaState.COMPENSATING,detail="room withdrawn")
            state="compensating"
        if state=="compensating":
            with self.payment_sessions() as ps, ps.begin():
                refund=PostgresCardCompany(ps).refund(row["refund_request"],row["charge_request"],reservation_id,row["guest_email"],row["amount"])
            if refund.status==RefundStatus.UNAVAILABLE:
                return
            target=SagaState.STUCK if refund.status==RefundStatus.REFUSED else SagaState.COMPENSATED
            detail=f"refund {row['refund_request']} refused: the card is closed" if target==SagaState.STUCK else None
            with self.hotel_sessions() as hs, hs.begin():
                PostgresSagaRepository(hs).transition(reservation_id,SagaState.COMPENSATING,target,detail=detail)
                if target==SagaState.COMPENSATED:
                    hs.execute(text("DELETE FROM idempotency_keys WHERE key=(SELECT idempotency_key FROM saga_runs WHERE reservation_id=:id) AND (SELECT idempotency_key FROM saga_runs WHERE reservation_id=:id) IS NOT NULL"),{"id":reservation_id})

    def recover_unfinished(self) -> None:
        with self.hotel_sessions() as hs:
            ids=[r[0] for r in hs.execute(text("SELECT reservation_id FROM saga_runs WHERE state IN ('room_reserved','charged','compensating') ORDER BY reservation_id"))]
        for reservation_id in ids:
            try: self.finish(reservation_id)
            except Exception as exc: print(f"saga recovery deferred for {reservation_id}: {exc}")

    def book(self, payload: dict, idempotency_key: str | None, request_hash: str):
        try:
            stay=DateRange(date.fromisoformat(payload["checkIn"]),date.fromisoformat(payload["checkOut"]))
            if not stay.is_valid(): return _problem(400,"InvalidDates","Check-out must be after check-in.")
            room=next((r for r in self.rooms if r.number==payload["room"]),None)
            if room is None: return _problem(404,"NotFound","Room was not found.")
            with self.hotel_sessions() as hs, hs.begin():
                keys=PostgresIdempotencyStore(hs)
                if idempotency_key:
                    claim=keys.claim(idempotency_key,request_hash)
                    if not claim.claimed:
                        if claim.stored_hash!=request_hash: return _problem(422,"IdempotencyKeyReused","This key was used for a different request.")
                        if claim.stored_reservation_id is None:
                            response=_problem(409,"BookingInProgress","The booking saga is still running. Retry with the same key.")
                            response.headers["Retry-After"]="1"; return response
                        replay=JSONResponse(status_code=201,content={"id":claim.stored_reservation_id,"status":"Confirmed","notificationFailed":False})
                        replay.headers["X-Idempotent-Replay"]="true"
                        return replay
                next_id=hs.execute(text("SELECT nextval('reservation_ids')")).scalar_one()
                reservation_id=f"R{next_id}"
                amount=Decimal(stay.nights())*Decimal("120.00")
                PostgresSagaReservationActions(hs,self.rooms).hold(reservation_id,payload["email"],room.number,stay,payload["guestName"])
                PostgresSagaRepository(hs).create(reservation_id,{"guest_email":payload["email"],"room_number":room.number,"nights":stay.nights(),"amount":amount,"charge_request":f"c-{reservation_id}","refund_request":f"r-{reservation_id}"})
                if idempotency_key:
                    hs.execute(text("UPDATE saga_runs SET idempotency_key=:key WHERE reservation_id=:id"),{"key":idempotency_key,"id":reservation_id})
            self.finish(reservation_id,after_charge=True)
            with self.hotel_sessions() as hs:
                row=hs.execute(text("SELECT state,detail FROM saga_runs WHERE reservation_id=:id"),{"id":reservation_id}).mappings().one()
            if row["state"]=="done":
                if idempotency_key:
                    with self.hotel_sessions() as hs, hs.begin(): hs.execute(text("UPDATE idempotency_keys SET reservation_id=:id WHERE key=:key"),{"id":reservation_id,"key":idempotency_key})
                return JSONResponse(status_code=201,content={"id":reservation_id,"status":"Confirmed","notificationFailed":False})
            if row["state"]=="compensated":
                if idempotency_key:
                    with self.hotel_sessions() as hs, hs.begin(): hs.execute(text("DELETE FROM idempotency_keys WHERE key=:key"),{"key":idempotency_key})
                if row["detail"]=="room withdrawn": return _problem(409,"RoomWithdrawn","The room was withdrawn after the deposit; the deposit has been refunded.")
                if row["detail"]=="card service unavailable": return _problem(503,"PaymentsUnavailable","The card service was unavailable; the pending charge was voided.")
                return _problem(402,"DepositDeclined","The card company declined the deposit.")
            return _problem(409,"DepositUnconfirmed",row["detail"] or "The deposit could not be confirmed; staff review is required.")
        except IntegrityError:
            return _problem(409,"Unavailable","The room is not available for these dates.")
        except OperationalError:
            return _problem(503,"PaymentsUnavailable","A required database is unavailable; retry with the same idempotency key.")
