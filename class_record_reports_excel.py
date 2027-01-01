"""
USeP College of Engineering — Class Record Companion Report Worksheet Builders.

Appends two clean, white-paper, print-ready, OOXML-safe worksheets to an exported
Class Record Excel (.xlsx) workbook:
  - Sheet 3: 'CDIO & IGA Report'  via `append_cdio_iga_worksheet(...)`
  - Sheet 4: 'CQI Plan'           via `append_cqi_plan_worksheet(...)`

Strictly read-only: never mutates caller `doc` / `blueprint` objects and never
writes to SQLite / Firestore.
"""

import base64
import copy
import datetime
import io
import json
import math
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import openpyxl
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

try:
    from PIL import Image as PILImage
    _HAS_PIL = True
except Exception:
    PILImage = None  # type: ignore
    _HAS_PIL = False


# ==============================================================================
# CONSTANTS & USeP CoE INSTITUTIONAL PALETTE
# ==============================================================================

_ILLEGAL_XML_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_INVALID_SHEET_CHARS_RE = re.compile(r"[:\\/?*\[\]\x00-\x1f]")
_FORMULA_PREFIX_CHARS = ("=", "+", "-", "@")

_FONT_FAMILY = "Calibri"

# Brand & Neutral Fills
FILL_WHITE = PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid")
FILL_MAROON = PatternFill(start_color="7F1D1D", end_color="7F1D1D", fill_type="solid")
FILL_SLATE = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
FILL_TBL_HDR = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
FILL_META_BG = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
FILL_ALT_ROW = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")

# Status Tints
FILL_MET = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
FILL_NOT_MET = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
FILL_WARN = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
FILL_NEUTRAL = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")

# Text Colors
COLOR_DARK = "0F172A"
COLOR_MUTED = "475569"
COLOR_WHITE = "FFFFFF"
COLOR_MET = "166534"
COLOR_NOT_MET = "991B1B"
COLOR_WARN = "92400E"
COLOR_MAROON = "7F1D1D"

# Borders
_SIDE_THIN_GRID = Side(style="thin", color="CBD5E1")
_SIDE_THIN_BLK = Side(style="thin", color="000000")
_SIDE_MED_MAROON = Side(style="medium", color="7F1D1D")

BORDER_GRID = Border(
    left=_SIDE_THIN_GRID,
    right=_SIDE_THIN_GRID,
    top=_SIDE_THIN_GRID,
    bottom=_SIDE_THIN_GRID,
)
BORDER_BOX = Border(
    left=_SIDE_THIN_BLK,
    right=_SIDE_THIN_BLK,
    top=_SIDE_THIN_BLK,
    bottom=_SIDE_THIN_BLK,
)
BORDER_BOTTOM_BLK = Border(bottom=_SIDE_THIN_BLK)
BORDER_TOP_BLK = Border(top=_SIDE_THIN_BLK)
BORDER_BOTTOM_MAROON = Border(bottom=_SIDE_MED_MAROON)

# Common Fonts
FONT_INST_TITLE = Font(name=_FONT_FAMILY, size=12, bold=True, color=COLOR_WHITE)
FONT_INST_SUB = Font(name=_FONT_FAMILY, size=8.5, italic=False, color="FDE8E8")
FONT_DOC_TITLE = Font(name=_FONT_FAMILY, size=11, bold=True, color=COLOR_WHITE)
FONT_SECTION = Font(name=_FONT_FAMILY, size=10, bold=True, color=COLOR_WHITE)
FONT_TBL_HDR = Font(name=_FONT_FAMILY, size=9, bold=True, color=COLOR_DARK)
FONT_LABEL = Font(name=_FONT_FAMILY, size=9, bold=True, color=COLOR_DARK)
FONT_META_LBL = Font(name=_FONT_FAMILY, size=8.5, bold=True, color=COLOR_MUTED)
FONT_META_VAL = Font(name=_FONT_FAMILY, size=9, bold=True, color=COLOR_DARK)
FONT_BODY = Font(name=_FONT_FAMILY, size=9, bold=False, color=COLOR_DARK)
FONT_BODY_BOLD = Font(name=_FONT_FAMILY, size=9, bold=True, color=COLOR_DARK)
FONT_SMALL = Font(name=_FONT_FAMILY, size=8, bold=False, color=COLOR_MUTED)
FONT_KPI_VAL = Font(name=_FONT_FAMILY, size=12, bold=True, color=COLOR_MAROON)
FONT_KPI_LBL = Font(name=_FONT_FAMILY, size=8, bold=True, color=COLOR_MUTED)
FONT_MET = Font(name=_FONT_FAMILY, size=9, bold=True, color=COLOR_MET)
FONT_NOT_MET = Font(name=_FONT_FAMILY, size=9, bold=True, color=COLOR_NOT_MET)
FONT_WARN = Font(name=_FONT_FAMILY, size=9, bold=True, color=COLOR_WARN)
FONT_NEUTRAL = Font(name=_FONT_FAMILY, size=9, bold=False, color=COLOR_MUTED)

# Alignments
ALIGN_LEFT_TOP = Alignment(horizontal="left", vertical="top", wrap_text=True)
ALIGN_LEFT_MID = Alignment(horizontal="left", vertical="center", wrap_text=True)
ALIGN_CENTER_MID = Alignment(horizontal="center", vertical="center", wrap_text=True)
ALIGN_CENTER_TOP = Alignment(horizontal="center", vertical="top", wrap_text=True)
ALIGN_RIGHT_MID = Alignment(horizontal="right", vertical="center", wrap_text=True)

_CDIO_IGA_EMPTY_NOTICE = (
    "CDIO & IGA Report not yet generated / no mappings recorded for this course offering."
)
_CQI_EMPTY_NOTICE = (
    "CQI Plan not yet generated/saved for this course offering."
)


# ==============================================================================
# SHARED OOXML, SANITIZATION & LAYOUT HELPERS
# ==============================================================================

def _safe_excel_text(val: Any, escape_formula: bool = True) -> str:
    """
    Sanitizes untrusted/user/AI text for safe Excel XML serialization:
      - None -> ""
      - NaN / Inf floats -> ""
      - datetime (incl. tz-aware) / date -> clean ISO-style string
      - dict -> compact JSON string
      - list / tuple / set -> comma-separated sanitized string
      - strips illegal XML 1.0 control chars ([\\x00-\\x08\\x0b\\x0c\\x0e-\\x1f])
      - when escape_formula=True, prefixes leading =, +, -, @ with "'" to block
        formula injection or Excel repair prompts.
    NEVER call on genuine numeric cells or Excel formula strings.
    """
    if val is None:
        return ""
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, datetime.datetime):
        if val.tzinfo is not None:
            s = val.replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")
        else:
            s = val.strftime("%Y-%m-%d %H:%M:%S")
    elif isinstance(val, datetime.date):
        s = val.isoformat()
    elif isinstance(val, float):
        if not math.isfinite(val):
            return ""
        s = str(val)
    elif isinstance(val, int):
        s = str(val)
    elif isinstance(val, dict):
        try:
            s = json.dumps(val, ensure_ascii=False, default=str)
        except Exception:
            s = str(val)
    elif isinstance(val, (list, tuple, set)):
        parts = [
            _safe_excel_text(item, escape_formula=False).strip()
            for item in val
            if item is not None
        ]
        s = ", ".join(p for p in parts if p)
    else:
        s = str(val)

    s = _ILLEGAL_XML_RE.sub("", s)

    if escape_formula:
        stripped = s.lstrip()
        if stripped and stripped.startswith(_FORMULA_PREFIX_CHARS):
            s = "'" + s
    return s


def _safe_sheet_title(
    title: str,
    wb: Optional[openpyxl.Workbook] = None,
    fallback: str = "Report",
) -> str:
    """Strips forbidden Excel sheet title chars, truncates <= 31 chars, and deduplicates."""
    cleaned = _INVALID_SHEET_CHARS_RE.sub("", str(title or "")).strip().strip("'")
    if not cleaned:
        cleaned = fallback
    cleaned = cleaned[:31]
    if wb is None:
        return cleaned
    existing = set(wb.sheetnames)
    if cleaned not in existing:
        return cleaned
    for idx in range(2, 100):
        suffix = f" ({idx})"
        candidate = f"{cleaned[:31 - len(suffix)]}{suffix}"
        if candidate not in existing:
            return candidate
    return cleaned[:31]


def _estimate_wrapped_lines(text: str, col_width: float, font_size: float = 9.0) -> int:
    """
    Accurately estimates wrapped line count for a cell string given Excel column width
    (in approx. 11pt Calibri chars) and actual font size, respecting explicit newlines
    and unbroken long tokens (filenames/IDs/URLs).
    """
    if not text:
        return 1
    # Adjust effective chars per line relative to Calibri 11pt width metric
    scale = 11.0 / max(6.0, float(font_size))
    chars_per_line = max(6, int(float(col_width) * scale * 0.88))

    total_lines = 0
    for para in str(text).split("\n"):
        para_s = para.rstrip()
        if not para_s:
            total_lines += 1
            continue
        words = para_s.split()
        if not words:
            total_lines += 1
            continue
        cur_len = 0
        p_lines = 1
        for w in words:
            w_len = len(w)
            if cur_len == 0:
                if w_len > chars_per_line:
                    p_lines += (w_len - 1) // chars_per_line
                    cur_len = w_len % chars_per_line or chars_per_line
                else:
                    cur_len = w_len
            elif cur_len + 1 + w_len <= chars_per_line:
                cur_len += 1 + w_len
            else:
                p_lines += 1
                if w_len > chars_per_line:
                    p_lines += (w_len - 1) // chars_per_line
                    cur_len = w_len % chars_per_line or chars_per_line
                else:
                    cur_len = w_len
        total_lines += p_lines
    return max(1, total_lines)


