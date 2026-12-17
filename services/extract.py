"""Rule-based extraction of booking-confirmation fields (regex over the PDF text layer; no LLM).

It only *proposes* values. services/shipments.apply_booking() validates and applies them after the
user has seen the before/after comparison (CLAUDE.md rule 3)."""
from __future__ import annotations

import io
import re
from datetime import datetime
from decimal import Decimal

from services.errors import ValidationError

# field -> (regex with one group, kind)
_PATTERNS: dict[str, tuple[str, str]] = {
    "booking_ref": (r"Booking\s*ref\.?\s*:?\s*([A-Z0-9]+)", "text"),
    "job_no": (r"JOB\s*NO\.?\s*:?\s*([A-Z0-9]+)", "text"),
    "job_date": (r"JOB\s*NO\.?\s*:?\s*[A-Z0-9]+\s*DATE\s*:?\s*(\d{2}/\d{2}/\d{4})", "date"),
    "booking_issue_date": (r"Date\s+of\s+Issue\s*:?\s*(\d{2}/\d{2}/\d{4})", "date"),
    "carrier_ref": (r"Carrier\s*Reference\s*:?\s*([A-Z0-9]+)", "text"),
    "etd": (r"ETD\s*POL\s*:?\s*(\d{2}/\d{2}/\d{4})", "date"),
    "eta": (r"ETA\s*POD\s*:?\s*(\d{2}/\d{2}/\d{4})", "date"),
    "cut_off": (r"CUT\s*OFF\s*:?\s*(\d{2}/\d{2}/\d{4})", "date"),
    "port_of_loading": (r"Port\s+of\s+Loading\s*:?\s*([A-Z][A-Z ]*?)\s+ETA\s*POL", "text"),
    "port_of_discharge": (r"Port\s+of\s+Discharge\s*:?\s*([A-Z][A-Z ]*?)\s*(?:\n|Final)", "text"),
    "final_destination": (r"Final\s+Destination\s*:?\s*([A-Z][A-Z ]*?)\s+ETA\s*POD", "text"),
    "booking_commodity": (r"Commodity\s*:?\s*([^\n]+)", "text"),
}


def _date(s: str):
    return datetime.strptime(s, "%d/%m/%Y").date()


def pdf_text(data: bytes) -> str:
    import pdfplumber
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            return "\n".join((p.extract_text() or "") for p in pdf.pages)
    except Exception as exc:  # corrupt / not a PDF
        raise ValidationError(f"Could not read the PDF: {exc}") from None


def extract_booking(data: bytes) -> dict:
    """Return {"fields": {name: value}, "missing": [names]}. Values are python types (date, int, Decimal, str)."""
    text = pdf_text(data)
    if not text.strip():
        raise ValidationError("The PDF has no text layer (scanned image). Enter the booking details by hand.")
    flat = re.sub(r"[ \t]+", " ", text)
    out: dict = {}
    for name, (rx, kind) in _PATTERNS.items():
        m = re.search(rx, flat, re.I)
        if m:
            raw = m.group(1).strip()
            out[name] = _date(raw) if kind == "date" else raw.upper() if name != "booking_commodity" else raw
    m = re.search(r"Vessel\s*Name\s*/?\s*Voy\.?\s*No\.?\s*:?\s*([^\n/]+?)\s*/\s*([A-Z0-9]+)", flat, re.I)
    if m:
        out["vessel"], out["voyage"] = m.group(1).strip().upper(), m.group(2).strip().upper()
    m = re.search(r"Booking\s*Volume\s*:?\s*(\d+)\s*[xX]\s*(\d+)\s*['’′]?\s*([A-Z]{2})?", flat)
    if m:
        out["booking_count"], out["booking_size"] = int(m.group(1)), m.group(2)
    m = re.search(r"Weight\s*:?\s*(\d+(?:\.\d+)?)\s*Tons?\s*/\s*(\d+)", flat, re.I)
    if m:
        out["weight_limit_kg"] = Decimal(m.group(1)) * 1000
    wanted = ["booking_ref", "vessel", "voyage", "etd", "port_of_loading", "port_of_discharge",
              "booking_count", "booking_size", "weight_limit_kg"]
    return {"fields": out, "missing": [w for w in wanted if w not in out]}
