"""
Isolated, non-destructive test suite verifying all 5 upgrades:
1. Prerequisite-unlock priority scheduling within caps + priority badges
2. Segregated completed & failed courses grouped by exact Year Level & Semester
3. Plan of Study Word (.docx) & PDF (.pdf) export endpoints & valid documents
4. Curriculum Guide AI Google Gemini reuse & graceful deterministic fallback
5. Mobile-only PWA install pop-up with desktop suppression & localStorage cooldown
6. Figma v2.1.0 dark tokens, dark elevation & print isolation, split layout & JS contracts

Strictly isolated: USE_FIREBASE=false, tempfile.TemporaryDirectory(), ZERO touches
to live data/ or Firestore.
"""

import copy
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ["USE_FIREBASE"] = "false"

import docx
import pypdf
import requests

import config
import curriculum_advisor
import curriculum_flowchart
import plan_of_study_engine
import plan_of_study_exporter


ROOT_DIR = Path(__file__).resolve().parent.parent
FIGMA_TOKENS_PATH = ROOT_DIR / "figma-design-tokens.json"
DESIGN_TOKENS_CSS = ROOT_DIR / "static" / "usep-design-tokens.css"
THEME_SHELL_CSS = ROOT_DIR / "static" / "theme_and_shell.css"
PWA_REGISTER_JS = ROOT_DIR / "static" / "pwa-register.js"
POS_MANAGER_JS = ROOT_DIR / "static" / "plan_of_study_manager.js"
INDEX_HTML = ROOT_DIR / "templates" / "index.html"
STUDENT_DASHBOARD_HTML = ROOT_DIR / "templates" / "student_dashboard.html"


def _strip_css_comments(css_text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css_text, flags=re.DOTALL)


def _extract_media_blocks(css_text: str, media_query_prefix: str) -> list:
    cleaned = _strip_css_comments(css_text)
    blocks = []
    idx = 0
    while True:
        pos = cleaned.find(media_query_prefix, idx)
        if pos == -1:
            break
        brace_start = cleaned.find("{", pos)
        if brace_start == -1:
            break
        depth = 0
        end = brace_start
        for i in range(brace_start, len(cleaned)):
            ch = cleaned[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        blocks.append(cleaned[brace_start + 1 : end])
        idx = end + 1
    return blocks


def _codes_in_term_keys(graph: dict, term_keys: list) -> list:
    target = set(term_keys)
    codes = []
    for t in graph.get("terms", []) or []:
        if t.get("key") in target:
            for c in t.get("courses", []) or []:
                codes.append(c["code"])
    return codes


def _extract_docx_text(docx_path: Path) -> str:
    doc = docx.Document(str(docx_path))
    parts = [p.text for p in doc.paragraphs if p.text]
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                if cell.text:
                    parts.append(cell.text)
    return "\n".join(parts)


def _extract_pdf_text(pdf_path: Path) -> str:
    reader = pypdf.PdfReader(str(pdf_path))
    if not reader.pages:
        return ""
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def _extract_inline_scripts(html_text: str) -> list:
    scripts = []
    for m in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html_text, flags=re.IGNORECASE | re.DOTALL):
        attrs = m.group(1) or ""
        body = m.group(2) or ""
        if re.search(r"\bsrc\s*=", attrs, flags=re.IGNORECASE):
            continue
        type_m = re.search(r'\btype\s*=\s*["\']([^"\']+)["\']', attrs, flags=re.IGNORECASE)
        if type_m:
            stype = type_m.group(1).strip().lower()
            if stype not in ("text/javascript", "application/javascript", "module", ""):
                continue
        if body.strip():
            scripts.append(body)
    return scripts


