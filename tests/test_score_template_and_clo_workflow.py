"""
Non-destructive, isolated verification tests for:
  1. AST typing-annotation import check across app.py & clo_report_workflow.py
  2. GET /api/courses/<cid>/scores/sample-template (.xlsx & .csv) on populated, empty & malformed courses
  3. CLO Report volatile-state fix across syllabus_workflow.enforce_locks(), courses_store.save_course(),
     and courses_store.patch_course_delta() without breaking approved syllabus hash
  4. Hierarchical CLO Report workflow (Faculty -> Program Head, Program Head -> Associate Dean)
     + auto-sync GET/PUT/submit/review/list routes + user_notifications + _summary_from_doc
  5. Built-in local OCR PaddleOCR fallback check

All tests run inside tempfile.TemporaryDirectory() with USE_FIREBASE=False.
"""

import ast
import atexit
import copy
import csv
import io
import json
import os
import shutil
import sys
import tempfile
import time
import types
import typing
import unittest
from contextlib import ExitStack
from dataclasses import asdict
from unittest.mock import patch

# Isolate module-import initialization (install_auth / init_db) away from repo data/
_BOOT_DATA_DIR = tempfile.mkdtemp(prefix="clo_test_boot_")
atexit.register(lambda: shutil.rmtree(_BOOT_DATA_DIR, ignore_errors=True))
os.environ["USE_FIREBASE"] = "false"
if "config" not in sys.modules:
    os.environ["DATA_DIR"] = _BOOT_DATA_DIR
    os.environ["COURSES_DIR"] = os.path.join(_BOOT_DATA_DIR, "courses")
    os.environ["USERS_JSON_PATH"] = os.path.join(_BOOT_DATA_DIR, "users.json")
    os.environ["STUDENTS_JSON_PATH"] = os.path.join(_BOOT_DATA_DIR, "students.json")
    os.environ["DATABASE_PATH"] = os.path.join(_BOOT_DATA_DIR, "academic_catalog.db")
    os.environ["SECRET_KEY_FILE"] = os.path.join(_BOOT_DATA_DIR, "secret_key")

import openpyxl
from PIL import Image
from werkzeug.security import generate_password_hash

import app as flask_app
import auth
import clo_report_workflow
import config
import courses_store
import db_persistence
import notification_service
import sample_syllabus
import student_store
import syllabus_workflow
import time_utils
import user_notifications


def _collect_imported_names(tree: ast.AST) -> set:
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                imported.add(alias.asname or alias.name)
    return imported


def _collect_annotation_names(tree: ast.AST) -> set:
    ann_names = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = list(node.args.posonlyargs) + list(node.args.args) + list(node.args.kwonlyargs)
            if node.args.vararg:
                args.append(node.args.vararg)
            if node.args.kwarg:
                args.append(node.args.kwarg)
            for a in args:
                if a.annotation is not None:
                    for sub in ast.walk(a.annotation):
                        if isinstance(sub, ast.Name):
                            ann_names.add(sub.id)
            if node.returns is not None:
                for sub in ast.walk(node.returns):
                    if isinstance(sub, ast.Name):
                        ann_names.add(sub.id)
        elif isinstance(node, ast.AnnAssign) and node.annotation is not None:
            for sub in ast.walk(node.annotation):
                if isinstance(sub, ast.Name):
                    ann_names.add(sub.id)
    return ann_names


