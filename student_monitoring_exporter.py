"""
White-Paper Exporters for Student Academic Monitoring & Unofficial Transcript (TOR).

Produces institutional, white-paper, PST-stamped exports carrying an explicit
unofficial monitoring disclaimer banner on every page / workbook:
  - export_student_tor_pdf(tor_record)                 -> bytes (fpdf2, Latin-1 sanitized)
  - export_student_tor_docx(tor_record)                -> bytes (python-docx)
  - export_program_monitoring_summary_xlsx(dir_payload)-> bytes (openpyxl, 2 sheets)
  - export_program_monitoring_summary_pdf(dir_payload) -> bytes (fpdf2, landscape)
"""

from __future__ import annotations

import io
import math
import re
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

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


def _format_enrollment_source_status(enr: Dict[str, Any]) -> str:
    """Returns a clear provenance label for the TOR Status / Source column."""
    if enr.get("is_manual"):
        ver = str(enr.get("verification_status") or enr.get("record_status") or "Faculty Encoded").strip()
        return f"Manual Entry ({ver})"
    return "Class Record"


def _format_manual_detail_subline(enr: Dict[str, Any]) -> str:
    """Formats optional institution, notes, and audit attribution for manual grade rows."""
    if not enr.get("is_manual"):
        return ""
    parts: List[str] = ["Source: Manual Entry"]
    inst = str(enr.get("source_institution") or "").strip()
    if inst:
        parts.append(f"Institution: {inst}")
    notes = str(enr.get("notes") or "").strip()
    if notes:
        parts.append(f"Notes: {notes}")
    enc = enr.get("encoded_by")
    enc_name = ""
    if isinstance(enc, dict):
        enc_name = str(enc.get("full_name") or enc.get("username") or "").strip()
    elif enc:
        enc_name = str(enc).strip()
    enc_pst = str(enr.get("encoded_at_pst") or "").strip()
    if enc_name:
        parts.append(f"Encoded by {enc_name}" + (f" ({enc_pst})" if enc_pst else ""))
    return " | ".join(parts)


SOURCE_LEGEND_TEXT = (
    "Source Legend:  [Class Record] Auto-synced read-only from Consolidated Class Record.  "
    "[Manual Entry] Adviser- or leadership-encoded external, transferred, or historical grade "
    "(non-destructive overlay; does not alter Class Records)."
)


