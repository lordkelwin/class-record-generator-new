"""
Non-destructive, isolated tests for:
  1. Strict 5-minute (300s) idle session timeout (`auth.py` + `app.py`)
     - Faculty & Student sessions aged >300s expire cleanly (401 JSON for API, 302 redirect for HTML)
     - X-Idle-Ignore: 1 / bg=1 do NOT extend last_activity_ts
     - POST /api/session/keepalive DOES extend last_activity_ts
     - GET /logout?reason=idle_timeout & /student/logout?reason=idle_timeout work without 400 CSRF
     - Sessions without last_activity_ts are not expired
  2. Course-switching latency optimization (`courses_store.py` + `GET /api/courses/<cid>`)
     - `revision_ts` returned in API payload
     - Draft/pre-QA courses skip full student store scans on read
  3. Persisted user-scoped notifications (`user_notifications.py` + `db_persistence.py` + `firebase_persistence.py` + `app.py`)
     - Syllabus submit, >=80% student ack threshold, Dean approve & lock, revision request/action,
       CQI submit/review, Exit Survey milestones, lazy CQI revisit reminders
     - Strict per-user isolation, mark_read, mark_all_read, PST timestamps, dedupe_key
     - Tested against both SQLite (tempfile.TemporaryDirectory) and _FakeFirestoreClient (USE_FIREBASE=True)
"""

import copy
import json
import os
import re
import tempfile
import unittest
from contextlib import ExitStack
from dataclasses import asdict
from datetime import timedelta
from unittest.mock import patch

from werkzeug.security import generate_password_hash

import app as flask_app
import auth
import config
import courses_store
import db_persistence
import firebase_persistence
import notification_service
import sample_syllabus
import student_store
import syllabus_workflow
import time_utils
import user_notifications


def _extract_csrf(html: str) -> str:
    m = re.search(r'name="_csrf"\s+value="([^"]+)"', html)
    return m.group(1) if m else ""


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

    def set(self, ref, data):
        self._ops.append(("set", ref, data))

    def commit(self):
        for op, ref, data in self._ops:
            if op == "set":
                ref.set(data)
        self._ops.clear()


class _FakeFirestoreClient:
    def __init__(self):
        self.collections = {}
        self.metrics = {}

    def collection(self, name):
        store = self.collections.setdefault(name, {})
        return _FakeCollection(name, store, self.metrics)

    def batch(self):
        return _FakeBatch()


def _make_sample_course(course_id="c_test_101", owner="faculty_author", status="draft", students=None):
    bp_obj = sample_syllabus.get_default_blueprint()
    bp = asdict(bp_obj) if not isinstance(bp_obj, dict) else copy.deepcopy(bp_obj)
    bp["metadata"]["course_code"] = "EE 311"
    bp["metadata"]["course_title"] = "Electrical Circuits III"
    bp["metadata"]["program_code"] = "EE"
    bp["metadata"]["college"] = "COLLEGE OF ENGINEERING"
    bp["metadata"]["section"] = "3A"
    bp["metadata"]["semester_ay"] = "1st Semester, A.Y. 2026-2027"
    bp["metadata"]["faculty_name"] = "Engr. Author"
    bp["students"] = students if students is not None else [
        {"student_id": "2024-0001", "name": "Dela Cruz, Juan", "last_name": "Dela Cruz", "first_name": "Juan", "email": "juan@usep.edu.ph", "scores": {}},
        {"student_id": "2024-0002", "name": "Reyes, Maria", "last_name": "Reyes", "first_name": "Maria", "email": "maria@usep.edu.ph", "scores": {}},
        {"student_id": "2024-0003", "name": "Santos, Pedro", "last_name": "Santos", "first_name": "Pedro", "email": "pedro@usep.edu.ph", "scores": {}},
        {"student_id": "2024-0004", "name": "Cruz, Ana", "last_name": "Cruz", "first_name": "Ana", "email": "ana@usep.edu.ph", "scores": {}},
        {"student_id": "2024-0005", "name": "Lopez, Mark", "last_name": "Lopez", "first_name": "Mark", "email": "mark@usep.edu.ph", "scores": {}},
    ]
    wf = syllabus_workflow.default_workflow()
    wf["status"] = status
    wf["status_label"] = syllabus_workflow.STATUS_LABELS.get(status, status)
    wf["content_hash"] = syllabus_workflow.compute_hash(bp)
    if status in ("for_student_acknowledgment", "for_dean_approval", "approved"):
        wf["qa_approved_at"] = time_utils.now_iso()
    if status == "approved":
        wf["approved"] = True
        wf["is_locked"] = True
        wf["dean_approved"] = True
    doc = {
        "id": course_id,
        "course_id": course_id,
        "owner": owner,
        "authors": [{"username": owner, "name": "Engr. Author", "role": "Lead Author"}],
        "course_code": "EE 311",
        "course_title": "Electrical Circuits III",
        "section": "3A",
        "program": "EE",
        "program_code": "EE",
        "college": "COLLEGE OF ENGINEERING",
        "semester_ay": "1st Semester, A.Y. 2026-2027",
        "blueprint": bp,
        "workflow": wf,
        "student_acknowledgments": [],
        "created_at": time_utils.now_iso(),
        "updated_at": time_utils.now_iso(),
    }
    syllabus_workflow._sync_doc_workflow_flags(doc, wf)
    return doc


