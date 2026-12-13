"""
Non-destructive unit tests for Dean's "Approve & Lock Syllabus" persistence & reversion fix.

Verifies that once the Dean signs/approves a syllabus:
  1. Dean role (`role="dean"` and/or `"dean"` in `workflow_roles`, even with `"faculty"` in
     `workflow_roles` and college alias mismatches like `"CoE"` vs `"College of Engineering"`)
     successfully transitions the syllabus to `approved`, `is_locked=True`, `dean_approved=True`,
     and updates `approval_requests` (`status="Approved"`, `resolved=True`).
  2. Subsequent `GET /api/workflow/requests` permanently excludes the approved course from
     `pending_action_for_me` (`user_can_act=False`, `status="approved"`), even if a stale JSON
     copy exists on disk alongside SQLite.
  3. Subsequent `PUT /api/courses/<cid>` with stale `workflow` payloads (`for_dean_approval` or
     `draft`) never reverts `approved`/`is_locked`/`dean_approved`.
  4. Immediately after Dean approval, `GET /api/courses/<cid>/gantt` (Step 3 Delivery Timeline)
     returns `200 OK` (unlocked, not `403`).
  5. Both SQLite/JSON mode (`USE_FIREBASE=False`) and Firestore mode (`USE_FIREBASE=True`) behave
     identically, using isolated temp dirs and `_FakeFirestoreClient` (ZERO production touches).
"""

import copy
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


class _MinimalNoBatchFirestoreClient:
    """Mock client without .batch() to verify graceful single-doc fallback."""
    def __init__(self):
        self._collections = {}

    def collection(self, name):
        col = self._collections.setdefault(name, {})
        return _FakeCollection(col)


_SIG_DATA = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _make_students(count=5):
    out = []
    for i in range(1, count + 1):
        sid = f"2024-0020{i}"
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


def _make_acks(count=5):
    out = []
    for i in range(1, count + 1):
        sid = f"2024-0020{i}"
        out.append({
            "student_id": sid,
            "student_name": f"Student{i}, First{i}",
            "email": f"{sid}@usep.edu.ph",
            "signature_data": _SIG_DATA,
            "acknowledged_at": "2026-08-20T09:00:00",
            "comment": "Acknowledged",
        })
    return out


def _make_course_doc(cid="c_dean_lock_1", doc_college="CoE"):
    bp = {
        "metadata": {
            "course_code": "EE 315",
            "course_title": "Power System Analysis",
            "course_description": "Fundamentals of power system analysis and fault calculations.",
            "section": "BSEE 3A",
            "college": doc_college,
            "program_code": "EE",
            "semester_ay": "1st Semester, A.Y. 2026-2027",
            "credit_units": "3.0 Units",
            "syllabus_assessment_activities": [
                {"code": "SA1", "activity": "Exam", "weight_pct": 100, "type": "summative"}
            ],
            "learning_plan_table": [
                {"week": "Week 1", "topic": "Orientation & Introduction", "hours": 3}
            ],
            "authors": [
                {
                    "username": "faculty_tano",
                    "name": "Engr. Elwin Jay J. Tano",
                    "email": "elwin.tano@usep.edu.ph",
                    "contact": "",
                    "consultation_hours": "",
                    "role": "Lead Author",
                }
            ],
        },
        "course_outcomes": [{"co_id": "CLO1", "description": "Analyze power networks"}],
        "rubrics": [],
        "terms": [],
        "students": _make_students(5),
        "removed_student_ids": [],
    }
    acks = _make_acks(5)
    content_hash = syllabus_workflow.compute_hash(bp)
    return {
        "id": cid,
        "course_id": cid,
        "owner": "faculty_tano",
        "course_code": "EE 315",
        "course_title": "Power System Analysis",
        "section": "BSEE 3A",
        "semester_ay": "1st Semester, A.Y. 2026-2027",
        "blueprint": bp,
        "student_acknowledgments": copy.deepcopy(acks),
        "workflow": {
            "status": "for_dean_approval",
            "cycle": 1,
            "content_hash": content_hash,
            "submitted_at": "2026-08-18T10:00:00",
            "step_entered_at": "2026-08-20T10:00:00",
            "signatures": [
                {"step": "committee_members", "username": "faculty_arenga", "decision": "approved"},
                {"step": "committee_chair", "username": "faculty_basan", "decision": "approved"},
                {"step": "program_head", "username": "faculty_claro", "decision": "approved"},
                {"step": "qa_head", "username": "qahead_ce", "decision": "approved"},
            ],
            "history": [],
            "student_acknowledgments": copy.deepcopy(acks),
        },
    }


