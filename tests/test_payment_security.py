"""Security tests for provider-side payment verification and idempotent crediting."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vpnsell.config import load_settings
from vpnsell.db import Database
from vpnsell.poller import poll_once


class FakePay:
    def __init__(self, info):
        self.info = info

    async def payment_info(self, *, uuid="", order_id=""):
        return dict(self.info)


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, user_id, message):
        self.sent.append((user_id, message))


async def make_payment(db, *, user_id=701, amount=500, currency="RUB", order_id=None):
    await db.get_or_create_user(user_id, "payer")
    order_id = order_id or f"tg{user_id}-test-order"
    uuid = f"provider-{user_id}-{amount}"
    await db.create_payment(uuid, order_id, user_id, amount, currency, "https://pay.invalid")
    info = {
        "uuid": uuid,
        "order_id": order_id,
        "amount": f"{amount}.00",
        "currency": currency,
        "payment_status": "paid",
    }
    return uuid, info


async def main():
    db = Database(os.path.join(tempfile.mkdtemp(), "payments.db"))
    await db.connect()
    settings = load_settings()
    bot = FakeBot()

    # Each altered provider field must fail closed without changing balance
    # or marking the invoice credited.
    for index, (field, value) in enumerate((
        ("amount", "499.00"),
        ("currency", "USD"),
        ("order_id", "tg999-forged-order"),
        ("uuid", "another-provider-uuid"),
        ("payment_status", "check"),
    )):
        uid = 800 + index
        uuid, info = await make_payment(db, user_id=uid)
        bad = dict(info)
        bad[field] = value
        result = await db.credit_payment_if_new(uuid, "paid", provider_info=bad)
        assert result is None, f"{field} mismatch must not credit"
        user = await db.get_user(uid)
        payment = await db.get_payment(uuid)
        assert user.balance == 0, f"{field} mismatch changed balance"
        assert payment["credited"] == 0, f"{field} mismatch marked credited"

    # A payment without the full provider metadata is never credited.
    uid = 901
    uuid, info = await make_payment(db, user_id=uid)
    incomplete = {"uuid": uuid, "payment_status": "paid"}
    assert await db.credit_payment_if_new(
        uuid, "paid", provider_info=incomplete
    ) is None
    assert (await db.get_user(uid)).balance == 0

    # An explicitly paid provider status is required.
    uid = 902
    uuid, info = await make_payment(db, user_id=uid)
    assert await db.credit_payment_if_new(
        uuid, "pending", provider_info=info
    ) is None
    assert (await db.get_user(uid)).balance == 0

    # Existing payment owner must still exist at the moment of credit.
    uid = 903
    uuid, info = await make_payment(db, user_id=uid)
    await db._run(lambda: (
        db._conn.execute("DELETE FROM users WHERE telegram_id = ?", (uid,)),
        db._conn.commit(),
    ))
    assert await db.credit_payment_if_new(
        uuid, "paid", provider_info=info
    ) is None
    assert (await db.get_payment(uuid))["credited"] == 0

    # Poller checks real provider response metadata before calling the
    # transactional credit path.
    uid = 904
    uuid, info = await make_payment(db, user_id=uid)
    info["amount"] = "1.00"
    await poll_once(settings, db, FakePay(info), bot)
    assert (await db.get_user(uid)).balance == 0
    assert (await db.get_payment(uuid))["credited"] == 0
    assert not bot.sent

    # Valid provider metadata credits once. A second poll is harmless.
    uid = 905
    uuid, info = await make_payment(db, user_id=uid)
    await poll_once(settings, db, FakePay(info), bot)
    assert (await db.get_user(uid)).balance == 500
    assert (await db.get_payment(uuid))["credited"] == 1
    await poll_once(settings, db, FakePay(info), bot)
    assert (await db.get_user(uid)).balance == 500
    assert len([message for message in bot.sent if message[0] == uid]) == 1

    # A local order ID is bound to the local Telegram user ID.
    uid = 906
    uuid, info = await make_payment(
        db, user_id=uid, order_id="tg999-another-users-order"
    )
    assert await db.credit_payment_if_new(
        uuid, "paid", provider_info=info
    ) is None
    assert (await db.get_user(uid)).balance == 0

    await db.close()
    print("ALL PAYMENT SECURITY CHECKS PASSED")


if __name__ == "__main__":
    asyncio.run(main())
