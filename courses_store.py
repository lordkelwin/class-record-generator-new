import syllabus_workflow
import class_record_workflow
import clo_report_workflow
import clo_narrative_engine
"""
Course and Subject Store for USeP OBE Syllabus Creator & Class Record Generator.

Accommodates multiple subjects per faculty, organized hierarchically by
School Year and Semester (e.g. A.Y. 2026-2027 • 1st Semester).

Stores courses as JSON files under data/courses/{username}/{course_id}.json
"""
import copy
import json
import os
import re
import uuid
import logging
from dataclasses import asdict
from typing import Any, Dict, List, Optional, Tuple

import time_utils

logger = logging.getLogger(__name__)

from models import (
    CourseOutcome,
    CourseMetadata,
    SyllabusBlueprint,
    build_transmutation_table,
    compute_student_afg_fields,
    get_default_cqi_indicators,
    round_afg_half_up,
    transmute_from_afg,
)
from sample_syllabus import get_default_blueprint, get_blank_blueprint, build_learning_plan_from_topics
from catalog_data import get_full_catalog

try:
    import config
    BASE_DIR = config.BASE_DIR
    DATA_DIR = config.DATA_DIR
    COURSES_BASE_DIR = config.COURSES_DIR
except Exception:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    DATA_DIR = os.environ.get("DATA_DIR", os.path.join(BASE_DIR, "data"))
    COURSES_BASE_DIR = os.environ.get("COURSES_DIR", os.path.join(DATA_DIR, "courses"))


def _get_user_courses_dir(username: str) -> str:
    safe_user = re.sub(r"[^A-Za-z0-9_.-]+", "_", (username or "default").strip().lower())
    user_dir = os.path.join(COURSES_BASE_DIR, safe_user)
    os.makedirs(user_dir, exist_ok=True)
    return user_dir


def parse_semester_ay(semester_ay_str: str) -> Tuple[str, str, str]:
    """
    Parses strings like:
      - '1st Semester, A.Y. 2026-2027'
      - '2nd Sem AY 2025-2026'
      - 'Summer, A.Y. 2026-2027'
      - 'A.Y. 2026-2027 1st Semester'
    Returns: (school_year, semester, group_label)
    e.g. ('A.Y. 2026-2027', '1st Semester', 'A.Y. 2026-2027 • 1st Semester')
    """
    text = (semester_ay_str or "").strip()
    if not text:
        return ("A.Y. 2026-2027", "1st Semester", "A.Y. 2026-2027 • 1st Semester")

    # Extract Year: 2026-2027, 2025-2026, 2026/2027, etc.
    m_year = re.search(r"(\d{4}\s*[-–/]\s*\d{4})", text)
    if m_year:
        raw_yr = re.sub(r"\s+", "", m_year.group(1)).replace("–", "-").replace("/", "-")
        school_year = f"A.Y. {raw_yr}"
    else:
        # Single 4-digit year fallback
        m_single = re.search(r"\b(20\d\d)\b", text)
        if m_single:
            yr1 = int(m_single.group(1))
            school_year = f"A.Y. {yr1}-{yr1+1}"
        else:
            school_year = "A.Y. 2026-2027"

    # Extract Semester
    lower = text.lower()
    if "1st" in lower or "first" in lower or "1" in lower and "sem" in lower:
        semester = "1st Semester"
    elif "2nd" in lower or "second" in lower or "2" in lower and "sem" in lower:
        semester = "2nd Semester"
    elif "3rd" in lower or "third" in lower:
        semester = "3rd Trimester"
    elif "summer" in lower or "midyear" in lower or "mid-year" in lower:
        semester = "Summer / Midyear"
    else:
        semester = "1st Semester"

    group_label = f"{school_year} • {semester}"
    return (school_year, semester, group_label)


