"""
Isolated, strictly non-destructive test suite for:
  1. Semestral Report modal portal-mount, CSS architecture, scroll-lock & SW cache bump
  2. Student Monitoring & Unofficial TOR progression, standing, delinquency transitions,
     residency alerts, INC/DRP & zero-enrollment safety
  3. Per-student CLO extraction and missing-mapping fallback
  4. Configurable delinquency policy persistence (SQLite isolated temp DB), RBAC & validation
  5. Endpoint RBAC scoping (Faculty, Program Head, Dean, Student) & Course Exit Survey gating
  6. White-paper PDF / DOCX / XLSX exports, Plan of Study handoff, and JS syntax checks

All tests run with USE_FIREBASE=false against an isolated temporary directory and synthetic
in-memory course/student fixtures passed via overrides/mocks. Real data/ and Firestore are
never mutated.
"""

import atexit
import copy
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from unittest.mock import patch

# Isolate module-import initialization completely away from production data/
_BOOT_DATA_DIR = tempfile.mkdtemp(prefix="student_mon_boot_")
atexit.register(lambda: shutil.rmtree(_BOOT_DATA_DIR, ignore_errors=True))
os.environ["USE_FIREBASE"] = "false"
if "config" not in sys.modules:
    os.environ["DATA_DIR"] = _BOOT_DATA_DIR
    os.environ["COURSES_DIR"] = os.path.join(_BOOT_DATA_DIR, "courses")
    os.environ["USERS_JSON_PATH"] = os.path.join(_BOOT_DATA_DIR, "users.json")
    os.environ["STUDENTS_JSON_PATH"] = os.path.join(_BOOT_DATA_DIR, "students.json")
    os.environ["DATABASE_PATH"] = os.path.join(_BOOT_DATA_DIR, "academic_catalog.db")
    os.environ["SECRET_KEY_FILE"] = os.path.join(_BOOT_DATA_DIR, "secret_key")

import openpyxl
from werkzeug.security import generate_password_hash

import app as flask_app
import auth
import config
import db_persistence
import models
import student_monitoring_engine
import student_monitoring_exporter

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _norm_code(code):
    return re.sub(r"\s+", " ", str(code or "").strip()).upper()


def _make_standard_categories(with_clo_mapping=True):
    """Creates balanced two-term (Midterm 50% / Finals 50%) SA categories."""
    if with_clo_mapping:
        return [
            {
                "category_id": "MID_SA1",
                "term": "Midterm",
                "assessment_type": "SA",
                "assessment_code": "SA1",
                "name": "Midterm Exam",
                "lec_lab": "Lecture",
                "weight_pct": 100.0,
                "items": [
                    {
                        "item_id": "MTE",
                        "name": "Midterm Examination",
                        "max_score": 100.0,
                        "co_id": "CLO1, CLO2",
                        "weight_pct": 100.0,
                        "clo_points": {"CLO1": 50.0, "CLO2": 50.0},
                    }
                ],
            },
            {
                "category_id": "FIN_SA1",
                "term": "Finals",
                "assessment_type": "SA",
                "assessment_code": "SA1",
                "name": "Final Exam",
                "lec_lab": "Lecture",
                "weight_pct": 100.0,
                "items": [
                    {
                        "item_id": "FTE",
                        "name": "Final Examination",
                        "max_score": 100.0,
                        "co_id": "CLO1, CLO2",
                        "weight_pct": 100.0,
                        "clo_points": {"CLO1": 50.0, "CLO2": 50.0},
                    }
                ],
            },
        ]
    return [
        {
            "category_id": "MID_SA1",
            "term": "Midterm",
            "assessment_type": "SA",
            "assessment_code": "SA1",
            "name": "Midterm Exam",
            "lec_lab": "Lecture",
            "weight_pct": 100.0,
            "items": [
                {
                    "item_id": "MTE",
                    "name": "Midterm Examination",
                    "max_score": 100.0,
                    "co_id": "",
                    "weight_pct": 100.0,
                    "clo_points": {},
                }
            ],
        },
        {
            "category_id": "FIN_SA1",
            "term": "Finals",
            "assessment_type": "SA",
            "assessment_code": "SA1",
            "name": "Final Exam",
            "lec_lab": "Lecture",
            "weight_pct": 100.0,
            "items": [
                {
                    "item_id": "FTE",
                    "name": "Final Examination",
                    "max_score": 100.0,
                    "co_id": "",
                    "weight_pct": 100.0,
                    "clo_points": {},
                }
            ],
        },
    ]


def _make_clos():
    return [
        {
            "co_id": "CLO1",
            "description": "Apply fundamental engineering math to solve circuit problems",
            "program_outcomes": "PGO a",
            "performance_indicator": "a.1",
            "iga_aligned": "IGA2",
            "cdio_aligned": "CDIO 1.1",
            "target_score_pct": 75.0,
            "target_class_pass_pct": 50.0,
        },
        {
            "co_id": "CLO2",
            "description": "Analyze linear systems and interpret quantitative outcomes",
            "program_outcomes": "PGO b",
            "performance_indicator": "b.1",
            "iga_aligned": "IGA3",
            "cdio_aligned": "CDIO 2.1",
            "target_score_pct": 75.0,
            "target_class_pass_pct": 50.0,
        },
    ]


def _make_student_entry(
    student_id,
    last_name,
    first_name,
    program_year="BSEE 1A",
    raw_mid=80.0,
    raw_fin=80.0,
    clo_split=None,
    grade_status="",
):
    """Builds a course blueprint student entry using Base-50 raw item scores."""
    scores = {"MTE": raw_mid, "FTE": raw_fin}
    clo_scores = {}
    if clo_split is not None:
        m1, m2, f1, f2 = clo_split
        clo_scores = {
            "MTE__CLO1": m1,
            "MTE__CLO2": m2,
            "FTE__CLO1": f1,
            "FTE__CLO2": f2,
        }
        scores["MTE"] = m1 + m2
        scores["FTE"] = f1 + f2
    return {
        "student_id": student_id,
        "last_name": last_name,
        "first_name": first_name,
        "middle_initial": "A",
        "program_year": program_year,
        "scores": scores,
        "clo_scores": clo_scores,
        "grade_status": grade_status,
        "remarks": grade_status,
    }


