"""
orchestrix/tools/slack.py

Real Slack integration.
- Messages are only logged AFTER the API confirms delivery.
- Failures return the full JSON body as response_body so retry.py can
  classify errors semantically (permanent vs transient).
- Falls back to demo mode (terminal only) if no token configured.

Bot scopes required: chat:write, channels:read, channels:join, users:read
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from typing import Any, Dict, List, Optional

from ..config import get_settings
from .base import ToolResult

log = logging.getLogger(__name__)


class SlackClient:
    """
    Wraps slack_sdk AsyncWebClient.
    All message routing goes through _post().
    """

    def __init__(self):
        self._settings = get_settings()
        self._client = None

        if self._settings.slack_enabled:
            try:
                from slack_sdk.web.async_client import AsyncWebClient
                self._client = AsyncWebClient(token=self._settings.slack_bot_token)
                log.info("Slack: real client initialized")
            except Exception as exc:
                log.warning("Slack SDK init failed: %s — falling back to mock", exc)

    # ── Core send ─────────────────────────────────────────────────────────────

    async def _post(
        self,
        channel: str,
        text: str,
        blocks: Optional[List] = None,
        thread_ts: Optional[str] = None,
    ) -> ToolResult:
        """
        Post a message. Does NOT log anything before the API call.
        Logs confirmation only on success.
        Returns full response_body on failure for semantic classification.
        """
        ch = channel if channel.startswith("#") else f"#{channel}"

        # ── Mock mode ─────────────────────────────────────────────────────────
        if not self._client:
            await asyncio.sleep(0.05)
            log.info("SLACK %s | %s", ch, text[:100])
            return ToolResult(
                success=True,
                data={"ts": str(time.time()), "channel": channel, "mock": True},
            )

        # ── Real API call ─────────────────────────────────────────────────────
        try:
            kwargs: Dict[str, Any] = {"channel": ch, "text": text}
            if blocks:
                kwargs["blocks"] = blocks
            if thread_ts:
                kwargs["thread_ts"] = thread_ts

            resp = await self._client.chat_postMessage(**kwargs)

            if resp.get("ok"):
                # Only log after confirmation
                log.info("SLACK %s ✓ ts=%s | %s", ch, resp.get("ts"), text[:80])
                return ToolResult(
                    success=True,
                    data={"ts": resp.get("ts"), "channel": channel},
                )
            else:
                body = dict(resp.data) if hasattr(resp, "data") else {"ok": False, "error": resp.get("error", "unknown")}
                log.warning("SLACK %s ✗ error=%s", ch, body.get("error"))
                return ToolResult(
                    success=False,
                    data=body,
                    error=json.dumps(body),
                    status_code=200,  # Slack always 200 even on error
                    response_body=body,
                )

        except Exception as exc:
            body: Dict = {}
            # slack_sdk SlackApiError has .response
            if hasattr(exc, "response"):
                try:
                    body = dict(exc.response)
                except Exception:
                    pass
            if not body:
                try:
                    body = json.loads(str(exc))
                except (json.JSONDecodeError, ValueError):
                    body = {"ok": False, "error": str(exc)}

            log.error("SLACK %s ✗ %s", ch, body.get("error", str(exc)))
            return ToolResult(
                success=False,
                data=body,
                error=json.dumps(body),
                status_code=getattr(exc, "status_code", 500),
                response_body=body,
            )

    # ── Public API ────────────────────────────────────────────────────────────

    async def post_to_channel(
        self,
        channel: str,
        text: str,
        blocks: Optional[List] = None,
    ) -> ToolResult:
        return await self._post(channel, text, blocks)

    async def post_onboarding_welcome(
        self,
        work_email: str,
        employee_name: str,
        message: str,
    ) -> ToolResult:
        """Post welcome to #onboarding-log, tagging the new hire."""
        handle = work_email.split("@")[0]
        text = f"*Welcome to {self._settings.org_name}, {employee_name}!*\n*@{handle}* — {message}"
        return await self._post("onboarding-log", text)

    async def post_onboarding_complete(
        self,
        work_email: str,
        employee_name: str,
        summary: str,
    ) -> ToolResult:
        handle = work_email.split("@")[0]
        text = f"*Onboarding complete, {employee_name}!*\n*@{handle}* — {summary}"
        return await self._post("onboarding-log", text)

    async def create_it_ticket(
        self,
        title: str,
        body: str,
        assignee: str = "it-ops",
        sla_hours: int = 2,
    ) -> ToolResult:
        ticket = f"TICKET-{random.randint(1000, 9999)}"
        text = (
            f"🎫 *{ticket}: {title}*\n{body}\n"
            f"→ Assigned: *@{assignee}* | SLA: {sla_hours}h"
        )
        result = await self._post("it-support", text)
        if result.success and isinstance(result.data, dict):
            result.data["ticket_id"] = ticket
        return result

    async def send_escalation(
        self,
        channel: str,
        title: str,
        body: str,
        sla_hours: int = 2,
    ) -> ToolResult:
        text = f"⚠️ *ESCALATION: {title}*\n{body}\nSLA: {sla_hours}h"
        return await self._post(channel, text)

    async def send_dm(self, email: str, message: str) -> ToolResult:
        """
        Send a DM to a user by email.
        Looks up their Slack user ID first.
        Falls back to posting in #onboarding-log if DM fails.
        """
        if not self._client:
            log.info("SLACK DM → %s | %s", email, message[:80])
            return ToolResult(success=True, data={"mock": True, "to": email})

        try:
            # Look up user by email
            user_resp = await self._client.users_lookupByEmail(email=email)
            if not user_resp.get("ok"):
                log.warning("Slack: user not found for %s, falling back to channel", email)
                return await self._post("onboarding-log", f"[DM for {email}]: {message}")

            user_id = user_resp["user"]["id"]
            # Open DM conversation
            conv_resp = await self._client.conversations_open(users=[user_id])
            if not conv_resp.get("ok"):
                return await self._post("onboarding-log", f"[DM for {email}]: {message}")

            channel_id = conv_resp["channel"]["id"]
            return await self._post(channel_id, message)

        except Exception as exc:
            log.warning("Slack DM failed (%s), falling back to channel: %s", email, exc)
            return await self._post("onboarding-log", f"[DM for {email}]: {message}")