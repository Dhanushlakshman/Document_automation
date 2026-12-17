"""Builds the versioned DOCX templates in templates/ (run: python templates/build_templates.py).

* Forms 6, 9 and the Certificate of Origin: the client's OWN .docx from samples/ is copied and only
  the values are replaced with {{ tags }} (all regulatory wording stays exactly as supplied).
* Packing List, Customs Letter, CTR, PSIC draft: rebuilt from the sample layouts / text.
* Sales Contract and Proforma Invoice: rebuilt from the scans (image-only PDFs).
* Commercial Invoice: the client's template is missing, so this one is OUR layout (PI-style) and is
  provisional until the client supplies theirs.
Tags are always whole inside one run so docxtpl can substitute them.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import docx
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt

HERE = Path(__file__).resolve().parent
SAMPLES = HERE.parent / "samples" / "First_Recycling_Templates"
ASSETS = HERE / "assets"


# ---- helpers ------------------------------------------------------------------------------------

def set_par(p, text: str) -> None:
    """Replace a paragraph's text, keeping the first run's formatting."""
    if not p.runs:
        p.add_run(text)
        return
    p.runs[0].text = text
    for r in p.runs[1:]:
        r.text = ""


def set_runs(p, mapping: dict[int, str]) -> None:
    for i, text in mapping.items():
        p.runs[i].text = text


def drop_par(p) -> None:
    p._element.getparent().remove(p._element)


def _style_doc(d, font="Calibri", size=11, margins=18):
    st = d.styles["Normal"]
    st.font.name, st.font.size = font, Pt(size)
    for s in d.sections:
        s.page_width, s.page_height = Mm(210), Mm(297)
        s.left_margin = s.right_margin = Mm(margins)
        s.top_margin = s.bottom_margin = Mm(16)


def par(d, text="", bold=False, size=None, align=None, space_after=4, underline=False, italic=False):
    p = d.add_paragraph()
    if text:
        r = p.add_run(text)
        r.bold, r.underline, r.italic = bold, underline, italic
        if size:
            r.font.size = Pt(size)
    if align == "center":
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    elif align == "right":
        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    p.paragraph_format.space_after = Pt(space_after)
    return p


def label_value(d, label, value, bold_value=False, label_w=48):
    """'LABEL:   value' line using a tab so labels line up like the client's sheets."""
    p = d.add_paragraph()
    p.paragraph_format.tab_stops.add_tab_stop(Mm(label_w))
    p.paragraph_format.space_after = Pt(6)
    a = p.add_run(f"{label}\t")
    a.bold = True
    b = p.add_run(value)
    b.bold = bold_value
    return p


def table(d, rows, cols, widths=None, style="Table Grid"):
    t = d.add_table(rows=rows, cols=cols)
    if style:
        t.style = style
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    if widths:
        for row in t.rows:
            for i, w in enumerate(widths):
                row.cells[i].width = Mm(w)
    return t


def cell_text(cell, text, bold=False, size=None, align=None):
    p = cell.paragraphs[0]
    p.text = ""
    r = p.add_run(text)
    r.bold = bold
    if size:
        r.font.size = Pt(size)
    if align == "center":
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    return p


# ---- client files: tag Forms 6, 9 and COO -------------------------------------------------------

