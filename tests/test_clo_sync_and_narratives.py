"""
Isolated unit & integration tests for:
  1. clo_narrative_engine.py: deterministic metrics & narratives (attained, failed with weakest SA,
     zero scores), score_signature change detection, mocked Gemini AI enhancement + timeout fallback,
     and auto_generated_by_clo manual edit preservation.
  2. POST /api/courses/<cid>/clo-report/sync & GET /api/courses/<cid>/clo-report persistence + 409 lock.
  3. Automatic CLO narrative refresh on PATCH /api/courses/<cid>/delta score edits & save_course().
  4. POST /student/google-login (@usep.edu.ph accepted, @gmail.com rejected 403) + student_login/logout hooks.

All tests run inside tempfile.TemporaryDirectory() with USE_FIREBASE=false.
"""

import atexit
import copy
import json
import os
import shutil
import sys
import tempfile
import unittest
from dataclasses import asdict
from unittest.mock import MagicMock, patch

import requests

# Isolate module-import initialization away from production data/
_BOOT_DATA_DIR = tempfile.mkdtemp(prefix="clo_ai_sync_boot_")
atexit.register(lambda: shutil.rmtree(_BOOT_DATA_DIR, ignore_errors=True))
os.environ["USE_FIREBASE"] = "false"
if "config" not in sys.modules:
    os.environ["DATA_DIR"] = _BOOT_DATA_DIR
    os.environ["COURSES_DIR"] = os.path.join(_BOOT_DATA_DIR, "courses")
    os.environ["USERS_JSON_PATH"] = os.path.join(_BOOT_DATA_DIR, "users.json")
    os.environ["STUDENTS_JSON_PATH"] = os.path.join(_BOOT_DATA_DIR, "students.json")
    os.environ["DATABASE_PATH"] = os.path.join(_BOOT_DATA_DIR, "academic_catalog.db")
    os.environ["SECRET_KEY_FILE"] = os.path.join(_BOOT_DATA_DIR, "secret_key")

from werkzeug.security import generate_password_hash

import app as flask_app
import auth
import clo_narrative_engine
import clo_report_workflow
import config
import courses_store
import db_persistence
import sample_syllabus
import student_store


