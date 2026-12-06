"""Payments public contract: external card-company operations."""
from __future__ import annotations
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Protocol

class ChargeStatus(Enum):
    CHARGED = "Charged"
    DECLINED = "Declined"
    UNAVAILABLE = "Unavailable"
class RefundStatus(Enum):
    REFUNDED = "Refunded"
    REFUSED = "Refused"
    UNAVAILABLE = "Unavailable"
@dataclass(frozen=True)
class ChargeResult:
    status: ChargeStatus
    request_id: str
@dataclass(frozen=True)
class RefundResult:
    status: RefundStatus
    request_id: str
class CardCompany(Protocol):
    def charge(self, request_id: str, reservation_id: str, guest_email: str, amount: Decimal) -> ChargeResult: ...
    def refund(self, request_id: str, charge_request: str, reservation_id: str, guest_email: str, amount: Decimal) -> RefundResult: ...

__all__=["ChargeStatus","RefundStatus","ChargeResult","RefundResult","CardCompany"]
