from datetime import date

import streamlit as st

from services import admin, auth, masters
import ui_common as ui

st.set_page_config(page_title="Admin", layout="wide")
user = ui.require_login()
ui.sidebar_user(user)
st.title("Admin")
if not (auth.can(user, "admin") or auth.can(user, "edit_masters")):
    st.error("Access denied: this page is for people who manage settings.")
    st.stop()
ui.show_flash()

names = []
if auth.can(user, "admin"):
    names += ["Numbering", "Permissions"]
if auth.can(user, "edit_masters"):
    names += ["Buyers", "Commodities"]
tabs = dict(zip(names, st.tabs(names)))

if "Numbering" in tabs:
    with tabs["Numbering"]:
        rows = admin.list_series(user)
        st.dataframe([{"Series": r["series"], "Pattern": r["pattern"], "Reset": r["reset_rule"],
                       "Counter": r["counter"], "Last issued": r["last_issued"],
                       "Next three": ", ".join(r["next_3"])} for r in rows], hide_index=True, width="stretch")
        st.caption("Tokens: {PREFIX} {YYYY} {YY} {MM} {DD} {SEQ:n}. PI follows SC. "
                   "Changing an in-use pattern needs the confirm box.")
        series = st.selectbox("Series", [r["series"] for r in rows], key="adm_series")
        cur = next(r for r in rows if r["series"] == series)
        pat = st.text_input("Pattern", cur["pattern"], key=f"adm_pat_{series}")
        reset = st.selectbox("Reset", ["never", "monthly", "yearly"],
                             index=["never", "monthly", "yearly"].index(cur["reset_rule"]), key=f"adm_reset_{series}")
        start = st.text_input("Starting number (blank = leave as is)", "", key=f"adm_start_{series}")
        try:
            st.caption("Preview: " + ", ".join(admin.preview_pattern(user, series, pat)))
        except Exception as e:  # invalid pattern while typing
            st.caption(f"Preview unavailable: {e}")
        ok = st.checkbox("I understand numbers were already issued in this series", key=f"adm_ok_{series}")

        def save_series() -> None:
            f = st.session_state

            def run():
                n = f[f"adm_start_{series}"].strip()
                return admin.change_series(user, series, pattern=f[f"adm_pat_{series}"],
                                           reset_rule=f[f"adm_reset_{series}"],
                                           start_number=int(n) if n else None, confirmed=f[f"adm_ok_{series}"])
            ui.action(run, ok="Numbering saved.")
        st.button("Save numbering", key="adm_save_series", on_click=save_series)

if "Permissions" in tabs:
    with tabs["Permissions"]:
        st.caption("Changes apply the next time each person signs in.")
        matrix = admin.permission_matrix(user)
        for role, perms in matrix.items():
            st.multiselect(role, list(auth.ACTIONS), default=sorted(perms), key=f"perm_{role}")
            st.button(f"Save {role}", key=f"saveperm_{role}",
                      on_click=lambda r=role: ui.action(admin.set_role_permissions, user, r,
                                                        set(st.session_state[f"perm_{r}"]),
                                                        ok=f"{r} permissions saved."))

def edit_or_delete(kind: str, records: list, title, labels: dict[str, str], save, delete, prefix: str) -> None:
    """Pick one saved record, change it or delete it."""
    st.divider()
    by_id = {r.id: r for r in records}
    rid = st.selectbox(f"Edit or delete a {kind}", list(by_id), index=None, key=f"edit_{kind}",
                       format_func=lambda i: title(by_id[i]), placeholder=f"Pick a {kind}")
    if rid is None:
        return
    form = f"{prefix}_{rid}"

    def update() -> None:
        values = {name: st.session_state[f"{form}_{name}"] for name in labels}
        ui.action(save, user, **{f"{kind}_id": rid}, **values, ok="Changes saved.")

    def remove() -> None:
        ui.action(delete, user, rid, ok=f"The {kind} was deleted.")

    with st.form(f"form_{form}"):
        for name, label in labels.items():
            st.text_input(label, getattr(by_id[rid], name), key=f"{form}_{name}")
        st.form_submit_button("Save changes", on_click=update)
    sure = st.checkbox(f"Yes, I want to delete this {kind}", key=f"sure_{form}")
    st.button("Delete", key=f"del_{form}", on_click=remove, disabled=not sure)


BUYER_LABELS = {"name": "Name", "address": "Address", "country": "Country", "iec": "IEC", "gst": "GST",
                "pan": "PAN", "contact_person": "Contact person", "mobile": "Mobile", "email": "Email"}
COMMODITY_LABELS = {"description": "Description", "hs_code": "HS code (8 digits)", "itc_hs": "ITC HS",
                    "basel_no": "Basel no.", "scrap_type": "Scrap type", "origin_text": "Origin statement"}

if "Buyers" in tabs:
    with tabs["Buyers"]:
        buyers = masters.list_buyers(user)
        st.dataframe([{"Name": b.name, "IEC": b.iec, "GST": b.gst, "Contact": b.contact_person,
                       "Mobile": b.mobile, "Email": b.email} for b in buyers], hide_index=True, width="stretch")

        def save_buyer() -> None:
            f = st.session_state
            ui.action(masters.save_buyer, user, name=f["b_name"], address=f["b_addr"], country=f["b_country"],
                      iec=f["b_iec"], gst=f["b_gst"], pan=f["b_pan"], contact_person=f["b_cp"],
                      mobile=f["b_mob"], email=f["b_mail"], ok="Buyer added.")
        with st.form("new_buyer"):
            st.write("Add a buyer")
            c1, c2 = st.columns(2)
            c1.text_input("Name", key="b_name")
            c2.text_input("Country", key="b_country")
            st.text_area("Address", key="b_addr")
            c1.text_input("IEC", key="b_iec")
            c2.text_input("GST", key="b_gst")
            c1.text_input("PAN", key="b_pan")
            c2.text_input("Contact person", key="b_cp")
            c1.text_input("Mobile", key="b_mob")
            c2.text_input("Email", key="b_mail")
            st.form_submit_button("Add buyer", on_click=save_buyer)
        edit_or_delete("buyer", buyers, lambda b: b.name, BUYER_LABELS, masters.save_buyer,
                       masters.delete_buyer, "eb")

if "Commodities" in tabs:
    with tabs["Commodities"]:
        st.dataframe([{"Description": c.description, "HS": c.hs_code, "ITC": c.itc_hs, "Basel": c.basel_no,
                       "Type": c.scrap_type, "Origin statement": c.origin_text} for c in masters.list_commodities(user)],
                     hide_index=True, width="stretch")

        def save_com() -> None:
            f = st.session_state
            ui.action(masters.save_commodity, user, description=f["c_desc"], hs_code=f["c_hs"], itc_hs=f["c_itc"],
                      basel_no=f["c_basel"], scrap_type=f["c_type"],
                      origin_text=f["c_origin"], ok="Commodity added.")
        with st.form("new_commodity"):
            st.write("Add a commodity")
            c1, c2 = st.columns(2)
            c1.text_input("Description", key="c_desc")
            c2.text_input("HS code (8 digits)", key="c_hs")
            c1.text_input("ITC HS", key="c_itc")
            c2.text_input("Basel no.", key="c_basel")
            c1.text_input("Scrap type", key="c_type")
            c2.text_input("Origin statement (for the Certificate of Origin)", key="c_origin")
            st.form_submit_button("Add commodity", on_click=save_com)
        edit_or_delete("commodity", masters.list_commodities(user), lambda c: c.description, COMMODITY_LABELS,
                       masters.save_commodity, masters.delete_commodity, "ec")
