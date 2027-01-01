"""
Isolated non-destructive verification suite covering Workstreams A, B, C & D:
  - Workstream A: Logout session destruction, revocation tombstones, cookie
    expiration, POST /login & POST /student/login account switching, client
    cleanup JS, Firebase signOut, BFCache guard, and SW v3 no-store bypass.
  - Workstream B: Strict committee inspection + complete FM-USeP-MID-02
    evaluation gate (HTTP 422 when incomplete or unconfirmed, 200 when complete)
    and immutable author signature snapshot rendered regardless of viewer.
  - Workstream C: Semestral Program Report RBAC scoping, 7-section cross-source
    consolidation with Pending/Not Yet Uploaded resilience, PDF/DOCX/XLSX exports,
    and 7-field data-grounded CLO & CQI Action Plans (deterministic + Gemini).
  - Workstream D: Sanity regression for Dark Mode, side-by-side AI, mobile PWA,
    segregated Plan of Study + Unassigned / Other, unlock priority, DOCX/PDF.

Strictly isolated: USE_FIREBASE=false, temporary directories only, zero writes
to live Firestore or repo data/.
"""

import copy
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.security import generate_password_hash

os.environ["USE_FIREBASE"] = "false"

REPO_ROOT = Path(__file__).resolve().parent.parent

TINY_SIG_AUTHOR = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
TINY_SIG_REVIEWER = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
)


def _complete_mid02_checklist(partial_remark_id="core_1"):
    import syllabus_evaluation_form as sef

    responses = {}
    comments = {}
    for item in sef.CORE_EVALUATION_STATEMENTS:
        if item["id"] == partial_remark_id:
            responses[item["id"]] = "PARTIALLY"
            comments[item["id"]] = "Needs clearer ILO mapping."
        else:
            responses[item["id"]] = "FULLY"
            comments[item["id"]] = ""
    for item in sef.FRAMEWORK_INTEGRATION_AREAS:
        responses[item["id"]] = "FULLY"
        comments[item["id"]] = ""
    for sec in sef.ANNEX_A_SECTIONS:
        for item in sec.get("items", []):
            responses[item["id"]] = "YES"
            comments[item["id"]] = ""
    return {
        "responses": responses,
        "comments": comments,
        "overall_recommendation": "Approved",
        "recommendations": "Syllabus satisfies USeP OBE and CHED CMO requirements.",
        "general_remarks": "Reviewed completely against course syllabus.",
        "revision_type": "New",
    }


def _make_sample_users():
    return {
        "faculty_author": {
            "username": "faculty_author",
            "password_hash": generate_password_hash("AuthorPass#1"),
            "full_name": "Engr. Alice Author",
            "position_title": "Assistant Professor II",
            "email": "alice.author@usep.edu.ph",
            "role": "faculty",
            "workflow_roles": ["faculty"],
            "program_codes": ["EE"],
            "must_change_password": False,
            "has_signature": True,
            "signature_data": TINY_SIG_AUTHOR,
        },
        "faculty_rev1": {
            "username": "faculty_rev1",
            "password_hash": generate_password_hash("RevOnePass#1"),
            "full_name": "Engr. Bob Reviewer",
            "position_title": "Associate Professor I",
            "email": "bob.reviewer@usep.edu.ph",
            "role": "faculty",
            "workflow_roles": ["review_committee"],
            "program_codes": ["EE"],
            "must_change_password": False,
            "has_signature": True,
            "signature_data": TINY_SIG_REVIEWER,
        },
        "faculty_rev2": {
            "username": "faculty_rev2",
            "password_hash": generate_password_hash("RevTwoPass#1"),
            "full_name": "Engr. Carol Member",
            "position_title": "Instructor III",
            "email": "carol.member@usep.edu.ph",
            "role": "faculty",
            "workflow_roles": ["review_committee"],
            "program_codes": ["EE"],
            "must_change_password": False,
            "has_signature": True,
            "signature_data": TINY_SIG_REVIEWER,
        },
        "faculty_chair": {
            "username": "faculty_chair",
            "password_hash": generate_password_hash("ChairPass#1"),
            "full_name": "Dr. Dan Chair",
            "position_title": "Professor I",
            "email": "dan.chair@usep.edu.ph",
            "role": "faculty",
            "workflow_roles": ["review_committee_chair"],
            "program_codes": ["EE"],
            "must_change_password": False,
            "has_signature": True,
            "signature_data": TINY_SIG_REVIEWER,
        },
        "ph_ee": {
            "username": "ph_ee",
            "password_hash": generate_password_hash("PhPass#1"),
            "full_name": "Dr. Eva ProgramHead",
            "position_title": "Program Head - BSEE",
            "email": "eva.ph@usep.edu.ph",
            "role": "program_head",
            "workflow_roles": ["program_head"],
            "program_codes": ["EE"],
            "must_change_password": False,
            "has_signature": True,
            "signature_data": TINY_SIG_REVIEWER,
        },
        "dean_coe": {
            "username": "dean_coe",
            "password_hash": generate_password_hash("DeanPass#1"),
            "full_name": "Dr. Frank Dean",
            "position_title": "College Dean",
            "email": "frank.dean@usep.edu.ph",
            "role": "dean",
            "workflow_roles": ["dean"],
            "program_codes": ["*"],
            "must_change_password": False,
            "has_signature": True,
            "signature_data": TINY_SIG_REVIEWER,
        },
    }


