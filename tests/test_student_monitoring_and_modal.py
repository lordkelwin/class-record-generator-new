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
        self.assoc_dean = _user_dict("assoc_dean_u", "faculty", "Dr. Assoc Dean", workflow_roles=["associate_dean", "review_committee"], program_codes=["*"])
        self.staff_u = _user_dict("staff_u", "staff", "Academic Staff", workflow_roles=["staff"], program_codes=["*"])
        self.qa_only = _user_dict("qa_only_u", "faculty", "QA Only", workflow_roles=["qa_head", "review_committee"], program_codes=["*"])
        self.prog_head_ee = _user_dict("ph_bsee", "program_head", "Dr. BSEE Head", workflow_roles=["program_head"], program_codes=["BSEE"])
        self.adviser_ee = _user_dict("adviser_bsee", "faculty", "Engr. Adviser EE", workflow_roles=["review_committee", "enrollment_adviser"], program_codes=["BSEE"])
        self.adviser_ee["is_enrollment_adviser"] = True
        self.adviser_ce = _user_dict("adviser_bsce", "enrollment_adviser", "Engr. Adviser CE", workflow_roles=["enrollment_adviser"], program_codes=["BSCE"])
        self.adviser_ce["is_enrollment_adviser"] = True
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
            "assoc_dean_u": {
                "username": "assoc_dean_u",
                "password_hash": generate_password_hash("pw123456"),
                "full_name": "Dr. Assoc Dean",
                "role": "faculty",
                "workflow_roles": ["associate_dean", "review_committee"],
                "program_codes": ["*"],
                "must_change_password": False,
                "can_access_faculty_tools": True,
                "is_staff": False,
            },
            "staff_u": {
                "username": "staff_u",
                "password_hash": generate_password_hash("pw123456"),
                "full_name": "Academic Staff",
                "role": "staff",
                "workflow_roles": ["staff"],
                "program_codes": ["*"],
                "must_change_password": False,
                "can_access_faculty_tools": False,
                "is_staff": True,
            },
            "qa_only_u": {
                "username": "qa_only_u",
                "password_hash": generate_password_hash("pw123456"),
                "full_name": "QA Only",
                "role": "faculty",
                "workflow_roles": ["qa_head", "review_committee"],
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
            "adviser_bsee": {
                "username": "adviser_bsee",
                "password_hash": generate_password_hash("pw123456"),
                "full_name": "Engr. Adviser EE",
                "role": "faculty",
                "workflow_roles": ["review_committee", "enrollment_adviser"],
                "is_enrollment_adviser": True,
                "program_codes": ["BSEE"],
                "must_change_password": False,
                "can_access_faculty_tools": True,
                "is_staff": False,
            },
            "adviser_bsce": {
                "username": "adviser_bsce",
                "password_hash": generate_password_hash("pw123456"),
                "full_name": "Engr. Adviser CE",
                "role": "enrollment_adviser",
                "workflow_roles": ["enrollment_adviser"],
                "is_enrollment_adviser": True,
                "program_codes": ["BSCE"],
                "must_change_password": False,
                "can_access_faculty_tools": False,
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
        self.assertIn("usep-obe-static-v11", sw)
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

        # Student B: 3 failed attempts on Math 111 -> Dismissed from the Academic Unit
        tor_b = student_monitoring_engine.get_student_tor_record(
            self.dean, sid_b, courses_override=courses, students_override=students
        )
        self.assertEqual(tor_b["current_delinquency"], "Dismissed from the Academic Unit")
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

            # Untagged Faculty -> 403 on transcript policy endpoints
            csrf_fac = self._set_session_for(self.faculty_a)
            self.assertEqual(self.client.get("/api/student-monitoring/policy").status_code, 403)
            self.assertEqual(
                self.client.put(
                    "/api/student-monitoring/policy",
                    json={"warning_min_failed_pct": 10.0},
                    headers={"X-CSRF-Token": csrf_fac},
                ).status_code,
                403,
            )

            # Enrollment Adviser GET policy -> 200 (read-only), PUT -> 403
            csrf_adv = self._set_session_for(self.adviser_ee)
            r_adv_get = self.client.get("/api/student-monitoring/policy")
            self.assertEqual(r_adv_get.status_code, 200)
            self.assertFalse(r_adv_get.get_json()["can_edit_policy"])
            r_adv_put = self.client.put(
                "/api/student-monitoring/policy",
                json={"warning_min_failed_pct": 10.0},
                headers={"X-CSRF-Token": csrf_adv},
            )
            self.assertEqual(r_adv_put.status_code, 403)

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

            # Untagged Faculty A -> 403 on ALL transcript monitoring routes
            self._set_session_for(self.faculty_a)
            self.assertEqual(self.client.get("/api/student-monitoring/directory").status_code, 403)
            self.assertEqual(self.client.get(f"/api/student-monitoring/students/{sid_a}/tor").status_code, 403)
            self.assertEqual(self.client.get("/api/student-monitoring/export-summary?format=xlsx").status_code, 403)

            # QA-Head-Only -> 403
            self._set_session_for(self.qa_only)
            self.assertEqual(self.client.get("/api/student-monitoring/directory").status_code, 403)

            # Faculty tagged as Enrollment Adviser (BSEE): sees all BSEE students, blocked from BSCE & forged program filter
            self._set_session_for(self.adviser_ee)
            r_adv_dir = self.client.get("/api/student-monitoring/directory")
            self.assertEqual(r_adv_dir.status_code, 200)
            self.assertIn("no-store", r_adv_dir.headers.get("Cache-Control", ""))
            adv_ids = sorted(s["student_id"] for s in r_adv_dir.get_json()["students"])
            self.assertEqual(adv_ids, sorted([sid_a, sid_b]))
            self.assertEqual(self.client.get("/api/student-monitoring/directory?program=BSCE").status_code, 403)
            self.assertEqual(self.client.get(f"/api/student-monitoring/students/{sid_ce}/tor").status_code, 403)
            self.assertEqual(self.client.get("/api/student-monitoring/export-summary?format=xlsx").status_code, 403)

            # Standalone Enrollment Adviser (BSCE): sees only BSCE student
            self._set_session_for(self.adviser_ce)
            r_adv_ce_dir = self.client.get("/api/student-monitoring/directory")
            self.assertEqual(r_adv_ce_dir.status_code, 200)
            self.assertEqual([s["student_id"] for s in r_adv_ce_dir.get_json()["students"]], [sid_ce])
            self.assertEqual(self.client.get(f"/api/student-monitoring/students/{sid_a}/tor").status_code, 403)

            # Associate Dean & Staff: college-wide (all 3 students)
            for college_u in (self.assoc_dean, self.staff_u):
                self._set_session_for(college_u)
                rc = self.client.get("/api/student-monitoring/directory")
                self.assertEqual(rc.status_code, 200)
                self.assertEqual(sorted(s["student_id"] for s in rc.get_json()["students"]), sorted([sid_a, sid_b, sid_ce]))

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

    # ------------------------------------------------------------------
    # Test 9: Remarks wrapping, CSS clamping & tooltip containment
    # ------------------------------------------------------------------
    def test_09_remarks_wrapping_css_clamping_and_tooltip_containment(self):
        css_path = os.path.join(BASE_DIR, "static", "theme_and_shell.css")
        sm_js_path = os.path.join(BASE_DIR, "static", "student_monitoring.js")
        dash_path = os.path.join(BASE_DIR, "templates", "student_dashboard.html")

        with open(css_path, "r", encoding="utf-8") as f:
            css = f.read()
        with open(dash_path, "r", encoding="utf-8") as f:
            dash_html = f.read()

        # .sm-basis-tip-bubble must be hidden by default
        bubble_match = re.search(r"\.sm-basis-tip-bubble\s*\{([^}]*)\}", css, re.DOTALL)
        self.assertIsNotNone(bubble_match, "Missing '.sm-basis-tip-bubble { ... }' rule in static/theme_and_shell.css")
        self.assertRegex(
            bubble_match.group(1),
            r"display\s*:\s*none\s*;",
            ".sm-basis-tip-bubble must default to display: none",
        )

        # Required wrapping, clamping, and cohort CSS tokens
        for token in (
            ".sm-col-remarks",
            ".sm-col-remarks-tor",
            "overflow-wrap: anywhere",
            "word-break: break-word",
            ".sm-pill-wrap",
            ".sm-remark-chips",
            ".sm-remark-chip",
            ".sm-remarks-clamped",
        ):
            self.assertIn(token, css, f"Missing '{token}' in static/theme_and_shell.css")

        # @media print must unclamp remarks
        print_blocks = re.findall(r"@media\s+print\s*\{", css)
        self.assertTrue(print_blocks, "Missing @media print block in static/theme_and_shell.css")
        print_idx = css.rfind("@media print")
        print_section = css[print_idx:]
        self.assertIn(".sm-remarks-clamped", print_section, "@media print must unclamp .sm-remarks-clamped")
        self.assertTrue(
            "overflow: visible" in print_section or "-webkit-line-clamp: unset" in print_section,
            "@media print must expose full remarks text without clipping",
        )

        # Dark mode overrides for remark chips, cohort header, and batch chip
        self.assertIn('data-theme="dark"', css)
        for sel in (".sm-remark-chip", ".sm-cohort-header", ".sm-batch-chip"):
            self.assertRegex(
                css,
                rf'data-theme="dark"\]\s*{re.escape(sel)}',
                f"Missing dark mode override for '{sel}' in static/theme_and_shell.css",
            )

        # Student dashboard template must apply wrapping classes to TOR remarks
        self.assertIn("sm-col-remarks-tor", dash_html)
        self.assertIn("sm-pill-wrap", dash_html)

        # Node.js DOM-stub test against static/student_monitoring.js
        node_script = r"""
const fs = require('fs');
const assert = require('assert');
const vm = require('vm');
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
    getAttribute(k) { return attrs[k] !== undefined ? attrs[k] : null; },
    appendChild(child) { child.parentNode = el; el.children.push(child); return child; },
    removeChild(child) {
      const idx = el.children.indexOf(child);
      if (idx >= 0) el.children.splice(idx, 1);
      child.parentNode = null;
      return child;
    },
    remove() { if (el.parentNode) el.parentNode.removeChild(el); },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    removeEventListener(type, fn) {
      if (!listeners[type]) return;
      listeners[type] = listeners[type].filter(f => f !== fn);
    },
    dispatchEvent(evt) {
      evt.target = evt.target || el;
      (listeners[evt.type] || []).slice().forEach(fn => fn(evt));
    },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    focus() {},
    closest() { return null; }
  };
  return el;
}

const body = makeEl('body');
const root = makeEl('div');
root.id = 'studentMonitoringRoot';
body.appendChild(root);

const docListeners = {};
const byId = { studentMonitoringRoot: root };

const document = {
  body,
  head: makeEl('head'),
  documentElement: makeEl('html'),
  activeElement: null,
  createElement: makeEl,
  getElementById(id) {
    if (byId[id]) return byId[id];
    return body.children.find(c => c.id === id) || null;
  },
  addEventListener(type, fn) { (docListeners[type] = docListeners[type] || []).push(fn); },
  removeEventListener(type, fn) {
    if (!docListeners[type]) return;
    docListeners[type] = docListeners[type].filter(f => f !== fn);
  },
  dispatchEvent(evt) { (docListeners[evt.type] || []).slice().forEach(fn => fn(evt)); },
  querySelector() { return null; },
  querySelectorAll() { return []; }
};

const unbrokenToken = 'UNBROKEN_' + 'X'.repeat(71);
assert.strictEqual(unbrokenToken.length, 80);

const longRemarks = [
  'Failed Math 111 (Calculus 1) - Prerequisite chain blocked for Math 121 and EE 211',
  'Failed BES 103 (Computer Fundamentals) - Academic Probation triggered under current policy',
  'Failed EE 201 (Circuits Analysis) - Token: ' + unbrokenToken,
  'Residency Alert: 5.5 of 6.0 maximum years elapsed'
];

const mockDir = {
  scope: 'college',
  scope_label: 'College-Wide',
  can_export_summary: true,
  can_edit_policy: true,
  policy: { max_residency_years: 6, residency_alert_years: 5 },
  filters_options: {
    programs: ['BSEE'],
    year_levels: ['1', '2', '3', '4'],
    academic_years: ['2026-2027'],
    semesters: ['1st Semester'],
    standings: ['Regular', 'Irregular'],
    delinquency_tiers: ['Good Standing', 'Warning', 'Probation', 'Dismissal / Under Advisement'],
    batches: [{ key: '2026-xxxxx', label: '2026-xxxxx (Batch 2026)', year: 2026, count: 1 }]
  },
  kpis: { total_students: 1, regular: 0, irregular: 1, good_standing: 0, warning: 0, probation: 1, dismissal: 0, residency_alert: 1 },
  cohort_groups: [{
    cohort_key: '2026-xxxxx',
    cohort_label: '2026-xxxxx (Batch 2026)',
    cohort_year: 2026,
    is_unclassified: false,
    total_students: 1,
    regular_count: 0,
    irregular_count: 1,
    summary_text: '1 student • 0 Regular • 1 Irregular',
    students: [{
      student_id: '2026-00012',
      full_name: 'Santos, Maria',
      program_code: 'BSEE',
      current_year_level: 2,
      current_year_level_label: 'Year 2',
      current_standing: 'Irregular',
      standing_reasons: longRemarks,
      remarks_items: longRemarks,
      remarks_summary: longRemarks.join('; '),
      current_delinquency_status: 'Probation',
      delinquency_basis: 'Failed 9.0 of 15.0 units (60.0%) in 1st Semester -> Probation',
      residency_years: 5.5,
      residency_alert: true,
      total_units_earned: 45,
      curriculum_required_units: 180,
      cgwa: 2.85,
      cohort_key: '2026-xxxxx',
      cohort_label: '2026-xxxxx (Batch 2026)',
      cohort_year: 2026,
      id_suffix_num: 12,
      is_unclassified: false
    }]
  }],
  students: [],
  generated_at_pst: 'Dec 25, 2026 09:00 AM PST'
};
mockDir.students = mockDir.cohort_groups[0].students.slice();

const longTorRemark = 'Failed - Required retake prior to EE 311; ' + unbrokenToken;
const mockTor = {
  student_id: '2026-00012',
  full_name: 'Santos, Maria',
  program_code: 'BSEE',
  program_name: 'BS Electrical Engineering',
  current_standing: 'Irregular',
  current_delinquency_status: 'Probation',
  delinquency_basis: 'Failed 9.0 of 15.0 units (60.0%)',
  residency_years: 5.5,
  residency_alert: true,
  total_units_earned: 45,
  curriculum_required_units: 180,
  cgwa: 2.85,
  generated_at_pst: 'Dec 25, 2026 09:00 AM PST',
  terms: [{
    term_label: '1st Semester, A.Y. 2026-2027',
    academic_year: '2026-2027',
    semester: '1st Semester',
    standing: 'Irregular',
    delinquency_status: 'Probation',
    units_enrolled: 3,
    units_earned: 0,
    units_failed: 3,
    units_dropped: 0,
    units_inc: 0,
    term_gwa: 5.0,
    enrollments: [{
      course_id: 'c_ee201',
      course_code: 'EE 201',
      course_title: 'Circuits Analysis',
      units: 3,
      midterm_grade: 60,
      final_grade: 62,
      afg: 61,
      afg_rounded: 61,
      transmuted_grade: '5.00',
      remarks: longTorRemark,
      record_status: 'Approved / Finalized',
      survey_gated: false,
      clo_performance: { has_clo_mapping: false, fallback_message: 'No CLO mapping recorded yet' }
    }]
  }]
};

const window = {
  document,
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent() {},
  getComputedStyle() { return { overflow: body.style.overflow }; }
};

global.window = window;
global.document = document;
global.fetch = async (url) => {
  const s = String(url || '');
  if (s.includes('/api/student-monitoring/directory')) {
    return { ok: true, status: 200, json: async () => mockDir };
  }
  if (s.includes('/tor')) {
    return { ok: true, status: 200, json: async () => mockTor };
  }
  return { ok: false, status: 404, json: async () => ({ error: 'not found' }) };
};

vm.runInThisContext(code, { filename: process.argv[1] });

(async () => {
  const api = window.StudentMonitoring;
  assert.ok(api, 'window.StudentMonitoring must be exported');
  api.init();
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  // Verify wrapped chips, unbroken token, clamping, tooltip bubble, and Show more toggle
  assert.ok(root.innerHTML.includes('sm-remark-chips'), 'Roster must render .sm-remark-chips');
  assert.ok(root.innerHTML.includes('sm-remark-chip'), 'Roster must render .sm-remark-chip');
  assert.ok(root.innerHTML.includes(unbrokenToken), 'Unbroken 80-char token must be rendered cleanly');
  assert.ok(root.innerHTML.includes('sm-remarks-clamped'), 'Long remarks must be clamped initially');
  assert.ok(root.innerHTML.includes('data-sm-action="toggle-remark"'), 'Toggle-remark button must be rendered');
  assert.ok(root.innerHTML.includes('Show more'), 'Long remarks must show "Show more" initially');
  assert.ok(root.innerHTML.includes('sm-basis-info-btn'), 'Calculation basis info button must be rendered');
  assert.ok(!root.innerHTML.includes('sm-basis-tip-bubble'), 'Legacy inline tooltip bubble must not be rendered');

  // Simulate click on Show more toggle-remark button
  const fakeToggleBtn = {
    getAttribute(k) {
      if (k === 'data-sm-action') return 'toggle-remark';
      if (k === 'data-sm-student-id') return '2026-00012';
      return null;
    },
    closest(sel) { return sel === '[data-sm-action]' ? fakeToggleBtn : null; }
  };
  root.dispatchEvent({ type: 'click', target: fakeToggleBtn, preventDefault() {} });
  assert.ok(root.innerHTML.includes('Show less'), 'Clicking toggle-remark must switch button to "Show less"');
  assert.ok(root.innerHTML.includes('sm-remarks-expanded'), 'Clicking toggle-remark must expand remarks');

  // Toggle back to Show more
  root.dispatchEvent({ type: 'click', target: fakeToggleBtn, preventDefault() {} });
  assert.ok(root.innerHTML.includes('Show more'), 'Second click must collapse back to "Show more"');

  // Open TOR modal and assert Remarks <td> does NOT use sm-cell-nowrap
  await api.openTorModal('2026-00012');
  const backdrop = body.children.find(c => c.id === 'smTorModalBackdrop');
  assert.ok(backdrop, 'TOR modal backdrop must mount on document.body');
  const torHtml = backdrop.innerHTML;
  assert.ok(torHtml.includes('sm-col-remarks-tor'), 'TOR table must use .sm-col-remarks-tor');
  assert.ok(torHtml.includes('sm-pill-wrap'), 'TOR remarks pill must use .sm-pill-wrap');

  const remarksTdMatch = torHtml.match(/<td([^>]*)>\s*<span[^>]*class="[^"]*sm-pill-wrap[^"]*"[^>]*>[^<]*UNBROKEN_/);
  assert.ok(remarksTdMatch, 'Could not locate TOR remarks <td> containing long remark');
  assert.ok(!remarksTdMatch[1].includes('sm-cell-nowrap'), 'TOR remarks <td> must NOT have sm-cell-nowrap');

  api.closeTorModal();
  console.log('SM_REMARKS_AND_TOOLTIP_OK');
})().catch(err => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            ["node", "-e", node_script, sm_js_path],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node DOM-stub remarks/tooltip test failed.\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}",
        )
        self.assertIn("SM_REMARKS_AND_TOOLTIP_OK", proc.stdout)

    # ------------------------------------------------------------------
    # Test 10: ID cohort segregation, natural sort, filters & exports
    # ------------------------------------------------------------------
    def test_10_student_id_cohort_segregation_natural_sort_filters_and_exports(self):
        raw_ids = [
            "2026-00012",
            "2026-00003",
            "2024-01045",
            "2022-00321",
            "2019-00100",
            "LEGACY-99",
            "TEMP-1",
        ]

        # parse_student_id_cohort accuracy & immutability
        for sid in raw_ids:
            parsed = student_monitoring_engine.parse_student_id_cohort(sid)
            if sid.startswith("20") and "-" in sid:
                yr, suffix = sid.split("-", 1)
                self.assertEqual(parsed["cohort_year"], int(yr))
                self.assertEqual(parsed["cohort_key"], f"{yr}-xxxxx")
                self.assertEqual(parsed["cohort_label"], f"{yr}-xxxxx (Batch {yr})")
                self.assertEqual(parsed["id_suffix_num"], int(suffix))
                self.assertFalse(parsed["is_unclassified"])
            else:
                self.assertIsNone(parsed["cohort_year"])
                self.assertEqual(parsed["cohort_key"], "OTHER")
                self.assertEqual(parsed["cohort_label"], "Other / Unclassified IDs")
                self.assertIsNone(parsed["id_suffix_num"])
                self.assertTrue(parsed["is_unclassified"])

        # Synthetic mock courses split across faculty_a and faculty_b for RBAC check
        # Give 2026-00012 a failing grade so Remarks column carries rich text in exports
        course_a_students = [
            _make_student_entry("2026-00012", "Alpha", "Twelve", "BSEE 1A", raw_mid=20.0, raw_fin=20.0),
            _make_student_entry("2024-01045", "Gamma", "FortyFive", "BSEE 2A", raw_mid=82.0, raw_fin=84.0),
            _make_student_entry("LEGACY-99", "Legacy", "NinetyNine", "BSEE 4A", raw_mid=78.0, raw_fin=80.0),
        ]
        course_b_students = [
            _make_student_entry("2026-00003", "Alpha", "Three", "BSEE 1B", raw_mid=85.0, raw_fin=85.0),
            _make_student_entry("2022-00321", "Delta", "ThreeTwoOne", "BSEE 3B", raw_mid=80.0, raw_fin=80.0),
            _make_student_entry("2019-00100", "Epsilon", "Hundred", "BSEE 4B", raw_mid=75.0, raw_fin=78.0),
            _make_student_entry("TEMP-1", "Temp", "One", "BSEE 1B", raw_mid=80.0, raw_fin=82.0),
        ]
        courses = [
            _make_course_doc("coh_a", "BES 101", "Engineering Drawing", "2026-2027", "1st Semester", course_a_students, owner="faculty_a", instructor="Engr. Faculty A", section="1A"),
            _make_course_doc("coh_b", "BES 101", "Engineering Drawing", "2026-2027", "1st Semester", course_b_students, owner="faculty_b", instructor="Engr. Faculty B", section="1B"),
        ]
        students = {
            "2026-00012": _make_profile("2026-00012", "Twelve Alpha", "BSEE 1A"),
            "2026-00003": _make_profile("2026-00003", "Three Alpha", "BSEE 1B"),
            "2024-01045": _make_profile("2024-01045", "FortyFive Gamma", "BSEE 2A"),
            "2022-00321": _make_profile("2022-00321", "ThreeTwoOne Delta", "BSEE 3B"),
            "2019-00100": _make_profile("2019-00100", "Hundred Epsilon", "BSEE 4B"),
            "LEGACY-99": _make_profile("LEGACY-99", "NinetyNine Legacy", "BSEE 4A"),
            "TEMP-1": _make_profile("TEMP-1", "One Temp", "BSEE 1B"),
        }

        # Default newest order + natural numeric suffix sorting + OTHER last
        d_newest = student_monitoring_engine.get_student_monitoring_directory(
            self.dean, courses_override=courses, students_override=students
        )
        newest_keys = [g["cohort_key"] for g in d_newest["cohort_groups"]]
        self.assertEqual(
            newest_keys,
            ["2026-xxxxx", "2024-xxxxx", "2022-xxxxx", "2019-xxxxx", "OTHER"],
        )
        other_group = d_newest["cohort_groups"][-1]
        self.assertEqual(other_group["cohort_label"], "Other / Unclassified IDs")

        # Natural numeric suffix sorting inside 2026-xxxxx
        g_2026 = d_newest["cohort_groups"][0]
        self.assertEqual([s["student_id"] for s in g_2026["students"]], ["2026-00003", "2026-00012"])

        # Ensure original ID strings are unmutated across all returned students
        returned_ids = {s["student_id"] for s in d_newest["students"]}
        self.assertEqual(returned_ids, set(raw_ids))

        # Oldest order puts 2019-xxxxx first and OTHER STILL last
        d_oldest = student_monitoring_engine.get_student_monitoring_directory(
            self.dean,
            filters={"batch_order": "oldest"},
            courses_override=courses,
            students_override=students,
        )
        oldest_keys = [g["cohort_key"] for g in d_oldest["cohort_groups"]]
        self.assertEqual(
            oldest_keys,
            ["2019-xxxxx", "2022-xxxxx", "2024-xxxxx", "2026-xxxxx", "OTHER"],
        )

        # batch filter returns only requested cohort
        d_batch = student_monitoring_engine.get_student_monitoring_directory(
            self.dean,
            filters={"batch": "2026-xxxxx"},
            courses_override=courses,
            students_override=students,
        )
        self.assertEqual([g["cohort_key"] for g in d_batch["cohort_groups"]], ["2026-xxxxx"])
        self.assertEqual([s["student_id"] for s in d_batch["students"]], ["2026-00003", "2026-00012"])

        # search hides empty cohorts and keeps matching student nested under 2024-xxxxx
        d_search = student_monitoring_engine.get_student_monitoring_directory(
            self.dean,
            filters={"search": "01045"},
            courses_override=courses,
            students_override=students,
        )
        self.assertEqual([g["cohort_key"] for g in d_search["cohort_groups"]], ["2024-xxxxx"])
        self.assertEqual([s["student_id"] for s in d_search["cohort_groups"][0]["students"]], ["2024-01045"])

        # RBAC isolation: Enrollment Adviser (BSEE) sees all BSEE students grouped by cohort; untagged faculty blocked
        with self.assertRaises(PermissionError):
            student_monitoring_engine.get_student_monitoring_directory(
                self.faculty_a, courses_override=courses, students_override=students
            )
        d_adv = student_monitoring_engine.get_student_monitoring_directory(
            self.adviser_ee, courses_override=courses, students_override=students
        )
        self.assertEqual([g["cohort_key"] for g in d_adv["cohort_groups"]], ["2026-xxxxx", "2024-xxxxx", "2022-xxxxx", "2019-xxxxx", "OTHER"])
        self.assertEqual({s["student_id"] for s in d_adv["students"]}, {s["student_id"] for s in d_newest["students"]})

        # XLSX export contains cohort labels & Remarks column
        xlsx_bytes = student_monitoring_exporter.export_program_monitoring_summary_xlsx(d_newest)
        self.assertTrue(zipfile.is_zipfile(io.BytesIO(xlsx_bytes)))
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), read_only=True)
        try:
            self.assertEqual(len(wb.sheetnames), 2)
            all_text_parts = []
            for name in wb.sheetnames:
                ws = wb[name]
                for row in ws.iter_rows(values_only=True):
                    for cell in row:
                        if cell is not None:
                            all_text_parts.append(str(cell))
            xlsx_text = "\n".join(all_text_parts)
        finally:
            wb.close()
        self.assertIn("2026-xxxxx", xlsx_text)
        self.assertIn("Other / Unclassified IDs", xlsx_text)
        self.assertIn("Remarks", xlsx_text)

        # PDF export helper returns valid %PDF bytes
        pdf_bytes = student_monitoring_exporter.export_program_monitoring_summary_pdf(d_newest)
        self.assertIsInstance(pdf_bytes, (bytes, bytearray))
        self.assertTrue(bytes(pdf_bytes).startswith(b"%PDF"))

        # Flask endpoints: filter pass-through + PDF summary export + RBAC 403
        with patch.object(auth, "_load_users", return_value=self._users_map), \
             patch.object(auth.session_tracker, "is_session_revoked", return_value=False), \
             patch.object(student_monitoring_engine, "_load_all_courses_readonly", return_value=courses), \
             patch.object(student_monitoring_engine, "_load_all_students_readonly", return_value=students):

            self._set_session_for(self.dean)
            r_dir = self.client.get("/api/student-monitoring/directory?batch=2026-xxxxx&batch_order=oldest&sort_by=id_asc")
            self.assertEqual(r_dir.status_code, 200)
            r_dir_json = r_dir.get_json()
            self.assertEqual([g["cohort_key"] for g in r_dir_json["cohort_groups"]], ["2026-xxxxx"])
            self.assertEqual([s["student_id"] for s in r_dir_json["students"]], ["2026-00003", "2026-00012"])

            r_pdf = self.client.get("/api/student-monitoring/export-summary?format=pdf")
            self.assertEqual(r_pdf.status_code, 200)
            self.assertEqual(r_pdf.mimetype, "application/pdf")
            self.assertTrue(r_pdf.data.startswith(b"%PDF"))

            r_bad_fmt = self.client.get("/api/student-monitoring/export-summary?format=csv")
            self.assertEqual(r_bad_fmt.status_code, 400)

            self._set_session_for(self.faculty_a)
            self.assertEqual(self.client.get("/api/student-monitoring/export-summary?format=pdf").status_code, 403)

            self._set_session_for(self.student_u)
            self.assertEqual(self.client.get("/api/student-monitoring/export-summary?format=pdf").status_code, 403)

    # ------------------------------------------------------------------
    # Test 11: Delinquency portal popover, year format, filter bar & FAB clearance
    # ------------------------------------------------------------------
    def test_11_delinquency_popover_year_format_filter_bar_and_fab_clearance(self):
        css_path = os.path.join(BASE_DIR, "static", "theme_and_shell.css")
        idx_path = os.path.join(BASE_DIR, "templates", "index.html")
        sm_js_path = os.path.join(BASE_DIR, "static", "student_monitoring.js")

        with open(css_path, "r", encoding="utf-8") as f:
            css = f.read()
        with open(idx_path, "r", encoding="utf-8") as f:
            idx_html = f.read()
        with open(sm_js_path, "r", encoding="utf-8") as f:
            sm_js = f.read()

        # 1. CSS & Template contract checks
        for selector in (
            ".sm-basis-info-btn",
            ".sm-basis-popover",
            ".sm-filter-field",
            ".sm-filter-label",
        ):
            self.assertIn(selector, css, f"Missing '{selector}' in static/theme_and_shell.css")

        self.assertRegex(
            css,
            r"\.sm-root[^{]*\{[^}]*padding-bottom\s*:\s*84px\b",
            ".sm-root must define padding-bottom: 84px for bottom-left FAB clearance",
        )

        self.assertIn('data-theme="dark"', css)
        for sel in (".sm-basis-popover", ".sm-filter-label"):
            self.assertRegex(
                css,
                rf'data-theme="dark"\]\s*{re.escape(sel)}',
                f"Missing dark mode override for '{sel}' in static/theme_and_shell.css",
            )

        bubble_match = re.search(r"\.sm-basis-tip-bubble\s*\{([^}]*)\}", css, re.DOTALL)
        self.assertIsNotNone(bubble_match, "Missing '.sm-basis-tip-bubble { ... }' rule in static/theme_and_shell.css")
        self.assertRegex(
            bubble_match.group(1),
            r"display\s*:\s*none\s*;",
            ".sm-basis-tip-bubble must remain hidden (display: none) for legacy safety",
        )

        print_idx = css.rfind("@media print")
        self.assertGreaterEqual(print_idx, 0, "Missing @media print block in static/theme_and_shell.css")
        print_section = css[print_idx:]
        self.assertRegex(
            print_section,
            r"\.sm-basis-popover[^{]*\{[^}]*display\s*:\s*none",
            "@media print must hide .sm-basis-popover",
        )

        self.assertRegex(
            idx_html,
            r"(?:theme_and_shell\.css\?v=20270101a|filename=['\"]theme_and_shell\.css['\"]\s*,\s*v=['\"]20270101a['\"])",
            "templates/index.html must include v=20270101a cache-busting on theme_and_shell.css",
        )
        self.assertRegex(
            idx_html,
            r"student_monitoring\.js\?v=20270101a",
            "templates/index.html must include ?v=20270101a cache-busting on student_monitoring.js",
        )

        # Legacy tooltip bubble class must not appear anywhere in static/student_monitoring.js
        self.assertNotIn(
            "sm-basis-tip-bubble",
            sm_js,
            "static/student_monitoring.js must have ZERO sm-basis-tip-bubble occurrences",
        )

        # 2. Node.js DOM-stub behavioral test on static/student_monitoring.js
        node_script = r"""
const fs = require('fs');
const assert = require('assert');
const vm = require('vm');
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
    offsetWidth: 300,
    offsetHeight: 120,
    style: { overflow: '', position: '', left: '', top: '', zIndex: '' },
    children: [],
    parentNode: null,
    classList: makeClassList(),
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k] !== undefined ? attrs[k] : null; },
    appendChild(child) { child.parentNode = el; el.children.push(child); return child; },
    removeChild(child) {
      const idx = el.children.indexOf(child);
      if (idx >= 0) el.children.splice(idx, 1);
      child.parentNode = null;
      return child;
    },
    remove() { if (el.parentNode) el.parentNode.removeChild(el); },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    removeEventListener(type, fn) {
      if (!listeners[type]) return;
      listeners[type] = listeners[type].filter(f => f !== fn);
    },
    dispatchEvent(evt) {
      evt.target = evt.target || el;
      (listeners[evt.type] || []).slice().forEach(fn => fn(evt));
    },
    getBoundingClientRect() {
      return { top: 200, left: 400, right: 422, bottom: 222, width: 22, height: 22 };
    },
    contains(other) {
      if (other === el) return true;
      return el.children.some(c => c.contains && c.contains(other));
    },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    focus() {},
    closest() { return null; }
  };
  return el;
}

