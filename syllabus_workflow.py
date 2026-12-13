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
import re
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

import time_utils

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

# Metadata fields that belong to the individual class/section (not the syllabus content)
# and may still be edited after the syllabus is locked.
SECTION_LEVEL_META_FIELDS = {"section", "schedule", "room", "transmutation_base", "passing_percentage", "grading_mode"}

# Metadata fields belonging to the Step 7 CLO Report / Course Assessment Plan (editable post-approval)
CLO_REPORT_META_FIELDS = {"course_assessment_plan", "clo_report_data", "clo_report_synced_hash", "clo_report_notes"}


def _now() -> str:
    return time_utils.now_iso()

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

    doc["workflow_status"] = status
    doc["approval_stage"] = approval_stage
    doc["is_locked"] = bool(wf["is_locked"])
    doc["is_approved"] = bool(is_approved_status)
    doc["dean_approved"] = bool(wf["dean_approved"])
    doc["dean_approved_at"] = wf.get("dean_approved_at") or wf.get("approved_at")
    doc["dean_approved_by"] = wf.get("dean_approved_by")
    doc["resolved"] = bool(is_approved_status)
    doc["is_pending"] = bool(is_active_pending)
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
        "submitted_at": None,
        "submitted_by": None,
        "submitted_by_name": None,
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
def syllabus_portion(bp: Dict[str, Any]) -> Dict[str, Any]:
    """The part of the blueprint that constitutes the syllabus (what gets reviewed & locked)."""
    meta = {k: v for k, v in (bp.get("metadata") or {}).items() if k not in SECTION_LEVEL_META_FIELDS}
    return {
        "metadata": meta,
        "course_outcomes": bp.get("course_outcomes") or [],
        "rubrics": bp.get("rubrics") or [],
        "terms": bp.get("terms") or [],
    }