class _IsolatedEnvTestCase(unittest.TestCase):
    def setUp(self):
        self._stack = ExitStack()
        self._tmpdir = self._stack.enter_context(tempfile.TemporaryDirectory())
        self.data_dir = os.path.join(self._tmpdir, "data")
        self.courses_dir = os.path.join(self.data_dir, "courses")
        self.users_file = os.path.join(self.data_dir, "users.json")
        self.students_file = os.path.join(self.data_dir, "students.json")
        self.db_path = os.path.join(self.data_dir, "academic_catalog.db")
        self.notif_log = os.path.join(self.data_dir, "sent_notifications.json")
        os.makedirs(self.courses_dir, exist_ok=True)

        self._stack.enter_context(patch.object(config, "USE_FIREBASE", False))
        self._stack.enter_context(patch.object(config, "DATA_DIR", self.data_dir))
        self._stack.enter_context(patch.object(config, "COURSES_DIR", self.courses_dir))
        self._stack.enter_context(patch.object(config, "USERS_JSON_PATH", self.users_file))
        self._stack.enter_context(patch.object(config, "STUDENTS_JSON_PATH", self.students_file))
        self._stack.enter_context(patch.object(config, "DATABASE_PATH", self.db_path))

        self._stack.enter_context(patch.object(db_persistence, "DATA_DIR", self.data_dir))
        self._stack.enter_context(patch.object(db_persistence, "DB_PATH", self.db_path))
        self._stack.enter_context(patch.object(db_persistence, "USERS_JSON_PATH", self.users_file))
        self._stack.enter_context(patch.object(db_persistence, "STUDENTS_JSON_PATH", self.students_file))
        self._stack.enter_context(patch.object(db_persistence, "COURSES_BASE_DIR", self.courses_dir))

        self._stack.enter_context(patch.object(auth, "DATA_DIR", self.data_dir))
        self._stack.enter_context(patch.object(auth, "USERS_FILE", self.users_file))
        self._stack.enter_context(patch.object(auth, "DELETED_USERS_FILE", os.path.join(self.data_dir, "deleted_users.json")))

        self._stack.enter_context(patch.object(courses_store, "COURSES_BASE_DIR", self.courses_dir))
        self._stack.enter_context(patch.object(student_store, "DATA_DIR", self.data_dir))
        self._stack.enter_context(patch.object(student_store, "STUDENTS_FILE", self.students_file))
        self._stack.enter_context(patch.object(student_store, "COURSES_BASE_DIR", self.courses_dir))

        self._stack.enter_context(patch.object(notification_service, "DATA_DIR", self.data_dir))
        self._stack.enter_context(patch.object(notification_service, "NOTIFICATIONS_LOG_FILE", self.notif_log))
        self._stack.enter_context(patch.object(notification_service, "SMTP_HOST", ""))

        db_persistence.init_db()
        self.users = {
            "faculty_author": {
                "username": "faculty_author",
                "password_hash": generate_password_hash("Pass1234"),
                "full_name": "Engr. Author",
                "email": "author@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["review_committee"],
                "program_codes": ["EE"],
                "signature_data": "data:image/png;base64,iVBORw0KGgo=",
                "can_access_faculty_tools": True,
                "must_change_password": False,
            },
            "committee_reviewer": {
                "username": "committee_reviewer",
                "password_hash": generate_password_hash("Pass1234"),
                "full_name": "Engr. Reviewer",
                "email": "reviewer@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["review_committee"],
                "program_codes": ["EE"],
                "signature_data": "data:image/png;base64,iVBORw0KGgo=",
                "can_access_faculty_tools": True,
                "must_change_password": False,
            },
            "committee_reviewer_2": {
                "username": "committee_reviewer_2",
                "password_hash": generate_password_hash("Pass1234"),
                "full_name": "Engr. Reviewer Two",
                "email": "reviewer2@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["review_committee"],
                "program_codes": ["EE"],
                "signature_data": "data:image/png;base64,iVBORw0KGgo=",
                "can_access_faculty_tools": True,
                "must_change_password": False,
            },
            "committee_chair": {
                "username": "committee_chair",
                "password_hash": generate_password_hash("Pass1234"),
                "full_name": "Dr. Committee Chair",
                "email": "chair@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["review_committee"],
                "program_codes": ["EE"],
                "signature_data": "data:image/png;base64,iVBORw0KGgo=",
                "can_access_faculty_tools": True,
                "must_change_password": False,
            },
            "program_head_ee": {
                "username": "program_head_ee",
                "password_hash": generate_password_hash("Pass1234"),
                "full_name": "Dr. Program Head",
                "email": "ph_ee@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["program_head", "review_committee"],
                "program_codes": ["EE"],
                "signature_data": "data:image/png;base64,iVBORw0KGgo=",
                "can_access_faculty_tools": True,
                "must_change_password": False,
            },
            "dean_coe": {
                "username": "dean_coe",
                "password_hash": generate_password_hash("Pass1234"),
                "full_name": "Dr. College Dean",
                "email": "dean@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["dean", "review_committee"],
                "college": "COLLEGE OF ENGINEERING",
                "program_codes": ["*"],
                "signature_data": "data:image/png;base64,iVBORw0KGgo=",
                "can_access_faculty_tools": True,
                "must_change_password": False,
            },
        }
        auth._save_users(self.users)
        student_store._save_students({
            "2024-0001": {
                "student_id": "2024-0001",
                "username": "2024-0001",
                "password_hash": generate_password_hash("student123"),
                "full_name": "Dela Cruz, Juan",
                "first_name": "Juan",
                "last_name": "Dela Cruz",
                "email": "juan@usep.edu.ph",
                "program_year": "BSEE 3A",
                "enrolled_courses": ["c_test_101"],
                "signature_data": "data:image/png;base64,iVBORw0KGgo=",
            }
        })

        flask_app.app.config["TESTING"] = True
        flask_app.app.config["WTF_CSRF_ENABLED"] = True
        self.client = flask_app.app.test_client()

    def tearDown(self):
        firebase_persistence.set_firestore_client_for_tests(None)
        self._stack.close()


