"""
Non-destructive tests for:
  1. firebase_persistence TTL cache hits & write invalidation + surgical patch_course_in_db
  2. courses_store.save_course() & patch_course_delta() skipping full app_students streams
     when roster is unchanged, plus PATCH /api/courses/<cid>/delta auth, locks & lightweight mode
  3. GET /api/courses/<cid>/scores/sample-template (xlsx & csv) and round-trip
     POST /api/courses/<cid>/scores/import validation/clamping/warnings
  4. api_student_course_performance keeping midterm_grade, finals_grade, and item breakdowns
     visible while masking ONLY Final Grade until Course Exit Survey is completed.

All tests run in isolated tempfile.TemporaryDirectory() and _FakeFirestoreClient (ZERO production touches).
"""

import copy
import csv
import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import openpyxl

import app as flask_app
import auth
import config
import courses_store
import db_persistence
import firebase_persistence
import student_store
import syllabus_workflow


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
    def __init__(self, store_dict, doc_id, metrics):
        self._store = store_dict
        self.id = doc_id
        self._metrics = metrics

    def get(self):
        self._metrics["gets"] = self._metrics.get("gets", 0) + 1
        return _FakeSnap(self.id, self._store.get(self.id), ref=self)

    def set(self, data):
        self._metrics["sets"] = self._metrics.get("sets", 0) + 1
        self._store[self.id] = json.loads(json.dumps(data))

    def update(self, data):
        self._metrics["updates"] = self._metrics.get("updates", 0) + 1
        cur = self._store.setdefault(self.id, {})
        for k, v in data.items():
            if "." in k:
                parts = k.split(".")
                node = cur
                for p in parts[:-1]:
                    node = node.setdefault(p, {})
                node[parts[-1]] = json.loads(json.dumps(v))
            else:
                cur[k] = json.loads(json.dumps(v))

    def delete(self):
        self._metrics["deletes"] = self._metrics.get("deletes", 0) + 1
        self._store.pop(self.id, None)


class _FakeQuery:
    def __init__(self, store_dict, field, op, value, metrics):
        self._store = store_dict
        self._field = field
        self._op = op
        self._value = value
        self._metrics = metrics

    def stream(self):
        self._metrics["streams"] = self._metrics.get("streams", 0) + 1
        out = []
        for did, data in list(self._store.items()):
            if self._op == "==" and data.get(self._field) == self._value:
                out.append(_FakeSnap(did, data, ref=_FakeDocRef(self._store, did, self._metrics)))
        return out


class _FakeCollection:
    def __init__(self, name, store_dict, metrics):
        self._name = name
        self._store = store_dict
        self._metrics = metrics

    def document(self, doc_id):
        return _FakeDocRef(self._store, doc_id, self._metrics)

    def stream(self):
        self._metrics["streams"] = self._metrics.get("streams", 0) + 1
        return [
            _FakeSnap(k, v, ref=_FakeDocRef(self._store, k, self._metrics))
            for k, v in list(self._store.items())
        ]

    def where(self, field, op, value):
        return _FakeQuery(self._store, field, op, value, self._metrics)


class _FakeBatch:
    def __init__(self):
        self._ops = []

    def set(self, doc_ref, data):
        self._ops.append((doc_ref, data))

    def commit(self):
        for ref, data in self._ops:
            ref.set(data)
        self._ops.clear()


class _CountingFakeFirestoreClient:
    def __init__(self):
        self._collections = {}
        self.metrics = {}

    def collection(self, name):
        col = self._collections.setdefault(name, {})
        m = self.metrics.setdefault(name, {"gets": 0, "sets": 0, "updates": 0, "deletes": 0, "streams": 0})
        return _FakeCollection(name, col, m)

    def batch(self):
        return _FakeBatch()


