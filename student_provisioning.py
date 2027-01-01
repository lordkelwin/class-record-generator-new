"""
Atomic Student Provisioning & Lifecycle Management Service.

Provides RBAC-enforced creation, editing, portal access toggling, and password
resetting for Student Monitoring records without mutating production data on
validation/conflict errors or leaking plaintext credentials into logs/storage.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import secrets
import string
from typing import Any, Callable, Dict, List, Optional, Tuple

from werkzeug.security import generate_password_hash

import auth
import cdio_iga_engine
import db_persistence
import session_tracker
import student_monitoring_engine
import student_store
import time_utils

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

CANONICAL_COE_PROGRAMS: List[str] = [
    "BSABE",
    "BSCE",
    "BSECE",
    "BSEE",
    "BSGE",
    "BSGeol",
    "BSME",
    "BSMine",
    "BSSE",
]

_PROGRAM_ALIAS_MAP: Dict[str, str] = {
    "ABE": "BSABE",
    "BSABE": "BSABE",
    "CE": "BSCE",
    "BSCE": "BSCE",
    "ECE": "BSECE",
    "BSECE": "BSECE",
    "EE": "BSEE",
    "BSEE": "BSEE",
    "GE": "BSGE",
    "BSGE": "BSGE",
    "GEO": "BSGeol",
    "BSGEO": "BSGeol",
    "GEOL": "BSGeol",
    "BSGEOL": "BSGeol",
    "ME": "BSME",
    "BSME": "BSME",
    "MINE": "BSMine",
    "BSMINE": "BSMine",
    "BSEM": "BSMine",
    "SE": "BSSE",
    "BSSE": "BSSE",
}

INSTITUTIONAL_EMAIL_DOMAIN = "@usep.edu.ph"
STUDENT_ID_COHORT_RE = re.compile(r"^\d{4}-\d{4,6}$")
_BASIC_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
_AY_RE = re.compile(r"^(\d{4})\s*-\s*(\d{4})$")

VALID_YEAR_LEVELS: List[str] = [
    "1st Year",
    "2nd Year",
    "3rd Year",
    "4th Year",
    "5th Year",
]

_YEAR_LEVEL_MAP: Dict[str, str] = {
    "1": "1st Year",
    "1st": "1st Year",
    "1st year": "1st Year",
    "first": "1st Year",
    "first year": "1st Year",
    "year 1": "1st Year",
    "2": "2nd Year",
    "2nd": "2nd Year",
    "2nd year": "2nd Year",
    "second": "2nd Year",
    "second year": "2nd Year",
    "year 2": "2nd Year",
    "3": "3rd Year",
    "3rd": "3rd Year",
    "3rd year": "3rd Year",
    "third": "3rd Year",
    "third year": "3rd Year",
    "year 3": "3rd Year",
    "4": "4th Year",
    "4th": "4th Year",
    "4th year": "4th Year",
    "fourth": "4th Year",
    "fourth year": "4th Year",
    "year 4": "4th Year",
    "5": "5th Year",
    "5th": "5th Year",
    "5th year": "5th Year",
    "fifth": "5th Year",
    "fifth year": "5th Year",
    "year 5": "5th Year",
}

_SEMESTER_MAP: Dict[str, str] = {
    "1": "1st Semester",
    "1st": "1st Semester",
    "1st sem": "1st Semester",
    "1st semester": "1st Semester",
    "first semester": "1st Semester",
    "2": "2nd Semester",
    "2nd": "2nd Semester",
    "2nd sem": "2nd Semester",
    "2nd semester": "2nd Semester",
    "second semester": "2nd Semester",
    "midyear": "Midyear Term",
    "midyear term": "Midyear Term",
    "summer": "Midyear Term",
    "summer term": "Midyear Term",
}

_TEMP_PW_SYMBOLS = "!@#$%^&*-_=+?"
_TEMP_PW_ALPHABET = string.ascii_uppercase + string.ascii_lowercase + string.digits + _TEMP_PW_SYMBOLS
_ALLOWED_SCOPE_ROLES = ("college", "program_head", "enrollment_adviser")

# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class StudentValidationError(ValueError):
    """Raised when student provisioning input fails validation (HTTP 400)."""

    def __init__(
        self,
        message: str,
        error_code: str = "validation_error",
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.error_code = str(error_code or "validation_error")
        self.details: Dict[str, Any] = dict(details or {})


class StudentConflictError(ValueError):
    """Raised when student ID/email collides with an existing record or staff account (HTTP 409)."""

    def __init__(
        self,
        message: str,
        error_code: str = "conflict",
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.error_code = str(error_code or "conflict")
        self.details: Dict[str, Any] = dict(details or {})


class StudentProvisioningError(RuntimeError):
    """Raised when persistence or post-save provisioning fails after rollback (HTTP 500)."""


# ---------------------------------------------------------------------------
# Internal Helpers
# ---------------------------------------------------------------------------


def _generate_temp_password(length: int = 14) -> str:
    """Generates a cryptographically random password containing upper, lower, digit, and symbol."""
    target_len = max(14, int(length))
    chars = [
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.digits),
        secrets.choice(_TEMP_PW_SYMBOLS),
    ]
    for _ in range(target_len - len(chars)):
        chars.append(secrets.choice(_TEMP_PW_ALPHABET))
    rng = secrets.SystemRandom()
    rng.shuffle(chars)
    return "".join(chars)


def _parse_bool(val: Any, default: bool = True) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    s = str(val).strip().lower()
    if s in ("true", "1", "yes", "on", "enabled"):
        return True
    if s in ("false", "0", "no", "off", "disabled"):
        return False
    return default


def _normalize_program_code(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        raise StudentValidationError(
            "Degree program code is required.",
            error_code="missing_program_code",
            details={"field": "program_code", "allowed_programs": list(CANONICAL_COE_PROGRAMS)},
        )
    key = re.sub(r"[^A-Za-z]", "", s).upper()
    if key in _PROGRAM_ALIAS_MAP:
        return _PROGRAM_ALIAS_MAP[key]
    norm_bs = cdio_iga_engine.normalize_program_bs(s)
    norm_key = re.sub(r"[^A-Za-z]", "", norm_bs).upper()
    if norm_key in _PROGRAM_ALIAS_MAP:
        return _PROGRAM_ALIAS_MAP[norm_key]
    raise StudentValidationError(
        f"Invalid degree program '{s}'. Must be one of: {', '.join(CANONICAL_COE_PROGRAMS)}.",
        error_code="invalid_program_code",
        details={"field": "program_code", "allowed_programs": list(CANONICAL_COE_PROGRAMS)},
    )


def _program_compare_key(code: Any) -> str:
    s = re.sub(r"[^A-Za-z]", "", str(code or "").strip()).upper()
    return _PROGRAM_ALIAS_MAP.get(s, s).upper()


def _program_in_allowed(prog_code: str, allowed_programs: List[str]) -> bool:
    target_key = _program_compare_key(prog_code)
    allowed_keys = {_program_compare_key(p) for p in (allowed_programs or []) if str(p).strip()}
    return bool(target_key and target_key in allowed_keys)


def _normalize_year_level(raw: Any) -> str:
    s = " ".join(str(raw or "").strip().split())
    if not s:
        raise StudentValidationError(
            "Year level is required (e.g., 1st Year through 5th Year).",
            error_code="missing_year_level",
            details={"field": "year_level", "allowed_year_levels": list(VALID_YEAR_LEVELS)},
        )
    low = s.lower()
    if low in _YEAR_LEVEL_MAP:
        return _YEAR_LEVEL_MAP[low]
    m = re.search(r"\b([1-5])(?:st|nd|rd|th)?\b", low)
    if m:
        return VALID_YEAR_LEVELS[int(m.group(1)) - 1]
    raise StudentValidationError(
        f"Invalid year level '{s}'. Must be one of: {', '.join(VALID_YEAR_LEVELS)}.",
        error_code="invalid_year_level",
        details={"field": "year_level", "allowed_year_levels": list(VALID_YEAR_LEVELS)},
    )


def _normalize_semester(raw: Any) -> str:
    s = " ".join(str(raw or "").strip().split())
    if not s:
        raise StudentValidationError(
            "Entry semester is required (1st Semester, 2nd Semester, or Midyear Term).",
            error_code="missing_entry_semester",
            details={"field": "entry_semester"},
        )
    low = s.lower()
    if low in _SEMESTER_MAP:
        return _SEMESTER_MAP[low]
    raise StudentValidationError(
        f"Invalid entry semester '{s}'. Must be 1st Semester, 2nd Semester, or Midyear Term.",
        error_code="invalid_entry_semester",
        details={"field": "entry_semester"},
    )


def _normalize_academic_year(raw: Any) -> str:
    s = " ".join(str(raw or "").strip().split())
    if not s:
        raise StudentValidationError(
            "Entry academic year is required (e.g., 2025-2026).",
            error_code="missing_entry_academic_year",
            details={"field": "entry_academic_year"},
        )
    m = _AY_RE.match(s)
    if not m:
        raise StudentValidationError(
            f"Invalid entry academic year '{s}'. Expected format YYYY-YYYY (e.g., 2025-2026).",
            error_code="invalid_entry_academic_year",
            details={"field": "entry_academic_year"},
        )
    y1, y2 = int(m.group(1)), int(m.group(2))
    if y2 != y1 + 1:
        raise StudentValidationError(
            f"Invalid entry academic year '{s}'. End year must be start year + 1 (e.g., {y1}-{y1 + 1}).",
            error_code="invalid_entry_academic_year",
            details={"field": "entry_academic_year"},
        )
    return f"{y1}-{y2}"


def _normalize_email(raw: Any, required: bool) -> str:
    email = str(raw or "").strip().lower()
    if not email:
        if required:
            raise StudentValidationError(
                f"Institutional email ({INSTITUTIONAL_EMAIL_DOMAIN}) is required when portal access is enabled.",
                error_code="missing_email",
                details={"field": "email"},
            )
        return ""
    if not _BASIC_EMAIL_RE.match(email) or not email.endswith(INSTITUTIONAL_EMAIL_DOMAIN):
        raise StudentValidationError(
            f"Email must be a valid USeP institutional address ending with {INSTITUTIONAL_EMAIL_DOMAIN}.",
            error_code="invalid_email_domain",
            details={"field": "email", "required_domain": INSTITUTIONAL_EMAIL_DOMAIN},
        )
    local_part = email.split("@", 1)[0].strip()
    if not local_part:
        raise StudentValidationError(
            f"Email must be a valid USeP institutional address ending with {INSTITUTIONAL_EMAIL_DOMAIN}.",
            error_code="invalid_email_domain",
            details={"field": "email", "required_domain": INSTITUTIONAL_EMAIL_DOMAIN},
        )
    return email


def _build_full_name(last_name: str, first_name: str, middle_name: str = "", suffix: str = "") -> str:
    given_parts = [p for p in (first_name.strip(), middle_name.strip()) if p]
    given = " ".join(given_parts)
    if last_name.strip() and given:
        full = f"{last_name.strip()}, {given}"
    else:
        full = last_name.strip() or given
    if suffix.strip():
        full = f"{full} {suffix.strip()}"
    return full.strip()


def _build_actor_dict(user: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "username": str(user.get("username") or "").strip(),
        "name": str(user.get("full_name") or user.get("name") or user.get("username") or "").strip(),
        "role": str(user.get("role") or "").strip(),
    }


def _sanitize_student(rec: Dict[str, Any]) -> Dict[str, Any]:
    clean = copy.deepcopy(rec)
    clean.pop("password_hash", None)
    clean.pop("temporary_password", None)
    pa = student_store.derive_portal_access_status(clean)
    clean["portal_access_enabled"] = pa["portal_access_enabled"]
    clean["portal_access_status"] = pa["portal_access_status"]
    return clean


def _resolve_scope(user: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    all_courses = student_monitoring_engine._load_all_courses_readonly()
    scope_info = student_monitoring_engine.resolve_monitoring_scope(user, all_courses)
    if scope_info.get("scope") not in _ALLOWED_SCOPE_ROLES:
        raise PermissionError("Forbidden: You do not have permission to manage student monitoring records.")
    return scope_info


def _check_auth_user_collision(email: str, student_id: str) -> None:
    users = auth._load_users() or {}
    email_low = str(email or "").strip().lower()
    sid_low = str(student_id or "").strip().lower()
    for uname, u in users.items():
        if not isinstance(u, dict):
            continue
        u_role = str(u.get("role") or "").strip().lower()
        if u_role == "student":
            continue
        u_uname = str(u.get("username") or uname or "").strip().lower()
        u_email = str(u.get("email") or "").strip().lower()
        if email_low and (u_email == email_low or u_uname == email_low):
            raise StudentConflictError(
                f"Email '{email}' belongs to an existing non-student account and cannot be assigned to a student.",
                error_code="non_student_account_collision",
                details={"field": "email"},
            )
        if sid_low and u_uname == sid_low:
            raise StudentConflictError(
                f"Identifier '{student_id}' collides with an existing non-student account username.",
                error_code="non_student_account_collision",
                details={"field": "student_id"},
            )


def _find_student_by_id(students: Dict[str, Dict[str, Any]], student_id: str) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    norm_low = student_store.normalize_student_id(student_id).lower()
    for k, rec in (students or {}).items():
        k_norm = student_store.normalize_student_id(str(rec.get("student_id") or k)).lower()
        if k_norm == norm_low:
            return k, rec
    return None, None


def _is_already_provisioned_student(rec: Dict[str, Any]) -> bool:
    return (
        str(rec.get("source") or "").strip().lower() == "manual_monitoring"
        or str(rec.get("credential_mode") or "").strip() in ("provisioned_temp_password", "custom_password")
        or bool(rec.get("has_custom_password"))
        or bool(rec.get("must_change_password"))
    )


def _delete_student_local_and_db(student_id: str) -> None:
    try:
        db_persistence.delete_student_from_db(student_id)
    except Exception as exc:
        logger.warning("Rollback delete_student_from_db failed for %s: %s", student_id, exc)
    if not student_store._is_firebase_enabled():
        with student_store._lock:
            path = student_store.STUDENTS_FILE
            if os.path.exists(path):
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, dict):
                        norm_low = student_store.normalize_student_id(student_id).lower()
                        to_del = [
                            k for k in data.keys()
                            if student_store.normalize_student_id(str(k)).lower() == norm_low
                        ]
                        for k in to_del:
                            data.pop(k, None)
                        tmp = f"{path}.tmp.{os.getpid()}"
                        with open(tmp, "w", encoding="utf-8") as f:
                            json.dump(data, f, indent=2, ensure_ascii=False)
                        os.replace(tmp, path)
                except Exception as exc:
                    logger.warning("Rollback local students.json cleanup failed for %s: %s", student_id, exc)


def _restore_or_rollback_student(student_id: str, prior_record: Optional[Dict[str, Any]]) -> None:
    if prior_record is None:
        _delete_student_local_and_db(student_id)
    else:
        try:
            student_store.save_single_student_record(prior_record)
        except Exception as exc:
            logger.warning("Rollback restore failed for %s: %s", student_id, exc)


def _get_student_effective_program(
    student_id: str,
    rec: Dict[str, Any],
    all_courses: List[Dict[str, Any]],
) -> str:
    explicit = str(rec.get("program_code") or "").strip()
    if explicit:
        try:
            return _normalize_program_code(explicit)
        except StudentValidationError:
            pass
    enr_map, _ = student_monitoring_engine._collect_student_enrollments_from_courses(
        all_courses, apply_survey_gate=False, target_student_id=student_id
    )
    enrs = enr_map.get(student_id) or []
    return student_monitoring_engine._infer_student_program(rec, enrs)


def _assert_student_in_scope(
    scope_info: Dict[str, Any],
    student_id: str,
    rec: Dict[str, Any],
    all_courses: List[Dict[str, Any]],
) -> str:
    prog = _get_student_effective_program(student_id, rec, all_courses)
    if scope_info["scope"] in ("program_head", "enrollment_adviser"):
        allowed = scope_info.get("allowed_programs") or []
        if not allowed or not _program_in_allowed(prog, allowed):
            raise PermissionError(
                f"Forbidden: Student '{student_id}' ({prog}) is outside your assigned degree program scope."
            )
    return prog


# ---------------------------------------------------------------------------
# Public API (4 Functions)
# ---------------------------------------------------------------------------


def create_monitoring_student(
    user: Dict[str, Any],
    payload: Dict[str, Any],
    *,
    provisioner_hook: Optional[Callable[[Dict[str, Any], Optional[str]], Any]] = None,
) -> Dict[str, Any]:
    """
    Creates (or links/provisions an unprovisioned legacy roster student) with RBAC enforcement,
    institutional email validation, collision guards, cryptographically random temp password,
    and compensating rollback if `provisioner_hook` or post-save fails.
    """
    scope_info = _resolve_scope(user)
    if not isinstance(payload, dict):
        raise StudentValidationError("Request payload must be a JSON object.")

    scope_name = scope_info["scope"]
    allowed_programs = list(scope_info.get("allowed_programs") or [])

    # Program RBAC check & default for single-program scoped roles
    raw_prog = str(payload.get("program_code") or "").strip()
    if scope_name in ("program_head", "enrollment_adviser"):
        if not allowed_programs:
            raise PermissionError("Forbidden: No degree program is assigned to your account.")
        if not raw_prog:
            if len(allowed_programs) == 1:
                raw_prog = allowed_programs[0]
            else:
                raise StudentValidationError(
                    "Degree program code is required because your account covers multiple programs.",
                    error_code="missing_program_code",
                    details={"field": "program_code", "allowed_programs": allowed_programs},
                )
        program_code = _normalize_program_code(raw_prog)
        if not _program_in_allowed(program_code, allowed_programs):
            raise PermissionError(
                f"Forbidden: Program '{program_code}' is outside your assigned degree program scope."
            )
    else:
        program_code = _normalize_program_code(raw_prog)

    # Validate Student ID
    raw_sid = str(payload.get("student_id") or "").strip()
    if not raw_sid:
        raise StudentValidationError(
            "Student ID is required.",
            error_code="missing_student_id",
            details={"field": "student_id"},
        )
    sid = student_store.normalize_student_id(raw_sid)
    if not sid:
        raise StudentValidationError(
            "Student ID is required.",
            error_code="missing_student_id",
            details={"field": "student_id"},
        )
    if not STUDENT_ID_COHORT_RE.match(sid) and not _parse_bool(payload.get("confirm_nonstandard_id"), default=False):
        raise StudentValidationError(
            f"Student ID '{sid}' does not match the standard YYYY-NNNNN format. Confirm to proceed.",
            error_code="nonstandard_id_confirmation_required",
            details={"field": "student_id", "student_id": sid, "expected_format": "YYYY-NNNNN"},
        )

    # Validate names
    last_name = " ".join(str(payload.get("last_name") or "").strip().split())
    first_name = " ".join(str(payload.get("first_name") or "").strip().split())
    middle_name = " ".join(str(payload.get("middle_name") or "").strip().split())
    suffix = " ".join(str(payload.get("suffix") or "").strip().split())
    if not last_name:
        raise StudentValidationError(
            "Last name is required.",
            error_code="missing_last_name",
            details={"field": "last_name"},
        )
    if not first_name:
        raise StudentValidationError(
            "First name is required.",
            error_code="missing_first_name",
            details={"field": "first_name"},
        )

    portal_access_enabled = _parse_bool(payload.get("portal_access_enabled"), default=True)
    email = _normalize_email(payload.get("email"), required=portal_access_enabled)
    year_level = _normalize_year_level(payload.get("year_level"))
    entry_academic_year = _normalize_academic_year(payload.get("entry_academic_year"))
    entry_semester = _normalize_semester(payload.get("entry_semester"))
    curriculum_version = " ".join(str(payload.get("curriculum_version") or "").strip().split())

    # Collision guards
    _check_auth_user_collision(email, sid)
    existing_students = student_store._load_students()
    matched_key, existing_rec = _find_student_by_id(existing_students, sid)

    # Duplicate email on a different student_id
    if email:
        for k, rec in existing_students.items():
            rec_sid = student_store.normalize_student_id(str(rec.get("student_id") or k))
            rec_email = str(rec.get("email") or "").strip().lower()
            if rec_email == email and rec_sid.lower() != sid.lower():
                raise StudentConflictError(
                    f"Email '{email}' is already registered to student '{rec_sid}'.",
                    error_code="duplicate_email",
                    details={"field": "email", "existing_student_id": rec_sid},
                )

    action = "created"
    prior_record: Optional[Dict[str, Any]] = None
    if existing_rec is not None:
        existing_email = str(existing_rec.get("email") or "").strip().lower()
        canonical_sid = str(existing_rec.get("student_id") or matched_key or sid).strip()
        if email and existing_email and existing_email != email:
            raise StudentConflictError(
                f"Student ID '{canonical_sid}' already exists with a different email address.",
                error_code="duplicate_student_id",
                details={"field": "student_id", "existing_student_id": canonical_sid},
            )
        if _is_already_provisioned_student(existing_rec):
            raise StudentConflictError(
                f"Student ID '{canonical_sid}' is already registered and provisioned.",
                error_code="duplicate_student_id",
                details={"field": "student_id", "existing_student_id": canonical_sid},
            )
        # Unprovisioned legacy roster student matching both ID & email -> link cleanly
        action = "linked_existing"
        prior_record = copy.deepcopy(existing_rec)
        sid = canonical_sid

    now_iso = time_utils.now_iso()
    now_pst = time_utils.format_pst(time_utils.now_manila())
    actor = _build_actor_dict(user)
    full_name = _build_full_name(last_name, first_name, middle_name, suffix)
    program_year = f"{program_code} {year_level}"

    if portal_access_enabled:
        temp_password: Optional[str] = _generate_temp_password(14)
        password_hash = generate_password_hash(temp_password)
        is_active = 1
        status_str = "active"
        portal_access_status = "Pending First Sign-In"
        delivery_method = "one_time_modal"
    else:
        temp_password = None
        # Generate an undisclosed random hash for new disabled records so default passwords never work
        password_hash = (
            existing_rec.get("password_hash")
            if (existing_rec and existing_rec.get("password_hash"))
            else generate_password_hash(_generate_temp_password(18))
        )
        is_active = 0
        status_str = "disabled"
        portal_access_status = "Disabled"
        delivery_method = "disabled"

    record: Dict[str, Any] = copy.deepcopy(existing_rec) if existing_rec else {}
    record.update({
        "student_id": sid,
        "username": sid,
        "password_hash": password_hash,
        "full_name": full_name,
        "last_name": last_name,
        "first_name": first_name,
        "middle_name": middle_name,
        "suffix": suffix,
        "email": email,
        "program_code": program_code,
        "year_level": year_level,
        "program_year": program_year,
        "entry_academic_year": entry_academic_year,
        "entry_semester": entry_semester,
        "curriculum_version": curriculum_version,
        "status": status_str,
        "is_active": is_active,
        "portal_access_enabled": portal_access_enabled,
        "portal_access_status": portal_access_status,
        "must_change_password": True,
        "credential_mode": "provisioned_temp_password",
        "has_custom_password": False,
        "role": "student",
        "source": "manual_monitoring",
        "created_by": actor,
        "created_at_pst": now_pst,
        "last_updated_at_pst": now_pst,
        "updated_by": actor,
    })
    record.setdefault("enrolled_courses", [])
    record.setdefault("signature_data", "")
    record.setdefault("created_at", now_iso)

    try:
        saved = student_store.save_single_student_record(record)
    except Exception as exc:
        _restore_or_rollback_student(sid, prior_record)
        raise StudentProvisioningError(f"Failed to save student record: {exc}") from exc

    sanitized = _sanitize_student(saved)

    if provisioner_hook is not None:
        try:
            provisioner_hook(copy.deepcopy(sanitized), temp_password)
        except Exception as exc:
            _restore_or_rollback_student(sid, prior_record)
            raise StudentProvisioningError(f"Provisioning hook failed and changes were rolled back: {exc}") from exc

    return {
        "success": True,
        "action": action,
        "student": sanitized,
        "provisioning": {
            "portal_access_enabled": bool(portal_access_enabled),
            "portal_access_status": portal_access_status,
            "google_oauth_enabled": bool(portal_access_enabled and bool(email)),
            "google_oauth_email": email,
            "temporary_password": temp_password,
            "must_change_password": bool(record["must_change_password"]),
            "portal_login_url": "/student/login",
            "delivery_method": delivery_method,
        },
    }


def update_monitoring_student(
    user: Dict[str, Any],
    student_id: str,
    payload: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Updates editable profile/academic metadata for a student inside the caller's RBAC scope,
    preserving credentials and original creation audit fields.
    """
    all_courses = student_monitoring_engine._load_all_courses_readonly()
    scope_info = student_monitoring_engine.resolve_monitoring_scope(user, all_courses)
    if scope_info.get("scope") not in _ALLOWED_SCOPE_ROLES:
        raise PermissionError("Forbidden: You do not have permission to update student records.")
    if not isinstance(payload, dict):
        raise StudentValidationError("Request payload must be a JSON object.")

    norm_sid = student_store.normalize_student_id(str(student_id or "").strip())
    if not norm_sid:
        raise KeyError("Student ID is required.")

    students = student_store._load_students()
    matched_key, existing = _find_student_by_id(students, norm_sid)
    if existing is None:
        raise KeyError(f"Student '{norm_sid}' was not found.")

    canonical_sid = str(existing.get("student_id") or matched_key or norm_sid).strip()
    current_prog = _assert_student_in_scope(scope_info, canonical_sid, existing, all_courses)

    updated = copy.deepcopy(existing)

    # Validate & apply editable fields
    if "program_code" in payload and str(payload.get("program_code") or "").strip():
        new_prog = _normalize_program_code(payload.get("program_code"))
        if scope_info["scope"] in ("program_head", "enrollment_adviser"):
            if not _program_in_allowed(new_prog, scope_info.get("allowed_programs") or []):
                raise PermissionError(
                    f"Forbidden: Program '{new_prog}' is outside your assigned degree program scope."
                )
        updated["program_code"] = new_prog
    else:
        updated["program_code"] = existing.get("program_code") or current_prog

    if "last_name" in payload:
        ln = " ".join(str(payload.get("last_name") or "").strip().split())
        if not ln:
            raise StudentValidationError("Last name cannot be empty.", error_code="missing_last_name", details={"field": "last_name"})
        updated["last_name"] = ln
    if "first_name" in payload:
        fn = " ".join(str(payload.get("first_name") or "").strip().split())
        if not fn:
            raise StudentValidationError("First name cannot be empty.", error_code="missing_first_name", details={"field": "first_name"})
        updated["first_name"] = fn
    if "middle_name" in payload:
        updated["middle_name"] = " ".join(str(payload.get("middle_name") or "").strip().split())
    if "suffix" in payload:
        updated["suffix"] = " ".join(str(payload.get("suffix") or "").strip().split())

    if "year_level" in payload and str(payload.get("year_level") or "").strip():
        updated["year_level"] = _normalize_year_level(payload.get("year_level"))
    if "entry_academic_year" in payload and str(payload.get("entry_academic_year") or "").strip():
        updated["entry_academic_year"] = _normalize_academic_year(payload.get("entry_academic_year"))
    if "entry_semester" in payload and str(payload.get("entry_semester") or "").strip():
        updated["entry_semester"] = _normalize_semester(payload.get("entry_semester"))
    if "curriculum_version" in payload:
        updated["curriculum_version"] = " ".join(str(payload.get("curriculum_version") or "").strip().split())

    if "email" in payload:
        pa_enabled = student_store.is_student_portal_active(existing)
        new_email = _normalize_email(payload.get("email"), required=pa_enabled)
        _check_auth_user_collision(new_email, canonical_sid)
        if new_email:
            for k, rec in students.items():
                rec_sid = student_store.normalize_student_id(str(rec.get("student_id") or k))
                rec_email = str(rec.get("email") or "").strip().lower()
                if rec_email == new_email and rec_sid.lower() != canonical_sid.lower():
                    raise StudentConflictError(
                        f"Email '{new_email}' is already registered to student '{rec_sid}'.",
                        error_code="duplicate_email",
                        details={"field": "email", "existing_student_id": rec_sid},
                    )
        updated["email"] = new_email

    # Rebuild derived display fields
    ln_val = str(updated.get("last_name") or "").strip()
    fn_val = str(updated.get("first_name") or "").strip()
    mn_val = str(updated.get("middle_name") or "").strip()
    sf_val = str(updated.get("suffix") or "").strip()
    if ln_val or fn_val:
        updated["full_name"] = _build_full_name(ln_val, fn_val, mn_val, sf_val)
    if updated.get("program_code") and updated.get("year_level"):
        updated["program_year"] = f"{updated['program_code']} {updated['year_level']}"

    # Strictly preserve immutable credential & creation audit fields
    for keep_key in (
        "password_hash",
        "created_by",
        "created_at_pst",
        "created_at",
        "credential_mode",
        "has_custom_password",
        "must_change_password",
        "enrolled_courses",
        "signature_data",
        "signature_updated_at",
        "assessment_acknowledgments",
        "syllabus_acknowledgments",
        "last_login",
        "password_set_at_pst",
    ):
        if keep_key in existing:
            updated[keep_key] = copy.deepcopy(existing[keep_key])

    updated["last_updated_at_pst"] = time_utils.format_pst(time_utils.now_manila())
    updated["updated_by"] = _build_actor_dict(user)

    saved = student_store.save_single_student_record(updated)
    return {"success": True, "student": _sanitize_student(saved)}


