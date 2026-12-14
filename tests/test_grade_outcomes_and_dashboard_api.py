"""
Non-destructive tests for Grade Outcome Classification (Passed, Failed, Dropped, Incomplete),
12-bracket Transmuted Grade Distribution, delta persistence of `grade_status: INC/DRP`,
`_calculate_single_student_performance()`, and 3-tier RBAC on `GET /api/dashboard/grade-outcomes`.

All tests run in isolated tempfile.TemporaryDirectory() with USE_FIREBASE=false.
"""

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from werkzeug.security import generate_password_hash

import app as flask_app
import auth
import config
import courses_store
import db_persistence
import grade_analytics_engine
import models
import student_store


def _make_course(
    cid: str,
    course_code: str,
    program_code: str,
    owner: str,
    faculty_name: str,
    students: list,
    section: str = "A",
) -> dict:
    return {
        "id": cid,
        "course_id": cid,
        "owner": owner,
        "authors": [owner],
        "course_code": course_code,
        "course_title": f"Title for {course_code}",
        "section": section,
        "semester_ay": "1st Semester, A.Y. 2026-2027",
        "workflow": {
            "status": "approved",
            "approval_stage": "approved",
            "approved": True,
            "is_locked": True,
            "dean_approved": True,
            "signatures": [],
            "history": [],
        },
        "class_record_workflow": {"status": "draft", "cycle": 1},
        "blueprint": {
            "metadata": {
                "course_code": course_code,
                "course_title": f"Title for {course_code}",
                "section": section,
                "program_code": program_code,
                "programs": [program_code],
                "semester_ay": "1st Semester, A.Y. 2026-2027",
                "passing_percentage": 75.0,
                "midterm_weight": 50.0,
                "finals_weight": 50.0,
                "grading_system_type": "two_term",
                "faculty_name": faculty_name,
            },
            "course_outcomes": [
                {"co_id": "CLO1", "description": "Analyze principles"},
                {"co_id": "CLO2", "description": "Solve systems"},
            ],
            "categories": [
                {
                    "category_id": "MID_SA1",
                    "term": "Midterm",
                    "assessment_type": "SA",
                    "assessment_code": "SA1",
                    "name": "Midterm Exam",
                    "weight_pct": 100.0,
                    "items": [
                        {
                            "item_id": "Q1",
                            "name": "Midterm",
                            "max_score": 100.0,
                            "co_id": "CLO1",
                            "weight_pct": 100.0,
                            "clo_points": {"CLO1": 100.0},
                        }
                    ],
                },
                {
                    "category_id": "FIN_SA2",
                    "term": "Finals",
                    "assessment_type": "SA",
                    "assessment_code": "SA2",
                    "name": "Final Exam",
                    "weight_pct": 100.0,
                    "items": [
                        {
                            "item_id": "FE1",
                            "name": "Finals",
                            "max_score": 100.0,
                            "co_id": "CLO2",
                            "weight_pct": 100.0,
                            "clo_points": {"CLO2": 100.0},
                        }
                    ],
                },
            ],
            "students": students,
            "class_record_initialized": True,
            "removed_student_ids": [],
        },
    }


def _student_with_score(sid: str, raw_score: float, **extra) -> dict:
    st = {
        "student_id": sid,
        "last_name": "Student",
        "first_name": sid,
        "name": f"Student, {sid}",
        "scores": {
            "Q1__CLO1": raw_score,
            "Q1": raw_score,
            "FE1__CLO2": raw_score,
            "FE1": raw_score,
        },
        "clo_scores": {
            "Q1__CLO1": raw_score,
            "FE1__CLO2": raw_score,
        },
    }
    st.update(extra)
    return st


