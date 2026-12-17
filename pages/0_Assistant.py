import zlib

import streamlit as st

from services import assistant, auth, chats, documents, formview, llm, shipments
import ui_common as ui

st.set_page_config(page_title="Assistant", layout="wide")
user = ui.require_login()
ui.sidebar_user(user)
st.title("Shipment assistant")
if not auth.can(user, "start_shipment"):
    st.info("Your role cannot start shipments. Sign in as a Clerk or Manager.")
    st.stop()


@st.cache_data(ttl=60, show_spinner="Loading the language model...")
def model_status() -> tuple[bool, str]:
    return llm.status()


def restart() -> None:
    st.session_state["chat_id"] = None
    st.session_state["chat_state"] = assistant.new_state()
    st.session_state["chat_log"] = [("assistant", "Hello! I will ask for the shipment details one at a time. "
                                     "You can change any answer at any moment, for example 'change price'.\n\n"
                                     + assistant.question(st.session_state["chat_state"]))]


def open_chat(chat_id: int) -> None:
    st.session_state["chat_state"], st.session_state["chat_log"] = chats.load(user, chat_id)
    st.session_state["chat_id"] = chat_id


def keep() -> None:
    st.session_state["chat_id"] = chats.save(user, st.session_state["chat_id"], st.session_state["chat_state"],
                                             st.session_state["chat_log"])


if st.session_state.get("chat_owner") != user.id:     # never show one person's chat to another
    st.session_state["chat_owner"] = user.id
    previous = chats.list_chats(user)
    if previous:
        open_chat(previous[0].id)
    else:
        restart()
state = st.session_state["chat_state"]
assistant.refresh(user, state)


def send(text: str | None = None) -> None:
    text = text if text is not None else st.session_state.get("chat_text")
    if not text:
        return
    state = st.session_state["chat_state"]
    was_saved = state["shipment_id"]
    reply = assistant.handle(user, state, text)
    if was_saved and not state["shipment_id"]:        # 'new': the finished chat stays as it is in the list
        restart()
        return
    st.session_state["chat_log"] += [("user", text), ("assistant", reply)]
    keep()


def drafts() -> None:
    reply = assistant.make_drafts(user, st.session_state["chat_state"])
    st.session_state["chat_log"].append(("assistant", reply))
    keep()


def read_pdf(key: str) -> None:
    up = st.session_state.get(key)
    if up is None:
        return
    reply = assistant.read_booking(user, st.session_state["chat_state"], up.name, up.getvalue())
    st.session_state["chat_log"] += [("user", f"(uploaded {up.name})"), ("assistant", reply + "\n\n"
                                     + assistant.question(st.session_state["chat_state"]))]
    st.session_state["pdf_round"] = st.session_state.get("pdf_round", 0) + 1     # empties the upload box
    keep()


def open_shipment() -> None:
    st.session_state["shipment_id"] = st.session_state["chat_state"]["shipment_id"]
    st.session_state["go_to_shipment"] = True


if st.session_state.pop("go_to_shipment", False):
    st.switch_page("pages/3_Shipment.py")

working, note = model_status()
(st.caption if working else st.info)(note)

history = {c.id: f"{c.title}  -  {c.updated_at:%d.%m.%Y}" for c in chats.list_chats(user)}
current = st.session_state["chat_id"]
if history:
    options = list(history) if current in history else [None, *history]
    top, new_button = st.columns([4, 1], vertical_alignment="bottom")
    # The box remembers a choice by its text, and titles change while chatting: a new key per set of
    # titles keeps an old text from coming back as if it were a chat.
    pick_key = f"chat_pick_{current}_{zlib.crc32('|'.join(history.values()).encode())}"

    def switch(key: str, known: tuple) -> None:
        chosen = st.session_state[key]
        if chosen is None:
            restart()
        elif chosen in known:
            open_chat(chosen)

    top.selectbox("Your chats (pick one to see or change it)", options, index=options.index(current),
                  format_func=lambda i: history.get(i, "New chat"), key=pick_key,
                  on_change=switch, args=(pick_key, tuple(history)))
    new_button.button("Start a new chat", key="chat_restart", on_click=restart, width="stretch")

