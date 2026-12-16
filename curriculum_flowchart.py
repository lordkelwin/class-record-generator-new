"""
Curriculum Flowchart and Dependency Graph Service.
Provides authoritative curriculum data, prerequisite/co-requisite dependency edges,
topological term groupings, standing/unit rule extraction, and multi-tier upstream/downstream
graph traversal directly integrated with PGO-PI-IGA.accdb, Firestore/JSON bundle, and academic_db.
"""

import re
import logging
from collections import deque
from typing import Dict, List, Any, Optional, Set, Tuple

import accdb_curriculum
import academic_db

logger = logging.getLogger(__name__)


_STANDING_KEYWORDS = (
    "standing",
    "graduating",
    "junior",
    "senior",
    "sophomore",
    "freshman",
    "year level",
    "units",
    "consent",
    "department chair",
    "all 1st",
    "all 2nd",
    "all 3rd",
    "all first",
    "all second",
    "all third",
)


def normalize_code(code: str) -> str:
    """Normalize course code for clean comparison (e.g. 'Math  111' -> 'MATH 111')."""
    if not code:
        return ""
    return re.sub(r"\s+", " ", str(code).strip()).upper()


def compact_code_key(code: str) -> str:
    """Compact key ignoring internal spacing differences (e.g. 'EE 211' == 'EE211', 'Nat Sci 2' == 'NATSCI2')."""
    if not code:
        return ""
    return re.sub(r"\s+", "", str(code).strip()).upper()


def parse_credit_units(units_val: Any) -> float:
    """Extracts numeric credit units from string, int, or float."""
    if isinstance(units_val, (int, float)):
        return float(units_val)
    m = re.search(r"(\d+(?:\.\d+)?)", str(units_val or ""))
    return float(m.group(1)) if m else 3.0


def _is_standing_token(token: str) -> bool:
    low = (token or "").strip().lower()
    if not low or low == "none":
        return False
    return any(k in low for k in _STANDING_KEYWORDS)


def _extract_code_candidate(segment: str) -> str:
    """
    Extracts the clean course code from catalog entries like:
      - 'Math 211 - Differential Equations' -> 'Math 211'
      - 'CE 222L - Fundamentals of Surveying, Field' -> 'CE 222L'
      - 'Nat Sci 2' -> 'Nat Sci 2'
    """
    seg = (segment or "").strip()
    if not seg:
        return ""
    if " - " in seg:
        return seg.split(" - ", 1)[0].strip()
    # Also handle en-dash / em-dash separators
    for sep in (" – ", " — "):
        if sep in seg:
            return seg.split(sep, 1)[0].strip()
    return seg


def _parse_req_tokens(raw_value: Any) -> Tuple[List[str], List[str]]:
    """
    Parses prerequisite or co-requisite strings/lists across ALL curriculum formats:
      - BSEE: 'Nat Sci 2, Math 121'
      - BSCE/BSME/BSECE: 'Math 211 - Differential Equations; CpE 121 - Computer Fundamentals and Programming'
      - Mixed standing + courses: 'ES 323 - Methods of Research; Senior Standing'
      - Standing with units: 'Senior Standing (Completed minimum 140 units)'
    Returns (course_code_candidates, standing_requirements).
    """
    course_refs: List[str] = []
    standing_reqs: List[str] = []

    if not raw_value:
        return course_refs, standing_reqs

    raw_items: List[str] = []
    if isinstance(raw_value, list):
        for item in raw_value:
            if item:
                raw_items.append(str(item).strip())
    else:
        s = str(raw_value).strip()
        if not s or s.lower() == "none":
            return course_refs, standing_reqs
        # Split on semicolons first (preserves commas inside 'CODE - Title, Subtitle')
        for semi_part in s.split(";"):
            semi_part = semi_part.strip()
            if not semi_part or semi_part.lower() == "none":
                continue
            if " - " in semi_part or " – " in semi_part or " — " in semi_part or _is_standing_token(semi_part):
                raw_items.append(semi_part)
            else:
                for comma_part in semi_part.split(","):
                    cp = comma_part.strip()
                    if cp and cp.lower() != "none":
                        raw_items.append(cp)

    for item in raw_items:
        if not item or item.lower() == "none":
            continue
        if _is_standing_token(item):
            if item not in standing_reqs:
                standing_reqs.append(item)
        else:
            cand = _extract_code_candidate(item)
            if cand and cand.lower() != "none" and cand not in course_refs:
                course_refs.append(cand)

    return course_refs, standing_reqs


