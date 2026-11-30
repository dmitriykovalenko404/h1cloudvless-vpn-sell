"""H1VLESS service safety tests using fake HTTP only; no real API calls."""
from __future__ import annotations
import asyncio
import os
import sys
import tempfile
import time
from urllib.parse import unquote
os.environ.update({
    "BOT_TOKEN": "unit-test-token", "ADMIN_IDS": "",
    "PLANS": "m1:1 месяц:30:149:0:1", "TRIAL_DAYS": "3",
    "TRIAL_TRAFFIC_GB": "10", "TRIAL_DEVICES": "1",
    "PAY_ENABLED": "false", "PAY_API_KEY": "", "PAY_PROJECT_UUID": "",
})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vpnsell.config import Plan, load_settings
from vpnsell.db import Database
from vpnsell.h1cloud import H1CloudClient
from vpnsell.vpn_service import VPNService
from vpnsell.bot import handlers

class FakeResponse:
    def __init__(self, payload, status=200): self.payload, self.status = payload, status
    async def __aenter__(self): return self
    async def __aexit__(self, *args): return False
    async def json(self, content_type=None): return self.payload

class FakeHTTPSession:
    def __init__(self): self.closed, self.calls, self.clients = False, [], {}
    async def close(self): self.closed = True
    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        payload = kwargs.get("json") or {}
        name = unquote(url.rsplit("/", 1)[-1])
        if method == "GET":
            client = self.clients.get(name)
            return FakeResponse({"client": dict(client)} if client else {}, 200 if client else 404)
        if method == "POST":
            name = payload["name"]
            client = {
                "name": name, "uuid": "fake-h1-uuid",
                "expires_at": int(time.time()) + payload["days"] * 86400,
                "subscription_url": f"https://fake.invalid/sub/{name}",
                "device_limit": payload["device_limit"], "devices_count": 0,
                "traffic_limit_gb": payload["traffic_limit_gb"],
            }
            self.clients[name] = client
            return FakeResponse({"client": dict(client)}, 201)
        if method == "PATCH":
            client = self.clients[name]
            client["expires_at"] = max(int(time.time()), client["expires_at"]) + payload["days"] * 86400
            client["device_limit"] = payload["device_limit"]
            client["traffic_limit_gb"] = payload["traffic_limit_gb"]
            return FakeResponse({"client": dict(client)}, 200)
        if method == "DELETE":
            self.clients.pop(name, None)
            return FakeResponse({}, 204)
        raise AssertionError(f"Unexpected HTTP method: {method}")

class FakeUser:
    def __init__(self, uid): self.id, self.username, self.first_name = uid, f"user{uid}", f"user{uid}"
class FakeMessage:
    def __init__(self): self.text = ""
    async def edit_text(self, text, **kwargs): self.text = text
class FakeCallback:
    def __init__(self, uid, data):
        self.from_user, self.data, self.message, self.answers = FakeUser(uid), data, FakeMessage(), []
    async def answer(self, text="", **kwargs): self.answers.append(text)

async def main():
    settings = load_settings()
    assert settings.pay_enabled is False
    assert settings.plan_by_id("m1").traffic_gb == 0
    db = Database(os.path.join(tempfile.mkdtemp(), "h1vless-service.db"))
    await db.connect()
    client = H1CloudClient("https://h1vless.invalid/api", "fake-token", timeout=1)
    http = FakeHTTPSession()
    client._session = http
    vpn = VPNService(settings, db, client)

    # Paid provisioning creates a client with the configured tariff limits.
    paid_uid = 41001
    await db.get_or_create_user(paid_uid, "paid-test")
    await db.adjust_balance(paid_uid, 149)
    paid_cb = FakeCallback(paid_uid, "pay:m1")
    await handlers.cb_pay(paid_cb, settings, db, vpn)
    paid_subs = await db.list_subscriptions(paid_uid)
    assert len(paid_subs) == 1 and paid_subs[0].devices == 1
    assert paid_subs[0].client_email == f"tg{paid_uid}_m1"
    paid_post = next(kw["json"] for method, _, kw in http.calls if method == "POST")
    assert paid_post == {"name": f"tg{paid_uid}_m1", "days": 30, "traffic_limit_gb": 0, "device_limit": 1}
    assert http.clients[f"tg{paid_uid}_m1"]["device_limit"] == 1

    # Trial provisioning applies its own traffic and device limits.
    trial_uid = 41002
    await db.get_or_create_user(trial_uid, "trial-test")
    trial_cb = FakeCallback(trial_uid, "trial")
    await handlers.cb_trial(trial_cb, settings, db, vpn)
    trial_sub = (await db.list_subscriptions(trial_uid))[0]
    trial_post = [kw["json"] for method, _, kw in http.calls if method == "POST" and kw["json"]["name"] == f"tg{trial_uid}_trial"][0]
    assert trial_post == {"name": f"tg{trial_uid}_trial", "days": 3, "traffic_limit_gb": 10, "device_limit": 1}

    # Renewal adds only the purchased plan days and changes both panel limits.
    zero_plan = Plan(id="m6", title="Six months", days=180, price=699, traffic_gb=0, devices=2)
    old_expiry = trial_sub.expires_at
    await vpn.renew(trial_sub, zero_plan)
    patch = [kw["json"] for method, _, kw in http.calls if method == "PATCH"][-1]
    assert patch == {"days": 180, "device_limit": 2, "traffic_limit_gb": 0}
    assert trial_sub.expires_at >= old_expiry + 180 * 86400 - 5
    assert trial_sub.devices == 2
    assert http.clients[f"tg{trial_uid}_trial"]["device_limit"] == 2
    assert await vpn.links_for(trial_sub) == [f"https://fake.invalid/sub/tg{trial_uid}_trial"]

    await client.close()
    await db.close()
    print("ALL H1VLESS SERVICE SAFETY CHECKS PASSED")

if __name__ == "__main__":
    asyncio.run(main())
