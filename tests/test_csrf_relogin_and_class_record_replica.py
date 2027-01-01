"""
Comprehensive non-destructive test suite for:
  1. Seamless Post-Logout CSRF Token Refresh & Instant Account Re-Login
     (Faculty Studio & Student Portal, standard login & Google Sign-In,
     GET /api/csrf-token, X-CSRFToken/csrf_token acceptance, JSON logout/login,
     bfcache/visibilitychange auto-refresh, single retry on csrf_expired,
     and strict zero cross-account session leakage).
  2. Removal of Stale Legacy Class Record Exports & Exact Template-First
     Replication of `samples/class record.xlsx` (openpyxl side-by-side diff,
     45-student dynamic row scaling, embedded logos, Cinzel Bold / Arial Narrow
     styles, AFG (Final, Rounded), VLOOKUP transmutation, INC/DRP handling,
     blank unapproved signatory dates, live COUNTIF Outcomes Summary & 12-bracket
     Transmuted Grade Breakdown, and read-only template integrity).

Runs strictly against an isolated temp copy of `data/` with `USE_FIREBASE=0`.
"""

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import openpyxl
from openpyxl.utils import get_column_letter
from werkzeug.security import generate_password_hash

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_PATH = REPO_ROOT / "samples" / "class record.xlsx"
EXPECTED_SAMPLE_SHA = "BA3FB712FC55831CB55E74887391EF4EAC14693FC2015EEE6A7BD5D1FF2FECE6"


