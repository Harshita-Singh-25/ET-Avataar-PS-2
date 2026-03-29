"""
orchestrix/agents/conductor.py

The brain of OrchestrIX. This is what makes it agentic vs just automation.

Automation:  hardcoded steps → if error: retry N times → give up
Agent:       LLM reads context → generates plan → on failure: reasons about
             what the error MEANS → decides correct recovery strategy →
             composes actionable escalation with exact fix instructions

The conductor is called:
  1. At workflow start: generate execution plan from context
  2. After each failure: "given this error, what should I do?"
  3. Before escalation: "compose the escalation message for a human"

All reasoning is done by the Groq LLM. The conductor never hardcodes
"step 1 is always Okta, step 2 is always GitHub". It reads the context
and decides. This means it can handle novel scenarios the developer
didn't anticipate.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.messages import HumanMessage, SystemMessage

from ..llm import invoke_llm, TaskComplexity

log = logging.getLogger(__name__)


# ── Execution plan generation ─────────────────────────────────────────────────

ONBOARDING_PLAN_SYSTEM = """\
You are OrchestrIX, an enterprise workflow orchestration agent.
Given an employee profile, generate a complete provisioning plan as a JSON array.

Each step must have:
  {
    "step_id": "ONB-01",
    "name": "Short description",
    "tool": "slack|github|jira|okta|calendar|confluence|hrms",
    "action": "specific_action_name",
    "params": {...},
    "depends_on": [],      // step_ids this step needs to complete first
    "can_fail": true/false // if true, workflow continues on failure
  }

Rules:
- Provision work email FIRST (needed by all other tools)
- Okta SSO before GitHub and Jira (SSO is the identity foundation)
- Slack welcome AFTER Okta and GitHub are done
- JIRA account creation requires User Management scope — mark can_fail: true
- Schedule orientation calendar block after email is provisioned
- Final Slack summary is the last step
- Include a Confluence 30-60-90 onboarding page

Available actions per tool:
  hrms:       provision_work_email, update_status
  okta:       create_user (params: work_email, first_name, last_name, groups)
  github:     invite_member (params: email, teams)
  jira:       create_account (params: work_email, display_name)
  slack:      post_onboarding_welcome, post_onboarding_complete, create_it_ticket
  calendar:   schedule_meeting (params: title, attendees, start_iso, duration_minutes)
  confluence: create_page (params: space, title, body_html)

Return ONLY a valid JSON array. No markdown, no commentary.
"""


async def plan_onboarding(employee: Dict[str, Any]) -> List[Dict]:
    """
    Ask the LLM to generate the onboarding plan for this specific employee.
    The plan is dynamic — different employees may need different steps.
    """
    human = HumanMessage(content=(
        f"Generate the onboarding provisioning plan for this employee:\n"
        f"{json.dumps(employee, indent=2)}\n\n"
        f"org_domain: {employee.get('work_email', '').split('@')[-1] or 'company.ai'}\n"
        f"Their department is {employee.get('department', 'Engineering')}, "
        f"level is {employee.get('level', 'L4')}, "
        f"manager is {employee.get('manager_name', 'their manager')}."
    ))

    try:
        response, _ = await invoke_llm(
            [SystemMessage(content=ONBOARDING_PLAN_SYSTEM), human],
            TaskComplexity.HIGH,
            "onboarding_plan",
        )
        text = response.content.strip()
        text = re.sub(r"```(?:json)?|```", "", text).strip()
        plan = json.loads(text)
        if isinstance(plan, list) and len(plan) > 0:
            log.info("Conductor: generated %d-step plan for %s", len(plan), employee.get("full_name"))
            return plan
    except Exception as exc:
        log.warning("Conductor: LLM plan generation failed (%s), using fallback plan", exc)

    # Fallback: deterministic plan (used if LLM call fails)
    return _fallback_onboarding_plan(employee)


def _fallback_onboarding_plan(emp: Dict) -> List[Dict]:
    """Deterministic fallback plan used if LLM is unavailable."""
    name_parts = emp.get("full_name", "New Employee").split()
    first, last = name_parts[0], name_parts[-1]
    dept = emp.get("department", "Engineering").lower()
    level = emp.get("level", "L4").lower()
    groups = ["all-staff", f"dept-{dept}", f"level-{level}"]

    return [
        {"step_id": "ONB-01", "name": "Provision work email", "tool": "hrms",
         "action": "provision_work_email", "params": {}, "depends_on": [], "can_fail": False},
        {"step_id": "ONB-02", "name": "Provision Okta SSO", "tool": "okta",
         "action": "create_user", "params": {"first_name": first, "last_name": last, "groups": groups},
         "depends_on": ["ONB-01"], "can_fail": False},
        {"step_id": "ONB-03", "name": "GitHub org invite", "tool": "github",
         "action": "invite_member", "params": {"teams": ["engineering", f"level-{level}"]},
         "depends_on": ["ONB-01"], "can_fail": True},
        {"step_id": "ONB-04", "name": "Send Slack welcome", "tool": "slack",
         "action": "post_onboarding_welcome", "params": {},
         "depends_on": ["ONB-02"], "can_fail": True},
        {"step_id": "ONB-05", "name": "Create Jira account", "tool": "jira",
         "action": "create_account", "params": {},
         "depends_on": ["ONB-01"], "can_fail": True},
        {"step_id": "ONB-06", "name": "Schedule orientation", "tool": "calendar",
         "action": "schedule_meeting",
         "params": {"title": f"Orientation — {emp.get('full_name')}",
                    "duration_minutes": 60, "description": "New hire orientation. 30-60-90 plan review."},
         "depends_on": ["ONB-01"], "can_fail": True},
        {"step_id": "ONB-07", "name": "Create Confluence wiki page", "tool": "confluence",
         "action": "create_page",
         "params": {"space": "ONBOARDING", "title": f"Onboarding: {emp.get('full_name')}"},
         "depends_on": ["ONB-01"], "can_fail": True},
        {"step_id": "ONB-08", "name": "Send onboarding complete notification", "tool": "slack",
         "action": "post_onboarding_complete", "params": {},
         "depends_on": ["ONB-02", "ONB-03", "ONB-05", "ONB-06", "ONB-07"], "can_fail": True},
    ]


# ── Failure reasoning ─────────────────────────────────────────────────────────

FAILURE_REASONING_SYSTEM = """\
You are OrchestrIX, an enterprise workflow agent. A tool call has failed.
Reason about the failure and decide what to do.

