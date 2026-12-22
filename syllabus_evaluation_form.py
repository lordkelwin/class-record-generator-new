"""
Official USeP Syllabus Evaluation Tool (FM-USeP-MID-02, Issue Status 01, Rev 00).

Strictly conforms to:
  - samples/Syllabus-Evaluation-Form_EE 211.docx (Official Folio Legal Portrait Format)
"""
import os
import re
import base64
import tempfile
from typing import Any, Dict, List, Optional
from fpdf import FPDF

import time_utils

FORM_INFO = {
    "form_no": "FM-USeP-MID-02",
    "issue_status": "01",
    "revision_no": "00",
    "date_effective": "05 January 2026",
    "approved_by": "President",
    "title": "SYLLABUS EVALUATION FORM",
}

# --------------------------------------------------------------------------
# 1. CORE EVALUATION STATEMENTS (Fully / Partially / Not Fulfilling)
# --------------------------------------------------------------------------
CORE_EVALUATION_STATEMENTS: List[Dict[str, str]] = [
    {"id": "core_1", "text": "The USeP Vision, Mission, and Goals are correctly stated in the syllabus."},
    {"id": "core_2", "text": "The Institutional Graduate Attributes (IGAs) are fully listed and accurate."},
    {"id": "core_3", "text": "The course code, title, units, and prerequisites match the approved curriculum."},
    {"id": "core_4", "text": "The course description reflects the PSG or approved Program Structure."},
    {"id": "core_5", "text": "The IGA-PGO-PI alignment table is present and correctly mapped."},
    {"id": "core_6", "text": "The course outcomes (COs) are well-formulated (verb + content + standard)."},
    {"id": "core_7", "text": "The COs align with the mapped PGOs and PIs."},
    {"id": "core_8", "text": "The SDG alignment section is present and clearly described."},
    {"id": "core_9", "text": "The student workload is realistic and well-detailed."},
    {"id": "core_10", "text": "Faculty information is complete with consultation hours."},
    {"id": "core_11", "text": "Formative assessments are appropriate and aligned with COs."},
    {"id": "core_12", "text": "Summative assessments are comprehensive and mapped to COs."},
    {"id": "core_13", "text": "The measurement system (rubrics, assessment plan) is clearly stated and appropriate."},
    {"id": "core_14", "text": "The learning plan includes clear ILOs written in the correct format."},
    {"id": "core_15", "text": "The ILOs are aligned with the course outcomes (COs)."},
    {"id": "core_16", "text": "The TLAs reflect USeP’s educational philosophy:"},
    {"id": "core_17", "text": "- Student engagement is encouraged."},
    {"id": "core_18", "text": "- Learners are given responsibility for their own learning."},
    {"id": "core_19", "text": "- Critical and reflective thinking is promoted."},
    {"id": "core_20", "text": "- Feedback and revision opportunities are provided."},
    {"id": "core_21", "text": "References are updated, relevant, and in APA format."},
    {"id": "core_22", "text": "Classroom policies reflect professionalism, inclusivity, and academic integrity."},
    {"id": "core_23", "text": "Academic honesty and plagiarism policies are clearly stated."},
    {"id": "core_24", "text": "Responsible use of AI tools is clearly addressed."},
    {"id": "core_25", "text": "The syllabus contains the prescribed provision on inclusivity and reasonable accommodation."},
]

# --------------------------------------------------------------------------
# 2. INTEGRATION AREAS (Fully / Partially / Not Fulfilling)
# --------------------------------------------------------------------------
FRAMEWORK_INTEGRATION_AREAS: List[Dict[str, str]] = [
    {"id": "int_cdio", "text": "The CDIO Framework (Conceive–Design–Implement–Operate) is embedded in COs, TLAs, or projects."},
    {"id": "int_fire", "text": "The Fourth Industrial Revolution (FIRe) skills are explicitly addressed in content or activities."},
    {"id": "int_sdg", "text": "The course integrates relevant Sustainable Development Goals (SDGs) meaningfully."},
    {"id": "int_gad", "text": "The course applies Gender and Development (GAD) principles in language, examples, and policy."},
    {"id": "int_cult", "text": "Cultural sensitivity and conflict sensitivity are considered in content and classroom policies."},
]

# --------------------------------------------------------------------------
# 3. ANNEX A DETAILED CHECKLIST (Yes / No / Remarks)
# --------------------------------------------------------------------------
_GAD_DOMAINS = [
    {
        "domain": "Domain 1: Intended Learning Outcomes",
        "desc": "The syllabus contains Intended Learning Outcome/s (ILO) that expect students to demonstrate understanding of one or more domains that can be applied within the context of the course.",
        "items": [
            {"id": "gad_1_1", "text": "1.1 Gender Equality: At least one or more ILOs embrace the principle of equal learning opportunities and expectations for all genders, ensuring fairness in student engagement and achievement."},
            {"id": "gad_1_2", "text": "1.2 Gender Equity: At least one or more ILOs aim to empower underrepresented or marginalized genders in the discipline."},
            {"id": "gad_1_3", "text": "1.3 Gender Sensitivity: At least one or more ILOs promote gender fair values and perspectives."},
        ],
    },
    {
        "domain": "Domain 2: Teaching-Learning Activities (TLAs)",
        "desc": "The Teaching-Learning Activities (TLAs) in the syllabus provide equal opportunities for participation among all learners regardless of their gender.",
        "items": [
            {"id": "gad_2_1", "text": "2.1 Gender Equality: At least one or more TLAs employ classroom activities that ensure equal engagement and participation for all learners."},
            {"id": "gad_2_2", "text": "2.2 Gender Equity: At least one or more TLAs employ classroom activities that support a learning environment that promotes respect and value for all genders."},
            {"id": "gad_2_3", "text": "2.3 Gender Sensitivity: At least one or more TLAs employ classroom activities encompassing various perspectives."},
        ],
    },
    {
        "domain": "Domain 3: Learning Contents/Topics",
        "desc": "The course syllabus’ learning contents integrate content knowledge on gender and women studies.",
        "items": [
            {"id": "gad_3_1", "text": "3.1 Gender Equality: At least one or more learning content/s provide a balanced representation of gender in texts, authors, and theories."},
            {"id": "gad_3_2", "text": "3.2 Gender Equity: At least one or more learning content/s includes discussion on gender issues relevant to different social, cultural, or economic groups."},
            {"id": "gad_3_3", "text": "3.3 Gender Sensitivity: At least one or more learning content/s explicitly include topics or discussions related to gender."},
        ],
    },
    {
        "domain": "Domain 4: Assessment Tasks (ATs)",
        "desc": "Assessment tasks (ATs), which include learning evidence/s (LEs) and assessment activities (AAs), are fair and responsive to gender, use inclusive language, unbiased performance criteria, and accessible formats.",
        "items": [
            {"id": "gad_4_1", "text": "4.1 Gender Equality: At least one or more ATs provide equal opportunities for students of all genders to demonstrate learning through varied assessment formats."},
            {"id": "gad_4_2", "text": "4.2 Gender Equity: At least one or more ATs include flexible assessment tasks provisions for students experiencing gender-related challenges or responsibilities."},
            {"id": "gad_4_3", "text": "4.3 Gender Sensitivity: At least one or more ATs and grading methods are free from gender biases or assumptions."},
        ],
    },
]

_GAD_ITEMS_FLAT = [it for d in _GAD_DOMAINS for it in d["items"]]

