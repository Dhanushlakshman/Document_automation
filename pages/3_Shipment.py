import zlib
from datetime import date

import streamlit as st

from services import ai_review, auth, calc, documents, shipments, workflow
import ui_common as ui

st.set_page_config(page_title="Shipment", layout="wide")
user = ui.require_login()
ui.sidebar_user(user)

rows = shipments.list_views(user)
if not rows:
    st.info("No shipments yet. Start one in New shipment (chat).")
    st.stop()
sid = ui.pick_shipment(ui.shipment_labels(rows))
sv = shipments.get_view(user, sid)
st.title(f"{sv.reference}: {sv.buyer_name}")
st.caption(f"Status: **{sv.status}**   |   {sv.commodity}   |   Contract value {sv.currency} {sv.contract_value:,.2f}")
ui.show_flash()

statuses = {s.step: s for s in workflow.step_statuses(user, sid)}
STATE_ICON = {"empty": "⚪", "draft": "📝", "checked": "🔎", "confirmed": "✅", "partial": "🟡"}


def step_panel(step: str) -> None:
    """Documents, rule results and the generate / submit / confirm buttons of one step."""
    st_ = statuses[step]
    if not st_.ready:
        st.info("Confirm the earlier step first.")
    st.write("**Documents**")
    if st_.documents:
        for d in st_.documents:
            c1, c2, c3, c4 = st.columns([4, 3, 2, 2])
            c1.write(f"**{sv.buyer_name}**: {sv.commodity}: {d.name}")
            c2.write(d.label)
            c3.write(f"{STATE_ICON.get(d.status.lower(), '')} {d.status}")
            if d.has_pdf and auth.can(user, "fetch_any") or d.has_pdf and auth.can(user, "fetch_own"):
                name, data, mime = documents.get_file(user, d.id, "pdf")
                c4.download_button("PDF", data, file_name=name, mime=mime, key=f"dl_pdf_{d.id}")
                name, data, mime = documents.get_file(user, d.id, "docx")
                c4.download_button("Word", data, file_name=name, mime=mime, key=f"dl_docx_{d.id}")
    else:
        st.caption("Nothing generated yet.")
    with st.expander("Rule results (Layer 1)", expanded=st_.state in ("draft", "checked")):
        try:
            ui.show_rules(workflow.check_step(user, sid, step).results)
        except (auth.PermissionDenied, LookupError) as e:
            st.caption(str(e))
    review_notes(step)
    b1, b2, b3 = st.columns(3)
    locked = st_.state == "confirmed" or not st_.ready
    b1.button("Generate drafts", key=f"gen_{step}", disabled=locked or not auth.can(user, "enter_data"),
              on_click=ui.action, args=(documents.generate_step, user, sid, step),
              kwargs={"ok": "Drafts generated."})
    b2.button("Submit for confirmation", key=f"sub_{step}", disabled=locked or not auth.can(user, "enter_data"),
              on_click=ui.action, args=(workflow.submit_step, user, sid, step),
              kwargs={"ok": "Checks passed: documents are ready for confirmation."})
    b3.button("Confirm and issue numbers", key=f"conf_{step}", type="primary",
              disabled=locked or not auth.can(user, "confirm"), on_click=ui.action,
              args=(workflow.confirm_step, user, sid, step),
              kwargs={"ok": lambda r: "Confirmed. " + ", ".join(
                  f"{k.replace('_', ' ')}: {v}" for k, v in r.numbers.items()) if r.numbers else "Confirmed."})
    if not auth.can(user, "confirm"):
        st.caption("Your role cannot confirm; a Manager or Owner confirms.")


def review_notes(step: str) -> None:
    """Advisory (Layer 2) notes for this step's documents. They never block Submit or Confirm."""
    mine = {d.id for d in statuses[step].documents}
    notes = [n for n in ai_review.list_notes(user, sid) if n.document_id in mine]
    open_ = [n for n in notes if n.status == "open"]
    with st.expander(f"Review notes (advisory): {len(open_)} open", expanded=bool(open_)):
        if not notes:
            st.caption("Nothing to flag. Notes appear after Submit.")
        for n in notes:
            c1, c2, c3 = st.columns([8, 1, 1])
            c1.write(f"**{n.doc_label}**: {n.message}" + ("" if n.status == "open" else f"  _({n.status})_"))
            if n.status == "open" and (auth.can(user, "enter_data") or auth.can(user, "confirm")):
                c2.button("Accept", key=f"acc_{n.id}", on_click=ui.action,
                          args=(ai_review.resolve_note, user, n.id, "accepted"), kwargs={"ok": "Note accepted."})
                c3.button("Dismiss", key=f"dis_{n.id}", on_click=ui.action,
                          args=(ai_review.resolve_note, user, n.id, "dismissed"), kwargs={"ok": "Note dismissed."})
        st.caption("Notes are advice from simple checks. Accepting or dismissing one changes no document.")