def _tag_form_table(t, form9: bool) -> None:
    c = lambda r, i=4: t.rows[r].cells[i]  # noqa: E731
    set_par(c(1).paragraphs[0], "{{ exporter_name }}, ")
    set_par(c(1).paragraphs[1], "{{ exporter_address }}.")
    set_par(c(2).paragraphs[0], "{{ exporter_contact_person }}")
    set_par(c(3).paragraphs[0], "{{ exporter_contact_phone }}")
    set_par(c(4).paragraphs[0], "{{ exporter_name }}, ")
    set_par(c(4).paragraphs[1], "{{ exporter_address }}.")
    set_par(c(5).paragraphs[0], "{{ exporter_contact_person }}, Mob.: {{ exporter_contact_phone }}")
    _tag_buyer_block(c(7))
    set_par(c(8).paragraphs[0], "Mobile no.: {{ buyer_mobile }}")
    set_par(c(8).paragraphs[1], "Email ID: {{ buyer_email }}")
    set_par(c(9).paragraphs[0], "INVOICE NO.: {{ invoice_number }}")
    set_par(c(10).paragraphs[0], "{{ bl_number }}")
    set_par(c(12).paragraphs[1], "{{ commodity_description }}")
    set_par(c(12).paragraphs[2], "HS CODE: {{ hs_plain }} – {{ total_net_kg_3 }} KGS")
    set_par(c(13).paragraphs[0], "{{ total_net_kg_fmt }} Kgs or {{ total_net_mt }} MT")
    set_par(c(15).paragraphs[0], "{{ physical_form }}")
    set_par(c(17).paragraphs[0], "{{ basel_no }}")
    set_par(c(23).paragraphs[0], "{{ itc_hs }}")
    set_par(c(24).paragraphs[0], "{{ hs_dot }}")
    set_par(c(26).paragraphs[0], "{{ packing_text }}")
    set_par(c(27).paragraphs[0], "{{ container_size_text }}")
    date_p = t.rows[31].cells[1].paragraphs[0]
    set_runs(date_p, {4: "{{ doc_date_slash }}", **({} if form9 else {5: ""})})
    set_par(t.rows[32].cells[1].paragraphs[0], "{{ authorised_signatory }}")


def _tag_buyer_block(cell) -> None:
    ps = cell.paragraphs
    set_par(ps[0], "{{ buyer_name }}")
    set_par(ps[1], "{{ buyer_block }}")
    set_par(ps[4], "GST: {{ buyer_gst }}   PAN : {{ buyer_pan }} ")
    drop_par(ps[2])
    drop_par(ps[3])


def build_form6() -> None:
    d = docx.Document(SAMPLES / "08_Form_6_2610-13.docx")
    _tag_form_table(d.tables[0], form9=False)
    d.save(HERE / "F6_v1.docx")


def build_form9() -> None:
    d = docx.Document(SAMPLES / "09_Form_9_2610-13.docx")
    _tag_form_table(d.tables[0], form9=True)
    t2 = d.tables[1]
    _tag_buyer_block(t2.rows[1].cells[2])
    set_runs(t2.rows[2].cells[1].paragraphs[1], {4: "{{ doc_date_slash }}"})
    set_runs(t2.rows[2].cells[1].paragraphs[2], {3: " {{ authorised_signatory_upper }}"})
    set_par(t2.rows[4].cells[2].paragraphs[0], "{{ recovery_code }}")
    d.save(HERE / "F9_v1.docx")


def build_coo() -> None:
    d = docx.Document(SAMPLES / "10_Certificate_of_Origin_2610-13.docx")
    ps = d.paragraphs
    set_runs(ps[5], {1: "{{ doc_date_dot }}", 2: ""})
    p = ps[9]
    set_runs(p, {2: "{{ buyer_name }}", 4: "{{ buyer_address_inline }}", 5: "", 6: "", 7: "", 8: "", 9: "", 10: "",
                 11: "", 14: "{{ invoice_number }}", 15: " ", 18: "{{ bl_number }}", 19: "", 20: ""})
    set_runs(ps[14], {2: "{{ commodity_description }}"})
    set_runs(ps[15], {1: "- {{ origin_text }}. "})
    set_runs(ps[16], {1: "{{ total_net_mt }}"})
    d.save(HERE / "COO_v1.docx")


# ---- rebuilt: Packing List, Customs Letter, CTR -------------------------------------------------

