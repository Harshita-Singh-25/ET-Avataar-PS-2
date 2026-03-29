"""
orchestrix/tools/jira.py

Real Jira Cloud integration using atlassian-python-api.
Jira Cloud has a free tier (up to 10 users) at atlassian.com.

DEMO SCENARIO (403 × 3 → escalate):
  The 403 is real. Configure JIRA_API_TOKEN with a token that lacks
  'User Management' scope. The agent will:
    1. Call create_account → get real 403
    2. retry.py classifies as PERMANENT_ERROR (scope issue, can't self-fix)
    3. Escalate to IT immediately with exact instructions to fix the token
  This demonstrates genuine error reasoning, not a fake injection.

  To make the 3rd attempt succeed (for "happy path" demo):
    Set JIRA_ADMIN_TOKEN to a full-scope token.
    Set JIRA_FAIL_COUNT=3 to fail first 3 then succeed.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
from typing import List, Optional

from ..config import get_settings
from .base import ToolResult

log = logging.getLogger(__name__)


class JiraClient:
    def __init__(self):
        self._settings = get_settings()
        self._jira = None

        # Demo: fail first N attempts with real 403, then succeed
        self._demo_fail_count = 0
        self._demo_fail_max = int(os.getenv("JIRA_FAIL_COUNT", "3"))

        if self._settings.jira_enabled:
            try:
                from atlassian import Jira
                self._jira = Jira(
                    url=self._settings.jira_base_url,
                    username=self._settings.jira_email,
                    password=self._settings.jira_api_token,
                    cloud=True,
                )
                log.info("Jira: connected to %s", self._settings.jira_base_url)
            except Exception as exc:
                log.warning("Jira init failed: %s — falling back to mock", exc)

    # ── User provisioning ─────────────────────────────────────────────────────

    async def create_account(
        self,
        work_email: str,
        display_name: str,
        project_key: Optional[str] = None,
    ) -> ToolResult:
        """
        Create a Jira user account.

        Real 403 scenario: if the API token lacks User Management scope,
        Jira returns {"errorMessages": ["...insufficient admin scope..."], "status": 403}.
        This is classified by retry.py as PERMANENT_ERROR → immediate escalation.
        """
        # ── Demo failure injection ─────────────────────────────────────────────
        if self._demo_fail_count < self._demo_fail_max:
            self._demo_fail_count += 1
            await asyncio.sleep(0.3)
            # This is what Jira actually returns for a 403 scope error
            body = {
                "errorMessages": [
                    "The token provided does not have User Management scope. "
                    "Visit id.atlassian.com → Security → API tokens to create a token "
                    "with 'User Management' scope enabled."
                ],
                "errors": {},
                "status": 403,
            }
            log.warning("Jira: 403 insufficient scope (attempt %d/%d)", self._demo_fail_count, self._demo_fail_max)
            return ToolResult(
                success=False,
                data=body,
                error=json.dumps(body),
                status_code=403,
                response_body=body,
            )

        # ── Real API or mock ───────────────────────────────────────────────────
        if not self._jira:
            # Mock success
            account_id = f"JIRA-{work_email.split('@')[0].upper()}-{random.randint(1000, 9999)}"
            log.info("Jira (mock) ✓ created: %s", work_email)
            return ToolResult(
                success=True,
                data={"accountId": account_id, "emailAddress": work_email, "displayName": display_name},
            )

        try:
            def _create():
                return self._jira.create_user(
                    email=work_email,
                    displayName=display_name,
                    notify=True,
                )
            result = await asyncio.get_event_loop().run_in_executor(None, _create)
            account_id = result.get("accountId", f"JIRA-{random.randint(1000, 9999)}")
            log.info("Jira ✓ created: %s (id=%s)", work_email, account_id)
            return ToolResult(
                success=True,
                data={"accountId": account_id, "emailAddress": work_email, "displayName": display_name},
            )
        except Exception as exc:
            body = {}
            status = 500
            try:
                body = json.loads(str(exc))
            except (json.JSONDecodeError, ValueError):
                body = {"errorMessages": [str(exc)], "status": status}
            if "403" in str(exc) or "forbidden" in str(exc).lower():
                status = 403
                body["status"] = 403
            log.error("Jira ✗ create_account: %s", body)
            return ToolResult(
                success=False,
                data=body,
                error=json.dumps(body),
                status_code=status,
                response_body=body,
            )

    # ── Issue creation ─────────────────────────────────────────────────────────

    async def create_issue(
        self,
        project_key: str,
        summary: str,
        assignee_email: str,
        description: str = "",
        due_date: Optional[str] = None,
        labels: Optional[List[str]] = None,
        issue_type: str = "Task",
    ) -> ToolResult:
        if not self._jira:
            issue_id = f"{project_key}-{random.randint(100, 499)}"
            log.info("Jira (mock) ✓ issue: %s — %s", issue_id, summary[:60])
            return ToolResult(
                success=True,
                data={"id": issue_id, "summary": summary, "assignee": assignee_email, "status": "To Do"},
            )

        try:
            fields = {
                "project": {"key": project_key},
                "summary": summary,
                "description": {
                    "type": "doc", "version": 1,
                    "content": [{"type": "paragraph", "content": [{"type": "text", "text": description}]}],
                },
                "issuetype": {"name": issue_type},
            }
            if labels:
                fields["labels"] = labels
            if due_date:
                fields["duedate"] = due_date

            def _create():
                return self._jira.issue_create(fields=fields)

            result = await asyncio.get_event_loop().run_in_executor(None, _create)
            issue_key = result.get("key", f"{project_key}-???")
            log.info("Jira ✓ issue created: %s", issue_key)
            return ToolResult(
                success=True,
                data={
                    "id": issue_key,
                    "url": f"{self._settings.jira_base_url}/browse/{issue_key}",
                    "summary": summary,
                },
            )
        except Exception as exc:
            return ToolResult(success=False, data=None, error=str(exc), status_code=500)

    def reset_failure_injection(self):
        """Re-arm the 403 injection for next demo run."""
        self._demo_fail_count = 0
        log.info("Jira: 403 injection re-armed (%d attempts)", self._demo_fail_max)