const body = makeEl('body');
const root = makeEl('div');
root.id = 'studentMonitoringRoot';
body.appendChild(root);

const docListeners = {};
const byId = { studentMonitoringRoot: root };

function findById(node, id) {
  if (!node) return null;
  if (node.id === id) return node;
  for (const c of (node.children || [])) {
    const hit = findById(c, id);
    if (hit) return hit;
  }
  return null;
}

const document = {
  body,
  head: makeEl('head'),
  documentElement: makeEl('html'),
  activeElement: null,
  createElement: makeEl,
  getElementById(id) {
    return byId[id] || findById(body, id);
  },
  addEventListener(type, fn) { (docListeners[type] = docListeners[type] || []).push(fn); },
  removeEventListener(type, fn) {
    if (!docListeners[type]) return;
    docListeners[type] = docListeners[type].filter(f => f !== fn);
  },
  dispatchEvent(evt) { (docListeners[evt.type] || []).slice().forEach(fn => fn(evt)); },
  querySelector() { return null; },
  querySelectorAll() { return []; }
};

const longBases = {
  good: 'Passed 18.0 of 18.0 enrolled units (0.0% failed rate) during 1st Semester, A.Y. 2026-2027 with no repeat-failure triggers under the active academic policy.',
  warning: 'Warning triggered: failed 6.0 of 18.0 enrolled units (33.3% failed rate, threshold 25.0%) in 1st Semester, A.Y. 2026-2027. Advisement conference recommended prior to next enlistment.',
  probation: 'Probation triggered: failed 9.0 of 15.0 enrolled units (60.0% failed rate, threshold 50.0%) in 1st Semester, A.Y. 2026-2027. Maximum load restriction applies pending Chair review.',
  dismissal: 'Dismissal / Under Advisement triggered: 3 consecutive failed attempts recorded in Math 111 (Calculus 1) plus 12.0 of 15.0 units failed (80.0% failed rate) under active college retention rules.'
};

