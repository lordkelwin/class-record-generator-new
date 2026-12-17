"""
clo_narrative_engine.py

Data-driven + optional Gemini AI-assisted narrative generator for USeP OBE
Course Learning Outcome (CLO) Evaluation Reports (FM-USeP-MID-10).

Analyzes `course_outcomes` alongside live Class Record `students` and `categories`
to compute per-CLO attainment metrics, detect score changes via deterministic
`score_signature` hashing, generate concrete `remarks_by_clo`,
`actions_needed_by_clo`, `action_taken_by_clo`, and `general_remarks`, and optionally
polish narratives via Gemini 2.5 Flash when `use_ai=True` and `GEMINI_API_KEY` is configured.
"""

import copy
import hashlib
import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import requests

import time_utils
from excel_generator import _get_item_clo_points, _get_student_clo_score
from models import SyllabusBlueprint

logger = logging.getLogger(__name__)

GEMINI_MODEL = "gemini-2.5-flash"
GEMINI_TIMEOUT_SECONDS = 12


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        if val is None or (isinstance(val, str) and not val.strip()):
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


def _normalize_pct_threshold(val: Any, default: float) -> float:
    num = _safe_float(val, default)
    if 0.0 < num <= 1.0:
        num *= 100.0
    return round(num, 2)


def _extract_blueprint(doc_or_bp: Any) -> Dict[str, Any]:
    if hasattr(doc_or_bp, "to_dict") and callable(doc_or_bp.to_dict):
        doc_or_bp = doc_or_bp.to_dict()
    if not isinstance(doc_or_bp, dict):
        return {}
    if isinstance(doc_or_bp.get("blueprint"), dict):
        return doc_or_bp["blueprint"]
    return doc_or_bp


def _lookup_clo_text(mapping: Any, co_id: str) -> str:
    if not isinstance(mapping, dict) or not co_id:
        return ""
    if co_id in mapping and mapping[co_id] is not None:
        return str(mapping[co_id]).strip()
    co_up = co_id.strip().upper()
    for k, v in mapping.items():
        if str(k or "").strip().upper() == co_up and v is not None:
            return str(v).strip()
    return ""


def _parse_aligned_clos(co_id_str: Any) -> List[str]:
    raw = str(co_id_str or "").strip()
    if not raw:
        return ["CLO1"]
    seen: List[str] = []
    for tok in re.split(r"[,;/]+", raw):
        code = tok.split(":", 1)[0].strip().upper()
        if code and code not in seen:
            seen.append(code)
    return seen or ["CLO1"]


def _student_merged_scores(st: Dict[str, Any]) -> Dict[str, Any]:
    merged: Dict[str, Any] = {}
    if not isinstance(st, dict):
        return merged
    raw_clo = st.get("clo_scores")
    if isinstance(raw_clo, dict):
        for k, v in raw_clo.items():
            if v is not None and str(v).strip() != "":
                merged[str(k)] = v
    raw_scores = st.get("scores")
    if isinstance(raw_scores, dict):
        for k, v in raw_scores.items():
            if v is not None and str(v).strip() != "":
                merged[str(k)] = v
    return merged


def _prepare_blueprint_for_metrics(bp: Dict[str, Any]) -> Dict[str, Any]:
    """Returns a deep-copied blueprint dict with clo_scores merged into student.scores."""
    clean_bp = copy.deepcopy(bp) if isinstance(bp, dict) else {}
    students = clean_bp.get("students")
    if isinstance(students, list):
        normalized_students = []
        for st in students:
            if not isinstance(st, dict):
                continue
            st_copy = copy.deepcopy(st)
            st_copy["scores"] = _student_merged_scores(st_copy)
            normalized_students.append(st_copy)
        clean_bp["students"] = normalized_students
    else:
        clean_bp["students"] = []
    return clean_bp


