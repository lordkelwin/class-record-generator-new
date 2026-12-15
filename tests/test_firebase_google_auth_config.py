"""
Non-destructive, isolated tests for:
  1. /login and /student/login rendering Firebase project config
     (faculty-student-studio-usep, faculty-student-studio-usep.firebaseapp.com)
     and /static/google_auth.js.
  2. Node.js execution of static/google_auth.js verifying:
     - isAllowedUsepEmail (@usep.edu.ph strictness)
     - getFirebaseConfig() validation & authDomain defaulting
     - formatAuthErrorMessage() mappings (configuration-not-found,
       operation-not-allowed, unauthorized-domain, popup-blocked,
       network-request-failed, popup-closed-by-user, cancelled-popup-request)
     - GoogleAuthProvider hd="usep.edu.ph" + prompt="select_account" & catch handling
  3. Server-side /auth/google-login and /student/google-login @usep.edu.ph enforcement.
  4. GET/PUT/POST /api/courses/<cid>/clo-report persistence and return of
     action_taken_by_clo (auto-generation/sync + manual edit preservation),
     plus templates/index.html #cloReportNarrativesCard Action Taken labeling.
"""

import atexit
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from contextlib import ExitStack
from dataclasses import asdict
from unittest.mock import MagicMock, patch

_BOOT_DATA_DIR = tempfile.mkdtemp(prefix="fb_gauth_boot_")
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
import clo_narrative_engine
import clo_report_workflow
import config
import courses_store
import db_persistence
import sample_syllabus
import session_tracker
import student_store
import syllabus_workflow
import time_utils


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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


