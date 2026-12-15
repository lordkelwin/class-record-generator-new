"""
Isolated tests for Completed CQI Cycle Archival, 1-Year Revisit Engine,
CLO Export Workflow Integrity, Grade Outcomes Single-Course Scope, and
SQLite/Firestore Persistence (`USE_FIREBASE=false`, `tempfile.TemporaryDirectory()`).
"""

import atexit
import copy
import os
import shutil
import sys
import tempfile
import unittest
from dataclasses import asdict
from datetime import timedelta
from unittest.mock import patch

# Isolate module-import initialization away from production data/
_BOOT_DATA_DIR = tempfile.mkdtemp(prefix="cqi_arch_boot_")
atexit.register(lambda: shutil.rmtree(_BOOT_DATA_DIR, ignore_errors=True))
os.environ["USE_FIREBASE"] = "false"
if "config" not in sys.modules:
    os.environ["DATA_DIR"] = _BOOT_DATA_DIR
    os.environ["COURSES_DIR"] = os.path.join(_BOOT_DATA_DIR, "courses")
    os.environ["USERS_JSON_PATH"] = os.path.join(_BOOT_DATA_DIR, "users.json")
    os.environ["STUDENTS_JSON_PATH"] = os.path.join(_BOOT_DATA_DIR, "students.json")
    os.environ["DATABASE_PATH"] = os.path.join(_BOOT_DATA_DIR, "academic_catalog.db")
    os.environ["SECRET_KEY_FILE"] = os.path.join(_BOOT_DATA_DIR, "secret_key")

from werkzeug.security import generate_password_hash

import app as flask_app
import auth
import clo_report_workflow
import config
import courses_store
import cqi_archive
import db_persistence
import firebase_persistence
import sample_syllabus
import student_store
import time_utils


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
    def __init__(self, store, doc_id):
        self._store = store
        self._id = doc_id

    def get(self):
        return _FakeSnap(self._id, self._store.get(self._id))

    def set(self, data):
        self._store[self._id] = copy.deepcopy(data)


class _FakeCollection:
    def __init__(self, store):
        self._store = store

    def document(self, doc_id):
        return _FakeDocRef(self._store, doc_id)

    def stream(self):
        return [_FakeSnap(k, v) for k, v in self._store.items()]


class _FakeFirestoreClient:
    def __init__(self):
        self.collections = {}

    def collection(self, name):
        return _FakeCollection(self.collections.setdefault(name, {}))


