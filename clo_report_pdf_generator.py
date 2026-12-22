"""
Generates the official University of Southeastern Philippines (USeP)
Course Learning Outcome Evaluation Result PDF (FM-USeP-MID-10, Issue Status 01, Rev 00),
strictly conforming to:
  - controlled documents/FM-USeP-MID-10 Course Learning Outcome Evaluation Result.xlsx
  - AEE 321_EE 3A_CLO Report.pdf
"""

import base64
import os
import re
import tempfile
from typing import Any, Dict, List, Optional, Tuple
from fpdf import FPDF

import time_utils

from models import SyllabusBlueprint
from excel_generator import _get_item_clo_points, _get_student_clo_score


def _clean_pdf_text(val: Any, has_ttf: bool = True) -> str:
    """Sanitizes text cleanly for Arial TrueType or Helvetica Latin-1 fallback."""
    if val is None:
        return ""
    s = str(val)
    replacements = {
        "\u2013": "–" if has_ttf else "-",
        "\u2014": "—" if has_ttf else "--",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2022": "•" if has_ttf else "*",
        "\u25cf": "•" if has_ttf else "*",
        "\u2713": "[/]",
        "\u2714": "[/]",
        "\u2717": "[x]",
        "\u2718": "[x]",
        "\u2192": "→" if has_ttf else "->",
        "\u2265": "≥" if has_ttf else ">=",
        "\u2264": "≤" if has_ttf else "<=",
        "\u00a0": " ",
        "\u200b": "",
        "\ufeff": "",
    }
    for k, v in replacements.items():
        s = s.replace(k, v)
    s = re.sub(r"[\U00010000-\U0010ffff]", "", s)
    if not has_ttf:
        return s.encode("latin-1", "replace").decode("latin-1")
    return s


def _save_data_url_image(data_url: str) -> Optional[str]:
    if not data_url or not isinstance(data_url, str):
        return None
    if not data_url.startswith("data:image"):
        return data_url if os.path.exists(data_url) else None
    try:
        header, b64_data = data_url.split(",", 1)
        ext = ".png" if "png" in header else ".jpg"
        raw_bytes = base64.b64decode(b64_data)
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=ext)
        tmp.write(raw_bytes)
        tmp.close()
        return tmp.name
    except Exception:
        return None


def _wrap_pdf_text_lines(pdf: FPDF, text: str, max_w: float, has_ttf: bool = True) -> List[str]:
    """Wraps text into lines fitting within max_w mm at the current font settings."""
    clean = _clean_pdf_text(text, has_ttf)
    lines: List[str] = []
    for raw_para in clean.split("\n"):
        raw_para = raw_para.strip()
        if not raw_para:
            continue
        words = raw_para.split(" ")
        cur = ""
        for w in words:
            cand = f"{cur} {w}".strip() if cur else w
            if pdf.get_string_width(cand) <= max_w:
                cur = cand
            else:
                if cur:
                    lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
    return lines or ["N/A"]


def _short_sa_component_label(cat_name: str, sa_code: str, weight_pct: float) -> str:
    """
    Formats Summative Assessment component label to match official FM-USeP-MID-10:
      - 'Summative Assessment 1 (Quizzes)' (40%) -> 'Quiz (40%)'
      - 'Summative Assessment 2 (Term Examination)' (60%) -> 'Exam (60%)'
    """
    low = (cat_name or "").lower()
    wt_str = f"{weight_pct:.0f}%"
    if "quiz" in low:
        return f"Quiz ({wt_str})"
    if "exam" in low:
        return f"Exam ({wt_str})"
    m_par = re.search(r"\(([^)]+)\)", cat_name or "")
    if m_par:
        inner = m_par.group(1).strip()
        if inner.lower() == "quizzes":
            inner = "Quiz"
        elif "examination" in inner.lower():
            inner = "Exam"
        return f"{inner} ({wt_str})"
    clean_name = re.sub(r"^Summative\s+Assessment\s*\d*\s*[-:]?\s*", "", cat_name or sa_code, flags=re.I).strip()
    return f"{clean_name or sa_code} ({wt_str})"


def _format_units_short(credit_units: str) -> str:
    """Formats '3.0 Units – Lecture' -> '3 Units' or '2.0 Units' -> '2 Units'."""
    raw = str(credit_units or "3 Units").strip()
    m = re.search(r"(\d+(?:\.\d+)?)\s*Unit", raw, re.I)
    if m:
        val = float(m.group(1))
        val_str = f"{int(val)}" if abs(val - round(val)) < 1e-6 else f"{val:.1f}"
        return f"{val_str} Units" if val != 1 else "1 Unit"
    return raw


def _format_program_short(program_name: str, department: str, program_code: str) -> str:
    """Formats 'Bachelor of Science in Electrical Engineering' -> 'Electrical Engineering'."""
    pname = str(program_name or "").strip()
    if "," in pname:
        parts = [
            re.sub(r"^Bachelor\s+of\s+Science\s+in\s+", "", p.strip(), flags=re.I).strip()
            for p in pname.split(",")
            if p.strip()
        ]
        if parts:
            return ", ".join(parts)
    cleaned = re.sub(r"^Bachelor\s+of\s+Science\s+in\s+", "", pname, flags=re.I).strip()
    cleaned = re.sub(r"\s*\([^)]*\)\s*$", "", cleaned).strip()
    if cleaned:
        return cleaned
    dept_clean = re.sub(r"^Department\s+of\s+", "", str(department or ""), flags=re.I).strip()
    return dept_clean or program_code or "Engineering"


DEFAULT_ASSESSMENT_PLAN_CELL_TEXT = (
    "Objective / Concept-type\n"
    "Items Score / Problem Solving\n"
    "Items Score (with Rubric in\n"
    "Problem Solving) / Short\n"
    "Essay Items Score (with\n"
    "Rubric in Short Essay)"
)


