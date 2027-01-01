"""
approved_syllabus_loader.py
Read-only discovery, sanitized preview, and isolated deep-clone engine for the
"Load Existing Approved Syllabus" feature.

Guarantees:
- Only genuinely approved syllabi (workflow.status == "approved") are discoverable,
  previewable, or cloneable.
- RBAC-enforced program/ownership scoping on every lookup, preview, and clone.
- Preview strictly returns instructional content only (zero student rosters, scores,
  grades, e-signatures, workflow histories, bypass logs, or acknowledgments).
- Deep-clone produces an isolated draft bound to the target offering and current
  faculty with regenerated internal UIDs, reset workflows, provenance metadata, and
  non-blocking curriculum drift / prior CQI advisories. Never mutates source_doc.
"""

from __future__ import annotations

import copy
import logging
import re
import uuid
from typing import Any, Dict, List, Optional, Set, Tuple

import auth
import class_record_workflow
import clo_report_workflow
import courses_store
import models
import syllabus_workflow
import time_utils

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------
class SyllabusLockedError(Exception):
    """Raised when attempting to load/clone into a locked, in-review, or approved syllabus (HTTP 423)."""


class DraftReplaceConfirmationRequired(Exception):
    """Raised when cloning over a draft with existing user edits without explicit confirmation (HTTP 409)."""


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
COLLEGE_WIDE_ROLES: Set[str] = {
    "admin",
    "dean",
    "associate_dean",
    "qa_head",
}

_PROGRAM_CODE_MAP: Dict[str, str] = {
    "BSEE": "EE",
    "EE": "EE",
    "BSCE": "CE",
    "CE": "CE",
    "BSECE": "ECE",
    "ECE": "ECE",
    "BSME": "ME",
    "ME": "ME",
    "BSSE": "SE",
    "SE": "SE",
    "BSABE": "ABE",
    "ABE": "ABE",
    "BSGE": "GE",
    "GE": "GE",
    "BSMINE": "MINE",
    "MINE": "MINE",
    "BSEM": "MINE",
    "BSGEO": "BSGEO",
    "GEO": "BSGEO",
}

_DEPARTMENT_NAME_TO_PROG: Tuple[Tuple[str, str], ...] = (
    ("electrical engineering", "EE"),
    ("civil engineering", "CE"),
    ("electronics engineering", "ECE"),
    ("mechanical engineering", "ME"),
    ("sanitary engineering", "SE"),
    ("agricultural and biosystems", "ABE"),
    ("agricultural & biosystems", "ABE"),
    ("geodetic engineering", "GE"),
    ("mining engineering", "MINE"),
    ("geology", "BSGEO"),
)

_INSTRUCTIONAL_META_FIELDS: Tuple[str, ...] = (
    "course_description",
    "workload_description",
    "credit_units",
    "lecture_units",
    "lab_units",
    "lec_lab",
    "contact_hours",
    "prerequisites",
    "corequisites",
    "prereq_coreq_table",
    "sdg_alignments",
    "sdg_table",
    "passing_grade_conditions",
    "grading_mode",
    "grading_system_type",
    "midterm_weight",
    "finals_weight",
    "project_weight",
    "lecture_weight",
    "lab_weight",
    "transmutation_base",
    "passing_percentage",
    "iga_framework",
    "pgo_pi",
    "pgo_pi_mappings",
    "year_level",
    "references",
    "classroom_policies",
)

_FORBIDDEN_KEYS: Set[str] = {
    "students",
    "scores",
    "clo_scores",
    "grades",
    "attendance",
    "attendance_sessions",
    "signatures",
    "signature_data",
    "author_signature_snapshot",
    "workflow",
    "class_record_workflow",
    "clo_report_workflow",
    "tos_workflow",
    "evaluation_form",
    "student_acknowledgments",
    "student_receipts",
    "bypass_audit_log",
    "change_bypass_log",
    "ack_bypass",
    "assessment_uploads",
    "approval_requests",
    "clo_report",
    "clo_report_data",
    "clo_report_synced_hash",
    "course_assessment_plan",
    "cqi_plan",
    "gantt_data",
    "review_form",
    "checklist",
    "history",
    "revision_request",
    "submitted_snapshot",
    "submitted_hash",
    "dean_approved_by",
    "dean_approved_at",
}

_TOP_LEVEL_STRIP_KEYS: Tuple[str, ...] = (
    "student_acknowledgments",
    "student_receipts",
    "evaluation_form",
    "approval_requests",
    "bypass_audit_log",
    "attendance_sessions",
    "assessment_uploads",
    "gantt_data",
    "tos_workflow",
    "students",
    "scores",
    "grades",
)

_DEFAULT_CQI_SENTINELS: Tuple[str, ...] = (
    "multi-loop nodal/mesh differential equations",
    "time-domain rlc transient analysis",
    "formative group activities (fa1)",
    "multi-source network theorem and transient problems",
    "problem-based learning, collaborative group activities (fa1)",
)

_DEFAULT_COURSE_DESCRIPTION: str = str(
    getattr(models.CourseMetadata, "course_description", "") or ""
).strip()

_DEFAULT_ORIENTATION_TOPICS: str = (
    "• Course Orientation\n• VMGO & IGA of the University\n• PEOs & PGOs of the program\n"
    "• Rules and regulations of the course & grading system\n• Presentation of the course outline"
)

_EMPTY_PREREQ_TOKENS: Set[str] = {"", "none", "n/a", "na", "nil", "-", "—", "–"}


# ---------------------------------------------------------------------------
# Normalization & Approval Helpers
# ---------------------------------------------------------------------------
def normalize_course_code(code: str) -> str:
    """Strip, uppercase, and remove all spaces, hyphens, underscores, and en/em-dashes."""
    if code is None:
        return ""
    text = str(code).strip().upper()
    return re.sub(r"[\s\-_\u2010-\u2015\u2212]+", "", text)


def normalize_program_code(prog: str) -> str:
    """Normalize a program code or department name to canonical uppercase college code."""
    if prog is None:
        return ""
    raw = str(prog).strip()
    if not raw:
        return ""
    compact = re.sub(r"[\s\-_\u2010-\u2015\u2212]+", "", raw).upper()
    if compact in ("*", "ALL"):
        return compact
    if compact in _PROGRAM_CODE_MAP:
        return _PROGRAM_CODE_MAP[compact]
    lower = raw.lower()
    for needle, code in _DEPARTMENT_NAME_TO_PROG:
        if needle in lower:
            return code
    return compact


def _split_program_tokens(val: Any) -> List[str]:
    """Extract normalized program tokens from a string or iterable."""
    out: List[str] = []
    if val is None:
        return out
    items = val if isinstance(val, (list, tuple, set)) else [val]
    for item in items:
        if item is None:
            continue
        text = str(item).strip()
        if not text:
            continue
        for part in re.split(r"[,;/|]+", text):
            norm = normalize_program_code(part)
            if norm and norm not in out:
                out.append(norm)
    return out