class TestPosPriorityExportAndUx(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tmp_path = Path(self.tmpdir.name)
        self.tmp_data = str(self.tmp_path / "data")
        self.tmp_exports = str(self.tmp_path / "exports")
        self.tmp_courses = str(self.tmp_path / "data" / "courses")
        self.tmp_db = str(self.tmp_path / "data" / "test_store.db")
        self.tmp_users = str(self.tmp_path / "data" / "users.json")
        self.tmp_deleted_users = str(self.tmp_path / "data" / "deleted_users.json")
        self.tmp_students = str(self.tmp_path / "data" / "students.json")
        self.tmp_secret_key = str(self.tmp_path / "data" / ".secret_key")
        self.tmp_notif_log = str(self.tmp_path / "data" / "notifications.jsonl")
        os.makedirs(self.tmp_courses, exist_ok=True)
        os.makedirs(self.tmp_exports, exist_ok=True)
        Path(self.tmp_users).write_text("{}", encoding="utf-8")
        Path(self.tmp_students).write_text("{}", encoding="utf-8")

        self.orig_use_fb = config.USE_FIREBASE
        config.USE_FIREBASE = False

        # Set isolated paths/env before importing db_persistence / app so startup hooks never touch live data/.
        self.patchers = [
            patch.dict(
                os.environ,
                {"USE_FIREBASE": "false", "DATA_DIR": self.tmp_data},
                clear=False,
            )
        ]
        self.patchers[0].start()

        import academic_db
        import auth
        import courses_store
        import db_persistence
        import firebase_persistence
        import notification_service
        import student_store

        self.firebase_persistence = firebase_persistence
        firebase_persistence.set_firestore_client_for_tests(None)
        firebase_persistence.invalidate_all_caches()

        for p in (
            patch.object(config, "USE_FIREBASE", False),
            patch.object(config, "DATA_DIR", self.tmp_data),
            patch.object(config, "DATABASE_PATH", self.tmp_db),
            patch.object(config, "STUDENTS_JSON_PATH", self.tmp_students),
            patch.object(config, "COURSES_DIR", self.tmp_courses),
            patch.object(config, "USERS_JSON_PATH", self.tmp_users),
            patch.object(academic_db, "DATA_DIR", self.tmp_data),
            patch.object(academic_db, "DB_PATH", self.tmp_db),
            patch.object(db_persistence, "DATA_DIR", self.tmp_data),
            patch.object(db_persistence, "DB_PATH", self.tmp_db),
            patch.object(db_persistence, "USERS_JSON_PATH", self.tmp_users),
            patch.object(db_persistence, "STUDENTS_JSON_PATH", self.tmp_students),
            patch.object(db_persistence, "COURSES_BASE_DIR", self.tmp_courses),
            patch.object(student_store, "DATA_DIR", self.tmp_data),
            patch.object(student_store, "STUDENTS_FILE", self.tmp_students),
            patch.object(student_store, "COURSES_BASE_DIR", self.tmp_courses),
            patch.object(courses_store, "DATA_DIR", self.tmp_data),
            patch.object(courses_store, "COURSES_BASE_DIR", self.tmp_courses),
            patch.object(auth, "DATA_DIR", self.tmp_data),
            patch.object(auth, "USERS_FILE", self.tmp_users),
            patch.object(auth, "DELETED_USERS_FILE", self.tmp_deleted_users),
            patch.object(auth, "SECRET_KEY_FILE", self.tmp_secret_key),
            patch.object(notification_service, "DATA_DIR", self.tmp_data),
            patch.object(notification_service, "NOTIFICATIONS_LOG_FILE", self.tmp_notif_log),
        ):
            p.start()
            self.patchers.append(p)

        import app as flask_app
        exp_patch = patch.object(flask_app, "EXPORTS_DIR", self.tmp_exports)
        exp_patch.start()
        self.patchers.append(exp_patch)

        self.flask_app = flask_app
        self.app = flask_app.app
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

        self.mock_user = {
            "username": "student_adviser_test",
            "full_name": "Engr. Test Adviser",
            "email": "adviser.test@usep.edu.ph",
            "role": "faculty",
            "workflow_roles": ["faculty"],
            "college": "College of Engineering",
            "program_codes": ["EE"],
            "is_staff": False,
            "must_change_password": False,
            "can_access_faculty_tools": True,
        }

    def tearDown(self):
        config.USE_FIREBASE = self.orig_use_fb
        self.firebase_persistence.set_firestore_client_for_tests(None)
        self.firebase_persistence.invalidate_all_caches()
        for p in reversed(self.patchers):
            p.stop()
        self.tmpdir.cleanup()

    def _auth_ctx(self, user=None):
        active_user = user if user is not None else self.mock_user
        stack = ExitStack()
        stack.enter_context(patch("app.current_user", return_value=active_user))
        stack.enter_context(patch("auth.current_user", return_value=active_user))
        stack.enter_context(patch("auth.is_session_idle_expired", return_value=False))
        stack.enter_context(patch("auth._is_csrf_valid", return_value=True))
        return stack

    # ------------------------------------------------------------------
    # 1. Prerequisite-Unlock Priority Scheduling & Priority Badges
    # ------------------------------------------------------------------
    def test_01_pos_prioritizes_high_impact_prerequisite_unlocks_within_caps(self):
        """
        Competes eligible BSEE courses (including deferred 0-unlock Year 1 courses
        vs high-unlock Year 2 bottleneck courses) under a constrained regular-semester
        unit cap and verifies higher unlock impact is scheduled strictly first while
        all 5 rule_verification rules pass.
        """
        graph = curriculum_flowchart.build_curriculum_graph("BSEE")
        y1_all = _codes_in_term_keys(graph, ["Y1S1", "Y1S2", "Y1Mid"])
        # Defer 5 zero-unlock Year 1 courses so 38.0u of eligible courses compete
        # for the constrained Term 1 regular cap (~25.0u).
        deferred_zero_unlock = {"GE 112", "GE 215", "GE 216", "BES 103", "GE 113"}
        completed_courses = [c for c in y1_all if c not in deferred_zero_unlock]

        plan = plan_of_study_engine.generate_plan_of_study(
            program_code="BSEE",
            completed_courses=completed_courses,
            failed_courses=[],
            starting_year=2,
            starting_semester="1st Semester",
            elapsed_years=1.0,
            allow_midyear=True,
            allow_off_cycle_petition=True,
            include_ai_summary=False,
        )

        self.assertTrue(plan.get("success"))
        terms = plan.get("terms") or []
        self.assertGreaterEqual(len(terms), 2, "Expected multiple scheduled terms under unit cap.")

        term1 = terms[0]
        term1_courses = term1.get("courses") or []
        term1_codes = [c["code"] for c in term1_courses]

        # Regular cap must actually constrain Term 1 (total eligible is 38.0u > cap).
        self.assertLessEqual(
            term1["total_units"],
            term1["regular_cap_units"] + 1e-6,
            "Term 1 exceeded its dynamic regular semester unit cap.",
        )
        self.assertLess(
            term1["total_units"],
            38.0,
            "Expected Term 1 cap to force competition among eligible courses.",
        )

        # Verify all 5 rule_verification entries pass.
        rules = plan.get("rule_verification") or []
        self.assertEqual(len(rules), 5, "Expected exactly 5 rule_verification checks.")
        for rule in rules:
            self.assertTrue(
                rule.get("passed"),
                f"Rule {rule.get('id')} failed unexpectedly: {rule.get('detail')}",
            )

        # Build scheduled term index lookup across roadmap.
        scheduled_term_idx = {}
        scheduled_entry = {}
        for t in terms:
            for c in t.get("courses") or []:
                scheduled_term_idx[c["code"]] = t["term_index"]
                scheduled_entry[c["code"]] = c

        # All scheduled courses must expose DAG priority metadata + badge formatting.
        for code, entry in scheduled_entry.items():
            for field in (
                "unlocks_count",
                "remaining_unlocks_count",
                "direct_dependents_count",
                "critical_chain_depth",
                "priority_badge",
            ):
                self.assertIn(field, entry, f"Missing '{field}' on scheduled course {code}.")
            expected_direct = len(graph["postreq_map"].get(code, []))
            self.assertEqual(
                entry["direct_dependents_count"],
                expected_direct,
                f"direct_dependents_count mismatch for {code}.",
            )
            unlocks = entry["unlocks_count"]
            if unlocks > 0:
                expected_badge = f"Unlocks {unlocks} course" if unlocks == 1 else f"Unlocks {unlocks} courses"
                self.assertEqual(
                    entry["priority_badge"],
                    expected_badge,
                    f"Unexpected priority_badge for {code}: {entry['priority_badge']!r}",
                )
            else:
                self.assertEqual(entry["priority_badge"], "")

        # High-impact bottlenecks must be scheduled in Term 1 with priority badges.
        for bottleneck in ("EE 211", "EE 211L", "Math 211"):
            self.assertIn(bottleneck, term1_codes, f"Bottleneck {bottleneck} should be prioritized into Term 1.")
            self.assertGreater(scheduled_entry[bottleneck]["unlocks_count"], 10)
            self.assertRegex(
                scheduled_entry[bottleneck]["priority_badge"],
                r"^Unlocks \d+ courses?$",
            )

        # At least one 0-unlock competing course must be deferred strictly after Term 1.
        competing_zero_unlock = set(deferred_zero_unlock) | {"AEE 213", "BES 108", "BES 113", "GE 217"}
        deferred_out_of_t1 = [
            code for code in competing_zero_unlock if scheduled_term_idx.get(code, 99) > 1
        ]
        self.assertTrue(
            len(deferred_out_of_t1) >= 1,
            "Expected at least one 0-unlock competing course to be deferred past Term 1.",
        )

        # Within Term 1, verify bottleneck courses (>0 unlocks) appear strictly ahead of
        # 0-unlock courses (ignoring same-bundle lab companion order check via min position).
        t1_zero_indices = [
            idx for idx, c in enumerate(term1_courses) if c["unlocks_count"] == 0
        ]
        t1_high_indices = [
            idx for idx, c in enumerate(term1_courses) if c["unlocks_count"] > 0
        ]
        if t1_zero_indices and t1_high_indices:
            self.assertLess(
                max(t1_high_indices),
                min(t1_zero_indices),
                "Expected high-unlock courses in Term 1 to be ordered strictly ahead of 0-unlock courses.",
            )

    # ------------------------------------------------------------------
    # 2. Segregated Completed & Failed Courses by Year Level & Semester
    # ------------------------------------------------------------------
    def test_02_pos_segregates_completed_and_failed_by_year_and_semester(self):
        """
        Verifies generate_plan_of_study() returns structured completed_by_term,
        failed_by_term, and course_status_by_term grouped by exact Year Level &
        Semester with accurate counts, and get_plan_of_study_options() exposes
        matching term metadata & unlock priority fields.
        """
        graph = curriculum_flowchart.build_curriculum_graph("BSEE")
        y1s1_codes = _codes_in_term_keys(graph, ["Y1S1"])
        y1s2_codes = _codes_in_term_keys(graph, ["Y1S2"])

        failed_y1s1 = "Math 111"
        failed_y1s2 = "NSTP 122"
        completed_y1s1 = [c for c in y1s1_codes if c != failed_y1s1]
        completed_y1s2 = ["BES 103", "GE 113"]
        completed_all = completed_y1s1 + completed_y1s2
        failed_all = [failed_y1s1, failed_y1s2]

        plan = plan_of_study_engine.generate_plan_of_study(
            program_code="BSEE",
            completed_courses=completed_all,
            failed_courses=failed_all,
            starting_year=2,
            starting_semester="1st Semester",
            elapsed_years=1.0,
            include_ai_summary=False,
        )

        self.assertTrue(plan.get("success"))
        for key in ("completed_by_term", "failed_by_term", "course_status_by_term"):
            self.assertIn(key, plan, f"Missing '{key}' in generate_plan_of_study output.")
            self.assertIsInstance(plan[key], list)

        required_group_keys = {
            "key",
            "label",
            "year_num",
            "semester",
            "courses",
            "completed_count",
            "failed_count",
            "remaining_count",
            "total_count",
        }

        for list_name in ("completed_by_term", "failed_by_term", "course_status_by_term"):
            for grp in plan[list_name]:
                missing = required_group_keys - set(grp.keys())
                self.assertFalse(missing, f"Group in {list_name} missing keys: {missing}")
                self.assertEqual(
                    grp["completed_count"] + grp["failed_count"] + grp["remaining_count"],
                    grp["total_count"],
                    f"Count mismatch in {list_name} group {grp['key']}.",
                )

        comp_map = {g["key"]: g for g in plan["completed_by_term"]}
        fail_map = {g["key"]: g for g in plan["failed_by_term"]}
        status_map = {g["key"]: g for g in plan["course_status_by_term"]}

        # Exact Y1S1 segregation checks
        self.assertIn("Y1S1", comp_map)
        self.assertEqual(comp_map["Y1S1"]["year_num"], 1)
        self.assertEqual(comp_map["Y1S1"]["semester"], "1st Semester")
        self.assertEqual(
            {c["code"] for c in comp_map["Y1S1"]["courses"]},
            set(completed_y1s1),
        )
        self.assertEqual(comp_map["Y1S1"]["completed_count"], len(completed_y1s1))
        self.assertEqual(comp_map["Y1S1"]["failed_count"], 1)
        self.assertEqual(comp_map["Y1S1"]["remaining_count"], 0)
        self.assertEqual(comp_map["Y1S1"]["total_count"], len(y1s1_codes))

        self.assertIn("Y1S1", fail_map)
        self.assertEqual({c["code"] for c in fail_map["Y1S1"]["courses"]}, {failed_y1s1})

        # Exact Y1S2 segregation checks
        self.assertIn("Y1S2", comp_map)
        self.assertEqual({c["code"] for c in comp_map["Y1S2"]["courses"]}, set(completed_y1s2))
        self.assertIn("Y1S2", fail_map)
        self.assertEqual({c["code"] for c in fail_map["Y1S2"]["courses"]}, {failed_y1s2})

        expected_y1s2_remaining = len(y1s2_codes) - len(completed_y1s2) - 1
        self.assertEqual(status_map["Y1S2"]["completed_count"], len(completed_y1s2))
        self.assertEqual(status_map["Y1S2"]["failed_count"], 1)
        self.assertEqual(status_map["Y1S2"]["remaining_count"], expected_y1s2_remaining)
        self.assertEqual(status_map["Y1S2"]["total_count"], len(y1s2_codes))

        # Global totals across course_status_by_term must match canonical lists.
        self.assertEqual(
            sum(g["completed_count"] for g in plan["course_status_by_term"]),
            len(plan["completed_courses_canonical"]),
        )
        self.assertEqual(
            sum(g["failed_count"] for g in plan["course_status_by_term"]),
            len(plan["failed_courses_canonical"]),
        )
        self.assertEqual(
            sum(g["total_count"] for g in plan["course_status_by_term"]),
            len(graph["courses_by_code"]),
        )

        # Verify get_plan_of_study_options returns grouped terms + priority metrics.
        opts = plan_of_study_engine.get_plan_of_study_options("BSEE")
        self.assertTrue(opts.get("success"))
        self.assertGreaterEqual(len(opts.get("terms") or []), 10)
        opts_courses = opts.get("courses") or []
        self.assertEqual(len(opts_courses), len(graph["courses_by_code"]))

        for c in opts_courses:
            for field in (
                "year_num",
                "semester",
                "term_key",
                "term_label",
                "unlocks_count",
                "direct_dependents_count",
                "critical_chain_depth",
                "priority_badge",
            ):
                self.assertIn(field, c, f"Options course {c.get('code')} missing '{field}'.")

        opts_by_code = {c["code"]: c for c in opts_courses}
        self.assertGreater(opts_by_code["EE 211"]["unlocks_count"], 20)
        self.assertRegex(opts_by_code["EE 211"]["priority_badge"], r"^Unlocks \d+ courses?$")

        # ------------------------------------------------------------------
        # 2b. Constants, chronological group_courses_by_term & Unassigned fallback
        # ------------------------------------------------------------------
        self.assertEqual(plan_of_study_engine.UNASSIGNED_TERM_KEY, "UNASSIGNED")
        self.assertEqual(plan_of_study_engine.UNASSIGNED_TERM_LABEL, "Unassigned / Other")
        self.assertTrue(callable(plan_of_study_engine.group_courses_by_term))

        shuffled_courses = [
            {"code": "EE 211", "title": "Circuits 1", "units_numeric": 3.0, "year_num": 2, "semester": "1st Semester"},
            {"code": "LEG 999", "title": "Legacy Elective", "units_numeric": 3.0},
            {"code": "PE 131", "title": "Midyear PE", "units_numeric": 2.0, "year_num": 1, "semester": "Midyear Term"},
            {"code": "Math 121", "title": "Calculus 2", "units_numeric": 3.0, "year_num": 1, "semester": "2nd Semester"},
            {"code": "CUST 888", "title": "Custom Course", "units_numeric": 3.0, "year_num": 0, "semester": ""},
            {"code": "Math 111", "title": "Calculus 1", "units_numeric": 3.0, "year_num": 1, "semester": "1st Semester"},
        ]
        grouped = plan_of_study_engine.group_courses_by_term(shuffled_courses)
        self.assertEqual(
            [(g["year_num"], g["semester"]) for g in grouped],
            [
                (1, "1st Semester"),
                (1, "2nd Semester"),
                (1, "Midyear Term"),
                (2, "1st Semester"),
                (99, "Other"),
            ],
            "group_courses_by_term must sort strictly chronologically with Unassigned / Other last.",
        )
        self.assertEqual(grouped[-1]["key"], "UNASSIGNED")
        self.assertEqual(grouped[-1]["label"], "Unassigned / Other")
        self.assertEqual(
            {c["code"] for c in grouped[-1]["courses"]},
            {"LEG 999", "CUST 888"},
            "Missing/invalid-term courses must route to Unassigned / Other instead of being dropped.",
        )
        self.assertEqual(
            sum(len(g["courses"]) for g in grouped),
            len(shuffled_courses),
            "group_courses_by_term must never drop courses.",
        )

        # ------------------------------------------------------------------
        # 2c. _build_course_status_groups chronological sort & Unassigned fallback
        # ------------------------------------------------------------------
        synthetic_graph = {
            "terms": [
                {
                    "key": "Y2S1",
                    "year": "Second Year",
                    "year_num": 2,
                    "semester": "1st Semester",
                    "label": "Year 2 · 1st Semester",
                    "courses": [{"code": "EE 211", "title": "Circuits 1", "units_numeric": 3.0}],
                },
                {
                    "key": "Y1Mid",
                    "year": "First Year",
                    "year_num": 1,
                    "semester": "Midyear Term",
                    "label": "Year 1 · Midyear Term",
                    "courses": [{"code": "PE 131", "title": "Midyear PE", "units_numeric": 2.0}],
                },
                {
                    "key": "Y1S2",
                    "year": "First Year",
                    "year_num": 1,
                    "semester": "2nd Semester",
                    "label": "Year 1 · 2nd Semester",
                    "courses": [{"code": "BES 103", "title": "Engineering Drawing", "units_numeric": 1.0}],
                },
                {
                    "key": "Y1S1",
                    "year": "First Year",
                    "year_num": 1,
                    "semester": "1st Semester",
                    "label": "Year 1 · 1st Semester",
                    "courses": [{"code": "Math 111", "title": "Calculus 1", "units_numeric": 3.0}],
                },
            ],
            "courses_by_code": {
                "Math 111": {"code": "Math 111", "title": "Calculus 1", "units_numeric": 3.0, "year_num": 1, "semester": "1st Semester"},
                "BES 103": {"code": "BES 103", "title": "Engineering Drawing", "units_numeric": 1.0, "year_num": 1, "semester": "2nd Semester"},
                "PE 131": {"code": "PE 131", "title": "Midyear PE", "units_numeric": 2.0, "year_num": 1, "semester": "Midyear Term"},
                "EE 211": {"code": "EE 211", "title": "Circuits 1", "units_numeric": 3.0, "year_num": 2, "semester": "1st Semester"},
                "LEG 101": {"code": "LEG 101", "title": "Legacy Passed", "units_numeric": 3.0},
                "LEG 102": {"code": "LEG 102", "title": "Legacy Failed", "units_numeric": 3.0},
            },
        }
        s_comp, s_fail, s_status = plan_of_study_engine._build_course_status_groups(
            synthetic_graph,
            initially_passed={"Math 111", "BES 103", "PE 131", "EE 211", "LEG 101"},
            failed_set={"LEG 102"},
            full_dag_metrics={},
            remaining_dag_metrics={},
        )
        expected_key_order = ["Y1S1", "Y1S2", "Y1Mid", "Y2S1", "UNASSIGNED"]
        self.assertEqual([g["key"] for g in s_status], expected_key_order)
        self.assertEqual([g["key"] for g in s_comp], expected_key_order)
        self.assertEqual([g["key"] for g in s_fail], ["UNASSIGNED"])
        self.assertEqual(s_status[-1]["label"], "Unassigned / Other")
        self.assertEqual(s_comp[-1]["label"], "Unassigned / Other")
        self.assertEqual(s_fail[0]["label"], "Unassigned / Other")
        self.assertEqual({c["code"] for c in s_comp[-1]["courses"]}, {"LEG 101"})
        self.assertEqual({c["code"] for c in s_fail[0]["courses"]}, {"LEG 102"})
        self.assertEqual(sum(g["total_count"] for g in s_status), len(synthetic_graph["courses_by_code"]))

        # ------------------------------------------------------------------
        # 2d. DOCX & PDF exporters preserve Unassigned / Other & chrono order
        # ------------------------------------------------------------------
        export_plan = copy.deepcopy(plan)
        export_plan["completed_by_term"] = [
            {
                "key": "UNASSIGNED",
                "label": "Unassigned / Other",
                "year_num": 99,
                "semester": "Other",
                "courses": [{"code": "LEG 101", "title": "Legacy Passed", "units": 3.0, "priority_badge": ""}],
                "completed_count": 1,
                "failed_count": 0,
                "remaining_count": 0,
                "total_count": 1,
                "total_units": 3.0,
            },
            {
                "key": "Y2S1",
                "label": "Year 2 · 1st Semester",
                "year_num": 2,
                "semester": "1st Semester",
                "courses": [{"code": "SEG 211", "title": "Y2S1 Marker Course", "units": 3.0, "priority_badge": ""}],
                "completed_count": 1,
                "failed_count": 0,
                "remaining_count": 0,
                "total_count": 1,
                "total_units": 3.0,
            },
            {
                "key": "Y1Mid",
                "label": "Year 1 · Midyear Term",
                "year_num": 1,
                "semester": "Midyear Term",
                "courses": [{"code": "SEG 131", "title": "Y1Mid Marker Course", "units": 2.0, "priority_badge": ""}],
                "completed_count": 1,
                "failed_count": 0,
                "remaining_count": 0,
                "total_count": 1,
                "total_units": 2.0,
            },
            {
                "key": "Y1S2",
                "label": "Year 1 · 2nd Semester",
                "year_num": 1,
                "semester": "2nd Semester",
                "courses": [{"code": "SEG 121", "title": "Y1S2 Marker Course", "units": 1.0, "priority_badge": ""}],
                "completed_count": 1,
                "failed_count": 0,
                "remaining_count": 0,
                "total_count": 1,
                "total_units": 1.0,
            },
            {
                "key": "Y1S1",
                "label": "Year 1 · 1st Semester",
                "year_num": 1,
                "semester": "1st Semester",
                "courses": [{"code": "SEG 111", "title": "Y1S1 Marker Course", "units": 3.0, "priority_badge": ""}],
                "completed_count": 1,
                "failed_count": 0,
                "remaining_count": 0,
                "total_count": 1,
                "total_units": 3.0,
            },
        ]
        export_plan["failed_by_term"] = [
            {
                "key": "UNASSIGNED",
                "label": "Unassigned / Other",
                "year_num": 99,
                "semester": "Other",
                "courses": [{"code": "LEG 102", "title": "Legacy Failed", "units": 3.0, "priority_badge": ""}],
                "completed_count": 0,
                "failed_count": 1,
                "remaining_count": 0,
                "total_count": 1,
                "total_units": 3.0,
            },
        ]
        docx_bytes = plan_of_study_exporter.generate_plan_of_study_docx(export_plan)
        pdf_bytes = plan_of_study_exporter.generate_plan_of_study_pdf(export_plan)
        self.assertTrue(docx_bytes.startswith(b"PK\x03\x04"))
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))

        docx_mem = docx.Document(io.BytesIO(docx_bytes))
        docx_parts = [p.text for p in docx_mem.paragraphs if p.text]
        for tbl in docx_mem.tables:
            for row in tbl.rows:
                for cell in row.cells:
                    if cell.text:
                        docx_parts.append(cell.text)
        docx_exp_text = "\n".join(docx_parts)

        pdf_reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
        pdf_exp_text = "\n".join((pg.extract_text() or "") for pg in pdf_reader.pages)

        for fmt_label, exp_text in (("DOCX", docx_exp_text), ("PDF", pdf_exp_text)):
            self.assertIn("unassigned / other", exp_text.lower(), f"{fmt_label} must preserve 'Unassigned / Other'.")
            self.assertIn("LEG 101", exp_text, f"{fmt_label} missing completed unassigned course LEG 101.")
            self.assertIn("LEG 102", exp_text, f"{fmt_label} missing failed unassigned course LEG 102.")
            ordered_codes = ["SEG 111", "SEG 121", "SEG 131", "SEG 211", "LEG 101"]
            positions = [exp_text.find(code) for code in ordered_codes]
            self.assertTrue(all(p != -1 for p in positions), f"{fmt_label} missing expected course codes: {list(zip(ordered_codes, positions))}")
            self.assertEqual(
                positions,
                sorted(positions),
                f"{fmt_label} completed courses are not ordered chronologically: {list(zip(ordered_codes, positions))}",
            )

        # ------------------------------------------------------------------
        # 2e. Node.js unit check: normalizeOptionsPayload & buildSegregatedTermBuckets
        # ------------------------------------------------------------------
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "Node.js is required for PlanOfStudyManager segregation checks.")
        node_seg_script = r"""
const assert = require('assert');
const mgr = require(process.argv[1]);

assert.strictEqual(mgr.UNASSIGNED_TERM_LABEL, 'Unassigned / Other');
for (const fnName of [
  'semesterOrder',
  'normalizeOptionsPayload',
  'buildSegregatedTermBuckets',
  'clearTermSelections',
  'exportPlanDocx',
  'exportPlanPdf',
  'setMode',
  'toggleTermGroup',
  'expandAllTermGroups',
  'collapseAllTermGroups',
  'setYearFilter',
  'markTermAllCompleted',
  'toggleSummarySegregated',
]) {
  assert.strictEqual(typeof mgr[fnName], 'function', 'Missing function export: ' + fnName);
}

// Chronological semesterOrder invariant
assert.ok(mgr.semesterOrder('1st Semester') < mgr.semesterOrder('2nd Semester'));
assert.ok(mgr.semesterOrder('2nd Semester') < mgr.semesterOrder('Midyear Term'));
assert.ok(mgr.semesterOrder('Midyear Term') < mgr.semesterOrder('Other'));

// normalizeOptionsPayload chronological sort + loose/missing-term routing (zero drops)
const norm = mgr.normalizeOptionsPayload({
  program_code: 'BSEE',
  terms: [
    { key: 'Y2S1', year_num: 2, semester: '1st Semester', label: 'Year 2 · 1st Semester', courses: [{ code: 'EE 211', title: 'Circuits 1', units_numeric: 3 }] },
    { key: 'Y1Mid', year_num: 1, semester: 'Midyear Term', label: 'Year 1 · Midyear Term', courses: [{ code: 'PE 131', title: 'Midyear PE', units_numeric: 2 }] },
    { key: 'Y1S2', year_num: 1, semester: '2nd Semester', label: 'Year 1 · 2nd Semester', courses: [{ code: 'Math 121', title: 'Calc 2', units_numeric: 3 }] },
    { key: 'Y1S1', year_num: 1, semester: '1st Semester', label: 'Year 1 · 1st Semester', courses: [{ code: 'Math 111', title: 'Calc 1', units_numeric: 3 }] },
  ],
  courses: [
    { code: 'LEG 901', title: 'Legacy Missing Term', units_numeric: 3 },
    { code: 'LEG 902', title: 'Invalid Zero Term', units_numeric: 2, year_num: 0, semester: '' },
  ],
}, 'BSEE');

assert.deepStrictEqual(
  norm.terms.map(t => t.key),
  ['Y1S1', 'Y1S2', 'Y1Mid', 'Y2S1', 'UNASSIGNED'],
  'normalizeOptionsPayload must sort chronologically with UNASSIGNED last'
);
const unassignedTerm = norm.terms[norm.terms.length - 1];
assert.strictEqual(unassignedTerm.label, 'Unassigned / Other');
assert.strictEqual(unassignedTerm.year_num, 99);
assert.deepStrictEqual(
  unassignedTerm.courses.map(c => c.code).sort(),
  ['LEG 901', 'LEG 902'],
  'Loose/missing-term courses must route to Unassigned / Other'
);
assert.strictEqual(norm.allCourses.length, 6, 'Zero courses may be dropped by normalizeOptionsPayload');

// buildSegregatedTermBuckets chronological sort + Unassigned preservation
const buckets = mgr.buildSegregatedTermBuckets({
  completed_by_term: [
    { key: 'Y2S1', year_num: 2, semester: '1st Semester', label: 'Year 2 · 1st Semester', courses: [{ code: 'EE 211', title: 'Circuits 1' }] },
    { key: 'Y1Mid', year_num: 1, semester: 'Midyear Term', label: 'Year 1 · Midyear Term', courses: [{ code: 'PE 131', title: 'Midyear PE' }] },
    { key: 'Y1S2', year_num: 1, semester: '2nd Semester', label: 'Year 1 · 2nd Semester', courses: [{ code: 'Math 121', title: 'Calc 2' }] },
    { key: 'Y1S1', year_num: 1, semester: '1st Semester', label: 'Year 1 · 1st Semester', courses: [{ code: 'Math 111', title: 'Calc 1' }] },
    { key: 'UNASSIGNED', year_num: 99, semester: 'Other', label: 'Unassigned / Other', courses: [{ code: 'LEG 901', title: 'Legacy Missing Term' }] },
  ],
  failed_by_term: [
    { key: 'UNASSIGNED', year_num: 99, semester: 'Other', label: 'Unassigned / Other', courses: [{ code: 'LEG 902', title: 'Invalid Zero Term' }] },
  ],
});
assert.deepStrictEqual(
  buckets.map(b => b.key),
  ['Y1S1', 'Y1S2', 'Y1Mid', 'Y2S1', 'UNASSIGNED'],
  'buildSegregatedTermBuckets must sort by (year_num, semesterOrder, key)'
);
const unassignedBucket = buckets[buckets.length - 1];
assert.strictEqual(unassignedBucket.label, 'Unassigned / Other');
assert.deepStrictEqual(unassignedBucket.completed.map(c => c.code), ['LEG 901']);
assert.deepStrictEqual(unassignedBucket.failed.map(c => c.code), ['LEG 902']);

console.log('POS_SEGREGATION_NODE_CHECKS_PASSED');
"""
        seg_proc = subprocess.run(
            [node_bin, "-e", node_seg_script, str(POS_MANAGER_JS)],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        self.assertEqual(
            seg_proc.returncode,
            0,
            f"POS segregation Node unit check failed:\nSTDOUT: {seg_proc.stdout}\nSTDERR: {seg_proc.stderr}",
        )
        self.assertIn("POS_SEGREGATION_NODE_CHECKS_PASSED", seg_proc.stdout)

    # ------------------------------------------------------------------
    # 3. DOCX & PDF Export Endpoints Produce Valid Documents
    # ------------------------------------------------------------------
    def test_03_pos_export_docx_and_pdf_endpoints_produce_valid_documents(self):
        """
        Calls POST /api/curriculum/plan-of-study/export-docx and export-pdf with
        an authenticated mocked user session, saves outputs to TemporaryDirectory,
        parses .docx via python-docx and .pdf via pypdf, and validates headers,
        Cache-Control, and full institutional/roadmap/checklist content.
        """
        graph = curriculum_flowchart.build_curriculum_graph("BSEE")
        completed_y1 = _codes_in_term_keys(graph, ["Y1S1", "Y1S2", "Y1Mid"])
        plan = plan_of_study_engine.generate_plan_of_study(
            program_code="BSEE",
            completed_courses=completed_y1,
            failed_courses=["EE 211"],
            starting_year=2,
            starting_semester="1st Semester",
            elapsed_years=1.0,
            include_ai_summary=False,
        )

        with self._auth_ctx():
            # DOCX Export
            docx_resp = self.client.post(
                "/api/curriculum/plan-of-study/export-docx",
                json={"plan": plan},
            )
            self.assertEqual(docx_resp.status_code, 200, f"DOCX export returned {docx_resp.status_code}")
            self.assertIn(
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                docx_resp.headers.get("Content-Type", ""),
            )
            cc_docx = docx_resp.headers.get("Cache-Control", "").lower()
            self.assertIn("private", cc_docx)
            self.assertIn("no-store", cc_docx)
            self.assertIn("attachment", docx_resp.headers.get("Content-Disposition", "").lower())
            self.assertIn(".docx", docx_resp.headers.get("Content-Disposition", "").lower())

            docx_path = self.tmp_path / "pos_export.docx"
            docx_bytes = docx_resp.get_data()
            docx_resp.close()
            self.assertTrue(docx_bytes.startswith(b"PK\x03\x04"), "DOCX bytes must be a valid ZIP/OOXML package.")
            docx_path.write_bytes(docx_bytes)

            # PDF Export
            pdf_resp = self.client.post(
                "/api/curriculum/plan-of-study/export-pdf",
                json={"plan": plan},
            )
            self.assertEqual(pdf_resp.status_code, 200, f"PDF export returned {pdf_resp.status_code}")
            self.assertIn("application/pdf", pdf_resp.headers.get("Content-Type", ""))
            cc_pdf = pdf_resp.headers.get("Cache-Control", "").lower()
            self.assertIn("private", cc_pdf)
            self.assertIn("no-store", cc_pdf)
            self.assertIn("attachment", pdf_resp.headers.get("Content-Disposition", "").lower())
            self.assertIn(".pdf", pdf_resp.headers.get("Content-Disposition", "").lower())

            pdf_path = self.tmp_path / "pos_export.pdf"
            pdf_bytes = pdf_resp.get_data()
            pdf_resp.close()
            self.assertTrue(pdf_bytes.startswith(b"%PDF-"), "PDF bytes must start with %PDF- magic header.")
            pdf_path.write_bytes(pdf_bytes)

            # Verify regeneration path when only solver parameters are provided.
            regen_resp = self.client.post(
                "/api/curriculum/plan-of-study/export-pdf",
                json={
                    "program_code": "BSEE",
                    "completed_courses": completed_y1,
                    "failed_courses": ["EE 211"],
                    "starting_year": 2,
                    "starting_semester": "1st Semester",
                    "include_ai_summary": False,
                },
            )
            self.assertEqual(regen_resp.status_code, 200)
            self.assertTrue(regen_resp.get_data().startswith(b"%PDF-"))
            regen_resp.close()

        docx_text = _extract_docx_text(docx_path)
        pdf_text = _extract_pdf_text(pdf_path)

        for fmt_label, text in (("DOCX", docx_text), ("PDF", pdf_text)):
            self.assertTrue(len(text) > 300, f"{fmt_label} extracted text is unexpectedly short.")
            low = text.lower()
            # Institutional header
            self.assertTrue(
                ("usep" in low or "university of southeastern philippines" in low)
                and "college of engineering" in low,
                f"{fmt_label} missing USeP College of Engineering institutional header.",
            )
            # Standing summary
            self.assertIn("standing", low, f"{fmt_label} missing standing summary.")
            self.assertIn("irregular", low, f"{fmt_label} missing Irregular standing status.")
            self.assertIn("units", low, f"{fmt_label} missing earned/remaining units.")
            # Segregated completed & failed sections
            self.assertIn("completed", low, f"{fmt_label} missing Completed section.")
            self.assertIn("failed", low, f"{fmt_label} missing Failed section.")
            self.assertIn("ee 211", low, f"{fmt_label} missing failed course EE 211.")
            # Projected semester roadmap with Unlocks counts
            self.assertIn("unlocks", low, f"{fmt_label} missing Unlocks priority counts.")
            self.assertIn("year 2", low, f"{fmt_label} missing projected Year 2 roadmap term.")
            # 5-Rule Verification Checklist
            self.assertIn("residency", low, f"{fmt_label} missing 6-year residency rule check.")
            self.assertIn("off-semester", low, f"{fmt_label} missing off-semester cap rule check.")
            self.assertIn("overload", low, f"{fmt_label} missing overload rule check.")
            self.assertIn("pass", low, f"{fmt_label} missing PASS verification status.")
            # Advising summary
            self.assertTrue(
                "advising" in low or "adviser" in low or "summary" in low,
                f"{fmt_label} missing advising summary section.",
            )

    # ------------------------------------------------------------------
    # 4. Curriculum Guide AI Reuses Google Gemini & Graceful Fallback
    # ------------------------------------------------------------------
    def test_04_curriculum_guide_ai_reuses_google_gemini_and_graceful_fallback(self):
        """
        Tests query_curriculum_guide_agent() with mocked GEMINI_API_KEY + requests.post
        verifying Gemini 2.5 Flash endpoint usage & deterministic fact preservation,
        plus missing key and timeout fallback behavior.
        """
        query = "What courses can I take next semester if I failed EE 211?"

        # A. Mocked GEMINI_API_KEY + successful requests.post
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": (
                                    "Prioritize retaking EE 211 right away because it is a key "
                                    "prerequisite bottleneck for upper-level circuits and power courses."
                                )
                            }
                        ]
                    }
                }
            ]
        }

        with patch.dict(
            os.environ,
            {"GEMINI_API_KEY": "fake-unit-test-gemini-key", "GEMINI_MODEL": "gemini-2.5-flash"},
            clear=False,
        ):
            with patch("requests.post", return_value=mock_resp) as mock_post:
                res_ai = curriculum_advisor.query_curriculum_guide_agent(
                    query, program_code="BSEE", use_ai=True
                )

        self.assertTrue(mock_post.called, "Expected requests.post to be invoked when GEMINI_API_KEY is set.")
        called_url = mock_post.call_args[0][0] if mock_post.call_args[0] else mock_post.call_args.kwargs.get("url", "")
        self.assertIn(
            "generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
            called_url,
        )
        self.assertTrue(res_ai.get("ai_enhanced"), "Expected ai_enhanced=True on successful Gemini call.")
        self.assertEqual(res_ai.get("ai_model_used"), "gemini-2.5-flash")
        self.assertIn("retaking EE 211", res_ai.get("advice_markdown", ""))

        # Deterministic highlight_action & prerequisite facts must be preserved.
        hl = res_ai.get("highlight_action") or {}
        self.assertTrue(
            "EE 211" in (hl.get("failed") or []) or "EE 211" in (hl.get("retake") or []),
            "Deterministic failed/retake highlight for EE 211 was lost.",
        )
        self.assertTrue(len(hl.get("blocked") or []) > 0, "Expected deterministic blocked downstream courses.")

        # B. Missing GEMINI_API_KEY -> graceful deterministic_fallback
        env_without_key = {k: v for k, v in os.environ.items() if k != "GEMINI_API_KEY"}
        with patch.dict(os.environ, env_without_key, clear=True):
            with patch("requests.post", side_effect=AssertionError("requests.post should not be called without key")):
                res_no_key = curriculum_advisor.query_curriculum_guide_agent(
                    query, program_code="BSEE", use_ai=True
                )

        self.assertFalse(res_no_key.get("ai_enhanced"))
        self.assertEqual(res_no_key.get("ai_model_used"), "deterministic_fallback")
        self.assertTrue(bool((res_no_key.get("ai_fallback_notice") or "").strip()))
        self.assertTrue(len((res_no_key.get("highlight_action") or {}).get("blocked") or []) > 0)

        # C. Timeout -> graceful deterministic_fallback
        with patch.dict(
            os.environ,
            {"GEMINI_API_KEY": "fake-unit-test-gemini-key", "GEMINI_MODEL": "gemini-2.5-flash"},
            clear=False,
        ):
            with patch("requests.post", side_effect=requests.exceptions.Timeout("Simulated timeout")):
                res_timeout = curriculum_advisor.query_curriculum_guide_agent(
                    query, program_code="BSEE", use_ai=True
                )

        self.assertFalse(res_timeout.get("ai_enhanced"))
        self.assertEqual(res_timeout.get("ai_model_used"), "deterministic_fallback")
        self.assertTrue(bool((res_timeout.get("ai_fallback_notice") or "").strip()))
        self.assertTrue(len((res_timeout.get("highlight_action") or {}).get("blocked") or []) > 0)

    # ------------------------------------------------------------------
    # 5. PWA Install Pop-Up Mobile-Only & Desktop Suppressed
    # ------------------------------------------------------------------
    def test_05_pwa_install_popup_mobile_only_and_desktop_suppressed(self):
        """
        Runs static/pwa-register.js under Node with mocked window, document,
        navigator, matchMedia, and localStorage across Desktop Chrome, Android
        Mobile Chrome, iOS Safari, and standalone mode.
        """
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "Node.js is required to execute static/pwa-register.js behavioral checks.")
        self.assertTrue(PWA_REGISTER_JS.is_file(), "Missing static/pwa-register.js")

        node_script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const code = fs.readFileSync(process.argv[1], 'utf8');

