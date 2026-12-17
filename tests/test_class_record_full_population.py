"""
Isolated unittest suite verifying full Class Record Excel population, dynamic
student row scaling, INC/DRP statuses, Grade Outcome Summary & Transmuted Grade
Breakdown, sample conformance, Sheet 3 CLO & CQI Report, models upgrades, and
read-only API metadata hydration on POST /api/export-excel.

All tests run with USE_FIREBASE=false and zero mutations to data/ or Firestore.
"""

import copy
import io
import json
import os
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

import openpyxl
from openpyxl.utils import get_column_letter

os.environ["USE_FIREBASE"] = "false"

import auth
import config
import courses_store
import db_persistence
import excel_generator
import models
import student_store


def _assert_no_overlapping_merged_cells(testcase: unittest.TestCase, ws) -> None:
    """Fails if any two merged cell ranges on `ws` overlap."""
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
            testcase.assertTrue(
                disjoint,
                f"Overlapping merged cell ranges on '{ws.title}': {r1} vs {r2}",
            )


def _find_sheet2_columns(ws):
    """Locates key consolidated, item, category, term, and CLO columns on Sheet 2."""
    afg_col = None
    afg_rnd_col = None
    fin_col = None
    rem_col = None
    rpt_col = None
    term_grade_cols = []
    cat_grade_cols = []
    item_score_cols = []
    sa_clo_cols = []
    clo_final_cols = []

    for col_idx in range(1, ws.max_column + 1):
        v7 = ws.cell(row=7, column=col_idx).value
        v8 = ws.cell(row=8, column=col_idx).value
        v9 = ws.cell(row=9, column=col_idx).value
        v10 = ws.cell(row=10, column=col_idx).value
        v13 = ws.cell(row=13, column=col_idx).value
        v15 = ws.cell(row=15, column=col_idx).value

        if v8 == "AVERAGE FINAL GRADE":
            afg_col = col_idx
        elif v8 == "AFG (Final, Rounded)":
            afg_rnd_col = col_idx
        elif v8 == "GRADES":
            fin_col = col_idx
        elif v8 == "REMARKS":
            rem_col = col_idx

        if v9 == "COURSE LEARNING OUTCOME ASSESSMENT REPORT":
            rpt_col = col_idx

        if isinstance(v8, str) and v8.strip().upper() in (
            "MIDTERM GRADE",
            "FINAL GRADE",
            "MAJOR ASSESSMENT GRADE",
        ):
            term_grade_cols.append(col_idx)
        elif isinstance(v10, str) and v10.strip().upper().endswith(" GRADE"):
            cat_grade_cols.append(col_idx)

        if col_idx >= 4 and (rem_col is None or col_idx < rem_col):
            if isinstance(v13, str) and v13.strip().upper().startswith("CLO"):
                item_score_cols.append(col_idx)

        if rem_col is not None and col_idx > rem_col and (rpt_col is None or col_idx < rpt_col):
            # Look backward in merged row 7 header if cell itself is unmerged/empty
            header_r7 = v7
            if header_r7 is None:
                for rng in ws.merged_cells.ranges:
                    if rng.min_row <= 7 <= rng.max_row and rng.min_col <= col_idx <= rng.max_col:
                        header_r7 = ws.cell(row=rng.min_row, column=rng.min_col).value
                        break
            if isinstance(header_r7, str) and isinstance(v15, str) and v15.strip().upper().startswith("CLO"):
                hdr_up = header_r7.strip().upper()
                if hdr_up == "CLO FINAL GRADE":
                    clo_final_cols.append(col_idx)
                elif hdr_up.endswith("CLO GRADE"):
                    sa_clo_cols.append(col_idx)

    return {
        "afg_col": afg_col,
        "afg_rnd_col": afg_rnd_col,
        "fin_col": fin_col,
        "rem_col": rem_col,
        "rpt_col": rpt_col,
        "term_grade_cols": term_grade_cols,
        "cat_grade_cols": cat_grade_cols,
        "item_score_cols": item_score_cols,
        "sa_clo_cols": sa_clo_cols,
        "clo_final_cols": clo_final_cols,
    }


def _collect_sheet_text(ws) -> list:
    """Returns all non-empty string values in `ws`."""
    vals = []
    for row in ws.iter_rows(values_only=True):
        for v in row:
            if v is not None and str(v).strip() != "":
                vals.append(str(v))
    return vals


def _make_student(
    idx: int,
    q1=80,
    mte=80,
    q2=80,
    fte=80,
    grade_status: str = "",
    remarks: str = "",
    clo_scores=None,
    extra_scores=None,
):
    scores = {"Q1": q1, "MTE": mte, "Q2": q2, "FTE": fte}
    if extra_scores:
        scores.update(extra_scores)
    return models.StudentRecord(
        student_id=f"2026-{1000 + idx:04d}",
        last_name=f"StudentLast{idx}",
        first_name=f"First{idx}",
        middle_initial="A",
        program_year="BSEE 2A",
        scores=scores,
        grade_status=grade_status,
        remarks=remarks,
        clo_scores=clo_scores or {},
    )


