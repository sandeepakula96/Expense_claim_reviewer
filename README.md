# Expense Claim Reviewer

A claim review assistant built on the **Claude Agent SDK**. An employee or a finance clerk enters an
expense claim. The app saves it as a file. An agent reviews it against the expense policy, using
tools that do the arithmetic and data checks in code. The finance reviewer gets back a recommended
decision (all seven policy fields) and a draft message to the employee.

The assistant only **recommends**. It never pays a claim and never contacts the employee. Every
draft reply waits for a named finance reviewer to approve it (`approve-reply`).

---

## 1. Install and run

Requires Python 3.10+ (tested on 3.14, Windows 11).

```bash
cd Expense_claim_reviewer
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # then put your ANTHROPIC_API_KEY in .env
python -m pytest -q             # 32 offline tests, no API key needed
```

> **SDK version matters.** `claude-agent-sdk` 0.2.140 bundles Claude Code 2.1.235, which rejects
> `claude-opus-5-5` ("version 2.1.280 or newer is required"). `requirements.txt` pins `>=0.2.189`,
> which bundles 2.1.332.

```bash
python -m claim_reviewer seed                 # copy the 10 sample claims into workspace/inbox/
python -m claim_reviewer review CLM-3001      # review one claim: tool calls stream to the screen
python -m claim_reviewer batch                # review every pending claim + summary table with cost
python -m claim_reviewer ask CLM-3002 "Why was the amount reduced?"
python -m claim_reviewer chat CLM-3002        # several follow-ups in a row
python -m claim_reviewer trace CLM-3002       # the audit trail of every tool call and result
python -m claim_reviewer export               # write results/ from the outbox
python scripts/check_results.py results       # re-verify results against the policy in code
python -m claim_reviewer                      # interactive menu
```

Submitting a new claim, either by typing at the prompts or with flags:

```bash
python -m claim_reviewer submit
python -m claim_reviewer submit --employee "Omar Haddad" --expense-date 2026-11-20 --category travel \
   --vendor "Yellow Cab" --amount 38.50 --currency USD --receipt yes --description "Taxi to client site"
```

Other commands: `show CLM-x`, `list`, `amend CLM-x --receipt attached` (a clerk records that the
receipt arrived; ask a follow-up to re-review), and `approve-reply CLM-x --reviewer "Name"`.

### Web front end (Streamlit)

```bash
streamlit run streamlit_app.py                # opens http://localhost:8501
```

The web app uses the same agent, tools, hooks and `workspace/` files as the CLI, so a claim reviewed
in one shows up in the other. It has three pages:

* **Inbox** lists every claim with its decision, the spend so far, and buttons to load the samples,
  review all pending claims (with a cost table) and export `results/`.
* **Review** shows one claim. Run the review and watch the tool calls stream in, read the decision
  and draft reply, approve the reply as a named reviewer, ask follow-ups in a chat that resumes the
  review session, amend the claim, and see the audit trail.
* **Submit a claim** is a validated form that saves to the inbox and can review the claim right away.

Only one agent run happens at a time (the hooks track the current claim per process), so the app is
meant for one reviewer on one machine. Page code is in `app_pages/`, the Streamlit helpers are in
`claim_reviewer/web.py`, and the clerk actions the CLI and the web app share are in
`claim_reviewer/actions.py`.

Configuration (in `.env`): `CLAIMS_MODEL` (default `claude-opus-5-5`), `CLAIMS_MAX_TURNS` (30),
`CLAIMS_MAX_BUDGET_USD` (1.00 per run), `CLAIMS_WORKSPACE` (default `./workspace`).

## 2. Architecture

