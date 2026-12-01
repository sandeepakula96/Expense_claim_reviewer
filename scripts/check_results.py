"""Self-check: re-verify every saved decision against the policy, using code only.

    python scripts/check_results.py            # checks workspace/outbox
    python scripts/check_results.py results    # checks an exported results/ folder

This is NOT a comparison with an answer key. It checks what the policy lets code check:
all seven fields present and well-typed, the order of checks (duplicate / late /
split), approve amounts equal to the code calculation and never above the claim,
the monthly cap, and the reply rules and hard stops. Exit code 1 if anything fails.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from claim_reviewer import config, guards, store  # noqa: E402
from claim_reviewer import policy_engine as pe  # noqa: E402

SEVEN = ["claim_id", "decision", "approved_amount_usd", "policy_refs", "flags", "reply_to_employee", "escalate_to"]


def main() -> int:
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else config.OUTBOX
    files = sorted(p for p in folder.glob("CLM-*.json"))
    if not files:
        print(f"No decisions in {folder}")
        return 1
    failures = 0
    print(f"{'claim':<10} {'decision':<11} {'amount':>8}  result")
    for p in files:
        d = json.loads(p.read_text(encoding="utf-8"))
        claim = store.load_claim(d.get("claim_id", "")) or next(
            (c for c in json.loads(config.SAMPLE_CLAIMS.read_text(encoding="utf-8")) if c["id"] == d.get("claim_id")), None)
        problems = [f"missing field {k}" for k in SEVEN if k not in d]
        if claim is None:
            problems.append("claim not found")
        else:
            full = store.load_decision(claim["id"]) or {}
            calc = full.get("calculation") or store.load_state(claim["id"]).get("last_calculation")
            problems += pe.check_decision(claim, {**d, "escalation_reason": d.get("escalation_reason")
                                                  or full.get("escalation_reason")}, calc)
            problems += [f"reply: {v}" for v in guards.reply_violations(claim, d.get("reply_to_employee", ""))]
        status = "OK" if not problems else "FAIL: " + "; ".join(problems)
        failures += bool(problems)
        print(f"{d.get('claim_id', p.stem):<10} {d.get('decision', '?'):<11} {d.get('approved_amount_usd', 0):>8.2f}  {status}")
    print(f"\n{len(files) - failures}/{len(files)} decisions pass every code-checkable policy rule.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