def _make_narrow_blueprint(
    students=None,
    faculty_rank: str = "Assistant Professor II",
    campus: str = "Obrero Campus",
    item_date: str = "2026-09-15",
) -> models.SyllabusBlueprint:
    """Narrow course (< 28 columns before REMARKS) with Midterm & Finals SA categories."""
    meta = models.CourseMetadata(
        university="University of Southeastern Philippines",
        college="COLLEGE OF ENGINEERING",
        campus=campus,
        program_name="Bachelor of Science in Electrical Engineering",
        program_code="EE",
        academic_unit="Engineering",
        course_code="EE 211",
        course_title="Electrical Circuits 1",
        credit_units="3.0 Units – Lecture",
        lec_lab="Lecture",
        schedule="MWF 08:00 AM - 09:00 AM",
        room="304",
        semester_ay="1st Semester, A.Y. 2026-2027",
        section="EE 2A",
        faculty_name="Elwin Jay J. Tano",
        faculty_rank=faculty_rank,
        program_head="Charito O. Claro",
        dean_name="Joie D. Cataytay",
        midterm_weight=50.0,
        finals_weight=50.0,
    )
    outcomes = [
        models.CourseOutcome(
            co_id="CLO1",
            description="Analyze DC/AC circuits using network theorems.",
            program_outcomes="PGO a",
            graduate_outcome_desc="a) Apply knowledge of mathematics and sciences",
            performance_indicator="a.1. Apply concepts in mathematics",
            iga_aligned="IGA2",
            ied_level="E",
            target_score_pct=75.0,
            target_class_pass_pct=50.0,
        ),
        models.CourseOutcome(
            co_id="CLO2",
            description="Evaluate transient and steady-state responses.",
            program_outcomes="PGO e",
            graduate_outcome_desc="e) Identify, formulate, and solve engineering problems",
            performance_indicator="e.1. Solve engineering circuit problems",
            iga_aligned="IGA3",
            ied_level="D",
            target_score_pct=75.0,
            target_class_pass_pct=50.0,
        ),
    ]
    categories = [
        models.AssessmentCategory(
            category_id="MID_SA1",
            term="Midterm",
            assessment_type="SA",
            assessment_code="SA1",
            name="Midterm Quizzes",
            weight_pct=40.0,
            items=[
                models.AssessmentItem(
                    item_id="Q1",
                    name="Quiz 1",
                    max_score=100.0,
                    co_id="CLO1",
                    weight_pct=40.0,
                    clo_points={"CLO1": 100.0},
                    date=item_date,
                )
            ],
        ),
        models.AssessmentCategory(
            category_id="MID_SA2",
            term="Midterm",
            assessment_type="SA",
            assessment_code="SA2",
            name="Midterm Exam",
            weight_pct=60.0,
            items=[
                models.AssessmentItem(
                    item_id="MTE",
                    name="Midterm Examination",
                    max_score=100.0,
                    co_id="CLO1",
                    weight_pct=60.0,
                    clo_points={"CLO1": 100.0},
                    date="2026-10-10",
                )
            ],
        ),
        models.AssessmentCategory(
            category_id="FIN_SA1",
            term="Finals",
            assessment_type="SA",
            assessment_code="SA1",
            name="Finals Quizzes",
            weight_pct=40.0,
            items=[
                models.AssessmentItem(
                    item_id="Q2",
                    name="Quiz 2",
                    max_score=100.0,
                    co_id="CLO2",
                    weight_pct=40.0,
                    clo_points={"CLO2": 100.0},
                )
            ],
        ),
        models.AssessmentCategory(
            category_id="FIN_SA2",
            term="Finals",
            assessment_type="SA",
            assessment_code="SA2",
            name="Final Exam",
            weight_pct=60.0,
            items=[
                models.AssessmentItem(
                    item_id="FTE",
                    name="Final Examination",
                    max_score=100.0,
                    co_id="CLO2",
                    weight_pct=60.0,
                    clo_points={"CLO2": 100.0},
                )
            ],
        ),
    ]
    if students is None:
        students = [_make_student(i) for i in range(1, 6)]
    return models.SyllabusBlueprint(
        metadata=meta,
        course_outcomes=outcomes,
        categories=categories,
        students=students,
    )


def _make_wide_blueprint(students=None) -> models.SyllabusBlueprint:
    """Wide course (>= 28 columns before REMARKS) with FA & SA categories across terms."""
    bp = _make_narrow_blueprint(students=students)
    bp.categories = [
        models.AssessmentCategory(
            category_id="MID_FA1",
            term="Midterm",
            assessment_type="FA",
            assessment_code="FA1",
            name="Midterm Formative 1",
            weight_pct=0.0,
            items=[
                models.AssessmentItem(item_id="FA_M1", name="Activity 1", max_score=20, co_id="CLO1", weight_pct=0),
                models.AssessmentItem(item_id="FA_M2", name="Activity 2", max_score=20, co_id="CLO1", weight_pct=0),
                models.AssessmentItem(item_id="FA_M3", name="Activity 3", max_score=20, co_id="CLO2", weight_pct=0),
            ],
        ),
        models.AssessmentCategory(
            category_id="MID_SA1",
            term="Midterm",
            assessment_type="SA",
            assessment_code="SA1",
            name="Midterm Quizzes",
            weight_pct=40.0,
            items=[
                models.AssessmentItem(item_id="Q1", name="Quiz 1", max_score=50, co_id="CLO1", weight_pct=15),
                models.AssessmentItem(item_id="Q1B", name="Quiz 1B", max_score=50, co_id="CLO1, CLO2", weight_pct=15, clo_points={"CLO1": 25, "CLO2": 25}),
                models.AssessmentItem(item_id="Q1C", name="Quiz 1C", max_score=50, co_id="CLO2", weight_pct=10),
            ],
        ),
        models.AssessmentCategory(
            category_id="MID_SA2",
            term="Midterm",
            assessment_type="SA",
            assessment_code="SA2",
            name="Midterm Exam",
            weight_pct=60.0,
            items=[
                models.AssessmentItem(
                    item_id="MTE",
                    name="Midterm Exam",
                    max_score=100,
                    co_id="CLO1, CLO2",
                    weight_pct=60,
                    clo_points={"CLO1": 50, "CLO2": 50},
                )
            ],
        ),
        models.AssessmentCategory(
            category_id="FIN_FA2",
            term="Finals",
            assessment_type="FA",
            assessment_code="FA2",
            name="Finals Formative 2",
            weight_pct=0.0,
            items=[
                models.AssessmentItem(item_id="FA_F1", name="Activity F1", max_score=20, co_id="CLO1", weight_pct=0),
                models.AssessmentItem(item_id="FA_F2", name="Activity F2", max_score=20, co_id="CLO2", weight_pct=0),
                models.AssessmentItem(item_id="FA_F3", name="Activity F3", max_score=20, co_id="CLO2", weight_pct=0),
            ],
        ),
        models.AssessmentCategory(
            category_id="FIN_SA1",
            term="Finals",
            assessment_type="SA",
            assessment_code="SA1",
            name="Finals Quizzes",
            weight_pct=40.0,
            items=[
                models.AssessmentItem(item_id="Q2", name="Quiz 2", max_score=50, co_id="CLO1", weight_pct=15),
                models.AssessmentItem(item_id="Q2B", name="Quiz 2B", max_score=50, co_id="CLO1, CLO2", weight_pct=15, clo_points={"CLO1": 25, "CLO2": 25}),
                models.AssessmentItem(item_id="Q2C", name="Quiz 2C", max_score=50, co_id="CLO2", weight_pct=10),
            ],
        ),
        models.AssessmentCategory(
            category_id="FIN_SA2",
            term="Finals",
            assessment_type="SA",
            assessment_code="SA2",
            name="Final Exam",
            weight_pct=60.0,
            items=[
                models.AssessmentItem(
                    item_id="FTE",
                    name="Final Exam",
                    max_score=100,
                    co_id="CLO1, CLO2",
                    weight_pct=60,
                    clo_points={"CLO1": 50, "CLO2": 50},
                )
            ],
        ),
    ]
    return bp


