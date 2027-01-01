"""
Two-Layer Semestral Narrative, PGO/PI Evaluation, 7-Field Action Plan,
Overlay Merge, and High-DPI Light-Palette Chart Engine.

Strictly READ-ONLY against database/store/data files. Operates on pre-loaded
report dicts, course documents, archived CQI cycles, uploads, and attendance
maps passed from `semestral_program_report.py` and `app.py`.

Public API:
  1. build_semestral_narrative_bundle(...) -> Dict[str, Any]
  2. enhance_narrative_with_gemini(fact_sheet, deterministic_report, timeout=18.0) -> Tuple[Dict[str, Any], str, str]
  3. apply_narrative_overlay(generated_bundle, saved_overlay) -> Dict[str, Any]
  4. merge_regenerated_narrative(fresh_bundle, existing_overlay, mode="preserve_edits") -> Dict[str, Any]
  5. render_semestral_charts_png(report) -> Dict[str, bytes]
"""

from __future__ import annotations

import copy
import io
import json
import logging
import math
import os
import re
import statistics
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Set, Tuple

import requests

import assessment_uploads_engine
import attendance_engine
import cdio_iga_engine
import clo_narrative_engine
import cqi_engine
import curriculum_flowchart
import grade_analytics_engine
import models
import pgo_assessment
import syllabus_workflow
import time_utils

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants & Canonical Vocabularies
# ---------------------------------------------------------------------------

SYNTHESIS_MODE_AI = "AI-Enhanced Synthesis"
SYNTHESIS_MODE_DETERMINISTIC = "Deterministic Analytical Summary"

GEMINI_DEFAULT_MODEL = "gemini-2.5-flash"
DEFAULT_TARGET_PASS_PCT = 50.0
DEFAULT_TARGET_SCORE_PCT = 75.0
DEFAULT_PGO_TARGET_PCT = 75.0

PRIORITY_CRITICAL = "Critical / Immediate"
PRIORITY_HIGH = "High"
PRIORITY_MODERATE = "Moderate / Enhancement"
VALID_PRIORITIES: Tuple[str, ...] = (PRIORITY_CRITICAL, PRIORITY_HIGH, PRIORITY_MODERATE)

STATUS_PLANNED = "Planned"
STATUS_IN_PROGRESS = "In Progress"
STATUS_COMPLETED = "Completed"
STATUS_DEFERRED = "Deferred"
VALID_ACTION_STATUSES: Tuple[str, ...] = (
    STATUS_PLANNED,
    STATUS_IN_PROGRESS,
    STATUS_COMPLETED,
    STATUS_DEFERRED,
)

PGO_STATUS_MET = "Met"
PGO_STATUS_DEVELOPING = "Near Target / Developing"
PGO_STATUS_NOT_MET = "Not Met"
PGO_STATUS_UNMAPPED = "Unmapped / No Offered Courses"
PGO_STATUS_PENDING = "Pending Submission / Unassessed"

CLO_STATUS_MET = "Met"
CLO_STATUS_NEAR = "Near Target / Developing"
CLO_STATUS_NOT_MET = "Not Met"
CLO_STATUS_PENDING = "Pending"

PROGRAM_SECTION_DEFS: Tuple[Tuple[str, str], ...] = (
    ("executive_overview", "Executive Overview & Institutional Snapshot"),
    ("clo_performance", "CLO Attainment Distribution, Spread & Assessment Alignment"),
    ("pgo_pi_evaluation", "Program Graduate Outcomes (PGO) & Performance Indicators (PI) Evaluation"),
    ("systemic_risks", "Systemic Risks, Prerequisite Bottlenecks & Downstream Cascade"),
    ("longitudinal_cqi", "Longitudinal Comparison & Closed-Loop CQI Revisit Status"),
    ("data_transparency", "Data Completeness, Compliance & Reporting Transparency"),
)

COURSE_SUBSECTION_DEFS: Tuple[Tuple[str, str], ...] = (
    ("context", "Course Context, Enrollment & Readiness"),
    ("grade_summary", "Grade Distribution & Completion Metrics"),
    ("clo_analysis", "CLO-by-CLO Attainment & Evidence Analysis"),
    ("pgo_pi_contribution", "PGO / PI / IGA / CDIO Contribution & Downstream Impact"),
    ("root_cause", "Observed Metrics vs. Tentative Root-Cause Hypotheses"),
    ("longitudinal_cqi", "Longitudinal Delta & 1-Year CQI Revisit Status"),
)

ACTION_ITEM_REQUIRED_KEYS: Tuple[str, ...] = (
    "item_id",
    "level",
    "priority",
    "status",
    "course_code",
    "course_id",
    "section",
    "outcome_ref",
    "gap_evidence",
    "specific_actions",
    "target_metric",
    "responsible_owner",
    "timeline",
    "required_resources",
    "verification_method",
    "is_edited",
    "is_custom",
    "edited_by",
    "updated_at_pst",
)

_SEM_ORDER: Dict[str, int] = {
    "1st semester": 1,
    "first semester": 1,
    "2nd semester": 2,
    "second semester": 2,
    "midyear term": 3,
    "midyear": 3,
    "summer": 3,
    "3rd trimester": 3,
}

_ACCDB_BUNDLE_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "data", "accdb_curriculum_bundle.json"
)
_ACCDB_BUNDLE_CACHE: Optional[Dict[str, Any]] = None


# ---------------------------------------------------------------------------
# Internal Helpers (Normalization, Curriculum Loading, Formatting)
# ---------------------------------------------------------------------------

def _safe_float(val: Any, default: Optional[float] = None) -> Optional[float]:
    if val is None or val == "" or isinstance(val, bool):
        return default
    try:
        fv = float(val)
        return fv if math.isfinite(fv) else default
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _norm_course_code(code: Any) -> str:
    return re.sub(r"\s+", " ", str(code or "").strip().upper())


def _compact_slug(text: Any) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", str(text or "").strip()).strip("_").upper() or "ITEM"


def _fmt_pct(val: Optional[float], fallback: str = "Pending") -> str:
    if val is None:
        return fallback
    return f"{val:.1f}%"


def _fmt_gap(val: Optional[float], fallback: str = "N/A") -> str:
    if val is None:
        return fallback
    return f"{val:+.1f} pp"


def _trunc(text: Any, max_len: int = 120) -> str:
    s = " ".join(str(text or "").split())
    if len(s) <= max_len:
        return s
    return s[: max(1, max_len - 3)].rstrip() + "..."


def _term_sort_key(academic_year: str, semester: str) -> Tuple[int, int]:
    m = re.search(r"(20\d{2})", str(academic_year or ""))
    yr = int(m.group(1)) if m else 0
    sem_low = str(semester or "").strip().lower()
    sem_n = 0
    for k, v in _SEM_ORDER.items():
        if k in sem_low:
            sem_n = v
            break
    return (yr, sem_n)


def _extract_doc_ay_sem(doc: Dict[str, Any]) -> Tuple[str, str]:
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    ay = str(meta.get("academic_year") or doc.get("academic_year") or "").strip()
    sem = str(meta.get("semester") or doc.get("semester") or "").strip()
    raw = str(doc.get("semester_ay") or meta.get("semester_ay") or "").strip()
    if raw and (not ay or not sem):
        m_ay = re.search(r"(\d{4}\s*[-–/]\s*\d{4})", raw)
        if not ay and m_ay:
            ay = re.sub(r"\s+", "", m_ay.group(1)).replace("–", "-").replace("/", "-")
        if not sem:
            low = raw.lower()
            if "1st" in low or "first" in low:
                sem = "1st Semester"
            elif "2nd" in low or "second" in low:
                sem = "2nd Semester"
            elif "midyear" in low or "summer" in low:
                sem = "Midyear Term"
            elif "3rd" in low or "third" in low:
                sem = "3rd Trimester"
    return ay, sem


def _extract_course_units(doc: Dict[str, Any], graph: Optional[Dict[str, Any]] = None) -> Optional[float]:
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    for k in ("units", "credit_units", "total_units"):
        v = meta.get(k) if meta.get(k) not in (None, "") else doc.get(k)
        if v not in (None, ""):
            m = re.search(r"(\d+(?:\.\d+)?)", str(v))
            if m:
                return float(m.group(1))
    if graph:
        code = _norm_course_code(doc.get("course_code") or meta.get("course_code") or "")
        rc = curriculum_flowchart.resolve_course_code(code, graph)
        if rc and rc in graph.get("courses_by_code", {}):
            return curriculum_flowchart.parse_credit_units(graph["courses_by_code"][rc].get("credit_units"))
    return None


def _extract_course_year_level(doc: Dict[str, Any], graph: Optional[Dict[str, Any]] = None) -> str:
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    raw_yr = str(meta.get("year_level") or doc.get("year_level") or "").strip()
    if raw_yr:
        return raw_yr
    if graph:
        code = _norm_course_code(doc.get("course_code") or meta.get("course_code") or "")
        rc = curriculum_flowchart.resolve_course_code(code, graph)
        if rc and rc in graph.get("courses_by_code", {}):
            return str(graph["courses_by_code"][rc].get("year_level") or "").strip()
    m = re.search(r"\b([1-5])\d{2}\b", _norm_course_code(doc.get("course_code") or meta.get("course_code") or ""))
    if m:
        return {1: "First Year", 2: "Second Year", 3: "Third Year", 4: "Fourth Year", 5: "Fifth Year"}.get(int(m.group(1)), "")
    return ""


def _course_has_recorded_scores(doc: Dict[str, Any]) -> bool:
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    for st in (bp.get("students") or []):
        if not isinstance(st, dict):
            continue
        for sk in ("scores", "clo_scores"):
            sd = st.get(sk)
            if isinstance(sd, dict) and any(v is not None and str(v).strip() != "" for v in sd.values()):
                return True
        if models.normalize_student_special_status(st) in ("INC", "DRP"):
            return True
    return False


def _load_accdb_bundle_readonly() -> Dict[str, Any]:
    """Reads `data/accdb_curriculum_bundle.json` strictly read-only with process caching."""
    global _ACCDB_BUNDLE_CACHE
    if isinstance(_ACCDB_BUNDLE_CACHE, dict):
        return _ACCDB_BUNDLE_CACHE
    try:
        if os.path.exists(_ACCDB_BUNDLE_PATH):
            with open(_ACCDB_BUNDLE_PATH, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                _ACCDB_BUNDLE_CACHE = loaded
                return _ACCDB_BUNDLE_CACHE
    except Exception as exc:
        logger.debug("Could not read accdb_curriculum_bundle.json: %s", exc)
    _ACCDB_BUNDLE_CACHE = {}
    return _ACCDB_BUNDLE_CACHE


def _get_authoritative_pgo_pi_catalog(program_code: str) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]], Dict[str, List[str]]]:
    """
    Loads authoritative PGO & PI definitions using `pgo_assessment.build_program_pgo_pi_directory`
    and `data/accdb_curriculum_bundle.json`.
    Returns `(pgos_ordered, pgo_lookup, pi_lookup, pi_iga_map)`.
    """
    bundle = _load_accdb_bundle_readonly()
    pgo_tree = list(bundle.get("pgo_pi_tree") or [])
    pi_iga_map: Dict[str, List[str]] = {}
    for pk, igas in (bundle.get("pgo_pi_iga") or {}).items():
        pi_iga_map[str(pk).strip().lower().rstrip(".")] = list(igas) if isinstance(igas, list) else []

    prog_bs = cdio_iga_engine.normalize_program_bs(program_code or "BSEE")
    prog_short = pgo_assessment.normalize_program_code(prog_bs) if prog_bs != "ALL" else "EE"
    prog_filter = "ALL" if prog_bs == "ALL" else prog_short

    scope = {
        "is_college_wide": True,
        "is_program_wide": True,
        "allowed_programs": ["*"],
    }

    dir_programs: List[Dict[str, Any]] = []
    try:
        directory = pgo_assessment.build_program_pgo_pi_directory(
            scope=scope,
            pgo_tree=pgo_tree,
            final_pgos=[],
            pi_node_lookup={},
            faculty_aligned_pgos=set(),
            faculty_aligned_pis=set(),
            faculty_program_codes=set(),
            program_filter=prog_filter,
        )
        dir_programs = list((directory or {}).get("programs") or [])
    except Exception as exc:
        logger.debug("build_program_pgo_pi_directory fallback for %s: %s", program_code, exc)

    selected_prog_entry: Optional[Dict[str, Any]] = None
    if dir_programs:
        if prog_bs != "ALL":
            selected_prog_entry = next(
                (p for p in dir_programs if pgo_assessment.normalize_program_code(p.get("program_code") or "") == prog_short),
                None,
            )
        if selected_prog_entry is None:
            selected_prog_entry = next(
                (p for p in dir_programs if pgo_assessment.normalize_program_code(p.get("program_code") or "") == "EE"),
                dir_programs[0],
            )

    pgos_ordered: List[Dict[str, Any]] = []
    pgo_lookup: Dict[str, Dict[str, Any]] = {}
    pi_lookup: Dict[str, Dict[str, Any]] = {}

    source_pgos = (selected_prog_entry.get("pgos") or []) if selected_prog_entry else []
    if source_pgos:
        for p in source_pgos:
            pid = str(p.get("pgo_key") or p.get("letter") or p.get("pgo_code") or "").strip().lower()
            if not pid:
                continue
            p_label = str(p.get("pgo_code") or f"PGO {pid}").strip()
            keyword = str(p.get("keyword") or p.get("short_label") or p_label).strip()
            desc = str(p.get("description") or p.get("full_description") or "").strip()
            p_igas = pgo_assessment._parse_iga_tokens(p.get("igas") or "")
            pis_clean: List[Dict[str, Any]] = []
            for pi in (p.get("pis") or []):
                pi_id = str(pi.get("pi_code") or pi.get("pi_id") or "").strip().lower().rstrip(".")
                if not pi_id:
                    continue
                pi_desc = str(pi.get("description") or pi.get("full_text") or "").strip()
                pi_igas = pi_iga_map.get(pi_id) or pgo_assessment._parse_iga_tokens(pi.get("igas") or "") or list(p_igas)
                pi_entry = {
                    "pi_id": pi_id,
                    "pgo_id": pid,
                    "pgo_label": p_label,
                    "description": pi_desc,
                    "igas": pi_igas,
                }
                pis_clean.append(pi_entry)
                pi_lookup[pi_id] = pi_entry
                if pi_igas and pi_id not in pi_iga_map:
                    pi_iga_map[pi_id] = list(pi_igas)
            pgo_entry = {
                "pgo_id": pid,
                "pgo_label": p_label,
                "keyword": keyword,
                "description": desc,
                "igas": p_igas or sorted({g for pi_e in pis_clean for g in pi_e["igas"]}),
                "pis": pis_clean,
            }
            pgos_ordered.append(pgo_entry)
            pgo_lookup[pid] = pgo_entry
    elif pgo_tree:
        for p in pgo_tree:
            pid = str(p.get("pgo_id") or p.get("pgo") or "").strip().lower()
            if not pid:
                continue
            p_label = f"PGO {pid}"
            keyword = str(p.get("keyword") or f"Outcome {pid.upper()}").strip()
            desc = str(p.get("description") or "").strip()
            pis_clean = []
            for pi in (p.get("pis") or []):
                pi_id = str(pi.get("pi_id") or pi.get("pi") or "").strip().lower().rstrip(".")
                if not pi_id:
                    continue
                pi_igas = pi_iga_map.get(pi_id) or []
                pi_entry = {
                    "pi_id": pi_id,
                    "pgo_id": pid,
                    "pgo_label": p_label,
                    "description": str(pi.get("description") or "").strip(),
                    "igas": pi_igas,
                }
                pis_clean.append(pi_entry)
                pi_lookup[pi_id] = pi_entry
            pgo_entry = {
                "pgo_id": pid,
                "pgo_label": p_label,
                "keyword": keyword,
                "description": desc,
                "igas": sorted({g for pi_e in pis_clean for g in pi_e["igas"]}),
                "pis": pis_clean,
            }
            pgos_ordered.append(pgo_entry)
            pgo_lookup[pid] = pgo_entry

    return pgos_ordered, pgo_lookup, pi_lookup, pi_iga_map


def _build_accdb_course_lookup_safe() -> Dict[str, Dict[str, Any]]:
    lookup: Dict[str, Dict[str, Any]] = {}
    bundle = _load_accdb_bundle_readonly()
    for item in (bundle.get("courses") or []):
        if isinstance(item, dict):
            code = _norm_course_code(item.get("code") or "")
            if code and code not in lookup:
                lookup[code] = item
    if not lookup:
        try:
            lookup = pgo_assessment._build_accdb_course_lookup()
        except Exception:
            lookup = {}
    return lookup


def _get_cdio_title_map() -> Dict[str, str]:
    title_map: Dict[str, str] = {}
    try:
        cat = cdio_iga_engine.get_cdio_catalog() or {}
        for sec in (cat.get("sections") or []):
            for std in (sec.get("standards") or []):
                c = str(std.get("code") or "").strip()
                t = str(std.get("title") or "").strip()
                if c:
                    title_map[c] = t
    except Exception:
        pass
    return title_map