def _make_clo_test_course(
    course_id="c_ai_sync_101",
    owner="faculty_author",
    students=None,
    with_scores=True,
):
    bp_obj = sample_syllabus.get_default_blueprint()
    bp = asdict(bp_obj) if not isinstance(bp_obj, dict) else copy.deepcopy(bp_obj)
    bp["metadata"]["course_code"] = "EE 321"
    bp["metadata"]["course_title"] = "Feedback Control Systems"
    bp["metadata"]["program_code"] = "EE"
    bp["metadata"]["programs"] = ["EE"]
    bp["metadata"]["section"] = "3A"
    bp["metadata"]["semester_ay"] = "1st Semester, A.Y. 2026-2027"
    bp["metadata"]["faculty_name"] = "Engr. Author"
    bp["metadata"]["syllabus_assessment_activities"] = [
        {
            "type": "Summative",
            "code": "SA1",
            "activity": "Quizzes",
            "description": "Problem-solving quizzes on mathematical modeling.",
            "weight_pct": 40.0,
            "clo_aligned": "CLO1, CLO2",
        },
        {
            "type": "Summative",
            "code": "SA2",
            "activity": "Term Examination",
            "description": "Comprehensive written examination.",
            "weight_pct": 60.0,
            "clo_aligned": "CLO1, CLO2",
        },
    ]
    bp["course_outcomes"] = [
        {
            "co_id": "CLO1",
            "description": "Model linear electrical and mechanical systems using transfer functions.",
            "program_outcomes": "PGO a",
            "performance_indicator": "a.1 Apply differential equations to physical systems.",
            "target_score_pct": 75.0,
            "target_class_pass_pct": 50.0,
        },
        {
            "co_id": "CLO2",
            "description": "Analyze time-domain stability and steady-state error.",
            "program_outcomes": "PGO e",
            "performance_indicator": "e.1 Evaluate system transient response.",
            "target_score_pct": 75.0,
            "target_class_pass_pct": 60.0,
        },
    ]
    bp["categories"] = [
        {
            "category_id": "MID_SA1",
            "term": "Midterm",
            "assessment_type": "SA",
            "assessment_code": "SA1",
            "name": "Summative Assessment 1 (Quizzes)",
            "weight_pct": 40.0,
            "items": [
                {
                    "item_id": "Q1",
                    "name": "Quiz 1",
                    "max_score": 20.0,
                    "co_id": "CLO1, CLO2",
                    "weight_pct": 40.0,
                    "clo_points": {"CLO1": 10.0, "CLO2": 10.0},
                }
            ],
        },
        {
            "category_id": "MID_SA2",
            "term": "Midterm",
            "assessment_type": "SA",
            "assessment_code": "SA2",
            "name": "Summative Assessment 2 (Term Examination)",
            "weight_pct": 60.0,
            "items": [
                {
                    "item_id": "MTE",
                    "name": "Midterm Exam",
                    "max_score": 40.0,
                    "co_id": "CLO1, CLO2",
                    "weight_pct": 60.0,
                    "clo_points": {"CLO1": 20.0, "CLO2": 20.0},
                }
            ],
        },
    ]

    if students is not None:
        bp["students"] = students
    elif with_scores:
        # CLO1: all 4 pass (score >= 50% of max -> base50 >= 75%) -> 100% attained
        # CLO2: Q1 passes for 3/4 (75%), MTE passes for 1/4 (25%), overall 1/4 (25%) < 60% -> NOT ATTAINED, weakest SA is Exam (60%)
        bp["students"] = [
            {
                "student_id": "2024-00001",
                "last_name": "Dela Cruz",
                "first_name": "Juan",
                "email": "juan.delacruz@usep.edu.ph",
                "scores": {"Q1__CLO1": 9.0, "MTE__CLO1": 18.0, "Q1__CLO2": 8.0, "MTE__CLO2": 16.0},
                "clo_scores": {"Q1__CLO1": 9.0, "MTE__CLO1": 18.0, "Q1__CLO2": 8.0, "MTE__CLO2": 16.0},
            },
            {
                "student_id": "2024-00002",
                "last_name": "Santos",
                "first_name": "Maria",
                "email": "maria.santos@usep.edu.ph",
                "scores": {"Q1__CLO1": 8.0, "MTE__CLO1": 16.0, "Q1__CLO2": 7.0, "MTE__CLO2": 4.0},
                "clo_scores": {"Q1__CLO1": 8.0, "MTE__CLO1": 16.0, "Q1__CLO2": 7.0, "MTE__CLO2": 4.0},
            },
            {
                "student_id": "2024-00003",
                "last_name": "Reyes",
                "first_name": "Pedro",
                "email": "pedro.reyes@usep.edu.ph",
                "scores": {"Q1__CLO1": 7.0, "MTE__CLO1": 14.0, "Q1__CLO2": 6.0, "MTE__CLO2": 2.0},
                "clo_scores": {"Q1__CLO1": 7.0, "MTE__CLO1": 14.0, "Q1__CLO2": 6.0, "MTE__CLO2": 2.0},
            },
            {
                "student_id": "2024-00004",
                "last_name": "Garcia",
                "first_name": "Ana",
                "email": "ana.garcia@usep.edu.ph",
                "scores": {"Q1__CLO1": 6.0, "MTE__CLO1": 12.0, "Q1__CLO2": 2.0, "MTE__CLO2": 2.0},
                "clo_scores": {"Q1__CLO1": 6.0, "MTE__CLO1": 12.0, "Q1__CLO2": 2.0, "MTE__CLO2": 2.0},
            },
        ]
    else:
        bp["students"] = [
            {
                "student_id": "2024-00001",
                "last_name": "Dela Cruz",
                "first_name": "Juan",
                "email": "juan.delacruz@usep.edu.ph",
                "scores": {},
                "clo_scores": {},
            }
        ]

    bp.pop("clo_report", None)
    bp.get("metadata", {}).pop("course_assessment_plan", None)

    return {
        "id": course_id,
        "owner": owner,
        "authors": [{"username": owner, "full_name": "Engr. Author", "role": "Primary Author"}],
        "course_code": "EE 321",
        "course_title": "Feedback Control Systems",
        "section": "3A",
        "semester_ay": "1st Semester, A.Y. 2026-2027",
        "blueprint": bp,
        "workflow": {
            "status": "approved",
            "approved": True,
            "is_locked": True,
            "dean_approved": True,
            "dean_approved_at": "2026-09-01T08:00:00+08:00",
        },
        "class_record_workflow": {"status": "draft", "is_locked": False},
        "clo_report_workflow": clo_report_workflow.default_clo_report_workflow(owner),
    }


