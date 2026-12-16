"""
Tests for:
1. Main Class Record sheet ({Course}_{Section}) conformance to samples/class record.xlsx
   (top institutional header, 3 BytesIO-backed logos, Arial Narrow 9pt / C0C0C0 shading,
   thin black borders, gridlines off, A4 portrait fit-to-1-page-wide, AFG Rounded & VLOOKUP).
2. Strict Program Head / Associate Dean signature & date gating on CLO Assessment Report
   exports (clo_report_pdf_generator.py & clo_evaluation_excel_generator.py) using
   clo_report_workflow (never falling back to Syllabus workflow.signatures).

All tests run with USE_FIREBASE=false and isolated fixtures without touching data/.
"""

import base64
import io
import os
import unittest

import openpyxl
from openpyxl.utils import get_column_letter
from PIL import Image as PILImage
from pypdf import PdfReader

os.environ["USE_FIREBASE"] = "false"

import clo_evaluation_excel_generator
import clo_report_pdf_generator
import excel_generator
import sample_syllabus


def _make_png_data_url(color=(10, 20, 30, 255)) -> str:
    buf = io.BytesIO()
    PILImage.new("RGBA", (40, 16), color).save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _build_doc_with_syllabus_sigs(clo_wf=None):
    bp = sample_syllabus.get_default_blueprint(include_sample_scores=True)
    bp.metadata.faculty_name = "Elwin Jay J. Tano"
    bp.metadata.program_head = "Charito O. Claro"

    syl_fac_sig = _make_png_data_url((10, 10, 10, 255))
    syl_ph_sig = _make_png_data_url((200, 10, 10, 255))

    doc = {
        "id": "c_test_sig_gate",
        "course_code": bp.metadata.course_code,
        "course_title": bp.metadata.course_title,
        "faculty_name": bp.metadata.faculty_name,
        "program_head": bp.metadata.program_head,
        "workflow": {
            "status": "approved",
            "approved": True,
            "signatures": [
                {
                    "role": "faculty",
                    "role_key": "faculty",
                    "full_name": "Elwin Jay J. Tano",
                    "signed_at": "2026-01-02T09:00:00+08:00",
                    "signature_data": syl_fac_sig,
                },
                {
                    "role": "program_head",
                    "role_key": "program_head",
                    "full_name": "Syllabus Only Signer",
                    "signed_at": "2026-01-05T10:00:00+08:00",
                    "signature_data": syl_ph_sig,
                },
            ],
        },
        "blueprint": bp.to_dict(),
    }
    if clo_wf is not None:
        doc["clo_report_workflow"] = clo_wf
    return bp, doc


def _find_clo_sig_rows(ws):
    for r in range(1, ws.max_row + 1):
        if ws.cell(row=r, column=1).value == "Prepared by:" and ws.cell(row=r, column=4).value == "Reviewed and Noted by:":
            return r, r + 1, r + 2, r + 3, r + 4
    raise AssertionError("Signatory block ('Prepared by:' / 'Reviewed and Noted by:') not found")


