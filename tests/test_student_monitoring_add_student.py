"""Non-destructive end-to-end tests for Student Monitoring '+ Add Student' & Portal Provisioning."""

import copy
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# Isolate DATA_DIR / DATABASE_PATH / USE_FIREBASE BEFORE importing application modules.
_ORIG_REPO_ROOT = Path(__file__).resolve().parent.parent
_TEMP_ROOT = Path(tempfile.mkdtemp(prefix="usep_add_student_test_"))
_TEMP_DATA = _TEMP_ROOT / "data"
shutil.copytree(_ORIG_REPO_ROOT / "data", _TEMP_DATA)

os.environ["DATA_DIR"] = str(_TEMP_DATA)
os.environ["DATABASE_PATH"] = str(_TEMP_DATA / "academic_catalog.db")
os.environ["USE_FIREBASE"] = "0"
os.environ["FORCE_HTTPS_COOKIES"] = "0"
os.environ["FLASK_ENV"] = "testing"

if str(_ORIG_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_ORIG_REPO_ROOT))

import app as app_module
import auth
import db_persistence
import session_tracker
import student_monitoring_engine
import student_provisioning
import student_store


def _make_user(
    username: str,
    role: str,
    *,
    full_name: str = "Test Actor",
    email: str = "",
    program_codes=None,
    is_enrollment_adviser: bool = False,
    is_pure_staff: bool = False,
    extra_roles=None,
):
    roles = list(extra_roles or [])
    if role not in roles:
        roles.append(role)
    if is_enrollment_adviser and "enrollment_adviser" not in roles:
        roles.append("enrollment_adviser")
    return {
        "username": username,
        "full_name": full_name,
        "role": role,
        "roles": roles,
        "workflow_roles": list(roles),
        "email": email or f"{username}@usep.edu.ph",
        "program_codes": list(program_codes or []),
        "is_enrollment_adviser": is_enrollment_adviser,
        "is_pure_staff": is_pure_staff,
        "must_change_password": False,
        "can_access_faculty_tools": role not in ("student", "staff"),
    }


def _csrf_headers(client, token: str):
    return {"X-CSRF-Token": token, "X-CSRFToken": token, "Content-Type": "application/json"}


def _prime_csrf(client):
    with client.session_transaction() as sess:
        tok = sess.get("_csrf") or "test-csrf-token-12345"
        sess["_csrf"] = tok
        return tok


def _set_logged_in_user(client, user_dict):
    with client.session_transaction() as sess:
        sess.clear()
        sess["username"] = user_dict["username"]
        sess["role"] = user_dict["role"]
        sess["email"] = user_dict["email"]
        sess["full_name"] = user_dict["full_name"]
        sess["must_change_password"] = False
        sess["_csrf"] = "test-csrf-token-12345"
        sess["last_activity_ts"] = 9999999999
    return "test-csrf-token-12345"