class USePCLOReportPDF(FPDF):
    """Official USeP FM-USeP-MID-10 A4 Portrait PDF with Cinzel Bold + Arial TrueType + Footer."""

    def __init__(self, academic_unit: str = "College of Engineering"):
        super().__init__(orientation="P", unit="mm", format="A4")
        self.set_auto_page_break(auto=False)
        self.set_margins(left=18.0, top=12.0, right=18.0)
        self.academic_unit = academic_unit

        base_dir = os.path.dirname(os.path.abspath(__file__))
        win_fonts = "C:/Windows/Fonts"
        self.has_ttf = False
        arial_path = os.path.join(win_fonts, "arial.ttf")
        arialbd_path = os.path.join(win_fonts, "arialbd.ttf")
        if os.path.exists(arial_path) and os.path.exists(arialbd_path):
            try:
                self.add_font("Arial", "", arial_path)
                self.add_font("Arial", "B", arialbd_path)
                if os.path.exists(os.path.join(win_fonts, "ariali.ttf")):
                    self.add_font("Arial", "I", os.path.join(win_fonts, "ariali.ttf"))
                self.font_main = "Arial"
                self.has_ttf = True
            except Exception:
                self.font_main = "Helvetica"
        else:
            self.font_main = "Helvetica"

        cinzel_local = os.path.join(base_dir, "fonts", "Cinzel-Bold.otf")
        cinzel_win = os.path.join(win_fonts, "Cinzel-Bold.otf")
        cinzel_path = cinzel_local if os.path.exists(cinzel_local) else cinzel_win
        if os.path.exists(cinzel_path):
            try:
                self.add_font("Cinzel", "B", cinzel_path)
                self.font_cinzel = "Cinzel"
            except Exception:
                self.font_cinzel = self.font_main
        else:
            self.font_cinzel = self.font_main

    def footer(self):
        self.set_xy(18.0, 283.0)
        self.set_draw_color(180, 180, 180)
        self.set_line_width(0.2)
        self.line(18.0, 282.2, 192.0, 282.2)
        self.set_draw_color(0, 0, 0)
        self.set_text_color(0, 0, 0)
        self.set_font(self.font_main, "I", 8.0)
        self.cell(125.0, 5.5, _clean_pdf_text(self.academic_unit, self.has_ttf), border=0, align="L")
        self.cell(49.0, 5.5, f"Page {self.page_no()} of {{nb}}", border=0, align="R")


def _compute_clo_report_metrics(blueprint: SyllabusBlueprint) -> Tuple[List[Dict], Dict[str, float]]:
    """
    Computes the per-SA CLO achievement percentages and Overall Weighted Average (%)
    using the exact separated per-CLO student scores and weights from the Class Record.
    Falls back cleanly to syllabus summative assessment activities when no categories exist yet.
    """
    outcomes = blueprint.course_outcomes or []
    students = blueprint.students or []
    n_students = max(1, len(students))

    all_sa_clo_cols: List[Dict] = []
    sa_codes_ordered: List[str] = []
    sa_code_names: Dict[str, str] = {}
    sa_code_weights: Dict[str, float] = {}

    for cat in blueprint.categories:
        a_type = (cat.assessment_type or "SA").upper()
        if a_type != "SA":
            continue
        a_code = (cat.assessment_code or "SA1").upper()
        if a_code not in sa_codes_ordered:
            sa_codes_ordered.append(a_code)
            sa_code_names[a_code] = cat.name
            sa_code_weights[a_code] = float(cat.weight_pct or 0.0)

        n_items = max(1, len(cat.items))
        def_wt = float(cat.weight_pct or 0.0) / n_items
        for it in cat.items:
            it_wt = float(it.weight_pct) if float(it.weight_pct or 0.0) > 0 else def_wt
            clo_pairs = _get_item_clo_points(it)
            total_it_pts = sum(pts for _, pts in clo_pairs) or float(it.max_score or 30.0)
            n_clos = max(1, len(clo_pairs))
            for clo_id, clo_pts in clo_pairs:
                col_wt = round(it_wt * (clo_pts / total_it_pts), 4) if total_it_pts > 0 else round(it_wt / n_clos, 4)
                all_sa_clo_cols.append({
                    "term": cat.term,
                    "assessment_code": a_code,
                    "item": it,
                    "clo_id": clo_id.upper(),
                    "clo_pts": float(clo_pts),
                    "total_it_pts": float(total_it_pts),
                    "col_wt": col_wt,
                })

    sa_rows: List[Dict] = []
    overall_weighted: Dict[str, float] = {co.co_id: 0.0 for co in outcomes}
    weight_sums: Dict[str, float] = {co.co_id: 0.0 for co in outcomes}

    for sa_code in sa_codes_ordered:
        sa_wt = sa_code_weights.get(sa_code, 0.0)
        cat_name = sa_code_names.get(sa_code, sa_code)
        label = _short_sa_component_label(cat_name, sa_code, sa_wt)

        clo_pass_pcts: Dict[str, float] = {}
        clo_aligned_flags: Dict[str, bool] = {}

        for co in outcomes:
            co_key = co.co_id.upper()
            matching_cols = [
                col for col in all_sa_clo_cols
                if col["assessment_code"] == sa_code and col["clo_id"] == co_key
            ]
            if not matching_cols:
                clo_aligned_flags[co.co_id] = False
                clo_pass_pcts[co.co_id] = 0.0
                continue

            clo_aligned_flags[co.co_id] = True
            deg_cutoff = float(co.target_score_pct or 75.0)
            if deg_cutoff <= 1.0:
                deg_cutoff *= 100.0

            pass_cnt = 0
            sum_wt = sum(c["col_wt"] for c in matching_cols)
            for st in students:
                num = 0.0
                for c in matching_cols:
                    raw_sc = _get_student_clo_score(st, c["item"], c["clo_id"], c["clo_pts"], c["total_it_pts"])
                    sc_val = float(raw_sc) if raw_sc != "" and raw_sc is not None else 0.0
                    max_p = c["clo_pts"] if c["clo_pts"] > 0 else 1.0
                    num += sc_val * c["col_wt"] / max_p
                base50_grade = (num / sum_wt) * 50.0 + 50.0 if sum_wt > 0 else 50.0
                if base50_grade >= deg_cutoff:
                    pass_cnt += 1

            pct_val = (pass_cnt / n_students) * 100.0 if students else 0.0
            clo_pass_pcts[co.co_id] = pct_val
            w_dec = sa_wt / 100.0
            overall_weighted[co.co_id] += pct_val * w_dec
            weight_sums[co.co_id] += w_dec

        sa_rows.append({
            "sa_code": sa_code,
            "label": label,
            "weight_pct": sa_wt,
            "clo_aligned": clo_aligned_flags,
            "clo_pass_pcts": clo_pass_pcts,
        })

    # Graceful fallback when Class Record categories haven't been populated yet
    if not sa_rows:
        raw_acts = getattr(blueprint.metadata, "syllabus_assessment_activities", None) or []
        for act in raw_acts:
            a_type = str(act.get("type") or "").strip().lower()
            a_code = str(act.get("code") or "").strip().upper()
            if a_type.startswith("form") or a_code.startswith("FA"):
                continue
            wt = float(act.get("weight_pct") or 0.0)
            act_name = str(act.get("activity") or a_code or "Summative Assessment").strip()
            aligned_raw = str(act.get("clo_aligned") or "").upper()
            aligned_tokens = [tok.strip() for tok in re.split(r"[,;/]+", aligned_raw) if tok.strip()]
            clo_aligned_flags = {
                co.co_id: (True if not aligned_tokens else any(co.co_id.upper() in t or t in co.co_id.upper() for t in aligned_tokens))
                for co in outcomes
            }
            sa_rows.append({
                "sa_code": a_code or "SA",
                "label": _short_sa_component_label(act_name, a_code or "SA", wt),
                "weight_pct": wt,
                "clo_aligned": clo_aligned_flags,
                "clo_pass_pcts": {co.co_id: 0.0 for co in outcomes},
            })

    for co in outcomes:
        w_tot = weight_sums.get(co.co_id, 0.0)
        if w_tot > 0:
            overall_weighted[co.co_id] = overall_weighted[co.co_id] / w_tot
        else:
            overall_weighted[co.co_id] = 0.0

    return sa_rows, overall_weighted