def _make_mock_blueprint(num_students: int = 45, include_special: bool = True):
    from models import SyllabusBlueprint

    students = []
    for i in range(1, num_students + 1):
        remarks = ""
        if include_special and i == 3:
            remarks = "INC"
        elif include_special and i == 5:
            remarks = "DRP"
        # Produce varied realistic scores (high, borderline 74.5 -> 75, fail)
        if i == 1:
            ga, q, ex = 95, 92, 55
        elif i == 2:
            ga, q, ex = 40, 35, 18
        else:
            ga = 65 + (i % 30)
            q = 60 + (i % 35)
            ex = 30 + (i % 28)
        students.append({
            "student_id": f"2026-{i:05d}",
            "name": f"Student{i:02d}, Mock Learner",
            "program_code": "BSEE",
            "section": "EE 2A",
            "remarks": remarks,
            "special_status": remarks,
            "scores": {
                "GA1": ga, "GA2": ga, "Q1": q, "Q2": q, "MTE": ex,
                "GA3": ga, "GA4": ga, "Q3": q, "Q4": q, "FTE": ex,
            },
            "clo_scores": {
                "MTE__CLO1": int(ex * 0.5), "MTE__CLO2": int(ex * 0.5),
                "FTE__CLO1": int(ex * 0.5), "FTE__CLO2": int(ex * 0.5),
            },
        })

    data = {
        "metadata": {
            "course_code": "EE 211",
            "course_title": "Electrical Circuits 1",
            "program_code": "BSEE",
            "program_name": "Bachelor of Science in Electrical Engineering",
            "section": "EE 2A",
            "schedule": "TTh 01:00 PM - 02:30 PM",
            "room": "EE Lab",
            "credit_units": "3",
            "semester": "1st Semester",
            "academic_year": "2026-2027",
            "semester_ay": "1st Semester, A.Y. 2026-2027",
            "faculty_name": "Elwin Jay J. Tano",
            "faculty_rank": "Assistant Professor I",
            "program_head_name": "Charito O. Claro",
            "dean_name": "Joie D. Cataytay",
        },
        "passing_percentage": 75.0,
        "midterm_weight": 50.0,
        "final_weight": 50.0,
        "course_outcomes": [
            {"co_id": "CLO1", "description": "Analyze DC circuits."},
            {"co_id": "CLO2", "description": "Analyze AC circuits."},
        ],
        "categories": [
            {
                "category_id": "m_fa1", "term": "Midterm", "assessment_type": "FA", "assessment_code": "FA1",
                "name": "Group Activity", "weight_pct": 0.0,
                "items": [
                    {"item_id": "GA1", "name": "GA1", "co_id": "CLO1", "max_score": 100, "weight_pct": 50, "date": "2026-09-01"},
                    {"item_id": "GA2", "name": "GA2", "co_id": "CLO2", "max_score": 100, "weight_pct": 50},
                ],
            },
            {
                "category_id": "m_sa2", "term": "Midterm", "assessment_type": "SA", "assessment_code": "SA2",
                "name": "Quiz", "weight_pct": 40.0,
                "items": [
                    {"item_id": "Q1", "name": "Q1", "co_id": "CLO1", "max_score": 100, "weight_pct": 50},
                    {"item_id": "Q2", "name": "Q2", "co_id": "CLO2", "max_score": 100, "weight_pct": 50},
                ],
            },
            {
                "category_id": "m_sa3", "term": "Midterm", "assessment_type": "SA", "assessment_code": "SA3",
                "name": "Exam", "weight_pct": 60.0,
                "items": [
                    {"item_id": "MTE", "name": "MTE", "co_id": "CLO1, CLO2", "max_score": 60, "clo_points": {"CLO1": 30, "CLO2": 30}},
                ],
            },
            {
                "category_id": "f_fa1", "term": "Final", "assessment_type": "FA", "assessment_code": "FA1",
                "name": "Group Activity", "weight_pct": 0.0,
                "items": [
                    {"item_id": "GA3", "name": "GA3", "co_id": "CLO1", "max_score": 100, "weight_pct": 50},
                    {"item_id": "GA4", "name": "GA4", "co_id": "CLO2", "max_score": 100, "weight_pct": 50},
                ],
            },
            {
                "category_id": "f_sa2", "term": "Final", "assessment_type": "SA", "assessment_code": "SA2",
                "name": "Quiz", "weight_pct": 40.0,
                "items": [
                    {"item_id": "Q3", "name": "Q3", "co_id": "CLO1", "max_score": 100, "weight_pct": 50},
                    {"item_id": "Q4", "name": "Q4", "co_id": "CLO2", "max_score": 100, "weight_pct": 50},
                ],
            },
            {
                "category_id": "f_sa3", "term": "Final", "assessment_type": "SA", "assessment_code": "SA3",
                "name": "Exam", "weight_pct": 60.0,
                "items": [
                    {"item_id": "FTE", "name": "FTE", "co_id": "CLO1, CLO2", "max_score": 60, "clo_points": {"CLO1": 30, "CLO2": 30}},
                ],
            },
        ],
        "students": students,
    }
    return SyllabusBlueprint.from_dict(data)