def _make_course_doc(
    course_id="c_clo_101",
    owner="faculty_author",
    program_code="EE",
    course_code="EE 311",
    syl_status="approved",
    students=None,
):
    bp_obj = sample_syllabus.get_default_blueprint()
    bp = asdict(bp_obj) if not isinstance(bp_obj, dict) else copy.deepcopy(bp_obj)
    bp["metadata"]["course_code"] = course_code
    bp["metadata"]["course_title"] = "Electrical Circuits III"
    bp["metadata"]["program_code"] = program_code
    bp["metadata"]["programs"] = [program_code]
    bp["metadata"]["section"] = "3A"
    bp["metadata"]["semester_ay"] = "1st Semester, A.Y. 2026-2027"
    bp["metadata"]["faculty_name"] = "Engr. Author"
    bp["metadata"]["syllabus_assessment_activities"] = [
        {
            "type": "Formative",
            "code": "FA1",
            "activity": "Seatwork / Drill",
            "weight_pct": 0,
            "clo_aligned": "CLO1",
        },
        {
            "type": "Summative",
            "code": "SA1",
            "activity": "Summative Quiz 1",
            "weight_pct": 40,
            "clo_aligned": "CLO1, CLO2",
        },
        {
            "type": "Summative",
            "code": "SA2",
            "activity": "Final Exam",
            "weight_pct": 60,
            "clo_aligned": "CLO2",
        },
    ]
    bp["students"] = students if students is not None else [
        {
            "student_id": "2024-0001",
            "name": "Dela Cruz, Juan",
            "last_name": "Dela Cruz",
            "first_name": "Juan",
            "scores": {},
            "clo_scores": {},
        },
        {
            "student_id": "2024-0002",
            "name": "Reyes, Maria",
            "last_name": "Reyes",
            "first_name": "Maria",
            "scores": {},
            "clo_scores": {},
        },
    ]
    wf = syllabus_workflow.default_workflow()
    wf["status"] = syl_status
    wf["status_label"] = syllabus_workflow.STATUS_LABELS.get(syl_status, syl_status)
    wf["content_hash"] = syllabus_workflow.compute_hash(bp)
    if syl_status == "approved":
        wf["approved"] = True
        wf["is_locked"] = True
        wf["dean_approved"] = True
        wf["approved_at"] = time_utils.now_iso()

    doc = {
        "id": course_id,
        "course_id": course_id,
        "owner": owner,
        "authors": [{"username": owner, "name": "Engr. Author", "role": "Lead Author"}],
        "course_code": course_code,
        "course_title": "Electrical Circuits III",
        "section": "3A",
        "program": program_code,
        "program_code": program_code,
        "semester_ay": "1st Semester, A.Y. 2026-2027",
        "blueprint": bp,
        "workflow": wf,
        "class_record_workflow": {"status": "draft", "cycle": 1, "signatures": [], "history": []},
        "clo_report_workflow": clo_report_workflow.default_clo_report_workflow(owner),
        "student_acknowledgments": [],
        "created_at": time_utils.now_iso(),
        "updated_at": time_utils.now_iso(),
    }
    syllabus_workflow._sync_doc_workflow_flags(doc, wf)
    return doc


