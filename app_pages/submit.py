from datetime import date

import streamlit as st

from claim_reviewer import store, web

st.caption("The claim is checked for completeness and saved to the inbox. "
           "Whether it is reimbursable is the review's job.")

with st.form("submit_claim", border=True):
    employee = st.text_input("Employee full name")
    with st.container(horizontal=True):
        expense_date = st.date_input("Expense date", value=None, max_value=date.today(), format="YYYY-MM-DD")
        category = st.selectbox("Category", store.CATEGORIES, index=None, placeholder="Choose a category")
        vendor = st.text_input("Vendor")
    with st.container(horizontal=True):
        amount = st.number_input("Amount", min_value=0.0, value=None, step=0.01, format="%.2f")
        currency = st.text_input("Currency", value="USD", max_chars=3)
        pre_approval = st.text_input("Pre-approval number", placeholder="blank if none")
    receipt = st.segmented_control("Receipt", ["attached", "missing"])
    description = st.text_area("Description", max_chars=store.MAX_DESCRIPTION)
    review_now = st.checkbox("Review it now", value=True)
    submitted = st.form_submit_button("Submit claim", icon=":material/send:", type="primary")

if submitted:
    raw = {"employee": employee, "expense_date": expense_date.isoformat() if expense_date else "",
           "category": category or "", "vendor": vendor, "amount": "" if amount is None else f"{amount:.2f}",
           "currency": currency, "receipt": receipt or "", "pre_approval": pre_approval,
           "description": description}
    try:
        claim = store.save_claim(raw)
    except store.ClaimValidationError as e:
        st.error("Claim not saved:\n\n" + "\n".join(f"- {p}" for p in e.problems), icon=":material/error:")
    else:
        st.session_state.claim_id = claim["id"]
        st.success(f"Saved {claim['id']} to the inbox.", icon=":material/check:")
        if review_now:
            web.run_review(claim["id"])
            web.render_decision(store.load_decision(claim["id"]))
        st.page_link("app_pages/review.py", label=f"Open {claim['id']} on the Review page",
                     icon=":material/open_in_new:")