class TestModelsUpgrades(unittest.TestCase):
    def test_01_assessment_item_optional_date(self):
        it_default = models.AssessmentItem(item_id="Q1", name="Quiz 1")
        self.assertEqual(it_default.date, "")

        it_dated = models.AssessmentItem(item_id="Q2", name="Quiz 2", date="2026-09-22")
        self.assertEqual(it_dated.date, "2026-09-22")

    def test_02_course_metadata_faculty_rank_and_campus(self):
        meta_default = models.CourseMetadata()
        self.assertEqual(meta_default.faculty_rank, "")
        self.assertEqual(meta_default.campus, "Obrero Campus")

        meta_custom = models.CourseMetadata(
            faculty_rank="Associate Professor I",
            campus="Tagum-Mabini Campus",
        )
        bp = models.SyllabusBlueprint(metadata=meta_custom)
        reloaded = models.SyllabusBlueprint.from_dict(bp.to_dict())
        self.assertEqual(reloaded.metadata.faculty_rank, "Associate Professor I")
        self.assertEqual(reloaded.metadata.campus, "Tagum-Mabini Campus")

    def test_03_student_record_fields_and_from_dict_special_status_and_fallbacks(self):
        st_def = models.StudentRecord(student_id="2026-0001", last_name="Cruz", first_name="Ana")
        self.assertEqual(st_def.grade_status, "")
        self.assertEqual(st_def.remarks, "")
        self.assertEqual(st_def.clo_scores, {})

        bp = models.SyllabusBlueprint.from_dict(
            {
                "metadata": {"course_code": "EE 211", "section": "EE 2A"},
                "students": [
                    {
                        "student_id": "2026-0101",
                        "last_name": "Alpha",
                        "first_name": "One",
                        "grade_status": "inc",
                        "remarks": "Missing Final Exam",
                        "clo_scores": {"Q1__CLO1": 28.0},
                    },
                    {
                        "student_id": "2026-0102",
                        "last_name": "Beta",
                        "first_name": "Two",
                        "status": "Dropped",
                    },
                    {
                        "student_id": "2026-0103",
                        "last_name": "Gamma",
                        "first_name": "Three",
                        "remarks": "INCOMPLETE",
                    },
                    {
                        "student_id": "2026-0104",
                        "last_name": "Delta",
                        "first_name": "Four",
                        "transmuted_grade": "DRP",
                    },
                    {
                        "student_id": "2026-0105",
                        "full_name": "Dela Cruz, Maria",
                        "transmuted_grade": "INC",
                    },
                ],
            }
        )
        self.assertEqual(len(bp.students), 5)
        self.assertEqual(bp.students[0].grade_status, "INC")
        self.assertEqual(bp.students[0].remarks, "Missing Final Exam")
        self.assertEqual(bp.students[0].clo_scores, {"Q1__CLO1": 28.0})
        self.assertEqual(bp.students[1].grade_status, "DRP")
        self.assertEqual(bp.students[2].grade_status, "INC")
        self.assertEqual(bp.students[3].grade_status, "DRP")
        self.assertEqual(bp.students[4].grade_status, "INC")
        self.assertIn("Dela Cruz", bp.students[4].full_name)
        self.assertIn("Maria", bp.students[4].full_name)


class TestDynamicStudentRowScaling(unittest.TestCase):
    def test_01_five_real_students_exact_rows_class_average_and_no_dummy_rows(self):
        students = [_make_student(i, q1=70 + i * 5, mte=75 + i * 4, q2=72 + i * 4, fte=78 + i * 3) for i in range(1, 6)]
        bp = _make_narrow_blueprint(students=students)
        xlsx_bytes = excel_generator.generate_class_record_workbook(bp, doc=None)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
        ws = wb["EE 211_EE 2A"]

        # Rows 18..22 contain ONLY the 5 real students
        for idx, st in enumerate(students):
            r = 18 + idx
            self.assertEqual(ws.cell(row=r, column=1).value, idx + 1)
            self.assertEqual(ws.cell(row=r, column=2).value, st.student_id)
            self.assertEqual(ws.cell(row=r, column=3).value, st.full_name)

        # No dummy "Student #6" or "2026-1006" anywhere on Sheet 2
        all_texts = _collect_sheet_text(ws)
        for txt in all_texts:
            self.assertNotIn("Student #6", txt)
            self.assertNotIn("2026-1006", txt)
            self.assertNotRegex(txt, r"^Student #\d+$")

        # Row 23: ---nothing follows--- immediately below last_student_row (no gray bar splitting table)
        self.assertEqual(ws["C23"].value, "---nothing follows---")

        cols = _find_sheet2_columns(ws)
        self.assertTrue(cols["item_score_cols"])
        self.assertTrue(cols["cat_grade_cols"])
        self.assertTrue(cols["term_grade_cols"])
        self.assertIsNotNone(cols["afg_col"])
        self.assertIsNotNone(cols["afg_rnd_col"])
        self.assertTrue(cols["sa_clo_cols"])
        self.assertTrue(cols["clo_final_cols"])

        # Bottom CLASS AVERAGE summary strip (Cols F:N) with =IFERROR(AVERAGE(...),"")
        avg_hdr_row = None
        for r in range(25, ws.max_row + 1):
            if ws.cell(row=r, column=6).value == "CLASS AVERAGE":
                avg_hdr_row = r
                break
        self.assertIsNotNone(avg_hdr_row, "Expected 'CLASS AVERAGE' summary strip in Col F")
        self.assertEqual(ws.cell(row=avg_hdr_row + 1, column=6).value, "MG Avg")
        self.assertEqual(ws.cell(row=avg_hdr_row + 1, column=8).value, "FG Avg")
        self.assertEqual(ws.cell(row=avg_hdr_row + 1, column=10).value, "AFG Avg")
        self.assertEqual(ws.cell(row=avg_hdr_row + 1, column=12).value, "AFG Rounded Avg")

        mg_let = get_column_letter(cols["term_grade_cols"][0])
        fg_let = get_column_letter(cols["term_grade_cols"][1])
        afg_let = get_column_letter(cols["afg_col"])
        afg_rnd_let = get_column_letter(cols["afg_rnd_col"])
        for col_i, expected_let in [(6, mg_let), (8, fg_let), (10, afg_let), (12, afg_rnd_let)]:
            f_val = str(ws.cell(row=avg_hdr_row + 2, column=col_i).value or "")
            self.assertTrue(
                f_val.upper().startswith("=IFERROR(AVERAGE("),
                f"Expected IFERROR(AVERAGE(...)) in row {avg_hdr_row + 2} col {col_i}, got {f_val!r}",
            )
            self.assertIn(f"{expected_let}18:{expected_let}22", f_val.replace("$", ""))

        _assert_no_overlapping_merged_cells(self, ws)

    def test_02_thirty_one_real_students_scaling_and_zero_overlaps(self):
        students = [_make_student(i) for i in range(1, 32)]
        bp = _make_narrow_blueprint(students=students)
        xlsx_bytes = excel_generator.generate_class_record_workbook(bp)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
        ws = wb["EE 211_EE 2A"]

        for idx, st in enumerate(students):
            r = 18 + idx
            self.assertEqual(ws.cell(row=r, column=2).value, st.student_id)
            self.assertEqual(ws.cell(row=r, column=3).value, st.full_name)

        self.assertEqual(ws["C49"].value, "---nothing follows---")
        cols = _find_sheet2_columns(ws)
        afg_let = get_column_letter(cols["afg_col"])
        avg_hdr_row = next(
            r for r in range(50, ws.max_row + 1) if ws.cell(row=r, column=6).value == "CLASS AVERAGE"
        )
        self.assertIn(
            f"{afg_let}18:{afg_let}48",
            str(ws.cell(row=avg_hdr_row + 2, column=10).value or "").replace("$", ""),
        )
        _assert_no_overlapping_merged_cells(self, ws)

    def test_03_zero_students_renders_10_clean_template_rows(self):
        bp = _make_narrow_blueprint(students=[])
        xlsx_bytes = excel_generator.generate_class_record_workbook(bp)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
        ws = wb["EE 211_EE 2A"]

        for idx in range(10):
            r = 18 + idx
            self.assertEqual(ws.cell(row=r, column=1).value, idx + 1)
            self.assertIn(ws.cell(row=r, column=2).value, ("", None))
            self.assertIn(ws.cell(row=r, column=3).value, ("", None))

        for txt in _collect_sheet_text(ws):
            self.assertNotIn("Student #1", txt)
            self.assertNotIn("2026-1001", txt)

        self.assertEqual(ws["C28"].value, "---nothing follows---")
        _assert_no_overlapping_merged_cells(self, ws)


