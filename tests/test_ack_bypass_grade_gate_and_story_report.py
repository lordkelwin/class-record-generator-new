"""
Isolated, strictly non-destructive verification suite covering:
  - Suite A: Two-Step FM-USeP-MID-07 Student Acknowledgment Bypass
      (Admin Request -> Assigned Program Head Authorize/Reject -> Dean Approve)
  - Suite B: Post-Bypass Student Final Grade Gate (Server-side redaction + unlock checklist)
  - Suite C: Data-Storytelling Semester Report (5 chapters, inverted GWA axis, LOA gaps,
      RBAC, and crisp white-paper PDF export)

All tests run with USE_FIREBASE=false against isolated temporary directories and synthetic
in-memory fixtures. Real data/ and Firestore are NEVER mutated.
"""

import atexit
import copy
import io
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

_BOOT_DIR = tempfile.mkdtemp(prefix="ack_bypass_ssr_boot_")
atexit.register(lambda: shutil.rmtree(_BOOT_DIR, ignore_errors=True))
os.environ["USE_FIREBASE"] = "false"
if "config" not in sys.modules:
    os.environ["DATA_DIR"] = _BOOT_DIR
    os.environ["COURSES_DIR"] = os.path.join(_BOOT_DIR, "courses")
    os.environ["USERS_JSON_PATH"] = os.path.join(_BOOT_DIR, "users.json")
    os.environ["STUDENTS_JSON_PATH"] = os.path.join(_BOOT_DIR, "students.json")
    os.environ["DATABASE_PATH"] = os.path.join(_BOOT_DIR, "academic_catalog.db")
    os.environ["SECRET_KEY_FILE"] = os.path.join(_BOOT_DIR, "secret_key")

from pypdf import PdfReader

import app as flask_app
import auth
import courses_store
import db_persistence
import semester_story_report
import student_monitoring_engine as sme
import student_store
import syllabus_acknowledgment_form
import syllabus_workflow as sw
import user_notifications

DUMMY_SIG = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _make_course_doc(
    cid="c_bsee_mid07",
    code="EE 311",
    title="Electrical Machines 1",
    program="BSEE",
    ay="2025-2026",
    sem="1st Semester",
    wf_status="for_student_acknowledgment",
    students=None,
    acks=None,
    with_clo=True,
):
    if students is None:
        students = [
            {
                "student_id": f"2023-0000{i}",
                "last_name": f"Student{i}",
                "first_name": "Test",
                "program_year": f"{program} 3A",
                "email": f"2023-0000{i}@usep.edu.ph",
                "scores": {"MTE": 88.0, "FTE": 86.0},
                "clo_scores": {"MTE__CLO1": 45.0, "FTE__CLO1": 44.0} if with_clo else {},
            }
            for i in range(1, 6)
        ]
    acks = list(acks or [])
    clos = (
        [
            {
                "co_id": "CLO1",
                "description": "Analyze rotating electrical machines.",
                "program_outcomes": "PGO a",
                "performance_indicator": "a.1",
                "iga_aligned": "IGA2",
                "cdio_aligned": "CDIO 1.1",
                "target_score_pct": 75.0,
                "target_class_pass_pct": 50.0,
            }
        ]
        if with_clo
        else []
    )
    cats = [
        {
            "category_id": "MID_SA1",
            "term": "Midterm",
            "assessment_type": "SA",
            "assessment_code": "SA1",
            "name": "Midterm Exam",
            "lec_lab": "Lecture",
            "weight_pct": 100.0,
            "items": [
                {
                    "item_id": "MTE",
                    "name": "Midterm",
                    "max_score": 100.0,
                    "weight_pct": 100.0,
                    "co_id": "CLO1" if with_clo else "",
                    "clo_points": {"CLO1": 50.0} if with_clo else {},
                }
            ],
        },
        {
            "category_id": "FIN_SA1",
            "term": "Finals",
            "assessment_type": "SA",
            "assessment_code": "SA1",
            "name": "Final Exam",
            "lec_lab": "Lecture",
            "weight_pct": 100.0,
            "items": [
                {
                    "item_id": "FTE",
                    "name": "Final",
                    "max_score": 100.0,
                    "weight_pct": 100.0,
                    "co_id": "CLO1" if with_clo else "",
                    "clo_points": {"CLO1": 50.0} if with_clo else {},
                }
            ],
        },
    ]
    wf = sw.default_workflow()
    wf["status"] = wf_status
    wf["approval_stage"] = wf_status
    wf["status_label"] = sw.status_label(wf_status)
    wf["is_locked"] = True
    wf["is_pending"] = wf_status != "approved"
    wf["student_acknowledgments"] = list(acks)
    if wf_status == "approved":
        wf["approved"] = True
        wf["dean_approved"] = True
        wf["is_pending"] = False
    wf["signatures"] = [
        {
            "step": "qa_head",
            "role": "qa_head",
            "label": "College QA Head",
            "username": "qa_head_user",
            "full_name": "Dr. QA Head",
            "signed_at": "2026-12-20T09:00:00+08:00",
        }
    ]
    return {
        "id": cid,
        "course_id": cid,
        "course_code": code,
        "course_title": title,
        "program": program,
        "program_code": program,
        "programs": [program],
        "section": "3A",
        "academic_year": ay,
        "semester": sem,
        "semester_ay": f"{sem}, A.Y. {ay}",
        "owner": "fac_owner",
        "faculty_name": "Engr. Owner",
        "student_acknowledgments": list(acks),
        "workflow": wf,
        "blueprint": {
            "metadata": {
                "course_code": code,
                "course_title": title,
                "section": "3A",
                "academic_year": ay,
                "semester": sem,
                "semester_ay": f"{sem}, A.Y. {ay}",
                "program": program,
                "program_code": program,
                "programs": [program],
                "units": 3.0,
                "units_numeric": 3.0,
                "passing_percentage": 75.0,
                "midterm_weight": 50.0,
                "finals_weight": 50.0,
                "faculty_name": "Engr. Owner",
            },
            "categories": cats,
            "course_outcomes": clos,
            "students": students,
            "student_acknowledgments": list(acks),
        },
    }


