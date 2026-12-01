"""Streamlit front end for the expense claim reviewer.

    streamlit run streamlit_app.py

Same agent, tools, hooks and workspace/ files as the CLI (python -m claim_reviewer):
a claim reviewed here shows up in the CLI and the other way round.
"""
import os

import streamlit as st

from claim_reviewer import config

st.set_page_config(page_title="Expense claim reviewer", page_icon=":material/receipt_long:", layout="wide")
config.ensure_dirs()

if "claim_id" not in st.session_state:
    st.session_state.claim_id = None          # the claim open on the Review page
if "chats" not in st.session_state:
    st.session_state.chats = {}               # claim id -> follow-up chat messages
if "batch_results" not in st.session_state:
    st.session_state.batch_results = None

page = st.navigation(
    [
        st.Page("app_pages/inbox.py", title="Inbox", icon=":material/inbox:", default=True,
                help="Every claim with its status and decision. Load the samples, review all pending "
                     "claims in one go, and export the results."),
        st.Page("app_pages/review.py", title="Review", icon=":material/fact_check:",
                help="One claim: run the agent, read the decision and draft reply, approve the reply, "
                     "ask follow-ups, amend the claim and see the audit trail."),
        st.Page("app_pages/submit.py", title="Submit a claim", icon=":material/add_card:",
                help="Enter a new claim. It is validated, saved to the inbox and optionally reviewed straight away."),
    ],
    position="top",
)

with st.sidebar:
    st.subheader("Agent settings")
    st.caption(f"Model: `{config.MODEL}`")
    st.caption(f"Limits per run: {config.MAX_TURNS} turns, ${config.MAX_BUDGET_USD:.2f}")
    st.caption(f"Workspace: `{config.WORKSPACE}`")
    if not os.environ.get("ANTHROPIC_API_KEY"):
        st.warning("ANTHROPIC_API_KEY is not set. Add it to .env to run reviews.", icon=":material/key_off:")

st.title(page.title)
page.run()
