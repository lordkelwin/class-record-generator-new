"""
Non-destructive, isolated tests for:
  1. Institutional Google Sign-In (@usep.edu.ph) in auth.py
     - firebase_admin.auth.verify_id_token verification & Identity Toolkit REST fallback
     - Rejects non-USeP domains (@gmail.com, @fakeusep.edu.ph) & unverified emails (403)
     - Rejects unprovisioned @usep.edu.ph emails (403)
     - Accepts provisioned faculty @usep.edu.ph and establishes tracked session
  2. Concurrent multi-device session tracking & remote revocation
     - Local JSON storage in tempfile.TemporaryDirectory() (USE_FIREBASE=false)
     - Cloud Firestore active_sessions CRUD with mocked _FakeFirestoreClient (USE_FIREBASE=true)
     - Multi-device detection (other_active_count == 1)
     - POST /api/auth/sessions/revoke-others revokes Device 1 (401 signed_out_elsewhere) while Device 2 stays valid
     - Logout cleans up session record
     - Student session access to /api/auth/sessions
     - Auto-pruning of stale sessions older than active_window_sec
"""

import json
import os
import re
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

from werkzeug.security import generate_password_hash

import app as flask_app
import auth
import config
import firebase_persistence
import session_tracker
import time_utils


def _extract_csrf(html: str) -> str:
    m = re.search(r'name="_csrf"\s+value="([^"]+)"', html)
    return m.group(1) if m else ""


def _mock_firebase_admin(return_value=None, side_effect=None):
    fake_fb = types.ModuleType("firebase_admin")
    fake_fb._apps = ["default-app"]
    fake_fb.initialize_app = MagicMock()
    fake_auth = types.ModuleType("firebase_admin.auth")
    fake_auth.verify_id_token = MagicMock(return_value=return_value, side_effect=side_effect)
    fake_fb.auth = fake_auth
    return patch.dict(sys.modules, {"firebase_admin": fake_fb, "firebase_admin.auth": fake_auth})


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

    def where(self, field, op, value):
        return _FakeQuery(self._store, field, op, value)

    def stream(self):
        return [
            _FakeSnap(did, data, ref=_FakeDocRef(self._store, did))
            for did, data in list(self._store.items())
        ]


class _FakeBatch:
    def __init__(self):
        self._ops = []

    def set(self, ref, data):
        self._ops.append((ref, data))

    def commit(self):
        for ref, data in self._ops:
            ref.set(data)
        self._ops.clear()


class _FakeFirestoreClient:
    def __init__(self):
        self.collections = {}

    def collection(self, name):
        return _FakeCollection(self.collections.setdefault(name, {}))

    def batch(self):
        return _FakeBatch()