const mockStudents = [
  {
    student_id: '2025-00001',
    full_name: 'Cruz, Juan',
    program_code: 'BSEE',
    year_level: '2nd Year',
    current_year_level: '2nd Year',
    current_year_level_label: '2nd Year',
    current_standing: 'Regular',
    standing_reasons: [],
    current_delinquency_status: 'Good Standing',
    delinquency_basis: longBases.good,
    residency_years: 2.0,
    residency_alert: false,
    total_units_earned: 54,
    curriculum_required_units: 180,
    cgwa: 1.75
  },
  {
    student_id: '2025-00002',
    full_name: 'Dela Cruz, Ana',
    program_code: 'BSEE',
    year_level: 'Year 2nd Year',
    current_year_level: 'Year 2nd Year',
    current_year_level_label: 'Year 2nd Year',
    current_standing: 'Irregular',
    standing_reasons: ['Failed EE 211 (Circuits 1)'],
    current_delinquency_status: 'Warning',
    delinquency_basis: longBases.warning,
    residency_years: 2.5,
    residency_alert: false,
    total_units_earned: 42,
    curriculum_required_units: 180,
    cgwa: 2.65
  },
  {
    student_id: '2025-00003',
    full_name: 'Santos, Maria',
    program_code: 'BSEE',
    year_level: '2',
    current_year_level: '2',
    current_standing: 'Irregular',
    standing_reasons: ['Failed Math 121 (Calculus 2)', 'Failed BES 103'],
    current_delinquency_status: 'Probation',
    delinquency_basis: longBases.probation,
    residency_years: 3.0,
    residency_alert: false,
    total_units_earned: 36,
    curriculum_required_units: 180,
    cgwa: 3.25
  },
  {
    student_id: '2025-00004',
    full_name: 'Reyes, Pedro',
    program_code: 'BSEE',
    year_level: '1st Year',
    current_year_level: '1st Year',
    current_year_level_label: 'Year 1st Year',
    current_standing: 'Irregular',
    standing_reasons: ['Failed Math 111 (3rd attempt)'],
    current_delinquency_status: 'Dismissal / Under Advisement',
    delinquency_basis: longBases.dismissal,
    residency_years: 5.5,
    residency_alert: true,
    total_units_earned: 24,
    curriculum_required_units: 180,
    cgwa: 4.10
  }
];

