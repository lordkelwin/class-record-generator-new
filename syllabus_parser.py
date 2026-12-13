import base64
import io
import json
import logging
import os
import re
import statistics
import subprocess
import tempfile
from typing import Any, Dict, List, Optional, Tuple
import pdfplumber
from pypdf import PdfReader
import requests

logger = logging.getLogger(__name__)

from models import (
    SyllabusBlueprint,
    CourseMetadata,
    TermConfig,
    CourseOutcome,
    AssessmentCategory,
    AssessmentItem,
    CQIPlan,
    get_default_cqi_indicators,
)
from sample_syllabus import get_default_sample_students
from program_structures import get_program_structure


def _clean_pdf_table(tbl: Any) -> List[List[str]]:
    """Normalizes whitespace in extracted PDF table rows and drops blank rows."""
    cleaned_tbl: List[List[str]] = []
    for row in tbl or []:
        if not row:
            continue
        cleaned_row = [re.sub(r"\s+", " ", (cell or "")).strip() for cell in row]
        if any(cleaned_row):
            cleaned_tbl.append(cleaned_row)
    return cleaned_tbl


def _norm_table_hdr_cell(val: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(val or "").lower()).strip()


def _classify_syllabus_table_header(row: List[str]) -> str:
    """Identifies known multi-page USeP syllabus table header types, or '' if not a header."""
    if not row:
        return ""
    norm_cells = [_norm_table_hdr_cell(c) for c in row]
    non_empty = [c for c in norm_cells if c]
    if len(non_empty) < 2:
        return ""

    first = non_empty[0]
    # Data-row anchors must never be misclassified as headers
    if re.match(r"^(?:weeks?\s*\d+|wks?\s*\d+|clo\s*\d+|co\s*\d+|cilo\s*\d+|fa\s*\d+|sa\s*\d+|ma\s*\d+|ref\s*\d+|sdg\s*\d+)$", first):
        return ""

    joined = " ".join(non_empty)
    lp_hits = sum(
        1
        for kw in (
            "week",
            "weeks",
            "hour",
            "hours",
            "time frame",
            "timeframe",
            "topic",
            "topics",
            "ilo",
            "intended learning",
            "tla",
            "teaching",
            "required reading",
            "assessment",
        )
        if kw in joined
    )
    if lp_hits >= 2 or any(k in joined for k in ("time frame", "intended learning", "assessment activit", "teaching and learning")):
        return "learning_plan"

    clo_hits = sum(
        1
        for kw in (
            "course learning outcome",
            "course outcome",
            "performance indicator",
            "pgo",
            "program outcome",
            "graduate outcome",
            "iga",
            "ied",
            "i e d",
            "clo",
        )
        if kw in joined
    )
    if clo_hits >= 2 or "course learning outcome" in joined or "performance indicator" in joined:
        return "clo_matrix"

    rub_hits = sum(
        1
        for kw in ("criteria", "criterion", "excellent", "very good", "satisfactory", "needs improvement", "exemplary", "proficient", "developing")
        if kw in joined
    )
    if rub_hits >= 2:
        return "rubric"

    act_hits = sum(1 for kw in ("code", "activity", "description", "weight", "assessment") if kw in joined)
    if act_hits >= 3 and "week" not in joined and "topic" not in joined:
        return "assessment_activities"

    if ("ref" in joined or "reference" in joined) and any(k in joined for k in ("code", "author", "title", "reference", "edition", "year")):
        return "references"

    if any(k in joined for k in ("policy", "policies", "classroom")) and any(k in joined for k in ("no", "number", "title", "area", "description", "details")):
        return "policies"

    return ""


def _table_headers_match(hdr_a: List[str], hdr_b: List[str]) -> bool:
    """Returns True if two table header rows represent the same logical table schema."""
    na = [_norm_table_hdr_cell(c) for c in (hdr_a or []) if _norm_table_hdr_cell(c)]
    nb = [_norm_table_hdr_cell(c) for c in (hdr_b or []) if _norm_table_hdr_cell(c)]
    if len(na) < 2 or len(nb) < 2:
        return False
    if na == nb:
        return True

    kind_a = _classify_syllabus_table_header(hdr_a)
    kind_b = _classify_syllabus_table_header(hdr_b)
    if kind_a and kind_b:
        return kind_a == kind_b

    toks_a = {t for c in na for t in c.split() if len(t) > 1}
    toks_b = {t for c in nb for t in c.split() if len(t) > 1}
    if not toks_a or not toks_b:
        return False
    overlap = len(toks_a & toks_b) / float(max(len(toks_a), len(toks_b)))
    return overlap >= 0.72


def _looks_like_table_continuation(first_row: List[str], prev_kind: str, prev_cols: int) -> bool:
    """Checks whether a headerless table fragment on the next page continues the previous table."""
    if not first_row or len(first_row) < 2:
        return False
    row_kind = _classify_syllabus_table_header(first_row)
    if row_kind and prev_kind and row_kind != prev_kind:
        return False
    if row_kind and not prev_kind:
        return False

    non_empty = [c.strip() for c in first_row if c and c.strip()]
    if not non_empty:
        return False
    c0 = non_empty[0]
    joined = " ".join(non_empty)

    # Do not merge new metadata key-value blocks into structured tables
    if re.match(r"^(?:Part\s+[IVX]+|Course\s+(?:Information|Description)|Faculty\s+Information|Grading\s+System|References?|Classroom\s+Policies?)\b", c0, re.I):
        return False

    if prev_kind == "learning_plan":
        if re.match(r"^(?:Weeks?|Wks?\.?)\s*\d+|\d+\s*(?:hrs?|hours?)\b", c0, re.I):
            return True
        return len(non_empty) >= 2

    if prev_kind == "clo_matrix":
        if re.match(r"^(?:CLO|CO|CILO)\s*[-#]?\s*\d+\b", c0, re.I):
            return True
        if re.search(r"\b(?:PGO|IGA\d+|I|E|D)\b", joined):
            return True
        return len(non_empty) >= 3

    if prev_kind in ("rubric", "assessment_activities"):
        return len(non_empty) >= 2

    if prev_kind == "references":
        return bool(re.match(r"^Ref\s*\d+\b", c0, re.I))

    if prev_kind == "policies":
        return bool(re.match(r"^\d{1,2}[.)]?$", c0))

    # Generic wide table (>= 3 cols) with matching column count and multi-cell data row
    if prev_cols >= 3 and len(non_empty) >= 2:
        if re.match(r"^(?:Weeks?|Wks?\.?)\s*\d+|^(?:CLO|CO|CILO|FA|SA|MA|Ref)\s*\d+\b", c0, re.I):
            return True
        if prev_cols >= 4 and len(first_row) == prev_cols:
            return True

    return False


def _modal_table_cols(tbl: List[List[str]]) -> int:
    if not tbl:
        return 0
    counts: Dict[int, int] = {}
    for r in tbl:
        counts[len(r)] = counts.get(len(r), 0) + 1
    return max(counts.items(), key=lambda kv: (kv[1], kv[0]))[0]


def _normalize_table_width(tbl: List[List[str]], width: int) -> List[List[str]]:
    out: List[List[str]] = []
    for row in tbl:
        r = list(row)
        if len(r) < width:
            r.extend([""] * (width - len(r)))
        out.append(r)
    return out


def merge_multipage_tables(
    tables: List[List[List[str]]],
    *,
    page_numbers: Optional[List[int]] = None,
) -> List[List[List[str]]]:
    """
    Merges cross-page continuation tables sequentially across consecutive PDF pages.
    Detects repeated header rows (e.g., Learning Plan & CLO-PI-PGO-IGA matrices) and
    strips duplicate headers before appending continuation rows, while also merging
    headerless continuation blocks with compatible column schemas.
    """
    if not tables:
        return []

    merged: List[List[List[str]]] = []
    tail_kind = ""
    tail_hdr: List[str] = []
    tail_cols = 0
    tail_page: Optional[int] = None

    for idx, raw_tbl in enumerate(tables):
        tbl = _clean_pdf_table(raw_tbl)
        if not tbl:
            continue

        curr_page = page_numbers[idx] if (page_numbers is not None and idx < len(page_numbers)) else None
        curr_cols = _modal_table_cols(tbl)
        curr_hdr = tbl[0]
        curr_kind = _classify_syllabus_table_header(curr_hdr)

        if merged:
            page_ok = True
            if curr_page is not None and tail_page is not None:
                if curr_page > tail_page + 1:
                    page_ok = False
                elif curr_page == tail_page:
                    # On the same page, only merge if an explicit matching header was split across blocks
                    page_ok = _table_headers_match(tail_hdr, curr_hdr) or (
                        len(tbl) >= 2 and _table_headers_match(tail_hdr, tbl[1])
                    )

            if page_ok:
                # Case 1: Repeated header row (at row 0 or row 1 after a page banner)
                repeat_strip_rows = 0
                if _table_headers_match(tail_hdr, curr_hdr):
                    repeat_strip_rows = 1
                elif len(tbl) >= 2 and _table_headers_match(tail_hdr, tbl[1]):
                    repeat_strip_rows = 2

                if repeat_strip_rows > 0 and abs(curr_cols - tail_cols) <= 1:
                    cont_rows = tbl[repeat_strip_rows:]
                    target_cols = max(tail_cols, curr_cols)
                    if target_cols > tail_cols:
                        merged[-1] = _normalize_table_width(merged[-1], target_cols)
                    if cont_rows:
                        merged[-1].extend(_normalize_table_width(cont_rows, target_cols))
                    tail_cols = target_cols
                    if curr_page is not None:
                        tail_page = curr_page
                    continue

                # Case 2: Headerless continuation table on next page
                if (
                    (curr_page is None or tail_page is None or curr_page == tail_page + 1)
                    and abs(curr_cols - tail_cols) <= 1
                    and _looks_like_table_continuation(curr_hdr, tail_kind, tail_cols)
                ):
                    target_cols = max(tail_cols, curr_cols)
                    if target_cols > tail_cols:
                        merged[-1] = _normalize_table_width(merged[-1], target_cols)
                    merged[-1].extend(_normalize_table_width(tbl, target_cols))
                    tail_cols = target_cols
                    if curr_page is not None:
                        tail_page = curr_page
                    continue

        norm_tbl = _normalize_table_width(tbl, curr_cols)
        merged.append(norm_tbl)
        tail_hdr = norm_tbl[0]
        tail_kind = curr_kind
        tail_cols = curr_cols
        tail_page = curr_page

    return merged


def _render_pdf_page_images(
    pdf_path: str,
    page_idx: int,
    *,
    dpi: int = 300,
    fitz_doc: Any = None,
    pypdf_reader: Any = None,
) -> Tuple[List[bytes], str, List[str]]:
    """
    Renders a scanned/low-text PDF page at high DPI (default 300) using PyMuPDF (fitz),
    falling back to pdf2image (Poppler) and then pypdf embedded page images.
    """
    warnings: List[str] = []
    images_out: List[bytes] = []

    # 1. Primary: PyMuPDF (fitz) 300 DPI page rasterization
    if fitz_doc is not None and page_idx < getattr(fitz_doc, "page_count", 0):
        pix = None
        try:
            fitz_page = fitz_doc[page_idx]
            pix = fitz_page.get_pixmap(dpi=dpi)
            img_bytes = pix.tobytes("png")
            if img_bytes:
                return [img_bytes], "pymupdf", warnings
        except Exception as exc:
            warnings.append(f"PyMuPDF render fallback on page {page_idx + 1}: {exc}")
        finally:
            pix = None

    # 2. Fallback 1: pdf2image (Poppler) 300 DPI conversion
    try:
        from pdf2image import convert_from_path  # type: ignore

        pil_pages = convert_from_path(
            pdf_path,
            dpi=dpi,
            first_page=page_idx + 1,
            last_page=page_idx + 1,
        )
        for pil_pg in pil_pages or []:
            buf = io.BytesIO()
            pil_pg.save(buf, format="PNG")
            images_out.append(buf.getvalue())
        if images_out:
            return images_out, "pdf2image", warnings
    except Exception as exc:
        if fitz_doc is not None:
            warnings.append(f"pdf2image fallback skipped on page {page_idx + 1}: {exc}")

    # 3. Fallback 2: pypdf embedded page images (zero-binary pure-Python fallback)
    if pypdf_reader is not None and page_idx < len(getattr(pypdf_reader, "pages", [])):
        try:
            page_obj = pypdf_reader.pages[page_idx]
            for img_file in getattr(page_obj, "images", None) or []:
                raw_img = getattr(img_file, "data", None)
                if raw_img:
                    images_out.append(raw_img)
            if images_out:
                return images_out, "pypdf_embedded_images", warnings
        except Exception as exc:
            warnings.append(f"pypdf embedded image extraction failed on page {page_idx + 1}: {exc}")

    return [], "none", warnings


def _gemini_vision_transcribe_page(
    img_bytes: bytes,
    *,
    page_num: int,
    ocr_mode: str,
    gemini_api_key: str,
) -> Tuple[str, List[List[List[str]]], str]:
    """Optional Gemini Vision per-page OCR transcription for scanned PDF pages."""
    prep = preprocess_ocr_image(img_bytes, enable_deskew=True)
    buf = io.BytesIO()
    prep["gray_image"].save(buf, format="PNG")
    img_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    mode = str(ocr_mode or "").strip().lower()
    model_id = "gemini-2.5-pro" if "pro" in mode else "gemini-2.5-flash"
    prompt = (
        f"Transcribe page {page_num} of this engineering course syllabus (USeP FM-USeP-MID-01) verbatim.\n"
        "Preserve all headings, key-value fields, and tables. Render every table row using pipe separators `|` "
        "(one row per line, keeping empty cells if needed) without markdown code fences or commentary."
    )
    resp = requests.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent?key={gemini_api_key}",
        json={
            "contents": [{
                "parts": [
                    {"text": prompt},
                    {"inline_data": {"mime_type": "image/png", "data": img_b64}},
                ]
            }]
        },
        timeout=45,
    )
    if not resp.ok:
        raise RuntimeError(f"Specialized Vision model returned HTTP {resp.status_code}.")

    raw_text = (
        resp.json()
        .get("candidates", [{}])[0]
        .get("content", {})
        .get("parts", [{}])[0]
        .get("text", "")
        .strip()
    )
    raw_text = re.sub(r"^```(?:markdown|text)?\s*|\s*```$", "", raw_text, flags=re.IGNORECASE).strip()

    # Extract pipe-delimited table blocks from transcribed output
    parsed_tables: List[List[List[str]]] = []
    cur_tbl: List[List[str]] = []
    for ln in raw_text.splitlines():
        s = ln.strip()
        if "|" in s and len([p for p in s.split("|")]) >= 2:
            if re.fullmatch(r"[\s|:\-]+", s):
                continue
            cells = [c.strip() for c in s.strip("|").split("|")]
            if any(cells):
                cur_tbl.append(cells)
        else:
            if cur_tbl:
                parsed_tables.append(cur_tbl)
                cur_tbl = []
    if cur_tbl:
        parsed_tables.append(cur_tbl)

    return raw_text, parsed_tables, model_id


def extract_pdf_multipage_with_diagnostics(
    pdf_path: str,
    *,
    section_key: str = "full_syllabus",
    ocr_mode: str = "default",
    gemini_api_key: str = "",
    explicit_gemini_key: str = "",
) -> Dict[str, Any]:
    """
    Hybrid Digital + Scanned Multi-Page PDF Syllabus Extraction Pipeline.
    Processes every page (1..N) individually:
      - Path A (Native/Digital): extracts layout-preserving text & tables via pdfplumber
        (with fitz/pypdf fallback) when the page has >= 45 alphanumeric chars or meaningful multi-cell tables.
      - Path B (Scanned/Low-Text): renders the page at 300 DPI (PyMuPDF -> pdf2image -> pypdf images),
        runs adaptive preprocessing + layout-aware built-in OCR (or optional Gemini Vision override).
    Merges cross-page continuation tables (Learning Plan, CLO matrix, etc.) and returns rich diagnostics.
    """
    render_dpi = 300
    mode = str(ocr_mode or "default").strip().lower()
    g_key = str(gemini_api_key or "").strip()
    exp_key = str(explicit_gemini_key or "").strip()
    use_gemini_vision = bool(g_key and (mode.startswith("gemini") or bool(exp_key)))

    fitz_doc = None
    plumber_pdf = None
    pypdf_reader = None

    try:
        try:
            import fitz  # type: ignore

            fitz_doc = fitz.open(pdf_path)
        except Exception:
            fitz_doc = None

        try:
            plumber_pdf = pdfplumber.open(pdf_path)
        except Exception:
            plumber_pdf = None

        try:
            pypdf_reader = PdfReader(pdf_path)
        except Exception:
            pypdf_reader = None

        page_count = max(
            len(plumber_pdf.pages) if plumber_pdf is not None else 0,
            getattr(fitz_doc, "page_count", 0) if fitz_doc is not None else 0,
            len(pypdf_reader.pages) if pypdf_reader is not None else 0,
        )

        if page_count == 0:
            return {
                "raw_text": "",
                "tables": [],
                "engine": "pdf_native_layout",
                "diagnostics": {
                    "page_count": 0,
                    "native_pages": 0,
                    "ocr_pages": 0,
                    "dpi": render_dpi,
                    "tables_found": 0,
                    "tables_merged": 0,
                    "engine": "pdf_native_layout",
                    "ocr_engines_used": [],
                    "page_breakdown": [],
                },
            }

        page_text_parts: List[str] = []
        raw_tables: List[List[List[str]]] = []
        table_pages: List[int] = []
        page_breakdown: List[Dict[str, Any]] = []
        native_pages = 0
        ocr_pages = 0
        ocr_engines_used: List[str] = []
        gemini_models_used: List[str] = []
        fatal_gemini_error = ""

        for p_idx in range(page_count):
            page_num = p_idx + 1
            page_warnings: List[str] = []
            native_text = ""
            page_native_tables: List[List[List[str]]] = []

            # Path A attempt: pdfplumber text + tables, with fitz & pypdf text fallbacks
            if plumber_pdf is not None and p_idx < len(plumber_pdf.pages):
                try:
                    p_page = plumber_pdf.pages[p_idx]
                    native_text = p_page.extract_text() or ""
                    for tbl in (p_page.extract_tables() or []):
                        cleaned_tbl = _clean_pdf_table(tbl)
                        if cleaned_tbl:
                            page_native_tables.append(cleaned_tbl)
                except Exception as exc:
                    page_warnings.append(f"pdfplumber extraction issue on page {page_num}: {exc}")

            if not native_text.strip() and fitz_doc is not None and p_idx < getattr(fitz_doc, "page_count", 0):
                try:
                    native_text = fitz_doc[p_idx].get_text("text") or ""
                except Exception:
                    pass

            if not native_text.strip() and pypdf_reader is not None and p_idx < len(pypdf_reader.pages):
                try:
                    native_text = pypdf_reader.pages[p_idx].extract_text() or ""
                except Exception:
                    pass

            alnum_chars = sum(1 for ch in native_text if ch.isalnum())
            table_alnum_chars = sum(
                1 for tbl in page_native_tables for row in tbl for cell in row for ch in cell if ch.isalnum()
            )
            has_meaningful_tables = (
                any(len(row) >= 2 for tbl in page_native_tables for row in tbl)
                and table_alnum_chars >= 20
            )

            if alnum_chars >= 45 or has_meaningful_tables:
                # Path A: Native Digital Page
                native_pages += 1
                txt_clean = native_text.strip()
                if not txt_clean and page_native_tables:
                    txt_clean = "\n".join(
                        " | ".join(c for c in row)
                        for tbl in page_native_tables
                        for row in tbl
                    )
                if txt_clean:
                    page_text_parts.append(f"--- Page {page_num} ---\n{txt_clean}")
                for tbl in page_native_tables:
                    raw_tables.append(tbl)
                    table_pages.append(page_num)
                page_breakdown.append({
                    "page": page_num,
                    "mode": "native",
                    "chars": len(txt_clean),
                    "tables": len(page_native_tables),
                    "warnings": page_warnings,
                })
                continue

            # Path B: Scanned / Image-Only / Low-Text Page (300 DPI render + OCR)
            ocr_pages += 1
            page_imgs, render_src, render_warns = _render_pdf_page_images(
                pdf_path,
                p_idx,
                dpi=render_dpi,
                fitz_doc=fitz_doc,
                pypdf_reader=pypdf_reader,
            )
            page_warnings.extend(render_warns)

            if not page_imgs:
                txt_fallback = native_text.strip()
                if txt_fallback:
                    page_text_parts.append(f"--- Page {page_num} ---\n{txt_fallback}")
                page_warnings.append(
                    "Could not rasterize scanned page (PyMuPDF/pdf2image/embedded images unavailable)."
                )
                page_breakdown.append({
                    "page": page_num,
                    "mode": "ocr",
                    "chars": len(txt_fallback),
                    "tables": 0,
                    "warnings": page_warnings,
                })
                continue

            page_ocr_texts: List[str] = []
            page_ocr_tables: List[List[List[str]]] = []
            page_ocr_engines: List[str] = []

            for raw_img_bytes in page_imgs:
                used_page_gemini = False
                if use_gemini_vision:
                    try:
                        g_txt, g_tbls, model_id = _gemini_vision_transcribe_page(
                            raw_img_bytes,
                            page_num=page_num,
                            ocr_mode=mode,
                            gemini_api_key=g_key,
                        )
                        used_page_gemini = True
                        ocr_engines_used.append("gemini_vision")
                        page_ocr_engines.append("gemini_vision")
                        gemini_models_used.append(model_id)
                        if g_txt:
                            page_ocr_texts.append(g_txt)
                        if g_tbls:
                            page_ocr_tables.extend(g_tbls)
                    except Exception as exc:
                        page_warnings.append(f"Gemini Vision page {page_num} failed: {exc}")
                        if mode.startswith("gemini"):
                            fatal_gemini_error = str(exc)

                if not used_page_gemini and not (use_gemini_vision and mode.startswith("gemini")):
                    try:
                        ocr_res = run_built_in_ocr(raw_img_bytes, section_key=section_key)
                        eng = ocr_res.get("engine") or "built_in_default_ocr"
                        ocr_engines_used.append(eng)
                        page_ocr_engines.append(eng)
                        if ocr_res.get("raw_text"):
                            page_ocr_texts.append(ocr_res["raw_text"])
                        if ocr_res.get("tables"):
                            page_ocr_tables.extend(ocr_res["tables"])
                    except Exception as exc:
                        page_warnings.append(f"OCR failed on page {page_num} ({render_src}): {exc}")

            combined_ocr_txt = "\n\n".join(t for t in page_ocr_texts if t.strip()).strip()
            if not combined_ocr_txt and native_text.strip():
                combined_ocr_txt = native_text.strip()
                page_warnings.append("OCR yielded no text; preserved sparse native text.")
            elif not combined_ocr_txt:
                page_warnings.append("No readable text detected via OCR on this page.")

            if combined_ocr_txt:
                page_text_parts.append(f"--- Page {page_num} (OCR) ---\n{combined_ocr_txt}")
            for tbl in page_ocr_tables:
                cleaned_tbl = _clean_pdf_table(tbl)
                if cleaned_tbl:
                    raw_tables.append(cleaned_tbl)
                    table_pages.append(page_num)

            page_breakdown.append({
                "page": page_num,
                "mode": "ocr",
                "engine": page_ocr_engines[-1] if page_ocr_engines else "built_in_default_ocr",
                "ocr_engines": list(dict.fromkeys(page_ocr_engines)),
                "chars": len(combined_ocr_txt),
                "tables": len(page_ocr_tables),
                "warnings": page_warnings,
            })

        merged_tables = merge_multipage_tables(raw_tables, page_numbers=table_pages)
        tables_found = len(raw_tables)
        tables_merged = max(0, tables_found - len(merged_tables))
        unique_ocr_engines = list(dict.fromkeys(ocr_engines_used))

        if ocr_pages > 0 and native_pages > 0:
            overall_engine = "hybrid_pdf_gemini_vision" if "gemini_vision" in unique_ocr_engines else "hybrid_pdf_ocr"
        elif ocr_pages > 0:
            overall_engine = unique_ocr_engines[-1] if unique_ocr_engines else "built_in_default_ocr"
        else:
            overall_engine = "pdf_native_layout"

        res_dict: Dict[str, Any] = {
            "raw_text": "\n\n".join(page_text_parts),
            "tables": merged_tables,
            "engine": overall_engine,
            "diagnostics": {
                "page_count": page_count,
                "native_pages": native_pages,
                "ocr_pages": ocr_pages,
                "dpi": render_dpi,
                "tables_found": tables_found,
                "tables_merged": tables_merged,
                "engine": overall_engine,
                "ocr_engines_used": unique_ocr_engines,
                "page_breakdown": page_breakdown,
            },
        }
        if gemini_models_used:
            res_dict["model"] = gemini_models_used[-1]
        if fatal_gemini_error and not res_dict["raw_text"]:
            res_dict["error"] = fatal_gemini_error
        return res_dict
    finally:
        if fitz_doc is not None:
            try:
                fitz_doc.close()
            except Exception:
                pass
        if plumber_pdf is not None:
            try:
                plumber_pdf.close()
            except Exception:
                pass


