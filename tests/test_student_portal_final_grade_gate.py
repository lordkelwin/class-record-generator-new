"""
Non-destructive tests verifying Student Portal Final Grade gating behind Course Exit Survey:
  1. `templates/student_dashboard.html` keeps Midterm Grade, Finals Grade, Class Rank,
     Percentile, and individual assessment scores visible at all times, while locking ONLY
     Final Grade (AFG, Transmuted Grade, Final Academic Standing / PASSED) behind
     "🔒 Complete Course Exit Survey to View Final Grade" until survey completion.
  2. Clicking the lock card / CTA button triggers the Course Exit Survey modal/scroll,
     and submitting the survey immediately refreshes performance data (`loadCoursePerformance`
     / `renderPerformanceDashboard`) without needing a hard browser reload.
  3. End-to-end integration with `/api/student/courses/<cid>/performance` and
     `/api/student/courses/<cid>/exit-survey` using `tempfile.TemporaryDirectory()` and
     mocked Firestore (zero touches to real DB).
"""

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app as flask_app
import config
import courses_store
import db_persistence
import firebase_persistence
import student_store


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

    def where(self, field, op, value):
        class _Q:
            def __init__(self, s):
                self._s = s

            def stream(self):
                return [
                    _FakeSnap(k, v, ref=_FakeDocRef(self._s, k))
                    for k, v in list(self._s.items())
                    if op == "==" and v.get(field) == value
                ]

        return _Q(self._store)


class _FakeFirestoreClient:
    def __init__(self):
        self._cols = {}

    def collection(self, name):
        return _FakeCollection(self._cols.setdefault(name, {}))


def _student_user(sid="2099-77001"):
    return {
        "username": sid,
        "student_id": sid,
        "full_name": "Gate, Student",
        "role": "student",
        "workflow_roles": ["student"],
        "must_change_password": False,
    }


def _extract_inline_scripts(html_text: str) -> list[str]:
    return re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html_text, flags=re.DOTALL | re.IGNORECASE)


