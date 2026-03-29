"""
orchestrix/core/retry.py — see outputs/retry.py for full version.
This file re-exports from the fixed version.
"""
# The complete retry.py was already produced. This is the same file.
# Copy the content from outputs/retry.py into this location.
# Key changes from original:
#   - PERMANENT_ERROR class (wrong request — never retry)
#   - parse_error_body() + extract_api_error_code() for semantic classification
#   - classify_error() reads JSON bodies, not just string-matches exceptions
#   - call_with_retry() passes response_body into classify_error()
#   - diagnosis string in RetryResult for actionable escalations

from __future__ import annotations

import asyncio
import json
import random
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

from ..tools.base import ToolResult


class ErrorClass(str, Enum):
    PERMANENT_ERROR = "permanent_error"
    AUTH_EXPIRED    = "auth_expired"
    PERMISSION      = "permission"
    RATE_LIMIT      = "rate_limit"
    TIMEOUT         = "timeout"
    SERVER_ERROR    = "server_error"
    INJECTED        = "injected"
    UNKNOWN         = "unknown"


SLACK_PERMANENT_ERRORS = {
    "unknown_method", "invalid_auth", "not_authed", "account_inactive",
    "token_revoked", "no_permission", "channel_not_found", "is_archived",
    "msg_too_long", "no_text", "invalid_arguments",
    "method_not_supported_for_channel_type", "missing_scope", "org_login_required",
}

JIRA_PERMANENT_ERRORS = {
    "insufficient admin scope", "no admin permission",
    "project does not exist", "issue type not found",
    "field not on screen", "invalid field value",
}

GITHUB_PERMANENT_ERRORS = {
    "not found", "resource not accessible", "requires authentication",
    "email is already in use",
    "organization has enabled oauth app access restrictions",
}

GENERIC_PERMANENT_PATTERNS = {
    "unknown_method", "invalid_method", "method_not_found",
    "not_implemented", "unsupported", "malformed",
    "invalid_arguments", "bad_request", "validation_failed",
}


def parse_error_body(raw: str) -> Dict[str, Any]:
    if not raw:
        return {}
    raw = raw.strip()
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except (json.JSONDecodeError, ValueError):
        pass
    b, e = raw.find("{"), raw.rfind("}")
    if b != -1 and e > b:
        try:
            parsed = json.loads(raw[b:e + 1])
            if isinstance(parsed, dict):
                return parsed
        except (json.JSONDecodeError, ValueError):
            pass
    return {}


def extract_api_error_code(body: Dict[str, Any]) -> Optional[str]:
    if not body:
        return None
    if "error" in body and isinstance(body["error"], str):
        return body["error"].lower().strip()
    if "message" in body and isinstance(body["message"], str):
        return body["message"].lower().strip()
    if "errorMessages" in body:
        msgs = body["errorMessages"]
        if msgs and isinstance(msgs, list):
            return msgs[0].lower().strip()
    if "errors" in body and isinstance(body["errors"], dict):
        first = next(iter(body["errors"].values()), None)
        if first:
            return str(first).lower().strip()
    return None


def _guidance(code: str, service: str) -> str:
    guidance = {
        "unknown_method": "URL typo or SDK version mismatch. Check endpoint URL and SDK version.",
        "channel_not_found": "Channel doesn't exist or bot not invited. /invite @bot in channel.",
        "missing_scope": "OAuth scope not granted. Reinstall Slack app with chat:write scope.",
        "not_authed": "No token. Set SLACK_BOT_TOKEN in .env",
        "invalid_auth": "Token structurally invalid. Generate new token at api.slack.com/apps.",
        "insufficient admin scope": "Jira token lacks User Management scope. Regenerate at id.atlassian.com.",
    }
    return guidance.get(code, f"Fix the {service} configuration.")


def classify_error(
    error: str,
    status_code: int,
    tool_name: str = "",
    response_body: Optional[Dict] = None,
) -> tuple[ErrorClass, str]:
    if not error and not response_body:
        return ErrorClass.UNKNOWN, "No error information."

    e_lower = (error or "").lower()
    if response_body is None:
        response_body = parse_error_body(error or "")

    api_code = extract_api_error_code(response_body)

    if api_code:
        tool_lower = tool_name.lower()

        if tool_lower == "slack" and api_code in SLACK_PERMANENT_ERRORS:
            diag = f"Slack returned permanent error '{api_code}'. " + _guidance(api_code, "slack")
            return ErrorClass.PERMANENT_ERROR, diag

        if tool_lower == "jira":
            for pat in JIRA_PERMANENT_ERRORS:
                if pat in api_code:
                    diag = f"Jira permanent error: '{api_code}'. " + _guidance(api_code, "jira")
                    return ErrorClass.PERMANENT_ERROR, diag

        if tool_lower == "github":
            for pat in GITHUB_PERMANENT_ERRORS:
                if pat in api_code:
                    return ErrorClass.PERMANENT_ERROR, f"GitHub permanent error: '{api_code}'."

        for pat in GENERIC_PERMANENT_PATTERNS:
            if pat in api_code:
                return ErrorClass.PERMANENT_ERROR, f"Malformed request error: '{api_code}'. Fix the request."

        if api_code in {"invalid_auth", "not_authed", "token_revoked"}:
            return ErrorClass.AUTH_EXPIRED, f"Token invalid: '{api_code}'."
        if api_code in {"missing_scope", "no_permission", "forbidden"}:
            return ErrorClass.PERMISSION, f"Permission denied: '{api_code}'."
        if api_code in {"ratelimited", "rate_limited", "too_many_requests"}:
            return ErrorClass.RATE_LIMIT, f"Rate limited: '{api_code}'."

    if status_code == 401 or "401" in (error or "") or "unauthorized" in e_lower or "token expired" in e_lower:
        return ErrorClass.AUTH_EXPIRED, "HTTP 401 — credentials expired. Will refresh from vault."
    if status_code == 403 or "403" in (error or "") or "forbidden" in e_lower or "insufficient" in e_lower or "scope" in e_lower:
        return ErrorClass.PERMISSION, f"HTTP 403 — permission denied. Token needs additional scopes."
    if status_code == 429 or "rate limit" in e_lower or "too many" in e_lower:
        return ErrorClass.RATE_LIMIT, "Rate limited. Will backoff."
    if status_code == 408 or "timeout" in e_lower or "connection" in e_lower:
        return ErrorClass.TIMEOUT, "Network timeout. Will retry."
    if status_code >= 500 or "server error" in e_lower:
        return ErrorClass.SERVER_ERROR, f"HTTP {status_code} server error. Will retry."
    if "injected" in e_lower or "demo failure" in e_lower:
        return ErrorClass.INJECTED, "Injected demo failure."

    return ErrorClass.UNKNOWN, f"Unclassified ({status_code}): {(error or '')[:100]}"


