"""Clerk actions shared by the command line and the Streamlit front end.

No printing here: each function returns data and raises on bad input, so both
front ends show the outcome their own way.
"""
from __future__ import annotations

import json
import shutil
from typing import Any

from . import config, store


def seed_samples() -> list[tuple[str, bool]]:
    """Copy data/claims.json into the inbox. Returns (claim id, newly saved?) per sample."""
    samples = json.loads(config.SAMPLE_CLAIMS.read_text(encoding="utf-8"))
    out = []
    for s in samples:
        if store.load_claim(s["id"]):
            out.append((s["id"], False))
            continue
        store.save_claim(s, claim_id=s["id"])
        out.append((s["id"], True))
    return out


def amend_claim(claim_id: str, changes: dict[str, Any]) -> dict[str, Any]:
    """Record new information from the employee (e.g. the receipt arrived).

    Goes through the same intake validation, and the change is kept in the claim's
    history. Raises KeyError for an unknown claim, ClaimValidationError for bad input.
    """
    c = store.load_claim(claim_id)
    if not c:
        raise KeyError(f"no claim {claim_id}")
    clean = store.normalise_claim({**c, **changes})
    amended = {"id": c["id"], **clean,
               "amendments": c.get("amendments", []) + [{"at": store.now_iso(), "changed": changes}]}
    store._atomic_write(config.INBOX / f"{c['id']}.json", json.dumps(amended, indent=2))
    return amended


def export_results() -> list[dict[str, Any]]:
    """Write results/ (one JSON + reply per claim, all_decisions.json, summary.md)."""
    config.RESULTS_DIR.mkdir(exist_ok=True)
    rows = []
    for c in store.list_claims():
        d = store.load_decision(c["id"])
        if not d:
            continue
        seven = {k: d[k] for k in ("claim_id", "decision", "approved_amount_usd", "policy_refs", "flags",
                                   "reply_to_employee", "escalate_to")}
        seven["escalation_reason"] = d.get("escalation_reason", "")
        (config.RESULTS_DIR / f"{c['id']}.json").write_text(json.dumps(seven, indent=2), encoding="utf-8")
        shutil.copy(config.OUTBOX / f"{c['id']}.reply.md", config.RESULTS_DIR / f"{c['id']}.reply.md")
        rows.append(seven)
    (config.RESULTS_DIR / "all_decisions.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    lines = ["| claim | decision | approved_amount_usd | escalate_to | flags | policy_refs |",
             "| --- | --- | ---: | --- | --- | --- |"]
    lines += [f"| {r['claim_id']} | {r['decision']} | {r['approved_amount_usd']:.2f} | {r['escalate_to']} | "
              f"{', '.join(r['flags']) or '-'} | {', '.join(r['policy_refs'])} |" for r in rows]
    (config.RESULTS_DIR / "summary.md").write_text("# Results\n\n" + "\n".join(lines) + "\n", encoding="utf-8")
    return rows


def audit_events(claim_id: str) -> list[dict[str, Any]]:
    """The audit-log entries (tool calls, results, denials) for one claim, oldest first."""
    if not config.AUDIT_FILE.exists():
        return []
    events = []
    for line in config.AUDIT_FILE.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        e = json.loads(line)
        if e.get("claim_id") == claim_id:
            events.append(e)
    return events


def run_log() -> list[dict[str, Any]]:
    """Every agent run recorded in workspace/runs.jsonl (cost, turns, tool calls)."""
    path = config.WORKSPACE / "runs.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