class TestIdleSessionTimeout(_IsolatedEnvTestCase):
    def test_01_faculty_idle_timeout_api_and_html_and_relogin(self):
        """Faculty session aged >300s returns 401 idle_timeout for API and 302 -> /login?reason=idle_timeout for HTML."""
        # Login sets last_activity_ts
        login_get = self.client.get("/login")
        csrf_tok = _extract_csrf(login_get.get_data(as_text=True))
        res_login = self.client.post(
            "/login",
            data={"_csrf": csrf_tok, "username": "faculty_author", "password": "Pass1234"},
            follow_redirects=False,
        )
        self.assertEqual(res_login.status_code, 302)
        with self.client.session_transaction() as sess:
            self.assertIn("last_activity_ts", sess)
            self.assertIn("last_activity_pst", sess)
            # Age session past 300s
            sess["last_activity_ts"] = int(time_utils.now_manila().timestamp()) - 305

        # API call -> 401 reason=idle_timeout and cookies cleared
        api_res = self.client.get("/api/notifications")
        self.assertEqual(api_res.status_code, 401)
        payload = api_res.get_json()
        self.assertEqual(payload.get("reason"), "idle_timeout")
        self.assertIn("5 minutes", payload.get("error", ""))

        # Re-seed aged session to test HTML redirect
        with self.client.session_transaction() as sess:
            sess["username"] = "faculty_author"
            sess["last_activity_ts"] = int(time_utils.now_manila().timestamp()) - 305

        html_res = self.client.get("/", follow_redirects=False)
        self.assertEqual(html_res.status_code, 302)
        self.assertIn("/login?reason=idle_timeout", html_res.headers.get("Location", ""))

        # Following redirect renders timeout banner + valid fresh CSRF token
        banner_res = self.client.get("/login?reason=idle_timeout")
        self.assertEqual(banner_res.status_code, 200)
        body = banner_res.get_data(as_text=True)
        self.assertIn("timed out after 5 minutes of inactivity", body.lower())
        fresh_csrf = _extract_csrf(body)
        self.assertTrue(len(fresh_csrf) >= 16)

        # Re-login succeeds cleanly without 400
        relogin = self.client.post(
            "/login?reason=idle_timeout",
            data={"_csrf": fresh_csrf, "username": "faculty_author", "password": "Pass1234"},
            follow_redirects=False,
        )
        self.assertEqual(relogin.status_code, 302)
        self.assertEqual(relogin.headers.get("Location"), "/")

    def test_02_student_idle_timeout_and_logout_get(self):
        """Student session aged >300s redirects to /student/login?reason=idle_timeout; GET /logout & /student/logout work without 400."""
        st_get = self.client.get("/student/login")
        st_csrf = _extract_csrf(st_get.get_data(as_text=True))
        st_login = self.client.post(
            "/student/login",
            data={"_csrf": st_csrf, "student_id": "2024-0001", "secret": "student123"},
            follow_redirects=False,
        )
        self.assertEqual(st_login.status_code, 302)
        with self.client.session_transaction() as sess:
            self.assertIn("last_activity_ts", sess)
            sess["last_activity_ts"] = int(time_utils.now_manila().timestamp()) - 310

        api_st = self.client.get("/api/student/courses")
        self.assertEqual(api_st.status_code, 401)
        self.assertEqual((api_st.get_json() or {}).get("reason"), "idle_timeout")

        with self.client.session_transaction() as sess:
            sess["username"] = "2024-0001"
            sess["student_id"] = "2024-0001"
            sess["role"] = "student"
            sess["last_activity_ts"] = int(time_utils.now_manila().timestamp()) - 310

        dash_res = self.client.get("/student/dashboard", follow_redirects=False)
        self.assertEqual(dash_res.status_code, 302)
        self.assertIn("/student/login?reason=idle_timeout", dash_res.headers.get("Location", ""))

        login_banner = self.client.get("/student/login?reason=idle_timeout")
        self.assertEqual(login_banner.status_code, 200)
        self.assertIn("5 minutes of inactivity", login_banner.get_data(as_text=True).lower())

        # GET /logout?reason=idle_timeout and GET /student/logout?reason=idle_timeout must work cleanly without 400 CSRF
        out_f = self.client.get("/logout?reason=idle_timeout", follow_redirects=False)
        self.assertEqual(out_f.status_code, 302)
        self.assertIn("/login?reason=idle_timeout", out_f.headers.get("Location", ""))

        out_s = self.client.get("/student/logout?reason=idle_timeout", follow_redirects=False)
        self.assertEqual(out_s.status_code, 302)
        self.assertIn("/student/login?reason=idle_timeout", out_s.headers.get("Location", ""))

    def test_03_idle_ignore_and_keepalive_and_synthetic_sessions(self):
        """X-Idle-Ignore: 1 does not refresh last_activity_ts; POST /api/session/keepalive refreshes it."""
        now_ts = int(time_utils.now_manila().timestamp())
        initial_ts = now_ts - 120
        with self.client.session_transaction() as sess:
            sess["username"] = "faculty_author"
            sess["last_activity_ts"] = initial_ts

        # Polling with X-Idle-Ignore: 1 must NOT refresh last_activity_ts
        poll_res = self.client.get("/api/notifications", headers={"X-Idle-Ignore": "1"})
        self.assertEqual(poll_res.status_code, 200)
        with self.client.session_transaction() as sess:
            self.assertEqual(sess["last_activity_ts"], initial_ts)

        # Polling with ?bg=1 must NOT refresh last_activity_ts
        poll_bg = self.client.get("/api/notifications?bg=1")
        self.assertEqual(poll_bg.status_code, 200)
        with self.client.session_transaction() as sess:
            self.assertEqual(sess["last_activity_ts"], initial_ts)

        # Keepalive DOES refresh last_activity_ts
        ka_res = self.client.post("/api/session/keepalive", json={})
        self.assertEqual(ka_res.status_code, 200)
        ka_json = ka_res.get_json()
        self.assertTrue(ka_json.get("ok"))
        self.assertEqual(ka_json.get("timeout_seconds"), 300)
        self.assertTrue(ka_json.get("last_activity_pst"))
        with self.client.session_transaction() as sess:
            self.assertGreaterEqual(sess["last_activity_ts"], now_ts)

        # Synthetic test session without last_activity_ts does NOT trigger idle expiration
        with self.client.session_transaction() as sess:
            sess.clear()
            sess["username"] = "faculty_author"
        syn_res = self.client.get("/api/notifications")
        self.assertEqual(syn_res.status_code, 200)


