# -*- coding: utf-8 -*-
"""
Frontend Stepper & Lifecycle Hook Tests for Step 6: Attendance
==============================================================
Verifies:
1. All inline <script> blocks in templates/index.html (with Jinja expressions stripped) pass `node --check`.
2. `stepBtnTabAttendance` (Step 6) sits immediately after `stepBtnTabAssessmentUploads` (Step 5) and
   immediately before `stepBtnTabReceiptAck` (Step 7), followed sequentially through `stepBtnTabCqi` (Step 11).
3. `#tab-attendance` sits immediately before `#tab-receipt-ack` with `#classRecordLockBannerAttendance`
   (Dark-mode-compatible `.lock-barrier-banner`) and `#attendanceConsoleMount`.
4. `/static/attendance_manager.js` script tag and all stepper/course lifecycle hooks
   (`AttendanceManager.reset`, `AttendanceManager.loadForCourse`, context actions, lock toggles) are wired.
"""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from app import app

ROOT_DIR = Path(__file__).resolve().parent.parent
INDEX_HTML_PATH = ROOT_DIR / "templates" / "index.html"


def _extract_inline_scripts(html_text: str):
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html_text, re.S)
    cleaned_blocks = []
    for s in scripts:
        cleaned = re.sub(r"\{\{.*?\}\}", "null", s)
        cleaned = re.sub(r"\{%.*?%\}", "", cleaned)
        cleaned_blocks.append(cleaned)
    return cleaned_blocks


