import copy
import datetime
import io
import json
import math
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.drawing.image import Image as XLImage
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, TwoCellAnchor
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Color, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

import time_utils
from models import (
    AssessmentItem,
    SyllabusBlueprint,
    build_transmutation_table,
    normalize_student_special_status,
)


_ILLEGAL_XML_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_FORMULA_PREFIX_CHARS = ("=", "+", "-", "@")
_NOTHING_FOLLOWS_TEXT = "---nothing follows---"


def _safe_excel_text(val: Any, escape_formula: bool = True) -> str:
    """
    Sanitizes untrusted text for safe Excel cell serialization:
    - None -> ""
    - dict/list/tuple/set -> clean string fallback
    - timezone-aware datetime -> naive formatted string
    - strips illegal XML 1.0 control characters ([\\x00-\\x08\\x0b\\x0c\\x0e-\\x1f])
    - when escape_formula=True, prefixes values starting with =, +, -, @
      (except the deliberate "---nothing follows---" marker) with a leading "'"
      to prevent formula injection or Excel repair prompts.
    """
    if val is None:
        return ""
    if isinstance(val, datetime.datetime):
        if val.tzinfo is not None:
            s = val.replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")
        else:
            s = val.strftime("%Y-%m-%d %H:%M:%S")
    elif isinstance(val, datetime.date):
        s = val.isoformat()
    elif isinstance(val, dict):
        try:
            s = json.dumps(val, ensure_ascii=False, default=str)
        except Exception:
            s = str(val)
    elif isinstance(val, (list, tuple, set)):
        parts = [
            _safe_excel_text(item, escape_formula=False).strip()
            for item in val
            if item is not None
        ]
        s = ", ".join(p for p in parts if p)
    elif isinstance(val, float) and not math.isfinite(val):
        return ""
    else:
        s = str(val)

    s = _ILLEGAL_XML_RE.sub("", s)

    if escape_formula and s != _NOTHING_FOLLOWS_TEXT:
        stripped = s.lstrip()
        if stripped and stripped != _NOTHING_FOLLOWS_TEXT and stripped.startswith(_FORMULA_PREFIX_CHARS):
            s = "'" + s
    return s