def _parse_standing_metadata(
    yr_label: str,
    standing_reqs: List[str],
    explicit_req: Any = None,
) -> Dict[str, Any]:
    """
    Derives authoritative year-standing and unit-threshold metadata from
    curriculum standing strings and chronological year placement.
    """
    combined = " ; ".join(
        [str(explicit_req or "").strip()] + [str(r or "").strip() for r in standing_reqs]
    ).strip()
    low = combined.lower()

    min_units: Optional[float] = None
    m_units = re.search(r"(\d+(?:\.\d+)?)\s*units?", low)
    if m_units:
        min_units = float(m_units.group(1))

    is_graduating = "graduating" in low

    # Determine explicit standing tier if present
    min_year: Optional[int] = None
    yr_req_label = str(explicit_req or "").strip()

    if is_graduating:
        min_year = 4
        if not yr_req_label:
            yr_req_label = "Graduating Standing"
    elif any(k in low for k in ("fourth year", "4th year", "senior standing")):
        min_year = 4
        if not yr_req_label:
            yr_req_label = f"4th Year Standing (Min. {int(min_units)} Units)" if min_units else "4th Year Standing"
    elif any(k in low for k in ("third year", "3rd year", "junior standing")):
        min_year = 3
        if not yr_req_label:
            yr_req_label = f"3rd Year Standing (Min. {int(min_units)} Units)" if min_units else "3rd Year Standing"
    elif any(k in low for k in ("second year", "2nd year", "sophomore standing")):
        min_year = 2
        if not yr_req_label:
            yr_req_label = f"2nd Year Standing (Min. {int(min_units)} Units)" if min_units else "2nd Year Standing"
    elif any(k in low for k in ("first year", "1st year", "freshman")):
        min_year = 1
        if not yr_req_label:
            yr_req_label = "1st Year Standing / Regular Standing"

    # Fallback to curriculum year placement
    if min_year is None:
        if yr_label == "Fourth Year":
            min_year = 4
            yr_req_label = yr_req_label or "4th Year Standing"
        elif yr_label == "Third Year":
            min_year = 3
            yr_req_label = yr_req_label or "3rd Year Standing"
        elif yr_label == "Second Year":
            min_year = 2
            yr_req_label = yr_req_label or "2nd Year Standing"
        else:
            min_year = 1
            yr_req_label = yr_req_label or "1st Year Standing / Regular Standing"

    return {
        "year_level_requirement": yr_req_label,
        "standing_min_year": min_year,
        "standing_min_units": min_units,
        "is_graduating_required": is_graduating,
        "standing_prerequisites": list(standing_reqs),
    }


def _is_lab_of(lab_code: str, lec_code: str, lab_title: str = "", lec_title: str = "") -> bool:
    """Detects whether lab_code is the laboratory companion of lec_code (e.g. EE 211L -> EE 211)."""
    lk = compact_code_key(lab_code)
    ck = compact_code_key(lec_code)
    if lk == ck + "L":
        return True
    lt = (lab_title or "").lower()
    ct = (lec_title or "").lower()
    if ("lab" in lt or "laboratory" in lt or "field" in lt) and not ("lab" in ct or "laboratory" in ct):
        if lk.startswith(ck):
            return True
    return False


