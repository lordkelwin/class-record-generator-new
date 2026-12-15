import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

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


class TestPgoFlowchartAndDashboardUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = INDEX_HTML_PATH.read_text(encoding="utf-8")
        cls.scripts = _extract_inline_scripts(cls.html)

    def test_inline_scripts_pass_node_check(self):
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

    def test_pgo_flowchart_controls_and_dark_mode_css_present(self):
        self.assertIn('id="btnPgoExpandAllClos"', self.html)
        self.assertIn('onclick="expandAllPgoCourseNodes()"', self.html)
        self.assertIn('id="btnPgoCollapseAllClos"', self.html)
        self.assertIn('onclick="collapseAllPgoCourseNodes()"', self.html)

        for css_token in (
            ".pgo-flow-map.has-expanded",
            ".pgo-flow-node.course-consolidated",
            ".pgo-flow-node.clo-subnode",
            ".pgo-clo-count-pill",
            ".pgo-expand-toggle-btn",
            '[data-theme="dark"] .pgo-flow-node.course-consolidated',
            '[data-theme="dark"] .pgo-clo-count-pill',
            '[data-theme="dark"] .pgo-expand-toggle-btn',
        ):
            self.assertIn(css_token, self.html, f"Missing CSS rule: {css_token}")

    def test_dashboard_highlight_and_cqi_revisit_mounts_and_hooks(self):
        self.assertIn('<script src="/static/grade_outcomes_charts.js"></script>', self.html)
        self.assertIn('<script src="/static/cqi_revisit_manager.js"></script>', self.html)

        # Mount order: dashCqiRevisitMount right below dashGradeOutcomesCard
        card_pos = self.html.find('id="dashGradeOutcomesCard"')
        mount_pos = self.html.find('id="dashCqiRevisitMount"')
        assess_pos = self.html.find("<!-- A. Student scores in every assessment -->")
        self.assertNotEqual(card_pos, -1)
        self.assertNotEqual(mount_pos, -1)
        self.assertNotEqual(assess_pos, -1)
        self.assertTrue(card_pos < mount_pos < assess_pos)

        # CQI revisit comparison mount inside #tab-cqi / #cqiTabContent
        cqi_tab_pos = self.html.find('id="cqiTabContent"')
        cqi_mount_pos = self.html.find('id="cqiRevisitComparisonMount"')
        cqi_three_source_pos = self.html.find('id="cqiThreeSourceBody"')
        self.assertNotEqual(cqi_tab_pos, -1)
        self.assertNotEqual(cqi_mount_pos, -1)
        self.assertTrue(cqi_tab_pos < cqi_mount_pos < cqi_three_source_pos)

        # Wiring hooks
        self.assertIn("highlightedCourseId: currentCourseId ||", self.html)
        self.assertIn("highlightedCourseMeta:", self.html)
        self.assertIn("GradeOutcomesUI.setHighlightedCourse", self.html)
        self.assertIn('CqiRevisitUI?.loadDashboardBanner?.("dashCqiRevisitMount")', self.html)
        self.assertIn(
            'CqiRevisitUI?.renderCourseRevisitPanel?.(currentCourseId, "cqiRevisitComparisonMount")',
            self.html,
        )

    def test_pgo_flowchart_consolidation_and_expand_collapse_in_nodejs(self):
        main_script = max(self.scripts, key=len)
        start_marker = "// PROGRAM GRADUATE OUTCOMES (PGO) ASSESSMENT & INTERACTIVE FLOWCHART ENGINE"
        end_marker = "function _flattenStudentIdsForModal("
        start_idx = main_script.find(start_marker)
        end_idx = main_script.find(end_marker)
        self.assertNotEqual(start_idx, -1)
        self.assertNotEqual(end_idx, -1)
        pgo_section_js = main_script[start_idx:end_idx]

        node_test_js = r"""
const assert = require("assert");
const vm = require("vm");

function makeMockElement(id) {
  const classes = new Set();
  const children = [];
  return {
    id: id || "",
    innerHTML: "",
    textContent: "",
    value: "",
    style: {},
    dataset: {},
    offsetParent: {},
    clientWidth: 1200,
    scrollWidth: 1200,
    clientHeight: 700,
    scrollHeight: 700,
    classList: {
      add(c) { classes.add(c); },
      remove(c) { classes.delete(c); },
      toggle(c, force) {
        if (force === undefined) {
          if (classes.has(c)) { classes.delete(c); return false; }
          classes.add(c); return true;
        }
        if (force) classes.add(c);
        else classes.delete(c);
        return Boolean(force);
      },
      contains(c) { return classes.has(c); }
    },
    getBoundingClientRect() { return { left: 0, top: 0, right: 200, bottom: 80, width: 200, height: 80 }; },
    setAttribute() {},
    querySelector() { return null; },
    querySelectorAll() { return children; }
  };
}

const elements = {
  pgoFlowchartMap: makeMockElement("pgoFlowchartMap"),
  pgoFlowchartSvg: makeMockElement("pgoFlowchartSvg"),
  pgoNodeTooltip: makeMockElement("pgoNodeTooltip"),
  pgoDrilldownModal: makeMockElement("pgoDrilldownModal"),
  pgoDrilldownTitle: makeMockElement("pgoDrilldownTitle"),
  pgoDrilldownSubtitle: makeMockElement("pgoDrilldownSubtitle"),
  pgoDrilldownSearch: makeMockElement("pgoDrilldownSearch"),
  pgoDrilldownBody: makeMockElement("pgoDrilldownBody"),
  pgoDrilldownStats: makeMockElement("pgoDrilldownStats")
};

let rafCount = 0;
let drilldownPayload = null;
const sandbox = {
  console,
  Math,
  Set,
  Map,
  Array,
  Object,
  Number,
  String,
  Boolean,
  CSS: { escape: (s) => String(s) },
  escapeHtml: (s) => String(s == null ? "" : s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;"),
  observeFlowchartLayout: null,
  requestAnimationFrame(fn) {
    rafCount += 1;
    if (typeof fn === "function") fn();
  },
  document: {
    getElementById(id) { return elements[id] || null; }
  },
  _showPgoDrilldownModal(title, subtitle, rows) {
    drilldownPayload = { title, subtitle, rows };
  }
};
sandbox.window = sandbox;

vm.runInNewContext(PGO_SECTION_JS, sandbox);

// Verify default state
assert.strictEqual(sandbox._pgoExpandedCourses instanceof sandbox.Set, true);
assert.strictEqual(sandbox._pgoExpandedCourses.size, 0);

const sampleData = {
  flowchart: {
    course_clo_nodes: [
      {
        node_key: "c1:CLO1",
        node_type: "course_clo",
        course_id: "c1",
        course_code: "EE 211",
        course_title: "Circuits 1",
        section: "A",
        clo_id: "CLO1",
        clo_description: "Analyze DC resistive networks",
        ied_levels: ["I"],
        aligned_pis: ["1.1"],
        aligned_pgos: ["a"],
        has_scores: true,
        assessed_students_count: 10,
        attained_students_count: 8,
        enrolled_students_count: 10,
        avg_grade: 82.0,
        attainment_rate_pct: 80.0,
        student_ids: [{ student_id: "2024-0001", name: "Alice", cohort: "2024", clo_final_grade: 84, attained: true, has_scores: true }]
      },
      {
        node_key: "c1:CLO2",
        node_type: "course_clo",
        course_id: "c1",
        course_code: "EE 211",
        course_title: "Circuits 1",
        section: "A",
        clo_id: "CLO2",
        clo_description: "Apply nodal and mesh analysis",
        ied_levels: ["E"],
        aligned_pis: ["1.1"],
        aligned_pgos: ["a"],
        has_scores: true,
        assessed_students_count: 10,
        attained_students_count: 9,
        enrolled_students_count: 10,
        avg_grade: 86.0,
        attainment_rate_pct: 90.0,
        student_ids: [{ student_id: "2024-0001", name: "Alice", cohort: "2024", clo_final_grade: 86, attained: true, has_scores: true }]
      },
      {
        node_key: "c1:CLO3",
        node_type: "course_clo",
        course_id: "c1",
        course_code: "EE 211",
        course_title: "Circuits 1",
        section: "A",
        clo_id: "CLO3",
        clo_description: "Solve Thevenin equivalents",
        ied_levels: ["E"],
        aligned_pis: ["1.2"],
        aligned_pgos: ["a"],
        has_scores: true,
        assessed_students_count: 10,
        attained_students_count: 7,
        enrolled_students_count: 10,
        avg_grade: 78.0,
        attainment_rate_pct: 70.0,
        student_ids: []
      },
      {
        node_key: "c1:CLO4",
        node_type: "course_clo",
        course_id: "c1",
        course_code: "EE 211",
        course_title: "Circuits 1",
        section: "A",
        clo_id: "CLO4",
        clo_description: "Demonstrate transient response",
        ied_levels: ["D"],
        aligned_pis: ["1.2"],
        aligned_pgos: ["a"],
        has_scores: true,
        assessed_students_count: 10,
        attained_students_count: 10,
        enrolled_students_count: 10,
        avg_grade: 90.0,
        attainment_rate_pct: 100.0,
        student_ids: []
      },
      {
        node_key: "c2:CLO1",
        node_type: "course_clo",
        course_id: "c2",
        course_code: "EE 212",
        course_title: "Circuits 2",
        section: "B",
        clo_id: "CLO1",
        clo_description: "Analyze AC phasors",
        ied_levels: ["E"],
        aligned_pis: ["2.1"],
        aligned_pgos: ["b"],
        has_scores: false,
        assessed_students_count: 0,
        attained_students_count: 0,
        enrolled_students_count: 12,
        avg_grade: null,
        attainment_rate_pct: null,
        student_ids: []
      }
    ],
    pi_nodes: [
      { node_key: "pi:1.1", node_type: "pi", pi_id: "1.1", pgo_label: "PGO a", description: "Apply math/science", ied_levels: ["I", "E"], assessed_students_count: 10, attained_students_count: 8, avg_grade: 84, attainment_rate_pct: 80 },
      { node_key: "pi:1.2", node_type: "pi", pi_id: "1.2", pgo_label: "PGO a", description: "Solve eng problems", ied_levels: ["E", "D"], assessed_students_count: 10, attained_students_count: 8, avg_grade: 84, attainment_rate_pct: 80 },
      { node_key: "pi:2.1", node_type: "pi", pi_id: "2.1", pgo_label: "PGO b", description: "Conduct experiments", ied_levels: ["E"], assessed_students_count: 0, enrolled_students_count: 12 }
    ],
    pgo_nodes: [
      { node_key: "pgo:a", node_type: "pgo", pgo_id: "a", pgo_label: "PGO a", keyword: "Engineering Knowledge", description: "Apply engineering principles", ied_levels: ["I", "E", "D"], assessed_students_count: 10, attained_students_count: 8, avg_grade: 84, attainment_rate_pct: 80 },
      { node_key: "pgo:b", node_type: "pgo", pgo_id: "b", pgo_label: "PGO b", keyword: "Investigation", description: "Design experiments", ied_levels: ["E"], assessed_students_count: 0, enrolled_students_count: 12 }
    ],
    edges: [
      { from: "c1:CLO1", to: "pi:1.1", type: "clo-pi", ied: "I" },
      { from: "c1:CLO2", to: "pi:1.1", type: "clo-pi", ied: "E" },
      { from: "c1:CLO3", to: "pi:1.2", type: "clo-pi", ied: "E" },
      { from: "c1:CLO4", to: "pi:1.2", type: "clo-pi", ied: "D" },
      { from: "c2:CLO1", to: "pi:2.1", type: "clo-pi", ied: "E" },
      { from: "pi:1.1", to: "pgo:a", type: "pi-pgo", ied: "E" },
      { from: "pi:1.2", to: "pgo:a", type: "pi-pgo", ied: "D" },
      { from: "pi:2.1", to: "pgo:b", type: "pi-pgo", ied: "E" }
    ]
  }
};

// 1. Default Collapsed State
sandbox.renderPgoFlowchart(sampleData);
assert.strictEqual(sandbox._lastPgoFlowData, sampleData);
assert.strictEqual(elements.pgoFlowchartMap.classList.contains("has-expanded"), false);
const collapsedHtml = elements.pgoFlowchartMap.innerHTML;
assert.ok(collapsedHtml.includes('data-key="course:c1"'), "Consolidated c1 node missing");
assert.ok(collapsedHtml.includes('data-key="course:c2"'), "Consolidated c2 node missing");
assert.ok(collapsedHtml.includes("4 CLOs"), "Expected 4 CLOs pill badge");
assert.ok(collapsedHtml.includes("1 CLO"), "Expected 1 CLO pill badge");
assert.ok(collapsedHtml.includes("▸ Expand CLOs"), "Expected Expand CLOs button");
assert.ok(!collapsedHtml.includes("clo-subnode"), "CLO subnodes must not render when collapsed");
assert.ok(collapsedHtml.includes("Avg 84.00 · 85.0% (34/40)"), "Aggregate metrics mismatch: " + collapsedHtml);

// Verify direct course -> pi -> pgo edges in collapsed mode
const collapsedEdges = vm.runInNewContext("_pgoFlowGraph.edges", sandbox);
assert.ok(collapsedEdges.some(e => e.from === "course:c1" && e.to === "pi:1.1"));
assert.ok(collapsedEdges.some(e => e.from === "course:c1" && e.to === "pi:1.2"));
assert.ok(collapsedEdges.some(e => e.from === "course:c2" && e.to === "pi:2.1"));
assert.ok(!collapsedEdges.some(e => e.from === "c1:CLO1"));

// Hover tooltip + drilldown on consolidated course node
sandbox.highlightPgoFlowNode("course:c1", { clientX: 50, clientY: 50 });
assert.strictEqual(elements.pgoNodeTooltip.style.display, "block");
assert.ok(elements.pgoNodeTooltip.innerHTML.includes("EE 211 (A) · 4 CLOs"));
assert.ok(elements.pgoNodeTooltip.innerHTML.includes("CLO1, CLO2, CLO3, CLO4"));

sandbox._pgoReportData = sampleData;
sandbox.openPgoNodeDrilldown("course", "course:c1");
assert.ok(drilldownPayload, "Expected drilldown modal to open for course node");
assert.strictEqual(drilldownPayload.rows.length, 2);
assert.ok(drilldownPayload.title.includes("EE 211 (A) — 4 CLOs"));

// 2. Per-course expand (c1 only)
const rafBeforeToggle = rafCount;
sandbox.togglePgoCourseExpand("c1");
assert.strictEqual(elements.pgoFlowchartMap.classList.contains("has-expanded"), true);
assert.ok(rafCount > rafBeforeToggle, "Expected requestAnimationFrame(drawPgoFlowchartLines)");
const partialHtml = elements.pgoFlowchartMap.innerHTML;
assert.ok(partialHtml.includes("2. Expanded CLOs"));
assert.ok(partialHtml.includes("▾ Collapse"));
assert.ok(partialHtml.includes("▸ Expand CLOs")); // c2 stays collapsed
assert.ok(partialHtml.includes('data-key="c1:CLO1"'));
assert.ok(partialHtml.includes('data-key="c1:CLO4"'));
assert.ok(!partialHtml.includes('data-key="c2:CLO1"'));

const partialEdges = vm.runInNewContext("_pgoFlowGraph.edges", sandbox);
assert.ok(partialEdges.some(e => e.from === "course:c1" && e.to === "c1:CLO1"));
assert.ok(partialEdges.some(e => e.from === "c1:CLO1" && e.to === "pi:1.1"));
assert.ok(partialEdges.some(e => e.from === "course:c2" && e.to === "pi:2.1"));

// 3. Expand All CLOs
sandbox.expandAllPgoCourseNodes();
const allExpHtml = elements.pgoFlowchartMap.innerHTML;
assert.ok(allExpHtml.includes('data-key="c1:CLO4"'));
assert.ok(allExpHtml.includes('data-key="c2:CLO1"'));
assert.ok(!allExpHtml.includes("▸ Expand CLOs"));

// 4. Collapse All
sandbox.collapseAllPgoCourseNodes();
assert.strictEqual(sandbox._pgoExpandedCourses.size, 0);
assert.strictEqual(elements.pgoFlowchartMap.classList.contains("has-expanded"), false);
assert.ok(!elements.pgoFlowchartMap.innerHTML.includes("clo-subnode"));

console.log("PGO_FLOWCHART_CONSOLIDATION_OK");
"""

        with tempfile.TemporaryDirectory() as tmpdir:
            runner_path = os.path.join(tmpdir, "run_pgo_flowchart_test.js")
            import json

            payload = (
                f"const PGO_SECTION_JS = {json.dumps(pgo_section_js)};\n"
                + node_test_js
            )
            with open(runner_path, "w", encoding="utf-8") as f:
                f.write(payload)
            res = subprocess.run(
                ["node", runner_path],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                res.returncode,
                0,
                f"Node PGO flowchart test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}",
            )
            self.assertIn("PGO_FLOWCHART_CONSOLIDATION_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