class TestCloSyncAndNarratives(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="clo_ai_sync_test_")
        self.courses_dir = os.path.join(self.tmpdir, "courses")
        self.users_path = os.path.join(self.tmpdir, "users.json")
        self.students_path = os.path.join(self.tmpdir, "students.json")
        self.db_path = os.path.join(self.tmpdir, "academic_catalog.db")
        self.secret_path = os.path.join(self.tmpdir, "secret_key")
        os.makedirs(self.courses_dir, exist_ok=True)

        self.users_seed = {
            "faculty_author": {
                "full_name": "Engr. Author",
                "role": "faculty",
                "workflow_roles": ["review_committee"],
                "program_codes": ["EE"],
                "password_hash": generate_password_hash("Pass1234!"),
                "must_change_password": False,
            },
            "other_faculty": {
                "full_name": "Engr. Other",
                "role": "faculty",
                "workflow_roles": ["review_committee"],
                "program_codes": ["ECE"],
                "password_hash": generate_password_hash("Pass1234!"),
                "must_change_password": False,
            },
        }
        with open(self.users_path, "w", encoding="utf-8") as f:
            json.dump(self.users_seed, f)
        with open(self.students_path, "w", encoding="utf-8") as f:
            json.dump({}, f)

        self.patchers = [
            patch.object(config, "USE_FIREBASE", False),
            patch.object(config, "DATA_DIR", self.tmpdir),
            patch.object(config, "COURSES_DIR", self.courses_dir),
            patch.object(config, "USERS_JSON_PATH", self.users_path),
            patch.object(config, "STUDENTS_JSON_PATH", self.students_path),
            patch.object(config, "DATABASE_PATH", self.db_path),
            patch.object(config, "SECRET_KEY_FILE", self.secret_path),
            patch.object(courses_store, "DATA_DIR", self.tmpdir),
            patch.object(courses_store, "COURSES_BASE_DIR", self.courses_dir),
            patch.object(auth, "DATA_DIR", self.tmpdir),
            patch.object(auth, "USERS_FILE", self.users_path),
            patch.object(auth, "DELETED_USERS_FILE", os.path.join(self.tmpdir, "deleted_users.json")),
            patch.object(student_store, "DATA_DIR", self.tmpdir),
            patch.object(student_store, "STUDENTS_FILE", self.students_path),
            patch.object(student_store, "COURSES_BASE_DIR", self.courses_dir),
            patch.object(db_persistence, "DATA_DIR", self.tmpdir),
            patch.object(db_persistence, "DB_PATH", self.db_path),
            patch.object(db_persistence, "USERS_JSON_PATH", self.users_path),
            patch.object(db_persistence, "STUDENTS_JSON_PATH", self.students_path),
            patch.object(db_persistence, "COURSES_BASE_DIR", self.courses_dir),
        ]
        for p in self.patchers:
            p.start()
        db_persistence.init_db()
        for uname, urec in self.users_seed.items():
            db_persistence.save_user_to_db({"username": uname, **urec})
        self._prev_csrf = flask_app.app.config.get("WTF_CSRF_ENABLED", True)
        flask_app.app.config["TESTING"] = True
        flask_app.app.config["WTF_CSRF_ENABLED"] = False
        self.client = flask_app.app.test_client()

    def tearDown(self):
        flask_app.app.config["WTF_CSRF_ENABLED"] = self._prev_csrf
        for p in reversed(self.patchers):
            p.stop()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _login_faculty(self, username="faculty_author"):
        with self.client.session_transaction() as sess:
            sess["username"] = username
            sess["role"] = "faculty"

    def test_01_deterministic_narratives_attained_failed_and_zero_scores(self):
        doc = _make_clo_test_course(with_scores=True)
        res = clo_narrative_engine.generate_clo_narratives(doc, force_regenerate=True, use_ai=False)

        self.assertEqual(res["generation_source"], "deterministic")
        self.assertEqual(len(res["clo_metrics"]), 2)
        m1, m2 = res["clo_metrics"][0], res["clo_metrics"][1]

        # CLO1 attained (4/4 = 100%)
        self.assertEqual(m1["co_id"], "CLO1")
        self.assertTrue(m1["attained"])
        self.assertEqual(m1["passed_count"], 4)
        self.assertEqual(m1["total_students"], 4)
        self.assertEqual(m1["pass_pct"], 100.0)
        self.assertIn("ATTAINED", res["remarks_by_clo"]["CLO1"])
        self.assertIn("100.0% (4/4 students)", res["remarks_by_clo"]["CLO1"])

        # CLO2 not attained (1/4 = 25% vs 60% target), weakest SA is Exam (60%)
        self.assertEqual(m2["co_id"], "CLO2")
        self.assertFalse(m2["attained"])
        self.assertEqual(m2["passed_count"], 1)
        self.assertEqual(m2["failed_count"], 3)
        self.assertEqual(m2["pass_pct"], 25.0)
        self.assertTrue(any("Exam" in w["label"] for w in m2["weakest_sa_components"]))
        self.assertIn("NOT ATTAINED", res["remarks_by_clo"]["CLO2"])
        self.assertIn("25.0% (1/4 students)", res["remarks_by_clo"]["CLO2"])
        self.assertIn("3 student(s)", res["remarks_by_clo"]["CLO2"])
        self.assertIn("Exam (60%)", res["remarks_by_clo"]["CLO2"])
        self.assertIn("remediation", res["actions_needed_by_clo"]["CLO2"].lower())
        self.assertIn("1 of 2 CLOs attained", res["general_remarks"])

        # Zero scores -> Pending Class Record score encoding...
        doc_zero = _make_clo_test_course(course_id="c_zero", with_scores=False)
        res_zero = clo_narrative_engine.generate_clo_narratives(doc_zero, force_regenerate=True, use_ai=False)
        for m in res_zero["clo_metrics"]:
            self.assertEqual(m["scored_students"], 0)
            self.assertFalse(m["attained"])
            self.assertIn("Pending Class Record score encoding", res_zero["remarks_by_clo"][m["co_id"]])
        self.assertIn("Pending Class Record score encoding", res_zero["general_remarks"])

    def test_02_gemini_ai_enhancement_and_timeout_fallback(self):
        doc = _make_clo_test_course(with_scores=True)

        fake_ai_payload = {
            "remarks_by_clo": {
                "CLO1": "AI-verified ATTAINED (100.0%, 4/4 students) exceeding 50% target.",
                "CLO2": "AI-verified NOT ATTAINED (25.0%, 1/4 students); Exam (60%) was weakest.",
            },
            "actions_needed_by_clo": {
                "CLO1": "AI enrichment: introduce state-space control design exercises.",
                "CLO2": "AI remediation: conduct Routh-Hurwitz & transient response workshops before Exam.",
            },
            "general_remarks": "AI Summary: 1 of 2 CLOs attained; prioritize CLO2 stability remediation.",
        }
        mock_resp = MagicMock()
        mock_resp.ok = True
        mock_resp.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": json.dumps(fake_ai_payload)}]}}]
        }

        with patch("clo_narrative_engine.requests.post", return_value=mock_resp) as post_mock:
            res_ai = clo_narrative_engine.generate_clo_narratives(
                doc,
                force_regenerate=True,
                use_ai=True,
                gemini_api_key="test-fake-gemini-key",
            )
            post_mock.assert_called_once()
            self.assertEqual(post_mock.call_args.kwargs.get("timeout"), 12)
            self.assertEqual(res_ai["generation_source"], "gemini_ai")
            self.assertEqual(res_ai["remarks_by_clo"]["CLO1"], fake_ai_payload["remarks_by_clo"]["CLO1"])
            self.assertEqual(res_ai["actions_needed_by_clo"]["CLO2"], fake_ai_payload["actions_needed_by_clo"]["CLO2"])
            self.assertEqual(res_ai["general_remarks"], fake_ai_payload["general_remarks"])

        # Timeout fallback -> seamless deterministic fallback
        with patch("clo_narrative_engine.requests.post", side_effect=requests.Timeout("timed out")):
            res_fb = clo_narrative_engine.generate_clo_narratives(
                doc,
                force_regenerate=True,
                use_ai=True,
                gemini_api_key="test-fake-gemini-key",
            )
            self.assertEqual(res_fb["generation_source"], "deterministic")
            self.assertIn("ATTAINED", res_fb["remarks_by_clo"]["CLO1"])
            self.assertIn("NOT ATTAINED", res_fb["remarks_by_clo"]["CLO2"])

    def test_03_post_sync_endpoint_persists_and_enforces_lock(self):
        doc = _make_clo_test_course(course_id="c_sync_api", with_scores=True)
        courses_store.save_course_doc(doc)
        self._login_faculty("faculty_author")

        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            resp = self.client.post(
                "/api/courses/c_sync_api/clo-report/sync",
                json={"use_ai": True},
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertTrue(body["success"])
        self.assertEqual(body["generation_source"], "deterministic")
        self.assertTrue(len(body["course_assessment_plan"]) >= 2)
        self.assertEqual(len(body["clo_metrics"]), 2)
        self.assertIn("ATTAINED", body["clo_report"]["remarks_by_clo"]["CLO1"])
        self.assertIn("NOT ATTAINED", body["clo_report"]["remarks_by_clo"]["CLO2"])

        # Verify persisted across reload from SQLite/disk
        reloaded = courses_store.find_course("c_sync_api")
        self.assertIn("ATTAINED", reloaded["blueprint"]["clo_report"]["remarks_by_clo"]["CLO1"])

        # Non-owner gets 403
        self._login_faculty("other_faculty")
        resp_403 = self.client.post("/api/courses/c_sync_api/clo-report/sync", json={})
        self.assertEqual(resp_403.status_code, 403)

        # Locked CLO report gets 409
        self._login_faculty("faculty_author")
        reloaded["clo_report_workflow"]["status"] = "for_program_head"
        courses_store.save_course_doc(reloaded)
        resp_409 = self.client.post("/api/courses/c_sync_api/clo-report/sync", json={})
        self.assertEqual(resp_409.status_code, 409)

    def test_04_delta_score_updates_auto_refresh_while_preserving_manual_edits(self):
        doc = _make_clo_test_course(course_id="c_delta_auto", with_scores=True)
        courses_store.save_course_doc(doc)
        self._login_faculty("faculty_author")

        # Initial sync populates CLO1 & CLO2 with auto_generated_by_clo=True
        sync_resp = self.client.post("/api/courses/c_delta_auto/clo-report/sync", json={"use_ai": False})
        self.assertEqual(sync_resp.status_code, 200)

        # Faculty manually edits CLO1 remark (both explicit flag and text)
        manual_remark = "Faculty custom note: students excelled in block diagram reduction."
        put_resp = self.client.put(
            "/api/courses/c_delta_auto/clo-report",
            json={
                "clo_report": {
                    "remarks_by_clo": {"CLO1": manual_remark},
                    "auto_generated_by_clo": {"CLO1": False},
                }
            },
        )
        self.assertEqual(put_resp.status_code, 200)

        # Now update student scores via PATCH /delta so CLO2 improves from 25% to 100%
        patch_resp = self.client.patch(
            "/api/courses/c_delta_auto/delta",
            json={
                "score_updates": [
                    {"student_id": "2024-00002", "col_key": "MTE__CLO2", "score": 18.0},
                    {"student_id": "2024-00003", "col_key": "MTE__CLO2", "score": 18.0},
                    {"student_id": "2024-00004", "col_key": "Q1__CLO2", "score": 9.0},
                    {"student_id": "2024-00004", "col_key": "MTE__CLO2", "score": 18.0},
                ]
            },
        )
        self.assertEqual(patch_resp.status_code, 200)

        # Fetch GET /clo-report -> CLO1 manual remark MUST be preserved, CLO2 MUST reflect 100% ATTAINED
        get_resp = self.client.get("/api/courses/c_delta_auto/clo-report")
        self.assertEqual(get_resp.status_code, 200)
        data = get_resp.get_json()
        clo_rep = data["clo_report"]
        self.assertEqual(clo_rep["remarks_by_clo"]["CLO1"], manual_remark)
        self.assertFalse(clo_rep["auto_generated_by_clo"]["CLO1"])
        self.assertTrue(clo_rep["auto_generated_by_clo"]["CLO2"])
        self.assertIn("ATTAINED", clo_rep["remarks_by_clo"]["CLO2"])
        self.assertIn("100.0% (4/4 students)", clo_rep["remarks_by_clo"]["CLO2"])

        # Explicit Sync Approved Syllabus regenerates ALL CLOs (including CLO1)
        resync_resp = self.client.post("/api/courses/c_delta_auto/clo-report/sync", json={"use_ai": False})
        self.assertEqual(resync_resp.status_code, 200)
        resync_data = resync_resp.get_json()
        self.assertTrue(resync_data["clo_report"]["auto_generated_by_clo"]["CLO1"])
        self.assertIn("ATTAINED", resync_data["clo_report"]["remarks_by_clo"]["CLO1"])

    def test_05_student_google_login_domain_enforcement_and_session(self):
        doc = _make_clo_test_course(course_id="c_google_stu", with_scores=False)
        courses_store.save_course_doc(doc)

        def _fake_verify(token):
            if token == "valid-usep-token":
                return {
                    "email": "juan.delacruz@usep.edu.ph",
                    "email_verified": True,
                    "name": "Juan Dela Cruz",
                    "sub": "google-uid-1",
                }, None
            if token == "gmail-token":
                return {
                    "email": "juan.delacruz@gmail.com",
                    "email_verified": True,
                    "name": "Juan Gmail",
                }, None
            if token == "unknown-usep-token":
                return {
                    "email": "not.enrolled@usep.edu.ph",
                    "email_verified": True,
                    "name": "Nobody",
                }, None
            return None, "Invalid token."

        mock_establish = MagicMock()

        def _establish_side_effect(profile, auth_provider="password"):
            with flask_app.app.test_request_context():
                pass
            from flask import session as fl_sess
            fl_sess.clear()
            fl_sess["username"] = profile["student_id"]
            fl_sess["student_id"] = profile["student_id"]
            fl_sess["student_name"] = profile.get("full_name") or profile["student_id"]
            fl_sess["role"] = "student"
            fl_sess["email"] = profile.get("email")
            fl_sess["auth_provider"] = auth_provider
            fl_sess["session_id"] = "mock-sess-id-1"
            mock_establish(profile, auth_provider=auth_provider)

        public_with_google = set(auth.PUBLIC_ENDPOINTS) | {"student_google_login"}
        with patch.object(auth, "PUBLIC_ENDPOINTS", public_with_google), \
             patch.object(auth, "verify_usep_google_id_token", _fake_verify, create=True), \
             patch.object(auth, "establish_student_session", _establish_side_effect, create=True):
            # Reject @gmail.com with 403
            r_gmail = self.client.post("/student/google-login", json={"id_token": "gmail-token"})
            self.assertEqual(r_gmail.status_code, 403)
            self.assertIn("usep.edu.ph", r_gmail.get_json()["error"])

            # Reject un-enrolled @usep.edu.ph with 403
            r_unknown = self.client.post("/student/google-login", json={"id_token": "unknown-usep-token"})
            self.assertEqual(r_unknown.status_code, 403)

            # Accept enrolled @usep.edu.ph student
            r_ok = self.client.post(
                "/student/google-login",
                json={"id_token": "valid-usep-token", "next": "/student/dashboard"},
            )
            self.assertEqual(r_ok.status_code, 200)
            ok_body = r_ok.get_json()
            self.assertTrue(ok_body["success"])
            self.assertEqual(ok_body["redirect"], "/student/dashboard")
            self.assertEqual(ok_body["student"]["student_id"], "2024-00001")
            mock_establish.assert_called_once()
            self.assertEqual(mock_establish.call_args.kwargs.get("auth_provider"), "google")

            with self.client.session_transaction() as sess:
                self.assertEqual(sess.get("role"), "student")
                self.assertEqual(sess.get("student_id"), "2024-00001")
                self.assertEqual(sess.get("auth_provider"), "google")

        # Verify student_login signed_out_elsewhere banner & student_logout session cleanup
        fake_tracker = MagicMock()
        with patch.dict(sys.modules, {"session_tracker": fake_tracker}):
            r_out = self.client.get("/student/logout")
            self.assertEqual(r_out.status_code, 302)
            fake_tracker.remove_session.assert_called_once_with("student:2024-00001", "mock-sess-id-1")

        r_elsewhere = self.client.get("/student/login?reason=signed_out_elsewhere")
        self.assertEqual(r_elsewhere.status_code, 200)
        self.assertIn(b"signed out", r_elsewhere.data.lower())


if __name__ == "__main__":
    unittest.main()