ANNEX_A_SECTIONS: List[Dict[str, Any]] = [
    {
        "category": "Conceive, Design, Implement, Operate (CDIO) Framework Checklist",
        "fill_rgb": (237, 125, 49),  # #ED7D31 exact DOCX color
        "text_rgb": (0, 0, 0),
        "items": [
            {"id": "cdio_1", "text": "● The course objectives are clearly defined and encourage innovation and idea generation."},
            {"id": "cdio_2", "text": "● The course provides opportunities for students to engage in iterative design and refinement."},
            {"id": "cdio_3", "text": "● The course includes hands-on activities and practical implementation."},
            {"id": "cdio_4", "text": "● The course includes real-world applications and user feedback."},
        ],
    },
    {
        "category": "Fourth Industrial Revolution (FIRe) Checklist",
        "fill_rgb": (255, 192, 0),  # #FFC000 exact DOCX color
        "text_rgb": (0, 0, 0),
        "items": [
            {"id": "fire_1", "text": "● The syllabus promotes critical thinking, creativity, communication, and collaboration through learning activities."},
            {"id": "fire_2", "text": "● The syllabus fosters character qualities such as curiosity, initiative, persistence, adaptability, leadership, and social and cultural awareness."},
            {"id": "fire_3", "text": "● The syllabus includes content on innovation and promotes inclusive practices in technology use and development."},
            {"id": "fire_4", "text": "● The syllabus incorporates discussions on the circular economy, sustainability, and green technologies."},
        ],
    },
    {
        "category": "Cultural Sensitivity and Conflict Sensitivity Checklist",
        "fill_rgb": (74, 134, 232),  # #4A86E8 exact DOCX color
        "text_rgb": (255, 255, 255),
        "items": [
            {"id": "cult_1", "text": "● The syllabus content includes localized or culturally relevant examples, contexts, or activities."},
            {"id": "cult_2", "text": "● The instructional materials reflected in the syllabus are respectful of local, ethnic, or indigenous knowledge systems."},
            {"id": "cult_3", "text": "● Activities promote multicultural awareness, peace education, or community-based perspectives."},
        ],
    },
    {
        "category": "Sustainable Development Goals Framework Alignment",
        "fill_rgb": (213, 166, 189),  # #D5A6BD exact DOCX color
        "text_rgb": (0, 0, 0),
        "items": [
            {"id": "sdg_1", "text": "● Course topics explicitly or implicitly support one or more SDGs (e.g., Quality Education, Gender Equality, Climate Action)"},
            {"id": "sdg_2", "text": "● Teaching-learning activities encourage sustainability-oriented thinking and advocacy."},
            {"id": "sdg_3", "text": "● Activities provide opportunities for students to reflect on or act on global/local development issues."},
        ],
    },
    {
        "category": "Gender and Development Framework Checklist",
        "fill_rgb": (112, 173, 71),  # #70AD47 exact DOCX color
        "text_rgb": (0, 0, 0),
        "note": "Note: At least one indicator must be marked yes to indicate minimum compliance with each domain.",
        "domains": _GAD_DOMAINS,
        "items": _GAD_ITEMS_FLAT,
    },
    {
        "category": "Curriculum Mapping Alignment",
        "fill_rgb": (255, 217, 102),  # #FFD966 exact DOCX color
        "text_rgb": (0, 0, 0),
        "items": [
            {"id": "map_1", "text": "● Course Outcomes (COs) are clearly aligned with Program Goals/Objectives (PGOs) and Program Outcomes (PIs)"},
            {"id": "map_2", "text": "● Intended Learning Outcomes (ILOs), Content, TLAs, and Assessment Tasks are consistently aligned and clearly mapped based on the Assessment Plan."},
            {"id": "map_3", "text": "● The Revised Bloom’s Taxonomy is applied across course learning outcomes and assessments, consistent with the appropriate PQF level."},
        ],
    },
]


def get_default_checklist_structure() -> Dict[str, Any]:
    annex_items = []
    for sec in ANNEX_A_SECTIONS:
        for item in sec.get("items", []):
            annex_items.append(item)

    return {
        "revision_type": "New",  # "New" or "Major Revision"
        "core_responses": {item["id"]: "FULLY" for item in CORE_EVALUATION_STATEMENTS},
        "core_gaps": {item["id"]: "" for item in CORE_EVALUATION_STATEMENTS},
        "int_responses": {item["id"]: "FULLY" for item in FRAMEWORK_INTEGRATION_AREAS},
        "int_gaps": {item["id"]: "" for item in FRAMEWORK_INTEGRATION_AREAS},
        "annex_responses": {item["id"]: "YES" for item in annex_items},
        "annex_remarks": {item["id"]: "" for item in annex_items},
        "recommendations": "",
        "faculty_action_taken": "",
        "overall_recommendation": "Approved",  # "Approved", "Approved with Minor Revisions", "Revise and Resubmit"
        "committee_members": [
            {"username": "", "name": "", "role": "Review Committee Chair"},
            {"username": "", "name": "", "role": "Review Committee Member"},
            {"username": "", "name": "", "role": "Review Committee Member"},
        ],
        "eval_date": time_utils.now_str("%B %d, %Y"),
    }


def _clean_text(val: Any, has_ttf: bool = True) -> str:
    """Sanitizes text cleanly for Arial TrueType (rich typography) or Helvetica Latin-1 fallback."""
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
        "\u2713": "/",
        "\u2714": "/",
        "\u2717": "x",
        "\u2718": "x",
        "\u2192": "→" if has_ttf else "->",
        "\u2026": "...",
        "\u00a0": " ",
        "\u200b": "",
        "\u200c": "",
        "\u200d": "",
        "\ufeff": "",
        "\u2003": " ",
        "\u2002": " ",
        "\u2009": " ",
        "\u2265": "≥" if has_ttf else ">=",
        "\u2264": "≤" if has_ttf else "<=",
        "\u00b1": "±" if has_ttf else "+/-",
        "\u00b0": "°" if has_ttf else " deg",
    }
    for orig, rep in replacements.items():
        s = s.replace(orig, rep)
    s = re.sub(r"[\U00010000-\U0010ffff]", "", s)
    if not has_ttf:
        return s.encode("latin-1", "replace").decode("latin-1")
    return s


def _save_data_url_image(data_url: str) -> Optional[str]:
    """Helper to write data URL PNG/JPEG into a temp file for FPDF."""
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


def _parse_sem_ay(meta: Dict[str, Any], doc: Dict[str, Any]) -> tuple:
    """Extracts semester and academic_year from meta/doc, parsing semester_ay when split fields are absent."""
    sem = str(meta.get("semester") or "").strip()
    ay = str(meta.get("academic_year") or "").strip()
    raw = str(meta.get("semester_ay") or doc.get("semester_ay") or "").strip()
    if not sem:
        if "," in raw:
            sem = raw.split(",")[0].strip()
        else:
            m_sem = re.search(r"((?:1st|2nd|First|Second|Summer)\s*Semester|Summer)", raw, re.I)
            sem = m_sem.group(0).strip() if m_sem else "1st Semester"
    if not ay:
        m_ay = re.search(r"(\d{4}\s*[-–]\s*\d{4})", raw)
        if m_ay:
            ay = m_ay.group(1).replace(" ", "")
        elif "," in raw:
            ay = raw.split(",")[-1].replace("A.Y.", "").replace("AY", "").strip()
        else:
            ay = "2026-2027"
    return sem, ay