def _make_course(
    course_id="c_arch_1",
    course_code="EE 311",
    course_title="Electrical Circuits III",
    program_code="EE",
    section="3A",
    semester_ay="1st Semester, A.Y. 2026-2027",
    owner="faculty_ee1",
    scores_by_co=None,
):
    bp_obj = sample_syllabus.get_default_blueprint()
    bp = asdict(bp_obj) if not isinstance(bp_obj, dict) else copy.deepcopy(bp_obj)
    bp["metadata"]["course_code"] = course_code
    bp["metadata"]["course_title"] = course_title
    bp["metadata"]["program_code"] = program_code
    bp["metadata"]["programs"] = [program_code]
    bp["metadata"]["section"] = section
    bp["metadata"]["semester_ay"] = semester_ay
    bp["metadata"]["faculty_name"] = "Engr. EE One"
    bp["metadata"]["passing_percentage"] = 75.0
    bp["course_outcomes"] = [
        {
            "co_id": "CO1",
            "description": "Analyze polyphase circuits.",
            "program_outcomes": "PGO a",
            "performance_indicator": "PI a.1",
            "degree_target": 75.0,
            "target_pct": 50.0,
            "target_score_pct": 75.0,
            "target_class_pass_pct": 50.0,
        },
        {
            "co_id": "CO2",
            "description": "Design balanced load networks.",
            "program_outcomes": "PGO c",
            "performance_indicator": "PI c.1",
            "degree_target": 75.0,
            "target_pct": 50.0,
            "target_score_pct": 75.0,
            "target_class_pass_pct": 50.0,
        },
    ]
    bp["categories"] = [
        {
            "category_id": "SA1",
            "term": "Midterm",
            "name": "Summative Exam 1",
            "assessment_code": "SA1",
            "assessment_type": "SA",
            "weight_pct": 50.0,
            "items": [
                {"item_id": "IT1", "name": "Exam 1", "max_score": 100.0, "co_id": "CO1"},
            ],
        },
        {
            "category_id": "SA2",
            "term": "Finals",
            "name": "Summative Exam 2",
            "assessment_code": "SA2",
            "assessment_type": "SA",
            "weight_pct": 50.0,
            "items": [
                {"item_id": "IT2", "name": "Exam 2", "max_score": 100.0, "co_id": "CO2"},
            ],
        },
    ]
    s_cfg = scores_by_co or {"CO1": [80.0, 90.0], "CO2": [20.0, 30.0]}
    students = []
    n_students = max(len(s_cfg.get("CO1", [])), len(s_cfg.get("CO2", [])), 1)
    for idx in range(n_students):
        sc1 = s_cfg.get("CO1", [80.0])[idx] if idx < len(s_cfg.get("CO1", [])) else 80.0
        sc2 = s_cfg.get("CO2", [20.0])[idx] if idx < len(s_cfg.get("CO2", [])) else 20.0
        students.append({
            "student_id": f"2026-000{idx + 1}",
            "name": f"Student {idx + 1}",
            "scores": {"IT1": sc1, "IT2": sc2},
        })
    bp["students"] = students

    return {
        "id": course_id,
        "course_id": course_id,
        "owner": owner,
        "faculty_name": "Engr. EE One",
        "course_code": course_code,
        "course_title": course_title,
        "program_code": program_code,
        "section": section,
        "semester_ay": semester_ay,
        "workflow": {"status": "approved", "signatures": [], "history": []},
        "clo_report_workflow": clo_report_workflow.default_clo_report_workflow(owner),
        "blueprint": bp,
    }


def _make_cqi_plan_payload(doc, status="submitted"):
    return {
        "course_id": doc["id"],
        "course_code": doc["course_code"],
        "course_title": doc["course_title"],
        "section": doc["section"],
        "program_code": doc["program_code"],
        "semester_ay": doc["semester_ay"],
        "faculty_username": doc["owner"],
        "faculty_name": doc.get("faculty_name") or doc["owner"],
        "targeted_clos": ["CO2"],
        "action_plan": (
            "1. Targeted CLO Remediation (CO2): Conduct guided problem-solving drills.\n"
            "2. Assessment Calibration: Add worked rubric examples prior to SA2."
        ),
        "target_kpis": (
            "Achieve >= 75.0% cohort CLO attainment for CO2.\n"
            "Raise SA2 passing rate above 80%."
        ),
        "status": status,
        "submitted_at": time_utils.now_iso(),
        "revisit_date": "2027-12-15",
        "revisit_term": "1st Semester, A.Y. 2027-2028",
        "revisit_status": "Upcoming",
    }