def build_pl() -> None:
    d = docx.Document()
    _style_doc(d)
    brand(d)
    d.sections[0].top_margin = Mm(34)
    p = par(d, "PACKING LIST", bold=True, size=16, underline=True, space_after=2)
    p.add_run("          DATE: ").bold = True
    p.add_run("{{ doc_date_dot }}")
    par(d, "")
    label_value(d, "ISSUED TO:", "{{ buyer_name }}", bold_value=True)
    p = par(d, "{{ buyer_block }}", space_after=0)
    p.paragraph_format.left_indent = Mm(48)
    p = par(d, "GST: {{ buyer_gst }}   PAN : {{ buyer_pan }}", space_after=0)
    p.paragraph_format.left_indent = Mm(48)
    p = par(d, "Attn: {{ buyer_contact_person }}       Mobile no.: {{ buyer_mobile }}", space_after=0)
    p.paragraph_format.left_indent = Mm(48)
    p = par(d, "Email ID: {{ buyer_email }}", space_after=8)
    p.paragraph_format.left_indent = Mm(48)
    label_value(d, "INVOICE :", "{{ invoice_number }}", bold_value=True)
    label_value(d, "VESSEL:", "{{ vessel_voyage }}")
    label_value(d, "E.T.D.", "{{ etd_dot }}")
    label_value(d, "PORT OF LOADING:", "{{ port_of_loading }}.")
    label_value(d, "PORT OF DISCHARGE:", "{{ port_of_discharge }}")
    label_value(d, "PLACE OF DELIVERY:", "{{ final_destination }}")
    label_value(d, "SAID TO CONTAIN:", "{{ commodity_description }}", bold_value=True)
    par(d, "")
    label_value(d, "HS CODE:", "{{ hs_dash }}", bold_value=True)
    label_value(d, "TOTAL Gross/Net Weight:", "{{ total_net_mt }} MTS", bold_value=True)
    par(d, "WEIGHT RESULT:", bold=True, underline=True, size=9)
    t = table(d, 5, 6, widths=[34, 30, 14, 30, 30, 18])
    for i, h in enumerate(["CONTAINER NO:", "SEAL NO:", "FT", "GROSS WT.(MT)", "NET WT.(MT)", "LOT"]):
        cell_text(t.rows[0].cells[i], h, bold=True, size=9)
    cell_text(t.rows[1].cells[0], "{%tr for r in pl_rows %}")
    for i, tag in enumerate(["{{ r.no }}", "{{ r.seal }}", "{{ r.ft }}", "{{ r.gross }}", "{{ r.net }}", "{{ r.lot }}"]):
        cell_text(t.rows[2].cells[i], tag)
    cell_text(t.rows[3].cells[0], "{%tr endfor %}")
    _fix_widths(t, [34, 30, 14, 30, 30, 18])
    total = t.rows[4].cells[0].merge(t.rows[4].cells[2])
    cell_text(total, "TOTAL WT. & PACKAGES:", bold=True).alignment = WD_ALIGN_PARAGRAPH.RIGHT
    cell_text(t.rows[4].cells[3], "{{ total_gross_mt }}", bold=True)
    cell_text(t.rows[4].cells[4], "{{ total_net_mt }}", bold=True)
    cell_text(t.rows[4].cells[5], "{{ container_count }}", bold=True)
    par(d, "")
    label_value(d, "TOTAL:", "{{ container_size_text }} CONTAINERS.")
    d.save(HERE / "PL_v1.docx")


def build_cl() -> None:
    d = docx.Document()
    _style_doc(d)
    par(d, "")
    for _ in range(3):
        par(d, "")
    label_value(d, "DATE :", "{{ doc_date_dot }}", label_w=55)
    label_value(d, "TO :", "SINGAPORE CUSTOMS", label_w=55)
    par(d, "")
    label_value(d, "VESSEL NAME :", "{{ vessel_voyage }}", label_w=55)
    label_value(d, "E.T.D :", "{{ etd_dot }}", label_w=55)
    label_value(d, "PORT OF LOADING :", "{{ port_of_loading }}.", label_w=55)
    label_value(d, "PORT OF DISCHARGE:", "{{ port_of_discharge }}", label_w=55)
    label_value(d, "PORT OF DELIVERY :", "{{ final_destination }}", label_w=55)
    label_value(d, "CONTAINER NO :", "{{ container_display }}     {{ seal_no }}", label_w=55)
    par(d, "")
    par(d, "WE, THE EXPORTER, {{ exporter_name | upper }} WISH TO CONFIRM THAT THE ABOVE CARGOS SHIPPED "
           "DOES NOT CONTAIN ANY HAZARDOUS WASTE.CLASSIFIED UNDER THE BASEL CONVENTION AND IMPORTING "
           "COUNTRY'S LEGISLATION.")
    d.save(HERE / "CL_v1.docx")


