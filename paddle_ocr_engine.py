"""
Lazy, thread-safe PaddleOCR (+ optional PPStructure) wrapper for USeP OBE Studio.

Design goals:
  - Strictly lazy imports of `paddleocr` / `paddle` / `numpy` / `PIL` inside functions
    so Cloud Run startup probes and local non-Paddle environments never block or fail on import.
  - Deterministic pre-baked model loading from `PADDLEOCR_MODEL_DIR` (default
    `/app/models/paddleocr`) with `det`, `rec`, and `cls` subdirectories.
  - Thread-safe lazy singleton protected by `threading.Lock()`.
  - Clean conversion of PaddleOCR polygon line detections into word-level bounding boxes
    compatible with `syllabus_parser.reconstruct_layout_from_words()`.
  - Optional `PPStructure` HTML table extraction for table-heavy syllabus sections.
  - CLI `--download-models <target_dir>` for pre-baking model weights during `docker build`.
"""

import argparse
import html as _html
from html.parser import HTMLParser
import inspect
import io
import logging
import os
import re
import shutil
import sys
import threading
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULT_MODEL_DIR = "/app/models/paddleocr"

_TABLE_HEAVY_SECTIONS = frozenset({
    "full_syllabus",
    "learning_plan",
    "course_outcomes",
    "rubrics",
    "assessment_activities",
    "grading_plan",
    "prereq_sdg",
    "references_policies",
    "course_info",
})

_OCR_LOCK = threading.Lock()
_OCR_INSTANCE: Any = None
_OCR_INSTANCE_MODEL_DIR: Optional[str] = None

_PPSTRUCTURE_LOCK = threading.Lock()
_PPSTRUCTURE_INSTANCE: Any = None
_PPSTRUCTURE_INSTANCE_MODEL_DIR: Optional[str] = None


def get_paddleocr_model_dir() -> str:
    """Returns configured PaddleOCR model directory (`PADDLEOCR_MODEL_DIR` or default)."""
    raw = str(os.environ.get("PADDLEOCR_MODEL_DIR") or "").strip()
    return raw if raw else DEFAULT_MODEL_DIR


def reset_paddleocr_singletons() -> None:
    """Resets cached PaddleOCR / PPStructure singletons (primarily for unit tests)."""
    global _OCR_INSTANCE, _OCR_INSTANCE_MODEL_DIR
    global _PPSTRUCTURE_INSTANCE, _PPSTRUCTURE_INSTANCE_MODEL_DIR
    with _OCR_LOCK:
        _OCR_INSTANCE = None
        _OCR_INSTANCE_MODEL_DIR = None
    with _PPSTRUCTURE_LOCK:
        _PPSTRUCTURE_INSTANCE = None
        _PPSTRUCTURE_INSTANCE_MODEL_DIR = None


def _dir_has_model_files(path: str) -> bool:
    """Returns True if `path` exists and contains at least one non-empty non-hidden file."""
    if not path or not os.path.isdir(path):
        return False
    try:
        for root, _dirs, files in os.walk(path):
            for fname in files:
                if fname.startswith("."):
                    continue
                fpath = os.path.join(root, fname)
                try:
                    if os.path.getsize(fpath) > 0:
                        return True
                except OSError:
                    continue
    except OSError:
        return False
    return False


def _resolve_model_subdir(base_dir: str, kind: str) -> Optional[str]:
    """
    Finds a non-empty model directory for `kind` (`det`, `rec`, `cls`, `table`) inside `base_dir`.
    Supports both direct files inside `<base_dir>/<kind>/` and single-nested folders.
    """
    cand = os.path.join(base_dir, kind)
    if not _dir_has_model_files(cand):
        return None
    try:
        entries = [e for e in os.scandir(cand) if not e.name.startswith(".")]
    except OSError:
        return None
    direct_files = [e for e in entries if e.is_file() and e.stat().st_size > 0]
    if direct_files:
        return cand
    subdirs = [e.path for e in entries if e.is_dir() and _dir_has_model_files(e.path)]
    if len(subdirs) == 1:
        return subdirs[0]
    return cand