class TestStudentPortalFinalGradeGate(unittest.TestCase):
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

        self.cid = "tmp_gate_course_1"
        self.sid = "2099-77001"
        doc = {
            "id": self.cid,
            "owner": "faculty_gate",
            "course_code": "EE 421",
            "course_title": "Power System Protection",
            "section": "BSEE 4B",
            "semester_ay": "1st Semester, A.Y. 2026-2027",
            "workflow": {"status": "approved", "signatures": [], "history": []},
            "class_record_workflow": {"status": "approved"},
            "blueprint": {
                "metadata": {
                    "course_code": "EE 421",
                    "course_title": "Power System Protection",
                    "section": "BSEE 4B",
                    "passing_percentage": 75.0,
                },
                "course_outcomes": [
                    {"co_id": "CO1", "description": "Compute fault currents."},
                    {"co_id": "CO2", "description": "Coordinate overcurrent relays."},
                ],
                "categories": [
                    {
                        "category_id": "SA1",
                        "term": "Midterm",
                        "name": "Midterm Exam",
                        "assessment_code": "SA1",
                        "assessment_type": "SA",
                        "weight_pct": 50.0,
                        "items": [{"item_id": "ME1", "name": "Midterm Exam", "max_score": 100, "co_id": "CO1"}],
                    },
                    {
                        "category_id": "SA2",
                        "term": "Finals",
                        "name": "Final Exam",
                        "assessment_code": "SA2",
                        "assessment_type": "SA",
                        "weight_pct": 50.0,
                        "items": [{"item_id": "FE1", "name": "Final Exam", "max_score": 100, "co_id": "CO2"}],
                    },
                ],
                "students": [
                    {
                        "student_id": self.sid,
                        "last_name": "Gate",
                        "first_name": "Student",
                        "name": "Gate, Student",
                        "program_year": "BSEE 4B",
                        "scores": {"ME1": 88, "FE1": 92},
                        "clo_scores": {},
                    }
                ],
            },
        }
        courses_store.save_course_doc(doc)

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

    def test_01_student_dashboard_scripts_pass_node_check_and_render_gate_logic(self):
        """Rendered student_dashboard.html JS passes node --check and keeps Midterm, Finals, Rank, Percentile, and scores visible while locking ONLY Final Grade."""
        raw_tpl = STUDENT_DASHBOARD_PATH.read_text(encoding="utf-8")
        self.assertIn("function loadCoursePerformance(", raw_tpl)
        self.assertIn("function triggerCourseExitSurveyFromLock(", raw_tpl)
        self.assertIn("await loadCoursePerformance(cid);", raw_tpl)
        self.assertIn("🔒 Complete Course Exit Survey to View Final Grade", raw_tpl)

        st_user = _student_user(self.sid)
        with patch("firebase_persistence._get_db", return_value=self.fake_db), \
             patch("app.current_user", return_value=st_user), \
             patch("auth.current_user", return_value=st_user), \
             patch("student_store.get_student_profile", return_value=st_user):
            dash_resp = self.client.get("/student/dashboard")
            self.assertEqual(dash_resp.status_code, 200)
            html = dash_resp.get_data(as_text=True)

        scripts = _extract_inline_scripts(html)
        self.assertGreater(len(scripts), 0, "No inline scripts found in rendered student_dashboard.html")

        for idx, js_src in enumerate(scripts):
            tmp_js = self.tmp_path / f"dash_script_{idx}.js"
            tmp_js.write_text(js_src, encoding="utf-8")
            proc = subprocess.run(["node", "--check", str(tmp_js)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, f"node --check failed on script {idx}: {proc.stderr}")

        # Execute the real renderPerformanceDashboard function in Node against the updated API contract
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

const basePayload = {{
  course: {{ course_id: 'tmp_gate_course_1', course_code: 'EE 421', course_title: 'Power System Protection', faculty_name: 'Faculty', section: 'BSEE 4B', semester_ay: '1st Sem' }},
  student: {{ student_id: '2099-77001', name: 'Gate, Student' }},
  class_statistics: {{ class_avg_afg: 85.0, class_avg_midterm: 84.0, class_avg_finals: 86.0, class_avg_transmuted: '2.00', highest_afg: 91.0, lowest_afg: 79.0, passing_rate: 100.0, total_students: 2 }},
  comparison: {{ midterm_diff: 4.0, finals_diff: 6.0, afg_diff: null, rank: 1, percentile: 50.0, standing_label: 'Survey Required' }},
  clo_attainment: [{{ co_id: 'CO1', description: 'Compute fault currents.', final_clo_grade: 88.0, class_avg_grade: 84.0, variance_vs_avg: 4.0, target_score_pct: 75, is_competent: true }}],
  categories: [{{ term: 'Finals', category_name: 'Final Exam', assessment_code: 'SA2', assessment_type: 'SA', assessment_grade: 92.0, class_avg_percentage: 86.0, weight_pct: 50, items: [{{ item_id: 'FE1', name: 'Final Exam', is_recorded: true, student_score: 92, max_score: 100, percentage: 92, class_avg_score: 86, class_avg_pct: 86, variance_vs_avg: 6.0, weight_pct: 50, aligned_clos: ['CO2'], acknowledged: false }}] }}],
  all_enrolled_courses: [{{ course_id: 'tmp_gate_course_1', course_code: 'EE 421', course_title: 'Power System Protection', semester_ay: '1st Sem' }}],
}};

renderPerformanceDashboard({{
  ...basePayload,
  grade_visibility: {{ all_assessments_finalized: true, unrecorded_count: 0, survey_completed: false, final_grade_unlocked: false }},
  grades: {{ midterm_grade: 88.0, finals_grade: 92.0, average_final_grade: null, transmuted_grade: null, passed: null, status_label: 'LOCKED_SURVEY_REQUIRED' }},
}});
const lockedHtml = elements.perfModalBody.innerHTML;

renderPerformanceDashboard({{
  ...basePayload,
  comparison: {{ ...basePayload.comparison, afg_diff: 5.0, standing_label: 'Above Class Average' }},
  grade_visibility: {{ all_assessments_finalized: true, unrecorded_count: 0, survey_completed: true, survey_submitted_at: '2026-11-26', final_grade_unlocked: true }},
  grades: {{ midterm_grade: 88.0, finals_grade: 92.0, average_final_grade: 90.0, transmuted_grade: '1.50', passed: true, status_label: 'PASSED' }},
}});
const unlockedHtml = elements.perfModalBody.innerHTML;

console.log(JSON.stringify({{ lockedHtml, unlockedHtml }}));
"""
        runner_js = self.tmp_path / "render_harness.js"
        runner_js.write_text(harness, encoding="utf-8")
        res = subprocess.run(["node", str(runner_js)], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Node harness failed: {res.stderr}")

        out = json.loads(res.stdout)
        locked_html = out["lockedHtml"]
        unlocked_html = out["unlockedHtml"]

        # When survey is NOT completed: Midterm, Finals, Rank, Percentile, and scores ARE visible
        self.assertIn("88.0%", locked_html)
        self.assertIn("92.0%", locked_html)
        self.assertIn("92 / 100", locked_html)
        self.assertIn("#1", locked_html)
        self.assertIn("Top 50%", locked_html)
        # Only Final Grade is locked behind Exit Survey CTA
        self.assertIn("🔒 Complete Course Exit Survey to View Final Grade", locked_html)
        self.assertIn("triggerCourseExitSurveyFromLock('tmp_gate_course_1')", locked_html)
        self.assertIn("openCourseExitSurveyModal('tmp_gate_course_1')", locked_html)
        self.assertNotIn("PASSED", locked_html)
        self.assertNotIn("1.50", locked_html)

        # When survey IS completed: Final Grade (AFG, Transmuted Grade, PASSED) unlocks
        self.assertIn("90.0%", unlocked_html)
        self.assertIn("1.50", unlocked_html)
        self.assertIn("PASSED", unlocked_html)
        self.assertIn("Final Grade Unlocked", unlocked_html)

    def test_02_student_portal_dashboard_and_api_exit_survey_flow_isolated(self):
        """End-to-end Flask test using temp SQLite + mocked Firestore verifies gating before survey and immediate unlock on submit."""
        st_user = _student_user(self.sid)
        with patch("firebase_persistence._get_db", return_value=self.fake_db), \
             patch("app.current_user", return_value=st_user), \
             patch("auth.current_user", return_value=st_user), \
             patch("student_store.get_student_profile", return_value=st_user):
            # 1. Dashboard page renders with CoE branding and Exit Survey gate controls
            dash_resp = self.client.get("/student/dashboard")
            self.assertEqual(dash_resp.status_code, 200)
            dash_html = dash_resp.get_data(as_text=True)
            self.assertIn("Complete Course Exit Survey to View Final Grade", dash_html)
            self.assertIn("loadCoursePerformance", dash_html)

            # 2. Performance endpoint before exit survey masks Final Grade while keeping Midterm & item scores visible
            perf_before = self.client.get(f"/api/student/courses/{self.cid}/performance")
            self.assertEqual(perf_before.status_code, 200)
            pb = perf_before.get_json()
            self.assertFalse(pb["grade_visibility"]["survey_completed"])
            self.assertFalse(pb["grade_visibility"]["final_grade_unlocked"])
            self.assertIsNotNone(pb["grades"]["midterm_grade"])
            self.assertIsNone(pb["grades"]["average_final_grade"])
            self.assertIsNone(pb["grades"]["transmuted_grade"])
            self.assertIsNone(pb["grades"]["passed"])
            self.assertEqual(pb["grades"]["status_label"], "LOCKED_SURVEY_REQUIRED")
            self.assertEqual(len(pb["categories"]), 2)

            # 3. Submit Course Exit Survey
            srv_resp = self.client.post(
                f"/api/student/courses/{self.cid}/exit-survey",
                json={
                    "clo_ratings": {"CO1": 5, "CO2": 5},
                    "general_ratings": {
                        "syllabus_clarity": 5,
                        "teaching_delivery": 5,
                        "assessment_fairness": 5,
                        "feedback_consultation": 5,
                    },
                    "comments": "Clear grading and feedback.",
                },
            )
            self.assertEqual(srv_resp.status_code, 200)
            self.assertTrue(srv_resp.get_json()["is_completed"])

            # 4. Performance endpoint immediately unlocks Final Grade
            perf_after = self.client.get(f"/api/student/courses/{self.cid}/performance")
            self.assertEqual(perf_after.status_code, 200)
            pa = perf_after.get_json()
            self.assertTrue(pa["grade_visibility"]["survey_completed"])
            self.assertTrue(pa["grade_visibility"]["final_grade_unlocked"])
            self.assertIsNotNone(pa["grades"]["average_final_grade"])
            self.assertIsNotNone(pa["grades"]["transmuted_grade"])
            self.assertEqual(pa["grades"]["status_label"], "PASSED")


if __name__ == "__main__":
    unittest.main()
