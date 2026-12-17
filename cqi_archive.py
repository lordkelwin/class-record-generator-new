"""
cqi_archive.py - Completed CQI Cycle Archival & 1-Year Revisit Evaluation Engine.

Automates the closed-loop OBE CQI archival and 1-year re-evaluation cycle:
  1. Dual-approval gate: archives a course cycle once BOTH Step 7 CLO Assessment
     Report (FM-USeP-MID-10) AND Step 8 CQI Plan are formally approved.
  2. Immutable baseline snapshot: stores baseline per-CLO attainment metrics and
     planned CQI recommended actions with deterministic ID `arch_<course_id>`
     and PST timestamps (+365 days revisit due).
  3. 1-Year Revisit trigger evaluation: marks an archive due when
     `now_pst.date() >= revisit_due_date` OR when a new offering with the same
     normalized `course_code` exists in a strictly newer `academic_year`.
  4. Side-by-side comparison: pairs immutable baseline CLO metrics against a
     new offering's live CLO attainment (`current_pct`, `delta_pct`, `improved`).
  5. Deduplicated Notification Bell dispatch (`event_type="cqi_revisit_due"`).
"""

import copy
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import db_persistence
import time_utils

logger = logging.getLogger(__name__)

APPROVED_CQI_PLAN_STATUSES = {"approved", "approved_scheduled", "verified"}
VALID_ACTION_IMPLEMENTATION_STATUSES = {
    "Implemented",
    "Partially Implemented",
    "Not Implemented",
    "Pending",
}
VALID_OVERALL_REVISIT_STATUSES = {
    "Pending",
    "Due",
    "In Progress",
    "Completed",
}


def normalize_course_code(code: Any) -> str:
    return re.sub(r"\s+", " ", str(code or "").strip().upper())


def normalize_program_code(prog: Any) -> str:
    p = str(prog or "").strip().upper()
    if p.startswith("BS") and len(p) > 2 and p not in ("BSGEO",):
        return p[2:]
    return p


def _extract_semester_ay_parts(raw_sem_ay: Any, explicit_ay: Any = None, explicit_sem: Any = None) -> Tuple[str, str]:
    """Extracts (academic_year, semester) cleanly without inventing defaults on empty strings."""
    ay_str = str(explicit_ay or "").strip()
    sem_str = str(explicit_sem or "").strip()
    text = str(raw_sem_ay or "").strip()
    if ay_str and sem_str:
        return ay_str, sem_str
    if not text:
        return ay_str, sem_str

    if not ay_str:
        m_yr = re.search(r"(\d{4}\s*[-–/]\s*\d{4})", text)
        if m_yr:
            clean_yr = re.sub(r"\s+", "", m_yr.group(1)).replace("–", "-").replace("/", "-")
            ay_str = f"A.Y. {clean_yr}"
        else:
            m_single = re.search(r"\b(20\d{2})\b", text)
            if m_single:
                y1 = int(m_single.group(1))
                ay_str = f"A.Y. {y1}-{y1 + 1}"

    if not sem_str:
        low = text.lower()
        if "1st" in low or "first" in low or ("1" in low and "sem" in low):
            sem_str = "1st Semester"
        elif "2nd" in low or "second" in low or ("2" in low and "sem" in low):
            sem_str = "2nd Semester"
        elif "3rd" in low or "third" in low:
            sem_str = "3rd Trimester"
        elif "summer" in low or "midyear" in low or "mid-year" in low:
            sem_str = "Summer / Midyear"

    return ay_str, sem_str


def _extract_ay_start_year(raw_text: Any) -> Optional[int]:
    text = str(raw_text or "").strip()
    if not text:
        return None
    m_pair = re.search(r"(20\d{2})\s*[-–/]\s*(20\d{2})", text)
    if m_pair:
        return int(m_pair.group(1))
    m_single = re.search(r"\b(20\d{2})\b", text)
    if m_single:
        return int(m_single.group(1))
    return None


def is_clo_report_approved(doc: Optional[Dict[str, Any]]) -> bool:
    """Returns True iff `clo_report_workflow.status == 'approved'` or `approved is True`."""
    if not isinstance(doc, dict):
        return False
    clo_wf = doc.get("clo_report_workflow")
    if not isinstance(clo_wf, dict):
        bp = doc.get("blueprint")
        if isinstance(bp, dict):
            clo_wf = bp.get("_clo_report_workflow")
    if not isinstance(clo_wf, dict):
        return False
    status = str(clo_wf.get("status") or "").strip().lower()
    return status == "approved" or (clo_wf.get("approved") is True)


def is_cqi_plan_approved(
    cqi_plan: Optional[Dict[str, Any]],
    doc: Optional[Dict[str, Any]] = None,
) -> bool:
    """Returns True iff CQI Plan status is in ('approved', 'approved_scheduled', 'verified')."""
    plan_obj = cqi_plan if isinstance(cqi_plan, dict) else None
    if (plan_obj is None or not str(plan_obj.get("status") or "").strip()) and isinstance(doc, dict):
        bp = doc.get("blueprint")
        if isinstance(bp, dict) and isinstance(bp.get("cqi_plan"), dict):
            plan_obj = bp.get("cqi_plan")
    if not isinstance(plan_obj, dict):
        return False
    status = str(plan_obj.get("status") or "").strip().lower()
    return status in APPROVED_CQI_PLAN_STATUSES