class _BaseIsolatedTestCase(unittest.TestCase):
    def setUp(self):
        self._stack = ExitStack()
        self._tmpdir = self._stack.enter_context(tempfile.TemporaryDirectory())
        self.data_dir = os.path.join(self._tmpdir, "data")
        self.courses_dir = os.path.join(self.data_dir, "courses")
        self.users_file = os.path.join(self.data_dir, "users.json")
        self.students_file = os.path.join(self.data_dir, "students.json")
        self.db_path = os.path.join(self.data_dir, "academic_catalog.db")
        self.notif_log = os.path.join(self.data_dir, "sent_notifications.json")
        os.makedirs(self.courses_dir, exist_ok=True)

        self._stack.enter_context(patch.object(config, "USE_FIREBASE", False))
        self._stack.enter_context(patch.object(config, "DATA_DIR", self.data_dir))
        self._stack.enter_context(patch.object(config, "COURSES_DIR", self.courses_dir))
        self._stack.enter_context(patch.object(config, "USERS_JSON_PATH", self.users_file))
        self._stack.enter_context(patch.object(config, "STUDENTS_JSON_PATH", self.students_file))
        self._stack.enter_context(patch.object(config, "DATABASE_PATH", self.db_path))

        self._stack.enter_context(patch.object(db_persistence, "DATA_DIR", self.data_dir))
        self._stack.enter_context(patch.object(db_persistence, "DB_PATH", self.db_path))
        self._stack.enter_context(patch.object(db_persistence, "USERS_JSON_PATH", self.users_file))
        self._stack.enter_context(patch.object(db_persistence, "STUDENTS_JSON_PATH", self.students_file))
        self._stack.enter_context(patch.object(db_persistence, "COURSES_BASE_DIR", self.courses_dir))

        self._stack.enter_context(patch.object(auth, "DATA_DIR", self.data_dir))
        self._stack.enter_context(patch.object(auth, "USERS_FILE", self.users_file))
        self._stack.enter_context(patch.object(auth, "DELETED_USERS_FILE", os.path.join(self.data_dir, "deleted_users.json")))

        self._stack.enter_context(patch.object(courses_store, "COURSES_BASE_DIR", self.courses_dir))
        self._stack.enter_context(patch.object(student_store, "DATA_DIR", self.data_dir))
        self._stack.enter_context(patch.object(student_store, "STUDENTS_FILE", self.students_file))
        self._stack.enter_context(patch.object(student_store, "COURSES_BASE_DIR", self.courses_dir))

        self._stack.enter_context(patch.object(notification_service, "DATA_DIR", self.data_dir))
        self._stack.enter_context(patch.object(notification_service, "NOTIFICATIONS_LOG_FILE", self.notif_log))
        self._stack.enter_context(patch.object(notification_service, "SMTP_HOST", ""))

        db_persistence.init_db()
        self.users = {
            "faculty_author": {
                "username": "faculty_author",
                "password_hash": generate_password_hash("Pass1234"),
                "full_name": "Engr. Regular Faculty",
                "email": "author@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["review_committee"],
                "program_codes": ["EE"],
                "signature_data": "data:image/png;base64,iVBORw0KGgo=",
                "can_access_faculty_tools": True,
                "must_change_password": False,
            },
            "ph_ee": {
                "username": "ph_ee",
                "password_hash": generate_password_hash("Pass1234"),
                "full_name": "Engr. EE Program Head",
                "email": "ph_ee@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["program_head"],
                "program_codes": ["EE"],
                "signature_data": "data:image/png;base64,iVBORw0KGgo=",
                "can_access_faculty_tools": True,
                "must_change_password": False,
            },
            "ph_ece": {
                "username": "ph_ece",
                "password_hash": generate_password_hash("Pass1234"),
                "full_name": "Engr. ECE Program Head",
                "email": "ph_ece@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["program_head"],
                "program_codes": ["ECE"],
                "signature_data": "data:image/png;base64,iVBORw0KGgo=",
                "can_access_faculty_tools": True,
                "must_change_password": False,
            },
            "assoc_dean_user": {
                "username": "assoc_dean_user",
                "password_hash": generate_password_hash("Pass1234"),
                "full_name": "Dr. Associate Dean",
                "email": "assoc@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["associate_dean"],
                "program_codes": ["*"],
                "signature_data": "data:image/png;base64,iVBORw0KGgo=",
                "can_access_faculty_tools": True,
                "must_change_password": False,
            },
            "staff_oversight": {
                "username": "staff_oversight",
                "password_hash": generate_password_hash("Pass1234"),
                "full_name": "Staff Monitor",
                "email": "staff@usep.edu.ph",
                "role": "staff",
                "workflow_roles": ["staff"],
                "program_codes": ["*"],
                "is_staff": True,
                "can_access_faculty_tools": False,
                "must_change_password": False,
            },
            "admin": {
                "username": "admin",
                "password_hash": generate_password_hash("Pass1234"),
                "full_name": "System Admin",
                "email": "admin@usep.edu.ph",
                "role": "admin",
                "workflow_roles": ["admin"],
                "program_codes": ["*"],
                "signature_data": "data:image/png;base64,iVBORw0KGgo=",
                "can_access_faculty_tools": True,
                "must_change_password": False,
            },
        }
        with open(self.users_file, "w", encoding="utf-8") as f:
            json.dump(self.users, f)
        for uname, u in self.users.items():
            db_persistence.save_user_to_db(u)

        flask_app.app.config["TESTING"] = True
        self.client = flask_app.app.test_client()

    def tearDown(self):
        self._stack.close()

    def _login_as(self, username: str):
        with self.client.session_transaction() as sess:
            sess["username"] = username
            sess["last_activity_ts"] = time.time()

    def _save_doc(self, doc: dict):
        courses_store.save_course_doc(doc)