def _estimate_row_height(
    texts_and_widths: Sequence[Tuple[Any, float]],
    font_size: float = 9.0,
    line_height: float = 13.0,
    min_height: float = 20.0,
    pad: float = 12.0,
) -> float:
    """Computes dynamic row height (pt) so wrapped multi-line content never clips."""
    max_lines = 1
    for txt, width in texts_and_widths:
        clean = _safe_excel_text(txt, escape_formula=False)
        lines = _estimate_wrapped_lines(clean, width, font_size=font_size)
        if lines > max_lines:
            max_lines = lines
    return max(float(min_height), round(max_lines * float(line_height) + float(pad), 1))


def _style_range(
    ws: Any,
    min_row: int,
    min_col: int,
    max_row: int,
    max_col: int,
    font: Optional[Font] = None,
    fill: Optional[PatternFill] = None,
    border: Optional[Border] = None,
    alignment: Optional[Alignment] = None,
    number_format: Optional[str] = None,
) -> None:
    """Applies style properties to every cell in a rectangular range."""
    for r in range(min_row, max_row + 1):
        for c in range(min_col, max_col + 1):
            cell = ws.cell(row=r, column=c)
            if font is not None:
                cell.font = font
            if fill is not None:
                cell.fill = fill
            if border is not None:
                cell.border = border
            if alignment is not None:
                cell.alignment = alignment
            if number_format is not None:
                cell.number_format = number_format


def _to_float_or_none(val: Any) -> Optional[float]:
    if val is None or isinstance(val, (bool, dict, list, tuple, set)):
        return None
    try:
        f = float(val)
    except (ValueError, TypeError):
        return None
    if not math.isfinite(f):
        return None
    return f


def _format_date_prefixed(raw_date: Any) -> str:
    s = _safe_excel_text(raw_date, escape_formula=False).strip()
    if not s:
        return "Date:"
    if s.lower().startswith("date:"):
        tail = s[5:].strip()
        return f"Date: {tail}" if tail else "Date:"
    return f"Date: {s}"


def _format_display_date(raw: Any) -> str:
    s = _safe_excel_text(raw, escape_formula=False).strip()
    if not s:
        return ""
    if len(s) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}", s):
        return s[:10]
    return s


# ==============================================================================
# LOGO & SIGNATURE IMAGE HELPERS (FRESH BytesIO PER SHEET)
# ==============================================================================

def _resize_logo_bytes(raw_bytes: bytes, max_height_px: int = 110) -> Tuple[bytes, int, int]:
    """
    Resizes logo image bytes via PIL to <= max_height_px maintaining aspect ratio.
    Returns (png_or_original_bytes, width_px, height_px). Always lightweight & safe.
    """
    if not raw_bytes:
        return b"", 0, 0
    if not _HAS_PIL or PILImage is None:
        return raw_bytes, max_height_px, max_height_px
    try:
        with PILImage.open(io.BytesIO(raw_bytes)) as im:
            im.load()
            w, h = im.size
            if w <= 0 or h <= 0:
                return raw_bytes, max_height_px, max_height_px
            if h > max_height_px:
                new_h = max_height_px
                new_w = max(1, int(round(w * (new_h / float(h)))))
                resample = getattr(getattr(PILImage, "Resampling", PILImage), "LANCZOS", PILImage.BICUBIC)
                im = im.resize((new_w, new_h), resample)
            else:
                new_w, new_h = w, h
            if im.mode not in ("RGB", "RGBA"):
                im = im.convert("RGBA" if "A" in im.mode or "transparency" in im.info else "RGB")
            buf = io.BytesIO()
            im.save(buf, format="PNG", optimize=True)
            return buf.getvalue(), new_w, new_h
    except Exception:
        return raw_bytes, max_height_px, max_height_px


def _resolve_institutional_logos(
    logos: Optional[Sequence[Any]] = None,
) -> List[Tuple[bytes, int, int]]:
    """
    Resolves [left_usep_logo, right_coe_logo] as resized (bytes, w, h) tuples.
    Prefers caller-supplied `logos` (`List[Tuple[bytes, int, int]]`), falling back
    to static institutional logo files if missing/invalid.
    """
    resolved: List[Tuple[bytes, int, int]] = []
    if logos:
        for entry in list(logos)[:2]:
            raw: Optional[bytes] = None
            if isinstance(entry, (tuple, list)) and len(entry) >= 1 and isinstance(entry[0], (bytes, bytearray)):
                raw = bytes(entry[0])
            elif isinstance(entry, (bytes, bytearray)):
                raw = bytes(entry)
            if raw:
                img_bytes, w, h = _resize_logo_bytes(raw, max_height_px=110)
                if img_bytes:
                    resolved.append((img_bytes, w, h))

    base_static = Path(__file__).resolve().parent / "static"
    fallback_candidates = [
        [base_static / "image1.jpg", base_static / "cr_usep_logo.png"],
        [base_static / "COE logo.png", base_static / "coe_logo.png", base_static / "cr_coe_logo.png"],
    ]
    for slot_idx in range(len(resolved), 2):
        for cand in fallback_candidates[slot_idx]:
            try:
                if cand.is_file():
                    raw = cand.read_bytes()
                    img_bytes, w, h = _resize_logo_bytes(raw, max_height_px=110)
                    if img_bytes:
                        resolved.append((img_bytes, w, h))
                        break
            except Exception:
                continue
    return resolved


def _attach_header_logos(
    ws: Any,
    logos: Optional[Sequence[Any]],
    last_col_idx: int,
    display_height_px: int = 68,
) -> None:
    """Attaches left USeP seal and right CoE logo via fresh io.BytesIO streams."""
    items = _resolve_institutional_logos(logos)
    if len(items) >= 1:
        raw0, w0, h0 = items[0]
        try:
            xl0 = XLImage(io.BytesIO(raw0))
            scale0 = display_height_px / float(h0 or display_height_px)
            xl0.height = display_height_px
            xl0.width = max(24, int(round((w0 or display_height_px) * scale0)))
            ws.add_image(xl0, "A1")
        except Exception:
            pass
    if len(items) >= 2:
        raw1, w1, h1 = items[1]
        try:
            xl1 = XLImage(io.BytesIO(raw1))
            scale1 = display_height_px / float(h1 or display_height_px)
            xl1.height = display_height_px
            xl1.width = max(24, int(round((w1 or display_height_px) * scale1)))
            anchor_col = get_column_letter(max(2, last_col_idx))
            ws.add_image(xl1, f"{anchor_col}1")
        except Exception:
            pass


def _embed_signature_image(ws: Any, sig_data: Any, anchor_cell: str) -> bool:
    """Embeds a base64 data URI or local image path via fresh BytesIO; returns True on success."""
    if not sig_data or not isinstance(sig_data, str):
        return False
    s = sig_data.strip()
    if not s:
        return False
    raw_bytes = b""
    try:
        if s.startswith("data:image") and "," in s:
            _, b64_part = s.split(",", 1)
            raw_bytes = base64.b64decode(b64_part)
        elif os.path.isfile(s):
            raw_bytes = Path(s).read_bytes()
        else:
            return False
        if not raw_bytes:
            return False
        img_bytes, w, h = _resize_logo_bytes(raw_bytes, max_height_px=42)
        if not img_bytes:
            return False
        xl_sig = XLImage(io.BytesIO(img_bytes))
        target_h = 28
        scale = target_h / float(h or target_h)
        xl_sig.height = target_h
        xl_sig.width = min(130, max(40, int(round((w or 95) * scale))))
        ws.add_image(xl_sig, anchor_cell)
        return True
    except Exception:
        return False


# ==============================================================================
# METADATA, BLUEPRINT & SIGNATORY EXTRACTION HELPERS
# ==============================================================================

def _blueprint_to_dict(blueprint: Any) -> Dict[str, Any]:
    """Safely produces an isolated dict copy from a SyllabusBlueprint or raw dict."""
    if blueprint is None:
        return {}
    if isinstance(blueprint, dict):
        return copy.deepcopy(blueprint)
    to_dict_fn = getattr(blueprint, "to_dict", None)
    if callable(to_dict_fn):
        try:
            d = to_dict_fn()
            if isinstance(d, dict):
                return copy.deepcopy(d)
        except Exception:
            pass
    return {}


def _extract_meta(bp_dict: Dict[str, Any], doc_dict: Dict[str, Any], *keys: str, default: str = "") -> str:
    """Reads first non-empty metadata field from blueprint.metadata, doc.blueprint.metadata, or doc."""
    sources = [
        bp_dict.get("metadata") if isinstance(bp_dict.get("metadata"), dict) else {},
        (doc_dict.get("blueprint") or {}).get("metadata")
        if isinstance(doc_dict.get("blueprint"), dict)
        and isinstance((doc_dict.get("blueprint") or {}).get("metadata"), dict)
        else {},
        doc_dict.get("meta") if isinstance(doc_dict.get("meta"), dict) else {},
        doc_dict,
    ]
    for src in sources:
        for k in keys:
            val = src.get(k)
            if val is not None and str(val).strip():
                return str(val).strip()
    return default


def _extract_course_header_info(bp_dict: Dict[str, Any], doc_dict: Dict[str, Any]) -> Dict[str, str]:
    course_code = _extract_meta(bp_dict, doc_dict, "course_code", "code")
    course_title = _extract_meta(bp_dict, doc_dict, "course_title", "title")
    section = _extract_meta(bp_dict, doc_dict, "section")
    semester = _extract_meta(bp_dict, doc_dict, "semester")
    ay = _extract_meta(bp_dict, doc_dict, "academic_year", "ay")
    semester_ay = _extract_meta(bp_dict, doc_dict, "semester_ay")
    if not semester_ay:
        parts = [p for p in (semester, f"AY {ay}" if ay and not ay.upper().startswith("AY") else ay) if p]
        semester_ay = ", ".join(parts)
    program = _extract_meta(bp_dict, doc_dict, "program_code", "program")
    faculty_name = _extract_meta(bp_dict, doc_dict, "faculty_name", "instructor")
    course_label = " - ".join(p for p in (course_code, course_title) if p) or "N/A"
    return {
        "course_code": course_code,
        "course_title": course_title,
        "course_label": course_label,
        "section": section or "N/A",
        "semester_ay": semester_ay or "N/A",
        "program": program or "N/A",
        "faculty_name": faculty_name or "N/A",
    }