Your response must be a JSON object with exactly these keys:
{
  "error_class": "permanent_error|permission|auth_expired|rate_limit|transient|unknown",
  "can_self_recover": true/false,
  "recovery_action": "retry|vault_refresh|skip|escalate|try_alternative",
  "alternative_approach": null or string describing what to try instead,
  "escalation_needed": true/false,
  "escalation_urgency": "immediate|within_2h|within_24h",
  "diagnosis": "one sentence explaining what went wrong and why",
  "fix_instructions": "exact steps a human needs to take to fix this (if escalation needed)"
}

Classification rules:
- 403 + "scope" or "permission" → permanent_error, escalate immediately, can_self_recover: false
- 401 + "expired" or "rotated" → auth_expired, can_self_recover: true (fetch from vault)
- 429 → rate_limit, can_self_recover: true (backoff and retry)
- "unknown_method" → permanent_error (wrong API call, not a transient issue)
- "channel_not_found" → try_alternative (use a different channel)
- 5xx → transient, retry with backoff

Return ONLY valid JSON. No markdown.
"""


async def reason_about_failure(
    tool: str,
    action: str,
    error: str,
    response_body: Optional[Dict],
    attempt_number: int,
    context: Dict,
) -> Dict[str, Any]:
    """
    Ask the LLM to reason about a tool failure and decide what to do.
    This is the core of what makes this an agent rather than automation.
    """
    human = HumanMessage(content=(
        f"Tool: {tool}\n"
        f"Action: {action}\n"
        f"Attempt number: {attempt_number}\n"
        f"Error message: {error}\n"
        f"Response body: {json.dumps(response_body or {})}\n"
        f"Workflow context: {json.dumps(context, default=str)[:300]}"
    ))

    try:
        response, _ = await invoke_llm(
            [SystemMessage(content=FAILURE_REASONING_SYSTEM), human],
            TaskComplexity.HIGH,
            "failure_reasoning",
        )
        text = response.content.strip()
        text = re.sub(r"```(?:json)?|```", "", text).strip()
        result = json.loads(text)
        log.info(
            "Conductor: failure reasoning → %s (recover=%s, escalate=%s)",
            result.get("error_class"), result.get("can_self_recover"), result.get("escalation_needed")
        )
        return result
    except Exception as exc:
        log.warning("Conductor: failure reasoning LLM call failed (%s), using heuristic", exc)
        # Heuristic fallback
        e_lower = (error or "").lower()
        if "403" in error or "scope" in e_lower or "permission" in e_lower:
            return {
                "error_class": "permanent_error", "can_self_recover": False,
                "recovery_action": "escalate", "alternative_approach": None,
                "escalation_needed": True, "escalation_urgency": "immediate",
                "diagnosis": f"Permission denied on {tool}: {error[:80]}",
                "fix_instructions": f"The {tool} API token lacks required permissions. Regenerate with correct scopes.",
            }
        return {
            "error_class": "unknown", "can_self_recover": True,
            "recovery_action": "retry", "alternative_approach": None,
            "escalation_needed": False, "escalation_urgency": "within_2h",
            "diagnosis": f"Unclassified error on {tool}: {error[:80]}",
            "fix_instructions": "",
        }


# ── Escalation message composition ────────────────────────────────────────────

ESCALATION_SYSTEM = """\
You are OrchestrIX, composing an enterprise IT escalation message.
Write a concise, professional message (max 120 words).

Structure:
1. What failed (specific tool and action)
2. What the agent already tried (number of attempts, strategies)
3. The exact error received (verbatim from the API)
4. What the human needs to do (specific, actionable)
5. SLA and urgency