class TestTypingImportsAndTemplate(_BaseIsolatedTestCase):
    def test_ast_typing_imports_module_level(self):
        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        typing_public = {name for name in dir(typing) if name and name[0].isupper()}
        for rel_path in ("app.py", "clo_report_workflow.py"):
            full_path = os.path.join(root_dir, rel_path)
            with open(full_path, "r", encoding="utf-8") as f:
                tree = ast.parse(f.read(), filename=rel_path)
            imported = _collect_imported_names(tree)
            ann_used = _collect_annotation_names(tree)
            missing_typing = sorted((ann_used & typing_public) - imported)
            self.assertEqual(
                missing_typing,
                [],
                f"{rel_path} uses typing annotation symbol(s) without module-level import: {missing_typing}",
            )

    def test_sample_template_populated_xlsx_and_csv(self):
        doc = _make_course_doc(course_id="c_tpl_pop", owner="faculty_author")
        doc["blueprint"]["categories"] = [
            {
                "category_id": "MID_Q1",
                "term": "Midterm",
                "assessment_type": "SA",
                "assessment_code": "SA1",
                "name": "Quiz 1",
                "weight_pct": 40.0,
                "items": [
                    {
                        "item_id": "Q1",
                        "name": "Quiz 1",
                        "max_score": 30.0,
                        "co_id": "CLO1",
                        "weight_pct": 40.0,
                        "clo_points": {"CLO1": 30.0},
                    }
                ],
            }
        ]
        doc["blueprint"]["students"][0]["clo_scores"] = {"Q1__CLO1": 27}
        self._save_doc(doc)
        self._login_as("faculty_author")

        r_xlsx = self.client.get("/api/courses/c_tpl_pop/scores/sample-template?format=xlsx")
        self.assertEqual(r_xlsx.status_code, 200)
        self.assertIn(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            r_xlsx.headers.get("Content-Type", ""),
        )
        self.assertIn("attachment;", r_xlsx.headers.get("Content-Disposition", ""))
        self.assertIn("Sample_Score_Import.xlsx", r_xlsx.headers.get("Content-Disposition", ""))
        wb = openpyxl.load_workbook(io.BytesIO(r_xlsx.data))
        ws = wb.active
        self.assertEqual(ws.cell(1, 1).value, "Student ID")
        self.assertIn("Q1__CLO1", str(ws.cell(1, 3).value))
        self.assertEqual(ws.cell(3, 1).value, "2024-0001")
        self.assertEqual(ws.cell(3, 3).value, 27)

        r_csv = self.client.get("/api/courses/c_tpl_pop/scores/sample-template?format=csv")
        self.assertEqual(r_csv.status_code, 200)
        self.assertIn("text/csv", r_csv.headers.get("Content-Type", ""))
        self.assertIn("Sample_Score_Import.csv", r_csv.headers.get("Content-Disposition", ""))
        self.assertTrue(r_csv.data.startswith(b"\xef\xbb\xbf"))
        rows = list(csv.reader(io.StringIO(r_csv.data.decode("utf-8-sig"))))
        self.assertEqual(rows[0][0], "Student ID")
        self.assertIn("Q1__CLO1", rows[0][2])
        self.assertEqual(rows[2][2], "27")

    def test_sample_template_empty_and_malformed_blueprint_fallback(self):
        # Course with NO categories, NO syllabus activities, NO students, custom first co_id "CO3"
        doc_empty = _make_course_doc(
            course_id="c_tpl_empty",
            owner="faculty_author",
            syl_status="draft",
            students=[],
        )
        doc_empty["blueprint"]["categories"] = []
        doc_empty["blueprint"]["metadata"]["syllabus_assessment_activities"] = []
        doc_empty["blueprint"]["course_outcomes"] = [{"co_id": "CO3", "description": "Design"}]
        self._save_doc(doc_empty)
        self._login_as("faculty_author")

        r_xlsx = self.client.get("/api/courses/c_tpl_empty/scores/sample-template?format=xlsx")
        self.assertEqual(r_xlsx.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(r_xlsx.data))
        ws = wb.active
        hdrs = [str(ws.cell(1, c).value) for c in range(1, ws.max_column + 1)]
        self.assertIn("Q1__CO3 | Quiz 1 (CO3) [Max: 30]", hdrs)
        self.assertIn("MT__CO3 | Midterm Exam (CO3) [Max: 50]", hdrs)
        self.assertIn("FE__CO3 | Final Exam (CO3) [Max: 50]", hdrs)

        r_csv = self.client.get("/api/courses/c_tpl_empty/scores/sample-template?format=csv")
        self.assertEqual(r_csv.status_code, 200)
        rows = list(csv.reader(io.StringIO(r_csv.data.decode("utf-8-sig"))))
        self.assertIn("Q1__CO3 | Quiz 1 (CO3) [Max: 30]", rows[0])

        # Malformed blueprint / scores / students
        malformed_doc = {
            "id": "c_tpl_malformed",
            "owner": "faculty_author",
            "course_code": "EE 999",
            "blueprint": None,
        }
        cols = flask_app._build_course_score_columns(malformed_doc)
        self.assertEqual(len(cols), 3)
        self.assertEqual(cols[0]["col_key"], "Q1__CLO1")
        with patch.object(courses_store, "_find_course_raw", return_value={
            "id": "c_tpl_malformed",
            "owner": "faculty_author",
            "course_code": "EE 999",
            "blueprint": {
                "categories": [{"term": "Midterm", "items": "not-a-list"}],
                "students": [
                    "bad-row",
                    {"student_id": "2024-9999", "name": "Test Student", "scores": None, "clo_scores": "bad"},
                ],
            },
        }):
            r_mal = self.client.get("/api/courses/c_tpl_malformed/scores/sample-template?format=xlsx")
            self.assertEqual(r_mal.status_code, 200)


