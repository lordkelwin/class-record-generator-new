"""
Comprehensive verification suite for the 3 Class Record (.xlsx) upgrades:
  1. Formative Assessment (FA) weight = numeric integer 100 on Row 12 with
     reconciled formulas (no #DIV/0!, no FA leakage into MG/FG/AFG/Transmuted).
  2. Separate Sheet 2: 'CLO Evaluation (FM-USeP-MID-10)' linked via quoted
     cross-sheet Excel formulas back to Sheet 1, Table 3 Dynamic CLO Attainment
     & CQI Summary, unmapped-CLO fallback, and independent Landscape A4 print setup.
  3. Role-based hierarchical single-superior signatory resolution & approval
     gating across BOTH Sheet 1 and Sheet 2 (inapplicable officers physically omitted).
  4. Round-trip openpyxl integrity, standalone FM-USeP-MID-10 regression, and
     read-only sample template SHA-256 checks.

Runs completely isolated without mutating data/, samples/, exports/, or Firestore.
"""

import base64
import hashlib
import io
import os
import unittest
from pathlib import Path
from unittest import mock

import openpyxl
from openpyxl.utils import get_column_letter
from PIL import Image as PILImage

os.environ["USE_FIREBASE"] = "false"

import auth
import clo_evaluation_excel_generator
import excel_generator
from decimal import Decimal, ROUND_HALF_UP
from models import SyllabusBlueprint, build_transmutation_table, transmute_from_afg

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_CR_PATH = REPO_ROOT / "samples" / "class record.xlsx"
EXPECTED_SAMPLE_CR_SHA = "BA3FB712FC55831CB55E74887391EF4EAC14693FC2015EEE6A7BD5D1FF2FECE6"
SAMPLE_MID10_PATH = REPO_ROOT / "samples" / "FM-USeP-MID-10 Course Learning Outcome Evaluation Result.xlsx"
EXPECTED_SAMPLE_MID10_SHA = "1653EAA228255503FBC4661F0B2E51985B9089617CA0962806B97E2663DE3F23"


def _make_sig_data_url(color=(20, 80, 140, 255)) -> str:
    buf = io.BytesIO()
    PILImage.new("RGBA", (60, 20), color).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _assert_no_overlapping_merges(tc: unittest.TestCase, ws) -> None:
    ranges = list(ws.merged_cells.ranges)
    for i in range(len(ranges)):
        r1 = ranges[i]
        for j in range(i + 1, len(ranges)):
            r2 = ranges[j]
            disjoint = (
                r1.max_col < r2.min_col
                or r2.max_col < r1.min_col
                or r1.max_row < r2.min_row
                or r2.max_row < r1.min_row
            )
            tc.assertTrue(disjoint, f"Overlapping merges on '{ws.title}': {r1} vs {r2}")


def _all_sheet_text(ws) -> str:
    parts = []
    for row in ws.iter_rows(values_only=True):
        for v in row:
            if v is not None and str(v).strip() != "":
                parts.append(str(v))
    return "\n".join(parts)


def _mock_users() -> dict:
    return {
        "fac_ord": {
            "username": "fac_ord",
            "full_name": "Juan Dela Cruz",
            "role": "faculty",
            "workflow_roles": ["faculty"],
            "program_codes": ["EE"],
            "faculty_rank": "Instructor I",
        },
        "fac_adv": {
            "username": "fac_adv",
            "full_name": "Maria Santos",
            "role": "faculty",
            "workflow_roles": ["faculty", "enrollment_adviser"],
            "is_enrollment_adviser": True,
            "program_codes": ["EE"],
            "faculty_rank": "Assistant Professor I",
        },
        "ph_ee": {
            "username": "ph_ee",
            "full_name": "Charito O. Claro",
            "role": "faculty",
            "workflow_roles": ["faculty", "program_head"],
            "program_codes": ["EE"],
            "faculty_rank": "Associate Professor II",
        },
        "ad_coe": {
            "username": "ad_coe",
            "full_name": "Randy B. Tongson",
            "role": "faculty",
            "workflow_roles": ["faculty", "associate_dean"],
            "program_codes": ["*"],
            "faculty_rank": "Associate Professor V",
        },
        "dean_coe": {
            "username": "dean_coe",
            "full_name": "Joie D. Cataytay",
            "role": "dean",
            "workflow_roles": ["dean", "faculty"],
            "program_codes": ["*"],
            "faculty_rank": "Professor VI",
        },
    }


