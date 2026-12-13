"""
user_notifications.py - User-Scoped In-App Notification Domain Module

Handles creation, deduplication, PST timestamp formatting, lazy CQI revisit
deadline reminders, listing, and per-user read/unread state across SQLite and
Cloud Firestore (`USE_FIREBASE=true`).
"""

import logging
import uuid
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

import db_persistence
import time_utils

logger = logging.getLogger(__name__)


def format_pst_display(val: Any) -> str:
    """Formats an ISO timestamp or datetime in Philippine Standard Time (e.g. 'Dec 8, 2026 · 6:50 PM PST')."""
    dt = time_utils.parse_manila_dt(val)
    if dt is None:
        return str(val or "").strip()
    time_part = dt.strftime("%I:%M %p").lstrip("0")
    return f"{dt.strftime('%b')} {dt.day}, {dt.year} · {time_part} PST"


def _canonical_username(raw: Any) -> str:
    if isinstance(raw, dict):
        uname = str(raw.get("username") or "").strip()
    else:
        uname = str(raw or "").strip()
    if not uname:
        return ""
    try:
        import auth
        uname = auth.LEGACY_USERNAME_ALIASES.get(uname, uname)
    except Exception:
        pass
    return uname.strip().lower()


def resolve_recipient_usernames(
    recipients: Iterable[Any],
    exclude_usernames: Optional[Iterable[Any]] = None,
) -> List[str]:
    """Resolves, deduplicates, and normalizes recipient usernames."""
    excluded = {_canonical_username(x) for x in (exclude_usernames or []) if _canonical_username(x)}
    out: List[str] = []
    seen = set()
    for item in (recipients or []):
        uname = _canonical_username(item)
        if not uname or uname in excluded or uname in seen:
            continue
        seen.add(uname)
        out.append(uname)
    return out


def _normalize_program_code(prog: str) -> str:
    p = str(prog or "").strip().upper()
    if p.startswith("BS") and len(p) > 2 and p not in ("BSGEO",):
        return p[2:]
    return p


def resolve_course_author_usernames(doc: Dict[str, Any]) -> List[str]:
    """Returns canonicalized usernames of the course owner and all designated co-authors."""
    if not isinstance(doc, dict):
        return []
    raw: List[Any] = []
    if doc.get("owner"):
        raw.append(doc.get("owner"))
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    for a in (doc.get("authors") or meta.get("authors") or []):
        if isinstance(a, dict) and a.get("username"):
            raw.append(a.get("username"))
        elif isinstance(a, str) and a.strip():
            raw.append(a.strip())
    return resolve_recipient_usernames(raw)


def resolve_oversight_usernames(
    doc: Optional[Dict[str, Any]] = None,
    roles: Tuple[str, ...] = ("program_head", "qa_head", "dean"),
    program_code: Optional[str] = None,
) -> List[str]:
    """Resolves institutional oversight usernames (e.g. program_head, qa_head, dean, associate_dean)."""
    try:
        import auth
        users = auth._load_users()
    except Exception:
        return []

    target_roles = {str(r).strip().lower() for r in roles if str(r).strip()}
    raw_prog = program_code or ""
    if not raw_prog and isinstance(doc, dict):
        bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
        meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
        raw_prog = str(meta.get("program_code") or doc.get("program_code") or doc.get("program") or "EE")
    course_prog = _normalize_program_code(raw_prog or "EE")

    matched: List[str] = []
    for uname, u in (users or {}).items():
        if not isinstance(u, dict):
            continue
        u_role = str(u.get("role") or "").strip().lower()
        u_wroles = {str(r).strip().lower() for r in (u.get("workflow_roles") or [])}
        all_roles = u_wroles | ({u_role} if u_role else set())
        hit = all_roles.intersection(target_roles)
        if not hit:
            continue
        if hit == {"program_head"}:
            u_progs = {_normalize_program_code(p) for p in (u.get("program_codes") or []) if str(p).strip()}
            if u_progs and "*" not in u_progs and course_prog not in u_progs:
                continue
        matched.append(uname)
    return resolve_recipient_usernames(matched)


def resolve_dean_usernames() -> List[str]:
    """Returns usernames for College Dean / Associate Dean accounts."""
    return resolve_oversight_usernames(None, roles=("dean", "associate_dean"))