class TestMetadataSignatoriesAndCoercion(unittest.TestCase):
    def test_01_setup_sheet_full_metadata_dates_and_iga_ied(self):
        students = [_make_student(i) for i in range(1, 6)]
        bp = _make_narrow_blueprint(
            students=students,
            faculty_rank="Associate Professor III",
            campus="Obrero Campus",
            item_date="2026-09-10",
        )
        xlsx_bytes = excel_generator.generate_class_record_workbook(bp)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
        ws_setup = wb["Setup"]

        meta_map = {}
        for r in range(1, 30):
            k = ws_setup.cell(row=r, column=1).value
            v = ws_setup.cell(row=r, column=2).value
            if isinstance(k, str) and k.strip():
                meta_map[k.strip()] = v

        self.assertEqual(meta_map.get("Campus"), "Obrero Campus")
        self.assertEqual(meta_map.get("College"), "COLLEGE OF ENGINEERING")
        self.assertEqual(meta_map.get("Degree Program"), "Bachelor of Science in Electrical Engineering")
        self.assertEqual(meta_map.get("Instructor Rank"), "Associate Professor III")
        self.assertEqual(meta_map.get("Program Head"), "Charito O. Claro")
        self.assertEqual(meta_map.get("College Dean"), "Joie D. Cataytay")
        self.assertEqual(meta_map.get("No. of Students"), 5)

        # Locate Assessment Setup header row and verify Date column
        setup_hdr_row = None
        for r in range(1, ws_setup.max_row + 1):
            row_vals = [ws_setup.cell(row=r, column=c).value for c in range(1, ws_setup.max_column + 1)]
            if "Label" in row_vals and "Total Points" in row_vals:
                setup_hdr_row = r
                break
        self.assertIsNotNone(setup_hdr_row)
        hdr_vals = [ws_setup.cell(row=setup_hdr_row, column=c).value for c in range(1, ws_setup.max_column + 1)]
        self.assertIn("Date", hdr_vals)
        date_col = hdr_vals.index("Date") + 1
        self.assertEqual(ws_setup.cell(row=setup_hdr_row + 1, column=date_col).value, "2026-09-10")

        # Locate CLO Setup table header row and verify IGA and I-E-D columns
        clo_hdr_row = None
        for r in range(setup_hdr_row + 1, ws_setup.max_row + 1):
            if ws_setup.cell(row=r, column=1).value == "CLO#":
                clo_hdr_row = r
                break
        self.assertIsNotNone(clo_hdr_row)
        clo_hdrs = [str(ws_setup.cell(row=clo_hdr_row, column=c).value or "").strip() for c in range(1, ws_setup.max_column + 1)]
        self.assertIn("IGA", clo_hdrs)
        self.assertTrue(
            any("I-E-D" in h.upper() or "IED" in h.upper() for h in clo_hdrs),
            f"Expected I-E-D column in {clo_hdrs}",
        )
        iga_col = clo_hdrs.index("IGA") + 1
        ied_col = next(i + 1 for i, h in enumerate(clo_hdrs) if "I-E-D" in h.upper() or "IED" in h.upper())
        self.assertEqual(ws_setup.cell(row=clo_hdr_row + 1, column=iga_col).value, "IGA2")
        self.assertEqual(ws_setup.cell(row=clo_hdr_row + 1, column=ied_col).value, "E")

    def test_02_sheet2_row12_program_item_dates_and_numeric_coercion(self):
        st = _make_student(
            1,
            q1="45",
            mte="82.5",
            q2=70,
            fte="",
            clo_scores={"FTE__CLO2": "88"},
        )
        # Remove FTE from st.scores so FTE__CLO2 is resolved from clo_scores as string "88"
        st.scores.pop("FTE", None)
        bp = _make_narrow_blueprint(students=[st], item_date="2026-09-15")
        xlsx_bytes = excel_generator.generate_class_record_workbook(bp)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
        ws = wb["EE 211_EE 2A"]

        # Row 12 (A12:C12): clean gray-shaded unmerged empty cells matching sample;
        # full Program Name is populated on Setup, CLO Side Panel, and Sheet 3
        self.assertIsNone(ws["A12"].value)
        self.assertIsNone(ws["B12"].value)
        self.assertIsNone(ws["C12"].value)
        merged_strs = {str(r) for r in ws.merged_cells.ranges}
        self.assertNotIn("A12:B12", merged_strs)
        self.assertEqual(ws["A13"].alignment.horizontal, "right")
        self.assertEqual(ws["A14"].alignment.horizontal, "right")
        self.assertIn("Bachelor of Science in Electrical Engineering", _collect_sheet_text(ws))
        self.assertIn("Bachelor of Science in Electrical Engineering", _collect_sheet_text(wb["Setup"]))

        # Item column dates in rows 15-16 and numeric coercion on row 18
        q1_col = mte_col = fte_col = None
        for c_idx in range(4, ws.max_column + 1):
            lbl = ws.cell(row=10, column=c_idx).value
            if lbl == "Q1":
                q1_col = c_idx
            elif lbl == "MTE":
                mte_col = c_idx
            elif lbl == "FTE":
                fte_col = c_idx
        self.assertIsNotNone(q1_col)
        self.assertIsNotNone(mte_col)
        self.assertIsNotNone(fte_col)

        self.assertEqual(ws.cell(row=15, column=q1_col).value, "2026-09-15")
        self.assertEqual(ws.cell(row=15, column=mte_col).value, "2026-10-10")

        v_q1 = ws.cell(row=18, column=q1_col).value
        v_mte = ws.cell(row=18, column=mte_col).value
        v_fte = ws.cell(row=18, column=fte_col).value
        self.assertIsInstance(v_q1, (int, float))
        self.assertNotIsInstance(v_q1, bool)
        self.assertEqual(v_q1, 45)
        self.assertIsInstance(v_mte, float)
        self.assertEqual(v_mte, 82.5)
        self.assertIsInstance(v_fte, (int, float))
        self.assertEqual(v_fte, 88)

    def test_03_signatory_block_narrow_and_wide_with_rank_ph_and_dean(self):
        narrow_bp = _make_narrow_blueprint(
            students=[_make_student(i) for i in range(1, 5)],
            faculty_rank="Assistant Professor II",
        )
        wide_bp = _make_wide_blueprint(students=[_make_student(i) for i in range(1, 5)])

        for label, bp, expect_wide in [("narrow", narrow_bp, False), ("wide", wide_bp, True)]:
            with self.subTest(layout=label):
                xlsx_bytes = excel_generator.generate_class_record_workbook(bp)
                wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
                ws = wb["EE 211_EE 2A"]
                cols = _find_sheet2_columns(ws)
                if expect_wide:
                    self.assertGreaterEqual(cols["rem_col"], 28)
                else:
                    self.assertLess(cols["rem_col"], 28)

                _assert_no_overlapping_merged_cells(self, ws)

                # Extract signatory area text (between ---nothing follows--- and CO Assessment Tool)
                nf_row = None
                co_tool_row = ws.max_row
                for r in range(18, ws.max_row + 1):
                    if ws.cell(row=r, column=3).value == "---nothing follows---":
                        nf_row = r
                    if ws.cell(row=r, column=1).value == "CO Assessment Tool":
                        co_tool_row = r
                        break
                self.assertIsNotNone(nf_row)

                sig_texts = []
                for r in range(nf_row + 1, co_tool_row):
                    for c in range(1, cols["rem_col"] + 1):
                        val = ws.cell(row=r, column=c).value
                        if val is not None and str(val).strip():
                            sig_texts.append(str(val).strip())

                joined = "\n".join(sig_texts)
                self.assertIn("ELWIN JAY J. TANO", joined)
                self.assertTrue(
                    any("Assistant Professor II" in t and "Faculty" in t for t in sig_texts),
                    f"Expected Faculty role label with rank in {sig_texts}",
                )
                self.assertIn("CHARITO O. CLARO", joined)
                self.assertIn("Program Head", sig_texts)
                self.assertIn("JOIE D. CATAYTAY", joined)
                self.assertTrue(
                    any("College Dean" in t for t in sig_texts),
                    f"Expected 'College Dean' label in {sig_texts}",
                )

    def test_04_sheet3_clo_cqi_report_includes_ph_dean_and_outcome_summary(self):
        bp = _make_narrow_blueprint(students=[_make_student(i) for i in range(1, 5)])
        xlsx_bytes = excel_generator.generate_class_record_workbook(bp)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
        ws_rep = wb["CLO & CQI Report"]

        rep_texts = _collect_sheet_text(ws_rep)
        joined_lower = "\n".join(rep_texts).lower()
        self.assertIn("charito o. claro", joined_lower)
        self.assertIn("joie d. cataytay", joined_lower)
        self.assertIn("program head", joined_lower)
        self.assertIn("college dean", joined_lower)

        rep_lower_set = {t.strip().lower() for t in rep_texts}
        for lbl in ("passed", "failed", "dropped", "incomplete", "total"):
            self.assertTrue(
                any(lbl in t for t in rep_lower_set),
                f"Expected '{lbl}' in Sheet 3 CLO & CQI Report",
            )

        # Verify at least one summary cell links back to Sheet 2
        has_sheet2_link = any(
            isinstance(v, str) and "EE 211_EE 2A" in v and v.startswith("=")
            for v in rep_texts
        )
        self.assertTrue(has_sheet2_link, "Expected Sheet 3 summary/CO references linking to Sheet 2")


