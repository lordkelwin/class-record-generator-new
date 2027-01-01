"""
Official University of Southeastern Philippines (USeP)
Course Learning Outcome Evaluation Result Excel Generator (FM-USeP-MID-10).

Supports two modes:
  1. Standalone workbook export via `generate_clo_evaluation_excel_bytes(blueprint, doc=None)`
     (Portrait A4, single sheet, 100% backward-compatible).
  2. Embedded Sheet 2 builder via `append_clo_evaluation_worksheet(...)` appended into
     the exported Class Record workbook (Landscape A4, dynamic cross-sheet Excel formulas
     pointing to Sheet 1, Table 3 Dynamic CLO Attainment & CQI Summary, strict approval gating,
     and unmapped-CLO graceful fallback).
"""

import base64
import copy
import datetime
import io
import math
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.drawing.image import Image
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
from openpyxl.drawing.xdr import XDRPositiveSize2D
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from models import SyllabusBlueprint
from clo_report_pdf_generator import (
    _compute_clo_report_metrics,
    _format_program_short,
    _format_units_short,
    _resolve_clo_signatories,
    DEFAULT_ASSESSMENT_PLAN_CELL_TEXT,
)

_MID10_TEMPLATE_FILENAME = "FM-USeP-MID-10 Course Learning Outcome Evaluation Result.xlsx"
_MID10_LOGO_CACHE: Dict[Tuple[str, int, int], bytes] = {}


def resolve_mid10_template_path() -> Optional[str]:
    """Resolves the read-only FM-USeP-MID-10 sample Excel template path if present."""
    base_dir = Path(__file__).resolve().parent
    for folder in ("Samples", "samples"):
        candidate = base_dir / folder / _MID10_TEMPLATE_FILENAME
        if candidate.is_file():
            return str(candidate)
    return None


def _resize_logo_bytes(raw_bytes: bytes, max_px: int = 160) -> bytes:
    """Resizes raw image bytes to fit within max_px x max_px using PIL if available."""
    if not raw_bytes:
        return raw_bytes
    try:
        from PIL import Image as PILImage

        resampling = getattr(PILImage, "Resampling", PILImage)
        lanczos = getattr(resampling, "LANCZOS", getattr(PILImage, "BICUBIC", 3))
        with PILImage.open(io.BytesIO(raw_bytes)) as pil_img:
            if pil_img.width > max_px or pil_img.height > max_px:
                pil_img = pil_img.copy()
                pil_img.thumbnail((max_px, max_px), lanczos)
            else:
                pil_img = pil_img.copy()
            out_buf = io.BytesIO()
            if pil_img.mode in ("RGBA", "LA", "P"):
                if pil_img.mode == "P":
                    pil_img = pil_img.convert("RGBA")
                pil_img.save(out_buf, format="PNG", optimize=True)
            else:
                if pil_img.mode != "RGB":
                    pil_img = pil_img.convert("RGB")
                pil_img.save(out_buf, format="JPEG", quality=92, optimize=True)
            return out_buf.getvalue()
    except Exception:
        return raw_bytes


def _extract_mid10_logo_bytes(max_px: int = 160) -> Optional[bytes]:
    """
    Extracts and downsizes the USeP seal logo strictly read-only from the
    FM-USeP-MID-10 sample template (never mutating styles/links), falling back
    gracefully to static/image1.jpg or static/logo_1_Image39.jpg.
    """
    tpl_path = resolve_mid10_template_path()
    if tpl_path:
        try:
            st_mtime = os.path.getmtime(tpl_path)
            cache_key = (tpl_path, int(st_mtime * 1000), max_px)
            if cache_key in _MID10_LOGO_CACHE:
                return _MID10_LOGO_CACHE[cache_key]
            tpl_wb = openpyxl.load_workbook(tpl_path, data_only=False)
            try:
                tpl_ws = tpl_wb.active
                imgs = getattr(tpl_ws, "_images", None) or []
                if imgs:
                    raw = imgs[0]._data()
                    if raw:
                        resized = _resize_logo_bytes(raw, max_px=max_px)
                        if resized:
                            _MID10_LOGO_CACHE[cache_key] = resized
                            return resized
            finally:
                tpl_wb.close()
        except Exception:
            pass

    base_dir = Path(__file__).resolve().parent
    for rel in ("static/image1.jpg", "static/logo_1_Image39.jpg"):
        p = base_dir / rel
        if p.is_file():
            try:
                st_mtime = os.path.getmtime(p)
                cache_key = (str(p), int(st_mtime * 1000), max_px)
                if cache_key in _MID10_LOGO_CACHE:
                    return _MID10_LOGO_CACHE[cache_key]
                raw = p.read_bytes()
                if raw:
                    resized = _resize_logo_bytes(raw, max_px=max_px)
                    _MID10_LOGO_CACHE[cache_key] = resized
                    return resized
            except Exception:
                continue
    return None


THIN_BORDER_SIDE = Side(style="thin", color="000000")
THIN_WHITE_SIDE = Side(style="thin", color="FFFFFF")
THIN_GRAY_SIDE = Side(style="thin", color="CCCCCC")
THIN_BOX_BORDER = Border(
    left=THIN_BORDER_SIDE,
    right=THIN_BORDER_SIDE,
    top=THIN_BORDER_SIDE,
    bottom=THIN_BORDER_SIDE,
)
THIN_WHITE_BORDER = Border(
    left=THIN_WHITE_SIDE,
    right=THIN_WHITE_SIDE,
    top=THIN_WHITE_SIDE,
    bottom=THIN_WHITE_SIDE,
)
THIN_GRAY_BORDER = Border(
    left=THIN_GRAY_SIDE,
    right=THIN_GRAY_SIDE,
    top=THIN_GRAY_SIDE,
    bottom=THIN_GRAY_SIDE,
)

_MID10_SAMPLE_WIDTHS = {
    "A": 18.88,
    "B": 13.13,
    "C": 15.25,
    "D": 16.13,
    "E": 15.88,
    "F": 17.25,
    "G": 18.63,
}
_MID10_HEADER_ADDRESS = (
    "Republic of the Philippines\n"
    "University of Southeastern Philippines \n"
    "Iñigo St., Bo. Obrero, Davao City 8000\n"
    "Telephone: (082) 227-8192\n"
    "Website: www.usep.edu.ph\n"
    "Email: president@usep.edu.ph"
)
_MID10_NOTE_VERBATIM = (
    "Note: Weigted Average is computed as Summation of Score x (weight/total applicable weights). "
    "An overall rating of below 50% indicates non-attainment of the course outcome and adjustment in "
    "the TLAs and assessment activities may be required. Submit this together with the Class Record."
)
_MID10_FAC_DATE_BLANK = "Date: ________________"   # 16 underscores (verbatim sample)
_MID10_REV_DATE_BLANK = "Date: _________________"  # 17 underscores (verbatim sample)

FILL_WHITE = PatternFill(start_color="FFFFFFFF", end_color="FFFFFFFF", fill_type="solid")
FILL_CAP_HDR_DARK = PatternFill(start_color="FFF1C232", end_color="FFF1C232", fill_type="solid")   # Gold dark
FILL_CAP_HDR_LIGHT = PatternFill(start_color="FFFFD966", end_color="FFFFD966", fill_type="solid")  # Gold light
FILL_CAP_DATA = PatternFill(start_color="FFFFF2CC", end_color="FFFFF2CC", fill_type="solid")       # Cream

FILL_EVAL_HDR_DARK = PatternFill(start_color="FF6AA84F", end_color="FF6AA84F", fill_type="solid")  # Green dark
FILL_EVAL_HDR_LIGHT = PatternFill(start_color="FF93C47D", end_color="FF93C47D", fill_type="solid") # Green light
FILL_EVAL_DATA = PatternFill(start_color="FFD9EAD3", end_color="FFD9EAD3", fill_type="solid")      # Light green

FILL_SUMMARY_HDR_DARK = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")   # Navy dark
FILL_SUMMARY_HDR_LIGHT = PatternFill(start_color="D9E2F3", end_color="D9E2F3", fill_type="solid")  # Soft blue
FILL_SUMMARY_ROW_ALT = PatternFill(start_color="F7F9FC", end_color="F7F9FC", fill_type="solid")    # Subtle alt row
FILL_NOTICE = PatternFill(start_color="FCE5CD", end_color="FCE5CD", fill_type="solid")             # Highlight amber notice

UNMAPPED_CLO_NOTICE_TEXT = (
    "No CLO-mapped assessments recorded yet. Map formative/summative assessment items to "
    "Course Learning Outcomes in the Syllabus & Class Record to populate live attainment formulas."
)

_ILLEGAL_XML_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_INVALID_SHEET_CHARS_RE = re.compile(r"[:\\/?*\[\]\x00-\x1f]")


def _quote_sheet_name(name: str) -> str:
    """Quotes an Excel sheet name for cross-sheet references, doubling embedded single quotes."""
    return f"'{str(name).replace(chr(39), chr(39) * 2)}'"


def _safe_sheet_title(
    title: str,
    wb: Optional[openpyxl.Workbook] = None,
    fallback: str = "CLO Report (FM-USeP-MID-10)",
) -> str:
    """Strips invalid Excel worksheet characters, truncates to <= 31 chars, and ensures uniqueness."""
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
        candidate = f"{cleaned[: 31 - len(suffix)]}{suffix}"
        if candidate not in existing:
            return candidate
    return cleaned[:31]


def _safe_excel_text(val: Any, escape_formula: bool = True) -> str:
    """
    Sanitizes user-supplied text for safe Excel writing:
      - Removes illegal XML control characters.
      - Safely converts None, numbers, dates, and containers.
      - Escapes leading '=', '+', '-', '@' with a leading apostrophe to prevent formula injection.
    NEVER call on genuine Excel formulas.
    """
    if val is None:
        return ""
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, (int, float)):
        if isinstance(val, float) and not math.isfinite(val):
            return ""
        return str(val)
    if isinstance(val, datetime.datetime):
        return val.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(val, datetime.date):
        return val.isoformat()
    if isinstance(val, (list, tuple, set)):
        parts = [_safe_excel_text(x, escape_formula=False) for x in val]
        text = ", ".join(p for p in parts if p)
    elif isinstance(val, dict):
        parts = [f"{k}: {_safe_excel_text(v, escape_formula=False)}" for k, v in val.items() if v not in (None, "")]
        text = "; ".join(parts)
    else:
        text = str(val)

    text = _ILLEGAL_XML_CHARS_RE.sub("", text)
    if escape_formula:
        stripped = text.lstrip()
        if stripped and stripped[0] in ("=", "+", "-", "@"):
            text = "'" + text
    return text


def _format_num_clean(val: float) -> str:
    """Formats a number cleanly without trailing '.0' (e.g. 75.0 -> '75', 74.5 -> '74.5')."""
    try:
        num = float(val)
    except (TypeError, ValueError):
        return "0"
    if not math.isfinite(num):
        return "0"
    if abs(num - round(num)) < 1e-6:
        return str(int(round(num)))
    return f"{num:.2f}".rstrip("0").rstrip(".")


def _embed_sig_image_bytesio(ws: Any, sig_data: str, anchor: str) -> None:
    """Embeds a base64 data URL or file path signature image into Excel using BytesIO."""
    if not sig_data or not isinstance(sig_data, str):
        return
    try:
        if sig_data.startswith("data:image") and "," in sig_data:
            _, b64_data = sig_data.split(",", 1)
            raw_bytes = base64.b64decode(b64_data)
        elif os.path.exists(sig_data):
            with open(sig_data, "rb") as f:
                raw_bytes = f.read()
        else:
            return
        if not raw_bytes:
            return
        img = Image(io.BytesIO(raw_bytes))
        img.width = 95
        img.height = 28
        ws.add_image(img, anchor)
    except Exception:
        pass


def _apply_box_border(
    ws: Any,
    min_col: int,
    min_row: int,
    max_col: int,
    max_row: int,
    fill: Optional[PatternFill] = None,
) -> None:
    """Applies thin border around and inside a cell range, with optional fill."""
    for r in range(min_row, max_row + 1):
        for c in range(min_col, max_col + 1):
            cell = ws.cell(row=r, column=c)
            cell.border = THIN_BOX_BORDER
            if fill is not None:
                cell.fill = fill


def _estimate_text_lines(text: str, col_chars: int = 16) -> int:
    """Estimates the line count required for text wrapped at approximately col_chars."""
    if not text:
        return 1
    col_chars = max(6, int(col_chars))
    total_lines = 0
    for para in str(text).split("\n"):
        para = para.strip()
        if not para:
            total_lines += 1
            continue
        words = para.split()
        cur_len = 0
        p_lines = 1
        for w in words:
            w_len = len(w)
            if w_len > col_chars and cur_len == 0:
                p_lines += (w_len - 1) // col_chars
                cur_len = w_len % col_chars or col_chars
            elif cur_len + w_len + (1 if cur_len > 0 else 0) <= col_chars:
                cur_len += w_len + (1 if cur_len > 0 else 0)
            else:
                p_lines += 1
                if w_len > col_chars:
                    p_lines += (w_len - 1) // col_chars
                    cur_len = w_len % col_chars or col_chars
                else:
                    cur_len = w_len
        total_lines += p_lines
    return max(1, total_lines)


def _format_date_prefixed(raw_date: Any) -> str:
    """Formats a date string as 'Date: <value>' without duplicating 'Date:'."""
    s = _safe_excel_text(raw_date, escape_formula=False).strip()
    if not s:
        return "Date:"
    if s.lower().startswith("date:"):
        tail = s[5:].strip()
        return f"Date: {tail}" if tail else "Date:"
    return f"Date: {s}"


def _resolve_degree_program(meta: Any, doc: Dict[str, Any]) -> str:
    """Maps meta.program_code to the official Degree Program name, with clean fallbacks."""
    doc_meta = doc.get("meta") if isinstance(doc.get("meta"), dict) else {}
    raw_code = str(
        getattr(meta, "program_code", "")
        or doc.get("program_code")
        or doc_meta.get("program_code")
        or ""
    ).strip()
    if raw_code:
        try:
            from program_structures import PROGRAM_STRUCTURES_BY_CODE
            codes = [c.strip().upper() for c in re.split(r"[,;/]+", raw_code) if c.strip()]
            mapped: List[str] = []
            for code in codes:
                struct = PROGRAM_STRUCTURES_BY_CODE.get(code)
                if isinstance(struct, dict) and struct.get("program_name"):
                    mapped.append(str(struct["program_name"]).strip())
            if mapped:
                return ", ".join(mapped)
        except Exception:
            pass

    fallback = (
        doc.get("program_name")
        or doc_meta.get("program_name")
        or getattr(meta, "program_name", "")
        or doc.get("department")
        or getattr(meta, "department", "")
        or raw_code
        or "Engineering"
    )
    return str(fallback).strip()


def _parse_str_list(raw: Any) -> List[str]:
    """Parses a list, dict, or delimited string into a deduplicated ordered list of non-empty tokens."""
    out: List[str] = []
    seen = set()

    def _add(tok: Any) -> None:
        s = str(tok or "").strip()
        if not s:
            return
        k = s.upper()
        if k not in seen:
            seen.add(k)
            out.append(s)

    if isinstance(raw, (list, tuple, set)):
        for item in raw:
            if isinstance(item, dict):
                _add(item.get("code") or item.get("id") or item.get("tag") or item.get("label"))
            else:
                for tok in re.split(r"[,;/|]+", str(item or "")):
                    _add(tok)
    elif isinstance(raw, dict):
        for k, v in raw.items():
            if v:
                _add(k)
    elif isinstance(raw, str):
        for tok in re.split(r"[,;/|]+", raw):
            _add(tok)
    return out


def _resolve_clo_alignments_text(co: Any, raw_co: Dict[str, Any], bp_dict: Dict[str, Any]) -> str:
    """Resolves aligned PI / PGO / IGA / CDIO tags for a CLO into a concise readable string."""
    co_id = str(getattr(co, "co_id", "") or raw_co.get("co_id") or "").strip()

    pis: List[str] = []
    pgos: List[str] = []
    igas: List[str] = []
    cdios: List[str] = []

    # Direct attributes on CO object if present
    pis.extend(_parse_str_list(getattr(co, "aligned_pis", None) or raw_co.get("aligned_pis")))
    pgos.extend(_parse_str_list(getattr(co, "aligned_pgos", None) or raw_co.get("aligned_pgos")))
    igas.extend(_parse_str_list(getattr(co, "aligned_igas", None) or raw_co.get("aligned_igas")))
    cdios.extend(_parse_str_list(getattr(co, "aligned_cdios", None) or raw_co.get("aligned_cdios")))

    # Standard SyllabusBlueprint CourseOutcome fields
    pi_raw = str(raw_co.get("performance_indicator") or getattr(co, "performance_indicator", "") or "").strip()
    if not pis and pi_raw:
        # Shorten "a.1. Apply concepts..." -> "a.1" when recognizable, else truncate cleanly
        m_pi = re.match(r"^([a-zA-Z]\.\d+(?:\.\d+)?)\b", pi_raw)
        pis.append(m_pi.group(1) if m_pi else (pi_raw[:45] + "..." if len(pi_raw) > 48 else pi_raw))

    pgo_raw = raw_co.get("pgo_code") or raw_co.get("program_outcomes") or getattr(co, "program_outcomes", "")
    if not pgos and pgo_raw:
        pgos.extend(_parse_str_list(pgo_raw))

    iga_raw = raw_co.get("iga_aligned") or getattr(co, "iga_aligned", "")
    if not igas and iga_raw:
        igas.extend(_parse_str_list(iga_raw))

    # Cross-check clo_narrative_engine extractor for CDIO & IGA mappings/inline markers
    if not cdios or not igas:
        try:
            import clo_narrative_engine
            ext_cdios, ext_igas = clo_narrative_engine._extract_cdio_iga_tags_for_clo(
                co_id,
                raw_co,
                str(getattr(co, "description", "") or raw_co.get("description") or ""),
                bp_dict,
            )
            if not cdios and ext_cdios:
                cdios.extend(_parse_str_list(ext_cdios))
            if not igas and ext_igas:
                igas.extend(_parse_str_list(ext_igas))
        except Exception:
            pass

    parts: List[str] = []
    if pis:
        parts.append(f"PI: {', '.join(pis)}")
    if pgos:
        parts.append(f"PGO: {', '.join(pgos)}")
    if igas:
        parts.append(f"IGA: {', '.join(igas)}")
    if cdios:
        parts.append(f"CDIO: {', '.join(cdios)}")
    return "\n".join(parts) if parts else "—"