def _make_course_doc(
    course_id,
    course_code,
    course_title,
    academic_year,
    semester,
    students,
    program_code="BSEE",
    year_level="First Year",
    units=3.0,
    owner="faculty_a",
    instructor="Engr. Faculty A",
    section="1A",
    workflow_status="approved",
    with_clo_mapping=True,
):
    sem_ay = f"{semester}, A.Y. {academic_year}"
    return {
        "course_id": course_id,
        "id": course_id,
        "owner": owner,
        "co_authors": [],
        "course_code": course_code,
        "course_title": course_title,
        "section": section,
        "semester_ay": sem_ay,
        "program_code": program_code,
        "year_level": year_level,
        "credit_units": units,
        "workflow_status": workflow_status,
        "workflow": {
            "status": workflow_status,
            "owner": owner,
            "co_authors": [],
            "finalized": workflow_status in ("approved", "finalized", "locked"),
        },
        "blueprint": {
            "metadata": {
                "course_code": course_code,
                "course_title": course_title,
                "units": str(units),
                "credit_units": units,
                "section": section,
                "semester_ay": sem_ay,
                "academic_year": academic_year,
                "semester": semester,
                "program_code": program_code,
                "program": program_code,
                "year_level": year_level,
                "faculty_name": instructor,
                "passing_percentage": 75.0,
                "grading_system_type": "two_term",
                "term_weights": {"Midterm": 50.0, "Finals": 50.0},
            },
            "clos": _make_clos() if with_clo_mapping else [],
            "categories": _make_standard_categories(with_clo_mapping=with_clo_mapping),
            "students": copy.deepcopy(students),
        },
    }


def _make_profile(student_id, full_name, program_year="BSEE 1A", starting_year=1, starting_semester="1st Semester"):
    parts = full_name.split()
    return {
        "student_id": student_id,
        "username": student_id,
        "full_name": full_name,
        "first_name": parts[0] if parts else student_id,
        "last_name": parts[-1] if parts else "",
        "email": f"{student_id}@usep.edu.ph",
        "program_year": program_year,
        "starting_year": starting_year,
        "starting_semester": starting_semester,
    }


def _expected_transmuted(course_doc, student_entry):
    bp = course_doc["blueprint"]
    return models.compute_student_afg_fields(
        student_entry, bp["categories"], bp["metadata"]
    )


def _user_dict(username, role, full_name=None, workflow_roles=None, program_codes=None, student_id=None, is_pure_staff=False):
    is_student = role == "student"
    return {
        "username": username,
        "student_id": student_id or (username if is_student else ""),
        "full_name": full_name or username,
        "role": role,
        "workflow_roles": list(workflow_roles or ([role] if not is_student else ["student"])),
        "program_codes": list(program_codes or (["*"] if role in ("dean", "admin", "qa_head", "associate_dean") else [])),
        "email": f"{username}@usep.edu.ph",
        "college": "COLLEGE OF ENGINEERING",
        "must_change_password": False,
        "is_staff": bool(is_pure_staff),
        "is_pure_staff": bool(is_pure_staff),
        "can_access_faculty_tools": not is_student and not is_pure_staff,
        "is_admin_session": role == "admin",
        "has_signature": False,
    }


def _extract_docx_text(blob):
    with zipfile.ZipFile(io.BytesIO(blob), "r") as zf:
        xml_parts = []
        for name in zf.namelist():
            if name.startswith("word/") and name.endswith(".xml"):
                xml_parts.append(zf.read(name).decode("utf-8", errors="replace"))
        return "\n".join(xml_parts)


def _find_student_row(directory_payload, student_id):
    for row in directory_payload.get("students") or []:
        if str(row.get("student_id") or "") == str(student_id):
            return row
    return None


def _term_by_ay_sem(tor, academic_year, semester):
    for term in tor.get("terms") or []:
        if (
            str(term.get("academic_year") or "") == academic_year
            and str(term.get("semester") or "") == semester
        ):
            return term
    return None