def _get_curriculum_graph_safe(program_code: str, cache: Dict[str, Optional[Dict[str, Any]]]) -> Optional[Dict[str, Any]]:
    key = cdio_iga_engine.normalize_program_bs(program_code or "BSEE")
    if key == "ALL":
        key = "BSEE"
    if key in cache:
        return cache[key]
    try:
        cache[key] = curriculum_flowchart.build_curriculum_graph(key)
    except Exception as exc:
        logger.debug("Curriculum graph build skipped for %s: %s", key, exc)
        cache[key] = None
    return cache[key]


def _build_action_item(
    *,
    item_id: str,
    level: str,
    priority: str,
    status: str = STATUS_PLANNED,
    course_code: str = "",
    course_id: str = "",
    section: str = "",
    outcome_ref: str = "",
    gap_evidence: str = "",
    specific_actions: str = "",
    target_metric: str = "",
    responsible_owner: str = "",
    timeline: str = "",
    required_resources: str = "",
    verification_method: str = "",
    is_edited: bool = False,
    is_custom: bool = False,
    edited_by: str = "",
    updated_at_pst: str = "",
) -> Dict[str, Any]:
    norm_level = "program" if str(level).strip().lower() == "program" else "course"
    norm_prio = priority if priority in VALID_PRIORITIES else PRIORITY_MODERATE
    norm_status = status if status in VALID_ACTION_STATUSES else STATUS_PLANNED
    return {
        "item_id": str(item_id).strip(),
        "level": norm_level,
        "priority": norm_prio,
        "status": norm_status,
        "course_code": str(course_code or "").strip(),
        "course_id": str(course_id or "").strip(),
        "section": str(section or "").strip(),
        "outcome_ref": str(outcome_ref or "").strip(),
        "gap_evidence": str(gap_evidence or "").strip(),
        "specific_actions": str(specific_actions or "").strip(),
        "target_metric": str(target_metric or "").strip(),
        "responsible_owner": str(responsible_owner or "").strip(),
        "timeline": str(timeline or "").strip(),
        "required_resources": str(required_resources or "").strip(),
        "verification_method": str(verification_method or "").strip(),
        "is_edited": bool(is_edited),
        "is_custom": bool(is_custom),
        "edited_by": str(edited_by or "").strip(),
        "updated_at_pst": str(updated_at_pst or "").strip(),
    }


def _recompute_action_counts(items: List[Dict[str, Any]]) -> Tuple[Dict[str, int], Dict[str, int]]:
    prio_counts: Dict[str, int] = {p: 0 for p in VALID_PRIORITIES}
    status_counts: Dict[str, int] = {s: 0 for s in VALID_ACTION_STATUSES}
    for it in items:
        if it.get("deleted"):
            continue
        p = str(it.get("priority") or PRIORITY_MODERATE)
        s = str(it.get("status") or STATUS_PLANNED)
        prio_counts[p] = prio_counts.get(p, 0) + 1
        status_counts[s] = status_counts.get(s, 0) + 1
    return prio_counts, status_counts


def _classify_clo_status(pass_pct: Optional[float], target_pct: float, has_scores: bool) -> str:
    if not has_scores or pass_pct is None:
        return CLO_STATUS_PENDING
    if pass_pct >= target_pct:
        return CLO_STATUS_MET
    if pass_pct >= max(0.0, target_pct - 10.0):
        return CLO_STATUS_NEAR
    return CLO_STATUS_NOT_MET


def _classify_pgo_status(
    contributing_courses_count: int,
    assessed_courses_count: int,
    attainment_pct: Optional[float],
    target_pct: float,
) -> str:
    if contributing_courses_count <= 0:
        return PGO_STATUS_UNMAPPED
    if assessed_courses_count <= 0 or attainment_pct is None:
        return PGO_STATUS_PENDING
    if attainment_pct >= target_pct:
        return PGO_STATUS_MET
    if attainment_pct >= max(0.0, target_pct - 10.0):
        return PGO_STATUS_DEVELOPING
    return PGO_STATUS_NOT_MET


