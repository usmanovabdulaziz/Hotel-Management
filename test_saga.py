import unittest
from decimal import Decimal
from hotel_booking.payments.internal import InMemoryCardCompany, ChargeStatus
from hotel_booking.reservations.saga import BookingSaga, InMemorySagaRepository, SagaState
from hotel_booking.reservations.domain import DateRange
from datetime import date

class Reservations:
    def __init__(self): self.rows={}
    def hold(self,rid,email,room,stay,guest_name="Guest"): self.rows[rid]={"status":"Pending","room":room}
    def confirm(self,rid): self.rows[rid]["status"]="Confirmed"
    def release(self,rid): self.rows[rid]["status"]="Cancelled"
class FrontDesk:
    def __init__(self,active=True): self.active=active
    def is_in_service(self,room): return self.active

class SagaTests(unittest.TestCase):
    def make(self,active=True,closed=()):
        self.res=Reservations(); self.cards=InMemoryCardCompany(closed_cards=closed); self.repo=InMemorySagaRepository()
        self.saga=BookingSaga(self.res,FrontDesk(active),self.cards,self.repo)
    def test_successful_booking_confirms_after_charge(self):
        self.make(); result=self.saga.start("R101","maya@example.com","R7",DateRange(date(2026,11,12),date(2026,11,14)))
        self.assertEqual(result.outcome,"Booked"); self.assertEqual(self.res.rows["R101"]["status"],"Confirmed")
    def test_declined_charge_releases_pending_room(self):
        self.make(); result=self.saga.start("R102","ali@example.com","R7",DateRange(date(2026,11,12),date(2026,11,14)))
        self.assertEqual(result.outcome,"DepositDeclined"); self.assertEqual(self.res.rows["R102"]["status"],"Cancelled")
        self.assertEqual(self.repo.get("R102")["state"],SagaState.COMPENSATED.value)
    def test_withdrawn_room_refunds_deposit(self):
        self.make(active=False); result=self.saga.start("R103","maya@example.com","R8",DateRange(date(2026,11,12),date(2026,11,14)))
        self.assertEqual(result.outcome,"RoomWithdrawn"); self.assertEqual(self.cards.balances["maya@example.com"],Decimal("500"))
    def test_closed_card_refund_becomes_stuck(self):
        self.make(active=False,closed=("nora@example.com",)); result=self.saga.start("R104","nora@example.com","R8",DateRange(date(2026,11,12),date(2026,11,14)))
        self.assertEqual(result.outcome,"DepositUnconfirmed"); self.assertEqual(self.repo.get("R104")["state"],SagaState.STUCK.value)
    def test_recovery_reuses_existing_charge_request_id(self):
        self.make(); self.res.hold("R105","maya@example.com","R7",DateRange(date(2026,11,12),date(2026,11,14)))
        self.repo.create("R105",{"guest_email":"maya@example.com","room_number":"R7","nights":2,"amount":Decimal("240"),"charge_request":"c-R105","refund_request":"r-R105"})
        self.cards.charge("c-R105","R105","maya@example.com",Decimal("240"))
        before=self.cards.balances["maya@example.com"]
        self.saga.resume("R105")
        self.assertEqual(self.cards.balances["maya@example.com"],before)
        self.assertEqual(self.repo.get("R105")["state"],SagaState.DONE.value)

class CardCompanyIdempotencyTests(unittest.TestCase):
    def test_repeated_charge_request_debits_balance_once(self):
        company=InMemoryCardCompany(); before=company.balances["maya@example.com"]
        first=company.charge("c-R201","R201","maya@example.com",Decimal("240"))
        second=company.charge("c-R201","R201","maya@example.com",Decimal("240"))
        self.assertEqual(first,second); self.assertEqual(company.balances["maya@example.com"],before-Decimal("240"))
    def test_repeated_refund_request_credits_balance_once(self):
        company=InMemoryCardCompany(); company.charge("c-R202","R202","maya@example.com",Decimal("240"))
        company.refund("r-R202","c-R202","R202","maya@example.com",Decimal("240"))
        company.refund("r-R202","c-R202","R202","maya@example.com",Decimal("240"))
        self.assertEqual(company.balances["maya@example.com"],Decimal("500"))
    def test_refund_of_missing_charge_voids_late_charge(self):
        company=InMemoryCardCompany()
        company.refund("r-R203","c-R203","R203","maya@example.com",Decimal("240"))
        result=company.charge("c-R203","R203","maya@example.com",Decimal("240"))
        self.assertEqual(result.status,ChargeStatus.DECLINED)
        self.assertEqual(company.balances["maya@example.com"],Decimal("500"))
