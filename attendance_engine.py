"""
attendance_engine.py - QR Code Class Attendance Engine, PST Window Evaluator,
Cursive E-Signature Resolver, Anti-Proxy Device Lock, and Excel/PDF Exporters.

All timestamps strictly use Philippine Standard Time (Asia/Manila, UTC+8) via `time_utils`.
"""

import base64
import copy
import hashlib
import io
import os
import re
import secrets
import tempfile
from datetime import datetime, time as dt_time
from typing import Any, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape as xml_escape

import openpyxl
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from fpdf import FPDF
from fpdf.fonts import FontFace

import db_persistence
import qr_codegen
import time_utils


# ---------------------------------------------------------------------------
# PST Time Helpers
# ---------------------------------------------------------------------------

def _now_pst() -> datetime:
    """Returns current timezone-aware Asia/Manila PST datetime."""
    now_fn = getattr(time_utils, "now_ph", None)
    if callable(now_fn):
        return now_fn()
    return time_utils.now_manila()


def format_pst_timestamp(iso_or_dt: Any) -> str:
    """Formats an ISO string or datetime in Asia/Manila PST, e.g. 'Dec 15, 2026 03:18:42 PM PST'."""
    dt = time_utils.parse_manila_dt(iso_or_dt)
    if dt is None:
        return str(iso_or_dt or "").strip()
    return dt.strftime("%b %d, %Y %I:%M:%S %p PST")


def _parse_start_time_pst(session_date: str, start_time_str: Optional[str]) -> str:
    """Combines session_date (YYYY-MM-DD) and optional start_time_str into an Asia/Manila ISO string."""
    raw_t = str(start_time_str or "").strip()
    if not raw_t:
        return _now_pst().isoformat(timespec="seconds")

    # If already a full ISO datetime
    if "T" in raw_t or len(raw_t) > 12:
        parsed = time_utils.parse_manila_dt(raw_t)
        if parsed is not None:
            return parsed.isoformat(timespec="seconds")

    try:
        base_date = datetime.strptime(session_date.strip(), "%Y-%m-%d").date()
    except Exception:
        base_date = _now_pst().date()

    parsed_time: Optional[dt_time] = None
    for fmt in ("%H:%M", "%H:%M:%S", "%I:%M %p", "%I:%M:%S %p"):
        try:
            parsed_time = datetime.strptime(raw_t.upper(), fmt).time()
            break
        except ValueError:
            continue

    if parsed_time is None:
        return _now_pst().isoformat(timespec="seconds")

    combined = datetime.combine(base_date, parsed_time).replace(tzinfo=time_utils.MANILA_TZ)
    return combined.isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Course / Student Metadata Helpers
# ---------------------------------------------------------------------------

def _norm_sid(raw_id: Any) -> str:
    s = str(raw_id or "").strip().strip("\"'")
    if "@" in s:
        s = s.split("@", 1)[0].strip()
    s = re.sub(r"\s*-\s*", "-", s)
    return s.strip().lower()


def _extract_course_info(course_doc: Dict[str, Any]) -> Dict[str, str]:
    bp = (course_doc or {}).get("blueprint") or {}
    meta = bp.get("metadata") or {}
    return {
        "course_id": str(course_doc.get("course_id") or course_doc.get("id") or "").strip(),
        "course_code": str(course_doc.get("course_code") or meta.get("course_code") or "").strip(),
        "course_title": str(course_doc.get("course_title") or meta.get("course_title") or "").strip(),
        "section": str(course_doc.get("section") or meta.get("section") or "").strip(),
        "instructor_name": str(
            meta.get("faculty_name")
            or course_doc.get("faculty_name")
            or course_doc.get("instructor_name")
            or course_doc.get("owner")
            or ""
        ).strip(),
        "owner_username": str(course_doc.get("owner") or "").strip(),
        "semester_ay": str(course_doc.get("semester_ay") or meta.get("semester_ay") or "").strip(),
        "college": str(meta.get("college") or course_doc.get("college") or "COLLEGE OF ENGINEERING").strip(),
        "program": str(course_doc.get("program") or meta.get("program_name") or "").strip(),
    }


def _student_full_name(s: Dict[str, Any]) -> str:
    name = (s.get("name") or s.get("student_name") or s.get("full_name") or "").strip()
    if name:
        return name
    last_n = str(s.get("last_name") or "").strip()
    first_n = str(s.get("first_name") or "").strip()
    mi = str(s.get("middle_initial") or "").strip()
    if last_n and first_n:
        return f"{last_n}, {first_n}{(' ' + mi) if mi else ''}".strip()
    return (last_n or first_n or str(s.get("student_id") or "")).strip()


def lookup_enrolled_student(
    course_doc: Dict[str, Any], student_id_input: str
) -> Optional[Dict[str, Any]]:
    """Case-insensitive match against `course_doc['blueprint']['students']`."""
    target = _norm_sid(student_id_input)
    if not target:
        return None
    target_compact = target.replace("-", "")
    students = ((course_doc or {}).get("blueprint") or {}).get("students") or []

    # Pass 1: exact normalized match
    for s in students:
        if not isinstance(s, dict):
            continue
        raw_sid = str(s.get("student_id") or "").strip()
        if not raw_sid:
            continue
        if _norm_sid(raw_sid) == target:
            return {
                "student_id": raw_sid,
                "full_name": _student_full_name(s),
                "program_year": str(s.get("program_year") or "").strip(),
                "raw": s,
            }

    # Pass 2: compact alphanumeric fallback (e.g. missing hyphen)
    for s in students:
        if not isinstance(s, dict):
            continue
        raw_sid = str(s.get("student_id") or "").strip()
        if not raw_sid:
            continue
        if _norm_sid(raw_sid).replace("-", "") == target_compact:
            return {
                "student_id": raw_sid,
                "full_name": _student_full_name(s),
                "program_year": str(s.get("program_year") or "").strip(),
                "raw": s,
            }
    return None


# ---------------------------------------------------------------------------
# E-Signature Generation & Resolution
# ---------------------------------------------------------------------------

def build_cursive_signature_svg(full_name: str, verification_hash: str) -> str:
    """Builds an XML-escaped cursive SVG e-signature returned as a base64 data URI."""
    clean_name = str(full_name or "Student").strip()
    clean_hash = str(verification_hash or "").strip()[:16]
    safe_name = xml_escape(clean_name)
    safe_hash = xml_escape(clean_hash)

    # Scale font slightly for long names so it stays neatly inside the signature box
    n_len = len(clean_name)
    font_size = 28 if n_len <= 18 else (23 if n_len <= 26 else 19)

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 280 86" width="280" height="86">'
        '<rect width="280" height="86" rx="6" fill="#FFFFFF"/>'
        '<path d="M22 57 Q140 53 258 57" stroke="#94A3B8" stroke-width="1.2" fill="none"/>'
        f'<text x="140" y="46" text-anchor="middle" '
        f'font-family="\'Brush Script MT\', \'Segoe Script\', \'Snell Roundhand\', \'Apple Chancery\', cursive" '
        f'font-size="{font_size}" font-style="italic" fill="#0F172A">{safe_name}</text>'
        f'<text x="140" y="73" text-anchor="middle" '
        f'font-family="\'Consolas\', \'Courier New\', monospace" '
        f'font-size="9.5" fill="#475569">E-Signed • Hash: {safe_hash}</text>'
        '</svg>'
    )
    b64 = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"


