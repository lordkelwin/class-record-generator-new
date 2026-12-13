"""
Official USeP Table of Specifications (FM-USeP-MID-03, Issue 01 Rev 00)
and TOS Test Review Form (FM-USeP-MID-04, Issue 01 Rev 00) PDF Generator.

Strictly conforms to:
  - samples/FM-USeP-MID-03_Table of Specification_rev00.docx (Folio Legal Landscape 330.2 x 215.9 mm)
  - controlled documents/FM-USeP-MID-04_TOS Test Review Form_rev00.docx (Letter Portrait 215.9 x 279.4 mm)
  - Bundled Cinzel Bold typography, Arial TrueType body text, and USeP Controlled Document standards.
"""
import base64
import os
import re
import tempfile
from typing import Any, Dict, List, Optional
from fpdf import FPDF


def _clean_text(val: Any, has_ttf: bool = True) -> str:
    """Sanitizes text cleanly for Arial TrueType or Helvetica Latin-1 fallback."""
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
        "\u2610": "[ ]",
        "\u2611": "[X]",
        "\u2b1c": "[ ]",
        "\u2192": "→" if has_ttf else "->",
        "\u2265": "≥" if has_ttf else ">=",
        "\u2264": "≤" if has_ttf else "<=",
        "\u00a0": " ",
        "\u200b": "",
        "\ufeff": "",
        "\t": " ",
    }
    for old, new in replacements.items():
        s = s.replace(old, new)
    s = re.sub(r"[\U00010000-\U0010ffff]", "", s)
    if not has_ttf:
        return s.encode("latin-1", "replace").decode("latin-1")
    return s


def _save_data_url_image(data_url: str) -> Optional[str]:
    """Helper to write data URL PNG/JPEG into a temp file for FPDF."""
    if not data_url or not isinstance(data_url, str):
        return None
    if not data_url.startswith("data:image"):
        return data_url if os.path.exists(data_url) else None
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


