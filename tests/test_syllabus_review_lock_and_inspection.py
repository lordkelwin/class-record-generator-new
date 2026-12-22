"""
Isolated tests for Syllabus In-Review Edit Lock (423), Change Detection &
Before/After Diff, Signatory Bypass Audit (PST +08:00), Return Flow,
Mandatory Inspection Modal API + Race-Condition Check (409), Atomic Dean
Approval & Lock, and Frontend Static Contracts.

All tests run strictly against isolated `tempfile.TemporaryDirectory()` storage
(`config.USE_FIREBASE = False`) or `_FakeFirestoreClient` (`config.USE_FIREBASE = True`)
with zero writes to live `data/` or Firestore.
"""

import copy
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import app as flask_app
import auth
import config
import courses_store
import db_persistence
import firebase_persistence
import notification_service
import student_store
import syllabus_workflow
import time_utils
import user_notifications


ROOT_DIR = Path(__file__).resolve().parent.parent
GUARD_JS_PATH = ROOT_DIR / "static" / "syllabus_review_guard.js"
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


def _make_students(count=5):
    out = []
    for i in range(1, count + 1):
        sid = f"2024-0030{i}"
        out.append({
            "student_id": sid,
            "last_name": f"Learner{i}",
            "first_name": f"Sample{i}",
            "name": f"Learner{i}, Sample{i}",
            "program_year": "BSEE 3A",
            "email": f"{sid}@usep.edu.ph",
            "scores": {},
        })
    return out


def _make_acks(count=5):
    out = []
    for i in range(1, count + 1):
        sid = f"2024-0030{i}"
        out.append({
            "student_id": sid,
            "student_name": f"Learner{i}, Sample{i}",
            "email": f"{sid}@usep.edu.ph",
            "signature_data": _SIG_DATA,
            "acknowledged_at": "2026-08-20T09:00:00+08:00",
            "comment": "Acknowledged",
        })
    return out


def _make_blueprint(course_code="EE 315", course_title="Power System Analysis", section="BSEE 3A"):
    return {
        "metadata": {
            "course_code": course_code,
            "course_title": course_title,
            "course_description": "Fundamentals of power system analysis and fault calculations.",
            "section": section,
            "sections": [section],
            "college": "College of Engineering",
            "program_code": "EE",
            "programs": ["EE"],
            "semester_ay": "1st Semester, A.Y. 2026-2027",
            "credit_units": "3.0 Units",
            "syllabus_assessment_activities": [
                {"code": "SA1", "activity": "Midterm Exam", "weight_pct": 50, "type": "summative"},
                {"code": "SA2", "activity": "Final Exam", "weight_pct": 50, "type": "summative"},
            ],
            "learning_plan_table": [
                {"week": "Week 1", "topic": "Orientation & Power Fundamentals", "hours": 3},
                {"week": "Week 2", "topic": "Per-Unit Representation", "hours": 3},
            ],
            "authors": [
                {
                    "username": "faculty_tano",
                    "name": "Engr. Elwin Jay J. Tano",
                    "email": "elwin.tano@usep.edu.ph",
                    "role": "Lead Author",
                }
            ],
        },
        "course_outcomes": [
            {"co_id": "CLO1", "description": "Analyze balanced three-phase power networks."},
            {"co_id": "CLO2", "description": "Compute symmetrical and unsymmetrical fault currents."},
        ],
        "rubrics": [
            {"id": "R1", "title": "Problem Solving Rubric", "criteria": [{"name": "Accuracy", "max_points": 10}]}
        ],
        "terms": [
            {"term": "Midterm", "weight": 50},
            {"term": "Finals", "weight": 50},
        ],
        "categories": [
            {"id": "cat_sa1", "name": "SA1", "weight": 50, "items": [{"id": "item_1", "name": "Exam 1", "max_score": 100}]}
        ],
        "students": _make_students(5),
        "removed_student_ids": [],
    }


