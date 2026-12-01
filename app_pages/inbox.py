import streamlit as st

from claim_reviewer import actions, config, store, web

summary_slot = st.container()                 # metrics go here once the actions below have run

with st.container(horizontal=True):
    seed = st.button("Load sample claims", icon=":material/download:")
    batch = st.button("Review all pending", icon=":material/play_arrow:", type="primary")
    export = st.button("Export results", icon=":material/upload_file:")

if seed:
    added = [cid for cid, new in actions.seed_samples() if new]
    st.toast(f"Loaded {len(added)} sample claims." if added else "All sample claims are already in the inbox.",
             icon=":material/inbox:")

if batch:
    todo = [c["id"] for c in store.list_claims() if c["status"] == "pending"]
    if not todo:
        st.info("Nothing is pending.")
    results = []
    for cid in todo:
        s = web.run_review(cid) or {}
        d = store.load_decision(cid) or {}
        results.append({"claim": cid, "decision": d.get("decision", "ERROR"),
                        "approved_usd": d.get("approved_amount_usd", 0.0), "escalate_to": d.get("escalate_to", "-"),
                        "turns": s.get("turns", 0), "cost_usd": s.get("cost_usd", 0.0)})
    st.session_state.batch_results = results or None

if export:
    rows = actions.export_results()
    st.toast(f"Exported {len(rows)} decisions to {config.RESULTS_DIR}", icon=":material/check:")

claims = store.list_claims()
decisions = {c["id"]: store.load_decision(c["id"]) or {} for c in claims}
runs = actions.run_log()

with summary_slot:
    with st.container(horizontal=True):
        st.metric("Claims", len(claims), border=True)
        st.metric("Pending review", sum(c["status"] == "pending" for c in claims), border=True)
        st.metric("Awaiting reviewer sign-off",
                  sum(d.get("review_status") == "awaiting_finance_reviewer" for d in decisions.values()), border=True)
        st.metric("Agent spend", f"${sum(r.get('cost_usd') or 0 for r in runs):.2f}", border=True)

if st.session_state.batch_results:
    rows = st.session_state.batch_results
    with st.expander(f"Last batch run: {len(rows)} claims, ${sum(r['cost_usd'] for r in rows):.4f}", expanded=True):
        st.dataframe(rows, hide_index=True, alt="Results of the last batch review",
                     column_config={"approved_usd": st.column_config.NumberColumn("Approved (USD)", format="$%.2f"),
                                    "cost_usd": st.column_config.NumberColumn("Cost", format="$%.4f")})

if not claims:
    st.info("The inbox is empty. Load the sample claims or submit one.", icon=":material/inbox:")
    st.stop()

table = [{
    "id": c["id"], "employee": c["employee"], "expense_date": c["expense_date"], "category": c["category"],
    "vendor": c["vendor"], "amount": c["amount"], "currency": c["currency"],
    "decision": decisions[c["id"]].get("decision") or "pending",
    "approved_usd": decisions[c["id"]].get("approved_amount_usd"),
    "escalate_to": decisions[c["id"]].get("escalate_to"),
    "reply": ("approved" if decisions[c["id"]].get("reply_approved_by")
              else "draft" if decisions[c["id"]] else ""),
} for c in claims]

event = st.dataframe(
    table, hide_index=True, on_select="rerun", selection_mode="single-row", key="inbox_table",
    alt="Claims in the inbox with their review status",
    column_config={
        "id": "Claim", "employee": "Employee", "expense_date": "Date", "category": "Category",
        "vendor": "Vendor", "amount": st.column_config.NumberColumn("Amount", format="%.2f"),
        "currency": "Cur.", "decision": "Decision",
        "approved_usd": st.column_config.NumberColumn("Approved (USD)", format="$%.2f"),
        "escalate_to": "Escalate to", "reply": "Reply",
    },
)

picked = table[event.selection.rows[0]]["id"] if event.selection.rows else None
if st.button(f"Open {picked}" if picked else "Select a claim to open it", icon=":material/open_in_new:",
             disabled=picked is None):
    st.session_state.claim_id = picked
    st.switch_page("app_pages/review.py")
