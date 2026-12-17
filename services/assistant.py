"""The chat assistant: collects shipment inputs one question at a time, lets the user change any answer at
any moment, reviews everything, then saves through services/shipments.

The conversation state is a plain dict (the page keeps it in session_state). Understanding a message:
strict built-in patterns first, then the local LLM for free-form sentences. Either way the result is only
a proposal; every value passes the validators below, and nothing is saved until the user says so."""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from services import calc, documents, iso6346, llm, masters, shipments, workflow
from services.auth import CurrentUser, PermissionDenied, require_permission
from services.errors import ValidationError, WorkflowError


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    question: str
    help: str
    aliases: tuple[str, ...]
    default: str = ""


FIELDS = (
    Field("buyer", "Buyer", "Who is the buyer?", "The company buying the goods.",
          ("buyer", "customer", "company")),
    Field("commodity", "Commodity", "What goods are you selling?", "The material, e.g. steel scrap.",
          ("commodity", "goods", "material", "product", "item")),
    Field("quantity_mt", "Quantity (MT)", "How many tons (MT)?", "Contract quantity in metric tons.",
          ("quantity", "qty", "tons", "tonnage", "weight")),
    Field("unit_price", "Unit price (USD/MT)", "What is the price in USD per ton?", "Price for one metric ton.",
          ("unit price", "price", "rate")),
    Field("tolerance_pct", "Tolerance (%)", "What tolerance (%) is allowed on the quantity?",
          "How much more or less than the quantity is acceptable, e.g. 10.", ("tolerance",), "10"),
    Field("incoterm", "Incoterm", "Which delivery term (incoterm)?",
          "Where the seller's responsibility ends, e.g. EX-YARD, FOB, CIF.",
          ("incoterm", "delivery term", "delivery terms"), "EX-YARD"),
    Field("advance_pct", "Advance payment (%)", "What percentage is paid in advance?",
          "The part the buyer pays before loading, e.g. 100.", ("advance", "advance payment", "payment"), "100"),
    Field("packing", "Packing", "Is the cargo Loose or in Bags?", "Loose, or packed in bags.",
          ("packing", "package"), "Loose"),
    Field("container_size", "Container size (ft)", "Which container size: 20 or 40 feet?", "20 ft or 40 ft.",
          ("container size", "size"), "20"),
    Field("contract_date", "Contract date", "What is the contract date? (for example 12.10.2026, or 'today')",
          "The date printed on the Sales Contract.", ("contract date", "date"), "today"),
)
BY_NAME = {f.name: f for f in FIELDS}
INCOTERMS = ("EX-YARD", "EXW", "FOB", "CFR", "CIF", "DAP", "FCA", "CPT")

CONTAINER_HELP = ("Type a container as: number, seal, gross kg, net kg. Example: "
                  "BMOU2252750, SWEN 09052, 26300, 26300. Type 'done' when finished, or 'skip' to add them later.")


def new_state() -> dict:
    return {"values": {}, "containers": [], "containers_done": False, "editing": None,
            "shipment_id": None, "confirm_reset": False,
            "step": None, "info": {}, "booking": None, "booking_skipped": False, "loading_done": False}


# ---- validation ---------------------------------------------------------------------------------

def _number(text: str, label: str, low: str, high: str) -> str:
    t = re.sub(r"(?i)usd|\$|%|,|mt\b|m/?tons?\b|metric tons?|tons?\b|percent|per ton", "", str(text)).strip()
    try:
        d = Decimal(t)
    except InvalidOperation:
        raise ValidationError(f"{label}: I need a number, not '{text}'.") from None
    if not Decimal(low) <= d <= Decimal(high):
        raise ValidationError(f"{label} must be between {low} and {high}.")
    return format(d.normalize(), "f")


def _date(text: str) -> str:
    t = str(text).strip().lower()
    if t == "today":
        return date.today().isoformat()
    for f in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(t, f).date().isoformat()
        except ValueError:
            pass
    raise ValidationError("I did not understand that date. Use for example 12.10.2026 or 'today'.")


