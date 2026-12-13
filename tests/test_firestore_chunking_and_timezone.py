"""
Non-destructive isolated unit tests for:
  1. Firestore 1 MiB document deduplication & subcollection (`courses/<cid>/blobs`)
     + fallback (`course_blobs`) blob chunking and lossless rehydration for 35+ students
     with large (~26 KB) PNG base64 signatures (> 1.5 MB total).
  2. Atomic terminal approved state (`approval_stage="approved"`, `status="Approved"`,
     `dean_approved=True`, `is_locked=True`, `is_pending=False`, `resolved=True`) and
     `approval_requests/<cid>` sync + permanent exclusion from `pending_action_for_me`
     + non-reversion on `PUT /api/courses/<cid>`.
  3. Propagation of Firestore persistence failures on write endpoints (no fake 200 OK)
     and zero notification spam during retroactive sync on read/poll paths.
  4. Centralized Asia/Manila (UTC+8, `+08:00`) timestamps and safe `get_queue_age()`.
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
import time_utils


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


class _FakeSubDocRef:
    def __init__(self, store_dict, doc_id):
        self._store = store_dict
        self.id = doc_id

    def get(self):
        return _FakeSnap(self.id, self._store.get(self.id), ref=self)

    def set(self, data):
        self._store[self.id] = json.loads(json.dumps(data))

    def delete(self):
        self._store.pop(self.id, None)


class _FakeSubCollection:
    def __init__(self, store_dict):
        self._store = store_dict

    def document(self, doc_id):
        return _FakeSubDocRef(self._store, doc_id)

    def stream(self):
        return [_FakeSnap(k, v, ref=_FakeSubDocRef(self._store, k)) for k, v in list(self._store.items())]


class _FakeDocRef:
    def __init__(self, store_dict, doc_id, subcollections_root=None):
        self._store = store_dict
        self.id = doc_id
        self._subcollections_root = subcollections_root

    def get(self):
        return _FakeSnap(self.id, self._store.get(self.id), ref=self)

    def set(self, data):
        self._store[self.id] = json.loads(json.dumps(data))

    def delete(self):
        self._store.pop(self.id, None)

    def collection(self, name):
        col_map = self._subcollections_root.setdefault((self.id, name), {})
        return _FakeSubCollection(col_map)


class _FakeQuery:
    def __init__(self, store_dict, field, op, value, subcollections_root=None):
        self._store = store_dict
        self._field = field
        self._op = op
        self._value = value
        self._subcollections_root = subcollections_root

    def stream(self):
        out = []
        for did, data in list(self._store.items()):
            if self._op == "==" and data.get(self._field) == self._value:
                out.append(
                    _FakeSnap(
                        did,
                        data,
                        ref=_FakeDocRef(self._store, did, self._subcollections_root),
                    )
                )
        return out


class _FakeCollection:
    def __init__(self, store_dict, subcollections_root=None):
        self._store = store_dict
        self._subcollections_root = subcollections_root

    def document(self, doc_id):
        return _FakeDocRef(self._store, doc_id, self._subcollections_root)

    def stream(self):
        return [
            _FakeSnap(k, v, ref=_FakeDocRef(self._store, k, self._subcollections_root))
            for k, v in list(self._store.items())
        ]

    def where(self, field, op, value):
        return _FakeQuery(self._store, field, op, value, self._subcollections_root)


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
    """Full mock Firestore client supporting .batch() and document subcollections."""

    def __init__(self):
        self._collections = {}
        self._subcollections = {}

    def collection(self, name):
        col = self._collections.setdefault(name, {})
        sub = self._subcollections.setdefault(name, {})
        return _FakeCollection(col, sub)

    def batch(self):
        return _FakeBatch()


class _MinimalDocRefNoSubcol:
    """Minimal DocRef lacking .collection() to test course_blobs fallback."""

    def __init__(self, store_dict, doc_id):
        self._store = store_dict
        self.id = doc_id

    def get(self):
        return _FakeSnap(self.id, self._store.get(self.id), ref=self)

    def set(self, data):
        self._store[self.id] = json.loads(json.dumps(data))

    def delete(self):
        self._store.pop(self.id, None)


class _MinimalCollectionNoSubcol:
    def __init__(self, store_dict):
        self._store = store_dict

    def document(self, doc_id):
        return _MinimalDocRefNoSubcol(self._store, doc_id)

    def stream(self):
        return [_FakeSnap(k, v, ref=_MinimalDocRefNoSubcol(self._store, k)) for k, v in list(self._store.items())]

    def where(self, field, op, value):
        class _Q:
            def __init__(self, s, f, o, v):
                self._s, self._f, self._o, self._v = s, f, o, v

            def stream(self):
                return [
                    _FakeSnap(did, data, ref=_MinimalDocRefNoSubcol(self._s, did))
                    for did, data in list(self._s.items())
                    if self._o == "==" and data.get(self._f) == self._v
                ]

        return _Q(self._store, field, op, value)


class _MinimalFirestoreNoSubcol:
    def __init__(self):
        self._collections = {}

    def collection(self, name):
        return _MinimalCollectionNoSubcol(self._collections.setdefault(name, {}))


def _make_large_sig(idx: int, target_bytes: int = 26_000) -> str:
    prefix = f"data:image/png;base64,SIG{idx:03d}_"
    pad_len = max(0, target_bytes - len(prefix))
    # Deterministic unique payload per student so lossless round-trip is strictly verified
    pattern = f"{idx:03d}ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789+/"
    body = (pattern * ((pad_len // len(pattern)) + 1))[:pad_len]
    return prefix + body


_SMALL_SIG = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _make_large_course_doc(
    cid: str = "c_large_36",
    num_students: int = 36,
    num_acks: int = 36,
    sig_bytes: int = 26_000,
    wf_status: str = "for_dean_approval",
):
    students = []
    acks = []
    for i in range(1, num_students + 1):
        sid = f"2024-{10000 + i}"
        students.append({
            "student_id": sid,
            "last_name": f"Student{i}",
            "first_name": f"First{i}",
            "name": f"Student{i}, First{i}",
            "program_year": "BSEE 3A",
            "email": f"{sid}@usep.edu.ph",
            "scores": {"SA1": 90},
        })
        if i <= num_acks:
            acks.append({
                "student_id": sid,
                "student_name": f"Student{i}, First{i}",
                "email": f"{sid}@usep.edu.ph",
                "signature_data": _make_large_sig(i, sig_bytes),
                "acknowledged_at": "2026-08-20T09:00:00+08:00",
                "comment": f"Ack #{i}",
            })

    tos_data = {"items": [{"co_id": "CLO1", "hours": 6, "total_items": 20}]}
    bp = {
        "metadata": {
            "course_code": "EE 315",
            "course_title": "Power System Analysis",
            "course_description": "Fundamentals of power system analysis.",
            "section": "BSEE 3A",
            "college": "College of Engineering",
            "program_code": "EE",
            "semester_ay": "1st Semester, A.Y. 2026-2027",
            "credit_units": "3.0 Units",
            "syllabus_assessment_activities": [
                {"code": "SA1", "activity": "Exam", "weight_pct": 100, "type": "summative"}
            ],
            "learning_plan_table": [{"week": "Week 1", "topic": "Intro", "hours": 3}],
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
        "students": students,
        "removed_student_ids": [],
        "tos": copy.deepcopy(tos_data),
        "student_acknowledgments": copy.deepcopy(acks),
    }
    content_hash = syllabus_workflow.compute_hash(bp)
    wf_sig_blob = _make_large_sig(901, 35_000)
    return {
        "id": cid,
        "course_id": cid,
        "owner": "faculty_tano",
        "course_code": "EE 315",
        "course_title": "Power System Analysis",
        "section": "BSEE 3A",
        "semester_ay": "1st Semester, A.Y. 2026-2027",
        "tos": copy.deepcopy(tos_data),
        "blueprint": bp,
        "student_acknowledgments": copy.deepcopy(acks),
        "workflow": {
            "status": wf_status,
            "cycle": 1,
            "content_hash": content_hash,
            "submitted_at": "2026-08-18T10:00:00+08:00",
            "step_entered_at": "2026-08-20T10:00:00+08:00",
            "signatures": [
                {"step": "committee_members", "username": "faculty_arenga", "decision": "approved", "signature_data": wf_sig_blob},
                {"step": "committee_chair", "username": "faculty_basan", "decision": "approved", "signature_data": wf_sig_blob},
                {"step": "program_head", "username": "faculty_claro", "decision": "approved", "signature_data": wf_sig_blob},
                {"step": "qa_head", "username": "qahead_ce", "decision": "approved", "signature_data": wf_sig_blob},
            ],
            "history": [],
            "student_acknowledgments": copy.deepcopy(acks),
        },
    }


class TestFirestoreChunkingAndTimezone(unittest.TestCase):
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
                "signature_data": _SMALL_SIG,
                "is_staff": False,
                "must_change_password": False,
                "can_access_faculty_tools": True,
            },
            "dean_cataytay": {
                "username": "dean_cataytay",
                "full_name": "Dr. Joie D. Cataytay",
                "email": "joie.cataytay@usep.edu.ph",
                "role": "dean",
                "workflow_roles": ["faculty", "dean"],
                "college": "College of Engineering",
                "program_codes": ["*"],
                "has_signature": True,
                "signature_data": _SMALL_SIG,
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
        config.USE_FIREBASE = True
        self.fake_fs = _FakeFirestoreClient()
        firebase_persistence.set_firestore_client_for_tests(self.fake_fs)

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

        self.app = flask_app.app
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def tearDown(self):
        config.USE_FIREBASE = self.orig_use_fb
        firebase_persistence.set_firestore_client_for_tests(None)
        for p in reversed(self.patchers):
            p.stop()
        self.tmpdir.cleanup()

    def test_01_deduplication_blob_chunking_and_lossless_rehydration(self):
        """36 students x 26 KB signatures (> 2.8 MB raw) chunk into <500 KB docs and rehydrate losslessly."""
        doc = _make_large_course_doc(cid="c_chunk_36", num_students=36, num_acks=36, sig_bytes=26_000)
        raw_bytes = len(json.dumps(doc).encode("utf-8"))
        self.assertGreater(raw_bytes, 1_500_000)

        firebase_persistence.save_course_to_db(doc)

        # Inspect raw stored Firestore documents
        raw_course = self.fake_fs._collections["courses"]["c_chunk_36"]
        self.assertLess(len(json.dumps(raw_course).encode("utf-8")), 500_000)
        self.assertNotIn("student_acknowledgments", raw_course.get("workflow") or {})
        self.assertNotIn("student_acknowledgments", raw_course.get("blueprint") or {})
        self.assertNotIn("tos", raw_course.get("blueprint") or {})

        chunk_count = raw_course.get("_blob_chunks") or 0
        self.assertGreaterEqual(chunk_count, 2)

        sub_blobs = self.fake_fs._subcollections["courses"].get(("c_chunk_36", "blobs"), {})
        self.assertEqual(len(sub_blobs), chunk_count)
        for cname, cdoc in sub_blobs.items():
            csize = len(json.dumps(cdoc).encode("utf-8"))
            self.assertLess(csize, 500_000, f"{cname} exceeded 500 KB: {csize}")

        # Rehydrate via load_course_from_db & list_all_courses_from_db
        loaded = firebase_persistence.load_course_from_db("c_chunk_36")
        listed = firebase_persistence.list_all_courses_from_db()
        self.assertEqual(len(listed), 1)
        for rehydrated in (loaded, listed[0]):
            self.assertNotIn("_blob_chunks", rehydrated)
            self.assertNotIn("_blob_storage", rehydrated)
            self.assertEqual(len(rehydrated["student_acknowledgments"]), 36)
            for idx, ack in enumerate(rehydrated["student_acknowledgments"], 1):
                self.assertEqual(ack["signature_data"], _make_large_sig(idx, 26_000))
            self.assertEqual(len(rehydrated["workflow"]["student_acknowledgments"]), 36)
            self.assertEqual(len(rehydrated["blueprint"]["student_acknowledgments"]), 36)
            self.assertEqual(rehydrated["blueprint"]["tos"], rehydrated["tos"])
            self.assertEqual(rehydrated["workflow"]["signatures"][0]["signature_data"], _make_large_sig(901, 35_000))

        # Verify stale chunk cleanup when payload shrinks below 500 KB
        small_doc = _make_large_course_doc(cid="c_chunk_36", num_students=5, num_acks=5, sig_bytes=128)
        firebase_persistence.save_course_to_db(small_doc)
        raw_small = self.fake_fs._collections["courses"]["c_chunk_36"]
        self.assertNotIn("_blob_chunks", raw_small)
        self.assertEqual(len(self.fake_fs._subcollections["courses"].get(("c_chunk_36", "blobs"), {})), 0)

        # Verify delete_course_from_db removes chunks too
        firebase_persistence.save_course_to_db(doc)
        self.assertGreater(len(self.fake_fs._subcollections["courses"].get(("c_chunk_36", "blobs"), {})), 0)
        self.assertTrue(firebase_persistence.delete_course_from_db("c_chunk_36"))
        self.assertEqual(len(self.fake_fs._subcollections["courses"].get(("c_chunk_36", "blobs"), {})), 0)

        # Verify fallback to top-level course_blobs when minimal mock lacks DocRef.collection()
        min_fs = _MinimalFirestoreNoSubcol()
        firebase_persistence.set_firestore_client_for_tests(min_fs)
        firebase_persistence.save_course_to_db(doc)
        raw_min = min_fs._collections["courses"]["c_chunk_36"]
        self.assertLess(len(json.dumps(raw_min).encode("utf-8")), 500_000)
        cb_docs = min_fs._collections.get("course_blobs", {})
        self.assertGreaterEqual(len(cb_docs), 2)
        for cdoc in cb_docs.values():
            self.assertLess(len(json.dumps(cdoc).encode("utf-8")), 500_000)
        rehydrated_min = firebase_persistence.load_course_from_db("c_chunk_36")
        self.assertEqual(len(rehydrated_min["student_acknowledgments"]), 36)
        self.assertEqual(rehydrated_min["student_acknowledgments"][35]["signature_data"], _make_large_sig(36, 26_000))

    def test_02_large_course_dean_approve_lock_and_no_reversion(self):
        """Dean approves & locks 36-student chunked course; never reappears in pending or reverts on PUT."""
        cid = "c_0224e2481a"
        doc = _make_large_course_doc(cid=cid, num_students=36, num_acks=36, sig_bytes=26_000, wf_status="for_dean_approval")
        courses_store.save_course_doc(doc)

        dean = self.users_seed["dean_cataytay"]
        faculty = self.users_seed["faculty_tano"]

        with patch("app.current_user", return_value=dean), \
             patch("auth.current_user", return_value=dean), \
             patch("notification_service.notify_syllabus_decision"):
            res_sign = self.client.post(
                f"/api/courses/{cid}/workflow/sign",
                json={"decision": "approve", "remarks": "Approved & Locked", "signature_data": _SMALL_SIG},
            )
        self.assertEqual(res_sign.status_code, 200, res_sign.get_data(as_text=True))
        sign_json = res_sign.get_json()
        self.assertEqual(sign_json["workflow"]["status"], "approved")
        self.assertEqual(sign_json["workflow"]["approval_stage"], "approved")
        self.assertTrue(sign_json["workflow"]["dean_approved"])
        self.assertTrue(sign_json["workflow"]["is_locked"])
        self.assertFalse(sign_json["workflow"]["is_pending"])

        # Verify Firestore courses/<cid> and approval_requests/<cid>
        persisted = firebase_persistence.load_course_from_db(cid)
        self.assertEqual(persisted["status"], "Approved")
        self.assertEqual(persisted["workflow_status"], "approved")
        self.assertEqual(persisted["approval_stage"], "approved")
        self.assertTrue(persisted["dean_approved"])
        self.assertTrue(persisted["is_locked"])
        self.assertTrue(persisted["resolved"])
        self.assertFalse(persisted["is_pending"])
        self.assertEqual(len(persisted["student_acknowledgments"]), 36)

        req_doc = self.fake_fs.collection("approval_requests").document(cid).get().to_dict()
        self.assertIsNotNone(req_doc)
        self.assertEqual(req_doc["status"], "Approved")
        self.assertEqual(req_doc["workflow_status"], "approved")
        self.assertEqual(req_doc["approval_stage"], "approved")
        self.assertFalse(req_doc["is_pending"])
        self.assertTrue(req_doc["resolved"])
        self.assertTrue(req_doc["dean_approved"])
        self.assertTrue(req_doc["is_locked"])

        # GET /api/workflow/requests permanently excludes it from pending_action_for_me
        with patch("app.current_user", return_value=dean), \
             patch("auth.current_user", return_value=dean):
            res_req = self.client.get("/api/workflow/requests")
        self.assertEqual(res_req.status_code, 200)
        req_data = res_req.get_json()
        self.assertNotIn(cid, [c["id"] for c in req_data["pending_action_for_me"]])
        inst = {c["id"]: c for c in req_data["institutional_requests"]}
        self.assertIn(cid, inst)
        self.assertFalse(inst[cid]["user_can_act"])

        # Subsequent PUT /api/courses/<cid> with stale workflow never reverts
        stale_bp = copy.deepcopy(persisted["blueprint"])
        stale_bp["metadata"]["course_title"] = "Tampered Title"
        with patch("app.current_user", return_value=faculty), \
             patch("auth.current_user", return_value=faculty):
            res_put = self.client.put(
                f"/api/courses/{cid}",
                json={
                    "blueprint": stale_bp,
                    "workflow": {"status": "for_dean_approval", "approval_stage": "for_dean_approval", "is_pending": True},
                    "approval_stage": "for_dean_approval",
                    "is_pending": True,
                    "dean_approved": False,
                    "is_locked": False,
                },
            )
        self.assertEqual(res_put.status_code, 200)
        reloaded = courses_store.find_course(cid)
        self.assertEqual(reloaded["workflow"]["status"], "approved")
        self.assertEqual(reloaded["approval_stage"], "approved")
        self.assertTrue(reloaded["dean_approved"])
        self.assertTrue(reloaded["is_locked"])
        self.assertEqual(reloaded["blueprint"]["metadata"]["course_title"], "Power System Analysis")

    def test_03_db_failure_not_swallowed_and_no_retroactive_email_spam(self):
        """DB write failures return 500 (never fake 200) and retroactive poll failure sends zero emails."""
        cid_sign = "c_fail_sign"
        doc_sign = _make_large_course_doc(cid=cid_sign, num_students=5, num_acks=5, sig_bytes=128, wf_status="for_dean_approval")
        courses_store.save_course_doc(doc_sign)

        dean = self.users_seed["dean_cataytay"]
        with patch("app.current_user", return_value=dean), \
             patch("auth.current_user", return_value=dean), \
             patch("db_persistence.save_course_to_db", side_effect=RuntimeError("400 Document too large")), \
             patch("notification_service.notify_syllabus_decision") as mock_notify_dec:
            res_sign = self.client.post(
                f"/api/courses/{cid_sign}/workflow/sign",
                json={"decision": "approve", "remarks": "Approve", "signature_data": _SMALL_SIG},
            )
        self.assertEqual(res_sign.status_code, 500)
        mock_notify_dec.assert_not_called()

        # Student acknowledgment POST also surfaces 500 and never notifies if DB write fails
        cid_ack = "c_fail_ack"
        doc_ack = _make_large_course_doc(cid=cid_ack, num_students=5, num_acks=3, sig_bytes=128, wf_status="for_student_acknowledgment")
        courses_store.save_course_doc(doc_ack)
        faculty = self.users_seed["faculty_tano"]
        with patch("app.current_user", return_value=faculty), \
             patch("auth.current_user", return_value=faculty), \
             patch("db_persistence.save_course_to_db", side_effect=RuntimeError("400 Document too large")), \
             patch("notification_service.notify_syllabus_forwarded") as mock_notify_fwd:
            res_ack = self.client.post(
                f"/api/courses/{cid_ack}/student-acknowledgment",
                json={"student_id": "2024-10004", "student_name": "Student4, First4", "signature_data": _SMALL_SIG},
            )
        self.assertEqual(res_ack.status_code, 500)
        mock_notify_fwd.assert_not_called()

        # Retroactive 80% poll on GET /api/workflow/requests catches DB error safely without spamming emails
        cid_retro = "c_retro_fail_nospam"
        doc_retro = _make_large_course_doc(cid=cid_retro, num_students=5, num_acks=4, sig_bytes=128, wf_status="for_student_acknowledgment")
        firebase_persistence.save_course_to_db(doc_retro)

        with patch("app.current_user", return_value=dean), \
             patch("auth.current_user", return_value=dean), \
             patch("db_persistence.save_course_to_db", side_effect=RuntimeError("400 Document too large")), \
             patch("notification_service.notify_syllabus_forwarded") as mock_notify_poll:
            res_req = self.client.get("/api/workflow/requests")
        self.assertEqual(res_req.status_code, 200)
        mock_notify_poll.assert_not_called()

    def test_04_asia_manila_timestamps_and_queue_age_safety(self):
        """All workflow/audit/ack timestamps use +08:00 and get_queue_age handles mixed formats safely."""
        self.assertIn("+08:00", time_utils.now_iso())
        self.assertIn("+08:00", syllabus_workflow._now())

        doc = _make_large_course_doc(cid="c_tz_test", num_students=5, num_acks=5, sig_bytes=128, wf_status="for_dean_approval")
        courses_store.save_course_doc(doc)
        self.assertIn("+08:00", doc["updated_at"])

        dean = self.users_seed["dean_cataytay"]
        faculty = self.users_seed["faculty_tano"]

        with patch("app.current_user", return_value=dean), \
             patch("auth.current_user", return_value=dean), \
             patch("notification_service.notify_syllabus_decision"):
            res_sign = self.client.post(
                "/api/courses/c_tz_test/workflow/sign",
                json={"decision": "approve", "remarks": "Approved", "signature_data": _SMALL_SIG},
            )
        self.assertEqual(res_sign.status_code, 200)
        wf = res_sign.get_json()["workflow"]
        self.assertIn("+08:00", wf["dean_approved_at"])
        self.assertIn("+08:00", wf["approved_at"])
        self.assertTrue(all("+08:00" in h["at"] for h in wf["history"]))

        # Student ack endpoint timestamp uses +08:00
        doc_ack = _make_large_course_doc(cid="c_tz_ack", num_students=5, num_acks=1, sig_bytes=128, wf_status="for_student_acknowledgment")
        courses_store.save_course_doc(doc_ack)
        with patch("app.current_user", return_value=faculty), \
             patch("auth.current_user", return_value=faculty):
            res_ack = self.client.post(
                "/api/courses/c_tz_ack/student-acknowledgment",
                json={"student_id": "2024-10002", "student_name": "Student2, First2", "signature_data": _SMALL_SIG},
            )
        self.assertEqual(res_ack.status_code, 200)
        acks = res_ack.get_json()["acknowledgments"]
        s2_ack = next(a for a in acks if a["student_id"] == "2024-10002")
        self.assertIn("+08:00", s2_ack["acknowledged_at"])

        # get_queue_age safely handles naive, Z, and +08:00 timestamps without TypeError
        for ts in ("2026-11-20T08:00:00", "2026-11-20T00:00:00Z", "2026-11-20T08:00:00+08:00"):
            q_doc = {"workflow": {"status": "for_dean_approval", "step_entered_at": ts}}
            age = syllabus_workflow.get_queue_age(q_doc)
            self.assertIsInstance(age["days_in_queue"], float)


if __name__ == "__main__":
    unittest.main()