def _make_course_doc(cid="c_sec_test", status="draft", with_acks=False):
    bp = _make_blueprint()
    acks = _make_acks(5) if with_acks else []
    content_hash = syllabus_workflow.compute_hash(bp)
    snapshot = copy.deepcopy(syllabus_workflow.syllabus_portion(bp))
    now_pst = time_utils.now_iso()

    committee_members = [
        {"username": "faculty_arenga", "name": "Engr. Delan Zoe H. Arenga", "role": "Review Committee Member"},
        {"username": "faculty_ravida", "name": "Engr. Kim P. Ravida", "role": "Review Committee Member"},
        {"username": "faculty_basan", "name": "Engr. Nikka Samantha A. Basan", "role": "Review Committee Chair"},
    ]

    sigs = []
    if status in ("for_program_head", "for_dean_approval", "approved"):
        sigs.extend([
            {"step": "committee_members", "username": "faculty_arenga", "decision": "approved", "signed_at": now_pst},
            {"step": "committee_members", "username": "faculty_ravida", "decision": "approved", "signed_at": now_pst},
            {"step": "committee_chair", "username": "faculty_basan", "decision": "approved", "signed_at": now_pst},
        ])
    if status in ("for_dean_approval", "approved"):
        sigs.extend([
            {"step": "program_head", "username": "faculty_claro", "decision": "approved", "signed_at": now_pst},
            {"step": "qa_head", "username": "qahead_ce", "decision": "approved", "signed_at": now_pst},
        ])
    if status == "approved":
        sigs.append({"step": "dean", "username": "dean_cataytay", "decision": "approved", "signed_at": now_pst})

    wf = {
        "status": status,
        "status_label": syllabus_workflow.STATUS_LABELS.get(status, status),
        "cycle": 1,
        "content_hash": content_hash,
        "submitted_hash": content_hash if status != "draft" else None,
        "submitted_snapshot": snapshot if status != "draft" else None,
        "submitted_at": now_pst if status != "draft" else None,
        "submitted_by": "faculty_tano" if status != "draft" else None,
        "submitted_by_name": "Engr. Elwin Jay J. Tano" if status != "draft" else None,
        "step_entered_at": now_pst if status not in ("draft", "approved") else None,
        "committee_members": committee_members if status != "draft" else [],
        "assigned_committee": "faculty_basan" if status != "draft" else None,
        "signatures": sigs,
        "checklist": {
            "responses": {"core_1": "FULLY"},
            "comments": {},
            "overall_recommendation": "Approved",
            "general_remarks": "",
            "committee_members": committee_members,
        },
        "history": [],
        "change_bypass_log": [],
        "student_acknowledgments": copy.deepcopy(acks),
        "approved": status == "approved",
        "is_locked": status not in ("draft", "returned"),
        "dean_approved": status == "approved",
        "dean_approved_at": now_pst if status == "approved" else None,
        "dean_approved_by": "dean_cataytay" if status == "approved" else None,
        "is_pending": status not in ("draft", "returned", "approved"),
        "resolved": status == "approved",
    }

    if status == "revision_for_dean":
        wf["revision_reason"] = "Update textbook edition"
        wf["revision_request"] = {
            "requested_by": "faculty_tano",
            "requested_by_name": "Engr. Elwin Jay J. Tano",
            "requested_at": now_pst,
            "reason": "Update textbook edition",
            "current_reviewer": "dean",
            "endorsements": [],
            "status": "pending",
        }

    doc = {
        "id": cid,
        "course_id": cid,
        "owner": "faculty_tano",
        "authors": copy.deepcopy(bp["metadata"]["authors"]),
        "created_at": now_pst,
        "updated_at": now_pst,
        "course_code": "EE 315",
        "course_title": "Power System Analysis",
        "section": "BSEE 3A",
        "semester_ay": "1st Semester, A.Y. 2026-2027",
        "blueprint": bp,
        "student_acknowledgments": copy.deepcopy(acks),
        "workflow": wf,
        "workflow_status": status,
        "is_locked": status not in ("draft", "returned"),
        "is_approved": status == "approved",
        "dean_approved": status == "approved",
        "is_pending": status not in ("draft", "returned", "approved"),
        "resolved": status == "approved",
    }
    return doc