function createStorage(initial) {
  const data = Object.assign({}, initial || {});
  return {
    _data: data,
    getItem(k) { return Object.prototype.hasOwnProperty.call(data, k) ? data[k] : null; },
    setItem(k, v) { data[k] = String(v); },
    removeItem(k) { delete data[k]; },
  };
}

function createEnv(cfg) {
  const elementsById = new Map();
  const winListeners = {};
  const ls = cfg.localStorage || createStorage();
  const ss = createStorage();

  function makeEl(tag) {
    const classSet = new Set();
    const el = {
      tagName: String(tag || 'DIV').toUpperCase(),
      id: '',
      type: '',
      src: '',
      alt: '',
      className: '',
      dataset: {},
      textContent: '',
      innerHTML: '',
      style: { cssText: '', setProperty() {}, removeProperty() {} },
      attrs: {},
      children: [],
      parentNode: null,
      listeners: {},
      classList: {
        add(...cs) { cs.forEach(c => classSet.add(c)); el.className = Array.from(classSet).join(' '); },
        remove(...cs) { cs.forEach(c => classSet.delete(c)); el.className = Array.from(classSet).join(' '); },
        contains(c) { return classSet.has(c); },
        toggle(c, force) {
          const on = force !== undefined ? Boolean(force) : !classSet.has(c);
          if (on) classSet.add(c); else classSet.delete(c);
          el.className = Array.from(classSet).join(' ');
          return on;
        },
      },
      setAttribute(k, v) {
        this.attrs[k] = String(v);
        if (k === 'id') {
          if (this.id) elementsById.delete(this.id);
          this.id = String(v);
          if (this.parentNode) elementsById.set(this.id, this);
        } else if (k === 'class') {
          this.className = String(v);
          classSet.clear();
          this.className.split(/\s+/).filter(Boolean).forEach(c => classSet.add(c));
        } else if (k === 'type') {
          this.type = String(v);
        }
      },
      getAttribute(k) { return this.attrs[k] || null; },
      addEventListener(evt, fn) {
        (this.listeners[evt] = this.listeners[evt] || []).push(fn);
      },
      removeEventListener() {},
      click() {
        (this.listeners.click || []).forEach(fn => fn({ target: this, preventDefault() {} }));
      },
      remove() {
        if (this.parentNode) this.parentNode.removeChild(this);
      },
      appendChild(child) {
        if (child.parentNode) child.parentNode.removeChild(child);
        child.parentNode = this;
        this.children.push(child);
        if (child.id) elementsById.set(child.id, child);
        return child;
      },
      removeChild(child) {
        const idx = this.children.indexOf(child);
        if (idx >= 0) this.children.splice(idx, 1);
        child.parentNode = null;
        if (child.id) elementsById.delete(child.id);
        return child;
      },
      querySelectorAll(sel) {
        const out = [];
        const walk = (node) => {
          for (const ch of (node.children || [])) {
            if (sel && ch.tagName === sel.toUpperCase()) out.push(ch);
            walk(ch);
          }
        };
        walk(this);
        return out;
      },
    };
    return el;
  }

  const body = makeEl('body');
  const document = {
    readyState: 'complete',
    body,
    documentElement: makeEl('html'),
    head: makeEl('head'),
    createElement: makeEl,
    addEventListener() {},
    removeEventListener() {},
    getElementById(id) {
      if (elementsById.has(id)) return elementsById.get(id);
      const find = (node) => {
        if (node.id === id) return node;
        for (const ch of (node.children || [])) {
          const hit = find(ch);
          if (hit) return hit;
        }
        return null;
      };
      return find(body);
    },
    querySelector(sel) {
      if (sel && sel.startsWith('#')) return this.getElementById(sel.slice(1));
      return null;
    },
  };

  const nav = {
    userAgent: cfg.userAgent || '',
    platform: cfg.platform || '',
    maxTouchPoints: cfg.maxTouchPoints || 0,
    standalone: Boolean(cfg.navStandalone),
    serviceWorker: { register: () => Promise.resolve({}) },
  };
  if (Object.prototype.hasOwnProperty.call(cfg, 'userAgentData')) {
    nav.userAgentData = cfg.userAgentData;
  }

  const matchMedia = (q) => {
    const query = String(q || '').toLowerCase();
    let matches = false;
    if (query.includes('display-mode: standalone')) matches = Boolean(cfg.standalone);
    else if (query.includes('pointer: coarse')) matches = Boolean(cfg.coarsePointer);
    else if (query.includes('pointer: fine')) matches = Boolean(cfg.finePointer);
    else if (query.includes('max-width')) matches = Boolean(cfg.narrowScreen);
    return { matches, media: q, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} };
  };

  const windowObj = {
    navigator: nav,
    document,
    matchMedia,
    localStorage: ls,
    sessionStorage: ss,
    addEventListener(evt, fn) {
      (winListeners[evt] = winListeners[evt] || []).push(fn);
    },
    removeEventListener() {},
    dispatchBeforeInstallPrompt() {
      const ev = {
        defaultPrevented: false,
        preventDefault() { this.defaultPrevented = true; },
        prompt() { return Promise.resolve(); },
        userChoice: Promise.resolve({ outcome: 'accepted' }),
      };
      (winListeners.beforeinstallprompt || []).forEach(fn => fn(ev));
      return ev;
    },
  };
  windowObj.window = windowObj;

  const sandbox = {
    window: windowObj,
    document,
    navigator: nav,
    localStorage: ls,
    sessionStorage: ss,
    matchMedia,
    console,
    Date,
    setTimeout,
    clearTimeout,
    Promise,
  };
  vm.createContext(sandbox);
  vm.runInContext(code, sandbox, { filename: 'pwa-register.js' });

  function collectText(node) {
    if (!node) return '';
    let s = node.textContent || '';
    for (const ch of (node.children || [])) s += ' ' + collectText(ch);
    return s;
  }

  return { windowObj, document, ls, collectText };
}