def _resolve_clo_signatories(
    doc: Optional[Dict[str, Any]],
    meta: Any,
    faculty_name: str = "",
) -> Dict[str, Any]:
    """
    Resolves Faculty and Reviewer (Program Head / Associate Dean) signatory details
    for FM-USeP-MID-10 exports, gating reviewer signature image, role title, and
    approval date strictly on clo_report_workflow approval.
    """
    doc = doc if isinstance(doc, dict) else {}
    raw_clo_wf = doc.get("clo_report_workflow")
    clo_wf = raw_clo_wf if isinstance(raw_clo_wf, dict) else None

    is_approved = bool(
        clo_wf is not None
        and (
            str(clo_wf.get("status") or "").strip().lower() == "approved"
            or clo_wf.get("approved") is True
        )
    )

    # Faculty (Prepared by:) from clo_report_workflow.signatures or workflow.signatures faculty role
    fac_sig_obj: Dict[str, Any] = {}
    if clo_wf is not None:
        for s in reversed(clo_wf.get("signatures") or []):
            if not isinstance(s, dict):
                continue
            rk = str(s.get("role_key") or "").strip().lower()
            step = str(s.get("step") or "").strip().lower()
            rname = str(s.get("role") or "").strip().lower()
            if rk == "faculty" or step == "faculty_submission" or "faculty" in rname:
                fac_sig_obj = s
                break
    if not fac_sig_obj:
        for s in ((doc.get("workflow") or {}).get("signatures") or []):
            if not isinstance(s, dict):
                continue
            rk = str(s.get("role_key") or "").strip().lower()
            rname = str(s.get("role") or "").strip().lower()
            if rk == "faculty" or rname == "faculty":
                fac_sig_obj = s
                break

    fac_display_name = (
        faculty_name
        or getattr(meta, "faculty_name", "")
        or fac_sig_obj.get("name")
        or fac_sig_obj.get("full_name")
        or "FACULTY"
    ).strip().upper()
    fac_sig_data = str(fac_sig_obj.get("signature_data") or "").strip()
    fac_ts = fac_sig_obj.get("signed_at") or (clo_wf.get("submitted_at") if clo_wf else None)
    if fac_ts:
        fac_date_fmt = time_utils.format_pst(fac_ts, "%B %d, %Y")
        fac_date_str = f"Date: {fac_date_fmt}" if fac_date_fmt else f"Date: {time_utils.now_str('%B %d, %Y')}"
    else:
        fac_date_str = f"Date: {time_utils.now_str('%B %d, %Y')}"

    # Reviewer (Reviewed and Noted by:): NEVER fall back to doc["workflow"]["signatures"]
    rev_sig_obj: Dict[str, Any] = {}
    rev_role_title = "Program Head"
    rev_sig_data = ""
    rev_date_str = "Date:"
    rev_remarks = ""

    if is_approved and clo_wf is not None:
        reviewer_roles = {"program_head", "associate_dean", "dean", "admin"}
        for s in reversed(clo_wf.get("signatures") or []):
            if not isinstance(s, dict):
                continue
            rk = str(s.get("role_key") or "").strip().lower()
            step = str(s.get("step") or "").strip().lower()
            r_norm = str(s.get("role") or "").strip().lower().replace(" ", "_")
            if rk in reviewer_roles or step in reviewer_roles or r_norm in reviewer_roles:
                rev_sig_obj = s
                break

        rk_sel = str(rev_sig_obj.get("role_key") or "").strip().lower()
        step_sel = str(rev_sig_obj.get("step") or "").strip().lower()
        role_sel = str(rev_sig_obj.get("role") or "").strip().lower()
        if rk_sel == "associate_dean" or step_sel == "associate_dean" or "associate dean" in role_sel:
            rev_role_title = "Associate Dean"
        elif clo_wf.get("is_owner_program_head") and not rev_sig_obj:
            rev_role_title = "Associate Dean"
        else:
            rev_role_title = "Program Head"

        rev_sig_data = str(rev_sig_obj.get("signature_data") or "").strip()
        rev_display_name = (
            rev_sig_obj.get("name")
            or rev_sig_obj.get("full_name")
            or clo_wf.get("approved_by_name")
            or doc.get("program_head")
            or getattr(meta, "program_head", "")
            or "PROGRAM HEAD"
        ).strip().upper()

        raw_app_ts = clo_wf.get("approved_at") or rev_sig_obj.get("signed_at") or ""
        if raw_app_ts:
            app_date_fmt = time_utils.format_pst(raw_app_ts, "%B %d, %Y")
            rev_date_str = f"Date: {app_date_fmt}" if app_date_fmt else "Date:"
        else:
            rev_date_str = "Date:"

        rev_remarks = str(
            clo_wf.get("remarks")
            or clo_wf.get("approval_remarks")
            or rev_sig_obj.get("remarks")
            or ""
        ).strip()
        if not rev_remarks:
            for h_item in reversed(clo_wf.get("history") or []):
                if not isinstance(h_item, dict):
                    continue
                h_act = str(h_item.get("action") or "").strip().lower()
                h_rem = str(h_item.get("remarks") or "").strip()
                if h_rem and ("approv" in h_act or "endors" in h_act):
                    rev_remarks = h_rem
                    break
    else:
        rev_display_name = (
            doc.get("program_head")
            or getattr(meta, "program_head", "")
            or "PROGRAM HEAD"
        ).strip().upper()
        if clo_wf is not None and (
            clo_wf.get("is_owner_program_head")
            or str(clo_wf.get("status") or "").strip().lower() == "for_associate_dean"
        ):
            rev_role_title = "Associate Dean"

    return {
        "is_approved": is_approved,
        "faculty_name": fac_display_name,
        "faculty_sig_data": fac_sig_data,
        "faculty_role": "Faculty",
        "faculty_date_str": fac_date_str,
        "reviewer_name": rev_display_name,
        "reviewer_sig_data": rev_sig_data,
        "reviewer_role": rev_role_title,
        "reviewer_date_str": rev_date_str,
        "reviewer_remarks": rev_remarks,
    }