def _extract_baseline_clo_metrics(
    doc: Dict[str, Any],
    cqi_plan: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Extracts immutable baseline per-CLO attainment metrics for the archived cycle."""
    metrics: List[Dict[str, Any]] = []
    try:
        import clo_narrative_engine
        clo_metrics, _, _ = clo_narrative_engine.compute_clo_metrics(doc)
        for row in (clo_metrics or []):
            co_id = str(row.get("co_id") or "").strip().upper()
            if not co_id:
                continue
            target_pct = float(row.get("target_class_pass_pct") if row.get("target_class_pass_pct") is not None else 50.0)
            target_score_pct = float(row.get("target_score_pct") if row.get("target_score_pct") is not None else 75.0)
            pass_pct = float(row.get("pass_pct") if row.get("pass_pct") is not None else 0.0)
            metrics.append({
                "co_id": co_id,
                "clo_id": co_id,
                "description": str(row.get("description") or "").strip(),
                "pgo_code": str(row.get("pgo_code") or "").strip(),
                "performance_indicator": str(row.get("performance_indicator") or "").strip(),
                "target_pct": round(target_pct, 2),
                "target_score_pct": round(target_score_pct, 2),
                "attainment_pct": round(pass_pct, 2),
                "baseline_pct": round(pass_pct, 2),
                "weighted_avg_pct": round(float(row.get("weighted_avg_pct") or 0.0), 2),
                "attained": bool(row.get("attained")),
                "passed_count": int(row.get("passed_count") or 0),
                "total_students": int(row.get("total_students") or 0),
                "scored_students": int(row.get("scored_students") or 0),
                "has_scores": bool(row.get("has_scores")),
            })
    except Exception as exc:
        logger.debug("clo_narrative_engine.compute_clo_metrics fallback in cqi_archive: %s", exc)

    if not metrics and isinstance(cqi_plan, dict):
        synth = cqi_plan.get("synthesis") if isinstance(cqi_plan.get("synthesis"), dict) else {}
        for corr in (synth.get("clo_correlations") or []):
            if not isinstance(corr, dict):
                continue
            co_id = str(corr.get("co_id") or "").strip().upper()
            if not co_id:
                continue
            att_pct = corr.get("direct_attainment_pct")
            att_val = round(float(att_pct), 2) if att_pct is not None else 0.0
            tgt_val = round(float(corr.get("cohort_target_pct") or 50.0), 2)
            metrics.append({
                "co_id": co_id,
                "clo_id": co_id,
                "description": str(corr.get("description") or "").strip(),
                "pgo_code": str(corr.get("pgo") or "").strip(),
                "performance_indicator": str(corr.get("pi") or "").strip(),
                "target_pct": tgt_val,
                "target_score_pct": round(float(corr.get("degree_target") or 75.0), 2),
                "attainment_pct": att_val,
                "baseline_pct": att_val,
                "weighted_avg_pct": round(float(corr.get("direct_avg_grade") or 0.0), 2),
                "attained": bool(corr.get("direct_passed")),
                "passed_count": 0,
                "total_students": 0,
                "scored_students": 0,
                "has_scores": att_pct is not None,
            })

    if not metrics:
        bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
        for co in (bp.get("course_outcomes") or []):
            if not isinstance(co, dict):
                continue
            co_id = str(co.get("co_id") or "").strip().upper()
            if not co_id:
                continue
            tgt_val = round(float(co.get("target_class_pass_pct") or co.get("target_pct") or 50.0), 2)
            deg_val = round(float(co.get("target_score_pct") or co.get("degree_target") or 75.0), 2)
            metrics.append({
                "co_id": co_id,
                "clo_id": co_id,
                "description": str(co.get("description") or "").strip(),
                "pgo_code": str(co.get("pgo_code") or co.get("program_outcomes") or "").strip(),
                "performance_indicator": str(co.get("performance_indicator") or "").strip(),
                "target_pct": tgt_val,
                "target_score_pct": deg_val,
                "attainment_pct": 0.0,
                "baseline_pct": 0.0,
                "weighted_avg_pct": 0.0,
                "attained": False,
                "passed_count": 0,
                "total_students": 0,
                "scored_students": 0,
                "has_scores": False,
            })

    return metrics


def _extract_recommended_actions(
    doc: Dict[str, Any],
    cqi_plan: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Extracts structured recommended CQI actions with initial implementation_status='Pending'."""
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    bp_cqi = bp.get("cqi_plan") if isinstance(bp.get("cqi_plan"), dict) else {}
    plan = cqi_plan if isinstance(cqi_plan, dict) else bp_cqi

    explicit_actions = plan.get("recommended_actions") or bp_cqi.get("recommended_actions")
    if isinstance(explicit_actions, list) and explicit_actions:
        cleaned: List[Dict[str, Any]] = []
        for idx, item in enumerate(explicit_actions, 1):
            if not isinstance(item, dict):
                continue
            cleaned.append({
                "action_id": str(item.get("action_id") or f"act_{idx}").strip(),
                "clo_id": str(item.get("clo_id") or "ALL").strip(),
                "planned_action": str(item.get("planned_action") or "").strip(),
                "target_outcome": str(item.get("target_outcome") or "").strip(),
                "implementation_status": (
                    item.get("implementation_status")
                    if item.get("implementation_status") in VALID_ACTION_IMPLEMENTATION_STATUSES
                    else "Pending"
                ),
                "effectiveness_notes": str(item.get("effectiveness_notes") or "").strip(),
            })
        if cleaned:
            return cleaned

    targeted_clos = plan.get("targeted_clos") or bp_cqi.get("targeted_clos") or []
    default_clo = ", ".join(str(c).strip().upper() for c in targeted_clos if str(c).strip()) or "ALL"

    raw_action_plan = str(plan.get("action_plan") or bp_cqi.get("action_plan") or "").strip()
    raw_kpis = str(plan.get("target_kpis") or bp_cqi.get("target_kpis") or "").strip()
    kpi_lines = [
        re.sub(r"^[\-\*\•\d\.\)\s]+", "", ln).strip()
        for ln in raw_kpis.splitlines()
        if ln.strip()
    ]
    default_target = kpi_lines[0] if kpi_lines else raw_kpis

    actions: List[Dict[str, Any]] = []
    if raw_action_plan:
        lines = [ln.strip() for ln in raw_action_plan.splitlines() if ln.strip()]
        for idx, ln in enumerate(lines, 1):
            clean_line = re.sub(r"^(?:\d+[\.\)]\s*|[\-\*\•]\s*)", "", ln).strip()
            if not clean_line:
                continue
            clo_matches = re.findall(r"\b(?:CLO|CO)\s*\d+\b", clean_line, flags=re.IGNORECASE)
            norm_clos = []
            for m in clo_matches:
                tok = re.sub(r"\s+", "", m.upper()).replace("CLO", "CO")
                if tok not in norm_clos:
                    norm_clos.append(tok)
            clo_id = ", ".join(norm_clos) if norm_clos else default_clo
            target_out = kpi_lines[idx - 1] if (idx - 1) < len(kpi_lines) else default_target
            actions.append({
                "action_id": f"act_{idx}",
                "clo_id": clo_id,
                "planned_action": clean_line,
                "target_outcome": target_out,
                "implementation_status": "Pending",
                "effectiveness_notes": "",
            })

    if not actions:
        clo_rep = bp.get("clo_report") if isinstance(bp.get("clo_report"), dict) else {}
        actions_by_clo = clo_rep.get("actions_needed_by_clo") or {}
        if isinstance(actions_by_clo, dict):
            idx = 1
            for co_id, act_text in actions_by_clo.items():
                txt = str(act_text or "").strip()
                if not txt:
                    continue
                actions.append({
                    "action_id": f"act_{idx}",
                    "clo_id": str(co_id).strip().upper(),
                    "planned_action": txt,
                    "target_outcome": default_target,
                    "implementation_status": "Pending",
                    "effectiveness_notes": "",
                })
                idx += 1

    return actions


def _empty_evidence_index() -> Dict[str, Any]:
    return {
        "by_clo": {},
        "by_cdio": {},
        "by_iga": {},
        "by_assessment_key": {},
        "uploaded_items": [],
        "missing_items": [],
        "stats": {
            "total_slots": 0,
            "uploaded_slots": 0,
            "pending_slots": 0,
            "completion_pct": 0.0,
            "total_files": 0,
        },
    }


def _load_assessment_evidence_index(
    doc: Optional[Dict[str, Any]],
    assessment_uploads: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    if not isinstance(doc, dict):
        return _empty_evidence_index()
    preloaded = assessment_uploads
    if preloaded is None:
        if isinstance(doc.get("assessment_uploads"), list):
            preloaded = doc.get("assessment_uploads")
        else:
            bp = doc.get("blueprint")
            if isinstance(bp, dict) and isinstance(bp.get("assessment_uploads"), list):
                preloaded = bp.get("assessment_uploads")
    try:
        import assessment_uploads_engine
        if preloaded is not None:
            idx = assessment_uploads_engine.build_assessment_evidence_index(doc, uploads=preloaded)
        else:
            idx = assessment_uploads_engine.build_assessment_evidence_index(doc)
        if isinstance(idx, dict):
            return idx
    except Exception as exc:
        logger.debug("Assessment uploads evidence unavailable in cqi_archive: %s", exc)
    return _empty_evidence_index()


def _extract_immutable_assessment_evidence(
    doc: Optional[Dict[str, Any]],
    assessment_uploads: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Captures immutable assessment upload snapshots and coverage stats for an archived cycle
    or comparison offering. Always non-blocking when zero uploads exist.
    """
    idx = _load_assessment_evidence_index(doc, assessment_uploads=assessment_uploads)
    raw_stats = idx.get("stats") if isinstance(idx.get("stats"), dict) else {}
    coverage = {
        "total_slots": int(raw_stats.get("total_slots") or 0),
        "uploaded_slots": int(raw_stats.get("uploaded_slots") or 0),
        "pending_slots": int(raw_stats.get("pending_slots") or 0),
        "completion_pct": float(raw_stats.get("completion_pct") or 0.0),
        "total_files": int(raw_stats.get("total_files") or 0),
    }

    def _item_key(u: Dict[str, Any]) -> Any:
        uid = str(u.get("upload_id") or "").strip()
        if uid:
            return ("id", uid)
        return (
            "tup",
            str(u.get("assessment_key") or "").strip(),
            str(u.get("filename") or "").strip(),
            str(u.get("item_id") or "").strip(),
        )

    clos_by_k: Dict[Any, List[str]] = {}
    cdio_by_k: Dict[Any, List[str]] = {}
    iga_by_k: Dict[Any, List[str]] = {}
    def _unwrap_bucket_items(val: Any) -> List[Dict[str, Any]]:
        if isinstance(val, dict):
            raw = val.get("files") or val.get("uploaded_items") or []
            return [x for x in raw if isinstance(x, dict)]
        if isinstance(val, list):
            return [x for x in val if isinstance(x, dict)]
        return []

    for bucket_name, target_map in (("by_clo", clos_by_k), ("by_cdio", cdio_by_k), ("by_iga", iga_by_k)):
        bucket = idx.get(bucket_name)
        if not isinstance(bucket, dict):
            continue
        for code, items in bucket.items():
            code_str = str(code or "").strip()
            if not code_str:
                continue
            for u in _unwrap_bucket_items(items):
                k = _item_key(u)
                lst = target_map.setdefault(k, [])
                if code_str not in lst:
                    lst.append(code_str)

    linked: List[Dict[str, Any]] = []
    seen = set()
    candidates: List[Dict[str, Any]] = [
        u for u in (idx.get("uploaded_items") or []) if isinstance(u, dict)
    ]
    if not candidates:
        for bucket_name in ("by_clo", "by_cdio", "by_iga", "by_assessment_key"):
            bucket = idx.get(bucket_name)
            if isinstance(bucket, dict):
                for items in bucket.values():
                    candidates.extend(_unwrap_bucket_items(items))

    for u in candidates:
        k = _item_key(u)
        if k in seen:
            continue
        seen.add(k)

        aligned_clos: List[str] = []
        for c in list(u.get("aligned_clos") or []) + clos_by_k.get(k, []):
            cs = str(c or "").strip().upper()
            if cs and cs not in aligned_clos:
                aligned_clos.append(cs)

        aligned_cdio: List[str] = []
        for c in list(u.get("aligned_cdio") or []) + cdio_by_k.get(k, []):
            cs = str(c or "").strip()
            if cs and cs not in aligned_cdio:
                aligned_cdio.append(cs)

        aligned_iga: List[str] = []
        for c in list(u.get("aligned_iga") or []) + iga_by_k.get(k, []):
            cs = str(c or "").strip().upper()
            if cs and cs not in aligned_iga:
                aligned_iga.append(cs)

        raw_snippet = str(u.get("context_snippet") or u.get("extracted_context") or "").strip()
        clean_snippet = " ".join(raw_snippet.split())
        if len(clean_snippet) > 200:
            clean_snippet = clean_snippet[:197].rstrip() + "..."

        linked.append({
            "upload_id": str(u.get("upload_id") or "").strip(),
            "assessment_key": str(u.get("assessment_key") or "").strip(),
            "item_id": str(u.get("item_id") or "").strip(),
            "assessment_code": str(u.get("assessment_code") or "").strip(),
            "assessment_type": str(u.get("assessment_type") or "").strip(),
            "term": str(u.get("term") or "").strip(),
            "title": str(u.get("title") or "").strip(),
            "filename": str(u.get("filename") or "").strip(),
            "aligned_clos": aligned_clos,
            "aligned_cdio": aligned_cdio,
            "aligned_iga": aligned_iga,
            "uploaded_at_display": str(u.get("uploaded_at_display") or "").strip(),
            "context_snippet": clean_snippet,
            "download_url": str(u.get("download_url") or "").strip(),
        })

    return linked, coverage


def maybe_archive_completed_cycle(
    doc: Optional[Dict[str, Any]],
    cqi_plan: Optional[Dict[str, Any]] = None,
    assessment_uploads: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Idempotently archives a completed CQI cycle when BOTH Step 7 CLO Assessment Report
    and Step 8 CQI Plan are approved. Returns the existing or newly created archive
    record, or None if dual-approval is not yet satisfied.
    """
    if not isinstance(doc, dict):
        return None
    course_id = str(doc.get("id") or doc.get("course_id") or "").strip()
    if not course_id:
        return None

    if cqi_plan is None:
        cqi_plan = db_persistence.get_cqi_plan_db(course_id)
        if cqi_plan is None:
            bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
            if isinstance(bp.get("cqi_plan"), dict):
                cqi_plan = bp.get("cqi_plan")

    if not is_clo_report_approved(doc):
        return None
    if not is_cqi_plan_approved(cqi_plan, doc=doc):
        return None

    archive_id = f"arch_{course_id}"
    existing = (
        db_persistence.get_archived_cqi_cycle_db(archive_id)
        or db_persistence.get_archived_cqi_cycle_by_course_db(course_id)
    )
    if existing:
        if "linked_assessment_evidence" not in existing or "evidence_coverage" not in existing:
            ev_list, ev_cov = _extract_immutable_assessment_evidence(doc, assessment_uploads=assessment_uploads)
            existing.setdefault("linked_assessment_evidence", ev_list)
            existing.setdefault("evidence_coverage", ev_cov)
        return existing

    archived_at = time_utils.now_iso()
    base_dt = time_utils.parse_manila_dt(archived_at) or time_utils.now_manila()
    due_dt = base_dt + timedelta(days=365)
    revisit_due_at = due_dt.isoformat(timespec="seconds")
    revisit_due_date = due_dt.strftime("%Y-%m-%d")

    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    plan = cqi_plan if isinstance(cqi_plan, dict) else (bp.get("cqi_plan") if isinstance(bp.get("cqi_plan"), dict) else {})

    sem_ay_raw = (
        doc.get("semester_ay")
        or meta.get("semester_ay")
        or plan.get("semester_ay")
        or ""
    )
    academic_year, semester = _extract_semester_ay_parts(
        sem_ay_raw,
        explicit_ay=doc.get("academic_year") or meta.get("academic_year"),
        explicit_sem=doc.get("semester") or meta.get("semester"),
    )

    clo_wf = doc.get("clo_report_workflow") if isinstance(doc.get("clo_report_workflow"), dict) else (bp.get("_clo_report_workflow") or {})
    baseline_metrics = _extract_baseline_clo_metrics(doc, cqi_plan=plan)
    recommended_actions = _extract_recommended_actions(doc, cqi_plan=plan)
    linked_evidence, evidence_coverage = _extract_immutable_assessment_evidence(
        doc, assessment_uploads=assessment_uploads
    )

    record = {
        "archive_id": archive_id,
        "course_id": course_id,
        "course_code": str(doc.get("course_code") or meta.get("course_code") or plan.get("course_code") or "").strip(),
        "course_title": str(doc.get("course_title") or meta.get("course_title") or plan.get("course_title") or "").strip(),
        "program": str(plan.get("program_code") or doc.get("program_code") or meta.get("program_code") or doc.get("program") or "EE").strip(),
        "section": str(doc.get("section") or meta.get("section") or plan.get("section") or "").strip(),
        "academic_year": academic_year,
        "semester": semester,
        "faculty_username": str(doc.get("owner") or plan.get("faculty_username") or "").strip(),
        "faculty_name": str(doc.get("faculty_name") or meta.get("faculty_name") or plan.get("faculty_name") or doc.get("owner") or "").strip(),
        "clo_report_approved_at": clo_wf.get("approved_at"),
        "clo_report_approved_by": clo_wf.get("approved_by") or clo_wf.get("approved_by_name"),
        "cqi_plan_approved_at": plan.get("reviewed_at") or plan.get("approved_at"),
        "cqi_plan_approved_by": plan.get("reviewed_by") or plan.get("reviewed_by_name") or plan.get("approved_by"),
        "archived_at": archived_at,
        "revisit_due_at": revisit_due_at,
        "revisit_due_date": revisit_due_date,
        "baseline_clo_metrics": baseline_metrics,
        "recommended_actions": recommended_actions,
        "linked_assessment_evidence": linked_evidence,
        "evidence_coverage": evidence_coverage,
        "overall_revisit_status": "Pending",
        "overall_effectiveness_summary": "",
        "revisit_reminder_sent_at": None,
        "revisit_evaluated_by": None,
        "revisit_evaluated_at": None,
    }
    saved = db_persistence.save_archived_cqi_cycle_db(record)
    if isinstance(saved, dict):
        saved.setdefault("linked_assessment_evidence", linked_evidence)
        saved.setdefault("evidence_coverage", evidence_coverage)
    return saved


def evaluate_archive_revisit_due(
    archive_rec: Dict[str, Any],
    all_courses: Optional[Iterable[Dict[str, Any]]] = None,
    now_dt: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Evaluates whether an archived CQI cycle is due for its 1-year revisit in PST.
    Marks `is_revisit_due=True` (when `overall_revisit_status != 'Completed'`) if:
      - `now_dt.date() >= revisit_due_date`, OR
      - another course offering with the same normalized `course_code` exists in a
        strictly newer `academic_year`.
    """
    out = copy.deepcopy(archive_rec) if isinstance(archive_rec, dict) else {}
    cur_dt = time_utils.parse_manila_dt(now_dt) if now_dt is not None else time_utils.now_manila()
    if cur_dt is None:
        cur_dt = time_utils.now_manila()

    due_raw = out.get("revisit_due_at") or out.get("revisit_due_date") or ""
    due_dt = time_utils.parse_manila_dt(due_raw)
    if due_dt is None and out.get("archived_at"):
        arch_dt = time_utils.parse_manila_dt(out.get("archived_at"))
        if arch_dt is not None:
            due_dt = arch_dt + timedelta(days=365)

    days_until_due: Optional[int] = None
    if due_dt is not None:
        days_until_due = (due_dt.date() - cur_dt.date()).days

    overall_status = str(out.get("overall_revisit_status") or "Pending").strip()
    is_completed = (overall_status == "Completed")

    arch_cid = str(out.get("course_id") or "").strip()
    arch_code = normalize_course_code(out.get("course_code"))
    arch_ay_yr = _extract_ay_start_year(out.get("academic_year") or "")
    if arch_ay_yr is None and out.get("archived_at"):
        arch_dt_tmp = time_utils.parse_manila_dt(out.get("archived_at"))
        if arch_dt_tmp is not None:
            arch_ay_yr = arch_dt_tmp.year

    reoffering_course_id: Optional[str] = None
    reoffering_academic_year: Optional[str] = None
    reoffering_semester: Optional[str] = None
    newest_cand_yr = -1

    if arch_code and all_courses:
        for cdoc in all_courses:
            if not isinstance(cdoc, dict):
                continue
            c_cid = str(cdoc.get("id") or cdoc.get("course_id") or "").strip()
            if not c_cid or c_cid == arch_cid:
                continue
            bp = cdoc.get("blueprint") if isinstance(cdoc.get("blueprint"), dict) else {}
            meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
            c_code = normalize_course_code(cdoc.get("course_code") or meta.get("course_code"))
            if c_code != arch_code:
                continue
            c_sem_ay = (
                cdoc.get("semester_ay")
                or meta.get("semester_ay")
                or cdoc.get("academic_year")
                or meta.get("academic_year")
                or ""
            )
            c_ay, c_sem = _extract_semester_ay_parts(
                c_sem_ay,
                explicit_ay=cdoc.get("academic_year") or meta.get("academic_year"),
                explicit_sem=cdoc.get("semester") or meta.get("semester"),
            )
            c_yr = _extract_ay_start_year(c_ay or c_sem_ay)
            if arch_ay_yr is not None and c_yr is not None and c_yr > arch_ay_yr:
                if c_yr > newest_cand_yr:
                    newest_cand_yr = c_yr
                    reoffering_course_id = c_cid
                    reoffering_academic_year = c_ay or str(c_sem_ay).strip()
                    reoffering_semester = c_sem

    time_due = bool(due_dt is not None and cur_dt.date() >= due_dt.date())
    reoffering_due = bool(reoffering_course_id is not None)

    is_revisit_due = False
    trigger_reason = "Scheduled"
    if is_completed:
        is_revisit_due = False
        trigger_reason = "Completed"
    elif time_due and reoffering_due:
        is_revisit_due = True
        trigger_reason = f"1-Year Window Reached & Re-offered in {reoffering_academic_year}"
    elif reoffering_due:
        is_revisit_due = True
        trigger_reason = f"Re-offered in {reoffering_academic_year}"
    elif time_due:
        is_revisit_due = True
        trigger_reason = "1-Year Revisit Window Reached"

    out["is_revisit_due"] = is_revisit_due
    out["revisit_trigger_reason"] = trigger_reason
    out["days_until_due"] = days_until_due
    out["archived_at_display"] = time_utils.format_pst(out.get("archived_at") or "")
    out["revisit_due_display"] = (
        due_dt.strftime("%b %d, %Y PST")
        if due_dt is not None
        else str(out.get("revisit_due_date") or "")
    )
    out["reoffering_course_id"] = reoffering_course_id
    out["reoffering_academic_year"] = reoffering_academic_year
    out["reoffering_semester"] = reoffering_semester
    return out


def build_revisit_comparison(
    archive_rec: Dict[str, Any],
    current_course_doc: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Builds a side-by-side comparison pairing each immutable `baseline_clo_metrics` row
    with the new offering's live CLO attainment (`current_pct`, `delta_pct`, `improved`),
    plus `recommended_actions` with their implementation statuses.
    """
    current_by_clo: Dict[str, Dict[str, Any]] = {}
    current_meta: Optional[Dict[str, Any]] = None

    if isinstance(current_course_doc, dict):
        bp = current_course_doc.get("blueprint") if isinstance(current_course_doc.get("blueprint"), dict) else {}
        meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
        c_sem_ay = current_course_doc.get("semester_ay") or meta.get("semester_ay") or ""
        c_ay, c_sem = _extract_semester_ay_parts(
            c_sem_ay,
            explicit_ay=current_course_doc.get("academic_year") or meta.get("academic_year"),
            explicit_sem=current_course_doc.get("semester") or meta.get("semester"),
        )
        current_meta = {
            "course_id": str(current_course_doc.get("id") or current_course_doc.get("course_id") or "").strip(),
            "course_code": str(current_course_doc.get("course_code") or meta.get("course_code") or "").strip(),
            "course_title": str(current_course_doc.get("course_title") or meta.get("course_title") or "").strip(),
            "section": str(current_course_doc.get("section") or meta.get("section") or "").strip(),
            "academic_year": c_ay,
            "semester": c_sem,
            "semester_ay": str(c_sem_ay).strip(),
        }
        try:
            import clo_narrative_engine
            live_metrics, _, _ = clo_narrative_engine.compute_clo_metrics(current_course_doc)
            for m in (live_metrics or []):
                co_id = str(m.get("co_id") or "").strip().upper()
                if co_id:
                    current_by_clo[co_id] = m
        except Exception as exc:
            logger.debug("Live CLO comparison computation failed cleanly: %s", exc)

    clo_comparisons: List[Dict[str, Any]] = []
    for base in (archive_rec.get("baseline_clo_metrics") or []):
        if not isinstance(base, dict):
            continue
        co_id = str(base.get("co_id") or base.get("clo_id") or "").strip().upper()
        if not co_id:
            continue
        baseline_raw = base.get("attainment_pct")
        if baseline_raw is None:
            baseline_raw = base.get("baseline_pct")
        baseline_pct = round(float(baseline_raw), 2) if baseline_raw is not None else None
        target_pct = round(float(base.get("target_pct") if base.get("target_pct") is not None else 50.0), 2)

        cur_row = current_by_clo.get(co_id)
        current_pct: Optional[float] = None
        if cur_row is not None and (cur_row.get("has_scores") or int(cur_row.get("scored_students") or 0) > 0):
            current_pct = round(float(cur_row.get("pass_pct") or 0.0), 2)

        delta_pct: Optional[float] = None
        improved: Optional[bool] = None
        status = "Awaiting Current Scores"
        if baseline_pct is not None and current_pct is not None:
            delta_pct = round(current_pct - baseline_pct, 2)
            improved = bool(delta_pct > 0)
            if delta_pct > 0:
                status = "Improved"
            elif delta_pct == 0:
                status = "Maintained"
            else:
                status = "Declined"

        clo_comparisons.append({
            "co_id": co_id,
            "clo_id": co_id,
            "description": str(base.get("description") or "").strip(),
            "pgo_code": str(base.get("pgo_code") or "").strip(),
            "performance_indicator": str(base.get("performance_indicator") or "").strip(),
            "target_pct": target_pct,
            "baseline_pct": baseline_pct,
            "baseline_attained": bool(base.get("attained")),
            "current_pct": current_pct,
            "current_attained": bool(cur_row.get("attained")) if (cur_row and current_pct is not None) else None,
            "delta_pct": delta_pct,
            "improved": improved,
            "status": status,
        })

    current_evidence: List[Dict[str, Any]] = []
    current_evidence_coverage: Dict[str, Any] = copy.deepcopy(_empty_evidence_index()["stats"])
    if isinstance(current_course_doc, dict):
        current_evidence, current_evidence_coverage = _extract_immutable_assessment_evidence(current_course_doc)
        if current_meta is not None:
            current_meta["assessment_evidence"] = current_evidence
            current_meta["evidence_coverage"] = current_evidence_coverage

    if isinstance(archive_rec.get("linked_assessment_evidence"), list):
        baseline_evidence = copy.deepcopy(archive_rec.get("linked_assessment_evidence") or [])
        if isinstance(archive_rec.get("evidence_coverage"), dict):
            baseline_evidence_coverage = copy.deepcopy(archive_rec["evidence_coverage"])
        else:
            baseline_evidence_coverage = {
                "total_slots": len(baseline_evidence),
                "uploaded_slots": len(baseline_evidence),
                "pending_slots": 0,
                "completion_pct": 100.0 if baseline_evidence else 0.0,
                "total_files": len(baseline_evidence),
            }
    else:
        baseline_evidence = []
        baseline_evidence_coverage = copy.deepcopy(_empty_evidence_index()["stats"])
        arch_cid = str(archive_rec.get("course_id") or "").strip()
        if arch_cid:
            try:
                import courses_store
                arch_doc = courses_store.find_course(arch_cid)
                if isinstance(arch_doc, dict):
                    baseline_evidence, baseline_evidence_coverage = _extract_immutable_assessment_evidence(arch_doc)
            except Exception:
                pass

    return {
        "archive_id": archive_rec.get("archive_id") or "",
        "course_id": archive_rec.get("course_id") or "",
        "course_code": archive_rec.get("course_code") or "",
        "course_title": archive_rec.get("course_title") or "",
        "program": archive_rec.get("program") or "",
        "archived_offering": {
            "course_id": archive_rec.get("course_id") or "",
            "course_code": archive_rec.get("course_code") or "",
            "course_title": archive_rec.get("course_title") or "",
            "program": archive_rec.get("program") or "",
            "section": archive_rec.get("section") or "",
            "academic_year": archive_rec.get("academic_year") or "",
            "semester": archive_rec.get("semester") or "",
            "faculty_username": archive_rec.get("faculty_username") or "",
            "faculty_name": archive_rec.get("faculty_name") or "",
            "archived_at": archive_rec.get("archived_at") or "",
            "archived_at_display": time_utils.format_pst(archive_rec.get("archived_at") or ""),
            "revisit_due_at": archive_rec.get("revisit_due_at") or "",
            "revisit_due_date": archive_rec.get("revisit_due_date") or "",
            "revisit_due_display": time_utils.format_pst(archive_rec.get("revisit_due_at") or archive_rec.get("revisit_due_date") or ""),
            "linked_assessment_evidence": baseline_evidence,
            "evidence_coverage": baseline_evidence_coverage,
        },
        "current_offering": current_meta,
        "clo_comparisons": clo_comparisons,
        "recommended_actions": copy.deepcopy(archive_rec.get("recommended_actions") or []),
        "linked_assessment_evidence": baseline_evidence,
        "evidence_coverage": baseline_evidence_coverage,
        "current_assessment_evidence": current_evidence,
        "current_evidence_coverage": current_evidence_coverage,
        "overall_revisit_status": archive_rec.get("overall_revisit_status") or "Pending",
        "overall_effectiveness_summary": archive_rec.get("overall_effectiveness_summary") or "",
        "revisit_evaluated_by": archive_rec.get("revisit_evaluated_by"),
        "revisit_evaluated_at": archive_rec.get("revisit_evaluated_at"),
    }


get_revisit_comparison_data = build_revisit_comparison


def dispatch_due_revisit_notifications(
    archives: List[Dict[str, Any]],
    all_courses: Optional[Iterable[Dict[str, Any]]] = None,
    notify_fn: Optional[Callable[..., Any]] = None,
    now_dt: Optional[Any] = None,
) -> int:
    """
    Sends Notification Bell alerts (`event_type="cqi_revisit_due"`) once per due archive
    (deduplicated via `revisit_reminder_sent_at` and notification `dedupe_key`) to
    course faculty + Program Head / QA Head. Returns number of archives notified.
    """
    import user_notifications

    course_by_id: Dict[str, Dict[str, Any]] = {}
    for c in (all_courses or []):
        if isinstance(cdoc := c, dict):
            cid = str(cdoc.get("id") or cdoc.get("course_id") or "").strip()
            if cid:
                course_by_id[cid] = cdoc

    sent_count = 0
    for arch in (archives or []):
        if not isinstance(arch, dict):
            continue
        if arch.get("revisit_reminder_sent_at"):
            continue
        ev = evaluate_archive_revisit_due(arch, all_courses=all_courses, now_dt=now_dt)
        if not ev.get("is_revisit_due"):
            continue

        aid = str(arch.get("archive_id") or "").strip()
        cid = str(arch.get("course_id") or "").strip()
        ccode = str(arch.get("course_code") or "Course").strip()
        ctitle = str(arch.get("course_title") or "").strip()
        prog = str(arch.get("program") or "EE").strip()
        due_date = str(arch.get("revisit_due_date") or "").strip()
        reason = str(ev.get("revisit_trigger_reason") or "1-Year Revisit Due").strip()

        course_doc = course_by_id.get(cid)
        recipients: List[Any] = []
        if arch.get("faculty_username"):
            recipients.append(arch["faculty_username"])
        if course_doc:
            recipients.extend(user_notifications.resolve_course_author_usernames(course_doc))
        recipients.extend(
            user_notifications.resolve_oversight_usernames(
                doc=course_doc,
                roles=("program_head", "qa_head"),
                program_code=prog,
            )
        )
        resolved = user_notifications.resolve_recipient_usernames(recipients)
        if not resolved:
            continue

        title = f"1-Year CQI Revisit Due: {ccode}"
        message = (
            f"The 1-year CQI re-evaluation for {ccode} ({arch.get('academic_year') or 'Archived Cycle'}) "
            f"is due ({reason}; scheduled {due_date}). Compare baseline CLO metrics against the current offering."
        )
        dedupe_key = f"cqi_archive_revisit_due_{aid}"

        try:
            if notify_fn is not None:
                notify_fn(
                    resolved,
                    event_type="cqi_revisit_due",
                    title=title,
                    message=message,
                    course_id=cid,
                    course_code=ccode,
                    course_title=ctitle,
                    target_ribbon="syllabus",
                    target_tab="tab-cqi",
                    dedupe_key=dedupe_key,
                )
            else:
                user_notifications.notify_users(
                    resolved,
                    event_type="cqi_revisit_due",
                    title=title,
                    message=message,
                    course_id=cid,
                    course_code=ccode,
                    course_title=ctitle,
                    target_ribbon="syllabus",
                    target_tab="tab-cqi",
                    actor_username="system",
                    actor_name="OBE CQI Archive Monitor",
                    dedupe_key=dedupe_key,
                    doc=course_doc,
                )
            sent_ts = time_utils.now_iso()
            db_persistence.update_archived_cqi_revisit_db(aid, {"revisit_reminder_sent_at": sent_ts})
            arch["revisit_reminder_sent_at"] = sent_ts
            sent_count += 1
        except Exception as exc:
            logger.warning("Failed dispatching CQI revisit notification for %s: %s", aid, exc)

    return sent_count
