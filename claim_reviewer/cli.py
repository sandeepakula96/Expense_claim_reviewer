"""Command-line front end.

    python -m claim_reviewer                       interactive menu
    python -m claim_reviewer submit                enter a claim (prompts), save it, review it
    python -m claim_reviewer seed                  copy data/claims.json into the inbox
    python -m claim_reviewer list | show CLM-3001 | trace CLM-3001
    python -m claim_reviewer review CLM-3001       run the agent on one claim
    python -m claim_reviewer ask CLM-3001 "why was the amount reduced?"
    python -m claim_reviewer chat CLM-3001         several follow-ups in a row
    python -m claim_reviewer batch                 review every pending claim, print a cost table
    python -m claim_reviewer amend CLM-3006 --receipt attached
    python -m claim_reviewer approve-reply CLM-3001 --reviewer "J. Smith"
    python -m claim_reviewer export                write results/ from the outbox
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import textwrap
from typing import Any

from . import actions, config, store
from .agent import ReviewSession, recovery_prompt, review_prompt

RULE = "-" * 78


# ======================================================================== display helpers

def print_claim(c: dict[str, Any]) -> None:
    print(f"  {c['id']}  {c['employee']}  |  {c['expense_date']}  |  {c['category']}  |  {c['vendor']}")
    print(f"  {c['amount']:.2f} {c['currency']}  |  receipt: {c['receipt']}  |  pre-approval: {c.get('pre_approval') or '-'}")
    print(textwrap.indent(textwrap.fill(c["description"], 74), "  > "))


def print_decision(d: dict[str, Any] | None) -> None:
    if not d:
        print("  (no decision saved)")
        return
    print(RULE)
    print(f"  DECISION      {d['decision'].upper()}      approved_amount_usd: {d['approved_amount_usd']:.2f}")
    print(f"  escalate_to   {d['escalate_to']}" + (f"  - {d['escalation_reason']}" if d.get("escalation_reason") else ""))
    print(f"  policy_refs   {', '.join(d['policy_refs'])}")
    print(f"  flags         {', '.join(d['flags']) or '-'}")
    print(f"  version {d.get('version')}  |  {d.get('review_status')}")
    if d.get("reasoning"):
        print(textwrap.indent(textwrap.fill("Reviewer note: " + d["reasoning"], 74), "  "))
    print(RULE)
    print("  DRAFT REPLY TO EMPLOYEE (not sent):\n")
    print(textwrap.indent(d["reply_to_employee"], "    "))
    print(RULE)


def require_claim(claim_id: str) -> dict[str, Any] | None:
    cid = claim_id.strip().upper()
    c = store.load_claim(cid)
    if c is None:
        print(f"No claim {cid!r} in the inbox. Use `list` to see claims.")
    return c


# ======================================================================== agent runs

async def run_review(claim_id: str) -> dict[str, Any]:
    claim = require_claim(claim_id)
    if not claim:
        return {}
    cid = claim["id"]
    print(f"\nReviewing {cid} with {config.MODEL} (max {config.MAX_TURNS} turns, ${config.MAX_BUDGET_USD:.2f}):")
    print_claim(claim)
    print("  Tool calls:")
    async with ReviewSession(cid) as s:
        summary = await s.ask(review_prompt(cid))
    print(f"\n  Agent: {summary['text']}")
    print(f"  [{summary['subtype']} | turns {summary['turns']} | {len(summary['tools'])} tool calls | "
          f"${summary['cost_usd']:.4f}]")
    if summary["subtype"] != "success":
        print(f"  WARNING: the run ended with '{summary['subtype']}' (turn or budget limit). "
              "Check the decision before trusting it.")
    print_decision(store.load_decision(cid))
    return summary


async def run_followup(claim_id: str, question: str) -> dict[str, Any]:
    claim = require_claim(claim_id)
    if not claim:
        return {}
    cid = claim["id"]
    sid = store.session_for(cid)
    if not sid:
        print(f"{cid} has not been reviewed yet - run `review {cid}` first.")
        return {}
    before = (store.load_decision(cid) or {}).get("version")
    print(f"\n[{cid}] resuming session {sid[:8]}...  You: {question}")
    try:
        async with ReviewSession(cid, resume=sid) as s:
            summary = await s.ask(question)
    except Exception as e:                               # session file gone, etc.
        print(f"  (could not resume the session: {e}; starting a recovery session from the saved files)")
        async with ReviewSession(cid) as s:
            summary = await s.ask(recovery_prompt(cid, question))
    print(f"\n  Agent: {summary['text']}\n  [turns {summary['turns']} | ${summary['cost_usd']:.4f}]")
    after = store.load_decision(cid) or {}
    if after.get("version") != before:
        print(f"  The saved decision was revised (version {before} -> {after.get('version')}):")
        print_decision(after)
    return summary


# ======================================================================== commands

def prompt_claim() -> dict[str, Any]:
    print("Enter the claim (Ctrl+C to cancel).")
    ask = lambda label, default="": input(f"  {label}{f' [{default}]' if default else ''}: ").strip() or default
    return {
        "employee": ask("Employee full name"),
        "expense_date": ask("Expense date (YYYY-MM-DD)"),
        "category": ask(f"Category {store.CATEGORIES}"),
        "vendor": ask("Vendor"),
        "amount": ask("Amount"),
        "currency": ask("Currency", "USD"),
        "receipt": ask("Receipt attached? (yes/no)"),
        "pre_approval": ask("Pre-approval number (blank if none)"),
        "description": ask("Description"),
    }


def cmd_submit(a: argparse.Namespace) -> None:
    raw = {k: getattr(a, k) for k in ("employee", "expense_date", "category", "vendor", "amount",
                                      "currency", "receipt", "pre_approval", "description", "submitted_at")}
    if not raw["employee"]:
        raw.update({k: v for k, v in prompt_claim().items()})
    try:
        claim = store.save_claim(raw)
    except store.ClaimValidationError as e:
        print("Claim NOT saved:\n  - " + "\n  - ".join(e.problems))
        return
    print(f"\nSaved {claim['id']} -> {config.INBOX / (claim['id'] + '.json')}")
    if not a.no_review:
        asyncio.run(run_review(claim["id"]))


def cmd_seed(a: argparse.Namespace) -> None:
    for cid, added in actions.seed_samples():
        print(f"  {cid} saved" if added else f"  {cid} already in the inbox")


def cmd_list(a: argparse.Namespace) -> None:
    rows = store.list_claims()
    if not rows:
        print("The inbox is empty. Try `seed` or `submit`.")
        return
    print(f"{'id':<10} {'employee':<16} {'date':<11} {'vendor':<26} {'amount':>12}  status")
    for c in rows:
        d = store.load_decision(c["id"]) or {}
        st = f"{d['decision']} ${d['approved_amount_usd']:.2f}" if d else "pending"
        print(f"{c['id']:<10} {c['employee'][:16]:<16} {c['expense_date']:<11} {c['vendor'][:26]:<26} "
              f"{c['amount']:>8.2f} {c['currency']}  {st}")


def cmd_show(a: argparse.Namespace) -> None:
    c = require_claim(a.claim_id)
    if c:
        print_claim(c)
        print_decision(store.load_decision(c["id"]))


def cmd_trace(a: argparse.Namespace) -> None:
    cid = a.claim_id.upper()
    if not config.AUDIT_FILE.exists():
        print("No audit log yet.")
        return
    for e in actions.audit_events(cid):
        tool = (e.get("tool") or "").replace("mcp__", "")
        if e["event"] == "call":
            print(f"{e['at']}  CALL    {tool}  {json.dumps(e.get('input'))[:150]}")
        elif e["event"] == "result":
            print(f"{e['at']}  RESULT  {tool}  {e.get('output_preview', '')[:150]}")
        else:
            print(f"{e['at']}  {e['event'].upper():<7} {tool}  {e.get('problems') or e.get('reason')}")


def cmd_review(a: argparse.Namespace) -> None:
    asyncio.run(run_review(a.claim_id))


def cmd_ask(a: argparse.Namespace) -> None:
    asyncio.run(run_followup(a.claim_id, " ".join(a.question)))


def cmd_chat(a: argparse.Namespace) -> None:
    cid = a.claim_id.upper()
    if not require_claim(cid):
        return
    print(f"Follow-up chat on {cid}. Empty line or 'exit' to stop.")
    while True:
        try:
            q = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not q or q.lower() in ("exit", "quit"):
            break
        asyncio.run(run_followup(cid, q))


def cmd_batch(a: argparse.Namespace) -> None:
    async def go():
        todo = [c["id"] for c in store.list_claims() if a.all or c["status"] == "pending"]
        out = []
        for cid in todo:
            s = await run_review(cid)
            out.append((cid, s))
        return out
    results = asyncio.run(go())
    if not results:
        print("Nothing to review.")
        return
    print(f"\n{'claim':<10} {'decision':<11} {'amount':>9}  {'escalate_to':<19} {'turns':>5} {'cost':>9}")
    total = 0.0
    for cid, s in results:
        d = store.load_decision(cid) or {}
        total += s.get("cost_usd", 0.0)
        print(f"{cid:<10} {d.get('decision', 'ERROR'):<11} {d.get('approved_amount_usd', 0):>9.2f}  "
              f"{d.get('escalate_to', '-'):<19} {s.get('turns', 0):>5} ${s.get('cost_usd', 0):>8.4f}")
    print(f"{'total':<10} {'':<11} {'':>9}  {'':<19} {'':>5} ${total:>8.4f}   "
          f"(avg ${total / len(results):.4f} per claim, model {config.MODEL})")


def cmd_amend(a: argparse.Namespace) -> None:
    """A clerk records new information from the employee (e.g. the receipt arrived).
    Goes through the same intake validation; the change is kept in the claim's history."""
    c = require_claim(a.claim_id)
    if not c:
        return
    changes = {k: v for k, v in (("receipt", a.receipt), ("pre_approval", a.pre_approval),
                                 ("description", a.description)) if v is not None}
    if not changes:
        print("Nothing to amend (use --receipt, --pre-approval or --description).")
        return
    try:
        actions.amend_claim(c["id"], changes)
    except store.ClaimValidationError as e:
        print("Amendment NOT saved:\n  - " + "\n  - ".join(e.problems))
        return
    print(f"{c['id']} amended: {changes}. Ask a follow-up (e.g. `ask {c['id']} \"The receipt has arrived, "
          f"please re-review\"`) to update the decision.")


