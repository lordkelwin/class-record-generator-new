"""
White-Paper Exporters for Student Academic Monitoring & Unofficial Transcript (TOR).

Produces institutional, white-paper, PST-stamped exports carrying an explicit
unofficial monitoring disclaimer banner on every page / workbook:
  - export_student_tor_pdf(tor_record)                 -> bytes (fpdf2, Latin-1 sanitized)
  - export_student_tor_docx(tor_record)                -> bytes (python-docx)
  - export_program_monitoring_summary_xlsx(dir_payload)-> bytes (openpyxl, 2 sheets)
"""

from __future__ import annotations

import io
import re
from typing import Any, Dict, List

import time_utils

UNOFFICIAL_WATERMARK_TEXT = (
    "UNOFFICIAL TRANSCRIPT — FOR INTERNAL ACADEMIC MONITORING ONLY "
    "(NOT FOR OFFICIAL REGISTRAR ISSUANCE)"
)


def _latin1(val: Any) -> str:
    """Sanitizes arbitrary Unicode text safely for fpdf2 built-in Helvetica (Latin-1)."""
    text = "" if val is None else str(val)
    replacements = {
        "\u2014": "-",
        "\u2013": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2022": "*",
        "\u2026": "...",
        "\u2265": ">=",
        "\u2264": "<=",
        "\u2192": "->",
        "\u25b2": "+",
        "\u25bc": "-",
        "\u2713": "[OK]",
        "\u2714": "[OK]",
        "\u2717": "[X]",
        "\u2718": "[X]",
        "\u00a0": " ",
        "\u25cf": "*",
        "\u25aa": "-",
    }
    for src, dst in replacements.items():
        text = text.replace(src, dst)
    text = re.sub(r"[\r\n\t]+", " ", text)
    return text.encode("latin-1", "replace").decode("latin-1")


def _fmt_num(val: Any, decimals: int = 2, fallback: str = "-") -> str:
    if val is None or val == "":
        return fallback
    try:
        return f"{float(val):.{decimals}f}"
    except (TypeError, ValueError):
        return str(val)


def _pst_timestamp(payload: Dict[str, Any]) -> str:
    ts = str(payload.get("generated_at_pst") or "").strip()
    if ts:
        return ts
    return time_utils.format_pst(time_utils.now_manila())


# ---------------------------------------------------------------------------
# 1. PDF Exporter (fpdf2)
# ---------------------------------------------------------------------------

