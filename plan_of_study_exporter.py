"""
Official White-Paper DOCX & PDF Exporters for Constraint-Aware Plan of Study.

Generates print-ready, institutional USeP College of Engineering documents
(strictly white paper with dark ink, completely independent of UI Dark Mode):
  - `generate_plan_of_study_docx(plan: Dict[str, Any]) -> bytes` (`python-docx`)
  - `generate_plan_of_study_pdf(plan: Dict[str, Any]) -> bytes` (`fpdf2`)
"""

import io
import re
from typing import Any, Dict, List, Optional, Tuple

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_ALIGN_VERTICAL
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor
from fpdf import FPDF
from fpdf.enums import XPos, YPos

import time_utils

# Institutional USeP College of Engineering White-Paper Palette
MAROON_HEX = "800000"
MAROON_RGB = (128, 0, 0)
INK_DARK_HEX = "111827"
INK_DARK_RGB = (17, 24, 39)
INK_MUTED_HEX = "475569"
INK_MUTED_RGB = (71, 85, 105)
BORDER_HEX = "CBD5E1"
BORDER_RGB = (203, 213, 225)
ROW_ALT_HEX = "F8FAFC"
ROW_ALT_RGB = (248, 250, 252)
SUBHEADER_HEX = "F1F5F9"
SUBHEADER_RGB = (241, 245, 249)
PASS_BG_HEX = "DCFCE7"
PASS_BG_RGB = (220, 252, 231)
PASS_INK_HEX = "166534"
PASS_INK_RGB = (22, 101, 52)
FAIL_BG_HEX = "FEE2E2"
FAIL_BG_RGB = (254, 226, 226)
FAIL_INK_HEX = "991B1B"
FAIL_INK_RGB = (153, 27, 27)
WARN_BG_HEX = "FEF3C7"
WARN_BG_RGB = (254, 243, 199)
WARN_INK_HEX = "92400E"
WARN_INK_RGB = (146, 64, 14)
BLUE_BG_HEX = "DBEAFE"
BLUE_BG_RGB = (219, 234, 254)
BLUE_INK_HEX = "1E40AF"
BLUE_INK_RGB = (30, 64, 175)

# Replacement table for Unicode punctuation & emojis so fpdf2 Latin-1 fonts never raise UnicodeEncodeError
_UNICODE_REPLACEMENTS: List[Tuple[str, str]] = [
    ("\u00a0", " "),
    ("\u200b", ""),
    ("\u200d", ""),
    ("\ufe0f", ""),
    ("\u2018", "'"),
    ("\u2019", "'"),
    ("\u201c", '"'),
    ("\u201d", '"'),
    ("\u2013", "-"),
    ("\u2014", " -- "),
    ("\u2026", "..."),
    ("\u2022", "-"),
    ("\u00b7", " | "),
    ("\u2192", " -> "),
    ("\u2190", " <- "),
    ("\u2264", "<="),
    ("\u2265", ">="),
    ("\u2260", "!="),
    ("\u00d7", "x"),
    ("\u2713", "[PASS]"),
    ("\u2714", "[PASS]"),
    ("\u2715", "[FAIL]"),
    ("\u2716", "[FAIL]"),
    ("\u2705", "[PASS]"),
    ("\u274c", "[FAIL]"),
    ("\u26a0", "[!]"),
    ("\u26a1", "[*]"),
    ("\U0001f534", "[!]"),
    ("\U0001f7e2", "[OK]"),
    ("\U0001f4a1", "[NOTE]"),
    ("\U0001f9ed", ""),
    ("\U0001f4c5", ""),
    ("\U0001f6e1", ""),
    ("\U0001f3af", ""),
    ("\U0001f393", ""),
    ("\U0001f4cb", ""),
    ("\U0001f4c8", ""),
    ("\U0001f4c9", ""),
    ("\U0001f50d", ""),
    ("\U0001f504", ""),
    ("\U0001f680", ""),
    ("\U0001f4cc", ""),
    ("\U0001f517", ""),
    ("\u26d4", "[BLOCKED]"),
    ("\u2b06", ""),
    ("\u2b07", ""),
    ("\u2194", "<->"),
    ("\u2696", ""),
    ("\U0001fa9c", ""),
    ("\U0001f44b", ""),
    ("\u2139", "[INFO]"),
]


def _clean_text(val: Any) -> str:
    """Normalizes any value into clean printable text safe for DOCX & stripping stray ZWJ."""
    if val is None:
        return ""
    s = str(val)
    return s.replace("\u200b", "").replace("\r\n", "\n").replace("\r", "\n")


def _pdf_safe_text(val: Any) -> str:
    """
    Sanitizes Unicode punctuation, math symbols, and emojis into Latin-1-safe
    ASCII/Latin-1 equivalents so fpdf2 core fonts NEVER raise UnicodeEncodeError.
    """
    s = _clean_text(val)
    for src, dst in _UNICODE_REPLACEMENTS:
        if src in s:
            s = s.replace(src, dst)
    # Strip any remaining emoji/non-Latin-1 glyphs safely
    s = s.encode("latin-1", errors="ignore").decode("latin-1")
    # Collapse repeated horizontal spaces while keeping intentional newlines
    lines = [re.sub(r"[ \t]{2,}", " ", ln).strip() for ln in s.split("\n")]
    return "\n".join(lines)