class TestGoogleAuthAndSessions(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = self._tmp.name
        self.users_file = os.path.join(self.tmp_dir, "users.json")

        self.test_users = {
            "faculty_tano": {
                "full_name": "Elwin Jay J. Tano",
                "email": "elwin.tano@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["review_committee"],
                "program_codes": ["EE"],
                "password_hash": generate_password_hash("Password123!"),
                "must_change_password": False,
                "last_login": None,
            },
            "admin": {
                "full_name": "System Administrator",
                "email": "admin@usep.edu.ph",
                "role": "admin",
                "workflow_roles": ["review_committee", "program_head", "qa_head", "dean"],
                "program_codes": ["*"],
                "password_hash": generate_password_hash("Admin123!"),
                "must_change_password": False,
                "last_login": None,
            },
        }
        with open(self.users_file, "w", encoding="utf-8") as f:
            json.dump(self.test_users, f, indent=2)

        self._stack = ExitStack()
        self._stack.enter_context(patch.dict(os.environ, {"USE_FIREBASE": "false"}))
        self._stack.enter_context(patch.object(config, "USE_FIREBASE", False))
        self._stack.enter_context(patch.object(session_tracker, "DATA_DIR", self.tmp_dir))
        self._stack.enter_context(patch.object(auth, "DATA_DIR", self.tmp_dir))
        self._stack.enter_context(patch.object(auth, "USERS_FILE", self.users_file))
        self._stack.enter_context(patch("db_persistence.load_users_from_db", return_value={}))
        self._stack.enter_context(patch("db_persistence.save_users_dict_to_db"))

        flask_app.app.config["TESTING"] = True
        flask_app.app.config["WTF_CSRF_ENABLED"] = True

    def tearDown(self):
        self._stack.close()
        self._tmp.cleanup()

    def test_01_login_templates_expose_google_auth_and_signed_out_elsewhere_banner(self):
        client = flask_app.app.test_client()
        r_fac = client.get("/login?reason=signed_out_elsewhere")
        self.assertEqual(r_fac.status_code, 200)
        html_fac = r_fac.get_data(as_text=True)
        self.assertIn("window.FIREBASE_WEB_CONFIG", html_fac)
        self.assertIn("google_auth.js", html_fac)
        self.assertIn('id="btnGoogleSignIn"', html_fac)
        self.assertIn('id="googleAuthError"', html_fac)
        self.assertIn("/auth/google-login", html_fac)
        self.assertIn("signed out", html_fac.lower())

        r_stu = client.get("/student/login")
        self.assertEqual(r_stu.status_code, 200)
        html_stu = r_stu.get_data(as_text=True)
        self.assertIn('id="btnGoogleSignIn"', html_stu)
        self.assertIn("/student/google-login", html_stu)

    def test_02_faculty_google_login_success_and_session_registration(self):
        client = flask_app.app.test_client()
        csrf = _extract_csrf(client.get("/login").get_data(as_text=True))
        self.assertTrue(csrf)

        fake_claims = {
            "email": "Elwin.Tano@usep.edu.ph",
            "email_verified": True,
            "name": "Elwin Jay J. Tano",
            "uid": "fb-uid-1",
        }
        with _mock_firebase_admin(return_value=fake_claims):
            res = client.post(
                "/auth/google-login",
                json={"id_token": "valid-token", "_csrf": csrf},
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/125.0.0.0 Safari/537.36"},
            )
        self.assertEqual(res.status_code, 200)
        payload = res.get_json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["user"]["username"], "faculty_tano")

        with client.session_transaction() as sess:
            self.assertEqual(sess["username"], "faculty_tano")
            self.assertEqual(sess["auth_provider"], "google")
            self.assertTrue(sess.get("session_id"))

        sess_res = client.get("/api/auth/sessions")
        self.assertEqual(sess_res.status_code, 200)
        sess_data = sess_res.get_json()
        self.assertEqual(sess_data["account_key"], "faculty:faculty_tano")
        self.assertEqual(sess_data["other_active_count"], 0)
        self.assertFalse(sess_data["has_concurrent_sessions"])
        self.assertEqual(len(sess_data["active_sessions"]), 1)
        self.assertEqual(sess_data["active_sessions"][0]["auth_provider"], "google")
        self.assertEqual(sess_data["active_sessions"][0]["device_label"], "Chrome on Windows")

    def test_03_google_login_rejects_non_usep_unverified_and_unprovisioned(self):
        client = flask_app.app.test_client()
        csrf = _extract_csrf(client.get("/login").get_data(as_text=True))

        # 1. Personal @gmail.com rejected
        with _mock_firebase_admin(return_value={"email": "someone@gmail.com", "email_verified": True}):
            r1 = client.post("/auth/google-login", json={"id_token": "t1", "_csrf": csrf})
        self.assertEqual(r1.status_code, 403)
        self.assertIn("@usep.edu.ph", r1.get_json()["error"])

        # 2. Lookalike domain @fakeusep.edu.ph rejected
        with _mock_firebase_admin(return_value={"email": "user@fakeusep.edu.ph", "email_verified": True}):
            r2 = client.post("/auth/google-login", json={"id_token": "t2", "_csrf": csrf})
        self.assertEqual(r2.status_code, 403)

        # 3. Unverified @usep.edu.ph rejected
        with _mock_firebase_admin(return_value={"email": "elwin.tano@usep.edu.ph", "email_verified": False}):
            r3 = client.post("/auth/google-login", json={"id_token": "t3", "_csrf": csrf})
        self.assertEqual(r3.status_code, 403)
        self.assertIn("not verified", r3.get_json()["error"].lower())

        # 4. Verified @usep.edu.ph not provisioned in faculty roster rejected
        with _mock_firebase_admin(return_value={"email": "unprovisioned.user@usep.edu.ph", "email_verified": True}):
            r4 = client.post("/auth/google-login", json={"id_token": "t4", "_csrf": csrf})
        self.assertEqual(r4.status_code, 403)
        self.assertIn("provisioned", r4.get_json()["error"].lower())

    def test_04_google_token_rest_fallback_when_admin_sdk_unavailable(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "users": [
                {
                    "email": "admin@usep.edu.ph",
                    "emailVerified": True,
                    "displayName": "System Administrator",
                    "localId": "rest-uid-1",
                }
            ]
        }
        with _mock_firebase_admin(side_effect=RuntimeError("no certs")), \
             patch("requests.post", return_value=mock_resp):
            claims, err = auth.verify_usep_google_id_token("rest-token-123")
        self.assertIsNone(err)
        self.assertEqual(claims["email"], "admin@usep.edu.ph")

    def test_05_concurrent_devices_revoke_others_and_logout_cleanup(self):
        c1 = flask_app.app.test_client()
        c2 = flask_app.app.test_client()

        csrf1 = _extract_csrf(c1.get("/login").get_data(as_text=True))
        r1 = c1.post(
            "/login",
            data={"_csrf": csrf1, "username": "faculty_tano", "password": "Password123!"},
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/125.0.0.0 Safari/537.36"},
            follow_redirects=False,
        )
        self.assertEqual(r1.status_code, 302)

        csrf2 = _extract_csrf(c2.get("/login").get_data(as_text=True))
        with _mock_firebase_admin(return_value={"email": "elwin.tano@usep.edu.ph", "email_verified": True}):
            r2 = c2.post(
                "/auth/google-login",
                json={"id_token": "tok-dev2", "_csrf": csrf2},
                headers={"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Safari/604.1"},
            )
        self.assertEqual(r2.status_code, 200)

        # Device 2 detects concurrent session from Device 1
        list_res = c2.get("/api/auth/sessions")
        self.assertEqual(list_res.status_code, 200)
        list_data = list_res.get_json()
        self.assertEqual(list_data["other_active_count"], 1)
        self.assertTrue(list_data["has_concurrent_sessions"])
        labels = {s["device_label"] for s in list_data["active_sessions"]}
        self.assertIn("Chrome on Windows", labels)
        self.assertIn("Safari on iPhone", labels)

        # Device 2 revokes other devices
        with c2.session_transaction() as sess2:
            c2_csrf = sess2["_csrf"]
            c2_sid = sess2["session_id"]

        rev_res = c2.post(
            "/api/auth/sessions/revoke-others",
            json={"_csrf": c2_csrf},
            headers={"X-CSRF-Token": c2_csrf},
        )
        self.assertEqual(rev_res.status_code, 200)
        rev_data = rev_res.get_json()
        self.assertTrue(rev_data["success"])
        self.assertEqual(rev_data["revoked_count"], 1)
        self.assertEqual(rev_data["other_active_count"], 0)
        self.assertFalse(rev_data["has_concurrent_sessions"])

        # Device 1 now gets 401 signed_out_elsewhere
        d1_api = c1.get("/api/auth/sessions")
        self.assertEqual(d1_api.status_code, 401)
        self.assertEqual(d1_api.get_json()["reason"], "signed_out_elsewhere")

        # Device 2 remains valid
        d2_api = c2.get("/api/auth/sessions")
        self.assertEqual(d2_api.status_code, 200)
        self.assertEqual(d2_api.get_json()["current_session_id"], c2_sid)

        # Device 2 logs out -> session removed from tracker
        out_res = c2.post("/logout", follow_redirects=False)
        self.assertEqual(out_res.status_code, 302)
        remaining = session_tracker.list_sessions_for_account("faculty:faculty_tano")
        self.assertEqual(remaining, [])

    def test_06_student_session_and_stale_session_pruning(self):
        client = flask_app.app.test_client()
        with flask_app.app.test_request_context("/student/google-login", headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14) Chrome/124.0"}):
            # establish_student_session works cleanly inside request context
            pass

        with client.session_transaction() as sess:
            sess.clear()
        # Use app test_request_context? Easier: call route via test client or test establish_student_session directly:
        with flask_app.app.test_request_context("/student/login", headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14) Chrome/124.0"}):
            sid = auth.establish_student_session(
                {"student_id": "2024-00101", "full_name": "Juan Dela Cruz", "email": "2024-00101@usep.edu.ph"},
                auth_provider="google",
            )
            sess_data = dict(flask_app.flask.session if hasattr(flask_app, "flask") else auth.session)
        with client.session_transaction() as csess:
            for k, v in sess_data.items():
                csess[k] = v

        r = client.get("/api/auth/sessions")
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertEqual(body["account_key"], "student:2024-00101")
        self.assertEqual(body["current_session_id"], sid)
        self.assertEqual(body["active_sessions"][0]["device_label"], "Chrome on Android")

        # Register a stale session manually and verify auto-pruning
        stale_rec = session_tracker.register_session(
            account_key="student:2024-00101",
            session_id="old-stale-sid",
            portal="student",
            username="2024-00101",
        )
        store = session_tracker._load_json_store()
        store["student:2024-00101__old-stale-sid"]["last_seen_ts"] = stale_rec["last_seen_ts"] - 3600
        session_tracker._save_json_store(store)

        active = session_tracker.list_sessions_for_account("student:2024-00101", current_session_id=sid, active_window_sec=900)
        self.assertEqual([s["session_id"] for s in active], [sid])

    def test_07_firestore_active_sessions_crud_with_fake_client(self):
        fake_db = _FakeFirestoreClient()
        firebase_persistence.set_firestore_client_for_tests(fake_db)
        try:
            with patch.dict(os.environ, {"USE_FIREBASE": "true"}), patch.object(config, "USE_FIREBASE", True):
                s1 = session_tracker.register_session(
                    account_key="faculty:faculty_tano",
                    session_id="fs-sid-1",
                    portal="faculty",
                    username="faculty_tano",
                    user_agent="Mozilla/5.0 (Windows NT 10.0) Edg/125.0",
                    ip_address="10.0.0.1",
                    auth_provider="google",
                )
                s2 = session_tracker.register_session(
                    account_key="faculty:faculty_tano",
                    session_id="fs-sid-2",
                    portal="faculty",
                    username="faculty_tano",
                    user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X) Firefox/126.0",
                    ip_address="10.0.0.2",
                    auth_provider="password",
                )
                self.assertEqual(s1["device_label"], "Edge on Windows")
                self.assertEqual(s2["device_label"], "Firefox on macOS")

                fetched = firebase_persistence.get_active_session("faculty:faculty_tano", "fs-sid-1")
                self.assertIsNotNone(fetched)
                self.assertFalse(session_tracker.is_session_revoked("faculty:faculty_tano", "fs-sid-1"))

                revoked = session_tracker.revoke_other_sessions("faculty:faculty_tano", "fs-sid-2")
                self.assertEqual(revoked, 1)
                self.assertTrue(session_tracker.is_session_revoked("faculty:faculty_tano", "fs-sid-1"))
                self.assertFalse(session_tracker.is_session_revoked("faculty:faculty_tano", "fs-sid-2"))

                active = session_tracker.list_sessions_for_account("faculty:faculty_tano", current_session_id="fs-sid-2")
                self.assertEqual([a["session_id"] for a in active], ["fs-sid-2"])

                removed = session_tracker.remove_session("faculty:faculty_tano", "fs-sid-2")
                self.assertTrue(removed)
                tombstone = firebase_persistence.get_active_session("faculty:faculty_tano", "fs-sid-2")
                self.assertIsNotNone(tombstone)
                self.assertTrue(tombstone.get("revoked"))
                self.assertTrue(session_tracker.is_session_revoked("faculty:faculty_tano", "fs-sid-2"))
        finally:
            firebase_persistence.set_firestore_client_for_tests(None)


if __name__ == "__main__":
    unittest.main()