def contract_inputs() -> None:
    locked = statuses["contract"].state == "confirmed" or not auth.can(user, "enter_data")
    st.write("**Contract terms**" + ("  (locked: confirmed)" if statuses["contract"].state == "confirmed" else ""))

    # The boxes get a new key whenever the saved terms change (or another shipment is opened), so they
    # never show, or save, the values of a different shipment.
    stamp = zlib.crc32(repr((sv.id, sv.quantity_kg, sv.tolerance_pct, sv.unit_price, sv.incoterm, sv.payment_terms,
                             sv.advance_pct, sv.packing, sv.container_size, sv.sc_date)).encode())

    def key(name: str) -> str:
        return f"c_{name}_{stamp}"

    def save() -> None:
        f = st.session_state
        ui.action(shipments.update_contract, user, sid, quantity_kg=calc.mt_to_kg(f[key("qty")]),
                  tolerance_pct=f[key("tol")], unit_price=f[key("price")], incoterm=f[key("inco")],
                  payment_terms=f[key("pay")], advance_pct=f[key("adv")] or None, packing=f[key("pack")],
                  container_size=f[key("size")], sc_date=f[key("date")], ok="Contract terms saved.")

    with st.form(f"contract_terms_{stamp}"):
        c1, c2, c3 = st.columns(3)
        c1.text_input("Quantity (MT)", ui.plain(calc.kg_to_mt(sv.quantity_kg)), key=key("qty"), disabled=locked)
        c2.text_input("Tolerance (%)", ui.plain(sv.tolerance_pct), key=key("tol"), disabled=locked)
        c3.text_input("Unit price (per MT)", ui.plain(sv.unit_price), key=key("price"), disabled=locked)
        c1.text_input("Incoterm", sv.incoterm, key=key("inco"), disabled=locked)
        c2.text_input("Advance (%)", "" if sv.advance_pct is None else ui.plain(sv.advance_pct), key=key("adv"),
                      disabled=locked)
        c3.selectbox("Packing", ["Loose", "Bags"], index=["Loose", "Bags"].index(sv.packing), key=key("pack"),
                     disabled=locked)
        c1.text_input("Container size (ft)", sv.container_size, key=key("size"), disabled=locked)
        c2.date_input("Contract date", sv.sc_date or date.today(), key=key("date"), disabled=locked)
        st.text_area("Payment terms", sv.payment_terms, key=key("pay"), disabled=locked)
        st.form_submit_button("Save terms", disabled=locked, on_click=save)
    st.caption(f"Contract value = quantity x unit price = {sv.currency} {sv.contract_value:,.2f}"
               + (f"; advance {sv.advance_amount:,.2f}" if sv.advance_amount else ""))


