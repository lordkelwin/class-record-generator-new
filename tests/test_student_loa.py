"""
Isolated, strictly non-destructive unit & integration test suite for the
Leave of Absence (LOA) feature across:
  - SQLite persistence (student_loa_records & student_loa_blobs)
  - Residency deduction math (1 Semester, 1 School Year single-AY & cross-AY,
    Midyear supplemental, Pending LOA, cumulative LOA allowance warning)
  - Delinquency & prior-term transition continuity across LOA gaps
  - Conflict guard (409 requires_confirmation), overlap rejection (409), revoke audit trail
  - Attachment upload/download, extension & size validation, strict Transcript RBAC
  - Plan of Study handoff & 6-year residency feasibility solver + exporters
  - White-paper TOR PDF/DOCX & Directory XLSX/PDF exports + Delinquency Notice preview
  - Flask HTTP routes (GET/POST/PUT/DELETE LOA + attachment POST/GET)
  - Static JS syntax & SW cache bump sanity

All tests run with USE_FIREBASE=false in an isolated temporary directory.
Real data/ and Firestore are NEVER touched.
"""

import atexit
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch

_BOOT_DIR = tempfile.mkdtemp(prefix="student_loa_boot_")
atexit.register(lambda: shutil.rmtree(_BOOT_DIR, ignore_errors=True))
os.environ["USE_FIREBASE"] = "false"
if "config" not in sys.modules:
    os.environ["DATA_DIR"] = _BOOT_DIR
    os.environ["COURSES_DIR"] = os.path.join(_BOOT_DIR, "courses")
    os.environ["USERS_JSON_PATH"] = os.path.join(_BOOT_DIR, "users.json")
    os.environ["STUDENTS_JSON_PATH"] = os.path.join(_BOOT_DIR, "students.json")
    os.environ["DATABASE_PATH"] = os.path.join(_BOOT_DIR, "academic_catalog.db")
    os.environ["SECRET_KEY_FILE"] = os.path.join(_BOOT_DIR, "secret_key")

import academic_db
import app as flask_app
import auth
import db_persistence
import delinquency_notice_exporter
import plan_of_study_engine
import plan_of_study_exporter
import student_monitoring_engine as sme
import student_monitoring_exporter

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _make_course(cid, code, title, ay, sem, students, program="BSEE", units=3.0):
    return {
        "id": cid,
        "course_code": code,
        "course_title": title,
        "program": program,
        "programs": [program],
        "academic_year": ay,
        "semester": sem,
        "status": "approved",
        "blueprint": {
            "metadata": {
                "course_code": code,
                "course_title": title,
                "section": "1A",
                "academic_year": ay,
                "semester": sem,
                "program": program,
                "programs": [program],
                "units": units,
                "units_numeric": units,
                "passing_percentage": 75.0,
                "midterm_weight": 50.0,
                "finals_weight": 50.0,
            },
            "categories": [
                {
                    "category_id": "MID_SA1",
                    "term": "Midterm",
                    "assessment_type": "SA",
                    "assessment_code": "SA1",
                    "name": "Midterm Exam",
                    "lec_lab": "Lecture",
                    "weight_pct": 100.0,
                    "items": [{"item_id": "MTE", "name": "Midterm", "max_score": 100.0, "weight_pct": 100.0}],
                },
                {
                    "category_id": "FIN_SA1",
                    "term": "Finals",
                    "assessment_type": "SA",
                    "assessment_code": "SA1",
                    "name": "Final Exam",
                    "lec_lab": "Lecture",
                    "weight_pct": 100.0,
                    "items": [{"item_id": "FTE", "name": "Final", "max_score": 100.0, "weight_pct": 100.0}],
                },
            ],
            "course_outcomes": [],
            "students": students,
        },
    }


def _make_student_row(sid, last, first, mid_score=85.0, fin_score=85.0, program_year="BSEE 2A"):
    return {
        "student_id": sid,
        "last_name": last,
        "first_name": first,
        "program_year": program_year,
        "email": f"{sid.lower()}@usep.edu.ph",
        "scores": {"MTE": mid_score, "FTE": fin_score},
    }