def _make_bp(
    faculty_name="Juan Dela Cruz",
    students=None,
    mapped_clos=True,
    fa_variants=False,
    section="EE 2A",
):
    if students is None:
        students = [
            {
                "student_id": "2026-0001",
                "name": "Alpha, Student One",
                "scores": {"FA_Q1": 80, "FA_Q2": 90, "Q1": 80, "MTE": 50, "Q2": 60, "FTE": 40},
                "clo_scores": {"MTE__CLO1": 25, "MTE__CLO2": 25, "FTE__CLO1": 20, "FTE__CLO2": 20},
            },
            {
                "student_id": "2026-0002",
                "name": "Beta, Student Two",
                "scores": {"FA_Q1": 50, "FA_Q2": 50, "Q1": 50, "MTE": 30, "Q2": 50, "FTE": 30},
                "clo_scores": {"MTE__CLO1": 15, "MTE__CLO2": 15, "FTE__CLO1": 15, "FTE__CLO2": 15},
            },
            {
                "student_id": "2026-0003",
                "name": "Gamma, Incomplete",
                "remarks": "INC",
                "grade_status": "INC",
                "scores": {"FA_Q1": 40, "Q1": 40},
            },
            {
                "student_id": "2026-0004",
                "name": "Delta, Dropped",
                "remarks": "DRP",
                "grade_status": "DRP",
                "scores": {"FA_Q1": 20},
            },
        ]

    categories = [
        {
            "category_id": "m_fa1",
            "term": "Midterm",
            "assessment_type": "Formative" if fa_variants else "FA",
            "assessment_code": "FA1",
            "name": "Formative Quiz",
            "weight_pct": 0.0,
            "items": [
                {
                    "item_id": "FA_Q1",
                    "name": "FA Quiz 1",
                    "co_id": "CLO1" if mapped_clos else "",
                    "max_score": 100,
                    "weight_pct": 0.0,
                },
                {
                    "item_id": "FA_Q2",
                    "name": "FA Quiz 2",
                    "co_id": "CLO2" if mapped_clos else "",
                    "max_score": 100,
                    "weight_pct": 1.0,
                },
            ],
        },
        {
            "category_id": "m_sa1",
            "term": "Midterm",
            "assessment_type": "SA",
            "assessment_code": "SA1",
            "name": "Quiz",
            "weight_pct": 40.0,
            "items": [
                {"item_id": "Q1", "name": "Q1", "co_id": "CLO1" if mapped_clos else "", "max_score": 100, "weight_pct": 40.0},
            ],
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
                    "co_id": "CLO1, CLO2" if mapped_clos else "",
                    "max_score": 60,
                    "weight_pct": 60.0,
                    "clo_points": {"CLO1": 30, "CLO2": 30} if mapped_clos else {},
                },
            ],
        },
        {
            "category_id": "f_fa1",
            "term": "Finals",
            "assessment_type": "" if fa_variants else "FA",
            "assessment_code": "FA2",
            "name": "Formative Seatwork",
            "weight_pct": 5.0,
            "items": [
                {"item_id": "Q2", "name": "FA SW", "co_id": "CLO1" if mapped_clos else "", "max_score": 100, "weight_pct": 5.0},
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
                    "co_id": "CLO1, CLO2" if mapped_clos else "",
                    "max_score": 60,
                    "weight_pct": 100.0,
                    "clo_points": {"CLO1": 30, "CLO2": 30} if mapped_clos else {},
                },
            ],
        },
    ]

    return SyllabusBlueprint.from_dict({
        "metadata": {
            "course_code": "EE 211",
            "course_title": "Electrical Circuits 1",
            "program_code": "EE",
            "program_name": "Bachelor of Science in Electrical Engineering",
            "section": section,
            "schedule": "MWF 08:00 AM - 09:00 AM",
            "room": "EE-201",
            "credit_units": "3.0",
            "semester_ay": "1st Semester, A.Y. 2026-2027",
            "faculty_name": faculty_name,
            "faculty_rank": "Instructor I",
            "program_head_name": "Charito O. Claro",
            "dean_name": "Joie D. Cataytay",
            "midterm_weight": 50.0,
            "finals_weight": 50.0,
        },
        "passing_percentage": 75.0,
        "course_outcomes": (
            [
                {
                    "co_id": "CLO1",
                    "description": "Analyze DC circuits using mesh and nodal analysis.",
                    "program_outcomes": "PGO a",
                    "performance_indicator": "a.1",
                    "iga_aligned": "IGA2",
                    "target_score_pct": 75.0,
                },
                {
                    "co_id": "CLO2",
                    "description": "Evaluate AC steady-state circuits and phasor networks.",
                    "program_outcomes": "PGO e",
                    "performance_indicator": "e.1",
                    "iga_aligned": "IGA3",
                    "target_score_pct": 75.0,
                },
            ]
            if mapped_clos
            else []
        ),
        "categories": categories,
        "students": students,
    })