def set_student_portal_access(
    user: Dict[str, Any],
    student_id: str,
    enabled: bool,
) -> Dict[str, Any]:
    """
    Soft-enables or soft-disables portal access for a student inside the caller's RBAC scope.
    When disabled, immediately revokes all active sessions for that student.
    """
    all_courses = student_monitoring_engine._load_all_courses_readonly()
    scope_info = student_monitoring_engine.resolve_monitoring_scope(user, all_courses)
    if scope_info.get("scope") not in _ALLOWED_SCOPE_ROLES:
        raise PermissionError("Forbidden: You do not have permission to manage student portal access.")

    norm_sid = student_store.normalize_student_id(str(student_id or "").strip())
    if not norm_sid:
        raise KeyError("Student ID is required.")

    students = student_store._load_students()
    matched_key, existing = _find_student_by_id(students, norm_sid)
    if existing is None:
        raise KeyError(f"Student '{norm_sid}' was not found.")

    canonical_sid = str(existing.get("student_id") or matched_key or norm_sid).strip()
    _assert_student_in_scope(scope_info, canonical_sid, existing, all_courses)

    flag = bool(enabled)
    now_pst = time_utils.format_pst(time_utils.now_manila())
    actor = _build_actor_dict(user)

    updated = copy.deepcopy(existing)
    updated["portal_access_enabled"] = flag
    updated["is_active"] = 1 if flag else 0
    updated["status"] = "active" if flag else "disabled"
    pa = student_store.derive_portal_access_status(updated)
    updated["portal_access_status"] = pa["portal_access_status"]
    updated["portal_access_updated_at_pst"] = now_pst
    updated["portal_access_updated_by"] = actor
    updated["last_updated_at_pst"] = now_pst
    updated["updated_by"] = actor

    revoked_count = 0
    if not flag:
        acct_key = session_tracker.make_account_key("student", canonical_sid)
        revoked_count = int(session_tracker.revoke_other_sessions(acct_key, "") or 0)

    saved = student_store.save_single_student_record(updated)
    return {
        "success": True,
        "student": _sanitize_student(saved),
        "revoked_sessions": revoked_count,
    }


