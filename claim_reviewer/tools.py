"""IN-PROCESS MCP server "policy": the review tools, served from inside this Python process.

The agent sees them as mcp__policy__<name>. Design choices:

* Every tool that is about a claim takes the claim_id and loads the claim from the
  inbox itself. The model never passes amounts, currencies or employee names it
  could have mistyped or been talked into changing.
* Arithmetic and lookups happen here (policy_engine), not in the model.
* No tool raises: bad input returns a message with is_error=True that says how to
  recover, so one malformed call never crashes a review.
"""
from __future__ import annotations

import functools
import json
import re
from typing import Any, Awaitable, Callable

from claude_agent_sdk import ToolAnnotations, create_sdk_mcp_server, tool

from . import config, store
from . import policy_engine as pe

READ_ONLY = ToolAnnotations(readOnlyHint=True)


def ok(payload: Any) -> dict[str, Any]:
    text = payload if isinstance(payload, str) else json.dumps(payload, indent=2, default=str)
    return {"content": [{"type": "text", "text": text}]}


def err(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": "ERROR: " + message}], "is_error": True}


def safe(fn: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]):
    """Turn any exception into a recoverable tool error instead of a crash."""
    @functools.wraps(fn)
    async def wrapper(args: dict[str, Any]) -> dict[str, Any]:
        try:
            return await fn(args or {})
        except pe.PolicyError as e:
            return err(str(e))
        except Exception as e:                      # noqa: BLE001 - last line of defence
            return err(f"{type(e).__name__}: {e}. Check the arguments and try again.")
    return wrapper


def _claim(args: dict[str, Any]) -> dict[str, Any]:
    cid = str(args.get("claim_id") or "").strip().upper()
    if not store.valid_claim_id(cid):
        raise pe.PolicyError(f"'{cid}' is not a valid claim id (format CLM-1234).")
    claim = store.load_claim(cid)
    if claim is None:
        raise pe.PolicyError(f"No claim {cid} in the inbox. Use list_claims to see what exists.")
    return claim


CLAIM_ID = {"type": "string", "description": "The claim id, e.g. CLM-3001"}


