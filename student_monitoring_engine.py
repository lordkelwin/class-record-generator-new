"""
Student Academic Standing, Unofficial Transcript (TOR) & Delinquency Monitoring Engine.

Strictly READ-ONLY against courses, students, and grades (never mutates course/student/grade
records during reads). Only `update_delinquency_policy` writes to `academic_policies`,
manual grade CRUD writes to `student_manual_grades`, transcript exclusion writes to
`student_transcript_overrides`, and notice issuance writes to `delinquency_notices`.

Enforces strict role & program RBAC scoping:
  - student / unauthenticated / untagged faculty / qa_head-only -> PermissionError
  - enrollment_adviser -> scope="enrollment_adviser" (assigned program_codes ONLY; no summary export/policy edit)
  - program_head       -> scope="program_head" (assigned program_codes ONLY)
  - college oversight  -> scope="college" (associate_dean, dean, admin, staff)
"""

from __future__ import annotations

import copy
import json
import logging
import math
import os
import re
import uuid
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Set, Tuple

import cdio_iga_engine
import courses_store
import curriculum_flowchart
import db_persistence
import models
import plan_of_study_engine
import semestral_program_report
import student_store
import time_utils

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants & Delinquency Policy Defaults
# ---------------------------------------------------------------------------

POLICY_KEY = "delinquency_policy"

DEFAULT_DELINQUENCY_POLICY: Dict[str, Any] = {
    "policy_name": "USeP CoE Default Academic Standing & Delinquency Policy",
    "policy_reference": "USeP Office of the University Registrar — Notice of Scholastic Delinquency Policy (Editable defaults)",
    "warning_min_failed_pct": 25.0,
    "warning_min_failed_units": 3.0,
    "probation_min_failed_pct": 50.0,
    "probation_consecutive_warnings": 2,
    "dismissal_min_failed_pct": 75.0,
    "dismissal_failed_subjects_per_term": 3,
    "dismissal_consecutive_failed_subj_terms": 2,
    "dismissal_max_subject_repeats": 3,
    "dismissal_consecutive_probations": 2,
    "max_residency_years": 6.0,
    "residency_alert_years": 5.0,
    "max_cumulative_loa_years": 1.0,
    "updated_at": None,
    "updated_by": "system_default",
}

POLICY_EDIT_ROLES: Set[str] = {"program_head", "associate_dean", "dean", "admin"}
COLLEGE_OVERSIGHT_ROLES: Set[str] = {"associate_dean", "dean", "admin", "staff"}
MANUAL_GRADE_MANAGE_ROLES: Set[str] = {"enrollment_adviser", "program_head", "associate_dean", "dean", "admin"}

ALLOWED_MANUAL_GRADES: Tuple[str, ...] = (
    "1.00", "1.25", "1.50", "1.75", "2.00", "2.25", "2.50", "2.75", "3.00", "5.00", "INC", "DRP"
)
_PASSING_MANUAL_GRADES: Set[str] = {
    "1.00", "1.25", "1.50", "1.75", "2.00", "2.25", "2.50", "2.75", "3.00"
}
ALLOWED_VERIFICATION_STATUSES: Tuple[str, ...] = ("Faculty Encoded", "Verified")
ALLOWED_SOURCE_MODES: Tuple[str, ...] = ("curriculum", "custom")

ALLOWED_LOA_DURATIONS: Tuple[str, ...] = ("1_semester", "1_school_year")
ALLOWED_LOA_STATUSES: Tuple[str, ...] = ("Approved LOA", "Pending LOA")
ALLOWED_LOA_CATEGORIES: Tuple[str, ...] = ("Personal", "Financial", "Family", "Medical/Health", "Other", "")
ALLOWED_LOA_ATTACHMENT_EXTS: Set[str] = {".pdf", ".png", ".jpg", ".jpeg"}
MAX_LOA_ATTACHMENT_BYTES: int = 5 * 1024 * 1024


class DuplicateGradeError(ValueError):
    """Raised when a manual/external grade conflicts with an existing grade in the same term (HTTP 409)."""


class OverlappingLOAError(ValueError):
    """Raised when a new or updated LOA overlaps an existing active LOA term (HTTP 409)."""


class LOAGradeConflictError(ValueError):
    """Raised when an LOA covers term(s) containing active grades without confirm_conflict=True (HTTP 409)."""

    def __init__(self, message: str, conflicts: Optional[List[Dict[str, Any]]] = None) -> None:
        super().__init__(message)
        self.conflicts: List[Dict[str, Any]] = list(conflicts or [])


def _normalize_manual_grade(raw: Any) -> str:
    """
    Normalizes a manual/external grade string or number into one of `ALLOWED_MANUAL_GRADES`.
    Examples: `"1.5"` -> `"1.50"`, `"3"` -> `"3.00"`, `"inc"` -> `"INC"`, `"drp"` -> `"DRP"`.
    Rejects invalid values with `ValueError`.
    """
    if isinstance(raw, bool) or raw is None:
        raise ValueError(f"Grade is required. Allowed values: {', '.join(ALLOWED_MANUAL_GRADES)}.")
    s = str(raw).strip().upper()
    if not s:
        raise ValueError(f"Grade is required. Allowed values: {', '.join(ALLOWED_MANUAL_GRADES)}.")
    if s in ("INC", "DRP"):
        return s
    try:
        num = float(s)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Invalid grade '{raw}'. Allowed values: {', '.join(ALLOWED_MANUAL_GRADES)}."
        ) from exc
    if math.isnan(num) or math.isinf(num):
        raise ValueError(
            f"Invalid grade '{raw}'. Allowed values: {', '.join(ALLOWED_MANUAL_GRADES)}."
        )
    formatted = f"{num:.2f}"
    if formatted not in ALLOWED_MANUAL_GRADES:
        raise ValueError(
            f"Invalid grade '{raw}'. Allowed values: {', '.join(ALLOWED_MANUAL_GRADES)}."
        )
    return formatted


def _derive_manual_outcome(transmuted_grade: str) -> Tuple[str, str]:
    """Maps a normalized manual grade to `(outcome_category, remarks)`."""
    norm = _normalize_manual_grade(transmuted_grade)
    if norm in _PASSING_MANUAL_GRADES:
        return ("passed", "Passed")
    if norm == "5.00":
        return ("failed", "Failed")
    if norm == "INC":
        return ("incomplete", "INC")
    return ("dropped", "DRP")


def _pst_now_with_seconds() -> str:
    return time_utils.format_pst(time_utils.now_manila(), "%b %d, %Y %I:%M:%S %p PST")

SEMESTER_ORDER_MAP: Dict[str, int] = {
    "1st Semester": 0,
    "2nd Semester": 1,
    "Midyear Term": 2,
    "3rd Trimester": 2,
}

DELINQUENCY_TIERS: List[str] = [
    "Good Standing",
    "Warning",
    "Probation",
    "Dismissed from the Academic Unit",
]

DELINQUENCY_SEVERITY: Dict[str, int] = {
    "Good Standing": 0,
    "Warning": 1,
    "Probation": 2,
    "Dismissed from the Academic Unit": 3,
    "Dismissal / Under Advisement": 3,
}

_DISMISSED_TIER_ALIASES: Set[str] = {
    "dismissal",
    "dismissed",
    "dismissal / under advisement",
    "dismissed from the academic unit",
}

STANDING_OPTIONS: List[str] = ["Regular", "Irregular", "New / No Grades Yet"]

CANONICAL_COE_PROGRAMS: List[str] = [
    "BSABE", "BSCE", "BSECE", "BSEE", "BSGE", "BSGeol", "BSME", "BSMine", "BSSE"
]

_COE_PROGRAM_ALIAS_MAP: Dict[str, str] = {
    "ABE": "BSABE", "BSABE": "BSABE",
    "CE": "BSCE", "BSCE": "BSCE",
    "ECE": "BSECE", "BSECE": "BSECE",
    "EE": "BSEE", "BSEE": "BSEE",
    "GE": "BSGE", "BSGE": "BSGE",
    "GEO": "BSGeol", "BSGEO": "BSGeol", "GEOL": "BSGeol", "BSGEOL": "BSGeol",
    "ME": "BSME", "BSME": "BSME",
    "MINE": "BSMine", "BSMINE": "BSMine", "BSEM": "BSMine",
    "SE": "BSSE", "BSSE": "BSSE",
}


def _program_compare_key(code: Any) -> str:
    s = re.sub(r"[^A-Za-z]", "", str(code or "").strip()).upper()
    return _COE_PROGRAM_ALIAS_MAP.get(s, s).upper()


def _programs_match_any(prog_code: str, allowed_programs: List[str]) -> bool:
    target = _program_compare_key(prog_code)
    allowed_keys = {_program_compare_key(p) for p in (allowed_programs or []) if str(p).strip()}
    return bool(target and target in allowed_keys)


def _available_programs_list(courses_list: List[Dict[str, Any]]) -> List[str]:
    seen_keys: Set[str] = set()
    out: List[str] = []
    for p in CANONICAL_COE_PROGRAMS:
        k = _program_compare_key(p)
        if k and k not in seen_keys:
            seen_keys.add(k)
            out.append(p)
    for p in _all_course_program_codes(courses_list):
        k = _program_compare_key(p)
        if k and k not in seen_keys:
            seen_keys.add(k)
            out.append(p)
    return sorted(out)


