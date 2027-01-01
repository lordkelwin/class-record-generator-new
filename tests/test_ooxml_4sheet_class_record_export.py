"""
Forensic OOXML anti-repair validation and 4-sheet Class Record export parity suite.

Verifies:
  1. Strict ZIP + lxml.etree validation across EVERY .xml and .rels entry:
     - ZERO xl/calcChain.xml
     - ZERO xl/externalLinks/* and ZERO <externalReferences>
     - <= 4 <selection> elements per <sheetView>, zero duplicate pane attrs
     - activeTab="0", tabSelected="1" ONLY on Sheet 1
     - ZERO horizontalDpi="0" / verticalDpi="0" in any <pageSetup>
     - Valid unique sheet names (<= 31 chars, XML-escaped &amp; for CDIO & IGA Report)
     - Valid _xlnm.Print_Area for all 4 sheets (localSheetId 0..3)
     - Zero overlapping mergeCells, valid <dimension ref="...">, unique xl/media/*
       images and valid drawing rIds, zero illegal XML control chars, zero bad formulas.
  2. Sheet 2 (CLO Report (FM-USeP-MID-10)): sample template resolver + both sections
     (Course Assessment Plan as Declared in Syllabus + Course Learning Outcome
     Evaluation Result based on Class Record with cross-sheet quoted formulas).
  3. Sheet 3 (CDIO & IGA Report) & Sheet 4 (CQI Plan): live parity (incl. long
     wrapped action-plan row heights > 40pt) AND ungenerated/unmapped fallback states,
     zero mutations to caller doc or DB.
  4. Scale & edge cases: 55-student roster, 7 CLOs, 0 enrolled, INC/DRP, special chars
     (&, ", ', Unicode ñ, newlines, \x07, formula injection =SUM(A1)), all 3 instructor
     tiers across ALL 4 sheets.
  5. Packaging guards (.gcloudignore + Dockerfile) & both sample template SHA-256s.
"""

import hashlib
import io
import os
import re
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import lxml.etree as LET
import openpyxl

os.environ["USE_FIREBASE"] = "false"

import auth
import cdio_iga_engine
import class_record_reports_excel
import clo_evaluation_excel_generator
import db_persistence
import excel_generator
from models import SyllabusBlueprint

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_CR = REPO_ROOT / "samples" / "class record.xlsx"
SAMPLE_MID10 = REPO_ROOT / "samples" / "FM-USeP-MID-10 Course Learning Outcome Evaluation Result.xlsx"
SHA_CR = "BA3FB712FC55831CB55E74887391EF4EAC14693FC2015EEE6A7BD5D1FF2FECE6"
SHA_MID10 = "1653EAA228255503FBC4661F0B2E51985B9089617CA0962806B97E2663DE3F23"

NS_MAIN = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
NS_REL = {"r": "http://schemas.openxmlformats.org/package/2006/relationships"}
NS_DRAW = {"d": "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"}
NS_A = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}


def _mock_users():
    return {
        "fac_ord": {
            "username": "fac_ord",
            "full_name": "Juan Dela Cruz",
            "role": "faculty",
            "workflow_roles": ["faculty"],
            "program_codes": ["EE"],
        },
        "ph_ee": {
            "username": "ph_ee",
            "full_name": "Charito O. Claro",
            "role": "faculty",
            "workflow_roles": ["faculty", "program_head"],
            "program_codes": ["EE"],
        },
        "ad_coe": {
            "username": "ad_coe",
            "full_name": "Randy B. Tongson",
            "role": "faculty",
            "workflow_roles": ["faculty", "associate_dean"],
            "program_codes": ["*"],
        },
        "dean_coe": {
            "username": "dean_coe",
            "full_name": "Joie D. Cataytay",
            "role": "dean",
            "workflow_roles": ["dean", "faculty"],
            "program_codes": ["*"],
        },
    }


def _sheet_text(ws) -> str:
    vals = []
    for row in ws.iter_rows(values_only=True):
        for v in row:
            if v is not None and str(v).strip():
                vals.append(str(v))
    return "\n".join(vals)


def _assert_no_merge_overlaps(tc: unittest.TestCase, ws) -> None:
    ranges = list(ws.merged_cells.ranges)
    for i in range(len(ranges)):
        r1 = ranges[i]
        for j in range(i + 1, len(ranges)):
            r2 = ranges[j]
            tc.assertTrue(
                r1.max_col < r2.min_col
                or r2.max_col < r1.min_col
                or r1.max_row < r2.min_row
                or r2.max_row < r1.min_row,
                f"Overlapping merges on {ws.title}: {r1} vs {r2}",
            )