def get_curriculum_flowchart_data(program_code: str = "BSEE") -> Dict[str, Any]:
    """
    Constructs the nodes-and-edges graph and chronological term columns for the flowchart.
    Pulls directly from PGO-PI-IGA.accdb (or cloud bundle) for BSEE, with full support
    for all other engineering programs via academic_db.
    """
    prog_clean = (program_code or "BSEE").strip().upper()
    is_bsee = prog_clean in ("BSEE", "EE")
    if prog_clean == "EE":
        prog_clean = "BSEE"

    raw_courses: List[Dict[str, Any]] = []
    source_name = "PGO-PI-IGA.accdb" if is_bsee else "academic_catalog.db"
    program_title = "Bachelor of Science in Electrical Engineering"

    if is_bsee:
        raw_courses = accdb_curriculum.query_accdb_bsee_courses(force_refresh=False)
        program_title = "Bachelor of Science in Electrical Engineering (BSEE)"
    else:
        all_progs = academic_db.get_all_programs()
        db_prog_code = prog_clean
        for p in all_progs:
            p_code = (p.get("code") or "").strip()
            p_upper = p_code.upper()
            if p_upper == prog_clean or p_upper == f"BS{prog_clean}":
                db_prog_code = p_code
                prog_clean = p_code
                program_title = f"{p.get('name', p_code)} ({p_code})"
                break
        raw_courses = academic_db.get_courses_by_program(db_prog_code)

    def map_semester_label(sem_raw: Any) -> str:
        s = str(sem_raw or "").strip().lower()
        if "midyear" in s or "summer" in s or "3" in s:
            return "Midyear Term"
        if "2nd" in s or s == "2" or "second" in s:
            return "2nd Semester"
        return "1st Semester"

    def map_year_label(yr_raw: Any) -> str:
        y = str(yr_raw or "").strip().lower()
        if "4" in y or "fourth" in y:
            return "Fourth Year"
        if "3" in y or "third" in y:
            return "Third Year"
        if "2" in y or "second" in y:
            return "Second Year"
        return "First Year"

    # Pass 1: Pre-process courses & index by canonical / compact keys
    courses_list: List[Dict[str, Any]] = []
    courses_by_code: Dict[str, Dict[str, Any]] = {}
    compact_to_course: Dict[str, Dict[str, Any]] = {}
    raw_prereq_refs: Dict[str, List[str]] = {}
    raw_coreq_refs: Dict[str, List[str]] = {}
    raw_req_coreq_refs: Dict[str, List[str]] = {}

    for c in raw_courses:
        c_code = (c.get("code") or c.get("course_code") or "").strip()
        if not c_code:
            continue

        c_title = (c.get("title") or c.get("course_title") or "").strip()
        yr_label = map_year_label(c.get("year_level"))
        sem_label = map_semester_label(c.get("semester"))

        prereq_cands, standing_from_pre = _parse_req_tokens(c.get("prereqs") or c.get("prerequisites"))
        coreq_cands, standing_from_co = _parse_req_tokens(c.get("coreqs") or c.get("corequisites"))
        explicit_req_coreqs_raw = c.get("required_coreqs") or c.get("required_corequisites") or []
        req_coreq_cands, _ = _parse_req_tokens(explicit_req_coreqs_raw)

        standing_reqs = standing_from_pre + [s for s in standing_from_co if s not in standing_from_pre]
        standing_meta = _parse_standing_metadata(
            yr_label=yr_label,
            standing_reqs=standing_reqs,
            explicit_req=c.get("year_level_requirement") or c.get("standing_requirement") or c.get("standing"),
        )

        credit_units = c.get("credit_units") or "3.0 Units"
        lec_units = c.get("lecture_units")
        lab_units = c.get("lab_units")
        if lec_units is None or lab_units is None:
            hrs_raw = str(c.get("hours") or c.get("contact_hours") or "")
            m_lec = re.search(r"(\d+)\s*hours?\s*Lecture", hrs_raw, re.I)
            m_lab = re.search(r"(\d+)\s*hours?\s*Lab", hrs_raw, re.I)
            lec_units = int(m_lec.group(1)) if m_lec else int(round(parse_credit_units(credit_units)))
            lab_units = int(int(m_lab.group(1)) / 3) if m_lab else 0

        lec_lab = c.get("lec_lab") or (
            "Lecture and Laboratory" if (lec_units and lab_units)
            else ("Laboratory" if lab_units else "Lecture")
        )
        hours_str = c.get("hours") or c.get("contact_hours") or f"{lec_units + (lab_units * 3)} Hours/Week"

        course_item = {
            "code": c_code,
            "title": c_title,
            "year_level": yr_label,
            "semester": sem_label,
            "year_level_requirement": standing_meta["year_level_requirement"],
            "standing_min_year": standing_meta["standing_min_year"],
            "standing_min_units": standing_meta["standing_min_units"],
            "is_graduating_required": standing_meta["is_graduating_required"],
            "standing_prerequisites": standing_meta["standing_prerequisites"],
            "credit_units": credit_units,
            "units_numeric": parse_credit_units(credit_units),
            "lecture_units": lec_units,
            "lab_units": lab_units,
            "lec_lab": lec_lab,
            "hours": hours_str,
            "prerequisites": [],
            "corequisites": [],
            "required_corequisites": [],
            "dependent_corequisites": [],
            "postrequisites": [],
            "description": (c.get("description") or "").strip(),
            "pgo_pi": c.get("pgo_pi") or "",
            "pgo_pi_mappings": c.get("pgo_pi_mappings") or (
                accdb_curriculum.parse_pgo_pi_string(c.get("pgo_pi") or "") if c.get("pgo_pi") else []
            ),
            "topics": c.get("topics") or [],
            "sdgs": c.get("sdgs") or "SDG 4: Quality Education",
        }
        courses_list.append(course_item)
        courses_by_code[c_code.upper()] = course_item
        compact_to_course[compact_code_key(c_code)] = course_item
        raw_prereq_refs[c_code] = prereq_cands
        raw_coreq_refs[c_code] = coreq_cands
        raw_req_coreq_refs[c_code] = req_coreq_cands

    def _resolve_ref(ref_code: str) -> Optional[str]:
        if not ref_code:
            return None
        upper = normalize_code(ref_code)
        if upper in courses_by_code:
            return courses_by_code[upper]["code"]
        ck = compact_code_key(ref_code)
        if ck in compact_to_course:
            return compact_to_course[ck]["code"]
        return None

    # Pass 2: Canonicalize prerequisite & co-requisite references against curriculum nodes
    for c in courses_list:
        c_code = c["code"]
        for p in raw_prereq_refs.get(c_code, []):
            resolved = _resolve_ref(p)
            target_p = resolved or p
            if target_p != c_code and target_p not in c["prerequisites"]:
                c["prerequisites"].append(target_p)

        for co in raw_coreq_refs.get(c_code, []):
            resolved = _resolve_ref(co)
            target_co = resolved or co
            if target_co != c_code and target_co not in c["corequisites"]:
                c["corequisites"].append(target_co)

        for rco in raw_req_coreq_refs.get(c_code, []):
            resolved = _resolve_ref(rco)
            if resolved and resolved != c_code and resolved not in c["required_corequisites"]:
                c["required_corequisites"].append(resolved)

    # Pass 3: Build postrequisites and symmetric co-requisites for flowchart edges
    for c in courses_list:
        for p in c["prerequisites"]:
            p_course = courses_by_code.get(p.upper()) or compact_to_course.get(compact_code_key(p))
            if p_course and c["code"] not in p_course["postrequisites"]:
                p_course["postrequisites"].append(c["code"])

        for co in list(c["corequisites"]):
            co_course = courses_by_code.get(co.upper()) or compact_to_course.get(compact_code_key(co))
            if co_course and c["code"] not in co_course["corequisites"]:
                co_course["corequisites"].append(c["code"])

    # Pass 4: Infer directed required_corequisites when not explicitly provided (bundle/SQLite fallback)
    has_any_explicit_req_coreqs = any(bool(c["required_corequisites"]) for c in courses_list)
    if not has_any_explicit_req_coreqs:
        for c in courses_list:
            for co in c["corequisites"]:
                co_course = courses_by_code.get(co.upper()) or compact_to_course.get(compact_code_key(co))
                if not co_course:
                    continue
                if _is_lab_of(c["code"], co_course["code"], c["title"], co_course["title"]):
                    if co_course["code"] not in c["required_corequisites"]:
                        c["required_corequisites"].append(co_course["code"])
                elif len(c["prerequisites"]) == 0 and len(co_course["prerequisites"]) > 0:
                    if not _is_lab_of(co_course["code"], c["code"], co_course["title"], c["title"]):
                        if co_course["code"] not in c["required_corequisites"]:
                            c["required_corequisites"].append(co_course["code"])

    # Populate reverse dependent_corequisites (courses that require THIS course concurrently)
    for c in courses_list:
        for rco in c["required_corequisites"]:
            rco_course = courses_by_code.get(rco.upper()) or compact_to_course.get(compact_code_key(rco))
            if rco_course and c["code"] not in rco_course["dependent_corequisites"]:
                rco_course["dependent_corequisites"].append(c["code"])

    # Pass 5: Build directed edges
    edges: List[Dict[str, Any]] = []
    seen_prereq_edges: Set[Tuple[str, str]] = set()
    seen_coreq_edges: Set[Tuple[str, str]] = set()

    for c in courses_list:
        target_code = c["code"]

        for p in c["prerequisites"]:
            p_course = courses_by_code.get(p.upper()) or compact_to_course.get(compact_code_key(p))
            if p_course:
                edge_key = (p_course["code"], target_code)
                if edge_key not in seen_prereq_edges:
                    seen_prereq_edges.add(edge_key)
                    edges.append({
                        "id": f"pre-{edge_key[0]}-{edge_key[1]}",
                        "source": edge_key[0],
                        "target": edge_key[1],
                        "type": "prerequisite",
                    })

        for co in c["corequisites"]:
            co_course = courses_by_code.get(co.upper()) or compact_to_course.get(compact_code_key(co))
            if co_course:
                canonical_pair = tuple(sorted([co_course["code"], target_code]))
                if canonical_pair not in seen_coreq_edges:
                    seen_coreq_edges.add(canonical_pair)
                    edges.append({
                        "id": f"coreq-{canonical_pair[0]}-{canonical_pair[1]}",
                        "source": canonical_pair[0],
                        "target": canonical_pair[1],
                        "type": "corequisite",
                    })

    # Pass 6: Group into chronological Terms (4 Years x 1st Sem, 2nd Sem, Midyear)
    term_definitions = [
        {"year": "First Year", "sem": "1st Semester", "key": "Y1S1", "label": "Year 1 · 1st Semester", "year_num": 1},
        {"year": "First Year", "sem": "2nd Semester", "key": "Y1S2", "label": "Year 1 · 2nd Semester", "year_num": 1},
        {"year": "First Year", "sem": "Midyear Term", "key": "Y1Mid", "label": "Year 1 · Midyear Term", "year_num": 1},
        {"year": "Second Year", "sem": "1st Semester", "key": "Y2S1", "label": "Year 2 · 1st Semester", "year_num": 2},
        {"year": "Second Year", "sem": "2nd Semester", "key": "Y2S2", "label": "Year 2 · 2nd Semester", "year_num": 2},
        {"year": "Second Year", "sem": "Midyear Term", "key": "Y2Mid", "label": "Year 2 · Midyear Term", "year_num": 2},
        {"year": "Third Year", "sem": "1st Semester", "key": "Y3S1", "label": "Year 3 · 1st Semester", "year_num": 3},
        {"year": "Third Year", "sem": "2nd Semester", "key": "Y3S2", "label": "Year 3 · 2nd Semester", "year_num": 3},
        {"year": "Third Year", "sem": "Midyear Term", "key": "Y3Mid", "label": "Year 3 · Midyear Term", "year_num": 3},
        {"year": "Fourth Year", "sem": "1st Semester", "key": "Y4S1", "label": "Year 4 · 1st Semester", "year_num": 4},
        {"year": "Fourth Year", "sem": "2nd Semester", "key": "Y4S2", "label": "Year 4 · 2nd Semester", "year_num": 4},
        {"year": "Fourth Year", "sem": "Midyear Term", "key": "Y4Mid", "label": "Year 4 · Midyear Term", "year_num": 4},
    ]

    terms: List[Dict[str, Any]] = []
    total_credit_units = 0.0
    units_by_year: Dict[int, float] = {1: 0.0, 2: 0.0, 3: 0.0, 4: 0.0}

    for t_def in term_definitions:
        matching = [
            c for c in courses_list
            if c["year_level"] == t_def["year"] and c["semester"] == t_def["sem"]
        ]
        if not matching and "Midyear" in t_def["sem"]:
            continue

        term_units = sum(parse_credit_units(c.get("credit_units")) for c in matching)
        total_credit_units += term_units
        units_by_year[t_def["year_num"]] = units_by_year.get(t_def["year_num"], 0.0) + term_units

        for c in matching:
            c["term_key"] = t_def["key"]
            c["term_label"] = t_def["label"]
            c["year_num"] = t_def["year_num"]

        terms.append({
            "key": t_def["key"],
            "year": t_def["year"],
            "year_num": t_def["year_num"],
            "semester": t_def["sem"],
            "label": t_def["label"],
            "course_count": len(matching),
            "total_units": round(term_units, 1),
            "courses": matching,
        })

    # Cumulative unit thresholds per year standing (derived from actual curriculum)
    y1_cum = round(units_by_year.get(1, 0.0), 1)
    y2_cum = round(y1_cum + units_by_year.get(2, 0.0), 1)
    y3_cum = round(y2_cum + units_by_year.get(3, 0.0), 1)
    y4_cum = round(total_credit_units, 1)

    year_unit_thresholds = {
        "1st_year_min_units": 0.0,
        "2nd_year_min_units": y1_cum,
        "3rd_year_min_units": y2_cum,
        "4th_year_min_units": y3_cum,
        "graduating_min_units": round(max(y3_cum, y4_cum - 23.0), 1),
        "total_program_units": y4_cum,
        "units_per_year": {
            "First Year": round(units_by_year.get(1, 0.0), 1),
            "Second Year": round(units_by_year.get(2, 0.0), 1),
            "Third Year": round(units_by_year.get(3, 0.0), 1),
            "Fourth Year": round(units_by_year.get(4, 0.0), 1),
        },
    }

    pgo_list = accdb_curriculum.get_accdb_pgo_pi_tree()

    import cdio_iga_engine
    acc_pi_iga_map, _ = cdio_iga_engine._get_accdb_pi_iga_maps() if is_bsee else ({}, {})
    pgo_meta_by_id: Dict[str, Dict[str, Any]] = {}
    pi_meta_by_id: Dict[str, Dict[str, Any]] = {}
    for p_item in pgo_list:
        if not isinstance(p_item, dict):
            continue
        p_id = str(p_item.get("pgo_id") or p_item.get("pgo") or "").strip().lower()
        if p_id:
            pgo_meta_by_id[p_id] = p_item
        for pi_item in (p_item.get("pis") or []):
            if not isinstance(pi_item, dict):
                continue
            pi_id = str(pi_item.get("pi_id") or pi_item.get("pi") or "").strip().lower().rstrip(".")
            if pi_id:
                if is_bsee:
                    dyn_igas = acc_pi_iga_map.get(pi_id) or cdio_iga_engine._resolve_iga_from_program_structure(
                        [p_id], [pi_id], prog_clean
                    )
                    if dyn_igas:
                        pi_item["igas"] = list(dyn_igas)
                pi_meta_by_id[pi_id] = pi_item

    for c in courses_list:
        course_igas: List[str] = []
        raw_mappings = c.get("pgo_pi_mappings") or []
        if is_bsee and raw_mappings:
            for m in raw_mappings:
                if not isinstance(m, dict):
                    continue
                pi_k = str(m.get("pi") or "").strip().lower().rstrip(".")
                pgo_k = str(m.get("pgo_id") or (pi_k.split(".", 1)[0] if "." in pi_k else "")).strip().lower()
                if pgo_k and not m.get("pgo_id"):
                    m["pgo_id"] = pgo_k
                if pgo_k and not m.get("pgo"):
                    m["pgo"] = f"PGO {pgo_k}"
                p_meta = pgo_meta_by_id.get(pgo_k, {})
                pi_meta = pi_meta_by_id.get(pi_k, {})
                if p_meta:
                    if not m.get("pgo_keyword"):
                        m["pgo_keyword"] = p_meta.get("keyword") or ""
                    if not m.get("pgo_description"):
                        m["pgo_description"] = p_meta.get("description") or ""
                if pi_meta and not m.get("pi_description"):
                    m["pi_description"] = pi_meta.get("description") or ""

                if pi_k and pi_k in acc_pi_iga_map:
                    resolved_igas = acc_pi_iga_map[pi_k]
                    m["igas"] = ", ".join(resolved_igas)
                else:
                    existing_igas = cdio_iga_engine._parse_iga_tokens(m.get("igas") or "")
                    if existing_igas:
                        resolved_igas = existing_igas
                    elif pi_k or pgo_k:
                        resolved_igas = cdio_iga_engine._resolve_iga_from_program_structure(
                            [pgo_k] if pgo_k else [],
                            [pi_k] if pi_k else [],
                            prog_clean,
                        )
                        if resolved_igas:
                            m["igas"] = ", ".join(resolved_igas)
                    else:
                        resolved_igas = []
                for g in resolved_igas:
                    if g not in course_igas:
                        course_igas.append(g)

            if not c.get("pgo_pi"):
                c["pgo_pi"] = "; ".join(
                    f"{m.get('pgo') or ('PGO ' + m.get('pgo_id', ''))}-{m.get('pi', '')} [{m.get('ied', 'I')}]"
                    for m in raw_mappings
                    if isinstance(m, dict) and (m.get("pi") or m.get("pgo_id"))
                )
        c["iga_codes"] = course_igas

        mappings = cdio_iga_engine.derive_course_cdio_mappings(c, program_code=prog_clean)
        c["cdio_mappings"] = mappings
        c["cdio_codes"] = [m["code"] for m in mappings]
        c["cdio_sections"] = sorted({m["section_id"] for m in mappings}, key=int)

    cdio_catalog = cdio_iga_engine.get_cdio_catalog()
    cdio_coverage_matrix = cdio_iga_engine.build_cdio_coverage_matrix(terms, courses_list)

    return {
        "program_code": prog_clean,
        "program_title": program_title,
        "source": source_name,
        "terms": terms,
        "courses": courses_list,
        "edges": edges,
        "pgo_list": pgo_list,
        "cdio_catalog": cdio_catalog,
        "cdio_coverage_matrix": cdio_coverage_matrix,
        "stats": {
            "total_courses": len(courses_list),
            "total_credit_units": round(total_credit_units, 1),
            "prerequisite_links": len(seen_prereq_edges),
            "corequisite_links": len(seen_coreq_edges),
            "pgo_count": len(pgo_list),
            "year_unit_thresholds": year_unit_thresholds,
        },
    }