// 1. Desktop Chrome: calls preventDefault() and NEVER renders banner
const desktop = createEnv({
  userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36',
  platform: 'Win32',
  maxTouchPoints: 0,
  userAgentData: { mobile: false },
  coarsePointer: false,
  finePointer: true,
  narrowScreen: false,
  standalone: false,
});
assert.strictEqual(desktop.windowObj.UsepPwa.isMobileDevice(), false, 'Desktop must return isMobileDevice() === false');
const deskEv = desktop.windowObj.dispatchBeforeInstallPrompt();
assert.strictEqual(deskEv.defaultPrevented, true, 'Desktop must call event.preventDefault()');
assert.strictEqual(desktop.document.getElementById('usep-pwa-install-banner'), null, 'Desktop must NEVER render install banner');

// 2. Android Mobile Chrome: renders Install + Not Now banner
const androidLs = createStorage();
const android = createEnv({
  userAgent: 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36',
  platform: 'Linux armv8l',
  maxTouchPoints: 5,
  userAgentData: { mobile: true },
  coarsePointer: true,
  finePointer: false,
  narrowScreen: true,
  standalone: false,
  localStorage: androidLs,
});
assert.strictEqual(android.windowObj.UsepPwa.isMobileDevice(), true, 'Android mobile must return isMobileDevice() === true');
const andEv = android.windowObj.dispatchBeforeInstallPrompt();
assert.strictEqual(andEv.defaultPrevented, true, 'Android must call event.preventDefault()');
const andBanner = android.document.getElementById('usep-pwa-install-banner');
assert.ok(andBanner, 'Android mobile should render install banner');
const buttons = andBanner.querySelectorAll('button');
const installBtn = buttons.find(b => /install/i.test(b.textContent));
const notNowBtn = buttons.find(b => /not now/i.test(b.textContent));
assert.ok(installBtn, 'Android banner must have Install button');
assert.ok(notNowBtn, 'Android banner must have Not Now button');

