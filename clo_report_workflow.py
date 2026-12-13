"""
clo_report_workflow.py
Hierarchical Submission & Approval Workflow Engine for USeP OBE Course Learning Outcome
(CLO) Assessment Reports (FM-USeP-MID-10).

Signatory Routing:
1. Regular Faculty Member / Co-Author:
   Faculty submits CLO Report -> Program Head reviews (Approve -> Approved & Locked, or Return)
2. Program Head (Course Owner):
   Program Head submits CLO Report -> Associate Dean reviews (bypassing self-approval; Dean fallback)
   -> Approved & Locked, or Return.
"""

from typing import Any, Dict, List, Optional
import auth
import time_utils

EDITABLE_CLO_STATUSES = {"draft", "returned"}
LOCKED_CLO_STATUSES = {"for_program_head", "for_associate_dean", "approved"}

CLO_STATUS_LABELS = {
    "draft": "Draft (Editable)",
    "for_program_head": "Awaiting Program Head Review",
    "for_associate_dean": "Awaiting Associate Dean Review (Program Head Course)",
    "approved": "Approved & Locked",
    "returned": "Returned for Revision",
}


class CLOReportWorkflowError(Exception):
    pass


def _now() -> str:
    return time_utils.now_iso()


def _canonical_username(raw: Any) -> str:
    uname = str(raw or "").strip()
    if not uname:
        return ""
    return auth.LEGACY_USERNAME_ALIASES.get(uname, uname).strip().lower()


def _normalize_program_code(prog: str) -> str:
    p = str(prog or "").strip().upper()
    if p.startswith("BS") and len(p) > 2 and p not in ("BSGEO",):
        return p[2:]
    return p


def _extract_course_program_codes(doc: Dict[str, Any]) -> List[str]:
    if not isinstance(doc, dict):
        return ["EE"]
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    raw_list: List[str] = []
    if isinstance(meta.get("programs"), list):
        raw_list.extend(str(p).strip() for p in meta["programs"] if str(p).strip())
    for cand in (doc.get("program_code"), meta.get("program_code"), doc.get("program")):
        if cand:
            raw_list.extend(p.strip() for p in str(cand).split(",") if p.strip())
    if not raw_list:
        cc = str(doc.get("course_code") or meta.get("course_code") or "").strip()
        parts = cc.split()
        if parts and parts[0].isalpha():
            raw_list.append(parts[0])
    out: List[str] = []
    for item in raw_list:
        up = item.upper()
        norm = _normalize_program_code(up)
        for v in (up, norm):
            if v and v not in out:
                out.append(v)
    return out or ["EE"]


def _course_author_usernames(doc: Dict[str, Any]) -> List[str]:
    if not isinstance(doc, dict):
        return []
    out: List[str] = []
    owner = _canonical_username(doc.get("owner"))
    if owner:
        out.append(owner)
    bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    for a in (doc.get("authors") or meta.get("authors") or []):
        uname = _canonical_username(a.get("username") if isinstance(a, dict) else a)
        if uname and uname not in out:
            out.append(uname)
    return out


def is_owner_program_head(owner_username: str) -> bool:
    """Check if the owner of the course holds the Program Head role."""
    if not owner_username:
        return False
    users = auth._load_users() or {}
    raw = str(owner_username).strip()
    uname = auth.LEGACY_USERNAME_ALIASES.get(raw, raw)
    u = users.get(uname) or users.get(uname.lower())
    if not isinstance(u, dict):
        return False
    w_roles = [str(r).strip().lower() for r in (u.get("workflow_roles") or [])]
    return "program_head" in w_roles or str(u.get("role") or "").strip().lower() == "program_head"


def default_clo_report_workflow(owner: str = "") -> Dict[str, Any]:
    is_ph = is_owner_program_head(owner) if owner else False
    return {
        "status": "draft",
        "cycle": 1,
        "is_owner_program_head": is_ph,
        "submitted_at": None,
        "approved_at": None,
        "approved_by": None,
        "approved_by_name": None,
        "submission_notes": "",
        "return_remarks": "",
        "signatures": [],
        "history": [],
    }


