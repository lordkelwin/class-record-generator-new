"""
Isolated tests for:
1. Constraint-Aware Plan of Study Solver Engine & API (`plan_of_study_engine`,
   `curriculum_advisor`, `/api/curriculum/plan-of-study*`, `/api/curriculum/advisor`).
2. Class Record Bundled Preview, Conditional Signature, Excel Date Gating,
   Return Flow, Atomic Finalization & CQI Archive (`class_record_workflow`,
   `excel_generator`, `app.py`) in both SQLite (`USE_FIREBASE = False`) and
   `_FakeFirestoreClient` (`USE_FIREBASE = True`) modes.
3. Frontend JS syntax & HTML contracts (`static/plan_of_study_manager.js`,
   `static/class_record_inspection_modal.js`, `templates/index.html`).

All tests run strictly against isolated `tempfile.TemporaryDirectory()` storage
or `_FakeFirestoreClient` with zero writes to live `data/` or Firestore.
"""

import copy
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import openpyxl

import academic_db
import auth
import class_record_workflow
import config
import courses_store
import cqi_archive
import curriculum_flowchart
import db_persistence
import firebase_persistence
import notification_service
import sample_syllabus
import student_store
import syllabus_workflow
import time_utils
import user_notifications


ROOT_DIR = Path(__file__).resolve().parent.parent
POS_JS_PATH = ROOT_DIR / "static" / "plan_of_study_manager.js"
CR_MODAL_JS_PATH = ROOT_DIR / "static" / "class_record_inspection_modal.js"
INDEX_HTML_PATH = ROOT_DIR / "templates" / "index.html"

_SIG_DATA = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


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
        self._subcollections = {}

    def collection(self, name):
        sub = self._subcollections.setdefault(name, {})
        return _FakeCollection(sub)

    def get(self):
        return _FakeSnap(self.id, self._store.get(self.id), ref=self)

    def set(self, data):
        self._store[self.id] = json.loads(json.dumps(data))

    def update(self, data):
        cur = self._store.setdefault(self.id, {})
        for k, v in data.items():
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


def _pos_engine():
    import plan_of_study_engine
    return plan_of_study_engine


def _codes_in_term_keys(graph, term_keys):
    key_set = set(term_keys)
    return [
        c["code"]
        for c in (graph.get("flowchart", {}).get("courses") or [])
        if c.get("term_key") in key_set
    ]


def _all_bsee_codes(graph):
    return [c["code"] for c in (graph.get("flowchart", {}).get("courses") or [])]


def _assert_pst_iso(testcase, val, label="timestamp"):
    testcase.assertTrue(bool(val), f"Expected non-empty {label}")
    testcase.assertIn("+08:00", str(val), f"Expected PST +08:00 offset in {label}: {val}")
    parsed = time_utils.parse_manila_dt(val)
    testcase.assertIsNotNone(parsed, f"Expected valid PST datetime for {label}: {val}")


def _make_approved_syllabus_course_doc(cid="c_cr_test", with_cqi_plan=False):
    bp = sample_syllabus.get_default_blueprint(include_sample_scores=True).to_dict()
    bp["metadata"]["program_code"] = "EE"
    bp["metadata"]["programs"] = ["EE"]
    bp["metadata"]["faculty_name"] = "Engr. Elwin Jay J. Tano"
    bp["metadata"]["faculty_rank"] = "Assistant Professor II"
    bp["metadata"]["program_head"] = "Engr. Claro"
    bp["metadata"]["dean_name"] = "Dr. Joie D. Cataytay"
    bp["metadata"]["semester_ay"] = "1st Semester, A.Y. 2026-2027"
    bp["metadata"]["authors"] = [
        {
            "username": "faculty_tano",
            "name": "Engr. Elwin Jay J. Tano",
            "email": "elwin.tano@usep.edu.ph",
            "role": "Lead Author",
        }
    ]
    now_pst = time_utils.now_iso()
    for st in bp.get("students") or []:
        st["assessment_acknowledgments"] = {
            "A1": {"acknowledged": True, "acknowledged_at": now_pst}
        }

    if with_cqi_plan:
        bp["cqi_plan"] = {
            "course_id": cid,
            "course_code": bp["metadata"]["course_code"],
            "course_title": bp["metadata"]["course_title"],
            "section": bp["metadata"]["section"],
            "program_code": "EE",
            "semester_ay": bp["metadata"]["semester_ay"],
            "key_strengths": "Strong performance in circuit analysis derivations.",
            "areas_for_improvement": "Transients and AC power calculations need guided drills.",
            "action_plan": "1. Conduct remedial problem-solving workshops for CLO2.",
            "status": "approved",
            "reviewed_at": now_pst,
            "reviewed_by": "faculty_claro",
            "reviewed_by_name": "Engr. Claro",
            "date_of_evaluation": "2026-12-18",
        }

    content_hash = syllabus_workflow.compute_hash(bp)
    syl_wf = {
        "status": "approved",
        "status_label": syllabus_workflow.STATUS_LABELS.get("approved", "Approved"),
        "cycle": 1,
        "content_hash": content_hash,
        "submitted_hash": content_hash,
        "submitted_at": now_pst,
        "submitted_by": "faculty_tano",
        "signatures": [
            {"step": "program_head", "username": "faculty_claro", "decision": "approved", "signed_at": now_pst},
            {"step": "qa_head", "username": "qahead_ce", "decision": "approved", "signed_at": now_pst},
            {"step": "dean", "username": "dean_cataytay", "decision": "approved", "signed_at": now_pst},
        ],
        "history": [],
        "approved": True,
        "is_locked": True,
        "dean_approved": True,
        "dean_approved_at": now_pst,
        "dean_approved_by": "dean_cataytay",
        "is_pending": False,
        "resolved": True,
    }

    doc = {
        "id": cid,
        "course_id": cid,
        "owner": "faculty_tano",
        "authors": copy.deepcopy(bp["metadata"]["authors"]),
        "created_at": now_pst,
        "updated_at": now_pst,
        "course_code": bp["metadata"]["course_code"],
        "course_title": bp["metadata"]["course_title"],
        "section": bp["metadata"]["section"],
        "program_code": "EE",
        "semester_ay": bp["metadata"]["semester_ay"],
        "blueprint": bp,
        "workflow": syl_wf,
        "workflow_status": "approved",
        "class_record_workflow": class_record_workflow.default_class_record_workflow("faculty_tano"),
        "is_locked": True,
        "is_approved": True,
        "dean_approved": True,
        "is_pending": False,
        "resolved": True,
    }
    return doc