def build_ctr() -> None:
    d = docx.Document()
    _style_doc(d)
    par(d, "CONTAINER NO : {{ container_no }}", bold=True, size=13, space_after=2)
    p = par(d, "SEAL NOS : {{ seal_no }}", bold=True, size=13, space_after=8)
    p.add_run("          {{ bag_count }} pkgs").bold = True
    t = table(d, 7, 5, widths=[22, 38, 38, 38, 30])
    for i, h in enumerate(["S/NO", "GROSS WT - KGS", "TARE WT - KGS", "NET WT - KGS", "PACKING"]):
        cell_text(t.rows[0].cells[i], h, bold=True, size=9, align="center")
    merged = t.rows[1].cells[0].merge(t.rows[1].cells[4])
    cell_text(merged, "{{ commodity_description }}", bold=True, size=13, align="center")
    cell_text(t.rows[2].cells[0], "{%tr for r in ctr_rows %}")
    for i, tag in enumerate(["{{ r.sn }}", "{{ r.gross }}", "{{ r.tare }}", "{{ r.net }}", "{{ r.packing }}"]):
        cell_text(t.rows[3].cells[i], tag, align="center")
    cell_text(t.rows[4].cells[0], "{%tr endfor %}")
    for i, tag in enumerate(["", "{{ bag_gross_total }}", "{{ bag_tare_total }}", "{{ bag_net_total }}",
                             "{{ bag_count }} Bags"]):
        cell_text(t.rows[5].cells[i], tag, bold=True, align="center")
    t._tbl.remove(t.rows[6]._tr)
    d.save(HERE / "CTR_v1.docx")


# ---- rebuilt: PSIC draft (Appendix 2-H wording copied from the sample R-0641) --------------------

BLANK = "______________________"