def _set_session(client, user, csrf="tok-test-123"):
    with client.session_transaction() as sess:
        sess.clear()
        sess["username"] = user.get("username") or user.get("student_id")
        sess["role"] = user.get("role")
        if user.get("role") == "student":
            sess["student_id"] = user["student_id"]
            sess["student_name"] = user.get("full_name") or user["student_id"]
            sess["email"] = user.get("email") or f"{user['student_id']}@usep.edu.ph"
        sess["last_activity_ts"] = time.time()
        sess["session_id"] = "sess-test-abc"
        sess["_csrf"] = csrf


class TestAckBypassGradeGateAndStoryReport(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="ack_bypass_ssr_test_")
        self.orig_db = db_persistence.DB_PATH
        db_persistence.DB_PATH = os.path.join(self.tmp_dir, "test.db")
        db_persistence.init_db()

        self.admin = {
            "username": "admin_sys",
            "full_name": "System Admin",
            "role": "admin",
            "is_admin": True,
            "workflow_roles": ["admin"],
            "program_codes": [],
            "has_signature": True,
            "signature_data": DUMMY_SIG,
        }
        self.ph_ee = {
            "username": "ph_ee",
            "full_name": "Engr. EE Head",
            "role": "program_head",
            "workflow_roles": ["program_head"],
            "program_codes": ["EE"],
            "has_signature": True,
            "signature_data": DUMMY_SIG,
        }
        self.ph_ce = {
            "username": "ph_ce",
            "full_name": "Engr. CE Head",
            "role": "program_head",
            "workflow_roles": ["program_head"],
            "program_codes": ["CE"],
            "has_signature": True,
            "signature_data": DUMMY_SIG,
        }
        self.dean = {
            "username": "dean_coe",
            "full_name": "Dr. CoE Dean",
            "role": "dean",
            "workflow_roles": ["dean"],
            "program_codes": [],
            "has_signature": True,
            "signature_data": DUMMY_SIG,
        }
        self.fac_owner = {
            "username": "fac_owner",
            "full_name": "Engr. Owner",
            "role": "faculty",
            "workflow_roles": ["faculty"],
            "program_codes": ["EE"],
            "has_signature": True,
            "signature_data": DUMMY_SIG,
        }
        self.fac_plain = {
            "username": "fac_plain",
            "full_name": "Engr. Plain",
            "role": "faculty",
            "workflow_roles": ["faculty"],
            "program_codes": ["EE"],
        }
        self.student_signed = {
            "username": "2023-00001",
            "student_id": "2023-00001",
            "full_name": "Test Student1",
            "role": "student",
            "email": "2023-00001@usep.edu.ph",
        }
        self.student_unsigned = {
            "username": "2023-00002",
            "student_id": "2023-00002",
            "full_name": "Test Student2",
            "role": "student",
            "email": "2023-00002@usep.edu.ph",
        }
        self.users_map = {
            u["username"]: u
            for u in (
                self.admin, self.ph_ee, self.ph_ce, self.dean,
                self.fac_owner, self.fac_plain,
            )
        }

    def tearDown(self):
        db_persistence.DB_PATH = self.orig_db
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # Suite A: Two-Step MID-07 Bypass (all 7 scenarios)
    # ------------------------------------------------------------------
    def test_suite_a_two_step_mid07_bypass_lifecycle_and_rbac(self):
        initial_ack = [{
            "student_id": "2023-00001",
            "student_name": "Test Student1",
            "signature_data": DUMMY_SIG,
            "acknowledged_at": "2026-12-21T10:00:00+08:00",
            "date": "December 21, 2026",
        }]
        store = {"c_bsee_mid07": _make_course_doc(acks=initial_ack)}
        notifs_sent = []

        def _find(cid):
            return store.get(cid)

        def _save(doc):
            store[doc["id"]] = doc
            return doc

        def _fake_notify(users, **kwargs):
            notifs_sent.append({"users": list(users), "event": kwargs.get("event_type"), "title": kwargs.get("title")})
            return len(users)

        client = flask_app.app.test_client()
        hdrs = {"X-CSRF-Token": "tok-test-123"}

        with patch.object(auth, "_load_users", return_value=self.users_map), \
             patch.object(auth.session_tracker, "is_session_revoked", return_value=False), \
             patch.object(courses_store, "find_course", side_effect=_find), \
             patch.object(courses_store, "save_course_doc", side_effect=_save), \
             patch.object(user_notifications, "notify_users", side_effect=_fake_notify), \
             patch.object(user_notifications, "resolve_oversight_usernames", return_value=["ph_ee"]), \
             patch.object(user_notifications, "resolve_dean_usernames", return_value=["dean_coe"]), \
             patch.object(user_notifications, "resolve_course_author_usernames", return_value=["fac_owner"]):

            # 1. Non-admin roles get 403 on bypass request
            for actor in (self.ph_ee, self.dean, self.fac_owner, self.fac_plain, self.student_unsigned):
                _set_session(client, actor)
                r = client.post(
                    "/api/courses/c_bsee_mid07/workflow/ack-bypass/request",
                    json={
                        "reason_category": "Academic Calendar / Deadline Urgency",
                        "bypass_reason": "Valid reason text exceeding minimum length requirement.",
                        "confirmed": True,
                    },
                    headers=hdrs,
                )
                self.assertEqual(r.status_code, 403, f"Expected 403 for {actor['username']}")

            # 2. Empty & trivial reasons rejected (400)
            _set_session(client, self.admin)
            for bad_reason in ("", "N/A", "short"):
                r = client.post(
                    "/api/courses/c_bsee_mid07/workflow/ack-bypass/request",
                    json={
                        "reason_category": "Academic Calendar / Deadline Urgency",
                        "bypass_reason": bad_reason,
                        "confirmed": True,
                    },
                    headers=hdrs,
                )
                self.assertEqual(r.status_code, 400, f"Expected 400 for reason={bad_reason!r}")

            # 3. Direct transition to Dean's queue WITHOUT PH auth blocked server-side
            with self.assertRaises(sw.WorkflowError):
                sw.sign(store["c_bsee_mid07"], self.dean, "approve", "Skipping PH")
            with self.assertRaises(sw.WorkflowError):
                sw.sign(store["c_bsee_mid07"], self.fac_owner, "approve", "Trying to skip 80%")

            # Valid Admin request (1/5 = 20%)
            r_req = client.post(
                "/api/courses/c_bsee_mid07/workflow/ack-bypass/request",
                json={
                    "reason_category": "Academic Calendar / Deadline Urgency",
                    "bypass_reason": "Registrar grading deadline falls before late enrollees sign portal.",
                    "memo_ref": "MEMO-COE-2026-88",
                    "confirmed": True,
                },
                headers=hdrs,
            )
            self.assertEqual(r_req.status_code, 201)
            self.assertEqual(store["c_bsee_mid07"]["workflow"]["status"], "for_student_acknowledgment")
            self.assertEqual(r_req.get_json()["ack_bypass"]["bypass_status"], "pending_program_head")
            self.assertEqual(r_req.get_json()["ack_bypass"]["actual_ack_count"], 1)
            self.assertEqual(r_req.get_json()["ack_bypass"]["total_enrolled"], 5)

            # 7. Duplicate overlapping pending bypass request blocked (409)
            r_dup = client.post(
                "/api/courses/c_bsee_mid07/workflow/ack-bypass/request",
                json={
                    "reason_category": "Other",
                    "bypass_reason": "Second overlapping pending request should fail cleanly.",
                    "confirmed": True,
                },
                headers=hdrs,
            )
            self.assertEqual(r_dup.status_code, 409)

            # 4. Cross-program PH, untagged faculty, student, and admin get 403 on authorize/reject
            for actor in (self.ph_ce, self.fac_plain, self.student_unsigned, self.admin):
                _set_session(client, actor)
                r_bad_dec = client.post(
                    "/api/courses/c_bsee_mid07/workflow/ack-bypass/decision",
                    json={"decision": "authorize", "remarks": "Unauthorized attempt", "confirmed": True},
                    headers=hdrs,
                )
                self.assertEqual(r_bad_dec.status_code, 403, f"Expected 403 decision for {actor['username']}")

            # 6. Program Head rejection requires remarks, stays at for_student_acknowledgment
            _set_session(client, self.ph_ee)
            r_rej_blank = client.post(
                "/api/courses/c_bsee_mid07/workflow/ack-bypass/decision",
                json={"decision": "reject", "remarks": ""},
                headers=hdrs,
            )
            self.assertEqual(r_rej_blank.status_code, 400)
            r_rej = client.post(
                "/api/courses/c_bsee_mid07/workflow/ack-bypass/decision",
                json={"decision": "reject", "remarks": "Please remind class first during lab hour."},
                headers=hdrs,
            )
            self.assertEqual(r_rej.status_code, 200)
            self.assertEqual(store["c_bsee_mid07"]["workflow"]["status"], "for_student_acknowledgment")
            self.assertEqual(r_rej.get_json()["ack_bypass"]["bypass_status"], "rejected_by_program_head")

            # Admin re-requests -> withdraws -> re-requests -> PH authorizes
            _set_session(client, self.admin)
            r_req2 = client.post(
                "/api/courses/c_bsee_mid07/workflow/ack-bypass/request",
                json={
                    "reason_category": "Technical / Access Barrier",
                    "bypass_reason": "Portal maintenance prevented remaining four students from signing.",
                    "memo_ref": "MEMO-COE-2026-89",
                    "confirmed": True,
                },
                headers=hdrs,
            )
            self.assertEqual(r_req2.status_code, 201)
            r_wd = client.post(
                "/api/courses/c_bsee_mid07/workflow/ack-bypass/withdraw",
                json={"reason": "Re-checking reference memo number"},
                headers=hdrs,
            )
            self.assertEqual(r_wd.status_code, 200)
            self.assertEqual(r_wd.get_json()["ack_bypass"]["bypass_status"], "withdrawn")

            r_req3 = client.post(
                "/api/courses/c_bsee_mid07/workflow/ack-bypass/request",
                json={
                    "reason_category": "Technical / Access Barrier",
                    "bypass_reason": "Portal maintenance prevented remaining four students from signing in time.",
                    "memo_ref": "MEMO-COE-2026-90",
                    "confirmed": True,
                },
                headers=hdrs,
            )
            self.assertEqual(r_req3.status_code, 201)

            # 5. Assigned Program Head authorizes -> transitions to Dean approval queue
            _set_session(client, self.ph_ee)
            r_auth = client.post(
                "/api/courses/c_bsee_mid07/workflow/ack-bypass/decision",
                json={
                    "decision": "authorize",
                    "remarks": "Verified portal outage ticket; endorsed to Dean.",
                    "confirmed": True,
                },
                headers=hdrs,
            )
            self.assertEqual(r_auth.status_code, 200)
            self.assertEqual(store["c_bsee_mid07"]["workflow"]["status"], "for_dean_approval")
            self.assertTrue(sw.has_valid_authorized_ack_bypass(store["c_bsee_mid07"]))

            # Dean inspection payload contains authorized bypass summary
            insp = sw.build_inspection_payload(store["c_bsee_mid07"])
            self.assertEqual(insp["workflow"]["ack_bypass"]["memo_ref"], "MEMO-COE-2026-90")
            self.assertEqual(insp["student_ack_stats"]["total_acknowledged"], 1)

            # Dean approves -> stamps approved_under_ack_bypass=True + immutable ack_rate_at_bypass
            sw.sign(
                store["c_bsee_mid07"],
                self.dean,
                "approve",
                "Inspected bypass summary and approved.",
                inspection_confirmed=True,
                inspected_at="2026-12-29T07:35:00+08:00",
            )
            doc_done = store["c_bsee_mid07"]
            self.assertEqual(doc_done["workflow"]["status"], "approved")
            self.assertTrue(doc_done["approved_under_ack_bypass"])
            self.assertTrue(doc_done["workflow"]["approved_under_ack_bypass"])
            self.assertEqual(doc_done["ack_rate_at_bypass"]["actual_ack_count"], 1)
            self.assertEqual(doc_done["ack_rate_at_bypass"]["actual_ack_pct"], 20.0)
            self.assertTrue(len(doc_done["workflow"]["change_bypass_log"]) >= 4)

            # Verify FM-USeP-MID-07 PDF contains administrative footnote & preserves actual count
            pdf_bytes = syllabus_acknowledgment_form.generate_syllabus_acknowledgment_pdf(
                doc_done["blueprint"], doc_done, user=self.dean
            )
            reader = PdfReader(io.BytesIO(pdf_bytes))
            pdf_text = "\n".join((p.extract_text() or "") for p in reader.pages)
            self.assertIn("MEMO-COE-2026-90", pdf_text)
            self.assertIn("20.0%", pdf_text)
            self.assertIn("System Admin", pdf_text)
            self.assertIn("Engr. EE Head", pdf_text)

    # ------------------------------------------------------------------
    # Suite B: Post-Bypass Student Final Grade Gate (all 5 scenarios)
    # ------------------------------------------------------------------
    def test_suite_b_post_bypass_student_final_grade_gate(self):
        # Approved under bypass with only 2023-00001 having signed before bypass
        doc_bypass = _make_course_doc(
            cid="c_bypass_done",
            wf_status="approved",
            acks=[{
                "student_id": "2023-00001",
                "student_name": "Test Student1",
                "signature_data": DUMMY_SIG,
                "acknowledged_at": "2026-12-21T10:00:00+08:00",
                "date": "December 21, 2026",
            }],
        )
        doc_bypass["approved_under_ack_bypass"] = True
        doc_bypass["workflow"]["approved_under_ack_bypass"] = True
        snap = {
            "actual_ack_count": 1,
            "total_enrolled": 5,
            "actual_ack_pct": 20.0,
            "min_required": 4,
            "reason_category": "Technical / Access Barrier",
            "bypass_reason": "Portal maintenance during signing window.",
            "requested_by": "admin_sys",
            "requested_by_name": "System Admin",
            "authorized_by": "ph_ee",
            "authorized_by_name": "Engr. EE Head",
        }
        doc_bypass["ack_rate_at_bypass"] = copy.deepcopy(snap)
        doc_bypass["workflow"]["ack_rate_at_bypass"] = copy.deepcopy(snap)

        # Normal (non-bypassed) approved course
        doc_normal = _make_course_doc(cid="c_normal_done", code="EE 312", wf_status="approved", acks=[])
        store = {"c_bypass_done": doc_bypass, "c_normal_done": doc_normal}

        def _fake_survey(sid, cid):
            return {"student_id": sid, "course_id": cid, "is_completed": True}

        client = flask_app.app.test_client()
        hdrs = {"X-CSRF-Token": "tok-test-123"}

        with patch.object(auth, "_load_users", return_value=self.users_map), \
             patch.object(auth.session_tracker, "is_session_revoked", return_value=False), \
             patch.object(courses_store, "find_course", side_effect=lambda cid: store.get(cid)), \
             patch.object(courses_store, "save_course_doc", side_effect=lambda d: store.__setitem__(d["id"], d) or d), \
             patch.object(courses_store, "list_all_workflow_courses", return_value=list(store.values())), \
             patch.object(db_persistence, "get_student_survey_response_db", side_effect=_fake_survey), \
             patch.object(sme, "_load_all_courses_readonly", return_value=list(store.values())), \
             patch.object(sme, "_load_all_students_readonly", return_value={}):

            # 1. Unsigned student in bypass-approved course with completed survey -> redacted!
            _set_session(client, self.student_unsigned)
            r_perf = client.get("/api/student/courses/c_bypass_done/performance")
            self.assertEqual(r_perf.status_code, 200)
            p = r_perf.get_json()
            self.assertTrue(p["final_grade_locked"])
            self.assertEqual(p["lock_reason_code"], "BYPASS_ACK_SIGNATURE_REQUIRED")
            self.assertIsNone(p["grades"]["average_final_grade"])
            self.assertIsNone(p["grades"]["afg_rounded"])
            self.assertIsNone(p["grades"]["transmuted_grade"])

            # Redacted in /api/student-monitoring/me too
            r_me = client.get("/api/student-monitoring/me")
            self.assertEqual(r_me.status_code, 200)
            me_enrs = [
                e for t in r_me.get_json()["terms"] for e in t.get("enrollments", [])
                if e.get("course_id") == "c_bypass_done"
            ]
            self.assertEqual(len(me_enrs), 1)
            self.assertTrue(me_enrs[0]["final_grade_locked"])
            self.assertIsNone(me_enrs[0]["afg"])
            self.assertIsNone(me_enrs[0]["transmuted_grade"])

            # 4. Normal (non-bypassed) course has NO extra MID-07 block
            r_norm = client.get("/api/student/courses/c_normal_done/performance")
            self.assertEqual(r_norm.status_code, 200)
            self.assertFalse(r_norm.get_json()["final_grade_locked"])
            self.assertIsNotNone(r_norm.get_json()["grades"]["transmuted_grade"])

            # 2. Already-signed student before bypass -> unlocked immediately
            _set_session(client, self.student_signed)
            r_pre = client.get("/api/student/courses/c_bypass_done/performance")
            self.assertEqual(r_pre.status_code, 200)
            self.assertFalse(r_pre.get_json()["final_grade_locked"])
            self.assertIsNotNone(r_pre.get_json()["grades"]["transmuted_grade"])

            # 3. Unsigned student signs MID-07 post-bypass -> live count increments, ack_rate_at_bypass immutable, unlocks!
            _set_session(client, self.student_unsigned)
            r_sign = client.post(
                "/api/student/sign-acknowledgment",
                json={"course_id": "c_bypass_done", "signature_data": DUMMY_SIG, "comment": "Read & understood"},
                headers=hdrs,
            )
            self.assertEqual(r_sign.status_code, 200)
            d_sign = r_sign.get_json()
            self.assertEqual(d_sign["acknowledgment"]["signed_source"], "post_bypass_grade_unlock")
            self.assertFalse(d_sign["grade_gate"]["final_grade_locked"])
            self.assertEqual(doc_bypass["ack_rate_at_bypass"]["actual_ack_count"], 1)  # immutable!
            self.assertEqual(len(doc_bypass["student_acknowledgments"]), 2)  # live incremented!

            r_perf_after = client.get("/api/student/courses/c_bypass_done/performance")
            self.assertFalse(r_perf_after.get_json()["final_grade_locked"])
            self.assertIsNotNone(r_perf_after.get_json()["grades"]["transmuted_grade"])

            # 5. Faculty/PH/Dean/Admin grade view stays completely unrestricted for still-unsigned student 2023-00003
            tor_dean = sme.get_student_tor_record(
                self.dean, "2023-00003", courses_override=list(store.values()), students_override={}
            )
            dean_enrs = [
                e for t in tor_dean["terms"] for e in t.get("enrollments", [])
                if e.get("course_id") == "c_bypass_done"
            ]
            self.assertIsNotNone(dean_enrs[0]["transmuted_grade"])

    # ------------------------------------------------------------------
    # Suite C: Data-Storytelling Semester Report (scenarios a-g)
    # ------------------------------------------------------------------
    def test_suite_c_semester_story_report_all_states_and_pdf(self):
        sid = "2023-00555"
        profiles = {
            sid: {
                "student_id": sid,
                "last_name": "Story",
                "first_name": "Tester",
                "program_year": "BSEE 3A",
                "email": "2023-00555@usep.edu.ph",
            }
        }
        st_pass = [{"student_id": sid, "last_name": "Story", "first_name": "Tester", "program_year": "BSEE 3A", "scores": {"MTE": 90.0, "FTE": 92.0}, "clo_scores": {"MTE__CLO1": 46.0, "FTE__CLO1": 46.0}}]
        st_fail = [{"student_id": sid, "last_name": "Story", "first_name": "Tester", "program_year": "BSEE 3A", "scores": {"MTE": 20.0, "FTE": 20.0}, "clo_scores": {"MTE__CLO1": 10.0, "FTE__CLO1": 10.0}}]
        courses = [
            _make_course_doc("s1", "EE 201", "Circuits 1", "BSEE", "2023-2024", "1st Semester", "approved", students=st_pass, with_clo=True),
            _make_course_doc("s2", "EE 202", "Circuits 2", "BSEE", "2023-2024", "2nd Semester", "approved", students=st_fail, with_clo=True),
            _make_course_doc("s3", "EE 301", "Electronics", "BSEE", "2024-2025", "2nd Semester", "approved", students=st_pass, with_clo=True),
        ]
        # Add Approved LOA in 2024-2025 1st Semester gap
        sme.add_student_loa_record(
            self.dean, sid,
            {
                "duration_type": "1_semester",
                "loa_status": "Approved LOA",
                "academic_year": "2024-2025",
                "semester": "1st Semester",
                "reference_no": "LOA-SSR-01",
                "return_term": "2nd Semester, A.Y. 2024-2025",
                "remarks": "Medical recovery leave.",
            },
            courses_override=courses, students_override=profiles,
        )

        # (a) & (c) Post-LOA regular semester with CLO mappings
        rep_post = semester_story_report.build_semester_story_report(
            self.dean, sid, term_key="2024-2025__2nd Semester", include_ai=False,
            courses_override=courses, students_override=profiles,
        )
        self.assertFalse(rep_post["is_loa_term"])
        self.assertTrue(rep_post["trajectory"]["y_axis_inverted"])
        self.assertEqual(rep_post["trajectory"]["y_min"], 1.0)
        self.assertEqual(rep_post["trajectory"]["y_max"], 5.0)
        self.assertTrue(rep_post["outcome_mastery"]["has_clo_data"])
        self.assertIn("Approved LOA", rep_post["executive"]["kpis"]["following_loa_label"] or "")
        loa_pts = [pt for pt in rep_post["trajectory"]["points"] if pt["is_loa_term"]]
        self.assertEqual(len(loa_pts), 1)
        self.assertIsNone(loa_pts[0]["term_gwa"])

        # (b) Irregular failed semester
        rep_fail = semester_story_report.build_semester_story_report(
            self.dean, sid, term_key="2023-2024__2nd Semester", include_ai=False,
            courses_override=courses, students_override=profiles,
        )
        self.assertGreater(rep_fail["course_performance"]["unit_split"]["failed"], 0)
        self.assertTrue(rep_fail["quick_actions"]["can_generate_plan_of_study"])

        # (d) Approved LOA term itself
        rep_loa = semester_story_report.build_semester_story_report(
            self.dean, sid, term_key="2024-2025__1st Semester", include_ai=False,
            courses_override=courses, students_override=profiles,
        )
        self.assertTrue(rep_loa["is_loa_term"])
        self.assertEqual(rep_loa["loa_summary"]["reference_no"], "LOA-SSR-01")

        # (e) RBAC: untagged faculty, cross-program PH, student -> PermissionError
        for actor in (self.fac_plain, self.ph_ce, self.student_unsigned):
            with self.assertRaises(PermissionError):
                semester_story_report.build_semester_story_report(
                    actor, sid, include_ai=False, courses_override=courses, students_override=profiles,
                )

        # (g) Crisp white-paper PDF exports (active & LOA)
        pdf_active = semester_story_report.export_semester_story_report_pdf(rep_post)
        pdf_loa = semester_story_report.export_semester_story_report_pdf(rep_loa)
        self.assertTrue(pdf_active.startswith(b"%PDF-"))
        self.assertTrue(pdf_loa.startswith(b"%PDF-"))
        self.assertGreater(len(pdf_active), 10000)
        txt_active = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(pdf_active)).pages)
        self.assertIn("UNOFFICIAL SEMESTER PERFORMANCE REPORT", txt_active)

    # ------------------------------------------------------------------
    # Suite D: Admin Role Normalization, Eligibility & 5-Endpoint Parity
    # ------------------------------------------------------------------
    def test_suite_d_admin_normalization_eligibility_and_api_parity(self):
        # Normalized admin role detection
        self.assertTrue(sw.is_valid_admin_for_ack_bypass({"role": "Admin"}))
        self.assertTrue(sw.is_valid_admin_for_ack_bypass({"role": "SUPERADMIN"}))
        self.assertTrue(sw.is_valid_admin_for_ack_bypass({"role": "college_admin"}))
        self.assertTrue(sw.is_valid_admin_for_ack_bypass({"role": "faculty", "is_admin": True}))
        self.assertTrue(sw.is_valid_admin_for_ack_bypass({"role": "faculty", "workflow_roles": ["Admin"]}))
        self.assertFalse(sw.is_valid_admin_for_ack_bypass({"role": "student", "is_admin": True}))
        self.assertFalse(sw.is_valid_admin_for_ack_bypass(self.ph_ee))
        self.assertFalse(sw.is_valid_admin_for_ack_bypass(self.dean))
        self.assertFalse(sw.is_valid_admin_for_ack_bypass(self.fac_plain))

        # Eligibility & bypass_block_reason across states
        doc_elig = _make_course_doc(cid="c_elig", wf_status="for_student_acknowledgment", acks=[])
        p_elig = sw.evaluate_ack_bypass_permissions(doc_elig, self.admin)
        self.assertTrue(p_elig["can_request_bypass"])
        self.assertTrue(p_elig["can_request_ack_bypass"])
        self.assertEqual(p_elig["bypass_status"], "none")
        self.assertEqual(p_elig["bypass_block_reason"], "")

        # 0 enrolled students -> eligible below 80%
        doc_zero = _make_course_doc(cid="c_zero", wf_status="for_student_acknowledgment", students=[], acks=[])
        self.assertTrue(sw.evaluate_ack_bypass_permissions(doc_zero, self.admin)["can_request_bypass"])

        # Draft & Approved -> ineligible with clear diagnostic reason
        doc_draft = _make_course_doc(cid="c_draft", wf_status="draft")
        p_draft = sw.evaluate_ack_bypass_permissions(doc_draft, self.admin)
        self.assertFalse(p_draft["can_request_bypass"])
        self.assertIn("Student Acknowledgment", p_draft["bypass_block_reason"])

        doc_appr = _make_course_doc(cid="c_appr", wf_status="approved")
        p_appr = sw.evaluate_ack_bypass_permissions(doc_appr, self.admin)
        self.assertFalse(p_appr["can_request_bypass"])
        self.assertIn("Approved & Locked", p_appr["bypass_block_reason"])

        # >= 80% -> ineligible
        acks_4 = [{"student_id": f"2023-0000{i}", "student_name": f"Test Student{i}", "acknowledged_at": "2026-12-21T10:00:00+08:00"} for i in range(1, 5)]
        doc_met = _make_course_doc(cid="c_met", wf_status="for_student_acknowledgment", acks=acks_4)
        p_met = sw.evaluate_ack_bypass_permissions(doc_met, self.admin)
        self.assertFalse(p_met["can_request_bypass"])
        self.assertIn("80%", p_met["bypass_block_reason"])

        # Pending PH Auth -> can_withdraw_bypass for Admin, can_review_bypass for PH, diagnostic reason for Admin
        sw.request_student_ack_bypass(
            doc_elig, self.admin,
            reason_category="Academic Calendar / Deadline Urgency",
            bypass_reason="Final grade deadline approaches before remaining students sign.",
            confirmed=True,
        )
        p_adm_pend = sw.evaluate_ack_bypass_permissions(doc_elig, self.admin)
        self.assertFalse(p_adm_pend["can_request_bypass"])
        self.assertTrue(p_adm_pend["can_withdraw_bypass"])
        self.assertIn("Pending Program Head Authorization", p_adm_pend["bypass_block_reason"])
        self.assertTrue(sw.evaluate_ack_bypass_permissions(doc_elig, self.ph_ee)["can_review_bypass"])
        self.assertFalse(sw.evaluate_ack_bypass_permissions(doc_elig, self.ph_ce)["can_review_bypass"])

        # API payload parity across all 5 endpoints + GET / no-store
        store = {"c_elig": doc_elig, "c_met": doc_met}
        client = flask_app.app.test_client()
        _set_session(client, self.admin)
        with patch.object(auth, "_load_users", return_value=self.users_map), \
             patch.object(auth.session_tracker, "is_session_revoked", return_value=False), \
             patch.object(courses_store, "get_course", side_effect=lambda _u, cid: store.get(cid)), \
             patch.object(courses_store, "find_course", side_effect=lambda cid: store.get(cid)), \
             patch.object(courses_store, "list_all_workflow_courses", return_value=list(store.values())):

            r_root = client.get("/")
            self.assertEqual(r_root.status_code, 200)
            self.assertIn("no-store", r_root.headers.get("Cache-Control", ""))

            for path in (
                "/api/courses/c_elig",
                "/api/courses/c_elig/workflow",
                "/api/courses/c_elig/student-acknowledgment",
                "/api/courses/c_elig/workflow/ack-bypass/status",
            ):
                r = client.get(path)
                self.assertEqual(r.status_code, 200, path)
                d = r.get_json()
                target = d["workflow"] if path in ("/api/courses/c_elig", "/api/courses/c_elig/student-acknowledgment") else d
                for key in ("can_request_bypass", "bypass_status", "bypass_block_reason", "bypass_request"):
                    self.assertIn(key, target, f"Missing {key} on {path}")
                if path.endswith("student-acknowledgment"):
                    self.assertIn("no-store", r.headers.get("Cache-Control", ""))

            r_reqs = client.get("/api/workflow/requests")
            self.assertEqual(r_reqs.status_code, 200)
            inst_items = r_reqs.get_json()["institutional_requests"]
            self.assertTrue(len(inst_items) >= 1)
            self.assertIn("can_request_bypass", inst_items[0])
            self.assertIn("bypass_block_reason", inst_items[0])

        # Verify frontend markers & cache busting
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(base_dir, "templates", "index.html"), encoding="utf-8") as fh:
            idx_html = fh.read()
        self.assertIn("srg-btn-bypass-request", idx_html)
        self.assertIn("srg-bypass-ineligible-pill", idx_html)
        self.assertIn("openAckBypassDetailsModal", idx_html)
        self.assertIn("20270101a", idx_html)
        with open(os.path.join(base_dir, "static", "sw.js"), encoding="utf-8") as fh:
            self.assertIn("usep-obe-static-v13", fh.read())


if __name__ == "__main__":
    unittest.main()
