"""
Comprehensive isolated test suite for the Semestral Report per Program
Descriptive Report (Per-Course & Per-Program), 7-Field Action Plan,
PGO/PI Coverage Audit, Gemini/Deterministic Two-Layer Synthesis,
Editable Overlay (`semestral_report_narratives`), Regenerate Preserve/Replace,
RBAC Enforcement, Light/Dark/Print CSS safety, and White-Paper Exports.

Runs 100% against an isolated temp copy of `data/` and NEVER mutates repo `data/`.
"""

import io
import json
import os
import re
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import openpyxl
from docx import Document
from pypdf import PdfReader

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_rich_course(
    cid: str,
    program_code: str,
    course_code: str,
    course_title: str,
    section: str = "1A",
    academic_year: str = "2026-2027",
    semester: str = "1st Semester",
    year_level: str = "2nd Year",
    owner: str = "fac_ee",
    instructor: str = "Engr. Test Faculty",
    status: str = "approved",
    with_scores: bool = True,
    with_clos: bool = True,
    pgo_code: str = "PGO-a",
    pi_code: str = "PI 1.1",
    ied_level: str = "I",
    pass_pattern: str = "mixed",
    mid07_ack: int = 4,
    mid07_total: int = 5,
    units: float = 3.0,
) -> dict:
    """Builds a realistic course document for isolated testing."""
    students = []
    for i in range(1, 5):
        if pass_pattern == "high":
            m_sc, f_sc = 88, 90
        elif pass_pattern == "low":
            m_sc, f_sc = 45, 48
        else:
            m_sc = 86 if i <= 2 else 52
            f_sc = 88 if i <= 2 else 50
        st = {
            "id": f"2026-{i:04d}",
            "student_id": f"2026-{i:04d}",
            "name": f"Student {i}",
            "program": f"BS{program_code}" if not program_code.startswith("BS") else program_code,
            "program_code": program_code,
            "year_level": year_level,
            "section": section,
            "email": f"s{i}_{cid.lower()}@usep.edu.ph",
            "remarks": "",
            "scores": {"MTE_1": m_sc, "FTE_1": f_sc} if with_scores else {},
            "clo_scores": {"MTE_1": m_sc, "FTE_1": f_sc} if with_scores else {},
            "afg": round((m_sc + f_sc) / 2.0, 2) if with_scores else None,
            "afg_rounded": int(round((m_sc + f_sc) / 2.0)) if with_scores else None,
        }
        students.append(st)

    receipt_ack = []
    for i in range(1, mid07_total + 1):
        receipt_ack.append({
            "student_id": f"2026-{i:04d}",
            "name": f"Student {i}",
            "signed": i <= mid07_ack,
            "signature_status": "signed" if i <= mid07_ack else "pending",
        })

    clos = []
    if with_clos:
        clos = [
            {
                "id": "CO1",
                "co_id": "CO1",
                "statement": f"Apply core principles of {course_code} to engineering problems.",
                "description": f"Apply core principles of {course_code} to engineering problems.",
                "pgo": pgo_code,
                "pgo_code": pgo_code,
                "pgo_codes": [pgo_code],
                "pi": pi_code,
                "pi_code": pi_code,
                "pi_codes": [pi_code],
                "iga": "IGA 1",
                "cdio": "1.1",
                "ied": ied_level,
                "ied_level": ied_level,
                "target_student_score_pct": 75,
                "target_class_pass_pct": 75,
                "assessments": ["MTE_1"],
            },
            {
                "id": "CO2",
                "co_id": "CO2",
                "statement": f"Evaluate system performance and design trade-offs in {course_code}.",
                "description": f"Evaluate system performance and design trade-offs in {course_code}.",
                "pgo": pgo_code,
                "pgo_code": pgo_code,
                "pgo_codes": [pgo_code],
                "pi": pi_code,
                "pi_code": pi_code,
                "pi_codes": [pi_code],
                "iga": "IGA 2",
                "cdio": "2.1",
                "ied": ied_level,
                "ied_level": ied_level,
                "target_student_score_pct": 75,
                "target_class_pass_pct": 75,
                "assessments": ["FTE_1"],
            },
        ]

    assessments = [
        {"id": "MTE_1", "code": "MTE_1", "label": "Midterm Exam", "name": "Midterm Exam", "type": "SA", "category": "Summative", "term": "Midterm", "max_score": 100, "weight": 50, "clos": ["CO1"], "co_id": "CO1", "linked_cos": ["CO1"]},
        {"id": "FTE_1", "code": "FTE_1", "label": "Final Exam", "name": "Final Exam", "type": "SA", "category": "Summative", "term": "Final", "max_score": 100, "weight": 50, "clos": ["CO2"], "co_id": "CO2", "linked_cos": ["CO2"]},
    ]

    categories = [
        {
            "category_id": "cat_fa",
            "term": "Midterm",
            "assessment_type": "FA",
            "assessment_code": "FA",
            "name": "Quizzes",
            "weight_pct": 50,
            "items": [
                {"item_id": "MTE_1", "name": "Midterm Exam", "co_id": "CO1", "max_score": 100, "weight_pct": 100}
            ],
        },
        {
            "category_id": "cat_sa",
            "term": "Final",
            "assessment_type": "SA",
            "assessment_code": "SA",
            "name": "Exams",
            "weight_pct": 50,
            "items": [
                {"item_id": "FTE_1", "name": "Final Exam", "co_id": "CO2", "max_score": 100, "weight_pct": 100}
            ],
        },
    ]

    return {
        "id": cid,
        "course_id": cid,
        "owner": owner,
        "program": program_code,
        "program_code": program_code,
        "course_code": course_code,
        "course_title": course_title,
        "section": section,
        "academic_year": academic_year,
        "semester": semester,
        "semester_ay": f"{semester}, A.Y. {academic_year}",
        "year_level": year_level,
        "status": status,
        "approval_stage": "approved" if status == "approved" else "draft",
        "dean_approved": status == "approved",
        "is_locked": status == "approved",
        "updated_at": "2026-12-28T10:00:00+08:00",
        "workflow": {
            "status": status,
            "cycle": 1,
            "dean_approved": status == "approved",
            "is_locked": status == "approved",
            "submitted_at": "2026-12-20T09:00:00+08:00" if status == "approved" else "",
            "dean_approved_at": "2026-12-22T09:00:00+08:00" if status == "approved" else "",
        },
        "blueprint": {
            "metadata": {
                "program_code": program_code,
                "course_code": course_code,
                "course_title": course_title,
                "section": section,
                "academic_year": academic_year,
                "semester": semester,
                "semester_ay": f"{semester}, A.Y. {academic_year}",
                "year_level": year_level,
                "instructor": instructor,
                "faculty_name": instructor,
                "units": units,
                "credit_units": f"{units:.1f} Units - Lecture",
            },
            "clos": clos,
            "course_outcomes": clos,
            "outcomes": clos,
            "assessments": assessments,
            "categories": categories,
            "students": students,
            "receipt_ack": {"rows": receipt_ack},
            "cqi_plan": {"status": "submitted", "summary": "Test CQI submitted."} if status == "approved" else {},
        },
    }