def build_curriculum_graph(
    program_code: str = "BSEE",
    flowchart_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Builds an indexed adjacency graph from curriculum flowchart data for fast,
    deterministic multi-tier upstream/downstream traversal and standing evaluation.
    """
    data = flowchart_data if isinstance(flowchart_data, dict) else get_curriculum_flowchart_data(program_code)
    courses = data.get("courses", []) or []
    terms = data.get("terms", []) or []

    courses_by_code: Dict[str, Dict[str, Any]] = {}
    compact_to_code: Dict[str, str] = {}
    norm_to_code: Dict[str, str] = {}
    term_rank_by_key: Dict[str, int] = {t["key"]: idx for idx, t in enumerate(terms)}
    course_term_rank: Dict[str, int] = {}

    for c in courses:
        code = c["code"]
        courses_by_code[code] = c
        compact_to_code[compact_code_key(code)] = code
        norm_to_code[normalize_code(code)] = code
        t_key = c.get("term_key", "")
        course_term_rank[code] = term_rank_by_key.get(t_key, 999)

    prereq_map: Dict[str, List[str]] = {}
    postreq_map: Dict[str, List[str]] = {}
    coreq_map: Dict[str, List[str]] = {}
    req_coreq_map: Dict[str, List[str]] = {}
    dep_coreq_map: Dict[str, List[str]] = {}

    for c in courses:
        code = c["code"]
        prereq_map[code] = [p for p in c.get("prerequisites", []) if p in courses_by_code]
        postreq_map[code] = [po for po in c.get("postrequisites", []) if po in courses_by_code]
        coreq_map[code] = [co for co in c.get("corequisites", []) if co in courses_by_code]
        req_coreq_map[code] = [rco for rco in c.get("required_corequisites", []) if rco in courses_by_code]
        dep_coreq_map[code] = [dco for dco in c.get("dependent_corequisites", []) if dco in courses_by_code]

    return {
        "program_code": data.get("program_code", program_code),
        "program_title": data.get("program_title", program_code),
        "flowchart": data,
        "terms": terms,
        "courses_by_code": courses_by_code,
        "compact_to_code": compact_to_code,
        "norm_to_code": norm_to_code,
        "term_rank_by_key": term_rank_by_key,
        "course_term_rank": course_term_rank,
        "prereq_map": prereq_map,
        "postreq_map": postreq_map,
        "coreq_map": coreq_map,
        "req_coreq_map": req_coreq_map,
        "dep_coreq_map": dep_coreq_map,
    }


def resolve_course_code(course_code: str, graph: Dict[str, Any]) -> Optional[str]:
    """Resolves any spacing/case variant to its canonical course code in the graph."""
    if not course_code:
        return None
    if course_code in graph["courses_by_code"]:
        return course_code
    norm = normalize_code(course_code)
    if norm in graph["norm_to_code"]:
        return graph["norm_to_code"][norm]
    ck = compact_code_key(course_code)
    return graph["compact_to_code"].get(ck)


def _sort_codes_chronologically(codes: Set[str], graph: Dict[str, Any]) -> List[str]:
    rank_map = graph["course_term_rank"]
    return sorted(codes, key=lambda c: (rank_map.get(c, 999), c))


def trace_upstream_chain(
    course_code: str,
    graph: Dict[str, Any],
    include_coreq_prereqs: bool = True,
) -> Dict[str, Any]:
    """
    Traces the complete multi-tier upstream prerequisite chain for a course:
      - Direct prerequisites (must be passed prior)
      - Direct co-requisites & required concurrent co-requisites
      - Transitive prerequisites (including prerequisites of required concurrent co-requisites)
      - Tier-by-tier breakdown, max depth, and longest critical path leading into course_code
    """
    canon = resolve_course_code(course_code, graph)
    if not canon:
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

    prereq_map = graph["prereq_map"]
    coreq_map = graph["coreq_map"]
    req_coreq_map = graph["req_coreq_map"]

    direct_prereqs = list(prereq_map.get(canon, []))
    direct_coreqs = list(coreq_map.get(canon, []))
    required_coreqs = list(req_coreq_map.get(canon, []))

    # Build upstream adjacency:
    # From any node u, edges go to prereq_map[u] (strict prior requirement, weight=1)
    # and if include_coreq_prereqs: req_coreq_map[u] (concurrent gate whose prereqs must also be met).
    tier_of: Dict[str, int] = {}
    relation_of: Dict[str, str] = {}
    queue: deque[Tuple[str, int]] = deque()

    for p in direct_prereqs:
        if p == canon:
            continue
        tier_of[p] = 1
        relation_of[p] = "direct_prerequisite"
        queue.append((p, 1))

    if include_coreq_prereqs:
        for rco in required_coreqs:
            if rco == canon:
                continue
            if rco not in tier_of:
                tier_of[rco] = 1
                relation_of[rco] = "required_corequisite"
                queue.append((rco, 1))

    while queue:
        curr, depth = queue.popleft()
        # Prerequisites of curr must be passed at depth + 1 (or if curr is a required_coreq at depth 1,
        # its prerequisites are still direct prior prerequisites needed before taking target!).
        for p in prereq_map.get(curr, []):
            if p == canon:
                continue
            next_depth = depth + 1
            if p not in tier_of or next_depth < tier_of[p]:
                tier_of[p] = next_depth
                relation_of[p] = "transitive_prerequisite"
                queue.append((p, next_depth))
        if include_coreq_prereqs:
            for rco in req_coreq_map.get(curr, []):
                if rco == canon:
                    continue
                if rco not in tier_of:
                    tier_of[rco] = depth
                    relation_of[rco] = "transitive_corequisite"
                    queue.append((rco, depth))

    # Separate required co-requisites of canon from prior prerequisites
    req_coreq_set = set(required_coreqs)
    direct_prereq_set = set(direct_prereqs)
    transitive_prereqs = _sort_codes_chronologically(
        {c for c in tier_of if c not in direct_prereq_set and c not in req_coreq_set},
        graph,
    )
    all_upstream_prereqs = _sort_codes_chronologically(
        {c for c in tier_of if c not in req_coreq_set},
        graph,
    )

    # Group into ordered tiers
    tier_buckets: Dict[int, List[str]] = {}
    for code, t in tier_of.items():
        tier_buckets.setdefault(t, []).append(code)

    tiers: List[Dict[str, Any]] = []
    for t_num in sorted(tier_buckets.keys()):
        t_codes = _sort_codes_chronologically(set(tier_buckets[t_num]), graph)
        if t_num == 1:
            if direct_prereqs and required_coreqs:
                label = "Tier 1 · Direct Prerequisites & Required Co-requisites"
            elif direct_prereqs:
                label = "Tier 1 · Direct Prerequisites"
            else:
                label = "Tier 1 · Required Concurrent Co-requisites"
        else:
            label = f"Tier {t_num} · Transitive Prerequisites"
        tiers.append({
            "tier": t_num,
            "label": label,
            "courses": t_codes,
        })

    # Compute longest upstream critical path weighted by prerequisite hops (weight=1)
    # vs. same-term required co-requisite hops (weight=0) to avoid inflating depth with lab detours.
    memo_path: Dict[str, Tuple[int, List[str]]] = {}

    def longest_path_to(node: str, visiting: Set[str]) -> Tuple[int, List[str]]:
        if node in memo_path:
            return memo_path[node]
        best_hops = 0
        best_prefix: List[str] = []
        edges_in: List[Tuple[str, int]] = [(p, 1) for p in prereq_map.get(node, [])]
        if include_coreq_prereqs:
            prereq_set = set(prereq_map.get(node, []))
            for rco in req_coreq_map.get(node, []):
                if rco not in prereq_set:
                    edges_in.append((rco, 0))
        for par, weight in edges_in:
            if par in visiting:
                continue
            par_hops, par_path = longest_path_to(par, visiting | {par})
            cand_hops = par_hops + weight
            # Prefer strictly more prerequisite tiers; break ties with cleaner shorter path
            if (cand_hops > best_hops) or (
                cand_hops == best_hops and best_prefix and len(par_path) < len(best_prefix)
            ) or (not best_prefix and (cand_hops > 0 or len(par_path) > 0)):
                best_hops = cand_hops
                best_prefix = par_path
        res = (best_hops, best_prefix + [node])
        memo_path[node] = res
        return res

    max_depth, critical_path = longest_path_to(canon, {canon})

    return {
        "course": canon,
        "direct_prerequisites": _sort_codes_chronologically(set(direct_prereqs), graph),
        "direct_corequisites": _sort_codes_chronologically(set(direct_coreqs), graph),
        "required_corequisites": _sort_codes_chronologically(set(required_coreqs), graph),
        "transitive_prerequisites": transitive_prereqs,
        "all_codes": all_upstream_prereqs,
        "all_required_including_coreqs": _sort_codes_chronologically(set(tier_of.keys()), graph),
        "tiers": tiers,
        "max_depth": max_depth,
        "critical_path": critical_path if len(critical_path) > 1 else [],
    }


def trace_downstream_chain(
    source_codes: List[str],
    graph: Dict[str, Any],
    include_same_term_coreqs: bool = False,
) -> Dict[str, Any]:
    """
    Traces the complete multi-tier downstream unlocked / impacted courses from one or more
    source courses (e.g. failed/dropped subjects or a prerequisite course being inspected).

    Accurately propagates:
      - Direct & transitive prerequisite dependents (`postreq_map`)
      - Dependent co-requisites of any blocked future course (`dep_coreq_map`)
      - Optionally same-term dependent co-requisites of the source course itself
        (when `include_same_term_coreqs=True`, e.g., when dropping a course mid-semester)
    """
    resolved_sources: List[str] = []
    for sc in source_codes:
        rc = resolve_course_code(sc, graph)
        if rc and rc not in resolved_sources:
            resolved_sources.append(rc)

    if not resolved_sources:
        return {
            "sources": [],
            "direct_downstream": [],
            "transitive_downstream": [],
            "all_codes": [],
            "tiers": [],
            "reasons": {},
            "critical_path_depth": 0,
            "critical_path": [],
            "estimated_delay_semesters": 0,
            "total_impacted_units": 0.0,
            "same_term_coreqs_affected": [],
        }

    source_set = set(resolved_sources)
    postreq_map = graph["postreq_map"]
    dep_coreq_map = graph["dep_coreq_map"]
    courses_by_code = graph["courses_by_code"]
    term_rank = graph["course_term_rank"]

    tier_of: Dict[str, int] = {}
    reasons: Dict[str, List[str]] = {}
    same_term_coreqs: Set[str] = set()

    def _add_reason(target: str, text: str) -> None:
        reasons.setdefault(target, [])
        if text not in reasons[target]:
            reasons[target].append(text)

    queue: deque[Tuple[str, int, bool]] = deque()

    # Seed from sources
    for src in resolved_sources:
        for post in postreq_map.get(src, []):
            if post in source_set:
                continue
            _add_reason(post, f"Requires prerequisite {src}")
            if post not in tier_of or 1 < tier_of[post]:
                tier_of[post] = 1
                queue.append((post, 1, True))

        for dco in dep_coreq_map.get(src, []):
            if dco in source_set:
                continue
            same_term_coreqs.add(dco)
            if include_same_term_coreqs:
                _add_reason(dco, f"Requires concurrent co-requisite {src}")
                if dco not in tier_of or 1 < tier_of[dco]:
                    tier_of[dco] = 1
                    queue.append((dco, 1, True))

    # BFS propagate downstream
    while queue:
        curr, depth, is_blocked_node = queue.popleft()
        # 1. Courses requiring curr as prerequisite
        for post in postreq_map.get(curr, []):
            if post in source_set:
                continue
            _add_reason(post, f"Prerequisite {curr} is blocked downstream")
            next_depth = depth + 1
            if post not in tier_of or next_depth < tier_of[post]:
                tier_of[post] = next_depth
                queue.append((post, next_depth, True))

        # 2. Courses in the same/future term that require blocked node curr concurrently
        if is_blocked_node:
            for dco in dep_coreq_map.get(curr, []):
                if dco in source_set:
                    continue
                _add_reason(dco, f"Required concurrent co-requisite {curr} is blocked")
                if dco not in tier_of or depth < tier_of[dco]:
                    tier_of[dco] = depth
                    queue.append((dco, depth, True))

    all_codes = _sort_codes_chronologically(set(tier_of.keys()), graph)
    direct_downstream = _sort_codes_chronologically(
        {c for c, t in tier_of.items() if t == 1},
        graph,
    )
    transitive_downstream = _sort_codes_chronologically(
        {c for c, t in tier_of.items() if t > 1},
        graph,
    )

    tier_buckets: Dict[int, List[str]] = {}
    for code, t in tier_of.items():
        tier_buckets.setdefault(t, []).append(code)

    tiers: List[Dict[str, Any]] = []
    for t_num in sorted(tier_buckets.keys()):
        t_codes = _sort_codes_chronologically(set(tier_buckets[t_num]), graph)
        label = (
            "Tier 1 · Immediate Impact" if t_num == 1
            else f"Tier {t_num} · Cascading Downstream Impact"
        )
        tiers.append({
            "tier": t_num,
            "label": label,
            "courses": t_codes,
        })

    # Compute longest downstream critical path weighted by prerequisite hops (weight=1)
    # vs. same-term co-requisite hops (weight=0) so depth equals true sequential prerequisite tiers.
    memo_down: Dict[str, Tuple[int, List[str]]] = {}

    def longest_path_from(node: str, visiting: Set[str], allow_coreq: bool) -> Tuple[int, List[str]]:
        cache_key = f"{node}:{int(allow_coreq)}"
        if cache_key in memo_down:
            return memo_down[cache_key]
        best_hops = 0
        best_suffix: List[str] = []
        edges_out: List[Tuple[str, int]] = [(ch, 1) for ch in postreq_map.get(node, [])]
        if allow_coreq:
            post_set = set(postreq_map.get(node, []))
            for dco in dep_coreq_map.get(node, []):
                if dco not in post_set:
                    edges_out.append((dco, 0))
        for ch, weight in edges_out:
            if ch in visiting or ch in source_set:
                continue
            ch_hops, ch_path = longest_path_from(ch, visiting | {ch}, True)
            cand_hops = ch_hops + weight
            if (cand_hops > best_hops) or (
                cand_hops == best_hops and best_suffix and len(ch_path) < len(best_suffix)
            ) or (not best_suffix and (cand_hops > 0 or len(ch_path) > 0)):
                best_hops = cand_hops
                best_suffix = ch_path
        res = (best_hops, [node] + best_suffix)
        memo_down[cache_key] = res
        return res

    critical_path_depth = 0
    critical_path: List[str] = []
    for src in resolved_sources:
        hops, cand = longest_path_from(src, {src}, include_same_term_coreqs)
        if (hops > critical_path_depth) or (
            hops == critical_path_depth and len(cand) > len(critical_path)
        ):
            critical_path_depth = hops
            critical_path = cand

    distinct_impacted_terms = {
        term_rank.get(c, 999) for c in all_codes if term_rank.get(c, 999) < 999
    }
    estimated_delay_semesters = max(
        1 if all_codes else 0,
        critical_path_depth,
    ) if (critical_path_depth > 0 or all_codes) else 0

    total_impacted_units = round(
        sum(parse_credit_units(courses_by_code[c].get("credit_units")) for c in all_codes if c in courses_by_code),
        1,
    )

    return {
        "sources": resolved_sources,
        "direct_downstream": direct_downstream,
        "transitive_downstream": transitive_downstream,
        "all_codes": all_codes,
        "tiers": tiers,
        "reasons": reasons,
        "critical_path_depth": critical_path_depth,
        "critical_path": critical_path if len(critical_path) > 1 else [],
        "estimated_delay_semesters": estimated_delay_semesters,
        "distinct_terms_impacted": len(distinct_impacted_terms),
        "total_impacted_units": total_impacted_units,
        "same_term_coreqs_affected": _sort_codes_chronologically(same_term_coreqs, graph),
    }


def get_course_details(course_code: str, program_code: str = "BSEE") -> Optional[Dict[str, Any]]:
    """
    Fetches comprehensive course metadata including authoritative description,
    prerequisites, co-requisites, downstream post-requisites, multi-tier chains,
    and PGO-PI (IED) mappings.
    """
    if not course_code:
        return None

    data = get_curriculum_flowchart_data(program_code)
    graph = build_curriculum_graph(program_code, flowchart_data=data)
    canon = resolve_course_code(course_code, graph)
    if not canon:
        return None

    course = dict(graph["courses_by_code"][canon])
    course["upstream_chain"] = trace_upstream_chain(canon, graph, include_coreq_prereqs=True)
    course["downstream_chain"] = trace_downstream_chain([canon], graph, include_same_term_coreqs=False)
    return course