class TestStudentMonitoringAndModal(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="sm_test_")
        self.tmp_dir = self._tmp.name
        self.tmp_db = os.path.join(self.tmp_dir, "academic_catalog.db")
        self.tmp_users_json = os.path.join(self.tmp_dir, "users.json")
        self.tmp_students_json = os.path.join(self.tmp_dir, "students.json")

        self._patches = [
            patch.object(db_persistence, "DATA_DIR", self.tmp_dir),
            patch.object(db_persistence, "DB_PATH", self.tmp_db),
            patch.object(db_persistence, "USERS_JSON_PATH", self.tmp_users_json),
            patch.object(db_persistence, "STUDENTS_JSON_PATH", self.tmp_students_json),
            patch.object(config, "USE_FIREBASE", False),
            patch.object(config, "DATA_DIR", self.tmp_dir),
            patch.object(config, "DATABASE_PATH", self.tmp_db),
        ]
        for p in self._patches:
            p.start()
        db_persistence.init_db()

        self.dean = _user_dict("dean_user", "dean", "Dr. College Dean", workflow_roles=["dean"], program_codes=["*"])
        self.prog_head_ee = _user_dict("ph_bsee", "program_head", "Dr. BSEE Head", workflow_roles=["program_head"], program_codes=["BSEE"])
        self.faculty_a = _user_dict("faculty_a", "faculty", "Engr. Faculty A", workflow_roles=["faculty"], program_codes=["BSEE"])
        self.faculty_b = _user_dict("faculty_b", "faculty", "Engr. Faculty B", workflow_roles=["faculty"], program_codes=["BSEE"])
        self.student_u = _user_dict("2025-00001", "student", "Dela Cruz, Juan", student_id="2025-00001")

        self._users_map = {
            "dean_user": {
                "username": "dean_user",
                "password_hash": generate_password_hash("pw123456"),
                "full_name": "Dr. College Dean",
                "role": "dean",
                "workflow_roles": ["dean"],
                "program_codes": ["*"],
                "must_change_password": False,
                "can_access_faculty_tools": True,
                "is_staff": False,
            },
            "ph_bsee": {
                "username": "ph_bsee",
                "password_hash": generate_password_hash("pw123456"),
                "full_name": "Dr. BSEE Head",
                "role": "program_head",
                "workflow_roles": ["program_head"],
                "program_codes": ["BSEE"],
                "must_change_password": False,
                "can_access_faculty_tools": True,
                "is_staff": False,
            },
            "faculty_a": {
                "username": "faculty_a",
                "password_hash": generate_password_hash("pw123456"),
                "full_name": "Engr. Faculty A",
                "role": "faculty",
                "workflow_roles": ["faculty"],
                "program_codes": ["BSEE"],
                "must_change_password": False,
                "can_access_faculty_tools": True,
                "is_staff": False,
            },
            "faculty_b": {
                "username": "faculty_b",
                "password_hash": generate_password_hash("pw123456"),
                "full_name": "Engr. Faculty B",
                "role": "faculty",
                "workflow_roles": ["faculty"],
                "program_codes": ["BSEE"],
                "must_change_password": False,
                "can_access_faculty_tools": True,
                "is_staff": False,
            },
        }

        flask_app.app.config["TESTING"] = True
        self.client = flask_app.app.test_client()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def _set_session_for(self, user, csrf_token="test-csrf-token"):
        now_ts = time.time()
        with self.client.session_transaction() as sess:
            sess.clear()
            sess["username"] = user["username"]
            sess["role"] = user["role"]
            if user["role"] == "student":
                sess["student_id"] = user["student_id"]
                sess["student_name"] = user["full_name"]
                sess["email"] = user["email"]
            sess["last_activity_ts"] = now_ts
            sess["session_id"] = "sess-test-1"
            sess["_csrf"] = csrf_token
        return csrf_token

    # ------------------------------------------------------------------
    # Test 1: Semestral Report modal CSS, JS API, SW v4, and scroll lock
    # ------------------------------------------------------------------
    def test_01_semestral_report_modal_css_js_and_scroll_lock(self):
        srr_js_path = os.path.join(BASE_DIR, "static", "semestral_report_ribbon.js")
        css_path = os.path.join(BASE_DIR, "static", "theme_and_shell.css")
        sw_path = os.path.join(BASE_DIR, "static", "sw.js")

        with open(srr_js_path, "r", encoding="utf-8") as f:
            srr_js = f.read()
        for token in (
            "showModal",
            "closeModal",
            "srr-modal-backdrop",
            "srr-modal-dialog",
            "srr-modal-body",
            "srr-body-scroll-lock",
        ):
            self.assertIn(token, srr_js, f"Missing '{token}' in static/semestral_report_ribbon.js")

        with open(css_path, "r", encoding="utf-8") as f:
            css = f.read()
        self.assertIsNone(
            re.search(r"\.srr-modal\s*\{", css),
            "Legacy fixed-backdrop '.srr-modal {' rule must be removed from static/theme_and_shell.css",
        )
        for token in (
            ".srr-modal-backdrop",
            ".srr-modal-dialog",
            ".srr-modal-body",
            ".sm-modal-backdrop",
            ".sm-modal-dialog",
            ".sm-modal-body",
            "@media print",
            "data-theme",
        ):
            self.assertIn(token, css, f"Missing '{token}' in static/theme_and_shell.css")

        with open(sw_path, "r", encoding="utf-8") as f:
            sw = f.read()
        self.assertIn("usep-obe-static-v4", sw)
        self.assertIn("no-store", sw)

        node_script = r"""
const fs = require('fs');
const assert = require('assert');
const code = fs.readFileSync(process.argv[1], 'utf8');

function makeClassList() {
  const s = new Set();
  return {
    add(...xs) { xs.forEach(x => s.add(x)); },
    remove(...xs) { xs.forEach(x => s.delete(x)); },
    contains(x) { return s.has(x); },
    toggle(x, force) {
      if (force === undefined) { if (s.has(x)) { s.delete(x); return false; } s.add(x); return true; }
      if (force) s.add(x); else s.delete(x);
      return force;
    }
  };
}

function makeEl(tag) {
  const listeners = {};
  const attrs = {};
  const el = {
    tagName: String(tag || 'div').toUpperCase(),
    id: '',
    className: '',
    innerHTML: '',
    textContent: '',
    style: { overflow: '' },
    children: [],
    parentNode: null,
    classList: makeClassList(),
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k] || null; },
    appendChild(child) {
      child.parentNode = el;
      el.children.push(child);
      return child;
    },
    removeChild(child) {
      const idx = el.children.indexOf(child);
      if (idx >= 0) el.children.splice(idx, 1);
      child.parentNode = null;
      return child;
    },
    remove() {
      if (el.parentNode) el.parentNode.removeChild(el);
    },
    addEventListener(type, fn) {
      (listeners[type] = listeners[type] || []).push(fn);
    },
    removeEventListener(type, fn) {
      if (!listeners[type]) return;
      listeners[type] = listeners[type].filter(f => f !== fn);
    },
    dispatchEvent(evt) {
      evt.target = evt.target || el;
      (listeners[evt.type] || []).slice().forEach(fn => fn(evt));
    },
    querySelector(sel) {
      if (sel === '.srr-modal-backdrop' && el.className.includes('srr-modal-backdrop')) return el;
      if (sel === '.srr-modal-dialog' && el.className.includes('srr-modal-dialog')) return el;
      for (const c of el.children) {
        if (sel.startsWith('.') && (c.className || '').includes(sel.slice(1))) return c;
        const found = c.querySelector && c.querySelector(sel);
        if (found) return found;
      }
      return null;
    },
    querySelectorAll() { return []; },
    focus() {}
  };
  el.contains = (other) => {
    if (other === el) return true;
    for (const c of el.children) {
      if (c.contains && c.contains(other)) return true;
    }
    return false;
  };
  el.closest = (sel) => {
    let cur = el;
    while (cur) {
      if (sel.startsWith('[') && sel.endsWith(']')) {
        const attr = sel.slice(1, -1).split('=')[0];
        if (cur.getAttribute && cur.getAttribute(attr) !== null) return cur;
      } else if (sel.startsWith('.') && (cur.className || '').split(/\s+/).includes(sel.slice(1))) {
        return cur;
      } else if (sel.startsWith('#') && cur.id === sel.slice(1)) {
        return cur;
      }
      cur = cur.parentNode;
    }
    return null;
  };
  return el;
}

const docListeners = {};
const winListeners = {};
const body = makeEl('body');
body.style.overflow = 'auto';
const head = makeEl('head');
const byId = {};

const document = {
  body,
  head,
  documentElement: makeEl('html'),
  createElement: makeEl,
  getElementById(id) {
    if (byId[id]) return byId[id];
    const search = (node) => {
      if (node.id === id) return node;
      for (const c of (node.children || [])) {
        const r = search(c);
        if (r) return r;
      }
      return null;
    };
    return search(body) || search(head);
  },
  addEventListener(type, fn) {
    (docListeners[type] = docListeners[type] || []).push(fn);
  },
  removeEventListener(type, fn) {
    if (!docListeners[type]) return;
    docListeners[type] = docListeners[type].filter(f => f !== fn);
  },
  dispatchEvent(evt) {
    (docListeners[evt.type] || []).slice().forEach(fn => fn(evt));
  },
  querySelector() { return null; },
  querySelectorAll() { return []; }
};

const window = {
  document,
  addEventListener(type, fn) { (winListeners[type] = winListeners[type] || []).push(fn); },
  removeEventListener(type, fn) {
    if (!winListeners[type]) return;
    winListeners[type] = winListeners[type].filter(f => f !== fn);
  },
  dispatchEvent(evt) {
    (winListeners[evt.type] || []).slice().forEach(fn => fn(evt));
  },
  getComputedStyle() { return { overflow: body.style.overflow }; }
};

global.window = window;
global.document = document;
global.fetch = () => Promise.resolve({ ok: false, status: 401, json: () => Promise.resolve({}) });

const vm = require('vm');
vm.runInThisContext(code, { filename: process.argv[1] });

const api = window.SemestralReportRibbon;
assert.ok(api && typeof api.showModal === 'function' && typeof api.closeModal === 'function', 'showModal/closeModal must be exported');

const sampleReport = {
  program_code: 'BSEE',
  program_title: 'BS Electrical Engineering',
  academic_year: '2026-2027',
  semester: '1st Semester',
  scope: 'college',
  scope_label: 'College-Wide',
  generated_at_pst: 'Dec 25, 2026 09:00 AM PST',
  generated_by: 'Dr. Dean',
  curriculum_syllabus_compliance: { offered_courses: 1, approved_count: 1, approved_pct: 100.0, status_counts: { approved: 1 } },
  student_acknowledgment: { met_80_count: 1, total_courses: 1, avg_pct: 90.0 },
  class_record_outcomes: { total_enrolled: 10, passed: 9, failed: 1, drp: 0, inc: 0, avg_afg_rounded: 85, transmuted_breakdown: {} },
  attendance_summary: { present: 90, tardy: 5, absent: 5, no_class: 0, make_up_class: 0, recorded_courses: 1, avg_attendance_pct: 95.0, status: 'Recorded' },
  clo_assessment_rollups: { total_clos: 2, met_clos: 2, missed_clos: 0, unscored_clos: 0, avg_attainment_pct: 80.0, recurring_weak_clos: [] },
  cdio_iga_rollups: { cdio: [], iga: [] },
  evidence_and_cqi: { upload_slots_total: 2, upload_slots_completed: 2, upload_completion_pct: 100.0, cqi_plans_submitted: 1, cqi_plans_pending: 0, cqi_revisit_statuses: {} },
  course_rows: []
};

// 1. Direct showModal + closeModal
api.showModal(sampleReport);
assert.ok(body.children.length > 0, 'showModal must mount modal on document.body');
assert.strictEqual(body.style.overflow, 'hidden', 'showModal must lock body overflow');
assert.ok(body.classList.contains('srr-body-scroll-lock'), 'showModal must add srr-body-scroll-lock class');

api.closeModal();
assert.strictEqual(body.style.overflow, 'auto', 'closeModal must restore original body overflow');
assert.ok(!body.classList.contains('srr-body-scroll-lock'), 'closeModal must remove srr-body-scroll-lock class');

// 2. Escape key closes modal & restores scroll lock
api.showModal(sampleReport);
assert.strictEqual(body.style.overflow, 'hidden');
document.dispatchEvent({ type: 'keydown', key: 'Escape', preventDefault() {} });
assert.strictEqual(body.style.overflow, 'auto', 'Escape key must restore body overflow');
assert.ok(!body.classList.contains('srr-body-scroll-lock'), 'Escape key must remove scroll lock class');

// 3. Backdrop click closes modal & restores scroll lock
api.showModal(sampleReport);
const mounted = body.children[body.children.length - 1];
assert.strictEqual(body.style.overflow, 'hidden');
mounted.dispatchEvent({ type: 'click', target: mounted, preventDefault() {} });
assert.strictEqual(body.style.overflow, 'auto', 'Backdrop click must restore body overflow');
assert.ok(!body.classList.contains('srr-body-scroll-lock'), 'Backdrop click must remove scroll lock class');

console.log('SRR_MODAL_SCROLL_LOCK_OK');
"""
        proc = subprocess.run(
            ["node", "-e", node_script, srr_js_path],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node DOM-stub modal test failed.\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}",
        )
        self.assertIn("SRR_MODAL_SCROLL_LOCK_OK", proc.stdout)

    # ------------------------------------------------------------------
    # Test 2: Regular multi-semester progression & GWA delta
    # ------------------------------------------------------------------
    def test_02_regular_multi_semester_progression_and_gwa_delta(self):
        sid = "2025-00001"
        s_t1_a = _make_student_entry(sid, "Dela Cruz", "Juan", "BSEE 1A", raw_mid=62.0, raw_fin=62.0)  # AFG 81 -> good
        s_t1_b = _make_student_entry(sid, "Dela Cruz", "Juan", "BSEE 1A", raw_mid=70.0, raw_fin=70.0)  # AFG 85
        s_t1_c = _make_student_entry(sid, "Dela Cruz", "Juan", "BSEE 1A", raw_mid=58.0, raw_fin=58.0)  # AFG 79

        s_t2_a = _make_student_entry(sid, "Dela Cruz", "Juan", "BSEE 1A", raw_mid=86.0, raw_fin=86.0)  # AFG 93
        s_t2_b = _make_student_entry(sid, "Dela Cruz", "Juan", "BSEE 1A", raw_mid=90.0, raw_fin=90.0)  # AFG 95
        s_t2_c = _make_student_entry(sid, "Dela Cruz", "Juan", "BSEE 1A", raw_mid=82.0, raw_fin=82.0)  # AFG 91

        courses = [
            _make_course_doc("c_t1_bes101", "BES 101", "Engineering Drawing", "2025-2026", "1st Semester", [s_t1_a], units=3.0),
            _make_course_doc("c_t1_math111", "Math 111", "Calculus 1", "2025-2026", "1st Semester", [s_t1_b], units=3.0),
            _make_course_doc("c_t1_ge111", "GE 111", "Understanding the Self", "2025-2026", "1st Semester", [s_t1_c], units=3.0),
            _make_course_doc("c_t2_bes102", "BES 102", "Computer-Aided Drafting", "2025-2026", "2nd Semester", [s_t2_a], units=3.0),
            _make_course_doc("c_t2_math121", "Math 121", "Calculus 2", "2025-2026", "2nd Semester", [s_t2_b], units=3.0),
            _make_course_doc("c_t2_ge113", "GE 113", "Mathematics in the Modern World", "2025-2026", "2nd Semester", [s_t2_c], units=3.0),
        ]
        students = {sid: _make_profile(sid, "Juan Dela Cruz", "BSEE 1A", starting_year=1, starting_semester="1st Semester")}

        t1_grades = [float(_expected_transmuted(courses[i], [s_t1_a, s_t1_b, s_t1_c][i])["transmuted_grade"]) for i in range(3)]
        t2_grades = [float(_expected_transmuted(courses[i + 3], [s_t2_a, s_t2_b, s_t2_c][i])["transmuted_grade"]) for i in range(3)]
        exp_t1_gwa = round(sum(t1_grades) / 3.0, 2)
        exp_t2_gwa = round(sum(t2_grades) / 3.0, 2)
        exp_cgwa = round(sum(t1_grades + t2_grades) / 6.0, 2)
        exp_delta = round(exp_t1_gwa - exp_t2_gwa, 2)

        tor = student_monitoring_engine.get_student_tor_record(
            self.dean, sid, courses_override=courses, students_override=students
        )

        self.assertEqual(len(tor["terms"]), 2)
        self.assertEqual(tor["current_standing"], "Regular")
        self.assertEqual(tor["current_delinquency"], "Good Standing")
        self.assertAlmostEqual(float(tor["total_units_earned"]), 18.0, places=2)
        self.assertAlmostEqual(float(tor["cgwa"]), exp_cgwa, places=2)

        term1, term2 = tor["terms"][0], tor["terms"][1]
        self.assertAlmostEqual(float(term1["term_gwa"]), exp_t1_gwa, places=2)
        self.assertAlmostEqual(float(term2["term_gwa"]), exp_t2_gwa, places=2)
        self.assertIsNone(term1.get("previous_term_comparison"))

        cmp2 = term2["previous_term_comparison"]
        self.assertIsInstance(cmp2, dict)
        self.assertAlmostEqual(float(cmp2["gwa_delta"]), exp_delta, places=2)
        self.assertEqual(cmp2["delinquency_direction"], "unchanged")
        self.assertTrue(str(cmp2.get("gwa_trend_label") or "").strip())
        if exp_delta > 0:
            self.assertIn("improved", cmp2["gwa_trend_label"].lower())

    # ------------------------------------------------------------------
    # Test 3: Irregular, delinquency transitions, dismissal & residency
    # ------------------------------------------------------------------
    def test_03_irregular_delinquency_transitions_and_residency_alert(self):
        # Student A: Good Standing -> Warning -> Probation -> Good Standing [Improved] & Irregular -> Regular [Restored]
        sid_a = "2021-00101"
        p_ok = lambda: _make_student_entry(sid_a, "Santos", "Maria", "BSEE 1A", raw_mid=80.0, raw_fin=80.0)
        p_fail = lambda: _make_student_entry(sid_a, "Santos", "Maria", "BSEE 1A", raw_mid=20.0, raw_fin=20.0)  # AFG 60 -> 5.00 Failed

        # Student B: 3 failed attempts on same course -> Dismissal / Under Advisement + Residency Alert (>= 5 yrs)
        sid_b = "2020-00202"
        b_fail = lambda: _make_student_entry(sid_b, "Reyes", "Pedro", "BSEE 4A", raw_mid=15.0, raw_fin=15.0)

        courses = [
            # Term 1 (2021-2022 1st Sem): A passes 3/3 -> Good Standing / Regular
            _make_course_doc("d_t1_1", "GE 111", "Understanding the Self", "2021-2022", "1st Semester", [p_ok()], units=3.0),
            _make_course_doc("d_t1_2", "GE 112", "Readings in PH History", "2021-2022", "1st Semester", [p_ok()], units=3.0),
            _make_course_doc("d_t1_3", "BES 101", "Engineering Drawing", "2021-2022", "1st Semester", [p_ok()], units=3.0),
            # Term 2 (2021-2022 2nd Sem): A fails 1/3 (33.3% >= 25%) -> Warning / Irregular
            _make_course_doc("d_t2_1", "Math 111", "Calculus 1", "2021-2022", "2nd Semester", [p_fail(), b_fail()], units=3.0),
            _make_course_doc("d_t2_2", "GE 113", "Math in Modern World", "2021-2022", "2nd Semester", [p_ok()], units=3.0),
            _make_course_doc("d_t2_3", "GE 114", "Art Appreciation", "2021-2022", "2nd Semester", [p_ok()], units=3.0),
            # Term 3 (2022-2023 1st Sem): A fails 2/3 (66.7% >= 50%) -> Probation; blocked prereqs due to Math 111
            _make_course_doc("d_t3_1", "BES 103", "Computer Fundamentals", "2022-2023", "1st Semester", [p_fail()], units=3.0),
            _make_course_doc("d_t3_2", "Nat Sci 1", "Chemistry for Engineers", "2022-2023", "1st Semester", [p_fail()], units=3.0),
            _make_course_doc("d_t3_3", "GE 215", "Purposive Communication", "2022-2023", "1st Semester", [p_ok()], units=3.0),
            _make_course_doc("d_t3_b", "Math 111", "Calculus 1 (Retake 2)", "2022-2023", "1st Semester", [b_fail()], units=3.0),
            # Term 4 (2022-2023 2nd Sem): A retakes and passes all 3 previously failed courses -> Good Standing [Improved] & Regular [Restored]
            _make_course_doc("d_t4_1", "Math 111", "Calculus 1 (Retake)", "2022-2023", "2nd Semester", [p_ok(), b_fail()], units=3.0),
            _make_course_doc("d_t4_2", "BES 103", "Computer Fundamentals (Retake)", "2022-2023", "2nd Semester", [p_ok()], units=3.0),
            _make_course_doc("d_t4_3", "Nat Sci 1", "Chemistry for Engineers (Retake)", "2022-2023", "2nd Semester", [p_ok()], units=3.0),
            # Term 5 (2026-2027 1st Sem): residency span >= 5 years for both 2021 & 2020 entry
            _make_course_doc("d_t5_1", "BES 102", "Computer-Aided Drafting", "2026-2027", "1st Semester", [p_ok()], units=3.0),
        ]
        students = {
            sid_a: _make_profile(sid_a, "Maria Santos", "BSEE 1A", starting_year=1, starting_semester="1st Semester"),
            sid_b: _make_profile(sid_b, "Pedro Reyes", "BSEE 4A", starting_year=1, starting_semester="1st Semester"),
        }

        tor_a = student_monitoring_engine.get_student_tor_record(
            self.dean, sid_a, courses_override=courses, students_override=students
        )
        t1 = _term_by_ay_sem(tor_a, "2021-2022", "1st Semester")
        t2 = _term_by_ay_sem(tor_a, "2021-2022", "2nd Semester")
        t3 = _term_by_ay_sem(tor_a, "2022-2023", "1st Semester")
        t4 = _term_by_ay_sem(tor_a, "2022-2023", "2nd Semester")

        self.assertEqual(t1["delinquency_status"], "Good Standing")
        self.assertEqual(t2["delinquency_status"], "Warning")
        self.assertEqual(t2["standing"], "Irregular")
        self.assertIn("Good Standing", t2["previous_term_comparison"]["delinquency_transition"])
        self.assertIn("Warning", t2["previous_term_comparison"]["delinquency_transition"])

        reasons_t2 = " ".join(str(r) for r in (t2.get("standing_reasons") or []))
        self.assertTrue(reasons_t2.strip(), "Irregular term must report standing_reasons")
        self.assertIn("Math 111", reasons_t2)

        self.assertEqual(t3["delinquency_status"], "Probation")
        self.assertEqual(t3["previous_term_comparison"]["delinquency_direction"], "escalated")

        self.assertEqual(t4["delinquency_status"], "Good Standing")
        self.assertEqual(t4["standing"], "Regular")
        cmp4 = t4["previous_term_comparison"]
        self.assertEqual(cmp4["delinquency_direction"], "improved")
        self.assertIn("Improved", cmp4["delinquency_transition"])
        self.assertIn("Restored", cmp4["standing_transition"])

        self.assertTrue(str(t2.get("delinquency_basis") or "").strip())
        self.assertIn("Warning", t2["delinquency_basis"])
        self.assertTrue(tor_a.get("residency_alert"), "Student spanning 2021-2022 to 2026-2027 should trigger residency_alert (>=5 yrs)")

        # Student B: 3 failed attempts on Math 111 -> Dismissal / Under Advisement
        tor_b = student_monitoring_engine.get_student_tor_record(
            self.dean, sid_b, courses_override=courses, students_override=students
        )
        self.assertEqual(tor_b["current_delinquency"], "Dismissal / Under Advisement")
        self.assertTrue(str(tor_b.get("delinquency_basis") or "").strip())

    # ------------------------------------------------------------------
    # Test 4: INC & DRP exclusion from GWA + zero-enrollment safety
    # ------------------------------------------------------------------
    def test_04_inc_and_drp_handling_and_zero_enrolled_safety(self):
        sid = "2025-00303"
        s_pass = _make_student_entry(sid, "Cruz", "Ana", "BSEE 1A", raw_mid=80.0, raw_fin=80.0)
        s_drp = _make_student_entry(sid, "Cruz", "Ana", "BSEE 1A", raw_mid=0.0, raw_fin=0.0, grade_status="DRP")
        s_inc = _make_student_entry(sid, "Cruz", "Ana", "BSEE 1A", raw_mid=70.0, raw_fin=0.0, grade_status="INC")

        courses = [
            _make_course_doc("i_1", "BES 101", "Engineering Drawing", "2025-2026", "1st Semester", [s_pass], units=3.0),
            _make_course_doc("i_2", "Math 111", "Calculus 1", "2025-2026", "1st Semester", [s_drp], units=3.0),
            _make_course_doc("i_3", "GE 111", "Understanding the Self", "2025-2026", "1st Semester", [s_inc], units=3.0),
        ]
        students = {sid: _make_profile(sid, "Ana Cruz", "BSEE 1A")}
        exp_pass_grade = float(_expected_transmuted(courses[0], s_pass)["transmuted_grade"])

        tor = student_monitoring_engine.get_student_tor_record(
            self.dean, sid, courses_override=courses, students_override=students
        )
        term = tor["terms"][0]
        self.assertAlmostEqual(float(term["term_gwa"]), exp_pass_grade, places=2)
        self.assertAlmostEqual(float(tor["cgwa"]), exp_pass_grade, places=2)
        self.assertAlmostEqual(float(term["units_dropped"]), 3.0, places=2)
        self.assertAlmostEqual(float(term["units_inc"]), 3.0, places=2)
        inc_codes = " ".join(str(x) for x in (term.get("pending_inc_courses") or []))
        self.assertIn("GE 111", inc_codes)

        # Zero-enrollment directory safety (no ZeroDivisionError)
        empty_dir = student_monitoring_engine.get_student_monitoring_directory(
            self.dean, courses_override=[], students_override={}
        )
        self.assertEqual(empty_dir["kpis"]["total_students"], 0)
        self.assertEqual(empty_dir["students"], [])

        # Student enrolled ONLY in DRP course -> None GWA, no ZeroDivisionError
        sid_zero = "2025-00304"
        drp_only = _make_course_doc(
            "i_zero", "PE 111", "Physical Education 1", "2025-2026", "1st Semester",
            [_make_student_entry(sid_zero, "Lim", "Bo", "BSEE 1A", raw_mid=0.0, raw_fin=0.0, grade_status="DRP")],
            units=2.0,
        )
        tor_zero = student_monitoring_engine.get_student_tor_record(
            self.dean, sid_zero, courses_override=[drp_only],
            students_override={sid_zero: _make_profile(sid_zero, "Bo Lim", "BSEE 1A")},
        )
        self.assertIsNone(tor_zero["terms"][0]["term_gwa"])
        self.assertIsNone(tor_zero["cgwa"])

    # ------------------------------------------------------------------
    # Test 5: Per-student CLO extraction & missing-mapping fallback
    # ------------------------------------------------------------------
    def test_05_per_student_clo_extraction_and_missing_mapping_fallback(self):
        sid = "2025-00401"
        s_mapped = _make_student_entry(
            sid, "Diaz", "Elena", "BSEE 1A",
            clo_split=(45.0, 20.0, 45.0, 20.0),  # CLO1=90/100 (raw 90%), CLO2=40/100 (raw 40%)
        )
        s_unmapped = _make_student_entry(sid, "Diaz", "Elena", "BSEE 1A", raw_mid=70.0, raw_fin=70.0)

        courses = [
            _make_course_doc("clo_ok", "BES 101", "Engineering Drawing", "2025-2026", "1st Semester", [s_mapped], with_clo_mapping=True),
            _make_course_doc("clo_none", "GE 111", "Understanding the Self", "2025-2026", "1st Semester", [s_unmapped], with_clo_mapping=False),
        ]
        students = {sid: _make_profile(sid, "Elena Diaz", "BSEE 1A")}

        tor = student_monitoring_engine.get_student_tor_record(
            self.dean, sid, courses_override=courses, students_override=students
        )
        enrollments = {e["course_code"]: e for e in tor["terms"][0]["enrollments"]}

        mapped = enrollments["BES 101"]
        clo_perf = mapped.get("clo_performance") or {}
        clo_list = clo_perf.get("clos") if isinstance(clo_perf, dict) else (clo_perf or mapped.get("clos") or [])
        self.assertGreaterEqual(len(clo_list), 2, "Expected extracted CLO entries for mapped course")
        by_id = {str(c.get("clo_code") or c.get("co_id") or "").upper(): c for c in clo_list}
        self.assertIn("CLO1", by_id)
        self.assertIn("CLO2", by_id)
        clo1_score = float(by_id["CLO1"].get("student_score_pct") or by_id["CLO1"].get("score_pct") or 0.0)
        clo2_score = float(by_id["CLO2"].get("student_score_pct") or by_id["CLO2"].get("score_pct") or 0.0)
        self.assertGreater(clo1_score, clo2_score)
        self.assertIn(str(by_id["CLO1"].get("rating") or by_id["CLO1"].get("status") or ""), ("Met", "Achieved", "Developing", "Not Met"))
        self.assertTrue(
            str(by_id["CLO1"].get("pgo_tags") or by_id["CLO1"].get("pi_tags") or by_id["CLO1"].get("iga_tags") or by_id["CLO1"].get("cdio_tags") or by_id["CLO1"].get("pgo") or by_id["CLO1"].get("pi") or by_id["CLO1"].get("iga") or by_id["CLO1"].get("cdio") or by_id["CLO1"].get("tags") or "").strip(),
            "Mapped CLO should include alignment tags",
        )

        unmapped = enrollments["GE 111"]
        unmapped_text = json.dumps(unmapped)
        self.assertIn("No CLO mapping recorded yet", unmapped_text)

    # ------------------------------------------------------------------
    # Test 6: Configurable delinquency policy RBAC & validation
    # ------------------------------------------------------------------
    def test_06_configurable_delinquency_policy_rbac_and_validation(self):
        sid = "2025-00501"
        courses = [
            _make_course_doc("pol_1", "BES 101", "Drawing", "2025-2026", "1st Semester", [_make_student_entry(sid, "Tan", "Leo", raw_mid=20.0, raw_fin=20.0)], units=3.0),  # Fail (3/15 = 20%)
            _make_course_doc("pol_2", "Math 111", "Calc 1", "2025-2026", "1st Semester", [_make_student_entry(sid, "Tan", "Leo", raw_mid=80.0, raw_fin=80.0)], units=3.0),
            _make_course_doc("pol_3", "GE 111", "Self", "2025-2026", "1st Semester", [_make_student_entry(sid, "Tan", "Leo", raw_mid=80.0, raw_fin=80.0)], units=3.0),
            _make_course_doc("pol_4", "GE 112", "History", "2025-2026", "1st Semester", [_make_student_entry(sid, "Tan", "Leo", raw_mid=80.0, raw_fin=80.0)], units=3.0),
            _make_course_doc("pol_5", "GE 215", "Purp Comm", "2025-2026", "1st Semester", [_make_student_entry(sid, "Tan", "Leo", raw_mid=80.0, raw_fin=80.0)], units=3.0),
        ]
        students = {sid: _make_profile(sid, "Leo Tan", "BSEE 1A")}

        # Direct isolated DB persistence check
        self.assertIsNone(db_persistence.load_academic_policy_db("delinquency_policy"))
        db_persistence.save_academic_policy_db("delinquency_policy", {"warning_min_failed_pct": 22.0}, updated_by="dean_user")
        loaded = db_persistence.load_academic_policy_db("delinquency_policy")
        self.assertIsInstance(loaded, dict)
        self.assertAlmostEqual(float(loaded["warning_min_failed_pct"]), 22.0, places=2)

        with patch.object(auth, "_load_users", return_value=self._users_map), \
             patch.object(auth.session_tracker, "is_session_revoked", return_value=False):

            # Dean GET
            csrf = self._set_session_for(self.dean)
            r_get = self.client.get("/api/student-monitoring/policy")
            self.assertEqual(r_get.status_code, 200)
            self.assertTrue(r_get.get_json()["can_edit_policy"])
            self.assertIn("no-store", r_get.headers.get("Cache-Control", ""))

            # Dean PUT invalid threshold -> 400
            r_bad = self.client.put(
                "/api/student-monitoring/policy",
                json={"warning_min_failed_pct": 80.0, "probation_min_failed_pct": 40.0},
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(r_bad.status_code, 400)

            # Dean PUT valid threshold -> 200
            r_dean_ok = self.client.put(
                "/api/student-monitoring/policy",
                json={"warning_min_failed_pct": 15.0, "warning_min_failed_units": 6.0},
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(r_dean_ok.status_code, 200)
            updated_pol = r_dean_ok.get_json().get("policy", r_dean_ok.get_json())
            self.assertAlmostEqual(float(updated_pol["warning_min_failed_pct"]), 15.0, places=2)

            # 20% failure now triggers Warning under lowered 15% threshold
            tor_after = student_monitoring_engine.get_student_tor_record(
                self.dean, sid, courses_override=courses, students_override=students
            )
            self.assertEqual(tor_after["current_delinquency"], "Warning")

            # Program Head PUT -> 200
            csrf_ph = self._set_session_for(self.prog_head_ee)
            r_ph_ok = self.client.put(
                "/api/student-monitoring/policy",
                json={"warning_min_failed_pct": 30.0, "warning_min_failed_units": 6.0},
                headers={"X-CSRF-Token": csrf_ph},
            )
            self.assertEqual(r_ph_ok.status_code, 200)

            # Same 20% failure returns to Good Standing when threshold is raised to 30% & 6 units
            tor_good = student_monitoring_engine.get_student_tor_record(
                self.dean, sid, courses_override=courses, students_override=students
            )
            self.assertEqual(tor_good["current_delinquency"], "Good Standing")

            # Faculty PUT -> 403
            csrf_fac = self._set_session_for(self.faculty_a)
            r_fac_get = self.client.get("/api/student-monitoring/policy")
            self.assertEqual(r_fac_get.status_code, 200)
            self.assertFalse(r_fac_get.get_json()["can_edit_policy"])
            r_fac_put = self.client.put(
                "/api/student-monitoring/policy",
                json={"warning_min_failed_pct": 10.0},
                headers={"X-CSRF-Token": csrf_fac},
            )
            self.assertEqual(r_fac_put.status_code, 403)

            # Student PUT -> 403
            csrf_stu = self._set_session_for(self.student_u)
            r_stu_put = self.client.put(
                "/api/student-monitoring/policy",
                json={"warning_min_failed_pct": 10.0},
                headers={"X-CSRF-Token": csrf_stu},
            )
            self.assertEqual(r_stu_put.status_code, 403)

    # ------------------------------------------------------------------
    # Test 7: RBAC scoping & student exit survey gating on /me
    # ------------------------------------------------------------------
    def test_07_rbac_scoping_and_student_exit_survey_gating(self):
        sid_a = "2025-00001"
        sid_b = "2025-00002"
        sid_ce = "2025-00003"

        courses = [
            _make_course_doc(
                "r_ee_a", "BES 101", "Engineering Drawing", "2025-2026", "1st Semester",
                [_make_student_entry(sid_a, "Dela Cruz", "Juan", "BSEE 1A", raw_mid=78.0, raw_fin=84.0)],
                program_code="BSEE", owner="faculty_a", instructor="Engr. Faculty A", section="1A",
            ),
            _make_course_doc(
                "r_ee_b", "BES 101", "Engineering Drawing", "2025-2026", "1st Semester",
                [_make_student_entry(sid_b, "Ramos", "Clara", "BSEE 1B", raw_mid=72.0, raw_fin=76.0)],
                program_code="BSEE", owner="faculty_b", instructor="Engr. Faculty B", section="1B",
            ),
            _make_course_doc(
                "r_ce_1", "BES 101", "Engineering Drawing", "2025-2026", "1st Semester",
                [_make_student_entry(sid_ce, "Bautista", "Mark", "BSCE 1A", raw_mid=80.0, raw_fin=82.0)],
                program_code="BSCE", owner="faculty_b", instructor="Engr. Faculty B", section="1A",
            ),
        ]
        students = {
            sid_a: _make_profile(sid_a, "Juan Dela Cruz", "BSEE 1A"),
            sid_b: _make_profile(sid_b, "Clara Ramos", "BSEE 1B"),
            sid_ce: _make_profile(sid_ce, "Mark Bautista", "BSCE 1A"),
        }

        survey_state = {"completed": False}

        def _fake_survey(student_id, course_id):
            if str(student_id) == sid_a and str(course_id) == "r_ee_a" and survey_state["completed"]:
                return {"student_id": student_id, "course_id": course_id, "is_completed": True}
            return None

        with patch.object(auth, "_load_users", return_value=self._users_map), \
             patch.object(auth.session_tracker, "is_session_revoked", return_value=False), \
             patch.object(student_monitoring_engine, "_load_all_courses_readonly", return_value=courses), \
             patch.object(student_monitoring_engine, "_load_all_students_readonly", return_value=students), \
             patch.object(db_persistence, "get_student_survey_response_db", side_effect=_fake_survey), \
             patch.object(db_persistence, "get_survey_response_db", side_effect=_fake_survey, create=True):

            # Unauthenticated -> 401
            with self.client.session_transaction() as sess:
                sess.clear()
            self.assertEqual(self.client.get("/api/student-monitoring/directory").status_code, 401)
            self.assertEqual(self.client.get("/api/student-monitoring/me").status_code, 401)

            # Faculty A: only own section, 403 on Faculty B's student & export-summary
            self._set_session_for(self.faculty_a)
            r_fac_dir = self.client.get("/api/student-monitoring/directory")
            self.assertEqual(r_fac_dir.status_code, 200)
            self.assertIn("no-store", r_fac_dir.headers.get("Cache-Control", ""))
            fac_ids = [s["student_id"] for s in r_fac_dir.get_json()["students"]]
            self.assertEqual(fac_ids, [sid_a])
            self.assertEqual(self.client.get(f"/api/student-monitoring/students/{sid_b}/tor").status_code, 403)
            self.assertEqual(self.client.get(f"/api/student-monitoring/students/{sid_ce}/tor").status_code, 403)
            self.assertEqual(self.client.get("/api/student-monitoring/export-summary?format=xlsx").status_code, 403)

            # Program Head (BSEE): sees sid_a & sid_b, blocked from BSCE sid_ce
            self._set_session_for(self.prog_head_ee)
            r_ph_dir = self.client.get("/api/student-monitoring/directory")
            self.assertEqual(r_ph_dir.status_code, 200)
            ph_ids = sorted(s["student_id"] for s in r_ph_dir.get_json()["students"])
            self.assertEqual(ph_ids, sorted([sid_a, sid_b]))
            self.assertEqual(self.client.get(f"/api/student-monitoring/students/{sid_ce}/tor").status_code, 403)

            # Dean: college-wide (all 3 students)
            self._set_session_for(self.dean)
            r_dean_dir = self.client.get("/api/student-monitoring/directory")
            self.assertEqual(r_dean_dir.status_code, 200)
            dean_ids = sorted(s["student_id"] for s in r_dean_dir.get_json()["students"])
            self.assertEqual(dean_ids, sorted([sid_a, sid_b, sid_ce]))

            # Student: blocked from directory / other students / policy / export-summary, allowed on /me
            self._set_session_for(self.student_u)
            self.assertEqual(self.client.get("/api/student-monitoring/directory").status_code, 403)
            self.assertEqual(self.client.get(f"/api/student-monitoring/students/{sid_b}/tor").status_code, 403)
            self.assertEqual(self.client.get("/api/student-monitoring/policy").status_code, 403)
            self.assertEqual(self.client.get("/api/student-monitoring/export-summary?format=xlsx").status_code, 403)

            # /me BEFORE exit survey: masked final/AFG/transmuted, visible midterm
            r_me_gated = self.client.get("/api/student-monitoring/me")
            self.assertEqual(r_me_gated.status_code, 200)
            self.assertIn("private, no-cache, no-store, must-revalidate", r_me_gated.headers.get("Cache-Control", ""))
            enr_gated = r_me_gated.get_json()["terms"][0]["enrollments"][0]
            self.assertIsNotNone(enr_gated["midterm_grade"])
            self.assertIsNone(enr_gated["final_grade"])
            self.assertIsNone(enr_gated["afg"])
            self.assertIsNone(enr_gated["afg_rounded"])
            self.assertIsNone(enr_gated["transmuted_grade"])
            self.assertEqual(enr_gated["remarks"], "Survey Required")
            self.assertTrue(enr_gated["survey_gated"])

            # /me AFTER exit survey: grades unmasked
            survey_state["completed"] = True
            r_me_open = self.client.get("/api/student-monitoring/me")
            self.assertEqual(r_me_open.status_code, 200)
            enr_open = r_me_open.get_json()["terms"][0]["enrollments"][0]
            self.assertIsNotNone(enr_open["final_grade"])
            self.assertIsNotNone(enr_open["afg"])
            self.assertIsNotNone(enr_open["transmuted_grade"])
            self.assertFalse(enr_open.get("survey_gated", False))

    # ------------------------------------------------------------------
    # Test 8: White-paper PDF / DOCX / XLSX exports, PoS handoff & JS syntax
    # ------------------------------------------------------------------
    def test_08_white_paper_exports_and_plan_of_study_handoff(self):
        sid = "2025-00801"
        courses = [
            _make_course_doc(
                "ex_1", "BES 101", "Engineering Drawing", "2025-2026", "1st Semester",
                [_make_student_entry(sid, "Villanueva", "Marco", "BSEE 1A", clo_split=(42.0, 40.0, 42.0, 40.0))],
                units=3.0,
            ),
            _make_course_doc(
                "ex_2", "Math 111", "Calculus 1", "2025-2026", "1st Semester",
                [_make_student_entry(sid, "Villanueva", "Marco", "BSEE 1A", raw_mid=20.0, raw_fin=20.0)],
                units=3.0,
            ),
        ]
        students = {sid: _make_profile(sid, "Marco Villanueva", "BSEE 1A")}

        directory = student_monitoring_engine.get_student_monitoring_directory(
            self.dean, courses_override=courses, students_override=students
        )
        tor = student_monitoring_engine.get_student_tor_record(
            self.dean, sid, courses_override=courses, students_override=students
        )

        # Plan of Study handoff
        handoff = tor.get("plan_of_study_handoff") or {}
        completed_norm = {_norm_code(c) for c in (handoff.get("completed_courses") or [])}
        failed_norm = {_norm_code(c) for c in (handoff.get("failed_courses") or [])}
        self.assertIn("BES 101", completed_norm)
        self.assertIn("MATH 111", failed_norm)

        # PDF export
        pdf_bytes = student_monitoring_exporter.export_student_tor_pdf(tor)
        self.assertIsInstance(pdf_bytes, (bytes, bytearray))
        self.assertTrue(bytes(pdf_bytes).startswith(b"%PDF"))

        # DOCX export
        docx_bytes = student_monitoring_exporter.export_student_tor_docx(tor)
        self.assertTrue(zipfile.is_zipfile(io.BytesIO(docx_bytes)))
        docx_xml = _extract_docx_text(docx_bytes)
        self.assertIn("UNOFFICIAL TRANSCRIPT", docx_xml.upper())
        self.assertIn("PST", docx_xml.upper())
        self.assertIn("Marco Villanueva", docx_xml)

        # XLSX export (2 sheets)
        xlsx_bytes = student_monitoring_exporter.export_program_monitoring_summary_xlsx(directory)
        self.assertTrue(zipfile.is_zipfile(io.BytesIO(xlsx_bytes)))
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), read_only=True)
        try:
            self.assertEqual(len(wb.sheetnames), 2, f"Expected 2 sheets, got {wb.sheetnames}")
        finally:
            wb.close()

        # JS syntax verification
        for rel in ("static/student_monitoring.js", "static/plan_of_study_manager.js"):
            js_path = os.path.join(BASE_DIR, rel)
            proc = subprocess.run(["node", "--check", js_path], capture_output=True, text=True, timeout=15)
            self.assertEqual(
                proc.returncode,
                0,
                f"node --check failed for {rel}.\nSTDERR: {proc.stderr}",
            )


if __name__ == "__main__":
    unittest.main()
