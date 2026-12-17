import streamlit as st

from services import auth, queries
import ui_common as ui

st.set_page_config(page_title="Dashboard", layout="wide")
user = ui.require_login()  # any signed-in role
ui.sidebar_user(user)

ov = queries.overview(user)
st.title(f"Dashboard: {ov.tenant_name}")

f1, f2 = st.columns(2)
buyers = f1.multiselect("Buyer", sorted({s.buyer for s in ov.shipments}), key="dash_buyer", placeholder="All buyers")
states = f2.multiselect("Status", sorted({s.status for s in ov.shipments}), key="dash_status",
                        placeholder="All statuses")
rows = [s for s in ov.shipments if (not buyers or s.buyer in buyers) and (not states or s.status in states)]

m1, m2, m3, m4 = st.columns(4)
m1.metric("Shipments", len(rows))
m2.metric("Contract value (USD)", f"{sum((s.value for s in rows if s.currency == 'USD'), 0):,.0f}")
m3.metric("Net weight loaded (MT)", f"{sum((s.total_kg for s in rows), 0) / 1000:,.3f}")
m4.metric("Waiting for B/L", sum(1 for s in rows if s.status in ("Loading", "Awaiting B/L") and not s.bl_number))

st.subheader("Shipments")
st.caption("Click the box at the start of a row to open that shipment.")
event = st.dataframe(
    [{"Reference": s.reference, "Buyer": s.buyer, "Status": s.status, "Next step": s.next_step,
      "Value": f"{s.currency} {s.value:,.2f}", "Containers": ", ".join(s.containers),
      "Net MT": f"{s.total_kg / 1000:,.3f}"} for s in rows],
    hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row", key="dash_table",
)
picked = [i for i in (event.selection.rows if event else []) if i < len(rows)]
if picked:
    chosen = rows[picked[0]]
    st.info(f"**{chosen.reference}** ({chosen.buyer}): {chosen.next_step}")
    if st.button("Open this shipment", key="dash_open", type="primary"):
        st.session_state["shipment_id"] = chosen.id
        st.switch_page("pages/3_Shipment.py")

if rows:
    c1, c2 = st.columns(2)
    by_status: dict[str, int] = {}
    by_buyer: dict[str, float] = {}
    for s in rows:
        by_status[s.status] = by_status.get(s.status, 0) + 1
        by_buyer[s.buyer] = by_buyer.get(s.buyer, 0.0) + float(s.value)   # float only to draw the bar
    c1.write("**Shipments by status**")
    c1.bar_chart({"Status": list(by_status), "Shipments": list(by_status.values())}, x="Status", y="Shipments")
    c2.write("**Contract value by buyer (USD)**")
    c2.bar_chart({"Buyer": list(by_buyer), "USD": list(by_buyer.values())}, x="Buyer", y="USD")

with st.expander("What your role can do"):
    for action, label in [("start_shipment", "Start a shipment"), ("enter_data", "Enter step data"),
                          ("request_corrections", "Request corrections"),
                          ("confirm", "Confirm and issue numbers"), ("fetch_any", "Fetch any issued document"),
                          ("edit_masters", "Edit master data"),
                          ("admin", "Admin settings")]:
        st.write(("✅ " if auth.can(user, action) else "⛔ ") + label)