// 3. Clicking Not Now writes cooldown to localStorage and suppresses re-show
notNowBtn.click();
assert.strictEqual(android.document.getElementById('usep-pwa-install-banner'), null, 'Not Now must dismiss banner');
const untilRaw = androidLs.getItem('usep_pwa_install_dismissed_until');
assert.ok(untilRaw && Number(untilRaw) > Date.now(), 'Expected future timestamp in usep_pwa_install_dismissed_until');

const androidReloaded = createEnv({
  userAgent: 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36',
  platform: 'Linux armv8l',
  maxTouchPoints: 5,
  userAgentData: { mobile: true },
  coarsePointer: true,
  finePointer: false,
  narrowScreen: true,
  standalone: false,
  localStorage: androidLs,
});
assert.strictEqual(androidReloaded.windowObj.UsepPwa.isDismissCooldownActive(), true, 'Cooldown should be active after Not Now');
androidReloaded.windowObj.dispatchBeforeInstallPrompt();
assert.strictEqual(androidReloaded.document.getElementById('usep-pwa-install-banner'), null, 'Banner must stay suppressed during cooldown');

// 4. iOS Safari Mobile: renders hint banner
const ios = createEnv({
  userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1',
  platform: 'iPhone',
  maxTouchPoints: 5,
  coarsePointer: true,
  finePointer: false,
  narrowScreen: true,
  standalone: false,
});
const iosBanner = ios.document.getElementById('usep-pwa-install-banner');
assert.ok(iosBanner, 'iOS Safari mobile should render install hint banner');
assert.match(ios.collectText(iosBanner), /share|home screen/i, 'iOS Safari banner should show Share -> Add to Home Screen hint');

