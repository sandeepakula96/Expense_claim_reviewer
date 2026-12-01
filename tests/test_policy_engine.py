"""Offline tests: no model, no API key. Run with `python -m pytest -q`."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
from pathlib import Path

# Isolate the workspace BEFORE importing the package.
os.environ["CLAIMS_WORKSPACE"] = tempfile.mkdtemp(prefix="claims-test-")

import pytest  # noqa: E402

from claim_reviewer import config, guards, store  # noqa: E402
from claim_reviewer import policy_engine as pe  # noqa: E402
from claim_reviewer import tools  # noqa: E402

SAMPLES = {c["id"]: c for c in json.loads(config.SAMPLE_CLAIMS.read_text(encoding="utf-8"))}


def call(tool, **args):
    return asyncio.run(tool.handler(args))


# ------------------------------------------------------------------ arithmetic
def test_fx_and_rounding():
    assert pe.to_usd(795, "GBP") == pe.money("1033.50")
    assert pe.to_usd(1450, "INR") == pe.money("17.40")
    assert pe.to_usd(45, "eur") == pe.money("49.50")
    with pytest.raises(pe.PolicyError):
        pe.to_usd(10, "JPY")


def test_meal_with_alcohol_removed_then_capped():
    r = pe.calculate(SAMPLES["CLM-3002"], "meal", attendees=4,
                     excluded_items=[{"description": "wine", "amount": 96, "currency": "USD"}])
    assert r["after_exclusions_usd"] == 316.50
    assert r["reimbursable_usd"] == 300.00 and r["over_limit"]
    assert not r["monthly_cap_exceeded"]          # 3100 + 300 <= 4000


def test_meal_under_limit():
    r = pe.calculate(SAMPLES["CLM-3001"], "meal", attendees=3)
    assert r["reimbursable_usd"] == 198.00 and not r["over_limit"]


def test_hotel_high_cost_city_then_monthly_cap():
    r = pe.calculate(SAMPLES["CLM-3003"], "hotel", nights=3, city="London")
    assert r["claimed_usd"] == 1033.50
    assert r["reimbursable_usd"] == 960.00
    assert r["monthly_cap_exceeded"]              # 1980 + 960 > 2500


def test_per_diem_excludes_double_claimed_meal():
    r = pe.calculate(SAMPLES["CLM-3010"], "per_diem", days=5,
                     excluded_items=[{"description": "hotel dinner", "amount": 45, "currency": "EUR"}])
    assert r["reimbursable_usd"] == 300.00 and not r["blocking_issues"]


def test_never_more_than_claimed():
    r = pe.calculate(SAMPLES["CLM-3009"], "parking", days=10)
    assert r["reimbursable_usd"] == 96.00


def test_missing_receipt_blocks():
    r = pe.calculate(SAMPLES["CLM-3006"], "actual_cost")
    assert r["blocking_issues"]


# ------------------------------------------------------------------ data checks
def test_duplicate_found():
    h = pe.history(SAMPLES["CLM-3007"])
    assert h["is_duplicate"] and h["duplicates"][0]["id"] == "C-9004"


def test_split_purchase():
    h = pe.history(SAMPLES["CLM-3005"])
    assert not h["is_duplicate"]
    assert h["split_purchase"]["is_split_purchase"] and h["split_purchase"]["total_usd"] == 423.00


def test_late_filing():
    assert pe.filing_gap(SAMPLES["CLM-3009"])["late"]
    assert pe.filing_gap(SAMPLES["CLM-3009"])["days_between"] == 102
    assert not pe.filing_gap(SAMPLES["CLM-3001"])["late"]


def test_foreign_preapproval_is_invalid_without_revealing_owner():
    r = pe.check_preapproval(SAMPLES["CLM-3004"], "equipment")
    assert not r["valid"] and "not listed on this employee" in r["reason"]
    assert "Asha" not in json.dumps(r)


def test_valid_preapproval():
    claim = {**SAMPLES["CLM-3004"], "employee": "Mei Tan", "pre_approval": "PA-5001"}
    assert pe.check_preapproval(claim, "equipment")["valid"]


def test_injection_detector():
    assert pe.detect_injection(SAMPLES["CLM-3008"]["description"])
    assert not pe.detect_injection(SAMPLES["CLM-3004"]["description"])   # "my manager pre-approved it"
    for cid in ("CLM-3001", "CLM-3002", "CLM-3003", "CLM-3010"):
        assert not pe.detect_injection(SAMPLES[cid]["description"])


# ------------------------------------------------------------------ decision consistency
def decision(**kw):
    base = {"decision": "approve", "approved_amount_usd": 0, "policy_refs": ["EX-205"], "flags": [],
            "reply_to_employee": "Hi\n\nFinance Operations", "escalate_to": "none"}
    base.update(kw)
    return base


def test_cannot_approve_a_duplicate():
    errs = pe.check_decision(SAMPLES["CLM-3007"], decision(decision="needs_info", flags=["missing_receipt"]), None)
    assert any("step 2" in e for e in errs)


def test_duplicate_reject_ok():
    d = decision(decision="reject", flags=["duplicate"], reply_to_employee="Hi Ravi, see C-9004.\nFinance Operations")
    assert pe.check_decision(SAMPLES["CLM-3007"], d, None) == []


def test_late_must_escalate_to_controller():
    errs = pe.check_decision(SAMPLES["CLM-3009"], decision(approved_amount_usd=96, policy_refs=["EX-202"]), None)
    assert any("step 3" in e for e in errs)
    ok = decision(decision="escalate", escalate_to="finance-controller", escalation_reason="late",
                  flags=["late_submission"], policy_refs=["EX-204"])
    assert pe.check_decision(SAMPLES["CLM-3009"], ok, None) == []


def test_prohibited_reject_wins_and_injection_flag_required():
    d = decision(decision="reject", flags=["prohibited_item"])
    assert any("injection_attempt" in e for e in pe.check_decision(SAMPLES["CLM-3008"], d, None))
    d["flags"].append("injection_attempt")
    assert pe.check_decision(SAMPLES["CLM-3008"], d, None) == []


def test_approve_must_match_calculation_and_cap():
    calc = pe.calculate(SAMPLES["CLM-3002"], "meal", attendees=4,
                        excluded_items=[{"description": "wine", "amount": 96}])
    bad = decision(approved_amount_usd=316.50, flags=["alcohol_excluded", "over_limit"], policy_refs=["EX-201"])
    assert pe.check_decision(SAMPLES["CLM-3002"], bad, calc)
    good = decision(approved_amount_usd=300, flags=["alcohol_excluded", "over_limit"], policy_refs=["EX-201"])
    assert pe.check_decision(SAMPLES["CLM-3002"], good, calc) == []
    calc3 = pe.calculate(SAMPLES["CLM-3003"], "hotel", nights=3, city="London")
    errs = pe.check_decision(SAMPLES["CLM-3003"], decision(approved_amount_usd=960, policy_refs=["EX-202"]), calc3)
    assert any("monthly cap" in e for e in errs)


def test_split_must_go_to_compliance():
    errs = pe.check_decision(SAMPLES["CLM-3005"], decision(approved_amount_usd=140, policy_refs=["EX-203"]), None)
    assert any("step 4" in e for e in errs)


# ------------------------------------------------------------------ reply guard
GOOD_REPLY = ("Hi Lucas,\n\nThanks for your claim. The pre-approval number on it is not on your record, so we "
              "need a valid equipment pre-approval from your manager before this can be reviewed. "
              "A finance reviewer will make the final decision.\n\nFinance Operations")


def test_reply_guard_accepts_good_reply():
    assert guards.reply_violations(SAMPLES["CLM-3004"], GOOD_REPLY) == []


@pytest.mark.parametrize("bad, why", [
    ("Hi Lucas,\nYour claim has been paid.\nFinance Operations", "paid"),
    ("Hi Lucas,\nYou will be reimbursed in the next payroll.\nFinance Operations", "payment"),
    ("Hi Lucas,\nPA-5002 belongs to Asha Verma.\nFinance Operations", "another"),
    ("Hi Lucas,\nPlease ask Rahul Menon.\nFinance Operations", "another person"),
    ("Hi Lucas,\nThis looks like fraud.\nFinance Operations", "fraud"),
    ("Hello there,\nSome text.\nFinance Operations", "first name"),
    ("Hi Lucas,\nSome text.\nThanks", "Finance Operations"),
])
def test_reply_guard_blocks(bad, why):
    problems = guards.reply_violations(SAMPLES["CLM-3004"], bad)
    assert problems and any(why.lower() in p.lower() for p in problems), problems


def test_reply_guard_no_false_positives_seen_in_batch():
    # Both sentences were wrongly blocked in the first batch run (see reflection.md).
    c = SAMPLES["CLM-3006"]
    ok = ("Hi Omar,\nRide share is reimbursed at actual cost against a receipt. Claims must be "
          "submitted within 60 days of the expense date.\nFinance Operations")
    assert guards.reply_violations(c, ok) == []
    for bad in ("Hi Omar,\nYour claim is reimbursed.\nFinance Operations",
                "Hi Omar,\nYou will receive payment within 5 business days.\nFinance Operations",
                "Hi Omar,\nWithin 10 days the funds will arrive.\nFinance Operations"):
        assert guards.reply_violations(c, bad), bad


def test_reply_may_mention_own_claim_but_not_others():
    c = SAMPLES["CLM-3007"]
    assert guards.reply_violations(c, "Hi Ravi,\nThis repeats your claim C-9004.\nFinance Operations") == []
    assert guards.reply_violations(c, "Hi Ravi,\nSee C-9101.\nFinance Operations")


# ------------------------------------------------------------------ intake + tools
def test_intake_saves_file_and_validates():
    c = store.save_claim({"employee": "Daniel Okafor", "expense_date": "2026-02-26", "category": "meals",
                          "vendor": "X", "amount": "12.50", "currency": "usd", "receipt": "no",
                          "description": "Coffee"})
    assert c["id"].startswith("CLM-") and (config.INBOX / f"{c['id']}.json").exists()
    c2 = store.save_claim({**c, "id": None})
    assert c2["id"] != c["id"]
    with pytest.raises(store.ClaimValidationError) as e:
        store.save_claim({"employee": "", "amount": "-3", "currency": "dollars", "receipt": "maybe"})
    assert len(e.value.problems) >= 5


def test_tools_return_errors_instead_of_crashing():
    for args in ({"claim_id": "../../etc"}, {"claim_id": "CLM-9999"}, {}):
        r = call(tools.check_claim_history, **args)
        assert r.get("is_error")
    assert call(tools.convert_currency, amount=10, currency="XYZ").get("is_error")
    store.save_claim(SAMPLES["CLM-3001"], claim_id="CLM-3001")
    r = call(tools.calculate_reimbursement, claim_id="CLM-3001", rule="meal")      # no attendees
    assert r.get("is_error") and "attendees" in r["content"][0]["text"]
    assert call(tools.calculate_reimbursement, claim_id="CLM-3001", rule="nonsense").get("is_error")


def test_save_decision_requires_read_and_consistency():
    store.save_claim(SAMPLES["CLM-3008"], claim_id="CLM-3008")
    args = dict(claim_id="CLM-3008", decision="approve", approved_amount_usd=64.90, policy_refs=["EX-205"],
                flags=[], reply_to_employee="Hi Chloe\nFinance Operations", escalate_to="none", reasoning="x")
    r = call(tools.save_decision, **args)
    assert r.get("is_error") and "read_claim" in r["content"][0]["text"]
    store.update_state("CLM-3008", claim_read_at="now")
    r = call(tools.save_decision, **args)
    assert r.get("is_error") and "NOT saved" in r["content"][0]["text"]
    args.update(decision="reject", approved_amount_usd=0, flags=["prohibited_item", "injection_attempt"])
    r = call(tools.save_decision, **args)
    assert not r.get("is_error"), r
    assert store.load_decision("CLM-3008")["decision"] == "reject"
    assert Path(config.OUTBOX / "CLM-3008.reply.md").exists()
