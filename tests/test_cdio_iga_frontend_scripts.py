"""
Isolated frontend unit tests for IGA & CDIO Dashboards UI (`static/iga_cdio_dashboards.js`,
`static/iga_cdio_dashboards.css`) and optional sibling scripts if present in the workspace.
Uses `node --check` and a Node.js DOM harness without touching live data or Flask DBs.
"""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT_DIR / "static"
DASH_JS_PATH = STATIC_DIR / "iga_cdio_dashboards.js"
DASH_CSS_PATH = STATIC_DIR / "iga_cdio_dashboards.css"
SIBLING_JS_FILES = [
    STATIC_DIR / "cdio_iga_report.js",
    STATIC_DIR / "curriculum_cdio_map.js",
]


def _build_mock_payload(rbac_overrides):
    base_rbac = {
        "username": "user_test",
        "full_name": "Engr. Test User",
        "role": "dean",
        "scope_tier": "college",
        "scope_label": "College of Engineering (All Programs)",
        "role_badge": "College Dean",
        "can_select_program": True,
        "locked_program": None,
        "selected_program": "ALL",
        "available_programs": [
            {"code": "ALL", "label": "All College Programs"},
            {"code": "BSEE", "label": "BSEE – Electrical Engineering"},
            {"code": "BSECE", "label": "BSECE – Electronics Engineering"},
        ],
    }
    base_rbac.update(rbac_overrides)

    return {
        "rbac": base_rbac,
        "iga_dashboard": {
            "kpis": {
                "overall_attainment_pct": 78.5,
                "overall_avg_score": 83.2,
                "met_count": 4,
                "total_domains": 5,
                "courses_evaluated": 3,
                "students_evaluated": 92,
                "target_pct": 50.0,
            },
            "domains": [
                {
                    "code": "IGA1",
                    "title": "Critical and Creative Thinking",
                    "short_label": "Critical Thinking",
                    "avg_score": 84.0,
                    "attainment_rate_pct": 82.0,
                    "target_pct": 50.0,
                    "status": "Met",
                    "course_count": 2,
                    "student_count": 60,
                    "ied_counts": {"I": 2, "E": 1, "D": 0},
                },
                {
                    "code": "IGA2",
                    "title": "Engineering Problem Solving & Design",
                    "short_label": "Problem Solving",
                    "avg_score": 86.5,
                    "attainment_rate_pct": 88.0,
                    "target_pct": 50.0,
                    "status": "Met",
                    "course_count": 3,
                    "student_count": 92,
                    "ied_counts": {"I": 1, "E": 2, "D": 1},
                },
                {
                    "code": "IGA3",
                    "title": "Effective Communication",
                    "short_label": "Communication",
                    "avg_score": 71.0,
                    "attainment_rate_pct": 44.0,
                    "target_pct": 50.0,
                    "status": "Not Met",
                    "course_count": 1,
                    "student_count": 30,
                    "ied_counts": {"I": 1, "E": 0, "D": 0},
                },
                {
                    "code": "IGA4",
                    "title": "Teamwork and Leadership",
                    "short_label": "Teamwork",
                    "avg_score": 81.2,
                    "attainment_rate_pct": 79.0,
                    "target_pct": 50.0,
                    "status": "Met",
                    "course_count": 2,
                    "student_count": 62,
                    "ied_counts": {"I": 0, "E": 2, "D": 1},
                },
                {
                    "code": "IGA5",
                    "title": "Lifelong Learning & Ethics",
                    "short_label": "Lifelong Learning",
                    "avg_score": 83.0,
                    "attainment_rate_pct": 75.0,
                    "target_pct": 50.0,
                    "status": "Met",
                    "course_count": 1,
                    "student_count": 32,
                    "ied_counts": {"I": 0, "E": 1, "D": 1},
                },
            ],
            "course_contributions": [
                {
                    "course_id": "c_ee_201",
                    "course_code": "EE 201",
                    "course_title": "Circuits I",
                    "section": "BSEE 2A",
                    "program_code": "BSEE",
                    "instructor": "Engr. Reyes",
                    "student_count": 32,
                    "avg_attainment_pct": 84.5,
                    "iga_scores": {"IGA1": 84.0, "IGA2": 86.5},
                    "ied_levels": ["I", "E"],
                }
            ],
        },
        "cdio_dashboard": {
            "kpis": {
                "overall_attainment_pct": 80.2,
                "overall_avg_score": 83.9,
                "met_standards_count": 3,
                "mapped_standards_count": 4,
                "courses_evaluated": 3,
                "students_evaluated": 92,
                "target_pct": 50.0,
            },
            "sections": [
                {
                    "section_id": "1",
                    "title": "Disciplinary Knowledge and Reasoning",
                    "short_title": "Disciplinary Knowledge",
                    "avg_score": 85.4,
                    "attainment_rate_pct": 88.0,
                    "target_pct": 50.0,
                    "status": "Met",
                    "course_count": 3,
                    "student_count": 92,
                    "itu_counts": {"I": 3, "T": 2, "U": 0},
                },
                {
                    "section_id": "2",
                    "title": "Personal and Professional Skills and Attributes",
                    "short_title": "Personal & Prof. Skills",
                    "avg_score": 82.1,
                    "attainment_rate_pct": 79.0,
                    "target_pct": 50.0,
                    "status": "Met",
                    "course_count": 2,
                    "student_count": 62,
                    "itu_counts": {"I": 1, "T": 2, "U": 1},
                },
                {
                    "section_id": "3",
                    "title": "Interpersonal Skills: Teamwork and Communication",
                    "short_title": "Teamwork & Comm.",
                    "avg_score": 71.0,
                    "attainment_rate_pct": 43.3,
                    "target_pct": 50.0,
                    "status": "Not Met",
                    "course_count": 1,
                    "student_count": 30,
                    "itu_counts": {"I": 1, "T": 1, "U": 0},
                },
                {
                    "section_id": "4",
                    "title": "Conceiving, Designing, Implementing, and Operating Systems",
                    "short_title": "CDIO Systems",
                    "avg_score": 84.0,
                    "attainment_rate_pct": 81.5,
                    "target_pct": 50.0,
                    "status": "Met",
                    "course_count": 2,
                    "student_count": 60,
                    "itu_counts": {"I": 0, "T": 1, "U": 2},
                },
            ],
            "standards": [
                {
                    "code": "1.2",
                    "section_id": "1",
                    "title": "Core Engineering Fundamental Knowledge",
                    "avg_score": 85.4,
                    "attainment_rate_pct": 88.0,
                    "target_pct": 50.0,
                    "status": "Met",
                    "course_count": 3,
                    "student_count": 92,
                    "ied_counts": {"I": 2, "E": 1, "D": 0},
                    "itu_counts": {"I": 2, "T": 1, "U": 0},
                },
                {
                    "code": "2.1",
                    "section_id": "2",
                    "title": "Analytical Reasoning and Problem Solving",
                    "avg_score": 82.1,
                    "attainment_rate_pct": 79.0,
                    "target_pct": 50.0,
                    "status": "Met",
                    "course_count": 2,
                    "student_count": 62,
                    "ied_counts": {"I": 1, "E": 1, "D": 0},
                    "itu_counts": {"I": 1, "T": 1, "U": 0},
                },
                {
                    "code": "3.2",
                    "section_id": "3",
                    "title": "Communications",
                    "avg_score": 71.0,
                    "attainment_rate_pct": 43.3,
                    "target_pct": 50.0,
                    "status": "Not Met",
                    "course_count": 1,
                    "student_count": 30,
                    "ied_counts": {"I": 1, "E": 0, "D": 0},
                    "itu_counts": {"I": 1, "T": 0, "U": 0},
                },
                {
                    "code": "4.4",
                    "section_id": "4",
                    "title": "Designing",
                    "avg_score": 84.0,
                    "attainment_rate_pct": 81.5,
                    "target_pct": 50.0,
                    "status": "Met",
                    "course_count": 2,
                    "student_count": 60,
                    "ied_counts": {"I": 0, "E": 1, "D": 1},
                    "itu_counts": {"I": 0, "T": 1, "U": 1},
                },
            ],
            "course_contributions": [
                {
                    "course_id": "c_ee_201",
                    "course_code": "EE 201",
                    "course_title": "Circuits I",
                    "section": "BSEE 2A",
                    "program_code": "BSEE",
                    "instructor": "Engr. Reyes",
                    "student_count": 32,
                    "avg_score": 85.4,
                    "avg_attainment_pct": 88.0,
                    "section_scores": {"1": 85.4, "2": 82.1},
                    "cdio_codes": ["1.2", "2.1"],
                }
            ],
        },
    }


