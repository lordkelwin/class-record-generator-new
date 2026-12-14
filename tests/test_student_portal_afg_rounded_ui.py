"""
Non-destructive UI & script verification tests for Student Portal AFG (Final, Rounded):
  1. Extracted inline <script> blocks of `templates/student_dashboard.html` pass `node --check`.
  2. `computeRoundedAfg` handles explicit `average_final_grade_rounded`, `afg_rounded`, and
     half-up fallback rounding from `average_final_grade`.
  3. Headless Node.js DOM rendering test for `renderPerformanceDashboard`:
     - Locked (`survey_completed: false`, `final_grade_unlocked: false`): Midterm & Finals
       grades stay visible while `AFG (FINAL, ROUNDED)` and `TRANSMUTED GRADE` remain masked
       behind `Complete Course Exit Survey to View Final Grade`.
     - Unlocked (`average_final_grade: 74.5`, `average_final_grade_rounded: 75`,
       `transmuted_grade: "3.00"`, `passed: true`): renders `AFG (FINAL, ROUNDED)`, `75%`,
       `Exact AFG: 74.5%`, and `3.00` cleanly.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import accdb_curriculum
import config
import courses_store
import db_persistence
import student_store

if "app" not in sys.modules:
    _orig_use_fb = config.USE_FIREBASE
    config.USE_FIREBASE = False
    try:
        with patch.object(accdb_curriculum, "sync_accdb_to_catalog_and_db", return_value=None), \
             patch.object(student_store, "sync_all_course_students_to_store", return_value=None):
            import app as flask_app
    finally:
        config.USE_FIREBASE = _orig_use_fb
else:
    import app as flask_app


ROOT_DIR = Path(__file__).resolve().parent.parent
STUDENT_DASHBOARD_PATH = ROOT_DIR / "templates" / "student_dashboard.html"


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


class _FakeCollection:
    def __init__(self, store_dict):
        self._store = store_dict

    def document(self, doc_id):
        return _FakeDocRef(self._store, doc_id)

    def stream(self):
        return [_FakeSnap(k, v, ref=_FakeDocRef(self._store, k)) for k, v in list(self._store.items())]


class _FakeFirestoreClient:
    def __init__(self):
        self._cols = {}

    def collection(self, name):
        return _FakeCollection(self._cols.setdefault(name, {}))


def _student_user(sid="2099-88001"):
    return {
        "username": sid,
        "student_id": sid,
        "full_name": "Rounded, Student",
        "role": "student",
        "workflow_roles": ["student"],
        "must_change_password": False,
    }


def _extract_inline_scripts(html_text: str) -> list[str]:
    return re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html_text, flags=re.DOTALL | re.IGNORECASE)


class TestStudentPortalAfgRoundedUi(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmpdir.name)
        self.fake_db = _FakeFirestoreClient()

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
        self.sid = "2099-88001"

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

    def test_01_template_scripts_pass_node_check_and_render_rounded_afg_states(self):
        raw_tpl = STUDENT_DASHBOARD_PATH.read_text(encoding="utf-8")
        self.assertIn("function computeRoundedAfg(", raw_tpl)
        self.assertIn("AFG (FINAL, ROUNDED)", raw_tpl)
        self.assertIn("Exact AFG:", raw_tpl)

        # Verify raw template inline <script> blocks (with Jinja tokens normalized) pass node --check
        raw_scripts = _extract_inline_scripts(raw_tpl)
        self.assertGreater(len(raw_scripts), 0)
        for idx, js_src in enumerate(raw_scripts):
            sanitized = re.sub(r'"\{\{.*?\}\}"|\'\{\{.*?\}\}\'|\{\{.*?\}\}', '""', js_src, flags=re.DOTALL)
            sanitized = re.sub(r"\{%.*?%\}", "", sanitized, flags=re.DOTALL)
            tmp_js = self.tmp_path / f"raw_script_{idx}.js"
            tmp_js.write_text(sanitized, encoding="utf-8")
            proc = subprocess.run(["node", "--check", str(tmp_js)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, f"node --check failed on raw script {idx}: {proc.stderr}")

        # Verify rendered template inline <script> blocks pass node --check
        st_user = _student_user(self.sid)
        with patch("firebase_persistence._get_db", return_value=self.fake_db), \
             patch("app.current_user", return_value=st_user), \
             patch("auth.current_user", return_value=st_user), \
             patch("student_store.get_student_profile", return_value=st_user):
            dash_resp = self.client.get("/student/dashboard")
            self.assertEqual(dash_resp.status_code, 200)
            html = dash_resp.get_data(as_text=True)

        scripts = _extract_inline_scripts(html)
        self.assertGreater(len(scripts), 0)
        for idx, js_src in enumerate(scripts):
            tmp_js = self.tmp_path / f"rendered_script_{idx}.js"
            tmp_js.write_text(js_src, encoding="utf-8")
            proc = subprocess.run(["node", "--check", str(tmp_js)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, f"node --check failed on rendered script {idx}: {proc.stderr}")

        main_script = max(scripts, key=len)
        harness = f"""
