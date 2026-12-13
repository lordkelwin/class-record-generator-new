"""
Non-destructive tests for CDIO Syllabus 3.0 & USeP IGA Quantification, Exports,
Curriculum Flowchart Enrichment, CQI Gap Feed, and Strict 3-Tier RBAC Dashboards.

All tests run in isolated tempfile.TemporaryDirectory() + _FakeFirestoreClient (zero live DB touches).
"""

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
import cdio_iga_engine
import config
import courses_store
import cqi_engine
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
    def __init__(self, store_dict, doc_id):
        self._store = store_dict
        self.id = doc_id

    def get(self):
        return _FakeSnap(self.id, self._store.get(self.id), ref=self)

    def set(self, data):
        self._store[self.id] = json.loads(json.dumps(data))

    def update(self, data):
        cur = self._store.setdefault(self.id, {})
        for k, v in data.items():
            if "." in k:
                node = cur
                parts = k.split(".")
                for p in parts[:-1]:
                    node = node.setdefault(p, {})
                node[parts[-1]] = json.loads(json.dumps(v))
            else:
                cur[k] = json.loads(json.dumps(v))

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
        return [
            _FakeSnap(k, v, ref=_FakeDocRef(self._store, k))
            for k, v in list(self._store.items())
        ]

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
        self._collections = {}

    def collection(self, name):
        store = self._collections.setdefault(name, {})
        return _FakeCollection(store)

    def batch(self):
        return _FakeBatch()


def _make_course_doc(
    cid: str,
    course_code: str,
    course_title: str,
    section: str,
    program_code: str,
    owner: str,
    faculty_name: str,
    clo_defs: list,
    students: list,
    extra_fields: dict = None,
) -> dict:
    bp = {
        "metadata": {
            "course_code": course_code,
            "course_title": course_title,
            "section": section,
            "semester_ay": "1st Semester, A.Y. 2026-2027",
            "program_code": program_code,
            "programs": [program_code],
            "faculty_name": faculty_name,
            "passing_percentage": 75.0,
        },
        "course_outcomes": clo_defs,
        "categories": [
            {
                "category_id": "MID_SA1",
                "term": "Midterm",
                "assessment_type": "SA",
                "assessment_code": "SA1",
                "name": "Summative Assessment 1 (Quizzes)",
                "weight_pct": 100.0,
                "items": [
                    {
                        "item_id": "Q1",
                        "name": "Quiz 1",
                        "max_score": 20.0,
                        "co_id": "CLO1",
                        "weight_pct": 50.0,
                        "clo_points": {"CLO1": 20.0},
                    },
                    {
                        "item_id": "Q2",
                        "name": "Quiz 2",
                        "max_score": 20.0,
                        "co_id": "CLO2",
                        "weight_pct": 50.0,
                        "clo_points": {"CLO2": 20.0},
                    },
                ],
            }
        ],
        "students": students,
        "learning_plan": [
            {"topic": "Fundamentals of Circuit Analysis (CDIO Skills: 1.2.1)"},
            {"topic": "Engineering Systems Design (CDIO Skills: 4.4.1)"},
        ],
    }
    wf = {"status": "approved", "cycle": 1, "signatures": {}}
    doc = {
        "id": cid,
        "owner": owner,
        "course_code": course_code,
        "course_title": course_title,
        "section": section,
        "program_code": program_code,
        "semester_ay": "1st Semester, A.Y. 2026-2027",
        "faculty_name": faculty_name,
        "blueprint": bp,
        "workflow": wf,
        "class_record_workflow": {"status": "draft", "cycle": 1},
    }
    if extra_fields:
        doc.update(extra_fields)
    syllabus_workflow._sync_doc_workflow_flags(doc, wf)
    return doc