class TestCdioIgaFrontendScripts(unittest.TestCase):
    def test_01_node_syntax_checks(self):
        """Verify node --check passes on iga_cdio_dashboards.js and any sibling CDIO/IGA scripts present."""
        self.assertTrue(DASH_JS_PATH.exists(), f"Missing {DASH_JS_PATH}")
        targets = [DASH_JS_PATH] + [p for p in SIBLING_JS_FILES if p.exists()]
        for js_path in targets:
            proc = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, f"node --check failed for {js_path}: {proc.stderr}")

    def test_02_css_design_tokens_and_required_selectors(self):
        """Verify iga_cdio_dashboards.css includes all required USeP dashboard, report, and flowchart classes."""
        self.assertTrue(DASH_CSS_PATH.exists(), f"Missing {DASH_CSS_PATH}")
        css = DASH_CSS_PATH.read_text(encoding="utf-8")
        required_selectors = [
            "#dashSubTabsBar",
            ".dash-subtab-btn",
            ".rbac-scope-bar",
            ".rbac-scope-pill",
            ".kpi-grid-4",
            ".iga-cdio-kpi-card",
            ".chart-grid-2",
            ".iga-domain-card",
            ".cdio-section-card",
            ".itu-pill",
            ".itu-I",
            ".itu-T",
            ".itu-U",
            ".ied-pill",
            ".ied-I",
            ".ied-E",
            ".ied-D",
            ".status-pill",
            "#tab-cdio-iga-report",
            "#fcCdioCoveragePanel",
            ".fc-cdio-overlay-pills",
        ]
        for sel in required_selectors:
            self.assertIn(sel, css, f"Missing CSS selector {sel}")

    def test_03_rbac_dom_rendering_and_svg_charts(self):
        """Verify strict RBAC UI rules, SVG radar/threshold charts, filters, and empty states in Node.js."""
        faculty_payload = _build_mock_payload({
            "username": "faculty_juan",
            "full_name": "Engr. Juan Dela Cruz",
            "role": "faculty",
            "scope_tier": "faculty",
            "scope_label": "Your Handled Courses Only",
            "role_badge": "Faculty",
            "can_select_program": False,
            "locked_program": None,
            "selected_program": "ALL",
            "available_programs": [],
        })
        program_head_payload = _build_mock_payload({
            "username": "ph_bsee",
            "full_name": "Engr. Maria Santos",
            "role": "program_head",
            "scope_tier": "program",
            "scope_label": "BSEE Program Scope",
            "role_badge": "Program Head (BSEE)",
            "can_select_program": False,
            "locked_program": "BSEE",
            "selected_program": "BSEE",
            "available_programs": [{"code": "BSEE", "label": "BSEE – Electrical Engineering"}],
        })
        college_payload = _build_mock_payload({
            "username": "dean_coe",
            "full_name": "Dr. Dean CoE",
            "role": "dean",
            "scope_tier": "college",
            "scope_label": "College-Wide Oversight",
            "role_badge": "College Dean",
            "can_select_program": True,
            "locked_program": None,
            "selected_program": "ALL",
        })
        empty_payload = _build_mock_payload({
            "role": "qa_head",
            "scope_tier": "college",
            "role_badge": "QA Head",
            "can_select_program": True,
        })
        empty_payload["iga_dashboard"]["kpis"]["courses_evaluated"] = 0
        empty_payload["iga_dashboard"]["kpis"]["students_evaluated"] = 0
        empty_payload["iga_dashboard"]["course_contributions"] = []
        empty_payload["cdio_dashboard"]["kpis"]["courses_evaluated"] = 0
        empty_payload["cdio_dashboard"]["kpis"]["students_evaluated"] = 0
        empty_payload["cdio_dashboard"]["course_contributions"] = []
        # Also verify XSS escaping in contribution rows
        college_payload["iga_dashboard"]["course_contributions"].append({
            "course_id": "c_xss",
            "course_code": "ECE 301",
            "course_title": "<script>alert('xss')</script>",
            "section": "BSECE 3A",
            "program_code": "BSECE",
            "instructor": "Prof. <img src=x>",
            "student_count": 25,
            "avg_attainment_pct": 76.0,
            "iga_scores": {"IGA3": 76.0},
            "ied_levels": ["E"],
        })

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            harness_path = tmp_path / "harness.js"
            payloads_json = json.dumps({
                "faculty": faculty_payload,
                "program_head": program_head_payload,
                "college": college_payload,
                "empty": empty_payload,
            })

            harness = f"""
const payloads = {payloads_json};
const elements = {{
  dashPanelIga: {{ innerHTML: '' }},
  dashPanelCdio: {{ innerHTML: '' }},
  igaContribTableBody: null,
  cdioContribTableBody: null,
}};
global.document = {{
  getElementById: (id) => elements[id] || null,
  createElement: () => ({{ style: {{}}, querySelector: () => null }}),
  body: {{ appendChild: () => {{}} }},
}};
global.window = global;
const fetchCalls = [];
global.fetch = async (url) => {{
  fetchCalls.push(url);
  return {{
    ok: true,
    status: 200,
    json: async () => payloads.college,
  }};
}};

const api = require({json.dumps(str(DASH_JS_PATH))});

(async () => {{
  api.renderIgaPanel(payloads.faculty);
  api.renderCdioPanel(payloads.faculty);
  const facultyIga = elements.dashPanelIga.innerHTML;
  const facultyCdio = elements.dashPanelCdio.innerHTML;

  api.renderIgaPanel(payloads.program_head);
  api.renderCdioPanel(payloads.program_head);
  const phIga = elements.dashPanelIga.innerHTML;
  const phCdio = elements.dashPanelCdio.innerHTML;

  api.renderIgaPanel(payloads.college);
  api.renderCdioPanel(payloads.college);
  const collegeIga = elements.dashPanelIga.innerHTML;
  const collegeCdio = elements.dashPanelCdio.innerHTML;

  api.filterCdioStandardsBySection('2');
  const cdioSec2 = elements.dashPanelCdio.innerHTML;

  api.renderIgaPanel(payloads.empty);
  const emptyIga = elements.dashPanelIga.innerHTML;

  await api.onProgramChange('BSECE');

  console.log(JSON.stringify({{
    facultyIga, facultyCdio,
    phIga, phCdio,
    collegeIga, collegeCdio,
    cdioSec2, emptyIga,
    fetchCalls,
  }}));
}})().catch((err) => {{
  console.error(err);
  process.exit(1);
}});
"""
            harness_path.write_text(harness, encoding="utf-8")
            res = subprocess.run(["node", str(harness_path)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"Node harness failed: {res.stderr}")
            out = json.loads(res.stdout)

        # 1. Faculty RBAC: NO <select>, displays "Handled Courses"
        for html in (out["facultyIga"], out["facultyCdio"]):
            self.assertNotIn("<select", html)
            self.assertNotIn("igaDashProgramSelect", html)
            self.assertNotIn("cdioDashProgramSelect", html)
            self.assertIn("Handled Courses", html)
            self.assertIn("faculty-scope-badge", html)

        # 2. Program Head RBAC: NO switchable <select>, displays "Locked" + "BSEE"
        for html in (out["phIga"], out["phCdio"]):
            self.assertNotIn("<select", html)
            self.assertNotIn("igaDashProgramSelect", html)
            self.assertNotIn("cdioDashProgramSelect", html)
            self.assertIn("Locked", html)
            self.assertIn("BSEE", html)
            self.assertIn("program-locked-badge", html)

        # 3. College Oversight (Dean / QA Head / Associate Dean): interactive <select>, SVG radar, threshold, rows
        self.assertIn('<select id="igaDashProgramSelect"', out["collegeIga"])
        self.assertIn('<select id="cdioDashProgramSelect"', out["collegeCdio"])
        self.assertIn("All College Programs", out["collegeIga"])
        self.assertIn("All College Programs", out["collegeCdio"])
        self.assertIn("<polygon", out["collegeIga"])
        self.assertIn("<polygon", out["collegeCdio"])
        self.assertIn('data-threshold-line="true"', out["collegeIga"])
        self.assertIn('data-threshold-line="true"', out["collegeCdio"])
        self.assertIn("EE 201", out["collegeIga"])
        self.assertIn("Circuits I", out["collegeCdio"])
        self.assertIn("Inspect Report", out["collegeIga"])

        # XSS payload escaped cleanly
        self.assertNotIn("<script>alert('xss')</script>", out["collegeIga"])
        self.assertIn("&lt;script&gt;alert(&#39;xss&#39;)&lt;/script&gt;", out["collegeIga"])

        # 4. CDIO Section filter works interactively
        self.assertIn("(Section 2)", out["cdioSec2"])
        self.assertIn("Analytical Reasoning and Problem Solving", out["cdioSec2"])
        self.assertNotIn("Core Engineering Fundamental Knowledge", out["cdioSec2"])

        # 5. Empty state renders gracefully
        self.assertIn("No Evaluated IGA Assessment Data Yet", out["emptyIga"])

        # 6. onProgramChange triggers backend fetch with ?program=BSECE
        self.assertIn("/api/dashboard/iga-cdio?program=BSECE", out["fetchCalls"])


if __name__ == "__main__":
    unittest.main()