def _pick(text: str, options: list[str], what: str) -> str:
    """Match typed text to one master record; never guess between two."""
    def key(s: str) -> str:
        return re.sub(r"[^a-z0-9]", "", s.lower())
    options = list(dict.fromkeys(options))          # one name saved twice is still one choice
    t = key(text)
    exact = [o for o in options if key(o) == t]
    partial = exact or [o for o in options if len(t) >= 3 and (t in key(o) or key(o) in t)]
    if not partial:
        close = difflib.get_close_matches(t, [key(o) for o in options], n=1, cutoff=0.75)
        partial = [o for o in options if close and key(o) == close[0]]
    if len(partial) == 1:
        return partial[0]
    known = ", ".join(options) or "none yet"
    raise ValidationError(f"I don't know that {what}. Available: {known}. New ones are added on the Admin page.")


def validate(user: CurrentUser, name: str, raw: str) -> str:
    raw = str(raw).strip().rstrip(".")
    if not raw:
        raise ValidationError(f"Please give a value for {BY_NAME[name].label}.")
    if name == "buyer":
        return _pick(raw, [b.name for b in masters.list_buyers(user)], "buyer")
    if name == "commodity":
        return _pick(raw, [c.description for c in masters.list_commodities(user)], "commodity")
    if name == "quantity_mt":
        return _number(raw, "Quantity", "0.001", "100000")
    if name == "unit_price":
        return _number(raw, "Price", "0.01", "1000000")
    if name == "tolerance_pct":
        return _number(raw, "Tolerance", "0", "100")
    if name == "advance_pct":
        return "100" if raw.lower() in ("full", "full advance") else _number(raw, "Advance", "1", "100")
    if name == "incoterm":
        t = raw.upper().replace(" ", "-").replace("EXYARD", "EX-YARD")
        if t not in INCOTERMS:
            raise ValidationError("Delivery term must be one of: " + ", ".join(INCOTERMS))
        return t
    if name == "packing":
        t = raw.lower()
        if t in ("loose", "in loose", "loose packing"):
            return "Loose"
        if t in ("bags", "bag", "in bags", "bags packing"):
            return "Bags"
        raise ValidationError("Packing must be Loose or Bags.")
    if name == "container_size":
        t = raw.lower().replace("twenty", "20").replace("forty", "40")
        m = re.fullmatch(r"(20|40)\s*(ft|feet|foot|')?", t)
        if not m:
            raise ValidationError("Container size must be 20 or 40.")
        return m.group(1)
    return _date(raw)


# ---- what to ask next ---------------------------------------------------------------------------

def current_field(state: dict) -> str | None:
    """A field being changed comes first; otherwise the first unanswered one. This is what lets the
    user jump to any answer and then carry on where they were."""
    if state["editing"]:
        return state["editing"]
    return next((f.name for f in FIELDS if f.name not in state["values"]), None)


INVOICE_STAGES = ("booking", "loading", "ready", "done")      # after the Sales Contract is confirmed
BOOKING_LABELS = {"booking_ref": "Booking ref", "vessel": "Vessel", "voyage": "Voyage", "etd": "ETD",
                  "port_of_loading": "Port of loading", "port_of_discharge": "Port of discharge",
                  "final_destination": "Final destination", "booking_count": "Containers booked",
                  "booking_size": "Container size (ft)", "weight_limit_kg": "Weight limit per container (kg)",
                  "booking_date": "Booking date", "job_no": "Job no.", "carrier_ref": "Carrier ref",
                  "eta": "ETA", "cut_off": "Cut-off", "booking_issue_date": "Issue date"}
BOOKING_DATES = ("etd", "eta", "cut_off", "booking_date", "booking_issue_date")


def stage(state: dict) -> str:
    if current_field(state):
        return "details"
    if state["shipment_id"]:
        step = state.get("step")
        return step if step in INVOICE_STAGES else "saved"
    return "review" if state["containers_done"] else "containers"


def question(state: dict) -> str:
    s = stage(state)
    if s == "details":
        return BY_NAME[current_field(state)].question
    if s == "containers":
        n = len(state["containers"])
        return (f"{n} container(s) added. Add another, or type 'done'." if n
                else "Now the containers. " + CONTAINER_HELP)
    if s == "review":
        return ("Please check the summary. Is everything correct? Type 'save' to create the shipment, "
                "or tell me what to change (for example 'change price').")
    return _invoice_question(state, s)