class TestCdioIgaQuantificationAndRbac(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_data = self.tmpdir.name
        self.tmp_db = os.path.join(self.tmp_data, "test_catalog.db")
        self.tmp_students = os.path.join(self.tmp_data, "students.json")
        self.tmp_courses = os.path.join(self.tmp_data, "courses")
        self.tmp_users = os.path.join(self.tmp_data, "users.json")
        os.makedirs(self.tmp_courses, exist_ok=True)
        with open(self.tmp_users, "w", encoding="utf-8") as f:
            json.dump({}, f)
        with open(self.tmp_students, "w", encoding="utf-8") as f:
            json.dump({}, f)

        self.fake_fs = _FakeFirestoreClient()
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

        # Build isolated test courses in memory/temp store
        # Course 1 (BSEE, owned by faculty_ee1):
        #   CLO1 -> IGA2, IGA4; PGO a (1.1, 1.2, 2.1) + explicit CDIO Skills: 1.2.1 -> all 4 students score 16/20 -> Base-50 = 90.0 (Met)
        #   CLO2 -> IGA5; PGO c (4.3, 4.4, 2.3, 4.1) + explicit CDIO Skills: 4.4.1 -> 1 passes (15/20=87.5), 3 fail (4/20=60.0) -> 25% (<50% Not Met!)
        self.course_ee_1 = _make_course_doc(
            cid="c_test_ee1",
            course_code="EE 211",
            course_title="Electrical Circuits 1",
            section="BSEE 2A",
            program_code="EE",
            owner="faculty_ee1",
            faculty_name="Engr. Juan Dela Cruz",
            clo_defs=[
                {
                    "co_id": "CLO1",
                    "description": "Solve DC circuits (CDIO Skills: 1.2.1)",
                    "program_outcomes": "PGO a",
                    "performance_indicator": "a.1",
                    "iga_aligned": "IGA2, IGA4",
                    "ied_level": "I",
                    "target_score_pct": 75.0,
                    "target_class_pass_pct": 50.0,
                },
                {
                    "co_id": "CLO2",
                    "description": "Design resistive bridge (CDIO Skills: 4.4.1)",
                    "program_outcomes": "PGO c",
                    "performance_indicator": "c.1",
                    "iga_aligned": "IGA5",
                    "ied_level": "E",
                    "target_score_pct": 75.0,
                    "target_class_pass_pct": 50.0,
                },
            ],
            students=[
                {"student_id": "2024-00001", "last_name": "Alba", "first_name": "Ana", "scores": {"Q1__CLO1": 16, "Q2__CLO2": 15}},
                {"student_id": "2024-00002", "last_name": "Bautista", "first_name": "Ben", "scores": {"Q1__CLO1": 16, "Q2__CLO2": 4}},
                {"student_id": "2024-00003", "last_name": "Cruz", "first_name": "Cara", "scores": {"Q1__CLO1": 16, "Q2__CLO2": 4}},
                {"student_id": "2024-00004", "last_name": "Diaz", "first_name": "Dan", "scores": {"Q1__CLO1": 16, "Q2__CLO2": 4}},
            ],
        )

        # Course 2 (BSEE, owned by faculty_ee2)
        self.course_ee_2 = _make_course_doc(
            cid="c_test_ee2",
            course_code="EE 415",
            course_title="Electrical Apparatus",
            section="BSEE 4A",
            program_code="BSEE",
            owner="faculty_ee2",
            faculty_name="Engr. Maria Santos",
            clo_defs=[
                {
                    "co_id": "CLO1",
                    "description": "Test transformers (CDIO Skills: 2.2.1)",
                    "program_outcomes": "PGO b",
                    "performance_indicator": "b.1",
                    "iga_aligned": "IGA2",
                    "ied_level": "D",
                    "target_score_pct": 75.0,
                    "target_class_pass_pct": 50.0,
                }
            ],
            students=[
                {"student_id": "2022-00101", "last_name": "Reyes", "first_name": "Rex", "scores": {"Q1__CLO1": 18}},
            ],
        )

        # Course 3 (BSECE, handled via instructor_username by faculty_ece1)
        self.course_ece_1 = _make_course_doc(
            cid="c_test_ece1",
            course_code="ECE 311",
            course_title="Electronics 1",
            section="BSECE 3A",
            program_code="ECE",
            owner="legacy_uploader",
            faculty_name="Engr. Elena Torres",
            extra_fields={"instructor_username": "faculty_ece1"},
            clo_defs=[
                {
                    "co_id": "CLO1",
                    "description": "Analyze BJT amplifiers (CDIO Skills: 1.3.1, 2.1.2)",
                    "program_outcomes": "PGO e",
                    "performance_indicator": "e.2",
                    "iga_aligned": "IGA1, IGA5",
                    "ied_level": "E",
                    "target_score_pct": 75.0,
                    "target_class_pass_pct": 50.0,
                }
            ],
            students=[
                {"student_id": "2023-00201", "last_name": "Lim", "first_name": "Leo", "scores": {"Q1__CLO1": 14}},
            ],
        )

        courses_store.save_course_doc(self.course_ee_1)
        courses_store.save_course_doc(self.course_ee_2)
        courses_store.save_course_doc(self.course_ece_1)

        self.user_faculty_ee1 = {
            "username": "faculty_ee1",
            "full_name": "Engr. Juan Dela Cruz",
            "role": "faculty",
            "workflow_roles": ["review_committee"],
            "program_codes": ["EE"],
            "can_access_faculty_tools": True,
            "must_change_password": False,
        }
        self.user_faculty_ece1 = {
            "username": "faculty_ece1",
            "full_name": "Engr. Elena Torres",
            "role": "faculty",
            "workflow_roles": ["faculty"],
            "program_codes": ["ECE"],
            "can_access_faculty_tools": True,
            "must_change_password": False,
        }
        self.user_ph_ee = {
            "username": "ph_ee",
            "full_name": "Engr. Charito Claro",
            "role": "faculty",
            "workflow_roles": ["program_head", "review_committee"],
            "program_codes": ["EE"],
            "can_access_faculty_tools": True,
            "must_change_password": False,
        }
        self.user_qa_head = {
            "username": "qahead_ce",
            "full_name": "Dr. QA Head",
            "role": "faculty",
            "workflow_roles": ["qa_head"],
            "program_codes": ["EE"],
            "can_access_faculty_tools": True,
            "must_change_password": False,
        }
        self.user_assoc_dean = {
            "username": "assoc_dean",
            "full_name": "Engr. Randy Tongson",
            "role": "faculty",
            "workflow_roles": ["program_head", "associate_dean", "review_committee"],
            "program_codes": ["ME"],
            "can_access_faculty_tools": True,
            "must_change_password": False,
        }
        self.user_dean = {
            "username": "dean_cataytay",
            "full_name": "Dr. Joie Cataytay",
            "role": "faculty",
            "workflow_roles": ["dean", "review_committee"],
            "program_codes": ["ABE"],
            "can_access_faculty_tools": True,
            "must_change_password": False,
        }
        self.user_student = {
            "username": "2024-00001",
            "student_id": "2024-00001",
            "role": "student",
            "workflow_roles": ["student"],
            "must_change_password": False,
        }

    def tearDown(self):
        firebase_persistence.set_firestore_client_for_tests(None)
        for p in reversed(self.patches):
            p.stop()
        self.tmpdir.cleanup()

    def test_01_cdio_taxonomy_explicit_skills_and_crosswalks(self):
        """Full CDIO 3.0 taxonomy, explicit skill tag parsing, PGO crosswalks across programs, and IED/ITU mapping."""
        catalog = cdio_iga_engine.get_cdio_catalog()
        self.assertEqual(len(catalog["sections"]), 4)
        total_stds = sum(len(s["standards"]) for s in catalog["sections"])
        self.assertEqual(total_stds, 19)

        # Explicit skill tags + PGO mapping
        mappings = cdio_iga_engine.derive_course_cdio_mappings(
            {
                "code": "EE 312",
                "title": "Power Systems",
                "pgo_pi": "PGO-c-c.1 [E]",
                "topics": ["Load Flow Analysis (CDIO Skills: 1.2.1, 2.1.3)"],
            },
            program_code="BSEE",
        )
        by_code = {m["code"]: m for m in mappings}
        self.assertIn("1.2", by_code)
        self.assertEqual(by_code["1.2"]["skills"], ["1.2.1"])
        self.assertIn("2.1", by_code)
        self.assertEqual(by_code["2.1"]["skills"], ["2.1.3"])
        self.assertIn("4.4", by_code)
        self.assertEqual(by_code["4.4"]["ied"], "E")
        self.assertEqual(by_code["4.4"]["itu"], "T")
        self.assertEqual(by_code["4.4"]["itu_label"], "Teach")

        # BSGeo numeric PGOs
        geo_maps = cdio_iga_engine.derive_course_cdio_mappings(
            {"code": "GEO 411", "pgo_pi": "PGO22 [D]"},
            program_code="BSGeo",
        )
        geo_codes = {m["code"] for m in geo_maps}
        self.assertTrue({"4.3", "4.4", "4.7"}.issubset(geo_codes))
        self.assertEqual(next(m for m in geo_maps if m["code"] == "4.4")["itu"], "U")

    def test_02_course_quantification_math_and_cqi_gap_feed(self):
        """Verify Base-50 CLO->IGA/CDIO quantification math, student_rows, and CQI gap synthesis."""
        rep = cdio_iga_engine.compute_course_cdio_iga_report(self.course_ee_1)
        self.assertEqual(rep["course_id"], "c_test_ee1")
        self.assertEqual(rep["program_code"], "BSEE")
        self.assertEqual(rep["summary"]["student_count"], 4)
        self.assertEqual(rep["summary"]["clo_count"], 2)
        self.assertEqual(rep["summary"]["iga_mapped_count"], 3)  # IGA2, IGA4, IGA5
        self.assertEqual(rep["summary"]["iga_met_count"], 2)     # IGA2, IGA4 Met; IGA5 Not Met

        iga_map = {r["code"]: r for r in rep["iga_results"]}
        self.assertEqual(iga_map["IGA2"]["avg_score"], 90.0)
        self.assertEqual(iga_map["IGA2"]["attainment_rate_pct"], 100.0)
        self.assertEqual(iga_map["IGA2"]["status"], "Met")
        self.assertEqual(iga_map["IGA5"]["avg_score"], 66.88)
        self.assertEqual(iga_map["IGA5"]["attainment_rate_pct"], 25.0)
        self.assertEqual(iga_map["IGA5"]["students_met"], 1)
        self.assertEqual(iga_map["IGA5"]["status"], "Not Met")
        self.assertEqual(iga_map["IGA1"]["status"], "Unmapped")

        cdio_map = {r["code"]: r for r in rep["cdio_results"]}
        self.assertEqual(cdio_map["1.2"]["skills"], ["1.2.1"])
        self.assertEqual(cdio_map["1.2"]["avg_score"], 90.0)
        self.assertEqual(cdio_map["1.2"]["itu_levels"], ["I"])
        self.assertEqual(cdio_map["4.4"]["skills"], ["4.4.1"])
        self.assertEqual(cdio_map["4.4"]["attainment_rate_pct"], 25.0)
        self.assertEqual(cdio_map["4.4"]["itu_levels"], ["T"])
        self.assertEqual(cdio_map["4.4"]["status"], "Not Met")

        # Student breakdown keys
        st1 = next(s for s in rep["student_rows"] if s["student_id"] == "2024-00001")
        self.assertEqual(st1["clo_grades"]["CLO1"], 90.0)
        self.assertEqual(st1["clo_grades"]["CLO2"], 87.5)
        self.assertEqual(st1["iga_scores"]["IGA2"], 90.0)
        self.assertEqual(st1["cdio_scores"]["4.4"], 87.5)
        self.assertEqual(st1["iga_total_count"], 3)
        self.assertEqual(st1["cdio_total_count"], 7)

        # CQI gap feed & cqi_engine integration
        gap_codes = {(g["framework"], g["code"]) for g in rep["cqi_gap_feed"]}
        self.assertIn(("IGA", "IGA5"), gap_codes)
        self.assertIn(("CDIO", "4.4"), gap_codes)

        draft = cqi_engine.synthesize_cqi_plan(self.course_ee_1)
        self.assertTrue(len(draft["cdio_iga_gaps"]) >= 2)
        self.assertIn("IGA5", draft["gap_analysis"])
        self.assertIn("4.4", draft["action_plan"])

    def test_03_course_report_and_xlsx_csv_exports_endpoints(self):
        """Verify /cdio-iga-report and /export-cdio-iga-report (XLSX 4-sheet & CSV) + access control."""
        # Unauthenticated -> 401
        res_unauth = self.client.get("/api/courses/c_test_ee1/cdio-iga-report")
        self.assertEqual(res_unauth.status_code, 401)

        # Student -> 403
        with patch("app.current_user", return_value=self.user_student), \
             patch("auth.current_user", return_value=self.user_student):
            res_stu = self.client.get("/api/courses/c_test_ee1/cdio-iga-report")
            self.assertEqual(res_stu.status_code, 403)

        # Unrelated faculty -> 403
        with patch("app.current_user", return_value=self.user_faculty_ece1), \
             patch("auth.current_user", return_value=self.user_faculty_ece1):
            res_other = self.client.get("/api/courses/c_test_ee1/cdio-iga-report")
            self.assertEqual(res_other.status_code, 403)

        # Owner faculty -> 200 JSON + XLSX + CSV
        with patch("app.current_user", return_value=self.user_faculty_ee1), \
             patch("auth.current_user", return_value=self.user_faculty_ee1):
            res_ok = self.client.get("/api/courses/c_test_ee1/cdio-iga-report")
            self.assertEqual(res_ok.status_code, 200)
            payload = res_ok.get_json()
            self.assertEqual(payload["course_id"], "c_test_ee1")
            self.assertIn("cqi_gap_feed", payload)

            res_xlsx = self.client.get("/api/courses/c_test_ee1/export-cdio-iga-report?format=xlsx")
            self.assertEqual(res_xlsx.status_code, 200)
            self.assertIn(".xlsx", res_xlsx.headers.get("Content-Disposition", ""))
            wb = openpyxl.load_workbook(io.BytesIO(res_xlsx.data))
            self.assertEqual(wb.sheetnames, ["Summary", "IGA Quantification", "CDIO Quantification", "Student Breakdown"])
            self.assertEqual(wb["IGA Quantification"].cell(row=2, column=1).value, "IGA1")

            res_csv = self.client.get("/api/courses/c_test_ee1/export-cdio-iga-report?format=csv")
            self.assertEqual(res_csv.status_code, 200)
            self.assertIn(".csv", res_csv.headers.get("Content-Disposition", ""))
            csv_text = res_csv.data.decode("utf-8-sig")
            rows = list(csv.reader(io.StringIO(csv_text)))
            flat = "\n".join(",".join(r) for r in rows)
            self.assertIn("IGA Quantification", flat)
            self.assertIn("CDIO Syllabus 3.0 Quantification", flat)
            self.assertIn("2024-00001", flat)

    def test_04_curriculum_flowchart_cdio_enrichment(self):
        """Verify /api/curriculum/flowchart enriches all courses, terms, cdio_catalog, and cdio_coverage_matrix."""
        with patch("app.current_user", return_value=self.user_dean), \
             patch("auth.current_user", return_value=self.user_dean):
            res = self.client.get("/api/curriculum/flowchart?program=BSEE")
            self.assertEqual(res.status_code, 200)
            data = res.get_json()

            self.assertIn("cdio_catalog", data)
            self.assertEqual(len(data["cdio_catalog"]["sections"]), 4)
            self.assertIn("cdio_coverage_matrix", data)
            matrix = data["cdio_coverage_matrix"]
            self.assertEqual(len(matrix["by_section"]), 4)
            self.assertGreater(matrix["total_mapped_courses"], 0)
            self.assertTrue(len(matrix["by_term"]) >= 8)
            self.assertIn("section_counts", matrix["by_term"][0])
            self.assertIn("itu_counts", matrix["by_term"][0])

            # Every course in courses and terms[*].courses has cdio_mappings, cdio_codes, cdio_sections
            for c in data["courses"]:
                self.assertTrue(isinstance(c.get("cdio_mappings"), list) and len(c["cdio_mappings"]) > 0)
                self.assertTrue(isinstance(c.get("cdio_codes"), list) and len(c["cdio_codes"]) > 0)
                self.assertTrue(isinstance(c.get("cdio_sections"), list) and len(c["cdio_sections"]) > 0)
                first_m = c["cdio_mappings"][0]
                for key in ("code", "section_id", "section_title", "title", "skills", "ied", "itu", "itu_label"):
                    self.assertIn(key, first_m)

            for term in data["terms"]:
                for tc in term["courses"]:
                    self.assertIn("cdio_mappings", tc)
                    self.assertIn("cdio_codes", tc)
                    self.assertIn("cdio_sections", tc)

    def test_05_strict_3_tier_rbac_dashboard_and_tampering(self):
        """Verify Faculty, Program Head, QA Head, Associate Dean, and Dean RBAC + ?program= tampering defense."""
        # 1. Pure Faculty (faculty_ee1): sees ONLY c_test_ee1 even when tampering ?program=BSECE or ?course_id=c_test_ece1
        with patch("app.current_user", return_value=self.user_faculty_ee1), \
             patch("auth.current_user", return_value=self.user_faculty_ee1):
            res = self.client.get("/api/dashboard/iga-cdio?program=BSECE&course_id=c_test_ece1")
            self.assertEqual(res.status_code, 200)
            d = res.get_json()
            self.assertEqual(d["rbac"]["scope_tier"], "faculty")
            self.assertFalse(d["rbac"]["can_select_program"])
            self.assertIsNone(d["rbac"]["locked_program"])
            self.assertEqual(d["iga_dashboard"]["kpis"]["courses_evaluated"], 0)  # c_test_ece1 blocked

            res2 = self.client.get("/api/dashboard/iga-cdio?program=BSECE")
            d2 = res2.get_json()
            c_ids = [c["course_id"] for c in d2["iga_dashboard"]["course_contributions"]]
            self.assertEqual(c_ids, ["c_test_ee1"])

        # 2. Pure Faculty via instructor_username (faculty_ece1): sees ONLY c_test_ece1
        with patch("app.current_user", return_value=self.user_faculty_ece1), \
             patch("auth.current_user", return_value=self.user_faculty_ece1):
            res = self.client.get("/api/dashboard/iga-cdio?program=ALL")
            d = res.get_json()
            self.assertEqual(d["rbac"]["scope_tier"], "faculty")
            self.assertEqual(
                [c["course_id"] for c in d["cdio_dashboard"]["course_contributions"]],
                ["c_test_ece1"],
            )

        # 3. Program Head (ph_ee, locked to BSEE): sees ONLY c_test_ee1 + c_test_ee2, ignores ?program=BSECE
        with patch("app.current_user", return_value=self.user_ph_ee), \
             patch("auth.current_user", return_value=self.user_ph_ee):
            res = self.client.get("/api/dashboard/iga-cdio?program=BSECE")
            self.assertEqual(res.status_code, 200)
            d = res.get_json()
            self.assertEqual(d["rbac"]["scope_tier"], "program")
            self.assertFalse(d["rbac"]["can_select_program"])
            self.assertEqual(d["rbac"]["locked_program"], "BSEE")
            self.assertEqual(d["rbac"]["selected_program"], "BSEE")
            c_ids = {c["course_id"] for c in d["iga_dashboard"]["course_contributions"]}
            self.assertEqual(c_ids, {"c_test_ee1", "c_test_ee2"})
            self.assertNotIn("c_test_ece1", c_ids)

        # 4. College Oversight (qa_head, associate_dean with program_head+ME, dean with role=faculty+ABE)
        for oversight_user, expected_role in (
            (self.user_qa_head, "qa_head"),
            (self.user_assoc_dean, "associate_dean"),
            (self.user_dean, "dean"),
        ):
            with patch("app.current_user", return_value=oversight_user), \
                 patch("auth.current_user", return_value=oversight_user):
                res_all = self.client.get("/api/dashboard/iga-cdio?program=ALL")
                self.assertEqual(res_all.status_code, 200)
                d_all = res_all.get_json()
                self.assertEqual(d_all["rbac"]["role"], expected_role)
                self.assertEqual(d_all["rbac"]["scope_tier"], "college")
                self.assertTrue(d_all["rbac"]["can_select_program"])
                self.assertIsNone(d_all["rbac"]["locked_program"])
                self.assertEqual(d_all["rbac"]["selected_program"], "ALL")
                c_ids_all = {c["course_id"] for c in d_all["iga_dashboard"]["course_contributions"]}
                self.assertEqual(c_ids_all, {"c_test_ee1", "c_test_ee2", "c_test_ece1"})

                res_ece = self.client.get("/api/dashboard/iga-cdio?program=ECE")
                d_ece = res_ece.get_json()
                self.assertEqual(d_ece["rbac"]["selected_program"], "BSECE")
                self.assertEqual(
                    [c["course_id"] for c in d_ece["cdio_dashboard"]["course_contributions"]],
                    ["c_test_ece1"],
                )


if __name__ == "__main__":
    unittest.main()
