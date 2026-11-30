"""Async client for the official H1Cloud Client API."""
from __future__ import annotations

import logging
from urllib.parse import quote

import aiohttp

log = logging.getLogger("vpnsell.h1cloud")


class H1CloudError(Exception):
    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.code = code


class H1CloudClient:
    def __init__(
        self, base_url: str, token: str, *, server_id: int = 178865,
        verify_ssl: bool = True, timeout: int = 30,
    ):
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._server_id = int(server_id)
        self._timeout = max(30, int(timeout))
        self._session: aiohttp.ClientSession | None = None

    @property
    def configured(self) -> bool:
        return bool(self._base_url and self._token and self._server_id > 0)

    def _clients_path(self) -> str:
        return f"/servers/{self._server_id}/clients"

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._token}",
            })
        return self._session

    async def _request(self, method: str, path: str, **kwargs) -> dict:
        if not self.configured:
            raise H1CloudError("H1Cloud API is not configured", "not_configured")
        session = await self._get_session()
        url = f"{self._base_url}{path}"
        try:
            async with session.request(
                method, url, ssl=True,
                timeout=aiohttp.ClientTimeout(total=self._timeout), **kwargs,
            ) as resp:
                if resp.status == 404:
                    raise H1CloudError("Клиент не найден", "not_found")
                if resp.status == 204:
                    data = {}
                else:
                    try:
                        data = await resp.json(content_type=None)
                    except (ValueError, aiohttp.ContentTypeError) as exc:
                        raise H1CloudError(
                            "Некорректный ответ H1Cloud API", "bad_response"
                        ) from exc
                if not 200 <= resp.status < 300:
                    detail = (
                        data.get("message") or data.get("error") or f"HTTP {resp.status}"
                    ) if isinstance(data, dict) else f"HTTP {resp.status}"
                    raise H1CloudError(f"H1Cloud API: {detail}", str(resp.status))
        except H1CloudError:
            raise
        except (aiohttp.ClientError, TimeoutError) as exc:
            log.warning("H1Cloud %s %s failed: %s", method, url, exc)
            raise H1CloudError(f"Узел недоступен: {exc}", "unreachable") from exc
        if not isinstance(data, dict):
            raise H1CloudError("Некорректный ответ H1Cloud API", "bad_response")
        if data.get("success") is False or data.get("ok") is False:
            code = str(data.get("code") or data.get("error") or "api_error")
            raise H1CloudError(str(data.get("message") or code), code)
        return data

    @staticmethod
    def _client(data: dict) -> dict:
        value = data.get("client", data.get("data", data))
        if isinstance(value, dict) and isinstance(value.get("client"), dict):
            value = value["client"]
        if not isinstance(value, dict):
            raise H1CloudError("Ответ API не содержит client", "bad_response")
        return value

    async def get_client(self, email: str) -> dict | None:
        try:
            data = await self._request(
                "GET", f"{self._clients_path()}/{quote(email, safe='')}"
            )
        except H1CloudError as exc:
            if exc.code in {"not_found", "404", "client_not_found", "user_not_found"}:
                return None
            raise
        return self._client(data)

    async def create_client(
        self, email: str, days: int, *, traffic_limit_gb: int | None = None,
    ) -> dict:
        # H1Cloud's meaning for gb=0 is not officially confirmed. Refuse to
        # create a client with a missing/non-positive limit rather than guess.
        if traffic_limit_gb is None:
            raise H1CloudError(
                "Лимит трафика не задан: значение gb=0 не подтверждено H1Cloud",
                "traffic_limit_unconfirmed",
            )
        try:
            limit_gb = int(traffic_limit_gb)
        except (TypeError, ValueError) as exc:
            raise H1CloudError(
                "Некорректный лимит трафика: укажите положительное число ГБ",
                "invalid_traffic_limit",
            ) from exc
        if limit_gb <= 0:
            raise H1CloudError(
                "Лимит трафика должен быть положительным: значение gb=0 "
                "не подтверждено H1Cloud",
                "traffic_limit_unconfirmed",
            )
        # H1Cloud expects a client name here; the API response supplies its
        # canonical email, which callers must persist for all later operations.
        payload = {
            "name": email,
            "gb": limit_gb,
            "days": max(1, int(days)),
        }
        return self._client(await self._request(
            "POST", self._clients_path(), json=payload
        ))

    async def renew_client(
        self, email: str, days: int, *, traffic_limit_gb: int | None = None,
    ) -> dict:
        # Omitted limit means preserve the current H1Cloud traffic limit.
        # An explicitly supplied zero is passed through unchanged: its meaning
        # is not documented here, so tariff semantics must not be inferred.
        payload = {
            "days": max(1, int(days)),
            "enable": True,
        }
        if traffic_limit_gb is not None:
            payload["gb"] = max(0, int(traffic_limit_gb))
        return self._client(await self._request(
            "PATCH",
            f"{self._clients_path()}/{quote(email, safe='')}",
            json=payload,
        ))

    async def delete_client(self, email: str) -> bool:
        try:
            await self._request(
                "DELETE", f"{self._clients_path()}/{quote(email, safe='')}"
            )
            return True
        except H1CloudError as exc:
            if exc.code in {"not_found", "404", "client_not_found", "user_not_found"}:
                return True
            raise

    async def get_links(self, email: str) -> list[str]:
        client = await self.get_client(email)
        if not client:
            return []
        links: list[str] = []
        direct = client.get("link")
        if isinstance(direct, str) and direct.startswith(("vless://", "https://")):
            links.append(direct)
        sub_links = client.get("sub_links")
        values = (
            sub_links.values() if isinstance(sub_links, dict)
            else sub_links if isinstance(sub_links, list) else [sub_links]
        )
        for value in values:
            if (
                isinstance(value, str)
                and value.startswith(("vless://", "https://"))
                and value not in links
            ):
                links.append(value)
        return links

    async def health(self) -> dict:
        return {"configured": self.configured, "server_id": self._server_id}

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
