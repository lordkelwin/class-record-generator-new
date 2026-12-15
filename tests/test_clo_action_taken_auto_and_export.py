"""
Tests for failed-CLO 'Action Taken' auto-generation, manual edit preservation,
resolve_failed_clo_actions_for_export, FM-USeP-MID-10 PDF & Excel export rendering,
approved reviewer remarks gating, and static/clo_report_manager.js UI behavior.

All tests run with USE_FIREBASE=false and without touching data/.
"""

import io
import json
import os
import shutil
import subprocess
import unittest
from unittest.mock import MagicMock, patch

os.environ["USE_FIREBASE"] = "false"

import openpyxl
import requests
from pypdf import PdfReader

import clo_evaluation_excel_generator
import clo_narrative_engine
import clo_report_pdf_generator
from models import AssessmentCategory, AssessmentItem, CourseOutcome, SyllabusBlueprint


def _build_blueprint(all_attained: bool = False) -> SyllabusBlueprint:
    bp = SyllabusBlueprint()
    bp.metadata.faculty_name = "ENGR. JUAN DELA CRUZ, PECE"
    bp.metadata.course_code = "EE 211"
    bp.metadata.course_title = "Electrical Circuits 1"
    bp.metadata.credit_units = "3.0 Units - Lecture"
    bp.metadata.semester_ay = "1st Semester, AY 2025-2026"
    bp.metadata.program_name = "Bachelor of Science in Electrical Engineering"
    bp.metadata.academic_unit = "College of Engineering"
    bp.metadata.program_head = "ENGR. MARIA SANTOS, MSEE"

    bp.course_outcomes = [
        CourseOutcome(
            co_id="CLO1",
            description="Analyze DC resistive circuits using basic laws.",
            target_score_pct=75.0,
            target_class_pass_pct=50.0,
        ),
        CourseOutcome(
            co_id="CLO2",
            description="Evaluate transient response of RL and RC circuits.",
            target_score_pct=75.0,
            target_class_pass_pct=60.0,
        ),
    ]
    bp.metadata.course_assessment_plan = [
        {
            "code": "SA1",
            "component_name": "Individual Class Test (40%)",
            "weight_pct": 40,
            "clo_plans": {"CLO1": "Quiz 1", "CLO2": "Quiz 2"},
        },
        {
            "code": "SA2",
            "component_name": "Final Examination (60%)",
            "weight_pct": 60,
            "clo_plans": {"CLO1": "Exam Part A", "CLO2": "Exam Part B"},
        },
    ]
    bp.categories = [
        AssessmentCategory(
            category_id="CAT_SA1",
            name="Summative Assessment 1 (Quizzes)",
            assessment_code="SA1",
            assessment_type="SA",
            weight_pct=40.0,
            term="Midterm",
            items=[
                AssessmentItem(item_id="Q1", name="Quiz 1", co_id="CLO1", max_score=50.0, weight_pct=20.0),
                AssessmentItem(item_id="Q2", name="Quiz 2", co_id="CLO2", max_score=50.0, weight_pct=20.0),
            ],
        ),
        AssessmentCategory(
            category_id="CAT_SA2",
            name="Summative Assessment 2 (Term Examination)",
            assessment_code="SA2",
            assessment_type="SA",
            weight_pct=60.0,
            term="Final",
            items=[
                AssessmentItem(item_id="FE1", name="Exam Part A", co_id="CLO1", max_score=50.0, weight_pct=30.0),
                AssessmentItem(item_id="FE2", name="Exam Part B", co_id="CLO2", max_score=50.0, weight_pct=30.0),
            ],
        ),
    ]

    if all_attained:
        bp.students = [
            {"student_id": "2024-001", "name": "Student One", "scores": {"Q1": 45, "Q2": 44, "FE1": 46, "FE2": 45}},
            {"student_id": "2024-002", "name": "Student Two", "scores": {"Q1": 40, "Q2": 42, "FE1": 42, "FE2": 40}},
            {"student_id": "2024-003", "name": "Student Three", "scores": {"Q1": 42, "Q2": 41, "FE1": 41, "FE2": 42}},
            {"student_id": "2024-004", "name": "Student Four", "scores": {"Q1": 44, "Q2": 43, "FE1": 45, "FE2": 44}},
        ]
    else:
        # CLO1: 4/4 pass (100% >= 50% -> ATTAINED)
        # CLO2: 1/4 pass (25% < 60% -> NOT ATTAINED); FE2 is weakest SA
        bp.students = [
            {"student_id": "2024-001", "name": "Student One", "scores": {"Q1": 45, "Q2": 44, "FE1": 46, "FE2": 42}},
            {"student_id": "2024-002", "name": "Student Two", "scores": {"Q1": 42, "Q2": 26, "FE1": 40, "FE2": 5}},
            {"student_id": "2024-003", "name": "Student Three", "scores": {"Q1": 40, "Q2": 25, "FE1": 42, "FE2": 8}},
            {"student_id": "2024-004", "name": "Student Four", "scores": {"Q1": 44, "Q2": 27, "FE1": 43, "FE2": 6}},
        ]
    return SyllabusBlueprint.from_dict(bp.to_dict())