def _strip_markdown_line(line: str) -> Tuple[str, str]:
    """
    Strips common inline Markdown formatting from a line and returns
    `(kind, clean_text)` where kind is one of: 'h1', 'h2', 'quote', 'bullet', 'body', 'blank'.
    """
    s = line.strip()
    if not s:
        return ("blank", "")
    kind = "body"
    if s.startswith("###"):
        kind = "h1"
        s = s.lstrip("#").strip()
    elif s.startswith("##") or s.startswith("#"):
        kind = "h1"
        s = s.lstrip("#").strip()
    elif s.startswith(">"):
        kind = "quote"
        s = s.lstrip(">").strip()
    elif re.match(r"^[-*]\s+", s):
        kind = "bullet"
        s = re.sub(r"^[-*]\s+", "", s)
    # Remove inline markdown syntax (**bold**, *italic*, `code`)
    s = re.sub(r"\*\*(.*?)\*\*", r"\1", s)
    s = re.sub(r"\*(.*?)\*", r"\1", s)
    s = re.sub(r"`([^`]*)`", r"\1", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return (kind, s)


def _format_course_priority(course: Dict[str, Any]) -> str:
    badge = str(course.get("priority_badge") or "").strip()
    if badge:
        return badge
    n = int(course.get("unlocks_count") or course.get("downstream_count") or 0)
    if n == 1:
        return "Unlocks 1 course"
    if n > 1:
        return f"Unlocks {n} courses"
    return "-"


def _format_course_tags(course: Dict[str, Any], term: Dict[str, Any], off_cap: float) -> str:
    tags: List[str] = []
    if course.get("is_retake") or course.get("is_failed"):
        tags.append("Retake")
    if term.get("is_off_semester"):
        tags.append(f"Off-Semester <= {off_cap:.0f}u")
    if course.get("assumes_petition") or course.get("is_off_cycle"):
        tags.append("Assumes Petition")
    if term.get("overload_applied"):
        tags.append("Final Semester Overload Allowed")
    if course.get("is_coreq_bundled"):
        tags.append("Coreq")
    if not tags:
        tags.append("On-Cycle")
    return " | ".join(tags)


_UNASSIGNED_TERM_KEY = "UNASSIGNED"
_UNASSIGNED_TERM_LABEL = "Unassigned / Other"
_UNASSIGNED_YEAR_NUM = 99


def _exporter_semester_order(sem: Any) -> int:
    s = str(sem or "").strip().lower()
    if not s or s in ("other", "unassigned", "unassigned / other", "none", "n/a", "unknown"):
        return 99
    if "mid" in s or "sum" in s or "off" in s or re.search(r"\b3(?:rd)?\b", s):
        return 2
    if ("2" in s or "second" in s) and "1st" not in s and "first" not in s:
        return 1
    if "1" in s or "first" in s:
        return 0
    return 99


def _exporter_year_num(val: Any) -> int:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        n = int(val)
        if float(val) == float(n) and 1 <= n <= 10:
            return n
        return _UNASSIGNED_YEAR_NUM
    s = str(val or "").strip()
    if not s:
        return _UNASSIGNED_YEAR_NUM
    m = re.match(r"^(?:year\s*)?(\d+)(?:st|nd|rd|th)?(?:\s*year)?$", s, re.I)
    if m:
        n = int(m.group(1))
        if 1 <= n <= 10:
            return n
    return _UNASSIGNED_YEAR_NUM


def _exporter_group_sort_key(group: Dict[str, Any]) -> Tuple[int, int, str]:
    key = str(group.get("key") or group.get("term_key") or "")
    label = str(group.get("label") or "")
    if key == _UNASSIGNED_TERM_KEY or label.strip().lower() == _UNASSIGNED_TERM_LABEL.lower():
        return (_UNASSIGNED_YEAR_NUM, 99, key or _UNASSIGNED_TERM_KEY)
    yr_raw = group.get("year_num")
    if yr_raw is None:
        yr_raw = group.get("year")
    yr_num = _exporter_year_num(yr_raw)
    if yr_num == _UNASSIGNED_YEAR_NUM:
        return (_UNASSIGNED_YEAR_NUM, 99, key)
    sem_ord = _exporter_semester_order(group.get("semester") or label)
    return (yr_num, sem_ord, key)


def _normalize_and_sort_seg_groups(
    raw_groups: Optional[List[Dict[str, Any]]],
    canonical_codes: Optional[List[Any]],
) -> List[Dict[str, Any]]:
    buckets: List[Dict[str, Any]] = []
    seen_codes = set()
    unassigned_courses: List[Dict[str, Any]] = []

    for g in (raw_groups or []):
        if not isinstance(g, dict):
            continue
        g_key = str(g.get("key") or g.get("term_key") or "")
        g_label = str(g.get("label") or g_key or _UNASSIGNED_TERM_LABEL)
        yr_raw = g.get("year_num")
        if yr_raw is None:
            yr_raw = g.get("year")
        yr_num = _exporter_year_num(yr_raw)
        sem_raw = g.get("semester") or ""
        sem_ord = _exporter_semester_order(sem_raw or g_label)
        is_unassigned = (
            g_key == _UNASSIGNED_TERM_KEY
            or g_label.strip().lower() == _UNASSIGNED_TERM_LABEL.lower()
            or yr_num == _UNASSIGNED_YEAR_NUM
            or sem_ord == 99
        )
        courses_norm: List[Dict[str, Any]] = []
        for c in (g.get("courses") or []):
            if isinstance(c, dict):
                code = str(c.get("code") or "").strip()
                if code:
                    seen_codes.add(code.upper())
                    courses_norm.append(c)
            elif c is not None and str(c).strip():
                code = str(c).strip()
                seen_codes.add(code.upper())
                courses_norm.append({"code": code, "title": "", "units": 0.0, "priority_badge": ""})
        if not courses_norm:
            continue
        if is_unassigned:
            unassigned_courses.extend(courses_norm)
        else:
            copy_g = dict(g)
            copy_g["key"] = g_key
            copy_g["label"] = g_label
            copy_g["year_num"] = yr_num
            copy_g["semester"] = str(sem_raw or g.get("semester") or "")
            copy_g["courses"] = courses_norm
            if copy_g.get("total_units") is None:
                copy_g["total_units"] = round(sum(float(x.get("units") or 0.0) for x in courses_norm), 1)
            buckets.append(copy_g)

    # Preserve any canonical code not already represented in a bucket under "Unassigned / Other"
    for c in (canonical_codes or []):
        code = str(c.get("code") if isinstance(c, dict) else c or "").strip()
        if code and code.upper() not in seen_codes:
            seen_codes.add(code.upper())
            unassigned_courses.append(
                c if isinstance(c, dict) else {"code": code, "title": "", "units": 0.0, "priority_badge": ""}
            )

    if unassigned_courses:
        buckets.append({
            "key": _UNASSIGNED_TERM_KEY,
            "label": _UNASSIGNED_TERM_LABEL,
            "year_num": _UNASSIGNED_YEAR_NUM,
            "semester": "Other",
            "courses": unassigned_courses,
            "total_units": round(sum(float(x.get("units") or 0.0) for x in unassigned_courses), 1),
        })

    buckets.sort(key=_exporter_group_sort_key)
    return buckets


def _extract_segregated_groups(plan: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Returns `(completed_by_term, failed_by_term)` sorted strictly chronologically by
    `(year_num, semester_order, key)` with `"Unassigned / Other"` always last.
    Ensures zero canonical course codes are dropped even for legacy/minimal plan dicts.
    """
    completed = plan.get("completed_by_term")
    failed = plan.get("failed_by_term")
    comp_codes = plan.get("completed_courses_canonical") or []
    fail_codes = plan.get("failed_courses_canonical") or []

    comp_out = _normalize_and_sort_seg_groups(completed if isinstance(completed, list) else [], comp_codes)
    fail_out = _normalize_and_sort_seg_groups(failed if isinstance(failed, list) else [], fail_codes)
    return comp_out, fail_out


def _safe_timestamp_pst(plan: Dict[str, Any]) -> str:
    ts = plan.get("generated_at") or time_utils.now_iso()
    return time_utils.format_pst(ts)


def _format_loa_note(plan: Dict[str, Any]) -> str:
    """Builds a clean Approved LOA residency exclusion note when loa_excluded_years > 0."""
    loa_excl_yrs = float(plan.get("loa_excluded_years") or 0.0)
    if loa_excl_yrs <= 0:
        return ""
    loa_excl_sems = int(plan.get("loa_excluded_semesters") or round(loa_excl_yrs * 2))
    counted_yrs = float(
        plan.get("counted_residency_years")
        if plan.get("counted_residency_years") is not None
        else (plan.get("total_program_years") or 0.0)
    )
    proj_cal_yrs = float(
        plan.get("projected_calendar_years")
        if plan.get("projected_calendar_years") is not None
        else (counted_yrs + loa_excl_yrs)
    )
    base = str(plan.get("loa_residency_note") or "").strip()
    if not base:
        sem_word = "sem" if loa_excl_sems == 1 else "sems"
        base = (
            f"{loa_excl_yrs:.1f} yr ({loa_excl_sems} {sem_word}) Approved LOA excluded from residency; "
            f"calendar span {proj_cal_yrs:.1f} yrs vs {counted_yrs:.1f} counted yrs."
        )
    terms_raw = plan.get("loa_terms") or []
    term_labels: List[str] = []
    for t in terms_raw:
        if isinstance(t, str) and t.strip():
            lbl = t.strip()
        elif isinstance(t, dict):
            lbl = str(
                t.get("label")
                or t.get("term_label")
                or (
                    f"{t.get('academic_year', '')} {t.get('semester', '')}".strip()
                    if (t.get("academic_year") or t.get("semester"))
                    else ""
                )
                or t.get("term_key")
                or ""
            ).strip()
        else:
            lbl = ""
        if lbl and lbl not in term_labels:
            term_labels.append(lbl)
    if term_labels:
        return f"{base} Excluded term(s): {', '.join(term_labels)}."
    return base


def _ai_footer_label(plan: Dict[str, Any]) -> str:
    model = str(plan.get("ai_model_used") or "deterministic_fallback").strip()
    enhanced = bool(plan.get("ai_enhanced"))
    notice = str(plan.get("ai_fallback_notice") or "").strip()
    if enhanced:
        return f"Narrative enhanced by Google AI ({model}). Schedule & rules verified deterministically."
    if notice:
        return f"Summary mode: {model}. {notice}"
    return f"Summary mode: {model} (verified deterministic engine)."


# ---------------------------------------------------------------------------
# DOCX EXPORTER (python-docx)
# ---------------------------------------------------------------------------

def _docx_set_cell_shading(cell, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    for child in list(tc_pr):
        if child.tag == qn("w:shd"):
            tc_pr.remove(child)
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    tc_pr.append(shd)


def _docx_set_cell_margins(cell, top=55, bottom=55, left=90, right=90) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)


def _docx_set_table_borders(table, color_hex: str = BORDER_HEX, sz: str = "4") -> None:
    tbl_pr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="{sz}" w:space="0" w:color="{color_hex}"/>'
        f'<w:left w:val="single" w:sz="{sz}" w:space="0" w:color="{color_hex}"/>'
        f'<w:bottom w:val="single" w:sz="{sz}" w:space="0" w:color="{color_hex}"/>'
        f'<w:right w:val="single" w:sz="{sz}" w:space="0" w:color="{color_hex}"/>'
        f'<w:insideH w:val="single" w:sz="{sz}" w:space="0" w:color="{color_hex}"/>'
        f'<w:insideV w:val="single" w:sz="{sz}" w:space="0" w:color="{color_hex}"/>'
        f'</w:tblBorders>'
    )
    tbl_pr.append(borders)


def _docx_set_col_widths(table, widths_inches: List[float]) -> None:
    table.autofit = False
    tbl_pr = table._tbl.tblPr
    tbl_layout = parse_xml(f'<w:tblLayout {nsdecls("w")} w:type="fixed"/>')
    tbl_pr.append(tbl_layout)
    for row in table.rows:
        for idx, w in enumerate(widths_inches):
            cell = row.cells[idx]
            cell.width = Inches(w)
            tc_pr = cell._tc.get_or_add_tcPr()
            for child in list(tc_pr):
                if child.tag == qn("w:tcW"):
                    tc_pr.remove(child)
            tc_w = OxmlElement("w:tcW")
            tc_w.set(qn("w:w"), str(int(round(w * 1440))))
            tc_w.set(qn("w:type"), "dxa")
            tc_pr.append(tc_w)


def _docx_set_row_cant_split(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    tr_pr.append(OxmlElement("w:cantSplit"))


def _docx_set_row_header(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    tr_pr.append(OxmlElement("w:tblHeader"))


def _docx_write_run(paragraph, text: str, size: float = 9.0, bold: bool = False, italic: bool = False, color: Tuple[int, int, int] = INK_DARK_RGB):
    r = paragraph.add_run(_clean_text(text))
    r.font.name = "Calibri"
    r.font.size = Pt(size)
    r.bold = bold
    r.italic = italic
    r.font.color.rgb = RGBColor(*color)
    return r


def _docx_add_section_heading(doc: Document, title: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(12)
    p.paragraph_format.space_after = Pt(4)
    p.paragraph_format.keep_with_next = True
    p_pr = p._p.get_or_add_pPr()
    p_bdr = parse_xml(
        f'<w:pBdr {nsdecls("w")}>'
        f'<w:bottom w:val="single" w:sz="10" w:space="2" w:color="{MAROON_HEX}"/>'
        f'</w:pBdr>'
    )
    p_pr.append(p_bdr)
    _docx_write_run(p, title, size=11.5, bold=True, color=MAROON_RGB)


def generate_plan_of_study_docx(plan: Dict[str, Any]) -> bytes:
    """
    Renders an official white-paper DOCX Plan of Study report and returns raw bytes.
    """
    doc = Document()
    section = doc.sections[0]
    section.page_width = Inches(8.5)
    section.page_height = Inches(11.0)
    section.left_margin = Inches(0.55)
    section.right_margin = Inches(0.55)
    section.top_margin = Inches(0.55)
    section.bottom_margin = Inches(0.55)

    # Set clean white document background explicitly
    bg = parse_xml(f'<w:background {nsdecls("w")} w:color="FFFFFF"/>')
    doc.element.insert(0, bg)

    # Footer with page numbering note
    footer = section.footer
    fp = footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _docx_write_run(
        fp,
        f"USeP College of Engineering  |  Plan of Study ({plan.get('program_code', 'BSEE')})  |  Generated {_safe_timestamp_pst(plan)}",
        size=7.5,
        italic=True,
        color=INK_MUTED_RGB,
    )

    prog_code = str(plan.get("program_code") or "BSEE")
    prog_title = str(plan.get("program_title") or prog_code)
    st = plan.get("starting_standing") or {}
    max_res = int(plan.get("max_residency_years") or 6)
    off_cap = float(plan.get("off_semester_unit_cap") or 6.0)
    within_res = bool(plan.get("within_residency_limit", True))
    total_yrs = float(plan.get("total_program_years") or 0.0)
    loa_excl_yrs = float(plan.get("loa_excluded_years") or 0.0)
    proj_cal_yrs = float(
        plan.get("projected_calendar_years")
        if plan.get("projected_calendar_years") is not None
        else (total_yrs + loa_excl_yrs)
    )
    loa_note_text = _format_loa_note(plan)
    proj_term = str(plan.get("projected_completion_term") or "N/A")
    earned_u = float(plan.get("total_completed_units") or st.get("earned_units") or 0.0)
    rem_u = float(plan.get("total_remaining_units") or st.get("remaining_units") or 0.0)
    total_u = float(plan.get("total_program_units") or st.get("total_program_units") or 0.0)
    comp_pct = float(st.get("completion_pct") or ((earned_u / total_u * 100.0) if total_u > 0 else 0.0))

    # 1. Institutional Header Banner (White-Paper with Maroon Top Accent)
    hdr_tbl = doc.add_table(rows=1, cols=1)
    hdr_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    hdr_cell = hdr_tbl.cell(0, 0)
    _docx_set_cell_shading(hdr_cell, MAROON_HEX)
    _docx_set_cell_margins(hdr_cell, top=110, bottom=110, left=160, right=160)
    hp1 = hdr_cell.paragraphs[0]
    hp1.alignment = WD_ALIGN_PARAGRAPH.CENTER
    hp1.paragraph_format.space_after = Pt(2)
    _docx_write_run(hp1, "UNIVERSITY OF SOUTHEASTERN PHILIPPINES", size=12.5, bold=True, color=(255, 255, 255))
    hp2 = hdr_cell.add_paragraph()
    hp2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    hp2.paragraph_format.space_after = Pt(3)
    _docx_write_run(hp2, "College of Engineering  |  Constraint-Aware Plan of Study & Graduation Roadmap", size=9.5, color=(254, 242, 242))
    hp3 = hdr_cell.add_paragraph()
    hp3.alignment = WD_ALIGN_PARAGRAPH.CENTER
    hp3.paragraph_format.space_after = Pt(0)
    _docx_write_run(hp3, f"{prog_title} ({prog_code})   |   Generated: {_safe_timestamp_pst(plan)}", size=8.5, italic=True, color=(255, 255, 255))
    _docx_set_col_widths(hdr_tbl, [7.4])

    # 2. Student Academic Standing & Residency Summary
    _docx_add_section_heading(doc, "1. Student Academic Standing & 6-Year Residency Analysis")
    sum_tbl = doc.add_table(rows=4, cols=4)
    sum_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _docx_set_table_borders(sum_tbl, BORDER_HEX)
    summary_pairs = [
        ("Current Year Level", st.get("year_standing_display") or st.get("year_level_label") or "N/A",
         "Academic Standing", st.get("standing") or "N/A"),
        ("Earned Units", f"{earned_u:.1f} / {total_u:.1f} units ({comp_pct:.1f}%)",
         "Remaining Units", f"{rem_u:.1f} units"),
        ("Starting Term", f"Year {plan.get('starting_year', 1)} · {plan.get('starting_semester', '1st Semester')}",
         "Projected Completion", proj_term),
        ("Total Residency Years",
         f"{total_yrs:.1f} counted yr(s) (Max: {max_res} yrs; Cal.: {proj_cal_yrs:.1f} yrs)"
         if loa_excl_yrs > 0
         else f"{total_yrs:.1f} year(s) (Max: {max_res} yrs)",
         "Residency Compliance", "WITHIN LIMIT" if within_res else f"EXCEEDS {max_res}-YR LIMIT"),
    ]
    for r_idx, (l1, v1, l2, v2) in enumerate(summary_pairs):
        row = sum_tbl.rows[r_idx]
        _docx_set_row_cant_split(row)
        vals = [(l1, True, SUBHEADER_HEX, INK_MUTED_RGB), (v1, False, "FFFFFF", INK_DARK_RGB),
                (l2, True, SUBHEADER_HEX, INK_MUTED_RGB), (v2, False, "FFFFFF", INK_DARK_RGB)]
        if r_idx == 3:
            vals[3] = (v2, True, PASS_BG_HEX if within_res else FAIL_BG_HEX, PASS_INK_RGB if within_res else FAIL_INK_RGB)
        for c_idx, (txt, is_b, bg_hex, fg_rgb) in enumerate(vals):
            cell = row.cells[c_idx]
            _docx_set_cell_shading(cell, bg_hex)
            _docx_set_cell_margins(cell, top=55, bottom=55, left=85, right=85)
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            cp = cell.paragraphs[0]
            cp.paragraph_format.space_after = Pt(0)
            _docx_write_run(cp, txt, size=8.5, bold=is_b, color=fg_rgb)
    _docx_set_col_widths(sum_tbl, [1.55, 2.15, 1.55, 2.15])

    if st.get("standing") == "Irregular" and st.get("standing_reason"):
        rp = doc.add_paragraph()
        rp.paragraph_format.space_before = Pt(4)
        rp.paragraph_format.space_after = Pt(2)
        _docx_write_run(rp, "Standing Note: ", size=8.5, bold=True, color=WARN_INK_RGB)
        _docx_write_run(rp, st["standing_reason"], size=8.5, color=INK_DARK_RGB)

    if loa_note_text:
        loa_tbl = doc.add_table(rows=1, cols=1)
        loa_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        _docx_set_table_borders(loa_tbl, BLUE_INK_HEX, sz="6")
        lc = loa_tbl.cell(0, 0)
        _docx_set_cell_shading(lc, BLUE_BG_HEX)
        _docx_set_cell_margins(lc, top=55, bottom=55, left=105, right=105)
        lp = lc.paragraphs[0]
        lp.paragraph_format.space_after = Pt(0)
        _docx_write_run(lp, "LOA Residency Exclusion: ", size=8.5, bold=True, color=BLUE_INK_RGB)
        _docx_write_run(lp, loa_note_text, size=8.4, color=INK_DARK_RGB)
        _docx_set_col_widths(loa_tbl, [7.4])

    # Prominent Red Residency Warning + Bottleneck Chain
    if not within_res:
        warn_tbl = doc.add_table(rows=1, cols=1)
        warn_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        _docx_set_table_borders(warn_tbl, FAIL_INK_HEX, sz="8")
        wc = warn_tbl.cell(0, 0)
        _docx_set_cell_shading(wc, FAIL_BG_HEX)
        _docx_set_cell_margins(wc, top=80, bottom=80, left=120, right=120)
        wp = wc.paragraphs[0]
        wp.paragraph_format.space_after = Pt(3)
        _docx_write_run(
            wp,
            f"RESIDENCY WARNING: {plan.get('residency_warning') or f'Exceeds {max_res}-Year Residency Limit'}",
            size=9.5,
            bold=True,
            color=FAIL_INK_RGB,
        )
        chain = plan.get("bottleneck_chain") or []
        if chain:
            cp = wc.add_paragraph()
            cp.paragraph_format.space_after = Pt(0)
            chain_str = " -> ".join(
                f"{item.get('code', '')} ({item.get('scheduled_term', '')})"
                for item in chain if isinstance(item, dict)
            )
            _docx_write_run(cp, "Critical Bottleneck Chain: ", size=8.5, bold=True, color=FAIL_INK_RGB)
            _docx_write_run(cp, chain_str, size=8.5, color=INK_DARK_RGB)
        _docx_set_col_widths(warn_tbl, [7.4])

    # 3. Completed & Failed Courses Segregated by Year Level & Semester
    _docx_add_section_heading(doc, "2. Completed & Failed Courses Segregated by Year Level & Semester")
    comp_groups, fail_groups = _extract_segregated_groups(plan)

    def _render_segregated_block(label: str, groups: List[Dict[str, Any]], header_hex: str, badge_rgb: Tuple[int, int, int], empty_msg: str):
        sp = doc.add_paragraph()
        sp.paragraph_format.space_before = Pt(6)
        sp.paragraph_format.space_after = Pt(2)
        sp.paragraph_format.keep_with_next = True
        _docx_write_run(sp, label, size=9.5, bold=True, color=badge_rgb)
        if not groups:
            ep = doc.add_paragraph()
            ep.paragraph_format.space_after = Pt(3)
            _docx_write_run(ep, empty_msg, size=8.5, italic=True, color=INK_MUTED_RGB)
            return
        tbl = doc.add_table(rows=1, cols=3)
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        _docx_set_table_borders(tbl, BORDER_HEX)
        hdr_row = tbl.rows[0]
        _docx_set_row_header(hdr_row)
        _docx_set_row_cant_split(hdr_row)
        for idx, h_txt in enumerate(("Curriculum Term", "Courses", "Units")):
            cell = hdr_row.cells[idx]
            _docx_set_cell_shading(cell, header_hex)
            _docx_set_cell_margins(cell, top=45, bottom=45, left=80, right=80)
            p = cell.paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            if idx == 2:
                p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            _docx_write_run(p, h_txt, size=8.5, bold=True, color=(255, 255, 255))
        for g_idx, g in enumerate(groups):
            row = tbl.add_row()
            _docx_set_row_cant_split(row)
            bg_hex = "FFFFFF" if g_idx % 2 == 0 else ROW_ALT_HEX
            g_courses = g.get("courses") or []
            g_units = float(g.get("total_units") if g.get("total_units") is not None else sum(float(c.get("units") or 0.0) for c in g_courses))
            c_codes_str = ", ".join(
                f"{c.get('code', '')}" + (f" ({c.get('priority_badge')})" if c.get("priority_badge") and "Failed" in label else "")
                for c in g_courses
            )
            cells_data = [
                (str(g.get("label") or g.get("key") or "Term"), True, WD_ALIGN_PARAGRAPH.LEFT),
                (c_codes_str or "-", False, WD_ALIGN_PARAGRAPH.LEFT),
                (f"{g_units:.1f}u", False, WD_ALIGN_PARAGRAPH.RIGHT),
            ]
            for c_idx, (txt, is_b, align) in enumerate(cells_data):
                cell = row.cells[c_idx]
                _docx_set_cell_shading(cell, bg_hex)
                _docx_set_cell_margins(cell, top=42, bottom=42, left=80, right=80)
                p = cell.paragraphs[0]
                p.alignment = align
                p.paragraph_format.space_after = Pt(0)
                _docx_write_run(p, txt, size=8.2, bold=is_b, color=INK_DARK_RGB)
        _docx_set_col_widths(tbl, [1.85, 4.75, 0.80])

    _render_segregated_block("Completed Courses by Term", comp_groups, PASS_INK_HEX, PASS_INK_RGB, "No completed courses recorded yet.")
    _render_segregated_block("Failed / Retake Courses by Term", fail_groups, FAIL_INK_HEX, FAIL_INK_RGB, "No failed or retake courses recorded.")

    # 4. Projected Semester-by-Semester Plan of Study
    _docx_add_section_heading(doc, "3. Projected Semester-by-Semester Plan of Study")
    terms = plan.get("terms") or []
    if not terms:
        ep = doc.add_paragraph()
        _docx_write_run(ep, "All curriculum requirements are already completed.", size=9.0, bold=True, color=PASS_INK_RGB)
    else:
        for term in terms:
            t_label = str(term.get("label") or "Term")
            t_total = float(term.get("total_units") or 0.0)
            t_cap = float(term.get("regular_cap_units") or 0.0)
            t_res = float(term.get("residency_years_after") or 0.0)
            t_yr_lbl = str(term.get("year_level_label") or "")
            t_standing = str(term.get("standing") or "")
            t_proj_after = str(term.get("projected_year_level_label_after") or t_yr_lbl)
            t_exceeds = bool(term.get("exceeds_residency_limit"))

            tp = doc.add_paragraph()
            tp.paragraph_format.space_before = Pt(8)
            tp.paragraph_format.space_after = Pt(2)
            tp.paragraph_format.keep_with_next = True
            _docx_write_run(tp, f"{t_label}", size=10.0, bold=True, color=FAIL_INK_RGB if t_exceeds else MAROON_RGB)
            meta_badges = [f"Residency Yr {t_res:.1f}", f"{t_yr_lbl} ({t_standing})"]
            if term.get("is_off_semester"):
                meta_badges.append(f"Off-Semester <= {off_cap:.0f}u")
            if term.get("overload_applied"):
                meta_badges.append("Final Semester Overload Allowed")
            if t_exceeds:
                meta_badges.append(f"EXCEEDS {max_res}-YR LIMIT")
            _docx_write_run(tp, f"   |   {' · '.join(meta_badges)}", size=8.0, italic=True, color=FAIL_INK_RGB if t_exceeds else INK_MUTED_RGB)

            tbl = doc.add_table(rows=1, cols=5)
            tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            _docx_set_table_borders(tbl, BORDER_HEX)
            hdr_row = tbl.rows[0]
            _docx_set_row_header(hdr_row)
            _docx_set_row_cant_split(hdr_row)
            headers = [("Code", WD_ALIGN_PARAGRAPH.LEFT), ("Course Title", WD_ALIGN_PARAGRAPH.LEFT),
                       ("Units", WD_ALIGN_PARAGRAPH.RIGHT), ("Priority", WD_ALIGN_PARAGRAPH.LEFT),
                       ("Tags & Notes", WD_ALIGN_PARAGRAPH.LEFT)]
            for idx, (h_txt, align) in enumerate(headers):
                cell = hdr_row.cells[idx]
                _docx_set_cell_shading(cell, FAIL_INK_HEX if t_exceeds else MAROON_HEX)
                _docx_set_cell_margins(cell, top=42, bottom=42, left=65, right=65)
                p = cell.paragraphs[0]
                p.alignment = align
                p.paragraph_format.space_after = Pt(0)
                _docx_write_run(p, h_txt, size=8.0, bold=True, color=(255, 255, 255))

            for c_idx, course in enumerate(term.get("courses") or []):
                row = tbl.add_row()
                _docx_set_row_cant_split(row)
                bg_hex = "FFFFFF" if c_idx % 2 == 0 else ROW_ALT_HEX
                prio_txt = _format_course_priority(course)
                tags_txt = _format_course_tags(course, term, off_cap)
                c_vals = [
                    (str(course.get("code") or ""), True, WD_ALIGN_PARAGRAPH.LEFT, INK_DARK_RGB, bg_hex),
                    (str(course.get("title") or ""), False, WD_ALIGN_PARAGRAPH.LEFT, INK_DARK_RGB, bg_hex),
                    (f"{float(course.get('units') or 0.0):.1f}", False, WD_ALIGN_PARAGRAPH.RIGHT, INK_DARK_RGB, bg_hex),
                    (prio_txt, prio_txt != "-", WD_ALIGN_PARAGRAPH.LEFT, BLUE_INK_RGB if prio_txt != "-" else INK_MUTED_RGB, BLUE_BG_HEX if prio_txt != "-" else bg_hex),
                    (tags_txt, bool(course.get("is_retake")), WD_ALIGN_PARAGRAPH.LEFT,
                     FAIL_INK_RGB if course.get("is_retake") else (WARN_INK_RGB if (course.get("assumes_petition") or term.get("overload_applied")) else INK_MUTED_RGB),
                     bg_hex),
                ]
                for col_i, (txt, is_b, align, fg_rgb, cell_bg) in enumerate(c_vals):
                    cell = row.cells[col_i]
                    _docx_set_cell_shading(cell, cell_bg)
                    _docx_set_cell_margins(cell, top=38, bottom=38, left=65, right=65)
                    p = cell.paragraphs[0]
                    p.alignment = align
                    p.paragraph_format.space_after = Pt(0)
                    _docx_write_run(p, txt, size=7.8, bold=is_b, color=fg_rgb)

            # Footer summary row
            f_row = tbl.add_row()
            _docx_set_row_cant_split(f_row)
            merged_left = f_row.cells[0].merge(f_row.cells[1])
            _docx_set_cell_shading(merged_left, SUBHEADER_HEX)
            _docx_set_cell_margins(merged_left, top=40, bottom=40, left=65, right=65)
            mp = merged_left.paragraphs[0]
            mp.paragraph_format.space_after = Pt(0)
            _docx_write_run(mp, f"Term Total / Prescribed Cap  (Projected After Term: {t_proj_after})", size=8.0, bold=True, color=INK_DARK_RGB)

            u_cell = f_row.cells[2]
            _docx_set_cell_shading(u_cell, SUBHEADER_HEX)
            _docx_set_cell_margins(u_cell, top=40, bottom=40, left=65, right=65)
            up = u_cell.paragraphs[0]
            up.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            up.paragraph_format.space_after = Pt(0)
            _docx_write_run(up, f"{t_total:.1f} / {t_cap:.1f}u", size=8.0, bold=True, color=INK_DARK_RGB)

            merged_right = f_row.cells[3].merge(f_row.cells[4])
            _docx_set_cell_shading(merged_right, SUBHEADER_HEX)
            _docx_set_cell_margins(merged_right, top=40, bottom=40, left=65, right=65)
            mrp = merged_right.paragraphs[0]
            mrp.paragraph_format.space_after = Pt(0)
            footer_note = f"Standing: {t_standing} | Earned After: {float(term.get('earned_units_after') or 0.0):.1f}u"
            if term.get("overload_applied"):
                footer_note += f" | Overload +{float(term.get('overload_delta_units') or 0.0):.1f}u"
            _docx_write_run(mrp, footer_note, size=7.8, italic=True, color=INK_MUTED_RGB)

            _docx_set_col_widths(tbl, [0.90, 2.55, 0.72, 1.25, 1.98])

    # 5. 5-Rule Verification Checklist
    _docx_add_section_heading(doc, "4. 5-Rule Academic Policy Verification Checklist")
    rules = plan.get("rule_verification") or []
    r_tbl = doc.add_table(rows=1, cols=3)
    r_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _docx_set_table_borders(r_tbl, BORDER_HEX)
    r_hdr = r_tbl.rows[0]
    _docx_set_row_header(r_hdr)
    _docx_set_row_cant_split(r_hdr)
    for idx, h_txt in enumerate(("Policy Rule", "Status", "Verification Detail")):
        cell = r_hdr.cells[idx]
        _docx_set_cell_shading(cell, MAROON_HEX)
        _docx_set_cell_margins(cell, top=45, bottom=45, left=75, right=75)
        p = cell.paragraphs[0]
        if idx == 1:
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_after = Pt(0)
        _docx_write_run(p, h_txt, size=8.5, bold=True, color=(255, 255, 255))

    for r_idx, rv in enumerate(rules):
        row = r_tbl.add_row()
        _docx_set_row_cant_split(row)
        passed = bool(rv.get("passed"))
        bg_hex = "FFFFFF" if r_idx % 2 == 0 else ROW_ALT_HEX
        row_cells = [
            (str(rv.get("label") or rv.get("id") or "Rule"), True, WD_ALIGN_PARAGRAPH.LEFT, INK_DARK_RGB, bg_hex),
            ("PASS" if passed else "FAIL", True, WD_ALIGN_PARAGRAPH.CENTER,
             PASS_INK_RGB if passed else FAIL_INK_RGB, PASS_BG_HEX if passed else FAIL_BG_HEX),
            (str(rv.get("detail") or ""), False, WD_ALIGN_PARAGRAPH.LEFT, INK_DARK_RGB, bg_hex),
        ]
        for c_i, (txt, is_b, align, fg_rgb, cell_bg) in enumerate(row_cells):
            cell = row.cells[c_i]
            _docx_set_cell_shading(cell, cell_bg)
            _docx_set_cell_margins(cell, top=42, bottom=42, left=75, right=75)
            p = cell.paragraphs[0]
            p.alignment = align
            p.paragraph_format.space_after = Pt(0)
            _docx_write_run(p, txt, size=8.2, bold=is_b, color=fg_rgb)
    _docx_set_col_widths(r_tbl, [2.15, 0.75, 4.50])

    # 6. Curriculum Guide AI Advising Summary
    _docx_add_section_heading(doc, "5. Curriculum Guide AI Advising Summary")
    advice_md = str(plan.get("advice_markdown") or "").strip()
    if advice_md:
        for raw_ln in advice_md.split("\n"):
            kind, cleaned = _strip_markdown_line(raw_ln)
            if kind == "blank" or not cleaned:
                continue
            p = doc.add_paragraph()
            if kind == "h1":
                p.paragraph_format.space_before = Pt(5)
                p.paragraph_format.space_after = Pt(2)
                _docx_write_run(p, cleaned, size=9.0, bold=True, color=MAROON_RGB)
            elif kind == "quote":
                p.paragraph_format.left_indent = Inches(0.2)
                p.paragraph_format.space_after = Pt(3)
                _docx_write_run(p, cleaned, size=8.3, italic=True, color=INK_DARK_RGB)
            elif kind == "bullet":
                p.paragraph_format.left_indent = Inches(0.2)
                p.paragraph_format.space_after = Pt(1.5)
                _docx_write_run(p, f"• {cleaned}", size=8.1, color=INK_DARK_RGB)
            else:
                p.paragraph_format.space_after = Pt(2.5)
                _docx_write_run(p, cleaned, size=8.2, color=INK_DARK_RGB)
    else:
        p = doc.add_paragraph()
        _docx_write_run(p, "No additional advising summary provided.", size=8.5, italic=True, color=INK_MUTED_RGB)

    meta_p = doc.add_paragraph()
    meta_p.paragraph_format.space_before = Pt(6)
    _docx_write_run(meta_p, _ai_footer_label(plan), size=7.6, italic=True, color=INK_MUTED_RGB)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# PDF EXPORTER (fpdf2, strictly white paper & Latin-1 safe)
# ---------------------------------------------------------------------------

class _PlanOfStudyPDF(FPDF):
    def __init__(self, prog_code: str, timestamp_pst: str):
        super().__init__(orientation="P", unit="mm", format="Letter")
        self._prog_code = _pdf_safe_text(prog_code)
        self._timestamp_pst = _pdf_safe_text(timestamp_pst)
        self.set_margins(12.0, 12.0, 12.0)
        self.set_auto_page_break(auto=True, margin=13.0)
        self.alias_nb_pages()

    def footer(self):
        self.set_y(-10.0)
        self.set_font("Helvetica", "I", 7)
        self.set_text_color(*INK_MUTED_RGB)
        self.cell(
            0,
            5,
            f"USeP College of Engineering | Plan of Study ({self._prog_code}) | {self._timestamp_pst} | Page {self.page_no()}/{{nb}}",
            align="C",
        )


def _pdf_wrap_lines(pdf: FPDF, text: str, max_w: float) -> List[str]:
    safe = _pdf_safe_text(text)
    if not safe:
        return [""]
    # fpdf2 2.8+: dry_run=True, output="LINES" wraps accurately using active font
    usable_w = max(4.0, max_w - 2.0)
    try:
        lines = pdf.multi_cell(usable_w, 4.0, safe, dry_run=True, output="LINES")
        return lines if lines else [""]
    except Exception:
        return safe.split("\n")


def _pdf_ensure_space(pdf: FPDF, needed_h: float) -> bool:
    if pdf.get_y() + needed_h > pdf.page_break_trigger:
        pdf.add_page()
        return True
    return False


def _pdf_section_heading(pdf: FPDF, title: str) -> None:
    _pdf_ensure_space(pdf, 12.0)
    pdf.ln(3.0)
    pdf.set_font("Helvetica", "B", 10.5)
    pdf.set_text_color(*MAROON_RGB)
    pdf.cell(0, 6.0, _pdf_safe_text(title), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    y = pdf.get_y()
    pdf.set_draw_color(*MAROON_RGB)
    pdf.set_line_width(0.45)
    pdf.line(pdf.l_margin, y, pdf.w - pdf.r_margin, y)
    pdf.set_line_width(0.2)
    pdf.ln(2.0)


def _pdf_draw_row(
    pdf: FPDF,
    widths: List[float],
    texts: List[str],
    aligns: List[str],
    fills: List[Tuple[int, int, int]],
    text_colors: List[Tuple[int, int, int]],
    styles: List[str],
    font_size: float = 7.3,
    line_h: float = 3.6,
    pad_y: float = 1.2,
    border_rgb: Tuple[int, int, int] = BORDER_RGB,
    on_page_break_header: Optional[Any] = None,
) -> None:
    # Measure required height across wrapped columns
    col_lines: List[List[str]] = []
    max_lines = 1
    for i, txt in enumerate(texts):
        pdf.set_font("Helvetica", styles[i], font_size)
        lines = _pdf_wrap_lines(pdf, txt, widths[i])
        col_lines.append(lines)
        if len(lines) > max_lines:
            max_lines = len(lines)
    row_h = max_lines * line_h + 2.0 * pad_y

    if _pdf_ensure_space(pdf, row_h) and on_page_break_header is not None:
        on_page_break_header()

    x0 = pdf.l_margin
    y0 = pdf.get_y()
    pdf.set_draw_color(*border_rgb)
    x = x0
    for i, w in enumerate(widths):
        pdf.set_fill_color(*fills[i])
        pdf.rect(x, y0, w, row_h, style="DF")
        pdf.set_font("Helvetica", styles[i], font_size)
        pdf.set_text_color(*text_colors[i])
        lines = col_lines[i]
        block_h = len(lines) * line_h
        ty = y0 + (row_h - block_h) / 2.0
        for ln in lines:
            pdf.set_xy(x + 1.0, ty)
            pdf.cell(w - 2.0, line_h, ln, align=aligns[i])
            ty += line_h
        x += w
    pdf.set_xy(x0, y0 + row_h)


def generate_plan_of_study_pdf(plan: Dict[str, Any]) -> bytes:
    """
    Renders an official white-paper PDF Plan of Study report via fpdf2 and returns raw bytes.
    All Unicode punctuation and emojis are sanitized for Latin-1 core fonts.
    """
    prog_code = str(plan.get("program_code") or "BSEE")
    prog_title = str(plan.get("program_title") or prog_code)
    ts_pst = _safe_timestamp_pst(plan)
    st = plan.get("starting_standing") or {}
    max_res = int(plan.get("max_residency_years") or 6)
    off_cap = float(plan.get("off_semester_unit_cap") or 6.0)
    within_res = bool(plan.get("within_residency_limit", True))
    total_yrs = float(plan.get("total_program_years") or 0.0)
    loa_excl_yrs = float(plan.get("loa_excluded_years") or 0.0)
    proj_cal_yrs = float(
        plan.get("projected_calendar_years")
        if plan.get("projected_calendar_years") is not None
        else (total_yrs + loa_excl_yrs)
    )
    loa_note_text = _format_loa_note(plan)
    proj_term = str(plan.get("projected_completion_term") or "N/A")
    earned_u = float(plan.get("total_completed_units") or st.get("earned_units") or 0.0)
    rem_u = float(plan.get("total_remaining_units") or st.get("remaining_units") or 0.0)
    total_u = float(plan.get("total_program_units") or st.get("total_program_units") or 0.0)
    comp_pct = float(st.get("completion_pct") or ((earned_u / total_u * 100.0) if total_u > 0 else 0.0))

    pdf = _PlanOfStudyPDF(prog_code=prog_code, timestamp_pst=ts_pst)
    pdf.add_page()
    pw = pdf.w - pdf.l_margin - pdf.r_margin  # ~191.9 mm on Letter

    # 1. Institutional Header Banner
    pdf.set_fill_color(*MAROON_RGB)
    pdf.set_draw_color(*MAROON_RGB)
    pdf.rect(pdf.l_margin, pdf.get_y(), pw, 21.0, style="F")
    pdf.set_xy(pdf.l_margin + 2.0, pdf.get_y() + 2.5)
    pdf.set_font("Helvetica", "B", 12.5)
    pdf.set_text_color(255, 255, 255)
    pdf.cell(pw - 4.0, 5.5, _pdf_safe_text("UNIVERSITY OF SOUTHEASTERN PHILIPPINES"), align="C", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "", 9.0)
    pdf.set_text_color(254, 242, 242)
    pdf.cell(pw, 5.0, _pdf_safe_text("College of Engineering | Constraint-Aware Plan of Study & Graduation Roadmap"), align="C", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "I", 8.0)
    pdf.set_text_color(255, 255, 255)
    pdf.cell(pw, 4.5, _pdf_safe_text(f"{prog_title} ({prog_code})  |  Generated: {ts_pst}"), align="C", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_y(pdf.get_y() + 5.0)

    # 2. Student Summary & 6-Year Residency Analysis
    _pdf_section_heading(pdf, "1. Student Academic Standing & 6-Year Residency Analysis")
    sum_w = [pw * 0.21, pw * 0.29, pw * 0.21, pw * 0.29]
    summary_rows = [
        ("Current Year Level", st.get("year_standing_display") or st.get("year_level_label") or "N/A",
         "Academic Standing", st.get("standing") or "N/A"),
        ("Earned Units", f"{earned_u:.1f} / {total_u:.1f} units ({comp_pct:.1f}%)",
         "Remaining Units", f"{rem_u:.1f} units"),
        ("Starting Term", f"Year {plan.get('starting_year', 1)} | {plan.get('starting_semester', '1st Semester')}",
         "Projected Completion", proj_term),
        ("Total Residency",
         f"{total_yrs:.1f} counted yr(s) (Max: {max_res} yrs; Cal.: {proj_cal_yrs:.1f} yrs)"
         if loa_excl_yrs > 0
         else f"{total_yrs:.1f} yr(s) (Max: {max_res} yrs)",
         "Residency Status", "WITHIN LIMIT" if within_res else f"EXCEEDS {max_res}-YR LIMIT"),
    ]
    for r_idx, (l1, v1, l2, v2) in enumerate(summary_rows):
        v2_fill = (PASS_BG_RGB if within_res else FAIL_BG_RGB) if r_idx == 3 else (255, 255, 255)
        v2_ink = (PASS_INK_RGB if within_res else FAIL_INK_RGB) if r_idx == 3 else INK_DARK_RGB
        v2_style = "B" if r_idx == 3 else ""
        _pdf_draw_row(
            pdf,
            sum_w,
            [l1, str(v1), l2, str(v2)],
            ["L", "L", "L", "L"],
            [SUBHEADER_RGB, (255, 255, 255), SUBHEADER_RGB, v2_fill],
            [INK_MUTED_RGB, INK_DARK_RGB, INK_MUTED_RGB, v2_ink],
            ["B", "", "B", v2_style],
            font_size=7.6,
            pad_y=1.4,
        )

    if st.get("standing") == "Irregular" and st.get("standing_reason"):
        pdf.ln(1.5)
        pdf.set_font("Helvetica", "B", 7.4)
        pdf.set_text_color(*WARN_INK_RGB)
        pdf.multi_cell(pw, 3.8, _pdf_safe_text(f"Standing Note: {st['standing_reason']}"))

    if loa_note_text:
        pdf.ln(1.8)
        _pdf_draw_row(
            pdf,
            [pw],
            [f"LOA Residency Exclusion: {loa_note_text}"],
            ["L"],
            [BLUE_BG_RGB],
            [BLUE_INK_RGB],
            ["B"],
            font_size=7.4,
            line_h=3.8,
            pad_y=1.6,
            border_rgb=BLUE_INK_RGB,
        )

    if not within_res:
        pdf.ln(2.0)
        warn_msg = f"RESIDENCY WARNING: {plan.get('residency_warning') or f'Exceeds {max_res}-Year Residency Limit'}"
        chain = plan.get("bottleneck_chain") or []
        chain_line = ""
        if chain:
            chain_str = " -> ".join(
                f"{item.get('code', '')} ({item.get('scheduled_term', '')})"
                for item in chain if isinstance(item, dict)
            )
            chain_line = f"\nCritical Bottleneck Chain: {chain_str}"
        _pdf_draw_row(
            pdf,
            [pw],
            [warn_msg + chain_line],
            ["L"],
            [FAIL_BG_RGB],
            [FAIL_INK_RGB],
            ["B"],
            font_size=7.8,
            line_h=4.0,
            pad_y=2.2,
            border_rgb=FAIL_INK_RGB,
        )

    # 3. Completed & Failed Courses Segregated by Year Level & Semester
    _pdf_section_heading(pdf, "2. Completed & Failed Courses Segregated by Year Level & Semester")
    comp_groups, fail_groups = _extract_segregated_groups(plan)

    def _pdf_seg_table(title: str, groups: List[Dict[str, Any]], hdr_rgb: Tuple[int, int, int], empty_msg: str):
        _pdf_ensure_space(pdf, 12.0)
        pdf.set_font("Helvetica", "B", 8.4)
        pdf.set_text_color(*hdr_rgb)
        pdf.cell(0, 4.8, _pdf_safe_text(title), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        if not groups:
            pdf.set_font("Helvetica", "I", 7.6)
            pdf.set_text_color(*INK_MUTED_RGB)
            pdf.cell(0, 4.2, _pdf_safe_text(empty_msg), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.ln(1.0)
            return
        gw = [pw * 0.25, pw * 0.65, pw * 0.10]

        def _draw_hdr():
            _pdf_draw_row(
                pdf, gw, ["Curriculum Term", "Courses", "Units"],
                ["L", "L", "R"],
                [hdr_rgb, hdr_rgb, hdr_rgb],
                [(255, 255, 255)] * 3,
                ["B", "B", "B"],
                font_size=7.3, pad_y=1.2,
            )

        _draw_hdr()
        for idx, g in enumerate(groups):
            bg = (255, 255, 255) if idx % 2 == 0 else ROW_ALT_RGB
            g_courses = g.get("courses") or []
            g_units = float(g.get("total_units") if g.get("total_units") is not None else sum(float(c.get("units") or 0.0) for c in g_courses))
            codes_str = ", ".join(
                f"{c.get('code', '')}" + (f" ({c.get('priority_badge')})" if c.get("priority_badge") and "Failed" in title else "")
                for c in g_courses
            ) or "-"
            _pdf_draw_row(
                pdf, gw,
                [str(g.get("label") or g.get("key") or "Term"), codes_str, f"{g_units:.1f}u"],
                ["L", "L", "R"],
                [bg, bg, bg],
                [INK_DARK_RGB, INK_DARK_RGB, INK_DARK_RGB],
                ["B", "", ""],
                font_size=7.2, pad_y=1.1,
                on_page_break_header=_draw_hdr,
            )
        pdf.ln(1.5)

    _pdf_seg_table("Completed Courses by Term", comp_groups, PASS_INK_RGB, "No completed courses recorded yet.")
    _pdf_seg_table("Failed / Retake Courses by Term", fail_groups, FAIL_INK_RGB, "No failed or retake courses recorded.")

    # 4. Projected Semester-by-Semester Plan of Study
    _pdf_section_heading(pdf, "3. Projected Semester-by-Semester Plan of Study")
    terms = plan.get("terms") or []
    if not terms:
        pdf.set_font("Helvetica", "B", 8.5)
        pdf.set_text_color(*PASS_INK_RGB)
        pdf.cell(0, 5.5, _pdf_safe_text("All curriculum requirements are already completed."), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    else:
        tw = [pw * 0.125, pw * 0.345, pw * 0.08, pw * 0.17, pw * 0.28]
        for term in terms:
            _pdf_ensure_space(pdf, 18.0)
            t_label = str(term.get("label") or "Term")
            t_total = float(term.get("total_units") or 0.0)
            t_cap = float(term.get("regular_cap_units") or 0.0)
            t_res = float(term.get("residency_years_after") or 0.0)
            t_yr_lbl = str(term.get("year_level_label") or "")
            t_standing = str(term.get("standing") or "")
            t_proj_after = str(term.get("projected_year_level_label_after") or t_yr_lbl)
            t_exceeds = bool(term.get("exceeds_residency_limit"))
            hdr_rgb = FAIL_INK_RGB if t_exceeds else MAROON_RGB

            badges = [f"Residency Yr {t_res:.1f}", f"{t_yr_lbl} ({t_standing})"]
            if term.get("is_off_semester"):
                badges.append(f"Off-Semester <= {off_cap:.0f}u")
            if term.get("overload_applied"):
                badges.append("Final Semester Overload Allowed")
            if t_exceeds:
                badges.append(f"EXCEEDS {max_res}-YR LIMIT")

            pdf.set_font("Helvetica", "B", 8.6)
            pdf.set_text_color(*hdr_rgb)
            pdf.cell(0, 4.8, _pdf_safe_text(f"{t_label}   |   {' | '.join(badges)}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

            def _draw_term_hdr():
                _pdf_draw_row(
                    pdf, tw,
                    ["Code", "Course Title", "Units", "Priority", "Tags & Notes"],
                    ["L", "L", "R", "L", "L"],
                    [hdr_rgb] * 5,
                    [(255, 255, 255)] * 5,
                    ["B"] * 5,
                    font_size=7.2, pad_y=1.1,
                )

            _draw_term_hdr()
            for idx, course in enumerate(term.get("courses") or []):
                bg = (255, 255, 255) if idx % 2 == 0 else ROW_ALT_RGB
                prio = _format_course_priority(course)
                tags = _format_course_tags(course, term, off_cap)
                has_prio = prio != "-"
                tag_ink = (
                    FAIL_INK_RGB if course.get("is_retake")
                    else (WARN_INK_RGB if (course.get("assumes_petition") or term.get("overload_applied")) else INK_MUTED_RGB)
                )
                _pdf_draw_row(
                    pdf, tw,
                    [
                        str(course.get("code") or ""),
                        str(course.get("title") or ""),
                        f"{float(course.get('units') or 0.0):.1f}",
                        prio,
                        tags,
                    ],
                    ["L", "L", "R", "L", "L"],
                    [bg, bg, bg, BLUE_BG_RGB if has_prio else bg, bg],
                    [INK_DARK_RGB, INK_DARK_RGB, INK_DARK_RGB, BLUE_INK_RGB if has_prio else INK_MUTED_RGB, tag_ink],
                    ["B", "", "", "B" if has_prio else "", "B" if course.get("is_retake") else ""],
                    font_size=6.9, line_h=3.4, pad_y=1.0,
                    on_page_break_header=_draw_term_hdr,
                )

            # Term total / cap footer row
            foot_right = f"Standing: {t_standing} | Earned After: {float(term.get('earned_units_after') or 0.0):.1f}u"
            if term.get("overload_applied"):
                foot_right += f" | Overload +{float(term.get('overload_delta_units') or 0.0):.1f}u"
            _pdf_draw_row(
                pdf,
                [tw[0] + tw[1], tw[2], tw[3] + tw[4]],
                [f"Term Total / Prescribed Cap (After: {t_proj_after})", f"{t_total:.1f}/{t_cap:.1f}u", foot_right],
                ["L", "R", "L"],
                [SUBHEADER_RGB] * 3,
                [INK_DARK_RGB, INK_DARK_RGB, INK_MUTED_RGB],
                ["B", "B", "I"],
                font_size=6.9, pad_y=1.1,
            )
            pdf.ln(2.2)

    # 5. 5-Rule Verification Checklist
    _pdf_section_heading(pdf, "4. 5-Rule Academic Policy Verification Checklist")
    rw = [pw * 0.28, pw * 0.10, pw * 0.62]

    def _draw_rule_hdr():
        _pdf_draw_row(
            pdf, rw,
            ["Policy Rule", "Status", "Verification Detail"],
            ["L", "C", "L"],
            [MAROON_RGB] * 3,
            [(255, 255, 255)] * 3,
            ["B"] * 3,
            font_size=7.4, pad_y=1.2,
        )

    _draw_rule_hdr()
    for idx, rv in enumerate(plan.get("rule_verification") or []):
        bg = (255, 255, 255) if idx % 2 == 0 else ROW_ALT_RGB
        passed = bool(rv.get("passed"))
        _pdf_draw_row(
            pdf, rw,
            [str(rv.get("label") or rv.get("id") or "Rule"), "PASS" if passed else "FAIL", str(rv.get("detail") or "")],
            ["L", "C", "L"],
            [bg, PASS_BG_RGB if passed else FAIL_BG_RGB, bg],
            [INK_DARK_RGB, PASS_INK_RGB if passed else FAIL_INK_RGB, INK_DARK_RGB],
            ["B", "B", ""],
            font_size=7.2, pad_y=1.1,
            on_page_break_header=_draw_rule_hdr,
        )

    # 6. Curriculum Guide AI Advising Summary
    _pdf_section_heading(pdf, "5. Curriculum Guide AI Advising Summary")
    advice_md = str(plan.get("advice_markdown") or "").strip()
    if advice_md:
        for raw_ln in advice_md.split("\n"):
            kind, cleaned = _strip_markdown_line(raw_ln)
            if kind == "blank" or not cleaned:
                continue
            safe_ln = _pdf_safe_text(cleaned)
            if not safe_ln:
                continue
            _pdf_ensure_space(pdf, 5.0)
            if kind == "h1":
                pdf.ln(1.0)
                pdf.set_font("Helvetica", "B", 8.0)
                pdf.set_text_color(*MAROON_RGB)
                pdf.multi_cell(pw, 3.8, safe_ln)
            elif kind == "quote":
                pdf.set_font("Helvetica", "I", 7.4)
                pdf.set_text_color(*INK_DARK_RGB)
                pdf.set_x(pdf.l_margin + 3.0)
                pdf.multi_cell(pw - 3.0, 3.6, safe_ln)
            elif kind == "bullet":
                pdf.set_font("Helvetica", "", 7.2)
                pdf.set_text_color(*INK_DARK_RGB)
                pdf.set_x(pdf.l_margin + 3.0)
                pdf.multi_cell(pw - 3.0, 3.5, f"- {safe_ln}")
            else:
                pdf.set_font("Helvetica", "", 7.3)
                pdf.set_text_color(*INK_DARK_RGB)
                pdf.multi_cell(pw, 3.6, safe_ln)
    else:
        pdf.set_font("Helvetica", "I", 7.6)
        pdf.set_text_color(*INK_MUTED_RGB)
        pdf.cell(0, 4.5, _pdf_safe_text("No additional advising summary provided."), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.ln(2.0)
    pdf.set_font("Helvetica", "I", 6.9)
    pdf.set_text_color(*INK_MUTED_RGB)
    pdf.multi_cell(pw, 3.4, _pdf_safe_text(_ai_footer_label(plan)))

    return bytes(pdf.output())
