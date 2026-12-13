"""
Non-destructive unit tests for Bug 1: Step 1 Student Roster Import (FM-USeP-MID-07).

Uses isolated temporary directories for SQLite/JSON and an in-memory FakeFirestoreClient
for USE_FIREBASE=true so live SQLite, JSON, and Firestore data are never modified.
"""

import io
import json
import os
import re
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

import app as flask_app
import config
import courses_store
import db_persistence
import firebase_persistence
import student_store


class _FakeSnap:
    def __init__(self, doc_id, data, ref=None):
        self.id = doc_id
        self._data = data
        self.reference = ref

    @property
    def exists(self):
        return self._data is not None

    def to_dict(self):
        return json.loads(json.dumps(self._data)) if self._data is not None else None


class _FakeDocRef:
    def __init__(self, store_dict, doc_id):
        self._store = store_dict
        self.id = doc_id

    def get(self):
        return _FakeSnap(self.id, self._store.get(self.id), ref=self)

    def set(self, data):
        self._store[self.id] = json.loads(json.dumps(data))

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
            if self._op == "==" and data.get(self._field) == self._value:
                out.append(_FakeSnap(did, data, ref=_FakeDocRef(self._store, did)))
        return out


class _FakeCollection:
    def __init__(self, store_dict):
        self._store = store_dict

    def document(self, doc_id):
        return _FakeDocRef(self._store, doc_id)

    def stream(self):
        return [_FakeSnap(k, v, ref=_FakeDocRef(self._store, k)) for k, v in list(self._store.items())]

    def where(self, field, op, value):
        return _FakeQuery(self._store, field, op, value)


class _FakeBatch:
    def __init__(self):
        self._ops = []

    def set(self, doc_ref, data):
        self._ops.append((doc_ref, data))

    def commit(self):
        for ref, data in self._ops:
            ref.set(data)
        self._ops.clear()


class _FakeFirestoreClient:
    def __init__(self):
        self._collections = {}

    def collection(self, name):
        col = self._collections.setdefault(name, {})
        return _FakeCollection(col)

    def batch(self):
        return _FakeBatch()


