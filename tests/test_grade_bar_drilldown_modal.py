"""
Tests for Grade Outcomes Bar Drilldown & Student Roster Pop-Up Modal:
  1. Backend `students_by_bracket` in `grade_analytics_engine.py` & `GET /api/dashboard/grade-outcomes`
     (single-course and multi-course aggregate modes, across 1.00..3.00, 5.00, INC, DRP).
  2. Frontend `static/grade_outcomes_charts.js` in Node.js DOM mock:
     - `computeFromClassRecord()` `students_by_bracket`
     - Clickable bars (`.go-bar-hit` role/tabindex/aria-label, chart caption)
     - Bar click & keyboard `Enter` opening `#goBracketStudentsModal` in Class Record & Dashboard
     - Exact columns (`Student ID`, `Full Name`, `Course / Section`, `AFG`, `AFG (Final, Rounded)`,
       `Transmuted Grade / Remark`)
     - Empty-bar state, Close button / backdrop / `Escape` dismissal
     - Light Mode & Night Mode (`html[data-theme="dark"]`) styles
     - Preserved Highlighted Course priority & scope toggle
"""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.security import generate_password_hash

import app as flask_app
import auth
import config
import courses_store
import db_persistence
import grade_analytics_engine
import student_store


ROOT_DIR = Path(__file__).resolve().parent.parent
CHARTS_JS_PATH = ROOT_DIR / "static" / "grade_outcomes_charts.js"


def _make_course(
    cid: str,
    course_code: str,
    program_code: str,
    owner: str,
    faculty_name: str,
    students: list,
    section: str = "A",
) -> dict:
    return {
        "id": cid,
        "course_id": cid,
        "owner": owner,
        "authors": [owner],
        "course_code": course_code,
        "course_title": f"Title for {course_code}",
        "section": section,
        "semester_ay": "1st Semester, A.Y. 2026-2027",
        "workflow": {
            "status": "approved",
            "approval_stage": "approved",
            "approved": True,
            "is_locked": True,
            "dean_approved": True,
            "signatures": [],
            "history": [],
        },
        "class_record_workflow": {"status": "draft", "cycle": 1},
        "blueprint": {
            "metadata": {
                "course_code": course_code,
                "course_title": f"Title for {course_code}",
                "section": section,
                "program_code": program_code,
                "programs": [program_code],
                "semester_ay": "1st Semester, A.Y. 2026-2027",
                "passing_percentage": 75.0,
                "midterm_weight": 50.0,
                "finals_weight": 50.0,
                "grading_system_type": "two_term",
                "faculty_name": faculty_name,
            },
            "course_outcomes": [
                {"co_id": "CLO1", "description": "Analyze principles"},
                {"co_id": "CLO2", "description": "Solve systems"},
            ],
            "categories": [
                {
                    "category_id": "MID_SA1",
                    "term": "Midterm",
                    "assessment_type": "SA",
                    "assessment_code": "SA1",
                    "name": "Midterm Exam",
                    "weight_pct": 100.0,
                    "items": [
                        {
                            "item_id": "Q1",
                            "name": "Midterm",
                            "max_score": 100.0,
                            "co_id": "CLO1",
                            "weight_pct": 100.0,
                            "clo_points": {"CLO1": 100.0},
                        }
                    ],
                },
                {
                    "category_id": "FIN_SA2",
                    "term": "Finals",
                    "assessment_type": "SA",
                    "assessment_code": "SA2",
                    "name": "Final Exam",
                    "weight_pct": 100.0,
                    "items": [
                        {
                            "item_id": "FE1",
                            "name": "Finals",
                            "max_score": 100.0,
                            "co_id": "CLO2",
                            "weight_pct": 100.0,
                            "clo_points": {"CLO2": 100.0},
                        }
                    ],
                },
            ],
            "students": students,
            "class_record_initialized": True,
            "removed_student_ids": [],
        },
    }


def _student_with_score(sid: str, raw_score: float, name: str = "", **extra) -> dict:
    st = {
        "student_id": sid,
        "name": name or f"Student, {sid}",
        "scores": {
            "Q1__CLO1": raw_score,
            "Q1": raw_score,
            "FE1__CLO2": raw_score,
            "FE1": raw_score,
        },
        "clo_scores": {
            "Q1__CLO1": raw_score,
            "FE1__CLO2": raw_score,
        },
    }
    st.update(extra)
    return st


