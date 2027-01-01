"""
Syllabus review & approval workflow.

Flow (each step must be completed in order before the next can act):
  draft/returned --(faculty submits)--> committee review (checklist + e-signature)
  --> Program Head (e-signature) --> College QA Head countersign (e-signature)
  --> Dean approval (e-signature) --> APPROVED (syllabus locked; class record unlocked)

Any reviewer can instead RETURN the syllabus for revision with remarks, which
unlocks it for the faculty and clears the signatures of the current cycle
(the full history is kept).

The workflow state lives in the stored course document (doc["workflow"]), never in
the client-supplied blueprint, so it cannot be forged from the browser.
"""
import copy
import hashlib
import json
import logging
import re
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

import time_utils

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------
# Step configuration (order matters)
# --------------------------------------------------------------------------
WORKFLOW_STEPS: List[Dict[str, Any]] = [
    {
        "key": "committee_members",
        "role": "review_committee",
        "label": "Review Committee Members",
        "action_label": "Reviewed by Members",
        "status": "for_committee_review",
        "requires_checklist": True,
        "scope": "program",
    },
    {
        "key": "committee_chair",
        "role": "review_committee_chair",
        "label": "Review Committee Chair",
        "action_label": "Endorsed by Chair",
        "status": "for_committee_chair",
        "requires_checklist": True,
        "scope": "program",
    },
    {
        "key": "program_head",
        "role": "program_head",
        "label": "Program Head",
        "action_label": "Recommending Approval",
        "status": "for_program_head",
        "requires_checklist": False,
        "scope": "program",
    },
    {
        "key": "qa_head",
        "role": "qa_head",
        "label": "College QA Head",
        "action_label": "Countersigned by",
        "status": "for_qa_countersign",
        "requires_checklist": False,
        "scope": "college",
    },
    {
        "key": "student_ack",
        "role": "student",
        "label": "Student Acknowledgment",
        "action_label": "Acknowledged by Students (FM-USeP-MID-07)",
        "status": "for_student_acknowledgment",
        "requires_checklist": False,
        "scope": "class",
    },
    {
        "key": "dean",
        "role": "dean",
        "label": "Dean",
        "action_label": "Approved by",
        "status": "for_dean_approval",
        "requires_checklist": False,
        "scope": "college",
    },
]

WORKFLOW_ROLES = {s["role"]: s["label"] for s in WORKFLOW_STEPS}

STATUS_LABELS = {
    "draft": "Draft",
    "returned": "Returned for Revision",
    "for_committee_review": "For Committee Members Review",
    "for_committee_chair": "For Committee Chair Endorsement",
    "for_program_head": "For Program Head Approval",
    "for_qa_countersign": "For QA Head Countersign",
    "for_student_acknowledgment": "For Student Acknowledgment (FM-USeP-MID-07)",
    "for_dean_approval": "For Dean's Approval",
    "approved": "Approved & Locked",
    "revision_for_program_head": "Revision Request: Awaiting Program Head Endorsement",
    "revision_for_associate_dean": "Revision Request: Awaiting Associate Dean Endorsement (Program Head Course)",
    "revision_for_dean": "Revision Request: Awaiting Dean's Final Approval",
}

REVISION_STATUSES = {"revision_for_program_head", "revision_for_associate_dean", "revision_for_dean"}
EDITABLE_STATUSES = {"draft", "returned"}
IN_REVIEW_STATUSES = {
    "for_committee_review",
    "for_committee_chair",
    "for_program_head",
    "for_qa_countersign",
    "for_student_acknowledgment",
    "for_dean_approval",
} | REVISION_STATUSES

# Metadata fields that belong to the individual class/section (not the syllabus content)
# and may still be edited after the syllabus is locked.
SECTION_LEVEL_META_FIELDS = {"section", "schedule", "room", "transmutation_base", "passing_percentage", "grading_mode"}

# Metadata fields belonging to the Step 7 CLO Report / Course Assessment Plan (editable post-approval)
CLO_REPORT_META_FIELDS = {"course_assessment_plan", "clo_report_data", "clo_report_synced_hash", "clo_report_notes"}

# Two-step FM-USeP-MID-07 Student Acknowledgment Bypass constants
BYPASS_TYPE_MID07_ACK = "FM-USeP-MID-07_ACKNOWLEDGMENT"
ACK_BYPASS_REASON_CATEGORIES = (
    "Academic Calendar / Deadline Urgency",
    "Late Roster Encoding",
    "Technical / Access Barrier",
    "Administrative Directive",
    "Other",
)
ACK_BYPASS_MIN_REASON_LEN = 15
_TRIVIAL_ACK_BYPASS_REASONS = {
    "n/a", "na", "none", "nil", "test", "bypass", "urgent", "ok", "tbd", "-",
}


def _now() -> str:
    return time_utils.now_iso()


def _now_pst() -> str:
    return time_utils.format_pst(time_utils.now_manila(), "%b %d, %Y %I:%M:%S %p PST")

BOTTLENECK_SLA_DAYS = 3.0


def get_queue_age(doc: Dict[str, Any], now_dt: Optional[datetime] = None) -> Dict[str, Any]:
    """Computes days in queue for active review steps and detects 3-day SLA bottlenecks."""
    wf = get_workflow(doc)
    status = wf.get("status")
    if status in EDITABLE_STATUSES or status == "approved":
        return {
            "days_in_queue": 0.0,
            "is_overdue": False,
            "step_entered_at": None,
            "threshold_days": BOTTLENECK_SLA_DAYS,
            "last_reminder_sent_at": wf.get("last_reminder_sent_at"),
        }

    now = time_utils.parse_manila_dt(now_dt) if now_dt is not None else time_utils.now_manila()
    if now is None:
        now = time_utils.now_manila()
    entered_str = wf.get("step_entered_at")
    if not entered_str:
        sigs = wf.get("signatures") or []
        if status in REVISION_STATUSES:
            rev_req = wf.get("revision_request") or {}
            entered_str = rev_req.get("requested_at")
            if not entered_str and wf.get("history"):
                for h in reversed(wf["history"]):
                    if h.get("action") in {"revision_requested", "revision_endorsed"}:
                        entered_str = h.get("at")
                        break
        if not entered_str:
            if sigs:
                entered_str = sigs[-1].get("signed_at")
            elif wf.get("submitted_at"):
                entered_str = wf.get("submitted_at")
            elif (wf.get("revision_request") or {}).get("requested_at"):
                entered_str = wf["revision_request"]["requested_at"]
            elif wf.get("history"):
                entered_str = wf["history"][-1].get("at")
            else:
                entered_str = doc.get("created_at")

    days = 0.0
    if entered_str:
        try:
            entered_dt = time_utils.parse_manila_dt(entered_str)
            if entered_dt is not None:
                seconds = (now - entered_dt).total_seconds()
                days = max(0.0, round(seconds / 86400.0, 1))
        except Exception:
            days = 0.0

    is_overdue = (days >= BOTTLENECK_SLA_DAYS)
    return {
        "days_in_queue": days,
        "is_overdue": is_overdue,
        "step_entered_at": entered_str,
        "threshold_days": BOTTLENECK_SLA_DAYS,
        "last_reminder_sent_at": wf.get("last_reminder_sent_at"),
    }


def _user_workflow_roles(user: Optional[Dict[str, Any]]) -> set:
    """Merge workflow_roles list with user['role'] so direct role assignments are always honored."""
    if not isinstance(user, dict):
        return set()
    roles = {str(r).strip().lower() for r in (user.get("workflow_roles") or []) if str(r).strip()}
    primary_role = str(user.get("role") or "").strip().lower()
    if primary_role:
        roles.add(primary_role)
    return roles


_COLLEGE_ALIASES = {
    "coe": "coe",
    "ce": "coe",
    "college of engineering": "coe",
    "engineering": "coe",
    "usep coe": "coe",
    "usep college of engineering": "coe",
    "college of engineering coe": "coe",
    "cas": "cas",
    "college of arts and sciences": "cas",
    "arts and sciences": "cas",
    "ced": "ced",
    "college of education": "ced",
    "education": "ced",
    "cba": "cba",
    "college of business administration": "cba",
    "business administration": "cba",
    "cic": "cic",
    "college of information and computing": "cic",
    "information and computing": "cic",
    "ct": "ct",
    "college of technology": "ct",
    "technology": "ct",
    "saec": "saec",
    "school of applied economics": "saec",
    "applied economics": "saec",
    "*": "*",
    "all": "*",
    "all colleges": "*",
}


def normalize_college_name(college: Any) -> str:
    """Normalizes common USeP college names and abbreviations to a canonical token."""
    raw = re.sub(r"[^a-z0-9*]+", " ", str(college or "").strip().lower())
    norm = re.sub(r"\s+", " ", raw).strip()
    if not norm:
        return ""
    if norm in _COLLEGE_ALIASES:
        return _COLLEGE_ALIASES[norm]
    if "engineering" in norm:
        return "coe"
    return norm


def _sync_doc_workflow_flags(doc: Dict[str, Any], wf: Dict[str, Any]) -> None:
    """Synchronizes canonical approval & lock flags between doc['workflow'] and top-level doc."""
    status = str(wf.get("status") or "draft").strip()
    is_editable = status in EDITABLE_STATUSES
    is_approved_status = (status == "approved")
    is_active_pending = (not is_editable) and (not is_approved_status)
    approval_stage = "approved" if is_approved_status else status

    wf["status"] = status
    wf["approval_stage"] = approval_stage
    wf["status_label"] = status_label(status)
    is_locked = not is_editable
    is_app = is_approved_status or (
        not is_editable and bool(wf.get("dean_approved") or doc.get("dean_approved"))
    )
    wf["is_locked"] = is_locked
    wf["approved"] = is_approved_status
    wf["dean_approved"] = bool(is_app)
    wf["is_pending"] = is_active_pending
    if is_approved_status:
        wf["step_entered_at"] = None
        if not wf.get("dean_approved_at"):
            wf["dean_approved_at"] = wf.get("approved_at") or doc.get("dean_approved_at")
        if not wf.get("approved_at"):
            wf["approved_at"] = wf.get("dean_approved_at")
        if not wf.get("dean_approved_by") and doc.get("dean_approved_by"):
            wf["dean_approved_by"] = doc.get("dean_approved_by")
    elif is_editable:
        wf["dean_approved"] = False
        wf["approved"] = False
        wf["is_locked"] = False
        wf["dean_approved_at"] = None
        wf["dean_approved_by"] = None
        wf["dean_approved_by_name"] = None
        wf["is_pending"] = False
        wf["inspected_at"] = None
        wf["dean_inspected_at"] = None
        doc["inspected_at"] = None

    doc["workflow_status"] = status
    doc["approval_stage"] = approval_stage
    doc["is_locked"] = bool(wf["is_locked"])
    doc["is_approved"] = bool(is_approved_status)
    doc["dean_approved"] = bool(wf["dean_approved"])
    doc["dean_approved_at"] = wf.get("dean_approved_at") or wf.get("approved_at")
    doc["dean_approved_by"] = wf.get("dean_approved_by")
    doc["resolved"] = bool(is_approved_status)
    doc["is_pending"] = bool(is_active_pending)
    if wf.get("inspected_at") is not None:
        doc["inspected_at"] = wf.get("inspected_at")
    if is_approved_status:
        doc["status"] = "Approved"
    elif status == "returned":
        doc["status"] = "Returned"
    elif status == "draft":
        doc["status"] = "Draft"


