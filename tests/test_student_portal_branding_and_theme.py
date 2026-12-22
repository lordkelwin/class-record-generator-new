"""Non-destructive tests for Student Portal header branding cleanup, Night Mode anti-FOUC/toggle, and idle timeout integration."""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import render_template

import app as flask_app
import config
import courses_store
import db_persistence
import student_store


ROOT_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = ROOT_DIR / "templates"


def _student_user(sid="2099-88001"):
    return {
        "username": sid,
        "student_id": sid,
        "full_name": "Portal, Student",
        "program_year": "BSCE 3A",
        "role": "student",
        "workflow_roles": ["student"],
        "must_change_password": False,
    }


def _extract_inline_scripts(html_text: str) -> list[str]:
    return re.findall(
        r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>",
        html_text,
        flags=re.DOTALL | re.IGNORECASE,
    )


class TestStudentPortalBrandingAndTheme(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmpdir.name)

        self._orig_courses_dir = courses_store.COURSES_BASE_DIR
        self._orig_cs_data_dir = courses_store.DATA_DIR
        self._orig_db_path = db_persistence.DB_PATH
        self._orig_db_data_dir = db_persistence.DATA_DIR
        self._orig_db_courses_dir = db_persistence.COURSES_BASE_DIR
        self._orig_db_students_json = db_persistence.STUDENTS_JSON_PATH
        self._orig_students_file = student_store.STUDENTS_FILE
        self._orig_st_data_dir = student_store.DATA_DIR
        self._orig_st_courses_dir = student_store.COURSES_BASE_DIR
        self._orig_use_firebase = config.USE_FIREBASE

        tmp_courses = str(self.tmp_path / "courses")
        tmp_data = str(self.tmp_path / "data")
        os.makedirs(tmp_courses, exist_ok=True)
        os.makedirs(tmp_data, exist_ok=True)

        courses_store.COURSES_BASE_DIR = tmp_courses
        courses_store.DATA_DIR = tmp_data
        db_persistence.DATA_DIR = tmp_data
        db_persistence.COURSES_BASE_DIR = tmp_courses
        db_persistence.DB_PATH = str(self.tmp_path / "data" / "app.db")
        db_persistence.STUDENTS_JSON_PATH = str(self.tmp_path / "data" / "students.json")
        student_store.DATA_DIR = tmp_data
        student_store.COURSES_BASE_DIR = tmp_courses
        student_store.STUDENTS_FILE = str(self.tmp_path / "data" / "students.json")
        config.USE_FIREBASE = False
        db_persistence.init_db()

        flask_app.app.config["TESTING"] = True
        self.client = flask_app.app.test_client()

    def tearDown(self):
        courses_store.COURSES_BASE_DIR = self._orig_courses_dir
        courses_store.DATA_DIR = self._orig_cs_data_dir
        db_persistence.DB_PATH = self._orig_db_path
        db_persistence.DATA_DIR = self._orig_db_data_dir
        db_persistence.COURSES_BASE_DIR = self._orig_db_courses_dir
        db_persistence.STUDENTS_JSON_PATH = self._orig_db_students_json
        student_store.STUDENTS_FILE = self._orig_students_file
        student_store.DATA_DIR = self._orig_st_data_dir
        student_store.COURSES_BASE_DIR = self._orig_st_courses_dir
        config.USE_FIREBASE = self._orig_use_firebase
        self._tmpdir.cleanup()

    def _render_student_dashboard_html(self) -> str:
        st_user = _student_user()
        with patch("firebase_persistence._get_db", return_value=None), \
             patch("app.current_user", return_value=st_user), \
             patch("auth.current_user", return_value=st_user), \
             patch("student_store.get_student_profile", return_value=st_user):
            resp = self.client.get("/student/dashboard")
            self.assertEqual(resp.status_code, 200)
            html = resp.get_data(as_text=True)
            resp.close()
            return html

    def test_01_student_portal_headers_cleaned_and_export_preserved(self):
        student_login_tpl = (TEMPLATES_DIR / "student_login.html").read_text(encoding="utf-8")
        self.assertNotIn("Controlled Form FM-USeP-MID-07", student_login_tpl)
        self.assertNotIn("Student Course Syllabus Acknowledgment Portal", student_login_tpl)
        self.assertNotIn("Student Portal | USeP Course Syllabus Acknowledgment", student_login_tpl)
        self.assertIn("Student Portal | University of Southeastern Philippines", student_login_tpl)
        self.assertIn('<div class="auth-subtitle-strong">Student Portal</div>', student_login_tpl)
        self.assertIn("image1.jpg", student_login_tpl)

        resp = self.client.get("/student/login")
        self.assertEqual(resp.status_code, 200)
        login_html = resp.get_data(as_text=True)
        resp.close()
        self.assertNotIn("Controlled Form FM-USeP-MID-07", login_html)
        self.assertNotIn("Student Course Syllabus Acknowledgment Portal", login_html)
        self.assertIn("<title>Student Portal | University of Southeastern Philippines</title>", login_html)
        self.assertIn('<div class="auth-subtitle-strong">Student Portal</div>', login_html)
        self.assertIn("coe_favicon.png", login_html)
        self.assertIn("favicon.ico", login_html)

        dash_tpl = (TEMPLATES_DIR / "student_dashboard.html").read_text(encoding="utf-8")
        self.assertIn("<title>Student Portal | University of Southeastern Philippines</title>", dash_tpl)
        header_match = re.search(r'<header class="sp-header">(.*?)</header>', dash_tpl, flags=re.DOTALL)
        self.assertIsNotNone(header_match, "Missing <header class=\"sp-header\"> in student_dashboard.html")
        header_html = header_match.group(1)
        self.assertIn('<div class="sub">Student Portal</div>', header_html)
        self.assertNotIn("FM-USeP-MID-07", header_html)
        self.assertNotIn("Course Syllabus Electronic Acknowledgment", header_html)

        # Controlled form export link/button must remain intact on course cards
        self.assertIn("/export-acknowledgment-pdf", dash_tpl)
        self.assertIn('title="Download FM-USeP-MID-07 Acknowledgment Form"', dash_tpl)

    def test_02_theme_toggle_anti_fouc_and_idle_timeout_integration(self):
        auth_base = (TEMPLATES_DIR / "auth_base.html").read_text(encoding="utf-8")
        dash_tpl = (TEMPLATES_DIR / "student_dashboard.html").read_text(encoding="utf-8")

        for name, tpl in (("auth_base.html", auth_base), ("student_dashboard.html", dash_tpl)):
            self.assertIn("localStorage.getItem('usep_theme')", tpl, f"{name} missing anti-FOUC bootstrap")
            self.assertIn("document.documentElement.setAttribute('data-theme','dark')", tpl, f"{name} missing dark attribute bootstrap")
            self.assertIn("theme_and_shell.css", tpl, f"{name} missing theme_and_shell.css")
            self.assertIn('id="btnThemeToggle"', tpl, f"{name} missing #btnThemeToggle")
            self.assertIn("data-theme-toggle", tpl, f"{name} missing data-theme-toggle")
            self.assertIn("theme_toggle.js", tpl, f"{name} missing theme_toggle.js")

            # Verify anti-FOUC script comes right after viewport and before stylesheets
            vp_idx = tpl.find('<meta name="viewport"')
            fouc_idx = tpl.find("localStorage.getItem('usep_theme')")
            css_idx = tpl.find("usep-design-tokens.css")
            self.assertGreater(fouc_idx, vp_idx, f"{name}: anti-FOUC should be after viewport")
            self.assertLess(fouc_idx, css_idx, f"{name}: anti-FOUC should be before stylesheets")

        # Rendered pages all include theme shell assets and button
        for route in ("/login", "/student/login"):
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 200)
            html = resp.get_data(as_text=True)
            resp.close()
            self.assertIn('id="btnThemeToggle"', html, f"{route} missing #btnThemeToggle")
            self.assertIn("theme_and_shell.css", html, f"{route} missing theme_and_shell.css")
            self.assertIn("theme_toggle.js", html, f"{route} missing theme_toggle.js")
            self.assertIn("localStorage.getItem('usep_theme')", html, f"{route} missing anti-FOUC script")

        dash_html = self._render_student_dashboard_html()
        for expected in (
            'id="btnThemeToggle"',
            "theme_and_shell.css",
            "theme_toggle.js",
            "localStorage.getItem('usep_theme')",
            "idle_timeout.js",
            'data-idle-logout-url="/student/logout?reason=idle_timeout"',
            "window.CSRF_TOKEN =",
        ):
            self.assertIn(expected, dash_html, f"Rendered student_dashboard.html missing {expected}")

        # Verify CSRF_TOKEN script is placed before external defer scripts
        csrf_idx = dash_html.find("window.CSRF_TOKEN =")
        theme_js_idx = dash_html.find("theme_toggle.js")
        idle_js_idx = dash_html.find("idle_timeout.js")
        self.assertLess(csrf_idx, theme_js_idx)
        self.assertLess(csrf_idx, idle_js_idx)

        # Verify sign-out control uses UsepAuthSession.performLogout (which preserves usep_theme)
        self.assertIn("auth_session_cleanup.js", dash_html)
        self.assertIn("UsepAuthSession.performLogout('/student/logout'", dash_html)
        cleanup_js = (ROOT_DIR / "static" / "auth_session_cleanup.js").read_text(encoding="utf-8")
        self.assertIn("usep_theme", cleanup_js)
        self.assertIn("ls.clear()", cleanup_js)

        node_bin = shutil.which("node")
        if node_bin:
            cleanup_path = (ROOT_DIR / "static" / "auth_session_cleanup.js").as_posix()
            node_test = f"""
const store = {{ usep_theme: 'dark', other_key: 'drop_me' }};
global.localStorage = {{
  getItem: (k) => (k in store ? store[k] : null),
  setItem: (k, v) => {{ store[k] = String(v); }},
  removeItem: (k) => {{ delete store[k]; }},
  clear: () => {{ for (const k of Object.keys(store)) delete store[k]; }},
  key: (i) => Object.keys(store)[i] || null,
  get length() {{ return Object.keys(store).length; }},
}};
global.sessionStorage = {{ clear: () => {{}}, removeItem: () => {{}} }};
const mod = require('{cleanup_path}');
mod.clearClientAuthState({{ preserveTheme: true }});
if (store.usep_theme !== 'dark' || 'other_key' in store) {{
  process.exit(1);
}}
"""
            proc = subprocess.run([node_bin, "-e", node_test], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, f"Sign-out theme preservation failed: {proc.stderr}")

    def test_03_login_and_student_login_render_info_banner(self):
        msg = "Your session timed out after 5 minutes of inactivity. Please sign in again."
        with flask_app.app.test_request_context("/login?reason=idle_timeout"):
            faculty_html = render_template("login.html", username="", error=None, info=msg, success=None)
        self.assertIn(f'<div class="alert alert-info" role="status">{msg}</div>', faculty_html)

        with flask_app.app.test_request_context("/student/login?reason=idle_timeout"):
            student_html = render_template("student_login.html", student_id="", error=None, info=msg, success=None, next_url="")
        self.assertIn(f'<div class="alert alert-info" role="status">{msg}</div>', student_html)

    def test_04_student_dashboard_extracted_scripts_pass_node_check(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node is not installed")

        dash_html = self._render_student_dashboard_html()
        scripts = _extract_inline_scripts(dash_html)
        self.assertGreaterEqual(len(scripts), 3, "Expected anti-FOUC, main dashboard, and CSRF_TOKEN inline scripts")

        for idx, js_src in enumerate(scripts):
            tmp_js = self.tmp_path / f"student_dash_script_{idx}.js"
            tmp_js.write_text(js_src, encoding="utf-8")
            proc = subprocess.run([node_bin, "--check", str(tmp_js)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, f"node --check failed on script #{idx}: {proc.stderr}")


if __name__ == "__main__":
    unittest.main()