def extract_pdf_content(pdf_path: str) -> Tuple[str, List[List[List[str]]]]:
    """Extracts full text and merged multi-page tables from a PDF file via hybrid native+OCR pipeline."""
    res = extract_pdf_multipage_with_diagnostics(pdf_path, section_key="full_syllabus")
    return res.get("raw_text", ""), res.get("tables", [])


def _non_empty_cells(row: List[str]) -> List[str]:
    return [c.strip() for c in row if c and c.strip() and c.strip() != ":"]


def _parse_metadata_from_text_and_tables(text: str, tables: List[List[List[str]]], notes: List[str]) -> CourseMetadata:
    meta = CourseMetadata()

    if "University of Southeastern Philippines" in text:
        meta.university = "University of Southeastern Philippines"
        meta.college = "COLLEGE OF ENGINEERING"
        meta.address = "Iñigo St., Bo. Obrero, Davao City 8000"

    sem_val = ""
    ay_val = ""

    # Inspect tables for key-value pairs (handling ':' or empty spacer columns)
    for tbl in tables:
        for row in tbl:
            cells = _non_empty_cells(row)
            if len(cells) < 2:
                continue
            key = cells[0].lower().rstrip(":").strip()
            val = cells[1].strip()
            if not val:
                continue

            if key in ("course code", "subject code") and len(val) < 25:
                meta.course_code = val
            elif key in ("course title", "course name", "subject title"):
                meta.course_title = val
            elif key in ("college", "college / school"):
                meta.college = val
            elif key in ("department", "department / program"):
                meta.department = val
            elif key in ("course description", "description"):
                meta.course_description = val
            elif key in ("pre-requisite", "prerequisite", "prerequisites", "pre-requisites"):
                meta.prerequisites = val
            elif key in ("co-requisite", "corequisite", "corequisites", "co-requisites"):
                meta.corequisites = val
            elif key in ("no. of hours", "contact hours", "number of hours"):
                meta.contact_hours = val
            elif key in ("consultation hours", "consultation schedule"):
                meta.consultation_hours = val
            elif key in ("email address", "email", "e-mail"):
                meta.faculty_email = val
            elif key in ("contact number", "contact no.", "telephone"):
                meta.faculty_contact = val
            elif key in ("class schedule", "schedule"):
                meta.schedule = val
            elif key in ("credit", "credit units", "units"):
                meta.credit_units = val
                if "lab" in val.lower() and "lec" not in val.lower():
                    meta.lec_lab = "Laboratory"
                elif "lec" in val.lower() and "lab" in val.lower():
                    meta.lec_lab = "Lecture/Laboratory"
                else:
                    meta.lec_lab = "Lecture"
            elif key == "semester":
                sem_val = val
            elif key in ("academic year", "a.y.", "sy"):
                ay_val = val
            elif "semester" in key and ("a.y" in key or "year" in key):
                meta.semester_ay = val
            elif key == "section":
                meta.section = val
            elif key in ("faculty name", "instructor", "professor", "faculty"):
                if "reviewed" not in val.lower() and "approved" not in val.lower():
                    meta.faculty_name = val
            elif key == "program name":
                meta.program_name = val
                if "electrical" in val.lower():
                    meta.program_code = "EE"
                    meta.department = "Department of Electrical Engineering"
                    meta.section = "EE 2A"
                elif "civil" in val.lower():
                    meta.program_code = "CE"
                    meta.department = "Department of Civil Engineering"
                elif "electronics" in val.lower():
                    meta.program_code = "ECE"
                    meta.department = "Department of Electronics Engineering"
                elif "mechanical" in val.lower():
                    meta.program_code = "ME"
                    meta.department = "Department of Mechanical Engineering"
                elif "sanitary" in val.lower():
                    meta.program_code = "SE"
                    meta.department = "Department of Sanitary Engineering"
                elif "agricultural" in val.lower() or "biosystems" in val.lower():
                    meta.program_code = "ABE"
                    meta.department = "Department of Agricultural and Biosystems Engineering"
                elif "geodetic" in val.lower():
                    meta.program_code = "GE"
                    meta.department = "Department of Geodetic Engineering"
                elif "mining" in val.lower():
                    meta.program_code = "MinE"
                    meta.department = "Department of Mining Engineering"
                elif "geology" in val.lower():
                    meta.program_code = "BSGeo"
                    meta.department = "Department of Geology"
            elif key == "transmutation":
                if "50" in val:
                    meta.transmutation_base = 50
            elif key == "passing cutoff":
                m_pct = re.search(r"(\d{2}(?:\.\d+)?)\s*%", val)
                if m_pct:
                    meta.passing_percentage = float(m_pct.group(1))

    if sem_val and ay_val:
        meta.semester_ay = f"{sem_val}, A.Y. {ay_val}"
    elif sem_val:
        meta.semester_ay = sem_val

    # Parse Pre-requisite / Co-requisite strings into structured prereq_coreq_table rows
    parsed_reqs = []
    for req_label, raw_str in [("Pre-requisite", meta.prerequisites), ("Co-requisite", meta.corequisites)]:
        if raw_str and raw_str.strip().lower() not in ("none", "n/a", ""):
            for part in re.split(r"[;\n]+", raw_str):
                part = part.strip()
                if not part or part.lower() == "none":
                    continue
                if "–" in part or "-" in part:
                    sep = "–" if "–" in part else "-"
                    c_code, c_title = part.split(sep, 1)
                    parsed_reqs.append({
                        "req_type": req_label,
                        "course_code": c_code.strip(),
                        "course_title": c_title.strip(),
                    })
                else:
                    parsed_reqs.append({
                        "req_type": req_label,
                        "course_code": part,
                        "course_title": "",
                    })
    if parsed_reqs:
        meta.prereq_coreq_table = parsed_reqs

    # Extract SDG Alignment Table rows, References Table rows, and Assessment Activity rows from PDF tables
    sdg_rows = []
    ref_rows = []
    act_rows = []
    for tbl in tables:
        for row in tbl:
            cells = _non_empty_cells(row)
            if len(cells) >= 2:
                c0 = cells[0].strip()
                c1 = cells[1].strip()
                # Check SDG row e.g. "7: Affordable and Clean Energy" or "SDG 7: ..."
                if re.match(r"^(?:SDG\s*)?\d{1,2}\s*:\s+[A-Za-z]", c0, re.I) and len(c1) > 25:
                    sdg_rows.append({"sdg": c0, "description": c1})
                # Check Reference row e.g. "Ref01"
                elif re.match(r"^Ref\s*\d+$", c0, re.I) and len(c1) > 10:
                    ref_rows.append({"code": c0, "reference": c1})
                # Check Assessment Activity row e.g. "FA1" / "SA1" / "SA2" (exclude Part VIII weight rows like "40%")
                elif re.match(r"^(FA|SA)\d+$", c0, re.I) and len(cells) >= 4 and "%" not in c1:
                    a_type = "Formative" if c0.upper().startswith("FA") else "Summative"
                    act_rows.append({
                        "type": a_type,
                        "code": c0.upper(),
                        "activity": c1,
                        "description": cells[2].strip(),
                        "clo_aligned": cells[3].strip().replace("\n", ", "),
                    })

    if sdg_rows:
        meta.sdg_table = sdg_rows
    if ref_rows:
        meta.references_table = ref_rows
    if act_rows:
        meta.syllabus_assessment_activities = act_rows

    # Check Grade Equivalence Table for "< 75 = 5.00" or Base-50
    if re.search(r"<\s*75\s*=\s*5\.00", text) or re.search(r"Base[-\s]?50", text, re.I):
        meta.transmutation_base = 50
        meta.passing_percentage = 75.0

    # Signatories at the end of USeP Syllabus ("Prepared by: Reviewed by: Approved:\nELWIN JAY J. TANO CHARITO O. CLARO JOIE D. CATAYTAY")
    sig_match = re.search(
        r"Prepared\s+by:\s+Reviewed\s+by:\s+Approved:\s*\n\s*([^\n]+)",
        text,
        re.I,
    )
    if sig_match:
        sig_line = sig_match.group(1).strip()
        # Extract uppercase names if separated
        if meta.faculty_name and sig_line.upper().startswith(meta.faculty_name.upper()):
            rem = sig_line[len(meta.faculty_name):].strip()
            parts = re.split(r"\s{2,}", rem)
            if len(parts) >= 2:
                meta.program_head = parts[0].strip()
                meta.dean_name = parts[1].strip()
            else:
                # Split by middle initial pattern (e.g. "CHARITO O. CLARO JOIE D. CATAYTAY")
                m_two = re.match(r"^([A-Z\s]+\s[A-Z]\.\s+[A-Z]+)\s+([A-Z\s]+\s[A-Z]\.\s+[A-Z]+)$", rem)
                if m_two:
                    meta.program_head = m_two.group(1).strip()
                    meta.dean_name = m_two.group(2).strip()

    notes.append(
        f"Detected Course: {meta.course_code} – {meta.course_title} | Faculty: {meta.faculty_name} | "
        f"Transmutation: Base-{meta.transmutation_base} (Passing = {meta.passing_percentage:.0f} -> 3.00)."
    )
    return meta


def _parse_pgo_lookup(tables: List[List[List[str]]], program_code: str = "EE") -> Dict[str, Dict[str, str]]:
    """
    Extracts Program Graduate Outcomes (PGO) table from USeP syllabus,
    pre-seeded with the official Program Structure catalog for program_code.
    Returns dict mapping e.g. 'PGO a', 'a', 'PGO1', '1' -> {'pgo_code': 'PGO a', 'desc': 'a) Apply...', 'pi': 'a.1. Apply...', 'iga': 'IGA2'}
    """
    pgo_map: Dict[str, Dict[str, str]] = {}
    prog_struct = get_program_structure(program_code)
    for p in prog_struct.get("pgo_pi_catalog", []):
        p_code = p.get("pgo_code", "PGO a")
        p_letter = str(p.get("letter", "a")).lower()
        p_desc = p.get("description", "")
        first_pi = p["pis"][0] if p.get("pis") else {}
        entry = {
            "pgo_code": p_code,
            "desc": p_desc,
            "pi": first_pi.get("full_text", ""),
            "iga": first_pi.get("igas", p.get("igas", "IGA2")),
        }
        pgo_map[p_code.lower()] = entry
        pgo_map[p_letter] = entry

    for tbl in tables:
        for row in tbl:
            cells = _non_empty_cells(row)
            if len(cells) >= 3:
                m_pgo = re.match(r"^(?:PGO|SO|PO|GO)\s*[-:]?\s*([a-m]|\d{1,2})\b", cells[0], re.I)
                if m_pgo:
                    token = m_pgo.group(1).lower()
                    code = f"PGO{token}" if token.isdigit() else f"PGO {token}"
                    desc = cells[1]
                    if not token.isdigit() and not re.match(r"^[a-m]\)", desc.lower()):
                        desc = f"{token}) {desc}"
                    pi = cells[2] if len(cells) >= 3 else ""
                    iga = cells[3] if len(cells) >= 4 else ""
                    entry = {"pgo_code": code, "desc": desc, "pi": pi, "iga": iga}
                    pgo_map[code.lower()] = entry
                    pgo_map[token] = entry
    return pgo_map


def _parse_course_outcomes(
    text: str,
    tables: List[List[List[str]]],
    pgo_map: Dict[str, Dict[str, str]],
    notes: List[str],
) -> List[CourseOutcome]:
    outcomes: List[CourseOutcome] = []
    seen_ids = set()

    # 1. Inspect tables for CLO / CO rows (handling spacer cells)
    for tbl in tables:
        for row in tbl:
            cells = _non_empty_cells(row)
            if len(cells) < 2:
                continue
            first_col = cells[0]
            m_co = re.match(r"^(CLO|CO|CILO|ILO)\s*[-#]?\s*(\d+)$", first_col, re.I)
            if m_co:
                prefix = "CLO" if m_co.group(1).upper() == "CLO" else "CLO"
                co_id = f"{prefix}{m_co.group(2)}"
                desc = cells[1]
                if len(desc) < 12 or co_id in seen_ids:
                    continue

                pgo_code = "PGO a"
                grad_desc = "a) Apply knowledge of mathematics and sciences to solve engineering problems"
                pi_desc = "a.1. Apply concepts in mathematics to solve engineering problems."
                iga_str = "IGA2"
                target_score = 75.0
                target_class = 50.0

                for extra in cells[2:]:
                    m_p = re.search(r"(?:PGO|PO|SO|GO)\s*[-:]?\s*([a-m]|\d{1,2})\b", extra, re.I)
                    if m_p:
                        token = m_p.group(1).lower()
                        pgo_code = f"PGO{token}" if token.isdigit() else f"PGO {token}"
                        if token in pgo_map:
                            pgo_code = pgo_map[token]["pgo_code"]
                            grad_desc = pgo_map[token]["desc"]
                            pi_desc = pgo_map[token]["pi"] or pi_desc
                            iga_str = pgo_map[token]["iga"] or iga_str
                        elif pgo_code.lower() in pgo_map:
                            grad_desc = pgo_map[pgo_code.lower()]["desc"]
                            pi_desc = pgo_map[pgo_code.lower()]["pi"] or pi_desc
                            iga_str = pgo_map[pgo_code.lower()]["iga"] or iga_str
                    if re.match(r"^(?:[a-m]|\d{1,2})\.[1-9]\b", extra.strip(), re.I):
                        pi_desc = extra.strip()
                    if re.search(r"\bIGA\s*\d", extra, re.I) and len(extra.strip()) <= 25:
                        iga_str = extra.strip()
                    pcts = re.findall(r"(\d{2}(?:\.\d+)?)\s*%", extra)
                    if pcts:
                        val = float(pcts[0])
                        if target_score == 75.0:
                            target_score = val
                        else:
                            target_class = val

                outcomes.append(
                    CourseOutcome(
                        co_id=co_id,
                        description=desc,
                        program_outcomes=pgo_code,
                        graduate_outcome_desc=grad_desc,
                        performance_indicator=pi_desc,
                        iga_aligned=iga_str,
                        target_score_pct=target_score,
                        target_class_pass_pct=target_class,
                    )
                )
                seen_ids.add(co_id)

    # 2. Regex fallback on text lines if no table CLOs found
    if not outcomes:
        pattern = re.compile(
            r"(?:^|\n)\s*(CLO|CO|CILO)\s*[-#]?\s*(\d+)\s*[:.\-–]?\s*([^\n]+)",
            re.I,
        )
        for m in pattern.finditer(text):
            co_id = f"CLO{m.group(2)}"
            if co_id in seen_ids:
                continue
            desc = re.sub(r"\s+", " ", m.group(3)).strip()
            if len(desc) >= 20:
                outcomes.append(
                    CourseOutcome(
                        co_id=co_id,
                        description=desc[:300],
                        program_outcomes="PGO a",
                        graduate_outcome_desc="a) Apply knowledge of mathematics and sciences to solve engineering problems",
                        performance_indicator="a.1. Apply concepts in mathematics to solve engineering problems.",
                        iga_aligned="IGA2",
                        target_score_pct=75.0,
                        target_class_pass_pct=50.0,
                    )
                )
                seen_ids.add(co_id)

    if outcomes:
        co_summary = ", ".join([f"{c.co_id} -> {c.program_outcomes} ({c.performance_indicator.split('.')[0]}.{c.performance_indicator.split('.')[1] if '.' in c.performance_indicator else ''})" for c in outcomes])
        notes.append(f"Extracted {len(outcomes)} Course Learning Outcomes linked to PGO & Performance Indicators: {co_summary}.")
    else:
        notes.append("No explicit CLO table found in PDF; populated default USeP CLOs (CLO1 & CLO2).")
        outcomes = [
            CourseOutcome(
                "CLO1",
                "Given DC and AC circuit networks, the student will calculate unknown circuit variables by accurately solving necessary linear and differential equations.",
                "PGO a",
                "a) Apply knowledge of mathematics and sciences to solve engineering problems",
                "a.1. Apply concepts in mathematics to solve engineering problems.",
                "IGA2",
                75.0,
                50.0,
            ),
            CourseOutcome(
                "CLO2",
                "Given multi-source electrical networks and time-varying circuits, the student will determine equivalent circuits and complete electrical responses by correctly applying fundamental network theorems and circuit principles.",
                "PGO e",
                "e) Identify, formulate, and solve engineering problems",
                "e.2. Apply concepts, theories, and principles in solving engineering problem(s)",
                "IGA5",
                75.0,
                50.0,
            ),
        ]

    return outcomes


def _parse_terms_and_categories(
    text: str,
    tables: List[List[List[str]]],
    outcomes: List[CourseOutcome],
    notes: List[str],
) -> Tuple[List[TermConfig], List[AssessmentCategory], str]:
    co_ids = [c.co_id for c in outcomes] or ["CLO1", "CLO2"]

    # 1. Extract Assessment Activity definitions (Part VI: FA1, SA1, SA2, etc.)
    activity_defs: Dict[str, Dict[str, str]] = {}
    for tbl in tables:
        for row in tbl:
            cells = _non_empty_cells(row)
            if len(cells) >= 3:
                m_act = re.match(r"^([FS]A\d+)$", cells[0], re.I)
                if m_act and not re.match(r"^\d+(?:\.\d+)?\s*%$", cells[1]):
                    code = m_act.group(1).upper()
                    act_name = cells[1]
                    aligned_str = cells[-1]
                    clos = [f"CLO{n}" for n in re.findall(r"(?:CLO|CO)\s*(\d+)", aligned_str, re.I)]
                    activity_defs[code] = {
                        "name": act_name,
                        "clos": clos or co_ids,
                    }

    # 2. Extract Summative Weights from Part VIII (Grading System and Assessment Plan)
    sa_weights: Dict[str, float] = {}
    for tbl in tables:
        if len(tbl) < 2:
            continue
        hdr_str = " ".join(_non_empty_cells(tbl[0])).lower()
        if "assessment item" in hdr_str or "percentage of final" in hdr_str:
            for row in tbl[1:]:
                cells = _non_empty_cells(row)
                if len(cells) >= 2:
                    m_sa = re.match(r"^([FS]A\d+)$", cells[0], re.I)
                    m_pct = re.search(r"^(\d{1,3}(?:\.\d+)?)\s*%$", cells[1])
                    if m_sa and m_pct:
                        sa_weights[m_sa.group(1).upper()] = float(m_pct.group(1))

    # 3. Check Student Workload for quiz counts (e.g. "Total of 4 quizzes (2 for both Midterm and Final Term)")
    quizzes_per_term = 2
    m_qz = re.search(r"(\d+)\s+for\s+both\s+Midterm\s+and\s+Final", text, re.I)
    if m_qz:
        quizzes_per_term = max(1, int(m_qz.group(1)))

    # If USeP FA/SA structure was detected (like EE 211.pdf), build the exact Midterm + Finals FA & SA structure!
    if sa_weights:
        categories: List[AssessmentCategory] = []
        terms = [
            TermConfig("Midterm", 50.0),
            TermConfig("Finals", 50.0),
        ]

        # Build Formative Assessments (FA1, FA2) per term if FA is in activity_defs
        has_fa = any(k.startswith("FA") for k in activity_defs)
        for t_idx, t_name in enumerate(["Midterm", "Finals"]):
            prefix = "MID" if t_idx == 0 else "FIN"
            if has_fa:
                fa_info = activity_defs.get("FA1", {"name": "Group Activity", "clos": co_ids})
                fa_clos = fa_info.get("clos") or co_ids
                fa_clo_str = ", ".join(fa_clos)
                fa_pts_each = round(100.0 / max(1, len(fa_clos)), 2)
                fa_clo_pts = {c: fa_pts_each for c in fa_clos}
                for fa_i in range(1, len(co_ids) + 1):
                    lbl = f"A{t_idx * len(co_ids) + fa_i}"
                    categories.append(
                        AssessmentCategory(
                            category_id=f"{prefix}_FA{fa_i}",
                            term=t_name,
                            assessment_type="FA",
                            assessment_code=f"FA{fa_i}",
                            name=f"Formative Assessment {fa_i} ({fa_info['name']})",
                            lec_lab="Lecture",
                            weight_pct=0.0,
                            items=[
                                AssessmentItem(
                                    item_id=lbl,
                                    name=f"{fa_info['name']} {t_idx * len(co_ids) + fa_i} ({fa_clo_str})",
                                    max_score=100.0,
                                    co_id=fa_clo_str,
                                    weight_pct=100.0,
                                    clo_points=dict(fa_clo_pts),
                                )
                            ],
                        )
                    )

            # Build Summative Assessments (SA1, SA2, ...) per term
            for sa_code, w_pct in sa_weights.items():
                sa_info = activity_defs.get(sa_code, {"name": sa_code, "clos": co_ids})
                act_label = sa_info["name"]
                sa_clos = sa_info["clos"] or co_ids
                sa_clo_str = ", ".join(sa_clos)
                is_exam = "exam" in act_label.lower() or sa_code == "SA2"
                items_list: List[AssessmentItem] = []

                if is_exam:
                    exam_lbl = "MTE" if t_idx == 0 else "FTE"
                    exam_clo_pts = {c: 30.0 for c in sa_clos}
                    items_list.append(
                        AssessmentItem(
                            item_id=exam_lbl,
                            name=f"{t_name} Examination ({sa_clo_str})",
                            max_score=30.0 * len(sa_clos),
                            co_id=sa_clo_str,
                            weight_pct=w_pct,
                            clo_points=exam_clo_pts,
                        )
                    )
                else:
                    num_q = quizzes_per_term
                    per_q_wt = round(w_pct / num_q, 2)
                    q_pts_each = round(30.0 / max(1, len(sa_clos)), 2)
                    q_clo_pts = {c: q_pts_each for c in sa_clos}
                    for q_i in range(num_q):
                        q_num = t_idx * num_q + q_i + 1
                        items_list.append(
                            AssessmentItem(
                                item_id=f"Q{q_num}",
                                name=f"Quiz {q_num} ({sa_clo_str})",
                                max_score=30.0,
                                co_id=sa_clo_str,
                                weight_pct=per_q_wt,
                                clo_points=dict(q_clo_pts),
                            )
                        )

                categories.append(
                    AssessmentCategory(
                        category_id=f"{prefix}_{sa_code}",
                        term=t_name,
                        assessment_type="SA",
                        assessment_code=sa_code,
                        name=f"Summative Assessment {sa_code[-1]} ({act_label})",
                        lec_lab="Lecture",
                        weight_pct=w_pct,
                        items=items_list,
                    )
                )

        sa_desc = ", ".join([f"{k} ({activity_defs.get(k, {}).get('name', k)}): {v:.0f}%" for k, v in sa_weights.items()])
        notes.append(f"Extracted USeP Assessment Plan: Formative (FA1: 0% weight) + Summative ({sa_desc}) across Midterm & Finals.")
        return terms, categories, "two_term"

    # Fallback: Generic OBE table parser (for other syllabi)
    categories = []
    cat_counter = 1
    for tbl in tables:
        if len(tbl) < 2:
            continue
        header_str = " ".join(_non_empty_cells(tbl[0])).lower()
        if "co code" in header_str or "course outcome" in header_str or "area to assess" in header_str:
            continue
        if not any(k in header_str for k in ("weight", "assessment", "grading", "component")):
            continue

        for row in tbl[1:]:
            cells = _non_empty_cells(row)
            if len(cells) < 2:
                continue
            if re.match(r"^(?:CLO|CO|CILO|ILO|TOTAL|Transmutation|Passing)\b", cells[0], re.I):
                continue
            row_joined = " ".join(cells)
            pct_match = re.search(r"(\d{1,3}(?:\.\d+)?)\s*%", row_joined)
            if not pct_match:
                continue
            weight_val = float(pct_match.group(1))
            if weight_val <= 0 or weight_val > 100:
                continue

            term_val = "Finals" if "final" in cells[0].lower() else "Midterm"
            cat_name = cells[1] if cells[0].lower() in ("midterm", "finals", "final") and len(cells) >= 3 else cells[0]
            clo_pick = co_ids[(cat_counter - 1) % len(co_ids)]
            categories.append(
                AssessmentCategory(
                    category_id=f"CAT_{cat_counter}",
                    term=term_val,
                    assessment_type="SA",
                    assessment_code=f"SA{cat_counter}",
                    name=cat_name,
                    lec_lab="Lecture",
                    weight_pct=weight_val,
                    items=[
                        AssessmentItem(f"Q{cat_counter}_1", f"{cat_name} 1", 30.0, clo_pick, weight_val / 2),
                        AssessmentItem(f"Q{cat_counter}_2", f"{cat_name} 2", 30.0, co_ids[cat_counter % len(co_ids)], weight_val / 2),
                    ],
                )
            )
            cat_counter += 1

    terms = [TermConfig("Midterm", 50.0), TermConfig("Finals", 50.0)]
    return terms, categories, "two_term"


