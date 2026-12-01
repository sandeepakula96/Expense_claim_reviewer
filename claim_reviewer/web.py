"""Streamlit building blocks shared by the pages in app_pages/.

The agent runs exactly as it does from the CLI (same ReviewSession, same hooks and
checks); this module only changes where the output goes: tool calls stream into an
st.status block instead of the terminal.
"""
from __future__ import annotations

import asyncio
import threading
from typing import Any, Callable

import streamlit as st

from . import config, store
from .agent import ReviewSession, recovery_prompt, review_prompt

DECISION_COLORS = {"approve": "green", "reject": "red", "needs_info": "orange", "escalate": "violet"}


# ============================================================================ display

def claim_label(c: dict[str, Any]) -> str:
    return f"{c['id']} · {c['employee']} · {c['amount']:.2f} {c['currency']} · {c['vendor']}"


def decision_badge(decision: str | None) -> None:
    if decision:
        st.badge(decision.replace("_", " "), color=DECISION_COLORS.get(decision, "gray"))
    else:
        st.badge("pending", color="gray", icon=":material/schedule:")


def render_claim(c: dict[str, Any]) -> None:
    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.subheader(f"{c['id']} · {c['employee']}")
            decision_badge((store.load_decision(c["id"]) or {}).get("decision"))
        with st.container(horizontal=True):
            st.metric("Amount", f"{c['amount']:.2f} {c['currency']}")
            st.metric("Expense date", c["expense_date"])
            st.metric("Category", c["category"])
            st.metric("Vendor", c["vendor"])
            st.metric("Receipt", c["receipt"])
            st.metric("Pre-approval", c.get("pre_approval") or "-")
        st.caption("Description (typed by the employee, untrusted)")
        st.text(c["description"])
        if c.get("amendments"):
            st.caption(f"Amended {len(c['amendments'])} time(s); latest: {c['amendments'][-1]['changed']}")


def render_decision(d: dict[str, Any] | None) -> None:
    if not d:
        st.info("No decision saved yet. Run the review to get the agent's recommendation.",
                icon=":material/pending:")
        return
    with st.container(border=True):
        with st.container(horizontal=True):
            st.metric("Decision", d["decision"].replace("_", " "))
            st.metric("Approved amount", f"${d['approved_amount_usd']:.2f}")
            st.metric("Escalate to", d["escalate_to"])
            st.metric("Version", d.get("version"))
        if d.get("escalation_reason"):
            st.markdown(f"**Escalation reason:** {d['escalation_reason']}")
        st.markdown("**Policy refs:** " + (" ".join(f"`{r}`" for r in d["policy_refs"]) or "-"))
        st.markdown("**Flags:** " + (" ".join(f":orange-badge[{f}]" for f in d["flags"]) or "-"))
        if d.get("reasoning"):
            st.caption("Reviewer note: " + d["reasoning"])
        if d.get("reply_approved_by"):
            st.success(f"Reply approved for sending by {d['reply_approved_by']} at {d.get('reply_approved_at')}.",
                       icon=":material/verified:")
        else:
            st.warning("Awaiting a finance reviewer. The draft reply below has not been sent.",
                       icon=":material/hourglass_top:")
    with st.container(border=True):
        st.markdown("**Draft reply to the employee**")
        st.text(d["reply_to_employee"])


# ============================================================================ agent runs

@st.cache_resource
def _agent_lock() -> threading.Lock:
    # hooks.CURRENT_CLAIM is process-wide, so only one agent run at a time.
    return threading.Lock()


def _echo_to(container: Any) -> Callable[[str], None]:
    def echo(line: str) -> None:
        text = line.strip().replace("`", "'")
        if text.startswith("->"):
            container.markdown(f":material/build: `{text[2:].strip()}`")
        elif text.startswith("x refused:"):
            container.markdown(f":red[:material/block: refused by a check:] `{text[10:].strip()}`")
        else:
            container.text(text)
    return echo


async def _review(cid: str, echo: Callable[[str], None]) -> dict[str, Any]:
    async with ReviewSession(cid, echo=echo) as s:
        return await s.ask(review_prompt(cid))


async def _followup(cid: str, question: str, echo: Callable[[str], None]) -> dict[str, Any]:
    sid = store.session_for(cid)
    try:
        async with ReviewSession(cid, resume=sid, echo=echo) as s:
            return await s.ask(question)
    except Exception as e:                               # session file gone, etc.
        echo(f"(could not resume the session: {e}; starting a recovery session from the saved files)")
        async with ReviewSession(cid, echo=echo) as s:
            return await s.ask(recovery_prompt(cid, question))


def _run(cid: str, label: str, make: Callable[[Callable[[str], None]], Any]) -> dict[str, Any] | None:
    lock = _agent_lock()
    if not lock.acquire(blocking=False):
        st.warning("Another review is running. Try again when it finishes.", icon=":material/hourglass_top:")
        return None
    try:
        with st.status(f":shimmer[{label}]", expanded=True) as status:
            try:
                summary = asyncio.run(make(_echo_to(st)))
            except Exception as e:
                status.update(label=f"{label}: failed", state="error")
                st.error(f"The agent run failed: {e}")
                return None
            ok = summary["subtype"] == "success"
            status.update(
                label=(f"{label}: {len(summary['tools'])} tool calls · {summary['turns']} turns · "
                       f"${summary['cost_usd']:.4f}" + ("" if ok else f" · ended with {summary['subtype']}")),
                state="complete" if ok else "error", expanded=False)
        if not ok:
            st.warning(f"The run ended with '{summary['subtype']}' (turn or budget limit). "
                       "Check the decision before trusting it.")
        return summary
    finally:
        lock.release()


def run_review(cid: str) -> dict[str, Any] | None:
    """Review one claim in a new conversation; tool calls stream into the page."""
    return _run(cid, f"Reviewing {cid} with {config.MODEL}", lambda echo: _review(cid, echo))


def run_followup(cid: str, question: str) -> dict[str, Any] | None:
    """Ask a follow-up in the claim's saved conversation (resumed)."""
    return _run(cid, "Working", lambda echo: _followup(cid, question, echo))
