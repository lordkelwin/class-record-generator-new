import io
import math
import os
import re
from typing import Any, Dict, List, Optional, Tuple
from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, TwoCellAnchor
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from PIL import Image as PILImage
from openpyxl.utils import get_column_letter
from openpyxl.formatting.rule import CellIsRule
from openpyxl.chart import BarChart, Reference

import time_utils
from models import (
    SyllabusBlueprint,
    AssessmentCategory,
    AssessmentItem,
    CourseOutcome,
    get_default_cqi_indicators,
    normalize_student_special_status,
)


def _embed_xl_image(ws, img_path: str, anchor, width: int, height: int) -> None:
    """Safely embeds an image resized via Pillow to exact (width, height) px into a worksheet as PNG."""
    if not img_path or not os.path.exists(img_path):
        return
    try:
        resample = getattr(getattr(PILImage, "Resampling", PILImage), "LANCZOS", PILImage.BICUBIC)
        with PILImage.open(img_path) as pil_im:
            if pil_im.mode not in ("RGBA", "RGB"):
                pil_im = pil_im.convert("RGBA")
            resized = pil_im.resize((int(width), int(height)), resample)
            buf = io.BytesIO()
            resized.save(buf, format="PNG")
        buf.seek(0)
        img = XLImage(buf)
        img.width = int(width)
        img.height = int(height)
        ws.add_image(img, anchor)
    except Exception:
        pass


def openpyxl_col_idx(col_letter: str) -> int:
    result = 0
    for ch in col_letter:
        result = result * 26 + (ord(ch.upper()) - ord("A") + 1)
    return result


def _parse_clo_list(co_id_str: str) -> List[str]:
    """
    Extracts a list of CLO identifiers from a single or multi-CLO string
    (e.g. 'CLO1, CLO2' -> ['CLO1', 'CLO2'], 'CLO1' -> ['CLO1']).
    """
    raw = str(co_id_str or "").strip()
    if not raw:
        return ["CLO1"]
    parts = [p.strip().upper() for p in re.split(r"[,;/]+", raw) if p.strip()]
    seen: List[str] = []
    for p in parts:
        # Handle if someone wrote "CLO1:15"
        clo_code = p.split(":")[0].strip()
        if clo_code and clo_code not in seen:
            seen.append(clo_code)
    return seen or ["CLO1"]


def _item_has_clo(co_id_str: str, target_co_id: str) -> bool:
    """Returns True if target_co_id is among the CLOs aligned to an assessment item."""
    target = str(target_co_id or "").strip().upper()
    return target in _parse_clo_list(co_id_str)


def _get_item_clo_points(it: AssessmentItem) -> List[Tuple[str, float]]:
    """
    Returns an ordered list of (clo_id, max_points_for_clo) for an AssessmentItem.
    Each aligned CLO gets its explicit point allocation from it.clo_points
    (or an even split of it.max_score if not explicitly specified).
    """
    clos = _parse_clo_list(it.co_id)
    n = max(1, len(clos))
    default_each = round(float(it.max_score or 30.0) / n, 2)
    raw_map = it.clo_points if isinstance(getattr(it, "clo_points", None), dict) else {}
    norm_map: Dict[str, float] = {}
    for k, v in raw_map.items():
        try:
            val = float(v)
            if val > 0:
                norm_map[str(k).strip().upper()] = val
        except (ValueError, TypeError):
            pass

    result: List[Tuple[str, float]] = []
    for c in clos:
        pts = norm_map.get(c.upper(), default_each)
        result.append((c.upper(), pts))
    return result


def _format_clo_points(it: AssessmentItem) -> str:
    """
    Formats 'CLOs and corresponding points' for the Setup sheet using explicit per-CLO points:
    - Single CLO ('CLO1', 30 pts) -> 'CLO1:30'
    - Multi-CLO ('CLO1, CLO2', 50/50) -> 'CLO1:50, CLO2:50'
    - Multi-CLO ('CLO1, CLO2', 20/10) -> 'CLO1:20, CLO2:10'
    """
    pairs = _get_item_clo_points(it)
    formatted = []
    for c, pts in pairs:
        pts_str = f"{pts:.0f}" if abs(pts - round(pts)) < 1e-6 else f"{pts:.1f}"
        formatted.append(f"{c}:{pts_str}")
    return ", ".join(formatted)