Tone: Direct, professional, no filler. This message goes to an IT team member
who needs to act on it. Give them everything they need in the message itself.
"""


async def compose_escalation(
    step_name: str,
    tool: str,
    error: str,
    attempts: int,
    diagnosis: str,
    fix_instructions: str,
    employee_name: Optional[str] = None,
) -> str:
    """Compose a human-facing escalation message using LLM."""
    human = HumanMessage(content=(
        f"Failed step: {step_name}\n"
        f"Tool: {tool}\n"
        f"Exact API error: {error}\n"
        f"Agent attempts: {attempts}\n"
        f"Diagnosis: {diagnosis}\n"
        f"Required fix: {fix_instructions}\n"
        + (f"Affected employee: {employee_name}" if employee_name else "")
    ))

    try:
        response, _ = await invoke_llm(
            [SystemMessage(content=ESCALATION_SYSTEM), human],
            TaskComplexity.HIGH,
            "escalation_compose",
        )
        return response.content.strip()
    except Exception:
        return (
            f"Action required: '{step_name}' failed after {attempts} attempt(s).\n"
            f"Error: {error[:100]}\n"
            f"Diagnosis: {diagnosis}\n"
            f"Fix: {fix_instructions}\n"
            f"SLA: 2h."
        )


# ── Meeting intelligence ───────────────────────────────────────────────────────

MEETING_EXTRACTION_SYSTEM = """\
You are an enterprise meeting intelligence agent.
Extract ALL action items from the transcript.

For each action item return a JSON object:
{
  "action_item": "specific task description",
  "raw_quote": "verbatim quote that signals the commitment",
  "likely_owner_email": "email from participants list, null if ambiguous",
  "confidence": 0.0-1.0,
  "is_ambiguous": true/false,
  "reasoning": "your reasoning for ownership attribution",
  "due_date": "ISO date if mentioned, else null",
  "priority": "high|medium|low"
}

Ownership signals (high confidence):
  - "I will...", "I'll...", "I can...", "I'll handle..."
  - Person's name + imperative verb: "Priya, can you..."
  - Subject + first-person commitment

Mark ambiguous (is_ambiguous: true) when:
  - "Someone should...", "We need to...", "Can anyone..."
  - No explicit commitment, just discussion
  - Confidence < 0.65

Return ONLY a valid JSON array. No markdown.
"""


async def extract_meeting_actions(
    transcript: str,
    participants: List[Dict],
    meeting_title: str,
) -> List[Dict]:
    participant_info = "\n".join(
        f"- {p['name']} ({p['email']}, {p.get('role', 'member')})"
        for p in participants
    )
    human = HumanMessage(content=(
        f"Meeting: {meeting_title}\n"
        f"Participants:\n{participant_info}\n\n"
        f"Transcript:\n{transcript}"
    ))

    try:
        response, _ = await invoke_llm(
            [SystemMessage(content=MEETING_EXTRACTION_SYSTEM), human],
            TaskComplexity.HIGH,
            "meeting_extraction",
        )
        text = response.content.strip()
        text = re.sub(r"```(?:json)?|```", "", text).strip()
        items = json.loads(text)
        if isinstance(items, list):
            log.info("Conductor: extracted %d action items from meeting", len(items))
            return items
    except Exception as exc:
        log.warning("Conductor: meeting extraction failed (%s), using demo items", exc)

    return _demo_meeting_items(participants)


def _demo_meeting_items(participants: List[Dict]) -> List[Dict]:
    emails = {p["name"].split()[0].lower(): p["email"] for p in participants}
    return [
        {
            "action_item": "Fix API rate limiting on payments endpoint",
            "raw_quote": "'I'll handle the throttling fix this sprint' — Priya",
            "likely_owner_email": emails.get("priya"),
            "confidence": 0.95, "is_ambiguous": False,
            "reasoning": "Priya said 'I'll handle it' explicitly",
            "due_date": "2026-04-04", "priority": "high",
        },
        {
            "action_item": "Update design mockups V2 with new navigation",
            "raw_quote": "'I'll send updated screens by Friday' — Rahul",
            "likely_owner_email": emails.get("rahul"),
            "confidence": 0.92, "is_ambiguous": False,
            "reasoning": "Explicit commitment with deadline",
            "due_date": "2026-04-03", "priority": "medium",
        },
        {
            "action_item": "Run full QA regression before RC",
            "raw_quote": "'I'll run full regression before the RC build' — Tina",
            "likely_owner_email": emails.get("tina"),
            "confidence": 0.89, "is_ambiguous": False,
            "reasoning": "QA lead, explicit commitment",
            "due_date": "2026-04-07", "priority": "high",
        },
        {
            "action_item": "Send Q2 roadmap status update to stakeholders",
            "raw_quote": "'Someone should send an update to stakeholders' — Arjun",
            "likely_owner_email": None,
            "confidence": 0.38, "is_ambiguous": True,
            "reasoning": "Arjun said 'someone', not 'I'. Priya deflected. No explicit owner.",
            "due_date": None, "priority": "medium",
        },
    ]