def _is_manual_monitoring_profile(profile: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(profile, dict):
        return False
    src = str(profile.get("source") or "").strip().lower()
    if src == "manual_monitoring":
        return True
    return bool(str(profile.get("created_at_pst") or "").strip() and profile.get("created_by"))

FINALIZED_STATUS_VALUES: Set[str] = {"approved", "locked", "finalized"}

_STUDENT_ID_COHORT_RE = re.compile(r"^(\d{4})-(\d+)$")
_VALID_BATCH_ORDERS: Tuple[str, ...] = ("newest", "oldest")
_VALID_SORT_BY: Tuple[str, ...] = ("id_asc", "name_asc", "cgwa_asc", "delinquency_desc")


# ---------------------------------------------------------------------------
# Student ID Cohort Parsing & Directory Remarks Helpers (Read-Only)
# ---------------------------------------------------------------------------

def parse_student_id_cohort(student_id: str) -> Dict[str, Any]:
    """
    Parses a student ID into its admission batch/cohort metadata without mutating
    the stored student ID string.

    Matches `^(\\d{4})-(\\d+)$` after `.strip()`. Unmatched, legacy, malformed,
    or blank IDs are grouped under `"OTHER"`.
    """
    raw = str(student_id or "").strip()
    m = _STUDENT_ID_COHORT_RE.match(raw)
    if m:
        yr = int(m.group(1))
        suffix = int(m.group(2))
        return {
            "cohort_year": yr,
            "cohort_key": f"{yr}-xxxxx",
            "cohort_label": f"{yr}-xxxxx (Batch {yr})",
            "id_suffix_num": suffix,
            "is_unclassified": False,
        }
    return {
        "cohort_year": None,
        "cohort_key": "OTHER",
        "cohort_label": "Other / Unclassified IDs",
        "id_suffix_num": None,
        "is_unclassified": True,
    }


def _cohort_group_sort_key(
    cohort_year: Optional[int],
    is_unclassified: bool,
    cohort_key: str,
    batch_order: str = "newest",
) -> Tuple[int, int, str]:
    """Sorts cohorts by year (`newest` desc or `oldest` asc) with `OTHER` ALWAYS last."""
    if is_unclassified or cohort_year is None:
        return (1, 0, str(cohort_key or "OTHER"))
    yr_val = -int(cohort_year) if batch_order == "newest" else int(cohort_year)
    return (0, yr_val, str(cohort_key or ""))


def _student_sort_key(rec: Dict[str, Any], sort_by: str = "id_asc") -> Tuple[Any, ...]:
    """Computes intra-cohort sort key preserving natural integer suffix order."""
    suffix = rec.get("id_suffix_num")
    suffix_tuple = (0 if suffix is not None else 1, suffix if suffix is not None else 0, str(rec.get("student_id") or "").lower())
    if sort_by == "name_asc":
        return (str(rec.get("student_name") or "").lower(),) + suffix_tuple
    if sort_by == "cgwa_asc":
        cgwa = rec.get("cgwa")
        try:
            cgwa_num = float(cgwa) if cgwa is not None else 99.0
            has_cgwa = 0 if cgwa is not None else 1
        except (TypeError, ValueError):
            cgwa_num = 99.0
            has_cgwa = 1
        return (has_cgwa, cgwa_num) + suffix_tuple
    if sort_by == "delinquency_desc":
        return (
            -DELINQUENCY_SEVERITY.get(str(rec.get("delinquency_tier") or ""), 0),
            0 if rec.get("standing") == "Irregular" else 1,
            str(rec.get("student_name") or "").lower(),
        ) + suffix_tuple
    return suffix_tuple


def _build_student_remarks(
    standing_reasons: List[str],
    delinquency_tier: str,
    delinquency_basis: str,
    residency_alert: bool,
    residency_label: str = "",
    is_on_approved_loa: bool = False,
    loa_excluded_years: float = 0.0,
    exceeds_loa_allowance: bool = False,
    standing: str = "Regular",
) -> Tuple[List[str], str]:
    """
    Combines concise standing reasons, non-Good-Standing delinquency basis, LOA notes,
    and residency alert notes into `(remarks_items, remarks_summary)`.
    Clean Regular + Good Standing students without residency alerts or LOAs get `[]` and
    `"Regular • Good Standing"`.
    """
    items: List[str] = []
    seen: Set[str] = set()
    for reason in (standing_reasons or []):
        txt = str(reason or "").strip()
        if txt and txt not in seen:
            seen.add(txt)
            items.append(txt)
    if delinquency_tier and delinquency_tier != "Good Standing":
        basis_txt = str(delinquency_basis or "").strip()
        if basis_txt and basis_txt not in seen:
            seen.add(basis_txt)
            items.append(basis_txt)
    if is_on_approved_loa:
        loa_txt = "On Approved LOA"
        if loa_txt not in seen:
            seen.add(loa_txt)
            items.append(loa_txt)
    if loa_excluded_years and float(loa_excluded_years) > 0.0:
        yr_v = float(loa_excluded_years)
        yr_u = "yr" if yr_v <= 1.0 + 1e-6 else "yrs"
        excl_txt = f"LOA excluded: {yr_v:.1f} {yr_u}"
        if excl_txt not in seen:
            seen.add(excl_txt)
            items.append(excl_txt)
    if exceeds_loa_allowance:
        warn_txt = "LOA exceeds policy allowance"
        if warn_txt not in seen:
            seen.add(warn_txt)
            items.append(warn_txt)
    if residency_alert:
        res_txt = f"Residency alert: {residency_label}" if residency_label else "Residency alert"
        if res_txt not in seen:
            seen.add(res_txt)
            items.append(res_txt)
    if items:
        summary = "; ".join(items)
    elif standing == "New / No Grades Yet":
        summary = "New / No Grades Yet \u2022 Good Standing"
    else:
        summary = "Regular \u2022 Good Standing"
    return items, summary


# ---------------------------------------------------------------------------
# Internal Policy & Role Helpers
# ---------------------------------------------------------------------------

def _user_merged_roles(user: Optional[Dict[str, Any]]) -> Set[str]:
    if not isinstance(user, dict):
        return set()
    base_role = str(user.get("role") or "").strip().lower()
    wf_roles = [
        str(r).strip().lower()
        for r in (user.get("workflow_roles") or [])
        if str(r).strip()
    ]
    merged = set(wf_roles)
    if base_role:
        merged.add(base_role)
    if user.get("is_staff") or user.get("is_pure_staff"):
        merged.add("staff")
    if user.get("is_enrollment_adviser"):
        merged.add("enrollment_adviser")
    return merged


def _is_pure_staff(user: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(user, dict):
        return False
    if user.get("is_pure_staff"):
        return True
    merged = _user_merged_roles(user)
    return ("staff" in merged) and not bool(merged.intersection(POLICY_EDIT_ROLES | {"enrollment_adviser"}))


def _coerce_float(val: Any, field_name: str) -> float:
    if isinstance(val, bool) or val is None or str(val).strip() == "":
        raise ValueError(f"Field '{field_name}' must be a valid number.")
    try:
        num = float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Field '{field_name}' must be a valid number.") from exc
    if math.isnan(num) or math.isinf(num):
        raise ValueError(f"Field '{field_name}' must be a finite number.")
    return num


def _coerce_int(val: Any, field_name: str) -> int:
    if isinstance(val, bool) or val is None or str(val).strip() == "":
        raise ValueError(f"Field '{field_name}' must be a valid integer.")
    try:
        f_val = float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Field '{field_name}' must be a valid integer.") from exc
    if math.isnan(f_val) or math.isinf(f_val) or f_val != int(f_val):
        raise ValueError(f"Field '{field_name}' must be a whole integer.")
    return int(f_val)


def _merge_policy_dict(override: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    merged = copy.deepcopy(DEFAULT_DELINQUENCY_POLICY)
    if isinstance(override, dict):
        for k in DEFAULT_DELINQUENCY_POLICY:
            if k in override and override[k] is not None:
                merged[k] = override[k]
        # Keep explicit updated_at=None if not set
        if "updated_at" in override:
            merged["updated_at"] = override.get("updated_at")
    return merged


# ---------------------------------------------------------------------------
# Task 2.1: Admin-Configurable Delinquency Policy API
# ---------------------------------------------------------------------------

def get_delinquency_policy() -> Dict[str, Any]:
    """Returns the effective delinquency policy (read-only merge of DB override onto defaults)."""
    override = None
    try:
        override = db_persistence.load_academic_policy_db(POLICY_KEY)
    except Exception as exc:
        logger.debug("Falling back to default delinquency policy: %s", exc)
    return _merge_policy_dict(override)


def can_edit_delinquency_policy(user: Optional[Dict[str, Any]]) -> bool:
    """
    Returns True only for authorized academic leadership roles:
      program_head, associate_dean, dean, admin.
    Returns False for untagged faculty, enrollment_adviser, qa_head-only, pure staff,
    students, or unauthenticated users.
    """
    if not isinstance(user, dict) or not user.get("username"):
        return False
    base_role = str(user.get("role") or "").strip().lower()
    if base_role == "student":
        return False
    if user.get("is_pure_staff"):
        return False
    merged = _user_merged_roles(user)
    return bool(merged.intersection(POLICY_EDIT_ROLES))


def update_delinquency_policy(
    user: Dict[str, Any],
    updates: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Validates authorization and numeric bounds, then persists updated delinquency policy
    thresholds via `db_persistence.save_academic_policy_db`.
    """
    if not can_edit_delinquency_policy(user):
        raise PermissionError(
            "Forbidden: Only Program Heads, Associate Dean, Dean, or Admin can edit delinquency policy thresholds."
        )
    if not isinstance(updates, dict):
        raise ValueError("Policy updates must be provided as a dictionary.")

    current = get_delinquency_policy()
    candidate = copy.deepcopy(current)

    for str_key in ("policy_name", "policy_reference"):
        if str_key in updates and updates[str_key] is not None:
            candidate[str_key] = str(updates[str_key]).strip()

    float_keys = (
        "warning_min_failed_pct",
        "warning_min_failed_units",
        "probation_min_failed_pct",
        "dismissal_min_failed_pct",
        "max_residency_years",
        "residency_alert_years",
        "max_cumulative_loa_years",
    )
    for fk in float_keys:
        if fk in updates and updates[fk] is not None:
            candidate[fk] = _coerce_float(updates[fk], fk)
        else:
            candidate[fk] = _coerce_float(candidate[fk], fk)

    int_keys = (
        "probation_consecutive_warnings",
        "dismissal_failed_subjects_per_term",
        "dismissal_consecutive_failed_subj_terms",
        "dismissal_max_subject_repeats",
        "dismissal_consecutive_probations",
    )
    for ik in int_keys:
        if ik in updates and updates[ik] is not None:
            candidate[ik] = _coerce_int(updates[ik], ik)
        else:
            candidate[ik] = _coerce_int(candidate[ik], ik)

    w_pct = candidate["warning_min_failed_pct"]
    p_pct = candidate["probation_min_failed_pct"]
    d_pct = candidate["dismissal_min_failed_pct"]
    if not (0.0 < w_pct <= p_pct <= d_pct <= 100.0):
        raise ValueError(
            "Failed percentage thresholds must satisfy: "
            "0 < warning_min_failed_pct <= probation_min_failed_pct <= dismissal_min_failed_pct <= 100."
        )

    if candidate["warning_min_failed_units"] < 0.0:
        raise ValueError("warning_min_failed_units must be >= 0.")

    if candidate["probation_consecutive_warnings"] < 1:
        raise ValueError("probation_consecutive_warnings must be >= 1.")

    if candidate["dismissal_failed_subjects_per_term"] < 1:
        raise ValueError("dismissal_failed_subjects_per_term must be >= 1.")

    if candidate["dismissal_consecutive_failed_subj_terms"] < 1:
        raise ValueError("dismissal_consecutive_failed_subj_terms must be >= 1.")

    if candidate["dismissal_max_subject_repeats"] < 2:
        raise ValueError("dismissal_max_subject_repeats must be >= 2.")

    if candidate["dismissal_consecutive_probations"] < 1:
        raise ValueError("dismissal_consecutive_probations must be >= 1.")

    r_alert = candidate["residency_alert_years"]
    r_max = candidate["max_residency_years"]
    if not (0.0 < r_alert <= r_max <= 12.0):
        raise ValueError(
            "Residency thresholds must satisfy: 0 < residency_alert_years <= max_residency_years <= 12."
        )

    loa_max = candidate["max_cumulative_loa_years"]
    if not (0.0 <= loa_max <= 4.0):
        raise ValueError(
            "max_cumulative_loa_years must satisfy: 0.0 <= max_cumulative_loa_years <= 4.0."
        )

    actor = str(user.get("username") or user.get("full_name") or "admin").strip()
    saved = db_persistence.save_academic_policy_db(POLICY_KEY, candidate, updated_by=actor)
    return _merge_policy_dict(saved)


# ---------------------------------------------------------------------------
# Task 2.2: RBAC Scoping
# ---------------------------------------------------------------------------

def can_manage_manual_grades(user: Optional[Dict[str, Any]]) -> bool:
    """
    Returns True ONLY for authorized transcript management roles:
      admin, dean, associate_dean, program_head, enrollment_adviser.
    Returns False for untagged faculty, students, qa_head-only, pure staff, or unauthenticated users.
    """
    if not isinstance(user, dict) or not str(user.get("username") or "").strip():
        return False
    base_role = str(user.get("role") or "").strip().lower()
    if base_role == "student" or user.get("is_pure_staff"):
        return False
    merged = _user_merged_roles(user)
    return bool(merged.intersection(MANUAL_GRADE_MANAGE_ROLES))


def _all_course_program_codes(courses_list: List[Dict[str, Any]]) -> List[str]:
    prog_set: Set[str] = set()
    for doc in courses_list:
        for pc in semestral_program_report._extract_course_programs(doc):
            if pc and pc != "ALL":
                prog_set.add(pc)
    return sorted(prog_set)


def resolve_monitoring_scope(
    user: Optional[Dict[str, Any]],
    all_courses: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Resolves strict RBAC visibility scope for student monitoring endpoints:
      - unauthenticated / student / untagged faculty / qa_head-only / unknown role -> PermissionError
      - college oversight (associate_dean, dean, admin, staff) -> scope="college"
      - program_head -> scope="program_head" (strictly assigned concrete program_codes)
      - enrollment_adviser -> scope="enrollment_adviser" (strictly assigned program_codes; "*" allows all)
    """
    if not isinstance(user, dict) or not str(user.get("username") or "").strip():
        raise PermissionError("Authentication required to access student academic monitoring.")

    merged_roles = _user_merged_roles(user)
    base_role = str(user.get("role") or "").strip().lower()
    allowed_any = COLLEGE_OVERSIGHT_ROLES | {"program_head", "enrollment_adviser"}
    if base_role == "student" or not merged_roles.intersection(allowed_any):
        raise PermissionError(
            "Forbidden: Only Enrollment Advisers, Program Heads, Associate Dean, Dean, Admin, "
            "or College Staff can access student academic monitoring transcripts."
        )

    courses_list = [d for d in (all_courses or []) if isinstance(d, dict)]

    # College-wide oversight
    if merged_roles.intersection(COLLEGE_OVERSIGHT_ROLES):
        pure_staff = _is_pure_staff(user)
        return {
            "scope": "college",
            "scope_label": "College-Wide Oversight (All CoE Programs)",
            "allowed_programs": _all_course_program_codes(courses_list),
            "accessible_courses": list(courses_list),
            "can_export_summary": True,
            "can_edit_policy": (not pure_staff) and can_edit_delinquency_policy(user),
            "can_manage_manual_grades": not pure_staff,
            "can_manage_students": True,
            "can_issue_delinquency_notice": True,
        }

    # Program Head
    if "program_head" in merged_roles:
        raw_progs = [
            p for p in (user.get("program_codes") or [])
            if str(p).strip() and str(p).strip() != "*"
        ]
        allowed_progs: List[str] = []
        for p in raw_progs:
            cp = cdio_iga_engine.normalize_program_bs(p)
            if cp and cp != "ALL" and cp not in allowed_progs:
                allowed_progs.append(cp)
        accessible = [
            doc for doc in courses_list
            if any(pc in allowed_progs for pc in semestral_program_report._extract_course_programs(doc))
        ]
        label_progs = ", ".join(allowed_progs) if allowed_progs else "No Assigned Program"
        return {
            "scope": "program_head",
            "scope_label": f"Program Head Scope ({label_progs})",
            "allowed_programs": allowed_progs,
            "accessible_courses": accessible,
            "can_export_summary": True,
            "can_edit_policy": True,
            "can_manage_manual_grades": True,
            "can_manage_students": True,
            "can_issue_delinquency_notice": True,
        }

    # Enrollment Adviser (faculty tagged as enrollment_adviser OR standalone role)
    raw_list = [str(p).strip() for p in (user.get("program_codes") or []) if str(p).strip()]
    has_wildcard = any(p == "*" for p in raw_list)
    if has_wildcard:
        allowed_progs = _all_course_program_codes(courses_list)
        accessible = list(courses_list)
        label_progs = "All Programs"
    else:
        allowed_progs = []
        for p in raw_list:
            cp = cdio_iga_engine.normalize_program_bs(p)
            if cp and cp != "ALL" and cp not in allowed_progs:
                allowed_progs.append(cp)
        accessible = [
            doc for doc in courses_list
            if any(pc in allowed_progs for pc in semestral_program_report._extract_course_programs(doc))
        ]
        label_progs = ", ".join(allowed_progs) if allowed_progs else "No Assigned Program"

    return {
        "scope": "enrollment_adviser",
        "scope_label": f"Enrollment Adviser Scope ({label_progs})",
        "allowed_programs": allowed_progs,
        "accessible_courses": accessible,
        "can_export_summary": False,
        "can_edit_policy": False,
        "can_manage_manual_grades": True,
        "can_manage_students": True,
        "can_issue_delinquency_notice": True,
    }


# ---------------------------------------------------------------------------
# Strictly Read-Only Data Loaders
# ---------------------------------------------------------------------------

def _load_all_courses_readonly(
    courses_override: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    Loads all course docs strictly READ-ONLY without triggering workflow transitions or DB writes.
    Uses `courses_override` when supplied (for isolated unit tests).
    """
    if courses_override is not None:
        return [d for d in courses_override if isinstance(d, dict)]

    # Prefer courses_store.list_all_courses if present (matches prompt contract)
    list_all_fn = getattr(courses_store, "list_all_courses", None)
    if callable(list_all_fn):
        try:
            loaded = list_all_fn()
            return [d for d in (loaded or []) if isinstance(d, dict)]
        except Exception as exc:
            logger.debug("courses_store.list_all_courses failed: %s", exc)

    docs_by_id: Dict[str, Dict[str, Any]] = {}
    try:
        for db_doc in (db_persistence.list_all_courses_from_db() or []):
            if isinstance(db_doc, dict):
                cid = str(db_doc.get("id") or db_doc.get("course_id") or "").strip()
                if cid:
                    docs_by_id[cid] = db_doc
    except Exception as exc:
        logger.debug("Read-only DB course scan failed: %s", exc)

    if not db_persistence._use_firebase():
        base_dir = getattr(courses_store, "COURSES_BASE_DIR", "")
        if base_dir and os.path.exists(base_dir):
            for root, _, files in os.walk(base_dir):
                for fn in files:
                    if not fn.endswith(".json"):
                        continue
                    fp = os.path.join(root, fn)
                    try:
                        with open(fp, "r", encoding="utf-8") as f:
                            doc = json.load(f)
                        if not isinstance(doc, dict):
                            continue
                        cid = str(doc.get("id") or doc.get("course_id") or fn[:-5]).strip()
                        if not cid:
                            continue
                        if cid not in docs_by_id:
                            docs_by_id[cid] = doc
                        else:
                            docs_by_id[cid] = courses_store._prefer_fresher_course_doc(docs_by_id[cid], doc) or doc
                    except Exception:
                        continue

    return list(docs_by_id.values())


def _load_manual_grades_readonly(
    target_student_id: Optional[str] = None,
    manual_grades_override: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    Loads manual/external transcript grade overlay entries strictly READ-ONLY.
    Gracefully returns `[]` if the DB helper is absent or raises an error.
    """
    norm_target = student_store.normalize_student_id(str(target_student_id or "")) if target_student_id else None

    if manual_grades_override is not None:
        raw_list = [e for e in (manual_grades_override or []) if isinstance(e, dict)]
    else:
        list_fn = getattr(db_persistence, "list_student_manual_grades_db", None)
        if not callable(list_fn):
            return []
        try:
            loaded = list_fn(student_id=norm_target) if norm_target else list_fn()
            raw_list = [e for e in (loaded or []) if isinstance(e, dict)]
        except Exception as exc:
            logger.debug("Read-only manual grades load failed: %s", exc)
            return []

    if not norm_target:
        return raw_list

    target_low = norm_target.lower()
    out: List[Dict[str, Any]] = []
    for entry in raw_list:
        sid = student_store.normalize_student_id(str(entry.get("student_id") or ""))
        if sid and sid.lower() == target_low:
            out.append(entry)
    return out


def _load_transcript_overrides_readonly(
    target_student_id: Optional[str] = None,
    overrides_override: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    Loads active `action == "exclude"` transcript course overrides strictly READ-ONLY.
    Gracefully returns `[]` if the DB helper is absent or raises an error.
    """
    norm_target = student_store.normalize_student_id(str(target_student_id or "")) if target_student_id else None

    if overrides_override is not None:
        raw_list = [e for e in (overrides_override or []) if isinstance(e, dict)]
    else:
        list_fn = getattr(db_persistence, "list_student_transcript_overrides_db", None)
        if not callable(list_fn):
            return []
        try:
            loaded = list_fn(student_id=norm_target) if norm_target else list_fn()
            raw_list = [e for e in (loaded or []) if isinstance(e, dict)]
        except Exception as exc:
            logger.debug("Read-only transcript overrides load failed: %s", exc)
            return []

    target_low = norm_target.lower() if norm_target else None
    out: List[Dict[str, Any]] = []
    for ov in raw_list:
        action = str(ov.get("action") or "exclude").strip().lower()
        if action != "exclude":
            continue
        sid = student_store.normalize_student_id(str(ov.get("student_id") or ""))
        if target_low and (not sid or sid.lower() != target_low):
            continue
        out.append(ov)
    return out


def _load_delinquency_notices_readonly(
    target_student_id: Optional[str] = None,
    notices_override: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    Loads persisted delinquency notice logs strictly READ-ONLY.
    Gracefully returns `[]` if the DB helper is absent or raises an error.
    """
    norm_target = student_store.normalize_student_id(str(target_student_id or "")) if target_student_id else None

    if notices_override is not None:
        raw_list = [e for e in (notices_override or []) if isinstance(e, dict)]
    else:
        list_fn = getattr(db_persistence, "list_delinquency_notices_db", None)
        if not callable(list_fn):
            return []
        try:
            loaded = list_fn(student_id=norm_target) if norm_target else list_fn()
            raw_list = [e for e in (loaded or []) if isinstance(e, dict)]
        except Exception as exc:
            logger.debug("Read-only delinquency notices load failed: %s", exc)
            return []

    target_low = norm_target.lower() if norm_target else None
    out: List[Dict[str, Any]] = []
    for n in raw_list:
        sid = student_store.normalize_student_id(str(n.get("student_id") or ""))
        if target_low and (not sid or sid.lower() != target_low):
            continue
        item = dict(n)
        if "delinquency_sub_bases" not in item:
            raw_sb = item.get("delinquency_sub_bases_json")
            if isinstance(raw_sb, list):
                item["delinquency_sub_bases"] = raw_sb
            elif isinstance(raw_sb, str) and raw_sb.strip():
                try:
                    parsed = json.loads(raw_sb)
                    item["delinquency_sub_bases"] = parsed if isinstance(parsed, list) else []
                except Exception:
                    item["delinquency_sub_bases"] = []
            else:
                item["delinquency_sub_bases"] = []
        out.append(item)
    return out


# ---------------------------------------------------------------------------
# Leave of Absence (LOA) Helpers & Residency Deduction Engine
# ---------------------------------------------------------------------------

def _is_truthy(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    return str(val or "").strip().lower() in ("1", "true", "yes", "on")


def _derive_next_academic_year(academic_year: str) -> str:
    m = re.match(r"^\s*(\d{4})\s*-\s*(\d{4})\s*$", str(academic_year or ""))
    if m:
        start = int(m.group(1))
        return f"{start + 1}-{start + 2}"
    yr = _parse_ay_start_year(academic_year)
    return f"{yr + 1}-{yr + 2}"


def _build_loa_covered_terms(
    duration_type: str,
    academic_year: str,
    semester: str = "",
    is_cross_ay: bool = False,
    end_academic_year: str = "",
    loa_status: str = "Approved LOA",
) -> Tuple[List[Dict[str, Any]], int, float, str, str]:
    """
    Computes covered terms and exact residency deduction for an LOA record.
    Returns `(covered_terms, excluded_regular_semesters, excluded_residency_years, norm_semester, norm_end_ay)`.
    """
    dur = str(duration_type or "").strip().lower()
    if dur not in ALLOWED_LOA_DURATIONS:
        raise ValueError(
            f"Invalid duration_type '{duration_type}'. Allowed values: {', '.join(ALLOWED_LOA_DURATIONS)}."
        )
    norm_ay = semestral_program_report._normalize_academic_year(str(academic_year or ""))
    if not norm_ay or norm_ay.upper() == "ALL" or not re.match(r"^\d{4}-\d{4}$", norm_ay):
        raise ValueError("Field 'academic_year' is required in 'YYYY-YYYY' format (e.g., '2025-2026').")

    status = str(loa_status or "Approved LOA").strip()
    is_approved = (status == "Approved LOA")

    if dur == "1_semester":
        norm_sem = semestral_program_report._normalize_semester(str(semester or ""))
        if norm_sem not in ("1st Semester", "2nd Semester", "Midyear Term"):
            raise ValueError(
                "Field 'semester' must be '1st Semester', '2nd Semester', or 'Midyear Term' for a 1-semester LOA."
            )
        counts_reg = norm_sem in ("1st Semester", "2nd Semester")
        covered = [{
            "academic_year": norm_ay,
            "semester": norm_sem,
            "counts_toward_residency": counts_reg,
            "term_label": f"{norm_sem}, A.Y. {norm_ay}",
        }]
        excl_sems = (1 if counts_reg else 0) if is_approved else 0
        excl_yrs = round(excl_sems * 0.5, 2)
        return covered, excl_sems, excl_yrs, norm_sem, norm_ay

    # duration_type == "1_school_year"
    cross_flag = bool(is_cross_ay)
    if cross_flag:
        raw_end = str(end_academic_year or "").strip()
        if raw_end:
            norm_end_ay = semestral_program_report._normalize_academic_year(raw_end)
            if not norm_end_ay or norm_end_ay.upper() == "ALL" or not re.match(r"^\d{4}-\d{4}$", norm_end_ay):
                raise ValueError("Field 'end_academic_year' must be in 'YYYY-YYYY' format.")
        else:
            norm_end_ay = _derive_next_academic_year(norm_ay)
        covered = [
            {
                "academic_year": norm_ay,
                "semester": "2nd Semester",
                "counts_toward_residency": True,
                "term_label": f"2nd Semester, A.Y. {norm_ay}",
            },
            {
                "academic_year": norm_end_ay,
                "semester": "1st Semester",
                "counts_toward_residency": True,
                "term_label": f"1st Semester, A.Y. {norm_end_ay}",
            },
        ]
        norm_sem_out = "2nd Semester"
    else:
        norm_end_ay = norm_ay
        covered = [
            {
                "academic_year": norm_ay,
                "semester": "1st Semester",
                "counts_toward_residency": True,
                "term_label": f"1st Semester, A.Y. {norm_ay}",
            },
            {
                "academic_year": norm_ay,
                "semester": "2nd Semester",
                "counts_toward_residency": True,
                "term_label": f"2nd Semester, A.Y. {norm_ay}",
            },
        ]
        norm_sem_out = "1st Semester"

    excl_sems = 2 if is_approved else 0
    excl_yrs = round(excl_sems * 0.5, 2)
    return covered, excl_sems, excl_yrs, norm_sem_out, norm_end_ay


def _loa_duration_label(rec: Dict[str, Any]) -> str:
    dur = str(rec.get("duration_type") or "1_semester").strip().lower()
    sem = str(rec.get("semester") or "").strip()
    status = str(rec.get("loa_status") or "Approved LOA").strip()
    is_approved = (status == "Approved LOA")
    if dur == "1_school_year":
        return "1 School Year (-1.0 yr)" if is_approved else "1 School Year (Pending)"
    if sem == "Midyear Term":
        return "Midyear (Supplemental)"
    return "1 Semester (-0.5 yr)" if is_approved else "1 Semester (Pending)"


def _following_loa_label(intervening_loas: List[Dict[str, Any]]) -> str:
    unique_by_id: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for rec in (intervening_loas or []):
        lid = str(rec.get("loa_id") or id(rec))
        if lid not in seen:
            seen.add(lid)
            unique_by_id.append(rec)
    if not unique_by_id:
        return ""
    approved = [r for r in unique_by_id if str(r.get("loa_status") or "") == "Approved LOA"]
    target = approved if approved else unique_by_id
    prefix = "Approved LOA" if approved else "Pending LOA"
    if len(target) == 1:
        rec = target[0]
        if str(rec.get("duration_type") or "") == "1_school_year":
            return f"Following 1-Yr {prefix}"
        if str(rec.get("semester") or "") == "Midyear Term":
            return f"Following Midyear {prefix}"
        return f"Following 1-Sem {prefix}"
    return f"Following {prefix}"


def _normalize_loa_record_shape(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Ensures every LOA record has consistent types, covered_terms list, and deduction fields."""
    item = dict(raw or {})
    item["loa_id"] = str(item.get("loa_id") or "").strip()
    sid_norm = student_store.normalize_student_id(str(item.get("student_id") or ""))
    if sid_norm:
        item["student_id"] = sid_norm

    dur = str(item.get("duration_type") or "1_semester").strip().lower()
    if dur not in ALLOWED_LOA_DURATIONS:
        dur = "1_semester"
    item["duration_type"] = dur

    status = str(item.get("loa_status") or "Approved LOA").strip()
    if status not in ALLOWED_LOA_STATUSES:
        status = "Pending LOA" if "pending" in status.lower() else "Approved LOA"
    item["loa_status"] = status

    is_cross_ay = _is_truthy(item.get("is_cross_ay"))
    item["is_cross_ay"] = is_cross_ay
    item["is_revoked"] = _is_truthy(item.get("is_revoked"))

    raw_ay = str(item.get("academic_year") or "").strip()
    norm_ay = semestral_program_report._normalize_academic_year(raw_ay) if raw_ay else ""
    item["academic_year"] = norm_ay or raw_ay

    raw_sem = str(item.get("semester") or "").strip()
    norm_sem = semestral_program_report._normalize_semester(raw_sem) if raw_sem else ""
    item["semester"] = norm_sem or raw_sem

    raw_end_ay = str(item.get("end_academic_year") or "").strip()
    norm_end_ay = semestral_program_report._normalize_academic_year(raw_end_ay) if raw_end_ay else ""
    if not norm_end_ay and dur == "1_school_year" and is_cross_ay and item["academic_year"]:
        norm_end_ay = _derive_next_academic_year(item["academic_year"])
    item["end_academic_year"] = norm_end_ay or item["academic_year"]

    # Parse covered_terms from list, covered_terms_json, or derive deterministically
    covered: Optional[List[Dict[str, Any]]] = None
    raw_ct = item.get("covered_terms")
    if isinstance(raw_ct, list) and raw_ct:
        covered = []
        for c in raw_ct:
            if not isinstance(c, dict):
                continue
            c_ay = semestral_program_report._normalize_academic_year(str(c.get("academic_year") or "")) or str(c.get("academic_year") or "").strip()
            c_sem = semestral_program_report._normalize_semester(str(c.get("semester") or "")) or str(c.get("semester") or "").strip()
            if not c_ay or not c_sem:
                continue
            c_counts = bool(c["counts_toward_residency"]) if "counts_toward_residency" in c else (c_sem in ("1st Semester", "2nd Semester"))
            covered.append({
                "academic_year": c_ay,
                "semester": c_sem,
                "counts_toward_residency": c_counts,
                "term_label": str(c.get("term_label") or f"{c_sem}, A.Y. {c_ay}"),
            })
    elif isinstance(item.get("covered_terms_json"), str) and item["covered_terms_json"].strip():
        try:
            parsed = json.loads(item["covered_terms_json"])
            if isinstance(parsed, list) and parsed:
                covered = []
                for c in parsed:
                    if not isinstance(c, dict):
                        continue
                    c_ay = semestral_program_report._normalize_academic_year(str(c.get("academic_year") or "")) or str(c.get("academic_year") or "").strip()
                    c_sem = semestral_program_report._normalize_semester(str(c.get("semester") or "")) or str(c.get("semester") or "").strip()
                    if not c_ay or not c_sem:
                        continue
                    c_counts = bool(c["counts_toward_residency"]) if "counts_toward_residency" in c else (c_sem in ("1st Semester", "2nd Semester"))
                    covered.append({
                        "academic_year": c_ay,
                        "semester": c_sem,
                        "counts_toward_residency": c_counts,
                        "term_label": str(c.get("term_label") or f"{c_sem}, A.Y. {c_ay}"),
                    })
        except Exception:
            covered = None

    if not covered and item["academic_year"] and re.match(r"^\d{4}-\d{4}$", item["academic_year"]):
        try:
            covered, _es, _ey, _ns, _ne = _build_loa_covered_terms(
                dur,
                item["academic_year"],
                semester=item["semester"] or "1st Semester",
                is_cross_ay=is_cross_ay,
                end_academic_year=item["end_academic_year"],
                loa_status=status,
            )
            if dur == "1_school_year":
                item["end_academic_year"] = _ne
        except ValueError:
            covered = []

    item["covered_terms"] = covered or []

    # Recompute canonical residency deduction values cleanly
    if status == "Approved LOA" and not item["is_revoked"]:
        reg_sems = sum(
            1 for c in item["covered_terms"]
            if str(c.get("semester") or "") in ("1st Semester", "2nd Semester")
            and bool(c.get("counts_toward_residency", True))
        )
    else:
        reg_sems = 0
    item["excluded_regular_semesters"] = reg_sems
    item["excluded_residency_years"] = round(reg_sems * 0.5, 2)
    item["duration_label"] = _loa_duration_label(item)
    item["reference_no"] = str(item.get("reference_no") or "").strip()
    item["approval_date"] = str(item.get("approval_date") or "").strip()
    item["return_term"] = str(item.get("return_term") or "").strip()
    item["category"] = str(item.get("category") or "").strip()
    item["remarks"] = str(item.get("remarks") or "").strip()
    item["revoke_reason"] = str(item.get("revoke_reason") or "").strip()
    item["attachment_blob_id"] = str(item.get("attachment_blob_id") or "").strip() or None
    item["attachment_filename"] = str(item.get("attachment_filename") or "").strip() or None
    item["attachment_mimetype"] = str(item.get("attachment_mimetype") or "").strip() or None
    raw_sz = item.get("attachment_size_bytes")
    try:
        item["attachment_size_bytes"] = int(raw_sz) if raw_sz not in (None, "") else None
    except (TypeError, ValueError):
        item["attachment_size_bytes"] = None
    item["program_code"] = str(item.get("program_code") or "").strip()
    if item["covered_terms"]:
        item["end_semester"] = str(item.get("end_semester") or item["covered_terms"][-1].get("semester") or item["semester"])
    else:
        item["end_semester"] = str(item.get("end_semester") or item["semester"] or "")
    item["conflict_confirmed"] = _is_truthy(item.get("conflict_confirmed"))
    return item


def _loa_sort_key(rec: Dict[str, Any]) -> Tuple[int, int, str]:
    ct = rec.get("covered_terms") or []
    if ct:
        first = ct[0]
        return _term_sort_key(str(first.get("academic_year") or ""), str(first.get("semester") or ""))
    return _term_sort_key(str(rec.get("academic_year") or ""), str(rec.get("semester") or ""))


def _load_loa_records_readonly(
    target_student_id: Optional[str] = None,
    loa_records_override: Optional[List[Dict[str, Any]]] = None,
    include_revoked: bool = True,
) -> List[Dict[str, Any]]:
    """
    Loads student Leave of Absence (LOA) records strictly READ-ONLY.
    Gracefully returns `[]` if `db_persistence.list_student_loa_records_db` is missing or errors.
    """
    norm_target = student_store.normalize_student_id(str(target_student_id or "")) if target_student_id else None

    if loa_records_override is not None:
        raw_list = [e for e in (loa_records_override or []) if isinstance(e, dict)]
    else:
        list_fn = getattr(db_persistence, "list_student_loa_records_db", None)
        if not callable(list_fn):
            return []
        try:
            loaded = list_fn(student_id=norm_target, include_revoked=include_revoked)
            raw_list = [e for e in (loaded or []) if isinstance(e, dict)]
        except TypeError:
            try:
                loaded = list_fn(norm_target) if norm_target else list_fn()
                raw_list = [e for e in (loaded or []) if isinstance(e, dict)]
            except Exception as exc:
                logger.debug("Read-only LOA records load failed: %s", exc)
                return []
        except Exception as exc:
            logger.debug("Read-only LOA records load failed: %s", exc)
            return []

    target_low = norm_target.lower() if norm_target else None
    out: List[Dict[str, Any]] = []
    for raw in raw_list:
        sid = student_store.normalize_student_id(str(raw.get("student_id") or ""))
        if target_low and (not sid or sid.lower() != target_low):
            continue
        norm_rec = _normalize_loa_record_shape(raw)
        if not include_revoked and norm_rec.get("is_revoked"):
            continue
        out.append(norm_rec)
    out.sort(key=_loa_sort_key)
    return out


def compute_student_residency_summary(
    enrolled_term_keys: List[Tuple[Any, ...]],
    loa_records: Optional[List[Dict[str, Any]]],
    policy: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Computes exact LOA-adjusted student residency summary:
      - Deduplicates regular covered semesters `(ay_start, sem_ord)` with `sem_ord in (0, 1)`
        across active (`not is_revoked`) `Approved LOA` records.
      - Midyear Term (`sem_ord == 2`) NEVER deducts regular residency or inflates calendar span.
      - `Pending LOA` NEVER deducts residency (tracked in `pending_loa_semesters`).
    """
    pol = policy if isinstance(policy, dict) else DEFAULT_DELINQUENCY_POLICY
    max_res_years = float(pol.get("max_residency_years") or 6.0)
    alert_res_years = float(pol.get("residency_alert_years") or 5.0)
    max_loa_years = float(pol.get("max_cumulative_loa_years", 1.0))
    max_res_disp = int(max_res_years) if float(max_res_years).is_integer() else max_res_years

    enrolled_reg_pairs: Set[Tuple[int, int]] = set()
    for tk in (enrolled_term_keys or []):
        if isinstance(tk, (tuple, list)) and len(tk) >= 2:
            try:
                ay_s = int(tk[0])
                sem_o = int(tk[1])
            except (TypeError, ValueError):
                continue
            if sem_o in (0, 1):
                enrolled_reg_pairs.add((ay_s, sem_o))

    approved_reg_pairs: Set[Tuple[int, int]] = set()
    approved_loa_terms_map: Dict[Tuple[int, int], Dict[str, str]] = {}
    pending_reg_pairs: Set[Tuple[int, int]] = set()
    active_loa_reg_pairs: Set[Tuple[int, int]] = set()

    for raw_rec in (loa_records or []):
        if not isinstance(raw_rec, dict):
            continue
        rec = _normalize_loa_record_shape(raw_rec)
        if rec.get("is_revoked"):
            continue
        status = str(rec.get("loa_status") or "")
        for ct in (rec.get("covered_terms") or []):
            c_ay = str(ct.get("academic_year") or "").strip()
            c_sem = str(ct.get("semester") or "").strip()
            if not c_ay or not c_sem:
                continue
            sem_o = SEMESTER_ORDER_MAP.get(c_sem, 3)
            if sem_o not in (0, 1):
                continue
            pair = (_parse_ay_start_year(c_ay), sem_o)
            active_loa_reg_pairs.add(pair)
            if status == "Approved LOA" and bool(ct.get("counts_toward_residency", True)):
                approved_reg_pairs.add(pair)
                approved_loa_terms_map[pair] = {
                    "academic_year": c_ay,
                    "semester": c_sem,
                    "term_label": f"{c_sem}, A.Y. {c_ay}",
                }
            elif status == "Pending LOA":
                pending_reg_pairs.add(pair)

    regular_span_pairs = enrolled_reg_pairs | active_loa_reg_pairs
    if regular_span_pairs:
        earliest = min(regular_span_pairs)
        latest = max(regular_span_pairs)
        calendar_span_years = _compute_residency_years(earliest[0], earliest[1], latest[0], latest[1])
    else:
        calendar_span_years = 0.0

    loa_excluded_semesters = len(approved_reg_pairs)
    loa_excluded_years = round(loa_excluded_semesters * 0.5, 2)
    counted_residency_years = round(max(0.0, calendar_span_years - loa_excluded_years), 2) if regular_span_pairs else 0.0
    pending_loa_semesters = len(pending_reg_pairs)

    exceeds_loa_allowance = loa_excluded_years > max_loa_years + 1e-6
    loa_allowance_warning = (
        f"Cumulative Approved LOA ({loa_excluded_years:.1f} yrs) exceeds policy allowance of {max_loa_years:.1f} yrs."
        if exceeds_loa_allowance
        else ""
    )

    residency_year_num = max(1, math.ceil(counted_residency_years)) if counted_residency_years > 0 else 1
    residency_label = f"Year {residency_year_num} of {max_res_disp}"

    span_unit = "yr" if abs(calendar_span_years - 1.0) < 1e-6 else "yrs"
    if loa_excluded_years > 0:
        excl_unit = "yr" if loa_excluded_years <= 1.0 + 1e-6 else "yrs"
        sem_unit = "sem" if loa_excluded_semesters == 1 else "sems"
        residency_breakdown_label = (
            f"{loa_excluded_years:.1f} {excl_unit} ({loa_excluded_semesters} {sem_unit}) "
            f"Approved LOA excluded \u2022 Calendar span: {calendar_span_years:.1f} {span_unit}"
        )
    else:
        residency_breakdown_label = f"Calendar span: {calendar_span_years:.1f} {span_unit} \u2022 No Approved LOA"

    residency_alert = counted_residency_years >= alert_res_years
    approved_loa_terms = [approved_loa_terms_map[k] for k in sorted(approved_loa_terms_map.keys())]

    return {
        "calendar_span_years": calendar_span_years,
        "loa_excluded_semesters": loa_excluded_semesters,
        "loa_excluded_years": loa_excluded_years,
        "counted_residency_years": counted_residency_years,
        "pending_loa_semesters": pending_loa_semesters,
        "max_cumulative_loa_years": max_loa_years,
        "exceeds_loa_allowance": exceeds_loa_allowance,
        "loa_allowance_warning": loa_allowance_warning,
        "max_residency_years": max_res_years,
        "residency_alert_years": alert_res_years,
        "residency_year_num": residency_year_num,
        "residency_label": residency_label,
        "residency_breakdown_label": residency_breakdown_label,
        "residency_alert": residency_alert,
        "approved_loa_terms": approved_loa_terms,
    }


def _override_matches_enrollment(
    ov: Dict[str, Any],
    enr: Dict[str, Any],
    graph: Optional[Dict[str, Any]] = None,
) -> bool:
    """Matches an `exclude` override against a Class Record enrollment row."""
    if enr.get("is_manual"):
        return False
    ov_cid = str(ov.get("course_id") or "").strip()
    enr_cid = str(enr.get("course_id") or "").strip()
    if ov_cid:
        return bool(enr_cid and ov_cid == enr_cid)
    ov_ay = semestral_program_report._normalize_academic_year(str(ov.get("academic_year") or ""))
    enr_ay = semestral_program_report._normalize_academic_year(str(enr.get("academic_year") or ""))
    ov_sem = semestral_program_report._normalize_semester(str(ov.get("semester") or ""))
    enr_sem = semestral_program_report._normalize_semester(str(enr.get("semester") or ""))
    ov_key = _compact_course_key(str(ov.get("course_code") or ""), graph)
    enr_key = _compact_course_key(str(enr.get("course_code") or ""), graph)
    return bool(ov_key and ov_key == enr_key and ov_ay == enr_ay and ov_sem == enr_sem)


def _format_removed_course_entry(
    ov: Dict[str, Any],
    matched_enr: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Formats a removed Class Record course entry for the TOR `removed_courses` list."""
    src = matched_enr or {}
    rem_user = str(ov.get("removed_by_username") or "").strip()
    rem_name = str(ov.get("removed_by_name") or rem_user or "").strip()
    rem_role = str(ov.get("removed_by_role") or "").strip()
    raw_units = src.get("units") if src.get("units") is not None else ov.get("units")
    try:
        units_val = round(float(raw_units or 0.0), 1)
    except (TypeError, ValueError):
        units_val = 0.0
    return {
        "override_id": str(ov.get("override_id") or "").strip(),
        "course_id": str(ov.get("course_id") or src.get("course_id") or "").strip(),
        "course_code": str(ov.get("course_code") or src.get("course_code") or "").strip(),
        "course_title": str(ov.get("course_title") or src.get("course_title") or "").strip(),
        "units": units_val,
        "academic_year": str(ov.get("academic_year") or src.get("academic_year") or "").strip(),
        "semester": str(ov.get("semester") or src.get("semester") or "").strip(),
        "transmuted_grade": str(ov.get("transmuted_grade") or src.get("transmuted_grade") or "").strip(),
        "reason": str(ov.get("reason") or "").strip(),
        "removed_by": {
            "username": rem_user,
            "full_name": rem_name,
            "role": rem_role,
        },
        "removed_by_username": rem_user,
        "removed_by_name": rem_name,
        "removed_by_role": rem_role,
        "removed_at_pst": str(ov.get("removed_at_pst") or "").strip(),
    }


def _filter_excluded_enrollments(
    enrollments: List[Dict[str, Any]],
    overrides: List[Dict[str, Any]],
    graph_cache: Dict[str, Optional[Dict[str, Any]]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Filters excluded Class Record rows out of `enrollments` BEFORE `_evaluate_student_tor()`.
    Returns `(active_enrollments, removed_courses)`.
    """
    if not overrides:
        return list(enrollments), []

    active: List[Dict[str, Any]] = []
    removed: List[Dict[str, Any]] = []
    matched_ov_ids: Set[str] = set()

    for enr in enrollments:
        if enr.get("is_manual"):
            active.append(enr)
            continue
        p_code = str(enr.get("program_code") or "BSEE")
        graph = _load_curriculum_graph_safe(p_code, graph_cache)
        hit_ov: Optional[Dict[str, Any]] = None
        for ov in overrides:
            if _override_matches_enrollment(ov, enr, graph=graph):
                hit_ov = ov
                break
        if hit_ov is not None:
            oid = str(hit_ov.get("override_id") or "").strip()
            if oid:
                matched_ov_ids.add(oid)
            removed.append(_format_removed_course_entry(hit_ov, matched_enr=enr))
        else:
            active.append(enr)

    # Keep unmatched override records visible so they can still be inspected and restored
    for ov in overrides:
        oid = str(ov.get("override_id") or "").strip()
        if oid and oid not in matched_ov_ids:
            removed.append(_format_removed_course_entry(ov, matched_enr=None))

    return active, removed


def _group_by_student_id(rows: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    grouped: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in (rows or []):
        if not isinstance(row, dict):
            continue
        sid = student_store.normalize_student_id(str(row.get("student_id") or ""))
        if sid:
            grouped[sid.lower()].append(row)
    return grouped


def _load_all_students_readonly(
    students_override: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Loads student profiles strictly READ-ONLY."""
    raw = students_override if students_override is not None else student_store._load_students()
    if not isinstance(raw, dict):
        return {}
    normalized: Dict[str, Dict[str, Any]] = {}
    for k, prof in raw.items():
        if not isinstance(prof, dict):
            continue
        sid = student_store.normalize_student_id(str(prof.get("student_id") or k or ""))
        if not sid:
            continue
        if sid not in normalized:
            normalized[sid] = dict(prof)
            normalized[sid]["student_id"] = sid
        else:
            for fk, fv in prof.items():
                if fv not in (None, "") and not normalized[sid].get(fk):
                    normalized[sid][fk] = fv
    return normalized


# ---------------------------------------------------------------------------
# Internal Formatting & Tag Extraction Helpers
# ---------------------------------------------------------------------------

def _parse_ay_start_year(academic_year: str) -> int:
    m = re.search(r"(\d{4})", str(academic_year or ""))
    if m:
        return int(m.group(1))
    return 2026


def _term_sort_key(academic_year: str, semester: str) -> Tuple[int, int, str]:
    ay_yr = _parse_ay_start_year(academic_year)
    sem_ord = SEMESTER_ORDER_MAP.get(semester, 3)
    return (ay_yr, sem_ord, f"{academic_year}__{semester}")


def _extract_year_level_label(raw_py: Any, section: Any = "", explicit_year_level: Any = "") -> str:
    # Prefer explicit year_level from student profile if provided
    exp_str = " ".join(str(explicit_year_level or "").strip().split())
    if exp_str:
        m_exp = re.search(r"\b([1-5])(?:st|nd|rd|th)?\b", exp_str, re.I)
        mapping = {1: "1st Year", 2: "2nd Year", 3: "3rd Year", 4: "4th Year", 5: "5th Year"}
        if m_exp:
            return mapping.get(int(m_exp.group(1)), f"{int(m_exp.group(1))}th Year")
        low_exp = exp_str.lower()
        if "first" in low_exp:
            return "1st Year"
        if "second" in low_exp:
            return "2nd Year"
        if "third" in low_exp:
            return "3rd Year"
        if "fourth" in low_exp:
            return "4th Year"
        if "fifth" in low_exp:
            return "5th Year"

    combined = f"{raw_py or ''} {section or ''}".strip()
    m_yr = re.search(r"\b([1-5])(?:st|nd|rd|th)?\s*(?:year|yr)?\b", combined, re.I)
    if not m_yr:
        # Match compact section tokens like "EE 2A", "BSEE 3B"
        m_yr = re.search(r"\b[A-Za-z]{2,6}\s*([1-5])[A-Za-z]\b", combined)
    if m_yr:
        n = int(m_yr.group(1))
        mapping = {1: "1st Year", 2: "2nd Year", 3: "3rd Year", 4: "4th Year", 5: "5th Year"}
        return mapping.get(n, f"{n}th Year")
    low = combined.lower()
    if "first" in low:
        return "1st Year"
    if "second" in low:
        return "2nd Year"
    if "third" in low:
        return "3rd Year"
    if "fourth" in low:
        return "4th Year"
    if "fifth" in low:
        return "5th Year"
    return "Unspecified"


def _infer_student_program(
    profile: Optional[Dict[str, Any]],
    enrollments: List[Dict[str, Any]],
) -> str:
    # Prefer explicit program_code from student profile
    explicit_pc = str((profile or {}).get("program_code") or "").strip()
    if explicit_pc and explicit_pc.upper() != "ALL":
        alias_key = re.sub(r"[^A-Za-z]", "", explicit_pc).upper()
        if alias_key in _COE_PROGRAM_ALIAS_MAP:
            return _COE_PROGRAM_ALIAS_MAP[alias_key]
        norm = cdio_iga_engine.normalize_program_bs(explicit_pc)
        if norm and norm != "ALL":
            return norm
    py = str((profile or {}).get("program_year") or "").strip()
    if py:
        # Check for BS program code prefix (e.g. "BSEE 2A", "BSCE-3B", "EE 2A")
        m = re.match(r"^\s*(BS[A-Za-z]+|EE|CE|ECE|ME|SE|ABE|GEOL|GEO|GE|MINE)\b", py, re.I)
        if m:
            tok = m.group(1)
            tok_key = re.sub(r"[^A-Za-z]", "", tok).upper()
            if tok_key in _COE_PROGRAM_ALIAS_MAP:
                return _COE_PROGRAM_ALIAS_MAP[tok_key]
            norm = cdio_iga_engine.normalize_program_bs(tok)
            if norm and norm != "ALL":
                return norm
    # Fallback: most frequent program_code across enrollments
    prog_counts: Counter[str] = Counter()
    for e in enrollments:
        pc = str(e.get("program_code") or "").strip()
        if pc and pc != "ALL":
            norm = cdio_iga_engine.normalize_program_bs(pc)
            if norm and norm != "ALL":
                prog_counts[norm] += 1
    if prog_counts:
        return prog_counts.most_common(1)[0][0]
    return "BSEE"


def _format_student_name(st_roster: Dict[str, Any], profile: Optional[Dict[str, Any]], sid: str) -> str:
    for src in (profile or {}, st_roster or {}):
        full = str(src.get("full_name") or "").strip()
        if full:
            return full
        name = str(src.get("name") or "").strip()
        if name:
            return name
        last_n = str(src.get("last_name") or "").strip()
        first_n = str(src.get("first_name") or "").strip()
        mi = str(src.get("middle_initial") or src.get("middle_name") or "").strip()
        if last_n or first_n:
            given = f"{first_n} {mi}".strip() if mi else first_n
            return f"{last_n}, {given}".strip(", ")
    return sid


def _extract_course_instructor(doc: Dict[str, Any]) -> str:
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    inst = str(meta.get("faculty_name") or doc.get("instructor") or "").strip()
    if inst:
        return inst
    try:
        authors = courses_store.get_doc_authors(doc) or []
        names = [str(a.get("name") or "").strip() for a in authors if a.get("name")]
        if names:
            return ", ".join(names)
    except Exception:
        pass
    return str(doc.get("owner") or "Unassigned").strip()


def _extract_record_finalization(doc: Dict[str, Any]) -> Tuple[str, bool]:
    cr_wf = doc.get("class_record_workflow") if isinstance(doc.get("class_record_workflow"), dict) else {}
    syl_wf = doc.get("workflow") if isinstance(doc.get("workflow"), dict) else {}
    clo_wf = doc.get("clo_report_workflow") if isinstance(doc.get("clo_report_workflow"), dict) else {}
    cr_status = str(cr_wf.get("status") or "").strip().lower()
    syl_status = str(syl_wf.get("status") or doc.get("workflow_status") or "").strip().lower()
    clo_status = str(clo_wf.get("status") or "").strip().lower()
    if (
        cr_status in FINALIZED_STATUS_VALUES
        or clo_status in FINALIZED_STATUS_VALUES
        or (not cr_status and syl_status in FINALIZED_STATUS_VALUES)
    ):
        return ("Approved / Finalized", True)
    return ("In Progress / Pending Approval", False)


def _split_clean_tags(raw: Any) -> List[str]:
    if raw is None:
        return []
    out: List[str] = []
    seen: Set[str] = set()
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, str):
        items = re.split(r"[,;\n]+", raw)
    else:
        items = [raw]
    for item in items:
        s = str(item or "").strip()
        if not s or s.lower() in ("none", "n/a", "-"):
            continue
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _extract_clo_tags(co: Dict[str, Any], program_code: str = "BSEE") -> Dict[str, List[str]]:
    pi_tags = _split_clean_tags(co.get("pi_tags")) or _split_clean_tags(co.get("performance_indicator")) or _split_clean_tags(co.get("pi"))
    pgo_tags = _split_clean_tags(co.get("pgo_tags")) or _split_clean_tags(co.get("program_outcomes")) or _split_clean_tags(co.get("pgo"))
    iga_tags = _split_clean_tags(co.get("iga_tags")) or _split_clean_tags(co.get("iga_aligned")) or _split_clean_tags(co.get("iga"))
    cdio_tags = (
        _split_clean_tags(co.get("cdio_tags"))
        or _split_clean_tags(co.get("cdio_skills"))
        or _split_clean_tags(co.get("cdio_standards"))
        or _split_clean_tags(co.get("cdio"))
    )
    if not cdio_tags:
        desc_text = str(co.get("description") or "")
        m_cdio = re.search(r"CDIO\s*(?:Skills?)?\s*:\s*([^)\]]+)", desc_text, re.I)
        if m_cdio:
            cdio_tags = _split_clean_tags(m_cdio.group(1))
    if not cdio_tags and pgo_tags:
        try:
            pgo_keys = cdio_iga_engine._extract_pgo_keys_from_text(
                " ".join(pgo_tags),
                " ".join(pi_tags),
                program_code,
            )
            derived: List[str] = []
            for pk in pgo_keys:
                for std in cdio_iga_engine._pgo_key_to_cdio_standards(pk, program_code):
                    if std not in derived:
                        derived.append(std)
            cdio_tags = derived
        except Exception:
            pass
    return {
        "pi_tags": pi_tags,
        "pgo_tags": pgo_tags,
        "iga_tags": iga_tags,
        "cdio_tags": cdio_tags,
    }


def _parse_item_aligned_clos_raw(it: Dict[str, Any]) -> List[str]:
    """Strictly parses raw aligned CLO identifiers from an assessment item without defaulting."""
    raw = it.get("co_id")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raw = it.get("aligned_clos")
    if raw is None:
        return []
    out: List[str] = []
    if isinstance(raw, str):
        for part in re.split(r"[,;/]+", raw):
            token = part.split(":")[0].strip().upper()
            if token and token not in out:
                out.append(token)
    elif isinstance(raw, list):
        for part in raw:
            token = str(part or "").split(":")[0].strip().upper()
            if token and token not in out:
                out.append(token)
    return out


# ---------------------------------------------------------------------------
# Task 2.3: Per-Course Individual Student CLO Performance
# ---------------------------------------------------------------------------

def _compute_student_clo_performance(
    st: Dict[str, Any],
    categories: List[Dict[str, Any]],
    course_outcomes: List[Dict[str, Any]],
    program_code: str = "BSEE",
) -> Dict[str, Any]:
    """
    Computes per-student CLO scores using the exact Base-50 formula matching `app.py`:
      `round((clo_num / clo_den * 50.0 + 50.0), 2)`
    Handles `clo_points` split and legacy `item_N` keys.
    Returns explicit fallback dict when no CLO mapping exists.
    """
    fallback = {
        "has_clo_mapping": False,
        "clos": [],
        "met_count": 0,
        "total_clos": 0,
        "avg_score_pct": None,
        "summary_label": "No CLO mapping recorded yet",
        "fallback_message": "No CLO mapping recorded yet",
    }
    if not isinstance(course_outcomes, list) or not course_outcomes:
        return fallback
    if not isinstance(categories, list) or not categories:
        return fallback

    # Verify whether ANY assessment item maps to ANY CLO
    any_item_mapped = False
    for cat in categories:
        if not isinstance(cat, dict):
            continue
        for it in (cat.get("items") or []):
            if not isinstance(it, dict):
                continue
            if _parse_item_aligned_clos_raw(it):
                any_item_mapped = True
                break
        if any_item_mapped:
            break

    if not any_item_mapped:
        return fallback

    st_scores = st.get("scores") if isinstance(st.get("scores"), dict) else {}
    st_clo_scores = st.get("clo_scores") if isinstance(st.get("clo_scores"), dict) else st_scores

    clo_rows: List[Dict[str, Any]] = []
    met_count = 0
    scores_list: List[float] = []

    for co in course_outcomes:
        if not isinstance(co, dict):
            continue
        cid = str(co.get("co_id") or "").strip().upper()
        if not cid:
            continue

        matching_cols: List[Dict[str, Any]] = []
        points_earned = 0.0
        points_possible = 0.0

        for cat in categories:
            if not isinstance(cat, dict):
                continue
            a_type = str(cat.get("assessment_type") or "SA").strip().upper()
            try:
                cat_wt = float(cat.get("weight_pct") or 0.0)
            except (TypeError, ValueError):
                cat_wt = 0.0
            is_summative = (a_type in ("SA", "SUMMATIVE") or (a_type not in ("FA", "FORMATIVE") and cat_wt > 0))
            items = [x for x in (cat.get("items") or []) if isinstance(x, dict)]
            n_items = max(1, len(items))
            def_item_wt = cat_wt / n_items if is_summative else 0.0

            for it in items:
                aligned = _parse_item_aligned_clos_raw(it)
                if cid not in aligned:
                    continue
                it_id = str(it.get("item_id") or "").strip()
                pts_map_raw = it.get("clo_points") if isinstance(it.get("clo_points"), dict) else {}
                pts_map = {str(k).strip().upper(): float(v) for k, v in pts_map_raw.items() if v not in (None, "")}

                try:
                    raw_max = float(it.get("max_score") or 30.0)
                except (TypeError, ValueError):
                    raw_max = 30.0
                tot_max = sum(float(pts_map.get(c, 0.0)) for c in aligned) if pts_map else raw_max
                if tot_max <= 0:
                    tot_max = raw_max if raw_max > 0 else 30.0
                clo_max = float(pts_map.get(cid, 0.0)) if pts_map else (tot_max / max(1, len(aligned)))
                if clo_max <= 0:
                    clo_max = tot_max / max(1, len(aligned))

                try:
                    it_wt = float(it.get("weight_pct") or 0.0) if is_summative else 0.0
                except (TypeError, ValueError):
                    it_wt = 0.0
                if it_wt <= 0 and is_summative:
                    it_wt = def_item_wt

                c_key = f"{it_id}__{cid}"
                st_sc = 0.0
                if c_key in st_clo_scores and st_clo_scores[c_key] not in (None, ""):
                    st_sc = float(st_clo_scores[c_key])
                elif c_key in st_scores and st_scores[c_key] not in (None, ""):
                    st_sc = float(st_scores[c_key])
                else:
                    m_num = re.search(r"(\d+)$", cid)
                    legacy_key = f"{it_id}_{m_num.group(1)}" if m_num else None
                    if legacy_key and legacy_key in st_clo_scores and st_clo_scores[legacy_key] not in (None, ""):
                        st_sc = float(st_clo_scores[legacy_key])
                    elif legacy_key and legacy_key in st_scores and st_scores[legacy_key] not in (None, ""):
                        st_sc = float(st_scores[legacy_key])
                    elif it_id in st_scores and st_scores[it_id] not in (None, ""):
                        st_sc = float(st_scores[it_id]) * (clo_max / tot_max if tot_max > 0 else 1.0)

                points_earned += st_sc
                points_possible += clo_max
                matching_cols.append({
                    "a_type": "SA" if is_summative else "FA",
                    "weight": it_wt,
                    "score": st_sc,
                    "max_score": clo_max,
                })

        if not matching_cols:
            continue

        sa_matching = [m for m in matching_cols if m["a_type"] == "SA"]
        calc_matching = sa_matching if sa_matching else matching_cols

        clo_num = 0.0
        clo_den = 0.0
        for m in calc_matching:
            eff_w = float(m["weight"] or 0.0)
            if eff_w <= 0 and not sa_matching:
                eff_w = 1.0
            if m["max_score"] > 0:
                clo_num += (m["score"] / m["max_score"]) * eff_w
                clo_den += eff_w

        student_score_pct = round((clo_num / clo_den * 50.0 + 50.0), 2) if clo_den > 0 else 50.0
        try:
            target_pct = float(co.get("target_score_pct") or 75.0)
        except (TypeError, ValueError):
            target_pct = 75.0

        if student_score_pct >= target_pct:
            status = "Met"
            met_count += 1
        elif student_score_pct >= target_pct - 10.0:
            status = "Developing"
        else:
            status = "Not Met"

        scores_list.append(student_score_pct)
        tags = _extract_clo_tags(co, program_code=program_code)
        clo_rows.append({
            "co_id": cid,
            "description": str(co.get("description") or "").strip(),
            "student_score_pct": student_score_pct,
            "target_pct": round(target_pct, 2),
            "status": status,
            "points_earned": round(points_earned, 2),
            "points_possible": round(points_possible, 2),
            "mapped_items_count": len(matching_cols),
            "pi_tags": tags["pi_tags"],
            "pgo_tags": tags["pgo_tags"],
            "iga_tags": tags["iga_tags"],
            "cdio_tags": tags["cdio_tags"],
        })

    if not clo_rows:
        return fallback

    total_clos = len(clo_rows)
    avg_pct = round(sum(scores_list) / len(scores_list), 2) if scores_list else None
    summary_label = f"{met_count}/{total_clos} CLOs Met • Avg {avg_pct:.1f}%" if avg_pct is not None else f"{met_count}/{total_clos} CLOs Met"
    return {
        "has_clo_mapping": True,
        "clos": clo_rows,
        "met_count": met_count,
        "total_clos": total_clos,
        "avg_score_pct": avg_pct,
        "summary_label": summary_label,
        "fallback_message": None,
    }


# ---------------------------------------------------------------------------
# Survey Completion Helper (Self-TOR Gating)
# ---------------------------------------------------------------------------

def _is_survey_completed(student_id: str, course_id: str) -> bool:
    if not student_id or not course_id:
        return False
    # Support repository's canonical function name `get_student_survey_response_db`,
    # plus graceful fallback to `get_survey_response_db` if mocked.
    fn = getattr(db_persistence, "get_student_survey_response_db", None)
    if not callable(fn):
        fn = getattr(db_persistence, "get_survey_response_db", None)
    if not callable(fn):
        return False
    try:
        resp = fn(student_id, course_id)
        if isinstance(resp, dict):
            return bool(resp.get("is_completed", False))
        return False
    except Exception as exc:
        logger.debug("Survey lookup failed for %s / %s: %s", student_id, course_id, exc)
        return False


# ---------------------------------------------------------------------------
# Curriculum Graph Cache Helper (Read-Only)
# ---------------------------------------------------------------------------

def _load_curriculum_graph_safe(
    program_code: str,
    cache: Dict[str, Optional[Dict[str, Any]]],
) -> Optional[Dict[str, Any]]:
    norm = cdio_iga_engine.normalize_program_bs(program_code) or "BSEE"
    if norm in cache:
        return cache[norm]
    try:
        graph = curriculum_flowchart.build_curriculum_graph(norm)
        if graph and graph.get("courses_by_code"):
            cache[norm] = graph
            return graph
    except Exception as exc:
        logger.debug("Could not build curriculum graph for %s: %s", norm, exc)
    cache[norm] = None
    return None


def _resolve_canonical_code(code: str, graph: Optional[Dict[str, Any]]) -> str:
    raw = str(code or "").strip()
    if not raw:
        return ""
    if graph:
        resolved = curriculum_flowchart.resolve_course_code(raw, graph)
        if resolved:
            return resolved
    return re.sub(r"\s+", " ", raw.upper()).strip()


def _compute_curriculum_required_units(graph: Optional[Dict[str, Any]]) -> float:
    if not graph:
        return 0.0
    courses_map = graph.get("courses_by_code") or {}
    total = 0.0
    for c in courses_map.values():
        if isinstance(c, dict):
            total += plan_of_study_engine._safe_float_units(c)
    return round(total, 1)


def _compute_residency_years(
    entry_ay_start: int,
    entry_sem_ord: int,
    latest_ay_start: int,
    latest_sem_ord: int,
) -> float:
    entry_frac = 0.0 if entry_sem_ord == 0 else 0.5
    latest_frac = 0.0 if latest_sem_ord == 0 else 0.5
    span = (latest_ay_start - entry_ay_start) + (latest_frac - entry_frac) + 0.5
    return round(max(0.5, span), 2)


# ---------------------------------------------------------------------------
# Enrollment Extraction & Chronological TOR Builder
# ---------------------------------------------------------------------------

def _build_enrollment_dict(
    st: Dict[str, Any],
    doc: Dict[str, Any],
    student_id: str,
    apply_survey_gate: bool = False,
) -> Dict[str, Any]:
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    categories = bp.get("categories") if isinstance(bp.get("categories"), list) else []
    raw_outcomes = bp.get("course_outcomes")
    if not isinstance(raw_outcomes, list) or not raw_outcomes:
        raw_outcomes = bp.get("clos")
    course_outcomes = raw_outcomes if isinstance(raw_outcomes, list) else []

    cid = str(doc.get("id") or doc.get("course_id") or "").strip()
    course_code = str(meta.get("course_code") or doc.get("course_code") or "").strip()
    course_title = str(meta.get("course_title") or doc.get("course_title") or "").strip()
    section = str(meta.get("section") or doc.get("section") or "").strip()
    instructor = _extract_course_instructor(doc)

    units_source = {
        "units_numeric": meta.get("units_numeric") if meta.get("units_numeric") is not None else doc.get("units_numeric"),
        "units": meta.get("units") if meta.get("units") is not None else doc.get("units"),
        "credit_units": meta.get("credit_units") if meta.get("credit_units") is not None else doc.get("credit_units"),
    }
    units = plan_of_study_engine._safe_float_units(units_source)
    if units <= 0:
        units = 3.0 if (units_source["units_numeric"] is None and units_source["units"] is None and units_source["credit_units"] is None) else 0.0

    progs = semestral_program_report._extract_course_programs(doc)
    program_code = progs[0] if progs else "BSEE"
    academic_year, semester = semestral_program_report._extract_course_ay_sem(doc)

    try:
        passing_pct = float(meta.get("passing_percentage") or 75.0)
    except (TypeError, ValueError):
        passing_pct = 75.0
    ttable = models.build_transmutation_table(passing_pct)
    grade_res = models.compute_student_afg_fields(st, categories, meta, ttable=ttable)

    outcome_cat = str(grade_res.get("outcome_category") or "failed").lower()
    if outcome_cat == "passed":
        remarks = "Passed"
    elif outcome_cat == "incomplete":
        remarks = "INC"
    elif outcome_cat == "dropped":
        remarks = "DRP"
    else:
        remarks = "Failed"

    record_status, is_finalized = _extract_record_finalization(doc)
    clo_perf = _compute_student_clo_performance(st, categories, course_outcomes, program_code=program_code)

    midterm_grade = grade_res.get("midterm_grade")
    final_grade = grade_res.get("finals_grade")
    afg = grade_res.get("afg")
    afg_rounded = grade_res.get("afg_rounded")
    transmuted_grade = grade_res.get("transmuted_grade")

    survey_completed = True
    survey_gated = False
    final_grade_locked = False
    lock_reason_code: Optional[str] = None
    lock_reason_codes: List[str] = []
    missing_requirements: List[Dict[str, Any]] = []
    approved_under_ack_bypass = False
    ack_signed = True
    if apply_survey_gate:
        survey_completed = _is_survey_completed(student_id, cid)
        gate: Optional[Dict[str, Any]] = None
        try:
            import syllabus_workflow as _sw

            gate_fn = getattr(_sw, "evaluate_student_final_grade_gate", None)
            if callable(gate_fn):
                gate = gate_fn(doc, student_id, survey_completed)
        except Exception as exc:
            logger.debug(
                "evaluate_student_final_grade_gate failed for %s/%s: %s",
                cid,
                student_id,
                exc,
            )

        if isinstance(gate, dict):
            approved_under_ack_bypass = bool(gate.get("approved_under_ack_bypass"))
            ack_signed = bool(gate.get("ack_signed", True))
            missing_requirements = list(gate.get("missing_requirements") or [])
            lock_reason_codes = list(gate.get("lock_reason_codes") or [])
            lock_reason_code = gate.get("lock_reason_code")
            final_grade_locked = bool(gate.get("final_grade_locked"))
        else:
            if not survey_completed:
                final_grade_locked = True
                lock_reason_codes = ["COURSE_EXIT_SURVEY_REQUIRED"]
                lock_reason_code = "COURSE_EXIT_SURVEY_REQUIRED"
                missing_requirements = [
                    {
                        "id": "course_exit_survey",
                        "label": "Complete Course Exit Survey",
                        "completed": False,
                        "action_type": "exit_survey",
                    }
                ]

        if final_grade_locked:
            survey_gated = True
            final_grade = None
            afg = None
            afg_rounded = None
            transmuted_grade = None
            need_survey = "COURSE_EXIT_SURVEY_REQUIRED" in lock_reason_codes
            need_ack = "BYPASS_ACK_SIGNATURE_REQUIRED" in lock_reason_codes
            if need_survey and need_ack:
                remarks = "Survey & FM-USeP-MID-07 Required"
            elif need_ack:
                remarks = "FM-USeP-MID-07 Signature Required"
            else:
                remarks = "Survey Required"

    return {
        "course_id": cid,
        "course_code": course_code,
        "course_title": course_title,
        "units": round(float(units), 1),
        "section": section,
        "instructor": instructor,
        "program_code": program_code,
        "academic_year": academic_year,
        "semester": semester,
        "midterm_grade": midterm_grade,
        "final_grade": final_grade,
        "afg": afg,
        "afg_rounded": afg_rounded,
        "transmuted_grade": transmuted_grade,
        "remarks": remarks,
        "outcome_category": outcome_cat,
        "record_status": record_status,
        "is_finalized": is_finalized,
        "survey_completed": survey_completed,
        "survey_gated": survey_gated,
        "final_grade_locked": final_grade_locked,
        "lock_reason_code": lock_reason_code,
        "lock_reason_codes": lock_reason_codes,
        "missing_requirements": missing_requirements,
        "approved_under_ack_bypass": approved_under_ack_bypass,
        "ack_signed": ack_signed,
        "clo_performance": clo_perf,
        "source": "class_record",
        "source_label": "Class Record",
        "is_manual": False,
        "editable": False,
        "entry_id": None,
        "notes": "",
        "source_institution": "",
        "verification_status": "Class Record",
    }


def _build_manual_enrollment_dict(
    entry: Dict[str, Any],
    can_edit: bool = False,
) -> Dict[str, Any]:
    """Converts a persisted `student_manual_grades` overlay record into the exact TOR enrollment schema."""
    entry_id = str(entry.get("entry_id") or "").strip()
    t_grade_raw = entry.get("transmuted_grade")
    try:
        transmuted_grade = _normalize_manual_grade(t_grade_raw)
        outcome_cat, remarks = _derive_manual_outcome(transmuted_grade)
    except ValueError:
        transmuted_grade = str(t_grade_raw or "").strip().upper()
        if transmuted_grade == "INC":
            outcome_cat, remarks = "incomplete", "INC"
        elif transmuted_grade == "DRP":
            outcome_cat, remarks = "dropped", "DRP"
        elif transmuted_grade == "5.00":
            outcome_cat, remarks = "failed", "Failed"
        else:
            outcome_cat, remarks = "passed", str(entry.get("remarks") or "Passed")

    try:
        units = round(float(entry.get("units") or 0.0), 1)
    except (TypeError, ValueError):
        units = 0.0

    afg_val = entry.get("afg")
    if afg_val is not None and afg_val != "":
        try:
            afg_float: Optional[float] = float(afg_val)
        except (TypeError, ValueError):
            afg_float = None
    else:
        afg_float = None

    afg_r_val = entry.get("afg_rounded")
    if afg_r_val is not None and afg_r_val != "":
        try:
            afg_rounded: Optional[int] = int(round(float(afg_r_val)))
        except (TypeError, ValueError):
            afg_rounded = None
    elif afg_float is not None:
        afg_rounded = models.round_afg_half_up(afg_float)
    else:
        afg_rounded = None

    ver_status = str(entry.get("verification_status") or "Faculty Encoded").strip()
    if ver_status not in ALLOWED_VERIFICATION_STATUSES:
        ver_status = "Faculty Encoded"

    source_mode = str(entry.get("source_mode") or "External").strip() or "External"
    prog_raw = str(entry.get("program_code") or "").strip()
    prog_code = cdio_iga_engine.normalize_program_bs(prog_raw) if prog_raw else "BSEE"
    ay_norm = semestral_program_report._normalize_academic_year(str(entry.get("academic_year") or "")) or str(entry.get("academic_year") or "").strip()
    sem_norm = semestral_program_report._normalize_semester(str(entry.get("semester") or "")) or str(entry.get("semester") or "").strip()

    enc_user = str(entry.get("encoded_by_username") or "").strip()
    enc_name = str(entry.get("encoded_by_name") or enc_user or "").strip()
    enc_role = str(entry.get("encoded_by_role") or "").strip()
    encoded_by = {
        "username": enc_user,
        "full_name": enc_name,
        "role": enc_role,
    }

    upd_user = str(entry.get("updated_by_username") or "").strip()
    updated_by: Optional[Dict[str, str]] = None
    if upd_user:
        updated_by = {
            "username": upd_user,
            "full_name": str(entry.get("updated_by_name") or upd_user).strip(),
            "role": str(entry.get("updated_by_role") or "").strip(),
        }

    return {
        "source": "manual_external",
        "source_label": "Manual Entry",
        "is_manual": True,
        "editable": bool(can_edit),
        "entry_id": entry_id,
        "course_id": entry_id,
        "course_code": str(entry.get("course_code") or "").strip(),
        "course_title": str(entry.get("course_title") or "").strip(),
        "units": units,
        "section": source_mode,
        "source_mode": source_mode,
        "source_institution": str(entry.get("source_institution") or "").strip(),
        "instructor": str(entry.get("instructor_name") or "").strip(),
        "program_code": prog_code,
        "academic_year": ay_norm,
        "semester": sem_norm,
        "prescribed_year_level": str(entry.get("prescribed_year_level") or "").strip(),
        "prescribed_semester": str(entry.get("prescribed_semester") or "").strip(),
        "midterm_grade": None,
        "final_grade": None,
        "afg": afg_float,
        "afg_rounded": afg_rounded,
        "transmuted_grade": transmuted_grade,
        "remarks": remarks,
        "outcome_category": outcome_cat,
        "notes": str(entry.get("notes") or "").strip(),
        "verification_status": ver_status,
        "record_status": ver_status,
        "is_finalized": (ver_status == "Verified"),
        "survey_completed": True,
        "survey_gated": False,
        "encoded_by": encoded_by,
        "encoded_at_pst": str(entry.get("encoded_at_pst") or "").strip(),
        "updated_by": updated_by,
        "updated_at_pst": str(entry.get("updated_at_pst") or "").strip() or None,
        "clo_performance": {
            "has_clo_mapping": False,
            "clos": [],
            "met_count": 0,
            "total_clos": 0,
            "avg_score_pct": None,
            "summary_label": "External / Manual Grade (No CLO breakdown)",
            "fallback_message": "External / Manual Grade (No CLO breakdown)",
        },
    }


def _try_numeric_grade(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    s = str(val).strip().upper()
    if not s or s in ("INC", "DRP", "UW", "N/A", "NONE", "SURVEY REQUIRED"):
        return None
    try:
        num = float(s)
    except (TypeError, ValueError):
        return None
    if 1.0 <= num <= 5.0:
        return num
    return None


def _build_prior_term_comparison(
    prev_term: Dict[str, Any],
    curr_term: Dict[str, Any],
) -> Dict[str, Any]:
    standing_prev = str(prev_term.get("standing") or "Regular")
    standing_curr = str(curr_term.get("standing") or "Regular")
    if standing_prev == standing_curr:
        standing_transition = f"{standing_curr} (Unchanged)"
    elif standing_prev == "Irregular" and standing_curr == "Regular":
        standing_transition = "Irregular \u2192 Regular [Restored]"
    else:
        standing_transition = f"{standing_prev} \u2192 {standing_curr}"

    del_prev = str(prev_term.get("delinquency_tier") or "Good Standing")
    del_curr = str(curr_term.get("delinquency_tier") or "Good Standing")
    sev_prev = DELINQUENCY_SEVERITY.get(del_prev, 0)
    sev_curr = DELINQUENCY_SEVERITY.get(del_curr, 0)
    if sev_curr < sev_prev:
        del_direction = "improved"
        del_transition = f"{del_prev} \u2192 {del_curr} [Improved]"
    elif sev_curr > sev_prev:
        del_direction = "escalated"
        del_transition = f"{del_prev} \u2192 {del_curr} [Escalated]"
    else:
        del_direction = "unchanged"
        del_transition = f"{del_curr} (Unchanged)"

    gwa_prev = prev_term.get("term_gwa")
    gwa_curr = curr_term.get("term_gwa")
    gwa_delta: Optional[float] = None
    if gwa_prev is not None and gwa_curr is not None:
        gwa_delta = round(float(gwa_prev) - float(gwa_curr), 2)
        if gwa_delta > 0:
            gwa_trend_label = f"{gwa_prev:.2f} \u2192 {gwa_curr:.2f} (\u25b2 improved by {gwa_delta:.2f})"
        elif gwa_delta < 0:
            gwa_trend_label = f"{gwa_prev:.2f} \u2192 {gwa_curr:.2f} (\u25bc declined by {abs(gwa_delta):.2f})"
        else:
            gwa_trend_label = f"{gwa_prev:.2f} \u2192 {gwa_curr:.2f} (unchanged)"
    else:
        gwa_trend_label = "N/A"

    return {
        "standing_prev": standing_prev,
        "standing_curr": standing_curr,
        "standing_transition": standing_transition,
        "delinquency_prev": del_prev,
        "delinquency_curr": del_curr,
        "delinquency_transition": del_transition,
        "delinquency_direction": del_direction,
        "gwa_prev": gwa_prev,
        "gwa_curr": gwa_curr,
        "gwa_delta": gwa_delta,
        "gwa_trend_label": gwa_trend_label,
    }


def _evaluate_student_tor(
    student_id: str,
    profile: Optional[Dict[str, Any]],
    roster_entry: Dict[str, Any],
    enrollments: List[Dict[str, Any]],
    policy: Dict[str, Any],
    graph_cache: Dict[str, Optional[Dict[str, Any]]],
    apply_survey_gate: bool = False,
    offered_canon_codes: Optional[Set[str]] = None,
    loa_records: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    student_name = _format_student_name(roster_entry, profile, student_id)
    program_code = _infer_student_program(profile, enrollments)
    latest_section = enrollments[-1].get("section", "") if enrollments else ""
    year_level = _extract_year_level_label(
        (profile or {}).get("program_year") or roster_entry.get("program_year"),
        latest_section,
        explicit_year_level=(profile or {}).get("year_level") or roster_entry.get("year_level") or "",
    )
    email = str((profile or {}).get("email") or roster_entry.get("email") or f"{student_id.lower()}@usep.edu.ph").strip()

    graph = _load_curriculum_graph_safe(program_code, graph_cache)
    required_units = _compute_curriculum_required_units(graph)

    # Split active vs revoked LOA records (normalized & chronologically sorted)
    normalized_loas = [
        _normalize_loa_record_shape(r)
        for r in (loa_records or [])
        if isinstance(r, dict)
    ]
    normalized_loas.sort(key=_loa_sort_key)
    active_loas = [r for r in normalized_loas if not r.get("is_revoked")]
    revoked_loas = [r for r in normalized_loas if r.get("is_revoked")]

    loa_by_term_key: Dict[Tuple[int, int, str], Tuple[Dict[str, Any], Dict[str, Any]]] = {}
    for rec in active_loas:
        for ct in (rec.get("covered_terms") or []):
            c_ay = str(ct.get("academic_year") or "").strip()
            c_sem = str(ct.get("semester") or "").strip()
            if not c_ay or not c_sem:
                continue
            l_tk = _term_sort_key(c_ay, c_sem)
            if l_tk not in loa_by_term_key or str(rec.get("loa_status") or "") == "Approved LOA":
                loa_by_term_key[l_tk] = (rec, ct)

    # Group enrollments by term chronologically
    term_buckets: Dict[Tuple[int, int, str], List[Dict[str, Any]]] = defaultdict(list)
    for enr in enrollments:
        tk = _term_sort_key(enr["academic_year"], enr["semester"])
        term_buckets[tk].append(enr)

    ordered_keys = sorted(set(term_buckets.keys()) | set(loa_by_term_key.keys()))

    # Cumulative trackers
    passed_codes: Set[str] = set()
    active_failed_codes: Dict[str, str] = {}
    unresolved_inc_codes: Dict[str, str] = {}
    unrecovered_drp_codes: Dict[str, str] = {}
    failed_attempt_counts: Counter[str] = Counter()
    ever_passed_units_by_code: Dict[str, float] = {}

    cum_gwa_num = 0.0
    cum_gwa_den = 0.0
    cum_units_failed = 0.0
    cum_units_dropped = 0.0
    cum_units_inc = 0.0

    consecutive_warnings = 0
    consecutive_probations = 0
    consec_3_failed_terms = 0
    prev_tier = "Good Standing"

    alert_res_years = float(policy.get("residency_alert_years") or 5.0)

    terms_out: List[Dict[str, Any]] = []
    prev_active_term_obj: Optional[Dict[str, Any]] = None
    intervening_loas: List[Dict[str, Any]] = []
    active_enrolled_term_idx = 0

    for tk in ordered_keys:
        ay_start, sem_ord, term_key = tk

        # Pure LOA term slot (no active enrolled courses in this slot)
        if tk not in term_buckets:
            loa_rec, ct = loa_by_term_key[tk]
            ay = str(ct.get("academic_year") or loa_rec.get("academic_year") or "")
            sem = str(ct.get("semester") or loa_rec.get("semester") or "")
            term_label = f"{sem}, A.Y. {ay}"
            loa_status = str(loa_rec.get("loa_status") or "Approved LOA")
            is_approved_loa = (loa_status == "Approved LOA")
            counts_reg = (sem_ord in (0, 1)) and bool(ct.get("counts_toward_residency", True))
            is_excl = bool(is_approved_loa and counts_reg)
            current_carried_standing = (
                str(prev_active_term_obj.get("standing") or "Regular")
                if prev_active_term_obj is not None
                else "Regular"
            )
            excl_note = "excluded from residency" if is_excl else "residency not deducted"
            if prev_active_term_obj is not None:
                loa_basis = (
                    f"{loa_status} \u2014 {term_label} ({excl_note}). "
                    f"Prior active term ({prev_active_term_obj['term_label']}) standing preserved: {prev_tier}."
                )
            else:
                loa_basis = f"{loa_status} \u2014 {term_label} ({excl_note}). Prior standing: {prev_tier}."

            loa_term_obj: Dict[str, Any] = {
                "term_key": term_key,
                "term_label": term_label,
                "academic_year": ay,
                "semester": sem,
                "enrollments": [],
                "is_loa_term": True,
                "loa_record": loa_rec,
                "loa_status": loa_status,
                "loa_duration_label": _loa_duration_label(loa_rec),
                "is_loa_excluded_from_residency": is_excl,
                "units_enrolled": 0.0,
                "units_earned": 0.0,
                "units_failed": 0.0,
                "units_dropped": 0.0,
                "units_inc": 0.0,
                "pending_inc_courses": [],
                "graded_units": 0.0,
                "term_gwa": None,
                "failed_pct": 0.0,
                "passed_pct": 100.0,
                "failed_subjects_count": 0,
                "standing": current_carried_standing,
                "standing_reasons": [],
                "delinquency_tier": prev_tier,
                "delinquency_status": prev_tier,
                "delinquency_sub_bases": (
                    list(prev_active_term_obj.get("delinquency_sub_bases") or [])
                    if prev_active_term_obj is not None
                    else []
                ),
                "advisory_code": prev_active_term_obj.get("advisory_code") if prev_active_term_obj is not None else None,
                "advisory_label": prev_active_term_obj.get("advisory_label", "") if prev_active_term_obj is not None else "",
                "is_delinquent": (prev_tier != "Good Standing"),
                "delinquency_basis": loa_basis,
                "previous_term_comparison": None,
            }
            terms_out.append(loa_term_obj)
            intervening_loas.append(loa_rec)
            # Do NOT overwrite prev_active_term_obj, prev_tier, or consecutive counters
            continue

        t_enrs = sorted(term_buckets[tk], key=lambda x: str(x.get("course_code") or ""))
        ay = t_enrs[0]["academic_year"]
        sem = t_enrs[0]["semester"]
        term_label = f"{sem}, A.Y. {ay}"
        term_idx = active_enrolled_term_idx

        units_enrolled = 0.0
        units_earned = 0.0
        units_failed = 0.0
        units_dropped = 0.0
        units_inc = 0.0
        units_survey_gated = 0.0
        failed_subjects_count = 0
        pending_inc_courses: List[str] = []
        term_gwa_num = 0.0
        term_gwa_den = 0.0
        term_enrolled_canon_codes: Set[str] = set()

        for enr in t_enrs:
            u = float(enr.get("units") or 0.0)
            units_enrolled += u
            canon = _resolve_canonical_code(enr.get("course_code") or "", graph)
            if canon:
                term_enrolled_canon_codes.add(canon)

            if enr.get("survey_gated"):
                units_survey_gated += u
                continue

            outcome = enr.get("outcome_category")
            t_grade = enr.get("transmuted_grade")
            num_grade = _try_numeric_grade(t_grade)

            if outcome == "passed":
                units_earned += u
                if canon:
                    passed_codes.add(canon)
                    ever_passed_units_by_code[canon] = max(ever_passed_units_by_code.get(canon, 0.0), u)
                    active_failed_codes.pop(canon, None)
                    unresolved_inc_codes.pop(canon, None)
                    unrecovered_drp_codes.pop(canon, None)
            elif outcome == "incomplete":
                units_inc += u
                cum_units_inc += u
                code_lbl = canon or enr.get("course_code") or ""
                if code_lbl:
                    pending_inc_courses.append(code_lbl)
                    unresolved_inc_codes[code_lbl] = term_label
            elif outcome == "dropped":
                units_dropped += u
                cum_units_dropped += u
                code_lbl = canon or enr.get("course_code") or ""
                if code_lbl and code_lbl not in passed_codes:
                    unrecovered_drp_codes[code_lbl] = term_label
            else:
                # failed
                units_failed += u
                cum_units_failed += u
                failed_subjects_count += 1
                code_lbl = canon or enr.get("course_code") or ""
                if code_lbl:
                    active_failed_codes[code_lbl] = term_label
                    failed_attempt_counts[code_lbl] += 1

            # Term & cumulative GWA exclude INC, DRP, UW, and survey-gated
            if outcome not in ("incomplete", "dropped") and num_grade is not None and u > 0:
                term_gwa_num += num_grade * u
                term_gwa_den += u
                cum_gwa_num += num_grade * u
                cum_gwa_den += u

        term_gwa = round(term_gwa_num / term_gwa_den, 2) if term_gwa_den > 0 else None
        non_drp_units = max(0.0, units_enrolled - units_dropped - units_survey_gated)
        passed_pct = round((units_earned / non_drp_units) * 100.0, 2) if non_drp_units > 0 else 100.0
        failed_pct = round((units_failed / non_drp_units) * 100.0, 2) if non_drp_units > 0 else 0.0

        # Standing determination (Regular vs Irregular)
        standing_reasons: List[str] = []
        for fc in sorted(active_failed_codes.keys()):
            standing_reasons.append(f"Failed {fc} (5.00)")
        for ic in sorted(unresolved_inc_codes.keys()):
            standing_reasons.append(f"Unresolved INC in {ic}")
        for dc in sorted(unrecovered_drp_codes.keys()):
            standing_reasons.append(f"Dropped {dc} (DRP)")

        # Blocked downstream prerequisites in curriculum graph
        if graph:
            postreq_map = graph.get("postreq_map") or {}
            blocked_seen: Set[str] = set()
            blocking_sources = set(active_failed_codes.keys()) | set(unresolved_inc_codes.keys()) | set(unrecovered_drp_codes.keys())
            for src_code in sorted(blocking_sources):
                for nxt_code in (postreq_map.get(src_code) or []):
                    if nxt_code not in passed_codes and nxt_code not in blocked_seen:
                        blocked_seen.add(nxt_code)
                        standing_reasons.append(f"Delayed prerequisite for {nxt_code}")

            # Off-cycle / missing prior-term prescribed course (only check when >=2 terms recorded
            # and only flag courses actually present in the offered/tracked course catalog to avoid
            # false Irregular flags when earlier-year Class Records have not been uploaded yet).
            if term_idx >= 1 and term_enrolled_canon_codes and offered_canon_codes:
                rank_map = graph.get("course_term_rank") or {}
                enrolled_ranks = [rank_map[c] for c in term_enrolled_canon_codes if c in rank_map and rank_map[c] < 999]
                if enrolled_ranks:
                    max_rank = max(enrolled_ranks)
                    for c_code, c_rank in sorted(rank_map.items(), key=lambda x: (x[1], x[0])):
                        if (
                            c_rank < max_rank
                            and c_code in offered_canon_codes
                            and c_code not in passed_codes
                            and c_code not in term_enrolled_canon_codes
                        ):
                            if c_code not in active_failed_codes and c_code not in unresolved_inc_codes and c_code not in unrecovered_drp_codes:
                                reason = f"Missing prior-term course {c_code}"
                                if reason not in standing_reasons:
                                    standing_reasons.append(reason)
                                    # Keep reason list concise while still flagging Irregular
                                    if len([r for r in standing_reasons if r.startswith("Missing prior-term")]) >= 3:
                                        break

        standing = "Irregular" if standing_reasons else "Regular"

        # Official Notice of Scholastic Delinquency Policy evaluation
        w_pct = float(policy["warning_min_failed_pct"])
        w_units = float(policy["warning_min_failed_units"])
        p_pct = float(policy["probation_min_failed_pct"])
        p_consec_w = int(policy["probation_consecutive_warnings"])
        d_pct = float(policy["dismissal_min_failed_pct"])
        d_failed_subj = int(policy.get("dismissal_failed_subjects_per_term") or 3)
        d_consec_subj_terms = int(policy.get("dismissal_consecutive_failed_subj_terms") or 2)
        d_max_rep = int(policy["dismissal_max_subject_repeats"])
        d_consec_p = int(policy["dismissal_consecutive_probations"])

        if failed_subjects_count >= d_failed_subj:
            consec_3_failed_terms += 1
        else:
            consec_3_failed_terms = 0

        max_repeats_hit = [
            f"{code} ({cnt} failed attempts)"
            for code, cnt in sorted(failed_attempt_counts.items())
            if cnt >= d_max_rep
        ]

        del_reasons: List[str] = []
        delinquency_sub_bases: List[str] = []
        dismissed_sub_bases: List[str] = []

        # 1. Dismissed from the Academic Unit triggers
        if non_drp_units > 0 and failed_pct >= 100.0:
            dismissed_sub_bases.append("dismissed_100_pct")
            del_reasons.append("Failure in 100% of academic units enrolled in the last semester")
        elif non_drp_units > 0 and ((failed_pct > d_pct) if d_pct == 75.0 else (failed_pct >= d_pct)) and failed_pct < 100.0:
            dismissed_sub_bases.append("dismissed_gt_75_pct")
            del_reasons.append("Failure in more than 75% of the total number of academic units enrolled in the last semester")

        if consec_3_failed_terms >= d_consec_subj_terms:
            dismissed_sub_bases.append("dismissed_3_subjects_2_consec")
            del_reasons.append(f"Failure in {d_failed_subj} subjects for {d_consec_subj_terms} consecutive semesters")

        if prev_tier == "Probation" and non_drp_units > 0 and failed_pct > p_pct:
            dismissed_sub_bases.append("dismissed_after_probation")
            del_reasons.append(
                f"Failure in more than {p_pct:.0f}% of the total number of academic units enrolled in the last semester, after being on Probation."
            )

        if dismissed_sub_bases:
            delinquency_tier = "Dismissed from the Academic Unit"
            delinquency_sub_bases = list(dismissed_sub_bases)
            consecutive_warnings = 0
            consecutive_probations += 1
        else:
            # 2. Probation triggers
            prob_sub_bases: List[str] = []
            in_warn_band = (w_pct <= failed_pct <= p_pct)
            in_warn_units = (units_failed >= w_units and w_units > 0 and units_failed > 0)
            projected_consec_w = (consecutive_warnings + 1) if (in_warn_band or in_warn_units) else consecutive_warnings

            if (prev_tier == "Warning" and in_warn_band) or (consecutive_warnings >= p_consec_w) or (
                (in_warn_band or in_warn_units) and projected_consec_w >= p_consec_w and prev_tier == "Warning"
            ):
                prob_sub_bases.append("probation_after_warning")
                del_reasons.append(
                    f"Failure in {w_pct:.0f}%-{p_pct:.0f}% of the total number of academic units enrolled in the last semester after a Warning status."
                )

            if non_drp_units > 0 and (passed_pct < 50.0 or failed_pct > p_pct):
                prob_sub_bases.append("probation_passing_lt_50")
                del_reasons.append(
                    "Obtaining passing grades in less than 50% of the total number of academic units enrolled in the last semester."
                )

            if prob_sub_bases:
                delinquency_tier = "Probation"
                delinquency_sub_bases = list(prob_sub_bases)
                consecutive_warnings = 0
                consecutive_probations += 1
            elif in_warn_band or in_warn_units:
                # 3. Warning trigger
                delinquency_tier = "Warning"
                delinquency_sub_bases = ["warning_25_50"]
                del_reasons.append(
                    f"WARNING, due to failure in {w_pct:.0f}%-{p_pct:.0f}% of the total number of academic units enrolled in the last semester"
                )
                consecutive_warnings += 1
                consecutive_probations = 0
            else:
                # 4. Good Standing
                delinquency_tier = "Good Standing"
                delinquency_sub_bases = []
                consecutive_warnings = 0
                consecutive_probations = 0

        # Preserve Handbook repeat-limit & consecutive-probation escalation rules
        if max_repeats_hit:
            delinquency_tier = "Dismissed from the Academic Unit"
            del_reasons.append(f"repeat limit reached: {', '.join(max_repeats_hit)}")
            if not any(sb.startswith("dismissed_") for sb in delinquency_sub_bases):
                delinquency_sub_bases = ["dismissed_after_probation"]
        if consecutive_probations >= d_consec_p:
            delinquency_tier = "Dismissed from the Academic Unit"
            del_reasons.append(f"{consecutive_probations} consecutive probations >= {d_consec_p}")
            if not any(sb.startswith("dismissed_") for sb in delinquency_sub_bases):
                delinquency_sub_bases = ["dismissed_after_probation"]

        # Map advisory action code & official notice label
        if delinquency_tier == "Warning":
            advisory_code: Optional[str] = "normal_load"
            advisory_label = "Carry a normal academic load for the current semester."
        elif delinquency_tier == "Probation":
            advisory_code = "limited_75_load"
            advisory_label = "Carry only a limited load of not more than 75% of the regular load for the current semester."
        elif delinquency_tier == "Dismissed from the Academic Unit":
            advisory_code = "report_ugto"
            advisory_label = "Report to the University Guidance and Testing Office (UGTO) for evaluation to qualify for another field of study."
        else:
            advisory_code = None
            advisory_label = ""

        if del_reasons:
            basis_detail = "; ".join(del_reasons)
            delinquency_basis = (
                f"Failed {units_failed:.1f} of {non_drp_units:.1f} units ({failed_pct:.1f}%) "
                f"in {term_label} ({basis_detail}) \u2192 {delinquency_tier} under current policy rules."
            )
        else:
            delinquency_basis = (
                f"Failed {units_failed:.1f} of {non_drp_units:.1f} units ({failed_pct:.1f}%) "
                f"in {term_label} \u2192 {delinquency_tier} under current policy rules."
            )

        cmp_obj = (
            _build_prior_term_comparison(prev_active_term_obj, {
                "standing": standing,
                "delinquency_tier": delinquency_tier,
                "term_gwa": term_gwa,
            })
            if prev_active_term_obj is not None
            else None
        )
        follow_loa = bool(intervening_loas)
        follow_loa_lbl = _following_loa_label(intervening_loas) if follow_loa else ""
        if follow_loa and cmp_obj is not None:
            cmp_obj["following_loa"] = True
            cmp_obj["following_loa_label"] = follow_loa_lbl

        overlap_pair = loa_by_term_key.get(tk)

        term_obj: Dict[str, Any] = {
            "term_key": term_key,
            "term_label": term_label,
            "academic_year": ay,
            "semester": sem,
            "enrollments": t_enrs,
            "is_loa_term": False,
            "units_enrolled": round(units_enrolled, 1),
            "units_earned": round(units_earned, 1),
            "units_failed": round(units_failed, 1),
            "units_dropped": round(units_dropped, 1),
            "units_inc": round(units_inc, 1),
            "pending_inc_courses": pending_inc_courses,
            "graded_units": round(term_gwa_den, 1),
            "term_gwa": term_gwa,
            "failed_pct": failed_pct,
            "passed_pct": passed_pct,
            "failed_subjects_count": failed_subjects_count,
            "standing": standing,
            "standing_reasons": standing_reasons,
            "delinquency_tier": delinquency_tier,
            "delinquency_status": delinquency_tier,
            "delinquency_sub_bases": list(delinquency_sub_bases),
            "advisory_code": advisory_code,
            "advisory_label": advisory_label,
            "is_delinquent": (delinquency_tier != "Good Standing"),
            "delinquency_basis": delinquency_basis,
            "previous_term_comparison": cmp_obj,
        }
        if follow_loa:
            term_obj["following_loa"] = True
            term_obj["following_loa_label"] = follow_loa_lbl
            intervening_loas = []
        if overlap_pair is not None:
            ov_rec, _ov_ct = overlap_pair
            term_obj["loa_record"] = ov_rec
            term_obj["loa_status"] = str(ov_rec.get("loa_status") or "Approved LOA")
            term_obj["has_loa_overlap_warning"] = True

        terms_out.append(term_obj)
        prev_active_term_obj = term_obj
        prev_tier = delinquency_tier
        active_enrolled_term_idx += 1

    # Cumulative summary
    if ever_passed_units_by_code:
        total_units_earned = round(sum(ever_passed_units_by_code.values()), 1)
    else:
        total_units_earned = round(sum(t["units_earned"] for t in terms_out), 1)

    cgwa = round(cum_gwa_num / cum_gwa_den, 2) if cum_gwa_den > 0 else None
    completion_pct = round(min(100.0, (total_units_earned / required_units) * 100.0), 1) if required_units > 0 else 0.0

    res_summary = compute_student_residency_summary(
        enrolled_term_keys=list(term_buckets.keys()),
        loa_records=active_loas,
        policy=policy,
    )
    residency_years = res_summary["counted_residency_years"]
    residency_year_num = res_summary["residency_year_num"]
    residency_label = res_summary["residency_label"]
    residency_alert = res_summary["residency_alert"]

    latest_term = terms_out[-1] if terms_out else None
    is_zero_grade_entry = (len(enrollments) == 0 and len(active_loas) == 0)
    max_res_years_val = float(policy.get("max_residency_years") or 6.0)
    is_on_approved_loa = bool(
        latest_term
        and latest_term.get("is_loa_term")
        and latest_term.get("loa_status") == "Approved LOA"
    )
    if is_zero_grade_entry:
        current_standing = "New / No Grades Yet"
        current_standing_reasons = []
        current_delinquency = "Good Standing"
        current_sub_bases = []
        current_advisory_code = None
        current_advisory_label = ""
        current_failed_subjects_count = 0
        current_passed_pct = 100.0
        current_delinquency_basis = "No graded terms recorded yet."
        cgwa = None
        total_units_earned = 0.0
        completion_pct = 0.0
        residency_years = 0.0
        res_summary["counted_residency_years"] = 0.0
        residency_alert = False
        residency_label = f"New Entry (0.0 / {max_res_years_val:.1f} yrs)"
    else:
        current_standing = latest_term["standing"] if latest_term else "Regular"
        current_standing_reasons = (
            list(prev_active_term_obj["standing_reasons"])
            if (is_on_approved_loa or (latest_term and latest_term.get("is_loa_term"))) and prev_active_term_obj is not None
            else (list(latest_term["standing_reasons"]) if latest_term else [])
        )
        current_delinquency = latest_term["delinquency_tier"] if latest_term else "Good Standing"
        current_sub_bases = list(latest_term["delinquency_sub_bases"]) if latest_term else []
        current_advisory_code = latest_term["advisory_code"] if latest_term else None
        current_advisory_label = latest_term["advisory_label"] if latest_term else ""
        current_failed_subjects_count = (
            int(prev_active_term_obj["failed_subjects_count"])
            if (latest_term and latest_term.get("is_loa_term") and prev_active_term_obj is not None)
            else (int(latest_term["failed_subjects_count"]) if latest_term else 0)
        )
        current_passed_pct = (
            float(prev_active_term_obj["passed_pct"])
            if (latest_term and latest_term.get("is_loa_term") and prev_active_term_obj is not None)
            else (float(latest_term["passed_pct"]) if latest_term else 100.0)
        )
        current_delinquency_basis = (
            latest_term["delinquency_basis"]
            if latest_term
            else "No enrolled terms recorded yet."
        )
        if residency_alert and current_delinquency == "Good Standing":
            current_delinquency_basis += f" Residency alert: {residency_label} (>= {alert_res_years:.1f} yrs)."

    prof_dict = profile if isinstance(profile, dict) else {}
    pa_info = student_store.derive_portal_access_status(prof_dict if prof_dict else None) if prof_dict else {
        "portal_access_enabled": True,
        "portal_access_status": "Active",
    }
    entry_ay = str(prof_dict.get("entry_academic_year") or roster_entry.get("entry_academic_year") or "").strip()
    entry_sem = str(prof_dict.get("entry_semester") or roster_entry.get("entry_semester") or "").strip()
    if entry_sem and entry_ay:
        entry_term = f"{entry_sem}, A.Y. {entry_ay}"
    else:
        entry_term = entry_sem or entry_ay or (terms_out[0]["term_label"] if terms_out else "")

    # Plan-of-Study handoff payload
    last_sem = latest_term["semester"] if latest_term else (entry_sem or "1st Semester")
    starting_year_num = min(4, max(1, residency_year_num))
    handoff = {
        "student_id": student_id,
        "student_name": student_name,
        "program_code": program_code,
        "completed_courses": sorted(passed_codes),
        "failed_courses": sorted(active_failed_codes.keys()),
        "starting_year": starting_year_num,
        "starting_semester": last_sem,
        "elapsed_years": res_summary["counted_residency_years"],
        "counted_residency_years": res_summary["counted_residency_years"],
        "calendar_span_years": res_summary["calendar_span_years"],
        "loa_excluded_semesters": res_summary["loa_excluded_semesters"],
        "loa_excluded_years": res_summary["loa_excluded_years"],
        "loa_terms": list(res_summary["approved_loa_terms"]),
    }

    manual_grades_count = sum(1 for e in enrollments if e.get("is_manual"))

    return {
        "student_id": student_id,
        "student_name": student_name,
        "first_name": str(prof_dict.get("first_name") or roster_entry.get("first_name") or "").strip(),
        "last_name": str(prof_dict.get("last_name") or roster_entry.get("last_name") or "").strip(),
        "middle_name": str(prof_dict.get("middle_name") or roster_entry.get("middle_name") or "").strip(),
        "suffix": str(prof_dict.get("suffix") or roster_entry.get("suffix") or "").strip(),
        "email": email,
        "program_code": program_code,
        "year_level": year_level,
        "entry_academic_year": entry_ay,
        "entry_semester": entry_sem,
        "entry_term": entry_term,
        "curriculum_version": str(prof_dict.get("curriculum_version") or "").strip(),
        "source": str(prof_dict.get("source") or "").strip(),
        "created_at_pst": str(prof_dict.get("created_at_pst") or "").strip(),
        "created_by": prof_dict.get("created_by"),
        "portal_access_enabled": pa_info["portal_access_enabled"],
        "portal_access_status": pa_info["portal_access_status"],
        "is_self_view": bool(apply_survey_gate),
        "manual_grades_count": manual_grades_count,
        "standing": current_standing,
        "current_standing": current_standing,
        "standing_reasons": current_standing_reasons,
        "delinquency_tier": current_delinquency,
        "delinquency_status": current_delinquency,
        "current_delinquency": current_delinquency,
        "current_delinquency_status": current_delinquency,
        "delinquency_sub_bases": current_sub_bases,
        "advisory_code": current_advisory_code,
        "advisory_label": current_advisory_label,
        "is_delinquent": (False if is_zero_grade_entry else (current_delinquency != "Good Standing")),
        "failed_subjects_count": current_failed_subjects_count,
        "passed_pct": current_passed_pct,
        "delinquency_basis": current_delinquency_basis,
        "cgwa": cgwa,
        "total_units_earned": total_units_earned,
        "total_units_failed": round(cum_units_failed, 1),
        "total_units_dropped": round(cum_units_dropped, 1),
        "total_units_inc": round(cum_units_inc, 1),
        "curriculum_required_units": required_units,
        "completion_pct": completion_pct,
        "residency_years": residency_years,
        "counted_residency_years": res_summary["counted_residency_years"],
        "calendar_span_years": res_summary["calendar_span_years"],
        "loa_excluded_semesters": res_summary["loa_excluded_semesters"],
        "loa_excluded_years": res_summary["loa_excluded_years"],
        "pending_loa_semesters": res_summary["pending_loa_semesters"],
        "exceeds_loa_allowance": res_summary["exceeds_loa_allowance"],
        "loa_allowance_warning": res_summary["loa_allowance_warning"],
        "residency_label": residency_label,
        "residency_breakdown_label": res_summary["residency_breakdown_label"],
        "residency_alert": residency_alert,
        "is_on_approved_loa": is_on_approved_loa,
        "has_loa_history": bool(active_loas),
        "loa_records": active_loas,
        "revoked_loa_records": revoked_loas,
        "loa_records_count": len(active_loas),
        "policy": policy,
        "terms": terms_out,
        "completed_courses": sorted(passed_codes),
        "failed_courses": sorted(active_failed_codes.keys()),
        "unresolved_inc_courses": sorted(unresolved_inc_codes.keys()),
        "plan_of_study_handoff": handoff,
        "latest_academic_year": latest_term["academic_year"] if latest_term else "",
        "latest_semester": latest_term["semester"] if latest_term else "",
        "latest_previous_term_comparison": (
            prev_active_term_obj["previous_term_comparison"]
            if prev_active_term_obj is not None
            else None
        ),
        "generated_at_pst": time_utils.format_pst(time_utils.now_manila()),
    }


def _collect_student_enrollments_from_courses(
    courses: List[Dict[str, Any]],
    apply_survey_gate: bool = False,
    target_student_id: Optional[str] = None,
) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, Dict[str, Any]]]:
    """
    Collects per-student enrollment dicts and first-seen roster entries from the given courses.
    Strictly read-only.
    """
    norm_target = student_store.normalize_student_id(target_student_id) if target_student_id else None
    enr_by_sid: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    roster_by_sid: Dict[str, Dict[str, Any]] = {}

    for doc in courses:
        if not isinstance(doc, dict):
            continue
        bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
        roster = bp.get("students") if isinstance(bp.get("students"), list) else []
        for st in roster:
            if not isinstance(st, dict):
                continue
            sid = student_store.normalize_student_id(str(st.get("student_id") or ""))
            if not sid:
                continue
            if norm_target and sid.lower() != norm_target.lower():
                continue
            if sid not in roster_by_sid:
                roster_by_sid[sid] = st
            enr = _build_enrollment_dict(st, doc, student_id=sid, apply_survey_gate=apply_survey_gate)
            enr_by_sid[sid].append(enr)

    return enr_by_sid, roster_by_sid


def _merge_manual_grades_into_map(
    enr_by_sid: Dict[str, List[Dict[str, Any]]],
    roster_by_sid: Dict[str, Dict[str, Any]],
    profiles: Dict[str, Dict[str, Any]],
    manual_entries: List[Dict[str, Any]],
    can_edit: bool = False,
    allow_new_students_for_scope: Optional[str] = None,
    allowed_programs: Optional[List[str]] = None,
) -> None:
    """
    Merges manual/external grade overlay entries into `enr_by_sid` in place.
    Respects RBAC scope when deciding whether manual-only entries for students with zero
    Class Records should appear in the directory.
    """
    if not manual_entries:
        return

    existing_key_by_low: Dict[str, str] = {k.lower(): k for k in enr_by_sid}
    profiles_key_by_low: Dict[str, str] = {k.lower(): k for k in profiles}
    allowed_prog_set = {cdio_iga_engine.normalize_program_bs(p) for p in (allowed_programs or []) if p}

    for entry in manual_entries:
        norm_sid = student_store.normalize_student_id(str(entry.get("student_id") or ""))
        if not norm_sid:
            continue
        low_sid = norm_sid.lower()
        target_key = existing_key_by_low.get(low_sid)

        if target_key is None:
            if allow_new_students_for_scope is None:
                continue
            if allow_new_students_for_scope in ("program_head", "enrollment_adviser"):
                e_prog = cdio_iga_engine.normalize_program_bs(str(entry.get("program_code") or "")) if entry.get("program_code") else ""
                if not e_prog or e_prog not in allowed_prog_set:
                    continue
            prof_key = profiles_key_by_low.get(low_sid)
            if allow_new_students_for_scope != "student_self" and prof_key is None:
                continue
            target_key = prof_key or norm_sid
            existing_key_by_low[low_sid] = target_key
            if target_key not in roster_by_sid:
                prof = profiles.get(target_key) or {}
                roster_by_sid[target_key] = dict(prof) if isinstance(prof, dict) else {"student_id": target_key}

        enr_by_sid[target_key].append(_build_manual_enrollment_dict(entry, can_edit=can_edit))


# ---------------------------------------------------------------------------
# Curriculum Course Catalog & Manual Grade CRUD API
# ---------------------------------------------------------------------------

def get_curriculum_course_catalog(program_code: Optional[str] = None) -> Dict[str, Any]:
    """
    Returns deduplicated curriculum course options from `curriculum_flowchart.build_curriculum_graph`
    sorted by `(year_level, semester, course_code)`.
    """
    raw_prog = str(program_code or "").strip()
    is_all = (not raw_prog) or raw_prog.upper() in ("ALL", "*")

    if is_all:
        catalog_progs = [
            str(p.get("code") or "").strip()
            for p in (getattr(cdio_iga_engine, "PROGRAM_DISPLAY_CATALOG", []) or [])
            if str(p.get("code") or "").strip()
        ] or ["BSEE"]
        resp_prog = "ALL"
    else:
        norm_prog = cdio_iga_engine.normalize_program_bs(raw_prog) or "BSEE"
        catalog_progs = [norm_prog]
        resp_prog = norm_prog

    dedup_courses: Dict[str, Dict[str, Any]] = {}
    for p_code in catalog_progs:
        try:
            graph = curriculum_flowchart.build_curriculum_graph(p_code)
        except Exception as exc:
            logger.debug("Failed building curriculum catalog for %s: %s", p_code, exc)
            continue
        courses_map = (graph or {}).get("courses_by_code") or {}
        if not isinstance(courses_map, dict):
            continue
        for c_key, c_info in courses_map.items():
            if not isinstance(c_info, dict):
                continue
            code = str(c_info.get("code") or c_key or "").strip()
            if not code:
                continue
            canon = re.sub(r"\s+", " ", code.upper()).strip()
            if canon in dedup_courses:
                continue
            units_val = plan_of_study_engine._safe_float_units(c_info)
            if units_val <= 0:
                raw_u = c_info.get("units_numeric") or c_info.get("units")
                try:
                    units_val = float(raw_u) if raw_u is not None else 0.0
                except (TypeError, ValueError):
                    units_val = 0.0
            dedup_courses[canon] = {
                "course_code": code,
                "course_title": str(c_info.get("title") or "").strip(),
                "units": round(float(units_val), 1),
                "year_level": str(c_info.get("year_level") or "").strip(),
                "semester": str(c_info.get("semester") or "").strip(),
                "program_code": p_code,
            }

    sorted_courses = sorted(
        dedup_courses.values(),
        key=lambda c: (
            str(c.get("year_level") or ""),
            SEMESTER_ORDER_MAP.get(str(c.get("semester") or ""), 99),
            str(c.get("course_code") or ""),
        ),
    )
    return {
        "program_code": resp_prog,
        "courses": sorted_courses,
    }


def _compact_course_key(code: str, graph: Optional[Dict[str, Any]] = None) -> str:
    canon = _resolve_canonical_code(code, graph)
    return re.sub(r"[^A-Z0-9]+", "", str(canon or code or "").upper())


def _check_manual_grade_duplicate(
    student_id: str,
    course_code: str,
    academic_year: str,
    semester: str,
    class_record_enrollments: List[Dict[str, Any]],
    existing_manual_entries: List[Dict[str, Any]],
    graph: Optional[Dict[str, Any]] = None,
    exclude_entry_id: Optional[str] = None,
) -> None:
    """
    Prevents duplicate grades for the same `(student_id, canonical_course_code, normalized_ay, normalized_sem)`
    across BOTH live Class Records AND existing manual/external overlay entries.
    Retakes in a different academic year or semester are explicitly permitted.
    """
    target_key = _compact_course_key(course_code, graph)
    norm_ay = semestral_program_report._normalize_academic_year(academic_year)
    norm_sem = semestral_program_report._normalize_semester(semester)
    excl = str(exclude_entry_id or "").strip()

    for enr in class_record_enrollments:
        if enr.get("is_manual"):
            continue
        e_ay = semestral_program_report._normalize_academic_year(str(enr.get("academic_year") or ""))
        e_sem = semestral_program_report._normalize_semester(str(enr.get("semester") or ""))
        e_key = _compact_course_key(str(enr.get("course_code") or ""), graph)
        if e_key and e_key == target_key and e_ay == norm_ay and e_sem == norm_sem:
            raise DuplicateGradeError(
                f"Duplicate grade entry: {course_code} is already recorded for {student_id} "
                f"in {norm_sem}, A.Y. {norm_ay} (source: Class Record)."
            )

    for entry in existing_manual_entries:
        eid = str(entry.get("entry_id") or "").strip()
        if excl and eid == excl:
            continue
        e_ay = semestral_program_report._normalize_academic_year(str(entry.get("academic_year") or ""))
        e_sem = semestral_program_report._normalize_semester(str(entry.get("semester") or ""))
        e_key = _compact_course_key(str(entry.get("course_code") or ""), graph)
        if e_key and e_key == target_key and e_ay == norm_ay and e_sem == norm_sem:
            raise DuplicateGradeError(
                f"Duplicate grade entry: {course_code} is already recorded for {student_id} "
                f"in {norm_sem}, A.Y. {norm_ay} (source: Manual Entry)."
            )


def _validate_manual_grade_payload(
    payload: Dict[str, Any],
    default_program: str = "BSEE",
    existing_entry: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("Manual grade payload must be a JSON object.")

    def _pick(field: str, fallback: Any = "") -> Any:
        if field in payload:
            return payload.get(field)
        if existing_entry is not None and field in existing_entry:
            return existing_entry.get(field)
        return fallback

    course_code = str(_pick("course_code") or "").strip()
    if not course_code:
        raise ValueError("Field 'course_code' is required.")

    course_title = str(_pick("course_title") or "").strip()
    if not course_title:
        raise ValueError("Field 'course_title' is required.")

    units = _coerce_float(_pick("units"), "units")
    if units <= 0.0:
        raise ValueError("Field 'units' must be greater than 0.")
    units = round(units, 2)

    raw_ay = str(_pick("academic_year") or "").strip()
    norm_ay = semestral_program_report._normalize_academic_year(raw_ay)
    if not norm_ay or norm_ay.upper() == "ALL":
        raise ValueError("Field 'academic_year' is required (e.g., '2025-2026').")

    raw_sem = str(_pick("semester") or "").strip()
    norm_sem = semestral_program_report._normalize_semester(raw_sem)
    if not norm_sem or norm_sem.upper() == "ALL":
        raise ValueError("Field 'semester' is required (e.g., '1st Semester', '2nd Semester', 'Midyear Term').")

    transmuted_grade = _normalize_manual_grade(_pick("transmuted_grade"))
    outcome_cat, remarks = _derive_manual_outcome(transmuted_grade)

    # Optional numeric AFG & half-up rounding
    afg_val: Optional[float] = None
    raw_afg = _pick("afg", None)
    if raw_afg is not None and str(raw_afg).strip() != "":
        afg_val = _coerce_float(raw_afg, "afg")
        if afg_val < 0.0 or afg_val > 100.0:
            raise ValueError("Field 'afg' must be between 0 and 100.")
        afg_val = round(afg_val, 2)

    afg_rounded: Optional[int] = None
    raw_afg_r = payload.get("afg_rounded") if "afg_rounded" in payload else (
        existing_entry.get("afg_rounded") if (existing_entry is not None and "afg" not in payload) else None
    )
    if raw_afg_r is not None and str(raw_afg_r).strip() != "":
        afg_rounded = _coerce_int(raw_afg_r, "afg_rounded")
    elif afg_val is not None:
        afg_rounded = models.round_afg_half_up(afg_val)

    raw_mode = str(_pick("source_mode", "curriculum") or "curriculum").strip().lower()
    if raw_mode not in ALLOWED_SOURCE_MODES:
        raw_mode = "custom" if raw_mode in ("external", "transfer", "transferred", "elective") else "curriculum"

    raw_ver = str(_pick("verification_status", "Faculty Encoded") or "Faculty Encoded").strip()
    if raw_ver not in ALLOWED_VERIFICATION_STATUSES:
        raise ValueError(
            f"Invalid verification_status '{raw_ver}'. Allowed values: {', '.join(ALLOWED_VERIFICATION_STATUSES)}."
        )

    raw_prog = str(_pick("program_code", default_program) or default_program).strip()
    prog_code = cdio_iga_engine.normalize_program_bs(raw_prog) if raw_prog else default_program

    return {
        "course_code": course_code,
        "course_title": course_title,
        "units": units,
        "academic_year": norm_ay,
        "semester": norm_sem,
        "transmuted_grade": transmuted_grade,
        "afg": afg_val,
        "afg_rounded": afg_rounded,
        "source_mode": raw_mode,
        "program_code": prog_code,
        "prescribed_year_level": str(_pick("prescribed_year_level") or "").strip(),
        "prescribed_semester": str(_pick("prescribed_semester") or "").strip(),
        "source_institution": str(_pick("source_institution") or "").strip(),
        "instructor_name": str(_pick("instructor_name") or "").strip(),
        "remarks": remarks,
        "outcome_category": outcome_cat,
        "notes": str(_pick("notes") or "").strip(),
        "verification_status": raw_ver,
    }


def _profile_has_program_match(
    profile: Optional[Dict[str, Any]],
    allowed_programs: List[str],
) -> bool:
    if not isinstance(profile, dict):
        return False
    explicit_pc = str(profile.get("program_code") or "").strip()
    if explicit_pc:
        return _programs_match_any(explicit_pc, allowed_programs)
    py = str(profile.get("program_year") or "").strip()
    if not py:
        return False
    m = re.match(r"^\s*(BS[A-Za-z]+|EE|CE|ECE|ME|SE|ABE|GEOL|GEO|GE|MINE)\b", py, re.I)
    if not m:
        return False
    return _programs_match_any(m.group(1), allowed_programs)


def _assert_student_accessible_for_manual_grades(
    user: Dict[str, Any],
    student_id: str,
    courses_override: Optional[List[Dict[str, Any]]] = None,
    students_override: Optional[Dict[str, Dict[str, Any]]] = None,
    require_manage: bool = True,
) -> Tuple[Dict[str, Any], str, List[Dict[str, Any]], Dict[str, Dict[str, Any]], Dict[str, Any]]:
    all_courses = _load_all_courses_readonly(courses_override)
    scope_info = resolve_monitoring_scope(user, all_courses)
    if require_manage and not can_manage_manual_grades(user):
        raise PermissionError(
            "Forbidden: Only Enrollment Advisers, Program Heads, Associate Dean, Dean, or Admin can manage transcript records."
        )

    norm_sid = student_store.normalize_student_id(str(student_id or ""))
    if not norm_sid:
        raise KeyError("Student ID is required.")

    scoped_enrs, _scoped_rosters = _collect_student_enrollments_from_courses(
        scope_info["accessible_courses"],
        apply_survey_gate=False,
        target_student_id=norm_sid,
    )
    matched_sid = None
    for k in scoped_enrs:
        if k.lower() == norm_sid.lower():
            matched_sid = k
            break

    profiles = _load_all_students_readonly(students_override)
    profile_key = None
    for pk in profiles:
        if pk.lower() == norm_sid.lower():
            profile_key = pk
            break

    all_enrs_map, _ = _collect_student_enrollments_from_courses(
        all_courses, apply_survey_gate=False, target_student_id=norm_sid
    )
    if not matched_sid:
        if any(k.lower() == norm_sid.lower() for k in all_enrs_map):
            raise PermissionError(
                f"Forbidden: Student '{norm_sid}' is outside your assigned degree program scope."
            )
        if profile_key and scope_info["scope"] == "college":
            matched_sid = profile_key
        elif profile_key and scope_info["scope"] in ("program_head", "enrollment_adviser"):
            prof_cand = profiles.get(profile_key) or {}
            if _profile_has_program_match(prof_cand, scope_info.get("allowed_programs") or []):
                matched_sid = profile_key
            else:
                raise PermissionError(
                    f"Forbidden: Student '{norm_sid}' is outside your assigned degree program scope."
                )
        else:
            raise KeyError(f"Student '{norm_sid}' was not found.")

    dup_check_enrs = list(scoped_enrs.get(matched_sid, []))
    for k, v in all_enrs_map.items():
        if k.lower() == matched_sid.lower() and v is not scoped_enrs.get(matched_sid):
            seen_cids = {str(e.get("course_id") or "") for e in dup_check_enrs}
            for e in v:
                if str(e.get("course_id") or "") not in seen_cids:
                    dup_check_enrs.append(e)
            break

    profile = profiles.get(matched_sid) or (profiles.get(profile_key) if profile_key else None) or {}
    return scope_info, matched_sid, dup_check_enrs, profiles, profile


def _actor_audit_fields(user: Dict[str, Any]) -> Tuple[str, str, str]:
    username = str(user.get("username") or "").strip()
    full_name = str(user.get("full_name") or username).strip()
    role = str(user.get("role") or "").strip().lower()
    return username, full_name, role


def add_student_manual_grade(
    user: Dict[str, Any],
    student_id: str,
    payload: Dict[str, Any],
    courses_override: Optional[List[Dict[str, Any]]] = None,
    students_override: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Adds a non-destructive manual/external transcript grade overlay entry for `student_id`.
    Returns `{"entry": saved, "tor": updated_tor}`.
    """
    save_fn = getattr(db_persistence, "save_student_manual_grade_db", None)
    if not callable(save_fn):
        raise RuntimeError("Manual grades persistence is not available (save_student_manual_grade_db missing).")

    scope_info, matched_sid, cr_enrs, _profiles, profile = _assert_student_accessible_for_manual_grades(
        user, student_id, courses_override=courses_override, students_override=students_override
    )
    default_prog = _infer_student_program(profile, cr_enrs)
    validated = _validate_manual_grade_payload(payload, default_program=default_prog)

    if scope_info["scope"] in ("program_head", "enrollment_adviser") and not cr_enrs:
        allowed_set = {cdio_iga_engine.normalize_program_bs(p) for p in scope_info.get("allowed_programs") or []}
        if validated["program_code"] not in allowed_set:
            raise PermissionError(
                f"Forbidden: Program '{validated['program_code']}' is outside your assigned degree program scope."
            )

    graph_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    graph = _load_curriculum_graph_safe(validated["program_code"], graph_cache)
    existing_entries = _load_manual_grades_readonly(target_student_id=matched_sid)
    active_overrides = _load_transcript_overrides_readonly(target_student_id=matched_sid)
    active_cr_enrs, _removed = _filter_excluded_enrollments(cr_enrs, active_overrides, graph_cache)

    _check_manual_grade_duplicate(
        student_id=matched_sid,
        course_code=validated["course_code"],
        academic_year=validated["academic_year"],
        semester=validated["semester"],
        class_record_enrollments=active_cr_enrs,
        existing_manual_entries=existing_entries,
        graph=graph,
    )

    actor_user, actor_name, actor_role = _actor_audit_fields(user)
    now_pst = _pst_now_with_seconds()
    entry_id = f"mg_{uuid.uuid4().hex[:16]}"
    entry: Dict[str, Any] = {
        "entry_id": entry_id,
        "student_id": matched_sid,
        **validated,
        "encoded_by_username": actor_user,
        "encoded_by_name": actor_name,
        "encoded_by_role": actor_role,
        "encoded_at_pst": now_pst,
        "updated_by_username": None,
        "updated_by_name": None,
        "updated_by_role": None,
        "updated_at_pst": None,
    }
    saved = save_fn(entry) or entry
    updated_tor = get_student_tor_record(
        user,
        matched_sid,
        courses_override=courses_override,
        students_override=students_override,
    )
    return {"entry": saved, "tor": updated_tor}


def update_student_manual_grade(
    user: Dict[str, Any],
    student_id: str,
    entry_id: str,
    payload: Dict[str, Any],
    courses_override: Optional[List[Dict[str, Any]]] = None,
    students_override: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Updates an existing manual/external transcript grade overlay entry while preserving
    original `encoded_by_*` / `encoded_at_pst` audit fields.
    Returns `{"entry": saved, "tor": updated_tor}`.
    """
    get_fn = getattr(db_persistence, "get_student_manual_grade_db", None)
    save_fn = getattr(db_persistence, "save_student_manual_grade_db", None)
    if not callable(get_fn) or not callable(save_fn):
        raise RuntimeError("Manual grades persistence is not available.")

    scope_info, matched_sid, cr_enrs, _profiles, profile = _assert_student_accessible_for_manual_grades(
        user, student_id, courses_override=courses_override, students_override=students_override
    )
    clean_eid = str(entry_id or "").strip()
    if not clean_eid:
        raise KeyError("Entry ID is required.")

    existing = get_fn(clean_eid)
    if not isinstance(existing, dict):
        raise KeyError(f"Manual grade entry '{clean_eid}' was not found.")
    existing_sid = student_store.normalize_student_id(str(existing.get("student_id") or ""))
    if existing_sid.lower() != matched_sid.lower():
        raise KeyError(f"Manual grade entry '{clean_eid}' does not belong to student '{matched_sid}'.")

    default_prog = str(existing.get("program_code") or _infer_student_program(profile, cr_enrs))
    validated = _validate_manual_grade_payload(payload, default_program=default_prog, existing_entry=existing)

    if scope_info["scope"] in ("program_head", "enrollment_adviser") and not cr_enrs:
        allowed_set = {cdio_iga_engine.normalize_program_bs(p) for p in scope_info.get("allowed_programs") or []}
        if validated["program_code"] not in allowed_set:
            raise PermissionError(
                f"Forbidden: Program '{validated['program_code']}' is outside your assigned degree program scope."
            )

    graph_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    graph = _load_curriculum_graph_safe(validated["program_code"], graph_cache)
    existing_entries = _load_manual_grades_readonly(target_student_id=matched_sid)
    active_overrides = _load_transcript_overrides_readonly(target_student_id=matched_sid)
    active_cr_enrs, _removed = _filter_excluded_enrollments(cr_enrs, active_overrides, graph_cache)

    _check_manual_grade_duplicate(
        student_id=matched_sid,
        course_code=validated["course_code"],
        academic_year=validated["academic_year"],
        semester=validated["semester"],
        class_record_enrollments=active_cr_enrs,
        existing_manual_entries=existing_entries,
        graph=graph,
        exclude_entry_id=clean_eid,
    )

    actor_user, actor_name, actor_role = _actor_audit_fields(user)
    now_pst = _pst_now_with_seconds()
    updated_entry: Dict[str, Any] = {
        "entry_id": clean_eid,
        "student_id": matched_sid,
        **validated,
        "encoded_by_username": existing.get("encoded_by_username") or actor_user,
        "encoded_by_name": existing.get("encoded_by_name") or existing.get("encoded_by_username") or actor_name,
        "encoded_by_role": existing.get("encoded_by_role") or "",
        "encoded_at_pst": existing.get("encoded_at_pst") or now_pst,
        "updated_by_username": actor_user,
        "updated_by_name": actor_name,
        "updated_by_role": actor_role,
        "updated_at_pst": now_pst,
    }
    saved = save_fn(updated_entry) or updated_entry
    updated_tor = get_student_tor_record(
        user,
        matched_sid,
        courses_override=courses_override,
        students_override=students_override,
    )
    return {"entry": saved, "tor": updated_tor}


def delete_student_manual_grade(
    user: Dict[str, Any],
    student_id: str,
    entry_id: str,
    courses_override: Optional[List[Dict[str, Any]]] = None,
    students_override: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Deletes a manual/external transcript grade overlay entry belonging to `student_id`.
    Returns `{"deleted": True, "entry_id": entry_id, "tor": updated_tor}`.
    """
    get_fn = getattr(db_persistence, "get_student_manual_grade_db", None)
    del_fn = getattr(db_persistence, "delete_student_manual_grade_db", None)
    if not callable(get_fn) or not callable(del_fn):
        raise RuntimeError("Manual grades persistence is not available.")

    _scope_info, matched_sid, _cr_enrs, _profiles, _profile = _assert_student_accessible_for_manual_grades(
        user, student_id, courses_override=courses_override, students_override=students_override
    )
    clean_eid = str(entry_id or "").strip()
    if not clean_eid:
        raise KeyError("Entry ID is required.")

    existing = get_fn(clean_eid)
    if not isinstance(existing, dict):
        raise KeyError(f"Manual grade entry '{clean_eid}' was not found.")
    existing_sid = student_store.normalize_student_id(str(existing.get("student_id") or ""))
    if existing_sid.lower() != matched_sid.lower():
        raise KeyError(f"Manual grade entry '{clean_eid}' does not belong to student '{matched_sid}'.")

    del_fn(clean_eid)
    updated_tor = get_student_tor_record(
        user,
        matched_sid,
        courses_override=courses_override,
        students_override=students_override,
    )
    return {"deleted": True, "entry_id": clean_eid, "tor": updated_tor}


# ---------------------------------------------------------------------------
# Non-Destructive Class Record Course Exclusion & Restore API
# ---------------------------------------------------------------------------

def exclude_student_transcript_course(
    user: Dict[str, Any],
    student_id: str,
    payload: Dict[str, Any],
    courses_override: Optional[List[Dict[str, Any]]] = None,
    students_override: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Excludes a live Class Record course row from a student's unofficial TOR non-destructively
    by recording an `action="exclude"` row in `student_transcript_overrides`.
    Never alters live Class Records. Returns `{"override": saved, "tor": refreshed_tor}`.
    """
    save_fn = getattr(db_persistence, "save_student_transcript_override_db", None)
    if not callable(save_fn):
        raise RuntimeError(
            "Transcript overrides persistence is not available (save_student_transcript_override_db missing)."
        )

    _scope_info, matched_sid, cr_enrs, _profiles, _profile = _assert_student_accessible_for_manual_grades(
        user, student_id, courses_override=courses_override, students_override=students_override
    )
    if not isinstance(payload, dict):
        raise ValueError("Exclude course payload must be a JSON object.")

    req_cid = str(payload.get("course_id") or "").strip()
    req_code = str(payload.get("course_code") or "").strip()
    req_ay = semestral_program_report._normalize_academic_year(str(payload.get("academic_year") or "")) if payload.get("academic_year") else ""
    req_sem = semestral_program_report._normalize_semester(str(payload.get("semester") or "")) if payload.get("semester") else ""

    if not req_cid and not (req_code and req_ay and req_sem):
        raise ValueError(
            "Provide either 'course_id' or ('course_code', 'academic_year', 'semester') to remove a course."
        )

    graph_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    target_enr: Optional[Dict[str, Any]] = None
    for enr in cr_enrs:
        if enr.get("is_manual"):
            continue
        enr_cid = str(enr.get("course_id") or "").strip()
        if req_cid and enr_cid == req_cid:
            target_enr = enr
            break
        if not req_cid and req_code:
            graph = _load_curriculum_graph_safe(str(enr.get("program_code") or "BSEE"), graph_cache)
            e_key = _compact_course_key(str(enr.get("course_code") or ""), graph)
            t_key = _compact_course_key(req_code, graph)
            e_ay = semestral_program_report._normalize_academic_year(str(enr.get("academic_year") or ""))
            e_sem = semestral_program_report._normalize_semester(str(enr.get("semester") or ""))
            if e_key and e_key == t_key and e_ay == req_ay and e_sem == req_sem:
                target_enr = enr
                break

    if target_enr is None:
        raise KeyError("Target Class Record course was not found in this student's enrollments.")

    existing_overrides = _load_transcript_overrides_readonly(target_student_id=matched_sid)
    target_graph = _load_curriculum_graph_safe(str(target_enr.get("program_code") or "BSEE"), graph_cache)
    for ov in existing_overrides:
        if _override_matches_enrollment(ov, target_enr, graph=target_graph):
            raise ValueError(
                f"Course '{target_enr.get('course_code')}' in {target_enr.get('semester')}, "
                f"A.Y. {target_enr.get('academic_year')} is already excluded from the transcript."
            )

    actor_user, actor_name, actor_role = _actor_audit_fields(user)
    override_doc: Dict[str, Any] = {
        "override_id": f"ov_{uuid.uuid4().hex[:16]}",
        "student_id": matched_sid,
        "action": "exclude",
        "course_id": str(target_enr.get("course_id") or "").strip(),
        "course_code": str(target_enr.get("course_code") or "").strip(),
        "course_title": str(target_enr.get("course_title") or "").strip(),
        "units": round(float(target_enr.get("units") or 0.0), 1),
        "academic_year": str(target_enr.get("academic_year") or "").strip(),
        "semester": str(target_enr.get("semester") or "").strip(),
        "section": str(target_enr.get("section") or "").strip(),
        "transmuted_grade": str(target_enr.get("transmuted_grade") or "").strip(),
        "reason": str(payload.get("reason") or "").strip(),
        "removed_by_username": actor_user,
        "removed_by_name": actor_name,
        "removed_by_role": actor_role,
        "removed_at_pst": _pst_now_with_seconds(),
    }
    saved = save_fn(override_doc) or override_doc
    refreshed_tor = get_student_tor_record(
        user,
        matched_sid,
        courses_override=courses_override,
        students_override=students_override,
    )
    return {"override": saved, "tor": refreshed_tor}


def restore_student_transcript_course(
    user: Dict[str, Any],
    student_id: str,
    override_id: str,
    courses_override: Optional[List[Dict[str, Any]]] = None,
    students_override: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Restores a previously excluded Class Record course back into a student's unofficial TOR
    by deleting its `student_transcript_overrides` record.
    Returns `{"restored": True, "override_id": override_id, "tor": refreshed_tor}`.
    """
    get_fn = getattr(db_persistence, "get_student_transcript_override_db", None)
    del_fn = getattr(db_persistence, "delete_student_transcript_override_db", None)
    if not callable(get_fn) or not callable(del_fn):
        raise RuntimeError("Transcript overrides persistence is not available.")

    _scope_info, matched_sid, _cr_enrs, _profiles, _profile = _assert_student_accessible_for_manual_grades(
        user, student_id, courses_override=courses_override, students_override=students_override
    )
    clean_oid = str(override_id or "").strip()
    if not clean_oid:
        raise KeyError("Override ID is required.")

    existing = get_fn(clean_oid)
    if not isinstance(existing, dict):
        raise KeyError(f"Transcript override '{clean_oid}' was not found.")
    existing_sid = student_store.normalize_student_id(str(existing.get("student_id") or ""))
    if existing_sid.lower() != matched_sid.lower():
        raise KeyError(f"Transcript override '{clean_oid}' does not belong to student '{matched_sid}'.")

    del_fn(clean_oid)
    refreshed_tor = get_student_tor_record(
        user,
        matched_sid,
        courses_override=courses_override,
        students_override=students_override,
    )
    return {"restored": True, "override_id": clean_oid, "tor": refreshed_tor}


# ---------------------------------------------------------------------------
# Leave of Absence (LOA) RBAC-Enforced CRUD & Attachment API
# ---------------------------------------------------------------------------

def _normalize_attachment_arg(attachment: Any) -> Optional[Tuple[str, str, bytes]]:
    if attachment is None:
        return None
    if isinstance(attachment, dict):
        filename = str(attachment.get("filename") or "").strip()
        mimetype = str(attachment.get("mimetype") or attachment.get("content_type") or "").strip()
        raw = attachment.get("bytes")
        if raw is None:
            raw = attachment.get("raw_bytes")
        if raw is None:
            return None
        if not filename:
            raise ValueError("Attachment filename is required.")
        return filename, mimetype, bytes(raw)
    if isinstance(attachment, (tuple, list)) and len(attachment) == 3:
        filename = str(attachment[0] or "").strip()
        mimetype = str(attachment[1] or "").strip()
        raw = attachment[2]
        if raw is None:
            return None
        if not filename:
            raise ValueError("Attachment filename is required.")
        return filename, mimetype, bytes(raw)
    raise ValueError("Invalid attachment format; expected dict with filename, mimetype, and bytes.")


def _validate_loa_attachment(filename: str, mimetype: str, raw_bytes: bytes) -> Tuple[str, str, bytes]:
    clean_name = os.path.basename(str(filename or "").strip())
    if not clean_name:
        raise ValueError("Attachment filename is required.")
    ext = os.path.splitext(clean_name)[1].lower()
    if ext not in ALLOWED_LOA_ATTACHMENT_EXTS:
        allowed_str = ", ".join(sorted(ALLOWED_LOA_ATTACHMENT_EXTS))
        raise ValueError(f"Invalid attachment file type '{ext}'. Allowed types: {allowed_str}.")
    data = bytes(raw_bytes or b"")
    if len(data) == 0:
        raise ValueError("Attachment file cannot be empty.")
    if len(data) > MAX_LOA_ATTACHMENT_BYTES:
        mb_limit = MAX_LOA_ATTACHMENT_BYTES // (1024 * 1024)
        raise ValueError(f"Attachment exceeds the maximum allowed size of {mb_limit} MB.")
    mime_map = {
        ".pdf": "application/pdf",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
    }
    clean_mime = str(mimetype or "").strip() or mime_map.get(ext, "application/octet-stream")
    return clean_name, clean_mime, data


def _validate_loa_payload(
    payload: Dict[str, Any],
    existing_record: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("LOA payload must be a JSON object.")

    def _pick(field: str, fallback: Any = "") -> Any:
        if field in payload:
            return payload.get(field)
        if existing_record is not None and field in existing_record:
            return existing_record.get(field)
        return fallback

    duration_type = str(_pick("duration_type", "1_semester") or "1_semester").strip().lower()
    if duration_type not in ALLOWED_LOA_DURATIONS:
        raise ValueError(
            f"Invalid duration_type '{duration_type}'. Allowed values: {', '.join(ALLOWED_LOA_DURATIONS)}."
        )

    loa_status = str(_pick("loa_status", "Approved LOA") or "Approved LOA").strip()
    if loa_status not in ALLOWED_LOA_STATUSES:
        raise ValueError(
            f"Invalid loa_status '{loa_status}'. Allowed values: {', '.join(ALLOWED_LOA_STATUSES)}."
        )

    category = str(_pick("category", "") or "").strip()
    if category not in ALLOWED_LOA_CATEGORIES:
        allowed_cats = ", ".join(c for c in ALLOWED_LOA_CATEGORIES if c)
        raise ValueError(f"Invalid LOA category '{category}'. Allowed values: {allowed_cats}.")

    raw_ay = str(_pick("academic_year", "") or "").strip()
    raw_sem = str(_pick("semester", "") or "").strip()
    is_cross_ay = _is_truthy(_pick("is_cross_ay", False)) if duration_type == "1_school_year" else False
    raw_end_ay = str(_pick("end_academic_year", "") or "").strip() if is_cross_ay else ""

    covered_terms, excl_sems, excl_yrs, norm_sem, norm_end_ay = _build_loa_covered_terms(
        duration_type=duration_type,
        academic_year=raw_ay,
        semester=raw_sem,
        is_cross_ay=is_cross_ay,
        end_academic_year=raw_end_ay,
        loa_status=loa_status,
    )
    norm_ay = semestral_program_report._normalize_academic_year(raw_ay)

    return {
        "duration_type": duration_type,
        "academic_year": norm_ay,
        "semester": norm_sem,
        "is_cross_ay": is_cross_ay,
        "end_academic_year": norm_end_ay,
        "end_semester": str(covered_terms[-1]["semester"]) if covered_terms else norm_sem,
        "covered_terms": covered_terms,
        "covered_terms_json": json.dumps(covered_terms),
        "excluded_regular_semesters": excl_sems,
        "excluded_residency_years": excl_yrs,
        "loa_status": loa_status,
        "reference_no": str(_pick("reference_no", "") or "").strip(),
        "approval_date": str(_pick("approval_date", "") or "").strip(),
        "return_term": str(_pick("return_term", "") or "").strip(),
        "category": category,
        "remarks": str(_pick("remarks", "") or "").strip(),
    }


def _check_loa_overlap(
    covered_terms: List[Dict[str, Any]],
    existing_loas: List[Dict[str, Any]],
    exclude_loa_id: Optional[str] = None,
) -> None:
    excl_id = str(exclude_loa_id or "").strip()
    target_pairs: Set[Tuple[str, str]] = {
        (str(ct.get("academic_year") or ""), str(ct.get("semester") or ""))
        for ct in (covered_terms or [])
        if ct.get("academic_year") and ct.get("semester")
    }
    for raw in (existing_loas or []):
        rec = _normalize_loa_record_shape(raw)
        if rec.get("is_revoked"):
            continue
        if excl_id and rec.get("loa_id") == excl_id:
            continue
        for ct in (rec.get("covered_terms") or []):
            pair = (str(ct.get("academic_year") or ""), str(ct.get("semester") or ""))
            if pair in target_pairs:
                raise OverlappingLOAError(
                    f"Overlapping LOA: {pair[1]}, A.Y. {pair[0]} is already covered by an active "
                    f"{rec.get('loa_status', 'LOA')} record ({rec.get('loa_id', '')})."
                )


def _find_loa_grade_conflicts(
    covered_terms: List[Dict[str, Any]],
    active_cr_enrs: List[Dict[str, Any]],
    existing_manual_entries: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    target_pairs: Set[Tuple[str, str]] = {
        (
            semestral_program_report._normalize_academic_year(str(ct.get("academic_year") or "")),
            semestral_program_report._normalize_semester(str(ct.get("semester") or "")),
        )
        for ct in (covered_terms or [])
        if ct.get("academic_year") and ct.get("semester")
    }
    conflicts: List[Dict[str, Any]] = []
    for enr in (active_cr_enrs or []):
        if enr.get("is_manual"):
            continue
        ay = semestral_program_report._normalize_academic_year(str(enr.get("academic_year") or ""))
        sem = semestral_program_report._normalize_semester(str(enr.get("semester") or ""))
        if (ay, sem) in target_pairs:
            conflicts.append({
                "source": "class_record",
                "source_label": "Class Record",
                "course_code": str(enr.get("course_code") or "").strip(),
                "course_title": str(enr.get("course_title") or "").strip(),
                "academic_year": ay,
                "semester": sem,
                "term_label": f"{sem}, A.Y. {ay}",
                "transmuted_grade": str(enr.get("transmuted_grade") or "").strip(),
                "remarks": str(enr.get("remarks") or "").strip(),
            })
    for entry in (existing_manual_entries or []):
        ay = semestral_program_report._normalize_academic_year(str(entry.get("academic_year") or ""))
        sem = semestral_program_report._normalize_semester(str(entry.get("semester") or ""))
        if (ay, sem) in target_pairs:
            conflicts.append({
                "source": "manual_external",
                "source_label": "Manual Entry",
                "course_code": str(entry.get("course_code") or "").strip(),
                "course_title": str(entry.get("course_title") or "").strip(),
                "academic_year": ay,
                "semester": sem,
                "term_label": f"{sem}, A.Y. {ay}",
                "transmuted_grade": str(entry.get("transmuted_grade") or "").strip(),
                "remarks": str(entry.get("remarks") or "").strip(),
            })
    return conflicts


def _save_loa_blob_best_effort(raw_bytes: bytes, existing_blob_id: Optional[str] = None) -> str:
    save_blob_fn = getattr(db_persistence, "save_student_loa_blob_db", None)
    if not callable(save_blob_fn):
        raise RuntimeError("LOA attachment storage is not available (save_student_loa_blob_db missing).")
    blob_id = f"loab_{uuid.uuid4().hex[:16]}"
    save_blob_fn(blob_id, raw_bytes)
    if existing_blob_id:
        del_blob_fn = getattr(db_persistence, "delete_student_loa_blob_db", None)
        if callable(del_blob_fn):
            try:
                del_blob_fn(existing_blob_id)
            except Exception as exc:
                logger.debug("Could not delete old LOA blob %s: %s", existing_blob_id, exc)
    return blob_id


def list_student_loa_records(
    user: Dict[str, Any],
    student_id: str,
    courses_override: Optional[List[Dict[str, Any]]] = None,
    students_override: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Lists active and revoked LOA records and computed residency summary for `student_id`.
    Raises PermissionError if unauthorized or cross-program.
    """
    scope_info, matched_sid, cr_enrs, _profiles, _profile = _assert_student_accessible_for_manual_grades(
        user, student_id, courses_override=courses_override, students_override=students_override, require_manage=False
    )
    all_loas = _load_loa_records_readonly(target_student_id=matched_sid, include_revoked=True)
    active_loas = [r for r in all_loas if not r.get("is_revoked")]
    revoked_loas = [r for r in all_loas if r.get("is_revoked")]

    # Include manual grades + filter excluded class records to match TOR residency exactly
    graph_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    manual_entries = _load_manual_grades_readonly(target_student_id=matched_sid)
    overrides = _load_transcript_overrides_readonly(target_student_id=matched_sid)
    active_cr_enrs, _ = _filter_excluded_enrollments(cr_enrs, overrides, graph_cache)
    enrolled_tks = [
        _term_sort_key(str(e.get("academic_year") or ""), str(e.get("semester") or ""))
        for e in active_cr_enrs
        if e.get("academic_year") and e.get("semester")
    ] + [
        _term_sort_key(
            semestral_program_report._normalize_academic_year(str(m.get("academic_year") or "")),
            semestral_program_report._normalize_semester(str(m.get("semester") or "")),
        )
        for m in manual_entries
        if m.get("academic_year") and m.get("semester")
    ]
    policy = get_delinquency_policy()
    res_summary = compute_student_residency_summary(enrolled_tks, active_loas, policy)

    return {
        "loa_records": active_loas,
        "revoked_loa_records": revoked_loas,
        "residency_summary": res_summary,
        "can_manage_loa": bool(scope_info.get("can_manage_manual_grades")),
    }


def add_student_loa_record(
    user: Dict[str, Any],
    student_id: str,
    payload: Dict[str, Any],
    attachment: Any = None,
    courses_override: Optional[List[Dict[str, Any]]] = None,
    students_override: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Records a non-destructive Leave of Absence (LOA) overlay entry for `student_id`.
    Returns `{"record": saved_record, "tor": updated_tor}`.
    """
    save_fn = getattr(db_persistence, "save_student_loa_record_db", None)
    if not callable(save_fn):
        raise RuntimeError("LOA persistence is not available (save_student_loa_record_db missing).")

    _scope_info, matched_sid, cr_enrs, _profiles, _profile = _assert_student_accessible_for_manual_grades(
        user, student_id, courses_override=courses_override, students_override=students_override, require_manage=True
    )
    validated = _validate_loa_payload(payload)

    existing_loas = _load_loa_records_readonly(target_student_id=matched_sid, include_revoked=True)
    _check_loa_overlap(validated["covered_terms"], existing_loas)

    graph_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    manual_entries = _load_manual_grades_readonly(target_student_id=matched_sid)
    overrides = _load_transcript_overrides_readonly(target_student_id=matched_sid)
    active_cr_enrs, _ = _filter_excluded_enrollments(cr_enrs, overrides, graph_cache)

    conflicts = _find_loa_grade_conflicts(validated["covered_terms"], active_cr_enrs, manual_entries)
    if conflicts and not _is_truthy(payload.get("confirm_conflict")):
        raise LOAGradeConflictError(
            f"Found {len(conflicts)} existing grade record(s) in the selected LOA term(s). "
            "Review conflicts and confirm to record the LOA anyway.",
            conflicts=conflicts,
        )

    att_blob_id: Optional[str] = None
    att_filename: Optional[str] = None
    att_mime: Optional[str] = None
    att_size: Optional[int] = None
    parsed_att = _normalize_attachment_arg(attachment)
    if parsed_att is not None:
        att_filename, att_mime, att_bytes = _validate_loa_attachment(*parsed_att)
        att_size = len(att_bytes)
        att_blob_id = _save_loa_blob_best_effort(att_bytes)

    actor_user, actor_name, actor_role = _actor_audit_fields(user)
    now_pst = _pst_now_with_seconds()
    loa_id = f"loa_{uuid.uuid4().hex[:16]}"
    program_code = _infer_student_program(_profile, active_cr_enrs)
    record: Dict[str, Any] = {
        "loa_id": loa_id,
        "student_id": matched_sid,
        "program_code": program_code,
        **validated,
        "attachment_blob_id": att_blob_id,
        "attachment_filename": att_filename,
        "attachment_mimetype": att_mime,
        "attachment_size_bytes": att_size,
        "conflict_confirmed": bool(conflicts and _is_truthy(payload.get("confirm_conflict"))),
        "is_revoked": False,
        "revoke_reason": "",
        "recorded_by_username": actor_user,
        "recorded_by_name": actor_name,
        "recorded_by_role": actor_role,
        "recorded_at_pst": now_pst,
        "updated_by_username": None,
        "updated_by_name": None,
        "updated_by_role": None,
        "updated_at_pst": None,
        "revoked_by_username": None,
        "revoked_by_name": None,
        "revoked_by_role": None,
        "revoked_at_pst": None,
    }
    saved = _normalize_loa_record_shape(save_fn(record) or record)
    updated_tor = get_student_tor_record(
        user,
        matched_sid,
        courses_override=courses_override,
        students_override=students_override,
    )
    return {"record": saved, "tor": updated_tor}


def update_student_loa_record(
    user: Dict[str, Any],
    student_id: str,
    loa_id: str,
    payload: Dict[str, Any],
    attachment: Any = None,
    courses_override: Optional[List[Dict[str, Any]]] = None,
    students_override: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Updates an existing LOA record while preserving original recorder audit fields.
    Returns `{"record": saved_record, "tor": updated_tor}`.
    """
    get_fn = getattr(db_persistence, "get_student_loa_record_db", None)
    save_fn = getattr(db_persistence, "save_student_loa_record_db", None)
    if not callable(get_fn) or not callable(save_fn):
        raise RuntimeError("LOA persistence is not available.")

    _scope_info, matched_sid, cr_enrs, _profiles, _profile = _assert_student_accessible_for_manual_grades(
        user, student_id, courses_override=courses_override, students_override=students_override, require_manage=True
    )
    clean_lid = str(loa_id or "").strip()
    if not clean_lid:
        raise KeyError("LOA ID is required.")

    raw_existing = get_fn(clean_lid)
    if not isinstance(raw_existing, dict):
        raise KeyError(f"LOA record '{clean_lid}' was not found.")
    existing = _normalize_loa_record_shape(raw_existing)
    if str(existing.get("student_id") or "").lower() != matched_sid.lower():
        raise KeyError(f"LOA record '{clean_lid}' does not belong to student '{matched_sid}'.")

    validated = _validate_loa_payload(payload, existing_record=existing)
    existing_loas = _load_loa_records_readonly(target_student_id=matched_sid, include_revoked=True)
    if not existing.get("is_revoked"):
        _check_loa_overlap(validated["covered_terms"], existing_loas, exclude_loa_id=clean_lid)

    graph_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    manual_entries = _load_manual_grades_readonly(target_student_id=matched_sid)
    overrides = _load_transcript_overrides_readonly(target_student_id=matched_sid)
    active_cr_enrs, _ = _filter_excluded_enrollments(cr_enrs, overrides, graph_cache)

    conflicts = _find_loa_grade_conflicts(validated["covered_terms"], active_cr_enrs, manual_entries)
    if conflicts and not _is_truthy(payload.get("confirm_conflict")):
        raise LOAGradeConflictError(
            f"Found {len(conflicts)} existing grade record(s) in the selected LOA term(s). "
            "Review conflicts and confirm to update the LOA anyway.",
            conflicts=conflicts,
        )

    att_blob_id = existing.get("attachment_blob_id")
    att_filename = existing.get("attachment_filename")
    att_mime = existing.get("attachment_mimetype")
    att_size = existing.get("attachment_size_bytes")
    parsed_att = _normalize_attachment_arg(attachment)
    if parsed_att is not None:
        att_filename, att_mime, att_bytes = _validate_loa_attachment(*parsed_att)
        att_size = len(att_bytes)
        att_blob_id = _save_loa_blob_best_effort(att_bytes, existing_blob_id=att_blob_id)

    actor_user, actor_name, actor_role = _actor_audit_fields(user)
    now_pst = _pst_now_with_seconds()
    orig_user = existing.get("recorded_by_username") or actor_user
    orig_name = existing.get("recorded_by_name") or orig_user
    orig_role = existing.get("recorded_by_role") or ""
    orig_at = existing.get("recorded_at_pst") or now_pst
    program_code = str(existing.get("program_code") or _infer_student_program(_profile, active_cr_enrs))

    updated_record: Dict[str, Any] = {
        "loa_id": clean_lid,
        "student_id": matched_sid,
        "program_code": program_code,
        **validated,
        "attachment_blob_id": att_blob_id,
        "attachment_filename": att_filename,
        "attachment_mimetype": att_mime,
        "attachment_size_bytes": att_size,
        "conflict_confirmed": bool(existing.get("conflict_confirmed") or (conflicts and _is_truthy(payload.get("confirm_conflict")))),
        "is_revoked": bool(existing.get("is_revoked")),
        "revoke_reason": existing.get("revoke_reason") or "",
        "recorded_by_username": orig_user,
        "recorded_by_name": orig_name,
        "recorded_by_role": orig_role,
        "recorded_at_pst": orig_at,
        "updated_by_username": actor_user,
        "updated_by_name": actor_name,
        "updated_by_role": actor_role,
        "updated_at_pst": now_pst,
        "revoked_by_username": existing.get("revoked_by_username"),
        "revoked_by_name": existing.get("revoked_by_name"),
        "revoked_by_role": existing.get("revoked_by_role"),
        "revoked_at_pst": existing.get("revoked_at_pst"),
    }
    saved = _normalize_loa_record_shape(save_fn(updated_record) or updated_record)
    updated_tor = get_student_tor_record(
        user,
        matched_sid,
        courses_override=courses_override,
        students_override=students_override,
    )
    return {"record": saved, "tor": updated_tor}


def revoke_student_loa_record(
    user: Dict[str, Any],
    student_id: str,
    loa_id: str,
    revoke_reason: str = "",
    courses_override: Optional[List[Dict[str, Any]]] = None,
    students_override: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Soft-revokes an LOA record so audit history is preserved and residency is recomputed.
    Returns `{"record": saved_record, "tor": updated_tor}`.
    """
    get_fn = getattr(db_persistence, "get_student_loa_record_db", None)
    save_fn = getattr(db_persistence, "save_student_loa_record_db", None)
    if not callable(get_fn) or not callable(save_fn):
        raise RuntimeError("LOA persistence is not available.")

    _scope_info, matched_sid, _cr_enrs, _profiles, _profile = _assert_student_accessible_for_manual_grades(
        user, student_id, courses_override=courses_override, students_override=students_override, require_manage=True
    )
    clean_lid = str(loa_id or "").strip()
    if not clean_lid:
        raise KeyError("LOA ID is required.")

    raw_existing = get_fn(clean_lid)
    if not isinstance(raw_existing, dict):
        raise KeyError(f"LOA record '{clean_lid}' was not found.")
    existing = _normalize_loa_record_shape(raw_existing)
    if str(existing.get("student_id") or "").lower() != matched_sid.lower():
        raise KeyError(f"LOA record '{clean_lid}' does not belong to student '{matched_sid}'.")

    actor_user, actor_name, actor_role = _actor_audit_fields(user)
    now_pst = _pst_now_with_seconds()
    revoked_record = dict(existing)
    revoked_record.update({
        "is_revoked": True,
        "excluded_regular_semesters": 0,
        "excluded_residency_years": 0.0,
        "covered_terms_json": json.dumps(existing.get("covered_terms") or []),
        "revoke_reason": str(revoke_reason or "").strip(),
        "revoked_by_username": actor_user,
        "revoked_by_name": actor_name,
        "revoked_by_role": actor_role,
        "revoked_at_pst": now_pst,
        "updated_by_username": actor_user,
        "updated_by_name": actor_name,
        "updated_by_role": actor_role,
        "updated_at_pst": now_pst,
    })
    saved = _normalize_loa_record_shape(save_fn(revoked_record) or revoked_record)
    updated_tor = get_student_tor_record(
        user,
        matched_sid,
        courses_override=courses_override,
        students_override=students_override,
    )
    return {"record": saved, "tor": updated_tor}


def upload_student_loa_attachment(
    user: Dict[str, Any],
    student_id: str,
    loa_id: str,
    filename: str,
    mimetype: str,
    raw_bytes: bytes,
    courses_override: Optional[List[Dict[str, Any]]] = None,
    students_override: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Validates and uploads/replaces the supporting attachment for an existing LOA record.
    Returns `{"record": saved_record, "tor": updated_tor}`.
    """
    get_fn = getattr(db_persistence, "get_student_loa_record_db", None)
    save_fn = getattr(db_persistence, "save_student_loa_record_db", None)
    if not callable(get_fn) or not callable(save_fn):
        raise RuntimeError("LOA persistence is not available.")

    _scope_info, matched_sid, _cr_enrs, _profiles, _profile = _assert_student_accessible_for_manual_grades(
        user, student_id, courses_override=courses_override, students_override=students_override, require_manage=True
    )
    clean_lid = str(loa_id or "").strip()
    if not clean_lid:
        raise KeyError("LOA ID is required.")

    raw_existing = get_fn(clean_lid)
    if not isinstance(raw_existing, dict):
        raise KeyError(f"LOA record '{clean_lid}' was not found.")
    existing = _normalize_loa_record_shape(raw_existing)
    if str(existing.get("student_id") or "").lower() != matched_sid.lower():
        raise KeyError(f"LOA record '{clean_lid}' does not belong to student '{matched_sid}'.")

    clean_name, clean_mime, data = _validate_loa_attachment(filename, mimetype, raw_bytes)
    new_blob_id = _save_loa_blob_best_effort(data, existing_blob_id=existing.get("attachment_blob_id"))

    actor_user, actor_name, actor_role = _actor_audit_fields(user)
    now_pst = _pst_now_with_seconds()
    updated_record = dict(existing)
    updated_record.update({
        "covered_terms_json": json.dumps(existing.get("covered_terms") or []),
        "attachment_blob_id": new_blob_id,
        "attachment_filename": clean_name,
        "attachment_mimetype": clean_mime,
        "attachment_size_bytes": len(data),
        "updated_by_username": actor_user,
        "updated_by_name": actor_name,
        "updated_by_role": actor_role,
        "updated_at_pst": now_pst,
    })
    saved = _normalize_loa_record_shape(save_fn(updated_record) or updated_record)
    updated_tor = get_student_tor_record(
        user,
        matched_sid,
        courses_override=courses_override,
        students_override=students_override,
    )
    return {"record": saved, "tor": updated_tor}


def get_student_loa_attachment(
    user: Dict[str, Any],
    student_id: str,
    loa_id: str,
    courses_override: Optional[List[Dict[str, Any]]] = None,
    students_override: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Returns `{"bytes": raw_bytes, "filename": str, "mimetype": str}` for an LOA attachment.
    Enforces RBAC scope on `student_id`.
    """
    get_fn = getattr(db_persistence, "get_student_loa_record_db", None)
    load_blob_fn = getattr(db_persistence, "load_student_loa_blob_db", None)
    if not callable(get_fn) or not callable(load_blob_fn):
        raise KeyError("LOA attachment storage is not available.")

    _scope_info, matched_sid, _cr_enrs, _profiles, _profile = _assert_student_accessible_for_manual_grades(
        user, student_id, courses_override=courses_override, students_override=students_override, require_manage=False
    )
    clean_lid = str(loa_id or "").strip()
    if not clean_lid:
        raise KeyError("LOA ID is required.")

    raw_existing = get_fn(clean_lid)
    if not isinstance(raw_existing, dict):
        raise KeyError(f"LOA record '{clean_lid}' was not found.")
    existing = _normalize_loa_record_shape(raw_existing)
    if str(existing.get("student_id") or "").lower() != matched_sid.lower():
        raise KeyError(f"LOA record '{clean_lid}' does not belong to student '{matched_sid}'.")

    blob_id = existing.get("attachment_blob_id")
    if not blob_id:
        raise KeyError(f"LOA record '{clean_lid}' has no supporting attachment.")

    raw_bytes = load_blob_fn(blob_id)
    if raw_bytes is None:
        raise KeyError(f"Supporting attachment blob for LOA '{clean_lid}' was not found.")

    return {
        "bytes": bytes(raw_bytes),
        "filename": existing.get("attachment_filename") or f"{clean_lid}.pdf",
        "mimetype": existing.get("attachment_mimetype") or "application/octet-stream",
    }


# ---------------------------------------------------------------------------
# Notice of Scholastic Delinquency Service Helpers
# ---------------------------------------------------------------------------

def get_student_delinquency_notice_data(
    user: Dict[str, Any],
    student_id: str,
    courses_override: Optional[List[Dict[str, Any]]] = None,
    students_override: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Enforces RBAC & student program scope, computes live TOR delinquency status, and returns
    `{"tor_summary", "is_delinquent", "preview_fields", "notices"}` for the Notice preview UI.
    """
    tor = get_student_tor_record(
        user,
        student_id,
        courses_override=courses_override,
        students_override=students_override,
    )
    notices = _load_delinquency_notices_readonly(target_student_id=tor["student_id"])

    import delinquency_notice_exporter
    all_users: Dict[str, Any] = {}
    try:
        import auth
        load_users_fn = getattr(auth, "_load_users", None)
        if callable(load_users_fn):
            loaded = load_users_fn()
            if isinstance(loaded, dict):
                all_users = loaded
    except Exception as exc:
        logger.debug("Could not load users for delinquency notice preview: %s", exc)

    preview_fields = delinquency_notice_exporter.build_notice_preview_fields(
        tor=tor,
        issuer=user,
        all_users=all_users,
        existing_notices=notices,
    )

    tor_summary = {
        "student_id": tor["student_id"],
        "student_name": tor["student_name"],
        "program_code": tor["program_code"],
        "year_level": tor["year_level"],
        "standing": tor["standing"],
        "academic_year": tor.get("latest_academic_year") or "",
        "semester": tor.get("latest_semester") or "",
        "delinquency_tier": tor["delinquency_tier"],
        "delinquency_status": tor["delinquency_status"],
        "delinquency_sub_bases": list(tor.get("delinquency_sub_bases") or []),
        "advisory_code": tor.get("advisory_code"),
        "advisory_label": tor.get("advisory_label") or "",
        "is_delinquent": bool(tor.get("is_delinquent")),
        "delinquency_basis": tor.get("delinquency_basis") or "",
        "cgwa": tor.get("cgwa"),
        "total_units_earned": tor.get("total_units_earned"),
        "total_units_failed": tor.get("total_units_failed"),
        "passed_pct": tor.get("passed_pct"),
        "failed_subjects_count": tor.get("failed_subjects_count", 0),
    }
    return {
        "tor_summary": tor_summary,
        "is_delinquent": bool(tor.get("is_delinquent")),
        "preview_fields": preview_fields,
        "notices": notices,
    }


def issue_student_delinquency_notice(
    user: Dict[str, Any],
    student_id: str,
    payload: Dict[str, Any],
    courses_override: Optional[List[Dict[str, Any]]] = None,
    students_override: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Enforces RBAC & student program scope, rejects Good Standing students (`ValueError`),
    generates a `.docx` or `.pdf` Notice of Scholastic Delinquency via
    `delinquency_notice_exporter`, persists an immutable log via
    `db_persistence.save_delinquency_notice_db`, and returns:
      `{"notice", "blob", "filename", "mimetype"}`.
    """
    tor = get_student_tor_record(
        user,
        student_id,
        courses_override=courses_override,
        students_override=students_override,
    )
    if not tor.get("is_delinquent"):
        raise ValueError(
            "Cannot issue a Notice of Scholastic Delinquency for a student currently in Good Standing."
        )

    req_payload = payload if isinstance(payload, dict) else {}
    export_format = str(req_payload.get("format") or req_payload.get("export_format") or "docx").strip().lower()
    if export_format not in ("docx", "pdf"):
        raise ValueError("Invalid notice export format. Allowed values: 'docx', 'pdf'.")

    notices = _load_delinquency_notices_readonly(target_student_id=tor["student_id"])

    import delinquency_notice_exporter
    all_users: Dict[str, Any] = {}
    try:
        import auth
        load_users_fn = getattr(auth, "_load_users", None)
        if callable(load_users_fn):
            loaded = load_users_fn()
            if isinstance(loaded, dict):
                all_users = loaded
    except Exception as exc:
        logger.debug("Could not load users for delinquency notice issuance: %s", exc)

    fields = delinquency_notice_exporter.build_notice_preview_fields(
        tor=tor,
        issuer=user,
        all_users=all_users,
        existing_notices=notices,
    )
    editable_keys = (
        "guardian_name",
        "guardian_address",
        "consultation_schedule",
        "advising_remarks",
        "reference_no",
        "dean_name",
        "college_name",
        "released_by",
        "released_date_pst",
        "issue_date_pst",
        "academic_year",
        "semester",
        "year_level",
        "program_full_name",
    )
    for k in editable_keys:
        if k in req_payload and req_payload[k] is not None:
            fields[k] = str(req_payload[k]).strip()

    docx_bytes = delinquency_notice_exporter.generate_delinquency_notice_docx(tor, fields)
    if export_format == "pdf":
        blob = delinquency_notice_exporter.generate_delinquency_notice_pdf(
            tor, fields, docx_bytes=docx_bytes
        )
        mimetype = "application/pdf"
        ext = "pdf"
    else:
        blob = docx_bytes
        mimetype = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ext = "docx"

    safe_sid = re.sub(r"[^A-Za-z0-9_-]+", "_", str(tor["student_id"])).strip("_") or "student"
    safe_ay = re.sub(r"[^A-Za-z0-9_-]+", "_", str(fields.get("academic_year") or tor.get("latest_academic_year") or "term")).strip("_") or "term"
    filename = f"Notice_of_Scholastic_Delinquency_{safe_sid}_{safe_ay}.{ext}"

    save_fn = getattr(db_persistence, "save_delinquency_notice_db", None)
    if not callable(save_fn):
        raise RuntimeError("Delinquency notice persistence is not available (save_delinquency_notice_db missing).")

    actor_user, actor_name, actor_role = _actor_audit_fields(user)
    sub_bases = list(fields.get("delinquency_sub_bases") or tor.get("delinquency_sub_bases") or [])
    notice_doc: Dict[str, Any] = {
        "notice_id": f"dn_{uuid.uuid4().hex[:16]}",
        "student_id": tor["student_id"],
        "student_name": str(fields.get("student_name") or tor["student_name"]),
        "program_code": str(fields.get("program_code") or tor["program_code"]),
        "academic_year": str(fields.get("academic_year") or tor.get("latest_academic_year") or ""),
        "semester": str(fields.get("semester") or tor.get("latest_semester") or ""),
        "delinquency_status": str(fields.get("delinquency_status") or tor["delinquency_tier"]),
        "delinquency_sub_bases_json": json.dumps(sub_bases),
        "delinquency_sub_bases": sub_bases,
        "advisory_action": str(fields.get("advisory_label") or tor.get("advisory_label") or ""),
        "reference_no": str(fields.get("reference_no") or ""),
        "guardian_name": str(fields.get("guardian_name") or ""),
        "guardian_address": str(fields.get("guardian_address") or ""),
        "advising_remarks": str(fields.get("advising_remarks") or ""),
        "consultation_schedule": str(fields.get("consultation_schedule") or ""),
        "dean_name": str(fields.get("dean_name") or ""),
        "college_name": str(fields.get("college_name") or ""),
        "released_by": str(fields.get("released_by") or actor_name),
        "export_format": export_format,
        "issued_by_username": actor_user,
        "issued_by_name": actor_name,
        "issued_by_role": actor_role,
        "issued_at_pst": _pst_now_with_seconds(),
    }
    saved = save_fn(notice_doc) or notice_doc
    if isinstance(saved, dict) and "delinquency_sub_bases" not in saved:
        saved = dict(saved)
        saved["delinquency_sub_bases"] = sub_bases

    return {
        "notice": saved,
        "blob": blob,
        "filename": filename,
        "mimetype": mimetype,
    }


# ---------------------------------------------------------------------------
# Task 2.6: Public API Functions
# ---------------------------------------------------------------------------

def get_student_monitoring_directory(
    user: Dict[str, Any],
    filters: Optional[Dict[str, Any]] = None,
    courses_override: Optional[List[Dict[str, Any]]] = None,
    students_override: Optional[Dict[str, Dict[str, Any]]] = None,
    manual_grades_override: Optional[List[Dict[str, Any]]] = None,
    overrides_override: Optional[List[Dict[str, Any]]] = None,
    notices_override: Optional[List[Dict[str, Any]]] = None,
    loa_records_override: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Returns RBAC-scoped student academic monitoring directory with KPIs, filter options,
    standing & delinquency classifications, prior-semester comparison trends, and active policy.
    """
    all_courses = _load_all_courses_readonly(courses_override)
    scope_info = resolve_monitoring_scope(user, all_courses)

    # Anti-tampering program filter guard for program-scoped roles
    flt = filters if isinstance(filters, dict) else {}
    q_prog_raw = str(flt.get("program") or "").strip()
    q_prog_norm_guard = cdio_iga_engine.normalize_program_bs(q_prog_raw) if (q_prog_raw and q_prog_raw.upper() != "ALL") else ""
    if q_prog_norm_guard and scope_info["scope"] in ("program_head", "enrollment_adviser"):
        if not _programs_match_any(q_prog_raw, scope_info.get("allowed_programs") or []):
            raise PermissionError(
                "Forbidden: Requested program is outside your assigned degree program scope."
            )

    accessible_courses = scope_info["accessible_courses"]
    policy = get_delinquency_policy()
    profiles = _load_all_students_readonly(students_override)
    graph_cache: Dict[str, Optional[Dict[str, Any]]] = {}

    enr_by_sid, roster_by_sid = _collect_student_enrollments_from_courses(
        accessible_courses, apply_survey_gate=False
    )
    offered_canon_codes: Set[str] = set()
    for _enrs in enr_by_sid.values():
        for _e in _enrs:
            _pc = str(_e.get("program_code") or "BSEE")
            _g = _load_curriculum_graph_safe(_pc, graph_cache)
            _cc = _resolve_canonical_code(_e.get("course_code") or "", _g)
            if _cc:
                offered_canon_codes.add(_cc)

    # Merge non-destructive manual/external transcript grade overlay before TOR evaluation
    manual_entries = _load_manual_grades_readonly(manual_grades_override=manual_grades_override)
    _merge_manual_grades_into_map(
        enr_by_sid=enr_by_sid,
        roster_by_sid=roster_by_sid,
        profiles=profiles,
        manual_entries=manual_entries,
        can_edit=bool(scope_info.get("can_manage_manual_grades")),
        allow_new_students_for_scope=scope_info["scope"],
        allowed_programs=scope_info.get("allowed_programs"),
    )

    # Merge zero-grade manually provisioned students (automatically merges once enrolled in any Class Record)
    existing_sids_lower = {k.lower() for k in enr_by_sid.keys()}
    for p_sid, p_rec in profiles.items():
        if not _is_manual_monitoring_profile(p_rec):
            continue
        if p_sid.lower() in existing_sids_lower:
            continue
        p_prog = _infer_student_program(p_rec, [])
        if scope_info["scope"] in ("program_head", "enrollment_adviser"):
            if not _programs_match_any(p_prog, scope_info.get("allowed_programs") or []):
                continue
        enr_by_sid[p_sid] = []
        roster_by_sid[p_sid] = dict(p_rec)
        existing_sids_lower.add(p_sid.lower())

    all_overrides = _load_transcript_overrides_readonly(overrides_override=overrides_override)
    overrides_by_sid = _group_by_student_id(all_overrides)
    all_notices = _load_delinquency_notices_readonly(notices_override=notices_override)
    notices_by_sid = _group_by_student_id(all_notices)
    all_loas = _load_loa_records_readonly(loa_records_override=loa_records_override, include_revoked=True)
    loas_by_sid = _group_by_student_id(all_loas)

    all_records: List[Dict[str, Any]] = []
    prog_opts: Set[str] = set()
    yr_opts: Set[str] = set()
    ay_opts: Set[str] = set()
    sem_opts: Set[str] = set()
    batch_meta: Dict[str, Dict[str, Any]] = {}

    for sid, enrs in enr_by_sid.items():
        prof = profiles.get(sid)
        active_enrs, removed_courses = _filter_excluded_enrollments(
            enrs, overrides_by_sid.get(sid.lower(), []), graph_cache
        )
        sid_notices = notices_by_sid.get(sid.lower(), [])
        sid_loas = loas_by_sid.get(sid.lower(), [])
        tor = _evaluate_student_tor(
            student_id=sid,
            profile=prof,
            roster_entry=roster_by_sid.get(sid) or {},
            enrollments=active_enrs,
            policy=policy,
            graph_cache=graph_cache,
            apply_survey_gate=False,
            offered_canon_codes=offered_canon_codes,
            loa_records=sid_loas,
        )
        prog_opts.add(tor["program_code"])
        yr_opts.add(tor["year_level"])
        for t in tor["terms"]:
            ay_opts.add(t["academic_year"])
            sem_opts.add(t["semester"])

        cohort = parse_student_id_cohort(tor["student_id"])
        c_key = cohort["cohort_key"]
        if c_key not in batch_meta:
            batch_meta[c_key] = {
                "key": c_key,
                "label": cohort["cohort_label"],
                "year": cohort["cohort_year"],
                "is_unclassified": cohort["is_unclassified"],
                "count": 0,
            }
        batch_meta[c_key]["count"] += 1

        remarks_items, remarks_summary = _build_student_remarks(
            standing_reasons=tor["standing_reasons"],
            delinquency_tier=tor["delinquency_tier"],
            delinquency_basis=tor["delinquency_basis"],
            residency_alert=bool(tor["residency_alert"]),
            residency_label=str(tor.get("residency_label") or ""),
            is_on_approved_loa=bool(tor.get("is_on_approved_loa")),
            loa_excluded_years=float(tor.get("loa_excluded_years") or 0.0),
            exceeds_loa_allowance=bool(tor.get("exceeds_loa_allowance")),
            standing=str(tor.get("standing") or "Regular"),
        )

        all_records.append({
            "student_id": tor["student_id"],
            "student_name": tor["student_name"],
            "first_name": tor.get("first_name", ""),
            "last_name": tor.get("last_name", ""),
            "middle_name": tor.get("middle_name", ""),
            "suffix": tor.get("suffix", ""),
            "email": tor["email"],
            "program_code": tor["program_code"],
            "year_level": tor["year_level"],
            "entry_academic_year": tor.get("entry_academic_year", ""),
            "entry_semester": tor.get("entry_semester", ""),
            "entry_term": tor.get("entry_term", ""),
            "curriculum_version": tor.get("curriculum_version", ""),
            "source": tor.get("source", ""),
            "created_at_pst": tor.get("created_at_pst", ""),
            "created_by": tor.get("created_by"),
            "portal_access_enabled": bool(tor.get("portal_access_enabled", True)),
            "portal_access_status": str(tor.get("portal_access_status") or "Active"),
            "cohort_year": cohort["cohort_year"],
            "cohort_key": cohort["cohort_key"],
            "cohort_label": cohort["cohort_label"],
            "id_suffix_num": cohort["id_suffix_num"],
            "is_unclassified": cohort["is_unclassified"],
            "standing": tor["standing"],
            "current_standing": tor["standing"],
            "standing_reasons": tor["standing_reasons"],
            "remarks_items": remarks_items,
            "remarks_summary": remarks_summary,
            "delinquency_tier": tor["delinquency_tier"],
            "delinquency_status": tor["delinquency_tier"],
            "current_delinquency": tor["delinquency_tier"],
            "current_delinquency_status": tor["delinquency_tier"],
            "delinquency_sub_bases": list(tor.get("delinquency_sub_bases") or []),
            "advisory_code": tor.get("advisory_code"),
            "advisory_label": tor.get("advisory_label") or "",
            "is_delinquent": bool(tor.get("is_delinquent")),
            "failed_subjects_count": int(tor.get("failed_subjects_count") or 0),
            "passed_pct": float(tor.get("passed_pct") if tor.get("passed_pct") is not None else 100.0),
            "delinquency_basis": tor["delinquency_basis"],
            "cgwa": tor["cgwa"],
            "total_units_earned": tor["total_units_earned"],
            "total_units_failed": tor["total_units_failed"],
            "total_units_dropped": tor["total_units_dropped"],
            "total_units_inc": tor["total_units_inc"],
            "curriculum_required_units": tor["curriculum_required_units"],
            "completion_pct": tor["completion_pct"],
            "residency_years": tor["residency_years"],
            "counted_residency_years": tor["counted_residency_years"],
            "calendar_span_years": tor["calendar_span_years"],
            "loa_excluded_semesters": tor["loa_excluded_semesters"],
            "loa_excluded_years": tor["loa_excluded_years"],
            "pending_loa_semesters": tor["pending_loa_semesters"],
            "exceeds_loa_allowance": tor["exceeds_loa_allowance"],
            "loa_allowance_warning": tor["loa_allowance_warning"],
            "residency_label": tor["residency_label"],
            "residency_breakdown_label": tor["residency_breakdown_label"],
            "residency_alert": tor["residency_alert"],
            "is_on_approved_loa": bool(tor.get("is_on_approved_loa")),
            "has_loa_history": bool(tor.get("has_loa_history")),
            "loa_records_count": int(tor.get("loa_records_count") or 0),
            "terms_count": len(tor["terms"]),
            "manual_grades_count": tor["manual_grades_count"],
            "removed_courses_count": len(removed_courses),
            "delinquency_notices_count": len(sid_notices),
            "latest_academic_year": tor["latest_academic_year"],
            "latest_semester": tor["latest_semester"],
            "previous_term_comparison": tor["latest_previous_term_comparison"],
            "academic_years": sorted({t["academic_year"] for t in tor["terms"]}),
            "semesters": sorted({t["semester"] for t in tor["terms"]}),
        })

    # Dynamic batch filter options across ALL scoped students (newest-first, OTHER last)
    batches_opts: List[Dict[str, Any]] = [
        {
            "key": meta["key"],
            "label": meta["label"],
            "year": meta["year"],
            "count": meta["count"],
        }
        for meta in sorted(
            batch_meta.values(),
            key=lambda m: _cohort_group_sort_key(
                m["year"], m["is_unclassified"], m["key"], batch_order="newest"
            ),
        )
    ]

    # Apply filters
    flt = filters if isinstance(filters, dict) else {}
    q_search = str(flt.get("search") or "").strip().lower()
    q_prog = str(flt.get("program") or "").strip()
    q_yr = str(flt.get("year_level") or "").strip()
    q_ay = str(flt.get("academic_year") or "").strip()
    q_sem = str(flt.get("semester") or "").strip()
    q_standing = str(flt.get("standing") or "").strip()
    q_del = str(flt.get("delinquency") or "").strip()
    q_loa_status = str(flt.get("loa_status") or "").strip().lower()

    q_batch_raw = flt.get("batch")
    if q_batch_raw is None or str(q_batch_raw).strip() == "":
        q_batch_raw = flt.get("cohort")
    q_batch = str(q_batch_raw or "").strip()
    if q_batch.upper() == "ALL":
        q_batch = ""

    q_batch_order = str(flt.get("batch_order") or "newest").strip().lower()
    if q_batch_order not in _VALID_BATCH_ORDERS:
        q_batch_order = "newest"

    q_sort_by = str(flt.get("sort_by") or "id_asc").strip().lower()
    if q_sort_by not in _VALID_SORT_BY:
        q_sort_by = "id_asc"

    q_prog_norm = q_prog_norm_guard
    q_ay_norm = semestral_program_report._normalize_academic_year(q_ay) if (q_ay and q_ay.upper() != "ALL") else ""
    q_sem_norm = semestral_program_report._normalize_semester(q_sem) if (q_sem and q_sem.upper() != "ALL") else ""
    q_del_low = q_del.lower()
    if q_del_low in _DISMISSED_TIER_ALIASES:
        q_del_low = "dismissed from the academic unit"

    filtered: List[Dict[str, Any]] = []
    for rec in all_records:
        if q_search:
            haystack = f"{rec['student_id']} {rec['student_name']} {rec['email']} {rec['program_code']}".lower()
            if q_search not in haystack:
                continue
        if q_batch and rec["cohort_key"].lower() != q_batch.lower():
            continue
        if q_prog_norm and _program_compare_key(rec["program_code"]) != _program_compare_key(q_prog_raw):
            continue
        if q_yr and q_yr.upper() != "ALL" and rec["year_level"].lower() != q_yr.lower():
            continue
        if q_ay_norm and q_ay_norm not in rec["academic_years"]:
            continue
        if q_sem_norm and q_sem_norm not in rec["semesters"]:
            continue
        if q_standing and q_standing.upper() != "ALL" and rec["standing"].lower() != q_standing.lower():
            continue
        if q_del_low and q_del_low != "all":
            rec_del_low = rec["delinquency_tier"].lower()
            if rec_del_low in _DISMISSED_TIER_ALIASES:
                rec_del_low = "dismissed from the academic unit"
            if rec_del_low != q_del_low:
                continue
        if q_loa_status == "on_loa" and not rec.get("is_on_approved_loa"):
            continue
        if q_loa_status == "has_loa" and not rec.get("has_loa_history"):
            continue
        if q_loa_status == "no_loa" and rec.get("has_loa_history"):
            continue
        filtered.append(rec)

    # Group filtered students by admission cohort, omitting empty groups
    grouped_buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for rec in filtered:
        grouped_buckets[rec["cohort_key"]].append(rec)

    sorted_cohort_keys = sorted(
        grouped_buckets.keys(),
        key=lambda ck: _cohort_group_sort_key(
            batch_meta[ck]["year"],
            batch_meta[ck]["is_unclassified"],
            ck,
            batch_order=q_batch_order,
        ),
    )

    cohort_groups: List[Dict[str, Any]] = []
    flattened_students: List[Dict[str, Any]] = []
    for ck in sorted_cohort_keys:
        grp_students = sorted(grouped_buckets[ck], key=lambda r: _student_sort_key(r, q_sort_by))
        if not grp_students:
            continue
        meta = batch_meta[ck]
        total = len(grp_students)
        reg = sum(1 for r in grp_students if r["standing"] == "Regular")
        irreg = sum(1 for r in grp_students if r["standing"] == "Irregular")
        cohort_groups.append({
            "cohort_key": meta["key"],
            "cohort_label": meta["label"],
            "cohort_year": meta["year"],
            "is_unclassified": meta["is_unclassified"],
            "total_students": total,
            "regular_count": reg,
            "irregular_count": irreg,
            "good_standing_count": sum(1 for r in grp_students if r["delinquency_tier"] == "Good Standing"),
            "warning_count": sum(1 for r in grp_students if r["delinquency_tier"] == "Warning"),
            "probation_count": sum(1 for r in grp_students if r["delinquency_tier"] == "Probation"),
            "dismissal_count": sum(
                1 for r in grp_students
                if r["delinquency_tier"] in ("Dismissed from the Academic Unit", "Dismissal / Under Advisement")
            ),
            "residency_alert_count": sum(1 for r in grp_students if r["residency_alert"]),
            "on_loa_count": sum(1 for r in grp_students if r.get("is_on_approved_loa")),
            "summary_text": f"{total} student{'s' if total != 1 else ''} \u2022 {reg} Regular \u2022 {irreg} Irregular",
            "students": grp_students,
        })
        flattened_students.extend(grp_students)

    kpis = {
        "total_students": len(flattened_students),
        "regular": sum(1 for r in flattened_students if r["standing"] == "Regular"),
        "irregular": sum(1 for r in flattened_students if r["standing"] == "Irregular"),
        "good_standing": sum(1 for r in flattened_students if r["delinquency_tier"] == "Good Standing"),
        "warning": sum(1 for r in flattened_students if r["delinquency_tier"] == "Warning"),
        "probation": sum(1 for r in flattened_students if r["delinquency_tier"] == "Probation"),
        "dismissal": sum(
            1 for r in flattened_students
            if r["delinquency_tier"] in ("Dismissed from the Academic Unit", "Dismissal / Under Advisement")
        ),
        "residency_alert": sum(1 for r in flattened_students if r["residency_alert"]),
        "on_loa": sum(1 for r in flattened_students if r.get("is_on_approved_loa")),
    }

    avail_progs = _available_programs_list(all_courses)
    allowed_progs_out = list(scope_info.get("allowed_programs") or [])
    is_prog_locked = bool(
        scope_info["scope"] in ("program_head", "enrollment_adviser")
        and len(allowed_progs_out) == 1
    )

    return {
        "scope": scope_info["scope"],
        "scope_label": scope_info["scope_label"],
        "can_export_summary": scope_info["can_export_summary"],
        "can_edit_policy": scope_info["can_edit_policy"],
        "can_manage_manual_grades": bool(scope_info.get("can_manage_manual_grades")),
        "can_manage_students": bool(scope_info.get("can_manage_students", True)),
        "can_manage_loa": bool(scope_info.get("can_manage_manual_grades")),
        "can_issue_delinquency_notice": bool(scope_info.get("can_issue_delinquency_notice")),
        "allowed_programs": allowed_progs_out,
        "available_programs": avail_progs,
        "is_program_locked": is_prog_locked,
        "policy": policy,
        "filters_options": {
            "batches": batches_opts,
            "programs": sorted(prog_opts),
            "year_levels": sorted(yr_opts),
            "academic_years": sorted(ay_opts, reverse=True),
            "semesters": sorted(sem_opts, key=lambda s: (SEMESTER_ORDER_MAP.get(s, 99), s)),
            "standings": list(STANDING_OPTIONS),
            "delinquency_tiers": list(DELINQUENCY_TIERS),
        },
        "kpis": kpis,
        "cohort_groups": cohort_groups,
        "students": flattened_students,
        "generated_at_pst": time_utils.format_pst(time_utils.now_manila()),
    }


def get_student_tor_record(
    user: Dict[str, Any],
    student_id: str,
    courses_override: Optional[List[Dict[str, Any]]] = None,
    students_override: Optional[Dict[str, Dict[str, Any]]] = None,
    manual_grades_override: Optional[List[Dict[str, Any]]] = None,
    overrides_override: Optional[List[Dict[str, Any]]] = None,
    notices_override: Optional[List[Dict[str, Any]]] = None,
    loa_records_override: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Returns full chronological unofficial Transcript of Records (TOR) for `student_id`.
    Raises PermissionError if caller is unauthorized or student is out of RBAC scope.
    Raises KeyError if student is not found in the system.
    """
    all_courses = _load_all_courses_readonly(courses_override)
    scope_info = resolve_monitoring_scope(user, all_courses)
    can_manage = bool(scope_info.get("can_manage_manual_grades"))
    norm_sid = student_store.normalize_student_id(str(student_id or ""))
    if not norm_sid:
        raise KeyError("Student ID is required.")

    # Check if student exists inside caller's RBAC-scoped courses
    scoped_enrs, scoped_rosters = _collect_student_enrollments_from_courses(
        scope_info["accessible_courses"],
        apply_survey_gate=False,
        target_student_id=norm_sid,
    )
    matched_sid = None
    for k in scoped_enrs:
        if k.lower() == norm_sid.lower():
            matched_sid = k
            break

    profiles = _load_all_students_readonly(students_override)
    profile_key = None
    for pk in profiles:
        if pk.lower() == norm_sid.lower():
            profile_key = pk
            break

    manual_entries = _load_manual_grades_readonly(
        target_student_id=norm_sid,
        manual_grades_override=manual_grades_override,
    )

    if not matched_sid:
        # Distinguish 403 (exists outside scope) vs 404 (not found anywhere)
        all_enrs, _ = _collect_student_enrollments_from_courses(
            all_courses, apply_survey_gate=False, target_student_id=norm_sid
        )
        if any(k.lower() == norm_sid.lower() for k in all_enrs):
            raise PermissionError(
                f"Forbidden: Student '{norm_sid}' is outside your assigned degree program scope."
            )
        # Allow college oversight / program head / enrollment adviser to view known students
        # with manual-only entries OR manually provisioned zero-grade monitoring records.
        prof_cand = profiles.get(profile_key) if profile_key else None
        is_manual_profile = _is_manual_monitoring_profile(prof_cand)
        if profile_key and (manual_entries or is_manual_profile) and scope_info["scope"] in ("college", "program_head", "enrollment_adviser"):
            if scope_info["scope"] in ("program_head", "enrollment_adviser"):
                allowed_progs_list = list(scope_info.get("allowed_programs") or [])
                has_in_prog = any(
                    _programs_match_any(str(e.get("program_code") or ""), allowed_progs_list)
                    for e in manual_entries
                )
                if not has_in_prog and not _profile_has_program_match(prof_cand, allowed_progs_list):
                    raise PermissionError(
                        f"Forbidden: Student '{norm_sid}' is outside your assigned degree program scope."
                    )
            matched_sid = profile_key
            scoped_enrs[matched_sid] = []
            scoped_rosters[matched_sid] = dict(prof_cand or {})
        else:
            raise KeyError(f"Student '{norm_sid}' was not found.")

    profile = profiles.get(matched_sid)
    if profile is None and profile_key:
        profile = profiles.get(profile_key)

    _merge_manual_grades_into_map(
        enr_by_sid=scoped_enrs,
        roster_by_sid=scoped_rosters,
        profiles=profiles,
        manual_entries=manual_entries,
        can_edit=can_manage,
        allow_new_students_for_scope=None,
    )

    policy = get_delinquency_policy()
    graph_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    offered_canon_codes: Set[str] = set()
    for _doc in scope_info["accessible_courses"]:
        _bp = _doc.get("blueprint") if isinstance(_doc.get("blueprint"), dict) else {}
        _meta = _bp.get("metadata") if isinstance(_bp.get("metadata"), dict) else {}
        _code = str(_doc.get("course_code") or _meta.get("course_code") or "").strip()
        for _pc in (semestral_program_report._extract_course_programs(_doc) or ["BSEE"]):
            _g = _load_curriculum_graph_safe(_pc, graph_cache)
            _cc = _resolve_canonical_code(_code, _g)
            if _cc:
                offered_canon_codes.add(_cc)

    student_overrides = _load_transcript_overrides_readonly(
        target_student_id=matched_sid,
        overrides_override=overrides_override,
    )
    active_enrs, removed_courses = _filter_excluded_enrollments(
        scoped_enrs[matched_sid], student_overrides, graph_cache
    )
    notices = _load_delinquency_notices_readonly(
        target_student_id=matched_sid,
        notices_override=notices_override,
    )
    loa_records = _load_loa_records_readonly(
        target_student_id=matched_sid,
        loa_records_override=loa_records_override,
        include_revoked=True,
    )

    tor = _evaluate_student_tor(
        student_id=matched_sid,
        profile=profile,
        roster_entry=scoped_rosters.get(matched_sid) or {},
        enrollments=active_enrs,
        policy=policy,
        graph_cache=graph_cache,
        apply_survey_gate=False,
        offered_canon_codes=offered_canon_codes,
        loa_records=loa_records,
    )
    avail_progs = _available_programs_list(all_courses)
    allowed_progs_out = list(scope_info.get("allowed_programs") or [])
    is_prog_locked = bool(
        scope_info["scope"] in ("program_head", "enrollment_adviser")
        and len(allowed_progs_out) == 1
    )

    tor["removed_courses"] = removed_courses
    tor["removed_courses_count"] = len(removed_courses)
    tor["delinquency_notices"] = notices
    tor["delinquency_notices_count"] = len(notices)
    tor["scope"] = scope_info["scope"]
    tor["scope_label"] = scope_info["scope_label"]
    tor["can_manage_manual_grades"] = can_manage
    tor["can_manage_students"] = bool(scope_info.get("can_manage_students", True))
    tor["can_manage_loa"] = can_manage
    tor["can_issue_delinquency_notice"] = bool(scope_info.get("can_issue_delinquency_notice"))
    tor["allowed_programs"] = allowed_progs_out
    tor["available_programs"] = avail_progs
    tor["is_program_locked"] = is_prog_locked
    return tor


def get_student_self_tor_record(
    student_user: Dict[str, Any],
    courses_override: Optional[List[Dict[str, Any]]] = None,
    students_override: Optional[Dict[str, Dict[str, Any]]] = None,
    manual_grades_override: Optional[List[Dict[str, Any]]] = None,
    overrides_override: Optional[List[Dict[str, Any]]] = None,
    notices_override: Optional[List[Dict[str, Any]]] = None,
    loa_records_override: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Strictly self-scoped unofficial TOR for the authenticated student.
    Applies Course Exit Survey gating: when NOT completed, keeps `midterm_grade` visible,
    masks `final_grade`, `afg`, `afg_rounded`, `transmuted_grade` as None, sets
    `remarks = "Survey Required"`, `survey_gated = True`, and excludes gated courses
    from Term GWA / CGWA numeric divisors.
    Manual/external transcript grades are always read-only (`can_edit=False`) and never survey-gated.
    """
    if not isinstance(student_user, dict):
        raise PermissionError("Authentication required to view your academic progress record.")
    raw_sid = student_user.get("student_id") or student_user.get("username") or ""
    norm_sid = student_store.normalize_student_id(str(raw_sid))
    if not norm_sid:
        raise PermissionError("Authenticated student identity is missing.")

    all_courses = _load_all_courses_readonly(courses_override)
    enrs_map, rosters_map = _collect_student_enrollments_from_courses(
        all_courses,
        apply_survey_gate=True,
        target_student_id=norm_sid,
    )
    profiles = _load_all_students_readonly(students_override)
    manual_entries = _load_manual_grades_readonly(
        target_student_id=norm_sid,
        manual_grades_override=manual_grades_override,
    )

    matched_sid = None
    for k in enrs_map:
        if k.lower() == norm_sid.lower():
            matched_sid = k
            break

    if not matched_sid:
        if manual_entries:
            matched_sid = norm_sid
            for pk in profiles:
                if pk.lower() == norm_sid.lower():
                    matched_sid = pk
                    break
            enrs_map[matched_sid] = []
            rosters_map[matched_sid] = dict(profiles.get(matched_sid) or {})
        else:
            raise KeyError(f"No enrolled academic records found for student '{norm_sid}'.")

    _merge_manual_grades_into_map(
        enr_by_sid=enrs_map,
        roster_by_sid=rosters_map,
        profiles=profiles,
        manual_entries=manual_entries,
        can_edit=False,
        allow_new_students_for_scope=None,
    )

    profile = profiles.get(matched_sid)
    if profile is None:
        for pk, pv in profiles.items():
            if pk.lower() == matched_sid.lower():
                profile = pv
                break

    policy = get_delinquency_policy()
    graph_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    offered_canon_codes: Set[str] = set()
    for _doc in all_courses:
        _bp = _doc.get("blueprint") if isinstance(_doc.get("blueprint"), dict) else {}
        _meta = _bp.get("metadata") if isinstance(_bp.get("metadata"), dict) else {}
        _code = str(_doc.get("course_code") or _meta.get("course_code") or "").strip()
        for _pc in (semestral_program_report._extract_course_programs(_doc) or ["BSEE"]):
            _g = _load_curriculum_graph_safe(_pc, graph_cache)
            _cc = _resolve_canonical_code(_code, _g)
            if _cc:
                offered_canon_codes.add(_cc)

    student_overrides = _load_transcript_overrides_readonly(
        target_student_id=matched_sid,
        overrides_override=overrides_override,
    )
    active_enrs, removed_courses = _filter_excluded_enrollments(
        enrs_map[matched_sid], student_overrides, graph_cache
    )
    notices = _load_delinquency_notices_readonly(
        target_student_id=matched_sid,
        notices_override=notices_override,
    )
    loa_records = _load_loa_records_readonly(
        target_student_id=matched_sid,
        loa_records_override=loa_records_override,
        include_revoked=True,
    )

    tor = _evaluate_student_tor(
        student_id=matched_sid,
        profile=profile,
        roster_entry=rosters_map.get(matched_sid) or {},
        enrollments=active_enrs,
        policy=policy,
        graph_cache=graph_cache,
        apply_survey_gate=True,
        offered_canon_codes=offered_canon_codes,
        loa_records=loa_records,
    )
    tor["removed_courses"] = removed_courses
    tor["removed_courses_count"] = len(removed_courses)
    tor["delinquency_notices"] = notices
    tor["delinquency_notices_count"] = len(notices)
    tor["scope"] = "student_self"
    tor["scope_label"] = f"Student Self-View ({matched_sid})"
    tor["can_manage_manual_grades"] = False
    tor["can_manage_loa"] = False
    tor["can_issue_delinquency_notice"] = False
    return tor
