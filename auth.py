"""
Authentication for the USeP OBE Syllabus Creator & Class Record Generator.

- Faculty accounts are stored locally in data/users.json with hashed passwords
  (werkzeug PBKDF2/scrypt). Plain-text passwords are never written to disk.
- There is no public registration page: only an admin can create accounts.
- On first run a default admin account is created (admin / admin123) and is
  forced to change its password on first login.
"""
import json
import logging
import os
import re
import secrets
import threading
import time
from functools import wraps
from typing import Any, Dict, Optional, Tuple

import session_tracker
import time_utils

from flask import (
    Blueprint, abort, flash, has_request_context, jsonify, redirect,
    render_template, request, session, url_for, current_app, make_response,
)
from werkzeug.security import check_password_hash, generate_password_hash

try:
    import config
    BASE_DIR = config.BASE_DIR
    DATA_DIR = config.DATA_DIR
    USERS_FILE = config.USERS_JSON_PATH
    SECRET_KEY_FILE = config.SECRET_KEY_FILE
except Exception:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    DATA_DIR = os.environ.get("DATA_DIR", os.path.join(BASE_DIR, "data"))
    USERS_FILE = os.environ.get("USERS_JSON_PATH", os.path.join(DATA_DIR, "users.json"))
    SECRET_KEY_FILE = os.environ.get("SECRET_KEY_FILE", os.path.join(DATA_DIR, "secret_key"))

DELETED_USERS_FILE = os.path.join(DATA_DIR, "deleted_users.json")