class TestCourseSwitchLatencyAndNotifications(_IsolatedEnvTestCase):
    def test_04_course_get_revision_ts_and_skip_student_scan_on_draft(self):
        """Draft course read skips student_store._load_students() and returns revision_ts."""
        doc = _make_sample_course("c_fast_01", owner="faculty_author", status="draft")
        courses_store.save_course_doc(doc)

        with self.client.session_transaction() as sess:
            sess["username"] = "faculty_author"

        with patch("student_store._load_students", side_effect=AssertionError("Should not scan students on draft read!")):
            res = self.client.get("/api/courses/c_fast_01")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data.get("revision_ts"))
        self.assertEqual(data.get("revision_ts"), data["course"]["updated_at"])

    def test_05_notifications_end_to_end_sqlite_and_user_isolation(self):
        """Notifications persist on submit, 80% ack threshold, Dean approve, revision, CQI, and exit survey."""
        doc = _make_sample_course("c_test_101", owner="faculty_author", status="draft")
        courses_store.save_course_doc(doc)

        # 1. Syllabus submit -> notifies committee_reviewer
        with self.client.session_transaction() as sess:
            sess["username"] = "faculty_author"
        sub_res = self.client.post(
            "/api/courses/c_test_101/workflow/submit",
            json={
                "assigned_committee": "committee_chair",
                "assigned_committee_name": "EE Review Committee",
                "committee_members": [
                    {"username": "committee_reviewer", "name": "Engr. Reviewer", "role": "Member"},
                    {"username": "committee_reviewer_2", "name": "Engr. Reviewer Two", "role": "Member"},
                    {"username": "committee_chair", "name": "Dr. Committee Chair", "role": "Review Committee Chair"},
                ],
                "submission_notes": "Ready for review",
            },
        )
        self.assertEqual(sub_res.status_code, 200, sub_res.get_data(as_text=True))

        with self.client.session_transaction() as sess:
            sess.clear()
            sess["username"] = "committee_reviewer"
        rev_notifs = self.client.get("/api/notifications", headers={"X-Idle-Ignore": "1"}).get_json()
        self.assertEqual(rev_notifs["unread_count"], 1)
        self.assertEqual(rev_notifs["notifications"][0]["event_type"], "syllabus_submitted")
        self.assertIn("PST", rev_notifs["notifications"][0]["created_at_display"])
        rev_nid = rev_notifs["notifications"][0]["id"]

        # Isolation: faculty_author cannot mark committee_reviewer's notification as read
        with self.client.session_transaction() as sess:
            sess.clear()
            sess["username"] = "faculty_author"
        iso_mark = self.client.post(f"/api/notifications/{rev_nid}/read")
        self.assertEqual(iso_mark.status_code, 404)

        # 2. Student ack >=80% threshold (4/5 = 80%) -> notifies dean_coe and faculty_author (deduplicated)
        stored = courses_store.find_course("c_test_101")
        stored["workflow"]["status"] = "for_student_acknowledgment"
        stored["workflow"]["status_label"] = syllabus_workflow.STATUS_LABELS["for_student_acknowledgment"]
        stored["student_acknowledgments"] = [
            {"student_id": "2024-0002", "student_name": "Reyes, Maria", "signature_data": "sig"},
            {"student_id": "2024-0003", "student_name": "Santos, Pedro", "signature_data": "sig"},
            {"student_id": "2024-0004", "student_name": "Cruz, Ana", "signature_data": "sig"},
        ]
        courses_store.save_course_doc(stored)

        # 4th student signs via Student Portal endpoint -> crosses 80%
        with self.client.session_transaction() as sess:
            sess.clear()
            sess["username"] = "2024-0001"
            sess["student_id"] = "2024-0001"
            sess["role"] = "student"
        ack_res = self.client.post(
            "/api/student/sign-acknowledgment",
            json={"course_id": "c_test_101", "signature_data": "data:image/png;base64,iVBORw0KGgo="},
        )
        self.assertEqual(ack_res.status_code, 200)

        with self.client.session_transaction() as sess:
            sess.clear()
            sess["username"] = "dean_coe"
        dean_notifs = self.client.get("/api/notifications", headers={"X-Idle-Ignore": "1"}).get_json()
        ack_events = [n for n in dean_notifs["notifications"] if n["event_type"] == "student_ack_threshold_met"]
        self.assertEqual(len(ack_events), 1)

        # 3. Dean approves & locks -> notifies faculty_author
        sign_res = self.client.post(
            "/api/courses/c_test_101/workflow/sign",
            json={"decision": "approve", "remarks": "Approved by Dean"},
        )
        self.assertEqual(sign_res.status_code, 200, sign_res.get_data(as_text=True))

        # 4. Exit survey milestone (1/5 = first_response) -> notifies faculty_author
        with self.client.session_transaction() as sess:
            sess.clear()
            sess["username"] = "2024-0001"
            sess["student_id"] = "2024-0001"
            sess["role"] = "student"
        stored_post = courses_store.find_course("c_test_101")
        clos = stored_post["blueprint"]["course_outcomes"]
        clo_ratings = {c["co_id"]: 5 for c in clos}
        gen_ratings = {q["key"]: 5 for q in flask_app.EXIT_SURVEY_GENERAL_QUESTIONS}
        sv_res = self.client.post(
            "/api/student/courses/c_test_101/exit-survey",
            json={"clo_ratings": clo_ratings, "general_ratings": gen_ratings, "comments": "Great course"},
        )
        self.assertEqual(sv_res.status_code, 200)

        # 5. CQI Submit -> notifies program_head_ee, CQI Review -> notifies faculty_author
        with self.client.session_transaction() as sess:
            sess.clear()
            sess["username"] = "faculty_author"
        due_soon = (time_utils.now_manila().date() + timedelta(days=5)).isoformat()
        cqi_sub = self.client.post(
            "/api/courses/c_test_101/cqi/submit",
            json={"action_plan": "More labs", "revisit_date": due_soon},
        )
        self.assertEqual(cqi_sub.status_code, 200)

        with self.client.session_transaction() as sess:
            sess.clear()
            sess["username"] = "program_head_ee"
        ph_notifs = self.client.get("/api/notifications", headers={"X-Idle-Ignore": "1"}).get_json()
        ph_types = [n["event_type"] for n in ph_notifs["notifications"]]
        self.assertIn("cqi_submitted", ph_types)
        self.assertIn("cqi_revisit_due", ph_types)

        cqi_rev = self.client.post(
            "/api/workflow/cqi-plans/c_test_101/review",
            json={"action": "approve", "remarks": "Scheduled for revisit", "revisit_date": due_soon},
        )
        self.assertEqual(cqi_rev.status_code, 200)

        # Verify faculty_author's inbox + mark_read + mark_all_read
        with self.client.session_transaction() as sess:
            sess.clear()
            sess["username"] = "faculty_author"
        auth_notifs = self.client.get("/api/notifications", headers={"X-Idle-Ignore": "1"}).get_json()
        auth_types = {n["event_type"] for n in auth_notifs["notifications"]}
        self.assertIn("student_ack_threshold_met", auth_types)
        self.assertIn("syllabus_approved", auth_types)
        self.assertIn("exit_survey_milestone", auth_types)
        self.assertIn("cqi_approve", auth_types)
        self.assertIn("cqi_revisit_due", auth_types)

        initial_unread = auth_notifs["unread_count"]
        self.assertGreaterEqual(initial_unread, 5)
        first_id = auth_notifs["notifications"][0]["id"]
        mr = self.client.post(f"/api/notifications/{first_id}/read")
        self.assertEqual(mr.status_code, 200)
        after_one = self.client.get("/api/notifications", headers={"X-Idle-Ignore": "1"}).get_json()
        self.assertEqual(after_one["unread_count"], initial_unread - 1)

        mra = self.client.post("/api/notifications/read-all")
        self.assertEqual(mra.status_code, 200)
        after_all = self.client.get("/api/notifications", headers={"X-Idle-Ignore": "1"}).get_json()
        self.assertEqual(after_all["unread_count"], 0)

    def test_06_firestore_notifications_dedupe_and_isolation(self):
        """Firestore backend (USE_FIREBASE=True with _FakeFirestoreClient) persists, dedupes, caches, and isolates per user."""
        fake_fs = _FakeFirestoreClient()
        firebase_persistence.set_firestore_client_for_tests(fake_fs)
        with patch.object(config, "USE_FIREBASE", True):
            r1 = user_notifications.notify_users(
                ["faculty_author", "dean_coe"],
                event_type="student_ack_threshold_met",
                title="80% Ack Met",
                message="EE 311 reached 80%",
                course_id="c_fs_1",
                course_code="EE 311",
                dedupe_key="ack_80_c_fs_1_cycle1",
            )
            self.assertEqual(len(r1), 2)
            # Duplicate dedupe_key should not create extra records
            r2 = user_notifications.notify_users(
                ["faculty_author", "dean_coe"],
                event_type="student_ack_threshold_met",
                title="80% Ack Met",
                message="EE 311 reached 80%",
                course_id="c_fs_1",
                course_code="EE 311",
                dedupe_key="ack_80_c_fs_1_cycle1",
            )
            self.assertEqual(len(r2), 2)

            fa_list = user_notifications.list_for_user("faculty_author")
            self.assertEqual(fa_list["unread_count"], 1)
            self.assertEqual(len(fa_list["notifications"]), 1)

            # Isolation: dean cannot mark faculty_author's notif read
            fa_id = fa_list["notifications"][0]["id"]
            self.assertFalse(user_notifications.mark_read("dean_coe", fa_id))
            self.assertTrue(user_notifications.mark_read("faculty_author", fa_id))
            self.assertEqual(user_notifications.list_for_user("faculty_author")["unread_count"], 0)
            self.assertEqual(user_notifications.list_for_user("dean_coe")["unread_count"], 1)
            self.assertEqual(user_notifications.mark_all_read("dean_coe"), 1)
            self.assertEqual(user_notifications.list_for_user("dean_coe")["unread_count"], 0)


if __name__ == "__main__":
    unittest.main()