def _resolve_signatory_info(
    blueprint: Any,
    doc_dict: Dict[str, Any],
    superior_sig: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Read-only resolution of the 2-box hierarchical signatory dict."""
    if isinstance(superior_sig, dict) and superior_sig:
        return dict(superior_sig)
    try:
        import excel_generator
        res = excel_generator.resolve_class_record_superior_signatory(blueprint, doc=doc_dict)
        if isinstance(res, dict):
            return res
    except Exception:
        pass
    bp_dict = _blueprint_to_dict(blueprint)
    return {
        "faculty_name": _extract_meta(bp_dict, doc_dict, "faculty_name", "instructor"),
        "faculty_role": "Faculty",
        "faculty_date_str": "",
        "faculty_sig_data": "",
        "name": _extract_meta(bp_dict, doc_dict, "program_head", "program_head_name"),
        "title": "Program Head",
        "is_approved": False,
        "date_str": "",
        "sig_data": "",
    }


def _write_institutional_header(
    ws: Any,
    last_col_idx: int,
    report_title: str,
    header_info: Dict[str, str],
    logos: Optional[Sequence[Any]],
) -> int:
    """
    Writes a consistent 7-row institutional header & metadata strip (rows 1..7)
    matching `ws.print_title_rows = "1:7"`. Returns next free row index (8).
    """
    last_col = max(4, last_col_idx)

    # Rows 1-3: Maroon institutional banner with logos on left (A) and right (last col)
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=last_col)
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=last_col)
    ws.merge_cells(start_row=3, start_column=1, end_row=3, end_column=last_col)

    ws.cell(row=1, column=1, value="UNIVERSITY OF SOUTHEASTERN PHILIPPINES")
    ws.cell(row=2, column=1, value="College of Engineering  |  Tagum-Mabini / Obrero Campus, Davao City, Philippines")
    ws.cell(row=3, column=1, value="Office of the Dean  •  Outcome-Based Education (OBE) Quality Assurance System")

    _style_range(ws, 1, 1, 1, last_col, font=FONT_INST_TITLE, fill=FILL_MAROON, alignment=ALIGN_CENTER_MID)
    _style_range(ws, 2, 1, 2, last_col, font=FONT_INST_SUB, fill=FILL_MAROON, alignment=ALIGN_CENTER_MID)
    _style_range(ws, 3, 1, 3, last_col, font=FONT_INST_SUB, fill=FILL_MAROON, alignment=ALIGN_CENTER_MID)
    ws.row_dimensions[1].height = 24.0
    ws.row_dimensions[2].height = 15.0
    ws.row_dimensions[3].height = 15.0

    _attach_header_logos(ws, logos, last_col_idx=last_col, display_height_px=64)

    # Row 4: Document Title Strip (Slate)
    ws.merge_cells(start_row=4, start_column=1, end_row=4, end_column=last_col)
    ws.cell(row=4, column=1, value=_safe_excel_text(report_title, escape_formula=False))
    _style_range(
        ws, 4, 1, 4, last_col,
        font=FONT_DOC_TITLE, fill=FILL_SLATE, border=BORDER_BOTTOM_MAROON, alignment=ALIGN_CENTER_MID,
    )
    ws.row_dimensions[4].height = 22.0

    # Rows 5-6: Course / Term / Instructor Metadata Strip
    mid_split = max(3, (last_col + 1) // 2)
    right_lbl_col = mid_split + 1

    # Row 5: Course (left) | Program & Section (right)
    ws.merge_cells(start_row=5, start_column=2, end_row=5, end_column=mid_split)
    ws.cell(row=5, column=1, value="Course:")
    ws.cell(row=5, column=2, value=_safe_excel_text(header_info["course_label"]))
    _style_range(ws, 5, 1, 5, 1, font=FONT_META_LBL, fill=FILL_META_BG, border=BORDER_GRID, alignment=ALIGN_RIGHT_MID)
    _style_range(ws, 5, 2, 5, mid_split, font=FONT_META_VAL, fill=FILL_WHITE, border=BORDER_GRID, alignment=ALIGN_LEFT_MID)

    if right_lbl_col <= last_col:
        ws.cell(row=5, column=right_lbl_col, value="Program / Sec:")
        _style_range(
            ws, 5, right_lbl_col, 5, right_lbl_col,
            font=FONT_META_LBL, fill=FILL_META_BG, border=BORDER_GRID, alignment=ALIGN_RIGHT_MID,
        )
        prog_sec_val = f"{header_info['program']}  |  {header_info['section']}"
        if right_lbl_col + 1 <= last_col:
            ws.merge_cells(start_row=5, start_column=right_lbl_col + 1, end_row=5, end_column=last_col)
            ws.cell(row=5, column=right_lbl_col + 1, value=_safe_excel_text(prog_sec_val))
            _style_range(
                ws, 5, right_lbl_col + 1, 5, last_col,
                font=FONT_META_VAL, fill=FILL_WHITE, border=BORDER_GRID, alignment=ALIGN_LEFT_MID,
            )

    # Row 6: Term / AY (left) | Instructor (right)
    ws.cell(row=6, column=1, value="Term / AY:")
    ws.merge_cells(start_row=6, start_column=2, end_row=6, end_column=mid_split)
    ws.cell(row=6, column=2, value=_safe_excel_text(header_info["semester_ay"]))
    _style_range(ws, 6, 1, 6, 1, font=FONT_META_LBL, fill=FILL_META_BG, border=BORDER_GRID, alignment=ALIGN_RIGHT_MID)
    _style_range(ws, 6, 2, 6, mid_split, font=FONT_META_VAL, fill=FILL_WHITE, border=BORDER_GRID, alignment=ALIGN_LEFT_MID)

    if right_lbl_col <= last_col:
        ws.cell(row=6, column=right_lbl_col, value="Instructor:")
        _style_range(
            ws, 6, right_lbl_col, 6, right_lbl_col,
            font=FONT_META_LBL, fill=FILL_META_BG, border=BORDER_GRID, alignment=ALIGN_RIGHT_MID,
        )
        if right_lbl_col + 1 <= last_col:
            ws.merge_cells(start_row=6, start_column=right_lbl_col + 1, end_row=6, end_column=last_col)
            ws.cell(row=6, column=right_lbl_col + 1, value=_safe_excel_text(header_info["faculty_name"]))
            _style_range(
                ws, 6, right_lbl_col + 1, 6, last_col,
                font=FONT_META_VAL, fill=FILL_WHITE, border=BORDER_GRID, alignment=ALIGN_LEFT_MID,
            )

    ws.row_dimensions[5].height = 24.0
    ws.row_dimensions[6].height = 22.0

    # Row 7: Clean breathing spacer (still inside print_title_rows 1:7)
    ws.row_dimensions[7].height = 8.0
    return 8


def _write_signatory_block(
    ws: Any,
    start_row: int,
    last_col_idx: int,
    sig_info: Dict[str, Any],
) -> int:
    """
    Appends a clean 2-box hierarchical signatory block with zero overlapping merges.
    - Left box:  Prepared by -> faculty_name, faculty_role, Date (optional e-sig)
    - Right box: Reviewed and Noted by -> name, title, Date & e-sig ONLY when approved
    Physically omits all other officer titles/rows.
    Returns final row index used.
    """
    r = start_row + 1  # Spacer row
    ws.row_dimensions[start_row].height = 14.0

    # Partition columns cleanly into Left Box | 1-col gap | Right Box
    gap_col = (last_col_idx // 2) + 1
    left_end = gap_col - 1
    right_start = gap_col + 1
    right_end = last_col_idx

    # Section divider label
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=last_col_idx)
    ws.cell(row=r, column=1, value="SIGNATORIES & VERIFICATION")
    _style_range(ws, r, 1, r, last_col_idx, font=FONT_SECTION, fill=FILL_SLATE, alignment=ALIGN_LEFT_MID)
    ws.row_dimensions[r].height = 19.0
    r += 1

    # Labels row
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=left_end)
    ws.cell(row=r, column=1, value="Prepared by:")
    _style_range(ws, r, 1, r, left_end, font=FONT_LABEL, fill=FILL_META_BG, border=BORDER_GRID, alignment=ALIGN_LEFT_MID)

    ws.merge_cells(start_row=r, start_column=right_start, end_row=r, end_column=right_end)
    ws.cell(row=r, column=right_start, value="Reviewed and Noted by:")
    _style_range(
        ws, r, right_start, r, right_end,
        font=FONT_LABEL, fill=FILL_META_BG, border=BORDER_GRID, alignment=ALIGN_LEFT_MID,
    )
    ws.row_dimensions[r].height = 18.0
    r += 1

    # Signature image space row
    sig_row = r
    ws.merge_cells(start_row=sig_row, start_column=1, end_row=sig_row, end_column=left_end)
    ws.merge_cells(start_row=sig_row, start_column=right_start, end_row=sig_row, end_column=right_end)
    _style_range(ws, sig_row, 1, sig_row, left_end, fill=FILL_WHITE, border=Border(left=_SIDE_THIN_GRID, right=_SIDE_THIN_GRID))
    _style_range(
        ws, sig_row, right_start, sig_row, right_end,
        fill=FILL_WHITE, border=Border(left=_SIDE_THIN_GRID, right=_SIDE_THIN_GRID),
    )
    ws.row_dimensions[sig_row].height = 34.0

    # Strict approval gating for superior e-signature & date
    fac_name = _safe_excel_text(sig_info.get("faculty_name") or "")
    fac_role = _safe_excel_text(sig_info.get("faculty_role") or "Faculty")
    fac_date = _format_date_prefixed(sig_info.get("faculty_date_str") or "")
    fac_sig_data = sig_info.get("faculty_sig_data") or ""

    sup_approved = bool(sig_info.get("is_approved"))
    sup_name = _safe_excel_text(sig_info.get("name") or "")
    sup_title = _safe_excel_text(sig_info.get("title") or "Program Head")
    sup_date = _format_date_prefixed(sig_info.get("date_str") or "") if sup_approved else "Date:"
    sup_sig_data = (sig_info.get("sig_data") or "") if sup_approved else ""

    if fac_sig_data:
        anchor_left = f"{get_column_letter(max(1, (1 + left_end) // 2))}{sig_row}"
        _embed_signature_image(ws, fac_sig_data, anchor_left)
    if sup_approved and sup_sig_data:
        anchor_right = f"{get_column_letter(max(right_start, (right_start + right_end) // 2))}{sig_row}"
        _embed_signature_image(ws, sup_sig_data, anchor_right)

    r += 1

    # Printed Name row (underlined)
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=left_end)
    ws.cell(row=r, column=1, value=fac_name.upper() if fac_name else "")
    _style_range(
        ws, r, 1, r, left_end,
        font=FONT_BODY_BOLD, fill=FILL_WHITE,
        border=Border(left=_SIDE_THIN_GRID, right=_SIDE_THIN_GRID, bottom=_SIDE_THIN_BLK),
        alignment=ALIGN_CENTER_MID,
    )

    ws.merge_cells(start_row=r, start_column=right_start, end_row=r, end_column=right_end)
    ws.cell(row=r, column=right_start, value=sup_name.upper() if sup_name else "")
    _style_range(
        ws, r, right_start, r, right_end,
        font=FONT_BODY_BOLD, fill=FILL_WHITE,
        border=Border(left=_SIDE_THIN_GRID, right=_SIDE_THIN_GRID, bottom=_SIDE_THIN_BLK),
        alignment=ALIGN_CENTER_MID,
    )
    ws.row_dimensions[r].height = 20.0
    r += 1

    # Role / Title row
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=left_end)
    ws.cell(row=r, column=1, value=fac_role)
    _style_range(
        ws, r, 1, r, left_end,
        font=FONT_SMALL, fill=FILL_WHITE,
        border=Border(left=_SIDE_THIN_GRID, right=_SIDE_THIN_GRID),
        alignment=ALIGN_CENTER_MID,
    )

    ws.merge_cells(start_row=r, start_column=right_start, end_row=r, end_column=right_end)
    ws.cell(row=r, column=right_start, value=sup_title)
    _style_range(
        ws, r, right_start, r, right_end,
        font=FONT_SMALL, fill=FILL_WHITE,
        border=Border(left=_SIDE_THIN_GRID, right=_SIDE_THIN_GRID),
        alignment=ALIGN_CENTER_MID,
    )
    ws.row_dimensions[r].height = 16.0
    r += 1

    # Date row
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=left_end)
    ws.cell(row=r, column=1, value=fac_date)
    _style_range(
        ws, r, 1, r, left_end,
        font=FONT_SMALL, fill=FILL_META_BG,
        border=Border(left=_SIDE_THIN_GRID, right=_SIDE_THIN_GRID, bottom=_SIDE_THIN_GRID),
        alignment=ALIGN_CENTER_MID,
    )

    ws.merge_cells(start_row=r, start_column=right_start, end_row=r, end_column=right_end)
    ws.cell(row=r, column=right_start, value=sup_date)
    _style_range(
        ws, r, right_start, r, right_end,
        font=FONT_SMALL, fill=FILL_META_BG,
        border=Border(left=_SIDE_THIN_GRID, right=_SIDE_THIN_GRID, bottom=_SIDE_THIN_GRID),
        alignment=ALIGN_CENTER_MID,
    )
    ws.row_dimensions[r].height = 17.0
    return r


def _apply_print_and_view_setup(ws: Any, last_col_idx: int, final_row: int) -> None:
    """Applies independent Landscape A4 fit-to-1-page-wide print & view settings."""
    last_col_let = get_column_letter(last_col_idx)
    ws.views.sheetView[0].tabSelected = False
    ws.views.sheetView[0].showGridLines = True
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.paperSize = 9  # A4
    ws.page_setup.horizontalDpi = None
    ws.page_setup.verticalDpi = None
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.print_title_rows = "1:7"
    ws.print_area = f"A1:{last_col_let}{max(1, final_row)}"
    ws.page_margins.left = 0.35
    ws.page_margins.right = 0.35
    ws.page_margins.top = 0.45
    ws.page_margins.bottom = 0.45
    ws.page_margins.header = 0.25
    ws.page_margins.footer = 0.25


def _write_fallback_notice(ws: Any, row_idx: int, last_col_idx: int, message: str) -> int:
    """Renders a crisp amber fallback notice banner spanning A..last_col."""
    ws.merge_cells(start_row=row_idx, start_column=1, end_row=row_idx, end_column=last_col_idx)
    ws.cell(row=row_idx, column=1, value=_safe_excel_text(message, escape_formula=False))
    _style_range(
        ws, row_idx, 1, row_idx, last_col_idx,
        font=FONT_WARN, fill=FILL_WARN, border=BORDER_BOX, alignment=ALIGN_CENTER_MID,
    )
    ws.row_dimensions[row_idx].height = 36.0
    return row_idx + 1


# ==============================================================================
# SHEET 3: CDIO & IGA QUANTIFICATION REPORT
# ==============================================================================

_CDIO_IGA_COL_WIDTHS: List[float] = [
    11.0,  # A: Code
    28.0,  # B: Title & Description / Skills
    13.0,  # C: Aligned CLOs
    9.0,   # D: I/E/D or I/T/U
    28.0,  # E: Contributing FA/SA & Evidence Files
    11.0,  # F: Evaluated (N)
    10.0,  # G: Met (N)
    11.0,  # H: Actual (%)
    11.0,  # I: Target (%)
    11.0,  # J: Gap (%)
    22.0,  # K: Status & Remarks
]


def _build_clo_to_assessment_labels(blueprint: Any, bp_dict: Dict[str, Any]) -> Dict[str, List[str]]:
    """Maps normalized CLO ID -> deduplicated contributing FA/SA assessment item labels."""
    clo_map: Dict[str, List[str]] = {}
    cats = bp_dict.get("categories")
    if not isinstance(cats, list):
        cats = getattr(blueprint, "categories", None) or []

    for cat in cats:
        if isinstance(cat, dict):
            cat_code = str(cat.get("assessment_code") or cat.get("code") or cat.get("name") or "").strip()
            items = cat.get("items") or []
        else:
            cat_code = str(
                getattr(cat, "assessment_code", "") or getattr(cat, "code", "") or getattr(cat, "name", "") or ""
            ).strip()
            items = getattr(cat, "items", None) or []
        for it in items:
            if isinstance(it, dict):
                item_id = str(it.get("item_id") or it.get("id") or "").strip()
                item_name = str(it.get("name") or it.get("title") or "").strip()
                co_raw = str(it.get("co_id") or it.get("aligned_clos") or "").strip()
            else:
                item_id = str(getattr(it, "item_id", "") or "").strip()
                item_name = str(getattr(it, "name", "") or "").strip()
                co_raw = str(getattr(it, "co_id", "") or "").strip()
            if not co_raw:
                continue
            prefix = f"{cat_code}: " if cat_code else ""
            if item_id and item_name and item_id.lower() not in item_name.lower():
                lbl = f"{prefix}{item_id} ({item_name})"
            else:
                lbl = f"{prefix}{item_id or item_name}".strip()
            if not lbl:
                continue
            for tok in re.split(r"[,;/|]+", co_raw):
                clo_code = tok.split(":")[0].strip().upper()
                if not clo_code:
                    continue
                bucket = clo_map.setdefault(clo_code, [])
                if lbl not in bucket:
                    bucket.append(lbl)
    return clo_map


def _format_evidence_cell(
    aligned_clos: Sequence[str],
    clo_fa_sa_map: Dict[str, List[str]],
    evidence_files: Sequence[Any],
) -> str:
    """Combines contributing FA/SA assessment labels and uploaded evidence filenames."""
    fa_sa_labels: List[str] = []
    seen_lbl = set()
    for c in aligned_clos or []:
        c_up = str(c or "").strip().upper()
        for lbl in clo_fa_sa_map.get(c_up, []):
            if lbl not in seen_lbl:
                seen_lbl.add(lbl)
                fa_sa_labels.append(lbl)

    filenames: List[str] = []
    seen_fn = set()
    for ev in evidence_files or []:
        if isinstance(ev, dict):
            fn = str(ev.get("filename") or ev.get("file_name") or ev.get("title") or "").strip()
        else:
            fn = str(ev or "").strip()
        if fn and fn not in seen_fn:
            seen_fn.add(fn)
            filenames.append(fn)

    parts: List[str] = []
    if fa_sa_labels:
        parts.append("FA/SA: " + "; ".join(fa_sa_labels))
    if filenames:
        parts.append("Files: " + "; ".join(filenames))
    return "\n".join(parts) if parts else "None recorded"


def _status_style(status_str: str) -> Tuple[PatternFill, Font]:
    low = str(status_str or "").strip().lower()
    if low in ("met", "approved", "verified", "completed", "effective", "sustained", "improved"):
        return FILL_MET, FONT_MET
    if low in ("not met", "unmet", "returned", "overdue", "ineffective", "needs action"):
        return FILL_NOT_MET, FONT_NOT_MET
    if low in ("no data", "pending", "warning", "upcoming", "draft", "for review", "partially effective", "partial"):
        return FILL_WARN, FONT_WARN
    return FILL_NEUTRAL, FONT_NEUTRAL


def _write_cdio_iga_table(
    ws: Any,
    start_row: int,
    section_title: str,
    headers: Sequence[str],
    rows: Sequence[Dict[str, Any]],
    is_cdio: bool,
    clo_fa_sa_map: Dict[str, List[str]],
) -> int:
    """Writes either the IGA or CDIO 11-column quantification table."""
    last_col = len(_CDIO_IGA_COL_WIDTHS)
    r = start_row

    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=last_col)
    ws.cell(row=r, column=1, value=_safe_excel_text(section_title, escape_formula=False))
    _style_range(ws, r, 1, r, last_col, font=FONT_SECTION, fill=FILL_SLATE, alignment=ALIGN_LEFT_MID)
    ws.row_dimensions[r].height = 20.0
    r += 1

    # Table headers
    for col_idx, h_text in enumerate(headers, start=1):
        cell = ws.cell(row=r, column=col_idx, value=_safe_excel_text(h_text, escape_formula=False))
        cell.font = FONT_TBL_HDR
        cell.fill = FILL_TBL_HDR
        cell.border = BORDER_GRID
        cell.alignment = ALIGN_CENTER_MID
    ws.row_dimensions[r].height = 28.0
    r += 1

    if not rows:
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=last_col)
        ws.cell(row=r, column=1, value="No mapped outcomes recorded in this section.")
        _style_range(ws, r, 1, r, last_col, font=FONT_NEUTRAL, fill=FILL_ALT_ROW, border=BORDER_GRID, alignment=ALIGN_CENTER_MID)
        ws.row_dimensions[r].height = 22.0
        return r + 1

    for idx, item in enumerate(rows):
        row_fill = FILL_WHITE if idx % 2 == 0 else FILL_ALT_ROW
        code = _safe_excel_text(item.get("code") or "")
        if is_cdio:
            sec_title = _safe_excel_text(item.get("section_title") or "", escape_formula=False)
            ttl = _safe_excel_text(item.get("title") or "", escape_formula=False)
            skills_raw = item.get("skills") or []
            skills_txt = _safe_excel_text(skills_raw, escape_formula=False)
            desc_parts = [p for p in (f"[{sec_title}]" if sec_title else "", ttl) if p]
            desc_text = " ".join(desc_parts)
            if skills_txt:
                desc_text = f"{desc_text}\nSkills: {skills_txt}" if desc_text else f"Skills: {skills_txt}"
            desc_text = _safe_excel_text(desc_text, escape_formula=True)
            level_str = _safe_excel_text(item.get("itu_levels") or [], escape_formula=False)
        else:
            ttl = _safe_excel_text(item.get("title") or "", escape_formula=False)
            desc = _safe_excel_text(item.get("description") or "", escape_formula=False)
            desc_text = f"{ttl}\n{desc}".strip() if desc else ttl
            desc_text = _safe_excel_text(desc_text, escape_formula=True)
            level_str = _safe_excel_text(item.get("ied_levels") or [], escape_formula=False)

        aligned_clos = item.get("aligned_clos") or []
        clos_text = _safe_excel_text(aligned_clos) if aligned_clos else "-"
        ev_text = _safe_excel_text(
            _format_evidence_cell(aligned_clos, clo_fa_sa_map, item.get("evidence_files") or [])
        )

        n_eval_raw = _to_float_or_none(item.get("student_count"))
        n_eval = int(round(n_eval_raw)) if n_eval_raw is not None else 0
        n_met_raw = _to_float_or_none(item.get("students_met"))
        n_met = int(round(n_met_raw)) if n_met_raw is not None else 0

        act_pct = _to_float_or_none(item.get("attainment_rate_pct"))
        tgt_pct = _to_float_or_none(item.get("target_class_pass_pct"))
        status_raw = str(item.get("status") or ("Unmapped" if not aligned_clos else ("No Data" if n_eval == 0 else ""))).strip()
        missing_list = item.get("missing_assessments") or []
        remarks_parts = [status_raw]
        if missing_list:
            remarks_parts.append("Missing upload: " + ", ".join(_safe_excel_text(m, escape_formula=False) for m in missing_list[:3]))
        elif status_raw == "Met":
            remarks_parts.append("Target attained")
        elif status_raw == "Not Met":
            remarks_parts.append("Targeted for CQI")
        status_text = _safe_excel_text("\n".join(p for p in remarks_parts if p))

        # Write row values
        c1 = ws.cell(row=r, column=1, value=code)
        c2 = ws.cell(row=r, column=2, value=desc_text)
        c3 = ws.cell(row=r, column=3, value=clos_text)
        c4 = ws.cell(row=r, column=4, value=level_str or "-")
        c5 = ws.cell(row=r, column=5, value=ev_text)
        c6 = ws.cell(row=r, column=6, value=n_eval)
        c7 = ws.cell(row=r, column=7, value=n_met)

        if n_eval > 0 and act_pct is not None:
            c8 = ws.cell(row=r, column=8, value=round(act_pct / 100.0, 4))
            c8.number_format = "0.0%"
        else:
            c8 = ws.cell(row=r, column=8, value="-")

        if tgt_pct is not None:
            c9 = ws.cell(row=r, column=9, value=round(tgt_pct / 100.0, 4))
            c9.number_format = "0.0%"
        else:
            c9 = ws.cell(row=r, column=9, value="-")

        if n_eval > 0 and act_pct is not None and tgt_pct is not None:
            c10 = ws.cell(row=r, column=10, value=round((act_pct - tgt_pct) / 100.0, 4))
            c10.number_format = "+0.0%;-0.0%;0.0%"
        else:
            c10 = ws.cell(row=r, column=10, value="-")

        c11 = ws.cell(row=r, column=11, value=status_text)

        # Base styling
        for col_idx in range(1, last_col + 1):
            cell = ws.cell(row=r, column=col_idx)
            cell.fill = row_fill
            cell.border = BORDER_GRID
            cell.font = FONT_BODY

        c1.font = FONT_BODY_BOLD
        c1.alignment = ALIGN_CENTER_MID
        c2.alignment = ALIGN_LEFT_TOP
        c3.alignment = ALIGN_CENTER_MID
        c4.alignment = ALIGN_CENTER_MID
        c5.alignment = ALIGN_LEFT_TOP
        c6.alignment = ALIGN_CENTER_MID
        c6.number_format = "0"
        c7.alignment = ALIGN_CENTER_MID
        c7.number_format = "0"
        c8.alignment = ALIGN_CENTER_MID
        c9.alignment = ALIGN_CENTER_MID
        c10.alignment = ALIGN_CENTER_MID

        st_fill, st_font = _status_style(status_raw)
        c11.fill = st_fill
        c11.font = st_font
        c11.alignment = ALIGN_CENTER_MID

        ws.row_dimensions[r].height = _estimate_row_height(
            [
                (desc_text, _CDIO_IGA_COL_WIDTHS[1]),
                (clos_text, _CDIO_IGA_COL_WIDTHS[2]),
                (ev_text, _CDIO_IGA_COL_WIDTHS[4]),
                (status_text, _CDIO_IGA_COL_WIDTHS[10]),
            ],
            font_size=9.0,
            line_height=13.0,
            min_height=22.0,
            pad=12.0,
        )
        r += 1

    return r


def append_cdio_iga_worksheet(
    wb: openpyxl.Workbook,
    blueprint: Any,
    doc: Optional[Dict[str, Any]] = None,
    superior_sig: Optional[Dict[str, Any]] = None,
    logos: Optional[List[Tuple[bytes, int, int]]] = None,
    sheet_title: str = "CDIO & IGA Report",
):
    """
    Appends Sheet 3 ('CDIO & IGA Report') to `wb` as a read-only institutional report.
    Never mutates `doc` / `blueprint` or writes to DB/Firestore.
    """
    safe_title = _safe_sheet_title(sheet_title, wb=wb, fallback="CDIO & IGA Report")
    ws = wb.create_sheet(title=safe_title)
    last_col = len(_CDIO_IGA_COL_WIDTHS)

    for idx, width in enumerate(_CDIO_IGA_COL_WIDTHS, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width

    doc_dict = copy.deepcopy(doc) if isinstance(doc, dict) else {}
    bp_dict = _blueprint_to_dict(blueprint)
    header_info = _extract_course_header_info(bp_dict, doc_dict)
    sig_info = _resolve_signatory_info(blueprint, doc_dict, superior_sig)

    # Build ephemeral effective_doc without mutating caller's doc
    effective_doc = copy.deepcopy(doc_dict)
    if bp_dict:
        effective_doc["blueprint"] = bp_dict

    report: Optional[Dict[str, Any]] = None
    try:
        import cdio_iga_engine
        report = cdio_iga_engine.compute_course_cdio_iga_report(effective_doc)
    except Exception:
        report = None

    row = _write_institutional_header(
        ws,
        last_col_idx=last_col,
        report_title="CDIO & IGA QUANTIFICATION REPORT",
        header_info=header_info,
        logos=logos,
    )

    summary = (report or {}).get("summary") if isinstance((report or {}).get("summary"), dict) else {}
    ev_summary = (report or {}).get("evidence_summary") if isinstance((report or {}).get("evidence_summary"), dict) else {}
    iga_results = [r for r in ((report or {}).get("iga_results") or []) if isinstance(r, dict)]
    cdio_results = [r for r in ((report or {}).get("cdio_results") or []) if isinstance(r, dict)]

    iga_mapped = int(summary.get("iga_mapped_count") or sum(1 for r in iga_results if r.get("aligned_clos")))
    iga_met = int(summary.get("iga_met_count") or sum(1 for r in iga_results if r.get("status") == "Met"))
    iga_avg = _to_float_or_none(summary.get("iga_avg_attainment_pct"))
    cdio_mapped = int(summary.get("cdio_mapped_count") or sum(1 for r in cdio_results if r.get("aligned_clos")))
    cdio_met = int(summary.get("cdio_met_count") or sum(1 for r in cdio_results if r.get("status") == "Met"))
    cdio_avg = _to_float_or_none(summary.get("cdio_avg_attainment_pct"))
    n_students = int(summary.get("student_count") or 0)
    n_ev_files = int(ev_summary.get("total_files") or ev_summary.get("uploaded_slots") or 0)

    # KPI Summary Strip (4 cards across A..K: 1-3, 4-5, 6-8, 9-11)
    kpi_specs = [
        (1, 3, "IGA MAPPED / MET / AVG", f"{iga_mapped} mapped  |  {iga_met} met  |  {(f'{iga_avg:.1f}%' if iga_avg is not None and iga_mapped > 0 else 'N/A')}"),
        (4, 5, "CDIO MAPPED / MET / AVG", f"{cdio_mapped} mapped  |  {cdio_met} met  |  {(f'{cdio_avg:.1f}%' if cdio_avg is not None and cdio_mapped > 0 else 'N/A')}"),
        (6, 8, "STUDENTS EVALUATED", str(n_students)),
        (9, 11, "UPLOADED EVIDENCE ARTIFACTS", str(n_ev_files)),
    ]
    for c_start, c_end, k_lbl, k_val in kpi_specs:
        ws.merge_cells(start_row=row, start_column=c_start, end_row=row, end_column=c_end)
        ws.cell(row=row, column=c_start, value=k_lbl)
        _style_range(ws, row, c_start, row, c_end, font=FONT_KPI_LBL, fill=FILL_META_BG, border=BORDER_GRID, alignment=ALIGN_CENTER_MID)

        ws.merge_cells(start_row=row + 1, start_column=c_start, end_row=row + 1, end_column=c_end)
        ws.cell(row=row + 1, column=c_start, value=_safe_excel_text(k_val, escape_formula=False))
        _style_range(ws, row + 1, c_start, row + 1, c_end, font=FONT_KPI_VAL, fill=FILL_WHITE, border=BORDER_GRID, alignment=ALIGN_CENTER_MID)

    ws.row_dimensions[row].height = 16.0
    ws.row_dimensions[row + 1].height = 24.0
    row += 2

    # Blank spacer
    ws.row_dimensions[row].height = 10.0
    row += 1

    has_any_mapping = (iga_mapped > 0) or (cdio_mapped > 0)
    if not report or not has_any_mapping:
        row = _write_fallback_notice(ws, row, last_col, _CDIO_IGA_EMPTY_NOTICE)
    else:
        clo_fa_sa_map = _build_clo_to_assessment_labels(blueprint, bp_dict)

        iga_headers = [
            "IGA Code",
            "IGA Title & Description",
            "Aligned CLOs",
            "I/E/D",
            "Contributing FA/SA & Evidence Files",
            "Evaluated (N)",
            "Met (N)",
            "Actual (%)",
            "Target (%)",
            "Gap (%)",
            "Status & Remarks",
        ]
        row = _write_cdio_iga_table(
            ws,
            start_row=row,
            section_title="SECTION 1 — INSTITUTIONAL GRADUATE ATTRIBUTES (IGA) QUANTIFICATION",
            headers=iga_headers,
            rows=iga_results,
            is_cdio=False,
            clo_fa_sa_map=clo_fa_sa_map,
        )

        ws.row_dimensions[row].height = 10.0
        row += 1

        cdio_headers = [
            "CDIO Code",
            "Section & Competency Title / Skills",
            "Aligned CLOs",
            "I/T/U",
            "Contributing FA/SA & Evidence Files",
            "Evaluated (N)",
            "Met (N)",
            "Actual (%)",
            "Target (%)",
            "Gap (%)",
            "Status & Remarks",
        ]
        row = _write_cdio_iga_table(
            ws,
            start_row=row,
            section_title="SECTION 2 — CDIO SYLLABUS 3.0 COMPETENCY QUANTIFICATION",
            headers=cdio_headers,
            rows=cdio_results,
            is_cdio=True,
            clo_fa_sa_map=clo_fa_sa_map,
        )

    final_row = _write_signatory_block(ws, row, last_col_idx=last_col, sig_info=sig_info)
    _apply_print_and_view_setup(ws, last_col_idx=last_col, final_row=final_row)
    return ws


# ==============================================================================
# SHEET 4: CONTINUOUS QUALITY IMPROVEMENT (CQI) PLAN
# ==============================================================================

_CQI_COL_WIDTHS: List[float] = [
    16.0,  # A: Target CLO / Outcome
    24.0,  # B: Observed Result & Root-Cause Evidence
    30.0,  # C: Specific Concrete Improvement Actions
    22.0,  # D: Target Metric / Success Indicator
    18.0,  # E: Responsible Owner / Role
    18.0,  # F: Timeline / Implementation Milestone
    22.0,  # G: Required Resources / Artifacts
    24.0,  # H: Verification & Follow-Up (1-Year CQI Revisit)
    14.0,  # I: Implementation Status
]

_DEFAULT_CQI_FALLBACK_TEXTS: Dict[str, str] = {}
try:
    from models import CQIPlan as _DefaultCQIPlanModel
    _DEFAULT_CQI_FALLBACK_TEXTS = {
        "key_strengths": str(_DefaultCQIPlanModel.key_strengths).strip(),
        "areas_for_improvement": str(_DefaultCQIPlanModel.areas_for_improvement).strip(),
        "action_plan": str(_DefaultCQIPlanModel.action_plan).strip(),
    }
except Exception:
    _DEFAULT_CQI_FALLBACK_TEXTS = {}


def _cqi_obj_to_dict(obj: Any) -> Dict[str, Any]:
    if not obj:
        return {}
    if isinstance(obj, dict):
        return copy.deepcopy(obj)
    out: Dict[str, Any] = {}
    for attr in (
        "date_of_evaluation", "key_strengths", "areas_for_improvement", "gap_analysis",
        "root_causes", "action_plan", "target_kpis", "action_items", "action_plans_by_clo",
        "targeted_clos", "revisit_date", "revisit_term", "revisit_status", "status",
        "reviewed_by_name", "approved_at", "reviewed_at",
    ):
        if hasattr(obj, attr):
            val = getattr(obj, attr)
            if val is not None:
                out[attr] = copy.deepcopy(val)
    return out


def _pick_nonempty(*vals: Any) -> Any:
    for v in vals:
        if isinstance(v, (list, dict)):
            if len(v) > 0:
                return v
        elif v is not None and str(v).strip():
            return v
    return ""


def _resolve_cqi_data_readonly(
    blueprint: Any,
    doc_dict: Dict[str, Any],
) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]], bool]:
    """
    Strictly read-only resolution of saved CQI plan + inline blueprint CQI data +
    optional archived CQI revisit cycle. Never invokes save_* or mutates inputs.
    Returns (merged_plan, archived_cycle, has_cqi_plan).
    """
    doc_bp = doc_dict.get("blueprint") if isinstance(doc_dict.get("blueprint"), dict) else {}
    bp_cqi_raw = doc_bp.get("cqi_plan") if isinstance(doc_bp.get("cqi_plan"), dict) else getattr(blueprint, "cqi_plan", None)
    bp_cqi = _cqi_obj_to_dict(bp_cqi_raw)

    course_id = str(doc_dict.get("id") or doc_dict.get("course_id") or "").strip()
    plan_row: Dict[str, Any] = {}
    archived_cycle: Optional[Dict[str, Any]] = None

    if course_id:
        try:
            import db_persistence
            fetched_plan = db_persistence.get_cqi_plan_db(course_id)
            if isinstance(fetched_plan, dict):
                plan_row = copy.deepcopy(fetched_plan)
        except Exception:
            plan_row = {}
        try:
            import db_persistence
            fetched_arch = db_persistence.get_archived_cqi_cycle_by_course_db(course_id)
            if isinstance(fetched_arch, dict):
                archived_cycle = copy.deepcopy(fetched_arch)
        except Exception:
            archived_cycle = None

    synth = plan_row.get("synthesis") if isinstance(plan_row.get("synthesis"), dict) else {}

    def _is_nondefault_bp_text(field_name: str) -> bool:
        val = str(bp_cqi.get(field_name) or "").strip()
        if not val:
            return False
        default_val = _DEFAULT_CQI_FALLBACK_TEXTS.get(field_name, "")
        return val != default_val

    has_saved_db = bool(plan_row)
    has_structured_bp = any(
        bool(_pick_nonempty(bp_cqi.get(k)))
        for k in ("action_items", "action_plans_by_clo", "gap_analysis", "root_causes", "target_kpis")
    )
    has_custom_bp_text = any(
        _is_nondefault_bp_text(k) for k in ("key_strengths", "areas_for_improvement", "action_plan")
    )

    merged: Dict[str, Any] = {
        "status": _pick_nonempty(plan_row.get("status"), bp_cqi.get("status")),
        "targeted_clos": _pick_nonempty(plan_row.get("targeted_clos"), synth.get("targeted_clos"), bp_cqi.get("targeted_clos")) or [],
        "revisit_date": _pick_nonempty(plan_row.get("revisit_date"), synth.get("revisit_date"), bp_cqi.get("revisit_date")),
        "revisit_term": _pick_nonempty(plan_row.get("revisit_term"), synth.get("revisit_term"), bp_cqi.get("revisit_term")),
        "revisit_status": _pick_nonempty(plan_row.get("revisit_status"), bp_cqi.get("revisit_status")),
        "reviewed_by_name": _pick_nonempty(plan_row.get("reviewed_by_name"), bp_cqi.get("reviewed_by_name")),
        "approved_at": _pick_nonempty(plan_row.get("approved_at"), plan_row.get("reviewed_at"), bp_cqi.get("approved_at")),
        "key_strengths": _pick_nonempty(plan_row.get("key_strengths"), synth.get("key_strengths"), bp_cqi.get("key_strengths") if (has_saved_db or has_custom_bp_text or has_structured_bp) else ""),
        "areas_for_improvement": _pick_nonempty(plan_row.get("areas_for_improvement"), synth.get("areas_for_improvement"), bp_cqi.get("areas_for_improvement") if (has_saved_db or has_custom_bp_text or has_structured_bp) else ""),
        "gap_analysis": _pick_nonempty(plan_row.get("gap_analysis"), synth.get("gap_analysis"), bp_cqi.get("gap_analysis")),
        "root_causes": _pick_nonempty(plan_row.get("root_causes"), synth.get("root_causes"), bp_cqi.get("root_causes")),
        "target_kpis": _pick_nonempty(plan_row.get("target_kpis"), synth.get("target_kpis"), bp_cqi.get("target_kpis")),
        "action_plan": _pick_nonempty(plan_row.get("action_plan"), synth.get("action_plan"), bp_cqi.get("action_plan") if (has_saved_db or has_custom_bp_text or has_structured_bp) else ""),
        "action_items": _pick_nonempty(plan_row.get("action_items"), synth.get("action_items"), bp_cqi.get("action_items")) or [],
        "action_plans_by_clo": _pick_nonempty(plan_row.get("action_plans_by_clo"), synth.get("action_plans_by_clo"), bp_cqi.get("action_plans_by_clo")) or {},
        "program_head_remarks": _pick_nonempty(plan_row.get("program_head_remarks")),
    }

    has_cqi_content = any(
        bool(merged.get(k))
        for k in (
            "action_items",
            "action_plans_by_clo",
            "action_plan",
            "gap_analysis",
            "root_causes",
            "key_strengths",
            "areas_for_improvement",
            "target_kpis",
        )
    )
    has_cqi_plan = bool(has_cqi_content and (has_saved_db or has_structured_bp or has_custom_bp_text))
    return merged, archived_cycle, has_cqi_plan


def _build_action_matrix_rows(cqi_data: Dict[str, Any]) -> List[Dict[str, str]]:
    """
    Normalizes CQI action items into structured 9-column rows supporting:
      1. `action_items` (list of 7-field dicts matching cqi_engine.ACTION_PLAN_FIELDS)
      2. `action_plans_by_clo` (dict of co_id -> 7-field dict)
      3. Legacy summary row from `action_plan` / `gap_analysis` / `target_kpis` / `revisit_date`
    """
    default_status = str(cqi_data.get("revisit_status") or cqi_data.get("status") or "Planned").strip()
    revisit_date = _format_display_date(cqi_data.get("revisit_date"))
    revisit_term = str(cqi_data.get("revisit_term") or "").strip()
    default_verification = (
        f"1-Year CQI Revisit ({revisit_date}" + (f" / {revisit_term}" if revisit_term else "") + ")"
        if revisit_date
        else (f"1-Year CQI Revisit ({revisit_term})" if revisit_term else "1-Year CQI Revisit")
    )

    rows: List[Dict[str, str]] = []
    seen_clos = set()

    raw_items = cqi_data.get("action_items")
    if isinstance(raw_items, list):
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            aligned = it.get("aligned_clos") or []
            clo_lbl = str(it.get("title") or "").strip()
            if aligned:
                joined_clos = ", ".join(str(c).strip() for c in aligned if str(c).strip())
                target_lbl = f"{joined_clos}\n{clo_lbl}".strip() if (clo_lbl and joined_clos not in clo_lbl) else (clo_lbl or joined_clos)
                for c in aligned:
                    seen_clos.add(str(c).strip().upper())
            else:
                target_lbl = clo_lbl or str(it.get("item_id") or it.get("category") or "Course-Level").strip()

            row_status = str(it.get("implementation_status") or it.get("status") or it.get("priority") or default_status).strip()
            rows.append({
                "target": target_lbl,
                "observed_result_evidence": str(it.get("observed_result_evidence") or "").strip(),
                "concrete_actions": str(it.get("concrete_actions") or "").strip(),
                "target_metric": str(it.get("target_metric") or "").strip(),
                "responsible_person": str(it.get("responsible_person") or "").strip(),
                "timeline": str(it.get("timeline") or "").strip(),
                "required_resources": str(it.get("required_resources") or "").strip(),
                "verification_method": str(it.get("verification_method") or default_verification).strip(),
                "status": row_status,
            })

    raw_by_clo = cqi_data.get("action_plans_by_clo")
    if isinstance(raw_by_clo, dict):
        for co_id, entry in raw_by_clo.items():
            co_key = str(co_id or "").strip().upper()
            if not co_key or co_key in seen_clos or not isinstance(entry, dict):
                continue
            seen_clos.add(co_key)
            rows.append({
                "target": co_key,
                "observed_result_evidence": str(entry.get("observed_result_evidence") or "").strip(),
                "concrete_actions": str(entry.get("concrete_actions") or "").strip(),
                "target_metric": str(entry.get("target_metric") or "").strip(),
                "responsible_person": str(entry.get("responsible_person") or "").strip(),
                "timeline": str(entry.get("timeline") or "").strip(),
                "required_resources": str(entry.get("required_resources") or "").strip(),
                "verification_method": str(entry.get("verification_method") or default_verification).strip(),
                "status": str(entry.get("implementation_status") or entry.get("status") or default_status).strip(),
            })

    if not rows:
        ap_text = str(cqi_data.get("action_plan") or "").strip()
        gap_text = str(cqi_data.get("gap_analysis") or cqi_data.get("areas_for_improvement") or "").strip()
        root_text = str(cqi_data.get("root_causes") or "").strip()
        obs_combined = "\n".join(p for p in (gap_text, f"Root Causes: {root_text}" if root_text else "") if p)
        tgt_text = str(cqi_data.get("target_kpis") or "").strip()
        targeted = cqi_data.get("targeted_clos") or []
        target_lbl = ", ".join(str(c).strip() for c in targeted if str(c).strip()) or "All Targeted CLOs"
        if ap_text or obs_combined or tgt_text:
            rows.append({
                "target": target_lbl,
                "observed_result_evidence": obs_combined,
                "concrete_actions": ap_text,
                "target_metric": tgt_text,
                "responsible_person": "Course Instructor / Program Head",
                "timeline": revisit_term or revisit_date or "Next Offering",
                "required_resources": "Updated Syllabus, Assessment Rubrics & Learning Plan",
                "verification_method": default_verification,
                "status": default_status,
            })

    return rows


def append_cqi_plan_worksheet(
    wb: openpyxl.Workbook,
    blueprint: Any,
    doc: Optional[Dict[str, Any]] = None,
    superior_sig: Optional[Dict[str, Any]] = None,
    logos: Optional[List[Tuple[bytes, int, int]]] = None,
    sheet_title: str = "CQI Plan",
):
    """
    Appends Sheet 4 ('CQI Plan') to `wb` as a read-only institutional report.
    Never mutates `doc` / `blueprint` or calls any DB/Firestore save_*.
    """
    safe_title = _safe_sheet_title(sheet_title, wb=wb, fallback="CQI Plan")
    ws = wb.create_sheet(title=safe_title)
    last_col = len(_CQI_COL_WIDTHS)

    for idx, width in enumerate(_CQI_COL_WIDTHS, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width

    doc_dict = copy.deepcopy(doc) if isinstance(doc, dict) else {}
    bp_dict = _blueprint_to_dict(blueprint)
    header_info = _extract_course_header_info(bp_dict, doc_dict)
    sig_info = _resolve_signatory_info(blueprint, doc_dict, superior_sig)
    cqi_data, archived_cycle, has_cqi_plan = _resolve_cqi_data_readonly(blueprint, doc_dict)

    row = _write_institutional_header(
        ws,
        last_col_idx=last_col,
        report_title="CONTINUOUS QUALITY IMPROVEMENT (CQI) PLAN",
        header_info=header_info,
        logos=logos,
    )

    # CQI Governance & 1-Year Revisit Strip (rows row..row+1)
    status_label = str(cqi_data.get("status") or ("Saved" if has_cqi_plan else "Not Yet Generated")).replace("_", " ").title()
    targeted_list = cqi_data.get("targeted_clos") or []
    targeted_str = ", ".join(str(c).strip() for c in targeted_list if str(c).strip()) if isinstance(targeted_list, list) else str(targeted_list)
    revisit_date_str = _format_display_date(cqi_data.get("revisit_date")) or "Not Scheduled"
    revisit_term_str = str(cqi_data.get("revisit_term") or "").strip() or "TBD"
    revisit_status_str = str(cqi_data.get("revisit_status") or "").strip() or ("Upcoming" if cqi_data.get("revisit_date") else "Pending")

    appr_parts: List[str] = []
    if cqi_data.get("reviewed_by_name"):
        appr_parts.append(f"By: {cqi_data['reviewed_by_name']}")
    if cqi_data.get("approved_at"):
        appr_parts.append(_format_display_date(cqi_data["approved_at"]))
    if isinstance(archived_cycle, dict) and archived_cycle.get("archive_id"):
        appr_parts.append(f"Archived ({archived_cycle.get('overall_revisit_status') or 'Pending'})")
    appr_info_str = " | ".join(appr_parts) if appr_parts else "Pending Review"

    gov_cards = [
        (1, 2, "PLAN STATUS", status_label),
        (3, 3, "TARGETED CLOs", targeted_str or "None"),
        (4, 4, "1-YEAR REVISIT DATE", revisit_date_str),
        (5, 6, "TARGET RE-EVALUATION TERM", revisit_term_str),
        (7, 7, "REVISIT STATUS", revisit_status_str),
        (8, 9, "APPROVED / ARCHIVE INFO", appr_info_str),
    ]
    for c_start, c_end, lbl, val in gov_cards:
        if c_start != c_end:
            ws.merge_cells(start_row=row, start_column=c_start, end_row=row, end_column=c_end)
            ws.merge_cells(start_row=row + 1, start_column=c_start, end_row=row + 1, end_column=c_end)
        ws.cell(row=row, column=c_start, value=lbl)
        _style_range(ws, row, c_start, row, c_end, font=FONT_KPI_LBL, fill=FILL_META_BG, border=BORDER_GRID, alignment=ALIGN_CENTER_MID)
        ws.cell(row=row + 1, column=c_start, value=_safe_excel_text(val, escape_formula=True))
        v_fill, v_font = _status_style(val) if lbl in ("PLAN STATUS", "REVISIT STATUS") else (FILL_WHITE, FONT_BODY_BOLD)
        _style_range(ws, row + 1, c_start, row + 1, c_end, font=v_font, fill=v_fill, border=BORDER_GRID, alignment=ALIGN_CENTER_MID)

    ws.row_dimensions[row].height = 16.0
    ws.row_dimensions[row + 1].height = _estimate_row_height(
        [
            (targeted_str, _CQI_COL_WIDTHS[2]),
            (revisit_term_str, _CQI_COL_WIDTHS[4] + _CQI_COL_WIDTHS[5]),
            (appr_info_str, _CQI_COL_WIDTHS[7] + _CQI_COL_WIDTHS[8]),
        ],
        font_size=9.0,
        line_height=13.0,
        min_height=24.0,
        pad=10.0,
    )
    row += 2

    ws.row_dimensions[row].height = 10.0
    row += 1

    if not has_cqi_plan:
        row = _write_fallback_notice(ws, row, last_col, _CQI_EMPTY_NOTICE)
    else:
        # Section 1 — Executive Diagnostic Summary
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=last_col)
        ws.cell(row=row, column=1, value="SECTION 1 — EXECUTIVE DIAGNOSTIC SUMMARY")
        _style_range(ws, row, 1, row, last_col, font=FONT_SECTION, fill=FILL_SLATE, alignment=ALIGN_LEFT_MID)
        ws.row_dimensions[row].height = 20.0
        row += 1

        summary_rows = [
            ("Key Strengths", cqi_data.get("key_strengths")),
            ("Areas for Improvement", cqi_data.get("areas_for_improvement")),
            ("Gap Analysis", cqi_data.get("gap_analysis")),
            ("Root Causes", cqi_data.get("root_causes")),
            ("Target KPIs", cqi_data.get("target_kpis")),
        ]
        summary_width_chars = sum(_CQI_COL_WIDTHS[2:])
        label_width_chars = _CQI_COL_WIDTHS[0] + _CQI_COL_WIDTHS[1]

        for s_idx, (s_lbl, s_val) in enumerate(summary_rows):
            clean_val = _safe_excel_text(s_val) if s_val else "Not recorded."
            row_fill = FILL_WHITE if s_idx % 2 == 0 else FILL_ALT_ROW
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=2)
            ws.merge_cells(start_row=row, start_column=3, end_row=row, end_column=last_col)
            ws.cell(row=row, column=1, value=s_lbl)
            ws.cell(row=row, column=3, value=clean_val)
            _style_range(ws, row, 1, row, 2, font=FONT_LABEL, fill=FILL_META_BG, border=BORDER_GRID, alignment=ALIGN_LEFT_MID)
            _style_range(ws, row, 3, row, last_col, font=FONT_BODY, fill=row_fill, border=BORDER_GRID, alignment=ALIGN_LEFT_TOP)
            ws.row_dimensions[row].height = _estimate_row_height(
                [(s_lbl, label_width_chars), (clean_val, summary_width_chars)],
                font_size=9.0,
                line_height=13.0,
                min_height=22.0,
                pad=12.0,
            )
            row += 1

        ws.row_dimensions[row].height = 10.0
        row += 1

        # Section 2 — Structured 7-Field CQI Action Plan Matrix (9 cols A..I)
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=last_col)
        ws.cell(row=row, column=1, value="SECTION 2 — STRUCTURED CQI ACTION PLAN MATRIX")
        _style_range(ws, row, 1, row, last_col, font=FONT_SECTION, fill=FILL_SLATE, alignment=ALIGN_LEFT_MID)
        ws.row_dimensions[row].height = 20.0
        row += 1

        matrix_headers = [
            "Target CLO / Outcome",
            "Observed Result & Root-Cause Evidence",
            "Specific Concrete Improvement Actions",
            "Target Metric / Success Indicator",
            "Responsible Owner / Role",
            "Timeline / Implementation Milestone",
            "Required Resources / Artifacts",
            "Verification & Follow-Up (1-Year CQI Revisit)",
            "Implementation Status",
        ]
        for col_idx, h_text in enumerate(matrix_headers, start=1):
            cell = ws.cell(row=row, column=col_idx, value=h_text)
            cell.font = FONT_TBL_HDR
            cell.fill = FILL_TBL_HDR
            cell.border = BORDER_GRID
            cell.alignment = ALIGN_CENTER_MID
        ws.row_dimensions[row].height = 30.0
        row += 1

        action_rows = _build_action_matrix_rows(cqi_data)
        if not action_rows:
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=last_col)
            ws.cell(row=row, column=1, value="No structured action items recorded yet.")
            _style_range(ws, row, 1, row, last_col, font=FONT_NEUTRAL, fill=FILL_ALT_ROW, border=BORDER_GRID, alignment=ALIGN_CENTER_MID)
            ws.row_dimensions[row].height = 24.0
            row += 1
        else:
            field_keys = [
                "target",
                "observed_result_evidence",
                "concrete_actions",
                "target_metric",
                "responsible_person",
                "timeline",
                "required_resources",
                "verification_method",
                "status",
            ]
            for idx, item in enumerate(action_rows):
                row_fill = FILL_WHITE if idx % 2 == 0 else FILL_ALT_ROW
                texts_widths: List[Tuple[str, float]] = []
                for col_idx, fk in enumerate(field_keys, start=1):
                    val_str = _safe_excel_text(item.get(fk) or "-")
                    cell = ws.cell(row=row, column=col_idx, value=val_str)
                    cell.border = BORDER_GRID
                    if col_idx == 1:
                        cell.font = FONT_BODY_BOLD
                        cell.fill = row_fill
                        cell.alignment = ALIGN_LEFT_TOP
                    elif col_idx == 9:
                        st_fill, st_font = _status_style(val_str)
                        cell.font = st_font
                        cell.fill = st_fill
                        cell.alignment = ALIGN_CENTER_MID
                    else:
                        cell.font = FONT_BODY
                        cell.fill = row_fill
                        cell.alignment = ALIGN_LEFT_TOP
                    texts_widths.append((val_str, _CQI_COL_WIDTHS[col_idx - 1]))
                ws.row_dimensions[row].height = _estimate_row_height(
                    texts_widths,
                    font_size=9.0,
                    line_height=13.0,
                    min_height=28.0,
                    pad=12.0,
                )
                row += 1

        # Optional Archived 1-Year Revisit Outcome Notes
        if isinstance(archived_cycle, dict) and archived_cycle:
            ws.row_dimensions[row].height = 10.0
            row += 1
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=last_col)
            ws.cell(row=row, column=1, value="ARCHIVED 1-YEAR CQI REVISIT OUTCOME NOTES")
            _style_range(ws, row, 1, row, last_col, font=FONT_SECTION, fill=FILL_SLATE, alignment=ALIGN_LEFT_MID)
            ws.row_dimensions[row].height = 20.0
            row += 1

            arch_status = str(archived_cycle.get("overall_revisit_status") or "Pending").strip()
            arch_due = _format_display_date(archived_cycle.get("revisit_due_date")) or "N/A"
            arch_eval_by = str(archived_cycle.get("revisit_evaluated_by") or "Pending").strip()
            arch_eval_at = _format_display_date(archived_cycle.get("revisit_evaluated_at")) or "Pending"
            arch_summary = str(
                archived_cycle.get("overall_effectiveness_summary") or "No revisit effectiveness summary recorded yet."
            )

            arch_rows = [
                ("Revisit Status / Due Date", f"{arch_status}  |  Due: {arch_due}"),
                ("Evaluated By / Date", f"{arch_eval_by}  |  {arch_eval_at}"),
                ("Effectiveness Summary", arch_summary),
            ]
            for a_idx, (a_lbl, a_val) in enumerate(arch_rows):
                ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=2)
                ws.merge_cells(start_row=row, start_column=3, end_row=row, end_column=last_col)
                ws.cell(row=row, column=1, value=a_lbl)
                safe_a_val = _safe_excel_text(a_val)
                ws.cell(row=row, column=3, value=safe_a_val)
                _style_range(ws, row, 1, row, 2, font=FONT_LABEL, fill=FILL_META_BG, border=BORDER_GRID, alignment=ALIGN_LEFT_MID)
                r_fill = FILL_WHITE if a_idx % 2 == 0 else FILL_ALT_ROW
                _style_range(ws, row, 3, row, last_col, font=FONT_BODY, fill=r_fill, border=BORDER_GRID, alignment=ALIGN_LEFT_TOP)
                ws.row_dimensions[row].height = _estimate_row_height(
                    [(safe_a_val, summary_width_chars)],
                    font_size=9.0,
                    line_height=13.0,
                    min_height=22.0,
                    pad=12.0,
                )
                row += 1

    final_row = _write_signatory_block(ws, row, last_col_idx=last_col, sig_info=sig_info)
    _apply_print_and_view_setup(ws, last_col_idx=last_col, final_row=final_row)
    return ws