def _resolve_cohort_groups(directory_payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    Returns non-empty cohort groups from `directory_payload["cohort_groups"]`,
    falling back to grouping `directory_payload["students"]` using the engine's
    `parse_student_id_cohort` (newest-first, `OTHER` last, natural ID suffix order).
    """
    raw_groups = directory_payload.get("cohort_groups")
    if isinstance(raw_groups, list):
        non_empty = [
            g for g in raw_groups
            if isinstance(g, dict) and (g.get("students") or [])
        ]
        if non_empty or not (directory_payload.get("students") or []):
            return non_empty

    students = list(directory_payload.get("students") or [])
    if not students:
        return []

    from student_monitoring_engine import _cohort_group_sort_key, parse_student_id_cohort

    buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    meta_map: Dict[str, Dict[str, Any]] = {}
    for st in students:
        if not isinstance(st, dict):
            continue
        parsed = parse_student_id_cohort(str(st.get("student_id") or ""))
        ck = str(st.get("cohort_key") or parsed["cohort_key"])
        if ck not in meta_map:
            meta_map[ck] = {
                "cohort_key": ck,
                "cohort_label": str(st.get("cohort_label") or parsed["cohort_label"]),
                "cohort_year": st.get("cohort_year") if st.get("cohort_year") is not None else parsed["cohort_year"],
                "is_unclassified": bool(st.get("is_unclassified")) if "is_unclassified" in st else bool(parsed["is_unclassified"]),
            }
        enriched = dict(st)
        enriched.setdefault("id_suffix_num", parsed["id_suffix_num"])
        buckets[ck].append(enriched)

    groups: List[Dict[str, Any]] = []
    for ck in sorted(
        buckets.keys(),
        key=lambda k: _cohort_group_sort_key(
            meta_map[k]["cohort_year"],
            meta_map[k]["is_unclassified"],
            k,
            batch_order="newest",
        ),
    ):
        grp_students = sorted(
            buckets[ck],
            key=lambda r: (
                0 if r.get("id_suffix_num") is not None else 1,
                r.get("id_suffix_num") if r.get("id_suffix_num") is not None else 0,
                str(r.get("student_id") or "").lower(),
            ),
        )
        total = len(grp_students)
        reg = sum(1 for r in grp_students if r.get("standing") == "Regular")
        irreg = sum(1 for r in grp_students if r.get("standing") == "Irregular")
        m = meta_map[ck]
        groups.append({
            "cohort_key": m["cohort_key"],
            "cohort_label": m["cohort_label"],
            "cohort_year": m["cohort_year"],
            "is_unclassified": m["is_unclassified"],
            "total_students": total,
            "regular_count": reg,
            "irregular_count": irreg,
            "good_standing_count": sum(1 for r in grp_students if r.get("delinquency_tier") == "Good Standing"),
            "warning_count": sum(1 for r in grp_students if r.get("delinquency_tier") == "Warning"),
            "probation_count": sum(1 for r in grp_students if r.get("delinquency_tier") == "Probation"),
            "dismissal_count": sum(
                1 for r in grp_students
                if r.get("delinquency_tier") in ("Dismissed from the Academic Unit", "Dismissal / Under Advisement")
            ),
            "residency_alert_count": sum(1 for r in grp_students if r.get("residency_alert")),
            "on_loa_count": sum(1 for r in grp_students if r.get("is_on_approved_loa")),
            "summary_text": f"{total} student{'s' if total != 1 else ''} \u2022 {reg} Regular \u2022 {irreg} Irregular",
            "students": grp_students,
        })
    return groups


def _student_remarks_text(student: Dict[str, Any]) -> str:
    """Returns concise remarks string for exports, never blank for clean standing."""
    summary = str(student.get("remarks_summary") or "").strip()
    if summary:
        return summary
    items = student.get("remarks_items")
    if isinstance(items, list) and items:
        return "; ".join(str(x).strip() for x in items if str(x).strip())
    parts: List[str] = []
    for r in (student.get("standing_reasons") or []):
        txt = str(r or "").strip()
        if txt and txt not in parts:
            parts.append(txt)
    del_tier = str(student.get("delinquency_tier") or "Good Standing")
    if del_tier != "Good Standing":
        basis = str(student.get("delinquency_basis") or "").strip()
        if basis and basis not in parts:
            parts.append(basis)
    if student.get("is_on_approved_loa"):
        if "On Approved LOA" not in parts:
            parts.append("On Approved LOA")
    loa_excl = float(student.get("loa_excluded_years") or 0.0)
    if loa_excl > 0.0:
        yr_u = "yr" if loa_excl <= 1.0 + 1e-6 else "yrs"
        excl_txt = f"LOA excluded: {loa_excl:.1f} {yr_u}"
        if excl_txt not in parts:
            parts.append(excl_txt)
    if student.get("residency_alert"):
        res_lbl = str(student.get("residency_label") or "").strip()
        res_txt = f"Residency alert: {res_lbl}" if res_lbl else "Residency alert"
        if res_txt not in parts:
            parts.append(res_txt)
    return "; ".join(parts) if parts else "Regular \u2022 Good Standing"


def _format_residency_cell_text(student: Dict[str, Any], multiline: bool = True) -> str:
    """Formats Residency column text including counted residency and LOA exclusion note."""
    res_lbl = str(student.get("residency_label") or "").strip()
    counted_val = student.get("counted_residency_years")
    if counted_val is None:
        counted_val = student.get("residency_years")
    excl_yrs = float(student.get("loa_excluded_years") or 0.0)
    excl_sems = int(student.get("loa_excluded_semesters") or 0)
    sep = "\n" if multiline else " "
    parts: List[str] = []
    if res_lbl:
        parts.append(res_lbl)
    elif counted_val is not None:
        parts.append(f"{_fmt_num(counted_val, 1)} yrs")
    if excl_yrs > 0.0:
        yr_u = "yr" if excl_yrs <= 1.0 + 1e-6 else "yrs"
        sem_lbl = f"{excl_sems} sem" if excl_sems == 1 else f"{excl_sems} sems"
        parts.append(f"({excl_yrs:.1f} {yr_u} / {sem_lbl} LOA excl.)" if excl_sems else f"({excl_yrs:.1f} {yr_u} LOA excl.)")
    if student.get("is_on_approved_loa"):
        parts.append("[On Approved LOA]")
    if student.get("exceeds_loa_allowance"):
        parts.append("[LOA Limit Exceeded]")
    return sep.join(parts) if parts else "-"


def _format_tor_residency_summary_line(tor_record: Dict[str, Any]) -> str:
    """Builds transparent Residency Summary string for TOR PDF/DOCX exports."""
    counted = tor_record.get("counted_residency_years")
    if counted is None:
        counted = tor_record.get("residency_years")
    excl_yrs = float(tor_record.get("loa_excluded_years") or 0.0)
    excl_sems = int(tor_record.get("loa_excluded_semesters") or 0)
    cal_span = tor_record.get("calendar_span_years")
    if cal_span is None:
        cal_span = float(counted or 0.0) + excl_yrs
    sem_word = "sem" if excl_sems == 1 else "sems"
    line = (
        f"Residency Summary: Counted Residency: {_fmt_num(counted, 1)} yrs "
        f"({tor_record.get('residency_label', '')}) | "
        f"Approved LOA Excluded: {excl_yrs:.1f} yrs ({excl_sems} {sem_word}) | "
        f"Total Calendar Span: {_fmt_num(cal_span, 1)} yrs"
    )
    if tor_record.get("pending_loa_semesters"):
        p_n = int(tor_record.get("pending_loa_semesters") or 0)
        line += f" | Pending LOA: {p_n} {'sem' if p_n == 1 else 'sems'} (not deducted)"
    if tor_record.get("exceeds_loa_allowance") and tor_record.get("loa_allowance_warning"):
        line += f" | WARNING: {tor_record['loa_allowance_warning']}"
    return line


def _format_loa_banner_details(t: Dict[str, Any]) -> Tuple[str, str]:
    """Returns `(banner_title, detail_text)` for a pure LOA term card."""
    loa_rec = t.get("loa_record") if isinstance(t.get("loa_record"), dict) else {}
    loa_status = str(t.get("loa_status") or loa_rec.get("loa_status") or "Approved LOA")
    if loa_status == "Approved LOA":
        banner_title = "APPROVED LEAVE OF ABSENCE (NOT COUNTED IN RESIDENCY)"
    else:
        banner_title = "PENDING LEAVE OF ABSENCE (RESIDENCY NOT DEDUCTED)"
    dur_lbl = str(t.get("loa_duration_label") or loa_rec.get("duration_label") or "").strip()
    if not dur_lbl:
        dur_type = str(loa_rec.get("duration_type") or "1_semester")
        if dur_type == "1_school_year":
            dur_lbl = "1 School Year (-1.0 yr)" if loa_status == "Approved LOA" else "1 School Year (Pending)"
        elif str(t.get("semester") or "") == "Midyear Term":
            dur_lbl = "Midyear (Supplemental)"
        else:
            dur_lbl = "1 Semester (-0.5 yr)" if loa_status == "Approved LOA" else "1 Semester (Pending)"
    parts: List[str] = [f"Duration: {dur_lbl}"]
    ref_no = str(loa_rec.get("reference_no") or "").strip()
    if ref_no:
        parts.append(f"Ref/Memo No.: {ref_no}")
    app_date = str(loa_rec.get("approval_date") or "").strip()
    if app_date:
        parts.append(f"Approval Date: {app_date}")
    ret_term = str(loa_rec.get("return_term") or "").strip()
    if ret_term:
        parts.append(f"Return Term: {ret_term}")
    cat = str(loa_rec.get("category") or "").strip()
    if cat:
        parts.append(f"Category: {cat}")
    rem = str(loa_rec.get("remarks") or "").strip()
    if rem:
        parts.append(f"Remarks: {rem}")
    att = str(loa_rec.get("attachment_filename") or "").strip()
    if att:
        parts.append(f"Attachment: {att}")
    return banner_title, " | ".join(parts)


def _estimate_wrapped_lines(text: Any, col_width_chars: float) -> int:
    """Estimates line count for Excel row height sizing when wrap_text=True."""
    if text is None:
        return 1
    raw = str(text)
    if not raw:
        return 1
    usable = max(8.0, float(col_width_chars) - 2.0)
    total = 0
    for paragraph in raw.split("\n"):
        if not paragraph:
            total += 1
            continue
        # Approximate character wrapping respecting word boundaries
        words = paragraph.split(" ")
        cur = 0
        lines = 1
        for w in words:
            wlen = len(w)
            if wlen > usable:
                if cur > 0:
                    lines += 1
                    cur = 0
                lines += max(1, math.ceil(wlen / usable)) - 1
                cur = int(wlen % usable) or int(usable)
            elif cur == 0:
                cur = wlen
            elif cur + 1 + wlen <= usable:
                cur += 1 + wlen
            else:
                lines += 1
                cur = wlen
        total += lines
    return max(1, total)


def _pdf_count_wrapped_lines(pdf: Any, text: str, usable_w: float, line_h: float) -> int:
    """Counts exact wrapped lines using fpdf2 dry_run metrics (with safe fallback)."""
    if not text:
        return 1
    try:
        lines = pdf.multi_cell(usable_w, line_h, text, dry_run=True, output="LINES")
        return max(1, len(lines))
    except Exception:
        approx_chars = max(6.0, usable_w / max(1.0, pdf.font_size * 0.52))
        return _estimate_wrapped_lines(text, approx_chars)


def _pdf_measure_row_height(
    pdf: Any,
    values: List[str],
    widths: List[float],
    line_h: float = 3.5,
    pad_x: float = 1.0,
    pad_y: float = 1.0,
    min_h: float = 4.8,
) -> float:
    max_lines = 1
    for v, w in zip(values, widths):
        n = _pdf_count_wrapped_lines(pdf, v, max(2.0, w - 2.0 * pad_x), line_h)
        if n > max_lines:
            max_lines = n
    return max(min_h, max_lines * line_h + 2.0 * pad_y)


def _pdf_draw_wrapped_row(
    pdf: Any,
    values: List[str],
    widths: List[float],
    aligns: List[str],
    line_h: float = 3.5,
    pad_x: float = 1.0,
    pad_y: float = 1.0,
    min_h: float = 4.8,
    fill: bool = False,
    fill_rgb: Tuple[int, int, int] = (255, 255, 255),
    draw_rgb: Tuple[int, int, int] = (203, 213, 225),
    text_rgb: Tuple[int, int, int] = (15, 23, 42),
    row_h_override: Optional[float] = None,
) -> float:
    """
    Draws a single table row where every cell wraps cleanly inside its bordered box
    with uniform row height and proper `set_xy` restoration.
    """
    row_h = (
        row_h_override
        if row_h_override is not None
        else _pdf_measure_row_height(pdf, values, widths, line_h=line_h, pad_x=pad_x, pad_y=pad_y, min_h=min_h)
    )
    x_start = pdf.l_margin
    y_start = pdf.get_y()
    pdf.set_draw_color(*draw_rgb)
    pdf.set_fill_color(*fill_rgb)
    pdf.set_text_color(*text_rgb)

    cur_x = x_start
    for v, w, al in zip(values, widths, aligns):
        pdf.rect(cur_x, y_start, w, row_h, style="DF" if fill else "D")
        if v:
            pdf.set_xy(cur_x + pad_x, y_start + pad_y)
            pdf.multi_cell(max(2.0, w - 2.0 * pad_x), line_h, v, border=0, align=al)
        cur_x += w

    pdf.set_xy(x_start, y_start + row_h)
    return row_h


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
    pdf.set_text_color(30, 58, 138)
    pdf.multi_cell(
        usable_w,
        4.2,
        _latin1(_format_tor_residency_summary_line(tor_record)),
        border="LRB",
        fill=True,
        new_x="LMARGIN",
        new_y="NEXT",
    )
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

    col_headers = ["Code", "Course Title", "Units", "Sec", "Mid", "Fin", "AFG", "Grade", "Remarks", "Status / Source"]
    col_widths = [18, 44, 10, 15, 11, 11, 12, 13, 19, 37]  # sum = 190 mm

    for t in terms:
        if pdf.get_y() > 245:
            pdf.add_page()

        # Pure Leave of Absence (LOA) banner block (zero course rows)
        if t.get("is_loa_term"):
            loa_status = str(t.get("loa_status") or "Approved LOA")
            is_app = (loa_status == "Approved LOA")
            banner_title, detail_txt = _format_loa_banner_details(t)
            pdf.set_fill_color(240, 249, 255) if is_app else pdf.set_fill_color(255, 251, 235)
            pdf.set_draw_color(14, 116, 144) if is_app else pdf.set_draw_color(217, 119, 6)
            pdf.set_text_color(12, 74, 110) if is_app else pdf.set_text_color(146, 64, 14)
            pdf.set_font("Helvetica", "B", 8.2)
            pdf.cell(
                0,
                5.8,
                _latin1(f"  {t.get('term_label', '')}  |  {banner_title}"),
                border="LTR",
                fill=True,
                new_x="LMARGIN",
                new_y="NEXT",
            )
            pdf.set_font("Helvetica", "", 6.9)
            pdf.set_text_color(30, 41, 59)
            pdf.multi_cell(
                usable_w,
                4.2,
                _latin1(detail_txt),
                border="LR",
                fill=True,
                new_x="LMARGIN",
                new_y="NEXT",
            )
            pdf.set_font("Helvetica", "I", 6.5)
            pdf.set_text_color(71, 85, 105)
            pdf.multi_cell(
                usable_w,
                4.0,
                _latin1(
                    f"Standing Preserved: {t.get('standing', 'Regular')} | "
                    f"Delinquency: {t.get('delinquency_tier', 'Good Standing')} | "
                    f"{t.get('delinquency_basis', '')}"
                ),
                border="LRB",
                fill=True,
                new_x="LMARGIN",
                new_y="NEXT",
            )
            pdf.ln(2.5)
            continue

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

        # Prior-semester comparison callout (including post-LOA label when present)
        cmp_obj = t.get("previous_term_comparison")
        if isinstance(cmp_obj, dict):
            pdf.set_fill_color(248, 250, 252)
            pdf.set_draw_color(203, 213, 225)
            pdf.set_text_color(51, 65, 85)
            pdf.set_font("Helvetica", "I", 6.8)
            f_loa_lbl = str(cmp_obj.get("following_loa_label") or t.get("following_loa_label") or "").strip()
            cmp_txt = (
                f"Prior Term Delta: Standing [{cmp_obj.get('standing_transition', '')}] | "
                f"Delinquency [{cmp_obj.get('delinquency_transition', '')}] | "
                f"GWA [{cmp_obj.get('gwa_trend_label', 'N/A')}]"
            )
            if f_loa_lbl:
                cmp_txt += f" | [{f_loa_lbl}]"
            pdf.multi_cell(usable_w, 4.2, _latin1(cmp_txt), border=1, fill=True, new_x="LMARGIN", new_y="NEXT")

        # Grade table header
        pdf.set_fill_color(30, 58, 138)
        pdf.set_text_color(255, 255, 255)
        pdf.set_font("Helvetica", "B", 6.6)
        for h, w in zip(col_headers, col_widths):
            pdf.cell(w, 5.2, _latin1(h), border=1, align="C", fill=True)
        pdf.ln()

        # Course rows + CLO sub-rows
        col_aligns = ["L", "L", "C", "C", "C", "C", "C", "C", "L", "L"]
        for idx, enr in enumerate(t.get("enrollments") or []):
            is_gated = bool(enr.get("survey_gated"))
            vals = [
                _latin1(enr.get("course_code") or ""),
                _latin1(enr.get("course_title") or ""),
                _latin1(_fmt_num(enr.get("units"), 1)),
                _latin1(enr.get("section") or ""),
                _latin1(_fmt_num(enr.get("midterm_grade"), 2, "-")),
                _latin1("-" if is_gated else _fmt_num(enr.get("final_grade"), 2, "-")),
                _latin1("-" if is_gated else _fmt_num(enr.get("afg_rounded"), 0, "-")),
                _latin1("-" if is_gated else str(enr.get("transmuted_grade") or "-")),
                _latin1(enr.get("remarks") or ""),
                _latin1(_format_enrollment_source_status(enr)),
            ]
            pdf.set_font("Helvetica", "", 6.3)
            row_h = _pdf_measure_row_height(pdf, vals, col_widths, line_h=3.2, pad_x=0.8, pad_y=0.9, min_h=4.8)

            manual_detail = _format_manual_detail_subline(enr)
            clo_perf = enr.get("clo_performance") if isinstance(enr.get("clo_performance"), dict) else {}
            if clo_perf.get("has_clo_mapping"):
                clo_line = f"CLO Summary: {clo_perf.get('summary_label', '')}"
                clo_items = clo_perf.get("clos") or []
                detail_parts = [
                    f"{c_item.get('co_id', '')}: {_fmt_num(c_item.get('student_score_pct'), 1)}% "
                    f"({c_item.get('status', '')})"
                    for c_item in clo_items[:6]
                ]
                if detail_parts:
                    clo_line += " | " + "; ".join(detail_parts)
            else:
                clo_line = f"CLO Summary: {clo_perf.get('fallback_message') or 'No CLO mapping recorded yet'}"
            clo_text = _latin1(f"   {manual_detail}  ||  {clo_line}") if manual_detail else _latin1(f"   {clo_line}")
            pdf.set_font("Helvetica", "I", 5.9)
            clo_lines = _pdf_count_wrapped_lines(pdf, clo_text, usable_w - 1.6, 3.0)
            clo_h = max(3.8, clo_lines * 3.0 + 1.2)

            if pdf.get_y() + row_h + clo_h > pdf.page_break_trigger and pdf.get_y() > pdf.t_margin + 35:
                pdf.add_page()
                pdf.set_fill_color(30, 58, 138)
                pdf.set_text_color(255, 255, 255)
                pdf.set_font("Helvetica", "B", 6.6)
                for h, w in zip(col_headers, col_widths):
                    pdf.cell(w, 5.2, _latin1(h), border=1, align="C", fill=True)
                pdf.ln()

            fill = idx % 2 == 1
            pdf.set_font("Helvetica", "", 6.3)
            _pdf_draw_wrapped_row(
                pdf,
                vals,
                col_widths,
                col_aligns,
                line_h=3.2,
                pad_x=0.8,
                pad_y=0.9,
                min_h=4.8,
                fill=fill,
                fill_rgb=(248, 250, 252) if fill else (255, 255, 255),
                draw_rgb=(148, 163, 184),
                text_rgb=(15, 23, 42),
                row_h_override=row_h,
            )

            pdf.set_font("Helvetica", "I", 5.9)
            pdf.set_text_color(71, 85, 105)
            pdf.set_draw_color(148, 163, 184)
            pdf.multi_cell(usable_w, 3.0, clo_text, border="LRB", align="L", new_x="LMARGIN", new_y="NEXT")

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

    # Source Legend box
    if pdf.get_y() + 14.0 > pdf.page_break_trigger:
        pdf.add_page()
    pdf.set_fill_color(248, 250, 252)
    pdf.set_draw_color(203, 213, 225)
    pdf.set_text_color(51, 65, 85)
    pdf.set_font("Helvetica", "B", 6.5)
    pdf.multi_cell(
        usable_w,
        4.0,
        _latin1(SOURCE_LEGEND_TEXT),
        border=1,
        fill=True,
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.ln(1.8)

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

    p_res = doc.add_paragraph()
    rr_lbl = p_res.add_run("Residency Summary: ")
    rr_lbl.bold = True
    rr_lbl.font.size = Pt(8.5)
    rr_lbl.font.color.rgb = navy
    rr_body = _format_tor_residency_summary_line(tor_record).replace("Residency Summary: ", "", 1)
    rr_val = p_res.add_run(rr_body)
    rr_val.font.size = Pt(8.3)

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
        # Pure Leave of Absence (LOA) banner block (zero course rows)
        if t.get("is_loa_term"):
            loa_status = str(t.get("loa_status") or "Approved LOA")
            is_app = (loa_status == "Approved LOA")
            banner_title, detail_txt = _format_loa_banner_details(t)
            loa_tbl = doc.add_table(rows=1, cols=1)
            loa_tbl.style = "Table Grid"
            loa_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            lc = loa_tbl.cell(0, 0)
            _shade_cell(lc, "F0F9FF" if is_app else "FFFBEB")
            lp1 = lc.paragraphs[0]
            rt1 = lp1.add_run(f"{t.get('term_label', '')} — {banner_title}\n")
            rt1.bold = True
            rt1.font.size = Pt(9.0)
            rt1.font.color.rgb = RGBColor(12, 74, 110) if is_app else RGBColor(146, 64, 14)
            rt2 = lp1.add_run(f"{detail_txt}\n")
            rt2.font.size = Pt(8.0)
            rt3 = lp1.add_run(
                f"Standing Preserved: {t.get('standing', 'Regular')} | "
                f"Delinquency: {t.get('delinquency_tier', 'Good Standing')} | "
                f"{t.get('delinquency_basis', '')}"
            )
            rt3.italic = True
            rt3.font.size = Pt(7.6)
            rt3.font.color.rgb = slate
            doc.add_paragraph()
            continue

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
            f_loa_lbl = str(cmp_obj.get("following_loa_label") or t.get("following_loa_label") or "").strip()
            delta_txt = (
                f"Standing [{cmp_obj.get('standing_transition', '')}] | "
                f"Delinquency [{cmp_obj.get('delinquency_transition', '')}] | "
                f"GWA [{cmp_obj.get('gwa_trend_label', 'N/A')}]"
            )
            if f_loa_lbl:
                delta_txt += f" | [{f_loa_lbl}]"
            rc_val = pc.add_run(delta_txt)
            rc_val.font.size = Pt(8.2)

        headers = ["Course Code", "Course Title", "Units", "Section", "Mid", "Fin", "AFG", "Grade", "Remarks", "Status / Source"]
        col_widths_in = [0.70, 1.52, 0.40, 0.58, 0.44, 0.44, 0.44, 0.46, 1.00, 1.42]  # sum = 7.40 in
        enrs = t.get("enrollments") or []
        tbl = doc.add_table(rows=max(1, len(enrs)) + 1, cols=len(headers))
        tbl.style = "Table Grid"
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        tbl.autofit = False
        tbl_pr = tbl._tbl.tblPr
        if tbl_pr is not None:
            for existing_layout in tbl_pr.findall(qn("w:tblLayout")):
                tbl_pr.remove(existing_layout)
            tbl_pr.append(parse_xml(f'<w:tblLayout {nsdecls("w")} w:type="fixed"/>'))
            for existing_w in tbl_pr.findall(qn("w:tblW")):
                tbl_pr.remove(existing_w)
            tbl_pr.append(parse_xml(f'<w:tblW {nsdecls("w")} w:w="{int(round(sum(col_widths_in) * 1440))}" w:type="dxa"/>'))
        tbl_grid = tbl._tbl.find(qn("w:tblGrid"))
        if tbl_grid is not None:
            grid_cols = tbl_grid.findall(qn("w:gridCol"))
            for gc, w_in in zip(grid_cols, col_widths_in):
                gc.set(qn("w:w"), str(int(round(w_in * 1440))))

        def _set_cell_width_twips(c, w_in: float) -> None:
            tc_pr = c._tc.get_or_add_tcPr()
            for old in tc_pr.findall(qn("w:tcW")):
                tc_pr.remove(old)
            tc_pr.append(parse_xml(f'<w:tcW {nsdecls("w")} w:w="{int(round(w_in * 1440))}" w:type="dxa"/>'))

        for c_i, hdr in enumerate(headers):
            cell = tbl.cell(0, c_i)
            _set_cell_width_twips(cell, col_widths_in[c_i])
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
                _format_enrollment_source_status(enr),
            ]
            row_tr = tbl.rows[r_i]._tr.get_or_add_trPr()
            row_tr.append(OxmlElement("w:cantSplit"))
            for c_i, val in enumerate(vals):
                cell = tbl.cell(r_i, c_i)
                _set_cell_width_twips(cell, col_widths_in[c_i])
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
            manual_detail = _format_manual_detail_subline(enr)
            if manual_detail:
                r_md = clo_p.add_run(f"    {manual_detail}\n")
                r_md.italic = True
                r_md.font.size = Pt(7.0)
                r_md.font.color.rgb = slate

    # Source Legend box at the bottom of the DOCX TOR
    legend_tbl = doc.add_table(rows=1, cols=1)
    legend_tbl.style = "Table Grid"
    legend_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    l_cell = legend_tbl.cell(0, 0)
    _shade_cell(l_cell, "F8FAFC")
    lp = l_cell.paragraphs[0]
    lr_lbl = lp.add_run("Source Legend: ")
    lr_lbl.bold = True
    lr_lbl.font.size = Pt(7.8)
    lr_lbl.font.color.rgb = navy
    lr_body = lp.add_run(
        "[Class Record] Auto-synced read-only from Consolidated Class Record. "
        "[Manual Entry] Adviser- or leadership-encoded external, transferred, or historical grade "
        "(non-destructive overlay; does not alter Class Records)."
    )
    lr_body.font.size = Pt(7.6)
    lr_body.font.color.rgb = slate

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 3. XLSX Summary Exporter (openpyxl, 2 sheets)
# ---------------------------------------------------------------------------

def export_program_monitoring_summary_xlsx(directory_payload: Dict[str, Any]) -> bytes:
    """
    Renders a white-paper 2-sheet Excel (.xlsx) workbook grouped by admission cohort:
      1. Student Monitoring Summary
      2. At-Risk & Irregular Breakdown
    Includes ID Batch / Cohort and wrapped Remarks columns, PST timestamp, and
    explicit unofficial monitoring notice.
    """
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    navy_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
    alert_fill = PatternFill(start_color="FEF2F2", end_color="FEF2F2", fill_type="solid")
    sub_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    cohort_fill = PatternFill(start_color="DBEAFE", end_color="DBEAFE", fill_type="solid")
    zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")

    header_font = Font(color="FFFFFF", bold=True, size=9.5)
    banner_font = Font(color="991B1B", bold=True, size=9)
    title_font = Font(color="1E3A8A", bold=True, size=12)
    cohort_font = Font(color="1E3A8A", bold=True, size=9.5)
    data_font = Font(color="0F172A", size=9)
    empty_font = Font(color="64748B", italic=True, size=9)

    thin_side = Side(style="thin", color="CBD5E1")
    cohort_side = Side(style="thin", color="93C5FD")
    data_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    cohort_border = Border(left=cohort_side, right=cohort_side, top=cohort_side, bottom=cohort_side)

    wrap_top_left = Alignment(horizontal="left", vertical="top", wrap_text=True)
    wrap_top_center = Alignment(horizontal="center", vertical="top", wrap_text=True)

    gen_pst = _pst_timestamp(directory_payload)
    scope_lbl = str(directory_payload.get("scope_label") or directory_payload.get("scope") or "")
    pol = directory_payload.get("policy") if isinstance(directory_payload.get("policy"), dict) else {}
    cohort_groups = _resolve_cohort_groups(directory_payload)

    def _fit_columns_and_heights(
        ws,
        min_widths: Dict[int, float],
        max_widths: Dict[int, float],
        default_max_width: float = 34.0,
        data_start_row: int = 6,
    ) -> None:
        merged_coords = set()
        for rng in ws.merged_cells.ranges:
            for r in range(rng.min_row, rng.max_row + 1):
                for c in range(rng.min_col, rng.max_col + 1):
                    merged_coords.add((r, c))

        col_widths: Dict[int, float] = {}
        for col_idx in range(1, ws.max_column + 1):
            col_letter = get_column_letter(col_idx)
            longest = 0
            for row_idx in range(1, ws.max_row + 1):
                if (row_idx, col_idx) in merged_coords:
                    continue
                val = ws.cell(row_idx, col_idx).value
                if val is not None:
                    for part in str(val).split("\n"):
                        longest = max(longest, len(part))
            min_w = min_widths.get(col_idx, 12.0)
            max_w = max_widths.get(col_idx, default_max_width)
            computed = min(max(longest + 3.0, min_w), max_w)
            ws.column_dimensions[col_letter].width = computed
            col_widths[col_idx] = computed

        for row_idx in range(data_start_row, ws.max_row + 1):
            # Skip cohort header merged rows (height set explicitly when inserted)
            if (row_idx, 1) in merged_coords:
                continue
            max_lines = 1
            for col_idx in range(1, ws.max_column + 1):
                val = ws.cell(row_idx, col_idx).value
                if val is not None:
                    max_lines = max(max_lines, _estimate_wrapped_lines(val, col_widths.get(col_idx, 16.0)))
            ws.row_dimensions[row_idx].height = min(180.0, max(19.0, max_lines * 13.0 + 6.0))

    def _write_whitepaper_top(ws, sheet_title: str, num_cols: int) -> int:
        ws.append([UNOFFICIAL_WATERMARK_TEXT])
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=num_cols)
        c1 = ws.cell(1, 1)
        c1.font = banner_font
        c1.fill = alert_fill
        c1.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.row_dimensions[1].height = 20

        ws.append([f"USeP College of Engineering — {sheet_title}"])
        ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=num_cols)
        ws.cell(2, 1).font = title_font
        ws.row_dimensions[2].height = 22

        kpis_xlsx = directory_payload.get("kpis") if isinstance(directory_payload.get("kpis"), dict) else {}
        on_loa_kpi = kpis_xlsx.get("on_loa")
        meta_line = f"Scope: {scope_lbl} | Generated: {gen_pst} | Policy: {pol.get('policy_name', 'Default')}"
        if on_loa_kpi is not None:
            meta_line += f" | On Approved LOA: {on_loa_kpi}"
        ws.append([meta_line])
        ws.merge_cells(start_row=3, start_column=1, end_row=3, end_column=num_cols)
        ws.cell(3, 1).font = Font(size=9, color="475569")
        ws.cell(3, 1).fill = sub_fill
        ws.row_dimensions[3].height = 18
        ws.append([])
        return 5

    def _append_cohort_header_row(ws, num_cols: int, text: str) -> None:
        r_idx = ws.max_row + 1
        ws.append([text])
        ws.merge_cells(start_row=r_idx, start_column=1, end_row=r_idx, end_column=num_cols)
        for c_idx in range(1, num_cols + 1):
            c = ws.cell(r_idx, c_idx)
            c.fill = cohort_fill
            c.border = cohort_border
        head_cell = ws.cell(r_idx, 1)
        head_cell.font = cohort_font
        head_cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        ws.row_dimensions[r_idx].height = 22

    # Sheet 1: Student Monitoring Summary
    ws1 = wb.active
    ws1.title = "Student Monitoring Summary"
    s1_headers = [
        "ID Batch / Cohort",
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
        "Remarks",
    ]
    h_row = _write_whitepaper_top(ws1, "Student Monitoring Summary", len(s1_headers))
    ws1.append(s1_headers)
    ws1.row_dimensions[h_row].height = 28
    for c_idx in range(1, len(s1_headers) + 1):
        cell = ws1.cell(h_row, c_idx)
        cell.fill = navy_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = data_border

    s1_center_cols = {4, 5, 6, 8, 9, 10, 11, 12, 13, 15}
    any_s1 = False
    for grp in cohort_groups:
        grp_students = list(grp.get("students") or [])
        if not grp_students:
            continue
        any_s1 = True
        grp_label = str(grp.get("cohort_label") or grp.get("cohort_key") or "Other / Unclassified IDs")
        grp_summary = str(grp.get("summary_text") or f"{len(grp_students)} student{'s' if len(grp_students) != 1 else ''}")
        _append_cohort_header_row(ws1, len(s1_headers), f"{grp_label} \u2014 {grp_summary}")
        for idx, s in enumerate(grp_students):
            cmp_obj = s.get("previous_term_comparison") if isinstance(s.get("previous_term_comparison"), dict) else {}
            row_vals = [
                str(s.get("cohort_label") or grp_label),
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
                _format_residency_cell_text(s, multiline=True),
                "Yes" if s.get("residency_alert") else "No",
                cmp_obj.get("gwa_trend_label") or "N/A",
                _student_remarks_text(s),
            ]
            r_idx = ws1.max_row + 1
            ws1.append(row_vals)
            for c_idx in range(1, len(s1_headers) + 1):
                c = ws1.cell(r_idx, c_idx)
                c.font = data_font
                c.border = data_border
                if idx % 2 == 1:
                    c.fill = zebra_fill
                c.alignment = wrap_top_center if c_idx in s1_center_cols else wrap_top_left

    if not any_s1:
        r_idx = ws1.max_row + 1
        ws1.append(["No students matched the current monitoring filters."])
        ws1.merge_cells(start_row=r_idx, start_column=1, end_row=r_idx, end_column=len(s1_headers))
        c = ws1.cell(r_idx, 1)
        c.font = empty_font
        c.alignment = Alignment(horizontal="center", vertical="center")
        ws1.row_dimensions[r_idx].height = 22

    ws1.freeze_panes = f"A{h_row + 1}"
    _fit_columns_and_heights(
        ws1,
        min_widths={1: 24, 2: 14, 3: 24, 7: 22, 16: 22, 17: 44},
        max_widths={1: 30, 3: 32, 7: 28, 16: 30, 17: 56},
        default_max_width=24.0,
        data_start_row=h_row + 1,
    )

    # Sheet 2: At-Risk & Irregular Breakdown
    ws2 = wb.create_sheet(title="At-Risk & Irregular Breakdown")
    s2_headers = [
        "ID Batch / Cohort",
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
        "Remarks",
    ]
    h_row2 = _write_whitepaper_top(ws2, "At-Risk & Irregular Breakdown", len(s2_headers))
    ws2.append(s2_headers)
    ws2.row_dimensions[h_row2].height = 28
    for c_idx in range(1, len(s2_headers) + 1):
        cell = ws2.cell(h_row2, c_idx)
        cell.fill = navy_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = data_border

    s2_center_cols = {4, 5, 6, 8}
    any_at_risk = False
    for grp in cohort_groups:
        grp_at_risk = [
            s for s in (grp.get("students") or [])
            if s.get("standing") == "Irregular"
            or s.get("delinquency_tier") not in ("Good Standing", "", None)
            or bool(s.get("residency_alert"))
        ]
        if not grp_at_risk:
            continue
        any_at_risk = True
        grp_label = str(grp.get("cohort_label") or grp.get("cohort_key") or "Other / Unclassified IDs")
        n_ar = len(grp_at_risk)
        reg_ar = sum(1 for r in grp_at_risk if r.get("standing") == "Regular")
        irreg_ar = sum(1 for r in grp_at_risk if r.get("standing") == "Irregular")
        ar_summary = f"{n_ar} student{'s' if n_ar != 1 else ''} \u2022 {reg_ar} Regular \u2022 {irreg_ar} Irregular"
        _append_cohort_header_row(ws2, len(s2_headers), f"{grp_label} \u2014 {ar_summary}")
        for idx, s in enumerate(grp_at_risk):
            cmp_obj = s.get("previous_term_comparison") if isinstance(s.get("previous_term_comparison"), dict) else {}
            row_vals = [
                str(s.get("cohort_label") or grp_label),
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
                _student_remarks_text(s),
            ]
            r_idx = ws2.max_row + 1
            ws2.append(row_vals)
            for c_idx in range(1, len(s2_headers) + 1):
                c = ws2.cell(r_idx, c_idx)
                c.font = data_font
                c.border = data_border
                if idx % 2 == 1:
                    c.fill = zebra_fill
                c.alignment = wrap_top_center if c_idx in s2_center_cols else wrap_top_left

    if not any_at_risk:
        r_idx = ws2.max_row + 1
        ws2.append(["No at-risk or irregular students matched the current monitoring filters."])
        ws2.merge_cells(start_row=r_idx, start_column=1, end_row=r_idx, end_column=len(s2_headers))
        c = ws2.cell(r_idx, 1)
        c.font = empty_font
        c.alignment = Alignment(horizontal="center", vertical="center")
        ws2.row_dimensions[r_idx].height = 22

    ws2.freeze_panes = f"A{h_row2 + 1}"
    _fit_columns_and_heights(
        ws2,
        min_widths={1: 24, 2: 14, 3: 24, 7: 22, 9: 34, 10: 40, 11: 22, 12: 24, 13: 44},
        max_widths={1: 30, 3: 32, 7: 28, 9: 44, 10: 48, 11: 28, 12: 30, 13: 56},
        default_max_width=24.0,
        data_start_row=h_row2 + 1,
    )

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 4. Landscape Summary PDF Exporter (fpdf2)
# ---------------------------------------------------------------------------

def export_program_monitoring_summary_pdf(directory_payload: Dict[str, Any]) -> bytes:
    """
    Renders a landscape white-paper Program Student Monitoring Summary PDF grouped
    by admission cohort (`cohort_groups`), with shaded cohort header bars, wrapped
    Remarks cells, PST timestamp, and unofficial monitoring banner on every page.
    """
    from fpdf import FPDF

    gen_pst = _pst_timestamp(directory_payload)
    watermark_l1 = _latin1(UNOFFICIAL_WATERMARK_TEXT)
    scope_lbl = str(directory_payload.get("scope_label") or directory_payload.get("scope") or "")
    pol = directory_payload.get("policy") if isinstance(directory_payload.get("policy"), dict) else {}
    kpis = directory_payload.get("kpis") if isinstance(directory_payload.get("kpis"), dict) else {}
    cohort_groups = _resolve_cohort_groups(directory_payload)

    class _SummaryPDF(FPDF):
        def header(self):
            self.set_fill_color(254, 242, 242)
            self.set_draw_color(185, 28, 28)
            self.set_text_color(153, 27, 27)
            self.set_font("Helvetica", "B", 6.8)
            self.cell(0, 5.0, watermark_l1, border=1, align="C", fill=True, new_x="LMARGIN", new_y="NEXT")
            self.ln(1.0)
            self.set_text_color(15, 23, 42)
            self.set_font("Helvetica", "B", 10.5)
            self.cell(0, 4.8, "UNIVERSITY OF SOUTHEASTERN PHILIPPINES", align="C", new_x="LMARGIN", new_y="NEXT")
            self.set_font("Helvetica", "", 7.8)
            self.set_text_color(71, 85, 105)
            self.cell(
                0,
                3.8,
                _latin1("College of Engineering - Student Academic Monitoring Summary (Grouped by Admission Cohort)"),
                align="C",
                new_x="LMARGIN",
                new_y="NEXT",
            )
            self.set_draw_color(30, 58, 138)
            self.line(self.l_margin, self.get_y() + 1.0, self.w - self.r_margin, self.get_y() + 1.0)
            self.ln(2.5)

        def footer(self):
            self.set_y(-12)
            self.set_draw_color(203, 213, 225)
            self.line(self.l_margin, self.get_y(), self.w - self.r_margin, self.get_y())
            self.set_font("Helvetica", "I", 6.0)
            self.set_text_color(153, 27, 27)
            self.cell(0, 3.6, watermark_l1, align="C", new_x="LMARGIN", new_y="NEXT")
            self.set_font("Helvetica", "", 6.2)
            self.set_text_color(100, 116, 139)
            self.cell(210, 3.6, _latin1(f"Scope: {scope_lbl} | Generated: {gen_pst}"))
            self.cell(0, 3.6, f"Page {self.page_no()}/{{nb}}", align="R")

    pdf = _SummaryPDF(orientation="L", unit="mm", format="A4")
    pdf.alias_nb_pages()
    pdf.set_margins(10, 9, 10)
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    usable_w = pdf.w - pdf.l_margin - pdf.r_margin  # 277 mm on A4 landscape

    # Scope / policy / KPI header block
    pdf.set_fill_color(248, 250, 252)
    pdf.set_draw_color(203, 213, 225)
    pdf.set_text_color(51, 65, 85)
    pdf.set_font("Helvetica", "", 7.0)
    pdf.multi_cell(
        usable_w,
        4.0,
        _latin1(
            f"Scope: {scope_lbl} | Policy: {pol.get('policy_name', 'Default')} | Generated: {gen_pst}"
        ),
        border=1,
        fill=True,
        new_x="LMARGIN",
        new_y="NEXT",
    )
    if kpis:
        kpi_line = (
            f"Total: {kpis.get('total_students', 0)}   |   "
            f"Regular: {kpis.get('regular', 0)}   |   "
            f"Irregular: {kpis.get('irregular', 0)}   |   "
            f"Good Standing: {kpis.get('good_standing', 0)}   |   "
            f"Warning: {kpis.get('warning', 0)}   |   "
            f"Probation: {kpis.get('probation', 0)}   |   "
            f"Dismissal: {kpis.get('dismissal', 0)}   |   "
            f"On Approved LOA: {kpis.get('on_loa', 0)}   |   "
            f"Residency Alerts: {kpis.get('residency_alert', 0)}"
        )
        pdf.set_font("Helvetica", "B", 6.8)
        pdf.set_text_color(30, 58, 138)
        pdf.multi_cell(
            usable_w,
            4.2,
            _latin1(kpi_line),
            border="LRB",
            fill=True,
            new_x="LMARGIN",
            new_y="NEXT",
        )
    pdf.ln(2.2)

    col_headers = [
        "Student ID",
        "Student Name",
        "Prog",
        "Year Level",
        "Standing",
        "Delinquency Tier",
        "CGWA",
        "Earned",
        "Comp %",
        "Residency",
        "Remarks",
    ]
    col_widths = [24, 44, 15, 18, 18, 29, 14, 15, 15, 23, 62]  # sum = 277 mm
    col_aligns = ["L", "L", "C", "C", "C", "L", "C", "C", "C", "C", "L"]

    def _draw_table_header() -> None:
        pdf.set_fill_color(30, 58, 138)
        pdf.set_draw_color(30, 58, 138)
        pdf.set_text_color(255, 255, 255)
        pdf.set_font("Helvetica", "B", 6.5)
        for h, w in zip(col_headers, col_widths):
            pdf.cell(w, 5.2, _latin1(h), border=1, align="C", fill=True)
        pdf.ln()

    def _draw_cohort_bar(label_text: str) -> None:
        pdf.set_fill_color(219, 234, 254)
        pdf.set_draw_color(147, 197, 253)
        pdf.set_text_color(30, 58, 138)
        pdf.set_font("Helvetica", "B", 7.4)
        pdf.multi_cell(
            usable_w,
            5.0,
            _latin1(f"  {label_text}"),
            border=1,
            fill=True,
            align="L",
            new_x="LMARGIN",
            new_y="NEXT",
        )

    if not cohort_groups:
        _draw_table_header()
        pdf.set_font("Helvetica", "I", 8.0)
        pdf.set_text_color(100, 116, 139)
        pdf.cell(usable_w, 8.0, "No students matched the current monitoring filters.", border=1, align="C", new_x="LMARGIN", new_y="NEXT")
    else:
        for grp in cohort_groups:
            grp_students = list(grp.get("students") or [])
            if not grp_students:
                continue
            grp_label = str(grp.get("cohort_label") or grp.get("cohort_key") or "Other / Unclassified IDs")
            grp_summary = str(grp.get("summary_text") or f"{len(grp_students)} student{'s' if len(grp_students) != 1 else ''}")
            bar_text = f"{grp_label} - {grp_summary}"

            # Keep cohort bar together with column header and at least first row
            if pdf.get_y() + 18.0 > pdf.page_break_trigger:
                pdf.add_page()
            _draw_cohort_bar(bar_text)
            _draw_table_header()

            for idx, s in enumerate(grp_students):
                remarks_txt = _student_remarks_text(s)
                res_lbl = _format_residency_cell_text(s, multiline=True)
                if s.get("residency_alert"):
                    res_lbl = f"{res_lbl}\n[ALERT]" if res_lbl and res_lbl != "-" else "[ALERT]"
                vals = [
                    _latin1(s.get("student_id") or ""),
                    _latin1(s.get("student_name") or ""),
                    _latin1(s.get("program_code") or ""),
                    _latin1(s.get("year_level") or ""),
                    _latin1(s.get("standing") or ""),
                    _latin1(s.get("delinquency_tier") or ""),
                    _latin1(_fmt_num(s.get("cgwa"), 2, "N/A")),
                    _latin1(_fmt_num(s.get("total_units_earned"), 1)),
                    _latin1(f"{_fmt_num(s.get('completion_pct'), 1)}%"),
                    _latin1(res_lbl),
                    _latin1(remarks_txt),
                ]
                pdf.set_font("Helvetica", "", 6.2)
                row_h = _pdf_measure_row_height(pdf, vals, col_widths, line_h=3.2, pad_x=1.0, pad_y=1.0, min_h=5.0)
                if pdf.get_y() + row_h > pdf.page_break_trigger and pdf.get_y() > pdf.t_margin + 32:
                    pdf.add_page()
                    _draw_cohort_bar(f"{bar_text} (cont.)")
                    _draw_table_header()

                fill = idx % 2 == 1
                pdf.set_font("Helvetica", "", 6.2)
                _pdf_draw_wrapped_row(
                    pdf,
                    vals,
                    col_widths,
                    col_aligns,
                    line_h=3.2,
                    pad_x=1.0,
                    pad_y=1.0,
                    min_h=5.0,
                    fill=fill,
                    fill_rgb=(248, 250, 252) if fill else (255, 255, 255),
                    draw_rgb=(203, 213, 225),
                    text_rgb=(15, 23, 42),
                    row_h_override=row_h,
                )
            pdf.ln(2.5)

    # Active policy footnote
    pdf.set_font("Helvetica", "", 6.2)
    pdf.set_text_color(100, 116, 139)
    pdf.multi_cell(
        usable_w,
        3.6,
        _latin1(
            f"Active Policy: {pol.get('policy_name', 'Default')} - "
            f"{pol.get('policy_reference', '')} | Generated at {gen_pst}"
        ),
        new_x="LMARGIN",
        new_y="NEXT",
    )

    raw = pdf.output()
    return bytes(raw) if isinstance(raw, (bytes, bytearray)) else raw.encode("latin-1")