// 5. Standalone mode: suppresses banner even on Android Mobile
const standalone = createEnv({
  userAgent: 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36',
  platform: 'Linux armv8l',
  maxTouchPoints: 5,
  userAgentData: { mobile: true },
  coarsePointer: true,
  finePointer: false,
  narrowScreen: true,
  standalone: true,
});
assert.strictEqual(standalone.windowObj.UsepPwa.isStandalone(), true, 'Standalone check must return true');
standalone.windowObj.dispatchBeforeInstallPrompt();
assert.strictEqual(standalone.document.getElementById('usep-pwa-install-banner'), null, 'Standalone mode must suppress install banner');

console.log('PWA_MOBILE_ONLY_CHECKS_PASSED');
"""

        proc = subprocess.run(
            [node_bin, "-e", node_script, str(PWA_REGISTER_JS)],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"PWA Node simulation failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}",
        )
        self.assertIn("PWA_MOBILE_ONLY_CHECKS_PASSED", proc.stdout)

    # ------------------------------------------------------------------
    # 6. Figma v2.1.0 Dark Tokens, Split Layout, Print Isolation & JS
    # ------------------------------------------------------------------
    def test_06_figma_dark_mode_tokens_split_layout_and_js_contracts(self):
        """
        Verifies figma-design-tokens.json v2.1.0 dark tokens, CSS dark elevation
        + @media print white-paper isolation, student_dashboard.html free of raw
        #fff inline leaks, index.html .fc-split-workspace + inline <script>
        node --check, and plan_of_study_manager.js syntax + UI/export contracts.
        """
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "Node.js is required for JS syntax checks.")

        # 6a. figma-design-tokens.json v2.1.0 dark tokens
        tokens_data = json.loads(FIGMA_TOKENS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(tokens_data["metadata"]["version"], "2.1.0")
        self.assertIn("dark", tokens_data["color"])
        self.assertIn("componentTokens", tokens_data)
        self.assertIn("dark", tokens_data["componentTokens"])
        dark_json = json.dumps(tokens_data["color"]["dark"]).lower()
        self.assertIn("#0b1120", dark_json)
        self.assertIn("#1e293b", dark_json)

        # 6b. static/usep-design-tokens.css dark variables inside @media screen
        tokens_css = DESIGN_TOKENS_CSS.read_text(encoding="utf-8")
        tokens_screen = "\n".join(_extract_media_blocks(tokens_css, "@media screen"))
        self.assertIn(':root[data-theme="dark"]', tokens_screen)
        for var_name in (
            "--usep-input-bg",
            "--usep-input-border",
            "--usep-sticky-header-bg",
            "--usep-node-bg",
            "--usep-node-border",
            "--usep-chart-grid",
            "--usep-chart-label",
        ):
            self.assertIn(var_name, tokens_screen, f"Missing dark token {var_name} in usep-design-tokens.css.")

        # 6c. static/theme_and_shell.css dark elevation + @media print white-paper isolation
        shell_css = THEME_SHELL_CSS.read_text(encoding="utf-8")
        shell_screen = "\n".join(_extract_media_blocks(shell_css, "@media screen"))
        self.assertIn('data-theme="dark"', shell_screen)
        shell_print = "\n".join(_extract_media_blocks(shell_css, "@media print")).lower()
        self.assertTrue(len(shell_print.strip()) > 0, "Missing @media print block in theme_and_shell.css.")
        self.assertTrue(
            "#ffffff" in shell_print or "#fff" in shell_print or "white" in shell_print,
            "@media print in theme_and_shell.css must force white paper background.",
        )
        self.assertTrue(
            "#000000" in shell_print or "#000" in shell_print or "#0f172a" in shell_print,
            "@media print in theme_and_shell.css must force dark ink.",
        )

        # 6d. templates/student_dashboard.html free of raw inline #fff/#ffffff/white background leaks
        sd_html = STUDENT_DASHBOARD_HTML.read_text(encoding="utf-8")
        raw_white_leaks = re.findall(
            r'style="[^"]*background\s*:\s*(?:#fff(?:fff)?|white)\b[^"]*"',
            sd_html,
            flags=re.IGNORECASE,
        )
        self.assertEqual(
            raw_white_leaks,
            [],
            f"Found raw white inline style leaks in student_dashboard.html: {raw_white_leaks}",
        )

        # 6e. templates/index.html side-by-side split-pane layout + mobile drawer + inline <script> node --check
        idx_html = INDEX_HTML.read_text(encoding="utf-8")
        for marker in (".fc-split-workspace", "fc-map-pane", "fc-ai-pane", "fcAiMobileBackdrop", "fc-ai-mobile-open"):
            self.assertIn(marker, idx_html, f"Missing '{marker}' side-by-side split workspace contract in index.html.")

        split_tag_m = re.search(r'<[^>]*id="fcSplitWorkspace"[^>]*>', idx_html)
        self.assertIsNotNone(split_tag_m, 'Missing id="fcSplitWorkspace" in templates/index.html.')
        self.assertNotIn(
            "fc-stacked-workspace",
            split_tag_m.group(0),
            "#fcSplitWorkspace must NOT carry class 'fc-stacked-workspace' in side-by-side split layout.",
        )

        # Desktop .fc-split-workspace uses horizontal flex row (not column)
        split_rule_m = re.search(r"\.fc-split-workspace\s*\{([^}]*)\}", idx_html)
        self.assertIsNotNone(split_rule_m, "Missing .fc-split-workspace CSS rule in templates/index.html.")
        split_rule_body = split_rule_m.group(1)
        self.assertRegex(split_rule_body, r"display\s*:\s*flex", "Expected .fc-split-workspace to use display: flex.")
        self.assertNotRegex(
            split_rule_body,
            r"flex-direction\s*:\s*column",
            "Expected desktop .fc-split-workspace to be a horizontal row, not flex-direction: column.",
        )

        # Side-pane desktop widths (430px standard, 540px pos-mode)
        self.assertRegex(
            idx_html,
            r"\.fc-ai-pane\s*\{[^}]*flex\s*:\s*0\s+0\s+430px",
            "Expected .fc-ai-pane to declare flex: 0 0 430px on desktop.",
        )
        self.assertRegex(
            idx_html,
            r"\.fc-split-workspace\.pos-mode\s+\.fc-ai-pane\s*\{[^}]*flex\s*:\s*0\s+0\s+540px",
            "Expected .fc-split-workspace.pos-mode .fc-ai-pane to declare flex: 0 0 540px on desktop.",
        )

        # Mobile @media (max-width: 1023.98px) slide-over drawer + backdrop
        mobile_blocks = _extract_media_blocks(idx_html, "@media (max-width: 1023.98px)")
        mobile_css = "\n".join(mobile_blocks)
        self.assertTrue(mobile_css.strip(), "Missing @media (max-width: 1023.98px) responsive block in index.html.")
        self.assertIn(
            ".fc-ai-mobile-open",
            mobile_css,
            "Expected .fc-ai-mobile-open slide-over drawer rule inside @media (max-width: 1023.98px).",
        )
        self.assertIn(
            ".fc-ai-mobile-backdrop.active",
            mobile_css,
            "Expected .fc-ai-mobile-backdrop.active rule inside @media (max-width: 1023.98px).",
        )

        map_pane_pos = idx_html.find('id="fcMapPane"')
        ai_pane_pos = idx_html.find('id="fcAiPane"')
        self.assertNotEqual(map_pane_pos, -1, 'Missing id="fcMapPane" in templates/index.html.')
        self.assertNotEqual(ai_pane_pos, -1, 'Missing id="fcAiPane" in templates/index.html.')
        self.assertLess(
            map_pane_pos,
            ai_pane_pos,
            "Expected #fcMapPane to precede #fcAiPane in DOM (map left, AI panel right on desktop).",
        )

        inline_scripts = _extract_inline_scripts(idx_html)
        self.assertGreater(len(inline_scripts), 0, "Expected inline <script> blocks in index.html.")
        for i, script_body in enumerate(inline_scripts):
            cleaned_js = re.sub(r"\{\{.*?\}\}", "null", script_body, flags=re.DOTALL)
            cleaned_js = re.sub(r"\{%.*?%\}", "", cleaned_js, flags=re.DOTALL)
            tmp_js = self.tmp_path / f"index_inline_{i}.js"
            tmp_js.write_text(cleaned_js, encoding="utf-8")
            chk = subprocess.run(
                [node_bin, "--check", str(tmp_js)],
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
            self.assertEqual(
                chk.returncode,
                0,
                f"Inline script #{i} in index.html failed node --check:\n{chk.stderr}",
            )

        # 6f. static/plan_of_study_manager.js syntax + segregated/filter/export contracts
        pos_chk = subprocess.run(
            [node_bin, "--check", str(POS_MANAGER_JS)],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        self.assertEqual(
            pos_chk.returncode,
            0,
            f"static/plan_of_study_manager.js failed node --check:\n{pos_chk.stderr}",
        )
        pos_js = POS_MANAGER_JS.read_text(encoding="utf-8")
        for contract in (
            "completed_by_term",
            "failed_by_term",
            "priority_badge",
            "unlocks_count",
            "semesterOrder",
            "normalizeOptionsPayload",
            "buildSegregatedTermBuckets",
            "clearTermSelections",
            "UNASSIGNED_TERM_LABEL",
            "Unassigned / Other",
            "pos-year-section",
            "Completed",
            "Failed",
            "exportPlanDocx",
            "exportPlanPdf",
            "toggleTermGroup",
            "expandAllTermGroups",
            "collapseAllTermGroups",
            "setYearFilter",
            "markTermAllCompleted",
            "toggleSummarySegregated",
            "setMode",
            "export-docx",
            "export-pdf",
        ):
            self.assertIn(
                contract,
                pos_js,
                f"Missing '{contract}' in static/plan_of_study_manager.js.",
            )
        # Search/filter must hide empty semester groups (and year sections)
        self.assertRegex(
            pos_js,
            r"visibleCourses\.length\s*===\s*0|!\s*visibleCourses\.length",
            "Expected static/plan_of_study_manager.js to hide empty term groups during search/filter.",
        )


if __name__ == "__main__":
    unittest.main()
