"""Telegram Stars configuration and idempotency checks."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vpnsell.config import load_settings
from vpnsell.db import Database


async def main():
    os.environ["STARS_ENABLED"] = "false"
    for plan_id in ("M1", "M3", "M6", "M12"):
        os.environ[f"STARS_PRICE_{plan_id}"] = ""

    settings = load_settings()
    assert settings.stars_enabled is False
    assert [plan.price for plan in settings.plans] == [149, 399, 699, 1199]
    assert all(plan.stars_price is None for plan in settings.plans)

    # Even an explicitly enabled integration cannot issue an invoice for an
    # unset tariff price; the handler checks both the switch and this value.
    os.environ["STARS_ENABLED"] = "true"
    settings = load_settings()
    assert settings.stars_enabled is True
    assert all(plan.stars_price is None for plan in settings.plans)

    db = Database(os.path.join(tempfile.mkdtemp(), "stars.db"))
    await db.connect()
    await db.get_or_create_user(501, "stars-user")
    first = await db.claim_stars_payment("charge-unique-1", 501, "m1", 10)
    second = await db.claim_stars_payment("charge-unique-1", 501, "m1", 10)
    assert first is True
    assert second is False
    await db.set_stars_payment_status("charge-unique-1", "completed")

    # Stars amounts are XTR, not RUB; they must not inflate RUB revenue.
    await db.record_order(501, "m1", 149, "purchase")
    await db.record_order(501, "m3", 399, "stars_purchase")
    stats = await db.stats()
    assert stats["revenue"] == 149

    await db.close()
    print("ALL TELEGRAM STARS CHECKS PASSED")


if __name__ == "__main__":
    asyncio.run(main())
