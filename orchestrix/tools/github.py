"""
orchestrix/tools/github.py

Real GitHub integration using PyGitHub.
Sends actual org invitations to real email addresses.

SETUP:
  1. Create a free GitHub org at github.com/organizations/new
  2. Generate a PAT with 'admin:org' scope
  3. Set GITHUB_TOKEN and GITHUB_ORG in .env

For hackathon demo:
  - Invite judges' GitHub accounts to your demo org — they get a real email
  - The teams in the org (e.g. 'engineering', 'level-l4') are real GitHub teams

Mock mode: If no token configured, simulates the invitation and logs to terminal.
"""
from __future__ import annotations

import asyncio
import logging
from functools import lru_cache
from typing import List, Optional

from ..config import get_settings
from .base import ToolResult

log = logging.getLogger(__name__)


class GitHubClient:
    def __init__(self):
        self._settings = get_settings()
        self._gh = None
        self._org = None

        if self._settings.github_enabled:
            try:
                from github import Github, GithubException
                self._gh = Github(self._settings.github_token)
                self._org_name = self._settings.github_org
                self._org = self._gh.get_organization(self._org_name)
                log.info("GitHub: connected to org %s", self._org_name)
            except Exception as exc:
                log.warning("GitHub init failed: %s — falling back to mock", exc)
                self._gh = None

    # ── Invite member ─────────────────────────────────────────────────────────

    async def invite_member(
        self,
        email: str,
        teams: Optional[List[str]] = None,
        role: str = "direct_member",
    ) -> ToolResult:
        """
        Send a real GitHub org invitation to an email address.
        The invitee gets an actual email from GitHub.
        Optionally adds them to specified teams on acceptance.
        """
        org_name = self._settings.github_org or "demo-org"

        if not self._gh or not self._org:
            # Mock
            log.info("GITHUB (mock) invite: %s → %s teams=%s", email, org_name, teams)
            return ToolResult(
                success=True,
                data={
                    "org": org_name, "email": email,
                    "teams": teams or ["engineering"],
                    "status": "invitation_sent_mock",
                },
            )

        try:
            from github import GithubException

            # Resolve team objects
            team_objects = []
            if teams:
                for team_slug in teams:
                    try:
                        team_objects.append(self._org.get_team_by_slug(team_slug))
                    except GithubException:
                        log.warning("GitHub team '%s' not found — skipping", team_slug)

            # Run in thread (PyGitHub is sync)
            def _invite():
                return self._org.invite_user(
                    email=email,
                    role=role,
                    teams=team_objects if team_objects else [],
                )

            invitation = await asyncio.get_event_loop().run_in_executor(None, _invite)

            log.info("GITHUB ✓ invite sent: %s → %s (id=%s)", email, org_name, invitation.id)
            return ToolResult(
                success=True,
                data={
                    "org": org_name, "email": email,
                    "invitation_id": invitation.id,
                    "teams": teams or [],
                    "status": "invitation_sent",
                },
            )

        except Exception as exc:
            from github import GithubException
            body = {}
            status = 500

            if isinstance(exc, GithubException):
                status = exc.status
                body = {"message": exc.data.get("message", str(exc)), "status": status}
            else:
                body = {"message": str(exc), "status": 500}

            log.error("GITHUB ✗ invite failed for %s: %s", email, body)
            return ToolResult(
                success=False,
                data=body,
                error=str(body),
                status_code=status,
                response_body=body,
            )

    async def remove_from_org(self, username: str) -> ToolResult:
        if not self._gh or not self._org:
            log.info("GITHUB (mock) remove: %s", username)
            return ToolResult(success=True, data={"removed": username, "mock": True})
        try:
            def _remove():
                member = self._gh.get_user(username)
                self._org.remove_from_members(member)
            await asyncio.get_event_loop().run_in_executor(None, _remove)
            log.info("GITHUB ✓ removed %s from %s", username, self._settings.github_org)
            return ToolResult(success=True, data={"removed": username})
        except Exception as exc:
            return ToolResult(success=False, data=None, error=str(exc))

    async def ensure_team_exists(self, team_name: str) -> ToolResult:
        """Create team if it doesn't exist."""
        if not self._org:
            return ToolResult(success=True, data={"team": team_name, "mock": True})
        try:
            def _ensure():
                try:
                    return self._org.get_team_by_slug(team_name.lower().replace(" ", "-"))
                except Exception:
                    return self._org.create_team(team_name, privacy="closed")
            team = await asyncio.get_event_loop().run_in_executor(None, _ensure)
            return ToolResult(success=True, data={"team": team.name, "id": team.id})
        except Exception as exc:
            return ToolResult(success=False, data=None, error=str(exc))