def generate_clo_report_pdf_bytes(
    blueprint: SyllabusBlueprint,
    doc: Optional[Dict[str, Any]] = None,
) -> bytes:
    """
    Generates the official USeP Course Learning Outcome Evaluation Result PDF
    conforming strictly to the controlled form FM-USeP-MID-10 (Issue Status 01, Rev 00).
    """
    meta = blueprint.metadata
    doc = doc or {}
    outcomes = blueprint.course_outcomes or []
    sa_rows, overall_weighted = _compute_clo_report_metrics(blueprint)

    academic_unit_str = (
        doc.get("academic_unit")
        or meta.academic_unit
        or doc.get("college")
        or meta.college
        or "College of Engineering"
    ).strip()

    pdf = USePCLOReportPDF(academic_unit=academic_unit_str)
    pdf.alias_nb_pages()
    pdf.add_page()

    fn = pdf.font_main
    has_ttf = pdf.has_ttf
    page_w = 210.0
    left_m = 18.0
    usable_w = page_w - 2 * left_m  # 174.0 mm
    y_max = 276.0
    temp_sig_files: List[str] = []

    try:
        # 1. Official Header (FM-USeP-MID-10 Controlled Form Header: Logo | Address | Doc Control Box)
        hdr_top_y = 12.0
        hdr_h = 26.5
        logo_box_w = 25.0
        ctrl_box_w = 50.0
        mid_addr_w = usable_w - logo_box_w - ctrl_box_w  # 99.0 mm

        pdf.set_draw_color(0, 0, 0)
        pdf.set_line_width(0.25)

        # 1a. Logo Box (Left)
        pdf.rect(left_m, hdr_top_y, logo_box_w, hdr_h)
        base_dir = os.path.dirname(os.path.abspath(__file__))
        logo_path = os.path.join(base_dir, "static", "logo_1_Image39.jpg")
        if not os.path.exists(logo_path):
            logo_path = os.path.join(base_dir, "static", "image1.jpg")
        if os.path.exists(logo_path):
            try:
                pdf.image(logo_path, x=left_m + 2.0, y=hdr_top_y + 2.7, w=21.0, h=21.0)
            except Exception:
                pass

        # 1b. Address Block (Middle — Cinzel Bold University Name + Arial address lines)
        mid_x = left_m + logo_box_w
        pdf.rect(mid_x, hdr_top_y, mid_addr_w, hdr_h)
        pdf.set_xy(mid_x, hdr_top_y + 1.4)
        pdf.set_font(fn, "", 8.0)
        pdf.cell(mid_addr_w, 3.8, "Republic of the Philippines", align="C", new_x="LMARGIN", new_y="NEXT")
        pdf.set_x(mid_x)
        pdf.set_font(pdf.font_cinzel, "B", 9.6)
        pdf.cell(mid_addr_w, 4.4, "University of Southeastern Philippines", align="C", new_x="LMARGIN", new_y="NEXT")
        pdf.set_x(mid_x)
        pdf.set_font(fn, "", 7.4)
        pdf.cell(mid_addr_w, 3.5, _clean_pdf_text("Iñigo St., Bo. Obrero, Davao City 8000", has_ttf), align="C", new_x="LMARGIN", new_y="NEXT")
        pdf.set_x(mid_x)
        pdf.cell(mid_addr_w, 3.5, "Telephone: (082) 227-8192", align="C", new_x="LMARGIN", new_y="NEXT")
        pdf.set_x(mid_x)
        pdf.cell(mid_addr_w, 3.5, "Website: www.usep.edu.ph", align="C", new_x="LMARGIN", new_y="NEXT")
        pdf.set_x(mid_x)
        pdf.cell(mid_addr_w, 3.5, "Email: president@usep.edu.ph", align="C", new_x="LMARGIN", new_y="NEXT")

        # 1c. Document Control Box (Right: FM-USeP-MID-10)
        ctrl_x = mid_x + mid_addr_w
        pdf.rect(ctrl_x, hdr_top_y, ctrl_box_w, hdr_h)
        ctrl_rows = [
            ("Form No.", "FM-USeP-MID-10"),
            ("Issue Status", "01"),
            ("Revision No.", "00"),
            ("Date Effective", "18 August 2026"),
            ("Approved by", "President"),
        ]
        lbl_ctrl_w = 22.5
        val_ctrl_w = ctrl_box_w - lbl_ctrl_w
        cell_ctrl_h = hdr_h / len(ctrl_rows)  # 5.3 mm
        for c_idx, (c_lbl, c_val) in enumerate(ctrl_rows):
            cy = hdr_top_y + c_idx * cell_ctrl_h
            pdf.line(ctrl_x, cy, ctrl_x + ctrl_box_w, cy)
            pdf.set_xy(ctrl_x + 1.0, cy)
            pdf.set_font(fn, "", 7.3)
            pdf.cell(lbl_ctrl_w - 1.0, cell_ctrl_h, _clean_pdf_text(c_lbl, has_ttf), border=0, align="L")
            pdf.line(ctrl_x + lbl_ctrl_w, cy, ctrl_x + lbl_ctrl_w, cy + cell_ctrl_h)
            pdf.set_xy(ctrl_x + lbl_ctrl_w + 1.0, cy)
            pdf.set_font(fn, "B" if c_idx == 0 else "", 7.3)
            pdf.cell(val_ctrl_w - 1.0, cell_ctrl_h, _clean_pdf_text(c_val, has_ttf), border=0, align="L")

        # 2. Document Title (Centered Box)
        title_y = hdr_top_y + hdr_h
        title_h = 6.6
        pdf.rect(left_m, title_y, usable_w, title_h)
        pdf.set_xy(left_m, title_y)
        pdf.set_font(fn, "B", 11.2)
        pdf.cell(usable_w, title_h, "COURSE LEARNING OUTCOME EVALUATION RESULT", align="C", border=0)

        # 3. Basic Details Block (Rows 9-13 retrieved from syllabus creation)
        pdf.set_y(title_y + title_h + 2.0)

        faculty_name = (doc.get("faculty_name") or meta.faculty_name or "").strip()
        if faculty_name.isupper():
            faculty_name = faculty_name.title()

        course_code = (doc.get("course_code") or meta.course_code or "").strip()
        course_title = (doc.get("course_title") or meta.course_title or "").strip()
        if course_code and course_title.upper().startswith(course_code.upper()):
            course_title = re.sub(r"^" + re.escape(course_code) + r"\s*[-–:]?\s*", "", course_title, flags=re.I).strip()

        # Strictly exclude course description in basic details (per test & USeP spec)
        credit_units_raw = doc.get("credit_units") or meta.credit_units or "3 Units"
        units_short = _format_units_short(credit_units_raw)
        course_full_info = f"{course_code} - {course_title} ({units_short})"

        semester_ay = (doc.get("semester_ay") or meta.semester_ay or "1st Semester, A.Y. 2026-2027").strip()
        program_str = (
            doc.get("program_name")
            or meta.program_name
            or doc.get("department")
            or meta.department
            or "Bachelor of Science in Electrical Engineering"
        ).strip()

        meta_rows = [
            ("Name of Faculty:", faculty_name or "Faculty"),
            ("Course Title, Description and Units:", course_full_info),
            ("Semester and Academic Year:", semester_ay),
            ("Program:", program_str),
            ("Academic Unit:", academic_unit_str),
        ]

        lbl_w = 58.0
        val_w = usable_w - lbl_w

        pdf.set_draw_color(0, 0, 0)
        pdf.set_line_width(0.25)
        for k_lbl, v_txt in meta_rows:
            cur_y = pdf.get_y()
            pdf.set_font(fn, "", 8.4)
            wrapped_val_lines = _wrap_pdf_text_lines(pdf, v_txt, val_w - 3.0, has_ttf)
            line_cnt = len(wrapped_val_lines)
            row_h = max(5.2, line_cnt * 3.8 + 1.4)

            pdf.rect(left_m, cur_y, lbl_w, row_h)
            pdf.set_xy(left_m + 1.5, cur_y + max(0.6, (row_h - 3.8) / 2.0))
            pdf.set_font(fn, "B", 8.4)
            pdf.cell(lbl_w - 3.0, 3.8, _clean_pdf_text(k_lbl, has_ttf), border=0, align="L")

            pdf.rect(left_m + lbl_w, cur_y, val_w, row_h)
            pdf.set_font(fn, "", 8.4)
            total_txt_h = line_cnt * 3.8
            val_start_y = cur_y + max(0.6, (row_h - total_txt_h) / 2.0)
            for l_i, l_str in enumerate(wrapped_val_lines):
                pdf.set_xy(left_m + lbl_w + 1.5, val_start_y + l_i * 3.8)
                pdf.cell(val_w - 3.0, 3.8, l_str, border=0, align="L")

            pdf.set_y(cur_y + row_h)

        pdf.ln(2.5)

        n_clos = max(1, len(outcomes))
        comp_col_w = 54.0
        clo_area_w = usable_w - comp_col_w  # 120.0 mm
        clo_col_w = clo_area_w / n_clos
        hdr_h1 = 5.0
        hdr_h2 = 5.0

        def draw_table1_header(include_title: bool = True):
            if include_title:
                pdf.set_font(fn, "B", 9.0)
                pdf.cell(usable_w, 5.0, "COURSE ASSESSMENT PLAN (As declared in the Syllabus)", align="C", new_x="LMARGIN", new_y="NEXT")
            y_h = pdf.get_y()
            pdf.set_draw_color(0, 0, 0)
            pdf.set_line_width(0.25)

            pdf.set_fill_color(255, 217, 102)  # #FFD966
            pdf.rect(left_m, y_h, comp_col_w, hdr_h1 + hdr_h2, style="DF")
            pdf.set_xy(left_m + 1.5, y_h + 2.6)
            pdf.set_font(fn, "B", 8.4)
            pdf.cell(comp_col_w - 3.0, 4.8, "Assessment Component", border=0, align="L")

            pdf.set_fill_color(241, 194, 50)  # #F1C232
            pdf.set_xy(left_m + comp_col_w, y_h)
            pdf.cell(clo_area_w, hdr_h1, "Course Assessment Plan", border=1, align="C", fill=True)

            pdf.set_fill_color(255, 217, 102)  # #FFD966
            pdf.set_xy(left_m + comp_col_w, y_h + hdr_h1)
            for co in outcomes:
                pdf.cell(clo_col_w, hdr_h2, _clean_pdf_text(co.co_id, has_ttf), border=1, align="C", fill=True)
            pdf.set_y(y_h + hdr_h1 + hdr_h2)

        def draw_table2_header(include_title: bool = True):
            if include_title:
                pdf.set_font(fn, "B", 9.0)
                pdf.cell(
                    usable_w,
                    5.0,
                    "COURSE LEARNING OUTCOME EVALUATION RESULT (Based on Class Record)",
                    align="C",
                    new_x="LMARGIN",
                    new_y="NEXT",
                )
            y_h = pdf.get_y()
            pdf.set_draw_color(0, 0, 0)
            pdf.set_line_width(0.25)

            pdf.set_fill_color(147, 196, 125)  # #93C47D
            pdf.rect(left_m, y_h, comp_col_w, hdr_h1 + hdr_h2, style="DF")
            pdf.set_xy(left_m + 1.5, y_h + 2.6)
            pdf.set_font(fn, "B", 8.4)
            pdf.cell(comp_col_w - 3.0, 4.8, "Assessment Component", border=0, align="L")

            pdf.set_fill_color(106, 168, 79)  # #6AA84F
            pdf.set_xy(left_m + comp_col_w, y_h)
            pdf.cell(clo_area_w, hdr_h1, "Course Assessment Plan", border=1, align="C", fill=True)

            pdf.set_fill_color(147, 196, 125)  # #93C47D
            pdf.set_xy(left_m + comp_col_w, y_h + hdr_h1)
            for co in outcomes:
                pdf.cell(clo_col_w, hdr_h2, _clean_pdf_text(co.co_id, has_ttf), border=1, align="C", fill=True)
            pdf.set_y(y_h + hdr_h1 + hdr_h2)

        # 4. TABLE 1: COURSE ASSESSMENT PLAN (As declared in the Syllabus)
        draw_table1_header(include_title=True)

        cap_data = meta.course_assessment_plan if getattr(meta, "course_assessment_plan", None) else []
        if cap_data:
            plan_rows = [
                {
                    "label": r.get("component_name") or r.get("code") or "Summative Assessment",
                    "clo_plans": r.get("clo_plans") or {},
                }
                for r in cap_data
                if not str(r.get("code") or "").upper().startswith("FA")
            ]
        else:
            plan_rows = [
                {
                    "label": sa_r["label"],
                    "clo_plans": {
                        co.co_id: (DEFAULT_ASSESSMENT_PLAN_CELL_TEXT if sa_r["clo_aligned"].get(co.co_id, True) else "N/A")
                        for co in outcomes
                    },
                }
                for sa_r in sa_rows
            ]

        line_h = 3.5
        for pr in plan_rows:
            pdf.set_font(fn, "B", 8.2)
            lbl_lines = _wrap_pdf_text_lines(pdf, pr["label"], comp_col_w - 3.5, has_ttf)
            max_cell_lines = len(lbl_lines)

            pdf.set_font(fn, "", 7.6)
            wrapped_clo_cells = {}
            for co in outcomes:
                cell_txt = pr["clo_plans"].get(co.co_id, "") or "N/A"
                c_lines = _wrap_pdf_text_lines(pdf, cell_txt, clo_col_w - 2.6, has_ttf)
                wrapped_clo_cells[co.co_id] = c_lines
                if len(c_lines) > max_cell_lines:
                    max_cell_lines = len(c_lines)

            body_row_h = max(8.5, max_cell_lines * line_h + 2.6)

            # Prevent mid-row split & repeat Table 1 header cleanly on continuation page
            if pdf.get_y() + body_row_h > y_max:
                pdf.add_page()
                pdf.set_y(14.0)
                draw_table1_header(include_title=False)

            y_r = pdf.get_y()
            pdf.set_fill_color(255, 242, 204)  # #FFF2CC

            pdf.rect(left_m, y_r, comp_col_w, body_row_h, style="DF")
            pdf.set_font(fn, "B", 8.2)
            lbl_total_h = len(lbl_lines) * 3.7
            start_lbl_y = y_r + max(1.0, (body_row_h - lbl_total_h) / 2.0)
            for l_i, l_txt in enumerate(lbl_lines):
                pdf.set_xy(left_m + 1.5, start_lbl_y + l_i * 3.7)
                pdf.cell(comp_col_w - 3.0, 3.7, l_txt, border=0, align="L")

            pdf.set_font(fn, "", 7.6)
            for c_idx, co in enumerate(outcomes):
                cx = left_m + comp_col_w + c_idx * clo_col_w
                pdf.rect(cx, y_r, clo_col_w, body_row_h, style="DF")
                lines = wrapped_clo_cells.get(co.co_id, [])
                if lines:
                    total_txt_h = len(lines) * line_h
                    start_y = y_r + max(1.0, (body_row_h - total_txt_h) / 2.0)
                    for l_i, line_str in enumerate(lines):
                        pdf.set_xy(cx + 1.0, start_y + l_i * line_h)
                        pdf.cell(clo_col_w - 2.0, line_h, line_str, border=0, align="C")

            pdf.set_y(y_r + body_row_h)

        pdf.ln(3.0)

        # 5. TABLE 2: COURSE LEARNING OUTCOME EVALUATION RESULT (Based on Class Record)
        # Ensure Table 2 title + header + at least 1 row fit before starting
        if pdf.get_y() + 26.0 > y_max:
            pdf.add_page()
            pdf.set_y(14.0)

        draw_table2_header(include_title=True)

        eval_row_h = 5.4
        for sa_r in sa_rows:
            pdf.set_font(fn, "B", 8.2)
            lbl_lines = _wrap_pdf_text_lines(pdf, sa_r["label"], comp_col_w - 3.0, has_ttf)
            rh = max(eval_row_h, len(lbl_lines) * 3.8 + 1.6)

            if pdf.get_y() + rh > y_max:
                pdf.add_page()
                pdf.set_y(14.0)
                draw_table2_header(include_title=False)

            y_r = pdf.get_y()
            pdf.set_fill_color(217, 234, 211)  # #D9EAD3
            pdf.rect(left_m, y_r, comp_col_w, rh, style="DF")
            pdf.set_font(fn, "B", 8.2)
            start_lbl_y = y_r + max(0.8, (rh - len(lbl_lines) * 3.8) / 2.0)
            for l_i, l_txt in enumerate(lbl_lines):
                pdf.set_xy(left_m + 1.5, start_lbl_y + l_i * 3.8)
                pdf.cell(comp_col_w - 3.0, 3.8, l_txt, border=0, align="L")

            pdf.set_font(fn, "", 8.4)
            for c_idx, co in enumerate(outcomes):
                cx = left_m + comp_col_w + c_idx * clo_col_w
                is_aligned = sa_r["clo_aligned"].get(co.co_id, False)
                val_display = f"{sa_r['clo_pass_pcts'].get(co.co_id, 0.0):.0f}%" if is_aligned else ""
                pdf.set_xy(cx, y_r)
                pdf.cell(clo_col_w, rh, val_display, border=1, align="C", fill=True)
            pdf.set_y(y_r + rh)

        # Overall (Weighted Average %) Row
        if pdf.get_y() + eval_row_h + 10.0 > y_max:
            pdf.add_page()
            pdf.set_y(14.0)
            draw_table2_header(include_title=False)

        pdf.set_fill_color(217, 234, 211)
        pdf.set_font(fn, "B", 8.3)
        pdf.set_x(left_m)
        pdf.cell(comp_col_w, eval_row_h, " Overall (Weighted Average %)", border=1, align="L", fill=True)
        for co in outcomes:
            ov_pct = overall_weighted.get(co.co_id, 0.0)
            pdf.cell(clo_col_w, eval_row_h, f"{ov_pct:.2f}%", border=1, align="C", fill=True)
        pdf.ln(eval_row_h + 1.8)

        # 6. Explanatory Note below Table 2
        pdf.set_text_color(0, 0, 0)
        pdf.set_font(fn, "", 7.5)
        note_text = (
            "Note: Weighted Average is computed as **Summation of Score x (weight/total applicable weights)**. "
            "An overall rating of below 50% indicates non-attainment of the course outcome and adjustment in "
            "the TLAs and assessment activities may be required. Submit this together with the Class Record."
        )
        pdf.set_x(left_m)
        pdf.multi_cell(usable_w, 3.6, _clean_pdf_text(note_text, has_ttf), align="L", markdown=True)
        pdf.ln(3.0)

        # 7. Signatories & Actions Needed Boxes (Keep whole block intact; ~48 mm height)
        if pdf.get_y() + 48.0 > y_max:
            pdf.add_page()
            pdf.set_y(16.0)

        sig_y = pdf.get_y()
        left_sig_x = left_m
        right_sig_x = left_m + 96.0
        sig_w = 78.0

        # Resolve signatories strictly gating reviewer approval on clo_report_workflow
        sig_info = _resolve_clo_signatories(doc, meta, faculty_name)

        pdf.set_font(fn, "", 8.4)
        pdf.set_xy(left_sig_x, sig_y)
        pdf.cell(sig_w, 4.2, "Prepared by:", border=0, align="L")
        pdf.set_xy(right_sig_x, sig_y)
        pdf.cell(sig_w, 4.2, "Reviewed and Noted by:", border=0, align="L")

        # Optional embedded e-signatures
        fac_sig_data = sig_info["faculty_sig_data"]
        fac_tmp = _save_data_url_image(fac_sig_data)
        if fac_tmp:
            if fac_sig_data.startswith("data:image"):
                temp_sig_files.append(fac_tmp)
            try:
                pdf.image(fac_tmp, x=left_sig_x + 6.0, y=sig_y + 3.5, w=30.0, h=9.0)
            except Exception:
                pass

        if sig_info["is_approved"] and sig_info["reviewer_sig_data"]:
            rev_sig_data = sig_info["reviewer_sig_data"]
            ph_tmp = _save_data_url_image(rev_sig_data)
            if ph_tmp:
                if rev_sig_data.startswith("data:image"):
                    temp_sig_files.append(ph_tmp)
                try:
                    pdf.image(ph_tmp, x=right_sig_x + 6.0, y=sig_y + 3.5, w=30.0, h=9.0)
                except Exception:
                    pass

        # Crisp signature lines
        pdf.set_draw_color(0, 0, 0)
        pdf.set_line_width(0.22)
        pdf.line(left_sig_x, sig_y + 12.2, left_sig_x + 68.0, sig_y + 12.2)
        pdf.line(right_sig_x, sig_y + 12.2, right_sig_x + 68.0, sig_y + 12.2)

        name_y = sig_y + 13.0
        faculty_sig = sig_info["faculty_name"]
        prog_head_sig = sig_info["reviewer_name"]

        pdf.set_font(fn, "B", 8.8)
        pdf.set_xy(left_sig_x, name_y)
        pdf.cell(sig_w, 4.2, _clean_pdf_text(faculty_sig, has_ttf), border=0, align="L")
        pdf.set_xy(right_sig_x, name_y)
        pdf.cell(sig_w, 4.2, _clean_pdf_text(prog_head_sig, has_ttf), border=0, align="L")

        pdf.set_font(fn, "", 8.0)
        pdf.set_xy(left_sig_x, name_y + 4.0)
        pdf.cell(sig_w, 3.8, sig_info["faculty_role"], border=0, align="L")
        pdf.set_xy(right_sig_x, name_y + 4.0)
        pdf.cell(sig_w, 3.8, sig_info["reviewer_role"], border=0, align="L")

        date_y = name_y + 8.0
        pdf.set_xy(left_sig_x, date_y)
        pdf.cell(sig_w, 3.8, _clean_pdf_text(sig_info["faculty_date_str"], has_ttf), border=0, align="L")
        pdf.set_xy(right_sig_x, date_y)
        pdf.cell(sig_w, 3.8, _clean_pdf_text(sig_info["reviewer_date_str"], has_ttf), border=0, align="L")

        # Actions Needed / Action Taken bordered rectangular boxes
        import clo_narrative_engine

        failed_actions = clo_narrative_engine.resolve_failed_clo_actions_for_export(doc or blueprint.to_dict())
        reviewer_remarks = str(sig_info.get("reviewer_remarks") or "").strip() if sig_info.get("is_approved") else ""

        left_box_w = 87.0
        right_box_w = usable_w - left_box_w  # 87.0 mm

        left_header = "Actions Needed / Action Taken:" if failed_actions else "Actions Needed:"
        left_body = _clean_pdf_text(
            "\n".join(f"• {cid}: {txt}" for cid, txt in failed_actions),
            has_ttf,
        ) if failed_actions else ""

        right_header = "Actions Needed:"
        right_body = _clean_pdf_text(reviewer_remarks, has_ttf) if reviewer_remarks else ""

        line_h = 3.5
        pdf.set_font(fn, "", 7.5)
        left_lines = (
            pdf.multi_cell(left_box_w - 3.0, line_h, left_body, dry_run=True, output="LINES")
            if left_body else []
        )
        right_lines = (
            pdf.multi_cell(right_box_w - 3.0, line_h, right_body, dry_run=True, output="LINES")
            if right_body else []
        )
        body_lines = max(len(left_lines), len(right_lines))
        box_h = max(18.0, 5.6 + body_lines * line_h + 2.0)

        box_y = date_y + 5.2
        pdf.set_y(box_y)
        if pdf.get_y() + box_h > y_max:
            pdf.add_page()
            pdf.set_y(16.0)
            box_y = 16.0

        pdf.set_draw_color(0, 0, 0)
        pdf.set_line_width(0.25)
        pdf.rect(left_m, box_y, left_box_w, box_h)
        pdf.rect(left_m + left_box_w, box_y, right_box_w, box_h)

        pdf.set_font(fn, "B", 8.0)
        pdf.set_xy(left_m + 1.5, box_y + 1.2)
        pdf.cell(left_box_w - 3.0, 3.6, left_header, border=0, align="L")
        pdf.set_xy(left_m + left_box_w + 1.5, box_y + 1.2)
        pdf.cell(right_box_w - 3.0, 3.6, right_header, border=0, align="L")

        pdf.set_font(fn, "", 7.5)
        if left_body:
            pdf.set_xy(left_m + 1.5, box_y + 5.2)
            pdf.multi_cell(left_box_w - 3.0, line_h, left_body, border=0, align="L")
        if right_body:
            pdf.set_xy(right_m := left_m + left_box_w + 1.5, box_y + 5.2)
            pdf.multi_cell(right_box_w - 3.0, line_h, right_body, border=0, align="L")

        # 8. Structured 7-Field Action Plans (White-paper annex when action_plans_by_clo is present)
        doc_bp = (doc.get("blueprint") if isinstance(doc, dict) and isinstance(doc.get("blueprint"), dict) else None)
        bp_dict = doc_bp if doc_bp is not None else blueprint.to_dict()
        clo_rep_data = bp_dict.get("clo_report") if isinstance(bp_dict.get("clo_report"), dict) else {}
        raw_action_plans = clo_rep_data.get("action_plans_by_clo") if isinstance(clo_rep_data.get("action_plans_by_clo"), dict) else {}
        saved_action_taken = clo_rep_data.get("action_taken_by_clo") if isinstance(clo_rep_data.get("action_taken_by_clo"), dict) else {}
        saved_actions_needed = clo_rep_data.get("actions_needed_by_clo") if isinstance(clo_rep_data.get("actions_needed_by_clo"), dict) else {}

        ap_fields = getattr(
            clo_narrative_engine,
            "ACTION_PLAN_FIELDS",
            (
                "observed_result_evidence",
                "concrete_actions",
                "target_metric",
                "responsible_person",
                "timeline",
                "required_resources",
                "verification_method",
            ),
        )
        ap_labels = getattr(
            clo_narrative_engine,
            "ACTION_PLAN_FIELD_LABELS",
            {
                "observed_result_evidence": "Observed Result & Evidence",
                "concrete_actions": "Concrete Actions",
                "target_metric": "Target Metric",
                "responsible_person": "Responsible Person",
                "timeline": "Timeline",
                "required_resources": "Required Resources",
                "verification_method": "Verification Method",
            },
        )

        # Build ordered list of CLO cards to render if action_plans_by_clo has any populated entry
        has_structured_plans = any(
            isinstance(v, dict) and any(str(v.get(fk) or "").strip() for fk in ap_fields)
            for v in raw_action_plans.values()
        )
        if has_structured_plans:
            clo_metrics_list, _, _ = clo_narrative_engine.compute_clo_metrics(doc or bp_dict)
            metrics_map = {str(m.get("co_id") or "").strip().upper(): m for m in clo_metrics_list}
            plan_entries: List[Tuple[str, Dict[str, str], Dict[str, Any]]] = []
            seen_plan_ids = set()

            ordered_ids = [co.co_id for co in outcomes if str(co.co_id or "").strip()]
            for rk in raw_action_plans.keys():
                rk_s = str(rk or "").strip()
                if rk_s and rk_s.upper() not in {x.upper() for x in ordered_ids}:
                    ordered_ids.append(rk_s)

            for co_id in ordered_ids:
                co_up = co_id.upper()
                if co_up in seen_plan_ids:
                    continue
                seen_plan_ids.add(co_up)
                raw_p = None
                for pk, pv in raw_action_plans.items():
                    if str(pk or "").strip().upper() == co_up and isinstance(pv, dict):
                        raw_p = pv
                        break
                legacy_action = (
                    clo_narrative_engine._lookup_clo_text(saved_action_taken, co_id)
                    or clo_narrative_engine._lookup_clo_text(saved_actions_needed, co_id)
                )
                if raw_p is None and not legacy_action:
                    continue
                resolved_p: Dict[str, str] = {}
                for fk in ap_fields:
                    val = str((raw_p or {}).get(fk) or "").strip()
                    if not val and fk == "concrete_actions" and legacy_action:
                        val = legacy_action
                    resolved_p[fk] = val or "N/A"
                if any(v != "N/A" for v in resolved_p.values()):
                    plan_entries.append((co_id, resolved_p, metrics_map.get(co_up, {})))

            if plan_entries:
                pdf.add_page()
                pdf.set_y(14.0)
                pdf.set_text_color(0, 0, 0)
                pdf.set_font(fn, "B", 10.5)
                pdf.cell(usable_w, 5.5, "STRUCTURED ACTION PLAN (7-FIELD CQI MATRIX)", align="C", new_x="LMARGIN", new_y="NEXT")
                pdf.set_font(fn, "", 7.6)
                pdf.set_text_color(60, 60, 60)
                pdf.cell(
                    usable_w,
                    4.0,
                    _clean_pdf_text(f"{course_full_info} | {semester_ay}", has_ttf),
                    align="C",
                    new_x="LMARGIN",
                    new_y="NEXT",
                )
                pdf.set_text_color(0, 0, 0)
                pdf.ln(2.5)

                ap_lbl_w = 46.0
                ap_val_w = usable_w - ap_lbl_w
                ap_line_h = 3.45

                for co_id, plan_dict, m_info in plan_entries:
                    has_sc = bool(m_info.get("has_scores"))
                    is_att = bool(m_info.get("attained"))
                    pass_p = float(m_info.get("pass_pct") or 0.0)
                    tgt_p = float(m_info.get("target_class_pass_pct") or 50.0)
                    gap_p = float(m_info.get("gap_pct") or 0.0)
                    if has_sc:
                        st_text = f"ATTAINED ({pass_p:.1f}% vs {tgt_p:.1f}% target)" if is_att else f"NOT ATTAINED ({pass_p:.1f}% vs {tgt_p:.1f}% target | Gap: {gap_p:.1f}%)"
                    else:
                        st_text = "PENDING SCORES"
                    hdr_tags: List[str] = []
                    if m_info.get("pgo_code"):
                        hdr_tags.append(f"PGO: {m_info['pgo_code']}")
                    if m_info.get("cdio_tags"):
                        hdr_tags.append(f"CDIO: {', '.join(m_info['cdio_tags'][:4])}")
                    if m_info.get("iga_tags"):
                        hdr_tags.append(f"IGA: {', '.join(m_info['iga_tags'][:4])}")
                    tag_suffix = f"  |  {' | '.join(hdr_tags)}" if hdr_tags else ""
                    card_header_text = f"{co_id} — {st_text}{tag_suffix}"

                    def _draw_plan_card_header(title_str: str, att_ok: bool, scored_ok: bool) -> None:
                        hy = pdf.get_y()
                        if scored_ok and not att_ok:
                            pdf.set_fill_color(254, 226, 226)
                        elif scored_ok and att_ok:
                            pdf.set_fill_color(217, 234, 211)
                        else:
                            pdf.set_fill_color(241, 245, 249)
                        pdf.set_draw_color(0, 0, 0)
                        pdf.set_line_width(0.25)
                        pdf.set_font(fn, "B", 8.0)
                        h_lines = _wrap_pdf_text_lines(pdf, title_str, usable_w - 4.0, has_ttf)
                        hh = max(6.2, len(h_lines) * 3.7 + 2.0)
                        pdf.rect(left_m, hy, usable_w, hh, style="DF")
                        for hi, ht in enumerate(h_lines):
                            pdf.set_xy(left_m + 2.0, hy + 1.1 + hi * 3.7)
                            pdf.cell(usable_w - 4.0, 3.7, ht, border=0, align="L")
                        pdf.set_y(hy + hh)

                    # Ensure header + first row fit before starting a new card
                    if pdf.get_y() + 24.0 > y_max:
                        pdf.add_page()
                        pdf.set_y(14.0)

                    _draw_plan_card_header(card_header_text, is_att, has_sc)

                    for fk in ap_fields:
                        lbl_txt = ap_labels.get(fk, fk.replace("_", " ").title())
                        val_txt = str(plan_dict.get(fk) or "N/A").strip() or "N/A"
                        pdf.set_font(fn, "B", 7.4)
                        lbl_lines = _wrap_pdf_text_lines(pdf, lbl_txt, ap_lbl_w - 3.0, has_ttf)
                        pdf.set_font(fn, "", 7.3)
                        val_lines = _wrap_pdf_text_lines(pdf, val_txt, ap_val_w - 3.4, has_ttf)
                        rh = max(6.0, max(len(lbl_lines), len(val_lines)) * ap_line_h + 2.2)

                        if pdf.get_y() + rh > y_max:
                            pdf.add_page()
                            pdf.set_y(14.0)
                            _draw_plan_card_header(f"{card_header_text} (cont.)", is_att, has_sc)

                        ry = pdf.get_y()
                        pdf.set_draw_color(0, 0, 0)
                        pdf.set_line_width(0.2)
                        pdf.set_fill_color(248, 250, 252)
                        pdf.rect(left_m, ry, ap_lbl_w, rh, style="DF")
                        pdf.set_fill_color(255, 255, 255)
                        pdf.rect(left_m + ap_lbl_w, ry, ap_val_w, rh, style="DF")

                        pdf.set_font(fn, "B", 7.4)
                        pdf.set_text_color(15, 23, 42)
                        for li, lt in enumerate(lbl_lines):
                            pdf.set_xy(left_m + 1.5, ry + 1.2 + li * ap_line_h)
                            pdf.cell(ap_lbl_w - 3.0, ap_line_h, lt, border=0, align="L")

                        pdf.set_font(fn, "", 7.3)
                        pdf.set_text_color(0, 0, 0)
                        for vi, vt in enumerate(val_lines):
                            pdf.set_xy(left_m + ap_lbl_w + 1.7, ry + 1.2 + vi * ap_line_h)
                            pdf.cell(ap_val_w - 3.4, ap_line_h, vt, border=0, align="L")

                        pdf.set_y(ry + rh)

                    pdf.ln(3.5)

        return bytes(pdf.output())
    finally:
        for tf in temp_sig_files:
            try:
                if os.path.exists(tf):
                    os.remove(tf)
            except Exception:
                pass
