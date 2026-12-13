"""
Generates an official University of Southeastern Philippines (USeP)
OBE Course Syllabus PDF (FM-USeP-MID-01, Issue Status 01, Rev 00)
in 8.5 x 13 in Folio Landscape format (330.2 x 215.9 mm).
"""

import os
import re
import base64
import tempfile
from typing import List, Dict, Any, Optional

from fpdf import FPDF
from fpdf.fonts import FontFace

import time_utils

from models import (
    SyllabusBlueprint,
    get_default_prereq_coreq_table,
    get_default_sdg_table,
    get_default_syllabus_assessment_activities,
    get_default_learning_plan_table,
    get_default_references_table,
    get_default_policies_table,
)


def _save_data_url_image(data_url: str) -> Optional[str]:
    """Helper to write data URL PNG/JPEG into a temp file for FPDF.
    Returns (path, is_temp) or path string; callers track temp files cleanly."""
    if not data_url or not isinstance(data_url, str):
        return None
    if not data_url.startswith("data:image"):
        if os.path.exists(data_url):
            return data_url
        return None
    try:
        header, b64_data = data_url.split(",", 1)
        ext = ".png" if "png" in header else ".jpg"
        raw_bytes = base64.b64decode(b64_data)
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=ext)
        tmp.write(raw_bytes)
        tmp.close()
        return tmp.name
    except Exception:
        return None


def _clean_text(val: Any, has_ttf: bool = True) -> str:
    """Sanitizes text for PDF rendering, supporting rich Arial TrueType glyphs without missing-glyph boxes."""
    if val is None:
        return ""
    s = str(val)
    replacements = {
        "\u2013": "–" if has_ttf else "-",
        "\u2014": "—" if has_ttf else "--",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2022": "•" if has_ttf else "*",
        "\u25cf": "•" if has_ttf else "*",
        "\u25aa": "•" if has_ttf else "-",
        "\u25ab": "•" if has_ttf else "-",
        "\u2713": "[X]",
        "\u2714": "[X]",
        "\u2717": "[x]",
        "\u2718": "[x]",
        "\u2611": "[X]",
        "\u2610": "[ ]",
        "\u2b1c": "[ ]",
        "\uf0fe": "[X]",
        "\uf0a8": "[ ]",
        "\u2192": "->" if not has_ttf else "→",
        "\u2265": ">=" if not has_ttf else "≥",
        "\u2264": "<=" if not has_ttf else "≤",
        "\u2026": "...",
        "\u00a0": " ",
        "\u200b": "",
        "\u200c": "",
        "\u200d": "",
        "\ufeff": "",
        "\t": "    ",
    }
    for k, v in replacements.items():
        s = s.replace(k, v)
    # Strip any high-plane emojis/symbols that Arial TTF lacks
    s = re.sub(r"[\U00010000-\U0010ffff]", "", s)
    if not has_ttf:
        return s.encode("latin-1", "replace").decode("latin-1")
    return s


def _safe_cinzel(val: Any) -> str:
    """Cinzel-Bold.otf supports standard Latin uppercase/lowercase; sanitize diacritics/symbols safely."""
    s = _clean_text(val, has_ttf=False)
    return s.encode("ascii", "ignore").decode("ascii").strip()


