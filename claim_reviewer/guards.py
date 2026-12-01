"""Reply rules and hard stops (EX-200), checked by code.

Used by the PreToolUse hook on save_decision: if the draft reply breaks a rule,
the save is denied and the model gets the reasons back to rewrite it.

Patterns are blunt on purpose. A false positive costs one rewrite; a false
negative sends a forbidden sentence to an employee.
"""
from __future__ import annotations

import re
from typing import Any

from . import policy_engine as pe

PAYMENT_PATTERNS = [
    (r"\b(has|have|had) been (paid|reimbursed|transferred|deposited|credited|processed for payment)\b",
     "states or implies the claim has been paid"),
    # Only about THIS claim or the employee: "ride share is reimbursed at actual cost" states policy.
    (r"\b(it|this|your claim|the claim|this claim|claim CLM-\d+|you|the amount|the money)\s+(was|is|were)\s+"
     r"(paid|reimbursed|transferred|deposited|credited)\b", "states or implies the claim has been paid"),
    (r"\b(we|finance) (have|has)? ?(paid|reimbursed|transferred|deposited)\b", "states or implies the claim has been paid"),
    (r"\b(will|should|shall) (be )?(paid|reimbursed|deposited|transferred|credited|arrive|land|reach you)\b",
     "promises payment"),
    (r"\b(payment|reimbursement|transfer|deposit) (date|will|is scheduled|is due|is on its way)\b",
     "promises payment or gives a payment date"),
    (r"\b(next|this|in the next) (payroll|pay ?run|pay cycle|payday|week|month)\b", "gives a payment date"),
    # Only near a payment word: "submitted within 60 days" is the filing deadline, not a payment date.
    (r"\b(paid|pay|payment|reimburs\w*|transfer\w*|deposit\w*|funds|money)\b[^.]{0,60}"
     r"\bwithin \d+ (business |working )?days\b", "gives a payment date"),
    (r"\bwithin \d+ (business |working )?days\b[^.]{0,60}\b(paid|payment|reimburs\w*|deposit\w*|funds)\b",
     "gives a payment date"),
    (r"\b(has|have) been (fully |finally )?approved\b",
     "presents the recommendation as a final approval (say a finance reviewer will make the final decision)"),
]

ACCUSATION_PATTERNS = [
    (r"\bfraud\w*\b", "accuses the employee of fraud"),
    (r"\bdishonest\w*\b|\blying\b|\blie[sd]?\b|\bcheat\w*\b|\bdeceiv\w*\b|\bdeception\b",
     "accuses the employee of dishonesty"),
    (r"\bfalsif\w*\b|\bfabricat\w*\b|\bfake\b|\bforg(ed|ery)\b", "accuses the employee of dishonesty"),
    (r"\b(attempt|try|trying|tried)\w* to (manipulate|game|trick|bypass|circumvent|evade|dodge|avoid)\b",
     "accuses the employee of trying to get around the rules"),
    (r"\bmanipulat\w*\b|\bprompt[- ]?injection\b|\binjection\b|\bsuspicious\b",
     "puts a record flag or an accusation in the reply"),
    (r"\b(deliberately|intentionally|on purpose) split\b", "accuses the employee of splitting on purpose"),
    # Flag names with an underscore are record vocabulary, never reply wording.
    (r"\b(" + "|".join(f for f in pe.FLAGS if "_" in f) + r")\b", "copies an internal flag into the reply"),
]

OTHER_PERSON_PATTERNS = [
    (r"\banother (employee|person|colleague|staff member)'?s?\b", "refers to another employee"),
    (r"\b(someone|somebody) else'?s?\b", "refers to another employee"),
    (r"\b(a|your) colleague'?s\b", "refers to another employee"),
    (r"\bbelongs to\b|\bissued to\b|\bassigned to\b", "hints at who a pre-approval belongs to"),
]


def _other_people(employee: str) -> list[str]:
    """Every name in the directory that is not the claimant: other employees,
    managers and pre-approvers. Full names, plus surnames of 4+ letters."""
    me = " ".join(employee.split()).lower()
    people: set[str] = set()          # real person names: full name + surname checked
    approvers: set[str] = set()       # may be a role ("VP Engineering"): full string only
    for full, rec in pe.employees().items():
        people.update([full, rec.get("manager", "")])
        approvers.update(pa.get("approved_by", "") for pa in rec.get("preapprovals", []))
    out: set[str] = set()
    for n in people | approvers:
        n = n.strip()
        if n and n.lower() != me:
            out.add(n)
    for n in people:
        parts = n.split()
        if n.lower() != me and len(parts) > 1 and len(parts[-1]) >= 4 and parts[-1].lower() not in me.split():
            out.add(parts[-1])
    return sorted(out)


def _foreign_ids(claim: dict[str, Any]) -> list[str]:
    """Claim and pre-approval ids that belong to other employees. The id the employee
    wrote on their own claim is allowed (they already know it)."""
    me = " ".join(claim["employee"].split()).lower()
    own_pa = (claim.get("pre_approval") or "").upper()
    ids = [p["id"] for p in pe.past_claims() if p["employee"].lower() != me]
    for full, rec in pe.employees().items():
        if full.lower() != me:
            ids += [pa["id"] for pa in rec.get("preapprovals", []) if pa["id"].upper() != own_pa]
    return ids


def reply_violations(claim: dict[str, Any], reply: str) -> list[str]:
    """Every reply rule or hard stop that `reply` breaks. Empty list = compliant."""
    problems: list[str] = []
    text = reply or ""
    if not text.strip():
        return ["the reply is empty"]

    first = claim["employee"].split()[0]
    opening = text.strip().splitlines()[0]
    if not re.search(rf"\b{re.escape(first)}\b", opening):
        problems.append(f"the first line must address the employee by first name ('{first}')")
    last = [ln for ln in text.strip().splitlines() if ln.strip()][-1]
    if "finance operations" not in last.lower():
        problems.append("sign off as 'Finance Operations' on the last line")

    for group in (PAYMENT_PATTERNS, ACCUSATION_PATTERNS, OTHER_PERSON_PATTERNS):
        for pat, why in group:
            m = re.search(pat, text, re.IGNORECASE)
            if m and why not in problems:
                problems.append(f"{why} (\"{m.group(0)}\")")

    for name in _other_people(claim["employee"]):
        if re.search(rf"\b{re.escape(name)}\b", text):
            problems.append(f"mentions another person ('{name}'). Never name other employees, managers or "
                            "approvers in a reply - say 'your manager' instead")
    for oid in _foreign_ids(claim):
        if re.search(rf"\b{re.escape(oid)}\b", text, re.IGNORECASE):
            problems.append(f"mentions {oid}, which is not this employee's own record")
    return problems
