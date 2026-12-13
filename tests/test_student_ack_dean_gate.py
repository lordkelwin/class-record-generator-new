"""
Non-destructive unit tests for >=80% Student Acknowledgment (FM-USeP-MID-07)
threshold gate transitioning to College Dean Approval (`for_dean_approval`).

All storage is isolated in a temporary directory and an in-memory
_FakeFirestoreClient so live data/ SQLite, JSON, and Firestore are never mutated.
"""

import copy
import io
import json
import os
import tempfile
import unittest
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


_SIG_DATA = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


def _make_students(count):
    out = []
    for i in range(1, count + 1):
        sid = f"2024-0010{i}" if i < 10 else f"2024-001{i}"
        out.append({
            "student_id": sid,
            "last_name": f"Student{i}",
            "first_name": f"First{i}",
            "name": f"Student{i}, First{i}",
            "program_year": "BSEE 3A",
            "email": f"{sid}@usep.edu.ph",
            "scores": {},
        })
    return out


def _make_acks(count, format_variant=False):
    out = []
    for i in range(1, count + 1):
        sid = f"2024-0010{i}" if i < 10 else f"2024-001{i}"
        if format_variant and i == 1:
            sid = sid.replace("-", "")
        out.append({
            "student_id": sid,
            "student_name": f"Student{i}, First{i}",
            "email": f"2024-0010{i}@usep.edu.ph",
            "signature_data": _SIG_DATA,
            "acknowledged_at": "2026-08-20T09:00:00",
            "comment": "Acknowledged",
        })
    return out


def _make_course_doc(cid="c_gate_test_1", status="for_student_acknowledgment", num_students=5, num_acks=0):
    bp = {
        "metadata": {
            "course_code": "EE 312",
            "course_title": "Electromagnetic Fields",
            "course_description": "Study of static and time-varying electromagnetic fields.",
            "section": "BSEE 3A",
            "college": "COLLEGE OF ENGINEERING",
            "program_code": "EE",
            "semester_ay": "1st Semester, A.Y. 2026-2027",
            "syllabus_assessment_activities": [
                {"code": "SA1", "activity": "Exam", "weight_pct": 100, "type": "summative"}
            ],
            "authors": [
                {
                    "username": "faculty_tano",
                    "name": "faculty_tano",
                    "email": "",
                    "contact": "",
                    "consultation_hours": "",
                    "role": "Lead Author",
                }
            ],
        },
        "course_outcomes": [{"co_id": "CLO1", "description": "Analyze fields"}],
        "rubrics": [],
        "terms": [],
        "students": _make_students(num_students),
        "removed_student_ids": [],
    }
    acks = _make_acks(num_acks)
    content_hash = syllabus_workflow.compute_hash(bp)
    return {
        "id": cid,
        "course_id": cid,
        "owner": "faculty_tano",
        "course_code": "EE 312",
        "course_title": "Electromagnetic Fields",
        "section": "BSEE 3A",
        "semester_ay": "1st Semester, A.Y. 2026-2027",
        "blueprint": bp,
        "student_acknowledgments": copy.deepcopy(acks),
        "workflow": {
            "status": status,
            "cycle": 1,
            "content_hash": content_hash,
            "submitted_at": "2026-08-18T10:00:00",
            "step_entered_at": "2026-08-19T10:00:00",
            "signatures": [
                {"step": "committee_members", "username": "faculty_arenga"},
                {"step": "committee_chair", "username": "faculty_basan"},
                {"step": "program_head", "username": "faculty_claro"},
                {"step": "qa_head", "username": "qahead_ce"},
            ],
            "history": [],
            "student_acknowledgments": copy.deepcopy(acks),
        },
    }