ALL = "All details"
picked = st.pills("Choose a document to see its form", [ALL, *formview.DOC_NAMES], default=ALL,
                  format_func=lambda d: formview.DOC_NAMES.get(d, d), key="doc_filter") or ALL

chat, side = st.columns([3, 2])
with chat:
    with st.container(height=460):
        for who, text in st.session_state["chat_log"]:
            st.chat_message(who).markdown(text)
    options = assistant.suggestions(user, state)
    if options:
        for col, option in zip(st.columns(max(len(options), 3)), options):
            col.button(option, key=f"quick_{option}", on_click=send, args=(option,), width="stretch")
    if assistant.wants_pdf(state):
        pdf_key = f"chat_pdf_{st.session_state.get('pdf_round', 0)}"
        st.file_uploader("Booking confirmation from the shipping line (PDF)", type=["pdf"], key=pdf_key,
                         on_change=read_pdf, args=(pdf_key,))
    st.chat_input("Type your answer, or 'change ...'", key="chat_text", on_submit=send)


def saved_shipment() -> int | None:
    """The chat's shipment by default; any other saved one can be picked."""
    views = {v.id: f"#{v.id}  {v.reference}  ({v.buyer_name})" for v in shipments.list_views(user)}
    if not views:
        return None
    mine = state["shipment_id"]
    options = [None, *views]
    return st.selectbox("Show data and files of", options, index=options.index(mine) if mine in views else 0,
                        format_func=lambda i: views.get(i, "This chat (not saved yet)"), key=f"form_ship_{mine}")


def table(rows: list[tuple[str, str]]) -> None:
    st.dataframe([{"Detail": k, "Value": v} for k, v in rows], hide_index=True, width="stretch", height=390)


def files(sid: int | None, doc_type: str) -> None:
    name = formview.DOC_NAMES[doc_type]
    found = formview.document_files(user, sid, doc_type) if sid else []
    if not found:
        st.info(f"No {name} file yet. It is made on the Shipment page, tab {formview.tab_of(doc_type)}."
                if sid else "Save the shipment first (or pick a saved one above).")
    for d in found:
        view = shipments.get_view(user, sid)
        st.write(f"**{view.buyer_name}: {view.commodity}: {d.name}**, {d.label} ({d.status})")
        if d.has_pdf and (auth.can(user, "fetch_any") or auth.can(user, "fetch_own")):
            for col, fmt, label in zip(st.columns(2), ("pdf", "docx"), ("PDF", "Word")):
                fname, data, mime = documents.get_file(user, d.id, fmt)
                col.download_button(f"Download {label}", data, file_name=fname, mime=mime,
                                    key=f"form_{fmt}_{d.id}", width="stretch")


with side:
    if picked == ALL:
        st.subheader("Summary")
        table(assistant.summary(state))
    else:
        st.subheader(formview.DOC_NAMES[picked])
        sid = saved_shipment()
        table(formview.form_rows(user, picked, state, sid))
        files(sid, picked)

    def change() -> None:
        label = st.session_state["edit_pick"]
        if label:
            field = next(f for f in assistant.FIELDS if f.label == label)
            send("change " + field.aliases[0])
            st.session_state["edit_pick"] = None

    answered = [f.label for f in assistant.FIELDS if f.name in state["values"]]
    st.selectbox("Change an answer", answered, index=None, key="edit_pick", on_change=change,
                 placeholder="Pick a detail to change")
    if state["shipment_id"]:
        if label := assistant.draft_button(state):
            st.button(label, key="chat_drafts", type="primary", on_click=drafts)
        st.button("Open the shipment", key="chat_open", on_click=open_shipment)
    if not history:
        st.button("Start a new chat", key="chat_restart", on_click=restart)