def _find_actions_row(ws) -> int:
    for r in range(1, ws.max_row + 1):
        val = str(ws.cell(row=r, column=1).value or "")
        if val.startswith("Actions Needed"):
            return r
    raise AssertionError("Actions Needed row not found in Excel worksheet")


class TestCloActionTakenAutoAndExport(unittest.TestCase):
    def test_01_deterministic_action_taken_only_for_failed_clos(self):
        bp = _build_blueprint(all_attained=False)
        res = clo_narrative_engine.generate_clo_narratives(bp.to_dict(), force_regenerate=True, use_ai=False)

        self.assertEqual(res["generation_source"], "deterministic")
        self.assertEqual(res["action_taken_by_clo"]["CLO1"], "")
        clo2_action = res["action_taken_by_clo"]["CLO2"]
        self.assertTrue(clo2_action)
        self.assertIn("CLO2", clo2_action)
        self.assertIn("25.0%", clo2_action)
        self.assertIn("60%", clo2_action)
        self.assertIn("3/4", clo2_action)
        self.assertIn("Exam", clo2_action)
        self.assertIn("transient response", clo2_action.lower())

    def test_02_mocked_gemini_action_taken_and_fallback(self):
        bp = _build_blueprint(all_attained=False)
        doc = {"course_code": "EE 211", "course_title": "Electrical Circuits 1", "blueprint": bp.to_dict()}

        fake_ai_payload = {
            "remarks_by_clo": {
                "CLO1": "ATTAINED: 100.0% (4/4 students).",
                "CLO2": "NOT ATTAINED: 25.0% (1/4 students) vs 60% target.",
            },
            "actions_needed_by_clo": {
                "CLO1": "Sustain problem-solving drills.",
                "CLO2": "Add transient RC/RL tutorial checkpoints before Final Exam.",
            },
            "action_taken_by_clo": {
                "CLO1": "Should be ignored because CLO1 is attained.",
                "CLO2": "Held remedial RL/RC transient circuit workshop for 3/4 at-risk students targeting Exam (60%).",
            },
            "general_remarks": "1 of 2 CLOs attained.",
        }
        mock_resp = MagicMock()
        mock_resp.ok = True
        mock_resp.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": json.dumps(fake_ai_payload)}]}}]
        }

        with patch("clo_narrative_engine.requests.post", return_value=mock_resp) as post_mock:
            res_ai = clo_narrative_engine.generate_clo_narratives(
                doc,
                force_regenerate=True,
                use_ai=True,
                gemini_api_key="fake-key",
            )
            post_mock.assert_called_once()
            sent_prompt = post_mock.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
            self.assertIn("action_taken_by_clo", sent_prompt)
            self.assertEqual(res_ai["generation_source"], "gemini_ai")
            self.assertEqual(res_ai["action_taken_by_clo"]["CLO1"], "")
            self.assertEqual(
                res_ai["action_taken_by_clo"]["CLO2"],
                fake_ai_payload["action_taken_by_clo"]["CLO2"],
            )

        with patch("clo_narrative_engine.requests.post", side_effect=requests.Timeout("timeout")):
            res_fb = clo_narrative_engine.generate_clo_narratives(
                doc,
                force_regenerate=True,
                use_ai=True,
                gemini_api_key="fake-key",
            )
            self.assertEqual(res_fb["generation_source"], "deterministic")
            self.assertIn("CLO2", res_fb["action_taken_by_clo"]["CLO2"])

    def test_03_manual_edit_preservation_and_resolve_for_export(self):
        bp_att = _build_blueprint(all_attained=True)
        self.assertEqual(clo_narrative_engine.resolve_failed_clo_actions_for_export(bp_att), [])

        bp_fail = _build_blueprint(all_attained=False)
        bp_dict = bp_fail.to_dict()
        bp_dict["clo_report"] = {
            "action_taken_by_clo": {"CLO2": "Faculty custom remediation completed on Nov 12."},
            "actions_needed_by_clo": {"CLO2": "Fallback action needed"},
            "auto_generated_by_clo": {"CLO2": False},
        }
        res_keep = clo_narrative_engine.generate_clo_narratives(bp_dict, force_regenerate=False, use_ai=False)
        self.assertEqual(res_keep["action_taken_by_clo"]["CLO2"], "Faculty custom remediation completed on Nov 12.")
        self.assertFalse(res_keep["auto_generated_by_clo"]["CLO2"])

        resolved = clo_narrative_engine.resolve_failed_clo_actions_for_export(bp_dict)
        self.assertEqual(resolved, [("CLO2", "Faculty custom remediation completed on Nov 12.")])

        # Fallback to actions_needed_by_clo when action_taken_by_clo is empty
        bp_dict["clo_report"]["action_taken_by_clo"] = {}
        self.assertEqual(
            clo_narrative_engine.resolve_failed_clo_actions_for_export(bp_dict),
            [("CLO2", "Fallback action needed")],
        )

        # Fallback to deterministic action_taken when both saved maps are empty
        bp_dict["clo_report"]["actions_needed_by_clo"] = {}
        det_resolved = clo_narrative_engine.resolve_failed_clo_actions_for_export(bp_dict)
        self.assertEqual(len(det_resolved), 1)
        self.assertEqual(det_resolved[0][0], "CLO2")
        self.assertIn("25.0%", det_resolved[0][1])

    def test_04_attained_exports_keep_actions_needed_intact(self):
        bp = _build_blueprint(all_attained=True)

        xlsx_bytes = clo_evaluation_excel_generator.generate_clo_evaluation_excel_bytes(bp)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
        ws = wb.active
        act_r = _find_actions_row(ws)
        self.assertEqual(ws[f"A{act_r}"].value, "Actions Needed:")
        self.assertEqual(ws[f"D{act_r}"].value, "Actions Needed:")

        pdf_bytes = clo_report_pdf_generator.generate_clo_report_pdf_bytes(bp)
        reader = PdfReader(io.BytesIO(pdf_bytes))
        txt = "\n".join(p.extract_text() or "" for p in reader.pages)
        self.assertIn("Actions Needed:", txt)
        self.assertNotIn("Actions Needed / Action Taken:", txt)

    def test_05_failed_clo_pdf_and_excel_render_action_taken_and_gated_reviewer_remarks(self):
        bp = _build_blueprint(all_attained=False)
        bp_dict = bp.to_dict()
        custom_action = (
            "Conducted two-hour remedial tutorial on RL/RC transient equations and graded "
            "three diagnostic problem sets prior to re-assessment."
        )
        bp_dict["clo_report"] = {
            "action_taken_by_clo": {"CLO2": custom_action},
            "auto_generated_by_clo": {"CLO2": False},
        }

        # Unapproved workflow must NOT leak reviewer remarks
        unapproved_doc = {
            "id": "c_fail_unapproved",
            "blueprint": bp_dict,
            "clo_report_workflow": {
                "status": "returned",
                "return_remarks": "UNAPPROVED_RETURN_NOTE_SHOULD_NOT_APPEAR",
                "signatures": [],
            },
        }
        xlsx_unapp = clo_evaluation_excel_generator.generate_clo_evaluation_excel_bytes(bp, doc=unapproved_doc)
        ws_unapp = openpyxl.load_workbook(io.BytesIO(xlsx_unapp), data_only=False).active
        act_r = _find_actions_row(ws_unapp)
        self.assertIn("Actions Needed / Action Taken:", str(ws_unapp[f"A{act_r}"].value))
        self.assertIn(custom_action, str(ws_unapp[f"A{act_r}"].value))
        self.assertTrue(ws_unapp[f"A{act_r}"].alignment.wrap_text)
        self.assertGreaterEqual(ws_unapp.row_dimensions[act_r].height, 70.0)
        self.assertEqual(ws_unapp[f"D{act_r}"].value, "Actions Needed:")

        pdf_unapp = clo_report_pdf_generator.generate_clo_report_pdf_bytes(bp, doc=unapproved_doc)
        txt_unapp = " ".join(
            (p.extract_text() or "") for p in PdfReader(io.BytesIO(pdf_unapp)).pages
        )
        txt_unapp_norm = " ".join(txt_unapp.split())
        self.assertIn("Actions Needed / Action Taken:", txt_unapp_norm)
        self.assertIn("CLO2:", txt_unapp_norm)
        self.assertIn("RL/RC transient equations", txt_unapp_norm)
        self.assertNotIn("UNAPPROVED_RETURN_NOTE_SHOULD_NOT_APPEAR", txt_unapp_norm)

        # Approved workflow renders reviewer remarks in right box
        approved_doc = {
            "id": "c_fail_approved",
            "blueprint": bp_dict,
            "clo_report_workflow": {
                "status": "approved",
                "approved_at": "2026-11-15T10:00:00+08:00",
                "approved_by_name": "Charito O. Claro",
                "signatures": [
                    {
                        "step": "program_head",
                        "role_key": "program_head",
                        "role": "Program Head",
                        "name": "Charito O. Claro",
                        "remarks": "Noted; monitor CLO2 remediation in next offering.",
                        "signed_at": "2026-11-15T10:00:00+08:00",
                    }
                ],
            },
        }
        xlsx_app = clo_evaluation_excel_generator.generate_clo_evaluation_excel_bytes(bp, doc=approved_doc)
        ws_app = openpyxl.load_workbook(io.BytesIO(xlsx_app), data_only=False).active
        act_r_app = _find_actions_row(ws_app)
        self.assertIn("Noted; monitor CLO2 remediation", str(ws_app[f"D{act_r_app}"].value))

        pdf_app = clo_report_pdf_generator.generate_clo_report_pdf_bytes(bp, doc=approved_doc)
        txt_app_norm = " ".join(
            " ".join((p.extract_text() or "").split()) for p in PdfReader(io.BytesIO(pdf_app)).pages
        )
        self.assertIn("Noted; monitor CLO2 remediation", txt_app_norm)

        # Very long failed-CLO Action Taken expands cleanly without clipping (even across page break)
        long_action = " ".join(["Conducted comprehensive remedial lab session and guided problem drills."] * 18)
        bp_long_doc = {
            "id": "c_fail_long",
            "blueprint": {
                **bp_dict,
                "clo_report": {"action_taken_by_clo": {"CLO2": long_action}, "auto_generated_by_clo": {"CLO2": False}},
            },
        }
        pdf_long = clo_report_pdf_generator.generate_clo_report_pdf_bytes(bp, doc=bp_long_doc)
        txt_long_norm = " ".join(
            " ".join((p.extract_text() or "").split()) for p in PdfReader(io.BytesIO(pdf_long)).pages
        )
        self.assertIn("Actions Needed / Action Taken:", txt_long_norm)
        self.assertIn("comprehensive remedial lab session", txt_long_norm)

    def test_06_clo_report_manager_js_renders_and_updates_action_taken(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node executable not available")

        js_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "static", "clo_report_manager.js"))
        node_script = r"""
const fs = require("fs");
const vm = require("vm");

function makeElement(tag) {
  return {
    tagName: tag.toUpperCase(),
    _innerHTML: "",
    _textContent: "",
    value: "",
    style: { cssText: "" },
    children: [],
    dataset: {},
    attributes: {},
    setAttribute(k, v) { this.attributes[k] = String(v); },
    getAttribute(k) { return this.attributes[k]; },
    appendChild(child) { this.children.push(child); return child; },
    remove() {},
    querySelector() { return null; },
    querySelectorAll() { return []; },
    closest() { return null; },
    classList: { toggle() {}, contains() { return false; } },
    set innerHTML(v) { this._innerHTML = String(v); },
    get innerHTML() { return this._innerHTML; },
    set textContent(v) { this._textContent = String(v); },
    get textContent() { return this._textContent; },
  };
}

const tbody = makeElement("tbody");
const overallEl = makeElement("textarea");
const coLastTd = makeElement("td");
const coFirstTd = makeElement("td");
coFirstTd.textContent = "CLO2";
const coRow = {
  querySelectorAll(sel) { return sel === "td" ? [coFirstTd, coLastTd] : []; }
};
const coToolBody = {
  querySelectorAll(sel) { return sel === "tr" ? [coRow] : []; }
};

const elements = {
  cloReportNarrativesBody: tbody,
  cloReportGeneralRemarks: overallEl,
  coToolBody: coToolBody,
  cloReportWorkflowCard: makeElement("div"),
  cloReportSaveStatusBadge: makeElement("span"),
};

const win = {
  currentCourseId: "c_js_test",
  currentWorkflow: { status: "approved" },
  blueprint: {
    course_outcomes: [
      { co_id: "CLO1", description: "Attained outcome", target_class_pass_pct: 50 },
      { co_id: "CLO2", description: "Failed transient analysis", target_class_pass_pct: 60 },
    ],
    students: [{}, {}, {}, {}],
    clo_report: {
      remarks_by_clo: { CLO1: "OK", CLO2: "Failed" },
      actions_needed_by_clo: { CLO1: "Sustain", CLO2: "Needed" },
      action_taken_by_clo: {},
      auto_generated_by_clo: { CLO1: true, CLO2: true },
    },
  },
  gradebookCache: {
    cloFinalPassCounts: { CLO1: 4, CLO2: 1 },
  },
  addEventListener() {},
};

const ctx = vm.createContext({
  window: win,
  document: {
    activeElement: null,
    body: makeElement("body"),
    getElementById(id) { return elements[id] || null; },
    querySelector() { return null; },
    createElement(tag) { return makeElement(tag); },
  },
  CSS: { escape: (s) => s },
  setTimeout,
  clearTimeout,
  console,
});

const code = fs.readFileSync(process.argv[1], "utf8");
vm.runInContext(code, ctx);

win.CloReportManager.renderNarratives();

if (!tbody.innerHTML.includes('data-clo-action-taken="CLO2"')) {
  throw new Error("Missing data-clo-action-taken textarea for CLO2");
}
if (!tbody.innerHTML.includes("Auto-Generated Action Taken (Failed Standard)")) {
  throw new Error("Missing Auto-Generated Action Taken (Failed Standard) pill badge");
}
if (!tbody.innerHTML.includes("Action Taken (Auto-populated when CLO fails target):")) {
  throw new Error("Missing Action Taken sub-label");
}
if (!win.blueprint.clo_report.action_taken_by_clo.CLO2.includes("CLO2")) {
  throw new Error("Expected deterministic client fallback action_taken_by_clo.CLO2");
}
if (coLastTd.children.length === 0 || !coLastTd.children[0].innerHTML.includes("Action Taken:")) {
  throw new Error("Expected compact Action Taken preview in #coToolBody");
}

win.CloReportManager.updateCloActionTaken("CLO2", "Faculty refined action taken.");
if (win.blueprint.clo_report.action_taken_by_clo.CLO2 !== "Faculty refined action taken.") {
  throw new Error("updateCloActionTaken did not update action_taken_by_clo");
}
if (win.blueprint.clo_report.actions_needed_by_clo.CLO2 !== "Faculty refined action taken.") {
  throw new Error("updateCloActionTaken did not mirror to actions_needed_by_clo for failed CLO");
}
if (win.blueprint.clo_report.auto_generated_by_clo.CLO2 !== false) {
  throw new Error("updateCloActionTaken did not mark auto_generated_by_clo[CLO2] = false");
}
console.log("JS_OK");
"""
        proc = subprocess.run(
            [node_bin, "-e", node_script, js_path],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f"Node test failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
        self.assertIn("JS_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
