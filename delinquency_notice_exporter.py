"""
Official Notice of Scholastic Delinquency Exporter (DOCX & PDF).

Performs a 1:1 template clone of the official USeP Office of the University Registrar
form (`samples/NOTICE-OF-SCHOLASTIC-DELINQUENCY_OUR (1).docx`), preserving every
original XML part, header, footer, logo, watermark, border, margin, and font.

Public API:
    - resolve_template_path() -> str
    - build_notice_preview_fields(tor, issuer, all_users=None, existing_notices=None) -> Dict[str, Any]
    - generate_delinquency_notice_docx(tor, fields) -> bytes
    - generate_delinquency_notice_pdf(tor, fields, docx_bytes=None) -> bytes
"""

from __future__ import annotations

import copy
import io
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from typing import Any, Dict, List, Optional, Sequence, Tuple

from lxml import etree
from PIL import Image, ImageDraw

import time_utils

try:
    import auth as _auth_mod
    PROGRAM_FULL_NAMES: Dict[str, str] = dict(getattr(_auth_mod, "PROGRAM_FULL_NAMES", {}))
except Exception:
    PROGRAM_FULL_NAMES = {
        "EE": "Electrical Engineering",
        "ECE": "Electronics Engineering",
        "ME": "Mechanical Engineering",
        "CE": "Civil Engineering",
        "GE": "Geodetic Engineering",
        "MinE": "Mining Engineering",
        "BSGeo": "Geology",
        "SE": "Sanitary Engineering",
        "ABE": "Agricultural and Biosystems Engineering",
    }

# ---------------------------------------------------------------------------
# Constants & XML Namespaces
# ---------------------------------------------------------------------------

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))

TEMPLATE_CANDIDATES: Tuple[str, ...] = (
    os.path.join(_BASE_DIR, "samples", "NOTICE-OF-SCHOLASTIC-DELINQUENCY_OUR (1).docx"),
    os.path.join(_BASE_DIR, "templates", "forms", "NOTICE-OF-SCHOLASTIC-DELINQUENCY_OUR.docx"),
    os.path.join("samples", "NOTICE-OF-SCHOLASTIC-DELINQUENCY_OUR (1).docx"),
    os.path.join("templates", "forms", "NOTICE-OF-SCHOLASTIC-DELINQUENCY_OUR.docx"),
)

DEFAULT_DEAN_NAME = "DR. JOIE D. CATAYTAY"
DEFAULT_COLLEGE_NAME = "College of Engineering"

STATUS_WARNING = "Warning"
STATUS_PROBATION = "Probation"
STATUS_DISMISSED = "Dismissed from the Academic Unit"
STATUS_GOOD_STANDING = "Good Standing"

# Sub-basis keys mapped to template paragraph indices (word/document.xml <w:body>/<w:p>)
SUB_BASIS_PARAGRAPHS: Dict[str, int] = {
    "probation_after_warning": 17,
    "probation_passing_lt_50": 18,
    "dismissed_after_probation": 20,
    "dismissed_3_subjects_2_consec": 21,
    "dismissed_gt_75_pct": 22,
    "dismissed_100_pct": 23,
}

SUB_BASIS_LABELS: Dict[str, str] = {
    "probation_after_warning": (
        "Failure in 25%-50% of the total number of academic units enrolled "
        "in the last semester after a Warning status."
    ),
    "probation_passing_lt_50": (
        "Obtaining passing grades in less than 50% of the total number of "
        "academic units enrolled in the last semester."
    ),
    "dismissed_after_probation": (
        "Failure in more than 50% of the total number of academic units "
        "enrolled in the last semester, after being on Probation."
    ),
    "dismissed_3_subjects_2_consec": (
        "Failure in 3 subjects for 2 consecutive semesters"
    ),
    "dismissed_gt_75_pct": (
        "Failure in more than 75% of the total number of academic units "
        "enrolled in the last semester"
    ),
    "dismissed_100_pct": (
        "Failure in 100% of academic units enrolled in the last semester"
    ),
}

ADVISORY_MAP: Dict[str, Tuple[str, str, int]] = {
    STATUS_WARNING: (
        "normal_load",
        "Carry a normal academic load for the current semester.",
        26,
    ),
    STATUS_PROBATION: (
        "limited_load_75",
        "Carry only a limited load of not more than 75% of the regular load for the current semester.",
        27,
    ),
    STATUS_DISMISSED: (
        "report_ugto",
        "Report to the University Guidance and Testing Office (UGTO) for evaluation to qualify for another field of study.",
        28,
    ),
}

NS_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
NS_V = "urn:schemas-microsoft-com:vml"
NS_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
NS_CT = "http://schemas.openxmlformats.org/package/2006/content-types"
REL_TYPE_IMAGE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

CHECKED_LG_MEDIA_NAME = "nsd_checked_lg.png"
CHECKED_SM_MEDIA_NAME = "nsd_checked_sm.png"


# ---------------------------------------------------------------------------
# General Helpers
# ---------------------------------------------------------------------------

def resolve_template_path() -> str:
    """Locate the official USeP Notice of Scholastic Delinquency `.docx` template."""
    for candidate in TEMPLATE_CANDIDATES:
        if os.path.isfile(candidate):
            return os.path.abspath(candidate)
    raise FileNotFoundError(
        "Official Notice of Scholastic Delinquency template not found. "
        "Checked: " + ", ".join(TEMPLATE_CANDIDATES)
    )


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _normalize_status(raw: Any) -> str:
    text = str(raw or "").strip()
    low = text.lower()
    if not low or "good" in low:
        return STATUS_GOOD_STANDING
    if "dismiss" in low:
        return STATUS_DISMISSED
    if "probat" in low:
        return STATUS_PROBATION
    if "warn" in low:
        return STATUS_WARNING
    return text


def _normalize_program_key(program_code: Any) -> str:
    raw = str(program_code or "").strip()
    if not raw:
        return ""
    if raw in PROGRAM_FULL_NAMES:
        return raw
    upper = raw.upper()
    for key in PROGRAM_FULL_NAMES:
        if key.upper() == upper:
            return key
    if upper.startswith("BS") and len(upper) > 2:
        stripped = raw[2:].strip()
        for key in PROGRAM_FULL_NAMES:
            if key.upper() == stripped.upper():
                return key
    return raw


def _resolve_program_full_name(program_code: Any) -> str:
    raw = str(program_code or "").strip()
    if not raw:
        return ""
    if raw.lower().startswith("bachelor of science"):
        return raw
    norm = _normalize_program_key(raw)
    name = PROGRAM_FULL_NAMES.get(norm)
    if not name:
        for k, v in PROGRAM_FULL_NAMES.items():
            if k.lower() == raw.lower():
                name = v
                break
    if name:
        return f"Bachelor of Science in {name}"
    if raw.upper().startswith("BS") and len(raw) > 2:
        return raw
    return raw


def _format_year_level(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if s.isdigit():
        n = int(s)
        suffix = "th"
        if n % 100 not in (11, 12, 13):
            suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
        return f"{n}{suffix} Year"
    return s


def _format_semester_display(sem: str) -> str:
    s = str(sem or "").strip()
    if not s:
        return ""
    low = s.lower()
    if any(tok in low for tok in ("semester", "midyear", "summer", "term")):
        return s
    if s in ("1st", "2nd", "3rd"):
        return f"{s} Semester"
    return s


def _sanitize_ref_token(val: Any, fallback: str = "NA") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9-]+", "-", str(val or "").strip()).strip("-")
    return cleaned or fallback


def _is_failed_enrollment(enr: Dict[str, Any]) -> bool:
    if not isinstance(enr, dict):
        return False
    if enr.get("is_failed") is True:
        return True
    status = str(enr.get("status") or enr.get("remark") or enr.get("remarks") or "").strip().upper()
    if "FAIL" in status:
        return True
    grade_raw = str(enr.get("grade") or enr.get("final_grade") or "").strip().upper()
    if grade_raw in ("5", "5.0", "5.00", "F", "FAILED"):
        return True
    try:
        num = float(grade_raw)
        if num > 3.0:
            return True
    except (TypeError, ValueError):
        pass
    return False


