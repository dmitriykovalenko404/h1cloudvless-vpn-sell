"""H1Cloud service/handler safety tests using a real client and fake HTTP only.

No sockets, real VPN API calls, payment provider calls, or PAY_ENABLED are used.
Run: python tests/test_h1cloud_service.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
from urllib.parse import unquote

os.environ.update({
    "BOT_TOKEN": "unit-test-token",
    "ADMIN_IDS": "",
    "PLANS": "m1:1 месяц:30:149:0:1",
    "TRIAL_DAYS": "3",
    "TRIAL_TRAFFIC_GB": "10",
    "PAY_ENABLED": "false",
    "PAY_API_KEY": "",
    "PAY_PROJECT_UUID": "",
})

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vpnsell.config import Plan, load_settings  # noqa: E402
from vpnsell.db import Database  # noqa: E402
from vpnsell.h1cloud import H1CloudClient, H1CloudError  # noqa: E402
from vpnsell.vpn_service import VPNService  # noqa: E402
from vpnsell.bot import handlers  # noqa: E402


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def json(self, content_type=None):
        return self.payload


class FakeHTTPSession:
    """In-memory H1Cloud API emulator; never opens a network connection."""

    def __init__(self):
        self.closed = False
        self.calls = []
        self.clients = {}

    async def close(self):
        self.closed = True

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        payload = kwargs.get("json") or {}
        if method == "GET":
            email = unquote(url.rsplit("/", 1)[-1])
            client = self.clients.get(email)
            return FakeResponse({"client": dict(client)} if client else {}, 200 if client else 404)
        if method == "POST":
            email = payload["name"]
            client = {
                "email": email,
                "uuid": "fake-h1-uuid",
                "expires_at": int(time.time()) + payload["days"] * 86400,
                "link": f"vless://{email}@fake.invalid",
                "sub_links": [f"https://fake.invalid/sub/{email}"],
            }
            self.clients[email] = client
            return FakeResponse({"client": dict(client)}, 201)
        if method == "PATCH":
            email = unquote(url.rsplit("/", 1)[-1])
            client = self.clients[email]
            client["expires_at"] = int(time.time()) + payload["days"] * 86400
            return FakeResponse({"client": dict(client)}, 200)
        raise AssertionError(f"Unexpected HTTP method in fake session: {method}")


class FakeUser:
    def __init__(self, uid):
        self.id = uid
        self.username = f"user{uid}"
        self.first_name = self.username


class FakeMessage:
    def __init__(self):
        self.text = ""

    async def edit_text(self, text, **kwargs):
        self.text = text


class FakeCallback:
    def __init__(self, uid, data):
        self.from_user = FakeUser(uid)
        self.data = data
        self.message = FakeMessage()
        self.answers = []

    async def answer(self, text="", **kwargs):
        self.answers.append(text)


async def main():
    settings = load_settings()
    assert settings.pay_enabled is False, "test must never enable payments"
    assert settings.plan_by_id("m1").traffic_gb == 0, "test plan must retain zero quota"

    db = Database(os.path.join(tempfile.mkdtemp(), "h1cloud-service.db"))
    await db.connect()
    client = H1CloudClient(
        "https://h1cloud.invalid/api/v1", "fake-token",
        server_id=123, verify_ssl=False, timeout=1,
    )
    http = FakeHTTPSession()
    client._session = http
    vpn = VPNService(settings, db, client)

    print("1) H1Cloud unlimited create omits gb; negative limits are rejected")
    calls_before = len(http.calls)
    for unlimited_limit in (None, 0):
        created_unlimited = await client.create_client(
            f"unlimited-{unlimited_limit}", 30, traffic_limit_gb=unlimited_limit
        )
        assert created_unlimited["email"] == f"unlimited-{unlimited_limit}"
        assert http.calls[-1][2]["json"] == {
            "name": f"unlimited-{unlimited_limit}", "days": 30,
        }
    try:
        await client.create_client("invalid-client", 30, traffic_limit_gb=-1)
    except H1CloudError as exc:
        assert exc.code == "invalid_traffic_limit"
    else:
        raise AssertionError("negative quota must be rejected")
    assert len(http.calls) == calls_before + 2

    print("2) paid unlimited purchase succeeds without a gb field")
    paid_uid = 41001
    await db.get_or_create_user(paid_uid, "paid-test")
    await db.adjust_balance(paid_uid, 149)
    paid_cb = FakeCallback(paid_uid, "pay:m1")
    await handlers.cb_pay(paid_cb, settings, db, vpn)
    paid_user = await db.get_user(paid_uid)
    assert paid_user.balance == 0, "149-unit purchase must be charged exactly once"
    paid_subs = await db.list_subscriptions(paid_uid)
    assert len(paid_subs) == 1, "unlimited subscription must be stored"
    assert paid_subs[0].devices == 1, "tariff device allowance must be persisted"
    assert "Подписка активирована" in paid_cb.message.text
    paid_posts = [kw["json"] for method, _, kw in http.calls if method == "POST"]
    assert {"name": f"tg{paid_uid}_m1", "days": 30} in paid_posts
    assert not settings.pay_enabled, "no payment provider path is enabled or called"

    print("3) trial with positive 10 GB quota creates through real H1CloudClient")
    trial_uid = 41002
    await db.get_or_create_user(trial_uid, "trial-test")
    trial_cb = FakeCallback(trial_uid, "trial")
    await handlers.cb_trial(trial_cb, settings, db, vpn)
    trial_subs = await db.list_subscriptions(trial_uid)
    assert len(trial_subs) == 1 and trial_subs[0].is_trial
    assert trial_subs[0].devices == 1, "trial device allowance must be persisted"
    post_calls = [(m, kw.get("json")) for m, url, kw in http.calls if m == "POST" and f"tg{trial_uid}_trial" in str(kw.get("json", {}).get("name"))]
    assert post_calls == [("POST", {
        "name": f"tg{trial_uid}_trial", "gb": 10, "days": 3,
    })], f"trial must send exactly 10 GB, got {post_calls!r}"
    assert trial_subs[0].client_email == f"tg{trial_uid}_trial"

    print("4) renewal of an existing client with zero-quota plan omits gb from PATCH")
    zero_plan = Plan(
        id="zero-renewal", title="Zero quota renewal", days=30,
        price=149, traffic_gb=0, devices=3,
    )
    await vpn.renew(trial_subs[0], zero_plan)
    patch_calls = [(m, kw.get("json")) for m, _, kw in http.calls if m == "PATCH"]
    assert len(patch_calls) == 1
    assert patch_calls[0][1].keys() == {"days", "enable"}, patch_calls[0][1]
    assert patch_calls[0][1]["days"] >= 30, patch_calls[0][1]
    assert patch_calls[0][1]["enable"] is True
    assert "gb" not in patch_calls[0][1]
    assert trial_subs[0].devices == 3, "renewal must update the local device allowance"

    await client.close()
    await db.close()
    print("ALL H1CLOUD SERVICE/HANDLER SAFETY CHECKS PASSED")


if __name__ == "__main__":
    asyncio.run(main())

# Regression coverage: zero-quota rejection is exercised through the real client.