def backoff_seconds(attempt: int, ec: ErrorClass) -> float:
    base = {
        ErrorClass.RATE_LIMIT: 2.0, ErrorClass.TIMEOUT: 0.5,
        ErrorClass.SERVER_ERROR: 1.0, ErrorClass.AUTH_EXPIRED: 0.3,
        ErrorClass.UNKNOWN: 0.5, ErrorClass.INJECTED: 0.5,
        ErrorClass.PERMISSION: 0.0, ErrorClass.PERMANENT_ERROR: 0.0,
    }.get(ec, 0.5)
    return min(base * (2 ** attempt) + random.uniform(0, 0.3), 5.0)


# Vault credential refresh
_credential_cache: Dict[str, str] = {}
TOOL_VAULT_PATHS = {
    "slack": "/secrets/slack-bot-token", "jira": "/secrets/jira-api-token",
    "hrms": "/secrets/hrms-prod-api", "okta": "/secrets/okta-api-token",
    "github": "/secrets/github-pat", "confluence": "/secrets/confluence-token",
}


async def refresh_credential(tool_name: str) -> Optional[str]:
    from ..tools import vault
    path = TOOL_VAULT_PATHS.get(tool_name)
    if not path:
        return None
    result = await vault().get_secret(path)
    if result.success:
        new_key = result.data.get("value")
        _credential_cache[tool_name] = new_key
        return new_key
    return None


class RetryResult:
    def __init__(self, result: ToolResult, attempts: int,
                 error_classes: List[ErrorClass], recovered: bool,
                 escalate: bool, diagnosis: str = ""):
        self.result = result
        self.attempts = attempts
        self.error_classes = error_classes
        self.recovered = recovered
        self.escalate = escalate
        self.diagnosis = diagnosis


import logging
log = logging.getLogger(__name__)


async def call_with_retry(
    tool_name: str,
    tool_fn: Callable,
    *args,
    max_retries: int = 3,
    step_id: str = "",
    workflow_id: str = "",
    **kwargs,
) -> RetryResult:
    attempts = 0
    error_classes: List[ErrorClass] = []
    diagnosis = ""
    result = None

    while attempts <= max_retries:
        try:
            result = await tool_fn(*args, **kwargs)
        except asyncio.TimeoutError:
            result = ToolResult(False, None, "Request timed out", 408)
        except Exception as exc:
            result = ToolResult(False, None, str(exc), 500)

        if result.success:
            return RetryResult(result, attempts + 1, error_classes, attempts > 0, False)

        # Use response_body from ToolResult if available
        response_body = result.response_body
        if response_body is None and isinstance(result.data, dict):
            response_body = result.data
        if response_body is None:
            response_body = parse_error_body(result.error or "")

        ec, diagnosis = classify_error(
            result.error or "", result.status_code,
            tool_name=tool_name, response_body=response_body,
        )
        error_classes.append(ec)

        log.warning("[%s] attempt %d: %s — %s", tool_name, attempts + 1, ec.value, diagnosis[:80])

        if ec == ErrorClass.PERMANENT_ERROR:
            log.error("[%s] PERMANENT ERROR — aborting. Diagnosis: %s", tool_name, diagnosis)
            return RetryResult(result, attempts + 1, error_classes, False, True, diagnosis)

        if ec == ErrorClass.PERMISSION:
            log.error("[%s] PERMISSION ERROR — escalating. Diagnosis: %s", tool_name, diagnosis)
            return RetryResult(result, attempts + 1, error_classes, False, True, diagnosis)

        if attempts >= max_retries:
            log.error("[%s] retries exhausted after %d attempts. %s", tool_name, attempts + 1, diagnosis)
            return RetryResult(result, attempts + 1, error_classes, False, True, diagnosis)

        if ec == ErrorClass.AUTH_EXPIRED:
            new_cred = await refresh_credential(tool_name)
            log.info("[%s] credential %s from vault", tool_name, "refreshed" if new_cred else "refresh failed")

        wait = backoff_seconds(attempts, ec)
        if wait > 0:
            log.info("[%s] backoff %.1fs before retry %d/%d", tool_name, wait, attempts + 1, max_retries)
            await asyncio.sleep(wait)

        attempts += 1

    return RetryResult(result, attempts, error_classes, False, True, diagnosis)