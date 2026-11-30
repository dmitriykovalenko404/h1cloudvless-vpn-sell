"""Contract tests for the official H1Cloud Client API adapter."""
from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vpnsell.h1cloud import H1CloudClient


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


class FakeSession:
    def __init__(self):
        self.closed = False
        self.calls = []
        self.responses = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return FakeResponse(*self.responses.pop(0))


async def main():
    client = H1CloudClient("https://my.h1cloud.cc/api/v1", "test-key",
                           server_id=178865, verify_ssl=False, timeout=1)
    session = FakeSession()
    client._session = session

    session.responses.append(({"client": {"email": "canonical@example.test"}}, 200))
    found = await client.get_client("canonical@example.test")
    assert found["email"] == "canonical@example.test"
    method, url, kwargs = session.calls[-1]
    assert method == "GET"
    assert url.endswith("/servers/178865/clients/canonical%40example.test")
    assert kwargs["ssl"] is True
    assert kwargs["timeout"].total >= 30
    assert client._timeout >= 30

    session.responses.append(({"client": {
        "email": "returned@example.test", "link": "vless://from-api",
        "sub_links": ["https://sub.from-api"],
    }}, 201))
    created = await client.create_client("requested@example.test", 30, traffic_limit_gb=10)
    assert created["email"] == "returned@example.test"
    method, url, kwargs = session.calls[-1]
    assert method == "POST" and url.endswith("/servers/178865/clients")
    payload = kwargs["json"]
    assert payload["email"] == "requested@example.test" and payload["days"] == 30
    assert "device_limit" not in payload

    session.responses.append(({"client": {"email": "returned@example.test"}}, 200))
    await client.renew_client("returned@example.test", 47)
    method, url, kwargs = session.calls[-1]
    assert method == "PATCH" and url.endswith("/servers/178865/clients/returned%40example.test")
    assert kwargs["json"] == {"days": 47}

    session.responses.append(({"client": {
        "email": "returned@example.test", "link": "vless://from-api",
        "sub_links": ["https://sub.from-api"],
    }}, 200))
    links = await client.get_links("returned@example.test")
    assert links == ["vless://from-api", "https://sub.from-api"]

    session.responses.append(({}, 204))
    assert await client.delete_client("returned@example.test") is True
    assert session.calls[-1][0] == "DELETE"

    print("ALL H1CLOUD API CONTRACT CHECKS PASSED")


if __name__ == "__main__":
    asyncio.run(main())