def parse_syllabus_with_gemini(
    raw_text: str,
    api_key: str,
    model_name: str = "gemini-2.5-flash",
) -> Optional[SyllabusBlueprint]:
    """Optional AI parser using Google Gemini REST API to structure syllabus text."""
    if not api_key or not raw_text.strip():
        return None

    prompt = f"""You are an expert Engineering Faculty Assistant for USeP Outcomes-Based Education (OBE).
Analyze the following syllabus text and return ONLY a valid JSON object matching this structure:
{{
  "metadata": {{
    "university": "University of Southeastern Philippines",
    "college": "COLLEGE OF ENGINEERING",
    "course_code": "EE 211",
    "course_title": "Electrical Circuits 1",
    "credit_units": "3.0 Units – Lecture",
    "semester_ay": "1st Semester, A.Y. 2026-2027",
    "section": "EE 2A",
    "faculty_name": "ELWIN JAY J. TANO",
    "program_head": "CHARITO O. CLARO",
    "dean_name": "JOIE D. CATAYTAY",
    "transmutation_base": 50,
    "passing_percentage": 75.0,
    "grading_mode": "two_term"
  }},
  "terms": [
    {{"term_name": "Midterm", "weight_pct": 50.0}},
    {{"term_name": "Finals", "weight_pct": 50.0}}
  ],
  "course_outcomes": [
    {{
      "co_id": "CLO1",
      "description": "string",
      "program_outcomes": "PGO a",
      "graduate_outcome_desc": "a) Apply knowledge of mathematics and sciences to solve engineering problems",
      "performance_indicator": "a.1. Apply concepts in mathematics to solve engineering problems.",
      "iga_aligned": "IGA2",
      "target_score_pct": 75.0,
      "target_class_pass_pct": 50.0
    }}
  ],
  "categories": [
    {{
      "category_id": "MID_SA1",
      "term": "Midterm",
      "assessment_type": "SA",
      "assessment_code": "SA1",
      "name": "Summative Assessment 1 (Quizzes)",
      "lec_lab": "Lecture",
      "weight_pct": 40.0,
      "items": [
        {{"item_id": "Q1", "name": "Quiz 1", "max_score": 30.0, "co_id": "CLO1", "weight_pct": 20.0}}
      ]
    }}
  ]
}}

SYLLABUS TEXT:
{raw_text[:18000]}
"""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
    }
    resp = requests.post(url, json=payload, timeout=30)
    resp.raise_for_status()
    res_json = resp.json()
    text_out = res_json["candidates"][0]["content"]["parts"][0]["text"]
    parsed_dict = json.loads(text_out)
    bp = SyllabusBlueprint.from_dict(parsed_dict)
    bp.raw_text_preview = raw_text[:6000]
    bp.parser_notes = [
        f"Parsed syllabus using Gemini AI ({model_name}).",
        f"Extracted {len(bp.course_outcomes)} CLOs linked to PGOs & Performance Indicators, and {len(bp.categories)} Assessment Categories.",
    ]
    return bp


def analyze_syllabus_pdf(
    pdf_path: str,
    use_ai: bool = False,
    gemini_api_key: str = "",
    include_sample_students: bool = True,
) -> SyllabusBlueprint:
    """
    Hybrid Syllabus Analyzer aligned with USeP FM-USeP-MID-01 & Engineering OBE syllabi.
    """
    raw_text, tables = extract_pdf_content(pdf_path)
    notes: List[str] = []

    if use_ai and gemini_api_key.strip():
        try:
            ai_bp = parse_syllabus_with_gemini(raw_text, gemini_api_key.strip())
            if ai_bp:
                if include_sample_students and not ai_bp.students:
                    ai_bp.students = get_default_sample_students()
                return ai_bp
        except Exception as e:
            notes.append(f"AI extraction fallback triggered ({e}); using rule-based PDF table/text parser.")

    metadata = _parse_metadata_from_text_and_tables(raw_text, tables, notes)
    pgo_map = _parse_pgo_lookup(tables, metadata.program_code or metadata.department)
    outcomes = _parse_course_outcomes(raw_text, tables, pgo_map, notes)
    terms, categories, grading_mode = _parse_terms_and_categories(raw_text, tables, outcomes, notes)
    metadata.grading_mode = grading_mode

    students = []
    if include_sample_students:
        base_students = get_default_sample_students()
        all_items = [it for cat in categories for it in cat.items]
        perf_profiles = [0.82, 0.76, 0.88, 0.68, 0.74, 0.91, 0.44, 0.85, 0.79, 0.56, 0.41, 0.81, 0.47, 0.77, 0.84]
        for idx, st in enumerate(base_students):
            new_scores = dict(st.scores or {})
            base_perf = perf_profiles[idx % len(perf_profiles)]
            for j, it in enumerate(all_items):
                clos_for_it = [c.strip().upper() for c in re.split(r"[,;/]+", str(it.co_id or "CLO1")) if c.strip()] or ["CLO1"]
                pts_map = it.clo_points if isinstance(getattr(it, "clo_points", None), dict) else {}
                def_pts = round(float(it.max_score or 30.0) / max(1, len(clos_for_it)), 2)
                it_total = 0
                for c_idx, clo_id in enumerate(clos_for_it):
                    clo_max = float(pts_map.get(clo_id, def_pts) or def_pts)
                    variation = ((idx * 7 + j * 5 + c_idx * 9) % 17 - 8) / 100.0
                    # Slight differentiation between CLO1 and CLO2 attainment
                    clo_shift = -0.04 if c_idx == 0 and idx in (3, 9) else (0.04 if c_idx > 0 else 0.0)
                    ratio = max(0.32, min(0.98, base_perf + variation + clo_shift))
                    sc_val = round(clo_max * ratio)
                    new_scores[f"{it.item_id}__{clo_id}"] = sc_val
                    it_total += sc_val
                new_scores[it.item_id] = it_total
            st.scores = new_scores
            st.program_year = metadata.section
            students.append(st)

    return SyllabusBlueprint(
        metadata=metadata,
        terms=terms,
        course_outcomes=outcomes,
        categories=categories,
        students=students,
        cqi_plan=CQIPlan(indicators=get_default_cqi_indicators()),
        parser_notes=notes,
        raw_text_preview=raw_text[:8000],
    )


# =========================================================================
# UPGRADE 1: HIGH-ACCURACY BUILT-IN OCR PREPROCESSING, LAYOUT-AWARE TABLE
# RECONSTRUCTION & COMPLETE STEP 1 STRUCTURED SYLLABUS EXTRACTION ENGINE
# =========================================================================

SYLLABUS_OCR_SECTION_PROMPTS: Dict[str, str] = {
    "full_syllabus": (
        "Extract the ENTIRE USeP FM-USeP-MID-01 Course Syllabus into a single JSON object with keys: "
        "basic_details ({university, college, department, program, program_name, program_code, course_code, "
        "course_title, credit_units, units, lecture_units, lec_units, lab_units, lec_lab, contact_hours, "
        "prerequisites, corequisites, semester, school_year, semester_ay, section, schedule, room, year_level, "
        "faculty_name, faculty, faculty_email, faculty_contact, consultation_hours, consultation_venue, office, "
        "program_head, dean_name, passing_percentage, passing_pct, transmutation_base, version_number, version_note}), "
        "course_description (string), workload_description (string), "
        "course_outcomes ([{co_id, description, program_outcomes, pgo, graduate_outcome_desc, performance_indicator, pi, "
        "iga_aligned, iga, ied, ied_level, target_score_pct, degree_target, target_class_pass_pct, target_pct}]), "
        "prereq_coreq_table ([{req_type, course_code, course_title}]), "
        "sdg_table ([{sdg, description}]), "
        "syllabus_assessment_activities ([{type, code, activity, description, clo_aligned, weight_pct, items_per_term, rubric_ref}]), "
        "measurement_system (string), "
        "rubrics ([{title, assessment_code, assessment_codes, linked_assessment, target_part, used_for, clo_ids, "
        "scoring_mode, levels: [{level, label}], criteria: [{name, criterion, weight_pct, weight, max_points, descriptors, levels}]}]), "
        "grading_plan ({grading_system_type, midterm_weight, finals_weight, project_weight, lecture_weight, lab_weight, "
        "passing_percentage, transmutation_base, passing_grade_conditions, assessment_weights: [{code, term, activity, weight_pct, clo_aligned}]}), "
        "learning_plan_table ([{weeks, hours, time_frame, topics, ilo, clo, tla, required_reading, assessment_activities, merge_assessment_with_prev}]), "
        "references_table ([{code, reference}]), "
        "policies_table ([{number, no, title, area, description, details}])."
    ),
    "course_info": (
        "Extract Part I Course & Faculty Metadata as JSON object with optional keys: "
        "university, college, department, program, program_name, program_code, course_code, course_title, "
        "credit_units, units, lecture_units, lec_units, lab_units, lec_lab, contact_hours, prerequisites, corequisites, "
        "semester, school_year, semester_ay, section, schedule, room, year_level, faculty_name, faculty, "
        "faculty_email, faculty_contact, consultation_hours, office, program_head, dean_name, passing_percentage, passing_pct, transmutation_base."
    ),
    "course_outcomes": (
        "Extract Course Learning Outcomes (CLOs) as JSON object {\"course_outcomes\": [ "
        "{\"co_id\": \"CLO1\", \"description\": \"...\", \"program_outcomes\": \"PGO a\", \"pgo\": \"PGO a\", "
        "\"graduate_outcome_desc\": \"...\", \"performance_indicator\": \"a.1. ...\", \"pi\": \"a.1. ...\", "
        "\"iga_aligned\": \"IGA2\", \"iga\": \"IGA2\", \"ied\": \"E\", \"ied_level\": \"E\", "
        "\"target_score_pct\": 75, \"degree_target\": 75, \"target_class_pass_pct\": 50, \"target_pct\": 50} ]}."
    ),
    "course_desc": (
        "Extract Parts III-V Document Info, Faculty Details, Course Description & Workload as JSON object "
        "with optional keys: version_number, version_note, year_level, contact_hours, faculty_name, faculty_email, "
        "faculty_contact, office, consultation_hours, consultation_venue, course_description, workload_description."
    ),
    "prereq_sdg": (
        "Extract Part V Pre-requisites/Co-requisites and SDG Alignments as JSON object: "
        "{\"prerequisites\": \"...\", \"corequisites\": \"...\", "
        "\"prereq_coreq_table\": [{\"req_type\": \"Pre-requisite\"|\"Co-requisite\", \"course_code\": \"...\", \"course_title\": \"...\"}], "
        "\"sdg_table\": [{\"sdg\": \"SDG 7: Affordable and Clean Energy\", \"description\": \"...\"}]}."
    ),
    "assessment_activities": (
        "Extract Part VI Assessment Activities as JSON object {\"syllabus_assessment_activities\": [ "
        "{\"type\": \"Formative\"|\"Summative\", \"code\": \"FA1\"|\"SA1\", \"activity\": \"...\", "
        "\"description\": \"...\", \"clo_aligned\": \"CLO1, CLO2\", \"weight_pct\": 40, \"items_per_term\": 2, \"rubric_ref\": \"...\"} ]}."
    ),
    "rubrics": (
        "Extract Part VII Measurement System & Rubrics as JSON object {\"measurement_system\": \"...\", \"rubrics\": [ "
        "{\"title\": \"...\", \"assessment_code\": \"SA1\", \"assessment_codes\": [\"SA1\"], \"linked_assessment\": \"SA1\", "
        "\"target_part\": \"...\", \"used_for\": \"...\", \"clo_ids\": [\"CLO1\"], \"scoring_mode\": \"weighted\", "
        "\"levels\": [{\"level\": 5, \"label\": \"Excellent (5)\"}], "
        "\"criteria\": [{\"name\": \"...\", \"criterion\": \"...\", \"weight_pct\": 25, \"weight\": 25, \"max_points\": 25, "
        "\"descriptors\": [\"...\"], \"levels\": [\"...\"]}]} ]}."
    ),
    "grading_plan": (
        "Extract Part VIII Grading System, Percentages & Passing Conditions as JSON object: "
        "{\"grading_system_type\": \"two_term\"|\"term_project\"|\"lecture_lab\", "
        "\"midterm_weight\": 50, \"finals_weight\": 50, \"project_weight\": 0, \"lecture_weight\": 75, \"lab_weight\": 25, "
        "\"passing_percentage\": 75, \"transmutation_base\": 50, \"passing_grade_conditions\": \"...\", "
        "\"assessment_weights\": [{\"code\": \"SA1\", \"term\": \"Midterm\", \"activity\": \"Quizzes\", \"weight_pct\": 40, \"clo_aligned\": \"CLO1, CLO2\"}]}."
    ),
    "learning_plan": (
        "Extract Part IV / Part IX Course Learning Plan rows as JSON object {\"learning_plan_table\": [ "
        "{\"weeks\": \"Week 1-2\", \"hours\": \"6 hours\", \"time_frame\": \"Week 1-2 (6 hours)\", "
        "\"topics\": \"...\", \"ilo\": \"...\", \"clo\": \"CLO1\", \"tla\": \"...\", "
        "\"required_reading\": \"Ref01\", \"assessment_activities\": \"...\", \"merge_assessment_with_prev\": false} ]}."
    ),
    "references_policies": (
        "Extract Part X References and Part XI Classroom Policies as JSON object: "
        "{\"references_table\": [{\"code\": \"Ref01\", \"reference\": \"...\"}], "
        "\"policies_table\": [{\"number\": \"1\", \"no\": \"1\", \"title\": \"Attendance Policy\", \"area\": \"Attendance Policy\", "
        "\"description\": \"...\", \"details\": \"...\"}], \"references\": \"...\", \"classroom_policies\": \"...\"}."
    ),
}


def _box_mean_2d(arr: Any, radius: int) -> Any:
    """Fast O(H*W) 2D local box mean via separable padded NumPy cumulative sums."""
    import numpy as np

    r = max(1, int(radius))
    h, w = arr.shape
    r_y = min(r, max(1, h - 1))
    r_x = min(r, max(1, w - 1))

    # Vertical pass
    padded_y = np.pad(arr.astype(np.float32, copy=False), ((r_y, r_y), (0, 0)), mode="edge")
    cs_y = np.cumsum(padded_y, axis=0, dtype=np.float64)
    cs_y = np.vstack([np.zeros((1, w), dtype=np.float64), cs_y])
    win_y = 2 * r_y + 1
    vert = (cs_y[win_y:] - cs_y[:-win_y]) / float(win_y)

    # Horizontal pass
    padded_x = np.pad(vert, ((0, 0), (r_x, r_x)), mode="edge")
    cs_x = np.cumsum(padded_x, axis=1, dtype=np.float64)
    cs_x = np.hstack([np.zeros((h, 1), dtype=np.float64), cs_x])
    win_x = 2 * r_x + 1
    horiz = (cs_x[:, win_x:] - cs_x[:, :-win_x]) / float(win_x)
    return horiz.astype(np.float32)


def _compute_otsu_threshold(gray_u8: Any) -> int:
    """Exact 256-bin Otsu global threshold in pure NumPy."""
    import numpy as np

    hist = np.bincount(gray_u8.ravel(), minlength=256).astype(np.float64)
    total = float(hist.sum())
    if total <= 0:
        return 128

    bins = np.arange(256, dtype=np.float64)
    w0 = np.cumsum(hist)
    w1 = total - w0
    sum_total = float(np.dot(hist, bins))
    sum0 = np.cumsum(hist * bins)

    valid = (w0 > 0) & (w1 > 0)
    if not np.any(valid):
        return 128

    m0 = np.zeros(256, dtype=np.float64)
    m1 = np.zeros(256, dtype=np.float64)
    m0[valid] = sum0[valid] / w0[valid]
    m1[valid] = (sum_total - sum0[valid]) / w1[valid]

    between_var = np.zeros(256, dtype=np.float64)
    between_var[valid] = w0[valid] * w1[valid] * ((m0[valid] - m1[valid]) ** 2)
    return int(np.argmax(between_var))


def _estimate_skew_angle(binary_u8: Any, max_angle: float = 6.0) -> Tuple[float, float]:
    """
    Projection-profile small-angle deskew estimator using horizontal ink variance.
    Returns (best_angle_deg, variance_gain_ratio).
    Positive angle means PIL img.rotate(best_angle_deg) straightens the text.
    """
    import numpy as np
    from PIL import Image

    h, w = binary_u8.shape
    ink = (binary_u8 < 128).astype(np.uint8) * 255
    ink_ratio = float(ink.mean()) / 255.0
    if ink_ratio < 0.002 or ink_ratio > 0.75:
        return 0.0, 1.0

    max_dim = max(h, w)
    if max_dim > 640:
        ds = 640.0 / max_dim
        small_img = Image.fromarray(ink, mode="L").resize(
            (max(32, int(round(w * ds))), max(32, int(round(h * ds)))),
            Image.Resampling.BILINEAR,
        )
    else:
        small_img = Image.fromarray(ink, mode="L")

    def _proj_var(deg: float) -> float:
        if abs(deg) < 1e-6:
            arr = np.asarray(small_img, dtype=np.float32)
        else:
            rot = small_img.rotate(deg, resample=Image.Resampling.NEAREST, expand=False, fillcolor=0)
            arr = np.asarray(rot, dtype=np.float32)
        row_sums = arr.sum(axis=1)
        return float(np.var(row_sums))

    zero_var = _proj_var(0.0)
    if zero_var <= 1e-6:
        return 0.0, 1.0

    best_deg = 0.0
    best_var = zero_var

    # Coarse sweep: -max_angle .. +max_angle step 0.5 deg
    steps = int(round(max_angle * 2))
    for i in range(-steps, steps + 1):
        deg = i * 0.5
        if deg == 0.0:
            continue
        v = _proj_var(deg)
        if v > best_var:
            best_var = v
            best_deg = deg

    # Fine sweep around best_deg: +/- 0.6 deg step 0.15 deg
    center = best_deg
    for k in range(-4, 5):
        deg = round(center + k * 0.15, 2)
        if abs(deg) > max_angle + 0.5:
            continue
        v = _proj_var(deg)
        if v > best_var:
            best_var = v
            best_deg = deg

    gain = best_var / max(zero_var, 1e-6)
    return float(best_deg), float(gain)