class OfficialTosBasePDF(FPDF):
    """Base class for USeP Controlled Document TOS PDFs (supports Landscape MID-03 & Portrait MID-04)."""

    def __init__(
        self,
        course_meta: Dict[str, Any],
        orientation: str = "P",
        page_format=(215.9, 279.4),
        margin: float = 12.7,
        footer_unit: str = "College of Engineering",
    ):
        super().__init__(orientation=orientation, unit="mm", format=page_format)
        self.set_auto_page_break(auto=False)
        self.set_margins(margin, margin, margin)
        self.course_meta = course_meta
        self._margin_mm = margin
        self._footer_unit = footer_unit

        base_dir = os.path.dirname(os.path.abspath(__file__))
        win_fonts = "C:/Windows/Fonts"
        self.has_ttf = False

        arial_path = os.path.join(win_fonts, "arial.ttf")
        arialbd_path = os.path.join(win_fonts, "arialbd.ttf")
        if os.path.exists(arial_path) and os.path.exists(arialbd_path):
            try:
                self.add_font("Arial", "", arial_path)
                self.add_font("Arial", "B", arialbd_path)
                if os.path.exists(os.path.join(win_fonts, "ariali.ttf")):
                    self.add_font("Arial", "I", os.path.join(win_fonts, "ariali.ttf"))
                self.font_main = "Arial"
                self.has_ttf = True
            except Exception:
                self.font_main = "Helvetica"
        else:
            self.font_main = "Helvetica"

        cinzel_local = os.path.join(base_dir, "fonts", "Cinzel-Bold.otf")
        cinzel_win = os.path.join(win_fonts, "Cinzel-Bold.otf")
        cinzel_path = cinzel_local if os.path.exists(cinzel_local) else cinzel_win
        if os.path.exists(cinzel_path):
            try:
                self.add_font("Cinzel", "B", cinzel_path)
                self.font_cinzel = "Cinzel"
            except Exception:
                self.font_cinzel = self.font_main
        else:
            self.font_cinzel = self.font_main

    def footer(self):
        usable_w = self.w - 2.0 * self._margin_mm
        fy = self.h - 11.5
        self.set_draw_color(180, 180, 180)
        self.set_line_width(0.2)
        self.line(self._margin_mm, fy - 0.8, self._margin_mm + usable_w, fy - 0.8)
        self.set_draw_color(0, 0, 0)
        self.set_text_color(0, 0, 0)
        self.set_xy(self._margin_mm, fy)
        self.set_font(self.font_main, "I", 8.2)
        self.cell(usable_w - 48.0, 5.0, _clean_text(self._footer_unit, self.has_ttf), border=0, align="L")
        self.cell(48.0, 5.0, f"Page {self.page_no()} of {{nb}}", border=0, align="R")

    def draw_controlled_header(
        self,
        form_no: str,
        title: str,
        x0: float = 12.7,
        y: float = 12.7,
        table_w: float = 190.5,
        logo_w: float = 29.5,
        ctrl_lbl_w: float = 26.0,
        ctrl_val_w: float = 34.0,
    ) -> float:
        """Draws the official USeP header matching DOCX Table 0 (Logo | University | Document Control Box + Title Bar)."""
        center_w = table_w - logo_w - ctrl_lbl_w - ctrl_val_w
        row_h = 6.2
        hdr_h = row_h * 5  # 31.0 mm

        self.set_draw_color(0, 0, 0)
        self.set_line_width(0.25)
        self.rect(x0, y, logo_w, hdr_h)
        self.rect(x0 + logo_w, y, center_w, hdr_h)

        base_dir = os.path.dirname(os.path.abspath(__file__))
        logo_path = os.path.join(base_dir, "static", "logo_1_Image39.jpg")
        if not os.path.exists(logo_path):
            logo_path = os.path.join(base_dir, "static", "image1.jpg")
        if os.path.exists(logo_path):
            try:
                logo_sz = min(25.5, logo_w - 4.0)
                self.image(logo_path, x=x0 + (logo_w - logo_sz) / 2.0, y=y + (hdr_h - logo_sz) / 2.0, w=logo_sz, h=logo_sz)
            except Exception:
                pass

        # University details (center block — Cinzel Bold for University name)
        cx_mid = x0 + logo_w
        cinzel_sz = 14.0 if center_w > 160.0 else 10.6
        self.set_xy(cx_mid, y + 2.0)
        self.set_font(self.font_main, "", 8.2)
        self.cell(center_w, 4.0, "Republic of the Philippines", align="C")
        self.set_xy(cx_mid, y + 6.3)
        self.set_font(self.font_cinzel, "B", cinzel_sz)
        self.cell(center_w, 5.2, "University of Southeastern Philippines", align="C")
        self.set_xy(cx_mid, y + 11.7)
        self.set_font(self.font_main, "", 7.8)
        self.cell(center_w, 3.8, _clean_text("Iñigo St., Bo. Obrero, Davao City 8000", self.has_ttf), align="C")
        self.set_xy(cx_mid, y + 15.5)
        self.cell(center_w, 3.8, "Telephone: (082) 227-8192", align="C")
        self.set_xy(cx_mid, y + 19.3)
        self.cell(center_w, 3.8, "Website: www.usep.edu.ph", align="C")
        self.set_xy(cx_mid, y + 23.1)
        self.cell(center_w, 3.8, "Email: president@usep.edu.ph", align="C")

        # Document Control Table (right block)
        ctrl_rows = [
            ("Form No.", form_no),
            ("Issue Status", "01"),
            ("Revision No.", "00"),
            ("Date Effective", "05 January 2026"),
            ("Approved by", "President"),
        ]
        cx = x0 + logo_w + center_w
        for r_i, (k, v) in enumerate(ctrl_rows):
            ry = y + r_i * row_h
            self.set_xy(cx, ry)
            self.set_font(self.font_main, "", 7.6)
            self.cell(ctrl_lbl_w, row_h, f" {k}", border=1, align="L")
            self.set_font(self.font_main, "B" if r_i == 0 else "", 7.6)
            self.cell(ctrl_val_w, row_h, f" {v}", border=1, align="L")

        # Title Row
        self.set_xy(x0, y + hdr_h)
        self.set_font(self.font_main, "B", 11.5)
        self.cell(table_w, 7.2, title, border=1, align="C")
        return y + hdr_h + 7.2

    def draw_checkbox(self, x: float, y: float, checked: bool = False, size: float = 3.4):
        self.set_draw_color(0, 0, 0)
        self.set_line_width(0.25)
        self.rect(x, y, size, size)
        if checked:
            self.set_line_width(0.45)
            self.line(x + 0.65, y + 1.75, x + 1.35, y + 2.65)
            self.line(x + 1.35, y + 2.65, x + 2.75, y + 0.75)
            self.set_line_width(0.25)