def _make_sample_course(cid="c_perf_1", owner="faculty_tano", approved=True):
    bp = {
        "metadata": {
            "course_code": "EE 315",
            "course_title": "Power System Analysis",
            "course_description": "Fault analysis and power flow.",
            "section": "BSEE 3A",
            "college": "CoE",
            "program_code": "EE",
            "semester_ay": "1st Semester, A.Y. 2026-2027",
            "credit_units": "3.0 Units",
            "passing_percentage": 75.0,
            "midterm_weight": 50.0,
            "finals_weight": 50.0,
            "grading_system_type": "two_term",
            "syllabus_assessment_activities": [
                {"code": "SA1", "activity": "Quizzes", "weight_pct": 50, "type": "Summative"}
            ],
            "authors": [{"username": owner, "name": "Engr. Elwin Jay J. Tano", "role": "Lead Author"}],
        },
        "course_outcomes": [
            {"co_id": "CLO1", "description": "Compute per-unit impedance"},
            {"co_id": "CLO2", "description": "Perform fault calculations"},
        ],
        "rubrics": [{"id": "r1", "title": "Problem Solving Rubric"}],
        "terms": [{"term": "Midterm", "topics": ["Per-unit system"]}],
        "tos_rows": [{"topic": "Per-unit", "items": 10}],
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
                        "max_score": 20.0,
                        "co_id": "CLO1, CLO2",
                        "weight_pct": 100.0,
                        "clo_points": {"CLO1": 10.0, "CLO2": 10.0},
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
                        "max_score": 50.0,
                        "co_id": "CLO2",
                        "weight_pct": 100.0,
                        "clo_points": {"CLO2": 50.0},
                    }
                ],
            },
        ],
        "students": [
            {
                "student_id": "2024-00011",
                "last_name": "Reyes",
                "first_name": "Ana",
                "name": "Reyes, Ana",
                "program_year": "BSEE 3A",
                "email": "2024-00011@usep.edu.ph",
                "scores": {"Q1__CLO1": 8.0, "Q1__CLO2": 9.0, "Q1": 17.0, "FE1__CLO2": 40.0, "FE1": 40.0},
                "clo_scores": {"Q1__CLO1": 8.0, "Q1__CLO2": 9.0, "FE1__CLO2": 40.0},
            },
            {
                "student_id": "2024-00012",
                "last_name": "Santos",
                "first_name": "Ben",
                "name": "Santos, Ben",
                "program_year": "BSEE 3A",
                "email": "2024-00012@usep.edu.ph",
                "scores": {},
                "clo_scores": {},
            },
        ],
        "class_record_initialized": True,
        "removed_student_ids": [],
    }
    wf = {
        "status": "approved" if approved else "draft",
        "approval_stage": "approved" if approved else "draft",
        "approved": approved,
        "is_locked": approved,
        "dean_approved": approved,
        "dean_approved_at": "2026-08-25T10:00:00+08:00" if approved else None,
        "dean_approved_by": "dean_cataytay" if approved else None,
        "cycle": 1,
        "signatures": [],
        "history": [],
    }
    doc = {
        "id": cid,
        "course_id": cid,
        "owner": owner,
        "course_code": "EE 315",
        "course_title": "Power System Analysis",
        "section": "BSEE 3A",
        "semester_ay": "1st Semester, A.Y. 2026-2027",
        "blueprint": bp,
        "workflow": wf,
        "class_record_workflow": {"status": "draft", "cycle": 1},
        "student_acknowledgments": [],
    }
    syllabus_workflow._sync_doc_workflow_flags(doc, wf)
    return doc


