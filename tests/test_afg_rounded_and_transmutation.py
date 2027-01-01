"""
Non-destructive tests for exact half-up AFG rounding, AFG (Final, Rounded),
Excel consolidation column shifts & VLOOKUP, courses_store persistence,
and Student Portal API performance + Exit Survey masking.

All tests run in isolated tempfile.TemporaryDirectory() with USE_FIREBASE=false.
"""

import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import openpyxl
from openpyxl.utils import get_column_letter

import app as flask_app
import auth
import config
import courses_store
import db_persistence
import excel_generator
import models
import student_store


def _build_course_doc(
    cid: str,
    q1_score: float,
    fe1_score: float,
    owner: str = "faculty_tano",
    student_id: str = "2026-00011",
    passing_pct: float = 75.0,
    grading_system_type: str = "two_term",
    class_record_status: str = "draft",
):
    return {
        "id": cid,
        "course_id": cid,
        "owner": owner,
        "course_code": "EE 315",
        "course_title": "Power System Analysis",
        "section": "BSEE 3A",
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
        "class_record_workflow": {"status": class_record_status, "cycle": 1},
        "blueprint": {
            "metadata": {
                "course_code": "EE 315",
                "course_title": "Power System Analysis",
                "section": "BSEE 3A",
                "program_code": "EE",
                "semester_ay": "1st Semester, A.Y. 2026-2027",
                "passing_percentage": passing_pct,
                "midterm_weight": 50.0,
                "finals_weight": 50.0,
                "grading_system_type": grading_system_type,
                "faculty_name": "Engr. Test Faculty",
                "program_head": "Engr. Program Head",
            },
            "course_outcomes": [
                {"co_id": "CLO1", "description": "Analyze network theorems"},
                {"co_id": "CLO2", "description": "Solve transient responses"},
            ],
            "categories": [
                {
                    "category_id": "MID_SA1",
                    "term": "Midterm",
                    "assessment_type": "SA",
                    "assessment_code": "SA1",
                    "name": "Quizzes",
                    "weight_pct": 100.0,
                    "items": [
                        {
                            "item_id": "Q1",
                            "name": "Quiz 1",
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
                            "name": "Final Exam",
                            "max_score": 100.0,
                            "co_id": "CLO2",
                            "weight_pct": 100.0,
                            "clo_points": {"CLO2": 100.0},
                        }
                    ],
                },
            ],
            "students": [
                {
                    "student_id": student_id,
                    "last_name": "Reyes",
                    "first_name": "Ana",
                    "name": "Reyes, Ana",
                    "program_year": "BSEE 3A",
                    "scores": {
                        "Q1__CLO1": q1_score,
                        "Q1": q1_score,
                        "FE1__CLO2": fe1_score,
                        "FE1": fe1_score,
                    },
                    "clo_scores": {
                        "Q1__CLO1": q1_score,
                        "FE1__CLO2": fe1_score,
                    },
                }
            ],
            "class_record_initialized": True,
            "removed_student_ids": [],
        },
    }


