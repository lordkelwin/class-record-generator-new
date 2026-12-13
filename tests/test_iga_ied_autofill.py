import io
import json
import os
import re
import tempfile
import unittest
from dataclasses import asdict
from unittest.mock import patch

import accdb_curriculum
import catalog_data
import courses_store
import models
import sample_syllabus
import syllabus_pdf_generator


class TestIgaIedAutofill(unittest.TestCase):
    def test_course_outcome_preserves_ied_across_from_dict_and_asdict(self):
        # Default is ""
        co_default = models.CourseOutcome(co_id="CLO1", description="Test")
        self.assertEqual(co_default.ied_level, "")
        self.assertEqual(co_default.ied, "")

        # Preserves ied_level and syncs ied
        bp = models.SyllabusBlueprint.from_dict({
            "metadata": {"course_code": "EE 211", "pgo_pi": "PGO a-a.1 [E]"},
            "course_outcomes": [
                {"co_id": "CLO1", "description": "D1", "iga_aligned": "IGA2", "ied_level": "e"},
                {"co_id": "CLO2", "description": "D2", "iga_aligned": "IGA5", "ied": "d"},
                {"co_id": "CLO3", "description": "D3"},
            ],
        })
        d = asdict(bp)
        self.assertEqual(d["course_outcomes"][0]["ied_level"], "E")
        self.assertEqual(d["course_outcomes"][0]["ied"], "E")
        self.assertEqual(d["course_outcomes"][1]["ied_level"], "D")
        self.assertEqual(d["course_outcomes"][1]["ied"], "D")
        self.assertEqual(d["course_outcomes"][2]["ied_level"], "")
        self.assertEqual(d["course_outcomes"][2]["ied"], "")
        self.assertEqual(d["metadata"]["pgo_pi"], "PGO a-a.1 [E]")

    def test_accdb_curriculum_no_duplicate_mappings(self):
        courses = accdb_curriculum.query_accdb_bsee_courses()
        ee211 = next(c for c in courses if c["code"] == "EE 211")
        pairs = [(m["pgo_id"], m["pi"], m["ied"]) for m in ee211["pgo_pi_mappings"]]
        self.assertEqual(len(pairs), len(set(pairs)), "pgo_pi_mappings must not contain duplicate entries")
        self.assertTrue(all(m.get("igas") for m in ee211["pgo_pi_mappings"]))
        self.assertTrue(all(m.get("ied") for m in ee211["pgo_pi_mappings"]))

    def test_generate_clos_from_mappings_and_string_all_igas_and_ieds(self):
        # 1. From structured mappings (multi-IGA e.g. "IGA1, IGA2" + IED "E")
        mappings = [
            {"pgo": "PGO c", "pgo_id": "c", "pi": "c.1", "ied": "E", "igas": "IGA1, IGA2"},
            {"pgo": "PGO e", "pgo_id": "e", "pi": "e.2", "ied": "D", "igas": "IGA5"},
        ]
        clos = sample_syllabus.generate_clos_from_pgo_pi("", program_code="EE", pgo_pi_mappings=mappings)
        self.assertEqual(len(clos), 2)
        self.assertEqual(clos[0].iga_aligned, "IGA1, IGA2")
        self.assertEqual(clos[0].ied_level, "E")
        self.assertEqual(clos[0].ied, "E")
        self.assertEqual(clos[1].iga_aligned, "IGA5")
        self.assertEqual(clos[1].ied_level, "D")

        # 2. From comma-separated pgo_pi string & ABE PGO7-PI1 format
        clos_bes = sample_syllabus.generate_clos_from_pgo_pi("PGO-d-d.1 [I], PGO-g-g.3 [I]", program_code="EE")
        self.assertEqual(len(clos_bes), 2)
        self.assertEqual(clos_bes[0].ied_level, "I")
        self.assertEqual(clos_bes[1].ied_level, "I")

        clos_abe = sample_syllabus.generate_clos_from_pgo_pi("PGO7-PI1 [I]", program_code="ABE")
        self.assertEqual(len(clos_abe), 1)
        self.assertEqual(clos_abe[0].program_outcomes, "PGO7")
        self.assertIn("7.1", clos_abe[0].performance_indicator)
        self.assertEqual(clos_abe[0].ied_level, "I")
        self.assertTrue(clos_abe[0].iga_aligned)

    def test_create_course_in_temp_dir_mocked_db_autofills_iga_and_ied(self):
        ee_courses = accdb_curriculum.query_accdb_bsee_courses()
        ee411 = next(c for c in ee_courses if c["code"] == "EE 411")
        with tempfile.TemporaryDirectory() as tmpdir, \
             patch.object(courses_store, "COURSES_BASE_DIR", tmpdir), \
             patch("db_persistence.save_course_to_db", return_value=True), \
             patch("db_persistence.load_course_from_db", return_value=None):
            doc = courses_store.create_course(
                username="test_user",
                course_code="EE 411",
                course_title="Electrical Apparatus and Devices",
                from_catalog=True,
                catalog_course_data=ee411,
                programs=["EE"],
            )
            clos = doc["blueprint"]["course_outcomes"]
            self.assertGreaterEqual(len(clos), 4)
            # EE 411 c.1 has IGA1, IGA2 and E; e.2 has IGA5 and D
            self.assertEqual(clos[0]["iga_aligned"], "IGA1, IGA2")
            self.assertEqual(clos[0]["ied_level"], "E")
            self.assertEqual(clos[1]["iga_aligned"], "IGA5")
            self.assertEqual(clos[1]["ied_level"], "D")

    def test_syllabus_pdf_export_preserves_iga_and_ied(self):
        bp = sample_syllabus.get_blank_blueprint(
            course_code="EE 411",
            course_title="Electrical Systems Design",
            course_outcomes=[
                models.CourseOutcome(
                    co_id="CLO1",
                    description="Design electrical systems with constraints.",
                    program_outcomes="PGO c",
                    graduate_outcome_desc="c) Design a system...",
                    performance_indicator="c.1. Develop an engineering solution...",
                    iga_aligned="IGA1, IGA2",
                    ied_level="E",
                ),
                models.CourseOutcome(
                    co_id="CLO2",
                    description="Solve discipline-specific problems.",
                    program_outcomes="PGO e",
                    graduate_outcome_desc="e) Identify, formulate...",
                    performance_indicator="e.2. Apply concepts...",
                    iga_aligned="IGA5",
                    ied_level="D",
                ),
            ],
        )
        pdf_bytes = syllabus_pdf_generator.generate_usep_syllabus_pdf(bp, {"owner": "test", "blueprint": bp.to_dict()})
        self.assertGreater(len(pdf_bytes), 10000)

        # Inspect extracted PDF text to confirm IGA and I-E-D columns & values are present
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(pdf_bytes))
        full_text = "\n".join(page.extract_text() or "" for page in reader.pages)
        self.assertIn("I-E-D", full_text)
        self.assertIn("IGA1, IGA2", full_text)
        self.assertIn("IGA5", full_text)

    def test_frontend_js_autofill_respects_custom_overrides_and_updates_on_switches(self):
        import subprocess
        html_path = os.path.join(os.path.dirname(__file__), "..", "templates", "index.html")
        with open(html_path, encoding="utf-8") as f:
            html = f.read()
        scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
        script = max(scripts, key=len)

        # Extract _findCatalogCourseByCode and the pure curriculum/CLO helper functions from templates/index.html
        fc_start = script.index("function _findCatalogCourseByCode(")
        fc_end = script.index("function renderBasicDetailsPgoPiBadges(")
        fc_chunk = script[fc_start:fc_end]

        start_marker = "function getActiveProgramStructure()"
        end_marker = "function removeCourseOutcome(idx)"
        s_idx = script.index(start_marker)
        e_idx = script.index(end_marker)
        chunk = fc_chunk + "\n" + script[s_idx:e_idx]

        cat = catalog_data.get_full_catalog()
        ee211 = next(c for c in cat["colleges"][0]["departments"][0]["courses"] if c["code"] == "EE 211")
        ee411 = next(c for c in cat["colleges"][0]["departments"][0]["courses"] if c["code"] == "EE 411")
        mini_catalog = {
            "colleges": [{
                "college": "COLLEGE OF ENGINEERING",
                "departments": [{
                    "department": "Department of Electrical Engineering",
                    "program_code": "EE",
                    "program_name": "Bachelor of Science in Electrical Engineering",
                    "courses": [ee211, ee411],
                }],
            }],
            "program_structures": {"EE": cat["program_structures"]["EE"]},
            "iga_catalog": cat["iga_catalog"],
        }

        node_harness = f"""
const assert = require('assert');
const catalogData = {json.dumps(mini_catalog)};
let blueprint = null;
let currentCourseId = null;
function escapeHtml(s) {{ return String(s ?? ''); }}
function queueAutoSave() {{}}
function renderCategories() {{}}
function renderLiveGradebookAndReports() {{}}
function renderSyllabusAssessmentActivitiesTable() {{}}
function renderLearningPlanTable() {{}}
function renderBasicDetailsPgoPiBadges() {{}}
function showLiveToast() {{}}
const _elems = {{
  coTableBody: {{ innerHTML: '' }},
  meta_iga_framework: {{ value: 'new_5_igas' }},
  programStructureRefPanel: {{ style: {{ display: 'none' }} }},
}};
const document = {{ getElementById: (id) => _elems[id] || null }};
{chunk}

// 1. Load course with empty iga_aligned & empty ied_level on CLO1, and custom override on CLO2
blueprint = {{
  metadata: {{ college: 'COLLEGE OF ENGINEERING', department: 'Department of Electrical Engineering', program_code: 'EE', course_code: 'EE 211', iga_framework: 'new_5_igas' }},
  course_outcomes: [
    {{ co_id: 'CLO1', description: 'Desc 1', program_outcomes: 'PGO a', performance_indicator: 'a.3. Apply principles in physical sciences to solve engineering problems.', iga_aligned: '', ied_level: '', ied: '' }},
    {{ co_id: 'CLO2', description: 'Custom Desc', program_outcomes: 'PGO e', performance_indicator: 'e.2. Apply concepts, theories, and principles in solving engineering problem(s).', iga_aligned: 'IGA1, IGA5', ied_level: 'D', ied: 'D' }},
  ]
}};
renderCourseOutcomes();
assert.strictEqual(blueprint.course_outcomes[0].iga_aligned, 'IGA4', 'Empty IGA should auto-fill from EE 211 a.3');
assert.strictEqual(blueprint.course_outcomes[0].ied_level, 'E', 'Empty IED should auto-fill from EE 211 a.3');
assert.strictEqual(blueprint.course_outcomes[1].iga_aligned, 'IGA1, IGA5', 'Saved custom IGA override must be preserved');
assert.strictEqual(blueprint.course_outcomes[1].ied_level, 'D', 'Saved custom IED override must be preserved');

// 2. Switching PI updates IGA & IED defaults
onCloPiChange(0, 'a.1. Apply concepts in mathematics to solve engineering problems.');
assert.strictEqual(blueprint.course_outcomes[0].iga_aligned, 'IGA2');
assert.strictEqual(blueprint.course_outcomes[0].ied_level, 'E');

// 3. Switching PGO on EE 411 updates IGA & IED defaults
blueprint.metadata.course_code = 'EE 411';
onCloPoChange(0, 'PGO c');
assert.strictEqual(blueprint.course_outcomes[0].iga_aligned, 'IGA1, IGA2');
assert.strictEqual(blueprint.course_outcomes[0].ied_level, 'E');

// 4. Adding CLO picks next unused mapping and auto-fills IGA & IED
addCourseOutcome();
assert.strictEqual(blueprint.course_outcomes.length, 3);
assert.ok(blueprint.course_outcomes[2].iga_aligned, 'New CLO must have IGA auto-filled');
assert.ok(blueprint.course_outcomes[2].ied_level, 'New CLO must have IED auto-filled');

// 5. Switching course with placeholder CLOs rebuilds CLOs with full IGA + IED
blueprint.course_outcomes = [{{ co_id: 'CLO1', description: '', program_outcomes: '', performance_indicator: '', iga_aligned: '', ied_level: '' }}];
syncClosToActiveProgramStructure({json.dumps(ee411["pgo_pi"])}, {json.dumps(ee411["pgo_pi_mappings"])}, {{ overwriteCourseDefaults: true }});
assert.strictEqual(blueprint.course_outcomes.length, 5);
assert.strictEqual(blueprint.course_outcomes[0].iga_aligned, 'IGA1, IGA2');
assert.strictEqual(blueprint.course_outcomes[0].ied_level, 'E');
assert.strictEqual(blueprint.course_outcomes[1].iga_aligned, 'IGA5');
assert.strictEqual(blueprint.course_outcomes[1].ied_level, 'D');
console.log('NODE_HARNESS_OK');
"""
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
            tf.write(node_harness)
            js_path = tf.name
        try:
            res = subprocess.run(["node", js_path], capture_output=True, text=True, check=True)
            self.assertIn("NODE_HARNESS_OK", res.stdout)
        finally:
            if os.path.exists(js_path):
                os.remove(js_path)


if __name__ == "__main__":
    unittest.main()
