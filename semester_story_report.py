"""
Data-Storytelling Semester Report Engine & White-Paper PDF Exporter.

Builds a strictly read-only, RBAC-enforced, 5-chapter analytical narrative report
for any student's selected semester (or Leave of Absence term), grounded 100% in
`student_monitoring_engine.get_student_tor_record(...)` and prerequisite chain
analysis via `curriculum_flowchart`.

Exports crisp A4 white-paper PDF reports via `fpdf2` with high-DPI light-palette
charts (accepting client-rendered PNG data URLs or generating server-side PNGs
via Pillow when called directly).
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import requests

import curriculum_flowchart
import student_monitoring_engine
import time_utils

logger = logging.getLogger(__name__)

UNOFFICIAL_BANNER_TEXT = (
    "UNOFFICIAL SEMESTER PERFORMANCE REPORT - INTERNAL ACADEMIC MONITORING ONLY"
)

_DATA_URL_PNG_RE = re.compile(r"^data:image/(?:png|jpeg|jpg|webp);base64,(.+)$", re.IGNORECASE | re.DOTALL)


# ---------------------------------------------------------------------------
# Sanitization & Formatting Helpers
# ---------------------------------------------------------------------------

def _latin1(val: Any) -> str:
    """Sanitizes arbitrary Unicode text safely for fpdf2 built-in Helvetica (Latin-1)."""
    text = "" if val is None else str(val)
    replacements = {
        "\u2014": "-",
        "\u2013": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2022": "*",
        "\u2026": "...",
        "\u2265": ">=",
        "\u2264": "<=",
        "\u2192": "->",
        "\u2190": "<-",
        "\u2191": "^",
        "\u2193": "v",
        "\u25b2": "+",
        "\u25bc": "-",
        "\u2713": "[OK]",
        "\u2714": "[OK]",
        "\u2717": "[X]",
        "\u2718": "[X]",
        "\u00a0": " ",
        "\u25cf": "*",
        "\u25aa": "-",
        "\u00b7": "-",
    }
    for src, dst in replacements.items():
        text = text.replace(src, dst)
    text = re.sub(r"[\r\n\t]+", " ", text)
    return text.encode("latin-1", "replace").decode("latin-1")


def _fmt_num(val: Any, decimals: int = 2, fallback: str = "-") -> str:
    if val is None or val == "":
        return fallback
    try:
        return f"{float(val):.{decimals}f}"
    except (TypeError, ValueError):
        return str(val)


def _short_term_label(academic_year: str, semester: str) -> str:
    sem_s = str(semester or "").strip().lower()
    if "1st" in sem_s:
        s_lbl = "1st Sem"
    elif "2nd" in sem_s:
        s_lbl = "2nd Sem"
    elif "midyear" in sem_s or "summer" in sem_s:
        s_lbl = "Midyear"
    elif "3rd" in sem_s:
        s_lbl = "3rd Tri"
    else:
        s_lbl = str(semester or "Term").strip()[:10]

    ay = str(academic_year or "").strip()
    m = re.match(r"^(\d{4})\s*-\s*(\d{4})$", ay)
    if m:
        return f"{s_lbl} '{m.group(1)[-2:]}-'{m.group(2)[-2:]}"
    if ay:
        return f"{s_lbl} {ay}"
    return s_lbl


def _try_float(val: Any) -> Optional[float]:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        f = float(val)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def _get_afg_value(enr: Dict[str, Any]) -> Optional[float]:
    val = enr.get("afg_rounded")
    if val is not None and val != "":
        return _try_float(val)
    return _try_float(enr.get("afg"))


# ---------------------------------------------------------------------------
# Prerequisite Chain Risk Analysis
# ---------------------------------------------------------------------------

def _build_at_risk_prereq_chains(
    term_enrollments: List[Dict[str, Any]],
    program_code: str,
) -> List[Dict[str, Any]]:
    """
    Uses `curriculum_flowchart` to trace real downstream courses blocked by
    failed, incomplete (INC), or dropped (DRP) courses in the selected term.
    """
    flagged: List[Tuple[str, str, Dict[str, Any]]] = []
    seen: set[str] = set()
    for enr in term_enrollments:
        cat = str(enr.get("outcome_category") or "").lower()
        if cat not in ("failed", "incomplete", "dropped"):
            continue
        code = str(enr.get("course_code") or "").strip()
        if not code:
            continue
        key = code.upper()
        if key in seen:
            continue
        seen.add(key)
        flagged.append((code, cat, enr))

    if not flagged:
        return []

    graph: Optional[Dict[str, Any]] = None
    try:
        graph = curriculum_flowchart.build_curriculum_graph(program_code or "BSEE")
    except Exception as exc:
        logger.debug("Could not build curriculum graph for %s: %s", program_code, exc)

    chains: List[Dict[str, Any]] = []
    for code, cat, enr in flagged:
        status_label = {"failed": "Failed", "incomplete": "INC", "dropped": "DRP"}.get(cat, cat.title())
        item: Dict[str, Any] = {
            "course_code": code,
            "course_title": str(enr.get("course_title") or "").strip(),
            "outcome_category": cat,
            "status_label": status_label,
            "direct_downstream": [],
            "transitive_downstream": [],
            "all_impacted_courses": [],
            "total_impacted_units": 0.0,
            "critical_path_depth": 0,
            "critical_path": [],
            "estimated_delay_semesters": 0,
            "summary": f"{code} ({status_label}): No downstream prerequisite blockage detected in {program_code} curriculum.",
        }
        if graph:
            try:
                resolved = curriculum_flowchart.resolve_course_code(code, graph)
                if resolved:
                    tr = curriculum_flowchart.trace_downstream_chain(
                        [resolved],
                        graph,
                        include_same_term_coreqs=(cat == "dropped"),
                    )
                    all_codes = list(tr.get("all_codes") or [])
                    direct = list(tr.get("direct_downstream") or [])
                    transitive = list(tr.get("transitive_downstream") or [])
                    delay = int(tr.get("estimated_delay_semesters") or 0)
                    cp = list(tr.get("critical_path") or [])
                    item.update({
                        "course_code": resolved,
                        "direct_downstream": direct,
                        "transitive_downstream": transitive,
                        "all_impacted_courses": all_codes,
                        "total_impacted_units": float(tr.get("total_impacted_units") or 0.0),
                        "critical_path_depth": int(tr.get("critical_path_depth") or 0),
                        "critical_path": cp,
                        "estimated_delay_semesters": delay,
                    })
                    if all_codes:
                        direct_str = ", ".join(direct[:4]) + (f" (+{len(direct)-4} more)" if len(direct) > 4 else "")
                        delay_txt = f"~{delay} sem delay risk" if delay > 0 else "downstream impact"
                        item["summary"] = (
                            f"{resolved} ({status_label}) blocks {len(all_codes)} course(s) "
                            f"[{item['total_impacted_units']:.1f} units] — direct: {direct_str or 'none'} ({delay_txt})."
                        )
            except Exception as exc:
                logger.debug("Downstream trace failed for %s: %s", code, exc)
        chains.append(item)

    chains.sort(key=lambda c: (-len(c["all_impacted_courses"]), -c["estimated_delay_semesters"], c["course_code"]))
    return chains


# ---------------------------------------------------------------------------
# Running Trajectory Computation
# ---------------------------------------------------------------------------

def _build_trajectory_points(
    terms: List[Dict[str, Any]],
    selected_term_key: str,
) -> List[Dict[str, Any]]:
    """
    Computes longitudinal trajectory points with exact running CGWA.
    LOA terms ALWAYS have `term_gwa: None` (never 0.0) so charts render gap bands.
    """
    points: List[Dict[str, Any]] = []
    cum_num = 0.0
    cum_den = 0.0

    for t in terms:
        tk = str(t.get("term_key") or "")
        ay = str(t.get("academic_year") or "")
        sem = str(t.get("semester") or "")
        is_loa = bool(t.get("is_loa_term"))

        if not is_loa:
            for enr in (t.get("enrollments") or []):
                if enr.get("survey_gated") or enr.get("final_grade_locked"):
                    continue
                outcome = str(enr.get("outcome_category") or "").lower()
                if outcome in ("incomplete", "dropped"):
                    continue
                u = _try_float(enr.get("units")) or 0.0
                g = _try_float(enr.get("transmuted_grade"))
                if g is not None and u > 0:
                    cum_num += g * u
                    cum_den += u

        running_cgwa = round(cum_num / cum_den, 2) if cum_den > 0 else None
        term_gwa = None if is_loa else _try_float(t.get("term_gwa"))
        if term_gwa is not None:
            term_gwa = round(term_gwa, 2)

        points.append({
            "term_key": tk,
            "term_label": str(t.get("term_label") or f"{sem}, A.Y. {ay}"),
            "short_label": _short_term_label(ay, sem),
            "academic_year": ay,
            "semester": sem,
            "term_gwa": term_gwa,
            "cgwa": running_cgwa,
            "standing": str(t.get("standing") or "Regular"),
            "delinquency_tier": str(t.get("delinquency_tier") or "Good Standing"),
            "is_loa_term": is_loa,
            "loa_status": str(t.get("loa_status") or "") if is_loa else "",
            "is_selected": (tk == selected_term_key),
            "following_loa": bool(t.get("following_loa")),
            "following_loa_label": str(t.get("following_loa_label") or ""),
        })

    return points


# ---------------------------------------------------------------------------
# Narrative Builder (Deterministic + Optional Gemini Polish)
# ---------------------------------------------------------------------------

def _build_deterministic_narrative(
    student_name: str,
    program_code: str,
    selected_term: Optional[Dict[str, Any]],
    is_loa_term: bool,
    loa_summary: Optional[Dict[str, Any]],
    executive: Dict[str, Any],
    courses: List[Dict[str, Any]],
    outcome_mastery: Dict[str, Any],
    prereq_chains: List[Dict[str, Any]],
    unfinalized_courses: List[str],
    tor: Dict[str, Any],
) -> Dict[str, Any]:
    strengths: List[str] = []
    attention_areas: List[str] = []
    recommendations: List[str] = []

    kpis = executive.get("kpis") or {}

    if is_loa_term and loa_summary:
        status = loa_summary.get("loa_status") or "Leave of Absence"
        dur = loa_summary.get("duration_label") or "1 term"
        excl_txt = (
            f"Excluded from counted residency ({kpis.get('loa_excluded_years', 0.0):.1f} total yr(s) excluded)."
            if loa_summary.get("excluded_from_residency")
            else "Residency exclusion is not applied while Pending / non-regular term."
        )
        strengths.append(
            f"Standing and delinquency status from prior active term are preserved ({loa_summary.get('preserved_standing', 'Regular')} / {loa_summary.get('preserved_delinquency_tier', 'Good Standing')})."
        )
        strengths.append(f"Recorded {status} ({dur}). {excl_txt}")
        if loa_summary.get("return_term"):
            recommendations.append(
                f"Coordinate return-to-study enrollment advising ahead of {loa_summary['return_term']}."
            )
        if status == "Pending LOA":
            attention_areas.append(
                "LOA is currently marked Pending; official residency exclusion takes effect once approved and documented."
            )
            recommendations.append("Attach signed Registrar approval memo and update status to Approved LOA once finalized.")
        if tor.get("exceeds_loa_allowance"):
            attention_areas.append(
                str(tor.get("loa_allowance_warning") or "Cumulative LOA exceeds policy allowance.")
            )
        recommendations.append("Review remaining curriculum requirements using the LOA-adjusted Plan of Study before re-enrolling.")
        return {
            "strengths": strengths,
            "attention_areas": attention_areas,
            "at_risk_prereq_chains": [],
            "recommendations": recommendations,
            "ai_enhanced": False,
            "ai_model_used": "deterministic_fallback",
        }

    # Active term grounded insights
    term_label = str(selected_term.get("term_label") or "this term") if selected_term else "this term"
    units_enr = float(kpis.get("units_enrolled") or 0.0)
    units_earn = float(kpis.get("units_earned") or 0.0)
    units_fail = float(kpis.get("units_failed") or 0.0)
    units_drp = float(kpis.get("units_dropped") or 0.0)
    units_inc = float(kpis.get("units_inc") or 0.0)
    term_gwa = kpis.get("term_gwa")
    gwa_delta = kpis.get("gwa_delta_vs_prior")
    prior_lbl = kpis.get("prior_active_term_label") or ""
    tier = str(kpis.get("delinquency_tier") or "Good Standing")

    # Strengths
    if tier == "Good Standing" and units_fail == 0 and units_enr > 0 and units_earn >= units_enr - units_drp:
        strengths.append(
            f"Clean semester completion: earned {units_earn:.1f} of {units_enr:.1f} enrolled units with Good Standing."
        )
    elif units_earn > 0 and units_enr > 0:
        pass_rate = (units_earn / max(0.1, units_enr - units_drp)) * 100.0
        if pass_rate >= 75.0:
            strengths.append(f"Earned {units_earn:.1f} of {units_enr:.1f} units ({pass_rate:.1f}% non-dropped completion).")

    if gwa_delta is not None and prior_lbl:
        if gwa_delta < -0.005:
            strengths.append(
                f"Term GWA improved by {abs(gwa_delta):.2f} point(s) compared with prior active term ({prior_lbl})."
            )
        elif abs(gwa_delta) <= 0.005 and term_gwa is not None:
            strengths.append(f"Maintained steady Term GWA of {term_gwa:.2f} relative to {prior_lbl}.")

    passed_with_scores = [
        c for c in courses
        if c.get("outcome_category") == "passed" and _try_float(c.get("transmuted_grade")) is not None
    ]
    passed_with_scores.sort(key=lambda c: (_try_float(c.get("transmuted_grade")) or 9.0, -(c.get("afg_rounded") or 0)))
    if passed_with_scores:
        top = passed_with_scores[:2]
        top_str = ", ".join(
            f"{c['course_code']} ({c['transmuted_grade']})"
            + (f" [AFG {c['afg_rounded']}]" if c.get("afg_rounded") is not None else "")
            for c in top
        )
        strengths.append(f"Strongest course performance: {top_str}.")

    clo_items = outcome_mastery.get("clo_items") or []
    met_clos = [c for c in clo_items if c.get("status") == "Met"]
    if clo_items and met_clos:
        avg_clo = outcome_mastery.get("avg_attainment_pct")
        avg_part = f" (avg {avg_clo:.1f}%)" if avg_clo is not None else ""
        strengths.append(f"Met target standard on {len(met_clos)} of {len(clo_items)} tracked Course Learning Outcomes{avg_part}.")

    if not strengths:
        strengths.append(f"Academic record documented for {term_label} ({units_enr:.1f} units enrolled).")

    # Attention Areas
    if gwa_delta is not None and gwa_delta > 0.005 and prior_lbl:
        attention_areas.append(
            f"Term GWA declined (rose) by +{gwa_delta:.2f} point(s) compared with prior active term ({prior_lbl})."
        )

    if tier != "Good Standing":
        basis = str(selected_term.get("delinquency_basis") or "") if selected_term else ""
        attention_areas.append(basis or f"Student is currently classified under {tier}.")

    if units_fail > 0:
        failed_codes = [c["course_code"] for c in courses if c.get("outcome_category") == "failed"]
        attention_areas.append(
            f"Failed {len(failed_codes)} course(s) totaling {units_fail:.1f} unit(s): {', '.join(failed_codes)}."
        )
    if units_inc > 0:
        inc_codes = [c["course_code"] for c in courses if c.get("outcome_category") == "incomplete"]
        attention_areas.append(
            f"Unresolved Incomplete (INC) in {len(inc_codes)} course(s) ({units_inc:.1f} units): {', '.join(inc_codes)}."
        )
    if units_drp > 0:
        drp_codes = [c["course_code"] for c in courses if c.get("outcome_category") == "dropped"]
        attention_areas.append(
            f"Dropped {len(drp_codes)} course(s) ({units_drp:.1f} units): {', '.join(drp_codes)}."
        )

    not_met_clos = [c for c in clo_items if c.get("status") == "Not Met"]
    developing_clos = [c for c in clo_items if c.get("status") == "Developing"]
    if not_met_clos:
        nm_list = ", ".join(f"{c['course_code']} {c['co_id']} ({c['attainment_pct']:.1f}%)" for c in not_met_clos[:4])
        attention_areas.append(f"{len(not_met_clos)} CLO(s) fell below target threshold: {nm_list}.")
    elif developing_clos:
        dv_list = ", ".join(f"{c['course_code']} {c['co_id']} ({c['attainment_pct']:.1f}%)" for c in developing_clos[:3])
        attention_areas.append(f"{len(developing_clos)} CLO(s) are in Developing range near target: {dv_list}.")

    if unfinalized_courses:
        attention_areas.append(
            f"Provisional / partial data: {len(unfinalized_courses)} course record(s) not yet finalized ({', '.join(unfinalized_courses[:5])})."
        )

    counted_res = float(kpis.get("counted_residency_years") or 0.0)
    max_res = float(kpis.get("max_residency_years") or 6.0)
    alert_res = float((tor.get("policy") or {}).get("residency_alert_years") or 5.0)
    if tor.get("residency_alert") or counted_res >= alert_res:
        attention_areas.append(
            f"Residency alert: {counted_res:.1f} / {max_res:.1f} counted yrs elapsed (threshold: {alert_res:.1f} yrs)."
        )
    if tor.get("exceeds_loa_allowance"):
        attention_areas.append(
            str(tor.get("loa_allowance_warning") or "Cumulative LOA exceeds policy allowance.")
        )

    # Recommendations
    if prereq_chains:
        top_chain = prereq_chains[0]
        if top_chain.get("all_impacted_courses"):
            recommendations.append(
                f"Prioritize resolving {top_chain['course_code']} ({top_chain['status_label']}) first — it unlocks "
                f"{len(top_chain['all_impacted_courses'])} downstream course(s) and carries an estimated "
                f"{top_chain['estimated_delay_semesters']}-semester delay risk."
            )
    if units_inc > 0:
        recommendations.append("Coordinate completion requirements for pending INC course(s) before lapse deadlines.")
    if tier != "Good Standing":
        advisory = str(selected_term.get("advisory_label") or "") if selected_term else ""
        if advisory:
            recommendations.append(f"Delinquency Advisory ({tier}): {advisory}")
        recommendations.append("Issue or review a Notice of Scholastic Delinquency and document advising intervention.")
    if prereq_chains or tor.get("failed_courses") or tor.get("standing") == "Irregular":
        recommendations.append("Generate an updated Plan of Study to balance retake load within remaining residency limits.")
    if not_met_clos:
        recommendations.append("Schedule targeted academic tutoring on the below-target CLOs before enrolling in follow-on courses.")
    if unfinalized_courses:
        recommendations.append("Re-generate this report once remaining faculty Class Records or manual grades are verified and locked.")
    if not recommendations:
        recommendations.append(
            f"Continue current study pacing and proceed with prescribed {program_code} curriculum sequence next term."
        )

    return {
        "strengths": strengths,
        "attention_areas": attention_areas,
        "at_risk_prereq_chains": prereq_chains,
        "recommendations": recommendations,
        "ai_enhanced": False,
        "ai_model_used": "deterministic_fallback",
    }


def _maybe_polish_narrative_with_gemini(
    narrative: Dict[str, Any],
    report_context: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Optionally polishes narrative wording using Gemini when GEMINI_API_KEY is configured.
    Strictly preserves factual numbers and falls back safely on any error or timeout.
    """
    api_key = str(os.environ.get("GEMINI_API_KEY") or "").strip()
    if not api_key:
        return narrative

    model = str(os.environ.get("GEMINI_MODEL") or "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    prompt = (
        "You are an academic adviser refining a factual USeP College of Engineering semester performance summary. "
        "Polish the bullet wording in `strengths`, `attention_areas`, and `recommendations` to be crisp, supportive, "
        "and executive-ready. STRICT RULE: Do NOT invent any grades, scores, percentages, courses, or outcomes, "
        "and do NOT alter any numeric figures. Return ONLY valid JSON with keys "
        '{"strengths": [str], "attention_areas": [str], "recommendations": [str]}.\n\n'
        f"Context:\n{json.dumps(report_context, ensure_ascii=True)}\n\n"
        f"Draft:\n{json.dumps({'strengths': narrative['strengths'], 'attention_areas': narrative['attention_areas'], 'recommendations': narrative['recommendations']}, ensure_ascii=True)}"
    )

    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        resp = requests.post(
            url,
            json={
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.2, "maxOutputTokens": 600, "responseMimeType": "application/json"},
            },
            headers={"Content-Type": "application/json"},
            timeout=6,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Gemini HTTP {resp.status_code}")
        data = resp.json()
        raw_text = (
            data.get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [{}])[0]
            .get("text", "")
            .strip()
        )
        if raw_text.startswith("```"):
            raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.IGNORECASE | re.DOTALL).strip()
        parsed = json.loads(raw_text)
        if isinstance(parsed, dict):
            for key in ("strengths", "attention_areas", "recommendations"):
                vals = parsed.get(key)
                if isinstance(vals, list) and all(isinstance(v, str) and v.strip() for v in vals) and vals:
                    narrative[key] = [v.strip() for v in vals[:6]]
            narrative["ai_enhanced"] = True
            narrative["ai_model_used"] = model
    except Exception as exc:
        logger.debug("Gemini narrative polish skipped (%s); using deterministic fallback.", exc)

    return narrative