class TestAfgRoundedAndTransmutation(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_data = self.tmpdir.name
        self.tmp_db = os.path.join(self.tmp_data, "test_afg.db")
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

    def test_01_half_up_rounding_and_transmutation_boundaries(self):
        cases = [
            (74.49, 74, "5.00", False),
            (74.50, 75, "3.00", True),
            (76.50, 77, "2.75", True),
            (79.50, 80, "2.50", True),
            (97.50, 98, "1.00", True),
            (49.50, 50, "5.00", False),
            (49.49, 49, "UW", False),
        ]
        for afg_val, exp_rnd, exp_gp, exp_passed in cases:
            with self.subTest(afg=afg_val):
                self.assertEqual(models.round_afg_half_up(afg_val), exp_rnd)
                rnd, gp, passed = models.transmute_from_afg(afg_val)
                self.assertEqual(rnd, exp_rnd)
                self.assertEqual(gp, exp_gp)
                self.assertEqual(passed, exp_passed)

        # Also check /api/transmutation consistency when optional afg is passed
        fac_user = {
            "username": "faculty_tano",
            "full_name": "Engr. Test Faculty",
            "role": "faculty",
            "workflow_roles": ["faculty"],
            "can_access_faculty_tools": True,
            "must_change_password": False,
        }
        with patch("auth.current_user", return_value=fac_user), \
             patch("app.current_user", return_value=fac_user):
            res = self.client.post(
                "/api/transmutation",
                json={"passing_percentage": 75.0, "afg": 74.50},
            )
        self.assertEqual(res.status_code, 200)
        payload = res.get_json()
        self.assertEqual(payload["afg_rounded"], 75)
        self.assertEqual(payload["transmuted_grade"], "3.00")
        self.assertTrue(payload["passed"])

    def test_02_excel_generator_afg_rounded_column_and_downstream_shifts(self):
        doc = _build_course_doc("c_xl_afg_1", q1_score=48.98, fe1_score=48.98)
        xlsx_bytes = excel_generator.generate_class_record_workbook(doc["blueprint"])
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
        ws = wb["EE 315_BSEE 3A"]

        # Find AFG column in row 8
        afg_col = None
        for col_idx in range(1, ws.max_column + 1):
            if ws.cell(row=8, column=col_idx).value == "AVERAGE FINAL GRADE":
                afg_col = col_idx
                break
        self.assertIsNotNone(afg_col, "AVERAGE FINAL GRADE header must exist")

        afg_rnd_col = afg_col + 1
        fin_col = afg_col + 2
        rem_col = afg_col + 3

        self.assertEqual(ws.cell(row=13, column=afg_col).value, "AFG")
        self.assertEqual(ws.cell(row=8, column=afg_rnd_col).value, "AFG (Final, Rounded)")
        self.assertEqual(ws.cell(row=13, column=afg_rnd_col).value, "AFG (Rounded)")
        self.assertEqual(ws.column_dimensions[get_column_letter(afg_rnd_col)].width, 14.5)
        self.assertEqual(ws.cell(row=8, column=fin_col).value, "GRADES")
        self.assertEqual(ws.cell(row=13, column=fin_col).value, "FINAL")
        self.assertEqual(ws.cell(row=8, column=rem_col).value, "REMARKS")

        afg_let = get_column_letter(afg_col)
        afg_rnd_let = get_column_letter(afg_rnd_col)
        fin_let = get_column_letter(fin_col)
        rem_let = get_column_letter(rem_col)

        # Student row 18 formulas
        self.assertEqual(ws.cell(row=18, column=afg_col).number_format, "0.00")
        c_afg_rnd = ws.cell(row=18, column=afg_rnd_col)
        self.assertEqual(c_afg_rnd.value, f'=IF({afg_let}18="","",ROUND({afg_let}18,0))')
        self.assertEqual(c_afg_rnd.number_format, "0")

        vlookup_formula = str(ws.cell(row=18, column=fin_col).value or "")
        self.assertIn(f"VLOOKUP({afg_rnd_let}18,", vlookup_formula)
        self.assertIn(",2,TRUE)", vlookup_formula)

        rem_formula = str(ws.cell(row=18, column=rem_col).value or "")
        self.assertIn(f'{fin_let}18>3', rem_formula)
        self.assertIn('"FAILED","PASSED"', rem_formula)

        # Verify VLOOKUP target cells match lookup table (0 -> UW, 50 -> 5.00, 75 -> 3.00, 98 -> 1.00)
        import re as _re
        lk_part = _re.search(r"VLOOKUP\([^,]+,([^,]+),", vlookup_formula).group(1)  # e.g. "$AL$7:$AM$17"
        lk_start_let = lk_part.split(":")[0].replace("$", "").rstrip("0123456789")
        lk_end_let = lk_part.split(":")[1].replace("$", "").rstrip("0123456789")
        lk_start_col = excel_generator.openpyxl_col_idx(lk_start_let)
        lk_end_col = excel_generator.openpyxl_col_idx(lk_end_let)
        self.assertEqual(ws.cell(row=7, column=lk_start_col).value, 0)
        self.assertEqual(ws.cell(row=7, column=lk_end_col).value, "UW")
        self.assertEqual(ws.cell(row=9, column=lk_start_col).value, 75)
        self.assertEqual(ws.cell(row=9, column=lk_end_col).value, 3.00)

        # Verify downstream CLO section starts immediately after REMARKS and pass/fail COUNTIF uses rem_let
        self.assertEqual(ws.cell(row=15, column=rem_col + 1).value, "CLO1")
        found_countif = False
        for r in range(25, ws.max_row + 1):
            val = ws.cell(row=r, column=2).value
            if isinstance(val, str) and f"${rem_let}$18:" in val:
                found_countif = True
                break
        self.assertTrue(found_countif, "Pass/Fail COUNTIF must reference shifted REMARKS column letter")

    def test_03_courses_store_save_and_patch_delta_persist_afg_fields(self):
        # 48.98 / 100 * 50 + 50 = 74.49 -> afg_rounded=74 -> 5.00
        doc = _build_course_doc("c_store_afg_1", q1_score=48.98, fe1_score=48.98)
        saved = courses_store.save_course("faculty_tano", "c_store_afg_1", doc)
        st = saved["blueprint"]["students"][0]
        self.assertAlmostEqual(st["afg"], 74.49, places=2)
        self.assertEqual(st["afg_rounded"], 74)
        self.assertEqual(st["transmuted_grade"], "5.00")

        # Patch Q1 to 49.00 (74.50) and FE1 to 49.00 (74.50) -> AFG=74.50 -> 75 -> 3.00
        patched, err = courses_store.patch_course_delta(
            "c_store_afg_1",
            {
                "score_updates": [
                    {"student_index": 0, "student_id": "2026-00011", "col_key": "Q1__CLO1", "score": 49.0},
                    {"student_index": 0, "student_id": "2026-00011", "col_key": "FE1__CLO2", "score": 49.0},
                ]
            },
            actor="faculty_tano",
        )
        self.assertIsNone(err)
        st_p = patched["blueprint"]["students"][0]
        self.assertAlmostEqual(st_p["afg"], 74.50, places=2)
        self.assertEqual(st_p["afg_rounded"], 75)
        self.assertEqual(st_p["transmuted_grade"], "3.00")

        # Verify persisted in JSON/DB reload
        reloaded = courses_store.find_course("c_store_afg_1")
        st_r = reloaded["blueprint"]["students"][0]
        self.assertEqual(st_r["afg_rounded"], 75)
        self.assertEqual(st_r["transmuted_grade"], "3.00")

        # Verify locked class record blocks delta score updates
        doc_locked = _build_course_doc(
            "c_store_locked_1", q1_score=48.98, fe1_score=48.98, class_record_status="finalized"
        )
        courses_store.save_course("faculty_tano", "c_store_locked_1", doc_locked)
        _, lock_err = courses_store.patch_course_delta(
            "c_store_locked_1",
            {"score_updates": [{"student_index": 0, "student_id": "2026-00011", "col_key": "Q1__CLO1", "score": 90.0}]},
            actor="faculty_tano",
        )
        self.assertIsNotNone(lock_err)

        # Verify term_project grading_system_type support
        doc_tp = _build_course_doc(
            "c_store_tp_1", q1_score=48.0, fe1_score=48.0, grading_system_type="term_project"
        )
        doc_tp["blueprint"]["metadata"]["midterm_weight"] = 40.0
        doc_tp["blueprint"]["metadata"]["finals_weight"] = 40.0
        doc_tp["blueprint"]["metadata"]["project_weight"] = 20.0
        doc_tp["blueprint"]["categories"].append({
            "category_id": "MAJ_PRJ",
            "term": "Major Assessment",
            "assessment_type": "SA",
            "assessment_code": "SA3",
            "name": "Course Project",
            "weight_pct": 20.0,
            "items": [{"item_id": "PRJ1", "name": "Project", "max_score": 100.0, "co_id": "CLO2", "weight_pct": 100.0, "clo_points": {"CLO2": 100.0}}],
        })
        doc_tp["blueprint"]["students"][0]["scores"]["PRJ1__CLO2"] = 60.0
        doc_tp["blueprint"]["students"][0]["scores"]["PRJ1"] = 60.0
        doc_tp["blueprint"]["students"][0]["clo_scores"]["PRJ1__CLO2"] = 60.0
        saved_tp = courses_store.save_course("faculty_tano", "c_store_tp_1", doc_tp)
        st_tp = saved_tp["blueprint"]["students"][0]
        # MG = 74.0, FG = 74.0, PG = 80.0 => AFG = 74*0.4 + 74*0.4 + 80*0.2 = 75.2 -> 75 -> 3.00
        self.assertAlmostEqual(st_tp["afg"], 75.20, places=2)
        self.assertEqual(st_tp["afg_rounded"], 75)
        self.assertEqual(st_tp["transmuted_grade"], "3.00")

    def test_04_student_portal_api_returns_and_masks_afg_rounded(self):
        # 48.98 / 100 * 50 + 50 = 74.49 -> afg_rounded=74 -> 5.00 (FAILED)
        doc_fail = _build_course_doc("c_portal_7449", q1_score=48.98, fe1_score=48.98, student_id="2026-00011")
        courses_store.save_course("faculty_tano", "c_portal_7449", doc_fail)

        st_user = {
            "username": "2026-00011",
            "student_id": "2026-00011",
            "full_name": "Reyes, Ana",
            "role": "student",
            "workflow_roles": ["student"],
            "can_access_faculty_tools": False,
        }

        with patch("auth.current_user", return_value=st_user), \
             patch("app.current_user", return_value=st_user):
            # 1. Incomplete exit survey: AFG, AFG (Rounded), transmuted_grade, passed are masked (None);
            #    Midterm & Finals stay visible.
            res_locked = self.client.get("/api/student/courses/c_portal_7449/performance")
            self.assertEqual(res_locked.status_code, 200)
            pl = res_locked.get_json()
            self.assertFalse(pl["grade_visibility"]["final_grade_unlocked"])
            self.assertIsNotNone(pl["grades"]["midterm_grade"])
            self.assertIsNotNone(pl["grades"]["finals_grade"])
            self.assertIsNone(pl["grades"]["average_final_grade"])
            self.assertIsNone(pl["grades"]["average_final_grade_rounded"])
            self.assertIsNone(pl["grades"]["afg_rounded"])
            self.assertIsNone(pl["grades"]["transmuted_grade"])
            self.assertIsNone(pl["grades"]["passed"])

            # 2. Complete exit survey -> unlocks AFG (74.49), AFG Rounded (74), Transmuted (5.00), passed (False)
            db_persistence.save_survey_response_db(
                student_id="2026-00011",
                subject_id="c_portal_7449",
                course_code="EE 315",
                clo_ratings={"CLO1": 5, "CLO2": 5},
                general_ratings={"syllabus_clarity": 5},
                comments="Survey complete.",
            )
            res_open = self.client.get("/api/student/courses/c_portal_7449/performance")
            self.assertEqual(res_open.status_code, 200)
            po = res_open.get_json()
            self.assertTrue(po["grade_visibility"]["final_grade_unlocked"])
            self.assertAlmostEqual(po["grades"]["average_final_grade"], 74.49, places=2)
            self.assertEqual(po["grades"]["average_final_grade_rounded"], 74)
            self.assertEqual(po["grades"]["afg_rounded"], 74)
            self.assertEqual(po["grades"]["transmuted_grade"], "5.00")
            self.assertFalse(po["grades"]["passed"])
            self.assertEqual(po["class_average"]["class_avg_afg_rounded"], 74)
            self.assertEqual(po["class_statistics"]["class_avg_afg_rounded"], 74)
            self.assertEqual(po["class_statistics"]["class_avg_transmuted"], "5.00")

            # 3. Verify 74.50 -> 75 -> 3.00 (PASSED) via score update + unlocked survey
            courses_store.patch_course_delta(
                "c_portal_7449",
                {
                    "score_updates": [
                        {"student_index": 0, "student_id": "2026-00011", "col_key": "Q1__CLO1", "score": 49.0},
                        {"student_index": 0, "student_id": "2026-00011", "col_key": "FE1__CLO2", "score": 49.0},
                    ]
                },
                actor="faculty_tano",
            )
            res_pass = self.client.get("/api/student/courses/c_portal_7449/performance")
            self.assertEqual(res_pass.status_code, 200)
            pp = res_pass.get_json()
            self.assertAlmostEqual(pp["grades"]["average_final_grade"], 74.50, places=2)
            self.assertEqual(pp["grades"]["average_final_grade_rounded"], 75)
            self.assertEqual(pp["grades"]["afg_rounded"], 75)
            self.assertEqual(pp["grades"]["transmuted_grade"], "3.00")
            self.assertTrue(pp["grades"]["passed"])
            self.assertEqual(pp["class_average"]["class_avg_afg_rounded"], 75)
            self.assertEqual(pp["class_statistics"]["class_avg_transmuted"], "3.00")


if __name__ == "__main__":
    unittest.main()