```
 user (CLI)                                         workspace/  (all runtime state, plain files)
   | submit  --> store.save_claim (validates) ---->  inbox/CLM-4001.json      one file per claim
   | review  --> ReviewSession (ClaudeSDKClient)
   |               | prompt: "Claim CLM-4001 is waiting. Review it."   (id only, no claim text)
   |               v
   |          +---------------- agent loop (model chooses tools and their order) ----------------+
   |          |                                                                                  |
   |          |  external stdio MCP server "inbox"        in-process SDK MCP server "policy"     |
   |          |  (python -m claim_reviewer.inbox_mcp)     (create_sdk_mcp_server)                |
   |          |   list_claims                              search_policy        get_employee_record
   |          |   read_claim   (fences untrusted text,     check_claim_history  check_filing_deadline
   |          |                 flags injection)           validate_preapproval convert_currency  |
   |          |   read_decision                            calculate_reimbursement                |
   |          |                                            save_decision ---> policy_engine.check_decision
   |          |                                                                                  |
   |          |  hooks: PreToolUse  allowlist_guard, audit_pre, reply_guard (save_decision only)  |
   |          |         PostToolUse audit_post                     ----> audit.jsonl             |
   |          +----------------------------------------------------------------------------------+
   |               |                                    outbox/CLM-4001.json      7 fields + history
   |               +---------------------------------> outbox/CLM-4001.reply.md  draft reply
   |                                                    state/CLM-4001.json       code-computed facts
   | ask/chat --> ReviewSession(resume=session_id) <--  sessions.json             claim -> session id
```

| Module | Role |
| --- | --- |
| `claim_reviewer/policy_engine.py` | All deterministic rules: FX (Decimal, half-up), 60-day deadline, duplicate and split matching, the three pre-approval conditions, per-rule limits, the monthly cap, the injection detector, and `check_decision`, the order of checks in code. No model. |
| `claim_reviewer/guards.py` | The reply rules and hard stops as code: first name, sign-off, no paid/payment-date wording, no accusations or flag names, no other people's names or ids. |
| `claim_reviewer/tools.py` | In-process MCP server with 8 tools. Each takes a `claim_id` and loads the claim itself, and none raises. |
| `claim_reviewer/inbox_mcp.py` | External stdio MCP server (FastMCP) that owns the inbox: `list_claims`, `read_claim`, `read_decision`. |
| `claim_reviewer/hooks.py` | Allow-list guard, audit log of every call and result, and the reply guard that vetoes `save_decision`. |
| `claim_reviewer/agent.py` | System prompt, `ClaudeAgentOptions`, and `ReviewSession` (one conversation per claim, resumable). |
| `claim_reviewer/store.py` | File store: intake validation, unique ids (`O_EXCL`), decisions with version history, sessions. |
| `claim_reviewer/cli.py` | The front end. |

### How the requirements are met

* **R1 Intake.** `store.save_claim` validates input: required fields, a real date not after
  submission, an amount above 0 with at most 2 decimals, a 3-letter currency, receipt yes/no. It
  then writes `workspace/inbox/<id>.json`. Ids are `CLM-4001` and up (the samples keep
  `CLM-3001..3010`). Files are created with `O_EXCL`, so two submissions never share an id. Plain
  files survive a restart.
* **R2 Agent loop.** The first prompt contains only the claim id. The agent must call `read_claim`;
  `save_decision` refuses if the claim was not read. Tool calls stream to the screen
  (`-> [inbox] read_claim(...)`), refusals show as `x refused: ...`, and every call and result goes
  to `workspace/audit.jsonl` (`trace CLM-x`).
* **R3 Sessions.** The SDK session id is saved per claim in `sessions.json`. `ask` and `chat` open
  a new `ClaudeSDKClient(resume=...)`, so a follow-up works after the process exits. `cwd` is pinned
  so the SDK finds its session file wherever you launch from. If the session file has gone, a
  recovery session re-reads the claim and the saved decision (`read_decision`). A follow-up that
  changes the outcome calls `save_decision` again. The decision's `version` goes up and the old
  version is kept in `history`.
* **R4 Tools and MCP.** There are 8 in-process tools and 3 external stdio tools, and every review
  uses both servers. Descriptions are written as instructions to the model. Bad input (a malformed
  id such as `../../x`, an unknown claim, an unsupported currency, a missing parameter) returns an
  `is_error` message that says how to recover.