class TestSpecialStatusesSummariesAndSampleConformance(unittest.TestCase):
    def test_01_mixed_6_students_inc_drp_outcome_summary_and_transmuted_breakdown(self):
        # Base-50: score 100 -> AFG 100 (1.00), 80 -> 90 (1.75), 50 -> 75 (3.00), 20 -> 60 (5.00)
        students = [
            _make_student(1, q1=100, mte=100, q2=100, fte=100),
            _make_student(2, q1=80, mte=80, q2=80, fte=80),
            _make_student(3, q1=50, mte=50, q2=50, fte=50),
            _make_student(4, q1=20, mte=20, q2=20, fte=20),
            _make_student(5, q1=60, mte=60, q2=0, fte=0, grade_status="INC", remarks="Missing FTE"),
            _make_student(6, q1=30, mte=0, q2=0, fte=0, grade_status="DRP", remarks="Dropped"),
        ]
        bp = _make_narrow_blueprint(students=students)
        xlsx_bytes = excel_generator.generate_class_record_workbook(bp)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
        ws = wb["EE 211_EE 2A"]
        _assert_no_overlapping_merged_cells(self, ws)

        cols = _find_sheet2_columns(ws)
        afg_rnd_let = get_column_letter(cols["afg_rnd_col"])
        fin_col = cols["fin_col"]
        fin_let = get_column_letter(fin_col)
        rem_col = cols["rem_col"]
        rem_let = get_column_letter(rem_col)

        # Standard rows 18..21 keep exact VLOOKUP & IF(OR(...))
        for r in range(18, 22):
            v_fin = str(ws.cell(row=r, column=fin_col).value or "")
            self.assertTrue(v_fin.startswith(f"=VLOOKUP({afg_rnd_let}{r},"), v_fin)
            self.assertTrue(v_fin.endswith(",2,TRUE)"), v_fin)
            self.assertEqual(
                ws.cell(row=r, column=rem_col).value,
                f'=IF(OR({fin_let}{r}>3,{fin_let}{r}="UW"),"FAILED","PASSED")',
            )

        # Row 22 = INC, Row 23 = DRP
        self.assertEqual(ws.cell(row=22, column=fin_col).value, "INC")
        rem_inc = str(ws.cell(row=22, column=rem_col).value or "")
        self.assertIn("INCOMPLETE", rem_inc)
        self.assertIn("DROPPED", rem_inc)
        self.assertIn(f'{fin_let}22="INC"', rem_inc.replace("$", ""))

        self.assertEqual(ws.cell(row=23, column=fin_col).value, "DRP")
        rem_drp = str(ws.cell(row=23, column=rem_col).value or "")
        self.assertIn("INCOMPLETE", rem_drp)
        self.assertIn("DROPPED", rem_drp)
        self.assertIn(f'{fin_let}23="DRP"', rem_drp.replace("$", ""))

        # Grade Outcome Summary (Cols B-D) referencing rows 18..23
        summary_rows = {}
        for r in range(25, ws.max_row + 1):
            c_val = ws.cell(row=r, column=3).value
            if c_val in ("Passed", "Failed", "Dropped", "Incomplete", "TOTAL"):
                summary_rows[c_val] = r
        self.assertEqual(set(summary_rows.keys()), {"Passed", "Failed", "Dropped", "Incomplete", "TOTAL"})

        tot_r = summary_rows["TOTAL"]
        for lbl in ("Passed", "Failed", "Dropped", "Incomplete"):
            r_s = summary_rows[lbl]
            b_formula = str(ws.cell(row=r_s, column=2).value or "")
            d_formula = str(ws.cell(row=r_s, column=4).value or "")
            self.assertIn("COUNTIF(", b_formula)
            self.assertIn(f"{rem_let}18:{rem_let}23", b_formula.replace("$", ""))
            self.assertIn(f"B{r_s}", d_formula.replace("$", ""))
            self.assertIn(f"B{tot_r}", d_formula.replace("$", ""))

        tot_b = str(ws.cell(row=tot_r, column=2).value or "")
        self.assertTrue("SUM(" in tot_b.upper() or "+$B$" in tot_b, f"Unexpected TOTAL formula: {tot_b!r}")
        self.assertTrue(str(ws.cell(row=tot_r, column=4).value or "").startswith("="))

        # Transmuted Grade Breakdown (Cols F-N) covering all 12 brackets
        tgb_hdr_row = None
        for r in range(25, ws.max_row + 1):
            if ws.cell(row=r, column=6).value == "TRANSMUTED GRADE BREAKDOWN":
                tgb_hdr_row = r
                break
        self.assertIsNotNone(tgb_hdr_row, "Expected 'TRANSMUTED GRADE BREAKDOWN' header in Col F")

        left_expected = [1.00, 1.25, 1.50, 1.75, 2.00, 2.25]
        right_expected = [2.50, 2.75, 3.00, 5.00, "INC", "DRP"]
        found_brackets = []
        for offset in range(1, 7):
            r_b = tgb_hdr_row + offset
            lf = ws.cell(row=r_b, column=6).value
            lg = str(ws.cell(row=r_b, column=7).value or "")
            li = str(ws.cell(row=r_b, column=9).value or "")
            self.assertEqual(lf, left_expected[offset - 1])
            self.assertIn("COUNTIF(", lg)
            self.assertIn(f"{fin_let}18:{fin_let}23", lg.replace("$", ""))
            self.assertTrue(li.startswith("="))
            found_brackets.append(lf)

            rk = ws.cell(row=r_b, column=11).value
            rl = str(ws.cell(row=r_b, column=12).value or "")
            rn = str(ws.cell(row=r_b, column=14).value or "")
            self.assertEqual(rk, right_expected[offset - 1])
            self.assertIn("COUNTIF(", rl)
            self.assertIn(f"{fin_let}18:{fin_let}23", rl.replace("$", ""))
            if rk == 5.00:
                self.assertIn('"UW"', rl)
            self.assertTrue(rn.startswith("="))
            found_brackets.append(rk)

        self.assertEqual(
            found_brackets,
            [1.00, 2.50, 1.25, 2.75, 1.50, 3.00, 1.75, 5.00, 2.00, "INC", 2.25, "DRP"],
        )

    def test_02_sample_conformance_logos_page_setup_fonts_borders_and_no_rainbow(self):
        bp = _make_narrow_blueprint(students=[_make_student(i) for i in range(1, 6)])
        xlsx_bytes = excel_generator.generate_class_record_workbook(bp)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
        ws = wb["EE 211_EE 2A"]

        # Active sheet & freeze_panes matching sample
        self.assertEqual(wb.sheetnames.index(wb.active.title), 1)
        self.assertEqual(ws.freeze_panes, "D17")

        # 3 TwoCellAnchor PNG logos bounded to header rows (to.row <= 5) with exact sample dimensions
        self.assertEqual(len(ws._images), 3)
        for img in ws._images:
            self.assertEqual(type(img.anchor).__name__, "TwoCellAnchor")
            self.assertLessEqual(img.anchor.to.row, 5)
            self.assertEqual(getattr(img, "format", "png").lower(), "png")
        img_sizes = sorted((img.width, img.height) for img in ws._images)
        self.assertEqual(img_sizes, [(96, 84), (125, 110), (134, 112)])

        # Concise sample-parity headers & multi-CLO merged headers/weights check (wide blueprint)
        wide_bp = _make_wide_blueprint(students=[_make_student(i) for i in range(1, 4)])
        wide_wb = openpyxl.load_workbook(
            io.BytesIO(excel_generator.generate_class_record_workbook(wide_bp)),
            data_only=False,
        )
        wide_ws = wide_wb["EE 211_EE 2A"]
        wide_merged = {str(r) for r in wide_ws.merged_cells.ranges}
        mte_col = next(c for c in range(4, wide_ws.max_column + 1) if wide_ws.cell(10, c).value == "MTE")
        mte_s = get_column_letter(mte_col)
        mte_e = get_column_letter(mte_col + 1)
        self.assertIn(f"{mte_s}10:{mte_e}11", wide_merged)
        self.assertIn(f"{mte_s}12:{mte_e}12", wide_merged)
        self.assertEqual(wide_ws.cell(12, mte_col).value, 60)
        self.assertEqual(wide_ws.cell(13, mte_col).value, "CLO1")
        self.assertEqual(wide_ws.cell(13, mte_col + 1).value, "CLO2")
        self.assertEqual(wide_ws.cell(14, mte_col).value, 50)
        self.assertEqual(wide_ws.cell(14, mte_col + 1).value, 50)
        wide_texts = set(_collect_sheet_text(wide_ws))
        for expected_hdr in ("GROUP ACTIVITY GRADE", "QUIZ GRADE", "EXAM GRADE", "QUIZ CLO GRADE", "EXAM CLO GRADE"):
            self.assertIn(expected_hdr, wide_texts)

        # Portrait A4, exact margins, gridlines OFF
        self.assertFalse(ws.views.sheetView[0].showGridLines)
        self.assertEqual(ws.page_setup.orientation, ws.ORIENTATION_PORTRAIT)
        self.assertEqual(str(ws.page_setup.paperSize), "9")
        self.assertAlmostEqual(ws.page_margins.left, 0.7, places=2)
        self.assertAlmostEqual(ws.page_margins.right, 0.7, places=2)
        self.assertAlmostEqual(ws.page_margins.top, 0.75, places=2)
        self.assertAlmostEqual(ws.page_margins.bottom, 0.75, places=2)
        self.assertAlmostEqual(ws.page_margins.header, 0.3, places=2)
        self.assertAlmostEqual(ws.page_margins.footer, 0.3, places=2)

        # Cinzel Bold 12pt on A2
        self.assertEqual(ws["A2"].font.name, "Cinzel Bold")
        self.assertEqual(ws["A2"].font.size, 12)

        # Zero Calibri and zero rainbow fills anywhere on Sheet 2
        rainbow_hex = {"7F1D1D", "1E3A8A", "0F766E", "4338CA"}
        for row in ws.iter_rows():
            for cell in row:
                if cell.value is not None:
                    self.assertNotEqual(cell.font.name, "Calibri", f"Calibri on {cell.coordinate}")
                if cell.fill and cell.fill.fill_type == "solid" and cell.fill.fgColor:
                    rgb = str(cell.fill.fgColor.rgb or "").upper()
                    for bad in rainbow_hex:
                        self.assertFalse(rgb.endswith(bad), f"Rainbow fill {rgb} at {cell.coordinate}")

        # Header Arial Narrow 9pt + C0C0C0 shading + thin black borders
        cols = _find_sheet2_columns(ws)
        rem_let = get_column_letter(cols["rem_col"])
        for coord in ["A7", "C7", "A9", "C9", "A12", "C12", "D7", "D8", "D9", "D10", "D12", "D13", "D14", f"{rem_let}8"]:
            c = ws[coord]
            self.assertEqual(c.font.name, "Arial Narrow", coord)
            self.assertEqual(c.font.size, 9, coord)
            self.assertEqual(str(c.fill.fgColor.rgb)[-6:].upper(), "C0C0C0", coord)
            for side in (c.border.left, c.border.right, c.border.top, c.border.bottom):
                self.assertEqual(side.style, "thin", coord)
                self.assertTrue(str(side.color.rgb).upper().endswith("000000"), coord)