def compute_score_signature(doc_or_bp: Dict[str, Any]) -> str:
    """
    Computes a deterministic SHA-256 signature over normalized course_outcomes,
    categories, and student scores so score or outcome changes are detected automatically.
    """
    bp = _extract_blueprint(doc_or_bp)

    norm_outcomes: List[Dict[str, Any]] = []
    for co in (bp.get("course_outcomes") or []):
        if not isinstance(co, dict):
            continue
        co_id = str(co.get("co_id") or co.get("code") or "").strip().upper()
        if not co_id:
            continue
        norm_outcomes.append({
            "co_id": co_id,
            "description": str(co.get("description") or "").strip(),
            "pgo_code": str(co.get("pgo_code") or co.get("program_outcomes") or "").strip(),
            "performance_indicator": str(co.get("performance_indicator") or "").strip(),
            "target_score_pct": _normalize_pct_threshold(co.get("target_score_pct"), 75.0),
            "target_class_pass_pct": _normalize_pct_threshold(co.get("target_class_pass_pct"), 50.0),
        })

    norm_categories: List[Dict[str, Any]] = []
    for cat in (bp.get("categories") or []):
        if not isinstance(cat, dict):
            continue
        norm_items: List[Dict[str, Any]] = []
        for it in (cat.get("items") or []):
            if not isinstance(it, dict):
                continue
            raw_cp = it.get("clo_points") if isinstance(it.get("clo_points"), dict) else {}
            norm_cp = {
                str(k).strip().upper(): round(_safe_float(v, 0.0), 4)
                for k, v in sorted(raw_cp.items(), key=lambda kv: str(kv[0]))
            }
            norm_items.append({
                "item_id": str(it.get("item_id") or "").strip(),
                "name": str(it.get("name") or "").strip(),
                "co_id": str(it.get("co_id") or "").strip().upper(),
                "max_score": round(_safe_float(it.get("max_score"), 30.0), 4),
                "weight_pct": round(_safe_float(it.get("weight_pct"), 0.0), 4),
                "clo_points": norm_cp,
            })
        norm_categories.append({
            "category_id": str(cat.get("category_id") or "").strip(),
            "term": str(cat.get("term") or "").strip(),
            "assessment_type": str(cat.get("assessment_type") or "SA").strip().upper(),
            "assessment_code": str(cat.get("assessment_code") or "").strip().upper(),
            "name": str(cat.get("name") or "").strip(),
            "weight_pct": round(_safe_float(cat.get("weight_pct"), 0.0), 4),
            "items": norm_items,
        })

    norm_students: List[Dict[str, Any]] = []
    for st in (bp.get("students") or []):
        if not isinstance(st, dict):
            continue
        merged = _student_merged_scores(st)
        clean_scores: Dict[str, Any] = {}
        for k, v in sorted(merged.items(), key=lambda kv: str(kv[0])):
            try:
                clean_scores[str(k)] = round(float(v), 4)
            except (TypeError, ValueError):
                s_val = str(v).strip()
                if s_val:
                    clean_scores[str(k)] = s_val
        norm_students.append({
            "student_id": str(st.get("student_id") or "").strip().lower(),
            "scores": clean_scores,
        })
    norm_students.sort(key=lambda s: s["student_id"])

    payload = {
        "outcomes": norm_outcomes,
        "categories": norm_categories,
        "students": norm_students,
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _student_has_item_clo_score(st_obj: Any, item: Any, clo_id: str) -> bool:
    scores = getattr(st_obj, "scores", None) or {}
    if not isinstance(scores, dict) or not scores:
        return False
    clo_up = str(clo_id or "").strip().upper()
    candidates = [f"{item.item_id}__{clo_up}", item.item_id]
    m_num = re.search(r"(\d+)$", clo_up)
    if m_num:
        candidates.append(f"{item.item_id}_{m_num.group(1)}")
    for key in candidates:
        val = scores.get(key)
        if val is not None and str(val).strip() != "":
            try:
                float(val)
                return True
            except (TypeError, ValueError):
                continue
    return False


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
    doc_or_bp: Any,
    assessment_uploads: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Lazily builds assessment evidence index; returns an empty index on any fallback."""
    if hasattr(doc_or_bp, "to_dict") and callable(doc_or_bp.to_dict):
        doc_or_bp = doc_or_bp.to_dict()

    bp = _extract_blueprint(doc_or_bp)
    if isinstance(doc_or_bp, dict) and isinstance(doc_or_bp.get("blueprint"), dict):
        course_doc = doc_or_bp
    elif isinstance(doc_or_bp, dict):
        course_doc = {
            "id": doc_or_bp.get("id") or doc_or_bp.get("course_id") or "",
            "course_id": doc_or_bp.get("course_id") or doc_or_bp.get("id") or "",
            "blueprint": bp,
        }
    else:
        course_doc = {"blueprint": {}}

    preloaded = assessment_uploads
    if preloaded is None and isinstance(doc_or_bp, dict):
        if isinstance(doc_or_bp.get("assessment_uploads"), list):
            preloaded = doc_or_bp.get("assessment_uploads")
        elif isinstance(bp, dict) and isinstance(bp.get("assessment_uploads"), list):
            preloaded = bp.get("assessment_uploads")

    try:
        import assessment_uploads_engine
        if preloaded is not None:
            idx = assessment_uploads_engine.build_assessment_evidence_index(course_doc, uploads=preloaded)
        else:
            idx = assessment_uploads_engine.build_assessment_evidence_index(course_doc)
        if isinstance(idx, dict):
            return idx
    except Exception as exc:
        logger.debug("Assessment uploads evidence unavailable in clo_narrative_engine: %s", exc)
    return _empty_evidence_index()


def _format_uploaded_evidence_ref(item: Dict[str, Any], include_context: bool = True) -> str:
    if not isinstance(item, dict):
        return str(item or "")
    a_code = str(item.get("assessment_code") or "").strip().upper()
    a_type = str(item.get("assessment_type") or "").strip().upper()
    item_id = str(item.get("item_id") or "").strip()
    title = str(item.get("title") or "").strip()
    filename = str(item.get("filename") or "").strip()

    head_parts: List[str] = []
    if a_code:
        head_parts.append(a_code)
    elif a_type:
        head_parts.append(a_type)
    if item_id and item_id.upper() != a_code:
        head_parts.append(item_id)
    elif title and title.upper() != a_code:
        head_parts.append(title)
    head = " ".join(head_parts).strip() or title or "Assessment"
    ref = f"{head} ('{filename}')" if filename else head
    if include_context:
        snippet = _truncate_phrase(str(item.get("context_snippet") or item.get("extracted_context") or ""), 85)
        if snippet:
            ref = f"{ref} [context: {snippet}]"
    return ref


def _format_missing_evidence_label(item: Any) -> str:
    if not isinstance(item, dict):
        return str(item or "").strip()
    a_code = str(item.get("assessment_code") or "").strip().upper()
    a_type = str(item.get("assessment_type") or "").strip().upper()
    item_id = str(item.get("item_id") or "").strip()
    title = str(item.get("title") or "").strip()
    prefix_parts: List[str] = []
    if a_code:
        prefix_parts.append(a_code)
    elif a_type:
        prefix_parts.append(a_type)
    if item_id and item_id.upper() != a_code:
        prefix_parts.append(item_id)
    prefix = " ".join(prefix_parts).strip()
    if title and title.lower() not in prefix.lower():
        return f"{prefix} ({title})" if prefix else title
    return prefix or title or "Assessment"


def compute_clo_metrics(
    doc_or_bp: Dict[str, Any],
    assessment_uploads: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, float]]:
    """
    Computes per-CLO attainment metrics, per-SA breakdown rows, and overall weighted
    percentages using `_compute_clo_report_metrics` from `clo_report_pdf_generator`.
    Returns `(clo_metrics, sa_rows, overall_weighted)`.
    """
    bp = _prepare_blueprint_for_metrics(_extract_blueprint(doc_or_bp))
    raw_outcomes = bp.get("course_outcomes") or []
    evidence_idx = _load_assessment_evidence_index(doc_or_bp, assessment_uploads=assessment_uploads)
    by_clo_raw = evidence_idx.get("by_clo") if isinstance(evidence_idx.get("by_clo"), dict) else {}
    by_clo_upper: Dict[str, List[Dict[str, Any]]] = {}
    for raw_k, raw_val in by_clo_raw.items():
        k_up = str(raw_k or "").strip().upper()
        if not k_up:
            continue
        if isinstance(raw_val, dict):
            raw_list = raw_val.get("files") or raw_val.get("uploaded_items") or []
        elif isinstance(raw_val, list):
            raw_list = raw_val
        else:
            raw_list = []
        by_clo_upper.setdefault(k_up, []).extend(x for x in raw_list if isinstance(x, dict))
    all_missing_items = [
        mi for mi in (evidence_idx.get("missing_items") or []) if isinstance(mi, dict)
    ]

    sa_rows: List[Dict[str, Any]] = []
    overall_weighted: Dict[str, float] = {}
    sb_obj: Optional[SyllabusBlueprint] = None

    try:
        from clo_report_pdf_generator import _compute_clo_report_metrics
        sb_obj = SyllabusBlueprint.from_dict(bp)
        sa_rows, overall_weighted = _compute_clo_report_metrics(sb_obj)
    except Exception as exc:
        logger.debug("Fallback in compute_clo_metrics (_compute_clo_report_metrics): %s", exc)
        sa_rows, overall_weighted = [], {}
        try:
            sb_obj = SyllabusBlueprint.from_dict(bp)
        except Exception:
            sb_obj = None

    outcomes_objs = (sb_obj.course_outcomes if sb_obj else []) or []
    students_objs = (sb_obj.students if sb_obj else []) or []
    cats_objs = (sb_obj.categories if sb_obj else []) or []
    total_students = len(students_objs)

    raw_by_id: Dict[str, Dict[str, Any]] = {}
    for co in raw_outcomes:
        if isinstance(co, dict) and str(co.get("co_id") or "").strip():
            raw_by_id[str(co["co_id"]).strip().upper()] = co

    # Build SA & all aligned item column entries matching live gradebook math
    all_sa_cols: List[Dict[str, Any]] = []
    all_cols: List[Dict[str, Any]] = []
    for cat in cats_objs:
        a_type = str(cat.assessment_type or "SA").strip().upper()
        a_code = str(cat.assessment_code or "SA1").strip().upper()
        n_items = max(1, len(cat.items))
        def_wt = float(cat.weight_pct or 0.0) / n_items
        for it in cat.items:
            it_wt = float(it.weight_pct) if float(it.weight_pct or 0.0) > 0 else def_wt
            clo_pairs = _get_item_clo_points(it)
            total_it_pts = sum(pts for _, pts in clo_pairs) or float(it.max_score or 30.0)
            n_clos = max(1, len(clo_pairs))
            for clo_id, clo_pts in clo_pairs:
                col_wt = round(it_wt * (clo_pts / total_it_pts), 4) if total_it_pts > 0 else round(it_wt / n_clos, 4)
                entry = {
                    "assessment_type": a_type,
                    "assessment_code": a_code,
                    "item": it,
                    "clo_id": clo_id.upper(),
                    "clo_pts": float(clo_pts),
                    "total_it_pts": float(total_it_pts),
                    "col_wt": col_wt,
                }
                all_cols.append(entry)
                if a_type == "SA":
                    all_sa_cols.append(entry)

    clo_metrics: List[Dict[str, Any]] = []
    for co in outcomes_objs:
        co_id = str(co.co_id or "").strip()
        co_key = co_id.upper()
        raw_co = raw_by_id.get(co_key, {})

        target_score_pct = _normalize_pct_threshold(
            raw_co.get("target_score_pct", co.target_score_pct), 75.0
        )
        target_class_pass_pct = _normalize_pct_threshold(
            raw_co.get("target_class_pass_pct", co.target_class_pass_pct), 50.0
        )
        pgo_code = str(raw_co.get("pgo_code") or raw_co.get("program_outcomes") or co.program_outcomes or "").strip()
        pi_text = str(raw_co.get("performance_indicator") or co.performance_indicator or "").strip()

        matching_cols = [c for c in all_sa_cols if c["clo_id"] == co_key]
        if not matching_cols:
            matching_cols = [c for c in all_cols if c["clo_id"] == co_key]

        scored_students = 0
        passed_count = 0
        failed_count = 0
        sum_wt = sum(c["col_wt"] for c in matching_cols)

        for st in students_objs:
            has_any = any(_student_has_item_clo_score(st, c["item"], c["clo_id"]) for c in matching_cols)
            if has_any:
                scored_students += 1

        if total_students > 0 and scored_students > 0 and matching_cols:
            for st in students_objs:
                num = 0.0
                for c in matching_cols:
                    raw_sc = _get_student_clo_score(
                        st, c["item"], c["clo_id"], c["clo_pts"], c["total_it_pts"]
                    )
                    sc_val = _safe_float(raw_sc, 0.0)
                    max_p = c["clo_pts"] if c["clo_pts"] > 0 else 1.0
                    num += sc_val * c["col_wt"] / max_p
                base50 = (num / sum_wt) * 50.0 + 50.0 if sum_wt > 0 else 50.0
                if base50 >= target_score_pct:
                    passed_count += 1
                else:
                    failed_count += 1

        pass_pct = round((passed_count / total_students) * 100.0, 2) if (total_students > 0 and scored_students > 0) else 0.0
        weighted_avg = round(float(overall_weighted.get(co_id, 0.0) or 0.0), 2) if scored_students > 0 else 0.0
        attained = bool(scored_students > 0 and total_students > 0 and pass_pct >= target_class_pass_pct)

        sa_breakdown: Dict[str, Dict[str, Any]] = {}
        aligned_sa_list: List[Dict[str, Any]] = []
        for sa_r in sa_rows:
            is_aligned = bool((sa_r.get("clo_aligned") or {}).get(co_id, False))
            if not is_aligned:
                continue
            sa_pct = round(float((sa_r.get("clo_pass_pcts") or {}).get(co_id, 0.0) or 0.0), 2) if scored_students > 0 else 0.0
            sa_entry = {
                "sa_code": str(sa_r.get("sa_code") or ""),
                "label": str(sa_r.get("label") or sa_r.get("sa_code") or "SA"),
                "weight_pct": round(_safe_float(sa_r.get("weight_pct"), 0.0), 2),
                "pass_pct": sa_pct,
            }
            sa_breakdown[sa_entry["sa_code"]] = sa_entry
            aligned_sa_list.append(sa_entry)

        weakest_sa_components: List[Dict[str, Any]] = []
        weakest_sa_label = ""
        if scored_students > 0 and aligned_sa_list:
            min_pct = min(item["pass_pct"] for item in aligned_sa_list)
            weakest_sa_components = [
                item for item in aligned_sa_list if abs(item["pass_pct"] - min_pct) <= 0.05
            ]
            weakest_sa_label = ", ".join(
                f"{w['label']} ({w['pass_pct']:.1f}%)" for w in weakest_sa_components
            )

        uploaded_files: List[Dict[str, Any]] = []
        seen_upload_keys = set()
        for up in by_clo_upper.get(co_key, []):
            uid = str(up.get("upload_id") or "").strip()
            dedupe_k = uid or (
                str(up.get("assessment_key") or "").strip(),
                str(up.get("filename") or "").strip(),
                str(up.get("item_id") or "").strip(),
            )
            if dedupe_k in seen_upload_keys:
                continue
            seen_upload_keys.add(dedupe_k)
            uploaded_files.append(dict(up))

        missing_assessments: List[Dict[str, Any]] = []
        seen_missing_keys = set()
        for mi in all_missing_items:
            mi_clos = {str(c or "").strip().upper() for c in (mi.get("aligned_clos") or []) if str(c or "").strip()}
            if co_key not in mi_clos:
                continue
            m_key = str(mi.get("assessment_key") or mi.get("item_id") or mi.get("title") or "").strip()
            if m_key and m_key in seen_missing_keys:
                continue
            if m_key:
                seen_missing_keys.add(m_key)
            mi_copy = dict(mi)
            mi_copy.setdefault("status", "No file uploaded yet")
            mi_copy.setdefault("label", _format_missing_evidence_label(mi_copy))
            missing_assessments.append(mi_copy)

        uploaded_slot_keys = {
            str(u.get("assessment_key") or u.get("item_id") or "").strip()
            for u in uploaded_files
            if str(u.get("assessment_key") or u.get("item_id") or "").strip()
        }
        uploaded_slots_n = len(uploaded_slot_keys) if uploaded_slot_keys else (1 if uploaded_files else 0)
        expected_count = uploaded_slots_n + len(missing_assessments)
        evidence_info = {
            "uploaded_files": uploaded_files,
            "missing_assessments": missing_assessments,
            "uploaded_count": len(uploaded_files),
            "expected_count": expected_count,
            "status_label": "Evidenced" if uploaded_files else "No file uploaded yet",
        }

        clo_metrics.append({
            "co_id": co_id,
            "description": str(co.description or "").strip(),
            "pgo_code": pgo_code,
            "performance_indicator": pi_text,
            "target_score_pct": target_score_pct,
            "target_class_pass_pct": target_class_pass_pct,
            "total_students": total_students,
            "scored_students": scored_students,
            "passed_count": passed_count,
            "failed_count": failed_count,
            "pass_pct": pass_pct,
            "weighted_avg_pct": weighted_avg,
            "attained": attained,
            "has_scores": scored_students > 0,
            "weakest_sa_components": weakest_sa_components,
            "weakest_sa_label": weakest_sa_label,
            "sa_breakdown": sa_breakdown,
            "evidence": evidence_info,
        })

    return clo_metrics, sa_rows, overall_weighted


def _truncate_phrase(text: str, max_len: int = 90) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 3].rstrip() + "..."


def _build_deterministic_narratives(
    clo_metrics: List[Dict[str, Any]],
) -> Tuple[Dict[str, str], Dict[str, str], Dict[str, str], str]:
    """Generates concrete, data-driven per-CLO remarks, actions needed, failed-CLO action taken, and general remarks."""
    remarks_by_clo: Dict[str, str] = {}
    actions_by_clo: Dict[str, str] = {}
    action_taken_by_clo: Dict[str, str] = {}

    if not clo_metrics:
        return (
            remarks_by_clo,
            actions_by_clo,
            action_taken_by_clo,
            "No Course Learning Outcomes are currently defined for this course.",
        )

    for m in clo_metrics:
        co_id = m["co_id"]
        total = m["total_students"]
        scored = m["scored_students"]
        passed = m["passed_count"]
        failed = m["failed_count"]
        pass_pct = m["pass_pct"]
        weighted_avg = m["weighted_avg_pct"]
        tgt_class = m["target_class_pass_pct"]
        tgt_score = m["target_score_pct"]
        weakest_comps = m.get("weakest_sa_components") or []
        weakest_label = m.get("weakest_sa_label") or "aligned summative assessments"
        weakest_name = weakest_comps[0]["label"] if weakest_comps else "summative assessment tasks"
        desc_short = _truncate_phrase(m.get("description") or co_id, 85)
        pgo_hint = f" ({m['pgo_code']})" if m.get("pgo_code") else ""

        ev = m.get("evidence") if isinstance(m.get("evidence"), dict) else {}
        up_files = [u for u in (ev.get("uploaded_files") or []) if isinstance(u, dict)]
        miss_items = ev.get("missing_assessments") or []
        up_refs_ctx = [_format_uploaded_evidence_ref(u, include_context=True) for u in up_files[:3]]
        up_refs_short = [_format_uploaded_evidence_ref(u, include_context=False) for u in up_files[:3]]
        miss_labels = [_format_missing_evidence_label(mi) for mi in miss_items[:3]]

        ev_remark_note = ""
        if up_refs_ctx:
            ev_remark_note += f" Attached evidence: {'; '.join(up_refs_ctx)}."
        if miss_labels:
            ev_remark_note += f" No file uploaded yet for {', '.join(miss_labels)}."

        ev_action_note = ""
        if up_refs_short and miss_labels:
            ev_action_note = (
                f" Cross-check attached instrument(s) ({'; '.join(up_refs_short)}) "
                f"and upload pending evidence for {', '.join(miss_labels)}."
            )
        elif up_refs_short:
            ev_action_note = f" Cross-check attached instrument(s) ({'; '.join(up_refs_short)})."
        elif miss_labels:
            ev_action_note = f" No file uploaded yet for {', '.join(miss_labels)}."

        if total == 0 or scored == 0:
            remarks_by_clo[co_id] = (
                f"Pending Class Record score encoding for {co_id}: no summative student scores recorded yet "
                f"(Target: >= {tgt_class:.0f}% of students achieving >= {tgt_score:.0f}% Base-50)."
                f"{ev_remark_note}"
            )
            actions_by_clo[co_id] = (
                f"Encode student summative assessment scores in Step 4 (Class Record) aligned to {co_id}{pgo_hint} "
                f"to compute live attainment and identify targeted remediation needs."
                f"{ev_action_note}"
            )
            action_taken_by_clo[co_id] = ""
            continue

        if m["attained"]:
            if failed > 0:
                tail = (
                    f"{failed} student(s) remained below the {tgt_score:.0f}% threshold; "
                    f"lowest component performance was in {weakest_label}."
                )
            else:
                tail = "All evaluated students met the benchmark across aligned summative components."
            remarks_by_clo[co_id] = (
                f"ATTAINED: {pass_pct:.1f}% ({passed}/{total} students) achieved >= {tgt_score:.0f}% Base-50, "
                f"exceeding the {tgt_class:.0f}% class target (Weighted Average: {weighted_avg:.2f}%). {tail}"
                f"{ev_remark_note}"
            )
            if failed > 0 or pass_pct < (tgt_class + 15.0):
                actions_by_clo[co_id] = (
                    f"Sustain problem-based learning and formative checkpoints for {co_id}{pgo_hint}; "
                    f"provide targeted consultation and practice drills before {weakest_name} for the {failed} at-risk student(s), "
                    f"while offering enrichment problems for high performers."
                    f"{ev_action_note}"
                )
            else:
                actions_by_clo[co_id] = (
                    f"Sustain current instructional delivery and rubric-aligned assessment practices for {co_id}{pgo_hint}; "
                    f"integrate higher-order engineering design/case-study enrichment activities."
                    f"{ev_action_note}"
                )
            action_taken_by_clo[co_id] = ""
        else:
            remarks_by_clo[co_id] = (
                f"NOT ATTAINED: {pass_pct:.1f}% ({passed}/{total} students) achieved >= {tgt_score:.0f}% Base-50, "
                f"falling below the {tgt_class:.0f}% class target (Weighted Average: {weighted_avg:.2f}%). "
                f"{failed} student(s) are at risk; weakest summative component: {weakest_label}."
                f"{ev_remark_note}"
            )
            actions_by_clo[co_id] = (
                f"Implement targeted remediation and guided problem-solving drills for {co_id} ({desc_short}); "
                f"strengthen rubric scaffolding with annotated worked exemplars and add formative checkpoints "
                f"prior to {weakest_name} to assist the {failed} below-target student(s)."
                f"{ev_action_note}"
            )
            ev_at_note = ""
            if up_refs_ctx:
                ev_at_note += f" Reviewed uploaded assessment evidence ({'; '.join(up_refs_ctx)})."
            if miss_labels:
                ev_at_note += f" Pending evidence note: No file uploaded yet for {', '.join(miss_labels)}."
            action_taken_by_clo[co_id] = (
                f"Conducted targeted remediation and guided problem-solving drills for {co_id} ({desc_short}) "
                f"after {pass_pct:.1f}% attainment fell below the {tgt_class:.0f}% target "
                f"(Weighted Average: {weighted_avg:.2f}%; {failed}/{total} student(s) below {tgt_score:.0f}% Base-50); "
                f"reviewed annotated exemplars and deployed practice exercises targeting {weakest_label}."
                f"{ev_at_note}"
            )

    scored_clos = [m for m in clo_metrics if m["has_scores"]]
    total_clos = len(clo_metrics)
    total_students = max((m["total_students"] for m in clo_metrics), default=0)

    if not scored_clos:
        general_remarks = (
            f"Pending Class Record score encoding for {total_clos} CLO(s) across {total_students} enrolled student(s). "
            f"Encode Step 4 summative scores to generate live CLO attainment percentages and CQI actions."
        )
    else:
        attained_clos = [m for m in scored_clos if m["attained"]]
        unattained_clos = [m for m in scored_clos if not m["attained"]]
        weakest_clo = min(scored_clos, key=lambda item: (item["pass_pct"], item["weighted_avg_pct"]))
        weakest_comp = weakest_clo.get("weakest_sa_label") or "aligned summative assessments"
        scored_max = max(m["scored_students"] for m in scored_clos)

        if unattained_clos:
            unatt_ids = ", ".join(m["co_id"] for m in unattained_clos)
            general_remarks = (
                f"{len(attained_clos)} of {total_clos} CLOs attained across {total_students} enrolled student(s) "
                f"({scored_max} scored). Priority remediation required for {unatt_ids}; "
                f"weakest outcome is {weakest_clo['co_id']} ({weakest_clo['pass_pct']:.1f}% pass rate, "
                f"{weakest_clo['failed_count']} below target, weakest component: {weakest_comp})."
            )
        else:
            general_remarks = (
                f"{len(attained_clos)} of {total_clos} CLOs attained across {total_students} enrolled student(s) "
                f"({scored_max} scored). All evaluated outcomes met cohort benchmarks "
                f"(narrowest margin: {weakest_clo['co_id']} at {weakest_clo['pass_pct']:.1f}% pass rate); "
                f"sustain formative feedback and targeted enrichment."
            )

    return remarks_by_clo, actions_by_clo, action_taken_by_clo, general_remarks


def _call_gemini_for_clo_narratives(
    course_meta: Dict[str, Any],
    clo_metrics: List[Dict[str, Any]],
    api_key: str,
) -> Optional[Dict[str, Any]]:
    """
    Calls Gemini 2.5 Flash with structured CLO metrics requesting strict JSON:
    { "remarks_by_clo": {...}, "actions_needed_by_clo": {...}, "action_taken_by_clo": {...}, "general_remarks": "..." }.
    Returns parsed dict on success, or None on error/timeout.
    """
    if not api_key or not clo_metrics:
        return None
    if not any(m.get("has_scores") for m in clo_metrics):
        return None

    compact_metrics = [
        {
            "co_id": m["co_id"],
            "description": m["description"],
            "pgo_code": m["pgo_code"],
            "performance_indicator": m["performance_indicator"],
            "total_students": m["total_students"],
            "scored_students": m["scored_students"],
            "passed_count": m["passed_count"],
            "failed_count": m["failed_count"],
            "pass_pct": m["pass_pct"],
            "weighted_avg_pct": m["weighted_avg_pct"],
            "target_class_pass_pct": m["target_class_pass_pct"],
            "target_score_pct": m["target_score_pct"],
            "attained": m["attained"],
            "weakest_sa_components": m["weakest_sa_components"],
            "uploaded_evidence": [
                {
                    "assessment_code": u.get("assessment_code", ""),
                    "item_id": u.get("item_id", ""),
                    "assessment_type": u.get("assessment_type", ""),
                    "title": u.get("title", ""),
                    "filename": u.get("filename", ""),
                    "context_snippet": _truncate_phrase(
                        str(u.get("context_snippet") or u.get("extracted_context") or ""), 120
                    ),
                }
                for u in ((m.get("evidence") or {}).get("uploaded_files") or [])[:5]
                if isinstance(u, dict)
            ],
            "missing_evidence": [
                _format_missing_evidence_label(mi)
                for mi in ((m.get("evidence") or {}).get("missing_assessments") or [])[:5]
            ],
        }
        for m in clo_metrics
    ]

    prompt = (
        "You are an Outcome-Based Education (OBE) assessment specialist at the University of Southeastern Philippines (USeP).\n"
        "Based strictly on the verified Class Record attainment metrics below, write concise, evidence-based "
        "CLO Evaluation Remarks, concrete Actions Needed, Action Taken for any failed CLO, and Overall General Remarks.\n"
        "Rules:\n"
        "- Cite the exact attainment status (ATTAINED or NOT ATTAINED), pass_pct%, passed/total student counts, "
        "target_class_pass_pct%, weighted_avg_pct%, and weakest summative component when applicable.\n"
        "- When uploaded_evidence is non-empty for a CLO, explicitly cite the specific uploaded FA/SA assessment instrument(s) "
        "(and relevant context_snippet if present); if missing_evidence is listed, add a brief non-blocking note that no file is uploaded yet.\n"
        "- For every CLO with attained == false and scored_students > 0, populate action_taken_by_clo[co_id] with a "
        "concrete, course-specific Action Taken intervention (1-2 sentences referencing the CLO outcome, actual vs. "
        "target attainment, failed/total count, and weakest summative component). For attained or unscored CLOs, set "
        "action_taken_by_clo[co_id] to \"\".\n"
        "- Keep each remark and action concise (1-2 clear academic sentences).\n"
        "- Return ONLY valid JSON with exact keys: remarks_by_clo (object keyed by co_id), "
        "actions_needed_by_clo (object keyed by co_id), action_taken_by_clo (object keyed by co_id), general_remarks (string).\n\n"
        f"Course Context & Metrics JSON:\n{json.dumps({'course': course_meta, 'clo_metrics': compact_metrics}, ensure_ascii=False)}"
    )

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={api_key}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }
    try:
        resp = requests.post(url, json=payload, timeout=GEMINI_TIMEOUT_SECONDS)
        if not getattr(resp, "ok", False):
            logger.warning("Gemini CLO narrative request returned status %s", getattr(resp, "status_code", "?"))
            return None
        body = resp.json() or {}
        raw_text = (
            body.get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [{}])[0]
            .get("text", "")
            .strip()
        )
        if not raw_text:
            return None
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.IGNORECASE).strip()
        parsed = json.loads(cleaned)
        if not isinstance(parsed, dict):
            return None
        return parsed
    except Exception as exc:
        logger.warning("Gemini CLO narrative fallback to deterministic (%s): %s", type(exc).__name__, exc)
        return None


def generate_clo_narratives(
    doc_or_bp: Dict[str, Any],
    force_regenerate: bool = False,
    use_ai: bool = False,
    gemini_api_key: str = "",
    assessment_uploads: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Computes CLO metrics and generates/updates `remarks_by_clo`, `actions_needed_by_clo`,
    `action_taken_by_clo`, and `general_remarks` while respecting `auto_generated_by_clo`
    flags when `force_regenerate=False`.
    """
    bp = _extract_blueprint(doc_or_bp)
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    existing_rep = bp.get("clo_report") if isinstance(bp.get("clo_report"), dict) else {}

    existing_remarks = existing_rep.get("remarks_by_clo") if isinstance(existing_rep.get("remarks_by_clo"), dict) else {}
    existing_actions = existing_rep.get("actions_needed_by_clo") if isinstance(existing_rep.get("actions_needed_by_clo"), dict) else {}
    existing_action_taken = existing_rep.get("action_taken_by_clo") if isinstance(existing_rep.get("action_taken_by_clo"), dict) else {}
    existing_auto = existing_rep.get("auto_generated_by_clo") if isinstance(existing_rep.get("auto_generated_by_clo"), dict) else {}
    existing_general = str(existing_rep.get("general_remarks") or "")
    manual_general = bool(existing_rep.get("manual_general_remarks", False))

    score_sig = compute_score_signature(bp)
    clo_metrics, sa_rows, overall_weighted = compute_clo_metrics(
        doc_or_bp, assessment_uploads=assessment_uploads
    )
    det_remarks, det_actions, det_action_taken, det_general = _build_deterministic_narratives(clo_metrics)
    metrics_by_id = {m["co_id"]: m for m in clo_metrics}

    # Decide which CLOs are eligible for auto-update
    co_ids = [m["co_id"] for m in clo_metrics]
    eligible_clos: Dict[str, bool] = {}
    for co_id in co_ids:
        if force_regenerate:
            eligible_clos[co_id] = True
        else:
            flag = existing_auto.get(co_id)
            has_existing_text = bool(
                str(existing_remarks.get(co_id) or "").strip()
                or str(existing_actions.get(co_id) or "").strip()
                or str(existing_action_taken.get(co_id) or "").strip()
            )
            eligible_clos[co_id] = (flag is not False) or (not has_existing_text)

    eligible_general = (
        force_regenerate
        or (not manual_general and (not existing_general.strip() or existing_rep.get("auto_generated_general_remarks", True)))
    )

    api_key = str(gemini_api_key or os.environ.get("GEMINI_API_KEY") or "").strip()
    ai_payload: Optional[Dict[str, Any]] = None
    if use_ai and api_key and (any(eligible_clos.values()) or eligible_general):
        course_meta = {
            "course_code": (doc_or_bp.get("course_code") if isinstance(doc_or_bp, dict) else None) or meta.get("course_code") or "",
            "course_title": (doc_or_bp.get("course_title") if isinstance(doc_or_bp, dict) else None) or meta.get("course_title") or "",
            "section": (doc_or_bp.get("section") if isinstance(doc_or_bp, dict) else None) or meta.get("section") or "",
            "semester_ay": (doc_or_bp.get("semester_ay") if isinstance(doc_or_bp, dict) else None) or meta.get("semester_ay") or "",
        }
        ai_payload = _call_gemini_for_clo_narratives(course_meta, clo_metrics, api_key)

    ai_remarks = ai_payload.get("remarks_by_clo") if isinstance(ai_payload, dict) and isinstance(ai_payload.get("remarks_by_clo"), dict) else {}
    ai_actions = ai_payload.get("actions_needed_by_clo") if isinstance(ai_payload, dict) and isinstance(ai_payload.get("actions_needed_by_clo"), dict) else {}
    ai_action_taken = ai_payload.get("action_taken_by_clo") if isinstance(ai_payload, dict) and isinstance(ai_payload.get("action_taken_by_clo"), dict) else {}
    ai_general = str(ai_payload.get("general_remarks") or "").strip() if isinstance(ai_payload, dict) else ""

    final_remarks: Dict[str, str] = {}
    final_actions: Dict[str, str] = {}
    final_action_taken: Dict[str, str] = {}
    final_auto: Dict[str, bool] = {}
    used_ai_anywhere = False

    for co_id in co_ids:
        m = metrics_by_id.get(co_id, {})
        is_failed = bool(m.get("has_scores") and not m.get("attained"))
        if eligible_clos.get(co_id, True):
            ai_r = str(ai_remarks.get(co_id) or "").strip()
            ai_a = str(ai_actions.get(co_id) or "").strip()
            ai_at = str(ai_action_taken.get(co_id) or "").strip() if is_failed else ""
            if ai_r or ai_a or ai_at:
                used_ai_anywhere = True
            final_remarks[co_id] = ai_r or det_remarks.get(co_id, "")
            final_actions[co_id] = ai_a or det_actions.get(co_id, "")
            final_action_taken[co_id] = (ai_at or det_action_taken.get(co_id, "")) if is_failed else ""
            final_auto[co_id] = True
        else:
            final_remarks[co_id] = str(existing_remarks.get(co_id) or det_remarks.get(co_id, ""))
            final_actions[co_id] = str(existing_actions.get(co_id) or det_actions.get(co_id, ""))
            if co_id in existing_action_taken:
                final_action_taken[co_id] = str(existing_action_taken.get(co_id) or "")
            else:
                final_action_taken[co_id] = det_action_taken.get(co_id, "") if is_failed else ""
            final_auto[co_id] = False

    # Preserve any extra keys in existing_auto/existing_remarks if outside current outcomes
    if eligible_general:
        if ai_general:
            used_ai_anywhere = True
        final_general = ai_general or det_general
        final_auto_general = True
        final_manual_general = False
    else:
        final_general = existing_general
        final_auto_general = False
        final_manual_general = manual_general

    generation_source = "gemini_ai" if used_ai_anywhere else "deterministic"

    return {
        "remarks_by_clo": final_remarks,
        "actions_needed_by_clo": final_actions,
        "action_taken_by_clo": final_action_taken,
        "general_remarks": final_general,
        "auto_generated_by_clo": final_auto,
        "auto_generated_general_remarks": final_auto_general,
        "manual_general_remarks": final_manual_general,
        "clo_metrics": clo_metrics,
        "sa_rows": sa_rows,
        "overall_weighted": overall_weighted,
        "score_signature": score_sig,
        "generation_source": generation_source,
        "generated_at": time_utils.now_iso(),
    }


def resolve_failed_clo_actions_for_export(doc_or_bp: Any) -> List[Tuple[str, str]]:
    """
    Resolves failed-CLO 'Action Taken' entries (and any custom faculty-entered
    action_taken_by_clo entries) for PDF/Excel FM-USeP-MID-10 exports.
    Returns [] when all CLOs are attained (or unscored) and no custom
    action_taken_by_clo text exists.
    """
    bp = _extract_blueprint(doc_or_bp)
    clo_rep = bp.get("clo_report") if isinstance(bp.get("clo_report"), dict) else {}
    saved_action_taken = clo_rep.get("action_taken_by_clo") if isinstance(clo_rep.get("action_taken_by_clo"), dict) else {}
    saved_actions_needed = clo_rep.get("actions_needed_by_clo") if isinstance(clo_rep.get("actions_needed_by_clo"), dict) else {}

    clo_metrics, _, _ = compute_clo_metrics(bp)
    _, _, det_action_taken, _ = _build_deterministic_narratives(clo_metrics)

    results: List[Tuple[str, str]] = []
    seen_upper = set()

    for m in clo_metrics:
        co_id = str(m.get("co_id") or "").strip()
        if not co_id:
            continue
        seen_upper.add(co_id.upper())
        saved_at = _lookup_clo_text(saved_action_taken, co_id)
        saved_an = _lookup_clo_text(saved_actions_needed, co_id)
        is_failed = bool(m.get("has_scores") and not m.get("attained"))

        if is_failed:
            resolved = saved_at or saved_an or str(det_action_taken.get(co_id) or "").strip()
            if resolved:
                results.append((co_id, resolved))
        elif saved_at:
            results.append((co_id, saved_at))

    for raw_k, raw_v in saved_action_taken.items():
        k_str = str(raw_k or "").strip()
        v_str = str(raw_v or "").strip()
        if k_str and v_str and k_str.upper() not in seen_upper:
            seen_upper.add(k_str.upper())
            results.append((k_str, v_str))

    return results


def refresh_clo_narratives_on_score_change(
    doc: Dict[str, Any],
    force_regenerate: bool = False,
) -> bool:
    """
    Fast deterministic background refresh of `blueprint["clo_report"]` narratives
    when Class Record scores change and the CLO Report is unlocked.
    Returns True if `doc["blueprint"]["clo_report"]` was updated, False otherwise.
    """
    if not isinstance(doc, dict):
        return False
    bp = doc.get("blueprint")
    if not isinstance(bp, dict):
        return False

    try:
        import clo_report_workflow
        if clo_report_workflow.is_clo_report_locked(doc):
            return False
    except Exception:
        pass

    outcomes = bp.get("course_outcomes") or []
    if not outcomes:
        return False

    existing_rep = bp.get("clo_report") if isinstance(bp.get("clo_report"), dict) else {}
    current_sig = compute_score_signature(bp)
    has_any_text = bool(existing_rep.get("remarks_by_clo")) and bool(existing_rep.get("actions_needed_by_clo"))

    if not force_regenerate and existing_rep.get("score_signature") == current_sig and has_any_text:
        return False

    generated = generate_clo_narratives(doc, force_regenerate=force_regenerate, use_ai=False)
    now_iso = time_utils.now_iso()

    clo_rep = copy.deepcopy(existing_rep) if isinstance(existing_rep, dict) else {}
    clo_rep["remarks_by_clo"] = generated["remarks_by_clo"]
    clo_rep["actions_needed_by_clo"] = generated["actions_needed_by_clo"]
    clo_rep["action_taken_by_clo"] = generated["action_taken_by_clo"]
    clo_rep["general_remarks"] = generated["general_remarks"]
    clo_rep["auto_generated_by_clo"] = generated["auto_generated_by_clo"]
    clo_rep["auto_generated_general_remarks"] = generated["auto_generated_general_remarks"]
    clo_rep["manual_general_remarks"] = generated["manual_general_remarks"]
    clo_rep["score_signature"] = generated["score_signature"]
    clo_rep["generation_source"] = generated["generation_source"]
    clo_rep["last_auto_refreshed_at"] = now_iso
    clo_rep["updated_at"] = now_iso
    clo_rep.setdefault("target_overrides", {})
    bp["clo_report"] = clo_rep
    return True
