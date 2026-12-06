from __future__ import annotations
from decimal import Decimal
from threading import Lock
from sqlalchemy import text
from hotel_booking.payments import ChargeStatus, RefundStatus, ChargeResult, RefundResult

class InMemoryCardCompany:
    def __init__(self, balances=None, closed_cards=None):
        self.balances = dict(balances or {"maya@example.com":Decimal("500"),"omar@example.com":Decimal("500"),"nora@example.com":Decimal("500"),"ali@example.com":Decimal("100")})
        self.closed_cards = set(closed_cards or ())
        self.charges, self.refunds = {}, {}
        self._lock = Lock()
    def charge(self, request_id, reservation_id, guest_email, amount):
        with self._lock:
            if request_id in self.charges: return self.charges[request_id]
            if guest_email not in self.balances or self.balances[guest_email] < amount:
                result = ChargeResult(ChargeStatus.DECLINED, request_id)
            else:
                self.balances[guest_email] -= amount
                result = ChargeResult(ChargeStatus.CHARGED, request_id)
            self.charges[request_id] = result
            return result
    def refund(self, request_id, charge_request, reservation_id, guest_email, amount):
        with self._lock:
            if request_id in self.refunds: return self.refunds[request_id]
            charge = self.charges.get(charge_request)
            if charge is None:
                # Persist a declined marker even if the card is closed: a delayed charge retry is voided.
                self.charges[charge_request] = ChargeResult(ChargeStatus.DECLINED, charge_request)
            if guest_email in self.closed_cards:
                result = RefundResult(RefundStatus.REFUSED, request_id)
            elif charge is None or charge.status != ChargeStatus.CHARGED:
                result = RefundResult(RefundStatus.REFUNDED, request_id)
            else:
                self.balances[guest_email] += amount
                result = RefundResult(RefundStatus.REFUNDED, request_id)
            self.refunds[request_id] = result
            return result

class PostgresCardCompany:
    def __init__(self, session): self.session = session
    def charge(self, request_id, reservation_id, guest_email, amount):
        self.session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:id))"), {"id":request_id})
        old = self.session.execute(text("SELECT status FROM charges WHERE request_id=:id"), {"id":request_id}).first()
        if old: return ChargeResult(ChargeStatus(old[0]), request_id)
        row = self.session.execute(text("UPDATE accounts SET balance=balance-:amount WHERE guest_email=:email AND closed=false AND balance>=:amount RETURNING guest_email"), {"amount":amount,"email":guest_email}).first()
        status = ChargeStatus.CHARGED if row else ChargeStatus.DECLINED
        self.session.execute(text("INSERT INTO charges(request_id,reservation_id,guest_email,amount,status) VALUES (:id,:rid,:email,:amount,:status) ON CONFLICT(request_id) DO NOTHING"), {"id":request_id,"rid":reservation_id,"email":guest_email,"amount":amount,"status":status.value})
        return ChargeResult(status, request_id)
    def refund(self, request_id, charge_request, reservation_id, guest_email, amount):
        self.session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:id))"), {"id":charge_request})
        self.session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:id))"), {"id":request_id})
        old = self.session.execute(text("SELECT status FROM refunds WHERE request_id=:id"), {"id":request_id}).first()
        if old: return RefundResult(RefundStatus(old[0]), request_id)
        charge = self.session.execute(text("SELECT status FROM charges WHERE request_id=:id FOR UPDATE"), {"id":charge_request}).first()
        if charge is None:
            # Refund can arrive before a delayed charge request; reserve its ID as void.
            self.session.execute(text("INSERT INTO charges(request_id,reservation_id,guest_email,amount,status) VALUES (:id,:rid,:email,:amount,:status)"), {"id":charge_request,"rid":reservation_id,"email":guest_email,"amount":amount,"status":ChargeStatus.DECLINED.value})
            charge_status = ChargeStatus.DECLINED.value
        else:
            charge_status = charge[0]
        account = self.session.execute(text("SELECT closed FROM accounts WHERE guest_email=:email FOR UPDATE"), {"email":guest_email}).first()
        if account is None or account[0]: status = RefundStatus.REFUSED
        else:
            if charge_status == ChargeStatus.CHARGED.value:
                self.session.execute(text("UPDATE accounts SET balance=balance+:amount WHERE guest_email=:email"), {"amount":amount,"email":guest_email})
            status = RefundStatus.REFUNDED
        self.session.execute(text("INSERT INTO refunds(request_id,charge_request,reservation_id,guest_email,amount,status) VALUES (:id,:charge,:rid,:email,:amount,:status)"), {"id":request_id,"charge":charge_request,"rid":reservation_id,"email":guest_email,"amount":amount,"status":status.value})
        return RefundResult(status, request_id)