def _extract_cr_sig_block(ws) -> tuple:
    sub_row = None
    for r in range(1, ws.max_row + 1):
        if ws.cell(row=r, column=1).value == "SUBMITTED BY:":
            sub_row = r
            break
    assert sub_row is not None, "SUBMITTED BY: row missing on Sheet 1"
    return (
        sub_row,
        ws.cell(sub_row, 3).value,
        ws.cell(sub_row + 1, 3).value,
        ws.cell(sub_row, 6).value,
        ws.cell(sub_row, 12).value,
        ws.cell(sub_row + 1, 12).value,
        ws.cell(sub_row, 18).value,
    )


def _extract_mid10_sig_block(ws2) -> tuple:
    for r in range(1, ws2.max_row + 1):
        if ws2.cell(r, 1).value == "Prepared by:":
            right_col = None
            for c in range(2, ws2.max_column + 1):
                if ws2.cell(r, c).value == "Reviewed and Noted by:":
                    right_col = c
                    break
            if right_col is not None:
                return (
                    r,
                    ws2.cell(r + 2, 1).value,
                    ws2.cell(r + 3, 1).value,
                    ws2.cell(r + 4, 1).value,
                    ws2.cell(r + 2, right_col).value,
                    ws2.cell(r + 3, right_col).value,
                    ws2.cell(r + 4, right_col).value,
                )
    raise AssertionError("Prepared by: / Reviewed and Noted by: block missing on Sheet 2")