def resolve_student_signature(
    student_id: str,
    full_name: str,
    verification_hash: str,
    course_doc: Optional[Dict[str, Any]] = None,
) -> Tuple[str, str]:
    """
    Resolves student e-signature in priority order:
      1. Student Portal saved signature (`db_persistence.get_student_by_id`)
      2. Course syllabus acknowledgment signature (`course_doc['acknowledgments']` / `student_acknowledgments`)
      3. Generated cursive SVG fallback (`build_cursive_signature_svg`)
    """
    target_sid = _norm_sid(student_id)
    target_name = str(full_name or "").strip().lower()

    # 1. Student Portal saved signature
    try:
        getter = getattr(db_persistence, "get_student_by_id", None)
        if callable(getter) and student_id:
            st_rec = getter(student_id)
            if isinstance(st_rec, dict):
                sig = str(st_rec.get("signature_data") or "").strip()
                if sig:
                    return sig, "portal_saved"
    except Exception:
        pass

    # 2. Course acknowledgments saved signature
    if isinstance(course_doc, dict):
        wf = course_doc.get("workflow") or {}
        bp = course_doc.get("blueprint") or {}
        ack_lists = [
            course_doc.get("acknowledgments"),
            course_doc.get("student_acknowledgments"),
            wf.get("student_acknowledgments"),
            bp.get("student_acknowledgments"),
        ]
        for acks in ack_lists:
            if not isinstance(acks, list):
                continue
            for ack in acks:
                if not isinstance(ack, dict):
                    continue
                sig = str(ack.get("signature_data") or "").strip()
                if not sig:
                    continue
                ack_sid = _norm_sid(ack.get("student_id"))
                ack_name = str(ack.get("student_name") or "").strip().lower()
                if (target_sid and ack_sid == target_sid) or (target_name and ack_name == target_name):
                    return sig, "syllabus_ack_saved"

    # 3. Generated cursive SVG fallback
    return build_cursive_signature_svg(full_name, verification_hash), "generated_cursive"


# ---------------------------------------------------------------------------
# PST Time Window Evaluation
# ---------------------------------------------------------------------------

def evaluate_time_window(
    session_rec: Dict[str, Any], now_dt: Any = None
) -> Dict[str, Any]:
    """
    Evaluates the attendance session's Present/Tardy/Absent window against Asia/Manila PST.
      - 0 <= elapsed_minutes <= present_cutoff_min -> "Present"
      - present_cutoff_min < elapsed_minutes <= tardy_cutoff_min -> "Tardy"
      - elapsed_minutes > tardy_cutoff_min or status != "active" -> "Absent", is_open = False
    """
    status = str((session_rec or {}).get("status") or "active").strip().lower()
    stype = str((session_rec or {}).get("session_type") or "regular").strip().lower()

    try:
        present_cutoff = max(0, int((session_rec or {}).get("present_cutoff_min", 15)))
    except (TypeError, ValueError):
        present_cutoff = 15
    try:
        tardy_cutoff = max(present_cutoff, int((session_rec or {}).get("tardy_cutoff_min", 30)))
    except (TypeError, ValueError):
        tardy_cutoff = max(present_cutoff, 30)

    if stype == "no_class" or status == "no_class":
        return {
            "elapsed_seconds": 0,
            "elapsed_minutes": 0.0,
            "present_remaining_sec": 0,
            "tardy_remaining_sec": 0,
            "present_cutoff_min": present_cutoff,
            "tardy_cutoff_min": tardy_cutoff,
            "window_status": "No Class",
            "is_open": False,
        }

    cur_dt = time_utils.parse_manila_dt(now_dt) if now_dt is not None else _now_pst()
    if cur_dt is None:
        cur_dt = _now_pst()

    start_dt = time_utils.parse_manila_dt((session_rec or {}).get("started_at"))
    if start_dt is None:
        elapsed_sec = 0.0
    else:
        elapsed_sec = max(0.0, (cur_dt - start_dt).total_seconds())

    elapsed_minutes = elapsed_sec / 60.0
    present_remaining_sec = max(0, int(present_cutoff * 60 - elapsed_sec)) if status == "active" else 0
    tardy_remaining_sec = max(0, int(tardy_cutoff * 60 - elapsed_sec)) if status == "active" else 0

    if status != "active" or elapsed_minutes > tardy_cutoff:
        window_status = "Absent"
        is_open = False
        present_remaining_sec = 0
        tardy_remaining_sec = 0
    elif elapsed_minutes <= present_cutoff:
        window_status = "Present"
        is_open = True
    else:
        window_status = "Tardy"
        is_open = True

    return {
        "elapsed_seconds": int(elapsed_sec),
        "elapsed_minutes": round(elapsed_minutes, 4),
        "present_remaining_sec": present_remaining_sec,
        "tardy_remaining_sec": tardy_remaining_sec,
        "present_cutoff_min": present_cutoff,
        "tardy_cutoff_min": tardy_cutoff,
        "window_status": window_status,
        "is_open": is_open,
    }


# ---------------------------------------------------------------------------
# Session Creation & Lifecycle Operations
# ---------------------------------------------------------------------------