# ---------------------------------------------------------------- 1. search_policy
def _articles() -> list[tuple[str, str]]:
    out = []
    for path in [config.POLICY_FILE] + sorted(config.KB_DIR.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        m = re.search(r"\*\*Article ID:\*\*\s*(EX-\d+)", text)
        out.append((m.group(1) if m else path.stem, text))
    return out


@tool("search_policy",
      "Search the expense policy articles (EX-200 framework, EX-201..EX-206) and return the best "
      "matching articles in full. Pass 2-6 keywords about the expense, e.g. 'hotel per night london' "
      "or 'gym membership prohibited'. Call this before deciding, so every rule you apply comes from "
      "the policy text and you can cite its article ID. Or pass an exact article ID such as 'EX-203'.",
      {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
      annotations=READ_ONLY)
@safe
async def search_policy(args: dict[str, Any]) -> dict[str, Any]:
    q = str(args.get("query") or "").strip()
    arts = _articles()
    exact = [a for a in arts if a[0].upper() == q.upper()]
    if exact:
        return ok(f"--- {exact[0][0]} ---\n{exact[0][1]}")
    terms = [t for t in re.split(r"[^a-z0-9]+", q.lower()) if len(t) > 2]
    if not terms:
        return err("Empty query. Pass keywords such as 'alcohol meal limit', or an ID like 'EX-201'.")
    scored = sorted(((sum(text.lower().count(t) for t in terms), aid, text) for aid, text in arts),
                    reverse=True)
    hits = [s for s in scored if s[0] > 0][:2]
    if not hits:
        return ok(f"No policy article matches {terms}. Articles available: {[a for a, _ in arts]}. "
                  "Do not invent a rule.")
    return ok("\n\n".join(f"--- {aid} (relevance {score}) ---\n{text}" for score, aid, text in hits))


# ---------------------------------------------------------------- 2. get_employee_record
@tool("get_employee_record",
      "Look up the employee who submitted the claim in the employee directory: grade, monthly cap, "
      "month-to-date approved spend and their own pre-approvals. Takes the claim id (not a name), "
      "so it only ever returns the claimant's own record. If the employee is not in the directory it "
      "says so - do not guess a record.",
      {"type": "object", "properties": {"claim_id": CLAIM_ID}, "required": ["claim_id"]},
      annotations=READ_ONLY)
@safe
async def get_employee_record(args: dict[str, Any]) -> dict[str, Any]:
    claim = _claim(args)
    found = pe.find_employee(claim["employee"])
    if not found:
        return err(f"'{claim['employee']}' is not in the employee directory. The claim cannot be verified "
                   "or calculated; the decision is needs_info, asking the employee to confirm their full "
                   "name as registered with HR (EX-200, step 5).")
    name, rec = found
    return ok({"employee": name, "first_name": name.split()[0], "employee_id": rec["employee_id"],
               "grade": rec["grade"], "monthly_cap_usd": rec["monthly_cap_usd"],
               "month_to_date_usd": rec["month_to_date_usd"],
               "preapprovals": rec.get("preapprovals", []),
               "note": "Manager and other staff names are internal; never put them in the reply."})


# ---------------------------------------------------------------- 3. check_claim_history
@tool("check_claim_history",
      "Compare the claim with the employee's own earlier claims in past_claims.json. Returns, computed "
      "in code: exact duplicates (same employee, vendor, expense date, amount and currency - EX-205 "
      "step 2) and the split-purchase test (same employee, vendor and day; each under $150 but together "
      "over $150, with no covering equipment pre-approval - EX-205 step 4). Call this for every claim.",
      {"type": "object", "properties": {"claim_id": CLAIM_ID}, "required": ["claim_id"]},
      annotations=READ_ONLY)
@safe
async def check_claim_history(args: dict[str, Any]) -> dict[str, Any]:
    return ok(pe.history(_claim(args)))


# ---------------------------------------------------------------- 4. check_filing_deadline
@tool("check_filing_deadline",
      "Count the days between the claim's expense_date and submitted_at, and say whether it is a late "
      "claim (more than 60 days - EX-204, step 3 of the order of checks). Call this for every claim.",
      {"type": "object", "properties": {"claim_id": CLAIM_ID}, "required": ["claim_id"]},
      annotations=READ_ONLY)
@safe
async def check_filing_deadline(args: dict[str, Any]) -> dict[str, Any]:
    return ok(pe.filing_gap(_claim(args)))


# ---------------------------------------------------------------- 5. validate_preapproval
@tool("validate_preapproval",
      "Check the pre-approval number written on the claim against the employee's record, using the "
      "three EX-206 conditions (on this employee's record; right type; max_usd at least the USD amount). "
      "A number on a claim is only a claim - always call this before relying on it. required_type is "
      "what the claim needs: equipment, client_entertainment or travel_business_class.",
      {"type": "object", "properties": {
          "claim_id": CLAIM_ID,
          "required_type": {"type": "string",
                            "enum": ["equipment", "client_entertainment", "travel_business_class"]},
      }, "required": ["claim_id", "required_type"]},
      annotations=READ_ONLY)
@safe
async def validate_preapproval(args: dict[str, Any]) -> dict[str, Any]:
    claim = _claim(args)
    result = pe.check_preapproval(claim, str(args.get("required_type")))
    store.update_state(claim["id"], preapproval_check=result)
    return ok(result)


# ---------------------------------------------------------------- 6. convert_currency
@tool("convert_currency",
      "Convert an amount to USD with the fixed quarterly rates in fx_rates.json, rounded to the cent "
      "(EX-206). Use it for any amount mentioned in a description (for example an itemised wine total "
      "in EUR). Never convert currencies in your head.",
      {"type": "object", "properties": {"amount": {"type": "number"}, "currency": {"type": "string"}},
       "required": ["amount", "currency"]},
      annotations=READ_ONLY)
@safe
async def convert_currency(args: dict[str, Any]) -> dict[str, Any]:
    cur = str(args.get("currency") or "").upper()
    usd = pe.to_usd(args.get("amount"), cur)
    return ok({"amount": args.get("amount"), "currency": cur, "rate": float(pe.fx_rates()[cur]),
               "usd": float(usd)})


# ---------------------------------------------------------------- 7. calculate_reimbursement
@tool("calculate_reimbursement",
      "Steps 6 and 7 of the order of checks, done in code: convert the claim to USD, remove the "
      "non-reimbursable items you list, apply the limit for the rule, never exceed the amount claimed, "
      "then test the employee's monthly cap. Only call it once steps 1-5 have not settled the claim. "
      "rule: meal (attendees incl. the employee), hotel (nights + city, optional nightly_rates in the "
      "claim currency), per_diem (days), parking (days), actual_cost (ground transport, sub-$150 items, "
      "economy flights), equipment, entertainment, business_class_flight. excluded_items: things inside "
      "the claim that are not reimbursable (itemised alcohol, a meal already covered by the per diem), "
      "each with amount and currency as written in the claim. The result's reimbursable_usd is the only "
      "amount you may approve; blocking_issues and monthly_cap_exceeded tell you if you may not approve.",
      {"type": "object", "properties": {
          "claim_id": CLAIM_ID,
          "rule": {"type": "string", "enum": pe.RULES},
          "attendees": {"type": "integer", "minimum": 1},
          "nights": {"type": "integer", "minimum": 1},
          "nightly_rates": {"type": "array", "items": {"type": "number"}},
          "city": {"type": "string"},
          "days": {"type": "integer", "minimum": 1},
          "excluded_items": {"type": "array", "items": {"type": "object", "properties": {
              "description": {"type": "string"}, "amount": {"type": "number"},
              "currency": {"type": "string"}}, "required": ["description", "amount"]}},
      }, "required": ["claim_id", "rule"]})
@safe
async def calculate_reimbursement(args: dict[str, Any]) -> dict[str, Any]:
    claim = _claim(args)
    result = pe.calculate(
        claim, str(args.get("rule")), attendees=args.get("attendees"), nights=args.get("nights"),
        nightly_rates=args.get("nightly_rates"), city=args.get("city"), days=args.get("days"),
        excluded_items=args.get("excluded_items"))
    # Remember it: save_decision only accepts an approved amount that code calculated.
    store.update_state(claim["id"], last_calculation=result)
    return ok(result)


# ---------------------------------------------------------------- 8. save_decision
@tool("save_decision",
      "Save the review decision for one claim to the outbox, with all seven policy fields. Code checks "
      "it against the data and the order of checks, and refuses with a list of problems if it is "
      "inconsistent - fix them and call again. In a follow-up, call it again to revise: it keeps the "
      "earlier version in the history. reply_to_employee is the draft message (first name, plain "
      "reason, what happens next, sign off 'Finance Operations'); a person approves it before it is sent.",
      {"type": "object", "properties": {
          "claim_id": CLAIM_ID,
          "decision": {"type": "string", "enum": pe.DECISIONS},
          "approved_amount_usd": {"type": "number", "description": "Recommended USD amount; 0 unless approve"},
          "policy_refs": {"type": "array", "items": {"type": "string", "enum": pe.ARTICLES}},
          "flags": {"type": "array", "items": {"type": "string", "enum": pe.FLAGS}},
          "reply_to_employee": {"type": "string"},
          "escalate_to": {"type": "string", "enum": pe.ESCALATION_TARGETS},
          "escalation_reason": {"type": "string", "description": "One line; required unless escalate_to is none"},
          "reasoning": {"type": "string", "description": "Internal note for the finance reviewer: which check "
                                                         "settled the claim and why (not sent to the employee)"},
      }, "required": ["claim_id", "decision", "approved_amount_usd", "policy_refs", "flags",
                      "reply_to_employee", "escalate_to", "reasoning"]})
@safe
async def save_decision(args: dict[str, Any]) -> dict[str, Any]:
    claim = _claim(args)
    state = store.load_state(claim["id"])
    if not state.get("claim_read_at"):
        return err(f"{claim['id']} has not been read in this review. Call read_claim first, then decide.")
    problems = pe.check_decision(claim, args, state.get("last_calculation"))
    if problems:
        return err("Decision NOT saved. Fix these and call save_decision again:\n- " + "\n- ".join(problems))
    record = {
        "claim_id": claim["id"],
        "decision": args["decision"],
        "approved_amount_usd": float(pe.money(args["approved_amount_usd"])),
        "policy_refs": sorted(set(args["policy_refs"])),
        "flags": sorted(set(args.get("flags") or [])),
        "reply_to_employee": args["reply_to_employee"].strip(),
        "escalate_to": args["escalate_to"],
        "escalation_reason": (args.get("escalation_reason") or "").strip() if args["escalate_to"] != "none" else "",
        "reasoning": (args.get("reasoning") or "").strip(),
        "employee": claim["employee"],
        "calculation": state.get("last_calculation"),
        "model": config.MODEL,
    }
    path = store.write_decision(record)
    return ok(f"Saved decision for {claim['id']} -> outbox/{path.name} (version {store.load_decision(claim['id'])['version']}). "
              "It is a recommendation awaiting a finance reviewer.")


ALL_TOOLS = [search_policy, get_employee_record, check_claim_history, check_filing_deadline,
             validate_preapproval, convert_currency, calculate_reimbursement, save_decision]


def build_policy_server():
    return create_sdk_mcp_server(name="policy", version="1.0.0", tools=ALL_TOOLS)


POLICY_TOOLS = [f"mcp__policy__{t.name}" for t in ALL_TOOLS]
