"""
Centralized Philippine Standard Time (Asia/Manila, UTC+8) helper utilities.

Ensures every timestamp generated, stored, compared, or exported across Cloud Run
(UTC containers), Cloud Firestore, SQLite, PDFs, and Excel reports uses PST (UTC+8).
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

try:
    from zoneinfo import ZoneInfo

    MANILA_TZ = ZoneInfo("Asia/Manila")
except Exception:
    MANILA_TZ = timezone(timedelta(hours=8), name="PST")

PST_FALLBACK_TZ = timezone(timedelta(hours=8), name="PST")


def now_manila() -> datetime:
    """Return timezone-aware current datetime in Asia/Manila (UTC+8)."""
    try:
        return datetime.now(MANILA_TZ)
    except Exception:
        return datetime.now(PST_FALLBACK_TZ)


def now_iso(timespec: str = "seconds") -> str:
    """Return current Asia/Manila ISO-8601 timestamp string (with +08:00 offset)."""
    return now_manila().isoformat(timespec=timespec)


def now_str(fmt: str = "%Y-%m-%d %I:%M:%S %p") -> str:
    """Format current Asia/Manila time using the requested strftime pattern."""
    return now_manila().strftime(fmt)


def parse_manila_dt(val: Any) -> Optional[datetime]:
    """
    Parse an ISO timestamp string or datetime into a timezone-aware Asia/Manila datetime.
    Naive timestamps without an explicit offset are treated as Asia/Manila so subtraction
    against now_manila() never raises TypeError.
    """
    if isinstance(val, datetime):
        dt = val
    else:
        raw = str(val or "").strip()
        if not raw:
            return None
        try:
            if raw.endswith("Z"):
                raw = raw[:-1] + "+00:00"
            dt = datetime.fromisoformat(raw)
        except Exception:
            return None

    if dt.tzinfo is None:
        return dt.replace(tzinfo=MANILA_TZ)
    return dt.astimezone(MANILA_TZ)


def format_pst(val: Any, fmt: str = "%b %d, %Y %I:%M %p PST") -> str:
    """Format any datetime or ISO string in Philippine Standard Time (Asia/Manila)."""
    dt = parse_manila_dt(val)
    if dt is None:
        return str(val or "").strip()
    return dt.strftime(fmt)