def _filter_kwargs_for_callable(fn: Any, kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """Filters constructor kwargs to those accepted by `fn` (preserves all if `**kwargs` exists)."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return kwargs
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            return kwargs
    allowed = set(sig.parameters.keys())
    return {k: v for k, v in kwargs.items() if k in allowed}


def is_paddleocr_available() -> bool:
    """
    Safely checks whether `paddleocr` (and its Paddle runtime) can be imported.
    Never raises when `paddlepaddle` / `paddleocr` is not installed.
    """
    try:
        from paddleocr import PaddleOCR  # type: ignore
        return PaddleOCR is not None
    except Exception:
        return False


def _get_paddleocr_instance() -> Any:
    """Returns the thread-safe lazy singleton `PaddleOCR` instance, or None if unavailable."""
    global _OCR_INSTANCE, _OCR_INSTANCE_MODEL_DIR
    model_dir = get_paddleocr_model_dir()
    with _OCR_LOCK:
        if _OCR_INSTANCE is not None and _OCR_INSTANCE_MODEL_DIR == model_dir:
            return _OCR_INSTANCE
        try:
            from paddleocr import PaddleOCR  # type: ignore
        except Exception as exc:
            logger.debug("PaddleOCR import unavailable: %s", exc)
            return None

        kwargs: Dict[str, Any] = {
            "use_angle_cls": True,
            "lang": "en",
            "use_gpu": False,
            "show_log": False,
        }
        for kind, arg_name in (
            ("det", "det_model_dir"),
            ("rec", "rec_model_dir"),
            ("cls", "cls_model_dir"),
        ):
            resolved = _resolve_model_subdir(model_dir, kind)
            if resolved:
                kwargs[arg_name] = resolved

        filtered = _filter_kwargs_for_callable(PaddleOCR, kwargs)
        try:
            instance = PaddleOCR(**filtered)
        except TypeError:
            # Retry with minimal kwargs if an unexpected paddleocr version rejects optional args
            minimal = {k: v for k, v in filtered.items() if k in ("use_angle_cls", "lang", "use_gpu")}
            instance = PaddleOCR(**minimal)

        _OCR_INSTANCE = instance
        _OCR_INSTANCE_MODEL_DIR = model_dir
        return _OCR_INSTANCE


def _get_ppstructure_instance() -> Any:
    """Returns the thread-safe lazy singleton `PPStructure` instance, or None if unavailable/disabled."""
    global _PPSTRUCTURE_INSTANCE, _PPSTRUCTURE_INSTANCE_MODEL_DIR
    flag = str(os.environ.get("PADDLEOCR_ENABLE_PPSTRUCTURE") or "").strip().lower()
    if flag in ("0", "false", "no", "off"):
        return None

    model_dir = get_paddleocr_model_dir()
    with _PPSTRUCTURE_LOCK:
        if _PPSTRUCTURE_INSTANCE is not None and _PPSTRUCTURE_INSTANCE_MODEL_DIR == model_dir:
            return _PPSTRUCTURE_INSTANCE
        try:
            from paddleocr import PPStructure  # type: ignore
        except Exception as exc:
            logger.debug("PPStructure import unavailable: %s", exc)
            return None

        kwargs: Dict[str, Any] = {
            "table": True,
            "ocr": True,
            "layout": False,
            "recovery": False,
            "lang": "en",
            "use_gpu": False,
            "show_log": False,
        }
        for kind, arg_name in (
            ("det", "det_model_dir"),
            ("rec", "rec_model_dir"),
            ("table", "table_model_dir"),
        ):
            resolved = _resolve_model_subdir(model_dir, kind)
            if resolved:
                kwargs[arg_name] = resolved

        filtered = _filter_kwargs_for_callable(PPStructure, kwargs)
        try:
            instance = PPStructure(**filtered)
        except Exception as exc:
            logger.debug("PPStructure initialization skipped: %s", exc)
            return None

        _PPSTRUCTURE_INSTANCE = instance
        _PPSTRUCTURE_INSTANCE_MODEL_DIR = model_dir
        return _PPSTRUCTURE_INSTANCE


def _coerce_to_rgb_ndarray(pil_img_or_bytes: Any) -> Tuple[Any, int, int]:
    """
    Normalizes `PIL.Image`, `np.ndarray`, or image `bytes` into a contiguous RGB uint8 ndarray.
    Returns `(rgb_ndarray, width, height)`.
    """
    import numpy as np
    from PIL import Image, ImageOps

    if isinstance(pil_img_or_bytes, (bytes, bytearray, memoryview)):
        img = Image.open(io.BytesIO(bytes(pil_img_or_bytes)))
        try:
            img = ImageOps.exif_transpose(img)
        except Exception:
            pass
    elif isinstance(pil_img_or_bytes, Image.Image):
        img = pil_img_or_bytes
    elif hasattr(pil_img_or_bytes, "shape") and hasattr(pil_img_or_bytes, "dtype"):
        arr = np.asarray(pil_img_or_bytes)
        if arr.ndim == 2:
            arr = np.stack([arr, arr, arr], axis=-1)
        elif arr.ndim == 3 and arr.shape[2] == 4:
            arr = arr[:, :, :3]
        elif arr.ndim == 3 and arr.shape[2] == 1:
            arr = np.repeat(arr, 3, axis=2)
        elif arr.ndim != 3 or arr.shape[2] < 3:
            raise ValueError(f"Unsupported ndarray shape for PaddleOCR: {arr.shape}")
        if arr.dtype != np.uint8:
            arr = np.clip(arr, 0, 255).astype(np.uint8)
        arr = np.ascontiguousarray(arr[:, :, :3])
        h, w = arr.shape[:2]
        return arr, int(w), int(h)
    else:
        raise ValueError("Unsupported image input for PaddleOCR.")

    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        img = bg
    elif img.mode != "RGB":
        img = img.convert("RGB")

    arr = np.ascontiguousarray(np.asarray(img, dtype=np.uint8))
    h, w = arr.shape[:2]
    return arr, int(w), int(h)


class _HtmlTableParser(HTMLParser):
    """Lightweight stdlib HTML `<table>` parser supporting `colspan` and `rowspan`."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: List[List[List[str]]] = []
        self._in_table = False
        self._in_row = False
        self._in_cell = False
        self._cell_chunks: List[str] = []
        self._cell_rowspan = 1
        self._cell_colspan = 1
        self._cur_grid: Dict[Tuple[int, int], str] = {}
        self._row_idx = -1
        self._col_idx = 0
        self._max_cols = 0

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t == "table":
            self._in_table = True
            self._cur_grid = {}
            self._row_idx = -1
            self._max_cols = 0
        elif self._in_table and t == "tr":
            self._in_row = True
            self._row_idx += 1
            self._col_idx = 0
        elif self._in_row and t in ("td", "th"):
            self._in_cell = True
            self._cell_chunks = []
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            self._cell_rowspan = self._parse_span(attr_map.get("rowspan"))
            self._cell_colspan = self._parse_span(attr_map.get("colspan"))
        elif self._in_cell and t in ("br", "p", "div", "li"):
            self._cell_chunks.append(" ")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell:
            self._in_cell = False
            while (self._row_idx, self._col_idx) in self._cur_grid:
                self._col_idx += 1
            raw_txt = "".join(self._cell_chunks)
            cell_txt = re.sub(r"\s+", " ", _html.unescape(raw_txt)).strip()
            for dr in range(self._cell_rowspan):
                for dc in range(self._cell_colspan):
                    pos = (self._row_idx + dr, self._col_idx + dc)
                    if pos not in self._cur_grid:
                        self._cur_grid[pos] = cell_txt if (dr == 0 and dc == 0) else ""
            self._col_idx += self._cell_colspan
            if self._col_idx > self._max_cols:
                self._max_cols = self._col_idx
        elif t == "tr" and self._in_row:
            self._in_row = False
        elif t == "table" and self._in_table:
            self._in_table = False
            self._finalize_table()

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cell_chunks.append(data)

    @staticmethod
    def _parse_span(val: Optional[str]) -> int:
        try:
            n = int(str(val or "1").strip())
            return max(1, min(n, 64))
        except Exception:
            return 1

    def _finalize_table(self) -> None:
        if self._row_idx < 0 or self._max_cols <= 0:
            return
        rows: List[List[str]] = []
        for r in range(self._row_idx + 1):
            row = [self._cur_grid.get((r, c), "") for c in range(self._max_cols)]
            if any(cell.strip() for cell in row):
                rows.append(row)
        if rows:
            self.tables.append(rows)


def _parse_ppstructure_html_table(html: str) -> List[List[str]]:
    """
    Parses a PPStructure HTML `<table>...</table>` string into normalized `List[List[str]]` rows.
    Handles `colspan`, `rowspan`, HTML entities, and empty rows safely.
    """
    if not html or not isinstance(html, str):
        return []
    parser = _HtmlTableParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception as exc:
        logger.debug("PPStructure HTML table parse error: %s", exc)
        return []
    if not parser.tables:
        return []
    if len(parser.tables) == 1:
        return parser.tables[0]
    merged: List[List[str]] = []
    for tbl in parser.tables:
        merged.extend(tbl)
    return merged


def _is_detection_item(item: Any) -> bool:
    """Checks if `item` looks like a single PaddleOCR `[polygon, (text, conf)]` detection."""
    if not isinstance(item, (list, tuple)) or len(item) != 2:
        return False
    box, text_conf = item[0], item[1]
    if not isinstance(box, (list, tuple)) or len(box) < 4:
        return False
    if not isinstance(text_conf, (list, tuple)) or len(text_conf) < 1:
        return False
    return isinstance(text_conf[0], str)


def _flatten_paddle_detections(raw_res: Any) -> List[Any]:
    """Normalizes PaddleOCR `ocr()` return structures into a flat list of `[poly, (text, conf)]`."""
    if not raw_res or not isinstance(raw_res, (list, tuple)):
        return []
    detections: List[Any] = []
    for entry in raw_res:
        if entry is None:
            continue
        if _is_detection_item(entry):
            detections.append(entry)
        elif isinstance(entry, (list, tuple)):
            for sub in entry:
                if _is_detection_item(sub):
                    detections.append(sub)
    return detections


def _poly_to_bbox(poly: Any) -> Optional[Tuple[int, int, int, int]]:
    """Converts a 4-point polygon or `[x1, y1, x2, y2]` box to `(left, top, width, height)`."""
    if not isinstance(poly, (list, tuple)) or not poly:
        return None
    if isinstance(poly[0], (int, float)) and len(poly) >= 4:
        x0, y0, x1, y1 = float(poly[0]), float(poly[1]), float(poly[2]), float(poly[3])
        left = int(round(min(x0, x1)))
        top = int(round(min(y0, y1)))
        width = max(1, int(round(abs(x1 - x0))))
        height = max(1, int(round(abs(y1 - y0))))
        return left, top, width, height

    xs: List[float] = []
    ys: List[float] = []
    for pt in poly:
        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
            xs.append(float(pt[0]))
            ys.append(float(pt[1]))
    if not xs or not ys:
        return None
    left = int(round(min(xs)))
    top = int(round(min(ys)))
    right = int(round(max(xs)))
    bottom = int(round(max(ys)))
    return left, top, max(1, right - left), max(1, bottom - top)


def _paddle_results_to_words(raw_res: Any) -> Tuple[List[Dict[str, Any]], int, float]:
    """
    Converts PaddleOCR line/polygon detections into word-box dicts
    (`text`, `left`, `top`, `width`, `height`, `conf` on 0-100 scale, `line_num`),
    proportionally splitting multi-word detections along the X axis so
    `syllabus_parser.reconstruct_layout_from_words()` preserves table column geometry.
    """
    detections = _flatten_paddle_detections(raw_res)
    words: List[Dict[str, Any]] = []
    confs: List[float] = []
    line_count = 0

    for det in detections:
        poly, text_conf = det[0], det[1]
        bbox = _poly_to_bbox(poly)
        if bbox is None:
            continue
        left, top, width, height = bbox
        raw_text = str(text_conf[0] if len(text_conf) >= 1 else "").strip()
        if not raw_text:
            continue

        raw_conf = text_conf[1] if len(text_conf) >= 2 else 0.90
        try:
            conf_f = float(raw_conf)
        except (TypeError, ValueError):
            conf_f = 0.90
        conf_pct = round(conf_f * 100.0, 2) if conf_f <= 1.0 else round(conf_f, 2)
        conf_pct = max(0.0, min(100.0, conf_pct))
        confs.append(conf_pct)

        line_count += 1
        total_chars = max(1, len(raw_text))
        for match in re.finditer(r"\S+", raw_text):
            tok = match.group(0)
            w_left = left + int(round((match.start() / float(total_chars)) * width))
            w_right = left + int(round((match.end() / float(total_chars)) * width))
            w_width = max(1, w_right - w_left)
            words.append({
                "text": tok,
                "left": w_left,
                "top": top,
                "width": w_width,
                "height": height,
                "conf": conf_pct,
                "line_num": line_count,
            })

    avg_conf = (sum(confs) / len(confs)) if confs else 0.0
    return words, line_count, avg_conf


def _extract_ppstructure_tables(img_arr: Any) -> List[List[List[str]]]:
    """Runs optional PPStructure table extraction and parses HTML tables safely."""
    pp_engine = _get_ppstructure_instance()
    if pp_engine is None:
        return []
    try:
        pp_res = pp_engine(img_arr)
    except Exception as exc:
        logger.debug("PPStructure table extraction failed: %s", exc)
        return []

    if not pp_res or not isinstance(pp_res, (list, tuple)):
        return []

    items_with_y: List[Tuple[float, List[List[str]]]] = []
    for item in pp_res:
        if not isinstance(item, dict):
            continue
        res_block = item.get("res")
        item_type = str(item.get("type") or "").strip().lower()
        if item_type and item_type != "table":
            continue
        html_str = ""
        if isinstance(res_block, dict):
            html_str = str(res_block.get("html") or "")
        elif isinstance(item.get("html"), str):
            html_str = item["html"]
        if not html_str:
            continue
        tbl = _parse_ppstructure_html_table(html_str)
        if tbl:
            bbox = item.get("bbox")
            y_pos = float(bbox[1]) if isinstance(bbox, (list, tuple)) and len(bbox) >= 2 else 0.0
            items_with_y.append((y_pos, tbl))

    items_with_y.sort(key=lambda pair: pair[0])
    return [tbl for _y, tbl in items_with_y]


def ocr_words_paddle(
    pil_img_or_bytes: Any,
    section_key: str = "learning_plan",
) -> Optional[Tuple[List[Dict[str, Any]], List[List[List[str]]], str, Dict[str, Any]]]:
    """
    Runs PaddleOCR (plus optional PPStructure table recognition on table-heavy sections).
    Accepts `PIL.Image`, `np.ndarray`, or raw image `bytes`.
    Returns `(words, pp_tables, "paddleocr", meta)` or `None` on unavailability/failure/empty output.
    """
    ocr_engine = _get_paddleocr_instance()
    if ocr_engine is None:
        return None

    try:
        img_arr, img_w, img_h = _coerce_to_rgb_ndarray(pil_img_or_bytes)
    except Exception as exc:
        logger.debug("PaddleOCR image coercion failed: %s", exc)
        return None

    try:
        try:
            raw_res = ocr_engine.ocr(img_arr, cls=True)
        except TypeError:
            raw_res = ocr_engine.ocr(img_arr)
    except Exception as exc:
        logger.warning("PaddleOCR inference failed cleanly (falling back): %s", exc)
        return None

    words, line_count, avg_conf = _paddle_results_to_words(raw_res)

    pp_tables: List[List[List[str]]] = []
    sec = str(section_key or "learning_plan").strip().lower()
    if sec in _TABLE_HEAVY_SECTIONS:
        pp_tables = _extract_ppstructure_tables(img_arr)

    if not words and not pp_tables:
        return None

    meta: Dict[str, Any] = {
        "engine": "paddleocr",
        "section_key": sec,
        "image_size": [img_w, img_h],
        "line_count": line_count,
        "word_count": len(words),
        "ppstructure_tables": len(pp_tables),
        "avg_conf": round(avg_conf, 2),
        "model_dir": get_paddleocr_model_dir(),
        "psm_used": "paddleocr_ppstructure" if pp_tables else "paddleocr",
    }
    return words, pp_tables, "paddleocr", meta


def _find_downloaded_model_dirs(ocr_instance: Any) -> Dict[str, str]:
    """Locates downloaded `det`, `rec`, `cls` directories from an initialized `PaddleOCR` instance or cache."""
    found: Dict[str, str] = {}

    # 1. Inspect direct attributes and nested `args` / sub-components on `ocr_instance`
    candidate_objs = [
        ocr_instance,
        getattr(ocr_instance, "args", None),
        getattr(ocr_instance, "text_detector", None),
        getattr(ocr_instance, "text_recognizer", None),
        getattr(ocr_instance, "text_classifier", None),
    ]
    for kind, attr_names in (
        ("det", ("det_model_dir",)),
        ("rec", ("rec_model_dir",)),
        ("cls", ("cls_model_dir",)),
    ):
        for obj in candidate_objs:
            if obj is None:
                continue
            for attr in attr_names:
                val = getattr(obj, attr, None)
                if isinstance(val, str) and _dir_has_model_files(val):
                    found[kind] = val
                    break
            if kind in found:
                break

    if len(found) == 3:
        return found

    # 2. Fallback scan of PaddleOCR cache directories (e.g. ~/.paddleocr/whl/{det,rec,cls}/...)
    search_roots: List[str] = []
    for cand_root in (
        os.path.expanduser("~/.paddleocr"),
        os.environ.get("PADDLE_HOME", ""),
        os.environ.get("PADDLEOCR_MODEL_DIR", ""),
    ):
        if cand_root and os.path.isdir(cand_root) and cand_root not in search_roots:
            search_roots.append(cand_root)

    for root in search_roots:
        for dirpath, _dirnames, filenames in os.walk(root):
            has_weights = any(
                f.endswith((".pdmodel", ".pdiparams", ".onnx", "inference.json"))
                for f in filenames
            )
            if not has_weights:
                continue
            parts = [p.lower() for p in dirpath.replace("\\", "/").split("/")]
            for kind in ("det", "rec", "cls"):
                if kind not in found and (kind in parts or any(f"_{kind}_" in p or p.endswith(f"_{kind}") for p in parts)):
                    found[kind] = dirpath

    return found


def _copy_model_dir(src: str, dst: str) -> None:
    """Copies model weights from `src` into `dst` cleanly (no-op if already same path)."""
    src_real = os.path.realpath(src)
    dst_real = os.path.realpath(dst)
    if src_real == dst_real:
        return
    if os.path.exists(dst):
        shutil.rmtree(dst)
    shutil.copytree(src, dst)


def download_models(target_dir: str) -> int:
    """
    Pre-downloads PaddleOCR `en` (`det`, `rec`, `cls`) weights and caches them into
    `<target_dir>/{det,rec,cls}` for deterministic offline Docker / Cloud Run execution.
    Returns 0 on success, non-zero if any required weights are missing.
    """
    target = os.path.abspath(str(target_dir or get_paddleocr_model_dir()).strip())
    os.makedirs(target, exist_ok=True)

    try:
        from paddleocr import PaddleOCR  # type: ignore
    except Exception as exc:
        print(f"ERROR: paddleocr is not installed or failed to import: {exc}", file=sys.stderr)
        return 1

    kwargs = _filter_kwargs_for_callable(
        PaddleOCR,
        {
            "use_angle_cls": True,
            "lang": "en",
            "use_gpu": False,
            "show_log": False,
        },
    )
    print(f"[paddle_ocr_engine] Downloading/initializing PaddleOCR models for target: {target}")
    ocr_instance = PaddleOCR(**kwargs)

    located = _find_downloaded_model_dirs(ocr_instance)
    missing: List[str] = []
    for kind in ("det", "rec", "cls"):
        src = located.get(kind)
        dst = os.path.join(target, kind)
        if src and _dir_has_model_files(src):
            _copy_model_dir(src, dst)
        if not _dir_has_model_files(dst):
            missing.append(kind)
        else:
            print(f"[paddle_ocr_engine] Verified {kind} weights in {dst}")

    if missing:
        print(
            f"ERROR: Missing or empty PaddleOCR model weights in {target} for: {', '.join(missing)}",
            file=sys.stderr,
        )
        return 1

    print(f"[paddle_ocr_engine] All PaddleOCR model weights (det, rec, cls) ready in {target}")
    return 0


def _main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="PaddleOCR model helper for USeP OBE Studio.")
    parser.add_argument(
        "--download-models",
        metavar="TARGET_DIR",
        help="Download and verify PaddleOCR det/rec/cls weights into TARGET_DIR.",
    )
    args = parser.parse_args(argv)
    if args.download_models:
        return download_models(args.download_models)
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(_main())
