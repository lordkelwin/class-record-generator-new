"""
Semestral Report per Program — Cross-Source Consolidation Engine & White-Paper Exporters.

Strictly READ-ONLY against course documents, SQLite, and Firestore.
Aggregates 8 institutional OBE data sources for a selected (Program, Academic Year, Semester)
with strict 3-tier RBAC scoping:
  - student        -> PermissionError (403)
  - faculty        -> scope="faculty" (owned / co-authored courses only)
  - program_head   -> scope="program_head" (assigned program_codes only)
  - college leader -> scope="college" (qa_head, associate_dean, dean, admin, staff; includes "ALL")

White-paper exporters (zero theme bleed):
  - export_semestral_report_pdf(report)  -> bytes (fpdf2, Latin-1 sanitized)
  - export_semestral_report_docx(report) -> bytes (python-docx)
  - export_semestral_report_xlsx(report) -> bytes (openpyxl, 5 sheets)
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Set, Tuple

import assessment_uploads_engine
import attendance_engine
import cdio_iga_engine
import clo_narrative_engine
import courses_store
import cqi_engine
import grade_analytics_engine
import models
import syllabus_workflow
import time_utils

logger = logging.getLogger(__name__)

# Canonical defaults
DEFAULT_ACADEMIC_YEARS: List[str] = ["2026-2027"]
DEFAULT_SEMESTERS: List[str] = ["1st Semester", "2nd Semester", "Midyear Term"]

TRANSMUTED_BRACKETS: List[str] = list(grade_analytics_engine.TRANSMUTED_BRACKETS)

COLLEGE_OVERSIGHT_ROLES: Set[str] = {"qa_head", "associate_dean", "dean", "admin", "staff"}

_PROGRAM_DISPLAY_LABELS: Dict[str, str] = {
    p["code"]: p["label"] for p in getattr(cdio_iga_engine, "PROGRAM_DISPLAY_CATALOG", [])
}

# Explicit status label constants for missing sub-reports
STATUS_PENDING_SUBMISSION = "Pending Submission"
STATUS_NOT_YET_UPLOADED = "Not Yet Uploaded"
STATUS_NOT_YET_RECORDED = "Not Yet Recorded"
STATUS_RECORDED = "Recorded"


# ---------------------------------------------------------------------------
# Internal normalization & RBAC helpers
# ---------------------------------------------------------------------------

def _latin1(val: Any) -> str:
    """Sanitizes arbitrary text safely for fpdf2 built-in Helvetica (Latin-1)."""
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


def _normalize_academic_year(raw: str) -> str:
    """Normalizes 'A.Y. 2026-2027' / '2026/2027' -> '2026-2027'."""
    text = str(raw or "").strip()
    if not text:
        return ""
    if text.upper() == "ALL":
        return "ALL"
    m = re.search(r"(\d{4}\s*[-–/]\s*\d{4})", text)
    if m:
        return re.sub(r"\s+", "", m.group(1)).replace("–", "-").replace("/", "-")
    cleaned = re.sub(r"(?i)^A\.?\s*Y\.?\s*", "", text).strip()
    return cleaned


def _normalize_semester(raw: str) -> str:
    """Normalizes semester labels to '1st Semester', '2nd Semester', 'Midyear Term', or '3rd Trimester'."""
    text = str(raw or "").strip()
    if not text:
        return ""
    if text.upper() == "ALL":
        return "ALL"
    low = text.lower()
    if "summer" in low or "midyear" in low or "mid-year" in low:
        return "Midyear Term"
    if "1st" in low or "first" in low or ("1" in low and "sem" in low):
        return "1st Semester"
    if "2nd" in low or "second" in low or ("2" in low and "sem" in low):
        return "2nd Semester"
    if "3rd" in low or "third" in low:
        return "3rd Trimester"
    return text


def _extract_course_ay_sem(doc: Dict[str, Any]) -> Tuple[str, str]:
    """Extracts normalized (academic_year, semester) from course metadata / semester_ay strings."""
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}

    raw_ay = str(meta.get("academic_year") or doc.get("academic_year") or meta.get("school_year") or "").strip()
    raw_sem = str(meta.get("semester") or doc.get("semester") or "").strip()
    combined = str(doc.get("semester_ay") or meta.get("semester_ay") or "").strip()

    ay = _normalize_academic_year(raw_ay) if raw_ay else ""
    sem = _normalize_semester(raw_sem) if raw_sem else ""

    if combined and (not ay or not sem):
        parsed_ay, parsed_sem, _ = courses_store.parse_semester_ay(combined)
        if not ay:
            ay = _normalize_academic_year(parsed_ay)
        if not sem:
            sem = _normalize_semester(parsed_sem)

    if not ay:
        ay = DEFAULT_ACADEMIC_YEARS[0]
    if not sem:
        sem = DEFAULT_SEMESTERS[0]
    return ay, sem


def _extract_course_programs(doc: Dict[str, Any]) -> List[str]:
    """Returns canonical BS program codes associated with a course document."""
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}

    found: List[str] = []
    raw_candidates = [
        meta.get("programs"),
        doc.get("programs"),
        meta.get("program_code"),
        doc.get("program_code"),
    ]
    for raw in raw_candidates:
        if isinstance(raw, list):
            for p in raw:
                ps = str(p or "").strip()
                if ps:
                    norm = cdio_iga_engine.normalize_program_bs(ps)
                    if norm and norm != "ALL" and norm not in found:
                        found.append(norm)
        elif isinstance(raw, str) and raw.strip():
            for part in re.split(r"[,;/]+", raw):
                ps = part.strip()
                if ps:
                    norm = cdio_iga_engine.normalize_program_bs(ps)
                    if norm and norm != "ALL" and norm not in found:
                        found.append(norm)

    if not found:
        fallback = grade_analytics_engine._extract_course_program_code(doc)
        if fallback and fallback != "ALL":
            found.append(fallback)
    return found


def _program_label(code: str) -> str:
    if code == "ALL":
        return "All College Programs"
    return _PROGRAM_DISPLAY_LABELS.get(code, code)


def _user_merged_roles(user: Optional[Dict[str, Any]]) -> Set[str]:
    if not isinstance(user, dict):
        return set()
    base_role = str(user.get("role") or "").strip().lower()
    wf_roles = [str(r).strip().lower() for r in (user.get("workflow_roles") or []) if str(r).strip()]
    merged = {base_role} | set(wf_roles)
    if user.get("is_staff") or user.get("is_pure_staff"):
        merged.add("staff")
    return merged


def _faculty_owns_or_authors(user: Dict[str, Any], doc: Dict[str, Any]) -> bool:
    """Checks whether a faculty user owns or co-authors a course doc."""
    if cdio_iga_engine._faculty_handles_course(user, doc):
        return True
    u_lower = str(user.get("username") or "").strip().lower()
    if not u_lower:
        return False
    if str(doc.get("owner") or "").strip().lower() == u_lower:
        return True
    try:
        for a in (courses_store.get_doc_authors(doc) or []):
            if str(a.get("username") or "").strip().lower() == u_lower:
                return True
    except Exception:
        pass
    return False


def _resolve_rbac_scope(user: Optional[Dict[str, Any]], all_courses: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Enforces strict RBAC for Semestral Report per Program:
      - unauthenticated / student -> PermissionError
      - college leadership (qa_head, associate_dean, dean, admin, staff) -> scope='college'
      - program_head -> scope='program_head' (strictly assigned program_codes)
      - faculty -> scope='faculty' (programs of courses they own/author)
    """
    if not isinstance(user, dict) or not user.get("username"):
        raise PermissionError("Authentication required to access Semestral Program Reports.")

    merged_roles = _user_merged_roles(user)
    if str(user.get("role") or "").strip().lower() == "student":
        raise PermissionError("Forbidden: Students cannot access Semestral Program Reports.")

    if merged_roles.intersection(COLLEGE_OVERSIGHT_ROLES):
        prog_codes: List[str] = []
        for p in getattr(cdio_iga_engine, "PROGRAM_DISPLAY_CATALOG", []):
            pc = str(p.get("code") or "").strip()
            if pc and pc not in prog_codes:
                prog_codes.append(pc)
        for doc in all_courses:
            for pc in _extract_course_programs(doc):
                if pc not in prog_codes:
                    prog_codes.append(pc)
        prog_codes = sorted(set(prog_codes))
        return {
            "scope": "college",
            "scope_label": "College-Wide Oversight (All CoE Programs)",
            "allowed_programs": ["ALL"] + prog_codes,
            "program_objects": [{"code": "ALL", "label": _program_label("ALL")}]
            + [{"code": c, "label": _program_label(c)} for c in prog_codes],
            "accessible_courses": list(all_courses),
        }

    if "program_head" in merged_roles:
        raw_progs = [p for p in (user.get("program_codes") or []) if str(p).strip() and str(p).strip() != "*"]
        allowed: List[str] = []
        for p in raw_progs:
            cp = cdio_iga_engine.normalize_program_bs(p)
            if cp and cp != "ALL" and cp not in allowed:
                allowed.append(cp)
        accessible = [
            doc for doc in all_courses
            if any(pc in allowed for pc in _extract_course_programs(doc))
        ]
        return {
            "scope": "program_head",
            "scope_label": f"Program Head Scope ({', '.join(allowed) if allowed else 'No Assigned Program'})",
            "allowed_programs": allowed,
            "program_objects": [{"code": c, "label": _program_label(c)} for c in allowed],
            "accessible_courses": accessible,
        }

    # Faculty (non-leadership)
    accessible = [doc for doc in all_courses if _faculty_owns_or_authors(user, doc)]
    prog_set: Set[str] = set()
    for doc in accessible:
        for pc in _extract_course_programs(doc):
            prog_set.add(pc)
    allowed = sorted(prog_set)
    return {
        "scope": "faculty",
        "scope_label": f"Faculty Scope ({user.get('full_name') or user.get('username')} — Owned/Authored Courses)",
        "allowed_programs": allowed,
        "program_objects": [{"code": c, "label": _program_label(c)} for c in allowed],
        "accessible_courses": accessible,
    }


def _format_data_as_of_pst() -> str:
    """Formats current Asia/Manila time as 'MMM DD, YYYY h:mm:ss A PST' (no leading hour zero)."""
    dt = time_utils.now_manila()
    hour = dt.hour % 12 or 12
    ampm = "AM" if dt.hour < 12 else "PM"
    return f"{dt.strftime('%b %d, %Y')} {hour}:{dt.strftime('%M:%S')} {ampm} PST"


def _invalidate_live_caches() -> None:
    """Safely invalidates Firestore TTL caches when force_refresh is requested."""
    modules: List[Any] = []
    try:
        import db_persistence
        modules.append(db_persistence)
    except Exception:
        pass
    try:
        import firebase_persistence
        modules.append(firebase_persistence)
    except Exception:
        pass

    inv_names = (
        "invalidate_course_cache",
        "invalidate_attendance_cache",
        "invalidate_assessment_uploads_cache",
        "invalidate_archived_cqi_cache",
        "invalidate_students_cache",
        "invalidate_manual_grades_cache",
    )
    for mod in modules:
        for fn_name in inv_names:
            fn = getattr(mod, fn_name, None)
            if callable(fn):
                try:
                    fn()
                except Exception as exc:
                    logger.debug("Cache invalidation %s.%s failed: %s", getattr(mod, "__name__", mod), fn_name, exc)