class TestGradeOutcomesAndDashboardApi(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_data = self.tmpdir.name
        self.tmp_db = os.path.join(self.tmp_data, "test_grade_outcomes.db")
        self.tmp_students = os.path.join(self.tmp_data, "students.json")
        self.tmp_courses = os.path.join(self.tmp_data, "courses")
        self.tmp_users = os.path.join(self.tmp_data, "users.json")
        os.makedirs(self.tmp_courses, exist_ok=True)

        with open(self.tmp_students, "w", encoding="utf-8") as f:
            json.dump({}, f)
        with open(self.tmp_users, "w", encoding="utf-8") as f:
            json.dump({}, f)

        self.patches = [
            patch.object(config, "USE_FIREBASE", False),
            patch.object(config, "DATA_DIR", self.tmp_data),
            patch.object(config, "DATABASE_PATH", self.tmp_db),
            patch.object(config, "COURSES_DIR", self.tmp_courses),
            patch.object(config, "STUDENTS_JSON_PATH", self.tmp_students),
            patch.object(config, "USERS_JSON_PATH", self.tmp_users),
            patch.object(db_persistence, "DATA_DIR", self.tmp_data),
            patch.object(db_persistence, "DB_PATH", self.tmp_db),
            patch.object(db_persistence, "COURSES_BASE_DIR", self.tmp_courses),
            patch.object(db_persistence, "STUDENTS_JSON_PATH", self.tmp_students),
            patch.object(db_persistence, "USERS_JSON_PATH", self.tmp_users),
            patch.object(courses_store, "DATA_DIR", self.tmp_data),
            patch.object(courses_store, "COURSES_BASE_DIR", self.tmp_courses),
            patch.object(student_store, "DATA_DIR", self.tmp_data),
            patch.object(student_store, "STUDENTS_FILE", self.tmp_students),
            patch.object(student_store, "COURSES_BASE_DIR", self.tmp_courses),
            patch.object(auth, "DATA_DIR", self.tmp_data),
            patch.object(auth, "USERS_FILE", self.tmp_users),
        ]
        for p in self.patches:
            p.start()

        flask_app.app.config["TESTING"] = True
        self.client = flask_app.app.test_client()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmpdir.cleanup()

    def _seed_users(self):
        pw = generate_password_hash("pass123")
        users = {
            "faculty_ee1": {
                "username": "faculty_ee1",
                "full_name": "Engr. EE One",
                "role": "faculty",
                "workflow_roles": [],
                "program_codes": ["EE"],
                "password_hash": pw,
            },
            "faculty_ee2": {
                "username": "faculty_ee2",
                "full_name": "Engr. EE Two",
                "role": "faculty",
                "workflow_roles": [],
                "program_codes": ["EE"],
                "password_hash": pw,
            },
            "faculty_ce1": {
                "username": "faculty_ce1",
                "full_name": "Engr. CE One",
                "role": "faculty",
                "workflow_roles": [],
                "program_codes": ["CE"],
                "password_hash": pw,
            },
            "ph_ee": {
                "username": "ph_ee",
                "full_name": "Engr. PH EE",
                "role": "program_head",
                "workflow_roles": ["program_head"],
                "program_codes": ["EE"],
                "password_hash": pw,
            },
            "qa_head_user": {
                "username": "qa_head_user",
                "full_name": "Dr. QA Head",
                "role": "qa_head",
                "workflow_roles": ["qa_head"],
                "program_codes": ["*"],
                "password_hash": pw,
            },
            "assoc_dean_user": {
                "username": "assoc_dean_user",
                "full_name": "Dr. Assoc Dean",
                "role": "associate_dean",
                "workflow_roles": ["associate_dean"],
                "program_codes": ["*"],
                "password_hash": pw,
            },
            "dean_user": {
                "username": "dean_user",
                "full_name": "Dr. College Dean",
                "role": "dean",
                "workflow_roles": ["dean"],
                "program_codes": ["*"],
                "password_hash": pw,
            },
            "student_u1": {
                "username": "student_u1",
                "full_name": "Student One",
                "role": "student",
                "student_id": "2026-00001",
                "password_hash": pw,
            },
        }
        auth._save_users(users)
        return users

    def _login(self, username: str):
        with self.client.session_transaction() as sess:
            sess["username"] = username

    def test_01_special_status_normalization_and_classification(self):
        self.assertEqual(models.normalize_student_special_status({"grade_status": "inc"}), "INC")
        self.assertEqual(models.normalize_student_special_status({"status": "Incomplete"}), "INC")
        self.assertEqual(models.normalize_student_special_status({"remarks": "DRP"}), "DRP")
        self.assertEqual(models.normalize_student_special_status({"remark": "drop"}), "DRP")
        self.assertEqual(models.normalize_student_special_status({"transmuted_grade": "Dropped"}), "DRP")
        self.assertEqual(models.normalize_student_special_status({"remarks": "PASSED"}), "")
        self.assertEqual(models.normalize_student_special_status({"remarks": "FAILED"}), "")

        doc = _make_course("C_NORM", "EE 201", "EE", "faculty_ee1", "Engr. EE One", [])
        cats = doc["blueprint"]["categories"]
        meta = doc["blueprint"]["metadata"]

        # 49/100 raw -> AFG = 74.5 -> rounded 75 -> 3.00 Passed
        st_pass = _student_with_score("S1", 49.0)
        res_pass = models.compute_student_afg_fields(st_pass, cats, meta)
        self.assertEqual(res_pass["afg"], 74.5)
        self.assertEqual(res_pass["afg_rounded"], 75)
        self.assertEqual(res_pass["transmuted_grade"], "3.00")
        self.assertTrue(res_pass["passed"])
        self.assertEqual(res_pass["outcome_category"], "passed")
        self.assertEqual(res_pass["grade_status"], "")

        # 48/100 raw -> AFG = 74.0 -> rounded 74 -> 5.00 Failed
        st_fail = _student_with_score("S2", 48.0)
        res_fail = models.compute_student_afg_fields(st_fail, cats, meta)
        self.assertEqual(res_fail["afg_rounded"], 74)
        self.assertEqual(res_fail["transmuted_grade"], "5.00")
        self.assertFalse(res_fail["passed"])
        self.assertEqual(res_fail["outcome_category"], "failed")

        # Low score + INC -> Incomplete (NEVER 5.00 Failed)
        st_inc = _student_with_score("S3", 0.0, grade_status="Incomplete")
        res_inc = models.compute_student_afg_fields(st_inc, cats, meta)
        self.assertEqual(res_inc["afg_rounded"], 50)
        self.assertEqual(res_inc["transmuted_grade"], "INC")
        self.assertEqual(res_inc["grade_status"], "INC")
        self.assertFalse(res_inc["passed"])
        self.assertEqual(res_inc["outcome_category"], "incomplete")

        # High score + DRP -> Dropped (NEVER 1.00 Passed or 5.00 Failed)
        st_drp = _student_with_score("S4", 100.0, remarks="Dropped")
        res_drp = models.compute_student_afg_fields(st_drp, cats, meta)
        self.assertEqual(res_drp["afg_rounded"], 100)
        self.assertEqual(res_drp["transmuted_grade"], "DRP")
        self.assertEqual(res_drp["grade_status"], "DRP")
        self.assertFalse(res_drp["passed"])
        self.assertEqual(res_drp["outcome_category"], "dropped")

    def test_02_summarize_course_outcomes_12_brackets_without_cached_afg(self):
        # Raw scores -> Base-50 AFG = 50 + 0.5 * raw
        students = [
            _student_with_score("S_100", 96.0),  # AFG 98 -> 1.00
            _student_with_score("S_125", 92.0),  # AFG 96 -> 1.25
            _student_with_score("S_150", 86.0),  # AFG 93 -> 1.50
            _student_with_score("S_175", 80.0),  # AFG 90 -> 1.75
            _student_with_score("S_200", 74.0),  # AFG 87 -> 2.00
            _student_with_score("S_225", 68.0),  # AFG 84 -> 2.25
            _student_with_score("S_250", 62.0),  # AFG 81 -> 2.50
            _student_with_score("S_275", 56.0),  # AFG 78 -> 2.75
            _student_with_score("S_300", 49.0),  # AFG 74.5 -> 75 -> 3.00
            _student_with_score("S_500", 40.0),  # AFG 70 -> 5.00
            _student_with_score("S_INC", 20.0, grade_status="INC"),
            _student_with_score("S_DRP", 10.0, status="DRP"),
        ]
        # Confirm no cached afg_rounded / transmuted_grade on raw input
        for s in students:
            self.assertNotIn("afg_rounded", s)
            self.assertNotIn("transmuted_grade", s)

        doc = _make_course("C_12B", "EE 301", "EE", "faculty_ee1", "Engr. EE One", students)
        summary = grade_analytics_engine.summarize_course_grade_outcomes(doc)

        self.assertEqual(summary["total_students"], 12)
        self.assertEqual(summary["passed"]["count"], 9)
        self.assertEqual(summary["failed"]["count"], 1)
        self.assertEqual(summary["incomplete"]["count"], 1)
        self.assertEqual(summary["dropped"]["count"], 1)
        self.assertEqual(
            summary["passed"]["count"]
            + summary["failed"]["count"]
            + summary["dropped"]["count"]
            + summary["incomplete"]["count"],
            summary["total_students"],
        )

        brackets = [b["bracket"] for b in summary["distribution"]]
        self.assertEqual(
            brackets,
            ["1.00", "1.25", "1.50", "1.75", "2.00", "2.25", "2.50", "2.75", "3.00", "5.00", "INC", "DRP"],
        )
        self.assertEqual(sum(b["count"] for b in summary["distribution"]), 12)
        for b in summary["distribution"]:
            self.assertEqual(b["count"], 1)

        # Verify UW maps to 5.00 bracket (failed)
        self.assertEqual(
            grade_analytics_engine._resolve_bracket(
                {"outcome_category": "failed", "transmuted_grade": "UW", "passed": False}
            ),
            "5.00",
        )

    def test_03_delta_patch_persists_inc_drp_and_performance_helper(self):
        self._seed_users()
        doc = _make_course(
            "C_DELTA",
            "EE 310",
            "EE",
            "faculty_ee1",
            "Engr. EE One",
            [
                _student_with_score("2026-00001", 30.0),  # 65.0 -> 5.00 unless INC
                _student_with_score("2026-00002", 90.0),  # 95.0 -> 1.25 unless DRP
                _student_with_score("2026-00003", 49.0),  # 74.5 -> 75 -> 3.00
            ],
        )
        courses_store.save_course_doc(doc)
        self._login("faculty_ee1")

        resp = self.client.patch(
            "/api/courses/C_DELTA/delta",
            json={
                "students_patch": [
                    {"student_index": 0, "grade_status": "INC"},
                    {"student_index": 1, "grade_status": "DRP"},
                ]
            },
        )
        self.assertEqual(resp.status_code, 200)
        reloaded = courses_store.find_course("C_DELTA")
        st0, st1, st2 = reloaded["blueprint"]["students"]

        self.assertEqual(st0["grade_status"], "INC")
        self.assertEqual(st0["transmuted_grade"], "INC")
        self.assertEqual(st0["afg"], 65.0)
        self.assertEqual(st0["afg_rounded"], 65)

        self.assertEqual(st1["grade_status"], "DRP")
        self.assertEqual(st1["transmuted_grade"], "DRP")
        self.assertEqual(st1["afg"], 95.0)
        self.assertEqual(st1["afg_rounded"], 95)

        self.assertEqual(st2["transmuted_grade"], "3.00")
        self.assertNotIn("grade_status", st2)

        # Verify _calculate_single_student_performance reflects INC & DRP
        bp = reloaded["blueprint"]
        ttable = models.build_transmutation_table(75.0)
        perf0 = flask_app._calculate_single_student_performance(
            st0, bp["categories"], bp["course_outcomes"], bp["metadata"], ttable, 75.0, "C_DELTA"
        )
        self.assertEqual(perf0["transmuted_grade"], "INC")
        self.assertFalse(perf0["passed"])
        self.assertEqual(perf0["status"], "INCOMPLETE")

        perf1 = flask_app._calculate_single_student_performance(
            st1, bp["categories"], bp["course_outcomes"], bp["metadata"], ttable, 75.0, "C_DELTA"
        )
        self.assertEqual(perf1["transmuted_grade"], "DRP")
        self.assertFalse(perf1["passed"])
        self.assertEqual(perf1["status"], "DROPPED")

        # Verify clearing grade_status reverts transmuted_grade back to numeric
        resp_clear = self.client.patch(
            "/api/courses/C_DELTA/delta",
            json={"students_patch": [{"student_index": 0, "grade_status": ""}]},
        )
        self.assertEqual(resp_clear.status_code, 200)
        reloaded2 = courses_store.find_course("C_DELTA")
        self.assertEqual(reloaded2["blueprint"]["students"][0]["transmuted_grade"], "5.00")

    def test_04_dashboard_api_rbac_3_tiers_and_filters(self):
        self._seed_users()

        c_ee1 = _make_course(
            "CID_EE1",
            "EE 101",
            "EE",
            "faculty_ee1",
            "Engr. EE One",
            [
                _student_with_score("E1", 90.0),                  # Passed (1.25)
                _student_with_score("E2", 49.0),                  # Passed (3.00)
                _student_with_score("E3", 20.0, grade_status="INC"),  # INC
            ],
            section="EE 1A",
        )
        c_ee2 = _make_course(
            "CID_EE2",
            "EE 202",
            "EE",
            "faculty_ee2",
            "Engr. EE Two",
            [
                _student_with_score("E4", 30.0),                  # Failed (5.00)
                _student_with_score("E5", 80.0, grade_status="DRP"),  # DRP
            ],
            section="EE 2A",
        )
        c_ce1 = _make_course(
            "CID_CE1",
            "CE 101",
            "CE",
            "faculty_ce1",
            "Engr. CE One",
            [
                _student_with_score("C1", 96.0),                  # Passed (1.00)
                _student_with_score("C2", 40.0),                  # Failed (5.00)
            ],
            section="CE 1A",
        )
        for doc in (c_ee1, c_ee2, c_ce1):
            courses_store.save_course_doc(doc)

        # 1. Unauthenticated -> 401
        r_unauth = self.client.get("/api/dashboard/grade-outcomes")
        self.assertEqual(r_unauth.status_code, 401)

        # 2. Student -> 403
        self._login("student_u1")
        r_stu = self.client.get("/api/dashboard/grade-outcomes")
        self.assertEqual(r_stu.status_code, 403)

        # 3. Faculty -> strictly own courses only, cannot select program
        self._login("faculty_ee1")
        r_fac = self.client.get("/api/dashboard/grade-outcomes?program=CE")
        self.assertEqual(r_fac.status_code, 200)
        d_fac = r_fac.get_json()
        self.assertTrue(d_fac["success"])
        self.assertEqual(d_fac["scope"]["scope_tier"], "faculty")
        self.assertFalse(d_fac["scope"]["can_select_program"])
        self.assertEqual([c["course_id"] for c in d_fac["courses_breakdown"]], ["CID_EE1"])
        self.assertEqual(d_fac["summary"]["total_students"], 3)
        self.assertEqual(d_fac["summary"]["passed"]["count"], 2)
        self.assertEqual(d_fac["summary"]["incomplete"]["count"], 1)
        self.assertEqual(d_fac["summary"]["failed"]["count"], 0)
        # Attempting to query another faculty's course_id returns empty breakdown
        r_fac_other = self.client.get("/api/dashboard/grade-outcomes?course_id=CID_EE2")
        self.assertEqual(r_fac_other.status_code, 200)
        self.assertEqual(r_fac_other.get_json()["summary"]["total_students"], 0)

        # 4. Program Head (EE) -> locked to BSEE, sees EE1 + EE2, never CE
        self._login("ph_ee")
        r_ph = self.client.get("/api/dashboard/grade-outcomes?program=BSCE")
        self.assertEqual(r_ph.status_code, 200)
        d_ph = r_ph.get_json()
        self.assertEqual(d_ph["scope"]["scope_tier"], "program")
        self.assertFalse(d_ph["scope"]["can_select_program"])
        self.assertEqual(d_ph["scope"]["locked_program"], "BSEE")
        self.assertEqual({c["course_id"] for c in d_ph["courses_breakdown"]}, {"CID_EE1", "CID_EE2"})
        self.assertEqual(d_ph["summary"]["total_students"], 5)
        self.assertEqual(d_ph["summary"]["passed"]["count"], 2)
        self.assertEqual(d_ph["summary"]["failed"]["count"], 1)
        self.assertEqual(d_ph["summary"]["incomplete"]["count"], 1)
        self.assertEqual(d_ph["summary"]["dropped"]["count"], 1)

        # 5. College Oversight (qa_head, associate_dean, dean) -> all programs + filters
        for role_user in ("qa_head_user", "assoc_dean_user", "dean_user"):
            self._login(role_user)
            r_col = self.client.get("/api/dashboard/grade-outcomes")
            self.assertEqual(r_col.status_code, 200)
            d_col = r_col.get_json()
            self.assertEqual(d_col["scope"]["scope_tier"], "college")
            self.assertTrue(d_col["scope"]["can_select_program"])
            self.assertEqual(
                {c["course_id"] for c in d_col["courses_breakdown"]},
                {"CID_EE1", "CID_EE2", "CID_CE1"},
            )
            self.assertEqual(d_col["summary"]["total_students"], 7)
            self.assertEqual(d_col["summary"]["passed"]["count"], 3)
            self.assertEqual(d_col["summary"]["failed"]["count"], 2)
            self.assertEqual(d_col["summary"]["incomplete"]["count"], 1)
            self.assertEqual(d_col["summary"]["dropped"]["count"], 1)
            self.assertEqual(len(d_col["distribution"]), 12)
            self.assertEqual(sum(b["count"] for b in d_col["distribution"]), 7)

        # Program filter + course_id filter for college oversight
        self._login("dean_user")
        r_ce = self.client.get("/api/dashboard/grade-outcomes?program=BSCE")
        d_ce = r_ce.get_json()
        self.assertEqual([c["course_id"] for c in d_ce["courses_breakdown"]], ["CID_CE1"])
        self.assertEqual(d_ce["summary"]["total_students"], 2)

        r_single = self.client.get("/api/dashboard/grade-outcomes?program=BSEE&course_id=CID_EE2")
        d_single = r_single.get_json()
        self.assertEqual([c["course_id"] for c in d_single["courses_breakdown"]], ["CID_EE2"])
        self.assertEqual({c["course_id"] for c in d_single["available_courses"]}, {"CID_EE1", "CID_EE2"})
        self.assertEqual(d_single["summary"]["total_students"], 2)
        self.assertEqual(d_single["summary"]["failed"]["count"], 1)
        self.assertEqual(d_single["summary"]["dropped"]["count"], 1)


if __name__ == "__main__":
    unittest.main()