def _invoice_question(state: dict, s: str) -> str:
    info, n = state.get("info") or {}, len(state["containers"])
    if s == "booking":
        if state.get("booking"):
            return "Check these values. Type 'apply' to use them, or upload another PDF."
        return ("The Sales Contract is confirmed. Next are the Commercial Invoice and the Packing List. "
                "Please upload the booking confirmation PDF from the shipping line (use the upload box). "
                "If you do not have it yet, type 'skip'.")
    if s == "loading":
        count = info.get("count")
        head = f"{n} of {count} containers added." if count else f"{n} containers added."
        more = (" Add the next one: number, seal, gross kg, net kg. Example: "
                "BMOU2252750, SWEN 09052, 26300, 26300." if not count or n < int(count) else "")
        return head + more + ("" if not n else " Type 'done' when finished.")
    if s == "ready":
        made = "Drafts are made. Open the shipment to check, submit and confirm them." \
            if info.get("invoice_state") in ("draft", "checked") else \
            "Click 'Make Commercial Invoice and Packing List' (or type 'make drafts')."
        return _totals_text(info) + "\n\n" + made
    if s == "done":
        return ("The Commercial Invoice and Packing List are confirmed. The next documents are on the Documents "
                "page, tab 3 and tab 4.")
    if state.get("step") == "contract":
        return ("The shipment is saved. You can still change a contract detail, or type 'new' to start another. "
                "To continue with the Commercial Invoice and Packing List, first open the shipment and confirm the "
                "Sales Contract and Proforma Invoice. Then come back to this chat.")
    return "The shipment is saved. You can still change a contract detail, or type 'new' to start another."


def _totals_text(info: dict) -> str:
    try:
        qty, tol, net = Decimal(info["qty_kg"]), Decimal(info["tol"]), Decimal(info["net_kg"])
    except (KeyError, InvalidOperation):
        return ""
    lo, hi = calc.tolerance_range_kg(qty, tol)
    ok = lo <= net <= hi
    return (f"Total net weight: {net / 1000:,.3f} MT. The contract ({qty / 1000:,.3f} MT +/- {tol:f}%) allows "
            f"{lo / 1000:,.3f} to {hi / 1000:,.3f} MT: " + ("OK." if ok else
            "OUTSIDE this range, so the documents cannot be confirmed until a weight or the quantity is fixed."))


def suggestions(user: CurrentUser, state: dict) -> list[str]:
    """Quick-reply buttons for the current question."""
    s = stage(state)
    if s == "containers":
        return ["done"] if state["containers"] else ["skip"]
    if s == "review":
        return ["save", "start over"]
    if s == "booking":
        return ["apply"] if state.get("booking") else ["skip"]
    if s == "loading":
        return ["done"] if state["containers"] else []
    if s == "ready":
        return ["make drafts"] if (state.get("info") or {}).get("invoice_state") not in ("draft", "checked") else []
    if s == "saved":
        return ["new"]
    f = BY_NAME[current_field(state)]
    if f.name == "buyer":
        return list(dict.fromkeys(b.name for b in masters.list_buyers(user)))[:6]
    if f.name == "commodity":
        return list(dict.fromkeys(c.description for c in masters.list_commodities(user)))[:6]
    if f.name == "packing":
        return ["Loose", "Bags"]
    if f.name == "container_size":
        return ["20", "40"]
    return [f.default] if f.default else []


def summary(state: dict) -> list[tuple[str, str]]:
    v = state["values"]
    out = [(f.label, v.get(f.name, "-")) for f in FIELDS]
    if "quantity_mt" in v and "unit_price" in v:
        out.append(("Contract value (USD)", f"{Decimal(v['quantity_mt']) * Decimal(v['unit_price']):,.2f}"))
    info = state.get("info") or {}
    for label, key in (("Vessel / voyage", "vessel"), ("ETD", "etd"), ("Ports", "ports"),
                       ("Containers booked", "count"), ("Weight limit per container (kg)", "limit")):
        if info.get(key):
            out.append((label, str(info[key])))
    for i, c in enumerate(state["containers"], 1):
        out.append((f"Container {i}", f"{c['container_no']}  seal {c['seal_no']}  "
                                      f"gross {c['gross_kg']} kg  net {c['net_kg']} kg"))
    return out


