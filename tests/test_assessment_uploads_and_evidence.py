# -*- coding: utf-8 -*-
"""
Isolated End-to-End Tests for Step 5: Assessment Uploads & Downstream Evidence Integration
=========================================================================================
All tests run with `USE_FIREBASE=false` inside `tempfile.TemporaryDirectory()`
(zero writes to production `data/` or live Firestore/GCS).

Covers:
1. Dynamic slot generation & Term/Type grouping from blueprint `categories`,
   live title rename matching, and `unlinked_uploads` preservation when items/categories are removed.
2. Multipart upload (`.docx`, `.xlsx`, `.pdf`, `.png`), size/extension/MIME rejection (400),
   Asia/Manila PST timestamps, strict course RBAC (401/403 vs 201/200),
   inline preview vs `?download=1` attachment, replace (`replace_upload_id`), and delete.
3. Mocked Firestore chunked-blob fallback (`storage_backend == "firestore_blob"`)
   when GCS bucket upload fails / is unavailable.
4. Non-blocking context extraction from real in-memory `.docx` & `.xlsx` bytes
   via `python-docx` and `openpyxl`.
5. Downstream integration across `clo_narrative_engine`, `cdio_iga_engine`,
   `cqi_engine`, and `cqi_archive` (both WITH uploads and WITHOUT uploads graceful
   `"No file uploaded yet"` fallback).
6. Frontend template & JS contracts (`stepBtnTabAssessmentUploads` Step 5 after
   `stepBtnTabGradebook`, `#tab-assessment-uploads`, `resetCourseWorkspaceState()`,
   delete-warning `confirm(...)` hooks, Night Mode CSS vars, and Node.js syntax/DOM checks).
"""

import atexit
import copy
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import MagicMock, patch

import docx
import openpyxl
from werkzeug.security import generate_password_hash

# Isolate module-import initialization away from production data/
_BOOT_DATA_DIR = tempfile.mkdtemp(prefix="au_e2e_boot_")
atexit.register(lambda: shutil.rmtree(_BOOT_DATA_DIR, ignore_errors=True))
os.environ["USE_FIREBASE"] = "false"
if "config" not in sys.modules:
    os.environ["DATA_DIR"] = _BOOT_DATA_DIR
    os.environ["COURSES_DIR"] = os.path.join(_BOOT_DATA_DIR, "courses")
    os.environ["USERS_JSON_PATH"] = os.path.join(_BOOT_DATA_DIR, "users.json")
    os.environ["STUDENTS_JSON_PATH"] = os.path.join(_BOOT_DATA_DIR, "students.json")
    os.environ["DATABASE_PATH"] = os.path.join(_BOOT_DATA_DIR, "academic_catalog.db")
    os.environ["SECRET_KEY_FILE"] = os.path.join(_BOOT_DATA_DIR, "secret_key")

import app as flask_app
import auth
import cdio_iga_engine
import clo_narrative_engine
import clo_report_workflow
import config
import courses_store
import cqi_archive
import cqi_engine
import db_persistence
import firebase_persistence
import sample_syllabus
import student_store

ROOT_DIR = Path(__file__).resolve().parent.parent
INDEX_HTML_PATH = ROOT_DIR / "templates" / "index.html"
AU_JS_PATH = ROOT_DIR / "static" / "assessment_uploads_manager.js"
CLO_JS_PATH = ROOT_DIR / "static" / "clo_report_manager.js"
CDIO_JS_PATH = ROOT_DIR / "static" / "cdio_iga_report.js"


class _FakeSnap:
    def __init__(self, doc_id, data):
        self.id = doc_id
        self._data = copy.deepcopy(data) if data is not None else None

    @property
    def exists(self):
        return self._data is not None

    def to_dict(self):
        return copy.deepcopy(self._data) if self._data is not None else None


class _FakeDocRef:
    def __init__(self, store_dict, doc_id):
        self._store = store_dict
        self.id = doc_id

    def get(self):
        return _FakeSnap(self.id, self._store.get(self.id))

    def set(self, data):
        self._store[self.id] = copy.deepcopy(data)

    def update(self, data):
        cur = self._store.setdefault(self.id, {})
        for k, v in data.items():
            cur[k] = copy.deepcopy(v)

    def delete(self):
        self._store.pop(self.id, None)


class _FakeQuery:
    def __init__(self, store_dict, field, op, value):
        self._store = store_dict
        self._field = field
        self._op = op
        self._value = value

    def stream(self):
        out = []
        for did, data in list(self._store.items()):
            if self._op == "==" and isinstance(data, dict) and data.get(self._field) == self._value:
                out.append(_FakeSnap(did, data))
        return out


class _FakeCollection:
    def __init__(self, store_dict):
        self._store = store_dict

    def document(self, doc_id):
        return _FakeDocRef(self._store, doc_id)

    def stream(self):
        return [_FakeSnap(k, v) for k, v in list(self._store.items())]

    def where(self, field, op, value):
        return _FakeQuery(self._store, field, op, value)


