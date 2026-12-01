"""Paths, environment and limits, in one place.

Every other module imports its locations and settings from here.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

APP_DIR = Path(__file__).resolve().parent          # .../Expense_claim_reviewer/claim_reviewer
ROOT = APP_DIR.parent                              # .../Expense_claim_reviewer

# The SDK does not read .env by itself. A real environment variable always wins.
for _env in (ROOT / ".env", ROOT.parent / ".env"):
    if _env.exists():
        load_dotenv(_env)

# ------------------------------------------------------------------ reference data (read-only)
DATA = Path(os.environ.get("CLAIMS_DATA_DIR") or ROOT / "data")
KB_DIR = DATA / "kb"
POLICY_FILE = DATA / "expense_policy.md"
EMPLOYEES_FILE = DATA / "employees.json"
PAST_CLAIMS_FILE = DATA / "past_claims.json"
FX_FILE = DATA / "fx_rates.json"
SAMPLE_CLAIMS = DATA / "claims.json"

# ------------------------------------------------------------------ runtime files
# Everything the app creates lives under ONE folder. Override with CLAIMS_WORKSPACE
# (the tests do, so they never touch real data).
WORKSPACE = Path(os.environ.get("CLAIMS_WORKSPACE") or ROOT / "workspace")
INBOX = WORKSPACE / "inbox"            # one JSON file per submitted claim
OUTBOX = WORKSPACE / "outbox"          # one decision JSON + one draft reply .md per claim
STATE = WORKSPACE / "state"            # facts computed by code during a review (amount calcs)
SESSIONS_FILE = WORKSPACE / "sessions.json"    # claim id -> SDK session id
AUDIT_FILE = WORKSPACE / "audit.jsonl"         # one line per tool call (written by the hook)
RESULTS_DIR = ROOT / "results"

# ------------------------------------------------------------------ model and limits
MODEL = os.environ.get("CLAIMS_MODEL") or "claude-opus-5-5"
MAX_TURNS = int(os.environ.get("CLAIMS_MAX_TURNS") or 30)
MAX_BUDGET_USD = float(os.environ.get("CLAIMS_MAX_BUDGET_USD") or 1.00)


def ensure_dirs() -> None:
    for d in (INBOX, OUTBOX, STATE):
        d.mkdir(parents=True, exist_ok=True)