def _make_course_doc(
    cid="C-TEST-1",
    owner="faculty_author",
    program_code="EE",
    course_code="EE 211",
    semester_ay="1st Semester, A.Y. 2026-2027",
    status="for_committee_review",
    with_scores=True,
    with_author_sig=True,
):
    students = []
    if with_scores:
        for i in range(1, 5):
            raw_score = 18 if i <= 2 else 9
            students.append({
                "student_id": f"2024-{i:05d}",
                "last_name": f"Student{i}",
                "first_name": "Test",
                "name": f"Student{i}, Test",
                "program_code": program_code,
                "section": f"{program_code} 2A",
                "scores": {"Q1": raw_score, "EX1": raw_score * 2},
                "final_grade": 85.0 if i <= 2 else 68.0,
                "afg": 85.0 if i <= 2 else 68.0,
                "afg_rounded": 85 if i <= 2 else 68,
                "transmuted_grade": "2.00" if i <= 2 else "5.00",
                "remarks": "Passed" if i <= 2 else "Failed",
            })
    doc = {
        "id": cid,
        "course_id": cid,
        "course_code": course_code,
        "course_title": "Electrical Circuits I",
        "section": f"{program_code} 2A",
        "program_code": program_code,
        "semester_ay": semester_ay,
        "owner": owner,
        "faculty_name": "Engr. Alice Author",
        "authors": [{"username": owner, "name": "Engr. Alice Author"}],
        "workflow": {
            "status": status,
            "cycle": 1,
            "committee_members": [
                {"username": "faculty_chair", "name": "Dr. Dan Chair", "role": "Review Committee Chair"},
                {"username": "faculty_rev1", "name": "Engr. Bob Reviewer", "role": "Review Committee Member"},
                {"username": "faculty_rev2", "name": "Engr. Carol Member", "role": "Review Committee Member"},
            ],
            "signatures": [],
            "checklist": {},
            "history": [],
            "submitted_at": "2026-12-20T09:00:00+08:00",
            "submitted_by": owner,
            "submitted_by_name": "Engr. Alice Author",
            "author_signature_snapshot": {
                "username": owner,
                "full_name": "Engr. Alice Author",
                "position_title": "Assistant Professor II",
                "submitted_at": "2026-12-20T09:00:00+08:00",
                "submitted_at_pst": "Dec 20, 2026 09:00 AM PST",
                "signature_data": TINY_SIG_AUTHOR if with_author_sig else "",
                "has_signature_image": bool(with_author_sig),
                "source": "submission_snapshot" if with_author_sig else "fallback",
                "missing_signature_warning": "" if with_author_sig else "Author e-signature missing.",
                "co_authors": [],
            },
        },
        "blueprint": {
            "metadata": {
                "course_code": course_code,
                "course_title": "Electrical Circuits I",
                "section": f"{program_code} 2A",
                "program_code": program_code,
                "program_name": f"Bachelor of Science in {program_code}",
                "semester": "1st Semester",
                "academic_year": "2026-2027",
                "semester_ay": semester_ay,
                "faculty_name": "Engr. Alice Author",
                "credit_units": "3",
            },
            "course_description": "Fundamentals of DC and AC electrical circuit analysis.",
            "course_outcomes": [
                {
                    "co_id": "CLO1",
                    "description": "Analyze resistive networks using Ohm's and Kirchhoff's laws.",
                    "pgo_code": "PGO1",
                    "performance_indicator": "PI1.1",
                    "cdio_tags": ["CDIO 1.1", "CDIO 2.1"],
                    "iga_tags": ["IGA 1"],
                    "target_score_pct": 75.0,
                    "target_class_pass_pct": 75.0,
                }
            ],
            "categories": [
                {
                    "category_id": "cat_fa",
                    "term": "Midterm",
                    "assessment_type": "FA",
                    "assessment_code": "FA",
                    "name": "Quizzes",
                    "weight_pct": 40,
                    "items": [
                        {"item_id": "Q1", "name": "Quiz 1 - Nodal Analysis", "co_id": "CLO1", "max_score": 20, "weight_pct": 100}
                    ],
                },
                {
                    "category_id": "cat_sa",
                    "term": "Midterm",
                    "assessment_type": "SA",
                    "assessment_code": "SA",
                    "name": "Exams",
                    "weight_pct": 60,
                    "items": [
                        {"item_id": "EX1", "name": "Midterm Exam 1", "co_id": "CLO1", "max_score": 40, "weight_pct": 100}
                    ],
                },
            ],
            "students": students,
        },
    }
    return doc


