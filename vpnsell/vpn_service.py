"""Provisioning service for official H1Cloud Client API clients."""
from __future__ import annotations
import logging
import math
import time
from datetime import datetime, timezone
from .config import Plan, Settings
from .db import Database, Subscription
from .h1cloud import H1CloudClient, H1CloudError

log = logging.getLogger("vpnsell.vpn")
DAY = 86400

def _expiry_timestamp(value) -> int | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value))
        except ValueError:
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return int(parsed.timestamp())
            except ValueError:
                return None
    return None

class VPNService:
    def __init__(self, settings: Settings, db: Database, client: H1CloudClient):
        self.settings = settings
        self.db = db
        self.client = client

    def _vpn_name(self, telegram_id: int, suffix: str) -> str:
        # The API's email field is the stable client identifier in this store.
        return f"tg{telegram_id}_{suffix}"

    def subscription_url(self, uuid: str | None, vpn_name: str) -> str:
        # H1Cloud owns subscription URLs; never synthesize one from local data.
        return ""

    async def provision(self, telegram_id: int, plan: Plan, *, is_trial: bool = False) -> Subscription:
        suffix = "trial" if is_trial else plan.id
        vpn_name = self._vpn_name(telegram_id, suffix)
        existing_sub = await self.db.get_subscription_by_name(vpn_name)
        lookup_email = existing_sub.client_email if existing_sub and existing_sub.client_email else vpn_name
        now = int(time.time())
        existing_node = await self.client.get_client(lookup_email)

        remaining = max((existing_sub.expires_at - now), 0) if existing_sub else 0
        if existing_node is not None and not existing_sub:
            remaining = max((_expiry_timestamp(existing_node.get("expires_at")) or now) - now, 0)
        days = plan.days + math.ceil(remaining / DAY)
        if existing_node is None:
            node_client = await self.client.create_client(
                vpn_name, days, traffic_limit_gb=plan.traffic_gb
            )
        else:
            # A zero tariff limit is unconfirmed by H1Cloud. Omit gb on
            # updates so the provider preserves the existing client limit.
            node_client = await self.client.renew_client(
                lookup_email, days,
                traffic_limit_gb=plan.traffic_gb if plan.traffic_gb > 0 else None,
            )

        email = node_client.get("email") or (existing_node or {}).get("email")
        if not isinstance(email, str) or not email.strip():
            raise H1CloudError("H1Cloud API did not return client.email", "missing_email")
        email = email.strip()
        node_uuid = node_client.get("uuid") or (existing_node or {}).get("uuid")
        expiry = _expiry_timestamp(node_client.get("expires_at") or node_client.get("expire_at"))
        if expiry is None:
            expiry = now + days * DAY

        if existing_sub is not None:
            await self.db.update_subscription(
                existing_sub.id, expires_at=expiry,
                uuid=str(node_uuid) if node_uuid else None,
                client_email=email, devices=plan.devices,
            )
            existing_sub.expires_at = expiry
            existing_sub.uuid = str(node_uuid) if node_uuid else existing_sub.uuid
            existing_sub.client_email = email
            existing_sub.devices = plan.devices
            return existing_sub

        sub = Subscription(
            id=0, telegram_id=telegram_id, vpn_name=vpn_name, uuid=str(node_uuid) if node_uuid else None,
            plan_id=plan.id, expires_at=expiry, traffic_gb=plan.traffic_gb,
            devices=max(0, plan.devices), is_trial=is_trial, created_at=now, client_email=email,
        )
        sub.id = await self.db.add_subscription(sub)
        log.info("Provisioned H1Cloud client %s for user %s (trial=%s)", email, telegram_id, is_trial)
        return sub

    async def renew(self, sub: Subscription, plan: Plan) -> Subscription:
        now = int(time.time())
        email = sub.client_email or sub.vpn_name
        existing_node = await self.client.get_client(email)
        remaining = max(sub.expires_at - now, 0)
        days = plan.days + math.ceil(remaining / DAY)
        if existing_node is None:
            node_client = await self.client.create_client(
                sub.vpn_name, days, traffic_limit_gb=plan.traffic_gb,
            )
        else:
            # Do not send an undocumented gb=0; omission preserves the
            # existing traffic limit during renewal.
            node_client = await self.client.renew_client(
                email, days,
                traffic_limit_gb=plan.traffic_gb if plan.traffic_gb > 0 else None,
            )
        returned_email = node_client.get("email") or (existing_node or {}).get("email")
        if not isinstance(returned_email, str) or not returned_email.strip():
            raise H1CloudError("H1Cloud API did not return client.email", "missing_email")
        returned_email = returned_email.strip()
        node_uuid = node_client.get("uuid") or (existing_node or {}).get("uuid") or sub.uuid
        expiry = _expiry_timestamp(node_client.get("expires_at") or node_client.get("expire_at"))
        if expiry is None:
            expiry = now + days * DAY
        await self.db.update_subscription(
            sub.id, expires_at=expiry,
            uuid=str(node_uuid) if node_uuid else None,
            client_email=returned_email, devices=plan.devices,
        )
        sub.expires_at = expiry
        sub.uuid = str(node_uuid) if node_uuid else sub.uuid
        sub.client_email = returned_email
        sub.devices = max(0, plan.devices)
        return sub

    async def links_for(self, sub: Subscription) -> list[str]:
        try:
            return await self.client.get_links(sub.client_email or sub.vpn_name)
        except H1CloudError as exc:
            log.warning("Failed to fetch links for %s: %s", sub.client_email or sub.vpn_name, exc)
            return []
