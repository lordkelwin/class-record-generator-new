"""Non-destructive tests for Student Portal login page credential hardening."""

from html.parser import HTMLParser
import os
from pathlib import Path
import tempfile
import unittest

import app as flask_app
import config
import courses_store
import db_persistence
import student_store


class _LoginFormParser(HTMLParser):
    """Parse inputs and labels inside the Student Portal login <form>."""

    def __init__(self):
        super().__init__()
        self.in_form = False
        self.form_count = 0
        self.inputs = []
        self.labels = {}
        self._current_label_for = None
        self._current_label_text = []

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        tag_lower = tag.lower()
        if tag_lower == "form":
            self.in_form = True
            self.form_count += 1
        elif self.in_form and tag_lower == "input":
            self.inputs.append(attr_map)
        elif self.in_form and tag_lower == "label":
            self._current_label_for = attr_map.get("for")
            self._current_label_text = []

    def handle_data(self, data):
        if self.in_form and self._current_label_for is not None:
            self._current_label_text.append(data)

    def handle_endtag(self, tag):
        tag_lower = tag.lower()
        if tag_lower == "label" and self._current_label_for is not None:
            self.labels[self._current_label_for] = "".join(self._current_label_text).strip()
            self._current_label_for = None
            self._current_label_text = []
        elif tag_lower == "form":
            self.in_form = False


class TestStudentLoginHardening(unittest.TestCase):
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

    def _get_student_login_html(self) -> str:
        resp = self.client.get("/student/login")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        resp.close()
        return html

    def test_only_two_visible_credential_inputs_and_hardened_labels(self):
        html = self._get_student_login_html()

        parser = _LoginFormParser()
        parser.feed(html)
        self.assertEqual(parser.form_count, 1, "Expected exactly one <form> on /student/login")

        visible_inputs = [
            inp for inp in parser.inputs if inp.get("type", "text").lower() != "hidden"
        ]
        self.assertEqual(
            len(visible_inputs),
            2,
            f"Expected exactly 2 visible credential inputs, found {visible_inputs}",
        )
        self.assertEqual(
            [inp.get("name") for inp in visible_inputs],
            ["student_id", "secret"],
        )

        sid_input, secret_input = visible_inputs
        self.assertEqual(sid_input.get("id"), "student_id")
        self.assertEqual(sid_input.get("placeholder"), "YYYY-NNNNN")
        self.assertIn("required", sid_input)

        self.assertEqual(secret_input.get("id"), "secret")
        self.assertEqual(secret_input.get("type"), "password")
        self.assertEqual(secret_input.get("placeholder"), "Enter password")
        self.assertEqual(secret_input.get("autocomplete"), "current-password")
        self.assertIn("required", secret_input)

        self.assertEqual(parser.labels.get("student_id"), "Student ID Number")
        self.assertEqual(parser.labels.get("secret"), "Password")
        self.assertIn("YYYY-NNNNN", html)

    def test_no_insecure_password_hints_or_sample_student_ids(self):
        html = self._get_student_login_html()
        html_lower = html.lower()

        forbidden_strings = (
            "Last Name or Password",
            "registered Last Name",
            "default password",
            "student123",
            "Abear",
            "re-enter your Student ID",
            "2025-01881",
            "2023-00011",
            "2022-00613",
            "or registered institutional email",
        )
        for forbidden in forbidden_strings:
            self.assertNotIn(
                forbidden.lower(),
                html_lower,
                f"Forbidden insecure hint/sample found on /student/login: {forbidden!r}",
            )

    def test_branding_and_auth_links_preserved(self):
        html = self._get_student_login_html()
        for expected in (
            "image1.jpg",
            "University of Southeastern Philippines",
            '<div class="auth-subtitle-strong">Student Portal</div>',
            "Continue with USeP Google Account (@usep.edu.ph)",
            "Back to Faculty Portal",
        ):
            self.assertIn(expected, html)


if __name__ == "__main__":
    unittest.main()