def export_student_tor_pdf(tor_record: Dict[str, Any]) -> bytes:
    """Renders a white-paper Unofficial Student TOR PDF with watermark banner & PST stamp."""
    from fpdf import FPDF

    gen_pst = _pst_timestamp(tor_record)
    watermark_l1 = _latin1(UNOFFICIAL_WATERMARK_TEXT)
    sid = str(tor_record.get("student_id") or "")
    sname = str(tor_record.get("student_name") or "")

    class _TorPDF(FPDF):
        def header(self):
            # Prominent white-paper unofficial banner at top of every page
            self.set_fill_color(254, 242, 242)
            self.set_draw_color(185, 28, 28)
            self.set_text_color(153, 27, 27)
            self.set_font("Helvetica", "B", 6.8)
            self.cell(0, 5.2, watermark_l1, border=1, align="C", fill=True, new_x="LMARGIN", new_y="NEXT")
            self.ln(1.2)
            self.set_text_color(15, 23, 42)
            self.set_font("Helvetica", "B", 10.5)
            self.cell(0, 5, "UNIVERSITY OF SOUTHEASTERN PHILIPPINES", align="C", new_x="LMARGIN", new_y="NEXT")
            self.set_font("Helvetica", "", 8)
            self.set_text_color(71, 85, 105)
            self.cell(
                0,
                4,
                _latin1("College of Engineering - Unofficial Student Academic Monitoring Transcript (TOR)"),
                align="C",
                new_x="LMARGIN",
                new_y="NEXT",
            )
            self.set_draw_color(30, 58, 138)
            self.line(self.l_margin, self.get_y() + 1, self.w - self.r_margin, self.get_y() + 1)
            self.ln(2.8)

        def footer(self):
            self.set_y(-13)
            self.set_draw_color(203, 213, 225)
            self.line(self.l_margin, self.get_y(), self.w - self.r_margin, self.get_y())
            self.set_font("Helvetica", "I", 6.2)
            self.set_text_color(153, 27, 27)
            self.cell(0, 3.8, watermark_l1, align="C", new_x="LMARGIN", new_y="NEXT")
            self.set_font("Helvetica", "", 6.4)
            self.set_text_color(100, 116, 139)
            self.cell(125, 3.8, _latin1(f"Student: {sname} ({sid}) | Generated: {gen_pst}"))
            self.cell(0, 3.8, f"Page {self.page_no()}/{{nb}}", align="R")

    pdf = _TorPDF(orientation="P", unit="mm", format="A4")
    pdf.alias_nb_pages()
    pdf.set_margins(10, 10, 10)
    pdf.set_auto_page_break(auto=True, margin=16)
    pdf.add_page()

    usable_w = pdf.w - pdf.l_margin - pdf.r_margin

    # Student metadata block
    pdf.set_fill_color(248, 250, 252)
    pdf.set_draw_color(203, 213, 225)
    pdf.set_text_color(15, 23, 42)
    half_w = usable_w / 2.0
    meta_pairs = [
        (f"Student Name: {sname}", f"Student ID: {sid}"),
        (f"Program: {tor_record.get('program_code', '')}", f"Year Level: {tor_record.get('year_level', '')}"),
        (f"Standing: {tor_record.get('standing', 'Regular')}", f"Delinquency Tier: {tor_record.get('delinquency_tier', 'Good Standing')}"),
        (
            f"CGWA: {_fmt_num(tor_record.get('cgwa'), 2, 'N/A')} | Earned: {_fmt_num(tor_record.get('total_units_earned'), 1)} / {_fmt_num(tor_record.get('curriculum_required_units'), 1)} units ({_fmt_num(tor_record.get('completion_pct'), 1)}%)",
            f"Residency: {tor_record.get('residency_label', '')} ({_fmt_num(tor_record.get('residency_years'), 1)} yrs)",
        ),
    ]
    for left, right in meta_pairs:
        pdf.set_font("Helvetica", "B", 7.4)
        pdf.cell(half_w, 5.2, _latin1(left), border=1, fill=True)
        pdf.cell(half_w, 5.2, _latin1(right), border=1, fill=True, new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", "", 7.0)
    pdf.set_text_color(51, 65, 85)
    pdf.multi_cell(
        usable_w,
        4.2,
        _latin1(f"Policy Basis: {tor_record.get('delinquency_basis') or 'Good Standing under active policy.'}"),
        border="LRB",
        new_x="LMARGIN",
        new_y="NEXT",
    )
    if tor_record.get("standing_reasons"):
        pdf.multi_cell(
            usable_w,
            4.2,
            _latin1("Standing Notes: " + "; ".join(str(r) for r in tor_record["standing_reasons"])),
            border="LRB",
            new_x="LMARGIN",
            new_y="NEXT",
        )
    pdf.ln(2.5)

    # Chronological term tables
    terms = tor_record.get("terms") or []
    if not terms:
        pdf.set_font("Helvetica", "I", 8.5)
        pdf.cell(0, 8, "No enrolled term records found.", border=1, align="C", new_x="LMARGIN", new_y="NEXT")

    col_headers = ["Code", "Course Title", "Units", "Sec", "Mid", "Fin", "AFG", "Grade", "Remarks", "Status"]
    col_widths = [18, 48, 11, 16, 12, 12, 13, 13, 21, 26]

    for t in terms:
        if pdf.get_y() > 245:
            pdf.add_page()
        # Term heading strip
        pdf.set_fill_color(239, 246, 255)
        pdf.set_draw_color(30, 58, 138)
        pdf.set_text_color(30, 58, 138)
        pdf.set_font("Helvetica", "B", 8.3)
        t_head = (
            f"  {t.get('term_label', '')}  |  Term GWA: {_fmt_num(t.get('term_gwa'), 2, 'N/A')}  "
            f"|  Standing: {t.get('standing', '')}  |  {t.get('delinquency_tier', '')}"
        )
        pdf.cell(0, 6.0, _latin1(t_head), border="L", fill=True, new_x="LMARGIN", new_y="NEXT")

        # Prior-semester comparison callout
        cmp_obj = t.get("previous_term_comparison")
        if isinstance(cmp_obj, dict):
            pdf.set_fill_color(248, 250, 252)
            pdf.set_draw_color(203, 213, 225)
            pdf.set_text_color(51, 65, 85)
            pdf.set_font("Helvetica", "I", 6.8)
            cmp_txt = (
                f"Prior Term Delta: Standing [{cmp_obj.get('standing_transition', '')}] | "
                f"Delinquency [{cmp_obj.get('delinquency_transition', '')}] | "
                f"GWA [{cmp_obj.get('gwa_trend_label', 'N/A')}]"
            )
            pdf.multi_cell(usable_w, 4.2, _latin1(cmp_txt), border=1, fill=True, new_x="LMARGIN", new_y="NEXT")

        # Grade table header
        pdf.set_fill_color(30, 58, 138)
        pdf.set_text_color(255, 255, 255)
        pdf.set_font("Helvetica", "B", 6.6)
        for h, w in zip(col_headers, col_widths):
            pdf.cell(w, 5.2, _latin1(h), border=1, align="C", fill=True)
        pdf.ln()

        # Course rows + CLO sub-rows
        for idx, enr in enumerate(t.get("enrollments") or []):
            if pdf.get_y() > 265:
                pdf.add_page()
            fill = idx % 2 == 1
            pdf.set_fill_color(248, 250, 252) if fill else pdf.set_fill_color(255, 255, 255)
            pdf.set_text_color(15, 23, 42)
            pdf.set_font("Helvetica", "", 6.4)

            is_gated = bool(enr.get("survey_gated"))
            vals = [
                str(enr.get("course_code") or "")[:14],
                str(enr.get("course_title") or "")[:34],
                _fmt_num(enr.get("units"), 1),
                str(enr.get("section") or "")[:11],
                _fmt_num(enr.get("midterm_grade"), 2, "-"),
                "-" if is_gated else _fmt_num(enr.get("final_grade"), 2, "-"),
                "-" if is_gated else _fmt_num(enr.get("afg_rounded"), 0, "-"),
                "-" if is_gated else str(enr.get("transmuted_grade") or "-"),
                str(enr.get("remarks") or ""),
                str(enr.get("record_status") or "")[:18],
            ]
            aligns = ["L", "L", "C", "C", "C", "C", "C", "C", "C", "L"]
            for v, w, al in zip(vals, col_widths, aligns):
                pdf.cell(w, 4.8, _latin1(v), border=1, align=al, fill=fill)
            pdf.ln()

            clo_perf = enr.get("clo_performance") if isinstance(enr.get("clo_performance"), dict) else {}
            if clo_perf.get("has_clo_mapping"):
                clo_line = f"CLO Summary: {clo_perf.get('summary_label', '')}"
                clo_items = clo_perf.get("clos") or []
                detail_parts = []
                for c_item in clo_items[:6]:
                    detail_parts.append(
                        f"{c_item.get('co_id', '')}: {_fmt_num(c_item.get('student_score_pct'), 1)}% "
                        f"({c_item.get('status', '')})"
                    )
                if detail_parts:
                    clo_line += " | " + "; ".join(detail_parts)
            else:
                clo_line = f"CLO Summary: {clo_perf.get('fallback_message') or 'No CLO mapping recorded yet'}"

            pdf.set_font("Helvetica", "I", 6.0)
            pdf.set_text_color(71, 85, 105)
            pdf.cell(0, 3.8, _latin1(f"   {clo_line}"), border="LRB", new_x="LMARGIN", new_y="NEXT")

        # Term summary footer row
        pdf.set_fill_color(241, 245, 249)
        pdf.set_text_color(15, 23, 42)
        pdf.set_font("Helvetica", "B", 6.5)
        t_foot = (
            f"Units Enrolled: {_fmt_num(t.get('units_enrolled'), 1)} | "
            f"Earned: {_fmt_num(t.get('units_earned'), 1)} | "
            f"Failed: {_fmt_num(t.get('units_failed'), 1)} ({_fmt_num(t.get('failed_pct'), 1)}%) | "
            f"INC: {_fmt_num(t.get('units_inc'), 1)} | "
            f"DRP: {_fmt_num(t.get('units_dropped'), 1)}"
        )
        pdf.cell(0, 4.6, _latin1(t_foot), border=1, fill=True, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2.5)

    # Policy reference note
    pol = tor_record.get("policy") if isinstance(tor_record.get("policy"), dict) else {}
    pdf.set_font("Helvetica", "", 6.5)
    pdf.set_text_color(100, 116, 139)
    pdf.multi_cell(
        usable_w,
        3.8,
        _latin1(
            f"Active Policy: {pol.get('policy_name', 'Default')} - "
            f"{pol.get('policy_reference', '')} | Generated at {gen_pst}"
        ),
        new_x="LMARGIN",
        new_y="NEXT",
    )

    raw = pdf.output()
    return bytes(raw) if isinstance(raw, (bytes, bytearray)) else raw.encode("latin-1")


# ---------------------------------------------------------------------------
# 2. DOCX Exporter (python-docx)
# ---------------------------------------------------------------------------

def export_student_tor_docx(tor_record: Dict[str, Any]) -> bytes:
    """Renders a white-paper Unofficial Student TOR Word (.docx) document."""
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.oxml import OxmlElement, parse_xml
    from docx.oxml.ns import nsdecls, qn
    from docx.shared import Inches, Pt, RGBColor

    def _shade_cell(cell, hex_color: str) -> None:
        tc_pr = cell._tc.get_or_add_tcPr()
        shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{hex_color}"/>')
        tc_pr.append(shading)

    doc = Document()
    for section in doc.sections:
        section.top_margin = Inches(0.55)
        section.bottom_margin = Inches(0.55)
        section.left_margin = Inches(0.55)
        section.right_margin = Inches(0.55)
        # Running header banner
        hdr_p = section.header.paragraphs[0]
        hdr_p.alignment = 1
        hr = hdr_p.add_run(UNOFFICIAL_WATERMARK_TEXT)
        hr.bold = True
        hr.font.size = Pt(7.5)
        hr.font.color.rgb = RGBColor(153, 27, 27)
        # Running footer disclaimer
        ftr_p = section.footer.paragraphs[0]
        ftr_p.alignment = 1
        fr = ftr_p.add_run(f"{UNOFFICIAL_WATERMARK_TEXT} | Generated: {_pst_timestamp(tor_record)}")
        fr.italic = True
        fr.font.size = Pt(7)
        fr.font.color.rgb = RGBColor(100, 116, 139)

    navy = RGBColor(30, 58, 138)
    crimson = RGBColor(153, 27, 27)
    slate = RGBColor(71, 85, 105)
    gen_pst = _pst_timestamp(tor_record)

    # Top unofficial banner box
    banner_tbl = doc.add_table(rows=1, cols=1)
    banner_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    b_cell = banner_tbl.cell(0, 0)
    _shade_cell(b_cell, "FEF2F2")
    bp = b_cell.paragraphs[0]
    bp.alignment = 1
    br = bp.add_run(UNOFFICIAL_WATERMARK_TEXT)
    br.bold = True
    br.font.size = Pt(8)
    br.font.color.rgb = crimson

    p_hdr = doc.add_paragraph()
    p_hdr.alignment = 1
    r1 = p_hdr.add_run("UNIVERSITY OF SOUTHEASTERN PHILIPPINES\n")
    r1.bold = True
    r1.font.size = Pt(12)
    r2 = p_hdr.add_run("College of Engineering — Unofficial Academic Monitoring Transcript (TOR)\n")
    r2.font.size = Pt(9.5)
    r2.font.color.rgb = slate
    r3 = p_hdr.add_run(f"Generated: {gen_pst}")
    r3.font.size = Pt(8)
    r3.font.color.rgb = slate

    # Student metadata table
    meta_tbl = doc.add_table(rows=4, cols=2)
    meta_tbl.style = "Table Grid"
    meta_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    meta_rows = [
        (f"Student Name: {tor_record.get('student_name', '')}", f"Student ID: {tor_record.get('student_id', '')}"),
        (f"Program: {tor_record.get('program_code', '')}", f"Year Level: {tor_record.get('year_level', '')}"),
        (f"Standing: {tor_record.get('standing', 'Regular')}", f"Delinquency Tier: {tor_record.get('delinquency_tier', 'Good Standing')}"),
        (
            f"CGWA: {_fmt_num(tor_record.get('cgwa'), 2, 'N/A')} | Earned: {_fmt_num(tor_record.get('total_units_earned'), 1)} / {_fmt_num(tor_record.get('curriculum_required_units'), 1)} units ({_fmt_num(tor_record.get('completion_pct'), 1)}%)",
            f"Residency: {tor_record.get('residency_label', '')} ({_fmt_num(tor_record.get('residency_years'), 1)} yrs)",
        ),
    ]
    for r_i, (left, right) in enumerate(meta_rows):
        for c_i, text in enumerate((left, right)):
            cell = meta_tbl.cell(r_i, c_i)
            _shade_cell(cell, "F8FAFC")
            cell.text = text
            if cell.paragraphs and cell.paragraphs[0].runs:
                cell.paragraphs[0].runs[0].font.size = Pt(8.5)
                cell.paragraphs[0].runs[0].bold = True

    p_basis = doc.add_paragraph()
    rb_lbl = p_basis.add_run("Policy Basis: ")
    rb_lbl.bold = True
    rb_lbl.font.size = Pt(8.5)
    rb_val = p_basis.add_run(str(tor_record.get("delinquency_basis") or "Good Standing under active policy."))
    rb_val.font.size = Pt(8.5)

    if tor_record.get("standing_reasons"):
        p_sr = doc.add_paragraph()
        rs_lbl = p_sr.add_run("Standing Notes: ")
        rs_lbl.bold = True
        rs_lbl.font.size = Pt(8.5)
        rs_val = p_sr.add_run("; ".join(str(x) for x in tor_record["standing_reasons"]))
        rs_val.font.size = Pt(8.5)

    # Chronological term sections
    for t in (tor_record.get("terms") or []):
        h = doc.add_heading(
            f"{t.get('term_label', '')} — GWA: {_fmt_num(t.get('term_gwa'), 2, 'N/A')} | "
            f"{t.get('standing', '')} | {t.get('delinquency_tier', '')}",
            level=2,
        )
        for run in h.runs:
            run.font.color.rgb = navy
            run.font.size = Pt(10.5)

        cmp_obj = t.get("previous_term_comparison")
        if isinstance(cmp_obj, dict):
            pc = doc.add_paragraph()
            rc_lbl = pc.add_run("Prior-Semester Comparison: ")
            rc_lbl.bold = True
            rc_lbl.font.size = Pt(8.2)
            rc_lbl.font.color.rgb = navy
            rc_val = pc.add_run(
                f"Standing [{cmp_obj.get('standing_transition', '')}] | "
                f"Delinquency [{cmp_obj.get('delinquency_transition', '')}] | "
                f"GWA [{cmp_obj.get('gwa_trend_label', 'N/A')}]"
            )
            rc_val.font.size = Pt(8.2)

        headers = ["Course Code", "Course Title", "Units", "Section", "Mid", "Fin", "AFG", "Grade", "Remarks", "Status"]
        enrs = t.get("enrollments") or []
        tbl = doc.add_table(rows=max(1, len(enrs)) + 1, cols=len(headers))
        tbl.style = "Table Grid"
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        for c_i, hdr in enumerate(headers):
            cell = tbl.cell(0, c_i)
            _shade_cell(cell, "1E3A8A")
            cell.text = hdr
            if cell.paragraphs and cell.paragraphs[0].runs:
                cell.paragraphs[0].runs[0].bold = True
                cell.paragraphs[0].runs[0].font.size = Pt(7.5)
                cell.paragraphs[0].runs[0].font.color.rgb = RGBColor(255, 255, 255)

        for r_i, enr in enumerate(enrs, start=1):
            is_gated = bool(enr.get("survey_gated"))
            vals = [
                str(enr.get("course_code") or ""),
                str(enr.get("course_title") or ""),
                _fmt_num(enr.get("units"), 1),
                str(enr.get("section") or ""),
                _fmt_num(enr.get("midterm_grade"), 2, "-"),
                "-" if is_gated else _fmt_num(enr.get("final_grade"), 2, "-"),
                "-" if is_gated else _fmt_num(enr.get("afg_rounded"), 0, "-"),
                "-" if is_gated else str(enr.get("transmuted_grade") or "-"),
                str(enr.get("remarks") or ""),
                str(enr.get("record_status") or ""),
            ]
            for c_i, val in enumerate(vals):
                cell = tbl.cell(r_i, c_i)
                if r_i % 2 == 0:
                    _shade_cell(cell, "F8FAFC")
                cell.text = val
                if cell.paragraphs and cell.paragraphs[0].runs:
                    cell.paragraphs[0].runs[0].font.size = Pt(7.3)

        # CLO Breakdown for this term
        clo_p = doc.add_paragraph()
        r_clo_h = clo_p.add_run("Course Learning Outcome (CLO) Performance Breakdown\n")
        r_clo_h.bold = True
        r_clo_h.font.size = Pt(8)
        r_clo_h.font.color.rgb = slate
        for enr in enrs:
            clo_perf = enr.get("clo_performance") if isinstance(enr.get("clo_performance"), dict) else {}
            prefix = f"{enr.get('course_code', '')} ({enr.get('section', '')}): "
            if clo_perf.get("has_clo_mapping"):
                clo_line = f"{clo_perf.get('summary_label', '')}"
                parts = [
                    f"{c.get('co_id')}: {_fmt_num(c.get('student_score_pct'), 1)}% [{c.get('status')}]"
                    for c in (clo_perf.get("clos") or [])
                ]
                if parts:
                    clo_line += " — " + "; ".join(parts)
            else:
                clo_line = str(clo_perf.get("fallback_message") or "No CLO mapping recorded yet")
            r_line = clo_p.add_run(f"• {prefix}{clo_line}\n")
            r_line.font.size = Pt(7.4)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 3. XLSX Summary Exporter (openpyxl, 2 sheets)
# ---------------------------------------------------------------------------

def export_program_monitoring_summary_xlsx(directory_payload: Dict[str, Any]) -> bytes:
    """
    Renders a white-paper 2-sheet Excel (.xlsx) workbook:
      1. Student Monitoring Summary
      2. At-Risk & Irregular Breakdown
    Includes PST timestamp and explicit unofficial monitoring notice.
    """
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    navy_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
    alert_fill = PatternFill(start_color="FEF2F2", end_color="FEF2F2", fill_type="solid")
    sub_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=9.5)
    banner_font = Font(color="991B1B", bold=True, size=9)
    title_font = Font(color="1E3A8A", bold=True, size=12)

    gen_pst = _pst_timestamp(directory_payload)
    scope_lbl = str(directory_payload.get("scope_label") or directory_payload.get("scope") or "")
    pol = directory_payload.get("policy") if isinstance(directory_payload.get("policy"), dict) else {}
    students = list(directory_payload.get("students") or [])

    def _auto_fit(ws, max_width: int = 46) -> None:
        for col in ws.columns:
            length = 0
            col_letter = get_column_letter(col[0].column)
            for cell in col:
                if cell.value is not None:
                    length = max(length, len(str(cell.value)))
            ws.column_dimensions[col_letter].width = min(max(length + 3, 12), max_width)

    def _write_whitepaper_top(ws, sheet_title: str, num_cols: int) -> int:
        ws.append([UNOFFICIAL_WATERMARK_TEXT])
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=num_cols)
        c1 = ws.cell(1, 1)
        c1.font = banner_font
        c1.fill = alert_fill
        c1.alignment = Alignment(horizontal="center", vertical="center")

        ws.append([f"USeP College of Engineering — {sheet_title}"])
        ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=num_cols)
        ws.cell(2, 1).font = title_font

        ws.append([f"Scope: {scope_lbl} | Generated: {gen_pst} | Policy: {pol.get('policy_name', 'Default')}"])
        ws.merge_cells(start_row=3, start_column=1, end_row=3, end_column=num_cols)
        ws.cell(3, 1).font = Font(size=9, color="475569")
        ws.cell(3, 1).fill = sub_fill
        ws.append([])
        return 5

    # Sheet 1: Student Monitoring Summary
    ws1 = wb.active
    ws1.title = "Student Monitoring Summary"
    s1_headers = [
        "Student ID",
        "Student Name",
        "Program",
        "Year Level",
        "Standing",
        "Delinquency Tier",
        "CGWA",
        "Units Earned",
        "Units Failed",
        "Units Dropped",
        "Units INC",
        "Completion %",
        "Residency",
        "Residency Alert",
        "Prior-Term GWA Trend",
    ]
    h_row = _write_whitepaper_top(ws1, "Student Monitoring Summary", len(s1_headers))
    ws1.append(s1_headers)
    for c_idx in range(1, len(s1_headers) + 1):
        cell = ws1.cell(h_row, c_idx)
        cell.fill = navy_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for s in students:
        cmp_obj = s.get("previous_term_comparison") if isinstance(s.get("previous_term_comparison"), dict) else {}
        ws1.append([
            s.get("student_id", ""),
            s.get("student_name", ""),
            s.get("program_code", ""),
            s.get("year_level", ""),
            s.get("standing", ""),
            s.get("delinquency_tier", ""),
            s.get("cgwa") if s.get("cgwa") is not None else "N/A",
            s.get("total_units_earned", 0.0),
            s.get("total_units_failed", 0.0),
            s.get("total_units_dropped", 0.0),
            s.get("total_units_inc", 0.0),
            s.get("completion_pct", 0.0),
            s.get("residency_label", ""),
            "Yes" if s.get("residency_alert") else "No",
            cmp_obj.get("gwa_trend_label") or "N/A",
        ])

    ws1.freeze_panes = f"A{h_row + 1}"
    _auto_fit(ws1)

    # Sheet 2: At-Risk & Irregular Breakdown
    ws2 = wb.create_sheet(title="At-Risk & Irregular Breakdown")
    s2_headers = [
        "Student ID",
        "Student Name",
        "Program",
        "Year Level",
        "Standing",
        "Delinquency Tier",
        "Residency Alert",
        "Standing Reasons",
        "Policy Delinquency Basis",
        "Prior-Term Standing Delta",
        "Prior-Term Delinquency Delta",
    ]
    h_row2 = _write_whitepaper_top(ws2, "At-Risk & Irregular Breakdown", len(s2_headers))
    ws2.append(s2_headers)
    for c_idx in range(1, len(s2_headers) + 1):
        cell = ws2.cell(h_row2, c_idx)
        cell.fill = navy_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    at_risk = [
        s for s in students
        if s.get("standing") == "Irregular"
        or s.get("delinquency_tier") not in ("Good Standing", "", None)
        or bool(s.get("residency_alert"))
    ]
    for s in at_risk:
        cmp_obj = s.get("previous_term_comparison") if isinstance(s.get("previous_term_comparison"), dict) else {}
        ws2.append([
            s.get("student_id", ""),
            s.get("student_name", ""),
            s.get("program_code", ""),
            s.get("year_level", ""),
            s.get("standing", ""),
            s.get("delinquency_tier", ""),
            "Yes" if s.get("residency_alert") else "No",
            "; ".join(str(x) for x in (s.get("standing_reasons") or [])) or "None",
            s.get("delinquency_basis", ""),
            cmp_obj.get("standing_transition") or "N/A",
            cmp_obj.get("delinquency_transition") or "N/A",
        ])

    ws2.freeze_panes = f"A{h_row2 + 1}"
    _auto_fit(ws2)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