def booking_inputs() -> None:
    """Upload a booking confirmation PDF, review the proposed values (before/after), then apply."""
    locked = statuses["invoice"].state == "confirmed" or not auth.can(user, "enter_data")
    st.write("**Booking confirmation**" + ("  (locked: confirmed)" if locked else ""))
    st.caption(f"Vessel {sv.vessel or '-'} / {sv.voyage or '-'}   |   ETD {sv.etd or '-'}   |   "
               f"Booking {sv.booking_ref or '-'}   |   {sv.booking_count or '-'} x {sv.booking_size or '-'}'   |   "
               f"limit {sv.weight_limit_kg or '-'} kg per container")

    def read() -> None:
        up = st.session_state.get("booking_pdf")
        if up is None:
            st.session_state["flash"] = ("error", "Choose a booking confirmation PDF first.")
            return
        st.session_state.pop("_last_result", None)
        ui.action(shipments.propose_booking, user, sid, up.name, up.getvalue(), ok="Read the booking. Review below.")
        prop = st.session_state.pop("_last_result", None)
        if prop is not None:
            st.session_state["booking_proposal"] = {**prop, "sid": sid}

    def apply() -> None:
        prop = st.session_state.get("booking_proposal")
        ui.action(shipments.apply_booking, user, sid, prop["fields"], prop["file_id"], ok="Booking details applied.")
        st.session_state.pop("booking_proposal", None)

    st.file_uploader("Booking confirmation (PDF)", type=["pdf"], key="booking_pdf", disabled=locked)
    st.button("Read booking", key="read_booking", on_click=read, disabled=locked or st.session_state.get("booking_pdf") is None)
    prop = st.session_state.get("booking_proposal")
    if prop and prop.get("sid", sid) == sid:
        st.write("**Proposed changes** (nothing is saved until you apply)")
        st.dataframe([{"Field": r["field"], "Current": r["before"], "From booking": r["after"],
                       "Changes": "yes" if r["before"] != r["after"] else ""} for r in prop["rows"]],
                     hide_index=True, width="stretch")
        if prop["missing"]:
            st.warning("Not found in the PDF: " + ", ".join(prop["missing"]) + ". Check the booking by hand.")
        if prop["info"].get("booking_commodity"):
            st.caption(f"Booking commodity text: {prop['info']['booking_commodity']}")
        st.button("Apply these values", key="apply_booking", type="primary", on_click=apply, disabled=locked)


def container_inputs() -> None:
    locked = statuses["invoice"].state == "confirmed" or statuses["loading"].state == "confirmed" \
        or not auth.can(user, "enter_data")
    st.write("**Containers**")
    if sv.containers:
        st.dataframe([{"Container": c.container_no, "Seal": c.seal_no, "Size": c.size, "Lot": c.lot_no,
                       "Gross kg": f"{c.gross_kg:,.2f}", "Net kg": f"{c.net_kg:,.2f}"} for c in sv.containers],
                     hide_index=True, width="stretch")
        st.caption(f"Total net {sv.total_net_kg:,.2f} kg = {sv.total_net_kg / 1000:,.3f} MT")
    else:
        st.caption("No containers yet.")

    def add() -> None:
        f = st.session_state
        ui.action(shipments.save_container, user, sid, container_no=f["k_no"], seal_no=f["k_seal"],
                  size=f["k_size"], gross_kg=f["k_gross"], net_kg=f["k_net"], lot_no=f["k_lot"],
                  ok="Container saved.")

    with st.form("add_container", clear_on_submit=False):
        c1, c2, c3 = st.columns(3)
        c1.text_input("Container no.", key="k_no", placeholder="BMOU2252750", disabled=locked)
        c2.text_input("Seal no.", key="k_seal", disabled=locked)
        c3.selectbox("Size (ft)", ["20", "40"], key="k_size", disabled=locked)
        c1.text_input("Gross (kg)", key="k_gross", disabled=locked)
        c2.text_input("Net (kg)", key="k_net", disabled=locked)
        c3.text_input("Lot no.", key="k_lot", disabled=locked)
        st.form_submit_button("Add container", disabled=locked, on_click=add)
    if sv.containers and not locked:
        d1, d2 = st.columns([3, 1])
        d1.selectbox("Remove container", [c.id for c in sv.containers], key="del_container_id",
                     format_func=lambda i: next(c.container_no for c in sv.containers if c.id == i))
        d2.button("Remove", key="del_container",
                  on_click=lambda: ui.action(shipments.delete_container, user, sid,
                                             st.session_state["del_container_id"], ok="Container removed."))


def bl_inputs() -> None:
    locked = statuses["forms"].state == "confirmed" or not auth.can(user, "enter_data")
    st.write("**Bill of Lading**")
    bl_key = f"bl_no_{sid}_{zlib.crc32((sv.bl_number or '').encode())}"
    st.text_input("B/L number", sv.bl_number, key=bl_key, disabled=locked,
                  help="Forms 6, 9 and the COO cannot be confirmed without it.")
    st.button("Save B/L number", key="save_bl", disabled=locked,
              on_click=lambda: ui.action(shipments.set_bl_number, user, sid, st.session_state[bl_key],
                                         ok="B/L number saved."))