def get_reviewers_for_step(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Returns list of reviewer user dictionaries responsible for acting on the current step."""
    wf = get_workflow(doc)
    status = wf.get("status")
    step = current_step(wf)
    if not step or status in EDITABLE_STATUSES or status == "approved":
        return []

    import auth
    users = auth._load_users()
    owner = doc.get("owner")

    def _clean_user(uname: str, udict: Dict[str, Any]) -> Dict[str, Any]:
        fname = udict.get("full_name") or uname
        em = udict.get("email") or auth.derive_email(uname, fname)
        return {
            "username": uname,
            "full_name": fname,
            "email": em,
            "role": udict.get("position_title") or udict.get("role", "faculty"),
        }

    # Step 1: Committee Members Review
    if status == "for_committee_review":
        comm_list = wf.get("committee_members") or []
        non_chair = [m for m in comm_list if m.get("role") != "Review Committee Chair"]
        target_list = non_chair if non_chair else comm_list
        signed_users = {auth.LEGACY_USERNAME_ALIASES.get(s.get("username"), s.get("username"))
                        for s in wf.get("signatures", []) if s.get("step") == "committee_members"}
        reviewers = []
        for m in target_list:
            u_canon = auth.LEGACY_USERNAME_ALIASES.get(m.get("username"), m.get("username"))
            if u_canon not in signed_users and u_canon != owner:
                u_obj = users.get(u_canon) or {"username": u_canon, "full_name": m.get("name", u_canon)}
                reviewers.append(_clean_user(u_canon, u_obj))
        return reviewers

    # Step 2: Committee Chair Endorsement
    if status == "for_committee_chair":
        comm_list = wf.get("committee_members") or []
        chair = next((m for m in comm_list if m.get("role") == "Review Committee Chair"), None)
        chair_uname = (chair.get("username") if chair else None) or wf.get("assigned_committee")
        if not chair_uname:
            return []
        u_canon = auth.LEGACY_USERNAME_ALIASES.get(chair_uname, chair_uname)
        u_obj = users.get(u_canon) or {"username": u_canon, "full_name": chair.get("name", u_canon) if chair else u_canon}
        return [_clean_user(u_canon, u_obj)]

    # Step 3 or revision: Program Head
    if status in ("for_program_head", "revision_for_program_head"):
        bp = doc.get("blueprint") or {}
        meta = bp.get("metadata") or {}
        prog = (meta.get("program_code") or doc.get("program") or "EE").strip().upper()
        reviewers = []
        for uname, u in users.items():
            if uname == owner:
                continue
            w_roles = _user_workflow_roles(u)
            if "program_head" in w_roles:
                u_progs = [p.strip().upper() for p in (u.get("program_codes") or [])]
                if "*" in u_progs or prog in u_progs:
                    reviewers.append(_clean_user(uname, u))
        return reviewers

    # Revision: Associate Dean
    if status == "revision_for_associate_dean":
        reviewers = []
        for uname, u in users.items():
            if uname == owner:
                continue
            w_roles = _user_workflow_roles(u)
            if "associate_dean" in w_roles:
                reviewers.append(_clean_user(uname, u))
        return reviewers

    # Step 5: Student Acknowledgment
    if status == "for_student_acknowledgment":
        return [_clean_user(owner, users.get(owner) or {"username": owner})]

    # Step 4: QA Head
    if status == "for_qa_countersign":
        reviewers = []
        for uname, u in users.items():
            if uname == owner:
                continue
            w_roles = _user_workflow_roles(u)
            if "qa_head" in w_roles:
                reviewers.append(_clean_user(uname, u))
        return reviewers

    # Step 5 or revision: Dean
    if status in ("for_dean_approval", "revision_for_dean"):
        reviewers = []
        for uname, u in users.items():
            if uname == owner:
                continue
            w_roles = _user_workflow_roles(u)
            if "dean" in w_roles:
                reviewers.append(_clean_user(uname, u))
        return reviewers

    return []



def is_owner_program_head(owner_username: str) -> bool:
    """Check if the owner of the course holds the Program Head role."""
    import auth
    users = auth._load_users()
    uname = auth.LEGACY_USERNAME_ALIASES.get(owner_username, owner_username)
    u = users.get(uname)
    if not u:
        return False
    w_roles = u.get("workflow_roles") or []
    return "program_head" in w_roles or u.get("role") == "program_head"


def default_workflow() -> Dict[str, Any]:
    return {
        "status": "draft",
        "approval_stage": "draft",
        "status_label": STATUS_LABELS["draft"],
        "cycle": 1,
        "content_hash": None,
        "submitted_hash": None,
        "submitted_snapshot": None,
        "submitted_at": None,
        "submitted_by": None,
        "submitted_by_name": None,
        "author_signature_snapshot": None,
        "assigned_committee": None,
        "assigned_committee_name": None,
        "submission_notes": None,
        "approved_at": None,
        "approved": False,
        "is_locked": False,
        "is_pending": False,
        "dean_approved": False,
        "dean_approved_at": None,
        "dean_approved_by": None,
        "dean_approved_by_name": None,
        "inspected_at": None,
        "dean_inspected_at": None,
        "last_bypass_at": None,
        "last_bypass_by": None,
        "change_bypass_log": [],
        "ack_bypass": None,
        "approved_under_ack_bypass": False,
        "ack_rate_at_bypass": None,
        "signatures": [],  # current-cycle signatures [{step, role, username, full_name, title, decision, remarks, signed_at, signature_data, content_hash}]
        "checklist": {"responses": {}, "comments": {}, "overall_recommendation": "", "general_remarks": "",
                      "updated_by": None, "updated_at": None},
        "history": [],  # [{at, by, action, step, remarks, cycle}]
        "revision_request": None,
    }


def get_workflow(doc: Dict[str, Any]) -> Dict[str, Any]:
    wf = doc.get("workflow")
    if not isinstance(wf, dict):
        wf = default_workflow()
        doc["workflow"] = wf
    had_is_pending = "is_pending" in wf
    had_approval_stage = "approval_stage" in wf
    base = default_workflow()
    for k, v in base.items():
        wf.setdefault(k, copy.deepcopy(v))
    cur_status = str(wf.get("status") or "draft").strip()
    if not had_approval_stage:
        wf["approval_stage"] = "approved" if cur_status == "approved" else cur_status
    if not had_is_pending:
        wf["is_pending"] = (cur_status not in EDITABLE_STATUSES and cur_status != "approved")
    return wf


def status_label(status: str) -> str:
    return STATUS_LABELS.get(status, status)


def current_step(wf: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    status = wf.get("status")
    if status == "revision_for_program_head":
        return {
            "key": "revision_program_head",
            "role": "program_head",
            "label": "Program Head (Revision Endorsement)",
            "action_label": "Endorsed by Program Head",
            "status": "revision_for_program_head",
            "requires_checklist": False,
            "scope": "program",
        }
    if status == "revision_for_associate_dean":
        return {
            "key": "revision_associate_dean",
            "role": "associate_dean",
            "label": "Associate Dean (Revision Endorsement - Program Head Course)",
            "action_label": "Endorsed by Associate Dean",
            "status": "revision_for_associate_dean",
            "requires_checklist": False,
            "scope": "college",
        }
    if status == "revision_for_dean":
        return {
            "key": "revision_dean",
            "role": "dean",
            "label": "Dean (Final Revision Approval)",
            "action_label": "Approved by Dean",
            "status": "revision_for_dean",
            "requires_checklist": False,
            "scope": "college",
        }
    for s in WORKFLOW_STEPS:
        if s["status"] == status:
            return s
    return None


def is_syllabus_locked(doc: Dict[str, Any]) -> bool:
    return get_workflow(doc)["status"] not in EDITABLE_STATUSES


def is_syllabus_in_review(doc: Dict[str, Any]) -> bool:
    """Return True when the syllabus workflow status is actively In Review."""
    if not isinstance(doc, dict):
        return False
    return get_workflow(doc).get("status") in IN_REVIEW_STATUSES


def is_approved(doc: Dict[str, Any]) -> bool:
    wf = get_workflow(doc)
    status = wf.get("status")
    if status in EDITABLE_STATUSES:
        return False
    if status == "approved":
        return True
    if status in REVISION_STATUSES and (
        wf.get("approved_at") is not None
        or bool(wf.get("dean_approved"))
        or bool(doc.get("dean_approved"))
    ):
        return True
    return bool(wf.get("dean_approved") or doc.get("dean_approved"))


# --------------------------------------------------------------------------
# Syllabus snapshot / integrity hash
# --------------------------------------------------------------------------
_NON_SYLLABUS_DELTA_BP_KEYS = {
    "students",
    "categories",
    "clo_report",
    "cqi_plan",
    "student_acknowledgments",
    "removed_student_ids",
    "_clo_report_workflow",
    "class_record_initialized",
}


def syllabus_portion(bp: Dict[str, Any]) -> Dict[str, Any]:
    """The part of the blueprint that constitutes the syllabus (what gets reviewed & locked)."""
    bp = bp if isinstance(bp, dict) else {}
    excluded_meta = SECTION_LEVEL_META_FIELDS | CLO_REPORT_META_FIELDS
    meta = {k: v for k, v in (bp.get("metadata") or {}).items() if k not in excluded_meta}
    return {
        "metadata": meta,
        "course_outcomes": bp.get("course_outcomes") or [],
        "rubrics": bp.get("rubrics") or [],
        "terms": bp.get("terms") or [],
    }


def compute_hash(bp: Dict[str, Any]) -> str:
    raw = json.dumps(syllabus_portion(bp), sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def has_syllabus_modifications(stored_bp: Dict[str, Any], incoming_bp: Dict[str, Any]) -> bool:
    """Return True when the canonical syllabus hash of incoming_bp differs from stored_bp."""
    return compute_hash(stored_bp or {}) != compute_hash(incoming_bp or {})


def delta_modifies_syllabus(stored_bp: Dict[str, Any], delta_payload: Dict[str, Any]) -> bool:
    """
    Simulate applying delta_payload onto a deepcopy of stored_bp (ignoring non-syllabus keys)
    and return True if the canonical syllabus hash changes or if blueprint_patch modifies `tos`.
    """
    base_bp = stored_bp if isinstance(stored_bp, dict) else {}
    payload = delta_payload if isinstance(delta_payload, dict) else {}
    simulated_bp = copy.deepcopy(base_bp)

    bp_patch = payload.get("blueprint_patch")
    if isinstance(bp_patch, dict):
        if "tos" in bp_patch and base_bp.get("tos") != bp_patch.get("tos"):
            return True
        for k, v in bp_patch.items():
            if k in _NON_SYLLABUS_DELTA_BP_KEYS:
                continue
            if k in ("metadata", "course_info", "grading_plan") and isinstance(v, dict) and isinstance(simulated_bp.get(k), dict):
                simulated_bp[k].update(copy.deepcopy(v))
            else:
                simulated_bp[k] = copy.deepcopy(v)

    sim_meta = simulated_bp.setdefault("metadata", {})
    if not isinstance(sim_meta, dict):
        sim_meta = {}
        simulated_bp["metadata"] = sim_meta

    top_title = payload.get("course_title") if "course_title" in payload else payload.get("title")
    top_code = payload.get("course_code") if "course_code" in payload else payload.get("code")
    top_credit_units = payload.get("credit_units")
    top_sem_ay = payload.get("semester_ay")
    if not top_sem_ay:
        sem_part = str(payload.get("semester") or "").strip()
        ay_part = str(payload.get("academic_year") or "").strip()
        if sem_part and ay_part:
            top_sem_ay = f"{sem_part}, {ay_part}"
        elif sem_part or ay_part:
            top_sem_ay = sem_part or ay_part
    top_programs = payload.get("programs")

    if top_title is not None:
        sim_meta["course_title"] = str(top_title).strip()
    if top_code is not None:
        sim_meta["course_code"] = str(top_code).strip()
    if top_credit_units is not None:
        sim_meta["credit_units"] = copy.deepcopy(top_credit_units)
    if top_sem_ay:
        sim_meta["semester_ay"] = str(top_sem_ay).strip()
    if top_programs is not None:
        sim_meta["programs"] = copy.deepcopy(top_programs)
        if isinstance(top_programs, list):
            sim_meta["program_code"] = ", ".join(str(p).strip() for p in top_programs if str(p).strip())

    return has_syllabus_modifications(base_bp, simulated_bp)


def enforce_locks(stored_doc: Dict[str, Any], incoming_bp: Dict[str, Any]) -> Dict[str, Any]:
    """
    Merge an incoming (client) blueprint with the stored one according to the workflow:
      - When the syllabus is locked (submitted/approved), syllabus content is kept from the stored copy.
      - Until the syllabus is approved, the class record roster/scores cannot be changed.
    Returns the blueprint dict that should be saved.
    """
    stored_bp = stored_doc.get("blueprint") or {}
    if not stored_bp:
        return incoming_bp
    merged = copy.deepcopy(incoming_bp)

    incoming_meta = incoming_bp.get("metadata") if isinstance(incoming_bp.get("metadata"), dict) else {}
    stored_meta = stored_bp.get("metadata") if isinstance(stored_bp.get("metadata"), dict) else {}

    if is_syllabus_locked(stored_doc):
        locked = syllabus_portion(stored_bp)
        new_meta = copy.deepcopy(locked["metadata"])
        for k in (SECTION_LEVEL_META_FIELDS | CLO_REPORT_META_FIELDS):
            if k in incoming_meta:
                new_meta[k] = copy.deepcopy(incoming_meta[k])
            elif k in stored_meta:
                new_meta[k] = copy.deepcopy(stored_meta[k])
        merged["metadata"] = new_meta
        merged["course_outcomes"] = copy.deepcopy(locked["course_outcomes"])
        merged["rubrics"] = copy.deepcopy(locked["rubrics"])
        merged["terms"] = copy.deepcopy(locked["terms"])

    # Preserve top-level blueprint["clo_report"] untouched across syllabus lock enforcement
    if "clo_report" in incoming_bp and incoming_bp.get("clo_report") is not None:
        merged["clo_report"] = copy.deepcopy(incoming_bp["clo_report"])
    elif "clo_report" in stored_bp and stored_bp.get("clo_report") is not None:
        merged["clo_report"] = copy.deepcopy(stored_bp["clo_report"])

    # Server-authoritative CLO report workflow mirror cannot be forged/dropped by client payloads
    if "_clo_report_workflow" in stored_bp:
        merged["_clo_report_workflow"] = copy.deepcopy(stored_bp["_clo_report_workflow"])
    else:
        merged.pop("_clo_report_workflow", None)

    # Categories, student roster, and CQI plan remain editable
    return merged


# --------------------------------------------------------------------------
# Permission helpers
# --------------------------------------------------------------------------
def user_can_act(user: Dict[str, Any], doc: Dict[str, Any], step: Optional[Dict[str, Any]] = None) -> bool:
    """Can this user act on the current step of this course's workflow?"""
    wf = get_workflow(doc)
    status = wf.get("status")
    if status == "approved" or status in EDITABLE_STATUSES:
        return False
    if (wf.get("dean_approved") or doc.get("dean_approved")) and status not in REVISION_STATUSES:
        return False
    step = step or current_step(wf)
    if not step or not user:
        return False
    if user.get("role") == "admin":
        return True
    if doc.get("owner") == user.get("username") and step.get("key") != "student_ack":
        return False  # nobody reviews/approves their own syllabus (except forwarding student ack to dean)
    if user.get("role") == "staff" or (user.get("is_staff") and not user.get("can_access_faculty_tools", True)):
        return False  # staff has oversight only and cannot sign review stages

    user_roles = _user_workflow_roles(user)

    # Revision Request Steps
    if status == "revision_for_program_head":
        if "program_head" not in user_roles and user.get("role") != "admin":
            return False
        return in_scope(user, doc, {"scope": "program"})

    if status == "revision_for_associate_dean":
        return "associate_dean" in user_roles or user.get("role") == "admin"

    if status == "revision_for_dean":
        return "dean" in user_roles or user.get("role") == "admin"

    import auth
    user_canonical = auth.LEGACY_USERNAME_ALIASES.get(user["username"], user["username"])
    comm_list = wf.get("committee_members") or []

    # Step 1: Committee Members Review (Non-chair members must approve first)
    if step["key"] == "committee_members":
        non_chair = [m for m in comm_list if m.get("role") != "Review Committee Chair"]
        if not non_chair:
            # If no non-chair members configured, allow committee members
            comm_canonicals = [auth.LEGACY_USERNAME_ALIASES.get(m.get("username"), m.get("username")) for m in comm_list]
            return user_canonical in comm_canonicals
        non_chair_canonicals = [auth.LEGACY_USERNAME_ALIASES.get(m.get("username"), m.get("username")) for m in non_chair]
        signed_canonicals = {auth.LEGACY_USERNAME_ALIASES.get(s.get("username"), s.get("username")) for s in wf.get("signatures", []) if s.get("step") == "committee_members"}
        # Must be an assigned non-chair member and not yet signed in this cycle
        return user_canonical in non_chair_canonicals and user_canonical not in signed_canonicals

    # Step 2: Committee Chair Endorsement (After members have approved)
    if step["key"] == "committee_chair":
        chair = next((m for m in comm_list if m.get("role") == "Review Committee Chair"), None)
        chair_canonical = auth.LEGACY_USERNAME_ALIASES.get(chair.get("username"), chair.get("username")) if chair else None
        signed_chair = {auth.LEGACY_USERNAME_ALIASES.get(s.get("username"), s.get("username")) for s in wf.get("signatures", []) if s.get("step") == "committee_chair"}
        if chair_canonical:
            return user_canonical == chair_canonical and user_canonical not in signed_chair
        assigned_comm = auth.LEGACY_USERNAME_ALIASES.get(wf.get("assigned_committee"), wf.get("assigned_committee"))
        return user_canonical == assigned_comm and user_canonical not in signed_chair

    if step.get("key") == "student_ack":
        if user.get("username") == doc.get("owner"):
            return True
        return bool(user_roles.intersection({"admin", "dean", "associate_dean", "program_head", "qa_head"}))

    step_role = step["role"]
    if step_role == "dean":
        if not ("dean" in user_roles or "associate_dean" in user_roles):
            return False
    elif step_role not in user_roles:
        return False
    return in_scope(user, doc, step)


def in_scope(user: Dict[str, Any], doc: Dict[str, Any], step: Dict[str, Any]) -> bool:
    if step.get("scope") == "college":
        user_college = normalize_college_name(user.get("college"))
        doc_college = normalize_college_name(
            ((doc.get("blueprint") or {}).get("metadata") or {}).get("college") or doc.get("college")
        )
        return (
            not user_college
            or not doc_college
            or user_college == "*"
            or doc_college == "*"
            or user_college == doc_college
        )
    progs = [p.strip().upper() for p in (user.get("program_codes") or []) if p.strip()]
    if not progs or "*" in progs:
        return True
    doc_prog = (((doc.get("blueprint") or {}).get("metadata") or {}).get("program_code") or "").strip().upper()
    return doc_prog in progs


# --------------------------------------------------------------------------
# Transitions
# --------------------------------------------------------------------------
class WorkflowError(Exception):
    pass


class WorkflowLockedError(WorkflowError):
    """Raised (423 Locked) when attempting to modify a syllabus while In Review."""
    pass


class WorkflowConflictError(WorkflowError):
    """Raised (409 Conflict) when review changes are detected or hash changed during inspection."""

    def __init__(self, message: str, payload: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.payload = payload or {}


class WorkflowValidationError(WorkflowError):
    """Raised (422 Unprocessable Entity) when workflow prerequisite gates fail validation."""

    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.details = dict(details or {})
        self.status_code = 422


_MISSING_AUTHOR_SIG_WARNING = (
    "Author e-signature image is not on file yet. "
    "Please upload a signature in My E-Signature profile settings."
)
_ALLOWED_OVERALL_RECOMMENDATIONS = {
    "Approved",
    "Approved with Minor Revisions",
    "Revise and Resubmit",
}


def resolve_author_signature_snapshot(
    doc: Dict[str, Any],
    allow_profile_fallback: bool = True,
) -> Dict[str, Any]:
    """
    Resolve the SYLLABUS AUTHOR'S immutable signature snapshot (NEVER current_user).

    Strict priority order:
      1. Persisted wf["author_signature_snapshot"] (if dict with non-empty signature_data)
      2. wf["author_submissions"] matching wf["submitted_by"] or doc["owner"] (if has signature_data)
      3. auth._load_users() profile matching submitted_by, owner, or blueprint.metadata.faculty_name
         (when allow_profile_fallback=True)
      4. Graceful fallback dict with empty signature_data, has_signature_image=False,
         source="fallback", and missing_signature_warning (logs logger.warning).
    """
    course_doc = doc if isinstance(doc, dict) else {}
    wf = course_doc.get("workflow") if isinstance(course_doc.get("workflow"), dict) else {}
    bp = course_doc.get("blueprint") if isinstance(course_doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}

    def _fmt_pst(ts_val: Any) -> str:
        raw_ts = str(ts_val or "").strip()
        if not raw_ts:
            return ""
        return time_utils.format_pst(raw_ts)

    def _normalize_co_authors(raw_list: Any) -> List[Dict[str, Any]]:
        if not isinstance(raw_list, list):
            return []
        return [copy.deepcopy(x) for x in raw_list if isinstance(x, dict)]

    # Base metadata defaults from workflow/doc/blueprint
    submitted_by = str(wf.get("submitted_by") or "").strip()
    owner = str(course_doc.get("owner") or "").strip()
    meta_faculty_name = str(
        meta.get("faculty_name")
        or course_doc.get("faculty_name")
        or course_doc.get("owner_name")
        or ""
    ).strip()
    meta_faculty_rank = str(meta.get("faculty_rank") or "").strip()
    base_submitted_at = str(wf.get("submitted_at") or "").strip()
    base_submitted_at_pst = _fmt_pst(base_submitted_at)
    base_full_name = str(
        wf.get("submitted_by_name")
        or meta_faculty_name
        or submitted_by
        or owner
        or "Faculty Author"
    ).strip()
    base_username = submitted_by or owner
    base_co_authors: List[Dict[str, Any]] = []

    persisted_raw = wf.get("author_signature_snapshot")
    if not (isinstance(persisted_raw, dict) and persisted_raw):
        persisted_raw = course_doc.get("author_signature_snapshot")
    persisted = persisted_raw if isinstance(persisted_raw, dict) else {}
    if persisted.get("co_authors"):
        base_co_authors = _normalize_co_authors(persisted.get("co_authors"))

    def _build_result(
        *,
        username: str,
        full_name: str,
        position_title: str,
        submitted_at: str,
        submitted_at_pst: str,
        signature_data: str,
        source: str,
        co_authors: Optional[List[Dict[str, Any]]] = None,
        missing_warning: str = "",
    ) -> Dict[str, Any]:
        sig_clean = str(signature_data or "").strip()
        has_img = bool(sig_clean)
        sub_at = str(submitted_at or "").strip()
        sub_pst = str(submitted_at_pst or "").strip() or _fmt_pst(sub_at)
        return {
            "username": str(username or "").strip(),
            "full_name": str(full_name or meta_faculty_name or username or "Faculty Author").strip(),
            "position_title": str(position_title or meta_faculty_rank or "Faculty").strip(),
            "submitted_at": sub_at,
            "submitted_at_pst": sub_pst,
            "signature_data": sig_clean,
            "has_signature_image": has_img,
            "source": str(source or "fallback"),
            "missing_signature_warning": "" if has_img else (missing_warning or _MISSING_AUTHOR_SIG_WARNING),
            "co_authors": copy.deepcopy(co_authors if co_authors is not None else base_co_authors),
        }

    # Priority 1: Persisted author_signature_snapshot with non-empty signature_data
    persisted_sig = str(persisted.get("signature_data") or "").strip()
    if persisted and persisted_sig:
        return _build_result(
            username=persisted.get("username") or base_username,
            full_name=persisted.get("full_name") or base_full_name,
            position_title=persisted.get("position_title") or meta_faculty_rank or "Faculty",
            submitted_at=persisted.get("submitted_at") or base_submitted_at,
            submitted_at_pst=persisted.get("submitted_at_pst") or "",
            signature_data=persisted_sig,
            source=persisted.get("source") or "submission_snapshot",
            co_authors=_normalize_co_authors(persisted.get("co_authors")) or base_co_authors,
        )

    # Load users lazily only if needed for alias lookup or profile fallback
    def _load_users_safe() -> Tuple[Dict[str, Any], Dict[str, str]]:
        try:
            import auth
            users_map = auth._load_users() or {}
            aliases = getattr(auth, "LEGACY_USERNAME_ALIASES", {}) or {}
            return users_map, aliases
        except Exception:
            return {}, {}

    # Priority 2: wf["author_submissions"] matching submitted_by or owner
    author_subs = wf.get("author_submissions") if isinstance(wf.get("author_submissions"), dict) else {}
    if author_subs:
        candidate_keys: List[str] = []
        for raw_key in (submitted_by, owner):
            if raw_key and raw_key not in candidate_keys:
                candidate_keys.append(raw_key)
        # Also resolve legacy aliases if auth module is available
        _, aliases = _load_users_safe()
        expanded_keys: List[str] = []
        for k in candidate_keys:
            if k and k not in expanded_keys:
                expanded_keys.append(k)
            canon = aliases.get(k)
            if canon and canon not in expanded_keys:
                expanded_keys.append(canon)
        sub_lower_map = {str(k or "").strip().lower(): (k, v) for k, v in author_subs.items() if isinstance(v, dict)}
        for k in expanded_keys:
            match = sub_lower_map.get(k.lower())
            if not match:
                continue
            orig_k, entry = match
            sub_sig = str(entry.get("signature_data") or "").strip()
            if sub_sig:
                return _build_result(
                    username=orig_k or base_username,
                    full_name=entry.get("name") or entry.get("full_name") or base_full_name,
                    position_title=entry.get("position_title") or persisted.get("position_title") or meta_faculty_rank or "Faculty",
                    submitted_at=entry.get("submitted_at") or persisted.get("submitted_at") or base_submitted_at,
                    submitted_at_pst=entry.get("submitted_at_pst") or "",
                    signature_data=sub_sig,
                    source="author_submission",
                    co_authors=base_co_authors,
                )

    # Priority 3: auth._load_users() profile fallback (matching submitted_by, owner, or faculty_name)
    matched_profile_uname = ""
    matched_profile: Optional[Dict[str, Any]] = None
    if allow_profile_fallback:
        users_map, aliases = _load_users_safe()
        if users_map:
            users_lower = {str(u or "").strip().lower(): (u, ud) for u, ud in users_map.items() if isinstance(ud, dict)}
            for raw_key in (submitted_by, owner):
                if not raw_key:
                    continue
                for probe in (raw_key, aliases.get(raw_key, "")):
                    if not probe:
                        continue
                    hit = users_lower.get(str(probe).strip().lower())
                    if hit:
                        matched_profile_uname, matched_profile = hit
                        break
                if matched_profile is not None:
                    break
            if matched_profile is None and meta_faculty_name:
                target_name = re.sub(r"\s+", " ", meta_faculty_name.strip().lower())
                for u, ud in users_map.items():
                    if not isinstance(ud, dict):
                        continue
                    cand_name = re.sub(r"\s+", " ", str(ud.get("full_name") or "").strip().lower())
                    if cand_name and cand_name == target_name:
                        matched_profile_uname, matched_profile = u, ud
                        break

        if matched_profile is not None:
            prof_sig = str(matched_profile.get("signature_data") or "").strip()
            prof_name = str(matched_profile.get("full_name") or base_full_name).strip()
            prof_title = str(
                matched_profile.get("position_title")
                or persisted.get("position_title")
                or meta_faculty_rank
                or matched_profile.get("role")
                or "Faculty"
            ).strip()
            if prof_sig:
                return _build_result(
                    username=matched_profile_uname or base_username,
                    full_name=prof_name,
                    position_title=prof_title,
                    submitted_at=persisted.get("submitted_at") or base_submitted_at,
                    submitted_at_pst=persisted.get("submitted_at_pst") or "",
                    signature_data=prof_sig,
                    source="profile_fallback",
                    co_authors=base_co_authors,
                )
            base_username = matched_profile_uname or base_username
            base_full_name = prof_name or base_full_name
            meta_faculty_rank = prof_title or meta_faculty_rank

    # Priority 4: Graceful fallback with warning log
    course_ref = str(course_doc.get("id") or course_doc.get("course_id") or meta.get("course_code") or "unknown")
    logger.warning(
        "Author e-signature image missing for course=%s author=%s (submitted_by=%s, owner=%s); using fallback.",
        course_ref,
        base_full_name,
        submitted_by,
        owner,
    )
    return _build_result(
        username=persisted.get("username") or base_username,
        full_name=persisted.get("full_name") or base_full_name,
        position_title=persisted.get("position_title") or meta_faculty_rank or "Faculty",
        submitted_at=persisted.get("submitted_at") or base_submitted_at,
        submitted_at_pst=persisted.get("submitted_at_pst") or base_submitted_at_pst,
        signature_data="",
        source="fallback",
        co_authors=base_co_authors,
        missing_warning=_MISSING_AUTHOR_SIG_WARNING,
    )


def validate_evaluation_form_completion(doc: Dict[str, Any]) -> Dict[str, Any]:
    """
    Validate completeness of FM-USeP-MID-02 Syllabus Review Form before committee signatures.
    """
    import syllabus_evaluation_form

    course_doc = doc if isinstance(doc, dict) else {}
    wf = course_doc.get("workflow") if isinstance(course_doc.get("workflow"), dict) else {}
    cl = wf.get("checklist") if isinstance(wf.get("checklist"), dict) else {}

    core_items = list(syllabus_evaluation_form.CORE_EVALUATION_STATEMENTS or [])
    fw_items = list(syllabus_evaluation_form.FRAMEWORK_INTEGRATION_AREAS or [])
    annex_items = [
        item
        for sec in (syllabus_evaluation_form.ANNEX_A_SECTIONS or [])
        for item in (sec.get("items") or [])
    ]
    total_required_items = len(core_items) + len(fw_items) + len(annex_items)

    is_saved = bool(str(cl.get("updated_at") or "").strip())

    # Merge flat and legacy split response/comment maps safely
    responses_map: Dict[str, str] = {}
    for src in (cl.get("core_responses"), cl.get("int_responses"), cl.get("annex_responses"), cl.get("responses")):
        if isinstance(src, dict):
            for k, v in src.items():
                if v is not None and str(v).strip() != "":
                    responses_map[str(k)] = str(v).strip()

    comments_map: Dict[str, str] = {}
    for src in (cl.get("core_gaps"), cl.get("int_gaps"), cl.get("annex_remarks"), cl.get("comments")):
        if isinstance(src, dict):
            for k, v in src.items():
                if v is not None and str(v).strip() != "":
                    comments_map[str(k)] = str(v).strip()

    def _norm_core_fw_val(raw_val: str) -> str:
        up = str(raw_val or "").strip().upper()
        if not up:
            return ""
        if up.startswith("FULL"):
            return "FULLY"
        if up.startswith("PART"):
            return "PARTIALLY"
        if up.startswith("NOT"):
            return "NOT"
        return ""

    def _norm_annex_val(raw_val: str) -> str:
        up = str(raw_val or "").strip().upper()
        if not up:
            return ""
        if up in ("YES", "Y", "TRUE"):
            return "YES"
        if up in ("NO", "N", "FALSE"):
            return "NO"
        return ""

    missing_items: List[str] = []
    missing_remarks: List[str] = []
    answered_count = 0

    for item in core_items + fw_items:
        item_id = str(item.get("id") or "")
        norm = _norm_core_fw_val(responses_map.get(item_id, ""))
        if norm not in ("FULLY", "PARTIALLY", "NOT"):
            missing_items.append(item_id)
            continue
        answered_count += 1
        if norm in ("PARTIALLY", "NOT"):
            if not str(comments_map.get(item_id) or "").strip():
                missing_remarks.append(item_id)

    for item in annex_items:
        item_id = str(item.get("id") or "")
        norm = _norm_annex_val(responses_map.get(item_id, ""))
        if norm not in ("YES", "NO"):
            missing_items.append(item_id)
            continue
        answered_count += 1
        if norm == "NO":
            if not str(comments_map.get(item_id) or "").strip():
                missing_remarks.append(item_id)

    missing_fields: List[str] = []
    if not is_saved:
        missing_fields.append("checklist_saved")

    overall_rec = str(cl.get("overall_recommendation") or "").strip()
    if overall_rec not in _ALLOWED_OVERALL_RECOMMENDATIONS:
        missing_fields.append("overall_recommendation")

    rec_text = str(cl.get("recommendations") or cl.get("general_remarks") or "").strip()
    if not rec_text:
        missing_fields.append("recommendations")

    is_complete = is_saved and not missing_items and not missing_remarks and not missing_fields

    if is_complete:
        summary = (
            f"All {total_required_items} evaluation items, required remarks, "
            f"recommendations, and overall decision are complete."
        )
    else:
        parts: List[str] = []
        if not is_saved:
            parts.append("form has not been saved yet")
        if missing_items:
            parts.append(f"{len(missing_items)} unanswered item(s)")
        if missing_remarks:
            parts.append(f"{len(missing_remarks)} item(s) rated Partially/Not Fulfilling/No missing observed gap or remark")
        if "overall_recommendation" in missing_fields:
            parts.append("missing valid overall recommendation")
        if "recommendations" in missing_fields:
            parts.append("missing recommendations/general remarks")
        summary = "Please complete: " + "; ".join(parts) + f" ({answered_count}/{total_required_items} items answered)."

    return {
        "is_complete": is_complete,
        "is_saved": is_saved,
        "missing_items": missing_items,
        "missing_remarks": missing_remarks,
        "missing_fields": missing_fields,
        "answered_count": answered_count,
        "total_required_items": total_required_items,
        "summary": summary,
    }


def _log(wf, by, action, remarks="", step=None):
    wf["history"].append({"at": _now(), "by": by, "action": action, "step": step, "remarks": remarks, "cycle": wf.get("cycle", 1)})


def submit(doc: Dict[str, Any], user: Dict[str, Any],
           assigned_committee: Optional[str] = None,
           assigned_committee_name: Optional[str] = None,
           committee_members: Optional[List[Dict[str, Any]]] = None,
           submission_notes: Optional[str] = None) -> Dict[str, Any]:
    wf = get_workflow(doc)
    import courses_store
    authors = courses_store.get_doc_authors(doc)
    author_unames = [(a.get("username") or "").strip().lower() for a in authors]
    u_lower = (user.get("username") or "").strip().lower()
    is_admin = (user.get("role") == "admin")
    owner_lower = (doc.get("owner") or "").strip().lower()

    if u_lower != owner_lower and u_lower not in author_unames and not is_admin:
        raise WorkflowError("Only an author/writer of this syllabus can submit it for review.")

    if wf["status"] not in EDITABLE_STATUSES and not wf.get("is_awaiting_coauthors"):
        raise WorkflowError(f"This syllabus is already {status_label(wf['status'])}.")

    bp = doc.get("blueprint") or {}
    problems = validate_for_submission(bp)
    if problems:
        raise WorkflowError("Please complete the syllabus before submitting: " + "; ".join(problems))

    # Guard: A valid faculty digital signature is required before submitting for committee review
    if not user.get("has_signature") and not user.get("signature_data"):
        raise WorkflowError("A valid faculty digital signature is required before submitting the syllabus for committee review.")

    # Committee must have at least three (3) members
    if committee_members is None:
        committee_members = wf.get("committee_members") or []
    if not committee_members or len(committee_members) < 3:
        raise WorkflowError("The Syllabus Review Committee must have at least three (3) members.")
    for idx, m in enumerate(committee_members, 1):
        if not m.get("username") or not str(m.get("username")).strip():
            role_label = m.get("role") or f"Member #{idx}"
            raise WorkflowError(f"Please select a faculty member for committee position #{idx} ({role_label}).")

    # Record this author's individual submission
    if "author_submissions" not in wf or not isinstance(wf["author_submissions"], dict):
        wf["author_submissions"] = {}

    now_ts = _now()
    user_name = user.get("full_name") or user.get("username")
    wf["author_submissions"][user["username"]] = {
        "submitted_at": now_ts,
        "name": user_name,
        "notes": (submission_notes or "").strip(),
        "signature_data": user.get("signature_data") or ""
    }

    # Preserve committee members & notes in workflow
    wf["committee_members"] = committee_members
    wf["checklist"]["committee_members"] = committee_members
    chair_member = next((m for m in committee_members if m.get("role") == "Review Committee Chair"), committee_members[0])
    wf["assigned_committee"] = chair_member.get("username") or assigned_committee
    wf["assigned_committee_name"] = ", ".join(m.get("name") for m in committee_members if m.get("name"))
    if submission_notes:
        wf["submission_notes"] = (submission_notes or "").strip()

    # Check if all authors have submitted individually
    submitted_unames = set((k or "").strip().lower() for k in wf["author_submissions"].keys())
    pending_authors = [a for a in authors if (a.get("username") or "").strip().lower() not in submitted_unames]

    if pending_authors:
        # Still awaiting confirmation from other co-authors!
        wf["is_awaiting_coauthors"] = True
        wf["status"] = "draft"
        _log(wf, user["username"], "coauthor_submission_confirmed",
             remarks=f"Submission confirmed by {user_name} ({len(submitted_unames)}/{len(authors)} authors confirmed). Awaiting: {', '.join(a['name'] for a in pending_authors)}.",
             step="faculty")
        return wf
    else:
        # All involved authors have submitted individually!
        wf["is_awaiting_coauthors"] = False
        wf["status"] = WORKFLOW_STEPS[0]["status"]
        wf["content_hash"] = compute_hash(bp)
        wf["submitted_hash"] = wf["content_hash"]
        wf["submitted_snapshot"] = copy.deepcopy(syllabus_portion(bp))
        wf["submitted_at"] = now_ts
        wf["step_entered_at"] = now_ts
        wf["submitted_by"] = user.get("username") or ""
        wf["submitted_by_name"] = user.get("full_name") or user.get("username") or ""

        # Capture immutable author signature snapshot at final submission
        sub_uname = user.get("username") or ""
        sub_sig_data = str(user.get("signature_data") or "").strip()
        if not sub_sig_data:
            sub_entry = (wf.get("author_submissions") or {}).get(sub_uname) or {}
            sub_sig_data = str(sub_entry.get("signature_data") or "").strip()
        sub_pos_title = str(
            user.get("position_title")
            or (bp.get("metadata") or {}).get("faculty_rank")
            or user.get("role")
            or "Faculty"
        ).strip()
        co_authors_snap: List[Dict[str, Any]] = []
        author_subs_map = wf.get("author_submissions") or {}
        for a in authors:
            a_uname = str(a.get("username") or "").strip()
            a_sub = author_subs_map.get(a_uname) or {}
            co_authors_snap.append({
                "username": a_uname,
                "full_name": str(a.get("name") or a.get("full_name") or a_sub.get("name") or a_uname).strip(),
                "submitted_at": str(a_sub.get("submitted_at") or now_ts).strip(),
                "has_signature_image": bool(str(a_sub.get("signature_data") or "").strip()),
            })
        author_snap = {
            "username": sub_uname,
            "full_name": wf["submitted_by_name"],
            "position_title": sub_pos_title,
            "submitted_at": now_ts,
            "submitted_at_pst": time_utils.format_pst(now_ts),
            "signature_data": sub_sig_data,
            "has_signature_image": bool(sub_sig_data),
            "source": "submission_snapshot",
            "missing_signature_warning": "" if sub_sig_data else _MISSING_AUTHOR_SIG_WARNING,
            "co_authors": co_authors_snap,
        }
        wf["author_signature_snapshot"] = author_snap
        doc["author_signature_snapshot"] = copy.deepcopy(author_snap)

        wf.setdefault("change_bypass_log", [])
        wf["signatures"] = []
        wf["approved_at"] = None
        _sync_doc_workflow_flags(doc, wf)
        authors_display = ", ".join(a.get("name") for a in authors if a.get("name")) or wf["submitted_by_name"]
        _log(wf, user["username"], "submitted",
             remarks=f"All {len(authors)} faculty author(s) confirmed submission: {authors_display}.",
             step="faculty")
        return wf


def withdraw(doc: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
    wf = get_workflow(doc)
    import courses_store
    authors = courses_store.get_doc_authors(doc)
    author_unames = [(a.get("username") or "").strip().lower() for a in authors]
    u_lower = (user.get("username") or "").strip().lower()
    is_admin = (user.get("role") == "admin")
    owner_lower = (doc.get("owner") or "").strip().lower()

    if u_lower != owner_lower and u_lower not in author_unames and not is_admin:
        raise WorkflowError("Only an author/writer of this syllabus can withdraw its submission.")

    if wf.get("is_awaiting_coauthors"):
        wf["is_awaiting_coauthors"] = False
        wf["author_submissions"] = {}
        wf["status"] = "draft"
        _sync_doc_workflow_flags(doc, wf)
        _log(wf, user["username"], "withdrawn", remarks="Submission withdrawn during co-author confirmation.", step="faculty")
        return wf

    if wf["status"] != WORKFLOW_STEPS[0]["status"] or wf["signatures"]:
        raise WorkflowError("A submission can only be withdrawn before the review committee signs it.")
    wf["status"] = "draft"
    wf["is_awaiting_coauthors"] = False
    wf["author_submissions"] = {}
    _sync_doc_workflow_flags(doc, wf)
    _log(wf, user["username"], "withdrawn", step="faculty")
    return wf


def save_checklist(doc: Dict[str, Any], user: Dict[str, Any], data: Dict[str, Any]) -> Dict[str, Any]:
    wf = get_workflow(doc)
    step = current_step(wf)
    if not step or not step.get("requires_checklist"):
        raise WorkflowError("The review checklist can only be filled while the syllabus is with the Review Committee.")
    import auth
    user_canonical = auth.LEGACY_USERNAME_ALIASES.get(user["username"], user["username"])
    comm_list = wf.get("committee_members") or []
    comm_canonicals = [auth.LEGACY_USERNAME_ALIASES.get(m.get("username"), m.get("username")) for m in comm_list]
    user_roles = set(user.get("workflow_roles") or []); is_comm = (user_canonical in comm_canonicals) or bool(user_roles.intersection({"review_committee", "review_committee_chair"})) or (user.get("role") == "admin") or (user_canonical == auth.LEGACY_USERNAME_ALIASES.get(wf.get("assigned_committee"), wf.get("assigned_committee")))
    if doc.get("owner") == user.get("username") and user.get("role") != "admin":
        raise WorkflowError("Faculty owners cannot evaluate or fill out the checklist for their own course syllabus.")
    if not is_comm:
        raise WorkflowError("Only members of the Syllabus Review Committee can fill out the review checklist.")
    cl = wf["checklist"]
    cl["responses"] = {str(k): str(v) for k, v in (data.get("responses") or {}).items()}
    cl["comments"] = {str(k): str(v) for k, v in (data.get("comments") or {}).items()}
    rec_val = data.get("recommendations") if data.get("recommendations") is not None else data.get("general_remarks")
    gen_val = data.get("general_remarks") if data.get("general_remarks") is not None else rec_val
    cl["recommendations"] = str(rec_val or "")
    cl["general_remarks"] = str(gen_val or "")
    cl["faculty_action_taken"] = str(
        data.get("faculty_action_taken")
        if data.get("faculty_action_taken") is not None
        else (cl.get("faculty_action_taken") or "")
    )
    cl["overall_recommendation"] = str(data.get("overall_recommendation") or "").strip()
    cl["revision_type"] = str(data.get("revision_type") or cl.get("revision_type") or "New").strip()
    cl["other_comments"] = str(
        data.get("other_comments")
        if data.get("other_comments") is not None
        else (cl.get("other_comments") or "")
    )
    cl["updated_by"] = user["username"]
    cl["updated_at"] = _now()
    eval_users = list(cl.get("evaluated_by_users") or [])
    if user.get("username") and user["username"] not in eval_users:
        eval_users.append(user["username"])
    cl["evaluated_by_users"] = eval_users
    return wf



def normalize_student_ack_id(sid: Any) -> str:
    """Normalizes a student ID for consistent matching across rosters and acknowledgments."""
    return re.sub(r"[\s\-_]+", "", str(sid or "").strip().lower())


def normalize_student_ack_name(name: Any) -> str:
    """Normalizes a student display name for fallback deduplication."""
    s = re.sub(r"[^a-z0-9\s,]", " ", str(name or "").strip().lower())
    return re.sub(r"\s+", " ", s).strip()


def _student_name_variants(st: Dict[str, Any]) -> set:
    """Returns normalized name variants ('last, first' and 'first last') for a student dict."""
    variants = set()
    raw_name = str(st.get("name") or "").strip()
    last_n = str(st.get("last_name") or "").strip()
    first_n = str(st.get("first_name") or "").strip()
    for candidate in (
        raw_name,
        f"{last_n}, {first_n}".strip(", ") if (last_n or first_n) else "",
        f"{first_n} {last_n}".strip() if (first_n or last_n) else "",
        f"{last_n} {first_n}".strip() if (last_n or first_n) else "",
    ):
        norm = normalize_student_ack_name(candidate)
        if norm:
            variants.add(norm)
    return variants


def _collect_active_student_acknowledgments(doc: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], set, set]:
    """
    Merges acknowledgments from doc, workflow, and blueprint, excludes removed student IDs,
    and deduplicates by normalized student_id with normalized student_name fallback.
    """
    if not isinstance(doc, dict):
        return [], set(), set()

    bp = doc.get("blueprint") or {}
    wf = doc.get("workflow") or {}
    removed_ids = {
        normalize_student_ack_id(x)
        for x in (bp.get("removed_student_ids") or [])
        if normalize_student_ack_id(x)
    }

    raw_sources = []
    for src in (
        doc.get("student_acknowledgments"),
        wf.get("student_acknowledgments") if isinstance(wf, dict) else None,
        bp.get("student_acknowledgments") if isinstance(bp, dict) else None,
    ):
        if isinstance(src, list):
            raw_sources.extend(src)

    unique_acks: List[Dict[str, Any]] = []
    seen_ids: set = set()
    seen_names: set = set()

    for ack in raw_sources:
        if not isinstance(ack, dict):
            continue
        nid = normalize_student_ack_id(ack.get("student_id"))
        raw_name = ack.get("student_name") or ack.get("name") or ""
        nname = normalize_student_ack_name(raw_name)
        if not nid and not nname:
            continue
        if nid and nid in removed_ids:
            continue
        if nid:
            if nid in seen_ids:
                continue
            seen_ids.add(nid)
            if nname:
                seen_names.add(nname)
        else:
            if nname in seen_names:
                continue
            seen_names.add(nname)
        unique_acks.append(ack)

    return unique_acks, seen_ids, seen_names


def get_student_acknowledgment_stats(doc: Dict[str, Any]) -> Dict[str, Any]:
    """
    Computes FM-USeP-MID-07 student acknowledgment metrics and 80% threshold status.
    Under university policy, at least 80% of active enrolled students must sign the
    acknowledgment form before the syllabus can be endorsed to the Dean or approved.
    """
    if not isinstance(doc, dict):
        return {
            "total_students": 0,
            "total_acknowledged": 0,
            "percentage": 0.0,
            "min_required": 0,
            "meets_threshold": False,
        }

    bp = doc.get("blueprint") or {}
    students = bp.get("students") or []
    removed_ids = {
        normalize_student_ack_id(x)
        for x in (bp.get("removed_student_ids") or [])
        if normalize_student_ack_id(x)
    }

    active_students: List[Tuple[str, set]] = []
    seen_roster_ids: set = set()
    seen_roster_names: set = set()

    for st in students:
        if not isinstance(st, dict):
            continue
        nid = normalize_student_ack_id(st.get("student_id"))
        if nid and nid in removed_ids:
            continue
        name_variants = _student_name_variants(st)
        if nid:
            if nid in seen_roster_ids:
                continue
            seen_roster_ids.add(nid)
            seen_roster_names.update(name_variants)
        elif name_variants:
            if any(nv in seen_roster_names for nv in name_variants):
                continue
            seen_roster_names.update(name_variants)
        else:
            continue
        active_students.append((nid, name_variants))

    unique_acks, ack_ids, ack_names = _collect_active_student_acknowledgments(doc)

    if active_students:
        total = len(active_students)
        total_acks = sum(
            1
            for nid, name_variants in active_students
            if (nid and nid in ack_ids) or any(nv in ack_names for nv in name_variants)
        )
    else:
        total = len(unique_acks)
        total_acks = len(unique_acks)

    min_required = max(1, (total * 80 + 99) // 100) if total > 0 else 0
    percentage = round((total_acks / total * 100.0), 1) if total > 0 else 0.0
    meets_threshold = (total_acks * 100 >= total * 80) if total > 0 else False

    return {
        "total_students": total,
        "total_acknowledged": total_acks,
        "percentage": percentage,
        "min_required": min_required,
        "meets_threshold": meets_threshold,
    }


def _notify_dean_student_ack_threshold_met(doc: Dict[str, Any], stats: Dict[str, Any]) -> None:
    """Safely dispatches a Dean approval notification when the 80% student ack gate is met."""
    try:
        import notification_service
        reviewers = get_reviewers_for_step(doc)
        if not reviewers:
            return
        wf = doc.get("workflow") or {}
        step = current_step(wf)
        step_label = (step or {}).get("label") or "Dean"
        notification_service.notify_syllabus_forwarded(
            doc,
            step_label,
            reviewers,
            previous_signer={"full_name": "Student Acknowledgment (FM-USeP-MID-07)"},
            remarks=(
                f"80% Student Acknowledgment threshold reached "
                f"({stats.get('total_acknowledged', 0)}/{stats.get('total_students', 0)} signed, "
                f"{stats.get('percentage', 0.0)}%)."
            ),
        )
    except Exception:
        pass


def sync_student_ack_threshold_transition(
    doc: Dict[str, Any],
    triggered_by: str = "system",
    persist_fn: Optional[Callable[[Dict[str, Any]], Any]] = None,
    remarks: Optional[str] = None,
    notify: bool = True,
) -> Tuple[bool, Dict[str, Any]]:
    """
    Evaluates the >=80% FM-USeP-MID-07 threshold and transitions courses in
    `for_student_acknowledgment` to `for_dean_approval`. Never regresses or modifies
    courses in any other workflow state.
    """
    stats = get_student_acknowledgment_stats(doc)
    if not isinstance(doc, dict):
        return False, stats

    wf = doc.get("workflow")
    if not isinstance(wf, dict):
        return False, stats

    status = (wf.get("status") or "").strip().lower()
    if status != "for_student_acknowledgment" or not stats.get("meets_threshold"):
        return False, stats

    now_ts = _now()
    cur_cycle = wf.get("cycle", 1)
    wf["status"] = "for_dean_approval"
    wf["status_label"] = STATUS_LABELS["for_dean_approval"]
    wf["step_entered_at"] = now_ts
    wf["auto_endorsed_to_dean"] = True
    _sync_doc_workflow_flags(doc, wf)

    history = wf.setdefault("history", [])
    already_logged = any(
        isinstance(h, dict)
        and h.get("action") == "student_ack_threshold_met"
        and h.get("cycle", 1) == cur_cycle
        for h in history
    )
    if not already_logged:
        event_remarks = remarks or (
            f"Student acknowledgment threshold reached "
            f"({stats['total_acknowledged']}/{stats['total_students']} signed, {stats['percentage']}%). "
            f"Automatically endorsed to Dean for approval."
        )
        history.append({
            "action": "student_ack_threshold_met",
            "step": "student_ack",
            "at": now_ts,
            "by": triggered_by or "system",
            "remarks": event_remarks,
            "cycle": cur_cycle,
        })

    if callable(persist_fn):
        persist_fn(doc)

    if notify:
        _notify_dean_student_ack_threshold_met(doc, stats)

    return True, stats


# --------------------------------------------------------------------------
# Two-Step FM-USeP-MID-07 Student Acknowledgment Bypass & Grade Gate
# --------------------------------------------------------------------------
def _normalized_role_set(val: Any) -> set:
    if isinstance(val, (list, tuple, set)):
        return {str(r or "").strip().lower() for r in val if str(r or "").strip()}
    return set()


def is_valid_admin_for_ack_bypass(user: Optional[Dict[str, Any]]) -> bool:
    """Case-insensitively recognize system/college admins while strictly excluding students and non-admins."""
    if not isinstance(user, dict):
        return False
    role_norm = str(user.get("role") or "").strip().lower()
    if role_norm == "student":
        return False
    if role_norm in {"admin", "superadmin", "college_admin"}:
        return True
    if bool(user.get("is_admin")):
        return True
    extra_roles = _normalized_role_set(user.get("workflow_roles")) | _normalized_role_set(user.get("roles"))
    return "admin" in extra_roles


def evaluate_ack_bypass_permissions(
    doc: Optional[Dict[str, Any]],
    user: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Authoritative evaluator for FM-USeP-MID-07 two-step student acknowledgment bypass
    permissions, current-cycle bypass state, and admin block reasons.
    """
    is_admin = is_valid_admin_for_ack_bypass(user)
    doc_dict = doc if isinstance(doc, dict) else {}
    wf = doc_dict.get("workflow") if isinstance(doc_dict.get("workflow"), dict) else {}
    wf_status = str(wf.get("status") or "draft").strip().lower()

    try:
        wf_cycle = int(wf.get("cycle", 1) or 1)
    except (TypeError, ValueError):
        wf_cycle = 1

    raw_stats = get_student_acknowledgment_stats(doc_dict)
    ack_stats = dict(raw_stats) if isinstance(raw_stats, dict) else {
        "total_students": 0,
        "total_acknowledged": 0,
        "percentage": 0.0,
        "min_required": 0,
        "meets_threshold": False,
    }
    ack_stats["percentage"] = float(ack_stats.get("percentage") or 0.0)
    ack_stats["meets_threshold"] = bool(ack_stats.get("meets_threshold"))

    raw_ab = wf.get("ack_bypass")
    ack_bypass: Optional[Dict[str, Any]] = None
    if isinstance(raw_ab, dict):
        try:
            ab_cycle = int(raw_ab.get("cycle") or 0)
        except (TypeError, ValueError):
            ab_cycle = 0
        if ab_cycle == wf_cycle:
            ack_bypass = copy.deepcopy(raw_ab)

    approved_under_ack_bypass = bool(
        doc_dict.get("approved_under_ack_bypass")
        or wf.get("approved_under_ack_bypass")
    )
    bypass_status = str((ack_bypass or {}).get("bypass_status") or "none").strip().lower() or "none"

    can_request_bypass = bool(
        is_admin
        and wf_status == "for_student_acknowledgment"
        and not ack_stats["meets_threshold"]
        and bypass_status in ("none", "rejected_by_program_head", "withdrawn")
        and not approved_under_ack_bypass
    )
    can_withdraw_bypass = bool(
        is_admin
        and wf_status == "for_student_acknowledgment"
        and bypass_status == "pending_program_head"
    )

    user_uname = str(user.get("username") or "").strip().lower() if isinstance(user, dict) else ""
    req_uname = str((ack_bypass or {}).get("requested_by") or "").strip().lower()
    distinct_user = bool(
        user_uname != req_uname
        and (
            not user_uname
            or not req_uname
            or _canonical_username(user_uname) != _canonical_username(req_uname)
        )
    )
    can_review_bypass = bool(
        wf_status == "for_student_acknowledgment"
        and bypass_status == "pending_program_head"
        and is_assigned_program_head_for_course(user, doc_dict)
        and distinct_user
    )

    bypass_block_reason = ""
    if is_admin and not can_request_bypass:
        if bypass_status == "pending_program_head":
            bypass_block_reason = "Bypass request is currently Pending Program Head Authorization."
        elif bypass_status == "authorized_by_program_head" or approved_under_ack_bypass:
            bypass_block_reason = "Bypass already authorized by Program Head."
        elif wf_status == "approved":
            bypass_block_reason = "Syllabus is already Approved & Locked."
        elif wf_status == "for_dean_approval":
            bypass_block_reason = "Syllabus is already in the Dean's Approval queue."
        elif wf_status != "for_student_acknowledgment":
            bypass_block_reason = (
                f"Bypass unavailable: syllabus is at '{status_label(wf_status)}' "
                "(must reach Student Acknowledgment first)."
            )
        elif ack_stats["meets_threshold"]:
            bypass_block_reason = (
                f"Bypass not needed: {ack_stats['total_acknowledged']}/{ack_stats['total_students']} "
                f"({ack_stats['percentage']}%) already meets the >= 80% threshold."
            )
        else:
            bypass_block_reason = f"Bypass unavailable (status: {bypass_status})."

    return {
        "is_admin": is_admin,
        "ack_stats": ack_stats,
        "ack_bypass": ack_bypass,
        "approved_under_ack_bypass": approved_under_ack_bypass,
        "bypass_status": bypass_status,
        "can_request_bypass": can_request_bypass,
        "can_request_ack_bypass": can_request_bypass,
        "can_withdraw_bypass": can_withdraw_bypass,
        "can_review_bypass": can_review_bypass,
        "can_review_ack_bypass": can_review_bypass,
        "bypass_block_reason": bypass_block_reason,
        "bypass_request": copy.deepcopy(ack_bypass) if isinstance(ack_bypass, dict) else None,
    }


def _course_program_code(doc: Optional[Dict[str, Any]]) -> str:
    if not isinstance(doc, dict):
        return ""
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    return str(
        meta.get("program_code")
        or doc.get("program_code")
        or doc.get("program")
        or ""
    ).strip().upper()


def is_assigned_program_head_for_course(user: Optional[Dict[str, Any]], doc: Optional[Dict[str, Any]]) -> bool:
    """
    Strictly require 'program_head' in workflow roles AND in_scope for the course's program code
    (normalizing 'EE' <-> 'BSEE', 'CE' <-> 'BSCE', etc.).
    Rejects cross-program PH, untagged faculty, students, and does NOT let admin bypass the PH role check.
    """
    if not isinstance(user, dict) or not isinstance(doc, dict):
        return False
    if str(user.get("role") or "").strip().lower() == "student":
        return False
    if "program_head" not in _user_workflow_roles(user):
        return False
    doc_prog = _course_program_code(doc)
    raw_progs = [str(p or "").strip().upper() for p in (user.get("program_codes") or []) if str(p or "").strip()]
    if not raw_progs or "*" in raw_progs:
        return True
    if not doc_prog:
        return False
    if doc_prog in raw_progs:
        return True
    try:
        import cdio_iga_engine
        norm_doc = cdio_iga_engine.normalize_program_bs(doc_prog)
        norm_user = {cdio_iga_engine.normalize_program_bs(p) for p in raw_progs}
        if norm_doc and norm_doc != "ALL" and norm_doc in norm_user:
            return True
    except Exception:
        pass
    return False


def has_valid_authorized_ack_bypass(doc: Optional[Dict[str, Any]]) -> bool:
    """
    True iff wf['ack_bypass'] matches the current cycle, has bypass_status == 'authorized_by_program_head',
    and contains non-empty bypass_reason, program_head_authorized_by, and program_head_authorized_at_pst.
    """
    if not isinstance(doc, dict):
        return False
    wf = doc.get("workflow") if isinstance(doc.get("workflow"), dict) else {}
    ab = wf.get("ack_bypass")
    if not isinstance(ab, dict):
        return False
    try:
        ab_cycle = int(ab.get("cycle") or 0)
        wf_cycle = int(wf.get("cycle", 1) or 1)
    except (TypeError, ValueError):
        return False
    if ab_cycle != wf_cycle:
        return False
    if ab.get("bypass_status") != "authorized_by_program_head":
        return False
    return bool(
        str(ab.get("bypass_reason") or "").strip()
        and str(ab.get("program_head_authorized_by") or "").strip()
        and str(ab.get("program_head_authorized_at_pst") or "").strip()
    )


def get_unsigned_students_for_ack(doc: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Returns active enrolled students who have not yet signed FM-USeP-MID-07.
    Each entry: {student_id, name, program_year, email}.
    """
    if not isinstance(doc, dict):
        return []
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    students = bp.get("students") or []
    removed_ids = {
        normalize_student_ack_id(x)
        for x in (bp.get("removed_student_ids") or [])
        if normalize_student_ack_id(x)
    }
    _unique_acks, ack_ids, ack_names = _collect_active_student_acknowledgments(doc)

    unsigned: List[Dict[str, Any]] = []
    seen_ids: set = set()
    seen_names: set = set()

    for st in students:
        if not isinstance(st, dict):
            continue
        raw_sid = str(st.get("student_id") or "").strip()
        nid = normalize_student_ack_id(raw_sid)
        if nid and nid in removed_ids:
            continue
        name_variants = _student_name_variants(st)
        if nid:
            if nid in seen_ids:
                continue
            seen_ids.add(nid)
            seen_names.update(name_variants)
        elif name_variants:
            if any(nv in seen_names for nv in name_variants):
                continue
            seen_names.update(name_variants)
        else:
            continue

        if (nid and nid in ack_ids) or any(nv in ack_names for nv in name_variants):
            continue

        display_name = (
            str(st.get("name") or st.get("student_name") or "").strip()
            or f"{str(st.get('last_name') or '').strip()}, {str(st.get('first_name') or '').strip()}".strip(", ")
            or str(st.get("last_name") or "").strip()
            or raw_sid
        )
        unsigned.append({
            "student_id": raw_sid,
            "name": display_name,
            "program_year": str(st.get("program_year") or "").strip(),
            "email": str(st.get("email") or "").strip(),
        })
    return unsigned


def _validate_ack_bypass_reason(reason_category: Any, bypass_reason: Any, confirmed: Any) -> Tuple[str, str]:
    cat_clean = str(reason_category or "").strip()
    if cat_clean not in ACK_BYPASS_REASON_CATEGORIES:
        raise WorkflowError(
            "Please select a valid bypass reason category: "
            + ", ".join(ACK_BYPASS_REASON_CATEGORIES)
            + "."
        )
    reason_clean = str(bypass_reason or "").strip()
    reason_norm = re.sub(r"\s+", " ", reason_clean).lower()
    if not reason_clean or reason_norm in _TRIVIAL_ACK_BYPASS_REASONS or len(reason_clean) < ACK_BYPASS_MIN_REASON_LEN:
        raise WorkflowError(
            f"A substantive bypass justification of at least {ACK_BYPASS_MIN_REASON_LEN} characters is required "
            "(trivial entries such as 'N/A', 'none', 'test', or 'urgent' are not accepted)."
        )
    if confirmed is not True:
        raise WorkflowError(
            "Please confirm submitting this FM-USeP-MID-07 bypass request with the stated justification."
        )
    return cat_clean, reason_clean


def request_student_ack_bypass(
    doc: Dict[str, Any],
    user: Dict[str, Any],
    reason_category: str,
    bypass_reason: str,
    memo_ref: str = "",
    confirmed: bool = False,
) -> Dict[str, Any]:
    """
    Step 1 of Two-Step FM-USeP-MID-07 Bypass:
    Admin files a bypass request for Program Head authorization. Does NOT send to Dean.
    Never fabricates or alters real student_acknowledgments.
    """
    if not is_valid_admin_for_ack_bypass(user):
        raise PermissionError("Only a system administrator can request an FM-USeP-MID-07 acknowledgment bypass.")

    wf = get_workflow(doc)
    if wf.get("status") != "for_student_acknowledgment":
        raise WorkflowError(
            f"Student acknowledgment bypass can only be requested while in 'for_student_acknowledgment' "
            f"(current status: {status_label(wf.get('status') or '')})."
        )

    stats = get_student_acknowledgment_stats(doc)
    if stats.get("meets_threshold"):
        raise WorkflowError(
            "Student acknowledgment has already reached the required 80% threshold; bypass is not needed."
        )

    cur_cycle = int(wf.get("cycle", 1) or 1)
    existing = wf.get("ack_bypass")
    if (
        isinstance(existing, dict)
        and int(existing.get("cycle") or 0) == cur_cycle
        and existing.get("bypass_status") == "pending_program_head"
    ):
        raise WorkflowConflictError(
            "An overlapping FM-USeP-MID-07 bypass request is already pending Program Head authorization for this cycle."
        )

    cat_clean, reason_clean = _validate_ack_bypass_reason(reason_category, bypass_reason, confirmed)
    memo_clean = str(memo_ref or "").strip()

    now_iso = _now()
    now_pst = _now_pst()
    bypass_id = f"ACKBYP-{cur_cycle}-{uuid.uuid4().hex[:8].upper()}"
    req_by = str(user.get("username") or "").strip()
    req_by_name = str(user.get("full_name") or req_by).strip()
    req_by_role = str(user.get("position_title") or user.get("role") or "admin").strip()
    assigned_prog = _course_program_code(doc)

    ack_bypass = {
        "bypass_id": bypass_id,
        "bypass_type": BYPASS_TYPE_MID07_ACK,
        "cycle": cur_cycle,
        "bypass_status": "pending_program_head",
        "status_label": "Pending Program Head Authorization",
        "actual_ack_count": stats["total_acknowledged"],
        "total_enrolled": stats["total_students"],
        "actual_ack_pct": stats["percentage"],
        "min_required": stats["min_required"],
        "reason_category": cat_clean,
        "bypass_reason": reason_clean,
        "memo_ref": memo_clean,
        "requested_by": req_by,
        "requested_by_name": req_by_name,
        "requested_by_role": req_by_role,
        "requested_at": now_iso,
        "requested_at_pst": now_pst,
        "assigned_program_code": assigned_prog,
        "program_head_authorized_by": None,
        "program_head_authorized_by_name": None,
        "program_head_program_code": None,
        "program_head_authorized_at_pst": None,
        "decision_remarks": "",
        "decided_by": None,
        "decided_by_name": None,
        "decided_at_pst": None,
    }
    wf["ack_bypass"] = ack_bypass

    wf.setdefault("change_bypass_log", []).append({
        "action": "ack_bypass_requested",
        "bypass_id": bypass_id,
        "bypass_type": BYPASS_TYPE_MID07_ACK,
        "status": "Pending Program Head Authorization",
        "cycle": cur_cycle,
        "actual_ack_count": stats["total_acknowledged"],
        "total_enrolled": stats["total_students"],
        "actual_ack_pct": stats["percentage"],
        "min_required": stats["min_required"],
        "reason_category": cat_clean,
        "bypass_reason": reason_clean,
        "memo_ref": memo_clean,
        "requested_by": req_by,
        "requested_by_name": req_by_name,
        "requested_by_role": req_by_role,
        "timestamp": now_iso,
        "timestamp_pst": now_pst,
        "remarks": reason_clean,
    })

    _log(
        wf,
        req_by,
        "ack_bypass_requested",
        remarks=(
            f"Requested FM-USeP-MID-07 bypass ({stats['total_acknowledged']}/{stats['total_students']}, "
            f"{stats['percentage']}%) [{cat_clean}]: {reason_clean}"
        ),
        step="student_ack",
    )
    # Keep wf["status"] == "for_student_acknowledgment" (do NOT send to Dean yet)
    _sync_doc_workflow_flags(doc, wf)
    return wf


def withdraw_student_ack_bypass(doc: Dict[str, Any], user: Dict[str, Any], reason: str = "") -> Dict[str, Any]:
    """Allows an Admin to withdraw an active pending_program_head acknowledgment bypass request."""
    if not is_valid_admin_for_ack_bypass(user):
        raise PermissionError("Only a system administrator can withdraw an FM-USeP-MID-07 bypass request.")

    wf = get_workflow(doc)
    cur_cycle = int(wf.get("cycle", 1) or 1)
    ab = wf.get("ack_bypass")
    if (
        not isinstance(ab, dict)
        or int(ab.get("cycle") or 0) != cur_cycle
        or ab.get("bypass_status") != "pending_program_head"
    ):
        raise WorkflowError("There is no active pending student acknowledgment bypass request to withdraw.")

    now_iso = _now()
    now_pst = _now_pst()
    actor_uname = str(user.get("username") or "").strip()
    actor_name = str(user.get("full_name") or actor_uname).strip()
    clean_reason = str(reason or "").strip()

    ab["bypass_status"] = "withdrawn"
    ab["status_label"] = "Withdrawn"
    ab["decided_by"] = actor_uname
    ab["decided_by_name"] = actor_name
    ab["decided_at_pst"] = now_pst
    ab["decision_remarks"] = clean_reason

    wf.setdefault("change_bypass_log", []).append({
        "action": "ack_bypass_withdrawn",
        "bypass_id": ab.get("bypass_id"),
        "bypass_type": BYPASS_TYPE_MID07_ACK,
        "status": "Withdrawn",
        "cycle": cur_cycle,
        "actual_ack_count": ab.get("actual_ack_count"),
        "total_enrolled": ab.get("total_enrolled"),
        "actual_ack_pct": ab.get("actual_ack_pct"),
        "min_required": ab.get("min_required"),
        "reason_category": ab.get("reason_category", ""),
        "bypass_reason": ab.get("bypass_reason", ""),
        "memo_ref": ab.get("memo_ref", ""),
        "requested_by": ab.get("requested_by"),
        "requested_by_name": ab.get("requested_by_name"),
        "decided_by": actor_uname,
        "decided_by_name": actor_name,
        "remarks": clean_reason,
        "timestamp": now_iso,
        "timestamp_pst": now_pst,
    })

    _log(
        wf,
        actor_uname,
        "ack_bypass_withdrawn",
        remarks=clean_reason or "Pending FM-USeP-MID-07 bypass request withdrawn by administrator.",
        step="student_ack",
    )
    wf["status"] = "for_student_acknowledgment"
    _sync_doc_workflow_flags(doc, wf)
    return wf


def _canonical_username(uname: Any) -> str:
    raw = str(uname or "").strip()
    if not raw:
        return ""
    try:
        import auth
        return str(auth.LEGACY_USERNAME_ALIASES.get(raw, raw)).strip().lower()
    except Exception:
        return raw.lower()


def decide_student_ack_bypass(
    doc: Dict[str, Any],
    user: Dict[str, Any],
    decision: str,
    remarks: str = "",
    confirmed: bool = False,
) -> Dict[str, Any]:
    """
    Step 2 of Two-Step FM-USeP-MID-07 Bypass:
    Assigned Program Head authorizes (endorsing to Dean) or rejects (keeping at student ack).
    Enforces strict two-party authorization (requester cannot authorize their own request).
    """
    decision_clean = str(decision or "").strip().lower()
    if decision_clean not in ("authorize", "reject"):
        raise WorkflowError("Invalid decision. Must be 'authorize' or 'reject'.")

    if not is_assigned_program_head_for_course(user, doc):
        raise PermissionError(
            "Only the assigned Program Head for this course's program can decide this FM-USeP-MID-07 bypass request."
        )

    wf = get_workflow(doc)
    cur_cycle = int(wf.get("cycle", 1) or 1)
    ab = wf.get("ack_bypass")
    if wf.get("status") != "for_student_acknowledgment":
        raise WorkflowError(
            f"Bypass decision requires status 'for_student_acknowledgment' "
            f"(current status: {status_label(wf.get('status') or '')})."
        )
    if (
        not isinstance(ab, dict)
        or int(ab.get("cycle") or 0) != cur_cycle
        or ab.get("bypass_status") != "pending_program_head"
    ):
        raise WorkflowError("There is no active pending student acknowledgment bypass request for this cycle.")

    caller_uname = str(user.get("username") or "").strip()
    req_uname = str(ab.get("requested_by") or "").strip()
    if caller_uname and req_uname and (
        caller_uname.lower() == req_uname.lower()
        or _canonical_username(caller_uname) == _canonical_username(req_uname)
    ):
        raise PermissionError(
            "Two-party authorization is required: the same user cannot both request and authorize this bypass."
        )

    now_iso = _now()
    now_pst = _now_pst()
    caller_name = str(user.get("full_name") or caller_uname).strip()
    clean_remarks = str(remarks or "").strip()

    user_progs = [str(p).strip().upper() for p in (user.get("program_codes") or []) if str(p).strip()]
    ph_prog = str(ab.get("assigned_program_code") or "").strip().upper() or (user_progs[0] if user_progs else "")

    if decision_clean == "authorize":
        if confirmed is not True:
            raise WorkflowError(
                "Please confirm authorization before endorsing this bypassed syllabus to the Dean."
            )
        ab["bypass_status"] = "authorized_by_program_head"
        ab["status_label"] = "Authorized & Endorsed to Dean"
        ab["program_head_authorized_by"] = caller_uname
        ab["program_head_authorized_by_name"] = caller_name
        ab["program_head_program_code"] = ph_prog
        ab["program_head_authorized_at_pst"] = now_pst
        ab["decision_remarks"] = clean_remarks
        ab["decided_by"] = caller_uname
        ab["decided_by_name"] = caller_name
        ab["decided_at_pst"] = now_pst

        wf["status"] = "for_dean_approval"
        wf["status_label"] = STATUS_LABELS["for_dean_approval"]
        wf["step_entered_at"] = now_iso
        _sync_doc_workflow_flags(doc, wf)

        wf.setdefault("change_bypass_log", []).append({
            "action": "ack_bypass_authorized",
            "bypass_id": ab.get("bypass_id"),
            "bypass_type": BYPASS_TYPE_MID07_ACK,
            "status": "Authorized & Endorsed to Dean",
            "cycle": cur_cycle,
            "actual_ack_count": ab.get("actual_ack_count"),
            "total_enrolled": ab.get("total_enrolled"),
            "actual_ack_pct": ab.get("actual_ack_pct"),
            "min_required": ab.get("min_required"),
            "reason_category": ab.get("reason_category", ""),
            "bypass_reason": ab.get("bypass_reason", ""),
            "memo_ref": ab.get("memo_ref", ""),
            "requested_by": ab.get("requested_by"),
            "requested_by_name": ab.get("requested_by_name"),
            "authorized_by": caller_uname,
            "authorized_by_name": caller_name,
            "program_code": ph_prog,
            "remarks": clean_remarks,
            "timestamp": now_iso,
            "timestamp_pst": now_pst,
        })
        _log(
            wf,
            caller_uname,
            "ack_bypass_authorized",
            remarks=clean_remarks or (
                f"Program Head authorized FM-USeP-MID-07 bypass "
                f"({ab.get('actual_ack_count')}/{ab.get('total_enrolled')}, {ab.get('actual_ack_pct')}%) "
                f"and endorsed to Dean."
            ),
            step="program_head",
        )
        return wf

    # Reject
    if not clean_remarks:
        raise WorkflowError("Please provide remarks explaining why this bypass request was rejected.")

    ab["bypass_status"] = "rejected_by_program_head"
    ab["status_label"] = "Rejected"
    ab["decision_remarks"] = clean_remarks
    ab["decided_by"] = caller_uname
    ab["decided_by_name"] = caller_name
    ab["decided_at_pst"] = now_pst

    wf["status"] = "for_student_acknowledgment"
    _sync_doc_workflow_flags(doc, wf)

    wf.setdefault("change_bypass_log", []).append({
        "action": "ack_bypass_rejected",
        "bypass_id": ab.get("bypass_id"),
        "bypass_type": BYPASS_TYPE_MID07_ACK,
        "status": "Rejected",
        "cycle": cur_cycle,
        "actual_ack_count": ab.get("actual_ack_count"),
        "total_enrolled": ab.get("total_enrolled"),
        "actual_ack_pct": ab.get("actual_ack_pct"),
        "min_required": ab.get("min_required"),
        "reason_category": ab.get("reason_category", ""),
        "bypass_reason": ab.get("bypass_reason", ""),
        "memo_ref": ab.get("memo_ref", ""),
        "requested_by": ab.get("requested_by"),
        "requested_by_name": ab.get("requested_by_name"),
        "decided_by": caller_uname,
        "decided_by_name": caller_name,
        "program_code": ph_prog,
        "remarks": clean_remarks,
        "timestamp": now_iso,
        "timestamp_pst": now_pst,
    })
    _log(
        wf,
        caller_uname,
        "ack_bypass_rejected",
        remarks=f"Program Head rejected FM-USeP-MID-07 bypass request: {clean_remarks}",
        step="program_head",
    )
    return wf


def student_has_signed_acknowledgment(doc: Optional[Dict[str, Any]], student_id: Any) -> bool:
    """Checks whether normalized student_id exists in the course's active student acknowledgments."""
    nid = normalize_student_ack_id(student_id)
    if not nid or not isinstance(doc, dict):
        return False
    _unique_acks, ack_ids, _ack_names = _collect_active_student_acknowledgments(doc)
    return nid in ack_ids


def evaluate_student_final_grade_gate(
    doc: Optional[Dict[str, Any]],
    student_id: Any,
    survey_completed: bool,
) -> Dict[str, Any]:
    """
    Evaluates whether a student's Final Grade is locked or unlocked.
    - Always requires Course Exit Survey completion.
    - When syllabus was approved under an FM-USeP-MID-07 bypass, ALSO requires
      the student to personally sign FM-USeP-MID-07 before final grade unlock.
    """
    course_doc = doc if isinstance(doc, dict) else {}
    wf = course_doc.get("workflow") if isinstance(course_doc.get("workflow"), dict) else {}
    cid = str(course_doc.get("course_id") or course_doc.get("id") or "").strip()

    approved_under_bypass = bool(
        (course_doc.get("approved_under_ack_bypass") is True)
        or (wf.get("approved_under_ack_bypass") is True)
    )
    ack_signed = student_has_signed_acknowledgment(course_doc, student_id)
    survey_done = bool(survey_completed)

    missing_requirements: List[Dict[str, Any]] = [
        {
            "id": "course_exit_survey",
            "label": "Complete Course Exit Survey",
            "completed": survey_done,
            "action_type": "exit_survey",
            "action_route": f"/api/student/courses/{cid}/exit-survey" if cid else "/student/dashboard",
        }
    ]
    if approved_under_bypass:
        missing_requirements.append({
            "id": "fm_usep_mid07_ack",
            "label": "Sign Course Syllabus Student Acknowledgment (FM-USeP-MID-07)",
            "description": "Required because this course syllabus was approved prior to full student acknowledgment.",
            "completed": bool(ack_signed),
            "action_type": "sign_ack",
            "action_route": "/api/student/sign-acknowledgment",
        })

    lock_reason_codes: List[str] = []
    if approved_under_bypass and not ack_signed:
        lock_reason_codes.append("BYPASS_ACK_SIGNATURE_REQUIRED")
    if not survey_done:
        lock_reason_codes.append("COURSE_EXIT_SURVEY_REQUIRED")

    final_grade_locked = bool(lock_reason_codes)
    return {
        "approved_under_ack_bypass": approved_under_bypass,
        "ack_signed": bool(ack_signed),
        "survey_completed": survey_done,
        "final_grade_locked": final_grade_locked,
        "final_grade_unlocked": not final_grade_locked,
        "lock_reason_code": lock_reason_codes[0] if lock_reason_codes else None,
        "lock_reason_codes": lock_reason_codes,
        "missing_requirements": missing_requirements,
    }

# --------------------------------------------------------------------------
# Syllabus diff, change detection, bypass audit log & inspection payload
# --------------------------------------------------------------------------
_DIFF_META_LABELS: Dict[str, str] = {
    "course_code": "Course Code",
    "course_title": "Course Title",
    "course_description": "Course Description",
    "credit_units": "Credit Units",
    "lecture_units": "Lecture Units",
    "lab_units": "Laboratory Units",
    "lec_lab": "Course Mode (Lecture/Lab)",
    "semester_ay": "Semester & Academic Year",
    "program_code": "Program Code",
    "program_name": "Program Name",
    "programs": "Programs",
    "program_names": "Program Names",
    "college": "College",
    "department": "Department",
    "campus": "Campus",
    "academic_unit": "Academic Unit",
    "faculty_name": "Faculty Name",
    "faculty_rank": "Faculty Rank",
    "faculty_email": "Faculty Email",
    "faculty_contact": "Faculty Contact",
    "program_head": "Program Head",
    "program_heads": "Program Heads",
    "dean_name": "Dean Name",
    "prerequisites": "Pre-requisites",
    "corequisites": "Co-requisites",
    "prereq_coreq_table": "Pre-requisites & Co-requisites Table",
    "contact_hours": "Contact Hours",
    "consultation_hours": "Consultation Hours",
    "workload_description": "Course Workload Description",
    "passing_grade_conditions": "Passing Grade Conditions",
    "version_number": "Syllabus Version Number",
    "version_note": "Revision Status Note",
    "describe_revision": "Revision Description",
    "year_level": "Year Level",
    "office": "Office",
    "university": "University",
    "address": "Address",
    "authors": "Syllabus Authors",
    "pgo_mapping": "PGO Mapping",
    "pgo_pi": "PGO / Performance Indicators",
    "pgo_pi_mappings": "PGO / PI / CLO Mappings",
    "iga_mapping": "IGA Mapping",
    "iga_framework": "IGA Framework",
    "cdio_mapping": "CDIO Mapping",
    "sdg_table": "SDG Alignment Table",
    "sdg_alignments": "SDG Alignments",
    "program_outcomes": "Program Graduate Outcomes (PGOs)",
    "peo_mapping": "PEO Mapping",
    "clo_pgo_mapping": "CLO-PGO Mapping",
    "clo_iga_mapping": "CLO-IGA Mapping",
    "clo_cdio_mapping": "CLO-CDIO Mapping",
    "syllabus_assessment_activities": "Assessment Activities (Part VI)",
    "grading_plan": "Grading Plan",
    "grading_system_type": "Grading System Type",
    "midterm_weight": "Midterm Weight (%)",
    "finals_weight": "Finals Weight (%)",
    "project_weight": "Project Weight (%)",
    "lecture_weight": "Lecture Weight (%)",
    "lab_weight": "Laboratory Weight (%)",
    "learning_plan_table": "Learning Plan Table",
    "learning_plan_topics": "Learning Plan Topics",
    "references": "References",
    "references_table": "References Table",
    "policies": "Course Policies",
    "policies_table": "Course Policies Table",
    "classroom_policies": "Classroom Policies",
}

_DIFF_MAPPING_KEYS = {
    "pgo_mapping",
    "pgo_pi",
    "pgo_pi_mappings",
    "iga_mapping",
    "iga_framework",
    "cdio_mapping",
    "sdg_table",
    "sdg_alignments",
    "program_outcomes",
    "peo_mapping",
    "clo_pgo_mapping",
    "clo_iga_mapping",
    "clo_cdio_mapping",
}
_DIFF_ASSESSMENT_KEYS = {
    "syllabus_assessment_activities",
    "grading_plan",
    "grading_system_type",
    "midterm_weight",
    "finals_weight",
    "project_weight",
    "lecture_weight",
    "lab_weight",
}
_DIFF_LEARNING_PLAN_KEYS = {"learning_plan_table", "learning_plan_topics"}
_DIFF_REF_POLICY_KEYS = {"references", "references_table", "policies", "policies_table", "classroom_policies"}


def _truncate_diff_str(text: str, max_len: int = 400) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if not s:
        return "(empty)"
    if len(s) <= max_len:
        return s
    return s[: max_len - 3].rstrip() + "..."


def _summarize_dict_item(item: Dict[str, Any]) -> str:
    if not isinstance(item, dict):
        return str(item)
    for primary in ("co_id", "id", "code", "rubric_id", "term_name", "sdg", "number"):
        if item.get(primary):
            head = str(item[primary]).strip()
            break
    else:
        head = ""
    parts = []
    for k in (
        "title", "name", "activity", "description", "statement", "topics",
        "ilo", "topic", "week", "time_frame", "reference", "program_outcomes",
        "performance_indicator", "iga_aligned", "weight_pct", "type",
        "clo_aligned", "used_for", "course_code",
    ):
        v = item.get(k)
        if v not in (None, "", [], {}):
            if k == "weight_pct":
                parts.append(f"{v}%")
            else:
                parts.append(str(v).strip())
        if len(parts) >= 4:
            break
    if not parts:
        compact = json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)
        return compact
    body = " | ".join(parts)
    return f"{head}: {body}" if head else body


def _format_diff_value(val: Any, max_len: int = 400) -> str:
    if val is None or val == "":
        return "(empty)"
    if isinstance(val, bool):
        return "Yes" if val else "No"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, str):
        return _truncate_diff_str(val, max_len=max_len)
    if isinstance(val, list):
        if not val:
            return "(none)"
        formatted_items = []
        for elem in val:
            if isinstance(elem, dict):
                formatted_items.append(_summarize_dict_item(elem))
            else:
                formatted_items.append(str(elem).strip())
        return _truncate_diff_str("; ".join(formatted_items), max_len=max_len)
    if isinstance(val, dict):
        if not val:
            return "(none)"
        return _truncate_diff_str(
            json.dumps(val, ensure_ascii=False, sort_keys=True, default=str),
            max_len=max_len,
        )
    return _truncate_diff_str(str(val), max_len=max_len)


def _format_clo_entry(co: Any) -> str:
    if not isinstance(co, dict):
        return _format_diff_value(co)
    cid = co.get("co_id") or co.get("id") or "CLO"
    desc = co.get("description") or co.get("statement") or ""
    extras = []
    if co.get("program_outcomes"):
        extras.append(f"PGO: {co['program_outcomes']}")
    if co.get("performance_indicator"):
        extras.append(f"PI: {co['performance_indicator']}")
    if co.get("iga_aligned"):
        extras.append(f"IGA: {co['iga_aligned']}")
    if co.get("ied_level") or co.get("ied"):
        extras.append(f"IED: {co.get('ied_level') or co.get('ied')}")
    if co.get("target_score_pct") is not None:
        extras.append(f"Target Score: {co['target_score_pct']}%")
    if co.get("target_class_pass_pct") is not None:
        extras.append(f"Target Pass: {co['target_class_pass_pct']}%")
    base = f"{cid}: {desc}".strip() if desc else str(cid)
    if extras:
        base = f"{base} ({'; '.join(extras)})"
    return _truncate_diff_str(base)


def _human_field_label(key: str) -> str:
    if key in _DIFF_META_LABELS:
        return _DIFF_META_LABELS[key]
    return key.replace("_", " ").strip().title()


def compute_syllabus_diff(
    before_portion: Optional[Dict[str, Any]],
    after_portion: Optional[Dict[str, Any]],
    changed_by: str = "",
    changed_at: str = "",
) -> List[Dict[str, Any]]:
    """
    Compare two canonical syllabus portions into human-readable structured diff entries
    covering Metadata, CLOs, Mappings, Assessments/Grading, Rubrics, Learning Plan, and References/Policies.
    """
    before = before_portion if isinstance(before_portion, dict) else {}
    after = after_portion if isinstance(after_portion, dict) else {}
    excluded_meta = SECTION_LEVEL_META_FIELDS | CLO_REPORT_META_FIELDS

    b_meta_raw = before.get("metadata") if isinstance(before.get("metadata"), dict) else {}
    a_meta_raw = after.get("metadata") if isinstance(after.get("metadata"), dict) else {}
    b_meta = {k: v for k, v in b_meta_raw.items() if k not in excluded_meta}
    a_meta = {k: v for k, v in a_meta_raw.items() if k not in excluded_meta}

    diffs: List[Dict[str, Any]] = []
    by_str = str(changed_by or "")
    at_str = str(changed_at or "")

    def _add_entry(section: str, field: str, label: str, b_val: Any, a_val: Any) -> None:
        diffs.append({
            "section": section,
            "field": field,
            "label": label,
            "before": b_val if isinstance(b_val, str) and len(b_val) <= 400 and b_val.startswith("(") else _format_diff_value(b_val),
            "after": a_val if isinstance(a_val, str) and len(a_val) <= 400 and a_val.startswith("(") else _format_diff_value(a_val),
            "changed_by": by_str,
            "changed_at": at_str,
        })

    # 1. Course Information & Metadata (excluding specialized sections)
    specialized_meta = _DIFF_MAPPING_KEYS | _DIFF_ASSESSMENT_KEYS | _DIFF_LEARNING_PLAN_KEYS | _DIFF_REF_POLICY_KEYS
    for key in sorted(set(b_meta.keys()) | set(a_meta.keys())):
        if key in specialized_meta:
            continue
        if b_meta.get(key) != a_meta.get(key):
            _add_entry(
                "Course Information & Metadata",
                f"metadata.{key}",
                _human_field_label(key),
                b_meta.get(key),
                a_meta.get(key),
            )

    # 2. Course Learning Outcomes (CLOs)
    b_clos = before.get("course_outcomes") or []
    a_clos = after.get("course_outcomes") or []
    if b_clos != a_clos:
        b_map: Dict[str, Any] = {}
        a_map: Dict[str, Any] = {}
        b_order: List[str] = []
        a_order: List[str] = []
        for idx, item in enumerate(b_clos):
            cid = str(item.get("co_id") or item.get("id") or f"CLO#{idx + 1}") if isinstance(item, dict) else f"CLO#{idx + 1}"
            if cid in b_map:
                cid = f"{cid}#{idx + 1}"
            b_map[cid] = item
            b_order.append(cid)
        for idx, item in enumerate(a_clos):
            cid = str(item.get("co_id") or item.get("id") or f"CLO#{idx + 1}") if isinstance(item, dict) else f"CLO#{idx + 1}"
            if cid in a_map:
                cid = f"{cid}#{idx + 1}"
            a_map[cid] = item
            a_order.append(cid)

        seen_clos = set()
        for cid in b_order + [c for c in a_order if c not in b_map]:
            if cid in seen_clos:
                continue
            seen_clos.add(cid)
            in_b = cid in b_map
            in_a = cid in a_map
            if in_b and not in_a:
                diffs.append({
                    "section": "Course Learning Outcomes (CLOs)",
                    "field": f"course_outcomes.{cid}",
                    "label": f"{cid} (Removed)",
                    "before": _format_clo_entry(b_map[cid]),
                    "after": "(removed)",
                    "changed_by": by_str,
                    "changed_at": at_str,
                })
            elif in_a and not in_b:
                diffs.append({
                    "section": "Course Learning Outcomes (CLOs)",
                    "field": f"course_outcomes.{cid}",
                    "label": f"{cid} (Added)",
                    "before": "(none)",
                    "after": _format_clo_entry(a_map[cid]),
                    "changed_by": by_str,
                    "changed_at": at_str,
                })
            elif b_map[cid] != a_map[cid]:
                diffs.append({
                    "section": "Course Learning Outcomes (CLOs)",
                    "field": f"course_outcomes.{cid}",
                    "label": cid,
                    "before": _format_clo_entry(b_map[cid]),
                    "after": _format_clo_entry(a_map[cid]),
                    "changed_by": by_str,
                    "changed_at": at_str,
                })
        if not any(d["section"] == "Course Learning Outcomes (CLOs)" for d in diffs):
            _add_entry("Course Learning Outcomes (CLOs)", "course_outcomes", "Course Learning Outcomes Order", b_clos, a_clos)

    def _get_section_val(portion_dict: Dict[str, Any], meta_dict: Dict[str, Any], key: str) -> Any:
        if key in meta_dict:
            return meta_dict.get(key)
        return portion_dict.get(key)

    # 3. PGO / PI / IGA / CDIO Mappings
    for key in sorted(_DIFF_MAPPING_KEYS):
        bv = _get_section_val(before, b_meta, key)
        av = _get_section_val(after, a_meta, key)
        if bv != av:
            _add_entry("PGO / PI / IGA / CDIO Mappings", f"metadata.{key}", _human_field_label(key), bv, av)

    # 4. Assessment Activities & Grading Plan
    for key in sorted(_DIFF_ASSESSMENT_KEYS):
        bv = _get_section_val(before, b_meta, key)
        av = _get_section_val(after, a_meta, key)
        if bv != av:
            _add_entry("Assessment Activities & Grading Plan", f"metadata.{key}", _human_field_label(key), bv, av)
    if (before.get("terms") or []) != (after.get("terms") or []):
        _add_entry("Assessment Activities & Grading Plan", "terms", "Term Weights", before.get("terms") or [], after.get("terms") or [])

    # 5. Measurement Rubrics
    b_rubs = before.get("rubrics") or []
    a_rubs = after.get("rubrics") or []
    if b_rubs != a_rubs:
        b_rmap: Dict[str, Any] = {}
        a_rmap: Dict[str, Any] = {}
        for idx, r in enumerate(b_rubs):
            rk = str(r.get("rubric_id") or r.get("title") or f"Rubric#{idx + 1}") if isinstance(r, dict) else f"Rubric#{idx + 1}"
            if rk in b_rmap:
                rk = f"{rk}#{idx + 1}"
            b_rmap[rk] = r
        for idx, r in enumerate(a_rubs):
            rk = str(r.get("rubric_id") or r.get("title") or f"Rubric#{idx + 1}") if isinstance(r, dict) else f"Rubric#{idx + 1}"
            if rk in a_rmap:
                rk = f"{rk}#{idx + 1}"
            a_rmap[rk] = r
        for rk in list(b_rmap.keys()) + [k for k in a_rmap.keys() if k not in b_rmap]:
            if rk in b_rmap and rk not in a_rmap:
                _add_entry("Measurement Rubrics", f"rubrics.{rk}", f"Rubric: {rk} (Removed)", b_rmap[rk], "(removed)")
            elif rk in a_rmap and rk not in b_rmap:
                _add_entry("Measurement Rubrics", f"rubrics.{rk}", f"Rubric: {rk} (Added)", "(none)", a_rmap[rk])
            elif b_rmap[rk] != a_rmap[rk]:
                r_title = (a_rmap[rk].get("title") if isinstance(a_rmap[rk], dict) else None) or rk
                _add_entry("Measurement Rubrics", f"rubrics.{rk}", f"Rubric: {r_title}", b_rmap[rk], a_rmap[rk])

    # 6. Learning Plan
    b_lp = _get_section_val(before, b_meta, "learning_plan_table") or []
    a_lp = _get_section_val(after, a_meta, "learning_plan_table") or []
    if b_lp != a_lp:
        if isinstance(b_lp, list) and isinstance(a_lp, list):
            max_rows = max(len(b_lp), len(a_lp))
            for idx in range(max_rows):
                b_row = b_lp[idx] if idx < len(b_lp) else None
                a_row = a_lp[idx] if idx < len(a_lp) else None
                if b_row != a_row:
                    if b_row is None:
                        _add_entry("Learning Plan", f"metadata.learning_plan_table[{idx}]", f"Learning Plan Row #{idx + 1} (Added)", "(none)", a_row)
                    elif a_row is None:
                        _add_entry("Learning Plan", f"metadata.learning_plan_table[{idx}]", f"Learning Plan Row #{idx + 1} (Removed)", b_row, "(removed)")
                    else:
                        _add_entry("Learning Plan", f"metadata.learning_plan_table[{idx}]", f"Learning Plan Row #{idx + 1}", b_row, a_row)
        else:
            _add_entry("Learning Plan", "metadata.learning_plan_table", "Learning Plan Table", b_lp, a_lp)

    b_lpt = _get_section_val(before, b_meta, "learning_plan_topics")
    a_lpt = _get_section_val(after, a_meta, "learning_plan_topics")
    if b_lpt != a_lpt:
        _add_entry("Learning Plan", "metadata.learning_plan_topics", "Learning Plan Topics", b_lpt, a_lpt)

    # 7. References & Policies
    for key in sorted(_DIFF_REF_POLICY_KEYS):
        bv = _get_section_val(before, b_meta, key)
        av = _get_section_val(after, a_meta, key)
        if bv != av:
            _add_entry("References & Policies", f"metadata.{key}", _human_field_label(key), bv, av)

    return diffs


def detect_review_changes(doc: Dict[str, Any]) -> Dict[str, Any]:
    """
    Compare current blueprint syllabus hash against the submission snapshot hash while In Review.
    Returns change status, hashes, and structured field-level diffs if modified.
    """
    if not isinstance(doc, dict):
        return {
            "change_detected": False,
            "submitted_hash": "",
            "current_hash": "",
            "changes_diff": [],
            "diff_count": 0,
            "last_modified_at": None,
            "last_modified_by": None,
        }
    wf = get_workflow(doc)
    bp = doc.get("blueprint") or {}
    current_hash = compute_hash(bp)
    submitted_hash = wf.get("submitted_hash") or wf.get("content_hash") or ""
    change_detected = bool(is_syllabus_in_review(doc) and submitted_hash and current_hash != submitted_hash)

    changed_by = doc.get("last_modified_by") or wf.get("last_modified_by") or ""
    changed_at = doc.get("updated_at") or wf.get("updated_at") or ""

    changes_diff: List[Dict[str, Any]] = []
    if change_detected:
        snapshot = wf.get("submitted_snapshot")
        if isinstance(snapshot, dict) and snapshot:
            changes_diff = compute_syllabus_diff(
                snapshot,
                syllabus_portion(bp),
                changed_by=changed_by,
                changed_at=changed_at,
            )
        if not changes_diff:
            changes_diff = [{
                "section": "Syllabus Content",
                "field": "content_hash",
                "label": "Submitted Syllabus Snapshot",
                "before": f"Submitted hash {submitted_hash[:12]}..." if submitted_hash else "Submitted snapshot unavailable",
                "after": f"Current hash {current_hash[:12]}..." if current_hash else "Modified",
                "changed_by": changed_by,
                "changed_at": changed_at,
            }]

    return {
        "change_detected": change_detected,
        "submitted_hash": submitted_hash,
        "current_hash": current_hash,
        "changes_diff": changes_diff,
        "diff_count": len(changes_diff),
        "last_modified_at": doc.get("updated_at"),
        "last_modified_by": doc.get("last_modified_by"),
    }


def bypass_review_changes(doc: Dict[str, Any], user: Dict[str, Any], remarks: str = "") -> Dict[str, Any]:
    """
    Allow an authorized signatory (or admin) to acknowledge and bypass detected syllabus changes
    during review, logging an immutable PST audit entry and re-syncing the submitted snapshot/hash.
    """
    if not is_syllabus_in_review(doc):
        raise WorkflowError("Bypass changes is only allowed while the syllabus is In Review.")
    is_admin = isinstance(user, dict) and user.get("role") == "admin"
    if not (user_can_act(user, doc) or is_admin):
        raise WorkflowError("Only the assigned reviewer for the current step (or an administrator) can bypass detected changes.")

    wf = get_workflow(doc)
    info = detect_review_changes(doc)
    if not info["change_detected"]:
        return {"already_synced": True, "workflow": wf, "bypass_entry": None}

    step = current_step(wf)
    now_iso = _now()
    uname = (user or {}).get("username") or ""
    fname = (user or {}).get("full_name") or uname
    step_key = step["key"] if step else (wf.get("status") or "")
    step_lbl = step["label"] if step else status_label(wf.get("status") or "")
    role_val = (user or {}).get("position_title") or (step["role"] if step else "") or (user or {}).get("role") or ""
    clean_remarks = (remarks or "").strip()

    diff_summary = [
        {
            "section": d.get("section", ""),
            "field": d.get("field", ""),
            "label": d.get("label", ""),
            "before": d.get("before", ""),
            "after": d.get("after", ""),
        }
        for d in (info.get("changes_diff") or [])[:25]
    ]

    entry = {
        "action": "bypass_changes",
        "step": step_key,
        "step_label": step_lbl,
        "username": uname,
        "full_name": fname,
        "role": role_val,
        "remarks": clean_remarks,
        "previous_hash": info["submitted_hash"],
        "current_hash": info["current_hash"],
        "diff_count": info["diff_count"],
        "diff_summary": diff_summary,
        "timestamp": now_iso,
    }

    wf.setdefault("change_bypass_log", []).append(entry)
    wf.setdefault("history", []).append({
        "at": now_iso,
        "by": uname,
        "action": "bypass_changes",
        "step": step_key,
        "remarks": clean_remarks or f"Bypassed {info['diff_count']} detected syllabus change(s) and proceeded.",
        "cycle": wf.get("cycle", 1),
        "previous_hash": info["submitted_hash"],
        "current_hash": info["current_hash"],
        "diff_count": info["diff_count"],
    })

    wf["submitted_hash"] = info["current_hash"]
    wf["content_hash"] = info["current_hash"]
    wf["submitted_snapshot"] = copy.deepcopy(syllabus_portion(doc.get("blueprint") or {}))
    wf["last_bypass_at"] = now_iso
    wf["last_bypass_by"] = uname
    _sync_doc_workflow_flags(doc, wf)

    return {"already_synced": False, "workflow": wf, "bypass_entry": entry}


def _build_signature_entry(
    step_key: str,
    role: str,
    label: str,
    action_label: str,
    user_canonical: str,
    user: Dict[str, Any],
    remarks: str,
    content_hash: str,
    signed_at: str,
    inspection_confirmed: bool = False,
    inspected_at: Optional[str] = None,
) -> Dict[str, Any]:
    sig_entry: Dict[str, Any] = {
        "step": step_key,
        "role": role,
        "label": label,
        "action_label": action_label,
        "username": user_canonical,
        "full_name": user.get("full_name") or user["username"],
        "title": user.get("position_title") or label,
        "decision": "approved",
        "remarks": remarks or "",
        "signed_at": signed_at,
        "signature_data": user.get("signature_data") or "",
        "content_hash": content_hash,
    }
    if inspection_confirmed or (inspected_at and str(inspected_at).strip()):
        sig_entry["inspection_confirmed"] = True
        sig_entry["inspected_at"] = (
            str(inspected_at).strip() if (inspected_at and str(inspected_at).strip()) else signed_at
        )
    return sig_entry


def sign(
    doc: Dict[str, Any],
    user: Dict[str, Any],
    decision: str,
    remarks: str,
    required_item_ids: Optional[List[str]] = None,
    overall_recommendation: Optional[str] = None,
    expected_hash: Optional[str] = None,
    bypass_changes: bool = False,
    bypass_remarks: str = "",
    inspection_confirmed: bool = False,
    inspected_at: Optional[str] = None,
) -> Dict[str, Any]:
    """decision: 'approve' (sign & forward) or 'return' (send back for revision)."""
    wf = get_workflow(doc)
    step = current_step(wf)
    if not step:
        raise WorkflowError("This syllabus is not awaiting any signature.")
    if wf.get("status") in REVISION_STATUSES:
        return handle_revision_action(doc, user, action=decision, remarks=remarks)
    if not user_can_act(user, doc, step):
        raise WorkflowError(f"Only the {step['label']} assigned to this program/college can act on this step.")

    if decision == "return":
        if not (remarks or "").strip():
            raise WorkflowError("Please write remarks explaining what needs to be revised.")
        wf["status"] = "returned"
        wf["cycle"] = int(wf.get("cycle", 1)) + 1
        wf["signatures"] = []
        wf["author_submissions"] = {}
        wf["is_awaiting_coauthors"] = False
        wf["is_locked"] = False
        wf["is_pending"] = False
        _sync_doc_workflow_flags(doc, wf)
        _log(wf, user["username"], "returned", remarks=remarks, step=step["key"])
        return wf

    if decision != "approve":
        raise WorkflowError("Unknown decision.")
    if not user.get("has_signature"):
        raise WorkflowError("Please upload or draw your e-signature first (My E-Signature).")

    bp = doc.get("blueprint") or {}
    if not wf.get("content_hash"):
        wf["content_hash"] = compute_hash(bp)
    if not wf.get("submitted_hash"):
        wf["submitted_hash"] = wf["content_hash"]

    change_info = detect_review_changes(doc)
    expected_clean = str(expected_hash or "").strip()
    if expected_clean and expected_clean != change_info["current_hash"]:
        raise WorkflowConflictError(
            "The syllabus was modified while you were reviewing it. Please inspect the updated changes before approving.",
            payload={"conflict": True, "reason": "hash_changed_during_inspection", **change_info},
        )
    if change_info["change_detected"] and not bypass_changes:
        raise WorkflowConflictError(
            "Changes were detected in the syllabus since submission. Inspect the changes and choose 'Bypass Changes & Proceed' or 'Return for Revision'.",
            payload={"conflict": True, "reason": "changes_detected_since_submission", **change_info},
        )

    # 80% Student Acknowledgment Threshold Enforcement (allow only with valid PH-authorized bypass)
    if step["key"] == "student_ack" and decision == "approve":
        stats = get_student_acknowledgment_stats(doc)
        if not stats["meets_threshold"] and not has_valid_authorized_ack_bypass(doc):
            raise WorkflowError(
                f"Cannot endorse syllabus to Dean: Student acknowledgment has not reached the required 80% threshold "
                f"({stats['total_acknowledged']}/{stats['total_students']} signed, {stats['percentage']}%. "
                f"Minimum required: {stats['min_required']} students)."
            )

    if step["key"] == "dean" and decision == "approve":
        stats = get_student_acknowledgment_stats(doc)
        if not stats["meets_threshold"] and not has_valid_authorized_ack_bypass(doc):
            raise WorkflowError(
                f"Cannot sign/approve syllabus: Student acknowledgment has not reached the required 80% threshold "
                f"({stats['total_acknowledged']}/{stats['total_students']} signed, {stats['percentage']}%. "
                f"Minimum required: {stats['min_required']} students)."
            )

    # Strict Committee Evaluation Form (FM-USeP-MID-02) & Inspection Gate
    if step["key"] in ("committee_members", "committee_chair") and decision == "approve":
        val = validate_evaluation_form_completion(doc)
        if not val["is_complete"]:
            raise WorkflowValidationError(
                f"Cannot affix committee signature: Syllabus Review Form (FM-USeP-MID-02) is incomplete. {val['summary']}",
                details=val,
            )
        if not inspection_confirmed:
            missing_with_insp = list(val.get("missing_fields") or [])
            if "inspection_confirmed" not in missing_with_insp:
                missing_with_insp.append("inspection_confirmed")
            raise WorkflowValidationError(
                "Cannot affix committee signature: please inspect the syllabus and confirm completion of the Syllabus Review Form (FM-USeP-MID-02) before signing.",
                details={**val, "missing_fields": missing_with_insp},
            )

    if step.get("requires_checklist"):
        cl = wf.get("checklist")
        if not cl:
            cl = {"responses": {}, "comments": {}, "overall_recommendation": "", "general_remarks": "", "updated_by": None, "updated_at": None}
            wf["checklist"] = cl

        missing = [i for i in (required_item_ids or []) if not cl.get("responses", {}).get(i)]
        if missing:
            raise WorkflowError(f"Please answer all checklist items before signing ({len(missing)} unanswered).")

        if overall_recommendation and overall_recommendation.strip():
            cl["overall_recommendation"] = overall_recommendation.strip()
        elif not cl.get("overall_recommendation"):
            cl["overall_recommendation"] = "Approved" if decision == "approve" else "Revise and Resubmit"

    if change_info["change_detected"] and bypass_changes:
        bypass_review_changes(doc, user, remarks=bypass_remarks or remarks)

    import auth
    user_canonical = auth.LEGACY_USERNAME_ALIASES.get(user["username"], user["username"])
    now_ts = _now()

    has_inspection = bool(inspection_confirmed or (inspected_at and str(inspected_at).strip()))
    effective_inspected_at = (
        str(inspected_at).strip() if (inspected_at and str(inspected_at).strip()) else now_ts
    ) if has_inspection else None

    if has_inspection and effective_inspected_at:
        wf["inspected_at"] = effective_inspected_at
        doc["inspected_at"] = effective_inspected_at

    # Handle Step 1: committee_members review
    if step["key"] == "committee_members":
        wf["signatures"].append(_build_signature_entry(
            step_key="committee_members",
            role="review_committee",
            label="Review Committee Member",
            action_label="Reviewed by",
            user_canonical=user_canonical,
            user=user,
            remarks=remarks,
            content_hash=wf["content_hash"],
            signed_at=now_ts,
            inspection_confirmed=has_inspection,
            inspected_at=effective_inspected_at,
        ))
        _log(wf, user["username"], "signed", remarks=remarks, step="committee_members")

        comm_list = wf.get("committee_members") or []
        non_chair = [m for m in comm_list if m.get("role") != "Review Committee Chair"]
        signed_canonicals = {auth.LEGACY_USERNAME_ALIASES.get(s.get("username"), s.get("username")) for s in wf.get("signatures", []) if s.get("step") == "committee_members"}
        all_non_chair_signed = all(auth.LEGACY_USERNAME_ALIASES.get(m.get("username"), m.get("username")) in signed_canonicals for m in non_chair)

        if all_non_chair_signed or not non_chair:
            wf["status"] = "for_committee_chair"
            wf["step_entered_at"] = _now()
        else:
            wf["status"] = "for_committee_review"
        _sync_doc_workflow_flags(doc, wf)
        return wf

    # Handle Step 2: committee_chair endorsement
    if step["key"] == "committee_chair":
        wf["signatures"].append(_build_signature_entry(
            step_key="committee_chair",
            role="review_committee_chair",
            label="Review Committee Chair",
            action_label="Endorsed by Chair",
            user_canonical=user_canonical,
            user=user,
            remarks=remarks,
            content_hash=wf["content_hash"],
            signed_at=now_ts,
            inspection_confirmed=has_inspection,
            inspected_at=effective_inspected_at,
        ))
        _log(wf, user["username"], "signed", remarks=remarks, step="committee_chair")
        wf["status"] = "for_program_head"
        wf["step_entered_at"] = _now()
        _sync_doc_workflow_flags(doc, wf)
        return wf

    # Steps 3-6: Program Head, QA Head, Student Ack, Dean
    wf["signatures"].append(_build_signature_entry(
        step_key=step["key"],
        role=step["role"],
        label=step["label"],
        action_label=step["action_label"],
        user_canonical=user_canonical,
        user=user,
        remarks=remarks,
        content_hash=wf["content_hash"],
        signed_at=now_ts,
        inspection_confirmed=has_inspection,
        inspected_at=effective_inspected_at,
    ))
    _log(wf, user["username"], "signed", remarks=remarks, step=step["key"])

    idx = WORKFLOW_STEPS.index(step)
    if idx + 1 < len(WORKFLOW_STEPS):
        wf["status"] = WORKFLOW_STEPS[idx + 1]["status"]
        wf["step_entered_at"] = now_ts
        _sync_doc_workflow_flags(doc, wf)
    else:
        wf["status"] = "approved"
        wf["approval_stage"] = "approved"
        wf["status_label"] = STATUS_LABELS["approved"]
        wf["approved"] = True
        wf["is_locked"] = True
        wf["is_pending"] = False
        wf["dean_approved"] = True
        wf["dean_approved_at"] = now_ts
        wf["dean_approved_by"] = user_canonical
        wf["dean_approved_by_name"] = user.get("full_name") or user.get("username")
        wf["approved_at"] = now_ts
        wf["step_entered_at"] = None
        if has_inspection and effective_inspected_at:
            wf["dean_inspected_at"] = effective_inspected_at

        stats_at_approval = get_student_acknowledgment_stats(doc)
        ack_byp = wf.get("ack_bypass")
        byp_authorized = has_valid_authorized_ack_bypass(doc) or (
            isinstance(ack_byp, dict)
            and int(ack_byp.get("cycle") or 0) == int(wf.get("cycle", 1) or 1)
            and ack_byp.get("bypass_status") == "authorized_by_program_head"
        )
        if not stats_at_approval["meets_threshold"] and byp_authorized:
            wf["approved_under_ack_bypass"] = True
            doc["approved_under_ack_bypass"] = True
            if not wf.get("ack_rate_at_bypass"):
                byp_dict = ack_byp if isinstance(ack_byp, dict) else {}
                rate_snap = {
                    "actual_ack_count": byp_dict.get("actual_ack_count", stats_at_approval["total_acknowledged"]),
                    "total_enrolled": byp_dict.get("total_enrolled", stats_at_approval["total_students"]),
                    "actual_ack_pct": byp_dict.get("actual_ack_pct", stats_at_approval["percentage"]),
                    "min_required": byp_dict.get("min_required", stats_at_approval["min_required"]),
                    "reason_category": byp_dict.get("reason_category", ""),
                    "bypass_reason": byp_dict.get("bypass_reason", ""),
                    "memo_ref": byp_dict.get("memo_ref", ""),
                    "requested_by": byp_dict.get("requested_by"),
                    "requested_by_name": byp_dict.get("requested_by_name"),
                    "requested_at_pst": byp_dict.get("requested_at_pst"),
                    "authorized_by": byp_dict.get("program_head_authorized_by"),
                    "authorized_by_name": byp_dict.get("program_head_authorized_by_name"),
                    "program_code": byp_dict.get("program_head_program_code") or byp_dict.get("assigned_program_code") or "",
                    "decision_remarks": byp_dict.get("decision_remarks", ""),
                    "decided_at_pst": byp_dict.get("program_head_authorized_at_pst") or byp_dict.get("decided_at_pst"),
                    "stamped_at_pst": _now_pst(),
                }
                wf["ack_rate_at_bypass"] = copy.deepcopy(rate_snap)
                doc["ack_rate_at_bypass"] = copy.deepcopy(rate_snap)

        _sync_doc_workflow_flags(doc, wf)
        _log(wf, user["username"], "approved", step=step["key"])
        try:
            import courses_store
            courses_store.auto_generate_class_record(doc)
        except Exception:
            pass
    return wf


def validate_for_submission(bp: Dict[str, Any]) -> List[str]:
    problems = []
    meta = bp.get("metadata") or {}
    if not (meta.get("course_code") or "").strip():
        problems.append("course code is missing")
    if not (meta.get("course_description") or "").strip():
        problems.append("course description is missing")
    if not bp.get("course_outcomes"):
        problems.append("at least one Course Learning Outcome (CLO) is required")
    if not (meta.get("syllabus_assessment_activities") or []):
        problems.append("Part VI assessment activities are missing")
    return problems


def public_view(doc: Dict[str, Any]) -> Dict[str, Any]:
    """Workflow info safe to send to the browser."""
    wf = get_workflow(doc)
    step = current_step(wf)
    q_age = get_queue_age(doc)
    import courses_store
    authors = courses_store.get_doc_authors(doc)
    author_submissions = wf.get("author_submissions") or {}
    if wf.get("status") == "returned":
        author_submissions = {}
    submitted_unames = set((k or "").strip().lower() for k in author_submissions.keys())
    pending_authors = [a for a in authors if (a.get("username") or "").strip().lower() not in submitted_unames]
    submitted_authors = [a for a in authors if (a.get("username") or "").strip().lower() in submitted_unames]

    # Dynamic status label if awaiting co-author submission
    status_lbl = status_label(wf["status"])
    if wf.get("is_awaiting_coauthors") and wf["status"] == "draft":
        status_lbl = f"Draft (Awaiting Co-Authors: {len(submitted_authors)}/{len(authors)} Submitted)"

    change_info = detect_review_changes(doc)
    author_sig_snap = resolve_author_signature_snapshot(doc)
    eval_validation = validate_evaluation_form_completion(doc)
    ack_bypass = wf.get("ack_bypass")
    approved_under_ack_bypass = bool(
        (wf.get("approved_under_ack_bypass") is True)
        or (doc.get("approved_under_ack_bypass") is True)
    )
    ack_rate_at_bypass = wf.get("ack_rate_at_bypass") or doc.get("ack_rate_at_bypass")

    pub_dict: Dict[str, Any] = {
        "authors": authors,
        "author_submissions": author_submissions,
        "author_signature_snapshot": author_sig_snap,
        "evaluation_validation": eval_validation,
        "is_awaiting_coauthors": wf.get("is_awaiting_coauthors", False),
        "pending_authors": pending_authors,
        "submitted_authors": submitted_authors,
        "all_authors_submitted": len(pending_authors) == 0,
        "is_multi_authored": len(authors) > 1,
        "days_in_queue": q_age["days_in_queue"],
        "is_bottleneck": q_age["is_overdue"],
        "step_entered_at": q_age["step_entered_at"],
        "threshold_days": q_age["threshold_days"],
        "last_reminder_sent_at": q_age.get("last_reminder_sent_at"),
        "status": wf["status"],
        "approval_stage": wf.get("approval_stage") or wf["status"],
        "status_label": status_lbl,
        "in_review": is_syllabus_in_review(doc),
        "locked": wf["status"] not in EDITABLE_STATUSES,
        "is_locked": wf["status"] not in EDITABLE_STATUSES,
        "is_pending": bool(wf["is_pending"]) if "is_pending" in wf else (wf["status"] not in EDITABLE_STATUSES and wf["status"] != "approved"),
        "resolved": wf["status"] == "approved",
        "approved": wf["status"] == "approved",
        "dean_approved": bool(wf.get("dean_approved") or doc.get("dean_approved") or wf["status"] == "approved"),
        "dean_approved_at": wf.get("dean_approved_at") or doc.get("dean_approved_at") or wf.get("approved_at"),
        "dean_approved_by": wf.get("dean_approved_by") or doc.get("dean_approved_by"),
        "dean_approved_by_name": wf.get("dean_approved_by_name"),
        "inspected_at": wf.get("inspected_at") or doc.get("inspected_at"),
        "dean_inspected_at": wf.get("dean_inspected_at"),
        "cycle": wf.get("cycle", 1),
        "current_step": step["key"] if step else None,
        "current_step_label": step["label"] if step else None,
        "submitted_at": wf.get("submitted_at"),
        "submitted_by": wf.get("submitted_by"),
        "submitted_by_name": wf.get("submitted_by_name"),
        "submitted_hash": change_info["submitted_hash"],
        "current_hash": change_info["current_hash"],
        "change_detected": change_info["change_detected"],
        "changes_diff": change_info["changes_diff"],
        "diff_count": change_info["diff_count"],
        "change_bypass_log": wf.get("change_bypass_log") or [],
        "last_bypass_at": wf.get("last_bypass_at"),
        "last_bypass_by": wf.get("last_bypass_by"),
        "ack_bypass": copy.deepcopy(ack_bypass) if isinstance(ack_bypass, dict) else None,
        "approved_under_ack_bypass": approved_under_ack_bypass,
        "ack_rate_at_bypass": copy.deepcopy(ack_rate_at_bypass) if isinstance(ack_rate_at_bypass, dict) else None,
        "assigned_committee": wf.get("assigned_committee"),
        "assigned_committee_name": wf.get("assigned_committee_name"),
        "submission_notes": wf.get("submission_notes"),
        "approved_at": wf.get("approved_at"),
        "content_hash": wf.get("content_hash"),
        "signatures": wf.get("signatures", []),
        "checklist": wf.get("checklist"),
        "committee_members": wf.get("committee_members") or [],
        "history": wf.get("history", [])[-30:],
        "revision_reason": wf.get("revision_reason", ""),
        "student_ack_stats": get_student_acknowledgment_stats(doc),
        "student_acknowledgments": _collect_active_student_acknowledgments(doc)[0],
        "revision_request": wf.get("revision_request"),
        "is_revision_pending": wf.get("status") in REVISION_STATUSES,
        "steps": [{"key": s["key"], "label": s["label"], "action_label": s["action_label"], "role": s["role"]} for s in WORKFLOW_STEPS],
    }
    if isinstance(ack_bypass, dict):
        pub_dict["unsigned_students"] = get_unsigned_students_for_ack(doc)
    return pub_dict


def build_inspection_payload(doc: Dict[str, Any]) -> Dict[str, Any]:
    """
    Build the full structured syllabus inspection payload for mandatory signatory review
    prior to approval and locking.
    """
    course_doc = doc if isinstance(doc, dict) else {}
    bp = course_doc.get("blueprint") if isinstance(course_doc.get("blueprint"), dict) else {}
    meta = copy.deepcopy(bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {})
    wf_pub = public_view(course_doc)
    change_info = detect_review_changes(course_doc)

    return {
        "course_id": course_doc.get("id") or course_doc.get("course_id") or "",
        "course_code": (meta.get("course_code") or course_doc.get("course_code") or "").strip(),
        "course_title": (meta.get("course_title") or course_doc.get("course_title") or "").strip(),
        "section": (meta.get("section") or course_doc.get("section") or "").strip(),
        "semester_ay": (meta.get("semester_ay") or course_doc.get("semester_ay") or "").strip(),
        "credit_units": meta.get("credit_units") or course_doc.get("credit_units") or "",
        "program_code": (meta.get("program_code") or course_doc.get("program_code") or course_doc.get("program") or "").strip(),
        "college": (meta.get("college") or course_doc.get("college") or "").strip(),
        "owner": course_doc.get("owner") or "",
        "faculty_name": meta.get("faculty_name") or course_doc.get("faculty_name") or course_doc.get("owner") or "",
        "metadata": meta,
        "course_outcomes": copy.deepcopy(bp.get("course_outcomes") or []),
        "rubrics": copy.deepcopy(bp.get("rubrics") or []),
        "terms": copy.deepcopy(bp.get("terms") or []),
        "tos": copy.deepcopy(bp.get("tos") if bp.get("tos") is not None else course_doc.get("tos")),
        "student_ack_stats": wf_pub.get("student_ack_stats") or get_student_acknowledgment_stats(course_doc),
        "ack_bypass": wf_pub.get("ack_bypass"),
        "approved_under_ack_bypass": bool(wf_pub.get("approved_under_ack_bypass")),
        "ack_rate_at_bypass": wf_pub.get("ack_rate_at_bypass"),
        "unsigned_students": get_unsigned_students_for_ack(course_doc),
        "author_signature_snapshot": wf_pub.get("author_signature_snapshot") or resolve_author_signature_snapshot(course_doc),
        "evaluation_validation": wf_pub.get("evaluation_validation") or validate_evaluation_form_completion(course_doc),
        "workflow": wf_pub,
        "change_info": change_info,
    }


def request_revision(doc: Dict[str, Any], user: Dict[str, Any], reason: str = "") -> Dict[str, Any]:
    wf = get_workflow(doc)
    is_owner = (doc.get("owner") == user.get("username"))
    is_admin = (user.get("role") == "admin")
    if not (is_owner or is_admin):
        raise WorkflowError("Only the faculty who owns this syllabus can request a revision.")
    if wf.get("status") != "approved":
        raise WorkflowError("A revision request can only be submitted for an approved syllabus.")
    if not (reason or "").strip():
        raise WorkflowError("Please state the specific official reason for requesting syllabus revision.")

    owner = doc.get("owner", user["username"])
    is_ph = is_owner_program_head(owner)

    now_ts = _now()
    user_name = user.get("full_name") or user.get("username")
    target_status = "revision_for_associate_dean" if is_ph else "revision_for_program_head"

    wf["status"] = target_status
    wf["step_entered_at"] = now_ts
    wf["revision_reason"] = (reason or "").strip()
    wf["revision_request"] = {
        "requested_by": user["username"],
        "requested_by_name": user_name,
        "requested_at": now_ts,
        "reason": (reason or "").strip(),
        "owner_is_program_head": is_ph,
        "current_reviewer": "associate_dean" if is_ph else "program_head",
        "endorsements": [],
        "status": "pending",
    }
    _sync_doc_workflow_flags(doc, wf)
    _log(wf, user["username"], "revision_requested", remarks=reason.strip(), step="faculty")
    return wf


def handle_revision_action(doc: Dict[str, Any], user: Dict[str, Any], action: str, remarks: str = "") -> Dict[str, Any]:
    """
    Handle endorsement, approval, or rejection of a syllabus revision request.
    action: 'endorse' / 'approve' or 'reject'
    """
    wf = get_workflow(doc)
    status = wf.get("status")
    if status not in REVISION_STATUSES:
        raise WorkflowError("This course does not have an active revision request pending action.")

    if not user_can_act(user, doc):
        step = current_step(wf)
        label = step["label"] if step else "authorized reviewer"
        raise WorkflowError(f"Only the {label} can act on this revision request.")

    action_clean = str(action or "").lower().strip()
    is_approve_or_endorse = action_clean in {"approve", "endorse", "yes", "accept"}
    is_reject = action_clean in {"reject", "return", "deny", "no"}
    if not (is_approve_or_endorse or is_reject):
        raise WorkflowError("Invalid action. Must be 'endorse'/'approve' or 'reject'.")

    rev_req = wf.get("revision_request") or {}
    now_ts = _now()
    user_name = user.get("full_name") or user.get("username")

    if is_reject:
        if not (remarks or "").strip():
            raise WorkflowError("Please provide remarks explaining why the revision request was rejected.")
        wf["status"] = "approved"
        rev_req["status"] = "rejected"
        rev_req["rejected_by"] = user["username"]
        rev_req["rejected_by_name"] = user_name
        rev_req["rejected_at"] = now_ts
        rev_req["rejection_remarks"] = remarks.strip()
        wf["revision_request"] = rev_req
        _sync_doc_workflow_flags(doc, wf)
        _log(wf, user["username"], "revision_rejected", remarks=remarks.strip(), step=status)
        return wf

    # Endorse / Approve
    if status in {"revision_for_program_head", "revision_for_associate_dean"}:
        endorsement_step = "program_head" if status == "revision_for_program_head" else "associate_dean"
        rev_req["endorsements"] = rev_req.get("endorsements") or []
        rev_req["endorsements"].append({
            "step": endorsement_step,
            "by": user["username"],
            "name": user_name,
            "at": now_ts,
            "remarks": (remarks or "").strip(),
        })
        rev_req["current_reviewer"] = "dean"
        wf["revision_request"] = rev_req
        wf["status"] = "revision_for_dean"
        wf["step_entered_at"] = now_ts
        _sync_doc_workflow_flags(doc, wf)
        _log(wf, user["username"], "revision_endorsed", remarks=(remarks or "").strip(), step=endorsement_step)
        return wf

    if status == "revision_for_dean":
        # Dean approves -> unlock syllabus into draft for cycle increment
        prev_cycle = int(wf.get("cycle", 1))
        wf["status"] = "draft"
        wf["cycle"] = prev_cycle + 1
        wf["signatures"] = []
        wf["author_submissions"] = {}
        wf["is_awaiting_coauthors"] = False
        wf["approved_at"] = None
        rev_req["status"] = "approved"
        rev_req["approved_by"] = user["username"]
        rev_req["approved_by_name"] = user_name
        rev_req["approved_at"] = now_ts
        rev_req["approval_remarks"] = (remarks or "").strip()
        wf["revision_request"] = rev_req
        _sync_doc_workflow_flags(doc, wf)
        _log(wf, user["username"], "revision_approved", remarks=(remarks or "").strip(), step="dean")
        return wf

    return wf
