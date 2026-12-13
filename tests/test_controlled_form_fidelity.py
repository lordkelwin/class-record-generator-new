"""
Controlled Document Format Fidelity Tests (FM-USeP-MID-01 & FM-USeP-MID-02).

Verifies:
  1. FM-USeP-MID-01 (syllabus_pdf_generator.py) 1:1 alignment with samples/EE 211.docm:
     - 8.5 x 13 in Folio Landscape (330.2 x 215.9 mm) and 12.7 mm margins
     - Document Control Box (FM-USeP-MID-01, 01, 00, 05 January 2026, President)
     - Footer table (COURSE SYLLABUS IN ... | Page X of Y)
     - Exact section headings, Version Info checkboxes, CLO/FA/SA/LP/Ref tables, Signatory Block
  2. FM-USeP-MID-02 (syllabus_evaluation_form.py) 1:1 alignment with samples/Syllabus-Evaluation-Form_EE 211.docx:
     - 8.5 x 13 in Folio Portrait (215.9 x 330.2 mm)
     - FORM_INFO & Document Control Box (FM-USeP-MID-02, 01, 00, 05 January 2026, President)
     - Footer (College of Engineering | Page X of Y)
     - TBL[1]..TBL[8] headings, black/gray writer table, signatory blocks, Annex A checklist
  3. Cross-platform Windows + Linux (LiberationSans / DejaVu fallback) + bundled Cinzel font discovery.
"""

import io
import os
import tempfile
import unittest

import pdfplumber
from pypdf import PdfReader

import sample_syllabus
import syllabus_pdf_generator
import syllabus_evaluation_form