def extract_course_program_codes(doc: Dict[str, Any]) -> List[str]:
    """
    Inspect doc['programs'], doc['program_code'], bp['metadata']['programs'],
    bp['metadata']['program_code'], or the alpha prefix of course_code.
    Returns normalized, deduplicated list preserving order.
    """
    if not isinstance(doc, dict):
        return []
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}

    out: List[str] = []
    for source in (
        doc.get("programs"),
        doc.get("program_code"),
        meta.get("programs"),
        meta.get("program_code"),
    ):
        for norm in _split_program_tokens(source):
            if norm and norm not in ("*", "ALL") and norm not in out:
                out.append(norm)

    if not out:
        cc = str(meta.get("course_code") or doc.get("course_code") or "").strip()
        m = re.match(r"^([A-Za-z]+)", cc)
        if m:
            norm = normalize_program_code(m.group(1))
            if norm and norm not in ("*", "ALL"):
                out.append(norm)
    return out


def is_genuinely_approved_syllabus(doc: Dict[str, Any]) -> bool:
    """
    Strictly verifies workflow.status == 'approved'.
    NEVER includes draft, returned, rejected, or any IN_REVIEW_STATUSES (including revision statuses).
    """
    if not isinstance(doc, dict):
        return False
    wf = doc.get("workflow")
    if not isinstance(wf, dict):
        return False
    status = str(wf.get("status") or "").strip().lower()
    if status != "approved":
        return False
    if status in syllabus_workflow.IN_REVIEW_STATUSES or status in syllabus_workflow.EDITABLE_STATUSES:
        return False
    if hasattr(syllabus_workflow, "is_syllabus_approved"):
        try:
            return bool(syllabus_workflow.is_syllabus_approved(doc)) and status == "approved"
        except Exception:
            return False
    return True


# ---------------------------------------------------------------------------
# Internal RBAC / Ownership / Term / Sanitization Helpers
# ---------------------------------------------------------------------------
def _canonical_username(raw: Any) -> str:
    uname = str(raw or "").strip()
    if not uname:
        return ""
    aliases = getattr(auth, "LEGACY_USERNAME_ALIASES", {}) or {}
    return str(aliases.get(uname, uname)).strip().lower()


def _user_roles(user: Optional[Dict[str, Any]]) -> Set[str]:
    if not isinstance(user, dict):
        return set()
    roles = {str(r).strip().lower() for r in (user.get("workflow_roles") or []) if str(r).strip()}
    primary = str(user.get("role") or "").strip().lower()
    if primary:
        roles.add(primary)
    return roles


