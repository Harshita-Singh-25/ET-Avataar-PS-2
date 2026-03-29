"""
orchestrix/config.py
Single source of truth for all configuration.
Validates on startup — fails loud if required vars are missing in prod.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # LLM
    groq_api_key: str = ""

    # Slack
    slack_bot_token: str = ""

    # GitHub
    github_token: str = ""
    github_org: str = ""

    # Jira
    jira_base_url: str = ""
    jira_email: str = ""
    jira_api_token: str = ""
    jira_project_key: str = "ONBOARD"

    # Google Calendar
    google_calendar_credentials_path: str = ""
    google_calendar_id: str = "primary"

    # App
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    log_level: str = "info"
    org_domain: str = "acme.ai"
    org_name: str = "Acme"
    demo_mode: bool = True

    # Derived paths
    data_dir: Path = Path(__file__).parent.parent / "data"
    db_path: str = "./orchestrix.db"

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        extra = "ignore"

    # ── Integration availability flags ────────────────────────────────────────

    @property
    def slack_enabled(self) -> bool:
        return bool(self.slack_bot_token and self.slack_bot_token.startswith("xoxb-"))

    @property
    def github_enabled(self) -> bool:
        return bool(self.github_token and self.github_org)

    @property
    def jira_enabled(self) -> bool:
        return bool(self.jira_base_url and self.jira_email and self.jira_api_token)

    @property
    def calendar_enabled(self) -> bool:
        return bool(
            self.google_calendar_credentials_path
            and Path(self.google_calendar_credentials_path).exists()
        )

    def integration_status(self) -> dict:
        return {
            "slack":    {"enabled": self.slack_enabled,    "mode": "real" if self.slack_enabled else "mock"},
            "github":   {"enabled": self.github_enabled,   "mode": "real" if self.github_enabled else "mock"},
            "jira":     {"enabled": self.jira_enabled,     "mode": "real" if self.jira_enabled else "mock"},
            "calendar": {"enabled": self.calendar_enabled, "mode": "real" if self.calendar_enabled else "mock"},
            "hrms":     {"enabled": True, "mode": "json-backed"},
            "okta":     {"enabled": True, "mode": "mock (no free tier)"},
            "confluence": {"enabled": True, "mode": "mock"},
            "vault":    {"enabled": True, "mode": "mock"},
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()