class TestDeanApproveLockPersistence(unittest.TestCase):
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
                "college": "College of Engineering",
                "program_codes": ["EE"],
                "has_signature": True,
                "signature_data": _SIG_DATA,
                "is_staff": False,
                "must_change_password": False,
                "can_access_faculty_tools": True,
            },
            # Dean identified solely by role="dean" + "faculty" in workflow_roles (the exact silent-bypass trigger)
            "dean_role_only": {
                "username": "dean_role_only",
                "full_name": "Dr. Joie D. Cataytay",
                "email": "joie.cataytay@usep.edu.ph",
                "role": "dean",
                "workflow_roles": ["faculty"],
                "college": "College of Engineering",
                "program_codes": ["*"],
                "has_signature": True,
                "signature_data": _SIG_DATA,
                "is_staff": False,
                "must_change_password": False,
                "can_access_faculty_tools": True,
            },
            # Dean with role="faculty", workflow_roles=["dean", "faculty"], college="College of Engineering"
            "dean_cataytay": {
                "username": "dean_cataytay",
                "full_name": "Dr. Joie D. Cataytay",
                "email": "joie.cataytay@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["dean", "faculty", "review_committee"],
                "college": "College of Engineering",
                "program_codes": ["ABE"],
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

    def _run_full_dean_approval_assertions(self, cid, dean_user, is_firebase=False, fake_fs=None):
        doc = _make_course_doc(cid=cid, doc_college="CoE")
        courses_store.save_course_doc(doc)

        # Pre-approval: Gantt Chart (Step 3) must be locked (403)
        with patch("app.current_user", return_value=self.users_seed["faculty_tano"]), \
             patch("auth.current_user", return_value=self.users_seed["faculty_tano"]):
            res_gantt_before = self.client.get(f"/api/courses/{cid}/gantt")
        self.assertEqual(res_gantt_before.status_code, 403)

        # Pre-approval: Dean sees course in pending_action_for_me (even with CoE vs College of Engineering)
        with patch("app.current_user", return_value=dean_user), \
             patch("auth.current_user", return_value=dean_user):
            res_req_before = self.client.get("/api/workflow/requests")
        self.assertEqual(res_req_before.status_code, 200)
        pending_before = {c["id"]: c for c in res_req_before.get_json()["pending_action_for_me"]}
        self.assertIn(cid, pending_before)
        self.assertTrue(pending_before[cid]["user_can_act"])

        # 1. Dean clicks Approve & Lock Syllabus
        with patch("app.current_user", return_value=dean_user), \
             patch("auth.current_user", return_value=dean_user), \
             patch("notification_service.notify_syllabus_decision"):
            res_sign = self.client.post(
                f"/api/courses/{cid}/workflow/sign",
                json={"decision": "approve", "remarks": "Approved and locked by Dean.", "signature_data": _SIG_DATA},
            )
        self.assertEqual(res_sign.status_code, 200)
        sign_data = res_sign.get_json()
        self.assertTrue(sign_data["success"])
        wf_pub = sign_data["workflow"]
        self.assertEqual(wf_pub["status"], "approved")
        self.assertTrue(wf_pub["approved"])
        self.assertTrue(wf_pub["is_locked"])
        self.assertTrue(wf_pub["dean_approved"])
        self.assertEqual(wf_pub["dean_approved_by"], dean_user["username"])
        self.assertTrue(bool(wf_pub["dean_approved_at"]))

        # Verify persisted record in DB (SQLite or Firestore)
        persisted = db_persistence.load_course_from_db(cid)
        self.assertIsNotNone(persisted)
        self.assertEqual(persisted["workflow"]["status"], "approved")
        self.assertEqual(persisted["workflow_status"], "approved")
        self.assertTrue(persisted["is_approved"])
        self.assertTrue(persisted["is_locked"])
        self.assertTrue(persisted["dean_approved"])
        self.assertTrue(persisted["resolved"])
        self.assertEqual(persisted["dean_approved_by"], dean_user["username"])
        self.assertTrue(bool(persisted["dean_approved_at"]))

        if is_firebase and fake_fs is not None:
            fb_course = fake_fs.collection("courses").document(cid).get().to_dict()
            self.assertEqual(fb_course["workflow_status"], "approved")
            self.assertTrue(fb_course["is_locked"])
            self.assertTrue(fb_course["dean_approved"])
            self.assertTrue(fb_course["resolved"])
            fb_req = fake_fs.collection("approval_requests").document(cid).get().to_dict()
            self.assertIsNotNone(fb_req)
            self.assertEqual(fb_req["status"], "Approved")
            self.assertTrue(fb_req["resolved"])
            self.assertTrue(fb_req["dean_approved"])

        # 2. Subsequent GET /api/workflow/requests NEVER puts it back in pending_action_for_me
        with patch("app.current_user", return_value=dean_user), \
             patch("auth.current_user", return_value=dean_user):
            res_req_after = self.client.get("/api/workflow/requests")
        self.assertEqual(res_req_after.status_code, 200)
        req_after = res_req_after.get_json()
        pending_after_ids = [c["id"] for c in req_after["pending_action_for_me"]]
        self.assertNotIn(cid, pending_after_ids)
        inst_by_id = {c["id"]: c for c in req_after["institutional_requests"]}
        self.assertIn(cid, inst_by_id)
        self.assertFalse(inst_by_id[cid]["user_can_act"])
        self.assertEqual(inst_by_id[cid]["workflow"]["status"], "approved")
        self.assertTrue(inst_by_id[cid]["workflow"]["is_locked"])
        self.assertTrue(inst_by_id[cid]["workflow"]["dean_approved"])

        # 3. Stale PUT /api/courses/<cid> with stale workflow payload & syllabus edits NEVER reverts
        stale_bp = copy.deepcopy(persisted["blueprint"])
        stale_bp["metadata"]["course_title"] = "FORGED TITLE SHOULD NOT OVERWRITE"
        with patch("app.current_user", return_value=self.users_seed["faculty_tano"]), \
             patch("auth.current_user", return_value=self.users_seed["faculty_tano"]):
            res_put_stale_pending = self.client.put(
                f"/api/courses/{cid}",
                json={
                    "blueprint": stale_bp,
                    "workflow": {"status": "for_dean_approval", "dean_approved": False, "is_locked": False},
                    "workflow_status": "for_dean_approval",
                    "dean_approved": False,
                    "is_locked": False,
                },
            )
            self.assertEqual(res_put_stale_pending.status_code, 200)

            res_put_stale_draft = self.client.put(
                f"/api/courses/{cid}",
                json={
                    "blueprint": stale_bp,
                    "workflow": {"status": "draft", "dean_approved": False, "is_locked": False},
                },
            )
            self.assertEqual(res_put_stale_draft.status_code, 200)

        after_stale_put = courses_store.find_course(cid)
        self.assertEqual(after_stale_put["workflow"]["status"], "approved")
        self.assertTrue(after_stale_put["workflow"]["is_locked"])
        self.assertTrue(after_stale_put["workflow"]["dean_approved"])
        self.assertTrue(after_stale_put["dean_approved"])
        self.assertEqual(after_stale_put["blueprint"]["metadata"]["course_title"], "Power System Analysis")

        # Verify GET /api/workflow/requests still excludes it after stale saves
        with patch("app.current_user", return_value=dean_user), \
             patch("auth.current_user", return_value=dean_user):
            res_req_after_put = self.client.get("/api/workflow/requests")
        self.assertNotIn(cid, [c["id"] for c in res_req_after_put.get_json()["pending_action_for_me"]])

        # 4. Immediately after Dean approval, Step 3 Delivery Timeline (Gantt Chart) is unlocked (200 OK)
        with patch("app.current_user", return_value=self.users_seed["faculty_tano"]), \
             patch("auth.current_user", return_value=self.users_seed["faculty_tano"]):
            res_gantt_after = self.client.get(f"/api/courses/{cid}/gantt")
        self.assertEqual(res_gantt_after.status_code, 200)
        gantt_payload = res_gantt_after.get_json()
        self.assertTrue(gantt_payload["success"])
        self.assertIn("gantt", gantt_payload)

    def test_01_sqlite_mode_dean_role_and_faculty_workflow_role(self):
        """SQLite/JSON mode: Dean with role='dean' & workflow_roles=['faculty'] approves & locks permanently."""
        self._run_full_dean_approval_assertions(
            cid="c_sql_dean_role_only",
            dean_user=self.users_seed["dean_role_only"],
            is_firebase=False,
        )

    def test_02_sqlite_mode_college_alias_and_stale_json_vs_sqlite_merge(self):
        """SQLite/JSON mode: Dean with workflow_roles=['dean','faculty'] + stale JSON never shadows approved SQLite."""
        cid = "c_sql_merge_test"
        self._run_full_dean_approval_assertions(
            cid=cid,
            dean_user=self.users_seed["dean_cataytay"],
            is_firebase=False,
        )

        # Simulate stale JSON copy on disk with newer timestamp but status="for_dean_approval"
        stale_json_doc = _make_course_doc(cid=cid, doc_college="CoE")
        stale_json_doc["updated_at"] = "2099-01-01T00:00:00"
        user_dir = os.path.join(self.tmp_courses, "faculty_tano")
        os.makedirs(user_dir, exist_ok=True)
        with open(os.path.join(user_dir, f"{cid}.json"), "w", encoding="utf-8") as f:
            json.dump(stale_json_doc, f)

        # list_all_workflow_courses & GET /api/workflow/requests must still see approved SQLite copy
        with patch("app.current_user", return_value=self.users_seed["dean_cataytay"]), \
             patch("auth.current_user", return_value=self.users_seed["dean_cataytay"]):
            res_req = self.client.get("/api/workflow/requests")
        self.assertEqual(res_req.status_code, 200)
        data = res_req.get_json()
        self.assertNotIn(cid, [c["id"] for c in data["pending_action_for_me"]])
        inst = {c["id"]: c for c in data["institutional_requests"]}
        self.assertEqual(inst[cid]["workflow"]["status"], "approved")
        self.assertFalse(inst[cid]["user_can_act"])

    def test_03_firestore_mode_atomic_batch_and_fallback(self):
        """USE_FIREBASE=True mode: batch persistence, approval_requests sync, no reversion, Gantt unlocked."""
        fake_fs = _FakeFirestoreClient()
        config.USE_FIREBASE = True
        firebase_persistence.set_firestore_client_for_tests(fake_fs)

        self._run_full_dean_approval_assertions(
            cid="c_fb_dean_lock",
            dean_user=self.users_seed["dean_role_only"],
            is_firebase=True,
            fake_fs=fake_fs,
        )

        # Also verify graceful degradation with a minimal mock client lacking .batch()
        min_fs = _MinimalNoBatchFirestoreClient()
        firebase_persistence.set_firestore_client_for_tests(min_fs)
        self._run_full_dean_approval_assertions(
            cid="c_fb_nobatch_lock",
            dean_user=self.users_seed["dean_cataytay"],
            is_firebase=True,
            fake_fs=min_fs,
        )

    def test_04_non_dean_faculty_student_ack_endorsement_vs_dean_no_silent_bypass(self):
        """Non-dean faculty owner endorsing auto-transitioned course succeeds, while unauthorized dean gets 400 (not fake 200)."""
        cid = "c_endorse_check"
        doc = _make_course_doc(cid=cid, doc_college="COLLEGE OF ENGINEERING")
        doc["workflow"]["auto_endorsed_to_dean"] = True
        courses_store.save_course_doc(doc)

        # Non-dean faculty owner endorsing at student_ack -> smooth endorsement message, stays for_dean_approval
        with patch("app.current_user", return_value=self.users_seed["faculty_tano"]), \
             patch("auth.current_user", return_value=self.users_seed["faculty_tano"]):
            res_fac = self.client.post(
                f"/api/courses/{cid}/workflow/sign",
                json={"decision": "approve", "step": "student_ack"},
            )
        self.assertEqual(res_fac.status_code, 200)
        self.assertEqual(res_fac.get_json()["workflow"]["status"], "for_dean_approval")

        # Other-college Dean (e.g. CAS) must get 400 error, NEVER fake 200 OK bypass!
        other_college_dean = {
            "username": "dean_cas",
            "full_name": "Dean CAS",
            "role": "dean",
            "workflow_roles": ["faculty", "dean"],
            "college": "College of Arts and Sciences",
            "has_signature": True,
            "signature_data": _SIG_DATA,
            "is_staff": False,
            "must_change_password": False,
            "can_access_faculty_tools": True,
        }
        with patch("app.current_user", return_value=other_college_dean), \
             patch("auth.current_user", return_value=other_college_dean):
            res_other = self.client.post(
                f"/api/courses/{cid}/workflow/sign",
                json={"decision": "approve", "remarks": "Wrong college"},
            )
        self.assertEqual(res_other.status_code, 400)


if __name__ == "__main__":
    unittest.main()