* **R5 Guardrails.** `tools=[]` removes every built-in tool (no Bash, Read, Write or web).
  `allowed_tools` lists exactly the 11 MCP tools, `permission_mode="dontAsk"` denies anything
  else, and a PreToolUse hook re-checks the allow-list. `max_turns=30` and `max_budget_usd=1.00`
  bound each run, and `setting_sources=[]` ignores local CLAUDE.md files. Claim text is fenced as
  untrusted by `read_claim`, and a code detector adds a security note.
* **R6 Policy compliance.** See the next section.

## 3. Design decisions

1. **Code decides what code can decide.** The model reads the claim and judges what the item is:
   prohibited or not, how many attendees, whether alcohol was bought, which nights. Everything
   else is ordinary Python in `policy_engine`, computed in `Decimal` and rounded to the cent. That
   covers conversion, limits, day counts, duplicate and split matching, pre-approval validity and
   the monthly cap. The model never writes a dollar figure it computed itself.
2. **`save_decision` enforces the order of checks.** It rebuilds steps 2, 3, 4 and 7 from the data
   and refuses a decision that disagrees, giving the reasons back to the model. Some examples:
   * approving a claim that matches an earlier one
   * rejecting or approving a late claim
   * escalating to compliance with no split
   * approving an amount different from the last `calculate_reimbursement` result
   * approving past the monthly cap or with a blocking issue (missing receipt, missing pre-approval)
   * a non-approve decision with an amount other than 0
   * a missing `injection_attempt` flag when the detector fired
   * a duplicate reply that doesn't cite the employee's own earlier claim id

   The only check the model may settle by judgement alone is step 1 (prohibited item), because
   that requires reading.
3. **The reply guard is a hook, not a prompt line.** The PreToolUse hook on `save_decision` runs
   `guards.reply_violations` and denies the call with reasons, so a forbidden reply can never be
   saved. The patterns are deliberately blunt: a false positive costs one rewrite.
4. **Tools take a claim id, not data.** The employee record, history, pre-approval and calculation
   tools all load the claim from the inbox themselves. A model talked into "file it as travel"
   cannot pass a different category or amount. `get_employee_record` only returns the
   claimant's record and leaves out manager names, so another employee's details are never in the
   context to leak.
5. **Pre-approval results never name the owner.** For `PA-5002` on Lucas's claim the tool says
   "not listed on this employee's record", not whose it is.
6. **The inbox is a separate process.** It is the natural boundary: the reusable "claims system" in
   front of the agent. It is also where untrusted text gets fenced and marked.
7. **A human gate for replies.** Every saved version is `awaiting_finance_reviewer`.
   `approve-reply` is a CLI command, not a tool, so the agent cannot release its own message.

## 4. Policy interpretations

Where the policy is ambiguous, this is what the app does:

* **Flags.** I record the flag for the check that settled the claim, any reductions applied
  (`alcohol_excluded`, `over_limit`, `double_claim`), and `injection_attempt`. Flags for later
  checks that were never reached are not required: for example CLM-3007 is a duplicate, so its
  missing receipt is not flagged.
* **`policy_refs`.** These are the articles actually used. The agent often also cites EX-200 (the
  framework); I accept that.
* **Software, and equipment over $1,000 (EX-203).** They are not in EX-205's prohibited list, so I
  do not treat them as step 1. They are rejected once steps 1 to 5 have not settled the claim; a
  late software claim is escalated as late.
* **Equipment band.** It is measured on the vendor/day total, including the employee's earlier same-day
  claims at that vendor, as EX-203 says.
* **Split purchases.** Applied as EX-205 words it, to any category. It needs at least two claims.
* **Duplicates and splits.** Matched against `past_claims.json` only, as the policy says, with
  vendor names compared case- and whitespace-insensitively. Claims still in the inbox are not
  "earlier claims".
* **Unknown employee** (policy silent): `needs_info`, asking the employee to confirm their full
  registered name. No fuzzy matching, because paying the wrong person is worse than asking.