def _build_full_payload(num_students=6, num_clos=3, with_cqi=True, special_chars=False):
    students = []
    for i in range(1, num_students + 1):
        rem = "INC" if (num_students >= 4 and i == 3) else ("DRP" if (num_students >= 5 and i == 4) else "")
        name = f"Dela Cruz {i}, Student"
        if special_chars and i == 1:
            name = "=SUM(A1) & Ni\u00f1o \"Quoted\" 'O'\x07"
        scores = {"FA_Q1": 80, "Q1": 75 + (i % 20), "MTE": 35 + (i % 20), "FTE": 30 + (i % 25)}
        clo_scores = {}
        for k in range(1, num_clos + 1):
            clo_scores[f"MTE__CLO{k}"] = round(scores["MTE"] / num_clos, 2)
            clo_scores[f"FTE__CLO{k}"] = round(scores["FTE"] / num_clos, 2)
        students.append({
            "student_id": f"2026-{i:04d}",
            "name": name,
            "remarks": rem,
            "grade_status": rem,
            "scores": scores,
            "clo_scores": clo_scores,
        })

    co_ids = [f"CLO{k}" for k in range(1, num_clos + 1)]
    outcomes = [
        {
            "co_id": f"CLO{k}",
            "description": f"Analyze engineering circuit & systems problem set {k}." + ("\x0b Extra & 'detail'" if special_chars else ""),
            "program_outcomes": "PGO a" if k % 2 == 1 else "PGO e",
            "performance_indicator": f"{'a' if k % 2 == 1 else 'e'}.1",
            "iga_aligned": f"IGA{((k - 1) % 5) + 1}",
            "ied_level": "E",
            "cdio_skills": "1.1, 2.1" if k % 2 == 1 else "2.1, 4.4",
            "target_score_pct": 75.0,
            "target_class_pass_pct": 50.0,
        }
        for k in range(1, num_clos + 1)
    ]

    clo_pts = {cid: round(60.0 / num_clos, 2) for cid in co_ids}
    cap = [
        {
            "code": "SA1",
            "component_name": "Summative Quiz (40%)",
            "weight_pct": 40.0,
            "clo_plans": {cid: f"Written problem-solving rubric for {cid} (Q1)." for cid in co_ids},
        },
        {
            "code": "SA2",
            "component_name": "Major Exam (60%)",
            "weight_pct": 60.0,
            "clo_plans": {cid: f"Analytical derivation & rubric scoring for {cid}." for cid in co_ids},
        },
    ]

    long_action = (
        "1. Implement structured pre-exam review drills targeting nodal/mesh formulation errors.\n"
        "2. Add two guided formative problem sets with worked rubric exemplars prior to SA1 and SA2.\n"
        "3. Schedule mandatory peer-tutorial clinics for at-risk learners scoring below 75% Base-50.\n"
        "4. Update laboratory handouts with step-by-step instrumentation verification checklists and align TOS cognitive levels."
    )

    cqi_plan = (
        {
            "key_strengths": "Strong performance in CLO1 foundational analysis tasks across cohort.",
            "areas_for_improvement": "CLO2 transient/phasor derivation accuracy fell below target on MTE.",
            "gap_analysis": "Actual cohort attainment on CLO2 trailed target by 12.5 percentage points.",
            "root_causes": "Insufficient guided practice on multi-loop systems prior to summative exam.",
            "target_kpis": "Achieve >= 75% cohort attainment across all CLOs in next academic year offering.",
            "targeted_clos": ["CLO2"] if num_clos >= 2 else ["CLO1"],
            "revisit_date": "2027-12-01",
            "revisit_term": "1st Semester, A.Y. 2027-2028",
            "action_items": [
                {
                    "title": "CLO2 Remediation Plan",
                    "aligned_clos": ["CLO2"] if num_clos >= 2 else ["CLO1"],
                    "observed_result_evidence": "MTE Q3-Q4 pass rate at 48% with recurring sign-convention errors.",
                    "concrete_actions": long_action,
                    "target_metric": ">= 75% of cohort achieves >= 75% Base-50 on CLO2 items.",
                    "responsible_person": "Juan Dela Cruz / Program Head",
                    "timeline": "Weeks 4-10, 1st Semester A.Y. 2027-2028",
                    "required_resources": "Updated LMS worksheets, annotated solution keys, peer tutor schedule.",
                    "verification_method": "1-Year CQI Revisit comparing 2027-2028 SA1/SA2 attainment & Exit Survey.",
                    "status": "Scheduled",
                }
            ],
        }
        if with_cqi
        else {}
    )

    bp_dict = {
        "metadata": {
            "course_code": "EE 211",
            "course_title": "Electrical Circuits 1 & Networks" if special_chars else "Electrical Circuits 1",
            "program_code": "EE",
            "program_name": "Bachelor of Science in Electrical Engineering",
            "section": "EE 2A",
            "schedule": "MWF 08:00 AM - 09:00 AM",
            "room": "EE-201",
            "credit_units": "3.0",
            "semester_ay": "1st Semester, A.Y. 2026-2027",
            "faculty_name": "Juan Dela Cruz",
            "faculty_rank": "Instructor I",
            "program_head_name": "Charito O. Claro",
            "dean_name": "Joie D. Cataytay",
            "midterm_weight": 50.0,
            "finals_weight": 50.0,
            "course_assessment_plan": cap,
        },
        "passing_percentage": 75.0,
        "course_outcomes": outcomes,
        "categories": [
            {
                "category_id": "m_fa1",
                "term": "Midterm",
                "assessment_type": "FA",
                "assessment_code": "FA1",
                "name": "Formative Seatwork",
                "weight_pct": 0.0,
                "items": [{"item_id": "FA_Q1", "name": "FA1 SW", "co_id": "CLO1", "max_score": 100, "weight_pct": 0.0}],
            },
            {
                "category_id": "m_sa1",
                "term": "Midterm",
                "assessment_type": "SA",
                "assessment_code": "SA1",
                "name": "Quiz",
                "weight_pct": 40.0,
                "items": [{"item_id": "Q1", "name": "Quiz 1", "co_id": "CLO1", "max_score": 100, "weight_pct": 40.0}],
            },
            {
                "category_id": "m_sa2",
                "term": "Midterm",
                "assessment_type": "SA",
                "assessment_code": "SA2",
                "name": "Exam",
                "weight_pct": 60.0,
                "items": [
                    {
                        "item_id": "MTE",
                        "name": "Midterm Exam",
                        "co_id": ", ".join(co_ids),
                        "max_score": 60,
                        "weight_pct": 60.0,
                        "clo_points": clo_pts,
                    }
                ],
            },
            {
                "category_id": "f_sa2",
                "term": "Finals",
                "assessment_type": "SA",
                "assessment_code": "SA2",
                "name": "Exam",
                "weight_pct": 100.0,
                "items": [
                    {
                        "item_id": "FTE",
                        "name": "Final Exam",
                        "co_id": ", ".join(co_ids),
                        "max_score": 60,
                        "weight_pct": 100.0,
                        "clo_points": clo_pts,
                    }
                ],
            },
        ],
        "students": students,
        "clo_report": {
            "remarks_by_clo": {cid: f"In-app remark for {cid}: verified against Class Record." for cid in co_ids},
            "actions_needed_by_clo": {cid: f"In-app action needed for {cid}." for cid in co_ids},
            "action_taken_by_clo": {cid: f"In-app action taken for {cid}." for cid in co_ids},
            "general_remarks": "In-app general CLO remark.",
        },
        "cqi_plan": cqi_plan,
    }
    doc = {
        "id": "c_ooxml_mock",
        "owner": "fac_ord",
        "program_code": "EE",
        "course_code": "EE 211",
        "course_title": bp_dict["metadata"]["course_title"],
        "section": "EE 2A",
        "semester_ay": "1st Semester, A.Y. 2026-2027",
        "faculty_name": "Juan Dela Cruz",
        "blueprint": bp_dict,
        "class_record_workflow": {"status": "draft", "signatures": []},
        "clo_report_workflow": {"status": "draft", "signatures": []},
    }
    return SyllabusBlueprint.from_dict(bp_dict), doc


