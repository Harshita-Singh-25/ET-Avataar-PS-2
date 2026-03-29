"""
orchestrix/tools/hrms.py
JSON-backed HRMS. In production this would be Workday / BambooHR / SAP.
The JSON store lives at data/employees.json.
"""
from __future__ import annotations

import json
import logging
import random
from pathlib import Path
from typing import Dict, List, Optional

from ..config import get_settings
from .base import ToolResult

log = logging.getLogger(__name__)


class HRMSClient:
    _rotation_triggered: bool = False

    def __init__(self):
        self._settings = get_settings()
        self._db = self._settings.data_dir / "employees.json"
        self._db.parent.mkdir(parents=True, exist_ok=True)
        if not self._db.exists():
            self._db.write_text("[]")

    def _load(self) -> List[Dict]:
        return json.loads(self._db.read_text())

    def _save(self, records: List[Dict]):
        self._db.write_text(json.dumps(records, indent=2))

    async def get_employee(self, identifier: str) -> ToolResult:
        """Fetch by employee_id OR work_email OR personal_email."""
        if HRMSClient._rotation_triggered:
            HRMSClient._rotation_triggered = False
            return ToolResult(
                False, None,
                "HTTP 401: Unauthorized — API key rotated mid-session",
                status_code=401,
                response_body={"error": "token_expired", "status": 401},
            )
        for r in self._load():
            if (r.get("employee_id") == identifier
                    or r.get("work_email") == identifier
                    or r.get("personal_email") == identifier):
                return ToolResult(True, r)
        return ToolResult(False, None, f"Employee not found: {identifier}", 404)

    async def get_all_employees(self) -> ToolResult:
        return ToolResult(True, self._load())

    async def provision_work_email(self, employee_id: str) -> ToolResult:
        records = self._load()
        for r in records:
            if r["employee_id"] == employee_id:
                if r.get("work_email"):
                    return ToolResult(True, {"work_email": r["work_email"], "already_existed": True})
                parts = r["full_name"].lower().split()
                email = f"{parts[0]}.{parts[-1]}@{self._settings.org_domain}"
                r["work_email"] = email
                r["status"] = "email_provisioned"
                self._save(records)
                log.info("HRMS: work email provisioned — %s", email)
                return ToolResult(True, {"work_email": email, "employee_id": employee_id})
        return ToolResult(False, None, f"Employee not found: {employee_id}", 404)

    async def update_status(self, employee_id: str, status: str) -> ToolResult:
        records = self._load()
        for r in records:
            if r["employee_id"] == employee_id:
                r["status"] = status
                self._save(records)
                return ToolResult(True, {"employee_id": employee_id, "status": status})
        return ToolResult(False, None, "Not found", 404)

    async def update_level(self, employee_id: str, new_level: str) -> ToolResult:
        records = self._load()
        for r in records:
            if r["employee_id"] == employee_id:
                old = r.get("level")
                r["level"] = new_level
                self._save(records)
                return ToolResult(True, {"employee_id": employee_id, "old_level": old, "new_level": new_level})
        return ToolResult(False, None, "Not found", 404)

    async def get_offer_letter_level(self, employee_id: str) -> ToolResult:
        return ToolResult(True, {
            "employee_id": employee_id, "offered_level": "L5",
            "signed_date": "2026-02-15",
            "offer_doc_url": f"https://confluence.{self._settings.org_domain}/offer-{employee_id}",
        })

    @classmethod
    def trigger_key_rotation(cls):
        cls._rotation_triggered = True
        log.warning("HRMS: key rotation triggered — next call returns 401")