const elements = {{
  perfModalTitle: {{ textContent: '' }},
  perfModalSubtitle: {{ textContent: '' }},
  perfModalBody: {{ innerHTML: '' }},
  studentPerformanceInlineView: {{ style: {{ display: 'block' }}, scrollIntoView: () => {{}} }},
}};
global.document = {{
  getElementById: (id) => elements[id] || {{ style: {{}}, textContent: '', innerHTML: '', classList: {{ toggle: () => {{}}, add: () => {{}}, remove: () => {{}} }}, scrollIntoView: () => {{}} }},
  querySelectorAll: () => [],
  querySelector: () => null,
  addEventListener: () => {{}},
}};
global.window = {{ addEventListener: () => {{}}, scrollTo: () => {{}}, location: {{ reload: () => {{}} }} }};
global.sessionStorage = {{ getItem: () => null, setItem: () => {{}} }};
global.localStorage = {{ getItem: () => null, setItem: () => {{}} }};
global.CSS = {{ escape: (s) => String(s) }};

{main_script}

const roundingChecks = {{
  explicitRounded: computeRoundedAfg({{ average_final_grade: 74.4, average_final_grade_rounded: 75 }}),
  aliasRounded: computeRoundedAfg({{ afg_rounded: 88 }}),
  fallbackHalfUp745: computeRoundedAfg({{ average_final_grade: 74.5 }}),
  fallbackHalfDown7449: computeRoundedAfg({{ average_final_grade: 74.49 }}),
  nullInput: computeRoundedAfg(null),
  missingGrade: computeRoundedAfg({{ average_final_grade: null }}),
}};

const basePayload = {{
  course: {{ course_id: 'tmp_afg_rnd_1', course_code: 'EE 422', course_title: 'Electrical Machine Design', faculty_name: 'Faculty', section: 'BSEE 4A', semester_ay: '1st Sem' }},
  student: {{ student_id: '2099-88001', name: 'Rounded, Student' }},
  class_statistics: {{ class_avg_afg: 84.5, class_avg_afg_rounded: 85, class_avg_midterm: 84.0, class_avg_finals: 85.0, class_avg_transmuted: '2.00', highest_afg: 91.0, lowest_afg: 74.5, passing_rate: 100.0, total_students: 2 }},
  comparison: {{ midterm_diff: -9.0, finals_diff: -11.0, afg_diff: null, rank: null, percentile: null, standing_label: 'Survey Required' }},
  clo_attainment: [{{ co_id: 'CO1', description: 'Analyze machine parameters.', final_clo_grade: 75.0, class_avg_grade: 84.0, variance_vs_avg: -9.0, target_score_pct: 75, is_competent: true }}],
  categories: [],
  all_enrolled_courses: [{{ course_id: 'tmp_afg_rnd_1', course_code: 'EE 422', course_title: 'Electrical Machine Design', semester_ay: '1st Sem' }}],
}};