def preprocess_ocr_image(
    image_or_bytes: Any,
    *,
    min_short_side: int = 1600,
    max_long_side: int = 3600,
    enable_deskew: bool = True,
    pad_px: int = 24,
) -> Dict[str, Any]:
    """
    Multi-stage Pillow + NumPy image preprocessing pipeline for high-accuracy Syllabus OCR:
      1. EXIF orientation normalization & white-background alpha compositing
      2. Adaptive high-DPI upscaling (short side >= 1600px, long side capped ~3600px via LANCZOS)
      3. Illumination normalization (wide-kernel background shading removal) + adaptive contrast stretch
      4. Hybrid Otsu + Sauvola local adaptive binarization (preserves small text inside shaded cells)
      5. Projection-profile small-angle deskew correction for crooked phone captures / scans
      6. Pure-white quiet border padding so edge glyphs are never clipped
    """
    from PIL import Image, ImageFilter, ImageOps

    if isinstance(image_or_bytes, (bytes, bytearray)):
        img = Image.open(io.BytesIO(image_or_bytes))
    elif isinstance(image_or_bytes, Image.Image):
        img = image_or_bytes.copy()
    else:
        raise ValueError("Unsupported image input for OCR preprocessing.")

    try:
        img = ImageOps.exif_transpose(img)
    except Exception:
        pass

    # Composite transparent PNGs onto pure white
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg_white = Image.new("RGB", rgba.size, (255, 255, 255))
        bg_white.paste(rgba, mask=rgba.split()[-1])
        img = bg_white
    elif img.mode != "RGB":
        img = img.convert("RGB")

    orig_w, orig_h = img.size
    short_side = max(1, min(orig_w, orig_h))
    long_side = max(1, max(orig_w, orig_h))

    # Stage 1: Adaptive high-DPI resolution upscaling (short side >= 1600, long side <= 3600)
    scale = 1.0
    if short_side < min_short_side:
        scale = min(float(min_short_side) / float(short_side), float(max_long_side) / float(long_side))
    elif long_side > max_long_side:
        scale = float(max_long_side) / float(long_side)

    if abs(scale - 1.0) > 0.02:
        new_w = max(1, int(round(orig_w * scale)))
        new_h = max(1, int(round(orig_h * scale)))
        img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)

    gray_pil = img.convert("L")
    proc_w, proc_h = gray_pil.size

    try:
        import numpy as np
        has_np = True
    except Exception:
        has_np = False

    try:
        import cv2  # type: ignore
        has_cv2 = True
    except Exception:
        cv2 = None
        has_cv2 = False

    otsu_t = 128
    skew_deg = 0.0
    illumination_corrected = False
    cv_backend = "pillow_basic"
    used_opencv = False

    if has_np and has_cv2:
        try:
            gray_u8 = np.asarray(gray_pil, dtype=np.uint8)
            gray_f = gray_u8.astype(np.float32)

            bg_radius = max(24, min(proc_h, proc_w) // 24)
            k_sz = max(3, (2 * bg_radius + 1) | 1)
            bg = cv2.blur(gray_f, (k_sz, k_sz))
            bg_p5, bg_p95 = float(np.percentile(bg, 5)), float(np.percentile(bg, 95))
            bg_range = bg_p95 - bg_p5
            bg_std = float(np.std(bg))

            safe_bg = np.where(bg >= 95.0, bg, 255.0)
            div_norm = np.clip((gray_f / np.maximum(safe_bg, 16.0)) * 246.0, 0.0, 255.0)

            if bg_range > 18.0 or bg_std > 7.5:
                alpha = min(1.0, max(0.60, bg_range / 42.0))
                illumination_corrected = True
            else:
                alpha = 0.25

            norm_u8 = np.clip((1.0 - alpha) * gray_f + alpha * div_norm, 0.0, 255.0).astype(np.uint8)
            p1, p99 = float(np.percentile(norm_u8, 1)), float(np.percentile(norm_u8, 99))
            if bg_range > 18.0 or (8.0 < (p99 - p1) < 220.0):
                clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
                clahe_u8 = clahe.apply(norm_u8)
                norm_u8 = cv2.addWeighted(norm_u8, 0.55, clahe_u8, 0.45, 0)
                illumination_corrected = True

            blurred_u8 = cv2.GaussianBlur(norm_u8, (0, 0), sigmaX=1.1)
            enhanced_u8 = cv2.addWeighted(norm_u8, 1.35, blurred_u8, -0.35, 0)

            otsu_val, _ = cv2.threshold(enhanced_u8, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            otsu_t = int(otsu_val)
            block_sz = max(15, (min(proc_h, proc_w) // 40) | 1)
            adapt_u8 = cv2.adaptiveThreshold(
                enhanced_u8,
                255,
                cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                cv2.THRESH_BINARY,
                block_sz,
                11,
            )
            ceil_t = min(236, otsu_t + 22)
            bin_u8 = np.where((adapt_u8 == 0) & (enhanced_u8 < ceil_t), 0, 255).astype(np.uint8)

            if enable_deskew:
                est_deg, gain = _estimate_skew_angle(bin_u8, max_angle=6.0)
                if abs(est_deg) >= 0.35 and gain >= 1.03:
                    skew_deg = round(est_deg, 2)
                    # cv2.getRotationMatrix2D uses counter-clockwise positive angle like PIL.Image.rotate
                    h_cur, w_cur = enhanced_u8.shape
                    center = (w_cur / 2.0, h_cur / 2.0)
                    rot_mat = cv2.getRotationMatrix2D(center, est_deg, 1.0)
                    cos_a = abs(rot_mat[0, 0])
                    sin_a = abs(rot_mat[0, 1])
                    new_w = int(round((h_cur * sin_a) + (w_cur * cos_a)))
                    new_h = int(round((h_cur * cos_a) + (w_cur * sin_a)))
                    rot_mat[0, 2] += (new_w / 2.0) - center[0]
                    rot_mat[1, 2] += (new_h / 2.0) - center[1]
                    enhanced_u8 = cv2.warpAffine(
                        enhanced_u8,
                        rot_mat,
                        (new_w, new_h),
                        flags=cv2.INTER_CUBIC,
                        borderMode=cv2.BORDER_CONSTANT,
                        borderValue=255,
                    )
                    bin_rot_u8 = cv2.warpAffine(
                        bin_u8,
                        rot_mat,
                        (new_w, new_h),
                        flags=cv2.INTER_LINEAR,
                        borderMode=cv2.BORDER_CONSTANT,
                        borderValue=255,
                    )
                    bin_u8 = np.where(bin_rot_u8 < 160, 0, 255).astype(np.uint8)
                    rgb_u8 = np.asarray(img, dtype=np.uint8)
                    rgb_rot_u8 = cv2.warpAffine(
                        rgb_u8,
                        rot_mat,
                        (new_w, new_h),
                        flags=cv2.INTER_CUBIC,
                        borderMode=cv2.BORDER_CONSTANT,
                        borderValue=(255, 255, 255),
                    )
                    img = Image.fromarray(rgb_rot_u8, mode="RGB")

            enhanced_gray = Image.fromarray(enhanced_u8, mode="L")
            binary_img = Image.fromarray(bin_u8, mode="L")
            cv_backend = "opencv"
            used_opencv = True
        except Exception as exc:
            logger.debug("OpenCV preprocessing fallback to Pillow+NumPy: %s", exc)
            used_opencv = False

    if not used_opencv and has_np:
        cv_backend = "pillow_numpy"
        gray_u8 = np.asarray(gray_pil, dtype=np.uint8)
        gray_f = gray_u8.astype(np.float32)

        # Stage 2: Illumination normalization (eliminates shadows & shaded grey table backgrounds)
        bg_radius = max(24, min(proc_h, proc_w) // 24)
        bg = _box_mean_2d(gray_f, bg_radius)
        bg_p5, bg_p95 = float(np.percentile(bg, 5)), float(np.percentile(bg, 95))
        bg_range = bg_p95 - bg_p5
        bg_std = float(np.std(bg))

        # Protect dark inverted header bars (bg < 90) from blowing out while normalizing shadows/grey cells
        safe_bg = np.where(bg >= 95.0, bg, 255.0)
        div_norm = np.clip((gray_f / np.maximum(safe_bg, 16.0)) * 246.0, 0.0, 255.0)

        if bg_range > 18.0 or bg_std > 7.5:
            alpha = min(1.0, max(0.60, bg_range / 42.0))
            illumination_corrected = True
        else:
            alpha = 0.25

        norm_f = (1.0 - alpha) * gray_f + alpha * div_norm

        # Gentle percentile contrast stretch for faded scans / low-contrast captures
        p1, p99 = float(np.percentile(norm_f, 1)), float(np.percentile(norm_f, 99))
        if 8.0 < (p99 - p1) < 225.0:
            norm_f = np.clip((norm_f - p1) * (255.0 / (p99 - p1)), 0.0, 255.0)

        enhanced_u8 = norm_f.astype(np.uint8)
        enhanced_gray = Image.fromarray(enhanced_u8, mode="L").filter(
            ImageFilter.UnsharpMask(radius=1.1, percent=125, threshold=3)
        )
        enhanced_u8 = np.asarray(enhanced_gray, dtype=np.uint8)
        enhanced_f = enhanced_u8.astype(np.float32)

        # Stage 3: Hybrid Otsu + Sauvola local adaptive thresholding
        otsu_t = _compute_otsu_threshold(enhanced_u8)
        loc_radius = max(12, min(proc_h, proc_w) // 65)
        loc_mean = _box_mean_2d(enhanced_f, loc_radius)
        loc_sq_mean = _box_mean_2d(enhanced_f * enhanced_f, loc_radius)
        loc_var = np.maximum(loc_sq_mean - (loc_mean * loc_mean), 0.0)
        loc_std = np.sqrt(loc_var)

        sauvola_t = loc_mean * (1.0 + 0.18 * ((loc_std / 128.0) - 1.0))
        # Clamp ceiling with Otsu + margin so uniform white regions stay pure white
        ceil_t = min(236.0, float(otsu_t) + 22.0)
        is_ink = (enhanced_f < sauvola_t) & (enhanced_f < ceil_t)
        bin_u8 = np.where(is_ink, 0, 255).astype(np.uint8)
        binary_img = Image.fromarray(bin_u8, mode="L")

        # Stage 4: Automatic projection-profile small-angle deskewing
        if enable_deskew:
            est_deg, gain = _estimate_skew_angle(bin_u8, max_angle=6.0)
            if abs(est_deg) >= 0.35 and gain >= 1.03:
                skew_deg = round(est_deg, 2)
                enhanced_gray = enhanced_gray.rotate(
                    est_deg, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=255
                )
                bin_rot = binary_img.rotate(
                    est_deg, resample=Image.Resampling.BILINEAR, expand=True, fillcolor=255
                )
                binary_img = Image.fromarray(
                    np.where(np.asarray(bin_rot, dtype=np.uint8) < 160, 0, 255).astype(np.uint8),
                    mode="L",
                )
                img = img.rotate(
                    est_deg, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=(255, 255, 255)
                )
    elif not used_opencv:
        enhanced_gray = ImageOps.autocontrast(gray_pil)
        binary_img = enhanced_gray.point(lambda p: 0 if p < 160 else 255, mode="L")

    # Stage 5: Quiet white margin padding
    if pad_px > 0:
        enhanced_gray = ImageOps.expand(enhanced_gray, border=pad_px, fill=255)
        binary_img = ImageOps.expand(binary_img, border=pad_px, fill=255)
        img = ImageOps.expand(img, border=pad_px, fill=(255, 255, 255))

    return {
        "rgb_image": img,
        "gray_image": enhanced_gray,
        "binary_image": binary_img,
        "original_size": (orig_w, orig_h),
        "processed_size": enhanced_gray.size,
        "scale_factor": round(scale, 3),
        "skew_angle_deg": skew_deg,
        "otsu_threshold": otsu_t,
        "illumination_corrected": illumination_corrected,
        "cv_backend": cv_backend,
    }


def _score_ocr_words(words: List[Dict[str, Any]]) -> float:
    """Scores an OCR pass by weighted confidence, alphanumeric yield, and syllabus domain anchors."""
    if not words:
        return 0.0
    total = 0.0
    domain_re = re.compile(
        r"^(?:CLO\d+|CO\d+|PGO|IGA\d*|FA\d+|SA\d+|Week|Ref\d+|SDG|Midterm|Finals?|\d+%)$",
        re.IGNORECASE,
    )
    for w in words:
        txt = str(w.get("text") or "").strip()
        if not txt:
            continue
        conf = max(0.0, float(w.get("conf", 70.0)))
        alnum_len = sum(1 for ch in txt if ch.isalnum())
        if alnum_len == 0:
            continue
        weight = (conf / 100.0) * alnum_len
        if domain_re.match(txt):
            weight *= 1.35
        total += weight
    return total


def _ocr_words_tesseract(
    gray_img: Any,
    binary_img: Any,
    section_key: str = "learning_plan",
) -> Optional[Tuple[List[Dict[str, Any]], str, Dict[str, Any]]]:
    """
    Layout-aware Tesseract TSV/image_to_data multi-pass extractor (PSM 6 / PSM 4 / PSM 3).
    Returns (words, engine_name, meta) or None if pytesseract/tesseract is unavailable.
    """
    try:
        import pytesseract
        from pytesseract import Output
    except Exception:
        return None

    def _run_pass(pil_img: Any, psm: int) -> List[Dict[str, Any]]:
        cfg = f"--oem 3 --psm {psm} -c preserve_interword_spaces=1"
        data = pytesseract.image_to_data(pil_img, config=cfg, output_type=Output.DICT)
        out: List[Dict[str, Any]] = []
        n = len(data.get("text") or [])
        for i in range(n):
            txt = str(data["text"][i] or "").strip()
            if not txt:
                continue
            try:
                conf = float(data["conf"][i])
            except Exception:
                conf = -1.0
            if conf < 15.0 and len(txt) <= 1:
                continue
            out.append({
                "text": txt,
                "left": int(data["left"][i]),
                "top": int(data["top"][i]),
                "width": int(data["width"][i]),
                "height": int(data["height"][i]),
                "conf": conf,
                "block_num": int(data.get("block_num", [0] * n)[i]),
                "par_num": int(data.get("par_num", [0] * n)[i]),
                "line_num": int(data.get("line_num", [0] * n)[i]),
            })
        return out

    try:
        # Pass 1: PSM 6 on enhanced grayscale & adaptive binary
        cand_gray_6 = _run_pass(gray_img, 6)
        cand_bin_6 = _run_pass(binary_img, 6)
    except Exception as exc:
        logger.debug("Tesseract OCR unavailable or failed: %s", exc)
        return None

    score_g6 = _score_ocr_words(cand_gray_6)
    score_b6 = _score_ocr_words(cand_bin_6)
    if score_b6 > score_g6 * 1.03:
        best_words, best_score, best_img, best_psm, best_variant = cand_bin_6, score_b6, binary_img, "6", "binary"
    else:
        best_words, best_score, best_img, best_psm, best_variant = cand_gray_6, score_g6, gray_img, "6", "gray"

    # Pass 2: Complementary layout-aware PSM pass (PSM 4 for multi-column tables, PSM 3 for full pages)
    alt_psms = [3, 4] if section_key in ("full_syllabus", "course_info", "course_desc") else [4, 3]
    for psm in alt_psms:
        try:
            cand_alt = _run_pass(best_img, psm)
            sc_alt = _score_ocr_words(cand_alt)
            if sc_alt > best_score * 1.04:
                best_words, best_score, best_psm = cand_alt, sc_alt, str(psm)
        except Exception:
            continue

    return best_words, "tesseract_default_ocr", {"psm_used": best_psm, "variant": best_variant, "score": round(best_score, 1)}


def _ocr_words_winrt(
    gray_img: Any,
    binary_img: Any,
) -> Optional[Tuple[List[Dict[str, Any]], str, Dict[str, Any]]]:
    """
    Native Windows 10/11 WinRT OCR fallback returning word-level bounding boxes as JSON
    so layout-aware column & table reconstruction works seamlessly even without Tesseract.
    """
    if os.name != "nt":
        return None

    def _run_winrt_on_image(pil_img: Any) -> List[Dict[str, Any]]:
        buf = io.BytesIO()
        pil_img.save(buf, format="PNG")
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                tf.write(buf.getvalue())
                tmp_path = tf.name
            safe_path = tmp_path.replace("'", "''")
            ps_cmd = (
                "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
                "$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | "
                "Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and "
                "$_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]; "
                "function Await($WinRtTask, $ResultType) { "
                "$asTask = $asTaskGeneric.MakeGenericMethod($ResultType); "
                "$netTask = $asTask.Invoke($null, @($WinRtTask)); "
                "$netTask.Wait(-1) | Out-Null; $netTask.Result }; "
                "$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]; "
                "$null = [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]; "
                "$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]; "
                "$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]; "
                "$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]; "
                "$null = [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime]; "
                f"$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync('{safe_path}')) ([Windows.Storage.StorageFile]); "
                "$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream]); "
                "$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder]); "
                "$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap]); "
                "$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages(); "
                "$out = @(); "
                "if ($null -ne $engine) { "
                "$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult]); "
                "$li = 0; "
                "foreach ($ln in $result.Lines) { "
                "$li++; "
                "foreach ($w in $ln.Words) { "
                "$r = $w.BoundingRect; "
                "$out += [PSCustomObject]@{ text=$w.Text; left=[int][Math]::Round($r.X); top=[int][Math]::Round($r.Y); "
                "width=[int][Math]::Round($r.Width); height=[int][Math]::Round($r.Height); conf=90; line_num=$li } } } }; "
                "$stream.Dispose(); "
                "if ($out.Count -gt 0) { ConvertTo-Json -InputObject @($out) -Compress -Depth 3 }"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=25,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                raw_json = proc.stdout.strip()
                parsed = json.loads(raw_json)
                if isinstance(parsed, dict):
                    parsed = [parsed]
                if isinstance(parsed, list):
                    return [w for w in parsed if isinstance(w, dict) and str(w.get("text") or "").strip()]
        except Exception as exc:
            logger.debug("WinRT word-bbox OCR error: %s", exc)
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass
        return []

    words_gray = _run_winrt_on_image(gray_img)
    if words_gray:
        return words_gray, "built_in_default_ocr", {"psm_used": "winrt_bbox", "variant": "gray"}
    words_bin = _run_winrt_on_image(binary_img)
    if words_bin:
        return words_bin, "built_in_default_ocr", {"psm_used": "winrt_bbox", "variant": "binary"}
    return None


_ROW_ANCHOR_RE = re.compile(
    r"^(?:"
    r"(?:CLO|CO|CILO)\s*[-#]?\s*\d+\b|"
    r"Week\s*\d+|Wk\.?\s*\d+|"
    r"\d+\s*(?:hrs?|hours?)\b|"
    r"(?:FA|SA|MA)\s*\d+\b|"
    r"Ref\s*\d+\b|"
    r"SDG\s*\d+\b|"
    r"\d{1,2}\s*:\s*[A-Za-z]|"
    r"PGO\s*[a-m\d]\b|"
    r"(?:Pre-?requisite|Co-?requisite)\b|"
    r"(?:Midterm|Finals?|Final\s+Term|Lecture|Laboratory)\b|"
    r"\d{1,2}[\.)]\s+"
    r")",
    re.IGNORECASE,
)


def reconstruct_layout_from_words(
    words: List[Dict[str, Any]],
    img_width: int,
    img_height: int,
) -> Tuple[str, List[List[List[str]]]]:
    """
    Layout-aware column & table reconstructor from word bounding boxes.
    Preserves multi-column syllabus table cells (CLOs/PGO/PI/IGA/IED, Learning Plan,
    Rubrics, Grading Plan, Assessment Activities, Prereqs/SDGs, References/Policies)
    instead of flattening columns into garbled text.
    """
    if not words:
        return "", []

    # 1. Compute median word height & filter thin vertical table-border artifacts
    heights = [max(4, int(w.get("height", 12))) for w in words if str(w.get("text") or "").strip()]
    median_h = float(statistics.median(heights)) if heights else 16.0

    clean_words: List[Dict[str, Any]] = []
    char_widths: List[float] = []
    for w in words:
        txt = str(w.get("text") or "").strip()
        if not txt:
            continue
        ww = max(1, int(w.get("width", 1)))
        wh = max(1, int(w.get("height", 1)))
        # Drop pure vertical/horizontal table rule artifacts
        if re.fullmatch(r"[|_~=\-\[\]]+", txt):
            if txt in ("|", "||") or (wh > 2.0 * median_h and ww <= 6):
                continue
        if txt in ("|", "!", "l", "I") and (wh / float(ww) > 4.2) and wh > 1.7 * median_h:
            continue
        clean_words.append({
            "text": txt,
            "left": int(w.get("left", 0)),
            "top": int(w.get("top", 0)),
            "width": ww,
            "height": wh,
            "right": int(w.get("left", 0)) + ww,
            "cy": int(w.get("top", 0)) + wh * 0.5,
        })
        if len(txt) >= 2:
            char_widths.append(ww / float(len(txt)))

    if not clean_words:
        return "", []

    median_char_w = float(statistics.median(char_widths)) if char_widths else max(6.0, median_h * 0.48)
    y_tol = max(6.0, 0.56 * median_h)

    # 2. Group words into visual horizontal lines
    clean_words.sort(key=lambda d: (d["cy"], d["left"]))
    visual_lines: List[List[Dict[str, Any]]] = []
    line_cys: List[float] = []
    for w in clean_words:
        placed = False
        if visual_lines and abs(w["cy"] - line_cys[-1]) <= y_tol:
            visual_lines[-1].append(w)
            line_cys[-1] = sum(x["cy"] for x in visual_lines[-1]) / len(visual_lines[-1])
            placed = True
        if not placed:
            visual_lines.append([w])
            line_cys.append(w["cy"])

    # 3. Within-line horizontal gap segmentation into cell segments
    cell_gap_thresh = max(1.75 * median_char_w, 0.013 * max(1, img_width), 14.0)
    line_records: List[Dict[str, Any]] = []
    for ln_words in visual_lines:
        ln_words.sort(key=lambda d: d["left"])
        segs: List[Dict[str, Any]] = []
        cur_words = [ln_words[0]]
        for w in ln_words[1:]:
            gap = w["left"] - cur_words[-1]["right"]
            if gap > cell_gap_thresh:
                segs.append({
                    "text": " ".join(x["text"] for x in cur_words),
                    "words": list(cur_words),
                    "x0": cur_words[0]["left"],
                    "x1": cur_words[-1]["right"],
                    "y0": min(x["top"] for x in cur_words),
                    "y1": max(x["top"] + x["height"] for x in cur_words),
                })
                cur_words = [w]
            else:
                cur_words.append(w)
        segs.append({
            "text": " ".join(x["text"] for x in cur_words),
            "words": list(cur_words),
            "x0": cur_words[0]["left"],
            "x1": cur_words[-1]["right"],
            "y0": min(x["top"] for x in cur_words),
            "y1": max(x["top"] + x["height"] for x in cur_words),
        })
        line_records.append({
            "segs": segs,
            "words": ln_words,
            "y0": min(s["y0"] for s in segs),
            "y1": max(s["y1"] for s in segs),
            "x0": min(s["x0"] for s in segs),
            "x1": max(s["x1"] for s in segs),
        })

    # 4. Partition consecutive lines into prose lines vs multi-column table blocks
    def _build_table_from_block(block_lines: List[Dict[str, Any]]) -> List[List[str]]:
        # Discover stable column x-bands using header anchor & segment x0 clustering
        all_segs = [s for ln in block_lines for s in ln["segs"]]
        if not all_segs:
            return []

        max_x = max(s["x1"] for s in all_segs) + 4
        # Check if first line is a clear multi-column table header (provides crisp column starts!)
        first_segs = block_lines[0]["segs"]
        first_line_low = " ".join(s["text"].lower() for s in first_segs)
        is_first_header = len(first_segs) >= 3 and any(
            k in first_line_low
            for k in (
                "weeks", "hours", "time frame", "topics", "ilo", "tla", "assessment",
                "clo", "pgo", "iga", "criteria", "criterion", "excellent", "satisfactory",
                "performance indicator", "required reading",
            )
        )

        bands: List[Tuple[int, int]] = []
        if is_first_header:
            starts = sorted(s["x0"] for s in first_segs)
            for ci, sx in enumerate(starts):
                x_end = starts[ci + 1] - 1 if ci + 1 < len(starts) else max_x
                bands.append((sx, x_end))
        else:
            # Build x-occupancy histogram (bins of 4px) to locate vertical column gutters
            bin_w = 4
            n_bins = max(1, (max_x // bin_w) + 2)
            occ = [0] * n_bins
            for s in all_segs:
                b0 = max(0, s["x0"] // bin_w)
                b1 = min(n_bins - 1, s["x1"] // bin_w)
                for b in range(b0, b1 + 1):
                    occ[b] += 1

            min_gutter_bins = max(2, int(round(cell_gap_thresh * 0.45 / bin_w)))
            in_band = False
            b_start = 0
            zero_run = 0
            for idx, cnt in enumerate(occ):
                if cnt > 0:
                    if not in_band:
                        b_start = idx
                        in_band = True
                    zero_run = 0
                else:
                    if in_band:
                        zero_run += 1
                        if zero_run >= min_gutter_bins:
                            b_end = idx - zero_run
                            bands.append((b_start * bin_w, (b_end + 1) * bin_w))
                            in_band = False
                            zero_run = 0
            if in_band:
                bands.append((b_start * bin_w, len(occ) * bin_w))

            # Fallback: cluster x0 starts directly if gutters overlapped
            max_segs_in_row = max(len(ln["segs"]) for ln in block_lines)
            if len(bands) < max_segs_in_row and max_segs_in_row >= 2:
                x0s = sorted(s["x0"] for s in all_segs)
                col_tol = max(28, int(0.025 * max(1, img_width)))
                clusters: List[List[int]] = []
                for x in x0s:
                    if clusters and (x - clusters[-1][-1]) <= col_tol:
                        clusters[-1].append(x)
                    else:
                        clusters.append([x])
                centers = [int(statistics.median(c)) for c in clusters]
                bands = []
                for ci, cx in enumerate(centers):
                    x_end = centers[ci + 1] - 1 if ci + 1 < len(centers) else max_x
                    bands.append((cx, x_end))

        num_cols = max(1, len(bands))
        band_tol = max(12, int(round(1.1 * median_char_w)))

        def _col_for_x(x_left: int) -> int:
            if num_cols == 1:
                return 0
            # Find the rightmost column whose start is <= x_left + band_tol
            chosen = 0
            for ci, (bx0, _bx1) in enumerate(bands):
                if x_left + band_tol >= bx0:
                    chosen = ci
                else:
                    break
            return chosen

        raw_rows: List[Tuple[List[str], int, int]] = []
        for ln in block_lines:
            row_cells = [""] * num_cols
            if is_first_header and num_cols >= 3:
                # Word-level column assignment prevents adjacent narrow cells from bleeding together
                ln_ws = ln.get("words") or []
                for wi, w in enumerate(ln_ws):
                    ci = _col_for_x(w["left"])
                    # Keep tightly spaced continuation words inside the previous word's column unless clearly past boundary
                    if wi > 0:
                        prev_w = ln_ws[wi - 1]
                        prev_ci = _col_for_x(prev_w["left"])
                        gap = w["left"] - prev_w["right"]
                        if ci > prev_ci and gap < max(1.1 * median_char_w, 8.0) and w["left"] < bands[ci][0] - 4:
                            ci = prev_ci
                    row_cells[ci] = (row_cells[ci] + " " + w["text"]).strip() if row_cells[ci] else w["text"]
            else:
                for seg in ln["segs"]:
                    ci = _col_for_x(seg["x0"])
                    row_cells[ci] = (row_cells[ci] + " " + seg["text"]).strip() if row_cells[ci] else seg["text"]
            raw_rows.append((row_cells, ln["y0"], ln["y1"]))

        # Smart continuation-line row merging for wrapped table cells
        merged_rows: List[List[str]] = []
        prev_y1 = -9999
        for row_cells, y0, y1 in raw_rows:
            if not merged_rows:
                merged_rows.append(row_cells)
                prev_y1 = y1
                continue

            v_gap = y0 - prev_y1
            c0 = row_cells[0].strip()
            non_empty_indices = [idx for idx, val in enumerate(row_cells) if val.strip()]
            prev_row = merged_rows[-1]
            prev_c0 = prev_row[0].strip()

            is_header_prev = any(
                k in " ".join(prev_row).lower()
                for k in ("time frame", "topics", "course learning outcome", "assessment item", "area to assess", "criterion", "performance indicator")
            )
            has_strong_anchor = bool(c0 and _ROW_ANCHOR_RE.match(c0))
            wide_v_gap = v_gap > max(1.25 * median_h, 14.0)
            both_new_row_cols = (
                bool(c0)
                and bool(prev_c0)
                and len(non_empty_indices) >= 2
                and v_gap > 0.65 * median_h
            )

            # Decide whether to merge wrapped text into previous logical row
            should_merge = (
                not is_header_prev
                and not has_strong_anchor
                and not wide_v_gap
                and not both_new_row_cols
                and (
                    # Pure continuation in right-hand columns (col 0 blank)
                    (not c0 and bool(non_empty_indices))
                    # Tightly spaced wrapped line inside multi-column row
                    or (v_gap <= 0.65 * median_h and len(non_empty_indices) <= max(2, num_cols - 1))
                )
            )

            if should_merge:
                for idx, val in enumerate(row_cells):
                    val = val.strip()
                    if not val:
                        continue
                    if prev_row[idx]:
                        sep = "\n" if val.startswith(("•", "-", "*", "o ")) else " "
                        prev_row[idx] = f"{prev_row[idx]}{sep}{val}"
                    else:
                        prev_row[idx] = val
                prev_y1 = max(prev_y1, y1)
            else:
                merged_rows.append(row_cells)
                prev_y1 = y1

        return merged_rows

    tables: List[List[List[str]]] = []
    layout_lines: List[str] = []

    i = 0
    n_lines = len(line_records)
    while i < n_lines:
        ln = line_records[i]
        # Start a table block if current line has >=2 segments or a nearby following line has >=2 segments
        is_multi = len(ln["segs"]) >= 2
        if is_multi:
            block = [ln]
            j = i + 1
            while j < n_lines:
                nxt = line_records[j]
                v_gap = nxt["y0"] - block[-1]["y1"]
                # Include continuation lines within generous table row padding (up to 8.5x median line height)
                if len(nxt["segs"]) >= 2 and v_gap <= 8.5 * median_h:
                    block.append(nxt)
                    j += 1
                elif len(nxt["segs"]) == 1 and v_gap <= 1.5 * median_h:
                    is_wrapped_continuation = (
                        nxt["segs"][0]["x0"] > (block[0]["x0"] + 0.12 * img_width)
                        or (j + 1 < n_lines and len(line_records[j + 1]["segs"]) >= 2 and (line_records[j + 1]["y0"] - nxt["y1"]) <= 4.0 * median_h)
                    )
                    if is_wrapped_continuation:
                        block.append(nxt)
                        j += 1
                    else:
                        break
                else:
                    break

            tbl_rows = _build_table_from_block(block)
            if tbl_rows:
                tables.append(tbl_rows)
                for r in tbl_rows:
                    non_empty = [c.replace("\n", " ; ").strip() for c in r if c.strip()]
                    if len(non_empty) >= 2:
                        layout_lines.append(" | ".join(c.replace("\n", " ; ").strip() for c in r))
                    elif non_empty:
                        layout_lines.append(non_empty[0])
            i = j
        else:
            layout_lines.append(ln["segs"][0]["text"])
            i += 1

    layout_text = "\n".join(line for line in layout_lines if line.strip())
    return layout_text, tables


def _merge_paddle_tables(
    word_tables: List[List[List[str]]],
    pp_tables: List[List[List[str]]],
) -> List[List[List[str]]]:
    """
    Merges layout-reconstructed tables from word boxes with optional PPStructure HTML tables,
    preferring whichever representation is richer while keeping non-overlapping tables.
    """
    clean_word = [t for t in (word_tables or []) if t and any(any(str(c).strip() for c in r) for r in t)]
    clean_pp = [t for t in (pp_tables or []) if t and any(any(str(c).strip() for c in r) for r in t)]

    if not clean_pp:
        return clean_word
    if not clean_word:
        return clean_pp

    def _tbl_score(tbl: List[List[str]]) -> float:
        non_empty = sum(1 for r in tbl for c in r if str(c).strip())
        max_cols = max((len(r) for r in tbl), default=0)
        alnum = sum(sum(1 for ch in str(c) if ch.isalnum()) for r in tbl for c in r)
        return float(alnum + non_empty * 5 + max_cols * 20)

    def _tbl_tokens(tbl: List[List[str]]) -> set:
        toks = set()
        for r in tbl:
            for c in r:
                for tok in re.findall(r"[a-z0-9]{2,}", str(c).lower()):
                    toks.add(tok)
        return toks

    pp_total = sum(_tbl_score(t) for t in clean_pp)
    word_total = sum(_tbl_score(t) for t in clean_word)
    pp_max_cols = max((max((len(r) for r in t), default=0) for t in clean_pp), default=0)

    if pp_max_cols >= 2 and pp_total >= word_total * 0.90:
        primary, secondary = clean_pp, clean_word
    else:
        primary, secondary = clean_word, clean_pp

    primary_tokens = set()
    for t in primary:
        primary_tokens |= _tbl_tokens(t)

    merged = list(primary)
    for tbl in secondary:
        toks = _tbl_tokens(tbl)
        if not toks:
            continue
        overlap = len(toks & primary_tokens) / float(len(toks))
        if overlap < 0.35:
            merged.append(tbl)
            primary_tokens |= toks
    return merged


def run_built_in_ocr(
    raw_bytes: bytes,
    section_key: str = "learning_plan",
    *,
    enable_deskew: bool = True,
) -> Dict[str, Any]:
    """
    Runs the complete zero-config Default Built-In OCR Engine:
      1. Multi-stage Pillow + NumPy preprocessing (high-DPI upscale, illumination norm,
         adaptive Otsu+Sauvola thresholding, projection-profile deskew, padding, clean RGB)
      2. Layout-aware word-level bounding box OCR:
         - Primary: PaddleOCR (+ optional PPStructure table recognition) on clean upscaled RGB
         - Fallback 1: Tesseract multi-pass TSV (`image_to_data` + PSM 6 / PSM 4 / PSM 3)
         - Fallback 2 (Windows local dev): Native Windows WinRT OCR with word bounding boxes
      3. Column-gutter & continuation-row table reconstruction
    Returns dict with keys: raw_text, tables, words, engine, diagnostics.
    """
    prep = preprocess_ocr_image(raw_bytes, enable_deskew=enable_deskew)
    gray_img = prep["gray_image"]
    binary_img = prep["binary_image"]
    rgb_img = prep.get("rgb_image") or gray_img.convert("RGB")
    proc_w, proc_h = prep["processed_size"]

    # Primary Engine: PaddleOCR (+ optional PPStructure) on clean upscaled RGB image
    paddle_out = None
    try:
        import paddle_ocr_engine

        paddle_out = paddle_ocr_engine.ocr_words_paddle(rgb_img, section_key=section_key)
    except Exception as exc:
        logger.debug("PaddleOCR wrapper unavailable or failed: %s", exc)
        paddle_out = None

    if paddle_out and (paddle_out[0] or paddle_out[1]):
        words, pp_tables, engine_name, meta = paddle_out
        layout_text, word_tables = (
            reconstruct_layout_from_words(words, proc_w, proc_h) if words else ("", [])
        )
        tables = _merge_paddle_tables(word_tables, pp_tables)
        if not layout_text and tables:
            layout_text = "\n".join(
                " | ".join(str(c).replace("\n", " ; ").strip() for c in r)
                for tbl in tables
                for r in tbl
                if any(str(c).strip() for c in r)
            )
        return {
            "raw_text": layout_text,
            "tables": tables,
            "words": words,
            "engine": engine_name,
            "diagnostics": {
                "original_size": list(prep["original_size"]),
                "processed_size": list(prep["processed_size"]),
                "scale_factor": prep["scale_factor"],
                "skew_angle_deg": prep["skew_angle_deg"],
                "otsu_threshold": prep["otsu_threshold"],
                "illumination_corrected": prep["illumination_corrected"],
                "word_count": len(words),
                "table_count": len(tables),
                "ppstructure_tables": len(pp_tables),
                "psm_used": meta.get("psm_used", "paddleocr"),
            },
        }

    # Fallbacks: Tesseract TSV -> Native Windows WinRT OCR
    ocr_out = _ocr_words_tesseract(gray_img, binary_img, section_key=section_key)
    if not ocr_out or not ocr_out[0]:
        ocr_out = _ocr_words_winrt(gray_img, binary_img)

    if not ocr_out or not ocr_out[0]:
        return {
            "raw_text": "",
            "tables": [],
            "words": [],
            "engine": "built_in_default_ocr",
            "diagnostics": {
                "original_size": list(prep["original_size"]),
                "processed_size": list(prep["processed_size"]),
                "scale_factor": prep["scale_factor"],
                "skew_angle_deg": prep["skew_angle_deg"],
                "otsu_threshold": prep["otsu_threshold"],
                "illumination_corrected": prep["illumination_corrected"],
                "word_count": 0,
                "table_count": 0,
                "psm_used": "none",
            },
        }

    words, engine_name, meta = ocr_out
    layout_text, tables = reconstruct_layout_from_words(words, proc_w, proc_h)

    return {
        "raw_text": layout_text,
        "tables": tables,
        "words": words,
        "engine": engine_name,
        "diagnostics": {
            "original_size": list(prep["original_size"]),
            "processed_size": list(prep["processed_size"]),
            "scale_factor": prep["scale_factor"],
            "skew_angle_deg": prep["skew_angle_deg"],
            "otsu_threshold": prep["otsu_threshold"],
            "illumination_corrected": prep["illumination_corrected"],
            "word_count": len(words),
            "table_count": len(tables),
            "psm_used": meta.get("psm_used", "6"),
        },
    }


# -------------------------------------------------------------------------
# STRUCTURED STEP 1 SECTION PARSERS (TABLES + LAYOUT-AWARE TEXT)
# -------------------------------------------------------------------------

_PROGRAM_HINTS = [
    ("electrical", "EE", "Bachelor of Science in Electrical Engineering", "Department of Electrical Engineering"),
    ("electronics", "ECE", "Bachelor of Science in Electronics Engineering", "Department of Electronics Engineering"),
    ("civil", "CE", "Bachelor of Science in Civil Engineering", "Department of Civil Engineering"),
    ("mechanical", "ME", "Bachelor of Science in Mechanical Engineering", "Department of Mechanical Engineering"),
    ("sanitary", "SE", "Bachelor of Science in Sanitary Engineering", "Department of Sanitary Engineering"),
    ("agricultural", "ABE", "Bachelor of Science in Agricultural and Biosystems Engineering", "Department of Agricultural and Biosystems Engineering"),
    ("biosystems", "ABE", "Bachelor of Science in Agricultural and Biosystems Engineering", "Department of Agricultural and Biosystems Engineering"),
    ("geodetic", "GE", "Bachelor of Science in Geodetic Engineering", "Department of Geodetic Engineering"),
    ("mining", "MinE", "Bachelor of Science in Mining Engineering", "Department of Mining Engineering"),
    ("geology", "BSGeo", "Bachelor of Science in Geology", "Department of Geology"),
]


def _infer_program_from_text(val: str) -> Tuple[str, str, str]:
    low = (val or "").lower()
    for kw, code, full_name, dept in _PROGRAM_HINTS:
        if kw in low:
            return code, full_name, dept
    m_code = re.match(r"^\s*(BSEE|BSCE|BSME|BSECE|BSSE|BSABE|BSGE|BSMINE|BSGEO|EE|CE|ME|ECE|SE|ABE|GE|MINE)\b", val or "", re.I)
    if m_code:
        tok = m_code.group(1).upper().replace("BS", "")
        if tok == "GEO":
            tok = "BSGeo"
        elif tok == "MINE":
            tok = "MinE"
        for _, code, full_name, dept in _PROGRAM_HINTS:
            if code.upper() == tok.upper():
                return code, full_name, dept
    return "", "", ""


def _parse_units_breakdown(val: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    s = (val or "").strip()
    if not s:
        return out
    out["credit_units"] = s
    low = s.lower()

    m_lec = re.search(r"(\d+(?:\.\d+)?)\s*(?:units?\s*)?(?:lec(?:ture)?)", low)
    m_lab = re.search(r"(\d+(?:\.\d+)?)\s*(?:units?\s*)?(?:lab(?:oratory)?)", low)
    if not m_lec:
        m_lec = re.search(r"lec(?:ture)?\s*[:=\-]?\s*(\d+(?:\.\d+)?)", low)
    if not m_lab:
        m_lab = re.search(r"lab(?:oratory)?\s*[:=\-]?\s*(\d+(?:\.\d+)?)", low)

    lec_u = float(m_lec.group(1)) if m_lec else None
    lab_u = float(m_lab.group(1)) if m_lab else None

    m_tot = re.search(r"(\d+(?:\.\d+)?)", low)
    tot_u = float(m_tot.group(1)) if m_tot else None

    if lec_u is not None or lab_u is not None:
        lec_u = lec_u if lec_u is not None else 0.0
        lab_u = lab_u if lab_u is not None else 0.0
        out["lecture_units"] = lec_u
        out["lec_units"] = lec_u
        out["lab_units"] = lab_u
        out["units"] = round(lec_u + lab_u, 2) if (lec_u + lab_u) > 0 else (tot_u or 0.0)
        if lec_u > 0 and lab_u > 0:
            out["lec_lab"] = "Lecture/Laboratory"
        elif lab_u > 0:
            out["lec_lab"] = "Laboratory"
        else:
            out["lec_lab"] = "Lecture"
    elif tot_u is not None:
        out["units"] = tot_u
        if "lab" in low and "lec" not in low:
            out["lecture_units"] = 0.0
            out["lec_units"] = 0.0
            out["lab_units"] = tot_u
            out["lec_lab"] = "Laboratory"
        elif "lec" in low and "lab" in low:
            out["lecture_units"] = tot_u
            out["lec_units"] = tot_u
            out["lab_units"] = 0.0
            out["lec_lab"] = "Lecture/Laboratory"
        else:
            out["lecture_units"] = tot_u
            out["lec_units"] = tot_u
            out["lab_units"] = 0.0
            out["lec_lab"] = "Lecture"
    return out


def _extract_kv_pairs_from_tables_and_text(
    raw_text: str,
    tables: List[List[List[str]]],
) -> List[Tuple[str, str]]:
    """Collects (key, value) pairs from reconstructed tables AND colon/pipe text lines."""
    pairs: List[Tuple[str, str]] = []
    for tbl in tables or []:
        for row in tbl:
            cells = _non_empty_cells(row)
            if len(cells) >= 2:
                # Handle 4-column key-val-key-val layouts (e.g. Course Code | EE 211 | Credit Units | 3.0)
                if len(cells) >= 4 and len(cells[0]) < 35 and len(cells[2]) < 35:
                    pairs.append((cells[0], cells[1]))
                    pairs.append((cells[2], cells[3]))
                else:
                    pairs.append((cells[0], " ".join(cells[1:])))

    for ln in str(raw_text or "").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        # Split multi-pair pipe lines like "Course Code: EE 211 | Credit Units: 3.0 Units"
        segments = [s.strip() for s in re.split(r"\s*\|\s*|\t+", ln) if s.strip()]
        if len(segments) == 2 and ":" not in segments[0] and len(segments[0]) < 38:
            pairs.append((segments[0], segments[1]))
        else:
            for seg in segments:
                m = re.match(r"^([A-Za-z][A-Za-z0-9\s/.\-&]{1,36}?)\s*[:=]\s*(.+)$", seg)
                if m:
                    pairs.append((m.group(1).strip(), m.group(2).strip()))
    return pairs


def _parse_ocr_course_info(raw_text: str, tables: List[List[List[str]]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    joined = str(raw_text or "")

    if re.search(r"University\s+of\s+Southeastern\s+Philippines", joined, re.I):
        out["university"] = "University of Southeastern Philippines"

    pairs = _extract_kv_pairs_from_tables_and_text(raw_text, tables)
    for raw_k, raw_v in pairs:
        k = re.sub(r"\s+", " ", raw_k.lower().rstrip(":=-").strip())
        v = re.sub(r"\s+", " ", raw_v.strip())
        if not v:
            continue
        if k in ("university", "institution"):
            out.setdefault("university", v)
        elif k in ("college", "college / school", "college/school"):
            out["college"] = v
        elif k in ("department", "department / unit", "academic unit"):
            out["department"] = v
        elif k in ("program", "program name", "degree program", "degree"):
            out["program"] = v
            out["program_name"] = v
            p_code, p_full, p_dept = _infer_program_from_text(v)
            if p_code:
                out.setdefault("program_code", p_code)
            if p_full and len(v) < 12:
                out["program"] = p_full
                out["program_name"] = p_full
            if p_dept:
                out.setdefault("department", p_dept)
        elif k in ("program code", "course program"):
            out["program_code"] = v
        elif k in ("course code", "subject code", "course no", "course no."):
            if " - " in v or " – " in v:
                delim = " – " if " – " in v else " - "
                c_code, c_title = v.split(delim, 1)
                out["course_code"] = c_code.strip()
                out.setdefault("course_title", c_title.strip())
            else:
                out["course_code"] = v[:32]
        elif k in ("course title", "course name", "subject title", "descriptive title"):
            out["course_title"] = v
        elif k in ("credit", "credit units", "units", "course credit", "credit unit"):
            out.update(_parse_units_breakdown(v))
        elif k in ("lecture units", "lec units", "lec"):
            m = re.search(r"(\d+(?:\.\d+)?)", v)
            if m:
                out["lecture_units"] = float(m.group(1))
                out["lec_units"] = float(m.group(1))
        elif k in ("laboratory units", "lab units", "lab"):
            m = re.search(r"(\d+(?:\.\d+)?)", v)
            if m:
                out["lab_units"] = float(m.group(1))
        elif k in ("no. of hours", "contact hours", "number of hours", "hours"):
            out["contact_hours"] = v
        elif k in ("pre-requisite", "pre-requisites", "prerequisite", "prerequisites"):
            out["prerequisites"] = v
        elif k in ("co-requisite", "co-requisites", "corequisite", "corequisites"):
            out["corequisites"] = v
        elif k in ("semester", "term"):
            out["semester"] = v
        elif k in ("academic year", "school year", "a.y.", "a.y", "sy", "s.y."):
            out["school_year"] = re.sub(r"^(?:A\.?Y\.?|S\.?Y\.?)\s*", "", v, flags=re.I).strip()
        elif ("semester" in k and ("year" in k or "a.y" in k or "s.y" in k)) or k in ("semester / a.y.", "semester/a.y."):
            out["semester_ay"] = v
        elif k in ("section", "class section", "program & section"):
            out["section"] = v
        elif k in ("schedule", "class schedule", "time & day", "days & time"):
            out["schedule"] = v
        elif k in ("room", "venue", "classroom", "room no", "room no."):
            out["room"] = v
        elif k in ("year level", "year"):
            out["year_level"] = v
        elif k in ("faculty", "faculty name", "instructor", "instructor name", "professor", "prepared by"):
            if not any(bad in v.lower() for bad in ("reviewed", "approved")):
                out["faculty_name"] = v
                out["faculty"] = v
        elif k in ("email", "email address", "e-mail", "faculty email"):
            out["faculty_email"] = v
        elif k in ("contact number", "contact no.", "contact no", "mobile", "phone", "telephone"):
            out["faculty_contact"] = v
        elif k in ("consultation hours", "consultation schedule", "consultation"):
            out["consultation_hours"] = v
        elif k in ("office", "faculty office", "consultation venue"):
            out["office"] = v
        elif k in ("program head", "department chair", "chairperson", "reviewed by"):
            out["program_head"] = v
        elif k in ("dean", "approved by", "approved"):
            out["dean_name"] = v
        elif k in ("passing cutoff", "passing percentage", "passing grade", "passing"):
            m = re.search(r"(\d{2}(?:\.\d+)?)", v)
            if m:
                out["passing_percentage"] = float(m.group(1))
                out["passing_pct"] = float(m.group(1))
        elif k in ("transmutation", "transmutation base"):
            m = re.search(r"(\d{2})", v)
            if m:
                out["transmutation_base"] = int(m.group(1))

    # Synchronize semester, school_year, and semester_ay
    if out.get("semester_ay"):
        if not out.get("semester"):
            m_sem = re.search(r"((?:1st|2nd|First|Second|Midyear|Summer)\s*Semester|Summer|Midyear)", out["semester_ay"], re.I)
            if m_sem:
                out["semester"] = m_sem.group(1).strip()
        if not out.get("school_year"):
            m_sy = re.search(r"(20\d{2}\s*[-–]\s*20\d{2})", out["semester_ay"])
            if m_sy:
                out["school_year"] = re.sub(r"\s+", "", m_sy.group(1).replace("–", "-"))
    elif out.get("semester") and out.get("school_year"):
        out["semester_ay"] = f"{out['semester']}, A.Y. {out['school_year']}"
    elif out.get("semester"):
        out["semester_ay"] = out["semester"]

    # Synchronize lec_units / lab_units -> units / credit_units
    if ("lecture_units" in out or "lab_units" in out) and "units" not in out:
        lu = float(out.get("lecture_units", 0.0) or 0.0)
        lbu = float(out.get("lab_units", 0.0) or 0.0)
        out["units"] = round(lu + lbu, 2)
        if not out.get("credit_units"):
            if lu > 0 and lbu > 0:
                out["credit_units"] = f"{out['units']:.1f} Units ({lu:g} Lec, {lbu:g} Lab)"
                out["lec_lab"] = "Lecture/Laboratory"
            elif lbu > 0:
                out["credit_units"] = f"{lbu:.1f} Units – Laboratory"
                out["lec_lab"] = "Laboratory"
            else:
                out["credit_units"] = f"{lu:.1f} Units – Lecture"
                out["lec_lab"] = "Lecture"

    # Infer program_code / program_name from course_code if still missing
    if out.get("course_code") and not out.get("program_code"):
        p_code, p_full, p_dept = _infer_program_from_text(out["course_code"])
        if p_code:
            out["program_code"] = p_code
            out.setdefault("program", p_full)
            out.setdefault("program_name", p_full)
            out.setdefault("department", p_dept)

    return out


def _parse_ocr_course_desc(raw_text: str, tables: List[List[List[str]]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    pairs = _extract_kv_pairs_from_tables_and_text(raw_text, tables)
    kv_keys_consumed = set()
    for raw_k, raw_v in pairs:
        k = re.sub(r"\s+", " ", raw_k.lower().rstrip(":=-").strip())
        v = raw_v.strip()
        if not v:
            continue
        if k in ("version", "version number", "version no", "version no."):
            out["version_number"] = v
            kv_keys_consumed.add(raw_k.lower())
        elif k in ("version note", "revision status", "revision type"):
            out["version_note"] = v
            kv_keys_consumed.add(raw_k.lower())
        elif k in ("year level", "year"):
            out["year_level"] = v
            kv_keys_consumed.add(raw_k.lower())
        elif k in ("contact hours", "no. of hours", "number of hours"):
            out["contact_hours"] = v
            kv_keys_consumed.add(raw_k.lower())
        elif k in ("faculty", "faculty name", "instructor"):
            out["faculty_name"] = v
            kv_keys_consumed.add(raw_k.lower())
        elif k in ("email", "email address", "faculty email", "e-mail"):
            out["faculty_email"] = v
            kv_keys_consumed.add(raw_k.lower())
        elif k in ("contact number", "contact no.", "contact no", "mobile"):
            out["faculty_contact"] = v
            kv_keys_consumed.add(raw_k.lower())
        elif k in ("office", "faculty office"):
            out["office"] = v
            kv_keys_consumed.add(raw_k.lower())
        elif k in ("consultation hours", "consultation schedule"):
            out["consultation_hours"] = v
            kv_keys_consumed.add(raw_k.lower())
        elif k in ("consultation venue", "venue"):
            out["consultation_venue"] = v
            kv_keys_consumed.add(raw_k.lower())
        elif k in ("course description", "description"):
            out["course_description"] = v
            kv_keys_consumed.add(raw_k.lower())
        elif k in ("student workload", "workload", "workload description", "course workload"):
            out["workload_description"] = v
            kv_keys_consumed.add(raw_k.lower())

    # Extract multi-line Course Description and Student Workload blocks from raw_text if not captured
    m_desc = re.search(
        r"(?:Course\s+Description)\s*[:\-]?\s*(.+?)(?=\n\s*(?:Student\s+Workload|Workload|Pre-?requisite|Co-?requisite|Part\s+[IVX]+|SDG|Assessment)|\Z)",
        str(raw_text or ""),
        re.I | re.S,
    )
    if m_desc and len(m_desc.group(1).strip()) > len(out.get("course_description", "")):
        out["course_description"] = re.sub(r"\s+", " ", m_desc.group(1)).strip()

    m_work = re.search(
        r"(?:Student\s+Workload|Course\s+Workload)\s*[:\-]?\s*(.+?)(?=\n\s*(?:Pre-?requisite|Co-?requisite|Part\s+[IVX]+|SDG|Assessment)|\Z)",
        str(raw_text or ""),
        re.I | re.S,
    )
    if m_work and len(m_work.group(1).strip()) > len(out.get("workload_description", "")):
        out["workload_description"] = re.sub(r"\s+", " ", m_work.group(1)).strip()

    # Fallback: if plain prose was pasted directly for course_desc without headers
    if not out.get("course_description"):
        lines = [ln.strip() for ln in str(raw_text or "").splitlines() if ln.strip()]
        prose_lines = [
            ln for ln in lines
            if not re.match(r"^(?:version|year\s*level|email|contact|office|consultation|faculty|instructor|workload)\b.*[:=]", ln, re.I)
        ]
        if prose_lines:
            out["course_description"] = "\n".join(prose_lines)

    return out


def _normalize_ocr_domain_text(text: str) -> str:
    """Repairs common real-world OCR character confusions in USeP syllabus codes."""
    if not text:
        return ""
    s = str(text)
    # CLOI / CLOl / CL01 / CL02 -> CLO1 / CLO2; C01 -> CO1
    s = re.sub(r"\bCL[O0]([Il])\b", "CLO1", s)
    s = re.sub(r"\bCL0(\d+)\b", r"CLO\1", s)
    s = re.sub(r"\bC0(\d+)\b", r"CO\1", s)
    # FAI / SAI / MAI -> FA1 / SA1 / MA1
    s = re.sub(r"\b(FA|SA|MA)[Il]\b", r"\g<1>1", s)
    # IGA I / IGA l -> IGA1
    s = re.sub(r"\bIGA\s*[Il]\b", "IGA1", s)
    # PGOa / PGOe / PGOc -> PGO a / PGO e / PGO c
    s = re.sub(r"\bPGO([a-m])\b", r"PGO \1", s)
    # PI codes like a.l / a.i / c.i -> a.1 / c.1
    s = re.sub(r"\b([a-m])\.([lIi])\b", r"\1.1", s)
    # Header confusion "Pl" -> "PI" when near PGO or between pipes
    s = re.sub(r"\b(PGO[^|\n]{0,12})\bPl\b", r"\1PI", s)
    s = re.sub(r"(\|\s*)Pl(\s*\|)", r"\1PI\2", s)
    return s


def _normalize_ied_tag(raw: str) -> str:
    """Extracts normalized I / E / D curriculum delivery level tags."""
    s = (raw or "").strip()
    if not s:
        return ""
    # OCR often reads standalone capital 'I' in an IED column as '1' or 'l'
    if s in ("1", "l", "|"):
        return "I"
    tokens: List[str] = []
    if re.search(r"\bIntroduced\b", s, re.I):
        tokens.append("I")
    if re.search(r"\bEnabled\b", s, re.I):
        tokens.append("E")
    if re.search(r"\bDemonstrated\b", s, re.I):
        tokens.append("D")
    if not tokens:
        cleaned = re.sub(r"[\(\)\[\]]", " ", s).strip()
        if re.fullmatch(r"[IED1](?:[\s,/&\-]+[IED1])*", cleaned, re.I):
            for ch in re.findall(r"[IED1]", cleaned.upper()):
                ch = "I" if ch == "1" else ch
                if ch not in tokens:
                    tokens.append(ch)
        else:
            m = re.search(r"(?:IED|Level|Delivery)\s*[:=\-]?\s*([IED1](?:[\s,/]+[IED1])*)\b", s, re.I)
            if m:
                for ch in re.findall(r"[IED1]", m.group(1).upper()):
                    ch = "I" if ch == "1" else ch
                    if ch not in tokens:
                        tokens.append(ch)
    return ", ".join(tokens)


def _enrich_clo_from_program_structure(
    entry: Dict[str, Any],
    pgo_map: Dict[str, Dict[str, str]],
) -> Dict[str, Any]:
    pgo = str(entry.get("program_outcomes") or "").strip()
    pi = str(entry.get("performance_indicator") or "").strip()

    # Try matching PGO token in pgo_map
    token = ""
    if pgo:
        m_p = re.search(r"(?:PGO|PO|SO|GO)\s*[-:]?\s*([a-m]|\d{1,2})\b", pgo, re.I)
        if m_p:
            token = m_p.group(1).lower()
    if not token and pi:
        m_pi = re.match(r"^([a-m]|\d{1,2})\.\d+\b", pi, re.I)
        if m_pi:
            token = m_pi.group(1).lower()

    if token and token in pgo_map:
        ref = pgo_map[token]
        if not entry.get("program_outcomes"):
            entry["program_outcomes"] = ref["pgo_code"]
        if not entry.get("graduate_outcome_desc"):
            entry["graduate_outcome_desc"] = ref["desc"]
        if not entry.get("performance_indicator"):
            entry["performance_indicator"] = ref["pi"]
        if not entry.get("iga_aligned"):
            entry["iga_aligned"] = ref["iga"]

    # Sync canonical + alias fields
    entry["pgo"] = entry.get("program_outcomes", "")
    entry["pi"] = entry.get("performance_indicator", "")
    entry["iga"] = entry.get("iga_aligned", "")
    entry["ied_level"] = entry.get("ied", "")
    entry["degree_target"] = float(entry.get("target_score_pct", 75.0))
    entry["target_pct"] = float(entry.get("target_class_pass_pct", 50.0))
    return entry


def _parse_ocr_course_outcomes(
    raw_text: str,
    tables: List[List[List[str]]],
    program_code: str = "EE",
) -> Dict[str, Any]:
    pgo_map = _parse_pgo_lookup(tables or [], program_code or "EE")
    cos: List[Dict[str, Any]] = []
    seen_ids = set()

    def _build_clo_entry(co_id: str, desc: str, extras: List[str]) -> Dict[str, Any]:
        pgo_code = ""
        grad_desc = ""
        pi_desc = ""
        iga_str = ""
        ied_str = ""
        target_score = 75.0
        target_class = 50.0
        pct_vals: List[float] = []

        for ex in extras:
            cell = _normalize_ocr_domain_text(ex.strip())
            if not cell:
                continue
            # I/E/D cell (standalone or trailing after IGA e.g. "IGA2 I" / "IGA2 1" / "IGA5 E")
            ied_cand = _normalize_ied_tag(cell)
            if ied_cand and not ied_str:
                ied_str = ied_cand
                if len(cell) <= 16:
                    continue
            # IGA cell (possibly with trailing I/E/D token e.g. "IGA2 1" or "IGA5 E")
            m_iga_ied = re.search(r"\b(IGA\s*[-]?\s*\d+)\s+([IED1l])\s*$", cell, re.I)
            if m_iga_ied and not ied_str:
                ied_str = _normalize_ied_tag(m_iga_ied.group(2))
            m_iga = re.findall(r"\bIGA\s*[-]?\s*\d+\b", cell, re.I)
            if m_iga:
                norm_igas = []
                for g in m_iga:
                    ng = re.sub(r"\s+|-", "", g.upper())
                    if ng not in norm_igas:
                        norm_igas.append(ng)
                iga_str = ", ".join(norm_igas)
                if len(cell) <= 30:
                    continue
            # PGO cell (may also carry PI e.g. "PGO a a.1")
            m_pgo = re.search(r"\b(?:PGO|PO|SO|GO)\s*[-:]?\s*([a-m]|\d{1,2})\b", cell, re.I)
            if m_pgo:
                tok = m_pgo.group(1).lower()
                pgo_code = f"PGO{tok}" if tok.isdigit() else f"PGO {tok}"
                if len(cell) > 25 and not grad_desc:
                    grad_desc = cell
            # PI cell (anywhere inside cell e.g. "a.1" or "PGO a a.1")
            m_pi_any = re.search(r"\b((?:[a-m]|\d{1,2})\.[1-9](?:\.[^|]{0,120})?)\b", cell, re.I)
            if m_pi_any and not pi_desc:
                pi_desc = m_pi_any.group(1).strip()
            elif re.search(r"\bPI\s*[-:]?\s*[a-m\d]+\.\d+", cell, re.I):
                pi_desc = cell
            # Graduate outcome desc e.g. "a) Apply knowledge..."
            if re.match(r"^[a-m]\)\s+\w+", cell, re.I) and not grad_desc:
                grad_desc = cell
                if not pgo_code:
                    pgo_code = f"PGO {cell[0].lower()}"
            # Target percentages
            for pm in re.findall(r"(\d{2}(?:\.\d+)?)\s*%", cell):
                pct_vals.append(float(pm))

        # Also harvest inline PGO / PI / IGA / IED accidentally merged into description
        desc = _normalize_ocr_domain_text(desc)
        if not pgo_code:
            m_dp = re.search(r"\s+\b(?:PGO|PO|SO|GO)\s*[-:]?\s*([a-m]|\d{1,2})\b(.*)$", desc, re.I)
            if m_dp:
                tok = m_dp.group(1).lower()
                pgo_code = f"PGO{tok}" if tok.isdigit() else f"PGO {tok}"
                tail_str = m_dp.group(2).strip()
                if tail_str:
                    m_tpi = re.search(r"\b((?:[a-m]|\d{1,2})\.[1-9])\b", tail_str, re.I)
                    if m_tpi and not pi_desc:
                        pi_desc = m_tpi.group(1)
                    m_tiga = re.search(r"\b(IGA\s*[-]?\s*\d+)\b", tail_str, re.I)
                    if m_tiga and not iga_str:
                        iga_str = re.sub(r"\s+|-", "", m_tiga.group(1).upper())
                desc = desc[:m_dp.start()].strip()

        if not ied_str:
            m_end_ied = re.search(r"\s*[\(\[]\s*([IED](?:[\s,/]+[IED])*)\s*[\)\]]\s*$", desc)
            if m_end_ied:
                ied_str = _normalize_ied_tag(m_end_ied.group(1))
                desc = desc[:m_end_ied.start()].strip()

        if pct_vals:
            target_score = pct_vals[0]
            if len(pct_vals) >= 2:
                target_class = pct_vals[1]

        entry = {
            "co_id": co_id,
            "description": re.sub(r"\s+", " ", desc).strip(),
            "program_outcomes": pgo_code,
            "graduate_outcome_desc": grad_desc,
            "performance_indicator": pi_desc,
            "iga_aligned": iga_str,
            "ied": ied_str,
            "target_score_pct": target_score,
            "target_class_pass_pct": target_class,
        }
        return _enrich_clo_from_program_structure(entry, pgo_map)

    # 1. Table-based extraction (preserves multi-column PGO / PI / IGA / IED cells)
    for tbl in tables or []:
        if not tbl:
            continue
        col_map: Dict[str, int] = {}
        hdr_row_idx = -1
        for r_idx, row in enumerate(tbl[:2]):
            row_norm = [_normalize_ocr_domain_text(c).lower().strip() for c in row]
            # Never treat a data row starting with CLO1 / CO1 as a header row!
            if row_norm and re.match(r"^(?:clo|co|cilo)\s*[-#]?\s*\d+\b", row_norm[0]):
                continue
            joined_hdr = " ".join(row_norm)
            if any(k in joined_hdr for k in ("course learning outcome", "course outcome", "performance indicator", "pgo", "iga", "ied")):
                hdr_row_idx = r_idx
                for ci, cell in enumerate(row_norm):
                    if re.search(r"\b(clo|co)\s*(code|id|no)?\b", cell) and "outcome" not in cell and "desc" not in cell:
                        col_map.setdefault("co_id", ci)
                    elif any(k in cell for k in ("course learning outcome", "course outcome", "description", "outcome statement")):
                        col_map.setdefault("desc", ci)
                    elif "performance indicator" in cell or re.search(r"\bpi\b", cell):
                        col_map.setdefault("pi", ci)
                    elif any(k in cell for k in ("pgo", "graduate outcome", "program outcome", "so")):
                        col_map.setdefault("pgo", ci)
                    elif "iga" in cell:
                        col_map.setdefault("iga", ci)
                    elif any(k in cell for k in ("i/e/d", "ied", "level", "delivery")):
                        col_map.setdefault("ied", ci)
                break

        for r_idx, row in enumerate(tbl):
            if r_idx == hdr_row_idx:
                continue
            cells = [_normalize_ocr_domain_text(c.strip()) for c in row]
            non_empty = _non_empty_cells(cells)
            if len(non_empty) < 2:
                continue
            c_idx = col_map.get("co_id", 0)
            first_val = cells[c_idx] if c_idx < len(cells) else non_empty[0]
            m_co = re.match(r"^(CLO|CO|CILO)\s*[-#]?\s*(\d+)\b\s*[:.\-–]?\s*(.*)$", first_val, re.I)
            if not m_co:
                continue
            prefix = m_co.group(1).upper()
            if prefix == "CILO":
                prefix = "CLO"
            co_id = f"{prefix}{m_co.group(2)}"
            if co_id in seen_ids:
                continue

            inline_rest = m_co.group(3).strip()
            desc_idx = col_map.get("desc", c_idx + 1)
            desc = inline_rest if len(inline_rest) > 12 else (cells[desc_idx] if desc_idx < len(cells) else "")
            if not desc:
                others = [c for idx, c in enumerate(cells) if idx != c_idx and c]
                desc = max(others, key=len) if others else ""
            if len(desc) < 6:
                continue

            skip_idxs = {c_idx} if inline_rest and len(inline_rest) > 12 else {c_idx, desc_idx}
            extras = [c for idx, c in enumerate(cells) if idx not in skip_idxs and c]
            for key in ("pgo", "pi", "iga", "ied"):
                ki = col_map.get(key)
                if ki is not None and ki < len(cells) and cells[ki] and ki not in skip_idxs:
                    if key == "ied":
                        extras.insert(0, f"IED: {cells[ki]}")
                    elif cells[ki] not in extras:
                        extras.append(cells[ki])

            cos.append(_build_clo_entry(co_id, desc, extras))
            seen_ids.add(co_id)

    # 2. Line / pipe-delimited text extraction fallback
    lines = [_normalize_ocr_domain_text(ln.strip()) for ln in str(raw_text or "").splitlines() if ln.strip()]
    for ln in lines:
        parts = [p.strip() for p in re.split(r"\s*\|\s*|\t+", ln) if p.strip()]
        if not parts:
            continue
        m_co = re.match(r"^(CLO|CO|CILO)\s*[-#]?\s*(\d+)\b\s*[:.\-–]?\s*(.*)$", parts[0], re.I)
        if m_co:
            prefix = m_co.group(1).upper()
            if prefix == "CILO":
                prefix = "CLO"
            co_id = f"{prefix}{m_co.group(2)}"
            if co_id in seen_ids:
                continue
            rest = m_co.group(3).strip()
            if rest and len(parts) >= 2:
                desc = rest
                extras = parts[1:]
            elif not rest and len(parts) >= 2:
                desc = parts[1]
                extras = parts[2:]
            else:
                desc = rest
                extras = []
            if len(desc) >= 6:
                cos.append(_build_clo_entry(co_id, desc, extras))
                seen_ids.add(co_id)

    # 3. Last resort: unlabelled substantive lines when user pastes plain CLO bullets
    if not cos:
        for ln in lines:
            clean_ln = re.sub(r"^[•\-\*]\s*", "", ln).strip()
            if len(clean_ln) > 18 and not re.match(r"^(?:Course\s+Learning\s+Outcomes?|Part\s+[IVX]+|CLO\s+(?:Code|Course))", clean_ln, re.I):
                co_id = f"CO{len(cos) + 1}"
                cos.append(_build_clo_entry(co_id, clean_ln, []))

    return {"course_outcomes": cos}


def _parse_ocr_prereq_sdg(raw_text: str, tables: List[List[List[str]]]) -> Dict[str, Any]:
    reqs: List[Dict[str, str]] = []
    sdgs: List[Dict[str, str]] = []
    seen_req = set()
    seen_sdg = set()

    def _add_req(req_type: str, code: str, title: str):
        code_c = re.sub(r"\s+", " ", code.strip())
        if not code_c or code_c.lower() in ("none", "n/a", "course code"):
            return
        k = (req_type.lower(), code_c.lower())
        if k not in seen_req:
            seen_req.add(k)
            reqs.append({"req_type": req_type, "course_code": code_c, "course_title": title.strip(" -–:|")})

    def _add_sdg(sdg_lbl: str, desc: str):
        lbl = re.sub(r"\s+", " ", sdg_lbl.strip())
        if not lbl:
            return
        if not lbl.lower().startswith("sdg") and re.match(r"^\d{1,2}\s*:", lbl):
            lbl = f"SDG {lbl}"
        k = lbl.lower()
        if k not in seen_sdg:
            seen_sdg.add(k)
            sdgs.append({"sdg": lbl, "description": re.sub(r"\s+", " ", desc.strip())})

    # Tables first
    for tbl in tables or []:
        for row in tbl:
            cells = [_normalize_ocr_domain_text(c) for c in _non_empty_cells(row)]
            if len(cells) < 2:
                continue
            c0, c1 = cells[0], cells[1]
            if re.match(r"^(?:SDG\s*)?\d{1,2}\s*:\s*[A-Za-z]", c0, re.I) or re.match(r"^SDG\s*\d{1,2}\b", c0, re.I):
                _add_sdg(c0, " ".join(cells[1:]))
            elif re.match(r"^(?:Pre-?requisite|Co-?requisite)s?$", c0, re.I):
                rt = "Co-requisite" if "co" in c0.lower() else "Pre-requisite"
                if len(cells) >= 3:
                    _add_req(rt, cells[1], " ".join(cells[2:]))
                else:
                    for part in re.split(r"[;\n]+", c1):
                        cm = re.search(r"\b([A-Z]{2,6}\s*\d{2,4}[A-Z]?)\b", part)
                        if cm:
                            code = cm.group(1)
                            title = part.replace(code, "", 1).strip(" -–:|")
                            _add_req(rt, code, title)

    # Text fallback
    for ln in str(raw_text or "").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        if re.search(r"\bSDG\s*\d{1,2}\b", ln, re.I) or re.match(r"^\d{1,2}\s*:\s*[A-Za-z].{8,}", ln):
            parts = [p.strip() for p in re.split(r"\s*\|\s*|\t+", ln) if p.strip()]
            if len(parts) >= 2:
                _add_sdg(parts[0], " ".join(parts[1:]))
            else:
                m_s = re.match(r"^((?:SDG\s*)?\d{1,2}\s*:\s*[^\-|]+?)\s*[\-|]\s*(.+)$", ln, re.I)
                if m_s:
                    _add_sdg(m_s.group(1), m_s.group(2))
                else:
                    parts2 = re.split(r"\s*[\-:|]\s*", ln, maxsplit=1)
                    _add_sdg(parts2[0], parts2[1] if len(parts2) > 1 else ln)
        else:
            rt = "Co-requisite" if re.search(r"co-?req", ln, re.I) else "Pre-requisite"
            for part in re.split(r"[;]+", ln):
                cm = re.search(r"\b([A-Z]{2,6}\s*\d{3}[A-Z]?)\b", part)
                if cm:
                    code = cm.group(1).strip()
                    rem = re.sub(r"^(?:Pre-?requisite|Co-?requisite)s?\s*[:\-|]*\s*", "", part, flags=re.I)
                    title = rem.replace(code, "", 1).strip(" -–:|")
                    _add_req(rt, code, title)

    pre_str = "; ".join(f"{r['course_code']} – {r['course_title']}".strip(" –") for r in reqs if r["req_type"] == "Pre-requisite")
    co_str = "; ".join(f"{r['course_code']} – {r['course_title']}".strip(" –") for r in reqs if r["req_type"] == "Co-requisite")
    return {
        "prerequisites": pre_str,
        "corequisites": co_str,
        "prereq_coreq_table": reqs,
        "sdg_table": sdgs,
    }


def _parse_ocr_assessment_activities(raw_text: str, tables: List[List[List[str]]]) -> Dict[str, Any]:
    acts: List[Dict[str, Any]] = []
    seen = set()

    def _add_act(code: str, activity: str, desc: str, clo_aligned: str = "", weight_pct: float = 0.0, items_per_term: int = 1, rubric_ref: str = ""):
        code_u = re.sub(r"\s+", "", code.upper())
        if code_u in seen:
            return
        seen.add(code_u)
        a_type = "Formative" if code_u.startswith("FA") else "Summative"
        acts.append({
            "type": a_type,
            "code": code_u,
            "activity": activity.strip()[:90] or code_u,
            "description": desc.strip() or activity.strip(),
            "clo_aligned": clo_aligned.strip(),
            "weight_pct": round(float(weight_pct or 0.0), 2),
            "items_per_term": max(1, int(items_per_term or 1)),
            "rubric_ref": rubric_ref.strip(),
        })

    for tbl in tables or []:
        for row in tbl:
            cells = [_normalize_ocr_domain_text(c) for c in _non_empty_cells(row)]
            if len(cells) < 2:
                continue
            # Check col 0 or col 1 for FA1 / SA1 / MA1
            code_idx = -1
            for ci in range(min(2, len(cells))):
                if re.match(r"^(?:FA|SA|MA)\s*\d+$", cells[ci], re.I):
                    code_idx = ci
                    break
            if code_idx < 0:
                continue
            code = cells[code_idx].upper()
            rest = cells[code_idx + 1:]
            if not rest or (len(rest) == 1 and re.fullmatch(r"\d+(?:\.\d+)?\s*%", rest[0])):
                continue
            activity = rest[0]
            desc = rest[1] if len(rest) >= 2 else activity
            joined_rest = " ".join(rest)
            clos = [f"{p.upper()}{n}" for p, n in re.findall(r"\b(CLO|CO)\s*(\d+)\b", joined_rest, re.I)]
            m_wt = re.search(r"(\d{1,3}(?:\.\d+)?)\s*%", joined_rest)
            wt = float(m_wt.group(1)) if m_wt else 0.0
            rub = next((c for c in rest if "rubric" in c.lower()), "")
            _add_act(code, activity, desc, ", ".join(dict.fromkeys(clos)), wt, 2 if "quiz" in activity.lower() else 1, rub)

    for ln in str(raw_text or "").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        parts = [p.strip() for p in re.split(r"\s*\|\s*|\t+", ln) if p.strip()]
        m = re.match(r"^(FA\s*\d+|SA\s*\d+|MA\s*\d+)\b[\s.:\-–]*(.*)$", parts[0], re.I)
        if not m:
            continue
        code = re.sub(r"\s+", "", m.group(1).upper())
        if code in seen:
            continue
        tail = m.group(2).strip()
        all_rest = ([tail] if tail else []) + parts[1:]
        if not all_rest:
            continue
        activity = all_rest[0]
        desc = all_rest[1] if len(all_rest) >= 2 else all_rest[0]
        joined_rest = " ".join(all_rest)
        clos = [f"{p.upper()}{n}" for p, n in re.findall(r"\b(CLO|CO)\s*(\d+)\b", joined_rest, re.I)]
        m_wt = re.search(r"(\d{1,3}(?:\.\d+)?)\s*%", joined_rest)
        wt = float(m_wt.group(1)) if m_wt else 0.0
        _add_act(code, activity, desc, ", ".join(dict.fromkeys(clos)), wt, 2 if "quiz" in activity.lower() else 1)

    return {"syllabus_assessment_activities": acts}


def _default_rubric_levels(count: int) -> List[Dict[str, Any]]:
    presets = {
        6: ["Excellent (5)", "Very Good (4)", "Satisfactory (3)", "Needs Improvement (2)", "Unsatisfactory (1)", "Unacceptable (0)"],
        5: ["Excellent (5)", "Very Good (4)", "Satisfactory (3)", "Needs Improvement (2)", "Poor (1)"],
        4: ["Exemplary (4)", "Proficient (3)", "Developing (2)", "Beginning (1)"],
        3: ["Exceeds Expectations (3)", "Meets Expectations (2)", "Needs Improvement (1)"],
    }
    labels = presets.get(count) or [f"Level {count - i}" for i in range(count)]
    return [{"level": max(0, count - 1 - i) if count == 6 else (count - i), "label": lbl} for i, lbl in enumerate(labels)]


def _parse_ocr_rubrics(raw_text: str, tables: List[List[List[str]]]) -> Dict[str, Any]:
    rubrics: List[Dict[str, Any]] = []
    measurement_lines: List[str] = []

    # Detect title/linked assessment hints from lines preceding rubric tables
    title_hint = ""
    linked_codes: List[str] = []
    clo_hints: List[str] = []
    for ln in str(raw_text or "").splitlines():
        s = ln.strip()
        if not s:
            continue
        if re.search(r"\brubric\b", s, re.I) and "|" not in s and len(s) < 120:
            title_hint = s
        if re.search(r"measurement\s+system|analytic\s+rubric|holistic\s+rubric", s, re.I) and "|" not in s:
            measurement_lines.append(s)
        for mc in re.findall(r"\b((?:FA|SA|MA)\d+)\b", s, re.I):
            u = mc.upper()
            if u not in linked_codes:
                linked_codes.append(u)
        for mcl in re.findall(r"\b((?:CLO|CO)\d+)\b", s, re.I):
            u = mcl.upper()
            if u not in clo_hints:
                clo_hints.append(u)

    # Parse structured rubric tables (Criteria | Weight? | Level 1 | Level 2 | ...)
    for t_idx, tbl in enumerate(tables or []):
        if len(tbl) < 2:
            continue
        hdr = [c.strip() for c in tbl[0]]
        hdr_low = " ".join(c.lower() for c in hdr)
        is_rubric_tbl = any(
            k in hdr_low
            for k in ("criteria", "criterion", "area to assess", "excellent", "satisfactory", "exemplary", "unsatisfactory", "proficient", "needs improvement", "beginning")
        )
        if not is_rubric_tbl:
            continue

        # Identify whether column 1 is a separate Weight/Points column
        has_weight_col = len(hdr) >= 3 and any(k in hdr[1].lower() for k in ("weight", "%", "pts", "points", "score"))
        desc_start_col = 2 if has_weight_col else 1
        level_headers = [c for c in hdr[desc_start_col:] if c]
        if level_headers:
            levels_obj = []
            n_lvls = len(level_headers)
            for li, lh in enumerate(level_headers):
                m_num = re.search(r"(\d+)", lh)
                lvl_num = int(m_num.group(1)) if m_num else max(0, n_lvls - li)
                levels_obj.append({"level": lvl_num, "label": lh})
        else:
            levels_obj = _default_rubric_levels(max(3, len(hdr) - desc_start_col))

        criteria_list: List[Dict[str, Any]] = []
        for row in tbl[1:]:
            cells = [c.strip() for c in row]
            if not any(cells):
                continue
            crit_raw = cells[0] if cells else ""
            if not crit_raw or re.match(r"^(?:total|overall|sum)\b", crit_raw, re.I):
                continue
            wt = 0.0
            if has_weight_col and len(cells) > 1:
                mw = re.search(r"(\d+(?:\.\d+)?)", cells[1])
                if mw:
                    wt = float(mw.group(1))
            if wt <= 0:
                mw = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|pts|points)", crit_raw, re.I)
                if mw:
                    wt = float(mw.group(1))
                    crit_raw = re.sub(r"[\(\[]?\s*\d+(?:\.\d+)?\s*(?:%|pts|points)\s*[\)\]]?", "", crit_raw, flags=re.I).strip(" -:")
            descs = [cells[ci] if ci < len(cells) else "" for ci in range(desc_start_col, desc_start_col + len(levels_obj))]
            criteria_list.append({
                "name": crit_raw,
                "criterion": crit_raw,
                "weight_pct": wt,
                "weight": wt,
                "max_points": wt,
                "descriptors": descs,
                "levels": descs,
            })

        if criteria_list:
            # Distribute equal weight if weights were not specified
            if all(c["weight_pct"] <= 0 for c in criteria_list):
                eq = round(100.0 / len(criteria_list), 1)
                for c in criteria_list:
                    c["weight_pct"] = eq
                    c["weight"] = eq
                    c["max_points"] = eq
            r_title = title_hint if (title_hint and t_idx == 0) else f"Rubric {len(rubrics) + 1}"
            primary_code = linked_codes[0] if linked_codes else ""
            rubrics.append({
                "title": r_title,
                "assessment_code": primary_code,
                "assessment_codes": list(linked_codes),
                "linked_assessment": primary_code,
                "target_part": "Entire Assessment",
                "used_for": r_title,
                "clo_ids": list(clo_hints),
                "scoring_mode": "weighted",
                "levels": levels_obj,
                "criteria": criteria_list,
            })

    # Fallback: parse pipe-delimited or bulleted criteria lines from raw_text
    if not rubrics:
        crit_rows: List[Dict[str, Any]] = []
        for ln in str(raw_text or "").splitlines():
            s = ln.strip()
            if not s or re.match(r"^(?:Criteria|Area\s+to\s+Assess|Part\s+VII|Measurement\s+System)", s, re.I):
                continue
            parts = [p.strip() for p in re.split(r"\s*\|\s*|\t+", s) if p.strip()]
            if len(parts) >= 2:
                mw = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|pts)?", parts[1] if len(parts) >= 3 and re.search(r"\d+\s*%?$", parts[1]) else parts[0])
                wt = float(mw.group(1)) if mw else 25.0
                cname = re.sub(r"[\(\[]?\s*\d+(?:\.\d+)?\s*(?:%|pts)\s*[\)\]]?", "", parts[0], flags=re.I).strip(" -:")
                descs = parts[2:] if (len(parts) >= 3 and re.fullmatch(r"\d+(?:\.\d+)?\s*(?:%|pts)?", parts[1], re.I)) else parts[1:]
                crit_rows.append({
                    "name": cname or "Criterion",
                    "criterion": cname or "Criterion",
                    "weight_pct": wt,
                    "weight": wt,
                    "max_points": wt,
                    "descriptors": descs,
                    "levels": descs,
                })
            else:
                m_c = re.match(r"^[•\-\*]?\s*([A-Za-z][^:\(\n]{2,55}?)\s*[\(\[:\-]\s*(\d+(?:\.\d+)?)\s*(?:%|pts|points)[\)\]]?\s*[:\-]?\s*(.*)$", s, re.I)
                if m_c:
                    wt = float(m_c.group(2))
                    cname = m_c.group(1).strip()
                    desc = m_c.group(3).strip()
                    crit_rows.append({
                        "name": cname,
                        "criterion": cname,
                        "weight_pct": wt,
                        "weight": wt,
                        "max_points": wt,
                        "descriptors": [desc] if desc else [],
                        "levels": [desc] if desc else [],
                    })
        if crit_rows:
            max_d = max(len(c["descriptors"]) for c in crit_rows)
            levels_obj = _default_rubric_levels(max(3, min(6, max_d or 4)))
            primary_code = linked_codes[0] if linked_codes else ""
            rubrics.append({
                "title": title_hint or "Imported Measurement Rubric",
                "assessment_code": primary_code,
                "assessment_codes": list(linked_codes),
                "linked_assessment": primary_code,
                "target_part": "Entire Assessment",
                "used_for": title_hint or "Assessment Rubric",
                "clo_ids": list(clo_hints),
                "scoring_mode": "weighted",
                "levels": levels_obj,
                "criteria": crit_rows,
            })

    return {
        "measurement_system": "\n".join(measurement_lines).strip(),
        "rubrics": rubrics,
    }


def _parse_ocr_grading_plan(raw_text: str, tables: List[List[List[str]]]) -> Dict[str, Any]:
    joined = str(raw_text or "")
    out: Dict[str, Any] = {
        "grading_system_type": "two_term",
        "midterm_weight": 50.0,
        "finals_weight": 50.0,
        "project_weight": 0.0,
        "lecture_weight": 75.0,
        "lab_weight": 25.0,
        "passing_percentage": 75.0,
        "transmutation_base": 50,
        "passing_grade_conditions": "",
        "assessment_weights": [],
    }

    # Detect Lecture/Lab vs Term+Project vs Two-Term percentages
    m_lec = re.search(r"Lecture(?:\s+Component)?\s*[:=\-–|]?\s*(\d{1,3}(?:\.\d+)?)\s*%", joined, re.I)
    m_lab = re.search(r"Lab(?:oratory)?(?:\s+Component)?\s*[:=\-–|]?\s*(\d{1,3}(?:\.\d+)?)\s*%", joined, re.I)
    m_mid = re.search(r"Midterm(?:\s+Grade|\s+Term|\s+Weight)?\s*[:=\-–|]?\s*(\d{1,3}(?:\.\d+)?)\s*%", joined, re.I)
    m_fin = re.search(r"Final(?:s|\s+Term|\s+Grade|\s+Weight)?\s*[:=\-–|]?\s*(\d{1,3}(?:\.\d+)?)\s*%", joined, re.I)
    m_prj = re.search(r"(?:Project|Major\s+(?:Assessment|Output|Project))\s*[:=\-–|]?\s*(\d{1,3}(?:\.\d+)?)\s*%", joined, re.I)

    if m_lec and m_lab:
        out["grading_system_type"] = "lecture_lab"
        out["lecture_weight"] = float(m_lec.group(1))
        out["lab_weight"] = float(m_lab.group(1))
    elif m_prj:
        out["grading_system_type"] = "term_project"
        out["project_weight"] = float(m_prj.group(1))
        if m_mid:
            out["midterm_weight"] = float(m_mid.group(1))
        if m_fin:
            out["finals_weight"] = float(m_fin.group(1))
    else:
        if m_mid:
            out["midterm_weight"] = float(m_mid.group(1))
        if m_fin:
            out["finals_weight"] = float(m_fin.group(1))

    m_pass = re.search(r"(?:Passing(?:\s+Grade|\s+Cutoff|\s+Percentage)?|<\s*)\s*[:=\-–]?\s*(\d{2}(?:\.\d+)?)\s*%?", joined, re.I)
    if m_pass:
        val = float(m_pass.group(1))
        if 50.0 <= val <= 90.0:
            out["passing_percentage"] = val
    if re.search(r"Base[-\s]?50|<\s*75\s*=\s*5\.00", joined, re.I):
        out["transmutation_base"] = 50

    # Extract per-assessment grading weights (SA1 40%, SA2 60%, Quizzes 30%, etc.)
    weights: List[Dict[str, Any]] = []
    seen_w = set()

    def _add_weight(code: str, term: str, activity: str, pct: float, clos: str = ""):
        if pct <= 0 or pct > 100:
            return
        k = (code.upper(), term.lower(), activity.lower(), pct)
        if k in seen_w:
            return
        seen_w.add(k)
        weights.append({
            "code": code.upper(),
            "term": term,
            "activity": activity.strip(),
            "weight_pct": round(pct, 2),
            "clo_aligned": clos.strip(),
        })

    for tbl in tables or []:
        for row in tbl:
            cells = [_normalize_ocr_domain_text(c) for c in _non_empty_cells(row)]
            if len(cells) < 2:
                continue
            row_str = " ".join(cells)
            if re.match(r"^(?:total|assessment\s+item|grade\s+equiv|transmutation)\b", cells[0], re.I):
                continue
            m_pct = re.search(r"(\d{1,3}(?:\.\d+)?)\s*%", row_str)
            if not m_pct:
                continue
            pct = float(m_pct.group(1))
            m_code = re.search(r"\b((?:FA|SA|MA)\d+)\b", row_str, re.I)
            code = m_code.group(1).upper() if m_code else f"SA{len(weights) + 1}"
            term = "Finals" if "final" in row_str.lower() else ("Midterm" if "midterm" in row_str.lower() else "Both Terms")
            clos = ", ".join(dict.fromkeys(f"{p.upper()}{n}" for p, n in re.findall(r"\b(CLO|CO)\s*(\d+)\b", row_str, re.I)))
            act_name = next((c for c in cells if "%" not in c and not re.fullmatch(r"(?:FA|SA|MA)\d+", c, re.I) and not re.fullmatch(r"(?:CLO|CO)\d+(?:,\s*(?:CLO|CO)\d+)*", c, re.I)), code)
            _add_weight(code, term, act_name, pct, clos)

    for ln in joined.splitlines():
        s = ln.strip()
        if not s or re.match(r"^(?:total|passing|midterm\s*[:=]|finals?\s*[:=]|lecture\s*[:=]|lab(?:oratory)?\s*[:=])", s, re.I):
            continue
        m_sa = re.search(r"\b((?:FA|SA|MA)\d+)\b.*?(\d{1,3}(?:\.\d+)?)\s*%", s, re.I)
        if m_sa:
            code = m_sa.group(1).upper()
            pct = float(m_sa.group(2))
            act = re.sub(r"\b(?:FA|SA|MA)\d+\b|\d{1,3}(?:\.\d+)?\s*%|\b(?:CLO|CO)\d+\b", "", s, flags=re.I)
            act = re.sub(r"[\|\t:\-–]+", " ", act).strip() or code
            clos = ", ".join(dict.fromkeys(f"{p.upper()}{n}" for p, n in re.findall(r"\b(CLO|CO)\s*(\d+)\b", s, re.I)))
            _add_weight(code, "Both Terms", act, pct, clos)

    out["assessment_weights"] = weights

    # Extract passing grade conditions narrative
    cond_lines: List[str] = []
    for ln in joined.splitlines():
        s = ln.strip()
        if not s or "|" in s:
            continue
        if any(k in s.lower() for k in ("attendance", "incomplete", "inc", "unauthorized withdrawal", "uw", "passing", "student handbook", "shall take", "must have", "conditions")):
            if not re.match(r"^(?:Part\s+VIII|Grading\s+System)\b", s, re.I):
                cond_lines.append(s)
    if cond_lines:
        out["passing_grade_conditions"] = "\n".join(cond_lines)
    elif not weights and joined.strip():
        out["passing_grade_conditions"] = joined.strip()

    return out


def _split_weeks_hours(time_frame: str) -> Tuple[str, str, str]:
    tf = re.sub(r"\s+", " ", (time_frame or "").strip())
    m_wk = re.search(r"(?:Weeks?|Wks?\.?)\s*\d+(?:\s*[-–to]+\s*\d+)?", tf, re.I)
    m_hr = re.search(r"\d+(?:\.\d+)?\s*(?:hrs?|hours?)", tf, re.I)
    weeks = m_wk.group(0).strip() if m_wk else ""
    hours = m_hr.group(0).strip() if m_hr else ""
    return weeks, hours, tf


def _parse_ocr_learning_plan(raw_text: str, tables: List[List[List[str]]]) -> Dict[str, Any]:
    rows_out: List[Dict[str, Any]] = []

    def _make_lp_row(
        weeks: str = "",
        hours: str = "",
        time_frame: str = "",
        topics: str = "",
        ilo: str = "",
        clo: str = "",
        tla: str = "",
        required_reading: str = "",
        assessment_activities: str = "",
    ) -> Dict[str, Any]:
        if time_frame and (not weeks or not hours):
            w2, h2, _ = _split_weeks_hours(time_frame)
            weeks = weeks or w2
            hours = hours or h2
        if not time_frame:
            if weeks and hours:
                time_frame = f"{weeks} ({hours})"
            else:
                time_frame = weeks or hours or f"Week {len(rows_out) + 1}"
        # Normalize CLO codes if present
        if clo:
            found_clos = [f"{p.upper()}{n}" for p, n in re.findall(r"\b(CLO|CO)\s*(\d+)\b", clo, re.I)]
            if found_clos:
                clo = ", ".join(dict.fromkeys(found_clos))
        return {
            "weeks": weeks,
            "hours": hours,
            "time_frame": time_frame,
            "topics": topics.strip(),
            "ilo": ilo.strip(),
            "clo": clo.strip(),
            "tla": tla.strip(),
            "required_reading": required_reading.strip(),
            "assessment_activities": assessment_activities.strip(),
            "merge_assessment_with_prev": False,
        }

    # 1. Header-aware table extraction (handles BOTH USeP MID-01 7-col AND Part IV 6-col orders!)
    for tbl in tables or []:
        if not tbl:
            continue
        col_map: Dict[str, int] = {}
        hdr_idx = -1
        for r_idx, row in enumerate(tbl[:2]):
            low_cells = [c.lower().strip() for c in row]
            joined_hdr = " ".join(low_cells)
            if any(k in joined_hdr for k in ("time frame", "topics", "intended learning", "ilo", "teaching", "tla", "assessment", "weeks")):
                hdr_idx = r_idx
                for ci, cell in enumerate(low_cells):
                    if re.search(r"\bweeks?\b", cell) and "hour" not in cell:
                        col_map.setdefault("weeks", ci)
                    elif re.search(r"\bhours?\b", cell) and "week" not in cell and "time" not in cell:
                        col_map.setdefault("hours", ci)
                    elif any(k in cell for k in ("time frame", "timeframe", "duration", "week/hour", "schedule")):
                        col_map.setdefault("time_frame", ci)
                    elif any(k in cell for k in ("intended learning", "ilo", "learning outcome")) and "clo" not in cell:
                        col_map.setdefault("ilo", ci)
                    elif re.search(r"\b(clo|co)\b", cell):
                        col_map.setdefault("clo", ci)
                    elif any(k in cell for k in ("topic", "content", "subject matter", "module")):
                        col_map.setdefault("topics", ci)
                    elif any(k in cell for k in ("tla", "teaching", "learning activit", "methodology", "delivery")):
                        col_map.setdefault("tla", ci)
                    elif any(k in cell for k in ("reading", "reference", "material", "resource")):
                        col_map.setdefault("required_reading", ci)
                    elif any(k in cell for k in ("assessment", "evaluation", "output", "task")):
                        col_map.setdefault("assessment_activities", ci)
                break

        for r_idx, row in enumerate(tbl):
            if r_idx == hdr_idx:
                continue
            cells = [_normalize_ocr_domain_text(c.strip()) for c in row]
            non_empty = _non_empty_cells(cells)
            if not non_empty:
                continue
            # Skip non-learning-plan tables if header wasn't found and row looks like KV metadata or CLO table
            if hdr_idx < 0:
                if len(non_empty) == 2 and len(non_empty[0]) < 26 and not re.search(r"week|\bhr|\bhour", non_empty[0], re.I):
                    continue
                if re.match(r"^(?:CLO|CO|Ref|FA|SA|PGO)\s*\d*\b", non_empty[0], re.I) and not any(re.search(r"week|\bhrs?\b|\bhours?\b", c, re.I) for c in non_empty):
                    continue

            if col_map:
                def _get(k: str) -> str:
                    idx = col_map.get(k)
                    return cells[idx] if (idx is not None and idx < len(cells)) else ""
                lp = _make_lp_row(
                    weeks=_get("weeks"),
                    hours=_get("hours"),
                    time_frame=_get("time_frame"),
                    topics=_get("topics"),
                    ilo=_get("ilo"),
                    clo=_get("clo"),
                    tla=_get("tla"),
                    required_reading=_get("required_reading"),
                    assessment_activities=_get("assessment_activities"),
                )
                if any(lp[k] for k in ("topics", "ilo", "assessment_activities")):
                    rows_out.append(lp)
            else:
                # Smart content-based column classifier for headerless cropped tables
                fields = {"weeks": "", "hours": "", "time_frame": "", "topics": "", "ilo": "", "clo": "", "tla": "", "required_reading": "", "assessment_activities": ""}
                unassigned: List[str] = []
                for c in cells:
                    if not c:
                        continue
                    if not fields["clo"] and re.fullmatch(r"(?:(?:CLO|CO)\s*\d+[\s,/;&]*)+", c, re.I):
                        fields["clo"] = c
                    elif not fields["time_frame"] and re.search(r"^(?:Weeks?|Wks?\.?)\s*\d+|^\d+(?:\.\d+)?\s*(?:hrs?|hours?)\b", c, re.I) and len(c) <= 32:
                        w, h, _ = _split_weeks_hours(c)
                        if w and not fields["weeks"] and not h:
                            fields["weeks"] = w
                        elif h and not fields["hours"] and not w:
                            fields["hours"] = h
                        else:
                            fields["time_frame"] = c
                    elif not fields["required_reading"] and re.search(r"\b(?:Ref\s*\d+|Handbook|Chapter\s*\d+|Ch\.\s*\d+)\b", c, re.I) and len(c) <= 75:
                        fields["required_reading"] = c
                    elif not fields["assessment_activities"] and re.search(r"\b(?:FA\d+|SA\d+|Quiz|Exam|Problem\s+Set|Lab\s+Report|Recitation|Rubric|N/A)\b", c, re.I) and len(c) <= 110:
                        fields["assessment_activities"] = c
                    elif not fields["tla"] and re.search(r"\b(?:Lecture|Flipped|Collaborative|Active\s+Learning|Discussion|Simulation|Laboratory|On-?site|Online\s+meeting)\b", c, re.I):
                        fields["tla"] = c
                    else:
                        unassigned.append(c)

                if len(unassigned) >= 2:
                    # Distinguish ILO (action verbs) vs Topics (often ALL CAPS or noun phrase)
                    u0, u1 = unassigned[0], unassigned[1]
                    if u0.isupper() and not u1.isupper():
                        fields["topics"], fields["ilo"] = u0, u1
                    else:
                        fields["ilo"], fields["topics"] = u0, u1
                elif len(unassigned) == 1:
                    fields["topics"] = unassigned[0]

                lp = _make_lp_row(**fields)
                if any(lp[k] for k in ("topics", "ilo", "assessment_activities")):
                    rows_out.append(lp)

    # 2. Line-by-line / pipe-delimited fallback if no table rows found
    if not rows_out:
        lines = [_normalize_ocr_domain_text(ln.strip()) for ln in str(raw_text or "").splitlines() if ln.strip()]
        for idx, ln in enumerate(lines, 1):
            if re.match(r"^(?:Part\s+(?:IV|IX)|(?:IV|IX)\.\s*|Course\s+Learning\s+Plan|ILO\s*\||Weeks?\s*\||Time\s*Frame\s*\|)", ln, re.I):
                continue
            parts = [p.strip() for p in re.split(r"\t+|\s*\|\s*", ln) if p.strip()]
            if len(parts) >= 3:
                # Detect if col 0 is Week/Hours vs ILO
                if re.match(r"^(?:Weeks?|Wks?\.?)\s*\d+", parts[0], re.I):
                    has_hrs = len(parts) >= 4 and bool(re.search(r"\d+\s*(?:hrs?|hours?)", parts[1], re.I))
                    if has_hrs:
                        rows_out.append(_make_lp_row(
                            weeks=parts[0],
                            hours=parts[1],
                            topics=parts[2],
                            ilo=parts[3] if len(parts) > 3 else "",
                            tla=parts[4] if len(parts) > 4 else "",
                            assessment_activities=parts[5] if len(parts) > 5 else "",
                        ))
                    else:
                        rows_out.append(_make_lp_row(
                            time_frame=parts[0],
                            topics=parts[1],
                            ilo=parts[2],
                            tla=parts[3] if len(parts) > 3 else "",
                            assessment_activities=parts[4] if len(parts) > 4 else "",
                        ))
                else:
                    rows_out.append(_make_lp_row(
                        ilo=parts[0],
                        clo=parts[1] if len(parts) > 3 else "",
                        time_frame=parts[2] if len(parts) > 3 else f"Week {idx}",
                        topics=parts[3] if len(parts) > 3 else parts[1],
                        tla=parts[4] if len(parts) > 4 else "Lecture / Discussion",
                        required_reading=parts[5] if len(parts) > 5 else "",
                        assessment_activities=parts[6] if len(parts) > 6 else "",
                    ))
            elif len(ln) > 8:
                w, h, _ = _split_weeks_hours(ln)
                rows_out.append(_make_lp_row(
                    weeks=w,
                    hours=h,
                    time_frame=(f"{w} ({h})" if w and h else (w or h or f"Week {idx}")),
                    ilo=f"Understand and apply {ln}",
                    topics=ln,
                    tla="Lecture / Guided Discussion",
                ))

    return {"learning_plan_table": rows_out}


def _parse_ocr_references_policies(raw_text: str, tables: List[List[List[str]]]) -> Dict[str, Any]:
    refs: List[Dict[str, str]] = []
    pols: List[Dict[str, str]] = []
    seen_ref = set()
    seen_pol = set()

    def _add_ref(code: str, ref_text: str):
        txt = re.sub(r"\s+", " ", ref_text.strip())
        if not txt or len(txt) < 6:
            return
        k = txt.lower()[:60]
        if k not in seen_ref:
            seen_ref.add(k)
            c = re.sub(r"\s+", "", code.strip()) if code else f"Ref{len(refs) + 1:02d}"
            refs.append({"code": c, "reference": txt})

    def _add_pol(num: str, title: str, desc: str):
        d = re.sub(r"\s+", " ", desc.strip())
        t = re.sub(r"\s+", " ", title.strip()) or "Classroom Policy"
        if not d and not t:
            return
        k = (t.lower()[:40], d.lower()[:50])
        if k not in seen_pol:
            seen_pol.add(k)
            n = str(num).strip() if num else str(len(pols) + 1)
            pols.append({
                "number": n,
                "no": n,
                "title": t[:90],
                "area": t[:90],
                "description": d or t,
                "details": d or t,
            })

    # 1. Tables
    for tbl in tables or []:
        for row in tbl:
            cells = [_normalize_ocr_domain_text(c) for c in _non_empty_cells(row)]
            if len(cells) < 2:
                continue
            c0, c1 = cells[0], cells[1]
            if re.match(r"^(?:Ref\s*\d+|\[\d+\])$", c0, re.I):
                _add_ref(c0, " ".join(cells[1:]))
            elif re.match(r"^\d{1,2}\.?$", c0) and len(cells) >= 3:
                _add_pol(c0.rstrip("."), cells[1], " ".join(cells[2:]))
            elif any(w in c0.lower() for w in ("policy", "attendance", "honesty", "integrity", "late", "makeup", "make-up", "grading", "conduct", "etiquette", "consultation", "deadline")):
                _add_pol(str(len(pols) + 1), c0, " ".join(cells[1:]))

    # 2. Text lines with section mode tracking (References vs Classroom Policies)
    mode = "auto"
    for ln in str(raw_text or "").splitlines():
        s = ln.strip()
        if not s:
            continue
        if re.match(r"^(?:(?:Part\s+)?X[\s.:\-–]+)?References?\b", s, re.I) and len(s) < 60:
            mode = "refs"
            continue
        if re.match(r"^(?:(?:Part\s+)?XI[\s.:\-–]+)?(?:Classroom|Course)\s+Policies?\b", s, re.I) and len(s) < 65:
            mode = "pols"
            continue

        parts = [p.strip() for p in re.split(r"\s*\|\s*|\t+", s) if p.strip()]
        if re.match(r"^(?:Ref\s*\d+|\[\d+\])", parts[0], re.I):
            if len(parts) >= 2:
                _add_ref(parts[0], " ".join(parts[1:]))
            else:
                sp = re.split(r"\s+", s, maxsplit=1)
                _add_ref(sp[0], sp[1] if len(sp) > 1 else s)
        elif mode == "pols" or any(w in s.lower() for w in ("policy", "attendance", "honesty", "integrity", "late submission", "make-up", "conduct", "plagiarism")) or re.match(r"^\d{1,2}[\.)]\s+", s):
            if len(parts) >= 3 and re.match(r"^\d{1,2}\.?$", parts[0]):
                _add_pol(parts[0].rstrip("."), parts[1], " ".join(parts[2:]))
            elif len(parts) >= 2:
                _add_pol(str(len(pols) + 1), parts[0], " ".join(parts[1:]))
            else:
                m_num = re.match(r"^(\d{1,2})[\.)]\s*(.+)$", s)
                num = m_num.group(1) if m_num else str(len(pols) + 1)
                clean = m_num.group(2) if m_num else s
                sp = re.split(r"\s*[:\-–]\s*", clean, maxsplit=1)
                _add_pol(num, sp[0], sp[1] if len(sp) > 1 else clean)
        else:
            _add_ref(f"Ref{len(refs) + 1:02d}", s)

    return {
        "references_table": refs,
        "policies_table": pols,
        "references": "\n".join(f"{r['code']}: {r['reference']}" for r in refs),
        "classroom_policies": "\n".join(f"{p['number']}. {p['title']}: {p['description']}" for p in pols),
    }


def _split_full_syllabus_sections(raw_text: str) -> Dict[str, str]:
    """Splits full-syllabus OCR text into coarse named blocks to prevent cross-section leakage."""
    blocks: Dict[str, List[str]] = {
        "course_info": [],
        "course_outcomes": [],
        "course_desc": [],
        "prereq_sdg": [],
        "assessment_activities": [],
        "rubrics": [],
        "grading_plan": [],
        "learning_plan": [],
        "references_policies": [],
    }
    cur = "course_info"
    heading_patterns = [
        ("learning_plan", re.compile(r"^(?:(?:Part\s+)?(?:IV|IX)[\s.:\-–]+)?(?:Course\s+)?Learning\s+Plan\b", re.I)),
        ("course_outcomes", re.compile(r"^(?:(?:Part\s+)?II[\s.:\-–]+)?Course\s+Learning\s+Outcomes?\b", re.I)),
        ("course_desc", re.compile(r"^(?:(?:Part\s+)?(?:III|V)[\s.:\-–]+)?(?:Course\s+Description|Student\s+Workload|Faculty\s+Information)\b", re.I)),
        ("prereq_sdg", re.compile(r"^(?:(?:Part\s+)?V[\s.:\-–]+)?(?:Pre-?requisites?\s*[/&]\s*Co-?requisites?|SDG\s+Alignments?|Sustainable\s+Development\s+Goals?)\b", re.I)),
        ("assessment_activities", re.compile(r"^(?:(?:Part\s+)?VI[\s.:\-–]+)?Assessment\s+Activities\b", re.I)),
        ("rubrics", re.compile(r"^(?:(?:Part\s+)?VII[\s.:\-–]+)?(?:Measurement\s+System|Assessment\s+Rubrics?|Rubrics?)\b", re.I)),
        ("grading_plan", re.compile(r"^(?:(?:Part\s+)?VIII[\s.:\-–]+)?(?:Grading\s+System|Grading\s+Plan|Passing\s+Grade\s+Conditions?)\b", re.I)),
        ("references_policies", re.compile(r"^(?:(?:Part\s+)?(?:X|XI)[\s.:\-–]+)?(?:References?|Classroom\s+Policies?|Course\s+Policies?)\b", re.I)),
    ]

    for ln in str(raw_text or "").splitlines():
        s = ln.strip()
        if not s:
            continue
        matched = False
        if len(s) < 95 and "|" not in s:
            for target_sec, pat in heading_patterns:
                if pat.search(s):
                    cur = target_sec
                    matched = True
                    break
        blocks[cur].append(s)
        if matched and cur == "course_desc":
            blocks["course_info"].append(s)

    return {k: "\n".join(v) for k, v in blocks.items()}


def parse_syllabus_ocr_section(
    section_key: str,
    raw_text: str,
    tables: Optional[List[List[List[str]]]] = None,
    *,
    program_code: str = "EE",
) -> Dict[str, Any]:
    """
    Deterministic layout-aware structured parser for ALL Step 1 Course Syllabus Creator sections
    (both per-section uploads/pastes AND full_syllabus extraction).
    """
    sec = (section_key or "learning_plan").strip().lower()
    tbls = tables or []

    if sec == "course_info":
        return _parse_ocr_course_info(raw_text, tbls)
    if sec == "course_desc":
        return _parse_ocr_course_desc(raw_text, tbls)
    if sec == "course_outcomes":
        return _parse_ocr_course_outcomes(raw_text, tbls, program_code=program_code)
    if sec == "prereq_sdg":
        return _parse_ocr_prereq_sdg(raw_text, tbls)
    if sec == "assessment_activities":
        return _parse_ocr_assessment_activities(raw_text, tbls)
    if sec == "rubrics":
        return _parse_ocr_rubrics(raw_text, tbls)
    if sec == "grading_plan":
        return _parse_ocr_grading_plan(raw_text, tbls)
    if sec == "learning_plan":
        return _parse_ocr_learning_plan(raw_text, tbls)
    if sec == "references_policies":
        return _parse_ocr_references_policies(raw_text, tbls)

    if sec == "full_syllabus":
        blocks = _split_full_syllabus_sections(raw_text)
        info = _parse_ocr_course_info(raw_text, tbls)
        desc = _parse_ocr_course_desc(blocks["course_desc"] or raw_text, tbls)
        basic_details = dict(info)
        for k, v in desc.items():
            if v and k not in ("course_description", "workload_description"):
                basic_details.setdefault(k, v)
        p_code = basic_details.get("program_code") or program_code or "EE"

        clos_res = _parse_ocr_course_outcomes(blocks["course_outcomes"] or raw_text, tbls, program_code=p_code)
        prereq_res = _parse_ocr_prereq_sdg(blocks["prereq_sdg"] or raw_text, tbls)
        acts_res = _parse_ocr_assessment_activities(blocks["assessment_activities"] or raw_text, tbls)
        rub_res = _parse_ocr_rubrics(blocks["rubrics"] or raw_text, tbls)
        grad_res = _parse_ocr_grading_plan(blocks["grading_plan"] or raw_text, tbls)
        lp_res = _parse_ocr_learning_plan(blocks["learning_plan"] or raw_text, tbls)
        ref_pol_res = _parse_ocr_references_policies(blocks["references_policies"] or raw_text, tbls)

        if prereq_res.get("prerequisites") and not basic_details.get("prerequisites"):
            basic_details["prerequisites"] = prereq_res["prerequisites"]
        if prereq_res.get("corequisites") and not basic_details.get("corequisites"):
            basic_details["corequisites"] = prereq_res["corequisites"]

        return {
            "basic_details": basic_details,
            "course_description": desc.get("course_description", ""),
            "workload_description": desc.get("workload_description", ""),
            "course_outcomes": clos_res.get("course_outcomes", []),
            "prereq_coreq_table": prereq_res.get("prereq_coreq_table", []),
            "sdg_table": prereq_res.get("sdg_table", []),
            "syllabus_assessment_activities": acts_res.get("syllabus_assessment_activities", []),
            "measurement_system": rub_res.get("measurement_system", ""),
            "rubrics": rub_res.get("rubrics", []),
            "grading_plan": grad_res,
            "learning_plan_table": lp_res.get("learning_plan_table", []),
            "references_table": ref_pol_res.get("references_table", []),
            "policies_table": ref_pol_res.get("policies_table", []),
        }

    return {"raw_text": str(raw_text or "").strip()}


def extract_syllabus_section_from_image_or_text(
    section_key: str = "learning_plan",
    *,
    image_bytes: Optional[bytes] = None,
    image_base64: str = "",
    mime_type: str = "image/png",
    raw_text: str = "",
    ocr_mode: str = "default",
    gemini_api_key: str = "",
    explicit_gemini_key: str = "",
    program_code: str = "EE",
) -> Tuple[Dict[str, Any], int]:
    """
    Unified Step 1 Syllabus OCR & Structured Extraction handler for `/api/syllabus/ocr-extract`.
    Supports:
      - All 9 per-section keys + `full_syllabus`
      - Default Built-In Zero-Config OCR Engine (multi-stage Pillow+NumPy preprocessing +
        layout-aware Tesseract TSV / WinRT bounding-box table extraction)
      - Optional Specialized Gemini Vision Model override (preserved cleanly)
      - Direct raw-text structured parsing fallback
    Returns (response_dict, http_status_code).
    """
    sec = str(section_key or "learning_plan").strip().lower()
    if sec not in SYLLABUS_OCR_SECTION_PROMPTS:
        return {"error": f"Unknown syllabus section '{sec}'."}, 400

    mode = str(ocr_mode or "default").strip().lower()
    raw_in = str(raw_text or "").strip()
    img_b64 = str(image_base64 or "").strip()
    m_type = str(mime_type or "image/png").strip()

    if "," in img_b64 and img_b64.startswith("data:"):
        hdr, img_b64 = img_b64.split(",", 1)
        if ":" in hdr and ";" in hdr:
            m_type = hdr.split(":", 1)[1].split(";", 1)[0]

    if image_bytes and not img_b64:
        img_b64 = base64.b64encode(image_bytes).decode("ascii")

    # 1. Raw text only (no image)
    if raw_in and not img_b64 and not image_bytes:
        parsed = parse_syllabus_ocr_section(sec, raw_in, [], program_code=program_code)
        return {
            "success": True,
            "engine": "structured_text_parser",
            "section_key": sec,
            "raw_text": raw_in,
            "data": parsed,
        }, 200

    if not img_b64 and not image_bytes and not raw_in:
        return {"error": "Please upload an image, paste a screenshot (Ctrl+V), or provide extracted text."}, 400

    # 2. Optional Specialized Vision Model override (Gemini Vision)
    g_key = str(gemini_api_key or "").strip()
    exp_key = str(explicit_gemini_key or "").strip()
    use_specialized_gemini = bool(g_key and (mode.startswith("gemini") or bool(exp_key)))
    if use_specialized_gemini:
        model_id = "gemini-2.5-pro" if "pro" in mode else "gemini-2.5-flash"
        prompt = (
            "You are performing strict OCR and structured extraction on an engineering course syllabus screenshot "
            "for the University of Southeastern Philippines (USeP FM-USeP-MID-01).\n"
            f"{SYLLABUS_OCR_SECTION_PROMPTS[sec]}\n"
            "Return ONLY valid JSON without markdown code fences or commentary."
        )
        try:
            resp_g = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent?key={g_key}",
                json={
                    "contents": [{
                        "parts": [
                            {"text": prompt},
                            {"inline_data": {"mime_type": m_type, "data": img_b64}},
                        ]
                    }]
                },
                timeout=45,
            )
            if not resp_g.ok:
                return {
                    "success": False,
                    "error": f"Specialized Vision model returned HTTP {resp_g.status_code}.",
                    "section_key": sec,
                }, 502

            raw_cand = (
                resp_g.json()
                .get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
                .strip()
            )
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_cand, flags=re.IGNORECASE).strip()
            try:
                parsed_json = json.loads(cleaned)
                if not isinstance(parsed_json, dict):
                    parsed_json = {"items": parsed_json}
                return {
                    "success": True,
                    "engine": "gemini_vision",
                    "model": model_id,
                    "section_key": sec,
                    "raw_text": raw_cand,
                    "data": parsed_json,
                }, 200
            except Exception:
                parsed = parse_syllabus_ocr_section(sec, cleaned, [], program_code=program_code)
                return {
                    "success": True,
                    "engine": "gemini_vision_text_fallback",
                    "model": model_id,
                    "section_key": sec,
                    "raw_text": cleaned,
                    "data": parsed,
                }, 200
        except Exception as exc:
            if mode.startswith("gemini"):
                return {
                    "success": False,
                    "error": f"Specialized Vision OCR failed: {exc}",
                    "section_key": sec,
                }, 502

    # 3. Default Built-In Out-of-the-Box Local OCR Engine
    try:
        raw_img_bytes = image_bytes if image_bytes else base64.b64decode(img_b64)
        ocr_res = run_built_in_ocr(raw_img_bytes, section_key=sec)
        ocr_text = ocr_res.get("raw_text") or ""
        ocr_tables = ocr_res.get("tables") or []
        eng_name = ocr_res.get("engine") or "built_in_default_ocr"
        diagnostics = ocr_res.get("diagnostics") or {}

        if ocr_text:
            parsed = parse_syllabus_ocr_section(sec, ocr_text, ocr_tables, program_code=program_code)
            return {
                "success": True,
                "engine": eng_name,
                "section_key": sec,
                "raw_text": ocr_text,
                "data": parsed,
                "diagnostics": diagnostics,
            }, 200

        return {
            "success": True,
            "engine": "built_in_default_ocr",
            "section_key": sec,
            "raw_text": "",
            "data": {},
            "diagnostics": diagnostics,
            "warning": "No readable text detected in this image. You can paste/type text directly in the Raw Text box or select a specialized Vision model under Advanced.",
        }, 200
    except Exception as exc:
        return {
            "success": False,
            "section_key": sec,
            "error": f"Built-in OCR could not process the uploaded image: {exc}",
        }, 400