def build_psic() -> None:
    d = docx.Document()
    _style_doc(d, font="Times New Roman", size=10.5)
    par(d, f"Agency: {BLANK}", space_after=2)
    p = par(d, f"Inspector: {BLANK}", space_after=2)
    p.add_run("                              Pre-Shipment Inspection Certificate")
    par(d, f"Certificate Number: {BLANK}", align="right")
    par(d, "Appendix 2-H", bold=True, align="center")
    par(d, "Pre-Shipment Inspection Certificate (PSIC)", bold=True, underline=True, align="center")
    par(d, "This Pre-Shipment Inspection Certificate is issued in terms of paragraph 2.54 of Handbook of "
           "Procedure for import of shredded, un-shredded, compressed and loose forms of metallic waste and "
           "scrap.", bold=True, align="center")
    par(d, "I, hereby certify the details as below:-", bold=True)
    par(d, "That I/we have inspected the consignment and certify the following:")
    par(d, "a. The consignment is actually processed metallic scrap, as per the internationally accepted "
           "parameters for such a classification.")
    par(d, "b. The consignment does not contain any symbol related to ionizing radiation and/or any marking "
           "related to transport of dangerous goods classified as Class 7 as per United Nations classification.")
    par(d, "c. Details of Importer are as follows:")
    for line in ["i. Name: {{ buyer_name }}", "ii. Address: {{ buyer_address_inline }}",
                 "iii. Importer Exporter Code No.: {{ buyer_iec }}", "iv. Telephone/Mobile No: {{ buyer_mobile }}",
                 "v. E-mail: {{ buyer_email }}"]:
        par(d, line, space_after=1).paragraph_format.left_indent = Mm(10)
    par(d, "d. Details of Exporter are as follows:")
    for line in ["i. Name: {{ exporter_name }}", "ii. Address: {{ exporter_address }}",
                 "iii. Telephone /Mobile No.: {{ exporter_contact_phone }}", "iv. E-mail: {{ exporter_email }}"]:
        par(d, line, space_after=1).paragraph_format.left_indent = Mm(10)
    par(d, "e. Type of Scrap: {{ scrap_type }}")
    par(d, "f. Details and quantity of import:")
    t = table(d, 4, 7, widths=[12, 40, 26, 22, 20, 28, 28])
    heads = ["Si No.", "Description of metallic scrap", "Container No.", "Seal Number", "Quantity (in MTs)",
             "Background radiation level (\u00b5 Sv/h)", "Container radiation level (\u00b5 Sv/h)"]
    for i, h in enumerate(heads):
        cell_text(t.rows[0].cells[i], h, bold=True, size=8, align="center")
    cell_text(t.rows[1].cells[0], "{%tr for r in psic_rows %}")
    for i, tag in enumerate(["{{ r.sn }}", "{{ r.desc }}", "{{ r.no }}", "{{ r.seal }}", "{{ r.qty }}", "", ""]):
        cell_text(t.rows[2].cells[i], tag, size=9)
    cell_text(t.rows[3].cells[0], "{%tr endfor %}")
    par(d, "*Note 1: Seal Number of the seal affixed by exporting scrap yard", space_after=1)
    par(d, "Note 2: In cases where the Customs of the exporting country have put seal (after examination of the "
           "container) the changes reflected in Bill of Lading shall be applicable.")
    par(d, "g. Inspection Details:")
    for line in ["i. Country of Inspection: ", "ii. Place of Inspection: ", "iii. Date of inspection: ",
                 "iv. Duration of inspection: "]:
        par(d, f"{line}{BLANK}", space_after=1).paragraph_format.left_indent = Mm(10)
    par(d, "h. Radiological Detection Equipments (RDEs)/Radiation Survey Meter/ Radio Nuclear Identifier "
           "(Spectrometer):")
    for line in ["i. Make: ", "ii. Model: ", "iii. Serial No.: ", "iv. Last Date of calibration: "]:
        par(d, f"{line}{BLANK}", space_after=1).paragraph_format.left_indent = Mm(10)
    par(d, "DECLARATION", bold=True, underline=True, align="center")
    par(d, "1. The consignment does not contain any type of arms, ammunition, mines, shells, cartridges, or any "
           "other explosive material in any form, either used or otherwise, and that the consignment was checked "
           "for radiation level and it does not have radiation levels (gamma and neutron) in excess of natural "
           "background. The radiation level of the consignment is within the accepted range and is fit to be "
           "exported to India")
    par(d, "2. The photographs / video clip of the inspection carried out, along with duly signed inspection "
           "report of the Inspector and scanned copy of this PSIC are being uploaded on DGFT website / e-mailed "
           "to DGFT (at psic-dgft@gov.in ).")
    par(d, "3. I/We hereby declare that the particulars and statements made in this certificate are true and "
           "correct and nothing has been concealed or held there from.")
    par(d, f"Date: {BLANK}")
    par(d, "Signature:                                                          Seal of PSIA:")
    d.save(HERE / "PSIC_v1.docx")


# ---- rebuilt: SC, PI, INV (PI-style) ------------------------------------------------------------

def _tight(p, before=0.0, after=0.0):
    f = p.paragraph_format
    f.space_before, f.space_after, f.line_spacing = Pt(before), Pt(after), 1.0
    return p


def _rule(p, side: str, style: str = "single") -> None:
    """A line above or below a paragraph."""
    borders = OxmlElement("w:pBdr")
    edge = OxmlElement(f"w:{side}")
    for k, v in (("val", style), ("sz", "6"), ("space", "4"), ("color", "000000")):
        edge.set(qn(f"w:{k}"), v)
    borders.append(edge)
    p._p.get_or_add_pPr().insert(0, borders)


def _fix_widths(t, widths) -> None:
    t.autofit = False
    for col, w in zip(t.columns, widths):
        col.width = Mm(w)
    for row in t.rows:
        for cell, w in zip(row.cells, widths):
            cell.width = Mm(w)