class _FakeBatch:
    def __init__(self):
        self._ops = []

    def set(self, doc_ref, data):
        self._ops.append(("set", doc_ref, data))

    def delete(self, doc_ref):
        self._ops.append(("delete", doc_ref, None))

    def commit(self):
        for kind, ref, data in self._ops:
            if kind == "set":
                ref.set(data)
            elif kind == "delete":
                ref.delete()


class _FakeFirestoreClient:
    def __init__(self):
        self.collections = {}

    def collection(self, name):
        return _FakeCollection(self.collections.setdefault(name, {}))

    def batch(self):
        return _FakeBatch()


def _make_docx_bytes(paragraphs):
    doc = docx.Document()
    for p in paragraphs:
        doc.add_paragraph(p)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_xlsx_bytes(rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Assessment Rubric"
    for row in rows:
        ws.append(list(row))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_pdf_bytes(text_line="EE 321 Midterm Exam Questions"):
    safe_txt = text_line.replace("(", "[").replace(")", "]")
    return (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >> endobj\n"
        + f"4 0 obj << /Length {len(safe_txt) + 32} >> stream\nBT ({safe_txt}) Tj ET\nendstream\nendobj\n".encode("utf-8")
        + b"%%EOF\n"
    )


def _make_png_bytes():
    # Minimal valid 1x1 PNG header + chunks
    return (
        b"\x89PNG\r\n\x1a\n"
        b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef"
        b"\x00\x00\x00\x00IEND\xaeB`\x82"
    )


def _make_course_doc(course_id="c_au_test_101", owner="faculty_author"):
    bp_obj = sample_syllabus.get_default_blueprint()
    bp = asdict(bp_obj) if not isinstance(bp_obj, dict) else copy.deepcopy(bp_obj)
    bp["metadata"]["course_code"] = "EE 321"
    bp["metadata"]["course_title"] = "Feedback Control Systems"
    bp["metadata"]["program_code"] = "EE"
    bp["metadata"]["programs"] = ["EE"]
    bp["metadata"]["section"] = "3A"
    bp["metadata"]["semester_ay"] = "1st Semester, A.Y. 2026-2027"
    bp["metadata"]["faculty_name"] = "Engr. Author"

    bp["course_outcomes"] = [
        {
            "co_id": "CLO1",
            "description": "Model linear electrical and mechanical systems using transfer functions.",
            "program_outcomes": "PGO a",
            "performance_indicator": "a.1 Apply differential equations to physical systems.",
            "iga_aligned": ["IGA1"],
            "ied": "I",
            "target_score_pct": 75.0,
            "target_class_pass_pct": 50.0,
        },
        {
            "co_id": "CLO2",
            "description": "Analyze time-domain stability and steady-state error.",
            "program_outcomes": "PGO e",
            "performance_indicator": "e.1 Evaluate system transient response.",
            "iga_aligned": ["IGA3"],
            "ied": "E",
            "target_score_pct": 75.0,
            "target_class_pass_pct": 60.0,
        },
    ]

    bp["categories"] = [
        {
            "category_id": "MID_FA1",
            "term": "Midterm",
            "assessment_type": "FA",
            "assessment_code": "FA1",
            "name": "Problem Sets",
            "weight_pct": 0.0,
            "items": [
                {
                    "item_id": "PS1",
                    "name": "Transfer Function Drill",
                    "max_score": 20.0,
                    "co_id": "CLO1",
                    "weight_pct": 100.0,
                    "clo_points": {"CLO1": 20.0},
                }
            ],
        },
        {
            "category_id": "MID_SA1",
            "term": "Midterm",
            "assessment_type": "SA",
            "assessment_code": "SA1",
            "name": "Midterm Quizzes",
            "weight_pct": 40.0,
            "items": [
                {
                    "item_id": "Q1",
                    "name": "Quiz 1: Laplace Modeling",
                    "max_score": 20.0,
                    "co_id": "CLO1, CLO2",
                    "weight_pct": 40.0,
                    "clo_points": {"CLO1": 10.0, "CLO2": 10.0},
                }
            ],
        },
        {
            "category_id": "FIN_SA2",
            "term": "Finals",
            "assessment_type": "SA",
            "assessment_code": "SA2",
            "name": "Final Examination",
            "weight_pct": 60.0,
            "items": [
                {
                    "item_id": "FTE",
                    "name": "Final Term Exam",
                    "max_score": 40.0,
                    "co_id": "CLO1, CLO2",
                    "weight_pct": 60.0,
                    "clo_points": {"CLO1": 20.0, "CLO2": 20.0},
                }
            ],
        },
    ]

    bp["students"] = [
        {
            "student_id": "2024-00001",
            "last_name": "Dela Cruz",
            "first_name": "Juan",
            "email": "juan.delacruz@usep.edu.ph",
            "scores": {"PS1__CLO1": 18.0, "Q1__CLO1": 9.0, "FTE__CLO1": 18.0, "Q1__CLO2": 8.0, "FTE__CLO2": 16.0},
            "clo_scores": {"PS1__CLO1": 18.0, "Q1__CLO1": 9.0, "FTE__CLO1": 18.0, "Q1__CLO2": 8.0, "FTE__CLO2": 16.0},
        },
        {
            "student_id": "2024-00002",
            "last_name": "Santos",
            "first_name": "Maria",
            "email": "maria.santos@usep.edu.ph",
            "scores": {"PS1__CLO1": 16.0, "Q1__CLO1": 8.0, "FTE__CLO1": 16.0, "Q1__CLO2": 7.0, "FTE__CLO2": 4.0},
            "clo_scores": {"PS1__CLO1": 16.0, "Q1__CLO1": 8.0, "FTE__CLO1": 16.0, "Q1__CLO2": 7.0, "FTE__CLO2": 4.0},
        },
        {
            "student_id": "2024-00003",
            "last_name": "Reyes",
            "first_name": "Pedro",
            "email": "pedro.reyes@usep.edu.ph",
            "scores": {"PS1__CLO1": 15.0, "Q1__CLO1": 7.0, "FTE__CLO1": 14.0, "Q1__CLO2": 6.0, "FTE__CLO2": 2.0},
            "clo_scores": {"PS1__CLO1": 15.0, "Q1__CLO1": 7.0, "FTE__CLO1": 14.0, "Q1__CLO2": 6.0, "FTE__CLO2": 2.0},
        },
        {
            "student_id": "2024-00004",
            "last_name": "Garcia",
            "first_name": "Ana",
            "email": "ana.garcia@usep.edu.ph",
            "scores": {"PS1__CLO1": 14.0, "Q1__CLO1": 6.0, "FTE__CLO1": 12.0, "Q1__CLO2": 2.0, "FTE__CLO2": 2.0},
            "clo_scores": {"PS1__CLO1": 14.0, "Q1__CLO1": 6.0, "FTE__CLO1": 12.0, "Q1__CLO2": 2.0, "FTE__CLO2": 2.0},
        },
    ]

    return {
        "id": course_id,
        "owner": owner,
        "authors": [{"username": owner, "full_name": "Engr. Author", "role": "Primary Author"}],
        "course_code": "EE 321",
        "course_title": "Feedback Control Systems",
        "program_code": "EE",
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


class TestAssessmentUploadsAndEvidence(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="au_e2e_test_")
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
                "full_name": "Engr. Unrelated",
                "role": "faculty",
                "workflow_roles": [],
                "program_codes": ["ECE"],
                "password_hash": generate_password_hash("Pass1234!"),
                "must_change_password": False,
            },
            "student_user": {
                "full_name": "Juan Dela Cruz",
                "role": "student",
                "student_id": "2024-00001",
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

        self.course_doc = _make_course_doc()
        courses_store.save_course_doc(self.course_doc)

    def tearDown(self):
        flask_app.app.config["WTF_CSRF_ENABLED"] = self._prev_csrf
        for p in reversed(self.patchers):
            p.stop()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _login(self, username="faculty_author", role="faculty"):
        with self.client.session_transaction() as sess:
            sess["username"] = username
            sess["role"] = role

    def test_01_dynamic_slots_grouping_rename_and_unlinked(self):
        """Dynamic slots track Step 2 categories, renames, and preserve unlinked uploads."""
        import assessment_uploads_engine

        uploads = [
            {
                "upload_id": "up_q1",
                "course_id": self.course_doc["id"],
                "assessment_key": "MID_SA1::Q1",
                "category_id": "MID_SA1",
                "item_id": "Q1",
                "assessment_code": "SA1",
                "assessment_type": "SA",
                "term": "Midterm",
                "title": "Quiz 1: Laplace Modeling",
                "filename": "quiz1.pdf",
                "uploaded_at_display": "Dec 17, 2026 09:30 AM PST",
            },
            {
                "upload_id": "up_removed",
                "course_id": self.course_doc["id"],
                "assessment_key": "OLD_CAT::OLD_IT",
                "category_id": "OLD_CAT",
                "item_id": "OLD_IT",
                "assessment_code": "FA9",
                "assessment_type": "FA",
                "term": "Midterm",
                "title": "Deleted Activity",
                "filename": "old_activity.docx",
                "uploaded_at_display": "Dec 16, 2026 04:00 PM PST",
            },
        ]

        res = assessment_uploads_engine.build_declared_assessment_slots(self.course_doc, uploads=uploads)
        slots = res["slots"]
        self.assertEqual(len(slots), 3)
        self.assertEqual(res["stats"]["total_slots"], 3)
        self.assertEqual(res["stats"]["uploaded_slots"], 1)
        self.assertEqual(res["stats"]["pending_slots"], 2)

        q1_slot = next(s for s in slots if s["item_id"] == "Q1")
        self.assertEqual(q1_slot["status"], "Uploaded")
        self.assertEqual(q1_slot["assessment_type"], "SA")
        self.assertEqual(q1_slot["term"], "Midterm")
        self.assertEqual(q1_slot["aligned_clos"], ["CLO1", "CLO2"])
        self.assertEqual(len(q1_slot["files"]), 1)

        # Unlinked file is preserved
        self.assertEqual(len(res["unlinked_uploads"]), 1)
        self.assertEqual(res["unlinked_uploads"][0]["upload_id"], "up_removed")

        # Live title rename keeps file linked cleanly
        renamed_doc = copy.deepcopy(self.course_doc)
        renamed_doc["blueprint"]["categories"][1]["items"][0]["name"] = "Quiz 1: Transfer Functions (Renamed)"
        res_renamed = assessment_uploads_engine.build_declared_assessment_slots(renamed_doc, uploads=uploads)
        q1_renamed = next(s for s in res_renamed["slots"] if s["item_id"] == "Q1")
        self.assertEqual(q1_renamed["title"], "Quiz 1: Transfer Functions (Renamed)")
        self.assertEqual(q1_renamed["status"], "Uploaded")
        self.assertEqual(len(q1_renamed["files"]), 1)

    def test_02_multipart_upload_validation_pst_rbac_preview_download_replace_delete(self):
        """Upload, reject invalid extensions/oversize, enforce RBAC, preview/download, replace & delete."""
        cid = self.course_doc["id"]

        # Unauthenticated -> 401
        r_unauth = self.client.get(f"/api/courses/{cid}/assessment-uploads")
        self.assertIn(r_unauth.status_code, (401, 403))

        # Unrelated faculty -> 403
        self._login("other_faculty", "faculty")
        r_other = self.client.get(f"/api/courses/{cid}/assessment-uploads")
        self.assertEqual(r_other.status_code, 403)

        # Student -> 403
        self._login("student_user", "student")
        r_stud = self.client.post(
            f"/api/courses/{cid}/assessment-uploads",
            data={"assessment_key": "MID_SA1::Q1", "category_id": "MID_SA1", "item_id": "Q1"},
            content_type="multipart/form-data",
        )
        self.assertIn(r_stud.status_code, (401, 403))

        # Owner faculty -> allowed
        self._login("faculty_author", "faculty")
        r_init = self.client.get(f"/api/courses/{cid}/assessment-uploads")
        self.assertEqual(r_init.status_code, 200)
        self.assertEqual(r_init.get_json()["stats"]["total_slots"], 3)

        # Reject invalid extension (.exe / .js) -> 400
        for bad_name, bad_bytes in [("malware.exe", b"MZ\x90\x00"), ("script.js", b"alert(1);")]:
            r_bad = self.client.post(
                f"/api/courses/{cid}/assessment-uploads",
                data={
                    "files": (io.BytesIO(bad_bytes), bad_name),
                    "assessment_key": "MID_SA1::Q1",
                    "category_id": "MID_SA1",
                    "item_id": "Q1",
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(r_bad.status_code, 400, f"Expected 400 for {bad_name}")

        # Reject spoofed PDF with executable bytes -> 400
        r_spoof = self.client.post(
            f"/api/courses/{cid}/assessment-uploads",
            data={
                "files": (io.BytesIO(b"MZ_NOT_A_PDF"), "fake.pdf"),
                "assessment_key": "MID_SA1::Q1",
                "category_id": "MID_SA1",
                "item_id": "Q1",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(r_spoof.status_code, 400)

        # Upload valid .docx, .xlsx, .pdf, .png
        docx_bytes = _make_docx_bytes(["Transfer Function Quiz 1", "Problem 1: Derive RLC transfer function."])
        xlsx_bytes = _make_xlsx_bytes([["Criterion", "Max"], ["Laplace Stability", 20]])
        pdf_bytes = _make_pdf_bytes("Midterm Exam Part A")
        png_bytes = _make_png_bytes()

        r_up = self.client.post(
            f"/api/courses/{cid}/assessment-uploads",
            data={
                "files": [
                    (io.BytesIO(docx_bytes), "quiz1_questions.docx"),
                    (io.BytesIO(xlsx_bytes), "quiz1_rubric.xlsx"),
                ],
                "assessment_key": "MID_SA1::Q1",
                "category_id": "MID_SA1",
                "item_id": "Q1",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(r_up.status_code, 201)
        up_json = r_up.get_json()
        self.assertEqual(up_json["stats"]["uploaded_slots"], 1)
        self.assertGreaterEqual(up_json["stats"]["total_files"], 2)

        q1_slot = next(s for s in up_json["slots"] if s["item_id"] == "Q1")
        first_rec = q1_slot["files"][0]
        self.assertIn("PST", first_rec["uploaded_at_display"])
        self.assertIn("+08:00", first_rec["uploaded_at"])

        # Upload .pdf and .png to PS1 & FTE
        r_up2 = self.client.post(
            f"/api/courses/{cid}/assessment-uploads",
            data={
                "files": [
                    (io.BytesIO(pdf_bytes), "final_exam.pdf"),
                    (io.BytesIO(png_bytes), "exam_diagram.png"),
                ],
                "assessment_key": "FIN_SA2::FTE",
                "category_id": "FIN_SA2",
                "item_id": "FTE",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(r_up2.status_code, 201)
        fte_slot = next(s for s in r_up2.get_json()["slots"] if s["item_id"] == "FTE")
        pdf_rec = next(f for f in fte_slot["files"] if f["filename"] == "final_exam.pdf")

        # Preview (inline) and Download (?download=1 attachment)
        r_prev = self.client.get(f"/api/courses/{cid}/assessment-uploads/{pdf_rec['upload_id']}/file")
        self.assertEqual(r_prev.status_code, 200)
        self.assertIn("inline", r_prev.headers.get("Content-Disposition", "").lower())
        self.assertEqual(r_prev.data, pdf_bytes)

        r_dl = self.client.get(f"/api/courses/{cid}/assessment-uploads/{pdf_rec['upload_id']}/file?download=1")
        self.assertEqual(r_dl.status_code, 200)
        self.assertIn("attachment", r_dl.headers.get("Content-Disposition", "").lower())
        self.assertEqual(r_dl.data, pdf_bytes)

        # Wrong course_id on file route -> 404
        r_wrong = self.client.get(f"/api/courses/c_nonexistent/assessment-uploads/{pdf_rec['upload_id']}/file")
        self.assertIn(r_wrong.status_code, (403, 404))

        # Replace existing upload via replace_upload_id
        new_pdf = _make_pdf_bytes("Replaced Final Exam v2")
        r_rep = self.client.post(
            f"/api/courses/{cid}/assessment-uploads",
            data={
                "files": (io.BytesIO(new_pdf), "final_exam_v2.pdf"),
                "assessment_key": "FIN_SA2::FTE",
                "category_id": "FIN_SA2",
                "item_id": "FTE",
                "replace_upload_id": pdf_rec["upload_id"],
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(r_rep.status_code, 201)
        fte_after_rep = next(s for s in r_rep.get_json()["slots"] if s["item_id"] == "FTE")
        self.assertFalse(any(f["upload_id"] == pdf_rec["upload_id"] for f in fte_after_rep["files"]))
        v2_rec = next(f for f in fte_after_rep["files"] if f["filename"] == "final_exam_v2.pdf")

        # Delete upload
        r_del = self.client.delete(f"/api/courses/{cid}/assessment-uploads/{v2_rec['upload_id']}")
        self.assertEqual(r_del.status_code, 200)
        r_gone = self.client.get(f"/api/courses/{cid}/assessment-uploads/{v2_rec['upload_id']}/file")
        self.assertEqual(r_gone.status_code, 404)

    def test_03_mocked_firestore_chunked_blob_fallback_when_gcs_fails(self):
        """When GCS bucket fails/missing under Firebase mode, falls back to chunked Firestore blobs."""
        import assessment_uploads_engine

        fake_fs = _FakeFirestoreClient()
        raw_payload = b"PDF_PAYLOAD_" + (b"X" * 300_000)

        with patch.object(firebase_persistence, "_FS_CLIENT", fake_fs), \
             patch.object(db_persistence, "_use_firebase", return_value=True), \
             patch.object(firebase_persistence, "invalidate_assessment_uploads_cache", wraps=firebase_persistence.invalidate_assessment_uploads_cache):
            firebase_persistence._ASSESSMENT_UPLOADS_CACHE.clear()

            # Simulate GCS bucket failure
            failing_storage = MagicMock()
            failing_storage.bucket.side_effect = RuntimeError("404 GCS bucket missing")

            with patch.dict(sys.modules, {"firebase_admin.storage": failing_storage}):
                store_res = assessment_uploads_engine.store_upload_binary(
                    upload_id="up_fs_blob_1",
                    course_id=self.course_doc["id"],
                    assessment_key="MID_SA1::Q1",
                    filename="large_exam.pdf",
                    content_type="application/pdf",
                    raw_bytes=raw_payload,
                )
                backend = store_res["storage_backend"]
                storage_path = store_res["storage_path"]

            self.assertEqual(backend, "firestore_blob")
            self.assertIn("assessment_upload_blobs", fake_fs.collections)
            self.assertTrue(len(fake_fs.collections["assessment_upload_blobs"]) >= 1)

            rec = {
                "upload_id": "up_fs_blob_1",
                "course_id": self.course_doc["id"],
                "storage_backend": backend,
                "storage_path": storage_path,
                "filename": "large_exam.pdf",
            }
            loaded = assessment_uploads_engine.read_upload_binary(rec)
            self.assertEqual(loaded, raw_payload)

            assessment_uploads_engine.delete_upload_binary(rec)
            self.assertIsNone(assessment_uploads_engine.read_upload_binary(rec))

    def test_04_non_blocking_context_extraction_docx_and_xlsx(self):
        """Extract concise rubric/topic context from .docx and .xlsx without raising on corrupt bytes."""
        import assessment_uploads_engine

        docx_bytes = _make_docx_bytes([
            "EE 321 Formative Problem Set 1",
            "Analyze steady-state error for Type 1 unity feedback control systems.",
        ])
        xlsx_bytes = _make_xlsx_bytes([
            ["Item", "Topic", "Points"],
            ["Q1", "Routh-Hurwitz Stability Criterion", 20],
        ])

        res_docx = assessment_uploads_engine.extract_assessment_context(raw_bytes=docx_bytes, filename="ps1.docx")
        txt_docx, st_docx = res_docx["extracted_context"], res_docx["context_status"]
        self.assertEqual(st_docx, "extracted")
        self.assertIn("steady-state error", txt_docx.lower())
        self.assertLessEqual(len(txt_docx), 600)

        res_xlsx = assessment_uploads_engine.extract_assessment_context(raw_bytes=xlsx_bytes, filename="rubric.xlsx")
        txt_xlsx, st_xlsx = res_xlsx["extracted_context"], res_xlsx["context_status"]
        self.assertEqual(st_xlsx, "extracted")
        self.assertIn("routh-hurwitz", txt_xlsx.lower())
        self.assertLessEqual(len(txt_xlsx), 600)

        # Corrupt bytes never crash extraction
        res_bad = assessment_uploads_engine.extract_assessment_context(raw_bytes=b"not_a_zip", filename="corrupt.docx")
        txt_bad, st_bad = res_bad["extracted_context"], res_bad["context_status"]
        self.assertIsInstance(txt_bad, str)
        self.assertIn(st_bad, ("empty", "skipped", "error"))

    def test_05_downstream_evidence_integration_with_and_without_uploads(self):
        """CLO narratives, CDIO/IGA report, CQI synthesis, and 1-year CQI archive integrate evidence."""
        import assessment_uploads_engine

        doc = copy.deepcopy(self.course_doc)
        base_sig = clo_narrative_engine.compute_score_signature(doc)

        # A. WITHOUT UPLOADS: graceful "No file uploaded yet"
        clo_empty = clo_narrative_engine.generate_clo_narratives(doc, force_regenerate=True, use_ai=False)
        self.assertEqual(clo_narrative_engine.compute_score_signature(doc), base_sig)
        for m in clo_empty["clo_metrics"]:
            self.assertIn("evidence", m)
            self.assertEqual(m["evidence"]["status_label"], "No file uploaded yet")
            self.assertEqual(m["evidence"]["uploaded_files"], [])

        cdio_empty = cdio_iga_engine.compute_course_cdio_iga_report(doc)
        self.assertIn("evidence_summary", cdio_empty)
        self.assertEqual(cdio_empty["evidence_summary"]["total_files"], 0)
        for row in cdio_empty["iga_results"]:
            self.assertEqual(row.get("evidence_status"), "No file uploaded yet")
            self.assertEqual(row.get("evidence_files"), [])

        cqi_empty = cqi_engine.synthesize_cqi_plan(doc, use_ai=False)
        self.assertIn("three_source_summary", cqi_empty)

        # B. WITH UPLOADS: upload real .docx for Q1 and .xlsx for FTE
        self._login("faculty_author", "faculty")
        cid = doc["id"]
        docx_bytes = _make_docx_bytes(["Quiz 1 covers Laplace transforms and Block Diagram Reduction."])
        xlsx_bytes = _make_xlsx_bytes([["Section", "Skill"], ["FTE", "Root Locus and Nyquist Stability Rubric"]])

        r1 = self.client.post(
            f"/api/courses/{cid}/assessment-uploads",
            data={
                "files": (io.BytesIO(docx_bytes), "Midterm_Quiz1.docx"),
                "assessment_key": "MID_SA1::Q1",
                "category_id": "MID_SA1",
                "item_id": "Q1",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(r1.status_code, 201)

        r2 = self.client.post(
            f"/api/courses/{cid}/assessment-uploads",
            data={
                "files": (io.BytesIO(xlsx_bytes), "Final_Exam_Rubric.xlsx"),
                "assessment_key": "FIN_SA2::FTE",
                "category_id": "FIN_SA2",
                "item_id": "FTE",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(r2.status_code, 201)

        # Ensure context extraction populated cleanly for both
        stored = db_persistence.list_assessment_uploads_db(cid)
        self.assertEqual(len(stored), 2)
        for rec in stored:
            if not rec.get("extracted_context"):
                raw = assessment_uploads_engine.read_upload_binary(rec)
                if raw:
                    res_ctx = assessment_uploads_engine.extract_assessment_context(raw_bytes=raw, filename=rec["filename"])
                    ctx, cst = res_ctx["extracted_context"], res_ctx["context_status"]
                    rec["extracted_context"] = ctx
                    rec["context_status"] = cst
                    db_persistence.save_assessment_upload_db(rec)

        # 1) CLO narrative engine cites uploaded instruments
        clo_with = clo_narrative_engine.generate_clo_narratives(doc, force_regenerate=True, use_ai=False)
        for m in clo_with["clo_metrics"]:
            self.assertEqual(m["evidence"]["status_label"], "Evidenced")
            self.assertGreaterEqual(len(m["evidence"]["uploaded_files"]), 1)
        combined_narratives = " ".join(
            list(clo_with["remarks_by_clo"].values())
            + list(clo_with["actions_needed_by_clo"].values())
            + list(clo_with["action_taken_by_clo"].values())
        )
        self.assertTrue(
            "Midterm_Quiz1.docx" in combined_narratives or "Final_Exam_Rubric.xlsx" in combined_narratives,
            f"Expected uploaded filename cited in CLO narratives, got: {combined_narratives}",
        )

        # 2) CDIO & IGA engine attaches evidence_files & evidence_summary
        cdio_with = cdio_iga_engine.compute_course_cdio_iga_report(doc)
        self.assertEqual(cdio_with["evidence_summary"]["total_files"], 2)
        evidenced_igas = [r for r in cdio_with["iga_results"] if r.get("evidence_files")]
        self.assertGreaterEqual(len(evidenced_igas), 1)
        self.assertEqual(evidenced_igas[0]["evidence_status"], "Evidenced")

        # 3) CQI engine collects assessment_evidence & cites it in synthesized plan
        three_src = cqi_engine.collect_three_source_cqi_data(doc)
        self.assertIn("assessment_evidence", three_src)
        self.assertEqual(three_src["assessment_evidence"]["stats"]["total_files"], 2)

        cqi_plan = cqi_engine.synthesize_cqi_plan(doc, use_ai=False)
        cqi_text = " ".join([
            cqi_plan.get("areas_for_improvement", ""),
            cqi_plan.get("gap_analysis", ""),
            cqi_plan.get("root_causes", ""),
            cqi_plan.get("action_plan", ""),
        ])
        self.assertTrue(
            "Midterm_Quiz1.docx" in cqi_text or "Final_Exam_Rubric.xlsx" in cqi_text or "PS1" in cqi_text,
            f"Expected assessment evidence or pending PS1 reference in CQI plan, got: {cqi_text}",
        )

        # 4) CQI Archive captures linked_assessment_evidence & evidence_coverage
        doc["clo_report_workflow"] = {
            "status": "approved",
            "is_locked": True,
            "approved_at": "2026-12-10T10:00:00+08:00",
        }
        approved_cqi = {
            "course_id": cid,
            "status": "approved_scheduled",
            "approved_at": "2026-12-12T10:00:00+08:00",
            "action_plan": cqi_plan.get("action_plan", "Remediate CLO2"),
        }
        arch = cqi_archive.maybe_archive_completed_cycle(doc, cqi_plan=approved_cqi)
        self.assertIsNotNone(arch)
        self.assertIn("linked_assessment_evidence", arch)
        self.assertEqual(len(arch["linked_assessment_evidence"]), 2)
        self.assertIn("evidence_coverage", arch)
        self.assertEqual(arch["evidence_coverage"]["total_files"], 2)

        comp = cqi_archive.build_revisit_comparison(arch, current_course_doc=doc)
        self.assertIn("linked_assessment_evidence", comp)
        self.assertEqual(len(comp["linked_assessment_evidence"]), 2)

    def test_06_template_and_js_ui_contracts(self):
        """Verify Step 5 Assessment Uploads markup, JS lifecycle hooks, Night Mode CSS, and DOM harness."""
        html = INDEX_HTML_PATH.read_text(encoding="utf-8")
        au_js = AU_JS_PATH.read_text(encoding="utf-8")
        clo_js = CLO_JS_PATH.read_text(encoding="utf-8")
        cdio_js = CDIO_JS_PATH.read_text(encoding="utf-8")

        # Node syntax check on all 3 frontend JS files
        for js_path in (AU_JS_PATH, CLO_JS_PATH, CDIO_JS_PATH):
            res = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, f"node --check failed for {js_path.name}:\n{res.stderr}")

        # Template stepper & panel order
        idx_gb_btn = html.find('id="stepBtnTabGradebook"')
        idx_au_btn = html.find('id="stepBtnTabAssessmentUploads"')
        idx_att_btn = html.find('id="stepBtnTabAttendance"')
        self.assertGreater(idx_au_btn, idx_gb_btn)
        self.assertGreater(idx_att_btn, idx_au_btn)
        self.assertIn('id="tab-assessment-uploads"', html)
        self.assertIn('id="classRecordLockBannerAssessmentUploads"', html)
        self.assertIn('id="assessmentUploadsTabContent"', html)
        self.assertIn('id="assessmentUploadsMount"', html)
        self.assertIn('<script src="/static/assessment_uploads_manager.js"></script>', html)

        # Lifecycle hooks in index.html
        self.assertIn("AssessmentUploadsManager.reset", html)
        self.assertIn("AssessmentUploadsManager.load", html)
        self.assertIn("AssessmentUploadsManager.hasUploadsForCategory", html)
        self.assertIn("AssessmentUploadsManager.hasUploadsForItem", html)
        self.assertIn("AssessmentUploadsManager.onBlueprintAssessmentsChanged", html)
        self.assertIn("confirm(", html[html.find("function removeAssessmentCategory"):html.find("function addAssessmentItem")])
        self.assertIn("confirm(", html[html.find("function removeAssessmentItem"):html.find("function updateWeightSummaryBadge")])

        # Night Mode CSS tokens & evidence labels in JS
        for token in ('[data-theme="dark"]', "var(--usep-surface", "var(--usep-surface-subtle", "var(--usep-border", "var(--usep-text", "var(--usep-text-secondary"):
            self.assertIn(token, au_js)
        self.assertIn("Unlinked / Archived Assessment Files", au_js)
        self.assertIn("uploaded_at_display", au_js)
        self.assertIn("No file uploaded yet", clo_js)
        self.assertIn("/assessment-uploads/", clo_js)
        self.assertIn("No file uploaded yet", cdio_js)
        self.assertIn("Assessment Evidence", cdio_js)
        self.assertIn("cdioIgaEvidenceCoveragePill", cdio_js)

        # Node DOM harness exercising AssessmentUploadsManager API
        node_script = r"""
const assert = require("assert");
const mgr = require(process.argv[2]);

const mountEl = { innerHTML: "" };
global.document = {
  head: { appendChild: () => {} },
  createElement: () => ({ id: "", textContent: "" }),
  getElementById: (id) => (id === "assessmentUploadsMount" ? mountEl : null),
  querySelector: () => null,
};
global.blueprint = {
  course_outcomes: [{ co_id: "CLO1", iga_aligned: ["IGA1"] }],
  categories: [
    {
      category_id: "MID_SA1",
      term: "Midterm",
      assessment_type: "SA",
      assessment_code: "SA1",
      name: "Quizzes",
      items: [{ item_id: "Q1", name: "Quiz 1", max_score: 20, weight_pct: 40, co_id: "CLO1" }]
    }
  ]
};

const st = mgr.getState();
st.courseId = "c_1";
st.slots = [{
  assessment_key: "MID_SA1::Q1",
  category_id: "MID_SA1",
  item_id: "Q1",
  assessment_code: "SA1",
  assessment_type: "SA",
  term: "Midterm",
  category_name: "Quizzes",
  title: "Quiz 1",
  max_score: 20,
  weight_pct: 40,
  aligned_clos: ["CLO1"],
  aligned_cdio: ["1.2"],
  aligned_iga: ["IGA1"],
  files: [{ upload_id: "u1", assessment_key: "MID_SA1::Q1", category_id: "MID_SA1", item_id: "Q1", filename: "q1.pdf", file_size: 1024, uploaded_at_display: "Dec 17, 2026 09:30 AM PST" }]
}];
st.stats = { total_slots: 1, uploaded_slots: 1, pending_slots: 0, completion_pct: 100, total_files: 1 };

assert.strictEqual(mgr.hasUploadsForItem("MID_SA1", "Q1"), true);
assert.strictEqual(mgr.hasUploadsForCategory("MID_SA1"), true);
assert.strictEqual(mgr.getUploadedCount(), 1);
mgr.render();
assert.ok(mountEl.innerHTML.includes("q1.pdf"));
assert.ok(mountEl.innerHTML.includes("Dec 17, 2026 09:30 AM PST"));
assert.ok(mountEl.innerHTML.includes("1 / 1 assessments uploaded"));

// Removing item moves upload to unlinkedUploads on blueprint change
global.blueprint.categories[0].items = [];
mgr.onBlueprintAssessmentsChanged();
assert.strictEqual(mgr.getState().unlinkedUploads.length, 1);

mgr.reset();
assert.strictEqual(mgr.getUploadedCount(), 0);
assert.strictEqual(mountEl.innerHTML, "");
console.log("NODE_HARNESS_OK");
"""
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
            tf.write(node_script)
            tf_path = tf.name
        try:
            proc = subprocess.run(["node", tf_path, str(AU_JS_PATH)], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, f"Node harness failed:\n{proc.stderr}\n{proc.stdout}")
            self.assertIn("NODE_HARNESS_OK", proc.stdout)
        finally:
            try:
                os.unlink(tf_path)
            except OSError:
                pass


if __name__ == "__main__":
    unittest.main()