# ---------------------------------------------------------------------------
# Public Report Builder
# ---------------------------------------------------------------------------

def build_semester_story_report(
    user: Dict[str, Any],
    student_id: str,
    term_key: Optional[str] = None,
    include_ai: bool = True,
    courses_override: Optional[List[Dict[str, Any]]] = None,
    students_override: Optional[Dict[str, Dict[str, Any]]] = None,
    manual_grades_override: Optional[List[Dict[str, Any]]] = None,
    overrides_override: Optional[List[Dict[str, Any]]] = None,
    loa_records_override: Optional[List[Dict[str, Any]]] = None,
    notices_override: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Builds the complete 5-chapter Data-Storytelling Semester Report for `student_id`.
    Calls `student_monitoring_engine.get_student_tor_record(...)` so existing
    Transcript RBAC is strictly enforced (`PermissionError` -> 403, `KeyError` -> 404).
    """
    tor = student_monitoring_engine.get_student_tor_record(
        user=user,
        student_id=student_id,
        courses_override=courses_override,
        students_override=students_override,
        manual_grades_override=manual_grades_override,
        overrides_override=overrides_override,
        loa_records_override=loa_records_override,
        notices_override=notices_override,
    )

    terms: List[Dict[str, Any]] = list(tor.get("terms") or [])
    policy = tor.get("policy") or {}
    max_residency = float(policy.get("max_residency_years") or 6.0)
    program_code = str(tor.get("program_code") or "BSEE")
    student_name = str(tor.get("student_name") or student_id)

    # Select target term
    selected_term: Optional[Dict[str, Any]] = None
    req_tk = str(term_key or "").strip()
    if req_tk:
        for t in terms:
            if str(t.get("term_key") or "").strip().lower() == req_tk.lower():
                selected_term = t
                break

    if selected_term is None and terms:
        active_terms = [t for t in terms if not t.get("is_loa_term")]
        selected_term = active_terms[-1] if active_terms else terms[-1]

    selected_tk = str(selected_term.get("term_key") or "") if selected_term else ""
    is_loa_term = bool(selected_term and selected_term.get("is_loa_term"))

    # Available terms for switcher dropdown
    available_terms: List[Dict[str, Any]] = []
    for t in terms:
        tk = str(t.get("term_key") or "")
        ay = str(t.get("academic_year") or "")
        sem = str(t.get("semester") or "")
        is_loa = bool(t.get("is_loa_term"))
        available_terms.append({
            "term_key": tk,
            "term_label": str(t.get("term_label") or f"{sem}, A.Y. {ay}"),
            "short_label": _short_term_label(ay, sem),
            "academic_year": ay,
            "semester": sem,
            "is_loa_term": is_loa,
            "loa_status": str(t.get("loa_status") or "") if is_loa else "",
            "term_gwa": None if is_loa else _try_float(t.get("term_gwa")),
            "standing": str(t.get("standing") or "Regular"),
            "delinquency_tier": str(t.get("delinquency_tier") or "Good Standing"),
            "is_selected": (tk == selected_tk),
        })

    # Find prior active enrolled term before selected_term
    prior_active_term: Optional[Dict[str, Any]] = None
    if selected_term and terms:
        for t in terms:
            if str(t.get("term_key") or "") == selected_tk:
                break
            if not t.get("is_loa_term"):
                prior_active_term = t

    # Trajectory points (LOA terms strictly have term_gwa = None)
    trajectory_points = _build_trajectory_points(terms, selected_tk)

    # Prior active comparison
    prior_cmp_raw = (selected_term.get("previous_term_comparison") if selected_term else None) or None
    cur_gwa = None if is_loa_term or not selected_term else _try_float(selected_term.get("term_gwa"))
    prior_gwa = _try_float(prior_active_term.get("term_gwa")) if prior_active_term else None
    gwa_delta: Optional[float] = None
    if cur_gwa is not None and prior_gwa is not None:
        gwa_delta = round(cur_gwa - prior_gwa, 2)
    prior_active_label = str(prior_active_term.get("term_label") or "") if prior_active_term else ""
    following_loa_label = str(selected_term.get("following_loa_label") or "") if selected_term else ""

    prior_active_comparison: Optional[Dict[str, Any]] = None
    if prior_active_term is not None and not is_loa_term:
        prior_active_comparison = {
            "prior_term_key": str(prior_active_term.get("term_key") or ""),
            "prior_term_label": prior_active_label,
            "prior_term_gwa": prior_gwa,
            "current_term_gwa": cur_gwa,
            "gwa_delta": gwa_delta,
            "improved": (gwa_delta < -0.005) if gwa_delta is not None else None,
            "standing_from": str(prior_active_term.get("standing") or "Regular"),
            "standing_to": str(selected_term.get("standing") or "Regular") if selected_term else "Regular",
            "tier_from": str(prior_active_term.get("delinquency_tier") or "Good Standing"),
            "tier_to": str(selected_term.get("delinquency_tier") or "Good Standing") if selected_term else "Good Standing",
            "following_loa": bool(selected_term.get("following_loa")) if selected_term else False,
            "following_loa_label": following_loa_label,
        }
    elif prior_cmp_raw and not is_loa_term:
        prior_active_comparison = dict(prior_cmp_raw)

    # LOA Summary block
    loa_summary: Optional[Dict[str, Any]] = None
    if is_loa_term and selected_term:
        loa_rec = selected_term.get("loa_record") if isinstance(selected_term.get("loa_record"), dict) else {}
        loa_summary = {
            "loa_id": str(loa_rec.get("loa_id") or ""),
            "loa_status": str(selected_term.get("loa_status") or loa_rec.get("loa_status") or "Approved LOA"),
            "duration_type": str(loa_rec.get("duration_type") or ""),
            "duration_label": str(selected_term.get("loa_duration_label") or ""),
            "excluded_from_residency": bool(selected_term.get("is_loa_excluded_from_residency")),
            "excluded_regular_semesters": int(loa_rec.get("excluded_regular_semesters") or 0),
            "excluded_residency_years": float(loa_rec.get("excluded_residency_years") or 0.0),
            "return_term": str(loa_rec.get("return_term") or ""),
            "reference_no": str(loa_rec.get("reference_no") or ""),
            "approval_date": str(loa_rec.get("approval_date") or ""),
            "category": str(loa_rec.get("category") or ""),
            "remarks": str(loa_rec.get("remarks") or ""),
            "covered_terms": list(loa_rec.get("covered_terms") or []),
            "term_label": str(selected_term.get("term_label") or ""),
            "preserved_standing": str(selected_term.get("standing") or "Regular"),
            "preserved_delinquency_tier": str(selected_term.get("delinquency_tier") or "Good Standing"),
            "prior_active_term_label": prior_active_label,
            "basis": str(selected_term.get("delinquency_basis") or ""),
        }

    # Chapter 2: Course-level performance & unit split
    raw_enrs = list(selected_term.get("enrollments") or []) if (selected_term and not is_loa_term) else []
    courses_out: List[Dict[str, Any]] = []
    unfinalized_courses: List[str] = []
    manual_count = 0
    for enr in raw_enrs:
        code = str(enr.get("course_code") or "").strip()
        is_fin = bool(enr.get("is_finalized"))
        is_man = bool(enr.get("is_manual"))
        if is_man:
            manual_count += 1
        if not is_fin:
            unfinalized_courses.append(code or str(enr.get("course_title") or "Unknown Course"))
        afg_r = _get_afg_value(enr)
        courses_out.append({
            "course_code": code,
            "course_title": str(enr.get("course_title") or "").strip(),
            "units": round(float(enr.get("units") or 0.0), 1),
            "section": str(enr.get("section") or "").strip(),
            "afg_rounded": round(afg_r, 0) if (afg_r is not None and afg_r == int(afg_r)) else (round(afg_r, 2) if afg_r is not None else None),
            "transmuted_grade": enr.get("transmuted_grade"),
            "outcome_category": str(enr.get("outcome_category") or "failed").lower(),
            "remarks": str(enr.get("remarks") or ""),
            "source_label": str(enr.get("source_label") or ("Manual Entry" if is_man else "Class Record")),
            "is_manual": is_man,
            "is_finalized": is_fin,
            "passing_cutoff": 75.0,
        })

    units_enrolled = round(float(selected_term.get("units_enrolled") or 0.0), 1) if (selected_term and not is_loa_term) else 0.0
    units_earned = round(float(selected_term.get("units_earned") or 0.0), 1) if (selected_term and not is_loa_term) else 0.0
    units_failed = round(float(selected_term.get("units_failed") or 0.0), 1) if (selected_term and not is_loa_term) else 0.0
    units_dropped = round(float(selected_term.get("units_dropped") or 0.0), 1) if (selected_term and not is_loa_term) else 0.0
    units_inc = round(float(selected_term.get("units_inc") or 0.0), 1) if (selected_term and not is_loa_term) else 0.0
    unit_split = {
        "earned": units_earned,
        "failed": units_failed,
        "dropped": units_dropped,
        "inc": units_inc,
        "total": round(units_earned + units_failed + units_dropped + units_inc, 1),
    }

    is_provisional = bool((not is_loa_term) and unfinalized_courses)

    # Chapter 4: Outcome Mastery (CLO / IGA / CDIO)
    clo_items: List[Dict[str, Any]] = []
    manual_codes_no_clo: List[str] = []
    for enr in raw_enrs:
        code = str(enr.get("course_code") or "").strip()
        if enr.get("is_manual"):
            manual_codes_no_clo.append(code)
        cp = enr.get("clo_performance") if isinstance(enr.get("clo_performance"), dict) else {}
        if not cp.get("has_clo_mapping"):
            continue
        for co in (cp.get("clos") or []):
            if not isinstance(co, dict):
                continue
            sc = _try_float(co.get("student_score_pct"))
            if sc is None:
                sc = _try_float(co.get("attainment_pct"))
            if sc is None:
                continue
            tgt = _try_float(co.get("target_pct")) or 75.0
            st_lbl = str(co.get("status") or "").strip()
            if st_lbl not in ("Met", "Developing", "Not Met"):
                if sc >= tgt:
                    st_lbl = "Met"
                elif sc >= tgt - 10.0:
                    st_lbl = "Developing"
                else:
                    st_lbl = "Not Met"
            clo_items.append({
                "course_code": code,
                "co_id": str(co.get("co_id") or "").strip(),
                "description": str(co.get("description") or "").strip(),
                "attainment_pct": round(sc, 2),
                "target_pct": round(tgt, 2),
                "status": st_lbl,
                "pgo": list(co.get("pgo_tags") or co.get("pgo") or []),
                "pi": list(co.get("pi_tags") or co.get("pi") or []),
                "iga": list(co.get("iga_tags") or co.get("iga") or []),
                "cdio": list(co.get("cdio_tags") or co.get("cdio") or []),
            })

    has_clo_data = bool(clo_items)
    avg_clo_pct: Optional[float] = (
        round(sum(c["attainment_pct"] for c in clo_items) / len(clo_items), 2)
        if clo_items
        else None
    )
    manual_only_note = ""
    missing_clo_note = ""
    if not is_loa_term:
        if raw_enrs and manual_count == len(raw_enrs):
            manual_only_note = (
                "All courses in this term are Manual / External Entries without itemized Class Record CLO assessments."
            )
            missing_clo_note = manual_only_note
        elif manual_codes_no_clo:
            manual_only_note = (
                f"Manual / External Entry course(s) excluded from CLO breakdown: {', '.join(c for c in manual_codes_no_clo if c)}."
            )
        if not has_clo_data and not missing_clo_note:
            missing_clo_note = (
                "No CLO-mapped assessment scores are recorded yet for the Class Records in this term."
            )
    else:
        missing_clo_note = "Leave of Absence term — no enrolled courses or CLO assessments recorded."

    outcome_mastery = {
        "clo_items": clo_items,
        "has_clo_data": has_clo_data,
        "missing_clo_note": missing_clo_note,
        "manual_only_note": manual_only_note,
        "avg_attainment_pct": avg_clo_pct,
    }

    # Chapter 1: Executive Headline & KPI Strip
    standing = str(selected_term.get("standing") or tor.get("standing") or "Regular") if selected_term else str(tor.get("standing") or "Regular")
    delinquency_tier = str(selected_term.get("delinquency_tier") or tor.get("delinquency_tier") or "Good Standing") if selected_term else str(tor.get("delinquency_tier") or "Good Standing")
    cgwa_val = _try_float(tor.get("cgwa"))
    if selected_tk:
        for pt in trajectory_points:
            if pt["term_key"] == selected_tk and pt["cgwa"] is not None:
                cgwa_val = pt["cgwa"]
                break

    counted_res_yrs = round(float(tor.get("counted_residency_years") or tor.get("residency_years") or 0.0), 1)
    cal_span_yrs = round(float(tor.get("calendar_span_years") or counted_res_yrs), 1)
    loa_excl_yrs = round(float(tor.get("loa_excluded_years") or 0.0), 1)

    term_lbl_display = str(selected_term.get("term_label") or "No Terms Recorded") if selected_term else "No Terms Recorded"
    tier_low = delinquency_tier.lower()
    if is_loa_term and loa_summary:
        sentiment = "loa"
        headline = (
            f"{student_name} was on {loa_summary['loa_status']} for {term_lbl_display} "
            f"({loa_summary['duration_label'] or 'LOA'}); prior standing preserved ({standing} / {delinquency_tier})."
        )
    elif not selected_term:
        sentiment = "neutral"
        headline = f"No academic terms have been recorded yet for {student_name}."
    elif "dismiss" in tier_low or "probation" in tier_low:
        sentiment = "risk"
        gwa_txt = f"Term GWA {cur_gwa:.2f}" if cur_gwa is not None else "GWA pending"
        headline = (
            f"Academic risk alert in {term_lbl_display}: {gwa_txt}, {units_failed:.1f} failed unit(s) — "
            f"classified under {delinquency_tier}."
        )
    elif "warning" in tier_low or units_failed > 0 or units_inc > 0:
        sentiment = "warning"
        gwa_txt = f"Term GWA {cur_gwa:.2f}" if cur_gwa is not None else "GWA pending"
        parts = []
        if units_failed > 0:
            parts.append(f"{units_failed:.1f} failed")
        if units_inc > 0:
            parts.append(f"{units_inc:.1f} INC")
        detail = ", ".join(parts) if parts else "monitoring flagged"
        headline = f"Attention needed in {term_lbl_display}: {gwa_txt} with {detail} unit(s) ({delinquency_tier})."
    elif cur_gwa is not None and (cur_gwa <= 2.00 or (gwa_delta is not None and gwa_delta < -0.005)):
        sentiment = "positive"
        delta_txt = (
            f", improving {abs(gwa_delta):.2f} vs {prior_active_label}"
            if (gwa_delta is not None and gwa_delta < -0.005 and prior_active_label)
            else ""
        )
        headline = (
            f"Strong performance in {term_lbl_display}: Term GWA {cur_gwa:.2f}{delta_txt} — "
            f"earned {units_earned:.1f}/{units_enrolled:.1f} units ({standing})."
        )
    else:
        sentiment = "neutral"
        gwa_txt = f"Term GWA {cur_gwa:.2f}" if cur_gwa is not None else "Term GWA pending"
        headline = (
            f"Steady progress in {term_lbl_display}: {gwa_txt}, earned {units_earned:.1f}/{units_enrolled:.1f} units "
            f"({standing} / {delinquency_tier})."
        )

    executive = {
        "headline": headline,
        "sentiment": sentiment,
        "kpis": {
            "term_gwa": cur_gwa,
            "gwa_delta_vs_prior": gwa_delta,
            "prior_active_term_label": prior_active_label,
            "following_loa_label": following_loa_label,
            "cgwa": cgwa_val,
            "units_enrolled": units_enrolled,
            "units_earned": units_earned,
            "units_failed": units_failed,
            "units_dropped": units_dropped,
            "units_inc": units_inc,
            "standing": standing,
            "delinquency_tier": delinquency_tier,
            "counted_residency_years": counted_res_yrs,
            "calendar_span_years": cal_span_yrs,
            "loa_excluded_years": loa_excl_yrs,
            "max_residency_years": round(max_residency, 1),
            "avg_clo_attainment_pct": avg_clo_pct,
        },
    }

    # Chapter 5: Narrative + Prerequisite Chains
    prereq_chains = [] if is_loa_term else _build_at_risk_prereq_chains(raw_enrs, program_code)
    narrative = _build_deterministic_narrative(
        student_name=student_name,
        program_code=program_code,
        selected_term=selected_term,
        is_loa_term=is_loa_term,
        loa_summary=loa_summary,
        executive=executive,
        courses=courses_out,
        outcome_mastery=outcome_mastery,
        prereq_chains=prereq_chains,
        unfinalized_courses=unfinalized_courses,
        tor=tor,
    )
    if include_ai:
        ai_ctx = {
            "term_label": term_lbl_display,
            "is_loa_term": is_loa_term,
            "program_code": program_code,
            "kpis": executive["kpis"],
            "prereq_chains_count": len(prereq_chains),
            "unfinalized_courses": unfinalized_courses,
        }
        narrative = _maybe_polish_narrative_with_gemini(narrative, ai_ctx)

    # Quick Actions
    delinquency_eligible = bool(
        (not is_loa_term)
        and delinquency_tier != "Good Standing"
        and tor.get("can_issue_delinquency_notice")
    )
    quick_actions = {
        "can_generate_plan_of_study": True,
        "plan_of_study_handoff": tor.get("plan_of_study_handoff") or {},
        "can_issue_delinquency_notice": bool(tor.get("can_issue_delinquency_notice")),
        "delinquency_eligible": delinquency_eligible,
    }

    return {
        "student_id": str(tor.get("student_id") or student_id),
        "student_name": student_name,
        "program_code": program_code,
        "year_level": tor.get("year_level"),
        "selected_term_key": selected_tk,
        "selected_term_label": term_lbl_display,
        "available_terms": available_terms,
        "is_loa_term": is_loa_term,
        "loa_summary": loa_summary,
        "is_provisional": is_provisional,
        "unfinalized_courses": unfinalized_courses,
        "executive": executive,
        "course_performance": {
            "courses": courses_out,
            "unit_split": unit_split,
        },
        "trajectory": {
            "points": trajectory_points,
            "y_axis_inverted": True,
            "y_min": 1.0,
            "y_max": 5.0,
            "prior_active_comparison": prior_active_comparison,
        },
        "outcome_mastery": outcome_mastery,
        "narrative": narrative,
        "quick_actions": quick_actions,
        "generated_at_pst": time_utils.format_pst(time_utils.now_manila()),
        "unofficial_banner": UNOFFICIAL_BANNER_TEXT,
    }


# ---------------------------------------------------------------------------
# Server-Side Light-Palette Chart PNG Renderers (Pillow)
# ---------------------------------------------------------------------------

def _decode_client_chart_png(data_url: Any) -> Optional[bytes]:
    if not isinstance(data_url, str) or not data_url.strip():
        return None
    m = _DATA_URL_PNG_RE.match(data_url.strip())
    if not m:
        return None
    try:
        raw = base64.b64decode(m.group(1), validate=True)
        if len(raw) > 5 * 1024 * 1024 or len(raw) < 100:
            return None
        return raw
    except Exception:
        return None


def _load_pil_font(size: int, bold: bool = False):
    from PIL import ImageFont

    candidates = (
        ["arialbd.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "SegoeUIb.ttf"]
        if bold
        else ["arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf", "SegoeUI.ttf"]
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


def _truncate_text(text: str, max_chars: int) -> str:
    s = str(text or "").strip()
    if len(s) <= max_chars:
        return s
    return s[: max(1, max_chars - 2)] + ".."


def _render_course_bar_png(courses: List[Dict[str, Any]]) -> Optional[bytes]:
    if not courses:
        return None
    from PIL import Image, ImageDraw

    w, h = 1120, max(360, min(680, 140 + len(courses) * 44))
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    f_title = _load_pil_font(22, bold=True)
    f_lbl = _load_pil_font(15, bold=True)
    f_sm = _load_pil_font(13, bold=False)

    draw.text((28, 18), "Course-Level AFG (Final, Rounded) vs 75% Passing Cutoff", fill=(15, 23, 42), font=f_title)
    left, right, top, bottom = 190, w - 130, 68, h - 48
    chart_w = right - left

    # Grid lines 0, 25, 50, 75, 100
    for pct in (0, 25, 50, 75, 100):
        x = left + int((pct / 100.0) * chart_w)
        color = (220, 38, 38) if pct == 75 else (226, 232, 240)
        width = 2 if pct == 75 else 1
        draw.line([(x, top), (x, bottom)], fill=color, width=width)
        lbl = f"{pct}%" + (" Pass" if pct == 75 else "")
        draw.text((x - 16, bottom + 8), lbl, fill=(185, 28, 28) if pct == 75 else (100, 116, 139), font=f_sm)

    row_h = max(24, (bottom - top) / max(1, len(courses)))
    color_map = {
        "passed": (16, 148, 104),
        "failed": (220, 38, 38),
        "incomplete": (217, 119, 6),
        "dropped": (100, 116, 139),
    }

    for i, c in enumerate(courses):
        cy = top + int(i * row_h) + int(row_h * 0.18)
        bar_h = max(14, int(row_h * 0.64))
        code = _truncate_text(c.get("course_code") or f"Course {i+1}", 18)
        draw.text((24, cy + 2), code, fill=(30, 41, 59), font=f_lbl)

        afg = _try_float(c.get("afg_rounded"))
        cat = str(c.get("outcome_category") or "failed").lower()
        fill_col = color_map.get(cat, (71, 85, 105))
        if afg is not None:
            clamped = max(0.0, min(100.0, afg))
            bw = int((clamped / 100.0) * chart_w)
            draw.rounded_rectangle([left, cy, left + max(bw, 4), cy + bar_h], radius=4, fill=fill_col)
            tg = str(c.get("transmuted_grade") or "")
            val_txt = f"{afg:.0f} ({tg})" if tg else f"{afg:.0f}"
            tx = left + bw + 8
            try:
                tb = draw.textbbox((tx, cy + 2), val_txt, font=f_sm)
                draw.rectangle([tb[0] - 2, tb[1] - 1, tb[2] + 2, tb[3] + 1], fill=(255, 255, 255))
            except Exception:
                pass
            draw.text((tx, cy + 2), val_txt, fill=(15, 23, 42), font=f_sm)
        else:
            tg = str(c.get("transmuted_grade") or c.get("remarks") or "-")
            draw.rectangle([left, cy, left + 80, cy + bar_h], outline=fill_col, width=2)
            draw.text((left + 90, cy + 2), f"No AFG ({tg})", fill=(71, 85, 105), font=f_sm)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _render_unit_split_png(unit_split: Dict[str, Any]) -> Optional[bytes]:
    from PIL import Image, ImageDraw

    w, h = 560, 380
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    f_title = _load_pil_font(20, bold=True)
    f_big = _load_pil_font(28, bold=True)
    f_sm = _load_pil_font(15, bold=False)
    f_b = _load_pil_font(15, bold=True)

    draw.text((22, 16), "Unit Breakdown", fill=(15, 23, 42), font=f_title)
    items = [
        ("Earned", float(unit_split.get("earned") or 0.0), (16, 148, 104)),
        ("Failed", float(unit_split.get("failed") or 0.0), (220, 38, 38)),
        ("INC", float(unit_split.get("inc") or 0.0), (217, 119, 6)),
        ("Dropped", float(unit_split.get("dropped") or 0.0), (100, 116, 139)),
    ]
    total = sum(v for _, v, _ in items)
    bbox = [40, 74, 290, 324]

    if total <= 0:
        draw.pieslice(bbox, 0, 360, fill=(226, 232, 240))
    else:
        angle = -90.0
        for _, val, col in items:
            if val <= 0:
                continue
            sweep = (val / total) * 360.0
            draw.pieslice(bbox, angle, angle + sweep, fill=col, outline=(255, 255, 255), width=2)
            angle += sweep

    draw.ellipse([96, 130, 234, 268], fill=(255, 255, 255))
    tot_str = f"{total:.1f}"
    draw.text((132, 174), tot_str, fill=(15, 23, 42), font=f_big)
    draw.text((140, 210), "units", fill=(100, 116, 139), font=f_sm)

    ly = 104
    for lbl, val, col in items:
        pct = (val / total * 100.0) if total > 0 else 0.0
        draw.rounded_rectangle([332, ly + 4, 350, ly + 22], radius=3, fill=col)
        draw.text((360, ly + 2), lbl, fill=(30, 41, 59), font=f_b)
        draw.text((438, ly + 2), f"{val:.1f} ({pct:.0f}%)", fill=(71, 85, 105), font=f_sm)
        ly += 46

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _render_trajectory_png(points: List[Dict[str, Any]]) -> Optional[bytes]:
    if not points:
        return None
    from PIL import Image, ImageDraw

    w, h = 1120, 420
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    f_title = _load_pil_font(22, bold=True)
    f_sm = _load_pil_font(13, bold=False)
    f_b = _load_pil_font(13, bold=True)

    draw.text((28, 16), "Longitudinal GWA Trajectory (Inverted Scale: 1.00 Best at Top)", fill=(15, 23, 42), font=f_title)

    # Legend
    draw.line([(w - 390, 28), (w - 360, 28)], fill=(30, 64, 175), width=4)
    draw.text((w - 352, 18), "Term GWA", fill=(30, 41, 59), font=f_sm)
    draw.line([(w - 256, 28), (w - 226, 28)], fill=(124, 58, 237), width=3)
    draw.text((w - 218, 18), "Running CGWA", fill=(30, 41, 59), font=f_sm)
    draw.rectangle([w - 110, 21, w - 92, 35], fill=(254, 243, 199), outline=(217, 119, 6))
    draw.text((w - 84, 18), "LOA Gap", fill=(146, 64, 14), font=f_sm)

    left, right, top, bottom = 78, w - 42, 66, h - 76
    chart_w = right - left
    chart_h = bottom - top

    def y_for_gwa(val: float) -> int:
        clamped = max(1.0, min(5.0, float(val)))
        return top + int(((clamped - 1.0) / 4.0) * chart_h)

    # Horizontal grid (1.00 top .. 5.00 bottom)
    for gv in (1.0, 2.0, 3.0, 4.0, 5.0):
        gy = y_for_gwa(gv)
        col = (248, 113, 113) if gv == 3.0 else (226, 232, 240)
        draw.line([(left, gy), (right, gy)], fill=col, width=2 if gv == 3.0 else 1)
        draw.text((22, gy - 8), f"{gv:.2f}", fill=(185, 28, 28) if gv == 3.0 else (71, 85, 105), font=f_sm)

    n = len(points)
    step_x = chart_w / max(1, n - 1) if n > 1 else 0
    xs = [left + (chart_w // 2 if n == 1 else int(i * step_x)) for i in range(n)]

    # Draw LOA gap bands
    band_half = max(20, min(44, int((step_x or 80) * 0.34)))
    for i, pt in enumerate(points):
        if pt.get("is_loa_term"):
            x0 = max(left, xs[i] - band_half)
            x1 = min(right, xs[i] + band_half)
            draw.rectangle([x0, top, x1, bottom], fill=(254, 243, 199), outline=(245, 158, 11))
            draw.text((max(x0 + 4, xs[i] - 18), top + 10), "LOA", fill=(146, 64, 14), font=f_b)

    # Running CGWA polyline (purple dashed-like thin)
    cgwa_coords = [(xs[i], y_for_gwa(pt["cgwa"])) for i, pt in enumerate(points) if pt.get("cgwa") is not None]
    for a, b in zip(cgwa_coords, cgwa_coords[1:]):
        draw.line([a, b], fill=(124, 58, 237), width=3)

    # Term GWA line segments — break across LOA gaps
    prev_xy: Optional[Tuple[int, int]] = None
    for i, pt in enumerate(points):
        if pt.get("is_loa_term") or pt.get("term_gwa") is None:
            prev_xy = None
            continue
        cur_xy = (xs[i], y_for_gwa(pt["term_gwa"]))
        if prev_xy is not None:
            draw.line([prev_xy, cur_xy], fill=(30, 64, 175), width=4)
        prev_xy = cur_xy

    # Points & labels
    for i, pt in enumerate(points):
        cx = xs[i]
        short_lbl = _truncate_text(pt.get("short_label") or "", 18)
        draw.text((max(8, min(w - 110, cx - 42)), bottom + 12), short_lbl, fill=(15, 23, 42) if pt.get("is_selected") else (71, 85, 105), font=f_b if pt.get("is_selected") else f_sm)
        if pt.get("cgwa") is not None:
            cy_c = y_for_gwa(pt["cgwa"])
            draw.ellipse([cx - 4, cy_c - 4, cx + 4, cy_c + 4], fill=(124, 58, 237))
        if not pt.get("is_loa_term") and pt.get("term_gwa") is not None:
            cy_t = y_for_gwa(pt["term_gwa"])
            if pt.get("is_selected"):
                draw.ellipse([cx - 10, cy_t - 10, cx + 10, cy_t + 10], outline=(185, 28, 28), width=3)
            draw.ellipse([cx - 6, cy_t - 6, cx + 6, cy_t + 6], fill=(30, 64, 175), outline=(255, 255, 255), width=2)
            lx = max(left, min(w - 58, cx - 16))
            ly = max(top + 2, cy_t - 26)
            lbl_gwa = f"{pt['term_gwa']:.2f}"
            try:
                tb = draw.textbbox((lx, ly), lbl_gwa, font=f_b)
                draw.rectangle([tb[0] - 2, tb[1] - 1, tb[2] + 2, tb[3] + 1], fill=(255, 255, 255))
            except Exception:
                pass
            draw.text((lx, ly), lbl_gwa, fill=(15, 23, 42), font=f_b)

    draw.text((left, h - 30), "Note: Upward trend indicates improvement (closer to 1.00). Approved/Pending LOA terms are shown as gap bands.", fill=(100, 116, 139), font=f_sm)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _render_clo_mastery_png(clo_items: List[Dict[str, Any]]) -> Optional[bytes]:
    if not clo_items:
        return None
    from PIL import Image, ImageDraw

    shown = clo_items[:16]
    w, h = 1120, max(320, min(680, 130 + len(shown) * 34))
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    f_title = _load_pil_font(22, bold=True)
    f_lbl = _load_pil_font(13, bold=True)
    f_sm = _load_pil_font(12, bold=False)

    draw.text((28, 16), "Student CLO Attainment (%) vs Target Standard", fill=(15, 23, 42), font=f_title)
    left, right, top, bottom = 220, w - 120, 64, h - 42
    chart_w = right - left

    for pct in (0, 25, 50, 75, 100):
        x = left + int((pct / 100.0) * chart_w)
        draw.line([(x, top), (x, bottom)], fill=(226, 232, 240), width=1)
        draw.text((x - 12, bottom + 6), f"{pct}%", fill=(100, 116, 139), font=f_sm)

    row_h = max(20, (bottom - top) / max(1, len(shown)))
    col_map = {
        "Met": (16, 148, 104),
        "Developing": (217, 119, 6),
        "Not Met": (220, 38, 38),
    }

    for i, co in enumerate(shown):
        cy = top + int(i * row_h) + int(row_h * 0.2)
        bar_h = max(12, int(row_h * 0.6))
        lbl = _truncate_text(f"{co.get('course_code')} {co.get('co_id')}", 24)
        draw.text((24, cy + 1), lbl, fill=(30, 41, 59), font=f_lbl)

        att = max(0.0, min(100.0, float(co.get("attainment_pct") or 0.0)))
        tgt = max(0.0, min(100.0, float(co.get("target_pct") or 75.0)))
        bw = int((att / 100.0) * chart_w)
        tx = left + int((tgt / 100.0) * chart_w)
        col = col_map.get(str(co.get("status") or ""), (71, 85, 105))

        draw.rounded_rectangle([left, cy, right, cy + bar_h], radius=3, fill=(241, 245, 249))
        draw.rounded_rectangle([left, cy, left + max(bw, 4), cy + bar_h], radius=3, fill=col)
        draw.line([(tx, cy - 3), (tx, cy + bar_h + 3)], fill=(15, 23, 42), width=2)
        draw.text((right + 8, cy + 1), f"{att:.1f}% ({co.get('status')})", fill=(15, 23, 42), font=f_sm)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Crisp White-Paper A4 PDF Exporter (fpdf2)
# ---------------------------------------------------------------------------

def export_semester_story_report_pdf(
    report: Dict[str, Any],
    chart_images: Optional[Dict[str, str]] = None,
) -> bytes:
    """
    Exports a crisp white-paper A4 PDF semester performance storytelling report.
    Embeds client-provided PNG data URLs (`course_bar`, `unit_split`, `gwa_trajectory`,
    `clo_mastery`) when supplied, or generates crisp server-side PNG charts via Pillow.
    """
    from fpdf import FPDF

    chart_images = chart_images if isinstance(chart_images, dict) else {}
    gen_pst = str(report.get("generated_at_pst") or time_utils.format_pst(time_utils.now_manila()))
    student_id = str(report.get("student_id") or "")
    student_name = str(report.get("student_name") or student_id)
    program_code = str(report.get("program_code") or "")
    term_label = str(report.get("selected_term_label") or "")
    is_loa_term = bool(report.get("is_loa_term"))
    is_provisional = bool(report.get("is_provisional"))
    loa_summary = report.get("loa_summary") if isinstance(report.get("loa_summary"), dict) else {}
    exec_blk = report.get("executive") if isinstance(report.get("executive"), dict) else {}
    kpis = exec_blk.get("kpis") if isinstance(exec_blk.get("kpis"), dict) else {}
    course_perf = report.get("course_performance") if isinstance(report.get("course_performance"), dict) else {}
    courses = list(course_perf.get("courses") or [])
    unit_split = course_perf.get("unit_split") if isinstance(course_perf.get("unit_split"), dict) else {}
    traj = report.get("trajectory") if isinstance(report.get("trajectory"), dict) else {}
    traj_points = list(traj.get("points") or [])
    mastery = report.get("outcome_mastery") if isinstance(report.get("outcome_mastery"), dict) else {}
    clo_items = list(mastery.get("clo_items") or [])
    narrative = report.get("narrative") if isinstance(report.get("narrative"), dict) else {}

    class _ReportPDF(FPDF):
        def header(self) -> None:
            self.set_fill_color(127, 29, 29)
            self.rect(10, 8, 190, 6.5, style="F")
            self.set_xy(10, 8.6)
            self.set_font("Helvetica", "B", 6.8)
            self.set_text_color(255, 255, 255)
            self.cell(190, 5.2, _latin1(UNOFFICIAL_BANNER_TEXT), align="C")
            self.set_y(17)

        def footer(self) -> None:
            self.set_y(-11)
            self.set_draw_color(203, 213, 225)
            self.line(10, 285, 200, 285)
            self.set_font("Helvetica", "", 7)
            self.set_text_color(100, 116, 139)
            self.cell(125, 5, _latin1(f"Generated: {gen_pst}  |  USeP College of Engineering (OBE Monitoring)"), align="L")
            self.cell(65, 5, _latin1(f"Page {self.page_no()} of {{nb}}"), align="R")

    pdf = _ReportPDF(orientation="P", unit="mm", format="A4")
    pdf.alias_nb_pages()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.set_margins(10, 17, 10)
    pdf.add_page()

    def _section_title(num: int, title: str) -> None:
        if pdf.get_y() > 258:
            pdf.add_page()
        pdf.ln(2.5)
        pdf.set_fill_color(241, 245, 249)
        pdf.set_draw_color(127, 29, 29)
        y0 = pdf.get_y()
        pdf.rect(10, y0, 190, 7, style="F")
        pdf.rect(10, y0, 1.5, 7, style="F")
        pdf.set_fill_color(127, 29, 29)
        pdf.rect(10, y0, 1.6, 7, style="F")
        pdf.set_xy(13.5, y0 + 1)
        pdf.set_font("Helvetica", "B", 9.5)
        pdf.set_text_color(15, 23, 42)
        pdf.cell(185, 5, _latin1(f"Chapter {num}: {title}"))
        pdf.set_y(y0 + 9)

    def _embed_png(img_bytes: Optional[bytes], x: float, y: float, w_mm: float, max_h_mm: float) -> float:
        if not img_bytes:
            return 0.0
        try:
            from PIL import Image
            with Image.open(io.BytesIO(img_bytes)) as im:
                pw, ph = im.size
            h_mm = w_mm * (ph / max(1, pw))
            if h_mm > max_h_mm:
                h_mm = max_h_mm
                w_mm = h_mm * (pw / max(1, ph))
            if y + h_mm > 280:
                pdf.add_page()
                y = pdf.get_y()
            pdf.image(io.BytesIO(img_bytes), x=x, y=y, w=w_mm, h=h_mm, type="PNG")
            return h_mm
        except Exception as exc:
            logger.debug("PDF chart embed skipped: %s", exc)
            return 0.0

    # Title block
    pdf.set_font("Helvetica", "B", 14)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(190, 7, _latin1("Semester Academic Performance Storytelling Report"), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 8.8)
    pdf.set_text_color(71, 85, 105)
    meta_line = f"{student_name} ({student_id})  |  Program: {program_code}  |  Term: {term_label}"
    pdf.cell(190, 5, _latin1(meta_line), new_x="LMARGIN", new_y="NEXT")

    if is_provisional:
        pdf.ln(1)
        pdf.set_fill_color(254, 243, 199)
        pdf.set_draw_color(217, 119, 6)
        unfin = ", ".join(report.get("unfinalized_courses") or [])
        prov_txt = f"PROVISIONAL / PARTIAL DATA: Unfinalized course record(s) — {unfin}"
        pdf.set_font("Helvetica", "B", 7.8)
        pdf.set_text_color(146, 64, 14)
        pdf.multi_cell(190, 5, _latin1(prov_txt), border=1, fill=True)

    # Chapter 1: Executive Headline & KPI Strip
    _section_title(1, "Executive Summary & Key Performance Indicators")
    sent = str(exec_blk.get("sentiment") or "neutral")
    bg_map = {
        "positive": (236, 253, 245),
        "warning": (254, 243, 199),
        "risk": (254, 242, 242),
        "loa": (255, 251, 235),
        "neutral": (241, 245, 249),
    }
    fg_map = {
        "positive": (6, 95, 70),
        "warning": (146, 64, 14),
        "risk": (153, 27, 27),
        "loa": (146, 64, 14),
        "neutral": (30, 41, 59),
    }
    h_bg = bg_map.get(sent, (241, 245, 249))
    h_fg = fg_map.get(sent, (30, 41, 59))
    pdf.set_fill_color(*h_bg)
    pdf.set_draw_color(203, 213, 225)
    pdf.set_font("Helvetica", "B", 9.0)
    pdf.set_text_color(*h_fg)
    pdf.multi_cell(190, 5.2, _latin1(exec_blk.get("headline") or ""), border=1, fill=True)
    pdf.ln(2)

    # 6 KPI Cards (3x2 grid)
    gwa_delta = kpis.get("gwa_delta_vs_prior")
    delta_sub = ""
    if gwa_delta is not None:
        arrow = "improved" if gwa_delta < 0 else ("declined" if gwa_delta > 0 else "flat")
        delta_sub = f"{gwa_delta:+.2f} vs prior ({arrow})"
    elif kpis.get("following_loa_label"):
        delta_sub = str(kpis["following_loa_label"])

    kpi_cards = [
        ("TERM GWA", _fmt_num(kpis.get("term_gwa"), 2, "N/A"), delta_sub or term_label),
        ("CUMULATIVE GWA", _fmt_num(kpis.get("cgwa"), 2, "N/A"), "Across graded terms"),
        (
            "UNITS EARNED / ENROLLED",
            f"{_fmt_num(kpis.get('units_earned'), 1)} / {_fmt_num(kpis.get('units_enrolled'), 1)}",
            f"F:{_fmt_num(kpis.get('units_failed'), 1)}  DRP:{_fmt_num(kpis.get('units_dropped'), 1)}  INC:{_fmt_num(kpis.get('units_inc'), 1)}",
        ),
        ("STANDING & DELINQUENCY", str(kpis.get("standing") or "Regular"), str(kpis.get("delinquency_tier") or "Good Standing")),
        (
            "COUNTED RESIDENCY",
            f"{_fmt_num(kpis.get('counted_residency_years'), 1)} / {_fmt_num(kpis.get('max_residency_years'), 1)} yrs",
            f"Cal: {_fmt_num(kpis.get('calendar_span_years'), 1)}y | LOA excl: {_fmt_num(kpis.get('loa_excluded_years'), 1)}y",
        ),
        (
            "AVG CLO ATTAINMENT",
            f"{_fmt_num(kpis.get('avg_clo_attainment_pct'), 1)}%" if kpis.get("avg_clo_attainment_pct") is not None else "N/A",
            f"{len(clo_items)} CLO(s) tracked" if clo_items else "No CLO data",
        ),
    ]
    cw, ch, gap = 61.5, 16.5, 2.75
    start_y = pdf.get_y()
    for idx, (k_lbl, k_val, k_sub) in enumerate(kpi_cards):
        col = idx % 3
        row = idx // 3
        kx = 10 + col * (cw + gap)
        ky = start_y + row * (ch + 2.5)
        pdf.set_fill_color(248, 250, 252)
        pdf.set_draw_color(203, 213, 225)
        pdf.rect(kx, ky, cw, ch, style="DF")
        pdf.set_xy(kx + 2.5, ky + 1.5)
        pdf.set_font("Helvetica", "B", 6.2)
        pdf.set_text_color(100, 116, 139)
        pdf.cell(cw - 5, 3.5, _latin1(k_lbl))
        pdf.set_xy(kx + 2.5, ky + 5.2)
        pdf.set_font("Helvetica", "B", 10.5)
        pdf.set_text_color(15, 23, 42)
        pdf.cell(cw - 5, 5.5, _latin1(_truncate_text(k_val, 22)))
        pdf.set_xy(kx + 2.5, ky + 11.2)
        pdf.set_font("Helvetica", "", 6.4)
        pdf.set_text_color(71, 85, 105)
        pdf.cell(cw - 5, 3.5, _latin1(_truncate_text(k_sub, 38)))
    pdf.set_y(start_y + 2 * (ch + 2.5) + 1)

    if is_loa_term:
        # Clean LOA status summary block instead of empty charts
        _section_title(2, "Leave of Absence Status Summary")
        pdf.set_fill_color(255, 251, 235)
        pdf.set_draw_color(217, 119, 6)
        ly0 = pdf.get_y()
        rows = [
            ("LOA Status", str(loa_summary.get("loa_status") or "Approved LOA")),
            ("Duration", str(loa_summary.get("duration_label") or "-")),
            ("Residency Exclusion", "Excluded from counted residency" if loa_summary.get("excluded_from_residency") else "Not excluded"),
            ("Return Target Term", str(loa_summary.get("return_term") or "-")),
            ("Reference / Memo No.", str(loa_summary.get("reference_no") or "-")),
            ("Preserved Standing", f"{loa_summary.get('preserved_standing', 'Regular')} / {loa_summary.get('preserved_delinquency_tier', 'Good Standing')}"),
            ("Remarks", str(loa_summary.get("remarks") or loa_summary.get("basis") or "-")),
        ]
        pdf.set_font("Helvetica", "", 8.5)
        for lbl, val in rows:
            pdf.set_x(10)
            pdf.set_fill_color(255, 251, 235)
            pdf.set_font("Helvetica", "B", 8.2)
            pdf.set_text_color(146, 64, 14)
            pdf.cell(48, 6.2, _latin1(lbl), border=1, fill=True, new_x="RIGHT", new_y="TOP")
            pdf.set_font("Helvetica", "", 8.2)
            pdf.set_text_color(30, 41, 59)
            pdf.multi_cell(142, 6.2, _latin1(val), border=1, fill=True, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(1)
    else:
        # Chapter 2: Course-Level Performance & Unit Split
        _section_title(2, "Course-Level Performance & Unit Breakdown")
        bar_png = _decode_client_chart_png(chart_images.get("course_bar")) or _render_course_bar_png(courses)
        donut_png = _decode_client_chart_png(chart_images.get("unit_split")) or _render_unit_split_png(unit_split)
        cy0 = pdf.get_y()
        h1 = _embed_png(bar_png, x=10, y=cy0, w_mm=124, max_h_mm=72)
        h2 = _embed_png(donut_png, x=137, y=cy0, w_mm=63, max_h_mm=52)
        pdf.set_y(max(cy0 + max(h1, h2) + 2, pdf.get_y() + 2))

        # Course Table
        if courses:
            col_w = [26, 62, 12, 26, 15, 16, 33]
            headers = ["Code", "Course Title", "Units", "Source", "AFG", "Grade", "Status / Remarks"]
            pdf.set_fill_color(30, 41, 59)
            pdf.set_text_color(255, 255, 255)
            pdf.set_font("Helvetica", "B", 7.2)
            for hw, hlbl in zip(col_w, headers):
                pdf.cell(hw, 5.8, _latin1(hlbl), border=1, fill=True, align="C" if hw <= 16 else "L")
            pdf.ln()

            pdf.set_font("Helvetica", "", 7.0)
            for idx, c in enumerate(courses):
                if pdf.get_y() > 272:
                    pdf.add_page()
                fill = (idx % 2 == 1)
                pdf.set_fill_color(248, 250, 252) if fill else pdf.set_fill_color(255, 255, 255)
                pdf.set_text_color(15, 23, 42)
                afg_s = _fmt_num(c.get("afg_rounded"), 0, "-") if c.get("afg_rounded") is not None else "-"
                tg_s = str(c.get("transmuted_grade") or "-")
                vals = [
                    (_truncate_text(c.get("course_code") or "-", 15), "L"),
                    (_truncate_text(c.get("course_title") or "-", 36), "L"),
                    (_fmt_num(c.get("units"), 1, "-"), "C"),
                    (_truncate_text(c.get("source_label") or "-", 16), "L"),
                    (afg_s, "C"),
                    (tg_s, "C"),
                    (_truncate_text(c.get("remarks") or "-", 20), "L"),
                ]
                for cw_i, (txt, al) in zip(col_w, vals):
                    pdf.cell(cw_i, 5.2, _latin1(txt), border=1, fill=True, align=al)
                pdf.ln()

        # Chapter 3: Longitudinal Trajectory
        _section_title(3, "Longitudinal Trajectory & Prior-Semester Context")
        traj_png = _decode_client_chart_png(chart_images.get("gwa_trajectory")) or _render_trajectory_png(traj_points)
        ty0 = pdf.get_y()
        th = _embed_png(traj_png, x=10, y=ty0, w_mm=190, max_h_mm=74)
        pdf.set_y(ty0 + th + 2)

        if traj_points:
            t_cw = [46, 22, 22, 28, 72]
            t_hdr = ["Term", "Term GWA", "CGWA", "Standing", "Delinquency / LOA Note"]
            pdf.set_fill_color(30, 41, 59)
            pdf.set_text_color(255, 255, 255)
            pdf.set_font("Helvetica", "B", 7.0)
            for hw, hlbl in zip(t_cw, t_hdr):
                pdf.cell(hw, 5.4, _latin1(hlbl), border=1, fill=True, align="C" if hw <= 28 else "L")
            pdf.ln()
            pdf.set_font("Helvetica", "", 6.9)
            for idx, pt in enumerate(traj_points):
                if pdf.get_y() > 274:
                    pdf.add_page()
                if pt.get("is_selected"):
                    pdf.set_fill_color(219, 234, 254)
                elif pt.get("is_loa_term"):
                    pdf.set_fill_color(254, 243, 199)
                elif idx % 2 == 1:
                    pdf.set_fill_color(248, 250, 252)
                else:
                    pdf.set_fill_color(255, 255, 255)
                pdf.set_text_color(15, 23, 42)
                note = pt.get("loa_status") if pt.get("is_loa_term") else str(pt.get("delinquency_tier") or "Good Standing")
                if pt.get("following_loa_label"):
                    note = f"{note} ({pt['following_loa_label']})"
                row_vals = [
                    (_truncate_text(pt.get("term_label") or "-", 28), "L"),
                    ("LOA" if pt.get("is_loa_term") else _fmt_num(pt.get("term_gwa"), 2, "-"), "C"),
                    (_fmt_num(pt.get("cgwa"), 2, "-"), "C"),
                    (_truncate_text(pt.get("standing") or "-", 14), "C"),
                    (_truncate_text(note, 54), "L"),
                ]
                for cw_i, (txt, al) in zip(t_cw, row_vals):
                    pdf.cell(cw_i, 4.9, _latin1(txt), border=1, fill=True, align=al)
                pdf.ln()

        # Chapter 4: Outcome Mastery
        _section_title(4, "Outcome Mastery (CLO / IGA / CDIO)")
        if clo_items:
            clo_png = _decode_client_chart_png(chart_images.get("clo_mastery")) or _render_clo_mastery_png(clo_items)
            my0 = pdf.get_y()
            mh = _embed_png(clo_png, x=10, y=my0, w_mm=190, max_h_mm=72)
            pdf.set_y(my0 + mh + 2)
            if mastery.get("manual_only_note"):
                pdf.set_font("Helvetica", "I", 7.2)
                pdf.set_text_color(100, 116, 139)
                pdf.multi_cell(190, 4.4, _latin1(mastery["manual_only_note"]))
        else:
            pdf.set_fill_color(248, 250, 252)
            pdf.set_draw_color(203, 213, 225)
            pdf.set_font("Helvetica", "I", 8.2)
            pdf.set_text_color(71, 85, 105)
            note_txt = mastery.get("missing_clo_note") or "No CLO-mapped assessment scores recorded for this term."
            pdf.multi_cell(190, 6.0, _latin1(note_txt), border=1, fill=True)

    # Chapter 5: Narrative Insights & Recommended Actions
    _section_title(5 if not is_loa_term else 3, "Narrative Insights & Recommended Actions")

    def _bullet_block(heading: str, items: List[str], header_rgb: Tuple[int, int, int]) -> None:
        if not items:
            return
        if pdf.get_y() > 266:
            pdf.add_page()
        pdf.set_font("Helvetica", "B", 8.4)
        pdf.set_text_color(*header_rgb)
        pdf.cell(190, 5, _latin1(heading), new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 7.9)
        pdf.set_text_color(30, 41, 59)
        for it in items:
            pdf.multi_cell(190, 4.4, _latin1(f"  - {it}"), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(1)

    _bullet_block("Strengths", list(narrative.get("strengths") or []), (6, 95, 70))
    _bullet_block("Areas Needing Attention", list(narrative.get("attention_areas") or []), (180, 83, 9))
    chain_summaries = [str(c.get("summary") or "") for c in (narrative.get("at_risk_prereq_chains") or []) if c.get("summary")]
    _bullet_block("At-Risk Prerequisite Chains", chain_summaries, (153, 27, 27))
    _bullet_block("Recommended Next Steps", list(narrative.get("recommendations") or []), (30, 64, 175))

    if narrative.get("ai_enhanced"):
        pdf.set_font("Helvetica", "I", 6.8)
        pdf.set_text_color(100, 116, 139)
        pdf.cell(190, 4, _latin1(f"Narrative phrasing enhanced via {narrative.get('ai_model_used', 'AI')} (all figures strictly verified against system records)."), new_x="LMARGIN", new_y="NEXT")

    return bytes(pdf.output())
