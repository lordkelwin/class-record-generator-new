"""
Cloud Firestore persistence backend for USeP OBE Pilot Deployment (Cloud Run + Firebase).

Activated transparently when `USE_FIREBASE=true` in environment / config.py.
Maps every operation from db_persistence.py onto Cloud Firestore collections:
  - app_users          (doc ID: lowercase username)
  - app_students       (doc ID: student_id)
  - courses            (doc ID: course_id)
  - survey_responses   (doc ID: {subject_id}__{student_id})
  - cqi_plans          (doc ID: course_id)
  - archived_cqi_cycles (doc ID: archive_id)
  - curriculum_master  (doc ID: bsee)
"""

import base64
import copy
import json
import logging
import os
import re
import secrets
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import config
import time_utils

COURSE_PAYLOAD_SOFT_LIMIT = 500_000
BLOB_CHUNK_MAX_BYTES = 350_000
BLOB_REF_PREFIX = "__blob_ref__:"
COL_SEMESTRAL_NARRATIVES = "semestral_report_narratives"

logger = logging.getLogger(__name__)

_FS_LOCK = threading.RLock()
_FS_CLIENT = None

# Short-lived thread-safe in-memory TTL cache to prevent repeated full-collection Firestore
# streams on concurrent saves / cell edits. Explicitly invalidated on writes.
_CACHE_LOCK = threading.RLock()
DEFAULT_CACHE_TTL_SECONDS = float(os.environ.get("FIRESTORE_CACHE_TTL_SECONDS", "20.0") or 20.0)
_USERS_CACHE: Optional[Tuple[float, int, Dict[str, Dict[str, Any]]]] = None
_STUDENTS_CACHE: Optional[Tuple[float, int, Dict[str, Dict[str, Any]]]] = None
_COURSES_CACHE: Dict[str, Tuple[float, int, Dict[str, Any]]] = {}
_NOTIFS_CACHE: Dict[str, Tuple[float, int, List[Dict[str, Any]]]] = {}
_ARCHIVED_CQI_CACHE: Optional[Tuple[float, int, List[Dict[str, Any]]]] = None
_ATTENDANCE_CACHE: Dict[str, Tuple[float, int, Dict[str, Any]]] = {}
_ATTENDANCE_LIST_CACHE: Dict[str, Tuple[float, int, List[Dict[str, Any]]]] = {}
_ASSESSMENT_UPLOADS_CACHE: Dict[str, Tuple[float, int, List[Dict[str, Any]]]] = {}
_ASSESSMENT_UPLOAD_ITEM_CACHE: Dict[str, Tuple[float, int, Dict[str, Any]]] = {}
_MANUAL_GRADES_CACHE: Dict[str, Tuple[float, int, List[Dict[str, Any]]]] = {}
_TRANSCRIPT_OVERRIDES_CACHE: Dict[str, Tuple[float, int, List[Dict[str, Any]]]] = {}
_DELINQUENCY_NOTICES_CACHE: Dict[str, Tuple[float, int, List[Dict[str, Any]]]] = {}
_loa_records_cache: Dict[str, Tuple[float, int, List[Dict[str, Any]]]] = {}
_semestral_narratives_cache: Dict[str, Tuple[float, int, List[Dict[str, Any]]]] = {}
_COURSE_CHUNK_META: Dict[str, int] = {}


def invalidate_users_cache() -> None:
    """Clears the in-memory users TTL cache."""
    global _USERS_CACHE
    with _CACHE_LOCK:
        _USERS_CACHE = None


def invalidate_students_cache() -> None:
    """Clears the in-memory students TTL cache."""
    global _STUDENTS_CACHE
    with _CACHE_LOCK:
        _STUDENTS_CACHE = None


def invalidate_course_cache(course_id: Optional[str] = None) -> None:
    """Clears cached course entry for course_id, or all courses when course_id is None."""
    with _CACHE_LOCK:
        if course_id is None:
            _COURSES_CACHE.clear()
        else:
            cid = str(course_id or "").strip()
            if cid:
                _COURSES_CACHE.pop(cid, None)
                _COURSES_CACHE.pop(_safe_doc_id(cid), None)


def invalidate_notifications_cache(recipient_username: Optional[str] = None) -> None:
    """Clears cached user notifications for recipient_username, or all users when None."""
    with _CACHE_LOCK:
        if recipient_username is None:
            _NOTIFS_CACHE.clear()
        else:
            uname = str(recipient_username or "").strip().lower()
            if uname:
                _NOTIFS_CACHE.pop(uname, None)


def invalidate_archived_cqi_cache() -> None:
    """Clears the in-memory archived CQI cycles TTL cache."""
    global _ARCHIVED_CQI_CACHE
    with _CACHE_LOCK:
        _ARCHIVED_CQI_CACHE = None


def invalidate_attendance_cache(
    session_id: Optional[str] = None, course_id: Optional[str] = None
) -> None:
    """Clears cached attendance session entries."""
    with _CACHE_LOCK:
        if session_id is None and course_id is None:
            _ATTENDANCE_CACHE.clear()
            _ATTENDANCE_LIST_CACHE.clear()
            return
        if session_id is not None:
            sid = str(session_id or "").strip()
            if sid:
                _ATTENDANCE_CACHE.pop(sid, None)
                _ATTENDANCE_CACHE.pop(_safe_doc_id(sid), None)
        if course_id is not None:
            cid = str(course_id or "").strip()
            if cid:
                _ATTENDANCE_LIST_CACHE.pop(cid, None)
        else:
            _ATTENDANCE_LIST_CACHE.clear()
        _ATTENDANCE_LIST_CACHE.pop("__all__", None)


def invalidate_assessment_uploads_cache(
    course_id: Optional[str] = None, upload_id: Optional[str] = None
) -> None:
    """Clears cached assessment upload metadata for course_id/upload_id, or all when None."""
    with _CACHE_LOCK:
        if course_id is None and upload_id is None:
            _ASSESSMENT_UPLOADS_CACHE.clear()
            _ASSESSMENT_UPLOAD_ITEM_CACHE.clear()
            return
        if upload_id is not None:
            uid = str(upload_id or "").strip()
            if uid:
                _ASSESSMENT_UPLOAD_ITEM_CACHE.pop(uid, None)
                _ASSESSMENT_UPLOAD_ITEM_CACHE.pop(_safe_doc_id(uid), None)
        if course_id is not None:
            cid = str(course_id or "").strip()
            if cid:
                _ASSESSMENT_UPLOADS_CACHE.pop(cid, None)
        else:
            _ASSESSMENT_UPLOADS_CACHE.clear()
        _ASSESSMENT_UPLOADS_CACHE.pop("__all__", None)


def invalidate_manual_grades_cache(student_id: Optional[str] = None) -> None:
    """Clears cached manual grade overlay entries for student_id, or all when None."""
    with _CACHE_LOCK:
        if student_id is None:
            _MANUAL_GRADES_CACHE.clear()
            return
        sid = str(student_id or "").strip()
        if sid:
            _MANUAL_GRADES_CACHE.pop(sid, None)
            _MANUAL_GRADES_CACHE.pop(sid.lower(), None)
        _MANUAL_GRADES_CACHE.pop("__all__", None)


def invalidate_transcript_overrides_cache(student_id: Optional[str] = None) -> None:
    """Clears cached transcript override entries for student_id, or all when None."""
    with _CACHE_LOCK:
        if student_id is None:
            _TRANSCRIPT_OVERRIDES_CACHE.clear()
            return
        sid = str(student_id or "").strip()
        if sid:
            _TRANSCRIPT_OVERRIDES_CACHE.pop(sid, None)
            _TRANSCRIPT_OVERRIDES_CACHE.pop(sid.lower(), None)
        _TRANSCRIPT_OVERRIDES_CACHE.pop("__all__", None)


def invalidate_delinquency_notices_cache(student_id: Optional[str] = None) -> None:
    """Clears cached delinquency notice entries for student_id, or all when None."""
    with _CACHE_LOCK:
        if student_id is None:
            _DELINQUENCY_NOTICES_CACHE.clear()
            return
        sid = str(student_id or "").strip()
        if sid:
            _DELINQUENCY_NOTICES_CACHE.pop(sid, None)
            _DELINQUENCY_NOTICES_CACHE.pop(sid.lower(), None)
        _DELINQUENCY_NOTICES_CACHE.pop("__all__", None)


def invalidate_loa_cache(student_id: Optional[str] = None) -> None:
    """Clears cached student LOA record entries for student_id, or all when None."""
    with _CACHE_LOCK:
        if student_id is None:
            _loa_records_cache.clear()
            return
        sid = str(student_id or "").strip()
        if sid:
            _loa_records_cache.pop(sid, None)
            _loa_records_cache.pop(sid.lower(), None)
        _loa_records_cache.pop("__all__", None)


def invalidate_semestral_narratives_cache(narrative_key: Optional[str] = None) -> None:
    """Clears cached semestral report narrative entries for narrative_key, or all when None."""
    with _CACHE_LOCK:
        if narrative_key is None:
            _semestral_narratives_cache.clear()
            return
        nkey = str(narrative_key or "").strip()
        if nkey:
            _semestral_narratives_cache.pop(nkey, None)
            _semestral_narratives_cache.pop(f"__key__:{nkey}", None)
            _semestral_narratives_cache.pop(_safe_doc_id(nkey), None)
            prog_prefix = nkey.split("__", 1)[0].strip().upper()
            if prog_prefix:
                _semestral_narratives_cache.pop(f"__prog__:{prog_prefix}", None)
        _semestral_narratives_cache.pop("__all__", None)


def invalidate_all_caches() -> None:
    """Clears all Firestore in-memory TTL caches."""
    global _USERS_CACHE, _STUDENTS_CACHE, _ARCHIVED_CQI_CACHE
    with _CACHE_LOCK:
        _USERS_CACHE = None
        _STUDENTS_CACHE = None
        _ARCHIVED_CQI_CACHE = None
        _COURSES_CACHE.clear()
        _NOTIFS_CACHE.clear()
        _ATTENDANCE_CACHE.clear()
        _ATTENDANCE_LIST_CACHE.clear()
        _ASSESSMENT_UPLOADS_CACHE.clear()
        _ASSESSMENT_UPLOAD_ITEM_CACHE.clear()
        _MANUAL_GRADES_CACHE.clear()
        _TRANSCRIPT_OVERRIDES_CACHE.clear()
        _DELINQUENCY_NOTICES_CACHE.clear()
        invalidate_loa_cache()
        invalidate_semestral_narratives_cache()
        _COURSE_CHUNK_META.clear()


def set_firestore_client_for_tests(client: Any) -> None:
    """Allows unit tests to inject an in-memory/mock Firestore client."""
    global _FS_CLIENT
    with _FS_LOCK:
        _FS_CLIENT = client
    invalidate_all_caches()


def _get_db():
    """Returns a thread-safe Cloud Firestore Client singleton (via firebase-admin or google-cloud-firestore)."""
    global _FS_CLIENT
    with _FS_LOCK:
        if _FS_CLIENT is not None:
            return _FS_CLIENT

        proj = getattr(config, "FIREBASE_PROJECT_ID", "") or "faculty-student-studio-usep"
        bucket = getattr(config, "FIREBASE_STORAGE_BUCKET", "") or f"{proj}.firebasestorage.app"
        db_id = getattr(config, "FIRESTORE_DATABASE_ID", "(default)") or "(default)"

        try:
            import firebase_admin
            from firebase_admin import firestore as fb_firestore

            if not firebase_admin._apps:
                firebase_admin.initialize_app(options={
                    "projectId": proj,
                    "storageBucket": bucket,
                })
            try:
                _FS_CLIENT = fb_firestore.client(database_id=db_id)
            except TypeError:
                _FS_CLIENT = fb_firestore.client()
            return _FS_CLIENT
        except ImportError:
            from google.cloud import firestore

            kwargs: Dict[str, Any] = {"project": proj}
            if db_id and db_id != "(default)":
                kwargs["database"] = db_id
            _FS_CLIENT = firestore.Client(**kwargs)
            return _FS_CLIENT


def _safe_doc_id(raw: str) -> str:
    return re.sub(r"[/\\\s]+", "_", str(raw or "").strip()) or "_empty_"