class TestFirebaseGoogleAuthAndCloActionTaken(unittest.TestCase):
    def setUp(self):
        self._stack = ExitStack()
        self._tmpdir = self._stack.enter_context(tempfile.TemporaryDirectory())
        self.data_dir = os.path.join(self._tmpdir, "data")
        self.courses_dir = os.path.join(self.data_dir, "courses")
        self.users_file = os.path.join(self.data_dir, "users.json")
        self.students_file = os.path.join(self.data_dir, "students.json")
        self.db_path = os.path.join(self.data_dir, "academic_catalog.db")
        os.makedirs(self.courses_dir, exist_ok=True)

        self._stack.enter_context(patch.dict(os.environ, {"USE_FIREBASE": "false"}))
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

        self._stack.enter_context(patch.object(session_tracker, "DATA_DIR", self.data_dir))
        self._stack.enter_context(patch.object(auth, "DATA_DIR", self.data_dir))
        self._stack.enter_context(patch.object(auth, "USERS_FILE", self.users_file))
        self._stack.enter_context(patch.object(auth, "DELETED_USERS_FILE", os.path.join(self.data_dir, "deleted_users.json")))

        self._stack.enter_context(patch.object(courses_store, "COURSES_BASE_DIR", self.courses_dir))
        self._stack.enter_context(patch.object(student_store, "DATA_DIR", self.data_dir))
        self._stack.enter_context(patch.object(student_store, "STUDENTS_FILE", self.students_file))
        self._stack.enter_context(patch.object(student_store, "COURSES_BASE_DIR", self.courses_dir))

        db_persistence.init_db()
        self.users = {
            "faculty_tano": {
                "username": "faculty_tano",
                "full_name": "Elwin Jay J. Tano",
                "email": "elwin.tano@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["review_committee"],
                "program_codes": ["EE"],
                "password_hash": generate_password_hash("Password123!"),
                "can_access_faculty_tools": True,
                "must_change_password": False,
            },
        }
        with open(self.users_file, "w", encoding="utf-8") as f:
            json.dump(self.users, f, indent=2)
        db_persistence.save_user_to_db(self.users["faculty_tano"])

        self.students = {
            "2024-00101": {
                "student_id": "2024-00101",
                "full_name": "Dela Cruz, Juan",
                "last_name": "Dela Cruz",
                "first_name": "Juan",
                "email": "2024-00101@usep.edu.ph",
                "password_hash": generate_password_hash("Dela Cruz"),
                "status": "active",
                "is_active": 1,
            }
        }
        with open(self.students_file, "w", encoding="utf-8") as f:
            json.dump(self.students, f, indent=2)

        flask_app.app.config["TESTING"] = True
        flask_app.app.config["WTF_CSRF_ENABLED"] = True
        self.client = flask_app.app.test_client()

    def tearDown(self):
        self._stack.close()

    def test_01_login_pages_render_firebase_config_and_google_auth_js(self):
        for route in ("/login", "/student/login"):
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 200, f"Expected 200 on {route}")
            html = resp.get_data(as_text=True)
            self.assertIn("faculty-student-studio-usep", html)
            self.assertIn("faculty-student-studio-usep.firebaseapp.com", html)
            self.assertIn("/static/google_auth.js", html)
            self.assertIn("window.FIREBASE_WEB_CONFIG", html)

    def test_02_google_auth_js_node_behavior_and_error_mappings(self):
        js_path = os.path.join(REPO_ROOT, "static", "google_auth.js")
        node_script = r"""
const assert = require("assert");
const path = require("path");

const errorBox = { textContent: "", style: { display: "none" } };
const mockDoc = {
  readyState: "complete",
  getElementById(id) { return id === "googleAuthError" ? errorBox : null; },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  addEventListener() {},
};

let capturedParams = null;
function FakeGoogleAuthProvider() {}
FakeGoogleAuthProvider.prototype.setCustomParameters = function (params) {
  capturedParams = params;
};

let signInError = null;
const fakeFirebase = {
  apps: [],
  initializeApp() { this.apps.push({}); },
  auth() {
    return {
      signInWithPopup() { return Promise.reject(signInError); },
      signOut() { return Promise.resolve(); },
    };
  },
};
fakeFirebase.auth.GoogleAuthProvider = FakeGoogleAuthProvider;

global.window = {
  document: mockDoc,
  FIREBASE_WEB_CONFIG: { apiKey: "AIzaTestKey", projectId: "faculty-student-studio-usep" },
  firebase: fakeFirebase,
};
global.document = mockDoc;

const mod = require(process.argv[1]);

// 1. isAllowedUsepEmail strictness
assert.strictEqual(mod.isAllowedUsepEmail("elwin.tano@usep.edu.ph"), true);
assert.strictEqual(mod.isAllowedUsepEmail("  USER@USEP.EDU.PH "), true);
assert.strictEqual(mod.isAllowedUsepEmail("user@gmail.com"), false);
assert.strictEqual(mod.isAllowedUsepEmail("user@fakeusep.edu.ph"), false);
assert.strictEqual(mod.isAllowedUsepEmail("user@sub.usep.edu.ph"), false);
assert.strictEqual(mod.isAllowedUsepEmail("@usep.edu.ph"), false);
assert.strictEqual(mod.isAllowedUsepEmail(""), false);

// 2. getFirebaseConfig validation & authDomain defaulting
const cfg = mod.getFirebaseConfig();
assert.ok(cfg, "Expected valid config when apiKey and projectId exist");
assert.strictEqual(cfg.authDomain, "faculty-student-studio-usep.firebaseapp.com");

global.window.FIREBASE_WEB_CONFIG = { projectId: "faculty-student-studio-usep" };
assert.strictEqual(mod.getFirebaseConfig(), null, "Missing apiKey should fail validation");

global.window.FIREBASE_WEB_CONFIG = { apiKey: "AIzaTestKey" };
assert.strictEqual(mod.getFirebaseConfig(), null, "Missing projectId should fail validation");

global.window.FIREBASE_WEB_CONFIG = {
  apiKey: "AIzaTestKey",
  projectId: "faculty-student-studio-usep",
  authDomain: "faculty-student-studio-usep.firebaseapp.com",
};

// 3. formatAuthErrorMessage mappings
assert.strictEqual(
  mod.formatAuthErrorMessage({ code: "auth/configuration-not-found" }),
  "Google Sign-In is not configured on this Firebase project yet (auth/configuration-not-found). Please enable Google Sign-In in Firebase Console → Authentication → Sign-in method, or sign in with your institutional credentials above."
);
assert.strictEqual(
  mod.formatAuthErrorMessage({ code: "auth/operation-not-allowed" }),
  "Google Sign-In is currently disabled for this Firebase project. An administrator must enable the Google provider in Firebase Console → Authentication → Sign-in method. Meanwhile, please sign in using your institutional credentials above."
);
assert.strictEqual(
  mod.formatAuthErrorMessage({ code: "auth/unauthorized-domain" }),
  "This domain is not authorized for Google Sign-In (auth/unauthorized-domain). Add this host under Firebase Console → Authentication → Settings → Authorized domains."
);
assert.strictEqual(
  mod.formatAuthErrorMessage({ code: "auth/popup-blocked" }),
  "Your browser blocked the Google Sign-In popup. Please allow popups for this site and try again."
);
assert.strictEqual(
  mod.formatAuthErrorMessage({ code: "auth/network-request-failed" }),
  "Network error while contacting Google Sign-In. Please check your internet connection and try again."
);
assert.strictEqual(mod.formatAuthErrorMessage({ code: "auth/popup-closed-by-user" }), "");
assert.strictEqual(mod.formatAuthErrorMessage({ code: "auth/cancelled-popup-request" }), "");

// 4. GoogleAuthProvider custom params + catch uses formatAuthErrorMessage
(async () => {
  signInError = { code: "auth/configuration-not-found", message: "raw error" };
  const res = await mod.signInWithUSePGoogle("/auth/google-login", null);
  assert.deepStrictEqual(capturedParams, { hd: "usep.edu.ph", prompt: "select_account" });
  assert.strictEqual(res.success, false);
  assert.ok(errorBox.textContent.includes("auth/configuration-not-found"));
  assert.strictEqual(errorBox.style.display, "flex");

  signInError = { code: "auth/popup-closed-by-user" };
  const cancelled = await mod.signInWithUSePGoogle("/auth/google-login", null);
  assert.strictEqual(cancelled.cancelled, true);
  assert.strictEqual(errorBox.textContent, "");
  assert.strictEqual(errorBox.style.display, "none");
  console.log("NODE_GOOGLE_AUTH_OK");
})();
"""
        proc = subprocess.run(
            ["node", "-e", node_script, js_path],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Node check failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
        self.assertIn("NODE_GOOGLE_AUTH_OK", proc.stdout)

    def test_03_server_google_login_enforces_usep_domain(self):
        # Faculty endpoint
        csrf_fac = _extract_csrf(self.client.get("/login").get_data(as_text=True))
        self.assertTrue(csrf_fac)

        with _mock_firebase_admin(return_value={"email": "outsider@gmail.com", "email_verified": True}):
            r_bad_fac = self.client.post("/auth/google-login", json={"id_token": "tok-1", "_csrf": csrf_fac})
        self.assertEqual(r_bad_fac.status_code, 403)
        self.assertIn("@usep.edu.ph", r_bad_fac.get_json()["error"])

        with _mock_firebase_admin(return_value={"email": "elwin.tano@usep.edu.ph", "email_verified": True}):
            r_ok_fac = self.client.post("/auth/google-login", json={"id_token": "tok-2", "_csrf": csrf_fac})
        self.assertEqual(r_ok_fac.status_code, 200)
        self.assertTrue(r_ok_fac.get_json()["success"])

        self.client.post("/logout")

        # Student endpoint
        csrf_stu = _extract_csrf(self.client.get("/student/login").get_data(as_text=True))
        self.assertTrue(csrf_stu)

        with _mock_firebase_admin(return_value={"email": "student@gmail.com", "email_verified": True}):
            r_bad_stu = self.client.post("/student/google-login", json={"id_token": "tok-3", "_csrf": csrf_stu})
        self.assertEqual(r_bad_stu.status_code, 403)
        self.assertIn("@usep.edu.ph", r_bad_stu.get_json()["error"])

        with _mock_firebase_admin(return_value={"email": "student@fakeusep.edu.ph", "email_verified": True}):
            r_lookalike_stu = self.client.post("/student/google-login", json={"id_token": "tok-4", "_csrf": csrf_stu})
        self.assertEqual(r_lookalike_stu.status_code, 403)

        with _mock_firebase_admin(return_value={"email": "2024-00101@usep.edu.ph", "email_verified": True}):
            r_ok_stu = self.client.post("/student/google-login", json={"id_token": "tok-5", "_csrf": csrf_stu})
        self.assertEqual(r_ok_stu.status_code, 200)
        self.assertTrue(r_ok_stu.get_json()["success"])

    def test_04_clo_report_endpoints_persist_and_return_action_taken_by_clo(self):
        bp_obj = sample_syllabus.get_default_blueprint()
        bp = asdict(bp_obj) if not isinstance(bp_obj, dict) else copy.deepcopy(bp_obj)
        bp["course_outcomes"] = [
            {
                "co_id": "CLO1",
                "description": "Analyze DC and AC circuit theorems.",
                "pgo_code": "PGO1",
                "performance_indicator": "PI1",
                "target_score_pct": 75.0,
                "target_class_pass_pct": 60.0,
            },
            {
                "co_id": "CLO2",
                "description": "Design balanced polyphase systems.",
                "pgo_code": "PGO2",
                "performance_indicator": "PI2",
                "target_score_pct": 75.0,
                "target_class_pass_pct": 60.0,
            },
        ]
        bp["categories"] = [
            {
                "category_id": "SA1_CAT",
                "term": "Midterm",
                "assessment_type": "SA",
                "assessment_code": "SA1",
                "name": "Midterm Exam",
                "weight_pct": 100.0,
                "items": [
                    {"item_id": "M1", "name": "Part 1", "max_score": 50.0, "co_id": "CLO1", "weight_pct": 50.0, "clo_points": {"CLO1": 50.0}},
                    {"item_id": "M2", "name": "Part 2", "max_score": 50.0, "co_id": "CLO2", "weight_pct": 50.0, "clo_points": {"CLO2": 50.0}},
                ],
            }
        ]
        bp["students"] = [
            {"student_id": "2024-0001", "name": "Student One", "scores": {"M1__CLO1": 45, "M2__CLO2": 10}, "clo_scores": {"M1__CLO1": 45, "M2__CLO2": 10}},
            {"student_id": "2024-0002", "name": "Student Two", "scores": {"M1__CLO1": 42, "M2__CLO2": 12}, "clo_scores": {"M1__CLO1": 42, "M2__CLO2": 12}},
        ]
        wf = syllabus_workflow.default_workflow()
        wf["status"] = "approved"
        wf["approved"] = True
        wf["is_locked"] = True
        wf["content_hash"] = syllabus_workflow.compute_hash(bp)
        doc = {
            "id": "c_action_taken_1",
            "course_id": "c_action_taken_1",
            "owner": "faculty_tano",
            "authors": [{"username": "faculty_tano", "name": "Elwin Jay J. Tano", "role": "Lead Author"}],
            "course_code": "EE 311",
            "course_title": "Electrical Circuits III",
            "section": "3A",
            "program": "EE",
            "program_code": "EE",
            "semester_ay": "1st Semester, A.Y. 2026-2027",
            "blueprint": bp,
            "workflow": wf,
            "clo_report_workflow": clo_report_workflow.default_clo_report_workflow("faculty_tano"),
            "created_at": time_utils.now_iso(),
            "updated_at": time_utils.now_iso(),
        }
        syllabus_workflow._sync_doc_workflow_flags(doc, wf)
        courses_store.save_course_doc(doc)

        with self.client.session_transaction() as sess:
            sess["username"] = "faculty_tano"
            sess["last_activity_ts"] = time.time()

        # 1. GET auto-populates action_taken_by_clo for failed CLO2
        r_get = self.client.get("/api/courses/c_action_taken_1/clo-report")
        self.assertEqual(r_get.status_code, 200)
        rep_get = r_get.get_json()["clo_report"]
        self.assertIn("action_taken_by_clo", rep_get)
        self.assertIn("CLO1", rep_get["action_taken_by_clo"])
        self.assertIn("CLO2", rep_get["action_taken_by_clo"])
        self.assertTrue(rep_get["action_taken_by_clo"]["CLO2"].strip())

        # 2. PUT saves manual faculty edit to action_taken_by_clo and preserves it
        custom_action = "Conducted guided problem-solving workshop on polyphase circuits for 6 at-risk students."
        r_put = self.client.put(
            "/api/courses/c_action_taken_1/clo-report",
            json={"action_taken_by_clo": {"CLO2": custom_action}},
        )
        self.assertEqual(r_put.status_code, 200)
        rep_put = r_put.get_json()["clo_report"]
        self.assertEqual(rep_put["action_taken_by_clo"]["CLO2"], custom_action)
        self.assertIs(rep_put["auto_generated_by_clo"].get("CLO2"), False)

        # Subsequent GET preserves manual faculty edit
        r_get2 = self.client.get("/api/courses/c_action_taken_1/clo-report")
        self.assertEqual(r_get2.status_code, 200)
        self.assertEqual(r_get2.get_json()["clo_report"]["action_taken_by_clo"]["CLO2"], custom_action)

        # 3. POST /sync returns action_taken_by_clo (using generate_clo_narratives output when present)
        with patch.object(
            clo_narrative_engine,
            "generate_clo_narratives",
            wraps=clo_narrative_engine.generate_clo_narratives,
        ) as spy_gen:
            r_sync = self.client.post("/api/courses/c_action_taken_1/clo-report/sync", json={"use_ai": False})
        self.assertEqual(r_sync.status_code, 200)
        self.assertTrue(spy_gen.called)
        rep_sync = r_sync.get_json()["clo_report"]
        self.assertIn("action_taken_by_clo", rep_sync)
        self.assertTrue(rep_sync["action_taken_by_clo"]["CLO2"].strip())

    def test_05_index_html_labels_action_taken_on_clo_report_form(self):
        idx_path = os.path.join(REPO_ROOT, "templates", "index.html")
        with open(idx_path, "r", encoding="utf-8") as f:
            html = f.read()
        self.assertIn('id="cloReportNarrativesCard"', html)
        self.assertIn("Action Taken (Failed CLOs) / Actions Needed", html)

    def test_06_google_auth_js_redirect_fallback_mobile_and_error_substrings(self):
        js_path = os.path.join(REPO_ROOT, "static", "google_auth.js")
        node_script = r"""
const assert = require("assert");

const errorBox = { textContent: "", style: { display: "none" } };
let csrfValue = "csrf-initial";
let nextInputValue = "/dashboard";
const mockDoc = {
  readyState: "complete",
  getElementById(id) { return id === "googleAuthError" ? errorBox : null; },
  querySelector(sel) {
    if (sel === 'input[name="_csrf"]') return { value: csrfValue };
    if (sel === 'input[name="next"]') return { value: nextInputValue };
    return null;
  },
  querySelectorAll() { return []; },
  addEventListener() {},
};

const store = {};
const mockSessionStorage = {
  getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
  setItem(k, v) { store[k] = String(v); },
  removeItem(k) { delete store[k]; },
};

let popupError = null;
let redirectError = null;
let redirectCalls = 0;
let redirectResultValue = null;
let signOutCalls = 0;
let sdkLoadTriggered = 0;
const fetchCalls = [];
let assignedUrl = null;

function FakeGoogleAuthProvider() {}
FakeGoogleAuthProvider.prototype.setCustomParameters = function () {};

const fakeAuthInstance = {
  signInWithPopup() {
    if (popupError) return Promise.reject(popupError);
    return Promise.resolve({ user: null });
  },
  signInWithRedirect() {
    redirectCalls += 1;
    if (redirectError) return Promise.reject(redirectError);
    return Promise.resolve();
  },
  getRedirectResult() {
    return Promise.resolve(redirectResultValue);
  },
  signOut() {
    signOutCalls += 1;
    return Promise.resolve();
  },
};

const fakeFirebase = {
  apps: [],
  initializeApp() { this.apps.push({}); },
  auth() {
    sdkLoadTriggered += 1;
    return fakeAuthInstance;
  },
};
fakeFirebase.auth.GoogleAuthProvider = FakeGoogleAuthProvider;

global.window = {
  document: mockDoc,
  sessionStorage: mockSessionStorage,
  navigator: { userAgent: "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/125.0.0.0 Safari/537.36" },
  location: {
    search: "",
    assign(url) { assignedUrl = url; },
  },
  fetch(url, opts) {
    fetchCalls.push({ url, opts });
    return Promise.resolve({
      ok: true,
      json() { return Promise.resolve({ success: true, redirect: "/faculty" }); },
    });
  },
  FIREBASE_WEB_CONFIG: { apiKey: "AIzaTestKey", projectId: "faculty-student-studio-usep" },
  firebase: fakeFirebase,
};
global.document = mockDoc;

const mod = require(process.argv[1]);

(async () => {
  // 1. Auto-run on load without pending redirect ctx should NOT touch firebase.auth()
  assert.strictEqual(sdkLoadTriggered, 0);
  const noCtxRes = await mod.handlePendingGoogleRedirect();
  assert.deepStrictEqual(noCtxRes, { handled: false });
  assert.strictEqual(sdkLoadTriggered, 0);

  // 2. Expired redirect ctx (> 10 min) is cleared and returns { handled: false } without loading SDK
  store.usep_google_redirect_ctx = JSON.stringify({
    endpoint: "/auth/google-login",
    next: "/home",
    ts: Date.now() - (11 * 60 * 1000),
  });
  const expiredRes = await mod.handlePendingGoogleRedirect();
  assert.deepStrictEqual(expiredRes, { handled: false });
  assert.strictEqual(store.usep_google_redirect_ctx, undefined);
  assert.strictEqual(sdkLoadTriggered, 0);

  // 3. formatAuthErrorMessage handles auth/operation-not-allowed in err.code and err.message + web-storage-unsupported
  const expectedOpNotAllowed =
    "Google Sign-In is currently disabled for this Firebase project. An administrator must enable the Google provider in Firebase Console → Authentication → Sign-in method. Meanwhile, please sign in using your institutional credentials above.";
  assert.strictEqual(mod.formatAuthErrorMessage({ code: "auth/operation-not-allowed" }), expectedOpNotAllowed);
  assert.strictEqual(
    mod.formatAuthErrorMessage({ message: "Firebase: The given sign-in provider is disabled for this Firebase project. (auth/operation-not-allowed)." }),
    expectedOpNotAllowed
  );
  assert.ok(
    mod.formatAuthErrorMessage({ message: "Error (auth/web-storage-unsupported)" }).includes("storage or cookies")
  );

  // 4. Desktop: signInWithPopup failing with auth/popup-blocked falls back to signInWithRedirect + saves ctx
  assert.strictEqual(mod.isMobileBrowser(), false);
  popupError = { code: "auth/popup-blocked" };
  redirectCalls = 0;
  const fallback1 = await mod.signInWithUSePGoogle("/auth/google-login", null);
  assert.deepStrictEqual(fallback1, { success: false, redirecting: true });
  assert.strictEqual(redirectCalls, 1);
  const ctx1 = JSON.parse(store.usep_google_redirect_ctx);
  assert.strictEqual(ctx1.endpoint, "/auth/google-login");
  assert.strictEqual(ctx1.next, "/dashboard");
  assert.ok(typeof ctx1.ts === "number");
  delete store.usep_google_redirect_ctx;

  // 5. Desktop: signInWithPopup failing with auth/operation-not-supported-in-this-environment falls back to signInWithRedirect
  popupError = { code: "auth/operation-not-supported-in-this-environment" };
  redirectCalls = 0;
  const fallback2 = await mod.signInWithUSePGoogle("/student/google-login", null);
  assert.deepStrictEqual(fallback2, { success: false, redirecting: true });
  assert.strictEqual(redirectCalls, 1);
  const ctx2 = JSON.parse(store.usep_google_redirect_ctx);
  assert.strictEqual(ctx2.endpoint, "/student/google-login");
  delete store.usep_google_redirect_ctx;

  // 6. Mobile UA invokes signInWithRedirect directly without calling popup
  global.window.navigator = { userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Mobile/15E148" };
  assert.strictEqual(mod.isMobileBrowser(), true);
  popupError = { code: "should-not-be-called" };
  redirectCalls = 0;
  const mobRes = await mod.signInWithUSePGoogle("/auth/google-login", null);
  assert.deepStrictEqual(mobRes, { success: false, redirecting: true });
  assert.strictEqual(redirectCalls, 1);
  assert.ok(store.usep_google_redirect_ctx);

  // 7. If signInWithRedirect throws auth/operation-not-allowed, clears ctx and renders clean alert
  redirectError = { message: "Firebase: (auth/operation-not-allowed)." };
  const mobErr = await mod.signInWithUSePGoogle("/auth/google-login", null);
  assert.strictEqual(mobErr.success, false);
  assert.strictEqual(store.usep_google_redirect_ctx, undefined);
  assert.strictEqual(errorBox.textContent, expectedOpNotAllowed);
  assert.strictEqual(errorBox.style.display, "flex");
  redirectError = null;
  global.window.navigator = { userAgent: "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/125.0.0.0" };

  // 8. handlePendingGoogleRedirect() processes @usep.edu.ph user and posts to endpoint with fresh CSRF
  csrfValue = "csrf-fresh-999";
  store.usep_google_redirect_ctx = JSON.stringify({
    endpoint: "/auth/google-login",
    next: "/courses",
    ts: Date.now(),
  });
  redirectResultValue = {
    user: {
      email: "elwin.tano@usep.edu.ph",
      getIdToken(force) {
        assert.strictEqual(force, true);
        return Promise.resolve("fb-id-tok-123");
      },
    },
  };
  assignedUrl = null;
  fetchCalls.length = 0;
  const okRedir = await mod.handlePendingGoogleRedirect();
  assert.strictEqual(store.usep_google_redirect_ctx, undefined);
  assert.strictEqual(okRedir.handled, true);
  assert.strictEqual(okRedir.success, true);
  assert.strictEqual(fetchCalls.length, 1);
  assert.strictEqual(fetchCalls[0].url, "/auth/google-login");
  assert.strictEqual(fetchCalls[0].opts.headers["X-CSRF-Token"], "csrf-fresh-999");
  assert.deepStrictEqual(JSON.parse(fetchCalls[0].opts.body), {
    id_token: "fb-id-tok-123",
    _csrf: "csrf-fresh-999",
    next: "/courses",
  });
  assert.strictEqual(assignedUrl, "/faculty");

  // 9. handlePendingGoogleRedirect() rejects @gmail.com with signOut() + error alert
  store.usep_google_redirect_ctx = JSON.stringify({
    endpoint: "/auth/google-login",
    next: "/courses",
    ts: Date.now(),
  });
  redirectResultValue = {
    user: {
      email: "outsider@gmail.com",
      getIdToken() { throw new Error("Should not fetch token for non-USeP email"); },
    },
  };
  signOutCalls = 0;
  fetchCalls.length = 0;
  const badRedir = await mod.handlePendingGoogleRedirect();
  assert.strictEqual(badRedir.handled, true);
  assert.strictEqual(badRedir.success, false);
  assert.strictEqual(signOutCalls, 1);
  assert.strictEqual(fetchCalls.length, 0);
  assert.strictEqual(errorBox.textContent, "Only official @usep.edu.ph institutional Google accounts are permitted.");
  assert.strictEqual(errorBox.style.display, "flex");

  // 10. isMobileBrowser safely returns false when navigator is absent
  delete global.window.navigator;
  assert.strictEqual(mod.isMobileBrowser(), false);

  console.log("NODE_GOOGLE_AUTH_REDIRECT_OK");
})();
"""
        proc = subprocess.run(
            ["node", "-e", node_script, js_path],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Node check failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
        self.assertIn("NODE_GOOGLE_AUTH_REDIRECT_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