def _compute_fa_vs_sa_item_breakdown(
    doc: Dict[str, Any],
    clo_id: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Computes exact per-item pass/fail counts & averages from Step 4 Class Record,
    split cleanly into FA vs SA so root-cause and CLO narratives stay grounded.
    """
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    cats = bp.get("categories") or []
    students = [s for s in (bp.get("students") or []) if isinstance(s, dict)]
    passing_pct = _safe_float(meta.get("passing_percentage"), 75.0) or 75.0
    clo_up = clo_id.strip().upper() if clo_id else None

    items_out: List[Dict[str, Any]] = []
    fa_rates: List[float] = []
    sa_rates: List[float] = []

    for cat in cats:
        if not isinstance(cat, dict):
            continue
        a_type = str(cat.get("assessment_type") or "SA").strip().upper()
        a_code = str(cat.get("assessment_code") or a_type).strip().upper()
        term_lbl = str(cat.get("term") or "").strip()
        for it in (cat.get("items") or []):
            if not isinstance(it, dict):
                continue
            iid = str(it.get("item_id") or "").strip()
            iname = str(it.get("name") or iid).strip()
            aligned = [
                tok.split(":", 1)[0].strip().upper()
                for tok in re.split(r"[,;/]+", str(it.get("co_id") or ""))
                if tok.strip()
            ]
            if clo_up and clo_up not in aligned:
                continue
            pts_map = cqi_engine._dict_item_clo_points(it, aligned)
            total_max = sum(pts_map.values()) if pts_map else (_safe_float(it.get("max_score"), 30.0) or 30.0)
            target_max = float(pts_map.get(clo_up, total_max)) if (clo_up and clo_up in pts_map) else total_max
            if target_max <= 0:
                target_max = 1.0

            scored_cnt = 0
            passed_cnt = 0
            failed_cnt = 0
            base50_vals: List[float] = []
            for st in students:
                raw_scores = st.get("scores") if isinstance(st.get("scores"), dict) else {}
                clo_scores = st.get("clo_scores") if isinstance(st.get("clo_scores"), dict) else {}
                merged = {**clo_scores, **raw_scores}
                has_val = False
                if clo_up:
                    cand_keys = [f"{iid}__{clo_up}", iid]
                    m_num = re.search(r"(\d+)$", clo_up)
                    if m_num:
                        cand_keys.append(f"{iid}_{m_num.group(1)}")
                    for ck in cand_keys:
                        if merged.get(ck) not in (None, ""):
                            try:
                                float(merged[ck])
                                has_val = True
                                break
                            except (TypeError, ValueError):
                                pass
                    if has_val:
                        earned = cqi_engine._dict_student_clo_score({"scores": merged}, iid, clo_up, target_max, total_max)
                else:
                    if merged.get(iid) not in (None, ""):
                        try:
                            earned = float(merged[iid])
                            has_val = True
                        except (TypeError, ValueError):
                            pass
                    elif aligned:
                        for al_c in aligned:
                            if merged.get(f"{iid}__{al_c}") not in (None, ""):
                                has_val = True
                                break
                        if has_val:
                            earned = sum(
                                cqi_engine._dict_student_clo_score(
                                    {"scores": merged}, iid, al_c, float(pts_map.get(al_c, 0.0)), total_max
                                )
                                for al_c in aligned
                            )
                if not has_val:
                    continue
                scored_cnt += 1
                base50 = (earned / target_max) * 50.0 + 50.0
                base50_vals.append(base50)
                if base50 >= passing_pct:
                    passed_cnt += 1
                else:
                    failed_cnt += 1

            avg_b50 = round(sum(base50_vals) / len(base50_vals), 1) if base50_vals else None
            pass_rate = round((passed_cnt / scored_cnt) * 100.0, 1) if scored_cnt > 0 else None
            if pass_rate is not None:
                if a_type == "FA":
                    fa_rates.append(pass_rate)
                else:
                    sa_rates.append(pass_rate)

            items_out.append({
                "item_id": iid,
                "name": iname,
                "term": term_lbl,
                "assessment_type": a_type,
                "assessment_code": a_code,
                "aligned_clos": aligned,
                "max_score": round(target_max, 1),
                "scored_count": scored_cnt,
                "passed_count": passed_cnt,
                "failed_count": failed_cnt,
                "avg_base50": avg_b50,
                "pass_rate_pct": pass_rate,
            })

    summary = {
        "fa_item_count": sum(1 for x in items_out if x["assessment_type"] == "FA"),
        "sa_item_count": sum(1 for x in items_out if x["assessment_type"] != "FA"),
        "fa_avg_pass_rate": round(sum(fa_rates) / len(fa_rates), 1) if fa_rates else None,
        "sa_avg_pass_rate": round(sum(sa_rates) / len(sa_rates), 1) if sa_rates else None,
    }
    return items_out, summary


def _find_prior_term_course(
    doc: Dict[str, Any],
    all_courses: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Finds the most recent prior-term offering of the same normalized course_code."""
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    norm_code = _norm_course_code(doc.get("course_code") or meta.get("course_code") or "")
    cur_id = str(doc.get("id") or doc.get("course_id") or "")
    cur_ay, cur_sem = _extract_doc_ay_sem(doc)
    cur_key = _term_sort_key(cur_ay, cur_sem)
    if not norm_code or cur_key[0] == 0:
        return None

    candidates: List[Tuple[Tuple[int, int], Dict[str, Any]]] = []
    for other in (all_courses or []):
        if not isinstance(other, dict):
            continue
        oid = str(other.get("id") or other.get("course_id") or "")
        if cur_id and oid == cur_id:
            continue
        obp = other.get("blueprint") if isinstance(other.get("blueprint"), dict) else {}
        ometa = obp.get("metadata") if isinstance(obp.get("metadata"), dict) else {}
        ocode = _norm_course_code(other.get("course_code") or ometa.get("course_code") or "")
        if ocode != norm_code:
            continue
        o_ay, o_sem = _extract_doc_ay_sem(other)
        okey = _term_sort_key(o_ay, o_sem)
        if okey[0] > 0 and okey < cur_key:
            candidates.append((okey, other))

    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    return candidates[0][1]


def _match_archived_cqi_cycles(
    course_code: str,
    course_id: str,
    archived_cycles: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    norm_code = _norm_course_code(course_code)
    matched: List[Dict[str, Any]] = []
    for cyc in (archived_cycles or []):
        if not isinstance(cyc, dict):
            continue
        c_cid = str(cyc.get("course_id") or "").strip()
        c_code = _norm_course_code(cyc.get("course_code") or "")
        if (course_id and c_cid == course_id) or (norm_code and c_code == norm_code):
            matched.append(cyc)
    return matched


def _compute_readiness(missing_items: List[str], has_scores: bool, is_approved: bool) -> str:
    if not missing_items and is_approved and has_scores:
        return "Complete / Ready"
    if has_scores or is_approved or len(missing_items) <= 4:
        return "Partial / Provisional"
    return "Incomplete / Pending"


def _compute_data_coverage_label(present: int, total: int) -> str:
    if total <= 0:
        return "0 of 0 pillars"
    pct = (present / total) * 100.0
    return f"{present} of {total} pillars ({pct:.0f}%)"


# ---------------------------------------------------------------------------
# Public API 1: Full Two-Layer Semestral Narrative Bundle
# ---------------------------------------------------------------------------

def build_semestral_narrative_bundle(
    report_dict: Dict[str, Any],
    filtered_courses: List[Dict[str, Any]],
    all_courses: List[Dict[str, Any]],
    archived_cqi_cycles: Optional[List[Dict[str, Any]]] = None,
    uploads_by_course: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    attendance_by_course: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    include_ai: bool = False,
) -> Dict[str, Any]:
    """
    Builds the complete grounded Two-Layer Semestral Narrative Bundle:
      - descriptive_report (per_program 6 sections + per_course 6 subsections)
      - action_plan (program_items, course_items, all_items, counts_by_priority, counts_by_status)
      - pgo_pi_evaluation (pgos, pis, unmapped_pgos, unmapped_pis, coverage_summary)
      - data_completeness_register (rows + overall X of Y counts)
      - fact_sheet (compact grounded JSON for Gemini synthesis)
      - synthesis_mode & synthesis_note
    """
    report = report_dict if isinstance(report_dict, dict) else {}
    f_courses = [c for c in (filtered_courses or []) if isinstance(c, dict)]
    a_courses = [c for c in (all_courses or []) if isinstance(c, dict)]
    arch_cycles = [c for c in (archived_cqi_cycles or []) if isinstance(c, dict)]
    uploads_map = uploads_by_course if isinstance(uploads_by_course, dict) else {}
    attendance_map = attendance_by_course if isinstance(attendance_by_course, dict) else {}

    program_code = str(report.get("program_code") or "BSEE").strip()
    program_label = str(report.get("program_label") or program_code).strip()
    academic_year = str(report.get("academic_year") or "").strip()
    semester = str(report.get("semester") or "").strip()
    term_label = f"{semester}, A.Y. {academic_year}".strip(", ") if (semester or academic_year) else "Selected Term"
    _, revisit_term = cqi_engine.compute_cqi_revisit_schedule(term_label)

    # Index course_rows from report_dict for exact parity with existing Section 1-8 values
    report_row_by_id: Dict[str, Dict[str, Any]] = {}
    for r in (report.get("course_rows") or []):
        if isinstance(r, dict) and r.get("course_id"):
            report_row_by_id[str(r["course_id"])] = r

    # Load authoritative PGO/PI catalog, ACCDB course lookup, CDIO titles, and graph cache
    pgos_catalog, pgo_lookup, pi_lookup, pi_iga_map = _get_authoritative_pgo_pi_catalog(program_code)
    accdb_lookup = _build_accdb_course_lookup_safe()
    cdio_title_map = _get_cdio_title_map()
    graph_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    primary_graph = _get_curriculum_graph_safe(program_code, graph_cache)

    # Accumulators for PGO/PI evaluation across all offered courses
    pgo_acc: Dict[str, Dict[str, Any]] = {}
    pi_acc: Dict[str, Dict[str, Any]] = {}
    for p in pgos_catalog:
        pid = p["pgo_id"]
        pgo_acc[pid] = {
            "pgo_id": pid,
            "pgo_label": p["pgo_label"],
            "keyword": p["keyword"],
            "description": p["description"],
            "target_pct": DEFAULT_PGO_TARGET_PCT,
            "igas": list(p.get("igas") or []),
            "cdio_standards": set(),
            "ied_levels": set(),
            "itu_levels": set(),
            "contributors": [],
            "weighted_scores": [],  # (pct, weight)
            "pi_ids": [pi["pi_id"] for pi in p.get("pis") or []],
        }
        for pi in (p.get("pis") or []):
            pi_id = pi["pi_id"]
            pi_acc[pi_id] = {
                "pi_id": pi_id,
                "pgo_id": pid,
                "pgo_label": p["pgo_label"],
                "description": pi["description"],
                "target_pct": DEFAULT_PGO_TARGET_PCT,
                "igas": list(pi.get("igas") or []),
                "cdio_standards": set(),
                "ied_levels": set(),
                "itu_levels": set(),
                "contributors": [],
                "weighted_scores": [],
            }

    # Global accumulators for Per-Program narrative & Action Plan
    per_course_reports: List[Dict[str, Any]] = []
    completeness_rows: List[Dict[str, Any]] = []
    course_action_items: List[Dict[str, Any]] = []
    program_action_items: List[Dict[str, Any]] = []

    all_clo_pass_vals: List[float] = []
    all_fa_rates: List[float] = []
    all_sa_rates: List[float] = []
    low_theme_counter: Counter[str] = Counter()
    bottleneck_findings: List[Dict[str, Any]] = []
    seen_bottleneck_pairs: Set[Tuple[str, str]] = set()
    prior_term_deltas: List[Dict[str, Any]] = []
    cqi_revisit_summary: Counter[str] = Counter()

    # Data completeness pillar tallies
    dc_syllabus_ok = 0
    dc_mid02_ok = 0
    dc_mid07_ok = 0
    dc_cr_ok = 0
    dc_att_ok = 0
    dc_clo_ok = 0
    dc_ev_ok = 0
    dc_cqi_ok = 0
    dc_ready_cnt = 0
    dc_partial_cnt = 0
    dc_incomplete_cnt = 0

    for doc in f_courses:
        cid = str(doc.get("id") or doc.get("course_id") or "").strip()
        bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
        meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
        r_row = report_row_by_id.get(cid, {})

        course_code = str(doc.get("course_code") or meta.get("course_code") or r_row.get("course_code") or cid).strip()
        course_title = str(doc.get("course_title") or meta.get("course_title") or r_row.get("course_title") or "").strip()
        section = str(doc.get("section") or meta.get("section") or r_row.get("section") or "TBA").strip()
        instructor = str(
            meta.get("faculty_name")
            or doc.get("faculty_name")
            or doc.get("instructor")
            or r_row.get("instructor")
            or doc.get("owner")
            or "Unassigned"
        ).strip()
        doc_progs = r_row.get("programs") or meta.get("programs") or [meta.get("program_code") or program_code]
        course_prog = str(doc_progs[0] if isinstance(doc_progs, list) and doc_progs else doc_progs or program_code)
        c_graph = _get_curriculum_graph_safe(course_prog, graph_cache) or primary_graph

        units = _extract_course_units(doc, c_graph)
        year_level = _extract_course_year_level(doc, c_graph)
        has_scores = _course_has_recorded_scores(doc)

        # Workflow / MID-02 / MID-07 / Grade / Attendance / Uploads / CQI compliance state
        try:
            wf = syllabus_workflow.get_workflow(doc)
        except Exception:
            wf = {}
        wf_status = str(wf.get("status") or r_row.get("syllabus_status") or "draft").strip().lower()
        syllabus_ok = wf_status == "approved"
        syllabus_lbl = r_row.get("syllabus_status_label") or (
            syllabus_workflow.status_label(wf_status) if hasattr(syllabus_workflow, "status_label") else wf_status.replace("_", " ").title()
        )

        cl = wf.get("checklist") if isinstance(wf.get("checklist"), dict) else {}
        mid02_done = bool(cl.get("updated_at") or cl.get("overall_recommendation") or r_row.get("mid02_completed"))
        mid02_lbl = str(r_row.get("mid02_status") or (cl.get("overall_recommendation") or ("Completed" if mid02_done else "Pending Submission")))

        try:
            ack_stats = syllabus_workflow.get_student_acknowledgment_stats(doc)
        except Exception:
            ack_stats = {"total_students": 0, "total_acknowledged": 0, "percentage": 0.0, "meets_threshold": False}
        ack_total = int(ack_stats.get("total_students") or 0)
        ack_done = int(ack_stats.get("total_acknowledged") or 0)
        ack_pct = _safe_float(ack_stats.get("percentage"), 0.0) or 0.0
        mid07_ok = bool(ack_stats.get("meets_threshold"))
        mid07_lbl = f"{ack_pct:.1f}% ({ack_done}/{ack_total})" if ack_total > 0 else "Pending Submission"

        try:
            go = grade_analytics_engine.summarize_course_grade_outcomes(doc)
        except Exception:
            go = {"total_students": len(bp.get("students") or []), "passed": {"count": 0}, "failed": {"count": 0}, "dropped": {"count": 0}, "incomplete": {"count": 0}, "bracket_counts": {}}
        enrolled = _safe_int(go.get("total_students"), len(bp.get("students") or []))
        passed_n = _safe_int((go.get("passed") or {}).get("count"), 0) if has_scores else 0
        failed_n = _safe_int((go.get("failed") or {}).get("count"), 0) if has_scores else 0
        drp_n = _safe_int((go.get("dropped") or {}).get("count"), 0) if has_scores else 0
        inc_n = _safe_int((go.get("incomplete") or {}).get("count"), 0) if has_scores else 0
        pass_rate_grade = round((passed_n / max(1, enrolled - drp_n)) * 100.0, 1) if (has_scores and enrolled > drp_n) else None
        avg_afg = _safe_float(r_row.get("avg_afg_rounded"))
        cr_wf_status = str((doc.get("class_record_workflow") or {}).get("status") or "").strip().lower()
        cr_ok = bool(has_scores and enrolled > 0)
        cr_lbl = (
            f"Finalized (Avg {avg_afg:.2f})"
            if (cr_ok and cr_wf_status in ("finalized", "approved") and avg_afg is not None)
            else (f"Recorded (Avg {avg_afg:.2f})" if (cr_ok and avg_afg is not None) else ("Recorded" if cr_ok else "Pending Submission"))
        )

        # Attendance
        sessions = attendance_map.get(cid)
        if sessions is None:
            sessions = doc.get("attendance_sessions") if isinstance(doc.get("attendance_sessions"), list) else []
        att_pct: Optional[float] = None
        att_ok = False
        att_lbl = "Not Yet Recorded"
        if sessions:
            try:
                att_sum = attendance_engine.build_course_attendance_summary(doc, sessions)
                att_kpis = att_sum.get("kpis") or {}
                conducted = _safe_int(att_kpis.get("conducted_sessions"), 0)
                att_pct = _safe_float(att_kpis.get("average_attendance_pct"))
                att_ok = conducted > 0 or len(sessions) > 0
                att_lbl = f"{att_pct:.1f}% ({len(sessions)} sess)" if (conducted > 0 and att_pct is not None) else f"Recorded ({len(sessions)} sess)"
            except Exception:
                att_lbl = "Recorded"
                att_ok = True

        # Uploads & Evidence
        course_uploads = uploads_map.get(cid)
        if course_uploads is None:
            course_uploads = doc.get("assessment_uploads") if isinstance(doc.get("assessment_uploads"), list) else []
        try:
            ev_idx = assessment_uploads_engine.build_assessment_evidence_index(doc, uploads=course_uploads)
        except Exception:
            ev_idx = {"by_clo": {}, "uploaded_items": [], "missing_items": [], "stats": {}}
        ev_stats = ev_idx.get("stats") or {}
        ev_slots_total = _safe_int(ev_stats.get("total_slots"), 0)
        ev_slots_done = _safe_int(ev_stats.get("uploaded_slots"), 0)
        ev_files = _safe_int(ev_stats.get("total_files"), len(course_uploads))
        ev_ok = ev_slots_done > 0 or ev_files > 0
        ev_lbl = f"{ev_slots_done}/{ev_slots_total} slots ({ev_files} files)" if ev_ok else "Not Yet Uploaded"

        # CQI plan status
        cqi_rec = doc.get("cqi_plan_record") if isinstance(doc.get("cqi_plan_record"), dict) else {}
        bp_cqi = bp.get("cqi_plan") if isinstance(bp.get("cqi_plan"), dict) else {}
        cqi_status_raw = str(cqi_rec.get("status") or bp_cqi.get("status") or "").strip().lower()
        has_cqi_content = bool(cqi_rec.get("plan_data") or bp_cqi.get("action_items") or bp_cqi.get("actions"))
        cqi_ok = bool(cqi_status_raw in ("submitted", "approved", "reviewed", "endorsed", "verified") or (has_cqi_content and cqi_status_raw != "draft"))
        cqi_lbl = str(r_row.get("cqi_status") or (cqi_status_raw.title() if cqi_ok else "Pending Submission"))

        # CLO metrics via existing `clo_narrative_engine.compute_clo_metrics`
        try:
            raw_clo_metrics, _, _ = clo_narrative_engine.compute_clo_metrics(doc, assessment_uploads=course_uploads)
        except Exception as exc:
            logger.debug("compute_clo_metrics failed for %s: %s", cid, exc)
            raw_clo_metrics = []

        # Per-item FA vs SA breakdown for course
        course_items_bd, fa_sa_summary = _compute_fa_vs_sa_item_breakdown(doc)
        if fa_sa_summary["fa_avg_pass_rate"] is not None:
            all_fa_rates.append(fa_sa_summary["fa_avg_pass_rate"])
        if fa_sa_summary["sa_avg_pass_rate"] is not None:
            all_sa_rates.append(fa_sa_summary["sa_avg_pass_rate"])

        clo_ok = any(bool(m.get("has_scores")) for m in raw_clo_metrics)
        clo_lbl = str(r_row.get("clo_status") or ("Pending Submission" if not clo_ok else "Recorded"))

        # Build completeness row (8 institutional pillars)
        missing_items: List[str] = []
        if not syllabus_ok:
            missing_items.append(f"Syllabus ({syllabus_lbl})")
        if not mid02_done:
            missing_items.append("MID-02 Checklist")
        if not mid07_ok:
            missing_items.append(f"MID-07 ({mid07_lbl})")
        if not cr_ok:
            missing_items.append("Class Record Scores")
        if not att_ok:
            missing_items.append("Attendance Sessions")
        if not clo_ok:
            missing_items.append("CLO Report (MID-10)")
        if not ev_ok:
            missing_items.append("FA/SA Evidence Uploads")
        if not cqi_ok:
            missing_items.append("CQI Plan")

        present_pillars = 8 - len(missing_items)
        readiness_status = _compute_readiness(missing_items, cr_ok, syllabus_ok)
        data_coverage_label = _compute_data_coverage_label(present_pillars, 8)

        if syllabus_ok:
            dc_syllabus_ok += 1
        if mid02_done:
            dc_mid02_ok += 1
        if mid07_ok:
            dc_mid07_ok += 1
        if cr_ok:
            dc_cr_ok += 1
        if att_ok:
            dc_att_ok += 1
        if clo_ok:
            dc_clo_ok += 1
        if ev_ok:
            dc_ev_ok += 1
        if cqi_ok:
            dc_cqi_ok += 1
        if readiness_status == "Complete / Ready":
            dc_ready_cnt += 1
        elif readiness_status == "Partial / Provisional":
            dc_partial_cnt += 1
        else:
            dc_incomplete_cnt += 1

        completeness_rows.append({
            "course_id": cid,
            "course_code": course_code,
            "course_title": course_title,
            "section": section,
            "instructor": instructor,
            "syllabus": "Approved" if syllabus_ok else syllabus_lbl,
            "mid02": mid02_lbl,
            "mid07": mid07_lbl,
            "class_record": cr_lbl,
            "attendance": att_lbl,
            "clo_report": clo_lbl,
            "fa_sa_evidence": ev_lbl,
            "cqi_plan": cqi_lbl,
            "readiness_status": readiness_status,
            "data_coverage_label": data_coverage_label,
            "present_pillars": present_pillars,
            "total_pillars": 8,
            "missing_items": missing_items,
        })

        # Map CLOs -> PGO/PI/IGA/CDIO + downstream curriculum cascade
        outcomes_raw_by_id = {
            str(co.get("co_id") or "").strip().upper(): co
            for co in (bp.get("course_outcomes") or [])
            if isinstance(co, dict) and str(co.get("co_id") or "").strip()
        }

        downstream_codes: List[str] = []
        downstream_d_courses: List[str] = []
        critical_path: List[str] = []
        if c_graph:
            try:
                resolved_cc = curriculum_flowchart.resolve_course_code(course_code, c_graph)
                if resolved_cc:
                    tr = curriculum_flowchart.trace_downstream_chain([resolved_cc], c_graph, include_same_term_coreqs=False)
                    downstream_codes = list(tr.get("all_codes") or [])
                    critical_path = list(tr.get("critical_path") or [])
                    for dc in downstream_codes:
                        d_node = c_graph.get("courses_by_code", {}).get(dc, {})
                        d_ieds = {str(m.get("ied") or "").upper() for m in (d_node.get("pgo_pi_mappings") or []) if isinstance(m, dict)}
                        yr_num = _safe_int(d_node.get("year_num"), 0)
                        if "D" in d_ieds or yr_num >= 4:
                            downstream_d_courses.append(dc)
            except Exception as exc:
                logger.debug("Downstream trace failed for %s: %s", course_code, exc)

        clo_items: List[Dict[str, Any]] = []
        course_pgo_pi_links: List[Dict[str, Any]] = []
        seen_link_keys: Set[Tuple[str, str]] = set()
        weak_clo_details: List[Dict[str, Any]] = []
        met_clo_count = 0
        scored_clo_count = 0
        course_scored_vals: List[float] = []
        course_ied_set: Set[str] = set()
        course_weak_ie_for_d = False

        for m in raw_clo_metrics:
            co_id = str(m.get("co_id") or "CLO1").strip().upper()
            raw_co = outcomes_raw_by_id.get(co_id, {})
            desc = str(m.get("description") or raw_co.get("description") or "").strip()
            target_pct = _safe_float(m.get("target_class_pass_pct"), DEFAULT_TARGET_PASS_PCT) or DEFAULT_TARGET_PASS_PCT
            target_score_pct = _safe_float(m.get("target_score_pct"), DEFAULT_TARGET_SCORE_PCT) or DEFAULT_TARGET_SCORE_PCT
            clo_has_scores = bool(m.get("has_scores"))
            actual_pct = round(float(m["pass_pct"]), 1) if (clo_has_scores and m.get("pass_pct") is not None) else None
            signed_gap = round(actual_pct - target_pct, 1) if actual_pct is not None else None
            status_lbl = _classify_clo_status(actual_pct, target_pct, clo_has_scores)

            if clo_has_scores and actual_pct is not None:
                scored_clo_count += 1
                course_scored_vals.append(actual_pct)
                all_clo_pass_vals.append(actual_pct)
                if status_lbl == CLO_STATUS_MET:
                    met_clo_count += 1
                elif status_lbl in (CLO_STATUS_NOT_MET, CLO_STATUS_NEAR):
                    weak_clo_details.append((co_id, status_lbl, actual_pct, target_pct, signed_gap, desc))
                    # Extract short theme words from description
                    for kw in ("design", "analysis", "experiment", "circuit", "modeling", "ethics", "communication", "team", "safety", "simulation", "power", "control", "signal", "programming", "mathematics"):
                        if kw in desc.lower():
                            low_theme_counter[kw.title()] += 1

            # Resolve PGO/PI/IGA/CDIO tags
            aligns = pgo_assessment._resolve_clo_alignments(
                course_code=course_code,
                co=raw_co or {"co_id": co_id, "program_outcomes": m.get("pgo_code", ""), "performance_indicator": m.get("performance_indicator", "")},
                accdb_lookup=accdb_lookup,
                pgo_lookup=pgo_lookup,
                pi_lookup=pi_lookup,
                pi_iga_lookup=pi_iga_map,
            )
            cdio_tags = list(m.get("cdio_tags") or [])
            if not cdio_tags:
                try:
                    c_cdio = cdio_iga_engine._resolve_clo_iga_and_cdio(doc, raw_co or {"co_id": co_id, "description": desc}, accdb_lookup)
                    cdio_tags = [str(s.get("code") or s) if isinstance(s, dict) else str(s) for s in (c_cdio.get("cdio_standards") or [])]
                except Exception:
                    cdio_tags = []
            iga_tags = list(m.get("iga_tags") or [])
            if not iga_tags:
                iga_tags = sorted({g for a in aligns for g in (a.get("igas") or [])})

            # Contributing FA/SA items for this CLO
            clo_fa_sa_items, _ = _compute_fa_vs_sa_item_breakdown(doc, clo_id=co_id)
            ev_info = m.get("evidence") if isinstance(m.get("evidence"), dict) else {}
            up_files = [
                {
                    "filename": str(u.get("filename") or ""),
                    "assessment_code": str(u.get("assessment_code") or ""),
                    "item_id": str(u.get("item_id") or ""),
                }
                for u in (ev_info.get("uploaded_files") or [])
                if isinstance(u, dict)
            ]
            miss_ev = [
                str(mi.get("label") or mi.get("title") or mi.get("item_id") or "Assessment")
                for mi in (ev_info.get("missing_assessments") or [])
                if isinstance(mi, dict)
            ]

            pgo_tags = sorted({a["pgo_label"] for a in aligns if a.get("pgo_label")})
            pi_tags = sorted({a["pi_id"] for a in aligns if a.get("pi_id")})
            ied_tags = sorted({a["ied"] for a in aligns if a.get("ied")})
            itu_tags = sorted({cdio_iga_engine.IED_TO_ITU.get(i, "I") for i in ied_tags})
            course_ied_set.update(ied_tags)

            if status_lbl in (CLO_STATUS_NOT_MET, CLO_STATUS_NEAR) and (set(ied_tags) & {"I", "E"}) and downstream_d_courses:
                course_weak_ie_for_d = True

            # Accumulate into PGO/PI evaluation buckets (never fake 0% when unscored!)
            for a in aligns:
                pid = str(a.get("pgo_id") or "").strip().lower()
                pi_id = str(a.get("pi_id") or "").strip().lower().rstrip(".")
                ied = str(a.get("ied") or "I").strip().upper()
                itu = cdio_iga_engine.IED_TO_ITU.get(ied, "I")
                a_igas = list(a.get("igas") or iga_tags)

                if pid and pid not in pgo_acc:
                    pgo_acc[pid] = {
                        "pgo_id": pid,
                        "pgo_label": str(a.get("pgo_label") or f"PGO {pid}"),
                        "keyword": str(a.get("pgo_keyword") or f"Outcome {pid.upper()}"),
                        "description": str(a.get("pgo_description") or ""),
                        "target_pct": DEFAULT_PGO_TARGET_PCT,
                        "igas": list(a_igas),
                        "cdio_standards": set(),
                        "ied_levels": set(),
                        "itu_levels": set(),
                        "contributors": [],
                        "weighted_scores": [],
                        "pi_ids": [],
                    }
                if pi_id and pi_id not in pi_acc:
                    pi_acc[pi_id] = {
                        "pi_id": pi_id,
                        "pgo_id": pid,
                        "pgo_label": str(a.get("pgo_label") or f"PGO {pid}"),
                        "description": str(a.get("pi_description") or ""),
                        "target_pct": DEFAULT_PGO_TARGET_PCT,
                        "igas": list(a_igas),
                        "cdio_standards": set(),
                        "ied_levels": set(),
                        "itu_levels": set(),
                        "contributors": [],
                        "weighted_scores": [],
                    }
                    if pid in pgo_acc and pi_id not in pgo_acc[pid]["pi_ids"]:
                        pgo_acc[pid]["pi_ids"].append(pi_id)

                wt = float(max(1, _safe_int(m.get("scored_students"), enrolled or 1)))
                contrib_rec = {
                    "course_id": cid,
                    "course_code": course_code,
                    "section": section,
                    "co_id": co_id,
                    "ied": ied,
                    "itu": itu,
                    "attainment_pct": actual_pct,
                    "target_pct": target_pct,
                    "signed_gap": signed_gap,
                    "status": status_lbl,
                    "weight": wt,
                }
                if pid in pgo_acc:
                    pb = pgo_acc[pid]
                    pb["ied_levels"].add(ied)
                    pb["itu_levels"].add(itu)
                    pb["cdio_standards"].update(cdio_tags)
                    for g in a_igas:
                        if g not in pb["igas"]:
                            pb["igas"].append(g)
                    pb["contributors"].append(contrib_rec)
                    if actual_pct is not None:
                        pb["weighted_scores"].append((actual_pct, wt))
                if pi_id in pi_acc:
                    pib = pi_acc[pi_id]
                    pib["ied_levels"].add(ied)
                    pib["itu_levels"].add(itu)
                    pib["cdio_standards"].update(cdio_tags)
                    for g in a_igas:
                        if g not in pib["igas"]:
                            pib["igas"].append(g)
                    pib["contributors"].append(contrib_rec)
                    if actual_pct is not None:
                        pib["weighted_scores"].append((actual_pct, wt))

                lkey = (pid, pi_id)
                if lkey not in seen_link_keys:
                    seen_link_keys.add(lkey)
                    course_pgo_pi_links.append({
                        "pgo_id": pid,
                        "pgo_label": str(a.get("pgo_label") or f"PGO {pid}"),
                        "pi_id": pi_id,
                        "ied": ied,
                        "itu": itu,
                        "igas": list(a_igas),
                        "cdio_tags": list(cdio_tags),
                        "aligned_clos": [co_id],
                    })
                else:
                    for existing_lnk in course_pgo_pi_links:
                        if existing_lnk["pgo_id"] == pid and existing_lnk["pi_id"] == pi_id:
                            if co_id not in existing_lnk["aligned_clos"]:
                                existing_lnk["aligned_clos"].append(co_id)
                            break

            clo_items.append({
                "co_id": co_id,
                "statement": desc,
                "pgo_tags": pgo_tags,
                "pi_tags": pi_tags,
                "iga_tags": iga_tags,
                "cdio_tags": cdio_tags,
                "ied_levels": ied_tags,
                "itu_levels": itu_tags,
                "target_score_pct": round(target_score_pct, 1),
                "target_pct": round(target_pct, 1),
                "actual_pct": actual_pct,
                "signed_gap": signed_gap,
                "status": status_lbl,
                "total_students": _safe_int(m.get("total_students"), enrolled),
                "scored_students": _safe_int(m.get("scored_students"), 0),
                "passed_count": _safe_int(m.get("passed_count"), 0) if clo_has_scores else None,
                "failed_count": _safe_int(m.get("failed_count"), 0) if clo_has_scores else None,
                "weakest_sa_label": str(m.get("weakest_sa_label") or "").strip(),
                "fa_sa_items": clo_fa_sa_items,
                "uploaded_evidence": up_files,
                "missing_evidence": miss_ev,
            })

        # Track prerequisite bottleneck if weak I/E course or elevated fail rate unlocks downstream D courses
        if downstream_d_courses and (course_weak_ie_for_d or (pass_rate_grade is not None and pass_rate_grade < 70.0)):
            bkey = (_norm_course_code(course_code), section)
            if bkey not in seen_bottleneck_pairs:
                seen_bottleneck_pairs.add(bkey)
                bottleneck_findings.append({
                    "course_id": cid,
                    "course_code": course_code,
                    "section": section,
                    "instructor": instructor,
                    "ied_levels": sorted(course_ied_set) or ["I"],
                    "downstream_d_courses": downstream_d_courses[:8],
                    "all_downstream_count": len(downstream_codes),
                    "critical_path": critical_path,
                    "weak_clos": [w[0] for w in weak_clo_details],
                    "pass_rate_grade": pass_rate_grade,
                })

        # Prior-term longitudinal comparison & 1-Year CQI Revisit status
        prior_doc = _find_prior_term_course(doc, a_courses)
        prior_delta_text = "No prior-term offering found in historical records for longitudinal comparison."
        prior_avg_clo: Optional[float] = None
        cur_avg_clo = round(sum(course_scored_vals) / len(course_scored_vals), 1) if course_scored_vals else None
        if prior_doc:
            p_ay, p_sem = _extract_doc_ay_sem(prior_doc)
            try:
                p_metrics, _, _ = clo_narrative_engine.compute_clo_metrics(prior_doc)
                p_vals = [float(pm["pass_pct"]) for pm in p_metrics if pm.get("has_scores") and pm.get("pass_pct") is not None]
                prior_avg_clo = round(sum(p_vals) / len(p_vals), 1) if p_vals else None
            except Exception:
                prior_avg_clo = None
            if cur_avg_clo is not None and prior_avg_clo is not None:
                delta = round(cur_avg_clo - prior_avg_clo, 1)
                trend = "improvement" if delta > 0.05 else ("decline" if delta < -0.05 else "no change")
                prior_delta_text = (
                    f"Prior term ({p_sem}, A.Y. {p_ay}) avg CLO attainment: {prior_avg_clo:.1f}% vs. current {cur_avg_clo:.1f}% "
                    f"(delta: {delta:+.1f} pp, {trend})."
                )
                prior_term_deltas.append({
                    "course_code": course_code,
                    "section": section,
                    "prior_term": f"{p_sem}, A.Y. {p_ay}",
                    "prior_avg_clo": prior_avg_clo,
                    "current_avg_clo": cur_avg_clo,
                    "delta_pp": delta,
                })
            else:
                prior_delta_text = (
                    f"Prior term offering found ({p_sem}, A.Y. {p_ay}), but comparable scored CLO metrics are pending "
                    f"(prior={_fmt_pct(prior_avg_clo)}, current={_fmt_pct(cur_avg_clo)})."
                )

        matched_cycles = _match_archived_cqi_cycles(course_code, cid, arch_cycles)
        if matched_cycles:
            cyc = matched_cycles[0]
            rev_st = str(cyc.get("overall_revisit_status") or cyc.get("revisit_status") or "Pending").strip()
            rev_due = str(cyc.get("revisit_due_date") or cyc.get("revisit_date") or "").strip()
            cqi_revisit_summary[rev_st] += 1
            revisit_text = f"1-Year CQI Revisit: {rev_st}" + (f" (Due: {rev_due})" if rev_due else "") + f" from archived cycle {cyc.get('semester_ay') or cyc.get('archive_id') or ''}."
        elif cqi_ok:
            revisit_st_live = cqi_engine.evaluate_revisit_status(
                cqi_rec or {"course_id": cid, "course_code": course_code, "semester_ay": term_label, "status": cqi_status_raw},
                all_courses=a_courses,
            )
            cqi_revisit_summary[revisit_st_live] += 1
            revisit_text = f"1-Year CQI Revisit Status: {revisit_st_live} (next evaluation cycle: {revisit_term})."
        else:
            cqi_revisit_summary["Pending Submission"] += 1
            revisit_text = f"1-Year CQI Revisit: Pending Submission (no approved/archived CQI Plan recorded yet; target next cycle: {revisit_term})."

        # Compose 6 Per-Course Subsections
        units_str = f"{units:.1f}" if units is not None else "N/A"
        grade_metrics = {
            "enrolled": enrolled,
            "passed": passed_n if has_scores else None,
            "failed": failed_n if has_scores else None,
            "dropped": drp_n if has_scores else None,
            "incomplete": inc_n if has_scores else None,
            "pass_rate_pct": pass_rate_grade,
            "avg_afg_rounded": avg_afg,
            "has_scores": has_scores,
            "fa_avg_pass_rate": fa_sa_summary["fa_avg_pass_rate"],
            "sa_avg_pass_rate": fa_sa_summary["sa_avg_pass_rate"],
        }

        sub_context = (
            f"{course_code} ({course_title or 'Course'}) — Section {section} | Year Level: {year_level or 'Unassigned'} | "
            f"Units: {units_str} | Instructor: {instructor}. Enrolled: {enrolled} student(s). "
            f"Readiness: {readiness_status} ({data_coverage_label}). Syllabus: {syllabus_lbl}; MID-02: {mid02_lbl}; MID-07: {mid07_lbl}; "
            f"Attendance: {att_lbl}; Evidence Uploads: {ev_lbl}."
        )
        if has_scores:
            sub_grade = (
                f"Grade outcomes across {enrolled} enrolled student(s): Passed={passed_n}, Failed={failed_n}, "
                f"INC={inc_n}, DRP={drp_n} (Pass rate excluding DRP: {_fmt_pct(pass_rate_grade)}). "
                f"Average rounded AFG: {f'{avg_afg:.2f}' if avg_afg is not None else 'N/A'}. "
                f"FA vs. SA average item pass rate: FA={_fmt_pct(fa_sa_summary['fa_avg_pass_rate'])}, "
                f"SA={_fmt_pct(fa_sa_summary['sa_avg_pass_rate'])} ({fa_sa_summary['fa_item_count']} FA, {fa_sa_summary['sa_item_count']} SA item(s))."
            )
        else:
            sub_grade = (
                f"Class Record scores are Pending Submission for {course_code} ({section}) ({enrolled} student(s) on roster). "
                f"No pass/fail percentages or AFG averages are reported to avoid treating missing data as 0%."
            )

        if clo_items:
            clo_lines = [
                f"{met_clo_count} of {scored_clo_count} scored CLO(s) met target ({len(clo_items) - scored_clo_count} pending)."
            ]
            for ci in clo_items:
                tag_str = ", ".join(filter(None, [
                    f"PGO: {'/'.join(ci['pgo_tags'])}" if ci["pgo_tags"] else "",
                    f"PI: {'/'.join(ci['pi_tags'])}" if ci["pi_tags"] else "",
                    f"IGA: {'/'.join(ci['iga_tags'])}" if ci["iga_tags"] else "",
                    f"CDIO: {'/'.join(ci['cdio_tags'][:4])}" if ci["cdio_tags"] else "",
                ]))
                ev_note = (
                    f"{len(ci['uploaded_evidence'])} uploaded"
                    + (f", {len(ci['missing_evidence'])} missing" if ci["missing_evidence"] else "")
                )
                pf_label = f"{ci['passed_count']}/{ci['failed_count']}" if ci["passed_count"] is not None else "Pending"
                clo_lines.append(
                    f"- {ci['co_id']} [{ci['status']}]: Actual {_fmt_pct(ci['actual_pct'])} vs. Target {ci['target_pct']:.1f}% "
                    f"(Gap: {_fmt_gap(ci['signed_gap'])}) | P/F: {pf_label} | "
                    f"Evidence: {ev_note}" + (f" | {tag_str}" if tag_str else "")
                )
            sub_clo = "\n".join(clo_lines)
        else:
            sub_clo = f"No Course Learning Outcomes (CLOs) are configured yet for {course_code} ({section})."

        if course_pgo_pi_links:
            link_summary = "; ".join(
                f"{lnk['pgo_label']}/{lnk['pi_id']} [{lnk['ied']}/{lnk['itu']}] (CLOs: {', '.join(lnk['aligned_clos'])})"
                for lnk in course_pgo_pi_links[:10]
            )
            if len(course_pgo_pi_links) > 10:
                link_summary += f" (+{len(course_pgo_pi_links) - 10} more)"
            cascade_note = ""
            if course_weak_ie_for_d and downstream_d_courses:
                cascade_note = (
                    f" DOWNSTREAM RISK: Weak I/E outcome attainment in {course_code} affects {len(downstream_d_courses)} "
                    f"downstream Demonstrative (D) / senior course(s): {', '.join(downstream_d_courses[:6])}."
                )
            elif downstream_codes:
                cascade_note = f" Unlocks {len(downstream_codes)} downstream course(s): {', '.join(downstream_codes[:5])}."
            sub_pgo_pi = f"Contributes to {len(course_pgo_pi_links)} PGO/PI mapping(s): {link_summary}.{cascade_note}"
        else:
            sub_pgo_pi = f"No authoritative PGO/PI mappings resolved for {course_code} ({section})."

        # Root cause: explicitly separate Observed Quantitative Metrics from Tentative Hypotheses
        weak_items = sorted(
            [it for it in course_items_bd if it["pass_rate_pct"] is not None and it["pass_rate_pct"] < 70.0],
            key=lambda x: x["pass_rate_pct"],
        )
        obs_parts = [
            f"Observed Quantitative Metrics:",
            f"- Grade Pass Rate: {_fmt_pct(pass_rate_grade)} | Avg AFG: {f'{avg_afg:.2f}' if avg_afg is not None else 'Pending'} | CLO Avg Attainment: {_fmt_pct(cur_avg_clo)}.",
            f"- FA vs SA Item Pass Rate: FA={_fmt_pct(fa_sa_summary['fa_avg_pass_rate'])}, SA={_fmt_pct(fa_sa_summary['sa_avg_pass_rate'])}.",
            f"- Attendance: {att_lbl} | MID-07 Ack: {mid07_lbl} | Evidence: {ev_lbl}.",
        ]
        if weak_items:
            obs_parts.append(
                "- Lowest-scoring assessment items: "
                + ", ".join(f"{wi['item_id']} ({wi['assessment_type']}, avg {wi['avg_base50']}, {wi['pass_rate_pct']:.1f}% pass)" for wi in weak_items[:4])
                + "."
            )
        hyp_parts = ["Tentative Hypotheses (Pending Faculty Verification):"]
        if not has_scores:
            hyp_parts.append("- Assessment scoring is incomplete or not yet encoded; instructional diagnostics cannot be finalized until Step 4 Class Records are submitted.")
        elif weak_clo_details:
            if fa_sa_summary["fa_avg_pass_rate"] is not None and fa_sa_summary["sa_avg_pass_rate"] is not None and (fa_sa_summary["fa_avg_pass_rate"] - fa_sa_summary["sa_avg_pass_rate"]) >= 12.0:
                hyp_parts.append("- Divergence between higher FA and lower SA pass rates suggests possible transfer/exam-readiness gaps under timed summative conditions.")
            else:
                hyp_parts.append("- Persistent low attainment across aligned tasks may indicate conceptual scaffolding gaps or cognitive-level mismatch between practice items and summative assessments.")
            if att_pct is not None and att_pct < 80.0:
                hyp_parts.append(f"- Lower average attendance ({att_pct:.1f}%) may have reduced exposure to guided worked examples for weak CLO(s).")
            if not ev_ok:
                hyp_parts.append("- Missing uploaded FA/SA evidence prevents independent rubric and TOS alignment audit.")
        else:
            hyp_parts.append("- Observed metrics meet or exceed target thresholds; sustain current instructional pacing while monitoring borderline learners and assessment rigor.")
        sub_root = "\n".join(obs_parts + [""] + hyp_parts)

        sub_long_cqi = f"{prior_delta_text} {revisit_text}"

        subsections = [
            {"id": "context", "title": COURSE_SUBSECTION_DEFS[0][1], "content": sub_context, "is_edited": False},
            {"id": "grade_summary", "title": COURSE_SUBSECTION_DEFS[1][1], "content": sub_grade, "is_edited": False},
            {"id": "clo_analysis", "title": COURSE_SUBSECTION_DEFS[2][1], "content": sub_clo, "is_edited": False},
            {"id": "pgo_pi_contribution", "title": COURSE_SUBSECTION_DEFS[3][1], "content": sub_pgo_pi, "is_edited": False},
            {"id": "root_cause", "title": COURSE_SUBSECTION_DEFS[4][1], "content": sub_root, "is_edited": False},
            {"id": "longitudinal_cqi", "title": COURSE_SUBSECTION_DEFS[5][1], "content": sub_long_cqi, "is_edited": False},
        ]

        per_course_reports.append({
            "course_id": cid,
            "course_code": course_code,
            "course_title": course_title,
            "section": section,
            "year_level": year_level,
            "instructor": instructor,
            "units": units,
            "readiness_status": readiness_status,
            "data_coverage_label": data_coverage_label,
            "enrolled": enrolled,
            "grade_summary_metrics": grade_metrics,
            "clo_items": clo_items,
            "pgo_pi_links": course_pgo_pi_links,
            "downstream_d_courses": downstream_d_courses,
            "subsections": subsections,
        })

        # --- Generate Course-Level 7-Field Action Items (zero boilerplate) ---
        owner_str = f"{instructor} ({course_code} {section})" if instructor != "Unassigned" else f"Assigned Instructor ({course_code} {section})"
        for co_id, st_lbl, act_p, tgt_p, gap_p, desc_txt in weak_clo_details:
            ci_match = next((x for x in clo_items if x["co_id"] == co_id), {})
            w_sa = ci_match.get("weakest_sa_label") or "aligned summative assessments"
            pf_str = f"{ci_match.get('passed_count', 0)} passed / {ci_match.get('failed_count', 0)} failed"
            pgo_ref = ", ".join(ci_match.get("pgo_tags") or []) or "Unmapped PGO"
            pi_ref = ", ".join(ci_match.get("pi_tags") or []) or "N/A"
            is_crit = (st_lbl == CLO_STATUS_NOT_MET and gap_p is not None and gap_p <= -15.0) or course_weak_ie_for_d
            prio = PRIORITY_CRITICAL if is_crit else (PRIORITY_HIGH if st_lbl == CLO_STATUS_NOT_MET else PRIORITY_MODERATE)
            goal_p = round(max(tgt_p, min(95.0, act_p + 15.0)), 1)
            miss_ev_c = ci_match.get("missing_evidence") or []
            course_action_items.append(_build_action_item(
                item_id=f"ACT-C-{_compact_slug(course_code)}-{_compact_slug(section)}-{_compact_slug(co_id)}",
                level="course",
                priority=prio,
                course_code=course_code,
                course_id=cid,
                section=section,
                outcome_ref=f"{co_id} ({pgo_ref}; PI: {pi_ref})",
                gap_evidence=(
                    f"{course_code} ({section}) {co_id} attained {act_p:.1f}% vs. {tgt_p:.1f}% target "
                    f"(gap: {gap_p:+.1f} pp; {pf_str}). Weakest SA: {w_sa}."
                    + (f" Missing evidence: {', '.join(miss_ev_c[:2])}." if miss_ev_c else "")
                    + (f" Downstream D-course exposure: {', '.join(downstream_d_courses[:3])}." if (course_weak_ie_for_d and downstream_d_courses) else "")
                ),
                specific_actions=(
                    f"1) Deliver targeted review session on '{_trunc(desc_txt, 75)}' prior to {w_sa}. "
                    f"2) Add 2 graded formative practice sets with worked rubric exemplars aligned to {co_id}. "
                    f"3) Audit TOS cognitive-level balance for {course_code} ({section}) and upload missing assessment scripts."
                ),
                target_metric=f"Increase {course_code} ({section}) {co_id} attainment from {act_p:.1f}% to >= {goal_p:.1f}% (target >= {tgt_p:.1f}%).",
                responsible_owner=owner_str,
                timeline=f"Next Offering ({revisit_term}; Weeks 1-8 Mid-Term Audit)",
                required_resources=f"Revised Part IX learning plan, TOS matrix, worked exemplars, and FA/SA instruments for {co_id}.",
                verification_method=f"Verify {co_id} CLO Report pass rate and Step 4 item pass rate for {w_sa} during the next-offering 1-Year CQI Revisit.",
            ))

        # Course-level data compliance gap item (if any key compliance pillar is missing)
        if missing_items:
            high_miss = any(k in " ".join(missing_items) for k in ("Class Record", "CLO Report", "Syllabus"))
            course_action_items.append(_build_action_item(
                item_id=f"ACT-DC-{_compact_slug(course_code)}-{_compact_slug(section)}",
                level="course",
                priority=PRIORITY_HIGH if high_miss else PRIORITY_MODERATE,
                course_code=course_code,
                course_id=cid,
                section=section,
                outcome_ref="Data Compliance & Documentation",
                gap_evidence=(
                    f"{course_code} ({section}) readiness is '{readiness_status}' ({data_coverage_label}); "
                    f"missing {len(missing_items)} pillar(s): {', '.join(missing_items)}."
                ),
                specific_actions=(
                    f"Submit and finalize missing deliverables for {course_code} ({section}): "
                    + "; ".join(f"complete {mi}" for mi in missing_items[:4])
                    + ("." if len(missing_items) <= 4 else f"; plus {len(missing_items) - 4} remaining item(s).")
                ),
                target_metric=f"Achieve 8 of 8 complete pillars ('Complete / Ready') for {course_code} ({section}).",
                responsible_owner=owner_str,
                timeline=f"Within 14 Calendar Days / Before {semester} Archive Lock",
                required_resources="Course syllabus file, MID-02/MID-07 sign-offs, finalized Step 4 Class Record, Step 5 uploads, and Step 8 CQI form.",
                verification_method="Re-run Semestral Program Report and verify readiness_status == 'Complete / Ready' with 0 missing_items.",
            ))

    # --- Finalize PGO & PI Evaluation Structures ---
    def _finalize_outcome_node(bucket: Dict[str, Any], is_pgo: bool) -> Dict[str, Any]:
        contribs = bucket["contributors"]
        distinct_courses = sorted({f"{c['course_code']} ({c['section']})" for c in contribs})
        assessed_contribs = [c for c in contribs if c["attainment_pct"] is not None]
        distinct_assessed_courses = sorted({f"{c['course_code']} ({c['section']})" for c in assessed_contribs})
        ws = bucket["weighted_scores"]
        if ws:
            tot_w = sum(w for _, w in ws)
            w_avg = round(sum(v * w for v, w in ws) / tot_w, 1) if tot_w > 0 else round(sum(v for v, _ in ws) / len(ws), 1)
            s_avg = round(sum(v for v, _ in ws) / len(ws), 1)
        else:
            w_avg = None
            s_avg = None
        tgt = float(bucket.get("target_pct") or DEFAULT_PGO_TARGET_PCT)
        signed_gap = round(w_avg - tgt, 1) if w_avg is not None else None
        status = _classify_pgo_status(len(distinct_courses), len(distinct_assessed_courses), w_avg, tgt)

        strongest: Optional[Dict[str, Any]] = None
        weakest: Optional[Dict[str, Any]] = None
        outlier_flag = False
        if assessed_contribs:
            sorted_c = sorted(assessed_contribs, key=lambda x: x["attainment_pct"])
            w_item = sorted_c[0]
            s_item = sorted_c[-1]
            weakest = {
                "course_code": w_item["course_code"],
                "section": w_item["section"],
                "co_id": w_item["co_id"],
                "attainment_pct": w_item["attainment_pct"],
            }
            strongest = {
                "course_code": s_item["course_code"],
                "section": s_item["section"],
                "co_id": s_item["co_id"],
                "attainment_pct": s_item["attainment_pct"],
            }
            if (s_item["attainment_pct"] - w_item["attainment_pct"]) >= 20.0:
                outlier_flag = True

        cdio_list = sorted(bucket["cdio_standards"])
        base = {
            "pgo_id": bucket["pgo_id"],
            "pgo_label": bucket["pgo_label"],
            "description": bucket["description"],
            "target_pct": tgt,
            "attainment_pct": w_avg,
            "simple_avg_pct": s_avg,
            "signed_gap": signed_gap,
            "status": status,
            "ied_levels": sorted(bucket["ied_levels"]),
            "itu_levels": sorted(bucket["itu_levels"]),
            "igas": sorted(set(bucket["igas"])),
            "cdio_standards": [
                {"code": c, "title": cdio_title_map.get(c, c)} for c in cdio_list[:8]
            ],
            "contributing_courses_count": len(distinct_courses),
            "assessed_courses_count": len(distinct_assessed_courses),
            "contributing_courses": distinct_courses,
            "strongest_contributor": strongest,
            "weakest_contributor": weakest,
            "outlier_spread_flag": outlier_flag,
            "contributors": [
                {
                    "course_code": c["course_code"],
                    "section": c["section"],
                    "co_id": c["co_id"],
                    "ied": c["ied"],
                    "itu": c["itu"],
                    "attainment_pct": c["attainment_pct"],
                    "status": c["status"],
                }
                for c in contribs
            ],
        }
        if is_pgo:
            base["keyword"] = bucket.get("keyword") or bucket["pgo_label"]
            base["pi_ids"] = list(bucket.get("pi_ids") or [])
        else:
            base["pi_id"] = bucket["pi_id"]
        return base

    pgo_order_keys = [p["pgo_id"] for p in pgos_catalog] + sorted(k for k in pgo_acc if k not in {p["pgo_id"] for p in pgos_catalog})
    pgos_eval = [_finalize_outcome_node(pgo_acc[k], is_pgo=True) for k in pgo_order_keys if k in pgo_acc]
    pis_eval = [_finalize_outcome_node(pi_acc[k], is_pgo=False) for k in sorted(pi_acc.keys())]

    unmapped_pgos = [p["pgo_label"] for p in pgos_eval if p["status"] == PGO_STATUS_UNMAPPED]
    pending_pgos = [p["pgo_label"] for p in pgos_eval if p["status"] == PGO_STATUS_PENDING]
    met_pgos = [p for p in pgos_eval if p["status"] == PGO_STATUS_MET]
    dev_pgos = [p for p in pgos_eval if p["status"] == PGO_STATUS_DEVELOPING]
    not_met_pgos = [p for p in pgos_eval if p["status"] == PGO_STATUS_NOT_MET]

    unmapped_pis = [p["pi_id"] for p in pis_eval if p["status"] == PGO_STATUS_UNMAPPED]
    pending_pis = [p["pi_id"] for p in pis_eval if p["status"] == PGO_STATUS_PENDING]
    assessed_pgo_vals = [p["attainment_pct"] for p in pgos_eval if p["attainment_pct"] is not None]

    coverage_summary = {
        "total_pgos": len(pgos_eval),
        "mapped_pgos": len(pgos_eval) - len(unmapped_pgos),
        "assessed_pgos": len(assessed_pgo_vals),
        "met_pgos": len(met_pgos),
        "developing_pgos": len(dev_pgos),
        "not_met_pgos": len(not_met_pgos),
        "pending_pgos": len(pending_pgos),
        "unmapped_pgos_count": len(unmapped_pgos),
        "total_pis": len(pis_eval),
        "mapped_pis": len(pis_eval) - len(unmapped_pis),
        "assessed_pis": sum(1 for p in pis_eval if p["attainment_pct"] is not None),
        "unmapped_pis_count": len(unmapped_pis),
        "avg_pgo_attainment_pct": round(sum(assessed_pgo_vals) / len(assessed_pgo_vals), 1) if assessed_pgo_vals else None,
        "target_pct": DEFAULT_PGO_TARGET_PCT,
    }

    pgo_pi_evaluation = {
        "pgos": pgos_eval,
        "pis": pis_eval,
        "unmapped_pgos": unmapped_pgos,
        "unmapped_pis": unmapped_pis,
        "pending_pgos": pending_pgos,
        "pending_pis": pending_pis,
        "coverage_summary": coverage_summary,
    }

    # --- Generate Program-Level 7-Field Action Items ---
    ph_owner = f"{program_code} Program Head & Curriculum Committee"
    for p in pgos_eval:
        if p["status"] in (PGO_STATUS_NOT_MET, PGO_STATUS_DEVELOPING):
            w = p.get("weakest_contributor") or {}
            s = p.get("strongest_contributor") or {}
            w_desc = f"{w.get('course_code')} ({w.get('section')}) {w.get('co_id')}: {_fmt_pct(w.get('attainment_pct'))}" if w else "N/A"
            s_desc = f"{s.get('course_code')} ({s.get('section')}) {s.get('co_id')}: {_fmt_pct(s.get('attainment_pct'))}" if s else "N/A"
            prio = PRIORITY_CRITICAL if p["status"] == PGO_STATUS_NOT_MET else PRIORITY_HIGH
            goal_p = round(max(p["target_pct"], min(95.0, (p["attainment_pct"] or 60.0) + 12.0)), 1)
            program_action_items.append(_build_action_item(
                item_id=f"ACT-P-PGO-{_compact_slug(p['pgo_id'])}",
                level="program",
                priority=prio,
                outcome_ref=f"{p['pgo_label']} ({p['keyword']})",
                gap_evidence=(
                    f"{p['pgo_label']} weighted attainment = {_fmt_pct(p['attainment_pct'])} vs. {p['target_pct']:.1f}% target "
                    f"(gap: {_fmt_gap(p['signed_gap'])}) across {p['assessed_courses_count']}/{p['contributing_courses_count']} assessed course(s). "
                    f"Weakest: {w_desc}; Strongest: {s_desc}."
                ),
                specific_actions=(
                    f"1) Convene faculty teaching {', '.join(p['contributing_courses'][:4])} to standardize assessment rubrics for {p['pgo_label']}. "
                    f"2) Replicate high-performing instructional scaffolds from {s.get('course_code') or 'benchmark section'} into {w.get('course_code') or 'underperforming section'}. "
                    f"3) Strengthen I-E-D progression ({'/'.join(p['ied_levels']) or 'I/E/D'}) across aligned PIs ({', '.join(p['pi_ids'][:5]) or 'N/A'})."
                ),
                target_metric=f"Raise {p['pgo_label']} program attainment from {_fmt_pct(p['attainment_pct'])} to >= {goal_p:.1f}% (target >= {p['target_pct']:.1f}%).",
                responsible_owner=ph_owner,
                timeline=f"Curriculum Review Cycle — {revisit_term}",
                required_resources=f"PGO/PI curriculum matrix, MID-10 CLO reports, and shared rubric bank for {p['pgo_label']}.",
                verification_method=f"Re-evaluate {p['pgo_label']} weighted attainment in the next term's Semestral Program Report (1-Year CQI Revisit).",
            ))
        elif p["status"] == PGO_STATUS_UNMAPPED:
            program_action_items.append(_build_action_item(
                item_id=f"ACT-P-UNMAP-{_compact_slug(p['pgo_id'])}",
                level="program",
                priority=PRIORITY_MODERATE,
                outcome_ref=f"{p['pgo_label']} (Unmapped / No Offered Courses)",
                gap_evidence=(
                    f"{p['pgo_label']} ({p['keyword']}) has 0 contributing offered courses in {term_label} "
                    f"and {len(p['pi_ids'])} associated PI(s) ({', '.join(p['pi_ids'][:4]) or 'none'})."
                ),
                specific_actions=(
                    f"Confirm whether {p['pgo_label']} is intentionally scheduled in a different semester/year level; "
                    f"if not, update syllabus CLO-to-PGO/PI alignment tags across offered {program_code} courses to maintain continuous outcome sampling."
                ),
                target_metric=f"Map >= 1 assessed offering to {p['pgo_label']} within the 2-semester academic year cycle.",
                responsible_owner=f"{program_code} Program Head & College QA Head",
                timeline=f"Pre-Enrollment Audit for Next Semester ({revisit_term})",
                required_resources="CMO curriculum map (PGO-PI-IGA matrix) and active course syllabi.",
                verification_method=f"Verify {p['pgo_label']} moves out of 'Unmapped / No Offered Courses' in the annual PGO assessment cycle.",
            ))
        elif p["status"] == PGO_STATUS_PENDING:
            program_action_items.append(_build_action_item(
                item_id=f"ACT-P-PEND-{_compact_slug(p['pgo_id'])}",
                level="program",
                priority=PRIORITY_HIGH,
                outcome_ref=f"{p['pgo_label']} (Pending Submission)",
                gap_evidence=(
                    f"{p['pgo_label']} ({p['keyword']}) is mapped to {p['contributing_courses_count']} offered course(s) "
                    f"({', '.join(p['contributing_courses'][:4])}) but has 0 assessed scores submitted."
                ),
                specific_actions=(
                    f"Follow up with instructors of {', '.join(p['contributing_courses'][:4])} to finalize Step 4 Class Records "
                    f"and Step 7 MID-10 CLO reports aligned to {p['pgo_label']}."
                ),
                target_metric=f"100% submission of scored CLO data for {p['contributing_courses_count']} course(s) mapped to {p['pgo_label']}.",
                responsible_owner=f"{program_code} Program Head",
                timeline=f"Within 10 Calendar Days / Before {semester} Grade Lock",
                required_resources="Submission tracker and faculty portal access for Step 4 & Step 7 reports.",
                verification_method=f"Confirm {p['pgo_label']} status transitions from 'Pending Submission / Unassessed' to a scored attainment %.",
            ))

    # Cover Not Met / Developing / Unmapped PIs not already fully captured at PGO level
    for pi in pis_eval:
        if pi["status"] == PGO_STATUS_NOT_MET:
            w = pi.get("weakest_contributor") or {}
            program_action_items.append(_build_action_item(
                item_id=f"ACT-P-PI-{_compact_slug(pi['pi_id'])}",
                level="program",
                priority=PRIORITY_HIGH,
                outcome_ref=f"PI {pi['pi_id']} ({pi['pgo_label']})",
                gap_evidence=(
                    f"PI {pi['pi_id']} ({_trunc(pi['description'], 80)}) attained {_fmt_pct(pi['attainment_pct'])} "
                    f"vs. {pi['target_pct']:.1f}% target (gap: {_fmt_gap(pi['signed_gap'])}); weakest: "
                    f"{w.get('course_code', 'N/A')} ({w.get('section', '')}) {w.get('co_id', '')} at {_fmt_pct(w.get('attainment_pct'))}."
                ),
                specific_actions=(
                    f"Conduct cross-course calibration for PI {pi['pi_id']} across {', '.join(pi['contributing_courses'][:4])}; "
                    f"embed targeted formative checkpoints addressing '{_trunc(pi['description'], 70)}'."
                ),
                target_metric=f"Raise PI {pi['pi_id']} attainment to >= {pi['target_pct']:.1f}% next offering.",
                responsible_owner=ph_owner,
                timeline=f"Next Offering ({revisit_term})",
                required_resources=f"Rubric exemplars and assessment items mapped to PI {pi['pi_id']}.",
                verification_method=f"Track PI {pi['pi_id']} attainment % in Semestral Program Report & PGO Assessment Dashboard.",
            ))

    # Prerequisite bottleneck program items
    for bn in bottleneck_findings[:6]:
        program_action_items.append(_build_action_item(
            item_id=f"ACT-P-BN-{_compact_slug(bn['course_code'])}-{_compact_slug(bn['section'])}",
            level="program",
            priority=PRIORITY_CRITICAL,
            course_code=bn["course_code"],
            course_id=bn["course_id"],
            section=bn["section"],
            outcome_ref=f"Prerequisite Bottleneck: {bn['course_code']} -> {', '.join(bn['downstream_d_courses'][:3])}",
            gap_evidence=(
                f"{bn['course_code']} ({bn['section']}, I/E level {'/'.join(bn['ied_levels'])}) has "
                f"weak CLO(s) [{', '.join(bn['weak_clos']) or 'grade risk'}] and pass rate {_fmt_pct(bn['pass_rate_grade'])}; "
                f"downstream cascade threatens {len(bn['downstream_d_courses'])} Demonstrative (D) course(s): "
                f"{', '.join(bn['downstream_d_courses'][:5])} ({bn['all_downstream_count']} total downstream)."
            ),
            specific_actions=(
                f"1) Launch early-semester diagnostic bridge modules for students entering {', '.join(bn['downstream_d_courses'][:3])}. "
                f"2) Coordinate prerequisite-to-postrequisite faculty handoff meeting between {bn['course_code']} ({bn['instructor']}) "
                f"and downstream instructors. 3) Offer remedial clinic/tutoring before major exams."
            ),
            target_metric=f"Raise {bn['course_code']} ({bn['section']}) pass rate & weak CLO attainment to >= 75.0% and reduce downstream failures by >= 15 pp.",
            responsible_owner=f"{program_code} Program Head & {bn['instructor']}",
            timeline=f"Immediate / Pre-Term Bridge ({revisit_term})",
            required_resources="Diagnostic quizzes, curriculum dependency flowchart, tutoring hours, and peer-mentor roster.",
            verification_method="Compare subsequent term entry diagnostic scores and pass rates in downstream D-level courses.",
        ))

    # --- Data Completeness Register Overall ---
    total_offered = len(f_courses)
    dc_overall = {
        "offered_courses": total_offered,
        "syllabi_approved": dc_syllabus_ok,
        "mid02_completed": dc_mid02_ok,
        "mid07_met_80": dc_mid07_ok,
        "class_records_finalized": dc_cr_ok,
        "attendance_recorded": dc_att_ok,
        "clo_reports_ready": dc_clo_ok,
        "fa_sa_evidence_uploaded": dc_ev_ok,
        "cqi_plans_submitted": dc_cqi_ok,
        "ready_courses": dc_ready_cnt,
        "partial_courses": dc_partial_cnt,
        "incomplete_courses": dc_incomplete_cnt,
        "completion_pct": round(
            ((dc_syllabus_ok + dc_mid02_ok + dc_mid07_ok + dc_cr_ok + dc_att_ok + dc_clo_ok + dc_ev_ok + dc_cqi_ok)
             / max(1, total_offered * 8)) * 100.0,
            1,
        ) if total_offered > 0 else 0.0,
        "labels": {
            "syllabi_approved": f"{dc_syllabus_ok} of {total_offered}",
            "mid02_completed": f"{dc_mid02_ok} of {total_offered}",
            "mid07_met_80": f"{dc_mid07_ok} of {total_offered}",
            "class_records_finalized": f"{dc_cr_ok} of {total_offered}",
            "attendance_recorded": f"{dc_att_ok} of {total_offered}",
            "clo_reports_ready": f"{dc_clo_ok} of {total_offered}",
            "fa_sa_evidence_uploaded": f"{dc_ev_ok} of {total_offered}",
            "cqi_plans_submitted": f"{dc_cqi_ok} of {total_offered}",
        },
    }

    # Program-level data transparency action item if compliance gaps exist
    if total_offered > 0 and dc_overall["completion_pct"] < 100.0:
        gaps_list = [
            f"Syllabi Approved {dc_syllabus_ok}/{total_offered}",
            f"MID-02 {dc_mid02_ok}/{total_offered}",
            f"MID-07 >=80% {dc_mid07_ok}/{total_offered}",
            f"Class Records {dc_cr_ok}/{total_offered}",
            f"Attendance {dc_att_ok}/{total_offered}",
            f"CLO Reports {dc_clo_ok}/{total_offered}",
            f"FA/SA Evidence {dc_ev_ok}/{total_offered}",
            f"CQI Plans {dc_cqi_ok}/{total_offered}",
        ]
        program_action_items.append(_build_action_item(
            item_id=f"ACT-P-DATA-COMPLIANCE-{_compact_slug(program_code)}",
            level="program",
            priority=PRIORITY_HIGH if dc_overall["completion_pct"] < 65.0 else PRIORITY_MODERATE,
            outcome_ref="Program Data Completeness & QA Compliance",
            gap_evidence=(
                f"Overall 8-pillar completeness for {program_label} ({term_label}) is {dc_overall['completion_pct']:.1f}% "
                f"({dc_ready_cnt} ready, {dc_partial_cnt} partial, {dc_incomplete_cnt} incomplete): "
                + "; ".join(gaps_list) + "."
            ),
            specific_actions=(
                "Issue targeted compliance reminders to instructors listed in the Data Completeness Register; "
                "prioritize finalized Class Records, MID-10 CLO reports, and Step 5 FA/SA evidence uploads ahead of Dean sign-off."
            ),
            target_metric=f"Raise overall 8-pillar completeness from {dc_overall['completion_pct']:.1f}% to >= 95.0% before archive lock.",
            responsible_owner=f"{program_code} Program Head & College QA Head",
            timeline=f"Within 14 Calendar Days ({term_label} Close-Out)",
            required_resources="Data Completeness Register, portal notification dispatch, and department QA review slot.",
            verification_method="Confirm all 8 pillar ratios in the Data Completeness Register reach >= 95% compliance.",
        ))

    data_completeness_register = {
        "rows": completeness_rows,
        "overall": dc_overall,
    }

    # --- Per-Program 6 Narrative Sections ---
    s1 = report.get("curriculum_syllabus_compliance") or {}
    s2 = report.get("student_acknowledgment") or {}
    s3 = report.get("class_record_outcomes") or {}
    s4 = report.get("attendance_summary") or {}
    s5 = report.get("clo_assessment_rollups") or {}
    s8 = report.get("student_standing_rollup") or {}

    avg_afg_exec = f"{float(s3['avg_afg_rounded']):.2f}" if s3.get("avg_afg_rounded") is not None else "Pending"
    exec_txt = (
        f"This Semestral Program Report consolidates {total_offered} offered course section(s) for "
        f"{program_label} during {term_label}. Syllabus approval stands at {dc_syllabus_ok} of {total_offered} "
        f"({s1.get('approved_pct', 0.0):.1f}%), with {dc_mid07_ok} of {total_offered} section(s) meeting the "
        f">=80% FM-USeP-MID-07 Student Acknowledgment threshold (avg {s2.get('avg_pct', 0.0):.1f}%). "
        f"Across {s3.get('total_enrolled', 0)} enrolled student seat(s) with {dc_cr_ok} of {total_offered} scored Class Record(s): "
        f"Passed={s3.get('passed', 0)}, Failed={s3.get('failed', 0)}, INC={s3.get('inc', 0)}, DRP={s3.get('drp', 0)} "
        f"(avg AFG rounded: {avg_afg_exec}). "
        f"Live student standing covers {s8.get('total_students', 0)} student(s) (Good Standing={s8.get('good_standing', 0)}, "
        f"Warning={s8.get('warning', 0)}, Probation={s8.get('probation', 0)}, Dismissal={s8.get('dismissal', 0)}, "
        f"Residency Alerts={s8.get('residency_alert', 0)}). "
        f"Overall 8-pillar data completeness is {dc_overall['completion_pct']:.1f}% ({dc_ready_cnt} ready, "
        f"{dc_partial_cnt} partial/provisional, {dc_incomplete_cnt} incomplete)."
    )

    if all_clo_pass_vals:
        clo_mean = statistics.mean(all_clo_pass_vals)
        clo_med = statistics.median(all_clo_pass_vals)
        clo_min = min(all_clo_pass_vals)
        clo_max = max(all_clo_pass_vals)
        clo_sd = statistics.stdev(all_clo_pass_vals) if len(all_clo_pass_vals) >= 2 else 0.0
        scored_courses = [
            (c["course_code"], c["section"], sum(x["actual_pct"] for x in c["clo_items"] if x["actual_pct"] is not None) / max(1, sum(1 for x in c["clo_items"] if x["actual_pct"] is not None)))
            for c in per_course_reports
            if any(x["actual_pct"] is not None for x in c["clo_items"])
        ]
        scored_courses.sort(key=lambda t: t[2], reverse=True)
        bench_top = ", ".join(f"{c} ({s}) {v:.1f}%" for c, s, v in scored_courses[:2]) or "N/A"
        bench_low = ", ".join(f"{c} ({s}) {v:.1f}%" for c, s, v in scored_courses[-2:]) if len(scored_courses) > 2 else (f"{scored_courses[-1][0]} ({scored_courses[-1][1]}) {scored_courses[-1][2]:.1f}%" if scored_courses else "N/A")
        themes_str = ", ".join(f"{k} ({v})" for k, v in low_theme_counter.most_common(5)) or "None flagged"
        fa_avg_p = round(sum(all_fa_rates) / len(all_fa_rates), 1) if all_fa_rates else None
        sa_avg_p = round(sum(all_sa_rates) / len(all_sa_rates), 1) if all_sa_rates else None
        clo_perf_txt = (
            f"Across {len(all_clo_pass_vals)} scored CLO(s) ({s5.get('met_clos', 0)} met, {s5.get('missed_clos', 0)} missed, "
            f"{s5.get('unscored_clos', 0)} unscored): Mean={clo_mean:.1f}%, Median={clo_med:.1f}%, "
            f"Min={clo_min:.1f}%, Max={clo_max:.1f}%, Std Dev={clo_sd:.1f} pp. "
            f"Benchmark top section(s): {bench_top}. Lowest section(s): {bench_low}. "
            f"Recurring low-attaining outcome themes: {themes_str}. "
            f"FA vs. SA Alignment (average item pass rate): FA={_fmt_pct(fa_avg_p)} vs. SA={_fmt_pct(sa_avg_p)}."
        )
    else:
        clo_perf_txt = (
            f"No scored CLO reports are submitted yet for {program_label} ({term_label}); "
            f"{s5.get('total_clos', 0)} configured CLO(s) remain Pending Submission. "
            f"Spread metrics (mean/median/min/max/stdev) will populate once Step 4 Class Records are scored."
        )

    pgo_txt = (
        f"Evaluated {coverage_summary['total_pgos']} authoritative PGO(s) and {coverage_summary['total_pis']} PI(s): "
        f"{coverage_summary['mapped_pgos']} PGO(s) mapped to offered courses, {coverage_summary['assessed_pgos']} assessed "
        f"(avg weighted attainment: {_fmt_pct(coverage_summary['avg_pgo_attainment_pct'])} vs. {DEFAULT_PGO_TARGET_PCT:.1f}% target). "
        f"Status breakdown — Met: {len(met_pgos)}, Near Target / Developing: {len(dev_pgos)}, Not Met: {len(not_met_pgos)}, "
        f"Pending Submission / Unassessed: {len(pending_pgos)}, Unmapped / No Offered Courses: {len(unmapped_pgos)}. "
        + (f"Unmapped PGO(s): {', '.join(unmapped_pgos)}. " if unmapped_pgos else "")
        + (f"Pending PGO(s): {', '.join(pending_pgos)}. " if pending_pgos else "")
        + "Missing or unmapped outcomes are reported explicitly and are never coerced to 0%."
    )

    if bottleneck_findings:
        bn_lines = [
            f"Curriculum dependency tracing identified {len(bottleneck_findings)} prerequisite bottleneck risk(s) where weak I/E performance cascades into Demonstrative (D) / senior courses:"
        ]
        for bn in bottleneck_findings[:6]:
            bn_lines.append(
                f"- {bn['course_code']} ({bn['section']}, I/E: {'/'.join(bn['ied_levels'])}) — "
                f"pass rate {_fmt_pct(bn['pass_rate_grade'])}, weak CLO(s): {', '.join(bn['weak_clos']) or 'none flagged'} "
                f"-> threatens {len(bn['downstream_d_courses'])} D-level course(s): {', '.join(bn['downstream_d_courses'][:5])} "
                f"({bn['all_downstream_count']} total downstream)."
            )
        risk_txt = "\n".join(bn_lines)
    else:
        risk_txt = (
            f"No active prerequisite bottleneck cascades detected among scored I/E courses in {term_label}. "
            f"Continue monitoring foundational math/engineering prerequisites as remaining Class Records finalize."
        )

    revisit_parts = ", ".join(f"{k}: {v}" for k, v in sorted(cqi_revisit_summary.items())) or "No records"
    if prior_term_deltas:
        avg_delta = round(sum(d["delta_pp"] for d in prior_term_deltas) / len(prior_term_deltas), 1)
        improved = sum(1 for d in prior_term_deltas if d["delta_pp"] > 0.05)
        declined = sum(1 for d in prior_term_deltas if d["delta_pp"] < -0.05)
        long_txt = (
            f"Matched {len(prior_term_deltas)} course section(s) against prior-term offerings: "
            f"average CLO attainment delta = {avg_delta:+.1f} pp ({improved} improved, {declined} declined). "
            f"1-Year CQI Revisit distribution: {revisit_parts}. Next mandatory revisit cycle: {revisit_term}."
        )
    else:
        long_txt = (
            f"No prior-term scored offerings matched for automated delta comparison in {term_label}; "
            f"current term serves as longitudinal baseline for {revisit_term}. "
            f"1-Year CQI Revisit distribution: {revisit_parts}."
        )

    data_trans_txt = (
        f"Data Completeness across {total_offered} offered course(s) (8 institutional pillars, overall {dc_overall['completion_pct']:.1f}%): "
        f"Syllabi Approved {dc_overall['labels']['syllabi_approved']}, MID-02 Checklist {dc_overall['labels']['mid02_completed']}, "
        f"MID-07 >=80% {dc_overall['labels']['mid07_met_80']}, Finalized Class Records {dc_overall['labels']['class_records_finalized']}, "
        f"Attendance {dc_overall['labels']['attendance_recorded']}, CLO Reports {dc_overall['labels']['clo_reports_ready']}, "
        f"FA/SA Evidence {dc_overall['labels']['fa_sa_evidence_uploaded']}, CQI Plans {dc_overall['labels']['cqi_plans_submitted']}. "
        f"Readiness tally: {dc_ready_cnt} Complete / Ready, {dc_partial_cnt} Partial / Provisional, {dc_incomplete_cnt} Incomplete / Pending. "
        f"Attendance avg (where recorded): {_fmt_pct(_safe_float(s4.get('avg_attendance_pct')), 'Not Yet Recorded')}."
    )

    per_program_sections = [
        {"id": "executive_overview", "title": PROGRAM_SECTION_DEFS[0][1], "content": exec_txt, "is_edited": False},
        {"id": "clo_performance", "title": PROGRAM_SECTION_DEFS[1][1], "content": clo_perf_txt, "is_edited": False},
        {"id": "pgo_pi_evaluation", "title": PROGRAM_SECTION_DEFS[2][1], "content": pgo_txt, "is_edited": False},
        {"id": "systemic_risks", "title": PROGRAM_SECTION_DEFS[3][1], "content": risk_txt, "is_edited": False},
        {"id": "longitudinal_cqi", "title": PROGRAM_SECTION_DEFS[4][1], "content": long_txt, "is_edited": False},
        {"id": "data_transparency", "title": PROGRAM_SECTION_DEFS[5][1], "content": data_trans_txt, "is_edited": False},
    ]

    deterministic_report = {
        "per_program": per_program_sections,
        "per_course": per_course_reports,
    }

    # Combine & count Action Plan
    all_action_items = list(program_action_items) + list(course_action_items)
    prio_counts, status_counts = _recompute_action_counts(all_action_items)
    action_plan = {
        "program_items": program_action_items,
        "course_items": course_action_items,
        "all_items": all_action_items,
        "counts_by_priority": prio_counts,
        "counts_by_status": status_counts,
    }

    # Compact grounded Fact Sheet for Gemini synthesis
    fact_sheet = {
        "program_code": program_code,
        "program_label": program_label,
        "academic_year": academic_year,
        "semester": semester,
        "offered_courses": total_offered,
        "data_completeness_overall": dc_overall["labels"],
        "completion_pct": dc_overall["completion_pct"],
        "pgo_coverage_summary": coverage_summary,
        "pgo_highlights": [
            {
                "pgo_label": p["pgo_label"],
                "keyword": p["keyword"],
                "status": p["status"],
                "attainment_pct": p["attainment_pct"],
                "signed_gap": p["signed_gap"],
                "contributing_courses_count": p["contributing_courses_count"],
            }
            for p in pgos_eval
        ],
        "grade_outcomes": {
            "enrolled": s3.get("total_enrolled", 0),
            "passed": s3.get("passed", 0),
            "failed": s3.get("failed", 0),
            "inc": s3.get("inc", 0),
            "drp": s3.get("drp", 0),
            "avg_afg_rounded": s3.get("avg_afg_rounded"),
        },
        "clo_summary": {
            "total_clos": s5.get("total_clos", 0),
            "met_clos": s5.get("met_clos", 0),
            "missed_clos": s5.get("missed_clos", 0),
            "unscored_clos": s5.get("unscored_clos", 0),
            "avg_attainment_pct": s5.get("avg_attainment_pct"),
            "scored_clo_count": len(all_clo_pass_vals),
            "recurring_themes": dict(low_theme_counter.most_common(5)),
        },
        "bottleneck_count": len(bottleneck_findings),
        "bottlenecks": [
            {
                "course_code": b["course_code"],
                "section": b["section"],
                "downstream_d_courses": b["downstream_d_courses"][:5],
                "weak_clos": b["weak_clos"],
            }
            for b in bottleneck_findings[:5]
        ],
        "student_standing": {
            "total_students": s8.get("total_students", 0),
            "warning": s8.get("warning", 0),
            "probation": s8.get("probation", 0),
            "dismissal": s8.get("dismissal", 0),
        },
    }

    synthesis_mode = SYNTHESIS_MODE_DETERMINISTIC
    synthesis_note = "Generated directly from verified institutional metrics (deterministic rule-based synthesis)."
    descriptive_report = deterministic_report

    if include_ai:
        descriptive_report, synthesis_mode, synthesis_note = enhance_narrative_with_gemini(
            fact_sheet=fact_sheet,
            deterministic_report=deterministic_report,
            timeout=18.0,
        )

    return {
        "descriptive_report": descriptive_report,
        "action_plan": action_plan,
        "pgo_pi_evaluation": pgo_pi_evaluation,
        "data_completeness_register": data_completeness_register,
        "fact_sheet": fact_sheet,
        "synthesis_mode": synthesis_mode,
        "synthesis_note": synthesis_note,
    }


# ---------------------------------------------------------------------------
# Public API 2: Optional Grounded Gemini Narrative Enhancement
# ---------------------------------------------------------------------------

def enhance_narrative_with_gemini(
    fact_sheet: Dict[str, Any],
    deterministic_report: Dict[str, Any],
    timeout: float = 18.0,
) -> Tuple[Dict[str, Any], str, str]:
    """
    Enhances prose polish of `per_program` 6-section narrative using Gemini.
    Matches exact env var pattern: `GEMINI_API_KEY`, `GEMINI_MODEL` (default `gemini-2.5-flash`).
    NEVER fabricates numbers; validates JSON strictly; falls back cleanly on any failure.
    """
    base_copy = copy.deepcopy(deterministic_report) if isinstance(deterministic_report, dict) else {"per_program": [], "per_course": []}
    api_key = str(os.environ.get("GEMINI_API_KEY") or "").strip()
    if not api_key:
        return (
            base_copy,
            SYNTHESIS_MODE_DETERMINISTIC,
            "Deterministic Analytical Summary active (Gemini API key not configured).",
        )

    model = str(os.environ.get("GEMINI_MODEL") or GEMINI_DEFAULT_MODEL).strip() or GEMINI_DEFAULT_MODEL
    draft_program_map = {
        str(sec.get("id") or ""): str(sec.get("content") or "")
        for sec in (base_copy.get("per_program") or [])
        if isinstance(sec, dict) and sec.get("id")
    }

    prompt = (
        "You are an engineering OBE Quality Assurance specialist refining a USeP Semestral Program Report.\n"
        "Rewrite the prose of the 6 `per_program` sections to be crisp, cohesive, executive-ready, and grounded.\n"
        "STRICT RULES:\n"
        "1. Do NOT invent, alter, round differently, or hallucinate ANY number, percentage, count, course code, or PGO status.\n"
        "2. Never replace missing/unmapped/pending data with 0%.\n"
        "3. Return ONLY valid JSON with a single top-level key `per_program` mapping each exact section id "
        f"({', '.join(draft_program_map.keys())}) to its polished string narrative.\n\n"
        f"Fact Sheet JSON:\n{json.dumps(fact_sheet, ensure_ascii=True)}\n\n"
        f"Deterministic Draft JSON:\n{json.dumps({'per_program': draft_program_map}, ensure_ascii=True)}"
    )

    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        resp = requests.post(
            url,
            json={
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.15,
                    "maxOutputTokens": 2048,
                    "responseMimeType": "application/json",
                },
            },
            headers={"Content-Type": "application/json"},
            timeout=float(timeout or 18.0),
        )
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}")

        body = resp.json()
        raw_text = (
            body.get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [{}])[0]
            .get("text", "")
            .strip()
        )
        if not raw_text:
            raise ValueError("Empty Gemini response text")
        raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.IGNORECASE | re.DOTALL).strip()
        parsed = json.loads(raw_text)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("per_program"), dict):
            raise ValueError("Malformed Gemini JSON schema (expected object with per_program dict)")

        ai_map = parsed["per_program"]
        # Validate every supplied percentage exists in either fact_sheet or draft text (anti-fabrication guard)
        source_nums = set(re.findall(r"\b\d+(?:\.\d+)?%?", json.dumps(fact_sheet) + " " + json.dumps(draft_program_map)))
        updated_count = 0
        for sec in (base_copy.get("per_program") or []):
            sid = str(sec.get("id") or "")
            new_txt = ai_map.get(sid)
            if isinstance(new_txt, str) and len(new_txt.strip()) >= 40:
                candidate = new_txt.strip()
                cand_pcts = re.findall(r"\b\d+(?:\.\d+)?%", candidate)
                if any(p not in source_nums and p.rstrip("%") not in source_nums for p in cand_pcts):
                    logger.debug("Rejected Gemini rewrite for section '%s' due to ungrounded percentage token.", sid)
                    continue
                sec["content"] = candidate
                updated_count += 1

        if updated_count == 0:
            raise ValueError("No Gemini sections passed grounded validation")

        return (
            base_copy,
            SYNTHESIS_MODE_AI,
            f"Polished with {model} ({updated_count} program narrative section(s) validated against grounded fact sheet).",
        )
    except requests.exceptions.Timeout:
        return (
            base_copy,
            SYNTHESIS_MODE_DETERMINISTIC,
            "Deterministic Analytical Summary active (AI synthesis timed out; metrics remain complete).",
        )
    except Exception as exc:
        logger.debug("Gemini enhancement fallback (%s); using deterministic report.", exc)
        return (
            base_copy,
            SYNTHESIS_MODE_DETERMINISTIC,
            "Deterministic Analytical Summary active (AI enhancement unavailable; all verified metrics retained).",
        )