def _norm_survey_sid(student_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", str(student_id or "")).lower()


def _sid_digits(student_id: str) -> str:
    return re.sub(r"\D", "", str(student_id or ""))


def aggregate_course_surveys_from_dicts(
    subject_id: str,
    rows: List[Dict[str, Any]],
    clos: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Shared pure-Python Course Exit Survey aggregator used by both SQLite & Firestore."""
    sub_clean = str(subject_id or "").strip()
    completed = [r for r in (rows or []) if r.get("is_completed", True)]
    completed.sort(key=lambda r: str(r.get("submitted_at") or ""), reverse=True)

    clo_buckets: Dict[str, List[float]] = {}
    gen_buckets: Dict[str, List[float]] = {}
    anchor_buckets: Dict[str, List[float]] = {}
    challenging_list: List[str] = []
    comments_list: List[Dict[str, str]] = []

    for r in completed:
        for cid, val in (r.get("clo_ratings") or {}).items():
            try:
                clo_buckets.setdefault(str(cid).upper(), []).append(float(val))
            except (TypeError, ValueError):
                pass
        for gk, val in (r.get("general_ratings") or {}).items():
            try:
                gen_buckets.setdefault(str(gk), []).append(float(val))
            except (TypeError, ValueError):
                pass
        for ak, val in (r.get("cqi_anchors") or {}).items():
            try:
                anchor_buckets.setdefault(str(ak), []).append(float(val))
            except (TypeError, ValueError):
                pass

        chal = str(r.get("challenging_topics") or "").strip()
        if chal:
            challenging_list.append(chal)

        cmt = str(r.get("comments") or "").strip()
        if cmt:
            comments_list.append({
                "comment": cmt,
                "challenging_topics": chal,
                "submitted_at": str(r.get("submitted_at") or ""),
            })
        elif chal:
            comments_list.append({
                "comment": f"[Challenging Topics/CLOs] {chal}",
                "challenging_topics": chal,
                "submitted_at": str(r.get("submitted_at") or ""),
            })

    clo_desc_map = {
        str(c.get("co_id") or "").upper(): str(c.get("description") or "")
        for c in (clos or []) if isinstance(c, dict) and c.get("co_id")
    }
    ordered_cids = list(clo_desc_map.keys()) + [
        k for k in sorted(clo_buckets.keys()) if k not in clo_desc_map
    ]

    clo_summary = []
    for cid in ordered_cids:
        vals = clo_buckets.get(cid, [])
        avg_r = round(sum(vals) / len(vals), 2) if vals else None
        clo_summary.append({
            "co_id": cid,
            "description": clo_desc_map.get(cid, ""),
            "responses_count": len(vals),
            "avg_rating": avg_r,
            "pct_equivalent": round((avg_r / 5.0) * 100.0, 1) if avg_r is not None else None,
        })

    general_summary = {
        k: {"responses_count": len(v), "avg_rating": round(sum(v) / len(v), 2) if v else None}
        for k, v in gen_buckets.items()
    }
    cqi_anchors_summary = {
        ak: {"responses_count": len(v), "avg_rating": round(sum(v) / len(v), 2) if v else None}
        for ak, v in anchor_buckets.items()
    }
    all_vals = [x for vals in list(clo_buckets.values()) + list(gen_buckets.values()) for x in vals]
    overall_avg = round(sum(all_vals) / len(all_vals), 2) if all_vals else None

    return {
        "subject_id": sub_clean,
        "total_responses": len(completed),
        "overall_avg_rating": overall_avg,
        "clo_ratings_summary": clo_summary,
        "general_ratings_summary": general_summary,
        "cqi_anchors_summary": cqi_anchors_summary,
        "challenging_topics": challenging_list,
        "comments": comments_list,
    }


# ==============================================================================
# USERS CRUD (Firestore collection: app_users)
# ==============================================================================

def _derive_is_enrollment_adviser(data: Dict[str, Any]) -> bool:
    if "is_enrollment_adviser" in data and data.get("is_enrollment_adviser") is not None:
        return bool(data.get("is_enrollment_adviser"))
    role = str(data.get("role") or "").strip().lower()
    w_roles = {str(r).strip().lower() for r in (data.get("workflow_roles") or []) if str(r).strip()}
    return role == "enrollment_adviser" or ("enrollment_adviser" in w_roles)


def load_users_from_db() -> Dict[str, Dict[str, Any]]:
    global _USERS_CACHE
    db = _get_db()
    db_ident = id(db)
    now = time.monotonic()
    with _CACHE_LOCK:
        if _USERS_CACHE is not None:
            exp, cached_db_id, cached_data = _USERS_CACHE
            if cached_db_id == db_ident and exp > now:
                return copy.deepcopy(cached_data)

    out: Dict[str, Dict[str, Any]] = {}
    for snap in db.collection("app_users").stream():
        data = snap.to_dict() or {}
        uname = str(data.get("username") or snap.id).strip()
        if uname:
            data["is_enrollment_adviser"] = _derive_is_enrollment_adviser(data)
            out[uname] = data
    with _CACHE_LOCK:
        _USERS_CACHE = (time.monotonic() + DEFAULT_CACHE_TTL_SECONDS, db_ident, copy.deepcopy(out))
    return out


def save_user_to_db(u: Dict[str, Any]) -> None:
    username = str(u.get("username") or "").strip()
    if not username:
        return
    db = _get_db()
    now_iso = time_utils.now_iso()
    payload = copy.deepcopy(u)
    payload.setdefault("created_at", now_iso)
    payload["updated_at"] = now_iso
    payload["username"] = username
    payload["is_enrollment_adviser"] = _derive_is_enrollment_adviser(payload)
    db.collection("app_users").document(_safe_doc_id(username.lower())).set(payload)
    invalidate_users_cache()


def delete_user_from_db(username: str) -> bool:
    uname = str(username or "").strip().lower()
    if not uname:
        return False
    db = _get_db()
    ref = db.collection("app_users").document(_safe_doc_id(uname))
    existed = ref.get().exists
    ref.delete()
    if not existed:
        for snap in db.collection("app_users").stream():
            d = snap.to_dict() or {}
            if str(d.get("username") or "").strip().lower() == uname:
                snap.reference.delete()
                existed = True
    invalidate_users_cache()
    return existed


def save_users_dict_to_db(users_dict: Dict[str, Dict[str, Any]], purge_missing: bool = True) -> None:
    db = _get_db()
    now_iso = time_utils.now_iso()
    col = db.collection("app_users")
    valid_ids = {_safe_doc_id((u.get("username") or k).strip().lower()) for k, u in (users_dict or {}).items() if (u.get("username") or k).strip()}

    if purge_missing and valid_ids:
        for snap in col.stream():
            if snap.id not in valid_ids:
                snap.reference.delete()

    batch = db.batch()
    ops = 0
    for uname, u in (users_dict or {}).items():
        username = str(u.get("username") or uname).strip()
        if not username:
            continue
        payload = copy.deepcopy(u)
        payload["username"] = username
        payload["is_enrollment_adviser"] = _derive_is_enrollment_adviser(payload)
        payload.setdefault("created_at", now_iso)
        payload["updated_at"] = now_iso
        batch.set(col.document(_safe_doc_id(username.lower())), payload)
        ops += 1
        if ops >= 400:
            batch.commit()
            batch = db.batch()
            ops = 0
    if ops:
        batch.commit()
    invalidate_users_cache()


# ==============================================================================
# STUDENTS CRUD (Firestore collection: app_students)
# ==============================================================================

def _apply_legacy_student_defaults(data: Dict[str, Any]) -> Dict[str, Any]:
    data.setdefault("status", "active")
    if "is_active" not in data or data.get("is_active") is None:
        st_low = str(data.get("status") or "active").strip().lower()
        data["is_active"] = 0 if st_low in ("inactive", "disabled", "suspended") else 1
    if "portal_access_enabled" not in data or data.get("portal_access_enabled") is None:
        is_act = data.get("is_active", 1)
        st_low = str(data.get("status") or "active").strip().lower()
        data["portal_access_enabled"] = not (
            is_act in (0, False, "0", "false") or st_low in ("inactive", "disabled", "suspended")
        )
    data.setdefault("role", "student")
    return data


def load_students_from_db() -> Dict[str, Dict[str, Any]]:
    global _STUDENTS_CACHE
    db = _get_db()
    db_ident = id(db)
    now = time.monotonic()
    with _CACHE_LOCK:
        if _STUDENTS_CACHE is not None:
            exp, cached_db_id, cached_data = _STUDENTS_CACHE
            if cached_db_id == db_ident and exp > now:
                return copy.deepcopy(cached_data)

    out: Dict[str, Dict[str, Any]] = {}
    for snap in db.collection("app_students").stream():
        data = snap.to_dict() or {}
        sid = str(data.get("student_id") or snap.id).strip()
        if sid:
            data["student_id"] = sid
            _apply_legacy_student_defaults(data)
            out[sid] = data
    with _CACHE_LOCK:
        _STUDENTS_CACHE = (time.monotonic() + DEFAULT_CACHE_TTL_SECONDS, db_ident, copy.deepcopy(out))
    return out


def get_student_by_id(student_id: str) -> Optional[Dict[str, Any]]:
    """Fetches a single student record by student_id from Firestore (case-insensitive)."""
    sid = str(student_id or "").strip()
    if not sid:
        return None
    students = load_students_from_db()
    if sid in students:
        return students[sid]
    sid_low = sid.lower()
    sid_norm = re.sub(r"\s*-\s*", "-", sid_low)
    for k, v in students.items():
        k_norm = re.sub(r"\s*-\s*", "-", str(k).strip().lower())
        if str(k).strip().lower() == sid_low or k_norm == sid_norm:
            return v
    return None


def save_student_to_db(student: Dict[str, Any]) -> Dict[str, Any]:
    """Saves/merges a single student document in Firestore `app_students` without purging others."""
    if not isinstance(student, dict):
        raise ValueError("student must be a dict")
    sid = str(student.get("student_id") or "").strip()
    if not sid:
        raise ValueError("student_id is required")
    db = _get_db()
    now_iso = time_utils.now_iso()
    payload = copy.deepcopy(student)
    payload["student_id"] = sid
    payload.setdefault("username", sid)
    payload["updated_at"] = now_iso
    payload.pop("profile_meta_json", None)

    ref = db.collection("app_students").document(_safe_doc_id(sid))
    ref.set(payload, merge=True)
    invalidate_students_cache()
    return _apply_legacy_student_defaults(payload)


def delete_student_from_db(student_id: str) -> bool:
    sid = str(student_id or "").strip()
    if not sid:
        return False
    db = _get_db()
    ref = db.collection("app_students").document(_safe_doc_id(sid))
    existed = ref.get().exists
    ref.delete()
    invalidate_students_cache()
    return existed


def disenroll_student_from_course_db(student_id: str, course_id: str) -> bool:
    sid = str(student_id or "").strip()
    cid = str(course_id or "").strip()
    if not sid or not cid:
        return False
    db = _get_db()
    ref = db.collection("app_students").document(_safe_doc_id(sid))
    snap = ref.get()
    if snap.exists:
        data = snap.to_dict() or {}
        enrolled = data.get("enrolled_courses") or []
        data["enrolled_courses"] = [c for c in enrolled if str(c).strip().lower() != cid.lower()]
        data["updated_at"] = time_utils.now_iso()
        ref.set(data)
    invalidate_students_cache()
    return True


def save_students_dict_to_db(students_dict: Dict[str, Dict[str, Any]], purge_missing: bool = True) -> None:
    db = _get_db()
    now_iso = time_utils.now_iso()
    col = db.collection("app_students")
    valid_ids = {_safe_doc_id(str(s.get("student_id") or k).strip()) for k, s in (students_dict or {}).items() if str(s.get("student_id") or k).strip()}

    if purge_missing and valid_ids:
        for snap in col.stream():
            if snap.id not in valid_ids:
                snap.reference.delete()

    batch = db.batch()
    ops = 0
    for sid, s in (students_dict or {}).items():
        student_id = str(s.get("student_id") or sid).strip()
        if not student_id:
            continue
        payload = copy.deepcopy(s)
        payload["student_id"] = student_id
        payload.setdefault("username", student_id)
        payload.setdefault("created_at", now_iso)
        payload["updated_at"] = now_iso
        payload.pop("profile_meta_json", None)
        batch.set(col.document(_safe_doc_id(student_id)), payload, merge=True)
        ops += 1
        if ops >= 400:
            batch.commit()
            batch = db.batch()
            ops = 0
    if ops:
        batch.commit()
    invalidate_students_cache()


def get_enrolled_students_for_course(
    course_id: str,
    section: str = "",
    program_code: str = "",
    exclude_student_ids: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    cid = str(course_id or "").strip()
    sec = str(section or "").strip()
    prog = str(program_code or "").strip().upper()
    excluded = {str(x).strip().lower() for x in (exclude_student_ids or []) if str(x).strip()}

    sec_tokens = [s.strip() for s in sec.split(",") if s.strip()]
    sec_variants = set()
    for s in sec_tokens:
        sec_variants.add(s.upper())
        clean = re.sub(r"^(BSEE|BSCE|BSCpE|BSECE|BSME|EE)\s*", "", s, flags=re.I).strip().upper()
        if clean:
            sec_variants.add(clean)
            sec_variants.add(f"EE {clean}")
            sec_variants.add(f"BSEE {clean}")
            if prog:
                sec_variants.add(f"{prog} {clean}")

    course_doc = load_course_from_db(cid) or {}
    bp_students = ((course_doc.get("blueprint") or {}).get("students") or [])
    bp_scores_by_sid = {
        str(st.get("student_id") or "").strip().lower(): (st.get("scores") or {})
        for st in bp_students if isinstance(st, dict) and st.get("student_id")
    }

    all_students = load_students_from_db()
    matched: List[Dict[str, Any]] = []
    for sid, st in all_students.items():
        if sid.lower() in excluded:
            continue
        enrolled = [str(x).strip() for x in (st.get("enrolled_courses") or [])]
        prog_yr = str(st.get("program_year") or "").strip().upper()
        in_enrolled = cid in enrolled
        in_bp = sid.lower() in bp_scores_by_sid
        in_sec = bool(sec_variants and any(v == prog_yr or v in prog_yr for v in sec_variants))
        if not (in_enrolled or in_bp or in_sec):
            continue

        all_acks = st.get("assessment_acknowledgments") or {}
        course_acks = all_acks.get(cid, {}) if isinstance(all_acks, dict) else {}
        matched.append({
            "student_id": sid,
            "username": st.get("username") or sid,
            "full_name": st.get("full_name") or sid,
            "first_name": st.get("first_name") or "",
            "last_name": st.get("last_name") or "",
            "email": st.get("email") or "",
            "program_year": st.get("program_year") or "",
            "scores": bp_scores_by_sid.get(sid.lower(), {}),
            "assessment_acknowledgments": course_acks,
        })

    matched.sort(key=lambda x: (x.get("last_name") or "", x.get("first_name") or "", x.get("student_id") or ""))
    return matched


# ==============================================================================
# COURSES CRUD (Firestore collection: courses + courses/<cid>/blobs chunking)
# ==============================================================================

def _json_byte_len(obj: Any) -> int:
    return len(json.dumps(obj, default=str).encode("utf-8"))


def _dedupe_course_payload(payload: Dict[str, Any]) -> None:
    """Keep one canonical lightweight copy of student_acknowledgments & tos in Firestore."""
    pwf = payload.get("workflow") if isinstance(payload.get("workflow"), dict) else None
    pbp = payload.get("blueprint") if isinstance(payload.get("blueprint"), dict) else None

    acks = payload.get("student_acknowledgments")
    if not isinstance(acks, list) or not acks:
        if pwf and isinstance(pwf.get("student_acknowledgments"), list) and pwf["student_acknowledgments"]:
            acks = copy.deepcopy(pwf["student_acknowledgments"])
        elif pbp and isinstance(pbp.get("student_acknowledgments"), list) and pbp["student_acknowledgments"]:
            acks = copy.deepcopy(pbp["student_acknowledgments"])
    if isinstance(acks, list):
        payload["student_acknowledgments"] = acks

    if pwf is not None:
        pwf.pop("student_acknowledgments", None)
    if pbp is not None:
        pbp.pop("student_acknowledgments", None)
        if "tos" in payload and "tos" in pbp:
            pbp.pop("tos", None)


def _split_oversized_blob_entries(blobs: Dict[str, Any], cid: str) -> Dict[str, Any]:
    """Ensure every single entry in blobs fits well within BLOB_CHUNK_MAX_BYTES."""
    out: Dict[str, Any] = {}
    for k, v in blobs.items():
        probe = {"course_id": cid, "chunk_index": 0, "items": {k: v}}
        if _json_byte_len(probe) <= BLOB_CHUNK_MAX_BYTES:
            out[k] = v
            continue
        if isinstance(v, str):
            part_keys: List[str] = []
            step = 200_000
            for idx, start in enumerate(range(0, len(v), step)):
                pk = f"{k}__part_{idx}"
                out[pk] = v[start:start + step]
                part_keys.append(pk)
            out[k] = {"__split_str__": part_keys}
        elif isinstance(v, list):
            part_keys = []
            cur_slice: List[Any] = []
            part_idx = 0
            for item in v:
                cand = cur_slice + [item]
                pk = f"{k}__lpart_{part_idx}"
                if cur_slice and _json_byte_len({"course_id": cid, "chunk_index": 0, "items": {pk: cand}}) > BLOB_CHUNK_MAX_BYTES:
                    out[pk] = cur_slice
                    part_keys.append(pk)
                    part_idx += 1
                    cur_slice = [item]
                else:
                    cur_slice = cand
            if cur_slice or not part_keys:
                pk = f"{k}__lpart_{part_idx}"
                out[pk] = cur_slice
                part_keys.append(pk)
            out[k] = {"__split_list__": part_keys}
        else:
            out[k] = v
    return out


def _pack_blob_chunks(blobs: Dict[str, Any], cid: str) -> List[Dict[str, Any]]:
    """Pack externalized blobs into <= BLOB_CHUNK_MAX_BYTES Firestore chunk documents."""
    normalized = _split_oversized_blob_entries(blobs, cid)
    chunks: List[Dict[str, Any]] = []
    cur_items: Dict[str, Any] = {}
    for k, v in normalized.items():
        candidate = dict(cur_items)
        candidate[k] = v
        chunk_idx = len(chunks)
        probe = {"course_id": cid, "chunk_index": chunk_idx, "items": candidate}
        if cur_items and _json_byte_len(probe) > BLOB_CHUNK_MAX_BYTES:
            chunks.append({"course_id": cid, "chunk_index": chunk_idx, "items": cur_items})
            cur_items = {k: v}
        else:
            cur_items = candidate
    if cur_items:
        chunks.append({"course_id": cid, "chunk_index": len(chunks), "items": cur_items})
    return chunks


def _externalize_course_blobs(payload: Dict[str, Any], cid: str) -> List[Dict[str, Any]]:
    """
    When payload exceeds COURSE_PAYLOAD_SOFT_LIMIT (500 KB), externalize large blobs
    into chunked documents and leave lightweight __blob_ref__ markers on payload.
    """
    blobs: Dict[str, Any] = {}

    if _json_byte_len(payload) > COURSE_PAYLOAD_SOFT_LIMIT:
        # 1. Extract signature_data strings from student_acknowledgments
        acks = payload.get("student_acknowledgments")
        if isinstance(acks, list):
            for idx, ack in enumerate(acks):
                if isinstance(ack, dict):
                    sig = ack.get("signature_data")
                    if isinstance(sig, str) and len(sig) > 0:
                        key = f"ack_sig:{idx}"
                        blobs[key] = sig
                        ack["signature_data"] = f"{BLOB_REF_PREFIX}{key}"
        if _json_byte_len(payload) > COURSE_PAYLOAD_SOFT_LIMIT and isinstance(payload.get("student_acknowledgments"), list):
            blobs["student_acknowledgments_list"] = payload["student_acknowledgments"]
            payload["student_acknowledgments"] = f"{BLOB_REF_PREFIX}student_acknowledgments_list"

    if _json_byte_len(payload) > COURSE_PAYLOAD_SOFT_LIMIT and isinstance(payload.get("workflow"), dict):
        # 2. Extract large signature_data (> 4 KB) from workflow.signatures & workflow.author_submissions
        wf_obj = payload["workflow"]
        sigs = wf_obj.get("signatures")
        if isinstance(sigs, list):
            for idx, s in enumerate(sigs):
                if isinstance(s, dict):
                    sig = s.get("signature_data")
                    if isinstance(sig, str) and len(sig.encode("utf-8")) > 4096:
                        key = f"wf_sig:{idx}"
                        blobs[key] = sig
                        s["signature_data"] = f"{BLOB_REF_PREFIX}{key}"
        auth_subs = wf_obj.get("author_submissions")
        if isinstance(auth_subs, dict):
            for k, sub in auth_subs.items():
                if isinstance(sub, dict):
                    sig = sub.get("signature_data")
                    if isinstance(sig, str) and len(sig.encode("utf-8")) > 4096:
                        key = f"author_sig:{k}"
                        blobs[key] = sig
                        sub["signature_data"] = f"{BLOB_REF_PREFIX}{key}"

    if _json_byte_len(payload) > COURSE_PAYLOAD_SOFT_LIMIT and isinstance(payload.get("blueprint"), dict):
        # 3. Extract assessment_acknowledgments signature blobs inside blueprint.students
        bp_obj = payload["blueprint"]
        students = bp_obj.get("students")
        if isinstance(students, list):
            for si, st in enumerate(students):
                if isinstance(st, dict) and isinstance(st.get("assessment_acknowledgments"), dict):
                    for item_id, ack_val in st["assessment_acknowledgments"].items():
                        if isinstance(ack_val, dict):
                            sig = ack_val.get("signature_data")
                            if isinstance(sig, str) and len(sig) > 0:
                                key = f"assess_sig:{si}:{item_id}"
                                blobs[key] = sig
                                ack_val["signature_data"] = f"{BLOB_REF_PREFIX}{key}"
            if _json_byte_len(payload) > COURSE_PAYLOAD_SOFT_LIMIT:
                blobs["blueprint_students_list"] = bp_obj["students"]
                bp_obj["students"] = f"{BLOB_REF_PREFIX}blueprint_students_list"

    if not blobs:
        payload.pop("_blob_chunks", None)
        payload.pop("_blob_storage", None)
        return []

    chunks = _pack_blob_chunks(blobs, cid)
    payload["_blob_chunks"] = len(chunks)
    return chunks


def _supports_subcollection(doc_ref: Any) -> bool:
    sub_fn = getattr(doc_ref, "collection", None)
    if not callable(sub_fn):
        return False
    try:
        col = sub_fn("blobs")
        return callable(getattr(col, "document", None))
    except Exception:
        return False


def _cleanup_stale_blob_chunks(db: Any, course_ref: Any, cid: str, safe_id: str, keep_count: int) -> None:
    """Remove stale extra chunks when chunk count shrinks or blobs are no longer needed."""
    if _supports_subcollection(course_ref):
        try:
            blobs_col = course_ref.collection("blobs")
            valid_ids = {f"chunk_{i}" for i in range(keep_count)}
            if callable(getattr(blobs_col, "stream", None)):
                for snap in list(blobs_col.stream()):
                    if snap.id not in valid_ids:
                        snap.reference.delete()
        except Exception as err:
            logger.debug("Subcollection blob cleanup skipped for %s: %s", cid, err)

    try:
        cb_col = db.collection("course_blobs")
        valid_cb_ids = {f"{safe_id}__chunk_{i}" for i in range(keep_count)}
        if callable(getattr(cb_col, "where", None)):
            for snap in list(cb_col.where("course_id", "==", cid).stream()):
                if snap.id not in valid_cb_ids:
                    snap.reference.delete()
    except Exception as err:
        logger.debug("Fallback course_blobs cleanup skipped for %s: %s", cid, err)


def _resolve_blob_map(raw_items: Dict[str, Any]) -> Dict[str, Any]:
    resolved: Dict[str, Any] = {}
    for k, v in raw_items.items():
        if isinstance(v, dict) and "__split_str__" in v:
            resolved[k] = "".join(str(raw_items.get(pk, "")) for pk in v["__split_str__"])
        elif isinstance(v, dict) and "__split_list__" in v:
            merged_list: List[Any] = []
            for pk in v["__split_list__"]:
                part = raw_items.get(pk)
                if isinstance(part, list):
                    merged_list.extend(part)
            resolved[k] = merged_list
        else:
            resolved[k] = v
    return resolved


def _hydrate_course_doc(db: Any, cid: str, doc: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Rehydrate externalized blob chunks and canonicalized fields transparently on read."""
    if not isinstance(doc, dict):
        return doc

    eff_cid = str(cid or doc.get("id") or doc.get("course_id") or "").strip()
    safe_id = _safe_doc_id(eff_cid) if eff_cid else ""
    chunk_count = int(doc.get("_blob_chunks") or 0)
    storage_mode = str(doc.get("_blob_storage") or "").strip()

    if chunk_count > 0 and safe_id:
        raw_items: Dict[str, Any] = {}
        course_ref = db.collection("courses").document(safe_id)
        loaded_from_sub = False

        if storage_mode != "course_blobs" and _supports_subcollection(course_ref):
            blobs_col = course_ref.collection("blobs")
            for i in range(chunk_count):
                snap = blobs_col.document(f"chunk_{i}").get()
                if snap.exists:
                    loaded_from_sub = True
                    chunk_data = snap.to_dict() or {}
                    if isinstance(chunk_data.get("items"), dict):
                        raw_items.update(chunk_data["items"])

        if not loaded_from_sub:
            cb_col = db.collection("course_blobs")
            for i in range(chunk_count):
                snap = cb_col.document(f"{safe_id}__chunk_{i}").get()
                if snap.exists:
                    chunk_data = snap.to_dict() or {}
                    if isinstance(chunk_data.get("items"), dict):
                        raw_items.update(chunk_data["items"])

        blob_map = _resolve_blob_map(raw_items)

        def _deref(val: Any) -> Any:
            if isinstance(val, str) and val.startswith(BLOB_REF_PREFIX):
                key = val[len(BLOB_REF_PREFIX):]
                if key in blob_map:
                    return copy.deepcopy(blob_map[key])
            return val

        if isinstance(doc.get("student_acknowledgments"), str) and doc["student_acknowledgments"].startswith(BLOB_REF_PREFIX):
            restored_acks = _deref(doc["student_acknowledgments"])
            doc["student_acknowledgments"] = restored_acks if isinstance(restored_acks, list) else []

        if isinstance(doc.get("blueprint"), dict) and isinstance(doc["blueprint"].get("students"), str) and doc["blueprint"]["students"].startswith(BLOB_REF_PREFIX):
            restored_students = _deref(doc["blueprint"]["students"])
            doc["blueprint"]["students"] = restored_students if isinstance(restored_students, list) else []

        if isinstance(doc.get("student_acknowledgments"), list):
            for ack in doc["student_acknowledgments"]:
                if isinstance(ack, dict) and isinstance(ack.get("signature_data"), str):
                    ack["signature_data"] = _deref(ack["signature_data"])

        if isinstance(doc.get("workflow"), dict):
            wf_obj = doc["workflow"]
            if isinstance(wf_obj.get("signatures"), list):
                for sig_obj in wf_obj["signatures"]:
                    if isinstance(sig_obj, dict) and isinstance(sig_obj.get("signature_data"), str):
                        sig_obj["signature_data"] = _deref(sig_obj["signature_data"])
            if isinstance(wf_obj.get("author_submissions"), dict):
                for sub_obj in wf_obj["author_submissions"].values():
                    if isinstance(sub_obj, dict) and isinstance(sub_obj.get("signature_data"), str):
                        sub_obj["signature_data"] = _deref(sub_obj["signature_data"])

        if isinstance(doc.get("blueprint"), dict) and isinstance(doc["blueprint"].get("students"), list):
            for st in doc["blueprint"]["students"]:
                if isinstance(st, dict) and isinstance(st.get("assessment_acknowledgments"), dict):
                    for ack_val in st["assessment_acknowledgments"].values():
                        if isinstance(ack_val, dict) and isinstance(ack_val.get("signature_data"), str):
                            ack_val["signature_data"] = _deref(ack_val["signature_data"])

    acks = doc.get("student_acknowledgments")
    if isinstance(acks, list):
        if isinstance(doc.get("workflow"), dict) and "student_acknowledgments" not in doc["workflow"]:
            doc["workflow"]["student_acknowledgments"] = copy.deepcopy(acks)
        if isinstance(doc.get("blueprint"), dict) and "student_acknowledgments" not in doc["blueprint"]:
            doc["blueprint"]["student_acknowledgments"] = copy.deepcopy(acks)

    if "tos" in doc and isinstance(doc.get("blueprint"), dict) and "tos" not in doc["blueprint"]:
        doc["blueprint"]["tos"] = copy.deepcopy(doc["tos"])

    doc.pop("_blob_chunks", None)
    doc.pop("_blob_storage", None)
    return doc


def save_course_to_db(doc: Dict[str, Any]) -> None:
    cid = str(doc.get("id") or doc.get("course_id") or "").strip()
    if not cid:
        return
    db = _get_db()
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    wf = doc.get("workflow") if isinstance(doc.get("workflow"), dict) else {}
    now_iso = time_utils.now_iso()

    wf_status = str(wf.get("status") or doc.get("workflow_status") or "draft").strip()
    is_editable = wf_status in ("draft", "returned")
    is_approved_flag = (wf_status == "approved") or (
        not is_editable and bool(wf.get("dean_approved") or doc.get("dean_approved"))
    )
    is_locked_flag = (not is_editable) or bool(wf.get("is_locked") and not is_editable)
    dean_approved_flag = bool(is_approved_flag)
    dean_approved_at = wf.get("dean_approved_at") or doc.get("dean_approved_at") or wf.get("approved_at")
    dean_approved_by = wf.get("dean_approved_by") or doc.get("dean_approved_by")
    resolved_flag = (wf_status == "approved")
    is_pending_flag = (not is_editable) and (wf_status != "approved")
    approval_stage = "approved" if wf_status == "approved" else wf_status

    payload = copy.deepcopy(doc)
    payload["id"] = cid
    payload["course_id"] = cid
    payload["owner"] = str(doc.get("owner") or "").strip()
    payload["owner_lower"] = payload["owner"].lower()
    payload["course_code"] = str(meta.get("course_code") or doc.get("course_code") or "").strip()
    payload["course_title"] = str(meta.get("course_title") or doc.get("course_title") or "").strip()
    payload["section"] = str(meta.get("section") or doc.get("section") or "").strip()
    payload["semester_ay"] = str(meta.get("semester_ay") or doc.get("semester_ay") or "").strip()
    payload.setdefault("created_at", now_iso)
    payload["updated_at"] = str(doc.get("updated_at") or now_iso)

    payload["workflow_status"] = wf_status
    payload["approval_stage"] = approval_stage
    payload["is_pending"] = is_pending_flag
    payload["is_approved"] = (wf_status == "approved")
    payload["is_locked"] = is_locked_flag
    payload["dean_approved"] = dean_approved_flag
    payload["dean_approved_at"] = dean_approved_at
    payload["dean_approved_by"] = dean_approved_by
    payload["resolved"] = resolved_flag
    if wf_status == "approved":
        payload["status"] = "Approved"

    if isinstance(payload.get("workflow"), dict):
        pwf = payload["workflow"]
        pwf["status"] = wf_status
        pwf["approval_stage"] = approval_stage
        pwf["is_pending"] = is_pending_flag
        pwf["is_locked"] = is_locked_flag
        pwf["approved"] = (wf_status == "approved")
        pwf["dean_approved"] = dean_approved_flag
        if wf_status == "approved":
            pwf["step_entered_at"] = None
        if dean_approved_at is not None:
            pwf["dean_approved_at"] = dean_approved_at
        if dean_approved_by is not None:
            pwf["dean_approved_by"] = dean_approved_by

    should_sync_req = (
        wf_status != "draft"
        or bool(wf.get("submitted_at"))
        or bool(wf.get("history"))
        or dean_approved_flag
    )
    req_payload = None
    if should_sync_req:
        req_payload = {
            "id": cid,
            "course_id": cid,
            "owner": payload["owner"],
            "course_code": payload["course_code"],
            "course_title": payload["course_title"],
            "section": payload["section"],
            "semester_ay": payload["semester_ay"],
            "program_code": str(meta.get("program_code") or doc.get("program") or "").strip(),
            "college": str(meta.get("college") or doc.get("college") or "").strip(),
            "workflow_status": wf_status,
            "approval_stage": approval_stage,
            "status": "Approved" if wf_status == "approved" else wf_status,
            "is_pending": False if wf_status == "approved" else is_pending_flag,
            "resolved": resolved_flag,
            "is_approved": (wf_status == "approved"),
            "is_locked": is_locked_flag,
            "dean_approved": dean_approved_flag,
            "dean_approved_at": dean_approved_at,
            "dean_approved_by": dean_approved_by,
            "submitted_at": wf.get("submitted_at"),
            "submitted_by": wf.get("submitted_by"),
            "updated_at": payload["updated_at"],
        }

    safe_id = _safe_doc_id(cid)
    course_ref = db.collection("courses").document(safe_id)
    req_ref = None
    if req_payload is not None:
        try:
            req_ref = db.collection("approval_requests").document(safe_id)
        except Exception:
            req_ref = None

    _dedupe_course_payload(payload)
    chunks = _externalize_course_blobs(payload, cid)
    use_sub = _supports_subcollection(course_ref)
    if chunks:
        payload["_blob_storage"] = "subcollection" if use_sub else "course_blobs"

    chunk_writes: List[Any] = []
    if chunks:
        if use_sub:
            blobs_col = course_ref.collection("blobs")
            for idx, ch in enumerate(chunks):
                chunk_writes.append((blobs_col.document(f"chunk_{idx}"), ch))
        else:
            cb_col = db.collection("course_blobs")
            for idx, ch in enumerate(chunks):
                chunk_writes.append((cb_col.document(f"{safe_id}__chunk_{idx}"), ch))

    with _CACHE_LOCK:
        prev_chunks = _COURSE_CHUNK_META.get(safe_id)
    if chunks or prev_chunks != 0:
        _cleanup_stale_blob_chunks(db, course_ref, cid, safe_id, len(chunks))

    batch_fn = getattr(db, "batch", None)
    if callable(batch_fn):
        try:
            batch = batch_fn()
            ops = 0
            for ch_ref, ch_data in chunk_writes:
                batch.set(ch_ref, ch_data)
                ops += 1
                if ops >= 400:
                    batch.commit()
                    batch = batch_fn()
                    ops = 0
            batch.set(course_ref, payload)
            if req_ref is not None and req_payload is not None:
                batch.set(req_ref, req_payload)
            batch.commit()
            with _CACHE_LOCK:
                _COURSE_CHUNK_META[safe_id] = len(chunks)
            invalidate_course_cache(cid)
            return
        except Exception as batch_err:
            logger.debug("Firestore batch write fallback to single-doc set: %s", batch_err)

    for ch_ref, ch_data in chunk_writes:
        ch_ref.set(ch_data)
    course_ref.set(payload)
    if req_ref is not None and req_payload is not None:
        try:
            req_ref.set(req_payload)
        except Exception:
            pass
    with _CACHE_LOCK:
        _COURSE_CHUNK_META[safe_id] = len(chunks)
    invalidate_course_cache(cid)


def patch_course_in_db(
    course_id: str,
    field_updates: Dict[str, Any],
    full_doc: Optional[Dict[str, Any]] = None,
) -> None:
    """
    Performs a surgical partial Firestore update on a course document when safe
    (non-chunked, within payload limit, and client supports .update()), otherwise
    falls back cleanly to chunked save_course_to_db(full_doc). Always invalidates
    the course's in-memory TTL cache.
    """
    cid = str(course_id or "").strip()
    if not cid:
        return
    invalidate_course_cache(cid)
    safe_id = _safe_doc_id(cid)
    db = _get_db()
    course_ref = db.collection("courses").document(safe_id)

    with _CACHE_LOCK:
        known_chunks = _COURSE_CHUNK_META.get(safe_id, 0)

    oversized = full_doc is not None and _json_byte_len(full_doc) > COURSE_PAYLOAD_SOFT_LIMIT
    can_update = callable(getattr(course_ref, "update", None)) and bool(field_updates) and not oversized and known_chunks == 0

    if can_update:
        try:
            snap = course_ref.get()
            if snap.exists:
                raw = snap.to_dict() or {}
                if int(raw.get("_blob_chunks") or 0) == 0:
                    patch_payload = copy.deepcopy(field_updates)
                    patch_payload.setdefault("updated_at", time_utils.now_iso())
                    course_ref.update(patch_payload)
                    with _CACHE_LOCK:
                        _COURSE_CHUNK_META[safe_id] = 0
                    invalidate_course_cache(cid)
                    return
        except Exception as err:
            logger.debug("Surgical course update fallback to full save for %s: %s", cid, err)

    if full_doc is not None:
        save_course_to_db(full_doc)


def load_course_from_db(course_id: str) -> Optional[Dict[str, Any]]:
    cid = str(course_id or "").strip()
    if not cid:
        return None
    safe_id = _safe_doc_id(cid)
    db = _get_db()
    db_ident = id(db)
    now = time.monotonic()
    with _CACHE_LOCK:
        entry = _COURSES_CACHE.get(safe_id)
        if entry is not None:
            exp, cached_db_id, cached_doc = entry
            if cached_db_id == db_ident and exp > now:
                return copy.deepcopy(cached_doc)

    snap = db.collection("courses").document(safe_id).get()
    if not snap.exists:
        return None
    raw = snap.to_dict()
    chunk_count = int((raw or {}).get("_blob_chunks") or 0) if isinstance(raw, dict) else 0
    hydrated = _hydrate_course_doc(db, cid, raw)
    if isinstance(hydrated, dict):
        with _CACHE_LOCK:
            _COURSE_CHUNK_META[safe_id] = chunk_count
            _COURSES_CACHE[safe_id] = (time.monotonic() + DEFAULT_CACHE_TTL_SECONDS, db_ident, copy.deepcopy(hydrated))
    return hydrated


def list_courses_from_db_for_user(username: str) -> List[Dict[str, Any]]:
    uname_l = str(username or "").strip().lower()
    out: List[Dict[str, Any]] = []
    for doc in list_all_courses_from_db():
        owner_l = str(doc.get("owner") or "").strip().lower()
        authors = doc.get("authors") or ((doc.get("blueprint") or {}).get("metadata") or {}).get("authors") or []
        author_unames = [str(a.get("username") or "").strip().lower() for a in authors if isinstance(a, dict)]
        if owner_l == uname_l or uname_l in author_unames:
            out.append(doc)
    out.sort(key=lambda d: str(d.get("updated_at") or ""), reverse=True)
    return out


def list_all_courses_from_db() -> List[Dict[str, Any]]:
    db = _get_db()
    docs: List[Dict[str, Any]] = []
    for snap in db.collection("courses").stream():
        if not snap.exists:
            continue
        raw = snap.to_dict()
        if isinstance(raw, dict):
            cid = str(raw.get("id") or raw.get("course_id") or snap.id).strip()
            hydrated = _hydrate_course_doc(db, cid, raw)
            if isinstance(hydrated, dict):
                docs.append(hydrated)
    docs.sort(key=lambda d: str(d.get("updated_at") or ""), reverse=True)
    return docs


def delete_course_from_db(course_id: str) -> bool:
    cid = str(course_id or "").strip()
    if not cid:
        return False
    db = _get_db()
    safe_id = _safe_doc_id(cid)
    ref = db.collection("courses").document(safe_id)
    existed = ref.get().exists
    _cleanup_stale_blob_chunks(db, ref, cid, safe_id, 0)
    ref.delete()
    # Cascade cleanup on approval_requests, cqi_plans & survey_responses for this course
    try:
        db.collection("approval_requests").document(safe_id).delete()
    except Exception:
        pass
    db.collection("cqi_plans").document(safe_id).delete()
    for snap in db.collection("survey_responses").where("subject_id", "==", cid).stream():
        snap.reference.delete()
    with _CACHE_LOCK:
        _COURSE_CHUNK_META.pop(safe_id, None)
    invalidate_course_cache(cid)
    return existed


# ==============================================================================
# SURVEY RESPONSES CRUD (Firestore collection: survey_responses)
# ==============================================================================

def save_survey_response_db(
    student_id: str,
    subject_id: str,
    course_code: str,
    clo_ratings: Dict[str, int],
    general_ratings: Dict[str, int],
    comments: str = "",
    cqi_anchors: Optional[Dict[str, int]] = None,
    challenging_topics: str = "",
) -> Dict[str, Any]:
    db = _get_db()
    sid_clean = str(student_id or "").strip()
    sub_clean = str(subject_id or "").strip()
    now_ts = time_utils.now_iso()
    doc_id = _safe_doc_id(f"{sub_clean}__{sid_clean}")
    payload = {
        "student_id": sid_clean,
        "subject_id": sub_clean,
        "course_code": str(course_code or "").strip(),
        "clo_ratings": clo_ratings or {},
        "general_ratings": general_ratings or {},
        "cqi_anchors": cqi_anchors or {},
        "challenging_topics": str(challenging_topics or "").strip(),
        "comments": str(comments or "").strip(),
        "submitted_at": now_ts,
        "is_completed": True,
    }
    db.collection("survey_responses").document(doc_id).set(payload)
    return payload


def get_student_survey_response_db(student_id: str, subject_id: str) -> Optional[Dict[str, Any]]:
    sid_norm = _norm_survey_sid(student_id)
    sid_dig = _sid_digits(student_id)
    sub_clean = str(subject_id or "").strip()
    if not sid_norm or not sub_clean:
        return None
    db = _get_db()
    for snap in db.collection("survey_responses").where("subject_id", "==", sub_clean).stream():
        d = snap.to_dict() or {}
        r_sid = str(d.get("student_id") or "")
        if _norm_survey_sid(r_sid) == sid_norm or (sid_dig and len(sid_dig) >= 4 and _sid_digits(r_sid) == sid_dig):
            return d
    return None


def get_student_completed_surveys_map_db(student_id: str) -> Dict[str, Dict[str, Any]]:
    sid_norm = _norm_survey_sid(student_id)
    sid_dig = _sid_digits(student_id)
    if not sid_norm:
        return {}
    db = _get_db()
    out: Dict[str, Dict[str, Any]] = {}
    for snap in db.collection("survey_responses").where("is_completed", "==", True).stream():
        d = snap.to_dict() or {}
        r_sid = str(d.get("student_id") or "")
        if _norm_survey_sid(r_sid) == sid_norm or (sid_dig and len(sid_dig) >= 4 and _sid_digits(r_sid) == sid_dig):
            sub_id = str(d.get("subject_id") or "").strip()
            if sub_id:
                out[sub_id] = d
    return out


def get_course_survey_aggregates_db(
    subject_id: str,
    clos: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    sub_clean = str(subject_id or "").strip()
    db = _get_db()
    rows = [
        snap.to_dict() or {}
        for snap in db.collection("survey_responses").where("subject_id", "==", sub_clean).stream()
    ]
    return aggregate_course_surveys_from_dicts(sub_clean, rows, clos)


# ==============================================================================
# CQI PLANS WORKFLOW CRUD (Firestore collection: cqi_plans)
# ==============================================================================

def save_cqi_plan_db(plan_data: Dict[str, Any]) -> Dict[str, Any]:
    db = _get_db()
    now_ts = time_utils.now_iso()
    cid = str(plan_data.get("course_id") or "").strip()
    ref = db.collection("cqi_plans").document(_safe_doc_id(cid))
    existing = ref.get().to_dict() if ref.get().exists else {}

    merged = dict(existing or {})
    merged.update({
        "course_id": cid,
        "course_code": str(plan_data.get("course_code") or "").strip(),
        "course_title": str(plan_data.get("course_title") or "").strip(),
        "section": str(plan_data.get("section") or "").strip(),
        "program_code": str(plan_data.get("program_code") or "EE").strip(),
        "semester_ay": str(plan_data.get("semester_ay") or "").strip(),
        "faculty_username": str(plan_data.get("faculty_username") or "").strip(),
        "faculty_name": str(plan_data.get("faculty_name") or "").strip(),
        "targeted_clos": plan_data.get("targeted_clos") or [],
        "synthesis": plan_data.get("synthesis") or {},
        "key_strengths": str(plan_data.get("key_strengths") or ""),
        "areas_for_improvement": str(plan_data.get("areas_for_improvement") or ""),
        "gap_analysis": str(plan_data.get("gap_analysis") or ""),
        "root_causes": str(plan_data.get("root_causes") or ""),
        "action_plan": str(plan_data.get("action_plan") or ""),
        "target_kpis": str(plan_data.get("target_kpis") or ""),
        "indicators": plan_data.get("indicators") or [],
        "status": str(plan_data.get("status") or "draft"),
        "revisit_status": str(plan_data.get("revisit_status") or existing.get("revisit_status") or "Upcoming"),
        "updated_at": now_ts,
    })
    for opt_k in ("submitted_at", "reviewed_by", "reviewed_by_name", "reviewed_at", "program_head_remarks", "revisit_date", "revisit_term"):
        if plan_data.get(opt_k) is not None:
            merged[opt_k] = plan_data.get(opt_k)
        else:
            merged.setdefault(opt_k, None)

    ref.set(merged)
    return merged


def get_cqi_plan_db(course_id: str) -> Optional[Dict[str, Any]]:
    cid = str(course_id or "").strip()
    if not cid:
        return None
    db = _get_db()
    snap = db.collection("cqi_plans").document(_safe_doc_id(cid)).get()
    return snap.to_dict() if snap.exists else None


def list_cqi_plans_db(include_drafts: bool = False) -> List[Dict[str, Any]]:
    db = _get_db()
    plans = [snap.to_dict() or {} for snap in db.collection("cqi_plans").stream()]
    if not include_drafts:
        plans = [p for p in plans if str(p.get("status") or "draft") != "draft"]
    plans.sort(key=lambda p: str(p.get("submitted_at") or p.get("updated_at") or ""), reverse=True)
    return plans


def update_cqi_plan_review_db(
    course_id: str,
    status: str,
    reviewed_by: str,
    reviewed_by_name: str,
    remarks: str = "",
    revisit_date: Optional[str] = None,
    revisit_status: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    cid = str(course_id or "").strip()
    db = _get_db()
    ref = db.collection("cqi_plans").document(_safe_doc_id(cid))
    snap = ref.get()
    if not snap.exists:
        return None
    row = snap.to_dict() or {}
    now_ts = time_utils.now_iso()
    row["status"] = status
    row["reviewed_by"] = reviewed_by
    row["reviewed_by_name"] = reviewed_by_name
    row["reviewed_at"] = now_ts
    row["program_head_remarks"] = remarks
    if revisit_date and revisit_date.strip():
        row["revisit_date"] = revisit_date.strip()
    if revisit_status and revisit_status.strip():
        row["revisit_status"] = revisit_status.strip()
    row["updated_at"] = now_ts
    ref.set(row)
    return row


# ==============================================================================
# CURRICULUM MASTER BUNDLE (Firestore collection: curriculum_master)
# ==============================================================================

def save_curriculum_bundle(bundle: Dict[str, Any]) -> None:
    db = _get_db()
    payload = copy.deepcopy(bundle)
    payload["updated_at"] = time_utils.now_iso()
    db.collection("curriculum_master").document("bsee").set(payload)


def load_curriculum_bundle() -> Optional[Dict[str, Any]]:
    db = _get_db()
    snap = db.collection("curriculum_master").document("bsee").get()
    return snap.to_dict() if snap.exists else None


# ==============================================================================
# USER-SCOPED IN-APP NOTIFICATIONS (Firestore collection: user_notifications)
# ==============================================================================

def _get_user_notifications_cached_or_stream(db: Any, uname_l: str) -> List[Dict[str, Any]]:
    db_ident = id(db)
    now = time.monotonic()
    with _CACHE_LOCK:
        entry = _NOTIFS_CACHE.get(uname_l)
        if entry is not None:
            exp, cached_db_id, cached_rows = entry
            if cached_db_id == db_ident and exp > now:
                return copy.deepcopy(cached_rows)

    rows: List[Dict[str, Any]] = []
    for snap in db.collection("user_notifications").where("recipient_username", "==", uname_l).stream():
        data = snap.to_dict() or {}
        if not data.get("id"):
            data["id"] = snap.id
        rows.append(data)
    rows.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
    with _CACHE_LOCK:
        _NOTIFS_CACHE[uname_l] = (time.monotonic() + DEFAULT_CACHE_TTL_SECONDS, db_ident, copy.deepcopy(rows))
    return rows


def save_user_notification_to_db(notif: Dict[str, Any]) -> Dict[str, Any]:
    uname_l = str(notif.get("recipient_username") or "").strip().lower()
    if not uname_l:
        return notif
    db = _get_db()
    dedupe_key = str(notif.get("dedupe_key") or "").strip()
    if dedupe_key:
        existing_rows = _get_user_notifications_cached_or_stream(db, uname_l)
        for ex in existing_rows:
            if str(ex.get("dedupe_key") or "").strip() == dedupe_key:
                return ex

    nid = str(notif.get("id") or "").strip()
    if not nid:
        import uuid
        nid = f"notif_{uuid.uuid4().hex[:16]}"
    created_at = str(notif.get("created_at") or "").strip() or time_utils.now_iso()
    payload = {
        "id": nid,
        "recipient_username": uname_l,
        "event_type": str(notif.get("event_type") or "").strip(),
        "title": str(notif.get("title") or "").strip(),
        "message": str(notif.get("message") or "").strip(),
        "course_id": str(notif.get("course_id") or "").strip(),
        "course_code": str(notif.get("course_code") or "").strip(),
        "course_title": str(notif.get("course_title") or "").strip(),
        "target_tab": str(notif.get("target_tab") or "").strip(),
        "target_ribbon": str(notif.get("target_ribbon") or "").strip(),
        "actor_username": str(notif.get("actor_username") or "").strip(),
        "actor_name": str(notif.get("actor_name") or "").strip(),
        "dedupe_key": dedupe_key,
        "is_read": bool(notif.get("is_read", False)),
        "created_at": created_at,
        "read_at": notif.get("read_at"),
    }
    db.collection("user_notifications").document(_safe_doc_id(nid)).set(payload)
    invalidate_notifications_cache(uname_l)
    return payload


def list_user_notifications_from_db(recipient_username: str, limit: int = 40) -> List[Dict[str, Any]]:
    uname_l = str(recipient_username or "").strip().lower()
    if not uname_l:
        return []
    db = _get_db()
    rows = _get_user_notifications_cached_or_stream(db, uname_l)
    return rows[: max(1, int(limit or 40))]


def mark_user_notification_read_in_db(recipient_username: str, notif_id: str) -> bool:
    uname_l = str(recipient_username or "").strip().lower()
    nid = str(notif_id or "").strip()
    if not uname_l or not nid:
        return False
    db = _get_db()
    ref = db.collection("user_notifications").document(_safe_doc_id(nid))
    snap = ref.get()
    if not snap.exists:
        return False
    data = snap.to_dict() or {}
    if str(data.get("recipient_username") or "").strip().lower() != uname_l:
        return False
    if not data.get("is_read"):
        data["is_read"] = True
        data["read_at"] = data.get("read_at") or time_utils.now_iso()
        ref.set(data)
        invalidate_notifications_cache(uname_l)
    return True


def mark_all_user_notifications_read_in_db(recipient_username: str) -> int:
    uname_l = str(recipient_username or "").strip().lower()
    if not uname_l:
        return 0
    db = _get_db()
    now_ts = time_utils.now_iso()
    updated = 0
    col = db.collection("user_notifications")
    batch_fn = getattr(db, "batch", None)
    if callable(batch_fn):
        batch = batch_fn()
        ops = 0
        for snap in col.where("recipient_username", "==", uname_l).stream():
            data = snap.to_dict() or {}
            if not data.get("is_read"):
                data["is_read"] = True
                data["read_at"] = data.get("read_at") or now_ts
                batch.set(snap.reference, data)
                ops += 1
                updated += 1
                if ops >= 400:
                    batch.commit()
                    batch = batch_fn()
                    ops = 0
        if ops:
            batch.commit()
    else:
        for snap in col.where("recipient_username", "==", uname_l).stream():
            data = snap.to_dict() or {}
            if not data.get("is_read"):
                data["is_read"] = True
                data["read_at"] = data.get("read_at") or now_ts
                snap.reference.set(data)
                updated += 1
    invalidate_notifications_cache(uname_l)
    return updated


# ==============================================================================
# ACTIVE USER SESSIONS (Firestore collection: active_sessions)
# ==============================================================================

def _active_session_doc_id(account_key: str, session_id: str) -> str:
    ak = str(account_key or "").strip()
    sid = str(session_id or "").strip()
    return _safe_doc_id(f"{ak}__{sid}")


def save_active_session(record: Dict[str, Any]) -> Dict[str, Any]:
    """Saves or updates an active session record in Firestore `active_sessions`."""
    ak = str(record.get("account_key") or "").strip()
    sid = str(record.get("session_id") or "").strip()
    if not ak or not sid:
        return dict(record or {})
    db = _get_db()
    payload = copy.deepcopy(record)
    payload["account_key"] = ak
    payload["session_id"] = sid
    payload["updated_at"] = time_utils.now_iso()
    db.collection("active_sessions").document(_active_session_doc_id(ak, sid)).set(payload)
    return payload


def list_active_sessions(account_key: str) -> List[Dict[str, Any]]:
    """Lists all stored session records for `account_key`, sorted newest first."""
    ak = str(account_key or "").strip()
    if not ak:
        return []
    db = _get_db()
    rows: List[Dict[str, Any]] = []
    for snap in db.collection("active_sessions").where("account_key", "==", ak).stream():
        data = snap.to_dict() or {}
        if data:
            rows.append(data)
    rows.sort(key=lambda r: int(r.get("last_seen_ts") or 0), reverse=True)
    return rows


def get_active_session(account_key: str, session_id: str) -> Optional[Dict[str, Any]]:
    """Fetches a single session record by `(account_key, session_id)`."""
    ak = str(account_key or "").strip()
    sid = str(session_id or "").strip()
    if not ak or not sid:
        return None
    db = _get_db()
    snap = db.collection("active_sessions").document(_active_session_doc_id(ak, sid)).get()
    return snap.to_dict() if snap.exists else None


def revoke_other_sessions(account_key: str, keep_session_id: str) -> int:
    """Marks all sessions for `account_key` except `keep_session_id` as revoked."""
    ak = str(account_key or "").strip()
    keep = str(keep_session_id or "").strip()
    if not ak:
        return 0
    db = _get_db()
    now_ts = time_utils.now_iso()
    col = db.collection("active_sessions")
    revoked_count = 0
    batch_fn = getattr(db, "batch", None)
    if callable(batch_fn):
        batch = batch_fn()
        ops = 0
        for snap in col.where("account_key", "==", ak).stream():
            data = snap.to_dict() or {}
            sid = str(data.get("session_id") or "").strip()
            if sid != keep and not data.get("revoked"):
                data["revoked"] = True
                data["revoked_at"] = data.get("revoked_at") or now_ts
                data["updated_at"] = now_ts
                batch.set(snap.reference, data)
                ops += 1
                revoked_count += 1
                if ops >= 400:
                    batch.commit()
                    batch = batch_fn()
                    ops = 0
        if ops:
            batch.commit()
    else:
        for snap in col.where("account_key", "==", ak).stream():
            data = snap.to_dict() or {}
            sid = str(data.get("session_id") or "").strip()
            if sid != keep and not data.get("revoked"):
                data["revoked"] = True
                data["revoked_at"] = data.get("revoked_at") or now_ts
                data["updated_at"] = now_ts
                snap.reference.set(data)
                revoked_count += 1
    return revoked_count


def delete_active_session(account_key: str, session_id: str) -> bool:
    """Deletes a session record from Firestore `active_sessions`."""
    ak = str(account_key or "").strip()
    sid = str(session_id or "").strip()
    if not ak or not sid:
        return False
    db = _get_db()
    ref = db.collection("active_sessions").document(_active_session_doc_id(ak, sid))
    existed = ref.get().exists
    ref.delete()
    return bool(existed)


# ==============================================================================
# ARCHIVED CQI CYCLES & 1-YEAR REVISIT (Firestore collection: archived_cqi_cycles)
# ==============================================================================

def _normalize_archive_program(prog: Any) -> str:
    p = str(prog or "").strip().upper()
    if p.startswith("BS") and len(p) > 2 and p not in ("BSGEO",):
        return p[2:]
    return p


def _normalize_archive_course_code(code: Any) -> str:
    return re.sub(r"\s+", " ", str(code or "").strip().upper())


def _get_archived_cqi_cached_or_stream(db: Any) -> List[Dict[str, Any]]:
    global _ARCHIVED_CQI_CACHE
    db_ident = id(db)
    now = time.monotonic()
    with _CACHE_LOCK:
        if _ARCHIVED_CQI_CACHE is not None:
            exp, cached_db_id, cached_rows = _ARCHIVED_CQI_CACHE
            if cached_db_id == db_ident and exp > now:
                return copy.deepcopy(cached_rows)

    rows: List[Dict[str, Any]] = []
    for snap in db.collection("archived_cqi_cycles").stream():
        if not snap.exists:
            continue
        data = snap.to_dict() or {}
        if not data.get("archive_id"):
            data["archive_id"] = snap.id
        rows.append(data)
    rows.sort(key=lambda r: str(r.get("archived_at") or ""), reverse=True)
    with _CACHE_LOCK:
        _ARCHIVED_CQI_CACHE = (time.monotonic() + DEFAULT_CACHE_TTL_SECONDS, db_ident, copy.deepcopy(rows))
    return rows


def save_archived_cqi_cycle_db(archive_data: Dict[str, Any]) -> Dict[str, Any]:
    cid = str(archive_data.get("course_id") or "").strip()
    aid = str(archive_data.get("archive_id") or (f"arch_{cid}" if cid else "")).strip()
    if not aid or not cid:
        raise ValueError("archive_id and course_id are required to save an archived CQI cycle.")

    db = _get_db()
    ref = db.collection("archived_cqi_cycles").document(_safe_doc_id(aid))
    snap = ref.get()
    existing = snap.to_dict() if snap.exists else {}
    now_ts = time_utils.now_iso()
    archived_at = str(archive_data.get("archived_at") or existing.get("archived_at") or now_ts).strip()
    revisit_due_at = str(archive_data.get("revisit_due_at") or existing.get("revisit_due_at") or "").strip()
    revisit_due_date = str(
        archive_data.get("revisit_due_date")
        or existing.get("revisit_due_date")
        or (revisit_due_at[:10] if revisit_due_at else "")
    ).strip()

    merged = dict(existing or {})
    merged.update({
        "archive_id": aid,
        "course_id": cid,
        "course_code": str(archive_data.get("course_code") or "").strip(),
        "course_title": str(archive_data.get("course_title") or "").strip(),
        "program": str(archive_data.get("program") or "").strip(),
        "section": str(archive_data.get("section") or "").strip(),
        "academic_year": str(archive_data.get("academic_year") or "").strip(),
        "semester": str(archive_data.get("semester") or "").strip(),
        "faculty_username": str(archive_data.get("faculty_username") or "").strip(),
        "faculty_name": str(archive_data.get("faculty_name") or "").strip(),
        "clo_report_approved_at": archive_data.get("clo_report_approved_at", existing.get("clo_report_approved_at")),
        "clo_report_approved_by": archive_data.get("clo_report_approved_by", existing.get("clo_report_approved_by")),
        "cqi_plan_approved_at": archive_data.get("cqi_plan_approved_at", existing.get("cqi_plan_approved_at")),
        "cqi_plan_approved_by": archive_data.get("cqi_plan_approved_by", existing.get("cqi_plan_approved_by")),
        "archived_at": archived_at,
        "revisit_due_at": revisit_due_at,
        "revisit_due_date": revisit_due_date,
        "baseline_clo_metrics": existing.get("baseline_clo_metrics") if existing.get("baseline_clo_metrics") else (archive_data.get("baseline_clo_metrics") or []),
        "recommended_actions": archive_data.get("recommended_actions") if archive_data.get("recommended_actions") is not None else (existing.get("recommended_actions") or []),
        "overall_revisit_status": str(archive_data.get("overall_revisit_status") or existing.get("overall_revisit_status") or "Pending"),
        "overall_effectiveness_summary": str(archive_data.get("overall_effectiveness_summary") if archive_data.get("overall_effectiveness_summary") is not None else (existing.get("overall_effectiveness_summary") or "")),
        "revisit_reminder_sent_at": archive_data.get("revisit_reminder_sent_at", existing.get("revisit_reminder_sent_at")),
        "revisit_evaluated_by": archive_data.get("revisit_evaluated_by", existing.get("revisit_evaluated_by")),
        "revisit_evaluated_at": archive_data.get("revisit_evaluated_at", existing.get("revisit_evaluated_at")),
        "updated_at": now_ts,
    })
    ref.set(merged)
    invalidate_archived_cqi_cache()
    return merged


def get_archived_cqi_cycle_db(archive_id: str) -> Optional[Dict[str, Any]]:
    aid = str(archive_id or "").strip()
    if not aid:
        return None
    db = _get_db()
    snap = db.collection("archived_cqi_cycles").document(_safe_doc_id(aid)).get()
    return snap.to_dict() if snap.exists else None


def get_archived_cqi_cycle_by_course_db(course_id: str) -> Optional[Dict[str, Any]]:
    cid = str(course_id or "").strip()
    if not cid:
        return None
    direct = get_archived_cqi_cycle_db(f"arch_{cid}")
    if direct:
        return direct
    db = _get_db()
    for row in _get_archived_cqi_cached_or_stream(db):
        if str(row.get("course_id") or "").strip() == cid:
            return row
    return None


def list_archived_cqi_cycles_db(
    program: Optional[str] = None,
    course_code: Optional[str] = None,
) -> List[Dict[str, Any]]:
    db = _get_db()
    items = _get_archived_cqi_cached_or_stream(db)
    prog_flt = _normalize_archive_program(program) if program and str(program).strip().upper() != "ALL" else ""
    code_flt = _normalize_archive_course_code(course_code) if course_code and str(course_code).strip() else ""
    if prog_flt:
        items = [it for it in items if _normalize_archive_program(it.get("program")) == prog_flt]
    if code_flt:
        items = [it for it in items if _normalize_archive_course_code(it.get("course_code")) == code_flt]
    return items


def update_archived_cqi_revisit_db(
    archive_id: str,
    updates: Optional[Dict[str, Any]] = None,
    **kwargs: Any,
) -> Optional[Dict[str, Any]]:
    aid = str(archive_id or "").strip()
    if not aid:
        return None
    merged_updates: Dict[str, Any] = {}
    if isinstance(updates, dict):
        merged_updates.update(updates)
    merged_updates.update(kwargs)

    db = _get_db()
    ref = db.collection("archived_cqi_cycles").document(_safe_doc_id(aid))
    snap = ref.get()
    if not snap.exists:
        return None
    row = snap.to_dict() or {}
    for key in (
        "recommended_actions",
        "overall_revisit_status",
        "overall_effectiveness_summary",
        "revisit_reminder_sent_at",
        "revisit_evaluated_by",
        "revisit_evaluated_at",
    ):
        if key in merged_updates:
            row[key] = merged_updates[key]
    row["updated_at"] = time_utils.now_iso()
    ref.set(row)
    invalidate_archived_cqi_cache()
    return row


# ==============================================================================
# ATTENDANCE SESSIONS (Firestore collection: attendance_sessions)
# ==============================================================================

def _normalize_attendance_session_payload(session_data: Dict[str, Any]) -> Dict[str, Any]:
    now_ts = time_utils.now_iso()
    sid = str(session_data.get("session_id") or f"att_{secrets.token_hex(6)}").strip()
    tok = str(session_data.get("session_token") or secrets.token_urlsafe(24)).strip()
    sdate = str(session_data.get("session_date") or time_utils.now_manila().strftime("%Y-%m-%d")).strip()
    stype = str(session_data.get("session_type") or "regular").strip()
    status_val = str(session_data.get("status") or ("no_class" if stype == "no_class" else "active")).strip()

    try:
        present_cutoff = int(session_data.get("present_cutoff_min", 15))
    except (TypeError, ValueError):
        present_cutoff = 15
    try:
        tardy_cutoff = int(session_data.get("tardy_cutoff_min", 30))
    except (TypeError, ValueError):
        tardy_cutoff = 30

    records = session_data.get("records")
    if not isinstance(records, dict):
        records = {}
    device_locks = session_data.get("device_locks")
    if not isinstance(device_locks, dict):
        device_locks = {}

    return {
        "session_id": sid,
        "course_id": str(session_data.get("course_id") or "").strip(),
        "course_code": str(session_data.get("course_code") or "").strip(),
        "course_title": str(session_data.get("course_title") or "").strip(),
        "section": str(session_data.get("section") or "").strip(),
        "instructor_name": str(session_data.get("instructor_name") or "").strip(),
        "owner_username": str(session_data.get("owner_username") or "").strip(),
        "session_date": sdate,
        "session_type": stype,
        "session_label": str(session_data.get("session_label") or "").strip(),
        "no_class_reason": str(session_data.get("no_class_reason") or "").strip(),
        "session_token": tok,
        "started_at": str(session_data.get("started_at") or "").strip(),
        "ended_at": str(session_data.get("ended_at") or "").strip(),
        "status": status_val,
        "present_cutoff_min": present_cutoff,
        "tardy_cutoff_min": tardy_cutoff,
        "records": copy.deepcopy(records),
        "device_locks": copy.deepcopy(device_locks),
        "created_at": str(session_data.get("created_at") or now_ts).strip(),
        "updated_at": now_ts,
    }


def save_attendance_session_db(session_data: Dict[str, Any]) -> Dict[str, Any]:
    """Saves or updates an attendance session in Firestore `attendance_sessions`."""
    payload = _normalize_attendance_session_payload(session_data or {})
    if not payload["course_id"]:
        raise ValueError("course_id is required to save an attendance session.")
    db = _get_db()
    ref = db.collection("attendance_sessions").document(_safe_doc_id(payload["session_id"]))
    snap = ref.get()
    if snap.exists:
        existing = snap.to_dict() or {}
        if existing.get("created_at") and not session_data.get("created_at"):
            payload["created_at"] = existing["created_at"]
    ref.set(payload)
    invalidate_attendance_cache(session_id=payload["session_id"], course_id=payload["course_id"])
    return copy.deepcopy(payload)


def get_attendance_session_db(session_id: str) -> Optional[Dict[str, Any]]:
    """Fetches a single attendance session by session_id from Firestore."""
    sid = str(session_id or "").strip()
    if not sid:
        return None
    db = _get_db()
    db_ident = id(db)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _ATTENDANCE_CACHE.get(sid)
        if cached is not None:
            exp, cached_db_id, cached_doc = cached
            if cached_db_id == db_ident and exp > now:
                return copy.deepcopy(cached_doc)

    snap = db.collection("attendance_sessions").document(_safe_doc_id(sid)).get()
    if not snap.exists:
        return None
    data = snap.to_dict() or {}
    data.setdefault("session_id", sid)
    with _CACHE_LOCK:
        _ATTENDANCE_CACHE[sid] = (time.monotonic() + DEFAULT_CACHE_TTL_SECONDS, db_ident, copy.deepcopy(data))
    return data


def get_attendance_session_by_token_db(session_token: str) -> Optional[Dict[str, Any]]:
    """Fetches a single attendance session by its unguessable session_token from Firestore."""
    tok = str(session_token or "").strip()
    if not tok:
        return None
    db = _get_db()
    db_ident = id(db)
    now = time.monotonic()
    with _CACHE_LOCK:
        for _, (exp, cached_db_id, cached_doc) in _ATTENDANCE_CACHE.items():
            if cached_db_id == db_ident and exp > now and str(cached_doc.get("session_token") or "") == tok:
                return copy.deepcopy(cached_doc)

    for snap in db.collection("attendance_sessions").where("session_token", "==", tok).stream():
        if not snap.exists:
            continue
        data = snap.to_dict() or {}
        sid = str(data.get("session_id") or snap.id).strip()
        data["session_id"] = sid
        with _CACHE_LOCK:
            _ATTENDANCE_CACHE[sid] = (time.monotonic() + DEFAULT_CACHE_TTL_SECONDS, db_ident, copy.deepcopy(data))
        return data
    return None


def list_attendance_sessions_db(course_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Lists attendance sessions from Firestore, optionally filtered by course_id (newest first)."""
    cid = str(course_id or "").strip() if course_id is not None else ""
    cache_key = cid if cid else "__all__"
    db = _get_db()
    db_ident = id(db)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _ATTENDANCE_LIST_CACHE.get(cache_key)
        if cached is not None:
            exp, cached_db_id, cached_rows = cached
            if cached_db_id == db_ident and exp > now:
                return copy.deepcopy(cached_rows)

    col = db.collection("attendance_sessions")
    snaps = col.where("course_id", "==", cid).stream() if cid else col.stream()
    rows: List[Dict[str, Any]] = []
    for snap in snaps:
        if not snap.exists:
            continue
        data = snap.to_dict() or {}
        sid = str(data.get("session_id") or snap.id).strip()
        data["session_id"] = sid
        rows.append(data)

    rows.sort(
        key=lambda r: (
            str(r.get("session_date") or ""),
            str(r.get("started_at") or ""),
            str(r.get("created_at") or ""),
        ),
        reverse=True,
    )
    with _CACHE_LOCK:
        _ATTENDANCE_LIST_CACHE[cache_key] = (
            time.monotonic() + DEFAULT_CACHE_TTL_SECONDS,
            db_ident,
            copy.deepcopy(rows),
        )
        for r in rows:
            _ATTENDANCE_CACHE[r["session_id"]] = (
                time.monotonic() + DEFAULT_CACHE_TTL_SECONDS,
                db_ident,
                copy.deepcopy(r),
            )
    return rows


def delete_attendance_session_db(session_id: str) -> bool:
    """Deletes an attendance session from Firestore."""
    sid = str(session_id or "").strip()
    if not sid:
        return False
    db = _get_db()
    ref = db.collection("attendance_sessions").document(_safe_doc_id(sid))
    snap = ref.get()
    existed = snap.exists
    cid = (snap.to_dict() or {}).get("course_id") if existed else None
    ref.delete()
    invalidate_attendance_cache(session_id=sid, course_id=cid)
    return bool(existed)


# ==============================================================================
# ASSESSMENT UPLOADS METADATA & CHUNKED BLOB FALLBACK PERSISTENCE
# ==============================================================================

def _normalize_fs_assessment_upload(record: Dict[str, Any]) -> Dict[str, Any]:
    import db_persistence as _dbp
    return _dbp._normalize_assessment_upload_record(dict(record or {}))


def save_assessment_upload_db(record: Dict[str, Any]) -> Dict[str, Any]:
    """Inserts or updates an assessment upload metadata document in Firestore."""
    payload = _normalize_fs_assessment_upload(record)
    db = _get_db()
    ref = db.collection("assessment_uploads").document(_safe_doc_id(payload["upload_id"]))
    ref.set(payload)
    invalidate_assessment_uploads_cache(
        course_id=payload["course_id"], upload_id=payload["upload_id"]
    )
    return copy.deepcopy(payload)


def list_assessment_uploads_db(course_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Lists assessment upload metadata documents from Firestore, newest first."""
    cid = str(course_id or "").strip() if course_id is not None else ""
    if course_id is not None and not cid:
        return []
    cache_key = cid if cid else "__all__"
    db = _get_db()
    db_ident = id(db)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _ASSESSMENT_UPLOADS_CACHE.get(cache_key)
        if cached is not None:
            exp, cached_db_id, cached_rows = cached
            if cached_db_id == db_ident and exp > now:
                return copy.deepcopy(cached_rows)

    col = db.collection("assessment_uploads")
    if cid and callable(getattr(col, "where", None)):
        snaps = col.where("course_id", "==", cid).stream()
    else:
        snaps = col.stream()
    rows: List[Dict[str, Any]] = []
    for snap in snaps:
        if not snap.exists:
            continue
        data = snap.to_dict() or {}
        if cid and str(data.get("course_id") or "").strip() != cid:
            continue
        uid = str(data.get("upload_id") or snap.id).strip()
        data["upload_id"] = uid
        rows.append(data)

    rows.sort(
        key=lambda r: (str(r.get("uploaded_at") or ""), str(r.get("upload_id") or "")),
        reverse=True,
    )
    with _CACHE_LOCK:
        _ASSESSMENT_UPLOADS_CACHE[cache_key] = (
            time.monotonic() + DEFAULT_CACHE_TTL_SECONDS,
            db_ident,
            copy.deepcopy(rows),
        )
        for r in rows:
            _ASSESSMENT_UPLOAD_ITEM_CACHE[r["upload_id"]] = (
                time.monotonic() + DEFAULT_CACHE_TTL_SECONDS,
                db_ident,
                copy.deepcopy(r),
            )
    return rows


def get_assessment_upload_db(upload_id: str) -> Optional[Dict[str, Any]]:
    """Fetches a single assessment upload metadata document by upload_id from Firestore."""
    uid = str(upload_id or "").strip()
    if not uid:
        return None
    db = _get_db()
    db_ident = id(db)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _ASSESSMENT_UPLOAD_ITEM_CACHE.get(uid)
        if cached is not None:
            exp, cached_db_id, cached_doc = cached
            if cached_db_id == db_ident and exp > now:
                return copy.deepcopy(cached_doc)

    snap = db.collection("assessment_uploads").document(_safe_doc_id(uid)).get()
    if not snap.exists:
        return None
    data = snap.to_dict() or {}
    data.setdefault("upload_id", uid)
    with _CACHE_LOCK:
        _ASSESSMENT_UPLOAD_ITEM_CACHE[uid] = (
            time.monotonic() + DEFAULT_CACHE_TTL_SECONDS,
            db_ident,
            copy.deepcopy(data),
        )
    return data


def delete_assessment_upload_db(upload_id: str) -> bool:
    """Deletes an assessment upload metadata document from Firestore."""
    uid = str(upload_id or "").strip()
    if not uid:
        return False
    db = _get_db()
    ref = db.collection("assessment_uploads").document(_safe_doc_id(uid))
    snap = ref.get()
    existed = snap.exists
    cid = (snap.to_dict() or {}).get("course_id") if existed else None
    ref.delete()
    invalidate_assessment_uploads_cache(course_id=cid, upload_id=uid)
    return bool(existed)


def save_assessment_upload_blob_db(upload_id: str, raw_bytes: bytes) -> Dict[str, Any]:
    """
    Stores raw upload bytes in Firestore `assessment_upload_blobs` collection,
    splitting base64 into <= BLOB_CHUNK_MAX_BYTES (<= 350,000-char) chunk docs.
    """
    uid = str(upload_id or "").strip()
    if not uid:
        raise ValueError("upload_id is required to save an assessment upload blob.")
    payload = bytes(raw_bytes or b"")
    b64_str = base64.b64encode(payload).decode("ascii")
    chunk_step = min(300_000, max(10_000, int(BLOB_CHUNK_MAX_BYTES)))
    parts = [b64_str[i:i + chunk_step] for i in range(0, len(b64_str), chunk_step)] or [""]
    total_chunks = len(parts)
    safe_uid = _safe_doc_id(uid)
    now_ts = time_utils.now_iso()

    db = _get_db()
    col = db.collection("assessment_upload_blobs")

    # Remove any prior stale chunks before writing new ones
    delete_assessment_upload_blob_db(uid)

    for idx, chunk_str in enumerate(parts):
        doc_id = f"{safe_uid}__chunk_{idx}"
        col.document(doc_id).set({
            "upload_id": uid,
            "chunk_index": idx,
            "chunk_count": total_chunks,
            "total_bytes": len(payload),
            "data_b64": chunk_str,
            "updated_at": now_ts,
        })

    return {"upload_id": uid, "byte_size": len(payload), "chunk_count": total_chunks}


def load_assessment_upload_blob_db(upload_id: str) -> Optional[bytes]:
    """Reassembles chunked base64 upload bytes from Firestore `assessment_upload_blobs`."""
    uid = str(upload_id or "").strip()
    if not uid:
        return None
    safe_uid = _safe_doc_id(uid)
    db = _get_db()
    col = db.collection("assessment_upload_blobs")

    chunk_docs: List[Dict[str, Any]] = []
    first_snap = col.document(f"{safe_uid}__chunk_0").get()
    if first_snap.exists:
        d0 = first_snap.to_dict() or {}
        chunk_docs.append(d0)
        try:
            cnt = int(d0.get("chunk_count") or 1)
        except (TypeError, ValueError):
            cnt = 1
        for idx in range(1, cnt):
            s = col.document(f"{safe_uid}__chunk_{idx}").get()
            if s.exists:
                chunk_docs.append(s.to_dict() or {})
    elif callable(getattr(col, "where", None)):
        for s in col.where("upload_id", "==", uid).stream():
            if s.exists:
                chunk_docs.append(s.to_dict() or {})

    if not chunk_docs:
        return None

    chunk_docs.sort(key=lambda d: int(d.get("chunk_index") or 0))
    b64_merged = "".join(str(d.get("data_b64") or "") for d in chunk_docs)
    if not b64_merged:
        return b""
    return base64.b64decode(b64_merged.encode("ascii"))


def delete_assessment_upload_blob_db(upload_id: str) -> bool:
    """Deletes all chunk documents for upload_id from Firestore `assessment_upload_blobs`."""
    uid = str(upload_id or "").strip()
    if not uid:
        return False
    safe_uid = _safe_doc_id(uid)
    db = _get_db()
    col = db.collection("assessment_upload_blobs")
    deleted = False

    idx = 0
    while True:
        ref = col.document(f"{safe_uid}__chunk_{idx}")
        snap = ref.get()
        if not snap.exists:
            break
        data = snap.to_dict() or {}
        ref.delete()
        deleted = True
        idx += 1
        try:
            total_c = int(data.get("chunk_count") or 0)
            if total_c and idx >= total_c:
                break
        except (TypeError, ValueError):
            pass

    if callable(getattr(col, "where", None)):
        try:
            for snap in list(col.where("upload_id", "==", uid).stream()):
                if snap.exists:
                    snap.reference.delete()
                    deleted = True
        except Exception as err:
            logger.debug("Chunked blob query cleanup skipped for %s: %s", uid, err)

    return deleted


# ==============================================================================
# STUDENT MANUAL GRADES OVERLAY (Firestore collection: student_manual_grades)
# Isolated from Consolidated Class Records (`courses` collection).
# ==============================================================================

def _normalize_fs_manual_grade(entry: Dict[str, Any]) -> Dict[str, Any]:
    import db_persistence as _dbp
    return _dbp._normalize_student_manual_grade_entry(dict(entry or {}))


def _sort_manual_grade_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows.sort(
        key=lambda r: (
            str(r.get("academic_year") or ""),
            str(r.get("semester") or ""),
            str(r.get("course_code") or ""),
            str(r.get("encoded_at_pst") or ""),
            str(r.get("entry_id") or ""),
        )
    )
    return rows


def list_student_manual_grades_db(student_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Lists manual grade overlay entries from Firestore (case-insensitive trimmed student_id filter)."""
    sid_low = ""
    if student_id is not None:
        sid = str(student_id or "").strip()
        if not sid:
            return []
        sid_low = sid.lower()
    cache_key = sid_low if sid_low else "__all__"
    db = _get_db()
    db_ident = id(db)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _MANUAL_GRADES_CACHE.get(cache_key)
        if cached is not None:
            exp, cached_db_id, cached_rows = cached
            if cached_db_id == db_ident and exp > now:
                return copy.deepcopy(cached_rows)
        all_cached = _MANUAL_GRADES_CACHE.get("__all__")
        if sid_low and all_cached is not None:
            exp, cached_db_id, cached_all = all_cached
            if cached_db_id == db_ident and exp > now:
                filtered = [
                    copy.deepcopy(r)
                    for r in cached_all
                    if str(r.get("student_id") or "").strip().lower() == sid_low
                ]
                _MANUAL_GRADES_CACHE[sid_low] = (
                    exp,
                    db_ident,
                    copy.deepcopy(filtered),
                )
                return filtered

    all_rows: List[Dict[str, Any]] = []
    for snap in db.collection("student_manual_grades").stream():
        if not snap.exists:
            continue
        data = snap.to_dict() or {}
        if not str(data.get("entry_id") or "").strip():
            data["entry_id"] = snap.id
        if not str(data.get("student_id") or "").strip():
            continue
        try:
            norm = _normalize_fs_manual_grade(data)
        except ValueError:
            continue
        all_rows.append(norm)

    _sort_manual_grade_rows(all_rows)
    expires_at = time.monotonic() + DEFAULT_CACHE_TTL_SECONDS
    with _CACHE_LOCK:
        _MANUAL_GRADES_CACHE["__all__"] = (
            expires_at,
            db_ident,
            copy.deepcopy(all_rows),
        )
        if sid_low:
            filtered = [
                r for r in all_rows if str(r.get("student_id") or "").strip().lower() == sid_low
            ]
            _MANUAL_GRADES_CACHE[sid_low] = (
                expires_at,
                db_ident,
                copy.deepcopy(filtered),
            )
            return copy.deepcopy(filtered)
    return copy.deepcopy(all_rows)


def get_student_manual_grade_db(entry_id: str) -> Optional[Dict[str, Any]]:
    """Fetches a single manual grade overlay entry by entry_id from Firestore."""
    eid = str(entry_id or "").strip()
    if not eid:
        return None
    db = _get_db()
    snap = db.collection("student_manual_grades").document(_safe_doc_id(eid)).get()
    if not snap.exists:
        return None
    data = snap.to_dict() or {}
    if not str(data.get("entry_id") or "").strip():
        data["entry_id"] = eid
    if not str(data.get("student_id") or "").strip():
        return None
    return _normalize_fs_manual_grade(data)


def save_student_manual_grade_db(entry: Dict[str, Any]) -> Dict[str, Any]:
    """Inserts or updates a manual grade overlay entry in Firestore `student_manual_grades`."""
    payload = _normalize_fs_manual_grade(entry)
    db = _get_db()
    ref = db.collection("student_manual_grades").document(_safe_doc_id(payload["entry_id"]))
    snap = ref.get()
    old_sid = None
    if snap.exists:
        existing = snap.to_dict() or {}
        old_sid = str(existing.get("student_id") or "").strip() or None
        for k in ("encoded_by_username", "encoded_by_name", "encoded_by_role", "encoded_at_pst"):
            if existing.get(k):
                payload[k] = existing[k]
    ref.set(payload)
    invalidate_manual_grades_cache(student_id=payload["student_id"])
    if old_sid and old_sid.lower() != payload["student_id"].lower():
        invalidate_manual_grades_cache(student_id=old_sid)
    return copy.deepcopy(payload)


def delete_student_manual_grade_db(entry_id: str) -> bool:
    """Deletes a manual grade overlay entry from Firestore `student_manual_grades`."""
    eid = str(entry_id or "").strip()
    if not eid:
        return False
    db = _get_db()
    ref = db.collection("student_manual_grades").document(_safe_doc_id(eid))
    snap = ref.get()
    existed = snap.exists
    sid = (snap.to_dict() or {}).get("student_id") if existed else None
    ref.delete()
    if existed:
        invalidate_manual_grades_cache(student_id=sid or None)
    return bool(existed)


# ==============================================================================
# STUDENT TRANSCRIPT OVERRIDES (Firestore collection: student_transcript_overrides)
# Non-destructive Class Record exclusions from Unofficial TOR & standing calc.
# ==============================================================================

def _normalize_fs_transcript_override(override: Dict[str, Any]) -> Dict[str, Any]:
    import db_persistence as _dbp
    return _dbp._normalize_student_transcript_override(dict(override or {}))


def _sort_transcript_override_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows.sort(
        key=lambda r: (
            str(r.get("academic_year") or ""),
            str(r.get("semester") or ""),
            str(r.get("course_code") or ""),
            str(r.get("removed_at_pst") or ""),
            str(r.get("override_id") or ""),
        )
    )
    return rows


def list_student_transcript_overrides_db(student_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Lists transcript overrides from Firestore (case-insensitive trimmed student_id filter)."""
    sid_low = ""
    if student_id is not None:
        sid = str(student_id or "").strip()
        if not sid:
            return []
        sid_low = sid.lower()
    cache_key = sid_low if sid_low else "__all__"
    db = _get_db()
    db_ident = id(db)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _TRANSCRIPT_OVERRIDES_CACHE.get(cache_key)
        if cached is not None:
            exp, cached_db_id, cached_rows = cached
            if cached_db_id == db_ident and exp > now:
                return copy.deepcopy(cached_rows)
        all_cached = _TRANSCRIPT_OVERRIDES_CACHE.get("__all__")
        if sid_low and all_cached is not None:
            exp, cached_db_id, cached_all = all_cached
            if cached_db_id == db_ident and exp > now:
                filtered = [
                    copy.deepcopy(r)
                    for r in cached_all
                    if str(r.get("student_id") or "").strip().lower() == sid_low
                ]
                _TRANSCRIPT_OVERRIDES_CACHE[sid_low] = (exp, db_ident, copy.deepcopy(filtered))
                return filtered

    all_rows: List[Dict[str, Any]] = []
    for snap in db.collection("student_transcript_overrides").stream():
        if not snap.exists:
            continue
        data = snap.to_dict() or {}
        if not str(data.get("override_id") or "").strip():
            data["override_id"] = snap.id
        if not str(data.get("student_id") or "").strip():
            continue
        try:
            norm = _normalize_fs_transcript_override(data)
        except ValueError:
            continue
        all_rows.append(norm)

    _sort_transcript_override_rows(all_rows)
    expires_at = time.monotonic() + DEFAULT_CACHE_TTL_SECONDS
    with _CACHE_LOCK:
        _TRANSCRIPT_OVERRIDES_CACHE["__all__"] = (expires_at, db_ident, copy.deepcopy(all_rows))
        if sid_low:
            filtered = [
                r for r in all_rows if str(r.get("student_id") or "").strip().lower() == sid_low
            ]
            _TRANSCRIPT_OVERRIDES_CACHE[sid_low] = (expires_at, db_ident, copy.deepcopy(filtered))
            return copy.deepcopy(filtered)
    return copy.deepcopy(all_rows)


def get_student_transcript_override_db(override_id: str) -> Optional[Dict[str, Any]]:
    """Fetches a single transcript override by override_id from Firestore."""
    oid = str(override_id or "").strip()
    if not oid:
        return None
    db = _get_db()
    snap = db.collection("student_transcript_overrides").document(_safe_doc_id(oid)).get()
    if not snap.exists:
        return None
    data = snap.to_dict() or {}
    if not str(data.get("override_id") or "").strip():
        data["override_id"] = oid
    if not str(data.get("student_id") or "").strip():
        return None
    return _normalize_fs_transcript_override(data)


def save_student_transcript_override_db(override: Dict[str, Any]) -> Dict[str, Any]:
    """Inserts or updates a transcript override in Firestore `student_transcript_overrides`."""
    payload = _normalize_fs_transcript_override(override)
    db = _get_db()
    ref = db.collection("student_transcript_overrides").document(_safe_doc_id(payload["override_id"]))
    snap = ref.get()
    old_sid = None
    if snap.exists:
        existing = snap.to_dict() or {}
        old_sid = str(existing.get("student_id") or "").strip() or None
        for k in ("removed_by_username", "removed_by_name", "removed_by_role", "removed_at_pst"):
            if existing.get(k):
                payload[k] = existing[k]
    ref.set(payload)
    invalidate_transcript_overrides_cache(student_id=payload["student_id"])
    if old_sid and old_sid.lower() != payload["student_id"].lower():
        invalidate_transcript_overrides_cache(student_id=old_sid)
    return copy.deepcopy(payload)


def delete_student_transcript_override_db(override_id: str) -> bool:
    """Deletes a transcript override from Firestore `student_transcript_overrides`."""
    oid = str(override_id or "").strip()
    if not oid:
        return False
    db = _get_db()
    ref = db.collection("student_transcript_overrides").document(_safe_doc_id(oid))
    snap = ref.get()
    existed = snap.exists
    sid = (snap.to_dict() or {}).get("student_id") if existed else None
    ref.delete()
    if existed:
        invalidate_transcript_overrides_cache(student_id=sid or None)
    return bool(existed)


# ==============================================================================
# DELINQUENCY NOTICES (Firestore collection: delinquency_notices)
# Immutable audit trail of issued Official Notices of Academic Delinquency.
# ==============================================================================

def _normalize_fs_delinquency_notice(notice: Dict[str, Any]) -> Dict[str, Any]:
    import db_persistence as _dbp
    return _dbp._normalize_delinquency_notice(dict(notice or {}))


def _sort_delinquency_notice_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows.sort(
        key=lambda r: (
            str(r.get("issued_at_pst") or ""),
            str(r.get("notice_id") or ""),
        ),
        reverse=True,
    )
    return rows


def list_delinquency_notices_db(student_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Lists delinquency notices from Firestore (newest first, case-insensitive trimmed student_id)."""
    sid_low = ""
    if student_id is not None:
        sid = str(student_id or "").strip()
        if not sid:
            return []
        sid_low = sid.lower()
    cache_key = sid_low if sid_low else "__all__"
    db = _get_db()
    db_ident = id(db)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _DELINQUENCY_NOTICES_CACHE.get(cache_key)
        if cached is not None:
            exp, cached_db_id, cached_rows = cached
            if cached_db_id == db_ident and exp > now:
                return copy.deepcopy(cached_rows)
        all_cached = _DELINQUENCY_NOTICES_CACHE.get("__all__")
        if sid_low and all_cached is not None:
            exp, cached_db_id, cached_all = all_cached
            if cached_db_id == db_ident and exp > now:
                filtered = [
                    copy.deepcopy(r)
                    for r in cached_all
                    if str(r.get("student_id") or "").strip().lower() == sid_low
                ]
                _DELINQUENCY_NOTICES_CACHE[sid_low] = (exp, db_ident, copy.deepcopy(filtered))
                return filtered

    all_rows: List[Dict[str, Any]] = []
    for snap in db.collection("delinquency_notices").stream():
        if not snap.exists:
            continue
        data = snap.to_dict() or {}
        if not str(data.get("notice_id") or "").strip():
            data["notice_id"] = snap.id
        if not str(data.get("student_id") or "").strip():
            continue
        try:
            norm = _normalize_fs_delinquency_notice(data)
        except ValueError:
            continue
        all_rows.append(norm)

    _sort_delinquency_notice_rows(all_rows)
    expires_at = time.monotonic() + DEFAULT_CACHE_TTL_SECONDS
    with _CACHE_LOCK:
        _DELINQUENCY_NOTICES_CACHE["__all__"] = (expires_at, db_ident, copy.deepcopy(all_rows))
        if sid_low:
            filtered = [
                r for r in all_rows if str(r.get("student_id") or "").strip().lower() == sid_low
            ]
            _DELINQUENCY_NOTICES_CACHE[sid_low] = (expires_at, db_ident, copy.deepcopy(filtered))
            return copy.deepcopy(filtered)
    return copy.deepcopy(all_rows)


def get_delinquency_notice_db(notice_id: str) -> Optional[Dict[str, Any]]:
    """Fetches a single delinquency notice by notice_id from Firestore."""
    nid = str(notice_id or "").strip()
    if not nid:
        return None
    db = _get_db()
    snap = db.collection("delinquency_notices").document(_safe_doc_id(nid)).get()
    if not snap.exists:
        return None
    data = snap.to_dict() or {}
    if not str(data.get("notice_id") or "").strip():
        data["notice_id"] = nid
    if not str(data.get("student_id") or "").strip():
        return None
    return _normalize_fs_delinquency_notice(data)


def save_delinquency_notice_db(notice: Dict[str, Any]) -> Dict[str, Any]:
    """Inserts or updates a delinquency notice audit record in Firestore `delinquency_notices`."""
    payload = _normalize_fs_delinquency_notice(notice)
    db = _get_db()
    ref = db.collection("delinquency_notices").document(_safe_doc_id(payload["notice_id"]))
    snap = ref.get()
    old_sid = None
    if snap.exists:
        existing = snap.to_dict() or {}
        old_sid = str(existing.get("student_id") or "").strip() or None
        for k in ("issued_by_username", "issued_by_name", "issued_by_role", "issued_at_pst"):
            if existing.get(k):
                payload[k] = existing[k]
    ref.set(payload)
    invalidate_delinquency_notices_cache(student_id=payload["student_id"])
    if old_sid and old_sid.lower() != payload["student_id"].lower():
        invalidate_delinquency_notices_cache(student_id=old_sid)
    return copy.deepcopy(payload)


# ==============================================================================
# STUDENT LEAVE OF ABSENCE (LOA) OVERLAY (Firestore: student_loa_records & blobs)
# ==============================================================================

def _normalize_fs_loa_record(record: Dict[str, Any]) -> Dict[str, Any]:
    import db_persistence as _dbp
    return _dbp._normalize_student_loa_record(dict(record or {}))


def _sort_loa_record_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows.sort(
        key=lambda r: (
            str(r.get("academic_year") or ""),
            str(r.get("semester") or ""),
            str(r.get("recorded_at_pst") or ""),
            str(r.get("loa_id") or ""),
        )
    )
    return rows


def _filter_loa_revoked(rows: List[Dict[str, Any]], include_revoked: bool) -> List[Dict[str, Any]]:
    if include_revoked:
        return [copy.deepcopy(r) for r in rows]
    return [copy.deepcopy(r) for r in rows if not bool(r.get("is_revoked"))]


def list_student_loa_records_db(
    student_id: Optional[str] = None,
    include_revoked: bool = True,
) -> List[Dict[str, Any]]:
    """Lists student LOA overlay records from Firestore (case-insensitive trimmed student_id filter)."""
    sid_low = ""
    if student_id is not None:
        sid = str(student_id or "").strip()
        if not sid:
            return []
        sid_low = sid.lower()
    cache_key = sid_low if sid_low else "__all__"
    db = _get_db()
    db_ident = id(db)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _loa_records_cache.get(cache_key)
        if cached is not None:
            exp, cached_db_id, cached_rows = cached
            if cached_db_id == db_ident and exp > now:
                return _filter_loa_revoked(cached_rows, include_revoked)
        all_cached = _loa_records_cache.get("__all__")
        if sid_low and all_cached is not None:
            exp, cached_db_id, cached_all = all_cached
            if cached_db_id == db_ident and exp > now:
                filtered = [
                    copy.deepcopy(r)
                    for r in cached_all
                    if str(r.get("student_id") or "").strip().lower() == sid_low
                ]
                _loa_records_cache[sid_low] = (exp, db_ident, copy.deepcopy(filtered))
                return _filter_loa_revoked(filtered, include_revoked)

    all_rows: List[Dict[str, Any]] = []
    for snap in db.collection("student_loa_records").stream():
        if not snap.exists:
            continue
        data = snap.to_dict() or {}
        if not str(data.get("loa_id") or "").strip():
            data["loa_id"] = snap.id
        if not str(data.get("student_id") or "").strip():
            continue
        try:
            norm = _normalize_fs_loa_record(data)
        except ValueError:
            continue
        all_rows.append(norm)

    _sort_loa_record_rows(all_rows)
    expires_at = time.monotonic() + DEFAULT_CACHE_TTL_SECONDS
    with _CACHE_LOCK:
        _loa_records_cache["__all__"] = (expires_at, db_ident, copy.deepcopy(all_rows))
        if sid_low:
            filtered = [
                r for r in all_rows if str(r.get("student_id") or "").strip().lower() == sid_low
            ]
            _loa_records_cache[sid_low] = (expires_at, db_ident, copy.deepcopy(filtered))
            return _filter_loa_revoked(filtered, include_revoked)
    return _filter_loa_revoked(all_rows, include_revoked)


def get_student_loa_record_db(loa_id: str) -> Optional[Dict[str, Any]]:
    """Fetches a single student LOA record by loa_id from Firestore."""
    lid = str(loa_id or "").strip()
    if not lid:
        return None
    db = _get_db()
    snap = db.collection("student_loa_records").document(_safe_doc_id(lid)).get()
    if not snap.exists:
        return None
    data = snap.to_dict() or {}
    if not str(data.get("loa_id") or "").strip():
        data["loa_id"] = lid
    if not str(data.get("student_id") or "").strip():
        return None
    return _normalize_fs_loa_record(data)


def save_student_loa_record_db(record: Dict[str, Any]) -> Dict[str, Any]:
    """Upserts a student LOA record in Firestore `student_loa_records` and invalidates cache."""
    payload = _normalize_fs_loa_record(record)
    db = _get_db()
    ref = db.collection("student_loa_records").document(_safe_doc_id(payload["loa_id"]))
    snap = ref.get()
    old_sid = None
    if snap.exists:
        existing = snap.to_dict() or {}
        old_sid = str(existing.get("student_id") or "").strip() or None
        for k in ("recorded_by_username", "recorded_by_name", "recorded_by_role", "recorded_at_pst"):
            if existing.get(k):
                payload[k] = existing[k]
    ref.set(payload)
    invalidate_loa_cache(student_id=payload["student_id"])
    if old_sid and old_sid.lower() != payload["student_id"].lower():
        invalidate_loa_cache(student_id=old_sid)
    return copy.deepcopy(payload)


def delete_student_loa_record_db(loa_id: str) -> bool:
    """Deletes a student LOA record from Firestore `student_loa_records` and invalidates cache."""
    lid = str(loa_id or "").strip()
    if not lid:
        return False
    db = _get_db()
    ref = db.collection("student_loa_records").document(_safe_doc_id(lid))
    snap = ref.get()
    existed = snap.exists
    sid = (snap.to_dict() or {}).get("student_id") if existed else None
    ref.delete()
    if existed:
        invalidate_loa_cache(student_id=sid or None)
    return bool(existed)


def save_student_loa_blob_db(blob_id: str, raw_bytes: bytes) -> Dict[str, Any]:
    """
    Stores raw LOA attachment bytes in Firestore `student_loa_blobs` collection,
    splitting base64 into <= BLOB_CHUNK_MAX_BYTES chunk docs (mirroring assessment_upload_blobs).
    """
    bid = str(blob_id or "").strip()
    if not bid:
        raise ValueError("blob_id is required to save a student LOA blob.")
    payload = bytes(raw_bytes or b"")
    b64_str = base64.b64encode(payload).decode("ascii")
    chunk_step = min(300_000, max(10_000, int(BLOB_CHUNK_MAX_BYTES)))
    parts = [b64_str[i:i + chunk_step] for i in range(0, len(b64_str), chunk_step)] or [""]
    total_chunks = len(parts)
    safe_bid = _safe_doc_id(bid)
    now_ts = time_utils.now_iso()

    db = _get_db()
    col = db.collection("student_loa_blobs")

    delete_student_loa_blob_db(bid)

    for idx, chunk_str in enumerate(parts):
        doc_id = f"{safe_bid}__chunk_{idx}"
        col.document(doc_id).set({
            "blob_id": bid,
            "chunk_index": idx,
            "chunk_count": total_chunks,
            "total_bytes": len(payload),
            "data_b64": chunk_str,
            "updated_at": now_ts,
        })

    return {"blob_id": bid, "byte_size": len(payload), "chunk_count": total_chunks}


def load_student_loa_blob_db(blob_id: str) -> Optional[bytes]:
    """Reassembles chunked base64 LOA attachment bytes from Firestore `student_loa_blobs`."""
    bid = str(blob_id or "").strip()
    if not bid:
        return None
    safe_bid = _safe_doc_id(bid)
    db = _get_db()
    col = db.collection("student_loa_blobs")

    chunk_docs: List[Dict[str, Any]] = []
    first_snap = col.document(f"{safe_bid}__chunk_0").get()
    if first_snap.exists:
        d0 = first_snap.to_dict() or {}
        chunk_docs.append(d0)
        try:
            cnt = int(d0.get("chunk_count") or 1)
        except (TypeError, ValueError):
            cnt = 1
        for idx in range(1, cnt):
            s = col.document(f"{safe_bid}__chunk_{idx}").get()
            if s.exists:
                chunk_docs.append(s.to_dict() or {})
    elif callable(getattr(col, "where", None)):
        for s in col.where("blob_id", "==", bid).stream():
            if s.exists:
                chunk_docs.append(s.to_dict() or {})

    if not chunk_docs:
        return None

    chunk_docs.sort(key=lambda d: int(d.get("chunk_index") or 0))
    b64_merged = "".join(str(d.get("data_b64") or "") for d in chunk_docs)
    if not b64_merged:
        return b""
    return base64.b64decode(b64_merged.encode("ascii"))


def delete_student_loa_blob_db(blob_id: str) -> bool:
    """Deletes all chunk documents for blob_id from Firestore `student_loa_blobs`."""
    bid = str(blob_id or "").strip()
    if not bid:
        return False
    safe_bid = _safe_doc_id(bid)
    db = _get_db()
    col = db.collection("student_loa_blobs")
    deleted = False

    idx = 0
    while True:
        ref = col.document(f"{safe_bid}__chunk_{idx}")
        snap = ref.get()
        if not snap.exists:
            break
        data = snap.to_dict() or {}
        ref.delete()
        deleted = True
        idx += 1
        try:
            total_c = int(data.get("chunk_count") or 0)
            if total_c and idx >= total_c:
                break
        except (TypeError, ValueError):
            pass

    if callable(getattr(col, "where", None)):
        try:
            for snap in list(col.where("blob_id", "==", bid).stream()):
                if snap.exists:
                    snap.reference.delete()
                    deleted = True
        except Exception as err:
            logger.debug("Chunked LOA blob query cleanup skipped for %s: %s", bid, err)

    return deleted


# ==============================================================================
# SEMESTRAL REPORT NARRATIVES OVERLAY (Firestore: semestral_report_narratives)
# ==============================================================================

def _normalize_fs_semestral_narrative(record: Dict[str, Any]) -> Dict[str, Any]:
    import db_persistence as _dbp
    return _dbp._normalize_semestral_narrative_record(dict(record or {}))


def _sort_semestral_narrative_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows.sort(
        key=lambda r: (
            str(r.get("program_code") or ""),
            str(r.get("academic_year") or ""),
            str(r.get("semester") or ""),
            str(r.get("narrative_key") or ""),
        )
    )
    rows.sort(key=lambda r: str(r.get("academic_year") or ""), reverse=True)
    rows.sort(key=lambda r: str(r.get("program_code") or ""))
    return rows


def list_semestral_report_narratives_db(
    program_code: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Lists semestral report narrative overlays from Firestore."""
    pc_up = ""
    if program_code is not None:
        pc_up = str(program_code or "").strip().upper()
        if not pc_up:
            return []
    cache_key = f"__prog__:{pc_up}" if pc_up else "__all__"
    db = _get_db()
    db_ident = id(db)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _semestral_narratives_cache.get(cache_key)
        if cached is not None:
            exp, cached_db_id, cached_rows = cached
            if cached_db_id == db_ident and exp > now:
                return [copy.deepcopy(r) for r in cached_rows]
        all_cached = _semestral_narratives_cache.get("__all__")
        if pc_up and all_cached is not None:
            exp, cached_db_id, cached_all = all_cached
            if cached_db_id == db_ident and exp > now:
                filtered = [
                    copy.deepcopy(r)
                    for r in cached_all
                    if str(r.get("program_code") or "").strip().upper() == pc_up
                ]
                _semestral_narratives_cache[cache_key] = (exp, db_ident, copy.deepcopy(filtered))
                return filtered

    all_rows: List[Dict[str, Any]] = []
    for snap in db.collection(COL_SEMESTRAL_NARRATIVES).stream():
        if not snap.exists:
            continue
        data = snap.to_dict() or {}
        try:
            norm = _normalize_fs_semestral_narrative(data)
        except ValueError:
            continue
        all_rows.append(norm)

    _sort_semestral_narrative_rows(all_rows)
    expires_at = time.monotonic() + DEFAULT_CACHE_TTL_SECONDS
    with _CACHE_LOCK:
        _semestral_narratives_cache["__all__"] = (expires_at, db_ident, copy.deepcopy(all_rows))
        if pc_up:
            filtered = [
                r for r in all_rows if str(r.get("program_code") or "").strip().upper() == pc_up
            ]
            _semestral_narratives_cache[cache_key] = (expires_at, db_ident, copy.deepcopy(filtered))
            return [copy.deepcopy(r) for r in filtered]
    return [copy.deepcopy(r) for r in all_rows]


def get_semestral_report_narrative_db(
    program_code: str,
    academic_year: str,
    semester: str,
) -> Optional[Dict[str, Any]]:
    """Fetches a single semestral report narrative overlay from Firestore."""
    import db_persistence as _dbp

    pc = str(program_code or "").strip().upper()
    ay = str(academic_year or "").strip()
    sem = str(semester or "").strip()
    if not pc or not ay or not sem:
        return None
    nkey = _dbp.make_semestral_narrative_key(pc, ay, sem)
    cache_key = f"__key__:{nkey}"

    db = _get_db()
    db_ident = id(db)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _semestral_narratives_cache.get(cache_key)
        if cached is not None:
            exp, cached_db_id, cached_rows = cached
            if cached_db_id == db_ident and exp > now:
                return copy.deepcopy(cached_rows[0]) if cached_rows else None

    snap = db.collection(COL_SEMESTRAL_NARRATIVES).document(_safe_doc_id(nkey)).get()
    if not snap.exists:
        expires_at = time.monotonic() + DEFAULT_CACHE_TTL_SECONDS
        with _CACHE_LOCK:
            _semestral_narratives_cache[cache_key] = (expires_at, db_ident, [])
        return None

    data = snap.to_dict() or {}
    try:
        norm = _normalize_fs_semestral_narrative(data)
    except ValueError:
        return None

    expires_at = time.monotonic() + DEFAULT_CACHE_TTL_SECONDS
    with _CACHE_LOCK:
        _semestral_narratives_cache[cache_key] = (expires_at, db_ident, [copy.deepcopy(norm)])
    return copy.deepcopy(norm)


def save_semestral_report_narrative_db(record: Dict[str, Any]) -> Dict[str, Any]:
    """Upserts a semestral report narrative overlay in Firestore with PST timestamps."""
    payload = _normalize_fs_semestral_narrative(record)
    now_pst = time_utils.now_iso()
    payload["updated_at_pst"] = now_pst
    if payload["revision_status"] == "finalized" and not payload["finalized_at_pst"]:
        payload["finalized_at_pst"] = now_pst

    db = _get_db()
    doc_id = _safe_doc_id(payload["narrative_key"])
    ref = db.collection(COL_SEMESTRAL_NARRATIVES).document(doc_id)
    snap = ref.get()
    if snap.exists:
        existing = snap.to_dict() or {}
        if existing.get("created_at_pst"):
            payload["created_at_pst"] = str(existing["created_at_pst"]).strip()

    doc_data = copy.deepcopy(payload)
    doc_data["payload_json"] = json.dumps(payload, ensure_ascii=False)
    ref.set(doc_data)
    invalidate_semestral_narratives_cache(narrative_key=payload["narrative_key"])
    return copy.deepcopy(payload)


def delete_semestral_report_narrative_db(
    program_code: str,
    academic_year: str,
    semester: str,
) -> bool:
    """Deletes a semestral report narrative overlay from Firestore and invalidates cache."""
    import db_persistence as _dbp

    pc = str(program_code or "").strip().upper()
    ay = str(academic_year or "").strip()
    sem = str(semester or "").strip()
    if not pc or not ay or not sem:
        return False
    nkey = _dbp.make_semestral_narrative_key(pc, ay, sem)

    db = _get_db()
    ref = db.collection(COL_SEMESTRAL_NARRATIVES).document(_safe_doc_id(nkey))
    snap = ref.get()
    existed = snap.exists
    ref.delete()
    invalidate_semestral_narratives_cache(narrative_key=nkey)
    return bool(existed)