def _format_sig_date(sig_obj: Optional[Dict[str, Any]]) -> str:
    if not sig_obj:
        return "_____________"
    ds = str(sig_obj.get("date_signed") or "").strip()
    if ds:
        dt = time_utils.parse_manila_dt(ds)
        return dt.strftime("%b %d, %Y %I:%M %p PST") if dt else ds
    sa = str(sig_obj.get("signed_at") or "").strip()
    if sa:
        return time_utils.format_pst(sa, "%b %d, %Y %I:%M %p PST")
    return "_____________"


def discover_eval_pdf_fonts(
    win_fonts_dir: str = "C:/Windows/Fonts",
    linux_font_dirs: Optional[List[str]] = None,
    base_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Discovers TrueType/OpenType fonts across Windows (Arial / Arial Narrow)
    and Linux Cloud Run containers (Liberation Sans / Liberation Sans Narrow / DejaVu),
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
        "cinzel": cinzel_path,
        "has_ttf": bool(main_info.get("is_ttf")),
    }


class OfficialEvalPDF(FPDF):
    """
    Official USeP Folio Legal (8.5 x 13.0 inches = 215.9 x 330.2 mm) Evaluation PDF.
    Strictly conforms to FM-USeP-MID-02 Issue Status 01 Revision 00.
    """

    def __init__(self, course_meta: Dict[str, Any]):
        super().__init__(orientation="P", unit="mm", format=(215.9, 330.2))
        self.set_auto_page_break(auto=False)
        # Top margin 12.7 mm, bottom margin 19.05 mm matching samples/Syllabus-Evaluation-Form_EE 211.docx
        self.set_margins(10.8, 12.7, 10.8)
        self.course_meta = course_meta

        fonts = discover_eval_pdf_fonts()
        self.has_ttf = False
        self.font_main = "Helvetica"
        main_info = fonts["main"]
        if main_info.get("is_ttf") and main_info.get("regular"):
            try:
                fam = main_info["family"]
                self.add_font(fam, "", main_info["regular"])
                if main_info.get("bold"):
                    self.add_font(fam, "B", main_info["bold"])
                if main_info.get("italic"):
                    self.add_font(fam, "I", main_info["italic"])
                if main_info.get("bold_italic"):
                    self.add_font(fam, "BI", main_info["bold_italic"])
                self.font_main = fam
                self.has_ttf = True
            except Exception:
                self.font_main = "Helvetica"

        self.font_narrow = self.font_main
        narrow_info = fonts.get("narrow")
        if narrow_info and narrow_info.get("regular"):
            try:
                nfam = narrow_info["family"]
                self.add_font(nfam, "", narrow_info["regular"])
                if narrow_info.get("bold"):
                    self.add_font(nfam, "B", narrow_info["bold"])
                if narrow_info.get("italic"):
                    self.add_font(nfam, "I", narrow_info["italic"])
                if narrow_info.get("bold_italic"):
                    self.add_font(nfam, "BI", narrow_info["bold_italic"])
                self.font_narrow = nfam
            except Exception:
                self.font_narrow = self.font_main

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
        # Match samples/Syllabus-Evaluation-Form_EE 211.docx word/footer1.xml: [162.24, 31.75] = 193.99 mm
        footer_left_w = 162.24
        footer_right_w = 31.75
        footer_x = (215.9 - (footer_left_w + footer_right_w)) / 2.0
        self.set_xy(footer_x, 314.0)
        self.set_draw_color(0, 0, 0)
        self.set_line_width(0.25)
        self.set_text_color(0, 0, 0)
        self.set_font(self.font_main, "", 9.0)
        raw_college = str(self.course_meta.get("college") or "").strip()
        raw_unit = str(self.course_meta.get("academic_unit") or "").strip()
        if raw_college:
            footer_unit = raw_college.title() if raw_college.isupper() else raw_college
            footer_unit = footer_unit.replace(" Of ", " of ")
        elif raw_unit.lower() == "engineering" or not raw_unit:
            footer_unit = "College of Engineering"
        else:
            footer_unit = raw_unit
        acad_unit = _clean_text(footer_unit, self.has_ttf)
        self.cell(footer_left_w, 6.0, acad_unit, border=1, align="C")
        self.cell(footer_right_w, 6.0, f"Page {self.page_no()} of {{nb}}", border=1, align="C")

    def draw_checkbox(self, x: float, y: float, checked: bool = False, size: float = 3.4):
        self.set_draw_color(0, 0, 0)
        self.set_line_width(0.25)
        self.rect(x, y, size, size, style="D")
        if checked:
            self.set_line_width(0.45)
            self.line(x + 0.65, y + 1.75, x + 1.35, y + 2.65)
            self.line(x + 1.35, y + 2.65, x + 2.75, y + 0.75)
            self.set_line_width(0.25)