def cmd_approve_reply(a: argparse.Namespace) -> None:
    try:
        d = store.approve_reply(a.claim_id.upper(), a.reviewer)
    except KeyError as e:
        print(e)
        return
    print(f"Reply for {d['claim_id']} approved for sending by {a.reviewer}. "
          "(Sending is outside this tool: the assistant never contacts employees.)")


def cmd_export(a: argparse.Namespace) -> None:
    rows = actions.export_results()
    print(f"Exported {len(rows)} decisions to {config.RESULTS_DIR}")


# ======================================================================== menu

def menu() -> None:
    actions = {"1": "submit a claim", "2": "list claims", "3": "show a claim", "4": "review a claim",
               "5": "follow-up chat", "6": "review all pending", "7": "load sample claims", "q": "quit"}
    while True:
        print("\nExpense Claim Reviewer  -  " + "  ".join(f"[{k}] {v}" for k, v in actions.items()))
        choice = input("> ").strip().lower()
        try:
            if choice == "1":
                cmd_submit(argparse.Namespace(employee=None, expense_date=None, category=None, vendor=None,
                                              amount=None, currency=None, receipt=None, pre_approval=None,
                                              description=None, submitted_at=None, no_review=False))
            elif choice == "2":
                cmd_list(None)
            elif choice in ("3", "4", "5"):
                cid = input("  claim id: ").strip()
                {"3": cmd_show, "4": cmd_review, "5": cmd_chat}[choice](argparse.Namespace(claim_id=cid))
            elif choice == "6":
                cmd_batch(argparse.Namespace(all=False))
            elif choice == "7":
                cmd_seed(None)
            elif choice in ("q", "quit", "exit"):
                return
        except KeyboardInterrupt:
            print("\n(cancelled)")


