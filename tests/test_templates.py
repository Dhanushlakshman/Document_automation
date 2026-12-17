"""Stage 3: rendered text equals the client's sample values."""
import io
import sys
import re

import docx
import pytest

from helpers import (CTR_SAMPLE_ROWS, golden_ctx, norm_text, pdf_text, SAMPLES, token_diff, tokens)
from services import render, snapshot

ALL_TYPES = ["SC", "PI", "INV", "PL", "CL", "CTR", "PSIC", "F6", "F9", "COO"]


@pytest.fixture()
def ctx(session):
    return golden_ctx(session)


def rendered(dt, snap):
    return render.docx_text(render.render_docx(dt, snap))


# ---- the client's own Word files: Forms 6, 9 and the COO ------------------------------------------

@pytest.mark.parametrize("dt,sample", [("F6", "08_Form_6_2610-13.docx"), ("F9", "09_Form_9_2610-13.docx"),
                                       ("COO", "10_Certificate_of_Origin_2610-13.docx")])
def test_client_docx_forms_render_exactly_the_sample_text(ctx, dt, sample):
    expected = render.docx_text((SAMPLES / sample).read_bytes())
    assert norm_text(rendered(dt, ctx.docs[dt])) == norm_text(expected)


def test_forms_keep_the_clients_layout_and_wording(ctx):
    """Regulatory wording is untouched: every label cell equals the client's file; only values changed."""
    for dt, sample in [("F6", "08_Form_6_2610-13.docx"), ("F9", "09_Form_9_2610-13.docx")]:
        out = docx.Document(io.BytesIO(render.render_docx(dt, ctx.docs[dt])))
        ref = docx.Document(SAMPLES / sample)
        assert len(out.tables) == len(ref.tables)
        assert [len(t.rows) for t in out.tables] == [len(t.rows) for t in ref.tables]
        to, tr = out.tables[0], ref.tables[0]
        compared = 0
        for i, (ro, rr) in enumerate(zip(to.rows, tr.rows)):
            if i in (31, 32):                    # date / signatory rows carry values in the label columns
                continue
            for co, cr in zip(ro.cells[:4], rr.cells[:4]):
                assert norm_text(co.text) == norm_text(cr.text), (dt, i)
                compared += 1
        assert compared > 100
        # paragraphs outside the tables (titles, rule references, abbreviations list) are identical
        assert [norm_text(p.text) for p in out.paragraphs] == [norm_text(p.text) for p in ref.paragraphs]


def test_forms_change_with_the_data(ctx):
    ctx.docs["F6"]["bl_number"] = "SWNSINKAT26009999"
    ctx.docs["F6"]["total_net_kg"] = "40000.000"
    text = rendered("F6", ctx.docs["F6"])
    assert "SWNSINKAT26009999" in text and "40,000.000 Kgs or 40.000 MT" in text and "40000.000 KGS" in text


# ---- rebuilt from the client's PDFs ---------------------------------------------------------------

def test_packing_list_matches_sample(ctx):
    expected = pdf_text("04_Packing_List.pdf")
    expected = expected.replace("company letter head", "").replace("RE-ROLLABLE", "REROLLABLE")
    # the sample says "company letter head" where ours has the logo and the client's address footer
    expected += ("\nFIRST RECYCLING INDUSTRIES PTE LTD\n15 Tuas South Street 5, Singapore 637570."
                 "\nTel: (65) 6861 4225 Email: ops@firstrecycling.com.sg")
    out = rendered("PL", ctx.docs["PL"])
    assert tokens(out) == tokens(expected), token_diff(expected, out)


def test_packing_list_one_row_per_container(ctx):
    doc = docx.Document(io.BytesIO(render.render_docx("PL", ctx.docs["PL"])))
    rows = [[c.text for c in r.cells] for r in doc.tables[0].rows]
    assert rows[1] == ["BMOU 2252750", "SWEN 09052", "20'", "26.300", "26.300", "1"]
    assert rows[2] == ["KIAU 5083438", "SWEN 09053", "20'", "25.920", "25.920", "1"]
    assert rows[3][3:] == ["52.220", "52.220", "2"] and len(rows) == 4      # loop markers removed


def test_customs_letter_matches_sample_per_container(ctx):
    expected = pdf_text("06_Singapore_Customs_Letter.pdf")
    out = rendered("CL", ctx.docs["CL:BMOU2252750"])
    assert norm_text(out) == norm_text(expected)
    other = rendered("CL", ctx.docs["CL:KIAU5083438"])                       # one letter per container
    assert "KIAU 5083438     SWEN 09053" in other and "BMOU" not in other


