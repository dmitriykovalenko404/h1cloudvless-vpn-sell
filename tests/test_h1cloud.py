"""Contract tests for the H1VLESS panel /api endpoints."""
from __future__ import annotations
import asyncio
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vpnsell.h1cloud import H1CloudClient, H1CloudError

class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload, self.status = payload, status
    async def __aenter__(self): return self
    async def __aexit__(self, *args): return False
    async def json(self, content_type=None): return self.payload

class FakeSession:
    def __init__(self):
        self.closed, self.calls, self.responses = False, [], []
    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return FakeResponse(*self.responses.pop(0))

async def main():
    client = H1CloudClient("https://panel.example.test/api", "test-token", server_id=178865, verify_ssl=False, timeout=1)
    session = FakeSession()
    client._session = session

    session.responses.append(({"client": {"name": "tg42_m1", "expires_at": 1900000000, "device_limit": 1, "devices_count": 1}}, 200))
    found = await client.get_client("tg42_m1")
    assert found["name"] == "tg42_m1"
    method, url, kwargs = session.calls[-1]
    assert (method, url) == ("GET", "https://panel.example.test/api/clients/tg42_m1")
    assert kwargs["ssl"] is True and kwargs["timeout"].total >= 30

    session.responses.append(({"client": {"name": "tg42_m1", "subscription_url": "https://panel.example.test/sub/abc"}}, 201))
    created = await client.create_client("tg42_m1", 30, traffic_limit_gb=0, device_limit=1)
    assert created["name"] == "tg42_m1"
    method, url, kwargs = session.calls[-1]
    assert method == "POST" and url.endswith("/api/create")
    assert kwargs["json"] == {"name": "tg42_m1", "days": 30, "traffic_limit_gb": 0, "device_limit": 1}

    session.responses.append(({"client": {"name": "tg42_m1", "expires_at": 1900000000, "device_limit": 2, "devices_count": 1}}, 200))
    renewed = await client.renew_client("tg42_m1", 90, traffic_limit_gb=0, device_limit=2)
    assert renewed["device_limit"] == 2
    method, url, kwargs = session.calls[-1]
    assert method == "PATCH" and url.endswith("/api/clients/tg42_m1")
    assert kwargs["json"] == {"days": 90, "device_limit": 2, "traffic_limit_gb": 0}

    session.responses.append(({"client": {"name": "tg42_m1", "subscription_url": "https://panel.example.test/sub/abc"}}, 200))
    assert await client.get_links("tg42_m1") == ["https://panel.example.test/sub/abc"]

    before = len(session.calls)
    for args in ({"traffic_limit_gb": -1}, {"device_limit": -1}):
        try:
            await client.create_client("invalid", 30, **args)
        except H1CloudError as exc:
            assert exc.code == "invalid_limit"
        else:
            raise AssertionError("negative limits must be rejected")
    assert len(session.calls) == before

    session.responses.append(({}, 204))
    assert await client.delete_client("tg42_m1") is True
    assert session.calls[-1][0] == "DELETE"
    assert session.calls[-1][1].endswith("/api/clients/tg42_m1")

    bad = H1CloudClient("https://panel.example.test/api/v1", "token")
    assert bad.configured is False
    try:
        await bad.get_client("tg42_m1")
    except H1CloudError as exc:
        assert exc.code == "not_configured"
    else:
        raise AssertionError("legacy API base must not be accepted as H1VLESS API")

    print("ALL H1VLESS API CONTRACT CHECKS PASSED")

if __name__ == "__main__":
    asyncio.run(main())