# =========================================================================
# 1. FM-USeP-MID-03 Table of Specifications Generator (Folio Landscape)
# =========================================================================
def generate_tos_pdf_bytes(doc: Dict[str, Any], term: str = "midterm") -> bytes:
    """Renders the official FM-USeP-MID-03 Table of Specifications PDF in 8.5x13 Folio Landscape."""
    from tos_workflow import get_course_tos

    tos = get_course_tos(doc, term)
    college_raw = tos.get("college") or "COLLEGE OF ENGINEERING"
    course_meta = {
        "course_code": tos.get("course_code") or doc.get("course_code") or "EE 211",
        "course_title": tos.get("course_title") or doc.get("course_title") or "Course Title",
        "credit_units": tos.get("credit_units") or "3.0 Units",
        "examination_period": tos.get("examination_period") or f"{term.title()} Examination",
        "semester": tos.get("semester") or "1st Semester",
        "academic_year": tos.get("academic_year") or "2026-2027",
        "revision_type": str(tos.get("revision_type") or "new").lower(),
        "no_change_sem_ay": tos.get("no_change_sem_ay") or "",
        "college": college_raw,
        "academic_unit": tos.get("academic_unit") or "College of Engineering",
        "faculty_name": tos.get("faculty_name") or doc.get("owner_name") or "Faculty",
        "committee_chair_name": tos.get("committee_chair_name") or "Committee Chair",
        "dean_name": tos.get("dean_name") or "Joie D. Cataytay",
    }

    # Exact FM-USeP-MID-03_rev00.docx page setup: Folio Legal LANDSCAPE (330.2 x 215.9 mm), 12.7 mm margins
    x0 = 12.7
    table_w = 304.8
    y_max = 196.0

    pdf = OfficialTosBasePDF(
        course_meta,
        orientation="L",
        page_format=(215.9, 330.2),
        margin=x0,
        footer_unit=str(college_raw).title() if str(college_raw).isupper() else str(college_raw),
    )
    pdf.alias_nb_pages()
    pdf.add_page()

    fn = pdf.font_main
    has_ttf = pdf.has_ttf
    cm = {k: _clean_text(v, has_ttf) for k, v in course_meta.items()}

    # Exact DOCX Table 1 column widths: [97.0, 27.7, 29.3, 36.4, 29.3, 33.7, 51.4] -> sum = 304.8 mm
    col_w = {
        "lo": 97.0,
        "rem": 27.7,
        "und": 29.3,
        "app": 36.4,
        "eva": 29.3,
        "pts": 33.7,
        "place": 51.4,
    }

    def draw_tos_table_header(y_hdr: float) -> float:
        hdr_h = 10.5
        pdf.set_draw_color(0, 0, 0)
        pdf.set_line_width(0.25)
        pdf.set_fill_color(230, 230, 230)
        pdf.set_font(fn, "B", 8.4)
        headers = [
            (col_w["lo"], "Learning Outcomes"),
            (col_w["rem"], "Remembering"),
            (col_w["und"], "Understanding"),
            (col_w["app"], "Application/\nAnalysis"),
            (col_w["eva"], "Evaluation/\nCreation"),
            (col_w["pts"], "Points"),
            (col_w["place"], "Item Placement"),
        ]
        cx = x0
        for w, lbl in headers:
            pdf.rect(cx, y_hdr, w, hdr_h, style="DF")
            lines = lbl.split("\n")
            th = len(lines) * 3.8
            sy = y_hdr + (hdr_h - th) / 2.0
            for li, l_txt in enumerate(lines):
                pdf.set_xy(cx + 0.8, sy + li * 3.8)
                pdf.cell(w - 1.6, 3.8, l_txt, border=0, align="C")
            cx += w
        return y_hdr + hdr_h

    temp_files: List[str] = []
    try:
        # 1. Header Box (Exact DOCX Table 0 grid: [33.2, 212.6, 27.8, 31.2])
        y_after_hdr = pdf.draw_controlled_header(
            "FM-USeP-MID-03",
            "TABLE OF SPECIFICATIONS (TOS)",
            x0=x0,
            y=12.7,
            table_w=table_w,
            logo_w=33.2,
            ctrl_lbl_w=27.8,
            ctrl_val_w=31.2,
        )

        # 2. Course Details & Revision Checkboxes
        y_meta = y_after_hdr + 3.0
        pdf.set_xy(x0, y_meta)
        pdf.set_font(fn, "B", 10.0)
        dash = "–" if has_ttf else "-"
        pdf.cell(table_w, 5.2, f"{cm['course_code']} {dash} {cm['course_title']}", border=0, align="L")

        y_meta += 5.4
        pdf.set_xy(x0, y_meta)
        pdf.set_font(fn, "", 9.2)
        pdf.cell(table_w, 5.0, cm["examination_period"], border=0, align="L")

        y_meta += 5.6
        pdf.set_xy(x0, y_meta)
        is_new = cm["revision_type"] == "new"
        is_rev = cm["revision_type"] == "revised"
        is_nc = cm["revision_type"] == "no_change"

        cb_y = y_meta + 0.7
        pdf.draw_checkbox(x0, cb_y, checked=is_new, size=3.4)
        pdf.set_xy(x0 + 4.8, y_meta)
        pdf.write(4.6, "New          ")

        pdf.draw_checkbox(pdf.get_x(), cb_y, checked=is_rev, size=3.4)
        pdf.set_x(pdf.get_x() + 4.8)
        pdf.write(4.6, "Revised          ")

        pdf.draw_checkbox(pdf.get_x(), cb_y, checked=is_nc, size=3.4)
        pdf.set_x(pdf.get_x() + 4.8)
        nc_label = f"No change, last used in {cm['no_change_sem_ay']}" if cm["no_change_sem_ay"] else "No change, last used in ________________"
        pdf.write(4.6, nc_label)

        # 3. Table of Specifications Grid (Zero dropped rows; clean continuation pages + repeated headers)
        y_curr = draw_tos_table_header(y_meta + 7.2)

        rows = tos.get("rows") or []
        for r_idx, r in enumerate(rows):
            topic_txt = _clean_text(r.get("topic") or f"Topic {r_idx + 1}", has_ttf)
            clo_str = _clean_text(r.get("clo") or "", has_ttf)
            display_text = f"{topic_txt} [{clo_str}]" if clo_str else topic_txt
            place_txt = _clean_text(r.get("item_placement") or "", has_ttf)

            pdf.set_font(fn, "", 8.0)
            lo_lines = pdf.multi_cell(col_w["lo"] - 3.0, 4.0, display_text, dry_run=True, output="LINES")
            pl_lines = pdf.multi_cell(col_w["place"] - 3.0, 4.0, place_txt, dry_run=True, output="LINES") if place_txt else []
            row_h = max(7.5, max(len(lo_lines), len(pl_lines), 1) * 4.0 + 2.4)

            if y_curr + row_h > y_max:
                pdf.add_page()
                y_curr = draw_tos_table_header(12.7)

            pdf.set_draw_color(0, 0, 0)
            pdf.set_line_width(0.25)
            cx = x0
            for key in ("lo", "rem", "und", "app", "eva", "pts", "place"):
                pdf.rect(cx, y_curr, col_w[key], row_h)
                cx += col_w[key]

            # Left learning outcome cell (multi-line, vertically centered)
            pdf.set_font(fn, "", 8.0)
            lo_th = len(lo_lines) * 4.0
            pdf.set_xy(x0 + 1.5, y_curr + max(1.0, (row_h - lo_th) / 2.0))
            pdf.multi_cell(col_w["lo"] - 3.0, 4.0, display_text, border=0, align="L")

            # Numeric columns
            cx = x0 + col_w["lo"]
            for key, field in (
                ("rem", "remembering"),
                ("und", "understanding"),
                ("app", "applying_analyzing"),
                ("eva", "evaluating_creating"),
                ("pts", "total_points"),
            ):
                pdf.set_xy(cx, y_curr)
                pdf.set_font(fn, "B" if key == "pts" else "", 8.2)
                pdf.cell(col_w[key], row_h, str(r.get(field) if r.get(field) is not None else 0), border=0, align="C")
                cx += col_w[key]

            # Item placement cell (wrapped cleanly)
            pdf.set_font(fn, "", 8.0)
            if pl_lines:
                pl_th = len(pl_lines) * 4.0
                pdf.set_xy(cx + 1.5, y_curr + max(1.0, (row_h - pl_th) / 2.0))
                pdf.multi_cell(col_w["place"] - 3.0, 4.0, place_txt, border=0, align="C")

            y_curr += row_h

        # Keep TOTAL + Cognitive Balance rows together
        if y_curr + 14.0 > y_max:
            pdf.add_page()
            y_curr = draw_tos_table_header(12.7)

        totals = tos.get("totals") or {}
        pdf.set_xy(x0, y_curr)
        pdf.set_fill_color(242, 242, 242)
        pdf.set_font(fn, "B", 8.4)
        pdf.cell(col_w["lo"], 7.2, "TOTAL", border=1, align="C", fill=True)
        pdf.cell(col_w["rem"], 7.2, str(totals.get("remembering") or 0), border=1, align="C", fill=True)
        pdf.cell(col_w["und"], 7.2, str(totals.get("understanding") or 0), border=1, align="C", fill=True)
        pdf.cell(col_w["app"], 7.2, str(totals.get("applying_analyzing") or 0), border=1, align="C", fill=True)
        pdf.cell(col_w["eva"], 7.2, str(totals.get("evaluating_creating") or 0), border=1, align="C", fill=True)
        pdf.cell(col_w["pts"], 7.2, str(totals.get("total_points") or 0), border=1, align="C", fill=True)
        placement_total = f"1 - {totals.get('total_points', 0)}" if totals.get("total_points") else ""
        pdf.cell(col_w["place"], 7.2, placement_total, border=1, align="C", fill=True)

        y_curr += 7.2
        pdf.set_xy(x0, y_curr)
        pdf.set_font(fn, "I", 8.0)
        pdf.cell(col_w["lo"], 6.4, "Cognitive Domain Balance (%)", border=1, align="C")
        pdf.cell(col_w["rem"], 6.4, f"{totals.get('pct_remembering', 0)}%", border=1, align="C")
        pdf.cell(col_w["und"], 6.4, f"{totals.get('pct_understanding', 0)}%", border=1, align="C")
        pdf.cell(col_w["app"], 6.4, f"{totals.get('pct_applying_analyzing', 0)}%", border=1, align="C")
        pdf.cell(col_w["eva"], 6.4, f"{totals.get('pct_evaluating_creating', 0)}%", border=1, align="C")
        pdf.cell(col_w["pts"], 6.4, "100%" if totals.get("total_points") else "0%", border=1, align="C")
        pdf.cell(col_w["place"], 6.4, "", border=1, align="C")
        y_curr += 6.4

        # 4. Signatory Block (3 Columns — Prepared by | Reviewed by | Approved by)
        sig_block_h = 31.0
        if y_curr + 10.0 + sig_block_h > y_max:
            pdf.add_page()
            y_sig = 20.0
        else:
            y_sig = max(y_curr + 10.0, 158.0)
            if y_sig + sig_block_h > y_max:
                y_sig = y_curr + 8.0

        sig_w = table_w / 3.0  # 101.6 mm each
        sigs = tos.get("signatures") or {}
        fac_sig = sigs.get("faculty") or {}
        chair_sig = sigs.get("committee_chair") or {}
        dean_sig = sigs.get("dean") or {}

        college_title = cm["college"].title() if cm["college"].isupper() else cm["college"]
        signatories = [
            ("Prepared by:", fac_sig, fac_sig.get("name") or cm["faculty_name"], "Faculty"),
            ("Reviewed by:", chair_sig, chair_sig.get("name") or cm["committee_chair_name"], "Committee Chair"),
            ("Approved by:", dean_sig, dean_sig.get("name") or cm["dean_name"], f"Dean, {college_title}"),
        ]

        for idx, (lbl, sig_obj, name_raw, role_lbl) in enumerate(signatories):
            sx = x0 + idx * sig_w
            pdf.set_xy(sx, y_sig)
            pdf.set_font(fn, "", 8.6)
            pdf.cell(sig_w, 4.5, lbl, align="L")

            tmp_img = _save_data_url_image(sig_obj.get("signature_data") or "")
            if tmp_img:
                if str(sig_obj.get("signature_data") or "").startswith("data:image"):
                    temp_files.append(tmp_img)
                try:
                    pdf.image(tmp_img, x=sx + 10.0, y=y_sig + 4.5, w=36.0, h=13.0)
                except Exception:
                    pass

            pdf.set_draw_color(0, 0, 0)
            pdf.set_line_width(0.25)
            pdf.line(sx, y_sig + 18.2, sx + 74.0, y_sig + 18.2)
            pdf.set_xy(sx, y_sig + 19.0)
            pdf.set_font(fn, "B", 8.6)
            clean_name = _clean_text(str(name_raw or "").upper(), has_ttf)
            if clean_name == "COMMITTEE CHAIR":
                clean_name = ""
            pdf.cell(sig_w - 4.0, 4.4, clean_name, align="L")
            pdf.set_xy(sx, y_sig + 23.5)
            pdf.set_font(fn, "", 8.2)
            pdf.cell(sig_w - 4.0, 4.0, _clean_text(role_lbl, has_ttf), align="L")

        return bytes(pdf.output())
    finally:
        for tf in temp_files:
            try:
                if os.path.exists(tf):
                    os.remove(tf)
            except Exception:
                pass