def _ctr_snapshot(session):
    c = golden_ctx(session, doc_types=("SC",))
    bags = [{"sn": i, "gross_kg": str(g), "tare_kg": str(t), "net_kg": str(g - t), "packing_type": "Bag"}
            for i, (g, t) in enumerate(CTR_SAMPLE_ROWS, 1)]
    c.data["commodity_description"] = "Aluminium 6061 & 6063"
    c.data["containers"] = [{"container_no": "FCIU4922801", "seal_no": "YMAU939101", "size": "20",
                             "gross_kg": "12039", "net_kg": "12000", "lot_no": "1"}]
    c.data["_bags"] = {"FCIU4922801": bags}
    return snapshot.build_snapshot(c.data, "CTR", "FCIU4922801")


def test_ctr_matches_sample_with_17_bags(session):
    out = rendered("CTR", _ctr_snapshot(session))
    expected = pdf_text("07_Container_CTR_Details.pdf")
    assert tokens(out) == tokens(expected), token_diff(expected, out)
    assert "12039 | 39 | 12000 | 17 Bags" in out


# ---- PSIC draft: Appendix 2-H wording copied; inspector-only fields blank ---------------------------

def test_psic_draft_copies_the_sample_wording_and_leaves_inspector_fields_blank(ctx):
    out = norm_text(rendered("PSIC", ctx.docs["PSIC"]))
    sample = norm_text(pdf_text("05_PSIC_Pre-Shipment_Inspection_Certificate_R-0641.pdf"))
    for sentence in [
        "This Pre-Shipment Inspection Certificate is issued in terms of paragraph 2.54 of Handbook of Procedure "
        "for import of shredded, un-shredded, compressed and loose forms of metallic waste and scrap.",
        "The consignment is actually processed metallic scrap, as per the internationally accepted parameters for "
        "such a classification.",
        "The consignment does not contain any symbol related to ionizing radiation and/or any marking related to "
        "transport of dangerous goods classified as Class 7 as per United Nations classification.",
        "The radiation level of the consignment is within the accepted range and is fit to be exported to India",
        "I/We hereby declare that the particulars and statements made in this certificate are true and correct "
        "and nothing has been concealed or held there from.",
        "*Note 1: Seal Number of the seal affixed by exporting scrap yard",
        "Radiological Detection Equipments (RDEs)/Radiation Survey Meter/ Radio Nuclear Identifier (Spectrometer):",
    ]:
        assert norm_text(sentence) in sample, "test sentence must come from the sample"
        assert norm_text(sentence) in out, f"missing from draft: {sentence}"
    # our data is filled in
    assert "EVERSHINE METALS" in out and "BRJPA7659E" in out and "BMOU2252750" in out and "26.300" in out
    assert "KIAU5083438" in out and "SWEN 09053" in out and "Type of Scrap: Unshredded" in out
    # inspector-only values are NOT invented
    assert "GAMMA SCOUT" not in out and "0.05" not in out and "S. RAMESH" not in out
    assert out.count("______") >= 8


# ---- SC and PI rebuilt from the scans -------------------------------------------------------------

HINDUSTAN = dict(
    exporter_name="FIRST RECYCLING INDUSTRIES PTE LTD", exporter_reg_no="197701152N",
    exporter_address="15 Tuas South Street 5, Singapore 637570", exporter_phone="(65) 6861 4225",
    exporter_email="ops@firstrecycling.com.sg",
    buyer_name="HINDUSTAN METALS", buyer_iec="0407023097", buyer_gst="33AAEFH7588J1ZY",
    buyer_address="D221 CMDA IRON AND STEEL MARKET\nSATHANGADU, MANALI, CHENNAI-600068,\nTAMILNADU, INDIA",
    contract_qty_kg="54000", tolerance_pct="10", currency="USD", incoterm="EX-YARD", packing="Loose",
    container_size="20", shipment_term="Prompt Shipment", sc_date="2026-12-08", doc_date="2026-12-08",
    bank_beneficiary="FIRST RECYCLING INDUSTRIES PTE LTD", bank_name="UNITED OVERSEAS BANK LTD. – MAIN BRANCH",
    bank_address="80 RAFFLES PLACE, UOB PLAZA 1, SINGAPORE 048624.", bank_account="401-900-594-6 (USD)",
    bank_swift="UOVBSGSG",
    remarks_clause="This Contract must be signed and returned to us by fax or email within 2 working days from "
                   "the above contractual date. Otherwise, the contract will be deemed null, and void, seller has "
                   "the right to terminate this contract. No claims or whatsoever can be made by buyer against "
                   "the seller.",
)

