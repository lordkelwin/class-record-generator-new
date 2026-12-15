"""
Grade Outcomes & Transmuted Distribution Analytics Engine.

Classifies students across courses using the shared USeP 12-bracket contract:
  Passed (1.00 .. 3.00), Failed (5.00 / UW), Incomplete (INC), Dropped (DRP)
and aggregates College-Wide, Program-Head, or Faculty-Scoped dashboards
reusing `cdio_iga_engine`'s strict 3-tier RBAC helpers.
"""

from typing import Any, Dict, List, Optional

import cdio_iga_engine
import models

TRANSMUTED_BRACKETS: List[str] = [
    "1.00", "1.25", "1.50", "1.75", "2.00",
    "2.25", "2.50", "2.75", "3.00", "5.00",
    "INC", "DRP",
]

_PASSING_BRACKETS = {
    "1.00", "1.25", "1.50", "1.75", "2.00",
    "2.25", "2.50", "2.75", "3.00",
}

BRACKET_GROUP_MAP: Dict[str, str] = {
    **{b: "passed" for b in _PASSING_BRACKETS},
    "5.00": "failed",
    "INC": "incomplete",
    "DRP": "dropped",
}


def _pct(count: int, total: int) -> float:
    return round((count / total) * 100.0, 1) if total > 0 else 0.0


def _resolve_bracket(computed: Dict[str, Any]) -> str:
    """Maps a `compute_student_afg_fields` result to one of the 12 ordered brackets."""
    outcome = computed.get("outcome_category")
    if outcome == "incomplete":
        return "INC"
    if outcome == "dropped":
        return "DRP"
    if outcome == "failed":
        return "5.00"

    raw_tg = str(computed.get("transmuted_grade") or "").strip().upper()
    if raw_tg == "INC":
        return "INC"
    if raw_tg == "DRP":
        return "DRP"
    if raw_tg in ("UW", "5", "5.0", "5.00"):
        return "5.00"
    try:
        formatted = f"{float(raw_tg):.2f}"
        if formatted in _PASSING_BRACKETS:
            return formatted
    except (TypeError, ValueError):
        pass
    return "3.00" if computed.get("passed") else "5.00"


def _build_distribution(bracket_counts: Dict[str, int], total_students: int) -> List[Dict[str, Any]]:
    return [
        {
            "bracket": bracket,
            "count": int(bracket_counts.get(bracket, 0)),
            "pct": _pct(int(bracket_counts.get(bracket, 0)), total_students),
            "group": BRACKET_GROUP_MAP[bracket],
        }
        for bracket in TRANSMUTED_BRACKETS
    ]


def _extract_course_program_code(doc: Dict[str, Any]) -> str:
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    raw_progs = meta.get("programs") or meta.get("program_code") or doc.get("program_code") or "EE"
    if isinstance(raw_progs, list):
        first_prog = next((str(p).strip() for p in raw_progs if str(p).strip()), "EE")
    else:
        first_prog = str(raw_progs).split(",")[0].strip() or "EE"
    return cdio_iga_engine.normalize_program_bs(first_prog)


def summarize_course_grade_outcomes(doc: Dict[str, Any]) -> Dict[str, Any]:
    """
    Summarizes student grade outcomes (Passed, Failed, Dropped, Incomplete)
    and 12-bracket transmuted distribution for a single course document.
    Always recomputes via `models.compute_student_afg_fields()` so courses
    without cached `afg_rounded` are classified accurately.
    """
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    categories = bp.get("categories") or []
    students = [st for st in (bp.get("students") or []) if isinstance(st, dict)]

    passing_pct = float(meta.get("passing_percentage") or 75.0)
    ttable = models.build_transmutation_table(passing_pct)

    cid = str(doc.get("id") or doc.get("course_id") or "")
    course_code = str(doc.get("course_code") or meta.get("course_code") or "").strip()
    course_title = str(doc.get("course_title") or meta.get("course_title") or "").strip()
    section = str(doc.get("section") or meta.get("section") or "").strip()
    semester_ay = str(doc.get("semester_ay") or meta.get("semester_ay") or "").strip()
    instructor = str(
        meta.get("faculty_name")
        or doc.get("faculty_name")
        or doc.get("instructor")
        or doc.get("owner")
        or ""
    ).strip()

    bracket_counts: Dict[str, int] = {b: 0 for b in TRANSMUTED_BRACKETS}
    students_by_bracket: Dict[str, List[Dict[str, Any]]] = {b: [] for b in TRANSMUTED_BRACKETS}
    outcome_counts: Dict[str, int] = {
        "passed": 0,
        "failed": 0,
        "dropped": 0,
        "incomplete": 0,
    }

    for st in students:
        computed = models.compute_student_afg_fields(st, categories, meta, ttable=ttable)
        bracket = _resolve_bracket(computed)
        group = BRACKET_GROUP_MAP[bracket]
        bracket_counts[bracket] += 1
        outcome_counts[group] += 1
        remark = (
            "Passed"
            if group == "passed"
            else ("Failed" if group == "failed" else ("Incomplete" if group == "incomplete" else "Dropped"))
        )
        students_by_bracket[bracket].append({
            "student_id": str(st.get("student_id") or "").strip(),
            "name": str(st.get("name") or st.get("full_name") or "").strip(),
            "course_id": cid,
            "course_code": course_code,
            "course_title": course_title,
            "section": section,
            "afg": computed.get("afg"),
            "afg_rounded": computed.get("afg_rounded"),
            "transmuted_grade": bracket,
            "remark": remark,
            "outcome_category": group,
        })

    for b in TRANSMUTED_BRACKETS:
        students_by_bracket[b].sort(
            key=lambda s: (str(s.get("name") or "").lower(), str(s.get("student_id") or ""))
        )

    total = len(students)

    return {
        "course_id": cid,
        "course_code": course_code,
        "course_title": course_title,
        "section": section,
        "program_code": _extract_course_program_code(doc),
        "semester_ay": semester_ay,
        "instructor": instructor,
        "total_students": total,
        "passed": {"count": outcome_counts["passed"], "pct": _pct(outcome_counts["passed"], total)},
        "failed": {"count": outcome_counts["failed"], "pct": _pct(outcome_counts["failed"], total)},
        "dropped": {"count": outcome_counts["dropped"], "pct": _pct(outcome_counts["dropped"], total)},
        "incomplete": {"count": outcome_counts["incomplete"], "pct": _pct(outcome_counts["incomplete"], total)},
        "distribution": _build_distribution(bracket_counts, total),
        "bracket_counts": dict(bracket_counts),
        "students_by_bracket": students_by_bracket,
    }