class TestClassRecordExcelAndCloSigGate(unittest.TestCase):
    def test_01_class_record_sheet_conforms_to_sample_blueprint(self):
        bp = sample_syllabus.get_default_blueprint(include_sample_scores=True)
        xlsx_bytes = excel_generator.generate_class_record_workbook(bp)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)

        self.assertEqual(wb.sheetnames, ["Setup", "EE 211_EE 2A", "CLO & CQI Report"])
        ws = wb["EE 211_EE 2A"]

        # Gridlines off, Portrait A4 fit-to-1-page-wide, and exact sample margins
        self.assertFalse(ws.views.sheetView[0].showGridLines)
        self.assertEqual(ws.page_setup.orientation, ws.ORIENTATION_PORTRAIT)
        self.assertEqual(str(ws.page_setup.paperSize), "9")
        self.assertTrue(ws.sheet_properties.pageSetUpPr.fitToPage)
        self.assertEqual(ws.page_setup.fitToWidth, 1)
        self.assertEqual(ws.page_setup.fitToHeight, 0)
        self.assertAlmostEqual(ws.page_margins.left, 0.7, places=2)
        self.assertAlmostEqual(ws.page_margins.right, 0.7, places=2)
        self.assertAlmostEqual(ws.page_margins.top, 0.75, places=2)
        self.assertAlmostEqual(ws.page_margins.bottom, 0.75, places=2)
        self.assertAlmostEqual(ws.page_margins.header, 0.3, places=2)
        self.assertAlmostEqual(ws.page_margins.footer, 0.3, places=2)

        # Find REMARKS column, FINAL GRADE column & CLO side-panel column
        rem_col = None
        afg_col = None
        afg_rnd_col = None
        fin_col = None
        rpt_col = None
        final_grade_col = None
        for col_idx in range(1, ws.max_column + 1):
            v8 = ws.cell(row=8, column=col_idx).value
            if v8 == "FINAL GRADE":
                final_grade_col = col_idx
            elif v8 == "AVERAGE FINAL GRADE":
                afg_col = col_idx
            elif v8 == "AFG (Final, Rounded)":
                afg_rnd_col = col_idx
            elif v8 == "GRADES":
                fin_col = col_idx
            elif v8 == "REMARKS":
                rem_col = col_idx
            if ws.cell(row=9, column=col_idx).value == "COURSE LEARNING OUTCOME ASSESSMENT REPORT":
                rpt_col = col_idx

        self.assertIsNotNone(final_grade_col, "Expected 'FINAL GRADE' header matching sample")
        self.assertIsNotNone(afg_col)
        self.assertEqual(afg_rnd_col, afg_col + 1)
        self.assertEqual(fin_col, afg_col + 2)
        self.assertEqual(rem_col, afg_col + 3)
        self.assertIsNotNone(rpt_col)

        # Top header Rows 1-6 merged A1:<rem_let>6 with exact typography & bottom border on Row 6
        rem_let = get_column_letter(rem_col)
        merged_strs = {str(rng) for rng in ws.merged_cells.ranges}
        for r_i in range(1, 7):
            self.assertIn(f"A{r_i}:{rem_let}{r_i}", merged_strs)

        self.assertEqual(ws["A1"].value, "REPUBLIC OF THE PHILIPPINES")
        self.assertEqual(ws["A1"].font.name, "Arial")
        self.assertEqual(ws["A1"].font.size, 10)
        self.assertFalse(ws["A1"].font.bold)
        self.assertEqual(ws.row_dimensions[1].height, 13.8)

        self.assertEqual(ws["A2"].value, "University of Southeastern Philippines")
        self.assertEqual(ws["A2"].font.name, "Cinzel Bold")
        self.assertEqual(ws["A2"].font.size, 12)
        self.assertFalse(ws["A2"].font.bold)
        self.assertEqual(ws.row_dimensions[2].height, 15.0)

        self.assertEqual(ws["A3"].value, "COLLEGE OF ENGINEERING")
        self.assertEqual(ws["A3"].font.name, "Arial")
        self.assertEqual(ws["A3"].font.size, 9)

        self.assertEqual(ws["A4"].value, "Obrero, Davao City 8000")
        self.assertEqual(ws["A4"].font.name, "Arial")
        self.assertEqual(ws["A4"].font.size, 9)

        self.assertIsNone(ws["A5"].value)

        self.assertEqual(ws["A6"].value, "CLASS RECORD")
        self.assertEqual(ws["A6"].font.name, "Arial")
        self.assertEqual(ws["A6"].font.size, 10)
        for ci in range(1, rem_col + 1):
            self.assertEqual(ws.cell(row=6, column=ci).border.bottom.style, "thin")

        # Exact row heights matching samples/class record.xlsx
        self.assertEqual(ws.row_dimensions[1].height, 13.8)
        self.assertEqual(ws.row_dimensions[2].height, 15.0)
        for r_hi in range(3, 9):
            self.assertEqual(ws.row_dimensions[r_hi].height, 13.8, f"Row {r_hi} height")
        for r_lo in range(9, 19):
            self.assertEqual(ws.row_dimensions[r_lo].height, 13.2, f"Row {r_lo} height")

        # 3 TwoCellAnchor logos bounded cleanly within header rows (never overlapping Row 7)
        self.assertEqual(len(ws._images), 3)
        anchor_cols = sorted(img.anchor._from.col for img in ws._images)
        self.assertEqual(anchor_cols[0], 0)  # A1
        self.assertEqual(anchor_cols[1], max(1, rem_col - 3))  # 0-indexed col near rem_col - 3
        self.assertEqual(anchor_cols[2], rpt_col - 1)  # 0-indexed CLO side-panel col
        for img in ws._images:
            self.assertEqual(type(img.anchor).__name__, "TwoCellAnchor")
            self.assertLessEqual(img.width, 135)
            self.assertLessEqual(img.height, 115)
            self.assertLessEqual(img.anchor.to.row, 5)

        # No Calibri and no rainbow fills anywhere on Main Class Record sheet
        rainbow_hex = {"7F1D1D", "1E3A8A", "0F766E", "4338CA"}
        for row in ws.iter_rows():
            for cell in row:
                if cell.value is not None:
                    self.assertNotEqual(
                        cell.font.name,
                        "Calibri",
                        f"Unexpected Calibri font at {cell.coordinate}: {cell.value!r}",
                    )
                if cell.fill and cell.fill.fill_type == "solid" and cell.fill.fgColor:
                    rgb = str(cell.fill.fgColor.rgb or "").upper()
                    for bad in rainbow_hex:
                        self.assertFalse(
                            rgb.endswith(bad),
                            f"Unexpected rainbow fill {rgb} at {cell.coordinate}",
                        )

        # Header shading C0C0C0, Arial Narrow 9pt, thin black border
        for coord in ["A7", "C7", "A9", "C9", "D7", "D8", "D9", "D10", "D12", "D13", "D14", f"{rem_let}8"]:
            c = ws[coord]
            self.assertEqual(c.font.name, "Arial Narrow", f"{coord} font")
            self.assertEqual(c.font.size, 9, f"{coord} size")
            self.assertFalse(c.font.bold, f"{coord} bold")
            self.assertEqual(str(c.fill.fgColor.rgb)[-6:].upper(), "C0C0C0", f"{coord} fill")
            self.assertEqual(c.border.top.style, "thin", f"{coord} border")

        # AFG, AFG (Final, Rounded), VLOOKUP formulas & bold computed grades
        afg_let = get_column_letter(afg_col)
        afg_rnd_let = get_column_letter(afg_rnd_col)
        self.assertEqual(ws.column_dimensions[afg_rnd_let].width, 14.5)
        self.assertTrue(ws.cell(row=18, column=afg_col).font.bold)
        self.assertEqual(ws.cell(row=18, column=afg_col).number_format, "0.00")
        self.assertEqual(ws.cell(row=18, column=afg_rnd_col).value, f"=ROUND({afg_let}18,0)")
        self.assertEqual(ws.cell(row=18, column=afg_rnd_col).number_format, "0")
        self.assertTrue(ws.cell(row=18, column=afg_rnd_col).font.bold)
        self.assertTrue(str(ws.cell(row=18, column=fin_col).value).startswith(f"=VLOOKUP({afg_rnd_let}18,"))
        self.assertTrue(ws.cell(row=18, column=fin_col).font.bold)
        self.assertEqual(ws.cell(row=18, column=fin_col).number_format, "0.00")

        # Student name cell C18 left-aligned, vertical center; raw score cell D18 regular Arial Narrow 9pt
        self.assertEqual(ws["C18"].alignment.horizontal, "left")
        self.assertEqual(ws["C18"].alignment.vertical, "center")
        self.assertEqual(ws["D18"].font.name, "Arial Narrow")
        self.assertEqual(ws["D18"].font.size, 9)
        self.assertFalse(ws["D18"].font.bold)
        self.assertEqual(ws["D18"].number_format, "0")

        # Summary COUNTIF counts are bold Arial Narrow 9pt with thin borders
        found_total = False
        for r in range(20, ws.max_row + 1):
            if ws.cell(row=r, column=3).value == "Passed":
                cnt_cell = ws.cell(row=r, column=2)
                self.assertTrue(cnt_cell.font.bold)
                self.assertEqual(cnt_cell.font.name, "Arial Narrow")
                self.assertEqual(cnt_cell.border.top.style, "thin")
                self.assertIn(f"${rem_let}$18:", str(cnt_cell.value))
            if ws.cell(row=r, column=3).value == "TOTAL":
                found_total = True
                self.assertTrue(ws.cell(row=r, column=2).font.bold)
        self.assertTrue(found_total)

    def test_02_clo_report_pdf_and_excel_gate_unapproved_reviewer_signatures(self):
        fac_clo_sig = _make_png_data_url((0, 128, 0, 255))
        unapproved_states = [
            None,
            {"status": "draft", "signatures": [], "history": []},
            {
                "status": "for_program_head",
                "submitted_at": "2026-10-10T08:00:00+08:00",
                "signatures": [
                    {
                        "step": "faculty_submission",
                        "role_key": "faculty",
                        "role": "Faculty in Charge",
                        "name": "Elwin Jay J. Tano",
                        "signed_at": "2026-10-10T08:00:00+08:00",
                        "signature_data": fac_clo_sig,
                    }
                ],
            },
            {
                "status": "for_associate_dean",
                "is_owner_program_head": True,
                "submitted_at": "2026-10-10T08:00:00+08:00",
                "signatures": [],
            },
            {
                "status": "returned",
                "return_remarks": "Clarify CLO2 remarks",
                "signatures": [],
            },
        ]

        for clo_wf in unapproved_states:
            label = clo_wf.get("status") if isinstance(clo_wf, dict) else "missing"
            with self.subTest(state=label):
                bp, doc = _build_doc_with_syllabus_sigs(clo_wf=clo_wf)

                # 1. Excel check
                xlsx_bytes = clo_evaluation_excel_generator.generate_clo_evaluation_excel_bytes(bp, doc=doc)
                wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
                ws = wb.active

                sig_r1, sig_r2, sig_r3, sig_r4, sig_r5 = _find_clo_sig_rows(ws)

                # Printed name below line stays compatible, NEVER Syllabus PH signer
                self.assertIn("CHARITO", str(ws[f"D{sig_r3}"].value))
                self.assertNotIn("SYLLABUS ONLY SIGNER", str(ws[f"D{sig_r3}"].value))
                # Program Head approval date must be completely blank ("Date:")
                self.assertEqual(ws[f"D{sig_r5}"].value, "Date:")

                # No reviewer signature image at D34 (col=3 0-indexed)
                reviewer_imgs = [img for img in ws._images if img.anchor._from.col >= 3]
                self.assertEqual(len(reviewer_imgs), 0, f"Unexpected reviewer image in state={label}")

                # 2. PDF check
                pdf_bytes = clo_report_pdf_generator.generate_clo_report_pdf_bytes(bp, doc=doc)
                reader = PdfReader(io.BytesIO(pdf_bytes))
                full_text = "\n".join(p.extract_text() or "" for p in reader.pages)
                self.assertNotIn("Syllabus Only Signer", full_text)
                self.assertNotIn("SYLLABUS ONLY SIGNER", full_text)
                # Syllabus PH approval date must not leak
                self.assertNotIn("January 05, 2026", full_text)
                # Reviewer line must have blank Date: (only 1 non-empty Date: for Faculty, 1 bare "Date:")
                self.assertIn("Date:", full_text)
                # Ensure last page image count excludes any reviewer signature:
                # only 1 USeP header logo on page 1 (+1 faculty sig on last page if faculty signed)
                total_pdf_imgs = sum(len(p.images) for p in reader.pages)
                expected_imgs = 2  # header logo + faculty sig (either from clo_wf or syllabus faculty role)
                self.assertEqual(
                    total_pdf_imgs,
                    expected_imgs,
                    f"Expected only header logo + faculty sig in PDF for state={label}, got {total_pdf_imgs}",
                )

    def test_03_clo_report_pdf_and_excel_render_approved_ph_and_associate_dean(self):
        fac_sig = _make_png_data_url((0, 0, 128, 255))
        ph_sig = _make_png_data_url((20, 120, 20, 255))
        ad_sig = _make_png_data_url((120, 20, 120, 255))

        # Case A: Approved by Program Head with UTC timestamp that rolls to next day in PST (Oct 14 16:30Z -> Oct 15 00:30 PST)
        bp_ph, doc_ph = _build_doc_with_syllabus_sigs(
            clo_wf={
                "status": "approved",
                "approved_at": "2026-10-14T16:30:00Z",
                "approved_by": "faculty_claro",
                "approved_by_name": "Charito O. Claro",
                "signatures": [
                    {
                        "step": "faculty_submission",
                        "role_key": "faculty",
                        "role": "Faculty in Charge",
                        "name": "Elwin Jay J. Tano",
                        "signed_at": "2026-10-13T10:00:00+08:00",
                        "signature_data": fac_sig,
                    },
                    {
                        "step": "program_head",
                        "role_key": "program_head",
                        "role": "Program Head",
                        "name": "Charito O. Claro",
                        "signed_at": "2026-10-14T16:30:00Z",
                        "signature_data": ph_sig,
                    },
                ],
            }
        )

        xlsx_ph = clo_evaluation_excel_generator.generate_clo_evaluation_excel_bytes(bp_ph, doc=doc_ph)
        wb_ph = openpyxl.load_workbook(io.BytesIO(xlsx_ph), data_only=False)
        ws_ph = wb_ph.active
        _, _, ph_r3, ph_r4, ph_r5 = _find_clo_sig_rows(ws_ph)
        self.assertEqual(ws_ph[f"D{ph_r3}"].value, "CHARITO O. CLARO")
        self.assertEqual(ws_ph[f"D{ph_r4}"].value, "Program Head")
        self.assertEqual(ws_ph[f"D{ph_r5}"].value, "Date: October 15, 2026")
        self.assertEqual(ws_ph[f"A{ph_r5}"].value, "Date: October 13, 2026")
        self.assertEqual(len([img for img in ws_ph._images if img.anchor._from.col >= 3]), 1)

        pdf_ph = clo_report_pdf_generator.generate_clo_report_pdf_bytes(bp_ph, doc=doc_ph)
        r_ph = PdfReader(io.BytesIO(pdf_ph))
        txt_ph = "\n".join(p.extract_text() or "" for p in r_ph.pages)
        self.assertIn("CHARITO O. CLARO", txt_ph)
        self.assertIn("Program Head", txt_ph)
        self.assertIn("Date: October 15, 2026", txt_ph)
        self.assertEqual(sum(len(p.images) for p in r_ph.pages), 3)  # header logo + faculty sig + PH sig

        # Case B: Approved by Associate Dean (Program Head owned course) + approved=True compatibility
        bp_ad, doc_ad = _build_doc_with_syllabus_sigs(
            clo_wf={
                "status": "approved",
                "approved": True,
                "is_owner_program_head": True,
                "approved_at": "2026-11-20T09:15:00+08:00",
                "approved_by": "faculty_arenga",
                "approved_by_name": "Delan Zoe H. Arenga",
                "signatures": [
                    {
                        "step": "faculty_submission",
                        "role_key": "faculty",
                        "role": "Faculty in Charge",
                        "name": "Charito O. Claro",
                        "signed_at": "2026-11-19T14:00:00+08:00",
                        "signature_data": fac_sig,
                    },
                    {
                        "step": "associate_dean",
                        "role_key": "associate_dean",
                        "role": "Associate Dean",
                        "name": "Delan Zoe H. Arenga",
                        "signed_at": "2026-11-20T09:15:00+08:00",
                        "signature_data": ad_sig,
                    },
                ],
            }
        )

        xlsx_ad = clo_evaluation_excel_generator.generate_clo_evaluation_excel_bytes(bp_ad, doc=doc_ad)
        wb_ad = openpyxl.load_workbook(io.BytesIO(xlsx_ad), data_only=False)
        ws_ad = wb_ad.active
        _, _, ad_r3, ad_r4, ad_r5 = _find_clo_sig_rows(ws_ad)
        self.assertEqual(ws_ad[f"D{ad_r3}"].value, "DELAN ZOE H. ARENGA")
        self.assertEqual(ws_ad[f"D{ad_r4}"].value, "Associate Dean")
        self.assertEqual(ws_ad[f"D{ad_r5}"].value, "Date: November 20, 2026")
        self.assertEqual(len([img for img in ws_ad._images if img.anchor._from.col >= 3]), 1)

        pdf_ad = clo_report_pdf_generator.generate_clo_report_pdf_bytes(bp_ad, doc=doc_ad)
        r_ad = PdfReader(io.BytesIO(pdf_ad))
        txt_ad = "\n".join(p.extract_text() or "" for p in r_ad.pages)
        self.assertIn("DELAN ZOE H. ARENGA", txt_ad)
        self.assertIn("Associate Dean", txt_ad)
        self.assertIn("Date: November 20, 2026", txt_ad)
        self.assertEqual(sum(len(p.images) for p in r_ad.pages), 3)


if __name__ == "__main__":
    unittest.main()