def bag_inputs() -> None:
    """Package rows for the Container Details (CTR); only for cargo packed in bags."""
    if sv.packing != "Bags":
        st.caption("Loose cargo: no package list needed. A Customs Letter is produced for each container.")
        return
    locked = statuses["loading"].state == "confirmed" or not auth.can(user, "enter_data")
    st.write("**Packages per container (for the CTR)**")
    if not sv.containers:
        st.caption("Add containers on the Invoice step first.")
        return
    cid = st.selectbox("Container", [c.id for c in sv.containers], key="bag_container",
                       format_func=lambda i: next(c.container_no for c in sv.containers if c.id == i))
    cont = next(c for c in sv.containers if c.id == cid)
    existing = shipments.get_bags(user, sid, cid)
    default = "\n".join(f"{b['gross_kg']:f} {b['tare_kg']:f}" for b in existing)
    key = f"bag_text_{cid}_{len(existing)}"
    st.text_area("One package per line: gross tare (kg)", default, key=key, height=160, disabled=locked)
    net = sum((b["net_kg"] for b in existing), 0)
    st.caption(f"Saved: {len(existing)} packages, net {net:,.2f} kg. Container net must equal {cont.net_kg:,.2f} kg.")

    def save() -> None:
        def run():
            rows = shipments.parse_bag_text(st.session_state[key])
            return shipments.save_bags(user, sid, cid, rows)
        ui.action(run, ok="Packages saved.")

    st.button("Save packages", key="save_bags", disabled=locked, on_click=save)


def zip_download() -> None:
    """One ZIP with every document of this shipment: PDF and Word folders, plus a list of what is inside."""
    from services import pack
    from services.errors import WorkflowError
    c1, c2 = st.columns([2, 3], vertical_alignment="center")
    drafts = c2.checkbox("Also include drafts (not final)", key=f"zip_drafts_{sid}")
    try:
        name, data = pack.build_pack(user, sid, include_drafts=drafts)
        c1.download_button("Download all documents (ZIP)", data, file_name=name, mime="application/zip",
                           key="dl_zip", type="primary")
    except WorkflowError as e:
        c1.button("Download all documents (ZIP)", disabled=True, key="dl_zip_off")
        c2.caption(f"{e}. Tick 'Also include drafts' to download the drafts now.")


def tools_panel() -> None:
    """Amendments and void."""
    confirmed_steps = [st_.step for st_ in statuses.values() if any(d.status == "Confirmed" for d in st_.documents)]
    if not confirmed_steps:
        return
    with st.expander("Shipment pack, amendments and void"):
        step = st.selectbox("Step", confirmed_steps, key="tool_step", format_func=lambda x: documents.STEP_TITLES[x])
        impact = workflow.amendment_impact(user, sid, step)
        st.write("Amending re-opens: " + ", ".join(f"{d.name} ({d.label})" for d in impact))
        st.text_input("Reason (required)", key="tool_reason")
        a, v = st.columns(2)
        a.button("Amend (new Rev)", key="amend_step", disabled=not auth.can(user, "request_corrections"),
                 on_click=lambda: ui.action(workflow.amend, user, sid, st.session_state["tool_step"],
                                            st.session_state["tool_reason"],
                                            ok="Amendment opened: edit the data, then Generate, Submit and Confirm."))
        first = next(d for d in statuses[step].documents if d.status == "Confirmed")
        v.button("Void this step's documents", key="void_step", disabled=not auth.can(user, "confirm"),
                 on_click=lambda: ui.action(workflow.void_document, user, sid, first.id,
                                            st.session_state["tool_reason"], ok="Documents voided."))


zip_download()
titles = [f"{STATE_ICON[statuses[s].state]} {i}. {documents.STEP_TITLES[s]}"
          for i, s in enumerate(documents.STEPS, 1)]
tools_panel()
tabs = st.tabs(titles)
with tabs[0]:
    contract_inputs()
    step_panel("contract")
INPUTS = {"invoice": (booking_inputs, container_inputs), "loading": (bag_inputs,), "forms": (bl_inputs,)}
for tab, step in zip(tabs[1:], documents.STEPS[1:]):
    with tab:
        for fn in INPUTS.get(step, ()):
            fn()
        step_panel(step)