class TestControlledFormFidelity(unittest.TestCase):
    def test_01_mid01_syllabus_pdf_fidelity(self):
        """FM-USeP-MID-01 generates 330.2x215.9mm Landscape PDF matching EE 211.docm control box, sections, and signatories."""
        bp = sample_syllabus.get_default_blueprint(include_sample_scores=False)
        pdf_bytes = syllabus_pdf_generator.generate_usep_syllabus_pdf(bp, {"owner": "faculty_tano", "blueprint": bp.to_dict()})
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertGreaterEqual(len(reader.pages), 6)

        # Page dimensions: 330.2 x 215.9 mm -> 936.0 x 612.0 pt
        p0_box = reader.pages[0].mediabox
        self.assertAlmostEqual(float(p0_box.width) * 25.4 / 72.0, 330.2, delta=0.5)
        self.assertAlmostEqual(float(p0_box.height) * 25.4 / 72.0, 215.9, delta=0.5)

        pages_text = [page.extract_text() or "" for page in reader.pages]
        full_text = "\n".join(pages_text)
        p1_text = pages_text[0]

        # Document Control Box (TBL[0]) & Footer
        for token in (
            "FM-USeP-MID-01",
            "01",
            "00",
            "05 January 2026",
            "President",
            "University of Southeastern Philippines",
            "COURSE SYLLABUS IN EE 211",
            "COLLEGE OF ENGINEERING",
            "Page 1 of",
        ):
            self.assertIn(token, p1_text, f"Missing expected Page 1 token: {token}")

        # All official section headings
        expected_headings = [
            "PART I. UNIVERSITY INFORMATION",
            "PART II. PROGRAM INFORMATION",
            "PART III. DOCUMENT INFORMATION",
            "PART IV. FACULTY INFORMATION",
            "PART V. COURSE INFORMATION",
            "Course Learning Outcomes (CLOs)",
            "PART VI. ASSESSMENT ACTIVITIES",
            "PART VII. MEASUREMENT SYSTEM",
            "PART VIII. GRADING SYSTEM AND ASSESSMENT PLAN:",
            "PART IX. LEARNING PLAN",
            "PART X. REFERENCES/ARTICLES TO READ",
            "PART XI. CLASSROOM POLICIES",
        ]
        for heading in expected_headings:
            self.assertIn(heading, full_text, f"Missing section heading: {heading}")

        # Version Info checkboxes
        for opt in ("New", "Minor Revision", "Major Revision", "No Revision"):
            self.assertIn(opt, full_text, f"Missing Version Note option: {opt}")

        # Signatory Block
        for sig_lbl in ("Prepared by:", "Reviewed by:", "Approved:", "Faculty", "Program Head", "Dean"):
            self.assertIn(sig_lbl, full_text, f"Missing signatory label: {sig_lbl}")

        # Verify pdfplumber geometry on Page 1: header & footer span ~304.8 mm with ~12.7 mm margins
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            page1 = pdf.pages[0]
            rects = page1.rects
            self.assertTrue(len(rects) > 0, "Expected table/box rects on Page 1")
            min_x = min(r["x0"] for r in rects) * 25.4 / 72.0
            max_x = max(r["x1"] for r in rects) * 25.4 / 72.0
            self.assertAlmostEqual(min_x, 12.7, delta=0.6)
            self.assertAlmostEqual(max_x - min_x, 304.8, delta=0.8)

    def test_02_mid02_evaluation_form_fidelity(self):
        """FM-USeP-MID-02 generates 215.9x330.2mm Portrait PDF matching Syllabus-Evaluation-Form_EE 211.docx."""
        self.assertEqual(syllabus_evaluation_form.FORM_INFO["form_no"], "FM-USeP-MID-02")
        self.assertEqual(syllabus_evaluation_form.FORM_INFO["issue_status"], "01")
        self.assertEqual(syllabus_evaluation_form.FORM_INFO["revision_no"], "00")
        self.assertEqual(syllabus_evaluation_form.FORM_INFO["date_effective"], "05 January 2026")
        self.assertEqual(syllabus_evaluation_form.FORM_INFO["approved_by"], "President")

        bp = sample_syllabus.get_default_blueprint(include_sample_scores=False)
        cl = syllabus_evaluation_form.get_default_checklist_structure()
        cl["recommendations"] = "Ensure ILO alignment is explicit."
        cl["faculty_action_taken"] = "Updated ILO-CLO mapping in Part IX."
        cl["committee_members"] = [
            {"username": "faculty_claro", "name": "CHARITO O. CLARO", "role": "Review Committee Chair"},
            {"username": "faculty_basan", "name": "NIKKA SAMANTHA A. BASAN", "role": "Review Committee Member"},
            {"username": "faculty_ravida", "name": "KIM P. RAVIDA", "role": "Review Committee Member"},
        ]
        doc = {
            "id": "c_fidelity_test",
            "course_code": "EE 211",
            "course_title": "Electrical Circuits 1",
            "owner_name": "ELWIN JAY J. TANO",
            "blueprint": bp.to_dict(),
            "workflow": {
                "status": "for_dean_approval",
                "checklist": cl,
                "committee_members": cl["committee_members"],
                "signatures": [],
            },
        }

        pdf_bytes = syllabus_evaluation_form.generate_syllabus_evaluation_pdf(doc)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertGreaterEqual(len(reader.pages), 4)

        # Page dimensions: 215.9 x 330.2 mm -> 612.0 x 936.0 pt
        p0_box = reader.pages[0].mediabox
        self.assertAlmostEqual(float(p0_box.width) * 25.4 / 72.0, 215.9, delta=0.5)
        self.assertAlmostEqual(float(p0_box.height) * 25.4 / 72.0, 330.2, delta=0.5)

        pages_text = [page.extract_text() or "" for page in reader.pages]
        full_text = "\n".join(pages_text)
        p1_text = pages_text[0]

        for token in (
            "FM-USeP-MID-02",
            "01",
            "00",
            "05 January 2026",
            "President",
            "SYLLABUS EVALUATION FORM",
            "College of Engineering",
            "Page 1 of",
            "Choose One:",
            "Major Revision",
            "EVALUATION STATEMENT",
        ):
            self.assertIn(token, p1_text, f"Missing expected Page 1 token: {token}")

        for token in (
            "INTEGRATION AREA",
            "Recommendations for Course Syllabus Improvement",
            "REVIEWED BY:",
            "CONFORME:",
            "TO BE FILLED UP BY THE FACULTY SYLLABUS WRITER",
            "OBSERVED GAP",
            "ACTION TAKEN",
            "ENDORSED BY:",
            "APPROVED BY:",
            "Annex A",
            "COMPONENTS",
            "Conceive, Design, Implement, Operate (CDIO) Framework Checklist",
            "Fourth Industrial Revolution (FIRe) Checklist",
            "Cultural Sensitivity and Conflict Sensitivity Checklist",
            "Sustainable Development Goals Framework Alignment",
            "Gender and Development Framework Checklist",
            "Curriculum Mapping Alignment",
            "Other Comments:",
        ):
            self.assertIn(token, full_text, f"Missing expected FM-USeP-MID-02 token: {token}")

        # Verify pdfplumber header box is centered cleanly (~194.31 mm wide on 215.9 mm page)
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            page1 = pdf.pages[0]
            rects = page1.rects
            self.assertTrue(len(rects) > 0)
            min_x = min(r["x0"] for r in rects) * 25.4 / 72.0
            max_x = max(r["x1"] for r in rects) * 25.4 / 72.0
            self.assertAlmostEqual(min_x, (215.9 - 194.31) / 2.0, delta=0.6)
            self.assertAlmostEqual(max_x - min_x, 194.31, delta=0.6)

    def test_03_cross_platform_font_discovery_helpers(self):
        """Font discovery helpers resolve Windows Arial, Linux LiberationSans, DejaVu fallback, and bundled Cinzel-Bold."""
        with tempfile.TemporaryDirectory() as tmp:
            win_dir = os.path.join(tmp, "win_fonts")
            lib_dir = os.path.join(tmp, "liberation")
            dj_dir = os.path.join(tmp, "dejavu")
            base_dir = os.path.join(tmp, "app")
            os.makedirs(win_dir)
            os.makedirs(lib_dir)
            os.makedirs(dj_dir)
            os.makedirs(os.path.join(base_dir, "fonts"))

            def _touch(*parts):
                p = os.path.join(*parts)
                with open(p, "wb") as f:
                    f.write(b"")
                return p

            cinzel_p = _touch(base_dir, "fonts", "Cinzel-Bold.otf")

            # 1. Windows fonts present
            _touch(win_dir, "arial.ttf")
            _touch(win_dir, "arialbd.ttf")
            _touch(win_dir, "ARIALN.TTF")
            _touch(win_dir, "ARIALNB.TTF")
            _touch(win_dir, "times.ttf")
            _touch(win_dir, "timesbd.ttf")

            res_win = syllabus_pdf_generator.discover_pdf_fonts(win_fonts_dir=win_dir, linux_font_dirs=[lib_dir, dj_dir], base_dir=base_dir)
            self.assertTrue(res_win["has_ttf"])
            self.assertEqual(res_win["main"]["family"], "Arial")
            self.assertEqual(res_win["narrow"]["family"], "ArialNarrow")
            self.assertEqual(res_win["times"]["family"], "TimesNewRoman")
            self.assertEqual(res_win["cinzel"], cinzel_p)

            res_eval_win = syllabus_evaluation_form.discover_eval_pdf_fonts(win_fonts_dir=win_dir, linux_font_dirs=[lib_dir, dj_dir], base_dir=base_dir)
            self.assertTrue(res_eval_win["has_ttf"])
            self.assertEqual(res_eval_win["main"]["family"], "Arial")
            self.assertEqual(res_eval_win["cinzel"], cinzel_p)

            # 2. Linux container (missing C:/Windows/Fonts, Liberation Sans present)
            _touch(lib_dir, "LiberationSans-Regular.ttf")
            _touch(lib_dir, "LiberationSans-Bold.ttf")
            _touch(lib_dir, "LiberationSans-Italic.ttf")
            _touch(lib_dir, "LiberationSans-BoldItalic.ttf")
            _touch(lib_dir, "LiberationSansNarrow-Regular.ttf")
            _touch(lib_dir, "LiberationSansNarrow-Bold.ttf")
            _touch(lib_dir, "LiberationSerif-Regular.ttf")
            _touch(lib_dir, "LiberationSerif-Bold.ttf")

            missing_win = os.path.join(tmp, "no_win")
            res_lib = syllabus_pdf_generator.discover_pdf_fonts(win_fonts_dir=missing_win, linux_font_dirs=[lib_dir, dj_dir], base_dir=base_dir)
            self.assertTrue(res_lib["has_ttf"])
            self.assertEqual(res_lib["main"]["family"], "LiberationSans")
            self.assertEqual(res_lib["narrow"]["family"], "LiberationSansNarrow")
            self.assertEqual(res_lib["times"]["family"], "LiberationSerif")
            self.assertEqual(res_lib["cinzel"], cinzel_p)

            res_eval_lib = syllabus_evaluation_form.discover_eval_pdf_fonts(win_fonts_dir=missing_win, linux_font_dirs=[lib_dir, dj_dir], base_dir=base_dir)
            self.assertTrue(res_eval_lib["has_ttf"])
            self.assertEqual(res_eval_lib["main"]["family"], "LiberationSans")
            self.assertEqual(res_eval_lib["narrow"]["family"], "LiberationSansNarrow")

            # 3. Linux DejaVu fallback (no Windows, no Liberation)
            _touch(dj_dir, "DejaVuSans.ttf")
            _touch(dj_dir, "DejaVuSans-Bold.ttf")
            _touch(dj_dir, "DejaVuSerif.ttf")
            _touch(dj_dir, "DejaVuSerif-Bold.ttf")

            res_dj = syllabus_pdf_generator.discover_pdf_fonts(win_fonts_dir=missing_win, linux_font_dirs=[dj_dir], base_dir=base_dir)
            self.assertTrue(res_dj["has_ttf"])
            self.assertEqual(res_dj["main"]["family"], "DejaVuSans")
            self.assertIsNone(res_dj["narrow"])
            self.assertEqual(res_dj["times"]["family"], "DejaVuSerif")

            res_eval_dj = syllabus_evaluation_form.discover_eval_pdf_fonts(win_fonts_dir=missing_win, linux_font_dirs=[dj_dir], base_dir=base_dir)
            self.assertTrue(res_eval_dj["has_ttf"])
            self.assertEqual(res_eval_dj["main"]["family"], "DejaVuSans")

            # 4. Bare fallback (no TTFs anywhere)
            res_none = syllabus_pdf_generator.discover_pdf_fonts(win_fonts_dir=missing_win, linux_font_dirs=[], base_dir=tmp)
            self.assertFalse(res_none["has_ttf"])
            self.assertEqual(res_none["main"]["family"], "Helvetica")
            self.assertIsNone(res_none["cinzel"])


if __name__ == "__main__":
    unittest.main()