def compute_hash(bp: Dict[str, Any]) -> str:
    raw = json.dumps(syllabus_portion(bp), sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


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
        wf["submitted_at"] = now_ts
        wf["step_entered_at"] = now_ts
        wf["submitted_by"] = ", ".join(a.get("username") or a.get("name") for a in authors)
        wf["submitted_by_name"] = ", ".join(a.get("name") for a in authors)
        wf["signatures"] = []
        wf["approved_at"] = None
        _sync_doc_workflow_flags(doc, wf)
        _log(wf, user["username"], "submitted",
             remarks=f"All {len(authors)} faculty author(s) confirmed submission: {wf['submitted_by_name']}.",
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
    cl["overall_recommendation"] = str(data.get("overall_recommendation") or "")
    cl["general_remarks"] = str(data.get("general_remarks") or "")
    cl["updated_by"] = user["username"]
    cl["updated_at"] = _now()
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

def sign(doc: Dict[str, Any], user: Dict[str, Any], decision: str, remarks: str,
         required_item_ids: Optional[List[str]] = None,
         overall_recommendation: Optional[str] = None) -> Dict[str, Any]:
    """decision: 'approve' (sign & forward) or 'return' (send back for revision)."""
    wf = get_workflow(doc)
    step = current_step(wf)
    if not step:
        raise WorkflowError("This syllabus is not awaiting any signature.")
    if wf.get("status") in REVISION_STATUSES:
        return handle_revision_action(doc, user, action=decision, remarks=remarks)
    if not user_can_act(user, doc, step):
        raise WorkflowError(f"Only the {step['label']} assigned to this program/college can act on this step.")
    if decision == "approve" and not user.get("has_signature"):
        raise WorkflowError("Please upload or draw your e-signature first (My E-Signature).")

    bp = doc.get("blueprint") or {}
    if not wf.get("content_hash"):
        wf["content_hash"] = compute_hash(bp)
    elif compute_hash(bp) != wf.get("content_hash"):
        raise WorkflowError("The syllabus content changed after submission. It must be resubmitted.")

    if decision == "return":
        if not (remarks or "").strip():
            raise WorkflowError("Please write remarks explaining what needs to be revised.")
        wf["status"] = "returned"
        wf["cycle"] = int(wf.get("cycle", 1)) + 1
        wf["signatures"] = []
        wf["author_submissions"] = {}
        wf["is_awaiting_coauthors"] = False
        _sync_doc_workflow_flags(doc, wf)
        _log(wf, user["username"], "returned", remarks=remarks, step=step["key"])
        return wf

    if decision != "approve":
        raise WorkflowError("Unknown decision.")

    # 80% Student Acknowledgment Threshold Enforcement
    if step["key"] == "student_ack" and decision == "approve":
        stats = get_student_acknowledgment_stats(doc)
        if not stats["meets_threshold"]:
            raise WorkflowError(
                f"Cannot endorse syllabus to Dean: Student acknowledgment has not reached the required 80% threshold "
                f"({stats['total_acknowledged']}/{stats['total_students']} signed, {stats['percentage']}%. "
                f"Minimum required: {stats['min_required']} students)."
            )

    if step["key"] == "dean" and decision == "approve":
        stats = get_student_acknowledgment_stats(doc)
        if not stats["meets_threshold"]:
            raise WorkflowError(
                f"Cannot sign/approve syllabus: Student acknowledgment has not reached the required 80% threshold "
                f"({stats['total_acknowledged']}/{stats['total_students']} signed, {stats['percentage']}%. "
                f"Minimum required: {stats['min_required']} students)."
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

    import auth
    user_canonical = auth.LEGACY_USERNAME_ALIASES.get(user["username"], user["username"])

    # Handle Step 1: committee_members review
    if step["key"] == "committee_members":
        wf["signatures"].append({
            "step": "committee_members",
            "role": "review_committee",
            "label": "Review Committee Member",
            "action_label": "Reviewed by",
            "username": user_canonical,
            "full_name": user.get("full_name") or user["username"],
            "title": user.get("position_title") or "Review Committee Member",
            "decision": "approved",
            "remarks": remarks or "",
            "signed_at": _now(),
            "signature_data": user.get("signature_data") or "",
            "content_hash": wf["content_hash"],
        })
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
        wf["signatures"].append({
            "step": "committee_chair",
            "role": "review_committee_chair",
            "label": "Review Committee Chair",
            "action_label": "Endorsed by Chair",
            "username": user_canonical,
            "full_name": user.get("full_name") or user["username"],
            "title": user.get("position_title") or "Review Committee Chair",
            "decision": "approved",
            "remarks": remarks or "",
            "signed_at": _now(),
            "signature_data": user.get("signature_data") or "",
            "content_hash": wf["content_hash"],
        })
        _log(wf, user["username"], "signed", remarks=remarks, step="committee_chair")
        wf["status"] = "for_program_head"
        wf["step_entered_at"] = _now()
        _sync_doc_workflow_flags(doc, wf)
        return wf

    # Steps 3-5: Program Head, QA Head, Dean
    wf["signatures"].append({
        "step": step["key"],
        "role": step["role"],
        "label": step["label"],
        "action_label": step["action_label"],
        "username": user_canonical,
        "full_name": user.get("full_name") or user["username"],
        "title": user.get("position_title") or step["label"],
        "decision": "approved",
        "remarks": remarks or "",
        "signed_at": _now(),
        "signature_data": user.get("signature_data") or "",
        "content_hash": wf["content_hash"],
    })
    _log(wf, user["username"], "signed", remarks=remarks, step=step["key"])

    idx = WORKFLOW_STEPS.index(step)
    now_ts = _now()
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

    return {
        "authors": authors,
        "author_submissions": author_submissions,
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
        "locked": wf["status"] not in EDITABLE_STATUSES,
        "is_locked": wf["status"] not in EDITABLE_STATUSES,
        "is_pending": bool(wf["is_pending"]) if "is_pending" in wf else (wf["status"] not in EDITABLE_STATUSES and wf["status"] != "approved"),
        "resolved": wf["status"] == "approved",
        "approved": wf["status"] == "approved",
        "dean_approved": bool(wf.get("dean_approved") or doc.get("dean_approved") or wf["status"] == "approved"),
        "dean_approved_at": wf.get("dean_approved_at") or doc.get("dean_approved_at") or wf.get("approved_at"),
        "dean_approved_by": wf.get("dean_approved_by") or doc.get("dean_approved_by"),
        "dean_approved_by_name": wf.get("dean_approved_by_name"),
        "cycle": wf.get("cycle", 1),
        "current_step": step["key"] if step else None,
        "current_step_label": step["label"] if step else None,
        "submitted_at": wf.get("submitted_at"),
        "submitted_by": wf.get("submitted_by"),
        "submitted_by_name": wf.get("submitted_by_name"),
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
