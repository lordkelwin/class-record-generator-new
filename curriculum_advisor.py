"""
Curriculum Guide AI Agent & Academic Advising Engine.

Provides deterministic, curriculum-grounded academic advising across all engineering
programs directly from PGO-PI-IGA.accdb / Firestore/JSON bundle and academic_catalog.db.
Computes:
  - Complete multi-tier upstream prerequisite & required co-requisite chains
  - Complete multi-tier downstream unlocked / delayed course impact & critical-path depth
  - Year-standing, cumulative unit eligibility, graduating standing, and regular vs. irregular load rules
  - Enrollment eligibility verification ("Can I enroll in W?", "What if I failed/dropped X?")
  - Structured visual flowchart highlighting & interactive badge payloads for the UI

Runs natively on a deterministic local graph-traversal engine — zero external LLM API key,
zero network access, and zero rate-limit dependency.
"""

import os
import re
import logging
from typing import List, Dict, Any, Optional, Set, Tuple

import requests

import curriculum_flowchart

logger = logging.getLogger(__name__)

MAX_REGULAR_LOAD_UNITS = 23.0
MAX_GRADUATING_OVERLOAD_UNITS = 29.0


def normalize_code(code: str) -> str:
    """Normalizes course codes to clean uppercase form with consistent spacing."""
    if not code:
        return ""
    c = re.sub(r"\s+", " ", str(code).strip()).upper()
    m = re.match(r"^([A-Z]{2,5})\s*(\d{2,4}[A-Z]?\*?)$", c)
    if m:
        return f"{m.group(1)} {m.group(2)}"
    return c


def parse_credit_units(units_val: Any) -> float:
    """Extracts numeric credit units from string or float."""
    return curriculum_flowchart.parse_credit_units(units_val)


def _dedupe_preserve(items: List[str]) -> List[str]:
    seen: Set[str] = set()
    out: List[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def extract_course_codes(
    text: str,
    valid_codes: Optional[Set[str]] = None,
    courses: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    """
    Extracts valid course codes from natural-language queries without substring collisions
    or false positives. Handles:
      - Multi-word codes ('Nat Sci 2', 'ECE EL 1', 'EE EL1')
      - Hyphenated codes ('ABE-E1', 'FREE-E1', 'GEOL-E2', 'EM-TS1', 'SE-E1')
      - Trailing asterisk codes ('EE 400*') without colliding with 'EE 400'
      - Compact spacing/case variants ('ee211', 'natsci2', 'math121', 'ee415l')
      - Course-title fallback when no explicit code is present
    """
    if not text:
        return []

    results: List[str] = []
    seen: Set[str] = set()

    if valid_codes:
        # Sort longest codes first so 'EE 400*' matches before 'EE 400' and 'EE 211L' before 'EE 211'
        sorted_codes = sorted([vc for vc in valid_codes if vc], key=lambda s: (-len(s), s))
        occupied_spans: List[Tuple[int, int]] = []
        positioned: List[Tuple[int, str]] = []

        def _overlaps(start: int, end: int) -> bool:
            return any(not (end <= s or start >= e) for s, e in occupied_spans)

        for vc in sorted_codes:
            parts = [re.escape(p) for p in re.split(r"[\s]+", vc.strip()) if p]
            if not parts:
                continue
            trailing_guard = r"(?![A-Za-z0-9])" if vc.endswith("*") else r"(?![A-Za-z0-9*])"
            vc_pat = r"(?<![A-Za-z0-9])" + r"\s*".join(parts) + trailing_guard
            for hit in re.finditer(vc_pat, text, flags=re.IGNORECASE):
                if not _overlaps(hit.start(), hit.end()):
                    occupied_spans.append((hit.start(), hit.end()))
                    positioned.append((hit.start(), vc))

        for _, vc in sorted(positioned, key=lambda x: x[0]):
            if vc not in seen:
                seen.add(vc)
                results.append(vc)

        # Fallback: match exact/distinctive course titles when no course code was named
        if not results and courses:
            q_low = text.lower()
            title_hits: List[Tuple[int, int, str]] = []
            for c in courses:
                title = (c.get("title") or "").strip()
                if len(title) < 6:
                    continue
                t_pat = r"(?<![A-Za-z0-9])" + re.escape(title.lower()) + r"(?![A-Za-z0-9])"
                m = re.search(t_pat, q_low)
                if m:
                    title_hits.append((m.start(), -len(title), c["code"]))
            for _, _, code in sorted(title_hits):
                if code not in seen:
                    seen.add(code)
                    results.append(code)

        return results

    # Generic extraction when no valid_codes set is provided
    pat = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,5}(?:-[A-Za-z0-9]{1,4}|\s*\d{2,4}[A-Za-z]?\*?))(?![A-Za-z0-9])")
    for m in pat.findall(text):
        norm = normalize_code(m)
        if norm not in seen:
            seen.add(norm)
            results.append(norm)
    return results


def _extract_unknown_code_candidates(text: str, valid_codes: Set[str]) -> List[str]:
    """Finds course-code-like tokens in text that do NOT exist in valid_codes."""
    if not text:
        return []
    valid_compact = {curriculum_flowchart.compact_code_key(v) for v in valid_codes}
    pat = re.compile(r"\b([A-Za-z]{2,8}\s*-?\s*\d{2,4}[A-Za-z]?\*?)\b")
    unknowns: List[str] = []
    # Ignore standing/year/unit phrases like "140 units" or "4th"
    ignore_prefixes = {"YEAR", "SEM", "TERM", "UNIT", "UNITS", "TIER", "STEP", "PART", "WEEK", "AY", "SY"}
    for m in pat.findall(text):
        prefix = re.match(r"^([A-Za-z]+)", m.strip())
        if prefix and prefix.group(1).upper() in ignore_prefixes:
            continue
        ck = curriculum_flowchart.compact_code_key(m)
        if ck not in valid_compact:
            clean = normalize_code(m)
            if clean not in unknowns:
                unknowns.append(clean)
    return unknowns


def _resolve_course_from_history(
    query: str,
    history: Optional[List[Dict[str, str]]],
    valid_codes: Set[str],
    courses: List[Dict[str, Any]],
) -> List[str]:
    """Resolves pronouns ('it', 'this course', 'that subject') from recent conversation history."""
    if not history:
        return []
    q_low = (query or "").lower()
    pronoun_pat = re.compile(r"\b(it|this course|that course|this subject|that subject|same course)\b")
    if not pronoun_pat.search(q_low):
        return []
    for msg in reversed(history):
        content = str((msg or {}).get("content") or "")
        found = extract_course_codes(content, valid_codes=valid_codes, courses=courses)
        if found:
            return [found[0]]
    return []


def _extract_units_passed(text: str) -> Optional[float]:
    """Extracts user-stated completed credit units from natural language."""
    if not text:
        return None
    patterns = [
        r"(?:have|with|passed|earned|completed|finished|got|accumulated)\s+(?:a\s+total\s+of\s+)?(\d+(?:\.\d+)?)\s*(?:credit\s+)?units?",
        r"(\d+(?:\.\d+)?)\s*(?:credit\s+)?units?\s*(?:passed|completed|earned|finished|so\s+far)",
    ]
    for pat in patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            return float(m.group(1))
    return None


def _extract_mentioned_year_standing(text: str) -> Optional[Tuple[int, bool]]:
    """
    Extracts mentioned year standing as (year_num, is_graduating).
    Returns None if no specific year standing is mentioned.
    """
    if not text:
        return None
    low = text.lower()
    if "graduating" in low:
        return (4, True)
    if re.search(r"\b(4th|fourth|senior)\s*(?:year)?\s*(?:standing|level|student)?\b", low):
        return (4, False)
    if re.search(r"\b(3rd|third|junior)\s*(?:year)?\s*(?:standing|level|student)?\b", low):
        return (3, False)
    if re.search(r"\b(2nd|second|sophomore)\s*(?:year)?\s*(?:standing|level|student)?\b", low):
        return (2, False)
    if re.search(r"\b(1st|first|freshman)\s*(?:year)?\s*(?:standing|level|student)?\b", low):
        return (1, False)
    return None


def _standing_label(year_num: int, is_graduating: bool = False) -> str:
    if is_graduating:
        return "Graduating Standing"
    return {
        1: "1st Year Standing",
        2: "2nd Year Standing",
        3: "3rd Year Standing",
        4: "4th Year Standing",
    }.get(year_num, "1st Year Standing")


def _compute_standing_from_units(units_passed: float, thresholds: Dict[str, Any]) -> Dict[str, Any]:
    """Evaluates standing tier from cumulative units passed against curriculum unit thresholds."""
    y2 = float(thresholds.get("2nd_year_min_units", 45.0))
    y3 = float(thresholds.get("3rd_year_min_units", 95.0))
    y4 = float(thresholds.get("4th_year_min_units", 145.0))
    grad = float(thresholds.get("graduating_min_units", max(y4, 165.0)))
    total = float(thresholds.get("total_program_units", 192.0)) or 192.0

    if units_passed >= grad:
        year_num, is_grad = 4, True
        next_label, units_to_next = "Program Completion / Graduation", max(0.0, round(total - units_passed, 1))
    elif units_passed >= y4:
        year_num, is_grad = 4, False
        next_label, units_to_next = "Graduating Standing", max(0.0, round(grad - units_passed, 1))
    elif units_passed >= y3:
        year_num, is_grad = 3, False
        next_label, units_to_next = "4th Year Standing", max(0.0, round(y4 - units_passed, 1))
    elif units_passed >= y2:
        year_num, is_grad = 2, False
        next_label, units_to_next = "3rd Year Standing", max(0.0, round(y3 - units_passed, 1))
    else:
        year_num, is_grad = 1, False
        next_label, units_to_next = "2nd Year Standing", max(0.0, round(y2 - units_passed, 1))

    return {
        "units_passed": round(units_passed, 1),
        "current_year_num": year_num,
        "is_graduating": is_grad,
        "current_standing": _standing_label(year_num, is_grad),
        "completion_pct": round(min(100.0, (units_passed / total) * 100.0), 1),
        "remaining_to_graduate": max(0.0, round(total - units_passed, 1)),
        "next_milestone": next_label,
        "units_to_next_milestone": units_to_next,
    }


def _make_badge(
    code: str,
    graph: Dict[str, Any],
    category: str,
    label: str,
    tier: Optional[int] = None,
    reason: str = "",
) -> Dict[str, Any]:
    c = graph["courses_by_code"].get(code, {})
    return {
        "code": code,
        "title": c.get("title", ""),
        "category": category,
        "label": label,
        "tier": tier,
        "units": parse_credit_units(c.get("credit_units")) if c else 0.0,
        "term": c.get("term_label") or f"{c.get('year_level', '')} · {c.get('semester', '')}".strip(" ·"),
        "reason": reason,
    }