class _IsolatedHarnessMixin:
    def _init_isolated_env(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_data = self.tmpdir.name
        self.tmp_db = os.path.join(self.tmp_data, "test_catalog.db")
        self.tmp_students = os.path.join(self.tmp_data, "students.json")
        self.tmp_courses = os.path.join(self.tmp_data, "courses")
        self.tmp_exports = os.path.join(self.tmp_data, "exports")
        self.tmp_users = os.path.join(self.tmp_data, "users.json")
        self.tmp_deleted_users = os.path.join(self.tmp_data, "deleted_users.json")
        self.tmp_secret_key = os.path.join(self.tmp_data, "secret_key")
        self.tmp_notif_log = os.path.join(self.tmp_data, "sent_notifications.json")
        os.makedirs(self.tmp_courses, exist_ok=True)
        os.makedirs(self.tmp_exports, exist_ok=True)

        self.users_seed = {
            "faculty_tano": {
                "username": "faculty_tano",
                "full_name": "Engr. Elwin Jay J. Tano",
                "email": "elwin.tano@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["faculty"],
                "college": "College of Engineering",
                "program_codes": ["EE"],
                "has_signature": True,
                "signature_data": _SIG_DATA,
                "is_staff": False,
                "must_change_password": False,
                "can_access_faculty_tools": True,
            },
            "faculty_claro": {
                "username": "faculty_claro",
                "full_name": "Engr. Claro",
                "email": "claro@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["faculty", "program_head"],
                "college": "College of Engineering",
                "program_codes": ["EE"],
                "has_signature": True,
                "signature_data": _SIG_DATA,
                "is_staff": False,
                "must_change_password": False,
                "can_access_faculty_tools": True,
            },
            "qahead_ce": {
                "username": "qahead_ce",
                "full_name": "Engr. QA Head",
                "email": "qahead@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["faculty", "qa_head"],
                "college": "College of Engineering",
                "program_codes": ["*"],
                "has_signature": True,
                "signature_data": _SIG_DATA,
                "is_staff": False,
                "must_change_password": False,
                "can_access_faculty_tools": True,
            },
            "dean_cataytay": {
                "username": "dean_cataytay",
                "full_name": "Dr. Joie D. Cataytay",
                "email": "joie.cataytay@usep.edu.ph",
                "role": "dean",
                "workflow_roles": ["dean", "faculty"],
                "college": "College of Engineering",
                "program_codes": ["*"],
                "has_signature": True,
                "signature_data": _SIG_DATA,
                "is_staff": False,
                "must_change_password": False,
                "can_access_faculty_tools": True,
            },
            "outsider_faculty": {
                "username": "outsider_faculty",
                "full_name": "Outsider Faculty",
                "email": "outsider@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["faculty"],
                "college": "College of Arts and Sciences",
                "program_codes": ["BIO"],
                "has_signature": True,
                "signature_data": _SIG_DATA,
                "is_staff": False,
                "must_change_password": False,
                "can_access_faculty_tools": True,
            },
        }
        with open(self.tmp_users, "w", encoding="utf-8") as f:
            json.dump(self.users_seed, f)
        with open(self.tmp_students, "w", encoding="utf-8") as f:
            json.dump({}, f)

        self.orig_use_fb = config.USE_FIREBASE
        config.USE_FIREBASE = False
        firebase_persistence.set_firestore_client_for_tests(None)
        firebase_persistence.invalidate_all_caches()

        self.patchers = [
            patch.object(config, "DATA_DIR", self.tmp_data),
            patch.object(config, "DATABASE_PATH", self.tmp_db),
            patch.object(config, "STUDENTS_JSON_PATH", self.tmp_students),
            patch.object(config, "COURSES_DIR", self.tmp_courses),
            patch.object(config, "USERS_JSON_PATH", self.tmp_users),
            patch.object(academic_db, "DATA_DIR", self.tmp_data),
            patch.object(academic_db, "DB_PATH", self.tmp_db),
            patch.object(db_persistence, "DATA_DIR", self.tmp_data),
            patch.object(db_persistence, "DB_PATH", self.tmp_db),
            patch.object(db_persistence, "USERS_JSON_PATH", self.tmp_users),
            patch.object(db_persistence, "STUDENTS_JSON_PATH", self.tmp_students),
            patch.object(db_persistence, "COURSES_BASE_DIR", self.tmp_courses),
            patch.object(student_store, "DATA_DIR", self.tmp_data),
            patch.object(student_store, "STUDENTS_FILE", self.tmp_students),
            patch.object(student_store, "COURSES_BASE_DIR", self.tmp_courses),
            patch.object(courses_store, "DATA_DIR", self.tmp_data),
            patch.object(courses_store, "COURSES_BASE_DIR", self.tmp_courses),
            patch.object(auth, "DATA_DIR", self.tmp_data),
            patch.object(auth, "USERS_FILE", self.tmp_users),
            patch.object(auth, "DELETED_USERS_FILE", self.tmp_deleted_users),
            patch.object(auth, "SECRET_KEY_FILE", self.tmp_secret_key),
            patch.object(notification_service, "DATA_DIR", self.tmp_data),
            patch.object(notification_service, "NOTIFICATIONS_LOG_FILE", self.tmp_notif_log),
        ]
        for p in self.patchers:
            p.start()

        academic_db.init_academic_db(force_rebuild=True)
        db_persistence.init_db()
        db_persistence.save_users_dict_to_db(self.users_seed)

        import app as flask_app
        exp_patch = patch.object(flask_app, "EXPORTS_DIR", self.tmp_exports)
        exp_patch.start()
        self.patchers.append(exp_patch)

        self.app = flask_app.app
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def _cleanup_isolated_env(self):
        config.USE_FIREBASE = self.orig_use_fb
        firebase_persistence.set_firestore_client_for_tests(None)
        firebase_persistence.invalidate_all_caches()
        for p in reversed(self.patchers):
            p.stop()
        self.tmpdir.cleanup()

    def _auth_ctx(self, user):
        stack = ExitStack()
        stack.enter_context(patch("app.current_user", return_value=user))
        stack.enter_context(patch("auth.current_user", return_value=user))
        stack.enter_context(patch("auth.is_session_idle_expired", return_value=False))
        return stack


class TestPlanOfStudyAndClassRecordInspection(unittest.TestCase, _IsolatedHarnessMixin):
    def setUp(self):
        self._init_isolated_env()

    def tearDown(self):
        self._cleanup_isolated_env()

    # ------------------------------------------------------------------
    # 1. Constraint-Aware Plan of Study Edge Cases & API
    # ------------------------------------------------------------------
    def test_01_pos_failed_prereq_chain_completes_within_6_years(self):
        """Failing EE 211 schedules retake first, delays downstream blocked chain strictly after retake, and completes <= 6 yrs."""
        pos = _pos_engine()
        graph = curriculum_flowchart.build_curriculum_graph("BSEE")
        completed_y1 = _codes_in_term_keys(graph, ["Y1S1", "Y1S2", "Y1Mid"])

        plan = pos.generate_plan_of_study(
            program_code="BSEE",
            completed_courses=completed_y1,
            failed_courses=["EE 211"],
            starting_year=2,
            starting_semester="1st Semester",
            allow_midyear=True,
            allow_off_cycle_petition=True,
            include_ai_summary=False,
        )

        self.assertTrue(plan.get("within_residency_limit"), f"Expected <=6yr completion, got: {plan.get('residency_warning')}")
        rules = plan.get("rule_verification") or []
        self.assertEqual(len(rules), 5, f"Expected 5 rule_verification entries, got: {rules}")
        for r in rules:
            self.assertTrue(r.get("passed"), f"Expected rule {r.get('id')} to pass: {r}")

        # Locate term index of EE 211 retake and downstream blocked courses
        course_term_idx = {}
        for idx, term in enumerate(plan.get("terms") or []):
            for c in term.get("courses") or []:
                course_term_idx[c["code"]] = idx

        self.assertIn("EE 211", course_term_idx, "Failed EE 211 must be scheduled for retake")
        retake_idx = course_term_idx["EE 211"]
        self.assertEqual(retake_idx, 0, "Failed EE 211 retake should be scheduled in the first available term")

        for downstream_code in ("AEE 221", "EE 221", "EE 313", "EE 323", "EE 411", "EE 400*"):
            self.assertIn(downstream_code, course_term_idx, f"Missing downstream course {downstream_code}")
            self.assertGreater(
                course_term_idx[downstream_code],
                retake_idx,
                f"Downstream course {downstream_code} (term {course_term_idx[downstream_code]}) must follow EE 211 retake (term {retake_idx})",
            )

        hl = plan.get("highlight_action") or {}
        self.assertIn("EE 211", hl.get("failed") or [])
        self.assertTrue(hl.get("blocked"), f"Expected highlight_action.blocked to be populated, got: {hl}")
        for expected_blocked in ("AEE 221", "EE 313", "EE 400*"):
            self.assertIn(expected_blocked, hl.get("blocked") or [])

    def test_02_pos_exceeds_6_year_residency_flagged_with_bottleneck(self):
        """Infeasible 6-year prerequisite chain sets within_residency_limit=False, warning, fails residency_6yr, and identifies bottleneck_chain."""
        pos = _pos_engine()
        graph = curriculum_flowchart.build_curriculum_graph("BSEE")
        completed_y1s1 = _codes_in_term_keys(graph, ["Y1S1"])

        plan = pos.generate_plan_of_study(
            program_code="BSEE",
            completed_courses=completed_y1s1,
            failed_courses=["Math 121"],
            starting_year=5,
            starting_semester="1st Semester",
            elapsed_years=4.5,
            allow_midyear=True,
            allow_off_cycle_petition=True,
            max_residency_years=6,
            include_ai_summary=False,
        )

        self.assertFalse(plan.get("within_residency_limit"))
        self.assertIn("Exceeds 6-Year Residency Limit", str(plan.get("residency_warning") or ""))

        rules = {r.get("id"): r for r in (plan.get("rule_verification") or [])}
        self.assertIn("residency_6yr", rules, f"Expected residency_6yr rule check in {rules.keys()}")
        self.assertFalse(rules["residency_6yr"].get("passed"))

        chain = plan.get("bottleneck_chain") or []
        self.assertGreaterEqual(len(chain), 3, f"Expected multi-tier bottleneck_chain, got: {chain}")
        chain_codes = [item.get("code") for item in chain]
        self.assertIn("Math 121", chain_codes)
        self.assertIn("EE 211", chain_codes)
        self.assertIn("EE 400*", chain_codes)

    def test_03_pos_off_semester_capped_at_6_units_and_petition_tagged(self):
        """Every Midyear/off-semester term has total_units <= 6.0 and off-cycle/petition courses carry petition offering notes."""
        pos = _pos_engine()
        graph = curriculum_flowchart.build_curriculum_graph("BSEE")
        completed_y1 = _codes_in_term_keys(graph, ["Y1S1", "Y1S2", "Y1Mid"])

        plan = pos.generate_plan_of_study(
            program_code="BSEE",
            completed_courses=completed_y1,
            failed_courses=["EE 211"],
            starting_year=2,
            starting_semester="2nd Semester",
            allow_midyear=True,
            allow_off_cycle_petition=True,
            off_semester_unit_cap=6.0,
            include_ai_summary=False,
        )

        terms = plan.get("terms") or []
        midyear_terms = [t for t in terms if "midyear" in str(t.get("semester") or "").lower()]
        self.assertGreaterEqual(len(midyear_terms), 1, "Expected at least one Midyear Term in plan")

        for mt in midyear_terms:
            self.assertLessEqual(
                float(mt.get("total_units") or 0.0),
                6.0,
                f"Off-semester term {mt.get('label')} exceeded 6.0 units: {mt.get('total_units')}",
            )

        petition_courses = [
            c
            for t in terms
            for c in (t.get("courses") or [])
            if c.get("assumes_petition")
        ]
        self.assertGreaterEqual(len(petition_courses), 1, "Expected petition-tagged off-cycle/off-semester courses")
        for pc in petition_courses:
            self.assertIn("petition", str(pc.get("offering_note") or "").lower())

        rules = {r.get("id"): r for r in (plan.get("rule_verification") or [])}
        self.assertTrue(any(r.get("passed") for k, r in rules.items() if "off" in str(k).lower() or "6" in str(r.get("label", ""))))

    def test_04_pos_year_level_standing_and_term_progression(self):
        """Initial year_level & Regular vs Irregular standing match curriculum thresholds and progress term-by-term."""
        pos = _pos_engine()
        graph = curriculum_flowchart.build_curriculum_graph("BSEE")
        thresholds = graph["flowchart"]["stats"]["year_unit_thresholds"]

        y1_all = _codes_in_term_keys(graph, ["Y1S1", "Y1S2", "Y1Mid"])
        st_reg = pos.evaluate_standing(y1_all, [], 2, "1st Semester", graph, thresholds)
        self.assertEqual(st_reg.get("year_level_num"), 2)
        self.assertEqual(st_reg.get("standing"), "Regular")
        self.assertAlmostEqual(float(st_reg.get("earned_units") or 0.0), float(thresholds["2nd_year_min_units"]), places=1)

        y1_missing_math121 = [c for c in y1_all if c != "Math 121"]
        st_irreg = pos.evaluate_standing(y1_missing_math121, ["Math 121"], 2, "1st Semester", graph, thresholds)
        self.assertEqual(st_irreg.get("year_level_num"), 1)
        self.assertEqual(st_irreg.get("standing"), "Irregular")

        full_plan = pos.generate_plan_of_study(
            program_code="BSEE",
            completed_courses=[],
            failed_courses=[],
            starting_year=1,
            starting_semester="1st Semester",
            allow_midyear=True,
            include_ai_summary=False,
        )
        terms = full_plan.get("terms") or []
        self.assertGreaterEqual(len(terms), 8)

        prev_after = -1.0
        seen_years = set()
        for t in terms:
            self.assertIn("year_level_num", t)
            self.assertIn("year_level_label", t)
            self.assertIn(t.get("standing"), ("Regular", "Irregular"))
            before_u = float(t.get("earned_units_before") or 0.0)
            after_u = float(t.get("earned_units_after") or 0.0)
            term_u = float(t.get("total_units") or 0.0)
            self.assertGreaterEqual(before_u, prev_after - 0.01)
            self.assertAlmostEqual(after_u, before_u + term_u, places=1)
            prev_after = after_u
            seen_years.add(int(t["year_level_num"]))

        self.assertEqual(seen_years, {1, 2, 3, 4}, f"Expected year_level_num progression 1..4, got: {seen_years}")

    def test_05_pos_overload_denied_non_final_allowed_only_final_semester(self):
        """Non-final regular terms never exceed regular_cap; final graduating term allows overload <= 29 with badge."""
        pos = _pos_engine()
        graph = curriculum_flowchart.build_curriculum_graph("BSEE")
        all_codes = _all_bsee_codes(graph)

        # Case A: Non-final term (Year 4 Sem 1) where EE 400* is blocked by EE 411 and >29u remain -> ZERO non-final overloads
        not_taken_multi = {"BES 114", "EGE 313", "ECE 222"} | set(_codes_in_term_keys(graph, ["Y4S1", "Y4S2"]))
        completed_multi = [c for c in all_codes if c not in not_taken_multi]
        plan_multi = pos.generate_plan_of_study(
            program_code="BSEE",
            completed_courses=completed_multi,
            failed_courses=[],
            starting_year=4,
            starting_semester="1st Semester",
            allow_midyear=False,
            include_ai_summary=False,
        )
        terms_multi = plan_multi.get("terms") or []
        self.assertGreaterEqual(len(terms_multi), 2)
        for t in terms_multi[:-1]:
            reg_cap = float(t.get("regular_cap_units") or 23.0)
            self.assertFalse(bool(t.get("overload_applied")), f"Non-final term {t.get('label')} must not allow overload")
            self.assertLessEqual(float(t.get("total_units") or 0.0), reg_cap + 0.01)

        # Case B: Near-graduating single final term (28.0 units <= 29.0, all prerequisites satisfied, > Y4S2 cap of 8.0, all on-cycle 2nd Sem so Rule 2 <=6u off-cycle holds)
        final_remaining = {"EE 400*", "EE 421", "EE EL3", "EE EL4", "BES 107", "BES 109", "BES 110", "GE 218", "EGE 311", "EE EL1", "AEE 222"}
        completed_near_grad = [c for c in all_codes if c not in final_remaining]
        plan_final = pos.generate_plan_of_study(
            program_code="BSEE",
            completed_courses=completed_near_grad,
            failed_courses=[],
            starting_year=4,
            starting_semester="2nd Semester",
            allow_midyear=False,
            include_ai_summary=False,
        )
        terms_final = plan_final.get("terms") or []
        self.assertEqual(len(terms_final), 1, f"Expected single final graduating term, got {len(terms_final)} terms")
        ft = terms_final[0]
        self.assertTrue(ft.get("is_final_semester"))
        self.assertTrue(ft.get("overload_applied"))
        self.assertEqual(ft.get("overload_badge"), "Final Semester Overload Allowed")
        self.assertLessEqual(float(ft.get("total_units") or 0.0), 29.0)
        self.assertGreater(float(ft.get("total_units") or 0.0), float(ft.get("regular_cap_units") or 8.0))

    def test_06_pos_dynamic_regular_caps_across_programs_and_api(self):
        """Prescribed unit caps are computed dynamically per program (BSEE vs BSCE) and Plan of Study + Advisor APIs respond cleanly."""
        pos = _pos_engine()
        g_bsee = curriculum_flowchart.build_curriculum_graph("BSEE")
        g_bsce = curriculum_flowchart.build_curriculum_graph("BSCE")

        caps_bsee = pos.compute_prescribed_unit_caps(g_bsee)
        caps_bsce = pos.compute_prescribed_unit_caps(g_bsce)
        self.assertNotEqual(caps_bsee, caps_bsce, "BSEE and BSCE prescribed unit caps must come dynamically from each curriculum")
        self.assertAlmostEqual(float(caps_bsee[(1, "1st Semester")]), 25.0, places=1)
        self.assertAlmostEqual(float(caps_bsee[(2, "1st Semester")]), 23.0, places=1)
        self.assertAlmostEqual(float(caps_bsee[(4, "2nd Semester")]), 8.0, places=1)

        faculty = self.users_seed["faculty_tano"]
        with self._auth_ctx(faculty):
            res_opt_ee = self.client.get("/api/curriculum/plan-of-study/options?program=BSEE")
            self.assertEqual(res_opt_ee.status_code, 200, res_opt_ee.get_json())
            opt_ee = res_opt_ee.get_json()
            self.assertEqual(opt_ee.get("program_code"), "BSEE")
            self.assertIn("year_unit_thresholds", opt_ee)
            self.assertIn("prescribed_unit_caps", opt_ee)

            res_opt_ce = self.client.get("/api/curriculum/plan-of-study/options?program=BSCE")
            self.assertEqual(res_opt_ce.status_code, 200, res_opt_ce.get_json())
            opt_ce = res_opt_ce.get_json()
            self.assertEqual(opt_ce.get("program_code"), "BSCE")
            self.assertNotEqual(opt_ee.get("prescribed_unit_caps"), opt_ce.get("prescribed_unit_caps"))

            completed_y1 = _codes_in_term_keys(g_bsee, ["Y1S1", "Y1S2", "Y1Mid"])
            res_gen = self.client.post(
                "/api/curriculum/plan-of-study",
                json={
                    "program_code": "BSEE",
                    "completed_courses": completed_y1,
                    "failed_courses": ["EE 211"],
                    "starting_year": 2,
                    "starting_semester": "1st Semester",
                },
            )
            self.assertEqual(res_gen.status_code, 200, res_gen.get_json())
            gen_data = res_gen.get_json()
            self.assertIn("terms", gen_data)
            self.assertIn("rule_verification", gen_data)
            self.assertIn("EE 211", (gen_data.get("highlight_action") or {}).get("failed") or [])

            res_adv = self.client.post(
                "/api/curriculum/advisor",
                json={"query": "Generate my plan of study if I failed EE 211", "program": "BSEE"},
            )
            self.assertEqual(res_adv.status_code, 200, res_adv.get_json())
            adv_data = res_adv.get_json()
            self.assertTrue(adv_data.get("success"))
            self.assertIn("plan_of_study", adv_data)
            self.assertTrue(bool(adv_data.get("advice_markdown")))
            adv_hl = adv_data.get("highlight_action") or {}
            self.assertIn("EE 211", adv_hl.get("retake") or [])
            self.assertTrue(bool(adv_hl.get("blocked")))

    # ------------------------------------------------------------------
    # 2. Class Record Bundled Preview, Conditional Signature & Approval Workflow
    # ------------------------------------------------------------------
    def test_07_cr_submit_locks_notifies_and_blocks_direct_signing(self):
        """Submitting Class Record sets In Review lock + PST timestamp, notifies Program Head, and blocks blind approve (400)."""
        cid = "c_cr_submit_lock"
        doc = _make_approved_syllabus_course_doc(cid=cid)
        courses_store.save_course_doc(doc)

        faculty = self.users_seed["faculty_tano"]
        ph = self.users_seed["faculty_claro"]

        with self._auth_ctx(faculty):
            res_sub = self.client.post(
                f"/api/courses/{cid}/class-record/submit",
                json={"notes": "Ready for Program Head inspection", "signature_data": _SIG_DATA},
            )
        self.assertEqual(res_sub.status_code, 200, res_sub.get_json())
        sub_json = res_sub.get_json()
        cr_wf = sub_json["class_record_workflow"]
        self.assertEqual(cr_wf["status"], "for_program_head")
        self.assertTrue(cr_wf["is_locked"])
        _assert_pst_iso(self, cr_wf.get("submitted_at"), "submitted_at")

        # Verify score edits cannot mutate locked Class Record
        orig_score = doc["blueprint"]["students"][0]["scores"]["A1"]
        tampered_bp = copy.deepcopy(doc["blueprint"])
        tampered_bp["students"][0]["scores"]["A1"] = 999
        with self._auth_ctx(faculty):
            self.client.put(f"/api/courses/{cid}", json={"blueprint": tampered_bp})
        reloaded = courses_store.find_course(cid)
        self.assertEqual(reloaded["blueprint"]["students"][0]["scores"]["A1"], orig_score)

        # Notification Bell alert delivered to Program Head
        with self._auth_ctx(ph):
            res_notif = self.client.get("/api/notifications")
        self.assertEqual(res_notif.status_code, 200)
        notifs = res_notif.get_json().get("notifications") or []
        self.assertTrue(
            any(n.get("course_id") == cid and "class_record" in str(n.get("event_type") or "") for n in notifs),
            f"Expected class_record notification for Program Head, got: {notifs}",
        )

        # Blind signing without inspection_confirmed=True must be rejected (400)
        with self._auth_ctx(ph):
            res_blind = self.client.post(
                f"/api/courses/{cid}/class-record/sign",
                json={"decision": "approve", "remarks": "Blind sign", "signature_data": _SIG_DATA},
            )
        self.assertEqual(res_blind.status_code, 400, f"Expected 400 on blind sign, got: {res_blind.get_json()}")
        self.assertIn("inspect", str((res_blind.get_json() or {}).get("error") or "").lower())
        still_pending = courses_store.find_course(cid)
        self.assertEqual(still_pending["class_record_workflow"]["status"], "for_program_head")

    def test_08_cr_inspection_packet_bundles_all_5_reports_and_blank_pending_sigs(self):
        """GET /class-record/inspection bundles all 5 reports (even with empty/partial evidence) and keeps pending signatures blank."""
        cid = "c_cr_inspect_pkt"
        doc = _make_approved_syllabus_course_doc(cid=cid, with_cqi_plan=False)
        courses_store.save_course_doc(doc)

        faculty = self.users_seed["faculty_tano"]
        ph = self.users_seed["faculty_claro"]
        outsider = self.users_seed["outsider_faculty"]

        with self._auth_ctx(faculty):
            res_sub = self.client.post(f"/api/courses/{cid}/class-record/submit", json={"signature_data": _SIG_DATA})
            self.assertEqual(res_sub.status_code, 200)

        # Unauthenticated -> 401; Outsider -> 403
        res_unauth = self.client.get(f"/api/courses/{cid}/class-record/inspection")
        self.assertEqual(res_unauth.status_code, 401)
        with self._auth_ctx(outsider):
            res_403 = self.client.get(f"/api/courses/{cid}/class-record/inspection")
        self.assertEqual(res_403.status_code, 403)

        with self._auth_ctx(ph):
            res_pkt = self.client.get(f"/api/courses/{cid}/class-record/inspection")
        self.assertEqual(res_pkt.status_code, 200, res_pkt.get_json())
        pkt = res_pkt.get_json()

        # 1. Consolidated Class Record
        cr = pkt.get("class_record") or {}
        self.assertIn("grade_outcomes_summary", cr)
        self.assertIn("transmuted_breakdown", cr)
        students = cr.get("students") or []
        self.assertGreaterEqual(len(students), 1)
        self.assertIn("afg_rounded", students[0])
        self.assertIn("transmuted_grade", students[0])

        # 2. CLO Report
        clo = pkt.get("clo_report") or {}
        self.assertIn("clo_metrics", clo)
        self.assertFalse(bool(clo.get("program_head_approved")))

        # 3. CDIO & IGA Report
        self.assertTrue(bool(pkt.get("cdio_iga_report")))

        # 4. CQI Plan (absent -> non-blocking pending status)
        cqi = pkt.get("cqi_plan") or {}
        self.assertFalse(bool(cqi.get("is_prepared")))
        self.assertIn("Pending", str(cqi.get("status_label") or ""))

        # 5. Supporting Evidence (attendance + assessment_uploads present even when empty)
        ev = pkt.get("supporting_evidence") or {}
        self.assertIn("attendance", ev)
        self.assertIn("assessment_uploads", ev)

        # Pending approving body signature slots must remain blank & unsigned
        slots = pkt.get("signatory_slots") or []
        pending_slots = [s for s in slots if s.get("role_key") in ("program_head", "associate_dean", "qa_head", "dean")]
        self.assertGreaterEqual(len(pending_slots), 3)
        for slot in pending_slots:
            self.assertFalse(bool(slot.get("signed")), f"Pending slot {slot.get('role_key')} should not be signed")
            self.assertEqual(slot.get("signature_data") or "", "", f"Pending slot {slot.get('role_key')} must have blank signature_data")

    def _find_cr_signatory_date_cells(self, ws):
        sub_row = None
        for r in range(1, ws.max_row + 1):
            if ws.cell(row=r, column=1).value == "SUBMITTED BY:":
                sub_row = r
                break
        self.assertIsNotNone(sub_row, "SUBMITTED BY: row not found in Class Record worksheet")
        sup_title = str(ws.cell(row=sub_row + 1, column=12).value or "").strip()
        sup_date = ws.cell(row=sub_row, column=18).value
        return sup_title, sup_date

    def test_09_cr_excel_export_gates_approval_dates_until_signed(self):
        """Excel export renders single immediate superior (Program Head for Ordinary Faculty, omitting Dean), gates date blank until signed, then populates PST date."""
        cid = "c_cr_excel_dates"
        doc = _make_approved_syllabus_course_doc(cid=cid)
        courses_store.save_course_doc(doc)

        faculty = self.users_seed["faculty_tano"]
        ph = self.users_seed["faculty_claro"]
        qa = self.users_seed["qahead_ce"]
        dean = self.users_seed["dean_cataytay"]

        with self._auth_ctx(faculty):
            self.assertEqual(
                self.client.post(f"/api/courses/{cid}/class-record/submit", json={"signature_data": _SIG_DATA}).status_code,
                200,
            )
            res_unapp = self.client.post(
                "/api/export-excel",
                json={"course_id": cid, "blueprint": courses_store.find_course(cid)["blueprint"]},
            )
        self.assertEqual(res_unapp.status_code, 200)
        wb_unapp = openpyxl.load_workbook(io.BytesIO(res_unapp.data), data_only=False)
        ws_unapp = wb_unapp["EE 211_EE 2A"]
        sup_title_unapp, ph_date_unapp = self._find_cr_signatory_date_cells(ws_unapp)
        self.assertEqual(sup_title_unapp, "Program Head")
        self.assertIn(ph_date_unapp, ("", None), f"Unapproved PH date must be blank, got: {ph_date_unapp!r}")
        self.assertNotEqual(ph_date_unapp, "=TODAY()")
        # Ordinary Faculty export must completely omit Dean / Associate Dean / APPROVED BY
        sheet_all_text = "\n".join(
            str(ws_unapp.cell(r, c).value or "")
            for r in range(1, ws_unapp.max_row + 1)
            for c in range(1, ws_unapp.max_column + 1)
        )
        self.assertNotIn("Dean, College of Engineering", sheet_all_text)
        self.assertNotIn("Associate Dean", sheet_all_text)
        self.assertNotIn("APPROVED BY:", sheet_all_text)

        # Complete full sign-off through Dean with inspection_confirmed=True
        for signer in (ph, qa, dean):
            with self._auth_ctx(signer):
                r_sign = self.client.post(
                    f"/api/courses/{cid}/class-record/sign",
                    json={
                        "decision": "approve",
                        "inspection_confirmed": True,
                        "inspected_at": time_utils.now_iso(),
                        "remarks": "Inspected and approved",
                        "signature_data": _SIG_DATA,
                    },
                )
                self.assertEqual(r_sign.status_code, 200, r_sign.get_json())

        final_doc = courses_store.find_course(cid)
        with self._auth_ctx(faculty):
            res_app = self.client.post(
                "/api/export-excel",
                json={"course_id": cid, "blueprint": final_doc["blueprint"]},
            )
        self.assertEqual(res_app.status_code, 200)
        wb_app = openpyxl.load_workbook(io.BytesIO(res_app.data), data_only=False)
        ws_app = wb_app["EE 211_EE 2A"]
        sup_title_app, ph_date_app = self._find_cr_signatory_date_cells(ws_app)
        self.assertEqual(sup_title_app, "Program Head")
        self.assertTrue(bool(ph_date_app) and ph_date_app != "=TODAY()", f"Expected PST PH approval date, got: {ph_date_app!r}")

    def test_10_cr_return_for_revision_unlocks_and_notifies_faculty(self):
        """Returning a submitted Class Record unlocks scores (status='returned', is_locked=False), records PST timestamp, and notifies faculty."""
        cid = "c_cr_return"
        doc = _make_approved_syllabus_course_doc(cid=cid)
        courses_store.save_course_doc(doc)

        faculty = self.users_seed["faculty_tano"]
        ph = self.users_seed["faculty_claro"]

        with self._auth_ctx(faculty):
            self.assertEqual(
                self.client.post(f"/api/courses/{cid}/class-record/submit", json={"signature_data": _SIG_DATA}).status_code,
                200,
            )

        with self._auth_ctx(ph):
            res_ret = self.client.post(
                f"/api/courses/{cid}/class-record/sign",
                json={"decision": "return", "remarks": "Verify midterm quiz A1 score for row 1."},
            )
        self.assertEqual(res_ret.status_code, 200, res_ret.get_json())
        ret_wf = res_ret.get_json()["class_record_workflow"]
        self.assertEqual(ret_wf["status"], "returned")
        self.assertFalse(bool(ret_wf["is_locked"]))
        _assert_pst_iso(self, (ret_wf.get("history") or [])[-1].get("at"), "return history timestamp")

        with self._auth_ctx(faculty):
            res_notif = self.client.get("/api/notifications")
            self.assertEqual(res_notif.status_code, 200)
            notifs = res_notif.get_json().get("notifications") or []
            self.assertTrue(
                any(n.get("course_id") == cid and "return" in str(n.get("event_type") or "").lower() for n in notifs),
                f"Expected return notification for faculty, got: {notifs}",
            )

            # Faculty can now edit scores again
            edited_bp = copy.deepcopy(courses_store.find_course(cid)["blueprint"])
            edited_bp["students"][0]["scores"]["A1"] = 88
            res_put = self.client.put(f"/api/courses/{cid}", json={"blueprint": edited_bp})
            self.assertEqual(res_put.status_code, 200)
        self.assertEqual(courses_store.find_course(cid)["blueprint"]["students"][0]["scores"]["A1"], 88)

    def _run_atomic_cr_approval_and_cqi_archive(self, cid, is_firebase=False, fake_fs=None):
        doc = _make_approved_syllabus_course_doc(cid=cid, with_cqi_plan=True)
        now_pst = time_utils.now_iso()
        doc["clo_report_workflow"] = {
            "status": "approved",
            "approved": True,
            "approved_at": now_pst,
            "approved_by": "faculty_claro",
            "approved_by_name": "Engr. Claro",
            "signatures": [],
            "history": [],
        }
        courses_store.save_course_doc(doc)
        db_persistence.save_cqi_plan_db(copy.deepcopy(doc["blueprint"]["cqi_plan"]))

        faculty = self.users_seed["faculty_tano"]
        ph = self.users_seed["faculty_claro"]
        qa = self.users_seed["qahead_ce"]
        dean = self.users_seed["dean_cataytay"]

        with self._auth_ctx(faculty):
            self.assertEqual(
                self.client.post(f"/api/courses/{cid}/class-record/submit", json={"signature_data": _SIG_DATA}).status_code,
                200,
            )

        for signer in (ph, qa):
            with self._auth_ctx(signer):
                r = self.client.post(
                    f"/api/courses/{cid}/class-record/sign",
                    json={
                        "decision": "approve",
                        "inspection_confirmed": True,
                        "inspected_at": time_utils.now_iso(),
                        "remarks": "Reviewed full packet and endorsed.",
                        "signature_data": _SIG_DATA,
                    },
                )
                self.assertEqual(r.status_code, 200, r.get_json())

        # Before Dean final sign, course appears in Dean's pending_cr_action_for_me
        with self._auth_ctx(dean):
            req_before = self.client.get("/api/workflow/requests")
            self.assertEqual(req_before.status_code, 200)
            before_ids = [c["id"] for c in (req_before.get_json().get("pending_cr_action_for_me") or [])]
            self.assertIn(cid, before_ids)

            inspected_ts = time_utils.now_iso()
            res_dean = self.client.post(
                f"/api/courses/{cid}/class-record/sign",
                json={
                    "decision": "approve",
                    "inspection_confirmed": True,
                    "inspected_at": inspected_ts,
                    "remarks": "Final Dean inspection complete and approved.",
                    "signature_data": _SIG_DATA,
                },
            )
        self.assertEqual(res_dean.status_code, 200, res_dean.get_json())
        dean_wf = res_dean.get_json()["class_record_workflow"]
        self.assertEqual(dean_wf["status"], "finalized")
        self.assertTrue(dean_wf["is_finalized"])
        self.assertTrue(dean_wf["is_locked"])
        self.assertTrue(dean_wf["resolved"])
        _assert_pst_iso(self, dean_wf.get("finalized_at"), "finalized_at")

        # Removed from pending_cr_action_for_me
        with self._auth_ctx(dean):
            req_after = self.client.get("/api/workflow/requests")
            self.assertEqual(req_after.status_code, 200)
            after_ids = [c["id"] for c in (req_after.get_json().get("pending_cr_action_for_me") or [])]
            self.assertNotIn(cid, after_ids)

        if is_firebase and fake_fs is not None:
            fb_doc = fake_fs.collection("courses").document(cid).get().to_dict()
            self.assertEqual((fb_doc.get("class_record_workflow") or {}).get("status"), "finalized")
            self.assertTrue((fb_doc.get("class_record_workflow") or {}).get("resolved"))

        # Faculty receives Notification Bell alert upon Dean finalization
        with self._auth_ctx(faculty):
            res_notif = self.client.get("/api/notifications")
            self.assertEqual(res_notif.status_code, 200)
            notifs = res_notif.get_json().get("notifications") or []
            self.assertTrue(
                any(n.get("course_id") == cid and "class_record" in str(n.get("event_type") or "").lower() for n in notifs),
                f"Expected Class Record finalization notification for faculty, got: {notifs}",
            )

        # CQI Archive automatically created when CLO Report + CQI Plan are approved
        arch = db_persistence.get_archived_cqi_cycle_by_course_db(cid)
        self.assertIsNotNone(arch, "Expected CQI archive record arch_<cid> to be created on finalization")
        self.assertEqual(arch.get("archive_id"), f"arch_{cid}")

    def test_11_cr_atomic_approval_pst_queue_clear_and_cqi_archive_sqlite_and_firestore(self):
        """Full PH -> QA -> Dean approval clears pending queues, seals PST timestamps, and triggers CQI archive in SQLite & Firestore."""
        self._run_atomic_cr_approval_and_cqi_archive("c_cr_final_sql", is_firebase=False)

        fake_fs = _FakeFirestoreClient()
        config.USE_FIREBASE = True
        firebase_persistence.set_firestore_client_for_tests(fake_fs)
        firebase_persistence.invalidate_all_caches()
        db_persistence.save_users_dict_to_db(self.users_seed)
        self._run_atomic_cr_approval_and_cqi_archive("c_cr_final_fb", is_firebase=True, fake_fs=fake_fs)

    # ------------------------------------------------------------------
    # 3. Frontend JS Syntax & HTML Contracts
    # ------------------------------------------------------------------
    def test_12_frontend_js_syntax_and_template_contracts(self):
        """plan_of_study_manager.js, class_record_inspection_modal.js, and templates/index.html pass node --check and expose required contracts."""
        self.assertTrue(POS_JS_PATH.exists(), f"Missing {POS_JS_PATH}")
        self.assertTrue(CR_MODAL_JS_PATH.exists(), f"Missing {CR_MODAL_JS_PATH}")
        self.assertTrue(INDEX_HTML_PATH.exists(), f"Missing {INDEX_HTML_PATH}")

        pos_js = POS_JS_PATH.read_text(encoding="utf-8")
        cr_js = CR_MODAL_JS_PATH.read_text(encoding="utf-8")
        html = INDEX_HTML_PATH.read_text(encoding="utf-8")

        for token in (
            "PlanOfStudyManager",
            "Generate Plan of Study",
            "Exceeds 6-Year Residency Limit",
            "Final Semester Overload Allowed",
        ):
            self.assertIn(token, pos_js, f"plan_of_study_manager.js missing '{token}'")

        for token in (
            "ClassRecordInspectionModal",
            "I have inspected and reviewed the Class Record and accompanying reports",
            "/class-record/inspection",
            "/class-record/sign",
        ):
            self.assertIn(token, cr_js, f"class_record_inspection_modal.js missing '{token}'")

        for token in (
            "/static/plan_of_study_manager.js",
            "/static/class_record_inspection_modal.js",
            "PlanOfStudyManager",
            "ClassRecordInspectionModal",
        ):
            self.assertIn(token, html, f"templates/index.html missing '{token}'")

        combined_pos_ui = html + "\n" + pos_js
        combined_cr_ui = html + "\n" + cr_js
        self.assertIn("Generate Plan of Study", combined_pos_ui)
        self.assertIn("I have inspected and reviewed the Class Record and accompanying reports", combined_cr_ui)

        node_bin = shutil.which("node")
        if node_bin:
            for js_path in (POS_JS_PATH, CR_MODAL_JS_PATH):
                res = subprocess.run([node_bin, "--check", str(js_path)], capture_output=True, text=True, check=False)
                self.assertEqual(res.returncode, 0, f"node --check failed for {js_path.name}:\n{res.stderr}")

            scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
            self.assertGreaterEqual(len(scripts), 1)
            with tempfile.TemporaryDirectory() as tmpdir:
                for idx, block in enumerate(scripts):
                    cleaned = re.sub(r"\{\{.*?\}\}", "null", block)
                    cleaned = re.sub(r"\{%.*?%\}", "", cleaned)
                    js_file = os.path.join(tmpdir, f"inline_{idx}.js")
                    with open(js_file, "w", encoding="utf-8") as f:
                        f.write(cleaned)
                    res = subprocess.run([node_bin, "--check", js_file], capture_output=True, text=True, check=False)
                    self.assertEqual(
                        res.returncode,
                        0,
                        f"templates/index.html inline script {idx} failed node --check:\n{res.stderr}",
                    )


if __name__ == "__main__":
    unittest.main()
