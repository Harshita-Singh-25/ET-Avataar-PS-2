"""
orchestrix/tools/__init__.py
Singleton tool registry. Import tools from here, not from individual modules.
All singletons are lazy-initialized on first access.
"""
from __future__ import annotations

from functools import lru_cache

from .slack import SlackClient
from .github import GitHubClient
from .jira import JiraClient
from .hrms import HRMSClient
from .base import ToolResult


# ── Lazy singletons ───────────────────────────────────────────────────────────

@lru_cache(maxsize=1)
def slack() -> SlackClient:
    return SlackClient()

@lru_cache(maxsize=1)
def github() -> GitHubClient:
    return GitHubClient()

@lru_cache(maxsize=1)
def jira() -> JiraClient:
    return JiraClient()

@lru_cache(maxsize=1)
def hrms() -> HRMSClient:
    return HRMSClient()


# ── Inline mocks for tools without free tiers ─────────────────────────────────
# Okta, Calendar, Vault, Confluence are mocked.
# The intelligence of the system does not depend on these being real.
# What matters is that the agent *reasons correctly* when they fail.

import asyncio
import logging
import random
import time
from typing import Any, Dict, List, Optional

log = logging.getLogger(__name__)


class OktaClient:
    async def create_user(self, work_email: str, first_name: str, last_name: str,
                          groups: Optional[List[str]] = None) -> ToolResult:
        await asyncio.sleep(0.1)
        uid = f"OKTA_{work_email.split('@')[0].upper()}_{random.randint(10000, 99999)}"
        log.info("OKTA: provisioned %s groups=%s", work_email, groups)
        return ToolResult(True, {"id": uid, "login": work_email,
                                  "status": "PROVISIONED", "groups": groups or []})

    async def revoke_groups(self, user_id: str, groups: List[str]) -> ToolResult:
        await asyncio.sleep(0.05)
        log.info("OKTA: revoked groups %s for %s", groups, user_id)
        return ToolResult(True, {"user_id": user_id, "groups_revoked": groups})


class CalendarClient:
    async def schedule_meeting(self, title: str, attendees: List[str],
                               start_iso: str, duration_minutes: int = 60,
                               room: Optional[str] = None,
                               description: str = "") -> ToolResult:
        await asyncio.sleep(0.1)
        eid = f"EVT_{random.randint(10000, 99999)}"
        log.info("CALENDAR: '%s' for %s", title, attendees)
        return ToolResult(True, {"event_id": eid, "title": title,
                                  "attendees": attendees, "start": start_iso,
                                  "meet_link": f"https://meet.google.com/orch-{random.randint(100,999)}"})

    async def check_ooo(self, email: str) -> ToolResult:
        is_ooo = "nikhil" in email.lower() or "rao" in email.lower()
        return ToolResult(True, {
            "email": email, "is_ooo": is_ooo,
            "ooo_start": "2026-03-26" if is_ooo else None,
            "ooo_end":   "2026-03-30" if is_ooo else None,
            "delegate":  "sanjana.kapoor@acme.com" if is_ooo else None,
        })


class VaultClient:
    async def get_secret(self, path: str) -> ToolResult:
        await asyncio.sleep(0.05)
        key = f"FRESH_KEY_{random.randint(100000, 999999)}"
        log.info("VAULT: %s → %s…", path, key[:16])
        return ToolResult(True, {"path": path, "value": key,
                                  "lease_id": f"lease_{random.randint(1000,9999)}", "lease_hours": 24})


class ConfluenceClient:
    async def create_page(self, space: str, title: str,
                          body_html: str, parent_id: Optional[str] = None) -> ToolResult:
        await asyncio.sleep(0.1)
        pid = str(random.randint(100000, 999999))
        log.info("CONFLUENCE: '%s' in %s", title, space)
        from ..config import get_settings
        cfg = get_settings()
        return ToolResult(True, {"id": pid, "title": title,
                                  "url": f"https://{cfg.org_domain}/wiki/spaces/{space}/pages/{pid}"})


class ProcurementClient:
    async def get_approval_request(self, request_id: str) -> ToolResult:
        return ToolResult(True, {
            "id": request_id, "title": "Vendor Contract - CloudCorp SaaS",
            "amount_usd": 48000, "created_at": time.time() - 172800,
            "approver": "nikhil.rao@acme.com", "status": "pending",
            "sla_hours": 48, "elapsed_hours": 48.2,
        })

    async def reroute_approval(self, request_id: str, new_approver: str, reason: str) -> ToolResult:
        await asyncio.sleep(0.1)
        log.info("PROCUREMENT: rerouted %s → %s", request_id, new_approver)
        return ToolResult(True, {"request_id": request_id, "new_approver": new_approver,
                                  "rerouted_at": time.time(), "reason": reason,
                                  "audit_ref": f"OVERRIDE-{random.randint(1000,9999)}"})

    async def get_approval_chain(self, request_id: str) -> ToolResult:
        return ToolResult(True, {"request_id": request_id, "chain": [
            {"approver": "manager.a@acme.com", "action": "delegated_to", "target": "manager.b@acme.com"},
            {"approver": "manager.b@acme.com", "action": "delegated_to", "target": "manager.a@acme.com"},
        ]})


# Singleton instances for mocked tools
@lru_cache(maxsize=1)
def okta() -> OktaClient:
    return OktaClient()

@lru_cache(maxsize=1)
def calendar() -> CalendarClient:
    return CalendarClient()

@lru_cache(maxsize=1)
def vault() -> VaultClient:
    return VaultClient()

@lru_cache(maxsize=1)
def confluence() -> ConfluenceClient:
    return ConfluenceClient()

@lru_cache(maxsize=1)
def procurement() -> ProcurementClient:
    return ProcurementClient()

__all__ = [
    "ToolResult",
    "slack", "github", "jira", "hrms",
    "okta", "calendar", "vault", "confluence", "procurement",
    "SlackClient", "GitHubClient", "JiraClient", "HRMSClient",
    "OktaClient", "CalendarClient", "VaultClient", "ConfluenceClient", "ProcurementClient",
]