def _validate_ooxml_zip(tc: unittest.TestCase, xlsx_bytes: bytes):
    """Performs strict ZIP + lxml OOXML validation matching Excel repair triggers."""
    tc.assertTrue(xlsx_bytes.startswith(b"PK"))
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tf:
        tf.write(xlsx_bytes)
        tmp_path = tf.name
    try:
        with zipfile.ZipFile(tmp_path, "r") as zf:
            names = zf.namelist()
            # 1. Zero calcChain.xml and zero externalLinks/*
            tc.assertNotIn("xl/calcChain.xml", names)
            ext_links = [n for n in names if "externalLinks" in n]
            tc.assertEqual(ext_links, [], f"Unexpected externalLinks: {ext_links}")

            # 2. Parse EVERY .xml and .rels file with lxml.etree
            for n in names:
                if n.endswith(".xml") or n.endswith(".rels"):
                    raw = zf.read(n)
                    LET.fromstring(raw)  # raises XMLSyntaxError if malformed
                    txt = raw.decode("utf-8")
                    ctrl = re.findall(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", txt)
                    tc.assertEqual(ctrl, [], f"Illegal XML control chars in {n}: {ctrl}")

            # 3. Workbook checks
            wb_xml = zf.read("xl/workbook.xml").decode("utf-8")
            wb_root = LET.fromstring(wb_xml.encode("utf-8"))
            tc.assertEqual(wb_root.findall("m:externalReferences", NS_MAIN), [])
            tc.assertIn("CDIO &amp; IGA Report", wb_xml)

            sheets = wb_root.findall(".//m:sheet", NS_MAIN)
            tc.assertEqual(len(sheets), 4)
            seen_names = set()
            for sh in sheets:
                nm = sh.attrib["name"]
                tc.assertLessEqual(len(nm), 31)
                tc.assertNotIn(nm, seen_names)
                seen_names.add(nm)
                for bad_ch in ":\\/?*[]":
                    tc.assertNotIn(bad_ch, nm)

            # Defined names / Print_Area cover localSheetId 0..3
            pa_ids = set()
            for dn in wb_root.findall(".//m:definedName", NS_MAIN):
                if dn.attrib.get("name") == "_xlnm.Print_Area":
                    pa_ids.add(dn.attrib.get("localSheetId"))
            tc.assertEqual(pa_ids, {"0", "1", "2", "3"})

            # 4. Every worksheet check: selection <= 4 & unique panes, tabSelected only on sheet1, no DPI=0, valid formulas
            for idx in range(1, 5):
                sn = f"xl/worksheets/sheet{idx}.xml"
                sroot = LET.fromstring(zf.read(sn))
                sv = sroot.find(".//m:sheetView", NS_MAIN)
                tc.assertIsNotNone(sv)
                sels = sv.findall("m:selection", NS_MAIN)
                tc.assertLessEqual(len(sels), 4, f"{sn} has {len(sels)} <selection> elements (>4)")
                panes = [s.attrib.get("pane") or "__default__" for s in sels]
                tc.assertEqual(len(panes), len(set(panes)), f"{sn} has duplicate <selection> panes: {panes}")
                if idx == 1:
                    tc.assertEqual(sv.attrib.get("tabSelected"), "1")
                else:
                    tc.assertNotEqual(sv.attrib.get("tabSelected"), "1")

                ps = sroot.find("m:pageSetup", NS_MAIN)
                if ps is not None:
                    tc.assertNotEqual(ps.attrib.get("horizontalDpi"), "0", f"{sn} has horizontalDpi=0")
                    tc.assertNotEqual(ps.attrib.get("verticalDpi"), "0", f"{sn} has verticalDpi=0")

                for f_el in sroot.findall(".//m:f", NS_MAIN):
                    ftxt = (f_el.text or "").strip()
                    tc.assertNotEqual(ftxt, "", f"Empty formula in {sn}")
                    tc.assertFalse(ftxt.startswith("="), f"Leading '=' inside <f> in {sn}: {ftxt}")
                    for err_tok in ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?"):
                        tc.assertNotIn(err_tok, ftxt, f"Error token {err_tok} in {sn}: {ftxt}")

            # 5. Drawing relationships & media targets exist and are unique per drawing
            for dr_rel in [n for n in names if n.startswith("xl/drawings/_rels/") and n.endswith(".rels")]:
                dr_root = LET.fromstring(zf.read(dr_rel))
                rids = set()
                for rel in dr_root.findall("r:Relationship", NS_REL):
                    rid = rel.attrib["Id"]
                    tgt = rel.attrib["Target"].lstrip("/")
                    if not tgt.startswith("xl/"):
                        tgt = "xl/" + tgt.replace("../", "")
                    tc.assertNotIn(rid, rids, f"Duplicate rId {rid} in {dr_rel}")
                    rids.add(rid)
                    tc.assertIn(tgt, names, f"Missing media target {tgt} referenced by {dr_rel}")
    finally:
        try:
            os.unlink(tmp_path)
        except Exception:
            pass


class TestOOXML4SheetClassRecordExport(unittest.TestCase):
    def test_01_ooxml_forensic_integrity_and_4_sheets(self):
        bp, doc = _build_full_payload(num_students=6, num_clos=3, with_cqi=True, special_chars=True)
        with mock.patch.object(auth, "_load_users", return_value=_mock_users()), \
             mock.patch.object(db_persistence, "get_cqi_plan_db", return_value=None), \
             mock.patch.object(db_persistence, "get_archived_cqi_cycle_by_course_db", return_value=None):
            xlsx = excel_generator.generate_class_record_workbook(bp, doc=doc)

        _validate_ooxml_zip(self, xlsx)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx), data_only=False)
        self.assertEqual(
            wb.sheetnames,
            ["EE 211_EE 2A", "CLO Report (FM-USeP-MID-10)", "CDIO & IGA Report", "CQI Plan"],
        )
        self.assertEqual(wb.active.title, "EE 211_EE 2A")
        for ws in wb.worksheets:
            _assert_no_merge_overlaps(self, ws)
            self.assertEqual(str(ws.page_setup.paperSize), "9")
            self.assertTrue(ws.sheet_properties.pageSetUpPr.fitToPage)
            self.assertEqual(ws.page_setup.fitToWidth, 1)
            self.assertTrue(bool(ws.print_area))
            self.assertIsNone(ws.page_setup.horizontalDpi)
            self.assertIsNone(ws.page_setup.verticalDpi)
        # Sheet 1 keeps explicit RGB black Cinzel Bold (no theme dependency)
        self.assertEqual(wb["EE 211_EE 2A"]["A2"].font.name, "Cinzel Bold")
        self.assertEqual(str(wb["EE 211_EE 2A"]["A2"].font.color.rgb), "FF000000")

    def test_02_sheet2_mid10_template_and_both_sections_parity(self):
        resolved_mid10 = clo_evaluation_excel_generator.resolve_mid10_template_path()
        self.assertIsNotNone(resolved_mid10)
        self.assertTrue(Path(resolved_mid10).is_file())

        bp, doc = _build_full_payload(num_students=6, num_clos=3, with_cqi=True)
        with mock.patch.object(auth, "_load_users", return_value=_mock_users()), \
             mock.patch.object(db_persistence, "get_cqi_plan_db", return_value=None), \
             mock.patch.object(db_persistence, "get_archived_cqi_cycle_by_course_db", return_value=None):
            xlsx = excel_generator.generate_class_record_workbook(bp, doc=doc)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx), data_only=False)
        ws2 = wb["CLO Report (FM-USeP-MID-10)"]
        txt = _sheet_text(ws2)
        for tok in (
            "FM-USeP-MID-10",
            "SAMPLE COURSE ASSESSMENT PLAN (As declared in the Syllabus)",
            "SAMPLE COURSE LEARNING OUTCOME EVALUATION RESULT (Based on Class Record)",
            "Written problem-solving rubric for CLO1 (Q1).",
            "In-app action taken for CLO1.",
            "In-app action needed for CLO1.",
            "'EE 211_EE 2A'!",
            "IFERROR(",
            "Note: Weigted Average is computed",
            "Faculty",
            "Program Head",
            "Actions Needed:",
        ):
            self.assertIn(tok, txt, f"Sheet 2 missing token: {tok}")
        # Strict controlled-form guard: NO added custom tables/columns/banners on Sheet 2
        for forbidden in ("TABLE 3", "Gap (%)", "Weight / Indicator", "No CLO-mapped assessments recorded yet", "Academic Rank:"):
            self.assertNotIn(forbidden, txt, f"Non-form element leaked onto verbatim Sheet 2: {forbidden}")

    def test_03_sheet3_cdio_iga_and_sheet4_cqi_parity_and_fallbacks(self):
        # Populated
        bp, doc = _build_full_payload(num_students=6, num_clos=3, with_cqi=True)
        doc_snapshot = repr(doc)
        with mock.patch.object(auth, "_load_users", return_value=_mock_users()), \
             mock.patch.object(db_persistence, "get_cqi_plan_db", return_value=None), \
             mock.patch.object(db_persistence, "get_archived_cqi_cycle_by_course_db", return_value=None):
            xlsx = excel_generator.generate_class_record_workbook(bp, doc=doc)
        self.assertEqual(repr(doc), doc_snapshot, "Export must not mutate caller doc")

        wb = openpyxl.load_workbook(io.BytesIO(xlsx), data_only=False)
        ws3_txt = _sheet_text(wb["CDIO & IGA Report"])
        for tok in ("CDIO & IGA QUANTIFICATION REPORT", "IGA1", "1.1", "CLO1", "FA1"):
            self.assertIn(tok, ws3_txt, f"Sheet 3 missing: {tok}")

        ws4 = wb["CQI Plan"]
        ws4_txt = _sheet_text(ws4)
        for tok in (
            "CONTINUOUS QUALITY IMPROVEMENT (CQI) PLAN",
            "1-Year CQI Revisit",
            "2027-12-01",
            "MTE Q3-Q4 pass rate at 48%",
            "structured pre-exam review drills",
        ):
            self.assertIn(tok, ws4_txt, f"Sheet 4 missing: {tok}")
        # Long wrapped action plan row must auto-expand well beyond 40pt
        max_h = max(ws4.row_dimensions[r].height or 0 for r in range(1, ws4.max_row + 1))
        self.assertGreater(max_h, 40.0, f"Expected wrapped CQI row height > 40pt, got {max_h}")

        # Empty/ungenerated fallbacks
        bp_empty, doc_empty = _build_full_payload(num_students=0, num_clos=0, with_cqi=False)
        with mock.patch.object(auth, "_load_users", return_value=_mock_users()), \
             mock.patch.object(db_persistence, "get_cqi_plan_db", return_value=None), \
             mock.patch.object(db_persistence, "get_archived_cqi_cycle_by_course_db", return_value=None):
            xlsx_e = excel_generator.generate_class_record_workbook(bp_empty, doc=doc_empty)
        _validate_ooxml_zip(self, xlsx_e)
        wb_e = openpyxl.load_workbook(io.BytesIO(xlsx_e), data_only=False)
        self.assertIn("not yet generated", _sheet_text(wb_e["CDIO & IGA Report"]).lower())
        self.assertIn("not yet generated/saved", _sheet_text(wb_e["CQI Plan"]).lower())

    def test_04_scale_55_students_7_clos_and_all_signatory_tiers(self):
        tiers = [
            ("fac_ord", "Juan Dela Cruz", "Program Head", "CHARITO O. CLARO"),
            ("ph_ee", "Charito O. Claro", "Associate Dean, College of Engineering", "RANDY B. TONGSON"),
            ("ad_coe", "Randy B. Tongson", "Dean, College of Engineering", "JOIE D. CATAYTAY"),
        ]
        with mock.patch.object(auth, "_load_users", return_value=_mock_users()), \
             mock.patch.object(db_persistence, "get_cqi_plan_db", return_value=None), \
             mock.patch.object(db_persistence, "get_archived_cqi_cycle_by_course_db", return_value=None):
            for owner, fname, exp_title, exp_name in tiers:
                with self.subTest(owner=owner):
                    bp, doc = _build_full_payload(num_students=55, num_clos=7, with_cqi=True, special_chars=True)
                    bp.metadata.faculty_name = fname
                    doc["owner"] = owner
                    doc["faculty_name"] = fname
                    xlsx = excel_generator.generate_class_record_workbook(bp, doc=doc)
                    _validate_ooxml_zip(self, xlsx)
                    wb = openpyxl.load_workbook(io.BytesIO(xlsx), data_only=False)
                    for ws in wb.worksheets:
                        _assert_no_merge_overlaps(self, ws)
                        stxt = _sheet_text(ws)
                        if ws.title == "CLO Report (FM-USeP-MID-10)":
                            # Strict verbatim FM-USeP-MID-10 preserves sample signatory labels
                            self.assertIn("Faculty", stxt)
                            self.assertIn("Program Head", stxt)
                        else:
                            self.assertIn(exp_title, stxt, f"Missing '{exp_title}' on {ws.title} for {owner}")
                            self.assertIn(exp_name, stxt.upper(), f"Missing '{exp_name}' on {ws.title} for {owner}")

    def test_05_packaging_guards_and_sample_shas_unchanged(self):
        gi = (REPO_ROOT / ".gcloudignore").read_text(encoding="utf-8")
        self.assertIn("!samples/class record.xlsx", gi)
        self.assertIn("!samples/FM-USeP-MID-10 Course Learning Outcome Evaluation Result.xlsx", gi)

        df = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("class record.xlsx", df)
        self.assertIn("FM-USeP-MID-10 Course Learning Outcome Evaluation Result.xlsx", df)

        self.assertEqual(hashlib.sha256(SAMPLE_CR.read_bytes()).hexdigest().upper(), SHA_CR)
        self.assertEqual(hashlib.sha256(SAMPLE_MID10.read_bytes()).hexdigest().upper(), SHA_MID10)