class TestStep1RosterImport(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_data = self.tmpdir.name
        self.tmp_db = os.path.join(self.tmp_data, "test_catalog.db")
        self.tmp_students = os.path.join(self.tmp_data, "students.json")
        self.tmp_courses = os.path.join(self.tmp_data, "courses")
        os.makedirs(self.tmp_courses, exist_ok=True)

        self.orig_use_fb = config.USE_FIREBASE
        config.USE_FIREBASE = False
        firebase_persistence.set_firestore_client_for_tests(None)

        self.patchers = [
            patch.object(config, "DATA_DIR", self.tmp_data),
            patch.object(config, "DATABASE_PATH", self.tmp_db),
            patch.object(config, "STUDENTS_JSON_PATH", self.tmp_students),
            patch.object(config, "COURSES_DIR", self.tmp_courses),
            patch.object(db_persistence, "DATA_DIR", self.tmp_data),
            patch.object(db_persistence, "DB_PATH", self.tmp_db),
            patch.object(db_persistence, "STUDENTS_JSON_PATH", self.tmp_students),
            patch.object(db_persistence, "COURSES_BASE_DIR", self.tmp_courses),
            patch.object(student_store, "DATA_DIR", self.tmp_data),
            patch.object(student_store, "STUDENTS_FILE", self.tmp_students),
            patch.object(student_store, "COURSES_BASE_DIR", self.tmp_courses),
            patch.object(courses_store, "DATA_DIR", self.tmp_data),
            patch.object(courses_store, "COURSES_BASE_DIR", self.tmp_courses),
        ]
        for p in self.patchers:
            p.start()

        db_persistence.init_db()
        self.app = flask_app.app
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

        self.course_id = "test_roster_step1_course"
        self.course_doc = {
            "id": self.course_id,
            "course_id": self.course_id,
            "owner": "admin",
            "course_code": "EE 312",
            "course_title": "Electromagnetic Fields",
            "section": "BSEE 3A",
            "semester_ay": "1st Semester, A.Y. 2026-2027",
            "blueprint": {
                "metadata": {
                    "course_code": "EE 312",
                    "course_title": "Electromagnetic Fields",
                    "section": "BSEE 3A",
                },
                "course_outcomes": [{"co_id": "CLO1", "description": "Analyze fields"}],
                "students": [],
                "removed_student_ids": ["2024-00199"],
            },
            "workflow": {"status": "for_student_acknowledgment", "step": 5, "student_acknowledgments": []},
            "student_acknowledgments": [],
        }
        courses_store.save_course_doc(self.course_doc)

    def tearDown(self):
        config.USE_FIREBASE = self.orig_use_fb
        firebase_persistence.set_firestore_client_for_tests(None)
        for p in reversed(self.patchers):
            p.stop()
        self.tmpdir.cleanup()

    def _login_admin(self):
        with self.client.session_transaction() as sess:
            sess["username"] = "admin"
            sess["role"] = "admin"

    def test_index_html_unique_modal_file_input_and_no_xlsv_typo(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        html_path = os.path.join(root, "templates", "index.html")
        with open(html_path, "r", encoding="utf-8") as f:
            html = f.read()

        # No .xlsv typo anywhere
        self.assertNotIn(".xlsv", html.lower())

        # Exactly one Step 4 rosterFileInput and one modalRosterFileInput <input type="file">
        roster_inputs = re.findall(r'<input[^>]*id=["\']rosterFileInput["\'][^>]*>', html)
        modal_inputs = re.findall(r'<input[^>]*id=["\']modalRosterFileInput["\'][^>]*>', html)
        self.assertEqual(len(roster_inputs), 1, f"Expected 1 #rosterFileInput, found {len(roster_inputs)}")
        self.assertEqual(len(modal_inputs), 1, f"Expected 1 #modalRosterFileInput, found {len(modal_inputs)}")

        # openImportRosterModal & submitImportRoster must target modalRosterFileInput
        open_fn = re.search(r"function openImportRosterModal\(\)\s*\{[\s\S]*?\n  \}", html)
        submit_fn = re.search(r"async function submitImportRoster\(\)\s*\{[\s\S]*?\n  \}", html)
        self.assertIsNotNone(open_fn)
        self.assertIsNotNone(submit_fn)
        self.assertIn("modalRosterFileInput", open_fn.group(0))
        self.assertNotIn('"rosterFileInput"', open_fn.group(0))
        self.assertIn("modalRosterFileInput", submit_fn.group(0))
        self.assertNotIn('"rosterFileInput"', submit_fn.group(0))
        self.assertIn("isSupportedRosterFile", submit_fn.group(0))
        self.assertIn("blueprint.students = data.students", submit_fn.group(0))
        self.assertIn("loadStudentAcknowledgments()", submit_fn.group(0))

    def test_csv_import_handles_nan_middle_name_and_returns_students(self):
        self._login_admin()
        csv_bytes = (
            "Student ID,Last Name,First Name,Middle Initial,Program / Year,Email Address\n"
            "2024-00101,Dela Cruz,Juan,M.,BSEE 3A,\n"
            "2024 - 00102@usep.edu.ph,Santos,Maria,, ,\n"
            ",,,,\n"
            "2024-00199,Reyes,Pedro,C,BSEE 3B,PEDRO.REYES@USEP.EDU.PH\n"
        ).encode("utf-8")

        res = self.client.post(
            f"/api/courses/{self.course_id}/roster/import",
            data={"file": (io.BytesIO(csv_bytes), "ClassRoster.CSV")},
            content_type="multipart/form-data",
        )
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data["success"])
        self.assertEqual(data["added_count"], 3)
        self.assertIn("students", data)
        self.assertEqual(len(data["students"]), 3)

        by_id = {s["student_id"]: s for s in data["students"]}
        self.assertIn("2024-00101", by_id)
        self.assertEqual(by_id["2024-00101"]["middle_name"], "M.")
        self.assertEqual(by_id["2024-00101"]["name"], "Dela Cruz, Juan M.")
        self.assertEqual(by_id["2024-00101"]["email"], "2024-00101@usep.edu.ph")

        self.assertIn("2024-00102", by_id)
        self.assertEqual(by_id["2024-00102"]["middle_name"], "")
        self.assertEqual(by_id["2024-00102"]["program_year"], "BSEE 3A")
        self.assertEqual(by_id["2024-00102"]["email"], "2024-00102@usep.edu.ph")

        self.assertEqual(by_id["2024-00199"]["email"], "pedro.reyes@usep.edu.ph")
        self.assertEqual(by_id["2024-00199"]["middle_name"], "C")

        # Verify no 'nan' leaked anywhere
        for s in data["students"]:
            for k, v in s.items():
                if isinstance(v, str):
                    self.assertNotEqual(v.lower(), "nan", f"Found 'nan' in field {k}")

        # Verify removed_student_ids cleared for re-imported 2024-00199
        saved_doc = courses_store.find_course(self.course_id)
        self.assertNotIn("2024-00199", saved_doc["blueprint"].get("removed_student_ids", []))

    def test_xlsx_import_handles_nan_and_unsupported_ext_rejected(self):
        self._login_admin()
        df = pd.DataFrame([
            {
                "student_id": "2024-00201",
                "last_name": "Garcia",
                "first_name": "Ana",
                "middle_name": float("nan"),
                "program_year": float("nan"),
                "email": float("nan"),
            },
            {
                "student_id": "2024-00202",
                "last_name": "Lim",
                "first_name": "Carlo",
                "middle_name": "D.",
                "program_year": "BSEE 3A",
                "email": "carlo@usep.edu.ph",
            },
        ])
        buf = io.BytesIO()
        df.to_excel(buf, index=False)
        buf.seek(0)

        res = self.client.post(
            f"/api/courses/{self.course_id}/roster/import",
            data={"file": (buf, "ROSTER_LIST.XLSX")},
            content_type="multipart/form-data",
        )
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(len(data["students"]), 2)
        by_id = {s["student_id"]: s for s in data["students"]}
        self.assertEqual(by_id["2024-00201"]["middle_name"], "")
        self.assertEqual(by_id["2024-00201"]["program_year"], "BSEE 3A")
        self.assertEqual(by_id["2024-00201"]["email"], "2024-00201@usep.edu.ph")
        self.assertEqual(by_id["2024-00202"]["middle_name"], "D.")

        # Reject invalid extension (.xlsv)
        bad_res = self.client.post(
            f"/api/courses/{self.course_id}/roster/import",
            data={"file": (io.BytesIO(b"a,b\n1,2\n"), "bad.xlsv")},
            content_type="multipart/form-data",
        )
        self.assertEqual(bad_res.status_code, 400)

    def test_register_or_update_student_sanitizes_nan_and_normalizes(self):
        rec = student_store.register_or_update_student(
            student_id=" 2024 - 00301@usep.edu.ph ",
            last_name="  Bautista  ",
            first_name="  Elena ",
            middle_name=float("nan"),
            email="  ELENA@USEP.EDU.PH ",
            program_year=None,
            course_id=self.course_id,
        )
        self.assertEqual(rec["student_id"], "2024-00301")
        self.assertEqual(rec["last_name"], "Bautista")
        self.assertEqual(rec["first_name"], "Elena")
        self.assertEqual(rec["middle_name"], "")
        self.assertEqual(rec["full_name"], "Bautista, Elena")
        self.assertEqual(rec["email"], "elena@usep.edu.ph")
        self.assertEqual(rec["program_year"], "")

    def test_firestore_persistence_when_use_firebase_true(self):
        fake_fs = _FakeFirestoreClient()
        config.USE_FIREBASE = True
        firebase_persistence.set_firestore_client_for_tests(fake_fs)

        # Seed course into fake Firestore
        db_persistence.save_course_to_db(self.course_doc)
        self._login_admin()

        csv_bytes = (
            "student_id,last_name,first_name,middle_name,program_year,email\n"
            "2024-00401,Navarro,Marco,L.,BSEE 3A,marco.navarro@usep.edu.ph\n"
        ).encode("utf-8")

        res = self.client.post(
            f"/api/courses/{self.course_id}/roster/import",
            data={"file": (io.BytesIO(csv_bytes), "fb_roster.csv")},
            content_type="multipart/form-data",
        )
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(len(data["students"]), 1)

        # Verify course persisted in Firestore courses collection
        fs_course = firebase_persistence.load_course_from_db(self.course_id)
        self.assertIsNotNone(fs_course)
        fs_students_in_course = fs_course["blueprint"]["students"]
        self.assertEqual(len(fs_students_in_course), 1)
        self.assertEqual(fs_students_in_course[0]["student_id"], "2024-00401")
        self.assertEqual(fs_students_in_course[0]["middle_name"], "L.")

        # Verify student persisted in Firestore app_students collection
        fs_students = firebase_persistence.load_students_from_db()
        self.assertIn("2024-00401", fs_students)
        self.assertEqual(fs_students["2024-00401"]["middle_name"], "L.")
        self.assertEqual(fs_students["2024-00401"]["email"], "marco.navarro@usep.edu.ph")
        self.assertIn(self.course_id, fs_students["2024-00401"]["enrolled_courses"])


if __name__ == "__main__":
    unittest.main()