def resolve_class_record_template_path() -> str:
    """
    Resolves the read-only institutional Class Record template path relative to this module,
    supporting both 'Samples/class record.xlsx' and 'samples/class record.xlsx' on case-sensitive
    filesystems. Never writes to the returned path.
    """
    base_dir = Path(__file__).resolve().parent
    candidates = [
        base_dir / "Samples" / "class record.xlsx",
        base_dir / "samples" / "class record.xlsx",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    raise FileNotFoundError(
        "Class record template not found. Checked: " + ", ".join(str(p) for p in candidates)
    )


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
    Formats 'CLOs and corresponding points' using explicit per-CLO points:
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
    if val is None or isinstance(val, (bool, dict, list, tuple, set)):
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


def _safe_sheet_name(course_code: str, section: str) -> str:
    code_clean = _safe_excel_text(course_code or "Course", escape_formula=False).strip() or "Course"
    sec_clean = _safe_excel_text(section or "Section", escape_formula=False).strip() or "Section"
    raw = f"{code_clean}_{sec_clean}"
    cleaned = re.sub(r"[\\/*?:\[\]]", "_", raw).strip("'")
    return (cleaned or "Class_Record")[:31]


def _parse_numeric_units(raw_units: Any, meta: Any = None):
    """Extracts numeric credit units (e.g. '3.0 Units – Lecture' -> 3) when available."""
    if isinstance(raw_units, (int, float)) and not isinstance(raw_units, bool):
        f = float(raw_units)
        if not math.isnan(f) and not math.isinf(f):
            return int(round(f)) if abs(f - round(f)) < 1e-6 else f
    s = str(raw_units or "").strip()
    if s:
        m = re.search(r"\d+(?:\.\d+)?", s)
        if m:
            f = float(m.group(0))
            return int(round(f)) if abs(f - round(f)) < 1e-6 else f
    if meta is not None:
        lec = float(getattr(meta, "lecture_units", 0.0) or 0.0)
        lab = float(getattr(meta, "lab_units", 0.0) or 0.0)
        tot = lec + lab
        if tot > 0:
            return int(round(tot)) if abs(tot - round(tot)) < 1e-6 else round(tot, 2)
    return s


def _valid_argb_hex(raw_rgb: Any) -> Optional[str]:
    """Returns normalized 8-char uppercase ARGB hex if valid, else None."""
    if not isinstance(raw_rgb, str):
        return None
    s = raw_rgb.strip().upper()
    if len(s) == 6 and all(ch in "0123456789ABCDEF" for ch in s):
        return "FF" + s
    if len(s) == 8 and all(ch in "0123456789ABCDEF" for ch in s):
        return s
    return None


def _normalize_color_to_rgb(color_obj: Any, default_rgb: str = "FF000000", *, fallback_on_indexed: bool = True) -> Color:
    """Normalizes theme/auto/indexed colors to explicit ARGB Color objects."""
    if color_obj is None:
        return Color(rgb=default_rgb)
    ctype = getattr(color_obj, "type", None)
    if ctype == "rgb":
        rgb = _valid_argb_hex(getattr(color_obj, "rgb", None))
        return Color(rgb=rgb or default_rgb)
    if ctype in ("theme", "auto"):
        return Color(rgb=default_rgb)
    if ctype == "indexed":
        if fallback_on_indexed:
            return Color(rgb=default_rgb)
        rgb = _valid_argb_hex(getattr(color_obj, "rgb", None))
        return Color(rgb=rgb or default_rgb)
    rgb = _valid_argb_hex(getattr(color_obj, "rgb", None))
    return Color(rgb=rgb or default_rgb)


def _normalize_font(raw_font: Any) -> Font:
    """Copies Font cleanly with explicit ARGB color (independent of template theme1.xml)."""
    f = copy.copy(raw_font)
    f.color = _normalize_color_to_rgb(getattr(raw_font, "color", None), default_rgb="FF000000")
    return f


def _normalize_border(raw_border: Any) -> Border:
    """Copies Border cleanly, normalizing any themed/auto/indexed side colors to explicit RGB black."""
    kwargs: Dict[str, Any] = {}
    for side_name in ("left", "right", "top", "bottom", "diagonal"):
        side = getattr(raw_border, side_name, None)
        if side is not None and getattr(side, "style", None):
            norm_color = _normalize_color_to_rgb(getattr(side, "color", None), default_rgb="FF000000")
            kwargs[side_name] = Side(border_style=side.style, color=norm_color)
        else:
            kwargs[side_name] = Side(border_style=None)
    for flag in ("diagonalUp", "diagonalDown", "outline"):
        if getattr(raw_border, flag, None) is not None:
            kwargs[flag] = getattr(raw_border, flag)
    return Border(**kwargs)


def _normalize_fill(raw_fill: Any) -> PatternFill:
    """Copies Fill cleanly, ensuring solid fills use explicit ARGB colors."""
    ftype = getattr(raw_fill, "fill_type", None)
    if ftype == "solid":
        fg_src = getattr(raw_fill, "fgColor", None) or getattr(raw_fill, "start_color", None)
        bg_src = getattr(raw_fill, "bgColor", None) or getattr(raw_fill, "end_color", None)
        fg_col = _normalize_color_to_rgb(fg_src, default_rgb="FFC0C0C0")
        bg_type = getattr(bg_src, "type", None) if bg_src is not None else None
        if bg_type == "rgb" and _valid_argb_hex(getattr(bg_src, "rgb", None)):
            bg_col = _normalize_color_to_rgb(bg_src, default_rgb=fg_col.rgb)
        else:
            bg_col = Color(rgb=fg_col.rgb)
        return PatternFill(fill_type="solid", start_color=fg_col, end_color=bg_col)
    if not ftype:
        return PatternFill(fill_type=None)
    return copy.copy(raw_fill)


def _capture_style(cell) -> Dict[str, Any]:
    return {
        "font": _normalize_font(cell.font),
        "fill": _normalize_fill(cell.fill),
        "border": _normalize_border(cell.border),
        "alignment": copy.copy(cell.alignment),
        "number_format": cell.number_format,
    }


def _apply_style(
    cell,
    proto: Dict[str, Any],
    *,
    font=None,
    fill=None,
    border=None,
    alignment=None,
    number_format: Optional[str] = None,
) -> None:
    cell.font = copy.copy(font if font is not None else proto["font"])
    cell.fill = copy.copy(fill if fill is not None else proto["fill"])
    cell.border = copy.copy(border if border is not None else proto["border"])
    cell.alignment = copy.copy(alignment if alignment is not None else proto["alignment"])
    if number_format is not None:
        cell.number_format = number_format
    else:
        cell.number_format = proto["number_format"]


def _apply_style_range(
    ws,
    r1: int,
    c1: int,
    r2: int,
    c2: int,
    proto: Dict[str, Any],
    *,
    font=None,
    fill=None,
    border=None,
    alignment=None,
    number_format: Optional[str] = None,
) -> None:
    for rr in range(r1, r2 + 1):
        for cc in range(c1, c2 + 1):
            _apply_style(
                ws.cell(row=rr, column=cc),
                proto,
                font=font,
                fill=fill,
                border=border,
                alignment=alignment,
                number_format=number_format,
            )


def _snapshot_template_styles(ws) -> Dict[str, Dict[str, Any]]:
    refs = [
        "A1", "A2", "A3", "A4", "A5", "A6",
        "A7", "C7", "A9", "C9", "A12", "C12", "A13", "A14", "A15", "C15", "A16", "C16",
        "A17", "B17", "C17",
        "D7", "D8", "D9", "D10", "F10", "D12", "D13", "D14", "D15",
        "M8", "M13", "Z8", "Z13", "AA8", "AA13", "AB8",
        "AC7", "AC15",
        "AJ7", "AK7", "AK8",
        "A18", "B18", "C18", "D18", "F18", "M18", "Z18", "AA18", "AB18", "AC18", "AG18",
        "C49", "A51", "C51", "F51", "L51", "R51",
        "C52", "F52", "L52", "R52",
        "B55", "C55", "B59", "C59",
    ]
    return {ref: _capture_style(ws[ref]) for ref in refs}


def _is_formative_category(cat) -> bool:
    """Returns True if an assessment category represents Formative Assessment (FA)."""
    atype = str(getattr(cat, "assessment_type", "") or "").strip().upper()
    acode = str(getattr(cat, "assessment_code", "") or "").strip().upper()
    cname = str(getattr(cat, "name", "") or "").strip().upper()
    if atype in ("FA", "FORMATIVE") or atype.startswith("FORMATIVE"):
        return True
    if acode.startswith("FA"):
        return True
    if not atype and "FORMATIVE" in cname:
        return True
    return False


def _norm_person_name_for_match(name: Any) -> str:
    """Normalizes a person's name for case/honorific/punctuation-insensitive matching."""
    s = str(name or "").strip()
    if not s:
        return ""
    try:
        import academic_db
        s = academic_db.remove_honorific(s)
    except Exception:
        s = re.sub(r"^(?:engr\.?|dr\.?|prof\.?|hon\.?|mr\.?|ms\.?|mrs\.?|atty\.?|arch\.?)\s+", "", s, flags=re.I)
    s = re.sub(r"[.,]", " ", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def _norm_prog_codes_set(raw_prog: Any) -> set:
    """Expands a program code string or sequence into comparable upper/stripped tokens."""
    out = set()
    if not raw_prog:
        return out
    items = raw_prog if isinstance(raw_prog, (list, tuple, set)) else re.split(r"[,;/]+", str(raw_prog))
    for item in items:
        p = str(item or "").strip().upper()
        if not p:
            continue
        out.add(p)
        if p.startswith("BS") and len(p) > 2 and p != "BSGEO":
            out.add(p[2:])
        elif p != "BSGEO" and not p.startswith("BS") and p != "*":
            out.add("BS" + p)
    return out


def _extract_user_role_set(u: Dict[str, Any]) -> set:
    """Extracts lowercased role tokens from a user record's role/workflow_roles/roles fields."""
    roles = set()
    if not isinstance(u, dict):
        return roles
    top_role = str(u.get("role") or "").strip().lower()
    if top_role:
        roles.add(top_role)
    for field in ("workflow_roles", "roles"):
        val = u.get(field)
        if isinstance(val, (list, tuple, set)):
            for r in val:
                rc = str(r or "").strip().lower()
                if rc:
                    roles.add(rc)
        elif isinstance(val, str) and val.strip():
            roles.add(val.strip().lower())
    return roles


def _iter_workflow_signatures(wf: Optional[Dict[str, Any]]) -> List[Tuple[str, Dict[str, Any]]]:
    """Yields (role_key_hint, sig_dict) pairs for either list- or dict-shaped workflow signatures."""
    if not isinstance(wf, dict):
        return []
    sigs = wf.get("signatures")
    out: List[Tuple[str, Dict[str, Any]]] = []
    if isinstance(sigs, list):
        for s in sigs:
            if isinstance(s, dict):
                out.append((str(s.get("role_key") or s.get("step") or "").strip().lower(), s))
    elif isinstance(sigs, dict):
        for k, s in sigs.items():
            if isinstance(s, dict):
                out.append((str(k or "").strip().lower(), s))
    return out


def _find_workflow_signature(
    wf: Optional[Dict[str, Any]],
    role_keys: set,
    *,
    require_approval_decision: bool = False,
) -> Optional[Dict[str, Any]]:
    """Finds the latest matching signature dict in a workflow object for any role key in role_keys."""
    rejected_decisions = {"return", "returned", "reject", "rejected", "decline", "declined", "revise"}
    allowed_approval_decisions = {"", "approve", "approved", "endorse", "endorsed", "noted", "reviewed", "sign", "signed", "submit"}
    matches = _iter_workflow_signatures(wf)
    for hint, s in reversed(matches):
        rk = str(s.get("role_key") or "").strip().lower()
        sk = str(s.get("step") or "").strip().lower()
        rn = str(s.get("role") or "").strip().lower().replace(" ", "_")
        if not ({hint, rk, sk, rn} & role_keys):
            continue
        dec = str(s.get("decision") or "").strip().lower()
        if dec in rejected_decisions:
            continue
        if require_approval_decision and dec not in allowed_approval_decisions:
            continue
        return s
    return None


def resolve_class_record_superior_signatory(
    blueprint,
    doc: Optional[Dict[str, Any]] = None,
    cr_workflow: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Resolves the instructor tier, single immediate superior signatory, and strict
    workflow approval gating for both Sheet 1 (Class Record) and Sheet 2
    (CLO Evaluation FM-USeP-MID-10) purely from authoritative server-side user
    records and workflow state. Never trusts client-supplied role strings.
    """
    doc_dict = dict(doc) if isinstance(doc, dict) else {}
    if not doc_dict.get("id") and doc_dict.get("course_id"):
        doc_dict["id"] = doc_dict["course_id"]
    elif not doc_dict.get("course_id") and doc_dict.get("id"):
        doc_dict["course_id"] = doc_dict["id"]
    doc_bp = doc_dict.get("blueprint") if isinstance(doc_dict.get("blueprint"), dict) else {}
    doc_meta = doc_bp.get("metadata") if isinstance(doc_bp.get("metadata"), dict) else {}

    if isinstance(blueprint, dict):
        bp_meta = blueprint.get("metadata") if isinstance(blueprint.get("metadata"), dict) else {}
        bp_cr_wf = blueprint.get("_class_record_workflow")
    else:
        bp_meta = getattr(blueprint, "metadata", None)
        bp_cr_wf = getattr(blueprint, "_class_record_workflow", None)

    def _meta_val(*keys: str, default: str = "") -> str:
        for k in keys:
            if isinstance(bp_meta, dict):
                v = bp_meta.get(k)
            elif bp_meta is not None:
                v = getattr(bp_meta, k, None)
            else:
                v = None
            if v is not None and str(v).strip():
                return str(v).strip()
        for k in keys:
            v = doc_meta.get(k) if isinstance(doc_meta, dict) else None
            if v is not None and str(v).strip():
                return str(v).strip()
        for k in keys:
            v = doc_dict.get(k)
            if v is not None and str(v).strip():
                return str(v).strip()
        return default

    active_cr_wf = (
        cr_workflow
        if isinstance(cr_workflow, dict)
        else (
            doc_dict.get("class_record_workflow")
            if isinstance(doc_dict.get("class_record_workflow"), dict)
            else (bp_cr_wf if isinstance(bp_cr_wf, dict) else {})
        )
    )
    clo_wf = doc_dict.get("clo_report_workflow") if isinstance(doc_dict.get("clo_report_workflow"), dict) else {}

    faculty_name_raw = _meta_val("faculty_name")
    faculty_rank_raw = _meta_val("faculty_rank", "academic_rank", "rank")
    program_code_raw = _meta_val("program_code", "program")
    meta_ph_name = _meta_val("program_head", "program_head_name")
    meta_dean_name = _meta_val("dean_name")
    course_prog_set = _norm_prog_codes_set(program_code_raw)
    if not course_prog_set and isinstance(bp_meta, dict) and isinstance(bp_meta.get("programs"), list):
        course_prog_set = _norm_prog_codes_set(bp_meta.get("programs"))
    elif not course_prog_set and bp_meta is not None and not isinstance(bp_meta, dict):
        progs_attr = getattr(bp_meta, "programs", None)
        if isinstance(progs_attr, list):
            course_prog_set = _norm_prog_codes_set(progs_attr)

    # Load authoritative users dictionary (never trust client-supplied role strings)
    users: Dict[str, Any] = {}
    legacy_aliases: Dict[str, str] = {}
    try:
        import auth
        loaded = auth._load_users()
        if isinstance(loaded, dict):
            users = loaded
        legacy_aliases = dict(getattr(auth, "LEGACY_USERNAME_ALIASES", {}) or {})
    except Exception:
        users = {}

    def _find_user_by_identifier(identifier: Any) -> Optional[Dict[str, Any]]:
        ident = str(identifier or "").strip()
        if not ident or not users:
            return None
        ident_low = ident.lower()
        aliased = legacy_aliases.get(ident_low, ident_low)
        for cand in (ident, ident_low, aliased):
            u = users.get(cand)
            if isinstance(u, dict):
                return u
        for uname, u in users.items():
            if not isinstance(u, dict):
                continue
            un_low = str(uname).strip().lower()
            em_low = str(u.get("email") or "").strip().lower()
            if un_low in (ident_low, aliased) or (em_low and em_low == ident_low):
                return u
        return None

    # Match instructor: (a) owner, (b) submitted_by / created_by, (c) normalized full_name
    instructor_user: Optional[Dict[str, Any]] = None
    for id_cand in (
        doc_dict.get("owner"),
        active_cr_wf.get("submitted_by"),
        doc_dict.get("created_by"),
    ):
        instructor_user = _find_user_by_identifier(id_cand)
        if instructor_user is not None:
            break

    if instructor_user is None and faculty_name_raw and users:
        target_norm = _norm_person_name_for_match(faculty_name_raw)
        if target_norm:
            for u in users.values():
                if not isinstance(u, dict):
                    continue
                if _norm_person_name_for_match(u.get("full_name")) == target_norm:
                    instructor_user = u
                    break

    # Strict role precedence (admin accounts default to ordinary_faculty tier)
    instructor_tier = "ordinary_faculty"
    if isinstance(instructor_user, dict):
        top_role = str(instructor_user.get("role") or "").strip().lower()
        if top_role != "admin":
            u_roles = _extract_user_role_set(instructor_user)
            if "dean" in u_roles:
                instructor_tier = "dean"
            elif "associate_dean" in u_roles:
                instructor_tier = "associate_dean"
            elif "program_head" in u_roles:
                instructor_tier = "program_head"
            else:
                instructor_tier = "ordinary_faculty"

    def _find_superior_name_from_users(role_key: str, match_program: bool = False) -> str:
        fallback_name = ""
        for uname, u in users.items():
            if not isinstance(u, dict):
                continue
            if str(u.get("role") or "").strip().lower() == "admin":
                continue
            if str(uname).strip().lower() == "admin":
                continue
            u_roles = _extract_user_role_set(u)
            if role_key not in u_roles:
                continue
            full_nm = str(u.get("full_name") or "").strip()
            if not full_nm:
                continue
            if not match_program:
                return full_nm
            u_progs = u.get("program_codes") or []
            u_prog_set = _norm_prog_codes_set(u_progs)
            if course_prog_set and (course_prog_set & u_prog_set):
                return full_nm
            if "*" in u_prog_set or not u_prog_set:
                if not fallback_name:
                    fallback_name = full_nm
        return fallback_name

    # Resolve single immediate superior
    if instructor_tier == "dean":
        superior_role_key = "vpaa"
        superior_title = "Vice President for Academic Affairs"
        superior_name = ""
    elif instructor_tier == "associate_dean":
        superior_role_key = "dean"
        superior_title = "Dean, College of Engineering"
        superior_name = _find_superior_name_from_users("dean", match_program=False)
        if not superior_name:
            try:
                import academic_db
                d_info = academic_db.get_dean()
                if isinstance(d_info, dict):
                    superior_name = str(d_info.get("name") or "").strip()
            except Exception:
                pass
        if not superior_name:
            superior_name = meta_dean_name
    elif instructor_tier == "program_head":
        superior_role_key = "associate_dean"
        superior_title = "Associate Dean, College of Engineering"
        superior_name = _find_superior_name_from_users("associate_dean", match_program=False)
    else:
        superior_role_key = "program_head"
        superior_title = "Program Head"
        superior_name = _find_superior_name_from_users("program_head", match_program=True)
        if not superior_name and program_code_raw:
            try:
                import academic_db
                for cand_code in sorted(course_prog_set) or [program_code_raw]:
                    ph_db = str(academic_db.get_program_head(cand_code) or "").strip()
                    if ph_db:
                        superior_name = ph_db
                        break
            except Exception:
                pass
        if not superior_name:
            superior_name = meta_ph_name

    # Faculty signature / date on Sheet 1 (and reuse for Sheet 2)
    cr_status = str(active_cr_wf.get("status") or "").strip().lower()
    cr_active_chain = cr_status in {
        "for_program_head",
        "for_associate_dean",
        "for_qa_countersign",
        "for_dean_approval",
        "finalized",
        "approved",
        "endorsed",
        "reviewed",
        "noted",
    }
    fac_cr_sig = _find_workflow_signature(active_cr_wf, {"faculty", "faculty_submission"})
    fac_clo_sig = _find_workflow_signature(clo_wf, {"faculty", "faculty_submission"})
    fac_sig_data = str(
        (fac_clo_sig or {}).get("signature_data")
        or (fac_cr_sig or {}).get("signature_data")
        or ""
    ).strip()

    faculty_date_str = ""
    if cr_active_chain:
        fac_ts = (
            str((fac_cr_sig or {}).get("signed_at") or "").strip()
            or str(active_cr_wf.get("submitted_at") or "").strip()
        )
        faculty_date_str = time_utils.format_pst(fac_ts, "%m-%d-%y") if fac_ts else ""

    faculty_display_name = (
        faculty_name_raw
        or (str(instructor_user.get("full_name") or "").strip() if isinstance(instructor_user, dict) else "")
        or str((fac_cr_sig or {}).get("name") or (fac_cr_sig or {}).get("full_name") or "").strip()
        or str((fac_clo_sig or {}).get("name") or (fac_clo_sig or {}).get("full_name") or "").strip()
    )
    faculty_role = f"Faculty ({faculty_rank_raw})" if faculty_rank_raw else "Faculty"

    # Sheet 1 superior approval gating (strictly gated on active_cr_wf)
    sup_cr_sig = _find_workflow_signature(
        active_cr_wf,
        {superior_role_key},
        require_approval_decision=True,
    )
    cr_is_finalized = (cr_status in ("finalized", "approved")) or (active_cr_wf.get("is_finalized") is True)
    cr_stage_ok = False
    if superior_role_key in ("program_head", "associate_dean"):
        cr_stage_ok = cr_is_finalized or cr_status in ("for_qa_countersign", "for_dean_approval", "endorsed", "reviewed", "noted")
    elif superior_role_key == "dean":
        cr_stage_ok = cr_is_finalized
    elif superior_role_key == "vpaa":
        cr_stage_ok = cr_is_finalized

    sup_cr_ts = ""
    if sup_cr_sig:
        sup_cr_ts = str(sup_cr_sig.get("signed_at") or sup_cr_sig.get("approved_at") or "").strip()
        if not sup_cr_ts and superior_role_key == "dean" and cr_is_finalized:
            sup_cr_ts = str(active_cr_wf.get("finalized_at") or "").strip()

    is_approved = bool(cr_stage_ok and sup_cr_sig is not None and sup_cr_ts)
    date_str = time_utils.format_pst(sup_cr_ts, "%m-%d-%y") if is_approved else ""
    sig_data = str(sup_cr_sig.get("signature_data") or "").strip() if (is_approved and sup_cr_sig) else ""

    # Sheet 2 CLO report approval gating (strictly gated on clo_report_workflow)
    clo_status = str(clo_wf.get("status") or "").strip().lower()
    clo_stage_ok = (
        clo_status in ("approved", "finalized", "reviewed", "noted")
        or clo_wf.get("approved") is True
    )
    sup_clo_sig = _find_workflow_signature(
        clo_wf,
        {superior_role_key},
        require_approval_decision=True,
    )
    sup_clo_ts = ""
    if sup_clo_sig:
        sup_clo_ts = str(
            sup_clo_sig.get("signed_at")
            or sup_clo_sig.get("approved_at")
            or clo_wf.get("approved_at")
            or ""
        ).strip()
    clo_is_approved = bool(clo_stage_ok and sup_clo_sig is not None and sup_clo_ts)
    clo_date_str = time_utils.format_pst(sup_clo_ts, "%B %d, %Y") if clo_is_approved else ""
    clo_sig_data = str(sup_clo_sig.get("signature_data") or "").strip() if (clo_is_approved and sup_clo_sig) else ""
    clo_remarks = ""
    if clo_is_approved:
        clo_remarks = str(
            clo_wf.get("remarks")
            or clo_wf.get("approval_remarks")
            or (sup_clo_sig or {}).get("remarks")
            or ""
        ).strip()

    return {
        "instructor_tier": instructor_tier,
        "superior_role_key": superior_role_key,
        "name": superior_name,
        "title": superior_title,
        "is_approved": is_approved,
        "date_str": date_str,
        "sig_data": sig_data,
        "faculty_name": faculty_display_name,
        "faculty_role": faculty_role,
        "faculty_date_str": faculty_date_str,
        "faculty_sig_data": fac_sig_data,
        "clo_is_approved": clo_is_approved,
        "clo_date_str": clo_date_str,
        "clo_sig_data": clo_sig_data,
        "clo_remarks": clo_remarks,
    }


def generate_class_record_workbook(
    bp,
    doc: Optional[Dict[str, Any]] = None,
    cr_workflow: Optional[Dict[str, Any]] = None,
    clo_report_payload: Optional[Dict[str, Any]] = None,
) -> bytes:
    """
    Generates a four-sheet USeP College of Engineering OBE Class Record Excel (.xlsx)
    workbook inside a brand-new clean openpyxl Workbook (zero inherited external links,
    orphaned dxfs/cellXfs, duplicate sheetView selections, or zero DPI metadata):
      - Sheet 1: Class Record (styles/logos/layout snapshotted read-only from
        'samples/class record.xlsx'), with live Excel formulas, transmutation lookup
        table, dynamic footer summaries, and a role-based 2-box signatory block.
      - Sheet 2: 'CLO Report (FM-USeP-MID-10)' linked via cross-sheet formulas
        to Sheet 1 and appended via clo_evaluation_excel_generator.
      - Sheet 3: 'CDIO & IGA Report' appended via class_record_reports_excel.
      - Sheet 4: 'CQI Plan' appended via class_record_reports_excel.
    """
    bp_cr_wf = (
        bp.get("_class_record_workflow")
        if isinstance(bp, dict)
        else getattr(bp, "_class_record_workflow", None)
    )
    if isinstance(bp, dict):
        blueprint = SyllabusBlueprint.from_dict(bp)
    else:
        blueprint = bp

    doc_dict = dict(doc) if isinstance(doc, dict) else {}
    if not doc_dict.get("id") and doc_dict.get("course_id"):
        doc_dict["id"] = doc_dict["course_id"]
    elif not doc_dict.get("course_id") and doc_dict.get("id"):
        doc_dict["course_id"] = doc_dict["id"]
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

    meta = blueprint.metadata
    outcomes = blueprint.course_outcomes or []
    students = blueprint.students or []
    has_real_students = len(students) > 0
    num_students = len(students) if has_real_students else 10

    def _resolve_meta(attr: str, *doc_keys: str, default: str = "") -> str:
        val = getattr(meta, attr, None)
        if val is not None:
            s = _safe_excel_text(val, escape_formula=False).strip()
            if s != "":
                return s
        if isinstance(doc_meta, dict):
            dval = doc_meta.get(attr)
            if dval is not None:
                s = _safe_excel_text(dval, escape_formula=False).strip()
                if s != "":
                    return s
        for dk in doc_keys:
            dval = doc_dict.get(dk)
            if dval is not None:
                s = _safe_excel_text(dval, escape_formula=False).strip()
                if s != "":
                    return s
        return default

    course_code_val = _resolve_meta("course_code", "course_code", default="COURSE")
    course_title_val = _resolve_meta("course_title", "course_title")
    schedule_val = _resolve_meta("schedule", "schedule")
    room_val = _resolve_meta("room", "room")
    section_val = _resolve_meta("section", "section", default="SEC")
    program_name_val = _resolve_meta("program_name", "program_name")
    program_code_val = _resolve_meta("program_code", "program_code")
    program_display_val = program_name_val or program_code_val
    credit_units_raw = _resolve_meta("credit_units", "credit_units", "units")
    credit_units_val = _parse_numeric_units(credit_units_raw, meta)
    semester_ay_val = _resolve_meta("semester_ay", "semester_ay")
    if not semester_ay_val:
        sem_p = str(doc_dict.get("semester") or "").strip()
        ay_p = str(doc_dict.get("academic_year") or "").strip()
        semester_ay_val = " ".join(x for x in (sem_p, ay_p) if x)
    faculty_name_val = _resolve_meta("faculty_name", "faculty_name")
    faculty_rank_val = _resolve_meta("faculty_rank", "faculty_rank", "academic_rank", "rank")
    program_head_val = _resolve_meta("program_head", "program_head")
    dean_name_val = _resolve_meta("dean_name", "dean_name")
    lec_lab_val = _resolve_meta("lec_lab", "lec_lab", default="Lecture")
    passing_pct = float(getattr(meta, "passing_percentage", 75.0) or 75.0)

    # 1. Load template strictly read-only into memory to snapshot styles, banner, heights, logos & orientation
    template_path = resolve_class_record_template_path()
    tpl_wb = openpyxl.load_workbook(template_path, data_only=False)
    tpl_ws = tpl_wb.active

    # 2. Extract raw logo image bytes BEFORE closing template
    extracted_images: List[Tuple[bytes, int, int]] = []
    for im in list(tpl_ws._images):
        try:
            raw_bytes = im._data()
            w_px = int(im.width) if im.width else 125
            h_px = int(im.height) if im.height else 110
            extracted_images.append((raw_bytes, w_px, h_px))
        except Exception:
            pass

    # 3. Snapshot template banner values (rows 1..6), heights, normalized styles & orientation
    banner_texts = {
        1: tpl_ws["A1"].value or "REPUBLIC OF THE PHILIPPINES",
        2: tpl_ws["A2"].value or "University of Southeastern Philippines",
        3: tpl_ws["A3"].value or "COLLEGE OF ENGINEERING",
        4: tpl_ws["A4"].value or "Obrero, Davao City 8000",
        5: tpl_ws["A5"].value,
        6: tpl_ws["A6"].value or "CLASS RECORD",
    }
    banner_heights = {r: (tpl_ws.row_dimensions[r].height or (15.0 if r == 2 else 13.8)) for r in range(1, 7)}
    hdr_row_heights = {r: (tpl_ws.row_dimensions[r].height or (13.8 if r <= 8 else 13.2)) for r in range(7, 18)}
    styles = _snapshot_template_styles(tpl_ws)
    raw_orient = tpl_ws.page_setup.orientation
    tpl_orientation = raw_orient if raw_orient in ("portrait", "landscape") else "portrait"
    tpl_wb.close()

    # 4. Rebuild Sheet 1 inside a brand-new, clean Workbook (no external links, no orphaned dxfs/cellXfs, no template view offsets)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = _safe_sheet_name(course_code_val, section_val)
    wb.calculation.fullCalcOnLoad = True
    wb._external_links = []
    wb.defined_names.clear()

    # Capture reusable clean styles cloned from normalized template snapshots
    hdr_gray_fill = copy.copy(styles["A7"]["fill"])
    thin_side = Side(border_style="thin", color="000000")
    grid_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    bottom_border = Border(bottom=thin_side)
    top_border = Border(top=thin_side)
    bold_narrow_font = copy.copy(styles["F18"]["font"])
    reg_narrow_font = copy.copy(styles["D18"]["font"])
    center_wrap_align = copy.copy(styles["F10"]["alignment"])
    center_nowrap_align = copy.copy(styles["D7"]["alignment"])
    left_center_align = copy.copy(styles["C18"]["alignment"])
    right_center_align = copy.copy(styles["A13"]["alignment"])

    # Conditional formatting palettes for REMARKS
    pass_fill = PatternFill("solid", fgColor="DCFCE7")
    fail_fill = PatternFill("solid", fgColor="FEE2E2")
    inc_fill = PatternFill("solid", fgColor="FEF3C7")
    drp_fill = PatternFill("solid", fgColor="E2E8F0")
    f_pass = Font(name=reg_narrow_font.name or "Arial Narrow", size=9, bold=True, color="166534")
    f_fail = Font(name=reg_narrow_font.name or "Arial Narrow", size=9, bold=True, color="991B1B")
    f_inc = Font(name=reg_narrow_font.name or "Arial Narrow", size=9, bold=True, color="92400E")
    f_drp = Font(name=reg_narrow_font.name or "Arial Narrow", size=9, bold=True, color="334155")

    # 5. Build Left Metadata Block (A7:C16) and Row 17 (#, ID #, Name)
    ws.merge_cells("A7:B8")
    ws["A7"] = _safe_excel_text(course_code_val.upper())
    _apply_style_range(ws, 7, 1, 8, 2, styles["A7"])

    ws.merge_cells("C7:C8")
    ws["C7"] = _safe_excel_text(course_title_val.upper())
    _apply_style_range(ws, 7, 3, 8, 3, styles["C7"])

    safe_units_cell_val = (
        credit_units_val
        if isinstance(credit_units_val, (int, float)) and not isinstance(credit_units_val, bool)
        else _safe_excel_text(credit_units_val)
    )
    left_meta_rows = [
        (9, "TIME", _safe_excel_text(schedule_val)),
        (10, "ROOM", _safe_excel_text(room_val)),
        (11, "SECTION", _safe_excel_text(section_val)),
        (12, "PROGRAM", _safe_excel_text(program_display_val)),
        (15, "UNITS", safe_units_cell_val),
        (16, "SEM/YEAR", _safe_excel_text(semester_ay_val.upper())),
    ]
    for r_i, lbl_a, val_c in left_meta_rows:
        ws.merge_cells(start_row=r_i, start_column=1, end_row=r_i, end_column=2)
        ws.cell(row=r_i, column=1, value=lbl_a)
        _apply_style_range(ws, r_i, 1, r_i, 2, styles["A9"])
        c_val = ws.cell(row=r_i, column=3, value=val_c)
        _apply_style(c_val, styles["C9"], alignment=center_nowrap_align)
        if r_i == 15 and isinstance(credit_units_val, (int, float)):
            c_val.number_format = "0" if float(credit_units_val).is_integer() else "0.##"

    for r_span, lbl_span in [(13, "COURSE OUTCOME ALIGNMENT"), (14, "ITEMS")]:
        ws.merge_cells(start_row=r_span, start_column=1, end_row=r_span, end_column=3)
        ws.cell(row=r_span, column=1, value=lbl_span)
        _apply_style_range(ws, r_span, 1, r_span, 3, styles["A13"], alignment=right_center_align)

    for col_i, h_txt, s_key in [(1, "#", "A17"), (2, "ID #", "B17"), (3, "Name", "C17")]:
        c = ws.cell(row=17, column=col_i, value=h_txt)
        _apply_style(c, styles[s_key])

    # 6. Dynamic Assessment Columns (Midterm, Finals, optional Major Assessment)
    curr_col = 4
    term_names = ["Midterm", "Finals"]
    if any(
        (str(c.term).strip() == "Major Assessment" or str(c.term).strip().lower().startswith("maj"))
        for c in (blueprint.categories or [])
    ):
        term_names.append("Major Assessment")

    term_grade_col_letters: Dict[str, str] = {}
    term_grade_col_indices: List[int] = []
    cat_grade_col_indices: List[int] = []
    cat_grade_cols: List[Dict[str, Any]] = []
    item_col_info: List[Dict[str, Any]] = []

    for t_idx, t_name in enumerate(term_names):
        t_cats = [
            c for c in (blueprint.categories or [])
            if str(c.term or "").strip().lower().startswith(t_name[:3].lower())
        ]
        if not t_cats:
            continue

        term_start_col = curr_col
        term_sa_cats: List[Tuple[str, str, float]] = []
        term_lec_lab_vals = [str(c.lec_lab or lec_lab_val or "Lecture").strip().lower() for c in t_cats]
        term_hdr_sub = "LABORATORY" if (term_lec_lab_vals and all("lab" in v for v in term_lec_lab_vals)) else (
            (lec_lab_val or "LECTURE").upper() if "lab" in (lec_lab_val or "").lower() else "LECTURE"
        )

        for cat in t_cats:
            cat_start_col = curr_col
            cat_item_groups: List[Dict[str, Any]] = []
            cat_clo_entries: List[Tuple[int, AssessmentItem, str, float, float]] = []
            cat_score_cols: List[int] = []

            is_fa = _is_formative_category(cat)
            norm_atype = "FA" if is_fa else "SA"

            n_items = max(1, len(cat.items))
            default_it_wt = 100.0 if is_fa else round(float(cat.weight_pct or 0.0) / n_items, 2)

            for it in cat.items:
                it_wt = (
                    100.0
                    if is_fa
                    else (float(it.weight_pct) if float(it.weight_pct or 0.0) > 0 else default_it_wt)
                )
                clo_pairs = _get_item_clo_points(it)
                total_it_pts = sum(pts for _, pts in clo_pairs) or float(it.max_score or 30.0)
                n_clos_for_it = max(1, len(clo_pairs))

                item_start_col = curr_col
                item_end_col = curr_col + n_clos_for_it - 1
                item_start_let = get_column_letter(item_start_col)
                item_end_let = get_column_letter(item_end_col)

                it_date_val = _safe_excel_text(getattr(it, "date", ""), escape_formula=False).strip()
                item_id_clean = _safe_excel_text(it.item_id, escape_formula=False)
                item_hdr_txt = f"{item_id_clean}\n({it_date_val})" if it_date_val else item_id_clean
                item_hdr_align = center_wrap_align if it_date_val else center_nowrap_align

                ws.merge_cells(start_row=10, start_column=item_start_col, end_row=11, end_column=item_end_col)
                ws.cell(row=10, column=item_start_col, value=_safe_excel_text(item_hdr_txt))
                _apply_style_range(ws, 10, item_start_col, 11, item_end_col, styles["D10"], alignment=item_hdr_align)

                wt_display = (
                    100
                    if is_fa
                    else (int(round(it_wt)) if abs(it_wt - round(it_wt)) < 1e-6 else float(it_wt))
                )
                if item_end_col > item_start_col:
                    ws.merge_cells(start_row=12, start_column=item_start_col, end_row=12, end_column=item_end_col)
                c12 = ws.cell(row=12, column=item_start_col, value=wt_display)
                _apply_style_range(ws, 12, item_start_col, 12, item_end_col, styles["D12"])
                c12.number_format = "0" if is_fa else "0.##"

                cat_item_groups.append({
                    "start_col_let": item_start_let,
                    "end_col_let": item_end_let,
                    "weight_col_let": item_start_let,
                    "it_wt": float(it_wt),
                })

                for clo_id, clo_pts in clo_pairs:
                    c_let = get_column_letter(curr_col)
                    col_wt = (
                        round(it_wt * (clo_pts / total_it_pts), 4)
                        if total_it_pts > 0
                        else round(it_wt / n_clos_for_it, 4)
                    )

                    c13 = ws.cell(row=13, column=curr_col, value=_safe_excel_text(clo_id))
                    _apply_style(c13, styles["D13"])

                    pts_display = int(round(clo_pts)) if abs(clo_pts - round(clo_pts)) < 1e-6 else float(clo_pts)
                    c14 = ws.cell(row=14, column=curr_col, value=pts_display)
                    _apply_style(c14, styles["D14"], number_format="0.##")

                    ws.merge_cells(start_row=15, start_column=curr_col, end_row=16, end_column=curr_col)
                    _apply_style_range(ws, 15, curr_col, 16, curr_col, styles["D15"], fill=hdr_gray_fill, border=grid_border)

                    ws.column_dimensions[c_let].width = 4.5546875

                    cat_score_cols.append(curr_col)
                    cat_clo_entries.append((curr_col, it, clo_id, clo_pts, total_it_pts))
                    item_col_info.append({
                        "col_let": c_let,
                        "term": t_name,
                        "assessment_type": norm_atype,
                        "assessment_code": cat.assessment_code.upper(),
                        "cat_name": cat.name,
                        "cat_weight": float(cat.weight_pct or 0.0),
                        "co_id": clo_id,
                        "item_id": it.item_id,
                        "col_wt": col_wt,
                        "start_col_let": item_start_let,
                        "end_col_let": item_end_let,
                        "weight_col_let": item_start_let,
                    })
                    curr_col += 1

            # Category Grade Column
            grd_col = curr_col
            grd_let = get_column_letter(grd_col)
            cat_grade_col_indices.append(grd_col)
            cat_grade_cols.append({
                "grd_let": grd_let,
                "term": t_name,
                "assessment_type": norm_atype,
                "lec_lab": cat.lec_lab or lec_lab_val,
                "weight_pct": float(cat.weight_pct or 0.0),
            })

            ws.merge_cells(start_row=9, start_column=cat_start_col, end_row=9, end_column=grd_col)
            ws.cell(row=9, column=cat_start_col, value=_safe_excel_text(cat.assessment_code))
            _apply_style_range(ws, 9, cat_start_col, 9, grd_col, styles["D9"])

            cat_hdr_lbl = _map_category_grade_header(cat.name, cat.assessment_code, norm_atype)
            ws.merge_cells(start_row=10, start_column=grd_col, end_row=11, end_column=grd_col)
            ws.cell(row=10, column=grd_col, value=_safe_excel_text(cat_hdr_lbl))
            _apply_style_range(ws, 10, grd_col, 11, grd_col, styles["F10"], alignment=center_wrap_align)

            _apply_style(ws.cell(row=12, column=grd_col), styles["D15"], fill=hdr_gray_fill, border=grid_border)
            ws.merge_cells(start_row=13, start_column=grd_col, end_row=14, end_column=grd_col)
            _apply_style_range(ws, 13, grd_col, 14, grd_col, styles["D15"], fill=hdr_gray_fill, border=grid_border)
            ws.merge_cells(start_row=15, start_column=grd_col, end_row=16, end_column=grd_col)
            _apply_style_range(ws, 15, grd_col, 16, grd_col, styles["D15"], fill=hdr_gray_fill, border=grid_border)
            ws.column_dimensions[grd_let].width = 8.88671875

            if (not is_fa) and norm_atype == "SA" and cat_item_groups:
                cat_first_let = cat_item_groups[0]["start_col_let"]
                cat_last_let = cat_item_groups[-1]["end_col_let"]
                cat_wt_rng = f"${cat_first_let}$12:${cat_last_let}$12"
                cat_actual_wt = sum(g["it_wt"] for g in cat_item_groups)
                term_sa_cats.append((grd_let, cat_wt_rng, cat_actual_wt))

            for s_idx in range(num_students):
                r_num = 18 + s_idx
                st_obj = students[s_idx] if s_idx < len(students) else None

                for ic, it_obj, clo_id, clo_pts, total_it_pts in cat_clo_entries:
                    sc_val = _get_student_clo_score(st_obj, it_obj, clo_id, clo_pts, total_it_pts)
                    sc_cell = ws.cell(row=r_num, column=ic, value=sc_val if sc_val != "" else None)
                    nf = "0" if (sc_val == "" or isinstance(sc_val, int) or (isinstance(sc_val, float) and sc_val.is_integer())) else "0.##"
                    _apply_style(sc_cell, styles["D18"], number_format=nf)

                if cat_item_groups and cat_score_cols:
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
                    score_rng = (
                        f"{get_column_letter(cat_score_cols[0])}{r_num}"
                        if len(cat_score_cols) == 1
                        else f"{get_column_letter(cat_score_cols[0])}{r_num}:{get_column_letter(cat_score_cols[-1])}{r_num}"
                    )
                    base50_formula = f'=IF(COUNT({score_rng})=0,"",IFERROR(IF({cat_den}>0,(({cat_num})/{cat_den})*50+50,""),""))'
                else:
                    base50_formula = '=""'

                cg = ws.cell(row=r_num, column=grd_col, value=base50_formula)
                _apply_style(cg, styles["F18"], number_format="0.00")

            curr_col += 1

        # Term Grade Column (MIDTERM GRADE / FINAL GRADE / MAJOR ASSESSMENT GRADE)
        t_grd_col = curr_col
        t_grd_let = get_column_letter(t_grd_col)
        term_grade_col_letters[t_name] = t_grd_let
        term_grade_col_indices.append(t_grd_col)

        ws.merge_cells(start_row=7, start_column=term_start_col, end_row=7, end_column=t_grd_col)
        ws.cell(row=7, column=term_start_col, value=t_name.upper())
        _apply_style_range(ws, 7, term_start_col, 7, t_grd_col, styles["D7"])

        if t_grd_col > term_start_col:
            ws.merge_cells(start_row=8, start_column=term_start_col, end_row=8, end_column=t_grd_col - 1)
            ws.cell(row=8, column=term_start_col, value=term_hdr_sub)
            _apply_style_range(ws, 8, term_start_col, 8, t_grd_col - 1, styles["D8"])

        term_grade_lbl = "FINAL GRADE" if t_name.strip().lower() in ("finals", "final") else f"{t_name.upper()} GRADE"
        ws.merge_cells(start_row=8, start_column=t_grd_col, end_row=11, end_column=t_grd_col)
        ws.cell(row=8, column=t_grd_col, value=term_grade_lbl)
        _apply_style_range(ws, 8, t_grd_col, 11, t_grd_col, styles["M8"], alignment=center_wrap_align)

        _apply_style(ws.cell(row=12, column=t_grd_col), styles["D15"], fill=hdr_gray_fill, border=grid_border)

        ws.merge_cells(start_row=13, start_column=t_grd_col, end_row=14, end_column=t_grd_col)
        t_short = "PG" if t_name == "Major Assessment" else ("MG" if t_name == "Midterm" else "FG")
        ws.cell(row=13, column=t_grd_col, value=t_short)
        _apply_style_range(ws, 13, t_grd_col, 14, t_grd_col, styles["M13"])

        ws.merge_cells(start_row=15, start_column=t_grd_col, end_row=16, end_column=t_grd_col)
        _apply_style_range(ws, 15, t_grd_col, 16, t_grd_col, styles["D15"], fill=hdr_gray_fill, border=grid_border)
        ws.column_dimensions[t_grd_let].width = 5.6640625 if t_name == "Midterm" else 8.88671875

        total_term_sa_wt = sum(w for _, _, w in term_sa_cats)
        for s_idx in range(num_students):
            r_num = 18 + s_idx
            if term_sa_cats:
                cnt_refs = ",".join(f"{g_let}{r_num}" for g_let, _, _ in term_sa_cats)
                sa_num = "+".join(
                    f"(IF(ISNUMBER({g_let}{r_num}),{g_let}{r_num},50)*SUM({wt_rng}))"
                    for g_let, wt_rng, _ in term_sa_cats
                )
                if abs(total_term_sa_wt - 100.0) < 1e-6:
                    t_formula = f'=IF(COUNT({cnt_refs})=0,"",IFERROR(({sa_num})/100,""))'
                else:
                    sa_den = f"SUM({','.join(wt_rng for _, wt_rng, _ in term_sa_cats)})"
                    t_formula = f'=IF(COUNT({cnt_refs})=0,"",IFERROR(IF({sa_den}>0,({sa_num})/{sa_den},""),""))'
            else:
                t_formula = '=""'
            cmg = ws.cell(row=r_num, column=t_grd_col, value=t_formula)
            _apply_style(cmg, styles["M18"], number_format="0.00")

        curr_col += 1

    # 7. Semestral Consolidation Columns: AFG, AFG (Final, Rounded), GRADES, REMARKS
    afg_col = curr_col
    afg_rnd_col = curr_col + 1
    fin_col = curr_col + 2
    rem_col = curr_col + 3
    last_main_col = rem_col

    afg_let = get_column_letter(afg_col)
    afg_rnd_let = get_column_letter(afg_rnd_col)
    fin_let = get_column_letter(fin_col)
    rem_let = get_column_letter(rem_col)

    ws.merge_cells(start_row=7, start_column=afg_col, end_row=7, end_column=rem_col)
    _apply_style_range(ws, 7, afg_col, 7, rem_col, styles["D7"])

    for col_i, lbl8, lbl13, proto_8, width in [
        (afg_col, "AVERAGE FINAL GRADE", "AFG", styles["Z8"], 10.5),
        (afg_rnd_col, "AFG (Final, Rounded)", "AFG (Rounded)", styles["Z8"], 14.5),
        (fin_col, "GRADES", "FINAL", styles["AA8"], 8.88671875),
        (rem_col, "REMARKS", "", styles["AB8"], 9.5),
    ]:
        ws.merge_cells(start_row=8, start_column=col_i, end_row=11, end_column=col_i)
        ws.cell(row=8, column=col_i, value=lbl8)
        _apply_style_range(ws, 8, col_i, 11, col_i, proto_8, alignment=center_wrap_align)

        _apply_style(ws.cell(row=12, column=col_i), styles["D15"], fill=hdr_gray_fill, border=grid_border)

        ws.merge_cells(start_row=13, start_column=col_i, end_row=14, end_column=col_i)
        if lbl13:
            ws.cell(row=13, column=col_i, value=lbl13)
        _apply_style_range(ws, 13, col_i, 14, col_i, styles["Z13"])

        ws.merge_cells(start_row=15, start_column=col_i, end_row=16, end_column=col_i)
        _apply_style_range(ws, 15, col_i, 16, col_i, styles["D15"], fill=hdr_gray_fill, border=grid_border)
        ws.column_dimensions[get_column_letter(col_i)].width = width

    curr_col += 4

    # 8. Right-Side CLO Grade Columns (Per-SA CLO Grades + CLO Final Grade)
    sa_codes_ordered: List[str] = []
    sa_code_names: Dict[str, str] = {}
    fa_sa_items_by_clo: Dict[str, List[str]] = {
        str(co.co_id or "").strip().upper(): [] for co in outcomes if str(co.co_id or "").strip()
    }
    for info in item_col_info:
        co_up = str(info.get("co_id") or "").strip().upper()
        acode = str(info.get("assessment_code") or "").strip().upper()
        iid = str(info.get("item_id") or "").strip()
        if co_up:
            tok = f"{acode} ({iid})" if (acode and iid) else (acode or iid)
            if tok:
                bucket = fa_sa_items_by_clo.setdefault(co_up, [])
                if tok not in bucket:
                    bucket.append(tok)
        if info["assessment_type"] == "SA":
            code = info["assessment_code"]
            if code not in sa_codes_ordered:
                sa_codes_ordered.append(code)
                sa_code_names[code] = info["cat_name"]

    sa_clo_col_indices: List[int] = []
    sa_clo_col_map: Dict[Tuple[str, str], str] = {}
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
            sa_clo_col_indices.append(curr_col)
            sa_clo_col_map[(sa_code.upper(), str(co.co_id or "").strip().upper())] = col_let

            ws.merge_cells(start_row=15, start_column=curr_col, end_row=16, end_column=curr_col)
            ws.cell(row=15, column=curr_col, value=_safe_excel_text(co.co_id))
            _apply_style_range(ws, 15, curr_col, 16, curr_col, styles["AC15"])
            ws.column_dimensions[col_let].width = 8.88671875

            for s_idx in range(num_students):
                r_num = 18 + s_idx
                cnt_refs = ",".join(f"{inf['col_let']}{r_num}" for inf in matching_items)
                num_parts = [
                    f"{inf['col_let']}{r_num}*${inf['weight_col_let']}$12/${inf['col_let']}$14"
                    for inf in matching_items
                ]
                den_parts: List[str] = []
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
                f_str = f'=IF(COUNT({cnt_refs})=0,"",IFERROR(IF({den_expr}>0,SUM({",".join(num_parts)})/{den_expr}*50+50,""),""))'
                c_val = ws.cell(row=r_num, column=curr_col, value=f_str)
                _apply_style(c_val, styles["AC18"], number_format="0.00")

            curr_col += 1

        if curr_col > sa_start_col:
            ws.merge_cells(start_row=7, start_column=sa_start_col, end_row=14, end_column=curr_col - 1)
            ws.cell(
                row=7,
                column=sa_start_col,
                value=_safe_excel_text(_map_sa_clo_header(sa_code_names.get(sa_code, ""), sa_code)),
            )
            _apply_style_range(ws, 7, sa_start_col, 14, curr_col - 1, styles["AC7"], alignment=center_wrap_align)

    clo_final_start_col = curr_col
    clo_final_col_indices: List[int] = []
    clo_final_col_map: Dict[str, str] = {}
    for co in outcomes:
        matching_all = [
            inf for inf in item_col_info
            if inf["assessment_type"] == "SA" and _item_has_clo(inf["co_id"], co.co_id)
        ]
        if not matching_all:
            matching_all = [inf for inf in item_col_info if _item_has_clo(inf["co_id"], co.co_id)]

        col_let = get_column_letter(curr_col)
        clo_final_col_indices.append(curr_col)
        clo_final_col_map[str(co.co_id or "").strip().upper()] = col_let

        ws.merge_cells(start_row=15, start_column=curr_col, end_row=16, end_column=curr_col)
        ws.cell(row=15, column=curr_col, value=_safe_excel_text(co.co_id))
        _apply_style_range(ws, 15, curr_col, 16, curr_col, styles["AC15"])
        ws.column_dimensions[col_let].width = 6.5

        for s_idx in range(num_students):
            r_num = 18 + s_idx
            if matching_all:
                cnt_refs = ",".join(f"{inf['col_let']}{r_num}" for inf in matching_all)
                num_parts = [
                    f"{inf['col_let']}{r_num}*${inf['weight_col_let']}$12/${inf['col_let']}$14"
                    for inf in matching_all
                ]
                den_parts = []
                seen_den = set()
                for inf in matching_all:
                    d_tok = (
                        f"${inf['start_col_let']}$12:${inf['end_col_let']}$12"
                        if inf["start_col_let"] != inf["end_col_let"]
                        else f"${inf['weight_col_let']}$12"
                    )
                    if d_tok not in seen_den:
                        seen_den.add(d_tok)
                        den_parts.append(d_tok)
                den_expr = f"SUM({','.join(den_parts)})"
                f_str = f'=IF(COUNT({cnt_refs})=0,"",IFERROR(IF({den_expr}>0,(SUM({",".join(num_parts)})/{den_expr})*50+50,""),""))'
            else:
                f_str = '=""'
            c_val = ws.cell(row=r_num, column=curr_col, value=f_str)
            _apply_style(c_val, styles["AG18"], number_format="0.00")

        curr_col += 1

    if curr_col > clo_final_start_col:
        ws.merge_cells(start_row=7, start_column=clo_final_start_col, end_row=14, end_column=curr_col - 1)
        ws.cell(row=7, column=clo_final_start_col, value="CLO FINAL GRADE")
        _apply_style_range(ws, 7, clo_final_start_col, 14, curr_col - 1, styles["AC7"], alignment=center_wrap_align)

    has_mapped_assessments = bool(
        outcomes
        and any(item_col_info)
        and (sa_clo_col_map or any(v for v in fa_sa_items_by_clo.values()))
    )
    cr_clo_context: Dict[str, Any] = {
        "first_row": 18,
        "last_row": (17 + len(students)) if students else 17,
        "passing_pct": float(passing_pct),
        "sa_clo_col_map": sa_clo_col_map,
        "clo_final_col_map": clo_final_col_map,
        "fa_sa_items_by_clo": fa_sa_items_by_clo,
        "has_mapped_assessments": has_mapped_assessments,
        "enrolled_count": len(students),
    }

    last_clo_tbl_col = curr_col - 1
    _apply_style_range(ws, 17, 4, 17, last_clo_tbl_col, styles["A17"])

    # 9. Leave 1 Blank Spacer Column, then Transmutation Lookup Table (Row 7..17)
    spacer_col = curr_col
    ws.column_dimensions[get_column_letter(spacer_col)].width = 4.5546875
    lk_start_col = spacer_col + 1
    lk_end_col = spacer_col + 2
    lk_start_let = get_column_letter(lk_start_col)
    lk_end_let = get_column_letter(lk_end_col)

    ttable = build_transmutation_table(passing_pct)
    for idx_lk, entry in enumerate(ttable[:11], start=7):
        raw_min = entry["min_pct"]
        cut_val = int(round(raw_min)) if abs(raw_min - round(raw_min)) < 1e-6 else round(float(raw_min), 2)
        grd_raw = entry["grade"]
        grd_val = int(round(grd_raw)) if (isinstance(grd_raw, (int, float)) and abs(grd_raw - round(grd_raw)) < 1e-6) else grd_raw

        c_m = ws.cell(row=idx_lk, column=lk_start_col, value=cut_val)
        c_g = ws.cell(row=idx_lk, column=lk_end_col, value=grd_val)
        _apply_style(c_m, styles["AJ7"], border=grid_border, alignment=center_nowrap_align)
        if isinstance(grd_val, str):
            _apply_style(c_g, styles["AK7"], border=grid_border, alignment=center_nowrap_align)
        else:
            _apply_style(c_g, styles["AK8"], border=grid_border, alignment=center_nowrap_align, number_format="0.00")

    ws.column_dimensions[lk_start_let].width = 6.5
    ws.column_dimensions[lk_end_let].width = 7.5

    # 10. Top Banner Rows 1..6 (verbatim text & Cinzel Bold 12pt merged A1:<LAST_MAIN>1 .. A6:<LAST_MAIN>6)
    for r_i in range(1, 7):
        ws.merge_cells(start_row=r_i, start_column=1, end_row=r_i, end_column=last_main_col)
        c_top = ws.cell(row=r_i, column=1, value=banner_texts[r_i])
        proto_b = styles[f"A{r_i}"]
        _apply_style(c_top, proto_b)
        if r_i == 6:
            for cc in range(1, last_main_col + 1):
                ws.cell(row=6, column=cc).border = copy.copy(bottom_border)
        ws.row_dimensions[r_i].height = banner_heights[r_i]

    for r_i in range(7, 18):
        ws.row_dimensions[r_i].height = hdr_row_heights[r_i]

    # 11. Populate Student Rows (18 .. 18+N-1) with AFG, AFG (Rounded), GRADES, REMARKS
    mg_let = term_grade_col_letters.get("Midterm")
    fg_let = term_grade_col_letters.get("Finals")
    prj_let = term_grade_col_letters.get("Major Assessment")
    last_student_row = 17 + num_students

    mid_w = float(meta.midterm_weight if meta.midterm_weight is not None else 50.0)
    fin_w = float(meta.finals_weight if meta.finals_weight is not None else 50.0)
    sum_maj_cat_w = sum(
        float(c.weight_pct or 0.0)
        for c in (blueprint.categories or [])
        if (not _is_formative_category(c))
        and (str(c.term).strip() == "Major Assessment" or str(c.term).strip().lower().startswith("maj"))
    )
    prj_w = sum_maj_cat_w if sum_maj_cat_w > 0 else float(meta.project_weight if meta.project_weight is not None else 0.0)
    grading_type = str(meta.grading_system_type or "two_term").lower()
    lec_w = float(getattr(meta, "lecture_weight", 75.0) if getattr(meta, "lecture_weight", None) is not None else 75.0)
    lab_w = float(getattr(meta, "lab_weight", 25.0) if getattr(meta, "lab_weight", None) is not None else 25.0)

    def _safe_num(ref: str) -> str:
        return f"IF(ISNUMBER({ref}),{ref},50)"

    for s_idx in range(num_students):
        r_num = 18 + s_idx
        ws.row_dimensions[r_num].height = 13.2
        st_obj = students[s_idx] if s_idx < len(students) else None

        c_no = ws.cell(row=r_num, column=1, value=s_idx + 1)
        c_id = ws.cell(row=r_num, column=2, value=_safe_excel_text(st_obj.student_id) if st_obj else None)
        c_nm = ws.cell(row=r_num, column=3, value=_safe_excel_text(st_obj.full_name) if st_obj else None)
        _apply_style(c_no, styles["A18"])
        _apply_style(c_id, styles["B18"])
        _apply_style(c_nm, styles["C18"], alignment=left_center_align)

        if grading_type == "lecture_lab":
            lec_cats = [
                c for c in cat_grade_cols
                if c["assessment_type"] == "SA" and "lab" not in c["lec_lab"].lower() and c["term"] != "Major Assessment"
            ]
            lab_cats = [
                c for c in cat_grade_cols
                if c["assessment_type"] == "SA" and "lab" in c["lec_lab"].lower() and c["term"] != "Major Assessment"
            ]
            maj_cats = [c for c in cat_grade_cols if c["assessment_type"] == "SA" and c["term"] == "Major Assessment"]
            sa_all = [c for c in cat_grade_cols if c["assessment_type"] == "SA"]
            cnt_refs = ",".join(f"{c['grd_let']}{r_num}" for c in sa_all)
            lec_den = sum((c["weight_pct"] or 1.0) for c in lec_cats)
            lab_den = sum((c["weight_pct"] or 1.0) for c in lab_cats)
            fallback_expr = (
                f"({_safe_num(f'{mg_let}{r_num}')}*0.5+{_safe_num(f'{fg_let}{r_num}')}*0.5)"
                if (mg_let and fg_let)
                else (_safe_num(f"{mg_let or fg_let}{r_num}") if (mg_let or fg_let) else "50")
            )
            lec_expr = (
                "(" + "+".join(f"({_safe_num(c['grd_let'] + str(r_num))}*{(c['weight_pct'] or 1.0)/lec_den:.6f})" for c in lec_cats) + ")"
                if lec_cats and lec_den > 0
                else fallback_expr
            )
            lab_expr = (
                "(" + "+".join(f"({_safe_num(c['grd_let'] + str(r_num))}*{(c['weight_pct'] or 1.0)/lab_den:.6f})" for c in lab_cats) + ")"
                if lab_cats and lab_den > 0
                else fallback_expr
            )
            maj_wt_sum = sum(c["weight_pct"] for c in maj_cats)
            tot_w = (lec_w + lab_w + maj_wt_sum) or 100.0
            if prj_let and maj_wt_sum > 0:
                expr = f"({lec_expr}*{lec_w/tot_w:.6f}+{lab_expr}*{lab_w/tot_w:.6f}+{_safe_num(f'{prj_let}{r_num}')}*{maj_wt_sum/tot_w:.6f})"
            else:
                expr = f"({lec_expr}*{lec_w/tot_w:.6f}+{lab_expr}*{lab_w/tot_w:.6f})"
            afg_formula = f'=IF(COUNT({cnt_refs})=0,"",IFERROR({expr},""))' if cnt_refs else '=""'
        elif grading_type == "lecture_major":
            lec_cats = [c for c in cat_grade_cols if c["assessment_type"] == "SA" and c["term"] != "Major Assessment"]
            maj_cats = [c for c in cat_grade_cols if c["assessment_type"] == "SA" and c["term"] == "Major Assessment"]
            sa_all = lec_cats + maj_cats
            cnt_refs = ",".join(f"{c['grd_let']}{r_num}" for c in sa_all)
            lec_den = sum((c["weight_pct"] or 1.0) for c in lec_cats)
            fallback_expr = (
                f"({_safe_num(f'{mg_let}{r_num}')}*0.5+{_safe_num(f'{fg_let}{r_num}')}*0.5)"
                if (mg_let and fg_let)
                else (_safe_num(f"{mg_let or fg_let}{r_num}") if (mg_let or fg_let) else "50")
            )
            lec_expr = (
                "(" + "+".join(f"({_safe_num(c['grd_let'] + str(r_num))}*{(c['weight_pct'] or 1.0)/lec_den:.6f})" for c in lec_cats) + ")"
                if lec_cats and lec_den > 0
                else fallback_expr
            )
            eff_prj_w = sum(c["weight_pct"] for c in maj_cats) if maj_cats else float(meta.project_weight or 0.0)
            if prj_let and eff_prj_w > 0:
                tot_w = (lec_w + eff_prj_w) or 100.0
                expr = f"({lec_expr}*{lec_w/tot_w:.6f}+{_safe_num(f'{prj_let}{r_num}')}*{eff_prj_w/tot_w:.6f})"
            else:
                expr = lec_expr
            afg_formula = f'=IF(COUNT({cnt_refs})=0,"",IFERROR({expr},""))' if cnt_refs else '=""'
        elif prj_let and (grading_type == "term_project" or float(meta.project_weight or 0.0) > 0) and mg_let and fg_let:
            tot_w = (mid_w + fin_w + prj_w) or 100.0
            mw_n = mid_w / tot_w
            fw_n = fin_w / tot_w
            pw_n = prj_w / tot_w
            expr = f"({_safe_num(f'{mg_let}{r_num}')}*{mw_n:.6f}+{_safe_num(f'{fg_let}{r_num}')}*{fw_n:.6f}+{_safe_num(f'{prj_let}{r_num}')}*{pw_n:.6f})"
            afg_formula = f'=IF(COUNT({mg_let}{r_num},{fg_let}{r_num},{prj_let}{r_num})=0,"",IFERROR({expr},""))'
        elif mg_let and fg_let:
            tot_w = (mid_w + fin_w) or 100.0
            mw_n = mid_w / tot_w
            fw_n = fin_w / tot_w
            if abs(mw_n - 0.5) < 1e-6 and abs(fw_n - 0.5) < 1e-6:
                expr = f"({_safe_num(f'{mg_let}{r_num}')}*0.5+{_safe_num(f'{fg_let}{r_num}')}*0.5)"
            else:
                expr = f"({_safe_num(f'{mg_let}{r_num}')}*{mw_n:.6f}+{_safe_num(f'{fg_let}{r_num}')}*{fw_n:.6f})"
            afg_formula = f'=IF(COUNT({mg_let}{r_num},{fg_let}{r_num})=0,"",IFERROR({expr},""))'
        elif mg_let or fg_let or prj_let:
            only_let = mg_let or fg_let or prj_let
            afg_formula = f'=IF({only_let}{r_num}="","",{only_let}{r_num})'
        else:
            afg_formula = '=""'

        c_afg = ws.cell(row=r_num, column=afg_col, value=afg_formula)
        _apply_style(c_afg, styles["Z18"], number_format="0.00")

        c_afg_rnd = ws.cell(
            row=r_num,
            column=afg_rnd_col,
            value=f'=IF({afg_let}{r_num}="","",ROUND({afg_let}{r_num},0))',
        )
        _apply_style(c_afg_rnd, styles["Z18"], number_format="0")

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
            _apply_style(c_fin, styles["AA18"], number_format="@")
        else:
            c_fin = ws.cell(
                row=r_num,
                column=fin_col,
                value=f'=IF({afg_rnd_let}{r_num}="","",VLOOKUP({afg_rnd_let}{r_num},${lk_start_let}$7:${lk_end_let}$17,2,TRUE))',
            )
            _apply_style(c_fin, styles["AA18"], number_format="0.00")

        c_rem = ws.cell(
            row=r_num,
            column=rem_col,
            value=(
                f'=IF(OR({fin_let}{r_num}="INC",{fin_let}{r_num}="DRP"),{fin_let}{r_num},'
                f'IF({fin_let}{r_num}="","",IF(OR({fin_let}{r_num}>3,{fin_let}{r_num}="UW"),"FAILED","PASSED")))'
            ),
        )
        _apply_style(c_rem, styles["AB18"])

    # Conditional formatting on REMARKS column
    rem_range = f"{rem_let}18:{rem_let}{last_student_row}"
    ws.conditional_formatting.add(rem_range, CellIsRule(operator="equal", formula=['"PASSED"'], fill=pass_fill, font=f_pass))
    ws.conditional_formatting.add(rem_range, CellIsRule(operator="equal", formula=['"FAILED"'], fill=fail_fill, font=f_fail))
    ws.conditional_formatting.add(rem_range, CellIsRule(operator="equal", formula=['"INC"'], fill=inc_fill, font=f_inc))
    ws.conditional_formatting.add(rem_range, CellIsRule(operator="equal", formula=['"DRP"'], fill=drp_fill, font=f_drp))

    # 12. Footer Blocks
    # 12A. ---nothing follows--- (last_r + 1)
    nf_row = last_student_row + 1
    ws.cell(row=nf_row, column=3, value="---nothing follows---")
    _apply_style_range(ws, nf_row, 1, nf_row, last_clo_tbl_col, styles["C49"])
    ws.row_dimensions[nf_row].height = 13.2

    # 12B. CLASS AVERAGE (last_r + 2)
    avg_row = last_student_row + 2
    ws.cell(row=avg_row, column=3, value="CLASS AVERAGE")
    _apply_style_range(ws, avg_row, 1, avg_row, last_clo_tbl_col, styles["C49"], font=bold_narrow_font)
    avg_target_cols = (
        cat_grade_col_indices
        + term_grade_col_indices
        + [afg_col, afg_rnd_col]
        + sa_clo_col_indices
        + clo_final_col_indices
    )
    for col_i in avg_target_cols:
        col_let = get_column_letter(col_i)
        c_avg = ws.cell(
            row=avg_row,
            column=col_i,
            value=f'=IFERROR(AVERAGE({col_let}18:{col_let}{last_student_row}),"")',
        )
        _apply_style(c_avg, styles["F18"], font=bold_narrow_font, number_format="0.00")
    ws.row_dimensions[avg_row].height = 13.8

    # 12C. Role-Based Hierarchical 2-Box Signatory Block (last_r + 4 & + 5)
    superior_sig = resolve_class_record_superior_signatory(
        blueprint,
        doc=doc_dict,
        cr_workflow=active_cr_wf,
    )
    fac_rank_clean = _safe_excel_text(faculty_rank_val, escape_formula=False)
    fac_display_name = superior_sig.get("faculty_name") or faculty_name_val
    sup_title_clean = _safe_excel_text(superior_sig.get("title") or "", escape_formula=False)
    sup_name_clean = _safe_excel_text((superior_sig.get("name") or "").upper())
    sup_date_clean = _safe_excel_text(superior_sig.get("date_str") or "") if superior_sig.get("is_approved") else ""
    fac_date_clean = _safe_excel_text(superior_sig.get("faculty_date_str") or "")

    sub_row = last_student_row + 4
    ws.row_dimensions[sub_row].height = 13.8
    ws.row_dimensions[sub_row + 1].height = 24.0 if (fac_rank_clean or len(sup_title_clean) > 20) else 13.8

    # Left Block: Instructor ("SUBMITTED BY:")
    ws.merge_cells(start_row=sub_row, start_column=1, end_row=sub_row, end_column=2)
    _apply_style(ws.cell(row=sub_row, column=1, value="SUBMITTED BY:"), styles["A51"])

    c_fac = ws.cell(row=sub_row, column=3, value=_safe_excel_text(fac_display_name.upper()))
    _apply_style(c_fac, styles["C51"], border=bottom_border)

    fac_role_text = f"Faculty\n{fac_rank_clean}" if fac_rank_clean else "Faculty"
    c_fac_lbl = ws.cell(row=sub_row + 1, column=3, value=fac_role_text)
    _apply_style(
        c_fac_lbl,
        styles["C52"],
        alignment=Alignment(horizontal="center", vertical="top", wrap_text=True),
    )

    ws.merge_cells(start_row=sub_row, start_column=6, end_row=sub_row, end_column=8)
    ws.cell(row=sub_row, column=6, value=fac_date_clean)
    _apply_style_range(ws, sub_row, 6, sub_row, 8, styles["F51"], border=bottom_border, number_format="mm-dd-yy")

    ws.merge_cells(start_row=sub_row + 1, start_column=6, end_row=sub_row + 1, end_column=8)
    ws.cell(row=sub_row + 1, column=6, value="Date")
    _apply_style_range(ws, sub_row + 1, 6, sub_row + 1, 8, styles["F52"], border=top_border)

    # Right Block: Single Immediate Superior ONLY (all inapplicable officers physically omitted)
    ws.merge_cells(start_row=sub_row, start_column=12, end_row=sub_row, end_column=16)
    ws.cell(row=sub_row, column=12, value=sup_name_clean)
    _apply_style_range(ws, sub_row, 12, sub_row, 16, styles["L51"], border=bottom_border)

    ws.merge_cells(start_row=sub_row + 1, start_column=12, end_row=sub_row + 1, end_column=16)
    ws.cell(row=sub_row + 1, column=12, value=sup_title_clean)
    _apply_style_range(
        ws, sub_row + 1, 12, sub_row + 1, 16, styles["L52"],
        border=top_border,
        alignment=Alignment(horizontal="center", vertical="top", wrap_text=True),
    )

    ws.merge_cells(start_row=sub_row, start_column=18, end_row=sub_row, end_column=20)
    ws.cell(row=sub_row, column=18, value=sup_date_clean)
    _apply_style_range(ws, sub_row, 18, sub_row, 20, styles["R51"], border=bottom_border, number_format="mm-dd-yy")

    ws.merge_cells(start_row=sub_row + 1, start_column=18, end_row=sub_row + 1, end_column=20)
    ws.cell(row=sub_row + 1, column=18, value="Date")
    _apply_style_range(ws, sub_row + 1, 18, sub_row + 1, 20, styles["R52"], border=top_border)

    outcomes_start_row = last_student_row + 8

    # 12D. Grade Outcomes Summary (B:C, rows outcomes_start_row .. outcomes_start_row + 4)
    r_pass = outcomes_start_row
    r_fail = outcomes_start_row + 1
    r_drp = outcomes_start_row + 2
    r_inc = outcomes_start_row + 3
    r_tot = outcomes_start_row + 4

    outcome_specs = [
        (r_pass, "Passed", f"=COUNTIF(${rem_let}$18:${rem_let}${last_student_row},UPPER($C${r_pass}))"),
        (r_fail, "Failed", f"=COUNTIF(${rem_let}$18:${rem_let}${last_student_row},UPPER($C${r_fail}))"),
        (r_drp, "Dropped", f'=COUNTIF(${rem_let}$18:${rem_let}${last_student_row},"DRP")+COUNTIF(${rem_let}$18:${rem_let}${last_student_row},"DROPPED")'),
        (r_inc, "Incomplete", f'=COUNTIF(${rem_let}$18:${rem_let}${last_student_row},"INC")+COUNTIF(${rem_let}$18:${rem_let}${last_student_row},"INCOMPLETE")'),
    ]
    for r_o, lbl_o, f_o in outcome_specs:
        c_cnt = ws.cell(row=r_o, column=2, value=f_o)
        c_lbl = ws.cell(row=r_o, column=3, value=lbl_o)
        _apply_style(c_cnt, styles["B55"], number_format="0")
        _apply_style(c_lbl, styles["C55"])
        ws.row_dimensions[r_o].height = 13.2

    c_tot_cnt = ws.cell(row=r_tot, column=2, value=f"=SUM($B${r_pass}:$B${r_inc})")
    c_tot_lbl = ws.cell(row=r_tot, column=3, value="TOTAL")
    _apply_style(c_tot_cnt, styles["B59"], number_format="0")
    _apply_style(c_tot_lbl, styles["C59"])
    ws.row_dimensions[r_tot].height = 13.2

    # 12E. Transmuted Grade Breakdown (F:G, header at outcomes_start_row - 1, 12 rows at +0 .. +11)
    bd_hdr_row = outcomes_start_row - 1
    ws.merge_cells(start_row=bd_hdr_row, start_column=6, end_row=bd_hdr_row, end_column=7)
    ws.cell(row=bd_hdr_row, column=6, value="GRADE BREAKDOWN")
    _apply_style_range(
        ws, bd_hdr_row, 6, bd_hdr_row, 7, styles["D7"],
        font=bold_narrow_font, fill=hdr_gray_fill, border=grid_border, alignment=center_wrap_align,
    )
    ws.row_dimensions[bd_hdr_row].height = 20.0

    breakdown_grades: List[Any] = [1.00, 1.25, 1.50, 1.75, 2.00, 2.25, 2.50, 2.75, 3.00, 5.00, "INC", "DRP"]
    for idx_g, g_val in enumerate(breakdown_grades):
        rg = outcomes_start_row + idx_g
        c_gv = ws.cell(row=rg, column=6, value=g_val)
        _apply_style(
            c_gv, styles["D18"],
            border=grid_border, alignment=center_nowrap_align,
            number_format="0.00" if isinstance(g_val, float) else "@",
        )
        if g_val == 5.00:
            bd_formula = f'=COUNTIF(${fin_let}$18:${fin_let}${last_student_row},5)+COUNTIF(${fin_let}$18:${fin_let}${last_student_row},"UW")'
        elif isinstance(g_val, str):
            bd_formula = f'=COUNTIF(${fin_let}$18:${fin_let}${last_student_row},"{g_val}")'
        else:
            bd_formula = f"=COUNTIF(${fin_let}$18:${fin_let}${last_student_row},$F${rg})"
        c_gc = ws.cell(row=rg, column=7, value=bd_formula)
        _apply_style(c_gc, styles["B55"], border=grid_border, alignment=center_nowrap_align, number_format="0")
        if ws.row_dimensions[rg].height is None:
            ws.row_dimensions[rg].height = 13.2

    last_footer_row = outcomes_start_row + len(breakdown_grades) - 1

    # 13. Fixed Identity Column Widths & Sheet View / Print Settings
    ws.column_dimensions["A"].width = 2.5546875
    ws.column_dimensions["B"].width = 8.5546875
    ws.column_dimensions["C"].width = 26.21875

    ws.freeze_panes = "D17"
    sv = ws.views.sheetView[0]
    sv.showGridLines = False
    sv.tabSelected = True
    # Keep at most 1 selection per pane (max 4, ECMA-376 CT_SheetView)
    seen_panes = set()
    dedup_sel = []
    for sel in reversed(list(sv.selection or [])):
        pkey = getattr(sel, "pane", None) or "__default__"
        if pkey in seen_panes:
            continue
        seen_panes.add(pkey)
        dedup_sel.append(sel)
    sv.selection = list(reversed(dedup_sel))[:4]

    ws.page_setup.orientation = tpl_orientation
    ws.page_setup.paperSize = 9  # A4
    ws.page_setup.horizontalDpi = None
    ws.page_setup.verticalDpi = None
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.print_title_rows = "1:17"
    ws.page_margins.left = 0.7
    ws.page_margins.right = 0.7
    ws.page_margins.top = 0.75
    ws.page_margins.bottom = 0.75
    ws.page_margins.header = 0.3
    ws.page_margins.footer = 0.3
    ws.print_area = f"A1:{get_column_letter(last_main_col)}{last_footer_row}"

    # 14. Re-attach extracted logos with exact TwoCellAnchor coordinates
    if len(extracted_images) >= 1:
        raw0, w0, h0 = extracted_images[0]
        xl_img0 = XLImage(io.BytesIO(raw0))
        xl_img0.width = w0 or 125
        xl_img0.height = h0 or 110
        anchor0 = TwoCellAnchor(
            _from=AnchorMarker(col=0, row=0, colOff=0, rowOff=0),
            to=AnchorMarker(col=2, row=5, colOff=246380, rowOff=20320),
        )
        ws.add_image(xl_img0, anchor0)

    if len(extracted_images) >= 2:
        raw1, w1, h1 = extracted_images[1]
        xl_img1 = XLImage(io.BytesIO(raw1))
        xl_img1.width = w1 or 134
        xl_img1.height = h1 or 112
        anchor1 = TwoCellAnchor(
            _from=AnchorMarker(col=max(25, last_main_col - 3), row=0, colOff=474345, rowOff=0),
            to=AnchorMarker(col=max(28, last_main_col), row=4, colOff=17780, rowOff=136803),
        )
        ws.add_image(xl_img1, anchor1)

    # 15. Append All 3 Companion Report Worksheets (Total 4 Sheets)
    import clo_evaluation_excel_generator
    clo_evaluation_excel_generator.append_clo_evaluation_worksheet(
        wb,
        blueprint,
        doc=doc_dict,
        sheet_title="CLO Report (FM-USeP-MID-10)",
        class_record_sheet_name=ws.title,
        cr_clo_context=cr_clo_context,
        superior_sig=superior_sig,
        cr_workflow=active_cr_wf,
        clo_report_payload=clo_report_payload,
    )

    import class_record_reports_excel
    class_record_reports_excel.append_cdio_iga_worksheet(
        wb,
        blueprint,
        doc=doc_dict,
        superior_sig=superior_sig,
        logos=extracted_images,
        sheet_title="CDIO & IGA Report",
    )
    class_record_reports_excel.append_cqi_plan_worksheet(
        wb,
        blueprint,
        doc=doc_dict,
        superior_sig=superior_sig,
        logos=extracted_images,
        sheet_title="CQI Plan",
    )

    # 16. Final workbook OOXML hygiene pass before saving
    wb._external_links = []
    wb.active = 0
    for idx, sh in enumerate(wb.worksheets):
        if sh.views.sheetView:
            sv_i = sh.views.sheetView[0]
            sv_i.tabSelected = (idx == 0)
            if len(sv_i.selection or []) > 4:
                seen_p = set()
                ds = []
                for sel in reversed(list(sv_i.selection or [])):
                    pk = getattr(sel, "pane", None) or "__default__"
                    if pk not in seen_p:
                        seen_p.add(pk)
                        ds.append(sel)
                sv_i.selection = list(reversed(ds))[:4]
        sh.page_setup.horizontalDpi = None
        sh.page_setup.verticalDpi = None

    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    xlsx_bytes = out.getvalue()
    if not xlsx_bytes or not xlsx_bytes.startswith(b"PK"):
        raise RuntimeError("Generated Excel workbook stream is invalid (missing PK header).")
    return xlsx_bytes