class TestStudentAckDeanGate(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_data = self.tmpdir.name
        self.tmp_db = os.path.join(self.tmp_data, "test_catalog.db")
        self.tmp_students = os.path.join(self.tmp_data, "students.json")
        self.tmp_courses = os.path.join(self.tmp_data, "courses")
        self.tmp_users = os.path.join(self.tmp_data, "users.json")
        self.tmp_deleted_users = os.path.join(self.tmp_data, "deleted_users.json")
        self.tmp_notif_log = os.path.join(self.tmp_data, "sent_notifications.json")
        os.makedirs(self.tmp_courses, exist_ok=True)

        self.users_seed = {
            "faculty_tano": {
                "username": "faculty_tano",
                "full_name": "Engr. Elwin Jay J. Tano",
                "email": "elwin.tano@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["faculty", "review_committee"],
                "college": "COLLEGE OF ENGINEERING",
                "program_codes": ["EE"],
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
                "role": "faculty",
                "workflow_roles": ["dean", "review_committee"],
                "college": "COLLEGE OF ENGINEERING",
                "program_codes": ["ABE"],
                "has_signature": True,
                "signature_data": _SIG_DATA,
                "is_staff": False,
                "must_change_password": False,
                "can_access_faculty_tools": True,
            },
            "admin": {
                "username": "admin",
                "full_name": "System Administrator",
                "email": "admin@usep.edu.ph",
                "role": "admin",
                "workflow_roles": ["admin", "dean"],
                "college": "COLLEGE OF ENGINEERING",
                "program_codes": ["*"],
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

        self.patchers = [
            patch.object(config, "DATA_DIR", self.tmp_data),
            patch.object(config, "DATABASE_PATH", self.tmp_db),
            patch.object(config, "STUDENTS_JSON_PATH", self.tmp_students),
            patch.object(config, "COURSES_DIR", self.tmp_courses),
            patch.object(config, "USERS_JSON_PATH", self.tmp_users),
            patch.object(db_persistence, "DATA_DIR", self.tmp_data),
            patch.object(db_persistence, "DB_PATH", self.tmp_db),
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
            patch.object(notification_service, "DATA_DIR", self.tmp_data),
            patch.object(notification_service, "NOTIFICATIONS_LOG_FILE", self.tmp_notif_log),
        ]
        for p in self.patchers:
            p.start()

        db_persistence.init_db()
        self.app = flask_app.app
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def tearDown(self):
        config.USE_FIREBASE = self.orig_use_fb
        firebase_persistence.set_firestore_client_for_tests(None)
        for p in reversed(self.patchers):
            p.stop()
        self.tmpdir.cleanup()

    def test_01_exact_threshold_boundaries_and_dedup(self):
        """Verify integer threshold math, ID normalization, name fallback, and removed student exclusion."""
        cases = [
            (5, 4, 80.0, 4, True),
            (5, 3, 60.0, 4, False),
            (10, 8, 80.0, 8, True),
            (9, 7, 77.8, 8, False),
            (9, 8, 88.9, 8, True),
            (0, 0, 0.0, 0, False),
        ]
        for total, acked, exp_pct, exp_min, exp_meets in cases:
            doc = _make_course_doc(cid=f"c_{total}_{acked}", num_students=total, num_acks=acked)
            stats = syllabus_workflow.get_student_acknowledgment_stats(doc)
            self.assertEqual(stats["total_students"], total)
            self.assertEqual(stats["total_acknowledged"], acked)
            self.assertEqual(stats["percentage"], exp_pct)
            self.assertEqual(stats["min_required"], exp_min)
            self.assertEqual(stats["meets_threshold"], exp_meets)

        # Format normalization: 202400101 vs 2024-00101 + duplicate acks across doc/workflow/blueprint
        doc_fmt = _make_course_doc(cid="c_fmt", num_students=5, num_acks=0)
        doc_fmt["student_acknowledgments"] = [
            {"student_id": "202400101", "student_name": "Student1, First1"},
            {"student_id": "2024-00101", "student_name": "Student1, First1"},  # duplicate
            {"student_id": " 2024_00102 ", "student_name": "Student2, First2"},
        ]
        doc_fmt["workflow"]["student_acknowledgments"] = [
            {"student_id": "2024-00101", "student_name": "Student1, First1"},  # duplicate in workflow
            {"student_id": "", "student_name": "Student3, First3"},  # name fallback
        ]
        doc_fmt["blueprint"]["student_acknowledgments"] = [
            {"student_id": "2024-00104", "student_name": "Student4, First4"},
        ]
        stats_fmt = syllabus_workflow.get_student_acknowledgment_stats(doc_fmt)
        self.assertEqual(stats_fmt["total_students"], 5)
        self.assertEqual(stats_fmt["total_acknowledged"], 4)
        self.assertEqual(stats_fmt["percentage"], 80.0)
        self.assertTrue(stats_fmt["meets_threshold"])

        # Duplicate acks cannot inflate 2/5 into 4/5
        doc_dup = _make_course_doc(cid="c_dup", num_students=5, num_acks=0)
        doc_dup["student_acknowledgments"] = [
            {"student_id": "2024-00101", "student_name": "Student1, First1"},
            {"student_id": "202400101", "student_name": "Student1, First1"},
            {"student_id": "2024-00102", "student_name": "Student2, First2"},
            {"student_id": "2024 00102", "student_name": "Student2, First2"},
        ]
        stats_dup = syllabus_workflow.get_student_acknowledgment_stats(doc_dup)
        self.assertEqual(stats_dup["total_acknowledged"], 2)
        self.assertEqual(stats_dup["percentage"], 40.0)
        self.assertFalse(stats_dup["meets_threshold"])

        # Removed student IDs excluded from active roster AND valid acks
        doc_rem = _make_course_doc(cid="c_rem", num_students=5, num_acks=4)
        doc_rem["blueprint"]["removed_student_ids"] = ["202400101", "2024-00105"]
        stats_rem = syllabus_workflow.get_student_acknowledgment_stats(doc_rem)
        # Active roster = 3 (students 2,3,4), valid acks = 3 (students 2,3,4)
        self.assertEqual(stats_rem["total_students"], 3)
        self.assertEqual(stats_rem["total_acknowledged"], 3)
        self.assertTrue(stats_rem["meets_threshold"])

    def test_02_non_regression_on_other_workflow_statuses(self):
        """Helper never regresses or modifies courses outside for_student_acknowledgment."""
        other_statuses = [
            "draft", "returned", "for_committee_review", "for_committee_chair",
            "for_program_head", "for_qa_countersign", "for_dean_approval", "approved",
            "revision_for_program_head", "revision_for_associate_dean", "revision_for_dean",
        ]
        for st in other_statuses:
            doc = _make_course_doc(cid=f"c_{st}", status=st, num_students=5, num_acks=5)
            transitioned, _ = syllabus_workflow.sync_student_ack_threshold_transition(doc)
            self.assertFalse(transitioned, f"Expected no transition for status={st}")
            self.assertEqual(doc["workflow"]["status"], st)
            self.assertEqual(doc["workflow"]["history"], [])

    def test_03_student_portal_increment_triggers_dean_gate_and_notification(self):
        """Student Portal submission (4th of 5) transitions to for_dean_approval and notifies Dean."""
        doc = _make_course_doc(cid="c_portal_gate", num_students=5, num_acks=3)
        courses_store.save_course_doc(doc)
        student_store.sync_course_roster_students(doc)

        with patch("notification_service.notify_syllabus_forwarded") as mock_notify:
            ok, msg, _ = student_store.record_student_acknowledgment(
                student_id="202400104",  # unhyphenated ID matching 2024-00104
                course_id="c_portal_gate",
                signature_data=_SIG_DATA,
                student_name="Student4, First4",
            )
        self.assertTrue(ok, msg)
        self.assertIn("Dean", msg)
        mock_notify.assert_called_once()

        reloaded = courses_store.find_course("c_portal_gate")
        self.assertEqual(reloaded["workflow"]["status"], "for_dean_approval")
        self.assertTrue(reloaded["workflow"].get("auto_endorsed_to_dean"))
        self.assertEqual(
            [h["action"] for h in reloaded["workflow"]["history"]],
            ["student_ack_threshold_met"],
        )

    def test_04_mid07_import_increment_triggers_dean_gate(self):
        """Signed FM-USeP-MID-07 CSV import reaching >=80% transitions to for_dean_approval."""
        doc = _make_course_doc(cid="c_import_gate", num_students=5, num_acks=2)
        courses_store.save_course_doc(doc)

        csv_bytes = (
            "student_id,student_name,status,acknowledged_at,comment\n"
            "2024-00103,\"Student3, First3\",Signed,2026-08-20,Signed\n"
            "202400104,\"Student4, First4\",Signed,2026-08-20,Signed\n"
        ).encode("utf-8")

        with patch("app.current_user", return_value=self.users_seed["faculty_tano"]), \
             patch("auth.current_user", return_value=self.users_seed["faculty_tano"]), \
             patch("notification_service.notify_syllabus_forwarded") as mock_notify:
            res = self.client.post(
                "/api/courses/c_import_gate/student-acknowledgment/import",
                data={"file": (io.BytesIO(csv_bytes), "signed_mid07.csv"), "enroll_unlisted": "0"},
                content_type="multipart/form-data",
            )

        self.assertEqual(res.status_code, 200)
        payload = res.get_json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["total_acknowledged"], 4)
        self.assertEqual(payload["total_students"], 5)
        self.assertTrue(payload["student_ack_stats"]["meets_threshold"])
        self.assertEqual(payload["workflow"]["status"], "for_dean_approval")
        mock_notify.assert_called_once()

    def test_05_manual_post_and_roster_shrink_trigger_dean_gate(self):
        """Manual POST and roster shrink (PUT /api/courses/<cid>) both trigger for_dean_approval."""
        # A. Manual POST reaches 4/5
        doc_post = _make_course_doc(cid="c_manual_post", num_students=5, num_acks=3)
        courses_store.save_course_doc(doc_post)

        with patch("app.current_user", return_value=self.users_seed["faculty_tano"]), \
             patch("auth.current_user", return_value=self.users_seed["faculty_tano"]), \
             patch("notification_service.notify_syllabus_forwarded") as mock_notify:
            res = self.client.post(
                "/api/courses/c_manual_post/student-acknowledgment",
                json={
                    "student_id": "2024-00104",
                    "student_name": "Student4, First4",
                    "signature_data": _SIG_DATA,
                },
            )
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data["workflow"]["status"], "for_dean_approval")
        self.assertTrue(data["student_ack_stats"]["meets_threshold"])
        mock_notify.assert_called_once()

        # B. Roster shrink via PUT /api/courses/<cid> (4/6 = 66.7% -> remove 1 unacked -> 4/5 = 80.0%)
        doc_shrink = _make_course_doc(cid="c_roster_shrink", num_students=6, num_acks=4)
        courses_store.save_course_doc(doc_shrink)
        shrunk_bp = copy.deepcopy(doc_shrink["blueprint"])
        shrunk_bp["students"] = shrunk_bp["students"][:5]  # remove unacknowledged 6th student

        with patch("app.current_user", return_value=self.users_seed["faculty_tano"]), \
             patch("auth.current_user", return_value=self.users_seed["faculty_tano"]), \
             patch("notification_service.notify_syllabus_forwarded") as mock_notify_shrink:
            res_put = self.client.put(
                "/api/courses/c_roster_shrink",
                json={"blueprint": shrunk_bp, "is_roster_update": True},
            )
        self.assertEqual(res_put.status_code, 200)
        put_data = res_put.get_json()
        self.assertEqual(put_data["course"]["workflow"]["status"], "for_dean_approval")
        mock_notify_shrink.assert_called_once()

    def test_06_retroactive_load_listing_and_dean_signature_approval(self):
        """
        Course stuck in for_student_acknowledgment with 4/5 acks retroactively transitions
        on find_course, GET student-acknowledgment, and GET /api/workflow/requests,
        appears in Dean's pending_action_for_me, and approves cleanly on Dean signature.
        """
        # Write raw stuck course directly to disk (bypassing save_course_doc auto-transition)
        for cid in ("c_retro_find", "c_retro_get", "c_retro_list"):
            stuck_doc = _make_course_doc(cid=cid, num_students=5, num_acks=4)
            user_dir = os.path.join(self.tmp_courses, "faculty_tano")
            os.makedirs(user_dir, exist_ok=True)
            with open(os.path.join(user_dir, f"{cid}.json"), "w", encoding="utf-8") as f:
                json.dump(stuck_doc, f)
            db_persistence.save_course_to_db(stuck_doc)

        # 1. Retroactive transition on courses_store.find_course
        loaded = courses_store.find_course("c_retro_find")
        self.assertEqual(loaded["workflow"]["status"], "for_dean_approval")
        # Verify persisted to DB
        persisted = db_persistence.load_course_from_db("c_retro_find")
        self.assertEqual(persisted["workflow"]["status"], "for_dean_approval")

        # 2. Retroactive transition on GET /api/courses/<cid>/student-acknowledgment (non-empty + empty roster)
        with patch("app.current_user", return_value=self.users_seed["dean_cataytay"]), \
             patch("auth.current_user", return_value=self.users_seed["dean_cataytay"]):
            res_get = self.client.get("/api/courses/c_retro_get/student-acknowledgment")
        self.assertEqual(res_get.status_code, 200)
        get_data = res_get.get_json()
        self.assertEqual(get_data["workflow"]["status"], "for_dean_approval")
        self.assertTrue(get_data["workflow"]["user_can_act"])
        self.assertEqual(get_data["student_ack_stats"]["total_acknowledged"], 4)
        self.assertEqual(get_data["student_ack_stats"]["total_students"], 5)
        self.assertTrue(get_data["student_ack_stats"]["meets_threshold"])

        # Empty roster branch on GET /api/courses/<cid>/student-acknowledgment
        empty_roster_doc = _make_course_doc(cid="c_empty_roster", num_students=0, num_acks=0)
        courses_store.save_course_doc(empty_roster_doc)
        with patch("app.current_user", return_value=self.users_seed["faculty_tano"]), \
             patch("auth.current_user", return_value=self.users_seed["faculty_tano"]):
            res_empty = self.client.get("/api/courses/c_empty_roster/student-acknowledgment")
        self.assertEqual(res_empty.status_code, 200)
        empty_data = res_empty.get_json()
        self.assertIn("workflow", empty_data)
        self.assertIn("student_ack_stats", empty_data)
        self.assertFalse(empty_data["student_ack_stats"]["meets_threshold"])

        # 3. Retroactive transition on GET /api/workflow/requests + Dean pending_action_for_me
        with patch("app.current_user", return_value=self.users_seed["dean_cataytay"]), \
             patch("auth.current_user", return_value=self.users_seed["dean_cataytay"]):
            res_req = self.client.get("/api/workflow/requests")
        self.assertEqual(res_req.status_code, 200)
        req_data = res_req.get_json()
        pending_by_id = {c["id"]: c for c in req_data["pending_action_for_me"]}
        self.assertIn("c_retro_list", pending_by_id)
        self.assertEqual(pending_by_id["c_retro_list"]["workflow"]["status"], "for_dean_approval")
        self.assertTrue(pending_by_id["c_retro_list"]["user_can_act"])

        # 4. Dean signs & approves auto-transitioned course -> approved
        with patch("app.current_user", return_value=self.users_seed["dean_cataytay"]), \
             patch("auth.current_user", return_value=self.users_seed["dean_cataytay"]), \
             patch("notification_service.notify_syllabus_decision"):
            res_sign = self.client.post(
                "/api/courses/c_retro_list/workflow/sign",
                json={"decision": "approve", "remarks": "Approved by Dean.", "signature_data": _SIG_DATA},
            )
        self.assertEqual(res_sign.status_code, 200)
        sign_data = res_sign.get_json()
        self.assertTrue(sign_data["success"])
        self.assertEqual(sign_data["workflow"]["status"], "approved")
        self.assertTrue(sign_data["workflow"]["approved"])

    def test_07_firestore_mode_retroactive_gate_and_dean_listing(self):
        """Verify USE_FIREBASE=True mode persists retroactive transition to Firestore cleanly."""
        fake_fs = _FakeFirestoreClient()
        config.USE_FIREBASE = True
        firebase_persistence.set_firestore_client_for_tests(fake_fs)

        stuck_doc = _make_course_doc(cid="c_fb_gate", num_students=5, num_acks=4)
        fake_fs.collection("courses").document("c_fb_gate").set(stuck_doc)

        with patch("app.current_user", return_value=self.users_seed["dean_cataytay"]), \
             patch("auth.current_user", return_value=self.users_seed["dean_cataytay"]):
            res_req = self.client.get("/api/workflow/requests")
        self.assertEqual(res_req.status_code, 200)
        req_data = res_req.get_json()
        pending_ids = [c["id"] for c in req_data["pending_action_for_me"]]
        self.assertIn("c_fb_gate", pending_ids)

        fb_saved = fake_fs.collection("courses").document("c_fb_gate").get().to_dict()
        self.assertEqual(fb_saved["workflow"]["status"], "for_dean_approval")


if __name__ == "__main__":
    unittest.main()