def generate_syllabus_evaluation_pdf(doc: Dict[str, Any], user_info: Optional[Dict[str, Any]] = None) -> bytes:
    """
    Renders official FM-USeP-MID-02 Syllabus Evaluation Form strictly conforming to
    samples/Syllabus-Evaluation-Form_EE 211.docx:
      - Folio Legal Portrait (215.9 x 330.2 mm), top margin 12.7 mm, bottom margin 19.05 mm
      - Institutional Header [30.82, 99.80, 26.81, 36.88] with USeP seal, Cinzel Bold typography & Document Control Table
      - Exact Black/White & Annex A Color-Coded Headers from official DOCX
      - Dynamic row heights (measuring both statement & observed gap/remarks) and zero mid-row splits
      - Automatic continuation page breaks with repeated table headers and dynamic Page X of Y footer
      - Official Signatories (Review Committee, Faculty Conforme, Program Head, Dean) with e-signatures
    """
    bp = doc.get("blueprint") or {}
    meta = bp.get("metadata") or {}
    wf = doc.get("workflow") or {}
    cl = wf.get("checklist") or {}

    sem_val, ay_val = _parse_sem_ay(meta, doc)

    raw_meta = {
        "course_code": meta.get("course_code") or doc.get("course_code") or "EE 211",
        "course_title": meta.get("course_title") or doc.get("course_title") or "",
        "faculty_name": meta.get("faculty_name") or doc.get("owner_name") or "FACULTY",
        "program": meta.get("program_name") or meta.get("department") or "Bachelor of Science in Electrical Engineering",
        "college": meta.get("college") or "College of Engineering",
        "academic_unit": meta.get("academic_unit") or meta.get("college") or "College of Engineering",
        "course_description": bp.get("course_description") or meta.get("course_description") or "Course description as approved in the curriculum.",
        "semester": sem_val,
        "academic_year": ay_val,
        "revision_type": cl.get("revision_type") or meta.get("version_note") or meta.get("revision_type") or "New",
        "program_head": meta.get("program_head") or "Charito O. Claro",
        "dean_name": meta.get("dean_name") or "Joie D. Cataytay",
    }

    pdf = OfficialEvalPDF(raw_meta)
    pdf.alias_nb_pages()
    fn = pdf.font_main
    has_ttf = pdf.has_ttf

    course_meta = {k: _clean_text(v, has_ttf) for k, v in raw_meta.items()}
    pdf.course_meta = course_meta

    resp_map = cl.get("responses") or cl.get("core_responses") or {}
    gaps_map = cl.get("comments") or cl.get("core_gaps") or {}
    int_resp_map = cl.get("int_responses") or resp_map
    int_gaps_map = cl.get("int_gaps") or gaps_map
    annex_resp = cl.get("annex_responses") or {}
    annex_rem = cl.get("annex_remarks") or {}

    # Support legacy response keys for statements 16-20
    if "core_16" in resp_map and "core_17" not in resp_map:
        val16 = resp_map.get("core_16")
        resp_map.setdefault("core_17", val16)
        resp_map.setdefault("core_18", val16)
        resp_map.setdefault("core_19", val16)
        resp_map.setdefault("core_20", val16)

    sigs_by_role: Dict[str, Any] = {}
    sigs_by_user: Dict[str, Any] = {}
    sig_temp_files: List[str] = []
    for s in wf.get("signatures", []):
        r = s.get("role")
        u = s.get("username")
        if r:
            sigs_by_role[r] = s
        if u:
            sigs_by_user[u] = s

    table_w = 194.31
    x0 = (215.9 - table_w) / 2.0  # Centered cleanly on 215.9 mm portrait page (~10.80 mm)
    y_max = 308.0                 # Respects 19.05 mm bottom margin (330.2 - 19.05 = 311.15 mm)
    col_w3 = [78.84, 15.40, 23.10, 22.56, 54.41]  # sum = 194.31 (matches DOCX [78.58, 15.35, 23.02, 22.49, 54.24])
    col_annex = [84.35, 15.10, 14.01, 80.85]      # sum = 194.31 (matches DOCX [82.81, 14.82, 13.76, 79.38])

    def draw_eval_header(y_cur: float, first_col_title: str) -> float:
        pdf.set_xy(x0, y_cur)
        pdf.set_fill_color(0, 0, 0)
        pdf.set_text_color(255, 255, 255)
        pdf.set_draw_color(0, 0, 0)
        pdf.set_line_width(0.25)
        pdf.set_font(fn, "B", 7.4)
        pdf.cell(col_w3[0], 6.4, f" {first_col_title}", border=1, align="L", fill=True)
        pdf.cell(col_w3[1], 6.4, "FULLY", border=1, align="C", fill=True)
        pdf.cell(col_w3[2], 6.4, "PARTIALLY", border=1, align="C", fill=True)
        pdf.cell(col_w3[3], 6.4, "NOT FULFILLING", border=1, align="C", fill=True)
        pdf.cell(col_w3[4], 6.4, " OBSERVED GAP", border=1, align="L", fill=True)
        pdf.set_text_color(0, 0, 0)
        return y_cur + 6.4

    def draw_eval_row(y_cur: float, item: Dict[str, str], r_map: Dict[str, Any], g_map: Dict[str, Any], header_label: str) -> float:
        stmt = _clean_text(item["text"], has_ttf)
        gap = _clean_text(g_map.get(item["id"]) or "", has_ttf)
        pdf.set_font(fn, "", 7.0)
        stmt_lines = pdf.multi_cell(col_w3[0] - 2.6, 3.2, stmt, dry_run=True, output="LINES")
        gap_lines = pdf.multi_cell(col_w3[4] - 2.6, 3.2, gap, dry_run=True, output="LINES") if gap else []
        n_lines = max(len(stmt_lines), len(gap_lines), 1)
        row_h = max(6.8, n_lines * 3.2 + 2.0)

        if y_cur + row_h > y_max:
            pdf.add_page()
            y_cur = draw_eval_header(13.5, header_label)

        pdf.set_draw_color(0, 0, 0)
        pdf.set_line_width(0.25)
        cx = x0
        for w in col_w3:
            pdf.rect(cx, y_cur, w, row_h)
            cx += w

        pdf.set_font(fn, "", 7.0)
        pdf.set_xy(x0 + 1.3, y_cur + 1.0)
        pdf.multi_cell(col_w3[0] - 2.6, 3.2, stmt, border=0, align="L")

        ans = str(r_map.get(item["id"]) or "FULLY").upper()
        cb_y = y_cur + (row_h - 3.4) / 2.0
        pdf.draw_checkbox(x0 + col_w3[0] + (col_w3[1] - 3.4) / 2.0, cb_y, checked="FULL" in ans, size=3.4)
        pdf.draw_checkbox(x0 + col_w3[0] + col_w3[1] + (col_w3[2] - 3.4) / 2.0, cb_y, checked="PART" in ans, size=3.4)
        pdf.draw_checkbox(x0 + col_w3[0] + col_w3[1] + col_w3[2] + (col_w3[3] - 3.4) / 2.0, cb_y, checked="NOT" in ans, size=3.4)

        if gap:
            pdf.set_font(fn, "", 6.9)
            pdf.set_xy(x0 + col_w3[0] + col_w3[1] + col_w3[2] + col_w3[3] + 1.3, y_cur + 1.0)
            pdf.multi_cell(col_w3[4] - 2.6, 3.2, gap, border=0, align="L")

        return y_cur + row_h

    def draw_annex_header(y_cur: float) -> float:
        pdf.set_xy(x0, y_cur)
        pdf.set_fill_color(0, 0, 0)
        pdf.set_text_color(255, 255, 255)
        pdf.set_draw_color(0, 0, 0)
        pdf.set_line_width(0.25)
        pdf.set_font(fn, "B", 7.4)
        pdf.cell(col_annex[0], 6.0, " COMPONENTS", border=1, align="L", fill=True)
        pdf.cell(col_annex[1], 6.0, "YES", border=1, align="C", fill=True)
        pdf.cell(col_annex[2], 6.0, "NO", border=1, align="C", fill=True)
        pdf.cell(col_annex[3], 6.0, " REMARKS", border=1, align="L", fill=True)
        pdf.set_text_color(0, 0, 0)
        return y_cur + 6.0

    def render_category_row(y_cur: float, title: str, fill_rgb=(220, 220, 220), text_rgb=(0, 0, 0), min_next_h: float = 12.0) -> float:
        if y_cur + 5.2 + min_next_h > y_max:
            pdf.add_page()
            y_cur = draw_annex_header(13.5)
        pdf.set_xy(x0, y_cur)
        pdf.set_fill_color(*fill_rgb)
        pdf.set_text_color(*text_rgb)
        pdf.set_font(fn, "B", 7.5)
        pdf.cell(table_w, 5.2, f" {_clean_text(title, has_ttf)}", border=1, align="L", fill=True)
        pdf.set_text_color(0, 0, 0)
        return y_cur + 5.2

    def render_annex_item(y_cur: float, item_id: str, text: str) -> float:
        clean_txt = _clean_text(text, has_ttf)
        rem = _clean_text(annex_rem.get(item_id) or "", has_ttf)
        pdf.set_font(fn, "", 7.0)
        t_lines = pdf.multi_cell(col_annex[0] - 2.6, 3.2, clean_txt, dry_run=True, output="LINES")
        r_lines = pdf.multi_cell(col_annex[3] - 2.6, 3.2, rem, dry_run=True, output="LINES") if rem else []
        h = max(6.6, max(len(t_lines), len(r_lines), 1) * 3.2 + 2.0)

        if y_cur + h > y_max:
            pdf.add_page()
            y_cur = draw_annex_header(13.5)

        pdf.set_draw_color(0, 0, 0)
        pdf.set_line_width(0.25)
        cx = x0
        for w in col_annex:
            pdf.rect(cx, y_cur, w, h)
            cx += w

        pdf.set_font(fn, "", 7.0)
        pdf.set_xy(x0 + 1.3, y_cur + 1.0)
        pdf.multi_cell(col_annex[0] - 2.6, 3.2, clean_txt, border=0, align="L")

        ans = str(annex_resp.get(item_id) or "YES").upper()
        cb_y = y_cur + (h - 3.4) / 2.0
        pdf.draw_checkbox(x0 + col_annex[0] + (col_annex[1] - 3.4) / 2.0, cb_y, checked=ans in ("YES", "Y", "TRUE", "FULLY"), size=3.4)
        pdf.draw_checkbox(x0 + col_annex[0] + col_annex[1] + (col_annex[2] - 3.4) / 2.0, cb_y, checked=ans in ("NO", "N", "FALSE", "NOT"), size=3.4)

        if rem:
            pdf.set_font(fn, "", 6.9)
            pdf.set_xy(x0 + col_annex[0] + col_annex[1] + col_annex[2] + 1.3, y_cur + 1.0)
            pdf.multi_cell(col_annex[3] - 2.6, 3.2, rem, border=0, align="L")
        return y_cur + h

    try:
        # =====================================================================
        # PAGE 1: Institutional Header, Course Details, Instructions, Core Statements
        # =====================================================================
        pdf.add_page()

        # 1. Institutional Header Table (Exact DOCX Grid: [30.82, 99.80, 26.81, 36.88] = 194.31 mm)
        y = 12.7
        logo_w = 30.82
        center_w = 99.80
        ctrl_lbl_w = 26.81
        ctrl_val_w = 36.88
        hdr_h = 32.5

        pdf.set_draw_color(0, 0, 0)
        pdf.set_line_width(0.25)
        pdf.rect(x0, y, logo_w, hdr_h)
        pdf.rect(x0 + logo_w, y, center_w, hdr_h)

        base_dir = os.path.dirname(os.path.abspath(__file__))
        logo_path = os.path.join(base_dir, "static", "logo_1_Image39.jpg")
        if not os.path.exists(logo_path):
            logo_path = os.path.join(base_dir, "static", "image1.jpg")
        if os.path.exists(logo_path):
            try:
                pdf.image(logo_path, x=x0 + (logo_w - 25.0) / 2.0, y=y + 3.7, w=25.0, h=25.0)
            except Exception:
                pass

        # University text (Cinzel Bold + Arial)
        pdf.set_xy(x0 + logo_w, y + 2.4)
        pdf.set_font(fn, "", 8.2)
        pdf.cell(center_w, 4.0, "Republic of the Philippines", align="C")
        pdf.set_xy(x0 + logo_w, y + 6.7)
        pdf.set_font(pdf.font_cinzel, "B", 10.5)
        pdf.cell(center_w, 4.6, "University of Southeastern Philippines", align="C")
        pdf.set_xy(x0 + logo_w, y + 11.6)
        pdf.set_font(fn, "", 7.8)
        pdf.cell(center_w, 3.8, _clean_text("Iñigo St., Bo. Obrero, Davao City 8000", has_ttf), align="C")
        pdf.set_xy(x0 + logo_w, y + 15.4)
        pdf.cell(center_w, 3.8, "Telephone: (082) 227-8192", align="C")
        pdf.set_xy(x0 + logo_w, y + 19.2)
        pdf.cell(center_w, 3.8, "Website: www.usep.edu.ph", align="C")
        pdf.set_xy(x0 + logo_w, y + 23.0)
        pdf.cell(center_w, 3.8, "Email: president@usep.edu.ph", align="C")

        # Document Control right box (5 rows)
        ctrl_rows = [
            ("Form No.", FORM_INFO["form_no"]),
            ("Issue Status", FORM_INFO["issue_status"]),
            ("Revision No.", FORM_INFO["revision_no"]),
            ("Date Effective", FORM_INFO["date_effective"]),
            ("Approved by", FORM_INFO["approved_by"]),
        ]
        cx = x0 + logo_w + center_w
        for r_i, (k, v) in enumerate(ctrl_rows):
            ry = y + r_i * 6.5
            pdf.set_xy(cx, ry)
            pdf.set_font(fn, "", 7.6)
            pdf.cell(ctrl_lbl_w, 6.5, f" {k}", border=1, align="L")
            pdf.set_font(fn, "B" if r_i == 0 else "", 7.6)
            pdf.cell(ctrl_val_w, 6.5, f" {v}", border=1, align="L")

        # Title Row
        pdf.set_xy(x0, y + hdr_h)
        pdf.set_font(fn, "B", 11.2)
        pdf.cell(table_w, 7.0, FORM_INFO["title"], border=1, align="C")

        # 2. Course Metadata Table (Exact DOCX Grid: [35.19, 80.96, 28.05, 50.11] = 194.31 mm)
        y_meta = y + hdr_h + 7.0 + 2.0
        mc0, mc1, mc2, mc3 = 35.19, 80.96, 28.05, table_w - (35.19 + 80.96 + 28.05)

        is_major = "MAJOR" in str(course_meta["revision_type"]).upper()
        is_new = not is_major
        pdf.set_font(fn, "", 8.0)
        pdf.rect(x0, y_meta, table_w, 6.4)
        pdf.set_xy(x0 + 3.0, y_meta + 1.2)
        pdf.write(4.2, "Choose One:   ")
        cb_y = y_meta + 1.5
        pdf.draw_checkbox(pdf.get_x(), cb_y, checked=is_new, size=3.4)
        pdf.set_x(pdf.get_x() + 5.0)
        pdf.write(4.2, "New      ")
        pdf.draw_checkbox(pdf.get_x(), cb_y, checked=is_major, size=3.4)
        pdf.set_x(pdf.get_x() + 5.0)
        pdf.write(4.2, "Major Revision")

        # Row 1: Faculty Name
        y_meta += 6.4
        pdf.set_xy(x0, y_meta)
        pdf.set_font(fn, "B", 8.0)
        pdf.cell(mc0, 6.0, " Faculty Name", border=1, align="L")
        pdf.set_font(fn, "", 8.0)
        pdf.cell(table_w - mc0, 6.0, f" {course_meta['faculty_name'].upper()}", border=1, align="L")

        # Row 2: Program | Academic Unit
        y_meta += 6.0
        pdf.set_xy(x0, y_meta)
        pdf.set_font(fn, "B", 8.0)
        pdf.cell(mc0, 6.0, " Program", border=1, align="L")
        pdf.set_font(fn, "", 7.6)
        pdf.cell(mc1, 6.0, f" {course_meta['program'].upper()}", border=1, align="L")
        pdf.set_font(fn, "B", 8.0)
        pdf.cell(mc2, 6.0, " Academic Unit", border=1, align="L")
        pdf.set_font(fn, "", 7.6)
        pdf.cell(mc3, 6.0, f" {course_meta['academic_unit'].upper()}", border=1, align="L")

        # Row 3: Course Title
        y_meta += 6.0
        pdf.set_xy(x0, y_meta)
        pdf.set_font(fn, "B", 8.0)
        pdf.cell(mc0, 6.0, " Course Title", border=1, align="L")
        pdf.set_font(fn, "", 8.0)
        dash = "–" if has_ttf else "-"
        title_line = f"{course_meta['course_code']} {dash} {course_meta['course_title']}".strip(" -–").upper()
        pdf.cell(table_w - mc0, 6.0, f" {title_line}", border=1, align="L")

        # Row 4: Course Description (auto-measured, zero clipping)
        y_meta += 6.0
        desc_text = course_meta["course_description"]
        pdf.set_font(fn, "", 7.4)
        desc_lines = pdf.multi_cell(table_w - mc0 - 2.6, 3.4, desc_text, dry_run=True, output="LINES")
        desc_h = max(14.0, len(desc_lines) * 3.4 + 2.4)
        pdf.set_xy(x0, y_meta)
        pdf.set_font(fn, "B", 8.0)
        pdf.cell(mc0, desc_h, " Course Description", border=1, align="L")
        pdf.rect(x0 + mc0, y_meta, table_w - mc0, desc_h)
        pdf.set_xy(x0 + mc0 + 1.3, y_meta + 1.2)
        pdf.set_font(fn, "", 7.4)
        pdf.multi_cell(table_w - mc0 - 2.6, 3.4, desc_text, border=0, align="L")

        # Row 5: Semester | Academic Year
        y_meta += desc_h
        pdf.set_xy(x0, y_meta)
        pdf.set_font(fn, "B", 8.0)
        pdf.cell(mc0, 6.0, " Semester", border=1, align="L")
        pdf.set_font(fn, "", 8.0)
        pdf.cell(mc1, 6.0, f" {course_meta['semester'].upper()}", border=1, align="L")
        pdf.set_font(fn, "B", 8.0)
        pdf.cell(mc2, 6.0, " Academic Year", border=1, align="L")
        pdf.set_font(fn, "", 8.0)
        pdf.cell(mc3, 6.0, f" {course_meta['academic_year'].upper()}", border=1, align="L")

        # 3. Instructions block
        y_inst = y_meta + 6.0 + 2.0
        pdf.set_xy(x0, y_inst)
        pdf.set_font(fn, "", 7.4)
        inst_text = (
            "Instructions: Use this form to evaluate course syllabi. For each statement below, place a check (/) "
            "under the appropriate column if the course FULLY meets the requirement, PARTIALLY complying with, "
            "or NOT FULFILLING the requirements. For indicators that are not fully met, write down the observed gap and recommended action."
        )
        pdf.multi_cell(table_w, 3.5, inst_text, border=0, align="L")
        y_curr = pdf.get_y() + 1.8

        # 4. Core Evaluation Statements (all 25 with automatic overflow page breaks & repeated headers)
        y_curr = draw_eval_header(y_curr, "EVALUATION STATEMENT")
        for item in CORE_EVALUATION_STATEMENTS:
            y_curr = draw_eval_row(y_curr, item, resp_map, gaps_map, "EVALUATION STATEMENT")

        # 5. Framework Integration Areas (ensure header + first row don't orphan)
        y_curr += 3.0
        if y_curr + 20.0 > y_max:
            pdf.add_page()
            y_curr = 13.5
        pdf.set_xy(x0, y_curr)
        pdf.set_font(fn, "B", 8.5)
        pdf.cell(table_w, 5.0, "Attached Checklist of Frameworks Integrated into Course Syllabus", border=0, align="L")
        y_curr += 5.5

        y_curr = draw_eval_header(y_curr, "INTEGRATION AREA")
        for item in FRAMEWORK_INTEGRATION_AREAS:
            y_curr = draw_eval_row(y_curr, item, int_resp_map, int_gaps_map, "INTEGRATION AREA")

        # 6. Recommendations for Course Syllabus Improvement
        y_curr += 3.0
        rec_text = _clean_text(cl.get("recommendations") or cl.get("general_remarks") or "", has_ttf)
        pdf.set_font(fn, "", 7.5)
        rec_lines = pdf.multi_cell(table_w - 3.0, 3.4, rec_text, dry_run=True, output="LINES") if rec_text else []
        rec_h = max(14.0, len(rec_lines) * 3.4 + 2.6)
        if y_curr + 5.2 + rec_h > y_max:
            pdf.add_page()
            y_curr = 13.5

        pdf.set_xy(x0, y_curr)
        pdf.set_font(fn, "B", 8.0)
        pdf.cell(table_w, 4.8, "Recommendations for Course Syllabus Improvement", border=0, align="L")
        y_curr += 5.0
        pdf.rect(x0, y_curr, table_w, rec_h)
        if rec_text:
            pdf.set_xy(x0 + 1.5, y_curr + 1.2)
            pdf.set_font(fn, "", 7.5)
            pdf.multi_cell(table_w - 3.0, 3.4, rec_text, border=0, align="L")
        y_curr += rec_h + 3.0

        # 7. TBL[5] Signatory Block 1: REVIEWED BY: (Course Committee) | CONFORME: (Faculty)
        if y_curr + 38.0 > y_max:
            pdf.add_page()
            y_curr = 12.7
        sig_left_w = 105.57  # proportional to DOCX [104.51, 87.84] across 194.31 mm
        sig_right_w = table_w - sig_left_w
        pdf.set_draw_color(0, 0, 0)
        pdf.set_line_width(0.25)

        pdf.set_xy(x0, y_curr)
        pdf.set_font(fn, "B", 7.8)
        pdf.cell(sig_left_w, 5.2, " REVIEWED BY:", border=1, align="L")
        pdf.cell(sig_right_w, 5.2, " CONFORME:", border=1, align="L")
        y_curr += 5.2

        sig_box_h1 = 31.0
        pdf.rect(x0, y_curr, sig_left_w, sig_box_h1)
        pdf.rect(x0 + sig_left_w, y_curr, sig_right_w, sig_box_h1)

        comm_members = cl.get("committee_members") or wf.get("committee_members") or []
        mem_y = y_curr + 1.4
        for m_idx in range(3):
            m = comm_members[m_idx] if m_idx < len(comm_members) else {}
            m_uname = m.get("username")
            m_name = _clean_text((m.get("name") or "").upper(), has_ttf)
            m_sig = sigs_by_user.get(m_uname) if m_uname else None
            if not m_sig and m_name:
                for s in wf.get("signatures", []):
                    if s.get("full_name") and m_name in s["full_name"].upper():
                        m_sig = s
                        break
            if m_sig and m_sig.get("signature_data"):
                tmp_img = _save_data_url_image(m_sig["signature_data"])
                if tmp_img:
                    if str(m_sig["signature_data"]).startswith("data:image"):
                        sig_temp_files.append(tmp_img)
                    try:
                        pdf.image(tmp_img, x=x0 + 12.0, y=mem_y - 0.8, w=26.0, h=6.2)
                    except Exception:
                        pass

            pdf.line(x0 + 2.5, mem_y + 3.8, x0 + 70.5, mem_y + 3.8)
            pdf.set_xy(x0 + 2.5, mem_y + 4.1)
            pdf.set_font(fn, "B" if m_name else "", 7.3)
            pdf.cell(sig_left_w - 5.0, 3.4, m_name, border=0, align="L")
            mem_y += 7.2

        pdf.set_xy(x0 + 2.5, mem_y)
        pdf.set_font(fn, "", 7.2)
        pdf.cell(sig_left_w - 5.0, 3.6, "(Course Committee)", border=0, align="L")
        mem_y += 3.8
        chair_sig = sigs_by_role.get("review_committee_chair") or sigs_by_role.get("review_committee")
        c_date = _format_sig_date(chair_sig)
        pdf.set_xy(x0 + 2.5, mem_y)
        pdf.cell(sig_left_w - 5.0, 3.6, f"Date: {c_date}", border=0, align="L")

        # Right column: Faculty Conforme (immutable author signature snapshot — never viewer/current_user)
        import syllabus_workflow
        author_snap = syllabus_workflow.resolve_author_signature_snapshot(doc)
        fac_y = y_curr + 1.4
        fac_sig_data = str(author_snap.get("signature_data") or "").strip()
        fac_display_name = _clean_text(
            (author_snap.get("full_name") or course_meta["faculty_name"] or "FACULTY").upper(),
            has_ttf,
        )
        fac_date_raw = str(author_snap.get("submitted_at_pst") or "").strip()
        if not fac_date_raw and author_snap.get("submitted_at"):
            fac_date_raw = time_utils.format_pst(author_snap["submitted_at"], "%b %d, %Y %I:%M %p PST")
        fac_date_str = _clean_text(fac_date_raw or "_____________", has_ttf)

        rendered_fac_img = False
        if fac_sig_data and author_snap.get("has_signature_image", True):
            tmp_img = _save_data_url_image(fac_sig_data)
            if tmp_img:
                if fac_sig_data.startswith("data:image"):
                    sig_temp_files.append(tmp_img)
                try:
                    pdf.image(tmp_img, x=x0 + sig_left_w + 12.0, y=fac_y + 3.5, w=28.0, h=7.5)
                    rendered_fac_img = True
                except Exception:
                    rendered_fac_img = False

        if not rendered_fac_img:
            fallback_sig_name = _clean_text(
                (author_snap.get("full_name") or course_meta["faculty_name"] or "Faculty Author").strip(),
                has_ttf,
            )
            pdf.set_xy(x0 + sig_left_w + 2.5, fac_y + 3.6)
            try:
                pdf.set_font(fn, "I", 8.5)
            except Exception:
                pdf.set_font(fn, "", 8.5)
            pdf.cell(sig_right_w - 5.0, 4.0, fallback_sig_name, border=0, align="L")
            if fac_date_raw:
                pdf.set_xy(x0 + sig_left_w + 2.5, fac_y + 7.4)
                try:
                    pdf.set_font(fn, "I", 6.2)
                except Exception:
                    pdf.set_font(fn, "", 6.2)
                pdf.cell(sig_right_w - 5.0, 3.2, f"Submitted: {fac_date_str}", border=0, align="L")

        pdf.line(x0 + sig_left_w + 2.5, fac_y + 11.2, x0 + sig_left_w + 70.5, fac_y + 11.2)
        pdf.set_xy(x0 + sig_left_w + 2.5, fac_y + 11.6)
        pdf.set_font(fn, "B", 7.5)
        pdf.cell(sig_right_w - 5.0, 3.8, fac_display_name, border=0, align="L")
        pdf.set_xy(x0 + sig_left_w + 2.5, fac_y + 15.5)
        pdf.set_font(fn, "", 7.2)
        pdf.cell(sig_right_w - 5.0, 3.8, "Faculty", border=0, align="L")
        pdf.set_xy(x0 + sig_left_w + 2.5, fac_y + 19.4)
        pdf.cell(sig_right_w - 5.0, 3.8, f"Date: {fac_date_str}", border=0, align="L")

        y_curr = y_curr + sig_box_h1 + 3.0

        # 8. TBL[6]: - TO BE FILLED UP BY THE FACULTY SYLLABUS WRITER - (Exact DOCX Black + #B7B7B7 Gray headers)
        action_taken = _clean_text(cl.get("faculty_action_taken") or "", has_ttf)
        gap_col_w = 74.16
        act_col_w = table_w - gap_col_w
        if action_taken:
            pdf.set_font(fn, "", 7.2)
            a_lines = pdf.multi_cell(act_col_w - 2.6, 3.2, action_taken, dry_run=True, output="LINES")
            act_h = max(12.0, len(a_lines) * 3.2 + 2.2)
        else:
            act_h = 12.0

        if y_curr + 10.5 + act_h > y_max:
            pdf.add_page()
            y_curr = 12.7

        pdf.set_xy(x0, y_curr)
        pdf.set_fill_color(0, 0, 0)
        pdf.set_text_color(255, 255, 255)
        pdf.set_font(fn, "B", 7.5)
        pdf.cell(table_w, 5.2, _clean_text("– TO BE FILLED UP BY THE FACULTY SYLLABUS WRITER –", has_ttf), border=1, align="C", fill=True)
        y_curr += 5.2

        pdf.set_xy(x0, y_curr)
        pdf.set_fill_color(183, 183, 183)  # #B7B7B7 exact DOCX gray
        pdf.set_text_color(0, 0, 0)
        pdf.set_font(pdf.font_narrow, "B", 7.5)
        pdf.cell(gap_col_w, 5.0, " OBSERVED GAP", border=1, align="L", fill=True)
        pdf.cell(act_col_w, 5.0, " ACTION TAKEN", border=1, align="L", fill=True)
        y_curr += 5.0

        if action_taken:
            pdf.rect(x0, y_curr, gap_col_w, act_h)
            pdf.rect(x0 + gap_col_w, y_curr, act_col_w, act_h)
            pdf.set_xy(x0 + gap_col_w + 1.3, y_curr + 1.0)
            pdf.set_font(fn, "", 7.2)
            pdf.multi_cell(act_col_w - 2.6, 3.2, action_taken, border=0, align="L")
            y_curr += act_h + 3.0
        else:
            for _ in range(2):
                pdf.rect(x0, y_curr, gap_col_w, 6.0)
                pdf.rect(x0 + gap_col_w, y_curr, act_col_w, 6.0)
                y_curr += 6.0
            y_curr += 3.0

        # 9. TBL[7] Signatory Block 2: ENDORSED BY: (Program Head) | APPROVED BY: (Dean)
        if y_curr + 28.0 > y_max:
            pdf.add_page()
            y_curr = 12.7

        pdf.set_xy(x0, y_curr)
        pdf.set_font(fn, "B", 7.8)
        pdf.cell(sig_left_w, 5.2, " ENDORSED BY:", border=1, align="L")
        pdf.cell(sig_right_w, 5.2, " APPROVED BY:", border=1, align="L")
        y_curr += 5.2

        sig_box_h2 = 22.8
        pdf.rect(x0, y_curr, sig_left_w, sig_box_h2)
        pdf.rect(x0 + sig_left_w, y_curr, sig_right_w, sig_box_h2)

        ph_sig = sigs_by_role.get("program_head")
        ph_y = y_curr + 1.2
        if ph_sig and ph_sig.get("signature_data"):
            tmp_img = _save_data_url_image(ph_sig["signature_data"])
            if tmp_img:
                if str(ph_sig["signature_data"]).startswith("data:image"):
                    sig_temp_files.append(tmp_img)
                try:
                    pdf.image(tmp_img, x=x0 + 12.0, y=ph_y + 1.0, w=28.0, h=7.5)
                except Exception:
                    pass
        pdf.line(x0 + 2.5, ph_y + 9.0, x0 + 70.5, ph_y + 9.0)
        pdf.set_xy(x0 + 2.5, ph_y + 9.4)
        pdf.set_font(fn, "B", 7.5)
        pdf.cell(sig_left_w - 5.0, 3.8, course_meta["program_head"].upper(), border=0, align="L")
        pdf.set_xy(x0 + 2.5, ph_y + 13.4)
        pdf.set_font(fn, "", 7.2)
        prog_short = re.sub(r"^Bachelor\s+of\s+Science\s+in\s+", "", course_meta["program"], flags=re.I).strip()
        pdf.cell(sig_left_w - 5.0, 3.8, _clean_text(f"Program Head – {prog_short.title()}", has_ttf), border=0, align="L")
        pdf.set_xy(x0 + 2.5, ph_y + 17.4)
        pdf.cell(sig_left_w - 5.0, 3.8, f"Date: {_format_sig_date(ph_sig)}", border=0, align="L")

        dean_sig = sigs_by_role.get("dean")
        dean_y = y_curr + 1.2
        if dean_sig and dean_sig.get("signature_data"):
            tmp_img = _save_data_url_image(dean_sig["signature_data"])
            if tmp_img:
                if str(dean_sig["signature_data"]).startswith("data:image"):
                    sig_temp_files.append(tmp_img)
                try:
                    pdf.image(tmp_img, x=x0 + sig_left_w + 12.0, y=dean_y + 1.0, w=28.0, h=7.5)
                except Exception:
                    pass
        pdf.line(x0 + sig_left_w + 2.5, dean_y + 9.0, x0 + sig_left_w + 70.5, dean_y + 9.0)
        pdf.set_xy(x0 + sig_left_w + 2.5, dean_y + 9.4)
        pdf.set_font(fn, "B", 7.5)
        pdf.cell(sig_right_w - 5.0, 3.8, course_meta["dean_name"].upper(), border=0, align="L")
        pdf.set_xy(x0 + sig_left_w + 2.5, dean_y + 13.4)
        pdf.set_font(fn, "", 7.2)
        pdf.cell(sig_right_w - 5.0, 3.8, "Dean", border=0, align="L")
        pdf.set_xy(x0 + sig_left_w + 2.5, dean_y + 17.4)
        pdf.cell(sig_right_w - 5.0, 3.8, f"Date: {_format_sig_date(dean_sig)}", border=0, align="L")

        # =====================================================================
        # ANNEX A (Starts cleanly on a new page, flows dynamically without clipping)
        # =====================================================================
        pdf.add_page()
        y_ax = 13.5
        pdf.set_xy(x0, y_ax)
        pdf.set_font(fn, "B", 11.0)
        pdf.cell(table_w, 5.2, "Annex A", border=0, align="L")
        y_ax += 6.2

        pdf.set_xy(x0, y_ax)
        pdf.set_font(fn, "B", 8.8)
        title_annex = (
            "Checklist on Conceive, Design, Implement, Operate (CDIO) Framework, Fourth Industrial Revolution (FIRe) "
            "Framework, Cultural and Conflict Sensitivity, Sustainable Development Goals (SDG)\n"
            "and Gender and Development (GAD) Framework"
        )
        pdf.multi_cell(table_w, 4.0, title_annex, border=0, align="C")
        y_ax = pdf.get_y() + 2.0

        pdf.set_xy(x0, y_ax)
        pdf.set_font(fn, "", 7.5)
        pdf.cell(
            table_w,
            4.0,
            "Direction: Tick the appropriate box to indicate the presence or absence of the following indicators in the course syllabus reviewed.",
            border=0,
            align="L",
        )
        y_ax += 5.2

        y_ax = draw_annex_header(y_ax)

        # Sections 0..3 (CDIO, FIRe, Cultural Sensitivity, SDGs)
        for sec in ANNEX_A_SECTIONS[:4]:
            y_ax = render_category_row(y_ax, sec["category"], fill_rgb=sec["fill_rgb"], text_rgb=sec["text_rgb"])
            for it in sec["items"]:
                y_ax = render_annex_item(y_ax, it["id"], it["text"])

        # Section 4: GAD (with exact green banner + 4 Domains)
        gad_sec = ANNEX_A_SECTIONS[4]
        y_ax = render_category_row(y_ax, gad_sec["category"], fill_rgb=gad_sec["fill_rgb"], text_rgb=gad_sec["text_rgb"], min_next_h=16.0)

        note_txt = _clean_text(gad_sec["note"], has_ttf)
        pdf.set_xy(x0, y_ax)
        pdf.set_fill_color(*gad_sec["fill_rgb"])
        pdf.set_font(fn, "I", 7.0)
        pdf.cell(table_w, 4.4, f" {note_txt}", border=1, align="L", fill=True)
        y_ax += 4.4

        for d in gad_sec["domains"]:
            dom_title = _clean_text(d["domain"], has_ttf)
            dom_desc = _clean_text(d["desc"], has_ttf)
            pdf.set_font(fn, "", 7.0)
            d_lines = pdf.multi_cell(table_w - 2.6, 3.2, dom_desc, dry_run=True, output="LINES")
            dh = max(5.2, len(d_lines) * 3.2 + 1.6)
            # Keep domain title + desc + at least first item together
            if y_ax + 4.4 + dh + 10.0 > y_max:
                pdf.add_page()
                y_ax = draw_annex_header(13.5)

            pdf.set_xy(x0, y_ax)
            pdf.set_fill_color(226, 239, 218)  # subtle soft green tint for GAD domain header
            pdf.set_font(fn, "B", 7.2)
            pdf.cell(table_w, 4.4, f" {dom_title}", border=1, align="L", fill=True)
            y_ax += 4.4

            pdf.rect(x0, y_ax, table_w, dh)
            pdf.set_xy(x0 + 1.3, y_ax + 0.8)
            pdf.set_font(fn, "", 7.0)
            pdf.multi_cell(table_w - 2.6, 3.2, dom_desc, border=0, align="L")
            y_ax += dh

            for it in d["items"]:
                y_ax = render_annex_item(y_ax, it["id"], it["text"])

        # Section 5: Curriculum Mapping Alignment
        map_sec = ANNEX_A_SECTIONS[5]
        y_ax = render_category_row(y_ax, map_sec["category"], fill_rgb=map_sec["fill_rgb"], text_rgb=map_sec["text_rgb"])
        for it in map_sec["items"]:
            y_ax = render_annex_item(y_ax, it["id"], it["text"])

        # =====================================================================
        # FINAL PAGE: Other Comments & Ruled Lines (matching official 5-page form)
        # =====================================================================
        pdf.add_page()
        y_last = 14.0
        pdf.set_xy(x0, y_last)
        pdf.set_font(fn, "B", 10.5)
        pdf.cell(table_w, 6.0, "Other Comments:", border=0, align="L")
        y_last += 8.0

        other_comm = _clean_text(cl.get("other_comments") or "", has_ttf)
        if other_comm:
            pdf.set_xy(x0, y_last)
            pdf.set_font(fn, "", 8.5)
            pdf.multi_cell(table_w, 4.5, other_comm, border=0, align="L")
            y_last = pdf.get_y() + 6.0

        pdf.set_draw_color(0, 0, 0)
        pdf.set_line_width(0.22)
        for _ in range(6):
            if y_last > y_max - 4.0:
                break
            pdf.line(x0, y_last, x0 + table_w, y_last)
            y_last += 8.0

        return bytes(pdf.output())
    finally:
        for f in sig_temp_files:
            if os.path.exists(f):
                try:
                    os.remove(f)
                except Exception:
                    pass