def _coerce_score_number(val: Any):
    """Coerces numeric values or numeric strings to int (if exact integer) or float; returns None otherwise."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
    else:
        s = str(val).strip()
        if not s:
            return None
        try:
            f = float(s)
        except (ValueError, TypeError):
            return None
    if math.isnan(f) or math.isinf(f):
        return None
    return int(round(f)) if abs(f - round(f)) < 1e-6 else f


def _get_student_clo_score(st_obj, it: AssessmentItem, clo_id: str, clo_pts: float, total_pts: float):
    """
    Retrieves a student's numeric score for a specific (AssessmentItem, CLO) pair.
    Checks both `clo_scores` and `scores` for:
      1. Explicit per-CLO key: f"{it.item_id}__{clo_id}" (e.g. "Q1__CLO1", "MTE__CLO1")
      2. Legacy split key: f"{it.item_id}_{clo_num}" (e.g. "MTE_1", "FTE_2")
      3. Item-level key: it.item_id (scaled proportionally by clo_pts / total_pts)
    Returns int or float when numeric, or "" when absent/blank/non-numeric.
    """
    if not st_obj:
        return ""
    if isinstance(st_obj, dict):
        clo_scores = st_obj.get("clo_scores") or {}
        scores = st_obj.get("scores") or {}
    else:
        clo_scores = getattr(st_obj, "clo_scores", None) or {}
        scores = getattr(st_obj, "scores", None) or {}
    if not isinstance(clo_scores, dict):
        clo_scores = {}
    if not isinstance(scores, dict):
        scores = {}

    clo_key = f"{it.item_id}__{clo_id.upper()}"
    for src_map in (clo_scores, scores):
        if clo_key in src_map:
            num = _coerce_score_number(src_map[clo_key])
            if num is not None:
                return num

    m_num = re.search(r"(\d+)$", clo_id)
    if m_num:
        alt_key = f"{it.item_id}_{m_num.group(1)}"
        for src_map in (clo_scores, scores):
            if alt_key in src_map:
                num = _coerce_score_number(src_map[alt_key])
                if num is not None:
                    return num

    for src_map in (scores, clo_scores):
        if it.item_id in src_map:
            raw_total = _coerce_score_number(src_map[it.item_id])
            if raw_total is not None:
                ratio = (clo_pts / total_pts) if total_pts > 0 else 1.0
                scaled = round(float(raw_total) * ratio, 2)
                return int(round(scaled)) if abs(scaled - round(scaled)) < 1e-6 else scaled
    return ""


def _map_category_grade_header(cat_name: str, assessment_code: str = "", assessment_type: str = "") -> str:
    """Maps category names to concise sample-conforming Category Grade headers."""
    low = (cat_name or "").strip().lower()
    code_up = (assessment_code or "").strip().upper()
    if "group activity" in low or code_up == "FA1":
        return "GROUP ACTIVITY GRADE"
    if "quiz" in low:
        return "QUIZ GRADE"
    if "exam" in low:
        return "EXAM GRADE"
    if "laboratory" in low or low == "lab":
        return "LABORATORY GRADE"
    base = (cat_name or assessment_code or "CATEGORY").strip().upper()
    return base if base.endswith(" GRADE") else f"{base} GRADE"


def _map_sa_clo_header(cat_name: str, sa_code: str = "") -> str:
    """Maps summative assessment category names to concise SA CLO Grade headers."""
    low = (cat_name or "").strip().lower()
    if "quiz" in low:
        return "QUIZ CLO GRADE"
    if "exam" in low:
        return "EXAM CLO GRADE"
    if "laboratory" in low or low == "lab":
        return "LABORATORY CLO GRADE"
    if "project" in low:
        return "PROJECT CLO GRADE"
    clean_name = re.sub(r"^summative\s+assessment\s*\d*\s*", "", low, flags=re.I).strip(" ()-")
    if clean_name:
        return f"{clean_name.upper()} CLO GRADE"
    suffix = sa_code[-1] if sa_code else ""
    return f"SUMMATIVE ASSESSMENT {suffix} CLO GRADE".strip()


def _resolve_cr_signatory_dates(cr_wf: Optional[Dict[str, Any]]) -> Tuple[str, str, str]:
    """
    Resolve (faculty_date, program_head_date, dean_date) formatted in PST (mm-dd-yy)
    strictly from confirmed class_record_workflow signatures. Returns '' for any
    unapproved or draft stage.
    """
    if not isinstance(cr_wf, dict) or not cr_wf:
        return "", "", ""

    status = str(cr_wf.get("status") or "").strip().lower()
    sigs = cr_wf.get("signatures") if isinstance(cr_wf.get("signatures"), list) else []
    in_active_chain = status in {
        "for_program_head",
        "for_associate_dean",
        "for_qa_countersign",
        "for_dean_approval",
        "finalized",
    }
    if not in_active_chain:
        return "", "", ""

    def _find_sig_ts(keys: set) -> str:
        for s in sigs:
            if not isinstance(s, dict):
                continue
            rk = str(s.get("role_key") or "").strip().lower()
            sk = str(s.get("step") or "").strip().lower()
            dec = str(s.get("decision") or "").strip().lower()
            if (rk in keys or sk in keys) and dec in ("", "submit", "approve", "approved", "endorse"):
                ts = str(s.get("signed_at") or "").strip()
                if ts:
                    return ts
        return ""

    fac_ts = _find_sig_ts({"faculty", "faculty_submission"}) or str(cr_wf.get("submitted_at") or "").strip()
    fac_date = time_utils.format_pst(fac_ts, "%m-%d-%y") if fac_ts else ""

    ph_date = ""
    if status in {"for_qa_countersign", "for_dean_approval", "finalized"}:
        ph_ts = _find_sig_ts({"program_head", "associate_dean"})
        ph_date = time_utils.format_pst(ph_ts, "%m-%d-%y") if ph_ts else ""

    dean_date = ""
    if status == "finalized" or cr_wf.get("is_finalized") is True:
        dean_ts = _find_sig_ts({"dean"}) or str(cr_wf.get("finalized_at") or "").strip()
        dean_date = time_utils.format_pst(dean_ts, "%m-%d-%y") if dean_ts else ""

    return fac_date, ph_date, dean_date


def generate_class_record_workbook(
    blueprint,
    doc: Optional[Dict[str, Any]] = None,
    cr_workflow: Optional[Dict[str, Any]] = None,
) -> bytes:
    """
    Generates a USeP College of Engineering OBE Class Record Excel (.xlsx) workbook
    modeled directly after 'samples/class record.xlsx' and 'EE 211.pdf':
      1. 'Setup' sheet: Course Metadata, Midterm/Finals FA & SA Assessment Setup, and CLO-PGO-PI Mapping.
      2. '{Course}_{Section}' sheet: Consolidated Class Record with Midterm & Finals Base-50 grades,
         Per-Summative-Assessment CLO Grades, CLO Final Grades, side-by-side Course Learning Outcome
         Assessment Report, CO Assessment Tool (linked to PGO & Performance Indicator), and
         Continuous Quality Improvement (CQI) Evaluation & Action Plan.
      3. 'CLO & CQI Report' sheet: Dedicated print-ready CLO Assessment Report, CO Assessment Tool + Chart,
         Class Grade Outcome Summary, and CQI Plan.
    """
    bp_cr_wf = (
        blueprint.get("_class_record_workflow")
        if isinstance(blueprint, dict)
        else getattr(blueprint, "_class_record_workflow", None)
    )
    if isinstance(blueprint, dict):
        blueprint = SyllabusBlueprint.from_dict(blueprint)

    doc_dict = doc if isinstance(doc, dict) else {}
    doc_bp = doc_dict.get("blueprint") if isinstance(doc_dict.get("blueprint"), dict) else {}
    doc_meta = doc_bp.get("metadata") if isinstance(doc_bp.get("metadata"), dict) else {}
    active_cr_wf = (
        cr_workflow
        if isinstance(cr_workflow, dict)
        else (
            doc_dict.get("class_record_workflow")
            if isinstance(doc_dict.get("class_record_workflow"), dict)
            else (bp_cr_wf if isinstance(bp_cr_wf, dict) else {})
        )
    )

    wb = Workbook()

    # Common Fonts & Fills
    maroon_fill = PatternFill("solid", fgColor="7F1D1D")  # USeP Maroon accent
    navy_fill = PatternFill("solid", fgColor="1E3A8A")
    slate_fill = PatternFill("solid", fgColor="334155")
    midterm_fill = PatternFill("solid", fgColor="0F766E")
    finals_fill = PatternFill("solid", fgColor="4338CA")
    clo_hdr_fill = PatternFill("solid", fgColor="1E293B")
    gold_fill = PatternFill("solid", fgColor="FEF3C7")
    soft_blue_fill = PatternFill("solid", fgColor="EFF6FF")
    soft_gray_fill = PatternFill("solid", fgColor="F1F5F9")
    grade_col_fill = PatternFill("solid", fgColor="E0F2FE")
    pass_fill = PatternFill("solid", fgColor="DCFCE7")
    fail_fill = PatternFill("solid", fgColor="FEE2E2")

    f_white_bold = Font(name="Calibri", size=10.5, bold=True, color="FFFFFF")
    f_white_sm = Font(name="Calibri", size=9, bold=True, color="FFFFFF")
    f_title = Font(name="Calibri", size=12, bold=True, color="0F172A")
    f_sub = Font(name="Calibri", size=10, bold=True, color="1E293B")
    f_bold = Font(name="Calibri", size=9.5, bold=True, color="0F172A")
    f_sm_bold = Font(name="Calibri", size=8.5, bold=True, color="1E293B")
    f_reg = Font(name="Calibri", size=9.5, color="0F172A")
    f_sm = Font(name="Calibri", size=8.5, color="334155")
    f_formula = Font(name="Calibri", size=9.5, bold=True, color="1E3A8A")
    f_pass = Font(name="Calibri", size=9.5, bold=True, color="166534")
    f_fail = Font(name="Calibri", size=9.5, bold=True, color="991B1B")

    thin = Side(border_style="thin", color="CBD5E1")
    med = Side(border_style="medium", color="475569")
    b_grid = Border(left=thin, right=thin, top=thin, bottom=thin)
    b_hdr = Border(left=thin, right=thin, top=thin, bottom=med)

    al_center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    al_center_nowrap = Alignment(horizontal="center", vertical="center", wrap_text=False)
    al_left = Alignment(horizontal="left", vertical="center", wrap_text=True)
    al_right = Alignment(horizontal="right", vertical="center", wrap_text=True)
    al_right_nowrap = Alignment(horizontal="right", vertical="center", wrap_text=False)

    meta = blueprint.metadata
    outcomes = blueprint.course_outcomes
    students = blueprint.students
    has_real_students = len(students) > 0
    num_students = len(students) if has_real_students else 10
    degree_cutoff = float(outcomes[0].target_score_pct if outcomes else 75.0)
    if degree_cutoff <= 1.0:
        degree_cutoff *= 100.0

    def _resolve_meta(attr: str, *doc_keys: str, default: str = "") -> str:
        val = getattr(meta, attr, None)
        if val is not None and str(val).strip() != "":
            return str(val).strip()
        if isinstance(doc_meta, dict):
            dval = doc_meta.get(attr)
            if dval is not None and str(dval).strip() != "":
                return str(dval).strip()
        for dk in doc_keys:
            dval = doc_dict.get(dk)
            if dval is not None and str(dval).strip() != "":
                return str(dval).strip()
        return default

    university_val = _resolve_meta("university", "university", default="University of Southeastern Philippines")
    college_val = _resolve_meta("college", "college", default="COLLEGE OF ENGINEERING")
    campus_val = _resolve_meta("campus", "campus", default="Obrero Campus")
    address_val = _resolve_meta("address", "address")
    program_name_val = _resolve_meta("program_name", "program_name")
    program_code_val = _resolve_meta("program_code", "program_code")
    academic_unit_val = _resolve_meta("academic_unit", "academic_unit", default="Engineering")
    course_code_val = _resolve_meta("course_code", "course_code")
    course_title_val = _resolve_meta("course_title", "course_title")
    schedule_val = _resolve_meta("schedule", "schedule")
    room_val = _resolve_meta("room", "room")
    section_val = _resolve_meta("section", "section")
    credit_units_val = _resolve_meta("credit_units", "credit_units", "units")
    semester_ay_val = _resolve_meta("semester_ay", "semester_ay")
    if not semester_ay_val:
        sem_p = str(doc_dict.get("semester") or "").strip()
        ay_p = str(doc_dict.get("academic_year") or "").strip()
        semester_ay_val = ", ".join(x for x in (sem_p, ay_p) if x)
    faculty_name_val = _resolve_meta("faculty_name", "faculty_name")
    faculty_rank_val = _resolve_meta("faculty_rank", "faculty_rank", "academic_rank", "rank")
    program_head_val = _resolve_meta("program_head", "program_head")
    dean_name_val = _resolve_meta("dean_name", "dean_name")
    lec_lab_val = _resolve_meta("lec_lab", "lec_lab", default="Lecture")

    # =========================================================================
    # SHEET 1: SETUP (Exact USeP Setup Sheet Structure)
    # =========================================================================
    ws_setup = wb.active
    ws_setup.title = "Setup"
    ws_setup.views.sheetView[0].showGridLines = True

    setup_meta_rows = [
        ("Subject Code", course_code_val),
        ("Subject Title", course_title_val.upper()),
        ("Campus", campus_val),
        ("College", college_val),
        ("Degree Program", program_name_val),
        ("Program Code", program_code_val),
        ("Academic Unit", academic_unit_val),
        ("Schedule", schedule_val),
        ("Room", room_val),
        ("Section", section_val),
        ("Units", credit_units_val),
        ("Sem/Year", semester_ay_val.upper()),
        ("No. of Students", len(students)),
        ("Faculty Name", faculty_name_val),
        ("Instructor Rank", faculty_rank_val or "Faculty"),
        ("Program Head", program_head_val),
        ("College Dean", dean_name_val),
        ("Lecture/Laboratory", lec_lab_val),
    ]
    for r_i, (k_lbl, v_val) in enumerate(setup_meta_rows, start=1):
        ca = ws_setup.cell(row=r_i, column=1, value=k_lbl)
        cb = ws_setup.cell(row=r_i, column=2, value=v_val)
        ca.font = f_bold
        ca.fill = soft_gray_fill
        ca.border = b_grid
        cb.font = f_reg
        cb.border = b_grid

    setup_hdr_row = len(setup_meta_rows) + 2
    setup_headers = [
        "Term",
        "Assessment",
        "Lecture/Laboratory",
        "Type of Assessment",
        "Assessment Code",
        "Label",
        "Date",
        "Total Points",
        "CLOs and corresponding points",
        "Weight (%)",
    ] + [f"{co.co_id} Max Points" for co in outcomes]

    for c_i, h_lbl in enumerate(setup_headers, start=1):
        c = ws_setup.cell(row=setup_hdr_row, column=c_i, value=h_lbl)
        c.fill = maroon_fill if c_i <= 10 else navy_fill
        c.font = f_white_sm
        c.alignment = al_center
        c.border = b_hdr

    curr_setup_row = setup_hdr_row + 1
    first_clo_col_let = get_column_letter(11)
    last_clo_col_let = get_column_letter(10 + max(1, len(outcomes)))
    for cat in blueprint.categories:
        for it in cat.items:
            wt_for_setup = 0.0 if cat.assessment_type.upper() == "FA" else float(it.weight_pct)
            clo_pairs = dict(_get_item_clo_points(it))
            total_pts_formula = (
                f"=SUM({first_clo_col_let}{curr_setup_row}:{last_clo_col_let}{curr_setup_row})"
                if outcomes
                else float(it.max_score)
            )
            row_vals = [
                cat.term,
                cat.name,
                cat.lec_lab or lec_lab_val,
                cat.assessment_type,
                cat.assessment_code,
                it.item_id,
                getattr(it, "date", "") or "",
                total_pts_formula,
                _format_clo_points(it),
                wt_for_setup,
            ] + [
                float(clo_pairs[co.co_id.upper()]) if co.co_id.upper() in clo_pairs else None
                for co in outcomes
            ]

            for c_i, val in enumerate(row_vals, start=1):
                c = ws_setup.cell(row=curr_setup_row, column=c_i, value=val)
                if c_i == 8:
                    c.font = f_formula
                    c.fill = soft_blue_fill
                elif c_i > 10 and val is not None and val > 0:
                    c.font = f_bold
                    c.fill = gold_fill
                else:
                    c.font = f_reg
                c.alignment = al_center if c_i != 2 else al_left
                c.border = b_grid
            curr_setup_row += 1

    clo_tbl_start = curr_setup_row + 2
    clo_setup_headers = [
        "CLO#",
        "Course Outcome",
        "PGO",
        "Graduate Outcomes",
        "Performance Indicator (PI)",
        "IGA",
        "I-E-D",
        "Degree (from CO)",
        "Target (Number of Students Achieving CO, %)",
    ]
    for c_i, h_lbl in enumerate(clo_setup_headers, start=1):
        c = ws_setup.cell(row=clo_tbl_start, column=c_i, value=h_lbl)
        c.fill = navy_fill
        c.font = f_white_sm
        c.alignment = al_center
        c.border = b_hdr

    for idx_co, co in enumerate(outcomes, start=1):
        r_co = clo_tbl_start + idx_co
        deg_dec = co.target_score_pct / 100.0 if co.target_score_pct > 1.0 else co.target_score_pct
        tgt_dec = co.target_class_pass_pct / 100.0 if co.target_class_pass_pct > 1.0 else co.target_class_pass_pct
        vals = [
            co.co_id,
            co.description,
            getattr(co, "program_outcomes", "") or "",
            co.graduate_outcome_desc,
            co.performance_indicator,
            getattr(co, "iga_aligned", "") or "",
            getattr(co, "ied_level", "") or getattr(co, "ied", "") or "",
            deg_dec,
            tgt_dec,
        ]
        for c_i, val in enumerate(vals, start=1):
            c = ws_setup.cell(row=r_co, column=c_i, value=val)
            c.font = f_bold if c_i == 1 else f_reg
            c.alignment = al_center if c_i in (1, 3, 6, 7, 8, 9) else al_left
            c.border = b_grid
            if c_i in (8, 9):
                c.number_format = "0%"
        ws_setup.row_dimensions[r_co].height = 32

    for c_let, w in [
        ("A", 20), ("B", 42), ("C", 22), ("D", 36), ("E", 36),
        ("F", 24), ("G", 14), ("H", 14), ("I", 26), ("J", 14),
    ]:
        ws_setup.column_dimensions[c_let].width = w
    for idx_co in range(len(outcomes)):
        ws_setup.column_dimensions[get_column_letter(11 + idx_co)].width = 16

    # =========================================================================
    # SHEET 2: CONSOLIDATED CLASS RECORD, CLO GRADE, ASSESSMENT REPORT & CQI
    # =========================================================================
    safe_sheet_title = re.sub(r"[\[\]\*\?\/\\:]", "_", f"{course_code_val or 'Course'}_{section_val or 'Section'}")[:31]
    ws = wb.create_sheet(title=safe_sheet_title)
    ws.views.sheetView[0].showGridLines = False
    ws.page_setup.orientation = ws.ORIENTATION_PORTRAIT
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.page_margins.left = 0.7
    ws.page_margins.right = 0.7
    ws.page_margins.top = 0.75
    ws.page_margins.bottom = 0.75
    ws.page_margins.header = 0.3
    ws.page_margins.footer = 0.3

    # Institutional Class Record Styles (conforming to samples/class record.xlsx)
    cr_hdr_fill = PatternFill("solid", fgColor="FFC0C0C0")
    cr_no_fill = PatternFill(fill_type=None)
    cr_cap_hdr_dark = PatternFill("solid", fgColor="F1C232")
    cr_cap_hdr_light = PatternFill("solid", fgColor="FFD966")
    cr_cap_data = PatternFill("solid", fgColor="FFF2CC")
    cr_eval_hdr_dark = PatternFill("solid", fgColor="6AA84F")
    cr_eval_hdr_light = PatternFill("solid", fgColor="93C47D")
    cr_eval_data = PatternFill("solid", fgColor="D9EAD3")

    thin_blk = Side(border_style="thin", color="000000")
    cr_border = Border(left=thin_blk, right=thin_blk, top=thin_blk, bottom=thin_blk)
    cr_acct_border = Border(top=thin_blk, bottom=thin_blk)
    cr_no_border = Border()
    cr_bottom_b = Border(bottom=thin_blk)
    cr_top_b = Border(top=thin_blk)

    cr_f_r1 = Font(name="Arial", size=10, bold=False, color="000000")
    cr_f_r2 = Font(name="Cinzel Bold", size=12, bold=False, color="000000")
    cr_f_r34 = Font(name="Arial", size=9, bold=False, color="000000")
    cr_f_r6 = Font(name="Arial", size=10, bold=False, color="000000")
    cr_f_reg = Font(name="Arial Narrow", size=9, bold=False, color="000000")
    cr_f_bold = Font(name="Arial Narrow", size=9, bold=True, color="000000")
    cr_f_pass = Font(name="Arial Narrow", size=9, bold=True, color="166534")
    cr_f_fail = Font(name="Arial Narrow", size=9, bold=True, color="991B1B")
    inc_fill = PatternFill("solid", fgColor="FEF3C7")
    drp_fill = PatternFill("solid", fgColor="E2E8F0")
    cr_f_inc = Font(name="Arial Narrow", size=9, bold=True, color="92400E")
    cr_f_drp = Font(name="Arial Narrow", size=9, bold=True, color="334155")
    cr_f_cqi_hdr = Font(name="Arial Narrow", size=10, bold=True, color="000000")
    cr_f_cqi_reg = Font(name="Arial Narrow", size=10, bold=False, color="000000")
    cr_f_rpt_univ = Font(name="Cinzel", size=13, bold=True, color="000000")
    cr_f_rpt_bold = Font(name="Arial", size=10, bold=True, color="000000")
    cr_f_rpt_reg = Font(name="Arial", size=10, bold=False, color="000000")
    cr_f_rpt_note = Font(name="Arial", size=8, bold=True, color="000000")

    def _style_cr_range(r1: int, c1: int, r2: int, c2: int, fill=None, font=None, align=None, border=cr_border):
        for rr in range(r1, r2 + 1):
            for cc in range(c1, c2 + 1):
                cell = ws.cell(row=rr, column=cc)
                if fill is not None:
                    cell.fill = fill
                if font is not None:
                    cell.font = font
                if align is not None:
                    cell.alignment = align
                if border is not None:
                    cell.border = border

    # Left Metadata Header (Rows 7-17, Cols A-C)
    ws.merge_cells("A7:B8")
    ws["A7"] = course_code_val
    _style_cr_range(7, 1, 8, 2, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)

    ws.merge_cells("C7:C8")
    ws["C7"] = course_title_val.upper()
    _style_cr_range(7, 3, 8, 3, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)

    left_meta_rows = [
        (9, "TIME", schedule_val),
        (10, "ROOM", room_val),
        (11, "SECTION", section_val),
        (15, "UNITS", credit_units_val),
        (16, "SEM/YEAR", semester_ay_val.upper()),
    ]
    for r_i, lbl_a, val_c in left_meta_rows:
        ws.merge_cells(start_row=r_i, start_column=1, end_row=r_i, end_column=2)
        if lbl_a is not None:
            ws.cell(row=r_i, column=1, value=lbl_a)
        if val_c is not None:
            ws.cell(row=r_i, column=3, value=val_c)
        _style_cr_range(r_i, 1, r_i, 3, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)

    # Row 12 (A12:C12): clean gray-shaded unmerged empty cells matching samples/class record.xlsx
    _style_cr_range(12, 1, 12, 3, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap, border=cr_border)

    for r_span, lbl_span in [(13, "COURSE OUTCOME ALIGNMENT"), (14, "ITEMS")]:
        ws.merge_cells(start_row=r_span, start_column=1, end_row=r_span, end_column=3)
        ws.cell(row=r_span, column=1, value=lbl_span)
        _style_cr_range(r_span, 1, r_span, 3, fill=cr_hdr_fill, font=cr_f_reg, align=al_right_nowrap)

    for col_i, h_txt in [(1, "#"), (2, "ID #"), (3, "Name")]:
        c = ws.cell(row=17, column=col_i, value=h_txt)
        c.fill = cr_no_fill
        c.font = cr_f_reg
        c.alignment = al_center_nowrap
        c.border = cr_border

    # Build Term Columns (Midterm, Finals, Major Assessment) starting at Column D (col=4)
    curr_col = 4
    term_names = ["Midterm", "Finals"]
    if any(c.term == "Major Assessment" or str(c.term).lower().startswith("maj") for c in blueprint.categories):
        term_names.append("Major Assessment")
    term_grade_col_letters: Dict[str, str] = {}

    # Track item columns for CLO Grade & CLO Final Grade calculations, plus average/AFG columns:
    # item_col_info: list of dicts {col_let, term, assessment_type, assessment_code, cat_name, cat_weight, co_id}
    item_col_info: List[Dict] = []
    score_col_indices: List[int] = []
    cat_grade_col_indices: List[int] = []
    term_grade_col_indices: List[int] = []
    cat_grade_cols: List[Dict[str, Any]] = []

    for t_idx, t_name in enumerate(term_names):
        t_cats = [c for c in blueprint.categories if c.term.lower().startswith(t_name[:3].lower())]
        if not t_cats:
            continue

        term_start_col = curr_col
        term_sa_cats: List[Tuple[str, str, float]] = []

        for cat in t_cats:
            cat_start_col = curr_col
            cat_item_groups: List[Dict[str, Any]] = []
            cat_clo_entries: List[Tuple[int, AssessmentItem, str, float, float]] = []

            # Distribute category weight across items if item weights are not explicitly set
            n_items = max(1, len(cat.items))
            default_it_wt = 100.0 if cat.assessment_type.upper() == "FA" else round(cat.weight_pct / n_items, 2)

            for it in cat.items:
                it_wt = 100.0 if cat.assessment_type.upper() == "FA" else (float(it.weight_pct) if it.weight_pct > 0 else default_it_wt)
                clo_pairs = _get_item_clo_points(it)
                total_it_pts = sum(pts for _, pts in clo_pairs) or float(it.max_score or 30.0)
                n_clos_for_it = max(1, len(clo_pairs))

                item_start_col = curr_col
                item_end_col = curr_col + n_clos_for_it - 1
                item_start_let = get_column_letter(item_start_col)
                item_end_let = get_column_letter(item_end_col)

                # Rows 10-11 merged HORIZONTALLY across c_start..c_end with clean item_id
                ws.merge_cells(start_row=10, start_column=item_start_col, end_row=11, end_column=item_end_col)
                ws.cell(row=10, column=item_start_col, value=it.item_id)
                _style_cr_range(10, item_start_col, 11, item_end_col, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)

                # Row 12: Weight (%) merged HORIZONTALLY across c_start..c_end (stored in item_start_col)
                wt_display = int(round(it_wt)) if abs(it_wt - round(it_wt)) < 1e-6 else float(it_wt)
                if item_end_col > item_start_col:
                    ws.merge_cells(start_row=12, start_column=item_start_col, end_row=12, end_column=item_end_col)
                c12 = ws.cell(row=12, column=item_start_col, value=wt_display)
                _style_cr_range(12, item_start_col, 12, item_end_col, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)
                c12.number_format = "0.##"

                cat_item_groups.append({
                    "start_col_let": item_start_let,
                    "end_col_let": item_end_let,
                    "weight_col_let": item_start_let,
                    "it_wt": float(it_wt),
                })

                it_date_val = str(getattr(it, "date", "") or "").strip() or None

                for clo_id, clo_pts in clo_pairs:
                    c_let = get_column_letter(curr_col)
                    col_wt = round(it_wt * (clo_pts / total_it_pts), 4) if total_it_pts > 0 else round(it_wt / n_clos_for_it, 4)

                    # Row 13: UNMERGED per column with individual CLO alignment
                    c13 = ws.cell(row=13, column=curr_col, value=clo_id)
                    c13.fill = cr_hdr_fill
                    c13.font = cr_f_reg
                    c13.alignment = al_center_nowrap
                    c13.border = cr_border

                    # Row 14: UNMERGED per column with individual CLO HPS
                    pts_display = int(round(clo_pts)) if abs(clo_pts - round(clo_pts)) < 1e-6 else float(clo_pts)
                    c14 = ws.cell(row=14, column=curr_col, value=pts_display)
                    c14.fill = cr_hdr_fill
                    c14.font = cr_f_reg
                    c14.alignment = al_center_nowrap
                    c14.border = cr_border
                    c14.number_format = "0.##"

                    # Rows 15-16 merged gray header band per column (Assessment Date on first col of item if provided)
                    ws.merge_cells(start_row=15, start_column=curr_col, end_row=16, end_column=curr_col)
                    if it_date_val is not None and curr_col == item_start_col:
                        ws.cell(row=15, column=curr_col, value=it_date_val)
                    _style_cr_range(15, curr_col, 16, curr_col, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)

                    ws.column_dimensions[c_let].width = 4.5546875

                    score_col_indices.append(curr_col)
                    cat_clo_entries.append((curr_col, it, clo_id, clo_pts, total_it_pts))
                    item_col_info.append({
                        "col_let": c_let,
                        "term": t_name,
                        "assessment_type": cat.assessment_type.upper(),
                        "assessment_code": cat.assessment_code.upper(),
                        "cat_name": cat.name,
                        "cat_weight": float(cat.weight_pct),
                        "co_id": clo_id,
                        "item_id": it.item_id,
                        "col_wt": col_wt,
                        "start_col_let": item_start_let,
                        "end_col_let": item_end_let,
                        "weight_col_let": item_start_let,
                    })
                    curr_col += 1

            # Category Grade Column (e.g., GROUP ACTIVITY GRADE, QUIZ GRADE, EXAM GRADE)
            grd_col = curr_col
            grd_let = get_column_letter(grd_col)
            cat_grade_col_indices.append(grd_col)
            cat_grade_cols.append({
                "grd_let": grd_let,
                "term": t_name,
                "assessment_type": cat.assessment_type.upper(),
                "lec_lab": cat.lec_lab or lec_lab_val,
                "weight_pct": float(cat.weight_pct or 0.0),
            })

            # Merge Row 9 across category items + grade col for Assessment Code (FA1, SA1, SA2)
            ws.merge_cells(start_row=9, start_column=cat_start_col, end_row=9, end_column=grd_col)
            ws.cell(row=9, column=cat_start_col, value=cat.assessment_code)
            _style_cr_range(9, cat_start_col, 9, grd_col, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)

            cat_hdr_lbl = _map_category_grade_header(cat.name, cat.assessment_code, cat.assessment_type)
            ws.merge_cells(start_row=10, start_column=grd_col, end_row=11, end_column=grd_col)
            ws.cell(row=10, column=grd_col, value=cat_hdr_lbl)
            _style_cr_range(10, grd_col, 11, grd_col, fill=cr_hdr_fill, font=cr_f_reg, align=al_center)

            # Category Grade Row 12: clean gray-shaded empty cell matching sample (None)
            _style_cr_range(12, grd_col, 12, grd_col, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)

            ws.merge_cells(start_row=13, start_column=grd_col, end_row=14, end_column=grd_col)
            _style_cr_range(13, grd_col, 14, grd_col, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)
            ws.merge_cells(start_row=15, start_column=grd_col, end_row=16, end_column=grd_col)
            _style_cr_range(15, grd_col, 16, grd_col, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)
            ws.column_dimensions[grd_let].width = 8.88671875

            if cat.assessment_type.upper() == "SA" and cat_item_groups:
                cat_first_let = cat_item_groups[0]["start_col_let"]
                cat_last_let = cat_item_groups[-1]["end_col_let"]
                cat_wt_rng = f"${cat_first_let}$12:${cat_last_let}$12"
                cat_actual_wt = sum(g["it_wt"] for g in cat_item_groups)
                term_sa_cats.append((grd_let, cat_wt_rng, cat_actual_wt))

            # Populate Student Per-CLO Scores & Base-50 Category Grade Formula (Rows 18 .. 17+num_students)
            for s_idx in range(num_students):
                r_num = 18 + s_idx
                st_obj = students[s_idx] if s_idx < len(students) else None

                for ic, it_obj, clo_id, clo_pts, total_it_pts in cat_clo_entries:
                    sc_val = _get_student_clo_score(st_obj, it_obj, clo_id, clo_pts, total_it_pts)
                    sc_cell = ws.cell(row=r_num, column=ic, value=sc_val if sc_val != "" else None)
                    sc_cell.font = cr_f_reg
                    sc_cell.alignment = al_center_nowrap
                    sc_cell.border = cr_border
                    if isinstance(sc_val, int) or (isinstance(sc_val, float) and sc_val.is_integer()):
                        sc_cell.number_format = "0"
                    else:
                        sc_cell.number_format = "0.##"

                # Category Grade formula using item groups:
                # single-CLO col X -> X{r}*$X$12/$X$14
                # multi-CLO span X:Y -> SUM(X{r}:Y{r})*$X$12/SUM($X$14:$Y$14)
                if cat_item_groups:
                    weighted_cat_terms = []
                    for grp in cat_item_groups:
                        s_l, e_l, w_l = grp["start_col_let"], grp["end_col_let"], grp["weight_col_let"]
                        if s_l == e_l:
                            weighted_cat_terms.append(f"{s_l}{r_num}*${w_l}$12/${s_l}$14")
                        else:
                            weighted_cat_terms.append(f"SUM({s_l}{r_num}:{e_l}{r_num})*${w_l}$12/SUM(${s_l}$14:${e_l}$14)")
                    cat_num = "+".join(weighted_cat_terms)
                    first_l = cat_item_groups[0]["start_col_let"]
                    last_l = cat_item_groups[-1]["end_col_let"]
                    cat_den = f"SUM(${first_l}$12:${last_l}$12)"
                    base50_formula = f"=IF({cat_den}>0,((({cat_num})/{cat_den})*50)+50,50)"
                else:
                    base50_formula = "=50"

                cg = ws.cell(row=r_num, column=grd_col, value=base50_formula)
                cg.fill = cr_no_fill
                cg.font = cr_f_bold
                cg.alignment = al_center_nowrap
                cg.border = cr_border
                cg.number_format = "0.00"

            curr_col += 1

        # Term Grade Column (MIDTERM GRADE / FINAL GRADE)
        t_grd_col = curr_col
        t_grd_let = get_column_letter(t_grd_col)
        term_grade_col_letters[t_name] = t_grd_let
        term_grade_col_indices.append(t_grd_col)

        # Merge Row 7 Term Header (MIDTERM / FINALS) across term_start_col .. t_grd_col
        ws.merge_cells(start_row=7, start_column=term_start_col, end_row=7, end_column=t_grd_col)
        ws.cell(row=7, column=term_start_col, value=t_name.upper())
        _style_cr_range(7, term_start_col, 7, t_grd_col, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)

        ws.merge_cells(start_row=8, start_column=term_start_col, end_row=8, end_column=t_grd_col - 1)
        ws.cell(row=8, column=term_start_col, value=(lec_lab_val or "LECTURE").upper())
        _style_cr_range(8, term_start_col, 8, t_grd_col - 1, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)

        term_grade_lbl = "FINAL GRADE" if t_name.strip().lower() in ("finals", "final") else f"{t_name.upper()} GRADE"
        ws.merge_cells(start_row=8, start_column=t_grd_col, end_row=11, end_column=t_grd_col)
        ws.cell(row=8, column=t_grd_col, value=term_grade_lbl)
        _style_cr_range(8, t_grd_col, 11, t_grd_col, fill=cr_hdr_fill, font=cr_f_reg, align=al_center)

        _style_cr_range(12, t_grd_col, 12, t_grd_col, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)

        ws.merge_cells(start_row=13, start_column=t_grd_col, end_row=14, end_column=t_grd_col)
        ws.cell(row=13, column=t_grd_col, value="PG" if t_name == "Major Assessment" else ("MG" if t_idx == 0 else "FG"))
        _style_cr_range(13, t_grd_col, 14, t_grd_col, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)

        ws.merge_cells(start_row=15, start_column=t_grd_col, end_row=16, end_column=t_grd_col)
        _style_cr_range(15, t_grd_col, 16, t_grd_col, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)
        ws.column_dimensions[t_grd_let].width = 5.6640625 if t_name.strip().lower().startswith("mid") else 8.88671875

        total_term_sa_wt = sum(w for _, _, w in term_sa_cats)
        for s_idx in range(num_students):
            r_num = 18 + s_idx
            # Exact USeP Term Grade formula using SA category grade cells weighted by SA weight ranges
            if term_sa_cats:
                if abs(total_term_sa_wt - 100.0) < 1e-6:
                    t_formula = "=" + "+".join(
                        f"({g_let}{r_num}*SUM({wt_rng}))/100" for g_let, wt_rng, _ in term_sa_cats
                    )
                else:
                    sa_den = f"SUM({','.join(wt_rng for _, wt_rng, _ in term_sa_cats)})"
                    sa_num = "+".join(
                        f"({g_let}{r_num}*SUM({wt_rng}))" for g_let, wt_rng, _ in term_sa_cats
                    )
                    t_formula = f"=IF({sa_den}>0,({sa_num})/{sa_den},50)"
            else:
                t_formula = "=50"
            cmg = ws.cell(row=r_num, column=t_grd_col, value=t_formula)
            cmg.fill = cr_no_fill
            cmg.font = cr_f_bold
            cmg.alignment = al_center_nowrap
            cmg.border = cr_border
            cmg.number_format = "0.00"

        curr_col += 1

    # Semestral Consolidation Columns: AVERAGE FINAL GRADE (AFG), AFG (Final, Rounded), GRADES (FINAL), REMARKS
    afg_col = curr_col
    afg_rnd_col = curr_col + 1
    fin_col = curr_col + 2
    rem_col = curr_col + 3
    afg_let = get_column_letter(afg_col)
    afg_rnd_let = get_column_letter(afg_rnd_col)
    fin_let = get_column_letter(fin_col)
    rem_let = get_column_letter(rem_col)

    ws.merge_cells(start_row=7, start_column=afg_col, end_row=7, end_column=rem_col)
    _style_cr_range(7, afg_col, 7, rem_col, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)

    for col_i, lbl8, lbl13, width in [
        (afg_col, "AVERAGE FINAL GRADE", "AFG", 10.5),
        (afg_rnd_col, "AFG (Final, Rounded)", "AFG (Rounded)", 14.5),
        (fin_col, "GRADES", "FINAL", 8.88671875),
        (rem_col, "REMARKS", "", 9.5),
    ]:
        ws.merge_cells(start_row=8, start_column=col_i, end_row=11, end_column=col_i)
        ws.cell(row=8, column=col_i, value=lbl8)
        _style_cr_range(8, col_i, 11, col_i, fill=cr_hdr_fill, font=cr_f_reg, align=al_center)

        _style_cr_range(12, col_i, 12, col_i, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)

        ws.merge_cells(start_row=13, start_column=col_i, end_row=14, end_column=col_i)
        if lbl13:
            ws.cell(row=13, column=col_i, value=lbl13)
        _style_cr_range(13, col_i, 14, col_i, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)

        ws.merge_cells(start_row=15, start_column=col_i, end_row=16, end_column=col_i)
        _style_cr_range(15, col_i, 16, col_i, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)
        ws.column_dimensions[get_column_letter(col_i)].width = width

    curr_col += 4

    # =========================================================================
    # PORTION 1: DEDICATED CLO GRADE SECTION (Right of REMARKS, matching AC..AH)
    # =========================================================================
    # 1A. Per-Summative-Assessment CLO Grade columns (e.g. QUIZ CLO GRADE, EXAM CLO GRADE -> CLO1, CLO2)
    sa_codes_ordered: List[str] = []
    sa_code_names: Dict[str, str] = {}
    sa_code_weights: Dict[str, float] = {}
    for info in item_col_info:
        if info["assessment_type"] == "SA":
            code = info["assessment_code"]
            if code not in sa_codes_ordered:
                sa_codes_ordered.append(code)
                sa_code_names[code] = info["cat_name"]
                sa_code_weights[code] = info["cat_weight"]

    # Map (sa_code, co_id) -> col_letter of that SA CLO Grade column
    sa_clo_grade_cols: Dict[Tuple[str, str], str] = {}
    sa_clo_col_indices: List[int] = []

    for sa_code in sa_codes_ordered:
        sa_start_col = curr_col
        for co in outcomes:
            matching_items = [
                inf for inf in item_col_info
                if inf["assessment_type"] == "SA"
                and inf["assessment_code"] == sa_code
                and _item_has_clo(inf["co_id"], co.co_id)
            ]
            if not matching_items:
                continue

            col_let = get_column_letter(curr_col)
            sa_clo_grade_cols[(sa_code, co.co_id)] = col_let
            sa_clo_col_indices.append(curr_col)

            ws.merge_cells(start_row=15, start_column=curr_col, end_row=16, end_column=curr_col)
            ws.cell(row=15, column=curr_col, value=co.co_id)
            _style_cr_range(15, curr_col, 16, curr_col, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)
            ws.column_dimensions[col_let].width = 8.88671875

            # Student formula using item weight col: =IF(SUM(...)>0, SUM(J18*$J$12/$J$14,...)/SUM(...)*50+50, 50)
            for s_idx in range(num_students):
                r_num = 18 + s_idx
                num_parts = [
                    f"{inf['col_let']}{r_num}*${inf['weight_col_let']}$12/${inf['col_let']}$14"
                    for inf in matching_items
                ]
                den_parts = []
                seen_den = set()
                for inf in matching_items:
                    d_tok = (
                        f"${inf['start_col_let']}$12:${inf['end_col_let']}$12"
                        if inf["start_col_let"] != inf["end_col_let"]
                        else f"${inf['weight_col_let']}$12"
                    )
                    if d_tok not in seen_den:
                        seen_den.add(d_tok)
                        den_parts.append(d_tok)
                den_expr = f"SUM({','.join(den_parts)})"
                f_str = f"=IF({den_expr}>0,SUM({','.join(num_parts)})/{den_expr}*50+50,50)"
                c_val = ws.cell(row=r_num, column=curr_col, value=f_str)
                c_val.font = cr_f_reg
                c_val.alignment = al_center_nowrap
                c_val.border = cr_border
                c_val.number_format = "0.00"

            curr_col += 1

        if curr_col > sa_start_col:
            ws.merge_cells(start_row=7, start_column=sa_start_col, end_row=14, end_column=curr_col - 1)
            ws.cell(
                row=7,
                column=sa_start_col,
                value=_map_sa_clo_header(sa_code_names.get(sa_code, ""), sa_code),
            )
            _style_cr_range(7, sa_start_col, 14, curr_col - 1, fill=cr_hdr_fill, font=cr_f_reg, align=al_center)

    # 1B. Consolidated CLO FINAL GRADE Columns (CLO1, CLO2, ...)
    clo_final_start_col = curr_col
    clo_final_col_letters: Dict[str, str] = {}
    clo_final_col_indices: List[int] = []

    for co in outcomes:
        matching_all_sa = [
            inf for inf in item_col_info
            if inf["assessment_type"] == "SA" and _item_has_clo(inf["co_id"], co.co_id)
        ]
        if not matching_all_sa:
            matching_all_sa = [inf for inf in item_col_info if _item_has_clo(inf["co_id"], co.co_id)]

        col_let = get_column_letter(curr_col)
        clo_final_col_letters[co.co_id] = col_let
        clo_final_col_indices.append(curr_col)

        ws.merge_cells(start_row=15, start_column=curr_col, end_row=16, end_column=curr_col)
        ws.cell(row=15, column=curr_col, value=co.co_id)
        _style_cr_range(15, curr_col, 16, curr_col, fill=cr_hdr_fill, font=cr_f_reg, align=al_center_nowrap)
        ws.column_dimensions[col_let].width = 6.5

        for s_idx in range(num_students):
            r_num = 18 + s_idx
            if matching_all_sa:
                num_parts = [
                    f"{inf['col_let']}{r_num}*${inf['weight_col_let']}$12/${inf['col_let']}$14"
                    for inf in matching_all_sa
                ]
                den_parts = []
                seen_den = set()
                for inf in matching_all_sa:
                    d_tok = (
                        f"${inf['start_col_let']}$12:${inf['end_col_let']}$12"
                        if inf["start_col_let"] != inf["end_col_let"]
                        else f"${inf['weight_col_let']}$12"
                    )
                    if d_tok not in seen_den:
                        seen_den.add(d_tok)
                        den_parts.append(d_tok)
                den_expr = f"SUM({','.join(den_parts)})"
                f_str = f"=IF({den_expr}>0,(SUM({','.join(num_parts)})/{den_expr})*50+50,50)"
            else:
                f_str = "=50"
            c_val = ws.cell(row=r_num, column=curr_col, value=f_str)
            c_val.fill = cr_no_fill
            c_val.font = cr_f_reg
            c_val.alignment = al_center_nowrap
            c_val.border = cr_border
            c_val.number_format = "0.00"

        curr_col += 1

    if curr_col > clo_final_start_col:
        ws.merge_cells(start_row=7, start_column=clo_final_start_col, end_row=14, end_column=curr_col - 1)
        ws.cell(row=7, column=clo_final_start_col, value="CLO FINAL GRADE")
        _style_cr_range(7, clo_final_start_col, 14, curr_col - 1, fill=cr_hdr_fill, font=cr_f_reg, align=al_center)

    last_main_tbl_col = curr_col - 1
    _style_cr_range(17, 4, 17, last_main_tbl_col, fill=cr_no_fill, font=cr_f_reg, align=al_center_nowrap)

    # Top Institutional Header Rows 1-6 (Merged across A1:<remarks_col>6)
    addr_line = address_val
    if not addr_line or "obrero, davao city 8000" in addr_line.lower():
        addr_line = "Obrero, Davao City 8000"

    top_hdr_specs = [
        (1, "REPUBLIC OF THE PHILIPPINES", cr_f_r1, 13.8),
        (2, university_val, cr_f_r2, 15.0),
        (3, (college_val or "COLLEGE OF ENGINEERING").upper(), cr_f_r34, 13.8),
        (4, addr_line, cr_f_r34, 13.8),
        (5, None, cr_f_reg, 13.8),
        (6, "CLASS RECORD", cr_f_r6, 13.8),
    ]
    for r_i, h_val, h_font, r_ht in top_hdr_specs:
        ws.merge_cells(start_row=r_i, start_column=1, end_row=r_i, end_column=rem_col)
        c_top = ws.cell(row=r_i, column=1, value=h_val)
        c_top.font = h_font
        c_top.alignment = al_center
        c_top.fill = cr_no_fill
        ws.row_dimensions[r_i].height = r_ht
    for ci in range(1, rem_col + 1):
        ws.cell(row=6, column=ci).border = cr_bottom_b

    for r_i in range(7, 18):
        ws.row_dimensions[r_i].height = 13.8 if r_i <= 8 else 13.2

    # =========================================================================
    # TRANSMUTATION LOOKUP TABLE (Matches AK7:AL17 in Math 211.xlsm)
    # =========================================================================
    curr_col += 1  # Spacer column
    lookup_col_min = curr_col
    lookup_col_grd = curr_col + 1
    lk_min_let = get_column_letter(lookup_col_min)
    lk_grd_let = get_column_letter(lookup_col_grd)

    usep_lookup_rows = [
        (0, "UW"),
        (50, 5.00),
        (75, 3.00),
        (77, 2.75),
        (80, 2.50),
        (83, 2.25),
        (86, 2.00),
        (89, 1.75),
        (92, 1.50),
        (95, 1.25),
        (98, 1.00),
    ]
    for idx_lk, (cut_val, grd_val) in enumerate(usep_lookup_rows, start=7):
        c_m = ws.cell(row=idx_lk, column=lookup_col_min, value=cut_val)
        c_g = ws.cell(row=idx_lk, column=lookup_col_grd, value=grd_val)
        c_m.font = cr_f_reg
        c_g.font = cr_f_reg
        c_m.alignment = al_center
        c_g.alignment = al_center
        c_m.border = cr_border
        c_g.border = cr_border
        if isinstance(grd_val, float):
            c_g.number_format = "0.00"

    ws.column_dimensions[lk_min_let].width = 6.5
    ws.column_dimensions[lk_grd_let].width = 7.5

    # Now fill Student Identity, AFG, GRADES (VLOOKUP), and REMARKS (Rows 18 .. 17+num_students)
    mg_let = term_grade_col_letters.get("Midterm")
    fg_let = term_grade_col_letters.get("Finals")
    last_student_row = 17 + num_students

    mid_w = float(meta.midterm_weight if meta.midterm_weight is not None else 50.0)
    fin_w = float(meta.finals_weight if meta.finals_weight is not None else 50.0)
    sum_maj_cat_w = sum(float(c.weight_pct or 0) for c in blueprint.categories if c.term == "Major Assessment" or str(c.term).lower().startswith("maj"))
    prj_w = sum_maj_cat_w if sum_maj_cat_w > 0 else float(meta.project_weight if meta.project_weight is not None else 20.0)
    prj_let = term_grade_col_letters.get("Major Assessment")
    grading_type = str(meta.grading_system_type or "two_term").lower()
    lec_w = float(getattr(meta, "lecture_weight", 75.0) if getattr(meta, "lecture_weight", None) is not None else 75.0)
    lab_w = float(getattr(meta, "lab_weight", 25.0) if getattr(meta, "lab_weight", None) is not None else 25.0)

    for s_idx in range(num_students):
        r_num = 18 + s_idx
        ws.row_dimensions[r_num].height = 13.2
        st_obj = students[s_idx] if s_idx < len(students) else None

        c_no = ws.cell(row=r_num, column=1, value=s_idx + 1)
        c_id = ws.cell(row=r_num, column=2, value=(st_obj.student_id or "") if st_obj else "")
        c_nm = ws.cell(row=r_num, column=3, value=(st_obj.full_name or "") if st_obj else "")
        c_no.alignment = al_center
        c_id.alignment = al_center
        c_nm.alignment = al_left
        for ci in (1, 2, 3):
            ws.cell(row=r_num, column=ci).font = cr_f_reg
            ws.cell(row=r_num, column=ci).border = cr_border

        # AFG formula respecting grading_system_type (two_term, term_project, lecture_lab, lecture_major)
        if grading_type == "lecture_lab":
            lec_cats = [
                c for c in cat_grade_cols
                if c["assessment_type"] == "SA" and c["lec_lab"].lower() != "laboratory" and c["term"] != "Major Assessment"
            ]
            lab_cats = [
                c for c in cat_grade_cols
                if c["assessment_type"] == "SA" and c["lec_lab"].lower() == "laboratory" and c["term"] != "Major Assessment"
            ]
            maj_cats = [c for c in cat_grade_cols if c["term"] == "Major Assessment"]
            lec_den = sum((c["weight_pct"] or 1.0) for c in lec_cats)
            lab_den = sum((c["weight_pct"] or 1.0) for c in lab_cats)
            fallback_term = (
                f"(({mg_let}{r_num}+{fg_let}{r_num})*0.5)"
                if (mg_let and fg_let)
                else (f"{mg_let or fg_let}{r_num}" if (mg_let or fg_let) else "50")
            )
            lec_expr = (
                "(" + "+".join(f"({c['grd_let']}{r_num}*{(c['weight_pct'] or 1.0)/lec_den:.6f})" for c in lec_cats) + ")"
                if lec_cats and lec_den > 0
                else fallback_term
            )
            lab_expr = (
                "(" + "+".join(f"({c['grd_let']}{r_num}*{(c['weight_pct'] or 1.0)/lab_den:.6f})" for c in lab_cats) + ")"
                if lab_cats and lab_den > 0
                else fallback_term
            )
            maj_wt_sum = sum(c["weight_pct"] for c in maj_cats)
            tot_w = (lec_w + lab_w + maj_wt_sum) or 100.0
            if prj_let and maj_wt_sum > 0:
                afg_formula = f"=(({lec_expr}*{lec_w/tot_w:.4f})+({lab_expr}*{lab_w/tot_w:.4f})+({prj_let}{r_num}*{maj_wt_sum/tot_w:.4f}))"
            else:
                afg_formula = f"=(({lec_expr}*{lec_w/tot_w:.4f})+({lab_expr}*{lab_w/tot_w:.4f}))"
        elif grading_type == "lecture_major":
            lec_cats = [c for c in cat_grade_cols if c["assessment_type"] == "SA" and c["term"] != "Major Assessment"]
            maj_cats = [c for c in cat_grade_cols if c["term"] == "Major Assessment"]
            lec_den = sum((c["weight_pct"] or 1.0) for c in lec_cats)
            fallback_term = (
                f"(({mg_let}{r_num}+{fg_let}{r_num})*0.5)"
                if (mg_let and fg_let)
                else (f"{mg_let or fg_let}{r_num}" if (mg_let or fg_let) else "50")
            )
            lec_expr = (
                "(" + "+".join(f"({c['grd_let']}{r_num}*{(c['weight_pct'] or 1.0)/lec_den:.6f})" for c in lec_cats) + ")"
                if lec_cats and lec_den > 0
                else fallback_term
            )
            eff_prj_w = sum(c["weight_pct"] for c in maj_cats) if maj_cats else float(meta.project_weight or 0.0)
            if prj_let and eff_prj_w > 0:
                tot_w = (lec_w + eff_prj_w) or 100.0
                afg_formula = f"=(({lec_expr}*{lec_w/tot_w:.4f})+({prj_let}{r_num}*{eff_prj_w/tot_w:.4f}))"
            else:
                afg_formula = f"={lec_expr}"
        elif prj_let and (grading_type == "term_project" or getattr(meta, "project_weight", None)) and mg_let and fg_let:
            tot_w = (mid_w + fin_w + prj_w) or 100.0
            afg_formula = f"=(({mg_let}{r_num}*{mid_w/tot_w:.4f})+({fg_let}{r_num}*{fin_w/tot_w:.4f})+({prj_let}{r_num}*{prj_w/tot_w:.4f}))"
        elif mg_let and fg_let:
            if abs(mid_w - 50.0) < 0.1 and abs(fin_w - 50.0) < 0.1:
                afg_formula = f"=({mg_let}{r_num}+{fg_let}{r_num})*0.5"
            else:
                tot_w = (mid_w + fin_w) or 100.0
                afg_formula = f"=(({mg_let}{r_num}*{mid_w/tot_w:.4f})+({fg_let}{r_num}*{fin_w/tot_w:.4f}))"
        elif mg_let or fg_let or prj_let:
            only_let = mg_let or fg_let or prj_let
            afg_formula = f"={only_let}{r_num}"
        else:
            afg_formula = "=50"

        c_afg = ws.cell(row=r_num, column=afg_col, value=afg_formula)
        c_afg.font = cr_f_bold
        c_afg.alignment = al_center
        c_afg.border = cr_border
        c_afg.number_format = "0.00"

        c_afg_rnd = ws.cell(
            row=r_num,
            column=afg_rnd_col,
            value=f"=ROUND({afg_let}{r_num},0)",
        )
        c_afg_rnd.font = cr_f_bold
        c_afg_rnd.alignment = al_center
        c_afg_rnd.border = cr_border
        c_afg_rnd.number_format = "0"

        special_status = (
            normalize_student_special_status({
                "grade_status": getattr(st_obj, "grade_status", "") or "",
                "remarks": getattr(st_obj, "remarks", "") or "",
            })
            if st_obj
            else ""
        )
        if special_status in ("INC", "DRP"):
            c_fin = ws.cell(row=r_num, column=fin_col, value=special_status)
            c_fin.font = cr_f_bold
            c_fin.alignment = al_center
            c_fin.border = cr_border
            c_fin.number_format = "@"

            c_rem = ws.cell(
                row=r_num,
                column=rem_col,
                value=f'=IF({fin_let}{r_num}="INC","INCOMPLETE",IF({fin_let}{r_num}="DRP","DROPPED",IF(OR({fin_let}{r_num}>3,{fin_let}{r_num}="UW"),"FAILED","PASSED")))',
            )
            c_rem.font = cr_f_reg
            c_rem.alignment = al_center
            c_rem.border = cr_border
        else:
            # GRADES = VLOOKUP(AFG_Rounded, $AK$7:$AL$17, 2, TRUE)
            c_fin = ws.cell(
                row=r_num,
                column=fin_col,
                value=f"=VLOOKUP({afg_rnd_let}{r_num},${lk_min_let}$7:${lk_grd_let}$17,2,TRUE)",
            )
            c_fin.font = cr_f_bold
            c_fin.alignment = al_center
            c_fin.border = cr_border
            c_fin.number_format = "0.00"

            # REMARKS = IF(OR(AC18>3, AC18="UW"), "FAILED", "PASSED")
            c_rem = ws.cell(
                row=r_num,
                column=rem_col,
                value=f'=IF(OR({fin_let}{r_num}>3,{fin_let}{r_num}="UW"),"FAILED","PASSED")',
            )
            c_rem.font = cr_f_reg
            c_rem.alignment = al_center
            c_rem.border = cr_border

    ws.conditional_formatting.add(
        f"{rem_let}18:{rem_let}{last_student_row}",
        CellIsRule(operator="equal", formula=['"PASSED"'], fill=pass_fill, font=cr_f_pass),
    )
    ws.conditional_formatting.add(
        f"{rem_let}18:{rem_let}{last_student_row}",
        CellIsRule(operator="equal", formula=['"FAILED"'], fill=fail_fill, font=cr_f_fail),
    )
    ws.conditional_formatting.add(
        f"{rem_let}18:{rem_let}{last_student_row}",
        CellIsRule(operator="equal", formula=['"INCOMPLETE"'], fill=inc_fill, font=cr_f_inc),
    )
    ws.conditional_formatting.add(
        f"{rem_let}18:{rem_let}{last_student_row}",
        CellIsRule(operator="equal", formula=['"DROPPED"'], fill=drp_fill, font=cr_f_drp),
    )

    # ---nothing follows--- immediately below last_student_row (matching Sample Row 49)
    nf_row = last_student_row + 1
    ws.cell(row=nf_row, column=3, value="---nothing follows---")
    _style_cr_range(nf_row, 1, nf_row, last_main_tbl_col, fill=cr_no_fill, font=cr_f_reg, align=al_center_nowrap, border=cr_border)
    ws.row_dimensions[nf_row].height = 13.2

    # =========================================================================
    # PORTION 2: SIDE PANEL — COURSE LEARNING OUTCOME ASSESSMENT REPORT
    # (Matching Columns AP..AU in samples/class record.xlsx)
    # =========================================================================
    rpt_col = lookup_col_grd + 2
    rpt_let_1 = get_column_letter(rpt_col)
    ws.column_dimensions[rpt_let_1].width = 33.109375
    for idx_co in range(len(outcomes)):
        ws.column_dimensions[get_column_letter(rpt_col + 1 + idx_co)].width = 16.0

    # Embed 3 anchored institutional logos via resized BytesIO PNGs + TwoCellAnchor
    base_dir = os.path.dirname(os.path.abspath(__file__))
    usep_logo_path = os.path.join(base_dir, "static", "cr_usep_logo.png")
    if not os.path.exists(usep_logo_path):
        usep_logo_path = os.path.join(base_dir, "static", "logo_1_Image39.jpg")
    if not os.path.exists(usep_logo_path):
        usep_logo_path = os.path.join(base_dir, "static", "image1.jpg")
    coe_logo_path = os.path.join(base_dir, "static", "cr_coe_logo.png")
    if not os.path.exists(coe_logo_path):
        coe_logo_path = os.path.join(base_dir, "static", "coe_logo.png")

    logo_1_anchor = TwoCellAnchor(
        _from=AnchorMarker(col=0, row=0, colOff=0, rowOff=0),
        to=AnchorMarker(col=2, row=5, colOff=246380, rowOff=20320),
    )
    logo_2_anchor = TwoCellAnchor(
        _from=AnchorMarker(col=max(1, rem_col - 3), row=0, colOff=474345, rowOff=0),
        to=AnchorMarker(col=max(2, rem_col), row=4, colOff=17780, rowOff=136803),
    )
    logo_3_anchor = TwoCellAnchor(
        _from=AnchorMarker(col=max(0, rpt_col - 1), row=0, colOff=0, rowOff=0),
        to=AnchorMarker(col=rpt_col, row=5, colOff=0, rowOff=0),
    )
    _embed_xl_image(ws, usep_logo_path, logo_1_anchor, 125, 110)
    _embed_xl_image(ws, coe_logo_path, logo_2_anchor, 134, 112)
    _embed_xl_image(ws, usep_logo_path, logo_3_anchor, 96, 84)

    end_clo_rpt_col = max(rpt_col + len(outcomes), rpt_col + 1)
    ws.merge_cells(start_row=8, start_column=rpt_col, end_row=8, end_column=end_clo_rpt_col)
    c_rpt_u = ws.cell(row=8, column=rpt_col, value=university_val)
    c_rpt_u.font = cr_f_rpt_univ
    c_rpt_u.alignment = al_center

    ws.cell(row=9, column=rpt_col, value="COURSE LEARNING OUTCOME ASSESSMENT REPORT").font = cr_f_rpt_bold
    dean_display_val = dean_name_val or "Engr. Joie D. Cataytay, Ph.D."
    rpt_meta = [
        (11, "Name of Faculty:", faculty_name_val),
        (12, "College Dean:", dean_display_val),
        (13, "Course Title, Description and Units:", f"{course_code_val} - {course_title_val.upper()} ({credit_units_val})"),
        (14, "Semester and Academic Year:", semester_ay_val),
        (15, "Program:", program_name_val or program_code_val),
        (16, "Academic Unit:", academic_unit_val),
    ]
    for r_m, k_m, v_m in rpt_meta:
        ws.cell(row=r_m, column=rpt_col, value=k_m).font = cr_f_rpt_bold
        if end_clo_rpt_col > rpt_col + 1:
            ws.merge_cells(start_row=r_m, start_column=rpt_col + 1, end_row=r_m, end_column=end_clo_rpt_col)
        ws.cell(row=r_m, column=rpt_col + 1, value=v_m)
        _style_cr_range(r_m, rpt_col + 1, r_m, end_clo_rpt_col, fill=cr_no_fill, font=cr_f_rpt_reg, align=al_left)

    # Table 1: COURSE ASSESSMENT PLAN (As declared in the Syllabus)
    ws.cell(row=18, column=rpt_col, value="COURSE ASSESSMENT PLAN (As declared in the Syllabus)").font = cr_f_rpt_bold
    ws.merge_cells(start_row=19, start_column=rpt_col, end_row=20, end_column=rpt_col)
    ws.cell(row=19, column=rpt_col, value="Assessment Component")
    _style_cr_range(19, rpt_col, 20, rpt_col, fill=cr_cap_hdr_light, font=cr_f_rpt_bold, align=al_center)

    ws.merge_cells(start_row=19, start_column=rpt_col + 1, end_row=19, end_column=end_clo_rpt_col)
    ws.cell(row=19, column=rpt_col + 1, value="Course Assessment Plan")
    _style_cr_range(19, rpt_col + 1, 19, end_clo_rpt_col, fill=cr_cap_hdr_dark, font=cr_f_rpt_bold, align=al_center)

    for idx_co, co in enumerate(outcomes, start=1):
        c = ws.cell(row=20, column=rpt_col + idx_co, value=co.co_id)
        c.fill = cr_cap_hdr_light
        c.font = cr_f_rpt_bold
        c.alignment = al_center
        c.border = cr_border

    plan_row = 21
    for sa_code in sa_codes_ordered:
        sa_wt = sa_code_weights.get(sa_code, 0.0)
        c_lbl = ws.cell(row=plan_row, column=rpt_col, value=f"Summative Assessment {sa_code[-1]} ({sa_wt:.0f}%)")
        c_lbl.font = cr_f_rpt_bold
        c_lbl.fill = cr_cap_data
        c_lbl.border = cr_border
        # Compute exact share per CLO in Midterm + Finals from separated per-CLO column weights
        sa_cols_all = [inf for inf in item_col_info if inf["assessment_type"] == "SA" and inf["assessment_code"] == sa_code]
        total_sa_col_wt = sum(float(inf.get("col_wt", 0.0)) for inf in sa_cols_all)
        measured_clos = [co.co_id for co in outcomes if (sa_code, co.co_id) in sa_clo_grade_cols]
        fallback_share = (sa_wt / len(measured_clos)) if measured_clos else 0.0
        for idx_co, co in enumerate(outcomes, start=1):
            if total_sa_col_wt > 0:
                co_wt = sum(
                    float(inf.get("col_wt", 0.0))
                    for inf in sa_cols_all
                    if _item_has_clo(inf["co_id"], co.co_id)
                )
                share_pct = sa_wt * (co_wt / total_sa_col_wt)
            else:
                share_pct = fallback_share if co.co_id in measured_clos else 0.0
            c_v = ws.cell(
                row=plan_row,
                column=rpt_col + idx_co,
                value=share_pct / 100.0,
            )
            c_v.font = cr_f_rpt_reg
            c_v.fill = cr_cap_data
            c_v.alignment = al_center
            c_v.border = cr_border
            c_v.number_format = "0.0%"
        plan_row += 1

    # Table 2: COURSE LEARNING OUTCOME EVALUATION RESULT (Based on Class Record)
    eval_start_row = plan_row + 2
    ws.cell(
        row=eval_start_row,
        column=rpt_col,
        value="COURSE LEARNING OUTCOME EVALUATION RESULT (Based on Class Record)",
    ).font = cr_f_rpt_bold

    hdr_r1 = eval_start_row + 1
    hdr_r2 = eval_start_row + 2
    ws.merge_cells(start_row=hdr_r1, start_column=rpt_col, end_row=hdr_r2, end_column=rpt_col)
    ws.cell(row=hdr_r1, column=rpt_col, value="Assessment Component")
    _style_cr_range(hdr_r1, rpt_col, hdr_r2, rpt_col, fill=cr_eval_hdr_light, font=cr_f_rpt_bold, align=al_center)

    ws.merge_cells(start_row=hdr_r1, start_column=rpt_col + 1, end_row=hdr_r1, end_column=end_clo_rpt_col)
    ws.cell(row=hdr_r1, column=rpt_col + 1, value="Course Assessment Plan")
    _style_cr_range(hdr_r1, rpt_col + 1, hdr_r1, end_clo_rpt_col, fill=cr_eval_hdr_dark, font=cr_f_rpt_bold, align=al_center)

    for idx_co, co in enumerate(outcomes, start=1):
        c = ws.cell(row=hdr_r2, column=rpt_col + idx_co, value=co.co_id)
        c.fill = cr_eval_hdr_light
        c.font = cr_f_rpt_bold
        c.alignment = al_center
        c.border = cr_border

    eval_row = hdr_r2 + 1
    # Map co_id -> list of (cell_ref_in_eval_table, sa_weight_decimal)
    clo_eval_cell_weights: Dict[str, List[Tuple[str, float]]] = {co.co_id: [] for co in outcomes}

    for sa_code in sa_codes_ordered:
        sa_wt = sa_code_weights.get(sa_code, 0.0)
        c_lbl = ws.cell(row=eval_row, column=rpt_col, value=f"Summative Assessment {sa_code[-1]} ({sa_wt:.0f}%)")
        c_lbl.font = cr_f_rpt_bold
        c_lbl.fill = cr_eval_data
        c_lbl.border = cr_border

        for idx_co, co in enumerate(outcomes, start=1):
            target_col_idx = rpt_col + idx_co
            target_col_let = get_column_letter(target_col_idx)
            sa_clo_let = sa_clo_grade_cols.get((sa_code, co.co_id))
            if sa_clo_let:
                # Exact formula from Math 211.xlsm: =COUNTIF($AE$18:$AE$59, ">=75")/N
                f_eval = f'=COUNTIF(${sa_clo_let}$18:${sa_clo_let}${last_student_row},">={degree_cutoff:.0f}")/{num_students}'
                clo_eval_cell_weights[co.co_id].append((f"${target_col_let}${eval_row}", sa_wt / 100.0))
            else:
                f_eval = 0.0

            c_ev = ws.cell(row=eval_row, column=target_col_idx, value=f_eval)
            c_ev.font = cr_f_rpt_reg
            c_ev.fill = cr_eval_data
            c_ev.alignment = al_center
            c_ev.border = cr_border
            c_ev.number_format = "0.0%"
        eval_row += 1

    # Overall (Weighted Average %) Row
    c_ov_lbl = ws.cell(row=eval_row, column=rpt_col, value="Overall (Weighted Average %)")
    c_ov_lbl.font = cr_f_rpt_bold
    c_ov_lbl.fill = cr_eval_data
    c_ov_lbl.border = cr_border

    for idx_co, co in enumerate(outcomes, start=1):
        target_col_idx = rpt_col + idx_co
        pairs = clo_eval_cell_weights.get(co.co_id, [])
        if pairs:
            total_w = sum(w for _, w in pairs)
            sum_terms = ",".join([f"{cref}*{w:.2f}" for cref, w in pairs])
            ov_formula = f"=SUM({sum_terms})/{total_w:.2f}" if total_w > 0 else "=0"
        else:
            ov_formula = "=0"
        c_ov = ws.cell(row=eval_row, column=target_col_idx, value=ov_formula)
        c_ov.font = cr_f_rpt_bold
        c_ov.fill = cr_eval_data
        c_ov.alignment = al_center
        c_ov.border = cr_border
        c_ov.number_format = "0.0%"

    note_row = eval_row + 1
    ws.merge_cells(start_row=note_row, start_column=rpt_col, end_row=note_row + 2, end_column=end_clo_rpt_col)
    ws.cell(
        row=note_row,
        column=rpt_col,
        value=(
            "Note: Weighted Average is computed as Summation of Score x (weight/total applicable weights). "
            "An overall rating of below 50% indicates non-attainment of the course outcome and adjustment "
            "in the TLAs and assessment activities may be required. Submit this together with the Class Record."
        ),
    )
    _style_cr_range(note_row, rpt_col, note_row + 2, end_clo_rpt_col, fill=cr_no_fill, font=cr_f_rpt_note, align=al_left)

    actions_parts: List[str] = []
    clo_rep_data = doc_dict.get("clo_report_data") if isinstance(doc_dict.get("clo_report_data"), dict) else {}
    clo_rows = clo_rep_data.get("rows") if isinstance(clo_rep_data.get("rows"), list) else []
    for r_entry in clo_rows:
        if not isinstance(r_entry, dict):
            continue
        act_txt = str(r_entry.get("actions_needed") or r_entry.get("action_taken") or "").strip()
        if act_txt:
            cid = str(r_entry.get("co_id") or r_entry.get("clo_id") or "").strip()
            actions_parts.append(f"{cid}: {act_txt}" if cid else act_txt)
    if not actions_parts:
        act_by_clo = clo_rep_data.get("actions_needed_by_clo") if isinstance(clo_rep_data.get("actions_needed_by_clo"), dict) else {}
        for cid, act_txt in act_by_clo.items():
            s_act = str(act_txt or "").strip()
            if s_act:
                actions_parts.append(f"{cid}: {s_act}")
    if not actions_parts:
        cqi_ap = str(getattr(blueprint.cqi_plan, "action_plan", "") or "").strip()
        if cqi_ap:
            actions_parts.append(cqi_ap)
    actions_needed_text = "\n".join(actions_parts).strip()

    sig_rpt_row = note_row + 3
    ws.cell(row=sig_rpt_row, column=rpt_col, value="Prepared by:").font = cr_f_rpt_reg
    ws.cell(row=sig_rpt_row, column=rpt_col + 1, value="Reviewed and Noted by:").font = cr_f_rpt_reg
    ws.cell(row=sig_rpt_row + 2, column=rpt_col, value=faculty_name_val.upper()).font = cr_f_rpt_bold
    ws.cell(row=sig_rpt_row + 2, column=rpt_col + 1, value=program_head_val.upper()).font = cr_f_rpt_bold
    ws.cell(row=sig_rpt_row + 3, column=rpt_col, value=f"Faculty ({faculty_rank_val})" if faculty_rank_val else "Faculty").font = cr_f_rpt_reg
    ws.cell(row=sig_rpt_row + 3, column=rpt_col + 1, value="Program Head").font = cr_f_rpt_reg
    ws.cell(
        row=sig_rpt_row + 4,
        column=rpt_col,
        value=f"Actions Needed:\n{actions_needed_text}" if actions_needed_text else "Actions Needed:",
    ).font = cr_f_rpt_reg
    ws.cell(row=sig_rpt_row + 4, column=rpt_col + 1, value="Actions Needed:").font = cr_f_rpt_reg
    ws.merge_cells(start_row=sig_rpt_row + 4, start_column=rpt_col, end_row=sig_rpt_row + 5, end_column=rpt_col)
    if end_clo_rpt_col > rpt_col + 1:
        ws.merge_cells(start_row=sig_rpt_row + 4, start_column=rpt_col + 1, end_row=sig_rpt_row + 5, end_column=end_clo_rpt_col)
    else:
        ws.merge_cells(start_row=sig_rpt_row + 4, start_column=rpt_col + 1, end_row=sig_rpt_row + 5, end_column=rpt_col + 1)
    al_top_left = Alignment(horizontal="left", vertical="top", wrap_text=True)
    _style_cr_range(sig_rpt_row + 4, rpt_col, sig_rpt_row + 5, rpt_col, fill=cr_no_fill, font=cr_f_rpt_reg, align=al_top_left)
    _style_cr_range(sig_rpt_row + 4, rpt_col + 1, sig_rpt_row + 5, end_clo_rpt_col, fill=cr_no_fill, font=cr_f_rpt_reg, align=al_top_left)
    side_panel_end_row = sig_rpt_row + 5

    # =========================================================================
    # PORTION 3: BELOW STUDENT ROSTER — SIGNATORIES, SUMMARY & CO ASSESSMENT TOOL
    # (Matching Rows 51..72 in samples/class record.xlsx)
    # =========================================================================
    max_sig_col = 28 if rem_col >= 28 else 20
    sub_row = (nf_row + 2) if rpt_col > max_sig_col else max(nf_row + 2, side_panel_end_row + 2)
    ws.merge_cells(start_row=sub_row, start_column=1, end_row=sub_row, end_column=2)
    ws.cell(row=sub_row, column=1, value="SUBMITTED BY:").font = cr_f_reg

    c_fac = ws.cell(row=sub_row, column=3, value=faculty_name_val.upper())
    c_fac.font = cr_f_reg
    c_fac.alignment = al_center
    c_fac.border = cr_bottom_b

    fac_sig_date_val, ph_sig_date_val, dean_sig_date_val = _resolve_cr_signatory_dates(active_cr_wf)

    ws.merge_cells(start_row=sub_row, start_column=6, end_row=sub_row, end_column=8)
    c_fdt = ws.cell(row=sub_row, column=6, value=fac_sig_date_val)
    c_fdt.number_format = "mm-dd-yy"
    _style_cr_range(sub_row, 6, sub_row, 8, fill=cr_no_fill, font=cr_f_reg, align=al_center, border=cr_bottom_b)

    ws.merge_cells(start_row=sub_row, start_column=12, end_row=sub_row, end_column=15)
    ws.cell(row=sub_row, column=12, value=program_head_val.upper())
    _style_cr_range(sub_row, 12, sub_row, 15, fill=cr_no_fill, font=cr_f_reg, align=al_center, border=cr_bottom_b)

    ws.merge_cells(start_row=sub_row, start_column=18, end_row=sub_row, end_column=20)
    c_pdt = ws.cell(row=sub_row, column=18, value=ph_sig_date_val)
    c_pdt.number_format = "mm-dd-yy"
    _style_cr_range(sub_row, 18, sub_row, 20, fill=cr_no_fill, font=cr_f_reg, align=al_center, border=cr_bottom_b)

    fac_role_lbl = f"Faculty ({faculty_rank_val})" if faculty_rank_val else "Faculty"
    c_fac_lbl = ws.cell(row=sub_row + 1, column=3, value=fac_role_lbl)
    c_fac_lbl.font = cr_f_reg
    c_fac_lbl.alignment = al_center

    ws.merge_cells(start_row=sub_row + 1, start_column=6, end_row=sub_row + 1, end_column=8)
    ws.cell(row=sub_row + 1, column=6, value="Date")
    _style_cr_range(sub_row + 1, 6, sub_row + 1, 8, fill=cr_no_fill, font=cr_f_reg, align=al_center, border=cr_top_b)

    ws.merge_cells(start_row=sub_row + 1, start_column=12, end_row=sub_row + 1, end_column=15)
    ws.cell(row=sub_row + 1, column=12, value="Program Head")
    _style_cr_range(sub_row + 1, 12, sub_row + 1, 15, fill=cr_no_fill, font=cr_f_reg, align=al_center, border=cr_top_b)

    ws.merge_cells(start_row=sub_row + 1, start_column=18, end_row=sub_row + 1, end_column=20)
    ws.cell(row=sub_row + 1, column=18, value="Date")
    _style_cr_range(sub_row + 1, 18, sub_row + 1, 20, fill=cr_no_fill, font=cr_f_reg, align=al_center, border=cr_top_b)

    dean_val = (dean_name_val or "Engr. Joie D. Cataytay, Ph.D.").upper()
    if rem_col >= 28:
        ws.merge_cells(start_row=sub_row, start_column=22, end_row=sub_row, end_column=25)
        ws.cell(row=sub_row, column=22, value=dean_val)
        _style_cr_range(sub_row, 22, sub_row, 25, fill=cr_no_fill, font=cr_f_reg, align=al_center, border=cr_bottom_b)

        ws.merge_cells(start_row=sub_row, start_column=26, end_row=sub_row, end_column=28)
        c_ddt = ws.cell(row=sub_row, column=26, value=dean_sig_date_val)
        c_ddt.number_format = "mm-dd-yy"
        _style_cr_range(sub_row, 26, sub_row, 28, fill=cr_no_fill, font=cr_f_reg, align=al_center, border=cr_bottom_b)

        ws.merge_cells(start_row=sub_row + 1, start_column=22, end_row=sub_row + 1, end_column=25)
        ws.cell(row=sub_row + 1, column=22, value="College Dean")
        _style_cr_range(sub_row + 1, 22, sub_row + 1, 25, fill=cr_no_fill, font=cr_f_reg, align=al_center, border=cr_top_b)

        ws.merge_cells(start_row=sub_row + 1, start_column=26, end_row=sub_row + 1, end_column=28)
        ws.cell(row=sub_row + 1, column=26, value="Date")
        _style_cr_range(sub_row + 1, 26, sub_row + 1, 28, fill=cr_no_fill, font=cr_f_reg, align=al_center, border=cr_top_b)
    else:
        dean_row = sub_row + 3
        ws.merge_cells(start_row=dean_row, start_column=1, end_row=dean_row, end_column=2)
        ws.cell(row=dean_row, column=1, value="APPROVED BY:").font = cr_f_reg

        c_dn = ws.cell(row=dean_row, column=3, value=dean_val)
        c_dn.font = cr_f_reg
        c_dn.alignment = al_center
        c_dn.border = cr_bottom_b

        ws.merge_cells(start_row=dean_row, start_column=6, end_row=dean_row, end_column=8)
        c_ddt = ws.cell(row=dean_row, column=6, value=dean_sig_date_val)
        c_ddt.number_format = "mm-dd-yy"
        _style_cr_range(dean_row, 6, dean_row, 8, fill=cr_no_fill, font=cr_f_reg, align=al_center, border=cr_bottom_b)

        c_dn_lbl = ws.cell(row=dean_row + 1, column=3, value="College Dean")
        c_dn_lbl.font = cr_f_reg
        c_dn_lbl.alignment = al_center

        ws.merge_cells(start_row=dean_row + 1, start_column=6, end_row=dean_row + 1, end_column=8)
        ws.cell(row=dean_row + 1, column=6, value="Date")
        _style_cr_range(dean_row + 1, 6, dean_row + 1, 8, fill=cr_no_fill, font=cr_f_reg, align=al_center, border=cr_top_b)

    # Bottom Summary Tables: Left (B:D Accounting-Style Status Summary) & Right (F:N Breakdown + Class Average)
    cnt_start_row = max(sub_row + 4 if rem_col >= 28 else sub_row + 6, 26)
    tot_cnt_row = cnt_start_row + 4

    status_labels = ["Passed", "Failed", "Dropped", "Incomplete"]
    for idx_s, s_lbl in enumerate(status_labels):
        r_s = cnt_start_row + idx_s
        c_cnt = ws.cell(
            row=r_s,
            column=2,
            value=f"=COUNTIF(${rem_let}$18:${rem_let}${last_student_row},UPPER($C${r_s}))",
        )
        c_lbl = ws.cell(row=r_s, column=3, value=s_lbl)
        ws.merge_cells(start_row=r_s, start_column=4, end_row=r_s, end_column=5)
        c_pct = ws.cell(row=r_s, column=4, value=f"=IF($B${tot_cnt_row}>0,B{r_s}/$B${tot_cnt_row},0)")
        c_cnt.font = cr_f_bold
        c_cnt.alignment = al_center_nowrap
        c_cnt.border = cr_acct_border
        c_lbl.font = cr_f_reg
        c_lbl.alignment = al_left
        c_lbl.border = cr_no_border
        _style_cr_range(r_s, 4, r_s, 5, fill=cr_no_fill, font=cr_f_reg, align=al_center_nowrap, border=cr_acct_border)
        c_pct.number_format = "0.0%"

    c_tot_cnt = ws.cell(
        row=tot_cnt_row,
        column=2,
        value=f"=SUM($B${cnt_start_row}:$B${cnt_start_row+3})",
    )
    c_tot_cnt.font = cr_f_bold
    c_tot_cnt.alignment = al_center_nowrap
    c_tot_cnt.border = cr_acct_border
    c_tot_lbl = ws.cell(row=tot_cnt_row, column=3, value="TOTAL")
    c_tot_lbl.font = cr_f_bold
    c_tot_lbl.alignment = al_left
    c_tot_lbl.border = cr_no_border
    ws.merge_cells(start_row=tot_cnt_row, start_column=4, end_row=tot_cnt_row, end_column=5)
    c_tot_pct = ws.cell(row=tot_cnt_row, column=4, value=f"=IF($B${tot_cnt_row}>0,1,0)")
    _style_cr_range(tot_cnt_row, 4, tot_cnt_row, 5, fill=cr_no_fill, font=cr_f_bold, align=al_center_nowrap, border=cr_acct_border)
    c_tot_pct.number_format = "0.0%"

    # Right summary table (F:N): Transmuted Grade Breakdown
    ws.merge_cells(start_row=cnt_start_row - 1, start_column=6, end_row=cnt_start_row - 1, end_column=14)
    ws.cell(row=cnt_start_row - 1, column=6, value="TRANSMUTED GRADE BREAKDOWN")
    _style_cr_range(cnt_start_row - 1, 6, cnt_start_row - 1, 14, fill=cr_hdr_fill, font=cr_f_bold, align=al_center_nowrap, border=cr_border)

    left_grades = [1.00, 1.25, 1.50, 1.75, 2.00, 2.25]
    right_grades = [2.50, 2.75, 3.00, 5.00, "INC", "DRP"]
    for idx_g in range(6):
        rg = cnt_start_row + idx_g
        lg_val = left_grades[idx_g]
        c_lg = ws.cell(row=rg, column=6, value=lg_val)
        c_lg.font = cr_f_reg
        c_lg.alignment = al_center_nowrap
        c_lg.border = cr_border
        c_lg.number_format = "0.00"

        ws.merge_cells(start_row=rg, start_column=7, end_row=rg, end_column=8)
        ws.cell(row=rg, column=7, value=f"=COUNTIF(${fin_let}$18:${fin_let}${last_student_row},$F${rg})")
        _style_cr_range(rg, 7, rg, 8, fill=cr_no_fill, font=cr_f_bold, align=al_center_nowrap, border=cr_border)

        c_lp = ws.cell(row=rg, column=9, value=f"=IF($B${tot_cnt_row}>0,G{rg}/$B${tot_cnt_row},0)")
        c_lp.font = cr_f_reg
        c_lp.alignment = al_center_nowrap
        c_lp.border = cr_border
        c_lp.number_format = "0.0%"

        rg_val = right_grades[idx_g]
        c_rg = ws.cell(row=rg, column=11, value=rg_val)
        c_rg.font = cr_f_reg
        c_rg.alignment = al_center_nowrap
        c_rg.border = cr_border
        if isinstance(rg_val, float):
            c_rg.number_format = "0.00"

        ws.merge_cells(start_row=rg, start_column=12, end_row=rg, end_column=13)
        if rg_val == 5.00:
            r_cnt_formula = f'=COUNTIF(${fin_let}$18:${fin_let}${last_student_row},5)+COUNTIF(${fin_let}$18:${fin_let}${last_student_row},"UW")'
        elif isinstance(rg_val, str):
            r_cnt_formula = f'=COUNTIF(${fin_let}$18:${fin_let}${last_student_row},"{rg_val}")'
        else:
            r_cnt_formula = f"=COUNTIF(${fin_let}$18:${fin_let}${last_student_row},$K${rg})"
        ws.cell(row=rg, column=12, value=r_cnt_formula)
        _style_cr_range(rg, 12, rg, 13, fill=cr_no_fill, font=cr_f_bold, align=al_center_nowrap, border=cr_border)

        c_rp = ws.cell(row=rg, column=14, value=f"=IF($B${tot_cnt_row}>0,L{rg}/$B${tot_cnt_row},0)")
        c_rp.font = cr_f_reg
        c_rp.alignment = al_center_nowrap
        c_rp.border = cr_border
        c_rp.number_format = "0.0%"

    # Right summary strip (F:N): CLASS AVERAGE key metrics
    avg_strip_row = cnt_start_row + 7
    ws.merge_cells(start_row=avg_strip_row, start_column=6, end_row=avg_strip_row, end_column=14)
    ws.cell(row=avg_strip_row, column=6, value="CLASS AVERAGE")
    _style_cr_range(avg_strip_row, 6, avg_strip_row, 14, fill=cr_hdr_fill, font=cr_f_bold, align=al_center_nowrap, border=cr_border)

    avg_metric_specs = [
        (6, 7, "MG Avg", f'=IFERROR(AVERAGE({mg_let}18:{mg_let}{last_student_row}),"")' if mg_let else ""),
        (8, 9, "FG Avg", f'=IFERROR(AVERAGE({fg_let}18:{fg_let}{last_student_row}),"")' if fg_let else (f'=IFERROR(AVERAGE({prj_let}18:{prj_let}{last_student_row}),"")' if prj_let else "")),
        (10, 11, "AFG Avg", f'=IFERROR(AVERAGE({afg_let}18:{afg_let}{last_student_row}),"")'),
        (12, 14, "AFG Rounded Avg", f'=IFERROR(AVERAGE({afg_rnd_let}18:{afg_rnd_let}{last_student_row}),"")'),
    ]
    for c_s, c_e, m_lbl, m_formula in avg_metric_specs:
        ws.merge_cells(start_row=avg_strip_row + 1, start_column=c_s, end_row=avg_strip_row + 1, end_column=c_e)
        ws.cell(row=avg_strip_row + 1, column=c_s, value=m_lbl)
        _style_cr_range(avg_strip_row + 1, c_s, avg_strip_row + 1, c_e, fill=cr_hdr_fill, font=cr_f_bold, align=al_center_nowrap, border=cr_border)

        ws.merge_cells(start_row=avg_strip_row + 2, start_column=c_s, end_row=avg_strip_row + 2, end_column=c_e)
        c_mv = ws.cell(row=avg_strip_row + 2, column=c_s, value=m_formula)
        _style_cr_range(avg_strip_row + 2, c_s, avg_strip_row + 2, c_e, fill=cr_no_fill, font=cr_f_bold, align=al_center_nowrap, border=cr_border)
        c_mv.number_format = "0.00"

    # CO Assessment Tool Table (Linked to Program Graduate Outcome & Performance Indicator)
    min_co_tool_row = max(tot_cnt_row + 3, avg_strip_row + 4)
    co_tool_row = max(min_co_tool_row, side_panel_end_row + 2) if rpt_col <= 30 else min_co_tool_row
    ws.merge_cells(start_row=co_tool_row, start_column=1, end_row=co_tool_row, end_column=30)
    ws.cell(row=co_tool_row, column=1, value="CO Assessment Tool")
    _style_cr_range(co_tool_row, 1, co_tool_row, 30, fill=cr_hdr_fill, font=cr_f_cqi_hdr, align=al_center)

    co_hdr_row = co_tool_row + 1
    # Merge layout matching samples/class record.xlsx:
    # A: CO# | B..C: Course Outcome | D..H: Graduate Outcome | I..N: Performance Indicator |
    # O..R: Degree (from CO) | S..V: CO Achievement | W..Z: Target (% of Students achieving CLO) | AA..AD: Remarks
    co_tool_spans = [
        (1, 1, "CO#"),
        (2, 3, "Course Outcome"),
        (4, 8, "Graduate Outcome"),
        (9, 14, "Performance Indicator"),
        (15, 18, "Degree (from CO)"),
        (19, 22, "CO Achievement"),
        (23, 26, "Target (% of Students achieving CLO)"),
        (27, 30, "Remarks"),
    ]
    for c_start, c_end, h_lbl in co_tool_spans:
        if c_end > c_start:
            ws.merge_cells(start_row=co_hdr_row, start_column=c_start, end_row=co_hdr_row, end_column=c_end)
        ws.cell(row=co_hdr_row, column=c_start, value=h_lbl)
        _style_cr_range(co_hdr_row, c_start, co_hdr_row, c_end, fill=cr_hdr_fill, font=cr_f_bold, align=al_center)

    for idx_co, co in enumerate(outcomes, start=1):
        r_co = co_hdr_row + idx_co
        for c_start, c_end, _ in co_tool_spans:
            if c_end > c_start:
                ws.merge_cells(start_row=r_co, start_column=c_start, end_row=r_co, end_column=c_end)

        deg_dec = co.target_score_pct / 100.0 if co.target_score_pct > 1.0 else co.target_score_pct
        tgt_dec = co.target_class_pass_pct / 100.0 if co.target_class_pass_pct > 1.0 else co.target_class_pass_pct
        clo_f_let = clo_final_col_letters.get(co.co_id, "AH")

        ws.cell(row=r_co, column=1, value=co.co_id).alignment = al_center
        ws.cell(row=r_co, column=1).font = cr_f_reg
        ws.cell(row=r_co, column=2, value=co.description).alignment = al_center
        ws.cell(row=r_co, column=2).font = cr_f_reg
        ws.cell(row=r_co, column=4, value=co.graduate_outcome_desc).alignment = al_center
        ws.cell(row=r_co, column=4).font = cr_f_reg
        ws.cell(row=r_co, column=9, value=co.performance_indicator).alignment = al_center
        ws.cell(row=r_co, column=9).font = cr_f_reg

        c_deg = ws.cell(row=r_co, column=15, value=deg_dec)
        c_deg.alignment = al_center
        c_deg.font = cr_f_reg
        c_deg.number_format = "0%"

        # Exact formula from Math 211.xlsm: =COUNTIF($AH$18:$AH$59, ">= 75")/N
        c_ach = ws.cell(
            row=r_co,
            column=19,
            value=f'=COUNTIF(${clo_f_let}$18:${clo_f_let}${last_student_row},">= {co.target_score_pct:.0f}")/{num_students}',
        )
        c_ach.alignment = al_center
        c_ach.font = cr_f_reg
        c_ach.number_format = "0.0%"

        c_tgt = ws.cell(row=r_co, column=23, value=tgt_dec)
        c_tgt.alignment = al_center
        c_tgt.font = cr_f_bold
        c_tgt.number_format = "0%"

        c_rem_co = ws.cell(
            row=r_co,
            column=27,
            value=f'=IF($S${r_co}>={tgt_dec:.2f},"PASSED","FAILED")',
        )
        c_rem_co.alignment = al_center
        c_rem_co.font = cr_f_reg

        for ci in range(1, 31):
            ws.cell(row=r_co, column=ci).border = cr_border
        ws.row_dimensions[r_co].height = 70.05

    # =========================================================================
    # PORTION 4: CONTINUOUS QUALITY IMPROVEMENT (CQI) EVALUATION & ACTION PLAN
    # (Matching Rows 79..155 in samples/class record.xlsx)
    # =========================================================================
    cqi_start_row = co_hdr_row + len(outcomes) + 3
    cqi_meta_rows = [
        ("Course:", f"{course_code_val} - {course_title_val.upper()}"),
        ("Instructor:", faculty_name_val.upper()),
        ("Academic Year/Semester:", semester_ay_val.upper()),
        ("Date of Evaluation:", "=TODAY()"),
    ]
    for idx_m, (m_lbl, m_val) in enumerate(cqi_meta_rows):
        rm = cqi_start_row + idx_m
        ws.cell(row=rm, column=1, value=m_lbl).font = cr_f_cqi_hdr
        cm_v = ws.cell(row=rm, column=3, value=m_val)
        cm_v.font = cr_f_cqi_hdr
        if m_val == "=TODAY()":
            cm_v.number_format = "m/dd/yyyy"

    purp_row = cqi_start_row + 5
    ws.merge_cells(start_row=purp_row, start_column=1, end_row=purp_row + 1, end_column=26)
    c_purp = ws.cell(
        row=purp_row,
        column=1,
        value=(
            "PURPOSE: This evaluation tool is designed to help you systematically assess factors influencing "
            "your course delivery during the past academic period. Your insights will inform the Continuous "
            "Quality Improvement (CQI) process, allowing us to enhance teaching and learning effectiveness "
            "in our engineering programs."
        ),
    )
    c_purp.font = cr_f_cqi_hdr
    c_purp.alignment = al_left

    inst_row = purp_row + 3
    instructions_lines = [
        (1, "INSTRUCTIONS:", cr_f_cqi_hdr),
        (1, "1. Review Each Factor: Go through each indicator/factor listed below.", cr_f_cqi_reg),
        (1, "2. Mark Contribution:", cr_f_cqi_reg),
        (2, "Tick (✓): If the indicator/factor was positively contributory to the course's success, or if it was achieved/well-managed.", cr_f_cqi_reg),
        (2, "Cross (✗): If the indicator/factor was negatively contributory, needs significant improvement, or was not adequately addressed.", cr_f_cqi_reg),
        (1, "3. Add Notes/Remarks: In the 'Notes/Remarks for Improvement' column, provide specific details and elaborations.", cr_f_cqi_reg),
        (1, "4. Overall Reflection: At the end, use the 'Overall Reflection & Action Plan' section to summarize key takeaways and propose initial action steps.", cr_f_cqi_reg),
    ]
    for idx_il, (col_il, txt_il, fnt_il) in enumerate(instructions_lines):
        ws.cell(row=inst_row + idx_il, column=col_il, value=txt_il).font = fnt_il

    cqi_tbl_hdr_row = inst_row + len(instructions_lines) + 1
    cqi_spans = [
        (1, 2, "Category"),
        (3, 3, "Indicator/Factor"),
        (4, 7, "Mark (✓ or ✗)"),
        (8, 26, "Notes/Remarks for Improvement"),
    ]
    for c_start, c_end, h_lbl in cqi_spans:
        if c_end > c_start:
            ws.merge_cells(start_row=cqi_tbl_hdr_row, start_column=c_start, end_row=cqi_tbl_hdr_row, end_column=c_end)
        ws.cell(row=cqi_tbl_hdr_row, column=c_start, value=h_lbl)
        _style_cr_range(cqi_tbl_hdr_row, c_start, cqi_tbl_hdr_row, c_end, fill=cr_hdr_fill, font=cr_f_cqi_hdr, align=al_center)

    indicators = blueprint.cqi_plan.indicators or get_default_cqi_indicators()
    curr_cqi_r = cqi_tbl_hdr_row + 1
    last_cat_written = ""
    for ind in indicators:
        r_title = curr_cqi_r
        r_sub = curr_cqi_r + 1

        ws.merge_cells(start_row=r_title, start_column=1, end_row=r_sub, end_column=2)
        ws.merge_cells(start_row=r_title, start_column=4, end_row=r_sub, end_column=7)
        ws.merge_cells(start_row=r_title, start_column=8, end_row=r_sub, end_column=26)

        if ind.category != last_cat_written:
            c_cat = ws.cell(row=r_title, column=1, value=ind.category)
            c_cat.font = cr_f_cqi_hdr
            c_cat.alignment = al_left
            last_cat_written = ind.category

        c_t = ws.cell(row=r_title, column=3, value=ind.title)
        c_t.font = cr_f_cqi_reg
        c_t.alignment = al_left

        c_s = ws.cell(row=r_sub, column=3, value=ind.subtitle)
        c_s.font = cr_f_cqi_reg
        c_s.alignment = al_left

        c_mk = ws.cell(row=r_title, column=4, value=ind.mark)
        c_mk.font = cr_f_cqi_reg
        c_mk.alignment = al_center

        c_rm = ws.cell(row=r_title, column=8, value=ind.remarks)
        c_rm.font = cr_f_cqi_reg
        c_rm.alignment = al_left

        for rr in (r_title, r_sub):
            for ci in range(1, 27):
                ws.cell(row=rr, column=ci).border = cr_border

        curr_cqi_r += 2

    # OVERALL REFLECTION AND ACTION PLAN (Rows 143-155 in samples/class record.xlsx)
    refl_row = curr_cqi_r + 2
    ws.cell(row=refl_row, column=1, value="OVERALL REFLECTION AND ACTION PLAN").font = cr_f_cqi_hdr

    refl_hdr_row = refl_row + 1
    refl_val_row = refl_row + 2
    refl_spans = [
        (1, 2, "Key Strengths:", blueprint.cqi_plan.key_strengths),
        (3, 3, "Main Areas for Improvement:", blueprint.cqi_plan.areas_for_improvement),
        (4, 26, "Action Plan:", blueprint.cqi_plan.action_plan),
    ]
    for c_start, c_end, h_lbl, v_txt in refl_spans:
        if c_end > c_start:
            ws.merge_cells(start_row=refl_hdr_row, start_column=c_start, end_row=refl_hdr_row, end_column=c_end)
            ws.merge_cells(start_row=refl_val_row, start_column=c_start, end_row=refl_val_row, end_column=c_end)
        ws.cell(row=refl_hdr_row, column=c_start, value=h_lbl)
        _style_cr_range(refl_hdr_row, c_start, refl_hdr_row, c_end, fill=cr_hdr_fill, font=cr_f_cqi_hdr, align=al_left)

        ws.cell(row=refl_val_row, column=c_start, value=v_txt)
        _style_cr_range(refl_val_row, c_start, refl_val_row, c_end, fill=cr_no_fill, font=cr_f_reg, align=al_left)
    ws.row_dimensions[refl_val_row].height = 65

    ws.column_dimensions["A"].width = 2.5546875
    ws.column_dimensions["B"].width = 8.5546875
    ws.column_dimensions["C"].width = 26.21875
    ws.freeze_panes = "D17"

    # =========================================================================
    # SHEET 3: CLO & CQI REPORT (Clean Print-Ready View + OBE Attainment Chart)
    # =========================================================================
    ws_rep = wb.create_sheet(title="CLO & CQI Report")
    ws_rep.views.sheetView[0].showGridLines = True

    ws_rep.merge_cells("A1:H1")
    ws_rep["A1"] = f"{university_val.upper()} — {college_val}"
    ws_rep["A1"].fill = maroon_fill
    ws_rep["A1"].font = f_white_bold
    ws_rep["A1"].alignment = al_center
    ws_rep.row_dimensions[1].height = 24

    ws_rep.merge_cells("A2:H2")
    ws_rep["A2"] = f"COURSE LEARNING OUTCOME (CLO) ASSESSMENT REPORT & CQI PLAN — {course_code_val}: {course_title_val.upper()}"
    ws_rep["A2"].fill = navy_fill
    ws_rep["A2"].font = f_white_bold
    ws_rep["A2"].alignment = al_center
    ws_rep.row_dimensions[2].height = 22

    ws_rep.merge_cells("A3:H3")
    ws_rep["A3"] = f"Faculty: {faculty_name_val}   |   Section: {section_val}   |   {semester_ay_val}   |   Program: {program_name_val or program_code_val}"
    ws_rep["A3"].fill = slate_fill
    ws_rep["A3"].font = f_white_sm
    ws_rep["A3"].alignment = al_center

    ws_rep.merge_cells("A4:H4")
    ws_rep["A4"] = f"Program Head: {program_head_val}   |   College Dean: {dean_display_val}"
    ws_rep["A4"].fill = slate_fill
    ws_rep["A4"].font = f_white_sm
    ws_rep["A4"].alignment = al_center

    # Section A: CO Assessment Tool Table (linked directly to Sheet 2)
    ws_rep["A6"] = "I. COURSE OUTCOME (CLO) ASSESSMENT TOOL (Linked to PGO & Performance Indicators)"
    ws_rep["A6"].font = f_title

    rep_co_headers = [
        "CLO#",
        "Course Learning Outcome (CLO)",
        "Program Graduate Outcome (PGO)",
        "Performance Indicator (PI)",
        "Degree Cutoff",
        "Actual Achievement (%)",
        "Target KPI (%)",
        "Remarks",
    ]
    for ci, h_txt in enumerate(rep_co_headers, start=1):
        c = ws_rep.cell(row=7, column=ci, value=h_txt)
        c.fill = maroon_fill
        c.font = f_white_sm
        c.alignment = al_center
        c.border = b_hdr

    for idx_co, co in enumerate(outcomes, start=1):
        r_rep = 7 + idx_co
        src_r = co_hdr_row + idx_co
        ws_rep.cell(row=r_rep, column=1, value=co.co_id).alignment = al_center
        ws_rep.cell(row=r_rep, column=1).font = f_bold
        ws_rep.cell(row=r_rep, column=2, value=co.description).alignment = al_left
        ws_rep.cell(row=r_rep, column=2).font = f_reg
        ws_rep.cell(row=r_rep, column=3, value=co.graduate_outcome_desc).alignment = al_left
        ws_rep.cell(row=r_rep, column=3).font = f_reg
        ws_rep.cell(row=r_rep, column=4, value=co.performance_indicator).alignment = al_left
        ws_rep.cell(row=r_rep, column=4).font = f_reg

        c_d = ws_rep.cell(row=r_rep, column=5, value=float(co.target_score_pct))
        c_d.alignment = al_center
        c_d.font = f_bold
        c_d.number_format = '0"%"'

        # Link Actual Achievement (%) from Sheet 2 CO Assessment Tool
        c_a = ws_rep.cell(row=r_rep, column=6, value=f"='{safe_sheet_title}'!S{src_r}*100")
        c_a.alignment = al_center
        c_a.font = f_formula
        c_a.number_format = "0.0"

        c_t = ws_rep.cell(row=r_rep, column=7, value=float(co.target_class_pass_pct))
        c_t.alignment = al_center
        c_t.font = f_bold
        c_t.number_format = "0.0"

        c_r = ws_rep.cell(row=r_rep, column=8, value=f"='{safe_sheet_title}'!AA{src_r}")
        c_r.alignment = al_center
        c_r.font = f_bold

        for ci in range(1, 9):
            ws_rep.cell(row=r_rep, column=ci).border = b_grid
        ws_rep.row_dimensions[r_rep].height = 38

    last_rep_co_row = 7 + len(outcomes)
    ws_rep.conditional_formatting.add(
        f"H8:H{last_rep_co_row}",
        CellIsRule(operator="equal", formula=['"PASSED"'], fill=pass_fill, font=f_pass),
    )
    ws_rep.conditional_formatting.add(
        f"H8:H{last_rep_co_row}",
        CellIsRule(operator="equal", formula=['"FAILED"'], fill=fail_fill, font=f_fail),
    )

    # Section B: Continuous Quality Improvement (CQI) Plan Summary Table
    cqi_rep_start = last_rep_co_row + 3
    ws_rep.cell(row=cqi_rep_start, column=1, value="II. CONTINUOUS QUALITY IMPROVEMENT (CQI) REFLECTION & ACTION PLAN").font = f_title

    cqi_box_rows = [
        ("Key Strengths", blueprint.cqi_plan.key_strengths),
        ("Main Areas for Improvement", blueprint.cqi_plan.areas_for_improvement),
        ("CQI Action Plan", blueprint.cqi_plan.action_plan),
    ]
    for idx_b, (b_lbl, b_val) in enumerate(cqi_box_rows, start=1):
        rb = cqi_rep_start + idx_b
        ws_rep.merge_cells(start_row=rb, start_column=1, end_row=rb, end_column=2)
        ws_rep.merge_cells(start_row=rb, start_column=3, end_row=rb, end_column=8)
        cl = ws_rep.cell(row=rb, column=1, value=b_lbl)
        cl.fill = soft_gray_fill
        cl.font = f_bold
        cl.alignment = al_left
        cv = ws_rep.cell(row=rb, column=3, value=b_val)
        cv.font = f_reg
        cv.alignment = al_left
        for ci in range(1, 9):
            ws_rep.cell(row=rb, column=ci).border = b_grid
        ws_rep.row_dimensions[rb].height = 48

    # Section C: Class Grade Outcome Summary (linked to Sheet 2 B..D summary cells)
    grade_rep_start = cqi_rep_start + 5
    ws_rep.cell(row=grade_rep_start, column=1, value="III. CLASS GRADE OUTCOME SUMMARY").font = f_title
    for ci, h_txt in enumerate(["Status", "No. of Students", "Percentage"], start=1):
        c_gh = ws_rep.cell(row=grade_rep_start + 1, column=ci, value=h_txt)
        c_gh.fill = maroon_fill
        c_gh.font = f_white_sm
        c_gh.alignment = al_center
        c_gh.border = b_hdr

    summary_rep_labels = ["Passed", "Failed", "Dropped", "Incomplete", "TOTAL"]
    for idx_s, rep_lbl in enumerate(summary_rep_labels):
        src_r = cnt_start_row + idx_s
        r_g = grade_rep_start + 2 + idx_s
        is_tot = idx_s == 4
        c_st = ws_rep.cell(row=r_g, column=1, value=rep_lbl)
        c_ct = ws_rep.cell(row=r_g, column=2, value=f"='{safe_sheet_title}'!B{src_r}")
        c_pc = ws_rep.cell(row=r_g, column=3, value=f"='{safe_sheet_title}'!D{src_r}")
        c_st.font = f_bold if is_tot else f_reg
        c_st.alignment = al_left
        c_ct.font = f_bold
        c_ct.alignment = al_center
        c_ct.number_format = "0"
        c_pc.font = f_bold if is_tot else f_reg
        c_pc.alignment = al_center
        c_pc.number_format = "0.0%"
        for ci in range(1, 4):
            ws_rep.cell(row=r_g, column=ci).border = b_grid
            if is_tot:
                ws_rep.cell(row=r_g, column=ci).fill = soft_gray_fill

    # Add OBE CLO Attainment Bar Chart
    if outcomes:
        chart = BarChart()
        chart.type = "col"
        chart.style = 10
        chart.title = f"CLO Attainment vs Target KPI ({course_code_val})"
        chart.y_axis.title = "Percentage of Students (%)"
        chart.x_axis.title = "Course Learning Outcome"
        chart.y_axis.scaling.min = 0
        chart.y_axis.scaling.max = 100
        d_ref = Reference(ws_rep, min_col=6, min_row=7, max_col=7, max_row=last_rep_co_row)
        c_ref = Reference(ws_rep, min_col=1, min_row=8, max_row=last_rep_co_row)
        chart.add_data(d_ref, titles_from_data=True)
        chart.set_categories(c_ref)
        chart.width = 16
        chart.height = 9
        ws_rep.add_chart(chart, f"A{grade_rep_start + 8}")

    for c_let, w in [("A", 10), ("B", 38), ("C", 34), ("D", 34), ("E", 14), ("F", 18), ("G", 15), ("H", 14)]:
        ws_rep.column_dimensions[c_let].width = w

    wb.active = 1

    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return out.getvalue()
