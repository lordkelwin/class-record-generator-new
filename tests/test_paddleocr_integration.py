import io
import os
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
from PIL import Image, ImageDraw

import paddle_ocr_engine
import syllabus_parser


REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_sample_png_bytes(width: int = 800, height: int = 240, text: str = "Week 1 | DC Circuits") -> bytes:
    img = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(img)
    draw.text((24, 40), text, fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _create_fake_model_tree(root: Path, kinds=("det", "rec", "cls"), populate: bool = True) -> Path:
    for kind in kinds:
        d = root / kind
        d.mkdir(parents=True, exist_ok=True)
        if populate:
            (d / "inference.pdmodel").write_bytes(b"fake-pdmodel-bytes")
            (d / "inference.pdiparams").write_bytes(b"fake-pdiparams-bytes")
    return root


class TestPaddleOcrEngineUnit(unittest.TestCase):
    def setUp(self):
        paddle_ocr_engine.reset_paddleocr_singletons()

    def tearDown(self):
        paddle_ocr_engine.reset_paddleocr_singletons()

    def test_01_lazy_imports_and_safe_availability_when_missing(self):
        """Module import never loads paddleocr/paddle and is_paddleocr_available fails safely."""
        self.assertNotIn("paddle", sys.modules)
        with patch.dict(sys.modules, {"paddleocr": None}):
            self.assertFalse(paddle_ocr_engine.is_paddleocr_available())

        fake_mod = types.ModuleType("paddleocr")
        fake_mod.PaddleOCR = MagicMock()
        with patch.dict(sys.modules, {"paddleocr": fake_mod}):
            self.assertTrue(paddle_ocr_engine.is_paddleocr_available())

    def test_02_model_dir_loading_and_thread_safe_singleton(self):
        """Reads PADDLEOCR_MODEL_DIR det/rec/cls subdirs and reuses thread-safe singleton."""
        with tempfile.TemporaryDirectory() as tmp:
            model_dir = _create_fake_model_tree(Path(tmp) / "paddleocr")
            mock_instance = MagicMock()
            mock_instance.ocr.return_value = [
                [[[[10, 10], [190, 10], [190, 34], [10, 34]], ("CO1 Analyze", 0.96)]]
            ]
            mock_ctor = MagicMock(return_value=mock_instance)
            fake_mod = types.ModuleType("paddleocr")
            fake_mod.PaddleOCR = mock_ctor

            img_bytes = _make_sample_png_bytes()
            with patch.dict(os.environ, {"PADDLEOCR_MODEL_DIR": str(model_dir), "PADDLEOCR_ENABLE_PPSTRUCTURE": "0"}, clear=False), \
                 patch.dict(sys.modules, {"paddleocr": fake_mod}):
                results = []
                errors = []

                def _worker():
                    try:
                        results.append(paddle_ocr_engine.ocr_words_paddle(img_bytes, section_key="course_outcomes"))
                    except Exception as exc:
                        errors.append(exc)

                threads = [threading.Thread(target=_worker) for _ in range(4)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=5)

            self.assertEqual(errors, [])
            self.assertEqual(len(results), 4)
            self.assertEqual(mock_ctor.call_count, 1)
            _, ctor_kwargs = mock_ctor.call_args
            self.assertEqual(ctor_kwargs["use_angle_cls"], True)
            self.assertEqual(ctor_kwargs["lang"], "en")
            self.assertEqual(ctor_kwargs["use_gpu"], False)
            self.assertEqual(ctor_kwargs["show_log"], False)
            self.assertEqual(ctor_kwargs["det_model_dir"], str(model_dir / "det"))
            self.assertEqual(ctor_kwargs["rec_model_dir"], str(model_dir / "rec"))
            self.assertEqual(ctor_kwargs["cls_model_dir"], str(model_dir / "cls"))

    def test_03_word_box_conversion_and_proportional_splitting(self):
        """Converts polygons and splits multi-word lines proportionally along X for column reconstruction."""
        mock_instance = MagicMock()
        mock_instance.ocr.return_value = [[
            [[[40, 20], [160, 20], [160, 44], [40, 44]], ("Weeks", 0.98)],
            [[[280, 20], [520, 20], [520, 44], [280, 44]], ("Topics Covered", 0.95)],
            [[[640, 20], [820, 20], [820, 44], [640, 44]], ("Assessment", 0.97)],
            [[[40, 70], [160, 70], [160, 94], [40, 94]], ("Week 1-2", 0.94)],
            [[[280, 70], [560, 70], [560, 94], [280, 94]], ("Kirchhoff Voltage Law", 0.91)],
            [[[640, 70], [820, 70], [820, 94], [640, 94]], ("Quiz 1", 0.93)],
        ]]
        fake_mod = types.ModuleType("paddleocr")
        fake_mod.PaddleOCR = MagicMock(return_value=mock_instance)

        pil_img = Image.new("RGB", (900, 140), "white")
        np_img = np.asarray(pil_img, dtype=np.uint8)

        with patch.dict(os.environ, {"PADDLEOCR_ENABLE_PPSTRUCTURE": "0"}, clear=False), \
             patch.dict(sys.modules, {"paddleocr": fake_mod}):
            res_pil = paddle_ocr_engine.ocr_words_paddle(pil_img, section_key="learning_plan")
            res_np = paddle_ocr_engine.ocr_words_paddle(np_img, section_key="learning_plan")

        self.assertIsNotNone(res_pil)
        self.assertIsNotNone(res_np)
        words, pp_tables, eng, meta = res_pil
        self.assertEqual(eng, "paddleocr")
        self.assertEqual(pp_tables, [])
        self.assertEqual(meta["line_count"], 6)

        # Verify proportional X split for "Kirchhoff Voltage Law" inside [280..560]
        kvl_words = [w for w in words if w["text"] in ("Kirchhoff", "Voltage", "Law")]
        self.assertEqual([w["text"] for w in kvl_words], ["Kirchhoff", "Voltage", "Law"])
        self.assertEqual(kvl_words[0]["left"], 280)
        self.assertLess(kvl_words[0]["left"] + kvl_words[0]["width"], kvl_words[1]["left"])
        self.assertLess(kvl_words[1]["left"] + kvl_words[1]["width"], kvl_words[2]["left"])
        self.assertEqual(kvl_words[2]["left"] + kvl_words[2]["width"], 560)
        self.assertAlmostEqual(kvl_words[0]["conf"], 91.0, places=2)

        # Verify syllabus_parser layout reconstructor preserves 3-column table geometry
        layout_text, tables = syllabus_parser.reconstruct_layout_from_words(words, 900, 140)
        self.assertEqual(len(tables), 1)
        self.assertEqual(len(tables[0]), 2)
        self.assertEqual(tables[0][0], ["Weeks", "Topics Covered", "Assessment"])
        self.assertEqual(tables[0][1][0], "Week 1-2")
        self.assertEqual(tables[0][1][1], "Kirchhoff Voltage Law")
        self.assertEqual(tables[0][1][2], "Quiz 1")
        self.assertIn("Week 1-2 | Kirchhoff Voltage Law | Quiz 1", layout_text)

    def test_04_parse_ppstructure_html_table_and_optional_extraction(self):
        """_parse_ppstructure_html_table handles colspan/rowspan and PPStructure integrates cleanly."""
        html = (
            "<html><body><table>"
            "<thead><tr><th>Weeks</th><th>Hours</th><th colspan='2'>Topics &amp; ILO</th></tr></thead>"
            "<tbody>"
            "<tr><td rowspan='2'>Week 1</td><td>3 hrs</td><td>Ohms Law</td><td>Analyze circuits</td></tr>"
            "<tr><td>3 hrs</td><td>Power Law</td><td>Compute power</td></tr>"
            "</tbody></table></body></html>"
        )
        rows = paddle_ocr_engine._parse_ppstructure_html_table(html)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0], ["Weeks", "Hours", "Topics & ILO", ""])
        self.assertEqual(rows[1], ["Week 1", "3 hrs", "Ohms Law", "Analyze circuits"])
        self.assertEqual(rows[2], ["", "3 hrs", "Power Law", "Compute power"])

        mock_ocr = MagicMock()
        mock_ocr.ocr.return_value = [[
            [[[20, 20], [180, 20], [180, 44], [20, 44]], ("Week 1", 0.95)],
        ]]
        mock_pp = MagicMock(return_value=[
            {"type": "table", "bbox": [10, 10, 780, 200], "res": {"html": html}}
        ])
        fake_mod = types.ModuleType("paddleocr")
        fake_mod.PaddleOCR = MagicMock(return_value=mock_ocr)
        fake_mod.PPStructure = MagicMock(return_value=mock_pp)

        with patch.dict(os.environ, {"PADDLEOCR_ENABLE_PPSTRUCTURE": "1"}, clear=False), \
             patch.dict(sys.modules, {"paddleocr": fake_mod}):
            res = paddle_ocr_engine.ocr_words_paddle(_make_sample_png_bytes(), section_key="learning_plan")

        self.assertIsNotNone(res)
        words, pp_tables, eng, meta = res
        self.assertEqual(eng, "paddleocr")
        self.assertEqual(len(words), 2)
        self.assertEqual(len(pp_tables), 1)
        self.assertEqual(pp_tables[0][1][2], "Ohms Law")
        self.assertEqual(meta["ppstructure_tables"], 1)
        self.assertEqual(meta["psm_used"], "paddleocr_ppstructure")

    def test_05_download_models_cli_success_and_failure(self):
        """CLI --download-models copies det/rec/cls weights and fails non-zero when missing."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cache_root = _create_fake_model_tree(tmp_path / "cache")
            target_dir = tmp_path / "baked_models"

            mock_ocr_inst = MagicMock()
            mock_ocr_inst.det_model_dir = str(cache_root / "det")
            mock_ocr_inst.rec_model_dir = str(cache_root / "rec")
            mock_ocr_inst.cls_model_dir = str(cache_root / "cls")
            fake_mod = types.ModuleType("paddleocr")
            fake_mod.PaddleOCR = MagicMock(return_value=mock_ocr_inst)

            with patch.dict(sys.modules, {"paddleocr": fake_mod}):
                rc = paddle_ocr_engine.download_models(str(target_dir))
            self.assertEqual(rc, 0)
            for kind in ("det", "rec", "cls"):
                self.assertTrue((target_dir / kind / "inference.pdmodel").exists())

            # Failure case: missing cls weights must exit non-zero
            empty_cache = _create_fake_model_tree(tmp_path / "incomplete_cache", kinds=("det", "rec"), populate=True)
            mock_incomplete = MagicMock()
            mock_incomplete.det_model_dir = str(empty_cache / "det")
            mock_incomplete.rec_model_dir = str(empty_cache / "rec")
            mock_incomplete.cls_model_dir = str(empty_cache / "cls")
            fake_mod.PaddleOCR = MagicMock(return_value=mock_incomplete)
            bad_target = tmp_path / "bad_baked_models"
            with patch.dict(os.environ, {"HOME": str(tmp_path / "no_home"), "PADDLE_HOME": "", "PADDLEOCR_MODEL_DIR": ""}, clear=False), \
                 patch.dict(sys.modules, {"paddleocr": fake_mod}):
                rc_fail = paddle_ocr_engine.download_models(str(bad_target))
            self.assertNotEqual(rc_fail, 0)


class TestSyllabusParserPaddleIntegration(unittest.TestCase):
    def setUp(self):
        paddle_ocr_engine.reset_paddleocr_singletons()

    def tearDown(self):
        paddle_ocr_engine.reset_paddleocr_singletons()

    def test_06_run_built_in_ocr_prefers_paddleocr_and_extracts_png(self):
        """run_built_in_ocr prefers PaddleOCR, passes RGB image, and extract_syllabus_section_from_image_or_text works."""
        png_bytes = _make_sample_png_bytes(1000, 300)
        words_stub = [
            {"text": "Weeks", "left": 50, "top": 40, "width": 80, "height": 24, "conf": 98.0, "line_num": 1},
            {"text": "Topics", "left": 300, "top": 40, "width": 90, "height": 24, "conf": 97.0, "line_num": 2},
            {"text": "ILO", "left": 650, "top": 40, "width": 50, "height": 24, "conf": 97.0, "line_num": 3},
            {"text": "Assessment", "left": 920, "top": 40, "width": 130, "height": 24, "conf": 96.0, "line_num": 4},
            {"text": "Week", "left": 50, "top": 100, "width": 60, "height": 24, "conf": 95.0, "line_num": 5},
            {"text": "1-2", "left": 116, "top": 100, "width": 40, "height": 24, "conf": 95.0, "line_num": 5},
            {"text": "Nodal", "left": 300, "top": 100, "width": 70, "height": 24, "conf": 94.0, "line_num": 6},
            {"text": "Analysis", "left": 378, "top": 100, "width": 95, "height": 24, "conf": 94.0, "line_num": 6},
            {"text": "Solve", "left": 650, "top": 100, "width": 65, "height": 24, "conf": 93.0, "line_num": 7},
            {"text": "circuits", "left": 722, "top": 100, "width": 85, "height": 24, "conf": 93.0, "line_num": 7},
            {"text": "Quiz", "left": 920, "top": 100, "width": 55, "height": 24, "conf": 96.0, "line_num": 8},
            {"text": "1", "left": 982, "top": 100, "width": 18, "height": 24, "conf": 96.0, "line_num": 8},
        ]
        pp_tables_stub = [[
            ["Weeks", "Hours", "Topics", "ILO", "CLO", "TLA", "Assessment"],
            ["Week 1-2", "6 hours", "Nodal Analysis", "Solve node voltages", "CLO1", "Lecture", "Quiz 1"],
        ]]

        captured_args = {}

        def _fake_paddle(img_arg, section_key="learning_plan"):
            captured_args["mode"] = getattr(img_arg, "mode", None)
            captured_args["section_key"] = section_key
            return (words_stub, pp_tables_stub, "paddleocr", {"psm_used": "paddleocr_ppstructure"})

        with patch("paddle_ocr_engine.ocr_words_paddle", side_effect=_fake_paddle):
            res = syllabus_parser.run_built_in_ocr(png_bytes, section_key="learning_plan")
            api_dict, status = syllabus_parser.extract_syllabus_section_from_image_or_text(
                section_key="learning_plan",
                image_bytes=png_bytes,
                ocr_mode="default",
            )

        self.assertEqual(captured_args["mode"], "RGB")
        self.assertEqual(captured_args["section_key"], "learning_plan")
        self.assertEqual(res["engine"], "paddleocr")
        self.assertEqual(res["diagnostics"]["ppstructure_tables"], 1)
        self.assertEqual(res["tables"][0][1][2], "Nodal Analysis")

        self.assertEqual(status, 200)
        self.assertTrue(api_dict["success"])
        self.assertEqual(api_dict["engine"], "paddleocr")
        self.assertTrue(len(api_dict["data"]["learning_plan_table"]) >= 1)
        self.assertEqual(api_dict["data"]["learning_plan_table"][0]["topics"], "Nodal Analysis")

    def test_07_graceful_fallback_when_paddleocr_unavailable_or_errors(self):
        """Falls back cleanly to Tesseract -> WinRT when PaddleOCR is unavailable or raises."""
        png_bytes = _make_sample_png_bytes()
        tess_words = [
            {"text": "CO1:", "left": 40, "top": 40, "width": 60, "height": 24, "conf": 91.0, "line_num": 1},
            {"text": "Analyze", "left": 110, "top": 40, "width": 90, "height": 24, "conf": 90.0, "line_num": 1},
            {"text": "circuits", "left": 210, "top": 40, "width": 90, "height": 24, "conf": 90.0, "line_num": 1},
        ]

        with patch("paddle_ocr_engine.ocr_words_paddle", return_value=None), \
             patch.object(syllabus_parser, "_ocr_words_tesseract", return_value=(tess_words, "tesseract_default_ocr", {"psm_used": "6"})):
            res_none = syllabus_parser.run_built_in_ocr(png_bytes, section_key="course_outcomes")

        self.assertEqual(res_none["engine"], "tesseract_default_ocr")
        self.assertIn("CO1: Analyze circuits", res_none["raw_text"])

        with patch("paddle_ocr_engine.ocr_words_paddle", side_effect=RuntimeError("boom")), \
             patch.object(syllabus_parser, "_ocr_words_tesseract", return_value=None), \
             patch.object(syllabus_parser, "_ocr_words_winrt", return_value=(tess_words, "built_in_default_ocr", {"psm_used": "winrt_bbox"})):
            res_err = syllabus_parser.run_built_in_ocr(png_bytes, section_key="course_outcomes")

        self.assertEqual(res_err["engine"], "built_in_default_ocr")
        self.assertIn("CO1: Analyze circuits", res_err["raw_text"])

    def test_08_multipage_pdf_records_paddleocr_in_diagnostics(self):
        """Scanned and hybrid multi-page PDFs record 'paddleocr' in ocr_engines_used and diagnostics."""
        from fpdf import FPDF

        with tempfile.TemporaryDirectory() as tmp:
            png1 = Path(tmp) / "p1.png"
            png2 = Path(tmp) / "p2.png"
            png1.write_bytes(_make_sample_png_bytes(800, 240, "Page 1"))
            png2.write_bytes(_make_sample_png_bytes(800, 240, "Page 2"))

            # 1. Pure scanned image PDF (2 pages, embedded PNGs, no native text)
            scanned_pdf = Path(tmp) / "scanned.pdf"
            pdf_s = FPDF()
            pdf_s.add_page()
            pdf_s.image(str(png1), x=10, y=10, w=180)
            pdf_s.add_page()
            pdf_s.image(str(png2), x=10, y=10, w=180)
            pdf_s.output(str(scanned_pdf))

            # 2. Hybrid PDF (page 1 native text >= 45 alnum chars, page 2 scanned image)
            hybrid_pdf = Path(tmp) / "hybrid.pdf"
            pdf_h = FPDF()
            pdf_h.add_page()
            pdf_h.set_font("Helvetica", size=12)
            pdf_h.cell(0, 10, "University of Southeastern Philippines College of Engineering Course Syllabus EE 211")
            pdf_h.add_page()
            pdf_h.image(str(png2), x=10, y=10, w=180)
            pdf_h.output(str(hybrid_pdf))

            def _fake_paddle_pdf(_img, section_key="full_syllabus"):
                return (
                    [
                        {"text": "Week", "left": 40, "top": 40, "width": 60, "height": 22, "conf": 95.0, "line_num": 1},
                        {"text": "1", "left": 106, "top": 40, "width": 20, "height": 22, "conf": 95.0, "line_num": 1},
                        {"text": "Circuits", "left": 320, "top": 40, "width": 90, "height": 22, "conf": 94.0, "line_num": 2},
                    ],
                    [[["Weeks", "Topics"], ["Week 1", "Circuits"]]],
                    "paddleocr",
                    {"psm_used": "paddleocr_ppstructure"},
                )

            with patch("paddle_ocr_engine.ocr_words_paddle", side_effect=_fake_paddle_pdf):
                res_scanned = syllabus_parser.extract_pdf_multipage_with_diagnostics(str(scanned_pdf))
                res_hybrid = syllabus_parser.extract_pdf_multipage_with_diagnostics(str(hybrid_pdf))

        self.assertEqual(res_scanned["engine"], "paddleocr")
        self.assertEqual(res_scanned["diagnostics"]["ocr_pages"], 2)
        self.assertEqual(res_scanned["diagnostics"]["dpi"], 300)
        self.assertIn("paddleocr", res_scanned["diagnostics"]["ocr_engines_used"])
        self.assertEqual(res_scanned["diagnostics"]["page_breakdown"][0]["engine"], "paddleocr")

        self.assertEqual(res_hybrid["engine"], "hybrid_pdf_ocr")
        self.assertEqual(res_hybrid["diagnostics"]["native_pages"], 1)
        self.assertEqual(res_hybrid["diagnostics"]["ocr_pages"], 1)
        self.assertIn("paddleocr", res_hybrid["diagnostics"]["ocr_engines_used"])
        self.assertIn("paddleocr", res_hybrid["diagnostics"]["page_breakdown"][1]["ocr_engines"])

    def test_09_dockerfile_and_requirements_static_assertions(self):
        """Dockerfile & requirements.txt bake PaddleOCR Linux dependencies and pre-cached weights."""
        req_text = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("numpy>=1.24.0,<2.0.0", req_text)
        self.assertIn("paddlepaddle==2.6.2; sys_platform == 'linux'", req_text)
        self.assertIn("paddleocr==2.9.1; sys_platform == 'linux'", req_text)
        self.assertIn("setuptools>=68.0.0; sys_platform == 'linux'", req_text)

        docker_text = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
        for pkg in (
            "libgomp1",
            "libgl1",
            "libglib2.0-0",
            "libsm6",
            "libxext6",
            "libxrender1",
            "poppler-utils",
            "tesseract-ocr",
            "tzdata",
            "fonts-liberation",
            "fonts-dejavu-core",
            "curl",
        ):
            self.assertIn(pkg, docker_text, f"Missing apt package {pkg} in Dockerfile")

        for env_kv in (
            "PADDLEOCR_MODEL_DIR=/app/models/paddleocr",
            "PADDLE_HOME=/app/models/paddleocr",
            "HOME=/app",
            "OMP_NUM_THREADS=2",
            "FLAGS_use_mkldnn=0",
        ):
            self.assertIn(env_kv, docker_text, f"Missing ENV {env_kv} in Dockerfile")

        dl_cmd = "python paddle_ocr_engine.py --download-models /app/models/paddleocr"
        self.assertIn(dl_cmd, docker_text)
        self.assertLess(
            docker_text.index(dl_cmd),
            docker_text.index("COPY . ."),
            "Model download must precede COPY . . for Docker layer caching",
        )


if __name__ == "__main__":
    unittest.main()
