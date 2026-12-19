"""
class_record_workflow.py
Sequential Sign-off & Grade Lock-in Workflow Engine for USeP OBE Class Records.

Signatory Sequences:
1. Ordinary Faculty Member:
   Faculty in Charge (Finalize & Submit)
   -> Program Head (Review & Endorse)
   -> College QA Head (Countersign)
   -> College Dean (Final Approval & Permanent Grade Lock)

2. Program Head:
   Faculty in Charge / Program Head (Finalize & Submit)
   -> Associate Dean (Review & Endorse instead of Program Head)
   -> College QA Head (Countersign)
   -> College Dean (Final Approval & Permanent Grade Lock)

Once finalized or in sign-off, grades and student scores are locked and cannot be edited.
"""

from typing import Dict, Any, List, Optional
import copy
import hashlib
import json
import auth
import time_utils

EDITABLE_CR_STATUSES = {"draft", "returned"}
IN_REVIEW_CR_STATUSES = {"for_program_head", "for_associate_dean", "for_qa_countersign", "for_dean_approval"}
LOCKED_CR_STATUSES = IN_REVIEW_CR_STATUSES | {"finalized"}

CR_STATUS_LABELS = {
    "draft": "Draft (Scores Editable)",
    "for_program_head": "Step 1: Awaiting Program Head Endorsement",
    "for_associate_dean": "Step 1: Awaiting Associate Dean Endorsement (Program Head Course)",
    "for_qa_countersign": "Step 2: Awaiting College QA Countersign",
    "for_dean_approval": "Step 3: Awaiting College Dean Final Approval",
    "finalized": "Official Final Grades Locked & Sealed 🔒",
    "returned": "Returned for Grade Revision ↩️",
}

MIN_RECEIPT_COMPLETION_PCT = 50.0

class ClassRecordWorkflowError(Exception):
    pass

