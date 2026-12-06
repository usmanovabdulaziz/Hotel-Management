"""Booking saga orchestration across the hotel database and external card company."""
from __future__ import annotations
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from hotel_booking.payments import CardCompany, ChargeStatus, RefundStatus
from hotel_booking.rooms import FrontDesk
from threading import RLock

class SagaState(Enum): ROOM_RESERVED="room_reserved"; CHARGED="charged"; DONE="done"; COMPENSATING="compensating"; COMPENSATED="compensated"; STUCK="stuck"
@dataclass(frozen=True)
class SagaOutcome:
    outcome: str
    reservation_id: str
    detail: str = ""

class LostRace(Exception): pass

class InMemorySagaRepository:
    def __init__(self): self.rows={}; self._lock=RLock()
    def create(self, reservation_id, data):
        with self._lock:
            if reservation_id in self.rows: raise LostRace(reservation_id)
            self.rows[reservation_id]={**data,"reservation_id":reservation_id,"state":SagaState.ROOM_RESERVED.value}
    def get(self, reservation_id):
        with self._lock: return dict(self.rows[reservation_id])
    def transition(self, reservation_id, old, new, **updates):
        with self._lock:
            row=self.rows[reservation_id]
            if row["state"] != old.value: raise LostRace(reservation_id)
            row.update(updates); row["state"]=new.value
    def unfinished(self):
        with self._lock: return [dict(r) for r in self.rows.values() if r["state"] in {SagaState.ROOM_RESERVED.value,SagaState.CHARGED.value,SagaState.COMPENSATING.value}]

class BookingSaga:
    """Coordinates hold -> charge -> confirm; compensation is a refund, never rollback."""
    def __init__(self, reservations, front_desk: FrontDesk, card_company: CardCompany, repository, amount_per_night=Decimal("120.00"), crash_after_charge=False):
        self.reservations,self.front_desk,self.card_company,self.repository=reservations,front_desk,card_company,repository
        self.amount_per_night,self.crash_after_charge=amount_per_night,crash_after_charge
    def start(self, reservation_id, guest_email, room_number, stay, idempotency_key=None, guest_name="Guest"):
        nights = stay.nights() if hasattr(stay, "nights") else int(stay)
        amount=self.amount_per_night*Decimal(nights)
        self.reservations.hold(reservation_id,guest_email,room_number,stay,guest_name)
        self.repository.create(reservation_id,{"guest_email":guest_email,"room_number":room_number,"nights":nights,"amount":amount,"charge_request":f"c-{reservation_id}","refund_request":f"r-{reservation_id}"})
        return self.resume(reservation_id)
    def resume(self, reservation_id):
        row=self.repository.get(reservation_id); state=SagaState(row["state"])
        if state == SagaState.ROOM_RESERVED:
            charge=self.card_company.charge(row["charge_request"],reservation_id,row["guest_email"],row["amount"])
            if self.crash_after_charge:
                import os; os._exit(1)
            if charge.status == ChargeStatus.DECLINED:
                self.reservations.release(reservation_id)
                self.repository.transition(reservation_id,SagaState.ROOM_RESERVED,SagaState.COMPENSATED)
                return SagaOutcome("DepositDeclined",reservation_id)
            if charge.status == ChargeStatus.UNAVAILABLE:
                self.repository.transition(reservation_id,SagaState.ROOM_RESERVED,SagaState.COMPENSATING)
                return self._compensate(reservation_id)
            self.repository.transition(reservation_id,SagaState.ROOM_RESERVED,SagaState.CHARGED)
            state=SagaState.CHARGED
        if state == SagaState.CHARGED:
            if self.front_desk.is_in_service(row["room_number"]):
                self.reservations.confirm(reservation_id)
                self.repository.transition(reservation_id,SagaState.CHARGED,SagaState.DONE)
                return SagaOutcome("Booked",reservation_id)
            self.repository.transition(reservation_id,SagaState.CHARGED,SagaState.COMPENSATING)
            self.reservations.release(reservation_id)
            return self._compensate(reservation_id)
        if state == SagaState.COMPENSATING: return self._compensate(reservation_id)
        if state == SagaState.DONE: return SagaOutcome("Booked",reservation_id)
        if state == SagaState.STUCK: return SagaOutcome("DepositUnconfirmed",reservation_id,"refund refused")
        return SagaOutcome("DepositDeclined",reservation_id)
    def _compensate(self,reservation_id):
        row=self.repository.get(reservation_id)
        result=self.card_company.refund(row["refund_request"],row["charge_request"],reservation_id,row["guest_email"],row["amount"])
        if result.status == RefundStatus.REFUSED:
            self.repository.transition(reservation_id,SagaState.COMPENSATING,SagaState.STUCK,detail=f"refund {row['refund_request']} refused: the card is closed")
            return SagaOutcome("DepositUnconfirmed",reservation_id,"refund refused: the card is closed")
        if result.status == RefundStatus.UNAVAILABLE:
            return SagaOutcome("DepositUnconfirmed",reservation_id,"refund service unavailable")
        self.repository.transition(reservation_id,SagaState.COMPENSATING,SagaState.COMPENSATED)
        return SagaOutcome("RoomWithdrawn",reservation_id)
    def resume_unfinished(self):
        return [self.resume(row["reservation_id"]) for row in self.repository.unfinished()]

class PostgresSagaRepository:
    """CAS-protected saga state stored in the same hotel database as reservation steps."""
    def __init__(self, session): self.session=session
    def create(self, reservation_id, data):
        from sqlalchemy import text
        self.session.execute(text("""INSERT INTO saga_runs
          (reservation_id,state,guest_email,room_number,nights,amount,charge_request,refund_request)
          VALUES (:id,'room_reserved',:email,:room,:nights,:amount,:charge,:refund)"""),
          {"id":reservation_id,"email":data["guest_email"],"room":data["room_number"],"nights":data["nights"],"amount":data["amount"],"charge":data["charge_request"],"refund":data["refund_request"]})
    def get(self, reservation_id):
        from sqlalchemy import text
        row=self.session.execute(text("SELECT * FROM saga_runs WHERE reservation_id=:id"),{"id":reservation_id}).mappings().one()
        return dict(row)
    def transition(self,reservation_id,old,new,**updates):
        from sqlalchemy import text
        values={"id":reservation_id,"old":old.value,"new":new.value,"detail":updates.get("detail")}
        changed=self.session.execute(text("UPDATE saga_runs SET state=:new,detail=COALESCE(:detail,detail),updated_at=now() WHERE reservation_id=:id AND state=:old"),values).rowcount
        if changed != 1: raise LostRace(reservation_id)
    def unfinished(self):
        from sqlalchemy import text
        return [dict(r) for r in self.session.execute(text("SELECT * FROM saga_runs WHERE state IN ('room_reserved','charged','compensating') ORDER BY reservation_id")).mappings()]