class TestCsrfReloginAndClassRecordReplica(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="csrf_cr_test_")
        cls._data_dir = Path(cls._tmp.name) / "data"
        shutil.copytree(REPO_ROOT / "data", cls._data_dir)
        cls._prev_env = {
            "DATA_DIR": os.environ.get("DATA_DIR"),
            "DATABASE_PATH": os.environ.get("DATABASE_PATH"),
            "USE_FIREBASE": os.environ.get("USE_FIREBASE"),
        }
        os.environ["DATA_DIR"] = str(cls._data_dir)
        os.environ["DATABASE_PATH"] = str(cls._data_dir / "academic_catalog.db")
        os.environ["USE_FIREBASE"] = "0"

        import app as app_mod
        import auth as auth_mod
        import excel_generator as eg
        import student_store as ss

        cls.app_mod = app_mod
        cls.auth_mod = auth_mod
        cls.eg = eg
        cls.ss = ss
        cls.app_mod.app.config["WTF_CSRF_ENABLED"] = True

        cls.mock_users = {
            "mock_fac_a": {
                "username": "mock_fac_a",
                "password_hash": generate_password_hash("PassA#123"),
                "full_name": "Mock Faculty A",
                "email": "faca@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["faculty"],
                "program_codes": ["BSEE"],
                "must_change_password": False,
            },
            "mock_fac_b": {
                "username": "mock_fac_b",
                "password_hash": generate_password_hash("PassB#456"),
                "full_name": "Mock Faculty B",
                "email": "facb@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["faculty"],
                "program_codes": ["BSCE"],
                "must_change_password": False,
            },
        }
        cls.mock_students = {
            "2026-90001": {
                "student_id": "2026-90001",
                "full_name": "Mock Student Alpha",
                "email": "alpha@usep.edu.ph",
            },
            "2026-90002": {
                "student_id": "2026-90002",
                "full_name": "Mock Student Beta",
                "email": "beta@usep.edu.ph",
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

    def test_01_csrf_endpoint_headers_and_rotation(self):
        client = self.app_mod.app.test_client()
        r1 = client.get("/api/csrf-token")
        self.assertEqual(r1.status_code, 200)
        self.assertIn("no-store", r1.headers.get("Cache-Control", ""))
        self.assertIn("Cookie", r1.headers.get("Vary", ""))
        tok1 = r1.get_json()["csrf_token"]
        self.assertTrue(len(tok1) >= 20)

        # Without rotate, same session returns same valid token
        r2 = client.get("/api/csrf-token")
        self.assertEqual(r2.get_json()["csrf_token"], tok1)

        # With rotate=1, issues a fresh distinct token
        r3 = client.get("/api/csrf-token?rotate=1")
        tok3 = r3.get_json()["csrf_token"]
        self.assertTrue(len(tok3) >= 20)
        self.assertNotEqual(tok3, tok1)

    def test_02_faculty_logout_and_immediate_relogin_no_refresh(self):
        client = self.app_mod.app.test_client()
        with mock.patch.object(self.auth_mod, "_load_users", return_value=self.mock_users):
            # 1. GET /login issues fresh token + no-store
            r_get = client.get("/login")
            self.assertEqual(r_get.status_code, 200)
            self.assertIn("no-store", r_get.headers.get("Cache-Control", ""))
            html = r_get.get_data(as_text=True)
            self.assertIn('<meta name="csrf-token"', html)
            self.assertIn("auth_session_cleanup.js?v=20270101c", html)
            m = re.search(r'name="_csrf"\s+value="([^"]+)"', html)
            self.assertIsNotNone(m)
            tok_a = m.group(1)

            # 2. Login as Mock User A (JSON fetch mode)
            r_la = client.post(
                "/login",
                data={"username": "mock_fac_a", "password": "PassA#123", "_csrf": tok_a},
                headers={"X-Requested-With": "fetch", "Accept": "application/json", "X-CSRFToken": tok_a},
            )
            self.assertEqual(r_la.status_code, 200, r_la.get_data(as_text=True))
            self.assertTrue(r_la.get_json()["success"])

            # 3. Logout via fetch (expects 200 JSON, NOT 302 race)
            r_out = client.post(
                "/logout",
                headers={"X-Requested-With": "fetch", "Accept": "application/json"},
            )
            self.assertEqual(r_out.status_code, 200)
            self.assertTrue(r_out.get_json()["success"])
            self.assertIn("no-store", r_out.headers.get("Cache-Control", ""))

            # 4. Stale token from User A on immediate User B POST -> 403 csrf_expired + fresh token!
            r_stale = client.post(
                "/login",
                data={"username": "mock_fac_b", "password": "PassB#456", "_csrf": tok_a},
                headers={"X-Requested-With": "fetch", "Accept": "application/json"},
            )
            self.assertEqual(r_stale.status_code, 403)
            stale_json = r_stale.get_json()
            self.assertEqual(stale_json["error_code"], "csrf_expired")
            fresh_tok = stale_json["csrf_token"]
            self.assertTrue(len(fresh_tok) >= 20)

            # 5. Immediate retry with fresh token logs in Mock User B with ZERO User A leakage
            r_lb = client.post(
                "/login",
                data={"username": "mock_fac_b", "password": "PassB#456", "_csrf": fresh_tok},
                headers={"X-Requested-With": "fetch", "Accept": "application/json", "X-CSRF-Token": fresh_tok},
            )
            self.assertEqual(r_lb.status_code, 200, r_lb.get_data(as_text=True))
            self.assertTrue(r_lb.get_json()["success"])
            with client.session_transaction() as sess:
                self.assertEqual(sess.get("username"), "mock_fac_b")
                self.assertNotEqual(sess.get("username"), "mock_fac_a")

            # 6. Wrong password with valid token -> 401 invalid_credentials (NOT csrf_expired)
            r_out2 = client.post("/logout", headers={"X-Requested-With": "fetch", "Accept": "application/json"})
            self.assertEqual(r_out2.status_code, 200)
            tok_c = client.get("/api/csrf-token").get_json()["csrf_token"]
            r_bad = client.post(
                "/login",
                data={"username": "mock_fac_b", "password": "WrongPassword", "_csrf": tok_c},
                headers={"X-Requested-With": "fetch", "Accept": "application/json"},
            )
            self.assertEqual(r_bad.status_code, 401)
            self.assertEqual(r_bad.get_json()["error_code"], "invalid_credentials")

    def test_03_student_logout_and_relogin_plus_google_csrf_expired(self):
        client = self.app_mod.app.test_client()

        def _fake_verify(sid, secret):
            st = self.mock_students.get(sid)
            if st and secret == "StudPass#1":
                return True, st, ""
            return False, None, "Invalid credentials"

        with mock.patch.object(self.ss, "verify_student_login", side_effect=_fake_verify):
            r_g = client.get("/student/login?signed_out=1")
            self.assertEqual(r_g.status_code, 200)
            self.assertIn("no-store", r_g.headers.get("Cache-Control", ""))
            html = r_g.get_data(as_text=True)
            self.assertIn("auth_session_cleanup.js?v=20270101c", html)
            tok1 = re.search(r'name="_csrf"\s+value="([^"]+)"', html).group(1)

            # Student A login
            r_a = client.post(
                "/student/login",
                data={"student_id": "2026-90001", "secret": "StudPass#1", "_csrf": tok1},
                headers={"X-Requested-With": "fetch", "Accept": "application/json"},
            )
            self.assertEqual(r_a.status_code, 200, r_a.get_data(as_text=True))

            # Student A logout (JSON fetch)
            r_out = client.post("/student/logout", headers={"X-Requested-With": "fetch", "Accept": "application/json"})
            self.assertEqual(r_out.status_code, 200)
            self.assertTrue(r_out.get_json()["success"])

            # Missing CSRF on Student Portal POST is now STRICTLY rejected with csrf_expired + fresh token!
            r_miss = client.post(
                "/student/login",
                data={"student_id": "2026-90002", "secret": "StudPass#1"},
                headers={"X-Requested-With": "fetch", "Accept": "application/json"},
            )
            self.assertEqual(r_miss.status_code, 403)
            self.assertEqual(r_miss.get_json()["error_code"], "csrf_expired")
            tok2 = r_miss.get_json()["csrf_token"]

            # Student B login with fresh token succeeds
            r_b = client.post(
                "/student/login",
                data={"student_id": "2026-90002", "secret": "StudPass#1", "_csrf": tok2},
                headers={"X-Requested-With": "fetch", "Accept": "application/json"},
            )
            self.assertEqual(r_b.status_code, 200)
            with client.session_transaction() as sess:
                self.assertEqual(sess.get("student_id"), "2026-90002")

            # Google login CSRF expired returns 403 csrf_expired + fresh token + no-store
            for ep in ("/auth/google-login", "/student/google-login"):
                rg = client.post(ep, json={"id_token": "fake", "_csrf": "definitely-stale"})
                self.assertEqual(rg.status_code, 403)
                self.assertIn("no-store", rg.headers.get("Cache-Control", ""))
                body = rg.get_json()
                self.assertEqual(body["error_code"], "csrf_expired")
                self.assertTrue(len(body.get("csrf_token") or "") >= 20)

    def test_04_client_js_contracts_and_sw_v13(self):
        sw_txt = (REPO_ROOT / "static" / "sw.js").read_text(encoding="utf-8")
        self.assertIn("usep-obe-static-v14", sw_txt)
        self.assertIn("'/static/approved_syllabus_loader.js'", sw_txt)
        self.assertIn("'/api/csrf-token'", sw_txt)
        self.assertIn("'/student/logout'", sw_txt)

        node = shutil.which("node")
        self.assertIsNotNone(node)
        for name in ("auth_session_cleanup.js", "google_auth.js", "sw.js"):
            r = subprocess.run([node, "--check", str(REPO_ROOT / "static" / name)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"{name} failed node --check: {r.stderr}")

    def test_05_legacy_exports_removed_and_sample_untouched(self):
        # Verify stale pre-generated class record files were deleted
        for legacy in (
            "EE 211_EE 2A_OBE_Class_Record.xlsx",
            "EE_211_EE_2A_OBE_Class_Record.xlsx",
            "EE_312_BSEE_3A_OBE_Class_Record.xlsx",
        ):
            self.assertFalse((REPO_ROOT / "exports" / legacy).exists(), f"Legacy export still exists: {legacy}")

        # Verify reference sample SHA-256 unchanged
        self.assertTrue(SAMPLE_PATH.exists())
        sha = hashlib.sha256(SAMPLE_PATH.read_bytes()).hexdigest().upper()
        self.assertEqual(sha, EXPECTED_SAMPLE_SHA)

        # Verify resolve_class_record_template_path works
        resolved = self.eg.resolve_class_record_template_path()
        self.assertTrue(Path(resolved).exists())

    def test_06_class_record_exact_replica_diff_and_45_student_scaling(self):
        bp = _make_mock_blueprint(num_students=45, include_special=True)
        out_bytes = self.eg.generate_class_record_workbook(bp, doc=None, cr_workflow={"status": "draft"})

        # Write to isolated temp file to mimic full round-trip
        with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tf:
            tf.write(out_bytes)
            tmp_out = tf.name
        try:
            wb_ref = openpyxl.load_workbook(SAMPLE_PATH, data_only=False)
            wb_gen = openpyxl.load_workbook(tmp_out, data_only=False)

            # Four-sheet export: Class Record, CLO Report (FM-USeP-MID-10), CDIO & IGA Report, CQI Plan
            self.assertEqual(len(wb_gen.sheetnames), 4)
            self.assertEqual(wb_gen.sheetnames, ["EE 211_EE 2A", "CLO Report (FM-USeP-MID-10)", "CDIO & IGA Report", "CQI Plan"])
            self.assertEqual(wb_gen.active.title, "EE 211_EE 2A")
            self.assertNotIn("Setup", wb_gen.sheetnames)
            self.assertNotIn("CLO & CQI Report", wb_gen.sheetnames)

            ws_ref = wb_ref.active
            ws_gen = wb_gen["EE 211_EE 2A"]

            # Sheet view, freeze panes, print setup parity
            self.assertEqual(ws_gen.freeze_panes, ws_ref.freeze_panes)
            self.assertEqual(ws_gen.views.sheetView[0].showGridLines, ws_ref.views.sheetView[0].showGridLines)
            self.assertEqual(str(ws_gen.page_setup.paperSize), str(ws_ref.page_setup.paperSize))
            self.assertTrue(ws_gen.sheet_properties.pageSetUpPr.fitToPage)
            self.assertEqual(ws_gen.page_setup.fitToWidth, 1)

            # Embedded institutional logos (2 images: USeP seal + CoE logo)
            self.assertEqual(len(ws_gen._images), 2)

            # Typography & header fill parity
            self.assertEqual(ws_gen["A2"].font.name, ws_ref["A2"].font.name)  # Cinzel Bold
            self.assertEqual(ws_gen["A2"].font.size, ws_ref["A2"].font.size)
            self.assertEqual(ws_gen["A7"].font.name, ws_ref["A7"].font.name)  # Arial Narrow
            self.assertEqual(ws_gen["A7"].fill.start_color.rgb, ws_ref["A7"].fill.start_color.rgb)  # FFC0C0C0

            # Metadata populated completely
            self.assertEqual(ws_gen["A7"].value, "EE 211")
            self.assertEqual(ws_gen["C7"].value, "ELECTRICAL CIRCUITS 1")
            self.assertEqual(ws_gen["C9"].value, "TTh 01:00 PM - 02:30 PM")
            self.assertEqual(ws_gen["C10"].value, "EE Lab")
            self.assertEqual(ws_gen["C11"].value, "EE 2A")
            self.assertIn("Electrical Engineering", str(ws_gen["C12"].value))
            self.assertEqual(ws_gen["C15"].value, 3)

            # Locate AFG, AFG (Final, Rounded), GRADES, REMARKS columns dynamically
            hdr_r8 = {c: str(ws_gen.cell(8, c).value or "").strip().upper() for c in range(1, ws_gen.max_column + 1)}
            afg_col = next(c for c, v in hdr_r8.items() if v == "AVERAGE FINAL GRADE")
            afg_rnd_col = afg_col + 1
            fin_col = afg_col + 2
            rem_col = afg_col + 3
            self.assertEqual(ws_gen.cell(8, afg_rnd_col).value, "AFG (Final, Rounded)")
            self.assertEqual(ws_gen.cell(8, fin_col).value, "GRADES")
            self.assertEqual(ws_gen.cell(8, rem_col).value, "REMARKS")

            # Verify 45-student dynamic scaling (rows 18..62)
            self.assertEqual(ws_gen.cell(18, 1).value, 1)
            self.assertEqual(ws_gen.cell(62, 1).value, 45)
            self.assertEqual(ws_gen.cell(63, 3).value, "---nothing follows---")
            self.assertEqual(ws_gen.cell(64, 3).value, "CLASS AVERAGE")

            # Formulas on row 18 (regular), row 20 (INC), row 22 (DRP)
            afg_l = get_column_letter(afg_col)
            rnd_l = get_column_letter(afg_rnd_col)
            fin_l = get_column_letter(fin_col)
            self.assertEqual(ws_gen.cell(18, afg_rnd_col).value, f'=IF({afg_l}18="","",ROUND({afg_l}18,0))')
            self.assertEqual(ws_gen.cell(18, afg_rnd_col).number_format, "0")
            self.assertIn(f"VLOOKUP({rnd_l}18,", str(ws_gen.cell(18, fin_col).value))
            self.assertEqual(ws_gen.cell(20, fin_col).value, "INC")
            self.assertEqual(ws_gen.cell(22, fin_col).value, "DRP")
            self.assertIn("INC", str(ws_gen.cell(18, rem_col).value))
            self.assertIn("DRP", str(ws_gen.cell(18, rem_col).value))

            # Draft workflow leaves signatory dates BLANK
            sig_row = 66
            self.assertEqual(ws_gen.cell(sig_row, 1).value, "SUBMITTED BY:")
            self.assertIsNone(ws_gen.cell(sig_row, 6).value)  # Faculty Date blank in draft
            self.assertIsNone(ws_gen.cell(sig_row, 18).value)  # PH Date blank in draft

            # Grade Outcomes Summary (COUNTIF) + 12-Bracket Transmuted Breakdown
            all_vals = [str(ws_gen.cell(r, c).value or "") for r in range(65, ws_gen.max_row + 1) for c in range(1, 10)]
            joined = "\n".join(all_vals)
            for expected in ("Passed", "Failed", "Dropped", "Incomplete", "TOTAL", "1.25", "1.75", "2.25", "2.75", "INC", "DRP", "COUNTIF"):
                self.assertIn(expected, joined, f"Missing footer summary token: {expected}")
        finally:
            try:
                os.unlink(tmp_out)
            except Exception:
                pass

    def test_07_packaging_guard_edge_sanitization_and_api_diagnostics(self):
        # 1. Verify .gcloudignore explicitly retains samples/class record.xlsx & Dockerfile guards it
        gi_txt = (REPO_ROOT / ".gcloudignore").read_text(encoding="utf-8")
        self.assertIn("samples/*", gi_txt)
        self.assertIn("!samples/class record.xlsx", gi_txt)
        df_txt = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn('/app/samples/class record.xlsx', df_txt)

        # 2. Edge cases: 0 students + None metadata + formula injection + control char + NaN/Inf
        from models import SyllabusBlueprint
        bp_zero = SyllabusBlueprint.from_dict({
            "metadata": {"course_code": "EE 101", "course_title": "Intro\x07Course", "section": "1A", "faculty_name": None, "program_head_name": None, "dean_name": None},
            "students": [],
            "categories": [],
        })
        b_zero = self.eg.generate_class_record_workbook(bp_zero)
        self.assertTrue(b_zero.startswith(b"PK"))
        wb_z = openpyxl.load_workbook(io.BytesIO(b_zero), data_only=False)
        self.assertEqual(len(wb_z.active._images), 2)
        self.assertNotIn("\x07", str(wb_z.active["C7"].value or ""))

        bp_edge = _make_mock_blueprint(num_students=3, include_special=True)
        bp_edge.students[0].last_name = "=CMD|' /C calc'!A0"
        bp_edge.students[0].first_name = "Test"
        bp_edge.students[0].scores["Q1"] = float("nan")
        bp_edge.students[1].last_name = "+Malicious Name"
        bp_edge.students[1].first_name = "Test"
        bp_edge.students[1].scores["Q1"] = float("inf")
        b_edge = self.eg.generate_class_record_workbook(bp_edge)
        self.assertTrue(b_edge.startswith(b"PK"))
        wb_e = openpyxl.load_workbook(io.BytesIO(b_edge), data_only=False)
        self.assertTrue(str(wb_e.active["C18"].value).startswith("'="))
        self.assertTrue(str(wb_e.active["C19"].value).startswith("'+"))

        # 3. POST /api/export-excel 200 MIME + no-store + PK header & 500 structured error_id
        client = self.app_mod.app.test_client()
        bp_ok = _make_mock_blueprint(num_students=4, include_special=True)
        with mock.patch.object(self.app_mod, "current_user", return_value=self.mock_users["mock_fac_a"]), \
             mock.patch.object(self.auth_mod, "current_user", return_value=self.mock_users["mock_fac_a"]), \
             mock.patch.object(self.app_mod, "EXPORTS_DIR", self._tmp.name):
            r_ok = client.post("/api/export-excel", json={"course_id": "", "blueprint": bp_ok.to_dict()})
            self.assertEqual(r_ok.status_code, 200)
            self.assertEqual(
                r_ok.mimetype,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
            self.assertIn("attachment", r_ok.headers.get("Content-Disposition", ""))
            self.assertIn("no-store", r_ok.headers.get("Cache-Control", ""))
            self.assertTrue(r_ok.data.startswith(b"PK"))

            with mock.patch.object(
                self.app_mod,
                "generate_class_record_workbook",
                side_effect=FileNotFoundError("Class record template not found"),
            ):
                r_err = client.post("/api/export-excel", json={"course_id": "c_mock", "blueprint": bp_ok.to_dict()})
            self.assertEqual(r_err.status_code, 500)
            self.assertIn("no-store", r_err.headers.get("Cache-Control", ""))
            err_json = r_err.get_json()
            self.assertEqual(err_json.get("reason"), "missing_template")
            self.assertTrue(len(err_json.get("error_id") or "") >= 6)
            self.assertNotIn("Traceback", r_err.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