class _IsolatedHarnessMixin:
    def _init_isolated_env(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_data = self.tmpdir.name
        self.tmp_db = os.path.join(self.tmp_data, "test_catalog.db")
        self.tmp_students = os.path.join(self.tmp_data, "students.json")
        self.tmp_courses = os.path.join(self.tmp_data, "courses")
        self.tmp_users = os.path.join(self.tmp_data, "users.json")
        self.tmp_deleted_users = os.path.join(self.tmp_data, "deleted_users.json")
        self.tmp_secret_key = os.path.join(self.tmp_data, "secret_key")
        self.tmp_notif_log = os.path.join(self.tmp_data, "sent_notifications.json")
        os.makedirs(self.tmp_courses, exist_ok=True)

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
            "faculty_arenga": {
                "username": "faculty_arenga",
                "full_name": "Engr. Delan Zoe H. Arenga",
                "email": "delan.arenga@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["faculty", "review_committee"],
                "college": "College of Engineering",
                "program_codes": ["EE"],
                "has_signature": True,
                "signature_data": _SIG_DATA,
                "is_staff": False,
                "must_change_password": False,
                "can_access_faculty_tools": True,
            },
            "faculty_ravida": {
                "username": "faculty_ravida",
                "full_name": "Engr. Kim P. Ravida",
                "email": "kim.ravida@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["faculty", "review_committee"],
                "college": "College of Engineering",
                "program_codes": ["EE"],
                "has_signature": True,
                "signature_data": _SIG_DATA,
                "is_staff": False,
                "must_change_password": False,
                "can_access_faculty_tools": True,
            },
            "faculty_basan": {
                "username": "faculty_basan",
                "full_name": "Engr. Nikka Samantha A. Basan",
                "email": "nikka.basan@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["faculty", "review_committee", "review_committee_chair"],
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
                "full_name": "QA Head",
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

        db_persistence.init_db()
        db_persistence.save_users_dict_to_db(self.users_seed)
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
        """Returns combined context managers patching app.current_user and auth.current_user."""
        from contextlib import ExitStack
        stack = ExitStack()
        stack.enter_context(patch("app.current_user", return_value=user))
        stack.enter_context(patch("auth.current_user", return_value=user))
        return stack

    def _simulate_out_of_band_db_edit(self, cid, mutate_fn):
        """Mutates stored course doc directly in DB (bypassing API guards) with bumped updated_at."""
        doc = db_persistence.load_course_from_db(cid)
        self.assertIsNotNone(doc, f"Course {cid} must exist in DB before out-of-band edit")
        mutate_fn(doc)
        bumped_ts = (time_utils.now_manila() + timedelta(seconds=10)).isoformat()
        doc["updated_at"] = bumped_ts
        db_persistence.save_course_to_db(doc)
        if config.USE_FIREBASE:
            firebase_persistence.invalidate_all_caches()
        return doc


class TestSyllabusReviewLockAndInspection(unittest.TestCase, _IsolatedHarnessMixin):
    def setUp(self):
        self._init_isolated_env()

    def tearDown(self):
        self._cleanup_isolated_env()

    # ------------------------------------------------------------------
    # 1. In-Review Edit Lock (423 Locked Backend Guard)
    # ------------------------------------------------------------------
    def test_01_in_review_statuses_block_put_and_delta_with_423_locked(self):
        """PUT and PATCH /delta modifying syllabus while In Review return 423 Locked and preserve stored syllabus."""
        in_review_statuses = [
            "for_committee_review",
            "for_program_head",
            "for_dean_approval",
            "revision_for_dean",
        ]
        faculty = self.users_seed["faculty_tano"]

        for status in in_review_statuses:
            cid = f"c_lock_{status}"
            doc = _make_course_doc(cid=cid, status=status, with_acks=(status == "for_dean_approval"))
            courses_store.save_course_doc(doc)
            orig_bp = copy.deepcopy(doc["blueprint"])
            orig_hash = syllabus_workflow.compute_hash(orig_bp)

            # A. PUT /api/courses/<cid> attempts on course_title, course_outcomes, rubrics, learning_plan_table
            bp_title = copy.deepcopy(orig_bp)
            bp_title["metadata"]["course_title"] = "Tampered Course Title"

            bp_clo = copy.deepcopy(orig_bp)
            bp_clo["course_outcomes"][0]["description"] = "Tampered CLO Description"

            bp_rubric = copy.deepcopy(orig_bp)
            bp_rubric["rubrics"] = [{"id": "R_TAMPER", "title": "Tampered Rubric"}]

            bp_plan = copy.deepcopy(orig_bp)
            bp_plan["metadata"]["learning_plan_table"] = [{"week": "Week 99", "topic": "Tampered Topic", "hours": 9}]

            put_cases = [
                ("course_title", {"blueprint": bp_title, "course_title": "Tampered Course Title"}),
                ("course_outcomes", {"blueprint": bp_clo}),
                ("rubrics", {"blueprint": bp_rubric}),
                ("learning_plan_table", {"blueprint": bp_plan}),
                ("top_level_course_title", {"course_title": "Tampered Top-Level Title"}),
            ]

            with self._auth_ctx(faculty):
                for label, payload in put_cases:
                    res = self.client.put(f"/api/courses/{cid}", json=payload)
                    self.assertEqual(
                        res.status_code,
                        423,
                        f"[{status}] PUT modifying {label} expected 423, got {res.status_code}: {res.get_json()}",
                    )
                    body = res.get_json() or {}
                    self.assertTrue(body.get("locked"), f"[{status}] PUT {label} response missing locked=True")
                    self.assertTrue(body.get("in_review"), f"[{status}] PUT {label} response missing in_review=True")

                # B. PATCH /api/courses/<cid>/delta touching syllabus keys/metadata
                delta_cases = [
                    ("delta_course_title", {"blueprint_patch": {"metadata": {"course_title": "Delta Tampered Title"}}}),
                    ("delta_course_outcomes", {"blueprint_patch": {"course_outcomes": [{"co_id": "CLO1", "description": "Delta CLO"}]}}),
                    ("delta_rubrics", {"blueprint_patch": {"rubrics": [{"id": "R_D", "title": "Delta Rubric"}]}}),
                    ("delta_learning_plan", {"blueprint_patch": {"metadata": {"learning_plan_table": [{"week": "Week 1", "topic": "Delta Plan"}]}}}),
                    ("delta_top_level_title", {"course_title": "Delta Top-Level Title"}),
                ]
                for label, delta_payload in delta_cases:
                    res = self.client.patch(f"/api/courses/{cid}/delta", json=delta_payload)
                    self.assertEqual(
                        res.status_code,
                        423,
                        f"[{status}] PATCH /delta {label} expected 423, got {res.status_code}: {res.get_json()}",
                    )
                    body = res.get_json() or {}
                    self.assertTrue(body.get("locked"))

            # Stored syllabus must remain completely intact
            after = courses_store.find_course(cid)
            self.assertEqual(after["blueprint"]["metadata"]["course_title"], "Power System Analysis")
            self.assertEqual(
                after["blueprint"]["course_outcomes"][0]["description"],
                "Analyze balanced three-phase power networks.",
            )
            self.assertEqual(after["blueprint"]["rubrics"], orig_bp["rubrics"])
            self.assertEqual(
                after["blueprint"]["metadata"]["learning_plan_table"],
                orig_bp["metadata"]["learning_plan_table"],
            )
            self.assertEqual(syllabus_workflow.compute_hash(after["blueprint"]), orig_hash)

    def test_02_non_syllabus_updates_allowed_during_student_ack_and_approved_enforce_locks(self):
        """Non-syllabus updates return 200 during for_student_acknowledgment, and approved courses keep syllabus locked."""
        faculty = self.users_seed["faculty_tano"]

        # 1. for_student_acknowledgment: updating students roster & section (non-syllabus) -> 200 OK
        cid_ack = "c_ack_non_syl"
        doc_ack = _make_course_doc(cid=cid_ack, status="for_student_acknowledgment", with_acks=False)
        courses_store.save_course_doc(doc_ack)
        orig_hash = syllabus_workflow.compute_hash(doc_ack["blueprint"])

        bp_roster_update = copy.deepcopy(doc_ack["blueprint"])
        bp_roster_update["metadata"]["section"] = "BSEE 3B"
        bp_roster_update["students"].append({
            "student_id": "2024-00399",
            "last_name": "Added",
            "first_name": "Student",
            "name": "Added, Student",
            "program_year": "BSEE 3B",
            "email": "2024-00399@usep.edu.ph",
            "scores": {},
        })

        with self._auth_ctx(faculty):
            res_ack = self.client.put(
                f"/api/courses/{cid_ack}",
                json={"blueprint": bp_roster_update, "section": "BSEE 3B", "is_roster_update": True},
            )
        self.assertEqual(res_ack.status_code, 200, f"Expected 200 for non-syllabus update: {res_ack.get_json()}")
        reloaded_ack = courses_store.find_course(cid_ack)
        self.assertEqual(len(reloaded_ack["blueprint"]["students"]), 6)
        self.assertEqual(reloaded_ack["blueprint"]["metadata"]["section"], "BSEE 3B")
        self.assertEqual(syllabus_workflow.compute_hash(reloaded_ack["blueprint"]), orig_hash)

        # 2. approved course: Class Record / CLO Report updates return 200 OK while syllabus stays locked via enforce_locks
        cid_app = "c_approved_cr_update"
        doc_app = _make_course_doc(cid=cid_app, status="approved", with_acks=True)
        courses_store.save_course_doc(doc_app)
        app_orig_hash = syllabus_workflow.compute_hash(doc_app["blueprint"])

        bp_cr_update = copy.deepcopy(doc_app["blueprint"])
        bp_cr_update["students"][0]["scores"] = {"item_1": 94}
        bp_cr_update["clo_report"] = {"general_remarks": "All CLOs attained.", "manual_general_remarks": True}
        # Also include a forged syllabus title to confirm enforce_locks keeps stored syllabus intact
        bp_cr_update["metadata"]["course_title"] = "FORGED AFTER APPROVAL"

        with self._auth_ctx(faculty):
            res_app = self.client.put(f"/api/courses/{cid_app}", json={"blueprint": bp_cr_update})
        self.assertEqual(res_app.status_code, 200)
        reloaded_app = courses_store.find_course(cid_app)
        self.assertEqual(reloaded_app["blueprint"]["students"][0]["scores"].get("item_1"), 94)
        self.assertEqual(reloaded_app["blueprint"]["clo_report"].get("general_remarks"), "All CLOs attained.")
        self.assertEqual(reloaded_app["blueprint"]["metadata"]["course_title"], "Power System Analysis")
        self.assertEqual(syllabus_workflow.compute_hash(reloaded_app["blueprint"]), app_orig_hash)

    # ------------------------------------------------------------------
    # 2. Change Detection, Before/After Diff, Bypass Audit (PST) & Return
    # ------------------------------------------------------------------
    def test_03_submit_snapshot_change_detection_diff_conflict_bypass_audit_and_approve(self):
        """Full submit -> out-of-band edit -> diff detection -> 409 conflict -> PST bypass audit -> notify -> approve."""
        cid = "c_diff_bypass_flow"
        doc = _make_course_doc(cid=cid, status="draft", with_acks=False)
        courses_store.save_course_doc(doc)

        faculty = self.users_seed["faculty_tano"]
        member1 = self.users_seed["faculty_arenga"]
        outsider = self.users_seed["outsider_faculty"]

        committee = [
            {"username": "faculty_arenga", "name": "Engr. Delan Zoe H. Arenga", "role": "Review Committee Member"},
            {"username": "faculty_ravida", "name": "Engr. Kim P. Ravida", "role": "Review Committee Member"},
            {"username": "faculty_basan", "name": "Engr. Nikka Samantha A. Basan", "role": "Review Committee Chair"},
        ]

        # 1. Submit syllabus via POST /api/courses/<cid>/workflow/submit
        with self._auth_ctx(faculty), patch("notification_service.notify_syllabus_submitted"):
            res_sub = self.client.post(
                f"/api/courses/{cid}/workflow/submit",
                json={"committee_members": committee, "submission_notes": "Initial review submission"},
            )
        self.assertEqual(res_sub.status_code, 200, f"Submit failed: {res_sub.get_json()}")

        persisted_after_sub = db_persistence.load_course_from_db(cid)
        wf_sub = persisted_after_sub["workflow"]
        orig_submitted_hash = wf_sub.get("submitted_hash")
        self.assertTrue(bool(orig_submitted_hash))
        self.assertEqual(orig_submitted_hash, syllabus_workflow.compute_hash(doc["blueprint"]))
        self.assertIsInstance(wf_sub.get("submitted_snapshot"), dict)
        self.assertEqual(
            wf_sub["submitted_snapshot"],
            syllabus_workflow.syllabus_portion(doc["blueprint"]),
        )
        self.assertIn("+08:00", str(wf_sub.get("submitted_at") or ""))
        self.assertIn("faculty_tano", str(wf_sub.get("submitted_by") or ""))

        # 2. Simulate out-of-band DB edit while In Review (course_title + course_outcomes[0])
        def _tamper_db(d):
            d["course_title"] = "Power System Analysis (Edited Out-of-Band)"
            d["blueprint"]["metadata"]["course_title"] = "Power System Analysis (Edited Out-of-Band)"
            d["blueprint"]["course_outcomes"][0]["description"] = "Analyze unbalanced power networks out-of-band."

        self._simulate_out_of_band_db_edit(cid, _tamper_db)
        new_hash = syllabus_workflow.compute_hash(db_persistence.load_course_from_db(cid)["blueprint"])
        self.assertNotEqual(new_hash, orig_submitted_hash)

        # 3. Verify GET /workflow, GET /workflow/requests, and GET /workflow/inspection report change_detected + diff
        with self._auth_ctx(member1):
            res_wf = self.client.get(f"/api/courses/{cid}/workflow")
            self.assertEqual(res_wf.status_code, 200)
            wf_json = res_wf.get_json()
            self.assertTrue(wf_json.get("change_detected"))
            self.assertGreaterEqual(len(wf_json.get("changes_diff") or []), 2)
            for item in wf_json["changes_diff"]:
                for req_k in ("section", "field", "before", "after"):
                    self.assertIn(req_k, item)

            res_reqs = self.client.get("/api/workflow/requests")
            self.assertEqual(res_reqs.status_code, 200)
            pending_map = {c["id"]: c for c in res_reqs.get_json()["pending_action_for_me"]}
            self.assertIn(cid, pending_map)
            self.assertTrue(pending_map[cid].get("change_detected"))
            self.assertGreaterEqual(pending_map[cid].get("diff_count", 0), 2)
            self.assertTrue(pending_map[cid]["workflow"].get("change_detected"))

            res_insp = self.client.get(f"/api/courses/{cid}/workflow/inspection")
            self.assertEqual(res_insp.status_code, 200)
            insp_json = res_insp.get_json()
            self.assertTrue(insp_json["change_info"]["change_detected"])
            self.assertGreaterEqual(len(insp_json["change_info"]["changes_diff"]), 2)

            # 4. Sign decision="approve" with NO bypass -> 409 Conflict with changes_diff
            res_conflict = self.client.post(
                f"/api/courses/{cid}/workflow/sign",
                json={
                    "decision": "approve",
                    "remarks": "Attempting approval without bypass",
                    "signature_data": _SIG_DATA,
                },
            )
            self.assertEqual(res_conflict.status_code, 409, f"Expected 409 Conflict: {res_conflict.get_json()}")
            conflict_json = res_conflict.get_json()
            self.assertTrue(conflict_json.get("conflict"))
            self.assertGreaterEqual(len(conflict_json.get("changes_diff") or []), 2)

        # Unauthorized signatory cannot bypass changes
        with self._auth_ctx(outsider):
            res_unauth_bypass = self.client.post(
                f"/api/courses/{cid}/workflow/bypass-changes",
                json={"remarks": "Unauthorized bypass"},
            )
            self.assertIn(res_unauth_bypass.status_code, (400, 403))

        # 5. Authorized signatory calls POST /api/courses/<cid>/workflow/bypass-changes
        with self._auth_ctx(member1):
            res_bypass = self.client.post(
                f"/api/courses/{cid}/workflow/bypass-changes",
                json={"remarks": "Verified title & CLO update with faculty"},
            )
        self.assertEqual(res_bypass.status_code, 200, f"Bypass failed: {res_bypass.get_json()}")
        bypass_json = res_bypass.get_json()
        self.assertTrue(bypass_json.get("success"))
        entry = bypass_json.get("bypass_entry") or {}
        self.assertEqual(entry.get("previous_hash"), orig_submitted_hash)
        self.assertEqual(entry.get("current_hash"), new_hash)
        self.assertEqual(entry.get("remarks"), "Verified title & CLO update with faculty")
        self.assertTrue(bool(entry.get("diff_summary")))
        self.assertIn("+08:00", str(entry.get("timestamp") or ""))

        # Verify persisted immutable bypass audit log & history + updated submitted_hash + cleared change_detected
        after_bypass = db_persistence.load_course_from_db(cid)
        wf_bypass = after_bypass["workflow"]
        self.assertEqual(wf_bypass.get("submitted_hash"), new_hash)
        self.assertEqual(len(wf_bypass.get("change_bypass_log") or []), 1)
        log_item = wf_bypass["change_bypass_log"][0]
        self.assertEqual(log_item.get("previous_hash"), orig_submitted_hash)
        self.assertEqual(log_item.get("current_hash"), new_hash)
        self.assertIn("+08:00", str(log_item.get("timestamp") or ""))
        bypass_hist = [h for h in (wf_bypass.get("history") or []) if h.get("action") == "bypass_changes"]
        self.assertEqual(len(bypass_hist), 1)
        self.assertIn("+08:00", str(bypass_hist[0].get("at") or ""))

        with self._auth_ctx(member1):
            res_wf_clean = self.client.get(f"/api/courses/{cid}/workflow")
            self.assertFalse(res_wf_clean.get_json().get("change_detected"))

        # Verify Notification Bell alert dispatched to faculty owner
        with self._auth_ctx(faculty):
            res_notifs = self.client.get("/api/notifications")
            self.assertEqual(res_notifs.status_code, 200)
            notif_list = res_notifs.get_json().get("notifications") or []
            self.assertTrue(
                any(
                    (n.get("course_id") == cid) and ("bypass" in (n.get("event_type") or "").lower() or "bypass" in (n.get("message") or "").lower() or "change" in (n.get("title") or "").lower())
                    for n in notif_list
                ),
                f"Expected bypass notification for faculty owner, got: {notif_list}",
            )

        # 6. Subsequent approval succeeds (200 OK)
        import syllabus_evaluation_form as _sef
        _full_resp = {it["id"]: "FULLY" for it in _sef.CORE_EVALUATION_STATEMENTS}
        _full_resp.update({it["id"]: "FULLY" for it in _sef.FRAMEWORK_INTEGRATION_AREAS})
        for _sec in _sef.ANNEX_A_SECTIONS:
            for _it in _sec.get("items", []):
                _full_resp[_it["id"]] = "YES"
        with self._auth_ctx(member1), patch("notification_service.notify_syllabus_decision"):
            res_eval = self.client.put(
                f"/api/courses/{cid}/evaluation-form",
                json={
                    "responses": _full_resp,
                    "overall_recommendation": "Approved",
                    "recommendations": "Approved after bypass.",
                },
            )
            self.assertEqual(res_eval.status_code, 200)
            res_sign_ok = self.client.post(
                f"/api/courses/{cid}/workflow/sign",
                json={
                    "decision": "approve",
                    "inspection_confirmed": True,
                    "remarks": "Reviewed and approved after bypassing change.",
                    "signature_data": _SIG_DATA,
                    "expected_hash": new_hash,
                },
            )
        self.assertEqual(res_sign_ok.status_code, 200, f"Approval after bypass failed: {res_sign_ok.get_json()}")
        self.assertTrue(res_sign_ok.get_json().get("success"))

    def test_04_return_for_revision_allowed_when_change_detected_releases_lock_and_notifies(self):
        """decision='return' with change_detected=True succeeds (200), releases edit lock, and notifies faculty."""
        cid = "c_return_with_diff"
        doc = _make_course_doc(cid=cid, status="for_program_head", with_acks=False)
        courses_store.save_course_doc(doc)

        self._simulate_out_of_band_db_edit(
            cid,
            lambda d: d["blueprint"]["metadata"].__setitem__("course_title", "Out-of-Band Modified Before Return"),
        )

        ph = self.users_seed["faculty_claro"]
        faculty = self.users_seed["faculty_tano"]

        with self._auth_ctx(ph), patch("notification_service.notify_syllabus_decision"):
            res_ret = self.client.post(
                f"/api/courses/{cid}/workflow/sign",
                json={"decision": "return", "remarks": "Out-of-band edit detected; please revise and resubmit."},
            )
        self.assertEqual(res_ret.status_code, 200, f"Return failed: {res_ret.get_json()}")
        ret_wf = res_ret.get_json()["workflow"]
        self.assertEqual(ret_wf["status"], "returned")
        self.assertFalse(ret_wf["is_locked"])

        # Edit lock is released: PUT /api/courses/<cid> returns 200 OK
        updated_bp = copy.deepcopy(courses_store.find_course(cid)["blueprint"])
        updated_bp["metadata"]["course_title"] = "Properly Revised Course Title"
        with self._auth_ctx(faculty):
            res_put = self.client.put(f"/api/courses/{cid}", json={"blueprint": updated_bp})
            self.assertEqual(res_put.status_code, 200)
            res_notifs = self.client.get("/api/notifications")
            self.assertEqual(res_notifs.status_code, 200)
            notifs = res_notifs.get_json().get("notifications") or []
            self.assertTrue(
                any(n.get("course_id") == cid and n.get("event_type") == "syllabus_returned" for n in notifs),
                f"Expected syllabus_returned notification, got: {notifs}",
            )

        self.assertEqual(
            courses_store.find_course(cid)["blueprint"]["metadata"]["course_title"],
            "Properly Revised Course Title",
        )

    # ------------------------------------------------------------------
    # 3. Mandatory Inspection Modal API + Atomic Approval & Race-Condition
    # ------------------------------------------------------------------
    def _run_inspection_and_atomic_dean_approval_flow(self, cid, is_firebase=False, fake_fs=None):
        doc = _make_course_doc(cid=cid, status="for_dean_approval", with_acks=True)
        courses_store.save_course_doc(doc)

        dean = self.users_seed["dean_cataytay"]
        faculty = self.users_seed["faculty_tano"]
        outsider = self.users_seed["outsider_faculty"]

        # Unauthenticated -> 401; unauthorized -> 403
        with self._auth_ctx(None):
            self.assertEqual(self.client.get(f"/api/courses/{cid}/workflow/inspection").status_code, 401)
        with self._auth_ctx(outsider):
            self.assertEqual(self.client.get(f"/api/courses/{cid}/workflow/inspection").status_code, 403)

        # 1. GET /api/courses/<cid>/workflow/inspection returns full syllabus content
        with self._auth_ctx(dean):
            res_insp = self.client.get(f"/api/courses/{cid}/workflow/inspection")
        self.assertEqual(res_insp.status_code, 200, f"Inspection API failed: {res_insp.get_json()}")
        insp = res_insp.get_json()
        for key in ("metadata", "course_outcomes", "rubrics", "terms", "student_ack_stats", "workflow", "change_info"):
            self.assertIn(key, insp, f"Inspection payload missing '{key}'")
        self.assertTrue(insp["user_can_act"])
        self.assertTrue(insp["can_sign"])
        self.assertEqual(insp["metadata"]["course_title"], "Power System Analysis")
        self.assertEqual(len(insp["course_outcomes"]), 2)
        self.assertEqual(len(insp["rubrics"]), 1)
        self.assertEqual(len(insp["terms"]), 2)
        self.assertTrue(insp["student_ack_stats"]["meets_threshold"])
        stale_hash = insp["change_info"]["current_hash"]

        # 2. Simulate race-condition edit while Dean has the inspection modal open
        self._simulate_out_of_band_db_edit(
            cid,
            lambda d: d["blueprint"]["metadata"].__setitem__("course_title", "Race-Condition Modified Title"),
        )
        new_hash = syllabus_workflow.compute_hash(courses_store.find_course(cid)["blueprint"])
        self.assertNotEqual(new_hash, stale_hash)

        # 3. Sending stale expected_hash -> 409 Conflict with updated changes_diff, does NOT approve/lock
        with self._auth_ctx(dean), patch("notification_service.notify_syllabus_decision"):
            res_race = self.client.post(
                f"/api/courses/{cid}/workflow/sign",
                json={
                    "decision": "approve",
                    "expected_hash": stale_hash,
                    "inspection_confirmed": True,
                    "inspected_at": time_utils.now_iso(),
                    "remarks": "Dean attempt with stale hash",
                    "signature_data": _SIG_DATA,
                },
            )
        self.assertEqual(res_race.status_code, 409, f"Expected 409 on stale hash: {res_race.get_json()}")
        race_json = res_race.get_json()
        self.assertTrue(race_json.get("conflict"))
        self.assertGreaterEqual(len(race_json.get("changes_diff") or []), 1)

        not_approved = courses_store.find_course(cid)
        self.assertEqual(not_approved["workflow"]["status"], "for_dean_approval")
        self.assertFalse(bool(not_approved["workflow"].get("dean_approved")))
        self.assertFalse(bool(not_approved.get("resolved")))

        # 4. Dean refreshes inspection, bypasses changes, and submits matching expected_hash + inspection_confirmed=True
        with self._auth_ctx(dean):
            res_bypass = self.client.post(
                f"/api/courses/{cid}/workflow/bypass-changes",
                json={"remarks": "Inspected race diff and accepted"},
            )
            self.assertEqual(res_bypass.status_code, 200)

            inspected_ts = time_utils.now_iso()
            with patch("notification_service.notify_syllabus_decision"):
                res_approve = self.client.post(
                    f"/api/courses/{cid}/workflow/sign",
                    json={
                        "decision": "approve",
                        "expected_hash": new_hash,
                        "inspection_confirmed": True,
                        "inspected_at": inspected_ts,
                        "remarks": "Inspected full syllabus and approved.",
                        "signature_data": _SIG_DATA,
                    },
                )
        self.assertEqual(res_approve.status_code, 200, f"Atomic Dean approval failed: {res_approve.get_json()}")
        approve_json = res_approve.get_json()
        self.assertTrue(approve_json["success"])
        wf_done = approve_json["workflow"]
        self.assertEqual(wf_done["status"], "approved")
        self.assertTrue(wf_done["is_locked"])
        self.assertTrue(wf_done["dean_approved"])
        self.assertTrue(wf_done["resolved"])
        self.assertTrue(bool(wf_done.get("inspected_at")))

        persisted = db_persistence.load_course_from_db(cid)
        self.assertEqual(persisted["workflow"]["status"], "approved")
        self.assertTrue(persisted["is_locked"])
        self.assertTrue(persisted["dean_approved"])
        self.assertTrue(persisted["resolved"])
        self.assertTrue(bool(persisted.get("inspected_at") or persisted["workflow"].get("inspected_at")))

        if is_firebase and fake_fs is not None:
            fb_course = fake_fs.collection("courses").document(cid).get().to_dict()
            self.assertEqual(fb_course["workflow_status"], "approved")
            self.assertTrue(fb_course["is_locked"])
            self.assertTrue(fb_course["dean_approved"])
            self.assertTrue(fb_course["resolved"])

        # Removed from Dean's pending_action_for_me
        with self._auth_ctx(dean):
            res_reqs = self.client.get("/api/workflow/requests")
        self.assertEqual(res_reqs.status_code, 200)
        pending_ids = [c["id"] for c in res_reqs.get_json()["pending_action_for_me"]]
        self.assertNotIn(cid, pending_ids)

        # Notification Bell alert sent to faculty
        with self._auth_ctx(faculty):
            res_notif = self.client.get("/api/notifications")
        self.assertEqual(res_notif.status_code, 200)
        notifs = res_notif.get_json().get("notifications") or []
        self.assertTrue(
            any(n.get("course_id") == cid and n.get("event_type") == "syllabus_approved" for n in notifs),
            f"Expected syllabus_approved notification, got: {notifs}",
        )

    def test_05_inspection_api_race_condition_and_atomic_dean_approval_sqlite(self):
        """SQLite mode: inspection modal API, 409 stale expected_hash race check, and atomic Dean approval."""
        self._run_inspection_and_atomic_dean_approval_flow(cid="c_dean_inspect_sql", is_firebase=False)

    def test_06_inspection_api_race_condition_and_atomic_dean_approval_firestore(self):
        """USE_FIREBASE=True mode: inspection modal API, 409 race check, and atomic Dean approval via _FakeFirestoreClient."""
        fake_fs = _FakeFirestoreClient()
        config.USE_FIREBASE = True
        firebase_persistence.set_firestore_client_for_tests(fake_fs)
        self._run_inspection_and_atomic_dean_approval_flow(
            cid="c_dean_inspect_fb",
            is_firebase=True,
            fake_fs=fake_fs,
        )

    # ------------------------------------------------------------------
    # 4. Frontend Static Contracts
    # ------------------------------------------------------------------
    def test_07_syllabus_review_guard_js_syntax_and_contracts(self):
        """static/syllabus_review_guard.js passes node --check and exposes required inspection/diff APIs."""
        self.assertTrue(GUARD_JS_PATH.exists(), f"Missing {GUARD_JS_PATH}")
        js_src = GUARD_JS_PATH.read_text(encoding="utf-8")

        node_bin = shutil.which("node")
        if node_bin:
            res = subprocess.run(
                [node_bin, "--check", str(GUARD_JS_PATH)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, f"node --check failed:\n{res.stderr}")

        for required_token in (
            "openSyllabusInspectionModal",
            "renderChangesDetectedBannerHtml",
            "bypassChangesFromUI",
            "I have inspected and reviewed this syllabus",
            "Confirm Approve & Lock Syllabus",
        ):
            self.assertIn(required_token, js_src, f"syllabus_review_guard.js missing '{required_token}'")

    def test_08_index_html_wires_review_guard_lock_banner_and_inspection_modal(self):
        """templates/index.html includes syllabus_review_guard.js, In Review lock banner, and openSyllabusInspectionModal."""
        self.assertTrue(INDEX_HTML_PATH.exists(), f"Missing {INDEX_HTML_PATH}")
        html = INDEX_HTML_PATH.read_text(encoding="utf-8")

        self.assertIn("/static/syllabus_review_guard.js", html)
        self.assertIn("In Review \u2014 Editing Locked", html)
        self.assertIn("openSyllabusInspectionModal", html)

        # Ensure inline <script> blocks in templates/index.html remain syntactically valid JS
        node_bin = shutil.which("node")
        if node_bin:
            scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
            self.assertGreaterEqual(len(scripts), 1)
            with tempfile.TemporaryDirectory() as tmpdir:
                for idx, block in enumerate(scripts):
                    cleaned = re.sub(r"\{\{.*?\}\}", "null", block)
                    cleaned = re.sub(r"\{%.*?%\}", "", cleaned)
                    js_file = os.path.join(tmpdir, f"inline_{idx}.js")
                    with open(js_file, "w", encoding="utf-8") as f:
                        f.write(cleaned)
                    res = subprocess.run(
                        [node_bin, "--check", js_file],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(
                        res.returncode,
                        0,
                        f"templates/index.html inline script {idx} failed node --check:\n{res.stderr}",
                    )


if __name__ == "__main__":
    unittest.main()