renderPerformanceDashboard({{
  ...basePayload,
  grade_visibility: {{ all_assessments_finalized: true, unrecorded_count: 0, survey_completed: false, final_grade_unlocked: false }},
  grades: {{ midterm_grade: 75.0, finals_grade: 74.0, average_final_grade: null, average_final_grade_rounded: null, transmuted_grade: null, passed: null, status_label: 'LOCKED_SURVEY_REQUIRED' }},
}});
const lockedHtml = elements.perfModalBody.innerHTML;

renderPerformanceDashboard({{
  ...basePayload,
  comparison: {{ ...basePayload.comparison, afg_diff: -10.0, rank: 2, percentile: 100.0, standing_label: 'Below Class Average' }},
  grade_visibility: {{ all_assessments_finalized: true, unrecorded_count: 0, survey_completed: true, survey_submitted_at: '2026-12-14', final_grade_unlocked: true }},
  grades: {{ midterm_grade: 75.0, finals_grade: 74.0, average_final_grade: 74.5, average_final_grade_rounded: 75, transmuted_grade: '3.00', passed: true, status_label: 'PASSED' }},
}});
const unlockedHtml = elements.perfModalBody.innerHTML;

renderPerformanceDashboard({{
  ...basePayload,
  comparison: {{ ...basePayload.comparison, afg_diff: -10.0, rank: 2, percentile: 100.0, standing_label: 'Below Class Average' }},
  grade_visibility: {{ all_assessments_finalized: true, unrecorded_count: 0, survey_completed: true, survey_submitted_at: '2026-12-14', final_grade_unlocked: true }},
  grades: {{ midterm_grade: 75.0, finals_grade: 74.0, average_final_grade: 74.5, transmuted_grade: '3.00', passed: true, status_label: 'PASSED' }},
}});
const unlockedFallbackHtml = elements.perfModalBody.innerHTML;

console.log(JSON.stringify({{ roundingChecks, lockedHtml, unlockedHtml, unlockedFallbackHtml }}));
"""
        runner_js = self.tmp_path / "render_rounded_harness.js"
        runner_js.write_text(harness, encoding="utf-8")
        res = subprocess.run(["node", str(runner_js)], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Node harness failed: {res.stderr}")

        out = json.loads(res.stdout)
        checks = out["roundingChecks"]
        self.assertEqual(checks["explicitRounded"], 75)
        self.assertEqual(checks["aliasRounded"], 88)
        self.assertEqual(checks["fallbackHalfUp745"], 75)
        self.assertEqual(checks["fallbackHalfDown7449"], 74)
        self.assertIsNone(checks["nullInput"])
        self.assertIsNone(checks["missingGrade"])

        locked_html = out["lockedHtml"]
        # Midterm and Finals remain visible when survey is incomplete
        self.assertIn("MIDTERM GRADE", locked_html)
        self.assertIn("75.0%", locked_html)
        self.assertIn("FINALS GRADE", locked_html)
        self.assertIn("74.0%", locked_html)
        # AFG (FINAL, ROUNDED) and TRANSMUTED GRADE are masked behind Exit Survey gate
        self.assertIn("AFG (FINAL, ROUNDED)", locked_html)
        self.assertIn("TRANSMUTED GRADE", locked_html)
        self.assertIn("🔒 Complete Course Exit Survey to View Final Grade", locked_html)
        self.assertIn("Complete Course Exit Survey to View Final Grade", locked_html)
        self.assertNotIn("Exact AFG:", locked_html)
        self.assertNotIn("3.00", locked_html)
        self.assertNotIn("PASSED", locked_html)

        for variant_html in (out["unlockedHtml"], out["unlockedFallbackHtml"]):
            self.assertIn("AFG (FINAL, ROUNDED)", variant_html)
            self.assertIn(">75%<", variant_html)
            self.assertIn("Exact AFG: 74.5%", variant_html)
            self.assertIn("3.00", variant_html)
            self.assertIn("PASSED", variant_html)
            self.assertIn("85% (2.00)", variant_html)


if __name__ == "__main__":
    unittest.main()
