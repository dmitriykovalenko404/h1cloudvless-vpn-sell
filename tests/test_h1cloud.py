"""Contract tests against the documented H1Cloud Client API field names."""
from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vpnsell.h1cloud import H1CloudClient, H1CloudError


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
    client = H1CloudClient(
        "https://my.h1cloud.net/api/v1", "test-key",
        server_id=178865, verify_ssl=False, timeout=1,
    )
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

    # No supplied limit must omit gb rather than silently sending zero.
    session.responses.append(({"client": {"email": "returned@example.test"}}, 200))
    await client.renew_client("returned@example.test", 30)
    assert session.calls[-1][2]["json"] == {"days": 30, "enable": True}

    # If the provider requires gb, surface its validation error and do not
    # retry with an invented value.
    calls_before = len(session.calls)
    session.responses.append(({"message": "gb is required"}, 422))
    try:
        await client.renew_client("returned@example.test", 30)
    except H1CloudError as exc:
        assert exc.code == "422"
    else:
        raise AssertionError("provider validation error must be propagated")
    assert len(session.calls) == calls_before + 1
    assert session.calls[-1][2]["json"] == {"days": 30, "enable": True}

    # H1Cloud confirms that zero/omitted gb means unlimited traffic.
    for unlimited_limit in (None, 0):
        session.responses.append(({"client": {"email": "unlimited@example.test"}}, 201))
        created_unlimited = await client.create_client(
            "unlimited-client", 30, traffic_limit_gb=unlimited_limit
        )
        assert created_unlimited["email"] == "unlimited@example.test"
        assert session.calls[-1][2]["json"] == {
            "name": "unlimited-client", "days": 30,
        }

    calls_before = len(session.calls)
    try:
        await client.create_client("invalid-client", 30, traffic_limit_gb=-1)
    except H1CloudError as exc:
        assert exc.code == "invalid_traffic_limit"
    else:
        raise AssertionError("negative traffic quota must be rejected")
    assert len(session.calls) == calls_before

    # Zero on PATCH is omitted so the existing quota is preserved.
    session.responses.append(({"client": {"email": "returned@example.test"}}, 200))
    await client.renew_client("returned@example.test", 30, traffic_limit_gb=0)
    assert session.calls[-1][2]["json"] == {"days": 30, "enable": True}

    session.responses.append(({"client": {"email": "returned@example.test"}}, 200))
    await client.renew_client("returned@example.test", 30, traffic_limit_gb=0)
    assert session.calls[-1][2]["json"] == {"days": 30, "enable": True, "gb": 0}

    # Missing/zero limits are rejected locally: no POST and no guessed gb value.
    for invalid_limit in (None, 0, -1):
        calls_before = len(session.calls)
        try:
            await client.create_client("must-not-exist", 30, traffic_limit_gb=invalid_limit)
        except H1CloudError as exc:
            assert exc.code == "traffic_limit_unconfirmed"
            assert "не подтверждено" in str(exc)
        else:
            raise AssertionError(f"traffic limit {invalid_limit!r} must be rejected")
        assert len(session.calls) == calls_before

    session.responses.append(({"client": {
        "email": "returned@example.test",
        "link": "vless://from-api",
        "sub_links": ["https://sub.from-api"],
    }}, 201))
    created = await client.create_client(
        "requested-name", 30, traffic_limit_gb=10
    )
    assert created["email"] == "returned@example.test"
    method, url, kwargs = session.calls[-1]
    assert method == "POST"
    assert url.endswith("/servers/178865/clients")
    # Assert the documented contract independently of implementation names.
    assert kwargs["json"] == {"name": "requested-name", "gb": 10, "days": 30}

    # The API-returned client.email, not the requested name, is the identifier
    # used by every subsequent endpoint.
    session.responses.append(({"client": {"email": "returned@example.test"}}, 200))
    fetched = await client.get_client(created["email"])
    assert fetched["email"] == "returned@example.test"
    assert session.calls[-1][1].endswith(
        "/servers/178865/clients/returned%40example.test"
    )

    session.responses.append(({"client": {"email": "returned@example.test"}}, 200))
    await client.renew_client(created["email"], 47, traffic_limit_gb=25)
    method, url, kwargs = session.calls[-1]
    assert method == "PATCH"
    assert url.endswith("/servers/178865/clients/returned%40example.test")
    assert kwargs["json"] == {"gb": 25, "days": 47, "enable": True}

    session.responses.append(({"client": {
        "email": "returned@example.test",
        "link": "vless://from-api",
        "sub_links": ["https://sub.from-api"],
    }}, 200))
    links = await client.get_links(created["email"])
    assert links == ["vless://from-api", "https://sub.from-api"]

    session.responses.append(({}, 204))
    assert await client.delete_client(created["email"]) is True
    method, url, _ = session.calls[-1]
    assert method == "DELETE"
    assert url.endswith("/servers/178865/clients/returned%40example.test")

    print("ALL H1CLOUD API CONTRACT CHECKS PASSED")


if __name__ == "__main__":
    asyncio.run(main())