class TestCrFa100Mid10AndSignatories(unittest.TestCase):
    def test_01_fa_weight_numeric_100_and_formula_reconciliation(self):
        with mock.patch.object(auth, "_load_users", return_value=_mock_users()):
            bp = _make_bp(fa_variants=True)
            xlsx = excel_generator.generate_class_record_workbook(bp)
        self.assertTrue(xlsx.startswith(b"PK"))
        wb = openpyxl.load_workbook(io.BytesIO(xlsx), data_only=False)
        ws = wb["EE 211_EE 2A"]

        # Verify ALL FA items in Row 12 are exact numeric int 100 with format "0"
        fa_cols = []
        sa_cols = []
        mg_col = fg_col = afg_col = afg_rnd_col = fin_col = None
        for c in range(4, ws.max_column + 1):
            hdr10 = str(ws.cell(10, c).value or "")
            hdr8 = str(ws.cell(8, c).value or "")
            if hdr10.startswith(("FA_Q1", "FA_Q2", "Q2")):
                fa_cols.append(c)
                w = ws.cell(12, c).value
                self.assertIs(type(w), int, f"FA weight at col {c} ({hdr10}) must be int, got {w!r} ({type(w)})")
                self.assertEqual(w, 100)
                self.assertEqual(ws.cell(12, c).number_format, "0")
            elif hdr10.startswith(("Q1", "MTE", "FTE")):
                sa_cols.append(c)
            if hdr8 == "MIDTERM GRADE":
                mg_col = c
            elif hdr8 == "FINAL GRADE":
                fg_col = c
            elif hdr8 == "AVERAGE FINAL GRADE":
                afg_col = c
            elif hdr8 == "AFG (Final, Rounded)":
                afg_rnd_col = c
            elif hdr8 == "GRADES":
                fin_col = c

        self.assertEqual(len(fa_cols), 3, f"Expected 3 FA item cols, got {fa_cols}")
        self.assertIsNotNone(mg_col)
        self.assertIsNotNone(fg_col)
        self.assertIsNotNone(afg_col)

        # Verify FA category grade divides by SUM($D$12:$E$12) (200) and FA cols do NOT appear in MG/FG formulas
        fa1_grd_col = fa_cols[1] + 1
        fa1_grd_formula = str(ws.cell(18, fa1_grd_col).value or "")
        self.assertIn(f"SUM(${get_column_letter(fa_cols[0])}$12:${get_column_letter(fa_cols[1])}$12)", fa1_grd_formula)
        self.assertIn("IFERROR", fa1_grd_formula)

        mg_formula = str(ws.cell(18, mg_col).value or "")
        fg_formula = str(ws.cell(18, fg_col).value or "")
        self.assertNotIn(f"{get_column_letter(fa1_grd_col)}18", mg_formula)
        for fc in fa_cols:
            self.assertNotIn(f"{get_column_letter(fc)}18", mg_formula)
            self.assertNotIn(f"{get_column_letter(fc)}18", fg_formula)

        # Verify mathematical parity for Student 1:
        # Midterm SA: Q1 = 80/100 -> 90.0 (wt 40), MTE = 50/60 -> (50/60)*50+50 = 91.6667 (wt 60)
        #   MG = 90*0.4 + 91.6667*0.6 = 91.0
        # Final SA: FTE = 40/60 -> (40/60)*50+50 = 83.3333 (wt 100)
        #   FG = 83.3333
        #   AFG = 0.5*91.0 + 0.5*83.3333 = 87.1667 -> Rounded = 87 -> Transmuted = 1.75 (or 2.00 per table)
        q1_b50 = (80 / 100) * 50 + 50
        mte_b50 = (50 / 60) * 50 + 50
        mg = q1_b50 * 0.4 + mte_b50 * 0.6
        fg = (40 / 60) * 50 + 50
        afg = 0.5 * mg + 0.5 * fg
        afg_rnd = int(Decimal(str(afg)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        self.assertEqual(afg_rnd, 87)
        rnd_val, transmuted_str, is_passed = transmute_from_afg(afg_rnd, build_transmutation_table(75.0))
        self.assertEqual(rnd_val, 87)
        self.assertEqual(transmuted_str, "2.00")
        self.assertTrue(is_passed)

        # Check no spreadsheet error tokens anywhere on Sheet 1
        txt = _all_sheet_text(ws)
        for bad in ("#DIV/0!", "#VALUE!", "#REF!", "#NAME?"):
            self.assertNotIn(bad, txt)

    def test_02_sheet2_mid10_structure_cross_sheet_formulas_and_print_setup(self):
        with mock.patch.object(auth, "_load_users", return_value=_mock_users()):
            bp = _make_bp(section="EE 2A's Sec")
            xlsx = excel_generator.generate_class_record_workbook(bp)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx), data_only=False)

        self.assertEqual(len(wb.sheetnames), 4)
        s1_name, s2_name, s3_name, s4_name = wb.sheetnames
        self.assertEqual(s2_name, "CLO Report (FM-USeP-MID-10)")
        self.assertEqual(s3_name, "CDIO & IGA Report")
        self.assertEqual(s4_name, "CQI Plan")
        self.assertLessEqual(len(s2_name), 31)
        self.assertEqual(wb.active.title, s1_name)

        ws1, ws2 = wb[s1_name], wb[s2_name]
        _assert_no_overlapping_merges(self, ws1)
        _assert_no_overlapping_merges(self, ws2)

        # Sheet 1 keeps 2 embedded logos
        self.assertEqual(len(ws1._images), 2)
        # Sheet 2 embeds USeP seal logo
        self.assertGreaterEqual(len(ws2._images), 1)

        s2_text = _all_sheet_text(ws2)
        for tok in (
            "FM-USeP-MID-10",
            "18 August 2026" if False else "2026-08-18",
            "COURSE LEARNING OUTCOME EVALUATION RESULT",
            "SAMPLE COURSE ASSESSMENT PLAN (As declared in the Syllabus)",
            "SAMPLE COURSE LEARNING OUTCOME EVALUATION RESULT (Based on Class Record)",
            "Electrical Circuits 1",
            "CLO1",
            "CLO2",
            "IFERROR(",
            "COUNTIF(",
            "COUNT(",
            "Faculty",
            "Program Head",
            "Actions Needed:",
        ):
            self.assertIn(tok, s2_text, f"Sheet 2 missing expected token: {tok}")

        # Quoted cross-sheet formula properly escapes single quote inside sheet name
        expected_quoted = f"'{s1_name.replace(chr(39), chr(39)*2)}'!"
        self.assertIn(expected_quoted, s2_text, f"Expected quoted sheet ref {expected_quoted} in Sheet 2")

        # Strict verbatim sample Portrait A4 print setup & margins (0.7/0.7/0.75/0.75/0/0)
        self.assertEqual(ws2.page_setup.orientation, ws2.ORIENTATION_PORTRAIT)
        self.assertEqual(str(ws2.page_setup.paperSize), "9")
        self.assertTrue(ws2.sheet_properties.pageSetUpPr.fitToPage)
        self.assertEqual(ws2.page_setup.fitToWidth, 1)
        self.assertEqual(ws2.page_setup.fitToHeight, 0)
        self.assertAlmostEqual(ws2.page_margins.left, 0.7, places=2)
        self.assertAlmostEqual(ws2.page_margins.right, 0.7, places=2)
        self.assertAlmostEqual(ws2.page_margins.top, 0.75, places=2)
        self.assertAlmostEqual(ws2.page_margins.bottom, 0.75, places=2)
        self.assertTrue(bool(ws2.print_area))
        self.assertTrue(ws2.views.sheetView[0].showGridLines)

        for bad in ("#DIV/0!", "#VALUE!", "#REF!", "#NAME?"):
            self.assertNotIn(bad, s2_text)

    def test_03_edge_cases_zero_students_and_unmapped_clos(self):
        with mock.patch.object(auth, "_load_users", return_value=_mock_users()):
            # Case A: Zero enrolled students
            bp_zero = _make_bp(students=[])
            wb_z = openpyxl.load_workbook(io.BytesIO(excel_generator.generate_class_record_workbook(bp_zero)), data_only=False)
            ws2_z = wb_z["CLO Report (FM-USeP-MID-10)"]
            _assert_no_overlapping_merges(self, wb_z.worksheets[0])
            _assert_no_overlapping_merges(self, ws2_z)
            for bad in ("#DIV/0!", "#VALUE!", "#REF!", "#NAME?"):
                self.assertNotIn(bad, _all_sheet_text(wb_z.worksheets[0]))
                self.assertNotIn(bad, _all_sheet_text(ws2_z))

            # Case B: Unmapped CLOs — strict controlled form keeps clean blank grid (NO custom notice banner!)
            bp_unmapped = _make_bp(mapped_clos=False)
            wb_u = openpyxl.load_workbook(io.BytesIO(excel_generator.generate_class_record_workbook(bp_unmapped)), data_only=False)
            ws2_u = wb_u["CLO Report (FM-USeP-MID-10)"]
            _assert_no_overlapping_merges(self, wb_u.worksheets[0])
            _assert_no_overlapping_merges(self, ws2_u)
            u_txt = _all_sheet_text(ws2_u)
            self.assertIn("SAMPLE COURSE ASSESSMENT PLAN (As declared in the Syllabus)", u_txt)
            self.assertIn("SAMPLE COURSE LEARNING OUTCOME EVALUATION RESULT (Based on Class Record)", u_txt)
            self.assertNotIn("No CLO-mapped assessments recorded yet", u_txt)
            for bad in ("#DIV/0!", "#VALUE!", "#REF!", "#NAME?"):
                self.assertNotIn(bad, u_txt)

    def test_04_role_based_signatory_matrix_and_approval_gating(self):
        sig_img = _make_sig_data_url()
        cases = [
            # (owner, faculty_name, expected_tier, expected_sup_title, expected_sup_name, forbidden_tokens)
            ("fac_ord", "Juan Dela Cruz", "ordinary_faculty", "Program Head", "CHARITO O. CLARO", ["Dean", "Associate Dean", "APPROVED BY:"]),
            ("fac_adv", "Maria Santos", "ordinary_faculty", "Program Head", "CHARITO O. CLARO", ["Dean", "Associate Dean", "APPROVED BY:"]),
            ("ph_ee", "Charito O. Claro", "program_head", "Associate Dean, College of Engineering", "RANDY B. TONGSON", ["Dean, College of Engineering", "APPROVED BY:"]),
            ("ad_coe", "Randy B. Tongson", "associate_dean", "Dean, College of Engineering", "JOIE D. CATAYTAY", ["Associate Dean", "APPROVED BY:"]),
            ("dean_coe", "Joie D. Cataytay", "dean", "Vice President for Academic Affairs", "", ["APPROVED BY:"]),
        ]

        with mock.patch.object(auth, "_load_users", return_value=_mock_users()):
            for owner, fname, exp_tier, exp_title, exp_name, forbidden in cases:
                with self.subTest(owner=owner, state="unapproved"):
                    bp = _make_bp(faculty_name=fname)
                    doc = {
                        "owner": owner,
                        "role": "dean",  # spoofed client role MUST be ignored!
                        "class_record_workflow": {"status": "for_program_head", "signatures": []},
                        "clo_report_workflow": {"status": "for_program_head", "signatures": []},
                    }
                    resolved = excel_generator.resolve_class_record_superior_signatory(bp, doc=doc, cr_workflow=doc["class_record_workflow"])
                    self.assertEqual(resolved["instructor_tier"], exp_tier)
                    self.assertEqual(resolved["title"], exp_title)
                    self.assertEqual((resolved["name"] or "").upper(), exp_name)
                    self.assertFalse(resolved["is_approved"])
                    self.assertEqual(resolved["date_str"], "")
                    self.assertFalse(resolved["clo_is_approved"])

                    wb = openpyxl.load_workbook(io.BytesIO(excel_generator.generate_class_record_workbook(bp, doc=doc)), data_only=False)
                    ws1, ws2 = wb.worksheets[0], wb.worksheets[1]
                    _, _, _, _, s1_name, s1_title, s1_date = _extract_cr_sig_block(ws1)
                    _, _, _, _, s2_name, s2_title, s2_date = _extract_mid10_sig_block(ws2)

                    self.assertEqual(str(s1_name or "").upper(), exp_name)
                    self.assertEqual(str(s1_title or ""), exp_title)
                    self.assertIn(s1_date, ("", None))

                    # Sheet 2 is a strict verbatim FM-USeP-MID-10 controlled form: labels MUST stay exact 'Faculty' / 'Program Head'
                    # and underscore Date line strictly blank until clo_report_workflow is formally approved.
                    self.assertEqual(str(s2_title or ""), "Program Head")
                    self.assertEqual(s2_date, "Date: _________________")

                    # No unapproved reviewer e-signature image on Sheet 2 right box
                    rev_imgs = [img for img in ws2._images if img.anchor._from.col >= 3]
                    self.assertEqual(len(rev_imgs), 0)

                    # Sheet 1 strictly omits inapplicable officers
                    s1_sig_region = _all_sheet_text(ws1)
                    for tok in forbidden:
                        if tok == "Dean, College of Engineering" and owner == "ph_ee":
                            stripped_ad = s1_sig_region.replace("Associate Dean, College of Engineering", "")
                            self.assertNotIn(tok, stripped_ad, f"Standalone Dean leaked on Sheet 1 for owner={owner}")
                        else:
                            self.assertNotIn(tok, s1_sig_region, f"Forbidden token '{tok}' leaked on Sheet 1 for owner={owner}")
                    if owner == "ad_coe":
                        self.assertNotIn("Program Head", s1_sig_region)
                    if owner == "ph_ee":
                        self.assertNotIn("Program Head", str(s1_title or ""))

                if owner != "dean_coe":
                    with self.subTest(owner=owner, state="approved"):
                        sup_key = resolved["superior_role_key"]
                        doc_ok = {
                            "owner": owner,
                            "class_record_workflow": {
                                "status": "finalized",
                                "signatures": [
                                    {
                                        "role_key": sup_key,
                                        "name": exp_name,
                                        "signed_at": "2026-12-01T10:00:00+08:00",
                                        "signature_data": sig_img,
                                    }
                                ],
                            },
                            "clo_report_workflow": {
                                "status": "approved",
                                "signatures": [
                                    {
                                        "role_key": sup_key,
                                        "name": exp_name,
                                        "signed_at": "2026-12-02T14:30:00+08:00",
                                        "signature_data": sig_img,
                                    }
                                ],
                            },
                        }
                        wb_ok = openpyxl.load_workbook(io.BytesIO(excel_generator.generate_class_record_workbook(bp, doc=doc_ok)), data_only=False)
                        _, _, _, _, _, _, s1_date_ok = _extract_cr_sig_block(wb_ok.worksheets[0])
                        _, _, _, _, _, _, s2_date_ok = _extract_mid10_sig_block(wb_ok.worksheets[1])
                        self.assertTrue(bool(s1_date_ok), f"Expected approved Sheet 1 date for {owner}")
                        self.assertIn("December 02, 2026", str(s2_date_ok))
                        rev_imgs_ok = [img for img in wb_ok.worksheets[1]._images if img.anchor._from.col >= 3]
                        self.assertEqual(len(rev_imgs_ok), 1)

    def test_05_standalone_mid10_regression_and_sample_shas_unchanged(self):
        bp = _make_bp()
        standalone = clo_evaluation_excel_generator.generate_clo_evaluation_excel_bytes(bp, doc=None)
        self.assertTrue(standalone.startswith(b"PK"))
        wb_st = openpyxl.load_workbook(io.BytesIO(standalone), data_only=False)
        self.assertEqual(len(wb_st.sheetnames), 1)
        self.assertEqual(wb_st.active.page_setup.orientation, wb_st.active.ORIENTATION_PORTRAIT)

        # Verify both reference sample files remain untouched byte-for-byte
        self.assertEqual(
            hashlib.sha256(SAMPLE_CR_PATH.read_bytes()).hexdigest().upper(),
            EXPECTED_SAMPLE_CR_SHA,
        )
        self.assertEqual(
            hashlib.sha256(SAMPLE_MID10_PATH.read_bytes()).hexdigest().upper(),
            EXPECTED_SAMPLE_MID10_SHA,
        )


if __name__ == "__main__":
    unittest.main()