def _unwrap_course_doc(doc: Any) -> Optional[Dict[str, Any]]:
    """Unwraps summary wrappers that store the raw course record in `doc_raw`."""
    if not isinstance(doc, dict):
        return None
    raw = doc.get("doc_raw")
    if isinstance(raw, dict):
        return raw
    return doc


def _course_dedup_section_key(doc: Dict[str, Any]) -> Optional[Tuple[str, str, str, str, str]]:
    """
    Returns (norm_course_code, norm_section, ay, sem, owner_lower) for deduplicating
    identical duplicate drafts/revisions of the same class section by the same owner.
    Returns None when course_code or section is empty so distinct untitled drafts remain intact.
    """
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    norm_code = re.sub(r"\s+", " ", str(doc.get("course_code") or meta.get("course_code") or "").strip().upper())
    norm_sec = re.sub(r"\s+", " ", str(doc.get("section") or meta.get("section") or "").strip().upper())
    if not norm_code or not norm_sec:
        return None
    ay, sem = _extract_course_ay_sem(doc)
    owner_lower = str(doc.get("owner") or "").strip().lower()
    return (norm_code, norm_sec, ay, sem, owner_lower)


def _deduplicate_course_docs(raw_docs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Deduplicates course docs strictly read-only:
      1) By course_id (preferring fresher `_course_doc_priority_key`)
      2) By (norm_course_code, norm_section, ay, sem, owner_lower) to eliminate
         stale duplicate drafts/revisions without collapsing distinct sections/instructors.
    """
    by_id: Dict[str, Dict[str, Any]] = {}
    without_id: List[Dict[str, Any]] = []

    for doc in raw_docs:
        unwrapped = _unwrap_course_doc(doc)
        if not unwrapped:
            continue
        cid = str(unwrapped.get("id") or unwrapped.get("course_id") or "").strip()
        if cid:
            if cid in by_id:
                by_id[cid] = courses_store._prefer_fresher_course_doc(by_id[cid], unwrapped) or unwrapped
            else:
                by_id[cid] = unwrapped
        else:
            without_id.append(unwrapped)

    candidates: List[Dict[str, Any]] = list(by_id.values()) + without_id
    by_section_key: Dict[Tuple[str, str, str, str, str], Dict[str, Any]] = {}
    passthrough: List[Dict[str, Any]] = []

    for doc in candidates:
        skey = _course_dedup_section_key(doc)
        if skey is None:
            passthrough.append(doc)
        elif skey in by_section_key:
            by_section_key[skey] = courses_store._prefer_fresher_course_doc(by_section_key[skey], doc) or doc
        else:
            by_section_key[skey] = doc

    return list(by_section_key.values()) + passthrough


def _load_courses_readonly(
    courses: Optional[List[Dict[str, Any]]],
    force_refresh: bool = False,
) -> List[Dict[str, Any]]:
    """
    Loads full raw course docs strictly READ-ONLY (never calls list_all_workflow_courses,
    which wraps docs in doc_raw and triggers save_course_doc writes).
    """
    raw_docs: List[Dict[str, Any]] = []
    if courses is None:
        use_fb = False
        try:
            import db_persistence
            use_fb = bool(db_persistence._use_firebase())
        except Exception as exc:
            logger.debug("Could not import db_persistence._use_firebase: %s", exc)
            db_persistence = None  # type: ignore[assignment]

        if use_fb and force_refresh:
            _invalidate_live_caches()

        # 1. Load directly from DB (Firestore or SQLite)
        if db_persistence is not None:
            try:
                db_loaded = db_persistence.list_all_courses_from_db() or []
                for d in db_loaded:
                    unwrapped = _unwrap_course_doc(d)
                    if unwrapped:
                        raw_docs.append(unwrapped)
            except Exception as exc:
                logger.warning("Failed to list courses from DB for semestral report: %s", exc)

        # 2. ONLY in local (non-Firebase) mode, also scan local JSON files and merge fresher
        if not use_fb:
            base_dir = getattr(courses_store, "COURSES_BASE_DIR", "")
            if base_dir and os.path.exists(base_dir):
                for uname in os.listdir(base_dir):
                    user_dir = os.path.join(base_dir, uname)
                    if not os.path.isdir(user_dir):
                        continue
                    for fn in os.listdir(user_dir):
                        if not fn.endswith(".json"):
                            continue
                        fp = os.path.join(user_dir, fn)
                        try:
                            with open(fp, "r", encoding="utf-8") as f:
                                doc = json.load(f)
                            unwrapped = _unwrap_course_doc(doc)
                            if unwrapped:
                                if not (unwrapped.get("id") or unwrapped.get("course_id")):
                                    unwrapped = dict(unwrapped)
                                    unwrapped["id"] = fn[:-5]
                                raw_docs.append(unwrapped)
                        except Exception:
                            continue
    else:
        source_list = (
            courses["courses"]
            if isinstance(courses, dict) and isinstance(courses.get("courses"), list)
            else courses
        )
        for d in (source_list or []):
            unwrapped = _unwrap_course_doc(d)
            if unwrapped:
                raw_docs.append(unwrapped)

    return _deduplicate_course_docs(raw_docs)


def _safe_load_attendance_sessions(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    if isinstance(doc.get("attendance_sessions"), list):
        return [s for s in doc["attendance_sessions"] if isinstance(s, dict)]
    cid = str(doc.get("id") or doc.get("course_id") or "").strip()
    if not cid:
        return []
    try:
        import db_persistence
        return list(db_persistence.list_attendance_sessions_db(cid) or [])
    except Exception:
        return []


def _safe_load_assessment_uploads(doc: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    if isinstance(doc.get("assessment_uploads"), list):
        return [u for u in doc["assessment_uploads"] if isinstance(u, dict)]
    cid = str(doc.get("id") or doc.get("course_id") or "").strip()
    if not cid:
        return []
    try:
        import db_persistence
        return list(db_persistence.list_assessment_uploads_db(cid) or [])
    except Exception:
        return []


def _safe_load_cqi_plan_record(doc: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if isinstance(doc.get("cqi_plan_record"), dict):
        return doc["cqi_plan_record"]
    cid = str(doc.get("id") or doc.get("course_id") or "").strip()
    if not cid:
        return None
    try:
        import db_persistence
        rec = db_persistence.get_cqi_plan_db(cid)
        return rec if isinstance(rec, dict) else None
    except Exception:
        return None


def _compute_review_turnaround_days(doc: Dict[str, Any]) -> Optional[float]:
    """Computes review turnaround duration (days) from submission to approval if completed."""
    wf = syllabus_workflow.get_workflow(doc)
    status = str(wf.get("status") or "").strip().lower()
    submitted_at = wf.get("submitted_at")
    approved_at = wf.get("dean_approved_at") or wf.get("approved_at")
    if not approved_at and status == "approved":
        sigs = wf.get("signatures") or []
        if sigs and isinstance(sigs[-1], dict):
            approved_at = sigs[-1].get("signed_at")
    if not submitted_at or not approved_at:
        return None
    try:
        dt_start = time_utils.parse_manila_dt(submitted_at)
        dt_end = time_utils.parse_manila_dt(approved_at)
        if dt_start is not None and dt_end is not None:
            diff_days = (dt_end - dt_start).total_seconds() / 86400.0
            if diff_days >= 0:
                return round(diff_days, 2)
    except Exception:
        pass
    return None


def _course_has_recorded_scores(doc: Dict[str, Any]) -> bool:
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    students = bp.get("students") or []
    for st in students:
        if not isinstance(st, dict):
            continue
        for score_key in ("scores", "clo_scores"):
            scores = st.get(score_key)
            if isinstance(scores, dict) and any(
                v is not None and str(v).strip() != "" for v in scores.values()
            ):
                return True
        if models.normalize_student_special_status(st) in ("INC", "DRP"):
            return True
    return False


def _compute_avg_afg(doc: Dict[str, Any]) -> Tuple[Optional[float], List[float]]:
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    cats = bp.get("categories") or []
    students = [s for s in (bp.get("students") or []) if isinstance(s, dict)]
    if not students:
        return None, []
    try:
        passing_pct = float(meta.get("passing_percentage") or 75.0)
    except (TypeError, ValueError):
        passing_pct = 75.0
    ttable = models.build_transmutation_table(passing_pct)
    has_recorded = _course_has_recorded_scores(doc)
    vals: List[float] = []
    for st in students:
        try:
            res = models.compute_student_afg_fields(st, cats, meta, ttable=ttable)
            raw_afg = res.get("afg_rounded")
            if raw_afg is not None and res.get("outcome_category") not in ("dropped", "incomplete"):
                f_val = float(raw_afg)
                if f_val > 0 or has_recorded:
                    vals.append(f_val)
        except Exception:
            continue
    avg = round(sum(vals) / len(vals), 2) if vals else None
    return avg, vals


def _build_student_standing_rollup(
    user: Dict[str, Any],
    resolved_program: str,
    norm_ay: str,
    norm_sem: str,
    all_courses: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Computes Section 8 live student standing & delinquency rollup via lazy import
    to avoid circular imports with student_monitoring_engine.
    """
    try:
        import student_monitoring_engine

        directory = student_monitoring_engine.get_student_monitoring_directory(
            user,
            filters={
                "program": resolved_program,
                "academic_year": norm_ay,
                "semester": norm_sem,
            },
            courses_override=all_courses,
        )
        kpis = (directory or {}).get("kpis") or {}
        total_students = int(kpis.get("total_students") or 0)
        return {
            "total_students": total_students,
            "regular": int(kpis.get("regular") or 0),
            "irregular": int(kpis.get("irregular") or 0),
            "good_standing": int(kpis.get("good_standing") or 0),
            "warning": int(kpis.get("warning") or 0),
            "probation": int(kpis.get("probation") or 0),
            "dismissal": int(kpis.get("dismissal") or 0),
            "residency_alert": int(kpis.get("residency_alert") or 0),
            "includes_manual_grades": True,
            "status": (
                "Live (Includes Class Records & Manual TOR Entries)"
                if total_students > 0
                else "No Enrolled Students"
            ),
        }
    except PermissionError as exc:
        logger.debug("Student standing rollup unauthorized for %s: %s", (user or {}).get("username"), exc)
    except Exception as exc:
        logger.warning("Failed to compute student standing rollup: %s", exc)
    return {
        "total_students": 0,
        "regular": 0,
        "irregular": 0,
        "good_standing": 0,
        "warning": 0,
        "probation": 0,
        "dismissal": 0,
        "residency_alert": 0,
        "includes_manual_grades": True,
        "status": "Unavailable",
    }