def create_qr_session(
    course_doc: Dict[str, Any],
    owner_user: Any = "",
    session_date: Optional[str] = None,
    session_type: str = "regular",
    present_cutoff_min: int = 15,
    tardy_cutoff_min: int = 30,
    start_time_str: Optional[str] = None,
    session_label: str = "",
    close_previous: bool = False,
    save: bool = True,
) -> Dict[str, Any]:
    """Creates and persists a new Regular or Make-Up QR attendance session in PST."""
    info = _extract_course_info(course_doc)
    if not info["course_id"]:
        raise ValueError("Course document must have a valid course_id.")

    try:
        p_cut = int(present_cutoff_min)
        t_cut = int(tardy_cutoff_min)
    except (TypeError, ValueError):
        raise ValueError("Cutoff minutes must be integers.")
    if p_cut < 0 or t_cut < p_cut:
        raise ValueError("tardy_cutoff_min must be >= present_cutoff_min >= 0.")

    if isinstance(owner_user, dict):
        owner_uname = str(owner_user.get("username") or info["owner_username"] or "").strip()
        instr_name = str(
            info["instructor_name"] or owner_user.get("full_name") or owner_uname
        ).strip()
    else:
        owner_uname = str(owner_user or info["owner_username"] or "").strip()
        instr_name = str(info["instructor_name"] or owner_uname).strip()

    now_dt = _now_pst()
    sdate = str(session_date or now_dt.strftime("%Y-%m-%d")).strip()
    stype_raw = str(session_type or "regular").strip().lower()
    stype = "make_up" if "make" in stype_raw else "regular"
    label = str(session_label or ("Make-Up Class" if stype == "make_up" else "Regular Class")).strip()
    started_at = _parse_start_time_pst(sdate, start_time_str)

    if close_previous and save:
        existing_sessions = db_persistence.list_attendance_sessions_db(info["course_id"])
        for existing in existing_sessions:
            if str(existing.get("status") or "").lower() == "active":
                finalize_session_absences(existing, course_doc, save=True)

    now_iso = now_dt.isoformat(timespec="seconds")
    payload: Dict[str, Any] = {
        "session_id": f"att_{secrets.token_hex(6)}",
        "course_id": info["course_id"],
        "course_code": info["course_code"],
        "course_title": info["course_title"],
        "section": info["section"],
        "instructor_name": instr_name,
        "owner_username": owner_uname,
        "session_date": sdate,
        "session_type": stype,
        "session_label": label,
        "no_class_reason": "",
        "session_token": secrets.token_urlsafe(24),
        "started_at": started_at,
        "ended_at": "",
        "status": "active",
        "present_cutoff_min": p_cut,
        "tardy_cutoff_min": t_cut,
        "records": {},
        "device_locks": {},
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    if save:
        return db_persistence.save_attendance_session_db(payload)
    return payload


def create_make_up_session(
    course_doc: Dict[str, Any],
    owner_user: Any = "",
    session_date: Optional[str] = None,
    start_time_str: Optional[str] = None,
    present_cutoff_min: int = 15,
    tardy_cutoff_min: int = 30,
    session_label: str = "Make-Up Class",
    close_previous: bool = False,
    save: bool = True,
) -> Dict[str, Any]:
    """Creates a Make-Up Class attendance session with custom PST date/time and cutoffs."""
    return create_qr_session(
        course_doc=course_doc,
        owner_user=owner_user,
        session_date=session_date,
        session_type="make_up",
        present_cutoff_min=present_cutoff_min,
        tardy_cutoff_min=tardy_cutoff_min,
        start_time_str=start_time_str,
        session_label=session_label or "Make-Up Class",
        close_previous=close_previous,
        save=save,
    )


def create_no_class_session(
    course_doc: Dict[str, Any],
    owner_user: Any = "",
    session_date: Optional[str] = None,
    reason: str = "Holiday",
    custom_note: str = "",
    save: bool = True,
) -> Dict[str, Any]:
    """Records a 'No Class Conducted' day (status='no_class', zero absences recorded)."""
    info = _extract_course_info(course_doc)
    if not info["course_id"]:
        raise ValueError("Course document must have a valid course_id.")

    if isinstance(owner_user, dict):
        owner_uname = str(owner_user.get("username") or info["owner_username"] or "").strip()
        instr_name = str(
            info["instructor_name"] or owner_user.get("full_name") or owner_uname
        ).strip()
    else:
        owner_uname = str(owner_user or info["owner_username"] or "").strip()
        instr_name = str(info["instructor_name"] or owner_uname).strip()

    now_dt = _now_pst()
    sdate = str(session_date or now_dt.strftime("%Y-%m-%d")).strip()
    reason_clean = str(reason or "Holiday").strip()
    note_clean = str(custom_note or "").strip()
    if note_clean and reason_clean.lower() in ("custom", "custom note", "other"):
        full_reason = note_clean
    elif note_clean:
        full_reason = f"{reason_clean} — {note_clean}"
    else:
        full_reason = reason_clean or "Holiday"

    now_iso = now_dt.isoformat(timespec="seconds")
    payload: Dict[str, Any] = {
        "session_id": f"att_{secrets.token_hex(6)}",
        "course_id": info["course_id"],
        "course_code": info["course_code"],
        "course_title": info["course_title"],
        "section": info["section"],
        "instructor_name": instr_name,
        "owner_username": owner_uname,
        "session_date": sdate,
        "session_type": "no_class",
        "session_label": f"No Class ({full_reason})",
        "no_class_reason": full_reason,
        "session_token": secrets.token_urlsafe(24),
        "started_at": "",
        "ended_at": "",
        "status": "no_class",
        "present_cutoff_min": 0,
        "tardy_cutoff_min": 0,
        "records": {},
        "device_locks": {},
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    if save:
        return db_persistence.save_attendance_session_db(payload)
    return payload


def _extract_locked_student_key(lock_entry: Any) -> str:
    if isinstance(lock_entry, dict):
        return str(lock_entry.get("student_key") or lock_entry.get("student_id") or "").strip().lower()
    return str(lock_entry or "").strip().lower()


def record_qr_checkin(
    session_rec: Dict[str, Any],
    course_doc: Dict[str, Any],
    student_id: str,
    att_device_id: str = "",
    device_fingerprint: str = "",
    now_dt: Any = None,
    save: bool = True,
) -> Tuple[int, Dict[str, Any]]:
    """
    Processes a student QR check-in with PST window grading, anti-proxy single-device
    enforcement (att_device_id + device_fingerprint), duplicate student guard, and
    electronic signature resolution.
    """
    sess = copy.deepcopy(session_rec or {})
    records: Dict[str, Any] = sess.setdefault("records", {})
    device_locks: Dict[str, Any] = sess.setdefault("device_locks", {})

    win = evaluate_time_window(sess, now_dt=now_dt)
    if (
        str(sess.get("status") or "").lower() != "active"
        or str(sess.get("session_type") or "").lower() == "no_class"
        or not win["is_open"]
    ):
        return (
            410,
            {
                "error": "This attendance session is closed or past the tardy cutoff.",
                "code": "session_closed",
                "window": win,
            },
        )

    dev_id = str(att_device_id or "").strip()
    fp = str(device_fingerprint or "").strip()
    sess_key = f"sess:{hashlib.sha256(dev_id.encode('utf-8')).hexdigest()}" if dev_id else ""
    fp_key = f"fp:{hashlib.sha256(fp.encode('utf-8')).hexdigest()}" if fp else ""

    matched = lookup_enrolled_student(course_doc, student_id)
    target_key = _norm_sid(matched["student_id"]) if matched else _norm_sid(student_id)

    # Check anti-proxy device locks first
    for lk in (sess_key, fp_key):
        if not lk or lk not in device_locks:
            continue
        locked_key = _extract_locked_student_key(device_locks[lk])
        existing_receipt = records.get(locked_key) or {}
        if locked_key and locked_key != target_key:
            return (
                409,
                {
                    "error": (
                        "Attendance has already been recorded on this device for this class session. "
                        "Only one student attendance per device is permitted."
                    ),
                    "code": "device_already_used",
                    "already_confirmed": existing_receipt,
                },
            )
        if locked_key and locked_key == target_key and existing_receipt:
            return (
                200,
                {
                    "success": True,
                    "already_recorded": True,
                    "receipt": existing_receipt,
                },
            )

    if matched is None:
        return (
            404,
            {
                "error": "Student ID was not found in the enrolled class roster.",
                "code": "student_not_found",
            },
        )

    canonical_sid = matched["student_id"]
    sid_key = _norm_sid(canonical_sid)
    full_name = matched["full_name"]

    # Reject duplicate student check-in from a different device
    if sid_key in records:
        return (
            409,
            {
                "error": f"Attendance for {canonical_sid} has already been recorded for this session.",
                "code": "duplicate_student",
                "already_confirmed": records[sid_key],
            },
        )

    chk_dt = time_utils.parse_manila_dt(now_dt) if now_dt is not None else _now_pst()
    if chk_dt is None:
        chk_dt = _now_pst()
    checked_in_at = chk_dt.isoformat(timespec="seconds")
    checked_in_display_pst = format_pst_timestamp(chk_dt)

    hash_src = (
        f"{sess.get('session_id', '')}|{sess.get('course_id', '')}|"
        f"{canonical_sid}|{checked_in_at}|{win['window_status']}"
    )
    verification_hash = hashlib.sha256(hash_src.encode("utf-8")).hexdigest()[:16].upper()
    sig_data, sig_source = resolve_student_signature(
        canonical_sid, full_name, verification_hash, course_doc=course_doc
    )

    lock_keys = [k for k in (sess_key, fp_key) if k]
    record = {
        "student_id": canonical_sid,
        "full_name": full_name,
        "status": win["window_status"],
        "checked_in_at": checked_in_at,
        "checked_in_display_pst": checked_in_display_pst,
        "verification_hash": verification_hash,
        "signature_data": sig_data,
        "signature_source": sig_source,
        "source": "qr_checkin",
        "device_lock_keys": lock_keys,
    }
    records[sid_key] = record

    lock_entry = {
        "student_id": canonical_sid,
        "student_key": sid_key,
        "locked_at": checked_in_at,
    }
    for lk in lock_keys:
        device_locks[lk] = lock_entry

    if save:
        db_persistence.save_attendance_session_db(sess)

    return 200, {"success": True, "receipt": record}


def finalize_session_absences(
    session_rec: Dict[str, Any],
    course_doc: Dict[str, Any],
    save: bool = True,
) -> Dict[str, Any]:
    """Closes an attendance session and marks all unrecorded enrolled students as Absent."""
    sess = copy.deepcopy(session_rec or {})
    if (
        str(sess.get("session_type") or "").lower() == "no_class"
        or str(sess.get("status") or "").lower() == "no_class"
    ):
        return sess

    now_iso = _now_pst().isoformat(timespec="seconds")
    sess["status"] = "closed"
    if not sess.get("ended_at"):
        sess["ended_at"] = now_iso

    records: Dict[str, Any] = sess.setdefault("records", {})
    students = ((course_doc or {}).get("blueprint") or {}).get("students") or []
    for s in students:
        if not isinstance(s, dict):
            continue
        raw_sid = str(s.get("student_id") or "").strip()
        if not raw_sid:
            continue
        sid_key = _norm_sid(raw_sid)
        if sid_key not in records:
            records[sid_key] = {
                "student_id": raw_sid,
                "full_name": _student_full_name(s),
                "status": "Absent",
                "checked_in_at": "",
                "checked_in_display_pst": "—",
                "verification_hash": "",
                "signature_data": "",
                "signature_source": "",
                "source": "auto_absent",
            }

    if save:
        return db_persistence.save_attendance_session_db(sess)
    return sess


def set_manual_attendance_record(
    session_rec: Dict[str, Any],
    course_doc: Dict[str, Any],
    student_id: str,
    status_val: str,
    actor_user: Any = "",
    save: bool = True,
) -> Dict[str, Any]:
    """Allows faculty to manually adjust a student's status ('Present', 'Tardy', or 'Absent')."""
    sess = copy.deepcopy(session_rec or {})
    if (
        str(sess.get("session_type") or "").lower() == "no_class"
        or str(sess.get("status") or "").lower() == "no_class"
    ):
        raise ValueError("Cannot set manual student attendance on a No Class day.")

    norm_status = str(status_val or "").strip().title()
    if norm_status not in ("Present", "Tardy", "Absent"):
        raise ValueError("status must be 'Present', 'Tardy', or 'Absent'.")

    matched = lookup_enrolled_student(course_doc, student_id)
    if matched is None:
        raise ValueError(f"Student '{student_id}' is not enrolled in this course.")

    canonical_sid = matched["student_id"]
    sid_key = _norm_sid(canonical_sid)
    full_name = matched["full_name"]

    if isinstance(actor_user, dict):
        actor = str(actor_user.get("username") or actor_user.get("full_name") or "").strip()
    else:
        actor = str(actor_user or "").strip()

    now_dt = _now_pst()
    now_iso = now_dt.isoformat(timespec="seconds")
    records: Dict[str, Any] = sess.setdefault("records", {})
    existing = records.get(sid_key) or {}

    if norm_status == "Absent":
        records[sid_key] = {
            "student_id": canonical_sid,
            "full_name": full_name,
            "status": "Absent",
            "checked_in_at": "",
            "checked_in_display_pst": "—",
            "verification_hash": "",
            "signature_data": "",
            "signature_source": "",
            "source": "manual_override",
            "updated_by": actor,
            "updated_at": now_iso,
        }
    else:
        chk_iso = str(existing.get("checked_in_at") or now_iso)
        chk_disp = str(existing.get("checked_in_display_pst") or format_pst_timestamp(now_dt))
        if chk_disp == "—":
            chk_disp = format_pst_timestamp(now_dt)
        vhash = str(existing.get("verification_hash") or "").strip()
        if not vhash:
            hash_src = f"{sess.get('session_id', '')}|{sess.get('course_id', '')}|{canonical_sid}|{chk_iso}|{norm_status}"
            vhash = hashlib.sha256(hash_src.encode("utf-8")).hexdigest()[:16].upper()
        sig_data = str(existing.get("signature_data") or "").strip()
        sig_src = str(existing.get("signature_source") or "").strip()
        if not sig_data:
            sig_data, sig_src = resolve_student_signature(
                canonical_sid, full_name, vhash, course_doc=course_doc
            )
        records[sid_key] = {
            "student_id": canonical_sid,
            "full_name": full_name,
            "status": norm_status,
            "checked_in_at": chk_iso,
            "checked_in_display_pst": chk_disp,
            "verification_hash": vhash,
            "signature_data": sig_data,
            "signature_source": sig_src,
            "source": "manual_override",
            "updated_by": actor,
            "updated_at": now_iso,
        }

    if save:
        return db_persistence.save_attendance_session_db(sess)
    return sess


# ---------------------------------------------------------------------------
# Course Attendance Summary Builder
# ---------------------------------------------------------------------------

def build_course_attendance_summary(
    course_doc: Dict[str, Any],
    sessions: List[Dict[str, Any]],
    base_url: str = "",
) -> Dict[str, Any]:
    """
    Aggregates roster attendance matrix, individual Present/Tardy/Absent/Attendance %,
    session countdowns, active QR SVG + check-in URL, and KPIs (excluding no_class from denominator).
    """
    info = _extract_course_info(course_doc)
    raw_students = ((course_doc or {}).get("blueprint") or {}).get("students") or []
    clean_base = str(base_url or "").rstrip("/")

    # Chronological order for columns & matrix consistency
    ordered_sessions = sorted(
        list(sessions or []),
        key=lambda s: (
            str(s.get("session_date") or ""),
            str(s.get("started_at") or ""),
            str(s.get("created_at") or ""),
        ),
    )

    conducted_sessions: List[Dict[str, Any]] = []
    no_class_count = 0
    make_up_count = 0
    enriched_sessions: List[Dict[str, Any]] = []
    active_session: Optional[Dict[str, Any]] = None

    for s in ordered_sessions:
        s_copy = copy.deepcopy(s)
        stype = str(s_copy.get("session_type") or "regular").lower()
        sstatus = str(s_copy.get("status") or "active").lower()
        win = evaluate_time_window(s_copy)
        tok = str(s_copy.get("session_token") or "").strip()
        checkin_url = f"{clean_base}/attendance/check-in/{tok}" if clean_base else f"/attendance/check-in/{tok}"

        recs = s_copy.get("records") or {}
        p_cnt = sum(1 for r in recs.values() if isinstance(r, dict) and r.get("status") == "Present")
        t_cnt = sum(1 for r in recs.values() if isinstance(r, dict) and r.get("status") == "Tardy")
        a_cnt = sum(1 for r in recs.values() if isinstance(r, dict) and r.get("status") == "Absent")

        s_copy["window"] = win
        s_copy["checkin_url"] = checkin_url
        s_copy["present_count"] = p_cnt
        s_copy["tardy_count"] = t_cnt
        s_copy["absent_count"] = a_cnt
        s_copy["recorded_count"] = len(recs)

        if stype == "no_class" or sstatus == "no_class":
            no_class_count += 1
        else:
            conducted_sessions.append(s_copy)
            if stype == "make_up":
                make_up_count += 1

        if sstatus == "active" and stype != "no_class":
            active_session = s_copy

        enriched_sessions.append(s_copy)

    denom = len(conducted_sessions)
    roster_rows: List[Dict[str, Any]] = []
    total_pct_sum = 0.0

    for st in raw_students:
        if not isinstance(st, dict):
            continue
        sid = str(st.get("student_id") or "").strip()
        if not sid:
            continue
        sid_key = _norm_sid(sid)
        fname = _student_full_name(st)
        pyear = str(st.get("program_year") or "").strip()

        p_total = 0
        t_total = 0
        a_total = 0
        per_session: Dict[str, Dict[str, Any]] = {}

        for s in enriched_sessions:
            sess_id = s["session_id"]
            stype = str(s.get("session_type") or "regular").lower()
            sstatus = str(s.get("status") or "active").lower()
            recs = s.get("records") or {}

            if stype == "no_class" or sstatus == "no_class":
                per_session[sess_id] = {
                    "status": "No Class",
                    "no_class_reason": s.get("no_class_reason") or "",
                    "checked_in_display_pst": "—",
                    "signature_data": "",
                    "verification_hash": "",
                }
                continue

            rec = recs.get(sid_key)
            if rec is None:
                # Fallback case-insensitive search inside records
                for rk, rv in recs.items():
                    if _norm_sid(rk) == sid_key:
                        rec = rv
                        break

            if isinstance(rec, dict):
                st_val = str(rec.get("status") or "Present")
                per_session[sess_id] = copy.deepcopy(rec)
            elif sstatus == "closed":
                st_val = "Absent"
                per_session[sess_id] = {
                    "student_id": sid,
                    "full_name": fname,
                    "status": "Absent",
                    "checked_in_display_pst": "—",
                    "signature_data": "",
                    "verification_hash": "",
                }
            else:
                st_val = "Pending"
                per_session[sess_id] = {
                    "student_id": sid,
                    "full_name": fname,
                    "status": "Pending",
                    "checked_in_display_pst": "—",
                    "signature_data": "",
                    "verification_hash": "",
                }

            if st_val == "Present":
                p_total += 1
            elif st_val == "Tardy":
                t_total += 1
            elif st_val == "Absent":
                a_total += 1

        att_pct = round(((p_total + t_total) / denom) * 100.0, 1) if denom > 0 else 0.0
        total_pct_sum += att_pct
        roster_rows.append(
            {
                "student_id": sid,
                "full_name": fname,
                "program_year": pyear,
                "present_count": p_total,
                "tardy_count": t_total,
                "absent_count": a_total,
                "attendance_pct": att_pct,
                "sessions": per_session,
            }
        )

    avg_att_pct = round(total_pct_sum / len(roster_rows), 1) if (roster_rows and denom > 0) else 0.0

    active_qr_svg = ""
    active_checkin_url = ""
    if active_session is not None:
        active_checkin_url = active_session["checkin_url"]
        try:
            active_qr_svg = qr_codegen.generate_qr_svg(active_checkin_url)
        except Exception:
            active_qr_svg = ""

    return {
        "course_id": info["course_id"],
        "course_code": info["course_code"],
        "course_title": info["course_title"],
        "section": info["section"],
        "instructor_name": info["instructor_name"],
        "semester_ay": info["semester_ay"],
        "kpis": {
            "enrolled_students": len(roster_rows),
            "conducted_sessions": denom,
            "active_sessions": 1 if active_session else 0,
            "make_up_classes": make_up_count,
            "no_class_days": no_class_count,
            "average_attendance_pct": avg_att_pct,
        },
        "sessions": enriched_sessions,
        "roster": roster_rows,
        "active_session": active_session,
        "active_qr_svg": active_qr_svg,
        "active_checkin_url": active_checkin_url,
    }


# ---------------------------------------------------------------------------
# Excel (.xlsx) Export
# ---------------------------------------------------------------------------

_THIN_SIDE = Side(style="thin", color="334155")
_BORDER_BOX = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_THIN_SIDE, bottom=_THIN_SIDE)
_FILL_HDR = PatternFill(start_color="7A0019", end_color="7A0019", fill_type="solid")
_FILL_SUB = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
_FILL_PRESENT = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
_FILL_TARDY = PatternFill(start_color="FEF9C3", end_color="FEF9C3", fill_type="solid")
_FILL_ABSENT = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
_FILL_NOCLASS = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")


def export_attendance_excel_bytes(
    course_doc: Dict[str, Any], sessions: List[Dict[str, Any]]
) -> bytes:
    """Exports the course attendance roster matrix and check-in signature logs to .xlsx."""
    summary = build_course_attendance_summary(course_doc, sessions)
    sess_list = summary["sessions"]
    roster = summary["roster"]
    kpis = summary["kpis"]
    generated_pst = format_pst_timestamp(_now_pst())

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Attendance Matrix"
    ws.views.sheetView[0].showGridLines = True

    total_cols = max(7, 3 + len(sess_list) + 4)
    end_col_let = get_column_letter(total_cols)

    # Title & Institutional Header
    ws.merge_cells(f"A1:{end_col_let}1")
    ws["A1"] = "University of Southeastern Philippines — Official Class Attendance Record"
    ws["A1"].font = Font(name="Arial", size=13, bold=True, color="FFFFFF")
    ws["A1"].fill = _FILL_HDR
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 26

    meta_lines = [
        f"Course: {summary['course_code']} – {summary['course_title']}  |  Section: {summary['section'] or 'N/A'}",
        f"Instructor: {summary['instructor_name'] or 'Faculty'}  |  Semester/AY: {summary['semester_ay'] or 'N/A'}  |  Generated: {generated_pst}",
        (
            f"KPIs — Enrolled: {kpis['enrolled_students']}  |  Conducted Sessions: {kpis['conducted_sessions']}  "
            f"|  Make-Up Classes: {kpis['make_up_classes']}  |  No Class Days: {kpis['no_class_days']}  "
            f"|  Avg Attendance: {kpis['average_attendance_pct']}%"
        ),
    ]
    for idx, line in enumerate(meta_lines, start=2):
        ws.merge_cells(f"A{idx}:{end_col_let}{idx}")
        c = ws.cell(row=idx, column=1, value=line)
        c.font = Font(name="Arial", size=9.5, bold=(idx == 4))
        c.alignment = Alignment(horizontal="left", vertical="center")
        ws.row_dimensions[idx].height = 18

    # Header Row (Row 6)
    hdr_row = 6
    headers = ["No.", "Student ID", "Full Name"]
    for s in sess_list:
        sdate = s.get("session_date") or ""
        stype = str(s.get("session_type") or "regular").lower()
        if stype == "no_class":
            headers.append(f"{sdate}\n[No Class: {s.get('no_class_reason') or 'Holiday'}]")
        elif stype == "make_up":
            headers.append(f"{sdate}\n[Make-Up]")
        else:
            headers.append(f"{sdate}\n[Regular]")
    headers.extend(["Present", "Tardy", "Absent", "Attendance %"])

    ws.row_dimensions[hdr_row].height = 30
    for col_idx, h_text in enumerate(headers, start=1):
        cell = ws.cell(row=hdr_row, column=col_idx, value=h_text)
        cell.font = Font(name="Arial", size=9.5, bold=True, color="0F172A")
        cell.fill = _FILL_SUB
        cell.border = _BORDER_BOX
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    # Roster Data Rows
    for r_idx, st in enumerate(roster, start=1):
        row_num = hdr_row + r_idx
        ws.row_dimensions[row_num].height = 24
        base_vals = [r_idx, st["student_id"], st["full_name"]]
        for col_idx, val in enumerate(base_vals, start=1):
            c = ws.cell(row=row_num, column=col_idx, value=val)
            c.font = Font(name="Arial", size=9.5)
            c.border = _BORDER_BOX
            c.alignment = Alignment(
                horizontal="center" if col_idx <= 2 else "left", vertical="center"
            )

        col_cursor = 4
        for s in sess_list:
            rec = st["sessions"].get(s["session_id"], {})
            st_val = str(rec.get("status") or "—")
            disp = st_val
            if st_val in ("Present", "Tardy") and rec.get("checked_in_display_pst") not in (None, "", "—"):
                disp = f"{st_val}\n{rec['checked_in_display_pst']}"
            elif st_val == "No Class":
                disp = "No Class"
            c = ws.cell(row=row_num, column=col_cursor, value=disp)
            c.font = Font(name="Arial", size=8.5, bold=(st_val in ("Present", "Tardy", "Absent")))
            c.border = _BORDER_BOX
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            if st_val == "Present":
                c.fill = _FILL_PRESENT
            elif st_val == "Tardy":
                c.fill = _FILL_TARDY
            elif st_val == "Absent":
                c.fill = _FILL_ABSENT
            elif st_val == "No Class":
                c.fill = _FILL_NOCLASS
            col_cursor += 1

        trailing = [
            st["present_count"],
            st["tardy_count"],
            st["absent_count"],
            f"{st['attendance_pct']:.1f}%",
        ]
        for t_val in trailing:
            c = ws.cell(row=row_num, column=col_cursor, value=t_val)
            c.font = Font(name="Arial", size=9.5, bold=True)
            c.border = _BORDER_BOX
            c.alignment = Alignment(horizontal="center", vertical="center")
            col_cursor += 1

    # Column widths
    ws.column_dimensions["A"].width = 6
    ws.column_dimensions["B"].width = 16
    ws.column_dimensions["C"].width = 28
    for c_i in range(4, 4 + len(sess_list)):
        ws.column_dimensions[get_column_letter(c_i)].width = 22
    for c_i in range(4 + len(sess_list), 4 + len(sess_list) + 4):
        ws.column_dimensions[get_column_letter(c_i)].width = 13

    # Sheet 2: Detailed Session Check-In & Signature Logs
    ws_log = wb.create_sheet(title="Check-In Logs")
    log_headers = [
        "Session Date",
        "Session Type",
        "Student ID",
        "Full Name",
        "Status",
        "PST Timestamp",
        "Signature Source",
        "Verification Hash",
        "E-Signature",
    ]
    ws_log.row_dimensions[1].height = 24
    for col_idx, lh in enumerate(log_headers, start=1):
        c = ws_log.cell(row=1, column=col_idx, value=lh)
        c.font = Font(name="Arial", size=9.5, bold=True, color="FFFFFF")
        c.fill = _FILL_HDR
        c.border = _BORDER_BOX
        c.alignment = Alignment(horizontal="center", vertical="center")

    log_row = 2
    for s in sess_list:
        sdate = s.get("session_date") or ""
        stype_lbl = "No Class" if s.get("session_type") == "no_class" else (
            "Make-Up Class" if s.get("session_type") == "make_up" else "Regular Class"
        )
        if s.get("session_type") == "no_class":
            vals = [sdate, stype_lbl, "—", "No Class Conducted", "No Class", "—", "—", s.get("no_class_reason") or "", "—"]
            for ci, v in enumerate(vals, start=1):
                c = ws_log.cell(row=log_row, column=ci, value=v)
                c.border = _BORDER_BOX
                c.fill = _FILL_NOCLASS
            log_row += 1
            continue

        for rec in (s.get("records") or {}).values():
            if not isinstance(rec, dict):
                continue
            sig_data = str(rec.get("signature_data") or "")
            sig_label = "Embedded Image" if sig_data.startswith("data:image/png") or sig_data.startswith("data:image/jpeg") else (
                "Cursive SVG E-Signature" if sig_data.startswith("data:image/svg+xml") else "None"
            )
            vals = [
                sdate,
                stype_lbl,
                rec.get("student_id") or "",
                rec.get("full_name") or "",
                rec.get("status") or "",
                rec.get("checked_in_display_pst") or "—",
                rec.get("signature_source") or "",
                rec.get("verification_hash") or "",
                sig_label,
            ]
            ws_log.row_dimensions[log_row].height = 26
            for ci, v in enumerate(vals, start=1):
                c = ws_log.cell(row=log_row, column=ci, value=v)
                c.font = Font(name="Arial", size=9)
                c.border = _BORDER_BOX
                c.alignment = Alignment(horizontal="center" if ci in (1, 3, 5, 8) else "left", vertical="center")

            # Embed raster PNG/JPEG signature into column I when available
            if sig_data.startswith("data:image/png") or sig_data.startswith("data:image/jpeg"):
                try:
                    _, b64_part = sig_data.split(",", 1)
                    raw_img = base64.b64decode(b64_part)
                    xl_img = XLImage(io.BytesIO(raw_img))
                    xl_img.width = 88
                    xl_img.height = 24
                    ws_log.add_image(xl_img, f"I{log_row}")
                except Exception:
                    pass
            log_row += 1

    log_widths = [14, 15, 16, 26, 12, 26, 18, 18, 22]
    for ci, w in enumerate(log_widths, start=1):
        ws_log.column_dimensions[get_column_letter(ci)].width = w

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# ---------------------------------------------------------------------------
# PDF (.pdf) Export (fpdf2)
# ---------------------------------------------------------------------------

def _clean_pdf_text(val: Any, has_ttf: bool = True) -> str:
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
    }
    for k, v in replacements.items():
        s = s.replace(k, v)
    s = re.sub(r"[\U00010000-\U0010ffff]", "", s)
    if not has_ttf:
        return s.encode("latin-1", "replace").decode("latin-1")
    return s