# ---- understanding a message --------------------------------------------------------------------

def _field_for(words: str) -> str | None:
    words = words.strip().lower()
    return next((f.name for f in FIELDS if words in f.aliases), None)


_COMMANDS = {
    "show": r"(show|summary|list|review)( me)?( (the )?(summary|details|everything|all))?",
    "save": r"(yes|y|ok|okay|save|confirm|correct|all correct|yes save( it)?|save it|apply|apply it|use them)",
    "drafts": r"(make |generate )?(the )?drafts?",
    "reset": r"(start over|restart|reset|new|cancel)",
    "done": r"(done|no more|finish(ed)?)",
    "skip": r"(skip|later)",
    "back": r"(back|go back|previous)",
}
_ALIASES = "|".join(sorted((a for f in FIELDS for a in f.aliases), key=len, reverse=True))


def _rules(message: str, state: dict) -> dict | None:
    """Only whole-message patterns that cannot be misread. Everything else goes to the LLM."""
    m = message.strip().rstrip(".!").strip()
    low = m.lower()
    for action, rx in _COMMANDS.items():
        if re.fullmatch(rx, low):
            return {"action": action}
    if re.fullmatch(r"(help|what\??|what do you mean\??)", low):
        return {"action": "help", "field": current_field(state)}
    if hit := re.fullmatch(rf"what(?:'?s| is)(?: a| an| the)? ({_ALIASES})\??", low):
        return {"action": "help", "field": _field_for(hit.group(1))}
    lead = r"(?:(?:no|sorry|wait|actually)[, ]+)?(?:(?:i )?(?:want|need) to |please |pls )?"
    if hit := re.fullmatch(rf"{lead}(?:change|edit|correct|update|fix) (?:the |my )?({_ALIASES})"
                           rf"(?:(?:\s+to\s+|\s+as\s+|\s*[=:]\s*)(.+))?", low):
        value = m[hit.start(2):] if hit.group(2) else ""
        return {"action": "set", "changes": [(_field_for(hit.group(1)), value)]}
    if hit := re.fullmatch(rf"(?:the )?({_ALIASES})\s*(?:\bis\b|=|:)\s*(.+)", low):
        return {"action": "set", "changes": [(_field_for(hit.group(1)), m[hit.start(2):])]}
    return None


_SCHEMA = {"type": "object", "properties": {
    "action": {"type": "string", "enum": ["set", "show", "confirm", "cancel", "help", "unknown"]},
    "changes": {"type": "array", "items": {"type": "object", "properties": {
        "field": {"type": "string", "enum": list(BY_NAME)}, "value": {"type": "string"}},
        "required": ["field", "value"]}}}, "required": ["action", "changes"]}

_SYSTEM = """You read one message from a user filling an export shipment form and reply with JSON only.
Fields: buyer (company name), commodity (the goods), quantity_mt (tons), unit_price (USD per ton), tolerance_pct, incoterm, advance_pct (percent paid in advance), packing (Loose or Bags), container_size (20 or 40), contract_date (YYYY-MM-DD).
action: set = the user gives or changes values; show = wants to see the details; confirm = says it is all correct / save it; cancel = stop or start over; help = asks what something means; unknown = anything else.
If the message only answers the current question, put it in the current field. If the user wants to change another field, use that field. Never invent a value. If the user wants to change a field but gives no new value, give it an empty value."""


def _grounded(name: str, value: str, message: str) -> bool:
    """Reject values the model made up: a number must be in the message, a name must overlap it."""
    low = message.lower().replace(",", "")
    if not value:
        return True
    if name in ("quantity_mt", "unit_price", "tolerance_pct", "advance_pct", "container_size"):
        if name == "advance_pct" and re.search(r"\b(full|fully|hundred)\b", low):
            return True
        if name == "container_size" and re.search(r"twenty|forty", low):
            return True
        said = {Decimal(n) for n in re.findall(r"\d+(?:\.\d+)?", low)}
        found = re.search(r"\d+(?:\.\d+)?", value.replace(",", ""))
        return bool(found) and Decimal(found.group()) in said
    if name == "contract_date":
        return bool(re.search(r"\d|today", low))
    words = re.findall(r"[a-z0-9]{3,}", value.lower())
    return any(w[:4] in low for w in words)