def _enrich_notification(n: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(n)
    created_at = str(out.get("created_at") or "").strip()
    out["created_at_display"] = format_pst_display(created_at)
    if out.get("read_at"):
        out["read_at_display"] = format_pst_display(out["read_at"])
    out["is_read"] = bool(out.get("is_read", False))
    return out


def create_notification(
    recipient_username: str,
    event_type: str,
    title: str,
    message: str,
    course_id: str = "",
    course_code: str = "",
    course_title: str = "",
    target_tab: str = "",
    target_ribbon: str = "",
    actor_username: str = "",
    actor_name: str = "",
    dedupe_key: str = "",
    created_at: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Creates and persists a single user-scoped notification in PST."""
    recipient = _canonical_username(recipient_username)
    if not recipient:
        return None
    now_iso = created_at or time_utils.now_iso()
    payload = {
        "id": f"notif_{uuid.uuid4().hex[:16]}",
        "recipient_username": recipient,
        "event_type": str(event_type or "general").strip(),
        "title": str(title or "").strip(),
        "message": str(message or "").strip(),
        "course_id": str(course_id or "").strip(),
        "course_code": str(course_code or "").strip(),
        "course_title": str(course_title or "").strip(),
        "target_tab": str(target_tab or "").strip(),
        "target_ribbon": str(target_ribbon or "").strip(),
        "actor_username": _canonical_username(actor_username),
        "actor_name": str(actor_name or "").strip(),
        "dedupe_key": str(dedupe_key or "").strip(),
        "is_read": False,
        "created_at": now_iso,
        "read_at": None,
    }
    saved = db_persistence.save_user_notification_to_db(payload)
    return _enrich_notification(saved)


def notify_users(
    recipients: Iterable[Any],
    event_type: str,
    title: str,
    message: str,
    course_id: str = "",
    course_code: str = "",
    course_title: str = "",
    target_tab: str = "",
    target_ribbon: str = "",
    actor_username: str = "",
    actor_name: str = "",
    dedupe_key: str = "",
    doc: Optional[Dict[str, Any]] = None,
    exclude_actor: bool = False,
) -> List[Dict[str, Any]]:
    """
    Persists a notification for each unique resolved recipient username.
    Never raises unhandled exceptions so calling API routes cannot fail on notification I/O.
    """
    try:
        if isinstance(doc, dict):
            bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
            meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
            if not course_id:
                course_id = str(doc.get("id") or doc.get("course_id") or "")
            if not course_code:
                course_code = str(doc.get("course_code") or meta.get("course_code") or "")
            if not course_title:
                course_title = str(doc.get("course_title") or meta.get("course_title") or "")

        exclude = [actor_username] if (exclude_actor and actor_username) else []
        resolved = resolve_recipient_usernames(recipients, exclude_usernames=exclude)
        if not resolved:
            return []

        created_iso = time_utils.now_iso()
        results: List[Dict[str, Any]] = []
        for uname in resolved:
            rec = create_notification(
                recipient_username=uname,
                event_type=event_type,
                title=title,
                message=message,
                course_id=course_id,
                course_code=course_code,
                course_title=course_title,
                target_tab=target_tab,
                target_ribbon=target_ribbon,
                actor_username=actor_username,
                actor_name=actor_name,
                dedupe_key=dedupe_key,
                created_at=created_iso,
            )
            if rec:
                results.append(rec)
        return results
    except Exception as exc:
        logger.warning("notify_users failed safely (%s): %s", event_type, exc)
        return []


def _parse_revisit_date(raw_date: Any):
    s = str(raw_date or "").strip()
    if not s:
        return None
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").date()
    except Exception:
        dt = time_utils.parse_manila_dt(s)
        return dt.date() if dt else None


def _check_and_create_cqi_revisit_reminders(username: str, user: Optional[Dict[str, Any]] = None) -> None:
    """
    Lazily ensures CQI revisit deadline reminders (<= 14 days away or overdue)
    exist in user_notifications (deduplicated per course_id + revisit_date).
    """
    uname_l = _canonical_username(username)
    if not uname_l:
        return

    try:
        plans = db_persistence.list_cqi_plans_db(include_drafts=False)
    except Exception:
        return
    if not plans:
        return

    u_dict = user if isinstance(user, dict) else {}
    u_role = str(u_dict.get("role") or "").strip().lower()
    if u_role == "student":
        return
    u_wroles = {str(r).strip().lower() for r in (u_dict.get("workflow_roles") or [])}
    all_roles = u_wroles | ({u_role} if u_role else set())
    is_college_oversight = bool(all_roles.intersection({"admin", "staff", "dean", "associate_dean", "qa_head"}))
    is_prog_head = "program_head" in all_roles
    user_progs = {_normalize_program_code(p) for p in (u_dict.get("program_codes") or []) if str(p).strip()}

    today = time_utils.now_manila().date()
    for pl in plans:
        if not isinstance(pl, dict):
            continue
        status = str(pl.get("status") or "").strip().lower()
        rev_status = str(pl.get("revisit_status") or "").strip()
        if status in ("verified", "returned", "draft") or rev_status == "Closed/Verified":
            continue

        rev_date_str = str(pl.get("revisit_date") or "").strip()
        rev_date = _parse_revisit_date(rev_date_str)
        if rev_date is None:
            continue

        days_until = (rev_date - today).days
        if days_until > 14:
            continue

        cid = str(pl.get("course_id") or "").strip()
        if not cid:
            continue
        fac_uname = _canonical_username(pl.get("faculty_username") or "")
        pl_prog = _normalize_program_code(pl.get("program_code") or "EE")

        is_owner = (fac_uname == uname_l)
        is_oversight_match = is_college_oversight or (
            is_prog_head and (not user_progs or "*" in user_progs or pl_prog in user_progs)
        )
        if not (is_owner or is_oversight_match):
            continue

        ccode = str(pl.get("course_code") or "Course").strip()
        ctitle = str(pl.get("course_title") or "").strip()
        if days_until < 0:
            title = f"Overdue CQI Revisit: {ccode}"
            msg = f"CQI revisit scheduled for {rev_date_str} is overdue by {abs(days_until)} day(s). Please verify outcome attainment."
        elif days_until == 0:
            title = f"CQI Revisit Due Today: {ccode}"
            msg = f"Mandatory CQI revisit for {ccode} is due today ({rev_date_str})."
        else:
            title = f"Upcoming CQI Revisit: {ccode}"
            msg = f"Mandatory CQI revisit for {ccode} is scheduled in {days_until} day(s) ({rev_date_str})."

        create_notification(
            recipient_username=uname_l,
            event_type="cqi_revisit_due",
            title=title,
            message=msg,
            course_id=cid,
            course_code=ccode,
            course_title=ctitle,
            target_tab="tab-approvals" if is_oversight_match and not is_owner else "tab-cqi",
            target_ribbon="approvals" if is_oversight_match and not is_owner else "syllabus",
            actor_username="system",
            actor_name="OBE CQI Monitor",
            dedupe_key=f"cqi_revisit_{cid}_{rev_date_str[:10]}",
        )


def list_for_user(
    username: str,
    user: Optional[Dict[str, Any]] = None,
    limit: int = 40,
) -> Dict[str, Any]:
    """Returns persisted notifications, unread count, and current PST server time for the user."""
    uname_l = _canonical_username(username)
    if not uname_l:
        now_iso = time_utils.now_iso()
        return {
            "notifications": [],
            "unread_count": 0,
            "server_time_pst": now_iso,
            "server_time_display": format_pst_display(now_iso),
        }

    try:
        _check_and_create_cqi_revisit_reminders(uname_l, user=user)
    except Exception as exc:
        logger.debug("CQI revisit reminder check skipped for %s: %s", uname_l, exc)

    fetch_limit = max(200, int(limit or 40))
    all_rows = db_persistence.list_user_notifications_from_db(uname_l, limit=fetch_limit)
    unread_count = sum(1 for r in all_rows if not r.get("is_read"))
    sliced = [_enrich_notification(r) for r in all_rows[: max(1, int(limit or 40))]]
    now_iso = time_utils.now_iso()
    return {
        "notifications": sliced,
        "unread_count": unread_count,
        "server_time_pst": now_iso,
        "server_time_display": format_pst_display(now_iso),
    }


def mark_read(username: str, notif_id: str) -> bool:
    """Marks a single notification as read if owned by username."""
    uname_l = _canonical_username(username)
    if not uname_l or not notif_id:
        return False
    return db_persistence.mark_user_notification_read_in_db(uname_l, notif_id)


def mark_all_read(username: str) -> int:
    """Marks all notifications owned by username as read."""
    uname_l = _canonical_username(username)
    if not uname_l:
        return 0
    return db_persistence.mark_all_user_notifications_read_in_db(uname_l)