def _is_college_wide_user(user: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(user, dict):
        return False
    if _user_roles(user) & COLLEGE_WIDE_ROLES:
        return True
    raw_progs = user.get("program_codes") or []
    if not isinstance(raw_progs, (list, tuple, set)):
        raw_progs = [raw_progs]
    for p in raw_progs:
        tok = str(p or "").strip().upper()
        if tok in ("*", "ALL"):
            return True
    return False


def _user_allowed_programs(user: Optional[Dict[str, Any]]) -> List[str]:
    if not isinstance(user, dict):
        return []
    out: List[str] = []
    for source in (
        user.get("program_codes"),
        user.get("program_code"),
        user.get("department"),
    ):
        for norm in _split_program_tokens(source):
            if norm and norm not in ("*", "ALL") and norm not in out:
                out.append(norm)
    return out


def _is_own_syllabus(user: Optional[Dict[str, Any]], doc: Dict[str, Any]) -> bool:
    if not isinstance(user, dict) or not isinstance(doc, dict):
        return False
    u_canon = _canonical_username(user.get("username"))
    if not u_canon:
        return False
    if _canonical_username(doc.get("owner")) == u_canon:
        return True
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    for author in (doc.get("authors") or meta.get("authors") or []):
        raw_u = author.get("username") if isinstance(author, dict) else author
        if _canonical_username(raw_u) == u_canon:
            return True
    return False


def _compute_scope_labels(
    user: Dict[str, Any],
    doc: Dict[str, Any],
    doc_progs: Optional[List[str]] = None,
) -> Tuple[bool, str, str]:
    is_own = _is_own_syllabus(user, doc)
    if is_own:
        return True, "Your Syllabus", "Your Syllabus"
    if doc_progs is None:
        doc_progs = extract_course_program_codes(doc)
    allowed = set(_user_allowed_programs(user))
    if allowed and (set(doc_progs) & allowed):
        return False, "Same Program", "Program Reference"
    return False, "College Reference", "College Reference"


def _user_can_access_source(user: Dict[str, Any], doc: Dict[str, Any]) -> bool:
    if not isinstance(user, dict) or not isinstance(doc, dict):
        return False
    if _is_own_syllabus(user, doc):
        return True
    if _is_college_wide_user(user):
        return True
    allowed = set(_user_allowed_programs(user))
    if not allowed:
        return False
    doc_progs = set(extract_course_program_codes(doc))
    return bool(doc_progs & allowed)


def _unwrap_course_doc(item: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(item, dict):
        return None
    raw = item.get("doc_raw")
    if isinstance(raw, dict):
        return raw
    return item


def _parse_term_sort_key(semester_ay: str) -> Tuple[str, str, int, int]:
    """Return (academic_year_label, semester_label, school_year_start, sem_rank)."""
    sy_label, sem_label, _ = courses_store.parse_semester_ay(semester_ay or "")
    m = re.search(r"(\d{4})", sy_label or "")
    sy_start = int(m.group(1)) if m else 0
    low = (sem_label or "").lower()
    if "summer" in low or "midyear" in low or "mid-year" in low or "3rd" in low:
        sem_rank = 3
    elif "2nd" in low or "second" in low:
        sem_rank = 2
    else:
        sem_rank = 1
    return sy_label, sem_label, sy_start, sem_rank


def _get_approved_at_iso(doc: Dict[str, Any]) -> str:
    wf = doc.get("workflow") if isinstance(doc.get("workflow"), dict) else {}
    return str(
        wf.get("approved_at")
        or wf.get("dean_approved_at")
        or doc.get("dean_approved_at")
        or doc.get("updated_at")
        or ""
    ).strip()


def _get_author_name(doc: Dict[str, Any]) -> str:
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    fname = str(meta.get("faculty_name") or doc.get("faculty_name") or "").strip()
    if fname:
        return fname
    authors = doc.get("authors") or meta.get("authors") or []
    if authors and isinstance(authors[0], dict):
        nm = str(authors[0].get("name") or authors[0].get("full_name") or authors[0].get("username") or "").strip()
        if nm:
            return nm
    return str(doc.get("owner") or "Faculty Member").strip()


def _deep_sanitize(obj: Any) -> Any:
    """Recursively remove forbidden workflow/PII/score/signature keys from instructional payloads."""
    if isinstance(obj, dict):
        cleaned: Dict[str, Any] = {}
        for k, v in obj.items():
            if str(k) in _FORBIDDEN_KEYS:
                continue
            cleaned[k] = _deep_sanitize(v)
        return cleaned
    if isinstance(obj, list):
        return [_deep_sanitize(item) for item in obj]
    return copy.deepcopy(obj)


def _is_non_default_bp_cqi(cqi_obj: Any) -> bool:
    """Return True if bp['cqi_plan'] contains genuine authored content rather than default EE 211 text."""
    if not isinstance(cqi_obj, dict) or not cqi_obj:
        return False
    text_fields = (
        str(cqi_obj.get("key_strengths") or "").strip(),
        str(cqi_obj.get("areas_for_improvement") or "").strip(),
        str(cqi_obj.get("action_plan") or "").strip(),
        str(cqi_obj.get("gap_analysis") or "").strip(),
        str(cqi_obj.get("root_causes") or "").strip(),
    )
    non_empty = [t for t in text_fields if t]
    if not non_empty:
        return False
    combined = "\n".join(non_empty).lower()
    if any(sentinel in combined for sentinel in _DEFAULT_CQI_SENTINELS):
        # If the text only matches unmodified default CQIPlan circuit-analysis strings, ignore it.
        default_obj = models.CQIPlan()
        def_ks = default_obj.key_strengths.strip().lower()
        def_afi = default_obj.areas_for_improvement.strip().lower()
        def_ap = default_obj.action_plan.strip().lower()
        if (
            text_fields[0].lower() in ("", def_ks)
            and text_fields[1].lower() in ("", def_afi)
            and text_fields[2].lower() in ("", def_ap)
            and not text_fields[3]
            and not text_fields[4]
        ):
            return False
    return True


def _lookup_cqi_status(course_id: str, doc: Dict[str, Any]) -> Tuple[bool, str, str]:
    """
    Read-only lookup for prior CQI Plan / archived CQI cycle.
    Returns (has_cqi_plan, cqi_revisit_term, cqi_hint).
    """
    cid = str(course_id or "").strip()
    if cid:
        try:
            import db_persistence

            cqi = db_persistence.get_cqi_plan_db(cid)
            if isinstance(cqi, dict) and cqi:
                revisit = str(cqi.get("revisit_term") or cqi.get("revisit_date") or "").strip()
                status = str(cqi.get("status") or "").strip()
                hint = (
                    f"Prior offering has a saved CQI Plan ({status or 'recorded'})"
                    + (f" — scheduled revisit: {revisit}." if revisit else ".")
                )
                return True, revisit, hint
        except Exception as exc:
            logger.debug("CQI plan lookup skipped for %s: %s", cid, exc)

        try:
            import db_persistence

            arch = db_persistence.get_archived_cqi_cycle_by_course_db(cid)
            if isinstance(arch, dict) and arch:
                revisit = str(
                    arch.get("revisit_due_date")
                    or arch.get("revisit_due_at")
                    or ""
                ).strip()
                hint = (
                    "Prior offering has an archived CQI cycle"
                    + (f" — revisit due: {revisit}." if revisit else ".")
                )
                return True, revisit, hint
        except Exception as exc:
            logger.debug("Archived CQI lookup skipped for %s: %s", cid, exc)

    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    bp_cqi = bp.get("cqi_plan")
    if _is_non_default_bp_cqi(bp_cqi):
        revisit = str(bp_cqi.get("revisit_term") or bp_cqi.get("date_of_evaluation") or "").strip()
        hint = (
            "Prior offering includes a documented CQI Plan"
            + (f" ({revisit})." if revisit else ".")
        )
        return True, revisit, hint

    return False, "", ""


def _sanitize_tos_content(source_doc: Dict[str, Any], rubric_id_map: Optional[Dict[str, str]] = None, regenerate_ids: bool = False) -> Any:
    """
    Extract and sanitize instructional TOS rows ONLY.
    Strictly strips all TOS workflow state, signatures, review forms, and history.
    """
    bp = source_doc.get("blueprint") if isinstance(source_doc.get("blueprint"), dict) else {}
    raw_tos = source_doc.get("tos") if "tos" in source_doc else bp.get("tos")
    if not raw_tos:
        return {}

    _row_keep_keys = {
        "id",
        "item_id",
        "item_uid",
        "topic",
        "topics",
        "clo",
        "clo_id",
        "co_id",
        "time_allotment_hours",
        "hours",
        "remembering",
        "understanding",
        "applying_analyzing",
        "evaluating_creating",
        "applying",
        "analyzing",
        "evaluating",
        "creating",
        "total_points",
        "points",
        "item_placement",
        "assessment_type",
        "term",
        "rubric_id",
        "rubric_ref",
        "weight_pct",
    }

    def _clean_row(r: Dict[str, Any]) -> Dict[str, Any]:
        cleaned = {k: _deep_sanitize(v) for k, v in r.items() if k in _row_keep_keys and k not in _FORBIDDEN_KEYS}
        if rubric_id_map and cleaned.get("rubric_id") in rubric_id_map:
            cleaned["rubric_id"] = rubric_id_map[cleaned["rubric_id"]]
        if regenerate_ids:
            if "id" in cleaned or not cleaned.get("item_id"):
                cleaned["id"] = f"tos_{uuid.uuid4().hex[:10]}"
            if "item_id" in cleaned:
                raw_iid = str(cleaned["item_id"] or "")
                if not raw_iid or re.match(r"^(row|tos|item|uid)[_\-]", raw_iid, re.I):
                    cleaned["item_id"] = f"tos_{uuid.uuid4().hex[:10]}"
            if "item_uid" in cleaned:
                cleaned["item_uid"] = f"tos_{uuid.uuid4().hex[:10]}"
        return cleaned

    def _clean_term_block(block: Any) -> Dict[str, Any]:
        if not isinstance(block, dict):
            return {}
        rows = block.get("rows")
        clean_rows = [_clean_row(r) for r in (rows or []) if isinstance(r, dict)]
        out: Dict[str, Any] = {"rows": clean_rows}
        if isinstance(block.get("totals"), dict):
            out["totals"] = _deep_sanitize(block["totals"])
        if isinstance(block.get("cognitive_weights"), dict):
            out["cognitive_weights"] = _deep_sanitize(block["cognitive_weights"])
        if block.get("term"):
            out["term"] = str(block["term"])
        return out

    if isinstance(raw_tos, list):
        return [_clean_row(r) for r in raw_tos if isinstance(r, dict)]
    if isinstance(raw_tos, dict):
        if "rows" in raw_tos:
            return _clean_term_block(raw_tos)
        sanitized: Dict[str, Any] = {}
        for k, v in raw_tos.items():
            if k in _FORBIDDEN_KEYS:
                continue
            if isinstance(v, dict) and ("rows" in v or k.lower() in ("midterm", "final", "finals")):
                sanitized[k] = _clean_term_block(v)
            elif isinstance(v, list):
                sanitized[k] = [_clean_row(r) for r in v if isinstance(r, dict)]
        return sanitized
    return {}


def _sanitize_categories(raw_categories: Any, regenerate_ids: bool = False, rubric_id_map: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """Deep-copy categories/items strictly stripping any score fields, optionally regenerating UIDs."""
    if not isinstance(raw_categories, list):
        return []
    cleaned_cats: List[Dict[str, Any]] = []
    for cat in raw_categories:
        if not isinstance(cat, dict):
            continue
        c = _deep_sanitize(cat)
        if regenerate_ids:
            c["category_id"] = f"cat_{uuid.uuid4().hex[:10]}"
        raw_items = cat.get("items") or []
        clean_items: List[Dict[str, Any]] = []
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            it_clean = _deep_sanitize(it)
            if regenerate_ids:
                it_clean["item_uid"] = f"item_{uuid.uuid4().hex[:10]}"
            if rubric_id_map and it_clean.get("rubric_id") in rubric_id_map:
                it_clean["rubric_id"] = rubric_id_map[it_clean["rubric_id"]]
            clean_items.append(it_clean)
        c["items"] = clean_items
        cleaned_cats.append(c)
    return cleaned_cats


def _extract_instructional_metadata(bp: Dict[str, Any]) -> Dict[str, Any]:
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    out: Dict[str, Any] = {}
    for field_name in _INSTRUCTIONAL_META_FIELDS:
        if field_name in meta:
            out[field_name] = _deep_sanitize(meta[field_name])
        elif field_name in bp:
            out[field_name] = _deep_sanitize(bp[field_name])
    return out


# ---------------------------------------------------------------------------
# Active Curriculum Lookup & Drift Advisories
# ---------------------------------------------------------------------------
def _parse_credit_units_number(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val)
    m = re.search(r"(\d+(?:\.\d+)?)", str(val))
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    return None


def _normalize_prereq_str(val: Any) -> str:
    raw = str(val or "").strip()
    if raw.lower() in _EMPTY_PREREQ_TOKENS:
        return ""
    tokens = [
        re.sub(r"[^A-Z0-9]+", "", part.upper())
        for part in re.split(r"[,;/&\n]+", raw)
    ]
    cleaned = sorted(t for t in tokens if t and t.lower() not in _EMPTY_PREREQ_TOKENS)
    return ",".join(cleaned)


def _lookup_catalog_course(course_code: str, program_codes: List[str]) -> Optional[Dict[str, Any]]:
    target_norm = normalize_course_code(course_code)
    if not target_norm:
        return None
    prog_set = set(program_codes or [])

    try:
        import catalog_data

        full_cat = catalog_data.get_full_catalog() or {}
        colleges = full_cat.get("colleges") or []
        fallback_match: Optional[Dict[str, Any]] = None
        for col in colleges:
            for dept in (col.get("departments") or []):
                dept_prog = normalize_program_code(dept.get("program_code") or "")
                for c in (dept.get("courses") or []):
                    c_code = c.get("code") or c.get("course_code") or ""
                    if normalize_course_code(c_code) == target_norm:
                        if prog_set and dept_prog in prog_set:
                            return c
                        if fallback_match is None:
                            fallback_match = c
        if fallback_match is not None:
            return fallback_match
    except Exception as exc:
        logger.debug("catalog_data lookup skipped for %s: %s", course_code, exc)

    try:
        import accdb_curriculum

        for c in (accdb_curriculum.query_accdb_bsee_courses() or []):
            c_code = c.get("code") or c.get("course_code") or ""
            if normalize_course_code(c_code) == target_norm:
                return c
    except Exception as exc:
        logger.debug("accdb_curriculum lookup skipped for %s: %s", course_code, exc)

    return None


def _build_drift_advisories(
    source_doc: Dict[str, Any],
    cloned_meta: Dict[str, Any],
    course_code: str,
    program_codes: List[str],
    has_cqi_plan: Optional[bool] = None,
    cqi_revisit_term: str = "",
) -> List[Dict[str, Any]]:
    """
    Generate non-blocking curriculum drift and prior CQI Plan advisories.
    Never modifies syllabus content.
    """
    advisories: List[Dict[str, Any]] = []
    cat_course = _lookup_catalog_course(course_code, program_codes)
    if isinstance(cat_course, dict):
        # 1. Credit units drift
        cat_units_raw = cat_course.get("credit_units")
        cat_units_num = _parse_credit_units_number(cat_units_raw)
        if cat_units_num is None:
            lec = _parse_credit_units_number(cat_course.get("lecture_units")) or 0.0
            lab = _parse_credit_units_number(cat_course.get("lab_units")) or 0.0
            if lec or lab:
                cat_units_num = lec + lab

        src_units_raw = cloned_meta.get("credit_units")
        src_units_num = _parse_credit_units_number(src_units_raw)
        if src_units_num is None:
            lec = _parse_credit_units_number(cloned_meta.get("lecture_units")) or 0.0
            lab = _parse_credit_units_number(cloned_meta.get("lab_units")) or 0.0
            if lec or lab:
                src_units_num = lec + lab

        if (
            cat_units_num is not None
            and src_units_num is not None
            and abs(cat_units_num - src_units_num) > 0.01
        ):
            advisories.append({
                "type": "curriculum_drift",
                "severity": "warning",
                "title": "Credit Units Differ from Active Catalog",
                "message": (
                    f"The loaded syllabus lists '{src_units_raw}' ({src_units_num:g} units), "
                    f"while the active curriculum catalog lists '{cat_units_raw}' ({cat_units_num:g} units). "
                    "Content was preserved as-is; please verify before submitting."
                ),
            })

        # 2. Prerequisites drift
        cat_prereq_raw = str(cat_course.get("prereqs") or cat_course.get("prerequisites") or "").strip()
        src_prereq_raw = str(cloned_meta.get("prerequisites") or "").strip()
        cat_prereq_norm = _normalize_prereq_str(cat_prereq_raw)
        src_prereq_norm = _normalize_prereq_str(src_prereq_raw)
        if cat_prereq_raw and src_prereq_norm != cat_prereq_norm:
            advisories.append({
                "type": "curriculum_drift",
                "severity": "warning",
                "title": "Prerequisites Differ from Active Catalog",
                "message": (
                    f"The loaded syllabus lists prerequisites '{src_prereq_raw or 'None'}', "
                    f"while the active curriculum catalog lists '{cat_prereq_raw or 'None'}'. "
                    "Content was preserved as-is; please review before submitting."
                ),
            })

    # 3. Prior CQI Plan advisory
    src_cid = str(source_doc.get("id") or source_doc.get("course_id") or "").strip()
    if has_cqi_plan is None:
        has_cqi_plan, cqi_revisit_term, cqi_hint = _lookup_cqi_status(src_cid, source_doc)
    else:
        cqi_hint = (
            "The source offering has a saved or archived CQI Plan"
            + (f" (revisit: {cqi_revisit_term})." if cqi_revisit_term else ".")
        )
    if has_cqi_plan:
        advisories.append({
            "type": "prior_cqi_plan",
            "severity": "info",
            "title": "Prior CQI Recommendations Available",
            "message": (
                f"{cqi_hint} Review prior CQI recommendations and update your learning plan, "
                "assessments, or CLOs as needed for this term."
            ),
        })

    return advisories


# ---------------------------------------------------------------------------
# Public API: RBAC-Scoped Candidate Discovery
# ---------------------------------------------------------------------------
def list_approved_syllabus_candidates(
    user: Dict[str, Any],
    course_code: str,
    program_code: str = "",
    exclude_course_id: str = "",
    all_courses: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    Discover genuinely approved syllabi matching course_code within the caller's RBAC scope.
    Returns summary metadata dicts ONLY (zero e-signatures, student rosters, or scores).
    """
    target_norm_code = normalize_course_code(course_code)
    if not target_norm_code:
        return []

    college_wide = _is_college_wide_user(user)
    allowed_progs = set(_user_allowed_programs(user))
    requested_progs = _split_program_tokens(program_code)

    if not college_wide and requested_progs:
        # Reject wildcards or any requested program outside caller's allowed programs
        if any(p in ("*", "ALL") or p not in allowed_progs for p in requested_progs):
            raise PermissionError(
                "Forbidden: cross-program approved syllabus lookup is not permitted."
            )

    requested_filter = {p for p in requested_progs if p not in ("*", "ALL")}
    exclude_id = str(exclude_course_id or "").strip()

    if all_courses is None:
        all_courses = courses_store.list_all_workflow_courses() or []

    seen_ids: Set[str] = set()
    ranked: List[Tuple[Tuple[int, int, str], Dict[str, Any]]] = []

    for entry in all_courses:
        doc = _unwrap_course_doc(entry)
        if not isinstance(doc, dict):
            continue
        if not is_genuinely_approved_syllabus(doc):
            continue

        cid = str(doc.get("id") or doc.get("course_id") or "").strip()
        if not cid or cid == exclude_id or cid in seen_ids:
            continue

        bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
        meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
        doc_course_code = str(meta.get("course_code") or doc.get("course_code") or "").strip()
        if normalize_course_code(doc_course_code) != target_norm_code:
            continue

        doc_progs = extract_course_program_codes(doc)
        is_own, ownership_scope, scope_label = _compute_scope_labels(user, doc, doc_progs)

        if not college_wide and not is_own and not (set(doc_progs) & allowed_progs):
            continue

        if requested_filter and not (set(doc_progs) & requested_filter):
            continue

        seen_ids.add(cid)

        sem_ay = str(meta.get("semester_ay") or doc.get("semester_ay") or "").strip()
        ay_label, sem_label, sy_start, sem_rank = _parse_term_sort_key(sem_ay)
        approved_at_iso = _get_approved_at_iso(doc)
        approved_at_pst = time_utils.format_pst(approved_at_iso) if approved_at_iso else ""

        clos = bp.get("course_outcomes") or []
        categories = bp.get("categories") or []
        rubrics = bp.get("rubrics") or []
        lp_table = meta.get("learning_plan_table") or bp.get("learning_plan_table") or []
        syl_activities = meta.get("syllabus_assessment_activities") or bp.get("syllabus_assessment_activities") or []

        cat_item_count = sum(
            len(c.get("items") or []) for c in categories if isinstance(c, dict)
        )
        assessment_count = cat_item_count if cat_item_count > 0 else len(
            [a for a in syl_activities if isinstance(a, dict) and (a.get("code") or a.get("activity"))]
        )

        has_cqi_plan, cqi_revisit_term, _ = _lookup_cqi_status(cid, doc)
        primary_prog = doc_progs[0] if doc_progs else normalize_program_code(
            meta.get("program_code") or doc.get("program_code") or ""
        )

        summary: Dict[str, Any] = {
            "syllabus_id": str(doc.get("syllabus_id") or cid),
            "course_id": cid,
            "course_code": doc_course_code,
            "course_title": str(meta.get("course_title") or doc.get("course_title") or "").strip(),
            "program_code": primary_prog,
            "programs": doc_progs,
            "semester_ay": sem_ay,
            "academic_year": ay_label,
            "semester": sem_label,
            "author_name": _get_author_name(doc),
            "approved_at_iso": approved_at_iso,
            "approved_at_pst": approved_at_pst,
            "clo_count": len(clos) if isinstance(clos, list) else 0,
            "assessment_count": assessment_count,
            "rubric_count": len(rubrics) if isinstance(rubrics, list) else 0,
            "learning_plan_count": len(lp_table) if isinstance(lp_table, list) else 0,
            "has_cqi_plan": has_cqi_plan,
            "cqi_revisit_term": cqi_revisit_term,
            "ownership_scope": ownership_scope,
            "scope_label": scope_label,
            "is_own": is_own,
        }
        ranked.append(((sy_start, sem_rank, approved_at_iso), summary))

    ranked.sort(key=lambda pair: pair[0], reverse=True)
    return [pair[1] for pair in ranked]


# ---------------------------------------------------------------------------
# Public API: Read-Only Sanitized Preview
# ---------------------------------------------------------------------------
def build_approved_syllabus_preview(
    user: Dict[str, Any],
    source_course_id: str,
    source_doc: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Build a read-only, strictly sanitized preview of an approved syllabus containing
    instructional content ONLY (zero student rosters, scores, grades, signatures,
    workflow state, bypass logs, or operational data).
    """
    if source_doc is None:
        source_doc = courses_store.find_course(source_course_id)
    if not isinstance(source_doc, dict):
        raise LookupError(f"Approved syllabus '{source_course_id}' was not found.")
    if not is_genuinely_approved_syllabus(source_doc):
        raise LookupError(
            f"Course '{source_course_id}' does not have a genuinely approved syllabus."
        )
    if not _user_can_access_source(user, source_doc):
        raise PermissionError(
            "Forbidden: you do not have permission to preview this approved syllabus."
        )

    cid = str(source_doc.get("id") or source_doc.get("course_id") or source_course_id).strip()
    bp = source_doc.get("blueprint") if isinstance(source_doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}

    doc_progs = extract_course_program_codes(source_doc)
    is_own, ownership_scope, scope_label = _compute_scope_labels(user, source_doc, doc_progs)
    primary_prog = doc_progs[0] if doc_progs else normalize_program_code(
        meta.get("program_code") or source_doc.get("program_code") or ""
    )

    course_code = str(meta.get("course_code") or source_doc.get("course_code") or "").strip()
    course_title = str(meta.get("course_title") or source_doc.get("course_title") or "").strip()
    sem_ay = str(meta.get("semester_ay") or source_doc.get("semester_ay") or "").strip()
    ay_label, sem_label, _, _ = _parse_term_sort_key(sem_ay)
    approved_at_iso = _get_approved_at_iso(source_doc)
    approved_at_pst = time_utils.format_pst(approved_at_iso) if approved_at_iso else ""

    sanitized_meta = _extract_instructional_metadata(bp)
    course_outcomes = _deep_sanitize(bp.get("course_outcomes") or [])
    syl_activities = _deep_sanitize(
        meta.get("syllabus_assessment_activities") or bp.get("syllabus_assessment_activities") or []
    )
    categories = _sanitize_categories(bp.get("categories") or [], regenerate_ids=False)
    learning_plan_table = _deep_sanitize(
        meta.get("learning_plan_table") or bp.get("learning_plan_table") or []
    )
    tos = _sanitize_tos_content(source_doc, regenerate_ids=False)
    rubrics = _deep_sanitize(bp.get("rubrics") or [])
    references_table = _deep_sanitize(
        meta.get("references_table") or bp.get("references_table") or []
    )
    policies_table = _deep_sanitize(
        meta.get("policies_table") or bp.get("policies_table") or []
    )

    has_cqi_plan, cqi_revisit_term, cqi_hint = _lookup_cqi_status(cid, source_doc)
    drift_advisories = _build_drift_advisories(
        source_doc=source_doc,
        cloned_meta=sanitized_meta,
        course_code=course_code,
        program_codes=doc_progs,
        has_cqi_plan=has_cqi_plan,
        cqi_revisit_term=cqi_revisit_term,
    )

    return {
        "syllabus_id": str(source_doc.get("syllabus_id") or cid),
        "course_id": cid,
        "course_code": course_code,
        "course_title": course_title,
        "program_code": primary_prog,
        "programs": doc_progs,
        "semester_ay": sem_ay,
        "academic_year": ay_label,
        "semester": sem_label,
        "author_name": _get_author_name(source_doc),
        "approved_at_pst": approved_at_pst,
        "ownership_scope": ownership_scope,
        "scope_label": scope_label,
        "is_own": is_own,
        "metadata": sanitized_meta,
        "course_outcomes": course_outcomes,
        "syllabus_assessment_activities": syl_activities,
        "categories": categories,
        "learning_plan_table": learning_plan_table,
        "tos": tos,
        "rubrics": rubrics,
        "references_table": references_table,
        "policies_table": policies_table,
        "has_cqi_plan": has_cqi_plan,
        "cqi_hint": cqi_hint,
        "drift_advisories": drift_advisories,
    }


# ---------------------------------------------------------------------------
# Public API: Draft Edit Detection & Isolated Deep-Clone Engine
# ---------------------------------------------------------------------------
def _is_default_orientation_only(lp_table: List[Any]) -> bool:
    if len(lp_table) != 1:
        return len(lp_table) == 0
    row = lp_table[0]
    if not isinstance(row, dict):
        return False
    topics = str(row.get("topics") or "").strip()
    clo = str(row.get("clo") or "").strip()
    ilo = str(row.get("ilo") or "").strip()
    if not topics and not clo and not ilo:
        return True
    norm_topics = re.sub(r"\s+", " ", topics).lower()
    norm_default = re.sub(r"\s+", " ", _DEFAULT_ORIENTATION_TOPICS).lower()
    return norm_topics == norm_default and not clo


def _is_blank_activity_row(act: Any) -> bool:
    if not isinstance(act, dict):
        return True
    for key in ("code", "activity", "description", "clo_aligned", "rubric_ref", "rubric_id"):
        if str(act.get(key) or "").strip():
            return False
    return True


def _is_default_clo_entry(co: Any) -> bool:
    if not isinstance(co, dict):
        return True
    desc = str(co.get("description") or "").strip()
    if not desc:
        return True
    low = desc.lower()
    if low.startswith("master concepts aligned with "):
        return True
    return False


def draft_has_user_edits(target_doc: Dict[str, Any]) -> bool:
    """
    Returns True if the target draft already contains meaningful user-authored content:
    non-default CLOs, >1 or modified learning plan row, non-empty custom rubrics,
    non-default assessment activities, or non-empty/custom course description.
    """
    if not isinstance(target_doc, dict):
        return False
    bp = target_doc.get("blueprint") if isinstance(target_doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}

    # 1. Non-default CLOs
    clos = bp.get("course_outcomes") or []
    if isinstance(clos, list) and any(not _is_default_clo_entry(co) for co in clos):
        return True

    # 2. >1 learning plan row or modified learning plan
    lp_table = meta.get("learning_plan_table")
    if lp_table is None:
        lp_table = bp.get("learning_plan_table") or []
    if isinstance(lp_table, list) and len(lp_table) > 0:
        if len(lp_table) > 1 or not _is_default_orientation_only(lp_table):
            return True

    # 3. Non-empty custom rubrics
    rubrics = bp.get("rubrics") or []
    if isinstance(rubrics, list):
        for r in rubrics:
            if not isinstance(r, dict):
                continue
            if (
                str(r.get("title") or "").strip()
                or bool(r.get("criteria"))
                or str(r.get("notes") or "").strip()
            ):
                return True

    # 4. Non-default assessment activities
    activities = meta.get("syllabus_assessment_activities")
    if activities is None:
        activities = bp.get("syllabus_assessment_activities") or []
    if isinstance(activities, list) and any(not _is_blank_activity_row(a) for a in activities):
        return True

    # 5. Non-empty / custom course description
    desc = str(meta.get("course_description") or bp.get("course_description") or "").strip()
    if desc and desc != _DEFAULT_COURSE_DESCRIPTION:
        return True

    return False


def clone_approved_syllabus_into_course(
    user: Dict[str, Any],
    target_doc: Dict[str, Any],
    source_doc: Dict[str, Any],
    confirm_replace_draft: bool = False,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """
    Deep-clone instructional & OBE content from a genuinely approved source syllabus
    into an isolated draft copy of target_doc. Never mutates source_doc.

    Returns (cloned_doc, drift_advisories).
    """
    if not isinstance(target_doc, dict):
        raise ValueError("Target course document is required.")

    # 1. Lock guard (HTTP 423)
    target_wf = target_doc.get("workflow") if isinstance(target_doc.get("workflow"), dict) else {}
    target_is_approved = is_genuinely_approved_syllabus(target_doc) or (
        hasattr(syllabus_workflow, "is_syllabus_approved")
        and bool(syllabus_workflow.is_syllabus_approved(target_doc))
    )
    if (
        syllabus_workflow.is_syllabus_in_review(target_doc)
        or target_is_approved
        or bool(target_doc.get("is_locked"))
        or bool(target_wf.get("is_locked"))
    ):
        raise SyllabusLockedError(
            "Cannot load an approved syllabus into a locked, in-review, or approved syllabus."
        )

    # 2. Source guard
    if not is_genuinely_approved_syllabus(source_doc):
        raise ValueError("Source course does not have a genuinely approved syllabus.")

    # 3. RBAC guard
    if not _user_can_access_source(user, source_doc):
        raise PermissionError(
            "Forbidden: you do not have permission to clone this approved syllabus."
        )

    # 4. Overwrite guard (HTTP 409)
    if not confirm_replace_draft and draft_has_user_edits(target_doc):
        raise DraftReplaceConfirmationRequired(
            "Target draft already has user edits. Confirm replacement to overwrite the draft."
        )

    # 5. Deep-copy target & source blueprint (strict isolation)
    cloned_doc = copy.deepcopy(target_doc)
    orig_target_meta = (
        (cloned_doc.get("blueprint") or {}).get("metadata")
        if isinstance(cloned_doc.get("blueprint"), dict)
        and isinstance((cloned_doc.get("blueprint") or {}).get("metadata"), dict)
        else {}
    )
    source_bp = copy.deepcopy(
        source_doc.get("blueprint") if isinstance(source_doc.get("blueprint"), dict) else {}
    )
    source_meta = (
        source_bp.get("metadata") if isinstance(source_bp.get("metadata"), dict) else {}
    )

    cloned_bp = cloned_doc.get("blueprint") if isinstance(cloned_doc.get("blueprint"), dict) else {}
    cloned_meta = copy.deepcopy(orig_target_meta)

    # 6. Copy instructional metadata fields
    for field_name in _INSTRUCTIONAL_META_FIELDS:
        if field_name in source_meta:
            cloned_meta[field_name] = _deep_sanitize(source_meta[field_name])
        elif field_name in source_bp:
            cloned_meta[field_name] = _deep_sanitize(source_bp[field_name])

    # 7. Fresh internal ID remapping: CLOs
    cloned_clos: List[Dict[str, Any]] = []
    for co in (source_bp.get("course_outcomes") or []):
        if not isinstance(co, dict):
            continue
        co_clean = _deep_sanitize(co)
        co_clean["clo_uid"] = f"clo_{uuid.uuid4().hex[:10]}"
        cloned_clos.append(co_clean)
    cloned_bp["course_outcomes"] = cloned_clos

    # 8. Fresh internal ID remapping: Rubrics
    rubric_id_map: Dict[str, str] = {}
    cloned_rubrics: List[Dict[str, Any]] = []
    for rub in (source_bp.get("rubrics") or []):
        if not isinstance(rub, dict):
            continue
        r_clean = _deep_sanitize(rub)
        old_rid = str(r_clean.get("rubric_id") or "").strip()
        new_rid = f"rub_{uuid.uuid4().hex[:10]}"
        if old_rid:
            rubric_id_map[old_rid] = new_rid
        r_clean["rubric_id"] = new_rid
        cloned_rubrics.append(r_clean)
    cloned_bp["rubrics"] = cloned_rubrics

    # 9. Syllabus assessment activities (remap rubric_id pointers)
    raw_activities = (
        source_meta.get("syllabus_assessment_activities")
        if source_meta.get("syllabus_assessment_activities") is not None
        else (source_bp.get("syllabus_assessment_activities") or [])
    )
    cloned_activities: List[Dict[str, Any]] = []
    for act in (raw_activities or []):
        if not isinstance(act, dict):
            continue
        a_clean = _deep_sanitize(act)
        if a_clean.get("rubric_id") in rubric_id_map:
            a_clean["rubric_id"] = rubric_id_map[a_clean["rubric_id"]]
        if isinstance(a_clean.get("rubric_ids"), list):
            a_clean["rubric_ids"] = [
                rubric_id_map.get(rid, rid) for rid in a_clean["rubric_ids"]
            ]
        cloned_activities.append(a_clean)
    cloned_meta["syllabus_assessment_activities"] = cloned_activities

    # 10. Categories & assessment items (fresh category_id & item_uid; preserve item_id, assessment_code, co_id, clo_points)
    cloned_bp["categories"] = _sanitize_categories(
        source_bp.get("categories") or [],
        regenerate_ids=True,
        rubric_id_map=rubric_id_map,
    )

    # 11. Learning plan, references, policies, terms
    cloned_meta["learning_plan_table"] = _deep_sanitize(
        source_meta.get("learning_plan_table")
        if source_meta.get("learning_plan_table") is not None
        else (source_bp.get("learning_plan_table") or [])
    )
    cloned_meta["references_table"] = _deep_sanitize(
        source_meta.get("references_table")
        if source_meta.get("references_table") is not None
        else (source_bp.get("references_table") or [])
    )
    cloned_meta["policies_table"] = _deep_sanitize(
        source_meta.get("policies_table")
        if source_meta.get("policies_table") is not None
        else (source_bp.get("policies_table") or [])
    )
    if isinstance(source_meta.get("learning_plan_topics"), list):
        cloned_meta["learning_plan_topics"] = _deep_sanitize(source_meta["learning_plan_topics"])
    if isinstance(source_bp.get("terms"), list) and source_bp["terms"]:
        cloned_bp["terms"] = _deep_sanitize(source_bp["terms"])

    # 12. Sanitized instructional TOS rows ONLY (fresh row IDs, remapped rubric_ids, NO workflow/signatures)
    sanitized_tos = _sanitize_tos_content(
        source_doc,
        rubric_id_map=rubric_id_map,
        regenerate_ids=True,
    )
    if sanitized_tos:
        cloned_doc["tos"] = sanitized_tos
    else:
        cloned_doc.pop("tos", None)

    # 13. Preserve target offering identity
    target_id = target_doc.get("id") or target_doc.get("course_id")
    target_owner = target_doc.get("owner") or str(user.get("username") or "").strip()
    preserved_doc_keys = (
        "id",
        "course_id",
        "owner",
        "semester_ay",
        "school_year",
        "semester",
        "group_label",
        "section",
        "sections",
        "schedule",
        "room",
        "programs",
        "program_code",
        "program_name",
        "program_names",
    )
    for k in preserved_doc_keys:
        if k in target_doc:
            cloned_doc[k] = copy.deepcopy(target_doc[k])

    preserved_meta_keys = (
        "semester_ay",
        "school_year",
        "semester",
        "section",
        "sections",
        "schedule",
        "room",
        "programs",
        "program_code",
        "program_name",
        "program_names",
        "course_code",
        "course_title",
    )
    for k in preserved_meta_keys:
        if k in orig_target_meta:
            cloned_meta[k] = copy.deepcopy(orig_target_meta[k])

    # Fallback course_code / course_title only if target is blank
    if not str(cloned_meta.get("course_code") or "").strip() or str(cloned_meta.get("course_code")).strip().lower() == "new course":
        src_cc = str(source_meta.get("course_code") or source_doc.get("course_code") or "").strip()
        if src_cc:
            cloned_meta["course_code"] = src_cc
            cloned_doc["course_code"] = src_cc
    if not str(cloned_meta.get("course_title") or "").strip() or str(cloned_meta.get("course_title")).strip().lower() == "untitled subject":
        src_ct = str(source_meta.get("course_title") or source_doc.get("course_title") or "").strip()
        if src_ct:
            cloned_meta["course_title"] = src_ct
            cloned_doc["course_title"] = src_ct

    # 14. Bind current faculty
    uname = str(user.get("username") or target_owner or "").strip()
    fname = str(user.get("full_name") or user.get("name") or uname).strip()
    email = str(user.get("email") or "").strip()
    contact = str(user.get("contact") or user.get("phone") or "").strip()
    consultation = str(
        user.get("consultation_hours") or orig_target_meta.get("consultation_hours") or ""
    ).strip()

    cloned_meta["faculty_name"] = fname
    cloned_meta["faculty_email"] = email
    cloned_meta["faculty_contact"] = contact
    cloned_meta["consultation_hours"] = consultation
    lead_author = [
        {"username": uname, "name": fname, "email": email, "role": "Lead Author"}
    ]
    cloned_meta["authors"] = copy.deepcopy(lead_author)
    cloned_doc["authors"] = copy.deepcopy(lead_author)
    cloned_doc["faculty_name"] = fname

    # 15. Strip / Reset ALL operational data, workflows, signatures, and bypasses
    cloned_bp["students"] = []
    cloned_bp["clo_report"] = {}
    cloned_bp["cqi_plan"] = {}
    cloned_bp.pop("student_acknowledgments", None)
    cloned_bp.pop("tos", None)
    cloned_bp.pop("_clo_report_workflow", None)

    cloned_meta["course_assessment_plan"] = []
    cloned_meta["clo_report_data"] = {}
    cloned_meta["clo_report_synced_hash"] = ""

    fresh_wf = syllabus_workflow.default_workflow()
    fresh_wf.update({
        "status": "draft",
        "approval_stage": "draft",
        "cycle": 1,
        "ack_bypass": None,
        "bypass_audit_log": [],
        "approved_under_ack_bypass": False,
        "ack_rate_at_bypass": None,
        "submitted_hash": None,
        "submitted_snapshot": None,
        "submitted_at": None,
        "approved_at": None,
        "signatures": [],
        "history": [],
        "is_locked": False,
        "is_approved": False,
        "dean_approved": False,
        "approved": False,
        "is_pending": False,
        "dean_approved_at": None,
        "dean_approved_by": None,
        "author_signature_snapshot": None,
    })
    cloned_doc["workflow"] = fresh_wf

    cloned_doc["workflow_status"] = "draft"
    cloned_doc["approval_stage"] = "draft"
    cloned_doc["is_locked"] = False
    cloned_doc["is_approved"] = False
    cloned_doc["dean_approved"] = False
    cloned_doc["is_pending"] = False
    cloned_doc["resolved"] = False
    cloned_doc["approved_under_ack_bypass"] = False
    cloned_doc["ack_rate_at_bypass"] = None
    cloned_doc["dean_approved_at"] = None
    cloned_doc["dean_approved_by"] = None
    cloned_doc["author_signature_snapshot"] = None

    cloned_doc["class_record_workflow"] = class_record_workflow.default_class_record_workflow(target_owner)
    cloned_doc["clo_report_workflow"] = clo_report_workflow.default_clo_report_workflow(target_owner)

    for key in _TOP_LEVEL_STRIP_KEYS:
        cloned_doc.pop(key, None)

    now_iso = time_utils.now_iso()
    now_pst = time_utils.format_pst(now_iso)
    cloned_doc["updated_at"] = now_iso

    # 16. Provenance metadata on both cloned_doc and cloned_meta
    src_cid = str(source_doc.get("id") or source_doc.get("course_id") or "").strip()
    src_code = str(source_meta.get("course_code") or source_doc.get("course_code") or "").strip()
    src_sem_ay = str(source_meta.get("semester_ay") or source_doc.get("semester_ay") or "").strip()
    src_ay, src_sem, _, _ = _parse_term_sort_key(src_sem_ay)
    src_approved_iso = _get_approved_at_iso(source_doc)
    src_approved_pst = time_utils.format_pst(src_approved_iso) if src_approved_iso else ""
    src_progs = extract_course_program_codes(source_doc)
    _, src_ownership_scope, _ = _compute_scope_labels(user, source_doc, src_progs)

    provenance: Dict[str, Any] = {
        "cloned_from_syllabus_id": str(source_doc.get("syllabus_id") or src_cid),
        "cloned_from_course_id": src_cid,
        "cloned_from_course_code": src_code,
        "cloned_from_term": src_sem_ay,
        "cloned_from_academic_year": src_ay,
        "cloned_from_semester": src_sem,
        "cloned_from_approved_at_pst": src_approved_pst,
        "cloned_from_author": _get_author_name(source_doc),
        "cloned_from_ownership_scope": src_ownership_scope,
        "cloned_at_iso": now_iso,
        "cloned_at_pst": now_pst,
    }
    cloned_doc["syllabus_provenance"] = copy.deepcopy(provenance)
    cloned_meta["syllabus_provenance"] = copy.deepcopy(provenance)

    cloned_bp["metadata"] = cloned_meta
    cloned_doc["blueprint"] = cloned_bp

    # Ensure target id remains intact
    if target_id and not cloned_doc.get("id"):
        cloned_doc["id"] = target_id

    # 17. Non-blocking drift & CQI advisories
    target_code = str(cloned_meta.get("course_code") or cloned_doc.get("course_code") or src_code).strip()
    target_progs = extract_course_program_codes(cloned_doc) or src_progs
    drift_advisories = _build_drift_advisories(
        source_doc=source_doc,
        cloned_meta=cloned_meta,
        course_code=target_code,
        program_codes=target_progs,
    )

    return cloned_doc, drift_advisories