def _lookup_ci_dict(mapping: Any, key: str) -> Any:
    """Case-insensitive dict lookup returning None when missing."""
    if not isinstance(mapping, dict) or not key:
        return None
    if key in mapping:
        return mapping[key]
    k_up = str(key).strip().upper()
    for k, v in mapping.items():
        if str(k or "").strip().upper() == k_up:
            return v
    return None


def _build_readonly_bp_dict(blueprint: SyllabusBlueprint, doc: Dict[str, Any]) -> Dict[str, Any]:
    """
    Builds a deep-copied, read-only blueprint dictionary mirroring the live in-app
    CLO Report (merging course_assessment_plan & clo_report from doc/blueprint)
    without mutating caller objects or touching any DB.
    """
    raw_doc_bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else None
    if raw_doc_bp is not None:
        bp_dict = copy.deepcopy(raw_doc_bp)
    elif hasattr(blueprint, "to_dict"):
        bp_dict = copy.deepcopy(blueprint.to_dict())
    else:
        bp_dict = {}

    if not isinstance(bp_dict.get("metadata"), dict):
        bp_dict["metadata"] = {}
    bp_meta = bp_dict["metadata"]
    doc_meta = doc.get("meta") if isinstance(doc.get("meta"), dict) else {}
    obj_meta = getattr(blueprint, "metadata", None)

    # Merge course_assessment_plan read-only (preferring live populated list)
    for cap_cand in (
        bp_meta.get("course_assessment_plan"),
        getattr(obj_meta, "course_assessment_plan", None) if obj_meta is not None else None,
        doc.get("course_assessment_plan"),
        doc_meta.get("course_assessment_plan"),
    ):
        if isinstance(cap_cand, list) and cap_cand:
            bp_meta["course_assessment_plan"] = copy.deepcopy(cap_cand)
            break

    # Merge syllabus_assessment_activities read-only if missing on bp_dict
    if not bp_meta.get("syllabus_assessment_activities"):
        for act_cand in (
            getattr(obj_meta, "syllabus_assessment_activities", None) if obj_meta is not None else None,
            doc.get("syllabus_assessment_activities"),
            doc_meta.get("syllabus_assessment_activities"),
        ):
            if isinstance(act_cand, list) and act_cand:
                bp_meta["syllabus_assessment_activities"] = copy.deepcopy(act_cand)
                break

    # Merge clo_report read-only across bp_dict.clo_report, doc.clo_report_data, doc.clo_report
    merged_rep: Dict[str, Any] = {}
    for rep_key in (
        "remarks_by_clo",
        "actions_needed_by_clo",
        "action_taken_by_clo",
        "action_plans_by_clo",
    ):
        merged_rep[rep_key] = {}

    def _absorb_rep_mapping(field_name: str, src: Any) -> None:
        if not isinstance(src, dict):
            return
        tgt = merged_rep[field_name]
        for k, v in src.items():
            ku = str(k or "").strip().upper()
            if not ku:
                continue
            if field_name == "action_plans_by_clo" and isinstance(v, dict):
                if ku not in tgt:
                    tgt[ku] = copy.deepcopy(v)
            else:
                txt = str(v or "").strip() if not isinstance(v, dict) else str(
                    v.get("remarks") or v.get("remark") or v.get("action_taken") or ""
                ).strip()
                if txt and ku not in tgt:
                    tgt[ku] = txt

    for container in (
        bp_dict.get("clo_report"),
        doc.get("clo_report_data"),
        doc.get("clo_report"),
        bp_dict.get("clo_report_data"),
    ):
        if not isinstance(container, dict):
            continue
        _absorb_rep_mapping("remarks_by_clo", container.get("remarks_by_clo"))
        _absorb_rep_mapping("remarks_by_clo", container.get("remarks"))
        _absorb_rep_mapping("actions_needed_by_clo", container.get("actions_needed_by_clo"))
        _absorb_rep_mapping("action_taken_by_clo", container.get("action_taken_by_clo"))
        _absorb_rep_mapping("action_plans_by_clo", container.get("action_plans_by_clo"))
        per_clo = container.get("per_clo")
        if isinstance(per_clo, dict):
            for k, entry in per_clo.items():
                if not isinstance(entry, dict):
                    continue
                ku = str(k or "").strip().upper()
                if not ku:
                    continue
                for src_k, dst_k in (
                    ("remarks", "remarks_by_clo"),
                    ("actions_needed", "actions_needed_by_clo"),
                    ("action_taken", "action_taken_by_clo"),
                ):
                    txt = str(entry.get(src_k) or "").strip()
                    if txt and ku not in merged_rep[dst_k]:
                        merged_rep[dst_k][ku] = txt
        for k, v in container.items():
            ku = str(k or "").strip().upper()
            if ku.startswith(("CLO", "CO")):
                if isinstance(v, dict):
                    _absorb_rep_mapping("remarks_by_clo", {ku: v.get("remarks") or v.get("remark")})
                    _absorb_rep_mapping("actions_needed_by_clo", {ku: v.get("actions_needed")})
                    _absorb_rep_mapping("action_taken_by_clo", {ku: v.get("action_taken")})
                elif isinstance(v, str) and v.strip():
                    _absorb_rep_mapping("remarks_by_clo", {ku: v})
        if not merged_rep.get("general_remarks"):
            gen = str(container.get("general_remarks") or container.get("overall_remarks") or "").strip()
            if gen:
                merged_rep["general_remarks"] = gen

    bp_dict["clo_report"] = merged_rep
    return bp_dict


def _extract_clo_report_field_map(bp_dict: Dict[str, Any], field_name: str) -> Dict[str, str]:
    """Extracts an uppercase-keyed string map for a clo_report sub-dict from merged bp_dict."""
    out: Dict[str, str] = {}
    rep = bp_dict.get("clo_report") if isinstance(bp_dict.get("clo_report"), dict) else {}
    src = rep.get(field_name) if isinstance(rep.get(field_name), dict) else {}
    for k, v in src.items():
        ku = str(k or "").strip().upper()
        if not ku:
            continue
        if isinstance(v, dict):
            txt = str(v.get("remarks") or v.get("remark") or v.get("action_taken") or "").strip()
        else:
            txt = str(v or "").strip()
        if txt:
            out[ku] = txt
    return out


def _extract_clo_remarks_map(doc: Dict[str, Any], bp_dict: Dict[str, Any]) -> Dict[str, str]:
    """Extracts per-CLO remarks from doc['clo_report_data'] and blueprint/doc clo_report dicts."""
    remarks = _extract_clo_report_field_map(bp_dict, "remarks_by_clo")

    def _merge_mapping(src: Any) -> None:
        if not isinstance(src, dict):
            return
        for k, v in src.items():
            key_up = str(k or "").strip().upper()
            if not key_up:
                continue
            if isinstance(v, dict):
                txt = str(v.get("remarks") or v.get("remark") or v.get("action_taken") or "").strip()
            else:
                txt = str(v or "").strip()
            if txt and key_up not in remarks:
                remarks[key_up] = txt

    for container in (
        doc.get("clo_report_data"),
        bp_dict.get("clo_report_data"),
    ):
        if isinstance(container, dict):
            _merge_mapping(container.get("remarks_by_clo"))
            _merge_mapping(container.get("remarks"))
            for k, v in container.items():
                ku = str(k or "").strip().upper()
                if ku.startswith(("CLO", "CO")):
                    _merge_mapping({ku: v})

    for rep in (bp_dict.get("clo_report"), doc.get("clo_report")):
        if isinstance(rep, dict):
            _merge_mapping(rep.get("remarks_by_clo"))

    return remarks


def _resolve_target_decimal(co: Any, raw_co: Dict[str, Any]) -> float:
    """Resolves a CLO target attainment percentage as an Excel decimal (e.g., 0.75)."""
    candidate = getattr(co, "target_pct", None)
    if candidate is None:
        candidate = raw_co.get("target_pct")
    if candidate is None:
        candidate = getattr(co, "target_class_pass_pct", None)
    if candidate is None:
        candidate = raw_co.get("target_class_pass_pct")
    if candidate is None:
        candidate = 75.0
    try:
        val = float(candidate)
    except (TypeError, ValueError):
        return 0.75
    if not math.isfinite(val) or val <= 0:
        return 0.75
    if val > 1.0:
        val /= 100.0
    return max(0.0, min(1.0, val))


