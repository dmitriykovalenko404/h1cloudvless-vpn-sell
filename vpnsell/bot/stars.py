"""Telegram Stars checkout for VPN plans. Disabled until explicitly configured."""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, LabeledPrice, Message, PreCheckoutQuery

from ..config import Settings
from ..db import Database
from ..vpn_service import VPNService
from .. import keyboards as kb
from .. import texts

log = logging.getLogger("vpnsell.stars")
router = Router(name="telegram-stars")


def _payload(user_id: int, plan_id: str) -> str:
    return f"vpnsell-stars:{user_id}:{plan_id}"


def _parse_payload(payload: str) -> tuple[int, str] | None:
    parts = payload.split(":")
    if len(parts) != 3 or parts[0] != "vpnsell-stars" or not parts[1].isdigit():
        return None
    return int(parts[1]), parts[2]


@router.callback_query(F.data.startswith("stars:"))
async def cb_stars_invoice(
    cb: CallbackQuery, settings: Settings
) -> None:
    plan_id = cb.data.split(":", 1)[1]
    plan = settings.plan_by_id(plan_id)
    if not settings.stars_enabled or not plan or not plan.stars_price:
        await cb.answer("Оплата Stars пока не настроена", show_alert=True)
        return
    await cb.message.answer_invoice(
        title=f"VPN — {plan.title}",
        description=f"Подписка на {plan.days} дней",
        payload=_payload(cb.from_user.id, plan.id),
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=plan.title, amount=plan.stars_price)],
    )
    await cb.answer()


@router.pre_checkout_query()
async def on_pre_checkout(
    query: PreCheckoutQuery, settings: Settings
) -> None:
    parsed = _parse_payload(query.invoice_payload)
    if not settings.stars_enabled or not parsed:
        await query.answer(ok=False, error_message="Этот счёт больше недоступен.")
        return
    user_id, plan_id = parsed
    plan = settings.plan_by_id(plan_id)
    valid = (
        user_id == query.from_user.id
        and plan is not None
        and plan.stars_price is not None
        and plan.stars_price > 0
        and query.currency == "XTR"
        and query.total_amount == plan.stars_price
    )
    if not valid:
        await query.answer(ok=False, error_message="Не удалось проверить счёт. Создай новый.")
        return
    await query.answer(ok=True)


@router.message(F.successful_payment)
async def on_successful_payment(
    message: Message, settings: Settings, db: Database, vpn: VPNService
) -> None:
    payment = message.successful_payment
    parsed = _parse_payload(payment.invoice_payload)
    if not settings.stars_enabled or not parsed:
        log.error("Received Stars payment while disabled or with invalid payload")
        await message.answer("Платёж получен, но счёт не удалось проверить. Напиши в поддержку.")
        return

    user_id, plan_id = parsed
    plan = settings.plan_by_id(plan_id)
    if (
        user_id != message.from_user.id
        or not plan
        or not plan.stars_price
        or payment.currency != "XTR"
        or payment.total_amount != plan.stars_price
    ):
        log.error("Stars payment metadata mismatch for Telegram user %s", message.from_user.id)
        await message.answer("Платёж получен, но его данные не совпали с тарифом. Напиши в поддержку.")
        return

    charge_id = payment.telegram_payment_charge_id
    claimed = await db.claim_stars_payment(
        charge_id, message.from_user.id, plan.id, payment.total_amount
    )
    if not claimed:
        status = await db.get_stars_payment_status(charge_id)
        log.warning("Duplicate Telegram Stars update ignored: %s (status=%s)", charge_id, status)
        if status == "processing":
            await message.answer(
                "Этот платёж уже принят и обрабатывается. Не оплачивай повторно. "
                "Если подписка не появилась, напиши в поддержку и укажи время платежа."
            )
        elif status == "refund_pending":
            await message.answer(
                "Платёж уже принят, но возврат требует проверки поддержки. "
                "Не оплачивай повторно; напиши администратору."
            )
        else:
            await message.answer("Этот платёж уже обработан. Повторно оплачивать не нужно.")
        return

    try:
        sub = await vpn.provision(message.from_user.id, plan, is_trial=False)
    except Exception as exc:  # noqa: BLE001
        log.exception("VPN provisioning failed after Stars payment: %s", exc)
        try:
            await message.bot.refund_star_payment(
                user_id=message.from_user.id,
                telegram_payment_charge_id=charge_id,
            )
            await db.set_stars_payment_status(charge_id, "refunded")
            await message.answer("Не удалось активировать подписку. Оплата возвращена через Telegram.")
        except Exception:
            await db.set_stars_payment_status(charge_id, "refund_pending")
            log.exception("Automatic Stars refund failed for charge %s", charge_id)
            await message.answer("Оплата получена, но активация не удалась. Поддержка поможет оформить возврат.")
        return

    await db.set_stars_payment_status(charge_id, "completed")
    # Keep the existing RUB tariff amount as the reporting value; Stars amount
    # is stored separately in stars_payments and is never treated as RUB.
    await db.record_order(message.from_user.id, plan.id, plan.price, "stars_purchase")
    sub_url = vpn.subscription_url(sub.uuid, sub.vpn_name)
    links = await vpn.links_for(sub)
    await message.answer(
        "⭐ Оплата Stars прошла успешно!\n\n"
        + texts.subscription_card(sub, links, sub_url),
        reply_markup=kb.back_home(),
        disable_web_page_preview=True,
    )


@router.message(Command("paysupport"))
async def cmd_pay_support(message: Message, settings: Settings) -> None:
    """Give the user a direct contact link when an admin ID is configured."""
    if settings.admin_ids:
        admin_id = min(settings.admin_ids)
        support_text = (
            "По вопросам оплаты Telegram Stars напиши администратору: "
            f'<a href="tg://user?id={admin_id}">связаться с поддержкой</a>.\n'
            "Укажи дату и время платежа."
        )
    else:
        support_text = (
            "По вопросам оплаты напиши владельцу бота через канал, "
            "в котором ты получил ссылку на бота. Укажи дату и время платежа."
        )
    await message.answer(support_text)