def _lines(cell, lines, *, tabs=(), before=0.0, after=0.0, justify=False):
    """Fill a cell; each line is a list of (text, bold) runs."""
    for i, runs in enumerate(lines):
        p = cell.paragraphs[0] if i == 0 else cell.add_paragraph()
        _tight(p, before if i == 0 else 0, after if i == len(lines) - 1 else 0)
        for stop in tabs:
            p.paragraph_format.tab_stops.add_tab_stop(Mm(stop))
        if justify:
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        for text, bold in runs:
            p.add_run(text).bold = bold


def brand(d) -> None:
    """The client's own letterhead and footer images (taken from their Certificate of Origin)."""
    s = d.sections[0]
    s.top_margin, s.bottom_margin = Mm(38), Mm(30)
    s.header_distance, s.footer_distance = Mm(9), Mm(8)
    head = _tight(s.header.paragraphs[0])
    head.add_run().add_picture(str(ASSETS / "letterhead.jpg"), width=Mm(98))
    width = (s.page_width - s.left_margin - s.right_margin) // 36000
    t = s.footer.add_table(rows=1, cols=2, width=Mm(width))
    _fix_widths(t, [width - 30, 30])
    left, right = t.rows[0].cells
    _lines(left, [[("{{ exporter_name | upper }}", False)], [("{{ exporter_address }}.", False)],
                  [("Tel: {{ exporter_phone }}        Email: {{ exporter_email }}", False)]])
    for p in left.paragraphs:
        p.runs[0].font.size = Pt(8.5)
    logo = _tight(right.paragraphs[0])
    logo.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    logo.add_run().add_picture(str(ASSETS / "bizsafe.jpg"), width=Mm(24))
    first = s.footer.paragraphs[0]._p          # python-docx leaves an empty paragraph above the table
    first.getparent().remove(first)
    _tight(s.footer.add_paragraph())


def _contract_doc():
    d = docx.Document()
    _style_doc(d, font="Times New Roman", size=11, margins=22)
    brand(d)
    return d


def _contract_header(d, title, right_labels):
    p = par(d, title, bold=True, size=15, underline=True, align="center")
    _tight(p, 0, 22)
    t = table(d, 1, 2, style=None)
    _fix_widths(t, [92, 74])
    left, right = t.rows[0].cells
    _lines(left, [[("M/S. {{ buyer_name }}", True)], [("{{ buyer_sc_block }}", False)],
                  [("IEC- {{ buyer_iec }}", False)]])
    _lines(right, [[(f"{label}\t{value}", True)] for label, value in right_labels], tabs=(34,))
    rule = _tight(d.add_paragraph(), 0, 20)
    _rule(rule, "bottom")


def _kv_table(d, rows):
    t = table(d, len(rows), 2)
    _fix_widths(t, [37, 129])
    for i, (k, v, bold_k, bold_v) in enumerate(rows):
        _lines(t.rows[i].cells[0], [[(k, bold_k)]], before=4, after=8)
        _lines(t.rows[i].cells[1], [[(v, bold_v)]], before=4, after=8, justify=k == "Remarks")
    return t


def _bank_block(cell):
    cell.paragraphs[0].text = ""
    for p in cell.paragraphs[1:]:
        drop_par(p)
    p = cell.paragraphs[0]
    p._p.clear_content()
    _lines(cell, [[("Beneficiary:\t{{ bank_beneficiary }}", False)], [("Bank:\t{{ bank_name }}", False)],
                  [("Address:\t{{ bank_address }}", False)], [("", False)],
                  [("Account:\t{{ bank_account }}\tSWIFT:\t{{ bank_swift }}", True)]],
           tabs=(21, 76, 95), before=4, after=8)


def _signatures(d, seller: str, buyer: bool) -> None:
    """Blank lines to sign and stamp by hand: the app never prints a signature or company stamp."""
    _tight(d.add_paragraph(), 0, 18)
    t = table(d, 1, 2, style=None)
    _fix_widths(t, [83, 83])
    cells = t.rows[0].cells
    for cell, name, role in ((cells[0], seller, "(SELLER)"),
                             (cells[1], "AGREED AND ACCEPTED BY", "(BUYER) *Kindly sign & return one copy to us.")):
        _lines(cell, [[(name, False)], [("", False)], [("", False)], [("", False)], [(role, False)]])
        line = cell.paragraphs[-1]
        _rule(line, "top", "dashed")
        line.paragraph_format.right_indent = Mm(1)
        if not buyer:
            break