class TestApiMetadataHydration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp_boot = tempfile.TemporaryDirectory()
        boot_dir = cls._tmp_boot.name
        boot_courses = os.path.join(boot_dir, "courses")
        os.makedirs(boot_courses, exist_ok=True)
        boot_users = os.path.join(boot_dir, "users.json")
        boot_students = os.path.join(boot_dir, "students.json")
        boot_exports = os.path.join(boot_dir, "exports")
        os.makedirs(boot_exports, exist_ok=True)
        with open(boot_users, "w", encoding="utf-8") as f:
            json.dump({}, f)
        with open(boot_students, "w", encoding="utf-8") as f:
            json.dump({}, f)

        boot_patches = [
            patch.object(config, "USE_FIREBASE", False),
            patch.object(config, "DATA_DIR", boot_dir),
            patch.object(config, "DATABASE_PATH", os.path.join(boot_dir, "boot.db")),
            patch.object(config, "COURSES_DIR", boot_courses),
            patch.object(config, "STUDENTS_JSON_PATH", boot_students),
            patch.object(config, "USERS_JSON_PATH", boot_users),
            patch.object(db_persistence, "DATA_DIR", boot_dir),
            patch.object(db_persistence, "DB_PATH", os.path.join(boot_dir, "boot.db")),
            patch.object(db_persistence, "COURSES_BASE_DIR", boot_courses),
            patch.object(db_persistence, "STUDENTS_JSON_PATH", boot_students),
            patch.object(db_persistence, "USERS_JSON_PATH", boot_users),
            patch.object(courses_store, "DATA_DIR", boot_dir),
            patch.object(courses_store, "COURSES_BASE_DIR", boot_courses),
            patch.object(student_store, "DATA_DIR", boot_dir),
            patch.object(student_store, "STUDENTS_FILE", boot_students),
            patch.object(student_store, "COURSES_BASE_DIR", boot_courses),
            patch.object(auth, "DATA_DIR", boot_dir),
            patch.object(auth, "USERS_FILE", boot_users),
        ]
        for p in boot_patches:
            p.start()
        try:
            import app as flask_app
            cls.flask_app = flask_app
        finally:
            for p in reversed(boot_patches):
                p.stop()

    @classmethod
    def tearDownClass(cls):
        cls._tmp_boot.cleanup()

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_data = self.tmpdir.name
        self.tmp_db = os.path.join(self.tmp_data, "test_hydrate.db")
        self.tmp_students = os.path.join(self.tmp_data, "students.json")
        self.tmp_courses = os.path.join(self.tmp_data, "courses")
        self.tmp_users = os.path.join(self.tmp_data, "users.json")
        self.tmp_exports = os.path.join(self.tmp_data, "exports")
        os.makedirs(self.tmp_courses, exist_ok=True)
        os.makedirs(self.tmp_exports, exist_ok=True)

        with open(self.tmp_students, "w", encoding="utf-8") as f:
            json.dump({}, f)
        with open(self.tmp_users, "w", encoding="utf-8") as f:
            json.dump({}, f)

        self.patches = [
            patch.object(config, "USE_FIREBASE", False),
            patch.object(config, "DATA_DIR", self.tmp_data),
            patch.object(config, "DATABASE_PATH", self.tmp_db),
            patch.object(config, "COURSES_DIR", self.tmp_courses),
            patch.object(config, "STUDENTS_JSON_PATH", self.tmp_students),
            patch.object(config, "USERS_JSON_PATH", self.tmp_users),
            patch.object(db_persistence, "DATA_DIR", self.tmp_data),
            patch.object(db_persistence, "DB_PATH", self.tmp_db),
            patch.object(db_persistence, "COURSES_BASE_DIR", self.tmp_courses),
            patch.object(db_persistence, "STUDENTS_JSON_PATH", self.tmp_students),
            patch.object(db_persistence, "USERS_JSON_PATH", self.tmp_users),
            patch.object(courses_store, "DATA_DIR", self.tmp_data),
            patch.object(courses_store, "COURSES_BASE_DIR", self.tmp_courses),
            patch.object(student_store, "DATA_DIR", self.tmp_data),
            patch.object(student_store, "STUDENTS_FILE", self.tmp_students),
            patch.object(student_store, "COURSES_BASE_DIR", self.tmp_courses),
            patch.object(auth, "DATA_DIR", self.tmp_data),
            patch.object(auth, "USERS_FILE", self.tmp_users),
            patch.object(self.flask_app, "EXPORTS_DIR", self.tmp_exports),
        ]
        for p in self.patches:
            p.start()

        self.flask_app.app.config["TESTING"] = True
        self.client = self.flask_app.app.test_client()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmpdir.cleanup()

    def test_01_post_export_excel_hydrates_blank_metadata_without_mutating_doc_or_stores(self):
        fac_user = {
            "username": "faculty_hydrated",
            "full_name": "Engr. Hydrated Faculty",
            "faculty_rank": "Assistant Professor IV",
            "email": "hydrated.faculty@usep.edu.ph",
            "role": "faculty",
            "workflow_roles": ["faculty"],
            "can_access_faculty_tools": True,
            "must_change_password": False,
        }

        course_doc = {
            "id": "c_hydrate_001",
            "course_id": "c_hydrate_001",
            "owner": "faculty_hydrated",
            "owner_username": "faculty_hydrated",
            "course_code": "CE 311",
            "course_title": "Structural Theory 1",
            "section": "BSCE 3B",
            "program_code": "CE",
            "program_name": "Bachelor of Science in Civil Engineering",
            "schedule": "TTh 10:00 AM - 11:30 AM",
            "room": "CE-202",
            "faculty_name": "Engr. Hydrated Faculty",
            "program_head": "Engr. Hydrated Program Head",
            "dean_name": "Engr. Hydrated College Dean",
            "semester_ay": "1st Semester, A.Y. 2026-2027",
            "workflow": {
                "status": "approved",
                "approval_stage": "approved",
                "approved": True,
                "is_locked": True,
                "dean_approved": True,
            },
            "blueprint": {
                "metadata": {
                    "course_code": "CE 311",
                    "course_title": "Structural Theory 1",
                    "section": "BSCE 3B",
                    "program_code": "CE",
                    "program_name": "Bachelor of Science in Civil Engineering",
                    "schedule": "TTh 10:00 AM - 11:30 AM",
                    "room": "CE-202",
                    "faculty_name": "Engr. Hydrated Faculty",
                    "program_head": "Engr. Hydrated Program Head",
                    "dean_name": "Engr. Hydrated College Dean",
                    "semester_ay": "1st Semester, A.Y. 2026-2027",
                },
                "students": [
                    {
                        "student_id": "2026-5001",
                        "last_name": "Santos",
                        "first_name": "Leo",
                        "scores": {"Q1": 85, "FE1": 90},
                        "clo_scores": {"Q1__CLO1": 85, "FE1__CLO1": 90},
                    }
                ],
            },
        }
        doc_snapshot = copy.deepcopy(course_doc)

        partial_bp = {
            "metadata": {
                "course_code": "CE 311",
                "course_title": "Structural Theory 1",
                "section": "BSCE 3B",
                "program_code": "",
                "program_name": "",
                "faculty_name": "",
                "faculty_rank": "",
                "program_head": "",
                "dean_name": "",
                "schedule": "",
                "room": "",
                "semester_ay": "1st Semester, A.Y. 2026-2027",
            },
            "course_outcomes": [
                {"co_id": "CLO1", "description": "Analyze statically determinate beams."}
            ],
            "categories": [
                {
                    "category_id": "MID_SA1",
                    "term": "Midterm",
                    "assessment_type": "SA",
                    "assessment_code": "SA1",
                    "name": "Quizzes",
                    "weight_pct": 100.0,
                    "items": [
                        {
                            "item_id": "Q1",
                            "name": "Quiz 1",
                            "max_score": 100.0,
                            "co_id": "CLO1",
                            "weight_pct": 100.0,
                            "clo_points": {"CLO1": 100.0},
                        }
                    ],
                },
                {
                    "category_id": "FIN_SA2",
                    "term": "Finals",
                    "assessment_type": "SA",
                    "assessment_code": "SA2",
                    "name": "Final Exam",
                    "weight_pct": 100.0,
                    "items": [
                        {
                            "item_id": "FE1",
                            "name": "Final Exam",
                            "max_score": 100.0,
                            "co_id": "CLO1",
                            "weight_pct": 100.0,
                            "clo_points": {"CLO1": 100.0},
                        }
                    ],
                },
            ],
            "students": [
                {
                    "student_id": "2026-5001",
                    "last_name": "Santos",
                    "first_name": "Leo",
                    "scores": {"Q1": 85, "FE1": 90},
                }
            ],
        }

        with patch("auth.current_user", return_value=fac_user), \
             patch.object(self.flask_app, "current_user", return_value=fac_user), \
             patch("auth.is_session_idle_expired", return_value=False), \
             patch("courses_store.find_course", return_value=course_doc), \
             patch("auth.get_user_by_username", return_value=fac_user, create=True), \
             patch("auth._load_users", return_value={"faculty_hydrated": fac_user}), \
             patch("courses_store.save_course") as mock_save_course, \
             patch("courses_store.save_course_doc") as mock_save_doc:
            resp = self.client.post(
                "/api/export-excel",
                json={"course_id": "c_hydrate_001", "blueprint": partial_bp},
            )

        self.assertEqual(resp.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(resp.data), data_only=False)
        ws = wb["CE 311_BSCE 3B"]

        # Verify hydrated metadata across Setup, Sheet 2 Side Panel, and Sheet 3
        self.assertEqual(ws["C9"].value, "TTh 10:00 AM - 11:30 AM")  # TIME
        self.assertEqual(ws["C10"].value, "CE-202")                  # ROOM
        self.assertIsNone(ws["C12"].value)                           # Row 12 clean gray cell on Sheet 2
        self.assertIn("Bachelor of Science in Civil Engineering", _collect_sheet_text(wb["Setup"]))
        self.assertIn("Bachelor of Science in Civil Engineering", "\n".join(_collect_sheet_text(wb["CLO & CQI Report"])))

        all_text = "\n".join(_collect_sheet_text(ws))
        self.assertIn("Bachelor of Science in Civil Engineering", all_text)
        self.assertIn("ENGR. HYDRATED FACULTY", all_text)
        self.assertIn("Assistant Professor IV", all_text)
        self.assertIn("ENGR. HYDRATED PROGRAM HEAD", all_text)
        self.assertIn("ENGR. HYDRATED COLLEGE DEAN", all_text)

        # Verify doc and stores were never mutated/saved
        self.assertEqual(course_doc, doc_snapshot)
        mock_save_course.assert_not_called()
        mock_save_doc.assert_not_called()


if __name__ == "__main__":
    unittest.main()