def _extract_failed_courses_summary(latest_term: Optional[Dict[str, Any]], tor: Dict[str, Any]) -> str:
    items: List[str] = []
    if isinstance(latest_term, dict):
        for enr in latest_term.get("enrollments") or []:
            if _is_failed_enrollment(enr):
                code = str(enr.get("course_code") or enr.get("code") or enr.get("course_id") or "").strip()
                grade = str(enr.get("transmuted_grade") or enr.get("grade") or enr.get("final_grade") or "").strip()
                if code:
                    items.append(f"{code} ({grade})" if grade else code)
    if not items:
        raw_failed = tor.get("failed_courses") or []
        if isinstance(raw_failed, (list, tuple)):
            for c in raw_failed:
                cs = str(c).strip()
                if cs:
                    items.append(cs)
    return ", ".join(items)


def _count_failed_subjects(term: Optional[Dict[str, Any]]) -> int:
    if not isinstance(term, dict):
        return 0
    return sum(1 for enr in (term.get("enrollments") or []) if _is_failed_enrollment(enr))


def _resolve_dean_name(all_users: Optional[Dict[str, Any]]) -> str:
    if not isinstance(all_users, dict) or not all_users:
        return DEFAULT_DEAN_NAME

    preferred: Optional[str] = None
    fallback: Optional[str] = None
    for uname, user in all_users.items():
        if not isinstance(user, dict):
            continue
        roles = [str(r).strip().lower() for r in (user.get("workflow_roles") or [])]
        if "dean" not in roles:
            continue
        full_name = str(user.get("full_name") or "").strip()
        if not full_name:
            continue
        uname_l = str(uname).strip().lower()
        is_admin = bool(user.get("is_admin")) or uname_l == "admin" or "admin" in roles
        if not is_admin:
            preferred = full_name
            break
        if fallback is None:
            fallback = full_name
    return preferred or fallback or DEFAULT_DEAN_NAME


def _resolve_program_head_name(all_users: Optional[Dict[str, Any]], program_code: str) -> str:
    if not isinstance(all_users, dict) or not all_users:
        return ""
    norm_prog = _normalize_program_key(program_code).upper()
    fallback = ""
    for uname, user in all_users.items():
        if not isinstance(user, dict):
            continue
        roles = [str(r).strip().lower() for r in (user.get("workflow_roles") or [])]
        if "program_head" not in roles:
            continue
        full_name = str(user.get("full_name") or "").strip()
        if not full_name:
            continue
        uname_l = str(uname).strip().lower()
        is_admin = bool(user.get("is_admin")) or uname_l == "admin" or "admin" in roles
        progs = [_normalize_program_key(p).upper() for p in (user.get("program_codes") or [])]
        if norm_prog and norm_prog in progs and not is_admin:
            return full_name
        if not is_admin and not fallback:
            fallback = full_name
    return fallback


def _derive_sub_bases(
    status: str,
    tor: Dict[str, Any],
    latest_term: Optional[Dict[str, Any]],
    prev_term: Optional[Dict[str, Any]],
    units_failed: float,
    non_drp_units: float,
    failed_pct: float,
    passed_pct: float,
) -> List[str]:
    norm_status = _normalize_status(status)

    # Prefer explicit precomputed sub-bases if provided and valid for this tier
    explicit = tor.get("delinquency_sub_bases")
    if not explicit and isinstance(latest_term, dict):
        explicit = latest_term.get("delinquency_sub_bases")
    if isinstance(explicit, (list, tuple)):
        valid_prefix = (
            "probation_" if norm_status == STATUS_PROBATION
            else "dismissed_" if norm_status == STATUS_DISMISSED
            else ""
        )
        filtered = [
            str(x).strip()
            for x in explicit
            if str(x).strip() in SUB_BASIS_PARAGRAPHS
            and (not valid_prefix or str(x).strip().startswith(valid_prefix))
        ]
        if filtered:
            return list(dict.fromkeys(filtered))

    prev_status = ""
    if isinstance(prev_term, dict):
        prev_status = _normalize_status(
            prev_term.get("delinquency_status") or prev_term.get("delinquency_tier")
        )
    elif isinstance(tor.get("latest_previous_term_comparison"), dict):
        trans = str(tor["latest_previous_term_comparison"].get("delinquency_transition") or "")
        if "->" in trans:
            prev_status = _normalize_status(trans.split("->", 1)[0].strip())
        elif "\u2192" in trans:
            prev_status = _normalize_status(trans.split("\u2192", 1)[0].strip())

    bases: List[str] = []
    if norm_status == STATUS_PROBATION:
        if prev_status == STATUS_WARNING:
            bases.append("probation_after_warning")
        if passed_pct < 50.0 or failed_pct > 50.0:
            bases.append("probation_passing_lt_50")
        if not bases:
            bases.append("probation_passing_lt_50")
    elif norm_status == STATUS_DISMISSED:
        if (non_drp_units > 0 and units_failed >= non_drp_units - 1e-6) or failed_pct >= 99.9:
            bases.append("dismissed_100_pct")
        elif failed_pct > 75.0:
            bases.append("dismissed_gt_75_pct")
        if prev_status == STATUS_PROBATION and failed_pct > 50.0:
            bases.append("dismissed_after_probation")
        curr_failed_cnt = _count_failed_subjects(latest_term)
        prev_failed_cnt = _count_failed_subjects(prev_term)
        if curr_failed_cnt >= 3 and prev_failed_cnt >= 3:
            bases.append("dismissed_3_subjects_2_consec")
        if not bases:
            bases.append("dismissed_gt_75_pct")
    return bases


def _effective_sub_bases_for_render(status: str, fields: Dict[str, Any]) -> List[str]:
    norm_status = _normalize_status(status)
    raw = fields.get("delinquency_sub_bases") or []
    if isinstance(raw, str):
        raw = [x.strip() for x in raw.split(",") if x.strip()]
    if norm_status == STATUS_PROBATION:
        chosen = [k for k in raw if k in ("probation_after_warning", "probation_passing_lt_50")]
        return chosen or ["probation_passing_lt_50"]
    if norm_status == STATUS_DISMISSED:
        chosen = [
            k for k in raw
            if k in (
                "dismissed_after_probation",
                "dismissed_3_subjects_2_consec",
                "dismissed_gt_75_pct",
                "dismissed_100_pct",
            )
        ]
        return chosen or ["dismissed_gt_75_pct"]
    return []


def _latin1(val: Any) -> str:
    txt = str(val if val is not None else "")
    replacements = {
        "\u2013": "-",
        "\u2014": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2022": "*",
        "\u2026": "...",
        "\u2192": "->",
        "\u00a0": " ",
        "\u2265": ">=",
        "\u2264": "<=",
    }
    for src, dst in replacements.items():
        txt = txt.replace(src, dst)
    return txt.encode("latin-1", "replace").decode("latin-1")


# ---------------------------------------------------------------------------
# 1. Preview Fields Builder
# ---------------------------------------------------------------------------