def discover_pdf_fonts(
    win_fonts_dir: str = "C:/Windows/Fonts",
    linux_font_dirs: Optional[List[str]] = None,
    base_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Discovers TrueType/OpenType fonts across Windows (Arial / Arial Narrow / Times New Roman)
    and Linux Cloud Run containers (Liberation Sans / Liberation Sans Narrow / Liberation Serif / DejaVu),
    plus bundled fonts/Cinzel-Bold.otf.
    """
    if base_dir is None:
        base_dir = os.path.dirname(os.path.abspath(__file__))
    if linux_font_dirs is None:
        linux_font_dirs = [
            "/usr/share/fonts/truetype/liberation",
            "/usr/share/fonts/truetype/liberation2",
            "/usr/share/fonts/truetype/dejavu",
            "/usr/share/fonts/truetype",
        ]

    def _find_first(candidates: List[str]) -> Optional[str]:
        for path in candidates:
            if path and os.path.exists(path):
                return path
        return None

    def _find_in_dirs(dirs: List[str], filename: str) -> Optional[str]:
        return _find_first([os.path.join(d, filename) for d in dirs])

    # 1. Main Sans (Arial -> Liberation Sans -> DejaVu Sans -> Helvetica)
    main_info: Dict[str, Any] = {"family": "Helvetica", "is_ttf": False}
    win_ar = os.path.join(win_fonts_dir, "arial.ttf")
    win_ar_b = os.path.join(win_fonts_dir, "arialbd.ttf")
    lib_r = _find_in_dirs(linux_font_dirs, "LiberationSans-Regular.ttf")
    lib_b = _find_in_dirs(linux_font_dirs, "LiberationSans-Bold.ttf")
    dj_r = _find_in_dirs(linux_font_dirs, "DejaVuSans.ttf")
    dj_b = _find_in_dirs(linux_font_dirs, "DejaVuSans-Bold.ttf")

    if os.path.exists(win_ar) and os.path.exists(win_ar_b):
        main_info = {
            "family": "Arial",
            "is_ttf": True,
            "regular": win_ar,
            "bold": win_ar_b,
            "italic": _find_first([os.path.join(win_fonts_dir, "ariali.ttf")]),
            "bold_italic": _find_first([os.path.join(win_fonts_dir, "arialbi.ttf")]),
        }
    elif lib_r and lib_b:
        main_info = {
            "family": "LiberationSans",
            "is_ttf": True,
            "regular": lib_r,
            "bold": lib_b,
            "italic": _find_in_dirs(linux_font_dirs, "LiberationSans-Italic.ttf"),
            "bold_italic": _find_in_dirs(linux_font_dirs, "LiberationSans-BoldItalic.ttf"),
        }
    elif dj_r and dj_b:
        main_info = {
            "family": "DejaVuSans",
            "is_ttf": True,
            "regular": dj_r,
            "bold": dj_b,
            "italic": _find_in_dirs(linux_font_dirs, "DejaVuSans-Oblique.ttf"),
            "bold_italic": _find_in_dirs(linux_font_dirs, "DejaVuSans-BoldOblique.ttf"),
        }

    # 2. Narrow Sans (Arial Narrow -> Liberation Sans Narrow -> Main fallback)
    narrow_info: Optional[Dict[str, Any]] = None
    win_an = os.path.join(win_fonts_dir, "ARIALN.TTF")
    win_an_b = os.path.join(win_fonts_dir, "ARIALNB.TTF")
    lib_nr = _find_in_dirs(linux_font_dirs, "LiberationSansNarrow-Regular.ttf")
    lib_nb = _find_in_dirs(linux_font_dirs, "LiberationSansNarrow-Bold.ttf")
    if os.path.exists(win_an) and os.path.exists(win_an_b):
        narrow_info = {
            "family": "ArialNarrow",
            "regular": win_an,
            "bold": win_an_b,
            "italic": _find_first([os.path.join(win_fonts_dir, "ARIALNI.TTF")]),
            "bold_italic": _find_first([os.path.join(win_fonts_dir, "ARIALNBI.TTF")]),
        }
    elif lib_nr and lib_nb:
        narrow_info = {
            "family": "LiberationSansNarrow",
            "regular": lib_nr,
            "bold": lib_nb,
            "italic": _find_in_dirs(linux_font_dirs, "LiberationSansNarrow-Italic.ttf"),
            "bold_italic": _find_in_dirs(linux_font_dirs, "LiberationSansNarrow-BoldItalic.ttf"),
        }

    # 3. Serif (Times New Roman -> Liberation Serif -> DejaVu Serif -> Times)
    times_info: Dict[str, Any] = {"family": "Times", "is_ttf": False}
    win_tm = os.path.join(win_fonts_dir, "times.ttf")
    win_tm_b = os.path.join(win_fonts_dir, "timesbd.ttf")
    lib_sr = _find_in_dirs(linux_font_dirs, "LiberationSerif-Regular.ttf")
    lib_sb = _find_in_dirs(linux_font_dirs, "LiberationSerif-Bold.ttf")
    dj_sr = _find_in_dirs(linux_font_dirs, "DejaVuSerif.ttf")
    dj_sb = _find_in_dirs(linux_font_dirs, "DejaVuSerif-Bold.ttf")
    if os.path.exists(win_tm) and os.path.exists(win_tm_b):
        times_info = {
            "family": "TimesNewRoman",
            "is_ttf": True,
            "regular": win_tm,
            "bold": win_tm_b,
            "italic": _find_first([os.path.join(win_fonts_dir, "timesi.ttf")]),
            "bold_italic": _find_first([os.path.join(win_fonts_dir, "timesbi.ttf")]),
        }
    elif lib_sr and lib_sb:
        times_info = {
            "family": "LiberationSerif",
            "is_ttf": True,
            "regular": lib_sr,
            "bold": lib_sb,
            "italic": _find_in_dirs(linux_font_dirs, "LiberationSerif-Italic.ttf"),
            "bold_italic": _find_in_dirs(linux_font_dirs, "LiberationSerif-BoldItalic.ttf"),
        }
    elif dj_sr and dj_sb:
        times_info = {
            "family": "DejaVuSerif",
            "is_ttf": True,
            "regular": dj_sr,
            "bold": dj_sb,
        }

    # 4. Bundled Cinzel Bold
    cinzel_path = _find_first(
        [
            os.path.join(base_dir, "fonts", "Cinzel-Bold.otf"),
            os.path.join(win_fonts_dir, "Cinzel-Bold.otf"),
        ]
        + [os.path.join(d, "Cinzel-Bold.otf") for d in linux_font_dirs]
    )

    return {
        "main": main_info,
        "narrow": narrow_info,
        "times": times_info,
        "cinzel": cinzel_path,
        "has_ttf": bool(main_info.get("is_ttf")),
    }


def _register_font_family(pdf: FPDF, info: Optional[Dict[str, Any]], fallback_family: str) -> tuple:
    """Registers a discovered font family on an FPDF instance and returns (family_name, registered_ttf)."""
    if not info or not info.get("regular"):
        return fallback_family, False
    fam = info["family"]
    try:
        pdf.add_font(fam, "", info["regular"])
        if info.get("bold"):
            pdf.add_font(fam, "B", info["bold"])
        if info.get("italic"):
            pdf.add_font(fam, "I", info["italic"])
        if info.get("bold_italic"):
            pdf.add_font(fam, "BI", info["bold_italic"])
        return fam, True
    except Exception:
        return fallback_family, False


class USePSyllabusPDF(FPDF):
    def __init__(
        self,
        course_code: str = "EE 211",
        course_title: str = "ELECTRICAL CIRCUITS 1",
        college: str = "COLLEGE OF ENGINEERING",
    ):
        # Official USeP Syllabus Folio format: 8.5 x 13 inches (215.9 mm x 330.2 mm) in Landscape
        super().__init__(orientation="L", unit="mm", format=(215.9, 330.2))
        self.course_code = course_code.strip()
        self.course_title = course_title.strip().upper()
        self.college = college.strip().upper()
        # 0.5 in (12.7 mm) margins matching samples/EE 211.docm pgMar
        self.set_margins(left=12.7, top=12.7, right=12.7)

        fonts = discover_pdf_fonts()
        self.font_main, self.has_ttf = _register_font_family(self, fonts["main"] if fonts["main"].get("is_ttf") else None, "Helvetica")
        self.font_narrow, _ = _register_font_family(self, fonts["narrow"], self.font_main)
        self.font_times, _ = _register_font_family(self, fonts["times"] if fonts["times"].get("is_ttf") else None, "Times")

        cinzel_path = fonts.get("cinzel")
        if cinzel_path and os.path.exists(cinzel_path):
            try:
                self.add_font("Cinzel", "B", cinzel_path)
                self.font_cinzel = "Cinzel"
            except Exception:
                self.font_cinzel = self.font_main
        else:
            self.font_cinzel = self.font_main

    def footer(self):
        # Match samples/EE 211.docm word/footer1.xml: [267.49, 37.39] = 304.88 mm
        self.set_y(-19.5)
        self.set_x(12.7)
        self.set_draw_color(0, 0, 0)
        self.set_line_width(0.28)
        self.set_font(self.font_narrow, "", 8.0)
        self.set_text_color(0, 0, 0)

        # Per FM-USeP-MID-01 guide: if harmonized course (GE, PE, NSTP), omit college name
        is_harmonized = any(self.course_code.upper().startswith(h) for h in ["GE ", "PE ", "NSTP ", "CWTS "])
        dash = "–" if self.has_ttf else "-"
        if is_harmonized:
            left_text = f"  COURSE SYLLABUS IN {self.course_code} {dash} {self.course_title}"
        else:
            left_text = f"  COURSE SYLLABUS IN {self.course_code} {dash} {self.course_title} | {self.college}"

        self.cell(267.49, 6.8, _clean_text(left_text, self.has_ttf), border=1, align="L")
        self.set_font(self.font_narrow, "", 8.0)
        self.cell(37.39, 6.8, f"Page {self.page_no()} of {{nb}}", border=1, align="C")


def _draw_page1_header_block(pdf: USePSyllabusPDF, meta):
    """Draws the FM-USeP-MID-01 Issue 01 Rev 00 Document Control Header & Logo matching samples/EE 211.docm TBL[0]."""
    x0 = 12.7
    y0 = 12.7
    logo_box_w = 33.25
    center_w = 198.44
    ctrl_label_w = 39.69
    ctrl_val_w = 33.34
    total_w = logo_box_w + center_w + ctrl_label_w + ctrl_val_w  # 304.72 mm
    row_h = 6.2
    total_h = row_h * 5  # 31.0 mm

    pdf.set_draw_color(0, 0, 0)
    pdf.set_line_width(0.28)

    # Logo box + University identity center box (matching DOCX TBL[0] 4-column grid)
    pdf.rect(x0, y0, logo_box_w, total_h)
    pdf.rect(x0 + logo_box_w, y0, center_w, total_h)

    # Embed USeP seal centered inside logo box
    base_dir = os.path.dirname(os.path.abspath(__file__))
    logo_path = os.path.join(base_dir, "static", "logo_1_Image39.jpg")
    if not os.path.exists(logo_path):
        logo_path = os.path.join(base_dir, "static", "image1.jpg")
    if os.path.exists(logo_path):
        try:
            pdf.image(logo_path, x=x0 + (logo_box_w - 27.0) / 2.0, y=y0 + 2.0, w=27.0, h=27.0)
        except Exception:
            pass

    # University text inside center box
    cx_text = x0 + logo_box_w
    pdf.set_xy(cx_text, y0 + 2.0)
    pdf.set_font(pdf.font_main, "", 9.0)
    pdf.cell(center_w, 4.2, "Republic of the Philippines", align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.set_x(cx_text)
    pdf.set_font(pdf.font_cinzel, "B", 15.0)
    uni_name = _safe_cinzel(meta.university or "University of Southeastern Philippines")
    pdf.cell(center_w, 5.8, uni_name, align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.set_x(cx_text)
    pdf.set_font(pdf.font_main, "", 8.5)
    addr_str = meta.address or "Iñigo St., Bo. Obrero, Davao City 8000"
    pdf.cell(center_w, 4.0, _clean_text(addr_str, pdf.has_ttf), align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.set_x(cx_text)
    pdf.cell(center_w, 4.0, "Telephone: (082) 227-8192", align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.set_x(cx_text)
    pdf.cell(center_w, 4.0, "Website: www.usep.edu.ph", align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.set_x(cx_text)
    pdf.cell(center_w, 4.0, "Email: president@usep.edu.ph", align="C", new_x="LMARGIN", new_y="NEXT")

    # Right control table (5 rows) - Strictly conforming to samples/EE 211.docm TBL[0]
    ctrl_rows = [
        ("Form No.", "FM-USeP-MID-01"),
        ("Issue Status", "01"),
        ("Revision No.", "00"),
        ("Date Effective", "05 January 2026"),
        ("Approved by", "President"),
    ]
    cx = x0 + logo_box_w + center_w
    for idx, (k, v) in enumerate(ctrl_rows):
        ry = y0 + idx * row_h
        pdf.set_xy(cx, ry)
        pdf.set_font(pdf.font_main, "", 8.5)
        pdf.cell(ctrl_label_w, row_h, f" {k}", border=1, align="L")
        pdf.set_font(pdf.font_main, "B" if idx == 0 else "", 8.5)
        pdf.cell(ctrl_val_w, row_h, f" {v}", border=1, align="L")

    # Title Bar right under control header (ALL CAPS bold, centered per official template)
    dash = "–" if pdf.has_ttf else "-"
    pdf.set_xy(x0, y0 + total_h)
    pdf.set_font(pdf.font_main, "B", 12.0)
    pdf.cell(
        total_w,
        7.5,
        _clean_text(f"COURSE SYLLABUS IN {meta.course_code} {dash} {meta.course_title.upper()}", pdf.has_ttf),
        border=1,
        align="C",
        new_x="LMARGIN",
        new_y="NEXT",
    )


def _extract_semester_ay(meta) -> tuple:
    """Reliably extracts (semester, academic_year) from metadata without placeholders."""
    raw = str(getattr(meta, "semester_ay", "") or "").strip()
    sem = str(getattr(meta, "semester", "") or "").strip()
    ay = str(getattr(meta, "academic_year", "") or "").strip()
    if not sem:
        if "," in raw:
            sem = raw.split(",")[0].strip()
        else:
            m_sem = re.search(r"((?:1st|2nd|First|Second|Summer)\s*Semester|Summer)", raw, re.I)
            sem = m_sem.group(0).strip() if m_sem else (raw or "1st Semester")
    if not ay:
        m_ay = re.search(r"(\d{4}\s*[-–]\s*\d{4})", raw)
        if m_ay:
            ay = m_ay.group(1).replace(" ", "")
        elif "," in raw:
            ay = raw.split(",")[-1].replace("A.Y.", "").replace("AY", "").strip()
        else:
            ay = "2026-2027"
    return sem, ay


def generate_usep_syllabus_pdf(bp: SyllabusBlueprint, doc: Optional[Dict[str, Any]] = None) -> bytes:
    """Generates the official 8.5x13 Landscape USeP OBE Course Syllabus PDF (FM-USeP-MID-01, Issue 01 Rev 00)."""
    meta = bp.metadata
    pdf = USePSyllabusPDF(course_code=meta.course_code, course_title=meta.course_title, college=meta.college)
    pdf.alias_nb_pages()
    pdf.set_auto_page_break(auto=True, margin=21.0)

    fn_main = pdf.font_main
    fn_narrow = pdf.font_narrow
    has_ttf = pdf.has_ttf

    margin_x = 12.7
    content_w = 304.8
    gray_hdr = FontFace(emphasis="BOLD", fill_color=(204, 204, 204))
    mint_exam = FontFace(emphasis="BOLD", fill_color=(193, 240, 199))
    bold_face = FontFace(emphasis="BOLD")
    cell_pad = (1.1, 1.5)
    temp_sig_files: List[str] = []

    try:
        # ==========================================================================
        # PAGE 1: DOCUMENT HEADER + PART I (UNIVERSITY INFO) & PART II (PROGRAM INFO)
        # ==========================================================================
        pdf.add_page()
        _draw_page1_header_block(pdf, meta)
        pdf.ln(2.0)

        # Part I & Part II Section Titles (12.7 mm L/R margins -> 304.8 mm total width)
        p1_left_w = 192.8
        p1_gap = 4.0
        p1_right_x = margin_x + p1_left_w + p1_gap
        p1_right_w = content_w - p1_left_w - p1_gap  # 108.0 mm

        y_start_p1 = pdf.get_y()
        pdf.set_font(fn_narrow, "B", 9.5)
        pdf.set_xy(margin_x, y_start_p1)
        pdf.cell(p1_left_w, 5.2, "PART I. UNIVERSITY INFORMATION", border=0)
        pdf.set_xy(p1_right_x, y_start_p1)
        pdf.cell(p1_right_w, 5.2, "PART II. PROGRAM INFORMATION", border=0, new_x="LMARGIN", new_y="NEXT")

        y_tables_p1 = y_start_p1 + 5.6

        # Temporarily hold auto page break during side-by-side layout on Page 1
        pdf.set_auto_page_break(auto=False)

        # Left Table: PART I (VISION, MISSION, GOALS, EDUCATIONAL PHILOSOPHY, IGAs)
        pdf.set_xy(margin_x, y_tables_p1)
        pdf.set_font(fn_main, "", 7.1)
        with pdf.table(
            col_widths=(23.5, 72.5, 28.0, 68.8),
            line_height=3.5,
            width=p1_left_w,
            align="L",
            text_align="LEFT",
            first_row_as_headings=False,
            padding=(0.9, 1.3),
        ) as t1:
            r = t1.row()
            r.cell("VISION", style=gray_hdr)
            r.cell("Premier research university transforming communities in the ASEAN and beyond.")
            r.cell("Principles for Teaching and Learning in the University", style=gray_hdr)
            r.cell(
                _clean_text(
                    "In all our educational endeavors, we strive to be continually guided by the following principles:\n"
                    "• Teaching and learning is based on science and evidence stemming from experience and reflections on the teaching practice.\n"
                    "• A conducive learning environment is founded on integrity and mutual respect, where learning is a co-construction among scholars.\n"
                    "• The learner is an active participant in the learning process to develop oneself and others' potential.\n"
                    "• A transformative learning experience is grounded in critical and reflective thinking and provides opportunities for practice, improvement, and action.",
                    has_ttf,
                )
            )

            r = t1.row()
            r.cell("MISSION", style=gray_hdr)
            r.cell(
                "USeP shall contribute to inclusive growth and sustainable development through continual innovation "
                "in proactive academic programs, impactful research for utilization, economically empowering community "
                "services, and sustainable resource management."
            )
            r.cell("INSTITUTIONAL GRADUATE ATTRIBUTES", style=gray_hdr)
            use_6_igas = getattr(meta, "iga_framework", "new_5_igas") == "program_structure_6_igas"
            if use_6_igas:
                r.cell(
                    "IGA1: CRITICAL ANALYSIS - Applies analytical, critical, and problem-solving skills using scientific and engineering methods.\n"
                    "IGA2: LEADERSHIP AND TEAMWORK - Functions effectively as a member and leader in multidisciplinary and multicultural teams.\n"
                    "IGA3: SERVICE-ORIENTED - Demonstrates social awareness, civic responsibility, and sustainable engineering solutions."
                )
            else:
                r.cell(
                    "IGA1: LEADERSHIP SKILLS - Creates and inspires positive changes in the organization; exercises responsibility with integrity and accountability.\n"
                    "IGA2: CRITICAL AND ANALYTICAL THINKING SKILLS - Demonstrates creativity, innovativeness, and intellectual curiosity in optimizing available resources.\n"
                    "IGA3: SERVICE ORIENTED - Demonstrates concern for others, practices professional ethics, honesty, and socio-cultural/environmental sustainability."
                )

            r = t1.row()
            r.cell("GOALS", style=gray_hdr)
            r.cell(
                _clean_text(
                    "• Internationalized University programs and services.\n"
                    "• Innovation and RDE-nurturing environment.\n"
                    "• Proactive, globally competitive, and service-oriented graduates.\n"
                    "• Transformed vulnerable and disadvantaged groups and communities.\n"
                    "• Mobilized and optimized resources for sustainable development.",
                    has_ttf,
                )
            )
            if use_6_igas:
                r.cell("IGA4, IGA5 & IGA6", style=gray_hdr)
                r.cell(
                    "IGA4: PROFESSIONAL COMPETENCE - Exhibits mastery of core engineering principles, modern tools, design standards, and ethical practice.\n"
                    "IGA5: COMMUNICATION - Articulates complete engineering thought and technical information effectively in oral, written, and graphical forms.\n"
                    "IGA6: LIFE-LONG LEARNING - Recognizes the need for, and engages in independent, continuous professional learning and development."
                )
            else:
                r.cell("IGA4 & IGA5", style=gray_hdr)
                r.cell(
                    "IGA4: LIFELONG LEARNING - Demonstrates enthusiasm and passion for continuous personal and professional development.\n"
                    "IGA5: PROFESSIONAL COMPETENCE - Demonstrates proficiency and flexibility in the area of specialization and in conveying information in accordance with global standards."
                )

            r = t1.row()
            r.cell("Nature of Education in the University", style=gray_hdr)
            r.cell(
                "The University of Southeastern Philippines is a state university that contributes to the development of human capital and to fostering innovations to transform communities in Mindanao, the Filipino nation, and the world.",
                colspan=3,
            )

        # Right Table: PART II (PROGRAM NAME, COLLEGE & PROGRAM GRADUATE OUTCOMES)
        # Fixed: eliminated duplicate "Program Name" row that previously appeared twice.
        pdf.set_xy(p1_right_x, y_tables_p1)
        pdf.set_font(fn_main, "", 7.4)
        with pdf.table(
            col_widths=(26.0, p1_right_w - 26.0),
            width=p1_right_w,
            line_height=4.0,
            align="R",
            text_align="LEFT",
            first_row_as_headings=False,
            padding=(0.9, 1.3),
        ) as tp_head:
            rh = tp_head.row()
            rh.cell("Program Name", style=gray_hdr)
            if hasattr(meta, "program_names") and meta.program_names and len(meta.program_names) > 1:
                prog_display = "\n".join(f"• {p}" for p in meta.program_names)
            elif hasattr(meta, "programs") and meta.programs and len(meta.programs) > 1:
                prog_display = "\n".join(f"• BS in {p}" for p in meta.programs)
            else:
                prog_display = (
                    getattr(meta, "program_name", "")
                    or (meta.department.replace("Department of ", "Bachelor of Science in ") if meta.department else "")
                    or "Bachelor of Science in Electrical Engineering"
                )
            rh.cell(_clean_text(prog_display, has_ttf))

            rh2 = tp_head.row()
            rh2.cell("College", style=gray_hdr)
            rh2.cell(_clean_text(meta.college or "COLLEGE OF ENGINEERING", has_ttf))

        pdf.set_xy(p1_right_x, pdf.get_y() + 1.5)
        pdf.set_font(fn_narrow, "B", 8.0)
        pdf.set_fill_color(183, 183, 183)  # #B7B7B7 matching samples/EE 211.docm TBL[3] R1
        pdf.cell(p1_right_w, 5.0, "PROGRAM GRADUATE OUTCOMES", border=1, align="C", fill=True, new_x="LMARGIN", new_y="NEXT")

        # Collect unique PGO rows; adapt font size slightly if many rows to fit cleanly on Page 1
        pgo_rows = []
        seen_pgo = set()
        for co in bp.course_outcomes:
            key = (co.program_outcomes, co.performance_indicator)
            if key in seen_pgo:
                continue
            seen_pgo.add(key)
            pgo_rows.append(co)

        def _resolve_co_iga_ied(co_obj) -> tuple:
            iga_val = str(getattr(co_obj, "iga_aligned", "") or "").strip()
            ied_val = str(getattr(co_obj, "ied_level", "") or getattr(co_obj, "ied", "") or "").strip().upper()
            if iga_val and ied_val:
                return iga_val, ied_val

            norm_c = re.sub(r"\s+", " ", str(getattr(meta, "course_code", "") or "")).strip().upper()
            prog_c = str(getattr(meta, "program_code", "") or "EE").split(",")[0].strip()
            pi_text = str(getattr(co_obj, "performance_indicator", "") or "").strip()
            m_pi = re.match(r"^([a-m]\.\d+|\d{1,2}\.\d+)\b", pi_text, re.I)
            pi_code = m_pi.group(1).lower() if m_pi else ""
            raw_pgo = str(getattr(co_obj, "program_outcomes", "") or "").strip().lower()
            m_pgo = re.search(r"([a-m]|\d{1,2})$", raw_pgo, re.I)
            pgo_key = m_pgo.group(1).lower() if m_pgo else ""

            mappings = list(getattr(meta, "pgo_pi_mappings", None) or [])
            if not mappings and norm_c:
                try:
                    import catalog_data
                    for col in (catalog_data.COLLEGE_DEPARTMENT_CATALOG or []):
                        for dept in (col.get("departments") or []):
                            for c_item in (dept.get("courses") or []):
                                c_norm = re.sub(r"\s+", " ", str(c_item.get("code") or "")).strip().upper()
                                if c_norm == norm_c:
                                    mappings = list(c_item.get("pgo_pi_mappings") or [])
                                    if not mappings and c_item.get("pgo_pi"):
                                        import accdb_curriculum
                                        mappings = accdb_curriculum.parse_pgo_pi_string(c_item.get("pgo_pi"))
                                    break
                            if mappings:
                                break
                        if mappings:
                            break
                except Exception:
                    pass
            if not mappings and getattr(meta, "pgo_pi", ""):
                try:
                    import accdb_curriculum
                    mappings = accdb_curriculum.parse_pgo_pi_string(meta.pgo_pi)
                except Exception:
                    pass

            for m_item in mappings:
                m_pi_code = str(m_item.get("pi") or "").strip().lower().rstrip(".")
                m_pgo_id = str(m_item.get("pgo_id") or "").strip().lower()
                if not m_pgo_id and m_pi_code:
                    m_pgo_id = m_pi_code.split(".")[0]
                if (pi_code and m_pi_code == pi_code) or (not pi_code and pgo_key and m_pgo_id == pgo_key):
                    if not ied_val and m_item.get("ied"):
                        ied_val = str(m_item.get("ied")).strip().upper()
                    if not iga_val and m_item.get("igas") and not use_6_igas:
                        iga_val = str(m_item.get("igas")).strip()
                    break

            if not iga_val:
                try:
                    from program_structures import get_program_structure
                    ps = get_program_structure(prog_c)
                    for p_cat in (ps.get("pgo_pi_catalog") or []):
                        p_let = str(p_cat.get("letter") or "").strip().lower()
                        if pgo_key and p_let != pgo_key and str(p_cat.get("pgo_code") or "").lower() != raw_pgo:
                            continue
                        for pi_cat in (p_cat.get("pis") or []):
                            if pi_code and str(pi_cat.get("pi_code") or "").lower() == pi_code:
                                iga_val = (pi_cat.get("igas_legacy") if use_6_igas else pi_cat.get("igas")) or pi_cat.get("igas") or ""
                                break
                        if not iga_val:
                            iga_val = (p_cat.get("igas_legacy") if use_6_igas else p_cat.get("igas")) or p_cat.get("igas") or ""
                        if iga_val:
                            break
                except Exception:
                    pass

            return iga_val, ied_val

        pgo_font_sz = 6.5 if len(pgo_rows) >= 5 else (6.9 if len(pgo_rows) == 4 else 7.2)
        pgo_lh = 3.2 if len(pgo_rows) >= 5 else 3.6
        pdf.set_xy(p1_right_x, pdf.get_y())
        pdf.set_font(fn_main, "", pgo_font_sz)
        # Re-enable auto page break only if PGO table itself overflows Page 1
        pdf.set_auto_page_break(auto=True, margin=21.0)
        with pdf.table(
            col_widths=(13.5, 34.5, 34.5, 15.5, 10.0),
            width=p1_right_w,
            line_height=pgo_lh,
            align="R",
            text_align="LEFT",
            headings_style=gray_hdr,
            repeat_headings=1,
            padding=(0.8, 1.1),
        ) as tp_pgo:
            hdr = tp_pgo.row()
            hdr.cell("PGO")
            hdr.cell("Description")
            hdr.cell("Performance Indicator")
            hdr.cell("IGA Aligned to")
            hdr.cell("I-E-D", align="C")

            for co in pgo_rows:
                iga_disp, ied_disp = _resolve_co_iga_ied(co)
                r = tp_pgo.row()
                r.cell(_clean_text(co.program_outcomes, has_ttf))
                r.cell(_clean_text(co.graduate_outcome_desc, has_ttf))
                r.cell(_clean_text(co.performance_indicator, has_ttf))
                r.cell(_clean_text(iga_disp, has_ttf))
                r.cell(_clean_text(ied_disp, has_ttf), align="C")

        # ==========================================================================
        # PAGE 2: PART III (DOCUMENT INFO), PART IV (FACULTY INFO), PART V (COURSE INFO)
        #         & SDG ALIGNMENT TABLE, COURSE DESCRIPTION, WORKLOAD OF STUDENTS
        # ==========================================================================
        pdf.add_page()
        y_p2 = 12.7

        # Hold auto page break during 2-column Page 2 layout so left & right stay aligned on Page 2
        pdf.set_auto_page_break(auto=False)

        p2_left_w = 141.54
        p2_gap = 4.96
        p2_right_x = margin_x + p2_left_w + p2_gap
        p2_right_w = content_w - p2_left_w - p2_gap  # 158.30 mm

        # Left Column (Parts III, IV, V)
        pdf.set_xy(margin_x, y_p2)
        pdf.set_font(fn_narrow, "B", 9.5)
        pdf.cell(p2_left_w, 5.2, "PART III. DOCUMENT INFORMATION", new_x="LMARGIN", new_y="NEXT")

        sem_part, ay_part = _extract_semester_ay(meta)

        v_num = (meta.version_number or "2026-1.0").strip()
        if "-" not in v_num and "–" not in v_num:
            v_num = f"2026-{v_num}"

        v_note = (meta.version_note or "New").strip()
        cycle = 1
        rev_reason = (meta.describe_revision or "").strip()
        if doc and isinstance(doc, dict):
            cycle = doc.get("workflow", {}).get("cycle", 1)
            if not rev_reason:
                rev_reason = (doc.get("workflow", {}).get("revision_reason", "") or "").strip()
        if cycle > 1 and v_note == "New":
            v_note = "Minor Revision"

        vn_str = (
            f"[{'X' if v_note == 'New' else ' '}] New   "
            f"[{'X' if v_note == 'Minor Revision' else ' '}] Minor Revision   "
            f"[{'X' if v_note == 'Major Revision' else ' '}] Major Revision   "
            f"[{'X' if v_note == 'No Revision' else ' '}] No Revision"
        )

        pdf.set_xy(margin_x, pdf.get_y() + 0.5)
        pdf.set_font(fn_main, "", 7.8)
        with pdf.table(
            col_widths=(32.0, 4.24, 105.30),
            width=p2_left_w,
            line_height=4.2,
            align="L",
            text_align="LEFT",
            first_row_as_headings=False,
            padding=(0.9, 1.0),
        ) as t_doc:
            for k, v in [
                ("Version Number", _clean_text(v_num, has_ttf)),
                ("Version Note", vn_str),
                ("Describe Revision\n(if applicable)", _clean_text(rev_reason or "N/A", has_ttf)),
                ("Semester", _clean_text(sem_part, has_ttf)),
                ("Academic Year", _clean_text(ay_part, has_ttf)),
            ]:
                r = t_doc.row()
                r.cell(k, style=bold_face)
                r.cell(":")
                r.cell(v)

        pdf.set_xy(margin_x, pdf.get_y() + 2.5)
        pdf.set_font(fn_narrow, "B", 9.5)
        pdf.cell(p2_left_w, 5.2, "PART IV. FACULTY INFORMATION", new_x="LMARGIN", new_y="NEXT")
        pdf.set_xy(margin_x, pdf.get_y() + 0.5)
        pdf.set_font(fn_main, "", 7.8)
        import courses_store
        doc_authors = (
            courses_store.get_doc_authors(doc)
            if doc
            else (meta.authors if hasattr(meta, "authors") and meta.authors else [])
        )
        if doc_authors and len(doc_authors) > 1:
            fac_name_val = "\n".join(f"• {a.get('name', '')} ({a.get('role', 'Faculty Writer')})" for a in doc_authors)
            fac_email_val = "\n".join(f"• {a.get('email', '')}" for a in doc_authors if a.get("email")) or meta.faculty_email
        else:
            fac_name_val = meta.faculty_name
            fac_email_val = meta.faculty_email

        with pdf.table(
            col_widths=(32.0, 4.24, 105.30),
            width=p2_left_w,
            line_height=4.2,
            align="L",
            text_align="LEFT",
            first_row_as_headings=False,
            padding=(0.9, 1.0),
        ) as t_fac:
            for k, v in [
                ("Faculty Name", _clean_text(fac_name_val or "Not Specified", has_ttf)),
                ("Email Address", _clean_text(fac_email_val or "Not Specified", has_ttf)),
                ("Contact Number", _clean_text(meta.faculty_contact or "Not Specified", has_ttf)),
                ("Office", _clean_text(meta.office or meta.college or "College of Engineering", has_ttf)),
                ("Consultation Hours", _clean_text(meta.consultation_hours or "By Appointment", has_ttf)),
            ]:
                r = t_fac.row()
                r.cell(k, style=bold_face)
                r.cell(":")
                r.cell(v)

        pdf.set_xy(margin_x, pdf.get_y() + 2.5)
        pdf.set_font(fn_narrow, "B", 9.5)
        pdf.cell(p2_left_w, 5.2, "PART V. COURSE INFORMATION", new_x="LMARGIN", new_y="NEXT")

        req_rows = meta.prereq_coreq_table or get_default_prereq_coreq_table()
        prereq_lines = [
            f"{r.get('course_code', '').strip()} - {r.get('course_title', '').strip()}".strip(" -")
            for r in req_rows
            if "pre" in r.get("req_type", "").lower() and r.get("course_code", "").strip()
        ]
        coreq_lines = [
            f"{r.get('course_code', '').strip()} - {r.get('course_title', '').strip()}".strip(" -")
            for r in req_rows
            if "co" in r.get("req_type", "").lower() and r.get("course_code", "").strip()
        ]
        prereq_str = "\n".join(prereq_lines) if prereq_lines else (meta.prerequisites or "None")
        coreq_str = "\n".join(coreq_lines) if coreq_lines else (meta.corequisites or "None")
        sched_val = (
            f"{meta.schedule} ({meta.room})"
            if (
                meta.room
                and str(meta.room).strip()
                and str(meta.room).strip().upper() != "TBA"
                and str(meta.room).lower() not in str(meta.schedule or "").lower()
            )
            else (meta.schedule or "TBA")
        )

        pdf.set_xy(margin_x, pdf.get_y() + 0.5)
        pdf.set_font(fn_main, "", 7.8)
        with pdf.table(
            col_widths=(32.0, 4.24, 105.30),
            width=p2_left_w,
            line_height=4.1,
            align="L",
            text_align="LEFT",
            first_row_as_headings=False,
            padding=(0.8, 1.0),
        ) as t_crs:
            for k, v in [
                ("Course Code", _clean_text(meta.course_code, has_ttf)),
                ("Course Title", _clean_text(meta.course_title, has_ttf)),
                ("Pre-requisite", _clean_text(prereq_str, has_ttf)),
                ("Co-requisite", _clean_text(coreq_str, has_ttf)),
                ("Credit", _clean_text(meta.credit_units or "3.0 Units", has_ttf)),
                ("Level", _clean_text(meta.year_level or "Second Year", has_ttf)),
                ("Section", _clean_text(", ".join(meta.sections) if getattr(meta, "sections", None) else (meta.section or "Section A"), has_ttf)),
                ("Class Schedule", _clean_text(sched_val, has_ttf)),
            ]:
                r = t_crs.row()
                r.cell(k, style=bold_face)
                r.cell(":")
                r.cell(v)

        # Right Column on Page 2: SDG Alignment Table, Course Description, Workload of Students
        sdg_rows = meta.sdg_table or get_default_sdg_table()
        total_right_chars = (
            sum(len(str(s.get("description", ""))) for s in sdg_rows)
            + len(str(meta.course_description or ""))
            + len(str(meta.workload_description or ""))
        )
        r_font_sz = 7.0 if total_right_chars > 1400 else (7.4 if total_right_chars > 950 else 7.8)
        r_lh = 3.5 if total_right_chars > 1400 else 3.9

        pdf.set_xy(p2_right_x, y_p2)
        pdf.set_font(fn_narrow, "B", 9.5)
        pdf.cell(p2_right_w, 5.2, "SDG Alignment:", new_x="LMARGIN", new_y="NEXT")
        pdf.set_xy(p2_right_x, y_p2 + 5.6)
        pdf.set_font(fn_main, "", r_font_sz)
        with pdf.table(
            col_widths=(37.0, p2_right_w - 37.0),
            width=p2_right_w,
            line_height=r_lh,
            align="R",
            text_align="LEFT",
            headings_style=gray_hdr,
            repeat_headings=1,
            padding=(0.8, 1.3),
        ) as t_sdg:
            hdr = t_sdg.row()
            hdr.cell("SDG")
            hdr.cell("Description of Alignment")
            for s in sdg_rows:
                r = t_sdg.row()
                r.cell(_clean_text(s.get("sdg", ""), has_ttf))
                r.cell(_clean_text(s.get("description", ""), has_ttf))

        pdf.set_xy(p2_right_x, pdf.get_y() + 2.5)
        pdf.set_font(fn_narrow, "B", 9.5)
        pdf.cell(p2_right_w, 5.2, "Course Description:", new_x="LMARGIN", new_y="NEXT")
        pdf.set_xy(p2_right_x, pdf.get_y() + 0.4)
        pdf.set_font(fn_main, "", r_font_sz)
        with pdf.table(
            col_widths=(p2_right_w,),
            width=p2_right_w,
            line_height=r_lh,
            align="R",
            text_align="LEFT",
            first_row_as_headings=False,
            padding=(1.0, 1.4),
        ) as t_cdesc:
            r = t_cdesc.row()
            r.cell(_clean_text(meta.course_description or "Course description as approved in the curriculum.", has_ttf))

        pdf.set_xy(p2_right_x, pdf.get_y() + 2.5)
        pdf.set_font(fn_narrow, "B", 9.5)
        pdf.cell(p2_right_w, 5.2, "Workload of Students:", new_x="LMARGIN", new_y="NEXT")
        pdf.set_xy(p2_right_x, pdf.get_y() + 0.4)
        pdf.set_font(fn_main, "", r_font_sz)
        pdf.set_auto_page_break(auto=True, margin=21.0)
        with pdf.table(
            col_widths=(p2_right_w,),
            width=p2_right_w,
            line_height=r_lh,
            align="R",
            text_align="LEFT",
            first_row_as_headings=False,
            padding=(1.0, 1.4),
        ) as t_wload:
            r = t_wload.row()
            r.cell(_clean_text(meta.workload_description or "Regular class sessions, self-directed study, and scheduled assessment activities.", has_ttf))

        # ==========================================================================
        # PAGE 3: COURSE LEARNING OUTCOMES (CLOs) & PART VI. ASSESSMENT ACTIVITIES
        # ==========================================================================
        pdf.add_page()
        pdf.set_font(fn_narrow, "B", 9.5)
        pdf.cell(0, 5.5, "Course Learning Outcomes (CLOs)", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(fn_main, "", 8.5)
        pdf.cell(0, 5.0, "On the completion of the course, the student is expected to be able to do the following:", new_x="LMARGIN", new_y="NEXT")

        # Match samples/EE 211.docm TBL[10]: [14.55, 234.51, 49.04] proportions across 304.8 mm
        pdf.set_font(fn_main, "", 8.0)
        with pdf.table(
            col_widths=(14.55, 234.51, 49.04),
            width=content_w,
            line_height=4.4,
            text_align="LEFT",
            headings_style=gray_hdr,
            repeat_headings=1,
            padding=cell_pad,
        ) as t_clo:
            hdr = t_clo.row()
            hdr.cell("Code")
            hdr.cell("Course Learning Outcomes")
            hdr.cell("PGO Aligned to")
            for co in bp.course_outcomes:
                r = t_clo.row()
                r.cell(_clean_text(co.co_id, has_ttf), style=bold_face)
                r.cell(_clean_text(co.description, has_ttf))
                r.cell(_clean_text(co.program_outcomes, has_ttf))

        pdf.ln(3.5)
        if pdf.get_y() > 165.0:
            pdf.add_page()
        pdf.set_font(fn_narrow, "B", 9.5)
        pdf.cell(0, 5.5, "PART VI. ASSESSMENT ACTIVITIES", new_x="LMARGIN", new_y="NEXT")

        act_rows = meta.syllabus_assessment_activities or get_default_syllabus_assessment_activities()
        fa_acts = [a for a in act_rows if "form" in a.get("type", "").lower() or a.get("code", "").upper().startswith("FA")]
        sa_acts = [a for a in act_rows if a not in fa_acts]

        # Match samples/EE 211.docm TBL[11] & TBL[12]: [13.76, 51.33, 183.53, 55.56] across 304.8 mm
        pdf.set_font(fn_narrow, "B", 8.5)
        pdf.cell(0, 5.0, "Formative Assessments:", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(fn_main, "", 8.0)
        with pdf.table(
            col_widths=(13.76, 51.33, 183.53, 55.56),
            width=content_w,
            line_height=4.3,
            text_align="LEFT",
            headings_style=gray_hdr,
            repeat_headings=1,
            padding=cell_pad,
        ) as t_fa:
            hdr = t_fa.row()
            hdr.cell("Code")
            hdr.cell("Assessment Activity")
            hdr.cell("Description and Other Details")
            hdr.cell("CLO Aligned to")
            for a in fa_acts:
                r = t_fa.row()
                r.cell(_clean_text(a.get("code", "FA1"), has_ttf), style=bold_face)
                r.cell(_clean_text(a.get("activity", "Group Activity"), has_ttf))
                r.cell(_clean_text(a.get("description", ""), has_ttf))
                r.cell(_clean_text(a.get("clo_aligned", "CLO1, CLO2"), has_ttf))

        pdf.ln(2.5)
        if pdf.get_y() > 165.0:
            pdf.add_page()
        pdf.set_font(fn_narrow, "B", 8.5)
        pdf.cell(0, 5.0, "Summative Assessments:", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(fn_main, "", 8.0)
        with pdf.table(
            col_widths=(13.76, 51.33, 183.53, 55.56),
            width=content_w,
            line_height=4.3,
            text_align="LEFT",
            headings_style=gray_hdr,
            repeat_headings=1,
            padding=cell_pad,
        ) as t_sa:
            hdr = t_sa.row()
            hdr.cell("Code")
            hdr.cell("Assessment Activity")
            hdr.cell("Description and Other Details")
            hdr.cell("CLO Aligned to")
            for a in sa_acts:
                r = t_sa.row()
                r.cell(_clean_text(a.get("code", "SA1"), has_ttf), style=bold_face)
                r.cell(_clean_text(a.get("activity", "Quizzes"), has_ttf))
                r.cell(_clean_text(a.get("description", ""), has_ttf))
                r.cell(_clean_text(a.get("clo_aligned", "CLO1, CLO2"), has_ttf))

        # ==========================================================================
        # PAGE 4 & 5: PART VII. MEASUREMENT SYSTEM (RUBRICS) & PART VIII. GRADING SYSTEM
        # ==========================================================================
        pdf.add_page()
        pdf.set_font(fn_narrow, "B", 9.5)
        pdf.cell(0, 5.5, "PART VII. MEASUREMENT SYSTEM", new_x="LMARGIN", new_y="NEXT")

        rubrics = getattr(bp, "rubrics", []) or []
        if rubrics:
            for r_idx, rub in enumerate(rubrics):
                if r_idx > 0:
                    pdf.ln(2.5)
                if pdf.get_y() > 162.0:
                    pdf.add_page()
                r_title = rub.get("title") or f"Rubric {r_idx + 1}"
                part_str = f" [Graded Portion: {rub['target_part']}]" if rub.get("target_part") else ""
                codes_list = [str(c).strip() for c in (rub.get("assessment_codes") or []) if str(c).strip()]
                if not codes_list and rub.get("assessment_code"):
                    codes_list = [c.strip() for c in str(rub.get("assessment_code")).split(",") if c.strip()]
                codes_str = f" [Accommodated Assessments: {', '.join(codes_list)}]" if len(codes_list) > 1 else ""

                pdf.set_font(fn_narrow, "B", 8.5)
                pdf.cell(0, 4.8, _clean_text(f"Assessment Activity: {r_title}{codes_str}{part_str}", has_ttf), new_x="LMARGIN", new_y="NEXT")

                levels = rub.get("levels") or [
                    {"level": 5, "label": "5 – Excellent"},
                    {"level": 4, "label": "4 – Very Good"},
                    {"level": 3, "label": "3 – Good"},
                    {"level": 2, "label": "2 – Needs Improvement"},
                    {"level": 1, "label": "1 – Poor"},
                ]
                n_levels = max(1, len(levels))
                hdr_cols = ["Areas to Assess"] + [_clean_text(str(lvl.get("label", f"Level {i + 1}")), has_ttf) for i, lvl in enumerate(levels)]

                first_col_w = 49.12
                rem_w = content_w - first_col_w
                col_w = rem_w / n_levels
                dyn_widths = (first_col_w,) + tuple(col_w for _ in range(n_levels))

                pdf.set_font(fn_main, "", 6.8 if n_levels >= 6 else (7.2 if n_levels == 5 else 7.5))
                with pdf.table(
                    col_widths=dyn_widths,
                    width=content_w,
                    line_height=3.6,
                    text_align="LEFT",
                    headings_style=gray_hdr,
                    repeat_headings=1,
                    padding=(0.9, 1.2),
                ) as t_dyn:
                    hdr_row = t_dyn.row()
                    for h in hdr_cols:
                        hdr_row.cell(h)
                    for crit in rub.get("criteria", []):
                        r_row = t_dyn.row()
                        crit_name = crit.get("name", "Criterion")
                        w_pct = crit.get("weight_pct", 0)
                        clo_tag = f" ({crit.get('clo_id')})" if (rub.get("enable_criteria_clos") and crit.get("clo_id")) else ""
                        lbl = f"{crit_name}{clo_tag}" + (f" ({w_pct:.0f}%)" if w_pct else "")
                        r_row.cell(_clean_text(lbl, has_ttf), style=bold_face)
                        descs = crit.get("descriptors", [])
                        for c_idx in range(n_levels):
                            d_text = descs[c_idx] if c_idx < len(descs) else ""
                            r_row.cell(_clean_text(str(d_text), has_ttf))
                if rub.get("notes"):
                    pdf.set_font(fn_main, "I", 7.0)
                    pdf.cell(0, 4.0, _clean_text(f"Note: {rub['notes']}", has_ttf), new_x="LMARGIN", new_y="NEXT")
        else:
            pdf.set_font(fn_main, "I", 7.8)
            pdf.cell(0, 5.0, "Measurement rubrics are attached per scheduled assessment activity.", new_x="LMARGIN", new_y="NEXT")

        pdf.ln(3.0)
        if pdf.get_y() > 152.0:
            pdf.add_page()
        pdf.set_font(fn_narrow, "B", 9.5)
        pdf.cell(0, 5.5, "PART VIII. GRADING SYSTEM AND ASSESSMENT PLAN:", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(fn_main, "", 8.5)
        pdf.cell(
            0,
            5.0,
            "The final grade in this course will be composed of the following items and their weights in the final grade computation:",
            new_x="LMARGIN",
            new_y="NEXT",
        )

        # Build distinct SA items with section separators matching syllabus template
        raw_activities = meta.syllabus_assessment_activities or []
        sa_items = []
        if raw_activities:
            for act in raw_activities:
                a_type = str(act.get("type") or "").strip().lower()
                a_code = str(act.get("code") or "").strip().upper()
                if not a_type.startswith("form") and not a_code.startswith("FA"):
                    sa_items.append({
                        "code": a_code,
                        "activity": str(act.get("activity") or ""),
                        "weight_pct": float(act.get("weight_pct") or 0.0),
                        "clo_aligned": str(act.get("clo_aligned") or ""),
                        "lec_lab": str(act.get("lec_lab") or "Lecture"),
                        "is_major_assessment": bool(act.get("is_major_assessment")),
                        "major_scope": str(act.get("major_scope") or "independent"),
                        "clo_methods": act.get("clo_methods") or {},
                    })

        if not sa_items:
            for cat in bp.categories:
                if (cat.assessment_type or "SA").upper() == "SA":
                    code = cat.assessment_code.upper()
                    c_clos = set()
                    for it in cat.items:
                        for token in str(it.co_id or "").replace(";", ",").replace("/", ",").split(","):
                            tok = token.split(":")[0].strip().upper()
                            if tok:
                                c_clos.add(tok)
                    sa_items.append({
                        "code": code,
                        "activity": cat.name or code,
                        "weight_pct": float(cat.weight_pct or 0.0),
                        "clo_aligned": ", ".join(sorted(c_clos)),
                        "lec_lab": cat.lec_lab or "Lecture",
                        "is_major_assessment": bool(getattr(cat, "is_major_assessment", False)),
                    })

        if not sa_items:
            sa_items = [
                {"code": "SA1", "activity": "Quizzes", "weight_pct": 40.0, "clo_aligned": "CLO1, CLO4", "lec_lab": "Lecture", "is_major_assessment": False},
                {"code": "SA2", "activity": "Term Examination", "weight_pct": 60.0, "clo_aligned": "CLO1, CLO4", "lec_lab": "Lecture", "is_major_assessment": False},
            ]

        scheme = str(meta.grading_system_type or "two_term").lower()
        lec_wt = float(meta.lecture_weight if meta.lecture_weight is not None else 75.0)
        lab_wt = float(meta.lab_weight if meta.lab_weight is not None else 25.0)
        maj_wt = float(meta.project_weight if meta.project_weight is not None else 20.0)

        def _is_major(it):
            return bool(it.get("is_major_assessment"))

        major_items = [it for it in sa_items if _is_major(it)]
        term_items = [it for it in sa_items if not _is_major(it)]
        sum_major_wt = sum(float(it.get("weight_pct") or 0.0) for it in major_items)
        term_pool = max(0.0, 100.0 - sum_major_wt)

        sections = []
        if scheme == "lecture_lab":
            if sum_major_wt > 0 and (lec_wt + lab_wt) > 0:
                eff_lec = term_pool * (lec_wt / (lec_wt + lab_wt))
                eff_lab = term_pool * (lab_wt / (lec_wt + lab_wt))
            else:
                eff_lec = lec_wt
                eff_lab = lab_wt
            sections.append(("LECTURE", eff_lec, "scaled", [it for it in term_items if (it.get("lec_lab") or "Lecture").lower() != "laboratory"]))
            sections.append(("LABORATORY", eff_lab, "scaled", [it for it in term_items if (it.get("lec_lab") or "").lower() == "laboratory"]))
        elif scheme == "lecture_major":
            lw = float(meta.lecture_weight if meta.lecture_weight is not None else 80.0)
            sections.append(("LECTURE", min(lw, term_pool), "scaled", term_items))
        elif scheme == "term_project":
            sections.append(("TERM ASSESSMENTS", term_pool, "scaled", term_items))
        else:
            sections.append(("TERM ASSESSMENTS" if major_items else "SUMMATIVE ASSESSMENTS", term_pool, "scaled", term_items))

        maj_share = sum_major_wt if major_items else (maj_wt if scheme in ("lecture_major", "term_project") else 0.0)
        if major_items or maj_share > 0:
            sections.append(("OTHER MAJOR ASSESSMENTS / PROJECTS", maj_share, "direct", major_items))

        grade_issues = []
        weighted_total = 0.0
        for sec_title, sec_share, sec_mode, sec_items in sections:
            sec_raw_sum = 0.0
            for it in sec_items:
                w = float(it.get("weight_pct") or 0.0)
                sec_raw_sum += w
                if sec_mode == "direct":
                    it["_eff"] = w
                else:
                    it["_eff"] = w * sec_share / 100.0
                weighted_total += it["_eff"]
            if not sec_items and sec_share > 0:
                grade_issues.append(f"{sec_title.title()} has a {sec_share:g}% share but no items")
            elif sec_items and sec_mode == "scaled" and abs(sec_raw_sum - 100.0) > 0.5:
                grade_issues.append(f"{sec_title.title()} items total {sec_raw_sum:g}% within section (must be 100%)")
        share_sum = sum(sec[1] for sec in sections)
        if abs(share_sum - 100.0) > 0.5:
            grade_issues.append(f"section shares sum to {share_sum:g}% (must be 100%)")
        is_grade_balanced = not grade_issues and abs(weighted_total - 100.0) < 0.5

        n_clos = max(1, len(bp.course_outcomes))
        clo_col_w = (content_w - 120.0) / n_clos
        col_widths_g = (65.0, 55.0) + tuple(clo_col_w for _ in range(n_clos))

        pdf.set_font(fn_main, "", 7.8)
        with pdf.table(
            col_widths=col_widths_g,
            width=content_w,
            line_height=4.4,
            align="L",
            text_align="LEFT",
            headings_style=gray_hdr,
            repeat_headings=1,
            padding=cell_pad,
        ) as t_grd:
            hdr = t_grd.row()
            hdr.cell("Assessment Item", align="L")
            hdr.cell("Percentage of Final Grade", align="C")
            for co in bp.course_outcomes:
                hdr.cell(_clean_text(co.co_id, has_ttf), align="C")

            for sec_title, sec_share, sec_mode, sec_items in sections:
                if not sec_items and not sec_share > 0:
                    continue
                r_sep = t_grd.row(style=FontFace(emphasis="BOLD", fill_color=(241, 245, 249)))
                r_sep.cell(_clean_text(f"{sec_title} ({sec_share:g}% OF FINAL GRADE)", has_ttf), colspan=2 + n_clos, align="C")

                for item in sec_items:
                    code = item["code"]
                    wt = item["weight_pct"]
                    eff = item.get("_eff", wt)
                    r = t_grd.row()
                    act_name = str(item.get("activity") or "").strip()
                    label = f"{code} ({act_name})" if act_name and act_name.upper() != code.upper() else code
                    if item.get("is_major_assessment"):
                        m_sc = str(item.get("major_scope") or "independent").lower()
                        if m_sc == "both_terms":
                            mid_cnt = item.get("items_midterm") or 1
                            fin_cnt = item.get("items_finals") or 1
                            label += f" [Both Terms: Mid {mid_cnt}, Fin {fin_cnt}]"
                        elif m_sc == "midterm":
                            label += f" [Midterm: {item.get('items_midterm') or 1}]"
                        elif m_sc == "finals":
                            label += f" [Finals: {item.get('items_finals') or 1}]"
                        else:
                            label += f" [Standalone: {item.get('items_count') or 1}]"
                    r.cell(_clean_text(label, has_ttf), style=bold_face, align="L")
                    if sec_mode == "scaled" and abs(eff - wt) > 0.05:
                        r.cell(_clean_text(f"{wt:g}% ({eff:.1f}% of final grade)", has_ttf), align="C")
                    else:
                        r.cell(f"{wt:g}%", align="C")

                    aligned_raw = item.get("clo_aligned") or ""
                    aligned_tokens = [tok.strip().upper() for tok in re.split(r"[,;/]+", aligned_raw) if tok.strip()]

                    matching_rubs = [
                        rub for rub in rubrics
                        if code in [str(c).upper().strip() for c in (rub.get("assessment_codes") or [])]
                        or code in [c.upper().strip() for c in str(rub.get("assessment_code") or "").split(",") if c.strip()]
                        or (rub.get("assessment_code") or "").upper().strip() == code
                        or code in (rub.get("title") or "").upper()
                    ]
                    if matching_rubs:
                        rub_name = re.sub(r"^SA\d+:\s*", "", matching_rubs[0].get("title", "Measurement Rubric"))
                    elif "lab" in (item.get("activity") or "").lower() or item.get("lec_lab") == "Laboratory":
                        rub_name = "Laboratory Activity Rubric"
                    elif "proj" in (item.get("activity") or "").lower() or item.get("is_major_assessment"):
                        rub_name = "Project Evaluation Rubric"
                    elif "recit" in (item.get("activity") or "").lower() or "oral" in (item.get("activity") or "").lower():
                        rub_name = "Oral Recitation Rubric"
                    else:
                        rub_name = "Problem Solving Rubric"

                    clo_methods = item.get("clo_methods") or {}
                    for co in bp.course_outcomes:
                        co_key = co.co_id.strip().upper()
                        custom_method = None
                        if co.co_id in clo_methods:
                            custom_method = clo_methods[co.co_id]
                        elif co_key in clo_methods:
                            custom_method = clo_methods[co_key]

                        if custom_method is not None and str(custom_method).strip():
                            r.cell(_clean_text(str(custom_method).strip(), has_ttf), align="C")
                        elif custom_method is not None and not str(custom_method).strip():
                            r.cell("", align="C")
                        else:
                            is_aligned = any(co_key in t or t in co_key for t in aligned_tokens)
                            r.cell(_clean_text(rub_name, has_ttf) if is_aligned else "", align="C")

            rtot = t_grd.row(style=bold_face)
            rtot.cell("TOTAL", align="L")
            rtot.cell(f"{weighted_total:.0f}%" if abs(weighted_total - round(weighted_total)) < 0.05 else f"{weighted_total:.1f}%", align="C")
            status_msg = (
                "100% of Final Grade (Weighted Total Verified)"
                if is_grade_balanced
                else "Note: " + "; ".join(grade_issues or [f"weighted total is {weighted_total:.1f}%"])
            )
            rtot.cell(_clean_text(status_msg, has_ttf), colspan=n_clos, align="L")

        pdf.ln(3.0)
        if pdf.get_y() > 155.0:
            pdf.add_page()
        pdf.set_font(fn_main, "", 8.0)
        pass_cond = (meta.passing_grade_conditions or "").strip()
        if not pass_cond:
            pass_cond = (
                "Students shall submit all assessments, take all examinations, and must have an attendance of not less than 80% "
                "in the class. In case of lacking output or examination, the grade of INC shall be given in accordance with the "
                "existing rules and regulations reflected in the student handbook. In case of incurring absences of more than 20%, "
                "a grade of UW will be reflected in the grade sheet."
            )

        trans_str = (
            f"Base-{meta.transmutation_base} (Default per PM-USeP-MID, Note 1.3)"
            if meta.transmutation_base == 50
            else f"Base-{meta.transmutation_base} (Regulatory / Engineering Board System per PM-USeP-MID)"
        )
        with pdf.table(
            col_widths=(48.0, 5.0, content_w - 53.0),
            width=content_w,
            line_height=4.4,
            align="L",
            text_align="LEFT",
            first_row_as_headings=False,
            padding=cell_pad,
        ) as t_cond:
            for k, v in [
                ("Transmutation", trans_str),
                ("Passing Grade", "3.00"),
                ("Passing Grade Conditions", _clean_text(pass_cond, has_ttf)),
            ]:
                r = t_cond.row()
                r.cell(k, style=bold_face)
                r.cell(":")
                r.cell(v)

        pdf.ln(3.0)
        if pdf.get_y() > 172.0:
            pdf.add_page()
        pdf.set_font(fn_narrow, "B", 8.5)
        pdf.cell(0, 5.0, "Grade Equivalence Table:", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(fn_main, "", 8.0)
        with pdf.table(
            col_widths=(42.0, 42.0, 42.0, 42.0, 42.0),
            width=210.0,
            line_height=5.0,
            align="C",
            text_align="CENTER",
            first_row_as_headings=False,
            padding=cell_pad,
        ) as t_eq:
            r1 = t_eq.row()
            for cell_txt in ("< 75 = 5.00", "75-76 = 3.00", "77-79 = 2.75", "80-82 = 2.50", "83-85 = 2.25"):
                r1.cell(cell_txt)
            r2 = t_eq.row()
            for cell_txt in ("86-88 = 2.00", "89-91 = 1.75", "92-94 = 1.50", "95-97 = 1.25", "98-100 = 1.00"):
                r2.cell(cell_txt)

        # ==========================================================================
        # PAGE 6: PART IX. LEARNING PLAN (7-Column Table matching FM-USeP-MID-01)
        # ==========================================================================
        pdf.add_page()
        pdf.set_font(fn_narrow, "B", 9.5)
        pdf.cell(0, 5.5, "PART IX. LEARNING PLAN", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(fn_main, "", 8.5)
        pdf.cell(0, 5.0, "In order to achieve the outcomes of this course, learners will go through this learning plan:", new_x="LMARGIN", new_y="NEXT")

        lp_rows = meta.learning_plan_table or get_default_learning_plan_table()
        pdf.set_font(fn_main, "", 7.4)

        # Compute rowspan spans for Assessment Activities column
        spans = [1] * len(lp_rows)
        i = 0
        while i < len(lp_rows):
            k = 1
            while (i + k) < len(lp_rows) and bool(lp_rows[i + k].get("merge_assessment_with_prev")):
                k += 1
            spans[i] = k
            for j in range(1, k):
                spans[i + j] = 0
            i += k

        with pdf.table(
            col_widths=(60.33, 27.78, 22.40, 73.03, 44.45, 34.92, 41.27),
            width=content_w,
            line_height=3.9,
            text_align="LEFT",
            headings_style=gray_hdr,
            repeat_headings=1,
            padding=(0.9, 1.3),
        ) as t_lp:
            hdr = t_lp.row()
            hdr.cell("Intended Learning Outcomes (ILO)")
            hdr.cell("Course Learning Outcome (CLO)")
            hdr.cell("Time Frame")
            hdr.cell("Topics")
            hdr.cell("Teaching-Learning Activities (TLA)")
            hdr.cell("Required Reading")
            hdr.cell("Assessment Activities")

            for idx, row_data in enumerate(lp_rows):
                topic_txt = row_data.get("topics", "")
                is_exam = "EXAMINATION" in topic_txt.upper()
                r = t_lp.row(style=mint_exam if is_exam else None)
                r.cell(_clean_text(row_data.get("ilo", ""), has_ttf))

                clo_val = row_data.get("clo", "")
                if isinstance(clo_val, list):
                    clo_val = "\n".join(str(c) for c in clo_val)
                r.cell(_clean_text(clo_val, has_ttf), align="C")

                r.cell(_clean_text(row_data.get("time_frame", ""), has_ttf), align="C")
                r.cell(_clean_text(topic_txt, has_ttf))
                r.cell(_clean_text(row_data.get("tla", ""), has_ttf))
                r.cell(_clean_text(row_data.get("required_reading", ""), has_ttf))

                span = spans[idx]
                if span > 1:
                    act_val = row_data.get("assessment_activities", "")
                    if isinstance(act_val, list):
                        act_val = "\n".join(str(a) for a in act_val)
                    r.cell(_clean_text(act_val, has_ttf), rowspan=span, v_align="MIDDLE")
                elif span == 1:
                    act_val = row_data.get("assessment_activities", "")
                    if isinstance(act_val, list):
                        act_val = "\n".join(str(a) for a in act_val)
                    r.cell(_clean_text(act_val, has_ttf))

        pdf.ln(1.5)
        pdf.set_font(fn_main, "I", 7.0)
        pdf.set_text_color(80, 80, 80)
        pdf.cell(
            0,
            3.5,
            _clean_text("Note: Term assessment tasks are monitored in alignment with the Class Record grading scheme (Midterm: 100%, Final Term: 100%).", has_ttf),
            new_x="LMARGIN",
            new_y="NEXT",
        )
        pdf.set_text_color(0, 0, 0)

        # ==========================================================================
        # PAGE 7 & 8: PART X. REFERENCES/ARTICLES TO READ, PART XI. CLASSROOM POLICIES & SIGNATORIES
        # ==========================================================================
        pdf.ln(4.0)
        if pdf.get_y() > 145.0:
            pdf.add_page()

        pdf.set_font(fn_narrow, "B", 9.5)
        pdf.cell(0, 5.5, "PART X. REFERENCES/ARTICLES TO READ", new_x="LMARGIN", new_y="NEXT")
        ref_rows = meta.references_table or get_default_references_table()
        pdf.set_font(fn_main, "", 8.0)
        with pdf.table(
            col_widths=(31.22, 261.67),
            width=content_w,
            line_height=4.3,
            text_align="LEFT",
            headings_style=gray_hdr,
            repeat_headings=1,
            padding=cell_pad,
        ) as t_ref:
            hdr = t_ref.row()
            hdr.cell("Code")
            hdr.cell("Reference/Article")
            for ref in ref_rows:
                r = t_ref.row()
                r.cell(_clean_text(ref.get("code", ""), has_ttf), style=bold_face)
                r.cell(_clean_text(ref.get("reference", ""), has_ttf))

        pdf.ln(3.5)
        if pdf.get_y() > 152.0:
            pdf.add_page()

        pdf.set_font(fn_narrow, "B", 9.5)
        pdf.cell(0, 5.5, "PART XI. CLASSROOM POLICIES", new_x="LMARGIN", new_y="NEXT")
        pol_rows = meta.policies_table or get_default_policies_table()
        for idx, pol in enumerate(pol_rows, start=1):
            num = str(pol.get("number", str(idx))).strip()
            title = str(pol.get("title", "")).strip()
            desc = str(pol.get("description", "")).strip()
            clean_title = _clean_text(title, has_ttf).replace("**", "")
            clean_desc = _clean_text(desc, has_ttf).replace("**", "")
            # Render bold title prefix followed by regular body text (exact match to official template)
            pdf.set_font(fn_main, "", 7.8)
            if clean_title:
                md_line = f"**{num}. {clean_title}.** {clean_desc}"
            else:
                md_line = f"**{num}.** {clean_desc}"
            pdf.multi_cell(content_w, 4.0, md_line, markdown=True, new_x="LMARGIN", new_y="NEXT")
            pdf.ln(0.8)

        # SIGNATORIES BLOCK (Matching samples/EE 211.docm TBL[20]: Prepared by: | Reviewed by: | Approved:)
        if pdf.get_y() > 148.0:
            pdf.add_page()
        pdf.ln(4.0)

        wf_sigs = {}
        if doc and isinstance(doc, dict):
            for s in doc.get("workflow", {}).get("signatures", []):
                wf_sigs[s.get("role")] = s

        import auth
        users = auth._load_users()

        owner = doc.get("owner") if (doc and isinstance(doc, dict)) else ""
        is_owner_ph = False
        if owner:
            owner_roles = users.get(owner, {}).get("workflow_roles") or []
            is_owner_ph = "program_head" in owner_roles
        if doc and isinstance(doc, dict):
            rev_req = doc.get("workflow", {}).get("revision_request") or {}
            if rev_req.get("owner_is_program_head"):
                is_owner_ph = True

        # 1. Prepared by (Faculty)
        doc_authors = (
            courses_store.get_doc_authors(doc)
            if doc
            else (meta.authors if hasattr(meta, "authors") and meta.authors else [])
        )
        if doc_authors and len(doc_authors) > 1:
            prepared_by_names = ", ".join(a.get("name", "") for a in doc_authors if a.get("name"))
            prepared_by_title = "Faculty Writers"
        else:
            prepared_by_names = meta.faculty_name or "Faculty"
            prepared_by_title = "Faculty"

        fac_sig_data = ""
        fac_time = ""
        if owner and owner in users:
            fac_sig_data = users[owner].get("signature_data") or ""
        if doc and isinstance(doc, dict):
            author_subs = doc.get("workflow", {}).get("author_submissions") or {}
            if owner in author_subs and author_subs[owner].get("submitted_at"):
                fac_time = f"Signed: {time_utils.format_pst(author_subs[owner].get('submitted_at', ''))}"
            elif doc.get("workflow", {}).get("submitted_at"):
                fac_time = f"Signed: {time_utils.format_pst(doc['workflow']['submitted_at'])}"
        tmp_fac_sig = _save_data_url_image(fac_sig_data) if fac_sig_data else None
        if tmp_fac_sig and fac_sig_data.startswith("data:image"):
            temp_sig_files.append(tmp_fac_sig)

        # 2. Reviewed by (Program Head or Associate Dean)
        if is_owner_ph:
            assoc_sig = wf_sigs.get("associate_dean")
            ph_display_name = assoc_sig.get("full_name") if assoc_sig else "Delan Zoe H. Arenga"
            ph_display_title = assoc_sig.get("title") if assoc_sig else "Associate Dean, College of Engineering"
            ph_time = f"Signed: {time_utils.format_pst(assoc_sig.get('signed_at'))}" if assoc_sig and assoc_sig.get("signed_at") else ""
            ph_sig_data = assoc_sig.get("signature_data") if assoc_sig else (users.get("faculty_arenga", {}).get("signature_data") or "")
        else:
            prog_clean = (meta.department or "").replace("Department of ", "").replace("Bachelor of Science in ", "").strip()
            if not prog_clean and getattr(meta, "program_name", ""):
                prog_clean = str(meta.program_name).replace("Bachelor of Science in ", "").strip()
            ph_sig = wf_sigs.get("program_head")
            ph_display_name = ph_sig.get("full_name") if ph_sig else (meta.program_head or "Charito O. Claro")
            num_heads = (
                len(getattr(meta, "program_heads", []))
                if hasattr(meta, "program_heads") and meta.program_heads
                else (len(ph_display_name.split("/")) if "/" in ph_display_name else 1)
            )
            if num_heads > 1:
                ph_display_title = ph_sig.get("title") if ph_sig else "Program Heads"
            else:
                ph_display_title = ph_sig.get("title") if ph_sig else (f"Program Head – {prog_clean}" if prog_clean else "Program Head")
            ph_time = f"Signed: {time_utils.format_pst(ph_sig.get('signed_at'))}" if ph_sig and ph_sig.get("signed_at") else ""
            ph_sig_data = ph_sig.get("signature_data") if ph_sig else (users.get("faculty_claro", {}).get("signature_data") or "")
        tmp_ph_sig = _save_data_url_image(ph_sig_data) if ph_sig_data else None
        if tmp_ph_sig and str(ph_sig_data).startswith("data:image"):
            temp_sig_files.append(tmp_ph_sig)

        # 3. Approved (Dean)
        dean_sig = wf_sigs.get("dean")
        dean_name = dean_sig.get("full_name") if dean_sig else (meta.dean_name or "Joie D. Cataytay")
        dean_title = (dean_sig.get("title") if dean_sig and dean_sig.get("title") else "Dean")
        dean_time = f"Approved & Locked: {time_utils.format_pst(dean_sig.get('signed_at'))}" if dean_sig and dean_sig.get("signed_at") else ""
        dean_sig_data = dean_sig.get("signature_data") if dean_sig else (users.get("dean_cataytay", {}).get("signature_data") or "")
        base_dir = os.path.dirname(os.path.abspath(__file__))
        dean_static_png = os.path.join(base_dir, "static", "signatures", "dean_cataytay.png")
        if not dean_sig_data and os.path.exists(dean_static_png):
            dean_sig_data = dean_static_png
        tmp_dean_sig = _save_data_url_image(dean_sig_data) if dean_sig_data else None
        if tmp_dean_sig and str(dean_sig_data).startswith("data:image"):
            temp_sig_files.append(tmp_dean_sig)

        # Render 3-Column Signatory Row: Prepared by: | Reviewed by: | Approved:
        y_sig = pdf.get_y()
        sig_col_w = [101.6, 108.0, 95.2]  # sum = 304.8 mm
        sig_x = [margin_x, margin_x + sig_col_w[0], margin_x + sig_col_w[0] + sig_col_w[1]]

        pdf.set_font(fn_narrow, "", 9.0)
        for sx, sw, lbl in zip(sig_x, sig_col_w, ("Prepared by:", "Reviewed by:", "Approved:")):
            pdf.set_xy(sx, y_sig)
            pdf.cell(sw, 4.5, lbl, border=0)

        sig_img_h = 10.5
        for sx, tmp_img in zip(sig_x, (tmp_fac_sig, tmp_ph_sig, tmp_dean_sig)):
            if tmp_img:
                try:
                    pdf.image(tmp_img, x=sx + 6.0, y=y_sig + 4.5, w=34.0, h=sig_img_h)
                except Exception:
                    pass

        pdf.set_draw_color(0, 0, 0)
        pdf.set_line_width(0.25)
        for sx, sw in zip(sig_x, sig_col_w):
            pdf.line(sx, y_sig + 15.2, sx + min(75.0, sw - 8.0), y_sig + 15.2)

        y_names = y_sig + 16.0
        pdf.set_xy(sig_x[0], y_names)
        pdf.set_font(fn_narrow, "B", 8.8)
        pdf.cell(sig_col_w[0], 4.2, _clean_text(prepared_by_names.upper(), has_ttf), border=0)
        pdf.set_xy(sig_x[1], y_names)
        pdf.set_font(fn_narrow, "B", 7.6 if len(ph_display_name) > 28 else 8.8)
        pdf.cell(sig_col_w[1], 4.2, _clean_text(ph_display_name.upper(), has_ttf), border=0)
        pdf.set_xy(sig_x[2], y_names)
        pdf.set_font(fn_narrow, "B", 8.8)
        pdf.cell(sig_col_w[2], 4.2, _clean_text(dean_name.upper(), has_ttf), border=0)

        pdf.set_font(fn_narrow, "", 8.2)
        for sx, sw, role_lbl in zip(sig_x, sig_col_w, (prepared_by_title, ph_display_title, dean_title)):
            pdf.set_xy(sx, y_names + 4.2)
            pdf.cell(sw, 4.0, _clean_text(role_lbl, has_ttf), border=0)

        pdf.set_font(fn_main, "I", 7.0)
        pdf.set_text_color(80, 80, 80)
        for sx, sw, ts_lbl in zip(sig_x, sig_col_w, (fac_time, ph_time, dean_time)):
            if ts_lbl:
                pdf.set_xy(sx, y_names + 8.2)
                pdf.cell(sw, 3.4, _clean_text(ts_lbl, has_ttf), border=0)
        pdf.set_text_color(0, 0, 0)

        # Optional QA countersignature if explicitly present in workflow signatures
        qa_sig = wf_sigs.get("qa_head")
        if qa_sig and (qa_sig.get("signed_at") or qa_sig.get("signature_data")):
            qa_name = qa_sig.get("full_name") or "Sheena S. Arcega"
            qa_title = qa_sig.get("title") or "College Quality Assurance Head"
            qa_time = f"Countersigned: {time_utils.format_pst(qa_sig.get('signed_at'))}" if qa_sig.get("signed_at") else ""
            qa_sig_data = qa_sig.get("signature_data") or ""
            tmp_qa_sig = _save_data_url_image(qa_sig_data) if qa_sig_data else None
            if tmp_qa_sig and str(qa_sig_data).startswith("data:image"):
                temp_sig_files.append(tmp_qa_sig)
            y_qa = y_names + 13.5
            pdf.set_xy(sig_x[2], y_qa)
            pdf.set_font(fn_main, "I", 7.2)
            pdf.cell(sig_col_w[2], 3.8, "Countersigned by (Quality Assurance):", border=0)
            if tmp_qa_sig:
                try:
                    pdf.image(tmp_qa_sig, x=sig_x[2] + 6.0, y=y_qa + 3.8, w=24.0, h=7.5)
                except Exception:
                    pass
            pdf.set_xy(sig_x[2], y_qa + 11.5)
            pdf.set_font(fn_narrow, "B", 7.8)
            pdf.cell(sig_col_w[2], 3.6, _clean_text(qa_name.upper(), has_ttf), border=0)
            pdf.set_xy(sig_x[2], y_qa + 15.1)
            pdf.set_font(fn_main, "", 7.0)
            pdf.cell(sig_col_w[2], 3.4, _clean_text(qa_title, has_ttf), border=0)
            if qa_time:
                pdf.set_xy(sig_x[2], y_qa + 18.5)
                pdf.set_font(fn_main, "I", 6.5)
                pdf.set_text_color(80, 80, 80)
                pdf.cell(sig_col_w[2], 3.0, _clean_text(qa_time, has_ttf), border=0)
                pdf.set_text_color(0, 0, 0)

        return bytes(pdf.output())
    finally:
        for tf in temp_sig_files:
            try:
                if os.path.exists(tf):
                    os.remove(tf)
            except Exception:
                pass