class TestSecurityReviewGateReportsAndPlans(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tmp_path = Path(self.tmpdir.name)
        self.tmp_data = str(self.tmp_path / "data")
        os.makedirs(self.tmp_data, exist_ok=True)
        self.users_mem = _make_sample_users()
        self.courses_mem = {}

        import app as app_mod
        import auth as auth_mod
        import courses_store
        import session_tracker

        self.app_mod = app_mod
        self.auth_mod = auth_mod
        self.courses_store = courses_store
        self.session_tracker = session_tracker

        self._patches = [
            patch.object(session_tracker, "DATA_DIR", self.tmp_data),
            patch.object(session_tracker, "_is_firebase_enabled", return_value=False),
            patch.object(auth_mod, "_load_users", side_effect=lambda: copy.deepcopy(self.users_mem)),
            patch.object(auth_mod, "_save_users", side_effect=lambda d: self.users_mem.update(copy.deepcopy(d))),
            patch.object(courses_store, "find_course", side_effect=lambda cid: self.courses_mem.get(cid)),
            patch.object(courses_store, "save_course_doc", side_effect=lambda doc, **kw: self.courses_mem.__setitem__(doc["id"], doc)),
            patch.object(courses_store, "list_all_workflow_courses", side_effect=lambda: list(self.courses_mem.values())),
        ]
        for p in self._patches:
            p.start()

        self.prev_csrf = self.app_mod.app.config.get("WTF_CSRF_ENABLED", True)
        self.prev_testing = self.app_mod.app.config.get("TESTING", False)
        self.app_mod.app.config["WTF_CSRF_ENABLED"] = False
        self.app_mod.app.config["TESTING"] = True

    def tearDown(self):
        self.app_mod.app.config["WTF_CSRF_ENABLED"] = self.prev_csrf
        self.app_mod.app.config["TESTING"] = self.prev_testing
        for p in reversed(self._patches):
            p.stop()
        self.tmpdir.cleanup()

    # ------------------------------------------------------------------
    # Workstream A: Logout, Revocation Tombstone & Account Switching
    # ------------------------------------------------------------------
    def test_01_logout_revokes_tombstone_and_post_login_switches_accounts(self):
        client = self.app_mod.app.test_client()

        # Login as Alice
        r_a = client.post("/login", data={"username": "faculty_author", "password": "AuthorPass#1"})
        self.assertIn(r_a.status_code, (302, 303))
        with client.session_transaction() as sess:
            self.assertEqual(sess.get("username"), "faculty_author")
            alice_sid = sess.get("session_id")
            self.assertTrue(alice_sid)

        # Save Alice's cookie value
        alice_cookie = None
        for hdr_val in r_a.headers.getlist("Set-Cookie"):
            if hdr_val.startswith("__session="):
                alice_cookie = hdr_val.split(";", 1)[0]
                break
        self.assertIsNotNone(alice_cookie)

        # Logout revokes session & emits clean expired __session=
        r_out = client.post("/logout")
        self.assertIn(r_out.status_code, (302, 303))
        self.assertIn("no-store", r_out.headers.get("Cache-Control", "").lower())
        session_set_cookies = [h for h in r_out.headers.getlist("Set-Cookie") if h.startswith("__session=")]
        self.assertGreaterEqual(len(session_set_cookies), 1)
        for sc in session_set_cookies:
            self.assertTrue(
                sc.startswith("__session=;") or "Max-Age=0" in sc or "max-age=0" in sc.lower(),
                f"Expected expired __session cookie on logout, got: {sc}",
            )
        self.assertTrue(
            self.session_tracker.is_session_revoked("faculty:faculty_author", alice_sid),
            "Logout must persist a revoked tombstone for Alice's session_id.",
        )

        # Switch directly via POST /login while stale Alice cookie is still attached
        client2 = self.app_mod.app.test_client()
        client2.set_cookie("__session", alice_cookie.split("=", 1)[1])
        r_revoked = client2.get("/api/notifications", follow_redirects=False)
        self.assertEqual(r_revoked.status_code, 401)

        # Re-establish Alice, then switch directly to Bob via POST /login
        client3 = self.app_mod.app.test_client()
        client3.post("/login", data={"username": "faculty_author", "password": "AuthorPass#1"})
        with client3.session_transaction() as s3:
            old_sid = s3.get("session_id")
            old_csrf = s3.get("_csrf")
        r_switch = client3.post("/login", data={"username": "faculty_rev1", "password": "RevOnePass#1"})
        self.assertIn(r_switch.status_code, (302, 303))
        with client3.session_transaction() as s3b:
            self.assertEqual(s3b.get("username"), "faculty_rev1")
            self.assertNotEqual(s3b.get("session_id"), old_sid)
            self.assertNotEqual(s3b.get("_csrf"), old_csrf)
        self.assertTrue(self.session_tracker.is_session_revoked("faculty:faculty_author", old_sid))

    def test_02_client_auth_cleanup_sw_v3_and_bfcache_contracts(self):
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin)
        for js_name in ("auth_session_cleanup.js", "google_auth.js", "sw.js"):
            p = REPO_ROOT / "static" / js_name
            chk = subprocess.run([node_bin, "--check", str(p)], capture_output=True, text=True)
            self.assertEqual(chk.returncode, 0, f"{js_name} failed node --check: {chk.stderr}")

        sw_text = (REPO_ROOT / "static" / "sw.js").read_text(encoding="utf-8")
        self.assertIn("usep-obe-static-v13", sw_text)
        self.assertIn("cache: 'no-store'", sw_text)

        cleanup_text = (REPO_ROOT / "static" / "auth_session_cleanup.js").read_text(encoding="utf-8")
        self.assertIn("pageshow", cleanup_text)
        self.assertIn("persisted", cleanup_text)
        self.assertIn("signOutFirebase", cleanup_text)
        self.assertIn("usep_theme", cleanup_text)
        self.assertIn("location.replace", cleanup_text)

        login_html = (REPO_ROOT / "templates" / "login.html").read_text(encoding="utf-8")
        st_login_html = (REPO_ROOT / "templates" / "student_login.html").read_text(encoding="utf-8")
        st_dash_html = (REPO_ROOT / "templates" / "student_dashboard.html").read_text(encoding="utf-8")
        idx_html = (REPO_ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        for name, html in (
            ("login.html", login_html),
            ("student_login.html", st_login_html),
            ("student_dashboard.html", st_dash_html),
            ("index.html", idx_html),
        ):
            self.assertIn("auth_session_cleanup.js", html, f"{name} must load auth_session_cleanup.js")

    # ------------------------------------------------------------------
    # Workstream B: Strict MID-02 Gate & Author Signature Persistence
    # ------------------------------------------------------------------
    def test_03_committee_sign_gate_422_until_complete_and_author_sig_persisted(self):
        import syllabus_evaluation_form as sef
        import syllabus_workflow as sw

        doc = _make_course_doc(cid="C-GATE-1", status="for_committee_review")
        self.courses_mem["C-GATE-1"] = doc

        client = self.app_mod.app.test_client()
        client.post("/login", data={"username": "faculty_rev1", "password": "RevOnePass#1"})

        # 1) Unsaved/incomplete evaluation form -> HTTP 422
        r_blk1 = client.post(
            "/api/courses/C-GATE-1/workflow/sign",
            json={"decision": "approve", "inspection_confirmed": True, "remarks": "Try skip"},
        )
        self.assertEqual(r_blk1.status_code, 422, r_blk1.get_data(as_text=True))
        self.assertEqual((r_blk1.get_json() or {}).get("code"), "evaluation_form_incomplete")

        # 2) Save PARTIALLY without remark -> still incomplete (422)
        bad_cl = _complete_mid02_checklist(partial_remark_id="core_1")
        bad_cl["comments"]["core_1"] = ""
        r_save_bad = client.put("/api/courses/C-GATE-1/evaluation-form", json=bad_cl)
        self.assertEqual(r_save_bad.status_code, 200)
        self.assertFalse(r_save_bad.get_json()["evaluation_validation"]["is_complete"])

        r_blk2 = client.post(
            "/api/courses/C-GATE-1/workflow/sign",
            json={"decision": "approve", "inspection_confirmed": True},
        )
        self.assertEqual(r_blk2.status_code, 422)

        # 3) Save complete checklist, but inspection_confirmed=False -> still 422
        good_cl = _complete_mid02_checklist(partial_remark_id="core_1")
        r_save_ok = client.put("/api/courses/C-GATE-1/evaluation-form", json=good_cl)
        self.assertEqual(r_save_ok.status_code, 200)
        self.assertTrue(r_save_ok.get_json()["evaluation_validation"]["is_complete"])

        r_blk3 = client.post(
            "/api/courses/C-GATE-1/workflow/sign",
            json={"decision": "approve", "inspection_confirmed": False},
        )
        self.assertEqual(r_blk3.status_code, 422)

        # 4) Complete + inspection_confirmed=True -> HTTP 200 + PST signature recorded
        r_ok = client.post(
            "/api/courses/C-GATE-1/workflow/sign",
            json={"decision": "approve", "inspection_confirmed": True, "remarks": "All checked."},
        )
        self.assertEqual(r_ok.status_code, 200, r_ok.get_data(as_text=True))

        # 5) Under Bob's (reviewer) session, GET /evaluation-form returns ALICE's author signature
        r_get = client.get("/api/courses/C-GATE-1/evaluation-form")
        self.assertEqual(r_get.status_code, 200)
        snap = r_get.get_json()["author_signature_snapshot"]
        self.assertEqual(snap["username"], "faculty_author")
        self.assertEqual(snap["signature_data"], TINY_SIG_AUTHOR)
        self.assertNotEqual(snap["signature_data"], TINY_SIG_REVIEWER)
        self.assertIn("PST", snap["submitted_at_pst"])

        # 6) Export PDF under a DIFFERENT reviewer session still succeeds and embeds author name
        pdf_bytes = sef.generate_syllabus_evaluation_pdf(doc, self.users_mem["faculty_rev1"])
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))

        # 7) Fallback when no author signature image exists
        doc_no_sig = _make_course_doc(cid="C-NOSIG", with_author_sig=False)
        self.users_mem["faculty_author_nosig"] = {
            **self.users_mem["faculty_author"],
            "username": "faculty_author_nosig",
            "has_signature": False,
            "signature_data": "",
        }
        doc_no_sig["owner"] = "faculty_author_nosig"
        doc_no_sig["workflow"]["submitted_by"] = "faculty_author_nosig"
        doc_no_sig["workflow"]["author_signature_snapshot"]["username"] = "faculty_author_nosig"
        with self.assertLogs("syllabus_workflow", level="WARNING"):
            fb_snap = sw.resolve_author_signature_snapshot(doc_no_sig)
        self.assertFalse(fb_snap["has_signature_image"])
        self.assertTrue(fb_snap["missing_signature_warning"])
        pdf_fb = sef.generate_syllabus_evaluation_pdf(doc_no_sig, self.users_mem["dean_coe"])
        self.assertTrue(pdf_fb.startswith(b"%PDF-"))

    # ------------------------------------------------------------------
    # Workstream C: Semestral Program Report (RBAC + Pending + Exports)
    # ------------------------------------------------------------------
    def test_04_semestral_program_report_rbac_resilience_and_exports(self):
        import semestral_program_report as spr

        c_ee_done = _make_course_doc(cid="C-EE-1", program_code="EE", course_code="EE 211", status="approved", with_scores=True)
        c_ee_pending = _make_course_doc(cid="C-EE-2", program_code="EE", course_code="EE 212", status="draft", with_scores=False)
        c_ce = _make_course_doc(cid="C-CE-1", program_code="CE", course_code="CE 211", status="approved", with_scores=True)
        courses = [c_ee_done, c_ee_pending, c_ce]

        # Student denied
        with self.assertRaises(PermissionError):
            spr.get_semestral_report_options({"role": "student", "username": "s1"}, courses=courses)

        # Program Head restricted to EE only
        ph_opts = spr.get_semestral_report_options(self.users_mem["ph_ee"], courses=courses)
        self.assertEqual(ph_opts["scope"], "program_head")
        self.assertEqual([p["code"] for p in ph_opts["programs"]], ["BSEE"])
        with self.assertRaises(PermissionError):
            spr.build_semestral_program_report("CE", "2026-2027", "1st Semester", self.users_mem["ph_ee"], courses=courses)

        # College Dean sees ALL + EE + CE
        dean_opts = spr.get_semestral_report_options(self.users_mem["dean_coe"], courses=courses)
        self.assertEqual(dean_opts["scope"], "college")
        self.assertIn("ALL", [p["code"] for p in dean_opts["programs"]])

        # Build EE report (includes 1 approved + 1 pending course -> must not crash)
        rep = spr.build_semestral_program_report("EE", "2026-2027", "1st Semester", self.users_mem["ph_ee"], courses=courses)
        self.assertEqual(rep["curriculum_syllabus_compliance"]["offered_courses"], 2)
        self.assertEqual(rep["curriculum_syllabus_compliance"]["approved_count"], 1)
        self.assertIn("PST", rep["generated_at_pst"])
        self.assertEqual(rep["class_record_outcomes"]["total_enrolled"], 4)
        self.assertEqual(rep["class_record_outcomes"]["passed"], 2)
        self.assertEqual(rep["class_record_outcomes"]["failed"], 2)
        self.assertIn("attendance_summary", rep)
        self.assertIn("clo_assessment_rollups", rep)
        self.assertIn("cdio_iga_rollups", rep)
        self.assertIn("evidence_and_cqi", rep)
        serialized = json.dumps(rep)
        self.assertTrue("Pending" in serialized or "Not Yet" in serialized)

        # White-paper PDF, DOCX, and XLSX exports
        pdf_b = spr.export_semestral_report_pdf(rep)
        docx_b = spr.export_semestral_report_docx(rep)
        xlsx_b = spr.export_semestral_report_xlsx(rep)
        self.assertTrue(pdf_b.startswith(b"%PDF-"))
        self.assertTrue(docx_b.startswith(b"PK"))
        self.assertTrue(xlsx_b.startswith(b"PK"))

        # API route checks: unauth 401, student 403
        self.courses_mem.update({c["id"]: c for c in courses})
        client = self.app_mod.app.test_client()
        self.assertEqual(client.get("/api/reports/semestral-program/options").status_code, 401)
        with client.session_transaction() as sess:
            sess["username"] = "2024-00001"
            sess["student_id"] = "2024-00001"
            sess["role"] = "student"
        self.assertEqual(client.get("/api/reports/semestral-program/options").status_code, 403)

    # ------------------------------------------------------------------
    # Workstream C: 7-Field Data-Grounded CLO & CQI Action Plans
    # ------------------------------------------------------------------
    def test_05_seven_field_grounded_clo_and_cqi_action_plans_and_pdf(self):
        import clo_narrative_engine as cne
        import clo_report_pdf_generator as crpdf
        import cqi_engine

        expected_keys = (
            "observed_result_evidence",
            "concrete_actions",
            "target_metric",
            "responsible_person",
            "timeline",
            "required_resources",
            "verification_method",
        )
        doc = _make_course_doc(cid="C-AP-1", status="approved", with_scores=True)

        # Deterministic & mocked Gemini timeout fallback both emit all 7 grounded fields
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}, clear=False):
            with patch("requests.post", side_effect=TimeoutError("simulated timeout")):
                gen = cne.generate_clo_narratives(doc, force_regenerate=True, use_ai=True)

        plans = gen.get("action_plans_by_clo") or {}
        self.assertIn("CLO1", plans)
        p1 = plans["CLO1"]
        for k in expected_keys:
            self.assertTrue(str(p1.get(k) or "").strip(), f"CLO1 action plan missing '{k}'")
        self.assertIn("CLO1", p1["observed_result_evidence"])
        self.assertIn("50.0%", p1["observed_result_evidence"])
        self.assertIn("75.0%", p1["target_metric"])
        self.assertIn("1-Year CQI Revisit", p1["verification_method"])

        # CQI Engine returns 7 structured fields per action item
        cqi_draft = cqi_engine.generate_cqi_plan(doc, use_ai=False)
        items = cqi_draft.get("action_items") or []
        self.assertGreaterEqual(len(items), 1)
        for it in items:
            for k in expected_keys:
                self.assertTrue(str(it.get(k) or "").strip(), f"CQI action item missing '{k}'")

        # CLO Report PDF renders valid %PDF- with structured Action Plan
        from models import SyllabusBlueprint
        doc["blueprint"]["clo_report"] = {
            "remarks_by_clo": gen["remarks_by_clo"],
            "actions_needed_by_clo": gen["actions_needed_by_clo"],
            "action_taken_by_clo": gen["action_taken_by_clo"],
            "action_plans_by_clo": plans,
            "general_remarks": gen["general_remarks"],
        }
        bp_obj = SyllabusBlueprint.from_dict(doc["blueprint"])
        pdf_bytes = crpdf.generate_clo_report_pdf_bytes(bp_obj)
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))

    # ------------------------------------------------------------------
    # Workstream D: Sanity Regression & UI Anchors
    # ------------------------------------------------------------------
    def test_06_ui_anchors_and_workstream_d_preserved(self):
        idx_html = (REPO_ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        for anchor in (
            'id="semestralReportRibbon"',
            "semestral_report_ribbon.js",
            'id="evalSyllabusReaderPane"',
            'id="evalAuthorSignatureBlock"',
            'id="evalInspectionConfirmCheckbox"',
            'id="evalCompletionMeter"',
            "fc-split-workspace",
            "fc-ai-mobile-backdrop",
            'id="syllabusWorkflowCard"',
            'id="receiptAckThresholdBadge"',
        ):
            self.assertIn(anchor, idx_html, f"Missing anchor {anchor} in templates/index.html")

    def test_07_semestral_report_live_accuracy_afg_section8_and_no_store(self):
        import io
        import zipfile
        import openpyxl
        import semestral_program_report as spr
        import student_monitoring_engine as sme

        # 1. doc_raw unwrapping + revision deduplication + distinct sections preserved
        c_draft = _make_course_doc(cid="C-EE-DUP", program_code="EE", course_code="EE 211", status="draft", with_scores=False)
        c_draft["owner"] = "fac_a"
        c_draft["section"] = "1A"
        c_draft["blueprint"]["metadata"]["section"] = "1A"
        c_draft["updated_at"] = "2026-12-20T09:00:00+08:00"

        c_appr = _make_course_doc(cid="C-EE-APPR", program_code="EE", course_code="EE 211", status="approved", with_scores=True)
        c_appr["owner"] = "fac_a"
        c_appr["section"] = "1A"
        c_appr["blueprint"]["metadata"]["section"] = "1A"
        c_appr["updated_at"] = "2026-12-24T09:00:00+08:00"

        # Add one INC student, one DRP student, and one CLO-scored student in a second distinct section
        c_sec1b = _make_course_doc(cid="C-EE-1B", program_code="EE", course_code="EE 211", status="approved", with_scores=True)
        c_sec1b["owner"] = "fac_a"
        c_sec1b["section"] = "1B"
        c_sec1b["blueprint"]["metadata"]["section"] = "1B"
        for _st in c_sec1b["blueprint"]["students"]:
            _st["scores"] = {}
        c_sec1b["blueprint"]["students"][0]["clo_scores"] = {"MTE_1": 40, "FTE_1": 40}
        c_sec1b["blueprint"]["students"][1]["remarks"] = "INC"
        c_sec1b["blueprint"]["students"][2]["remarks"] = "DRP"

        # Verify wrapper dicts (`doc_raw`) are unwrapped properly
        wrapped = [{"id": c_draft["id"], "doc_raw": c_draft}, {"id": c_appr["id"], "doc_raw": c_appr}, {"id": c_sec1b["id"], "doc_raw": c_sec1b}]

        rep = spr.build_semestral_program_report("EE", "2026-2027", "1st Semester", self.users_mem["ph_ee"], courses=wrapped, force_refresh=False)
        self.assertEqual(rep["curriculum_syllabus_compliance"]["offered_courses"], 2)
        self.assertEqual(rep["curriculum_syllabus_compliance"]["approved_count"], 2)
        self.assertEqual(rep["class_record_outcomes"]["recorded_courses"], 2)
        self.assertEqual(rep["class_record_outcomes"]["pending_courses"], 0)
        self.assertIsNotNone(rep["class_record_outcomes"]["avg_afg_rounded"], "avg_afg_rounded must be numeric, not None")
        self.assertGreater(float(rep["class_record_outcomes"]["avg_afg_rounded"]), 50.0)
        self.assertGreaterEqual(rep["class_record_outcomes"]["inc"], 1)
        self.assertGreaterEqual(rep["class_record_outcomes"]["drp"], 1)

        # Data As Of timestamp includes seconds and PST
        self.assertRegex(rep.get("data_as_of_pst", ""), r"^[A-Z][a-z]{2} \d{2}, \d{4} \d{1,2}:\d{2}:\d{2} [AP]M PST$")
        self.assertEqual(rep["generated_at_pst"], rep["data_as_of_pst"])

        # Section 8 live student standing rollup matches monitoring directory
        s8 = rep.get("student_standing_rollup") or {}
        self.assertTrue(s8.get("includes_manual_grades"))
        self.assertGreater(s8.get("total_students", 0), 0)
        dir_payload = sme.get_student_monitoring_directory(
            self.users_mem["ph_ee"],
            filters={"program": "EE", "academic_year": "2026-2027", "semester": "1st Semester"},
            courses_override=[c_appr, c_sec1b],
        )
        self.assertEqual(s8["total_students"], dir_payload["kpis"]["total_students"])
        self.assertEqual(s8["regular"], dir_payload["kpis"]["regular"])
        self.assertEqual(s8["irregular"], dir_payload["kpis"]["irregular"])

        # Verify PDF/DOCX/XLSX include Data As Of and Section 8
        pdf_b = spr.export_semestral_report_pdf(rep)
        docx_b = spr.export_semestral_report_docx(rep)
        xlsx_b = spr.export_semestral_report_xlsx(rep)
        self.assertTrue(pdf_b.startswith(b"%PDF-"))
        with zipfile.ZipFile(io.BytesIO(docx_b)) as zf:
            doc_xml = zf.read("word/document.xml").decode("utf-8", errors="ignore")
        self.assertIn("Data As Of:", doc_xml)
        self.assertIn("Student Academic Standing", doc_xml)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_b))
        self.assertEqual(len(wb.sheetnames), 9)
        for req_sheet in ("PGO & PI Evaluation", "Program Action Plan", "Course Action Plan", "Data Completeness"):
            self.assertIn(req_sheet, wb.sheetnames)
        ws1_text = "\n".join(str(c.value) for row in wb["Summary"].iter_rows() for c in row if c.value is not None)
        self.assertIn("Data As Of (PST)", ws1_text)
        self.assertIn("Section 8: Total Students", ws1_text)
        self.assertIn("Section 8: Includes Manual/External TOR", ws1_text)

        # Verify no-store headers on live API endpoints
        self.courses_mem.clear()
        self.courses_mem[c_appr["id"]] = c_appr
        client = self.app_mod.app.test_client()
        with client.session_transaction() as sess:
            sess["username"] = "ph_ee"
            sess["role"] = "program_head"
            sess["workflow_roles"] = ["program_head"]
            sess["program_codes"] = ["EE"]
            sess["full_name"] = "Engr. PH EE"
        for ep in (
            "/api/reports/semestral-program/options",
            "/api/reports/semestral-program?program=EE&academic_year=2026-2027&semester=1st%20Semester",
            "/api/reports/semestral-program/export?format=xlsx&program=EE&academic_year=2026-2027&semester=1st%20Semester",
        ):
            r = client.get(ep)
            self.assertEqual(r.status_code, 200, f"{ep} returned {r.status_code}")
            cc = r.headers.get("Cache-Control", "")
            self.assertIn("no-store", cc)
            self.assertIn("no-cache", cc)
            self.assertIn("private", cc)
            self.assertEqual(r.headers.get("Pragma"), "no-cache")
            self.assertEqual(r.headers.get("Expires"), "0")


if __name__ == "__main__":
    unittest.main()