def _save_sig_temp_file(sig_data: str) -> Optional[str]:
    """Saves raster PNG/JPEG signature data URL to a temporary file for FPDF."""
    if not sig_data or not isinstance(sig_data, str) or not sig_data.startswith("data:image"):
        return None
    try:
        header, b64_part = sig_data.split(",", 1)
        if "svg+xml" in header:
            # FPDF SVG parser cannot resolve browser cursive CSS font stacks; render text cell instead.
            return None
        ext = ".png" if "png" in header else ".jpg"
        raw_bytes = base64.b64decode(b64_part)
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=ext)
        tmp.write(raw_bytes)
        tmp.close()
        return tmp.name
    except Exception:
        return None


class _AttendanceReportPDF(FPDF):
    def __init__(self, course_code: str, course_title: str):
        super().__init__(orientation="L", unit="mm", format="A4")
        self.course_code = course_code
        self.course_title = course_title
        self.set_margins(left=12.0, top=12.0, right=12.0)
        self.set_auto_page_break(auto=True, margin=14.0)

        win_fonts = "C:/Windows/Fonts"
        self.has_ttf = False
        if os.path.exists(os.path.join(win_fonts, "arial.ttf")) and os.path.exists(os.path.join(win_fonts, "arialbd.ttf")):
            try:
                self.add_font("Arial", "", os.path.join(win_fonts, "arial.ttf"))
                self.add_font("Arial", "B", os.path.join(win_fonts, "arialbd.ttf"))
                self.font_main = "Arial"
                self.has_ttf = True
            except Exception:
                self.font_main = "Helvetica"
        else:
            self.font_main = "Helvetica"

        base_dir = os.path.dirname(os.path.abspath(__file__))
        cinzel_local = os.path.join(base_dir, "fonts", "Cinzel-Bold.otf")
        if os.path.exists(cinzel_local):
            try:
                self.add_font("Cinzel", "B", cinzel_local)
                self.font_cinzel = "Cinzel"
            except Exception:
                self.font_cinzel = self.font_main
        else:
            self.font_cinzel = self.font_main

    def footer(self):
        self.set_y(-11.0)
        self.set_font(self.font_main, "", 7.5)
        self.set_text_color(100, 116, 139)
        self.cell(
            180.0,
            4.0,
            _clean_pdf_text(f"USeP OBE Attendance Report • {self.course_code} – {self.course_title}", self.has_ttf),
            align="L",
        )
        self.cell(self.epw - 180.0, 4.0, f"Page {self.page_no()} of {{nb}}", align="R")