def _empty_upstream_chain(course_code: Optional[str] = None) -> Dict[str, Any]:
    return {
        "course": course_code,
        "direct_prerequisites": [],
        "direct_corequisites": [],
        "required_corequisites": [],
        "transitive_prerequisites": [],
        "all_codes": [],
        "tiers": [],
        "max_depth": 0,
        "critical_path": [],
    }


def _empty_downstream_chain(sources: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "sources": list(sources or []),
        "direct_downstream": [],
        "transitive_downstream": [],
        "all_codes": [],
        "tiers": [],
        "reasons": {},
        "critical_path_depth": 0,
        "critical_path": [],
        "estimated_delay_semesters": 0,
        "total_impacted_units": 0.0,
    }


def find_all_downstream_blocked(
    failed_codes: List[str],
    courses_by_code: Dict[str, Dict[str, Any]],
    program_code: str = "BSEE",
    include_same_term_coreqs: bool = False,
) -> Tuple[Set[str], Dict[str, List[str]]]:
    """
    Recursively discovers all courses blocked (directly and transitively) by failed/dropped courses.
    Preserves backward-compatible signature while using the cycle-safe directed graph traversal engine.
    """
    # Build lightweight graph from courses_by_code so unit tests passing custom dicts also work cleanly
    terms_stub: List[Dict[str, Any]] = []
    flowchart_stub = {
        "program_code": program_code,
        "program_title": program_code,
        "courses": list(courses_by_code.values()),
        "terms": terms_stub,
    }
    # Ensure postrequisites / required_corequisites / dependent_corequisites exist on custom dicts
    by_compact = {curriculum_flowchart.compact_code_key(k): v for k, v in courses_by_code.items()}
    for c in flowchart_stub["courses"]:
        c.setdefault("prerequisites", [])
        c.setdefault("corequisites", [])
        c.setdefault("postrequisites", [])
        c.setdefault("required_corequisites", [])
        c.setdefault("dependent_corequisites", [])
    for c in flowchart_stub["courses"]:
        for p in c["prerequisites"]:
            pc = by_compact.get(curriculum_flowchart.compact_code_key(p))
            if pc and c["code"] not in pc["postrequisites"]:
                pc["postrequisites"].append(c["code"])
        if not c["required_corequisites"]:
            for co in c["corequisites"]:
                coc = by_compact.get(curriculum_flowchart.compact_code_key(co))
                if coc:
                    if curriculum_flowchart._is_lab_of(c["code"], coc["code"], c.get("title", ""), coc.get("title", "")):
                        c["required_corequisites"].append(coc["code"])
                    elif len(c["prerequisites"]) == 0 and len(coc["prerequisites"]) > 0:
                        c["required_corequisites"].append(coc["code"])
        for rco in c["required_corequisites"]:
            rcoc = by_compact.get(curriculum_flowchart.compact_code_key(rco))
            if rcoc and c["code"] not in rcoc["dependent_corequisites"]:
                rcoc["dependent_corequisites"].append(c["code"])

    graph = curriculum_flowchart.build_curriculum_graph(program_code, flowchart_data=flowchart_stub)
    down = curriculum_flowchart.trace_downstream_chain(
        failed_codes, graph, include_same_term_coreqs=include_same_term_coreqs
    )
    return set(down["all_codes"]), down["reasons"]