class TestGradeBarDrilldownBackend(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_data = self.tmpdir.name
        self.tmp_db = os.path.join(self.tmp_data, "test_drilldown.db")
        self.tmp_students = os.path.join(self.tmp_data, "students.json")
        self.tmp_courses = os.path.join(self.tmp_data, "courses")
        self.tmp_users = os.path.join(self.tmp_data, "users.json")
        os.makedirs(self.tmp_courses, exist_ok=True)

        with open(self.tmp_students, "w", encoding="utf-8") as f:
            json.dump({}, f)
        with open(self.tmp_users, "w", encoding="utf-8") as f:
            json.dump({}, f)

        self.patches = [
            patch.object(config, "USE_FIREBASE", False),
            patch.object(config, "DATA_DIR", self.tmp_data),
            patch.object(config, "DATABASE_PATH", self.tmp_db),
            patch.object(config, "COURSES_DIR", self.tmp_courses),
            patch.object(config, "STUDENTS_JSON_PATH", self.tmp_students),
            patch.object(config, "USERS_JSON_PATH", self.tmp_users),
            patch.object(db_persistence, "DATA_DIR", self.tmp_data),
            patch.object(db_persistence, "DB_PATH", self.tmp_db),
            patch.object(db_persistence, "COURSES_BASE_DIR", self.tmp_courses),
            patch.object(db_persistence, "STUDENTS_JSON_PATH", self.tmp_students),
            patch.object(db_persistence, "USERS_JSON_PATH", self.tmp_users),
            patch.object(courses_store, "DATA_DIR", self.tmp_data),
            patch.object(courses_store, "COURSES_BASE_DIR", self.tmp_courses),
            patch.object(student_store, "DATA_DIR", self.tmp_data),
            patch.object(student_store, "STUDENTS_FILE", self.tmp_students),
            patch.object(student_store, "COURSES_BASE_DIR", self.tmp_courses),
            patch.object(auth, "DATA_DIR", self.tmp_data),
            patch.object(auth, "USERS_FILE", self.tmp_users),
        ]
        for p in self.patches:
            p.start()

        flask_app.app.config["TESTING"] = True
        self.client = flask_app.app.test_client()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmpdir.cleanup()

    def _seed_users(self):
        pw = generate_password_hash("pass123")
        users = {
            "faculty_ee1": {
                "username": "faculty_ee1",
                "full_name": "Engr. EE One",
                "role": "faculty",
                "workflow_roles": [],
                "program_codes": ["EE"],
                "password_hash": pw,
            },
            "ph_ee": {
                "username": "ph_ee",
                "full_name": "Engr. PH EE",
                "role": "program_head",
                "workflow_roles": ["program_head"],
                "program_codes": ["EE"],
                "password_hash": pw,
            },
            "dean_user": {
                "username": "dean_user",
                "full_name": "Dr. College Dean",
                "role": "dean",
                "workflow_roles": ["dean"],
                "program_codes": ["*"],
                "password_hash": pw,
            },
        }
        auth._save_users(users)
        return users

    def _login(self, username: str):
        with self.client.session_transaction() as sess:
            sess["username"] = username

    def test_01_summarize_course_students_by_bracket_all_12_brackets_and_sort(self):
        students = [
            _student_with_score("S_100", 96.0, name="Alpha, One"),      # AFG 98.0 -> 1.00
            _student_with_score("S_125", 92.0, name="Bravo, Two"),      # AFG 96.0 -> 1.25
            _student_with_score("S_150", 86.0, name="Charlie, Three"),  # AFG 93.0 -> 1.50
            _student_with_score("S_175B", 80.0, name="Zulu, Four"),     # AFG 90.0 -> 1.75
            _student_with_score("S_175A", 80.0, name="Delta, Four"),    # AFG 90.0 -> 1.75
            _student_with_score("S_200", 74.0, name="Echo, Five"),      # AFG 87.0 -> 2.00
            _student_with_score("S_225", 68.0, name="Foxtrot, Six"),    # AFG 84.0 -> 2.25
            _student_with_score("S_250", 62.0, name="Golf, Seven"),     # AFG 81.0 -> 2.50
            _student_with_score("S_275", 56.0, name="Hotel, Eight"),    # AFG 78.0 -> 2.75
            _student_with_score("S_300", 49.0, name="India, Nine"),     # AFG 74.5 -> 75 -> 3.00
            _student_with_score("S_500", 40.0, name="Juliet, Ten"),     # AFG 70.0 -> 5.00
            _student_with_score("S_INC", 20.0, name="Kilo, Inc", grade_status="INC"),
            _student_with_score("S_DRP", 95.0, name="Lima, Drp", status="DRP"),
        ]
        doc = _make_course("CID_12B", "EE 301", "EE", "faculty_ee1", "Engr. EE One", students, section="3A")
        summary = grade_analytics_engine.summarize_course_grade_outcomes(doc)

        self.assertIn("students_by_bracket", summary)
        sbb = summary["students_by_bracket"]
        self.assertEqual(list(sbb.keys()), grade_analytics_engine.TRANSMUTED_BRACKETS)

        # Verify sorting by (name.lower(), student_id) inside 1.75
        self.assertEqual([s["student_id"] for s in sbb["1.75"]], ["S_175A", "S_175B"])

        # Verify payload fields across Passed, Failed, Incomplete, Dropped
        st_300 = sbb["3.00"][0]
        self.assertEqual(st_300["student_id"], "S_300")
        self.assertEqual(st_300["name"], "India, Nine")
        self.assertEqual(st_300["course_id"], "CID_12B")
        self.assertEqual(st_300["course_code"], "EE 301")
        self.assertEqual(st_300["course_title"], "Title for EE 301")
        self.assertEqual(st_300["section"], "3A")
        self.assertEqual(st_300["afg"], 74.5)
        self.assertEqual(st_300["afg_rounded"], 75)
        self.assertEqual(st_300["transmuted_grade"], "3.00")
        self.assertEqual(st_300["remark"], "Passed")
        self.assertEqual(st_300["outcome_category"], "passed")

        st_500 = sbb["5.00"][0]
        self.assertEqual(st_500["transmuted_grade"], "5.00")
        self.assertEqual(st_500["remark"], "Failed")
        self.assertEqual(st_500["outcome_category"], "failed")

        st_inc = sbb["INC"][0]
        self.assertEqual(st_inc["transmuted_grade"], "INC")
        self.assertEqual(st_inc["remark"], "Incomplete")
        self.assertEqual(st_inc["outcome_category"], "incomplete")

        st_drp = sbb["DRP"][0]
        self.assertEqual(st_drp["transmuted_grade"], "DRP")
        self.assertEqual(st_drp["remark"], "Dropped")
        self.assertEqual(st_drp["outcome_category"], "dropped")

    def test_02_dashboard_api_students_by_bracket_single_and_aggregate(self):
        self._seed_users()
        c_ee_b = _make_course(
            "CID_EE_B",
            "EE 202",
            "EE",
            "faculty_ee1",
            "Engr. EE One",
            [
                _student_with_score("E_B1", 96.0, name="Zed, B1"),             # 1.00
                _student_with_score("E_B2", 40.0, name="Amy, B2"),             # 5.00
                _student_with_score("E_B3", 20.0, name="Ben, B3", grade_status="INC"),
            ],
            section="B",
        )
        c_ee_a = _make_course(
            "CID_EE_A",
            "EE 101",
            "EE",
            "faculty_ee1",
            "Engr. EE One",
            [
                _student_with_score("E_A2", 96.0, name="Yen, A2"),             # 1.00
                _student_with_score("E_A1", 96.0, name="Aaron, A1"),           # 1.00
                _student_with_score("E_A3", 49.0, name="Carl, A3"),            # 3.00
                _student_with_score("E_A4", 88.0, name="Dan, A4", status="DRP"),
            ],
            section="A",
        )
        c_ce_a = _make_course(
            "CID_CE_A",
            "CE 101",
            "CE",
            "other_ce",
            "Engr. CE",
            [
                _student_with_score("C_A1", 96.0, name="Cora, C1"),            # 1.00
                _student_with_score("C_A2", 30.0, name="Chris, C2"),           # 5.00
            ],
            section="A",
        )
        for d in (c_ee_b, c_ee_a, c_ce_a):
            courses_store.save_course_doc(d)

        # 1. College aggregate mode (dean)
        self._login("dean_user")
        r_agg = self.client.get("/api/dashboard/grade-outcomes")
        self.assertEqual(r_agg.status_code, 200)
        d_agg = r_agg.get_json()
        self.assertIn("students_by_bracket", d_agg)
        sbb_agg = d_agg["students_by_bracket"]
        self.assertEqual(set(sbb_agg.keys()), set(grade_analytics_engine.TRANSMUTED_BRACKETS))

        # Sorted by (course_code, section, name.lower(), student_id)
        self.assertEqual(
            [(s["course_code"], s["student_id"]) for s in sbb_agg["1.00"]],
            [("CE 101", "C_A1"), ("EE 101", "E_A1"), ("EE 101", "E_A2"), ("EE 202", "E_B1")],
        )
        self.assertEqual([s["student_id"] for s in sbb_agg["3.00"]], ["E_A3"])
        self.assertEqual([s["student_id"] for s in sbb_agg["5.00"]], ["C_A2", "E_B2"])
        self.assertEqual([s["student_id"] for s in sbb_agg["INC"]], ["E_B3"])
        self.assertEqual([s["student_id"] for s in sbb_agg["DRP"]], ["E_A4"])
        self.assertEqual(sum(len(v) for v in sbb_agg.values()), d_agg["summary"]["total_students"])

        # 2. Single-course mode (?course_id=CID_EE_A)
        r_single = self.client.get("/api/dashboard/grade-outcomes?course_id=CID_EE_A")
        self.assertEqual(r_single.status_code, 200)
        d_single = r_single.get_json()
        sbb_single = d_single["students_by_bracket"]
        self.assertEqual([s["student_id"] for s in sbb_single["1.00"]], ["E_A1", "E_A2"])
        self.assertEqual([s["student_id"] for s in sbb_single["3.00"]], ["E_A3"])
        self.assertEqual([s["student_id"] for s in sbb_single["DRP"]], ["E_A4"])
        self.assertEqual(sbb_single["5.00"], [])
        self.assertEqual(sbb_single["INC"], [])

        # 3. Program Head EE cannot see CE students in students_by_bracket
        self._login("ph_ee")
        r_ph = self.client.get("/api/dashboard/grade-outcomes")
        self.assertEqual(r_ph.status_code, 200)
        sbb_ph = r_ph.get_json()["students_by_bracket"]
        all_ph_ids = [s["student_id"] for arr in sbb_ph.values() for s in arr]
        self.assertNotIn("C_A1", all_ph_ids)
        self.assertNotIn("C_A2", all_ph_ids)
        self.assertEqual(len(all_ph_ids), 7)


class TestGradeBarDrilldownFrontend(unittest.TestCase):
    def test_01_node_syntax_and_theme_css_rules(self):
        proc = subprocess.run(["node", "--check", str(CHARTS_JS_PATH)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"node --check failed: {proc.stderr}")

        js_src = CHARTS_JS_PATH.read_text(encoding="utf-8")
        for token in (
            "openBracketStudentsModal",
            "closeBracketStudentsModal",
            "goBracketStudentsModal",
            "Click any bar to view matching students",
            'role="button"',
            'html[data-theme=\\"dark\\"] .go-modal-dialog',
            'html[data-theme=\\"dark\\"] .go-bar-hit',
            ".go-bar-hit:focus-visible",
        ):
            self.assertIn(token, js_src, f"Missing expected JS/CSS token: {token}")

    def test_02_interactive_drilldown_modal_in_class_record_and_dashboard(self):
        node_script = r"""
const assert = require("assert");

function decodeHtmlAttr(s) {
  return String(s || "")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&amp;/g, "&");
}

function makeClassList() {
  const set = new Set();
  return {
    add: (c) => set.add(c),
    remove: (c) => set.delete(c),
    contains: (c) => set.has(c),
    _set: set
  };
}

function makeMockElement(tagName, id) {
  const listeners = {};
  const attrs = {};
  const classList = makeClassList();
  let _innerHTML = "";
  let _parsedHits = [];
  let _parsedCloseBtns = [];

  const el = {
    tagName: String(tagName || "DIV").toUpperCase(),
    id: id || "",
    className: "",
    textContent: "",
    value: "",
    style: {},
    dataset: {},
    classList,
    children: [],
    appendChild(child) {
      el.children.push(child);
      if (child && child.id) elementsById[child.id] = child;
      return child;
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k] !== undefined ? attrs[k] : null; },
    addEventListener(type, fn) {
      if (!listeners[type]) listeners[type] = [];
      listeners[type].push(fn);
    },
    dispatchEvent(type, ev) {
      const fns = listeners[type] || [];
      fns.forEach((fn) => fn(ev));
    },
    focus() {},
    closest(selector) {
      if (selector === "[data-go-scope]" && attrs["data-go-scope"]) return el;
      if (selector === "[data-go-modal-close]" && attrs["data-go-modal-close"]) return el;
      return null;
    },
    querySelector(selector) {
      if (selector === "svg.go-svg") return makeMockElement("SVG");
      if (selector === ".go-svg-tooltip") return makeMockElement("DIV");
      if (selector === ".go-svg-wrap") return makeMockElement("DIV");
      return null;
    },
    querySelectorAll(selector) {
      if (selector === ".go-bar-hit") return _parsedHits;
      if (selector === "[data-go-modal-close]") return _parsedCloseBtns;
      return [];
    },
    get innerHTML() {
      return _innerHTML;
    },
    set innerHTML(val) {
      _innerHTML = String(val || "");
      _parsedHits = [];
      _parsedCloseBtns = [];

      // Parse .go-bar-hit elements from SVG markup
      const hitRe = /<rect\b([^>]*class="[^"]*\bgo-bar-hit\b[^"]*"[^>]*)>/g;
      let m;
      while ((m = hitRe.exec(_innerHTML)) !== null) {
        const hit = makeMockElement("RECT");
        const attrText = m[1];
        const attrRe = /([a-zA-Z0-9_-]+)="([^"]*)"/g;
        let am;
        while ((am = attrRe.exec(attrText)) !== null) {
          hit.setAttribute(am[1], decodeHtmlAttr(am[2]));
        }
        _parsedHits.push(hit);
      }

      // Parse [data-go-modal-close] buttons from modal markup
      const closeRe = /<button\b([^>]*data-go-modal-close="1"[^>]*)>/g;
      while ((m = closeRe.exec(_innerHTML)) !== null) {
        const btn = makeMockElement("BUTTON");
        btn.setAttribute("data-go-modal-close", "1");
        _parsedCloseBtns.push(btn);
      }
    }
  };
  return el;
}

const elementsById = {
  crGradeOutcomesPanel: makeMockElement("DIV", "crGradeOutcomesPanel"),
  dashGradeOutcomesMount: makeMockElement("DIV", "dashGradeOutcomesMount"),
  dashGradeProgramFilterWrap: makeMockElement("DIV", "dashGradeProgramFilterWrap"),
  dashGradeProgramFilter: makeMockElement("SELECT", "dashGradeProgramFilter"),
  dashGradeCourseFilter: makeMockElement("SELECT", "dashGradeCourseFilter"),
  dashGradeScopeBadge: makeMockElement("SPAN", "dashGradeScopeBadge")
};

const docListeners = {};
const bodyEl = makeMockElement("BODY");
const headEl = makeMockElement("HEAD");

global.document = {
  documentElement: {
    getAttribute: (k) => (k === "data-theme" ? "dark" : ""),
    dataset: { theme: "dark" }
  },
  head: headEl,
  body: bodyEl,
  getElementById: (id) => elementsById[id] || null,
  createElement: (tag) => makeMockElement(tag),
  addEventListener: (type, fn) => {
    if (!docListeners[type]) docListeners[type] = [];
    docListeners[type].push(fn);
  },
  dispatchEvent: (type, ev) => {
    (docListeners[type] || []).forEach((fn) => fn(ev));
  }
};
global.window = global;

const singleCoursePayload = {
  success: true,
  scope: {
    scope_tier: "faculty",
    scope_label: "Faculty Handled Courses",
    role_badge: "Faculty",
    can_select_program: false,
    is_single_course: true
  },
  available_programs: [],
  available_courses: [
    { id: "C1", course_id: "C1", course_code: "EE 201", course_title: "Circuits I", section: "2A" },
    { id: "C2", course_id: "C2", course_code: "EE 202", course_title: "Circuits II", section: "2B" }
  ],
  summary: {
    total_students: 2,
    courses_count: 1,
    passed: { count: 1, pct: 50.0 },
    failed: { count: 1, pct: 50.0 },
    dropped: { count: 0, pct: 0.0 },
    incomplete: { count: 0, pct: 0.0 }
  },
  distribution: [
    { bracket: "1.00", count: 1, pct: 50.0, group: "passed" },
    { bracket: "5.00", count: 1, pct: 50.0, group: "failed" }
  ],
  students_by_bracket: {
    "1.00": [
      {
        student_id: "2026-1001",
        name: "Reyes, Ana",
        course_id: "C1",
        course_code: "EE 201",
        course_title: "Circuits I",
        section: "2A",
        afg: 98.4,
        afg_rounded: 98,
        transmuted_grade: "1.00",
        remark: "Passed",
        outcome_category: "passed"
      }
    ],
    "5.00": [
      {
        student_id: "2026-1002",
        name: "Cruz, Ben",
        course_id: "C1",
        course_code: "EE 201",
        course_title: "Circuits I",
        section: "2A",
        afg: 71.2,
        afg_rounded: 71,
        transmuted_grade: "5.00",
        remark: "Failed",
        outcome_category: "failed"
      }
    ]
  }
};

const aggregatePayload = {
  success: true,
  scope: {
    scope_tier: "college",
    scope_label: "College of Engineering (All Programs)",
    role_badge: "College Dean",
    can_select_program: true,
    selected_program: "ALL",
    is_single_course: false
  },
  available_programs: [{ code: "ALL", label: "All Programs" }, { code: "BSEE", label: "BSEE" }],
  available_courses: singleCoursePayload.available_courses,
  summary: {
    total_students: 3,
    courses_count: 2,
    passed: { count: 2, pct: 66.7 },
    failed: { count: 0, pct: 0.0 },
    dropped: { count: 0, pct: 0.0 },
    incomplete: { count: 1, pct: 33.3 }
  },
  distribution: [
    { bracket: "1.75", count: 2, pct: 66.7, group: "passed" },
    { bracket: "INC", count: 1, pct: 33.3, group: "incomplete" }
  ],
  students_by_bracket: {
    "1.75": [
      {
        student_id: "2026-1001",
        name: "Reyes, Ana",
        course_id: "C1",
        course_code: "EE 201",
        course_title: "Circuits I",
        section: "2A",
        afg: 90.25,
        afg_rounded: 90,
        transmuted_grade: "1.75",
        remark: "Passed",
        outcome_category: "passed"
      },
      {
        student_id: "2026-2001",
        name: "<script>xss</script>",
        course_id: "C2",
        course_code: "EE 202",
        course_title: "Circuits II",
        section: "2B",
        afg: 91.1,
        afg_rounded: 91,
        transmuted_grade: "1.75",
        remark: "Passed",
        outcome_category: "passed"
      }
    ],
    "INC": [
      {
        student_id: "2026-2002",
        name: "Santos, Leo",
        course_id: "C2",
        course_code: "EE 202",
        course_title: "Circuits II",
        section: "2B",
        afg: 60.0,
        afg_rounded: 60,
        transmuted_grade: "INC",
        remark: "Incomplete",
        outcome_category: "incomplete"
      }
    ]
  }
};

const fetchUrls = [];
global.fetch = async (url) => {
  fetchUrls.push(url);
  const isSingle = url.includes("course_id=C1");
  return {
    ok: true,
    status: 200,
    json: async () => (isSingle ? singleCoursePayload : aggregatePayload)
  };
};

const GradeOutcomesUI = require(process.env.CHARTS_JS_PATH);

(async () => {
  // 1. computeFromClassRecord returns sorted students_by_bracket across brackets
  const bp = {
    course_id: "CR_1",
    metadata: { course_code: "EE 305", course_title: "Power Systems", section: "3A" },
    students: [
      { student_id: "S02", name: "Zara, Zoe" },
      { student_id: "S01", name: "Alba, Mia" },
      { student_id: "S03", name: "Bautista, Kai", grade_status: "INC" },
      { student_id: "S04", name: "Diaz, Nina", status: "DRP" },
      { student_id: "S05", name: "Flores, Eli" }
    ]
  };
  const sr = [
    { afg: 90.4, afg_rounded: 90 },  // 1.75
    { afg: 90.1, afg_rounded: 90 },  // 1.75
    { afg: 62.0, afg_rounded: 62 },  // INC
    { afg: 95.0, afg_rounded: 95 },  // DRP
    { afg: 70.0, afg_rounded: 70 }   // 5.00
  ];

  const crComputed = GradeOutcomesUI.renderClassRecordPanel(bp, sr);
  assert.ok(crComputed && crComputed.students_by_bracket, "students_by_bracket missing");
  assert.strictEqual(Object.keys(crComputed.students_by_bracket).length, 12);
  assert.deepStrictEqual(
    crComputed.students_by_bracket["1.75"].map((s) => s.student_id),
    ["S01", "S02"]
  );
  assert.strictEqual(crComputed.students_by_bracket["1.75"][0].remark, "Passed");
  assert.strictEqual(crComputed.students_by_bracket["INC"][0].remark, "Incomplete");
  assert.strictEqual(crComputed.students_by_bracket["DRP"][0].remark, "Dropped");
  assert.strictEqual(crComputed.students_by_bracket["5.00"][0].remark, "Failed");

  const crHtml = elementsById.crGradeOutcomesPanel.innerHTML;
  assert.ok(crHtml.includes("Click any bar to view matching students"), "Missing clickable bar caption");
  assert.ok(crHtml.includes('role="button"'), "Missing role=button on bar hit");
  assert.ok(
    crHtml.includes('aria-label="View students with Transmuted Grade 1.75 (2 students)"'),
    "Missing aria-label on 1.75 bar"
  );

  // 2. Click 1.75 bar in Class Record -> opens #goBracketStudentsModal
  const crHits = elementsById.crGradeOutcomesPanel.querySelectorAll(".go-bar-hit");
  assert.strictEqual(crHits.length, 12);
  const hit175 = crHits.find((h) => h.getAttribute("data-bracket") === "1.75");
  assert.ok(hit175, "1.75 hit missing");
  hit175.dispatchEvent("click", {});

  const modal = elementsById.goBracketStudentsModal;
  assert.ok(modal, "Modal host #goBracketStudentsModal not mounted");
  assert.strictEqual(modal.style.display, "flex");
  assert.strictEqual(modal.classList.contains("is-open"), true);
  assert.ok(modal.innerHTML.includes("Students with Transmuted Grade: 1.75 (2 students)"));
  assert.ok(modal.innerHTML.includes("Passed"));
  assert.ok(modal.innerHTML.includes("Student ID"));
  assert.ok(modal.innerHTML.includes("Full Name"));
  assert.ok(modal.innerHTML.includes("AFG"));
  assert.ok(modal.innerHTML.includes("AFG (Final, Rounded)"));
  assert.ok(modal.innerHTML.includes("Transmuted Grade / Remark"));
  assert.ok(!modal.innerHTML.includes("Course / Section"), "Single class record should omit Course / Section");
  assert.ok(modal.innerHTML.includes("Alba, Mia"));
  assert.ok(modal.innerHTML.includes("90.10"));
  assert.ok(modal.innerHTML.includes("1.75 · Passed"));

  // Dismiss via Escape key
  global.document.dispatchEvent("keydown", { key: "Escape" });
  assert.strictEqual(modal.style.display, "none");
  assert.strictEqual(modal.classList.contains("is-open"), false);

  // 3. Keyboard Enter on DRP bar (singular 1 student)
  const hitDrp = crHits.find((h) => h.getAttribute("data-bracket") === "DRP");
  let prevented = false;
  hitDrp.dispatchEvent("keydown", { key: "Enter", preventDefault: () => { prevented = true; } });
  assert.strictEqual(prevented, true);
  assert.strictEqual(modal.style.display, "flex");
  assert.ok(modal.innerHTML.includes("Students with Transmuted Grade: DRP (1 student)"));
  assert.ok(modal.innerHTML.includes("DRP · Dropped"));

  // Dismiss via Close button click
  const closeBtns = modal.querySelectorAll("[data-go-modal-close]");
  assert.ok(closeBtns.length >= 1);
  closeBtns[0].dispatchEvent("click", {});
  assert.strictEqual(modal.style.display, "none");

  // 4. Click 0-student bar (2.25) -> clean empty state
  const hit225 = crHits.find((h) => h.getAttribute("data-bracket") === "2.25");
  hit225.dispatchEvent("click", {});
  assert.strictEqual(modal.style.display, "flex");
  assert.ok(modal.innerHTML.includes("Students with Transmuted Grade: 2.25 (0 students)"));
  assert.ok(modal.innerHTML.includes("No students currently fall in the <strong>2.25</strong> transmuted grade bracket."));

  // Dismiss via backdrop click
  modal.dispatchEvent("click", { target: modal });
  assert.strictEqual(modal.style.display, "none");

  // 5. Main Dashboard: Highlighted Course priority preserved + bar drilldown
  GradeOutcomesUI.setHighlightedCourse("C1", { course_code: "EE 201", course_title: "Circuits I", section: "2A" });
  await GradeOutcomesUI.loadDashboardWidget({ highlightedCourseId: "C1" });
  assert.ok(fetchUrls[0].includes("course_id=C1"), "Highlighted Course priority must fetch C1 first");
  assert.ok(elementsById.dashGradeOutcomesMount.innerHTML.includes("Highlighted Course: EE 201"));

  const dashSingleHits = elementsById.dashGradeOutcomesMount.querySelectorAll(".go-bar-hit");
  const dash100 = dashSingleHits.find((h) => h.getAttribute("data-bracket") === "1.00");
  dash100.dispatchEvent("click", {});
  assert.strictEqual(modal.style.display, "flex");
  assert.ok(modal.innerHTML.includes("Highlighted Course: EE 201 – Circuits I (2A)"));
  assert.ok(modal.innerHTML.includes("Reyes, Ana"));
  GradeOutcomesUI.closeBracketStudentsModal();

  // 6. Main Dashboard Aggregate mode: shows Course / Section column + XSS escaping
  await GradeOutcomesUI.loadDashboardWidget({ scopeMode: "aggregate", course_id: "" });
  assert.ok(elementsById.dashGradeOutcomesMount.innerHTML.includes("Program / All Courses Aggregate"));
  const dashAggHits = elementsById.dashGradeOutcomesMount.querySelectorAll(".go-bar-hit");
  const dash175 = dashAggHits.find((h) => h.getAttribute("data-bracket") === "1.75");
  dash175.dispatchEvent("click", {});
  assert.strictEqual(modal.style.display, "flex");
  assert.ok(modal.innerHTML.includes("Program / All Courses Aggregate"));
  assert.ok(modal.innerHTML.includes("<th>Course / Section</th>"));
  assert.ok(modal.innerHTML.includes("EE 201 (2A)"));
  assert.ok(modal.innerHTML.includes("EE 202 (2B)"));
  assert.ok(!modal.innerHTML.includes("<script>xss</script>"), "XSS payload must be escaped");
  assert.ok(modal.innerHTML.includes("&lt;script&gt;xss&lt;/script&gt;"));

  // Also test INC bar in dashboard aggregate
  const dashInc = dashAggHits.find((h) => h.getAttribute("data-bracket") === "INC");
  dashInc.dispatchEvent("keydown", { key: "Enter", preventDefault: () => {} });
  assert.ok(modal.innerHTML.includes("Students with Transmuted Grade: INC (1 student)"));
  assert.ok(modal.innerHTML.includes("INC · Incomplete"));
  assert.ok(modal.innerHTML.includes("Santos, Leo"));
  GradeOutcomesUI.closeBracketStudentsModal();
  assert.strictEqual(modal.style.display, "none");

  console.log("GRADE_BAR_DRILLDOWN_FRONTEND_OK");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            runner = Path(tmpdir) / "drilldown_test.js"
            runner.write_text(node_script, encoding="utf-8")
            env = dict(os.environ, CHARTS_JS_PATH=str(CHARTS_JS_PATH))
            res = subprocess.run(["node", str(runner)], capture_output=True, text=True, env=env)
            self.assertEqual(
                res.returncode,
                0,
                f"Node drilldown test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}",
            )
            self.assertIn("GRADE_BAR_DRILLDOWN_FRONTEND_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