SC_SAMPLE = """SALES CONTRACT
M/S. HINDUSTAN METALS CONTRACT NO: SC2026-113
D221 CMDA IRON AND STEEL MARKET S.C.DATE: 08.12.2026
SATHANGADU, MANALI, CHENNAI-600068,
TAMILNADU, INDIA GST-33AAEFH7588J1ZY
IEC- 0407023097
Commodity Silicon Sheets
Quantity 54 M/tons +/- 10 % Allowed - EX-YARD
Unit Price USD 730.00 M/tons - EX-YARD
Contract Value USD 39,420.00 +/-10% Allowed
Packing in Loose. Loaded in 20' Ft Containers.
Shipment Term Prompt Shipment.
Payment Terms Buyer shall pay (Being USD 21,600.00) of the total contract value before Loading/shipment.
Bank Account Beneficiary: FIRST RECYCLING INDUSTRIES PTE LTD Bank: UNITED OVERSEAS BANK LTD. - MAIN BRANCH
Address: 80 RAFFLES PLACE, UOB PLAZA 1, SINGAPORE 048624. Account: 401-900-594-6 (USD) SWIFT: UOVBSGSG
Remarks This Contract must be signed and returned to us by fax or email within 2 working days from the above
contractual date. Otherwise, the contract will be deemed null, and void, seller has the right to terminate this
contract. No claims or whatsoever can be made by buyer against the seller.
FIRST RECYCLING INDUSTRIES PTE LTD AGREED AND ACCEPTED BY
(SELLER) (BUYER) *Kindly sign & return one copy to us.
FIRST RECYCLING INDUSTRIES PTE LTD
15 Tuas South Street 5, Singapore 637570.
Tel: (65) 6861 4225 Email: ops@firstrecycling.com.sg"""

PI_SAMPLE = """PROFORMA INVOICE
M/S. HINDUSTAN METALS NO: PI2026-113
D221 CMDA IRON AND STEEL MARKET DATE: 08.12.2026
SATHANGADU, MANALI, CHENNAI-600068,
TAMILNADU, INDIA GST-33AAEFH7588J1ZY
IEC- 0407023097
Commodity MS STEEL SCRAPS
Quantity 54 M/tons +/- 10 % Allowed - EX-YARD
Unit Price USD 400.00 M/tons - EX-YARD
Contract Value USD 21,600.00 +/-10% Allowed
Payment Terms Buyer shall pay 100% payment (Being USD 21,600.00) of the total contract value before Loading/shipment.
Bank Account Beneficiary: FIRST RECYCLING INDUSTRIES PTE LTD Bank: UNITED OVERSEAS BANK LTD. - MAIN BRANCH
Address: 80 RAFFLES PLACE, UOB PLAZA 1, SINGAPORE 048624. Account: 401-900-594-6 (USD) SWIFT: UOVBSGSG
FIRST RECYCLING INDUSTRIES PTE LTD
(SELLER)
FIRST RECYCLING INDUSTRIES PTE LTD
15 Tuas South Street 5, Singapore 637570.
Tel: (65) 6861 4225 Email: ops@firstrecycling.com.sg"""


def test_sales_contract_matches_the_scan(ctx):
    snap = dict(HINDUSTAN, commodity_description="Silicon Sheets", unit_price="730.00",
                contract_value="39420.00", sc_number="SC2026-113",
                payment_terms="Buyer shall pay (Being USD 21,600.00) of the total contract value before "
                              "Loading/shipment.")
    out = rendered("SC", snap)
    assert tokens(out) == tokens(SC_SAMPLE), token_diff(SC_SAMPLE, out)


def test_proforma_invoice_matches_the_scan(ctx):
    snap = dict(HINDUSTAN, commodity_description="MS STEEL SCRAPS", unit_price="400.00",
                contract_value="21600.00", pi_number="PI2026-113",
                payment_terms="Buyer shall pay 100% payment (Being USD 21,600.00) of the total contract value "
                              "before Loading/shipment.")
    out = rendered("PI", snap)
    assert tokens(out) == tokens(PI_SAMPLE), token_diff(PI_SAMPLE, out)


def test_draft_shows_number_on_confirm_until_issued(ctx):
    snap = dict(ctx.docs["SC"], sc_number="")
    assert "CONTRACT NO:\tNumber on confirm" in rendered("SC", snap)
    assert "CONTRACT NO:\tSC2026-113" in rendered("SC", ctx.docs["SC"])


# ---- our own invoice (client template missing) ----------------------------------------------------