const mockDir = {
  scope: 'college',
  scope_label: 'College-Wide',
  can_export_summary: true,
  can_edit_policy: true,
  policy: { max_residency_years: 6, residency_alert_years: 5 },
  filters_options: {
    programs: ['BSEE'],
    year_levels: ['1', '2', '3', '4'],
    academic_years: ['2026-2027'],
    semesters: ['1st Semester'],
    standings: ['Regular', 'Irregular'],
    delinquency_tiers: ['Good Standing', 'Warning', 'Probation', 'Dismissal / Under Advisement'],
    batches: [{ key: '2025-xxxxx', label: '2025-xxxxx (Batch 2025)', year: 2025, count: 4 }]
  },
  kpis: { total_students: 4, regular: 1, irregular: 3, good_standing: 1, warning: 1, probation: 1, dismissal: 1, residency_alert: 1 },
  cohort_groups: [{
    cohort_key: '2025-xxxxx',
    cohort_label: '2025-xxxxx (Batch 2025)',
    cohort_year: 2025,
    is_unclassified: false,
    student_count: 4,
    total_students: 4,
    regular_count: 1,
    irregular_count: 3,
    students: mockStudents
  }],
  students: mockStudents.slice(),
  generated_at_pst: 'Dec 25, 2026 10:00 AM PST'
};