def build_sc() -> None:
    d = _contract_doc()
    _contract_header(d, "SALES CONTRACT", [("CONTRACT NO:", "{{ sc_number }}"), ("S.C.DATE:", "{{ sc_date_dot }}")])
    rows = [("Commodity", "{{ commodity_description }}", False, True),
            ("Quantity", "{{ contract_qty_mt }} M/tons +/- {{ tolerance_text }} % Allowed – {{ incoterm }}", False, False),
            ("Unit Price", "{{ currency }} {{ unit_price_fmt }} M/tons – {{ incoterm }}", False, False),
            ("Contract Value", "{{ currency }} {{ contract_value_fmt }} +/-{{ tolerance_text }}% Allowed", True, True),
            ("Packing", "{{ packing_sentence }}", False, False),
            ("Shipment Term", "{{ shipment_term }}.", True, False),
            ("Payment Terms", "{{ payment_terms }}", True, False),
            ("Bank Account", "", True, False),
            ("Remarks", "{{ remarks_clause }}", True, False)]
    t = _kv_table(d, rows)
    _bank_block(t.rows[7].cells[1])
    _signatures(d, "FIRST RECYCLING INDUSTRIES PTE LTD", buyer=True)
    d.save(HERE / "SC_v1.docx")


def build_pi() -> None:
    d = _contract_doc()
    _contract_header(d, "PROFORMA INVOICE", [("NO:", "{{ pi_number }}"), ("DATE:", "{{ sc_date_dot }}")])
    rows = [("Commodity", "{{ commodity_description }}", False, True),
            ("Quantity", "{{ contract_qty_mt }} M/tons +/- {{ tolerance_text }} % Allowed – {{ incoterm }}", False, False),
            ("Unit Price", "{{ currency }} {{ unit_price_fmt }} M/tons – {{ incoterm }}", False, False),
            ("Contract Value", "{{ currency }} {{ contract_value_fmt }} +/-{{ tolerance_text }}% Allowed", True, True),
            ("Payment Terms", "{{ payment_terms }}", True, False),
            ("Bank Account", "", True, False)]
    t = _kv_table(d, rows)
    _bank_block(t.rows[5].cells[1])
    _signatures(d, "{{ exporter_name }}", buyer=False)
    d.save(HERE / "PI_v1.docx")


def build_inv() -> None:
    d = _contract_doc()
    _contract_header(d, "COMMERCIAL INVOICE", [("NO:", "{{ invoice_number }}"), ("DATE:", "{{ doc_date_dot }}")])
    rows = [("Commodity", "{{ commodity_description }}", False, True),
            ("HS Code", "{{ hs_dash }}", False, False),
            ("Quantity", "{{ total_net_mt }} M/tons – {{ vessel_voyage }}", False, False),
            ("Unit Price", "{{ currency }} {{ unit_price_fmt }} M/tons", False, False),
            ("Invoice Value", "{{ currency }} {{ invoice_value_fmt }}", True, True),
            ("Shipment", "{{ port_of_loading }} to {{ port_of_discharge }}   E.T.D. {{ etd_dot }}", False, False),
            ("Bank Account", "", True, False)]
    t = _kv_table(d, rows)
    _bank_block(t.rows[6].cells[1])
    _signatures(d, "{{ exporter_name }}", buyer=False)
    d.save(HERE / "INV_v1.docx")


BUILDERS = [build_form6, build_form9, build_coo, build_pl, build_cl, build_ctr, build_psic, build_sc, build_pi,
            build_inv]


def main() -> None:
    for fn in BUILDERS:
        fn()
        print("built", fn.__name__)


if __name__ == "__main__":
    sys.exit(main())