class TestPerfDeltaAndScoreImport(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_data = self.tmpdir.name
        self.tmp_db = os.path.join(self.tmp_data, "test_catalog.db")
        self.tmp_students = os.path.join(self.tmp_data, "students.json")
        self.tmp_courses = os.path.join(self.tmp_data, "courses")
        self.tmp_users = os.path.join(self.tmp_data, "users.json")
        os.makedirs(self.tmp_courses, exist_ok=True)

        self.users_seed = {
            "faculty_tano": {
                "username": "faculty_tano",
                "full_name": "Engr. Elwin Jay J. Tano",
                "email": "elwin.tano@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["faculty", "review_committee"],
                "program_codes": ["EE"],
                "can_access_faculty_tools": True,
                "must_change_password": False,
            },
            "other_faculty": {
                "username": "other_faculty",
                "full_name": "Other Faculty",
                "email": "other@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["faculty"],
                "program_codes": ["ECE"],
                "can_access_faculty_tools": True,
                "must_change_password": False,
            },
        }
        with open(self.tmp_users, "w", encoding="utf-8") as f:
            json.dump(self.users_seed, f)
        with open(self.tmp_students, "w", encoding="utf-8") as f:
            json.dump({}, f)

        self.fake_fs = _CountingFakeFirestoreClient()
        firebase_persistence.set_firestore_client_for_tests(self.fake_fs)

        self.patches = [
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
        firebase_persistence.set_firestore_client_for_tests(None)
        for p in reversed(self.patches):
            p.stop()
        self.tmpdir.cleanup()

    def test_01_firebase_ttl_cache_hits_and_write_invalidations(self):
        """load_users_from_db, load_students_from_db, load_course_from_db hit TTL cache and invalidate on write."""
        self.fake_fs._collections["app_users"] = {"faculty_tano": dict(self.users_seed["faculty_tano"])}
        self.fake_fs._collections["app_students"] = {
            "2024-00011": {"student_id": "2024-00011", "full_name": "Reyes, Ana"}
        }
        course_doc = _make_sample_course("c_cache_1")
        firebase_persistence.save_course_to_db(course_doc)

        # Users cache hit
        u1 = firebase_persistence.load_users_from_db()
        u2 = firebase_persistence.load_users_from_db()
        self.assertIn("faculty_tano", u1)
        u1["faculty_tano"]["full_name"] = "MUTATED"
        u3 = firebase_persistence.load_users_from_db()
        self.assertEqual(u3["faculty_tano"]["full_name"], "Engr. Elwin Jay J. Tano")
        self.assertEqual(self.fake_fs.metrics["app_users"]["streams"], 1)

        firebase_persistence.save_user_to_db({"username": "new_user", "full_name": "New User"})
        u4 = firebase_persistence.load_users_from_db()
        self.assertIn("new_user", u4)
        self.assertEqual(self.fake_fs.metrics["app_users"]["streams"], 2)

        # Students cache hit + invalidation
        s1 = firebase_persistence.load_students_from_db()
        s2 = firebase_persistence.load_students_from_db()
        self.assertIn("2024-00011", s1)
        self.assertEqual(self.fake_fs.metrics["app_students"]["streams"], 1)

        firebase_persistence.save_students_dict_to_db(
            {"2024-00011": {"student_id": "2024-00011", "full_name": "Reyes, Ana Updated"}},
            purge_missing=False,
        )
        s3 = firebase_persistence.load_students_from_db()
        self.assertEqual(s3["2024-00011"]["full_name"], "Reyes, Ana Updated")
        self.assertEqual(self.fake_fs.metrics["app_students"]["streams"], 2)

        # Course cache hit + save_course_to_db invalidation + surgical patch_course_in_db
        c1 = firebase_persistence.load_course_from_db("c_cache_1")
        c2 = firebase_persistence.load_course_from_db("c_cache_1")
        self.assertEqual(c1["course_code"], "EE 315")
        c1["course_code"] = "MUTATED"
        c3 = firebase_persistence.load_course_from_db("c_cache_1")
        self.assertEqual(c3["course_code"], "EE 315")
        self.assertEqual(self.fake_fs.metrics["courses"]["gets"], 1)

        c2["blueprint"]["students"][0]["scores"]["Q1__CLO1"] = 10.0
        firebase_persistence.save_course_to_db(c2)
        c4 = firebase_persistence.load_course_from_db("c_cache_1")
        self.assertEqual(c4["blueprint"]["students"][0]["scores"]["Q1__CLO1"], 10.0)
        self.assertEqual(self.fake_fs.metrics["courses"]["gets"], 2)

        firebase_persistence.patch_course_in_db("c_cache_1", {"section": "BSEE 3B"}, full_doc=c4)
        self.assertGreaterEqual(self.fake_fs.metrics["courses"]["updates"], 1)
        c5 = firebase_persistence.load_course_from_db("c_cache_1")
        self.assertEqual(c5["section"], "BSEE 3B")

    def test_02_save_course_and_patch_delta_skip_student_streams_and_preserve_locks(self):
        """save_course and patch_course_delta skip _load_students/sync_course_roster_students when roster unchanged."""
        doc = _make_sample_course("c_delta_1", owner="faculty_tano", approved=True)
        courses_store.save_course_doc(doc)

        # 1. save_course with unchanged roster must NOT stream app_students
        bp_changed_score = copy.deepcopy(doc["blueprint"])
        bp_changed_score["students"][0]["scores"]["Q1__CLO1"] = 9.5
        bp_changed_score["students"][0]["clo_scores"]["Q1__CLO1"] = 9.5

        with patch.object(student_store, "_load_students", side_effect=AssertionError("should not stream students")) as _, \
             patch.object(student_store, "sync_course_roster_students", side_effect=AssertionError("should not sync roster")) as _:
            saved = courses_store.save_course("faculty_tano", "c_delta_1", {"blueprint": bp_changed_score})
        self.assertEqual(saved["blueprint"]["students"][0]["scores"]["Q1__CLO1"], 9.5)
        self.assertTrue(saved["dean_approved"])

        # 2. patch_course_delta updates clo_scores & scores without wiping syllabus/TOS/workflow
        with patch.object(student_store, "_load_students", side_effect=AssertionError("delta must not stream students")), \
             patch.object(student_store, "sync_course_roster_students", side_effect=AssertionError("delta must not sync roster")):
            updated, err = courses_store.patch_course_delta(
                "c_delta_1",
                {
                    "score_updates": [
                        {"student_index": 1, "student_id": "2024-00012", "col_key": "Q1__CLO1", "score": 9.0},
                        {"student_index": 1, "student_id": "2024-00012", "col_key": "Q1__CLO2", "score": 8.0},
                    ],
                    "blueprint_patch": {"tos_rows": [{"topic": "Per-unit", "items": 12}]},
                },
                actor="faculty_tano",
            )
        self.assertIsNone(err)
        st2 = updated["blueprint"]["students"][1]
        self.assertEqual(st2["clo_scores"]["Q1__CLO1"], 9.0)
        self.assertEqual(st2["scores"]["Q1__CLO1"], 9.0)
        self.assertEqual(st2["scores"]["Q1"], 17.0)  # aggregate sum recomputed
        self.assertEqual(updated["blueprint"]["tos_rows"], [{"topic": "Per-unit", "items": 12}])
        self.assertEqual(updated["blueprint"]["rubrics"], [{"id": "r1", "title": "Problem Solving Rubric"}])
        self.assertEqual(updated["workflow"]["status"], "approved")
        self.assertTrue(updated["is_locked"])

        # 3. PATCH /api/courses/<cid>/delta auth, ownership, forgery protection, and lightweight JSON
        res_unauth = self.client.patch("/api/courses/c_delta_1/delta", json={"score_updates": []})
        self.assertEqual(res_unauth.status_code, 401)

        other_fac = self.users_seed["other_faculty"]
        with patch("auth.current_user", return_value=other_fac), patch("app.current_user", return_value=other_fac):
            res_forbid = self.client.patch("/api/courses/c_delta_1/delta", json={"score_updates": []})
        self.assertEqual(res_forbid.status_code, 403)

        owner_fac = self.users_seed["faculty_tano"]
        with patch("auth.current_user", return_value=owner_fac), \
             patch("app.current_user", return_value=owner_fac), \
             patch.object(student_store, "_load_students", side_effect=AssertionError("HTTP delta must not stream students")):
            res_ok = self.client.patch(
                "/api/courses/c_delta_1/delta?lightweight=true",
                json={
                    "score_updates": [
                        {"student_index": 0, "student_id": "2024-00011", "col_key": "FE1__CLO2", "score": 48.0}
                    ],
                    "dean_approved": False,
                    "is_locked": False,
                    "workflow": {"status": "draft"},
                    "status": "Draft",
                },
            )
        self.assertEqual(res_ok.status_code, 200)
        body = res_ok.get_json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["course_id"], "c_delta_1")
        self.assertIn("saved_at", body)
        self.assertIn("revision_ts", body)
        self.assertIn("class_record_summary", body)
        self.assertNotIn("course", body)  # lightweight=true omits course blob

        reloaded = courses_store._find_course_raw("c_delta_1")
        self.assertEqual(reloaded["blueprint"]["students"][0]["clo_scores"]["FE1__CLO2"], 48.0)
        self.assertTrue(reloaded["dean_approved"])
        self.assertEqual(reloaded["workflow"]["status"], "approved")

    def test_03_sample_score_template_and_roundtrip_import_xlsx_and_csv(self):
        """Sample template (xlsx & csv) downloads and round-trip score import validates & persists cleanly."""
        doc = _make_sample_course("c_import_1", owner="faculty_tano", approved=True)
        courses_store.save_course_doc(doc)
        owner_fac = self.users_seed["faculty_tano"]

        with patch("auth.current_user", return_value=owner_fac), patch("app.current_user", return_value=owner_fac):
            # 1. Download XLSX template
            res_xlsx = self.client.get("/api/courses/c_import_1/scores/sample-template?format=xlsx")
            self.assertEqual(res_xlsx.status_code, 200)
            self.assertIn("EE_315_Sample_Score_Import.xlsx", res_xlsx.headers.get("Content-Disposition", ""))

            wb = openpyxl.load_workbook(io.BytesIO(res_xlsx.data))
            ws = wb.active
            rows = list(ws.iter_rows(values_only=True))
            self.assertGreaterEqual(len(rows), 4)
            self.assertEqual(rows[0][0], "Student ID")
            self.assertEqual(rows[0][1], "Student Name")
            self.assertTrue(str(rows[0][2]).startswith("Q1__CLO1 |"))
            self.assertTrue(str(rows[1][0]).startswith("MAX SCORE"))

            # Modify scores for student 2 (Ben Santos): valid, clamped over-max, negative clamped, invalid garbage
            headers = list(rows[0])
            q1_clo1_idx = next(i for i, h in enumerate(headers) if str(h).startswith("Q1__CLO1"))
            q1_clo2_idx = next(i for i, h in enumerate(headers) if str(h).startswith("Q1__CLO2"))
            fe1_clo2_idx = next(i for i, h in enumerate(headers) if str(h).startswith("FE1__CLO2"))

            # Row 4 (1-based) is second student (2024-00012)
            ws.cell(row=4, column=q1_clo1_idx + 1, value=9.5)     # valid (max 10)
            ws.cell(row=4, column=q1_clo2_idx + 1, value=15.0)    # over max 10 -> clamped to 10
            ws.cell(row=4, column=fe1_clo2_idx + 1, value="BAD")  # non-numeric -> warning & skipped
            # Row 3 (2024-00011): negative -> clamped to 0, blank -> untouched
            ws.cell(row=3, column=q1_clo1_idx + 1, value=-3)
            ws.cell(row=3, column=q1_clo2_idx + 1, value="")      # leave existing 9.0 untouched
            # Extra unknown student row
            ws.append(["2099-99999", "Unknown, Student", 5, 5, 10])

            out_bio = io.BytesIO()
            wb.save(out_bio)
            out_bio.seek(0)

            with patch.object(student_store, "_load_students", side_effect=AssertionError("import must not stream students")):
                res_imp = self.client.post(
                    "/api/courses/c_import_1/scores/import",
                    data={"file": (out_bio, "scores.xlsx")},
                    content_type="multipart/form-data",
                )
            self.assertEqual(res_imp.status_code, 200)
            imp_json = res_imp.get_json()
            self.assertEqual(imp_json["status"], "ok")
            self.assertEqual(imp_json["updated_students"], 2)
            self.assertGreaterEqual(len(imp_json["warnings"]), 4)

            st1, st2 = imp_json["students"][0], imp_json["students"][1]
            self.assertEqual(st1["clo_scores"]["Q1__CLO1"], 0.0)   # clamped from -3
            self.assertEqual(st1["clo_scores"]["Q1__CLO2"], 9.0)   # untouched blank cell
            self.assertEqual(st2["clo_scores"]["Q1__CLO1"], 9.5)
            self.assertEqual(st2["clo_scores"]["Q1__CLO2"], 10.0)  # clamped from 15
            self.assertNotIn("FE1__CLO2", st2["clo_scores"])       # BAD skipped

            # 2. Download CSV template & round-trip import
            res_csv = self.client.get("/api/courses/c_import_1/scores/sample-template?format=csv")
            self.assertEqual(res_csv.status_code, 200)
            self.assertIn("EE_315_Sample_Score_Import.csv", res_csv.headers.get("Content-Disposition", ""))

            csv_rows = list(csv.reader(io.StringIO(res_csv.data.decode("utf-8-sig"))))
            csv_rows[3][fe1_clo2_idx] = "44"
            csv_out = io.StringIO()
            csv.writer(csv_out).writerows(csv_rows)
            res_csv_imp = self.client.post(
                "/api/courses/c_import_1/scores/import",
                data={"file": (io.BytesIO(csv_out.getvalue().encode("utf-8")), "scores.csv")},
                content_type="multipart/form-data",
            )
            self.assertEqual(res_csv_imp.status_code, 200)
            csv_json = res_csv_imp.get_json()
            self.assertEqual(csv_json["students"][1]["clo_scores"]["FE1__CLO2"], 44.0)

    def test_04_student_portal_locks_only_final_grade_until_exit_survey(self):
        """midterm_grade, finals_grade, and item scores stay visible; ONLY Final Grade is gated on survey_completed."""
        doc = _make_sample_course("c_survey_only_1", owner="faculty_tano", approved=True)
        courses_store.save_course_doc(doc)
        st_user = {
            "username": "2024-00011",
            "student_id": "2024-00011",
            "full_name": "Reyes, Ana",
            "role": "student",
            "workflow_roles": ["student"],
            "can_access_faculty_tools": False,
        }

        for use_fb_mode in (False, True):
            with patch.object(config, "USE_FIREBASE", use_fb_mode):
                if use_fb_mode:
                    firebase_persistence.save_course_to_db(doc)

                with patch("auth.current_user", return_value=st_user), \
                     patch("app.current_user", return_value=st_user):
                    # Before exit survey: midterm_grade, finals_grade, categories are VISIBLE;
                    # ONLY average_final_grade, transmuted_grade, passed are masked.
                    res_locked = self.client.get("/api/student/courses/c_survey_only_1/performance")
                    self.assertEqual(res_locked.status_code, 200)
                    pl = res_locked.get_json()
                    self.assertFalse(pl["grade_visibility"]["survey_completed"])
                    self.assertFalse(pl["grade_visibility"]["final_grade_unlocked"])
                    self.assertIsNotNone(pl["grades"]["midterm_grade"])
                    self.assertIsNotNone(pl["grades"]["finals_grade"])
                    self.assertGreater(len(pl["categories"]), 0)
                    self.assertIsNone(pl["grades"]["average_final_grade"])
                    self.assertIsNone(pl["grades"]["transmuted_grade"])
                    self.assertIsNone(pl["grades"]["passed"])
                    self.assertEqual(pl["grades"]["status_label"], "LOCKED_SURVEY_REQUIRED")
                    self.assertEqual(
                        pl["grades"]["final_grade_lock_reason"],
                        "Complete Course Exit Survey to View Final Grade",
                    )

                    # Complete exit survey -> unlocks Final Grade immediately
                    db_persistence.save_survey_response_db(
                        student_id="2024-00011",
                        subject_id="c_survey_only_1",
                        course_code="EE 315",
                        clo_ratings={"CLO1": 5, "CLO2": 5},
                        general_ratings={"syllabus_clarity": 5},
                        comments="Great course!",
                    )
                    res_open = self.client.get("/api/student/courses/c_survey_only_1/performance")
                    self.assertEqual(res_open.status_code, 200)
                    po = res_open.get_json()
                    self.assertTrue(po["grade_visibility"]["survey_completed"])
                    self.assertTrue(po["grade_visibility"]["final_grade_unlocked"])
                    self.assertIsNotNone(po["grades"]["midterm_grade"])
                    self.assertIsNotNone(po["grades"]["finals_grade"])
                    self.assertIsNotNone(po["grades"]["average_final_grade"])
                    self.assertIsNotNone(po["grades"]["transmuted_grade"])
                    self.assertIsNotNone(po["grades"]["passed"])
                    self.assertEqual(po["grades"]["status_label"], "PASSED")
                    self.assertIsNone(po["grades"]["final_grade_lock_reason"])


if __name__ == "__main__":
    unittest.main()
