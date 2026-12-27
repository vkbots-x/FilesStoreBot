"""FamGateway UPI handlers for the main FilesStore bot."""

from __future__ import annotations

import asyncio
import logging

from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from pyrogram.enums import ParseMode

from ..config import Settings
from ..services.famgateway import FamGatewayService
from ..services.subscriptions import SubscriptionService

logger = logging.getLogger(__name__)


def _amount(value) -> float | None:
    if value is None:
        return None
    try:
        parsed = float(str(value).replace(",", "").replace("₹", "").strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def register_famgateway_handlers(
    app: Client,
    settings: Settings,
    subscriptions: SubscriptionService,
    famgateway: FamGatewayService,
) -> asyncio.Task:
    @app.on_callback_query(filters.regex(r"^fmg:pay:([a-z0-9_-]+)$"))
    async def create_payment_handler(_client: Client, query) -> None:
        pack = await subscriptions.get_pack(query.matches[0].group(1))
        if not pack:
            await query.answer("That plan is no longer available.", show_alert=True)
            return
        try:
            amount = float(pack["upi_amount"])
            if amount <= 0:
                raise ValueError("UPI amount must be positive")
            order = await famgateway.create_order(
                amount, query.from_user.id, query.from_user.first_name
            )
            await subscriptions.save_famgateway_pending(
                query.from_user.id, pack["id"], order.order_id, order.payable_amount
            )
            keyboard = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("Open web checkout", url=order.checkout_url)],
                    [
                        InlineKeyboardButton(
                            "Check payment status",
                            callback_data=f"fmg:status:{order.order_id}",
                        )
                    ],
                    [
                        InlineKeyboardButton(
                            "Cancel", callback_data=f"fmg:cancel:{order.order_id}"
                        )
                    ],
                ]
            )
            caption = (
                f"*UPI payment created*\n\nPlan: {pack['name']}\n"
                f"Amount: ₹{order.payable_amount:.2f}\nOrder ID: `{order.order_id}`\n\n"
                "Scan the QR code or use the payment button. Payment is checked automatically."
            )
            await query.answer()
            photo = await query.message.reply_photo(
                order.qr_url,
                caption=caption,
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=keyboard,
            )
            await subscriptions.set_famgateway_message(
                order.order_id, query.message.chat.id, photo.id
            )
        except Exception:
            logger.exception("Could not create FamGateway order")
            await query.answer(
                "Could not create a UPI order. Please try again.", show_alert=True
            )

    @app.on_callback_query(filters.regex(r"^fmg:status:([A-Za-z0-9_-]+)$"))
    async def status_handler(_client: Client, query) -> None:
        await query.answer("Checking payment...")
        try:
            settled = await _settle_order(
                app,
                settings,
                query.from_user.id,
                query.matches[0].group(1),
                subscriptions,
                famgateway,
                query.message,
            )
            if settled in {"pending", "processing"}:
                await query.message.edit_caption(
                    "Payment is still pending or being finalized. Please check again in a few seconds.",
                    parse_mode=ParseMode.MARKDOWN,
                )
            elif settled == "missing":
                await query.message.edit_caption(
                    "This payment order is no longer pending. Check your subscription or create a new order.",
                    parse_mode=ParseMode.MARKDOWN,
                )
            elif settled == "error":
                await query.message.edit_caption(
                    "FamGateway reported a paid order, but the amount could not be verified. Please contact support.",
                    parse_mode=ParseMode.MARKDOWN,
                )
        except Exception:
            logger.exception(
                "Manual FamGateway status check failed for order %s",
                query.matches[0].group(1),
            )
            await query.message.edit_caption(
                "I could not check this payment right now. Please try *Check payment status* again in a few seconds.",
                parse_mode=ParseMode.MARKDOWN,
            )

    @app.on_callback_query(filters.regex(r"^fmg:cancel:([A-Za-z0-9_-]+)$"))
    async def cancel_handler(_client: Client, query) -> None:
        await subscriptions.clear_famgateway_pending(query.matches[0].group(1))
        await query.answer("Payment cancelled.")
        await query.message.edit_caption(
            "Payment cancelled. Choose a plan again from the main menu."
        )

    async def poll_pending_orders() -> None:
        while True:
            try:
                await asyncio.sleep(3)
                cursor = subscriptions._payments.find(
                    {
                        "kind": "famgateway_upi",
                        "status": {"$in": ["pending", "processing"]},
                    }
                )
                async for payment in cursor:
                    try:
                        order_id = payment.get("order_id") or payment.get(
                            "fmg_order_id"
                        )
                        if not order_id:
                            logger.error(
                                "FamGateway pending payment has no order ID: %s",
                                payment.get("_id"),
                            )
                            continue
                        await _settle_order(
                            app,
                            settings,
                            payment["user_id"],
                            order_id,
                            subscriptions,
                            famgateway,
                        )
                    except Exception:
                        logger.exception(
                            "Could not poll FamGateway order %s",
                            payment.get("order_id"),
                        )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("FamGateway polling loop failed")

    return asyncio.create_task(poll_pending_orders())


async def _settle_order(
    client, settings, user_id, order_id, subscriptions, famgateway, payment_message=None
) -> str:
    pending = await subscriptions.get_famgateway_pending(order_id)
    if not pending or pending["user_id"] != user_id:
        return "missing"
    status = await famgateway.get_status(order_id)
    if status.is_paid:
        if pending.get(
            "status"
        ) == "processing" and not await subscriptions.is_famgateway_settled(order_id):
            return "processing"
        pack = await subscriptions.get_pack(pending["pack_id"])
        paid_amount = _amount(status.amount)
        expected_amount = _amount(pending.get("amount"))
        if not pack or expected_amount is None:
            logger.error(
                "Paid FamGateway order has invalid stored amount: %s", order_id
            )
            return "error"
        if paid_amount is not None and paid_amount + 0.01 < expected_amount:
            logger.error("Paid FamGateway order has invalid amount: %s", order_id)
            return "error"
        if paid_amount is None:
            logger.info(
                "FamGateway marked %s paid without a numeric status amount; using stored order amount",
                order_id,
            )
        if pending.get("status") == "pending":
            claimed = await subscriptions.claim_famgateway_pending(
                pending["_id"], user_id
            )
            if not claimed:
                return "processing"
        try:
            expiry = await subscriptions.activate(
                user_id, "famgateway_upi", pack["days"], f"fmg:{order_id}"
            )
        except Exception:
            await subscriptions.release_famgateway_pending(pending["_id"])
            raise
        await subscriptions.clear_famgateway_pending(order_id)
        if payment_message:
            try:
                await payment_message.delete()
            except Exception:
                pass
        elif pending.get("chat_id") and pending.get("message_id"):
            try:
                await client.delete_messages(pending["chat_id"], pending["message_id"])
            except Exception:
                pass
        await client.send_message(
            user_id,
            f"Payment verified automatically.\nUTR: `{status.utr or 'N/A'}`\n"
            f"Your subscription is active until {expiry:%Y-%m-%d %H:%M} UTC.",
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "Open FilesStore and Retry",
                            url=f"https://t.me/{settings.bot_username}",
                        )
                    ]
                ]
            ),
        )
        return "paid"
    if status.is_expired:
        await subscriptions.clear_famgateway_pending(order_id)
        if payment_message:
            await payment_message.edit_caption(
                "This UPI payment order expired. Please create a new order."
            )
        return "expired"
    return "pending"