def _set_csrf(client) -> str:
    with client.session_transaction() as sess:
        tok = sess.get("_csrf_token") or sess.get("csrf_token") or "test-csrf-token-srr-123"
        sess["_csrf_token"] = tok
        sess["csrf_token"] = tok
    return tok


def _login_session(client, user: dict) -> str:
    with client.session_transaction() as sess:
        sess.clear()
        sess["username"] = user["username"]
        sess["full_name"] = user.get("full_name", user["username"])
        sess["role"] = user.get("role", "faculty")
        sess["workflow_roles"] = list(user.get("workflow_roles") or [user.get("role", "faculty")])
        sess["program_codes"] = list(user.get("program_codes") or [])
        sess["_csrf"] = "test-csrf-token-srr-123"
        sess["_csrf_token"] = "test-csrf-token-srr-123"
        sess["csrf_token"] = "test-csrf-token-srr-123"
    return "test-csrf-token-srr-123"


class TestSemestralNarrativeAndActionPlan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="srr_narr_test_")
        cls._data_dir = Path(cls._tmp.name) / "data"
        shutil.copytree(REPO_ROOT / "data", cls._data_dir)
        cls._prev_env = {
            "DATA_DIR": os.environ.get("DATA_DIR"),
            "DATABASE_PATH": os.environ.get("DATABASE_PATH"),
            "USE_FIREBASE": os.environ.get("USE_FIREBASE"),
            "GEMINI_API_KEY": os.environ.get("GEMINI_API_KEY"),
        }
        os.environ["DATA_DIR"] = str(cls._data_dir)
        os.environ["DATABASE_PATH"] = str(cls._data_dir / "academic_catalog.db")
        os.environ["USE_FIREBASE"] = "0"
        os.environ.pop("GEMINI_API_KEY", None)

        import db_persistence
        import semestral_narrative_engine
        import semestral_program_report
        import app as app_mod

        cls.db = db_persistence
        cls.sne = semestral_narrative_engine
        cls.spr = semestral_program_report
        cls.app_mod = app_mod

        # Force SQLite mode in isolated temp dir
        cls.db._USE_FIREBASE = False
        cls.db.DB_PATH = str(cls._data_dir / "academic_catalog.db")
        cls.db.DATA_DIR = str(cls._data_dir)
        if hasattr(cls.db, "init_db"):
            cls.db.init_db()

        cls.users = {
            "dean": {
                "username": "dean_test",
                "full_name": "Dean Tester",
                "role": "dean",
                "workflow_roles": ["dean"],
                "program_codes": ["*"],
                "must_change_password": False,
            },
            "qa": {
                "username": "qa_test",
                "full_name": "QA Head Tester",
                "role": "qa_head",
                "workflow_roles": ["qa_head"],
                "program_codes": ["*"],
                "must_change_password": False,
            },
            "admin": {
                "username": "admin_test",
                "full_name": "Admin Tester",
                "role": "admin",
                "workflow_roles": ["admin"],
                "program_codes": ["*"],
                "must_change_password": False,
            },
            "ph_ee": {
                "username": "ph_ee_test",
                "full_name": "PH EE Tester",
                "role": "program_head",
                "workflow_roles": ["program_head"],
                "program_codes": ["BSEE"],
                "must_change_password": False,
            },
            "ph_ce": {
                "username": "ph_ce_test",
                "full_name": "PH CE Tester",
                "role": "program_head",
                "workflow_roles": ["program_head"],
                "program_codes": ["BSCE"],
                "must_change_password": False,
            },
            "faculty": {
                "username": "fac_ee",
                "full_name": "Faculty EE Tester",
                "role": "faculty",
                "workflow_roles": ["faculty"],
                "program_codes": ["BSEE"],
                "must_change_password": False,
            },
            "student": {
                "username": "stud_001",
                "full_name": "Student Tester",
                "role": "student",
                "workflow_roles": ["student"],
                "program_codes": ["BSEE"],
                "must_change_password": False,
            },
        }

    @classmethod
    def tearDownClass(cls):
        for k, v in cls._prev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        try:
            cls._tmp.cleanup()
        except Exception:
            pass

    def _clear_narrative(self, prog="BSEE", ay="2026-2027", sem="1st Semester"):
        self.db.delete_semestral_report_narrative_db(prog, ay, sem)

    def test_01_full_coverage_descriptive_and_7field_action_plan(self):
        self._clear_narrative("BSEE", "2026-2027", "1st Semester")
        c1 = _make_rich_course(
            cid="C-EE-FULL-1",
            program_code="BSEE",
            course_code="EE 211",
            course_title="Electrical Circuits 1",
            section="1A",
            pass_pattern="high",
            pgo_code="PGO-a",
            pi_code="PI 1.1",
            ied_level="I",
            mid07_ack=5,
            mid07_total=5,
        )
        c2 = _make_rich_course(
            cid="C-EE-FULL-2",
            program_code="BSEE",
            course_code="EE 311",
            course_title="Electrical Circuits 2",
            section="1A",
            pass_pattern="low",
            pgo_code="PGO-e",
            pi_code="PI 5.1",
            ied_level="E",
            mid07_ack=3,
            mid07_total=5,
        )

        rep = self.spr.build_semestral_program_report(
            program_code="BSEE",
            academic_year="2026-2027",
            semester="1st Semester",
            user=self.users["ph_ee"],
            courses=[c1, c2],
            force_refresh=False,
            include_ai=False,
        )

        self.assertIn("descriptive_report", rep)
        self.assertIn("action_plan", rep)
        self.assertIn("pgo_pi_evaluation", rep)
        self.assertIn("data_completeness_register", rep)
        self.assertIn("narrative_meta", rep)

        # 6 Per-Program descriptive sections
        pp = rep["descriptive_report"]["per_program"]
        self.assertEqual(len(pp), 6)
        pp_ids = [s["id"] for s in pp]
        for expected in (
            "executive_overview",
            "clo_performance",
            "pgo_pi_evaluation",
            "systemic_risks",
            "longitudinal_cqi",
            "data_transparency",
        ):
            self.assertIn(expected, pp_ids)
        for sec in pp:
            self.assertTrue(str(sec.get("content") or "").strip(), f"Empty program section {sec['id']}")

        # 2 Per-Course descriptive reports, each with 6 subsections
        pc = rep["descriptive_report"]["per_course"]
        self.assertEqual(len(pc), 2)
        for cr in pc:
            subs = cr.get("subsections") or []
            self.assertEqual(len(subs), 6)
            sub_ids = [s["id"] for s in subs]
            for expected in (
                "context",
                "grade_summary",
                "clo_analysis",
                "pgo_pi_contribution",
                "root_cause",
                "longitudinal_cqi",
            ):
                self.assertIn(expected, sub_ids)
            if cr["course_code"] == "EE 311":
                rc_txt = next(s["content"] for s in subs if s["id"] == "root_cause")
                self.assertIn("Observed Quantitative Metrics", rc_txt)
                self.assertIn("Tentative Hypotheses", rc_txt)

        # 7-field Action Plan items (non-empty & concrete)
        ap = rep["action_plan"]
        self.assertGreaterEqual(len(ap["all_items"]), 1)
        self.assertGreaterEqual(len(ap["course_items"]), 1)
        self.assertGreaterEqual(len(ap["program_items"]), 1)
        required_7 = (
            "gap_evidence",
            "specific_actions",
            "target_metric",
            "responsible_owner",
            "timeline",
            "required_resources",
            "verification_method",
        )
        for it in ap["all_items"]:
            for k in required_7:
                self.assertTrue(str(it.get(k) or "").strip(), f"Action item {it.get('item_id')} missing {k}")
        self.assertIn("1-Year CQI Revisit", json.dumps(ap["all_items"]))

    def test_02_partial_coverage_and_unmapped_pgo_transparency(self):
        self._clear_narrative("BSEE", "2026-2027", "2nd Semester")
        c_pending = _make_rich_course(
            cid="C-EE-PEND-1",
            program_code="BSEE",
            course_code="EE 415",
            course_title="Power Systems Analysis",
            section="1A",
            academic_year="2026-2027",
            semester="2nd Semester",
            status="draft",
            with_scores=False,
            with_clos=True,
            pgo_code="PGO-a",
            pi_code="PI 1.1",
            mid07_ack=0,
            mid07_total=5,
        )

        rep = self.spr.build_semestral_program_report(
            program_code="BSEE",
            academic_year="2026-2027",
            semester="2nd Semester",
            user=self.users["dean"],
            courses=[c_pending],
            force_refresh=False,
            include_ai=False,
        )

        pgo_eval = rep["pgo_pi_evaluation"]
        # Unmapped PGOs must be flagged explicitly and never faked as 0%
        self.assertGreater(len(pgo_eval.get("unmapped_pgos") or []), 0)
        for up in pgo_eval["pgos"]:
            if up.get("status") == "Unmapped / No Offered Courses":
                self.assertIsNone(up.get("avg_attainment_pct"))
            elif "Pending" in str(up.get("status") or ""):
                self.assertIsNone(up.get("avg_attainment_pct"))

        dcr = rep["data_completeness_register"]
        self.assertEqual(len(dcr["rows"]), 1)
        self.assertTrue(len(dcr["rows"][0]["missing_items"]) >= 1)
        self.assertIn("overall", dcr)
        self.assertTrue(any("0 of 1" in str(v) or "0/1" in str(v) for v in dcr["overall"].values()))

    def test_03_gemini_ai_synthesis_and_deterministic_fallback(self):
        c1 = _make_rich_course(
            cid="C-EE-AI-1",
            program_code="BSEE",
            course_code="EE 211",
            course_title="Electrical Circuits 1",
            pass_pattern="high",
        )
        rep_base = self.spr.build_semestral_program_report(
            program_code="BSEE",
            academic_year="2026-2027",
            semester="1st Semester",
            user=self.users["dean"],
            courses=[c1],
            force_refresh=False,
            include_ai=False,
        )
        self.assertEqual(rep_base["narrative_meta"]["synthesis_mode"], "Deterministic Analytical Summary")

        # 3a. Timeout / network failure -> graceful deterministic fallback
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key-for-test", "GEMINI_MODEL": "gemini-2.5-flash"}):
            with mock.patch("requests.post", side_effect=TimeoutError("simulated timeout")):
                det_out, mode, note = self.sne.enhance_narrative_with_gemini(
                    {"program_code": "BSEE", "offered_courses": 1},
                    rep_base["descriptive_report"],
                    timeout=2.0,
                )
        self.assertEqual(mode, "Deterministic Analytical Summary")
        self.assertIsInstance(det_out, dict)
        self.assertTrue(bool(note))

        # 3b. Valid HTTP 200 JSON from Gemini with grounded numbers -> AI-Enhanced Synthesis
        first_sec = rep_base["descriptive_report"]["per_program"][0]
        fake_resp = mock.Mock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {
            "candidates": [{
                "content": {
                    "parts": [{
                        "text": json.dumps({
                            "per_program": {
                                first_sec["id"]: "Accreditation-ready synthesis referencing the verified program cohort and attainment profile."
                            }
                        })
                    }]
                }
            }]
        }
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key-for-test", "GEMINI_MODEL": "gemini-2.5-flash"}):
            with mock.patch("requests.post", return_value=fake_resp):
                ai_out, mode_ok, _note_ok = self.sne.enhance_narrative_with_gemini(
                    {"program_code": "BSEE", "offered_courses": 1},
                    rep_base["descriptive_report"],
                    timeout=2.0,
                )
        self.assertEqual(mode_ok, "AI-Enhanced Synthesis")
        updated_first = next(s for s in ai_out["per_program"] if s["id"] == first_sec["id"])
        self.assertIn("Accreditation-ready synthesis", updated_first["content"])

    def test_04_edit_persistence_and_regenerate_preserve_vs_replace(self):
        self._clear_narrative("BSEE", "2026-2027", "1st Semester")
        c1 = _make_rich_course(
            cid="C-EE-OV-1",
            program_code="BSEE",
            course_code="EE 211",
            course_title="Electrical Circuits 1",
            pass_pattern="mixed",
        )
        client = self.app_mod.app.test_client()
        tok = _login_session(client, self.users["ph_ee"])

        with mock.patch("courses_store.list_all_workflow_courses", return_value=[c1]), \
             mock.patch("semestral_program_report.courses_store.list_all_workflow_courses", return_value=[c1]), \
             mock.patch.object(self.app_mod.auth, "current_user", return_value=self.users["ph_ee"]), \
             mock.patch.object(self.app_mod, "current_user", return_value=self.users["ph_ee"]), \
             mock.patch.object(self.app_mod.auth, "_is_csrf_valid", return_value=True):
            # Save edited executive overview + custom 7-field action item
            custom_item = {
                "item_id": "custom-ee-lab01",
                "level": "program",
                "priority": "High",
                "status": "In Progress",
                "course_code": "",
                "course_id": "",
                "section": "",
                "outcome_ref": "PGO-a / Lab Readiness",
                "gap_evidence": "Oscilloscope station ratio is 1:6 in Circuits Lab.",
                "specific_actions": "Procure 4 additional digital storage oscilloscopes and update lab rubric.",
                "target_metric": "Reduce station ratio to 1:3 by 2nd Semester AY 2026-2027.",
                "responsible_owner": "Program Head (BSEE)",
                "timeline": "Before 2nd Sem AY 2026-2027",
                "required_resources": "Approved equipment PR and revised Lab Manual v3.",
                "verification_method": "Equipment inventory audit and 1-Year CQI Revisit.",
                "is_custom": True,
            }
            r_put = client.put(
                "/api/reports/semestral-program/narrative",
                headers={"X-CSRF-Token": tok},
                json={
                    "program_code": "BSEE",
                    "academic_year": "2026-2027",
                    "semester": "1st Semester",
                    "revision_status": "draft",
                    "per_program_overrides": {"executive_overview": "CUSTOM PH EXECUTIVE OVERVIEW TEXT"},
                    "action_plan_overrides": {"custom-ee-lab01": custom_item},
                    "manual_edited_sections": ["program:executive_overview"],
                    "manual_edited_action_ids": ["custom-ee-lab01"],
                },
            )
            self.assertEqual(r_put.status_code, 200, r_put.get_data(as_text=True))
            self.assertIn("no-store", r_put.headers.get("Cache-Control", ""))
            body_put = r_put.get_json()
            self.assertTrue(body_put["narrative_meta"]["has_manual_edits"])
            self.assertEqual(body_put["narrative_meta"]["edited_by_name"], "PH EE Tester")
            exec_sec = next(s for s in body_put["descriptive_report"]["per_program"] if s["id"] == "executive_overview")
            self.assertEqual(exec_sec["content"], "CUSTOM PH EXECUTIVE OVERVIEW TEXT")
            self.assertTrue(exec_sec.get("is_edited"))
            self.assertTrue(any(i["item_id"] == "custom-ee-lab01" for i in body_put["action_plan"]["all_items"]))

            # Verify persisted in SQLite overlay
            saved = self.db.get_semestral_report_narrative_db("BSEE", "2026-2027", "1st Semester")
            self.assertIsNotNone(saved)
            self.assertTrue(bool(saved.get("updated_at_pst")))

            # Regenerate with preserve_edits -> custom edit & custom item survive
            r_pres = client.post(
                "/api/reports/semestral-program/narrative/regenerate",
                headers={"X-CSRF-Token": tok},
                json={
                    "program_code": "BSEE",
                    "academic_year": "2026-2027",
                    "semester": "1st Semester",
                    "mode": "preserve_edits",
                    "include_ai": False,
                },
            )
            self.assertEqual(r_pres.status_code, 200, r_pres.get_data(as_text=True))
            bp = r_pres.get_json()
            exec_p = next(s for s in bp["descriptive_report"]["per_program"] if s["id"] == "executive_overview")
            self.assertEqual(exec_p["content"], "CUSTOM PH EXECUTIVE OVERVIEW TEXT")
            self.assertTrue(any(i["item_id"] == "custom-ee-lab01" for i in bp["action_plan"]["all_items"]))

            # Regenerate with replace_all -> overrides cleared cleanly
            r_repl = client.post(
                "/api/reports/semestral-program/narrative/regenerate",
                headers={"X-CSRF-Token": tok},
                json={
                    "program_code": "BSEE",
                    "academic_year": "2026-2027",
                    "semester": "1st Semester",
                    "mode": "replace_all",
                    "include_ai": False,
                },
            )
            self.assertEqual(r_repl.status_code, 200, r_repl.get_data(as_text=True))
            br = r_repl.get_json()
            self.assertFalse(br["narrative_meta"]["has_manual_edits"])
            exec_r = next(s for s in br["descriptive_report"]["per_program"] if s["id"] == "executive_overview")
            self.assertNotEqual(exec_r["content"], "CUSTOM PH EXECUTIVE OVERVIEW TEXT")
            self.assertFalse(any(i["item_id"] == "custom-ee-lab01" for i in br["action_plan"]["all_items"]))

    def test_05_rbac_enforcement_strict(self):
        c1 = _make_rich_course(cid="C-EE-RBAC-1", program_code="BSEE", course_code="EE 211", course_title="Circuits 1")
        client = self.app_mod.app.test_client()

        with mock.patch("courses_store.list_all_workflow_courses", return_value=[c1]), \
             mock.patch("semestral_program_report.courses_store.list_all_workflow_courses", return_value=[c1]):
            # Unauthenticated -> 401
            with mock.patch.object(self.app_mod.auth, "current_user", return_value=None), \
                 mock.patch.object(self.app_mod, "current_user", return_value=None):
                self.assertEqual(client.get("/api/reports/semestral-program?program=BSEE").status_code, 401)

            # Student -> 403
            tok_s = _login_session(client, self.users["student"])
            with mock.patch.object(self.app_mod.auth, "current_user", return_value=self.users["student"]), \
                 mock.patch.object(self.app_mod, "current_user", return_value=self.users["student"]), \
                 mock.patch.object(self.app_mod.auth, "_is_csrf_valid", return_value=True):
                self.assertEqual(client.get("/api/reports/semestral-program?program=BSEE").status_code, 403)
                self.assertEqual(
                    client.put("/api/reports/semestral-program/narrative", headers={"X-CSRF-Token": tok_s},
                               json={"program_code": "BSEE", "academic_year": "2026-2027", "semester": "1st Semester"}).status_code,
                    403,
                )

            # Cross-program Program Head (BSCE accessing BSEE) -> 403
            tok_ce = _login_session(client, self.users["ph_ce"])
            with mock.patch.object(self.app_mod.auth, "current_user", return_value=self.users["ph_ce"]), \
                 mock.patch.object(self.app_mod, "current_user", return_value=self.users["ph_ce"]), \
                 mock.patch.object(self.app_mod.auth, "_is_csrf_valid", return_value=True):
                self.assertEqual(client.get("/api/reports/semestral-program?program=BSEE&academic_year=2026-2027&semester=1st%20Semester").status_code, 403)
                self.assertEqual(
                    client.put("/api/reports/semestral-program/narrative", headers={"X-CSRF-Token": tok_ce},
                               json={"program_code": "BSEE", "academic_year": "2026-2027", "semester": "1st Semester"}).status_code,
                    403,
                )
                self.assertEqual(
                    client.post("/api/reports/semestral-program/narrative/regenerate", headers={"X-CSRF-Token": tok_ce},
                                json={"program_code": "BSEE", "academic_year": "2026-2027", "semester": "1st Semester", "mode": "replace_all"}).status_code,
                    403,
                )

            # Faculty -> read-only view allowed (can_edit_narrative=False), PUT/POST -> 403
            tok_f = _login_session(client, self.users["faculty"])
            with mock.patch.object(self.app_mod.auth, "current_user", return_value=self.users["faculty"]), \
                 mock.patch.object(self.app_mod, "current_user", return_value=self.users["faculty"]), \
                 mock.patch.object(self.app_mod.auth, "_is_csrf_valid", return_value=True):
                r_fac = client.get("/api/reports/semestral-program?program=BSEE&academic_year=2026-2027&semester=1st%20Semester")
                self.assertEqual(r_fac.status_code, 200)
                self.assertFalse(r_fac.get_json()["narrative_meta"]["can_edit_narrative"])
                self.assertEqual(
                    client.put("/api/reports/semestral-program/narrative", headers={"X-CSRF-Token": tok_f},
                               json={"program_code": "BSEE", "academic_year": "2026-2027", "semester": "1st Semester"}).status_code,
                    403,
                )

            # Program Head cannot edit "ALL"
            tok_ee = _login_session(client, self.users["ph_ee"])
            with mock.patch.object(self.app_mod.auth, "current_user", return_value=self.users["ph_ee"]), \
                 mock.patch.object(self.app_mod, "current_user", return_value=self.users["ph_ee"]), \
                 mock.patch.object(self.app_mod.auth, "_is_csrf_valid", return_value=True):
                self.assertEqual(
                    client.put("/api/reports/semestral-program/narrative", headers={"X-CSRF-Token": tok_ee},
                               json={"program_code": "ALL", "academic_year": "2026-2027", "semester": "1st Semester"}).status_code,
                    403,
                )

            # Oversight roles (Dean, QA Head, Admin) succeed
            for role_key in ("dean", "qa", "admin"):
                _login_session(client, self.users[role_key])
                with mock.patch.object(self.app_mod.auth, "current_user", return_value=self.users[role_key]), \
                     mock.patch.object(self.app_mod, "current_user", return_value=self.users[role_key]):
                    r_ok = client.get("/api/reports/semestral-program?program=BSEE&academic_year=2026-2027&semester=1st%20Semester")
                    self.assertEqual(r_ok.status_code, 200, f"{role_key} should view report")
                    self.assertTrue(r_ok.get_json()["narrative_meta"]["can_edit_narrative"], f"{role_key} should edit narrative")

    def test_06_modal_ui_5_tabs_and_css_print_safety(self):
        js_txt = (REPO_ROOT / "static" / "semestral_report_ribbon.js").read_text(encoding="utf-8")
        for token in (
            "Executive Overview",
            "Per-Program Descriptive Report",
            "Per-Course Descriptive Reports",
            "Action Plan",
            "Data Completeness",
            "Preserve Edits",
            "Replace All",
            "Regenerate from Latest Data",
            "Export Full Report PDF",
            "Export Word (.docx)",
            "Export Action Plan (.xlsx)",
            "AI-Enhanced Synthesis",
            "Deterministic Analytical Summary",
            "/api/reports/semestral-program/narrative",
            "renderChartsToDataUrls",
        ):
            self.assertIn(token, js_txt, f"Missing UI token: {token}")

        css_txt = (REPO_ROOT / "static" / "theme_and_shell.css").read_text(encoding="utf-8")
        for cls in (".srr-tabs-bar", ".srr-action-card", ".srr-action-grid-7", ".srr-regen-dialog", ".srr-completeness-table"):
            self.assertIn(cls, css_txt, f"Missing CSS selector: {cls}")

        # Verify zero html[data-theme="dark"] rules outside @media screen / @media print
        depth = 0
        media_stack = []
        leaks = []
        for lineno, line in enumerate(css_txt.splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("@media"):
                media_stack.append((depth, stripped))
            if 'html[data-theme="dark"]' in stripped and not any("screen" in m[1] or "print" in m[1] for m in media_stack):
                leaks.append(f"L{lineno}: {stripped}")
            depth += line.count("{") - line.count("}")
            while media_stack and depth <= media_stack[-1][0]:
                media_stack.pop()
        self.assertEqual(leaks, [], f"Dark mode selectors leaked outside @media screen: {leaks}")

    def test_07_white_paper_exports_pdf_docx_xlsx(self):
        c1 = _make_rich_course(
            cid="C-EE-EXP-1",
            program_code="BSEE",
            course_code="EE 211",
            course_title="Electrical Circuits 1",
            pass_pattern="mixed",
        )
        rep = self.spr.build_semestral_program_report(
            program_code="BSEE",
            academic_year="2026-2027",
            semester="1st Semester",
            user=self.users["dean"],
            courses=[c1],
            force_refresh=False,
            include_ai=False,
        )

        # PDF
        pdf_bytes = self.spr.export_semestral_report_pdf(rep)
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertGreaterEqual(len(reader.pages), 2)
        pdf_text = "\n".join(p.extract_text() or "" for p in reader.pages)
        self.assertIn("Data As Of:", pdf_text)
        self.assertIn("Action Plan", pdf_text)
        self.assertIn("Descriptive Report", pdf_text)
        pdf_upper = pdf_text.upper()
        self.assertIn("PREPARED BY", pdf_upper)
        self.assertIn("APPROVED BY", pdf_upper)
        self.assertNotIn("{'syllabi_approved'", pdf_text)

        # DOCX
        docx_bytes = self.spr.export_semestral_report_docx(rep)
        with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
            media_files = [n for n in zf.namelist() if n.startswith("word/media/")]
        self.assertGreaterEqual(len(media_files), 3, "DOCX should embed 3 high-DPI chart PNGs")
        doc = Document(io.BytesIO(docx_bytes))
        all_text = "\n".join(p.text for p in doc.paragraphs)
        self.assertIn("Action Plan", all_text)
        self.assertIn("Descriptive Report", all_text)

        # XLSX (full = 9 sheets)
        xlsx_full = self.spr.export_semestral_report_xlsx(rep, export_scope="full")
        wb_full = openpyxl.load_workbook(io.BytesIO(xlsx_full))
        for expected_sheet in (
            "Summary",
            "Courses & Compliance",
            "Grade Outcomes",
            "CLO-CDIO-IGA",
            "Attendance & CQI",
            "PGO & PI Evaluation",
            "Program Action Plan",
            "Course Action Plan",
            "Data Completeness",
        ):
            self.assertIn(expected_sheet, wb_full.sheetnames)

        # XLSX (action_plan = 3 focused sheets)
        xlsx_ap = self.spr.export_semestral_report_xlsx(rep, export_scope="action_plan")
        wb_ap = openpyxl.load_workbook(io.BytesIO(xlsx_ap))
        self.assertEqual(wb_ap.sheetnames, ["Summary & Data Coverage", "Program Action Plan", "Course Action Plan"])


if __name__ == "__main__":
    unittest.main()
