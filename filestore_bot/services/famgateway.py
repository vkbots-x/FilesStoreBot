"""Small async adapter around the official :mod:`famgateway` SDK."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from famgateway import FamGateway

from ..config import Settings

@dataclass(slots=True)
class FamGatewayOrder:
    """A created FamGateway payment order."""

    order_id: str
    qr_url: str
    checkout_url: str
    amount: float
    payable_amount: float


@dataclass(slots=True)
class FamGatewayStatus:
    """Public polling status for an order."""

    status: str
    order_id: str
    amount: str | None
    transaction_id: str | None = None
    utr: str | None = None
    sender_name: str | None = None

    @property
    def is_paid(self) -> bool:
        return self.status in {"success", "paid", "completed"}

    @property
    def is_expired(self) -> bool:
        return self.status in {"expired", "cancelled"}


class FamGatewayService:
    """Async adapter because the FamGateway SDK is synchronous."""

    def __init__(self, settings: Settings) -> None:
        self._client = FamGateway(api_key=settings.fmg_api_key)

    async def create_order(
        self,
        amount: float,
        user_id: int,
        customer_name: str | None = None,
    ) -> FamGatewayOrder:
        """Create a FamGateway payment order for a subscription pack."""
        order = await asyncio.to_thread(
            self._client.create_order,
            amount=amount,
            customer_name=customer_name or f"User {user_id}",
        )
        return FamGatewayOrder(
            order_id=order.order_id,
            qr_url=order.qr_url,
            checkout_url=order.checkout_url,
            amount=float(order.payable_amount),
            payable_amount=float(order.payable_amount),
        )

    async def get_status(self, order_id: str) -> FamGatewayStatus:
        """Poll public checkout status for an order (no API key needed)."""
        status = await asyncio.to_thread(self._client.get_status, order_id)
        state = str(getattr(status, "status", "")).lower()
        if status.is_paid:
            state = "success"
        elif status.is_expired:
            state = "expired"
        elif state not in {"success", "paid", "completed", "expired", "cancelled"}:
            state = "pending"
        return FamGatewayStatus(
            status=state,
            order_id=str(getattr(status, "order_id", order_id)),
            amount=getattr(status, "amount", None),
            transaction_id=getattr(status, "transaction_id", None),
            utr=getattr(status, "utr", None),
            sender_name=getattr(status, "sender_name", None),
        )