def build_grade_outcomes_dashboard(
    user: Optional[Dict[str, Any]],
    program_filter: str = "ALL",
    course_filter: str = "ALL",
) -> Dict[str, Any]:
    """
    Aggregates College-Wide, Program-Head, or Faculty-Scoped Grade Outcome
    and 12-Bracket Transmuted Grade Distribution metrics.
    """
    scope = cdio_iga_engine.get_iga_cdio_dashboard_scope(user, requested_program=program_filter)
    scoped_docs = cdio_iga_engine._collect_dashboard_courses(user or {}, scope)

    # Sort deterministically for stable dropdowns & breakdowns
    scoped_docs = sorted(
        scoped_docs,
        key=lambda d: (
            str(d.get("course_code") or ((d.get("blueprint") or {}).get("metadata") or {}).get("course_code") or ""),
            str(d.get("section") or ((d.get("blueprint") or {}).get("metadata") or {}).get("section") or ""),
            str(d.get("id") or ""),
        ),
    )

    available_courses: List[Dict[str, Any]] = []
    for doc in scoped_docs:
        bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
        meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
        cid = str(doc.get("id") or doc.get("course_id") or "")
        c_code = str(doc.get("course_code") or meta.get("course_code") or "").strip()
        c_title = str(doc.get("course_title") or meta.get("course_title") or "").strip()
        c_sec = str(doc.get("section") or meta.get("section") or "").strip()
        n_students = len([st for st in (bp.get("students") or []) if isinstance(st, dict)])
        label = f"{c_code} ({c_sec}) — {c_title}" if c_sec else f"{c_code} — {c_title}"
        available_courses.append({
            "id": cid,
            "course_id": cid,
            "course_code": c_code,
            "course_title": c_title,
            "section": c_sec,
            "program_code": _extract_course_program_code(doc),
            "semester_ay": str(doc.get("semester_ay") or meta.get("semester_ay") or "").strip(),
            "student_count": n_students,
            "label": label.strip(" —"),
        })

    raw_course_flt = str(course_filter or "ALL").strip()
    is_all_courses = not raw_course_flt or raw_course_flt.upper() == "ALL"
    selected_course_id = "ALL" if is_all_courses else raw_course_flt
    target_docs = scoped_docs if is_all_courses else [
        d for d in scoped_docs if str(d.get("id") or d.get("course_id") or "") == raw_course_flt
    ]

    agg_brackets: Dict[str, int] = {b: 0 for b in TRANSMUTED_BRACKETS}
    agg_students_by_bracket: Dict[str, List[Dict[str, Any]]] = {b: [] for b in TRANSMUTED_BRACKETS}
    agg_outcomes: Dict[str, int] = {
        "passed": 0,
        "failed": 0,
        "dropped": 0,
        "incomplete": 0,
    }
    total_students = 0
    courses_breakdown: List[Dict[str, Any]] = []

    for doc in target_docs:
        csum = summarize_course_grade_outcomes(doc)
        courses_breakdown.append(csum)
        total_students += csum["total_students"]
        for key in ("passed", "failed", "dropped", "incomplete"):
            agg_outcomes[key] += csum[key]["count"]
        csum_roster = csum.get("students_by_bracket") or {}
        for b in TRANSMUTED_BRACKETS:
            agg_brackets[b] += csum["bracket_counts"].get(b, 0)
            agg_students_by_bracket[b].extend(csum_roster.get(b) or [])

    for b in TRANSMUTED_BRACKETS:
        agg_students_by_bracket[b].sort(
            key=lambda s: (
                str(s.get("course_code") or ""),
                str(s.get("section") or ""),
                str(s.get("name") or "").lower(),
                str(s.get("student_id") or ""),
            )
        )

    public_scope = {k: v for k, v in scope.items() if k != "allowed_programs_canon"}

    return {
        "success": True,
        "scope": public_scope,
        "filters": {
            "program": public_scope.get("selected_program") or "ALL",
            "course_id": selected_course_id,
        },
        "available_programs": scope.get("available_programs") or [],
        "available_courses": available_courses,
        "summary": {
            "total_students": total_students,
            "courses_count": len(courses_breakdown),
            "passed": {"count": agg_outcomes["passed"], "pct": _pct(agg_outcomes["passed"], total_students)},
            "failed": {"count": agg_outcomes["failed"], "pct": _pct(agg_outcomes["failed"], total_students)},
            "dropped": {"count": agg_outcomes["dropped"], "pct": _pct(agg_outcomes["dropped"], total_students)},
            "incomplete": {"count": agg_outcomes["incomplete"], "pct": _pct(agg_outcomes["incomplete"], total_students)},
        },
        "distribution": _build_distribution(agg_brackets, total_students),
        "students_by_bracket": agg_students_by_bracket,
        "courses_breakdown": courses_breakdown,
    }