# ---------------------------------------------------------------------------
# Public API 1: Dropdown Options (RBAC-scoped)
# ---------------------------------------------------------------------------

def get_semestral_report_options(
    user: Dict[str, Any],
    courses: Optional[List[Dict[str, Any]]] = None,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """
    Returns RBAC-scoped filter options (Academic Years, Semesters, Degree Programs)
    for the Semestral Report per Program dashboard ribbon.
    """
    all_courses = _load_courses_readonly(courses, force_refresh=force_refresh)
    scope_info = _resolve_rbac_scope(user, all_courses)
    accessible = scope_info["accessible_courses"]

    ay_set: Set[str] = set(DEFAULT_ACADEMIC_YEARS)
    sem_set: Set[str] = set(DEFAULT_SEMESTERS)
    for doc in accessible:
        ay, sem = _extract_course_ay_sem(doc)
        if ay:
            ay_set.add(ay)
        if sem:
            sem_set.add(sem)

    sem_order = {"1st Semester": 1, "2nd Semester": 2, "Midyear Term": 3, "3rd Trimester": 4}
    academic_years = sorted(ay_set, reverse=True)
    semesters = sorted(sem_set, key=lambda s: (sem_order.get(s, 99), s))
    program_objects = scope_info["program_objects"]
    default_program = program_objects[0]["code"] if program_objects else ""

    return {
        "scope": scope_info["scope"],
        "scope_label": scope_info["scope_label"],
        "role": str(user.get("role") or "faculty").strip().lower(),
        "academic_years": academic_years,
        "semesters": semesters,
        "programs": program_objects,
        "default_academic_year": academic_years[0] if academic_years else DEFAULT_ACADEMIC_YEARS[0],
        "default_semester": "1st Semester" if "1st Semester" in semesters else (semesters[0] if semesters else DEFAULT_SEMESTERS[0]),
        "default_program": default_program,
        "total_accessible_courses": len(accessible),
    }


# ---------------------------------------------------------------------------
# Public API 2: Full 8-Section Consolidation Report
# ---------------------------------------------------------------------------

def build_semestral_program_report(
    program_code: str,
    academic_year: str,
    semester: str,
    user: Dict[str, Any],
    courses: Optional[List[Dict[str, Any]]] = None,
    force_refresh: bool = True,
) -> Dict[str, Any]:
    """
    Consolidates all 8 cross-source sections strictly read-only for the requested
    (program_code, academic_year, semester) under the caller's RBAC scope.
    Never crashes when sub-reports are missing; reports clear Pending/Not Uploaded/Not Recorded flags.
    """
    all_courses = _load_courses_readonly(courses, force_refresh=force_refresh)
    scope_info = _resolve_rbac_scope(user, all_courses)
    scope = scope_info["scope"]
    allowed_programs = scope_info["allowed_programs"]

    req_prog_raw = str(program_code or "").strip()
    if not req_prog_raw:
        req_prog = "ALL" if scope == "college" else (allowed_programs[0] if allowed_programs else "")
    elif req_prog_raw.upper() == "ALL":
        if scope == "program_head":
            raise PermissionError("Forbidden: Program Heads must generate reports scoped to their assigned program.")
        req_prog = "ALL"
    else:
        req_prog = cdio_iga_engine.normalize_program_bs(req_prog_raw)
        if scope == "program_head" and req_prog not in allowed_programs:
            raise PermissionError(f"Forbidden: Program Head is not authorized for program '{req_prog}'.")
        if scope == "faculty" and allowed_programs and req_prog not in allowed_programs:
            raise PermissionError(f"Forbidden: You do not own or co-author courses in '{req_prog}'.")

    req_ay = _normalize_academic_year(academic_year) or DEFAULT_ACADEMIC_YEARS[0]
    req_sem = _normalize_semester(semester) or DEFAULT_SEMESTERS[0]

    # Filter accessible courses strictly by program, AY, and semester
    filtered_courses: List[Dict[str, Any]] = []
    for doc in scope_info["accessible_courses"]:
        doc_progs = _extract_course_programs(doc)
        if req_prog and req_prog != "ALL" and req_prog not in doc_progs:
            continue
        doc_ay, doc_sem = _extract_course_ay_sem(doc)
        if req_ay != "ALL" and doc_ay != req_ay:
            continue
        if req_sem != "ALL" and doc_sem != req_sem:
            continue
        filtered_courses.append(doc)

    # Sort cleanly by course_code, section
    filtered_courses.sort(
        key=lambda d: (
            str(d.get("course_code") or (d.get("blueprint") or {}).get("metadata", {}).get("course_code") or "").upper(),
            str(d.get("section") or (d.get("blueprint") or {}).get("metadata", {}).get("section") or "").upper(),
        )
    )

    # Accumulators for all 7 sections
    status_counts: Counter[str] = Counter()
    approved_count = 0
    turnaround_days: List[float] = []
    mid02_completed = 0
    mid02_pending = 0
    mid02_recs: Counter[str] = Counter()

    ack_courses: List[Dict[str, Any]] = []
    ack_met_80 = 0
    ack_pct_vals: List[float] = []

    cr_total_enrolled = 0
    cr_passed = 0
    cr_failed = 0
    cr_drp = 0
    cr_inc = 0
    cr_all_afg: List[float] = []
    transmuted_totals: Dict[str, int] = {b: 0 for b in TRANSMUTED_BRACKETS}
    cr_recorded_courses = 0
    cr_pending_courses = 0

    att_present = 0
    att_tardy = 0
    att_absent = 0
    att_no_class = 0
    att_make_up = 0
    att_total_sessions = 0
    att_recorded_courses = 0
    att_pct_vals: List[float] = []

    clo_total = 0
    clo_met = 0
    clo_missed = 0
    clo_unscored = 0
    clo_att_vals: List[float] = []
    recurring_weak_clos: List[Dict[str, Any]] = []
    clo_recorded_courses = 0

    cdio_acc: Dict[str, Dict[str, Any]] = {}
    iga_acc: Dict[str, Dict[str, Any]] = {}
    cdio_iga_courses_with_data = 0

    upload_slots_total = 0
    upload_slots_completed = 0
    total_uploaded_files = 0
    uploads_pending_courses = 0
    cqi_submitted = 0
    cqi_pending = 0
    cqi_revisit_counts: Counter[str] = Counter()

    course_rows: List[Dict[str, Any]] = []
    missing_summary: Dict[str, int] = {
        "syllabus_pending": 0,
        "mid02_pending": 0,
        "mid07_pending": 0,
        "class_record_pending": 0,
        "attendance_not_recorded": 0,
        "clo_pending": 0,
        "uploads_not_uploaded": 0,
        "cqi_pending": 0,
    }

    for doc in filtered_courses:
        bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
        meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
        cid = str(doc.get("id") or doc.get("course_id") or "")
        ccode = str(doc.get("course_code") or meta.get("course_code") or cid).strip()
        ctitle = str(doc.get("course_title") or meta.get("course_title") or "").strip()
        section = str(doc.get("section") or meta.get("section") or "").strip()
        instructor = str(
            meta.get("faculty_name")
            or doc.get("faculty_name")
            or doc.get("instructor")
            or doc.get("owner")
            or ""
        ).strip()
        doc_progs = _extract_course_programs(doc)
        doc_ay, doc_sem = _extract_course_ay_sem(doc)

        # --- Section 1: Curriculum & Syllabus Compliance ---
        try:
            wf = syllabus_workflow.get_workflow(doc)
        except Exception:
            wf = {}
        wf_status = str(wf.get("status") or "draft").strip().lower()
        status_counts[wf_status] += 1
        is_approved = (wf_status == "approved")
        if is_approved:
            approved_count += 1
        else:
            missing_summary["syllabus_pending"] += 1

        tdays = _compute_review_turnaround_days(doc)
        if tdays is not None:
            turnaround_days.append(tdays)

        cl = wf.get("checklist") if isinstance(wf.get("checklist"), dict) else {}
        mid02_rec = str(cl.get("overall_recommendation") or "").strip()
        mid02_done = bool(cl.get("updated_at") or mid02_rec)
        if mid02_done:
            mid02_completed += 1
            if mid02_rec:
                mid02_recs[mid02_rec] += 1
        else:
            mid02_pending += 1
            missing_summary["mid02_pending"] += 1
        mid02_label = mid02_rec if mid02_rec else (STATUS_RECORDED if mid02_done else STATUS_PENDING_SUBMISSION)

        # --- Section 2: Student Acknowledgment (FM-USeP-MID-07) ---
        try:
            ack_stats = syllabus_workflow.get_student_acknowledgment_stats(doc)
        except Exception:
            ack_stats = {
                "total_students": 0,
                "total_acknowledged": 0,
                "percentage": 0.0,
                "min_required": 0,
                "meets_threshold": False,
            }
        ack_total = int(ack_stats.get("total_students") or 0)
        ack_done = int(ack_stats.get("total_acknowledged") or 0)
        ack_pct = float(ack_stats.get("percentage") or 0.0)
        ack_met = bool(ack_stats.get("meets_threshold"))
        if ack_total > 0:
            ack_pct_vals.append(ack_pct)
            if ack_met:
                ack_met_80 += 1
            else:
                missing_summary["mid07_pending"] += 1
            ack_status_label = f"{ack_pct:.1f}% ({ack_done}/{ack_total})"
        else:
            missing_summary["mid07_pending"] += 1
            ack_status_label = STATUS_PENDING_SUBMISSION

        ack_courses.append({
            "course_id": cid,
            "course_code": ccode,
            "section": section,
            "total_students": ack_total,
            "total_acknowledged": ack_done,
            "percentage": ack_pct,
            "meets_80": ack_met,
            "status": "Met (>=80%)" if ack_met else (STATUS_PENDING_SUBMISSION if ack_total == 0 else "Below 80%"),
        })

        # --- Section 3: Class Record Grade Outcomes ---
        has_scores = _course_has_recorded_scores(doc)
        try:
            go = grade_analytics_engine.summarize_course_grade_outcomes(doc)
        except Exception:
            go = {
                "total_students": len(bp.get("students") or []),
                "passed": {"count": 0},
                "failed": {"count": 0},
                "dropped": {"count": 0},
                "incomplete": {"count": 0},
                "bracket_counts": {b: 0 for b in TRANSMUTED_BRACKETS},
            }
        enrolled = int(go.get("total_students") or 0)
        cr_total_enrolled += enrolled
        if enrolled > 0 and has_scores:
            cr_recorded_courses += 1
            p_cnt = int((go.get("passed") or {}).get("count") or 0)
            f_cnt = int((go.get("failed") or {}).get("count") or 0)
            d_cnt = int((go.get("dropped") or {}).get("count") or 0)
            i_cnt = int((go.get("incomplete") or {}).get("count") or 0)
            cr_passed += p_cnt
            cr_failed += f_cnt
            cr_drp += d_cnt
            cr_inc += i_cnt
            bc = go.get("bracket_counts") or {}
            for b in TRANSMUTED_BRACKETS:
                transmuted_totals[b] += int(bc.get(b) or 0)
            course_afg, course_afg_list = _compute_avg_afg(doc)
            cr_all_afg.extend(course_afg_list)
            cr_status_label = f"Recorded (Avg {course_afg:.2f})" if course_afg is not None else STATUS_RECORDED
        else:
            cr_pending_courses += 1
            missing_summary["class_record_pending"] += 1
            course_afg = None
            p_cnt = f_cnt = d_cnt = i_cnt = 0
            cr_status_label = STATUS_PENDING_SUBMISSION

        # --- Section 4: Attendance Summary ---
        sessions = _safe_load_attendance_sessions(doc)
        if sessions:
            try:
                att_sum = attendance_engine.build_course_attendance_summary(doc, sessions)
                att_kpis = att_sum.get("kpis") or {}
                att_roster = att_sum.get("roster") or []
                c_present = sum(int(r.get("present_count") or 0) for r in att_roster)
                c_tardy = sum(int(r.get("tardy_count") or 0) for r in att_roster)
                c_absent = sum(int(r.get("absent_count") or 0) for r in att_roster)
                c_no_class = int(att_kpis.get("no_class_days") or 0)
                c_make_up = int(att_kpis.get("make_up_classes") or 0)
                c_pct = float(att_kpis.get("average_attendance_pct") or 0.0)
                att_present += c_present
                att_tardy += c_tardy
                att_absent += c_absent
                att_no_class += c_no_class
                att_make_up += c_make_up
                att_total_sessions += len(sessions)
                att_recorded_courses += 1
                if int(att_kpis.get("conducted_sessions") or 0) > 0:
                    att_pct_vals.append(c_pct)
                att_status_label = f"{c_pct:.1f}% ({len(sessions)} sess)" if int(att_kpis.get("conducted_sessions") or 0) > 0 else STATUS_RECORDED
            except Exception as exc:
                logger.debug("Attendance rollup skipped for %s: %s", cid, exc)
                missing_summary["attendance_not_recorded"] += 1
                att_status_label = STATUS_NOT_YET_RECORDED
        else:
            missing_summary["attendance_not_recorded"] += 1
            att_status_label = STATUS_NOT_YET_RECORDED

        # --- Section 5: CLO Assessment Rollups ---
        c_clo_met = 0
        c_clo_total = 0
        c_clo_avg: Optional[float] = None
        try:
            clo_metrics, _, _ = clo_narrative_engine.compute_clo_metrics(bp)
            c_clo_total = len(clo_metrics or [])
            c_scored_vals: List[float] = []
            for m in (clo_metrics or []):
                clo_total += 1
                if m.get("has_scores"):
                    pass_pct = float(m.get("pass_pct") or 0.0)
                    tgt_pct = float(m.get("target_class_pass_pct") or 75.0)
                    clo_att_vals.append(pass_pct)
                    c_scored_vals.append(pass_pct)
                    if m.get("attained"):
                        clo_met += 1
                        c_clo_met += 1
                    else:
                        clo_missed += 1
                        recurring_weak_clos.append({
                            "course_id": cid,
                            "course_code": ccode,
                            "section": section,
                            "co_id": str(m.get("co_id") or "").strip(),
                            "description": str(m.get("description") or "").strip()[:140],
                            "pass_pct": round(pass_pct, 1),
                            "target_class_pass_pct": round(tgt_pct, 1),
                            "gap_pct": round(tgt_pct - pass_pct, 1),
                            "weakest_sa_label": str(m.get("weakest_sa_label") or "").strip(),
                        })
                else:
                    clo_unscored += 1
            if c_scored_vals:
                clo_recorded_courses += 1
                c_clo_avg = round(sum(c_scored_vals) / len(c_scored_vals), 1)
                clo_status_label = f"{c_clo_met}/{c_clo_total} met ({c_clo_avg:.1f}%)"
            else:
                missing_summary["clo_pending"] += 1
                clo_status_label = STATUS_PENDING_SUBMISSION
        except Exception as exc:
            logger.debug("CLO rollup skipped for %s: %s", cid, exc)
            missing_summary["clo_pending"] += 1
            clo_status_label = STATUS_PENDING_SUBMISSION

        # --- Section 6: CDIO & IGA Rollups + Uploads fetch ---
        uploads_list = _safe_load_assessment_uploads(doc)
        try:
            ci_rep = cdio_iga_engine.compute_course_cdio_iga_report(doc, assessment_uploads=uploads_list)
            has_ci_scores = False
            for std in (ci_rep.get("cdio_results") or []):
                code = str(std.get("code") or "").strip()
                if not code:
                    continue
                bucket = cdio_acc.setdefault(code, {
                    "code": code,
                    "title": str(std.get("title") or code),
                    "section_id": str(std.get("section_id") or ""),
                    "att_vals": [],
                    "met_count": 0,
                    "courses_count": 0,
                })
                bucket["courses_count"] += 1
                att_v = std.get("attainment_pct")
                if att_v is not None and has_scores:
                    fv = float(att_v)
                    bucket["att_vals"].append(fv)
                    has_ci_scores = True
                    if std.get("attained") or fv >= float(std.get("target_class_pass_pct") or 75.0):
                        bucket["met_count"] += 1

            for dom in (ci_rep.get("iga_results") or []):
                code = str(dom.get("code") or "").strip()
                if not code:
                    continue
                bucket = iga_acc.setdefault(code, {
                    "code": code,
                    "title": str(dom.get("title") or code),
                    "short_label": str(dom.get("short_label") or code),
                    "att_vals": [],
                    "met_count": 0,
                    "courses_count": 0,
                })
                bucket["courses_count"] += 1
                att_v = dom.get("attainment_pct")
                if att_v is not None and has_scores:
                    fv = float(att_v)
                    bucket["att_vals"].append(fv)
                    has_ci_scores = True
                    if dom.get("attained") or fv >= float(dom.get("target_class_pass_pct") or 75.0):
                        bucket["met_count"] += 1
            if has_ci_scores:
                cdio_iga_courses_with_data += 1
        except Exception as exc:
            logger.debug("CDIO/IGA rollup skipped for %s: %s", cid, exc)

        # --- Section 7: Evidence Uploads & CQI ---
        c_slots_total = 0
        c_slots_done = 0
        try:
            up_payload = assessment_uploads_engine.build_assessment_uploads_payload(doc, uploads=uploads_list)
            st_up = up_payload.get("stats") or {}
            c_slots_total = int(st_up.get("total_slots") or 0)
            c_slots_done = int(st_up.get("uploaded_slots") or 0)
            c_files = int(st_up.get("total_files") or 0)
            upload_slots_total += c_slots_total
            upload_slots_completed += c_slots_done
            total_uploaded_files += c_files
            if c_slots_done > 0:
                upload_status_label = f"{c_slots_done}/{c_slots_total} slots ({c_files} files)"
            else:
                uploads_pending_courses += 1
                missing_summary["uploads_not_uploaded"] += 1
                upload_status_label = STATUS_NOT_YET_UPLOADED
        except Exception as exc:
            logger.debug("Uploads rollup skipped for %s: %s", cid, exc)
            uploads_pending_courses += 1
            missing_summary["uploads_not_uploaded"] += 1
            upload_status_label = STATUS_NOT_YET_UPLOADED

        cqi_rec = _safe_load_cqi_plan_record(doc)
        bp_cqi = bp.get("cqi_plan") if isinstance(bp.get("cqi_plan"), dict) else {}
        cqi_status_raw = str((cqi_rec or {}).get("status") or bp_cqi.get("status") or "").strip().lower()
        has_cqi_content = bool((cqi_rec or {}).get("plan_data") or bp_cqi.get("action_items") or bp_cqi.get("actions"))
        if cqi_status_raw in ("submitted", "approved", "reviewed", "endorsed") or (has_cqi_content and cqi_status_raw != "draft"):
            cqi_submitted += 1
            plan_row_ctx = cqi_rec if cqi_rec else {"course_id": cid, "course_code": ccode, "semester_ay": f"{doc_sem}, A.Y. {doc_ay}", "status": cqi_status_raw or "submitted"}
            try:
                rev_st = cqi_engine.evaluate_revisit_status(plan_row_ctx, all_courses=all_courses)
            except Exception:
                rev_st = "scheduled"
            rev_label = str(rev_st or "scheduled").strip() or "scheduled"
            cqi_revisit_counts[rev_label] += 1
            cqi_status_label = f"{cqi_status_raw.title() or 'Submitted'} ({rev_label.replace('_', ' ').title()})"
        else:
            cqi_pending += 1
            missing_summary["cqi_pending"] += 1
            cqi_status_label = STATUS_PENDING_SUBMISSION

        course_rows.append({
            "course_id": cid,
            "course_code": ccode,
            "course_title": ctitle,
            "section": section,
            "programs": doc_progs,
            "instructor": instructor or "Unassigned",
            "academic_year": doc_ay,
            "semester": doc_sem,
            "syllabus_status": wf_status,
            "syllabus_status_label": syllabus_workflow.status_label(wf_status) if hasattr(syllabus_workflow, "status_label") else wf_status.replace("_", " ").title(),
            "mid02_status": mid02_label,
            "mid02_completed": mid02_done,
            "mid07_pct": ack_pct if ack_total > 0 else None,
            "mid07_status": ack_status_label,
            "mid07_met_80": ack_met,
            "enrolled": enrolled,
            "passed": p_cnt,
            "failed": f_cnt,
            "drp": d_cnt,
            "inc": i_cnt,
            "avg_afg_rounded": course_afg,
            "class_record_status": cr_status_label,
            "attendance_status": att_status_label,
            "clo_met": c_clo_met,
            "clo_total": c_clo_total,
            "clo_avg_pct": c_clo_avg,
            "clo_status": clo_status_label,
            "upload_slots_completed": c_slots_done,
            "upload_slots_total": c_slots_total,
            "uploads_status": upload_status_label,
            "cqi_status": cqi_status_label,
            "turnaround_days": tdays,
        })

    offered_count = len(filtered_courses)
    recurring_weak_clos.sort(key=lambda r: (r["pass_pct"], -r["gap_pct"], r["course_code"], r["co_id"]))

    cdio_standards_out = []
    for code in sorted(cdio_acc.keys()):
        b = cdio_acc[code]
        avg_v = round(sum(b["att_vals"]) / len(b["att_vals"]), 1) if b["att_vals"] else None
        cdio_standards_out.append({
            "code": code,
            "title": b["title"],
            "section_id": b["section_id"],
            "courses_count": b["courses_count"],
            "scored_count": len(b["att_vals"]),
            "met_count": b["met_count"],
            "avg_attainment_pct": avg_v,
            "status": STATUS_RECORDED if avg_v is not None else STATUS_PENDING_SUBMISSION,
        })

    iga_domains_out = []
    for code in sorted(iga_acc.keys()):
        b = iga_acc[code]
        avg_v = round(sum(b["att_vals"]) / len(b["att_vals"]), 1) if b["att_vals"] else None
        iga_domains_out.append({
            "code": code,
            "title": b["title"],
            "short_label": b["short_label"],
            "courses_count": b["courses_count"],
            "scored_count": len(b["att_vals"]),
            "met_count": b["met_count"],
            "avg_attainment_pct": avg_v,
            "status": STATUS_RECORDED if avg_v is not None else STATUS_PENDING_SUBMISSION,
        })

    cdio_all_avgs = [x["avg_attainment_pct"] for x in cdio_standards_out if x["avg_attainment_pct"] is not None]
    iga_all_avgs = [x["avg_attainment_pct"] for x in iga_domains_out if x["avg_attainment_pct"] is not None]

    section_1 = {
        "offered_courses": offered_count,
        "status_counts": dict(status_counts),
        "approved_count": approved_count,
        "approved_pct": round((approved_count / offered_count) * 100.0, 1) if offered_count else 0.0,
        "avg_review_turnaround_days": round(sum(turnaround_days) / len(turnaround_days), 2) if turnaround_days else None,
        "mid02_summary": {
            "completed_count": mid02_completed,
            "pending_count": mid02_pending,
            "recommendations": dict(mid02_recs),
        },
        "status": STATUS_RECORDED if offered_count > 0 else STATUS_PENDING_SUBMISSION,
    }

    section_2 = {
        "courses": ack_courses,
        "met_80_count": ack_met_80,
        "total_courses": offered_count,
        "avg_pct": round(sum(ack_pct_vals) / len(ack_pct_vals), 1) if ack_pct_vals else 0.0,
        "pending_count": offered_count - len(ack_pct_vals),
        "status": STATUS_RECORDED if ack_pct_vals else STATUS_PENDING_SUBMISSION,
    }

    section_3 = {
        "total_enrolled": cr_total_enrolled,
        "passed": cr_passed,
        "failed": cr_failed,
        "drp": cr_drp,
        "inc": cr_inc,
        "avg_afg_rounded": round(sum(cr_all_afg) / len(cr_all_afg), 2) if cr_all_afg else None,
        "transmuted_breakdown": transmuted_totals,
        "recorded_courses": cr_recorded_courses,
        "pending_courses": cr_pending_courses,
        "status": STATUS_RECORDED if cr_recorded_courses > 0 else STATUS_PENDING_SUBMISSION,
    }

    section_4 = {
        "present": att_present,
        "tardy": att_tardy,
        "absent": att_absent,
        "no_class": att_no_class,
        "make_up_class": att_make_up,
        "total_sessions": att_total_sessions,
        "recorded_courses": att_recorded_courses,
        "avg_attendance_pct": round(sum(att_pct_vals) / len(att_pct_vals), 1) if att_pct_vals else None,
        "status": STATUS_RECORDED if att_recorded_courses > 0 else STATUS_NOT_YET_RECORDED,
    }

    section_5 = {
        "total_clos": clo_total,
        "met_clos": clo_met,
        "missed_clos": clo_missed,
        "unscored_clos": clo_unscored,
        "avg_attainment_pct": round(sum(clo_att_vals) / len(clo_att_vals), 1) if clo_att_vals else None,
        "recurring_weak_clos": recurring_weak_clos[:25],
        "recorded_courses": clo_recorded_courses,
        "status": STATUS_RECORDED if clo_att_vals else STATUS_PENDING_SUBMISSION,
    }

    section_6 = {
        "cdio": {
            "mapped_count": len(cdio_standards_out),
            "scored_count": sum(1 for x in cdio_standards_out if x["avg_attainment_pct"] is not None),
            "met_count": sum(x["met_count"] for x in cdio_standards_out),
            "avg_attainment_pct": round(sum(cdio_all_avgs) / len(cdio_all_avgs), 1) if cdio_all_avgs else None,
            "standards": cdio_standards_out,
        },
        "iga": {
            "mapped_count": len(iga_domains_out),
            "scored_count": sum(1 for x in iga_domains_out if x["avg_attainment_pct"] is not None),
            "met_count": sum(x["met_count"] for x in iga_domains_out),
            "avg_attainment_pct": round(sum(iga_all_avgs) / len(iga_all_avgs), 1) if iga_all_avgs else None,
            "domains": iga_domains_out,
        },
        "courses_with_data": cdio_iga_courses_with_data,
        "status": STATUS_RECORDED if cdio_iga_courses_with_data > 0 else STATUS_PENDING_SUBMISSION,
    }

    upload_comp_pct = round((upload_slots_completed / upload_slots_total) * 100.0, 1) if upload_slots_total > 0 else 0.0
    section_7 = {
        "upload_slots_total": upload_slots_total,
        "upload_slots_completed": upload_slots_completed,
        "upload_completion_pct": upload_comp_pct,
        "total_uploaded_files": total_uploaded_files,
        "uploads_pending_courses": uploads_pending_courses,
        "cqi_plans_submitted": cqi_submitted,
        "cqi_plans_pending": cqi_pending,
        "cqi_revisit_statuses": dict(cqi_revisit_counts),
        "uploads_status": STATUS_RECORDED if upload_slots_completed > 0 else STATUS_NOT_YET_UPLOADED,
        "cqi_status": STATUS_RECORDED if cqi_submitted > 0 else STATUS_PENDING_SUBMISSION,
    }

    # --- Section 8: Student Academic Standing & Delinquency Rollup ---
    section_8 = _build_student_standing_rollup(
        user=user,
        resolved_program=req_prog,
        norm_ay=req_ay,
        norm_sem=req_sem,
        all_courses=all_courses,
    )

    generated_by = str(user.get("full_name") or user.get("username") or "Academic User").strip()
    data_as_of_pst = _format_data_as_of_pst()

    return {
        "program_code": req_prog,
        "program_label": _program_label(req_prog),
        "academic_year": req_ay,
        "semester": req_sem,
        "scope": scope,
        "scope_label": scope_info["scope_label"],
        "generated_by": generated_by,
        "data_as_of_pst": data_as_of_pst,
        "generated_at_pst": data_as_of_pst,
        "offered_courses_count": offered_count,
        "curriculum_syllabus_compliance": section_1,
        "student_acknowledgment": section_2,
        "class_record_outcomes": section_3,
        "attendance_summary": section_4,
        "clo_assessment_rollups": section_5,
        "cdio_iga_rollups": section_6,
        "evidence_and_cqi": section_7,
        "student_standing_rollup": section_8,
        "course_rows": course_rows,
        "missing_sources_summary": missing_summary,
    }


# ---------------------------------------------------------------------------
# White-Paper Exporter 1: PDF (fpdf2, Latin-1 sanitized)
# ---------------------------------------------------------------------------

def export_semestral_report_pdf(report: Dict[str, Any]) -> bytes:
    """Renders a clean white-paper institutional PDF report (zero dark-theme bleed)."""
    from fpdf import FPDF

    prog_lbl = _latin1(report.get("program_label") or report.get("program_code") or "ALL")
    ay_lbl = _latin1(report.get("academic_year") or "")
    sem_lbl = _latin1(report.get("semester") or "")
    data_as_of_pst = _latin1(report.get("data_as_of_pst") or report.get("generated_at_pst") or _format_data_as_of_pst())
    gen_by = _latin1(report.get("generated_by") or "Academic User")

    class _SemestralPDF(FPDF):
        def header(self):
            self.set_font("Helvetica", "B", 10)
            self.set_text_color(15, 23, 42)
            self.cell(0, 5, "UNIVERSITY OF SOUTHEASTERN PHILIPPINES", align="C", new_x="LMARGIN", new_y="NEXT")
            self.set_font("Helvetica", "", 8)
            self.set_text_color(71, 85, 105)
            self.cell(0, 4, "COLLEGE OF ENGINEERING  |  OUTCOMES-BASED EDUCATION QUALITY ASSURANCE", align="C", new_x="LMARGIN", new_y="NEXT")
            self.set_font("Helvetica", "B", 11)
            self.set_text_color(30, 58, 138)
            self.cell(0, 6, "SEMESTRAL PROGRAM CONSOLIDATED REPORT", align="C", new_x="LMARGIN", new_y="NEXT")
            self.set_draw_color(203, 213, 225)
            self.set_line_width(0.4)
            w = self.w - self.l_margin - self.r_margin
            self.line(self.l_margin, self.get_y() + 1.5, self.l_margin + w, self.get_y() + 1.5)
            self.ln(4)

        def footer(self):
            self.set_y(-12)
            self.set_font("Helvetica", "I", 7)
            self.set_text_color(100, 116, 139)
            self.cell(0, 5, _latin1(f"USeP CoE Semestral Report | {prog_lbl} | {sem_lbl} AY {ay_lbl} | Page {self.page_no()}/{{nb}}"), align="C")

    pdf = _SemestralPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=16)
    pdf.alias_nb_pages()
    pdf.add_page()

    def _section_heading(num: str, title: str):
        pdf.ln(3)
        pdf.set_fill_color(241, 245, 249)
        pdf.set_draw_color(30, 58, 138)
        pdf.set_font("Helvetica", "B", 9.5)
        pdf.set_text_color(30, 58, 138)
        pdf.cell(0, 6.5, _latin1(f"  {num}. {title}"), border="L", fill=True, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(1.5)

    def _kv_row(pairs: List[Tuple[str, str]]):
        usable_w = pdf.w - pdf.l_margin - pdf.r_margin
        cell_w = usable_w / max(len(pairs), 1)
        pdf.set_text_color(15, 23, 42)
        for label, val in pairs:
            pdf.set_fill_color(248, 250, 252)
            pdf.set_draw_color(226, 232, 240)
            pdf.set_font("Helvetica", "B", 7.5)
            pdf.cell(cell_w, 5, _latin1(f"{label}: {val}"), border=1, fill=True)
        pdf.ln()

    # Meta header block
    pdf.set_font("Helvetica", "", 8)
    pdf.set_text_color(51, 65, 85)
    pdf.cell(100, 4.5, _latin1(f"Program: {prog_lbl} ({report.get('program_code', '')})"))
    pdf.cell(90, 4.5, _latin1(f"Data As Of: {data_as_of_pst}"), align="R", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(100, 4.5, _latin1(f"Term: {sem_lbl}  |  A.Y. {ay_lbl}"))
    pdf.cell(90, 4.5, _latin1(f"Prepared By: {gen_by}"), align="R", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 4.5, _latin1(f"Scope: {report.get('scope_label') or report.get('scope')}"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(1.5)

    s1 = report.get("curriculum_syllabus_compliance") or {}
    s2 = report.get("student_acknowledgment") or {}
    s3 = report.get("class_record_outcomes") or {}
    s4 = report.get("attendance_summary") or {}
    s5 = report.get("clo_assessment_rollups") or {}
    s6 = report.get("cdio_iga_rollups") or {}
    s7 = report.get("evidence_and_cqi") or {}
    s8 = report.get("student_standing_rollup") or {}

    # 1. Curriculum & Syllabus Compliance
    _section_heading("1", "Curriculum & Syllabus Compliance")
    mid02 = s1.get("mid02_summary") or {}
    turnaround = s1.get("avg_review_turnaround_days")
    _kv_row([
        ("Offered Courses", str(s1.get("offered_courses", 0))),
        ("Approved", f"{s1.get('approved_count', 0)} ({s1.get('approved_pct', 0.0):.1f}%)"),
        ("Avg Turnaround", f"{turnaround:.2f} days" if turnaround is not None else "N/A"),
        ("MID-02 Done/Pend", f"{mid02.get('completed_count', 0)}/{mid02.get('pending_count', 0)}"),
    ])
    sc = s1.get("status_counts") or {}
    if sc:
        pdf.set_font("Helvetica", "", 7.5)
        pdf.set_text_color(51, 65, 85)
        status_txt = ", ".join(f"{k.replace('_', ' ').title()}: {v}" for k, v in sorted(sc.items()))
        pdf.multi_cell(0, 4.5, _latin1(f"Workflow Status Breakdown: {status_txt}"))

    # 2. Student Acknowledgment (FM-USeP-MID-07)
    _section_heading("2", "Student Acknowledgment (FM-USeP-MID-07)")
    _kv_row([
        ("Total Courses", str(s2.get("total_courses", 0))),
        ("Met >=80% Threshold", str(s2.get("met_80_count", 0))),
        ("Average Ack Rate", f"{s2.get('avg_pct', 0.0):.1f}%"),
        ("Status", str(s2.get("status", STATUS_PENDING_SUBMISSION))),
    ])

    # 3. Class Record Grade Outcomes
    _section_heading("3", "Class Record Grade Outcomes (12-Bracket Transmuted)")
    avg_afg = s3.get("avg_afg_rounded")
    _kv_row([
        ("Enrolled", str(s3.get("total_enrolled", 0))),
        ("Passed / Failed", f"{s3.get('passed', 0)} / {s3.get('failed', 0)}"),
        ("INC / DRP", f"{s3.get('inc', 0)} / {s3.get('drp', 0)}"),
        ("Avg AFG Rounded", f"{avg_afg:.2f}" if avg_afg is not None else "N/A"),
    ])
    tb = s3.get("transmuted_breakdown") or {}
    col_w = 190.0 / len(TRANSMUTED_BRACKETS)
    pdf.set_font("Helvetica", "B", 6.5)
    pdf.set_fill_color(30, 58, 138)
    pdf.set_text_color(255, 255, 255)
    for b in TRANSMUTED_BRACKETS:
        pdf.cell(col_w, 5, b, border=1, align="C", fill=True)
    pdf.ln()
    pdf.set_font("Helvetica", "", 7)
    pdf.set_text_color(15, 23, 42)
    for b in TRANSMUTED_BRACKETS:
        pdf.cell(col_w, 5, str(tb.get(b, 0)), border=1, align="C")
    pdf.ln()

    # 4. Attendance Summary
    _section_heading("4", "Attendance Summary")
    att_avg = s4.get("avg_attendance_pct")
    _kv_row([
        ("Status", str(s4.get("status", STATUS_NOT_YET_RECORDED))),
        ("Recorded Courses", str(s4.get("recorded_courses", 0))),
        ("Avg Attendance", f"{att_avg:.1f}%" if att_avg is not None else "N/A"),
        ("Sessions", str(s4.get("total_sessions", 0))),
    ])
    _kv_row([
        ("Present", str(s4.get("present", 0))),
        ("Tardy", str(s4.get("tardy", 0))),
        ("Absent", str(s4.get("absent", 0))),
        ("No Class / Make-Up", f"{s4.get('no_class', 0)} / {s4.get('make_up_class', 0)}"),
    ])

    # 5. CLO Assessment Rollups
    _section_heading("5", "CLO Assessment Rollups")
    clo_avg = s5.get("avg_attainment_pct")
    _kv_row([
        ("Total CLOs", str(s5.get("total_clos", 0))),
        ("Met / Missed", f"{s5.get('met_clos', 0)} / {s5.get('missed_clos', 0)}"),
        ("Unscored", str(s5.get("unscored_clos", 0))),
        ("Avg Attainment", f"{clo_avg:.1f}%" if clo_avg is not None else "N/A"),
    ])
    weak = (s5.get("recurring_weak_clos") or [])[:8]
    if weak:
        pdf.set_font("Helvetica", "B", 7)
        pdf.set_fill_color(254, 242, 242)
        pdf.set_text_color(153, 27, 27)
        pdf.cell(0, 5, "Recurring Weak CLOs (Top Missed Outcomes)", border=1, fill=True, new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 6.8)
        pdf.set_text_color(15, 23, 42)
        for item in weak:
            line = (
                f"{item.get('course_code')} ({item.get('section')}) {item.get('co_id')}: "
                f"{item.get('pass_pct', 0):.1f}% vs {item.get('target_class_pass_pct', 75):.1f}% target "
                f"(gap {item.get('gap_pct', 0):.1f}%) - {item.get('weakest_sa_label') or item.get('description', '')}"
            )
            pdf.cell(0, 4.3, _latin1(line[:135]), border="LRB", new_x="LMARGIN", new_y="NEXT")

    # 6. CDIO & IGA Rollups
    _section_heading("6", "CDIO Syllabus 3.0 & USeP IGA Rollups")
    cdio_s = s6.get("cdio") or {}
    iga_s = s6.get("iga") or {}
    _kv_row([
        ("CDIO Mapped / Scored", f"{cdio_s.get('mapped_count', 0)} / {cdio_s.get('scored_count', 0)}"),
        ("CDIO Avg Attainment", f"{cdio_s['avg_attainment_pct']:.1f}%" if cdio_s.get("avg_attainment_pct") is not None else "N/A"),
        ("IGA Mapped / Scored", f"{iga_s.get('mapped_count', 0)} / {iga_s.get('scored_count', 0)}"),
        ("IGA Avg Attainment", f"{iga_s['avg_attainment_pct']:.1f}%" if iga_s.get("avg_attainment_pct") is not None else "N/A"),
    ])

    # 7. Evidence Uploads & CQI Plans
    _section_heading("7", "Evidence Uploads & Continuous Quality Improvement (CQI)")
    _kv_row([
        ("Upload Slots", f"{s7.get('upload_slots_completed', 0)}/{s7.get('upload_slots_total', 0)} ({s7.get('upload_completion_pct', 0.0):.1f}%)"),
        ("Total Files", str(s7.get("total_uploaded_files", 0))),
        ("CQI Submitted / Pend", f"{s7.get('cqi_plans_submitted', 0)} / {s7.get('cqi_plans_pending', 0)}"),
        ("Uploads Status", str(s7.get("uploads_status", STATUS_NOT_YET_UPLOADED))),
    ])
    rev = s7.get("cqi_revisit_statuses") or {}
    if rev:
        pdf.set_font("Helvetica", "", 7.5)
        pdf.set_text_color(51, 65, 85)
        rev_txt = ", ".join(f"{k.replace('_', ' ').title()}: {v}" for k, v in sorted(rev.items()))
        pdf.multi_cell(0, 4.5, _latin1(f"CQI Revisit Statuses: {rev_txt}"))

    # 8. Student Academic Standing & Delinquency Rollup
    _section_heading("8", "Student Academic Standing & Delinquency Rollup")
    _kv_row([
        ("Total Students", str(s8.get("total_students", 0))),
        ("Regular", str(s8.get("regular", 0))),
        ("Irregular", str(s8.get("irregular", 0))),
        ("Good Standing", str(s8.get("good_standing", 0))),
    ])
    _kv_row([
        ("Warning", str(s8.get("warning", 0))),
        ("Probation", str(s8.get("probation", 0))),
        ("Dismissal / Advisement", str(s8.get("dismissal", 0))),
        ("Residency Alerts", str(s8.get("residency_alert", 0))),
    ])
    pdf.set_font("Helvetica", "I", 7)
    pdf.set_text_color(71, 85, 105)
    s8_status = s8.get("status") or "Unavailable"
    pdf.multi_cell(
        0,
        4.2,
        _latin1(f"Status: {s8_status}. Note: Standing rollup includes live Class Record grades and Manual/External Transcript (TOR) entries."),
    )

    # Page 2 (Landscape): Per-Course Consolidated Matrix
    pdf.add_page(orientation="L")
    pdf.set_font("Helvetica", "B", 9.5)
    pdf.set_text_color(30, 58, 138)
    pdf.cell(0, 6, _latin1(f"Per-Course Consolidated Summary Matrix ({len(report.get('course_rows') or [])} Offered Courses)"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(1)

    headers = ["Course / Sec", "Instructor", "Syllabus", "MID-02", "MID-07", "Class Record", "Attendance", "CLO Attainment", "Uploads", "CQI"]
    widths = [30, 32, 24, 24, 25, 29, 27, 29, 29, 28]
    pdf.set_fill_color(30, 58, 138)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 6.8)
    for h, w in zip(headers, widths):
        pdf.cell(w, 6, _latin1(h), border=1, align="C", fill=True)
    pdf.ln()

    pdf.set_font("Helvetica", "", 6.2)
    pdf.set_text_color(15, 23, 42)
    rows = report.get("course_rows") or []
    if not rows:
        pdf.cell(sum(widths), 8, "No offered courses matched the selected Program, Academic Year, and Semester.", border=1, align="C", new_x="LMARGIN", new_y="NEXT")
    else:
        for idx, r in enumerate(rows):
            fill = (idx % 2 == 1)
            pdf.set_fill_color(248, 250, 252) if fill else pdf.set_fill_color(255, 255, 255)
            vals = [
                f"{r.get('course_code', '')} ({r.get('section', '')})",
                str(r.get("instructor") or "")[:22],
                str(r.get("syllabus_status_label") or "")[:18],
                str(r.get("mid02_status") or "")[:18],
                str(r.get("mid07_status") or "")[:18],
                str(r.get("class_record_status") or "")[:21],
                str(r.get("attendance_status") or "")[:20],
                str(r.get("clo_status") or "")[:21],
                str(r.get("uploads_status") or "")[:21],
                str(r.get("cqi_status") or "")[:21],
            ]
            for v, w in zip(vals, widths):
                pdf.cell(w, 5.5, _latin1(v), border=1, align="L", fill=fill)
            pdf.ln()

    raw = pdf.output()
    return bytes(raw) if isinstance(raw, (bytes, bytearray)) else raw.encode("latin-1")


# ---------------------------------------------------------------------------
# White-Paper Exporter 2: DOCX (python-docx)
# ---------------------------------------------------------------------------

def export_semestral_report_docx(report: Dict[str, Any]) -> bytes:
    """Renders a clean white-paper institutional Word (.docx) report."""
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.shared import Inches, Pt, RGBColor

    doc = Document()
    for section in doc.sections:
        section.top_margin = Inches(0.6)
        section.bottom_margin = Inches(0.6)
        section.left_margin = Inches(0.6)
        section.right_margin = Inches(0.6)

    navy = RGBColor(30, 58, 138)
    slate = RGBColor(71, 85, 105)

    p_hdr = doc.add_paragraph()
    p_hdr.alignment = 1
    r1 = p_hdr.add_run("UNIVERSITY OF SOUTHEASTERN PHILIPPINES\n")
    r1.bold = True
    r1.font.size = Pt(12)
    r2 = p_hdr.add_run("College of Engineering — Outcomes-Based Education Quality Assurance\n")
    r2.font.size = Pt(9.5)
    r2.font.color.rgb = slate
    r3 = p_hdr.add_run("SEMESTRAL PROGRAM CONSOLIDATED REPORT")
    r3.bold = True
    r3.font.size = Pt(13)
    r3.font.color.rgb = navy

    meta_tbl = doc.add_table(rows=2, cols=2)
    meta_tbl.style = "Table Grid"
    meta_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    data_as_of = report.get("data_as_of_pst") or report.get("generated_at_pst") or ""
    meta_cells = [
        (f"Program: {report.get('program_label', report.get('program_code', ''))}", f"Data As Of: {data_as_of}"),
        (f"Term: {report.get('semester', '')} | A.Y. {report.get('academic_year', '')}", f"Prepared By: {report.get('generated_by', '')} ({report.get('scope', '')})"),
    ]
    for r_idx, (left, right) in enumerate(meta_cells):
        meta_tbl.cell(r_idx, 0).text = left
        meta_tbl.cell(r_idx, 1).text = right

    def _add_kv_section(title: str, items: List[Tuple[str, str]]):
        h = doc.add_heading(title, level=2)
        for run in h.runs:
            run.font.color.rgb = navy
            run.font.size = Pt(11)
        tbl = doc.add_table(rows=len(items), cols=2)
        tbl.style = "Table Grid"
        for idx, (k, v) in enumerate(items):
            c0 = tbl.cell(idx, 0)
            c1 = tbl.cell(idx, 1)
            c0.text = str(k)
            c1.text = str(v)
            if c0.paragraphs and c0.paragraphs[0].runs:
                c0.paragraphs[0].runs[0].bold = True

    s1 = report.get("curriculum_syllabus_compliance") or {}
    s2 = report.get("student_acknowledgment") or {}
    s3 = report.get("class_record_outcomes") or {}
    s4 = report.get("attendance_summary") or {}
    s5 = report.get("clo_assessment_rollups") or {}
    s6 = report.get("cdio_iga_rollups") or {}
    s7 = report.get("evidence_and_cqi") or {}

    mid02 = s1.get("mid02_summary") or {}
    _add_kv_section("1. Curriculum & Syllabus Compliance", [
        ("Offered Courses", str(s1.get("offered_courses", 0))),
        ("Approved Syllabi", f"{s1.get('approved_count', 0)} ({s1.get('approved_pct', 0.0):.1f}%)"),
        ("Avg Review Turnaround (Days)", str(s1.get("avg_review_turnaround_days")) if s1.get("avg_review_turnaround_days") is not None else "N/A"),
        ("MID-02 Completed / Pending", f"{mid02.get('completed_count', 0)} / {mid02.get('pending_count', 0)}"),
        ("Status Counts", ", ".join(f"{k}: {v}" for k, v in (s1.get("status_counts") or {}).items()) or "None"),
    ])

    _add_kv_section("2. Student Acknowledgment (FM-USeP-MID-07)", [
        ("Total Courses", str(s2.get("total_courses", 0))),
        ("Met >=80% Threshold", str(s2.get("met_80_count", 0))),
        ("Average Acknowledgment Rate", f"{s2.get('avg_pct', 0.0):.1f}%"),
        ("Status", str(s2.get("status", STATUS_PENDING_SUBMISSION))),
    ])

    _add_kv_section("3. Class Record Grade Outcomes", [
        ("Total Enrolled", str(s3.get("total_enrolled", 0))),
        ("Passed / Failed / INC / DRP", f"{s3.get('passed', 0)} / {s3.get('failed', 0)} / {s3.get('inc', 0)} / {s3.get('drp', 0)}"),
        ("Average AFG (Rounded)", f"{s3['avg_afg_rounded']:.2f}" if s3.get("avg_afg_rounded") is not None else "N/A"),
        ("Status", str(s3.get("status", STATUS_PENDING_SUBMISSION))),
    ])
    tb = s3.get("transmuted_breakdown") or {}
    t_tbl = doc.add_table(rows=2, cols=len(TRANSMUTED_BRACKETS))
    t_tbl.style = "Table Grid"
    for i, b in enumerate(TRANSMUTED_BRACKETS):
        t_tbl.cell(0, i).text = b
        t_tbl.cell(1, i).text = str(tb.get(b, 0))

    _add_kv_section("4. Attendance Summary", [
        ("Status", str(s4.get("status", STATUS_NOT_YET_RECORDED))),
        ("Recorded Courses / Total Sessions", f"{s4.get('recorded_courses', 0)} / {s4.get('total_sessions', 0)}"),
        ("Present / Tardy / Absent", f"{s4.get('present', 0)} / {s4.get('tardy', 0)} / {s4.get('absent', 0)}"),
        ("No Class / Make-Up Class", f"{s4.get('no_class', 0)} / {s4.get('make_up_class', 0)}"),
        ("Average Attendance %", f"{s4['avg_attendance_pct']:.1f}%" if s4.get("avg_attendance_pct") is not None else "N/A"),
    ])

    _add_kv_section("5. CLO Assessment Rollups", [
        ("Total CLOs", str(s5.get("total_clos", 0))),
        ("Met / Missed / Unscored", f"{s5.get('met_clos', 0)} / {s5.get('missed_clos', 0)} / {s5.get('unscored_clos', 0)}"),
        ("Average Attainment %", f"{s5['avg_attainment_pct']:.1f}%" if s5.get("avg_attainment_pct") is not None else "N/A"),
        ("Status", str(s5.get("status", STATUS_PENDING_SUBMISSION))),
    ])

    cdio_s = s6.get("cdio") or {}
    iga_s = s6.get("iga") or {}
    _add_kv_section("6. CDIO & IGA Rollups", [
        ("CDIO Mapped / Met / Avg", f"{cdio_s.get('mapped_count', 0)} / {cdio_s.get('met_count', 0)} / {cdio_s.get('avg_attainment_pct') if cdio_s.get('avg_attainment_pct') is not None else 'N/A'}"),
        ("IGA Mapped / Met / Avg", f"{iga_s.get('mapped_count', 0)} / {iga_s.get('met_count', 0)} / {iga_s.get('avg_attainment_pct') if iga_s.get('avg_attainment_pct') is not None else 'N/A'}"),
        ("Status", str(s6.get("status", STATUS_PENDING_SUBMISSION))),
    ])

    _add_kv_section("7. Evidence Uploads & CQI Plans", [
        ("Upload Slots Completed / Total", f"{s7.get('upload_slots_completed', 0)} / {s7.get('upload_slots_total', 0)} ({s7.get('upload_completion_pct', 0.0):.1f}%)"),
        ("Total Uploaded Files", str(s7.get("total_uploaded_files", 0))),
        ("CQI Submitted / Pending", f"{s7.get('cqi_plans_submitted', 0)} / {s7.get('cqi_plans_pending', 0)}"),
        ("CQI Revisit Statuses", ", ".join(f"{k}: {v}" for k, v in (s7.get("cqi_revisit_statuses") or {}).items()) or "None"),
    ])

    s8 = report.get("student_standing_rollup") or {}
    _add_kv_section("8. Student Academic Standing & Delinquency Rollup", [
        ("Total Students", str(s8.get("total_students", 0))),
        ("Regular", str(s8.get("regular", 0))),
        ("Irregular", str(s8.get("irregular", 0))),
        ("Good Standing", str(s8.get("good_standing", 0))),
        ("Warning", str(s8.get("warning", 0))),
        ("Probation", str(s8.get("probation", 0))),
        ("Dismissal / Under Advisement", str(s8.get("dismissal", 0))),
        ("Residency Alerts", str(s8.get("residency_alert", 0))),
        ("Status", str(s8.get("status", "Unavailable"))),
        ("Note", "Includes live Class Record grades and Manual/External Transcript (TOR) entries."),
    ])

    h_courses = doc.add_heading("Per-Course Consolidated Matrix", level=2)
    for run in h_courses.runs:
        run.font.color.rgb = navy
    rows = report.get("course_rows") or []
    headers = ["Course / Sec", "Instructor", "Syllabus", "MID-02", "MID-07", "Class Record", "Attendance", "CLO", "Uploads", "CQI"]
    c_tbl = doc.add_table(rows=max(1, len(rows)) + 1, cols=len(headers))
    c_tbl.style = "Table Grid"
    for i, hdr in enumerate(headers):
        cell = c_tbl.cell(0, i)
        cell.text = hdr
        if cell.paragraphs and cell.paragraphs[0].runs:
            cell.paragraphs[0].runs[0].bold = True
            cell.paragraphs[0].runs[0].font.size = Pt(8)
    if not rows:
        c_tbl.cell(1, 0).text = "No offered courses matched the selected criteria."
    else:
        for r_i, r in enumerate(rows, start=1):
            vals = [
                f"{r.get('course_code', '')} ({r.get('section', '')})",
                str(r.get("instructor") or ""),
                str(r.get("syllabus_status_label") or ""),
                str(r.get("mid02_status") or ""),
                str(r.get("mid07_status") or ""),
                str(r.get("class_record_status") or ""),
                str(r.get("attendance_status") or ""),
                str(r.get("clo_status") or ""),
                str(r.get("uploads_status") or ""),
                str(r.get("cqi_status") or ""),
            ]
            for c_i, val in enumerate(vals):
                cell = c_tbl.cell(r_i, c_i)
                cell.text = val
                if cell.paragraphs and cell.paragraphs[0].runs:
                    cell.paragraphs[0].runs[0].font.size = Pt(7.5)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# White-Paper Exporter 3: XLSX (openpyxl, 5 sheets)
# ---------------------------------------------------------------------------

def export_semestral_report_xlsx(report: Dict[str, Any]) -> bytes:
    """Renders a clean multi-sheet white-paper Excel (.xlsx) workbook."""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    header_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
    sub_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=10)
    bold_font = Font(bold=True, size=10)

    def _style_header_row(ws, row_idx: int, num_cols: int):
        for c in range(1, num_cols + 1):
            cell = ws.cell(row=row_idx, column=c)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    def _auto_fit(ws, max_width: int = 44):
        for col in ws.columns:
            length = 0
            col_letter = get_column_letter(col[0].column)
            for cell in col:
                if cell.value is not None:
                    length = max(length, len(str(cell.value)))
            ws.column_dimensions[col_letter].width = min(max(length + 3, 12), max_width)

    s1 = report.get("curriculum_syllabus_compliance") or {}
    s2 = report.get("student_acknowledgment") or {}
    s3 = report.get("class_record_outcomes") or {}
    s4 = report.get("attendance_summary") or {}
    s5 = report.get("clo_assessment_rollups") or {}
    s6 = report.get("cdio_iga_rollups") or {}
    s7 = report.get("evidence_and_cqi") or {}
    s8 = report.get("student_standing_rollup") or {}
    data_as_of = report.get("data_as_of_pst") or report.get("generated_at_pst") or ""

    # Sheet 1: Summary
    ws1 = wb.active
    ws1.title = "Summary"
    ws1.append(["UNIVERSITY OF SOUTHEASTERN PHILIPPINES — COLLEGE OF ENGINEERING"])
    ws1.cell(1, 1).font = Font(bold=True, size=13, color="1E3A8A")
    ws1.append(["SEMESTRAL PROGRAM CONSOLIDATED REPORT"])
    ws1.cell(2, 1).font = Font(bold=True, size=11)
    ws1.append([])
    ws1.append(["Metric", "Value"])
    _style_header_row(ws1, 4, 2)
    summary_rows = [
        ("Program", f"{report.get('program_label', '')} ({report.get('program_code', '')})"),
        ("Academic Year", report.get("academic_year", "")),
        ("Semester", report.get("semester", "")),
        ("RBAC Scope", report.get("scope_label", report.get("scope", ""))),
        ("Generated By", report.get("generated_by", "")),
        ("Data As Of (PST)", data_as_of),
        ("Generated At (PST)", report.get("generated_at_pst", data_as_of)),
        ("Offered Courses", s1.get("offered_courses", 0)),
        ("Approved Syllabi", f"{s1.get('approved_count', 0)} ({s1.get('approved_pct', 0.0):.1f}%)"),
        ("Avg Review Turnaround (Days)", s1.get("avg_review_turnaround_days") if s1.get("avg_review_turnaround_days") is not None else "N/A"),
        ("MID-07 Met >=80%", f"{s2.get('met_80_count', 0)} / {s2.get('total_courses', 0)} (Avg {s2.get('avg_pct', 0.0):.1f}%)"),
        ("Total Enrolled Students", s3.get("total_enrolled", 0)),
        ("Passed / Failed / INC / DRP", f"{s3.get('passed', 0)} / {s3.get('failed', 0)} / {s3.get('inc', 0)} / {s3.get('drp', 0)}"),
        ("Avg AFG (Rounded)", s3.get("avg_afg_rounded") if s3.get("avg_afg_rounded") is not None else "N/A"),
        ("Attendance Status", s4.get("status", STATUS_NOT_YET_RECORDED)),
        ("CLO Attainment Avg %", s5.get("avg_attainment_pct") if s5.get("avg_attainment_pct") is not None else "N/A"),
        ("CDIO Avg Attainment %", (s6.get("cdio") or {}).get("avg_attainment_pct") if (s6.get("cdio") or {}).get("avg_attainment_pct") is not None else "N/A"),
        ("IGA Avg Attainment %", (s6.get("iga") or {}).get("avg_attainment_pct") if (s6.get("iga") or {}).get("avg_attainment_pct") is not None else "N/A"),
        ("Upload Slots Completed / Total", f"{s7.get('upload_slots_completed', 0)} / {s7.get('upload_slots_total', 0)} ({s7.get('upload_completion_pct', 0.0):.1f}%)"),
        ("CQI Plans Submitted / Pending", f"{s7.get('cqi_plans_submitted', 0)} / {s7.get('cqi_plans_pending', 0)}"),
        ("Section 8: Total Students", s8.get("total_students", 0)),
        ("Section 8: Regular / Irregular", f"{s8.get('regular', 0)} / {s8.get('irregular', 0)}"),
        ("Section 8: Good Standing", s8.get("good_standing", 0)),
        ("Section 8: Warning / Probation", f"{s8.get('warning', 0)} / {s8.get('probation', 0)}"),
        ("Section 8: Dismissal / Under Advisement", s8.get("dismissal", 0)),
        ("Section 8: Residency Alerts", s8.get("residency_alert", 0)),
        ("Section 8: Status", s8.get("status", "Unavailable")),
        ("Section 8: Includes Manual/External TOR", "Yes" if s8.get("includes_manual_grades", True) else "No"),
    ]
    for k, v in summary_rows:
        ws1.append([k, v])
        ws1.cell(ws1.max_row, 1).font = bold_font
        ws1.cell(ws1.max_row, 1).fill = sub_fill
    _auto_fit(ws1)

    # Sheet 2: Courses & Compliance
    ws2 = wb.create_sheet("Courses & Compliance")
    c_headers = [
        "Course Code", "Course Title", "Section", "Programs", "Instructor",
        "Syllabus Status", "Turnaround (Days)", "MID-02 Status", "MID-07 Rate",
        "Class Record", "Attendance", "CLO Status", "Uploads", "CQI Status",
    ]
    ws2.append(c_headers)
    _style_header_row(ws2, 1, len(c_headers))
    for r in (report.get("course_rows") or []):
        ws2.append([
            r.get("course_code", ""),
            r.get("course_title", ""),
            r.get("section", ""),
            ", ".join(r.get("programs") or []),
            r.get("instructor", ""),
            r.get("syllabus_status_label", ""),
            r.get("turnaround_days") if r.get("turnaround_days") is not None else "N/A",
            r.get("mid02_status", ""),
            r.get("mid07_status", ""),
            r.get("class_record_status", ""),
            r.get("attendance_status", ""),
            r.get("clo_status", ""),
            r.get("uploads_status", ""),
            r.get("cqi_status", ""),
        ])
    _auto_fit(ws2)

    # Sheet 3: Grade Outcomes
    ws3 = wb.create_sheet("Grade Outcomes")
    g_headers = ["Transmuted Bracket", "Count"]
    ws3.append(g_headers)
    _style_header_row(ws3, 1, 2)
    tb = s3.get("transmuted_breakdown") or {}
    for b in TRANSMUTED_BRACKETS:
        ws3.append([b, int(tb.get(b, 0))])
    ws3.append([])
    ws3.append(["Course Code", "Section", "Enrolled", "Passed", "Failed", "INC", "DRP", "Avg AFG", "Status"])
    _style_header_row(ws3, ws3.max_row, 9)
    for r in (report.get("course_rows") or []):
        ws3.append([
            r.get("course_code", ""),
            r.get("section", ""),
            r.get("enrolled", 0),
            r.get("passed", 0),
            r.get("failed", 0),
            r.get("inc", 0),
            r.get("drp", 0),
            r.get("avg_afg_rounded") if r.get("avg_afg_rounded") is not None else "N/A",
            r.get("class_record_status", ""),
        ])
    _auto_fit(ws3)

    # Sheet 4: CLO-CDIO-IGA
    ws4 = wb.create_sheet("CLO-CDIO-IGA")
    ws4.append(["Framework", "Code", "Title / Description", "Course Count", "Met Count", "Avg Attainment %", "Status"])
    _style_header_row(ws4, 1, 7)
    for item in ((s6.get("cdio") or {}).get("standards") or []):
        ws4.append([
            "CDIO 3.0", item.get("code", ""), item.get("title", ""),
            item.get("courses_count", 0), item.get("met_count", 0),
            item.get("avg_attainment_pct") if item.get("avg_attainment_pct") is not None else "N/A",
            item.get("status", ""),
        ])
    for item in ((s6.get("iga") or {}).get("domains") or []):
        ws4.append([
            "USeP IGA", item.get("code", ""), item.get("title", ""),
            item.get("courses_count", 0), item.get("met_count", 0),
            item.get("avg_attainment_pct") if item.get("avg_attainment_pct") is not None else "N/A",
            item.get("status", ""),
        ])
    ws4.append([])
    ws4.append(["Recurring Weak CLOs", "Course", "Section", "CLO", "Pass %", "Target %", "Gap %"])
    _style_header_row(ws4, ws4.max_row, 7)
    for w in (s5.get("recurring_weak_clos") or []):
        ws4.append([
            w.get("weakest_sa_label") or w.get("description", ""),
            w.get("course_code", ""),
            w.get("section", ""),
            w.get("co_id", ""),
            w.get("pass_pct", 0.0),
            w.get("target_class_pass_pct", 75.0),
            w.get("gap_pct", 0.0),
        ])
    _auto_fit(ws4)

    # Sheet 5: Attendance & CQI
    ws5 = wb.create_sheet("Attendance & CQI")
    ws5.append(["Metric", "Value"])
    _style_header_row(ws5, 1, 2)
    att_cqi_rows = [
        ("Attendance Status", s4.get("status", STATUS_NOT_YET_RECORDED)),
        ("Recorded Courses", s4.get("recorded_courses", 0)),
        ("Total Sessions", s4.get("total_sessions", 0)),
        ("Present", s4.get("present", 0)),
        ("Tardy", s4.get("tardy", 0)),
        ("Absent", s4.get("absent", 0)),
        ("No Class Days", s4.get("no_class", 0)),
        ("Make-Up Classes", s4.get("make_up_class", 0)),
        ("Average Attendance %", s4.get("avg_attendance_pct") if s4.get("avg_attendance_pct") is not None else "N/A"),
        ("Upload Slots Total", s7.get("upload_slots_total", 0)),
        ("Upload Slots Completed", s7.get("upload_slots_completed", 0)),
        ("Upload Completion %", s7.get("upload_completion_pct", 0.0)),
        ("Total Uploaded Files", s7.get("total_uploaded_files", 0)),
        ("CQI Plans Submitted", s7.get("cqi_plans_submitted", 0)),
        ("CQI Plans Pending", s7.get("cqi_plans_pending", 0)),
    ]
    for k, v in att_cqi_rows:
        ws5.append([k, v])
        ws5.cell(ws5.max_row, 1).font = bold_font
        ws5.cell(ws5.max_row, 1).fill = sub_fill
    for rk, rv in (s7.get("cqi_revisit_statuses") or {}).items():
        ws5.append([f"CQI Revisit: {rk}", rv])
    ws5.append([])
    ws5.append(["Section 8: Student Academic Standing & Delinquency Rollup", "Value"])
    _style_header_row(ws5, ws5.max_row, 2)
    standing_rows = [
        ("Total Students", s8.get("total_students", 0)),
        ("Regular", s8.get("regular", 0)),
        ("Irregular", s8.get("irregular", 0)),
        ("Good Standing", s8.get("good_standing", 0)),
        ("Warning", s8.get("warning", 0)),
        ("Probation", s8.get("probation", 0)),
        ("Dismissal / Under Advisement", s8.get("dismissal", 0)),
        ("Residency Alerts", s8.get("residency_alert", 0)),
        ("Status", s8.get("status", "Unavailable")),
        ("Includes Manual/External TOR Entries", "Yes" if s8.get("includes_manual_grades", True) else "No"),
    ]
    for k, v in standing_rows:
        ws5.append([k, v])
        ws5.cell(ws5.max_row, 1).font = bold_font
        ws5.cell(ws5.max_row, 1).fill = sub_fill
    _auto_fit(ws5)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
