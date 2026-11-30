"""Regression tests for user-facing bot text and support navigation."""
from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import replace

os.environ.update({
    "BOT_TOKEN": "ui-test-token",
    "ADMIN_IDS": "123456789",
    "PLANS": "m1:1 месяц:30:149:10:3",
    "TRIAL_DAYS": "3",
    "TRIAL_TRAFFIC_GB": "10",
    "TRIAL_DEVICES": "1",
    "STARS_ENABLED": "false",
    "STARS_PRICE_M1": "",
})

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vpnsell.config import load_settings  # noqa: E402
from vpnsell import texts  # noqa: E402
from vpnsell.bot import handlers, stars  # noqa: E402


class FakeUser:
    def __init__(self, user_id=42):
        self.id = user_id
        self.username = "ui-test"
        self.first_name = "UI test"


class FakeMessage:
    def __init__(self):
        self.text = ""
        self.markup = None

    async def edit_text(self, text, reply_markup=None, **kwargs):
        self.text = text
        self.markup = reply_markup

    async def answer(self, text, reply_markup=None, **kwargs):
        self.text = text
        self.markup = reply_markup


class FakeCallback:
    def __init__(self, data):
        self.data = data
        self.from_user = FakeUser()
        self.message = FakeMessage()
        self.answers = []

    async def answer(self, text="", **kwargs):
        self.answers.append(text)


class FailingTrialDB:
    async def get_or_create_user(self, *args):
        return None

    async def claim_trial(self, user_id):
        return True

    async def reset_trial(self, user_id):
        self.reset = True


class FailingVPN:
    async def provision(self, *args, **kwargs):
        raise RuntimeError("simulated trial provisioning failure")


async def main():
    # Traffic remains explicitly unspecified at zero; device limits are now visible.
    assert texts.fmt_quota(10, 1) == "10 ГБ · 1 устройство"
    assert texts.fmt_quota(10, 3) == "10 ГБ · 3 устройства"
    assert texts.fmt_quota(0, 5) == "лимит трафика не указан · 5 устройств"
    assert texts.fmt_quota(10, 0) == "10 ГБ · без ограничения устройств"
    assert texts.fmt_quota(10, 12) == "10 ГБ · 12 устройств"

    settings = load_settings()
    plan = settings.plans[0]

    # Stars are only mentioned as an available method when enabled and priced.
    cb = FakeCallback("plan:m1")
    await handlers.cb_plan(cb, settings)
    assert "Оплата происходит с внутреннего баланса." in cb.message.text
    assert "Telegram Stars" not in cb.message.text

    stars_plan = replace(plan, stars_price=15)
    stars_settings = replace(settings, stars_enabled=True, plans=(stars_plan,))
    cb = FakeCallback("plan:m1")
    await handlers.cb_plan(cb, stars_settings)
    assert "внутреннего баланса или Telegram Stars" in cb.message.text
    assert "15 ⭐" in cb.message.text
    buttons = [
        button.callback_data
        for row in cb.message.markup.inline_keyboard
        for button in row
    ]
    assert "stars:m1" in buttons

    # /paysupport exposes a direct Telegram deep link to the configured admin.
    support_message = FakeMessage()
    await stars.cmd_pay_support(support_message, settings)
    assert "tg://user?id=123456789" in support_message.text
    assert "дату и время платежа" in support_message.text

    # Trial failures use a generic, accurate message and release the trial claim.
    trial_cb = FakeCallback("trial")
    trial_db = FailingTrialDB()
    await handlers.cb_trial(trial_cb, settings, trial_db, FailingVPN())
    assert trial_db.reset is True
    assert "Не удалось активировать пробный период" in trial_cb.message.text
    assert "gb=0" not in trial_cb.message.text

    assert "/paysupport" in texts.HELP_TEXT
    print("ALL USER INTERFACE CHECKS PASSED")


if __name__ == "__main__":
    asyncio.run(main())