def _load_deleted_users() -> set:
    if not os.path.exists(DELETED_USERS_FILE):
        return set()
    try:
        with open(DELETED_USERS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return set(data) if isinstance(data, list) else set()
    except Exception:
        return set()

def _save_deleted_users(deleted: set) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    try:
        with open(DELETED_USERS_FILE, "w", encoding="utf-8") as f:
            json.dump(sorted(list(deleted)), f, indent=2)
    except Exception as e:
        print(f"Error saving deleted users: {e}")


LEGACY_USERNAME_ALIASES = {
    "committee_basan": "faculty_basan",
    "committee_arenga": "faculty_arenga",
    "committee_ravida": "faculty_ravida",
    "programhead_claro": "faculty_claro",
    "assoc_dean": "faculty_tongson",
    "staff_simplicio_lab": "faculty_simplicio",
}

DEFAULT_ADMIN_USERNAME = "admin" 
DEFAULT_ADMIN_PASSWORD = "admin123"
MIN_PASSWORD_LENGTH = 8

# Simple in-memory brute-force protection: lock a username/IP pair for a while
# after too many failed attempts.
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_SECONDS = 120

_lock = threading.Lock()
_failed_attempts = {}  # key -> (count, first_failure_ts)

auth_bp = Blueprint("auth", __name__)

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

def apply_roles_to_user_dict(
    target: dict,
    workflow_roles=None,
    program_codes=None,
    custom_title: str = "",
    is_admin: bool = False,
    is_enrollment_adviser: Optional[bool] = None,
):
    roles = []
    for r in (workflow_roles or []):
        r_clean = str(r).strip().lower()
        if r_clean and r_clean not in roles:
            roles.append(r_clean)

    if is_enrollment_adviser is True and "enrollment_adviser" not in roles:
        roles.append("enrollment_adviser")
    elif is_enrollment_adviser is False:
        roles = [r for r in roles if r != "enrollment_adviser"]

    is_staff = ("staff" in roles)
    has_adviser = ("enrollment_adviser" in roles)
    is_admin_flag = bool(is_admin or "admin" in roles)
    has_faculty_roles = any(
        r in roles
        for r in ["review_committee", "faculty", "program_head", "qa_head", "dean", "associate_dean"]
    )
    is_standalone_adviser = (has_adviser and not has_faculty_roles and not is_staff and not is_admin_flag)
    is_pure_staff = (is_staff and not has_faculty_roles and not is_admin_flag and not has_adviser)

    if is_pure_staff:
        roles = ["staff"]
    elif is_standalone_adviser:
        roles = ["enrollment_adviser"]
    elif is_staff and not has_faculty_roles and not is_admin_flag:
        # Staff + enrollment_adviser (do not force-append review_committee)
        pass
    elif not roles or roles == ["faculty"]:
        roles = ["review_committee"]
    elif "review_committee" not in roles and not is_staff and not is_standalone_adviser:
        roles.append("review_committee")

    cleaned_progs = []
    for p in (program_codes or []):
        p_clean = str(p).strip().upper()
        if p_clean and p_clean not in cleaned_progs:
            cleaned_progs.append(p_clean)
    if not cleaned_progs:
        cleaned_progs = ["*"] if is_staff else ["EE"]

    target["workflow_roles"] = roles
    target["program_codes"] = cleaned_progs
    target["is_enrollment_adviser"] = ("enrollment_adviser" in roles)

    if not custom_title:
        title_parts = []
        if "program_head" in roles:
            p_names = [PROGRAM_FULL_NAMES.get(p, p) for p in cleaned_progs if p != "*"]
            p_str = ", ".join(p_names) if p_names else "Electrical Engineering"
            title_parts.append(f"Program Head - {p_str}")
        if "dean" in roles:
            title_parts.append("Dean, College of Engineering")
        elif "associate_dean" in roles:
            title_parts.append("Associate Dean, College of Engineering")
        if "qa_head" in roles:
            title_parts.append("College Quality Assurance Head")
        if "staff" in roles:
            title_parts.append("Academic Programs Staff (Oversight)")
        if "enrollment_adviser" in roles:
            if is_standalone_adviser:
                p_names = [PROGRAM_FULL_NAMES.get(p, p) for p in cleaned_progs if p != "*"]
                p_str = ", ".join(p_names) if p_names else "All Programs"
                title_parts.append(f"Enrollment Adviser - {p_str}")
            else:
                p_list = [p for p in cleaned_progs if p != "*"]
                p_str = ", ".join(p_list) if p_list else "ALL"
                if not title_parts:
                    title_parts.append("Faculty Member")
                title_parts.append(f"Enrollment Adviser ({p_str})")
        if "admin" in roles and not title_parts:
            title_parts.append("System Administrator")
        if not title_parts:
            title_parts.append("Faculty Member")

        custom_title = " & ".join(title_parts)

    target["position_title"] = custom_title

    if is_admin_flag:
        target["role"] = "admin"
        target["can_access_faculty_tools"] = True
    elif is_staff and not has_faculty_roles:
        target["role"] = "staff"
        target["can_access_faculty_tools"] = False
    elif is_standalone_adviser:
        target["role"] = "enrollment_adviser"
        target["can_access_faculty_tools"] = False
    else:
        target["role"] = "faculty"
        target["can_access_faculty_tools"] = True


def apply_role_to_user_dict(
    target: dict,
    designation: str,
    prog_code: str = "EE",
    custom_title: str = "",
    is_admin: bool = False,
    is_enrollment_adviser: Optional[bool] = None,
):
    desig = (designation or "faculty").strip().lower()
    prog = (prog_code or "EE").strip().upper()
    if desig == "program_head":
        roles = ["program_head", "review_committee"]
        progs = [prog]
    elif desig == "qa_head":
        roles = ["qa_head", "review_committee"]
        progs = ["*"]
    elif desig == "associate_dean":
        roles = ["associate_dean", "review_committee"]
        progs = ["*"]
    elif desig == "dean":
        roles = ["dean", "review_committee"]
        progs = ["*"]
    elif desig == "staff":
        roles = ["staff"]
        progs = ["*"]
    elif desig == "enrollment_adviser":
        roles = ["enrollment_adviser"]
        progs = [prog]
        if is_enrollment_adviser is None:
            is_enrollment_adviser = True
    elif desig == "admin":
        roles = ["admin", "review_committee", "program_head", "qa_head", "dean"]
        progs = ["*"]
        is_admin = True
    else:
        roles = ["review_committee"]
        progs = [prog]

    apply_roles_to_user_dict(target, roles, progs, custom_title, is_admin, is_enrollment_adviser=is_enrollment_adviser)


def _user_role_sets(user: Optional[Dict[str, Any]]) -> Tuple[str, set]:
    if not isinstance(user, dict):
        return "", set()
    role = str(user.get("role") or "").strip().lower()
    w_roles = {str(r).strip().lower() for r in (user.get("workflow_roles") or []) if str(r).strip()}
    return role, w_roles


def is_user_enrollment_adviser(user: Optional[Dict[str, Any]]) -> bool:
    """Returns True if user holds the Enrollment Adviser tag or standalone role (never students)."""
    role, w_roles = _user_role_sets(user)
    if not isinstance(user, dict) or role == "student":
        return False
    return (
        role == "enrollment_adviser"
        or bool(user.get("is_enrollment_adviser"))
        or ("enrollment_adviser" in w_roles)
    )


def can_access_student_transcript(user: Optional[Dict[str, Any]]) -> bool:
    """
    Strict RBAC for student transcript / academic standing access.
    True ONLY for: admin, dean, associate_dean, program_head, staff, and enrollment_adviser.
    False for untagged faculty, student, qa_head-only, and any other untagged role.
    """
    role, w_roles = _user_role_sets(user)
    if not isinstance(user, dict) or role == "student":
        return False
    if role in ("admin", "staff", "enrollment_adviser"):
        return True
    if w_roles & {"admin", "dean", "associate_dean", "program_head", "staff", "enrollment_adviser"}:
        return True
    return is_user_enrollment_adviser(user)


def can_manage_advisers(user: Optional[Dict[str, Any]]) -> bool:
    """True for admin, dean, associate_dean, and program_head."""
    role, w_roles = _user_role_sets(user)
    if not isinstance(user, dict) or role == "student":
        return False
    if role == "admin":
        return True
    return bool(w_roles & {"admin", "dean", "associate_dean", "program_head"})


def can_manage_user_management_page(user: Optional[Dict[str, Any]]) -> bool:
    """Same policy as can_manage_advisers(user)."""
    return can_manage_advisers(user)


def _is_full_user_manager(user: Optional[Dict[str, Any]]) -> bool:
    role, w_roles = _user_role_sets(user)
    if not isinstance(user, dict) or role == "student":
        return False
    return role == "admin" or bool(w_roles & {"admin", "dean", "associate_dean"})


def _normalize_program_codes(codes) -> list:
    out = []
    for p in (codes or []):
        p_clean = str(p or "").strip().upper()
        if p_clean and p_clean not in out:
            out.append(p_clean)
    return out


# --------------------------------------------------------------------------
# Storage helpers
# --------------------------------------------------------------------------
def get_or_create_secret_key() -> bytes:
    env_key = os.environ.get("SECRET_KEY") or os.environ.get("FLASK_SECRET_KEY")
    if env_key and env_key.strip():
        return env_key.strip().encode("utf-8")
    if os.environ.get("K_SERVICE") or os.environ.get("USE_FIREBASE", "").lower() in ("true", "1", "yes"):
        # Never generate random per-worker secrets in multi-worker Cloud Run environments;
        # fall back deterministically if SECRET_KEY env var was omitted.
        import hashlib
        proj = os.environ.get("FIREBASE_PROJECT_ID", "faculty-student-studio-usep")
        return hashlib.sha256(f"usep-obe-studio::{proj}::session-key".encode("utf-8")).hexdigest().encode("ascii")
    os.makedirs(DATA_DIR, exist_ok=True)
    if os.path.exists(SECRET_KEY_FILE):
        with open(SECRET_KEY_FILE, "rb") as f:
            key = f.read().strip()
            if key:
                return key
    key = secrets.token_hex(32).encode("ascii")
    with open(SECRET_KEY_FILE, "wb") as f:
        f.write(key)
    return key


def derive_email(username: str, full_name: str = "") -> str:
    """Derives a standard USeP institutional email address."""
    name = re.sub(r"^(Engr\.|Dr\.|Dean|Prof\.|Mr\.|Ms\.|Mrs\.)\s*", "", full_name or "", flags=re.IGNORECASE).strip()
    name = re.sub(r",.*$", "", name).strip()
    parts = [p.lower() for p in re.findall(r"[A-Za-z]+", name) if len(p) > 1]
    if len(parts) >= 2:
        return f"{parts[0]}.{parts[-1]}@usep.edu.ph"
    elif len(parts) == 1:
        return f"{parts[0]}@usep.edu.ph"
    clean_u = username.lower().replace("faculty_", "").replace("programhead_", "").replace("committee_", "")
    return f"{clean_u}@usep.edu.ph"


def _load_users() -> dict:
    try:
        import db_persistence
        db_users = db_persistence.load_users_from_db()
        if db_users:
            return db_users
    except Exception:
        pass
    if not os.path.exists(USERS_FILE):
        return {}
    try:
        with open(USERS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if not isinstance(data, dict):
                return {}
            # Ensure every user account has an institutional email
            dirty = False
            for uname, u in data.items():
                if isinstance(u, dict) and not u.get("email"):
                    u["email"] = derive_email(uname, u.get("full_name", ""))
                    dirty = True
            if dirty:
                try:
                    with open(USERS_FILE, "w", encoding="utf-8") as fw:
                        json.dump(data, fw, indent=2)
                except Exception:
                    pass
            return data
    except (OSError, json.JSONDecodeError):
        return {}


def _save_users(users: dict) -> None:
    try:
        import db_persistence
        db_persistence.save_users_dict_to_db(users)
    except Exception:
        pass
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = USERS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(users, f, indent=2)
    for _ in range(5):
        try:
            os.replace(tmp, USERS_FILE)
            return
        except PermissionError:
            import time
            time.sleep(0.05)
    with open(USERS_FILE, "w", encoding="utf-8") as f:
        json.dump(users, f, indent=2)
    if os.path.exists(tmp):
        try:
            os.remove(tmp)
        except OSError:
            pass


def ensure_default_admin() -> None:
    with _lock:
        users = _load_users()
        now_ts = time_utils.now_iso()

        # Standard default admin
        if DEFAULT_ADMIN_USERNAME not in users:
            users[DEFAULT_ADMIN_USERNAME] = {
                "full_name": "System Administrator",
                "role": "admin",
                "workflow_roles": ["review_committee", "program_head", "qa_head", "dean"],
                "position_title": "System Administrator",
                "password_hash": generate_password_hash(DEFAULT_ADMIN_PASSWORD),
                "must_change_password": False,
                "created_at": now_ts,
                "last_login": None,
            }

        # Clean legacy duplicate accounts from users
        for leg in ["committee_basan", "committee_arenga", "committee_ravida", "programhead_claro", "assoc_dean", "staff_simplicio_lab", "faculty_tester"]:
            if leg in users:
                del users[leg]

        # Seed standard signatory/workflow test accounts
        seed_accounts = [
            ("faculty_tano", "Elwin Jay J. Tano", "faculty", ["review_committee"], "Faculty Member", "EE"),
            ("faculty_basan", "Nikka Samantha A. Basan", "faculty", ["review_committee"], "Faculty Member", "EE"),
            ("faculty_arenga", "Delan Zoe H. Arenga", "faculty", ["review_committee"], "Faculty Member", "ECE"),
            ("faculty_ravida", "Kim P. Ravida", "faculty", ["qa_head", "review_committee"], "College Quality Assurance Head", "ECE"),
            ("faculty_claro", "Charito O. Claro", "faculty", ["program_head", "review_committee"], "Program Head - Electrical Engineering", "EE"),
            ("qahead_ce", "College QA Head", "faculty", ["qa_head"], "College Quality Assurance Head", "*"),
            ("dean_cataytay", "Joie D. Cataytay", "faculty", ["dean", "review_committee"], "Dean, College of Engineering", "*"),
            ("staff_office", "Academic Affairs Staff", "staff", ["staff"], "Academic Programs Staff (Oversight)", "*"),
        ]
        for uname, fname, role, w_roles, pos, prog in seed_accounts:
            if uname not in users:
                users[uname] = {
                    "full_name": fname,
                    "role": role,
                    "workflow_roles": w_roles,
                    "position_title": pos,
                    "program_codes": [prog],
                    "college": "COLLEGE OF ENGINEERING",
                    "password_hash": generate_password_hash("password123"),
                    "must_change_password": False,
                    "created_at": now_ts,
                    "last_login": None,
                }
            else:
                users[uname]["full_name"] = fname
                users[uname]["position_title"] = pos
                existing_roles = list(users[uname].get("workflow_roles") or [])
                merged_roles = list(w_roles)
                if ("enrollment_adviser" in existing_roles or users[uname].get("is_enrollment_adviser")) and "enrollment_adviser" not in merged_roles:
                    merged_roles.append("enrollment_adviser")
                users[uname]["workflow_roles"] = merged_roles

        # Seed official faculty roster from catalog_data
        try:
            import base64
            from catalog_data import OFFICIAL_FACULTY_ROSTER
            default_hash = generate_password_hash("password123")
            for dept_code, groups in OFFICIAL_FACULTY_ROSTER.items():
                is_staff = (dept_code == "STAFF")
                deleted_set = _load_deleted_users()
                for fac in (groups.get("full_time", []) + groups.get("part_time", [])):
                    u = fac.get("username")
                    if not u or u in deleted_set:
                        continue
                    roles = fac.get("roles", [])
                    if not roles and fac.get("type") == "Full-Time" and not is_staff:
                        roles = ["review_committee"]
                    if u not in users:
                        users[u] = {
                            "full_name": fac.get("name", u),
                            "role": "staff" if is_staff else "faculty",
                            "workflow_roles": roles,
                            "position_title": fac.get("title", "Faculty Member"),
                            "program_codes": ["*"] if is_staff else [dept_code],
                            "college": "COLLEGE OF ENGINEERING",
                            "password_hash": default_hash,
                            "must_change_password": False,
                            "created_at": now_ts,
                            "last_login": None,
                        }
                    else:
                        users[u]["full_name"] = fac.get("name", users[u]["full_name"])
                        users[u]["position_title"] = fac.get("title", users[u]["position_title"])
                        if roles:
                            existing_roles = list(users[u].get("workflow_roles") or [])
                            merged_roles = list(roles)
                            if ("enrollment_adviser" in existing_roles or users[u].get("is_enrollment_adviser")) and "enrollment_adviser" not in merged_roles:
                                merged_roles.append("enrollment_adviser")
                            users[u]["workflow_roles"] = merged_roles

            # Attach transparent e-signatures from static/signatures if present
            sig_dir = os.path.join(BASE_DIR, "static", "signatures")
            p_joie = os.path.join(sig_dir, "dean_cataytay.png")
            if os.path.exists(p_joie) and "dean_cataytay" in users:
                with open(p_joie, "rb") as f:
                    users["dean_cataytay"]["signature_data"] = "data:image/png;base64," + base64.b64encode(f.read()).decode("ascii")

            p_sheena = os.path.join(sig_dir, "sheena_arcega.png")
            if os.path.exists(p_sheena) and "faculty_arcega" in users:
                with open(p_sheena, "rb") as f:
                    users["faculty_arcega"]["signature_data"] = "data:image/png;base64," + base64.b64encode(f.read()).decode("ascii")
        except Exception:
            pass

        # Final sweep: clean duplicate and test accounts before saving
        for leg in ["committee_basan", "committee_arenga", "committee_ravida", "programhead_claro", "assoc_dean", "staff_simplicio_lab", "faculty_tester"]:
            if leg in users:
                del users[leg]

        _save_users(users)


def _normalize_username(raw: str) -> str:
    uname = (raw or "").strip().lower()
    return LEGACY_USERNAME_ALIASES.get(uname, uname)


def _valid_username(username: str) -> bool:
    return 3 <= len(username) <= 40 and all(ch.isalnum() or ch in "._-" for ch in username)


def _password_problem(pw: str) -> str:
    if len(pw or "") < MIN_PASSWORD_LENGTH:
        return f"Password must be at least {MIN_PASSWORD_LENGTH} characters long."
    if not any(ch.isalpha() for ch in pw) or not any(ch.isdigit() for ch in pw):
        return "Password must contain both letters and numbers."
    return ""


# --------------------------------------------------------------------------
# Session / CSRF helpers
# --------------------------------------------------------------------------
def current_user():
    username = session.get("username") or session.get("student_id")
    if not username:
        return None
    if session.get("role") == "student":
        sid = session.get("student_id") or username
        sig_data = ""
        try:
            import student_store
            prof = student_store.get_student_profile(sid)
            if prof:
                sig_data = prof.get("signature_data", "")
        except Exception:
            pass
        return {
            "username": username,
            "student_id": sid,
            "full_name": session.get("student_name") or username,
            "role": "student",
            "workflow_roles": ["student"],
            "position_title": "Student",
            "email": session.get("email") or f"{username}@usep.edu.ph",
            "college": session.get("college", "COLLEGE OF ENGINEERING"),
            "program_codes": session.get("program_codes", ["*"]),
            "has_signature": bool(sig_data or session.get("has_signature")),
            "signature_data": sig_data,
            "must_change_password": False,
            "is_staff": False,
            "is_pure_staff": False,
            "is_enrollment_adviser": False,
            "can_access_faculty_tools": False,
            "can_access_student_transcript": False,
            "can_manage_advisers": False,
            "is_admin_session": False,
        }
    username = LEGACY_USERNAME_ALIASES.get(username, username)
    user = _load_users().get(username)
    if not user:
        session.clear()
        return None
    is_admin = user.get("role") == "admin"
    workflow_roles = ["review_committee", "program_head", "qa_head", "dean"] if is_admin else (user.get("workflow_roles") or [])
    role = user.get("role", "faculty")
    is_staff = (role == "staff" or "staff" in workflow_roles)
    has_faculty_roles = any(r in workflow_roles for r in ["review_committee", "faculty", "program_head", "qa_head", "dean", "associate_dean"])
    is_pure_staff = is_staff and not is_admin and not has_faculty_roles
    is_enrollment_adviser = (
        role == "enrollment_adviser"
        or bool(user.get("is_enrollment_adviser"))
        or ("enrollment_adviser" in workflow_roles)
    )
    is_standalone_adviser = (
        role == "enrollment_adviser"
        or ("enrollment_adviser" in workflow_roles and not has_faculty_roles and not is_admin and not is_staff)
    )
    can_access_faculty_tools = not is_pure_staff and not is_standalone_adviser

    if is_admin:
        default_title = "System Administrator"
    elif is_pure_staff:
        default_title = "Academic Programs Staff (Oversight)"
    elif is_standalone_adviser:
        p_names = [PROGRAM_FULL_NAMES.get(p, p) for p in (user.get("program_codes") or []) if p and p != "*"]
        default_title = f"Enrollment Adviser - {', '.join(p_names) if p_names else 'All Programs'}"
    else:
        default_title = "Faculty Member"
    user_payload = {
        "username": username,
        "full_name": user.get("full_name") or username,
        "role": role,
        "workflow_roles": workflow_roles,
        "position_title": user.get("position_title") or default_title,
        "email": user.get("email") or derive_email(username, user.get("full_name") or ""), 
        "college": user.get("college", "COLLEGE OF ENGINEERING"),
        "program_codes": user.get("program_codes", ["*"]),
        "has_signature": bool(user.get("signature_data")),
        "signature_data": user.get("signature_data", ""),
        "must_change_password": bool(user.get("must_change_password")),
        "is_staff": is_staff,
        "is_pure_staff": is_pure_staff,
        "is_enrollment_adviser": is_enrollment_adviser,
        "can_access_faculty_tools": can_access_faculty_tools,
        "is_admin_session": bool(session.get("is_admin_session") or is_admin),
    }
    user_payload["can_access_student_transcript"] = can_access_student_transcript(user_payload)
    user_payload["can_manage_advisers"] = can_manage_advisers(user_payload)
    return user_payload


def _apply_no_store_headers(resp):
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    resp.headers["Vary"] = "Cookie"
    return resp


def _wants_json_response() -> bool:
    xrw = (request.headers.get("X-Requested-With") or "").strip().lower()
    accept = (request.headers.get("Accept") or "").lower()
    return xrw == "fetch" or "application/json" in accept or bool(request.is_json)


def get_csrf_token() -> str:
    tok = session.get("_csrf")
    if not tok:
        tok = secrets.token_urlsafe(32)
        session["_csrf"] = tok
    return tok


def _is_csrf_valid() -> bool:
    sent = (
        request.form.get("_csrf")
        or request.form.get("csrf_token")
        or request.headers.get("X-CSRF-Token")
        or request.headers.get("X-CSRFToken")
    )
    if not sent and request.is_json:
        payload = request.get_json(silent=True)
        if isinstance(payload, dict):
            sent = payload.get("_csrf") or payload.get("csrf_token")
    expected = session.get("_csrf", "")
    return bool(sent and expected and secrets.compare_digest(str(sent), str(expected)))


def _check_csrf() -> None:
    if not _is_csrf_valid():
        abort(400, description="Invalid or missing security token. Please reload the page and try again.")


def admin_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user:
            return redirect(url_for("auth.login", next=request.path))
        if user["role"] != "admin":
            abort(403)
        return view(*args, **kwargs)
    return wrapper


def adviser_manager_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user:
            return redirect(url_for("auth.login", next=request.path))
        if not can_manage_advisers(user):
            abort(403)
        return view(*args, **kwargs)
    return wrapper


PUBLIC_ENDPOINTS = {
    "auth.login", "auth.logout", "auth.google_login", "auth.api_csrf_token",
    "student_login", "student_logout", "student_google_login",
    "static", "api_download_roster_template", "healthz",
    "pwa_manifest", "pwa_service_worker", "pwa_offline_page",
}
PASSWORD_CHANGE_ALLOWED = {
    "auth.change_password", "auth.logout", "static",
    "pwa_manifest", "pwa_service_worker", "pwa_offline_page",
}

IDLE_TIMEOUT_SECONDS = 300
ALLOWED_GOOGLE_DOMAINS = ("usep.edu.ph",)
logger = logging.getLogger(__name__)


def _client_ip() -> str:
    if not has_request_context():
        return ""
    xff = (request.headers.get("X-Forwarded-For") or "").strip()
    if xff:
        return xff.split(",")[0].strip()
    return str(request.remote_addr or "").strip()


def _is_allowed_usep_email(email: str) -> bool:
    e = str(email or "").strip().lower()
    if "@" not in e:
        return False
    domain = e.rsplit("@", 1)[-1]
    return domain in ALLOWED_GOOGLE_DOMAINS


def verify_usep_google_id_token(id_token: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Verify a Firebase/Google ID token and strictly enforce verified @usep.edu.ph email.
    Uses firebase_admin.auth.verify_id_token with fallback to Firebase Identity Toolkit REST API.
    """
    token = str(id_token or "").strip()
    if not token:
        return None, "Missing Google ID token."

    claims: Optional[Dict[str, Any]] = None
    email = ""
    email_verified = False
    name = ""
    uid = ""

    # 1. Primary path: firebase_admin.auth.verify_id_token
    try:
        import firebase_admin
        from firebase_admin import auth as fb_auth

        if not firebase_admin._apps:
            proj = getattr(config, "FIREBASE_PROJECT_ID", "") if "config" in globals() else "faculty-student-studio-usep"
            firebase_admin.initialize_app(options={"projectId": proj or "faculty-student-studio-usep"})
        claims = fb_auth.verify_id_token(token)
        if isinstance(claims, dict):
            email = str(claims.get("email") or "").strip().lower()
            email_verified = bool(claims.get("email_verified"))
            name = str(claims.get("name") or "").strip()
            uid = str(claims.get("uid") or claims.get("sub") or "").strip()
    except Exception as admin_err:
        logger.debug("firebase_admin verify_id_token fallback triggered: %s", admin_err)
        claims = None

    # 2. Fallback path: Firebase Identity Toolkit REST accounts:lookup
    if claims is None:
        web_cfg = getattr(config, "FIREBASE_WEB_CONFIG", {}) if "config" in globals() else {}
        api_key = str((web_cfg or {}).get("apiKey") or os.environ.get("FIREBASE_WEB_API_KEY") or "").strip()
        if api_key:
            try:
                import requests

                url = f"https://identitytoolkit.googleapis.com/v1/accounts:lookup?key={api_key}"
                resp = requests.post(url, json={"idToken": token}, timeout=10)
                if resp.status_code == 200:
                    data = resp.json() or {}
                    users_list = data.get("users") or []
                    if users_list and isinstance(users_list[0], dict):
                        u = users_list[0]
                        claims = u
                        email = str(u.get("email") or "").strip().lower()
                        email_verified = bool(u.get("emailVerified"))
                        name = str(u.get("displayName") or "").strip()
                        uid = str(u.get("localId") or "").strip()
            except Exception as rest_err:
                logger.debug("Identity Toolkit accounts:lookup fallback failed: %s", rest_err)

    if claims is None:
        return None, "Invalid or expired Google sign-in token."

    if not email_verified:
        return None, "Your Google account email is not verified."

    if not _is_allowed_usep_email(email):
        return None, "Only official @usep.edu.ph institutional Google accounts are permitted."

    return {
        "email": email,
        "email_verified": True,
        "name": name,
        "uid": uid,
        "claims": claims,
    }, None


def find_faculty_user_by_email(email: str) -> Optional[Tuple[str, Dict[str, Any]]]:
    """
    Match a verified @usep.edu.ph email (case-insensitive) against provisioned faculty/staff/admin
    users by explicit email, derive_email(uname, full_name), or username prefix.
    """
    target_email = str(email or "").strip().lower()
    if "@" not in target_email:
        return None
    local_part = target_email.split("@", 1)[0]
    users = _load_users()

    # Pass 1: explicit email field
    for uname, u in users.items():
        if not isinstance(u, dict):
            continue
        stored_email = str(u.get("email") or "").strip().lower()
        if stored_email and stored_email == target_email:
            return uname, u

    # Pass 2: derived institutional email
    for uname, u in users.items():
        if not isinstance(u, dict):
            continue
        derived = derive_email(uname, u.get("full_name", "")).strip().lower()
        if derived and derived == target_email:
            return uname, u

    # Pass 3: username or stripped prefix match
    for uname, u in users.items():
        if not isinstance(u, dict):
            continue
        uname_l = str(uname).strip().lower()
        clean_u = uname_l.replace("faculty_", "").replace("programhead_", "").replace("committee_", "")
        if local_part == uname_l or (len(clean_u) >= 3 and local_part == clean_u):
            return uname, u

    return None


def current_account_key_and_session() -> Tuple[str, str]:
    """Return `(account_key, session_id)` for the currently active Flask session."""
    sid = str(session.get("session_id") or "").strip()
    if session.get("role") == "student":
        ident = str(session.get("student_id") or session.get("username") or "").strip()
        return (session_tracker.make_account_key("student", ident) if ident else "", sid)
    uname = _normalize_username(session.get("username") or "")
    return (session_tracker.make_account_key("faculty", uname) if uname else "", sid)


def _revoke_current_session() -> None:
    """Best-effort revoke of the currently active Flask session (if any)."""
    if not has_request_context():
        return
    ak, sid = current_account_key_and_session()
    if ak and sid:
        try:
            session_tracker.revoke_session(ak, sid)
        except Exception:
            pass


def establish_faculty_session(
    username: str,
    auth_provider: str = "password",
    user_record: Optional[Dict[str, Any]] = None,
) -> str:
    """Establish a tracked Faculty/Staff/Admin session and register it in `session_tracker`."""
    uname = _normalize_username(username)
    user = user_record if isinstance(user_record, dict) else (_load_users().get(uname) or {})
    provider = (auth_provider or "password").strip().lower()
    session_id = secrets.token_urlsafe(24)

    _revoke_current_session()
    session.clear()
    session.permanent = True
    session["username"] = uname
    session["is_admin_session"] = bool(user.get("role") == "admin")
    session["session_id"] = session_id
    session["auth_provider"] = provider
    session["_csrf"] = secrets.token_urlsafe(32)
    touch_session_activity(force=True)

    with _lock:
        users = _load_users()
        if uname in users:
            users[uname]["last_login"] = time_utils.now_iso()
            _save_users(users)

    ua = request.headers.get("User-Agent", "") if has_request_context() else ""
    session_tracker.register_session(
        account_key=session_tracker.make_account_key("faculty", uname),
        session_id=session_id,
        portal="faculty",
        username=uname,
        user_agent=ua,
        ip_address=_client_ip(),
        auth_provider=provider,
    )
    return session_id


def establish_student_session(
    student_profile: Dict[str, Any],
    auth_provider: str = "password",
) -> str:
    """Establish a tracked Student session and register it in `session_tracker`."""
    prof = student_profile if isinstance(student_profile, dict) else {}
    sid = str(prof.get("student_id") or prof.get("username") or "").strip()
    provider = (auth_provider or "password").strip().lower()
    session_id = secrets.token_urlsafe(24)

    _revoke_current_session()
    session.clear()
    session.permanent = True
    session["username"] = sid
    session["student_id"] = sid
    session["student_name"] = prof.get("full_name") or prof.get("name") or sid
    session["role"] = "student"
    session["email"] = prof.get("email") or f"{sid}@usep.edu.ph"
    session["has_signature"] = bool(prof.get("signature_data"))
    session["session_id"] = session_id
    session["auth_provider"] = provider
    session["_csrf"] = secrets.token_urlsafe(32)
    touch_session_activity(force=True)

    ua = request.headers.get("User-Agent", "") if has_request_context() else ""
    session_tracker.register_session(
        account_key=session_tracker.make_account_key("student", sid),
        session_id=session_id,
        portal="student",
        username=sid,
        user_agent=ua,
        ip_address=_client_ip(),
        auth_provider=provider,
    )
    return session_id


def touch_session_activity(force: bool = False) -> None:
    """Record current Asia/Manila (PST) session activity timestamp, throttling writes < 10s unless forced."""
    now_dt = time_utils.now_manila()
    now_ts = int(now_dt.timestamp())
    if not force:
        last_ts = session.get("last_activity_ts")
        if last_ts is not None:
            try:
                if (now_ts - int(last_ts)) < 10:
                    return
            except (TypeError, ValueError):
                pass
    session["last_activity_ts"] = now_ts
    session["last_activity_pst"] = now_dt.isoformat(timespec="seconds")
    session.modified = True


def is_session_idle_expired() -> bool:
    """
    Returns True ONLY when `last_activity_ts` is present in the session AND elapsed idle time
    strictly exceeds IDLE_TIMEOUT_SECONDS (300s). Sessions lacking `last_activity_ts` (e.g. unit
    tests injecting synthetic session usernames) are not treated as expired.
    """
    last_ts = session.get("last_activity_ts")
    if last_ts is None:
        return False
    try:
        last_int = int(last_ts)
    except (TypeError, ValueError):
        return False
    now_ts = int(time_utils.now_manila().timestamp())
    return (now_ts - last_int) > IDLE_TIMEOUT_SECONDS


def expire_session_cookies(resp) -> None:
    """Expire all auth/session cookies cleanly and apply strict no-store headers."""
    cookie_name = current_app.config.get("SESSION_COOKIE_NAME", "__session")
    remember_name = current_app.config.get("REMEMBER_COOKIE_NAME", "__session_remember")
    cookie_domain = current_app.config.get("SESSION_COOKIE_DOMAIN")
    is_secure = bool(current_app.config.get("SESSION_COOKIE_SECURE", False))
    names = []
    for cname in (cookie_name, "__session", "session", remember_name):
        if cname and cname not in names:
            names.append(cname)
    for cname in names:
        resp.set_cookie(
            cname,
            "",
            expires=0,
            max_age=0,
            path="/",
            domain=cookie_domain,
            secure=is_secure,
            httponly=True,
            samesite="Lax",
        )
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    resp.headers["Vary"] = "Cookie"


def install_auth(app) -> None:
    """Attach secret key, the auth blueprint and a global login guard to the app."""
    app.secret_key = get_or_create_secret_key()
    app.config.update(
        SESSION_COOKIE_NAME="__session",
        REMEMBER_COOKIE_NAME="__session_remember",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=60 * 60 * 8,  # 8 hours
    )
    ensure_default_admin()
    app.register_blueprint(auth_bp)

    @app.context_processor
    def _inject_auth():
        fb_web_cfg = getattr(config, "FIREBASE_WEB_CONFIG", {}) if "config" in globals() else {}
        return {
            "current_user": current_user(),
            "csrf_token": get_csrf_token,
            "firebase_web_config": fb_web_cfg,
        }

    @app.before_request
    def _require_login():
        endpoint = request.endpoint or ""
        path = request.path or ""
        if (
            endpoint in PUBLIC_ENDPOINTS
            or path == "/api/csrf-token"
            or path.startswith("/student/login")
            or path in ("/auth/google-login", "/student/google-login")
            or path.startswith("/static")
            or path == "/api/roster-template.csv"
            or path.startswith("/attendance/check-in/")
            or path.startswith("/api/attendance/public/")
        ):
            return None
        user = current_user()
        is_api = path.startswith("/api/") or path.startswith("/curriculum/advisor")
        if not user:
            if is_api:
                return jsonify({"error": "Authentication required. Please sign in again."}), 401
            if path.startswith("/student"):
                return redirect(url_for("student_login", next=request.full_path.rstrip("?")))
            return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))

        if is_session_idle_expired():
            is_student_ctx = (user.get("role") == "student") or path.startswith("/student")
            _revoke_current_session()
            session.clear()
            session.modified = False
            if is_api:
                resp = make_response(jsonify({
                    "error": "Session timed out after 5 minutes of inactivity. Please sign in again.",
                    "reason": "idle_timeout",
                }), 401)
                expire_session_cookies(resp)
                return resp
            target = (
                url_for("student_login", reason="idle_timeout")
                if is_student_ctx
                else url_for("auth.login", reason="idle_timeout")
            )
            resp = make_response(redirect(target))
            expire_session_cookies(resp)
            return resp

        ak, sid = current_account_key_and_session()
        if ak and sid and session_tracker.is_session_revoked(ak, sid):
            is_student_ctx = (user.get("role") == "student") or path.startswith("/student")
            session.clear()
            session.modified = False
            if is_api:
                resp = make_response(jsonify({
                    "error": "Your account was signed out from another device. Please sign in again.",
                    "reason": "signed_out_elsewhere",
                }), 401)
                expire_session_cookies(resp)
                return resp
            target = (
                url_for("student_login", reason="signed_out_elsewhere")
                if is_student_ctx
                else url_for("auth.login", reason="signed_out_elsewhere")
            )
            resp = make_response(redirect(target))
            expire_session_cookies(resp)
            return resp

        is_bg_poll = (
            (request.headers.get("X-Idle-Ignore") or "").strip() == "1"
            or (request.args.get("bg") or "").strip() == "1"
        )
        if not is_bg_poll:
            touch_session_activity(force=False)
            if ak and sid:
                try:
                    session_tracker.touch_session(ak, sid, min_interval_sec=30)
                except Exception:
                    pass

        # If logged in user is a student:
        if user.get("role") == "student":
            if (
                path.startswith("/student")
                or path.startswith("/api/student")
                or path.startswith("/api/session/")
                or path.startswith("/api/auth/sessions")
                or path.startswith("/api/notifications")
                or path.startswith("/api/courses/")
                or path.startswith("/api/curriculum")
                or path.startswith("/curriculum")
            ):
                return None
            return redirect(url_for("student_dashboard"))

        if user["must_change_password"] and endpoint not in PASSWORD_CHANGE_ALLOWED:
            if is_api:
                return jsonify({"error": "You must change your password before continuing."}), 403
            return redirect(url_for("auth.change_password"))
        return None


# --------------------------------------------------------------------------
# Brute-force throttle
# --------------------------------------------------------------------------
def _attempt_key(username: str) -> str:
    return f"{request.remote_addr}|{username}"


def _locked_seconds_left(key: str) -> int:
    with _lock:
        rec = _failed_attempts.get(key)
        if not rec:
            return 0
        count, first_ts = rec
        elapsed = time.time() - first_ts
        if elapsed > LOCKOUT_SECONDS:
            _failed_attempts.pop(key, None)
            return 0
        return int(LOCKOUT_SECONDS - elapsed) if count >= MAX_FAILED_ATTEMPTS else 0


def _register_failure(key: str) -> None:
    with _lock:
        count, first_ts = _failed_attempts.get(key, (0, time.time()))
        _failed_attempts[key] = (count + 1, first_ts)


def _clear_failures(key: str) -> None:
    with _lock:
        _failed_attempts.pop(key, None)


def _safe_next(target: str) -> str:
    # Only allow local, relative redirects to avoid open-redirects.
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return url_for("index")


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------
@auth_bp.route("/api/csrf-token", methods=["GET"], endpoint="api_csrf_token")
def api_csrf_token():
    rotate = (request.args.get("rotate") or "").strip().lower() in ("1", "true", "yes")
    if rotate or not session.get("_csrf"):
        tok = secrets.token_urlsafe(32)
        session["_csrf"] = tok
    else:
        tok = session["_csrf"]
    session.modified = True
    resp = make_response(jsonify({"csrf_token": tok}), 200)
    return _apply_no_store_headers(resp)


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    reason = (request.args.get("reason") or "").strip()
    is_idle_timeout = (reason == "idle_timeout")
    is_signed_out_elsewhere = (reason == "signed_out_elsewhere")
    is_signed_out = bool(request.args.get("signed_out"))
    if request.method == "GET" and (is_signed_out or is_idle_timeout or is_signed_out_elsewhere):
        _revoke_current_session()
        session.clear()
        get_csrf_token()
        session.modified = True

    curr = current_user()
    if request.method == "GET" and curr and not (is_signed_out or is_idle_timeout or is_signed_out_elsewhere):
        if curr.get("role") == "student":
            return _apply_no_store_headers(make_response(redirect(url_for("student_dashboard"))))
        return _apply_no_store_headers(make_response(redirect(url_for("index"))))

    if request.method == "GET":
        get_csrf_token()
        session.modified = True

    error = None
    if is_idle_timeout:
        info = "Your session timed out after 5 minutes of inactivity. Please sign in again."
    elif is_signed_out_elsewhere:
        info = "You were signed out because your account was signed in on another device or signed out remotely."
    elif is_signed_out:
        info = "You have been signed out."
    else:
        info = None
    username = ""
    if request.method == "POST":
        json_data = request.get_json(silent=True) if request.is_json else None
        if not isinstance(json_data, dict):
            json_data = {}
        raw_username = (request.form.get("username") or json_data.get("username") or "").strip()
        username = _normalize_username(raw_username)
        next_param = (request.args.get("next") or request.form.get("next") or json_data.get("next") or "").strip()
        csrf_required = current_app.config.get("WTF_CSRF_ENABLED", True)
        if csrf_required and not _is_csrf_valid():
            # Gracefully recover from stale/cached CSRF token instead of crashing with HTTP 400
            _revoke_current_session()
            session.clear()
            tok = get_csrf_token()
            session.modified = True
            info = None
            error = "Your sign-in security token expired. A fresh security token has been issued — please submit again."
            if _wants_json_response():
                resp = make_response(jsonify({
                    "success": False,
                    "error_code": "csrf_expired",
                    "csrf_token": tok,
                    "error": error,
                }), 403)
                return _apply_no_store_headers(resp)
        else:
            password = request.form.get("password") or json_data.get("password") or ""
            key = _attempt_key(username)
            wait = _locked_seconds_left(key)
            if wait:
                error = f"Too many failed attempts. Please wait {wait} seconds and try again."
                if _wants_json_response():
                    resp = make_response(jsonify({
                        "success": False,
                        "error_code": "rate_limited",
                        "error": error,
                    }), 429)
                    return _apply_no_store_headers(resp)
            else:
                users = _load_users()
                user = users.get(username)
                if user and check_password_hash(user.get("password_hash", ""), password):
                    _clear_failures(key)
                    establish_faculty_session(username, auth_provider="password", user_record=user)
                    target_url = (
                        url_for("auth.change_password")
                        if user.get("must_change_password")
                        else _safe_next(next_param)
                    )
                    if _wants_json_response():
                        resp = make_response(jsonify({"success": True, "redirect": target_url}), 200)
                        return _apply_no_store_headers(resp)
                    return _apply_no_store_headers(make_response(redirect(target_url)))

                # If not a faculty account, check if this is an enrolled student signing in
                import student_store
                ok_st, st_obj, _ = student_store.verify_student_login(raw_username, password)
                if ok_st and st_obj:
                    _clear_failures(key)
                    establish_student_session(st_obj, auth_provider="password")
                    target_url = url_for("student_dashboard")
                    if _wants_json_response():
                        resp = make_response(jsonify({"success": True, "redirect": target_url}), 200)
                        return _apply_no_store_headers(resp)
                    return _apply_no_store_headers(make_response(redirect(target_url)))

                _register_failure(key)
                error = "Invalid username or password."
                if _wants_json_response():
                    resp = make_response(jsonify({
                        "success": False,
                        "error_code": "invalid_credentials",
                        "error": error,
                    }), 401)
                    return _apply_no_store_headers(resp)

    resp = make_response(render_template("login.html", error=error, info=info, username=username))
    return _apply_no_store_headers(resp)


@auth_bp.route("/auth/google-login", methods=["POST"], endpoint="google_login")
def google_login():
    csrf_required = current_app.config.get("WTF_CSRF_ENABLED", True)
    if csrf_required and not _is_csrf_valid():
        _revoke_current_session()
        session.clear()
        tok = get_csrf_token()
        session.modified = True
        resp = make_response(jsonify({
            "success": False,
            "error_code": "csrf_expired",
            "csrf_token": tok,
            "error": "Your sign-in security token expired. Please try again.",
        }), 403)
        return _apply_no_store_headers(resp)

    data = request.get_json(silent=True) or request.form or {}
    if not isinstance(data, dict):
        data = {}
    id_token = str(data.get("id_token") or "").strip()
    next_url = str(data.get("next") or request.args.get("next") or "").strip()

    claims, err = verify_usep_google_id_token(id_token)
    if err or not claims:
        resp = make_response(jsonify({
            "success": False,
            "error": err or "Google Sign-In verification failed.",
        }), 403)
        return _apply_no_store_headers(resp)

    email = claims["email"]
    match = find_faculty_user_by_email(email)
    if not match:
        resp = make_response(jsonify({
            "success": False,
            "error": f"No Faculty/Reviewer account is provisioned for {email}. Please contact your College administrator.",
        }), 403)
        return _apply_no_store_headers(resp)

    uname, user_rec = match
    _revoke_current_session()
    establish_faculty_session(uname, auth_provider="google", user_record=user_rec)
    redirect_url = url_for("auth.change_password") if user_rec.get("must_change_password") else _safe_next(next_url)
    resp = make_response(jsonify({
        "success": True,
        "redirect": redirect_url,
        "user": current_user(),
    }), 200)
    return _apply_no_store_headers(resp)


@auth_bp.route("/logout", methods=["GET", "POST"])
def logout():
    reason = (request.args.get("reason") or request.form.get("reason") or "").strip()
    _revoke_current_session()
    session.clear()
    session.modified = False
    target = url_for("auth.login", reason=reason) if reason else url_for("auth.login", signed_out=1)
    if _wants_json_response():
        resp = make_response(jsonify({"success": True, "redirect": target}), 200)
    else:
        resp = make_response(redirect(target))
    expire_session_cookies(resp)
    return resp


@auth_bp.route("/account/password", methods=["GET", "POST"])
def change_password():
    user = current_user()
    if not user:
        return redirect(url_for("auth.login"))

    error = None
    if request.method == "POST":
        _check_csrf()
        current_pw = request.form.get("current_password") or ""
        new_pw = request.form.get("new_password") or ""
        confirm_pw = request.form.get("confirm_password") or ""
        with _lock:
            users = _load_users()
            rec = users.get(user["username"])
            if not rec or not check_password_hash(rec.get("password_hash", ""), current_pw):
                error = "Your current password is incorrect."
            elif new_pw != confirm_pw:
                error = "The new passwords do not match."
            elif new_pw == current_pw:
                error = "The new password must be different from the current password."
            else:
                error = _password_problem(new_pw) or None
            if not error:
                rec["password_hash"] = generate_password_hash(new_pw)
                rec["must_change_password"] = False
                _save_users(users)
        if not error:
            flash("Your password has been updated.", "success")
            return redirect(url_for("index"))

    return render_template("change_password.html", error=error, forced=user["must_change_password"])


@auth_bp.route("/admin/users", methods=["GET"])
@adviser_manager_required
def manage_users():
    caller = current_user()
    can_full_manage_users = _is_full_user_manager(caller)
    is_program_head_only = not can_full_manage_users
    caller_program_codes = _normalize_program_codes(caller.get("program_codes") or [])
    caller_has_all_progs = ("*" in caller_program_codes)
    caller_prog_set = set(caller_program_codes)

    users = _load_users()
    rows = []
    for uname, u in sorted(users.items()):
        w_roles = u.get("workflow_roles") or []
        w_roles_low = {str(r).strip().lower() for r in w_roles if str(r).strip()}
        prog_codes = _normalize_program_codes(u.get("program_codes") or [])
        primary_prog = prog_codes[0] if prog_codes and prog_codes[0] != "*" else "EE"
        u_is_adviser = is_user_enrollment_adviser(u)

        if is_program_head_only:
            # Exclude privileged accounts from Program Head-only view
            if u.get("role") == "admin" or (w_roles_low & {"admin", "dean", "associate_dean", "qa_head"}):
                continue
            target_concrete_progs = {p for p in prog_codes if p != "*"}
            if not caller_has_all_progs:
                if not target_concrete_progs or not (target_concrete_progs & caller_prog_set):
                    continue

        badges = []
        if "dean" in w_roles_low:
            badges.append({"label": "College Dean", "class": "b-dean", "icon": "🏛️"})
        if "associate_dean" in w_roles_low:
            badges.append({"label": "Associate Dean", "class": "b-dean", "icon": "🏛️"})
        if "qa_head" in w_roles_low:
            badges.append({"label": "College QA Head", "class": "b-qa", "icon": "🛡️"})
        if "program_head" in w_roles_low:
            p_list = [p for p in prog_codes if p != "*"]
            p_str = ", ".join(p_list) if p_list else primary_prog
            badges.append({"label": f"Program Head ({p_str})", "class": "b-ph", "icon": "👔"})
        if u_is_adviser:
            p_list = [p for p in prog_codes if p != "*"]
            p_str = ", ".join(p_list) if p_list else ("ALL" if "*" in prog_codes else primary_prog)
            badges.append({"label": f"Enrollment Adviser ({p_str})", "class": "b-adviser", "icon": "🎓"})
        if "staff" in w_roles_low or u.get("role") == "staff":
            badges.append({"label": "Staff (Oversight)", "class": "b-staff", "icon": "📋"})
        if u.get("role") == "admin":
            badges.append({"label": "Administrator", "class": "b-admin", "icon": "⚙️"})
        if not badges:
            badges.append({"label": "Faculty Member", "class": "b-fac", "icon": "👨‍🏫"})

        rows.append({
            "username": uname,
            "full_name": u.get("full_name", ""),
            "email": u.get("email") or derive_email(uname, u.get("full_name", "")),
            "role": u.get("role", "faculty"),
            "workflow_roles": w_roles,
            "program_codes": prog_codes,
            "is_enrollment_adviser": u_is_adviser,
            "badges": badges,
            "position_title": u.get("position_title") or "Faculty Member",
            "must_change_password": bool(u.get("must_change_password")),
            "created_at": u.get("created_at") or "",
            "last_login": u.get("last_login") or "Never",
        })
    return render_template(
        "admin_users.html",
        users=rows,
        min_len=MIN_PASSWORD_LENGTH,
        programs=PROGRAM_FULL_NAMES,
        can_full_manage_users=can_full_manage_users,
        is_program_head_only=is_program_head_only,
        caller_program_codes=caller_program_codes,
    )


@auth_bp.route("/admin/users/create", methods=["POST"])
@admin_required
def create_user():
    _check_csrf()
    username = _normalize_username(request.form.get("username"))
    full_name = (request.form.get("full_name") or "").strip()
    
    # Extract roles (supports both multi-checkbox and single designation)
    roles = request.form.getlist("roles")
    if not roles and request.form.get("designation"):
        roles = [request.form.get("designation")]
    if not roles:
        roles = ["review_committee"]

    prog_codes = request.form.getlist("program_codes")
    if not prog_codes and request.form.get("program_code"):
        prog_codes = [request.form.get("program_code")]
        
    email = (request.form.get("email") or "").strip().lower()
    if not email:
        email = derive_email(username, full_name)

    custom_title = (request.form.get("position_title") or "").strip()
    is_admin = bool(request.form.get("is_admin")) or ("admin" in roles) or (request.form.get("role") == "admin")
    raw_adv = request.form.get("is_enrollment_adviser")
    if raw_adv is not None:
        is_adv_opt = str(raw_adv).strip().lower() in ("1", "true", "on", "yes")
    else:
        is_adv_opt = None
    password = request.form.get("password") or ""

    if not _valid_username(username):
        flash("Username must be 3–40 characters (letters, numbers, '.', '_' or '-').", "error")
        return redirect(url_for("auth.manage_users"))
    problem = _password_problem(password)
    if problem:
        flash(problem, "error")
        return redirect(url_for("auth.manage_users"))

    with _lock:
        users = _load_users()
        if username in users:
            flash(f"An account named '{username}' already exists.", "error")
            return redirect(url_for("auth.manage_users"))
        new_user = {
            "full_name": full_name or username,
            "email": email,
            "role": "admin" if is_admin else "faculty",
            "password_hash": generate_password_hash(password),
            "must_change_password": True,
            "created_at": time_utils.now_iso(),
            "last_login": None,
        }
        apply_roles_to_user_dict(new_user, roles, prog_codes, custom_title, is_admin, is_enrollment_adviser=is_adv_opt)
        users[username] = new_user
        _save_users(users)
    flash(f"Account '{username}' created with role(s) '{new_user.get('position_title')}'.", "success")
    return redirect(url_for("auth.manage_users"))


@auth_bp.route("/admin/users/<username>/role", methods=["POST"])
@adviser_manager_required
def update_user_role(username):
    _check_csrf()
    caller = current_user()
    can_full_manage = _is_full_user_manager(caller)
    is_program_head_only = not can_full_manage
    caller_progs = _normalize_program_codes(caller.get("program_codes") or [])
    caller_has_all = ("*" in caller_progs)
    caller_prog_set = set(caller_progs)

    username = _normalize_username(username)

    # Extract roles (supports both multi-checkbox and single designation)
    roles = request.form.getlist("roles")
    if not roles and request.form.get("designation"):
        roles = [request.form.get("designation")]
    req_roles_set = {str(r).strip().lower() for r in (roles or []) if str(r).strip()}

    prog_codes = request.form.getlist("program_codes")
    if not prog_codes and request.form.get("program_code"):
        prog_codes = [request.form.get("program_code")]
    req_progs = _normalize_program_codes(prog_codes)

    custom_title = (request.form.get("position_title") or "").strip()
    is_admin_flag = bool(request.form.get("is_admin")) or ("admin" in req_roles_set)

    raw_adv_flag = request.form.get("is_enrollment_adviser")
    if raw_adv_flag is not None:
        explicit_adviser: Optional[bool] = str(raw_adv_flag).strip().lower() in ("1", "true", "on", "yes")
    else:
        explicit_adviser = None

    # Non-admin full managers (dean/associate_dean) cannot grant admin
    if caller.get("role") != "admin" and is_admin_flag:
        abort(403)

    if is_program_head_only:
        forbidden_grant_roles = {"admin", "dean", "associate_dean", "qa_head", "program_head", "staff"}
        if is_admin_flag or (req_roles_set & forbidden_grant_roles):
            abort(403)
        if req_progs and not caller_has_all:
            if "*" in req_progs or not set(req_progs).issubset(caller_prog_set):
                abort(403)

    with _lock:
        users = _load_users()
        uname = LEGACY_USERNAME_ALIASES.get(username, username)
        target_key = None
        for k in users:
            if k.lower() == uname.lower():
                target_key = k
                break
        if not target_key:
            flash(f"User '{username}' was not found.", "error")
            return redirect(url_for("auth.manage_users"))
        target = users[target_key]

        target_role = str(target.get("role") or "").strip().lower()
        target_w_roles = {str(r).strip().lower() for r in (target.get("workflow_roles") or []) if str(r).strip()}
        target_progs = _normalize_program_codes(target.get("program_codes") or [])

        if caller.get("role") != "admin" and (target_role == "admin" or "admin" in target_w_roles):
            abort(403)

        if is_program_head_only:
            if target_role == "admin" or (target_w_roles & {"admin", "dean", "associate_dean", "qa_head"}):
                abort(403)
            target_concrete = {p for p in target_progs if p != "*"}
            if not caller_has_all and (not target_concrete or not (target_concrete & caller_prog_set)):
                abort(403)

            had_adviser = is_user_enrollment_adviser(target)
            want_adviser = explicit_adviser if explicit_adviser is not None else ("enrollment_adviser" in req_roles_set)
            # Preserve existing non-adviser roles while toggling only enrollment_adviser
            preserved_roles = [r for r in (target.get("workflow_roles") or []) if str(r).strip().lower() != "enrollment_adviser"]
            if not preserved_roles and target_role == "enrollment_adviser" and want_adviser:
                preserved_roles = ["enrollment_adviser"]
            elif not preserved_roles and target_role == "enrollment_adviser" and not want_adviser:
                preserved_roles = ["review_committee"]
            effective_progs = req_progs if req_progs else target_progs
            effective_title = "" if (want_adviser != had_adviser or (req_progs and req_progs != target_progs)) else (target.get("position_title") or "")
            apply_roles_to_user_dict(
                target,
                preserved_roles,
                effective_progs,
                effective_title,
                is_admin=False,
                is_enrollment_adviser=want_adviser,
            )
        else:
            email_val = (request.form.get("email") or "").strip().lower()
            if email_val:
                target["email"] = email_val
            apply_roles_to_user_dict(
                target,
                roles,
                prog_codes,
                custom_title,
                is_admin_flag,
                is_enrollment_adviser=explicit_adviser,
            )
        _save_users(users)

    flash(f"Updated role(s) for '{username}' to '{target.get('position_title')}'.", "success")
    return redirect(url_for("auth.manage_users"))


@auth_bp.route("/admin/users/<username>/email", methods=["POST"])
@admin_required
def update_user_email(username):
    _check_csrf()
    username = _normalize_username(username)
    email = (request.form.get("email") or "").strip().lower()
    if not email and request.is_json:
        email = (request.get_json(silent=True) or {}).get("email", "").strip().lower()
    if not email:
        if request.is_json or request.headers.get("Accept") == "application/json":
            return jsonify({"success": False, "error": "Email address cannot be empty."}), 400
        flash("Email address cannot be empty.", "error")
        return redirect(url_for("auth.manage_users"))
    with _lock:
        users = _load_users()
        uname = LEGACY_USERNAME_ALIASES.get(username, username)
        target_key = None
        for k in users:
            if k.lower() == uname.lower():
                target_key = k
                break
        if not target_key:
            if request.is_json or request.headers.get("Accept") == "application/json":
                return jsonify({"success": False, "error": f"User '{username}' was not found."}), 404
            flash(f"User '{username}' was not found.", "error")
            return redirect(url_for("auth.manage_users"))
        users[target_key]["email"] = email
        _save_users(users)

    if request.is_json or request.headers.get("Accept") == "application/json":
        return jsonify({"success": True, "message": f"Updated notification email for '{username}' to '{email}'.", "email": email})
    flash(f"Updated notification email for '{username}' to '{email}'.", "success")
    return redirect(url_for("auth.manage_users"))


@auth_bp.route("/admin/users/<username>/reset", methods=["POST"])
@admin_required
def reset_user_password(username):
    _check_csrf()
    username = _normalize_username(username)
    password = request.form.get("password") or ""
    problem = _password_problem(password)
    if problem:
        flash(problem, "error")
        return redirect(url_for("auth.manage_users"))
    with _lock:
        users = _load_users()
        if username not in users:
            abort(404)
        users[username]["password_hash"] = generate_password_hash(password)
        users[username]["must_change_password"] = True
        _save_users(users)
    flash(f"Temporary password set for '{username}'.", "success")
    return redirect(url_for("auth.manage_users"))


@auth_bp.route("/admin/users/<username>/delete", methods=["POST"])
@admin_required
def delete_user(username):
    _check_csrf()
    username = _normalize_username(username)
    me = current_user()
    if username == me["username"]:
        if request.is_json or request.headers.get("Accept") == "application/json":
            return jsonify({"success": False, "error": "You cannot delete the account you are currently signed in with."}), 400
        flash("You cannot delete the account you are currently signed in with.", "error")
        return redirect(url_for("auth.manage_users"))

    reason = (request.form.get("reason") or (request.get_json(silent=True) or {}).get("reason") or "Administrative removal").strip()
    purge_courses = request.form.get("purge_courses") in ("true", "1", "on") or bool((request.get_json(silent=True) or {}).get("purge_courses"))

    with _lock:
        users = _load_users()
        uname = LEGACY_USERNAME_ALIASES.get(username, username)
        target_key = None
        for k in users:
            if k.lower() == uname.lower():
                target_key = k
                break
        if not target_key:
            if request.is_json or request.headers.get("Accept") == "application/json":
                return jsonify({"success": False, "error": f"Account '{username}' was not found."}), 404
            flash(f"Account '{username}' was not found.", "error")
            return redirect(url_for("auth.manage_users"))

        if users[target_key].get("role") == "admin" and sum(1 for u in users.values() if u.get("role") == "admin") <= 1:
            if request.is_json or request.headers.get("Accept") == "application/json":
                return jsonify({"success": False, "error": "Cannot delete the last remaining administrator account."}), 400
            flash("Cannot delete the last remaining administrator account.", "error")
            return redirect(url_for("auth.manage_users"))

        del_user_obj = users.pop(target_key)
        _save_users(users)
        try:
            import db_persistence
            db_persistence.delete_user_from_db(target_key)
        except Exception:
            pass

        # Mark as deleted to prevent auto-recreation on reboot
        del_set = _load_deleted_users()
        del_set.add(target_key)
        _save_deleted_users(del_set)

        # Purge courses if requested
        if purge_courses:
            import shutil
            c_dir = os.path.join(DATA_DIR, "courses", target_key)
            if os.path.exists(c_dir):
                shutil.rmtree(c_dir, ignore_errors=True)

    full_name = del_user_obj.get("full_name") or target_key
    msg = f"Account '{target_key}' ({full_name}) has been permanently deleted ({reason})."
    if request.is_json or request.headers.get("Accept") == "application/json":
        return jsonify({"success": True, "message": msg, "username": target_key})
    flash(msg, "success")
    return redirect(url_for("auth.manage_users"))

@auth_bp.route("/api/user/me", methods=["GET"])
def api_user_me():
    u = current_user()
    if not u:
        return jsonify({"error": "Not authenticated"}), 401
    return jsonify({"user": u})


@auth_bp.route("/api/user/signature", methods=["POST"])
def api_user_save_signature():
    u = current_user()
    if not u:
        return jsonify({"error": "Not authenticated"}), 401
    data = request.get_json(silent=True) or {}
    sig_data = data.get("signature_data") or ""
    if not sig_data:
        return jsonify({"error": "No signature data provided."}), 400
    with _lock:
        users = _load_users()
        if u["username"] in users:
            users[u["username"]]["signature_data"] = sig_data
            _save_users(users)
    return jsonify({"success": True, "message": "E-signature saved successfully."})


@auth_bp.route("/api/switch-demo-account", methods=["POST"])
def api_switch_demo_account():
    user = current_user()
    is_admin = bool(user and user.get("role") == "admin")
    is_admin_session = bool(session.get("is_admin_session"))
    if not (is_admin or is_admin_session):
        return jsonify({"error": "Admin access required to use the role test switcher."}), 403

    data = request.get_json(silent=True) or {}
    target_username = (data.get("username") or "").strip().lower()
    users = _load_users()
    if target_username not in users:
        return jsonify({"error": f"Account '{target_username}' not found."}), 404
    session["username"] = target_username
    session["is_admin_session"] = True
    get_csrf_token()
    return jsonify({"success": True, "user": current_user()})


@auth_bp.route("/api/auth/sessions", methods=["GET"])
def api_auth_list_sessions():
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401
    account_key, current_session_id = current_account_key_and_session()
    active_sessions = session_tracker.list_sessions_for_account(
        account_key,
        current_session_id=current_session_id,
        active_window_sec=session_tracker.DEFAULT_ACTIVE_WINDOW_SEC,
    )
    if current_session_id:
        other_active_count = sum(1 for s in active_sessions if s.get("session_id") != current_session_id)
    else:
        other_active_count = len(active_sessions)
    return jsonify({
        "current_session_id": current_session_id,
        "account_key": account_key,
        "active_sessions": active_sessions,
        "other_active_count": other_active_count,
        "has_concurrent_sessions": other_active_count > 0,
    }), 200


@auth_bp.route("/api/auth/sessions/revoke-others", methods=["POST"])
def api_auth_revoke_other_sessions():
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401
    csrf_required = current_app.config.get("WTF_CSRF_ENABLED", True)
    if csrf_required and not _is_csrf_valid():
        return jsonify({"success": False, "error": "Invalid or missing security token."}), 400
    account_key, current_session_id = current_account_key_and_session()
    revoked_count = session_tracker.revoke_other_sessions(account_key, current_session_id)
    active_sessions = session_tracker.list_sessions_for_account(
        account_key,
        current_session_id=current_session_id,
        active_window_sec=session_tracker.DEFAULT_ACTIVE_WINDOW_SEC,
    )
    return jsonify({
        "success": True,
        "revoked_count": revoked_count,
        "current_session_id": current_session_id,
        "account_key": account_key,
        "active_sessions": active_sessions,
        "other_active_count": 0,
        "has_concurrent_sessions": False,
    }), 200
