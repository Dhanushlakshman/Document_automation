"""Export Document Automation POC: login and home. Thin page: calls services only."""
import streamlit as st

from services import auth
import ui_common as ui

st.set_page_config(page_title="Export Docs POC", page_icon=":material/description:", layout="wide")

DEMO_ACCOUNTS = [
    ("Clerk", "clerk@firstrecycling.example", "clerk-demo-123"),
    ("Manager", "manager@firstrecycling.example", "manager-demo-123"),
    ("Owner", "owner@firstrecycling.example", "owner-demo-123"),
]


def _sign_in() -> None:
    email = st.session_state.get("login_email", "")
    password = st.session_state.get("login_password", "")
    user = auth.sign_in(email, password)
    if user is None:
        st.session_state["login_error"] = "Invalid email or password."
    else:
        st.session_state.pop("login_error", None)
        ui.login(user)


def login_view() -> None:
    st.title("Export Document Automation")
    st.caption("First Recycling Industries Pte Ltd: POC (seeded demo data only)")
    st.warning("Public demo: use synthetic test data only. Do not upload real customer or shipping documents.")
    with st.form("login"):
        st.text_input("Email", key="login_email")
        st.text_input("Password", type="password", key="login_password")
        st.form_submit_button("Sign in", on_click=_sign_in)
    if err := st.session_state.get("login_error"):
        st.error(err)
    with st.expander("Demo accounts"):
        for role, mail, pw in DEMO_ACCOUNTS:
            st.code(f"{role}: {mail} / {pw}", language=None)


def home_view() -> None:
    user = ui.current_user()
    ui.sidebar_user(user)
    st.title(f"Welcome, {user.full_name}")
    st.success(f"Signed in as {user.full_name} ({user.role})")
    if auth.can(user, "start_shipment"):
        st.page_link("pages/0_Assistant.py", label="**Start a new shipment** (answer questions in a chat)",
                     icon=":material/chat:")
    st.page_link("pages/3_Shipment.py", label="**Make and download documents**", icon=":material/description:")
    st.page_link("pages/1_Dashboard.py", label="**See all shipments and totals**", icon=":material/dashboard:")

    st.subheader("How it works")
    st.markdown(
        "1. **New shipment**: give the buyer, goods, quantity and price.\n"
        "2. **Documents**: go through the four tabs in order.\n"
        "3. In each tab: **Generate drafts**, check the PDF, then **Submit for confirmation**.\n"
        "4. A Manager or Owner clicks **Confirm and issue numbers**.")
    if not auth.can(user, "confirm"):
        st.info("You prepare the documents. A Manager or Owner gives the final approval.")
    elif not auth.can(user, "enter_data"):
        st.info("You check and approve documents. A Clerk or Manager prepares them.")


def menu() -> list:
    """The left menu, in the order the work is done."""
    user = ui.current_user()
    pages = [st.Page(home_view, title="Home", icon=":material/home:", default=True),
             st.Page("pages/0_Assistant.py", title="New shipment (chat)", icon=":material/chat:"),
             st.Page("pages/3_Shipment.py", title="Documents", icon=":material/description:"),
             st.Page("pages/1_Dashboard.py", title="Dashboard", icon=":material/dashboard:"),
             st.Page("pages/2_Shipments.py", title="All shipments", icon=":material/list:")]
    if auth.can(user, "admin") or auth.can(user, "edit_masters"):
        pages.append(st.Page("pages/5_Admin.py", title="Settings", icon=":material/settings:"))
    return pages


ui.boot()
if ui.current_user() is None:
    st.navigation([st.Page(login_view, title="Sign in")], position="hidden").run()
else:
    st.navigation(menu()).run()