def _ask_llm(message: str, state: dict) -> dict | None:
    out = llm.chat_json(_SYSTEM, f"Current question field: {current_field(state) or 'none'}\n"
                                 f"User message: {message}", _SCHEMA)
    if not out:
        return None
    changes = []
    for c in out.get("changes") or []:
        name, value = c.get("field"), str(c.get("value", "")).strip()
        if name in BY_NAME and _grounded(name, value, message):
            changes.append((name, value))
    if changes:
        return {"action": "set", "changes": changes}
    if out.get("action") == "help":
        return {"action": "help", "field": current_field(state)}
    # the model may not save or wipe anything by itself: those need the exact words
    return {"action": "show"} if out.get("action") == "show" else None


def _container(message: str) -> dict | None:
    parts = [p.strip() for p in re.split(r"[,;\n]+", message) if p.strip()]
    if not parts or not re.match(r"(?i)^[A-Z]{4}\s?\d{6,7}", parts[0]):
        return None
    if len(parts) != 4:
        raise ValidationError(CONTAINER_HELP)
    no = iso6346.normalise(parts[0])
    if not iso6346.is_valid(no):
        raise ValidationError(f"'{parts[0]}' is not a valid container number. Please check it.")
    gross = _number(parts[2].lower().replace("kg", ""), "Gross weight", "1", "100000")
    net = _number(parts[3].lower().replace("kg", ""), "Net weight", "1", "100000")
    if Decimal(net) > Decimal(gross):
        raise ValidationError("Net weight cannot be more than gross weight.")
    return {"container_no": no, "seal_no": parts[1], "gross_kg": gross, "net_kg": net}


def _payment_terms(v: dict, value: Decimal) -> str:
    """The client's own payment sentence (from the sample contract), with this shipment's figures."""
    amount = calc.money(value * Decimal(v["advance_pct"]) / 100)
    return (f"Buyer shall pay {v['advance_pct']}% payment (Being USD {amount:,.2f}) of the total contract value "
            f"before Loading/shipment.")


def _contract_args(user: CurrentUser, v: dict) -> dict:
    qty_kg = calc.mt_to_kg(v["quantity_mt"])
    value = calc.contract_value(qty_kg, Decimal(v["unit_price"]))
    return dict(
        buyer_id=next(b.id for b in masters.list_buyers(user) if b.name == v["buyer"]),
        commodity_id=next(c.id for c in masters.list_commodities(user) if c.description == v["commodity"]),
        quantity_kg=qty_kg, unit_price=v["unit_price"], tolerance_pct=v["tolerance_pct"], incoterm=v["incoterm"],
        advance_pct=v["advance_pct"], packing=v["packing"], container_size=v["container_size"],
        sc_date=date.fromisoformat(v["contract_date"]), payment_terms=_payment_terms(v, value))


def _save(user: CurrentUser, state: dict) -> str:
    require_permission(user, "start_shipment")
    sid = shipments.create_shipment(user, **_contract_args(user, state["values"]))
    state["shipment_id"] = sid
    for c in state["containers"]:
        shipments.save_container(user, sid, size=state["values"]["container_size"], **c)
    return (f"Saved as shipment #{sid}. Use the button to make the draft Sales Contract and Proforma "
            f"Invoice. Official numbers are given only when a Manager confirms.")


def make_drafts(user: CurrentUser, state: dict) -> str:
    invoice = state.get("step") in INVOICE_STAGES
    try:
        documents.generate_step(user, state["shipment_id"], "invoice" if invoice else "contract")
    except (PermissionDenied, ValidationError, WorkflowError, LookupError) as e:
        return str(e)
    refresh(user, state)
    if invoice:
        return ("Draft Commercial Invoice and Packing List are ready. Open the shipment (Documents, tab 2) to "
                "check them, then Submit for confirmation. A Manager confirms.")
    return "Draft Sales Contract and Proforma Invoice are ready. Open the shipment to check and confirm them."


