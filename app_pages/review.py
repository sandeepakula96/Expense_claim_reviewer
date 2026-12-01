import streamlit as st

from claim_reviewer import actions, store, web

claims = store.list_claims()
if not claims:
    st.info("The inbox is empty. Load the sample claims on the Inbox page or submit a claim.",
            icon=":material/inbox:")
    st.stop()

by_id = {c["id"]: c for c in claims}
ids = list(by_id)
index = ids.index(st.session_state.claim_id) if st.session_state.claim_id in ids else 0
cid = st.selectbox("Claim", ids, index=index, format_func=lambda i: web.claim_label(by_id[i]))
st.session_state.claim_id = cid

section = st.segmented_control(
    "Section", ["Decision", "Follow-up chat", "Amend claim", "Audit trail"], default="Decision",
    key="review_section", label_visibility="collapsed") or "Decision"

claim_slot = st.container()                   # drawn after any run, so the status badge is current

# ---------------------------------------------------------------------------------- decision
if section == "Decision":
    has_decision = store.load_decision(cid) is not None
    if st.button("Review again" if has_decision else "Run review", icon=":material/smart_toy:",
                 type="secondary" if has_decision else "primary"):
        web.run_review(cid)
    decision = store.load_decision(cid)
    web.render_decision(decision)
    if decision and not decision.get("reply_approved_by"):
        with st.form("approve_reply", border=True):
            st.markdown("**Release the reply.** A named finance reviewer approves the draft; "
                        "the assistant never sends anything itself.")
            with st.container(horizontal=True, vertical_alignment="bottom"):
                reviewer = st.text_input("Reviewer name", placeholder="e.g. J. Smith")
                approve = st.form_submit_button("Approve reply", icon=":material/verified:")
        if approve:
            if not reviewer.strip():
                st.error("Enter the reviewer's name.")
            else:
                store.approve_reply(cid, reviewer.strip())
                st.rerun()

# ---------------------------------------------------------------------------------- follow-up chat
elif section == "Follow-up chat":
    messages = st.session_state.chats.setdefault(cid, [])
    if not store.session_for(cid):
        st.info("Review this claim first; follow-ups continue the review conversation.", icon=":material/info:")
    else:
        st.caption("Questions go to the same conversation that reviewed the claim. "
                   "If the decision must change, the agent saves a new version.")
        for m in messages:
            with st.chat_message(m["role"]):
                st.markdown(m["content"])
        if prompt := st.chat_input(f"Ask about {cid}, e.g. why was the amount reduced?", submit_mode="disable"):
            messages.append({"role": "user", "content": prompt})
            with st.chat_message("user"):
                st.markdown(prompt)
            with st.chat_message("assistant"):
                before = (store.load_decision(cid) or {}).get("version")
                summary = web.run_followup(cid, prompt)
                answer = summary["text"] if summary else "(the run failed; see the error above)"
                after = (store.load_decision(cid) or {}).get("version")
                if summary and after != before:
                    answer += f"\n\n*The saved decision was revised: version {before} → {after}.*"
                st.markdown(answer)
            messages.append({"role": "assistant", "content": answer})

# ---------------------------------------------------------------------------------- amend
elif section == "Amend claim":
    st.caption("Record new information from the employee, such as a receipt that has arrived. "
               "The change goes through intake validation and is kept in the claim's history.")
    claim = by_id[cid]
    with st.form("amend", border=True):
        receipt = st.segmented_control("Receipt", ["attached", "missing"], default=claim["receipt"])
        pre = st.text_input("Pre-approval number", value=claim.get("pre_approval") or "")
        desc = st.text_area("Description", value=claim["description"], max_chars=store.MAX_DESCRIPTION)
        save = st.form_submit_button("Save amendment", icon=":material/save:", type="primary")
    if save:
        changes = {k: v for k, v in (("receipt", receipt), ("pre_approval", pre.strip() or None),
                                     ("description", desc)) if v != claim.get(k)}
        if not changes:
            st.info("Nothing changed.")
        else:
            try:
                actions.amend_claim(cid, changes)
            except store.ClaimValidationError as e:
                st.error("Amendment not saved:\n\n" + "\n".join(f"- {p}" for p in e.problems))
            else:
                st.success(f"{cid} amended: {', '.join(changes)}. Ask a follow-up in the chat "
                           "(e.g. \"The receipt has arrived, please re-review\") to update the decision.",
                           icon=":material/check:")
                by_id[cid] = store.load_claim(cid) or claim

# ---------------------------------------------------------------------------------- audit
elif section == "Audit trail":
    events = actions.audit_events(cid)
    if not events:
        st.info("No tool calls recorded for this claim yet.")
    else:
        st.dataframe(
            [{"at": e["at"], "event": e["event"], "tool": (e.get("tool") or "").replace("mcp__", ""),
              "detail": str(e.get("input") if e["event"] == "call" else
                            e.get("output_preview") if e["event"] == "result" else
                            e.get("problems") or e.get("reason") or "")}
             for e in events],
            hide_index=True, alt=f"Audit trail of tool calls for {cid}",
            column_config={"detail": st.column_config.TextColumn("Detail", width="large")})

with claim_slot:
    web.render_claim(by_id[cid])