def _norm_comp_key(text: Any) -> str:
    """Normalizes an assessment component label for fallback matching (strips trailing '(xx%)')."""
    s = re.sub(r"\(\s*\d+(?:\.\d+)?\s*%\s*\)", "", str(text or ""))
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def _collect_table1_rows(
    blueprint: SyllabusBlueprint,
    sa_rows: List[Dict[str, Any]],
    outcomes: List[Any],
    is_embedded: bool,
    bp_dict: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """
    Collects Table 1 (Course Assessment Plan) rows.
    In embedded Sheet 2 mode, includes every declared assessment (FA and SA) with
    rich per-CLO syllabus assessment plan/tool/rubric descriptions from
    `course_assessment_plan` / syllabus declarations / rubrics (falling back to 'X'
    or 'N/A' when unpopulated) and weight (FA flagged clearly as '100 (FA)' without
    polluting SA denominators).
    In standalone mode, preserves existing syllabus assessment plan behavior.
    """
    meta = blueprint.metadata
    categories = getattr(blueprint, "categories", None) or []
    bp_meta = (bp_dict.get("metadata") if isinstance(bp_dict, dict) and isinstance(bp_dict.get("metadata"), dict) else {})

    if is_embedded:
        # Build read-only lookups from course_assessment_plan, syllabus_assessment_activities, rubrics
        cap_source = bp_meta.get("course_assessment_plan")
        if not isinstance(cap_source, list) or not cap_source:
            cap_source = getattr(meta, "course_assessment_plan", None) or []

        cap_by_code: Dict[str, Dict[str, Any]] = {}
        cap_by_name: Dict[str, Dict[str, Any]] = {}
        cap_ordered: List[Dict[str, Any]] = []
        for crow in cap_source:
            if not isinstance(crow, dict):
                continue
            cap_ordered.append(crow)
            c_code = str(crow.get("code") or "").strip().upper()
            if c_code and c_code not in cap_by_code:
                cap_by_code[c_code] = crow
            c_name_key = _norm_comp_key(crow.get("component_name") or c_code)
            if c_name_key and c_name_key not in cap_by_name:
                cap_by_name[c_name_key] = crow

        raw_acts = bp_meta.get("syllabus_assessment_activities")
        if not isinstance(raw_acts, list) or not raw_acts:
            raw_acts = getattr(meta, "syllabus_assessment_activities", None) or []
        act_by_code: Dict[str, Dict[str, Any]] = {}
        for act in raw_acts:
            if not isinstance(act, dict):
                continue
            acode = str(act.get("code") or "").strip().upper()
            if acode and acode not in act_by_code:
                act_by_code[acode] = act

        rubric_by_code: Dict[str, str] = {}
        rubrics_src = (bp_dict.get("rubrics") if isinstance(bp_dict, dict) and isinstance(bp_dict.get("rubrics"), list) else None)
        if not rubrics_src:
            rubrics_src = getattr(blueprint, "rubrics", None) or []
        for rub in rubrics_src:
            if isinstance(rub, dict):
                r_title = str(rub.get("title") or "").strip()
                r_codes = rub.get("assessment_codes") or []
            else:
                r_title = str(getattr(rub, "title", "") or "").strip()
                r_codes = getattr(rub, "assessment_codes", None) or []
            if not r_title:
                continue
            for rc in r_codes:
                rc_up = str(rc or "").strip().upper()
                if rc_up and rc_up not in rubric_by_code:
                    rubric_by_code[rc_up] = f"{r_title} (Rubric-evaluated)"

        def _resolve_clo_plan_cell(
            code_up: str,
            comp_name: str,
            co_id: str,
            is_aligned: bool,
        ) -> str:
            matched_cap = cap_by_code.get(code_up) or cap_by_name.get(_norm_comp_key(comp_name))
            if matched_cap and isinstance(matched_cap.get("clo_plans"), dict):
                raw_plan = _lookup_ci_dict(matched_cap["clo_plans"], co_id)
                if raw_plan is not None:
                    plan_str = str(raw_plan).strip()
                    if plan_str:
                        if plan_str.upper() == "N/A":
                            return "X" if is_aligned else "N/A"
                        return plan_str
            if is_aligned:
                if code_up in rubric_by_code:
                    return rubric_by_code[code_up]
                act_rec = act_by_code.get(code_up)
                if isinstance(act_rec, dict):
                    act_desc = str(act_rec.get("description") or "").strip()
                    if act_desc:
                        return act_desc
                return "X"
            return "N/A"

        def _format_row_label(a_type: str, code_up: str, name_str: str, wt_val: float) -> Tuple[str, str]:
            if a_type == "FA":
                wt_label = "100 (FA)"
                if re.search(r"\bformative\b", name_str, flags=re.I):
                    label = f"{code_up} - {name_str}" if code_up.lower() not in name_str.lower() else name_str
                else:
                    base = f"{code_up} - {name_str}" if code_up.lower() not in name_str.lower() else name_str
                    label = f"{base} [Formative: 100]"
            else:
                wt_str = f"{_format_num_clean(wt_val)}%"
                wt_label = wt_str
                has_pct = bool(re.search(r"\(\s*\d+(?:\.\d+)?\s*%\s*\)", name_str))
                base = f"{code_up} - {name_str}" if (code_up and code_up.lower() not in name_str.lower()) else name_str
                label = base if has_pct else f"{base} ({wt_str})"
            return label, wt_label

        rows: List[Dict[str, Any]] = []
        seen_codes: set = set()

        if categories:
            # Group by (assessment_type, assessment_code) preserving order
            grouped: Dict[Tuple[str, str], Dict[str, Any]] = {}
            order: List[Tuple[str, str]] = []
            for cat in categories:
                a_type = str(getattr(cat, "assessment_type", "") or "SA").strip().upper()
                a_code_probe = str(getattr(cat, "assessment_code", "") or "").strip().upper()
                if a_type.startswith("FORM") or a_type == "FA":
                    a_type = "FA"
                elif a_type.startswith("SUMM") or a_type == "SA":
                    a_type = "SA"
                else:
                    a_type = "FA" if a_code_probe.startswith("FA") else "SA"
                a_code = a_code_probe or ("FA" if a_type == "FA" else "SA")
                gkey = (a_type, a_code)
                if gkey not in grouped:
                    grouped[gkey] = {
                        "assessment_type": a_type,
                        "code": a_code,
                        "name": str(getattr(cat, "name", "") or a_code).strip(),
                        "weight_pct": float(getattr(cat, "weight_pct", 0.0) or 0.0),
                        "clo_set": set(),
                    }
                    order.append(gkey)
                else:
                    cur_w = float(grouped[gkey]["weight_pct"] or 0.0)
                    new_w = float(getattr(cat, "weight_pct", 0.0) or 0.0)
                    if new_w > cur_w:
                        grouped[gkey]["weight_pct"] = new_w

                for it in (getattr(cat, "items", None) or []):
                    raw_cp = getattr(it, "clo_points", None)
                    if isinstance(raw_cp, dict) and raw_cp:
                        for cid, pts in raw_cp.items():
                            try:
                                if float(pts) > 0:
                                    grouped[gkey]["clo_set"].add(str(cid).strip().upper())
                            except (TypeError, ValueError):
                                continue
                    else:
                        co_raw = str(getattr(it, "co_id", "") or "")
                        for tok in re.split(r"[,;/]+", co_raw):
                            cid = tok.split(":", 1)[0].strip().upper()
                            if cid:
                                grouped[gkey]["clo_set"].add(cid)

            for gkey in order:
                info = grouped[gkey]
                a_type = info["assessment_type"]
                code = info["code"]
                name = info["name"]
                wt = info["weight_pct"]
                seen_codes.add(code)

                # If course_assessment_plan has a richer custom component_name, prefer it
                cap_match = cap_by_code.get(code) or cap_by_name.get(_norm_comp_key(name))
                display_name = name
                if cap_match and str(cap_match.get("component_name") or "").strip():
                    display_name = str(cap_match["component_name"]).strip()
                    if wt <= 0 and cap_match.get("weight_pct"):
                        try:
                            wt = float(cap_match.get("weight_pct") or 0.0)
                        except (TypeError, ValueError):
                            pass

                label, wt_label = _format_row_label(a_type, code, display_name, wt)
                clo_aligned = {co.co_id: (co.co_id.upper() in info["clo_set"]) for co in outcomes}
                # Also mark aligned if syllabus course_assessment_plan explicitly declares non-N/A plan text
                clo_plans: Dict[str, str] = {}
                for co in outcomes:
                    cell_txt = _resolve_clo_plan_cell(code, display_name, co.co_id, clo_aligned.get(co.co_id, False))
                    clo_plans[co.co_id] = cell_txt
                    if cell_txt and cell_txt.upper() != "N/A":
                        clo_aligned[co.co_id] = True
                rows.append({
                    "assessment_type": a_type,
                    "code": code,
                    "label": label,
                    "weight_pct": 100.0 if a_type == "FA" else wt,
                    "weight_display": wt_label,
                    "clo_aligned": clo_aligned,
                    "clo_plans": clo_plans,
                    "custom_h": None,
                })

        # Append any declared course_assessment_plan rows not already in categories
        for crow in cap_ordered:
            c_code = str(crow.get("code") or "").strip().upper()
            if c_code and c_code in seen_codes:
                continue
            is_fa = c_code.startswith("FA") or str(crow.get("assessment_type") or "").strip().upper().startswith(("FA", "FORM"))
            a_type = "FA" if is_fa else "SA"
            c_name = str(crow.get("component_name") or c_code or ("Formative Assessment" if is_fa else "Summative Assessment")).strip()
            try:
                wt = float(crow.get("weight_pct") or 0.0)
            except (TypeError, ValueError):
                wt = 0.0
            label, wt_label = _format_row_label(a_type, c_code or a_type, c_name, wt)
            clo_plans_src = crow.get("clo_plans") if isinstance(crow.get("clo_plans"), dict) else {}
            clo_plans = {}
            clo_aligned = {}
            for co in outcomes:
                raw_p = _lookup_ci_dict(clo_plans_src, co.co_id)
                p_str = str(raw_p).strip() if raw_p is not None else ""
                if not p_str or p_str.upper() == "N/A":
                    clo_plans[co.co_id] = "N/A"
                    clo_aligned[co.co_id] = False
                else:
                    clo_plans[co.co_id] = p_str
                    clo_aligned[co.co_id] = True
            if c_code:
                seen_codes.add(c_code)
            rows.append({
                "assessment_type": a_type,
                "code": c_code or a_type,
                "label": label,
                "weight_pct": 100.0 if a_type == "FA" else wt,
                "weight_display": wt_label,
                "clo_aligned": clo_aligned,
                "clo_plans": clo_plans,
                "custom_h": None,
            })

        # Append any syllabus_assessment_activities rows not already represented
        for act in raw_acts:
            if not isinstance(act, dict):
                continue
            code = str(act.get("code") or "").strip().upper()
            if code and code in seen_codes:
                continue
            t_raw = str(act.get("type") or "").strip().lower()
            is_fa = t_raw.startswith("form") or code.startswith("FA")
            a_type = "FA" if is_fa else "SA"
            name = str(act.get("activity") or act.get("description") or code or ("Formative Assessment" if is_fa else "Summative Assessment")).strip()
            try:
                wt = float(act.get("weight_pct") or 0.0)
            except (TypeError, ValueError):
                wt = 0.0
            aligned_raw = str(act.get("clo_aligned") or "").upper()
            aligned_tokens = [tok.strip() for tok in re.split(r"[,;/]+", aligned_raw) if tok.strip()]
            clo_aligned = {
                co.co_id: (any(co.co_id.upper() == t or co.co_id.upper() in t for t in aligned_tokens) if aligned_tokens else False)
                for co in outcomes
            }
            clo_plans = {
                co.co_id: _resolve_clo_plan_cell(code or a_type, name, co.co_id, clo_aligned.get(co.co_id, False))
                for co in outcomes
            }
            label, wt_label = _format_row_label(a_type, code or a_type, name, wt)
            if code:
                seen_codes.add(code)
            rows.append({
                "assessment_type": a_type,
                "code": code or a_type,
                "label": label,
                "weight_pct": 100.0 if a_type == "FA" else wt,
                "weight_display": wt_label,
                "clo_aligned": clo_aligned,
                "clo_plans": clo_plans,
                "custom_h": None,
            })
        if rows:
            return rows

        # Final fallback from sa_rows
        for sa_r in sa_rows:
            wt = float(sa_r.get("weight_pct") or 0.0)
            sa_code = str(sa_r.get("sa_code") or "SA").upper()
            rows.append({
                "assessment_type": "SA",
                "code": sa_code,
                "label": sa_r["label"],
                "weight_pct": wt,
                "weight_display": f"{_format_num_clean(wt)}%",
                "clo_aligned": dict(sa_r.get("clo_aligned") or {}),
                "clo_plans": {
                    co.co_id: _resolve_clo_plan_cell(sa_code, sa_r["label"], co.co_id, bool((sa_r.get("clo_aligned") or {}).get(co.co_id)))
                    for co in outcomes
                },
                "custom_h": None,
            })
        return rows

    # Standalone mode: preserve original Table 1 behavior
    cap_data = meta.course_assessment_plan if getattr(meta, "course_assessment_plan", None) else []
    if cap_data:
        return [
            {
                "assessment_type": "SA",
                "code": str(r.get("code") or "SA").upper(),
                "label": r.get("component_name") or r.get("code") or "Summative Assessment",
                "clo_plans": r.get("clo_plans") or {},
                "weight_pct": float(r.get("weight_pct") or 0.0),
                "weight_display": f"{_format_num_clean(float(r.get('weight_pct') or 0.0))}%",
                "custom_h": float(r.get("block_height") or 0.0) if r.get("block_height") else None,
            }
            for r in cap_data
            if not str(r.get("code") or "").upper().startswith("FA")
        ]
    return [
        {
            "assessment_type": "SA",
            "code": str(sa_r.get("sa_code") or "SA").upper(),
            "label": sa_r["label"],
            "clo_plans": {
                co.co_id: (DEFAULT_ASSESSMENT_PLAN_CELL_TEXT if sa_r["clo_aligned"].get(co.co_id, True) else "")
                for co in outcomes
            },
            "weight_pct": sa_r["weight_pct"],
            "weight_display": f"{_format_num_clean(float(sa_r.get('weight_pct') or 0.0))}%",
            "custom_h": None,
        }
        for sa_r in sa_rows
    ]


def _apply_outer_box_border(
    ws: Any,
    min_col: int,
    min_row: int,
    max_col: int,
    max_row: int,
    side: Side,
    fill: Optional[PatternFill] = None,
    font: Optional[Font] = None,
) -> None:
    """Applies an outer border around a cell range (cleanly matching merged controlled-form boxes)."""
    for r in range(min_row, max_row + 1):
        for c in range(min_col, max_col + 1):
            cell = ws.cell(row=r, column=c)
            cell.border = Border(
                left=side if c == min_col else None,
                right=side if c == max_col else None,
                top=side if r == min_row else None,
                bottom=side if r == max_row else None,
            )
            if fill is not None:
                cell.fill = fill
            if font is not None:
                cell.font = font


def _fill_white_spacer_row(ws: Any, row_idx: int, max_col: int, height: float = 15.75) -> None:
    """Formats a blank white spacer row with explicit RGB black font and thin white borders."""
    ws.row_dimensions[row_idx].height = height
    font_blk = Font(name="Arial", size=10, bold=False, color="000000")
    for c in range(1, max_col + 1):
        cell = ws.cell(row=row_idx, column=c)
        cell.fill = FILL_WHITE
        cell.border = THIN_WHITE_BORDER
        cell.font = font_blk


def _clean_opt_text(val: Any) -> Optional[str]:
    """Sanitizes optional user text, returning None when empty/whitespace."""
    s = _safe_excel_text(val).strip()
    return s if s else None


def _is_blank_or_na_plan(val: Any) -> bool:
    if val is None:
        return True
    s = str(val).strip()
    return not s or s.upper() == "N/A" or s in ("—", "–", "-")


def _format_component_label_clean(name: str, weight_pct: float) -> str:
    """Ensures component label includes weight suffix '(xx%)' when weight > 0 and not already present."""
    clean_name = str(name or "").strip()
    if not clean_name:
        return ""
    if weight_pct > 0 and not re.search(r"\(\s*\d+(?:\.\d+)?\s*%\s*\)", clean_name):
        return f"{clean_name} ({_format_num_clean(weight_pct)}%)"
    return clean_name


def _is_formative_entry(code: Any = "", assessment_type: Any = "") -> bool:
    c_up = str(code or "").strip().upper()
    t_up = str(assessment_type or "").strip().upper()
    return c_up.startswith("FA") or t_up.startswith("FA") or t_up.startswith("FORM")


def _extract_embedded_plan_rows(
    blueprint: SyllabusBlueprint,
    doc: Dict[str, Any],
    bp_dict: Dict[str, Any],
    outcomes: List[Any],
    eval_rows: List[Dict[str, Any]],
    clo_report_payload: Optional[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    Single-source-of-truth Table 1 rows for verbatim embedded Sheet 2 (strictly summative):
      1. `clo_report_payload['course_assessment_plan']` if provided and non-empty
      2. Else `bp_dict['metadata']['course_assessment_plan']` / `doc['course_assessment_plan']` / `meta.course_assessment_plan`
      3. Else summative rows from `eval_rows` / `clo_narrative_engine.compute_clo_metrics(bp_dict)`
    """
    payload = clo_report_payload if isinstance(clo_report_payload, dict) else {}
    bp_meta = bp_dict.get("metadata") if isinstance(bp_dict.get("metadata"), dict) else {}
    doc_meta = doc.get("meta") if isinstance(doc.get("meta"), dict) else {}
    obj_meta = getattr(blueprint, "metadata", None)

    cap_source: Optional[List[Any]] = None
    for cand in (
        payload.get("course_assessment_plan"),
        bp_meta.get("course_assessment_plan"),
        doc.get("course_assessment_plan"),
        doc_meta.get("course_assessment_plan"),
        getattr(obj_meta, "course_assessment_plan", None) if obj_meta is not None else None,
    ):
        if isinstance(cand, list) and cand:
            filtered = [
                r for r in cand
                if isinstance(r, dict) and not _is_formative_entry(r.get("code"), r.get("assessment_type") or r.get("type"))
            ]
            if filtered:
                cap_source = filtered
                break

    rows: List[Dict[str, Any]] = []
    if cap_source:
        for r in cap_source:
            code = str(r.get("code") or r.get("sa_code") or "").strip().upper()
            try:
                wt = float(r.get("weight_pct") or 0.0)
            except (TypeError, ValueError):
                wt = 0.0
            raw_name = str(r.get("component_name") or r.get("label") or r.get("name") or code).strip()
            label = _format_component_label_clean(raw_name, wt)
            raw_plans = r.get("clo_plans") if isinstance(r.get("clo_plans"), dict) else {}
            clo_plans: Dict[str, Optional[str]] = {}
            for co in outcomes:
                p_val = _lookup_ci_dict(raw_plans, co.co_id)
                if _is_blank_or_na_plan(p_val):
                    clo_plans[co.co_id] = None
                else:
                    clo_plans[co.co_id] = str(p_val).strip()
            if label or any(v is not None for v in clo_plans.values()):
                rows.append({"code": code, "label": label, "weight_pct": wt, "clo_plans": clo_plans})
        if rows:
            return rows

    # Fallback: summative rows from eval_rows (respect explicit empty sa_rows in payload)
    src_sa_rows = eval_rows
    if not src_sa_rows and not ("sa_rows" in payload and isinstance(payload.get("sa_rows"), list)):
        try:
            import clo_narrative_engine
            _, comp_sa_rows, _ = clo_narrative_engine.compute_clo_metrics(bp_dict)
            if isinstance(comp_sa_rows, list) and comp_sa_rows:
                src_sa_rows = comp_sa_rows
        except Exception:
            src_sa_rows = []

    for sr in src_sa_rows:
        if not isinstance(sr, dict):
            continue
        code = str(sr.get("sa_code") or sr.get("code") or "").strip().upper()
        if _is_formative_entry(code, sr.get("assessment_type") or sr.get("type")):
            continue
        try:
            wt = float(sr.get("weight_pct") or 0.0)
        except (TypeError, ValueError):
            wt = 0.0
        raw_name = str(sr.get("label") or sr.get("component_name") or sr.get("name") or code).strip()
        label = _format_component_label_clean(raw_name, wt)
        raw_plans = sr.get("clo_plans") if isinstance(sr.get("clo_plans"), dict) else {}
        clo_aligned = sr.get("clo_aligned") if isinstance(sr.get("clo_aligned"), dict) else {}
        clo_plans = {}
        for co in outcomes:
            p_val = _lookup_ci_dict(raw_plans, co.co_id)
            if not _is_blank_or_na_plan(p_val):
                clo_plans[co.co_id] = str(p_val).strip()
            elif bool(_lookup_ci_dict(clo_aligned, co.co_id)):
                clo_plans[co.co_id] = DEFAULT_ASSESSMENT_PLAN_CELL_TEXT
            else:
                clo_plans[co.co_id] = None
        if label or any(v is not None for v in clo_plans.values()):
            rows.append({"code": code, "label": label, "weight_pct": wt, "clo_plans": clo_plans})
    return rows


def _format_submission_date_only(raw_ts: Any) -> str:
    """Formats a timestamp or date string cleanly without 'Date:' prefix, returning '' if absent."""
    if not raw_ts:
        return ""
    s = str(raw_ts).strip()
    if not s:
        return ""
    if s.lower().startswith("date:"):
        s = s[5:].strip()
        if not s:
            return ""
    try:
        import time_utils
        fmt = time_utils.format_pst(s, "%B %d, %Y")
        if fmt:
            return fmt
    except Exception:
        pass
    return _safe_excel_text(s, escape_formula=False).strip()


def _resolve_verbatim_signatories(
    doc: Dict[str, Any],
    meta: Any,
    faculty_name: str,
    superior_sig: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Resolves signatory names, e-signatures, approval state, and dates strictly for
    embedded verbatim Sheet 2. NEVER fabricates today's date when unsubmitted/unapproved.
    """
    sig_info = _resolve_clo_signatories(doc, meta, faculty_name)
    raw_clo_wf = doc.get("clo_report_workflow")
    clo_wf = raw_clo_wf if isinstance(raw_clo_wf, dict) else None
    doc_meta = doc.get("meta") if isinstance(doc.get("meta"), dict) else {}

    # Strict check for formal approval of CLO Report
    clo_is_approved = bool(
        (isinstance(superior_sig, dict) and superior_sig.get("clo_is_approved"))
        or (
            clo_wf is not None
            and (
                str(clo_wf.get("status") or "").strip().lower() == "approved"
                or clo_wf.get("approved") is True
            )
        )
    )
    if isinstance(superior_sig, dict) and "clo_is_approved" in superior_sig:
        clo_is_approved = bool(superior_sig.get("clo_is_approved"))

    # Faculty printed name (None if blank — never invent placeholder "FACULTY")
    fac_name_cand = ""
    if isinstance(superior_sig, dict) and str(superior_sig.get("faculty_name") or "").strip():
        fac_name_cand = str(superior_sig["faculty_name"]).strip()
    elif faculty_name:
        fac_name_cand = faculty_name
    elif clo_wf is not None:
        for s in reversed(clo_wf.get("signatures") or []):
            if not isinstance(s, dict):
                continue
            rk = str(s.get("role_key") or "").strip().lower()
            step = str(s.get("step") or "").strip().lower()
            rname = str(s.get("role") or "").strip().lower()
            if rk == "faculty" or step == "faculty_submission" or "faculty" in rname:
                fac_name_cand = str(s.get("name") or s.get("full_name") or "").strip()
                if fac_name_cand:
                    break
    if fac_name_cand.upper() == "FACULTY":
        fac_name_cand = ""
    fac_display = _clean_opt_text(fac_name_cand.upper() if fac_name_cand else "")

    # Faculty e-signature (optional if present)
    fac_sig_data = ""
    if isinstance(superior_sig, dict):
        fac_sig_data = str(superior_sig.get("faculty_sig_data") or "").strip()
    if not fac_sig_data:
        fac_sig_data = str(sig_info.get("faculty_sig_data") or "").strip()

    # Faculty submission date: ONLY when clo_report_workflow shows an actual submission timestamp
    fac_ts = None
    if clo_wf is not None:
        for s in reversed(clo_wf.get("signatures") or []):
            if not isinstance(s, dict):
                continue
            rk = str(s.get("role_key") or "").strip().lower()
            step = str(s.get("step") or "").strip().lower()
            rname = str(s.get("role") or "").strip().lower()
            if rk == "faculty" or step == "faculty_submission" or "faculty" in rname:
                fac_ts = s.get("signed_at")
                if fac_ts:
                    break
        if not fac_ts:
            fac_ts = clo_wf.get("submitted_at")
    fac_date_clean = _format_submission_date_only(fac_ts)

    # Reviewer printed name (None if blank — never invent placeholder "PROGRAM HEAD")
    rev_name_cand = ""
    if isinstance(superior_sig, dict) and str(superior_sig.get("name") or "").strip():
        rev_name_cand = str(superior_sig["name"]).strip()
    else:
        cand = str(sig_info.get("reviewer_name") or "").strip()
        if cand.upper() != "PROGRAM HEAD":
            rev_name_cand = cand
        if not rev_name_cand:
            rev_name_cand = str(
                doc.get("program_head")
                or doc_meta.get("program_head")
                or getattr(meta, "program_head", "")
                or ""
            ).strip()
    if rev_name_cand.upper() == "PROGRAM HEAD":
        rev_name_cand = ""
    rev_display = _clean_opt_text(rev_name_cand.upper() if rev_name_cand else "")

    # Reviewer e-sig, date, remarks: STRICTLY gated on clo_is_approved
    rev_sig_data = ""
    rev_date_clean = ""
    reviewer_remarks = ""
    if clo_is_approved:
        if isinstance(superior_sig, dict):
            rev_sig_data = str(superior_sig.get("clo_sig_data") or "").strip()
            rev_date_clean = _format_submission_date_only(superior_sig.get("clo_date_str"))
            reviewer_remarks = str(superior_sig.get("clo_remarks") or superior_sig.get("remarks") or "").strip()
        if not rev_sig_data:
            rev_sig_data = str(sig_info.get("reviewer_sig_data") or "").strip()
        if not rev_date_clean:
            rev_date_clean = _format_submission_date_only(sig_info.get("reviewer_date_str"))
        if not reviewer_remarks:
            reviewer_remarks = str(sig_info.get("reviewer_remarks") or "").strip()

    return {
        "clo_is_approved": clo_is_approved,
        "fac_name": fac_display,
        "fac_sig_data": fac_sig_data,
        "fac_date_text": f"Date: {fac_date_clean}" if fac_date_clean else _MID10_FAC_DATE_BLANK,
        "rev_name": rev_display,
        "rev_sig_data": rev_sig_data,
        "rev_date_text": (
            f"Date: {rev_date_clean}" if (clo_is_approved and rev_date_clean) else _MID10_REV_DATE_BLANK
        ),
        "reviewer_remarks": _safe_excel_text(reviewer_remarks, escape_formula=False).strip() if (clo_is_approved and reviewer_remarks) else "",
    }


def _collect_actions_needed_left_text(
    bp_dict: Dict[str, Any],
    outcomes: List[Any],
    clo_report_payload: Optional[Dict[str, Any]],
) -> str:
    """
    Collects live in-app CLO Report actions/remarks for the left 'Actions Needed:' box.
    Returns bare 'Actions Needed:' when empty.
    """
    payload = clo_report_payload if isinstance(clo_report_payload, dict) else {}
    merged_rep = bp_dict.get("clo_report") if isinstance(bp_dict.get("clo_report"), dict) else {}
    payload_rep = payload.get("clo_report") if isinstance(payload.get("clo_report"), dict) else {}

    lines: List[str] = []
    seen_norm = set()

    def _add_line(label: str, text: Any) -> None:
        raw = str(text or "").strip()
        if not raw:
            return
        safe_txt = _safe_excel_text(raw, escape_formula=False).strip()
        if not safe_txt:
            return
        norm_key = re.sub(r"\s+", " ", f"{label}:{safe_txt}").lower()
        if norm_key in seen_norm:
            return
        seen_norm.add(norm_key)
        lines.append(f"• {label}: {safe_txt}" if label else f"• {safe_txt}")

    # 1. If clo_report_payload was NOT supplied, also consult failed-CLO resolver read-only
    if not clo_report_payload:
        try:
            import clo_narrative_engine
            for cid, txt in (clo_narrative_engine.resolve_failed_clo_actions_for_export(bp_dict) or []):
                _add_line(str(cid).strip().upper(), txt)
        except Exception:
            pass

    # 2. Any populated action_taken_by_clo / actions_needed_by_clo from payload or merged blueprint
    co_order = [str(getattr(co, "co_id", "") or "").strip().upper() for co in outcomes if getattr(co, "co_id", None)]
    for rep_src in (payload_rep, merged_rep):
        if not isinstance(rep_src, dict):
            continue
        for rk in ("action_taken_by_clo", "actions_needed_by_clo"):
            mp = rep_src.get(rk)
            if not isinstance(mp, dict):
                continue
            keys_ordered = list(co_order) + [str(k).strip().upper() for k in mp.keys() if str(k).strip().upper() not in co_order]
            for ku in keys_ordered:
                val = _lookup_ci_dict(mp, ku)
                if val and str(val).strip():
                    _add_line(ku, val)

    # Also include saved remarks_by_clo ONLY when no action lines exist and payload has remarks
    if not lines:
        for rep_src in (payload_rep, merged_rep):
            if not isinstance(rep_src, dict):
                continue
            rem_map = rep_src.get("remarks_by_clo")
            if isinstance(rem_map, dict):
                keys_ordered = list(co_order) + [str(k).strip().upper() for k in rem_map.keys() if str(k).strip().upper() not in co_order]
                for ku in keys_ordered:
                    val = _lookup_ci_dict(rem_map, ku)
                    if val and str(val).strip():
                        _add_line(ku, val)
            if not lines and str(rep_src.get("general_remarks") or "").strip():
                _add_line("", rep_src["general_remarks"])

    if not lines:
        return "Actions Needed:"
    return "Actions Needed:\n" + "\n".join(lines)


def _append_embedded_mid10_verbatim_worksheet(
    wb: openpyxl.Workbook,
    blueprint: SyllabusBlueprint,
    doc: Dict[str, Any],
    sheet_title: str,
    class_record_sheet_name: str,
    cr_clo_context: Optional[Dict[str, Any]] = None,
    superior_sig: Optional[Dict[str, Any]] = None,
    cr_workflow: Optional[Dict[str, Any]] = None,
    clo_report_payload: Optional[Dict[str, Any]] = None,
):
    """
    Appends Sheet 2 ('CLO Report (FM-USeP-MID-10)') as a strict 1:1 verbatim
    controlled-form replica of samples/FM-USeP-MID-10 Course Learning Outcome
    Evaluation Result.xlsx.
    """
    meta = blueprint.metadata
    doc_meta = doc.get("meta") if isinstance(doc.get("meta"), dict) else {}
    bp_dict = _build_readonly_bp_dict(blueprint, doc)
    payload = clo_report_payload if isinstance(clo_report_payload, dict) else {}

    # Merge payload clo_report into read-only bp_dict if present
    if isinstance(payload.get("clo_report"), dict) and payload["clo_report"]:
        bp_rep = bp_dict.setdefault("clo_report", {})
        for rk in ("remarks_by_clo", "actions_needed_by_clo", "action_taken_by_clo", "action_plans_by_clo"):
            p_map = payload["clo_report"].get(rk)
            if isinstance(p_map, dict) and p_map:
                tgt = bp_rep.setdefault(rk, {})
                for k, v in p_map.items():
                    ku = str(k or "").strip().upper()
                    if ku and v not in (None, ""):
                        tgt[ku] = copy.deepcopy(v)
        if not bp_rep.get("general_remarks") and str(payload["clo_report"].get("general_remarks") or "").strip():
            bp_rep["general_remarks"] = str(payload["clo_report"]["general_remarks"]).strip()

    outcomes = list(blueprint.course_outcomes or [])
    n_clo_cols = max(5, len(outcomes))
    last_col_idx = 2 + n_clo_cols
    last_col_let = get_column_letter(last_col_idx)
    ctrl_lbl_idx = last_col_idx - 1
    ctrl_lbl_let = get_column_letter(ctrl_lbl_idx)
    addr_end_idx = last_col_idx - 2
    addr_end_let = get_column_letter(addr_end_idx)

    clo_headers = [
        str(getattr(co, "co_id", "") or f"CLO{i + 1}").strip().upper()
        for i, co in enumerate(outcomes)
    ]
    for extra_i in range(len(clo_headers), n_clo_cols):
        clo_headers.append(f"CLO{extra_i + 1}")

    safe_title = _safe_sheet_title(sheet_title, wb=wb)
    ws = wb.create_sheet(title=safe_title)
    ws.views.sheetView[0].tabSelected = False
    ws.views.sheetView[0].showGridLines = True

    # 1. Exact Column Widths (A..G exact sample; extra CLO cols > G get 16.5)
    for c_i in range(1, last_col_idx + 1):
        let = get_column_letter(c_i)
        ws.column_dimensions[let].width = _MID10_SAMPLE_WIDTHS.get(let, 16.5)

    # Normalize cr_clo_context
    ctx = cr_clo_context if isinstance(cr_clo_context, dict) else None
    first_row = int((ctx or {}).get("first_row", 18) or 18)
    last_row = int(
        (ctx or {}).get("last_row", first_row - 1)
        if (ctx and ctx.get("last_row") is not None)
        else (first_row - 1)
    )
    passing_pct_val = float((ctx or {}).get("passing_pct", getattr(meta, "passing_percentage", 75.0) or 75.0))
    passing_str = _format_num_clean(passing_pct_val)

    norm_sa_col_map: Dict[Tuple[str, str], str] = {}
    for k, col_let in ((ctx or {}).get("sa_clo_col_map") or {}).items():
        if isinstance(k, (tuple, list)) and len(k) == 2 and col_let:
            norm_sa_col_map[(str(k[0]).strip().upper(), str(k[1]).strip().upper())] = str(col_let).strip().upper()
    quoted_cr_sheet = _quote_sheet_name(class_record_sheet_name)

    # Single-source-of-truth eval_rows (Table 2) & clo_metrics lookup
    if "sa_rows" in payload and isinstance(payload.get("sa_rows"), list):
        eval_rows = [r for r in payload["sa_rows"] if isinstance(r, dict) and not _is_formative_entry(r.get("sa_code") or r.get("code"), r.get("assessment_type") or r.get("type"))]
    else:
        eval_rows, _ = _compute_clo_report_metrics(blueprint)
        eval_rows = [r for r in (eval_rows or []) if isinstance(r, dict)]

    clo_metrics_by_id: Dict[str, Dict[str, Any]] = {}
    if isinstance(payload.get("clo_metrics"), list):
        for m_item in payload["clo_metrics"]:
            if isinstance(m_item, dict):
                mk = str(m_item.get("co_id") or "").strip().upper()
                if mk:
                    clo_metrics_by_id[mk] = m_item

    plan_rows = _extract_embedded_plan_rows(
        blueprint=blueprint,
        doc=doc,
        bp_dict=bp_dict,
        outcomes=outcomes,
        eval_rows=eval_rows,
        clo_report_payload=payload,
    )

    # 2. Controlled Header & Document Control Box (Rows 1-8)
    _fill_white_spacer_row(ws, 1, last_col_idx, height=15.75)
    for r in range(2, 7):
        ws.row_dimensions[r].height = 18.75

    ws.merge_cells("A2:A6")
    _apply_outer_box_border(
        ws, 1, 2, 1, 6, THIN_BORDER_SIDE, fill=FILL_WHITE,
        font=Font(name="Arial", size=9, bold=False, color="000000"),
    )
    logo_bytes = _extract_mid10_logo_bytes(max_px=160)
    if logo_bytes:
        try:
            img = Image(io.BytesIO(logo_bytes))
            anchor = OneCellAnchor(
                _from=AnchorMarker(col=0, row=1, colOff=161925, rowOff=19050),
                ext=XDRPositiveSize2D(1104900, 1104900),
            )
            ws.add_image(img, anchor)
        except Exception:
            pass

    ws.merge_cells(f"B2:{addr_end_let}6")
    _apply_outer_box_border(
        ws, 2, 2, addr_end_idx, 6, THIN_BORDER_SIDE, fill=FILL_WHITE,
        font=Font(name="Arial", size=9, bold=False, color="000000"),
    )
    c_addr = ws["B2"]
    c_addr.value = _MID10_HEADER_ADDRESS
    c_addr.font = Font(name="Arial", size=9, bold=False, color="000000")
    c_addr.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    doc_ctrl_rows = [
        ("Form No.", "FM-USeP-MID-10", None),
        ("Issue Status", "01", None),
        ("Revision No.", "00", None),
        ("Date Effective", datetime.datetime(2026, 8, 18, 0, 0), "d mmmm yyyy"),
        ("Approved by", "President", None),
    ]
    for idx, (lbl, val, num_fmt) in enumerate(doc_ctrl_rows):
        r = 2 + idx
        c_l = ws.cell(row=r, column=ctrl_lbl_idx, value=lbl)
        c_v = ws.cell(row=r, column=last_col_idx, value=val)
        for c_item in (c_l, c_v):
            c_item.font = Font(name="Arial", size=9, bold=False, color="000000")
            c_item.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
            c_item.fill = FILL_WHITE
            c_item.border = THIN_BOX_BORDER
        if num_fmt:
            c_v.number_format = num_fmt

    ws.row_dimensions[7].height = 30.0
    ws.merge_cells(f"A7:{last_col_let}7")
    _apply_outer_box_border(
        ws, 1, 7, last_col_idx, 7, THIN_BORDER_SIDE, fill=FILL_WHITE,
        font=Font(name="Arial", size=14, bold=True, color="000000"),
    )
    c_title = ws["A7"]
    c_title.value = "COURSE LEARNING OUTCOME EVALUATION RESULT"
    c_title.font = Font(name="Arial", size=14, bold=True, color="000000")
    c_title.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    _fill_white_spacer_row(ws, 8, last_col_idx, height=15.75)

    # 3. Exact 5 Controlled Metadata Rows (Rows 9-13)
    faculty_name = str(doc.get("faculty_name") or doc_meta.get("faculty_name") or getattr(meta, "faculty_name", "") or "").strip()
    if faculty_name.isupper():
        faculty_name = faculty_name.title()

    course_code = str(doc.get("course_code") or doc_meta.get("course_code") or getattr(meta, "course_code", "") or "").strip()
    course_title = str(doc.get("course_title") or doc_meta.get("course_title") or getattr(meta, "course_title", "") or "").strip()
    if course_code and course_title.upper().startswith(course_code.upper()):
        course_title = re.sub(r"^" + re.escape(course_code) + r"\s*[-–:]?\s*", "", course_title, flags=re.I).strip()
    course_desc = re.sub(
        r"\s+",
        " ",
        str(doc.get("course_description") or doc_meta.get("course_description") or getattr(meta, "course_description", "") or "").strip(),
    )
    credit_units_raw = str(doc.get("credit_units") or doc_meta.get("credit_units") or getattr(meta, "credit_units", "") or "").strip()
    units_short = _format_units_short(credit_units_raw) if credit_units_raw else ""

    code_title_part = f"{course_code} - {course_title}" if (course_code and course_title) else (course_code or course_title)
    course_info_parts = [p for p in (code_title_part, course_desc) if p]
    course_line = ", ".join(course_info_parts)
    if units_short:
        course_line = f"{course_line} ({units_short})" if course_line else units_short

    semester_ay = str(doc.get("semester_ay") or doc_meta.get("semester_ay") or getattr(meta, "semester_ay", "") or "").strip()

    raw_prog_code = str(getattr(meta, "program_code", "") or doc.get("program_code") or doc_meta.get("program_code") or "").strip()
    raw_prog_name = str(
        doc.get("program_name")
        or doc_meta.get("program_name")
        or getattr(meta, "program_name", "")
        or doc.get("department")
        or getattr(meta, "department", "")
        or ""
    ).strip()
    program_str = _resolve_degree_program(meta, doc) if (raw_prog_code or raw_prog_name) else ""

    academic_unit_str = str(
        doc.get("academic_unit")
        or doc_meta.get("academic_unit")
        or getattr(meta, "academic_unit", "")
        or doc.get("college")
        or doc_meta.get("college")
        or getattr(meta, "college", "")
        or ""
    ).strip()
    if academic_unit_str.upper() == "COLLEGE OF ENGINEERING":
        academic_unit_str = "College of Engineering"

    meta_val_width_chars = max(
        35,
        int(sum(float(ws.column_dimensions[get_column_letter(c)].width or 15.0) for c in range(3, last_col_idx)) * 1.05),
    )
    meta_rows = [
        ("Name of Faculty:", faculty_name),
        ("Course Title, Description and Units:", course_line),
        ("Semester and Academic Year:", semester_ay),
        ("Program:", program_str),
        ("Academic Unit:", academic_unit_str),
    ]
    for idx, (lbl, val_str) in enumerate(meta_rows):
        r = 9 + idx
        ws.merge_cells(f"A{r}:B{r}")
        _apply_outer_box_border(
            ws, 1, r, 2, r, THIN_WHITE_SIDE, fill=FILL_WHITE,
            font=Font(name="Arial", size=10, bold=True, color="000000"),
        )
        c_lbl = ws.cell(row=r, column=1, value=lbl)
        c_lbl.font = Font(name="Arial", size=10, bold=True, color="000000")
        c_lbl.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

        ws.merge_cells(f"C{r}:{ctrl_lbl_let}{r}")
        _apply_outer_box_border(
            ws, 3, r, ctrl_lbl_idx, r, THIN_GRAY_SIDE, fill=FILL_WHITE,
            font=Font(name="Arial", size=10, bold=False, color="000000"),
        )
        clean_val = _clean_opt_text(val_str)
        c_val = ws.cell(row=r, column=3, value=clean_val)
        c_val.font = Font(name="Arial", size=10, bold=False, color="000000")
        c_val.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

        # Keep rightmost column blank white (matching sample C9:F9..C13:F13)
        c_blank = ws.cell(row=r, column=last_col_idx, value=None)
        c_blank.fill = FILL_WHITE
        c_blank.border = THIN_WHITE_BORDER
        c_blank.font = Font(name="Arial", size=10, bold=False, color="000000")

        est_lines = _estimate_text_lines(clean_val or "", col_chars=meta_val_width_chars)
        ws.row_dimensions[r].height = max(19.5, est_lines * 13.5 + 5.0) if est_lines > 1 else 19.5

    _fill_white_spacer_row(ws, 14, last_col_idx, height=15.75)

    # 4. Table 1 — Exact Controlled Course Assessment Plan (Gold OBTL, Rows 15+)
    ws.row_dimensions[15].height = 15.75
    ws.merge_cells(f"A15:{last_col_let}15")
    _apply_outer_box_border(
        ws, 1, 15, last_col_idx, 15, THIN_WHITE_SIDE, fill=FILL_WHITE,
        font=Font(name="Arial", size=10, bold=True, color="000000"),
    )
    c_t1_title = ws["A15"]
    c_t1_title.value = "SAMPLE COURSE ASSESSMENT PLAN (As declared in the Syllabus)"
    c_t1_title.font = Font(name="Arial", size=10, bold=True, color="000000")
    c_t1_title.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    ws.row_dimensions[16].height = 15.75
    ws.row_dimensions[17].height = 15.75

    ws.merge_cells("A16:B17")
    _apply_outer_box_border(
        ws, 1, 16, 2, 17, THIN_GRAY_SIDE, fill=FILL_CAP_HDR_LIGHT,
        font=Font(name="Arial", size=10, bold=True, color="000000"),
    )
    c_t1_h1 = ws["A16"]
    c_t1_h1.value = "Assessment Component"
    c_t1_h1.font = Font(name="Arial", size=10, bold=True, color="000000")
    c_t1_h1.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

    ws.merge_cells(f"C16:{last_col_let}16")
    _apply_outer_box_border(
        ws, 3, 16, last_col_idx, 16, THIN_GRAY_SIDE, fill=FILL_CAP_HDR_DARK,
        font=Font(name="Arial", size=10, bold=True, color="000000"),
    )
    c_t1_h2 = ws["C16"]
    c_t1_h2.value = "Course Assessment Plan"
    c_t1_h2.font = Font(name="Arial", size=10, bold=True, color="000000")
    c_t1_h2.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for c_i, clo_lbl in enumerate(clo_headers):
        cell_clo = ws.cell(row=17, column=3 + c_i, value=_safe_excel_text(clo_lbl))
        cell_clo.font = Font(name="Arial", size=10, bold=True, color="000000")
        cell_clo.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell_clo.fill = FILL_CAP_HDR_LIGHT
        cell_clo.border = THIN_GRAY_BORDER

    cur_row = 18
    n_plan_grid = max(4, len(plan_rows))
    for i in range(n_plan_grid):
        ws.merge_cells(f"A{cur_row}:B{cur_row}")
        _apply_outer_box_border(
            ws, 1, cur_row, 2, cur_row, THIN_GRAY_SIDE, fill=FILL_CAP_DATA,
            font=Font(name="Arial", size=10, bold=True, color="000000"),
        )
        pr = plan_rows[i] if i < len(plan_rows) else None
        lbl_val = _clean_opt_text(pr["label"]) if pr else None
        c_comp = ws.cell(row=cur_row, column=1, value=lbl_val)
        c_comp.font = Font(name="Arial", size=10, bold=True, color="000000")
        c_comp.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

        max_lines = _estimate_text_lines(lbl_val or "", col_chars=30) if lbl_val else 1
        for c_i in range(n_clo_cols):
            col_num = 3 + c_i
            cell_val: Optional[str] = None
            if pr and c_i < len(outcomes):
                co = outcomes[c_i]
                raw_p = _lookup_ci_dict(pr.get("clo_plans") or {}, co.co_id)
                if not _is_blank_or_na_plan(raw_p):
                    cell_val = _clean_opt_text(raw_p)
            c_plan = ws.cell(row=cur_row, column=col_num, value=cell_val)
            c_plan.font = Font(name="Arial", size=10, bold=False, color="000000")
            c_plan.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            c_plan.fill = FILL_CAP_DATA
            c_plan.border = THIN_GRAY_BORDER
            if cell_val:
                col_w = float(ws.column_dimensions[get_column_letter(col_num)].width or 15.5)
                n_l = _estimate_text_lines(cell_val, col_chars=max(10, int(col_w * 0.95)))
                if n_l > max_lines:
                    max_lines = n_l

        ws.row_dimensions[cur_row].height = 27.75 if max_lines <= 2 else max(27.75, max_lines * 13.0 + 4.0)
        cur_row += 1

    _fill_white_spacer_row(ws, cur_row, last_col_idx, height=15.75)
    cur_row += 1

    # 5. Table 2 — Exact Controlled Course Learning Outcome Evaluation Result (Green OBTL)
    t2_title_row = cur_row
    ws.row_dimensions[t2_title_row].height = 15.75
    ws.merge_cells(f"A{t2_title_row}:{last_col_let}{t2_title_row}")
    _apply_outer_box_border(
        ws, 1, t2_title_row, last_col_idx, t2_title_row, THIN_WHITE_SIDE, fill=FILL_WHITE,
        font=Font(name="Arial", size=10, bold=True, color="000000"),
    )
    c_t2_title = ws.cell(row=t2_title_row, column=1, value="SAMPLE COURSE LEARNING OUTCOME EVALUATION RESULT (Based on Class Record)")
    c_t2_title.font = Font(name="Arial", size=10, bold=True, color="000000")
    c_t2_title.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    cur_row += 1
    t2_h1_row = cur_row
    t2_h2_row = cur_row + 1
    ws.row_dimensions[t2_h1_row].height = 15.75
    ws.row_dimensions[t2_h2_row].height = 15.75

    ws.merge_cells(f"A{t2_h1_row}:B{t2_h2_row}")
    _apply_outer_box_border(
        ws, 1, t2_h1_row, 2, t2_h2_row, THIN_GRAY_SIDE, fill=FILL_EVAL_HDR_LIGHT,
        font=Font(name="Arial", size=10, bold=True, color="000000"),
    )
    c_t2_h1 = ws.cell(row=t2_h1_row, column=1, value="Assessment Component")
    c_t2_h1.font = Font(name="Arial", size=10, bold=True, color="000000")
    c_t2_h1.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

    ws.merge_cells(f"C{t2_h1_row}:{last_col_let}{t2_h1_row}")
    _apply_outer_box_border(
        ws, 3, t2_h1_row, last_col_idx, t2_h1_row, THIN_GRAY_SIDE, fill=FILL_EVAL_HDR_DARK,
        font=Font(name="Arial", size=10, bold=True, color="000000"),
    )
    c_t2_h2 = ws.cell(row=t2_h1_row, column=3, value="Course Assessment Plan")
    c_t2_h2.font = Font(name="Arial", size=10, bold=True, color="000000")
    c_t2_h2.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for c_i, clo_lbl in enumerate(clo_headers):
        cell_clo = ws.cell(row=t2_h2_row, column=3 + c_i, value=_safe_excel_text(clo_lbl))
        cell_clo.font = Font(name="Arial", size=10, bold=True, color="000000")
        cell_clo.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell_clo.fill = FILL_EVAL_HDR_LIGHT
        cell_clo.border = THIN_GRAY_BORDER

    cur_row += 2
    n_eval_grid = max(4, len(eval_rows))
    clo_aligned_rows: Dict[str, List[Tuple[int, float]]] = {co.co_id: [] for co in outcomes}
    has_students = (last_row >= first_row) if ctx is not None else bool(getattr(blueprint, "students", None))

    for i in range(n_eval_grid):
        ws.merge_cells(f"A{cur_row}:B{cur_row}")
        _apply_outer_box_border(
            ws, 1, cur_row, 2, cur_row, THIN_GRAY_SIDE, fill=FILL_EVAL_DATA,
            font=Font(name="Arial", size=10, bold=True, color="000000"),
        )
        er = eval_rows[i] if i < len(eval_rows) else None
        lbl_val: Optional[str] = None
        sa_code_up = ""
        sa_wt = 0.0
        if er is not None:
            sa_code_up = str(er.get("sa_code") or er.get("code") or "").strip().upper()
            try:
                sa_wt = float(er.get("weight_pct") or 0.0)
            except (TypeError, ValueError):
                sa_wt = 0.0
            raw_lbl = str(er.get("label") or er.get("component_name") or er.get("name") or sa_code_up).strip()
            lbl_val = _clean_opt_text(_format_component_label_clean(raw_lbl, sa_wt))

        c_comp = ws.cell(row=cur_row, column=1, value=lbl_val)
        c_comp.font = Font(name="Arial", size=10, bold=True, color="000000")
        c_comp.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

        max_lines = _estimate_text_lines(lbl_val or "", col_chars=30) if lbl_val else 1
        for c_i in range(n_clo_cols):
            col_num = 3 + c_i
            c_val = ws.cell(row=cur_row, column=col_num, value=None)
            c_val.font = Font(name="Arial", size=10, bold=False, color="000000")
            c_val.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            c_val.fill = FILL_EVAL_DATA
            c_val.border = THIN_GRAY_BORDER

            if er is None or c_i >= len(outcomes):
                continue

            co = outcomes[c_i]
            co_id_up = str(co.co_id or "").strip().upper()
            cr_col_let = norm_sa_col_map.get((sa_code_up, co_id_up))
            is_aligned = bool(_lookup_ci_dict(er.get("clo_aligned") or {}, co.co_id))

            if cr_col_let:
                if last_row >= first_row:
                    rng = f"{quoted_cr_sheet}!{cr_col_let}${first_row}:{cr_col_let}${last_row}"
                    c_val.value = f'=IFERROR(COUNTIF({rng},">="&{passing_str})/COUNT({rng}),0)'
                    c_val.number_format = "0%"
                    clo_aligned_rows[co.co_id].append((cur_row, sa_wt))
                else:
                    c_val.value = None
            elif is_aligned and has_students:
                metric_co = clo_metrics_by_id.get(co_id_up)
                has_scores_flag = bool(metric_co.get("has_scores")) if isinstance(metric_co, dict) else False
                clo_res_raw = _lookup_ci_dict(er.get("clo_results"), co.co_id)
                if clo_res_raw is None:
                    clo_res_raw = _lookup_ci_dict(er.get("clo_pass_pcts"), co.co_id)
                if isinstance(clo_res_raw, (int, float)) and not isinstance(clo_res_raw, bool) and math.isfinite(clo_res_raw):
                    if has_scores_flag or (metric_co is None and ctx is None):
                        c_val.value = round(float(clo_res_raw) / 100.0, 4)
                        c_val.number_format = "0%"
                        clo_aligned_rows[co.co_id].append((cur_row, sa_wt))
                    elif metric_co is None and float(clo_res_raw) > 0:
                        c_val.value = round(float(clo_res_raw) / 100.0, 4)
                        c_val.number_format = "0%"
                        clo_aligned_rows[co.co_id].append((cur_row, sa_wt))

        ws.row_dimensions[cur_row].height = 27.75 if max_lines <= 2 else max(27.75, max_lines * 13.0 + 4.0)
        cur_row += 1

    # Overall (Weighted Average %) Row
    overall_row = cur_row
    ws.row_dimensions[overall_row].height = 27.75
    ws.merge_cells(f"A{overall_row}:B{overall_row}")
    _apply_outer_box_border(
        ws, 1, overall_row, 2, overall_row, THIN_GRAY_SIDE, fill=FILL_EVAL_DATA,
        font=Font(name="Arial", size=10, bold=True, color="000000"),
    )
    c_ov_lbl = ws.cell(row=overall_row, column=1, value="Overall (Weighted Average %)")
    c_ov_lbl.font = Font(name="Arial", size=10, bold=True, color="000000")
    c_ov_lbl.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

    for c_i in range(n_clo_cols):
        col_num = 3 + c_i
        col_let = get_column_letter(col_num)
        c_ov = ws.cell(row=overall_row, column=col_num, value=None)
        c_ov.font = Font(name="Arial", size=10, bold=True, color="000000")
        c_ov.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c_ov.fill = FILL_EVAL_DATA
        c_ov.border = THIN_GRAY_BORDER
        c_ov.number_format = "0.00%"

        if c_i < len(outcomes) and has_students:
            co = outcomes[c_i]
            aligned_items = [(rn, wv) for rn, wv in clo_aligned_rows.get(co.co_id, []) if wv > 0]
            total_applicable_weight = sum(wv for _, wv in aligned_items)
            if total_applicable_weight > 0 and aligned_items:
                tot_w_str = _format_num_clean(total_applicable_weight)
                parts = [f"{col_let}{rn}*({_format_num_clean(wv)}/{tot_w_str})" for rn, wv in aligned_items]
                c_ov.value = f"=IFERROR({' + '.join(parts)},0)"

    cur_row += 1

    # Verbatim Note row (Lexend 9pt!)
    note_row = cur_row
    ws.row_dimensions[note_row].height = 26.25
    ws.merge_cells(f"A{note_row}:{last_col_let}{note_row}")
    _apply_outer_box_border(
        ws, 1, note_row, last_col_idx, note_row, THIN_WHITE_SIDE, fill=FILL_WHITE,
        font=Font(name="Lexend", size=9, bold=False, color="000000"),
    )
    c_note = ws.cell(row=note_row, column=1, value=_MID10_NOTE_VERBATIM)
    c_note.font = Font(name="Lexend", size=9, bold=False, color="000000")
    c_note.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

    cur_row += 1
    _fill_white_spacer_row(ws, cur_row, last_col_idx, height=15.75)
    cur_row += 1

    # 6. Exact Controlled Signatories & Actions Needed Block (Verbatim Sample Rows 33-39)
    sig = _resolve_verbatim_signatories(doc, meta, faculty_name, superior_sig)
    sig_r0 = cur_row      # Prepared by / Reviewed and Noted by
    sig_r1 = cur_row + 1  # E-sig space
    sig_r2 = cur_row + 2  # Printed names (bottom thin black line)
    sig_r3 = cur_row + 3  # Verbatim 'Faculty' / 'Program Head'
    sig_r4 = cur_row + 4  # Date lines (A:B / D:F)

    for rr in (sig_r0, sig_r1, sig_r2, sig_r3, sig_r4):
        _fill_white_spacer_row(ws, rr, last_col_idx, height=15.75)
    if sig["fac_sig_data"] or (sig["clo_is_approved"] and sig["rev_sig_data"]):
        ws.row_dimensions[sig_r1].height = 26.0
    ws.row_dimensions[sig_r4].height = 22.5

    ws.merge_cells(f"A{sig_r0}:B{sig_r0}")
    c_p = ws.cell(row=sig_r0, column=1, value="Prepared by:")
    c_p.font = Font(name="Arial", size=10, bold=False, color="000000")
    c_p.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

    ws.merge_cells(f"D{sig_r0}:E{sig_r0}")
    c_rn = ws.cell(row=sig_r0, column=4, value="Reviewed and Noted by:")
    c_rn.font = Font(name="Arial", size=10, bold=False, color="000000")
    c_rn.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

    if sig["fac_sig_data"]:
        _embed_sig_image_bytesio(ws, sig["fac_sig_data"], f"A{sig_r1}")
    if sig["clo_is_approved"] and sig["rev_sig_data"]:
        _embed_sig_image_bytesio(ws, sig["rev_sig_data"], f"D{sig_r1}")

    ws.merge_cells(f"A{sig_r2}:B{sig_r2}")
    ws.merge_cells(f"D{sig_r2}:E{sig_r2}")
    sig_line_border = Border(
        left=THIN_WHITE_SIDE, right=THIN_WHITE_SIDE, top=THIN_WHITE_SIDE, bottom=THIN_BORDER_SIDE
    )
    for col_s, col_e, name_val in ((1, 2, sig["fac_name"]), (4, 5, sig["rev_name"])):
        for cc in range(col_s, col_e + 1):
            ws.cell(row=sig_r2, column=cc).border = sig_line_border
        c_nm = ws.cell(row=sig_r2, column=col_s, value=name_val)
        c_nm.font = Font(name="Arial", size=10, bold=True, color="000000")
        c_nm.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    ws.merge_cells(f"A{sig_r3}:B{sig_r3}")
    c_frole = ws.cell(row=sig_r3, column=1, value="Faculty")
    c_frole.font = Font(name="Arial", size=10, bold=True, color="000000")
    c_frole.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    ws.merge_cells(f"D{sig_r3}:E{sig_r3}")
    c_rrole = ws.cell(row=sig_r3, column=4, value="Program Head")
    c_rrole.font = Font(name="Arial", size=10, bold=True, color="000000")
    c_rrole.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    ws.merge_cells(f"A{sig_r4}:B{sig_r4}")
    c_fd = ws.cell(row=sig_r4, column=1, value=sig["fac_date_text"])
    c_fd.font = Font(name="Arial", size=10, bold=False, color="000000")
    c_fd.alignment = Alignment(horizontal="left", vertical="bottom", wrap_text=True)

    ws.merge_cells(f"D{sig_r4}:F{sig_r4}")
    c_rd = ws.cell(row=sig_r4, column=4, value=sig["rev_date_text"])
    c_rd.font = Font(name="Arial", size=10, bold=False, color="000000")
    c_rd.alignment = Alignment(horizontal="left", vertical="bottom", wrap_text=True)

    spacer_pre_act = sig_r4 + 1
    _fill_white_spacer_row(ws, spacer_pre_act, last_col_idx, height=9.75)

    act_row = spacer_pre_act + 1
    left_act_val = _collect_actions_needed_left_text(bp_dict, outcomes, payload)
    right_act_val = f"Actions Needed:\n{sig['reviewer_remarks']}" if sig["reviewer_remarks"] else "Actions Needed:"

    ws.merge_cells(f"A{act_row}:C{act_row}")
    _apply_outer_box_border(
        ws, 1, act_row, 3, act_row, THIN_GRAY_SIDE, fill=FILL_WHITE,
        font=Font(name="Arial", size=10, bold=False, color="000000"),
    )
    c_act1 = ws.cell(row=act_row, column=1, value=_safe_excel_text(left_act_val))
    c_act1.font = Font(name="Arial", size=10, bold=False, color="000000")
    c_act1.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)

    ws.merge_cells(f"D{act_row}:{last_col_let}{act_row}")
    _apply_outer_box_border(
        ws, 4, act_row, last_col_idx, act_row, THIN_GRAY_SIDE, fill=FILL_WHITE,
        font=Font(name="Arial", size=10, bold=False, color="000000"),
    )
    c_act2 = ws.cell(row=act_row, column=4, value=_safe_excel_text(right_act_val))
    c_act2.font = Font(name="Arial", size=10, bold=False, color="000000")
    c_act2.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)

    left_w = max(40, int(sum(float(ws.column_dimensions[get_column_letter(c)].width or 15.0) for c in range(1, 4)) * 1.15))
    right_w = max(50, int(sum(float(ws.column_dimensions[get_column_letter(c)].width or 15.0) for c in range(4, last_col_idx + 1)) * 1.15))
    est_act_lines = max(
        _estimate_text_lines(left_act_val, col_chars=left_w),
        _estimate_text_lines(right_act_val, col_chars=right_w),
    )
    ws.row_dimensions[act_row].height = min(409.0, max(87.0, est_act_lines * 14.0 + 16.0))

    # 7. Exact Sample Print Setup & OOXML Hygiene
    ws.page_setup.orientation = ws.ORIENTATION_PORTRAIT
    ws.page_setup.paperSize = 9
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.page_setup.horizontalDpi = None
    ws.page_setup.verticalDpi = None
    ws.page_margins.left = 0.7
    ws.page_margins.right = 0.7
    ws.page_margins.top = 0.75
    ws.page_margins.bottom = 0.75
    ws.page_margins.header = 0.0
    ws.page_margins.footer = 0.0
    ws.print_area = f"A1:{last_col_let}{act_row}"
    ws.views.sheetView[0].tabSelected = False
    ws.views.sheetView[0].showGridLines = True

    return ws


def append_clo_evaluation_worksheet(
    wb: openpyxl.Workbook,
    blueprint: SyllabusBlueprint,
    doc: Optional[Dict[str, Any]] = None,
    sheet_title: str = "CLO Report (FM-USeP-MID-10)",
    class_record_sheet_name: Optional[str] = None,
    cr_clo_context: Optional[Dict[str, Any]] = None,
    superior_sig: Optional[Dict[str, Any]] = None,
    cr_workflow: Optional[Dict[str, Any]] = None,
    clo_report_payload: Optional[Dict[str, Any]] = None,
):
    """
    Appends (or populates when standalone) the official FM-USeP-MID-10 Course Learning
    Outcome Evaluation Result worksheet inside `wb`.

    When `class_record_sheet_name` is provided:
      - Renders a strict 1:1 verbatim controlled-form replica of
        samples/FM-USeP-MID-10 Course Learning Outcome Evaluation Result.xlsx
        populated from the single-source-of-truth in-app CLO Report payload
        (`clo_report_payload` or read-only `clo_narrative_engine`).
    When `class_record_sheet_name` is None:
      - Populates `wb.active` in standalone Portrait A4 mode (100% backward-compatible).
    """
    doc = doc if isinstance(doc, dict) else {}
    if class_record_sheet_name:
        return _append_embedded_mid10_verbatim_worksheet(
            wb=wb,
            blueprint=blueprint,
            doc=doc,
            sheet_title=sheet_title,
            class_record_sheet_name=class_record_sheet_name,
            cr_clo_context=cr_clo_context,
            superior_sig=superior_sig,
            cr_workflow=cr_workflow,
            clo_report_payload=clo_report_payload,
        )

    meta = blueprint.metadata
    doc_meta = doc.get("meta") if isinstance(doc.get("meta"), dict) else {}
    bp_dict = _build_readonly_bp_dict(blueprint, doc)
    outcomes = blueprint.course_outcomes or []
    sa_rows, _overall_weighted = _compute_clo_report_metrics(blueprint)

    is_embedded = False
    ws = wb.active
    ws.title = _safe_sheet_title(sheet_title or "CLO Evaluation Result")

    ws.views.sheetView[0].showGridLines = True

    # Normalize raw outcome dicts by uppercase co_id for enrichment lookups
    raw_outcomes_by_id: Dict[str, Dict[str, Any]] = {}
    for src_outcomes in (
        bp_dict.get("course_outcomes"),
        (doc.get("blueprint") or {}).get("course_outcomes") if isinstance(doc.get("blueprint"), dict) else None,
        doc.get("course_outcomes"),
    ):
        if isinstance(src_outcomes, list):
            for rco in src_outcomes:
                if isinstance(rco, dict):
                    cid = str(rco.get("co_id") or rco.get("code") or "").strip().upper()
                    if cid and cid not in raw_outcomes_by_id:
                        raw_outcomes_by_id[cid] = rco

    # Normalize cr_clo_context when supplied
    ctx = cr_clo_context if isinstance(cr_clo_context, dict) else None
    first_row = int((ctx or {}).get("first_row", 18) or 18)
    last_row = int((ctx or {}).get("last_row", first_row - 1) if (ctx and ctx.get("last_row") is not None) else (first_row - 1))
    passing_pct_val = float((ctx or {}).get("passing_pct", getattr(meta, "passing_percentage", 75.0) or 75.0))
    passing_str = _format_num_clean(passing_pct_val)

    norm_sa_col_map: Dict[Tuple[str, str], str] = {}
    for k, col_let in ((ctx or {}).get("sa_clo_col_map") or {}).items():
        if isinstance(k, (tuple, list)) and len(k) == 2 and col_let:
            norm_sa_col_map[(str(k[0]).strip().upper(), str(k[1]).strip().upper())] = str(col_let).strip().upper()

    norm_final_col_map: Dict[str, str] = {}
    for cid, col_let in ((ctx or {}).get("clo_final_col_map") or {}).items():
        if cid and col_let:
            norm_final_col_map[str(cid).strip().upper()] = str(col_let).strip().upper()

    norm_fa_sa_items: Dict[str, List[str]] = {}
    for cid, items in ((ctx or {}).get("fa_sa_items_by_clo") or {}).items():
        if not cid:
            continue
        if isinstance(items, (list, tuple, set)):
            norm_fa_sa_items[str(cid).strip().upper()] = [str(x).strip() for x in items if str(x).strip()]
        elif isinstance(items, str) and items.strip():
            norm_fa_sa_items[str(cid).strip().upper()] = [x.strip() for x in items.split(",") if x.strip()]

    has_ctx_mapped = bool(ctx.get("has_mapped_assessments", bool(norm_sa_col_map or norm_final_col_map))) if ctx is not None else bool(sa_rows)
    quoted_cr_sheet = _quote_sheet_name(class_record_sheet_name) if class_record_sheet_name else ""

    # 1. Dynamic Grid Width & Column Widths
    if is_embedded:
        last_col_idx = max(11, 2 + len(outcomes))
        embedded_widths = {
            "A": 13.0,
            "B": 26.0,
            "C": 18.0,
            "D": 16.0,
            "E": 14.0,
            "F": 14.0,
            "G": 14.0,
            "H": 14.0,
            "I": 13.0,
            "J": 13.0,
            "K": 34.0,
        }
        for c_i in range(1, last_col_idx + 1):
            let = get_column_letter(c_i)
            ws.column_dimensions[let].width = embedded_widths.get(let, 15.0)
    else:
        col_widths = {
            "A": 18.88,
            "B": 13.13,
            "C": 15.25,
            "D": 16.13,
            "E": 15.88,
            "F": 17.25,
            "G": 18.63,
        }
        last_col_idx = max(7, 2 + len(outcomes))
        for c_i in range(1, last_col_idx + 1):
            let = get_column_letter(c_i)
            ws.column_dimensions[let].width = col_widths.get(let, 16.5)

    last_col_let = get_column_letter(last_col_idx)
    ctrl_lbl_idx = last_col_idx - 1
    ctrl_lbl_let = get_column_letter(ctrl_lbl_idx)
    addr_end_idx = last_col_idx - 2
    addr_end_let = get_column_letter(addr_end_idx)

    # 2. Header: Logo (A2:A6), Address (B2:addr_end6), Document Control Box (ctrl_lbl2:last_col6)
    ws.row_dimensions[1].height = 6.0 if is_embedded else 12.0
    ws.cell(row=1, column=1, value="")
    for r in range(2, 7):
        ws.row_dimensions[r].height = 18.75

    ws.merge_cells("A2:A6")
    _apply_box_border(ws, 1, 2, 1, 6, fill=FILL_WHITE)
    logo_bytes = _extract_mid10_logo_bytes(max_px=160)
    if logo_bytes:
        try:
            img = Image(io.BytesIO(logo_bytes))
            img.width = 92 if is_embedded else 100
            img.height = 92 if is_embedded else 100
            ws.add_image(img, "A2")
        except Exception:
            pass

    ws.merge_cells(f"B2:{addr_end_let}6")
    _apply_box_border(ws, 2, 2, addr_end_idx, 6, fill=FILL_WHITE)
    cell_b2 = ws["B2"]
    cell_b2.value = (
        "Republic of the Philippines\n"
        "University of Southeastern Philippines\n"
        "Iñigo St., Bo. Obrero, Davao City 8000\n"
        "Telephone: (082) 227-8192\n"
        "Website: www.usep.edu.ph\n"
        "Email: president@usep.edu.ph"
    )
    cell_b2.font = Font(name="Arial", size=9, bold=False, color="000000")
    cell_b2.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    doc_ctrl_data = [
        ("Form No.", "FM-USeP-MID-10"),
        ("Issue Status", "01"),
        ("Revision No.", "00"),
        ("Date Effective", "18 August 2026"),
        ("Approved by", "President"),
    ]
    for idx, (label, val) in enumerate(doc_ctrl_data):
        r = 2 + idx
        c_lbl = ws.cell(row=r, column=ctrl_lbl_idx, value=label)
        c_val = ws.cell(row=r, column=last_col_idx, value=val)
        c_lbl.font = Font(name="Arial", size=9, bold=False, color="000000")
        c_val.font = Font(name="Arial", size=9, bold=False, color="000000")
        c_lbl.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        c_val.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        c_lbl.fill = FILL_WHITE
        c_val.fill = FILL_WHITE
        c_lbl.border = THIN_BOX_BORDER
        c_val.border = THIN_BOX_BORDER

    # Row 7: Document Title Banner
    ws.row_dimensions[7].height = 30.0
    ws.merge_cells(f"A7:{last_col_let}7")
    _apply_box_border(ws, 1, 7, last_col_idx, 7, fill=FILL_WHITE)
    cell_title = ws["A7"]
    cell_title.value = "COURSE LEARNING OUTCOME EVALUATION RESULT"
    cell_title.font = Font(name="Arial", size=14, bold=True, color="000000")
    cell_title.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    # Row 8: Spacer
    ws.row_dimensions[8].height = 12.0

    # 3. Rows 9-13: Institutional & Course Metadata Header
    faculty_name = str(doc.get("faculty_name") or doc_meta.get("faculty_name") or getattr(meta, "faculty_name", "") or "").strip()
    if faculty_name.isupper():
        faculty_name = faculty_name.title()
    faculty_rank = str(
        doc.get("faculty_rank")
        or doc_meta.get("faculty_rank")
        or getattr(meta, "faculty_rank", "")
        or ""
    ).strip()

    course_code = str(doc.get("course_code") or doc_meta.get("course_code") or getattr(meta, "course_code", "") or "").strip()
    course_title = str(doc.get("course_title") or doc_meta.get("course_title") or getattr(meta, "course_title", "") or "").strip()
    if course_code and course_title.upper().startswith(course_code.upper()):
        course_title = re.sub(r"^" + re.escape(course_code) + r"\s*[-–:]?\s*", "", course_title, flags=re.I).strip()

    credit_units_raw = doc.get("credit_units") or doc_meta.get("credit_units") or getattr(meta, "credit_units", "") or "3 Units"
    units_short = _format_units_short(credit_units_raw)
    course_full_info = f"{course_code} - {course_title}" if course_title else course_code
    course_full_with_units = f"{course_full_info} ({units_short})" if course_full_info else units_short

    semester_ay = str(doc.get("semester_ay") or doc_meta.get("semester_ay") or getattr(meta, "semester_ay", "") or "").strip()
    section_str = str(doc.get("section") or doc_meta.get("section") or getattr(meta, "section", "") or "").strip()
    schedule_str = str(
        getattr(meta, "schedule", "")
        or doc_meta.get("schedule")
        or doc.get("schedule")
        or ""
    ).strip()

    degree_program = _resolve_degree_program(meta, doc)
    campus_str = str(doc.get("campus") or doc_meta.get("campus") or getattr(meta, "campus", "") or "Obrero Campus, Davao City").strip()
    if "davao" not in campus_str.lower() and campus_str.lower() in ("obrero campus", "obrero"):
        campus_str = "Obrero Campus, Davao City"
    college_raw = str(doc.get("college") or doc_meta.get("college") or getattr(meta, "college", "") or "College of Engineering").strip()
    college_str = "College of Engineering" if college_raw.upper() == "COLLEGE OF ENGINEERING" else college_raw

    if is_embedded:
        # 5 balanced 2-pair rows across 1..last_col_idx (A:B | C:F | G:H | I:last_col)
        meta_pairs = [
            ("Campus:", campus_str, "College:", college_str),
            ("Degree Program:", degree_program, "AY & Semester:", semester_ay),
            ("Course Code & Title:", course_full_info, "Section:", section_str),
            ("Units:", units_short, "Schedule:", schedule_str or "TBA"),
            ("Instructor Name:", faculty_name, "Academic Rank:", faculty_rank or "Faculty"),
        ]
        for idx, (l_lbl, l_val, r_lbl, r_val) in enumerate(meta_pairs):
            r_num = 9 + idx
            ws.merge_cells(f"A{r_num}:B{r_num}")
            ws.merge_cells(f"C{r_num}:F{r_num}")
            ws.merge_cells(f"G{r_num}:H{r_num}")
            ws.merge_cells(f"I{r_num}:{last_col_let}{r_num}")
            _apply_box_border(ws, 1, r_num, last_col_idx, r_num, fill=FILL_WHITE)

            c_ll = ws.cell(row=r_num, column=1, value=l_lbl)
            c_lv = ws.cell(row=r_num, column=3, value=_safe_excel_text(l_val))
            c_rl = ws.cell(row=r_num, column=7, value=r_lbl)
            c_rv = ws.cell(row=r_num, column=9, value=_safe_excel_text(r_val))

            for c_l in (c_ll, c_rl):
                c_l.font = Font(name="Arial", size=9.5, bold=True, color="000000")
                c_l.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
            for c_v in (c_lv, c_rv):
                c_v.font = Font(name="Arial", size=9.5, bold=False, color="000000")
                c_v.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

            est = max(
                _estimate_text_lines(str(l_val), col_chars=48),
                _estimate_text_lines(str(r_val), col_chars=36),
            )
            ws.row_dimensions[r_num].height = max(19.5, est * 13.5 + 5.0)
    else:
        program_str = str(
            doc.get("program_name")
            or getattr(meta, "program_name", "")
            or doc.get("department")
            or getattr(meta, "department", "")
            or ""
        ).strip()
        academic_unit_str = str(
            doc.get("academic_unit")
            or getattr(meta, "academic_unit", "")
            or doc.get("college")
            or getattr(meta, "college", "")
            or "Engineering"
        ).strip()
        meta_items = [
            ("Name of Faculty:", faculty_name),
            ("Course Title, Description and Units:", course_full_with_units),
            ("Semester and Academic Year:", semester_ay),
            ("Program:", program_str),
            ("Academic Unit:", academic_unit_str),
        ]
        for idx, (lbl, val_str) in enumerate(meta_items):
            r_num = 9 + idx
            ws.merge_cells(f"A{r_num}:B{r_num}")
            ws.merge_cells(f"C{r_num}:{last_col_let}{r_num}")
            _apply_box_border(ws, 1, r_num, last_col_idx, r_num, fill=FILL_WHITE)

            c_lbl = ws.cell(row=r_num, column=1, value=lbl)
            c_lbl.font = Font(name="Arial", size=10, bold=True, color="000000")
            c_lbl.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

            c_val = ws.cell(row=r_num, column=3, value=_safe_excel_text(val_str))
            c_val.font = Font(name="Arial", size=10, bold=False, color="000000")
            c_val.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

            if idx == 1:
                est_lines = _estimate_text_lines(val_str, col_chars=75)
                ws.row_dimensions[r_num].height = max(19.5, est_lines * 14.5 + 5.0)
            else:
                ws.row_dimensions[r_num].height = 19.5

    # Row 14: Spacer
    ws.row_dimensions[14].height = 12.0

    # Determine Table 1/Table 2 CLO columns & optional right-hand Weight column (embedded mode)
    n_clo_actual = len(outcomes)
    if is_embedded:
        n_clo_display = max(1, n_clo_actual)
        clo_end_idx = 2 + n_clo_display
        has_weight_col = (clo_end_idx < last_col_idx)
        wt_start_idx = clo_end_idx + 1 if has_weight_col else 0
    else:
        n_clo_display = max(5, n_clo_actual)
        clo_end_idx = 2 + n_clo_display
        has_weight_col = False
        wt_start_idx = 0
    clo_end_let = get_column_letter(clo_end_idx)
    wt_start_let = get_column_letter(wt_start_idx) if has_weight_col else ""

    plan_rows = _collect_table1_rows(blueprint, sa_rows, outcomes, is_embedded=is_embedded, bp_dict=bp_dict)
    is_unmapped = is_embedded and (
        not outcomes
        or (ctx is not None and not has_ctx_mapped)
        or (not sa_rows and not norm_sa_col_map and not norm_final_col_map)
    )

    # 4. TABLE 1: COURSE ASSESSMENT PLAN (Gold OBTL)
    cap_title_row = 15
    ws.row_dimensions[cap_title_row].height = 19.0
    ws.merge_cells(f"A{cap_title_row}:{last_col_let}{cap_title_row}")
    _apply_box_border(ws, 1, cap_title_row, last_col_idx, cap_title_row, fill=FILL_CAP_HDR_DARK)
    cell_cap_title = ws[f"A{cap_title_row}"]
    cell_cap_title.value = (
        "COURSE ASSESSMENT PLAN (As Declared in the Syllabus)"
        if is_embedded
        else "COURSE ASSESSMENT PLAN (As declared in the Syllabus)"
    )
    cell_cap_title.font = Font(name="Arial", size=10, bold=True, color="000000")
    cell_cap_title.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    ws.row_dimensions[16].height = 17.0
    ws.row_dimensions[17].height = 18.0
    ws.merge_cells("A16:B17")
    _apply_box_border(ws, 1, 16, 2, 17, fill=FILL_CAP_HDR_LIGHT)
    c_cap_h1 = ws["A16"]
    c_cap_h1.value = "Assessment Component"
    c_cap_h1.font = Font(name="Arial", size=10, bold=True, color="000000")
    c_cap_h1.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

    ws.merge_cells(f"C16:{clo_end_let}16")
    _apply_box_border(ws, 3, 16, clo_end_idx, 16, fill=FILL_CAP_HDR_DARK)
    c_cap_h2 = ws["C16"]
    c_cap_h2.value = "Course Learning Outcomes" if is_embedded else "Course Assessment Plan"
    c_cap_h2.font = Font(name="Arial", size=10, bold=True, color="000000")
    c_cap_h2.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    if has_weight_col:
        ws.merge_cells(f"{wt_start_let}16:{last_col_let}17")
        _apply_box_border(ws, wt_start_idx, 16, last_col_idx, 17, fill=FILL_CAP_HDR_LIGHT)
        c_wt_h = ws.cell(row=16, column=wt_start_idx, value="Weight / Indicator")
        c_wt_h.font = Font(name="Arial", size=9.5, bold=True, color="000000")
        c_wt_h.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    if outcomes:
        for c_i, co in enumerate(outcomes):
            col_num = 3 + c_i
            cell_clo = ws.cell(row=17, column=col_num, value=_safe_excel_text(co.co_id.upper()))
            cell_clo.font = Font(name="Arial", size=10, bold=True, color="000000")
            cell_clo.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell_clo.fill = FILL_CAP_HDR_LIGHT
            cell_clo.border = THIN_BOX_BORDER
        if not is_embedded and len(outcomes) < 5:
            for extra_i in range(len(outcomes), 5):
                col_num = 3 + extra_i
                cell_clo = ws.cell(row=17, column=col_num, value=f"CLO{extra_i + 1}")
                cell_clo.font = Font(name="Arial", size=10, bold=True, color="000000")
                cell_clo.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                cell_clo.fill = FILL_CAP_HDR_LIGHT
                cell_clo.border = THIN_BOX_BORDER
    else:
        if is_embedded:
            cell_clo = ws.cell(row=17, column=3, value="CLOs")
            cell_clo.font = Font(name="Arial", size=10, bold=True, color="000000")
            cell_clo.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell_clo.fill = FILL_CAP_HDR_LIGHT
            cell_clo.border = THIN_BOX_BORDER
        else:
            for extra_i in range(5):
                col_num = 3 + extra_i
                cell_clo = ws.cell(row=17, column=col_num, value=f"CLO{extra_i + 1}")
                cell_clo.font = Font(name="Arial", size=10, bold=True, color="000000")
                cell_clo.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                cell_clo.fill = FILL_CAP_HDR_LIGHT
                cell_clo.border = THIN_BOX_BORDER

    cur_row = 18
    if is_unmapped and not plan_rows:
        ws.merge_cells(f"A{cur_row}:{last_col_let}{cur_row}")
        _apply_box_border(ws, 1, cur_row, last_col_idx, cur_row, fill=FILL_NOTICE)
        c_unm = ws.cell(row=cur_row, column=1, value=UNMAPPED_CLO_NOTICE_TEXT)
        c_unm.font = Font(name="Arial", size=9.5, bold=True, color="7F4F00")
        c_unm.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.row_dimensions[cur_row].height = 30.0
        cur_row += 1
    else:
        for pr in plan_rows:
            ws.merge_cells(f"A{cur_row}:B{cur_row}")
            _apply_box_border(ws, 1, cur_row, last_col_idx, cur_row, fill=FILL_CAP_DATA)

            c_comp = ws.cell(row=cur_row, column=1, value=_safe_excel_text(pr["label"]))
            c_comp.font = Font(name="Arial", size=9.5 if is_embedded else 10, bold=True, color="000000")
            c_comp.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

            max_lines_in_row = _estimate_text_lines(str(pr["label"]), col_chars=36 if is_embedded else 30)
            for c_i, co in enumerate(outcomes):
                col_num = 3 + c_i
                col_let_i = get_column_letter(col_num)
                raw_text = _lookup_ci_dict(pr.get("clo_plans") or {}, co.co_id)
                raw_str = str(raw_text).strip() if raw_text is not None else ""
                if is_embedded:
                    cell_text = raw_str if raw_str else "N/A"
                    is_na = cell_text.upper() == "N/A"
                    c_plan = ws.cell(row=cur_row, column=col_num, value=_safe_excel_text(cell_text))
                    c_plan.font = Font(
                        name="Arial",
                        size=10 if cell_text == "X" else 8.5,
                        bold=(cell_text == "X"),
                        italic=is_na,
                        color="64748B" if is_na else "000000",
                    )
                    c_plan.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                    if cell_text and not is_na and cell_text != "X":
                        col_w_est = float(ws.column_dimensions[col_let_i].width or 14.0)
                        n_l = _estimate_text_lines(cell_text, col_chars=max(10, int(col_w_est * 1.05)))
                        if n_l > max_lines_in_row:
                            max_lines_in_row = n_l
                else:
                    if raw_str.upper() == "N/A":
                        cell_text = ""
                    else:
                        cell_text = raw_str

                    c_plan = ws.cell(row=cur_row, column=col_num, value=_safe_excel_text(cell_text) if cell_text else None)
                    c_plan.font = Font(name="Arial", size=9.5, bold=False, color="000000")
                    c_plan.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

                    if cell_text:
                        n_l = _estimate_text_lines(cell_text, col_chars=16)
                        if n_l > max_lines_in_row:
                            max_lines_in_row = n_l

            if has_weight_col:
                ws.merge_cells(f"{wt_start_let}{cur_row}:{last_col_let}{cur_row}")
                c_wt = ws.cell(row=cur_row, column=wt_start_idx)
                if pr.get("assessment_type") == "FA":
                    c_wt.value = "100 (FA)"
                    c_wt.font = Font(name="Arial", size=9.0, italic=True, bold=False, color="595959")
                else:
                    wt_dec = float(pr.get("weight_pct") or 0.0) / 100.0
                    c_wt.value = wt_dec
                    c_wt.number_format = "0%" if abs(pr.get("weight_pct", 0) - round(pr.get("weight_pct", 0))) < 1e-4 else "0.0%"
                    c_wt.font = Font(name="Arial", size=9.5, bold=True, color="000000")
                c_wt.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

            line_pt = 12.2 if is_embedded else 13.0
            pad_pt = 8.0 if is_embedded else 6.0
            computed_h = max(22.0, max_lines_in_row * line_pt + pad_pt)
            if pr.get("custom_h") and pr["custom_h"] > 20 and not is_embedded:
                ws.row_dimensions[cur_row].height = min(pr["custom_h"], computed_h * 1.3)
            else:
                ws.row_dimensions[cur_row].height = computed_h
            cur_row += 1

    # Spacer between Table 1 and Table 2
    ws.row_dimensions[cur_row].height = 12.0
    cur_row += 1

    # 5. TABLE 2: COURSE LEARNING OUTCOME EVALUATION RESULT (Green OBTL)
    eval_title_row = cur_row
    ws.row_dimensions[eval_title_row].height = 19.0
    ws.merge_cells(f"A{eval_title_row}:{last_col_let}{eval_title_row}")
    _apply_box_border(ws, 1, eval_title_row, last_col_idx, eval_title_row, fill=FILL_EVAL_HDR_DARK)
    c_eval_title = ws[f"A{eval_title_row}"]
    c_eval_title.value = "COURSE LEARNING OUTCOME EVALUATION RESULT (Based on Class Record)"
    c_eval_title.font = Font(name="Arial", size=10, bold=True, color="000000")
    c_eval_title.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    cur_row += 1
    eval_h1_row = cur_row
    eval_h2_row = cur_row + 1
    ws.row_dimensions[eval_h1_row].height = 17.0
    ws.row_dimensions[eval_h2_row].height = 18.0

    ws.merge_cells(f"A{eval_h1_row}:B{eval_h2_row}")
    _apply_box_border(ws, 1, eval_h1_row, 2, eval_h2_row, fill=FILL_EVAL_HDR_LIGHT)
    c_ev_h1 = ws[f"A{eval_h1_row}"]
    c_ev_h1.value = "Assessment Component"
    c_ev_h1.font = Font(name="Arial", size=10, bold=True, color="000000")
    c_ev_h1.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

    ws.merge_cells(f"C{eval_h1_row}:{clo_end_let}{eval_h1_row}")
    _apply_box_border(ws, 3, eval_h1_row, clo_end_idx, eval_h1_row, fill=FILL_EVAL_HDR_DARK)
    c_ev_h2 = ws[f"C{eval_h1_row}"]
    c_ev_h2.value = "Course Learning Outcomes" if is_embedded else "Course Assessment Plan"
    c_ev_h2.font = Font(name="Arial", size=10, bold=True, color="000000")
    c_ev_h2.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    if has_weight_col:
        ws.merge_cells(f"{wt_start_let}{eval_h1_row}:{last_col_let}{eval_h2_row}")
        _apply_box_border(ws, wt_start_idx, eval_h1_row, last_col_idx, eval_h2_row, fill=FILL_EVAL_HDR_LIGHT)
        c_ew_h = ws.cell(row=eval_h1_row, column=wt_start_idx, value="Weight (%)")
        c_ew_h.font = Font(name="Arial", size=9.5, bold=True, color="000000")
        c_ew_h.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    if outcomes:
        for c_i, co in enumerate(outcomes):
            col_num = 3 + c_i
            cell_clo = ws.cell(row=eval_h2_row, column=col_num, value=_safe_excel_text(co.co_id.upper()))
            cell_clo.font = Font(name="Arial", size=10, bold=True, color="000000")
            cell_clo.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell_clo.fill = FILL_EVAL_HDR_LIGHT
            cell_clo.border = THIN_BOX_BORDER
        if not is_embedded and len(outcomes) < 5:
            for extra_i in range(len(outcomes), 5):
                col_num = 3 + extra_i
                cell_clo = ws.cell(row=eval_h2_row, column=col_num, value=f"CLO{extra_i + 1}")
                cell_clo.font = Font(name="Arial", size=10, bold=True, color="000000")
                cell_clo.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                cell_clo.fill = FILL_EVAL_HDR_LIGHT
                cell_clo.border = THIN_BOX_BORDER
    else:
        if is_embedded:
            cell_clo = ws.cell(row=eval_h2_row, column=3, value="CLOs")
            cell_clo.font = Font(name="Arial", size=10, bold=True, color="000000")
            cell_clo.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell_clo.fill = FILL_EVAL_HDR_LIGHT
            cell_clo.border = THIN_BOX_BORDER
        else:
            for extra_i in range(5):
                col_num = 3 + extra_i
                cell_clo = ws.cell(row=eval_h2_row, column=col_num, value=f"CLO{extra_i + 1}")
                cell_clo.font = Font(name="Arial", size=10, bold=True, color="000000")
                cell_clo.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                cell_clo.fill = FILL_EVAL_HDR_LIGHT
                cell_clo.border = THIN_BOX_BORDER

    cur_row += 2
    clo_aligned_rows: Dict[str, List[Tuple[int, float]]] = {co.co_id: [] for co in outcomes}

    if is_unmapped:
        ws.merge_cells(f"A{cur_row}:{last_col_let}{cur_row}")
        _apply_box_border(ws, 1, cur_row, last_col_idx, cur_row, fill=FILL_NOTICE)
        c_unm2 = ws.cell(row=cur_row, column=1, value=UNMAPPED_CLO_NOTICE_TEXT)
        c_unm2.font = Font(name="Arial", size=9.5, bold=True, color="7F4F00")
        c_unm2.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.row_dimensions[cur_row].height = 30.0
        cur_row += 1
    else:
        for sa_r in sa_rows:
            ws.merge_cells(f"A{cur_row}:B{cur_row}")
            _apply_box_border(ws, 1, cur_row, last_col_idx, cur_row, fill=FILL_EVAL_DATA)
            ws.row_dimensions[cur_row].height = 24.0

            c_comp = ws.cell(row=cur_row, column=1, value=_safe_excel_text(sa_r["label"]))
            c_comp.font = Font(name="Arial", size=9.5 if is_embedded else 10, bold=True, color="000000")
            c_comp.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

            sa_code_up = str(sa_r.get("sa_code") or "").strip().upper()
            sa_wt = float(sa_r.get("weight_pct") or 0.0)

            for c_i, co in enumerate(outcomes):
                col_num = 3 + c_i
                co_id_up = co.co_id.upper()
                is_aligned = (sa_r.get("clo_aligned") or {}).get(co.co_id, False)
                cr_col_let = norm_sa_col_map.get((sa_code_up, co_id_up))

                c_val = ws.cell(row=cur_row, column=col_num)
                if is_embedded and ctx is not None:
                    if cr_col_let:
                        if last_row >= first_row:
                            rng = f"{quoted_cr_sheet}!{cr_col_let}${first_row}:{cr_col_let}${last_row}"
                            c_val.value = f'=IFERROR(COUNTIF({rng},">="&{passing_str})/COUNT({rng}),0)'
                        else:
                            c_val.value = 0
                        c_val.number_format = "0.00%"
                        clo_aligned_rows[co.co_id].append((cur_row, sa_wt))
                    else:
                        c_val.value = None
                elif is_aligned:
                    pass_pct = (sa_r.get("clo_pass_pcts") or {}).get(co.co_id, 0.0)
                    decimal_val = round(pass_pct / 100.0, 4)
                    c_val.value = decimal_val
                    c_val.number_format = "0%"
                    clo_aligned_rows[co.co_id].append((cur_row, sa_wt))
                else:
                    c_val.value = None

                c_val.font = Font(name="Arial", size=10, bold=False, color="000000")
                c_val.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

            if has_weight_col:
                ws.merge_cells(f"{wt_start_let}{cur_row}:{last_col_let}{cur_row}")
                c_ew = ws.cell(row=cur_row, column=wt_start_idx, value=sa_wt / 100.0)
                c_ew.number_format = "0%" if abs(sa_wt - round(sa_wt)) < 1e-4 else "0.0%"
                c_ew.font = Font(name="Arial", size=9.5, bold=True, color="000000")
                c_ew.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

            cur_row += 1

    # Overall (Weighted Average %) Row
    overall_row = cur_row
    ws.row_dimensions[overall_row].height = 25.0
    ws.merge_cells(f"A{overall_row}:B{overall_row}")
    _apply_box_border(ws, 1, overall_row, last_col_idx, overall_row, fill=FILL_EVAL_DATA)

    c_ov_lbl = ws.cell(row=overall_row, column=1, value="Overall (Weighted Average %)")
    c_ov_lbl.font = Font(name="Arial", size=9.5 if is_embedded else 10, bold=True, color="000000")
    c_ov_lbl.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

    total_sa_wt_all = sum(float(r.get("weight_pct") or 0.0) for r in sa_rows)
    for c_i, co in enumerate(outcomes):
        col_num = 3 + c_i
        col_let = get_column_letter(col_num)
        aligned_items = clo_aligned_rows.get(co.co_id, [])
        total_applicable_weight = sum(w for _, w in aligned_items)

        c_ov_val = ws.cell(row=overall_row, column=col_num)
        if not is_unmapped and total_applicable_weight > 0 and aligned_items:
            tot_w_str = _format_num_clean(total_applicable_weight)
            parts = []
            for r_num, w_val in aligned_items:
                w_str = _format_num_clean(w_val)
                parts.append(f"{col_let}{r_num}*({w_str}/{tot_w_str})")
            c_ov_val.value = f"=IFERROR({' + '.join(parts)},0)"
        else:
            c_ov_val.value = 0

        c_ov_val.font = Font(name="Arial", size=10, bold=True, color="000000")
        c_ov_val.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c_ov_val.number_format = "0.00%"

    if has_weight_col:
        ws.merge_cells(f"{wt_start_let}{overall_row}:{last_col_let}{overall_row}")
        c_tw = ws.cell(row=overall_row, column=wt_start_idx, value=(total_sa_wt_all / 100.0) if not is_unmapped else 0)
        c_tw.number_format = "0%" if abs(total_sa_wt_all - round(total_sa_wt_all)) < 1e-4 else "0.0%"
        c_tw.font = Font(name="Arial", size=9.5, bold=True, color="000000")
        c_tw.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    cur_row += 1

    # Formula Note row
    note_row = cur_row
    ws.row_dimensions[note_row].height = 28.5
    ws.merge_cells(f"A{note_row}:{last_col_let}{note_row}")
    _apply_box_border(ws, 1, note_row, last_col_idx, note_row, fill=FILL_WHITE)
    c_note = ws.cell(row=note_row, column=1)
    c_note.value = (
        "Note: Weighted Average is computed as Summation of Score x (weight/total applicable weights). "
        "Formative Assessments (FA) are recorded for monitoring only and do not alter SA weighted-average denominators. "
        "An overall rating of below 50% indicates non-attainment of the course outcome and adjustment in "
        "the TLAs and assessment activities may be required. Submit this together with the Class Record."
    ) if is_embedded else (
        "Note: Weighted Average is computed as Summation of Score x (weight/total applicable weights). "
        "An overall rating of below 50% indicates non-attainment of the course outcome and adjustment in "
        "the TLAs and assessment activities may be required. Submit this together with the Class Record."
    )
    c_note.font = Font(name="Arial", size=8.5 if is_embedded else 9, bold=False, color="000000")
    c_note.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

    cur_row += 1

    # Resolve failed-CLO CQI actions & in-app CLO metrics once (read-only) for Table 3 & Actions Needed box
    failed_actions: List[Tuple[str, str]] = []
    failed_actions_map: Dict[str, str] = {}
    clo_metrics_by_id: Dict[str, Dict[str, Any]] = {}
    try:
        import clo_narrative_engine
        try:
            computed_metrics, _, _ = clo_narrative_engine.compute_clo_metrics(bp_dict)
            for m_item in (computed_metrics or []):
                if isinstance(m_item, dict):
                    mk = str(m_item.get("co_id") or "").strip().upper()
                    if mk:
                        clo_metrics_by_id[mk] = m_item
        except Exception:
            clo_metrics_by_id = {}
        failed_actions = clo_narrative_engine.resolve_failed_clo_actions_for_export(bp_dict) or []
        for cid, txt in failed_actions:
            ck = str(cid or "").strip().upper()
            if ck and str(txt or "").strip():
                failed_actions_map[ck] = str(txt).strip()
    except Exception:
        failed_actions = []

    # 6. TABLE 3: DYNAMIC CLO ATTAINMENT & CQI SUMMARY TABLE (11 columns A..K, Embedded Sheet 2 mode)
    if is_embedded:
        ws.row_dimensions[cur_row].height = 12.0
        cur_row += 1

        t3_title_row = cur_row
        ws.row_dimensions[t3_title_row].height = 20.0
        ws.merge_cells(f"A{t3_title_row}:{last_col_let}{t3_title_row}")
        _apply_box_border(ws, 1, t3_title_row, last_col_idx, t3_title_row, fill=FILL_SUMMARY_HDR_DARK)
        c_t3t = ws.cell(row=t3_title_row, column=1, value="TABLE 3: CLO ATTAINMENT & CQI SUMMARY")
        c_t3t.font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
        c_t3t.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

        cur_row += 1
        t3_hdr_row = cur_row
        ws.row_dimensions[t3_hdr_row].height = 28.0
        t3_headers = [
            "CLO Code",
            "CLO Statement",
            "Aligned PI / PGO / IGA / CDIO",
            "Mapped FA / SA Items",
            "Target (%)",
            "Evaluated (N)",
            "Met Target (N)",
            "Attainment (%)",
            "Gap (%)",
            "Status",
            "Remarks / Action Taken (CQI)",
        ]
        for col_idx, hdr_text in enumerate(t3_headers, start=1):
            if col_idx == 11 and last_col_idx > 11:
                ws.merge_cells(f"K{t3_hdr_row}:{last_col_let}{t3_hdr_row}")
                _apply_box_border(ws, 11, t3_hdr_row, last_col_idx, t3_hdr_row, fill=FILL_SUMMARY_HDR_LIGHT)
                cell_h = ws.cell(row=t3_hdr_row, column=11, value=hdr_text)
            else:
                cell_h = ws.cell(row=t3_hdr_row, column=col_idx, value=hdr_text)
                cell_h.fill = FILL_SUMMARY_HDR_LIGHT
                cell_h.border = THIN_BOX_BORDER
            cell_h.font = Font(name="Arial", size=9.0, bold=True, color="000000")
            cell_h.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

        cur_row += 1
        if not outcomes:
            ws.merge_cells(f"A{cur_row}:{last_col_let}{cur_row}")
            _apply_box_border(ws, 1, cur_row, last_col_idx, cur_row, fill=FILL_NOTICE)
            c_no_clo = ws.cell(row=cur_row, column=1, value=UNMAPPED_CLO_NOTICE_TEXT)
            c_no_clo.font = Font(name="Arial", size=9.0, bold=True, color="7F4F00")
            c_no_clo.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            ws.row_dimensions[cur_row].height = 28.0
            cur_row += 1
        else:
            remarks_map = _extract_clo_remarks_map(doc, bp_dict)
            action_taken_map = _extract_clo_report_field_map(bp_dict, "action_taken_by_clo")
            actions_needed_map = _extract_clo_report_field_map(bp_dict, "actions_needed_by_clo")

            for idx_co, co in enumerate(outcomes):
                r_sum = cur_row
                row_fill = FILL_WHITE if idx_co % 2 == 0 else FILL_SUMMARY_ROW_ALT
                co_id = str(co.co_id or f"CLO{idx_co + 1}").strip()
                co_id_up = co_id.upper()
                raw_co = raw_outcomes_by_id.get(co_id_up, {})
                metric_co = clo_metrics_by_id.get(co_id_up, {})

                clo_stmt = str(getattr(co, "description", "") or raw_co.get("description") or "").strip()
                aligned_str = _resolve_clo_alignments_text(co, raw_co, bp_dict)

                mapped_items_list = norm_fa_sa_items.get(co_id_up, [])
                if not mapped_items_list:
                    mapped_items_list = [
                        str(pr.get("code") or "").strip()
                        for pr in plan_rows
                        if (pr.get("clo_aligned") or {}).get(co.co_id)
                        and str(pr.get("code") or "").strip()
                    ]
                mapped_items_str = ", ".join(mapped_items_list) if mapped_items_list else "Unmapped"

                tgt_dec = _resolve_target_decimal(co, raw_co)

                remark_parts: List[str] = []
                seen_norm = set()

                def _append_cqi(prefix: str, val: str) -> None:
                    v_clean = str(val or "").strip()
                    if not v_clean:
                        return
                    vk = re.sub(r"\s+", " ", v_clean).lower()
                    if vk in seen_norm:
                        return
                    seen_norm.add(vk)
                    remark_parts.append(f"{prefix}{v_clean}" if (prefix and remark_parts) else v_clean)

                _append_cqi("", remarks_map.get(co_id_up, ""))
                act_taken_txt = action_taken_map.get(co_id_up, "") or failed_actions_map.get(co_id_up, "")
                _append_cqi("Action Taken: ", act_taken_txt)
                act_needed_txt = actions_needed_map.get(co_id_up, "")
                if act_needed_txt and (
                    not remark_parts
                    or (metric_co.get("has_scores") and not metric_co.get("attained"))
                ):
                    _append_cqi("Action Needed: ", act_needed_txt)
                cqi_remark_str = "\n".join(remark_parts)

                _apply_box_border(ws, 1, r_sum, last_col_idx, r_sum, fill=row_fill)
                if last_col_idx > 11:
                    ws.merge_cells(f"K{r_sum}:{last_col_let}{r_sum}")

                c1 = ws.cell(row=r_sum, column=1, value=_safe_excel_text(co_id_up))
                c1.font = Font(name="Arial", size=9.0, bold=True, color="000000")
                c1.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

                c2 = ws.cell(row=r_sum, column=2, value=_safe_excel_text(clo_stmt))
                c2.font = Font(name="Arial", size=8.5, bold=False, color="000000")
                c2.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

                c3 = ws.cell(row=r_sum, column=3, value=_safe_excel_text(aligned_str))
                c3.font = Font(name="Arial", size=8.5, bold=False, color="000000")
                c3.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

                c4 = ws.cell(row=r_sum, column=4, value=_safe_excel_text(mapped_items_str))
                c4.font = Font(name="Arial", size=8.5, bold=False, color="000000")
                c4.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

                c5 = ws.cell(row=r_sum, column=5, value=tgt_dec)
                c5.font = Font(name="Arial", size=9.0, bold=False, color="000000")
                c5.alignment = Alignment(horizontal="center", vertical="center")
                c5.number_format = "0.0%"

                final_col_let = norm_final_col_map.get(co_id_up)
                c6 = ws.cell(row=r_sum, column=6)
                c7 = ws.cell(row=r_sum, column=7)
                if not is_unmapped and final_col_let and last_row >= first_row:
                    frng = f"{quoted_cr_sheet}!{final_col_let}${first_row}:{final_col_let}${last_row}"
                    c6.value = f"=IFERROR(COUNT({frng}),0)"
                    c7.value = f'=IFERROR(COUNTIF({frng},">="&{passing_str}),0)'
                else:
                    c6.value = 0
                    c7.value = 0
                c6.font = Font(name="Arial", size=9.0, bold=False, color="000000")
                c6.alignment = Alignment(horizontal="center", vertical="center")
                c6.number_format = "0"
                c7.font = Font(name="Arial", size=9.0, bold=False, color="000000")
                c7.alignment = Alignment(horizontal="center", vertical="center")
                c7.number_format = "0"

                tgt_ref = f"E{r_sum}"
                eval_ref = f"F{r_sum}"
                met_ref = f"G{r_sum}"
                att_ref = f"H{r_sum}"

                c8 = ws.cell(row=r_sum, column=8, value=f"=IFERROR({met_ref}/{eval_ref},0)")
                c8.font = Font(name="Arial", size=9.0, bold=True, color="000000")
                c8.alignment = Alignment(horizontal="center", vertical="center")
                c8.number_format = "0.00%"

                c9 = ws.cell(row=r_sum, column=9, value=f"=IF({eval_ref}=0,0,{att_ref}-{tgt_ref})")
                c9.font = Font(name="Arial", size=9.0, bold=False, color="000000")
                c9.alignment = Alignment(horizontal="center", vertical="center")
                c9.number_format = "+0.0%;-0.0%;0.0%"

                c10 = ws.cell(
                    row=r_sum,
                    column=10,
                    value=f'=IF({eval_ref}=0,"Pending",IF({att_ref}>={tgt_ref},"Met","Not Met"))',
                )
                c10.font = Font(name="Arial", size=9.0, bold=True, color="000000")
                c10.alignment = Alignment(horizontal="center", vertical="center")

                c11 = ws.cell(row=r_sum, column=11, value=_safe_excel_text(cqi_remark_str) if cqi_remark_str else "")
                c11.font = Font(name="Arial", size=8.5, bold=False, color="000000")
                c11.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

                extra_cols_w = (last_col_idx - 11) * 15 if last_col_idx > 11 else 0
                est_h_lines = max(
                    _estimate_text_lines(clo_stmt, col_chars=30),
                    _estimate_text_lines(aligned_str, col_chars=22),
                    _estimate_text_lines(mapped_items_str, col_chars=18),
                    _estimate_text_lines(cqi_remark_str, col_chars=40 + extra_cols_w),
                )
                ws.row_dimensions[r_sum].height = max(26.0, est_h_lines * 12.2 + 8.0)
                cur_row += 1

    # Spacer before Signatories
    ws.row_dimensions[cur_row].height = 14.0
    cur_row += 1

    # 7. Signatories Block (2 balanced boxes, strict approval gating)
    sig_info = _resolve_clo_signatories(doc, meta, faculty_name)

    if isinstance(superior_sig, dict):
        fac_sig_name = _safe_excel_text(
            superior_sig.get("faculty_name")
            or sig_info.get("faculty_name")
            or faculty_name
            or "FACULTY"
        ).upper()
        fac_role_str = _safe_excel_text(
            superior_sig.get("faculty_role")
            or faculty_rank
            or sig_info.get("faculty_role")
            or "Faculty"
        )
        fac_date_str = _format_date_prefixed(
            superior_sig.get("faculty_date_str") or sig_info.get("faculty_date_str") or ""
        )
        fac_sig_data = str(
            superior_sig.get("faculty_sig_data") or sig_info.get("faculty_sig_data") or ""
        ).strip()

        clo_is_approved = bool(superior_sig.get("clo_is_approved"))
        rev_name_str = _safe_excel_text(superior_sig.get("name") or "").upper()
        rev_role_str = _safe_excel_text(superior_sig.get("title") or "")
        if clo_is_approved:
            rev_sig_data = str(superior_sig.get("clo_sig_data") or "").strip()
            raw_clo_date = superior_sig.get("clo_date_str") or ""
            rev_date_str = _format_date_prefixed(raw_clo_date)
            reviewer_remarks = _safe_excel_text(
                superior_sig.get("clo_remarks") or superior_sig.get("remarks") or ""
            ).strip()
        else:
            rev_sig_data = ""
            rev_date_str = "Date:"
            reviewer_remarks = ""
    else:
        fac_sig_name = _safe_excel_text(sig_info["faculty_name"])
        fac_role_str = _safe_excel_text(sig_info["faculty_role"])
        fac_date_str = _format_date_prefixed(sig_info["faculty_date_str"])
        fac_sig_data = str(sig_info.get("faculty_sig_data") or "").strip()

        clo_is_approved = bool(sig_info.get("is_approved"))
        rev_name_str = _safe_excel_text(sig_info["reviewer_name"])
        rev_role_str = _safe_excel_text(sig_info["reviewer_role"])
        rev_sig_data = str(sig_info.get("reviewer_sig_data") or "").strip() if clo_is_approved else ""
        rev_date_str = _format_date_prefixed(sig_info.get("reviewer_date_str")) if clo_is_approved else "Date:"
        reviewer_remarks = _safe_excel_text(sig_info.get("reviewer_remarks") or "").strip() if clo_is_approved else ""

    if is_embedded or isinstance(superior_sig, dict):
        left_end_idx = last_col_idx // 2
        right_start_idx = left_end_idx + 1
    else:
        left_end_idx = 2
        right_start_idx = 4
    left_end_let = get_column_letter(left_end_idx)
    right_start_let = get_column_letter(right_start_idx)

    sig_r1 = cur_row
    sig_r2 = cur_row + 1
    sig_r3 = cur_row + 2
    sig_r4 = cur_row + 3
    sig_r5 = cur_row + 4

    ws.row_dimensions[sig_r1].height = 16.0
    ws.row_dimensions[sig_r2].height = 26.0 if (fac_sig_data or rev_sig_data) else 16.0
    ws.row_dimensions[sig_r3].height = 18.0
    ws.row_dimensions[sig_r4].height = 16.0
    ws.row_dimensions[sig_r5].height = 20.0

    _apply_box_border(ws, 1, sig_r1, left_end_idx, sig_r5, fill=FILL_WHITE)
    _apply_box_border(ws, right_start_idx, sig_r1, last_col_idx, sig_r5, fill=FILL_WHITE)

    ws.merge_cells(f"A{sig_r1}:{left_end_let}{sig_r1}")
    ws.merge_cells(f"{right_start_let}{sig_r1}:{last_col_let}{sig_r1}")
    c_sig_p = ws.cell(row=sig_r1, column=1, value="Prepared by:")
    c_sig_p.font = Font(name="Arial", size=10, bold=False, color="000000")
    c_sig_p.alignment = Alignment(horizontal="left", vertical="center")

    c_sig_r = ws.cell(row=sig_r1, column=right_start_idx, value="Reviewed and Noted by:")
    c_sig_r.font = Font(name="Arial", size=10, bold=False, color="000000")
    c_sig_r.alignment = Alignment(horizontal="left", vertical="center")

    # Optional digital e-signatures (reviewer strictly gated on approval)
    if fac_sig_data:
        _embed_sig_image_bytesio(ws, fac_sig_data, f"A{sig_r2}")
    if clo_is_approved and rev_sig_data:
        _embed_sig_image_bytesio(ws, rev_sig_data, f"{right_start_let}{sig_r2}")

    ws.merge_cells(f"A{sig_r3}:{left_end_let}{sig_r3}")
    ws.merge_cells(f"{right_start_let}{sig_r3}:{last_col_let}{sig_r3}")
    c_fn = ws.cell(row=sig_r3, column=1, value=fac_sig_name)
    c_fn.font = Font(name="Arial", size=10, bold=True, color="000000")
    c_fn.alignment = Alignment(horizontal="center", vertical="center")

    c_ph = ws.cell(row=sig_r3, column=right_start_idx, value=rev_name_str)
    c_ph.font = Font(name="Arial", size=10, bold=True, color="000000")
    c_ph.alignment = Alignment(horizontal="center", vertical="center")

    ws.merge_cells(f"A{sig_r4}:{left_end_let}{sig_r4}")
    ws.merge_cells(f"{right_start_let}{sig_r4}:{last_col_let}{sig_r4}")
    c_ft = ws.cell(row=sig_r4, column=1, value=fac_role_str)
    c_ft.font = Font(name="Arial", size=10, bold=False, color="000000")
    c_ft.alignment = Alignment(horizontal="center", vertical="center")

    c_pt = ws.cell(row=sig_r4, column=right_start_idx, value=rev_role_str)
    c_pt.font = Font(name="Arial", size=10, bold=False, color="000000")
    c_pt.alignment = Alignment(horizontal="center", vertical="center")

    ws.merge_cells(f"A{sig_r5}:{left_end_let}{sig_r5}")
    ws.merge_cells(f"{right_start_let}{sig_r5}:{last_col_let}{sig_r5}")
    c_fd = ws.cell(row=sig_r5, column=1, value=fac_date_str)
    c_fd.font = Font(name="Arial", size=10, bold=False, color="000000")
    c_fd.alignment = Alignment(horizontal="left", vertical="center")

    c_pd = ws.cell(row=sig_r5, column=right_start_idx, value=rev_date_str)
    c_pd.font = Font(name="Arial", size=10, bold=False, color="000000")
    c_pd.alignment = Alignment(horizontal="left", vertical="center")

    cur_row = sig_r5 + 1
    ws.row_dimensions[cur_row].height = 10.0
    cur_row += 1

    # 8. Actions Needed / Action Taken Boxes
    if failed_actions:
        left_act_val = "Actions Needed / Action Taken:\n" + "\n".join(
            f"• {_safe_excel_text(cid, escape_formula=False)}: {_safe_excel_text(txt, escape_formula=False)}"
            for cid, txt in failed_actions
        )
    else:
        left_act_val = "Actions Needed:"

    if clo_is_approved and reviewer_remarks:
        right_act_val = f"Actions Needed:\n{reviewer_remarks}"
    else:
        right_act_val = "Actions Needed:"

    act_row = cur_row
    if failed_actions or (clo_is_approved and reviewer_remarks):
        est_lines = max(
            _estimate_text_lines(left_act_val, col_chars=65 if is_embedded else 44),
            _estimate_text_lines(right_act_val, col_chars=65 if is_embedded else 58),
        )
        ws.row_dimensions[act_row].height = max(70.0, est_lines * 14.0 + 16.0)
    else:
        ws.row_dimensions[act_row].height = 70.0

    act_left_end_idx = left_end_idx if (is_embedded or isinstance(superior_sig, dict)) else 3
    act_right_start_idx = act_left_end_idx + 1
    act_left_end_let = get_column_letter(act_left_end_idx)
    act_right_start_let = get_column_letter(act_right_start_idx)

    ws.merge_cells(f"A{act_row}:{act_left_end_let}{act_row}")
    _apply_box_border(ws, 1, act_row, act_left_end_idx, act_row, fill=FILL_WHITE)
    c_act1 = ws.cell(row=act_row, column=1, value=_safe_excel_text(left_act_val))
    c_act1.font = Font(name="Arial", size=9.5, bold=False, color="000000")
    c_act1.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)

    ws.merge_cells(f"{act_right_start_let}{act_row}:{last_col_let}{act_row}")
    _apply_box_border(ws, act_right_start_idx, act_row, last_col_idx, act_row, fill=FILL_WHITE)
    c_act2 = ws.cell(row=act_row, column=act_right_start_idx, value=_safe_excel_text(right_act_val))
    c_act2.font = Font(name="Arial", size=9.5, bold=False, color="000000")
    c_act2.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)

    final_row = act_row

    # 9. Independent Print & Page Setup
    if is_embedded:
        ws.views.sheetView[0].tabSelected = False
        ws.views.sheetView[0].showGridLines = True
        ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
        ws.page_setup.paperSize = 9
        ws.page_setup.horizontalDpi = None
        ws.page_setup.verticalDpi = None
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.print_title_rows = "1:7"
        ws.print_area = f"A1:{last_col_let}{final_row}"
        ws.page_margins.left = 0.4
        ws.page_margins.right = 0.4
        ws.page_margins.top = 0.5
        ws.page_margins.bottom = 0.5
    else:
        ws.page_setup.orientation = ws.ORIENTATION_PORTRAIT
        ws.page_setup.paperSize = 9
        ws.page_setup.horizontalDpi = None
        ws.page_setup.verticalDpi = None
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.page_margins.left = 0.5
        ws.page_margins.right = 0.5
        ws.page_margins.top = 0.6
        ws.page_margins.bottom = 0.6

    return ws


def generate_clo_evaluation_excel_bytes(
    blueprint: SyllabusBlueprint,
    doc: Optional[Dict[str, Any]] = None,
) -> bytes:
    """
    Generates the official FM-USeP-MID-10 Course Learning Outcome Evaluation Result
    Excel spreadsheet matching the controlled sample file (standalone Portrait A4 workbook).
    """
    wb = openpyxl.Workbook()
    append_clo_evaluation_worksheet(
        wb,
        blueprint,
        doc=doc,
        sheet_title="CLO Evaluation Result",
        class_record_sheet_name=None,
    )
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