class TestCLOReportPersistenceAndWorkflow(_BaseIsolatedTestCase):
    def test_clo_report_persists_across_put_and_full_course_save(self):
        doc = _make_course_doc(course_id="c_persist_1", owner="faculty_author", syl_status="approved")
        original_hash = syllabus_workflow.compute_hash(doc["blueprint"])
        self._save_doc(doc)
        self._login_as("faculty_author")

        # 1. GET auto-syncs summative activities (excluding FA1)
        r_get = self.client.get("/api/courses/c_persist_1/clo-report")
        self.assertEqual(r_get.status_code, 200)
        d_get = r_get.get_json()
        cap = d_get["course_assessment_plan"]
        codes = [r["code"] for r in cap]
        self.assertIn("SA1", codes)
        self.assertIn("SA2", codes)
        self.assertNotIn("FA1", codes)

        # 2. PUT saves remarks, actions_needed, general_remarks, and course_assessment_plan
        custom_cap = copy.deepcopy(cap)
        custom_cap[0]["component_name"] = "Custom Summative Quiz 1 (40%)"
        r_put = self.client.put(
            "/api/courses/c_persist_1/clo-report",
            json={
                "remarks_by_clo": {"CLO1": "Target achieved cleanly."},
                "actions_needed_by_clo": {"CLO1": "Maintain lab drills."},
                "general_remarks": "Overall cohort performance is satisfactory.",
                "target_overrides": {"CLO1": 75.0},
                "course_assessment_plan": custom_cap,
            },
        )
        self.assertEqual(r_put.status_code, 200)
        d_put = r_put.get_json()
        self.assertEqual(d_put["clo_report"]["remarks_by_clo"]["CLO1"], "Target achieved cleanly.")
        self.assertEqual(d_put["course_assessment_plan"][0]["component_name"], "Custom Summative Quiz 1 (40%)")
        self.assertTrue(d_put["clo_report"].get("updated_at"))

        # 3. Full PUT /api/courses/<cid> on approved syllabus (exercising enforce_locks + save_course)
        #    MUST NOT wipe course_assessment_plan or blueprint["clo_report"]!
        loaded = courses_store.find_course("c_persist_1")
        incoming_bp = copy.deepcopy(loaded["blueprint"])
        # Even if client sends tampered syllabus title, enforce_locks locks syllabus while keeping CLO report!
        incoming_bp["metadata"]["course_title"] = "Tampered Title"
        r_full = self.client.put(
            "/api/courses/c_persist_1",
            json={"blueprint": incoming_bp},
        )
        self.assertEqual(r_full.status_code, 200)

        after_full = courses_store.find_course("c_persist_1")
        self.assertEqual(after_full["blueprint"]["metadata"]["course_title"], "Electrical Circuits III")
        self.assertEqual(after_full["blueprint"]["clo_report"]["remarks_by_clo"]["CLO1"], "Target achieved cleanly.")
        self.assertEqual(after_full["blueprint"]["clo_report"]["general_remarks"], "Overall cohort performance is satisfactory.")
        self.assertEqual(
            after_full["blueprint"]["metadata"]["course_assessment_plan"][0]["component_name"],
            "Custom Summative Quiz 1 (40%)",
        )
        # Approved syllabus stored hash and locked syllabus sections MUST remain untouched!
        self.assertEqual(after_full["workflow"]["content_hash"], original_hash)
        self.assertEqual(after_full["blueprint"]["course_outcomes"], loaded["blueprint"]["course_outcomes"])

        # 4. Also verify GET ?force_sync=1 regenerates course_assessment_plan from syllabus
        r_force = self.client.get("/api/courses/c_persist_1/clo-report?force_sync=1")
        self.assertEqual(r_force.status_code, 200)
        d_force = r_force.get_json()
        self.assertEqual(d_force["course_assessment_plan"][0]["component_name"], "Summative Quiz 1 (40%)")
        self.assertEqual(d_force["clo_report"]["remarks_by_clo"]["CLO1"], "Target achieved cleanly.")

        # 5. Summary includes clo_report_status
        summary = courses_store._summary_from_doc(after_full)
        self.assertEqual(summary["clo_report_status"], "draft")

    def test_faculty_submits_to_program_head_return_and_approve_flow(self):
        # Draft syllabus blocks submission
        draft_doc = _make_course_doc(course_id="c_draft_syl", owner="faculty_author", syl_status="draft")
        self._save_doc(draft_doc)
        self._login_as("faculty_author")
        r_blk = self.client.post("/api/courses/c_draft_syl/clo-report/submit", json={"notes": "Early"})
        self.assertEqual(r_blk.status_code, 400)

        # Approved syllabus allows submission -> routes to for_program_head
        doc = _make_course_doc(course_id="c_fac_flow", owner="faculty_author", program_code="EE", syl_status="approved")
        self._save_doc(doc)
        self._login_as("faculty_author")

        r_sub = self.client.post(
            "/api/courses/c_fac_flow/clo-report/submit",
            json={"notes": "Ready for PH review"},
        )
        self.assertEqual(r_sub.status_code, 200)
        wf_view = r_sub.get_json()["clo_report_workflow"]
        self.assertEqual(wf_view["status"], "for_program_head")
        self.assertEqual(wf_view["target_reviewer_label"], "Program Head")
        self.assertFalse(wf_view["is_owner_program_head"])
        self.assertTrue(wf_view["is_locked"])

        # Locked CLO report returns 409 on PUT
        r_locked = self.client.put(
            "/api/courses/c_fac_flow/clo-report",
            json={"general_remarks": "Should be blocked"},
        )
        self.assertEqual(r_locked.status_code, 409)

        # Program Head of EE received notification
        ph_notifs = user_notifications.list_for_user("ph_ee", user=self.users["ph_ee"])["notifications"]
        self.assertTrue(any(n["event_type"] == "clo_report_submitted" and n["course_id"] == "c_fac_flow" for n in ph_notifs))

        # Owner cannot review own report; staff cannot review; wrong-program PH cannot review
        r_self = self.client.post("/api/courses/c_fac_flow/clo-report/review", json={"decision": "approve"})
        self.assertEqual(r_self.status_code, 403)

        self._login_as("staff_oversight")
        r_staff = self.client.post("/api/courses/c_fac_flow/clo-report/review", json={"decision": "approve"})
        self.assertEqual(r_staff.status_code, 403)

        self._login_as("ph_ece")
        r_ece = self.client.post("/api/courses/c_fac_flow/clo-report/review", json={"decision": "approve"})
        self.assertEqual(r_ece.status_code, 403)

        # EE Program Head checks /api/workflow/clo-reports
        self._login_as("ph_ee")
        r_list = self.client.get("/api/workflow/clo-reports")
        self.assertEqual(r_list.status_code, 200)
        d_list = r_list.get_json()
        self.assertEqual(d_list["pending_count"], 1)
        self.assertEqual(d_list["pending_action_for_me"][0]["id"], "c_fac_flow")

        # Return without remarks fails
        r_ret_empty = self.client.post("/api/courses/c_fac_flow/clo-report/review", json={"decision": "return", "remarks": ""})
        self.assertEqual(r_ret_empty.status_code, 400)

        # Return with remarks succeeds and notifies faculty owner
        r_ret = self.client.post(
            "/api/courses/c_fac_flow/clo-report/review",
            json={"decision": "return", "remarks": "Add CQI action for CLO2."},
        )
        self.assertEqual(r_ret.status_code, 200)
        self.assertEqual(r_ret.get_json()["clo_report_workflow"]["status"], "returned")

        fac_notifs = user_notifications.list_for_user("faculty_author", user=self.users["faculty_author"])["notifications"]
        self.assertTrue(any(n["event_type"] == "clo_report_returned" and n["course_id"] == "c_fac_flow" for n in fac_notifs))

        # Faculty edits and re-submits, then PH approves
        self._login_as("faculty_author")
        self.assertEqual(
            self.client.put("/api/courses/c_fac_flow/clo-report", json={"general_remarks": "Updated after PH feedback"}).status_code,
            200,
        )
        self.assertEqual(
            self.client.post("/api/courses/c_fac_flow/clo-report/submit", json={"notes": "Resubmitted"}).status_code,
            200,
        )

        self._login_as("ph_ee")
        r_app = self.client.post(
            "/api/courses/c_fac_flow/clo-report/review",
            json={"decision": "approve", "remarks": "Approved."},
        )
        self.assertEqual(r_app.status_code, 200)
        app_wf = r_app.get_json()["clo_report_workflow"]
        self.assertEqual(app_wf["status"], "approved")
        self.assertEqual(app_wf["approved_by"], "ph_ee")
        self.assertTrue(app_wf["approved_at"])
        self.assertTrue(app_wf["is_locked"])

        fac_notifs_after = user_notifications.list_for_user("faculty_author", user=self.users["faculty_author"])["notifications"]
        self.assertTrue(any(n["event_type"] == "clo_report_approved" and n["course_id"] == "c_fac_flow" for n in fac_notifs_after))

    def test_program_head_owner_routes_to_associate_dean_bypassing_self_approval(self):
        doc = _make_course_doc(course_id="c_ph_flow", owner="ph_ee", program_code="EE", syl_status="approved")
        self._save_doc(doc)
        self._login_as("ph_ee")

        r_sub = self.client.post(
            "/api/courses/c_ph_flow/clo-report/submit",
            json={"notes": "Program Head course submission"},
        )
        self.assertEqual(r_sub.status_code, 200)
        wf_view = r_sub.get_json()["clo_report_workflow"]
        self.assertEqual(wf_view["status"], "for_associate_dean")
        self.assertEqual(wf_view["target_reviewer_label"], "Associate Dean")
        self.assertTrue(wf_view["is_owner_program_head"])

        # PH cannot approve their own report
        r_self = self.client.post("/api/courses/c_ph_flow/clo-report/review", json={"decision": "approve"})
        self.assertEqual(r_self.status_code, 403)

        # Associate Dean received notification and sees it in pending queue
        ad_notifs = user_notifications.list_for_user("assoc_dean_user", user=self.users["assoc_dean_user"])["notifications"]
        self.assertTrue(any(n["event_type"] == "clo_report_submitted" and n["course_id"] == "c_ph_flow" for n in ad_notifs))

        self._login_as("assoc_dean_user")
        r_list = self.client.get("/api/workflow/clo-reports")
        self.assertEqual(r_list.status_code, 200)
        self.assertEqual(r_list.get_json()["pending_count"], 1)

        r_app = self.client.post(
            "/api/courses/c_ph_flow/clo-report/review",
            json={"decision": "approve", "remarks": "Endorsed by Associate Dean."},
        )
        self.assertEqual(r_app.status_code, 200)
        self.assertEqual(r_app.get_json()["clo_report_workflow"]["status"], "approved")
        self.assertEqual(r_app.get_json()["clo_report_workflow"]["approved_by"], "assoc_dean_user")

        ph_notifs = user_notifications.list_for_user("ph_ee", user=self.users["ph_ee"])["notifications"]
        self.assertTrue(any(n["event_type"] == "clo_report_approved" and n["course_id"] == "c_ph_flow" for n in ph_notifs))

    def test_save_course_preserves_locked_clo_report_while_allowing_cqi_and_cr(self):
        doc = _make_course_doc(course_id="c_lock_preserve", owner="faculty_author", syl_status="approved")
        doc["blueprint"]["clo_report"] = {"general_remarks": "Locked Official Remarks"}
        doc["blueprint"]["metadata"]["course_assessment_plan"] = [{"code": "SA1", "component_name": "Official Plan", "clo_plans": {}}]
        doc["clo_report_workflow"]["status"] = "approved"
        self._save_doc(doc)

        # Attempt to overwrite clo_report & course_assessment_plan via save_course while updating CQI plan
        tampered_bp = copy.deepcopy(doc["blueprint"])
        tampered_bp["clo_report"] = {"general_remarks": "Tampered Remarks"}
        tampered_bp["metadata"]["course_assessment_plan"] = [{"code": "SA1", "component_name": "Tampered Plan", "clo_plans": {}}]
        tampered_bp["cqi_plan"] = {"summary": "Updated CQI Summary"}
        updated = courses_store.save_course("faculty_author", "c_lock_preserve", {"blueprint": tampered_bp})
        self.assertEqual(updated["blueprint"]["clo_report"]["general_remarks"], "Locked Official Remarks")
        self.assertEqual(updated["blueprint"]["metadata"]["course_assessment_plan"][0]["component_name"], "Official Plan")
        self.assertEqual(updated["blueprint"]["cqi_plan"]["summary"], "Updated CQI Summary")
        self.assertEqual(updated["clo_report_workflow"]["status"], "approved")

    def test_builtin_local_ocr_prefers_paddle_when_installed(self):
        img = Image.new("RGB", (100, 40), color=(255, 255, 255))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        fake_mod = types.ModuleType("paddle_ocr_engine")
        fake_mod.extract_text_from_bytes = lambda raw: "Extracted via PaddleOCR"
        with patch.dict(sys.modules, {"paddle_ocr_engine": fake_mod}):
            txt, engine = flask_app._run_built_in_local_ocr(buf.getvalue())
            self.assertEqual(txt, "Extracted via PaddleOCR")
            self.assertEqual(engine, "paddle_ocr")


if __name__ == "__main__":
    unittest.main()