class TestAttendanceUIAndStepper(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = INDEX_HTML_PATH.read_text(encoding="utf-8")
        cls.scripts = _extract_inline_scripts(cls.html)

    def setUp(self):
        self.client = app.test_client()

    def test_inline_scripts_pass_node_check(self):
        """All inline <script> blocks in templates/index.html must pass node --check."""
        self.assertGreaterEqual(len(self.scripts), 2)
        with tempfile.TemporaryDirectory() as tmpdir:
            for idx, script_src in enumerate(self.scripts):
                js_path = os.path.join(tmpdir, f"inline_script_{idx}.js")
                with open(js_path, "w", encoding="utf-8") as f:
                    f.write(script_src)
                res = subprocess.run(
                    ["node", "--check", js_path],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(
                    res.returncode,
                    0,
                    f"node --check failed for inline script {idx}:\n{res.stderr}",
                )

    def test_stepper_button_order_and_step_5_placement(self):
        """stepBtnTabAssessmentUploads must be Step 5 and stepBtnTabAttendance Step 6 before stepBtnTabReceiptAck (Step 7)."""
        m = re.search(
            r'<div class="ribbon-group-content ribbon-steps">(.*?)</div>\s*</div>',
            self.html,
            re.DOTALL,
        )
        self.assertIsNotNone(m, "ribbon-steps container must exist")
        steps_html = m.group(1)

        matches = re.findall(
            r'<button[^>]+id="([^"]+)"[^>]*>.*?<span class="step-num">([^<]+)</span>.*?<span class="step-lbl">([^<]+)</span>',
            steps_html,
            re.DOTALL,
        )
        expected = [
            ("stepBtnTabSyllabus", "1", "Syllabus &amp; CLOs"),
            ("stepBtnTabAssessments", "2", "Assessments (FA/SA)"),
            ("stepBtnTabGantt", "3", "Delivery Timeline"),
            ("stepBtnTabGradebook", "4", "Class Record"),
            ("stepBtnTabAssessmentUploads", "5", "Assessment Uploads"),
            ("stepBtnTabAttendance", "6", "Attendance"),
            ("stepBtnTabReceiptAck", "7", "Receipt of Scores &amp; Paper"),
            ("stepBtnTabTos", "8", "Table of Specifications"),
            ("stepBtnTabCloreport", "9", "CLO Report"),
            ("stepBtnTabCdioIga", "10", "CDIO &amp; IGA Report"),
            ("stepBtnTabCqi", "11", "CQI Plan"),
        ]
        self.assertEqual(len(matches), len(expected))
        for idx, (exp_id, exp_num, exp_lbl) in enumerate(expected):
            got_id, got_num, got_lbl = matches[idx]
            self.assertEqual(got_id, exp_id)
            self.assertEqual(got_num.strip(), exp_num)
            self.assertEqual(got_lbl.strip(), exp_lbl)

        self.assertIn("onclick=\"switchSyllabusStep('tab-assessment-uploads')\"", steps_html)
        self.assertIn("onclick=\"switchSyllabusStep('tab-attendance')\"", steps_html)

    def test_tab_attendance_panel_before_receipt_ack(self):
        """#tab-assessment-uploads sits after #tab-gradebook, and #tab-attendance sits immediately before #tab-receipt-ack."""
        idx_gradebook = self.html.find('<div id="tab-gradebook"')
        idx_uploads = self.html.find('<div id="tab-assessment-uploads"')
        idx_attendance = self.html.find('<div id="tab-attendance"')
        idx_receipt = self.html.find('<div id="tab-receipt-ack"')

        self.assertNotEqual(idx_gradebook, -1)
        self.assertNotEqual(idx_uploads, -1)
        self.assertNotEqual(idx_attendance, -1)
        self.assertNotEqual(idx_receipt, -1)
        self.assertGreater(idx_uploads, idx_gradebook)
        self.assertGreater(idx_attendance, idx_uploads)
        self.assertLess(idx_attendance, idx_receipt)

        # Ensure no other tab-panel sits between #tab-attendance and #tab-receipt-ack
        between = self.html[idx_attendance:idx_receipt]
        self.assertEqual(
            between.count('class="tab-panel"'),
            1,
            "#tab-attendance must sit immediately before #tab-receipt-ack",
        )
        self.assertIn('id="classRecordLockBannerAttendance"', between)
        self.assertIn('class="lock-barrier-banner"', between)
        self.assertIn('id="attendanceTabContent"', between)
        self.assertIn('id="attendanceConsoleMount"', between)

    def test_attendance_manager_script_and_lifecycle_hooks(self):
        """Verify /static/attendance_manager.js tag and stepper/course lifecycle hooks."""
        self.assertIn('<script src="/static/attendance_manager.js"></script>', self.html)
        self.assertIn("'tab-attendance': 'stepBtnTabAttendance'", self.html)
        self.assertIn("'tab-assessment-uploads': 'Step 5: Assessment Uploads'", self.html)
        self.assertIn("'tab-attendance': 'Step 6: Attendance'", self.html)
        self.assertIn("'tab-receipt-ack': 'Step 7: Receipt of Scores & Paper'", self.html)
        self.assertIn("'tab-cqi': 'Step 11: Continuous Quality Improvement (CQI) Plan'", self.html)

        # Ribbon context actions for Step 6 Attendance
        self.assertIn("stepTabId === 'tab-attendance'", self.html)
        self.assertIn("Start QR Attendance", self.html)
        self.assertIn("Make-Up Class", self.html)
        self.assertIn("Export Attendance (.xlsx)", self.html)

        # switchTab inclusion & lock indicator updates
        self.assertIn('"tab-attendance"', self.html)
        self.assertIn('document.getElementById("classRecordLockBannerAttendance")', self.html)
        self.assertIn('document.getElementById("attendanceTabContent")', self.html)
        self.assertIn('document.getElementById("stepBtnTabAttendance")', self.html)

        # Course workspace reset & active-tab load hooks
        self.assertIn("AttendanceManager?.reset", self.html)
        self.assertIn("AttendanceManager?.loadForCourse", self.html)

    def test_rendered_index_includes_attendance_stepper_and_script(self):
        """Logged-in faculty gets Step 5 Assessment Uploads, Step 6 Attendance stepper, tab panels, and manager scripts."""
        with self.client.session_transaction() as sess:
            sess["username"] = "faculty_tano"
            sess["role"] = "faculty"

        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        html = res.data.decode("utf-8")
        self.assertIn('id="stepBtnTabAssessmentUploads"', html)
        self.assertIn('id="stepBtnTabAttendance"', html)
        self.assertIn('id="tab-attendance"', html)
        self.assertIn('id="attendanceConsoleMount"', html)
        self.assertIn('/static/attendance_manager.js', html)
        self.assertIn('/static/assessment_uploads_manager.js', html)


if __name__ == "__main__":
    unittest.main()