class ClassRecordReceiptThresholdError(ClassRecordWorkflowError):
    def __init__(self, message: str, stats: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.stats = dict(stats or {})
        self.status_code = 422

def _now() -> str:
    return time_utils.now_iso()

def is_owner_program_head(owner_username: str) -> bool:
    """Check if the owner of the course holds the Program Head role."""
    users = auth._load_users()
    uname = auth.LEGACY_USERNAME_ALIASES.get(owner_username, owner_username)
    u = users.get(uname)
    if not u:
        return False
    w_roles = u.get("workflow_roles") or []
    return "program_head" in w_roles or u.get("role") == "program_head"

def default_class_record_workflow(owner: str = "") -> Dict[str, Any]:
    is_ph = is_owner_program_head(owner) if owner else False
    return {
        "status": "draft",
        "cycle": 1,
        "is_owner_program_head": is_ph,
        "is_locked": False,
        "is_pending": False,
        "resolved": False,
        "is_finalized": False,
        "submitted_at": None,
        "submitted_by": None,
        "submitted_by_name": None,
        "submitted_snapshot_hash": None,
        "finalized_at": None,
        "finalized_by": None,
        "finalized_by_name": None,
        "last_inspected_at": None,
        "finalized_inspected_at": None,
        "submission_notes": "",
        "return_remarks": "",
        "signatures": [],
        "history": [],
    }

def get_class_record_workflow(doc: Dict[str, Any]) -> Dict[str, Any]:
    if not doc:
        return default_class_record_workflow()
    cr_wf = doc.get("class_record_workflow")
    if not isinstance(cr_wf, dict) or not cr_wf.get("status"):
        owner = doc.get("owner", "")
        cr_wf = default_class_record_workflow(owner)
        doc["class_record_workflow"] = cr_wf
    # Ensure is_owner_program_head is synchronized
    owner = doc.get("owner", "")
    if owner:
        cr_wf["is_owner_program_head"] = is_owner_program_head(owner)
    return cr_wf

def status_label(status: str) -> str:
    return CR_STATUS_LABELS.get(status, status.replace("_", " ").title())

def is_class_record_in_review(doc: Dict[str, Any]) -> bool:
    cr_wf = get_class_record_workflow(doc)
    return cr_wf.get("status") in IN_REVIEW_CR_STATUSES

def is_class_record_locked(doc: Dict[str, Any]) -> bool:
    cr_wf = get_class_record_workflow(doc)
    return cr_wf.get("status") in LOCKED_CR_STATUSES

def is_class_record_finalized(doc: Dict[str, Any]) -> bool:
    cr_wf = get_class_record_workflow(doc)
    return cr_wf.get("status") == "finalized"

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

def compute_cr_snapshot_hash(doc: Dict[str, Any]) -> str:
    """Compute deterministic SHA-256 hash of students, scores, and assessment categories."""
    bp = doc.get("blueprint") if isinstance(doc, dict) else {}
    if not isinstance(bp, dict):
        bp = {}
    payload = {
        "categories": bp.get("categories") or [],
        "students": bp.get("students") or [],
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()

def current_cr_step(cr_wf: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    status = cr_wf.get("status", "draft")
    is_ph = bool(cr_wf.get("is_owner_program_head"))

    if status == "for_program_head":
        return {
            "key": "program_head",
            "label": "Program Head",
            "action_label": "Endorse Class Record",
            "step_num": 1,
            "total_steps": 3,
        }
    elif status == "for_associate_dean":
        return {
            "key": "associate_dean",
            "label": "Associate Dean",
            "action_label": "Endorse Class Record (for Program Head)",
            "step_num": 1,
            "total_steps": 3,
        }
    elif status == "for_qa_countersign":
        return {
            "key": "qa_head",
            "label": "College QA Head",
            "action_label": "Countersign Class Record",
            "step_num": 2,
            "total_steps": 3,
        }
    elif status == "for_dean_approval":
        return {
            "key": "dean",
            "label": "College Dean",
            "action_label": "Approve & Lock Final Grades",
            "step_num": 3,
            "total_steps": 3,
        }
    return None

def user_can_sign_class_record(user: Optional[Dict[str, Any]], doc: Dict[str, Any]) -> bool:
    """Determine if user is authorized to sign the current class record step."""
    if not user:
        return False
    # Staff accounts have oversight capability only
    if user.get("role") == "staff" or (user.get("is_staff") and not user.get("can_access_faculty_tools", True)):
        return False

    cr_wf = get_class_record_workflow(doc)
    step = current_cr_step(cr_wf)
    if not step:
        return False

    if user.get("role") == "admin":
        return True

    # Owner cannot endorse or sign their own institutional endorsement steps
    if doc.get("owner") == user.get("username"):
        return False

    w_roles = user.get("workflow_roles") or []
    step_key = step["key"]

    if step_key == "program_head":
        if "program_head" not in w_roles and user.get("role") != "program_head":
            return False
        # Scope program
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

    elif step_key == "associate_dean":
        return "associate_dean" in w_roles or "dean" in w_roles

    elif step_key == "qa_head":
        return "qa_head" in w_roles

    elif step_key == "dean":
        return "dean" in w_roles

    return False


def get_cr_reviewers_for_step(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Resolve authorized signatory user dicts for the current Class Record review step."""
    cr_wf = get_class_record_workflow(doc)
    step = current_cr_step(cr_wf)
    if not step:
        return []

    users = auth._load_users() or {}
    owner_canon = _canonical_username(doc.get("owner"))
    course_progs = set(_extract_course_program_codes(doc))
    step_key = step["key"]

    def _clean_user(uname: str, udict: Dict[str, Any]) -> Dict[str, Any]:
        fname = udict.get("full_name") or uname
        em = udict.get("email") or (auth.derive_email(uname, fname) if hasattr(auth, "derive_email") else "")
        return {
            "username": uname,
            "full_name": fname,
            "email": em,
            "role": udict.get("position_title") or udict.get("role", "faculty"),
        }

    reviewers: List[Dict[str, Any]] = []
    dean_fallbacks: List[Dict[str, Any]] = []
    seen = set()

    for uname, u in users.items():
        if not isinstance(u, dict):
            continue
        u_canon = _canonical_username(uname)
        if not u_canon or u_canon == owner_canon or u_canon in seen:
            continue
        u_role = str(u.get("role") or "").strip().lower()
        if u_role == "student":
            continue
        if u_role == "staff" or (u.get("is_staff") and not u.get("can_access_faculty_tools", True)):
            continue
        w_roles = {str(r).strip().lower() for r in (u.get("workflow_roles") or []) if str(r).strip()}
        all_roles = w_roles | ({u_role} if u_role else set())

        if step_key == "program_head":
            if "program_head" not in all_roles:
                continue
            user_progs = set()
            for p in (u.get("program_codes") or []):
                p_str = str(p).strip().upper()
                if p_str:
                    user_progs.add(p_str)
                    if p_str != "*":
                        user_progs.add(_normalize_program_code(p_str))
            if "*" in user_progs or user_progs.intersection(course_progs):
                seen.add(u_canon)
                reviewers.append(_clean_user(uname, u))
        elif step_key == "associate_dean":
            if "associate_dean" in all_roles:
                seen.add(u_canon)
                reviewers.append(_clean_user(uname, u))
            elif "dean" in all_roles:
                dean_fallbacks.append(_clean_user(uname, u))
        elif step_key == "qa_head":
            if "qa_head" in all_roles:
                seen.add(u_canon)
                reviewers.append(_clean_user(uname, u))
        elif step_key == "dean":
            if "dean" in all_roles:
                seen.add(u_canon)
                reviewers.append(_clean_user(uname, u))

    if step_key == "associate_dean" and not reviewers:
        return dean_fallbacks
    return reviewers


def get_assessment_acknowledgment_stats(doc: Dict[str, Any]) -> Dict[str, Any]:
    """
    Computes student Receipt of Scores & Paper completion metrics for Class Record finalization.
    Under university policy, at least 50% of students must acknowledge receipt of their graded
    assessments before faculty can finalize and submit the Class Record for institutional sign-off.
    """
    bp = doc.get("blueprint") or {}
    students = bp.get("students") or []
    categories = bp.get("categories") or []

    all_items: List[Dict[str, Any]] = []
    for cat in categories:
        if not isinstance(cat, dict):
            continue
        for it in cat.get("items") or []:
            if isinstance(it, dict) and it.get("item_id"):
                all_items.append(it)

    total_students = len(students)
    total_items = len(all_items)
    total_possible = total_students * total_items

    if total_students == 0 or total_items == 0:
        min_required = max(1, (total_students + 1) // 2) if total_students > 0 else 0
        pending_students = [
            s.get("name") or f"{s.get('last_name', '')}, {s.get('first_name', '')}".strip(", ") or s.get("student_id")
            for s in students
        ]
        return {
            "total_students": total_students,
            "total_items": total_items,
            "total_possible_acks": total_possible,
            "total_confirmed_acks": 0,
            "students_acknowledged": 0,
            "percentage": 0.0,
            "min_required": min_required,
            "min_threshold_pct": MIN_RECEIPT_COMPLETION_PCT,
            "additional_needed": min_required,
            "item_completion_percentage": 0.0,
            "meets_threshold": False,
            "pending_count": total_students,
            "pending_students": pending_students,
        }

    students_acknowledged = 0
    total_confirmed_acks = 0
    pending_students = []

    for st in students:
        acks = st.get("assessment_acknowledgments") or {}
        st_confirmed = 0
        for it in all_items:
            it_id = it.get("item_id")
            it_ack = acks.get(it_id) or {}
            if isinstance(it_ack, dict) and it_ack.get("acknowledged"):
                st_confirmed += 1
                total_confirmed_acks += 1

        if st_confirmed > 0:
            students_acknowledged += 1
        else:
            s_name = st.get("name") or f"{st.get('last_name', '')}, {st.get('first_name', '')}".strip(", ") or st.get("student_id")
            pending_students.append(s_name)

    pct = round((students_acknowledged / total_students * 100.0), 1)
    item_completion_pct = round((total_confirmed_acks / total_possible * 100.0), 1)
    min_required = max(1, (total_students + 1) // 2)
    additional_needed = max(0, min_required - students_acknowledged)
    meets_threshold = (total_confirmed_acks > 0) and ((students_acknowledged * 100) >= (total_students * 50))
    pending_count = total_students - students_acknowledged

    return {
        "total_students": total_students,
        "total_items": total_items,
        "total_possible_acks": total_possible,
        "total_confirmed_acks": total_confirmed_acks,
        "students_acknowledged": students_acknowledged,
        "percentage": pct,
        "min_required": min_required,
        "min_threshold_pct": MIN_RECEIPT_COMPLETION_PCT,
        "additional_needed": additional_needed,
        "item_completion_percentage": item_completion_pct,
        "meets_threshold": meets_threshold,
        "pending_count": pending_count,
        "pending_students": pending_students,
    }

def submit_class_record(doc: Dict[str, Any], user: Dict[str, Any], notes: str = "", signature_data: str = "") -> Dict[str, Any]:
    """Faculty in charge finalizes and submits class record for institutional sign-off."""
    cr_wf = get_class_record_workflow(doc)
    status = cr_wf.get("status", "draft")

    if status not in EDITABLE_CR_STATUSES:
        raise ClassRecordWorkflowError("Class record is already submitted or finalized.")

    syl_wf = doc.get("workflow") or {}
    if syl_wf.get("status") != "approved":
        raise ClassRecordWorkflowError("Class record cannot be submitted until the syllabus is approved through the official review chain.")

    owner = doc.get("owner", "")
    username = user.get("username", "")
    is_admin = (user.get("role") == "admin")

    if owner and owner != username and not is_admin:
        raise ClassRecordWorkflowError("Only the faculty owner can finalize and submit this class record.")

    # Validation: Ensure students and assessments exist
    bp = doc.get("blueprint") or {}
    meta = bp.get("metadata") or {}
    students = bp.get("students") or []
    if not students:
        raise ClassRecordWorkflowError("Cannot submit an empty class record. Please input student scores first.")

    # Validation: Receipt of Scores & Paper 50% minimum completion gating
    ack_stats = get_assessment_acknowledgment_stats(doc)
    if not ack_stats["meets_threshold"]:
        additional_needed = ack_stats["additional_needed"]
        receipt_word = "student receipt" if additional_needed == 1 else "student receipts"
        min_pct_label = int(MIN_RECEIPT_COMPLETION_PCT) if MIN_RECEIPT_COMPLETION_PCT.is_integer() else MIN_RECEIPT_COMPLETION_PCT
        if ack_stats["total_items"] == 0:
            raise ClassRecordReceiptThresholdError(
                f"Cannot finalize and submit class record: Receipt of Scores & Paper has not reached the "
                f"minimum {min_pct_label}% completion rate "
                f"({ack_stats['students_acknowledged']}/{ack_stats['total_students']} acknowledged, {ack_stats['percentage']}%). "
                f"No assessment items are available for student receipt acknowledgment yet; "
                f"{additional_needed} more {receipt_word} required (minimum {ack_stats['min_required']} students) to reach {min_pct_label}%.",
                stats=ack_stats,
            )
        pending_desc = ", ".join(str(p) for p in ack_stats["pending_students"][:3] if p)
        if len(ack_stats["pending_students"]) > 3:
            pending_desc += f" and {len(ack_stats['pending_students']) - 3} more"
        pending_clause = f"; {ack_stats['pending_count']} pending: {pending_desc}" if pending_desc else ""
        raise ClassRecordReceiptThresholdError(
            f"Cannot finalize and submit class record: Receipt of Scores & Paper has not reached the "
            f"minimum {min_pct_label}% completion rate "
            f"({ack_stats['students_acknowledged']}/{ack_stats['total_students']} acknowledged, {ack_stats['percentage']}%). "
            f"{additional_needed} more {receipt_word} needed (minimum {ack_stats['min_required']} students) to reach {min_pct_label}%"
            f"{pending_clause}.",
            stats=ack_stats,
        )

    now_ts = _now()
    sig_data = signature_data or user.get("signature_data") or ""
    if not sig_data:
        raise ClassRecordWorkflowError("Please upload or draw your e-signature first to finalize this class record.")

    is_ph = is_owner_program_head(owner or username)
    cr_wf["is_owner_program_head"] = is_ph
    next_status = "for_associate_dean" if is_ph else "for_program_head"

    full_name = user.get("full_name") or username
    faculty_sig = {
        "step": "faculty_submission",
        "role_key": "faculty",
        "role": "Faculty in Charge",
        "username": username,
        "name": full_name,
        "position_title": user.get("position_title") or "Faculty in Charge",
        "decision": "submit",
        "remarks": notes or "Finalized student scores and grades submitted for sign-off.",
        "signed_at": now_ts,
        "signature_data": sig_data,
    }

    cr_wf["status"] = next_status
    cr_wf["submitted_at"] = now_ts
    cr_wf["submitted_by"] = username
    cr_wf["submitted_by_name"] = full_name
    cr_wf["is_locked"] = True
    cr_wf["is_pending"] = True
    cr_wf["resolved"] = False
    cr_wf["is_finalized"] = False
    cr_wf["finalized_at"] = None
    cr_wf["finalized_by"] = None
    cr_wf["finalized_by_name"] = None
    cr_wf["finalized_inspected_at"] = None
    cr_wf["submitted_snapshot_hash"] = compute_cr_snapshot_hash(doc)
    cr_wf["submission_notes"] = notes
    cr_wf["return_remarks"] = ""
    cr_wf["signatures"] = [faculty_sig]
    cr_wf.setdefault("history", []).append({
        "at": now_ts,
        "by": username,
        "name": full_name,
        "action": f"Submitted class record (Next: {status_label(next_status)})",
        "notes": notes,
    })

    return cr_wf

def sign_class_record(
    doc: Dict[str, Any],
    user: Dict[str, Any],
    decision: str,
    remarks: str = "",
    signature_data: str = "",
    inspection_confirmed: bool = False,
    inspected_at: Optional[str] = None,
    require_inspection: bool = True,
) -> Dict[str, Any]:
    """Sign an institutional review step for a class record."""
    cr_wf = get_class_record_workflow(doc)
    step = current_cr_step(cr_wf)
    if not step:
        raise ClassRecordWorkflowError("This class record is not awaiting any signature.")

    if not user_can_sign_class_record(user, doc):
        raise ClassRecordWorkflowError(f"Only the authorized {step['label']} can act on this step.")

    decision_clean = str(decision or "").strip().lower()
    now_ts = _now()
    username = user.get("username", "")
    full_name = user.get("full_name") or username
    title = user.get("position_title") or step["label"]

    if decision_clean == "return":
        if not remarks.strip():
            raise ClassRecordWorkflowError("Please provide return remarks explaining what needs revision.")
        cr_wf["status"] = "returned"
        cr_wf["is_locked"] = False
        cr_wf["is_pending"] = False
        cr_wf["resolved"] = False
        cr_wf["is_finalized"] = False
        cr_wf["return_remarks"] = remarks.strip()
        cr_wf.setdefault("history", []).append({
            "at": now_ts,
            "by": username,
            "name": full_name,
            "action": f"Returned class record at step {step['label']}",
            "remarks": remarks.strip(),
        })
        return cr_wf

    # Approval / Endorsement requires mandatory inspection confirmation
    if require_inspection and not inspection_confirmed:
        raise ClassRecordWorkflowError(
            "Direct signing is blocked. You must inspect and acknowledge the Class Record and accompanying reports before confirming approval."
        )

    sig_data = signature_data or user.get("signature_data") or ""
    if not sig_data:
        raise ClassRecordWorkflowError(f"Please provide your electronic signature to endorse as {step['label']}.")

    eff_inspected_at = (str(inspected_at).strip() if inspected_at else "") or now_ts

    sig_entry = {
        "step": step["key"],
        "role_key": step["key"],
        "role": step["label"],
        "username": username,
        "name": full_name,
        "position_title": title,
        "decision": "approve",
        "remarks": remarks.strip(),
        "signed_at": now_ts,
        "inspected_at": eff_inspected_at,
        "inspection_confirmed": True,
        "signature_data": sig_data,
    }
    cr_wf.setdefault("signatures", []).append(sig_entry)
    cr_wf["last_inspected_at"] = eff_inspected_at

    # Advance workflow
    if step["key"] in {"program_head", "associate_dean"}:
        next_status = "for_qa_countersign"
        cr_wf["is_finalized"] = False
        cr_wf["is_locked"] = True
        cr_wf["is_pending"] = True
        cr_wf["resolved"] = False
    elif step["key"] == "qa_head":
        next_status = "for_dean_approval"
        cr_wf["is_finalized"] = False
        cr_wf["is_locked"] = True
        cr_wf["is_pending"] = True
        cr_wf["resolved"] = False
    elif step["key"] == "dean":
        next_status = "finalized"
        cr_wf["is_finalized"] = True
        cr_wf["is_locked"] = True
        cr_wf["is_pending"] = False
        cr_wf["resolved"] = True
        cr_wf["finalized_at"] = now_ts
        cr_wf["finalized_by"] = username
        cr_wf["finalized_by_name"] = full_name
        cr_wf["finalized_inspected_at"] = eff_inspected_at
    else:
        next_status = "draft"
        cr_wf["is_finalized"] = False
        cr_wf["is_locked"] = False
        cr_wf["is_pending"] = False
        cr_wf["resolved"] = False

    cr_wf["status"] = next_status
    cr_wf.setdefault("history", []).append({
        "at": now_ts,
        "by": username,
        "name": full_name,
        "action": f"Signed and endorsed as {step['label']} -> {status_label(next_status)}",
        "remarks": remarks.strip(),
        "inspected_at": eff_inspected_at,
    })

    return cr_wf

def request_class_record_revision(doc: Dict[str, Any], user: Dict[str, Any], reason: str = "") -> Dict[str, Any]:
    """Request unlocking a finalized class record for grade adjustments (requires owner or admin)."""
    cr_wf = get_class_record_workflow(doc)
    if cr_wf.get("status") != "finalized":
        raise ClassRecordWorkflowError("Only finalized class records can be requested for grade revision.")

    owner = doc.get("owner", "")
    username = user.get("username", "")
    is_admin = (user.get("role") == "admin")

    if owner and owner != username and not is_admin:
        raise ClassRecordWorkflowError("Only the faculty owner or administrator can request a grade revision.")

    if not reason.strip():
        raise ClassRecordWorkflowError("Please specify a valid official reason for the grade revision.")

    now_ts = _now()
    cr_wf["status"] = "draft"
    cr_wf["cycle"] = int(cr_wf.get("cycle", 1)) + 1
    cr_wf["is_finalized"] = False
    cr_wf["is_locked"] = False
    cr_wf["is_pending"] = False
    cr_wf["resolved"] = False
    cr_wf["finalized_at"] = None
    cr_wf["finalized_by"] = None
    cr_wf["finalized_by_name"] = None
    cr_wf["finalized_inspected_at"] = None
    cr_wf["signatures"] = []
    cr_wf["return_remarks"] = f"Grade revision unlocked (Cycle {cr_wf['cycle']}): {reason.strip()}"
    cr_wf.setdefault("history", []).append({
        "at": now_ts,
        "by": username,
        "name": user.get("full_name") or username,
        "action": f"Grade revision requested and unlocked (Cycle {cr_wf['cycle']})",
        "reason": reason.strip(),
    })
    return cr_wf

def _build_signatory_slots(doc: Dict[str, Any], cr_wf: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    Build ordered signatory stage slots for the Class Record inspection UI.
    Strictly keeps signature_data='', signed=False, signed_at='' for any unapproved stage.
    """
    status = cr_wf.get("status", "draft")
    is_ph = bool(cr_wf.get("is_owner_program_head"))
    bp = doc.get("blueprint") if isinstance(doc, dict) and isinstance(doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}

    endorser_key = "associate_dean" if is_ph else "program_head"
    endorser_label = "Associate Dean" if is_ph else "Program Head"

    stages = [
        {
            "key": "faculty",
            "step": "faculty_submission",
            "label": "Faculty in Charge",
            "printed_name": str(meta.get("faculty_name") or doc.get("faculty_name") or cr_wf.get("submitted_by_name") or "").strip(),
            "match_keys": {"faculty", "faculty_submission"},
        },
        {
            "key": endorser_key,
            "step": endorser_key,
            "label": endorser_label,
            "printed_name": "" if is_ph else str(meta.get("program_head") or doc.get("program_head") or "").strip(),
            "match_keys": {"program_head", "associate_dean"},
        },
        {
            "key": "qa_head",
            "step": "qa_head",
            "label": "College QA Head",
            "printed_name": "",
            "match_keys": {"qa_head"},
        },
        {
            "key": "dean",
            "step": "dean",
            "label": "College Dean",
            "printed_name": str(meta.get("dean_name") or doc.get("dean_name") or "Engr. Joie D. Cataytay, Ph.D.").strip(),
            "match_keys": {"dean"},
        },
    ]

    sigs_active = status in IN_REVIEW_CR_STATUSES or status == "finalized"
    raw_sigs = (cr_wf.get("signatures") or []) if sigs_active else []

    slots: List[Dict[str, Any]] = []
    for stg in stages:
        matched: Optional[Dict[str, Any]] = None
        for s in raw_sigs:
            if not isinstance(s, dict):
                continue
            r_k = str(s.get("role_key") or "").strip().lower()
            s_k = str(s.get("step") or "").strip().lower()
            if r_k in stg["match_keys"] or s_k in stg["match_keys"]:
                matched = s
                break

        is_signed = bool(matched and matched.get("signed_at"))
        signed_at = str(matched.get("signed_at") or "") if is_signed else ""
        slots.append({
            "key": stg["key"],
            "step": stg["step"],
            "role_key": stg["key"],
            "label": stg["label"],
            "printed_name": stg["printed_name"],
            "signed": is_signed,
            "status": "Signed" if is_signed else "Pending Confirmation",
            "name": str(matched.get("name") or "") if is_signed else "",
            "username": str(matched.get("username") or "") if is_signed else "",
            "position_title": str(matched.get("position_title") or stg["label"]) if is_signed else stg["label"],
            "signed_at": signed_at,
            "signed_at_display": time_utils.format_pst(signed_at) if signed_at else "",
            "signature_data": str(matched.get("signature_data") or "") if is_signed else "",
            "remarks": str(matched.get("remarks") or "") if is_signed else "",
            "inspected_at": str(matched.get("inspected_at") or "") if is_signed else "",
            "inspection_confirmed": bool(matched.get("inspection_confirmed")) if is_signed else False,
        })
    return slots

def public_cr_view(doc: Dict[str, Any], user: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Return clean public view of class record workflow state with action permissions."""
    cr_wf = get_class_record_workflow(doc)
    status = cr_wf.get("status", "draft")
    step = current_cr_step(cr_wf)
    owner = doc.get("owner", "")
    username = user.get("username") if user else ""
    is_owner = (owner == username)
    is_admin = bool(user and user.get("role") == "admin")

    ack_stats = get_assessment_acknowledgment_stats(doc)
    is_ack_threshold_met = bool(ack_stats.get("meets_threshold"))

    can_submit = (is_owner or is_admin) and (status in EDITABLE_CR_STATUSES) and is_ack_threshold_met
    can_sign = user_can_sign_class_record(user, doc) if user else False
    can_request_revision = (is_owner or is_admin) and (status == "finalized")

    in_review = status in IN_REVIEW_CR_STATUSES
    is_finalized = status == "finalized"
    is_pending = bool(cr_wf.get("is_pending")) if in_review else False
    if in_review and cr_wf.get("is_pending") is None:
        is_pending = True
    resolved = bool(cr_wf.get("resolved")) if is_finalized else False
    if is_finalized and cr_wf.get("resolved") is None:
        resolved = True

    return {
        "assessment_ack_stats": ack_stats,
        "is_ack_threshold_met": is_ack_threshold_met,
        "status": status,
        "status_label": status_label(status),
        "in_review": in_review,
        "is_locked": status in LOCKED_CR_STATUSES,
        "is_pending": is_pending,
        "resolved": resolved,
        "is_finalized": is_finalized,
        "cycle": cr_wf.get("cycle", 1),
        "is_owner_program_head": bool(cr_wf.get("is_owner_program_head")),
        "submitted_at": cr_wf.get("submitted_at"),
        "submitted_at_display": time_utils.format_pst(cr_wf["submitted_at"]) if cr_wf.get("submitted_at") else "",
        "submitted_by": cr_wf.get("submitted_by"),
        "submitted_by_name": cr_wf.get("submitted_by_name"),
        "submitted_snapshot_hash": cr_wf.get("submitted_snapshot_hash"),
        "finalized_at": cr_wf.get("finalized_at"),
        "finalized_at_display": time_utils.format_pst(cr_wf["finalized_at"]) if cr_wf.get("finalized_at") else "",
        "finalized_by": cr_wf.get("finalized_by"),
        "finalized_by_name": cr_wf.get("finalized_by_name"),
        "last_inspected_at": cr_wf.get("last_inspected_at"),
        "finalized_inspected_at": cr_wf.get("finalized_inspected_at"),
        "submission_notes": cr_wf.get("submission_notes", ""),
        "return_remarks": cr_wf.get("return_remarks", ""),
        "signatures": cr_wf.get("signatures", []),
        "signatory_slots": _build_signatory_slots(doc, cr_wf),
        "history": cr_wf.get("history", []),
        "current_step": step,
        "current_step_label": step["label"] if step else ("Official Final Grades Locked" if is_finalized else "Draft"),
        "can_submit": can_submit,
        "can_sign": can_sign,
        "can_request_revision": can_request_revision,
    }


def build_class_record_inspection_packet(doc: Dict[str, Any], user: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Strictly non-mutating builder returning the 5-section bundled Class Record
    inspection packet for mandatory signatory preview before signing.
    """
    import assessment_uploads_engine
    import attendance_engine
    import cdio_iga_engine
    import clo_narrative_engine
    import clo_report_workflow
    import courses_store
    import db_persistence
    import grade_analytics_engine
    import models

    doc_copy = copy.deepcopy(doc if isinstance(doc, dict) else {})
    cid = str(doc_copy.get("id") or doc_copy.get("course_id") or "").strip()

    try:
        courses_store._sync_student_afg_fields(doc_copy)
    except Exception:
        pass

    bp = doc_copy.get("blueprint") if isinstance(doc_copy.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    categories = bp.get("categories") if isinstance(bp.get("categories"), list) else []
    raw_students = bp.get("students") if isinstance(bp.get("students"), list) else []

    course_code = str(doc_copy.get("course_code") or meta.get("course_code") or "").strip()
    course_title = str(doc_copy.get("course_title") or meta.get("course_title") or "").strip()
    section = str(doc_copy.get("section") or meta.get("section") or "").strip()
    semester_ay = str(doc_copy.get("semester_ay") or meta.get("semester_ay") or "").strip()
    program_code = str(doc_copy.get("program_code") or meta.get("program_code") or doc_copy.get("program") or "").strip()

    # 1. Consolidated Class Record
    passing_pct = float(meta.get("passing_percentage") or 75.0)
    ttable = models.build_transmutation_table(passing_pct)
    student_rows: List[Dict[str, Any]] = []
    for st in raw_students:
        if not isinstance(st, dict):
            continue
        computed = models.compute_student_afg_fields(st, categories, meta, ttable=ttable)
        outcome_cat = computed.get("outcome_category")
        remark_lbl = (
            "Passed" if outcome_cat == "passed"
            else ("Failed" if outcome_cat == "failed"
                  else ("Incomplete" if outcome_cat == "incomplete" else "Dropped"))
        )
        full_name = (
            str(st.get("name") or "").strip()
            or ", ".join(x for x in (str(st.get("last_name") or "").strip(), str(st.get("first_name") or "").strip()) if x)
            or str(st.get("student_id") or "")
        )
        student_rows.append({
            "student_id": str(st.get("student_id") or "").strip(),
            "name": full_name,
            "first_name": str(st.get("first_name") or "").strip(),
            "last_name": str(st.get("last_name") or "").strip(),
            "scores": copy.deepcopy(st.get("scores") or {}),
            "clo_scores": copy.deepcopy(st.get("clo_scores") or {}),
            "midterm_grade": computed.get("midterm_grade"),
            "final_grade": computed.get("finals_grade"),
            "finals_grade": computed.get("finals_grade"),
            "afg": computed.get("afg"),
            "afg_rounded": computed.get("afg_rounded"),
            "transmuted_grade": computed.get("transmuted_grade"),
            "grade_status": computed.get("grade_status", ""),
            "outcome_category": outcome_cat,
            "remarks": str(st.get("remarks") or remark_lbl),
        })

    ga = grade_analytics_engine.summarize_course_grade_outcomes(doc_copy)
    total_n = int(ga.get("total_students", len(student_rows)))
    passed_obj = ga.get("passed") or {"count": 0, "pct": 0.0}
    failed_obj = ga.get("failed") or {"count": 0, "pct": 0.0}
    dropped_obj = ga.get("dropped") or {"count": 0, "pct": 0.0}
    inc_obj = ga.get("incomplete") or {"count": 0, "pct": 0.0}
    grade_outcomes_summary = {
        "total": total_n,
        "total_students": total_n,
        "passed": int(passed_obj.get("count", 0)),
        "failed": int(failed_obj.get("count", 0)),
        "dropped": int(dropped_obj.get("count", 0)),
        "incomplete": int(inc_obj.get("count", 0)),
        "passed_pct": float(passed_obj.get("pct", 0.0)),
        "failed_pct": float(failed_obj.get("pct", 0.0)),
        "dropped_pct": float(dropped_obj.get("pct", 0.0)),
        "incomplete_pct": float(inc_obj.get("pct", 0.0)),
        "percentages": {
            "passed": float(passed_obj.get("pct", 0.0)),
            "failed": float(failed_obj.get("pct", 0.0)),
            "dropped": float(dropped_obj.get("pct", 0.0)),
            "incomplete": float(inc_obj.get("pct", 0.0)),
        },
    }

    dist_list = ga.get("distribution") or []
    transmuted_breakdown: Dict[str, Dict[str, Any]] = {}
    for entry in dist_list:
        if isinstance(entry, dict) and entry.get("bracket"):
            b = str(entry["bracket"])
            transmuted_breakdown[b] = {
                "bracket": b,
                "count": int(entry.get("count", 0)),
                "pct": float(entry.get("pct", 0.0)),
                "group": entry.get("group", ""),
            }

    cr_metadata = {
        "course_id": cid,
        "course_code": course_code,
        "course_title": course_title,
        "section": section,
        "semester_ay": semester_ay,
        "program_code": program_code,
        "program_name": str(meta.get("program_name") or doc_copy.get("program_name") or "").strip(),
        "faculty_name": str(meta.get("faculty_name") or doc_copy.get("faculty_name") or "").strip(),
        "faculty_rank": str(meta.get("faculty_rank") or doc_copy.get("faculty_rank") or "").strip(),
        "program_head": str(meta.get("program_head") or doc_copy.get("program_head") or "").strip(),
        "dean_name": str(meta.get("dean_name") or doc_copy.get("dean_name") or "").strip(),
        "schedule": str(meta.get("schedule") or doc_copy.get("schedule") or "").strip(),
        "room": str(meta.get("room") or doc_copy.get("room") or "").strip(),
        "passing_percentage": passing_pct,
        "grading_system_type": str(meta.get("grading_system_type") or "two_term"),
    }

    class_record_section = {
        "metadata": cr_metadata,
        "course_outcomes": copy.deepcopy(bp.get("course_outcomes") or []),
        "categories": copy.deepcopy(categories),
        "students": student_rows,
        "grade_outcomes_summary": grade_outcomes_summary,
        "transmuted_breakdown": transmuted_breakdown,
        "transmuted_distribution": dist_list,
    }

    # 2. CLO Report (signature strictly blank if unapproved)
    try:
        clo_metrics, sa_rows, overall_weighted = clo_narrative_engine.compute_clo_metrics(doc_copy)
    except Exception:
        clo_metrics, sa_rows, overall_weighted = [], [], {}

    clo_rep = bp.get("clo_report") if isinstance(bp.get("clo_report"), dict) else {}
    clo_wf_view = clo_report_workflow.public_clo_report_workflow_view(doc_copy, user)
    program_head_approved = bool(clo_wf_view.get("is_approved") or clo_wf_view.get("status") == "approved")
    if not program_head_approved:
        clo_wf_view["approved_at"] = None
        clo_wf_view["approved_by"] = None
        clo_wf_view["approved_by_name"] = None
        clo_wf_view["signatures"] = [
            s for s in (clo_wf_view.get("signatures") or [])
            if isinstance(s, dict) and (s.get("role_key") == "faculty" or s.get("step") == "faculty_submission")
        ]

    clo_report_section = {
        "clo_metrics": clo_metrics,
        "sa_rows": sa_rows,
        "overall_weighted": overall_weighted,
        "remarks_by_clo": copy.deepcopy(clo_rep.get("remarks_by_clo") or {}),
        "actions_needed_by_clo": copy.deepcopy(clo_rep.get("actions_needed_by_clo") or {}),
        "action_taken_by_clo": copy.deepcopy(clo_rep.get("action_taken_by_clo") or {}),
        "general_remarks": str(clo_rep.get("general_remarks") or ""),
        "clo_report_workflow": clo_wf_view,
        "program_head_approved": program_head_approved,
    }

    # 3. CDIO & IGA Report
    try:
        cdio_iga_section = cdio_iga_engine.compute_course_cdio_iga_report(doc_copy)
    except Exception:
        cdio_iga_section = {
            "course_id": cid,
            "course_code": course_code,
            "iga_summary": [],
            "cdio_summary": [],
            "clo_rows": [],
        }

    # 4. CQI Plan
    plan_row = None
    try:
        get_cqi_fn = getattr(db_persistence, "get_cqi_plan_for_course", None) or getattr(db_persistence, "get_cqi_plan_db", None)
        if callable(get_cqi_fn) and cid:
            plan_row = get_cqi_fn(cid)
    except Exception:
        plan_row = None

    bp_cqi = bp.get("cqi_plan") if isinstance(bp.get("cqi_plan"), dict) else {}
    raw_ks = str((plan_row or {}).get("key_strengths") or bp_cqi.get("key_strengths") or "").strip()
    raw_ai = str((plan_row or {}).get("areas_for_improvement") or bp_cqi.get("areas_for_improvement") or "").strip()
    raw_ap = str((plan_row or {}).get("action_plan") or bp_cqi.get("action_plan") or "").strip()
    raw_cqi_status = str((plan_row or {}).get("status") or bp_cqi.get("status") or "").strip().lower()

    has_custom_bp_cqi = (
        (bool(raw_ks) and raw_ks != models.CQIPlan.key_strengths.strip())
        or (bool(raw_ai) and raw_ai != models.CQIPlan.areas_for_improvement.strip())
        or (bool(raw_ap) and raw_ap != models.CQIPlan.action_plan.strip())
    )
    is_cqi_prepared = bool(plan_row and raw_cqi_status not in ("", "not_prepared")) or (
        bool(raw_cqi_status) and raw_cqi_status != "not_prepared"
    ) or has_custom_bp_cqi

    ks = raw_ks if is_cqi_prepared else ""
    ai = raw_ai if is_cqi_prepared else ""
    ap = raw_ap if is_cqi_prepared else ""
    cqi_status = raw_cqi_status if (is_cqi_prepared and raw_cqi_status) else ("draft" if is_cqi_prepared else "not_prepared")
    cqi_status_labels = {
        "not_prepared": "Pending / Not Yet Prepared",
        "draft": "Draft (Not Yet Submitted)",
        "submitted": "Submitted for Review",
        "for_program_head": "Awaiting Program Head Review",
        "approved": "Approved",
        "approved_scheduled": "Approved & Scheduled",
        "verified": "Verified",
        "returned": "Returned for Revision",
    }
    cqi_status_label = (
        cqi_status_labels.get(cqi_status, cqi_status.replace("_", " ").title())
        if is_cqi_prepared
        else "Pending / Not Yet Prepared"
    )
    raw_eval_date = str(
        (plan_row or {}).get("submitted_at")
        or (plan_row or {}).get("updated_at")
        or (bp_cqi.get("date_of_evaluation") if is_cqi_prepared else "")
        or ""
    ).strip()
    cqi_eval_date = time_utils.format_pst(raw_eval_date) if (is_cqi_prepared and raw_eval_date) else "Pending / Not Yet Prepared"

    cqi_plan_section = {
        "is_prepared": is_cqi_prepared,
        "status": cqi_status,
        "status_label": cqi_status_label,
        "key_strengths": ks,
        "areas_for_improvement": ai,
        "action_plan": ap,
        "date_of_evaluation": cqi_eval_date,
        "revisit_date": str((plan_row or {}).get("revisit_date") or bp_cqi.get("revisit_date") or "").strip(),
        "revisit_term": str((plan_row or {}).get("revisit_term") or bp_cqi.get("revisit_term") or "").strip(),
        "revisit_status": str((plan_row or {}).get("revisit_status") or bp_cqi.get("revisit_status") or "").strip(),
    }

    # 5. Supporting Evidence (Attendance + Assessment Uploads)
    try:
        sessions = db_persistence.list_attendance_sessions_db(cid) if cid else []
        attendance_summary = attendance_engine.build_course_attendance_summary(doc_copy, sessions)
    except Exception:
        attendance_summary = {
            "course_id": cid,
            "kpis": {
                "enrolled_students": len(student_rows),
                "conducted_sessions": 0,
                "active_sessions": 0,
                "make_up_classes": 0,
                "no_class_days": 0,
                "average_attendance_pct": 0.0,
            },
            "sessions": [],
            "roster": [],
        }

    try:
        uploads_payload = assessment_uploads_engine.build_assessment_uploads_payload(doc_copy)
    except Exception:
        uploads_payload = {
            "course_id": cid,
            "slots": [],
            "groups": [],
            "unlinked_uploads": [],
            "stats": {
                "total_slots": 0,
                "uploaded_slots": 0,
                "pending_slots": 0,
                "completion_pct": 0.0,
                "total_files": 0,
                "unlinked_files": 0,
            },
        }

    def _annotate_upload_urls(file_list: List[Dict[str, Any]]) -> None:
        for f_rec in file_list:
            if not isinstance(f_rec, dict):
                continue
            uid = str(f_rec.get("upload_id") or f_rec.get("id") or "").strip()
            if uid and cid:
                file_url = f"/api/courses/{cid}/assessment-uploads/{uid}/file"
                f_rec.setdefault("file_url", file_url)
                if not f_rec.get("download_url"):
                    f_rec["download_url"] = file_url

    for sl in (uploads_payload.get("slots") or []):
        if isinstance(sl, dict) and isinstance(sl.get("files"), list):
            _annotate_upload_urls(sl["files"])
    if isinstance(uploads_payload.get("unlinked_uploads"), list):
        _annotate_upload_urls(uploads_payload["unlinked_uploads"])

    u_stats = uploads_payload.get("stats") or {}
    uploads_payload["missing_slots_count"] = int(u_stats.get("pending_slots", 0))
    uploads_payload["is_complete"] = (int(u_stats.get("pending_slots", 0)) == 0)

    supporting_evidence_section = {
        "attendance": attendance_summary,
        "assessment_uploads": uploads_payload,
    }

    cr_view = public_cr_view(doc_copy, user)
    return {
        "success": True,
        "course_id": cid,
        "course_code": course_code,
        "course_title": course_title,
        "section": section,
        "semester_ay": semester_ay,
        "program_code": program_code,
        "class_record": class_record_section,
        "clo_report": clo_report_section,
        "cdio_iga_report": cdio_iga_section,
        "cqi_plan": cqi_plan_section,
        "supporting_evidence": supporting_evidence_section,
        "class_record_workflow": cr_view,
        "signatory_slots": cr_view.get("signatory_slots", []),
        "can_sign": bool(cr_view.get("can_sign")),
        "inspected_at_server": _now(),
    }

def extract_program_code(c: Dict[str, Any]) -> str:
    prog = c.get("program_code")
    if not prog and "doc_raw" in c and isinstance(c["doc_raw"], dict):
        meta = (c["doc_raw"].get("blueprint") or {}).get("metadata") or {}
        prog = meta.get("program_code")
    if not prog:
        cc = str(c.get("course_code", "")).strip()
        parts = cc.split()
        if parts and parts[0].isalpha():
            prog = parts[0].upper()
    return (prog or "EE").upper()

def compute_institutional_analytics(all_courses: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute cross-college completion metrics, compliance percentages, and signatory queue bottlenecks."""
    total = len(all_courses)
    syl_approved = 0
    syl_ongoing = 0
    cr_finalized = 0
    cr_in_signoff = 0

    bottlenecks = {
        "committee_members": 0,
        "committee_chair": 0,
        "program_head": 0,
        "associate_dean": 0,
        "qa_head": 0,
        "dean": 0,
    }
    overdue_bottlenecks = {
        "committee_members": 0,
        "committee_chair": 0,
        "program_head": 0,
        "associate_dean": 0,
        "qa_head": 0,
        "dean": 0,
    }
    overdue_items = []

    programs_map: Dict[str, Dict[str, Any]] = {}

    for c in all_courses:
        p_code = extract_program_code(c)
        if p_code not in programs_map:
            programs_map[p_code] = {
                "code": p_code,
                "courses_count": 0,
                "syllabi_approved": 0,
                "syllabi_pending": 0,
                "cr_finalized": 0,
                "cr_pending": 0,
                "compliance_pct": 0.0,
            }
        p_entry = programs_map[p_code]
        p_entry["courses_count"] += 1

        # Syllabus workflow
        wf = c.get("workflow") or {}
        s_st = wf.get("status", "draft")
        if s_st == "approved":
            syl_approved += 1
            p_entry["syllabi_approved"] += 1
        elif s_st in {"for_committee_review", "for_committee_chair", "for_program_head", "for_qa_countersign", "for_dean_approval"}:
            syl_ongoing += 1
            p_entry["syllabi_pending"] += 1
            import syllabus_workflow
            doc_raw = c.get("doc_raw") or c
            q_age = syllabus_workflow.get_queue_age(doc_raw)
            days = q_age.get("days_in_queue", 0.0)
            is_overdue = q_age.get("is_overdue", False)

            step_role = None
            if s_st == "for_committee_review":
                bottlenecks["committee_members"] += 1
                step_role = "committee_members"
            elif s_st == "for_committee_chair":
                bottlenecks["committee_chair"] += 1
                step_role = "committee_chair"
            elif s_st in ("for_program_head", "revision_for_program_head"):
                bottlenecks["program_head"] += 1
                step_role = "program_head"
            elif s_st == "revision_for_associate_dean":
                bottlenecks["associate_dean"] += 1
                step_role = "associate_dean"
            elif s_st == "for_qa_countersign":
                bottlenecks["qa_head"] += 1
                step_role = "qa_head"
            elif s_st in ("for_dean_approval", "revision_for_dean"):
                bottlenecks["dean"] += 1
                step_role = "dean"

            if is_overdue and step_role:
                overdue_bottlenecks[step_role] += 1
                overdue_items.append({
                    "id": c.get("id"),
                    "course_code": c.get("course_code"),
                    "course_title": c.get("course_title"),
                    "owner": c.get("owner"),
                    "program": p_code,
                    "stage": s_st,
                    "step_role": step_role,
                    "days_in_queue": days,
                })

        # Class record workflow
        cr_wf = c.get("class_record_workflow") or {}
        c_st = cr_wf.get("status", "draft")
        if c_st == "finalized":
            cr_finalized += 1
            p_entry["cr_finalized"] += 1
        elif c_st in {"for_program_head", "for_associate_dean", "for_qa_countersign", "for_dean_approval"}:
            cr_in_signoff += 1
            p_entry["cr_pending"] += 1
            if c_st == "for_program_head":
                bottlenecks["program_head"] += 1
            elif c_st == "for_associate_dean":
                bottlenecks["associate_dean"] += 1
            elif c_st == "for_qa_countersign":
                bottlenecks["qa_head"] += 1
            elif c_st == "for_dean_approval":
                bottlenecks["dean"] += 1

    programs_list = []
    for p_code, p_entry in sorted(programs_map.items()):
        cnt = p_entry["courses_count"]
        comp = ((p_entry["syllabi_approved"] + p_entry["cr_finalized"]) / (cnt * 2.0)) * 100.0 if cnt > 0 else 0.0
        p_entry["compliance_pct"] = round(comp, 1)
        programs_list.append(p_entry)

    syl_pct = round((syl_approved / total * 100.0), 1) if total > 0 else 0.0
    cr_pct = round((cr_finalized / total * 100.0), 1) if total > 0 else 0.0

    return {
        "total_courses": total,
        "syllabus_total": total,
        "syllabus_approved": syl_approved,
        "syllabus_ongoing": syl_ongoing,
        "syllabus_compliance_pct": syl_pct,
        "class_record_total": total,
        "class_record_finalized": cr_finalized,
        "class_record_in_signoff": cr_in_signoff,
        "class_record_compliance_pct": cr_pct,
        "programs": programs_list,
        "bottlenecks": bottlenecks,
        "overdue_bottlenecks": overdue_bottlenecks,
        "overdue_items": overdue_items,
        "overdue_count": len(overdue_items),
        "sla_guidelines": {
            "threshold_days": 3.0,
            "title": "Institutional Syllabus Review & Signature Queue SLA Guidelines",
            "description": "Assigned reviewers (Review Committee, Program Head, QA Head, and Dean) are requested to review and act upon syllabus endorsements within three (3) working days. Requests exceeding 3 days are flagged as queue bottlenecks with automated follow-up reminder notifications."
        },
    }