def draft_button(state: dict) -> str | None:
    """The label of the button that makes the next drafts, or None when none can be made now."""
    if not state["shipment_id"]:
        return None
    step = state.get("step")
    if step in (None, "contract"):
        return "Make draft Contract and Proforma"
    return "Make Commercial Invoice and Packing List" if step == "ready" else None


def wants_pdf(state: dict) -> bool:
    return bool(state["shipment_id"]) and state.get("step") in ("booking", "loading", "ready")


def read_booking(user: CurrentUser, state: dict, filename: str, data: bytes) -> str:
    """Read an uploaded booking PDF and show what it says. Nothing is saved until the user types 'apply'."""
    if not wants_pdf(state):
        return "I do not need a booking PDF now."
    try:
        found = shipments.propose_booking(user, state["shipment_id"], filename, data)
    except (PermissionDenied, ValidationError, WorkflowError, LookupError) as e:
        return str(e)
    fields = {k: (v.isoformat() if isinstance(v, date) else str(v)) for k, v in found["fields"].items()}
    state["booking"] = {"fields": fields, "file_id": found["file_id"]}
    old = {r["field"]: r["before"] for r in found["rows"]}
    lines = [f"- **{BOOKING_LABELS[k]}**: {v}" + (f" (now: {old[k]})" if old.get(k) and old[k] != v else "")
             for k, v in fields.items() if k in BOOKING_LABELS]
    missing = [BOOKING_LABELS.get(k, k) for k in found["missing"]]
    note = f"\n\nI could not find: {', '.join(missing)}. Please check the PDF." if missing else ""
    if not fields:
        state["booking"] = None
        return "I could not read any booking details from this PDF. Try another file, or type 'skip'."
    return f"I read **{filename}**:\n\n" + "\n".join(lines) + note


def _apply_booking(user: CurrentUser, state: dict) -> str:
    box = state["booking"]
    fields = {k: (date.fromisoformat(v) if k in BOOKING_DATES else v) for k, v in box["fields"].items()}
    shipments.apply_booking(user, state["shipment_id"], fields, box["file_id"])
    state["booking"] = None
    refresh(user, state)
    return "Booking details are saved."


def _add_container(user: CurrentUser, state: dict, box: dict) -> str:
    info = state.get("info") or {}
    shipments.save_container(user, state["shipment_id"], size=info.get("size") or "20", **box)
    state["loading_done"] = False
    refresh(user, state)
    warn = ""
    try:
        if info.get("limit") and Decimal(box["gross_kg"]) > Decimal(info["limit"]):
            warn = f" Note: the gross weight is above the booking limit of {info['limit']} kg."
    except InvalidOperation:
        pass
    return f"Added {box['container_no']}.{warn}"


def _remove_container(user: CurrentUser, state: dict, n: int) -> str:
    view = shipments.get_view(user, state["shipment_id"])
    if not 1 <= n <= len(view.containers):
        raise ValidationError(f"There is no container {n}.")
    gone = view.containers[n - 1]
    shipments.delete_container(user, state["shipment_id"], gone.id)
    state["loading_done"] = False
    refresh(user, state)
    return f"Removed {gone.container_no}."


def _apply(user: CurrentUser, state: dict, changes: list[tuple[str, str]]) -> str:
    done, problems = [], []
    for name, raw in changes:
        if not raw:                                  # "change price" with no value: ask for it
            state["editing"] = name
            continue
        try:
            value = validate(user, name, raw)
        except ValidationError as e:
            problems.append(str(e))
            state["editing"] = name
            continue
        old = state["values"].get(name)
        if state["shipment_id"] and value != old:    # already saved: write through (refused if confirmed)
            try:
                args = _contract_args(user, {**state["values"], name: value})
                if _custom_terms(user, state):
                    args.pop("payment_terms")
                shipments.update_contract(user, state["shipment_id"], **args)
            except (PermissionDenied, ValidationError, WorkflowError) as e:
                problems.append(str(e))
                state["editing"] = None
                continue
        state["values"][name] = value
        if state["editing"] == name:
            state["editing"] = None
        done.append(f"{BY_NAME[name].label}: {value}" + (f" (was {old})" if old and old != value else ""))
    lines = (["Noted. " + "; ".join(done) + "."] if done else []) + problems
    if done and state["shipment_id"] and documents.list_documents(user, state["shipment_id"]):
        lines.append("Press 'Make draft Contract and Proforma' again to update those documents.")
    return "\n\n".join(lines)