def determine_next_term(term_key: str, terms: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Finds the chronological next term in the curriculum roadmap."""
    keys_order = [t["key"] for t in terms]
    if term_key not in keys_order:
        standard = ["Y1S1", "Y1S2", "Y1Mid", "Y2S1", "Y2S2", "Y2Mid", "Y3S1", "Y3S2", "Y3Mid", "Y4S1", "Y4S2"]
        if term_key in standard:
            idx = standard.index(term_key)
            for next_k in standard[idx + 1:]:
                match = next((t for t in terms if t["key"] == next_k), None)
                if match:
                    return match
        return None

    idx = keys_order.index(term_key)
    if idx + 1 < len(terms):
        return terms[idx + 1]
    return None


def analyze_failed_courses(
    failed_codes: List[str],
    program_code: str = "BSEE",
    is_drop: bool = False,
) -> Dict[str, Any]:
    """
    Core Advising Engine for Failed or Dropped Course Scenarios:
    Computes exact multi-tier blocked courses, critical-path delay depth,
    eligible next-term courses, standing/load impacts, retake priorities,
    and structured visual highlight + interactive badge metadata.
    """
    flowchart_data = curriculum_flowchart.get_curriculum_flowchart_data(program_code)
    graph = curriculum_flowchart.build_curriculum_graph(program_code, flowchart_data=flowchart_data)
    terms = flowchart_data.get("terms", [])
    courses_by_code = graph["courses_by_code"]

    matched_failed: List[Dict[str, Any]] = []
    failed_keys: List[str] = []
    for fc in failed_codes:
        canon = curriculum_flowchart.resolve_course_code(fc, graph)
        if canon and canon not in failed_keys:
            failed_keys.append(canon)
            matched_failed.append(courses_by_code[canon])

    if not matched_failed:
        return {
            "intent": "failed_course_not_found",
            "message": f"Could not find course '{', '.join(failed_codes)}' in the {program_code} curriculum graph.",
            "highlight_action": {"blocked": [], "eligible": [], "retake": []},
        }

    primary_code = failed_keys[0]
    failed_set = set(failed_keys)

    # Trace complete multi-tier downstream impact + upstream chain of primary failed course
    downstream = curriculum_flowchart.trace_downstream_chain(
        failed_keys, graph, include_same_term_coreqs=is_drop
    )
    upstream = curriculum_flowchart.trace_upstream_chain(
        primary_code, graph, include_coreq_prereqs=True
    )

    blocked_codes_set = set(downstream["all_codes"])
    reasons_map = downstream["reasons"]
    tier_lookup: Dict[str, int] = {}
    for t_obj in downstream["tiers"]:
        for c_code in t_obj["courses"]:
            tier_lookup[c_code] = t_obj["tier"]

    # Determine highest chronological term among failed courses to pinpoint next target term
    term_rank = graph["term_rank_by_key"]
    highest_term_key = terms[0]["key"] if terms else "Y1S1"
    highest_rank = -1
    for fc in matched_failed:
        tk = fc.get("term_key", "")
        r = term_rank.get(tk, -1)
        if r > highest_rank:
            highest_rank = r
            highest_term_key = tk

    next_term = determine_next_term(highest_term_key, terms)
    if not next_term and terms:
        next_term = terms[-1]

    # Evaluate every course in the upcoming target term
    target_term_courses = next_term.get("courses", []) if next_term else []
    blocked_in_target: List[Dict[str, Any]] = []
    eligible_in_target: List[Dict[str, Any]] = []

    for tc in target_term_courses:
        tc_code = tc["code"]
        if tc_code in failed_set:
            continue
        u_val = parse_credit_units(tc.get("credit_units"))
        if tc_code in blocked_codes_set:
            blocked_in_target.append({
                "code": tc_code,
                "title": tc.get("title", ""),
                "credit_units": u_val,
                "tier": tier_lookup.get(tc_code, 1),
                "reasons": reasons_map.get(tc_code, ["Prerequisite unfulfilled"]),
            })
        else:
            eligible_in_target.append({
                "code": tc_code,
                "title": tc.get("title", ""),
                "credit_units": u_val,
                "prerequisites": tc.get("prerequisites", []),
                "corequisites": tc.get("corequisites", []),
                "year_level_requirement": tc.get("year_level_requirement", ""),
            })

    # Other cascading future blocked courses outside the immediate next term
    target_blocked_set = {b["code"] for b in blocked_in_target}
    future_blocked: List[Dict[str, Any]] = []
    for bc in downstream["all_codes"]:
        if bc not in target_blocked_set:
            b_course = courses_by_code.get(bc, {})
            future_blocked.append({
                "code": bc,
                "title": b_course.get("title", ""),
                "year_level": b_course.get("year_level", ""),
                "semester": b_course.get("semester", ""),
                "term_label": b_course.get("term_label", ""),
                "credit_units": parse_credit_units(b_course.get("credit_units")),
                "tier": tier_lookup.get(bc, 2),
                "reasons": reasons_map.get(bc, []),
            })

    # Per-course retake prioritization ranked by individual downstream critical-path impact
    retake_list: List[Dict[str, Any]] = []
    retake_units_total = 0.0
    for fc in matched_failed:
        u = parse_credit_units(fc.get("credit_units"))
        retake_units_total += u
        indiv_down = curriculum_flowchart.trace_downstream_chain(
            [fc["code"]], graph, include_same_term_coreqs=is_drop
        )
        indiv_count = len(indiv_down["all_codes"])
        indiv_depth = indiv_down["critical_path_depth"]
        priority = "CRITICAL" if indiv_depth >= 2 or indiv_count >= 3 else ("HIGH" if indiv_count > 0 else "NORMAL")
        retake_list.append({
            "code": fc["code"],
            "title": fc["title"],
            "credit_units": u,
            "year_level": fc.get("year_level"),
            "semester": fc.get("semester"),
            "direct_postrequisites": indiv_down["direct_downstream"],
            "total_downstream_blocked": indiv_count,
            "critical_path_depth": indiv_depth,
            "critical_path": indiv_down["critical_path"],
            "priority": priority,
        })
    retake_list.sort(key=lambda r: (-r["critical_path_depth"], -r["total_downstream_blocked"], r["code"]))

    eligible_units_total = round(sum(c["credit_units"] for c in eligible_in_target), 1)
    retake_units_total = round(retake_units_total, 1)
    recommended_total_units = round(retake_units_total + eligible_units_total, 1)
    max_regular_load = MAX_REGULAR_LOAD_UNITS
    is_overloaded = recommended_total_units > max_regular_load

    # Standing & Graduation Delay Assessment
    thresholds = (flowchart_data.get("stats", {}) or {}).get("year_unit_thresholds", {})
    highest_blocked_year = max(
        [courses_by_code[bc].get("year_num", 1) for bc in downstream["all_codes"] if bc in courses_by_code] or [0]
    )
    delays_graduation = highest_blocked_year == 4 or downstream["critical_path_depth"] >= 2
    standing_eval = {
        "student_status": "Irregular Student (With Back-Subject / Retake)" if failed_keys else "Regular Student",
        "delays_graduation": delays_graduation,
        "critical_path_depth": downstream["critical_path_depth"],
        "estimated_delay_semesters": downstream["estimated_delay_semesters"],
        "total_impacted_units": downstream["total_impacted_units"],
        "max_regular_load": max_regular_load,
        "recommended_load": recommended_total_units,
        "overloaded": is_overloaded,
        "regular_vs_irregular_note": (
            f"Irregular load exceeds the {max_regular_load:.1f}-unit regular cap; prioritize CRITICAL prerequisite retakes first and defer non-prerequisite GE/elective courses."
            if is_overloaded else
            f"Irregular load ({recommended_total_units:.1f} units) fits cleanly within the {max_regular_load:.1f}-unit regular cap."
        ),
        "year_thresholds": thresholds,
    }

    # Build advising narrative markdown
    action_word = "Dropped" if is_drop else "Failed"
    action_verb = "Dropping" if is_drop else "Failing"
    lines: List[str] = []
    failed_titles = ", ".join([f"**{f['code']}** ({f['title']})" for f in matched_failed])
    lines.append(f"### 📋 Academic Advising Report: {action_word} Course Impact\n")
    lines.append(f"**Program:** {flowchart_data.get('program_title')} (`{program_code}`)\n")
    lines.append(f"**{action_word} Course(s):** {failed_titles}\n")

    if downstream["critical_path"]:
        path_str = " → ".join(downstream["critical_path"])
        lines.append(
            f"**Critical Path Impact:** `{path_str}` "
            f"(**Depth: {downstream['critical_path_depth']} tier(s)** · "
            f"**{len(downstream['all_codes'])} total impacted course(s)** · "
            f"**{downstream['total_impacted_units']:.1f} units**)\n"
        )

    if is_drop and downstream.get("same_term_coreqs_affected"):
        co_str = ", ".join([f"**{c}**" for c in downstream["same_term_coreqs_affected"]])
        lines.append(f"⚠️ **Concurrent Co-requisite Drop Rule:** Dropping {', '.join(failed_keys)} also impacts concurrent co-requisite(s): {co_str} (must be dropped or coordinated with the instructor/chair).\n")
    elif not is_drop and downstream.get("same_term_coreqs_affected"):
        co_str = ", ".join([f"**{c}**" for c in downstream["same_term_coreqs_affected"]])
        lines.append(f"ℹ️ **Same-Term Co-requisite Note:** {co_str} is paired concurrently with {', '.join(failed_keys)}. If you also failed/did not complete {co_str}, retake both together.\n")

    # 1. Blocked Courses in Upcoming Term
    next_label = next_term.get("label", "Next Semester") if next_term else "Next Semester"
    lines.append(f"#### ⛔ 1. Blocked Courses for Upcoming Term ({next_label})")
    if blocked_in_target:
        lines.append(f"You **cannot enroll** in **{len(blocked_in_target)} course(s)** next term because prerequisite or co-requisite chains are unfulfilled:\n")
        for b in blocked_in_target:
            reason_str = "; ".join(b["reasons"])
            lines.append(f"- 🔴 **{b['code']}**: {b['title']} (*{b['credit_units']:.1f} units · Tier {b['tier']}*) — `{reason_str}`")
    else:
        lines.append(f"Good news! None of the courses directly scheduled in **{next_label}** require {', '.join(failed_keys)} as an immediate prerequisite.")

    # Multi-tier downstream cascade summary
    if future_blocked:
        lines.append(f"\n#### 📉 Multi-Tier Downstream Cascading Impact ({len(future_blocked)} Future Course(s))")
        for t_obj in downstream["tiers"]:
            tier_future = [c for c in t_obj["courses"] if c not in target_blocked_set]
            if tier_future:
                preview = ", ".join(tier_future[:8]) + (f" (+{len(tier_future) - 8} more)" if len(tier_future) > 8 else "")
                lines.append(f"- **Tier {t_obj['tier']}** ({len(tier_future)}): `{preview}`")
        if delays_graduation:
            lines.append(f"- ⚠️ **Graduation & Standing Warning:** {action_verb} {', '.join(failed_keys)} cascades into **4th Year / Capstone / Terminal** subjects (critical-path depth: **{downstream['critical_path_depth']}**). Retake immediately to minimize graduation delay.")

    # 2. Eligible Courses in Upcoming Term
    lines.append(f"\n#### ✅ 2. Eligible Courses You Can Take ({next_label})")
    if eligible_in_target:
        lines.append(f"You **are cleared and eligible** to enroll in **{len(eligible_in_target)} course(s)** ({eligible_units_total:.1f} units total) whose prerequisites and standing are satisfied:\n")
        for e in eligible_in_target:
            lines.append(f"- 🟢 **{e['code']}**: {e['title']} (*{e['credit_units']:.1f} units*)")
    else:
        lines.append(f"No regular courses in **{next_label}** have all prerequisites satisfied right now.")

    # 3. Retake Priority & Regular vs. Irregular Study Load Guidance
    lines.append("\n#### 💡 3. Retake Priority & Irregular Load Guidance")
    for idx, r in enumerate(retake_list, start=1):
        lines.append(
            f"- 🔄 **Priority #{idx} [{r['priority']}] — Retake {r['code']}** (*{r['credit_units']:.1f} units*): "
            f"Unlocks **{len(r['direct_postrequisites'])} direct** and **{r['total_downstream_blocked']} total downstream course(s)** "
            f"(critical-path depth: **{r['critical_path_depth']}**)."
        )

    lines.append(f"\n**Suggested Study Load for {next_label} (Irregular Standing):**")
    lines.append(f"- **Retake Back-Subject(s):** {retake_units_total:.1f} units")
    lines.append(f"- **Eligible Regular Courses:** {eligible_units_total:.1f} units")
    lines.append(f"- **Combined Recommended Load:** **{recommended_total_units:.1f} units** (Maximum regular load: {max_regular_load:.1f} units)")

    if is_overloaded:
        lines.append(f"- ⚠️ *Load Limit Advisory:* Combined load ({recommended_total_units:.1f} units) exceeds the **{max_regular_load:.1f}-unit** regular semester cap. Keep your CRITICAL prerequisite retake(s) and defer 1–2 non-prerequisite GE/elective courses, or consult your Program Head for load balancing.")
    else:
        lines.append(f"- ✅ *Healthy Study Load:* Combined load ({recommended_total_units:.1f} units) fits comfortably within the **{max_regular_load:.1f}-unit** regular semester cap.")

    all_blocked_list = _dedupe_preserve([b["code"] for b in blocked_in_target] + [f["code"] for f in future_blocked])
    all_eligible_list = _dedupe_preserve([e["code"] for e in eligible_in_target])
    all_retake_list = _dedupe_preserve([r["code"] for r in retake_list])

    # Build interactive advisor badges for UI drawer
    advisor_badges: List[Dict[str, Any]] = []
    for r in retake_list:
        advisor_badges.append(
            _make_badge(
                r["code"], graph, "retake", f"Retake · {r['priority']}",
                tier=0,
                reason=f"Unlocks {r['total_downstream_blocked']} downstream course(s), depth {r['critical_path_depth']}",
            )
        )
    for b in blocked_in_target:
        advisor_badges.append(
            _make_badge(
                b["code"], graph, "blocked", f"Blocked Next Term · Tier {b['tier']}",
                tier=b["tier"],
                reason="; ".join(b["reasons"]),
            )
        )
    for e in eligible_in_target:
        advisor_badges.append(
            _make_badge(
                e["code"], graph, "eligible", "Eligible Next Term",
                tier=1,
                reason="Prerequisites and standing satisfied",
            )
        )
    for fb in future_blocked:
        advisor_badges.append(
            _make_badge(
                fb["code"], graph, "blocked", f"Delayed · Tier {fb['tier']}",
                tier=fb["tier"],
                reason="; ".join(fb["reasons"]),
            )
        )

    highlight_courses = _dedupe_preserve(all_retake_list + all_blocked_list + all_eligible_list)
    highlight_action = {
        "blocked": all_blocked_list,
        "eligible": all_eligible_list,
        "retake": all_retake_list,
        "failed": list(failed_keys),
        "target": list(failed_keys),
        "prereqs": upstream["all_codes"],
        "coreqs": upstream["direct_corequisites"],
        "postreqs": all_blocked_list,
        "upstream": upstream["all_codes"],
        "downstream": all_blocked_list,
        "primary_course": primary_code,
    }

    return {
        "success": True,
        "intent": "failed_course_impact",
        "program_code": program_code,
        "primary_course": primary_code,
        "failed_courses": matched_failed,
        "target_term": next_term,
        "blocked_courses_target": blocked_in_target,
        "future_blocked_courses": future_blocked,
        "eligible_courses_target": eligible_in_target,
        "retake_recommendations": retake_list,
        "study_load": {
            "eligible_units": eligible_units_total,
            "retake_units": retake_units_total,
            "recommended_total_units": recommended_total_units,
            "max_regular_load": max_regular_load,
            "overloaded": is_overloaded,
        },
        "standing_evaluation": standing_eval,
        "upstream_chain": upstream,
        "downstream_chain": downstream,
        "highlight_courses": highlight_courses,
        "eligible_courses": all_eligible_list,
        "blocked_courses": all_blocked_list,
        "advisor_badges": advisor_badges,
        "highlight_action": highlight_action,
        "advice_markdown": "\n".join(lines),
    }


def analyze_enrollment_eligibility(
    target_code: str,
    program_code: str = "BSEE",
    failed_codes: Optional[List[str]] = None,
    passed_codes: Optional[List[str]] = None,
    units_passed: Optional[float] = None,
    stated_year_standing: Optional[Tuple[int, bool]] = None,
) -> Dict[str, Any]:
    """
    Verifies whether a student can enroll in a specific target course W, checking:
      1. Complete multi-tier upstream prerequisite & required co-requisite chain of W
      2. Explicit failed/unpassed blockers along W's upstream chain
      3. Year-standing & minimum cumulative unit rules (e.g. 2nd/3rd/4th/Graduating standing, 140-unit rule)
    """
    flowchart_data = curriculum_flowchart.get_curriculum_flowchart_data(program_code)
    graph = curriculum_flowchart.build_curriculum_graph(program_code, flowchart_data=flowchart_data)
    canon = curriculum_flowchart.resolve_course_code(target_code, graph)
    if not canon:
        return {
            "intent": "course_not_found",
            "message": f"Course '{target_code}' was not found in the {program_code} curriculum.",
            "highlight_action": {"blocked": [], "eligible": [], "retake": []},
        }

    course = graph["courses_by_code"][canon]
    upstream = curriculum_flowchart.trace_upstream_chain(canon, graph, include_coreq_prereqs=True)
    downstream = curriculum_flowchart.trace_downstream_chain([canon], graph, include_same_term_coreqs=False)
    thresholds = (flowchart_data.get("stats", {}) or {}).get("year_unit_thresholds", {})

    resolved_failed = [
        c for c in (curriculum_flowchart.resolve_course_code(fc, graph) for fc in (failed_codes or []))
        if c and c != canon
    ]
    resolved_passed = [
        c for c in (curriculum_flowchart.resolve_course_code(pc, graph) for pc in (passed_codes or []))
        if c and c != canon
    ]

    # Required upstream gates: all upstream prerequisites + required concurrent co-requisites
    all_upstream_gates = set(upstream.get("all_required_including_coreqs") or upstream["all_codes"])
    direct_prereqs = upstream["direct_prerequisites"]
    req_coreqs = upstream["required_corequisites"]
    transitive_prereqs = upstream["transitive_prerequisites"]

    blocking_failed = [fc for fc in resolved_failed if fc in all_upstream_gates]
    non_blocking_failed = [fc for fc in resolved_failed if fc not in all_upstream_gates]

    # Check standing & unit rules
    req_min_year = int(course.get("standing_min_year") or 1)
    req_min_units = course.get("standing_min_units")
    req_graduating = bool(course.get("is_graduating_required"))
    standing_blockers: List[str] = []
    standing_eval: Dict[str, Any] = {
        "required_standing": course.get("year_level_requirement", "1st Year Standing / Regular Standing"),
        "required_min_year": req_min_year,
        "required_min_units": req_min_units,
        "is_graduating_required": req_graduating,
        "max_regular_load": MAX_REGULAR_LOAD_UNITS,
        "year_thresholds": thresholds,
    }

    if units_passed is not None:
        unit_eval = _compute_standing_from_units(units_passed, thresholds)
        standing_eval.update(unit_eval)
        if req_min_units is not None:
            if units_passed < req_min_units:
                standing_blockers.append(
                    f"Requires at least **{req_min_units:.0f} completed units** (you currently have **{units_passed:.1f} units**, short by **{req_min_units - units_passed:.1f} units**)."
                )
        elif req_graduating and not unit_eval["is_graduating"]:
            standing_blockers.append(
                f"Requires **Graduating Standing** (~{thresholds.get('graduating_min_units', 165):.0f}+ units); with {units_passed:.1f} units you hold **{unit_eval['current_standing']}**."
            )
        elif unit_eval["current_year_num"] < req_min_year:
            standing_blockers.append(
                f"Requires **{course.get('year_level_requirement')}**; with {units_passed:.1f} units you hold **{unit_eval['current_standing']}**."
            )

    if stated_year_standing is not None:
        st_year, st_grad = stated_year_standing
        standing_eval["stated_standing"] = _standing_label(st_year, st_grad)
        if req_graduating and not st_grad:
            standing_blockers.append(
                f"Requires **Graduating Standing**, whereas you stated **{_standing_label(st_year, st_grad)}**."
            )
        elif st_year < req_min_year:
            standing_blockers.append(
                f"Requires **{course.get('year_level_requirement')}**, whereas you stated **{_standing_label(st_year, st_grad)}**."
            )

    # Check if user explicitly listed passed courses and missed any direct/upstream prerequisite
    missing_from_passed: List[str] = []
    if resolved_passed:
        passed_set = set(resolved_passed)
        # Only check direct prerequisites against an explicit passed list if they didn't list all prior courses
        missing_from_passed = [p for p in direct_prereqs if p not in passed_set]

    # Determine eligibility verdict
    is_blocked = bool(blocking_failed or standing_blockers)
    has_evidence = bool(resolved_failed or resolved_passed or units_passed is not None or stated_year_standing is not None)

    if is_blocked:
        verdict = "NOT_ELIGIBLE"
        verdict_banner = f"⛔ **NOT ELIGIBLE (Blocked)** — You cannot enroll in **{canon}** yet."
    elif has_evidence and not missing_from_passed:
        verdict = "ELIGIBLE"
        verdict_banner = f"✅ **ELIGIBLE** — Based on the conditions stated, you are cleared to enroll in **{canon}**" + (
            f" (take concurrently with {', '.join(req_coreqs)})." if req_coreqs else "."
        )
    elif not upstream["all_codes"] and not req_coreqs and req_min_year == 1:
        verdict = "ELIGIBLE"
        verdict_banner = f"✅ **ELIGIBLE (Direct Entry Course)** — **{canon}** has no prerequisite courses and only requires 1st Year / Regular Standing."
    else:
        verdict = "CONDITIONAL"
        verdict_banner = f"📋 **ELIGIBILITY CHECKLIST** — You can enroll in **{canon}** once all standing, prerequisite, and co-requisite gates below are met."

    lines: List[str] = [
        f"### 🎓 Enrollment Eligibility Check: **{canon}** — {course.get('title', '')}\n",
        f"**Program:** {flowchart_data.get('program_title')} (`{program_code}`)",
        f"**Placement & Units:** {course.get('year_level')} · {course.get('semester')} • {course.get('credit_units')} ({course.get('lec_lab')})",
        f"**Standing Requirement:** 🎓 **{course.get('year_level_requirement')}**\n",
        verdict_banner,
    ]

    if blocking_failed:
        lines.append("\n#### ⛔ Blocking Unpassed Prerequisite(s):")
        for bf in blocking_failed:
            bf_c = graph["courses_by_code"].get(bf, {})
            lines.append(f"- 🔴 **{bf}** ({bf_c.get('title', '')}) is in the required upstream prerequisite chain of **{canon}** and must be passed first.")

    if non_blocking_failed:
        lines.append("\n#### ✅ Non-Blocking Failed Course(s) Mentioned:")
        for nbf in non_blocking_failed:
            lines.append(f"- 🟢 Failing **{nbf}** does **not** directly or transitively block **{canon}**.")

    if standing_blockers:
        lines.append("\n#### 🎓 Standing / Unit Eligibility Blockers:")
        for sb in standing_blockers:
            lines.append(f"- 🔴 {sb}")

    lines.append("\n#### ⬆️ Complete Upstream Requirements for " + canon + ":")
    if direct_prereqs:
        lines.append(f"- **Direct Prerequisites (Tier 1):** " + ", ".join(f"**{p}**" for p in direct_prereqs))
    else:
        lines.append("- **Direct Prerequisites (Tier 1):** *None directly listed*")

    if req_coreqs:
        lines.append(f"- **Required Concurrent Co-requisites:** " + ", ".join(f"**{co}**" for co in req_coreqs) + " *(must be enrolled simultaneously or passed previously)*")

    if transitive_prereqs:
        lines.append(f"- **Transitive Multi-Tier Prerequisites ({len(transitive_prereqs)} total):**")
        for t_obj in upstream["tiers"]:
            if t_obj["tier"] >= 2:
                lines.append(f"  - **Tier {t_obj['tier']}:** `{', '.join(t_obj['courses'])}`")

    if upstream["critical_path"]:
        lines.append(f"- **Longest Prerequisite Path (Depth {upstream['max_depth']}):** `{' → '.join(upstream['critical_path'])}`")

    if downstream["all_codes"]:
        lines.append(
            f"\n#### ⬇️ Courses Unlocked After Passing {canon}:\n"
            f"- Unlocks **{len(downstream['direct_downstream'])} direct** and **{len(downstream['all_codes'])} total downstream course(s)** "
            f"(critical-path depth: **{downstream['critical_path_depth']}**)."
        )

    # Highlight & Badges
    eligible_courses: List[str] = []
    blocked_courses: List[str] = []
    retake_courses: List[str] = list(blocking_failed)
    advisor_badges: List[Dict[str, Any]] = []

    if verdict == "NOT_ELIGIBLE":
        blocked_courses.append(canon)
        advisor_badges.append(
            _make_badge(
                canon, graph, "blocked", "Not Eligible · Blocked",
                tier=0,
                reason="; ".join(
                    [f"Blocked by unpassed {b}" for b in blocking_failed] + standing_blockers
                ),
            )
        )
        for bf in blocking_failed:
            advisor_badges.append(
                _make_badge(bf, graph, "retake", "Blocking Prerequisite · Retake", tier=1, reason=f"Must pass before {canon}")
            )
    elif verdict == "ELIGIBLE":
        eligible_courses.append(canon)
        advisor_badges.append(
            _make_badge(canon, graph, "eligible", "Eligible to Enroll", tier=0, reason="Prerequisites and standing cleared")
        )
    else:
        eligible_courses.append(canon)
        advisor_badges.append(
            _make_badge(canon, graph, "target", "Target Course", tier=0, reason=f"Requires {course.get('year_level_requirement')}")
        )

    for p in direct_prereqs:
        if p not in blocking_failed:
            advisor_badges.append(
                _make_badge(p, graph, "prerequisite", "Direct Prerequisite · Tier 1", tier=1, reason=f"Must pass before {canon}")
            )
    for co in req_coreqs:
        if co not in blocking_failed:
            advisor_badges.append(
                _make_badge(co, graph, "corequisite", "Required Co-requisite", tier=1, reason=f"Take concurrently with {canon}")
            )
    for tp in transitive_prereqs:
        if tp not in blocking_failed:
            t_num = next((t["tier"] for t in upstream["tiers"] if tp in t["courses"]), 2)
            advisor_badges.append(
                _make_badge(tp, graph, "prerequisite", f"Upstream Prerequisite · Tier {t_num}", tier=t_num, reason=f"Transitive requirement for {canon}")
            )

    upstream_non_blocking = [c for c in upstream["all_codes"] if c not in blocking_failed]
    highlight_courses = _dedupe_preserve([canon] + blocking_failed + req_coreqs + upstream_non_blocking)
    highlight_action = {
        "blocked": _dedupe_preserve(blocked_courses),
        "eligible": _dedupe_preserve(eligible_courses + (upstream_non_blocking if verdict != "NOT_ELIGIBLE" else [])),
        "retake": _dedupe_preserve(retake_courses),
        "failed": _dedupe_preserve(resolved_failed),
        "target": [canon],
        "prereqs": upstream["all_codes"],
        "coreqs": upstream["direct_corequisites"],
        "postreqs": downstream["all_codes"],
        "upstream": upstream["all_codes"],
        "downstream": downstream["all_codes"],
        "primary_course": canon,
    }

    return {
        "success": True,
        "intent": "enrollment_eligibility",
        "verdict": verdict,
        "eligible": verdict == "ELIGIBLE",
        "program_code": program_code,
        "primary_course": canon,
        "course": course,
        "standing_evaluation": standing_eval,
        "upstream_chain": upstream,
        "downstream_chain": downstream,
        "highlight_courses": highlight_courses,
        "eligible_courses": _dedupe_preserve(eligible_courses),
        "blocked_courses": _dedupe_preserve(blocked_courses),
        "advisor_badges": advisor_badges,
        "highlight_action": highlight_action,
        "advice_markdown": "\n".join(lines),
    }


def analyze_prerequisite_inquiry(
    course_code: str,
    program_code: str = "BSEE",
    focus_downstream: bool = False,
) -> Dict[str, Any]:
    """
    Answers complete multi-tier prerequisite, co-requisite, standing, and downstream
    unlocked-course inquiries for a specific course.
    """
    flowchart_data = curriculum_flowchart.get_curriculum_flowchart_data(program_code)
    graph = curriculum_flowchart.build_curriculum_graph(program_code, flowchart_data=flowchart_data)
    canon = curriculum_flowchart.resolve_course_code(course_code, graph)
    if not canon:
        return {
            "intent": "course_not_found",
            "message": f"Course '{course_code}' was not found in the {program_code} curriculum.",
            "highlight_action": {"blocked": [], "eligible": [], "retake": []},
        }

    details = dict(graph["courses_by_code"][canon])
    upstream = curriculum_flowchart.trace_upstream_chain(canon, graph, include_coreq_prereqs=True)
    downstream = curriculum_flowchart.trace_downstream_chain([canon], graph, include_same_term_coreqs=False)
    details["upstream_chain"] = upstream
    details["downstream_chain"] = downstream

    direct_prereqs = upstream["direct_prerequisites"]
    transitive_prereqs = upstream["transitive_prerequisites"]
    direct_coreqs = upstream["direct_corequisites"]
    req_coreqs = upstream["required_corequisites"]
    direct_postreqs = downstream["direct_downstream"]
    transitive_postreqs = downstream["transitive_downstream"]

    lines: List[str] = []
    lines.append(f"### 🔍 Course Dependency Inspector: **{canon}**\n")
    lines.append(f"**Title:** {details.get('title')}")
    lines.append(f"**Program:** {flowchart_data.get('program_title')} (`{program_code}`)")
    lines.append(f"**Curriculum Placement:** {details.get('year_level')} • {details.get('semester')}")
    lines.append(f"**Credit Units:** {details.get('credit_units')} ({details.get('lec_lab', 'Lecture')})")
    lines.append(f"**Year Level / Standing Requirement:** 🎓 **{details.get('year_level_requirement', '1st Year Standing / Regular Standing')}**\n")

    if details.get("standing_prerequisites"):
        lines.append(f"**Catalog Standing Rule(s):** {', '.join(details['standing_prerequisites'])}\n")

    # Upstream Chain
    lines.append("#### ⬆️ Upstream Pre-requisites (Must Be Passed Prior):")
    if direct_prereqs:
        for p in direct_prereqs:
            p_title = graph["courses_by_code"].get(p, {}).get("title", "")
            lines.append(f"- 📌 **{p}** — {p_title} *(Direct · Tier 1)*")
    elif req_coreqs and upstream["all_codes"]:
        lines.append(f"- *No standalone direct prerequisite listed, but requires concurrent co-requisite(s) {', '.join(req_coreqs)} whose prerequisites must be passed first:*")
    else:
        lines.append("- *None (Direct entry subject)*")

    if transitive_prereqs:
        lines.append(f"\n**Complete Multi-Tier Upstream Chain ({len(upstream['all_codes'])} total prerequisite course(s) · Depth {upstream['max_depth']}):**")
        for t_obj in upstream["tiers"]:
            if t_obj["tier"] == 1 and not transitive_prereqs:
                continue
            lines.append(f"- **Tier {t_obj['tier']}** ({t_obj['label']}): `{', '.join(t_obj['courses'])}`")
        if upstream["critical_path"]:
            lines.append(f"- **Critical Prerequisite Path:** `{' → '.join(upstream['critical_path'])}`")

    # Co-requisites
    lines.append("\n#### ↔️ Co-requisites (Concurrent Enrollment):")
    if direct_coreqs:
        for co in direct_coreqs:
            co_title = graph["courses_by_code"].get(co, {}).get("title", "")
            tag = "Required Concurrent Gate" if co in req_coreqs else "Paired Co-requisite"
            lines.append(f"- 🔗 **{co}** — {co_title} *({tag})*")
    else:
        lines.append("- *None*")

    # Downstream Chain
    lines.append("\n#### ⬇️ Downstream Courses Unlocked (Direct & Multi-Tier):")
    if direct_postreqs:
        for po in direct_postreqs:
            po_title = graph["courses_by_code"].get(po, {}).get("title", "")
            lines.append(f"- 🚀 **{po}** — {po_title} *(Direct · Tier 1)*")
        if transitive_postreqs:
            lines.append(f"\n**Multi-Tier Downstream Cascade ({len(downstream['all_codes'])} total unlocked · Critical-Path Depth {downstream['critical_path_depth']} · {downstream['total_impacted_units']:.1f} units):**")
            for t_obj in downstream["tiers"]:
                if t_obj["tier"] >= 2:
                    lines.append(f"- **Tier {t_obj['tier']}:** `{', '.join(t_obj['courses'])}`")
            if downstream["critical_path"]:
                lines.append(f"- **Longest Downstream Path:** `{' → '.join(downstream['critical_path'])}`")
    else:
        lines.append("- *None (Terminal / Capstone / Elective course)*")

    # Build interactive advisor badges
    advisor_badges: List[Dict[str, Any]] = [
        _make_badge(
            canon, graph, "target", "Inspected Course", tier=0,
            reason=f"{details.get('year_level_requirement')} · {parse_credit_units(details.get('credit_units')):.1f} units",
        )
    ]
    for p in direct_prereqs:
        advisor_badges.append(
            _make_badge(p, graph, "prerequisite", "Direct Prereq · Tier 1", tier=1, reason=f"Direct prerequisite of {canon}")
        )
    for co in direct_coreqs:
        advisor_badges.append(
            _make_badge(
                co, graph, "corequisite",
                "Required Co-req" if co in req_coreqs else "Co-requisite",
                tier=1, reason=f"Concurrent with {canon}",
            )
        )
    for tp in transitive_prereqs:
        t_num = next((t["tier"] for t in upstream["tiers"] if tp in t["courses"]), 2)
        advisor_badges.append(
            _make_badge(tp, graph, "prerequisite", f"Upstream · Tier {t_num}", tier=t_num, reason=f"Transitive prerequisite of {canon}")
        )
    for po in direct_postreqs:
        advisor_badges.append(
            _make_badge(po, graph, "downstream", "Unlocks · Tier 1", tier=1, reason=f"Directly unlocked by {canon}")
        )
    for tpo in transitive_postreqs:
        t_num = next((t["tier"] for t in downstream["tiers"] if tpo in t["courses"]), 2)
        advisor_badges.append(
            _make_badge(tpo, graph, "downstream", f"Downstream · Tier {t_num}", tier=t_num, reason=f"Unlocked downstream of {canon}")
        )

    all_upstream_codes = _dedupe_preserve(upstream["all_codes"] + direct_coreqs)
    all_downstream_codes = _dedupe_preserve(downstream["all_codes"])
    eligible_for_hl = all_downstream_codes if focus_downstream and all_downstream_codes else all_upstream_codes
    if not eligible_for_hl:
        eligible_for_hl = all_downstream_codes

    highlight_courses = _dedupe_preserve([canon] + all_upstream_codes + all_downstream_codes)
    highlight_action = {
        "blocked": [],
        "eligible": eligible_for_hl,
        "retake": [canon],
        "target": [canon],
        "prereqs": upstream["all_codes"],
        "coreqs": direct_coreqs,
        "postreqs": all_downstream_codes,
        "upstream": upstream["all_codes"],
        "downstream": all_downstream_codes,
        "primary_course": canon,
    }

    return {
        "success": True,
        "intent": "prerequisite_inquiry",
        "program_code": program_code,
        "primary_course": canon,
        "course": details,
        "upstream_chain": upstream,
        "downstream_chain": downstream,
        "standing_evaluation": {
            "required_standing": details.get("year_level_requirement"),
            "required_min_year": details.get("standing_min_year", 1),
            "required_min_units": details.get("standing_min_units"),
            "is_graduating_required": details.get("is_graduating_required", False),
            "max_regular_load": MAX_REGULAR_LOAD_UNITS,
        },
        "highlight_courses": highlight_courses,
        "eligible_courses": eligible_for_hl,
        "blocked_courses": [],
        "advisor_badges": advisor_badges,
        "highlight_action": highlight_action,
        "advice_markdown": "\n".join(lines),
    }


def analyze_standing_and_load_inquiry(
    query: str,
    program_code: str = "BSEE",
    flowchart_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Answers year-standing, cumulative unit eligibility, graduating standing,
    and regular vs. irregular load inquiries directly from the active program's curriculum.
    Keeps intent='general_curriculum_info' for full compatibility with existing tests.
    """
    data = flowchart_data or curriculum_flowchart.get_curriculum_flowchart_data(program_code)
    graph = curriculum_flowchart.build_curriculum_graph(program_code, flowchart_data=data)
    stats = data.get("stats", {}) or {}
    thresholds = stats.get("year_unit_thresholds", {}) or {}
    courses = data.get("courses", []) or []
    units_per_year = thresholds.get("units_per_year", {})

    units_passed = _extract_units_passed(query)
    mentioned_standing = _extract_mentioned_year_standing(query)
    q_low = (query or "").lower()
    is_load_query = any(k in q_low for k in ("load", "irregular", "regular", "overload", "max unit", "maximum unit"))

    total_units = float(thresholds.get("total_program_units") or stats.get("total_credit_units") or 0.0)
    y2_min = float(thresholds.get("2nd_year_min_units", 0.0))
    y3_min = float(thresholds.get("3rd_year_min_units", 0.0))
    y4_min = float(thresholds.get("4th_year_min_units", 0.0))
    grad_min = float(thresholds.get("graduating_min_units", y4_min))

    lines: List[str] = [
        f"### 🎓 Curriculum Standing, Unit Eligibility & Load Policy\n",
        f"**Program:** {data.get('program_title')} (`{program_code}`)",
        f"- **Total Curriculum Courses:** {stats.get('total_courses', len(courses))} courses",
        f"- **Total Credit Units:** {total_units:.1f} units",
        f"- **Regular Semester Load Cap:** {MAX_REGULAR_LOAD_UNITS:.1f} units (Graduating overload up to {MAX_GRADUATING_OVERLOAD_UNITS:.1f} units with Dean/Chair approval)\n",
    ]

    standing_eval: Dict[str, Any] = {
        "total_program_units": total_units,
        "max_regular_load": MAX_REGULAR_LOAD_UNITS,
        "max_graduating_overload": MAX_GRADUATING_OVERLOAD_UNITS,
        "year_thresholds": thresholds,
    }

    advisor_badges: List[Dict[str, Any]] = []
    eligible_codes: List[str] = []
    blocked_codes: List[str] = []

    # 1. Personalized evaluation if user stated their units passed
    if units_passed is not None:
        unit_eval = _compute_standing_from_units(units_passed, thresholds)
        standing_eval.update(unit_eval)
        lines.append("#### 📊 Your Unit & Standing Evaluation:")
        lines.append(f"- **Completed Units:** **{units_passed:.1f} / {total_units:.1f} units** ({unit_eval['completion_pct']:.1f}% of curriculum)")
        lines.append(f"- **Qualified Year Standing:** 🎓 **{unit_eval['current_standing']}**")
        lines.append(f"- **Next Standing Milestone:** **{unit_eval['next_milestone']}** ({unit_eval['units_to_next_milestone']:.1f} units remaining)")
        lines.append(f"- **Units Remaining to Graduate:** **{unit_eval['remaining_to_graduate']:.1f} units**\n")

        # Identify standing-gated courses the student meets vs doesn't meet
        for c in courses:
            c_min_y = int(c.get("standing_min_year") or 1)
            c_min_u = c.get("standing_min_units")
            c_grad = bool(c.get("is_graduating_required"))
            if c.get("standing_prerequisites") or c_min_y == unit_eval["current_year_num"]:
                meets = (
                    (not c_grad or unit_eval["is_graduating"])
                    and (c_min_u is None or units_passed >= c_min_u)
                    and unit_eval["current_year_num"] >= c_min_y
                )
                if meets:
                    eligible_codes.append(c["code"])
                elif c_min_y <= unit_eval["current_year_num"] + 1:
                    blocked_codes.append(c["code"])

        for code in eligible_codes[:10]:
            advisor_badges.append(
                _make_badge(code, graph, "eligible", f"Standing Cleared ({unit_eval['current_standing']})", reason="Meets year/unit standing rule")
            )
        for code in blocked_codes[:8]:
            c_req = graph["courses_by_code"][code].get("year_level_requirement", "Higher Standing")
            advisor_badges.append(
                _make_badge(code, graph, "blocked", f"Needs {c_req}", reason=f"Standing requirement not yet met ({units_passed:.1f} units)")
            )

    # 2. Specific Year Standing Inquiry (e.g., "What is required for 4th year standing?")
    if mentioned_standing is not None:
        target_yr, target_grad = mentioned_standing
        target_label = _standing_label(target_yr, target_grad)
        standing_eval["target_standing"] = target_label

        gated_courses = [
            c for c in courses
            if (target_grad and (c.get("is_graduating_required") or c.get("term_key") == "Y4S2"))
            or (not target_grad and int(c.get("standing_min_year") or 1) == target_yr)
        ]
        # Key prerequisite milestone courses from the prior year that gate this standing
        prior_year_courses = [
            c for c in courses
            if int(c.get("year_num") or 1) == max(1, target_yr - 1) and len(c.get("postrequisites", [])) > 0
        ]
        prior_year_courses.sort(key=lambda c: (-len(c.get("postrequisites", [])), c["code"]))

        min_req_u = {1: 0.0, 2: y2_min, 3: y3_min, 4: grad_min if target_grad else y4_min}.get(target_yr, 0.0)
        lines.append(f"#### 🎯 Specific Requirements for **{target_label}**:")
        lines.append(f"- **Cumulative Credit Units Benchmark:** At least **{min_req_u:.1f} units** completed across prior year levels.")
        if prior_year_courses and target_yr > 1:
            gate_str = ", ".join([f"**{c['code']}**" for c in prior_year_courses[:8]])
            lines.append(f"- **Key Prior-Year Prerequisite Gatekeepers:** {gate_str}")
        if gated_courses:
            explicit_unit_rules = [
                f"**{c['code']}** ({'; '.join(c['standing_prerequisites'])})"
                for c in gated_courses if c.get("standing_prerequisites")
            ]
            if explicit_unit_rules:
                lines.append(f"- **Explicit Catalog Standing Gates:** {', '.join(explicit_unit_rules[:6])}")
            lines.append(f"- **Courses Gated by {target_label} ({len(gated_courses)} courses):** `{', '.join(c['code'] for c in gated_courses[:10])}`" + (f" (+{len(gated_courses) - 10} more)" if len(gated_courses) > 10 else ""))
        lines.append("")

        if units_passed is None:
            for c in prior_year_courses[:6]:
                advisor_badges.append(
                    _make_badge(c["code"], graph, "prerequisite", "Prior-Year Gatekeeper", reason=f"Must pass before {target_label}")
                )
            for c in gated_courses[:10]:
                eligible_codes.append(c["code"])
                advisor_badges.append(
                    _make_badge(c["code"], graph, "standing", target_label, reason=f"Requires {c.get('year_level_requirement')}")
                )

    # 3. Full Curriculum Standing Ladder (grounded dynamically in active program)
    lines.append("#### 🪜 Program Year-Standing Unit Thresholds:")
    lines.append(f"- 🎓 **1st Year Standing / Regular Standing:** Admission clearance (Year 1 load: {units_per_year.get('First Year', 0.0):.1f} units).")
    lines.append(f"- 🎓 **2nd Year Standing:** Completion of Year 1 foundational subjects (~**{y2_min:.1f} cumulative units**).")
    lines.append(f"- 🎓 **3rd Year Standing:** Completion of Year 1–2 engineering core (~**{y3_min:.1f} cumulative units**).")
    lines.append(f"- 🎓 **4th Year Standing:** Completion of Year 1–3 major & lab subjects (~**{y4_min:.1f} cumulative units**); required for senior design, capstone, and major electives.")
    lines.append(f"- 🎓 **Graduating Standing:** Clear 4th-year standing (~**{grad_min:.1f}+ cumulative units**) with remaining units enrollable within the final term.")

    # 4. Regular vs. Irregular Load Guidance
    if is_load_query or units_passed is None:
        lines.append("\n#### ⚖️ Regular vs. Irregular Study Load Rules:")
        lines.append(f"- **Regular Student:** Follows the prescribed curriculum prospectus per semester (up to **{MAX_REGULAR_LOAD_UNITS:.1f} units/term**) with zero back-subjects.")
        lines.append(f"- **Irregular Student:** Has failed, dropped, or credited/shifted subjects. Must prioritize **retaking prerequisite gatekeepers first**, cannot exceed **{MAX_REGULAR_LOAD_UNITS:.1f} units** without formal overload approval, and may only enroll in courses whose full prerequisite chain and year-standing rules are satisfied.")
        lines.append(f"- **Graduating Overload:** Graduating seniors with clear prerequisites may petition up to **{MAX_GRADUATING_OVERLOAD_UNITS:.1f} units** in their final semester subject to Program Head / Dean approval.")

    sample_course = courses[-1]["code"] if courses else "EE 415"
    lines.append(f"\n💡 *Tip:* Ask me about any specific course (e.g., *'Can I enroll in {sample_course}?'* or *'What are all prerequisites for {sample_course}?'*).")

    eligible_codes = _dedupe_preserve(eligible_codes)
    blocked_codes = _dedupe_preserve(blocked_codes)
    prereq_badge_codes = [b["code"] for b in advisor_badges if b["category"] == "prerequisite"]
    highlight_courses = _dedupe_preserve(eligible_codes + blocked_codes + prereq_badge_codes)

    return {
        "success": True,
        "intent": "general_curriculum_info",
        "program_code": program_code,
        "primary_course": None,
        "standing_evaluation": standing_eval,
        "upstream_chain": _empty_upstream_chain(),
        "downstream_chain": _empty_downstream_chain(),
        "highlight_courses": highlight_courses,
        "eligible_courses": eligible_codes,
        "blocked_courses": blocked_codes,
        "advisor_badges": advisor_badges,
        "highlight_action": {
            "blocked": blocked_codes,
            "eligible": eligible_codes,
            "retake": [],
            "failed": [],
            "target": [],
            "prereqs": prereq_badge_codes,
            "coreqs": [],
            "postreqs": [],
            "upstream": prereq_badge_codes,
            "downstream": [],
            "primary_course": None,
        },
        "advice_markdown": "\n".join(lines),
    }


def _split_eligibility_clauses(
    query: str,
    valid_codes: Set[str],
    courses: List[Dict[str, Any]],
) -> Tuple[Optional[str], List[str], List[str]]:
    """
    Parses clauses in enrollment-eligibility queries like:
      - 'Can I enroll in EE 415 if I failed EE 311?' -> target='EE 415', failed=['EE 311'], passed=[]
      - 'Can I take EE 221 if I passed EE 211 and EE 211L?' -> target='EE 221', failed=[], passed=['EE 211', 'EE 211L']
      - 'Am I eligible for CE 423 with 120 units?' -> target='CE 423', failed=[], passed=[]
    """
    q = query or ""
    # Split on conditional words like 'if', 'when', 'given', 'since', 'after', 'but'
    m_cond = re.search(r"\b(if|when|given|since|after|because|assuming|without|with)\b", q, flags=re.IGNORECASE)
    if m_cond:
        head = q[:m_cond.start()]
        tail = q[m_cond.start():]
    else:
        head = q
        tail = ""

    head_codes = extract_course_codes(head, valid_codes=valid_codes, courses=courses)
    tail_codes = extract_course_codes(tail, valid_codes=valid_codes, courses=courses)
    all_codes = extract_course_codes(q, valid_codes=valid_codes, courses=courses)

    target = head_codes[0] if head_codes else (all_codes[0] if all_codes else None)
    failed: List[str] = []
    passed: List[str] = []

    if tail_codes:
        t_low = tail.lower()
        if any(k in t_low for k in ("fail", "drop", "flunk", "didn't pass", "did not pass", "haven't passed", "have not passed", "without", "missing", "inc", "incomplete")):
            failed = [c for c in tail_codes if c != target]
        elif any(k in t_low for k in ("pass", "complet", "finish", "took", "taken", "clear")):
            passed = [c for c in tail_codes if c != target]

    return target, failed, passed


def _enhance_advice_with_google_ai(
    query: str,
    deterministic_result: Dict[str, Any],
    program_code: str,
    history: Optional[List[Dict[str, str]]] = None,
    gemini_api_key: str = "",
) -> Dict[str, Any]:
    """
    Reuses the existing Google AI / Gemini configuration (GEMINI_API_KEY + GEMINI_MODEL)
    to add a concise conversational advising explanation and risk highlight on top of the
    authoritative deterministic graph-traversal / Plan of Study result.

    NEVER alters prerequisite checks, eligibility verdicts, highlight_action, or unit rules.
    """
    res = dict(deterministic_result)
    api_key = (gemini_api_key or os.environ.get("GEMINI_API_KEY", "")).strip()
    if not api_key:
        res["ai_model_used"] = "deterministic_fallback"
        res["ai_enhanced"] = False
        res["ai_fallback_notice"] = (
            "Google AI enhancement unavailable (GEMINI_API_KEY not configured); "
            "showing verified deterministic curriculum guidance."
        )
        return res

    model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    intent = str(res.get("intent") or "general_guidance")
    primary_course = res.get("primary_course") or "None"
    eligible = list(res.get("eligible_courses") or [])[:10]
    blocked = list(res.get("blocked_courses") or [])[:10]
    retake = list(((res.get("highlight_action") or {}).get("retake")) or [])[:8]
    verdict = res.get("verdict") or ""
    pos = res.get("plan_of_study") if isinstance(res.get("plan_of_study"), dict) else None

    facts_lines = [
        f"Program: {program_code}",
        f"Student Query: {query}",
        f"Intent: {intent}",
        f"Primary Course: {primary_course}",
    ]
    if verdict:
        facts_lines.append(f"Authoritative Eligibility Verdict: {verdict}")
    if retake:
        facts_lines.append(f"Retake Priority Course(s): {', '.join(retake)}")
    if blocked:
        facts_lines.append(f"Blocked Course(s): {', '.join(blocked)}")
    if eligible:
        facts_lines.append(f"Eligible Course(s): {', '.join(eligible)}")
    if pos:
        facts_lines.append(f"Projected Completion: {pos.get('projected_completion_term')} ({pos.get('total_program_years')} yrs)")
        facts_lines.append(f"Within 6-Year Residency Limit: {pos.get('within_residency_limit')}")
        if pos.get("residency_warning"):
            facts_lines.append(f"Residency Warning: {pos.get('residency_warning')}")
        if pos.get("bottleneck_chain"):
            chain = " -> ".join(str(x.get("code")) for x in pos["bottleneck_chain"] if isinstance(x, dict))
            facts_lines.append(f"Bottleneck Chain: {chain}")
    if isinstance(res.get("standing_evaluation"), dict):
        st_ev = res["standing_evaluation"]
        if st_ev.get("standing"):
            facts_lines.append(f"Standing: {st_ev.get('standing')} ({st_ev.get('year_standing_display', '')})")

    recent_context = ""
    if history:
        snippets = []
        for msg in history[-4:]:
            if isinstance(msg, dict):
                role = str(msg.get("role") or "user")
                content = str(msg.get("content") or "").strip()[:180]
                if content:
                    snippets.append(f"{role}: {content}")
        if snippets:
            recent_context = "\nRecent Conversation:\n" + "\n".join(snippets)

    prompt = (
        "You are a USeP College of Engineering Academic Adviser. "
        "Provide a warm, concise 2-4 sentence conversational advising summary and key risk highlight "
        "grounded STRICTLY in the verified curriculum facts below. Do NOT contradict eligibility verdicts, "
        "do NOT invent courses, and do NOT alter unit caps or rules.\n\n"
        + "\n".join(facts_lines)
        + recent_context
    )

    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        resp = requests.post(
            url,
            json={
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.25, "maxOutputTokens": 260},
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
        if not text:
            raise RuntimeError("Empty Gemini candidate text")

        base_md = str(res.get("advice_markdown") or "")
        res["ai_insight"] = text
        res["advice_markdown"] = f"> 💡 **Google AI Adviser Summary ({model}):** {text}\n\n{base_md}"
        res["ai_model_used"] = model
        res["ai_enhanced"] = True
        res["ai_fallback_notice"] = ""
        return res
    except Exception as exc:
        logger.debug("Google AI enhancement skipped/failed (key redacted): %s", type(exc).__name__)
        res["ai_model_used"] = "deterministic_fallback"
        res["ai_enhanced"] = False
        res["ai_fallback_notice"] = (
            "Google AI service was unavailable or timed out; "
            "showing verified deterministic curriculum guidance."
        )
        return res


def _normalize_response(res: Dict[str, Any], prog: str) -> Dict[str, Any]:
    """Ensures EVERY advisor response adheres strictly to the canonical JSON payload contract."""
    if not isinstance(res, dict):
        res = {"intent": "general_guidance", "advice_markdown": str(res or "")}

    if not res.get("advice_markdown"):
        res["advice_markdown"] = res.get("message") or (
            "I couldn't find a matching answer. Try asking about a specific course code "
            "(e.g., *'What happens if I fail EE 211?'*)."
        )

    hl = res.get("highlight_action")
    if not isinstance(hl, dict):
        hl = {}
    for key in ("blocked", "eligible", "retake", "failed", "target", "prereqs", "coreqs", "postreqs", "upstream", "downstream"):
        if not isinstance(hl.get(key), list):
            hl[key] = []
    hl.setdefault("primary_course", res.get("primary_course"))
    res["highlight_action"] = hl

    res.setdefault("intent", "general_guidance")
    res.setdefault("program_code", prog)
    res.setdefault("primary_course", hl.get("primary_course"))
    res.setdefault("eligible_courses", list(hl.get("eligible", [])))
    res.setdefault("blocked_courses", list(hl.get("blocked", [])))
    res.setdefault(
        "highlight_courses",
        _dedupe_preserve(
            ([res["primary_course"]] if res.get("primary_course") else [])
            + list(hl.get("retake", []))
            + list(hl.get("blocked", []))
            + list(hl.get("eligible", []))
            + list(hl.get("upstream", []))
            + list(hl.get("downstream", []))
        ),
    )
    res.setdefault("upstream_chain", _empty_upstream_chain(res.get("primary_course")))
    res.setdefault("downstream_chain", _empty_downstream_chain())
    res.setdefault("advisor_badges", [])
    res.setdefault("standing_evaluation", None)
    res.setdefault("ai_model_used", "deterministic_fallback")
    res.setdefault("ai_enhanced", False)
    res.setdefault("ai_fallback_notice", "")

    res["success"] = True
    res["engine"] = "local_graph_traversal"
    return res


def query_curriculum_guide_agent(
    query: str,
    program_code: str = "BSEE",
    history: Optional[List[Dict[str, str]]] = None,
    use_ai: bool = True,
    gemini_api_key: str = "",
) -> Dict[str, Any]:
    """
    Resilient public entrypoint for the Curriculum Guide AI Agent.

    Sanitizes inputs, executes the deterministic local curriculum graph-traversal
    engine (always authoritative for prerequisites, eligibility, highlight_action,
    and unit rules), optionally enhances narrative explanation with Google AI / Gemini,
    and guarantees the complete response contract.
    """
    q = query if isinstance(query, str) else ("" if query is None else str(query))
    prog = program_code if isinstance(program_code, str) else ""
    prog = prog.strip().upper() or "BSEE"
    if prog == "EE":
        prog = "BSEE"
    hist = history if isinstance(history, list) else []

    try:
        res = _query_curriculum_guide_agent_core(q, program_code=prog, history=hist)
    except Exception as exc:  # pragma: no cover - defensive fallback
        logger.exception("Curriculum Guide AI Agent failed for query %r: %s", q, exc)
        res = {
            "intent": "engine_fallback",
            "advice_markdown": (
                "⚠️ I couldn't fully analyze that question against the curriculum graph.\n\n"
                "Please mention a specific course code, for example:\n"
                "- *'What courses can I take next semester if I failed EE 211?'*\n"
                "- *'What are all prerequisites for EE 415?'*\n"
                "- *'Can I enroll in EE 415?'*"
            ),
        }

    normalized = _normalize_response(res, prog)
    if use_ai:
        return _enhance_advice_with_google_ai(
            query=q,
            deterministic_result=normalized,
            program_code=prog,
            history=hist,
            gemini_api_key=str(gemini_api_key or "").strip(),
        )
    normalized["ai_model_used"] = "deterministic_fallback"
    normalized["ai_enhanced"] = False
    normalized["ai_fallback_notice"] = (
        "AI narrative enhancement disabled; showing verified deterministic curriculum guidance."
    )
    return normalized


_PLAN_OF_STUDY_PAT = re.compile(
    r"\b("
    r"plan of study|study plan|graduation roadmap|curriculum roadmap|course roadmap|"
    r"semester[- ]by[- ]semester|generate\s+(?:a\s+|my\s+)?plan|"
    r"build\s+(?:a\s+|my\s+)?plan|schedule\s+.*until\s+graduation|"
    r"when\s+will\s+i\s+graduate|how\s+many\s+years\s+.*graduate|"
    r"6[- ]year\s+residency|residency\s+limit"
    r")\b",
    re.IGNORECASE,
)


def _is_plan_of_study_query(query: str) -> bool:
    return bool(_PLAN_OF_STUDY_PAT.search(query or ""))


def _analyze_plan_of_study_query(
    query: str,
    program_code: str,
    valid_codes: Set[str],
    courses: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Routes natural-language Plan of Study / roadmap queries to `plan_of_study_engine`."""
    import plan_of_study_engine

    q_clean = query or ""
    q_low = q_clean.lower()

    # Parse failed vs passed courses from clauses
    failed_codes: List[str] = []
    passed_codes: List[str] = []
    all_codes = extract_course_codes(q_clean, valid_codes=valid_codes, courses=courses)

    # Split on conditional/list keywords to separate failed vs passed clauses
    m_fail = re.search(r"\b(fail(?:ed|ing)?|drop(?:ped|ping)?|flunk(?:ed)?|retake|did(?:n't| not)\s+pass)\b", q_low)
    m_pass = re.search(r"\b(pass(?:ed)?|complet(?:ed|e)|finish(?:ed)?|taken|took)\b", q_low)

    if all_codes:
        if m_fail and not m_pass:
            failed_codes = list(all_codes)
        elif m_pass and not m_fail:
            passed_codes = list(all_codes)
        elif m_fail and m_pass:
            # Assign codes after each keyword based on position
            fail_pos = m_fail.start()
            pass_pos = m_pass.start()
            if fail_pos < pass_pos:
                failed_codes = extract_course_codes(q_clean[fail_pos:pass_pos], valid_codes=valid_codes, courses=courses)
                passed_codes = [c for c in extract_course_codes(q_clean[pass_pos:], valid_codes=valid_codes, courses=courses) if c not in failed_codes]
            else:
                passed_codes = extract_course_codes(q_clean[pass_pos:fail_pos], valid_codes=valid_codes, courses=courses)
                failed_codes = [c for c in extract_course_codes(q_clean[fail_pos:], valid_codes=valid_codes, courses=courses) if c not in passed_codes]
        else:
            failed_codes = list(all_codes)

    allow_midyear = not bool(re.search(r"\b(no|without|skip|exclude)\s+midyear\b", q_low))
    allow_off_cycle = not bool(re.search(r"\b(no|without|disallow)\s+(off[- ]cycle|petition)\b", q_low))

    starting_year: Optional[int] = None
    starting_semester: str = "1st Semester"
    elapsed_years: Optional[float] = None

    m_yr = re.search(r"\b(?:year\s*([1-6])|([1-6])(?:st|nd|rd|th)\s+year)\b", q_low)
    if m_yr:
        starting_year = int(m_yr.group(1) or m_yr.group(2))
    if re.search(r"\b(2nd|second)\s+sem", q_low):
        starting_semester = "2nd Semester"
    elif re.search(r"\b(midyear|summer)\b", q_low):
        starting_semester = "Midyear Term"

    m_elapsed = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:residency\s+)?years?\s+(?:elapsed|already|spent)\b", q_low)
    if m_elapsed:
        elapsed_years = float(m_elapsed.group(1))

    # Infer completed baseline prior to/up through the failed course's term when user didn't specify completed_courses
    if failed_codes and not passed_codes:
        opts = plan_of_study_engine.get_plan_of_study_options(program_code)
        terms = opts.get("terms", [])
        term_idx_by_key = {t["key"]: idx for idx, t in enumerate(terms)}
        course_term_idx: Dict[str, int] = {}
        for t in terms:
            idx = term_idx_by_key[t["key"]]
            for c in t.get("courses", []):
                course_term_idx[c["code"]] = idx

        graph = curriculum_flowchart.build_curriculum_graph(opts["program_code"])
        resolved_failed = [
            rc for rc in (curriculum_flowchart.resolve_course_code(fc, graph) for fc in failed_codes) if rc
        ]
        if resolved_failed:
            max_failed_idx = max(course_term_idx.get(fc, 0) for fc in resolved_failed)
            downstream = curriculum_flowchart.trace_downstream_chain(resolved_failed, graph, include_same_term_coreqs=False)
            blocked_set = set(downstream.get("all_codes", [])) | set(resolved_failed)
            inferred_passed: List[str] = []
            for t in terms:
                if term_idx_by_key[t["key"]] <= max_failed_idx:
                    for c in t.get("courses", []):
                        if c["code"] not in blocked_set:
                            inferred_passed.append(c["code"])
            passed_codes = inferred_passed
            if starting_year is None:
                if max_failed_idx + 1 < len(terms):
                    nxt_t = terms[max_failed_idx + 1]
                    starting_year = int(nxt_t.get("year_num") or 1)
                    starting_semester = nxt_t.get("semester") or "1st Semester"
                else:
                    last_t = terms[max_failed_idx] if terms else {"year_num": 4}
                    starting_year = int(last_t.get("year_num") or 4) + 1
                    starting_semester = "1st Semester"

    pos = plan_of_study_engine.generate_plan_of_study(
        program_code=program_code,
        completed_courses=passed_codes,
        failed_courses=failed_codes,
        starting_year=starting_year,
        starting_semester=starting_semester,
        elapsed_years=elapsed_years,
        allow_midyear=allow_midyear,
        allow_off_cycle_petition=allow_off_cycle,
        include_ai_summary=False,
    )

    hl = pos.get("highlight_action", {}) or {}
    highlight_courses = _dedupe_preserve(
        list(hl.get("failed", []))
        + list(hl.get("blocked", []))
        + list(hl.get("eligible", []))
    )

    return {
        "success": True,
        "intent": "plan_of_study",
        "program_code": pos["program_code"],
        "primary_course": hl.get("primary_course"),
        "plan_of_study": pos,
        "standing_evaluation": pos.get("starting_standing"),
        "highlight_courses": highlight_courses,
        "eligible_courses": list(hl.get("eligible", [])),
        "blocked_courses": list(hl.get("blocked", [])),
        "advisor_badges": [],
        "highlight_action": hl,
        "advice_markdown": pos["advice_markdown"],
    }


def _query_curriculum_guide_agent_core(
    query: str,
    program_code: str = "BSEE",
    history: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Core deterministic NLU + graph-traversal router for the Curriculum Guide AI Agent."""
    q_clean = (query or "").strip()
    q_lower = q_clean.lower()
    if not q_lower:
        return {
            "intent": "empty_query",
            "advice_markdown": "Please enter a question about your curriculum, prerequisites, standing rules, or failed/dropped course scenario.",
            "highlight_action": {"blocked": [], "eligible": [], "retake": []},
        }

    flowchart_data = curriculum_flowchart.get_curriculum_flowchart_data(program_code) or {}
    courses = flowchart_data.get("courses", []) or []
    if not courses:
        return {
            "intent": "program_not_found",
            "advice_markdown": f"⚠️ No curriculum data is available for program `{program_code}`. Please select a valid engineering program on the flowchart.",
            "highlight_action": {"blocked": [], "eligible": [], "retake": []},
        }

    valid_codes = {c.get("code") for c in courses if c.get("code")}
    extracted_codes = extract_course_codes(q_clean, valid_codes=valid_codes, courses=courses)
    if not extracted_codes:
        extracted_codes = _resolve_course_from_history(q_clean, history, valid_codes, courses)
    unknown_codes = _extract_unknown_code_candidates(q_clean, valid_codes)

    # 0. Plan of Study / Graduation Roadmap Inquiry
    if _is_plan_of_study_query(q_clean):
        return _analyze_plan_of_study_query(q_clean, program_code=program_code, valid_codes=valid_codes, courses=courses)

    # Detect intent signals cleanly
    drop_keywords = ("drop", "dropped", "dropping", "withdraw", "withdrew")
    failure_keywords = (
        "fail", "failed", "failing", "flunk", "didn't pass", "did not pass",
        "conditional", "incomplete", "inc", "retake", "next sem", "next semester",
        *drop_keywords,
    )
    is_drop_query = any(re.search(r"\b" + re.escape(k) + r"\b", q_lower) for k in drop_keywords)
    is_failure_query = any(k in q_lower for k in failure_keywords)

    # Distinguish "What courses can I take if I failed X?" (failed_course_impact)
    # from "Can I enroll in W?" / "Can I take W if I failed X?" (enrollment_eligibility)
    is_open_next_sem_question = bool(re.search(r"\b(what|which)\s+(courses?|subjects?)?\s*(can i take|are blocked|are available|are eligible)\b", q_lower))
    is_specific_eligibility_question = bool(
        re.search(r"\b(can i enroll|may i enroll|am i eligible|do i qualify|am i allowed to take|can i take|eligible to take|eligible for)\b", q_lower)
    ) and not is_open_next_sem_question

    # 1. Specific Enrollment Eligibility Check ("Can I enroll in W?", "Can I take W if I failed X?", "Can I enroll in CE 423 with 120 units?")
    if is_specific_eligibility_question and extracted_codes:
        target, failed_in_clause, passed_in_clause = _split_eligibility_clauses(q_clean, valid_codes, courses)
        if target:
            return analyze_enrollment_eligibility(
                target_code=target,
                program_code=program_code,
                failed_codes=failed_in_clause,
                passed_codes=passed_in_clause,
                units_passed=_extract_units_passed(q_clean),
                stated_year_standing=_extract_mentioned_year_standing(q_clean),
            )

    # 2. Failed or Dropped Course Impact Analysis
    if is_failure_query or (extracted_codes and any(k in q_lower for k in ("what can i take", "what happen", "what if", "blocked"))):
        if extracted_codes:
            return analyze_failed_courses(extracted_codes, program_code=program_code, is_drop=is_drop_query)
        if unknown_codes:
            sample_codes = ", ".join(sorted(list(valid_codes))[:5])
            return {
                "intent": "failed_course_not_found",
                "advice_markdown": (
                    f"⚠️ Course **`{', '.join(unknown_codes)}`** was not found in the **{program_code}** curriculum.\n\n"
                    f"Please check the course code or switch to the matching program on the flowchart "
                    f"(e.g., `{sample_codes}`)."
                ),
                "highlight_action": {"blocked": [], "eligible": [], "retake": []},
            }
        sample_ex = next((c["code"] for c in courses if c.get("postrequisites")), courses[0]["code"])
        return {
            "intent": "failed_course_missing_code",
            "advice_markdown": f"⚠️ Please specify which course code you failed or plan to drop (e.g., `{sample_ex}`).",
            "highlight_action": {"blocked": [], "eligible": [], "retake": []},
        }

    # 3. Specific Course Prerequisite / Downstream Chain Inquiry
    if extracted_codes:
        focus_downstream = any(k in q_lower for k in ("unlock", "postreq", "post-req", "downstream", "leads to", "after "))
        return analyze_prerequisite_inquiry(
            extracted_codes[0],
            program_code=program_code,
            focus_downstream=focus_downstream,
        )

    # 4. Explicit Unknown Course Code Mentioned (avoid false fallback)
    if unknown_codes and not any(k in q_lower for k in ("standing", "year level", "units", "graduation", "load")):
        sample_codes = ", ".join(sorted(list(valid_codes))[:5])
        return {
            "intent": "course_not_found",
            "advice_markdown": (
                f"⚠️ Course **`{', '.join(unknown_codes)}`** does not appear in the **{program_code}** curriculum.\n\n"
                f"Verify the code or try one of the active **{program_code}** courses (e.g., `{sample_codes}`)."
            ),
            "highlight_action": {"blocked": [], "eligible": [], "retake": []},
        }

    # 5. Standing / Year Level / Units / Regular vs. Irregular Load Rules Inquiry
    standing_triggers = (
        "standing", "year level", "requirement", "units", "graduation",
        "graduating", "load", "irregular", "regular", "overload",
        "2nd year", "3rd year", "4th year", "second year", "third year", "fourth year",
        "junior", "senior",
    )
    if any(k in q_lower for k in standing_triggers):
        return analyze_standing_and_load_inquiry(q_clean, program_code=program_code, flowchart_data=flowchart_data)

    # 6. Default Guidance grounded in the active program
    sample_mid = next((c["code"] for c in courses if c.get("year_num") == 2 and c.get("postrequisites")), courses[0]["code"])
    sample_adv = next((c["code"] for c in reversed(courses) if c.get("year_num") == 4), courses[-1]["code"])
    return {
        "intent": "general_guidance",
        "advice_markdown": (
            f"👋 **Curriculum Guide AI Agent Ready ({program_code})!**\n\n"
            f"I can trace complete multi-tier prerequisite chains, downstream impact, standing/unit eligibility, and load guidance for **{flowchart_data.get('program_title')}**. Try asking:\n"
            f"- *'What courses can I take next semester if I failed {sample_mid}?'*\n"
            f"- *'What happens if I drop {sample_mid}?'*\n"
            f"- *'What are all prerequisites for {sample_adv}?'*\n"
            f"- *'Can I enroll in {sample_adv}?'*\n"
            f"- *'What is required for 4th year standing?'*"
        ),
        "highlight_action": {"blocked": [], "eligible": [], "retake": []},
    }
