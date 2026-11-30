"""Provisioning service for the H1VLESS panel API."""
from __future__ import annotations
import logging
import time
from datetime import datetime, timezone
from .config import Plan, Settings
from .db import Database, Subscription
from .h1cloud import H1CloudClient, H1CloudError
log = logging.getLogger("vpnsell.vpn")
DAY = 86400
def _expiry_timestamp(value) -> int | None:
    if value is None: return None
    if isinstance(value, (int, float)): return int(value)
    if isinstance(value, str):
        try: return int(float(value))
        except ValueError:
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if parsed.tzinfo is None: parsed = parsed.replace(tzinfo=timezone.utc)
                return int(parsed.timestamp())
            except ValueError: return None
    return None
def _client_expiry(client: dict | None) -> int | None:
    if not client: return None
    for key in ("expires_at", "expire_at", "expiration", "expiry"):
        value = _expiry_timestamp(client.get(key))
        if value is not None: return value
    return None
class VPNService:
    def __init__(self, settings: Settings, db: Database, client: H1CloudClient):
        self.settings, self.db, self.client = settings, db, client
    def _vpn_name(self, telegram_id: int, suffix: str) -> str:
        return f"tg{telegram_id}_{suffix}"
    def subscription_url(self, uuid: str | None, vpn_name: str) -> str:
        return ""
    async def provision(self, telegram_id: int, plan: Plan, *, is_trial: bool = False) -> Subscription:
        suffix = "trial" if is_trial else plan.id
        vpn_name = self._vpn_name(telegram_id, suffix)
        existing_sub = await self.db.get_subscription_by_name(vpn_name)
        # The panel keys clients by name; ignore the legacy DB email column on lookup.\n        client_name = vpn_name
        now = int(time.time())
        existing_node = await self.client.get_client(client_name)
        if existing_node is None:
            node_client = await self.client.create_client(vpn_name, plan.days, traffic_limit_gb=plan.traffic_gb, device_limit=plan.devices)
            client_name = vpn_name
        else:
            node_client = await self.client.renew_client(client_name, plan.days, traffic_limit_gb=plan.traffic_gb, device_limit=plan.devices)
        returned_name = node_client.get("name") or client_name
        if not isinstance(returned_name, str) or not returned_name.strip():
            raise H1CloudError("H1VLESS API не вернул name клиента", "missing_name")
        returned_name = returned_name.strip()
        node_uuid = node_client.get("uuid") or (existing_node or {}).get("uuid")
        expiry = _client_expiry(node_client) or (max(now, _client_expiry(existing_node) or now) + plan.days * DAY)
        if existing_sub is not None:
            await self.db.update_subscription(existing_sub.id, expires_at=expiry, uuid=str(node_uuid) if node_uuid else None, client_email=returned_name, devices=plan.devices)
            existing_sub.expires_at, existing_sub.client_email = expiry, returned_name
            if node_uuid: existing_sub.uuid = str(node_uuid)
            existing_sub.devices, existing_sub.traffic_gb = plan.devices, plan.traffic_gb
            existing_sub.plan_id = plan.id
            return existing_sub
        sub = Subscription(id=0, telegram_id=telegram_id, vpn_name=vpn_name, uuid=str(node_uuid) if node_uuid else None, plan_id=plan.id, expires_at=expiry, traffic_gb=plan.traffic_gb, devices=max(0, plan.devices), is_trial=is_trial, created_at=now, client_email=returned_name)
        sub.id = await self.db.add_subscription(sub)
        log.info("Provisioned H1VLESS client %s for user %s (trial=%s)", returned_name, telegram_id, is_trial)
        return sub
    async def renew(self, sub: Subscription, plan: Plan) -> Subscription:
        # vpn_name is the stable H1VLESS name; client_email is a legacy column name.\n        client_name = sub.vpn_name
        existing_node = await self.client.get_client(client_name)
        if existing_node is None:
            node_client = await self.client.create_client(sub.vpn_name, plan.days, traffic_limit_gb=plan.traffic_gb, device_limit=plan.devices)
            client_name = sub.vpn_name
        else:
            node_client = await self.client.renew_client(client_name, plan.days, traffic_limit_gb=plan.traffic_gb, device_limit=plan.devices)
        returned_name = node_client.get("name") or client_name
        if not isinstance(returned_name, str) or not returned_name.strip():
            raise H1CloudError("H1VLESS API не вернул name клиента", "missing_name")
        returned_name = returned_name.strip()
        node_uuid = node_client.get("uuid") or (existing_node or {}).get("uuid") or sub.uuid
        expiry = _client_expiry(node_client) or _client_expiry(existing_node) or max(int(time.time()), sub.expires_at) + plan.days * DAY
        await self.db.update_subscription(sub.id, expires_at=expiry, uuid=str(node_uuid) if node_uuid else None, client_email=returned_name, devices=plan.devices)
        sub.expires_at, sub.client_email = expiry, returned_name
        if node_uuid: sub.uuid = str(node_uuid)
        sub.devices, sub.traffic_gb, sub.plan_id = max(0, plan.devices), plan.traffic_gb, plan.id
        return sub
    async def links_for(self, sub: Subscription) -> list[str]:
        try: return await self.client.get_links(sub.client_email or sub.vpn_name)
        except H1CloudError as exc:
            log.warning("Failed to fetch links for %s: %s", sub.client_email or sub.vpn_name, exc)
            return []