def _plain(d: Decimal) -> str:
    return format(Decimal(d).normalize(), "f")


def refresh(user: CurrentUser, state: dict) -> None:
    """Bring a (possibly old) chat up to date. A saved shipment may have been edited on the Documents page,
    so its values win over what the chat remembers. An unsaved chat forgets deleted buyers or goods."""
    values = state["values"]
    if state["shipment_id"]:
        try:
            v = shipments.get_view(user, state["shipment_id"])
        except (PermissionDenied, LookupError):
            return
        values.update(buyer=v.buyer_name, commodity=v.commodity, quantity_mt=_plain(calc.kg_to_mt(v.quantity_kg)),
                      unit_price=_plain(v.unit_price), tolerance_pct=_plain(v.tolerance_pct), incoterm=v.incoterm,
                      packing=v.packing, container_size=v.container_size)
        if v.advance_pct is not None:
            values["advance_pct"] = _plain(v.advance_pct)
        if v.sc_date:
            values["contract_date"] = v.sc_date.isoformat()
        state["containers"] = [{"container_no": c.container_no, "seal_no": c.seal_no, "gross_kg": _plain(c.gross_kg),
                                "net_kg": _plain(c.net_kg)} for c in v.containers]
        _track_steps(user, state, v)
        return
    if "buyer" in values and values["buyer"] not in [b.name for b in masters.list_buyers(user)]:
        del values["buyer"]
    if "commodity" in values and values["commodity"] not in [c.description for c in masters.list_commodities(user)]:
        del values["commodity"]


def _track_steps(user: CurrentUser, state: dict, v) -> None:
    """Where this shipment is: contract not confirmed yet, or booking, loading, ready for the invoice, done."""
    try:
        steps = workflow.step_statuses(user, v.id)
    except (PermissionDenied, LookupError):
        return
    n = len(v.containers)
    if steps[0].state != "confirmed":
        state["step"] = "contract"
    elif steps[1].state == "confirmed":
        state["step"] = "done"
    elif v.booking_count is None and not state.get("booking_skipped"):
        state["step"] = "booking"
    elif n and (state.get("loading_done") or (v.booking_count is not None and n >= v.booking_count)):
        state["step"] = "ready"
    else:
        state["step"] = "loading"
    net = sum((c.net_kg for c in v.containers), Decimal("0"))
    state["info"] = {
        "count": str(v.booking_count or ""), "size": v.booking_size or v.container_size,
        "vessel": " / ".join(x for x in (v.vessel, v.voyage) if x), "etd": str(v.etd or ""),
        "ports": " to ".join(x for x in (v.port_of_loading, v.port_of_discharge) if x),
        "limit": _plain(v.weight_limit_kg) if v.weight_limit_kg else "",
        "qty_kg": _plain(v.quantity_kg), "tol": _plain(v.tolerance_pct), "net_kg": _plain(net),
        "invoice_state": steps[1].state}


def _custom_terms(user: CurrentUser, state: dict) -> bool:
    """True if someone typed their own payment sentence on the Documents page: never overwrite that."""
    v = state["values"]
    value = calc.contract_value(calc.mt_to_kg(v["quantity_mt"]), Decimal(v["unit_price"]))
    return shipments.get_view(user, state["shipment_id"]).payment_terms != _payment_terms(v, value)