def reset_student_portal_access(
    user: Dict[str, Any],
    student_id: str,
    *,
    provisioner_hook: Optional[Callable[[Dict[str, Any], Optional[str]], Any]] = None,
) -> Dict[str, Any]:
    """
    Re-provisions a student's portal credentials with a fresh 14-char temporary password,
    enforces first-sign-in password change, re-enables portal access, revokes active sessions,
    and performs compensating rollback if `provisioner_hook` fails.
    """
    all_courses = student_monitoring_engine._load_all_courses_readonly()
    scope_info = student_monitoring_engine.resolve_monitoring_scope(user, all_courses)
    if scope_info.get("scope") not in _ALLOWED_SCOPE_ROLES:
        raise PermissionError("Forbidden: You do not have permission to reset student portal access.")

    norm_sid = student_store.normalize_student_id(str(student_id or "").strip())
    if not norm_sid:
        raise KeyError("Student ID is required.")

    students = student_store._load_students()
    matched_key, existing = _find_student_by_id(students, norm_sid)
    if existing is None:
        raise KeyError(f"Student '{norm_sid}' was not found.")

    canonical_sid = str(existing.get("student_id") or matched_key or norm_sid).strip()
    _assert_student_in_scope(scope_info, canonical_sid, existing, all_courses)

    email = _normalize_email(existing.get("email"), required=True)
    prior_record = copy.deepcopy(existing)
    temp_password = _generate_temp_password(14)
    now_pst = time_utils.format_pst(time_utils.now_manila())
    actor = _build_actor_dict(user)

    updated = copy.deepcopy(existing)
    updated["password_hash"] = generate_password_hash(temp_password)
    updated["must_change_password"] = True
    updated["credential_mode"] = "provisioned_temp_password"
    updated["has_custom_password"] = False
    updated["portal_access_enabled"] = True
    updated["is_active"] = 1
    updated["status"] = "active"
    updated["portal_access_status"] = "Pending First Sign-In"
    updated["portal_access_updated_at_pst"] = now_pst
    updated["portal_access_updated_by"] = actor
    updated["last_updated_at_pst"] = now_pst
    updated["updated_by"] = actor

    try:
        saved = student_store.save_single_student_record(updated)
    except Exception as exc:
        _restore_or_rollback_student(canonical_sid, prior_record)
        raise StudentProvisioningError(f"Failed to reset student portal access: {exc}") from exc

    sanitized = _sanitize_student(saved)

    if provisioner_hook is not None:
        try:
            provisioner_hook(copy.deepcopy(sanitized), temp_password)
        except Exception as exc:
            _restore_or_rollback_student(canonical_sid, prior_record)
            raise StudentProvisioningError(f"Provisioning hook failed and reset was rolled back: {exc}") from exc

    acct_key = session_tracker.make_account_key("student", canonical_sid)
    revoked_count = int(session_tracker.revoke_other_sessions(acct_key, "") or 0)

    return {
        "success": True,
        "student": sanitized,
        "revoked_sessions": revoked_count,
        "provisioning": {
            "portal_access_enabled": True,
            "portal_access_status": "Pending First Sign-In",
            "google_oauth_enabled": bool(email),
            "google_oauth_email": email,
            "temporary_password": temp_password,
            "must_change_password": True,
            "portal_login_url": "/student/login",
            "delivery_method": "one_time_modal",
        },
    }
