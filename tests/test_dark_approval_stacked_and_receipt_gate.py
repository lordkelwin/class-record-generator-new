"""
Isolated, non-destructive verification suite covering:
1. Dark mode overhaul for Approval Status, 7-stage stepper, info box, Approved & Locked
   banner, FM-USeP-MID-07 Student Acknowledgment panel, and Receipt of Scores & Paper.
2. Side-by-side split-pane Curriculum Map layout (Curriculum Map left + Curriculum Guide AI
   right on desktop >= 1024px, slide-over drawer on mobile < 1024px) and Google Gemini
   configuration + deterministic fallback.
3. Mobile-only PWA install prompt suppression on desktop & standalone mode.
4. Segregated Plan of Study unlock-priority fields and valid DOCX/PDF byte exports.
5. Backend 50% Receipt of Scores & Paper completion threshold unit boundary checks.
6. Backend Flask API gate blocking 0 students and 49/100 (HTTP 422) and allowing 50/100 (HTTP 200).
7. Frontend 50% Receipt of Scores & Paper completion indicator & submission gate contracts.

Strictly isolated: USE_FIREBASE=false, tempfile.TemporaryDirectory(ignore_cleanup_errors=True),
in-memory mocked course store & auth — ZERO writes to data/ or live Firestore.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

os.environ["USE_FIREBASE"] = "false"

import config
import curriculum_advisor
import curriculum_flowchart
import plan_of_study_engine
import plan_of_study_exporter


ROOT_DIR = Path(__file__).resolve().parent.parent
FIGMA_TOKENS_PATH = ROOT_DIR / "figma-design-tokens.json"
THEME_SHELL_CSS = ROOT_DIR / "static" / "theme_and_shell.css"
SYLLABUS_GUARD_JS = ROOT_DIR / "static" / "syllabus_review_guard.js"
PWA_REGISTER_JS = ROOT_DIR / "static" / "pwa-register.js"
CURRICULUM_ADVISOR_PY = ROOT_DIR / "curriculum_advisor.py"
POS_ENGINE_PY = ROOT_DIR / "plan_of_study_engine.py"
INDEX_HTML = ROOT_DIR / "templates" / "index.html"

FAKE_SIGNATURE_DATA = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="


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


def _extract_js_function_body(text: str, func_name: str) -> str:
    match = re.search(rf"function\s+{re.escape(func_name)}\s*\([^)]*\)\s*\{{", text)
    if not match:
        return ""
    start = match.end() - 1
    depth = 0
    for i in range(start, len(text)):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[match.start() : i + 1]
    return text[match.start() :]


def _norm_ws_lower(value: str) -> str:
    return re.sub(r"\s+", "", value or "").lower()


def _make_course_doc(
    *,
    course_id: str = "CR-TEST-50",
    owner: str = "faculty_owner_test",
    total_students: int = 100,
    total_items: int = 2,
    acknowledged_students: int = 49,
    explicitly_unacked_count: int = 0,
    syllabus_status: str = "approved",
) -> dict:
    """Build an in-memory course document with exact assessment acknowledgment counts."""
    items = [
        {"item_id": f"item_{i + 1}", "label": f"Quiz {i + 1}", "max_score": 20}
        for i in range(total_items)
    ]
    categories = (
        [{"category_id": "cat_quiz", "name": "Quizzes", "weight": 100, "items": items}]
        if total_items > 0
        else []
    )
    students = []
    for idx in range(total_students):
        sid = f"2026-{idx + 1:04d}"
        acks = {}
        if idx < acknowledged_students and total_items > 0:
            # Acknowledge first item so student counts as acknowledged.
            acks["item_1"] = {
                "acknowledged": True,
                "acknowledged_at": "2026-12-19T00:00:00Z",
                "score": 18,
            }
        elif idx < acknowledged_students + explicitly_unacked_count and total_items > 0:
            # Explicitly false entry must NOT count as acknowledged.
            acks["item_1"] = {
                "acknowledged": False,
                "acknowledged_at": "",
                "score": 15,
            }
        students.append(
            {
                "student_id": sid,
                "name": f"Student {idx + 1:03d}, Test",
                "scores": {},
                "assessment_acknowledgments": acks,
            }
        )

    return {
        "id": course_id,
        "course_id": course_id,
        "course_code": "EE 211",
        "section": "BSEEE-2A",
        "owner": owner,
        "workflow": {"status": syllabus_status},
        "class_record_workflow": {
            "status": "draft",
            "cycle": 1,
            "is_owner_program_head": False,
            "is_locked": False,
            "is_pending": False,
            "resolved": False,
            "is_finalized": False,
            "signatures": [],
            "history": [],
        },
        "blueprint": {
            "metadata": {"course_code": "EE 211", "section": "BSEEE-2A"},
            "categories": categories,
            "students": students,
        },
    }


class TestDarkApprovalStackedAndReceiptGate(unittest.TestCase):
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
        import class_record_workflow
        import courses_store
        import db_persistence
        import firebase_persistence
        import notification_service
        import student_store

        self.class_record_workflow = class_record_workflow
        self.courses_store = courses_store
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

        self.owner_user = {
            "username": "faculty_owner_test",
            "full_name": "Engr. Owner Tester",
            "email": "owner.tester@usep.edu.ph",
            "role": "faculty",
            "workflow_roles": ["faculty"],
            "college": "College of Engineering",
            "program_codes": ["EE"],
            "is_staff": False,
            "must_change_password": False,
            "can_access_faculty_tools": True,
            "signature_data": FAKE_SIGNATURE_DATA,
        }

    def tearDown(self):
        config.USE_FIREBASE = self.orig_use_fb
        self.firebase_persistence.set_firestore_client_for_tests(None)
        self.firebase_persistence.invalidate_all_caches()
        for p in reversed(self.patchers):
            p.stop()
        self.tmpdir.cleanup()

    # ------------------------------------------------------------------
    # 1. Dark Mode Approval Stepper, Lock Banner, MID-07 & Receipt Panel
    # ------------------------------------------------------------------
    def test_01_dark_mode_approval_stepper_lock_and_mid07(self):
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "Node.js is required for JS syntax checks.")

        # 1a. figma-design-tokens.json v2.1.0 + componentTokens.dark extended
        tokens = json.loads(FIGMA_TOKENS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(tokens["metadata"]["version"], "2.1.0")
        dark_comp = tokens.get("componentTokens", {}).get("dark")
        self.assertIsInstance(dark_comp, dict)
        dark_comp_norm = _norm_ws_lower(json.dumps(dark_comp))
        for expected_val in (
            "rgba(16,185,129,0.16)",
            "#6ee7b7",
            "rgba(14,165,233,0.14)",
            "#7dd3fc",
            "rgba(244,63,94,0.12)",
            "#fda4af",
            "#ffe4e6",
        ):
            self.assertIn(
                expected_val,
                dark_comp_norm,
                f"Missing dark token value '{expected_val}' in figma-design-tokens.json componentTokens.dark.",
            )

        # 1b. static/theme_and_shell.css dark rules strictly inside @media screen
        shell_css = THEME_SHELL_CSS.read_text(encoding="utf-8")
        shell_screen = "\n".join(_extract_media_blocks(shell_css, "@media screen"))
        for selector in (
            "#syllabusWorkflowCard",
            "#wfStatusBadge",
            ".wf-badge--approved",
            "#wfStatusInfoBox",
            "#syllabusApprovedLockBanner",
            ".srg-lock-banner--approved",
            "#studentAcknowledgmentCard",
            ".wf-ack-toolbar",
            "#receiptAckTabContent",
            "#wfProgressBar",
            ".wf-circle",
        ):
            self.assertIn(
                selector,
                shell_screen,
                f"Missing dark-mode @media screen override for '{selector}' in static/theme_and_shell.css.",
            )

        # Ensure @media print retains white-paper isolation
        shell_print = "\n".join(_extract_media_blocks(shell_css, "@media print")).lower()
        self.assertTrue(shell_print.strip(), "Missing @media print block in static/theme_and_shell.css.")
        self.assertTrue(
            "#ffffff" in shell_print or "#fff" in shell_print or "white" in shell_print,
            "@media print must retain white-paper background isolation.",
        )
        self.assertTrue(
            "#000000" in shell_print or "#000" in shell_print or "#0f172a" in shell_print,
            "@media print must retain dark ink isolation.",
        )
        self.assertNotIn(
            "#111827",
            shell_print,
            "@media print must not contain dark approval card background overrides.",
        )

        # 1c. static/syllabus_review_guard.js syntax + dark-rose approved lock styles
        chk = subprocess.run(
            [node_bin, "--check", str(SYLLABUS_GUARD_JS)],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        self.assertEqual(chk.returncode, 0, f"syllabus_review_guard.js failed node --check:\n{chk.stderr}")

        guard_js = SYLLABUS_GUARD_JS.read_text(encoding="utf-8")
        guard_norm = _norm_ws_lower(guard_js)
        self.assertIn('[data-theme="dark"].srg-lock-banner--approved', guard_norm)
        for token in (
            "rgba(244,63,94,0.12)",
            "#fda4af",
            "#e2e8f0",
            "#ffe4e6",
        ):
            self.assertIn(
                token,
                guard_norm,
                f"Missing dark-rose approved lock style '{token}' in static/syllabus_review_guard.js.",
            )

    # ------------------------------------------------------------------
    # 2. Side-by-Side Split Curriculum Map Layout & Gemini Config
    # ------------------------------------------------------------------
    def test_02_side_by_side_curriculum_map_ai_and_gemini_config(self):
        """
        Verifies desktop side-by-side split-pane layout (Curriculum Map left,
        Curriculum Guide AI right), mobile slide-over drawer (< 1024px), semantic
        approval/MID-07 hooks, inline <script> node --check, and Gemini config +
        deterministic fallback.
        """
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "Node.js is required for JS syntax checks.")

        idx_html = INDEX_HTML.read_text(encoding="utf-8")
        # #fcSplitWorkspace must NOT carry fc-stacked-workspace class
        split_tag_m = re.search(r'<[^>]*id="fcSplitWorkspace"[^>]*>', idx_html)
        self.assertIsNotNone(split_tag_m, 'Missing id="fcSplitWorkspace" in templates/index.html.')
        self.assertNotIn(
            "fc-stacked-workspace",
            split_tag_m.group(0),
            "Expected #fcSplitWorkspace NOT to have class 'fc-stacked-workspace' in side-by-side layout.",
        )

        # Desktop .fc-split-workspace uses horizontal flex row
        split_rule_m = re.search(r"\.fc-split-workspace\s*\{([^}]*)\}", idx_html)
        self.assertIsNotNone(split_rule_m, "Missing .fc-split-workspace CSS rule in templates/index.html.")
        split_rule_body = split_rule_m.group(1)
        self.assertRegex(split_rule_body, r"display\s*:\s*flex", "Expected .fc-split-workspace to declare display: flex.")
        self.assertNotRegex(
            split_rule_body,
            r"flex-direction\s*:\s*column",
            "Expected desktop .fc-split-workspace to use horizontal flex row, not flex-direction: column.",
        )

        # #fcMapPane precedes #fcAiPane in DOM & side pane widths (430px / 540px pos-mode)
        map_pos = idx_html.find('id="fcMapPane"')
        ai_pos = idx_html.find('id="fcAiPane"')
        self.assertNotEqual(map_pos, -1, 'Missing id="fcMapPane" in templates/index.html.')
        self.assertNotEqual(ai_pos, -1, 'Missing id="fcAiPane" in templates/index.html.')
        self.assertLess(map_pos, ai_pos, "Expected #fcMapPane to precede #fcAiPane in DOM.")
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

        # Mobile @media (max-width: 1023.98px) slide-over drawer + #fcAiMobileBackdrop
        self.assertIn('id="fcAiMobileBackdrop"', idx_html, 'Missing id="fcAiMobileBackdrop" in templates/index.html.')
        mobile_css = "\n".join(_extract_media_blocks(idx_html, "@media (max-width: 1023.98px)"))
        self.assertTrue(mobile_css.strip(), "Missing @media (max-width: 1023.98px) block in templates/index.html.")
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

        # Semantic hooks added for dark approval stepper, lock banner & MID-07
        for hook in (
            'id="wfStatusBadge"',
            'id="wfStatusInfoBox"',
            "wf-stepper-rail",
            "srg-lock-action-btn",
            "wf-ack-toolbar",
        ):
            self.assertIn(hook, idx_html, f"Missing UI hook '{hook}' in templates/index.html.")

        # All inline <script> blocks pass node --check
        inline_scripts = _extract_inline_scripts(idx_html)
        self.assertGreater(len(inline_scripts), 0, "Expected inline <script> blocks in templates/index.html.")
        for i, script_body in enumerate(inline_scripts):
            cleaned_js = re.sub(r"\{\{.*?\}\}", "null", script_body, flags=re.DOTALL)
            cleaned_js = re.sub(r"\{%.*?%\}", "", cleaned_js, flags=re.DOTALL)
            tmp_js = self.tmp_path / f"index_inline_split_{i}.js"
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
                f"Inline script #{i} in templates/index.html failed node --check:\n{chk.stderr}",
            )

        # Gemini env config retained in both modules + deterministic fallback when unset
        advisor_src = CURRICULUM_ADVISOR_PY.read_text(encoding="utf-8")
        pos_src = POS_ENGINE_PY.read_text(encoding="utf-8")
        for name, src in (("curriculum_advisor.py", advisor_src), ("plan_of_study_engine.py", pos_src)):
            self.assertIn("GEMINI_API_KEY", src, f"{name} must continue referencing GEMINI_API_KEY.")
            self.assertIn("GEMINI_MODEL", src, f"{name} must continue referencing GEMINI_MODEL.")

        env_no_gemini = {k: v for k, v in os.environ.items() if k != "GEMINI_API_KEY"}
        with patch.dict(os.environ, env_no_gemini, clear=True):
            with patch("requests.post", side_effect=AssertionError("requests.post must not be called without GEMINI_API_KEY")):
                res = curriculum_advisor.query_curriculum_guide_agent(
                    "What happens if I fail EE 211?",
                    program_code="BSEE",
                    use_ai=True,
                )
        self.assertFalse(res.get("ai_enhanced"))
        self.assertEqual(res.get("ai_model_used"), "deterministic_fallback")

    # ------------------------------------------------------------------
    # 3. Mobile-Only PWA Install Suppression
    # ------------------------------------------------------------------
    def test_03_mobile_only_pwa_install_suppression(self):
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "Node.js is required for JS syntax checks.")
        self.assertTrue(PWA_REGISTER_JS.is_file(), "Missing static/pwa-register.js.")

        chk = subprocess.run(
            [node_bin, "--check", str(PWA_REGISTER_JS)],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        self.assertEqual(chk.returncode, 0, f"static/pwa-register.js failed node --check:\n{chk.stderr}")

        pwa_js = PWA_REGISTER_JS.read_text(encoding="utf-8")
        self.assertIn("function isMobileDevice(", pwa_js)
        self.assertIn("beforeinstallprompt", pwa_js)
        self.assertIn("preventDefault()", pwa_js)
        self.assertIn("isMobileDevice()", pwa_js)
        self.assertIn("isStandalone()", pwa_js)
        self.assertIn("localStorage", pwa_js)
        self.assertIn("usep_pwa_install_dismissed_until", pwa_js)

    # ------------------------------------------------------------------
    # 4. Segregated POS Unlock Priority & Valid DOCX/PDF Bytes
    # ------------------------------------------------------------------
    def test_04_segregated_pos_unlock_priority_and_exports(self):
        opts = plan_of_study_engine.get_plan_of_study_options("BSEE")
        self.assertTrue(opts.get("success"))
        courses = opts.get("courses") or []
        self.assertGreater(len(courses), 0)
        for c in courses:
            for field in ("unlocks_count", "direct_dependents_count", "critical_chain_depth"):
                self.assertIn(field, c, f"Course {c.get('code')} missing '{field}'.")

        graph = curriculum_flowchart.build_curriculum_graph("BSEE")
        y1_codes = [
            c["code"]
            for t in (graph.get("terms") or [])
            if t.get("key") in ("Y1S1", "Y1S2", "Y1Mid")
            for c in (t.get("courses") or [])
        ]
        plan = plan_of_study_engine.generate_plan_of_study(
            program_code="BSEE",
            completed_courses=y1_codes,
            failed_courses=["EE 211"],
            starting_year=2,
            starting_semester="1st Semester",
            elapsed_years=1.0,
            include_ai_summary=False,
        )
        self.assertTrue(plan.get("success"))
        for key in ("completed_by_term", "failed_by_term", "course_status_by_term"):
            self.assertIn(key, plan, f"Missing '{key}' in generate_plan_of_study output.")

        docx_bytes = plan_of_study_exporter.generate_plan_of_study_docx(plan)
        self.assertIsInstance(docx_bytes, (bytes, bytearray))
        self.assertGreater(len(docx_bytes), 500)
        self.assertTrue(docx_bytes.startswith(b"PK"), "DOCX export must start with PK zip magic header.")

        pdf_bytes = plan_of_study_exporter.generate_plan_of_study_pdf(plan)
        self.assertIsInstance(pdf_bytes, (bytes, bytearray))
        self.assertGreater(len(pdf_bytes), 500)
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"), "PDF export must start with %PDF- magic header.")

    # ------------------------------------------------------------------
    # 5. Backend 50% Receipt Threshold Unit Boundaries
    # ------------------------------------------------------------------
    def test_05_receipt_50_pct_threshold_unit_boundaries(self):
        crw = self.class_record_workflow
        self.assertEqual(crw.MIN_RECEIPT_COMPLETION_PCT, 50.0)
        self.assertTrue(issubclass(crw.ClassRecordReceiptThresholdError, crw.ClassRecordWorkflowError))

        sample_err = crw.ClassRecordReceiptThresholdError("Below 50%", stats={"percentage": 49.0})
        self.assertEqual(sample_err.status_code, 422)
        self.assertEqual(sample_err.stats, {"percentage": 49.0})

        required_keys = {
            "total_students",
            "total_items",
            "total_possible_acks",
            "total_confirmed_acks",
            "students_acknowledged",
            "percentage",
            "min_required",
            "additional_needed",
            "min_threshold_pct",
            "item_completion_percentage",
            "meets_threshold",
            "pending_count",
            "pending_students",
        }

        cases = [
            # (label, total_students, total_items, acked, unacked_explicit, exp_pct, exp_min, exp_add, exp_meets)
            ("0_students_2_items", 0, 2, 0, 0, 0.0, 0, 0, False),
            ("5_students_0_items", 5, 0, 0, 0, 0.0, 3, 3, False),
            ("49_of_100", 100, 2, 49, 1, 49.0, 50, 1, False),
            ("50_of_100", 100, 2, 50, 1, 50.0, 50, 0, True),
            ("2_of_5", 5, 2, 2, 1, 40.0, 3, 1, False),
            ("3_of_5", 5, 2, 3, 0, 60.0, 3, 0, True),
            ("1_of_2", 2, 2, 1, 1, 50.0, 1, 0, True),
        ]
        for label, tot_s, tot_i, acked, unacked_exp, exp_pct, exp_min, exp_add, exp_meets in cases:
            with self.subTest(case=label):
                doc = _make_course_doc(
                    total_students=tot_s,
                    total_items=tot_i,
                    acknowledged_students=acked,
                    explicitly_unacked_count=unacked_exp,
                )
                stats = crw.get_assessment_acknowledgment_stats(doc)
                missing = required_keys - set(stats.keys())
                self.assertFalse(missing, f"Missing keys in stats for {label}: {missing}")
                self.assertEqual(stats["total_students"], tot_s)
                self.assertEqual(stats["total_items"], tot_i)
                self.assertEqual(stats["students_acknowledged"], acked)
                self.assertEqual(stats["percentage"], exp_pct)
                self.assertEqual(stats["min_required"], exp_min)
                self.assertEqual(stats["additional_needed"], exp_add)
                self.assertEqual(stats["min_threshold_pct"], 50.0)
                self.assertIs(stats["meets_threshold"], exp_meets)
                self.assertEqual(stats["pending_count"], tot_s - acked)

        # Explicitly unacknowledged item (acknowledged=False) must NOT count as acknowledged.
        doc_unacked = _make_course_doc(
            total_students=2,
            total_items=2,
            acknowledged_students=0,
            explicitly_unacked_count=2,
        )
        unacked_stats = crw.get_assessment_acknowledgment_stats(doc_unacked)
        self.assertEqual(unacked_stats["students_acknowledged"], 0)
        self.assertEqual(unacked_stats["total_confirmed_acks"], 0)
        self.assertFalse(unacked_stats["meets_threshold"])

        # submit_class_record raises ClassRecordReceiptThresholdError (422) at 49/100
        doc_49 = _make_course_doc(total_students=100, total_items=2, acknowledged_students=49)
        with patch.object(crw, "is_owner_program_head", return_value=False):
            with self.assertRaises(crw.ClassRecordReceiptThresholdError) as ctx:
                crw.submit_class_record(doc_49, self.owner_user, notes="Attempt at 49%")
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(ctx.exception.stats["percentage"], 49.0)
        self.assertEqual(ctx.exception.stats["additional_needed"], 1)

        # submit_class_record succeeds at exact 50/100
        doc_50 = _make_course_doc(total_students=100, total_items=2, acknowledged_students=50)
        with patch.object(crw, "is_owner_program_head", return_value=False):
            wf = crw.submit_class_record(doc_50, self.owner_user, notes="Exact 50% threshold")
        self.assertEqual(wf["status"], "for_program_head")
        self.assertTrue(wf["is_locked"])

    # ------------------------------------------------------------------
    # 6. Flask API Gate: Block 0 students & 49/100 (422), Allow 50/100 (200)
    # ------------------------------------------------------------------
    def test_06_receipt_50_pct_api_blocks_49_allows_50(self):
        import app as flask_app

        flask_app.app.config["TESTING"] = True
        client = flask_app.app.test_client()

        in_memory_courses = {
            "CR-EMPTY": _make_course_doc(
                course_id="CR-EMPTY",
                owner=self.owner_user["username"],
                total_students=0,
                total_items=2,
                acknowledged_students=0,
            ),
            "CR-49": _make_course_doc(
                course_id="CR-49",
                owner=self.owner_user["username"],
                total_students=100,
                total_items=2,
                acknowledged_students=49,
            ),
            "CR-50": _make_course_doc(
                course_id="CR-50",
                owner=self.owner_user["username"],
                total_students=100,
                total_items=2,
                acknowledged_students=50,
            ),
        }

        def _fake_find(cid):
            return in_memory_courses.get(cid)

        def _fake_save(doc, raise_on_db_error=False):
            in_memory_courses[doc["id"]] = doc
            return doc

        with ExitStack() as stack:
            stack.enter_context(patch("app.current_user", return_value=self.owner_user))
            stack.enter_context(patch("auth.current_user", return_value=self.owner_user))
            stack.enter_context(patch("auth.is_session_idle_expired", return_value=False))
            stack.enter_context(patch("auth._is_csrf_valid", return_value=True))
            stack.enter_context(patch.object(self.courses_store, "find_course", side_effect=_fake_find))
            stack.enter_context(patch.object(self.courses_store, "save_course_doc", side_effect=_fake_save))
            stack.enter_context(patch.object(self.class_record_workflow, "is_owner_program_head", return_value=False))
            stack.enter_context(patch.object(self.class_record_workflow, "get_cr_reviewers_for_step", return_value=[]))
            stack.enter_context(patch("user_notifications.notify_users", return_value=None))

            # 0 students -> blocked with 400 or 422 and descriptive error
            resp_empty = client.post("/api/courses/CR-EMPTY/class-record/submit", json={"notes": "empty"})
            self.assertIn(resp_empty.status_code, (400, 422))
            body_empty = resp_empty.get_json() or {}
            self.assertTrue((body_empty.get("error") or "").strip())

            # 49/100 (49.0%) -> HTTP 422 with code + receipt_stats
            resp_49 = client.post("/api/courses/CR-49/class-record/submit", json={"notes": "49%"})
            self.assertEqual(resp_49.status_code, 422)
            body_49 = resp_49.get_json() or {}
            self.assertEqual(body_49.get("code"), "receipt_completion_below_threshold")
            stats_49 = body_49.get("receipt_stats") or {}
            self.assertEqual(stats_49.get("additional_needed"), 1)
            self.assertEqual(stats_49.get("percentage"), 49.0)
            self.assertFalse(stats_49.get("meets_threshold"))

            # 50/100 (50.0%) -> HTTP 200 and workflow transitions to for_program_head
            resp_50 = client.post("/api/courses/CR-50/class-record/submit", json={"notes": "50%"})
            self.assertEqual(resp_50.status_code, 200)
            body_50 = resp_50.get_json() or {}
            self.assertTrue(body_50.get("success"))
            cr_wf = body_50.get("class_record_workflow") or {}
            self.assertEqual(cr_wf.get("status"), "for_program_head")

    # ------------------------------------------------------------------
    # 7. Frontend 50% Receipt Threshold Contracts
    # ------------------------------------------------------------------
    def test_07_receipt_50_pct_frontend_contracts(self):
        idx_html = INDEX_HTML.read_text(encoding="utf-8")

        for marker in (
            "function computeReceiptCompletionStats(",
            'id="receiptAckThresholdBadge"',
            'id="receiptAckCompletionSub"',
        ):
            self.assertIn(marker, idx_html, f"Missing '{marker}' in templates/index.html.")

        # Shared helper implements 50% / 0.50 integer-safe threshold math
        helper_body = _extract_js_function_body(idx_html, "computeReceiptCompletionStats")
        self.assertTrue(helper_body, "Could not locate computeReceiptCompletionStats function body.")
        self.assertTrue(
            "0.50" in helper_body or "0.5" in helper_body or "* 50" in helper_body,
            "computeReceiptCompletionStats must implement 50% / 0.50 threshold math.",
        )

        # openSubmitClassRecordModal performs receipt completion gate check
        modal_body = _extract_js_function_body(idx_html, "openSubmitClassRecordModal")
        self.assertTrue(modal_body, "Could not locate openSubmitClassRecordModal function body.")
        self.assertTrue(
            "computeReceiptCompletionStats" in modal_body
            or "assessment_ack_stats" in modal_body
            or "meets_threshold" in modal_body,
            "openSubmitClassRecordModal must check receipt completion threshold before opening.",
        )

        # renderClassRecordWorkflowBar & renderReceiptAckTab reference 50%
        banner_body = _extract_js_function_body(idx_html, "renderClassRecordWorkflowBar")
        tab_body = _extract_js_function_body(idx_html, "renderReceiptAckTab")
        self.assertTrue(banner_body, "Could not locate renderClassRecordWorkflowBar function body.")
        self.assertTrue(tab_body, "Could not locate renderReceiptAckTab function body.")
        self.assertIn("50%", banner_body, "renderClassRecordWorkflowBar must mention 50% threshold.")
        self.assertTrue(
            "50%" in tab_body or "updateReceiptThresholdUI" in tab_body,
            "renderReceiptAckTab must update/display the 50% threshold UI.",
        )


if __name__ == "__main__":
    unittest.main()
