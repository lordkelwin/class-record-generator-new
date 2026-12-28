"""
Constraint-Aware Plan of Study & Graduation Roadmap Engine.

Generates personalized, semester-by-semester study plans across all engineering
programs grounded dynamically in `curriculum_flowchart.build_curriculum_graph` and
`curriculum_flowchart.resolve_course_code` (zero hardcoded unit caps).

Enforces all 5 academic policy constraints:
  1. 6-Year Maximum Residency Limit (flags overflow + computes bottleneck_chain)
  2. Off-Semester & Off-Cycle Unit Cap (<= 6.0 units, petition-tagged)
  3. Year-Level & Academic Standing Determination (Regular vs. Irregular per term)
  4. Final-Semester Overload Exception (up to 29.0 units ONLY when all remaining
     courses are eligible in that final graduating term; never in non-final terms)
  5. Regular Semester Prescribed Unit Cap (sourced dynamically per program & year)
"""

import copy
import logging
import os
import re
import statistics
import json
from typing import Any, Dict, List, Optional, Set, Tuple

import requests

import academic_db
import curriculum_flowchart

logger = logging.getLogger(__name__)

YEAR_NUM_TO_LABEL = {
    1: "First Year",
    2: "Second Year",
    3: "Third Year",
    4: "Fourth Year",
}

YEAR_LABEL_TO_NUM = {v: k for k, v in YEAR_NUM_TO_LABEL.items()}

SEMESTER_ORDER = {
    "1st Semester": 0,
    "2nd Semester": 1,
    "Midyear Term": 2,
}

UNASSIGNED_TERM_KEY = "UNASSIGNED"
UNASSIGNED_TERM_LABEL = "Unassigned / Other"
UNASSIGNED_YEAR_NUM = 99

SEMESTER_CODE_SUFFIX = {
    "1st Semester": "S1",
    "2nd Semester": "S2",
    "Midyear Term": "Mid",
}

PROGRAM_CODE_ALIASES = {
    "EE": "BSEE",
    "BSEE": "BSEE",
    "CE": "BSCE",
    "BSCE": "BSCE",
    "ECE": "BSECE",
    "BSECE": "BSECE",
    "ME": "BSME",
    "BSME": "BSME",
    "SE": "BSSE",
    "BSSE": "BSSE",
    "ABE": "BSABE",
    "BSABE": "BSABE",
    "GEOL": "BSGeo",
    "BSGEOL": "BSGeo",
    "GEO": "BSGeo",
    "BSGEO": "BSGeo",
    "GE": "BSGE",
    "BSGE": "BSGE",
    "MINE": "BSMinE",
    "BSMINE": "BSMinE",
}


def _canonical_program_code(program_code: Optional[str]) -> str:
    raw = str(program_code or "BSEE").strip()
    if not raw:
        return "BSEE"
    upper = raw.upper()
    if upper in PROGRAM_CODE_ALIASES:
        return PROGRAM_CODE_ALIASES[upper]
    return upper


def _normalize_semester_label(sem: Optional[str]) -> str:
    s = str(sem or "1st Semester").strip().lower()
    if not s or "1" in s or "first" in s:
        if "2" not in s and "mid" not in s and "sum" not in s:
            return "1st Semester"
    if "mid" in s or "sum" in s or "off" in s or "3" in s:
        return "Midyear Term"
    if "2" in s or "second" in s:
        return "2nd Semester"
    return "1st Semester"


def _year_ordinal(year_num: int) -> str:
    if year_num == 1:
        return "1st Year"
    if year_num == 2:
        return "2nd Year"
    if year_num == 3:
        return "3rd Year"
    if year_num == 4:
        return "4th Year"
    return f"{year_num}th Year"


def _term_key(year_num: int, sem_label: str) -> str:
    return f"Y{year_num}{SEMESTER_CODE_SUFFIX.get(sem_label, 'S1')}"


def _term_label(year_num: int, sem_label: str) -> str:
    return f"Year {year_num} · {sem_label}"


def _chrono_rank(year_num: int, sem_label: str) -> Tuple[int, int]:
    return (int(year_num), SEMESTER_ORDER.get(sem_label, 0))


def _strict_year_num(val: Any) -> Optional[int]:
    """Returns integer year 1..10 if valid, else None."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        n = int(val)
        if float(val) == float(n) and 1 <= n <= 10:
            return n
        return None
    s = str(val).strip()
    if not s:
        return None
    if s in YEAR_LABEL_TO_NUM:
        return YEAR_LABEL_TO_NUM[s]
    m = re.match(r"^(?:year\s*)?(\d+)(?:st|nd|rd|th)?(?:\s*year)?$", s, re.I)
    if m:
        n = int(m.group(1))
        if 1 <= n <= 10:
            return n
    return None


def _strict_semester_label(sem: Optional[str]) -> Optional[str]:
    """Returns canonical semester label when recognized, else None."""
    if sem is None:
        return None
    s = str(sem).strip().lower()
    if not s or s in ("other", "unassigned", "unassigned / other", "none", "n/a", "unknown"):
        return None
    if "mid" in s or "sum" in s or "off" in s or re.search(r"\b3(?:rd)?\b", s):
        return "Midyear Term"
    if ("2" in s or "second" in s) and "1st" not in s and "first" not in s:
        return "2nd Semester"
    if "1" in s or "first" in s:
        return "1st Semester"
    return None


def _term_sort_key(year_num: Any, semester: Optional[str], key: str = "") -> Tuple[int, int, str]:
    """
    Chronological sort key `(int_year, sem_ord, str(key))`.
    `UNASSIGNED_YEAR_NUM` (99) always sorts last; `"Other"` / unrecognized semesters sort as `99`.
    """
    k_str = str(key or "")
    if k_str == UNASSIGNED_TERM_KEY:
        return (UNASSIGNED_YEAR_NUM, 99, k_str)
    yr_int = _strict_year_num(year_num)
    if yr_int is None:
        return (UNASSIGNED_YEAR_NUM, 99, k_str)
    strict_sem = _strict_semester_label(semester)
    sem_ord = SEMESTER_ORDER.get(_normalize_semester_label(strict_sem), 99) if strict_sem else 99
    return (yr_int, sem_ord, k_str)


def _safe_float_units(course: Dict[str, Any]) -> float:
    raw = course.get("units_numeric")
    if raw is None:
        raw = course.get("units")
    if raw is None:
        raw = course.get("credit_units")
    if raw is None:
        return 0.0
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return round(float(raw), 1)
    m = re.search(r"(\d+(?:\.\d+)?)", str(raw))
    return round(float(m.group(1)), 1) if m else 0.0


def group_courses_by_term(courses: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Dynamically groups any list of course dicts by prescribed `(year_level / year_num, semester)`.
    Orders strictly chronologically (`1st Year — 1st Semester`, `1st Year — 2nd Semester`,
    `1st Year — Midyear Term`, `2nd Year — 1st Semester`, ...) and routes any course lacking
    valid year/semester metadata into `"Unassigned / Other"` instead of dropping it.
    """
    buckets: Dict[str, Dict[str, Any]] = {}

    for raw_c in (courses or []):
        if isinstance(raw_c, str):
            code = raw_c.strip()
            if not code:
                continue
            c: Dict[str, Any] = {"code": code}
        elif isinstance(raw_c, dict):
            c = raw_c
        else:
            continue

        yr_raw = c.get("year_num")
        if yr_raw is None:
            yr_raw = c.get("year_number")
        if yr_raw is None:
            yr_raw = c.get("year_level")
        if yr_raw is None:
            yr_raw = c.get("year")
        yr_valid = _strict_year_num(yr_raw)
        sem_valid = _strict_semester_label(c.get("semester") or c.get("sem_label"))

        if yr_valid is None or sem_valid is None or str(c.get("term_key") or "") == UNASSIGNED_TERM_KEY:
            b_key = UNASSIGNED_TERM_KEY
            b_label = UNASSIGNED_TERM_LABEL
            b_yr = UNASSIGNED_YEAR_NUM
            b_sem = "Other"
        else:
            b_key = _term_key(yr_valid, sem_valid)
            b_label = f"{_year_ordinal(yr_valid)} \u2014 {sem_valid}"
            b_yr = yr_valid
            b_sem = sem_valid

        if b_key not in buckets:
            buckets[b_key] = {
                "key": b_key,
                "label": b_label,
                "year_num": b_yr,
                "semester": b_sem,
                "courses": [],
                "total_count": 0,
                "completed_count": 0,
                "failed_count": 0,
                "remaining_count": 0,
                "total_units": 0.0,
            }

        bucket = buckets[b_key]
        status_raw = str(c.get("status") or "").strip().lower()
        is_failed = bool(c.get("is_failed")) or status_raw == "failed"
        is_completed = (bool(c.get("is_completed")) or status_raw in ("completed", "passed")) and not is_failed
        units = _safe_float_units(c)

        item = dict(c)
        item.setdefault("year_num", b_yr)
        item.setdefault("semester", b_sem)
        item.setdefault("term_key", b_key)
        item.setdefault("term_label", b_label)

        bucket["courses"].append(item)
        bucket["total_count"] += 1
        bucket["total_units"] = round(bucket["total_units"] + units, 1)
        if is_failed:
            bucket["failed_count"] += 1
        elif is_completed:
            bucket["completed_count"] += 1
        else:
            bucket["remaining_count"] += 1

    ordered = list(buckets.values())
    ordered.sort(key=lambda b: _term_sort_key(b["year_num"], b["semester"], b["key"]))
    return ordered


def _load_normalized_graph(program_code: str = "BSEE") -> Dict[str, Any]:
    """
    Loads curriculum graph via `curriculum_flowchart.build_curriculum_graph` and
    normalizes a copy so programs stored without semester metadata in `academic_db`
    still expose realistic `1st Semester` / `2nd Semester` / `Midyear Term` buckets.
    """
    prog = _canonical_program_code(program_code)
    graph = curriculum_flowchart.build_curriculum_graph(prog)
    if not graph.get("courses_by_code") and prog != "BSEE":
        # Try matching against academic_db program list case-insensitively
        for p in academic_db.get_all_programs():
            p_code = (p.get("code") or "").strip()
            if p_code.upper() == prog.upper():
                graph = curriculum_flowchart.build_curriculum_graph(p_code)
                break

    if not graph.get("courses_by_code"):
        raise ValueError(f"Curriculum data not found for program '{program_code}'.")

    # Deep copy mutable collections so cached BSEE flowchart data is never mutated
    graph_copy = copy.deepcopy(graph)
    terms = graph_copy.get("terms", []) or []
    has_second_sem = any(
        t.get("semester") == "2nd Semester" and int(t.get("course_count") or len(t.get("courses") or [])) > 0
        for t in terms
    )

    if not has_second_sem:
        _partition_semesterless_graph(graph_copy)

    # Ensure every course carries consistent numeric year_num and semester
    for c in graph_copy["courses_by_code"].values():
        if not c.get("year_num"):
            c["year_num"] = YEAR_LABEL_TO_NUM.get(c.get("year_level", "First Year"), 1)
        if not c.get("semester"):
            c["semester"] = "1st Semester"
        if not c.get("term_key"):
            c["term_key"] = _term_key(int(c["year_num"]), c["semester"])
        if not c.get("term_label"):
            c["term_label"] = _term_label(int(c["year_num"]), c["semester"])

    return graph_copy


