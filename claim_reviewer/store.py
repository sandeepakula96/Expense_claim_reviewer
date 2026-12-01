"""The local file store. Plain JSON files, no model involved - fully testable offline.

    inbox/CLM-4001.json          the claim as the user entered it (never modified by the agent)
    outbox/CLM-4001.json         the agent's decision (seven policy fields + metadata)
    outbox/CLM-4001.reply.md     the draft message to the employee
    state/CLM-4001.json          facts computed by code during the review (amount calculations)
    sessions.json                claim id -> SDK session id, so follow-ups survive a restart
"""
from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from . import config

# Claim ids become file names, so only this exact shape is accepted anywhere.
# That is what stops an id like "../../secrets" escaping the workspace.
CLAIM_ID_RE = re.compile(r"^CLM-\d{4,6}$")
FIRST_USER_CLAIM = 4001          # samples use CLM-3001..3010
CATEGORIES = ["meals", "travel", "equipment", "software", "entertainment", "other"]
MAX_DESCRIPTION = 2000


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def valid_claim_id(claim_id: Any) -> bool:
    return bool(CLAIM_ID_RE.match(str(claim_id or "")))


def _atomic_write(path: Path, text: str) -> None:
    """Write via a temp file then rename, so a reader never sees half a file."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


# =========================================================================== intake

class ClaimValidationError(ValueError):
    """Raised with a list of human-readable problems when a claim cannot be accepted."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def normalise_claim(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate user input and return a clean claim dict (without id). Raises ClaimValidationError.

    Intake only checks that the claim is well formed. Whether it is *reimbursable*
    is the reviewer's job - e.g. an unknown employee or an unsupported currency is
    accepted here and handled by the review.
    """
    problems: list[str] = []

    def text(key: str, required: bool = True, limit: int = 200) -> str:
        value = str(raw.get(key) or "").strip()
        if required and not value:
            problems.append(f"'{key}' is required")
        if len(value) > limit:
            problems.append(f"'{key}' is longer than {limit} characters")
        return value

    employee = " ".join(text("employee").split())
    vendor = text("vendor")
    category = text("category").lower()
    description = text("description", limit=MAX_DESCRIPTION)
    currency = text("currency").upper()
    if currency and not re.fullmatch(r"[A-Z]{3}", currency):
        problems.append("'currency' must be a 3-letter code such as USD, EUR, GBP, INR")
    if category and category not in CATEGORIES:
        problems.append(f"'category' must be one of {CATEGORIES}")

    expense_date = text("expense_date")
    try:
        d = date.fromisoformat(expense_date) if expense_date else None
    except ValueError:
        d = None
        problems.append("'expense_date' must be a date like 2026-02-26")

    submitted_at = str(raw.get("submitted_at") or "").strip() or now_iso()
    try:
        s = datetime.fromisoformat(submitted_at.replace("Z", "+00:00"))
    except ValueError:
        s = None
        problems.append("'submitted_at' must be an ISO timestamp like 2026-03-02T09:10:00Z")
    if d and s and d > s.date():
        problems.append("'expense_date' is after the submission date")

    amount: float | None = None
    try:
        dec = Decimal(str(raw.get("amount")).strip())
        if not dec.is_finite() or dec <= 0:
            problems.append("'amount' must be a positive number")
        elif dec != dec.quantize(Decimal("0.01")):
            problems.append("'amount' may have at most two decimals")
        elif dec > Decimal("1000000"):
            problems.append("'amount' is unrealistically large")
        else:
            amount = float(dec)
    except (InvalidOperation, TypeError, ValueError):
        problems.append("'amount' must be a number")

    receipt = raw.get("receipt")
    if isinstance(receipt, bool):
        receipt = "attached" if receipt else "missing"
    receipt = str(receipt or "").strip().lower()
    if receipt in ("yes", "y", "true", "attached"):
        receipt = "attached"
    elif receipt in ("no", "n", "false", "missing", "none"):
        receipt = "missing"
    else:
        problems.append("'receipt' must be attached or missing")

    pre = str(raw.get("pre_approval") or "").strip().upper() or None
    if pre and not re.fullmatch(r"[A-Z0-9-]{1,20}", pre):
        problems.append("'pre_approval' looks malformed (expected something like PA-5001)")

    if problems:
        raise ClaimValidationError(problems)
    return {
        "employee": employee, "submitted_at": submitted_at, "expense_date": expense_date,
        "category": category, "vendor": vendor, "amount": amount, "currency": currency,
        "receipt": receipt, "pre_approval": pre, "description": description,
    }


def _claim_path(claim_id: str) -> Path:
    return config.INBOX / f"{claim_id}.json"


def next_claim_id() -> str:
    config.ensure_dirs()
    nums = [FIRST_USER_CLAIM - 1]
    for p in config.INBOX.glob("CLM-*.json"):
        m = re.match(r"CLM-(\d+)\.json$", p.name)
        if m and int(m.group(1)) >= FIRST_USER_CLAIM:
            nums.append(int(m.group(1)))
    return f"CLM-{max(nums) + 1}"


def save_claim(raw: dict[str, Any], claim_id: str | None = None) -> dict[str, Any]:
    """Validate and save a claim as inbox/<id>.json. Returns the saved claim (with id).

    The file is created with O_EXCL, so two submissions can never get the same id:
    if the id was taken in the meantime we simply move on to the next one.
    """
    config.ensure_dirs()
    claim = normalise_claim(raw)
    if claim_id is not None and not valid_claim_id(claim_id):
        raise ClaimValidationError([f"{claim_id!r} is not a valid claim id (CLM-1234)"])
    for _ in range(100):
        cid = claim_id or next_claim_id()
        record = {"id": cid, **claim}
        try:
            fd = os.open(_claim_path(cid), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if claim_id:
                raise ClaimValidationError([f"claim {cid} already exists"])
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(record, indent=2))
        return record
    raise RuntimeError("could not allocate a claim id")


def load_claim(claim_id: str) -> dict[str, Any] | None:
    if not valid_claim_id(claim_id):
        return None
    return _read_json(_claim_path(claim_id))


def list_claims() -> list[dict[str, Any]]:
    """Every claim in the inbox with its review status, ordered by id."""
    config.ensure_dirs()
    rows = []
    for p in sorted(config.INBOX.glob("CLM-*.json")):
        c = _read_json(p)
        if not c:
            continue
        d = load_decision(c["id"])
        rows.append({**c, "status": "reviewed" if d else "pending",
                     "decision": (d or {}).get("decision")})
    return rows


# =========================================================================== decisions

def load_decision(claim_id: str) -> dict[str, Any] | None:
    if not valid_claim_id(claim_id):
        return None
    return _read_json(config.OUTBOX / f"{claim_id}.json")


def write_decision(decision: dict[str, Any]) -> Path:
    """Save the decision JSON and the draft reply. A revision keeps the earlier versions."""
    config.ensure_dirs()
    cid = decision["claim_id"]
    previous = load_decision(cid)
    record = dict(decision)
    record["version"] = (previous or {}).get("version", 0) + 1
    record["saved_at"] = now_iso()
    # The assistant only recommends: every new version waits for a person again.
    record["review_status"] = "awaiting_finance_reviewer"
    history = list((previous or {}).get("history", []))
    if previous:
        history.append({k: v for k, v in previous.items() if k != "history"})
    record["history"] = history
    path = config.OUTBOX / f"{cid}.json"
    _atomic_write(path, json.dumps(record, indent=2))
    _atomic_write(config.OUTBOX / f"{cid}.reply.md", render_reply(record))
    return path


def render_reply(d: dict[str, Any]) -> str:
    status = ("APPROVED FOR SENDING by " + d["reply_approved_by"]) if d.get("reply_approved_by") \
        else "DRAFT - not sent. A finance reviewer must approve it before it goes to the employee."
    return (f"<!-- {d['claim_id']} | decision: {d['decision']} | "
            f"approved_amount_usd: {d['approved_amount_usd']:.2f} | version {d.get('version')} -->\n"
            f"<!-- {status} -->\n\n{d['reply_to_employee']}\n")


def approve_reply(claim_id: str, reviewer: str) -> dict[str, Any]:
    """Human-in-the-loop gate: a named person releases the reply. The agent cannot call this."""
    d = load_decision(claim_id)
    if not d:
        raise KeyError(f"no decision for {claim_id}")
    d["reply_approved_by"] = reviewer
    d["reply_approved_at"] = now_iso()
    d["review_status"] = "reply_approved"
    _atomic_write(config.OUTBOX / f"{claim_id}.json", json.dumps(d, indent=2))
    _atomic_write(config.OUTBOX / f"{claim_id}.reply.md", render_reply(d))
    return d


# =========================================================================== review state

def load_state(claim_id: str) -> dict[str, Any]:
    return _read_json(config.STATE / f"{claim_id}.json", {}) or {}


def update_state(claim_id: str, **fields: Any) -> dict[str, Any]:
    config.ensure_dirs()
    st = load_state(claim_id)
    st.update(fields)
    _atomic_write(config.STATE / f"{claim_id}.json", json.dumps(st, indent=2))
    return st


# =========================================================================== sessions

def remember_session(claim_id: str, session_id: str) -> None:
    config.ensure_dirs()
    sessions = _read_json(config.SESSIONS_FILE, {}) or {}
    sessions[claim_id] = session_id
    _atomic_write(config.SESSIONS_FILE, json.dumps(sessions, indent=2))


def session_for(claim_id: str) -> str | None:
    return (_read_json(config.SESSIONS_FILE, {}) or {}).get(claim_id)