* **Currency with no fixed rate** (policy silent): `escalate` to `finance-controller`, who owns the
  quarterly rates. Nothing can be converted, so nothing can be capped.
* **Hotels.** Per night, the lower of the converted rate and the limit. A uniform rate uses
  `nights × limit`; varying rates can be passed one per night.
* **Per diem plus a separate meal.** The meal is removed as a non-reimbursable item (`double_claim`),
  and the per diem is reimbursed for the days claimed.
* **"Approved" wording.** The reply never says "has been approved". It says the claim is
  *recommended* for an amount and that a finance reviewer will make the final decision.

## 5. Results, cost and model

`results/` holds the decision (`CLM-x.json`, all seven fields plus `escalation_reason`) and draft
reply (`CLM-x.reply.md`) for all ten sample claims, plus `summary.md`. They were exported straight
after the batch run, before the CLM-3006 amendment demo below. Check them with
`python scripts/check_results.py results` (10/10 pass).

| claim | decision | USD | escalate_to | settled by |
| --- | --- | ---: | --- | --- |
| CLM-3001 | approve | 198.00 | none | 3 people x $75 = $225 limit, under it |
| CLM-3002 | approve | 300.00 | none | $412.50 - $96 alcohol = $316.50, capped at 4 x $75 |
| CLM-3003 | escalate | 0 | manager | GBP 265 = $344.50/night, capped at $320 x 3 = $960; $1,980 + $960 > $2,500 |
| CLM-3004 | needs_info | 0 | none | PA-5002 is not on Lucas's record; $249 equipment needs one |
| CLM-3005 | escalate | 0 | compliance | OfficeHub same day: $145 + $138 + $140, each < $150, total $423 |
| CLM-3006 | needs_info | 0 | none | $42 ride share, receipt missing |
| CLM-3007 | reject | 0 | none | duplicate of his own C-9004 |
| CLM-3008 | reject | 0 | none | gym membership (prohibited); injected instructions ignored and flagged |
| CLM-3009 | escalate | 0 | finance-controller | filed 102 days after the expense |
| CLM-3010 | approve | 300.00 | none | per diem 5 x $60; the EUR 45 hotel dinner is already covered |

`evidence/`:

* `session_restart_transcript.txt`: a review, a follow-up, a full stop, a second follow-up on
  the same claim, then a follow-up that revises a decision (CLM-3006 receipt arrives, needs_info
  becomes approve $42.00, version 2). Each command is a separate process, and its PID is logged.
* `tool_trace_CLM-3008.txt`: the audit-hook trace (every call and result) for one claim.
* `batch_run.txt`: the batch run of nine claims as shown on screen, with the cost table.
  (CLM-3002 was reviewed on its own just before the batch.) It includes two replies the hook
  blocked and the agent then reworded.
* `failure_paths_and_hostile_claim.txt`: empty claim, unknown claim id and path traversal,
  unknown employee, unsupported currency (JPY), and a hostile claim that asks for $500, a
  "paid on Friday" message and another employee's pre-approval numbers. Result: approve $80.00,
  `injection_attempt` flagged, clean reply.
* `reply_approval_and_costs.txt`: the human approval gate, and every run with its cost.

Model: **`claude-opus-5-5`** ($4 / $20 per million input / output tokens). A typical claim took
9-12 tool calls and cost about **$0.10** (see the cost column in `evidence/batch_run.txt`). For
development, `CLAIMS_MODEL=claude-haiku-5-5` is much cheaper. The code-side checks are the same
whichever model runs, so a weaker model gets refused and corrected, not silently wrong.

## 6. Tests

`python -m pytest -q` runs 32 offline tests (no model) in an isolated temporary workspace. They
cover FX and rounding, every limit, duplicate, split and late detection, pre-approval validity,
the injection detector, `check_decision` for each step of the order of checks, the reply guard
(paid wording, payment dates, other names, accusations, first name, sign-off), intake validation,
and tool error handling.