class TestCqiArchiveAndRevisit(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_data = self.tmpdir.name
        self.tmp_db = os.path.join(self.tmp_data, "test_cqi_archive.db")
        self.tmp_students = os.path.join(self.tmp_data, "students.json")
        self.tmp_courses = os.path.join(self.tmp_data, "courses")
        self.tmp_users = os.path.join(self.tmp_data, "users.json")
        os.makedirs(self.tmp_courses, exist_ok=True)
        with open(self.tmp_students, "w", encoding="utf-8") as f:
            f.write("{}")
        with open(self.tmp_users, "w", encoding="utf-8") as f:
            f.write("{}")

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

        db_persistence.init_db()
        self._seed_users()
        flask_app.app.config["TESTING"] = True
        self.client = flask_app.app.test_client()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmpdir.cleanup()

    def _seed_users(self):
        pw = generate_password_hash("pass123")
        auth._save_users({
            "faculty_ee1": {
                "username": "faculty_ee1",
                "full_name": "Engr. EE One",
                "role": "faculty",
                "workflow_roles": ["faculty"],
                "program_codes": ["EE"],
                "password_hash": pw,
            },
            "faculty_ce1": {
                "username": "faculty_ce1",
                "full_name": "Engr. CE One",
                "role": "faculty",
                "workflow_roles": ["faculty"],
                "program_codes": ["CE"],
                "password_hash": pw,
            },
            "ph_ee": {
                "username": "ph_ee",
                "full_name": "Engr. PH EE",
                "role": "program_head",
                "workflow_roles": ["program_head"],
                "program_codes": ["EE"],
                "password_hash": pw,
            },
            "ph_ce": {
                "username": "ph_ce",
                "full_name": "Engr. PH CE",
                "role": "program_head",
                "workflow_roles": ["program_head"],
                "program_codes": ["CE"],
                "password_hash": pw,
            },
            "qa_head_user": {
                "username": "qa_head_user",
                "full_name": "Dr. QA Head",
                "role": "qa_head",
                "workflow_roles": ["qa_head"],
                "program_codes": ["*"],
                "password_hash": pw,
            },
            "dean_user": {
                "username": "dean_user",
                "full_name": "Dr. Dean",
                "role": "dean",
                "workflow_roles": ["dean"],
                "program_codes": ["*"],
                "password_hash": pw,
            },
            "student_u1": {
                "username": "student_u1",
                "full_name": "Student One",
                "role": "student",
                "student_id": "2026-00001",
                "password_hash": pw,
            },
        })

    def _login(self, username):
        with self.client.session_transaction() as sess:
            sess["username"] = username

    def test_01_non_archival_on_single_approval_and_dual_order_a(self):
        doc = _make_course("c_order_a")
        courses_store.save_course_doc(doc)
        db_persistence.save_cqi_plan_db(_make_cqi_plan_payload(doc, status="submitted"))

        # Submit CLO report first
        self._login("faculty_ee1")
        r_sub = self.client.post("/api/courses/c_order_a/clo-report/submit", json={"notes": "Ready"})
        self.assertEqual(r_sub.status_code, 200)

        # Order A Step 1: Approve ONLY CLO Report (CQI plan still 'submitted') -> NO archive
        self._login("ph_ee")
        r_clo_app = self.client.post("/api/courses/c_order_a/clo-report/review", json={"decision": "approve"})
        self.assertEqual(r_clo_app.status_code, 200)
        d_clo = r_clo_app.get_json()
        self.assertIsNone(d_clo["archived_cqi_cycle"])
        self.assertIsNone(db_persistence.get_archived_cqi_cycle_by_course_db("c_order_a"))

        # Order A Step 2: Now approve CQI Plan -> Dual approval triggers archival!
        r_cqi_app = self.client.post(
            "/api/workflow/cqi-plans/c_order_a/review",
            json={"action": "approve", "remarks": "Approved CQI"},
        )
        self.assertEqual(r_cqi_app.status_code, 200)
        d_cqi = r_cqi_app.get_json()
        arch = d_cqi["archived_cqi_cycle"]
        self.assertIsNotNone(arch)
        self.assertEqual(arch["archive_id"], "arch_c_order_a")
        self.assertEqual(arch["academic_year"], "A.Y. 2026-2027")
        self.assertEqual(arch["semester"], "1st Semester")
        self.assertIn("+08:00", arch["archived_at"])
        self.assertIn("+08:00", arch["revisit_due_at"])
        self.assertEqual(len(arch["baseline_clo_metrics"]), 2)
        self.assertEqual(arch["baseline_clo_metrics"][0]["co_id"], "CO1")
        self.assertEqual(arch["baseline_clo_metrics"][0]["attainment_pct"], 100.0)
        self.assertEqual(arch["baseline_clo_metrics"][1]["co_id"], "CO2")
        self.assertEqual(arch["baseline_clo_metrics"][1]["attainment_pct"], 0.0)
        self.assertEqual(len(arch["recommended_actions"]), 2)
        self.assertEqual(arch["recommended_actions"][0]["implementation_status"], "Pending")

    def test_02_dual_order_b_and_idempotency_immutable_baseline(self):
        doc = _make_course("c_order_b")
        courses_store.save_course_doc(doc)
        db_persistence.save_cqi_plan_db(_make_cqi_plan_payload(doc, status="submitted"))

        # Submit CLO report (for_program_head, not yet approved)
        self._login("faculty_ee1")
        self.client.post("/api/courses/c_order_b/clo-report/submit", json={"notes": "Submitted"})

        # Order B Step 1: Approve ONLY CQI Plan -> NO archive yet
        self._login("ph_ee")
        r_cqi_app = self.client.post(
            "/api/workflow/cqi-plans/c_order_b/review",
            json={"action": "approve", "remarks": "Approved first"},
        )
        self.assertEqual(r_cqi_app.status_code, 200)
        self.assertIsNone(r_cqi_app.get_json()["archived_cqi_cycle"])
        self.assertIsNone(db_persistence.get_archived_cqi_cycle_by_course_db("c_order_b"))

        # Order B Step 2: Approve CLO Report -> Dual approval triggers archival!
        r_clo_app = self.client.post("/api/courses/c_order_b/clo-report/review", json={"decision": "approve"})
        self.assertEqual(r_clo_app.status_code, 200)
        arch = r_clo_app.get_json()["archived_cqi_cycle"]
        self.assertIsNotNone(arch)
        self.assertEqual(arch["archive_id"], "arch_c_order_b")
        baseline_snapshot = copy.deepcopy(arch["baseline_clo_metrics"])

        # Verify +365d PST due calculation
        arch_dt = time_utils.parse_manila_dt(arch["archived_at"])
        due_dt = time_utils.parse_manila_dt(arch["revisit_due_at"])
        self.assertEqual((due_dt - arch_dt).days, 365)
        self.assertEqual(arch["revisit_due_date"], due_dt.strftime("%Y-%m-%d"))

        # Mutate course scores and re-run maybe_archive_completed_cycle -> baseline must remain immutable!
        mutated_doc = courses_store.find_course("c_order_b")
        for st in mutated_doc["blueprint"]["students"]:
            st["scores"]["IT2"] = 100.0
        re_arch = cqi_archive.maybe_archive_completed_cycle(mutated_doc)
        self.assertEqual(re_arch["baseline_clo_metrics"], baseline_snapshot)

    def test_03_revisit_triggers_time_and_reoffering_and_comparison(self):
        doc_old = _make_course(
            "c_old_ee311",
            course_code="EE 311",
            semester_ay="1st Semester, A.Y. 2026-2027",
            scores_by_co={"CO1": [90.0, 90.0], "CO2": [20.0, 20.0]},
        )
        doc_old["clo_report_workflow"]["status"] = "approved"
        doc_old["clo_report_workflow"]["approved_at"] = time_utils.now_iso()
        courses_store.save_course_doc(doc_old)
        cqi_plan = _make_cqi_plan_payload(doc_old, status="approved_scheduled")
        db_persistence.save_cqi_plan_db(cqi_plan)

        arch = cqi_archive.maybe_archive_completed_cycle(doc_old, cqi_plan=cqi_plan)
        self.assertIsNotNone(arch)

        # Before +365d and no newer offering -> not due
        arch_dt = time_utils.parse_manila_dt(arch["archived_at"])
        ev_early = cqi_archive.evaluate_archive_revisit_due(
            arch,
            all_courses=[doc_old],
            now_dt=arch_dt + timedelta(days=120),
        )
        self.assertFalse(ev_early["is_revisit_due"])

        # At +365d -> due by 1-year window
        ev_due = cqi_archive.evaluate_archive_revisit_due(
            arch,
            all_courses=[doc_old],
            now_dt=arch_dt + timedelta(days=365),
        )
        self.assertTrue(ev_due["is_revisit_due"])
        self.assertIn("1-Year", ev_due["revisit_trigger_reason"])

        # Newer offering with normalized course code in AY 2027-2028 -> due even before +365d
        doc_new = _make_course(
            "c_new_ee311",
            course_code="ee  311",
            semester_ay="1st Semester, A.Y. 2027-2028",
            scores_by_co={"CO1": [90.0, 90.0], "CO2": [85.0, 90.0]},
        )
        courses_store.save_course_doc(doc_new)
        ev_reoffer = cqi_archive.evaluate_archive_revisit_due(
            arch,
            all_courses=[doc_old, doc_new],
            now_dt=arch_dt + timedelta(days=30),
        )
        self.assertTrue(ev_reoffer["is_revisit_due"])
        self.assertEqual(ev_reoffer["reoffering_course_id"], "c_new_ee311")

        # Side-by-side comparison via API on new offering
        self._login("faculty_ee1")
        r_comp = self.client.get("/api/courses/c_new_ee311/cqi/revisit-comparison")
        self.assertEqual(r_comp.status_code, 200)
        comp = r_comp.get_json()
        self.assertTrue(comp["success"])
        self.assertEqual(comp["archive_id"], "arch_c_old_ee311")
        by_co = {c["co_id"]: c for c in comp["clo_comparisons"]}
        self.assertEqual(by_co["CO1"]["baseline_pct"], 100.0)
        self.assertEqual(by_co["CO1"]["current_pct"], 100.0)
        self.assertEqual(by_co["CO1"]["delta_pct"], 0.0)
        self.assertFalse(by_co["CO1"]["improved"])
        self.assertEqual(by_co["CO2"]["baseline_pct"], 0.0)
        self.assertEqual(by_co["CO2"]["current_pct"], 100.0)
        self.assertEqual(by_co["CO2"]["delta_pct"], 100.0)
        self.assertTrue(by_co["CO2"]["improved"])

    def test_04_archives_rbac_put_validation_and_bell_deduplication(self):
        doc_ee = _make_course("c_ee_rb", course_code="EE 320", program_code="EE", owner="faculty_ee1")
        doc_ee["clo_report_workflow"]["status"] = "approved"
        doc_ce = _make_course("c_ce_rb", course_code="CE 320", program_code="CE", owner="faculty_ce1")
        doc_ce["clo_report_workflow"]["status"] = "approved"
        courses_store.save_course_doc(doc_ee)
        courses_store.save_course_doc(doc_ce)

        p_ee = _make_cqi_plan_payload(doc_ee, status="approved_scheduled")
        p_ce = _make_cqi_plan_payload(doc_ce, status="approved_scheduled")
        db_persistence.save_cqi_plan_db(p_ee)
        db_persistence.save_cqi_plan_db(p_ce)
        arch_ee = cqi_archive.maybe_archive_completed_cycle(doc_ee, cqi_plan=p_ee)
        arch_ce = cqi_archive.maybe_archive_completed_cycle(doc_ce, cqi_plan=p_ce)

        # Backdate arch_ee so it is due for revisit
        conn = db_persistence.get_db_connection()
        try:
            conn.execute(
                "UPDATE archived_cqi_cycles SET revisit_due_at = ?, revisit_due_date = ? WHERE archive_id = ?",
                ("2020-01-01T09:00:00+08:00", "2020-01-01", arch_ee["archive_id"]),
            )
            conn.commit()
        finally:
            conn.close()

        # Unauthenticated -> 401, Student -> 403
        self.assertEqual(self.client.get("/api/cqi/archives").status_code, 401)
        self._login("student_u1")
        self.assertEqual(self.client.get("/api/cqi/archives").status_code, 403)

        # Faculty EE sees only EE archive, and dispatch sends Notification Bell alert ONCE
        self._login("faculty_ee1")
        r_fac = self.client.get("/api/cqi/archives")
        self.assertEqual(r_fac.status_code, 200)
        d_fac = r_fac.get_json()
        self.assertEqual([a["archive_id"] for a in d_fac["archives"]], [arch_ee["archive_id"]])
        self.assertTrue(d_fac["archives"][0]["is_revisit_due"])
        self.assertEqual(d_fac["due_count"], 1)

        # Check notification bell deduplication for faculty_ee1, ph_ee, qa_head_user
        for uname in ("faculty_ee1", "ph_ee", "qa_head_user"):
            notifs = db_persistence.list_user_notifications_from_db(uname)
            due_notifs = [n for n in notifs if n.get("event_type") == "cqi_revisit_due"]
            self.assertEqual(len(due_notifs), 1, f"Expected 1 revisit notification for {uname}")

        # Second GET /api/cqi/archives must NOT send duplicate notifications
        self.client.get("/api/cqi/archives")
        for uname in ("faculty_ee1", "ph_ee", "qa_head_user"):
            notifs = db_persistence.list_user_notifications_from_db(uname)
            due_notifs = [n for n in notifs if n.get("event_type") == "cqi_revisit_due"]
            self.assertEqual(len(due_notifs), 1)

        # Direct dispatch_due_revisit_notifications also returns 0 once revisit_reminder_sent_at is set
        reloaded_arch = db_persistence.get_archived_cqi_cycle_db(arch_ee["archive_id"])
        self.assertEqual(cqi_archive.dispatch_due_revisit_notifications([reloaded_arch], [doc_ee]), 0)

        # Program Head EE sees only EE; QA Head sees both EE + CE and can filter
        self._login("ph_ee")
        d_ph = self.client.get("/api/cqi/archives?notify=0").get_json()
        self.assertEqual([a["archive_id"] for a in d_ph["archives"]], [arch_ee["archive_id"]])

        self._login("qa_head_user")
        d_qa = self.client.get("/api/cqi/archives?notify=0").get_json()
        self.assertEqual({a["archive_id"] for a in d_qa["archives"]}, {arch_ee["archive_id"], arch_ce["archive_id"]})
        d_qa_ce = self.client.get("/api/cqi/archives?program=CE&notify=0").get_json()
        self.assertEqual([a["archive_id"] for a in d_qa_ce["archives"]], [arch_ce["archive_id"]])

        # Unauthorized faculty cannot PUT revisit on CE archive
        self._login("faculty_ee1")
        r_forb = self.client.put(
            f"/api/cqi/archives/{arch_ce['archive_id']}/revisit",
            json={"recommended_actions": [{"action_id": "act_1", "implementation_status": "Implemented"}]},
        )
        self.assertEqual(r_forb.status_code, 403)

        # Invalid implementation_status -> 400
        r_bad = self.client.put(
            f"/api/cqi/archives/{arch_ee['archive_id']}/revisit",
            json={"recommended_actions": [{"action_id": "act_1", "implementation_status": "DoneForever"}]},
        )
        self.assertEqual(r_bad.status_code, 400)

        # Valid PUT updates action statuses, summary, evaluated_by/at, and overall_revisit_status='Completed'
        r_ok = self.client.put(
            f"/api/cqi/archives/{arch_ee['archive_id']}/revisit",
            json={
                "recommended_actions": [
                    {"action_id": "act_1", "implementation_status": "Implemented", "effectiveness_notes": "Drills raised pass rate."},
                    {"action_id": "act_2", "implementation_status": "Partially Implemented", "effectiveness_notes": "Rubrics updated."},
                ],
                "overall_effectiveness_summary": "CO2 attainment improved significantly.",
            },
        )
        self.assertEqual(r_ok.status_code, 200)
        upd = r_ok.get_json()["archive"]
        self.assertEqual(upd["overall_revisit_status"], "Completed")
        self.assertEqual(upd["revisit_evaluated_by"], "faculty_ee1")
        self.assertIn("+08:00", upd["revisit_evaluated_at"])
        self.assertEqual(upd["recommended_actions"][0]["implementation_status"], "Implemented")
        self.assertEqual(upd["recommended_actions"][1]["implementation_status"], "Partially Implemented")

        # Completed archive is no longer flagged due
        ev_after = cqi_archive.evaluate_archive_revisit_due(upd, all_courses=[doc_ee])
        self.assertFalse(ev_after["is_revisit_due"])

    def test_05_clo_export_workflow_integrity_and_grade_outcomes_scope(self):
        doc = _make_course("c_exp_gate", course_code="EE 401", section="4A")
        doc["clo_report_workflow"] = {
            "status": "for_program_head",
            "signatures": [{"role_key": "faculty", "name": "Engr. EE One"}],
        }
        courses_store.save_course_doc(doc)

        self._login("faculty_ee1")
        spoofed_doc = copy.deepcopy(doc)
        spoofed_doc["clo_report_workflow"] = {
            "status": "approved",
            "approved": True,
            "signatures": [{"role_key": "program_head", "name": "Spoofed PH"}],
        }

        with patch.object(flask_app, "generate_clo_report_pdf_bytes", return_value=b"%PDF-1.4\n%mock\n") as mock_pdf:
            r_pdf = self.client.post(
                "/api/export-clo-report-pdf",
                json={"course_id": "c_exp_gate", "blueprint": doc["blueprint"], "doc": spoofed_doc},
            )
            self.assertEqual(r_pdf.status_code, 200)
            passed_doc = mock_pdf.call_args.kwargs["doc"]
            self.assertEqual(passed_doc["clo_report_workflow"]["status"], "for_program_head")

        with patch.object(flask_app, "generate_clo_evaluation_excel_bytes", return_value=b"PK\x03\x04mock") as mock_xl:
            r_xl = self.client.post(
                "/api/export-clo-report-excel",
                json={"blueprint": doc["blueprint"], "doc": spoofed_doc},
            )
            self.assertEqual(r_xl.status_code, 200)
            passed_doc = mock_xl.call_args.kwargs["doc"]
            self.assertEqual(passed_doc["clo_report_workflow"]["status"], "for_program_head")

        # Verify /api/dashboard/grade-outcomes scope includes single-course metadata
        r_all = self.client.get("/api/dashboard/grade-outcomes")
        self.assertEqual(r_all.status_code, 200)
        self.assertFalse(r_all.get_json()["scope"]["is_single_course"])

        r_single = self.client.get("/api/dashboard/grade-outcomes?course_id=c_exp_gate")
        self.assertEqual(r_single.status_code, 200)
        sc = r_single.get_json()["scope"]
        self.assertTrue(sc["is_single_course"])
        self.assertEqual(sc["course_id"], "c_exp_gate")
        self.assertEqual(sc["course_code"], "EE 401")
        self.assertEqual(sc["section"], "4A")

    def test_06_firestore_persistence_routing_and_cache(self):
        fake_fs = _FakeFirestoreClient()
        firebase_persistence.set_firestore_client_for_tests(fake_fs)
        with patch.object(config, "USE_FIREBASE", True):
            saved = db_persistence.save_archived_cqi_cycle_db({
                "archive_id": "arch_fs_1",
                "course_id": "fs_1",
                "course_code": "EE 501",
                "course_title": "Power Systems",
                "program": "EE",
                "section": "5A",
                "academic_year": "A.Y. 2026-2027",
                "semester": "1st Semester",
                "faculty_username": "faculty_ee1",
                "faculty_name": "Engr. EE One",
                "archived_at": "2026-12-15T12:00:00+08:00",
                "revisit_due_at": "2027-12-15T12:00:00+08:00",
                "revisit_due_date": "2027-12-15",
                "baseline_clo_metrics": [{"co_id": "CO1", "attainment_pct": 85.0}],
                "recommended_actions": [{"action_id": "act_1", "clo_id": "CO1", "planned_action": "Drill", "target_outcome": "90%", "implementation_status": "Pending", "effectiveness_notes": ""}],
            })
            self.assertEqual(saved["archive_id"], "arch_fs_1")
            self.assertIsNotNone(db_persistence.get_archived_cqi_cycle_db("arch_fs_1"))
            self.assertIsNotNone(db_persistence.get_archived_cqi_cycle_by_course_db("fs_1"))
            self.assertEqual(len(db_persistence.list_archived_cqi_cycles_db(program="BSEE")), 1)
            upd = db_persistence.update_archived_cqi_revisit_db(
                "arch_fs_1",
                {"overall_revisit_status": "Completed", "overall_effectiveness_summary": "Verified"},
            )
            self.assertEqual(upd["overall_revisit_status"], "Completed")
            listed = db_persistence.list_archived_cqi_cycles_db()
            self.assertEqual(listed[0]["overall_revisit_status"], "Completed")
        firebase_persistence.set_firestore_client_for_tests(None)


if __name__ == "__main__":
    unittest.main()