def handle(user: CurrentUser, state: dict, message: str) -> str:
    """One user turn: update `state`, return the reply (which ends with the next question)."""
    refresh(user, state)
    message = (message or "").strip()[:500]
    if not message:
        return question(state)
    pending_reset, state["confirm_reset"] = state["confirm_reset"], False
    if pending_reset and message.lower().rstrip(".!") in ("yes", "y"):
        state.clear()
        state.update(new_state())
        return "Started again.\n\n" + question(state)
    try:
        intent = _rules(message, state)
        if intent is None and stage(state) in ("loading", "ready") and (box := _container(message)):
            if any(c["container_no"] == box["container_no"] for c in state["containers"]):
                raise ValidationError(f"{box['container_no']} is already in the list.")
            reply = _add_container(user, state, box)
            return f"{reply}\n\n{question(state)}"
        if intent is None and stage(state) == "containers" and (box := _container(message)):
            if any(c["container_no"] == box["container_no"] for c in state["containers"]):
                raise ValidationError(f"{box['container_no']} is already in the list.")
            state["containers"].append(box)
            return f"Added {box['container_no']}.\n\n{question(state)}"
        if intent is None and (hit := re.fullmatch(r"(?i)(remove|delete) container (\d+)", message)):
            n = int(hit.group(2))
            if state["shipment_id"] and stage(state) in ("loading", "ready"):
                return f"{_remove_container(user, state, n)}\n\n{question(state)}"
            if state["shipment_id"]:
                raise ValidationError("Open the shipment page to change saved containers.")
            if not 1 <= n <= len(state["containers"]):
                raise ValidationError(f"There is no container {n}.")
            gone = state["containers"].pop(n - 1)
            state["containers_done"] = False
            return f"Removed {gone['container_no']}.\n\n{question(state)}"
        if intent is None and (cur := current_field(state)):
            # a sentence (or a name with numbers in it) may carry several values: let the model read it first
            sentence = len(message.split()) > 4 or (cur in ("buyer", "commodity") and re.search(r"\d", message))
            if sentence:
                intent = _ask_llm(message, state)
            if intent is None:
                try:                                 # a direct answer to the question just asked
                    intent = {"action": "set", "changes": [(cur, validate(user, cur, message))]}
                except ValidationError as e:
                    intent = None if sentence else _ask_llm(message, state)
                    if intent is None:
                        return f"{e}\n\n{question(state)}"
        if intent is None:
            intent = _ask_llm(message, state) or {"action": "unknown"}

        action = intent["action"]
        if action == "set":
            reply = _apply(user, state, intent["changes"])
        elif action == "show":
            reply = "Here is what I have:\n\n" + "\n".join(f"- **{k}**: {v}" for k, v in summary(state))
        elif action == "help":
            f = BY_NAME.get(intent.get("field") or "")
            reply = f"{f.label}: {f.help}" if f else CONTAINER_HELP
        elif action == "back":
            names = [f.name for f in FIELDS]
            cur = current_field(state)
            earlier = [n for n in names[:names.index(cur) if cur else len(names)] if n in state["values"]]
            state["editing"] = earlier[-1] if earlier else None
            reply = "Going back." if earlier else "This is the first question."
        elif action == "reset":
            if state["shipment_id"]:
                state.clear()
                state.update(new_state())
                reply = "Starting a new shipment."
            else:
                state["confirm_reset"] = True
                return "This clears everything you typed. Type 'yes' to start over, or just carry on."
        elif action == "save" and stage(state) == "booking" and state.get("booking"):
            reply = _apply_booking(user, state)
        elif action == "skip" and stage(state) == "booking":
            state["booking"], state["booking_skipped"] = None, True
            refresh(user, state)
            reply = "No booking PDF for now. You can still add the containers here."
        elif action == "done" and stage(state) == "loading":
            if not state["containers"]:
                raise ValidationError("Please add at least one container first.")
            state["loading_done"] = True
            refresh(user, state)
            reply = ""
        elif action == "drafts" and stage(state) == "ready":
            reply = make_drafts(user, state)
        elif action in ("done", "skip") and stage(state) == "containers":
            state["containers_done"] = True
            reply = "" if state["containers"] else "No containers for now; add them later on the Shipment page."
        elif action == "save" and stage(state) == "review":
            reply = _save(user, state)
        elif action == "save" and state["editing"]:
            state["editing"] = None                  # "ok" while editing: keep the old value
            reply = "Kept as it was."
        else:
            reply = "Sorry, I did not understand that."
            if state["shipment_id"]:
                reply += (f" This chat is already saved as shipment #{state['shipment_id']}. To make another "
                          "one, click 'Start a new chat'.")
    except (ValidationError, WorkflowError, PermissionDenied) as e:
        reply = str(e)
    return f"{reply}\n\n{question(state)}".strip()