def get_doc_authors(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    Extracts the list of authors/faculty writers for this syllabus.
    Guaranteed to return at least the course initializer/owner as Lead Author.
    """
    owner = doc.get("owner", "")
    bp = doc.get("blueprint") or {}
    meta = bp.get("metadata") or {}
    raw_authors = doc.get("authors") or meta.get("authors") or []
    cleaned_authors: List[Dict[str, Any]] = []
    seen = set()
    owner_name = meta.get("faculty_name") or owner

    for a in raw_authors:
        if isinstance(a, dict):
            uname = (a.get("username") or "").strip()
            name = (a.get("name") or a.get("full_name") or uname).strip()
            if not uname and owner and name.lower() == owner_name.lower():
                uname = owner
            key_u = uname.lower() if uname else None
            key_n = name.lower() if name else None
            if (key_u and key_u in seen) or (key_n and key_n in seen):
                continue
            if key_u: seen.add(key_u)
            if key_n: seen.add(key_n)
            cleaned_authors.append({
                "username": uname,
                "name": name,
                "email": a.get("email") or "",
                "contact": a.get("contact") or "",
                "consultation_hours": a.get("consultation_hours") or "",
                "role": a.get("role") or ("Lead Author" if (owner and uname.lower() == owner.lower()) or not cleaned_authors else "Co-Author")
            })
        elif isinstance(a, str) and a.strip():
            uname = a.strip()
            name = uname
            if owner and uname.lower() == owner.lower() and owner_name:
                name = owner_name
            key_u = uname.lower()
            key_n = name.lower()
            if key_u in seen or key_n in seen:
                continue
            seen.add(key_u)
            seen.add(key_n)
            cleaned_authors.append({
                "username": uname,
                "name": name,
                "email": "",
                "contact": "",
                "consultation_hours": "",
                "role": "Lead Author" if (owner and uname.lower() == owner.lower()) or not cleaned_authors else "Co-Author"
            })

    # Ensure the initializing owner is always present as Lead Author
    if owner:
        owner_lower = owner.lower()
        has_owner = any((a.get("username") or "").lower() == owner_lower for a in cleaned_authors)
        if not has_owner:
            cleaned_authors.insert(0, {
                "username": owner,
                "name": owner_name,
                "email": meta.get("faculty_email") or "",
                "contact": meta.get("faculty_contact") or "",
                "consultation_hours": meta.get("consultation_hours") or "",
                "role": "Lead Author"
            })
    if not cleaned_authors:
        cleaned_authors = [{
            "username": owner or "faculty",
            "name": owner_name or "Faculty Member",
            "email": meta.get("faculty_email") or "",
            "contact": meta.get("faculty_contact") or "",
            "consultation_hours": meta.get("consultation_hours") or "",
            "role": "Lead Author"
        }]

    return cleaned_authors


def has_recorded_scores(doc: Dict[str, Any]) -> bool:
    """Returns True if the course document contains at least one recorded student assessment score > 0."""
    if not doc or not isinstance(doc, dict):
        return False
    bp = doc.get("blueprint") or {}
    students = bp.get("students") or []
    for st in students:
        if not isinstance(st, dict):
            continue
        scores = st.get("scores") or {}
        if not isinstance(scores, dict):
            continue
        for v in scores.values():
            if v is not None and v != "":
                try:
                    num = float(v)
                    if num > 0:
                        return True
                except (ValueError, TypeError):
                    continue
    return False


def _summary_from_doc(doc: Dict[str, Any]) -> Dict[str, Any]:
    bp_dict = doc.get("blueprint", {})
    meta = bp_dict.get("metadata", {})
    sem_ay = meta.get("semester_ay") or doc.get("semester_ay") or "1st Semester, A.Y. 2026-2027"
    sy, sem, grp = parse_semester_ay(sem_ay)

    students = bp_dict.get("students", [])
    categories = bp_dict.get("categories", [])
    clos = bp_dict.get("course_outcomes", [])

    programs = meta.get("programs") or ([p.strip() for p in (meta.get("program_code") or "EE").split(",") if p.strip()] or ["EE"])
    sections = meta.get("sections") or ([s.strip() for s in (meta.get("section") or doc.get("section") or "1A").split(",") if s.strip()] or ["1A"])
    program_names = meta.get("program_names") or ([meta.get("program_name")] if meta.get("program_name") else ["Bachelor of Science in Electrical Engineering"])

    authors = get_doc_authors(doc)
    author_names = [a.get("name") for a in authors if a.get("name")]

    return {
        "id": doc.get("id"),
        "owner": doc.get("owner"),
        "authors": authors,
        "author_names": author_names,
        "is_multi_authored": len(authors) > 1,
        "course_code": (meta.get("course_code") or doc.get("course_code") or "New Course").strip(),
        "course_title": (meta.get("course_title") or doc.get("course_title") or "Untitled Subject").strip(),
        "section": (meta.get("section") or doc.get("section") or "1A").strip(),
        "sections": sections,
        "program_code": (meta.get("program_code") or doc.get("program_code") or "EE").strip(),
        "programs": programs,
        "program_name": meta.get("program_name") or "",
        "program_names": program_names,
        "semester_ay": sem_ay,
        "school_year": sy,
        "semester": sem,
        "group_label": grp,
        "credit_units": meta.get("credit_units") or "3.0 Units",
        "lec_lab": meta.get("lec_lab") or "Lecture",
        "schedule": meta.get("schedule") or "",
        "room": meta.get("room") or "",
        "student_count": len(students),
        "assessment_count": sum(len(c.get("items", [])) for c in categories),
        "clo_count": len(clos),
        "created_at": doc.get("created_at"),
        "updated_at": doc.get("updated_at"),
        "workflow_status": (doc.get("workflow") or {}).get("status", "draft"),
        "is_approved": (doc.get("workflow") or {}).get("status") == "approved",
        "is_locked": (doc.get("workflow") or {}).get("status") not in {"draft", "returned"},
        "signatures_count": len((doc.get("workflow") or {}).get("signatures", [])),
        "has_recorded_scores": has_recorded_scores(doc),
        "clo_report_status": clo_report_workflow.get_clo_report_workflow(doc).get("status", "draft"),
    }


def ensure_user_has_default_course(username: str, faculty_name: str = "") -> Dict[str, Any]:
    """Ensures that the user has at least one course (seeds default EE 211 if none)."""
    user_dir = _get_user_courses_dir(username)
    files = [f for f in os.listdir(user_dir) if f.endswith(".json")]
    if files:
        # Load the most recently modified course
        files.sort(key=lambda fn: os.path.getmtime(os.path.join(user_dir, fn)), reverse=True)
        return get_course(username, files[0][:-5])

    # Seed default blueprint
    bp = get_default_blueprint(include_sample_scores=True)
    if faculty_name:
        bp.metadata.faculty_name = faculty_name

    now_iso = time_utils.now_iso()
    course_id = f"c_{uuid.uuid4().hex[:10]}"
    doc = {
        "id": course_id,
        "owner": username,
        "created_at": now_iso,
        "updated_at": now_iso,
        "course_code": bp.metadata.course_code,
        "course_title": bp.metadata.course_title,
        "section": bp.metadata.section,
        "semester_ay": bp.metadata.semester_ay,
        "blueprint": bp.to_dict(),
        "workflow": syllabus_workflow.default_workflow(),
        "class_record_workflow": class_record_workflow.default_class_record_workflow(username),
        "clo_report_workflow": clo_report_workflow.default_clo_report_workflow(username),
    }
    filepath = os.path.join(user_dir, f"{course_id}.json")
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2)

    return doc


def _course_doc_priority_key(doc: Optional[Dict[str, Any]]) -> Tuple[int, int, str]:
    """
    Ranking key for merging local JSON and SQLite copies of the same course:
      (cycle, is_approved_or_dean_approved, updated_at)
    Ensures an approved course is never overshadowed by a stale draft/pending copy
    on the same cycle, while still honoring newer revision cycles.
    """
    if not isinstance(doc, dict):
        return (0, 0, "")
    wf = doc.get("workflow") if isinstance(doc.get("workflow"), dict) else {}
    try:
        cycle = int(wf.get("cycle") or 1)
    except (TypeError, ValueError):
        cycle = 1
    status = str(wf.get("status") or doc.get("workflow_status") or "draft").strip().lower()
    is_rev_unlocked = (
        status in syllabus_workflow.EDITABLE_STATUSES
        and isinstance(wf.get("revision_request"), dict)
        and (wf.get("revision_request") or {}).get("status") == "approved"
    )
    is_app = 1 if (
        not is_rev_unlocked
        and (
            status == "approved"
            or (
                status not in syllabus_workflow.EDITABLE_STATUSES
                and bool(wf.get("dean_approved") or doc.get("dean_approved"))
            )
        )
    ) else 0
    updated_at = str(doc.get("updated_at") or "")
    return (cycle, is_app, updated_at)


def _prefer_fresher_course_doc(
    primary_doc: Optional[Dict[str, Any]],
    candidate_doc: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    if not primary_doc:
        return candidate_doc
    if not candidate_doc:
        return primary_doc
    if _course_doc_priority_key(candidate_doc) > _course_doc_priority_key(primary_doc):
        return candidate_doc
    return primary_doc


def list_courses(username: str, faculty_name: str = "") -> Dict[str, Any]:
    """
    Returns all courses owned by the user, PLUS courses where the user is an author/co-author.
    """
    user_dir = _get_user_courses_dir(username)
    files = [f for f in os.listdir(user_dir) if f.endswith(".json")] if os.path.exists(user_dir) else []

    courses_list: List[Dict[str, Any]] = []
    seen_ids = set()

    for fn in files:
        fp = os.path.join(user_dir, fn)
        try:
            with open(fp, "r", encoding="utf-8") as f:
                doc = json.load(f)
                summ = _summary_from_doc(doc)
                summ["is_owner"] = True
                summ["is_coauthor"] = False
                courses_list.append(summ)
                seen_ids.add(summ["id"])
        except Exception:
            continue

    # Also include courses where this user is listed as a co-author across other faculty workspaces
    u_lower = (username or "").strip().lower()
    if u_lower and os.path.exists(COURSES_BASE_DIR):
        for other_user in os.listdir(COURSES_BASE_DIR):
            if other_user.lower() == u_lower:
                continue
            other_dir = os.path.join(COURSES_BASE_DIR, other_user)
            if not os.path.isdir(other_dir):
                continue
            for fn in os.listdir(other_dir):
                if not fn.endswith(".json"):
                    continue
                cid = fn[:-5]
                if cid in seen_ids:
                    continue
                fp = os.path.join(other_dir, fn)
                try:
                    with open(fp, "r", encoding="utf-8") as f:
                        doc = json.load(f)
                        authors = get_doc_authors(doc)
                        author_unames = [(a.get("username") or "").strip().lower() for a in authors]
                        if u_lower in author_unames:
                            summ = _summary_from_doc(doc)
                            summ["is_owner"] = False
                            summ["is_coauthor"] = True
                            courses_list.append(summ)
                            seen_ids.add(summ["id"])
                except Exception:
                    continue

    # Merge courses persisted in DB (Firestore when USE_FIREBASE=true, SQLite otherwise)
    # so approved DB states are never shadowed by stale JSON files.
    use_fb = bool(getattr(config, "USE_FIREBASE", False)) if "config" in globals() else False
    u_lower = (username or "").strip().lower()
    fname_lower = (faculty_name or "").strip().lower()
    try:
        import db_persistence
        db_docs = db_persistence.list_all_courses_from_db() or []
        docs_map = {}
        for idx_c, summ_c in enumerate(courses_list):
            docs_map[summ_c["id"]] = idx_c
        for doc in db_docs:
            if not isinstance(doc, dict):
                continue
            cid = doc.get("id") or doc.get("course_id")
            if not cid:
                continue
            doc_owner_l = str(doc.get("owner") or "").strip().lower()
            bp_meta = ((doc.get("blueprint") or {}).get("metadata") or {})
            doc_fname_l = str(bp_meta.get("faculty_name") or "").strip().lower()
            authors = get_doc_authors(doc)
            author_unames = [(a.get("username") or "").strip().lower() for a in authors]
            is_owner = (u_lower and doc_owner_l == u_lower) or (fname_lower and doc_fname_l == fname_lower)
            is_coauthor = bool(u_lower and u_lower in author_unames and not is_owner)
            if not (is_owner or is_coauthor):
                continue
            summ = _summary_from_doc(doc)
            summ["is_owner"] = bool(is_owner)
            summ["is_coauthor"] = bool(is_coauthor)
            if cid not in seen_ids:
                if not use_fb:
                    continue
                courses_list.append(summ)
                seen_ids.add(summ["id"])
                docs_map[cid] = len(courses_list) - 1
            else:
                existing_idx = docs_map.get(cid)
                if existing_idx is not None:
                    ex_summ = courses_list[existing_idx]
                    ex_rank = (1 if ex_summ.get("is_approved") else 0, str(ex_summ.get("updated_at") or ""))
                    db_rank = (1 if summ.get("is_approved") else 0, str(summ.get("updated_at") or ""))
                    if use_fb or db_rank > ex_rank:
                        courses_list[existing_idx] = summ
    except Exception as _db_err:
        logger.debug("Could not merge DB courses in list_courses: %s", _db_err)

    # Sort courses by updated_at descending
    courses_list.sort(key=lambda c: c.get("updated_at") or "", reverse=True)

    # Group by School Year and Semester
    # Order: School Year descending, then 1st Sem -> 2nd Sem -> Summer
    sem_rank = {"1st Semester": 1, "2nd Semester": 2, "3rd Trimester": 3, "Summer / Midyear": 4}

    def _group_sort_key(g_item: Tuple[str, List[Dict[str, Any]]]):
        grp_label = g_item[0]
        sy, sem, _ = parse_semester_ay(grp_label.replace(" • ", ", "))
        m_yr = re.search(r"(\d{4})", sy)
        yr_val = int(m_yr.group(1)) if m_yr else 2026
        rank = sem_rank.get(sem, 5)
        return (-yr_val, rank)

    grouped_dict: Dict[str, List[Dict[str, Any]]] = {}
    for c in courses_list:
        grp = c["group_label"]
        grouped_dict.setdefault(grp, []).append(c)

    sorted_groups = sorted(grouped_dict.items(), key=_group_sort_key)
    groups = []
    for grp_label, c_list in sorted_groups:
        sy, sem, _ = parse_semester_ay(grp_label.replace(" • ", ", "))
        groups.append({
            "group_label": grp_label,
            "school_year": sy,
            "semester": sem,
            "courses": c_list,
        })

    has_any_scores = any(bool(c.get("has_recorded_scores")) for c in courses_list)
    return {
        "courses": courses_list,
        "groups": groups,
        "total": len(courses_list),
        "has_recorded_scores": has_any_scores,
        "has_any_recorded_scores": has_any_scores,
    }


_DEFAULT_CQI_INDICATORS_CACHE: Optional[List[Dict[str, Any]]] = None


def _get_default_cqi_indicators_dicts() -> List[Dict[str, Any]]:
    global _DEFAULT_CQI_INDICATORS_CACHE
    if _DEFAULT_CQI_INDICATORS_CACHE is None:
        _DEFAULT_CQI_INDICATORS_CACHE = [asdict(ind) for ind in get_default_cqi_indicators()]
    return copy.deepcopy(_DEFAULT_CQI_INDICATORS_CACHE)


def _sync_student_acknowledgments_from_store(doc: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """
    Ensures student assessment_acknowledgments from data/students.json are merged into doc['blueprint']['students'].
    This protects against data loss and guarantees that student acknowledgments recorded via student portal
    are always reflected in the course blueprint for faculty views, gradebook, and receipt matrix.
    """
    if not doc or not isinstance(doc, dict):
        return doc
    cid = doc.get("id")
    bp = doc.get("blueprint") or {}
    students = bp.get("students") or []
    if not cid:
        return doc

    wf = doc.get("workflow") if isinstance(doc.get("workflow"), dict) else {}
    wf_status = str(wf.get("status") or doc.get("workflow_status") or "").strip().lower()
    is_ack_or_approved = (
        wf_status in {"for_student_acknowledgment", "for_dean_approval", "approved"}
        or wf.get("step") in (5, 6, 7)
        or wf.get("qa_approved_at") is not None
        or bool(wf.get("dean_approved") or doc.get("dean_approved"))
        or bool(doc.get("student_acknowledgments") or wf.get("student_acknowledgments"))
        or any(isinstance(s, dict) and s.get("step") == "qa_head" for s in (wf.get("signatures") or []))
    )
    if not is_ack_or_approved:
        return doc

    try:
        from student_store import _load_students, _normalize_id
        all_students = _load_students()
        if not all_students:
            return doc
        if students:
            for st in students:
                sid = str(st.get("student_id") or "").strip().lower()
                sid_norm = _normalize_id(sid)
                sid_digits = re.sub(r"\D", "", sid)

                matched_profile = all_students.get(sid_norm)
                if not matched_profile:
                    for k, prof in all_students.items():
                        k_sid = str(prof.get("student_id") or k).strip().lower()
                        k_digits = re.sub(r"\D", "", k_sid)
                        if (k_sid and k_sid == sid) or (k_digits and sid_digits and len(k_digits) >= 4 and k_digits == sid_digits):
                            matched_profile = prof
                            break

                if matched_profile:
                    stored_acks = (matched_profile.get("assessment_acknowledgments") or {}).get(cid) or {}
                    if stored_acks:
                        cur_acks = st.setdefault("assessment_acknowledgments", {})
                        for it_id, ack_val in stored_acks.items():
                            if it_id not in cur_acks or (not cur_acks[it_id].get("acknowledged") and ack_val.get("acknowledged")):
                                cur_acks[it_id] = {
                                    "acknowledged": True,
                                    "acknowledged_at": ack_val.get("acknowledged_at", ""),
                                    "acknowledged_iso": ack_val.get("acknowledged_iso", ""),
                                    "signature_data": ack_val.get("signature_data") or matched_profile.get("signature_data", ""),
                                    "student_id": st.get("student_id"),
                                    "student_name": st.get("name") or f"{st.get('last_name', '')}, {st.get('first_name', '')}".strip(", "),
                                    "statement": ack_val.get("statement", "Student accepted the score, received test paper, and acknowledged that the score is final and reconsideration will not be entertained.")
                                }
                            elif it_id in cur_acks and not cur_acks[it_id].get("signature_data"):
                                cur_acks[it_id]["signature_data"] = ack_val.get("signature_data") or matched_profile.get("signature_data", "")

        # Also sync syllabus acknowledgment from student profiles into doc['student_acknowledgments']
        removed_ids = {
            syllabus_workflow.normalize_student_ack_id(x)
            for x in (bp.get("removed_student_ids") or [])
            if syllabus_workflow.normalize_student_ack_id(x)
        }
        acks, ack_ids, ack_names = syllabus_workflow._collect_active_student_acknowledgments(doc)
        acks_updated = False
        for sid_key, prof in all_students.items():
            s_syl_acks = prof.get("syllabus_acknowledgments") or {}
            if cid in s_syl_acks:
                st_ack = s_syl_acks[cid]
                if not isinstance(st_ack, dict):
                    continue
                prof_sid_norm = syllabus_workflow.normalize_student_ack_id(
                    st_ack.get("student_id") or prof.get("student_id") or sid_key
                )
                prof_name_norm = syllabus_workflow.normalize_student_ack_name(
                    st_ack.get("student_name") or prof.get("full_name") or ""
                )
                if prof_sid_norm and prof_sid_norm in removed_ids:
                    continue
                if prof_sid_norm and prof_sid_norm not in ack_ids:
                    acks.append(st_ack)
                    ack_ids.add(prof_sid_norm)
                    if prof_name_norm:
                        ack_names.add(prof_name_norm)
                    acks_updated = True
                elif not prof_sid_norm and prof_name_norm and prof_name_norm not in ack_names:
                    acks.append(st_ack)
                    ack_names.add(prof_name_norm)
                    acks_updated = True
        if acks_updated or not doc.get("student_acknowledgments"):
            doc["student_acknowledgments"] = acks
            if "workflow" in doc and isinstance(doc["workflow"], dict):
                doc["workflow"]["student_acknowledgments"] = acks
            if "blueprint" in doc and isinstance(doc["blueprint"], dict):
                doc["blueprint"]["student_acknowledgments"] = acks
    except Exception:
        pass

    return doc


def _sync_cqi_plan(doc: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Ensures blueprint has a populated cqi_plan with all 20 indicators across Categories I–IV."""
    if not doc or not isinstance(doc, dict):
        return doc
    bp = doc.get("blueprint")
    if not isinstance(bp, dict):
        return doc

    cqi = bp.get("cqi_plan")
    if not cqi or not isinstance(cqi, dict):
        bp["cqi_plan"] = {
            "key_strengths": "Course delivery strictly followed the OBE syllabus learning plan, utilizing problem-based learning, collaborative group activities (FA1), and structured rubric-based summative assessments (SA1 & SA2).",
            "areas_for_improvement": "Some students encountered difficulties in setting up multi-loop nodal/mesh differential equations and time-domain RLC transient analysis under time constraints during major examinations.",
            "action_plan": "1. Increase guided problem-solving drills and simulation verification during formative group activities (FA1).\n2. Conduct targeted remedial review sessions prior to term examinations focusing on CLOs with <75% average score.\n3. Provide step-by-step rubric exemplars for multi-source network theorem and transient problems.",
            "date_of_evaluation": time_utils.now_str("%B %Y"),
            "indicators": _get_default_cqi_indicators_dicts(),
        }
    else:
        indicators = cqi.get("indicators")
        if not indicators or not isinstance(indicators, list) or len(indicators) == 0:
            cqi["indicators"] = _get_default_cqi_indicators_dicts()
        elif len(indicators) < 20:
            existing_keys = {(ind.get("category"), ind.get("number")) for ind in indicators if isinstance(ind, dict)}
            for def_ind in _get_default_cqi_indicators_dicts():
                if (def_ind.get("category"), def_ind.get("number")) not in existing_keys:
                    indicators.append(def_ind)
    return doc


def sync_blueprint_assessments_from_activities(bp_dict: Dict[str, Any]) -> None:
    """
    Ensures blueprint categories and items are synchronized with syllabus_assessment_activities
    if categories is missing or empty.
    """
    if not isinstance(bp_dict, dict):
        return
    categories = bp_dict.get("categories") or []
    has_items = any(bool(c.get("items")) for c in categories if isinstance(c, dict))
    meta = bp_dict.get("metadata") or {}
    activities = meta.get("syllabus_assessment_activities") or []
    valid_activities = [a for a in activities if isinstance(a, dict) and ((a.get("code") or "").strip() or (a.get("activity") or "").strip())]
    if has_items or not valid_activities:
        return

    co_options = [c.get("co_id") for c in (bp_dict.get("course_outcomes") or []) if c.get("co_id")]
    if not co_options:
        co_options = ["CLO1"]

    new_categories = []
    for idx, act in enumerate(valid_activities):
        if not isinstance(act, dict):
            continue
        act_name = act.get("activity") or "Assessment Activity"
        code = (act.get("code") or f"A{idx+1}").upper()
        try:
            wt = float(act.get("weight_pct") or 0.0)
        except (ValueError, TypeError):
            wt = 0.0
        is_maj = bool(act.get("is_major_assessment"))
        scope = str(act.get("major_scope") or "independent").lower()
        aligned_str = str(act.get("clo_aligned") or ", ".join(co_options)).strip()
        aligned_clos = [c.strip().upper() for c in re.split(r"[,;/]+", aligned_str) if c.strip()]
        if not aligned_clos:
            aligned_clos = [co_options[0].upper()]

        def _make_clo_pts(pts):
            each = round(pts / max(1, len(aligned_clos)), 2)
            return {c: each for c in aligned_clos}

        if is_maj:
            if scope == "both_terms":
                for t_name, prefix in [("Midterm", "MID"), ("Finals", "FIN")]:
                    item_id = f"{prefix}_{code}"
                    new_categories.append({
                        "category_id": f"{prefix}_MAJ_{code}",
                        "term": t_name,
                        "is_major_assessment": True,
                        "major_scope": "both_terms",
                        "assessment_type": "SA",
                        "assessment_code": code,
                        "name": f"{act_name} ({t_name})",
                        "lec_lab": act.get("lec_lab") or "Lecture",
                        "weight_pct": wt,
                        "items": [{
                            "item_id": item_id,
                            "name": f"{act_name} ({t_name})",
                            "max_score": 50.0,
                            "co_id": ", ".join(aligned_clos),
                            "weight_pct": wt,
                            "clo_points": _make_clo_pts(50.0)
                        }]
                    })
            else:
                term_name = "Major Assessment" if scope == "independent" else ("Finals" if scope == "finals" else "Midterm")
                new_categories.append({
                    "category_id": f"MAJ_{code}",
                    "term": term_name,
                    "is_major_assessment": True,
                    "major_scope": scope,
                    "assessment_type": "SA",
                    "assessment_code": code,
                    "name": act_name,
                    "lec_lab": act.get("lec_lab") or "Lecture",
                    "weight_pct": wt,
                    "items": [{
                        "item_id": code,
                        "name": act_name,
                        "max_score": 50.0,
                        "co_id": ", ".join(aligned_clos),
                        "weight_pct": wt,
                        "clo_points": _make_clo_pts(50.0)
                    }]
                })
        else:
            a_type = "FA" if str(act.get("type", "")).lower().startswith("form") or code.startswith("FA") else "SA"
            for t_name, prefix in [("Midterm", "MID"), ("Finals", "FIN")]:
                cat_code = f"{prefix}_{code}"
                new_categories.append({
                    "category_id": f"{prefix}_{code}",
                    "term": t_name,
                    "is_major_assessment": False,
                    "assessment_type": a_type,
                    "assessment_code": code,
                    "name": f"{act_name} ({t_name})",
                    "lec_lab": act.get("lec_lab") or "Lecture",
                    "weight_pct": wt,
                    "items": [{
                        "item_id": f"{code}_{1 if t_name == 'Midterm' else 2}",
                        "name": f"{act_name} ({t_name})",
                        "max_score": 30.0,
                        "co_id": ", ".join(aligned_clos),
                        "weight_pct": wt if a_type == "SA" else 100.0,
                        "clo_points": _make_clo_pts(30.0)
                    }]
                })
    bp_dict["categories"] = new_categories


def get_standard_categories_and_items(
    course_code: str = "",
    lec_lab: str = "Lecture",
    credit_units: str = "3.0 Units",
    clos: Optional[List[str]] = None
) -> List[Dict[str, Any]]:
    """
    Generates standard USeP OBE assessment categories and items aligned with course syllabus/grading system.
    Supports Lecture and Lecture/Laboratory grading modes.
    """
    if not clos:
        clos = ["CLO1", "CLO2"]
    co_str = ", ".join(clos)

    def _clo_pts(pts: float) -> Dict[str, float]:
        each = round(pts / max(1, len(clos)), 2)
        return {c: each for c in clos}

    is_lec_lab = (
        "lab" in str(lec_lab).lower() or
        "integrated" in str(credit_units).lower() or
        "lecture/lab" in str(lec_lab).lower()
    )

    categories: List[Dict[str, Any]] = []

    # MIDTERM PERIOD
    categories.append({
        "category_id": "MID_FA1",
        "term": "Midterm",
        "assessment_type": "FA",
        "assessment_code": "FA1",
        "name": "Formative Assessment 1 (Group Activity)",
        "lec_lab": "Lecture",
        "weight_pct": 0.0,
        "is_major_assessment": False,
        "items": [{
            "item_id": "A1",
            "name": f"FA1 Group Activity 1 ({co_str})",
            "max_score": 100.0,
            "co_id": co_str,
            "weight_pct": 100.0,
            "clo_points": _clo_pts(100.0)
        }]
    })
    categories.append({
        "category_id": "MID_FA2",
        "term": "Midterm",
        "assessment_type": "FA",
        "assessment_code": "FA2",
        "name": "Formative Assessment 2 (Group Activity)",
        "lec_lab": "Lecture",
        "weight_pct": 0.0,
        "is_major_assessment": False,
        "items": [{
            "item_id": "A2",
            "name": f"FA2 Group Activity 2 ({co_str})",
            "max_score": 100.0,
            "co_id": co_str,
            "weight_pct": 100.0,
            "clo_points": _clo_pts(100.0)
        }]
    })
    categories.append({
        "category_id": "MID_SA1",
        "term": "Midterm",
        "assessment_type": "SA",
        "assessment_code": "SA1",
        "name": "Summative Assessment 1 (Quizzes)",
        "lec_lab": "Lecture",
        "weight_pct": 40.0,
        "is_major_assessment": False,
        "items": [
            {
                "item_id": "Q1",
                "name": f"Quiz 1 ({co_str})",
                "max_score": 30.0,
                "co_id": co_str,
                "weight_pct": 20.0,
                "clo_points": _clo_pts(30.0)
            },
            {
                "item_id": "Q2",
                "name": f"Quiz 2 ({co_str})",
                "max_score": 30.0,
                "co_id": co_str,
                "weight_pct": 20.0,
                "clo_points": _clo_pts(30.0)
            }
        ]
    })
    categories.append({
        "category_id": "MID_SA2",
        "term": "Midterm",
        "assessment_type": "SA",
        "assessment_code": "SA2",
        "name": "Summative Assessment 2 (Term Examination)",
        "lec_lab": "Lecture",
        "weight_pct": 60.0,
        "is_major_assessment": False,
        "items": [{
            "item_id": "MTE",
            "name": f"Midterm Examination ({co_str})",
            "max_score": 60.0,
            "co_id": co_str,
            "weight_pct": 60.0,
            "clo_points": _clo_pts(60.0)
        }]
    })

    if is_lec_lab:
        categories.append({
            "category_id": "MID_LAB_FA1",
            "term": "Midterm",
            "assessment_type": "FA",
            "assessment_code": "FA1",
            "name": "Laboratory Activity / Experiment 1",
            "lec_lab": "Laboratory",
            "weight_pct": 0.0,
            "is_major_assessment": False,
            "items": [{
                "item_id": "LA1",
                "name": f"Lab Activity 1 ({co_str})",
                "max_score": 100.0,
                "co_id": co_str,
                "weight_pct": 100.0,
                "clo_points": _clo_pts(100.0)
            }]
        })
        categories.append({
            "category_id": "MID_LAB_SA1",
            "term": "Midterm",
            "assessment_type": "SA",
            "assessment_code": "SA1",
            "name": "Laboratory Performance Tasks",
            "lec_lab": "Laboratory",
            "weight_pct": 50.0,
            "is_major_assessment": False,
            "items": [{
                "item_id": "LPT1",
                "name": f"Midterm Lab Performance Task ({co_str})",
                "max_score": 50.0,
                "co_id": co_str,
                "weight_pct": 50.0,
                "clo_points": _clo_pts(50.0)
            }]
        })
        categories.append({
            "category_id": "MID_LAB_SA2",
            "term": "Midterm",
            "assessment_type": "SA",
            "assessment_code": "SA2",
            "name": "Midterm Practical Examination",
            "lec_lab": "Laboratory",
            "weight_pct": 50.0,
            "is_major_assessment": False,
            "items": [{
                "item_id": "MLE",
                "name": f"Midterm Practical Exam ({co_str})",
                "max_score": 50.0,
                "co_id": co_str,
                "weight_pct": 50.0,
                "clo_points": _clo_pts(50.0)
            }]
        })

    # FINALS PERIOD
    categories.append({
        "category_id": "FIN_FA1",
        "term": "Finals",
        "assessment_type": "FA",
        "assessment_code": "FA1",
        "name": "Formative Assessment 1 (Group Activity)",
        "lec_lab": "Lecture",
        "weight_pct": 0.0,
        "is_major_assessment": False,
        "items": [{
            "item_id": "A3",
            "name": f"FA1 Group Activity 3 ({co_str})",
            "max_score": 100.0,
            "co_id": co_str,
            "weight_pct": 100.0,
            "clo_points": _clo_pts(100.0)
        }]
    })
    categories.append({
        "category_id": "FIN_FA2",
        "term": "Finals",
        "assessment_type": "FA",
        "assessment_code": "FA2",
        "name": "Formative Assessment 2 (Group Activity)",
        "lec_lab": "Lecture",
        "weight_pct": 0.0,
        "is_major_assessment": False,
        "items": [{
            "item_id": "A4",
            "name": f"FA2 Group Activity 4 ({co_str})",
            "max_score": 100.0,
            "co_id": co_str,
            "weight_pct": 100.0,
            "clo_points": _clo_pts(100.0)
        }]
    })
    categories.append({
        "category_id": "FIN_SA1",
        "term": "Finals",
        "assessment_type": "SA",
        "assessment_code": "SA1",
        "name": "Summative Assessment 1 (Quizzes)",
        "lec_lab": "Lecture",
        "weight_pct": 40.0,
        "is_major_assessment": False,
        "items": [
            {
                "item_id": "Q3",
                "name": f"Quiz 3 ({co_str})",
                "max_score": 30.0,
                "co_id": co_str,
                "weight_pct": 20.0,
                "clo_points": _clo_pts(30.0)
            },
            {
                "item_id": "Q4",
                "name": f"Quiz 4 ({co_str})",
                "max_score": 30.0,
                "co_id": co_str,
                "weight_pct": 20.0,
                "clo_points": _clo_pts(30.0)
            }
        ]
    })
    categories.append({
        "category_id": "FIN_SA2",
        "term": "Finals",
        "assessment_type": "SA",
        "assessment_code": "SA2",
        "name": "Summative Assessment 2 (Term Examination)",
        "lec_lab": "Lecture",
        "weight_pct": 60.0,
        "is_major_assessment": False,
        "items": [{
            "item_id": "FTE",
            "name": f"Final Term Examination ({co_str})",
            "max_score": 60.0,
            "co_id": co_str,
            "weight_pct": 60.0,
            "clo_points": _clo_pts(60.0)
        }]
    })

    if is_lec_lab:
        categories.append({
            "category_id": "FIN_LAB_FA1",
            "term": "Finals",
            "assessment_type": "FA",
            "assessment_code": "FA1",
            "name": "Laboratory Activity / Experiment 2",
            "lec_lab": "Laboratory",
            "weight_pct": 0.0,
            "is_major_assessment": False,
            "items": [{
                "item_id": "LA2",
                "name": f"Lab Activity 2 ({co_str})",
                "max_score": 100.0,
                "co_id": co_str,
                "weight_pct": 100.0,
                "clo_points": _clo_pts(100.0)
            }]
        })
        categories.append({
            "category_id": "FIN_LAB_SA1",
            "term": "Finals",
            "assessment_type": "SA",
            "assessment_code": "SA1",
            "name": "Laboratory Performance Tasks",
            "lec_lab": "Laboratory",
            "weight_pct": 50.0,
            "is_major_assessment": False,
            "items": [{
                "item_id": "LPT2",
                "name": f"Final Lab Performance Task ({co_str})",
                "max_score": 50.0,
                "co_id": co_str,
                "weight_pct": 50.0,
                "clo_points": _clo_pts(50.0)
            }]
        })
        categories.append({
            "category_id": "FIN_LAB_SA2",
            "term": "Finals",
            "assessment_type": "SA",
            "assessment_code": "SA2",
            "name": "Final Practical Examination",
            "lec_lab": "Laboratory",
            "weight_pct": 50.0,
            "is_major_assessment": False,
            "items": [{
                "item_id": "FLE",
                "name": f"Final Practical Exam ({co_str})",
                "max_score": 50.0,
                "co_id": co_str,
                "weight_pct": 50.0,
                "clo_points": _clo_pts(50.0)
            }]
        })

    return categories


def auto_generate_class_record(doc: Dict[str, Any], force: bool = False) -> bool:
    """
    Automatically synchronizes and generates the Class Record matrix when:
      (a) Syllabus is approved through official review chain by Dean.
    
    Sequential Step-Gating:
      Steps 2-6 remain strictly locked until syllabus is approved by the Dean.
      Therefore, class record auto-generation is gated on syllabus Dean approval.
    """
    if not doc or not isinstance(doc, dict):
        return False

    import syllabus_workflow
    if not force and not syllabus_workflow.is_approved(doc):
        return False

    bp = doc.get("blueprint")
    if not isinstance(bp, dict):
        return False

    meta = bp.get("metadata") or {}
    course_code = (doc.get("course_code") or meta.get("course_code") or "EE 211").strip()
    sec = (doc.get("section") or meta.get("section") or "1A").strip()
    prog_code = (doc.get("program") or meta.get("program_code") or "EE").strip()
    lec_lab = meta.get("lec_lab") or doc.get("lec_lab") or "Lecture"
    credit_units = meta.get("credit_units") or "3.0 Units"
    cid = doc.get("id") or doc.get("course_id") or ""

    clos = [c.get("co_id") for c in (bp.get("course_outcomes") or []) if isinstance(c, dict) and c.get("co_id")]
    if not clos:
        clos = ["CLO1", "CLO2"]

    # 1. Ensure categories & items exist
    categories = bp.get("categories") or []
    has_items = any(bool(c.get("items")) for c in categories if isinstance(c, dict))
    if not has_items:
        sync_blueprint_assessments_from_activities(bp)
        categories = bp.get("categories") or []
        has_items = any(bool(c.get("items")) for c in categories if isinstance(c, dict))

    if not has_items:
        bp["categories"] = get_standard_categories_and_items(course_code, lec_lab, credit_units, clos)
        categories = bp["categories"]
        # Also populate syllabus_assessment_activities if placeholder
        acts = meta.get("syllabus_assessment_activities") or []
        if not acts or all(not (a.get("code") or a.get("activity")) for a in acts if isinstance(a, dict)):
            meta["syllabus_assessment_activities"] = [
                {"type": "Formative", "code": "FA1", "activity": "Group Activity / Assignment", "description": "Formative exercises and group problem solving", "clo_aligned": ", ".join(clos), "weight_pct": 0, "items_midterm": 1, "items_finals": 1, "items_per_term": 1, "is_major_assessment": False, "major_scope": "independent", "lec_lab": "Lecture", "rubric_ref": ""},
                {"type": "Formative", "code": "FA2", "activity": "Worksheet / Simulation Exercise", "description": "Laboratory / simulation worksheets and exercises", "clo_aligned": ", ".join(clos), "weight_pct": 0, "items_midterm": 1, "items_finals": 1, "items_per_term": 1, "is_major_assessment": False, "major_scope": "independent", "lec_lab": "Lecture", "rubric_ref": ""},
                {"type": "Summative", "code": "SA1", "activity": "Summative Quizzes", "description": "Closed-book quizzes assessing module competencies", "clo_aligned": ", ".join(clos), "weight_pct": 40.0, "items_midterm": 2, "items_finals": 2, "items_per_term": 2, "is_major_assessment": False, "major_scope": "independent", "lec_lab": "Lecture", "rubric_ref": ""},
                {"type": "Summative", "code": "SA2", "activity": "Term Examination", "description": "Midterm and final term examinations", "clo_aligned": ", ".join(clos), "weight_pct": 60.0, "items_midterm": 1, "items_finals": 1, "items_per_term": 1, "is_major_assessment": False, "major_scope": "independent", "lec_lab": "Lecture", "rubric_ref": ""},
            ]

    # Extract all item keys (e.g. Q1__CLO1, MTE__CLO1, etc.)
    all_items: List[Dict[str, Any]] = []
    item_keys: List[str] = []
    for cat in categories:
        if not isinstance(cat, dict):
            continue
        for it in cat.get("items") or []:
            if isinstance(it, dict) and it.get("item_id"):
                all_items.append(it)
                item_id = it.get("item_id")
                co_str = str(it.get("co_id") or "")
                aligned_clos = [c.strip().upper() for c in re.split(r"[,;/]+", co_str) if c.strip()]
                if aligned_clos:
                    for c in aligned_clos:
                        item_keys.append(f"{item_id}__{c}")
                else:
                    item_keys.append(item_id)

    # 2. Populate enrolled students from Database & Syllabus Acknowledgments
    students = bp.setdefault("students", [])

    def _norm(s: str) -> str:
        return re.sub(r"[^A-Za-z0-9]", "", str(s or "")).lower()

    existing_by_id = {}
    existing_by_name = {}
    for st in students:
        sid = str(st.get("student_id") or "").strip()
        if sid:
            existing_by_id[_norm(sid)] = st
        sname = str(st.get("name") or f"{st.get('last_name', '')}, {st.get('first_name', '')}".strip(", ")).strip().lower()
        if sname:
            existing_by_name[sname] = st

    # Fetch from SQLite app_students if students list is empty (initial setup ONLY)
    is_cr_init = bool(bp.get("class_record_initialized") or doc.get("class_record_initialized") or bp.get("students_initialized"))
    removed_sids = set(str(x).strip().lower() for x in (bp.get("removed_student_ids") or []))

    if not is_cr_init:
        if not students:
            try:
                import db_persistence
                enrolled_db_students = db_persistence.get_enrolled_students_for_course(cid, sec, prog_code, exclude_student_ids=removed_sids)
                for en in enrolled_db_students:
                    en_sid = str(en.get("student_id") or "").strip().lower()
                    if en_sid and en_sid in removed_sids:
                        continue
                    students.append(en)
                    sid = str(en.get("student_id") or "").strip()
                    if sid:
                        existing_by_id[_norm(sid)] = en
                    sname = str(en.get("name") or "").strip().lower()
                    if sname:
                        existing_by_name[sname] = en
            except Exception as _e:
                logger.debug("Error querying enrolled students in auto_generate_class_record: %s", _e)
        bp["class_record_initialized"] = True
        doc["class_record_initialized"] = True

    # Also merge syllabus acknowledgments if any
    wf = doc.get("workflow") or {}
    acks = doc.get("student_acknowledgments") or wf.get("student_acknowledgments") or []
    for ack in acks:
        if not isinstance(ack, dict):
            continue
        ack_sid = str(ack.get("student_id") or "").strip()
        ack_name = str(ack.get("student_name") or ack.get("name") or "").strip()
        if not ack_sid and not ack_name:
            continue
        if ack_sid.lower() in removed_sids:
            continue

        st_match = None
        if ack_sid and _norm(ack_sid) in existing_by_id:
            st_match = existing_by_id[_norm(ack_sid)]
        elif ack_name and ack_name.lower() in existing_by_name:
            st_match = existing_by_name[ack_name.lower()]

        # Only create and append a new student from acknowledgment if class record has not been initialized yet
        if not st_match and not is_cr_init:
            if "," in ack_name:
                parts = [p.strip() for p in ack_name.split(",", 1)]
                last_name = parts[0]
                first_name = parts[1]
                mi = ""
                m_mi = re.search(r"\s+([A-Za-z])\.?$", first_name)
                if m_mi:
                    mi = m_mi.group(1)
                    first_name = first_name[:m_mi.start()].strip()
            else:
                parts = ack_name.rsplit(" ", 1)
                if len(parts) == 2:
                    first_name = parts[0].strip()
                    last_name = parts[1].strip()
                    mi = ""
                else:
                    first_name = ack_name
                    last_name = ""
                    mi = ""

            st_match = {
                "student_id": ack_sid or f"2026-{len(students)+1:04d}",
                "last_name": last_name,
                "first_name": first_name,
                "middle_initial": mi,
                "name": ack_name or f"{last_name}, {first_name}".strip(", "),
                "email": ack.get("email") or "",
                "program_year": sec,
                "scores": {},
                "assessment_acknowledgments": {},
            }
            students.append(st_match)
            if ack_sid:
                existing_by_id[_norm(ack_sid)] = st_match
            if ack_name:
                existing_by_name[ack_name.lower()] = st_match

    # Bind assessment columns for all students
    for st in students:
        sc = st.setdefault("scores", {})
        for k in item_keys:
            if k not in sc:
                sc[k] = None

    return True


def _hydrate_clo_report_workflow(doc: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Restores doc['clo_report_workflow'] from blueprint mirror when SQLite omits top-level column."""
    if not isinstance(doc, dict):
        return doc
    clo_wf = doc.get("clo_report_workflow")
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    mirror = bp.get("_clo_report_workflow") if isinstance(bp, dict) else None
    if (not isinstance(clo_wf, dict) or not clo_wf.get("status")) and isinstance(mirror, dict) and mirror.get("status"):
        doc["clo_report_workflow"] = copy.deepcopy(mirror)
    else:
        clo_report_workflow.get_clo_report_workflow(doc)
    return doc


def _sync_clo_report_workflow_mirror(doc: Dict[str, Any]) -> Dict[str, Any]:
    """Keeps doc['clo_report_workflow'] mirrored inside blueprint['_clo_report_workflow'] for SQLite round-trips."""
    clo_wf = clo_report_workflow.get_clo_report_workflow(doc)
    bp = doc.setdefault("blueprint", {})
    if isinstance(bp, dict):
        bp["_clo_report_workflow"] = copy.deepcopy(clo_wf)
    return clo_wf


def _finalize_loaded_course_doc(doc: Dict[str, Any], safe_id: str, sync_activities: bool = True) -> Dict[str, Any]:
    """Hydrates read-time defaults/acks/class-record without re-writing unchanged docs."""
    _hydrate_clo_report_workflow(doc)
    bp = doc.get("blueprint")
    if isinstance(bp, dict):
        if "rubrics" not in bp:
            bp["rubrics"] = []
        if sync_activities:
            sync_blueprint_assessments_from_activities(bp)
    _sync_student_acknowledgments_from_store(doc)
    _sync_cqi_plan(doc)
    _sync_clo_report_workflow_mirror(doc)
    auto_generate_class_record(doc)
    if isinstance(bp, dict) and "tos" in bp:
        doc["tos"] = bp["tos"]
    wf = doc.get("workflow") if isinstance(doc.get("workflow"), dict) else {}
    if (wf.get("status") or "").strip().lower() == "for_student_acknowledgment":
        try:
            syllabus_workflow.sync_student_ack_threshold_transition(doc, persist_fn=save_course_doc)
        except Exception as _sync_err:
            logger.warning("Retroactive student-ack transition persist failed for %s: %s", safe_id, _sync_err)
    return doc


def get_course(username: str, course_id: str) -> Optional[Dict[str, Any]]:
    safe_id = re.sub(r"[^A-Za-z0-9_-]+", "", course_id)
    try:
        import db_persistence
        db_doc = db_persistence.load_course_from_db(safe_id)
        if db_doc:
            return _finalize_loaded_course_doc(db_doc, safe_id, sync_activities=True)
    except Exception:
        pass
    user_dir = _get_user_courses_dir(username)
    fp = os.path.join(user_dir, f"{safe_id}.json")
    if os.path.exists(fp):
        try:
            with open(fp, "r", encoding="utf-8") as f:
                doc = json.load(f)
                return _finalize_loaded_course_doc(doc, safe_id, sync_activities=False)
        except Exception:
            pass

    # If not in user's direct folder, search other user folders if user is an author or admin
    doc = find_course(course_id)
    if doc:
        authors = get_doc_authors(doc)
        author_unames = [(a.get("username") or "").strip().lower() for a in authors]
        u_lower = (username or "").strip().lower()
        if u_lower == (doc.get("owner") or "").lower() or u_lower in author_unames or username == "admin":
            return doc
    return None


def _roster_identity_signature(students: Optional[List[Dict[str, Any]]]) -> List[Tuple[str, str, str, str, str]]:
    """Returns a normalized sorted signature of roster identity fields (ID, name, email)."""
    sig: List[Tuple[str, str, str, str, str]] = []
    for st in (students or []):
        if not isinstance(st, dict):
            continue
        sid = re.sub(r"\s*-\s*", "-", str(st.get("student_id") or "").strip()).lower()
        last = " ".join(str(st.get("last_name") or "").strip().lower().split())
        first = " ".join(str(st.get("first_name") or "").strip().lower().split())
        name = " ".join(str(st.get("name") or "").strip().lower().split())
        email = str(st.get("email") or "").strip().lower()
        sig.append((sid, last, first, name, email))
    sig.sort()
    return sig


def _find_course_raw(course_id: str) -> Optional[Dict[str, Any]]:
    """Loads raw course document from DB/JSON without triggering full app_students collection scans."""
    safe_id = re.sub(r"[^A-Za-z0-9_-]+", "", course_id)
    if not safe_id:
        return None
    use_fb = bool(getattr(config, "USE_FIREBASE", False)) if "config" in globals() else False
    db_doc = None
    try:
        import db_persistence
        db_doc = db_persistence.load_course_from_db(safe_id)
    except Exception:
        db_doc = None

    if use_fb and db_doc:
        return _hydrate_clo_report_workflow(db_doc)

    json_doc = None
    if os.path.exists(COURSES_BASE_DIR):
        for uname in os.listdir(COURSES_BASE_DIR):
            user_dir = os.path.join(COURSES_BASE_DIR, uname)
            if os.path.isdir(user_dir):
                fp = os.path.join(user_dir, f"{safe_id}.json")
                if os.path.exists(fp):
                    try:
                        with open(fp, "r", encoding="utf-8") as f:
                            cand = json.load(f)
                        json_doc = _prefer_fresher_course_doc(json_doc, cand)
                    except Exception:
                        continue

    chosen = db_doc if use_fb else _prefer_fresher_course_doc(db_doc, json_doc)
    return _hydrate_clo_report_workflow(chosen)


def _sync_student_afg_fields(doc: Dict[str, Any]) -> None:
    """
    Computes and persists `afg`, `afg_rounded`, and `transmuted_grade` on each student dict
    in `blueprint["students"]` using exact half-up rounding and USeP transmutation.
    """
    if not isinstance(doc, dict):
        return
    bp = doc.get("blueprint")
    if not isinstance(bp, dict):
        return
    students = bp.get("students")
    if not isinstance(students, list) or not students:
        return

    meta = bp.get("metadata") or {}
    categories = bp.get("categories") or []
    passing_pct = float(meta.get("passing_percentage") or 75.0)
    ttable = build_transmutation_table(passing_pct)

    for st in students:
        if not isinstance(st, dict):
            continue
        computed = compute_student_afg_fields(st, categories, meta, ttable=ttable)
        st["afg"] = computed["afg"]
        st["afg_rounded"] = computed["afg_rounded"]
        st["transmuted_grade"] = computed["transmuted_grade"]
        special_gs = computed.get("grade_status") or ""
        if special_gs in ("INC", "DRP"):
            st["grade_status"] = special_gs


def save_course(username: str, course_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    Saves or updates course blueprint, authors, and summary metadata.
    Preserves original initializer/owner when edited by co-authors.
    Skips expensive full app_students collection streams when the student roster is unchanged.
    """
    safe_id = re.sub(r"[^A-Za-z0-9_-]+", "", course_id)
    existing = _find_course_raw(safe_id) or {}

    # Target directory and owner: always maintain original owner if course already exists
    if existing:
        orig_owner = existing.get("owner") or username
    else:
        orig_owner = username

    user_dir = _get_user_courses_dir(orig_owner)
    fp = os.path.join(user_dir, f"{safe_id}.json")

    bp_dict = payload.get("blueprint") or payload.get("blueprint_dict") or existing.get("blueprint") or {}
    meta = bp_dict.get("metadata", {})

    now_iso = time_utils.now_iso()
    created_at = existing.get("created_at") or now_iso

    course_code = (payload.get("course_code") or meta.get("course_code") or existing.get("course_code") or "Course").strip()
    course_title = (payload.get("course_title") or meta.get("course_title") or existing.get("course_title") or "").strip()
    section = (payload.get("section") or meta.get("section") or existing.get("section") or "1A").strip()
    semester_ay = (payload.get("semester_ay") or meta.get("semester_ay") or existing.get("semester_ay") or "1st Semester, A.Y. 2026-2027").strip()
    if payload.get("schedule"):
        meta["schedule"] = str(payload.get("schedule")).strip()

    # Enforce syllabus workflow locks on blueprint (existing workflow cannot be forged)
    if existing:
        existing_wf = existing.get("workflow")
        wf = copy.deepcopy(existing_wf) if isinstance(existing_wf, dict) and existing_wf else syllabus_workflow.default_workflow()
        existing_is_approved = (
            wf.get("status") == "approved"
            or bool(wf.get("dean_approved"))
            or bool(existing.get("dean_approved"))
            or bool(existing.get("is_approved"))
            or existing.get("workflow_status") == "approved"
        )
        rev_req = wf.get("revision_request") if isinstance(wf.get("revision_request"), dict) else {}
        is_rev_unlocked = (
            wf.get("status") in syllabus_workflow.EDITABLE_STATUSES
            and rev_req.get("status") == "approved"
        )
        if existing_is_approved and wf.get("status") not in syllabus_workflow.REVISION_STATUSES and not is_rev_unlocked:
            wf["status"] = "approved"
            wf["status_label"] = syllabus_workflow.STATUS_LABELS["approved"]
            wf["approved"] = True
            wf["is_locked"] = True
            wf["dean_approved"] = True
            if not wf.get("dean_approved_at"):
                wf["dean_approved_at"] = existing.get("dean_approved_at") or wf.get("approved_at")
            if not wf.get("dean_approved_by"):
                wf["dean_approved_by"] = existing.get("dean_approved_by")
            if not wf.get("approved_at"):
                wf["approved_at"] = wf.get("dean_approved_at")
    else:
        payload_wf = payload.get("workflow")
        wf = copy.deepcopy(payload_wf) if isinstance(payload_wf, dict) and payload_wf else syllabus_workflow.default_workflow()

    temp_doc = {"blueprint": existing.get("blueprint"), "workflow": wf, "owner": orig_owner, "dean_approved": existing.get("dean_approved")}
    bp_dict = syllabus_workflow.enforce_locks(temp_doc, bp_dict)
    _sync_cqi_plan({"blueprint": bp_dict})

    # Enforce class record grade locks (freeze student scores when under sign-off or finalized)
    cr_wf = existing.get("class_record_workflow") or payload.get("class_record_workflow") or class_record_workflow.default_class_record_workflow(username)
    is_cr_locked = bool(existing and class_record_workflow.is_class_record_locked({"class_record_workflow": cr_wf}))
    if is_cr_locked:
        old_bp = existing.get("blueprint") or {}
        if "students" in old_bp:
            bp_dict["students"] = old_bp["students"]
        if "categories" in old_bp:
            bp_dict["categories"] = old_bp["categories"]

    # Preserve CLO report workflow state & freeze CLO report content when locked/approved
    raw_clo_wf = existing.get("clo_report_workflow") if existing else payload.get("clo_report_workflow")
    if not isinstance(raw_clo_wf, dict) or not raw_clo_wf.get("status"):
        clo_wf = clo_report_workflow.default_clo_report_workflow(orig_owner)
    else:
        clo_wf = copy.deepcopy(raw_clo_wf)
        clo_wf["is_owner_program_head"] = clo_report_workflow.is_owner_program_head(orig_owner)
    if existing and clo_report_workflow.is_clo_report_locked(existing):
        old_bp = existing.get("blueprint") or {}
        if "clo_report" in old_bp:
            bp_dict["clo_report"] = copy.deepcopy(old_bp["clo_report"])
        old_meta = old_bp.get("metadata") or {}
        if "course_assessment_plan" in old_meta:
            bp_dict.setdefault("metadata", {})["course_assessment_plan"] = copy.deepcopy(old_meta["course_assessment_plan"])
        for _cmk in ("clo_report_data", "clo_report_synced_hash", "clo_report_notes"):
            if _cmk in old_meta:
                bp_dict.setdefault("metadata", {})[_cmk] = copy.deepcopy(old_meta[_cmk])

    # Detect whether roster membership/names/emails actually changed vs existing course
    existing_students = (existing.get("blueprint") or {}).get("students") or []
    current_students = bp_dict.get("students")
    roster_changed = (
        not existing
        or (
            current_students is not None
            and _roster_identity_signature(existing_students) != _roster_identity_signature(current_students)
        )
    )

    if current_students is not None:
        bp_dict["class_record_initialized"] = True
        if roster_changed:
            new_sids = set(str(s.get("student_id") or "").strip().lower() for s in current_students if s.get("student_id"))
            removed_sids_list = bp_dict.setdefault("removed_student_ids", [])
            # Never mark an enrolled student as removed
            bp_dict["removed_student_ids"] = [x for x in removed_sids_list if str(x).strip().lower() not in new_sids]
            removed_sids_list = bp_dict["removed_student_ids"]
            for st in existing_students:
                s_id = str(st.get("student_id") or "").strip().lower()
                if s_id and s_id not in new_sids:
                    if s_id not in removed_sids_list:
                        removed_sids_list.append(s_id)
                    try:
                        import student_store
                        student_store.disenroll_student_from_course(s_id, safe_id)
                    except Exception:
                        pass

    existing_ack_map = {}
    for st in existing_students:
        s_id = str(st.get("student_id") or "").strip().lower()
        if s_id and st.get("assessment_acknowledgments"):
            existing_ack_map[s_id] = dict(st.get("assessment_acknowledgments") or {})

    # Only stream app_students store when roster changed (avoids full collection stream on score edits)
    if roster_changed:
        try:
            from student_store import _load_students
            all_students_store = _load_students()
            for s_norm_id, s_prof in all_students_store.items():
                c_acks = (s_prof.get("assessment_acknowledgments") or {}).get(safe_id) or {}
                if c_acks:
                    st_id_clean = str(s_prof.get("student_id") or s_norm_id).strip().lower()
                    target_acks = existing_ack_map.setdefault(st_id_clean, {})
                    for it_id, ack_entry in c_acks.items():
                        if it_id not in target_acks or (not target_acks[it_id].get("acknowledged") and ack_entry.get("acknowledged")):
                            target_acks[it_id] = ack_entry
        except Exception:
            pass

    for st in bp_dict.get("students", []):
        s_id = str(st.get("student_id") or "").strip().lower()
        s_digits = re.sub(r"\D", "", s_id)
        matched_acks = existing_ack_map.get(s_id)
        if not matched_acks and s_digits and len(s_digits) >= 4:
            for k_id, v_acks in existing_ack_map.items():
                k_digits = re.sub(r"\D", "", k_id)
                if k_digits and k_digits == s_digits:
                    matched_acks = v_acks
                    break

        if matched_acks:
            cur_acks = st.setdefault("assessment_acknowledgments", {})
            for it_id, ack_val in matched_acks.items():
                if it_id not in cur_acks or not cur_acks[it_id].get("acknowledged"):
                    cur_acks[it_id] = ack_val
                elif not cur_acks[it_id].get("signature_data") and ack_val.get("signature_data"):
                    cur_acks[it_id]["signature_data"] = ack_val.get("signature_data")

    programs = payload.get("programs") or meta.get("programs") or []
    sections = payload.get("sections")
    if not sections:
        explicit_sec = payload.get("section") or meta.get("section")
        existing_sec = existing.get("section") or ((existing.get("blueprint") or {}).get("metadata") or {}).get("section")
        if payload.get("section") or (explicit_sec and existing_sec and explicit_sec != existing_sec):
            sections = [s.strip() for s in str(section).split(",") if s.strip()]
        else:
            sections = meta.get("sections") or []
    if not sections and section:
        sections = [s.strip() for s in section.split(",") if s.strip()]
    elif sections:
        section = ", ".join(sections)

    if not programs and (payload.get("program_code") or meta.get("program_code")):
        programs = [p.strip() for p in (payload.get("program_code") or meta.get("program_code")).split(",") if p.strip()]

    # Synchronize metadata inside blueprint as well (preserve locked syllabus metadata hash!)
    is_locked_now = syllabus_workflow.is_syllabus_locked({"workflow": wf, "dean_approved": wf.get("dean_approved")})
    if "metadata" in bp_dict:
        if is_locked_now:
            bp_dict["metadata"]["section"] = section
        else:
            bp_dict["metadata"]["course_code"] = course_code
            bp_dict["metadata"]["course_title"] = course_title
            bp_dict["metadata"]["section"] = section
            bp_dict["metadata"]["sections"] = sections
            bp_dict["metadata"]["programs"] = programs
            if programs:
                bp_dict["metadata"]["program_code"] = ", ".join(programs)
            bp_dict["metadata"]["semester_ay"] = semester_ay

    # Sanitize & extract authors
    raw_authors = payload.get("authors") or meta.get("authors") or existing.get("authors") or []
    temp_auth_doc = {"owner": orig_owner, "authors": raw_authors, "blueprint": bp_dict}
    cleaned_authors = get_doc_authors(temp_auth_doc)
    if "metadata" in bp_dict and not is_locked_now:
        bp_dict["metadata"]["authors"] = cleaned_authors

    acks = payload.get("student_acknowledgments") or existing.get("student_acknowledgments") or (wf.get("student_acknowledgments") if isinstance(wf, dict) else None) or []
    removed_sids_set = {
        syllabus_workflow.normalize_student_ack_id(x)
        for x in bp_dict.get("removed_student_ids", [])
        if syllabus_workflow.normalize_student_ack_id(x)
    }
    if removed_sids_set:
        acks = [a for a in acks if syllabus_workflow.normalize_student_ack_id(a.get("student_id")) not in removed_sids_set]
    if isinstance(wf, dict) and "student_acknowledgments" not in wf and acks:
        wf["student_acknowledgments"] = acks
    elif isinstance(wf, dict) and "student_acknowledgments" in wf and removed_sids_set:
        wf["student_acknowledgments"] = [a for a in wf["student_acknowledgments"] if syllabus_workflow.normalize_student_ack_id(a.get("student_id")) not in removed_sids_set]
    bp_dict["student_acknowledgments"] = acks

    last_mod_by = (username or "").strip() if isinstance(username, str) else username
    doc = {
        "id": safe_id,
        "owner": orig_owner,
        "authors": cleaned_authors,
        "created_at": created_at,
        "updated_at": now_iso,
        "course_code": course_code,
        "course_title": course_title,
        "section": section,
        "semester_ay": semester_ay,
        "schedule": meta.get("schedule") or "TBA",
        "blueprint": bp_dict,
        "workflow": wf,
        "class_record_workflow": cr_wf,
        "clo_report_workflow": clo_wf,
        "student_acknowledgments": acks,
    }
    if last_mod_by:
        doc["last_modified_by"] = last_mod_by
    elif existing.get("last_modified_by"):
        doc["last_modified_by"] = existing.get("last_modified_by")
    _sync_clo_report_workflow_mirror(doc)
    syllabus_workflow._sync_doc_workflow_flags(doc, wf)

    # Synchronize activities to categories if categories empty
    sync_blueprint_assessments_from_activities(bp_dict)
    auto_generate_class_record(doc)
    if bp_dict.get("students") and not is_cr_locked:
        _sync_student_afg_fields(doc)
    if not clo_report_workflow.is_clo_report_locked(doc):
        try:
            if existing:
                old_sig = clo_narrative_engine.compute_score_signature(existing.get("blueprint") or {})
                new_sig = clo_narrative_engine.compute_score_signature(bp_dict)
                if old_sig != new_sig:
                    clo_narrative_engine.refresh_clo_narratives_on_score_change(doc)
            elif bp_dict.get("students") and not ((bp_dict.get("clo_report") or {}).get("remarks_by_clo")):
                clo_narrative_engine.refresh_clo_narratives_on_score_change(doc)
        except Exception as _clo_err:
            logger.debug("CLO narrative refresh skipped in save_course: %s", _clo_err)
    if roster_changed:
        _sync_student_acknowledgments_from_store(doc)
        if bp_dict.get("students"):
            try:
                import student_store
                student_store.sync_course_roster_students(doc)
            except Exception as _e:
                logger.debug("Error syncing course roster students to store: %s", _e)
    transitioned_here, ack_stats = syllabus_workflow.sync_student_ack_threshold_transition(
        doc,
        triggered_by=username or "system",
        notify=False,
    )

    # Save to DB (Firestore when USE_FIREBASE=true, SQLite otherwise)
    use_fb = bool(getattr(config, "USE_FIREBASE", False)) if "config" in globals() else False
    try:
        import db_persistence
        db_persistence.save_course_to_db(doc)
    except Exception as _e:
        logger.warning("Error saving course to DB: %s", _e)
        if use_fb:
            raise

    for attempt in range(5):
        try:
            with open(fp, "w", encoding="utf-8") as f:
                json.dump(doc, f, indent=2)
            break
        except (PermissionError, OSError):
            import time
            time.sleep(0.05)

    if transitioned_here:
        syllabus_workflow._notify_dean_student_ack_threshold_met(doc, ack_stats)

    return doc


def patch_course_delta(
    course_id: str,
    delta_payload: Dict[str, Any],
    actor: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Applies surgical partial updates to an existing course without full payload replacement
    or redundant app_students collection scans.
    Supports:
      - score_updates: [{student_index, student_id, col_key, score}]
      - blueprint_patch: partial dict of changed blueprint keys
      - students_patch / student_patches: partial student row updates
      - optional top-level metadata keys (title, code, section, semester, academic_year)
    Preserves server-authoritative approval/lock state and Asia/Manila timestamps.
    Returns (updated_doc, error_message).
    """
    safe_id = re.sub(r"[^A-Za-z0-9_-]+", "", str(course_id or ""))
    if not safe_id:
        return None, "Invalid course_id."
    if not isinstance(delta_payload, dict):
        return None, "Delta payload must be a JSON object."

    existing = _find_course_raw(safe_id)
    if not existing:
        return None, f"Course '{course_id}' not found."

    if syllabus_workflow.is_syllabus_in_review(existing) and syllabus_workflow.delta_modifies_syllabus(
        existing.get("blueprint") or {}, delta_payload
    ):
        raise syllabus_workflow.WorkflowLockedError(
            "Syllabus is currently In Review and locked against edits. "
            "Changes require the syllabus to be returned for revision by a reviewer."
        )

    doc = copy.deepcopy(existing)
    orig_owner = doc.get("owner") or actor or "default"
    bp = doc.setdefault("blueprint", {})
    if not isinstance(bp, dict):
        bp = {}
        doc["blueprint"] = bp
    existing_students = copy.deepcopy(bp.get("students") or [])

    # Preserve server-authoritative workflow & class record lock state
    wf = doc.get("workflow") if isinstance(doc.get("workflow"), dict) else syllabus_workflow.default_workflow()
    cr_wf = doc.get("class_record_workflow") if isinstance(doc.get("class_record_workflow"), dict) else class_record_workflow.default_class_record_workflow(orig_owner)
    clo_wf = doc.get("clo_report_workflow") if isinstance(doc.get("clo_report_workflow"), dict) else clo_report_workflow.default_clo_report_workflow(orig_owner)
    doc["clo_report_workflow"] = clo_wf
    is_cr_locked = class_record_workflow.is_class_record_locked({"class_record_workflow": cr_wf})
    is_clo_locked = clo_report_workflow.is_clo_report_locked({"owner": orig_owner, "clo_report_workflow": clo_wf})
    is_syl_locked = syllabus_workflow.is_syllabus_locked({"workflow": wf, "dean_approved": wf.get("dean_approved") or doc.get("dean_approved")})

    score_updates = delta_payload.get("score_updates") or []
    student_patches = delta_payload.get("students_patch")
    if student_patches is None:
        student_patches = delta_payload.get("student_patches")

    if is_cr_locked and (score_updates or student_patches):
        return None, "Class record is locked during sign-off or finalization."

    clo_report_patch = delta_payload.get("clo_report_patch")
    cap_list = delta_payload.get("course_assessment_plan")
    bp_patch = delta_payload.get("blueprint_patch")
    bp_touches_clo = isinstance(bp_patch, dict) and (
        "clo_report" in bp_patch
        or (isinstance(bp_patch.get("metadata"), dict) and any(
            k in bp_patch["metadata"]
            for k in ("course_assessment_plan", "clo_report_data", "clo_report_synced_hash", "clo_report_notes")
        ))
    )
    if is_clo_locked and (clo_report_patch is not None or cap_list is not None or bp_touches_clo):
        return None, "CLO report is locked during review or after approval."

    # 1. Apply blueprint_patch (dict merge on metadata/course_info/grading_plan; replace on list/section keys)
    if isinstance(bp_patch, dict):
        for k, v in bp_patch.items():
            if k in ("student_acknowledgments",):
                continue
            if k in ("metadata", "course_info", "grading_plan") and isinstance(v, dict) and isinstance(bp.get(k), dict):
                bp[k].update(copy.deepcopy(v))
            else:
                bp[k] = copy.deepcopy(v)
                if k == "tos":
                    doc["tos"] = copy.deepcopy(v)

    # 1b. Apply surgical CLO Report / Course Assessment Plan delta updates
    if isinstance(clo_report_patch, dict):
        clo_rep = bp.setdefault("clo_report", {})
        if not isinstance(clo_rep, dict):
            clo_rep = {}
            bp["clo_report"] = clo_rep
        prev_remarks = dict(clo_rep.get("remarks_by_clo") or {}) if isinstance(clo_rep.get("remarks_by_clo"), dict) else {}
        prev_actions = dict(clo_rep.get("actions_needed_by_clo") or {}) if isinstance(clo_rep.get("actions_needed_by_clo"), dict) else {}
        prev_general = str(clo_rep.get("general_remarks") or "")
        explicit_auto = clo_report_patch.get("auto_generated_by_clo") if isinstance(clo_report_patch.get("auto_generated_by_clo"), dict) else {}

        for ck, cv in clo_report_patch.items():
            if ck in ("remarks_by_clo", "actions_needed_by_clo", "target_overrides", "auto_generated_by_clo") and isinstance(cv, dict) and isinstance(clo_rep.get(ck), dict):
                clo_rep[ck].update(copy.deepcopy(cv))
            else:
                clo_rep[ck] = copy.deepcopy(cv)

        auto_map = clo_rep.setdefault("auto_generated_by_clo", {})
        if not isinstance(auto_map, dict):
            auto_map = {}
            clo_rep["auto_generated_by_clo"] = auto_map
        for field_key, prev_map in (("remarks_by_clo", prev_remarks), ("actions_needed_by_clo", prev_actions)):
            patched_map = clo_report_patch.get(field_key)
            if isinstance(patched_map, dict):
                for co_k, new_val in patched_map.items():
                    if co_k not in explicit_auto:
                        new_s = str(new_val or "").strip()
                        old_s = str(prev_map.get(co_k) or "").strip()
                        if new_s and new_s != old_s:
                            auto_map[co_k] = False
        if "general_remarks" in clo_report_patch and "manual_general_remarks" not in clo_report_patch:
            new_gen = str(clo_report_patch.get("general_remarks") or "").strip()
            if new_gen and new_gen != prev_general.strip():
                clo_rep["manual_general_remarks"] = True
                clo_rep["auto_generated_general_remarks"] = False

        clo_rep["updated_at"] = time_utils.now_iso()
    if isinstance(cap_list, list):
        bp.setdefault("metadata", {})["course_assessment_plan"] = copy.deepcopy(cap_list)
        if isinstance(bp.get("clo_report"), dict):
            bp["clo_report"]["updated_at"] = time_utils.now_iso()

    # 2. Apply optional top-level metadata keys
    top_title = delta_payload.get("course_title") or delta_payload.get("title")
    top_code = delta_payload.get("course_code") or delta_payload.get("code")
    top_section = delta_payload.get("section")
    top_sem_ay = delta_payload.get("semester_ay")
    if not top_sem_ay:
        sem_part = str(delta_payload.get("semester") or "").strip()
        ay_part = str(delta_payload.get("academic_year") or "").strip()
        if sem_part and ay_part:
            top_sem_ay = f"{sem_part}, {ay_part}"
        elif sem_part or ay_part:
            top_sem_ay = sem_part or ay_part

    meta = bp.setdefault("metadata", {})
    if top_section is not None:
        sec_clean = str(top_section).strip()
        doc["section"] = sec_clean
        meta["section"] = sec_clean
    if not is_syl_locked:
        if top_title is not None:
            t_clean = str(top_title).strip()
            doc["course_title"] = t_clean
            meta["course_title"] = t_clean
        if top_code is not None:
            c_clean = str(top_code).strip()
            doc["course_code"] = c_clean
            meta["course_code"] = c_clean
        if top_sem_ay:
            sa_clean = str(top_sem_ay).strip()
            doc["semester_ay"] = sa_clean
            meta["semester_ay"] = sa_clean

    # Enforce syllabus locks so locked syllabus fields cannot be altered via delta
    bp = syllabus_workflow.enforce_locks(existing, bp)
    doc["blueprint"] = bp

    students = bp.setdefault("students", [])

    def _norm_sid(raw_sid: Any) -> str:
        return re.sub(r"\s*-\s*", "-", str(raw_sid or "").strip()).lower()

    def _find_student_row(s_idx: Any = None, s_id: Any = None) -> Optional[Dict[str, Any]]:
        norm_target = _norm_sid(s_id)
        if s_idx is not None:
            try:
                idx_int = int(s_idx)
                if 0 <= idx_int < len(students):
                    cand = students[idx_int]
                    if not norm_target or _norm_sid(cand.get("student_id")) == norm_target:
                        return cand
            except (TypeError, ValueError):
                pass
        if norm_target:
            for st in students:
                if _norm_sid(st.get("student_id")) == norm_target:
                    return st
        return None

    def _apply_student_patch_dict(target_st: Dict[str, Any], sp: Dict[str, Any]) -> None:
        for sk, sv in sp.items():
            if sk in ("student_index",):
                continue
            if sk in ("scores", "clo_scores") and isinstance(sv, dict):
                target_st.setdefault(sk, {}).update(copy.deepcopy(sv))
            elif sk == "assessment_acknowledgments" and isinstance(sv, dict):
                cur_acks = target_st.setdefault("assessment_acknowledgments", {})
                for ak_id, ak_val in sv.items():
                    if ak_id not in cur_acks or not cur_acks[ak_id].get("acknowledged"):
                        cur_acks[ak_id] = copy.deepcopy(ak_val)
            elif sk == "grade_status":
                raw_gs = str(sv or "").strip()
                target_st["grade_status"] = raw_gs
                if not raw_gs:
                    cur_tg = str(target_st.get("transmuted_grade") or "").strip().upper()
                    if cur_tg in ("INC", "INCOMPLETE", "DRP", "DROP", "DROPPED"):
                        target_st.pop("transmuted_grade", None)
            else:
                target_st[sk] = copy.deepcopy(sv)

    # 3. Apply students_patch / student_patches
    if isinstance(student_patches, list):
        for sp in student_patches:
            if not isinstance(sp, dict):
                continue
            target_st = _find_student_row(sp.get("student_index"), sp.get("student_id"))
            if target_st is not None:
                _apply_student_patch_dict(target_st, sp)
    elif isinstance(student_patches, dict):
        for s_key, sp in student_patches.items():
            if not isinstance(sp, dict):
                continue
            idx_guess = s_key if str(s_key).isdigit() else sp.get("student_index")
            sid_guess = sp.get("student_id") or (None if str(s_key).isdigit() else s_key)
            target_st = _find_student_row(idx_guess, sid_guess)
            if target_st is not None:
                _apply_student_patch_dict(target_st, sp)

    # 4. Apply surgical score_updates
    item_meta_map: Dict[str, Dict[str, Any]] = {}
    for cat in (bp.get("categories") or []):
        if isinstance(cat, dict):
            for it in (cat.get("items") or []):
                if isinstance(it, dict) and it.get("item_id"):
                    item_meta_map[str(it["item_id"])] = it

    for upd in (score_updates or []):
        if not isinstance(upd, dict):
            continue
        target_st = _find_student_row(upd.get("student_index"), upd.get("student_id"))
        if target_st is None:
            continue
        col_key = str(upd.get("col_key") or "").strip()
        if not col_key and upd.get("item_id"):
            iid = str(upd["item_id"]).strip()
            cid_part = str(upd.get("clo_id") or "").strip().upper()
            col_key = f"{iid}__{cid_part}" if cid_part else iid
        if not col_key:
            continue

        raw_score = upd.get("score")
        if raw_score is None or (isinstance(raw_score, str) and raw_score.strip() == ""):
            norm_val = None
        else:
            try:
                norm_val = round(float(raw_score), 2)
            except (TypeError, ValueError):
                continue

        clo_scores_map = target_st.setdefault("clo_scores", {})
        scores_map = target_st.setdefault("scores", {})
        clo_scores_map[col_key] = norm_val
        scores_map[col_key] = norm_val

        # Recompute aggregate item total in scores[item_id] when col_key is item_id__CLO
        if "__" in col_key:
            base_item_id = col_key.split("__", 1)[0]
            it_obj = item_meta_map.get(base_item_id)
            if it_obj is not None:
                raw_co = str(it_obj.get("co_id") or "")
                aligned = [c.strip().upper() for c in re.split(r"[,;/]+", raw_co) if c.strip()]
                prefix = f"{base_item_id}__"
                if aligned:
                    item_sum = 0.0
                    has_any = False
                    for c_id in aligned:
                        v = clo_scores_map.get(f"{prefix}{c_id}")
                        if v is None:
                            v = scores_map.get(f"{prefix}{c_id}")
                        if v is not None and str(v).strip() != "":
                            has_any = True
                            try:
                                item_sum += float(v)
                            except (TypeError, ValueError):
                                pass
                    if has_any:
                        it_max = float(it_obj.get("max_score") or 0.0)
                        if it_max > 0:
                            item_sum = min(it_max, item_sum)
                        scores_map[base_item_id] = round(item_sum, 2)
                else:
                    scores_map[base_item_id] = norm_val

    if students or score_updates:
        bp["class_record_initialized"] = True

    auto_generate_class_record(doc)
    bp_updated_grades = isinstance(bp_patch, dict) and any(
        k in bp_patch for k in ("students", "categories", "metadata")
    )
    if (score_updates or student_patches or bp_updated_grades) and not is_cr_locked:
        _sync_student_afg_fields(doc)
    if (score_updates or student_patches) and not is_clo_locked:
        try:
            clo_narrative_engine.refresh_clo_narratives_on_score_change(doc)
        except Exception as _clo_err:
            logger.debug("CLO narrative refresh skipped in patch_course_delta: %s", _clo_err)
    now_iso = time_utils.now_iso()
    doc["updated_at"] = now_iso
    doc["last_modified_by"] = actor or doc.get("last_modified_by") or orig_owner
    _sync_clo_report_workflow_mirror(doc)
    syllabus_workflow._sync_doc_workflow_flags(doc, wf)

    roster_changed = _roster_identity_signature(existing_students) != _roster_identity_signature(bp.get("students") or [])
    if roster_changed and bp.get("students"):
        try:
            import student_store
            student_store.sync_course_roster_students(doc)
        except Exception as _e:
            logger.debug("Error syncing course roster students in patch_course_delta: %s", _e)

    use_fb = bool(getattr(config, "USE_FIREBASE", False)) if "config" in globals() else False
    if use_fb:
        try:
            import firebase_persistence
            field_updates: Dict[str, Any] = {
                "updated_at": now_iso,
                "last_modified_by": doc["last_modified_by"],
                "blueprint": doc["blueprint"],
            }
            if top_section is not None:
                field_updates["section"] = doc.get("section")
            if not is_syl_locked:
                if top_title is not None:
                    field_updates["course_title"] = doc.get("course_title")
                if top_code is not None:
                    field_updates["course_code"] = doc.get("course_code")
                if top_sem_ay:
                    field_updates["semester_ay"] = doc.get("semester_ay")
            firebase_persistence.patch_course_in_db(safe_id, field_updates, full_doc=doc)
        except Exception as _e:
            logger.warning("Error patching course in Firestore: %s", _e)
            raise
    else:
        try:
            import db_persistence
            db_persistence.save_course_to_db(doc)
        except Exception as _e:
            logger.warning("Error saving delta course to SQLite: %s", _e)

        user_dir = _get_user_courses_dir(orig_owner)
        fp = os.path.join(user_dir, f"{safe_id}.json")
        for attempt in range(5):
            try:
                with open(fp, "w", encoding="utf-8") as f:
                    json.dump(doc, f, indent=2)
                break
            except (PermissionError, OSError):
                import time
                time.sleep(0.05)

    return doc, None


def create_course(
    username: str,
    course_code: str = "EE 211",
    course_title: str = "Electrical Circuits 1",
    section: str = "EE 2A",
    semester_ay: str = "1st Semester, A.Y. 2026-2027",
    from_catalog: bool = False,
    catalog_course_data: Optional[Dict[str, Any]] = None,
    faculty_name: str = "",
    programs: Optional[List[str]] = None,
    sections: Optional[List[str]] = None,
    credit_units: Optional[str] = None,
    lec_lab: Optional[str] = None,
    contact_hours: Optional[str] = None,
    lecture_units: Optional[float] = None,
    lab_units: Optional[float] = None,
    schedule: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Creates a new subject entry under the user's account with multi-program & multi-section support.
    """
    # Ensure course_code never includes title
    if course_code and (" - " in course_code or " – " in course_code):
        delim = " - " if " - " in course_code else " – "
        parts = course_code.split(delim, 1)
        course_code = parts[0].strip()
        if not course_title or course_title == "Untitled Subject" or course_title == "Electrical Circuits 1":
            course_title = parts[1].strip()

    course_id = f"c_{uuid.uuid4().hex[:10]}"

    init_sections = sections or ([s.strip() for s in section.split(",") if s.strip()] if section else ["EE 2A"])
    init_section = ", ".join(init_sections)
    init_programs = programs or []

    # Auto-resolve faculty_name to account holder if blank
    if not faculty_name:
        try:
            from auth import _load_users
            u_info = _load_users().get(username, {})
            faculty_name = u_info.get("full_name") or ""
        except Exception:
            pass
    if not faculty_name:
        faculty_name = "Elwin Jay J. Tano"

    from sample_syllabus import get_designated_program_heads, DEFAULT_ORIENTATION_ROW, parse_sdg_string_to_table, parse_prereqs_coreqs_to_table
    from models import get_default_policies_table
    import academic_db

    heads = get_designated_program_heads(init_programs)
    computed_ph = " / ".join(heads)

    clean_course_code = course_code.strip()
    if " - " in clean_course_code or " – " in clean_course_code:
        clean_course_code = clean_course_code.split(" - ")[0].split(" – ")[0].strip()

    bp_prog_code = init_programs[0] if init_programs else "EE"
    primary_prog = init_programs[0] if init_programs else "BSEE"
    db_course = academic_db.get_course(clean_course_code, primary_prog) or academic_db.get_course(clean_course_code)

    def _lookup_catalog_course(code_str: str, prog_code: str) -> Optional[Dict[str, Any]]:
        norm_c = re.sub(r"\s+", " ", str(code_str or "")).strip().upper()
        if not norm_c:
            return None
        norm_p = re.sub(r"^BS", "", str(prog_code or "").strip().upper())
        try:
            cat = get_full_catalog() or {}
            fallback_match = None
            for col in (cat.get("colleges") or []):
                for dept in (col.get("departments") or []):
                    d_code = re.sub(r"^BS", "", str(dept.get("program_code") or "").strip().upper())
                    for c_item in (dept.get("courses") or []):
                        c_norm = re.sub(r"\s+", " ", str(c_item.get("code") or "")).strip().upper()
                        if c_norm == norm_c:
                            if not norm_p or d_code == norm_p:
                                return c_item
                            if fallback_match is None:
                                fallback_match = c_item
            return fallback_match
        except Exception:
            return None

    matched_catalog_course = _lookup_catalog_course(clean_course_code, primary_prog)

    if from_catalog and catalog_course_data:
        cat_code = (catalog_course_data.get("code") or clean_course_code).strip()
        if " - " in cat_code or " – " in cat_code:
            cat_code = cat_code.split(" - ")[0].split(" – ")[0].strip()
        cat_title = (catalog_course_data.get("title") or (db_course.get("course_title") if db_course else "") or course_title).strip()
        cat_yr = catalog_course_data.get("year_level") or (db_course.get("year_level") if db_course else "") or "Second Year"
        cat_sdgs = catalog_course_data.get("sdgs") or (db_course.get("sdgs") if db_course else "") or "7: Affordable and Clean Energy; 9: Industry, Innovation, and Infrastructure"
        prereqs = catalog_course_data.get("prereqs") or (db_course.get("prerequisites") if db_course else "") or ""
        coreqs = catalog_course_data.get("coreqs") or (db_course.get("corequisites") if db_course else "") or ""
        units = credit_units or catalog_course_data.get("credit_units") or (db_course.get("credit_units") if db_course else "") or "3.0 Units – Lecture"
        lec_lab_val = lec_lab or catalog_course_data.get("lec_lab") or (db_course.get("lec_lab") if db_course else "") or "Lecture"
        contact_hours_val = contact_hours or catalog_course_data.get("hours") or (db_course.get("contact_hours") if db_course else "") or "3 Hours/Week"
        desc = catalog_course_data.get("description") or (db_course.get("description") if db_course else "") or ""
        cat_pgo_pi = (
            catalog_course_data.get("pgo_pi")
            or (matched_catalog_course.get("pgo_pi") if matched_catalog_course else "")
            or (db_course.get("pgo_pi") or db_course.get("pgo") if db_course else "")
            or ""
        )
        cat_pgo_pi_mappings = (
            catalog_course_data.get("pgo_pi_mappings")
            or (matched_catalog_course.get("pgo_pi_mappings") if matched_catalog_course else None)
            or []
        )

        bp = get_blank_blueprint(
            course_code=cat_code,
            course_title=cat_title,
            section=init_section,
            semester_ay=semester_ay,
            faculty_name=faculty_name,
            credit_units=units,
            lecture_units=lecture_units,
            lab_units=lab_units,
            lec_lab=lec_lab_val,
            contact_hours=contact_hours_val,
            course_description=desc,
            prerequisites=prereqs,
            corequisites=coreqs,
            programs=init_programs if init_programs else None,
            sections=init_sections,
            program_code=bp_prog_code,
            program_head=computed_ph,
            dean_name="Joie D. Cataytay",
            year_level=cat_yr,
            sdg_alignments=cat_sdgs,
            pgo_pi_str=cat_pgo_pi,
            pgo_pi_mappings=cat_pgo_pi_mappings,
            schedule=schedule or "TBA",
        )
        bp.metadata.program_heads = heads
        bp.metadata.passing_percentage = 75.0
        bp.metadata.year_level = cat_yr
        bp.metadata.sdg_alignments = cat_sdgs
        bp.metadata.workload_description = ""
        bp.metadata.prereq_coreq_table = []
        bp.metadata.sdg_table = []
        bp.metadata.syllabus_assessment_activities = [{"type": "Summative", "code": "", "activity": "", "description": "", "clo_aligned": "", "weight_pct": 0, "items_midterm": 1, "items_finals": 1, "items_per_term": 1, "is_major_assessment": False, "major_scope": "independent", "lec_lab": "Lecture", "rubric_ref": ""}]
        bp.metadata.learning_plan_table = [dict(DEFAULT_ORIENTATION_ROW)]
        bp.metadata.references_table = [{"code": "[1]", "reference": ""}]
        bp.metadata.policies_table = get_default_policies_table()
        is_lec_lab = (bp.metadata.lab_units > 0 and bp.metadata.lecture_units > 0) or ("integrated" in str(bp.metadata.credit_units).lower() or "lecture/laboratory" in str(bp.metadata.lec_lab).lower())
        if is_lec_lab:
            bp.metadata.grading_system_type = "lecture_lab"
            bp.metadata.lecture_weight = 75.0
            bp.metadata.lab_weight = 25.0
        bp_dict = bp.to_dict()
    else:
        cust_title = course_title
        cust_yr = "Second Year"
        cust_prereqs = ""
        cust_coreqs = ""
        cust_units = "3.0 Units – Lecture"
        cust_lec_lab = "Lecture"
        cust_hours = "3 Hours/Week"
        cust_desc = ""
        cust_sdgs = "7: Affordable and Clean Energy; 9: Industry, Innovation, and Infrastructure"

        if credit_units:
            cust_units = credit_units
        if lec_lab:
            cust_lec_lab = lec_lab
        if contact_hours:
            cust_hours = contact_hours

        if db_course:
            if not cust_title or cust_title in ("Untitled Subject", "New Course"):
                cust_title = db_course.get("course_title") or cust_title
            cust_yr = db_course.get("year_level") or cust_yr
            cust_prereqs = db_course.get("prerequisites") or ""
            cust_coreqs = db_course.get("corequisites") or ""
            if not credit_units:
                cust_units = db_course.get("credit_units") or cust_units
            if not lec_lab:
                cust_lec_lab = db_course.get("lec_lab") or cust_lec_lab
            if not contact_hours:
                cust_hours = db_course.get("contact_hours") or cust_hours
            cust_desc = db_course.get("description") or ""
            cust_sdgs = db_course.get("sdgs") or cust_sdgs

        cust_pgo_pi = (
            (matched_catalog_course.get("pgo_pi") if matched_catalog_course else "")
            or (db_course.get("pgo_pi") or db_course.get("pgo") if db_course else "")
            or ""
        )
        cust_pgo_pi_mappings = (
            (matched_catalog_course.get("pgo_pi_mappings") if matched_catalog_course else None)
            or []
        )

        bp = get_blank_blueprint(
            course_code=clean_course_code,
            course_title=cust_title,
            section=init_section,
            semester_ay=semester_ay,
            faculty_name=faculty_name,
            credit_units=cust_units,
            lecture_units=lecture_units,
            lab_units=lab_units,
            lec_lab=cust_lec_lab,
            contact_hours=cust_hours,
            course_description=cust_desc,
            prerequisites=cust_prereqs,
            corequisites=cust_coreqs,
            programs=init_programs if init_programs else None,
            sections=init_sections,
            program_code=bp_prog_code,
            program_head=computed_ph,
            dean_name="Joie D. Cataytay",
            year_level=cust_yr,
            sdg_alignments=cust_sdgs,
            pgo_pi_str=cust_pgo_pi,
            pgo_pi_mappings=cust_pgo_pi_mappings,
            schedule=schedule or "TBA",
        )
        bp.metadata.program_heads = heads
        bp.metadata.passing_percentage = 75.0
        bp.metadata.year_level = cust_yr
        bp.metadata.sdg_alignments = cust_sdgs
        bp.metadata.workload_description = ""
        bp.metadata.prereq_coreq_table = []
        bp.metadata.sdg_table = []
        bp.metadata.syllabus_assessment_activities = [{"type": "Summative", "code": "", "activity": "", "description": "", "clo_aligned": "", "weight_pct": 0, "items_midterm": 1, "items_finals": 1, "items_per_term": 1, "is_major_assessment": False, "major_scope": "independent", "lec_lab": "Lecture", "rubric_ref": ""}]
        bp.metadata.learning_plan_table = [dict(DEFAULT_ORIENTATION_ROW)]
        bp.metadata.references_table = [{"code": "[1]", "reference": ""}]
        bp.metadata.policies_table = get_default_policies_table()
        is_lec_lab = (bp.metadata.lab_units > 0 and bp.metadata.lecture_units > 0) or ("integrated" in str(bp.metadata.credit_units).lower() or "lecture/laboratory" in str(bp.metadata.lec_lab).lower())
        if is_lec_lab:
            bp.metadata.grading_system_type = "lecture_lab"
            bp.metadata.lecture_weight = 75.0
            bp.metadata.lab_weight = 25.0
        bp_dict = bp.to_dict()

    payload = {
        "course_code": bp.metadata.course_code,
        "course_title": bp.metadata.course_title,
        "section": init_section,
        "sections": init_sections,
        "programs": bp.metadata.programs,
        "semester_ay": semester_ay,
        "schedule": bp.metadata.schedule or schedule or "TBA",
        "blueprint": bp_dict,
    }
    return save_course(username, course_id, payload)


def duplicate_course(username: str, course_id: str, new_section: str = "", clear_scores: bool = False) -> Optional[Dict[str, Any]]:
    """
    Duplicates an existing subject (e.g. for another section).
    Copies syllabus, assessment configuration, CLOs, etc.
    Optionally clears student scores for the new section roster.
    """
    source = get_course(username, course_id)
    if not source:
        return None

    new_id = f"c_{uuid.uuid4().hex[:10]}"
    new_doc = copy.deepcopy(source)
    new_doc["id"] = new_id
    now_iso = time_utils.now_iso()
    new_doc["created_at"] = now_iso
    new_doc["updated_at"] = now_iso

    target_sec = new_section.strip() if new_section else f"{source.get('section', '1A')} (Copy)"
    new_doc["section"] = target_sec

    bp_dict = new_doc.get("blueprint", {})
    if "metadata" in bp_dict:
        bp_dict["metadata"]["section"] = target_sec

    if clear_scores and "students" in bp_dict:
        for st in bp_dict.get("students", []):
            st["scores"] = {}

    auto_generate_class_record(new_doc)
    try:
        import db_persistence
        db_persistence.save_course_to_db(new_doc)
    except Exception:
        pass

    user_dir = _get_user_courses_dir(username)
    fp = os.path.join(user_dir, f"{new_id}.json")
    with open(fp, "w", encoding="utf-8") as f:
        json.dump(new_doc, f, indent=2)

    return new_doc


def delete_course(username_or_course_id: str, course_id: Optional[str] = None) -> bool:
    target_id_for_db = course_id if course_id is not None else username_or_course_id
    safe_db_id = re.sub(r"[^A-Za-z0-9_-]+", "", target_id_for_db)
    db_deleted = False
    try:
        import db_persistence
        db_deleted = bool(db_persistence.delete_course_from_db(safe_db_id))
    except Exception:
        pass
    if course_id is None:
        target_id = username_or_course_id
        safe_id = re.sub(r"[^A-Za-z0-9_-]+", "", target_id)
        if os.path.exists(COURSES_BASE_DIR):
            for uname in os.listdir(COURSES_BASE_DIR):
                user_dir = os.path.join(COURSES_BASE_DIR, uname)
                if os.path.isdir(user_dir):
                    fp = os.path.join(user_dir, f"{safe_id}.json")
                    if os.path.exists(fp):
                        try:
                            os.remove(fp)
                            return True
                        except Exception:
                            return db_deleted
        return db_deleted
    else:
        username = username_or_course_id
        user_dir = _get_user_courses_dir(username)
        safe_id = re.sub(r"[^A-Za-z0-9_-]+", "", course_id)
        fp = os.path.join(user_dir, f"{safe_id}.json")
        if os.path.exists(fp):
            try:
                os.remove(fp)
                return True
            except Exception:
                return False
        if os.path.exists(COURSES_BASE_DIR):
            for uname in os.listdir(COURSES_BASE_DIR):
                u_dir = os.path.join(COURSES_BASE_DIR, uname)
                if os.path.isdir(u_dir):
                    f_path = os.path.join(u_dir, f"{safe_id}.json")
                    if os.path.exists(f_path):
                        try:
                            os.remove(f_path)
                            return True
                        except Exception:
                            return False
        return False


def find_course(course_id: str) -> Optional[Dict[str, Any]]:
    """Finds a course by course_id across DB and local user workspaces."""
    safe_id = re.sub(r"[^A-Za-z0-9_-]+", "", course_id)
    use_fb = bool(getattr(config, "USE_FIREBASE", False)) if "config" in globals() else False
    db_doc = None
    try:
        import db_persistence
        db_doc = db_persistence.load_course_from_db(safe_id)
    except Exception:
        db_doc = None

    if use_fb and db_doc:
        _hydrate_clo_report_workflow(db_doc)
        bp = db_doc.get("blueprint")
        if isinstance(bp, dict):
            if "rubrics" not in bp:
                bp["rubrics"] = []
            sync_blueprint_assessments_from_activities(bp)
        _sync_student_acknowledgments_from_store(db_doc)
        _sync_cqi_plan(db_doc)
        auto_generate_class_record(db_doc)
        try:
            syllabus_workflow.sync_student_ack_threshold_transition(db_doc, persist_fn=save_course_doc)
        except Exception as _sync_err:
            logger.warning("Retroactive student-ack transition persist failed for %s: %s", safe_id, _sync_err)
        return db_doc

    json_doc = None
    if os.path.exists(COURSES_BASE_DIR):
        for uname in os.listdir(COURSES_BASE_DIR):
            user_dir = os.path.join(COURSES_BASE_DIR, uname)
            if os.path.isdir(user_dir):
                fp = os.path.join(user_dir, f"{safe_id}.json")
                if os.path.exists(fp):
                    try:
                        with open(fp, "r", encoding="utf-8") as f:
                            cand = json.load(f)
                        json_doc = _prefer_fresher_course_doc(json_doc, cand)
                    except Exception:
                        continue

    chosen = db_doc if use_fb else _prefer_fresher_course_doc(db_doc, json_doc)
    if not chosen:
        return None

    _hydrate_clo_report_workflow(chosen)
    bp = chosen.get("blueprint")
    if isinstance(bp, dict):
        if "rubrics" not in bp:
            import sample_syllabus
            bp["rubrics"] = sample_syllabus.get_default_rubrics() if chosen is json_doc else []
        sync_blueprint_assessments_from_activities(bp)
    _sync_student_acknowledgments_from_store(chosen)
    _sync_cqi_plan(chosen)
    auto_generate_class_record(chosen)
    try:
        syllabus_workflow.sync_student_ack_threshold_transition(chosen, persist_fn=save_course_doc)
    except Exception as _sync_err:
        logger.warning("Retroactive student-ack transition persist failed for %s: %s", safe_id, _sync_err)
    return chosen


def save_course_doc(doc: Dict[str, Any], raise_on_db_error: Optional[bool] = None) -> Dict[str, Any]:
    """Saves an entire course document back to its owner's storage, syncing authors."""
    bp = doc.get("blueprint") or {}
    removed_sids_set = {
        syllabus_workflow.normalize_student_ack_id(x)
        for x in bp.get("removed_student_ids", [])
        if syllabus_workflow.normalize_student_ack_id(x)
    }
    if removed_sids_set:
        if "student_acknowledgments" in doc and isinstance(doc["student_acknowledgments"], list):
            doc["student_acknowledgments"] = [a for a in doc["student_acknowledgments"] if syllabus_workflow.normalize_student_ack_id(a.get("student_id")) not in removed_sids_set]
        wf = doc.get("workflow") or {}
        if isinstance(wf, dict) and "student_acknowledgments" in wf and isinstance(wf["student_acknowledgments"], list):
            wf["student_acknowledgments"] = [a for a in wf["student_acknowledgments"] if syllabus_workflow.normalize_student_ack_id(a.get("student_id")) not in removed_sids_set]
        if isinstance(bp, dict) and "student_acknowledgments" in bp and isinstance(bp["student_acknowledgments"], list):
            bp["student_acknowledgments"] = [a for a in bp["student_acknowledgments"] if syllabus_workflow.normalize_student_ack_id(a.get("student_id")) not in removed_sids_set]

    acks, _, _ = syllabus_workflow._collect_active_student_acknowledgments(doc)
    if acks or "student_acknowledgments" in doc:
        doc["student_acknowledgments"] = acks
        wf = doc.setdefault("workflow", {})
        if isinstance(wf, dict):
            wf["student_acknowledgments"] = acks
        if isinstance(bp, dict):
            bp["student_acknowledgments"] = acks

    _sync_cqi_plan(doc)
    _sync_clo_report_workflow_mirror(doc)
    auto_generate_class_record(doc)
    owner = doc.get("owner") or "default"
    user_dir = _get_user_courses_dir(owner)
    safe_id = re.sub(r"[^A-Za-z0-9_-]+", "", doc["id"])
    fp = os.path.join(user_dir, f"{safe_id}.json")
    doc["updated_at"] = time_utils.now_iso()
    authors = get_doc_authors(doc)
    doc["authors"] = authors
    bp = doc.get("blueprint") or {}
    if "tos" in doc and isinstance(bp, dict):
        bp["tos"] = doc["tos"]
    if "metadata" in bp:
        bp["metadata"]["authors"] = authors
    _sync_student_acknowledgments_from_store(doc)
    transitioned_here, ack_stats = syllabus_workflow.sync_student_ack_threshold_transition(doc, notify=False)
    try:
        import student_store
        student_store.sync_course_roster_students(doc)
    except Exception as _e:
        logger.debug("Error syncing course roster students to store: %s", _e)
    bp_doc = doc.get("blueprint")
    if isinstance(bp_doc, dict):
        sync_blueprint_assessments_from_activities(bp_doc)
    use_fb = bool(getattr(config, "USE_FIREBASE", False)) if "config" in globals() else False
    should_raise = bool(raise_on_db_error) if raise_on_db_error is not None else use_fb
    try:
        import db_persistence
        db_persistence.save_course_to_db(doc)
    except Exception as _e:
        logger.warning("Error saving course doc to DB: %s", _e)
        if should_raise:
            raise
    for attempt in range(5):
        try:
            with open(fp, "w", encoding="utf-8") as f:
                json.dump(doc, f, indent=2)
            break
        except (PermissionError, OSError):
            import time
            time.sleep(0.05)
    if transitioned_here:
        syllabus_workflow._notify_dean_student_ack_threshold_met(doc, ack_stats)
    return doc


def list_all_workflow_courses() -> List[Dict[str, Any]]:
    """Returns all courses across DB (Firestore or SQLite) and local JSON workspaces, without letting stale JSON shadow approved DB records."""
    docs_by_id: Dict[str, Dict[str, Any]] = {}
    use_fb = bool(getattr(config, "USE_FIREBASE", False)) if "config" in globals() else False

    if use_fb:
        # 1. Firestore is authoritative when USE_FIREBASE=True
        try:
            import db_persistence
            for db_doc in (db_persistence.list_all_courses_from_db() or []):
                if isinstance(db_doc, dict):
                    cid = db_doc.get("id") or db_doc.get("course_id")
                    if cid:
                        docs_by_id[cid] = db_doc
        except Exception as _db_err:
            logger.debug("Could not load DB courses in list_all_workflow_courses: %s", _db_err)

    # 2. Local workspace JSON courses
    if os.path.exists(COURSES_BASE_DIR):
        for uname in os.listdir(COURSES_BASE_DIR):
            user_dir = os.path.join(COURSES_BASE_DIR, uname)
            if not os.path.isdir(user_dir):
                continue
            for fn in os.listdir(user_dir):
                if not fn.endswith(".json"):
                    continue
                fp = os.path.join(user_dir, fn)
                try:
                    with open(fp, "r", encoding="utf-8") as f:
                        doc = json.load(f)
                    cid = doc.get("id") or doc.get("course_id") or fn[:-5]
                    if not cid:
                        continue
                    if use_fb:
                        if cid not in docs_by_id:
                            docs_by_id[cid] = doc
                    else:
                        docs_by_id[cid] = doc
                except Exception:
                    continue

    if not use_fb:
        # Merge fresher/approved SQLite states onto active local courses without resurrecting deleted ones
        try:
            import db_persistence
            for db_doc in (db_persistence.list_all_courses_from_db() or []):
                if isinstance(db_doc, dict):
                    cid = db_doc.get("id") or db_doc.get("course_id")
                    if cid and cid in docs_by_id:
                        docs_by_id[cid] = _prefer_fresher_course_doc(db_doc, docs_by_id.get(cid))
        except Exception as _db_err:
            logger.debug("Could not merge SQLite courses in list_all_workflow_courses: %s", _db_err)

    results = []
    for cid, doc in docs_by_id.items():
        try:
            _hydrate_clo_report_workflow(doc)
            _sync_student_acknowledgments_from_store(doc)
            try:
                syllabus_workflow.sync_student_ack_threshold_transition(doc, persist_fn=save_course_doc)
            except Exception as _sync_err:
                logger.warning("Retroactive student-ack transition persist failed for %s: %s", cid, _sync_err)
            bp = doc.get("blueprint") or {}
            meta = bp.get("metadata") or {}
            sem_ay = meta.get("semester_ay") or doc.get("semester_ay") or "1st Semester, A.Y. 2026-2027"
            sy, sem, grp = parse_semester_ay(sem_ay)
            results.append({
                "id": cid,
                "owner": doc.get("owner"),
                "course_code": (meta.get("course_code") or doc.get("course_code") or "New Course").strip(),
                "course_title": (meta.get("course_title") or doc.get("course_title") or "Untitled Subject").strip(),
                "section": (meta.get("section") or doc.get("section") or "1A").strip(),
                "semester_ay": sem_ay,
                "school_year": sy,
                "semester": sem,
                "group_label": grp,
                "credit_units": meta.get("credit_units") or "3.0 Units",
                "faculty_name": meta.get("faculty_name") or doc.get("owner"),
                "created_at": doc.get("created_at"),
                "updated_at": doc.get("updated_at"),
                "workflow": syllabus_workflow.public_view(doc),
                "class_record_workflow": class_record_workflow.public_cr_view(doc),
                "clo_report_workflow": clo_report_workflow.public_clo_report_workflow_view(doc),
                "doc_raw": doc,
            })
        except Exception:
            continue
    results.sort(key=lambda x: (x.get("workflow", {}).get("submitted_at") or x.get("updated_at") or ""), reverse=True)
    return results

load_course = get_course
