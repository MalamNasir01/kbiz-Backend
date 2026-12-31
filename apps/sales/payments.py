from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from django.utils import timezone

from apps.accounts.models import User
from apps.sales.models import Payment, Sale


@dataclass(frozen=True)
class PaymentRequest:
    sale: Sale
    method: str
    amount_kobo: int
    recorded_by: User | None
    reference: str = ""
    shift_id: UUID | None = None
    recorded_at: datetime | None = None


class BasePaymentProvider(ABC):
    """
    Payment recording abstraction so an online payment gateway (e.g. Paystack/Flutterwave)
    can be plugged in later without altering checkout or stock ledger logic.
    """

    provider_code: str

    @abstractmethod
    def record_payment(self, req: PaymentRequest) -> Payment:
        raise NotImplementedError


class ManualPaymentProvider(BasePaymentProvider):
    provider_code = "manual"

    def record_payment(self, req: PaymentRequest) -> Payment:
        return Payment.objects.create(
            sale=req.sale,
            business_unit_id=req.sale.business_unit_id,
            method=req.method,
            amount_kobo=req.amount_kobo,
            provider=self.provider_code,
            reference=req.reference,
            shift_id=req.shift_id,
            recorded_by=req.recorded_by if getattr(req.recorded_by, "is_authenticated", False) else None,
            recorded_at=req.recorded_at or timezone.now(),
        )


def get_payment_provider(provider_code: str = "manual") -> BasePaymentProvider:
    if provider_code == "manual":
        return ManualPaymentProvider()
    raise ValueError(f"Unsupported payment provider: {provider_code}")