class TestStudentMonitoringAddStudent(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app_module.app.config["TESTING"] = True
        app_module.app.config["WTF_CSRF_ENABLED"] = True
        # Ensure clean sqlite schema with profile_meta_json
        db_persistence.init_db()

    @classmethod
    def tearDownClass(cls):
        try:
            shutil.rmtree(_TEMP_ROOT, ignore_errors=True)
        except Exception:
            pass

    def setUp(self):
        self.client = app_module.app.test_client()
        self.ea_bsee = _make_user(
            "ea_bsee_test",
            "faculty",
            full_name="Engr. BSEE Adviser",
            email="ea.bsee.test@usep.edu.ph",
            program_codes=["BSEE"],
            is_enrollment_adviser=True,
        )
        self.ph_bsee = _make_user(
            "ph_bsee_test",
            "program_head",
            full_name="Engr. BSEE Head",
            email="ph.bsee.test@usep.edu.ph",
            program_codes=["BSEE"],
        )
        self.admin = _make_user(
            "admin_test",
            "admin",
            full_name="College Admin",
            email="admin.test@usep.edu.ph",
            program_codes=["*"],
        )
        self.dean = _make_user(
            "dean_test",
            "dean",
            full_name="College Dean",
            email="dean.test@usep.edu.ph",
            program_codes=["*"],
        )
        self.assoc_dean = _make_user(
            "assoc_dean_test",
            "associate_dean",
            full_name="Associate Dean",
            email="assoc.dean.test@usep.edu.ph",
            program_codes=["*"],
        )
        self.staff = _make_user(
            "staff_test",
            "staff",
            full_name="College Staff",
            email="staff.test@usep.edu.ph",
            program_codes=["*"],
            is_pure_staff=True,
        )
        self.untagged_faculty = _make_user(
            "fac_plain_test",
            "faculty",
            full_name="Plain Faculty",
            email="fac.plain.test@usep.edu.ph",
            program_codes=["BSEE"],
        )
        self.qa_only = _make_user(
            "qa_only_test",
            "qa_head",
            full_name="QA Head",
            email="qa.only.test@usep.edu.ph",
            program_codes=["*"],
        )
        self._mock_users_db = {
            self.untagged_faculty["username"]: dict(self.untagged_faculty),
            self.admin["username"]: dict(self.admin),
            self.ph_bsee["username"]: dict(self.ph_bsee),
        }

    def _call_as(self, user, method, path, json_body=None, csrf_override=None):
        token = _prime_csrf(self.client) if csrf_override is None else csrf_override
        headers = _csrf_headers(self.client, token)
        with mock.patch.object(app_module, "current_user", return_value=user), \
             mock.patch.object(auth, "current_user", return_value=user), \
             mock.patch.object(auth, "is_session_idle_expired", return_value=False), \
             mock.patch.object(auth, "_load_users", return_value=copy.deepcopy(self._mock_users_db)):
            fn = getattr(self.client, method.lower())
            return fn(path, data=json.dumps(json_body) if json_body is not None else None, headers=headers)

    def test_01_add_provision_and_no_plaintext_secrets(self):
        payload = {
            "student_id": "2026-88001",
            "last_name": "Dela Cruz",
            "first_name": "Juan",
            "middle_name": "Santos",
            "email": "juan.delacruz.88001@usep.edu.ph",
            "program_code": "BSEE",
            "year_level": "2nd Year",
            "entry_academic_year": "2026-2027",
            "entry_semester": "1st Semester",
            "curriculum_version": "2023 Curriculum",
            "grant_portal_access": True,
        }
        import io, logging
        log_buf = io.StringIO()
        handler = logging.StreamHandler(log_buf)
        root_logger = logging.getLogger()
        root_logger.addHandler(handler)
        try:
            resp = self._call_as(self.ea_bsee, "POST", "/api/student-monitoring/students", payload)
        finally:
            root_logger.removeHandler(handler)
        self.assertEqual(resp.status_code, 201, resp.get_data(as_text=True))
        self.assertIn("no-store", resp.headers.get("Cache-Control", ""))
        data = resp.get_json()
        self.assertTrue(data["success"])
        self.assertEqual(data["action"], "created")

        st = data["student"]
        prov = data["provisioning"]
        self.assertEqual(st["student_id"], "2026-88001")
        self.assertEqual(st["source"], "manual_monitoring")
        self.assertEqual(st["created_by"]["username"], self.ea_bsee["username"])
        self.assertTrue(st["created_at_pst"])
        self.assertTrue(st["portal_access_enabled"])
        self.assertEqual(st["portal_access_status"], "Pending First Sign-In")
        self.assertNotIn("password_hash", st)
        self.assertTrue(prov["portal_access_enabled"])
        temp_pw = prov["temporary_password"]
        self.assertIsInstance(temp_pw, str)
        self.assertGreaterEqual(len(temp_pw), 12)
        self.assertTrue(prov["must_change_password"])
        self.assertNotIn(temp_pw, log_buf.getvalue())

        # Confirm zero plaintext temporary password in SQLite or students.json
        db_row = db_persistence.get_student_by_id("2026-88001")
        self.assertIsNotNone(db_row)
        self.assertNotIn(temp_pw, json.dumps(db_row))
        self.assertTrue(str(db_row.get("password_hash") or "").startswith(("scrypt:", "pbkdf2:")))
        students_json_path = _TEMP_DATA / "students.json"
        if students_json_path.exists():
            self.assertNotIn(temp_pw, students_json_path.read_text(encoding="utf-8", errors="replace"))

        # Confirm Student Portal login with temp password works, legacy bypasses fail!
        login_client = app_module.app.test_client()
        tok = _prime_csrf(login_client)

        # Reject default student123
        r_def = login_client.post(
            "/student/login",
            data=json.dumps({"student_id": "2026-88001", "secret": "student123"}),
            headers=_csrf_headers(login_client, tok),
        )
        self.assertEqual(r_def.status_code, 401)

        # Reject last name bypass
        r_ln = login_client.post(
            "/student/login",
            data=json.dumps({"student_id": "2026-88001", "secret": "Dela Cruz"}),
            headers=_csrf_headers(login_client, tok),
        )
        self.assertEqual(r_ln.status_code, 401)

        # Reject blank password bypass
        r_blank = login_client.post(
            "/student/login",
            data=json.dumps({"student_id": "2026-88001", "secret": ""}),
            headers=_csrf_headers(login_client, tok),
        )
        self.assertEqual(r_blank.status_code, 401)

        # Accept exact one-time temporary password
        r_ok = login_client.post(
            "/student/login",
            data=json.dumps({"student_id": "2026-88001", "secret": temp_pw}),
            headers=_csrf_headers(login_client, tok),
        )
        self.assertEqual(r_ok.status_code, 200, r_ok.get_data(as_text=True))

        # Student sees own dashboard & /api/student-monitoring/me, blocked from faculty monitoring
        r_dash = login_client.get("/student/dashboard")
        self.assertEqual(r_dash.status_code, 200)
        self.assertIn("mustChangePasswordBanner", r_dash.get_data(as_text=True))
        r_me = login_client.get("/api/student-monitoring/me")
        self.assertIn(r_me.status_code, (200, 404))  # 200 if enrolled/manual, never 500
        r_dir = login_client.get("/api/student-monitoring/directory")
        self.assertEqual(r_dir.status_code, 403)
        r_add = login_client.post(
            "/api/student-monitoring/students",
            data=json.dumps({"student_id": "2026-88099"}),
            headers=_csrf_headers(login_client, _prime_csrf(login_client)),
        )
        self.assertEqual(r_add.status_code, 403)

        # Change password transitions portal_access_status -> Active
        tok_after = _prime_csrf(login_client)
        r_cp = login_client.post(
            "/api/student/change-password",
            data=json.dumps({
                "current_password": temp_pw,
                "new_password": "NewStrong!Password2027",
                "confirm_password": "NewStrong!Password2027",
            }),
            headers=_csrf_headers(login_client, tok_after),
        )
        self.assertEqual(r_cp.status_code, 200, r_cp.get_data(as_text=True))
        updated_row = db_persistence.get_student_by_id("2026-88001")
        self.assertFalse(updated_row.get("must_change_password"))
        self.assertEqual(updated_row.get("portal_access_status"), "Active")

        # Verify @usep.edu.ph Google login lookup finds the newly added student
        matched = app_module._find_student_profile_by_email("juan.delacruz.88001@usep.edu.ph")
        self.assertIsNotNone(matched)
        self.assertEqual(matched["student_id"], "2026-88001")

    def test_02_zero_grade_cohort_sorting_tor_and_class_record_merge(self):
        # Create two students in 2026 cohort to test natural integer suffix sorting (-00002 before -00010)
        for sid, lname in (("2026-00010", "Ten"), ("2026-00002", "Two")):
            r = self._call_as(self.admin, "POST", "/api/student-monitoring/students", {
                "student_id": sid,
                "last_name": lname,
                "first_name": "Cohort",
                "email": f"cohort.{sid.replace('-', '')}@usep.edu.ph",
                "program_code": "BSEE",
                "year_level": "2nd Year",
                "entry_academic_year": "2026-2027",
                "entry_semester": "1st Semester",
                "grant_portal_access": True,
            })
            self.assertEqual(r.status_code, 201, r.get_data(as_text=True))

        r_dir = self._call_as(self.admin, "GET", "/api/student-monitoring/directory?batch=2026-xxxxx")
        self.assertEqual(r_dir.status_code, 200, r_dir.get_data(as_text=True))
        dir_json = r_dir.get_json()
        self.assertTrue(dir_json["can_manage_students"])
        self.assertIn("BSEE", dir_json["available_programs"])

        batch_2026 = next((g for g in dir_json["cohort_groups"] if g["cohort_key"] == "2026-xxxxx"), None)
        self.assertIsNotNone(batch_2026)
        sids_2026 = [s["student_id"] for s in batch_2026["students"]]
        self.assertLess(sids_2026.index("2026-00002"), sids_2026.index("2026-00010"))

        st_two = next(s for s in batch_2026["students"] if s["student_id"] == "2026-00002")
        self.assertIsNone(st_two["cgwa"])
        self.assertEqual(st_two["standing"], "New / No Grades Yet")
        self.assertEqual(st_two["delinquency_tier"], "Good Standing")
        self.assertEqual(st_two["year_level"], "2nd Year")
        self.assertEqual(st_two["portal_access_status"], "Pending First Sign-In")

        # View TOR works immediately with zero enrollments
        r_tor = self._call_as(self.admin, "GET", "/api/student-monitoring/students/2026-00002/tor")
        self.assertEqual(r_tor.status_code, 200, r_tor.get_data(as_text=True))
        tor_json = r_tor.get_json()
        self.assertEqual(tor_json["student_id"], "2026-00002")
        self.assertEqual(tor_json["standing"], "New / No Grades Yet")
        self.assertTrue(tor_json["can_manage_students"])

        # Simulate future Class Record containing 2026-00002 -> merges into SINGLE row with zero dupes
        mock_course = {
            "course_id": "MOCK-MERGE-2026",
            "course_code": "EE 111",
            "course_title": "Circuits 1",
            "program_code": "BSEE",
            "semester_ay": "1st Semester, A.Y. 2026-2027",
            "blueprint": {
                "metadata": {"course_code": "EE 111", "program_code": "BSEE", "units": 3},
                "students": [
                    {
                        "student_id": "2026-00002",
                        "name": "Two, Cohort",
                        "last_name": "Two",
                        "first_name": "Cohort",
                        "email": "cohort.202600002@usep.edu.ph",
                        "final_grade": 1.75,
                        "transmuted_grade": "1.75",
                    }
                ],
            },
        }
        merged_dir = student_monitoring_engine.get_student_monitoring_directory(
            self.admin,
            filters={"search": "2026-00002"},
            courses_override=[mock_course],
        )
        matches = [s for s in merged_dir["students"] if s["student_id"] == "2026-00002"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["portal_access_status"], "Pending First Sign-In")

    def test_03_collision_anti_downgrade_rbac_and_nonstandard_id(self):
        # Create baseline student
        r1 = self._call_as(self.admin, "POST", "/api/student-monitoring/students", {
            "student_id": "2026-88020",
            "last_name": "Base",
            "first_name": "Student",
            "email": "base.88020@usep.edu.ph",
            "program_code": "BSEE",
            "year_level": "1st Year",
            "entry_academic_year": "2026-2027",
            "entry_semester": "1st Semester",
            "grant_portal_access": True,
        })
        self.assertEqual(r1.status_code, 201)

        # Duplicate student_id -> 409
        r_dup_id = self._call_as(self.admin, "POST", "/api/student-monitoring/students", {
            "student_id": "2026-88020",
            "last_name": "Hijack",
            "first_name": "Attempt",
            "email": "other.88020@usep.edu.ph",
            "program_code": "BSEE",
            "year_level": "1st Year",
            "entry_academic_year": "2026-2027",
            "entry_semester": "1st Semester",
            "grant_portal_access": True,
        })
        self.assertEqual(r_dup_id.status_code, 409)
        self.assertEqual(db_persistence.get_student_by_id("2026-88020")["last_name"], "Base")

        # Duplicate email -> 409
        r_dup_em = self._call_as(self.admin, "POST", "/api/student-monitoring/students", {
            "student_id": "2026-88021",
            "last_name": "DupEmail",
            "first_name": "Student",
            "email": "base.88020@usep.edu.ph",
            "program_code": "BSEE",
            "year_level": "1st Year",
            "entry_academic_year": "2026-2027",
            "entry_semester": "1st Semester",
            "grant_portal_access": True,
        })
        self.assertEqual(r_dup_em.status_code, 409)

        # Non-student account collision (Faculty/Admin/Program Head) -> 409, zero downgrade!
        for non_stu in (self.untagged_faculty, self.admin, self.ph_bsee):
            r_col = self._call_as(self.admin, "POST", "/api/student-monitoring/students", {
                "student_id": "2026-88022",
                "last_name": "Collision",
                "first_name": "Test",
                "email": non_stu["email"],
                "program_code": "BSEE",
                "year_level": "1st Year",
                "entry_academic_year": "2026-2027",
                "entry_semester": "1st Semester",
                "grant_portal_access": True,
            })
            self.assertEqual(r_col.status_code, 409, f"Expected 409 for {non_stu['email']}")
            self.assertEqual(self._mock_users_db[non_stu["username"]]["role"], non_stu["role"])

        # EA & Program Head forging cross-program BSCE -> 403
        for scoped_actor in (self.ea_bsee, self.ph_bsee):
            r_xp = self._call_as(scoped_actor, "POST", "/api/student-monitoring/students", {
                "student_id": "2026-88030",
                "last_name": "Cross",
                "first_name": "Prog",
                "email": "cross.prog.88030@usep.edu.ph",
                "program_code": "BSCE",
                "year_level": "1st Year",
                "entry_academic_year": "2026-2027",
                "entry_semester": "1st Semester",
                "grant_portal_access": True,
            })
            self.assertEqual(r_xp.status_code, 403)

        # Unauthorized roles (untagged faculty, qa_only) -> 403
        for unauth in (self.untagged_faculty, self.qa_only):
            r_no = self._call_as(unauth, "POST", "/api/student-monitoring/students", {
                "student_id": "2026-88031",
                "last_name": "No",
                "first_name": "Access",
                "email": "no.access.88031@usep.edu.ph",
                "program_code": "BSEE",
                "year_level": "1st Year",
                "entry_academic_year": "2026-2027",
                "entry_semester": "1st Semester",
                "grant_portal_access": True,
            })
            self.assertEqual(r_no.status_code, 403)

        # Staff / Dean / Associate Dean allowed college-wide
        for idx, cw in enumerate((self.staff, self.assoc_dean, self.dean)):
            sid = f"2026-8804{idx}"
            r_cw = self._call_as(cw, "POST", "/api/student-monitoring/students", {
                "student_id": sid,
                "last_name": "CollegeWide",
                "first_name": f"User{idx}",
                "email": f"cw.8804{idx}@usep.edu.ph",
                "program_code": "BSCE",
                "year_level": "1st Year",
                "entry_academic_year": "2026-2027",
                "entry_semester": "1st Semester",
                "grant_portal_access": True,
            })
            self.assertEqual(r_cw.status_code, 201, f"Expected 201 for {cw['role']}: {r_cw.get_data(as_text=True)}")

        # Non-standard ID without confirmation -> 400; with confirmation -> 201 under OTHER
        r_ns_bad = self._call_as(self.admin, "POST", "/api/student-monitoring/students", {
            "student_id": "LEGACY-99",
            "last_name": "Legacy",
            "first_name": "One",
            "email": "legacy.99@usep.edu.ph",
            "program_code": "BSEE",
            "year_level": "3rd Year",
            "entry_academic_year": "2022-2023",
            "entry_semester": "1st Semester",
            "grant_portal_access": True,
        })
        self.assertEqual(r_ns_bad.status_code, 400)
        self.assertEqual(r_ns_bad.get_json().get("error_code"), "nonstandard_id_confirmation_required")

        r_ns_ok = self._call_as(self.admin, "POST", "/api/student-monitoring/students", {
            "student_id": "LEGACY-99",
            "last_name": "Legacy",
            "first_name": "One",
            "email": "legacy.99@usep.edu.ph",
            "program_code": "BSEE",
            "year_level": "3rd Year",
            "entry_academic_year": "2022-2023",
            "entry_semester": "1st Semester",
            "grant_portal_access": True,
            "confirm_nonstandard_id": True,
        })
        self.assertEqual(r_ns_ok.status_code, 201)
        r_other = self._call_as(self.admin, "GET", "/api/student-monitoring/directory?search=LEGACY-99")
        other_row = next(s for s in r_other.get_json()["students"] if s["student_id"] == "LEGACY-99")
        self.assertTrue(other_row["is_unclassified"])

    def test_04_soft_disable_session_revoke_reenable_and_rollback(self):
        r = self._call_as(self.admin, "POST", "/api/student-monitoring/students", {
            "student_id": "2026-88050",
            "last_name": "Disable",
            "first_name": "Target",
            "email": "disable.88050@usep.edu.ph",
            "program_code": "BSEE",
            "year_level": "1st Year",
            "entry_academic_year": "2026-2027",
            "entry_semester": "1st Semester",
            "grant_portal_access": True,
        })
        self.assertEqual(r.status_code, 201)
        temp_pw = r.get_json()["provisioning"]["temporary_password"]

        # Log in student in separate client
        sc = app_module.app.test_client()
        tok = _prime_csrf(sc)
        rl = sc.post(
            "/student/login",
            data=json.dumps({"student_id": "2026-88050", "secret": temp_pw}),
            headers=_csrf_headers(sc, tok),
        )
        self.assertEqual(rl.status_code, 200)
        self.assertEqual(sc.get("/student/dashboard").status_code, 200)

        # Disable portal access
        rd = self._call_as(self.admin, "POST", "/api/student-monitoring/students/2026-88050/portal-access", {"enabled": False})
        self.assertEqual(rd.status_code, 200, rd.get_data(as_text=True))
        self.assertFalse(rd.get_json()["student"]["portal_access_enabled"])
        self.assertEqual(rd.get_json()["student"]["portal_access_status"], "Disabled")
        self.assertGreaterEqual(rd.get_json()["revoked_sessions"], 1)

        # Active student session is immediately rejected
        r_after = sc.get("/student/dashboard", follow_redirects=False)
        self.assertIn(r_after.status_code, (302, 403))
        if r_after.status_code == 302:
            self.assertIn("account_disabled", r_after.headers.get("Location", ""))

        # Re-login blocked while disabled
        tok2 = _prime_csrf(sc)
        r_blocked = sc.post(
            "/student/login",
            data=json.dumps({"student_id": "2026-88050", "secret": temp_pw}),
            headers=_csrf_headers(sc, tok2),
        )
        self.assertEqual(r_blocked.status_code, 401)

        # TOR remains completely intact
        r_tor = self._call_as(self.admin, "GET", "/api/student-monitoring/students/2026-88050/tor")
        self.assertEqual(r_tor.status_code, 200)
        self.assertEqual(r_tor.get_json()["portal_access_status"], "Disabled")

        # Re-enable restores login
        re_en = self._call_as(self.admin, "POST", "/api/student-monitoring/students/2026-88050/portal-access", {"enabled": True})
        self.assertEqual(re_en.status_code, 200)
        tok3 = _prime_csrf(sc)
        r_relogin = sc.post(
            "/student/login",
            data=json.dumps({"student_id": "2026-88050", "secret": temp_pw}),
            headers=_csrf_headers(sc, tok3),
        )
        self.assertEqual(r_relogin.status_code, 200)

        # Compensating rollback on simulated provisioning failure leaves ZERO orphan
        def _boom(_student, _temp_pw):
            raise RuntimeError("Simulated Auth Provider Outage")

        with mock.patch.object(auth, "_load_users", return_value=copy.deepcopy(self._mock_users_db)):
            with self.assertRaises(student_provisioning.StudentProvisioningError):
                student_provisioning.create_monitoring_student(
                    self.admin,
                    {
                        "student_id": "2026-88060",
                        "last_name": "Rollback",
                        "first_name": "Check",
                        "email": "rollback.88060@usep.edu.ph",
                        "program_code": "BSEE",
                        "year_level": "1st Year",
                        "entry_academic_year": "2026-2027",
                        "entry_semester": "1st Semester",
                        "grant_portal_access": True,
                    },
                    provisioner_hook=_boom,
                )
        self.assertIsNone(db_persistence.get_student_by_id("2026-88060"))

    def test_05_ui_and_sw_contracts(self):
        js_text = (_ORIG_REPO_ROOT / "static" / "student_monitoring.js").read_text(encoding="utf-8")
        sw_text = (_ORIG_REPO_ROOT / "static" / "sw.js").read_text(encoding="utf-8")
        idx_text = (_ORIG_REPO_ROOT / "templates" / "index.html").read_text(encoding="utf-8")

        self.assertIn("open-add-student", js_text)
        self.assertIn("+ Add Student", js_text)
        self.assertIn("smStudentModalBackdrop", js_text)
        self.assertIn("smCredentialsModalBackdrop", js_text)
        self.assertIn("Portal Active", js_text)
        self.assertIn("Disabled", js_text)
        self.assertIn("Edit Student", js_text)
        self.assertIn("Reset Portal Password", js_text)
        self.assertNotIn("localStorage", js_text)
        self.assertNotIn("sessionStorage", js_text)

        self.assertIn("usep-obe-static-v15", sw_text)
        self.assertIn("/static/student_monitoring.js?v=20270101d", idx_text)


if __name__ == "__main__":
    unittest.main()