# ---------------------------------------------------------------------------
# Public API 3: Overlay Merge (Manual Edits + Custom Items + Tombstones)
# ---------------------------------------------------------------------------

def apply_narrative_overlay(
    generated_bundle: Dict[str, Any],
    saved_overlay: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Merges saved manual narrative edits, custom Action Plan additions, and `deleted: True`
    tombstones onto a freshly generated bundle without mutating the input bundle.
    """
    bundle = copy.deepcopy(generated_bundle) if isinstance(generated_bundle, dict) else {}
    overlay = saved_overlay if isinstance(saved_overlay, dict) else {}

    prog_ov = overlay.get("per_program_overrides") if isinstance(overlay.get("per_program_overrides"), dict) else {}
    course_ov = overlay.get("per_course_overrides") if isinstance(overlay.get("per_course_overrides"), dict) else {}
    act_ov = overlay.get("action_plan_overrides") if isinstance(overlay.get("action_plan_overrides"), dict) else {}

    manual_sections: List[str] = []
    manual_action_ids: List[str] = []

    desc_rep = bundle.get("descriptive_report") if isinstance(bundle.get("descriptive_report"), dict) else {"per_program": [], "per_course": []}

    # 1. Per-Program section overrides
    for sec in (desc_rep.get("per_program") or []):
        if not isinstance(sec, dict):
            continue
        sid = str(sec.get("id") or "")
        if sid and sid in prog_ov and prog_ov[sid] is not None:
            sec["content"] = str(prog_ov[sid])
            sec["is_edited"] = True
            token = f"program:{sid}"
            if token not in manual_sections:
                manual_sections.append(token)
        else:
            sec.setdefault("is_edited", False)

    # 2. Per-Course subsection overrides
    for crep in (desc_rep.get("per_course") or []):
        if not isinstance(crep, dict):
            continue
        cid = str(crep.get("course_id") or "")
        c_sub_ov = course_ov.get(cid) if isinstance(course_ov.get(cid), dict) else {}
        if not c_sub_ov:
            continue
        for sub in (crep.get("subsections") or []):
            if not isinstance(sub, dict):
                continue
            sub_id = str(sub.get("id") or "")
            if sub_id and sub_id in c_sub_ov and c_sub_ov[sub_id] is not None:
                sub["content"] = str(c_sub_ov[sub_id])
                sub["is_edited"] = True
                token = f"course:{cid}:{sub_id}"
                if token not in manual_sections:
                    manual_sections.append(token)
            else:
                sub.setdefault("is_edited", False)

    # 3. Action Plan overrides (edits, custom additions, deleted tombstones)
    ap = bundle.get("action_plan") if isinstance(bundle.get("action_plan"), dict) else {}
    auto_items = list(ap.get("all_items") or (list(ap.get("program_items") or []) + list(ap.get("course_items") or [])))
    seen_ids: Set[str] = set()
    merged_items: List[Dict[str, Any]] = []

    for base_it in auto_items:
        if not isinstance(base_it, dict):
            continue
        iid = str(base_it.get("item_id") or "").strip()
        if not iid:
            continue
        seen_ids.add(iid)
        ov_it = act_ov.get(iid)
        if isinstance(ov_it, dict):
            if ov_it.get("deleted") is True:
                if iid not in manual_action_ids:
                    manual_action_ids.append(iid)
                continue
            merged_one = dict(base_it)
            for k in ACTION_ITEM_REQUIRED_KEYS:
                if k in ov_it and ov_it[k] is not None:
                    merged_one[k] = ov_it[k]
            merged_one["item_id"] = iid
            merged_one["is_edited"] = True
            merged_one["is_custom"] = bool(ov_it.get("is_custom", base_it.get("is_custom", False)))
            merged_items.append(merged_one)
            if iid not in manual_action_ids:
                manual_action_ids.append(iid)
        else:
            item_copy = dict(base_it)
            item_copy.setdefault("is_edited", False)
            item_copy.setdefault("is_custom", False)
            merged_items.append(item_copy)

    # Add custom items that aren't in auto_items (and aren't tombstoned)
    for iid, ov_it in act_ov.items():
        if not isinstance(ov_it, dict):
            continue
        if iid in seen_ids:
            continue
        if ov_it.get("deleted") is True:
            if iid not in manual_action_ids:
                manual_action_ids.append(iid)
            continue
        if ov_it.get("is_custom") or ov_it.get("outcome_ref") or ov_it.get("specific_actions"):
            custom_item = _build_action_item(
                item_id=str(ov_it.get("item_id") or iid),
                level=str(ov_it.get("level") or "program"),
                priority=str(ov_it.get("priority") or PRIORITY_MODERATE),
                status=str(ov_it.get("status") or STATUS_PLANNED),
                course_code=str(ov_it.get("course_code") or ""),
                course_id=str(ov_it.get("course_id") or ""),
                section=str(ov_it.get("section") or ""),
                outcome_ref=str(ov_it.get("outcome_ref") or ""),
                gap_evidence=str(ov_it.get("gap_evidence") or ""),
                specific_actions=str(ov_it.get("specific_actions") or ""),
                target_metric=str(ov_it.get("target_metric") or ""),
                responsible_owner=str(ov_it.get("responsible_owner") or ""),
                timeline=str(ov_it.get("timeline") or ""),
                required_resources=str(ov_it.get("required_resources") or ""),
                verification_method=str(ov_it.get("verification_method") or ""),
                is_edited=True,
                is_custom=True,
                edited_by=str(ov_it.get("edited_by") or overlay.get("edited_by_name") or ""),
                updated_at_pst=str(ov_it.get("updated_at_pst") or overlay.get("updated_at_pst") or ""),
            )
            merged_items.append(custom_item)
            if custom_item["item_id"] not in manual_action_ids:
                manual_action_ids.append(custom_item["item_id"])

    program_items = [it for it in merged_items if it.get("level") == "program"]
    course_items = [it for it in merged_items if it.get("level") != "program"]
    prio_counts, status_counts = _recompute_action_counts(merged_items)

    bundle["descriptive_report"] = desc_rep
    bundle["action_plan"] = {
        "program_items": program_items,
        "course_items": course_items,
        "all_items": merged_items,
        "counts_by_priority": prio_counts,
        "counts_by_status": status_counts,
    }

    # Include any stored manual lists not already reflected (for accurate audit metadata)
    for tok in (overlay.get("manual_edited_sections") or []):
        if isinstance(tok, str) and tok and tok not in manual_sections:
            manual_sections.append(tok)
    for aid in (overlay.get("manual_edited_action_ids") or []):
        if isinstance(aid, str) and aid and aid not in manual_action_ids:
            manual_action_ids.append(aid)

    has_manual_edits = bool(prog_ov or any(bool(v) for v in course_ov.values() if isinstance(v, dict)) or act_ov)
    bundle["overlay_meta"] = {
        "has_manual_edits": has_manual_edits,
        "manual_edited_sections": manual_sections,
        "manual_edited_action_ids": manual_action_ids,
        "revision_status": str(overlay.get("revision_status") or "draft").strip().lower() or "draft",
        "edited_by_name": str(overlay.get("edited_by_name") or ""),
        "edited_by_role": str(overlay.get("edited_by_role") or ""),
        "updated_at_pst": str(overlay.get("updated_at_pst") or ""),
        "finalized_at_pst": str(overlay.get("finalized_at_pst") or ""),
    }
    return bundle


# ---------------------------------------------------------------------------
# Public API 4: Regeneration Merge (`preserve_edits` vs. `replace_all`)
# ---------------------------------------------------------------------------

def merge_regenerated_narrative(
    fresh_bundle: Dict[str, Any],
    existing_overlay: Optional[Dict[str, Any]],
    mode: str = "preserve_edits",
) -> Dict[str, Any]:
    """
    Merges a freshly regenerated bundle with an existing saved overlay.
      - mode == "preserve_edits": keeps every manually edited section and every
        edited/custom/deleted action item from `existing_overlay`, refreshing all
        unedited sections & auto action items from `fresh_bundle`.
      - mode == "replace_all": clears all overrides & manual_edited lists,
        resets revision_status to "draft", and returns fresh bundle.
    """
    norm_mode = "replace_all" if str(mode or "").strip().lower() == "replace_all" else "preserve_edits"
    fresh = copy.deepcopy(fresh_bundle) if isinstance(fresh_bundle, dict) else {}
    existing = copy.deepcopy(existing_overlay) if isinstance(existing_overlay, dict) else {}
    now_pst = time_utils.format_pst(time_utils.now_manila())

    if norm_mode == "replace_all":
        cleared_overlay = {
            "narrative_key": str(existing.get("narrative_key") or ""),
            "program_code": str(existing.get("program_code") or ""),
            "academic_year": str(existing.get("academic_year") or ""),
            "semester": str(existing.get("semester") or ""),
            "revision_status": "draft",
            "synthesis_mode": str(fresh.get("synthesis_mode") or SYNTHESIS_MODE_DETERMINISTIC),
            "per_program_overrides": {},
            "per_course_overrides": {},
            "action_plan_overrides": {},
            "manual_edited_sections": [],
            "manual_edited_action_ids": [],
            "edited_by_username": "",
            "edited_by_name": "",
            "edited_by_role": "",
            "updated_at_pst": now_pst,
            "finalized_at_pst": "",
            "finalized_by": "",
        }
        merged_bundle = apply_narrative_overlay(fresh, cleared_overlay)
        return {
            **merged_bundle,
            "bundle": merged_bundle,
            "overlay": cleared_overlay,
            "mode": "replace_all",
            "preserved_sections_count": 0,
            "preserved_actions_count": 0,
        }

    # preserve_edits
    prog_ov = existing.get("per_program_overrides") if isinstance(existing.get("per_program_overrides"), dict) else {}
    course_ov = existing.get("per_course_overrides") if isinstance(existing.get("per_course_overrides"), dict) else {}
    act_ov = existing.get("action_plan_overrides") if isinstance(existing.get("action_plan_overrides"), dict) else {}

    preserved_overlay = {
        "narrative_key": str(existing.get("narrative_key") or ""),
        "program_code": str(existing.get("program_code") or ""),
        "academic_year": str(existing.get("academic_year") or ""),
        "semester": str(existing.get("semester") or ""),
        "revision_status": str(existing.get("revision_status") or "draft").strip().lower() or "draft",
        "synthesis_mode": str(fresh.get("synthesis_mode") or SYNTHESIS_MODE_DETERMINISTIC),
        "per_program_overrides": copy.deepcopy(prog_ov),
        "per_course_overrides": {k: copy.deepcopy(v) for k, v in course_ov.items() if isinstance(v, dict) and v},
        "action_plan_overrides": copy.deepcopy(act_ov),
        "manual_edited_sections": list(existing.get("manual_edited_sections") or []),
        "manual_edited_action_ids": list(existing.get("manual_edited_action_ids") or []),
        "edited_by_username": str(existing.get("edited_by_username") or ""),
        "edited_by_name": str(existing.get("edited_by_name") or ""),
        "edited_by_role": str(existing.get("edited_by_role") or ""),
        "updated_at_pst": str(existing.get("updated_at_pst") or now_pst),
        "finalized_at_pst": str(existing.get("finalized_at_pst") or ""),
        "finalized_by": str(existing.get("finalized_by") or ""),
    }
    merged_bundle = apply_narrative_overlay(fresh, preserved_overlay)
    ometa = merged_bundle.get("overlay_meta") or {}
    preserved_overlay["manual_edited_sections"] = list(ometa.get("manual_edited_sections") or [])
    preserved_overlay["manual_edited_action_ids"] = list(ometa.get("manual_edited_action_ids") or [])

    return {
        **merged_bundle,
        "bundle": merged_bundle,
        "overlay": preserved_overlay,
        "mode": "preserve_edits",
        "preserved_sections_count": len(preserved_overlay["manual_edited_sections"]),
        "preserved_actions_count": len(preserved_overlay["manual_edited_action_ids"]),
    }


# ---------------------------------------------------------------------------
# Public API 5: High-DPI Light-Palette PNG Charts (Pillow)
# ---------------------------------------------------------------------------

def _load_pil_font(size: int, bold: bool = False):
    from PIL import ImageFont

    candidates = (
        ["arialbd.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "segoeuib.ttf"]
        if bold
        else ["arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf", "segoeui.ttf"]
    )
    for name in candidates:
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size)
    except Exception:
        return ImageFont.load_default()


def _draw_dashed_line(draw: Any, p1: Tuple[int, int], p2: Tuple[int, int], fill: Tuple[int, int, int], width: int = 2, dash: int = 10, gap: int = 6) -> None:
    x1, y1 = p1
    x2, y2 = p2
    dx = x2 - x1
    dy = y2 - y1
    dist = math.hypot(dx, dy)
    if dist <= 0:
        return
    ux = dx / dist
    uy = dy / dist
    pos = 0.0
    while pos < dist:
        end = min(pos + dash, dist)
        sx, sy = int(x1 + ux * pos), int(y1 + uy * pos)
        ex, ey = int(x1 + ux * end), int(y1 + uy * end)
        draw.line([(sx, sy), (ex, ey)], fill=fill, width=width)
        pos += dash + gap


def _render_pgo_attainment_png(report: Dict[str, Any]) -> bytes:
    from PIL import Image, ImageDraw

    w, h = 1280, 560
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    f_title = _load_pil_font(24, bold=True)
    f_sub = _load_pil_font(14, bold=False)
    f_lbl = _load_pil_font(14, bold=True)
    f_sm = _load_pil_font(12, bold=False)

    pgo_eval = report.get("pgo_pi_evaluation") if isinstance(report.get("pgo_pi_evaluation"), dict) else {}
    pgos = list(pgo_eval.get("pgos") or [])
    cov = pgo_eval.get("coverage_summary") or {}
    target_pct = _safe_float(cov.get("target_pct"), DEFAULT_PGO_TARGET_PCT) or DEFAULT_PGO_TARGET_PCT

    draw.text((34, 20), "PGO Attainment (%) vs. Institutional Target", fill=(15, 23, 42), font=f_title)
    draw.text((34, 52), f"{report.get('program_label') or report.get('program_code') or 'Program'} | {report.get('semester', '')} A.Y. {report.get('academic_year', '')}", fill=(71, 85, 105), font=f_sub)

    # Legend
    lx = w - 585
    legend_items = [
        ("Met", (16, 148, 104)),
        ("Near Target", (217, 119, 6)),
        ("Not Met", (220, 38, 38)),
        ("Unmapped / Pending", (148, 163, 184)),
    ]
    for ltxt, lcol in legend_items:
        draw.rounded_rectangle([lx, 28, lx + 16, 44], radius=3, fill=lcol)
        draw.text((lx + 22, 27), ltxt, fill=(51, 65, 85), font=f_sm)
        lx += 112 if "Unmapped" not in ltxt else 160

    left, right, top, bottom = 78, w - 42, 92, h - 98
    cw = right - left
    ch = bottom - top

    # Horizontal gridlines 0..100
    for pct in (0, 25, 50, 75, 100):
        gy = bottom - int((pct / 100.0) * ch)
        draw.line([(left, gy), (right, gy)], fill=(226, 232, 240), width=1)
        draw.text((28, gy - 8), f"{pct}%", fill=(100, 116, 139), font=f_sm)

    # Target dashed line
    ty = bottom - int((max(0.0, min(100.0, target_pct)) / 100.0) * ch)
    _draw_dashed_line(draw, (left, ty), (right, ty), fill=(30, 58, 138), width=3, dash=12, gap=7)
    draw.text((right - 122, max(top + 2, ty - 20)), f"Target {target_pct:.0f}%", fill=(30, 58, 138), font=f_lbl)

    draw.line([(left, bottom), (right, bottom)], fill=(100, 116, 139), width=2)

    if not pgos:
        draw.text((left + cw // 2 - 140, top + ch // 2 - 12), "No PGO definitions available for selected scope.", fill=(100, 116, 139), font=f_lbl)
    else:
        n = len(pgos)
        slot_w = cw / max(1, n)
        bar_w = max(18, min(64, int(slot_w * 0.62)))
        for idx, p in enumerate(pgos):
            cx = left + int((idx + 0.5) * slot_w)
            x0 = cx - bar_w // 2
            x1 = cx + bar_w // 2
            short_lbl = str(p.get("pgo_label") or f"PGO {p.get('pgo_id', idx+1)}").replace("PGO ", "PGO ")
            draw.text((cx - min(24, len(short_lbl) * 4), bottom + 10), _trunc(short_lbl, 8), fill=(15, 23, 42), font=f_lbl)
            st = str(p.get("status") or "")
            att = _safe_float(p.get("attainment_pct"))

            if att is None or st in (PGO_STATUS_UNMAPPED, PGO_STATUS_PENDING):
                # Explicit hollow gray marker near bottom axis — NEVER fake 0% solid bar
                my0 = bottom - 34
                my1 = bottom - 6
                draw.rounded_rectangle([x0, my0, x1, my1], radius=4, fill=(241, 245, 249), outline=(148, 163, 184), width=2)
                tag = "Unmap" if st == PGO_STATUS_UNMAPPED else "Pend"
                draw.text((cx - 18, my0 - 18), tag, fill=(100, 116, 139), font=f_sm)
                draw.text((cx - 8, my0 + 6), "—", fill=(100, 116, 139), font=f_lbl)
            else:
                clamped = max(0.0, min(100.0, att))
                by = bottom - int((clamped / 100.0) * ch)
                col = (16, 148, 104) if st == PGO_STATUS_MET else ((217, 119, 6) if st == PGO_STATUS_DEVELOPING else (220, 38, 38))
                draw.rounded_rectangle([x0, by, x1, bottom], radius=4, fill=col)
                val_txt = f"{clamped:.1f}%"
                draw.text((cx - 18, max(top - 4, by - 19)), val_txt, fill=(15, 23, 42), font=f_sm)

    draw.text((left, h - 32), "Note: Unmapped (0 offered courses) and Pending (0 assessed scores) PGOs display explicit gray markers — never coerced to 0%.", fill=(100, 116, 139), font=f_sm)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _render_course_clo_stacked_png(report: Dict[str, Any]) -> bytes:
    from PIL import Image, ImageDraw

    desc_rep = report.get("descriptive_report") if isinstance(report.get("descriptive_report"), dict) else {}
    courses = list(desc_rep.get("per_course") or [])
    shown = courses[:14]

    w = 1280
    h = max(520, min(920, 165 + max(1, len(shown)) * 38))
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    f_title = _load_pil_font(24, bold=True)
    f_sub = _load_pil_font(14, bold=False)
    f_lbl = _load_pil_font(13, bold=True)
    f_sm = _load_pil_font(12, bold=False)

    draw.text((34, 20), "Per-Course CLO Attainment Breakdown (Met / Near / Not Met / Pending)", fill=(15, 23, 42), font=f_title)
    draw.text((34, 52), f"{len(courses)} offered course section(s)" + (f" (showing first {len(shown)})" if len(courses) > len(shown) else ""), fill=(71, 85, 105), font=f_sub)

    # Legend
    lx = w - 490
    for ltxt, lcol in [
        ("Met", (16, 148, 104)),
        ("Near Target", (217, 119, 6)),
        ("Not Met", (220, 38, 38)),
        ("Pending", (148, 163, 184)),
    ]:
        draw.rounded_rectangle([lx, 28, lx + 16, 44], radius=3, fill=lcol)
        draw.text((lx + 22, 27), ltxt, fill=(51, 65, 85), font=f_sm)
        lx += 116

    left, right, top, bottom = 230, w - 135, 92, h - 54
    cw = right - left

    for pct in (0, 25, 50, 75, 100):
        gx = left + int((pct / 100.0) * cw)
        draw.line([(gx, top), (gx, bottom)], fill=(226, 232, 240), width=1)
        draw.text((gx - 12, bottom + 8), f"{pct}%", fill=(100, 116, 139), font=f_sm)

    if not shown:
        draw.text((left + cw // 2 - 140, top + (bottom - top) // 2 - 12), "No offered courses matched the selected term.", fill=(100, 116, 139), font=f_lbl)
    else:
        row_h = max(24, (bottom - top) / max(1, len(shown)))
        segments_spec = [
            (CLO_STATUS_MET, (16, 148, 104)),
            (CLO_STATUS_NEAR, (217, 119, 6)),
            (CLO_STATUS_NOT_MET, (220, 38, 38)),
            (CLO_STATUS_PENDING, (148, 163, 184)),
        ]
        for idx, c in enumerate(shown):
            cy = top + int(idx * row_h) + int(row_h * 0.16)
            bh = max(16, int(row_h * 0.68))
            lbl = _trunc(f"{c.get('course_code', '')} ({c.get('section', '')})", 24)
            draw.text((28, cy + max(0, (bh - 14) // 2)), lbl, fill=(15, 23, 42), font=f_lbl)

            c_clos = list(c.get("clo_items") or [])
            tot = len(c_clos)
            if tot == 0:
                draw.rounded_rectangle([left, cy, right, cy + bh], radius=4, fill=(241, 245, 249), outline=(203, 213, 225))
                draw.text((right + 10, cy + 2), "0 CLOs", fill=(100, 116, 139), font=f_sm)
                continue

            counts = {s: 0 for s, _ in segments_spec}
            for ci in c_clos:
                st = str(ci.get("status") or CLO_STATUS_PENDING)
                if st not in counts:
                    st = CLO_STATUS_PENDING
                counts[st] += 1

            cur_x = left
            for s_name, col in segments_spec:
                cnt = counts[s_name]
                if cnt <= 0:
                    continue
                seg_w = int(round((cnt / tot) * cw))
                if cur_x + seg_w > right:
                    seg_w = right - cur_x
                if seg_w > 0:
                    draw.rectangle([cur_x, cy, cur_x + seg_w, cy + bh], fill=col, outline=(255, 255, 255), width=1)
                    if seg_w >= 26:
                        draw.text((cur_x + seg_w // 2 - 4, cy + max(0, (bh - 14) // 2)), str(cnt), fill=(255, 255, 255), font=f_sm)
                    cur_x += seg_w

            summary_txt = f"{counts[CLO_STATUS_MET]}/{tot} Met" if counts[CLO_STATUS_PENDING] < tot else f"{tot} Pending"
            draw.text((right + 10, cy + max(0, (bh - 14) // 2)), summary_txt, fill=(51, 65, 85), font=f_sm)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _render_data_coverage_png(report: Dict[str, Any]) -> bytes:
    from PIL import Image, ImageDraw

    w, h = 1280, 520
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    f_title = _load_pil_font(24, bold=True)
    f_sub = _load_pil_font(14, bold=False)
    f_lbl = _load_pil_font(15, bold=True)
    f_sm = _load_pil_font(13, bold=False)

    dcr = report.get("data_completeness_register") if isinstance(report.get("data_completeness_register"), dict) else {}
    overall = dcr.get("overall") if isinstance(dcr.get("overall"), dict) else {}
    total = max(0, _safe_int(overall.get("offered_courses"), _safe_int(report.get("offered_courses_count"), 0)))

    draw.text((34, 20), "Data Completeness & Institutional Readiness Coverage", fill=(15, 23, 42), font=f_title)
    draw.text((34, 52), f"Overall Compliance: {float(overall.get('completion_pct') or 0.0):.1f}% across {total} offered course section(s)", fill=(71, 85, 105), font=f_sub)

    # Pull from overall with safe fallback to report sections 1-7
    s1 = report.get("curriculum_syllabus_compliance") or {}
    s2 = report.get("student_acknowledgment") or {}
    s3 = report.get("class_record_outcomes") or {}
    s5 = report.get("clo_assessment_rollups") or {}
    s7 = report.get("evidence_and_cqi") or {}

    bars = [
        ("Syllabi Approved", _safe_int(overall.get("syllabi_approved"), _safe_int(s1.get("approved_count"), 0))),
        ("MID-07 Ack >= 80%", _safe_int(overall.get("mid07_met_80"), _safe_int(s2.get("met_80_count"), 0))),
        ("Finalized Class Records", _safe_int(overall.get("class_records_finalized"), _safe_int(s3.get("recorded_courses"), 0))),
        ("CLO Reports (MID-10)", _safe_int(overall.get("clo_reports_ready"), _safe_int(s5.get("recorded_courses"), 0))),
        ("FA/SA Evidence Uploaded", _safe_int(overall.get("fa_sa_evidence_uploaded"), max(0, total - _safe_int(s7.get("uploads_pending_courses"), total)))),
        ("CQI Plans Submitted", _safe_int(overall.get("cqi_plans_submitted"), _safe_int(s7.get("cqi_plans_submitted"), 0))),
    ]

    left, right, top, bottom = 270, w - 150, 98, h - 54
    cw = right - left

    for pct in (0, 25, 50, 75, 100):
        gx = left + int((pct / 100.0) * cw)
        draw.line([(gx, top), (gx, bottom)], fill=(226, 232, 240), width=1)
        draw.text((gx - 12, bottom + 10), f"{pct}%", fill=(100, 116, 139), font=f_sm)

    row_h = (bottom - top) / max(1, len(bars))
    for idx, (label, val) in enumerate(bars):
        cy = top + int(idx * row_h) + int(row_h * 0.2)
        bh = max(24, int(row_h * 0.6))
        pct = (val / total * 100.0) if total > 0 else 0.0
        pct = max(0.0, min(100.0, pct))

        draw.text((34, cy + max(0, (bh - 18) // 2)), label, fill=(15, 23, 42), font=f_lbl)
        draw.rounded_rectangle([left, cy, right, cy + bh], radius=6, fill=(241, 245, 249))
        bw = int((pct / 100.0) * cw)
        fill_col = (16, 148, 104) if pct >= 80.0 else ((217, 119, 6) if pct >= 50.0 else (220, 38, 38))
        if val > 0:
            draw.rounded_rectangle([left, cy, left + max(8, bw), cy + bh], radius=6, fill=fill_col)
        draw.text((right + 14, cy + max(0, (bh - 16) // 2)), f"{val} of {total} ({pct:.0f}%)", fill=(15, 23, 42), font=f_lbl)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_semestral_charts_png(report: Dict[str, Any]) -> Dict[str, bytes]:
    """
    Generates 3 crisp white-background (#FFFFFF) high-DPI PNG charts via Pillow:
      - `pgo_attainment`
      - `course_clo_stacked`
      - `data_coverage`
    """
    rep = report if isinstance(report, dict) else {}
    return {
        "pgo_attainment": _render_pgo_attainment_png(rep),
        "course_clo_stacked": _render_course_clo_stacked_png(rep),
        "data_coverage": _render_data_coverage_png(rep),
    }
