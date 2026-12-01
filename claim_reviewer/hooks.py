"""Hooks: Python that runs around every tool call, outside the model's control.

PreToolUse
  1. allowlist_guard - denies any tool that is not on our allow-list (defence in depth:
                       tools=[] already removes the built-ins, this catches anything else)
  2. audit_pre       - appends every attempted call to workspace/audit.jsonl
  3. reply_guard     - on save_decision only: denies the save if the draft reply breaks a
                       reply rule or hard stop; the model gets the reasons and rewrites
PostToolUse
  4. audit_post      - appends a short preview of every tool result (so the trace shows
                       what the agent saw, not only what it asked for)
"""
from __future__ import annotations

import json
from typing import Any

from claude_agent_sdk import HookMatcher

from . import config, guards, store

ALLOWED: set[str] = set()          # filled in by agent.build_options
CURRENT_CLAIM: dict[str, str | None] = {"id": None}   # set by ReviewSession, read by the audit


def _log(entry: dict[str, Any]) -> None:
    config.ensure_dirs()
    entry = {"at": store.now_iso(), "claim_id": CURRENT_CLAIM["id"], **entry}
    with config.AUDIT_FILE.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, default=str) + "\n")


def _deny(reason: str) -> dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


async def allowlist_guard(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
    name = input_data.get("tool_name", "")
    if name not in ALLOWED:
        _log({"event": "denied", "tool": name, "reason": "not on allow-list"})
        return _deny(f"Tool {name} is not available to the claim reviewer.")
    return {}


async def audit_pre(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
    _log({"event": "call", "tool": input_data.get("tool_name"), "tool_use_id": tool_use_id,
          "input": input_data.get("tool_input")})
    return {}


async def audit_post(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
    resp = input_data.get("tool_response")
    text = json.dumps(resp, default=str) if not isinstance(resp, str) else resp
    _log({"event": "result", "tool": input_data.get("tool_name"), "tool_use_id": tool_use_id,
          "output_preview": text[:600]})
    return {}


async def reply_guard(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
    args = input_data.get("tool_input") or {}
    claim = store.load_claim(str(args.get("claim_id", "")).upper())
    if claim is None:
        return {}      # the tool itself returns a helpful "no such claim" error
    problems = guards.reply_violations(claim, str(args.get("reply_to_employee", "")))
    if not problems:
        return {}
    _log({"event": "blocked", "tool": input_data.get("tool_name"), "problems": problems})
    return _deny("Draft reply blocked by the reply rules / hard stops (EX-200):\n- " + "\n- ".join(problems)
                 + "\nRewrite reply_to_employee and call save_decision again.")


def build_hooks() -> dict[str, list[HookMatcher]]:
    return {
        "PreToolUse": [
            HookMatcher(hooks=[allowlist_guard, audit_pre]),
            HookMatcher(matcher="mcp__policy__save_decision", hooks=[reply_guard]),
        ],
        "PostToolUse": [HookMatcher(hooks=[audit_post])],
    }