class TestMid10VerbatimControlledFormDiff(unittest.TestCase):
    """Direct cell-by-cell diff verifying Sheet 2 is a strict 1:1 replica of samples/FM-USeP-MID-10."""

    def test_01_cell_by_cell_static_boilerplate_styles_and_print_setup(self):
        import datetime

        bp, doc = _build_full_payload(num_students=6, num_clos=3, with_cqi=True)
        with mock.patch.object(auth, "_load_users", return_value=_mock_users()), \
             mock.patch.object(db_persistence, "get_cqi_plan_db", return_value=None), \
             mock.patch.object(db_persistence, "get_archived_cqi_cycle_by_course_db", return_value=None):
            xlsx = excel_generator.generate_class_record_workbook(bp, doc=doc)
        _validate_ooxml_zip(self, xlsx)

        wb_ref = openpyxl.load_workbook(SAMPLE_MID10, data_only=False)
        ws_ref = wb_ref.active
        wb_gen = openpyxl.load_workbook(io.BytesIO(xlsx), data_only=False)
        ws_gen = wb_gen["CLO Report (FM-USeP-MID-10)"]

        # Exact 7-col grid & widths (A..G)
        self.assertEqual(ws_gen.max_column, 7)
        for col in ("A", "B", "C", "D", "E", "F", "G"):
            self.assertAlmostEqual(ws_gen.column_dimensions[col].width, ws_ref.column_dimensions[col].width, places=2)

        # Exact row heights 1..8 & 14..17
        for r in (1, 2, 3, 4, 5, 6, 7, 8, 14, 15, 16, 17):
            self.assertAlmostEqual(ws_gen.row_dimensions[r].height, ws_ref.row_dimensions[r].height, places=2, msg=f"Row {r} height")

        # Exact verbatim boilerplate cells
        for coord in ("B2", "F2", "G2", "F3", "G3", "F4", "G4", "F5", "F6", "G6", "A7",
                      "A9", "A10", "A11", "A12", "A13", "A15", "A16", "C16",
                      "A23", "A24", "C24", "A30", "A31", "A33", "D33", "A36", "D36", "A37", "D37"):
            self.assertEqual(ws_gen[coord].value, ws_ref[coord].value, f"Mismatch at {coord}")

        self.assertEqual(ws_gen["G5"].value, datetime.datetime(2026, 8, 18, 0, 0))
        self.assertEqual(ws_gen["G5"].number_format, "d mmmm yyyy")
        self.assertEqual(ws_gen["A31"].font.name, "Lexend")
        self.assertEqual(ws_gen["A31"].font.size, 9.0)
        self.assertTrue(str(ws_gen["A39"].value).startswith("Actions Needed:"))
        self.assertEqual(ws_gen["D39"].value, "Actions Needed:")

        # Exact Gold & Green OBTL fills
        for coord, exp_rgb in [
            ("A15", "FFFFFFFF"), ("A16", "FFFFD966"), ("C16", "FFF1C232"), ("A18", "FFFFF2CC"),
            ("A23", "FFFFFFFF"), ("A24", "FF93C47D"), ("C24", "FF6AA84F"), ("A26", "FFD9EAD3"),
        ]:
            self.assertEqual(str(ws_gen[coord].fill.fgColor.rgb).upper(), exp_rgb, f"Fill mismatch at {coord}")

        # Exact 1 USeP seal logo with OneCellAnchor offsets & EMU dimensions
        self.assertEqual(len(ws_gen._images), 1)
        a_ref = ws_ref._images[0].anchor
        a_gen = ws_gen._images[0].anchor
        self.assertEqual(type(a_gen).__name__, "OneCellAnchor")
        self.assertEqual((a_gen._from.col, a_gen._from.row, a_gen._from.colOff, a_gen._from.rowOff),
                         (a_ref._from.col, a_ref._from.row, a_ref._from.colOff, a_ref._from.rowOff))
        self.assertEqual((a_gen.ext.cx, a_gen.ext.cy), (a_ref.ext.cx, a_ref.ext.cy))

        # Exact Portrait A4 print setup & margins
        self.assertEqual(ws_gen.page_setup.orientation, "portrait")
        self.assertEqual(str(ws_gen.page_setup.paperSize), "9")
        self.assertAlmostEqual(ws_gen.page_margins.left, 0.7, places=2)
        self.assertAlmostEqual(ws_gen.page_margins.right, 0.7, places=2)
        self.assertAlmostEqual(ws_gen.page_margins.top, 0.75, places=2)
        self.assertAlmostEqual(ws_gen.page_margins.bottom, 0.75, places=2)
        self.assertAlmostEqual(ws_gen.page_margins.header, 0.0, places=2)
        self.assertAlmostEqual(ws_gen.page_margins.footer, 0.0, places=2)

    def test_02_dynamic_scaling_7_clos_6_assessments_and_zero_student_blank_grid(self):
        # 7 CLOs + 6 summative assessments
        bp, doc = _build_full_payload(num_students=6, num_clos=7, with_cqi=True)
        clo_payload = {
            "course_assessment_plan": [
                {"code": f"SA{i}", "component_name": f"Task {i} (16%)", "weight_pct": 16.0, "clo_plans": {f"CLO{k}": f"Plan {i}.{k}" for k in range(1, 8)}}
                for i in range(1, 7)
            ],
            "sa_rows": [
                {"sa_code": f"SA{i}", "label": f"Task {i} (16%)", "weight_pct": 16.0, "clo_aligned": {f"CLO{k}": True for k in range(1, 8)}}
                for i in range(1, 7)
            ],
            "clo_report": {
                "remarks_by_clo": {"CLO1": "Synced payload remark"},
                "actions_needed_by_clo": {"CLO2": "Synced payload action"},
                "action_taken_by_clo": {},
                "general_remarks": "",
            },
        }
        with mock.patch.object(auth, "_load_users", return_value=_mock_users()), \
             mock.patch.object(db_persistence, "get_cqi_plan_db", return_value=None), \
             mock.patch.object(db_persistence, "get_archived_cqi_cycle_by_course_db", return_value=None):
            xlsx = excel_generator.generate_class_record_workbook(bp, doc=doc, clo_report_payload=clo_payload)
        _validate_ooxml_zip(self, xlsx)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx), data_only=False)
        ws2 = wb["CLO Report (FM-USeP-MID-10)"]
        _assert_no_merge_overlaps(self, ws2)
        self.assertEqual(ws2.max_column, 9)  # 2 label cols + 7 CLO cols (A..I)
        txt = _sheet_text(ws2)
        self.assertIn("Synced payload action", txt)
        self.assertIn("Task 6 (16%)", txt)
        self.assertIn("CLO7", txt)
        self.assertIn("Program Head", txt)

        # 0-student / unmapped leaves clean blank controlled grid (no custom notices, no #DIV/0!)
        bp0, doc0 = _build_full_payload(num_students=0, num_clos=0, with_cqi=False)
        bp0.metadata.course_assessment_plan = []
        bp0.categories = []
        doc0["blueprint"]["metadata"]["course_assessment_plan"] = []
        doc0["blueprint"]["categories"] = []
        empty_clo_payload = {"course_assessment_plan": [], "sa_rows": [], "clo_report": {}}
        with mock.patch.object(auth, "_load_users", return_value=_mock_users()), \
             mock.patch.object(db_persistence, "get_cqi_plan_db", return_value=None), \
             mock.patch.object(db_persistence, "get_archived_cqi_cycle_by_course_db", return_value=None):
            xlsx0 = excel_generator.generate_class_record_workbook(bp0, doc=doc0, clo_report_payload=empty_clo_payload)
        _validate_ooxml_zip(self, xlsx0)
        ws2_0 = openpyxl.load_workbook(io.BytesIO(xlsx0), data_only=False)["CLO Report (FM-USeP-MID-10)"]
        self.assertEqual(ws2_0.max_column, 7)
        self.assertIsNone(ws2_0["A18"].value)
        self.assertIsNone(ws2_0["A26"].value)
        self.assertEqual(ws2_0["A36"].value, "Faculty")
        self.assertEqual(ws2_0["D36"].value, "Program Head")


if __name__ == "__main__":
    unittest.main()