def build_notice_preview_fields(
    tor: Dict[str, Any],
    issuer: Dict[str, Any],
    all_users: Optional[Dict[str, Any]] = None,
    existing_notices: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Build auto-populated + editable blank fields for the Notice review modal & exporters."""
    tor = tor or {}
    issuer = issuer or {}

    terms = [t for t in (tor.get("terms") or []) if isinstance(t, dict)]
    active_terms = [t for t in terms if not t.get("is_loa_term")]
    latest_term = active_terms[-1] if active_terms else None
    prev_term = active_terms[-2] if len(active_terms) >= 2 else None

    student_id = str(tor.get("student_id") or "").strip()
    student_name = str(tor.get("student_name") or "").strip()
    program_code = str(tor.get("program_code") or "").strip()
    program_full_name = _resolve_program_full_name(program_code)
    year_level = _format_year_level(tor.get("year_level"))
    standing = str(tor.get("standing") or tor.get("current_standing") or "").strip()

    academic_year = str(
        (latest_term.get("academic_year") if latest_term else "")
        or tor.get("latest_academic_year")
        or tor.get("academic_year")
        or ""
    ).strip()
    semester = str(
        (latest_term.get("semester") if latest_term else "")
        or tor.get("latest_semester")
        or tor.get("semester")
        or ""
    ).strip()

    issue_date_pst = time_utils.now_manila().strftime("%B %d, %Y")
    raw_status = (
        tor.get("delinquency_status")
        or tor.get("delinquency_tier")
        or tor.get("current_delinquency_status")
        or tor.get("current_delinquency")
        or (latest_term.get("delinquency_status") if latest_term else None)
        or (latest_term.get("delinquency_tier") if latest_term else None)
        or STATUS_GOOD_STANDING
    )
    delinquency_status = _normalize_status(raw_status)

    if latest_term is not None:
        units_enrolled = round(_safe_float(latest_term.get("units_enrolled")), 1)
        units_earned = round(_safe_float(latest_term.get("units_earned")), 1)
        units_failed = round(_safe_float(latest_term.get("units_failed")), 1)
        units_inc = round(_safe_float(latest_term.get("units_inc")), 1)
        units_dropped = round(_safe_float(latest_term.get("units_dropped")), 1)
        non_drp_units = max(0.0, units_enrolled - units_dropped)
        denom = non_drp_units if non_drp_units > 0 else units_enrolled
        if latest_term.get("failed_pct") is not None:
            failed_pct = round(_safe_float(latest_term.get("failed_pct")), 1)
        else:
            failed_pct = round((units_failed / denom) * 100.0, 1) if denom > 0 else 0.0
        if latest_term.get("passed_pct") is not None:
            passed_pct = round(_safe_float(latest_term.get("passed_pct")), 1)
        else:
            passed_pct = round((units_earned / denom) * 100.0, 1) if denom > 0 else 0.0
        term_gwa = latest_term.get("term_gwa")
    else:
        units_enrolled = round(_safe_float(tor.get("units_enrolled")), 1)
        units_earned = round(_safe_float(tor.get("total_units_earned")), 1)
        units_failed = round(_safe_float(tor.get("total_units_failed")), 1)
        units_inc = round(_safe_float(tor.get("total_units_inc")), 1)
        units_dropped = round(_safe_float(tor.get("total_units_dropped")), 1)
        non_drp_units = max(0.0, units_enrolled - units_dropped)
        denom = non_drp_units if non_drp_units > 0 else units_enrolled
        failed_pct = round(_safe_float(tor.get("failed_pct")), 1) if tor.get("failed_pct") is not None else (
            round((units_failed / denom) * 100.0, 1) if denom > 0 else 0.0
        )
        passed_pct = round(_safe_float(tor.get("passed_pct")), 1) if tor.get("passed_pct") is not None else (
            round((units_earned / denom) * 100.0, 1) if denom > 0 else 0.0
        )
        term_gwa = tor.get("term_gwa")

    cgwa = tor.get("cgwa")
    failed_courses_summary = _extract_failed_courses_summary(latest_term, tor)

    prior_term_standing = ""
    if prev_term is not None:
        p_stand = str(prev_term.get("standing") or "").strip()
        p_del = _normalize_status(prev_term.get("delinquency_status") or prev_term.get("delinquency_tier"))
        p_lbl = str(prev_term.get("term_label") or f"{prev_term.get('semester', '')} {prev_term.get('academic_year', '')}").strip()
        parts = [p for p in (p_lbl, p_stand, p_del) if p]
        prior_term_standing = " | ".join(parts)
    elif isinstance(tor.get("latest_previous_term_comparison"), dict):
        prior_term_standing = str(
            tor["latest_previous_term_comparison"].get("delinquency_transition")
            or tor["latest_previous_term_comparison"].get("standing_transition")
            or ""
        ).strip()

    sub_bases = _derive_sub_bases(
        delinquency_status,
        tor,
        latest_term,
        prev_term,
        units_failed,
        non_drp_units,
        failed_pct,
        passed_pct,
    )

    adv_tuple = ADVISORY_MAP.get(delinquency_status)
    advisory_code = adv_tuple[0] if adv_tuple else ""
    advisory_label = adv_tuple[1] if adv_tuple else ""

    seq_num = len(existing_notices) + 1 if existing_notices else 1
    ref_ay = _sanitize_ref_token(academic_year.replace(" ", ""), "AY")
    ref_sid = _sanitize_ref_token(student_id, "SID")
    reference_no = f"NSD-{ref_ay}-{ref_sid}-{seq_num:02d}"

    dean_name = _resolve_dean_name(all_users)
    program_head_name = _resolve_program_head_name(all_users, program_code)
    adviser_name = str(tor.get("adviser_name") or "").strip()
    released_by = str(issuer.get("full_name") or issuer.get("username") or "").strip()

    return {
        "student_id": student_id,
        "student_name": student_name,
        "program_code": program_code,
        "program_full_name": program_full_name,
        "year_level": year_level,
        "standing": standing,
        "academic_year": academic_year,
        "semester": semester,
        "issue_date_pst": issue_date_pst,
        "released_date_pst": issue_date_pst,
        "delinquency_status": delinquency_status,
        "delinquency_sub_bases": sub_bases,
        "advisory_code": advisory_code,
        "advisory_label": advisory_label,
        "units_enrolled": units_enrolled,
        "units_earned": units_earned,
        "units_failed": units_failed,
        "units_inc": units_inc,
        "units_dropped": units_dropped,
        "failed_pct": failed_pct,
        "passed_pct": passed_pct,
        "term_gwa": term_gwa,
        "cgwa": cgwa,
        "failed_courses_summary": failed_courses_summary,
        "prior_term_standing": prior_term_standing,
        "reference_no": reference_no,
        "dean_name": dean_name,
        "college_name": DEFAULT_COLLEGE_NAME,
        "program_head_name": program_head_name,
        "adviser_name": adviser_name,
        "released_by": released_by,
        # Editable blank supplementary fields
        "guardian_name": "",
        "guardian_address": "",
        "consultation_schedule": "",
        "advising_remarks": "",
        # LOA-adjusted residency breakdown fields
        "counted_residency_years": tor.get("counted_residency_years", tor.get("residency_years")),
        "loa_excluded_years": tor.get("loa_excluded_years", 0.0),
        "calendar_span_years": tor.get("calendar_span_years", tor.get("residency_years")),
        "residency_breakdown_label": tor.get("residency_breakdown_label", ""),
    }


# ---------------------------------------------------------------------------
# Checkbox PNG Generators (matching exact template dimensions)
# ---------------------------------------------------------------------------

def _make_checked_square_png(size: Tuple[int, int] = (33, 33)) -> bytes:
    """Crisp checked square checkbox PNG matching official template `image3.png`/`image5.png`."""
    scale = 4
    w, h = size[0] * scale, size[1] * scale
    img = Image.new("RGBA", (w, h), (255, 255, 255, 0))
    draw = ImageDraw.Draw(img)

    pad = 1 * scale
    border = 4 * scale
    # White interior with crisp black outer border
    draw.rectangle(
        [pad, pad, w - pad - 1, h - pad - 1],
        fill=(255, 255, 255, 255),
        outline=(0, 0, 0, 255),
        width=border,
    )
    # Bold checkmark stroke inside the box
    pts = [
        (int(w * 0.22), int(h * 0.53)),
        (int(w * 0.43), int(h * 0.74)),
        (int(w * 0.80), int(h * 0.26)),
    ]
    draw.line(pts, fill=(0, 0, 0, 255), width=max(2, int(4.5 * scale)), joint="curve")

    out = img.resize(size, Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue()


def _make_checked_circle_png(size: Tuple[int, int] = (25, 25)) -> bytes:
    """Crisp selected circular checkbox PNG matching official template `image4.png`."""
    scale = 4
    w, h = size[0] * scale, size[1] * scale
    img = Image.new("RGBA", (w, h), (255, 255, 255, 0))
    draw = ImageDraw.Draw(img)

    pad = 1 * scale
    border = max(2, int(1.8 * scale))
    draw.ellipse(
        [pad, pad, w - pad - 1, h - pad - 1],
        fill=(255, 255, 255, 255),
        outline=(0, 0, 0, 255),
        width=border,
    )
    # Bold filled inner dot for unmistakable radio/sub-basis selection
    inner_pad = int(w * 0.24)
    draw.ellipse(
        [inner_pad, inner_pad, w - inner_pad - 1, h - inner_pad - 1],
        fill=(0, 0, 0, 255),
    )

    out = img.resize(size, Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# OOXML Editing Helpers (preserving pPr, drawings, headers, footers, fonts)
# ---------------------------------------------------------------------------

def _make_run(
    text: str,
    *,
    font: str = "Cambria",
    sz_half_pt: int = 22,
    bold: bool = False,
    underline: bool = False,
    color: Optional[str] = None,
    spacing: Optional[int] = None,
    is_tab: bool = False,
) -> etree._Element:
    r = etree.Element(f"{{{NS_W}}}r")
    rpr = etree.SubElement(r, f"{{{NS_W}}}rPr")
    rfonts = etree.SubElement(rpr, f"{{{NS_W}}}rFonts")
    rfonts.set(f"{{{NS_W}}}ascii", font)
    rfonts.set(f"{{{NS_W}}}hAnsi", font)
    rfonts.set(f"{{{NS_W}}}cs", font)
    if bold:
        etree.SubElement(rpr, f"{{{NS_W}}}b")
        etree.SubElement(rpr, f"{{{NS_W}}}bCs")
    if color:
        c_el = etree.SubElement(rpr, f"{{{NS_W}}}color")
        c_el.set(f"{{{NS_W}}}val", color)
    if spacing is not None:
        sp_el = etree.SubElement(rpr, f"{{{NS_W}}}spacing")
        sp_el.set(f"{{{NS_W}}}val", str(spacing))
    sz = etree.SubElement(rpr, f"{{{NS_W}}}sz")
    sz.set(f"{{{NS_W}}}val", str(sz_half_pt))
    szcs = etree.SubElement(rpr, f"{{{NS_W}}}szCs")
    szcs.set(f"{{{NS_W}}}val", str(sz_half_pt))
    if underline:
        u_el = etree.SubElement(rpr, f"{{{NS_W}}}u")
        u_el.set(f"{{{NS_W}}}val", "single")

    if is_tab:
        etree.SubElement(r, f"{{{NS_W}}}tab")
    else:
        t = etree.SubElement(r, f"{{{NS_W}}}t")
        if text != text.strip() or "  " in text:
            t.set(XML_SPACE, "preserve")
        t.text = text
    return r


def _clear_paragraph_content(p_el: etree._Element) -> None:
    """Remove all children of `<w:p>` except `<w:pPr>`."""
    for child in list(p_el):
        if etree.QName(child).localname != "pPr":
            p_el.remove(child)


def _pad_field(val: str, min_chars: int) -> str:
    txt = str(val or "").strip()
    if len(txt) < min_chars:
        return txt + (" " * (min_chars - len(txt)))
    return txt


def _fit_half_pt(text: str, base: int = 22, thresholds: Sequence[Tuple[int, int]] = ()) -> int:
    length = len(text or "")
    sz = base
    for max_len, target_sz in thresholds:
        if length > max_len:
            sz = target_sz
    return sz


def _swap_paragraph_checkbox_rid(p_el: etree._Element, new_rid: str) -> int:
    """Swap checkbox image rId on both DrawingML (`a:blip`) and VML (`v:imagedata`)."""
    swapped = 0
    for blip in p_el.findall(f".//{{{NS_A}}}blip"):
        attr = f"{{{NS_R}}}embed"
        if attr in blip.attrib:
            blip.set(attr, new_rid)
            swapped += 1
    for imgdata in p_el.findall(f".//{{{NS_V}}}imagedata"):
        attr = f"{{{NS_R}}}id"
        if attr in imgdata.attrib:
            imgdata.set(attr, new_rid)
            swapped += 1
    return swapped


def _ensure_png_content_type(ct_xml: bytes) -> bytes:
    root = etree.fromstring(ct_xml)
    for d in root.findall(f"{{{NS_CT}}}Default"):
        if str(d.get("Extension") or "").lower() == "png":
            return ct_xml
    el = etree.SubElement(root, f"{{{NS_CT}}}Default")
    el.set("Extension", "png")
    el.set("ContentType", "image/png")
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _add_checked_image_rels(rels_xml: bytes) -> Tuple[bytes, str, str]:
    root = etree.fromstring(rels_xml)
    existing_nums: List[int] = []
    for rel in root.findall(f"{{{NS_REL}}}Relationship"):
        rid = str(rel.get("Id") or "")
        m = re.match(r"^rId(\d+)$", rid)
        if m:
            existing_nums.append(int(m.group(1)))
    next_num = (max(existing_nums) if existing_nums else 10) + 1
    rid_lg = f"rId{next_num}"
    rid_sm = f"rId{next_num + 1}"

    rel_lg = etree.SubElement(root, f"{{{NS_REL}}}Relationship")
    rel_lg.set("Id", rid_lg)
    rel_lg.set("Type", REL_TYPE_IMAGE)
    rel_lg.set("Target", f"media/{CHECKED_LG_MEDIA_NAME}")

    rel_sm = etree.SubElement(root, f"{{{NS_REL}}}Relationship")
    rel_sm.set("Id", rid_sm)
    rel_sm.set("Type", REL_TYPE_IMAGE)
    rel_sm.set("Target", f"media/{CHECKED_SM_MEDIA_NAME}")

    return (
        etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True),
        rid_lg,
        rid_sm,
    )


def _replace_p09(p_el: etree._Element, student_display: str, issue_date: str) -> None:
    """P09: `TO\t: <student_display>\tDATE : <issue_date>`"""
    _clear_paragraph_content(p_el)
    student_sz = _fit_half_pt(student_display, base=22, thresholds=((28, 20), (36, 18), (44, 16)))
    date_sz = _fit_half_pt(issue_date, base=22, thresholds=((16, 20), (20, 18)))

    min_student = 28 if student_sz >= 22 else len(student_display)
    p_el.append(_make_run("TO", bold=True, sz_half_pt=22))
    p_el.append(_make_run("", bold=True, sz_half_pt=22, is_tab=True))
    p_el.append(_make_run(":", bold=True, sz_half_pt=22, spacing=-1))
    p_el.append(_make_run(" ", bold=True, sz_half_pt=22, spacing=-4))
    p_el.append(_make_run(_pad_field(student_display, min_student), bold=True, underline=True, sz_half_pt=student_sz))
    p_el.append(_make_run("", bold=True, sz_half_pt=22, is_tab=True))
    p_el.append(_make_run("DATE", bold=True, sz_half_pt=22))
    p_el.append(_make_run(" ", bold=True, sz_half_pt=22, spacing=88))
    p_el.append(_make_run(":", bold=True, sz_half_pt=22))
    p_el.append(_make_run(" ", bold=True, sz_half_pt=22, spacing=-8))
    p_el.append(_make_run(_pad_field(issue_date, 16), bold=True, underline=True, sz_half_pt=date_sz))


def _replace_p10(p_el: etree._Element, program_full: str, year_level: str) -> None:
    """P10: `PROGRAM: <program_full>\tYEAR : <year_level>`"""
    _clear_paragraph_content(p_el)
    prog_sz = _fit_half_pt(program_full, base=22, thresholds=((30, 19), (40, 17), (50, 15)))
    year_sz = _fit_half_pt(year_level, base=22, thresholds=((16, 20),))

    min_prog = 24 if prog_sz >= 22 else len(program_full)
    p_el.append(_make_run("PROGRAM:", bold=True, sz_half_pt=22))
    p_el.append(_make_run(" ", bold=True, sz_half_pt=22))
    p_el.append(_make_run(_pad_field(program_full, min_prog), bold=True, underline=True, sz_half_pt=prog_sz))
    p_el.append(_make_run("", bold=True, sz_half_pt=22, is_tab=True))
    p_el.append(_make_run("YEAR", bold=True, sz_half_pt=22))
    p_el.append(_make_run(" ", bold=True, sz_half_pt=22, spacing=88))
    p_el.append(_make_run(":", bold=True, sz_half_pt=22))
    p_el.append(_make_run(" ", bold=True, sz_half_pt=22, spacing=-8))
    p_el.append(_make_run(_pad_field(year_level, 14), bold=True, underline=True, sz_half_pt=year_sz))


def _replace_p12(p_el: etree._Element, semester: str, academic_year: str) -> None:
    """P12: keep exact intro sentence and replace `_____Semester, AY _______ ___________`."""
    _clear_paragraph_content(p_el)
    sem_disp = _format_semester_display(semester) or "____________"
    ay_disp = str(academic_year or "").strip() or "____________"
    intro = (
        "You are hereby informed that based on your academic records and in "
        "adherence to the university policy on Scholastic Delinquency, your status for "
    )
    p_el.append(_make_run(intro, bold=False, sz_half_pt=22))
    p_el.append(_make_run(f" {sem_disp}, AY {ay_disp} ", bold=True, underline=True, sz_half_pt=22))


def _replace_p33(p_el: etree._Element, dean_name: str) -> None:
    """P33: replace `<Name of Dean>`."""
    _clear_paragraph_content(p_el)
    p_el.append(_make_run(str(dean_name or DEFAULT_DEAN_NAME).strip(), bold=True, sz_half_pt=22))


def _replace_p34(p_el: etree._Element, college_name: str) -> None:
    """P34: replace `<Name of College>` preserving `Dean, `."""
    _clear_paragraph_content(p_el)
    p_el.append(_make_run("Dean, ", bold=False, sz_half_pt=22))
    p_el.append(_make_run(str(college_name or DEFAULT_COLLEGE_NAME).strip(), bold=False, sz_half_pt=22))


def _replace_p36(p_el: etree._Element, released_by: str, released_date: str) -> None:
    """P36: fill `released_by` and `released_date_pst` on the signature release blanks."""
    _clear_paragraph_content(p_el)
    rel_name = str(released_by or "").strip()
    rel_date = str(released_date or "").strip()
    p_el.append(_make_run("Released by:", bold=False, sz_half_pt=20))
    p_el.append(_make_run(" ", bold=False, sz_half_pt=20))
    p_el.append(_make_run(f" {_pad_field(rel_name, 34)} ", bold=False, underline=True, sz_half_pt=20))
    p_el.append(_make_run("  Date: ", bold=False, sz_half_pt=20))
    p_el.append(_make_run(f" {_pad_field(rel_date, 20)} ", bold=False, underline=True, sz_half_pt=20))


def _build_supplementary_note_lines(fields: Dict[str, Any]) -> List[str]:
    parts: List[str] = []
    ref_no = str(fields.get("reference_no") or "").strip()
    if ref_no:
        parts.append(f"Ref. No.: {ref_no}")
    failed_summary = str(fields.get("failed_courses_summary") or "").strip()
    if failed_summary:
        parts.append(f"Failed Courses: {failed_summary}")
    guardian_name = str(fields.get("guardian_name") or "").strip()
    guardian_addr = str(fields.get("guardian_address") or "").strip()
    if guardian_name and guardian_addr:
        parts.append(f"Parent/Guardian: {guardian_name} ({guardian_addr})")
    elif guardian_name:
        parts.append(f"Parent/Guardian: {guardian_name}")
    elif guardian_addr:
        parts.append(f"Guardian Address: {guardian_addr}")
    sched = str(fields.get("consultation_schedule") or "").strip()
    if sched:
        parts.append(f"Consultation Schedule: {sched}")
    remarks = str(fields.get("advising_remarks") or "").strip()
    if remarks:
        parts.append(f"Advising Remarks: {remarks}")
    return parts


def _make_reference_note_paragraph(lines: Sequence[str]) -> etree._Element:
    p = etree.Element(f"{{{NS_W}}}p")
    ppr = etree.SubElement(p, f"{{{NS_W}}}pPr")
    pbdr = etree.SubElement(ppr, f"{{{NS_W}}}pBdr")
    top = etree.SubElement(pbdr, f"{{{NS_W}}}top")
    top.set(f"{{{NS_W}}}val", "single")
    top.set(f"{{{NS_W}}}sz", "4")
    top.set(f"{{{NS_W}}}space", "3")
    top.set(f"{{{NS_W}}}color", "CBD5E1")

    spacing = etree.SubElement(ppr, f"{{{NS_W}}}spacing")
    spacing.set(f"{{{NS_W}}}before", "120")
    spacing.set(f"{{{NS_W}}}after", "0")
    spacing.set(f"{{{NS_W}}}line", "210")
    spacing.set(f"{{{NS_W}}}lineRule", "auto")

    ind = etree.SubElement(ppr, f"{{{NS_W}}}ind")
    ind.set(f"{{{NS_W}}}left", "100")

    joined = "  |  ".join(lines)
    p.append(_make_run("Record Note — ", font="Cambria", sz_half_pt=17, bold=True, color="475569"))
    p.append(_make_run(joined, font="Cambria", sz_half_pt=17, bold=False, color="475569"))
    return p


def _merged_fields(tor: Dict[str, Any], fields: Dict[str, Any]) -> Dict[str, Any]:
    base = build_notice_preview_fields(tor or {}, {}, all_users=None, existing_notices=None)
    merged = copy.deepcopy(base)
    for k, v in (fields or {}).items():
        if v is not None:
            merged[k] = v
    merged["delinquency_status"] = _normalize_status(merged.get("delinquency_status"))
    if not merged.get("program_full_name") and merged.get("program_code"):
        merged["program_full_name"] = _resolve_program_full_name(merged.get("program_code"))
    if not merged.get("year_level") and (tor or {}).get("year_level"):
        merged["year_level"] = _format_year_level(tor.get("year_level"))
    if not merged.get("released_date_pst"):
        merged["released_date_pst"] = merged.get("issue_date_pst") or time_utils.now_manila().strftime("%B %d, %Y")
    return merged


# ---------------------------------------------------------------------------
# 2. DOCX Exporter (1:1 Template Clone)
# ---------------------------------------------------------------------------

def generate_delinquency_notice_docx(tor: Dict[str, Any], fields: Dict[str, Any]) -> bytes:
    """
    Generate an official Notice of Scholastic Delinquency `.docx` by cloning the exact
    USeP OUR template ZIP in memory and editing only target text runs and active checkboxes.
    Never injects any signature image.
    """
    template_path = resolve_template_path()
    f = _merged_fields(tor, fields)

    status = _normalize_status(f.get("delinquency_status"))
    active_sub_bases = _effective_sub_bases_for_render(status, f)

    student_name = str(f.get("student_name") or "").strip()
    student_id = str(f.get("student_id") or "").strip()
    if student_name and student_id:
        student_display = f"{student_name} ({student_id})"
    else:
        student_display = student_name or student_id

    program_full = str(f.get("program_full_name") or _resolve_program_full_name(f.get("program_code"))).strip()
    year_level = _format_year_level(f.get("year_level"))
    semester = str(f.get("semester") or "").strip()
    academic_year = str(f.get("academic_year") or "").strip()
    issue_date = str(f.get("issue_date_pst") or time_utils.now_manila().strftime("%B %d, %Y")).strip()
    dean_name = str(f.get("dean_name") or DEFAULT_DEAN_NAME).strip()
    college_name = str(f.get("college_name") or DEFAULT_COLLEGE_NAME).strip()
    released_by = str(f.get("released_by") or "").strip()
    released_date = str(f.get("released_date_pst") or issue_date).strip()

    checked_lg_png = _make_checked_square_png((33, 33))
    checked_sm_png = _make_checked_circle_png((25, 25))

    out_buf = io.BytesIO()
    with zipfile.ZipFile(template_path, "r") as zin:
        doc_xml = zin.read("word/document.xml")
        rels_xml = zin.read("word/_rels/document.xml.rels")
        ct_xml = zin.read("[Content_Types].xml")

        new_rels_xml, rid_lg, rid_sm = _add_checked_image_rels(rels_xml)
        new_ct_xml = _ensure_png_content_type(ct_xml)

        doc_root = etree.fromstring(doc_xml)
        body = doc_root.find(f"{{{NS_W}}}body")
        if body is None:
            raise ValueError("Template word/document.xml is missing <w:body>.")

        paragraphs = body.findall(f"{{{NS_W}}}p")
        if len(paragraphs) < 37:
            raise ValueError(
                f"Unexpected template paragraph count ({len(paragraphs)}); expected >= 37."
            )

        # Text replacements preserving exact paragraph styling/tabs/borders
        _replace_p09(paragraphs[9], student_display, issue_date)
        _replace_p10(paragraphs[10], program_full, year_level)
        _replace_p12(paragraphs[12], semester, academic_year)
        _replace_p33(paragraphs[33], dean_name)
        _replace_p34(paragraphs[34], college_name)
        _replace_p36(paragraphs[36], released_by, released_date)

        # Swap checkboxes ONLY on active tier / sub-basis / advisory paragraphs
        if status == STATUS_WARNING:
            _swap_paragraph_checkbox_rid(paragraphs[15], rid_lg)
            _swap_paragraph_checkbox_rid(paragraphs[26], rid_lg)
        elif status == STATUS_PROBATION:
            _swap_paragraph_checkbox_rid(paragraphs[16], rid_lg)
            _swap_paragraph_checkbox_rid(paragraphs[27], rid_lg)
            for sb_key in active_sub_bases:
                p_idx = SUB_BASIS_PARAGRAPHS.get(sb_key)
                if p_idx is not None and p_idx < len(paragraphs):
                    _swap_paragraph_checkbox_rid(paragraphs[p_idx], rid_sm)
        elif status == STATUS_DISMISSED:
            _swap_paragraph_checkbox_rid(paragraphs[19], rid_lg)
            _swap_paragraph_checkbox_rid(paragraphs[28], rid_lg)
            for sb_key in active_sub_bases:
                p_idx = SUB_BASIS_PARAGRAPHS.get(sb_key)
                if p_idx is not None and p_idx < len(paragraphs):
                    _swap_paragraph_checkbox_rid(paragraphs[p_idx], rid_sm)

        # Append one compact Cambria 8.5pt reference note paragraph when optional info exists
        note_lines = _build_supplementary_note_lines(f)
        if note_lines:
            note_p = _make_reference_note_paragraph(note_lines)
            sect_pr = body.find(f"{{{NS_W}}}sectPr")
            if sect_pr is not None:
                sect_idx = list(body).index(sect_pr)
                body.insert(sect_idx, note_p)
            else:
                body.append(note_p)

        new_doc_xml = etree.tostring(
            doc_root, xml_declaration=True, encoding="UTF-8", standalone=True
        )

        with zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                if item.filename == "word/document.xml":
                    zout.writestr(item, new_doc_xml)
                elif item.filename == "word/_rels/document.xml.rels":
                    zout.writestr(item, new_rels_xml)
                elif item.filename == "[Content_Types].xml":
                    zout.writestr(item, new_ct_xml)
                else:
                    # Copy every header, footer, logo, watermark, font, theme, and XML part verbatim
                    zout.writestr(item, zin.read(item.filename))

            # Add generated checked checkbox assets
            zout.writestr(f"word/media/{CHECKED_LG_MEDIA_NAME}", checked_lg_png)
            zout.writestr(f"word/media/{CHECKED_SM_MEDIA_NAME}", checked_sm_png)

    return out_buf.getvalue()


# ---------------------------------------------------------------------------
# 3. PDF Exporter (LibreOffice headless conversion + crisp fpdf2 A4 fallback)
# ---------------------------------------------------------------------------

def _convert_docx_with_libreoffice(docx_bytes: bytes) -> Optional[bytes]:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return None
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            docx_path = os.path.join(tmpdir, "notice.docx")
            pdf_path = os.path.join(tmpdir, "notice.pdf")
            with open(docx_path, "wb") as fp:
                fp.write(docx_bytes)
            proc = subprocess.run(
                [soffice, "--headless", "--convert-to", "pdf", "--outdir", tmpdir, docx_path],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=45,
                check=False,
            )
            if proc.returncode == 0 and os.path.isfile(pdf_path):
                with open(pdf_path, "rb") as fp:
                    data = fp.read()
                if data.startswith(b"%PDF-"):
                    return data
    except Exception:
        return None
    return None


def _extract_seal_png_bytes() -> Optional[bytes]:
    try:
        tpl_path = resolve_template_path()
        with zipfile.ZipFile(tpl_path, "r") as z:
            if "word/media/image1.png" in z.namelist():
                return z.read("word/media/image1.png")
    except Exception:
        pass
    return None


def _draw_square_checkbox(pdf: Any, x: float, y: float, size: float, checked: bool) -> None:
    pdf.set_draw_color(0, 0, 0)
    pdf.set_fill_color(255, 255, 255)
    pdf.set_line_width(0.45)
    pdf.rect(x, y, size, size, style="DF")
    if checked:
        pdf.set_line_width(0.65)
        pdf.line(x + size * 0.18, y + size * 0.54, x + size * 0.42, y + size * 0.78)
        pdf.line(x + size * 0.42, y + size * 0.78, x + size * 0.84, y + size * 0.22)
    pdf.set_line_width(0.2)


def _draw_circle_checkbox(pdf: Any, x: float, y: float, size: float, checked: bool) -> None:
    pdf.set_draw_color(0, 0, 0)
    pdf.set_fill_color(255, 255, 255)
    pdf.set_line_width(0.32)
    pdf.ellipse(x, y, size, size, style="D")
    if checked:
        pad = size * 0.24
        pdf.set_fill_color(0, 0, 0)
        pdf.ellipse(x + pad, y + pad, size - 2 * pad, size - 2 * pad, style="F")
    pdf.set_line_width(0.2)


def _render_pdf_with_fpdf2(tor: Dict[str, Any], fields: Dict[str, Any]) -> bytes:
    from fpdf import FPDF

    f = _merged_fields(tor, fields)
    status = _normalize_status(f.get("delinquency_status"))
    active_sub_bases = _effective_sub_bases_for_render(status, f)

    student_name = str(f.get("student_name") or "").strip()
    student_id = str(f.get("student_id") or "").strip()
    student_display = f"{student_name} ({student_id})" if (student_name and student_id) else (student_name or student_id)
    program_full = str(f.get("program_full_name") or _resolve_program_full_name(f.get("program_code"))).strip()
    year_level = _format_year_level(f.get("year_level"))
    semester = _format_semester_display(f.get("semester"))
    academic_year = str(f.get("academic_year") or "").strip()
    issue_date = str(f.get("issue_date_pst") or time_utils.now_manila().strftime("%B %d, %Y")).strip()
    dean_name = str(f.get("dean_name") or DEFAULT_DEAN_NAME).strip()
    college_name = str(f.get("college_name") or DEFAULT_COLLEGE_NAME).strip()
    released_by = str(f.get("released_by") or "").strip()
    released_date = str(f.get("released_date_pst") or issue_date).strip()

    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=False)
    pdf.add_page()

    page_w = 210.0
    left_m = 22.0
    right_m = 22.0
    content_w = page_w - left_m - right_m

    # Institutional Top Header
    pdf.set_y(11.0)
    pdf.set_font("Times", "B", 7.5)
    pdf.set_text_color(100, 100, 100)
    pdf.cell(content_w, 4.0, _latin1("UNIVERSITY OF SOUTHEASTERN PHILIPPINES | Page 1 of 1"), align="R")
    pdf.set_draw_color(120, 20, 20)
    pdf.set_line_width(0.35)
    pdf.line(left_m, 16.0, page_w - right_m, 16.0)

    # Seal image (extracted from template word/media/image1.png)
    seal_bytes = _extract_seal_png_bytes()
    if seal_bytes:
        try:
            pdf.image(io.BytesIO(seal_bytes), x=(page_w - 22.0) / 2.0, y=19.5, w=22.0, h=22.0)
        except Exception:
            pass

    pdf.set_text_color(0, 0, 0)
    pdf.set_y(43.5)
    pdf.set_font("Times", "B", 18)
    pdf.cell(content_w, 7.5, _latin1("University of Southeastern Philippines"), align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Times", "I", 12)
    pdf.cell(content_w, 6.0, _latin1("Office of the University Registrar"), align="C", new_x="LMARGIN", new_y="NEXT")

    # Document Title
    pdf.set_y(63.0)
    pdf.set_font("Times", "B", 13.5)
    pdf.cell(content_w, 7.5, _latin1("NOTICE OF SCHOLASTIC DELINQUENCY"), align="C", new_x="LMARGIN", new_y="NEXT")

    # TO / DATE and PROGRAM / YEAR lines
    y_info = 77.0
    col_split = left_m + content_w * 0.61
    pdf.set_draw_color(0, 0, 0)
    pdf.set_line_width(0.25)

    # Row 1: TO / DATE
    pdf.set_xy(left_m, y_info)
    pdf.set_font("Times", "B", 10.5)
    pdf.cell(20.0, 6.0, _latin1("TO       :"))
    val_x = left_m + 20.0
    val_w = col_split - val_x - 3.5
    s_font = 10.0 if len(student_display) <= 32 else (8.8 if len(student_display) <= 42 else 7.8)
    pdf.set_font("Times", "B", s_font)
    pdf.set_xy(val_x, y_info)
    pdf.cell(val_w, 6.0, _latin1(student_display))
    pdf.line(val_x, y_info + 5.6, val_x + val_w, y_info + 5.6)

    pdf.set_xy(col_split, y_info)
    pdf.set_font("Times", "B", 10.5)
    pdf.cell(16.0, 6.0, _latin1("DATE :"))
    d_val_x = col_split + 16.0
    d_val_w = (page_w - right_m) - d_val_x
    pdf.set_font("Times", "B", 9.8 if len(issue_date) <= 18 else 8.8)
    pdf.set_xy(d_val_x, y_info)
    pdf.cell(d_val_w, 6.0, _latin1(issue_date))
    pdf.line(d_val_x, y_info + 5.6, d_val_x + d_val_w, y_info + 5.6)

    # Row 2: PROGRAM / YEAR
    y_info2 = y_info + 8.5
    pdf.set_xy(left_m, y_info2)
    pdf.set_font("Times", "B", 10.5)
    pdf.cell(20.0, 6.0, _latin1("PROGRAM:"))
    p_font = 9.8 if len(program_full) <= 36 else (8.4 if len(program_full) <= 48 else 7.3)
    pdf.set_font("Times", "B", p_font)
    pdf.set_xy(val_x, y_info2)
    pdf.cell(val_w, 6.0, _latin1(program_full))
    pdf.line(val_x, y_info2 + 5.6, val_x + val_w, y_info2 + 5.6)

    pdf.set_xy(col_split, y_info2)
    pdf.set_font("Times", "B", 10.5)
    pdf.cell(16.0, 6.0, _latin1("YEAR :"))
    pdf.set_font("Times", "B", 10.0)
    pdf.set_xy(d_val_x, y_info2)
    pdf.cell(d_val_w, 6.0, _latin1(year_level))
    pdf.line(d_val_x, y_info2 + 5.6, d_val_x + d_val_w, y_info2 + 5.6)

    # Opening paragraph (matching P12 & P13 verbatim)
    y_cur = y_info2 + 15.0
    pdf.set_xy(left_m, y_cur)
    pdf.set_font("Times", "", 10.8)
    intro_line = (
        "        You are hereby informed that based on your academic records and in "
        "adherence to the university policy on Scholastic Delinquency, your status for "
    )
    term_chunk = f"{semester or '______'}, AY {academic_year or '_________'}"
    pdf.write(5.8, _latin1(intro_line))
    pdf.set_font("Times", "BU", 10.8)
    pdf.write(5.8, _latin1(f" {term_chunk} "))
    pdf.ln(6.2)
    pdf.set_x(left_m)
    pdf.set_font("Times", "", 10.8)
    pdf.cell(content_w, 5.5, _latin1("is:"), new_x="LMARGIN", new_y="NEXT")

    y_cur = pdf.get_y() + 5.0
    cb_size_lg = 4.0
    cb_size_sm = 3.0
    indent_tier = left_m + 3.0
    indent_sub = left_m + 14.5
    text_x_tier = indent_tier + 6.5
    text_x_sub = indent_sub + 5.5

    def _draw_tier_row(checked: bool, bold_lead: str, rest: str, gap_after: float = 2.8) -> None:
        nonlocal y_cur
        _draw_square_checkbox(pdf, indent_tier, y_cur + 0.6, cb_size_lg, checked)
        pdf.set_xy(text_x_tier, y_cur)
        pdf.set_font("Times", "B", 10.4)
        lead_w = pdf.get_string_width(_latin1(bold_lead))
        # Render wrapped paragraph with inline bold prefix cleanly
        if lead_w < (page_w - right_m - text_x_tier) * 0.6:
            pdf.write(5.2, _latin1(bold_lead))
            pdf.set_font("Times", "", 10.4)
            # Use multi_cell after checking whether rest fits on same line or needs wrapping
            rem = (page_w - right_m) - pdf.get_x()
            if pdf.get_string_width(_latin1(rest)) <= rem:
                pdf.write(5.2, _latin1(rest))
                y_cur = pdf.get_y() + 5.2 + gap_after
            else:
                # Re-render cleanly from text_x_tier via manual split at word boundary
                pdf.set_xy(text_x_tier, y_cur)
                words = rest.split(" ")
                first_line = ""
                idx_split = 0
                for idx, wd in enumerate(words):
                    cand = (first_line + " " + wd).strip()
                    if lead_w + pdf.get_string_width(_latin1(cand)) <= (page_w - right_m - text_x_tier):
                        first_line = cand
                        idx_split = idx + 1
                    else:
                        break
                pdf.set_font("Times", "B", 10.4)
                pdf.cell(lead_w, 5.2, _latin1(bold_lead))
                pdf.set_font("Times", "", 10.4)
                pdf.cell(0, 5.2, _latin1(first_line), new_x="LMARGIN", new_y="NEXT")
                remaining_txt = " ".join(words[idx_split:]).strip()
                if remaining_txt:
                    pdf.set_x(text_x_tier)
                    pdf.multi_cell(page_w - right_m - text_x_tier, 5.0, _latin1(remaining_txt))
                y_cur = pdf.get_y() + gap_after
        else:
            pdf.multi_cell(page_w - right_m - text_x_tier, 5.2, _latin1(bold_lead + rest))
            y_cur = pdf.get_y() + gap_after

    def _draw_sub_row(sb_key: str, gap_after: float = 1.8) -> None:
        nonlocal y_cur
        checked = sb_key in active_sub_bases
        _draw_circle_checkbox(pdf, indent_sub, y_cur + 0.9, cb_size_sm, checked)
        pdf.set_xy(text_x_sub, y_cur)
        pdf.set_font("Times", "", 9.9)
        pdf.multi_cell(page_w - right_m - text_x_sub, 4.7, _latin1(SUB_BASIS_LABELS[sb_key]))
        y_cur = pdf.get_y() + gap_after

    # WARNING (P15)
    _draw_tier_row(
        status == STATUS_WARNING,
        "WARNING",
        ", due to failure in 25%-50% of the total number of academic units enrolled in the last semester",
        gap_after=3.5,
    )

    # PROBATION (P16 + P17, P18)
    _draw_tier_row(status == STATUS_PROBATION, "PROBATION", ", on the bases of:", gap_after=1.8)
    _draw_sub_row("probation_after_warning", gap_after=1.6)
    _draw_sub_row("probation_passing_lt_50", gap_after=3.5)

    # DISMISSED (P19 + P20..P23)
    _draw_tier_row(status == STATUS_DISMISSED, "DISMISSED", " from the Academic Unit, on the bases of:", gap_after=1.8)
    _draw_sub_row("dismissed_after_probation", gap_after=1.6)
    _draw_sub_row("dismissed_3_subjects_2_consec", gap_after=1.6)
    _draw_sub_row("dismissed_gt_75_pct", gap_after=1.6)
    _draw_sub_row("dismissed_100_pct", gap_after=6.0)

    # Advisories (P25 + P26..P28)
    pdf.set_xy(left_m, y_cur)
    pdf.set_font("Times", "", 10.6)
    pdf.cell(content_w, 5.5, _latin1("On this ground, you are advised to:"), new_x="LMARGIN", new_y="NEXT")
    y_cur = pdf.get_y() + 2.8

    for adv_status in (STATUS_WARNING, STATUS_PROBATION, STATUS_DISMISSED):
        _, adv_text, _ = ADVISORY_MAP[adv_status]
        _draw_square_checkbox(pdf, indent_tier, y_cur + 0.6, cb_size_lg, status == adv_status)
        pdf.set_xy(text_x_tier, y_cur)
        pdf.set_font("Times", "", 10.3)
        pdf.multi_cell(page_w - right_m - text_x_tier, 5.0, _latin1(adv_text))
        y_cur = pdf.get_y() + 2.2

    # Inquiry line (P30)
    y_cur += 4.5
    pdf.set_xy(left_m, y_cur)
    pdf.set_font("Times", "", 10.5)
    pdf.multi_cell(
        content_w,
        5.2,
        _latin1(
            "Should you have any questions and concerns, please do not hesitate "
            "to talk to your Adviser, Program Head, or Dean."
        ),
    )

    # Dean signature block (P33, P34) — intentionally blank signature space
    y_dean = max(pdf.get_y() + 20.0, 218.0)
    dean_x = left_m + content_w * 0.56
    dean_w = (page_w - right_m) - dean_x
    pdf.set_xy(dean_x, y_dean)
    pdf.set_font("Times", "B", 10.8)
    pdf.cell(dean_w, 5.4, _latin1(dean_name), align="L", new_x="LMARGIN", new_y="NEXT")
    pdf.set_xy(dean_x, y_dean + 5.4)
    pdf.set_font("Times", "", 10.3)
    pdf.cell(dean_w, 5.2, _latin1(f"Dean, {college_name}"), align="L")

    # Released by line (P36)
    y_rel = y_dean + 20.0
    pdf.set_xy(left_m, y_rel)
    pdf.set_font("Times", "", 9.8)
    pdf.cell(22.0, 5.4, _latin1("Released by:"))
    rb_x = left_m + 22.0
    rb_w = 72.0
    pdf.set_xy(rb_x, y_rel)
    pdf.cell(rb_w, 5.4, _latin1(released_by))
    pdf.line(rb_x, y_rel + 5.0, rb_x + rb_w, y_rel + 5.0)

    rd_lbl_x = rb_x + rb_w + 5.0
    pdf.set_xy(rd_lbl_x, y_rel)
    pdf.cell(12.0, 5.4, _latin1("Date:"))
    rd_x = rd_lbl_x + 12.0
    rd_w = (page_w - right_m) - rd_x
    pdf.set_xy(rd_x, y_rel)
    pdf.cell(rd_w, 5.4, _latin1(released_date))
    pdf.line(rd_x, y_rel + 5.0, rd_x + rd_w, y_rel + 5.0)

    # Optional compact reference note footer
    note_lines = _build_supplementary_note_lines(f)
    if note_lines:
        y_note = min(y_rel + 11.5, 255.0)
        pdf.set_draw_color(203, 213, 225)
        pdf.set_line_width(0.2)
        pdf.line(left_m, y_note, page_w - right_m, y_note)
        pdf.set_xy(left_m, y_note + 1.5)
        pdf.set_font("Times", "", 7.8)
        pdf.set_text_color(71, 85, 105)
        pdf.multi_cell(content_w, 3.8, _latin1("Record Note -- " + "  |  ".join(note_lines)))
        pdf.set_text_color(0, 0, 0)

    # Institutional Footer (matching word/footer1.xml)
    pdf.set_draw_color(120, 20, 20)
    pdf.set_line_width(0.35)
    pdf.line(left_m, 270.0, page_w - right_m, 270.0)
    pdf.set_xy(left_m, 272.0)
    pdf.set_font("Times", "B", 7.8)
    pdf.set_text_color(120, 20, 20)
    pdf.cell(content_w, 3.8, _latin1("WE BUILD DREAMS WITHOUT LIMITS"), align="L", new_x="LMARGIN", new_y="NEXT")

    pdf.set_text_color(60, 60, 60)
    pdf.set_font("Times", "", 7.5)
    half_w = content_w / 2.0
    pdf.set_xy(left_m, 276.2)
    pdf.cell(half_w, 3.5, _latin1("University of Southeastern Philippines"))
    pdf.cell(half_w, 3.5, _latin1("Telephone: (082) 227-8192 local 239-240"), align="R")
    pdf.set_xy(left_m, 279.6)
    pdf.cell(half_w, 3.5, _latin1("I\u00f1igo St., Bo. Obrero, Davao City"))
    pdf.cell(half_w, 3.5, _latin1("Website: www.usep.edu.ph"), align="R")
    pdf.set_xy(left_m, 283.0)
    pdf.cell(half_w, 3.5, _latin1("Philippines 8000"))
    pdf.cell(half_w, 3.5, _latin1("E-mail: registrar@usep.edu.ph"), align="R")

    out = pdf.output()
    return bytes(out) if not isinstance(out, bytes) else out


def generate_delinquency_notice_pdf(
    tor: Dict[str, Any],
    fields: Dict[str, Any],
    docx_bytes: Optional[bytes] = None,
) -> bytes:
    """
    Generate a Notice of Scholastic Delinquency PDF.
    Uses LibreOffice (`soffice --headless --convert-to pdf`) when available;
    otherwise renders a crisp, white-paper A4 `fpdf2` replica matching the official template.
    """
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if soffice:
        raw_docx = docx_bytes if docx_bytes is not None else generate_delinquency_notice_docx(tor, fields)
        converted = _convert_docx_with_libreoffice(raw_docx)
        if converted:
            return converted
    return _render_pdf_with_fpdf2(tor, fields)