def get_clo_report_workflow(doc: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(doc, dict) or not doc:
        return default_clo_report_workflow()
    clo_wf = doc.get("clo_report_workflow")
    if not isinstance(clo_wf, dict) or not clo_wf.get("status"):
        owner = doc.get("owner", "")
        clo_wf = default_clo_report_workflow(owner)
        doc["clo_report_workflow"] = clo_wf
    owner = doc.get("owner", "")
    if owner:
        clo_wf["is_owner_program_head"] = is_owner_program_head(owner)
    clo_wf.setdefault("signatures", [])
    clo_wf.setdefault("history", [])
    return clo_wf


def status_label(status: str) -> str:
    return CLO_STATUS_LABELS.get(status, str(status or "draft").replace("_", " ").title())


def is_clo_report_locked(doc: Dict[str, Any]) -> bool:
    return get_clo_report_workflow(doc).get("status") in LOCKED_CLO_STATUSES


def is_clo_report_approved(doc: Dict[str, Any]) -> bool:
    return get_clo_report_workflow(doc).get("status") == "approved"


def current_clo_step(clo_wf: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    status = (clo_wf or {}).get("status", "draft")
    if status == "for_program_head":
        return {
            "key": "program_head",
            "label": "Program Head",
            "action_label": "Approve CLO Report",
        }
    if status == "for_associate_dean":
        return {
            "key": "associate_dean",
            "label": "Associate Dean",
            "action_label": "Approve CLO Report (Program Head Course)",
        }
    return None


def _is_staff_oversight_only(user: Dict[str, Any]) -> bool:
    role = str(user.get("role") or "").strip().lower()
    return role == "staff" or (bool(user.get("is_staff")) and not bool(user.get("can_access_faculty_tools", True)))


def submit_clo_report(
    doc: Dict[str, Any],
    user: Dict[str, Any],
    notes: str = "",
    signature_data: str = "",
) -> Dict[str, Any]:
    """Faculty / co-author / admin submits CLO Report for Program Head or Associate Dean review."""
    if not user:
        raise CLOReportWorkflowError("Authentication required to submit CLO Report.")
    if _is_staff_oversight_only(user):
        raise CLOReportWorkflowError("Staff oversight accounts cannot submit CLO Reports.")

    clo_wf = get_clo_report_workflow(doc)
    status = clo_wf.get("status", "draft")
    if status not in EDITABLE_CLO_STATUSES:
        raise CLOReportWorkflowError("CLO Report is already submitted or approved.")

    syl_wf = doc.get("workflow") or {}
    if syl_wf.get("status") != "approved":
        raise CLOReportWorkflowError("CLO Report cannot be submitted until the syllabus is approved.")

    username = user.get("username", "")
    u_canon = _canonical_username(username)
    is_admin = str(user.get("role") or "").strip().lower() == "admin"
    authors = _course_author_usernames(doc)

    if not is_admin and u_canon not in authors:
        raise CLOReportWorkflowError("Only the course owner, co-author, or administrator can submit this CLO Report.")

    owner = doc.get("owner", "")
    is_ph = is_owner_program_head(owner or username)
    clo_wf["is_owner_program_head"] = is_ph
    next_status = "for_associate_dean" if is_ph else "for_program_head"

    now_ts = _now()
    sig_data = signature_data or user.get("signature_data") or ""
    full_name = user.get("full_name") or username
    clean_notes = str(notes or "").strip()

    faculty_sig = {
        "step": "faculty_submission",
        "role_key": "faculty",
        "role": "Faculty in Charge",
        "username": username,
        "name": full_name,
        "position_title": user.get("position_title") or "Faculty in Charge",
        "decision": "submit",
        "remarks": clean_notes or "Submitted CLO Assessment Report for review.",
        "signed_at": now_ts,
        "signature_data": sig_data,
    }

    clo_wf["status"] = next_status
    clo_wf["submitted_at"] = now_ts
    clo_wf["approved_at"] = None
    clo_wf["approved_by"] = None
    clo_wf["approved_by_name"] = None
    clo_wf["submission_notes"] = clean_notes
    clo_wf["return_remarks"] = ""
    clo_wf["signatures"] = [faculty_sig]
    clo_wf.setdefault("history", []).append({
        "at": now_ts,
        "by": username,
        "name": full_name,
        "action": f"Submitted CLO Report (Next: {status_label(next_status)})",
        "notes": clean_notes,
    })

    return clo_wf


def user_can_review_clo_report(user: Optional[Dict[str, Any]], doc: Dict[str, Any]) -> bool:
    """Return True if the user is authorized to review the current CLO Report stage."""
    if not user or not isinstance(doc, dict):
        return False
    if _is_staff_oversight_only(user):
        return False

    clo_wf = get_clo_report_workflow(doc)
    status = clo_wf.get("status", "draft")
    if status not in {"for_program_head", "for_associate_dean"}:
        return False

    u_role = str(user.get("role") or "").strip().lower()
    if u_role == "admin":
        return True

    # Course owner cannot approve/review their own submission
    owner_canon = _canonical_username(doc.get("owner"))
    user_canon = _canonical_username(user.get("username"))
    if owner_canon and user_canon and owner_canon == user_canon:
        return False

    w_roles = {str(r).strip().lower() for r in (user.get("workflow_roles") or []) if str(r).strip()}
    if u_role:
        w_roles.add(u_role)

    if status == "for_program_head":
        if "program_head" not in w_roles:
            return False
        user_progs = set()
        for p in (user.get("program_codes") or []):
            p_str = str(p).strip().upper()
            if p_str:
                user_progs.add(p_str)
                if p_str != "*":
                    user_progs.add(_normalize_program_code(p_str))
        if "*" in user_progs:
            return True
        if not user_progs:
            return False
        course_progs = set(_extract_course_program_codes(doc))
        return bool(user_progs.intersection(course_progs))

    if status == "for_associate_dean":
        return ("associate_dean" in w_roles) or ("dean" in w_roles)

    return False


def review_clo_report(
    doc: Dict[str, Any],
    user: Dict[str, Any],
    decision: str,
    remarks: str = "",
    signature_data: str = "",
) -> Dict[str, Any]:
    """Approve or return a submitted CLO Report."""
    clo_wf = get_clo_report_workflow(doc)
    step = current_clo_step(clo_wf)
    if not step:
        raise CLOReportWorkflowError("This CLO Report is not awaiting review.")

    if not user_can_review_clo_report(user, doc):
        raise CLOReportWorkflowError(f"Only the authorized {step['label']} can review this CLO Report.")

    decision_clean = str(decision or "").strip().lower()
    now_ts = _now()
    username = user.get("username", "")
    full_name = user.get("full_name") or username
    title = user.get("position_title") or step["label"]
    clean_remarks = str(remarks or "").strip()

    if decision_clean == "return":
        if not clean_remarks:
            raise CLOReportWorkflowError("Please provide return remarks explaining what needs revision.")
        clo_wf["status"] = "returned"
        clo_wf["return_remarks"] = clean_remarks
        clo_wf.setdefault("history", []).append({
            "at": now_ts,
            "by": username,
            "name": full_name,
            "action": f"Returned CLO Report at {step['label']} review",
            "remarks": clean_remarks,
        })
        return clo_wf

    if decision_clean not in ("approve", "approved", "endorse"):
        raise CLOReportWorkflowError("Invalid decision. Use 'approve' or 'return'.")

    sig_data = signature_data or user.get("signature_data") or ""
    sig_entry = {
        "step": step["key"],
        "role_key": step["key"],
        "role": step["label"],
        "username": username,
        "name": full_name,
        "position_title": title,
        "decision": "approve",
        "remarks": clean_remarks,
        "signed_at": now_ts,
        "signature_data": sig_data,
    }
    clo_wf.setdefault("signatures", []).append(sig_entry)
    clo_wf["status"] = "approved"
    clo_wf["approved_at"] = now_ts
    clo_wf["approved_by"] = username
    clo_wf["approved_by_name"] = full_name
    clo_wf["return_remarks"] = ""
    clo_wf.setdefault("history", []).append({
        "at": now_ts,
        "by": username,
        "name": full_name,
        "action": f"Approved CLO Report as {step['label']}",
        "remarks": clean_remarks,
    })

    return clo_wf


def next_reviewers_for_clo_report(doc: Dict[str, Any]) -> List[str]:
    """Returns canonical reviewer usernames for the current CLO Report workflow stage."""
    clo_wf = get_clo_report_workflow(doc)
    status = clo_wf.get("status", "draft")
    if status not in {"for_program_head", "for_associate_dean"}:
        return []

    users = auth._load_users() or {}
    owner_canon = _canonical_username(doc.get("owner"))
    course_progs = set(_extract_course_program_codes(doc))

    if status == "for_program_head":
        matched: List[str] = []
        for uname, u in users.items():
            if not isinstance(u, dict):
                continue
            u_canon = _canonical_username(uname)
            if not u_canon or u_canon == owner_canon:
                continue
            u_role = str(u.get("role") or "").strip().lower()
            w_roles = {str(r).strip().lower() for r in (u.get("workflow_roles") or [])}
            if u_role:
                w_roles.add(u_role)
            if "program_head" not in w_roles:
                continue
            u_progs = set()
            for p in (u.get("program_codes") or []):
                p_str = str(p).strip().upper()
                if p_str:
                    u_progs.add(p_str)
                    if p_str != "*":
                        u_progs.add(_normalize_program_code(p_str))
            if "*" in u_progs or u_progs.intersection(course_progs):
                if u_canon not in matched:
                    matched.append(u_canon)
        return matched

    # status == "for_associate_dean": prefer associate_dean, fallback to dean if none exist
    assoc_deans: List[str] = []
    deans: List[str] = []
    for uname, u in users.items():
        if not isinstance(u, dict):
            continue
        u_canon = _canonical_username(uname)
        if not u_canon or u_canon == owner_canon:
            continue
        u_role = str(u.get("role") or "").strip().lower()
        w_roles = {str(r).strip().lower() for r in (u.get("workflow_roles") or [])}
        if u_role:
            w_roles.add(u_role)
        if "associate_dean" in w_roles and u_canon not in assoc_deans:
            assoc_deans.append(u_canon)
        elif "dean" in w_roles and u_canon not in deans:
            deans.append(u_canon)
    return assoc_deans or deans


def public_clo_report_workflow_view(doc: Dict[str, Any], user: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Return sanitized UI view of CLO Report workflow state and permissions."""
    clo_wf = get_clo_report_workflow(doc)
    status = clo_wf.get("status", "draft")
    step = current_clo_step(clo_wf)
    is_ph_owner = bool(clo_wf.get("is_owner_program_head"))
    target_reviewer_label = "Associate Dean" if (is_ph_owner or status == "for_associate_dean") else "Program Head"

    syl_approved = (doc.get("workflow") or {}).get("status") == "approved" if isinstance(doc, dict) else False
    can_submit = False
    can_review = False
    if user and isinstance(doc, dict):
        u_canon = _canonical_username(user.get("username"))
        is_admin = str(user.get("role") or "").strip().lower() == "admin"
        is_staff_only = _is_staff_oversight_only(user)
        authors = _course_author_usernames(doc)
        if not is_staff_only and (is_admin or u_canon in authors):
            can_submit = (status in EDITABLE_CLO_STATUSES) and syl_approved
        can_review = user_can_review_clo_report(user, doc)

    sanitized_sigs = []
    for s in (clo_wf.get("signatures") or []):
        if isinstance(s, dict):
            sanitized_sigs.append({
                "step": s.get("step", ""),
                "role_key": s.get("role_key", ""),
                "role": s.get("role", ""),
                "username": s.get("username", ""),
                "name": s.get("name", ""),
                "position_title": s.get("position_title", ""),
                "decision": s.get("decision", ""),
                "remarks": s.get("remarks", ""),
                "signed_at": s.get("signed_at"),
                "signature_data": s.get("signature_data", ""),
            })

    return {
        "status": status,
        "status_label": status_label(status),
        "target_reviewer_label": target_reviewer_label,
        "is_owner_program_head": is_ph_owner,
        "can_submit": can_submit,
        "can_review": can_review,
        "is_locked": status in LOCKED_CLO_STATUSES,
        "is_approved": status == "approved",
        "cycle": clo_wf.get("cycle", 1),
        "submitted_at": clo_wf.get("submitted_at"),
        "approved_at": clo_wf.get("approved_at"),
        "approved_by": clo_wf.get("approved_by"),
        "approved_by_name": clo_wf.get("approved_by_name"),
        "submission_notes": clo_wf.get("submission_notes", ""),
        "return_remarks": clo_wf.get("return_remarks", ""),
        "current_step": step,
        "history": list(clo_wf.get("history") or []),
        "signatures": sanitized_sigs,
    }