def test_commercial_invoice_uses_actual_weight_and_value(ctx):
    out = norm_text(rendered("INV", ctx.docs["INV"]))
    assert "COMMERCIAL INVOICE" in out and "NO: 2610-13" in out and "DATE: 19.10.2026" in out
    assert "52.220 M/tons" in out and "USD 400.00 M/tons" in out
    assert "USD 20,888.00" in out                                  # 52.220 MT x 400, not the contract value
    assert "7204-4900" in out and "UOVBSGSG" in out


# ---- every template ---------------------------------------------------------------------------------

@pytest.mark.parametrize("dt", ALL_TYPES)
def test_every_document_type_has_a_versioned_template_and_no_tags_leak(ctx, dt, session):
    assert render.template_path(dt).exists() and render.TEMPLATE_VERSIONS[dt] == 1
    if dt == "CTR":
        snap = _ctr_snapshot(session)
    elif dt == "CL":
        snap = ctx.docs["CL:BMOU2252750"]
    else:
        snap = ctx.docs[dt]
    out = rendered(dt, snap)
    assert not re.search(r"\{\{|\}\}|\{%|%\}", out), out
    assert out.strip()


def test_missing_template_is_a_clear_error(ctx):
    with pytest.raises(FileNotFoundError):
        render.render_docx("PL", ctx.docs["PL"], version=99)


def test_same_snapshot_renders_identical_text_every_time(ctx):
    a, b = rendered("PL", ctx.docs["PL"]), rendered("PL", ctx.docs["PL"])
    assert a == b


# ---- PDF ----------------------------------------------------------------------------------------

def test_pdf_output_contains_the_document_text(ctx):
    import pdfplumber
    pdf, engine = render.render_pdf("PL", ctx.docs["PL"])
    assert pdf[:5] == b"%PDF-" and engine in ("libreoffice", "word", "reportlab-fallback")
    with pdfplumber.open(io.BytesIO(pdf)) as p:
        text = " ".join(pg.extract_text() or "" for pg in p.pages)
    for needle in ("PACKING LIST", "BMOU 2252750", "52.220", "2610-13"):
        assert needle in text


@pytest.mark.skipif(render.find_soffice() is None, reason="LibreOffice not installed on this machine")
def test_libreoffice_conversion_keeps_the_layout(ctx):
    pdf, engine = render.render_pdf("F6", ctx.docs["F6"])
    assert engine == "libreoffice" and pdf[:5] == b"%PDF-"


def test_special_characters_in_data_are_escaped_not_dropped(ctx):
    snap = dict(ctx.docs["PL"], buyer_name="A & B <Metals> \"Ltd\"", commodity_description="Aluminium 6061 & 6063")
    out = rendered("PL", snap)
    assert 'A & B <Metals> "Ltd"' in out and "Aluminium 6061 & 6063" in out


def test_brand_images_are_on_the_rebuilt_documents_and_no_signature_is_printed(ctx):
    import docx
    for dt in ("SC", "PI", "INV", "PL"):
        d = docx.Document(io.BytesIO(render.render_docx(dt, ctx.docs[dt])))
        sec = d.sections[0]
        assert sec.header._element.xpath(".//pic:pic"), f"{dt}: letterhead missing"
        assert sec.footer._element.xpath(".//pic:pic"), f"{dt}: footer logo missing"
        assert not d.element.body.xpath(".//pic:pic"), f"{dt}: no stamp or signature image may be printed"


def test_commercial_invoice_shows_the_buyers_gst_and_iec(ctx):
    text = render.docx_text(render.render_docx("INV", ctx.docs["INV"]))
    assert "GST-33BRJPA7659E1ZU" in text and "IEC- BRJPA7659E" in text


@pytest.mark.skipif(sys.platform != "win32", reason="Microsoft Word is Windows only")
def test_word_conversion_gives_a_one_page_letterheaded_pdf(ctx, monkeypatch):
    import pdfplumber
    monkeypatch.delenv("PDF_ENGINE", raising=False)
    monkeypatch.setattr(render, "find_soffice", lambda: None)
    pdf, engine = render.render_pdf("SC", ctx.docs["SC"])
    if engine != "word":
        pytest.skip("Microsoft Word is not installed")
    with pdfplumber.open(io.BytesIO(pdf)) as doc:
        assert len(doc.pages) == 1 and doc.pages[0].images


def test_no_converter_is_an_error_never_a_plain_text_pdf(monkeypatch):
    from services import render
    from services.errors import WorkflowError

    def broken(src, out):
        raise ModuleNotFoundError("No module named 'pythoncom'")

    monkeypatch.delenv("PDF_ENGINE", raising=False)
    monkeypatch.setattr(render, "find_soffice", lambda: None)
    monkeypatch.setattr(render, "_word_to_pdf", broken)
    with pytest.raises(WorkflowError, match="PDF"):
        render.docx_to_pdf(b"not used")