const window = {
  document,
  innerWidth: 1280,
  innerHeight: 720,
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent() {},
  getComputedStyle() { return { overflow: body.style.overflow }; }
};

global.window = window;
global.document = document;
global.fetch = async (url) => {
  const s = String(url || '');
  if (s.includes('/api/student-monitoring/directory')) {
    return { ok: true, status: 200, json: async () => mockDir };
  }
  return { ok: false, status: 404, json: async () => ({ error: 'not found' }) };
};

vm.runInThisContext(code, { filename: process.argv[1] });

(async () => {
  const api = window.StudentMonitoring;
  assert.ok(api, 'window.StudentMonitoring must be exported');
  assert.strictEqual(typeof api.formatYearLevel, 'function', 'formatYearLevel must be exported');
  assert.strictEqual(typeof api.showBasisPopover, 'function', 'showBasisPopover must be exported');
  assert.strictEqual(typeof api.hideBasisPopover, 'function', 'hideBasisPopover must be exported');

  // Verify formatYearLevel normalization cases
  assert.strictEqual(api.formatYearLevel('2nd Year'), '2nd Year');
  assert.strictEqual(api.formatYearLevel('Year 2nd Year'), '2nd Year');
  assert.strictEqual(api.formatYearLevel('Year 1st Year'), '1st Year');
  assert.strictEqual(api.formatYearLevel('2'), '2nd Year');
  assert.strictEqual(api.formatYearLevel('1st Year'), '1st Year');
  assert.strictEqual(api.formatYearLevel(''), '—');

  // Render roster with mock students across all 4 delinquency tiers
  api.init();
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  const html = root.innerHTML;
  assert.ok(!html.includes('Year 2nd Year'), 'Rendered roster must contain ZERO "Year 2nd Year"');
  assert.ok(!html.includes('Year 1st Year'), 'Rendered roster must contain ZERO "Year 1st Year"');
  assert.ok(html.includes('2nd Year'), 'Rendered roster must display normalized "2nd Year"');
  assert.ok(html.includes('1st Year'), 'Rendered roster must display normalized "1st Year"');
  assert.ok(html.includes('sm-basis-info-btn'), 'Rendered roster must include .sm-basis-info-btn');
  assert.ok(html.includes('data-sm-action="toggle-basis-popover"'), 'Info button must declare toggle-basis-popover action');
  assert.ok(!html.includes('sm-basis-tip-bubble'), 'Rendered roster must contain ZERO sm-basis-tip-bubble');

  const tbodyMatches = html.match(/<tbody[^>]*>[\s\S]*?<\/tbody>/gi) || [];
  assert.ok(tbodyMatches.length > 0, 'Rendered roster must include <tbody>');
  const tbodyCombined = tbodyMatches.join('\n');
  assert.ok(!tbodyCombined.includes('Calculation Basis'), '<tbody> must contain ZERO inline "Calculation Basis" text');
  const tbodyText = tbodyCombined.replace(/<[^>]*>/g, ' ');
  assert.ok(!/calculation basis/i.test(tbodyText), '<tbody> visible text must not contain "Calculation Basis"');

  // Simulate pinned popover show & hide
  const triggerBtn = makeEl('button');
  triggerBtn.className = 'sm-basis-info-btn';
  triggerBtn.setAttribute('data-sm-action', 'toggle-basis-popover');
  triggerBtn.setAttribute('data-sm-basis', longBases.dismissal);
  triggerBtn.setAttribute('data-sm-delinq', 'Dismissal / Under Advisement');
  triggerBtn.setAttribute('data-sm-student-name', 'Reyes, Pedro');
  triggerBtn.setAttribute('aria-expanded', 'false');

  api.showBasisPopover(triggerBtn, { pinned: true });
  const pop = body.children.find(c => c.id === 'smBasisPopover');
  assert.ok(pop, '#smBasisPopover must mount on document.body');
  assert.strictEqual(triggerBtn.getAttribute('aria-expanded'), 'true', 'triggerBtn aria-expanded must be "true" when popover is open');
  assert.ok(pop.innerHTML.includes(longBases.dismissal), '#smBasisPopover must display full calculation basis text');

  api.hideBasisPopover();
  assert.ok(!body.children.find(c => c.id === 'smBasisPopover'), '#smBasisPopover must be removed from document.body after hideBasisPopover');
  assert.strictEqual(triggerBtn.getAttribute('aria-expanded'), 'false', 'triggerBtn aria-expanded must reset to "false" after hideBasisPopover');

  console.log('SM_DELINQ_POPOVER_AND_YEAR_FMT_OK');
})().catch(err => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            ["node", "-e", node_script, sm_js_path],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node DOM-stub popover/year-format test failed.\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}",
        )
        self.assertIn("SM_DELINQ_POPOVER_AND_YEAR_FMT_OK", proc.stdout)

    # ------------------------------------------------------------------
    # Test 12: Manual / External Transcript Grades CRUD, RBAC, Duplicate
    #          Guard, Recalculation, Source Legends & Frontend UI Checks
    # ------------------------------------------------------------------
    def test_12_manual_external_grades_crud_rbac_recalc_and_srr_ui(self):
        sid_a = "2024-00901"
        sid_b = "2024-00902"
        courses = [
            _make_course_doc(
                "mg_ee_1", "EE 211", "Electrical Circuits 1", "2024-2025", "1st Semester",
                [_make_student_entry(sid_a, "Santos", "Ana", "BSEE 2A", raw_mid=20.0, raw_fin=20.0)],  # Failed 5.00
                program_code="BSEE", owner="faculty_a", instructor="Engr. Faculty A", section="2A", units=3.0,
            ),
            _make_course_doc(
                "mg_ee_2", "EE 212", "Electrical Circuits 2", "2024-2025", "1st Semester",
                [_make_student_entry(sid_b, "Lim", "Ben", "BSEE 2B", raw_mid=85.0, raw_fin=85.0)],
                program_code="BSEE", owner="faculty_b", instructor="Engr. Faculty B", section="2B", units=3.0,
            ),
        ]
        students = {
            sid_a: _make_profile(sid_a, "Ana Santos", "BSEE 2A"),
            sid_b: _make_profile(sid_b, "Ben Lim", "BSEE 2B"),
        }

        with patch.object(auth, "_load_users", return_value=self._users_map), \
             patch.object(auth.session_tracker, "is_session_revoked", return_value=False), \
             patch.object(student_monitoring_engine, "_load_all_courses_readonly", return_value=courses), \
             patch.object(student_monitoring_engine, "_load_all_students_readonly", return_value=students), \
             patch.object(db_persistence, "get_student_survey_response_db", return_value=None):

            # Baseline: Ana is Irregular due to Failed EE 211 (5.00)
            # Untagged faculty_a is blocked; adviser_ee (BSEE Enrollment Adviser) is allowed
            with self.assertRaises(PermissionError):
                student_monitoring_engine.get_student_tor_record(
                    self.faculty_a, sid_a, courses_override=courses, students_override=students
                )
            tor_base = student_monitoring_engine.get_student_tor_record(
                self.adviser_ee, sid_a, courses_override=courses, students_override=students
            )
            self.assertEqual(tor_base["standing"], "Irregular")
            self.assertTrue(tor_base["can_manage_manual_grades"])
            self.assertEqual(tor_base["terms"][0]["enrollments"][0]["source"], "class_record")
            self.assertEqual(tor_base["terms"][0]["enrollments"][0]["source_label"], "Class Record")

            # Student blocked from curriculum-courses and manual-grades writes -> 403
            stu_u = {**self.student_u, "student_id": sid_a, "username": sid_a}
            self._users_map[sid_a] = stu_u
            csrf_stu = self._set_session_for(stu_u)
            self.assertEqual(self.client.get("/api/student-monitoring/curriculum-courses").status_code, 403)
            self.assertEqual(
                self.client.post(
                    f"/api/student-monitoring/students/{sid_a}/manual-grades",
                    json={"course_code": "GE 111", "course_title": "Test", "units": 3, "academic_year": "2024-2025", "semester": "2nd Semester", "transmuted_grade": "1.75"},
                    headers={"X-CSRF-Token": csrf_stu},
                ).status_code,
                403,
            )

            # Untagged Faculty A blocked -> 403
            csrf_untagged = self._set_session_for(self.faculty_a)
            self.assertEqual(self.client.get("/api/student-monitoring/curriculum-courses?program=BSEE").status_code, 403)
            self.assertEqual(
                self.client.post(
                    f"/api/student-monitoring/students/{sid_a}/manual-grades",
                    json={"course_code": "GE 111", "course_title": "Self", "units": 3, "academic_year": "2024-2025", "semester": "2nd Semester", "transmuted_grade": "1.50"},
                    headers={"X-CSRF-Token": csrf_untagged},
                ).status_code,
                403,
            )

            # BSEE Enrollment Adviser allowed on curriculum catalog & BSEE students; BSCE adviser blocked -> 403
            csrf_fac = self._set_session_for(self.adviser_ee)
            r_cat = self.client.get("/api/student-monitoring/curriculum-courses?program=BSEE")
            self.assertEqual(r_cat.status_code, 200)
            self.assertIn("no-store", r_cat.headers.get("Cache-Control", ""))
            self.assertGreater(len(r_cat.get_json().get("courses") or []), 0)

            csrf_ce = self._set_session_for(self.adviser_ce)
            r_oob = self.client.post(
                f"/api/student-monitoring/students/{sid_b}/manual-grades",
                json={"course_code": "GE 111", "course_title": "Self", "units": 3, "academic_year": "2024-2025", "semester": "2nd Semester", "transmuted_grade": "1.50"},
                headers={"X-CSRF-Token": csrf_ce},
            )
            self.assertEqual(r_oob.status_code, 403)
            csrf_fac = self._set_session_for(self.adviser_ee)

            # Duplicate guard vs live Class Record -> 409
            r_dup_cr = self.client.post(
                f"/api/student-monitoring/students/{sid_a}/manual-grades",
                json={
                    "course_code": "EE 211",
                    "course_title": "Electrical Circuits 1",
                    "units": 3.0,
                    "academic_year": "2024-2025",
                    "semester": "1st Semester",
                    "transmuted_grade": "1.50",
                },
                headers={"X-CSRF-Token": csrf_fac},
            )
            self.assertEqual(r_dup_cr.status_code, 409)

            # Retake in DIFFERENT term allowed -> 201, recalculates Irregular -> Regular & updates CGWA
            r_add = self.client.post(
                f"/api/student-monitoring/students/{sid_a}/manual-grades",
                json={
                    "source_mode": "curriculum",
                    "course_code": "EE 211",
                    "course_title": "Electrical Circuits 1",
                    "units": 3.0,
                    "academic_year": "2024-2025",
                    "semester": "2nd Semester",
                    "transmuted_grade": "1.50",
                    "afg": 91.5,
                    "source_institution": "USeP Transfer Evaluation",
                    "instructor_name": "Engr. Retake",
                    "verification_status": "Verified",
                    "notes": "Approved retake clearance",
                },
                headers={"X-CSRF-Token": csrf_fac},
            )
            self.assertEqual(r_add.status_code, 201, r_add.get_data(as_text=True))
            added_data = r_add.get_json()
            entry_id = added_data["entry"]["entry_id"]
            self.assertEqual(added_data["entry"]["afg_rounded"], 92)
            self.assertIn("PST", added_data["entry"]["encoded_at_pst"])
            tor_after = added_data["tor"]
            self.assertEqual(tor_after["standing"], "Regular")
            self.assertEqual(tor_after["manual_grades_count"], 1)
            self.assertEqual(tor_after["cgwa"], 3.25)  # avg(5.00, 1.50)

            # Duplicate guard vs existing manual entry -> 409
            r_dup_man = self.client.post(
                f"/api/student-monitoring/students/{sid_a}/manual-grades",
                json={
                    "course_code": "EE 211",
                    "course_title": "Electrical Circuits 1",
                    "units": 3.0,
                    "academic_year": "2024-2025",
                    "semester": "2nd Semester",
                    "transmuted_grade": "2.00",
                },
                headers={"X-CSRF-Token": csrf_fac},
            )
            self.assertEqual(r_dup_man.status_code, 409)

            # Add custom transferred INC entry -> excluded from CGWA
            r_inc = self.client.post(
                f"/api/student-monitoring/students/{sid_a}/manual-grades",
                json={
                    "source_mode": "custom",
                    "course_code": "TRANS 101",
                    "course_title": "Bridging Seminar",
                    "units": 2.0,
                    "academic_year": "2024-2025",
                    "semester": "Midyear Term",
                    "transmuted_grade": "INC",
                    "source_institution": "Prior College",
                },
                headers={"X-CSRF-Token": csrf_fac},
            )
            self.assertEqual(r_inc.status_code, 201)
            inc_id = r_inc.get_json()["entry"]["entry_id"]
            self.assertEqual(r_inc.get_json()["tor"]["cgwa"], 3.25)  # INC excluded from GWA divisor
            self.assertEqual(r_inc.get_json()["tor"]["total_units_inc"], 2.0)

            # Edit manual entry -> preserves encoded_at_pst & sets updated_by
            r_edit = self.client.put(
                f"/api/student-monitoring/students/{sid_a}/manual-grades/{entry_id}",
                json={"transmuted_grade": "1.25", "notes": "Updated per registrar memo"},
                headers={"X-CSRF-Token": csrf_fac},
            )
            self.assertEqual(r_edit.status_code, 200)
            edited = r_edit.get_json()["entry"]
            self.assertEqual(edited["encoded_at_pst"], added_data["entry"]["encoded_at_pst"])
            self.assertEqual(edited["updated_by_username"], self.adviser_ee["username"])
            self.assertEqual(r_edit.get_json()["tor"]["cgwa"], 3.12)  # round((5.00+1.25)/2, 2) = 3.12 (banker's)

            # Student self-TOR sees manual grade read-only without survey gating
            self._set_session_for(stu_u)
            r_me = self.client.get("/api/student-monitoring/me")
            self.assertEqual(r_me.status_code, 200)
            me_tor = r_me.get_json()
            self.assertFalse(me_tor["can_manage_manual_grades"])
            all_me_enrs = [e for t in me_tor["terms"] for e in t["enrollments"]]
            manual_me = [e for e in all_me_enrs if e.get("is_manual")]
            self.assertEqual(len(manual_me), 2)
            self.assertFalse(any(e["editable"] for e in manual_me))
            self.assertTrue(all(not e["survey_gated"] for e in manual_me))

            # PDF & DOCX exports contain source provenance & Source Legend
            pdf_b = student_monitoring_exporter.export_student_tor_pdf(r_edit.get_json()["tor"])
            docx_b = student_monitoring_exporter.export_student_tor_docx(r_edit.get_json()["tor"])
            self.assertTrue(pdf_b.startswith(b"%PDF"))
            with zipfile.ZipFile(io.BytesIO(docx_b)) as zf:
                doc_xml = zf.read("word/document.xml").decode("utf-8", errors="ignore")
            self.assertIn("Manual Entry", doc_xml)
            self.assertIn("Source Legend", doc_xml)

            # Delete both manual entries -> returns student to original baseline Irregular state
            csrf_fac = self._set_session_for(self.adviser_ee)
            r_del1 = self.client.delete(
                f"/api/student-monitoring/students/{sid_a}/manual-grades/{inc_id}",
                headers={"X-CSRF-Token": csrf_fac},
            )
            self.assertEqual(r_del1.status_code, 200)
            r_del2 = self.client.delete(
                f"/api/student-monitoring/students/{sid_a}/manual-grades/{entry_id}",
                headers={"X-CSRF-Token": csrf_fac},
            )
            self.assertEqual(r_del2.status_code, 200)
            self.assertEqual(r_del2.get_json()["tor"]["standing"], "Irregular")
            self.assertEqual(r_del2.get_json()["tor"]["manual_grades_count"], 0)

        # Static asset & JS contract checks (manual grade UI + Semestral Report Refresh/Section 8)
        sm_js = open(os.path.join(BASE_DIR, "static", "student_monitoring.js"), encoding="utf-8").read()
        srr_js = open(os.path.join(BASE_DIR, "static", "semestral_report_ribbon.js"), encoding="utf-8").read()
        st_html = open(os.path.join(BASE_DIR, "templates", "student_dashboard.html"), encoding="utf-8").read()
        for tok in ("open-add-grade", "manual-mode-curriculum", "manual-mode-custom", "save-manual-grade", "edit-manual-grade", "delete-manual-grade", "is-manual-external", "is-class-record"):
            self.assertIn(tok, sm_js)
        for tok in ("Data As Of:", "Refresh Latest Data", "data-srr-refresh", "student_standing_rollup", "_state.lastReport = null", "_ts"):
            self.assertIn(tok, srr_js)
        self.assertIn("sm-src-badge", st_html)
        self.assertNotIn("open-add-grade", st_html)

    # ------------------------------------------------------------------
    # Test 13: Enrollment Adviser Provisioning, Non-Destructive Course
    #          Exclude/Restore, Official OUR Delinquency Rules & 1:1 Notice Export
    # ------------------------------------------------------------------
    def test_13_adviser_provisioning_overrides_official_delinquency_and_notice_parity(self):
        import delinquency_notice_exporter as dne
        from docx import Document

        # 1. User model provisioning & anti-escalation
        standalone = {}
        auth.apply_roles_to_user_dict(standalone, ["enrollment_adviser"], ["BSCE"])
        self.assertEqual(standalone["role"], "enrollment_adviser")
        self.assertTrue(standalone["is_enrollment_adviser"])
        self.assertNotIn("review_committee", standalone["workflow_roles"])
        self.assertTrue(auth.can_access_student_transcript(standalone))

        fac_tagged = {}
        auth.apply_roles_to_user_dict(fac_tagged, ["review_committee"], ["BSEE"], is_enrollment_adviser=True)
        self.assertEqual(fac_tagged["role"], "faculty")
        self.assertTrue(fac_tagged["is_enrollment_adviser"])
        self.assertIn("review_committee", fac_tagged["workflow_roles"])
        self.assertIn("enrollment_adviser", fac_tagged["workflow_roles"])
        self.assertTrue(auth.can_access_student_transcript(fac_tagged))
        self.assertFalse(auth.can_access_student_transcript(self.faculty_a))
        self.assertFalse(auth.can_access_student_transcript(self.student_u))
        self.assertFalse(auth.can_access_student_transcript(self.qa_only))

        # Program Head can toggle enrollment_adviser inside own program via API, blocked on escalation/cross-program
        users_copy = copy.deepcopy(self._users_map)
        users_copy["faculty_ce"] = {
            "username": "faculty_ce",
            "password_hash": generate_password_hash("pw123456"),
            "full_name": "Engr. CE Faculty",
            "role": "faculty",
            "workflow_roles": ["review_committee"],
            "program_codes": ["BSCE"],
            "is_enrollment_adviser": False,
        }
        with patch.object(auth, "_load_users", return_value=users_copy), \
             patch.object(auth, "_save_users", lambda u: users_copy.update(u)), \
             patch.object(auth.session_tracker, "is_session_revoked", return_value=False):
            csrf_ph = self._set_session_for(self.prog_head_ee)
            # Allowed: toggle adviser tag on BSEE faculty
            r_ok = self.client.post(
                "/api/admin/users/faculty_b/update-role",
                json={"roles": ["review_committee", "enrollment_adviser"], "program_codes": ["BSEE"], "is_enrollment_adviser": True},
                headers={"X-CSRF-Token": csrf_ph},
            )
            self.assertEqual(r_ok.status_code, 200)
            self.assertTrue(r_ok.get_json()["user"]["is_enrollment_adviser"])
            # Blocked: escalate to dean
            r_esc = self.client.post(
                "/api/admin/users/faculty_b/update-role",
                json={"roles": ["review_committee", "dean"], "program_codes": ["BSEE"]},
                headers={"X-CSRF-Token": csrf_ph},
            )
            self.assertEqual(r_esc.status_code, 403)
            # Blocked: modify BSCE faculty
            r_xprog = self.client.post(
                "/api/admin/users/faculty_ce/update-role",
                json={"roles": ["review_committee", "enrollment_adviser"], "program_codes": ["BSCE"], "is_enrollment_adviser": True},
                headers={"X-CSRF-Token": csrf_ph},
            )
            self.assertEqual(r_xprog.status_code, 403)
            # Blocked: self-assign via signature endpoint ignores role/tag keys
            csrf_fac = self._set_session_for(self.faculty_a)
            self.client.post(
                "/api/user/signature",
                json={"signature_data": "data:image/png;base64,AAA", "is_enrollment_adviser": True, "role": "admin"},
                headers={"X-CSRF-Token": csrf_fac},
            )
            self.assertFalse(users_copy["faculty_a"].get("is_enrollment_adviser", False))
            self.assertEqual(users_copy["faculty_a"]["role"], "faculty")

        # 2. Non-destructive Class Record exclude/restore + Official OUR Delinquency + 1:1 Notice Export
        sid_good = "2025-10001"
        sid_warn = "2025-10002"
        sid_prob = "2025-10003"
        sid_dism = "2025-10004"

        def _mk(sid, score):
            return _make_student_entry(sid, "Test", sid[-4:], "BSEE 2A", raw_mid=score, raw_fin=score)

        courses = [
            _make_course_doc("n_c1", "EE 211", "Circuits 1", "2025-2026", "1st Semester", [_mk(sid_good, 85), _mk(sid_warn, 20), _mk(sid_prob, 20), _mk(sid_dism, 15)], program_code="BSEE", units=3.0),
            _make_course_doc("n_c2", "EE 212", "Electronics 1", "2025-2026", "1st Semester", [_mk(sid_good, 85), _mk(sid_warn, 85), _mk(sid_prob, 20), _mk(sid_dism, 15)], program_code="BSEE", units=3.0),
            _make_course_doc("n_c3", "Math 111", "Calculus 1", "2025-2026", "1st Semester", [_mk(sid_good, 85), _mk(sid_warn, 85), _mk(sid_prob, 20), _mk(sid_dism, 15)], program_code="BSEE", units=3.0),
        ]
        # 2nd consecutive term with 3 failed subjects -> Dismissed from the Academic Unit for sid_dism
        courses += [
            _make_course_doc("n_c4", "EE 221", "Circuits 2", "2025-2026", "2nd Semester", [_mk(sid_dism, 15)], program_code="BSEE", units=3.0),
            _make_course_doc("n_c5", "EE 222", "Electronics 2", "2025-2026", "2nd Semester", [_mk(sid_dism, 15)], program_code="BSEE", units=3.0),
            _make_course_doc("n_c6", "Math 121", "Calculus 2", "2025-2026", "2nd Semester", [_mk(sid_dism, 15)], program_code="BSEE", units=3.0),
        ]
        students = {s: _make_profile(s, f"Student {s[-4:]}", "BSEE 2A") for s in (sid_good, sid_warn, sid_prob, sid_dism)}

        with patch.object(auth, "_load_users", return_value=self._users_map), \
             patch.object(auth.session_tracker, "is_session_revoked", return_value=False), \
             patch.object(student_monitoring_engine, "_load_all_courses_readonly", return_value=courses), \
             patch.object(student_monitoring_engine, "_load_all_students_readonly", return_value=students):

            csrf_adv = self._set_session_for(self.adviser_ee)

            # Good Standing -> notice export rejected (400)
            r_good_tor = self.client.get(f"/api/student-monitoring/students/{sid_good}/tor").get_json()
            self.assertEqual(r_good_tor["delinquency_tier"], "Good Standing")
            self.assertFalse(r_good_tor["is_delinquent"])
            self.assertEqual(
                self.client.post(
                    f"/api/student-monitoring/students/{sid_good}/delinquency-notices/export",
                    json={"format": "docx"},
                    headers={"X-CSRF-Token": csrf_adv},
                ).status_code,
                400,
            )

            # Warning (33.3% failed) -> exclude failed EE 211 non-destructively -> becomes Good Standing & Regular!
            r_warn_before = self.client.get(f"/api/student-monitoring/students/{sid_warn}/tor").get_json()
            self.assertEqual(r_warn_before["delinquency_tier"], "Warning")
            self.assertIn("warning_25_50", r_warn_before["delinquency_sub_bases"])
            self.assertTrue(r_warn_before["is_delinquent"])

            r_excl = self.client.post(
                f"/api/student-monitoring/students/{sid_warn}/transcript-overrides",
                json={"course_id": "n_c1", "course_code": "EE 211", "course_title": "Circuits 1", "units": 3.0, "academic_year": "2025-2026", "semester": "1st Semester", "transmuted_grade": "5.00", "reason": "Erroneous enrollment"},
                headers={"X-CSRF-Token": csrf_adv},
            )
            self.assertEqual(r_excl.status_code, 201)
            ov_id = r_excl.get_json()["override"]["override_id"]
            tor_excl = r_excl.get_json()["tor"]
            self.assertEqual(tor_excl["delinquency_tier"], "Good Standing")
            self.assertEqual(tor_excl["standing"], "Regular")
            self.assertEqual(tor_excl["removed_courses_count"], 1)
            # Underlying live Class Record list was NOT mutated!
            self.assertEqual(len(courses[0]["blueprint"]["students"]), 4)

            # Restore excluded course -> reverts cleanly back to Warning
            r_rest = self.client.delete(
                f"/api/student-monitoring/students/{sid_warn}/transcript-overrides/{ov_id}",
                headers={"X-CSRF-Token": csrf_adv},
            )
            self.assertEqual(r_rest.status_code, 200)
            self.assertEqual(r_rest.get_json()["tor"]["delinquency_tier"], "Warning")
            self.assertEqual(r_rest.get_json()["tor"]["removed_courses_count"], 0)

            # Dismissed from the Academic Unit (100% failed & 3 subjects for 2 consecutive semesters)
            r_dism_prev = self.client.get(f"/api/student-monitoring/students/{sid_dism}/delinquency-notices")
            self.assertEqual(r_dism_prev.status_code, 200)
            prev_json = r_dism_prev.get_json()
            self.assertTrue(prev_json["is_delinquent"])
            self.assertEqual(prev_json["preview_fields"]["delinquency_status"], "Dismissed from the Academic Unit")
            self.assertIn("dismissed_100_pct", prev_json["preview_fields"]["delinquency_sub_bases"])
            self.assertIn("dismissed_3_subjects_2_consec", prev_json["preview_fields"]["delinquency_sub_bases"])

            # Export 1:1 DOCX & PDF notice (temp bytes in memory — zero disk pollution)
            r_docx = self.client.post(
                f"/api/student-monitoring/students/{sid_dism}/delinquency-notices/export",
                json={"format": "docx", "guardian_name": "Parent Name", "advising_remarks": "Report to UGTO."},
                headers={"X-CSRF-Token": csrf_adv},
            )
            self.assertEqual(r_docx.status_code, 200)
            self.assertTrue(r_docx.headers.get("X-Notice-Id"))
            self.assertTrue(r_docx.headers.get("X-Reference-No"))
            self.assertTrue(r_docx.data.startswith(b"PK"))

            # Diff generated DOCX against official template
            orig_path = dne.resolve_template_path()
            with zipfile.ZipFile(orig_path) as z_orig, zipfile.ZipFile(io.BytesIO(r_docx.data)) as z_gen:
                self.assertEqual(z_orig.read("word/header1.xml"), z_gen.read("word/header1.xml"))
                self.assertEqual(z_orig.read("word/footer1.xml"), z_gen.read("word/footer1.xml"))
                self.assertIn("word/media/nsd_checked_lg.png", z_gen.namelist())
                self.assertIn("word/media/nsd_checked_sm.png", z_gen.namelist())
                self.assertEqual(z_orig.read("word/media/image1.png"), z_gen.read("word/media/image1.png"))
            gen_doc = Document(io.BytesIO(r_docx.data))
            full_txt = "\n".join(p.text for p in gen_doc.paragraphs)
            self.assertIn(sid_dism, full_txt)
            self.assertIn("Electrical Engineering", full_txt)
            self.assertIn("DR. COLLEGE DEAN", full_txt.upper())
            self.assertIn("Parent Name", full_txt)

            # PDF export works & logs 2nd immutable issuance
            r_pdf = self.client.post(
                f"/api/student-monitoring/students/{sid_dism}/delinquency-notices/export",
                json={"format": "pdf"},
                headers={"X-CSRF-Token": csrf_adv},
            )
            self.assertEqual(r_pdf.status_code, 200)
            self.assertTrue(r_pdf.data.startswith(b"%PDF-"))

            # Immutable issuance history recorded on TOR
            r_after_hist = self.client.get(f"/api/student-monitoring/students/{sid_dism}/tor").get_json()
            self.assertEqual(r_after_hist["delinquency_notices_count"], 2)


if __name__ == "__main__":
    unittest.main()