def _partition_semesterless_graph(graph: Dict[str, Any]) -> None:
    """
    Partitions courses in a semester-less academic_db graph into 1st Semester,
    2nd Semester, and Midyear Term within each prescribed year_level while
    preserving same-year prerequisite/co-requisite topological order and year totals.
    """
    courses_by_code = graph["courses_by_code"]
    prereq_map = graph["prereq_map"]
    postreq_map = graph["postreq_map"]
    req_coreq_map = graph["req_coreq_map"]
    dep_coreq_map = graph["dep_coreq_map"]

    assigned_sem: Dict[str, str] = {}

    for yr in (1, 2, 3, 4):
        yr_courses = [
            c for c in courses_by_code.values()
            if YEAR_LABEL_TO_NUM.get(c.get("year_level", ""), int(c.get("year_num") or 1)) == yr
        ]
        if not yr_courses:
            continue
        yr_codes = {c["code"] for c in yr_courses}
        midyear_units = 0.0

        # Step 1: Initial placement from course code numbering convention
        unassigned: List[Dict[str, Any]] = []
        for c in sorted(yr_courses, key=lambda x: x["code"]):
            code = c["code"]
            m = re.search(r"(\d)(\d)\d", code)
            sem_digit = m.group(2) if m else ""
            u = float(c.get("units_numeric") or 0.0)
            if sem_digit == "3" and midyear_units + u <= 6.0:
                assigned_sem[code] = "Midyear Term"
                midyear_units += u
            elif sem_digit == "2":
                assigned_sem[code] = "2nd Semester"
            elif sem_digit == "1":
                assigned_sem[code] = "1st Semester"
            else:
                unassigned.append(c)

        # Assign initially unassigned items to balance 1st vs 2nd sem
        u_s1 = sum(float(c.get("units_numeric") or 0.0) for c in yr_courses if assigned_sem.get(c["code"]) == "1st Semester")
        u_s2 = sum(float(c.get("units_numeric") or 0.0) for c in yr_courses if assigned_sem.get(c["code"]) == "2nd Semester")
        for c in unassigned:
            if u_s1 <= u_s2:
                assigned_sem[c["code"]] = "1st Semester"
                u_s1 += float(c.get("units_numeric") or 0.0)
            else:
                assigned_sem[c["code"]] = "2nd Semester"
                u_s2 += float(c.get("units_numeric") or 0.0)

        # Step 2: Topological pass for same-year prerequisites & required corequisites
        for _ in range(10):
            changed = False
            for c in yr_courses:
                code = c["code"]
                for p in prereq_map.get(code, []):
                    if p not in yr_codes:
                        continue
                    p_ord = SEMESTER_ORDER[assigned_sem[p]]
                    c_ord = SEMESTER_ORDER[assigned_sem[code]]
                    if c_ord <= p_ord:
                        if p_ord == 0:
                            assigned_sem[code] = "2nd Semester"
                            changed = True
                        elif p_ord == 1:
                            u = float(c.get("units_numeric") or 0.0)
                            if midyear_units + u <= 6.0:
                                assigned_sem[code] = "Midyear Term"
                                midyear_units += u
                                changed = True
                            elif assigned_sem[p] == "2nd Semester":
                                # Move p back to 1st sem if p has no same-year prereqs
                                if not any(pp in yr_codes for pp in prereq_map.get(p, [])):
                                    assigned_sem[p] = "1st Semester"
                                    changed = True
                for rco in req_coreq_map.get(code, []):
                    if rco not in yr_codes:
                        continue
                    if SEMESTER_ORDER[assigned_sem[code]] < SEMESTER_ORDER[assigned_sem[rco]]:
                        assigned_sem[code] = assigned_sem[rco]
                        changed = True
            if not changed:
                break

        # Step 3: Balance overly skewed 1st vs 2nd sem by shifting unconstrained GE/elective courses
        def _sem_units(sem_lbl: str) -> float:
            return sum(float(c.get("units_numeric") or 0.0) for c in yr_courses if assigned_sem[c["code"]] == sem_lbl)

        for _ in range(len(yr_courses)):
            u1, u2 = _sem_units("1st Semester"), _sem_units("2nd Semester")
            if u1 - u2 <= 6.0:
                break
            movable = [
                c for c in yr_courses
                if assigned_sem[c["code"]] == "1st Semester"
                and not any(po in yr_codes for po in postreq_map.get(c["code"], []))
                and not any(dc in yr_codes for dc in dep_coreq_map.get(c["code"], []))
                and not any(pr in yr_codes for pr in prereq_map.get(c["code"], []))
                and not any(rc in yr_codes for rc in req_coreq_map.get(c["code"], []))
            ]
            # Prefer moving GE / Elective courses first so core 111 subjects stay in 1st sem
            movable.sort(key=lambda x: (0 if re.match(r"^(GE|FREE|EGE|NSTP)", x["code"], re.I) else 1, -float(x.get("units_numeric") or 0.0), x["code"]))
            if not movable:
                break
            pick = movable[0]
            assigned_sem[pick["code"]] = "2nd Semester"

    # Rebuild terms & update graph indices cleanly
    new_terms: List[Dict[str, Any]] = []
    for yr in (1, 2, 3, 4):
        yr_lbl = YEAR_NUM_TO_LABEL[yr]
        for sem_lbl in ("1st Semester", "2nd Semester", "Midyear Term"):
            matching = [
                c for c in courses_by_code.values()
                if YEAR_LABEL_TO_NUM.get(c.get("year_level", ""), int(c.get("year_num") or 1)) == yr
                and assigned_sem.get(c["code"], "1st Semester") == sem_lbl
            ]
            matching.sort(key=lambda x: x["code"])
            if not matching and sem_lbl == "Midyear Term":
                continue
            t_key = _term_key(yr, sem_lbl)
            t_lbl = _term_label(yr, sem_lbl)
            t_units = round(sum(float(c.get("units_numeric") or 0.0) for c in matching), 1)
            for c in matching:
                c["year_num"] = yr
                c["semester"] = sem_lbl
                c["term_key"] = t_key
                c["term_label"] = t_lbl
            new_terms.append({
                "key": t_key,
                "year": yr_lbl,
                "year_num": yr,
                "semester": sem_lbl,
                "label": t_lbl,
                "course_count": len(matching),
                "total_units": t_units,
                "courses": matching,
            })

    graph["terms"] = new_terms
    graph["flowchart"]["terms"] = new_terms
    graph["term_rank_by_key"] = {t["key"]: idx for idx, t in enumerate(new_terms)}
    graph["course_term_rank"] = {
        c["code"]: graph["term_rank_by_key"].get(c.get("term_key", ""), 999)
        for c in courses_by_code.values()
    }


def compute_prescribed_unit_caps(
    graph: Dict[str, Any],
    max_years: int = 10,
) -> Dict[Tuple[int, str], float]:
    """
    Computes exact prescribed unit caps per `(year_num, sem_label)` directly from the
    active curriculum graph.

    For extended residency years (`year_num > 4`), derives the regular semester cap
    from the matching Year 4 regular semester prescribed units (or the median non-zero
    regular semester prescribed load when Year 4's matching semester is a reduced
    capstone/practicum term) — strictly non-overload.
    """
    caps: Dict[Tuple[int, str], float] = {}
    terms = graph.get("terms", []) or []

    for yr in range(1, 5):
        for sem in ("1st Semester", "2nd Semester", "Midyear Term"):
            caps[(yr, sem)] = 0.0

    for t in terms:
        yr = int(t.get("year_num") or YEAR_LABEL_TO_NUM.get(t.get("year", ""), 1))
        sem = _normalize_semester_label(t.get("semester"))
        t_units = float(t.get("total_units") or 0.0)
        if t_units == 0.0 and t.get("courses"):
            t_units = sum(float(c.get("units_numeric") or 0.0) for c in t["courses"])
        caps[(yr, sem)] = round(t_units, 1)

    non_zero_regular = [
        v for (yr, sem), v in caps.items()
        if yr <= 4 and sem in ("1st Semester", "2nd Semester") and v > 0.0
    ]
    median_regular = round(float(statistics.median(non_zero_regular)), 1) if non_zero_regular else 24.0
    non_zero_midyear = [
        v for (yr, sem), v in caps.items()
        if yr <= 4 and sem == "Midyear Term" and v > 0.0
    ]
    default_midyear = min(6.0, round(float(statistics.median(non_zero_midyear)), 1)) if non_zero_midyear else 6.0

    for yr in range(5, max(5, max_years + 1)):
        for sem in ("1st Semester", "2nd Semester"):
            y4_match = caps.get((4, sem), 0.0)
            # If Year 4 matching sem is a full load (>= 15u), mirror it; otherwise use curriculum median
            caps[(yr, sem)] = y4_match if y4_match >= 15.0 else median_regular
        caps[(yr, "Midyear Term")] = default_midyear

    return caps