# =========================================================================
# 2. FM-USeP-MID-04 TOS Test Review Form Generator (Letter Portrait)
# =========================================================================
def generate_tos_review_form_pdf_bytes(doc: Dict[str, Any], term: str = "midterm") -> bytes:
    """Renders the official FM-USeP-MID-04 TOS/Test Review Form PDF in 8.5x11 Letter Portrait."""
    from tos_workflow import get_course_tos

    tos = get_course_tos(doc, term)
    acad_raw = tos.get("academic_unit") or tos.get("college") or "College of Engineering"
    course_meta = {
        "course_code": tos.get("course_code") or doc.get("course_code") or "EE 211",
        "course_title": tos.get("course_title") or doc.get("course_title") or "Course Title",
        "course_description": tos.get("course_description") or "Course description as approved in the curriculum.",
        "faculty_name": tos.get("faculty_name") or doc.get("owner_name") or "Faculty",
        "program": tos.get("program_name") or "Bachelor of Science in Electrical Engineering",
        "academic_unit": acad_raw,
        "semester": tos.get("semester") or "1st Semester",
        "academic_year": tos.get("academic_year") or "2026-2027",
        "dean_name": tos.get("dean_name") or "Joie D. Cataytay",
    }

    # Exact FM-USeP-MID-04_rev00.docx page setup: Letter PORTRAIT (215.9 x 279.4 mm), 12.7 mm margins
    x0 = 12.7
    table_w = 190.5
    y_max = 260.0

    pdf = OfficialTosBasePDF(
        course_meta,
        orientation="P",
        page_format=(215.9, 279.4),
        margin=x0,
        footer_unit=str(acad_raw).title() if str(acad_raw).isupper() else str(acad_raw),
    )
    pdf.alias_nb_pages()
    pdf.add_page()

    fn = pdf.font_main
    has_ttf = pdf.has_ttf
    cm = {k: _clean_text(v, has_ttf) for k, v in course_meta.items()}

    temp_files: List[str] = []
    try:
        # 1. Header Box (Exact DOCX Table 0 grid: [29.5, 101.0, 26.0, 34.0] -> sum 190.5 mm)
        y_after_hdr = pdf.draw_controlled_header(
            "FM-USeP-MID-04",
            "TOS/TEST REVIEW FORM",
            x0=x0,
            y=12.7,
            table_w=table_w,
            logo_w=29.5,
            ctrl_lbl_w=26.0,
            ctrl_val_w=34.0,
        )

        # 2. Course Details Table (Exact DOCX Table 1 grid: [38.5, 74.5, 29.5, 48.0] -> sum 190.5 mm)
        c1, c2, c3, c4 = 38.5, 74.5, 29.5, 48.0
        val_full_w = c2 + c3 + c4  # 152.0 mm
        y_meta = y_after_hdr + 2.5

        is_mid = term.lower() == "midterm"
        pdf.set_draw_color(0, 0, 0)
        pdf.set_line_width(0.25)
        pdf.rect(x0, y_meta, table_w, 6.6)
        pdf.set_xy(x0 + 3.0, y_meta + 1.2)
        pdf.set_font(fn, "", 8.4)
        pdf.write(4.2, "Choose One:   ")
        cb_y = y_meta + 1.5
        pdf.draw_checkbox(pdf.get_x(), cb_y, checked=is_mid, size=3.4)
        pdf.set_x(pdf.get_x() + 4.8)
        pdf.write(4.2, "Midterm Exam          ")
        pdf.draw_checkbox(pdf.get_x(), cb_y, checked=(not is_mid), size=3.4)
        pdf.set_x(pdf.get_x() + 4.8)
        pdf.write(4.2, "Final Exam")

        # Faculty Name Row
        y_meta += 6.6
        pdf.set_xy(x0, y_meta)
        pdf.set_font(fn, "B", 8.2)
        pdf.cell(c1, 6.2, " Faculty Name", border=1, align="L")
        pdf.set_font(fn, "", 8.2)
        pdf.cell(val_full_w, 6.2, f" {cm['faculty_name'].upper()}", border=1, align="L")

        # Program | Academic Unit (wrapped cleanly if long)
        y_meta += 6.2
        pdf.set_font(fn, "", 7.8)
        prog_lines = pdf.multi_cell(c2 - 2.6, 3.6, cm["program"].upper(), dry_run=True, output="LINES")
        unit_lines = pdf.multi_cell(c4 - 2.6, 3.6, cm["academic_unit"].upper(), dry_run=True, output="LINES")
        row_pu_h = max(6.4, max(len(prog_lines), len(unit_lines), 1) * 3.6 + 2.0)

        pdf.set_xy(x0, y_meta)
        pdf.set_font(fn, "B", 8.2)
        pdf.cell(c1, row_pu_h, " Program", border=1, align="L")
        pdf.rect(x0 + c1, y_meta, c2, row_pu_h)
        pdf.set_xy(x0 + c1 + 1.3, y_meta + max(1.0, (row_pu_h - len(prog_lines) * 3.6) / 2.0))
        pdf.set_font(fn, "", 7.8)
        pdf.multi_cell(c2 - 2.6, 3.6, cm["program"].upper(), border=0, align="L")

        pdf.set_xy(x0 + c1 + c2, y_meta)
        pdf.set_font(fn, "B", 8.2)
        pdf.cell(c3, row_pu_h, " Academic Unit", border=1, align="L")
        pdf.rect(x0 + c1 + c2 + c3, y_meta, c4, row_pu_h)
        pdf.set_xy(x0 + c1 + c2 + c3 + 1.3, y_meta + max(1.0, (row_pu_h - len(unit_lines) * 3.6) / 2.0))
        pdf.set_font(fn, "", 7.8)
        pdf.multi_cell(c4 - 2.6, 3.6, cm["academic_unit"].upper(), border=0, align="L")

        # Course Title
        y_meta += row_pu_h
        dash = "–" if has_ttf else "-"
        full_course_title = f"{cm['course_code']} {dash} {cm['course_title']}"
        pdf.set_xy(x0, y_meta)
        pdf.set_font(fn, "B", 8.2)
        pdf.cell(c1, 6.2, " Course Title", border=1, align="L")
        pdf.set_font(fn, "", 8.2)
        pdf.cell(val_full_w, 6.2, f" {full_course_title}", border=1, align="L")

        # Course Description (untruncated, auto-measured, single crisp border)
        y_meta += 6.2
        desc_txt = cm["course_description"]
        pdf.set_font(fn, "", 7.6)
        desc_lines = pdf.multi_cell(val_full_w - 2.8, 3.6, desc_txt, dry_run=True, output="LINES")
        desc_h = max(12.0, len(desc_lines) * 3.6 + 2.6)

        pdf.set_xy(x0, y_meta)
        pdf.set_font(fn, "B", 8.2)
        pdf.cell(c1, desc_h, " Course Description", border=1, align="L")
        pdf.rect(x0 + c1, y_meta, val_full_w, desc_h)
        pdf.set_xy(x0 + c1 + 1.4, y_meta + 1.3)
        pdf.set_font(fn, "", 7.6)
        pdf.multi_cell(val_full_w - 2.8, 3.6, desc_txt, border=0, align="L")

        # Semester | Academic Year
        y_meta += desc_h
        pdf.set_xy(x0, y_meta)
        pdf.set_font(fn, "B", 8.2)
        pdf.cell(c1, 6.2, " Semester", border=1, align="L")
        pdf.set_font(fn, "", 8.2)
        pdf.cell(c2, 6.2, f" {cm['semester']}", border=1, align="L")
        pdf.set_font(fn, "B", 8.2)
        pdf.cell(c3, 6.2, " Academic Year", border=1, align="L")
        pdf.set_font(fn, "", 8.2)
        pdf.cell(c4, 6.2, f" {cm['academic_year']}", border=1, align="L")

        # 3. Comments and Suggestions Box (auto-expands if long; zero clipping)
        y_comments = y_meta + 9.0
        rf = tos.get("review_form") or {}
        comments_str = _clean_text(rf.get("comments_suggestions") or "", has_ttf)

        pdf.set_font(fn, "", 8.2)
        c_lines = pdf.multi_cell(table_w - 6.0, 4.3, comments_str, dry_run=True, output="LINES") if comments_str else []
        comments_h = max(56.0, len(c_lines) * 4.3 + 8.0)

        if y_comments + 6.5 + comments_h > y_max - 48.0 and comments_h > 95.0:
            # Cap box nicely or break cleanly if comments are unusually long
            pdf.add_page()
            y_comments = 14.0

        pdf.set_xy(x0, y_comments)
        pdf.set_font(fn, "B", 8.5)
        pdf.cell(table_w, 6.5, " Comments and Suggestions:", border=1, align="L")

        y_comments_box = y_comments + 6.5
        pdf.rect(x0, y_comments_box, table_w, comments_h)
        if comments_str:
            pdf.set_xy(x0 + 3.0, y_comments_box + 3.0)
            pdf.set_font(fn, "", 8.2)
            pdf.multi_cell(table_w - 6.0, 4.3, comments_str, border=0, align="L")

        # 4. Recommendations Checkboxes
        y_recom = y_comments_box + comments_h + 5.0
        if y_recom + 20.0 > y_max:
            pdf.add_page()
            y_recom = 16.0

        pdf.set_xy(x0, y_recom)
        pdf.set_font(fn, "B", 8.5)
        pdf.cell(table_w, 5.0, "Recommendations:", border=0, align="L")

        y_recom += 5.8
        rec_val = str(rf.get("recommendation") or "approved_without_revision").lower()
        is_revise = "revise" in rec_val
        is_app_norev = (not is_revise) and ("approved" in rec_val or "without" in rec_val)

        pdf.draw_checkbox(x0 + 4.0, y_recom + 0.6, checked=is_app_norev, size=3.4)
        pdf.set_xy(x0 + 9.2, y_recom)
        pdf.set_font(fn, "", 8.4)
        pdf.cell(table_w - 9.2, 4.6, "Approved without revision", border=0, align="L")

        y_recom += 6.0
        pdf.draw_checkbox(x0 + 4.0, y_recom + 0.6, checked=is_revise, size=3.4)
        pdf.set_xy(x0 + 9.2, y_recom)
        pdf.cell(table_w - 9.2, 4.6, "Revise as recommended before submitting to the Office of the Dean", border=0, align="L")

        # 5. Signatories Block (3 Columns matching official DOCX: Reviewed by | Conforme | Approved by)
        y_sig = y_recom + 11.0
        sig_block_h = 44.0
        if y_sig + sig_block_h > y_max:
            pdf.add_page()
            y_sig = 20.0

        sig_w = table_w / 3.0  # 63.5 mm each
        sigs = tos.get("signatures") or {}
        comm_sigs = sigs.get("committee_members") or []
        comm_roster = tos.get("committee_members") or []
        fac_sig = sigs.get("faculty") or {}
        dean_sig = sigs.get("dean") or {}

        # Merge signed committee members with roster names (up to 3 slots matching DOCX)
        comm_slots: List[Dict[str, Any]] = []
        seen_names = set()
        for cs in comm_sigs:
            nm = (cs.get("name") or "").strip()
            if nm:
                seen_names.add(nm.upper())
            comm_slots.append({"name": nm, "signature_data": cs.get("signature_data")})
        for rm in comm_roster:
            nm = (rm.get("name") or "").strip()
            if nm and nm.upper() not in seen_names and len(comm_slots) < 3:
                seen_names.add(nm.upper())
                comm_slots.append({"name": nm, "signature_data": None})
        while len(comm_slots) < 3:
            comm_slots.append({"name": "", "signature_data": None})

        # Column 1: Reviewed by (Course Review Committee — 3 stacked signature lines per DOCX)
        pdf.set_xy(x0, y_sig)
        pdf.set_font(fn, "", 8.4)
        pdf.cell(sig_w, 4.5, "Reviewed by:", align="L")

        cy_slot = y_sig + 5.0
        for slot in comm_slots[:3]:
            c_tmp = _save_data_url_image(slot.get("signature_data") or "")
            if c_tmp:
                if str(slot.get("signature_data") or "").startswith("data:image"):
                    temp_files.append(c_tmp)
                try:
                    pdf.image(c_tmp, x=x0 + 6.0, y=cy_slot - 0.5, w=26.0, h=6.5)
                except Exception:
                    pass
            pdf.set_draw_color(0, 0, 0)
            pdf.set_line_width(0.22)
            pdf.line(x0, cy_slot + 6.0, x0 + sig_w - 7.0, cy_slot + 6.0)
            pdf.set_xy(x0, cy_slot + 6.4)
            pdf.set_font(fn, "B", 7.4)
            pdf.cell(sig_w - 4.0, 3.6, _clean_text((slot.get("name") or "").upper(), has_ttf), align="L")
            cy_slot += 10.6

        pdf.set_xy(x0, cy_slot + 0.5)
        pdf.set_font(fn, "", 8.0)
        pdf.cell(sig_w, 4.0, "Course Review Committee", align="L")

        # Column 2: Conforme (Faculty)
        x_fac = x0 + sig_w
        pdf.set_xy(x_fac, y_sig)
        pdf.set_font(fn, "", 8.4)
        pdf.cell(sig_w, 4.5, "Conforme:", align="L")

        fac_tmp = _save_data_url_image(fac_sig.get("signature_data") or "")
        if fac_tmp:
            if str(fac_sig.get("signature_data") or "").startswith("data:image"):
                temp_files.append(fac_tmp)
            try:
                pdf.image(fac_tmp, x=x_fac + 6.0, y=y_sig + 5.0, w=32.0, h=12.0)
            except Exception:
                pass

        pdf.set_draw_color(0, 0, 0)
        pdf.set_line_width(0.22)
        pdf.line(x_fac, y_sig + 17.8, x_fac + sig_w - 7.0, y_sig + 17.8)
        pdf.set_xy(x_fac, y_sig + 18.6)
        pdf.set_font(fn, "B", 8.2)
        fac_display = _clean_text(str(fac_sig.get("name") or cm["faculty_name"]).upper(), has_ttf)
        pdf.cell(sig_w - 4.0, 4.2, fac_display, align="L")
        pdf.set_xy(x_fac, y_sig + 23.0)
        pdf.set_font(fn, "", 8.0)
        pdf.cell(sig_w, 4.0, "Faculty", align="L")

        # Column 3: Approved by (Dean)
        x_dean = x0 + sig_w * 2.0
        pdf.set_xy(x_dean, y_sig)
        pdf.set_font(fn, "", 8.4)
        pdf.cell(sig_w, 4.5, "Approved by:", align="L")

        dean_tmp = _save_data_url_image(dean_sig.get("signature_data") or "")
        if dean_tmp:
            if str(dean_sig.get("signature_data") or "").startswith("data:image"):
                temp_files.append(dean_tmp)
            try:
                pdf.image(dean_tmp, x=x_dean + 6.0, y=y_sig + 5.0, w=32.0, h=12.0)
            except Exception:
                pass

        pdf.set_draw_color(0, 0, 0)
        pdf.set_line_width(0.22)
        pdf.line(x_dean, y_sig + 17.8, x_dean + sig_w - 7.0, y_sig + 17.8)
        pdf.set_xy(x_dean, y_sig + 18.6)
        pdf.set_font(fn, "B", 8.2)
        dean_display = _clean_text(str(dean_sig.get("name") or cm["dean_name"]).upper(), has_ttf)
        pdf.cell(sig_w - 4.0, 4.2, dean_display, align="L")
        pdf.set_xy(x_dean, y_sig + 23.0)
        pdf.set_font(fn, "", 8.0)
        pdf.cell(sig_w, 4.0, "Dean", align="L")

        return bytes(pdf.output())
    finally:
        for tf in temp_files:
            try:
                if os.path.exists(tf):
                    os.remove(tf)
            except Exception:
                pass