def export_attendance_pdf_bytes(
    course_doc: Dict[str, Any], sessions: List[Dict[str, Any]]
) -> bytes:
    """Exports the course attendance roster matrix and check-in signature log to PDF."""
    summary = build_course_attendance_summary(course_doc, sessions)
    sess_list = summary["sessions"]
    roster = summary["roster"]
    kpis = summary["kpis"]
    generated_pst = format_pst_timestamp(_now_pst())

    pdf = _AttendanceReportPDF(summary["course_code"], summary["course_title"])
    pdf.alias_nb_pages()
    pdf.add_page()

    base_dir = os.path.dirname(os.path.abspath(__file__))
    logo_path = os.path.join(base_dir, "static", "logo_1_Image39.jpg")
    if os.path.exists(logo_path):
        try:
            pdf.image(logo_path, x=14.0, y=11.0, w=18.0, h=18.0)
        except Exception:
            pass

    pdf.set_xy(34.0, 11.5)
    pdf.set_font(pdf.font_main, "", 8.0)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(pdf.epw - 24.0, 4.0, "Republic of the Philippines", align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.set_x(34.0)
    pdf.set_font(pdf.font_cinzel, "B", 11.5)
    pdf.cell(pdf.epw - 24.0, 5.2, "University of Southeastern Philippines", align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.set_x(34.0)
    pdf.set_font(pdf.font_main, "B", 9.5)
    pdf.cell(pdf.epw - 24.0, 4.5, "OFFICIAL CLASS ATTENDANCE REPORT", align="C", new_x="LMARGIN", new_y="NEXT")

    pdf.ln(3.5)
    pdf.set_font(pdf.font_main, "", 8.5)
    meta_text = (
        f"Course: {summary['course_code']} – {summary['course_title']}   |   "
        f"Section: {summary['section'] or 'N/A'}   |   "
        f"Instructor: {summary['instructor_name'] or 'Faculty'}   |   "
        f"Generated: {generated_pst}"
    )
    pdf.cell(pdf.epw, 5.0, _clean_pdf_text(meta_text, pdf.has_ttf), new_x="LMARGIN", new_y="NEXT")

    kpi_text = (
        f"Enrolled: {kpis['enrolled_students']}   |   "
        f"Conducted Sessions: {kpis['conducted_sessions']}   |   "
        f"Make-Up Classes: {kpis['make_up_classes']}   |   "
        f"No Class Days: {kpis['no_class_days']}   |   "
        f"Average Attendance: {kpis['average_attendance_pct']}%"
    )
    pdf.set_font(pdf.font_main, "B", 8.5)
    pdf.set_fill_color(241, 245, 249)
    pdf.cell(pdf.epw, 6.0, _clean_pdf_text(kpi_text, pdf.has_ttf), border=1, fill=True, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3.0)

    # Roster Attendance Matrix Table (show up to 8 session columns cleanly per matrix)
    shown_sessions = sess_list[-8:] if len(sess_list) > 8 else sess_list
    fixed_w = 10.0 + 26.0 + 46.0 + 13.0 * 4  # No, ID, Name, P, T, A, %
    rem_w = max(40.0, pdf.epw - fixed_w)
    sess_col_w = rem_w / len(shown_sessions) if shown_sessions else 0.0
    col_widths: List[float] = [10.0, 26.0, 46.0]
    col_widths.extend([sess_col_w] * len(shown_sessions))
    col_widths.extend([13.0, 13.0, 13.0, 13.0])

    hdr_style = FontFace(fill_color=(122, 0, 25), color=(255, 255, 255), emphasis="BOLD")
    pdf.set_font(pdf.font_main, "", 7.5)

    with pdf.table(col_widths=tuple(col_widths), width=pdf.epw, line_height=5.0, align="L") as tbl:
        hrow = tbl.row(style=hdr_style)
        hrow.cell("No.")
        hrow.cell("Student ID")
        hrow.cell("Student Name")
        for s in shown_sessions:
            tag = "NC" if s.get("session_type") == "no_class" else ("MU" if s.get("session_type") == "make_up" else "Reg")
            hrow.cell(_clean_pdf_text(f"{s.get('session_date', '')}\n({tag})", pdf.has_ttf), align="C")
        hrow.cell("Pres", align="C")
        hrow.cell("Tardy", align="C")
        hrow.cell("Abs", align="C")
        hrow.cell("Att %", align="C")

        for idx, st in enumerate(roster, start=1):
            r = tbl.row()
            r.cell(str(idx), align="C")
            r.cell(_clean_pdf_text(st["student_id"], pdf.has_ttf))
            r.cell(_clean_pdf_text(st["full_name"], pdf.has_ttf))
            for s in shown_sessions:
                rec = st["sessions"].get(s["session_id"], {})
                st_val = str(rec.get("status") or "—")
                short_map = {"Present": "P", "Tardy": "T", "Absent": "A", "No Class": "NC", "Pending": "-"}
                r.cell(short_map.get(st_val, st_val), align="C")
            r.cell(str(st["present_count"]), align="C")
            r.cell(str(st["tardy_count"]), align="C")
            r.cell(str(st["absent_count"]), align="C")
            r.cell(f"{st['attendance_pct']:.1f}%", align="C")

    # Section 2: Detailed Check-In Signatures & PST Timestamps
    temp_files: List[str] = []
    try:
        log_entries: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
        for s in sess_list:
            if s.get("session_type") == "no_class":
                continue
            for rec in (s.get("records") or {}).values():
                if isinstance(rec, dict) and rec.get("status") in ("Present", "Tardy"):
                    log_entries.append((s, rec))

        if log_entries:
            pdf.add_page()
            pdf.set_font(pdf.font_main, "B", 10.0)
            pdf.cell(pdf.epw, 6.0, "VERIFIED QR CHECK-IN SIGNATURES & PST TIMESTAMPS", new_x="LMARGIN", new_y="NEXT")
            pdf.ln(2.0)

            sig_col_w = (26.0, 22.0, 28.0, 50.0, 18.0, 48.0, 34.0, pdf.epw - 226.0)
            pdf.set_font(pdf.font_main, "", 7.5)
            with pdf.table(col_widths=sig_col_w, width=pdf.epw, line_height=6.5, align="L") as sig_tbl:
                sh = sig_tbl.row(style=hdr_style)
                sh.cell("Date")
                sh.cell("Type")
                sh.cell("Student ID")
                sh.cell("Student Name")
                sh.cell("Status", align="C")
                sh.cell("PST Timestamp")
                sh.cell("Hash")
                sh.cell("E-Signature", align="C")

                for s, rec in log_entries:
                    sr = sig_tbl.row()
                    stype_lbl = "Make-Up" if s.get("session_type") == "make_up" else "Regular"
                    sr.cell(_clean_pdf_text(s.get("session_date") or "", pdf.has_ttf))
                    sr.cell(stype_lbl)
                    sr.cell(_clean_pdf_text(rec.get("student_id") or "", pdf.has_ttf))
                    sr.cell(_clean_pdf_text(rec.get("full_name") or "", pdf.has_ttf))
                    sr.cell(_clean_pdf_text(rec.get("status") or "", pdf.has_ttf), align="C")
                    sr.cell(_clean_pdf_text(rec.get("checked_in_display_pst") or "", pdf.has_ttf))
                    sr.cell(_clean_pdf_text(rec.get("verification_hash") or "", pdf.has_ttf))

                    sig_raw = str(rec.get("signature_data") or "")
                    sig_path = _save_sig_temp_file(sig_raw)
                    if sig_path:
                        temp_files.append(sig_path)
                        try:
                            sr.cell(img=sig_path, align="C")
                        except Exception:
                            sr.cell("E-Signed", align="C")
                    elif sig_raw.startswith("data:image/svg+xml"):
                        cursive_style = FontFace(family="Times", emphasis="ITALICS")
                        sr.cell(
                            _clean_pdf_text(rec.get("full_name") or "E-Signed", pdf.has_ttf),
                            align="C",
                            style=cursive_style,
                        )
                    else:
                        sr.cell("—", align="C")

        return bytes(pdf.output())
    finally:
        for tf in temp_files:
            try:
                if os.path.exists(tf):
                    os.remove(tf)
            except Exception:
                pass
