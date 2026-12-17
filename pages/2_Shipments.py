import streamlit as st

from services import auth, shipments
import ui_common as ui

st.set_page_config(page_title="Shipments", layout="wide")
user = ui.require_login()
ui.sidebar_user(user)
st.title("Shipments")
ui.show_flash()


def _open(sid: int) -> None:
    st.session_state["shipment_id"] = sid
    st.session_state["go_to_shipment"] = True


rows = shipments.list_views(user)
if rows:
    st.dataframe([{"#": v.id, "Reference": v.reference, "Buyer": v.buyer_name, "Commodity": v.commodity,
                   "Status": v.status, "Contract value": f"{v.currency} {v.contract_value:,.2f}"} for v in rows],
                 hide_index=True, width="stretch")
    pick = ui.pick_shipment(ui.shipment_labels(rows))
    st.button("Open shipment", key="open_shipment", on_click=_open, args=(pick,))
else:
    st.info("No shipments yet.")

if st.session_state.pop("go_to_shipment", False):
    st.switch_page("pages/3_Shipment.py")

if auth.can(user, "start_shipment"):
    st.caption("To start a new shipment, open 'New shipment (chat)' in the left menu.")
