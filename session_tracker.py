"""
Per-account active session tracker for USeP OBE Studio.

Tracks active login sessions across devices for both Faculty (`faculty:<username>`)
and Student (`student:<student_id>`) accounts using Cloud Firestore (`active_sessions`
collection when `USE_FIREBASE=true`) or local JSON (`data/active_sessions.json` with
a threading lock when `USE_FIREBASE=false`).
"""

import copy
import hashlib
import json
import logging
import os
import threading
from typing import Any, Dict, List, Optional

import config
import time_utils

logger = logging.getLogger(__name__)

DATA_DIR = getattr(config, "DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
DEFAULT_ACTIVE_WINDOW_SEC = 900

_LOCK = threading.RLock()


def _is_firebase_enabled() -> bool:
    env_val = os.environ.get("USE_FIREBASE")
    if env_val is not None and env_val.strip() != "":
        return env_val.strip().lower() in ("true", "1", "yes")
    return bool(getattr(config, "USE_FIREBASE", False))


def _sessions_file_path() -> str:
    return os.path.join(DATA_DIR, "active_sessions.json")


def make_account_key(portal: str, identifier: str) -> str:
    """Build canonical account key (`faculty:<username>` or `student:<student_id>`)."""
    p = (portal or "faculty").strip().lower()
    ident = str(identifier or "").strip()
    if p == "faculty":
        ident = ident.lower()
    return f"{p}:{ident}"


def parse_device_label(ua: str) -> str:
    """Parse a User-Agent header into a concise human-readable device label."""
    raw = str(ua or "").strip()
    if not raw:
        return "Unknown Device"
    low = raw.lower()

    if "edg/" in low or "edga/" in low or "edgios/" in low:
        browser = "Edge"
    elif "opr/" in low or "opera" in low:
        browser = "Opera"
    elif "crios/" in low or ("chrome/" in low and "chromium" not in low):
        browser = "Chrome"
    elif "fxios/" in low or "firefox/" in low:
        browser = "Firefox"
    elif "safari/" in low and "chrome/" not in low and "chromium" not in low:
        browser = "Safari"
    elif "curl/" in low:
        browser = "curl"
    elif "werkzeug" in low or "python" in low:
        browser = "API Client"
    else:
        browser = "Browser"

    if "iphone" in low:
        os_name = "iPhone"
    elif "ipad" in low:
        os_name = "iPad"
    elif "android" in low:
        os_name = "Android"
    elif "windows" in low:
        os_name = "Windows"
    elif "macintosh" in low or "mac os x" in low:
        os_name = "macOS"
    elif "cros" in low:
        os_name = "ChromeOS"
    elif "linux" in low:
        os_name = "Linux"
    else:
        os_name = "Unknown OS"

    if browser == "Browser" and os_name == "Unknown OS":
        return "Web Browser"
    if os_name == "Unknown OS":
        return browser
    return f"{browser} on {os_name}"


def _hash_ua(ua: str) -> str:
    raw = str(ua or "").strip()
    if not raw:
        return ""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _load_json_store() -> Dict[str, Dict[str, Any]]:
    path = _sessions_file_path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_json_store(store: Dict[str, Dict[str, Any]]) -> None:
    path = _sessions_file_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    try:
        os.replace(tmp, path)
    except OSError:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(store, f, indent=2)
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _record_key(account_key: str, session_id: str) -> str:
    return f"{account_key}__{session_id}"


def _prune_stale_from_store(store: Dict[str, Dict[str, Any]], now_ts: int, active_window_sec: int) -> bool:
    if active_window_sec <= 0:
        return False
    stale_keys = []
    for key, rec in store.items():
        if not isinstance(rec, dict):
            stale_keys.append(key)
            continue
        try:
            last_ts = int(rec.get("last_seen_ts") or 0)
        except (TypeError, ValueError):
            last_ts = 0
        if (now_ts - last_ts) > active_window_sec:
            stale_keys.append(key)
    for k in stale_keys:
        store.pop(k, None)
    return bool(stale_keys)


def register_session(
    account_key: str,
    session_id: str,
    portal: str = "faculty",
    username: str = "",
    user_agent: str = "",
    ip_address: str = "",
    auth_provider: str = "password",
    device_label: Optional[str] = None,
) -> Dict[str, Any]:
    """Register a newly established login session for an account."""
    ak = str(account_key or "").strip()
    sid = str(session_id or "").strip()
    if not ak or not sid:
        raise ValueError("account_key and session_id are required")

    now_dt = time_utils.now_manila()
    now_iso = now_dt.isoformat(timespec="seconds")
    now_ts = int(now_dt.timestamp())
    provider = (auth_provider or "password").strip().lower()
    if provider not in ("password", "google"):
        provider = "password"

    record: Dict[str, Any] = {
        "session_id": sid,
        "account_key": ak,
        "portal": (portal or "faculty").strip().lower(),
        "username": str(username or "").strip(),
        "device_label": device_label or parse_device_label(user_agent),
        "user_agent_hash": _hash_ua(user_agent),
        "ip_address": str(ip_address or "").strip(),
        "auth_provider": provider,
        "login_at": now_iso,
        "last_seen_at": now_iso,
        "last_seen_ts": now_ts,
        "revoked": False,
    }

    if _is_firebase_enabled():
        import firebase_persistence
        return firebase_persistence.save_active_session(record)

    with _LOCK:
        store = _load_json_store()
        _prune_stale_from_store(store, now_ts, DEFAULT_ACTIVE_WINDOW_SEC)
        store[_record_key(ak, sid)] = record
        _save_json_store(store)
    return copy.deepcopy(record)


def touch_session(
    account_key: str,
    session_id: str,
    min_interval_sec: int = 30,
) -> bool:
    """Update `last_seen_at` / `last_seen_ts` if at least `min_interval_sec` has elapsed."""
    ak = str(account_key or "").strip()
    sid = str(session_id or "").strip()
    if not ak or not sid:
        return False

    now_dt = time_utils.now_manila()
    now_ts = int(now_dt.timestamp())
    now_iso = now_dt.isoformat(timespec="seconds")

    if _is_firebase_enabled():
        import firebase_persistence
        rec = firebase_persistence.get_active_session(ak, sid)
        if not rec or rec.get("revoked"):
            return False
        try:
            last_ts = int(rec.get("last_seen_ts") or 0)
        except (TypeError, ValueError):
            last_ts = 0
        if (now_ts - last_ts) < max(0, int(min_interval_sec)):
            return False
        rec["last_seen_at"] = now_iso
        rec["last_seen_ts"] = now_ts
        firebase_persistence.save_active_session(rec)
        return True

    with _LOCK:
        store = _load_json_store()
        key = _record_key(ak, sid)
        rec = store.get(key)
        if not isinstance(rec, dict) or rec.get("revoked"):
            return False
        try:
            last_ts = int(rec.get("last_seen_ts") or 0)
        except (TypeError, ValueError):
            last_ts = 0
        if (now_ts - last_ts) < max(0, int(min_interval_sec)):
            return False
        rec["last_seen_at"] = now_iso
        rec["last_seen_ts"] = now_ts
        store[key] = rec
        _save_json_store(store)
        return True


def is_session_revoked(account_key: str, session_id: str) -> bool:
    """Return True if the session exists and has been marked revoked."""
    ak = str(account_key or "").strip()
    sid = str(session_id or "").strip()
    if not ak or not sid:
        return False

    if _is_firebase_enabled():
        import firebase_persistence
        rec = firebase_persistence.get_active_session(ak, sid)
        return bool(rec and rec.get("revoked"))

    with _LOCK:
        store = _load_json_store()
        rec = store.get(_record_key(ak, sid))
        return bool(isinstance(rec, dict) and rec.get("revoked"))


def list_sessions_for_account(
    account_key: str,
    current_session_id: str = "",
    active_window_sec: int = DEFAULT_ACTIVE_WINDOW_SEC,
) -> List[Dict[str, Any]]:
    """
    List active (non-revoked, within `active_window_sec`) sessions for `account_key`.
    Automatically prunes sessions older than `active_window_sec`.
    """
    ak = str(account_key or "").strip()
    curr_sid = str(current_session_id or "").strip()
    if not ak:
        return []

    now_ts = int(time_utils.now_manila().timestamp())
    window = max(1, int(active_window_sec))
    active: List[Dict[str, Any]] = []

    if _is_firebase_enabled():
        import firebase_persistence
        rows = firebase_persistence.list_active_sessions(ak)
        for rec in rows:
            sid = str(rec.get("session_id") or "").strip()
            try:
                last_ts = int(rec.get("last_seen_ts") or 0)
            except (TypeError, ValueError):
                last_ts = 0
            if (now_ts - last_ts) > window:
                if sid:
                    try:
                        firebase_persistence.delete_active_session(ak, sid)
                    except Exception:
                        pass
                continue
            if rec.get("revoked"):
                continue
            item = copy.deepcopy(rec)
            item["is_current"] = bool(curr_sid and sid == curr_sid)
            active.append(item)
    else:
        with _LOCK:
            store = _load_json_store()
            dirty = _prune_stale_from_store(store, now_ts, window)
            if dirty:
                _save_json_store(store)
            for rec in store.values():
                if not isinstance(rec, dict):
                    continue
                if str(rec.get("account_key") or "").strip() != ak:
                    continue
                if rec.get("revoked"):
                    continue
                item = copy.deepcopy(rec)
                item["is_current"] = bool(curr_sid and item.get("session_id") == curr_sid)
                active.append(item)

    active.sort(
        key=lambda r: (1 if r.get("is_current") else 0, int(r.get("last_seen_ts") or 0)),
        reverse=True,
    )
    return active


def revoke_other_sessions(account_key: str, keep_session_id: str) -> int:
    """Revoke all other sessions for `account_key` except `keep_session_id`."""
    ak = str(account_key or "").strip()
    keep = str(keep_session_id or "").strip()
    if not ak:
        return 0

    if _is_firebase_enabled():
        import firebase_persistence
        return firebase_persistence.revoke_other_sessions(ak, keep)

    now_iso = time_utils.now_iso()
    revoked_count = 0
    with _LOCK:
        store = _load_json_store()
        changed = False
        for key, rec in store.items():
            if not isinstance(rec, dict):
                continue
            if str(rec.get("account_key") or "").strip() != ak:
                continue
            if str(rec.get("session_id") or "").strip() != keep and not rec.get("revoked"):
                rec["revoked"] = True
                rec["revoked_at"] = rec.get("revoked_at") or now_iso
                store[key] = rec
                revoked_count += 1
                changed = True
        if changed:
            _save_json_store(store)
    return revoked_count


def revoke_session(account_key: str, session_id: str) -> bool:
    """
    Mark a session record as revoked (`revoked=True`, `revoked_at=now_iso`),
    persisting a revoked tombstone even if the session was not previously found
    so replaying a stale `__session` cookie is always caught by `is_session_revoked`.
    """
    ak = str(account_key or "").strip()
    sid = str(session_id or "").strip()
    if not ak or not sid:
        return False

    now_dt = time_utils.now_manila()
    now_iso = now_dt.isoformat(timespec="seconds")
    now_ts = int(now_dt.timestamp())
    inferred_portal = ak.split(":", 1)[0] if ":" in ak else "faculty"
    inferred_user = ak.split(":", 1)[1] if ":" in ak else ""

    def _build_tombstone(existing: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        rec = copy.deepcopy(existing) if isinstance(existing, dict) else {}
        try:
            existing_ts = int(rec.get("last_seen_ts") or 0)
        except (TypeError, ValueError):
            existing_ts = 0
        rec.update({
            "session_id": sid,
            "account_key": ak,
            "portal": str(rec.get("portal") or inferred_portal).strip().lower(),
            "username": str(rec.get("username") or inferred_user).strip(),
            "last_seen_at": rec.get("last_seen_at") or now_iso,
            "last_seen_ts": max(existing_ts, now_ts),
            "revoked": True,
            "revoked_at": rec.get("revoked_at") or now_iso,
        })
        return rec

    if _is_firebase_enabled():
        import firebase_persistence
        existing = None
        try:
            existing = firebase_persistence.get_active_session(ak, sid)
        except Exception:
            existing = None
        firebase_persistence.save_active_session(_build_tombstone(existing))
        return True

    with _LOCK:
        store = _load_json_store()
        _prune_stale_from_store(store, now_ts, DEFAULT_ACTIVE_WINDOW_SEC)
        key = _record_key(ak, sid)
        store[key] = _build_tombstone(store.get(key))
        _save_json_store(store)
        return True


def remove_session(account_key: str, session_id: str) -> bool:
    """Revoke a session record (leaving a replay-blocking tombstone on logout)."""
    return revoke_session(account_key, session_id)