def evaluate_standing(
    passed_codes: List[str],
    failed_codes: List[str],
    current_year_num: int,
    current_sem: str,
    graph: Dict[str, Any],
    thresholds: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Evaluates student year level, cumulative earned units, graduating indicator,
    and academic standing (`Regular` vs. `Irregular`) against the active curriculum.
    """
    courses_by_code = graph.get("courses_by_code", {}) or {}
    if thresholds is None:
        thresholds = ((graph.get("flowchart") or {}).get("stats") or {}).get("year_unit_thresholds", {}) or {}

    failed_set: Set[str] = set()
    for fc in (failed_codes or []):
        canon = curriculum_flowchart.resolve_course_code(fc, graph)
        if canon:
            failed_set.add(canon)

    passed_set: Set[str] = set()
    for pc in (passed_codes or []):
        canon = curriculum_flowchart.resolve_course_code(pc, graph)
        if canon and canon not in failed_set:
            passed_set.add(canon)

    earned_units = round(
        sum(float(courses_by_code[c].get("units_numeric") or 0.0) for c in passed_set if c in courses_by_code),
        1,
    )

    y2_min = float(thresholds.get("2nd_year_min_units", 0.0) or 0.0)
    y3_min = float(thresholds.get("3rd_year_min_units", 0.0) or 0.0)
    y4_min = float(thresholds.get("4th_year_min_units", 0.0) or 0.0)
    grad_min = float(thresholds.get("graduating_min_units", y4_min) or y4_min)
    total_units = float(thresholds.get("total_program_units", 0.0) or 0.0)
    if total_units <= 0.0:
        total_units = round(sum(float(c.get("units_numeric") or 0.0) for c in courses_by_code.values()), 1)

    if y4_min > 0 and earned_units >= y4_min:
        year_level_num = 4
    elif y3_min > 0 and earned_units >= y3_min:
        year_level_num = 3
    elif y2_min > 0 and earned_units >= y2_min:
        year_level_num = 2
    else:
        year_level_num = 1

    is_graduating = bool((grad_min > 0 and earned_units >= grad_min) or (total_units > 0 and earned_units >= total_units))
    year_level_label = _year_ordinal(year_level_num)
    year_standing_display = f"{year_level_label} (Graduating Standing)" if is_graduating else f"{year_level_label} Standing"

    sem_norm = _normalize_semester_label(current_sem)
    curr_rank = _chrono_rank(int(current_year_num), sem_norm)

    prior_missing: List[str] = []
    for c in sorted(courses_by_code.values(), key=lambda x: (_chrono_rank(int(x.get("year_num") or 1), x.get("semester") or "1st Semester"), x["code"])):
        c_rank = _chrono_rank(int(c.get("year_num") or 1), c.get("semester") or "1st Semester")
        if c_rank < curr_rank and c["code"] not in passed_set:
            prior_missing.append(c["code"])

    if len(failed_set) == 0 and len(prior_missing) == 0:
        standing = "Regular"
        standing_reason = "Zero failed courses and all prior prescribed curriculum courses are completed."
    else:
        standing = "Irregular"
        reasons: List[str] = []
        if failed_set:
            failed_sorted = sorted(failed_set)
            reasons.append(f"{len(failed_sorted)} failed/retake subject(s): {', '.join(failed_sorted[:5])}" + ("..." if len(failed_sorted) > 5 else ""))
        if prior_missing:
            reasons.append(f"{len(prior_missing)} uncompleted prior prescribed course(s): {', '.join(prior_missing[:5])}" + ("..." if len(prior_missing) > 5 else ""))
        standing_reason = "; ".join(reasons)

    remaining_units = max(0.0, round(total_units - earned_units, 1))
    completion_pct = round(min(100.0, (earned_units / total_units) * 100.0), 1) if total_units > 0 else 100.0

    return {
        "earned_units": earned_units,
        "remaining_units": remaining_units,
        "total_program_units": round(total_units, 1),
        "completion_pct": completion_pct,
        "year_level_num": year_level_num,
        "year_level_label": year_level_label,
        "is_graduating": is_graduating,
        "graduating_standing": is_graduating,
        "year_standing_display": year_standing_display,
        "standing": standing,
        "standing_reason": standing_reason,
        "failed_count": len(failed_set),
        "prior_missing_count": len(prior_missing),
        "prior_missing_courses": prior_missing,
    }


def _priority_badge_for_unlocks(unlocks_count: int) -> str:
    """Formats a human-readable prerequisite-unlock priority badge."""
    n = int(unlocks_count or 0)
    if n <= 0:
        return ""
    if n == 1:
        return "Unlocks 1 course"
    return f"Unlocks {n} courses"


def _compute_dag_metrics_map(
    graph: Dict[str, Any],
    active_subset: Optional[Set[str]] = None,
    full_unlocks: Optional[Dict[str, int]] = None,
) -> Dict[str, Dict[str, int]]:
    """
    Computes per-course prerequisite DAG metrics. When `active_subset` is provided,
    `remaining_unlocks_count` and `critical_chain_depth` are computed dynamically
    over the uncompleted courses currently in `active_subset`, while `unlocks_count`
    and `direct_dependents_count` reflect the full prerequisite DAG.
    """
    courses_by_code = graph["courses_by_code"]
    postreq_map = graph["postreq_map"]
    dep_coreq_map = graph["dep_coreq_map"]

    def _compute_full_reach() -> Dict[str, int]:
        memo_down: Dict[str, Set[str]] = {}

        def dfs_down(node: str, visiting: Set[str]) -> Set[str]:
            if node in memo_down:
                return memo_down[node]
            reach: Set[str] = set()
            for nxt in postreq_map.get(node, []) + dep_coreq_map.get(node, []):
                if nxt not in visiting:
                    reach.add(nxt)
                    reach |= dfs_down(nxt, visiting | {nxt})
            memo_down[node] = reach
            return reach

        return {code: len(dfs_down(code, {code})) for code in courses_by_code}

    unlocks_full = full_unlocks if full_unlocks is not None else _compute_full_reach()
    pool: Set[str] = set(active_subset) if active_subset is not None else set(courses_by_code.keys())

    memo_rem_depth: Dict[str, int] = {}
    memo_rem_down: Dict[str, Set[str]] = {}

    def dfs_rem_depth(node: str, visiting: Set[str]) -> int:
        if node in memo_rem_depth:
            return memo_rem_depth[node]
        best = 0
        for nxt in postreq_map.get(node, []):
            if nxt in pool and nxt not in visiting:
                best = max(best, 1 + dfs_rem_depth(nxt, visiting | {nxt}))
        for dco in dep_coreq_map.get(node, []):
            if dco in pool and dco not in visiting:
                best = max(best, dfs_rem_depth(dco, visiting | {dco}))
        memo_rem_depth[node] = best
        return best

    def dfs_rem_down(node: str, visiting: Set[str]) -> Set[str]:
        if node in memo_rem_down:
            return memo_rem_down[node]
        reach: Set[str] = set()
        for nxt in postreq_map.get(node, []) + dep_coreq_map.get(node, []):
            if nxt in pool and nxt not in visiting:
                reach.add(nxt)
                reach |= dfs_rem_down(nxt, visiting | {nxt})
        memo_rem_down[node] = reach
        return reach

    metrics: Dict[str, Dict[str, int]] = {}
    for code in courses_by_code:
        u_full = int(unlocks_full.get(code, 0))
        u_rem = len(dfs_rem_down(code, {code})) if code in pool else 0
        d_dep = len(postreq_map.get(code, []))
        c_depth = dfs_rem_depth(code, {code}) if code in pool else 0
        metrics[code] = {
            "unlocks_count": u_full,
            "remaining_unlocks_count": u_rem,
            "direct_dependents_count": d_dep,
            "critical_chain_depth": c_depth,
        }
    return metrics


def _precompute_dag_metrics(graph: Dict[str, Any]) -> Tuple[Dict[str, int], Dict[str, int]]:
    """
    Precomputes `(unlocks_count, critical_chain_depth)` for every course in the graph.
    `unlocks_count` is total direct + transitive dependent courses in the full DAG.
    `critical_chain_depth` counts sequential prerequisite steps downstream (0 if terminal).
    """
    full_map = _compute_dag_metrics_map(graph, active_subset=None)
    downstream_count = {c: m["unlocks_count"] for c, m in full_map.items()}
    critical_chain_depth = {c: m["critical_chain_depth"] for c, m in full_map.items()}
    return downstream_count, critical_chain_depth


def _build_course_status_groups(
    graph: Dict[str, Any],
    initially_passed: Set[str],
    failed_set: Set[str],
    full_dag_metrics: Dict[str, Dict[str, int]],
    remaining_dag_metrics: Dict[str, Dict[str, int]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Builds segregated `completed_by_term`, `failed_by_term`, and `course_status_by_term`
    arrays grouped strictly chronologically by Year Level & Semester, routing any course
    lacking valid term metadata into `"Unassigned / Other"` so zero courses are dropped.
    """
    completed_by_term: List[Dict[str, Any]] = []
    failed_by_term: List[Dict[str, Any]] = []
    course_status_by_term: List[Dict[str, Any]] = []
    seen_codes: Set[str] = set()
    unassigned_all: List[Dict[str, Any]] = []
    unassigned_completed: List[Dict[str, Any]] = []
    unassigned_failed: List[Dict[str, Any]] = []

    def _make_entry(code: str, c_obj: Dict[str, Any], yr_num: int, sem_lbl: str, t_key: str, t_lbl: str) -> Dict[str, Any]:
        is_failed = code in failed_set
        is_completed = (code in initially_passed) and not is_failed
        needs_take = not is_completed
        status = "failed" if is_failed else ("completed" if is_completed else "remaining")
        is_remaining = status == "remaining"
        m_full = full_dag_metrics.get(code, {})
        m_rem = remaining_dag_metrics.get(code, {})
        unlocks = int(m_full.get("unlocks_count", 0))
        rem_unlocks = int(m_rem.get("remaining_unlocks_count", 0)) if needs_take else 0
        return {
            "code": code,
            "title": c_obj.get("title", ""),
            "units": _safe_float_units(c_obj),
            "year_num": yr_num,
            "semester": sem_lbl,
            "term_key": t_key,
            "term_label": t_lbl,
            "status": status,
            "is_completed": is_completed,
            "is_failed": is_failed,
            "is_remaining": is_remaining,
            "unlocks_count": unlocks,
            "remaining_unlocks_count": rem_unlocks,
            "direct_dependents_count": int(m_full.get("direct_dependents_count", 0)),
            "critical_chain_depth": int(m_rem.get("critical_chain_depth", 0)) if needs_take else int(m_full.get("critical_chain_depth", 0)),
            "priority_badge": _priority_badge_for_unlocks(unlocks),
        }

    raw_terms = list(graph.get("terms", []) or [])
    raw_terms.sort(
        key=lambda t: _term_sort_key(
            t.get("year_num") if t.get("year_num") is not None else t.get("year"),
            t.get("semester"),
            str(t.get("key") or ""),
        )
    )

    for t in raw_terms:
        yr_raw = t.get("year_num") if t.get("year_num") is not None else t.get("year")
        yr_valid = _strict_year_num(yr_raw)
        sem_valid = _strict_semester_label(t.get("semester"))
        raw_t_key = str(t.get("key") or "")

        if yr_valid is None or sem_valid is None or raw_t_key == UNASSIGNED_TERM_KEY:
            for c in t.get("courses", []) or []:
                code = str(c.get("code") or "").strip() if isinstance(c, dict) else str(c).strip()
                if not code or code in seen_codes:
                    continue
                c_obj = c if isinstance(c, dict) else (graph.get("courses_by_code", {}) or {}).get(code, {})
                entry = _make_entry(code, c_obj, UNASSIGNED_YEAR_NUM, "Other", UNASSIGNED_TERM_KEY, UNASSIGNED_TERM_LABEL)
                seen_codes.add(code)
                unassigned_all.append(entry)
                if entry["is_completed"]:
                    unassigned_completed.append(entry)
                elif entry["is_failed"]:
                    unassigned_failed.append(entry)
            continue

        yr_num = yr_valid
        sem_lbl = _normalize_semester_label(sem_valid)
        t_key = raw_t_key or _term_key(yr_num, sem_lbl)
        t_lbl = t.get("label") or _term_label(yr_num, sem_lbl)

        term_all: List[Dict[str, Any]] = []
        term_completed: List[Dict[str, Any]] = []
        term_failed: List[Dict[str, Any]] = []

        for c in t.get("courses", []) or []:
            code = str(c.get("code") or "").strip()
            if not code:
                continue
            entry = _make_entry(code, c, yr_num, sem_lbl, t_key, t_lbl)
            seen_codes.add(code)
            term_all.append(entry)
            if entry["is_completed"]:
                term_completed.append(entry)
            elif entry["is_failed"]:
                term_failed.append(entry)

        total_count = len(term_all)
        completed_count = len(term_completed)
        failed_count = len(term_failed)
        remaining_count = total_count - completed_count - failed_count

        course_status_by_term.append({
            "key": t_key,
            "label": t_lbl,
            "year_num": yr_num,
            "semester": sem_lbl,
            "courses": term_all,
            "completed_courses": term_completed,
            "failed_courses": term_failed,
            "completed_count": completed_count,
            "failed_count": failed_count,
            "remaining_count": remaining_count,
            "total_count": total_count,
        })

        if completed_count > 0:
            completed_by_term.append({
                "key": t_key,
                "label": t_lbl,
                "year_num": yr_num,
                "semester": sem_lbl,
                "courses": term_completed,
                "completed_count": completed_count,
                "failed_count": failed_count,
                "remaining_count": remaining_count,
                "total_count": total_count,
                "total_units": round(sum(x["units"] for x in term_completed), 1),
            })

        if failed_count > 0:
            failed_by_term.append({
                "key": t_key,
                "label": t_lbl,
                "year_num": yr_num,
                "semester": sem_lbl,
                "courses": term_failed,
                "completed_count": completed_count,
                "failed_count": failed_count,
                "remaining_count": remaining_count,
                "total_count": total_count,
                "total_units": round(sum(x["units"] for x in term_failed), 1),
            })

    # Route any remaining courses in courses_by_code, initially_passed, or failed_set not in seen_codes
    courses_by_code = graph.get("courses_by_code", {}) or {}
    orphan_codes = sorted(
        (set(courses_by_code.keys()) | set(initially_passed) | set(failed_set)) - seen_codes
    )
    for code in orphan_codes:
        c_obj = courses_by_code.get(code, {"code": code})
        entry = _make_entry(code, c_obj, UNASSIGNED_YEAR_NUM, "Other", UNASSIGNED_TERM_KEY, UNASSIGNED_TERM_LABEL)
        seen_codes.add(code)
        unassigned_all.append(entry)
        if entry["is_completed"]:
            unassigned_completed.append(entry)
        elif entry["is_failed"]:
            unassigned_failed.append(entry)

    if unassigned_all:
        u_total = len(unassigned_all)
        u_comp = len(unassigned_completed)
        u_fail = len(unassigned_failed)
        u_rem = u_total - u_comp - u_fail
        course_status_by_term.append({
            "key": UNASSIGNED_TERM_KEY,
            "label": UNASSIGNED_TERM_LABEL,
            "year_num": UNASSIGNED_YEAR_NUM,
            "semester": "Other",
            "courses": unassigned_all,
            "completed_courses": unassigned_completed,
            "failed_courses": unassigned_failed,
            "completed_count": u_comp,
            "failed_count": u_fail,
            "remaining_count": u_rem,
            "total_count": u_total,
        })
        if u_comp > 0:
            completed_by_term.append({
                "key": UNASSIGNED_TERM_KEY,
                "label": UNASSIGNED_TERM_LABEL,
                "year_num": UNASSIGNED_YEAR_NUM,
                "semester": "Other",
                "courses": unassigned_completed,
                "completed_count": u_comp,
                "failed_count": u_fail,
                "remaining_count": u_rem,
                "total_count": u_total,
                "total_units": round(sum(x["units"] for x in unassigned_completed), 1),
            })
        if u_fail > 0:
            failed_by_term.append({
                "key": UNASSIGNED_TERM_KEY,
                "label": UNASSIGNED_TERM_LABEL,
                "year_num": UNASSIGNED_YEAR_NUM,
                "semester": "Other",
                "courses": unassigned_failed,
                "completed_count": u_comp,
                "failed_count": u_fail,
                "remaining_count": u_rem,
                "total_count": u_total,
                "total_units": round(sum(x["units"] for x in unassigned_failed), 1),
            })

    course_status_by_term.sort(key=lambda b: _term_sort_key(b["year_num"], b["semester"], b["key"]))
    completed_by_term.sort(key=lambda b: _term_sort_key(b["year_num"], b["semester"], b["key"]))
    failed_by_term.sort(key=lambda b: _term_sort_key(b["year_num"], b["semester"], b["key"]))

    return completed_by_term, failed_by_term, course_status_by_term


def _collect_required_coreq_closure(
    root: str,
    remaining: Set[str],
    req_coreq_map: Dict[str, List[str]],
) -> Set[str]:
    """Collects `root` plus any unpassed `required_corequisites` transitively."""
    bundle: Set[str] = {root}
    stack = [root]
    while stack:
        curr = stack.pop()
        for rco in req_coreq_map.get(curr, []):
            if rco in remaining and rco not in bundle:
                bundle.add(rco)
                stack.append(rco)
    return bundle


def _compute_bottleneck_chain(
    scheduled_terms: List[Dict[str, Any]],
    unscheduled_codes: Set[str],
    failed_set: Set[str],
    initially_passed: Set[str],
    max_residency_years: int,
    graph: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """
    Identifies the longest prerequisite/co-requisite chain responsible for pushing
    completion past `max_residency_years` (or leaving unscheduled courses).
    """
    courses_by_code = graph["courses_by_code"]
    prereq_map = graph["prereq_map"]
    req_coreq_map = graph["req_coreq_map"]

    scheduled_term_by_code: Dict[str, str] = {}
    overflow_codes: Set[str] = set(unscheduled_codes)

    for term in scheduled_terms:
        t_label = term["label"]
        is_over = float(term.get("residency_years_after") or 0.0) > float(max_residency_years)
        for c in term.get("courses", []):
            scheduled_term_by_code[c["code"]] = t_label
            if is_over:
                overflow_codes.add(c["code"])

    if not overflow_codes:
        return []

    non_passed_pool = {c for c in courses_by_code if c not in initially_passed}
    memo: Dict[str, List[str]] = {}

    def longest_upstream_in_pool(node: str, visiting: Set[str]) -> List[str]:
        if node in memo:
            return memo[node]
        best_prefix: List[str] = []
        parents = prereq_map.get(node, []) + [
            rco for rco in req_coreq_map.get(node, []) if rco not in prereq_map.get(node, [])
        ]
        for par in parents:
            if par in visiting or par not in non_passed_pool:
                continue
            cand = longest_upstream_in_pool(par, visiting | {par})
            # Prefer chains anchored in a failed course, then longest chain length
            cand_has_fail = any(x in failed_set for x in cand)
            best_has_fail = any(x in failed_set for x in best_prefix)
            if (cand_has_fail and not best_has_fail) or (
                cand_has_fail == best_has_fail and len(cand) > len(best_prefix)
            ):
                best_prefix = cand
        res = best_prefix + [node]
        memo[node] = res
        return res

    best_chain: List[str] = []
    for target in sorted(overflow_codes):
        cand = longest_upstream_in_pool(target, {target})
        cand_has_fail = any(x in failed_set for x in cand)
        best_has_fail = any(x in failed_set for x in best_chain)
        if (cand_has_fail and not best_has_fail) or (
            cand_has_fail == best_has_fail and len(cand) > len(best_chain)
        ):
            best_chain = cand

    chain_items: List[Dict[str, Any]] = []
    for code in best_chain:
        c = courses_by_code.get(code, {})
        chain_items.append({
            "code": code,
            "title": c.get("title", ""),
            "prescribed_term": c.get("term_label") or f"Year {c.get('year_num', 1)} · {c.get('semester', '1st Semester')}",
            "scheduled_term": scheduled_term_by_code.get(code, "Unscheduled (>10 Years)"),
            "is_failed": code in failed_set,
            "units": round(float(c.get("units_numeric") or 0.0), 1),
        })
    return chain_items


def _extract_top_priority_courses(plan_payload: Dict[str, Any], limit: int = 5) -> List[Dict[str, Any]]:
    """Returns the highest-impact scheduled prerequisite bottleneck courses."""
    items: List[Dict[str, Any]] = []
    for t in plan_payload.get("terms", []) or []:
        for c in t.get("courses", []) or []:
            unlocks = int(c.get("unlocks_count") or c.get("downstream_count") or 0)
            if unlocks > 0:
                items.append({
                    "code": c.get("code", ""),
                    "title": c.get("title", ""),
                    "term_label": t.get("label", ""),
                    "unlocks_count": unlocks,
                    "remaining_unlocks_count": int(c.get("remaining_unlocks_count") or 0),
                    "direct_dependents_count": int(c.get("direct_dependents_count") or 0),
                    "critical_chain_depth": int(c.get("critical_chain_depth") or 0),
                    "priority_badge": c.get("priority_badge") or _priority_badge_for_unlocks(unlocks),
                    "is_retake": bool(c.get("is_retake")),
                })
    items.sort(
        key=lambda x: (
            -x["remaining_unlocks_count"],
            -x["unlocks_count"],
            -x["direct_dependents_count"],
            -x["critical_chain_depth"],
            x["code"],
        )
    )
    return items[:limit]


def _format_loa_terms_summary(loa_terms: List[Any]) -> str:
    """Formats normalized LOA terms into a concise human-readable comma-separated label list."""
    labels: List[str] = []
    for item in (loa_terms or []):
        if isinstance(item, str):
            lbl = item.strip()
        elif isinstance(item, dict):
            lbl = str(
                item.get("label")
                or item.get("term_label")
                or (
                    f"{item.get('academic_year', '')} {item.get('semester', '')}".strip()
                    if (item.get("academic_year") or item.get("semester"))
                    else ""
                )
                or item.get("term_key")
                or ""
            ).strip()
        else:
            lbl = ""
        if lbl and lbl not in labels:
            labels.append(lbl)
    return ", ".join(labels)


def _normalize_loa_terms(loa_terms: Optional[List[Any]]) -> List[Any]:
    """Safely normalizes incoming LOA term payloads into a detached list."""
    if not loa_terms or not isinstance(loa_terms, (list, tuple)):
        return []
    out: List[Any] = []
    for item in loa_terms:
        if isinstance(item, dict):
            out.append(dict(item))
        elif isinstance(item, str) and item.strip():
            out.append(item.strip())
    return out


def _maybe_polish_summary_with_gemini(
    deterministic_md: str,
    plan_payload: Dict[str, Any],
    gemini_api_key: str = "",
) -> Tuple[str, Dict[str, Any]]:
    """
    Optionally polishes narrative framing with Google AI / Gemini if GEMINI_API_KEY is present.
    Never modifies any schedule, numbers, or rules, and returns AI metadata alongside text.
    """
    api_key = (gemini_api_key or os.environ.get("GEMINI_API_KEY", "")).strip()
    if not api_key:
        return deterministic_md, {
            "ai_model_used": "deterministic_fallback",
            "ai_enhanced": False,
            "ai_fallback_notice": (
                "Google AI enhancement unavailable (GEMINI_API_KEY not configured); "
                "using verified deterministic Plan of Study summary."
            ),
        }

    model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    top_priorities = _extract_top_priority_courses(plan_payload, limit=4)
    priority_facts = "; ".join(
        f"{p['code']} ({p['priority_badge']}, scheduled in {p['term_label']})"
        for p in top_priorities
    ) or "None"
    loa_excl_yrs = float(plan_payload.get("loa_excluded_years") or 0.0)
    loa_fact_line = ""
    if loa_excl_yrs > 0:
        loa_terms_lbl = _format_loa_terms_summary(plan_payload.get("loa_terms") or [])
        loa_terms_part = f" [{loa_terms_lbl}]" if loa_terms_lbl else ""
        loa_fact_line = (
            f"Approved LOA Excluded from Residency: {loa_excl_yrs:.1f} yr(s) "
            f"({int(plan_payload.get('loa_excluded_semesters') or 0)} sem(s)){loa_terms_part}\n"
            f"Counted Residency Years: {float(plan_payload.get('counted_residency_years') or plan_payload.get('total_program_years') or 0.0):.1f}\n"
            f"Projected Calendar Span Years: {float(plan_payload.get('projected_calendar_years') or plan_payload.get('total_program_years') or 0.0):.1f} "
            f"(Effective Calendar Cap: {float(plan_payload.get('effective_calendar_cap_years') or plan_payload.get('max_residency_years') or 6.0):.1f} yrs)\n"
        )

    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        prompt = (
            "You are an academic adviser summarizing a verified USeP Plan of Study. "
            "Write a concise 2-3 sentence advising note explaining the student's timeline, "
            "residency risk (including adjusted residency feasibility if Approved LOA terms were excluded), "
            "and why high-impact prerequisite bottleneck courses were prioritized first, "
            "citing the exact 'Unlocks N courses' figures below. Do NOT change any numbers, course codes, or rules.\n\n"
            f"Program: {plan_payload.get('program_code')}\n"
            f"Total Years: {plan_payload.get('total_program_years')}\n"
            f"Within 6-Year Limit: {plan_payload.get('within_residency_limit')}\n"
            f"{loa_fact_line}"
            f"Failed Courses: {', '.join(plan_payload.get('failed_courses_canonical', [])) or 'None'}\n"
            f"Top Prerequisite Bottlenecks Placed First: {priority_facts}\n"
        )
        resp = requests.post(
            url,
            json={
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.2, "maxOutputTokens": 200},
            },
            headers={"Content-Type": "application/json"},
            timeout=6,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Gemini HTTP {resp.status_code}")
        data = resp.json()
        text = (
            data.get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [{}])[0]
            .get("text", "")
            .strip()
        )
        if text:
            return f"> 💡 **Adviser Note:** {text}\n\n{deterministic_md}", {
                "ai_model_used": model,
                "ai_enhanced": True,
                "ai_fallback_notice": "",
            }
        raise RuntimeError("Empty Gemini candidate response")
    except Exception as exc:
        logger.debug("Optional Gemini summary polish skipped: %s", exc)
        return deterministic_md, {
            "ai_model_used": "deterministic_fallback",
            "ai_enhanced": False,
            "ai_fallback_notice": (
                "Google AI narrative polish was unavailable or timed out; "
                "showing verified deterministic Plan of Study summary."
            ),
        }


def _build_advice_markdown(plan: Dict[str, Any]) -> str:
    """Builds a deterministic, student-facing academic advising narrative."""
    st = plan["starting_standing"]
    lines: List[str] = []
    lines.append(f"### 🧭 Constraint-Aware Plan of Study — {plan['program_title']}\n")
    lines.append(
        f"**Starting Standing:** {st['year_standing_display']} · **{st['standing']}** "
        f"(*{st['earned_units']:.1f} / {st['total_program_units']:.1f} units earned*, "
        f"*{st['remaining_units']:.1f} units remaining*)"
    )
    if st["standing"] == "Irregular" and st.get("standing_reason"):
        lines.append(f"- **Standing Note:** {st['standing_reason']}")

    if plan["failed_courses_canonical"]:
        lines.append(f"- **Failed / Retake Course(s):** {', '.join(f'**{c}**' for c in plan['failed_courses_canonical'])}")

    if not plan["within_residency_limit"]:
        lines.append(
            f"\n> ⚠️ **{plan['residency_warning']}** — Projected completion is **{plan['total_program_years']:.1f} years** "
            f"(exceeds the **{plan['max_residency_years']}-year** maximum residency limit)."
        )
        if plan["bottleneck_chain"]:
            chain_str = " → ".join(
                f"{item['code']} ({item['scheduled_term']})" for item in plan["bottleneck_chain"]
            )
            lines.append(f"- **Critical Bottleneck Chain:** `{chain_str}`")
    else:
        lines.append(
            f"- **Projected Completion:** **{plan['projected_completion_term']}** "
            f"(**{plan['total_program_years']:.1f} total residency year(s)** — within {plan['max_residency_years']}-year limit)"
        )

    loa_excl_yrs = float(plan.get("loa_excluded_years") or 0.0)
    if loa_excl_yrs > 0:
        loa_excl_sems = int(plan.get("loa_excluded_semesters") or 0)
        loa_terms_lbl = _format_loa_terms_summary(plan.get("loa_terms") or [])
        counted_yrs = float(plan.get("counted_residency_years") if plan.get("counted_residency_years") is not None else plan["total_program_years"])
        proj_cal_yrs = float(plan.get("projected_calendar_years") if plan.get("projected_calendar_years") is not None else (counted_yrs + loa_excl_yrs))
        eff_cal_cap = float(plan.get("effective_calendar_cap_years") if plan.get("effective_calendar_cap_years") is not None else (float(plan["max_residency_years"]) + loa_excl_yrs))
        sem_word = "sem" if loa_excl_sems == 1 else "sems"
        terms_suffix = f" ({loa_terms_lbl})" if loa_terms_lbl else ""
        feasibility_note = (
            f"feasible within {plan['max_residency_years']}-year counted residency ({eff_cal_cap:.1f}-year effective calendar cap)"
            if plan["within_residency_limit"]
            else f"exceeds {plan['max_residency_years']}-year counted residency limit even after LOA exclusion ({eff_cal_cap:.1f}-year effective calendar cap)"
        )
        lines.append(
            f"- **Approved LOA Residency Exclusion:** **{loa_excl_yrs:.1f} yr ({loa_excl_sems} {sem_word})** excluded{terms_suffix}; "
            f"counted residency **{counted_yrs:.1f} yrs** vs. projected calendar span **{proj_cal_yrs:.1f} yrs** — {feasibility_note}."
        )

    top_priorities = _extract_top_priority_courses(plan, limit=5)
    if top_priorities:
        lines.append("\n#### 🎯 Prerequisite-Unlock Priority Rationale")
        lines.append(
            "When eligible courses compete for limited semester units, the scheduler strictly prioritizes "
            "subjects that unlock the most downstream courses first (then direct dependents, critical chain depth, "
            "and retake/on-cycle tie-breakers) to prevent cascading delays:"
        )
        for p in top_priorities:
            retake_lbl = " · *Retake*" if p["is_retake"] else ""
            lines.append(
                f"- **{p['code']}** (`{p['priority_badge']}`{retake_lbl}) — Scheduled in **{p['term_label']}** "
                f"(*{p['remaining_unlocks_count']} remaining downstream, {p['direct_dependents_count']} direct dependents, depth {p['critical_chain_depth']}*)"
            )

    lines.append("\n#### 📅 Semester-by-Semester Roadmap")
    if not plan["terms"]:
        lines.append("- ✅ All curriculum requirements are already completed!")
    else:
        for t in plan["terms"]:
            badges: List[str] = [f"{t['year_level_label']}", t["standing"]]
            if t["is_off_semester"]:
                badges.append(f"Off-Semester <= {plan['off_semester_unit_cap']:.0f}u")
            if t["overload_applied"]:
                badges.append(f"⚡ {t['overload_badge']} (+{t['overload_delta_units']:.1f}u)")
            if t["exceeds_residency_limit"]:
                badges.append("🔴 >6-Yr Limit")
            badge_str = " · ".join(badges)
            c_parts: List[str] = []
            for c in t["courses"]:
                tags: List[str] = []
                if c.get("is_retake"):
                    tags.append("Retake")
                if c.get("assumes_petition"):
                    tags.append("Petition")
                if c.get("priority_badge"):
                    tags.append(c["priority_badge"])
                tag_suffix = f" *({', '.join(tags)})*" if tags else ""
                c_parts.append(f"**{c['code']}**{tag_suffix}")
            c_summary = ", ".join(c_parts)
            lines.append(
                f"- **{t['label']}** (`{t['total_units']:.1f} / {t['regular_cap_units']:.1f}u` · {badge_str}): {c_summary}"
            )
            if t["overload_applied"]:
                lines.append(f"  - *{t['overload_note']}*")

    lines.append("\n#### 🛡️ Constraint & Policy Verification")
    for rv in plan["rule_verification"]:
        icon = "✅" if rv["passed"] else "❌"
        lines.append(f"- {icon} **{rv['label']}:** {rv['detail']}")

    return "\n".join(lines)


def generate_plan_of_study(
    program_code: str = "BSEE",
    completed_courses: Optional[List[str]] = None,
    failed_courses: Optional[List[str]] = None,
    starting_year: Optional[int] = None,
    starting_semester: str = "1st Semester",
    elapsed_years: Optional[float] = None,
    allow_midyear: bool = True,
    allow_off_cycle_petition: bool = True,
    max_residency_years: int = 6,
    off_semester_unit_cap: float = 6.0,
    final_semester_overload_ceiling: float = 29.0,
    include_ai_summary: bool = True,
    loa_excluded_semesters: int = 0,
    loa_excluded_years: float = 0.0,
    loa_terms: Optional[List[Dict[str, Any]]] = None,
    calendar_span_years: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Solves a constraint-aware, semester-by-semester Plan of Study for the target
    engineering program, strictly enforcing all 5 academic constraints.
    """
    graph = _load_normalized_graph(program_code)
    canon_prog = graph["program_code"]
    courses_by_code = graph["courses_by_code"]
    prereq_map = graph["prereq_map"]
    req_coreq_map = graph["req_coreq_map"]
    dep_coreq_map = graph["dep_coreq_map"]
    course_term_rank = graph["course_term_rank"]
    thresholds = ((graph.get("flowchart") or {}).get("stats") or {}).get("year_unit_thresholds", {}) or {}

    sem_start = _normalize_semester_label(starting_semester)
    if starting_year is not None:
        try:
            start_yr_int = int(starting_year)
        except (TypeError, ValueError):
            raise ValueError(f"Invalid starting_year: {starting_year!r}")
        if start_yr_int < 1 or start_yr_int > 10:
            raise ValueError("starting_year must be between 1 and 10.")
    else:
        start_yr_int = None

    failed_list: List[str] = []
    failed_set: Set[str] = set()
    for fc in (failed_courses or []):
        canon = curriculum_flowchart.resolve_course_code(str(fc), graph)
        if canon and canon not in failed_set:
            failed_set.add(canon)
            failed_list.append(canon)

    passed_list: List[str] = []
    passed_set: Set[str] = set()
    for pc in (completed_courses or []):
        canon = curriculum_flowchart.resolve_course_code(str(pc), graph)
        if canon and canon not in failed_set and canon not in passed_set:
            passed_set.add(canon)
            passed_list.append(canon)

    initially_passed = set(passed_set)
    remaining: Set[str] = set(courses_by_code.keys()) - passed_set

    # Infer starting_year cleanly if omitted
    if start_yr_int is None:
        if remaining:
            earliest_yr = min(int(courses_by_code[c].get("year_num") or 1) for c in remaining)
            start_yr_int = max(1, min(6, earliest_yr))
        else:
            start_yr_int = 4

    # Normalize Leave of Absence (LOA) residency exclusions
    try:
        raw_loa_sems = max(0, int(loa_excluded_semesters or 0))
    except (TypeError, ValueError):
        raw_loa_sems = 0
    try:
        raw_loa_yrs = max(0.0, float(loa_excluded_years or 0.0))
    except (TypeError, ValueError):
        raw_loa_yrs = 0.0

    if raw_loa_yrs > 0.0:
        loa_excl_yrs = round(raw_loa_yrs, 2)
    elif raw_loa_sems > 0:
        loa_excl_yrs = round(raw_loa_sems * 0.5, 2)
    else:
        loa_excl_yrs = 0.0
    loa_excl_sems = int(raw_loa_sems if raw_loa_sems > 0 else round(loa_excl_yrs * 2))
    norm_loa_terms = _normalize_loa_terms(loa_terms)

    if elapsed_years is None:
        if calendar_span_years is not None:
            try:
                cal_span_f = max(0.0, float(calendar_span_years))
            except (TypeError, ValueError):
                cal_span_f = 0.0
            elapsed_f = max(0.0, cal_span_f - loa_excl_yrs)
        else:
            sem_offset = 0.0 if sem_start == "1st Semester" else (0.5 if sem_start == "2nd Semester" else 1.0)
            elapsed_f = float(start_yr_int - 1) + sem_offset
    else:
        elapsed_f = max(0.0, float(elapsed_years))

    max_sim_years = 10
    prescribed_caps = compute_prescribed_unit_caps(graph, max_years=max_sim_years)
    downstream_count, critical_chain_depth = _precompute_dag_metrics(graph)
    full_dag_metrics = _compute_dag_metrics_map(graph, active_subset=None, full_unlocks=downstream_count)
    initial_remaining_dag_metrics = _compute_dag_metrics_map(graph, active_subset=remaining, full_unlocks=downstream_count)
    starting_standing = evaluate_standing(
        passed_codes=passed_list,
        failed_codes=failed_list,
        current_year_num=start_yr_int,
        current_sem=sem_start,
        graph=graph,
        thresholds=thresholds,
    )

    has_any_prescribed_midyear = any(
        c.get("semester") == "Midyear Term" for c in courses_by_code.values()
    )

    # Build chronological term slots up to max_sim_years (capped cleanly at 10 residency years)
    term_slots: List[Tuple[int, str]] = []
    sem_cycle = ("1st Semester", "2nd Semester", "Midyear Term")
    start_sem_idx = sem_cycle.index(sem_start)
    for yr in range(start_yr_int, start_yr_int + max_sim_years + 2):
        s_idx_begin = start_sem_idx if yr == start_yr_int else 0
        for s_idx in range(s_idx_begin, 3):
            sem_lbl = sem_cycle[s_idx]
            if sem_lbl == "Midyear Term" and not allow_midyear:
                continue
            term_slots.append((yr, sem_lbl))

    scheduled_terms: List[Dict[str, Any]] = []
    curr_residency = elapsed_f
    non_final_overload_violation = False
    off_sem_cap_violation = False
    regular_cap_violation = False
    final_overload_ceiling_violation = False

    active_failed: Set[str] = set(failed_set)

    for yr_num, sem_lbl in term_slots:
        if not remaining:
            break
        # Stop simulation once cumulative residency exceeds 10 years
        projected_residency = curr_residency + (0.0 if sem_lbl == "Midyear Term" else 0.5)
        if projected_residency > 10.001 and scheduled_terms:
            break

        res_before = round(curr_residency, 1)
        res_after = round(projected_residency, 1)
        is_off_sem = (sem_lbl == "Midyear Term")

        standing_now = evaluate_standing(
            passed_codes=sorted(passed_set),
            failed_codes=sorted(active_failed),
            current_year_num=yr_num,
            current_sem=sem_lbl,
            graph=graph,
            thresholds=thresholds,
        )
        standing_yr = int(standing_now["year_level_num"])
        earned_before = standing_now["earned_units"]

        if is_off_sem:
            regular_cap = round(float(off_semester_unit_cap), 1)
        else:
            regular_cap = round(float(prescribed_caps.get((standing_yr, sem_lbl), 0.0)), 1)
            if regular_cap <= 0.0:
                # Fallback to matching chronological year or median non-zero cap
                regular_cap = round(float(prescribed_caps.get((yr_num, sem_lbl), 0.0)), 1)
            if regular_cap <= 0.0:
                regular_cap = round(float(prescribed_caps.get((5, sem_lbl), 24.0)), 1)

        # Check prerequisite eligibility for each remaining course
        def _prereqs_met(code: str) -> bool:
            return all(p in passed_set for p in prereq_map.get(code, []))

        def _explicit_standing_met(code: str, allow_grad_for_final: bool = False) -> bool:
            c = courses_by_code[code]
            explicit_rules = c.get("standing_prerequisites") or []
            if not explicit_rules:
                return True
            if c.get("is_graduating_required"):
                if allow_grad_for_final:
                    return True
                if not standing_now["is_graduating"]:
                    return False
            req_u = c.get("standing_min_units")
            if req_u is not None and earned_before < float(req_u):
                return False
            req_y = int(c.get("standing_min_year") or 1)
            if standing_yr < req_y:
                return False
            return True

        def _is_off_cycle_course(code: str) -> bool:
            c_sem = courses_by_code[code].get("semester") or "1st Semester"
            return c_sem != sem_lbl

        def _counts_toward_off_cycle_cap(code: str) -> bool:
            c_sem = courses_by_code[code].get("semester") or "1st Semester"
            if is_off_sem:
                return True
            return c_sem != sem_lbl and c_sem != "Midyear Term"

        def _offering_allowed(code: str) -> bool:
            c_obj = courses_by_code[code]
            c_sem = c_obj.get("semester") or "1st Semester"
            c_yr = int(c_obj.get("year_num") or 1)
            if is_off_sem and standing_now["standing"] == "Regular":
                return c_sem == "Midyear Term" and c_yr <= yr_num
            if c_sem == sem_lbl:
                return True
            if not allow_midyear and c_sem == "Midyear Term" and not is_off_sem:
                # Prescribed midyear courses can be absorbed into regular sem if midyear disabled
                return True
            return bool(allow_off_cycle_petition)

        # Check Condition 4: Final-Semester Overload Exception
        remaining_total_units = round(
            sum(float(courses_by_code[c].get("units_numeric") or 0.0) for c in remaining), 1
        )
        all_remaining_prereqs_ok = all(_prereqs_met(c) for c in remaining)
        all_remaining_standing_ok = all(_explicit_standing_met(c, allow_grad_for_final=True) for c in remaining)
        all_remaining_offered = all(_offering_allowed(c) for c in remaining)
        remaining_off_cycle_units = round(
            sum(float(courses_by_code[c].get("units_numeric") or 0.0) for c in remaining if _counts_toward_off_cycle_cap(c)),
            1,
        )

        is_final_overload = (
            (not is_off_sem)
            and all_remaining_prereqs_ok
            and all_remaining_standing_ok
            and all_remaining_offered
            and remaining_total_units > regular_cap
            and remaining_total_units <= float(final_semester_overload_ceiling)
            and (remaining_off_cycle_units <= float(off_semester_unit_cap) + 1e-6)
        )

        # Compute dynamic prerequisite-unlock priority metrics over currently remaining courses
        term_dag_metrics = _compute_dag_metrics_map(graph, active_subset=remaining, full_unlocks=downstream_count)
        curr_chrono = _chrono_rank(yr_num, sem_lbl)

        def _is_due(code: str) -> bool:
            c_obj = courses_by_code[code]
            return _chrono_rank(int(c_obj.get("year_num") or 1), c_obj.get("semester") or "1st Semester") <= curr_chrono

        def _priority_sort_key(code: str) -> Tuple[int, int, int, int, int, int, int, int, str]:
            m = term_dag_metrics.get(code, {})
            return (
                -int(m.get("remaining_unlocks_count", 0)),
                -int(m.get("unlocks_count", downstream_count.get(code, 0))),
                -int(m.get("direct_dependents_count", 0)),
                -int(m.get("critical_chain_depth", critical_chain_depth.get(code, 0))),
                0 if code in active_failed else 1,
                0 if _is_due(code) else 1,
                0 if not _is_off_cycle_course(code) else 1,
                course_term_rank.get(code, 999),
                code,
            )

        selected: List[str] = []
        overload_applied = False
        is_final_semester = False

        if is_final_overload:
            selected = sorted(remaining, key=_priority_sort_key)
            overload_applied = True
            is_final_semester = True
        else:
            # Normal non-overload greedy selection with co-req atomic bundling
            def _run_selection(enforce_explicit_standing: bool) -> List[str]:
                chosen: List[str] = []
                chosen_set: Set[str] = set()
                used_units = 0.0
                used_off_cycle_units = 0.0

                candidates = [
                    c for c in remaining
                    if _prereqs_met(c)
                    and _offering_allowed(c)
                    and (not enforce_explicit_standing or _explicit_standing_met(c, allow_grad_for_final=False))
                ]
                # Strictly prioritize prerequisite-unlock impact first, then retake/due/on-cycle tie-breakers
                candidates.sort(key=_priority_sort_key)

                for cand in candidates:
                    if cand in chosen_set:
                        continue
                    bundle = _collect_required_coreq_closure(cand, remaining, req_coreq_map)
                    # Also opportunistically pair direct lab companion (e.g. EE 211 + EE 211L) if room permits
                    new_items = bundle - chosen_set
                    if not all(
                        _prereqs_met(x)
                        and _offering_allowed(x)
                        and (not enforce_explicit_standing or _explicit_standing_met(x, allow_grad_for_final=False))
                        for x in new_items
                    ):
                        continue

                    add_units = sum(float(courses_by_code[x].get("units_numeric") or 0.0) for x in new_items)
                    add_off_cycle = sum(
                        float(courses_by_code[x].get("units_numeric") or 0.0)
                        for x in new_items
                        if _counts_toward_off_cycle_cap(x)
                    )

                    if round(used_units + add_units, 4) > regular_cap + 1e-6:
                        continue
                    if not is_off_sem and round(used_off_cycle_units + add_off_cycle, 4) > float(off_semester_unit_cap) + 1e-6:
                        continue

                    # Opportunistically attach dependent lab if it fits
                    for dco in dep_coreq_map.get(cand, []):
                        if (
                            dco in remaining
                            and dco not in chosen_set
                            and dco not in new_items
                            and curriculum_flowchart._is_lab_of(
                                dco, cand, courses_by_code[dco].get("title", ""), courses_by_code[cand].get("title", "")
                            )
                            and _prereqs_met(dco)
                            and _offering_allowed(dco)
                            and (not enforce_explicit_standing or _explicit_standing_met(dco, allow_grad_for_final=False))
                        ):
                            lab_bundle = _collect_required_coreq_closure(dco, remaining, req_coreq_map) - chosen_set - new_items
                            if all(x in new_items or x in chosen_set or x == dco for x in lab_bundle):
                                lab_u = sum(float(courses_by_code[x].get("units_numeric") or 0.0) for x in lab_bundle)
                                lab_off = sum(
                                    float(courses_by_code[x].get("units_numeric") or 0.0)
                                    for x in lab_bundle
                                    if _counts_toward_off_cycle_cap(x)
                                )
                                if (
                                    round(used_units + add_units + lab_u, 4) <= regular_cap + 1e-6
                                    and (is_off_sem or round(used_off_cycle_units + add_off_cycle + lab_off, 4) <= float(off_semester_unit_cap) + 1e-6)
                                ):
                                    new_items |= lab_bundle
                                    add_units += lab_u
                                    add_off_cycle += lab_off

                    for item in sorted(new_items, key=lambda x: (len(req_coreq_map.get(x, [])), x)):
                        chosen.append(item)
                        chosen_set.add(item)
                    used_units = round(used_units + add_units, 1)
                    used_off_cycle_units = round(used_off_cycle_units + add_off_cycle, 1)

                return chosen

            selected = _run_selection(enforce_explicit_standing=True)
            # Deadlock guard: if zero courses selected in a regular semester solely due to
            # explicit standing_min_year/units gates while prereq-ready courses exist, relax standing gate.
            if not selected and not is_off_sem:
                selected = _run_selection(enforce_explicit_standing=False)

        # Advance residency counter (even if a regular term had no schedulable on-cycle courses)
        curr_residency = projected_residency

        if not selected:
            continue

        selected_set = set(selected)
        term_units = round(sum(float(courses_by_code[c].get("units_numeric") or 0.0) for c in selected), 1)
        off_cycle_units = round(
            sum(float(courses_by_code[c].get("units_numeric") or 0.0) for c in selected if _counts_toward_off_cycle_cap(c)),
            1,
        )

        # Mark final semester when this term completes ALL remaining courses
        if selected_set == remaining:
            is_final_semester = True

        # Rule checks per term
        if is_off_sem and term_units > float(off_semester_unit_cap) + 1e-6:
            off_sem_cap_violation = True
        if (not is_off_sem) and off_cycle_units > float(off_semester_unit_cap) + 1e-6:
            off_sem_cap_violation = True
        if (not is_off_sem) and (not is_final_semester) and term_units > regular_cap + 1e-6:
            non_final_overload_violation = True
            regular_cap_violation = True
        if overload_applied and term_units > float(final_semester_overload_ceiling) + 1e-6:
            final_overload_ceiling_violation = True

        # Update passed / remaining / active_failed for end-of-term state
        passed_set |= selected_set
        remaining -= selected_set
        active_failed -= selected_set

        standing_after = evaluate_standing(
            passed_codes=sorted(passed_set),
            failed_codes=sorted(active_failed),
            current_year_num=yr_num,
            current_sem=sem_lbl,
            graph=graph,
            thresholds=thresholds,
        )

        course_rows: List[Dict[str, Any]] = []
        for c_code in selected:
            c_obj = courses_by_code[c_code]
            c_sem = c_obj.get("semester") or "1st Semester"
            is_off_cyc = c_sem != sem_lbl
            assumes_pet = is_off_cyc or (is_off_sem and c_sem != "Midyear Term")
            is_ret = c_code in failed_set
            c_metrics = term_dag_metrics.get(c_code, {})
            u_cnt = int(c_metrics.get("unlocks_count", downstream_count.get(c_code, 0)))
            rem_u_cnt = int(c_metrics.get("remaining_unlocks_count", 0))
            direct_dep_cnt = int(c_metrics.get("direct_dependents_count", 0))
            chain_depth = int(c_metrics.get("critical_chain_depth", critical_chain_depth.get(c_code, 0)))
            course_rows.append({
                "code": c_code,
                "title": c_obj.get("title", ""),
                "units": round(float(c_obj.get("units_numeric") or 0.0), 1),
                "prescribed_year_num": int(c_obj.get("year_num") or 1),
                "prescribed_semester": c_sem,
                "prescribed_term": c_obj.get("term_label") or _term_label(int(c_obj.get("year_num") or 1), c_sem),
                "prescribed_term_key": c_obj.get("term_key") or _term_key(int(c_obj.get("year_num") or 1), c_sem),
                "is_retake": is_ret,
                "is_failed": is_ret,
                "is_coreq_bundled": bool(req_coreq_map.get(c_code)),
                "required_corequisites": list(req_coreq_map.get(c_code, [])),
                "prerequisites": list(prereq_map.get(c_code, [])),
                "is_on_cycle": not is_off_cyc,
                "is_off_cycle": is_off_cyc,
                "assumes_petition": assumes_pet,
                "offering_note": "Assumes petition / off-cycle offering availability" if assumes_pet else "",
                "downstream_count": u_cnt,
                "unlocks_count": u_cnt,
                "remaining_unlocks_count": rem_u_cnt,
                "direct_dependents_count": direct_dep_cnt,
                "critical_chain_depth": chain_depth,
                "priority_badge": _priority_badge_for_unlocks(u_cnt),
                "tag": "Retake" if is_ret else ("Off-Cycle / Petition" if assumes_pet else ("Coreq" if req_coreq_map.get(c_code) else "On-Cycle")),
            })

        scheduled_terms.append({
            "term_index": len(scheduled_terms) + 1,
            "key": _term_key(yr_num, sem_lbl),
            "year_num": yr_num,
            "year_label": f"Year {yr_num}",
            "semester": sem_lbl,
            "label": _term_label(yr_num, sem_lbl),
            "residency_year": max(1, int((res_after + 0.49) // 1) if res_after > 0 else 1),
            "residency_years_before": res_before,
            "residency_years_after": res_after,
            "exceeds_residency_limit": res_after > float(max_residency_years) + 1e-6,
            "is_off_semester": is_off_sem,
            "is_final_semester": is_final_semester,
            "overload_applied": overload_applied,
            "overload_badge": "Final Semester Overload Allowed" if overload_applied else "",
            "overload_delta_units": round(term_units - regular_cap, 1) if overload_applied else 0.0,
            "regular_cap_units": regular_cap,
            "effective_cap_units": round(float(final_semester_overload_ceiling), 1) if overload_applied else regular_cap,
            "overload_ceiling_units": round(float(final_semester_overload_ceiling), 1),
            "overload_note": (
                "Final graduating semester overload allowed (subject to Adviser/Program Head & Dean approval)"
                if overload_applied else ""
            ),
            "total_units": term_units,
            "off_cycle_units": off_cycle_units,
            "course_count": len(course_rows),
            "year_level_num": standing_now["year_level_num"],
            "year_level_label": standing_now["year_level_label"],
            "is_graduating": standing_now["is_graduating"],
            "standing": standing_now["standing"],
            "standing_reason": standing_now["standing_reason"],
            "earned_units_before": earned_before,
            "earned_units_after": standing_after["earned_units"],
            "projected_year_level_num_after": standing_after["year_level_num"],
            "projected_year_level_label_after": standing_after["year_level_label"],
            "courses": course_rows,
        })

    # Residency evaluation (counted residency excludes Approved LOA)
    if scheduled_terms:
        total_program_years = round(float(scheduled_terms[-1]["residency_years_after"]), 1)
        projected_completion_term = scheduled_terms[-1]["label"]
    else:
        total_program_years = round(elapsed_f, 1)
        projected_completion_term = "Already Completed"

    projected_calendar_years = round(total_program_years + loa_excl_yrs, 1)
    effective_calendar_cap_years = round(float(max_residency_years) + loa_excl_yrs, 1)
    loa_terms_summary = _format_loa_terms_summary(norm_loa_terms)
    loa_residency_note = ""
    if loa_excl_yrs > 0:
        sem_word = "sem" if loa_excl_sems == 1 else "sems"
        loa_residency_note = (
            f"{loa_excl_yrs:.1f} yr ({loa_excl_sems} {sem_word}) Approved LOA excluded from residency; "
            f"calendar span {projected_calendar_years:.1f} yrs vs {total_program_years:.1f} counted yrs."
        )

    within_residency_limit = (len(remaining) == 0) and (total_program_years <= float(max_residency_years) + 1e-6)
    residency_warning = ""
    if not within_residency_limit:
        if remaining:
            residency_warning = (
                f"Exceeds 6-Year Residency Limit ({len(remaining)} course(s) remain unscheduled past {max_residency_years}-year cap)"
            )
        else:
            residency_warning = (
                f"Exceeds 6-Year Residency Limit (projected {total_program_years:.1f} years vs. {max_residency_years}-year maximum)"
            )

    if loa_excl_yrs > 0:
        sem_word = "sem" if loa_excl_sems == 1 else "sems"
        terms_part = f" [{loa_terms_summary}]" if loa_terms_summary else ""
        if within_residency_limit:
            residency_rule_detail = (
                f"Completes in {total_program_years:.1f} counted yrs (within {max_residency_years}-year limit). "
                f"Approved LOA excluded: {loa_excl_yrs:.1f} yr ({loa_excl_sems} {sem_word}){terms_part}; "
                f"projected calendar span {projected_calendar_years:.1f} yrs (cap: {effective_calendar_cap_years:.1f} yrs)."
            )
        else:
            residency_rule_detail = (
                f"{residency_warning}. Counted residency: {total_program_years:.1f} / {max_residency_years:.1f} yrs; "
                f"Approved LOA excluded: {loa_excl_yrs:.1f} yr ({loa_excl_sems} {sem_word}){terms_part}; "
                f"projected calendar span {projected_calendar_years:.1f} yrs."
            )
    else:
        residency_rule_detail = (
            f"Completes in {total_program_years:.1f} years (within {max_residency_years}-year limit)."
            if within_residency_limit
            else residency_warning
        )

    bottleneck_chain = (
        _compute_bottleneck_chain(
            scheduled_terms=scheduled_terms,
            unscheduled_codes=remaining,
            failed_set=failed_set,
            initially_passed=initially_passed,
            max_residency_years=max_residency_years,
            graph=graph,
        )
        if not within_residency_limit
        else []
    )

    unscheduled_list = [
        {
            "code": c,
            "title": courses_by_code[c].get("title", ""),
            "units": round(float(courses_by_code[c].get("units_numeric") or 0.0), 1),
            "reason": "Blocked by residency simulation ceiling or unsatisfied prerequisite chain",
        }
        for c in sorted(remaining)
    ]

    # Rule verification checklist (all 5 conditions)
    overload_terms = [t["label"] for t in scheduled_terms if t["overload_applied"]]
    off_sem_terms = [t for t in scheduled_terms if t["is_off_semester"]]
    rule_verification = [
        {
            "id": "residency_6yr",
            "label": "6-Year Maximum Residency",
            "passed": within_residency_limit,
            "detail": residency_rule_detail,
        },
        {
            "id": "off_semester_cap",
            "label": f"Off-Semester <= {off_semester_unit_cap:.0f} Units",
            "passed": not off_sem_cap_violation,
            "detail": (
                f"All {len(off_sem_terms)} midyear term(s) and off-cycle petitions strictly <= {off_semester_unit_cap:.1f} units."
                if not off_sem_cap_violation
                else f"Off-semester or off-cycle load exceeded {off_semester_unit_cap:.1f} units."
            ),
        },
        {
            "id": "year_standing",
            "label": "Year-Level & Academic Standing",
            "passed": True,
            "detail": f"Starts at {starting_standing['year_standing_display']} ({starting_standing['standing']}); tracks standing per term.",
        },
        {
            "id": "final_sem_overload",
            "label": "Final-Semester Overload Exception",
            "passed": (not non_final_overload_violation) and (not final_overload_ceiling_violation),
            "detail": (
                f"Applied only in final graduating term ({', '.join(overload_terms)}) within {final_semester_overload_ceiling:.1f}-unit ceiling."
                if overload_terms and not non_final_overload_violation and not final_overload_ceiling_violation
                else (
                    "Zero non-final overload; final-semester overload not needed."
                    if not non_final_overload_violation and not final_overload_ceiling_violation
                    else "Overload constraint violated."
                )
            ),
        },
        {
            "id": "regular_sem_cap",
            "label": "Regular Semester Prescribed Unit Cap",
            "passed": not regular_cap_violation,
            "detail": (
                f"All non-final regular terms stay within dynamic {canon_prog} prescribed semester unit caps."
                if not regular_cap_violation
                else "A non-final regular semester exceeded its prescribed unit cap."
            ),
        },
    ]

    # Highlight action for flowchart integration
    downstream_from_failed = (
        curriculum_flowchart.trace_downstream_chain(failed_list, graph, include_same_term_coreqs=False)["all_codes"]
        if failed_list
        else []
    )
    first_term_eligible = [c["code"] for c in scheduled_terms[0]["courses"]] if scheduled_terms else []
    critical_path_codes = [item["code"] for item in bottleneck_chain]
    if not critical_path_codes and failed_list:
        critical_path_codes = curriculum_flowchart.trace_downstream_chain(
            failed_list, graph, include_same_term_coreqs=False
        ).get("critical_path", [])

    highlight_action = {
        "failed": list(failed_list),
        "retake": list(failed_list),
        "blocked": list(downstream_from_failed),
        "completed": sorted(initially_passed),
        "eligible": first_term_eligible,
        "critical_path": critical_path_codes,
        "target": list(failed_list),
        "prereqs": [],
        "coreqs": [],
        "postreqs": list(downstream_from_failed),
        "upstream": [],
        "downstream": list(downstream_from_failed),
        "primary_course": failed_list[0] if failed_list else (first_term_eligible[0] if first_term_eligible else None),
    }

    # JSON-friendly prescribed unit caps map keyed by curriculum term key
    caps_by_key = {
        _term_key(yr, sem): prescribed_caps[(yr, sem)]
        for yr in range(1, 5)
        for sem in ("1st Semester", "2nd Semester", "Midyear Term")
        if prescribed_caps.get((yr, sem), 0.0) > 0.0
    }

    completed_by_term, failed_by_term, course_status_by_term = _build_course_status_groups(
        graph=graph,
        initially_passed=initially_passed,
        failed_set=failed_set,
        full_dag_metrics=full_dag_metrics,
        remaining_dag_metrics=initial_remaining_dag_metrics,
    )

    result: Dict[str, Any] = {
        "success": True,
        "program_code": canon_prog,
        "program_title": graph.get("program_title", canon_prog),
        "starting_year": start_yr_int,
        "starting_semester": sem_start,
        "elapsed_years": round(elapsed_f, 1),
        "allow_midyear": bool(allow_midyear),
        "allow_off_cycle_petition": bool(allow_off_cycle_petition),
        "max_residency_years": int(max_residency_years),
        "off_semester_unit_cap": float(off_semester_unit_cap),
        "final_semester_overload_ceiling": float(final_semester_overload_ceiling),
        "prescribed_unit_caps": caps_by_key,
        "extended_regular_caps": {
            "1st Semester": prescribed_caps.get((5, "1st Semester"), 24.0),
            "2nd Semester": prescribed_caps.get((5, "2nd Semester"), 24.0),
            "Midyear Term": prescribed_caps.get((5, "Midyear Term"), 6.0),
        },
        "year_unit_thresholds": thresholds,
        "starting_standing": starting_standing,
        "completed_courses_canonical": sorted(initially_passed),
        "failed_courses_canonical": failed_list,
        "completed_by_term": completed_by_term,
        "failed_by_term": failed_by_term,
        "course_status_by_term": course_status_by_term,
        "total_completed_units": starting_standing["earned_units"],
        "total_remaining_units": starting_standing["remaining_units"],
        "total_program_units": starting_standing["total_program_units"],
        "terms": scheduled_terms,
        "total_program_years": total_program_years,
        "counted_residency_years": total_program_years,
        "loa_excluded_semesters": loa_excl_sems,
        "loa_excluded_years": loa_excl_yrs,
        "loa_terms": norm_loa_terms,
        "projected_calendar_years": projected_calendar_years,
        "effective_calendar_cap_years": effective_calendar_cap_years,
        "loa_residency_note": loa_residency_note,
        "projected_completion_term": projected_completion_term,
        "within_residency_limit": within_residency_limit,
        "residency_warning": residency_warning,
        "bottleneck_chain": bottleneck_chain,
        "unscheduled_courses": unscheduled_list,
        "rule_verification": rule_verification,
        "highlight_action": highlight_action,
    }

    det_md = _build_advice_markdown(result)
    if include_ai_summary:
        polished_md, ai_meta = _maybe_polish_summary_with_gemini(det_md, result)
    else:
        polished_md = det_md
        ai_meta = {
            "ai_model_used": "deterministic_fallback",
            "ai_enhanced": False,
            "ai_fallback_notice": "AI narrative polish skipped; showing verified deterministic Plan of Study summary.",
        }
    result["advice_markdown"] = polished_md
    result["ai_model_used"] = ai_meta["ai_model_used"]
    result["ai_enhanced"] = ai_meta["ai_enhanced"]
    result["ai_fallback_notice"] = ai_meta["ai_fallback_notice"]
    return result


def get_plan_of_study_options(program_code: str = "BSEE") -> Dict[str, Any]:
    """
    Returns normalized curriculum terms, courses, unit thresholds, and prescribed unit
    caps for the interactive Plan of Study UI and API options endpoint.
    """
    graph = _load_normalized_graph(program_code)
    canon_prog = graph["program_code"]
    prescribed_caps = compute_prescribed_unit_caps(graph)
    full_dag_metrics = _compute_dag_metrics_map(graph, active_subset=None)
    thresholds = ((graph.get("flowchart") or {}).get("stats") or {}).get("year_unit_thresholds", {}) or {}

    terms_out: List[Dict[str, Any]] = []
    courses_out: List[Dict[str, Any]] = []
    caps_by_key: Dict[str, float] = {}
    seen_codes: Set[str] = set()
    unassigned_courses: List[Dict[str, Any]] = []

    def _build_option_course_row(c_obj: Dict[str, Any], yr_num: int, sem_lbl: str, t_key: str, t_lbl: str) -> Dict[str, Any]:
        c_code = str(c_obj.get("code") or "").strip()
        c_metrics = full_dag_metrics.get(c_code, {})
        u_cnt = int(c_metrics.get("unlocks_count", 0))
        return {
            "code": c_code,
            "title": c_obj.get("title", ""),
            "units": _safe_float_units(c_obj),
            "year_level": c_obj.get("year_level", ""),
            "year_num": yr_num,
            "semester": sem_lbl,
            "term_key": t_key,
            "term_label": t_lbl,
            "prerequisites": list(graph["prereq_map"].get(c_code, [])),
            "required_corequisites": list(graph["req_coreq_map"].get(c_code, [])),
            "unlocks_count": u_cnt,
            "remaining_unlocks_count": int(c_metrics.get("remaining_unlocks_count", u_cnt)),
            "direct_dependents_count": int(c_metrics.get("direct_dependents_count", 0)),
            "critical_chain_depth": int(c_metrics.get("critical_chain_depth", 0)),
            "priority_badge": _priority_badge_for_unlocks(u_cnt),
        }

    raw_terms = list(graph.get("terms", []) or [])
    raw_terms.sort(
        key=lambda t: _term_sort_key(
            t.get("year_num") if t.get("year_num") is not None else t.get("year"),
            t.get("semester"),
            str(t.get("key") or ""),
        )
    )

    for t in raw_terms:
        yr_raw = t.get("year_num") if t.get("year_num") is not None else t.get("year")
        yr_valid = _strict_year_num(yr_raw)
        sem_valid = _strict_semester_label(t.get("semester"))
        raw_t_key = str(t.get("key") or "")

        if yr_valid is None or sem_valid is None or raw_t_key == UNASSIGNED_TERM_KEY:
            for c in t.get("courses", []) or []:
                c_code = str(c.get("code") or "").strip() if isinstance(c, dict) else str(c).strip()
                if not c_code or c_code in seen_codes:
                    continue
                c_obj = c if isinstance(c, dict) else (graph.get("courses_by_code", {}) or {}).get(c_code, {"code": c_code})
                row = _build_option_course_row(c_obj, UNASSIGNED_YEAR_NUM, "Other", UNASSIGNED_TERM_KEY, UNASSIGNED_TERM_LABEL)
                seen_codes.add(c_code)
                unassigned_courses.append(row)
                courses_out.append(row)
            continue

        yr_num = yr_valid
        sem_lbl = _normalize_semester_label(sem_valid)
        t_key = raw_t_key or _term_key(yr_num, sem_lbl)
        t_lbl = t.get("label", _term_label(yr_num, sem_lbl))
        cap_val = round(float(prescribed_caps.get((yr_num, sem_lbl), t.get("total_units") or 0.0)), 1)
        caps_by_key[t_key] = cap_val
        t_courses = []
        for c in t.get("courses", []) or []:
            c_code = str(c.get("code") or "").strip()
            if not c_code:
                continue
            row = _build_option_course_row(c, yr_num, sem_lbl, t_key, t_lbl)
            seen_codes.add(c_code)
            t_courses.append(row)
            courses_out.append(row)
        terms_out.append({
            "key": t_key,
            "year": t.get("year", YEAR_NUM_TO_LABEL.get(yr_num, "")),
            "year_num": yr_num,
            "semester": sem_lbl,
            "label": t_lbl,
            "course_count": len(t_courses),
            "total_units": round(sum(x["units"] for x in t_courses), 1),
            "prescribed_cap": cap_val,
            "courses": t_courses,
        })

    # Route any course in courses_by_code not present in a valid term into Unassigned / Other
    courses_by_code = graph.get("courses_by_code", {}) or {}
    for c_code in sorted(set(courses_by_code.keys()) - seen_codes):
        row = _build_option_course_row(courses_by_code[c_code], UNASSIGNED_YEAR_NUM, "Other", UNASSIGNED_TERM_KEY, UNASSIGNED_TERM_LABEL)
        seen_codes.add(c_code)
        unassigned_courses.append(row)
        courses_out.append(row)

    if unassigned_courses:
        terms_out.append({
            "key": UNASSIGNED_TERM_KEY,
            "year": UNASSIGNED_TERM_LABEL,
            "year_num": UNASSIGNED_YEAR_NUM,
            "semester": "Other",
            "label": UNASSIGNED_TERM_LABEL,
            "course_count": len(unassigned_courses),
            "total_units": round(sum(x["units"] for x in unassigned_courses), 1),
            "prescribed_cap": 0.0,
            "courses": unassigned_courses,
        })

    terms_out.sort(key=lambda t: _term_sort_key(t.get("year_num"), t.get("semester"), str(t.get("key") or "")))

    programs_list = [{"code": p.get("code"), "name": p.get("name")} for p in academic_db.get_all_programs()]

    return {
        "success": True,
        "program_code": canon_prog,
        "program_title": graph.get("program_title", canon_prog),
        "available_programs": programs_list,
        "terms": terms_out,
        "courses": courses_out,
        "year_unit_thresholds": thresholds,
        "prescribed_unit_caps": caps_by_key,
        "extended_regular_caps": {
            "1st Semester": prescribed_caps.get((5, "1st Semester"), 24.0),
            "2nd Semester": prescribed_caps.get((5, "2nd Semester"), 24.0),
            "Midyear Term": prescribed_caps.get((5, "Midyear Term"), 6.0),
        },
        "defaults": {
            "max_residency_years": 6,
            "off_semester_unit_cap": 6.0,
            "final_semester_overload_ceiling": 29.0,
        },
    }