class TestStudentLOAFeature(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="student_loa_test_")
        self.orig_db_path = db_persistence.DB_PATH
        self.test_db = os.path.join(self.tmp_dir, "test_catalog.db")
        db_persistence.DB_PATH = self.test_db
        db_persistence.init_db()

        self.dean = {
            "username": "dean_coe",
            "full_name": "Dr. Test Dean",
            "role": "dean",
            "workflow_roles": ["dean"],
            "program_codes": [],
        }
        self.ph_ee = {
            "username": "ph_ee",
            "full_name": "Engr. EE Head",
            "role": "program_head",
            "workflow_roles": ["program_head"],
            "program_codes": ["EE"],
        }
        self.ph_ce = {
            "username": "ph_ce",
            "full_name": "Engr. CE Head",
            "role": "program_head",
            "workflow_roles": ["program_head"],
            "program_codes": ["CE"],
        }
        self.adv_ee = {
            "username": "adv_ee",
            "full_name": "Engr. EE Adviser",
            "role": "faculty",
            "is_enrollment_adviser": True,
            "workflow_roles": ["faculty", "enrollment_adviser"],
            "program_codes": ["EE"],
        }
        self.faculty_plain = {
            "username": "fac_plain",
            "full_name": "Engr. Plain Faculty",
            "role": "faculty",
            "workflow_roles": ["faculty"],
            "program_codes": ["EE"],
        }
        self.qa_head = {
            "username": "qa_only",
            "full_name": "Dr. QA Only",
            "role": "qa_head",
            "workflow_roles": ["qa_head"],
            "program_codes": [],
        }
        self.staff = {
            "username": "staff_coe",
            "full_name": "Staff Reader",
            "role": "staff",
            "workflow_roles": ["staff"],
            "program_codes": [],
        }

        self.sid = "2023-00101"
        self.sid_other = "2023-00202"
        self.profiles = {
            self.sid: {
                "student_id": self.sid,
                "last_name": "Dela Cruz",
                "first_name": "Juan",
                "program_year": "BSEE 3A",
                "email": "2023-00101@usep.edu.ph",
            },
            self.sid_other: {
                "student_id": self.sid_other,
                "last_name": "Reyes",
                "first_name": "Maria",
                "program_year": "BSCE 2A",
                "email": "2023-00202@usep.edu.ph",
            },
        }
        self.courses = [
            _make_course(
                "c_23_1", "EE 211", "Circuits 1", "2023-2024", "1st Semester",
                [_make_student_row(self.sid, "Dela Cruz", "Juan", 88.0, 88.0)],
                program="BSEE", units=3.0,
            ),
            _make_course(
                "c_23_2", "EE 212", "Circuits 2", "2023-2024", "2nd Semester",
                [_make_student_row(self.sid, "Dela Cruz", "Juan", 86.0, 86.0)],
                program="BSEE", units=3.0,
            ),
            _make_course(
                "c_24_2", "EE 221", "Electronics 1", "2024-2025", "2nd Semester",
                [_make_student_row(self.sid, "Dela Cruz", "Juan", 84.0, 84.0)],
                program="BSEE", units=3.0,
            ),
            _make_course(
                "c_ce_1", "CE 211", "Statics", "2023-2024", "1st Semester",
                [_make_student_row(self.sid_other, "Reyes", "Maria", 88.0, 88.0, program_year="BSCE 2A")],
                program="BSCE", units=3.0,
            ),
        ]

    def tearDown(self):
        db_persistence.DB_PATH = self.orig_db_path
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # T1: 1 Semester Approved LOA reduces residency by 0.5 yr, 0 units, GWA unchanged
    def test_t1_one_semester_approved_loa(self):
        base_tor = sme.get_student_tor_record(
            self.dean, self.sid, courses_override=self.courses, students_override=self.profiles
        )
        # Span: 2023-2024 1st Sem -> 2024-2025 2nd Sem = 2.0 calendar years
        self.assertEqual(base_tor["calendar_span_years"], 2.0)
        self.assertEqual(base_tor["residency_years"], 2.0)
        base_cgwa = base_tor["cgwa"]
        base_earned = base_tor["total_units_earned"]

        res = sme.add_student_loa_record(
            self.adv_ee,
            self.sid,
            {
                "duration_type": "1_semester",
                "loa_status": "Approved LOA",
                "academic_year": "2024-2025",
                "semester": "1st Semester",
                "reference_no": "LOA-2024-001",
                "approval_date": "2024-08-05",
                "return_term": "2nd Semester, A.Y. 2024-2025",
                "category": "Medical/Health",
                "remarks": "Approved medical leave.",
            },
            courses_override=self.courses,
            students_override=self.profiles,
        )
        rec = res["record"]
        tor = res["tor"]
        self.assertEqual(rec["excluded_regular_semesters"], 1)
        self.assertEqual(rec["excluded_residency_years"], 0.5)
        self.assertEqual(tor["calendar_span_years"], 2.0)
        self.assertEqual(tor["loa_excluded_semesters"], 1)
        self.assertEqual(tor["loa_excluded_years"], 0.5)
        self.assertEqual(tor["counted_residency_years"], 1.5)
        self.assertEqual(tor["residency_years"], 1.5)
        self.assertEqual(tor["cgwa"], base_cgwa)
        self.assertEqual(tor["total_units_earned"], base_earned)
        self.assertEqual(tor["is_delinquent"], False)

        # Placed chronologically between 2023-2024 2nd Sem and 2024-2025 2nd Sem
        term_keys = [(t["academic_year"], t["semester"], bool(t.get("is_loa_term"))) for t in tor["terms"]]
        self.assertEqual(
            term_keys,
            [
                ("2023-2024", "1st Semester", False),
                ("2023-2024", "2nd Semester", False),
                ("2024-2025", "1st Semester", True),
                ("2024-2025", "2nd Semester", False),
            ],
        )
        loa_term = tor["terms"][2]
        self.assertEqual(loa_term["units_enrolled"], 0.0)
        self.assertIsNone(loa_term["term_gwa"])
        self.assertIn("LOA-2024-001", loa_term["loa_record"]["reference_no"])

    # T2: 1 School Year Approved LOA (single-AY and cross-AY)
    def test_t2_one_school_year_single_and_cross_ay(self):
        c_25_2 = _make_course(
            "c_25_2", "EE 312", "Power Systems", "2025-2026", "2nd Semester",
            [_make_student_row(self.sid, "Dela Cruz", "Juan", 87.0, 87.0)],
            program="BSEE", units=3.0,
        )
        courses = [self.courses[0], self.courses[1], c_25_2]

        # Single-AY 2024-2025 (1st + 2nd Sem)
        res = sme.add_student_loa_record(
            self.ph_ee, self.sid,
            {
                "duration_type": "1_school_year",
                "loa_status": "Approved LOA",
                "academic_year": "2024-2025",
                "is_cross_ay": False,
                "reference_no": "LOA-SY-2425",
            },
            courses_override=courses, students_override=self.profiles,
        )
        self.assertEqual(res["record"]["excluded_regular_semesters"], 2)
        self.assertEqual(res["record"]["excluded_residency_years"], 1.0)
        self.assertEqual(res["tor"]["calendar_span_years"], 3.0)
        self.assertEqual(res["tor"]["counted_residency_years"], 2.0)
        loa_terms = [t for t in res["tor"]["terms"] if t.get("is_loa_term")]
        self.assertEqual(len(loa_terms), 2)

        # Cross-AY: 2nd Sem 2024-2025 + 1st Sem 2025-2026 on a clean student
        sid2 = "2023-00303"
        prof2 = {sid2: {"student_id": sid2, "last_name": "Santos", "first_name": "Ana", "program_year": "BSEE 3A"}}
        courses2 = [
            _make_course("x1", "EE 211", "Circuits 1", "2024-2025", "1st Semester", [_make_student_row(sid2, "Santos", "Ana")]),
            _make_course("x2", "EE 312", "Machines", "2025-2026", "2nd Semester", [_make_student_row(sid2, "Santos", "Ana")]),
        ]
        res2 = sme.add_student_loa_record(
            self.dean, sid2,
            {
                "duration_type": "1_school_year",
                "loa_status": "Approved LOA",
                "academic_year": "2024-2025",
                "is_cross_ay": True,
                "reference_no": "LOA-CROSS-2426",
            },
            courses_override=courses2, students_override=prof2,
        )
        covered = [(c["academic_year"], c["semester"]) for c in res2["record"]["covered_terms"]]
        self.assertEqual(covered, [("2024-2025", "2nd Semester"), ("2025-2026", "1st Semester")])
        self.assertEqual(res2["record"]["end_academic_year"], "2025-2026")
        self.assertEqual(res2["record"]["excluded_residency_years"], 1.0)
        self.assertEqual(res2["tor"]["calendar_span_years"], 2.0)
        self.assertEqual(res2["tor"]["counted_residency_years"], 1.0)

    # T3: Midyear supplemental = 0 deduction; Pending LOA = 0 deduction until Approved
    def test_t3_midyear_supplemental_and_pending_loa(self):
        r_mid = sme.add_student_loa_record(
            self.dean, self.sid,
            {
                "duration_type": "1_semester",
                "loa_status": "Approved LOA",
                "academic_year": "2024-2025",
                "semester": "Midyear Term",
                "reference_no": "LOA-MID-2425",
            },
            courses_override=self.courses, students_override=self.profiles,
        )
        self.assertEqual(r_mid["record"]["excluded_regular_semesters"], 0)
        self.assertEqual(r_mid["record"]["excluded_residency_years"], 0.0)
        self.assertEqual(r_mid["tor"]["counted_residency_years"], 2.0)

        r_pend = sme.add_student_loa_record(
            self.dean, self.sid,
            {
                "duration_type": "1_semester",
                "loa_status": "Pending LOA",
                "academic_year": "2024-2025",
                "semester": "1st Semester",
                "reference_no": "LOA-PEND-2425",
            },
            courses_override=self.courses, students_override=self.profiles,
        )
        self.assertEqual(r_pend["record"]["excluded_residency_years"], 0.0)
        self.assertEqual(r_pend["tor"]["loa_excluded_years"], 0.0)
        self.assertEqual(r_pend["tor"]["pending_loa_semesters"], 1)
        self.assertEqual(r_pend["tor"]["counted_residency_years"], 2.0)

        # Promote Pending -> Approved
        r_appr = sme.update_student_loa_record(
            self.dean, self.sid, r_pend["record"]["loa_id"],
            {"loa_status": "Approved LOA"},
            courses_override=self.courses, students_override=self.profiles,
        )
        self.assertEqual(r_appr["record"]["excluded_residency_years"], 0.5)
        self.assertEqual(r_appr["tor"]["loa_excluded_years"], 0.5)
        self.assertEqual(r_appr["tor"]["pending_loa_semesters"], 0)
        self.assertEqual(r_appr["tor"]["counted_residency_years"], 1.5)

    # T4: Delinquency continuity across LOA gap + post-LOA comparison tag + Good Standing trailing LOA
    def test_t4_delinquency_continuity_and_following_loa_tag(self):
        # 2023-2024 1st Sem: Warning (fail 1 of 3 subjects = 33.3%)
        # 2023-2024 2nd Sem: Approved LOA (no penalty, preserves Warning)
        # 2024-2025 1st Sem: fail 1 of 3 subjects = 33.3% -> escalates to Probation
        sid_d = "2023-00404"
        prof_d = {sid_d: {"student_id": sid_d, "last_name": "Lim", "first_name": "Carlos", "program_year": "BSEE 2A"}}
        courses_d = [
            _make_course("d1", "EE 201", "Subj 1", "2023-2024", "1st Semester", [_make_student_row(sid_d, "Lim", "Carlos", 20, 20)]),
            _make_course("d2", "EE 202", "Subj 2", "2023-2024", "1st Semester", [_make_student_row(sid_d, "Lim", "Carlos", 88, 88)]),
            _make_course("d3", "EE 203", "Subj 3", "2023-2024", "1st Semester", [_make_student_row(sid_d, "Lim", "Carlos", 88, 88)]),
            _make_course("d4", "EE 211", "Subj 4", "2024-2025", "1st Semester", [_make_student_row(sid_d, "Lim", "Carlos", 20, 20)]),
            _make_course("d5", "EE 212", "Subj 5", "2024-2025", "1st Semester", [_make_student_row(sid_d, "Lim", "Carlos", 88, 88)]),
            _make_course("d6", "EE 213", "Subj 6", "2024-2025", "1st Semester", [_make_student_row(sid_d, "Lim", "Carlos", 88, 88)]),
        ]
        res = sme.add_student_loa_record(
            self.dean, sid_d,
            {
                "duration_type": "1_semester",
                "loa_status": "Approved LOA",
                "academic_year": "2023-2024",
                "semester": "2nd Semester",
                "reference_no": "LOA-GAP-01",
            },
            courses_override=courses_d, students_override=prof_d,
        )
        tor = res["tor"]
        self.assertEqual(tor["terms"][0]["delinquency_tier"], "Warning")
        self.assertTrue(tor["terms"][1]["is_loa_term"])
        self.assertEqual(tor["terms"][1]["delinquency_tier"], "Warning")
        self.assertEqual(tor["terms"][2]["delinquency_tier"], "Probation")
        cmp_obj = tor["terms"][2]["previous_term_comparison"]
        self.assertIsNotNone(cmp_obj)
        self.assertTrue(cmp_obj.get("following_loa"))
        self.assertIn("Approved LOA", cmp_obj.get("following_loa_label", ""))

        # Good Standing student with trailing Approved LOA must stay non-delinquent and show on_loa KPI
        res_gs = sme.add_student_loa_record(
            self.dean, self.sid,
            {
                "duration_type": "1_semester",
                "loa_status": "Approved LOA",
                "academic_year": "2025-2026",
                "semester": "1st Semester",
                "reference_no": "LOA-TRAIL-01",
            },
            courses_override=self.courses, students_override=self.profiles,
        )
        self.assertTrue(res_gs["tor"]["is_on_approved_loa"])
        self.assertFalse(res_gs["tor"]["is_delinquent"])
        directory = sme.get_student_monitoring_directory(
            self.dean, filters={"loa_status": "on_loa"},
            courses_override=self.courses, students_override=self.profiles,
        )
        self.assertEqual(directory["kpis"]["on_loa"], 1)
        self.assertEqual([r["student_id"] for r in directory["students"]], [self.sid])

    # T5: Conflict guard (409), overlap rejection (409), revoke restores residency & preserves audit
    def test_t5_conflict_guard_overlap_and_revoke(self):
        # Conflict: 2024-2025 2nd Semester already has an active grade (EE 221)
        with self.assertRaises(sme.LOAGradeConflictError) as ctx:
            sme.add_student_loa_record(
                self.dean, self.sid,
                {
                    "duration_type": "1_semester",
                    "loa_status": "Approved LOA",
                    "academic_year": "2024-2025",
                    "semester": "2nd Semester",
                },
                courses_override=self.courses, students_override=self.profiles,
            )
        self.assertTrue(len(ctx.exception.conflicts) >= 1)

        # Retry with confirm_conflict=True succeeds
        res = sme.add_student_loa_record(
            self.dean, self.sid,
            {
                "duration_type": "1_semester",
                "loa_status": "Approved LOA",
                "academic_year": "2024-2025",
                "semester": "2nd Semester",
                "confirm_conflict": True,
            },
            courses_override=self.courses, students_override=self.profiles,
        )
        self.assertTrue(res["record"]["conflict_confirmed"])
        loa_id = res["record"]["loa_id"]

        # Overlapping active LOA rejected with OverlappingLOAError
        with self.assertRaises(sme.OverlappingLOAError):
            sme.add_student_loa_record(
                self.dean, self.sid,
                {
                    "duration_type": "1_semester",
                    "loa_status": "Approved LOA",
                    "academic_year": "2024-2025",
                    "semester": "2nd Semester",
                    "confirm_conflict": True,
                },
                courses_override=self.courses, students_override=self.profiles,
            )

        # Revoke restores residency & preserves revoked audit trail, allowing re-filing
        rev = sme.revoke_student_loa_record(
            self.dean, self.sid, loa_id, revoke_reason="Filed in error",
            courses_override=self.courses, students_override=self.profiles,
        )
        self.assertTrue(rev["record"]["is_revoked"])
        self.assertEqual(rev["record"]["revoke_reason"], "Filed in error")
        self.assertTrue(bool(rev["record"]["revoked_at_pst"]))
        self.assertEqual(rev["record"]["revoked_by_username"], "dean_coe")
        self.assertEqual(rev["tor"]["loa_excluded_years"], 0.0)
        self.assertEqual(rev["tor"]["counted_residency_years"], 2.0)

        # Re-filing same term now allowed
        ref = sme.add_student_loa_record(
            self.dean, self.sid,
            {
                "duration_type": "1_semester",
                "loa_status": "Approved LOA",
                "academic_year": "2024-2025",
                "semester": "2nd Semester",
                "confirm_conflict": True,
            },
            courses_override=self.courses, students_override=self.profiles,
        )
        self.assertNotEqual(ref["record"]["loa_id"], loa_id)

    # T6: Cumulative LOA allowance warning + policy update
    def test_t6_cumulative_loa_allowance_warning(self):
        sme.add_student_loa_record(
            self.dean, self.sid,
            {"duration_type": "1_school_year", "loa_status": "Approved LOA", "academic_year": "2024-2025", "confirm_conflict": True},
            courses_override=self.courses, students_override=self.profiles,
        )
        res2 = sme.add_student_loa_record(
            self.dean, self.sid,
            {"duration_type": "1_semester", "loa_status": "Approved LOA", "academic_year": "2025-2026", "semester": "1st Semester"},
            courses_override=self.courses, students_override=self.profiles,
        )
        self.assertEqual(res2["tor"]["loa_excluded_years"], 1.5)
        self.assertTrue(res2["tor"]["exceeds_loa_allowance"])
        self.assertTrue(bool(res2["tor"]["loa_allowance_warning"]))

        updated_pol = sme.update_delinquency_policy(self.dean, {"max_cumulative_loa_years": 2.0})
        self.assertEqual(updated_pol["max_cumulative_loa_years"], 2.0)
        tor_after = sme.get_student_tor_record(
            self.dean, self.sid, courses_override=self.courses, students_override=self.profiles
        )
        self.assertFalse(tor_after["exceeds_loa_allowance"])

    # T7: Attachment upload/download + validation + strict RBAC matrix
    def test_t7_attachments_and_rbac_matrix(self):
        pdf_bytes = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
        res = sme.add_student_loa_record(
            self.adv_ee, self.sid,
            {"duration_type": "1_semester", "loa_status": "Approved LOA", "academic_year": "2024-2025", "semester": "1st Semester"},
            attachment={"filename": "loa_memo.pdf", "mimetype": "application/pdf", "bytes": pdf_bytes},
            courses_override=self.courses, students_override=self.profiles,
        )
        loa_id = res["record"]["loa_id"]

        dl = sme.get_student_loa_attachment(
            self.ph_ee, self.sid, loa_id, courses_override=self.courses, students_override=self.profiles
        )
        self.assertEqual(dl["bytes"], pdf_bytes)
        self.assertEqual(dl["mimetype"], "application/pdf")

        # Invalid extension rejected
        with self.assertRaises(ValueError):
            sme.upload_student_loa_attachment(
                self.adv_ee, self.sid, loa_id, "bad.exe", "application/octet-stream", b"MZ",
                courses_override=self.courses, students_override=self.profiles,
            )

        # Oversized (> 5 MB) rejected
        with self.assertRaises(ValueError):
            sme.upload_student_loa_attachment(
                self.adv_ee, self.sid, loa_id, "huge.pdf", "application/pdf", b"0" * (5 * 1024 * 1024 + 1),
                courses_override=self.courses, students_override=self.profiles,
            )

        # Unauthorized mutations -> PermissionError
        for actor in (self.staff, self.faculty_plain, self.qa_head, self.ph_ce):
            with self.assertRaises(PermissionError, msg=f"Mutation should fail for {actor['username']}"):
                sme.add_student_loa_record(
                    actor, self.sid,
                    {"duration_type": "1_semester", "loa_status": "Approved LOA", "academic_year": "2025-2026", "semester": "1st Semester"},
                    courses_override=self.courses, students_override=self.profiles,
                )

        # Unauthorized attachment downloads -> PermissionError
        for actor in (self.faculty_plain, self.qa_head, self.ph_ce):
            with self.assertRaises(PermissionError, msg=f"Attachment read should fail for {actor['username']}"):
                sme.get_student_loa_attachment(
                    actor, self.sid, loa_id, courses_override=self.courses, students_override=self.profiles
                )

        # Staff can read (college oversight) but cannot mutate
        staff_dl = sme.get_student_loa_attachment(
            self.staff, self.sid, loa_id, courses_override=self.courses, students_override=self.profiles
        )
        self.assertEqual(staff_dl["bytes"], pdf_bytes)

    # T8: Plan of Study handoff & 6-year residency feasibility solver + exporter
    def test_t8_plan_of_study_loa_residency(self):
        real_cat = os.path.join(BASE_DIR, "data", "academic_catalog.db")
        tmp_cat = os.path.join(self.tmp_dir, "academic_catalog_copy.db")
        shutil.copy2(real_cat, tmp_cat)
        orig_acad_db = academic_db.DB_PATH
        academic_db.DB_PATH = tmp_cat
        try:
            opts = plan_of_study_engine.get_plan_of_study_options("BSEE")
            all_codes = [c["code"] for c in opts["courses"]]
            completed = all_codes[:-2]  # leave 2 courses (1 final term)

            plan_no_loa = plan_of_study_engine.generate_plan_of_study(
                program_code="BSEE",
                completed_courses=completed,
                elapsed_years=6.0,
                include_ai_summary=False,
            )
            self.assertFalse(plan_no_loa["within_residency_limit"])

            plan_with_loa = plan_of_study_engine.generate_plan_of_study(
                program_code="BSEE",
                completed_courses=completed,
                elapsed_years=5.0,
                loa_excluded_semesters=2,
                loa_excluded_years=1.0,
                calendar_span_years=6.0,
                loa_terms=[{"academic_year": "2024-2025", "semester": "1st Semester"}, {"academic_year": "2024-2025", "semester": "2nd Semester"}],
                include_ai_summary=False,
            )
            self.assertTrue(plan_with_loa["within_residency_limit"])
            self.assertEqual(plan_with_loa["loa_excluded_years"], 1.0)
            self.assertEqual(plan_with_loa["loa_excluded_semesters"], 2)
            self.assertIn("Approved LOA", plan_with_loa["rule_verification"][0]["detail"])
            self.assertIn("LOA", plan_with_loa["advice_markdown"])

            pdf_b = plan_of_study_exporter.generate_plan_of_study_pdf(plan_with_loa)
            docx_b = plan_of_study_exporter.generate_plan_of_study_docx(plan_with_loa)
            self.assertTrue(pdf_b.startswith(b"%PDF-"))
            self.assertTrue(zipfile.is_zipfile(io.BytesIO(docx_b)))
        finally:
            academic_db.DB_PATH = orig_acad_db

    # T9: White-paper TOR PDF/DOCX & Delinquency Notice preview skip empty LOA slots
    def test_t9_exporters_and_delinquency_notice_preview(self):
        res = sme.add_student_loa_record(
            self.dean, self.sid,
            {
                "duration_type": "1_semester",
                "loa_status": "Approved LOA",
                "academic_year": "2025-2026",
                "semester": "1st Semester",
                "reference_no": "LOA-EXP-2025",
                "remarks": "Family leave.",
            },
            courses_override=self.courses, students_override=self.profiles,
        )
        tor = res["tor"]
        pdf_bytes = student_monitoring_exporter.export_student_tor_pdf(tor)
        docx_bytes = student_monitoring_exporter.export_student_tor_docx(tor)
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
            xml = zf.read("word/document.xml").decode("utf-8", "ignore")
            self.assertIn("APPROVED LEAVE OF ABSENCE", xml)
            self.assertIn("LOA-EXP-2025", xml)
            self.assertIn("Counted Residency", xml)

        preview = delinquency_notice_exporter.build_notice_preview_fields(tor, self.dean)
        # Must pull academic_year/semester from latest ACTIVE enrolled term (2024-2025 2nd Sem), NOT empty LOA
        self.assertEqual(preview["academic_year"], "2024-2025")
        self.assertEqual(preview["semester"], "2nd Semester")
        self.assertEqual(preview["loa_excluded_years"], 0.5)
        self.assertEqual(preview["counted_residency_years"], 2.0)

    # HTTP Flask integration: CSRF, RBAC, 409 conflict, multipart upload, download
    def test_flask_loa_routes_end_to_end(self):
        import time
        client = flask_app.app.test_client()
        with client.session_transaction() as sess:
            sess.clear()
            sess["username"] = "dean_coe"
            sess["role"] = "dean"
            sess["last_activity_ts"] = time.time()
            sess["session_id"] = "sess-loa-test"
            sess["_csrf"] = "tok-loa-test"

        # Unauthenticated check
        anon = flask_app.app.test_client()
        r_anon = anon.get(f"/api/student-monitoring/students/{self.sid}/loa")
        self.assertIn(r_anon.status_code, (401, 403))

        with patch.object(auth, "_load_users", return_value={"dean_coe": self.dean}), \
             patch.object(auth.session_tracker, "is_session_revoked", return_value=False), \
             patch.object(sme, "_load_all_courses_readonly", return_value=self.courses), \
             patch.object(sme, "_load_all_students_readonly", return_value=self.profiles):

            # Conflict returns 409 with requires_confirmation
            r_conf = client.post(
                f"/api/student-monitoring/students/{self.sid}/loa",
                json={
                    "duration_type": "1_semester",
                    "loa_status": "Approved LOA",
                    "academic_year": "2024-2025",
                    "semester": "2nd Semester",
                },
                headers={"X-CSRF-Token": "tok-loa-test"},
            )
            self.assertEqual(r_conf.status_code, 409)
            d_conf = r_conf.get_json()
            self.assertTrue(d_conf.get("requires_confirmation"))
            self.assertTrue(len(d_conf.get("conflicts") or []) >= 1)

            # Multipart POST with PDF attachment succeeds with 201
            pdf_bytes = b"%PDF-1.4\n%%EOF"
            r_add = client.post(
                f"/api/student-monitoring/students/{self.sid}/loa",
                data={
                    "duration_type": "1_semester",
                    "loa_status": "Approved LOA",
                    "academic_year": "2024-2025",
                    "semester": "1st Semester",
                    "reference_no": "LOA-HTTP-01",
                    "attachment": (io.BytesIO(pdf_bytes), "memo.pdf"),
                },
                headers={"X-CSRF-Token": "tok-loa-test"},
                content_type="multipart/form-data",
            )
            self.assertEqual(r_add.status_code, 201)
            loa_id = r_add.get_json()["record"]["loa_id"]

            # GET list
            r_list = client.get(f"/api/student-monitoring/students/{self.sid}/loa")
            self.assertEqual(r_list.status_code, 200)
            self.assertIn("no-store", r_list.headers.get("Cache-Control", ""))
            self.assertEqual(len(r_list.get_json()["loa_records"]), 1)

            # GET attachment
            r_dl = client.get(f"/api/student-monitoring/students/{self.sid}/loa/{loa_id}/attachment")
            self.assertEqual(r_dl.status_code, 200)
            self.assertEqual(r_dl.data, pdf_bytes)
            self.assertIn("no-store", r_dl.headers.get("Cache-Control", ""))

            # DELETE revokes
            r_del = client.delete(
                f"/api/student-monitoring/students/{self.sid}/loa/{loa_id}",
                json={"revoke_reason": "Superseded"},
                headers={"X-CSRF-Token": "tok-loa-test"},
            )
            self.assertEqual(r_del.status_code, 200)
            self.assertTrue(r_del.get_json()["record"]["is_revoked"])


if __name__ == "__main__":
    unittest.main()