def main(argv: list[str] | None = None) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(prog="claim_reviewer", description="Expense claim review assistant")
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("submit", help="enter a claim, save it to inbox/, then review it")
    for f in ("employee", "expense_date", "category", "vendor", "amount", "currency", "receipt",
              "pre_approval", "description", "submitted_at"):
        s.add_argument("--" + f.replace("_", "-"), dest=f)
    s.add_argument("--no-review", action="store_true", help="save only, do not run the agent")
    s.set_defaults(fn=cmd_submit)

    sub.add_parser("seed", help="load data/claims.json into the inbox").set_defaults(fn=cmd_seed)
    sub.add_parser("list", help="list claims and their status").set_defaults(fn=cmd_list)
    for name, fn, helptext in (("show", cmd_show, "show a claim and its decision"),
                               ("review", cmd_review, "run the agent on a claim"),
                               ("chat", cmd_chat, "interactive follow-ups on a claim"),
                               ("trace", cmd_trace, "print the tool-call audit trail for a claim")):
        x = sub.add_parser(name, help=helptext)
        x.add_argument("claim_id")
        x.set_defaults(fn=fn)
    x = sub.add_parser("ask", help="one follow-up question about a reviewed claim")
    x.add_argument("claim_id")
    x.add_argument("question", nargs="+")
    x.set_defaults(fn=cmd_ask)
    x = sub.add_parser("batch", help="review every pending claim and print a summary with cost")
    x.add_argument("--all", action="store_true", help="re-review claims that already have a decision")
    x.set_defaults(fn=cmd_batch)
    x = sub.add_parser("amend", help="record new information from the employee")
    x.add_argument("claim_id")
    x.add_argument("--receipt")
    x.add_argument("--pre-approval", dest="pre_approval")
    x.add_argument("--description")
    x.set_defaults(fn=cmd_amend)
    x = sub.add_parser("approve-reply", help="a finance reviewer releases the draft reply")
    x.add_argument("claim_id")
    x.add_argument("--reviewer", required=True)
    x.set_defaults(fn=cmd_approve_reply)
    sub.add_parser("export", help="write results/ from the outbox").set_defaults(fn=cmd_export)

    a = p.parse_args(argv)
    config.ensure_dirs()
    if not a.cmd:
        menu()
    else:
        a.fn(a)
