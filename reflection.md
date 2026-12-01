# Reflection

## Which results am I least sure of, and why?

**CLM-3010 (approve $300.00).** The employee claims the per diem for "5 days, 15 to 19 February".
EX-202 pays $60 per *full day away overnight*. Five calendar days means four nights, and arguably
the first and last days are travel days, so $240 or $180 are defensible readings. I accepted the
employee's five days because the policy doesn't define "full day". This is a judgement the model
made, not code. I'm also unsure whether the flag should be `double_claim` alone, which is what I
recorded, or `double_claim` plus `over_limit`.

**CLM-3003 (escalate to manager).** The decision itself is solid: $960 after the London cap takes
Asha from $1,980 to $2,940, over her $2,500 cap. I'm less sure of the flags. I recorded
`over_limit` as well as `monthly_cap_exceeded`, because the hotel limit was applied before the cap
check. A grader might expect only the flag for the check that settled the claim.

**`policy_refs` in general.** The agent often cites EX-200 (the framework) alongside the article
that decided the claim. I count that as "used", but a strict grader may not.

## One thing I enforce in code that I first tried to enforce in the prompt

The reply rules. The prompt says never imply the claim was paid, never give a payment date, never
name another person. On its own, that is a request the model can forget, or be talked out of by
a claim. So a PreToolUse hook now runs `guards.reply_violations` on every `save_decision` and
denies the call with reasons.

What happened: in the first batch the hook fired twice, and both times wrongly. "Ride share **is
reimbursed** at actual cost" (stating the policy) was read as "this claim was paid", and "submitted
**within 60 days**" (the filing deadline) as a payment date. The agent reworded each reply and
saved, so no wrong output resulted, but it cost an extra turn each time. I narrowed both patterns
to fire only near "your claim" or a payment word, and turned the two sentences into regression
tests. Lesson: a code guard is only as good as its patterns. A false positive is cheap, but it
still has to be watched, because a guard that blocks too much teaches people to ignore it.

The same principle runs through `save_decision`. The model cannot approve an amount different
from `calculate_reimbursement`, approve a duplicate, or skip the late-filing escalation, whatever
the prompt or the claim says.

## What would I change before letting this tell employees about their claims directly?

1. **Verify the receipt itself.** The agent trusts the `receipt` field and never sees the
   document. In the CLM-3006 demo, it approved $42 once a clerk marked the receipt attached. It
   rightly told the reviewer to check the receipt, but an employee-facing system must check
   vendor, date and amount against the receipt automatically.
2. **Catch duplicates inside the inbox.** The policy only says `past_claims.json`, so a claim
   submitted twice through this app is not caught as a duplicate until the first is processed.
3. **Replace the regex reply guard with a stronger check**, such as a second model or classifier
   plus the regexes. Also add a check that any amount in the reply equals the saved decision.
4. **Settle the per-diem day count with Finance**, then encode it in code like the other limits.
5. **Authenticate who submits.** Today any name can be typed in, and unknown names only get
   needs_info.
6. **Run an evaluation set and measure it.** Many more claims, including adversarial ones, run on
   every prompt or model change, with a human spot-checking a sample of sent replies.
7. **Protect the audit log.** It contains employee-written text and should have access control and
   a retention limit.
