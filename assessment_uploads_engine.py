"""
assessment_uploads_engine.py - Backend engine for Assessment Evidence Uploads.

Provides:
  1. Strict file validation (extension, size <= 15 MB, MIME + magic-byte checks,
     rejecting executables and disguised scripts).
  2. Dynamic declared assessment slot syncing from `course_doc["blueprint"]["categories"]`
     with CLO -> CDIO / IGA crosswalk resolution, Term & FA/SA grouping, and
     orphan/unlinked upload preservation.
  3. 3-tier private binary storage:
       - Tier 1: Private Firebase Storage / GCS bucket (no make_public())
       - Tier 2: Firestore chunked-blob fallback (`assessment_upload_blobs`)
       - Tier 3: Local disk fallback (`DATA_DIR/assessment_uploads/...`)
  4. Non-blocking background document context extraction (`.pdf`, `.docx`, `.xlsx`,
     `.pptx`, and optional image OCR) capped at 600 chars.
  5. `build_assessment_evidence_index` for downstream CLO, CDIO/IGA, CQI, and archive reporting.
"""

import io
import logging
import os
import re
import threading
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Dict, List, Optional, Set, Tuple

import cdio_iga_engine
import config
import db_persistence
import pgo_assessment

logger = logging.getLogger(__name__)

ALLOWED_EXTENSIONS: Set[str] = {"pdf", "docx", "xlsx", "pptx", "png", "jpg", "jpeg"}
MAX_UPLOAD_BYTES: int = 15 * 1024 * 1024
MAX_CONTEXT_CHARS: int = 600

_CANONICAL_MIME_BY_EXT: Dict[str, str] = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
}

_DANGEROUS_MIME_SUBSTRINGS: Tuple[str, ...] = (
    "application/x-msdownload",
    "application/x-dosexec",
    "application/x-executable",
    "application/x-sh",
    "application/x-csh",
    "application/x-python",
    "application/javascript",
    "text/javascript",
    "text/html",
    "application/xhtml",
    "image/svg+xml",
    "application/x-bat",
    "application/x-msi",
)

_DANGEROUS_MAGIC_PREFIXES: Tuple[bytes, ...] = (
    b"MZ",
    b"\x7fELF",
    b"\xca\xfe\xba\xbe",
    b"#!",
    b"<?php",
    b"<script",
    b"<html",
    b"<!doctype html",
    b"<svg",
)


def _safe_path_component(raw: Any, fallback: str = "_item") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(raw or "").strip())
    cleaned = cleaned.strip("._")
    return cleaned or fallback


def _sanitize_filename(filename: str) -> str:
    base = os.path.basename(str(filename or "").replace("\\", "/")).strip()
    base = base.replace("..", "_")
    cleaned = re.sub(r"[^A-Za-z0-9._ -]+", "_", base).strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    if not cleaned or cleaned.startswith("."):
        return f"upload{cleaned}" if cleaned.startswith(".") else "upload.bin"
    return cleaned[:160]


def _get_extension(filename: str) -> str:
    base = os.path.basename(str(filename or "").replace("\\", "/")).strip()
    if "." not in base:
        return ""
    return base.rsplit(".", 1)[1].lower()


def validate_upload_file(
    filename: str,
    raw_bytes: bytes,
    content_type: str = "",
) -> Dict[str, Any]:
    """
    Validates uploaded file extension, size, MIME type, and magic bytes.
    Rejects empty payloads, oversized files (>15 MB), executables, and disguised scripts.
    """
    if not filename or not str(filename).strip():
        raise ValueError("Filename is required.")

    ext = _get_extension(filename)
    if ext not in ALLOWED_EXTENSIONS:
        allowed_lbl = ", ".join(sorted(ALLOWED_EXTENSIONS))
        raise ValueError(f"Unsupported file extension '.{ext}'. Allowed: {allowed_lbl}.")

    data = bytes(raw_bytes or b"")
    if not data:
        raise ValueError("Uploaded file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError(
            f"File exceeds maximum allowed size of {MAX_UPLOAD_BYTES // (1024 * 1024)} MB."
        )

    ct_low = str(content_type or "").split(";")[0].strip().lower()
    if ct_low and any(bad in ct_low for bad in _DANGEROUS_MIME_SUBSTRINGS):
        raise ValueError(f"Rejected potentially unsafe MIME type '{ct_low}'.")

    head_stripped = data[:128].lstrip()
    head_low = head_stripped.lower()
    for bad_sig in _DANGEROUS_MAGIC_PREFIXES:
        if bad_sig.isascii():
            if head_low.startswith(bad_sig.lower()):
                raise ValueError("Rejected executable or script content.")
        elif data.startswith(bad_sig):
            raise ValueError("Rejected executable binary content.")

    # Verify magic bytes match declared extension
    if ext == "pdf":
        if not (head_stripped.startswith(b"%PDF-") or b"%PDF-" in data[:64]):
            raise ValueError("File content does not match PDF signature (%PDF-).")
    elif ext in ("docx", "xlsx", "pptx"):
        if not data.startswith(b"PK\x03\x04"):
            raise ValueError(f"File content does not match .{ext} Office Open XML signature.")
    elif ext == "png":
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("File content does not match PNG image header.")
    elif ext in ("jpg", "jpeg"):
        if not data.startswith(b"\xff\xd8\xff"):
            raise ValueError("File content does not match JPEG image header.")

    # Verify MIME type if explicitly provided (allowing generic octet-stream)
    if ct_low and ct_low != "application/octet-stream":
        mime_ok = True
        if ext == "pdf":
            mime_ok = "pdf" in ct_low
        elif ext == "docx":
            mime_ok = any(k in ct_low for k in ("wordprocessingml", "msword", "zip"))
        elif ext == "xlsx":
            mime_ok = any(k in ct_low for k in ("spreadsheetml", "ms-excel", "zip"))
        elif ext == "pptx":
            mime_ok = any(k in ct_low for k in ("presentationml", "ms-powerpoint", "zip"))
        elif ext == "png":
            mime_ok = ct_low == "image/png"
        elif ext in ("jpg", "jpeg"):
            mime_ok = ct_low in ("image/jpeg", "image/jpg", "image/pjpeg")
        if not mime_ok:
            raise ValueError(f"MIME type '{ct_low}' does not match extension '.{ext}'.")

    canonical_ct = _CANONICAL_MIME_BY_EXT.get(ext, "application/octet-stream")
    return {
        "safe_filename": _sanitize_filename(filename),
        "extension": ext,
        "content_type": canonical_ct,
        "file_size": len(data),
    }


def _normalize_clo_code(raw_val: Any) -> str:
    tok = str(raw_val or "").split(":")[0].strip().upper()
    tok = re.sub(r"\s+", "", tok)
    if not tok:
        return ""
    m = re.match(r"^C?LO(\d+)$", tok)
    if m:
        return f"CLO{m.group(1)}"
    m_co = re.match(r"^CO(\d+)$", tok)
    if m_co:
        return f"CLO{m_co.group(1)}"
    return tok


def _parse_item_clos(item: Dict[str, Any]) -> List[str]:
    clos: List[str] = []
    raw_co = str(item.get("co_id") or "").strip()
    if raw_co:
        for part in re.split(r"[,;/]+", raw_co):
            norm = _normalize_clo_code(part)
            if norm and norm not in clos:
                clos.append(norm)
    clo_pts = item.get("clo_points")
    if isinstance(clo_pts, dict):
        for k in clo_pts.keys():
            norm = _normalize_clo_code(k)
            if norm and norm not in clos:
                clos.append(norm)
    return clos


def _normalize_term_label(cat: Dict[str, Any]) -> str:
    raw_term = str(cat.get("term") or "").strip()
    cat_id = str(cat.get("category_id") or "").strip().upper()
    low = raw_term.lower()
    if cat.get("is_major_assessment") or cat.get("is_major") or "major" in low or cat_id.startswith("MAJ"):
        return "Major Assessment"
    if "final" in low or cat_id.startswith("FIN"):
        return "Finals"
    if "mid" in low or cat_id.startswith("MID"):
        return "Midterm"
    return raw_term or "Midterm"


def _normalize_assessment_type(cat: Dict[str, Any]) -> str:
    raw_t = str(cat.get("assessment_type") or "").strip().upper()
    code = str(cat.get("assessment_code") or "").strip().upper()
    if raw_t in ("FA", "FORMATIVE") or (not raw_t and code.startswith("FA")):
        return "FA"
    if raw_t in ("SA", "SUMMATIVE") or (not raw_t and code.startswith("SA")):
        return "SA"
    return raw_t or "SA"


def _resolve_course_clo_crosswalk(course_doc: Dict[str, Any]) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """Builds {CLO_CODE: {cdio_standards, igas}} and course-level fallback CDIO codes."""
    bp = course_doc.get("blueprint") if isinstance(course_doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    outcomes = bp.get("course_outcomes") or bp.get("clos") or []

    try:
        accdb_lookup = pgo_assessment._build_accdb_course_lookup()
    except Exception:
        accdb_lookup = {}

    clo_map: Dict[str, Dict[str, Any]] = {}
    for co in outcomes:
        if not isinstance(co, dict):
            continue
        cid = _normalize_clo_code(co.get("co_id") or co.get("code") or "")
        if not cid:
            continue
        try:
            resolved = cdio_iga_engine._resolve_clo_iga_and_cdio(course_doc, co, accdb_lookup)
        except Exception:
            resolved = {"igas": [], "cdio_standards": []}
        clo_map[cid] = {
            "cdio_standards": list(resolved.get("cdio_standards") or []),
            "igas": list(resolved.get("igas") or []),
        }

    # Course-level topic/description CDIO fallback
    fallback_cdio: List[str] = []
    try:
        raw_progs = meta.get("programs") or [meta.get("program_code") or course_doc.get("program_code") or "EE"]
        prog_bs = cdio_iga_engine.normalize_program_bs(
            raw_progs[0] if isinstance(raw_progs, list) and raw_progs else raw_progs
        )
        derived = cdio_iga_engine.derive_course_cdio_mappings(
            {
                "code": meta.get("course_code") or course_doc.get("course_code") or "",
                "title": meta.get("course_title") or course_doc.get("course_title") or "",
                "description": meta.get("course_description") or "",
                "topics": bp.get("learning_plan") or [],
                "pgo_pi": meta.get("pgo_pi") or "",
                "pgo_pi_mappings": meta.get("pgo_pi_mappings") or [],
            },
            program_code=prog_bs,
        )
        fallback_cdio = [d["code"] for d in derived if d.get("code")]
    except Exception:
        fallback_cdio = []

    return clo_map, fallback_cdio


def _sort_cdio_codes(codes: Set[str]) -> List[str]:
    order = {s["code"]: idx for idx, s in enumerate(cdio_iga_engine.CDIO_STANDARDS)}
    return sorted(codes, key=lambda c: (order.get(c, 999), c))


def _sort_iga_codes(codes: Set[str]) -> List[str]:
    order = {c: idx for idx, c in enumerate(cdio_iga_engine.IGA_CODES_ORDERED)}
    return sorted(codes, key=lambda c: (order.get(c, 999), c))


def build_declared_assessment_slots(
    course_doc: Dict[str, Any],
    uploads: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Dynamically builds declared assessment upload slots from `course_doc["blueprint"]["categories"]`
    (no hardcoded slots), resolves per-item CLO / CDIO / IGA alignments, matches uploads strictly
    to slots, groups by Term and assessment_type (FA/SA), and preserves unlinked uploads.
    """
    if not isinstance(course_doc, dict):
        course_doc = {}
    course_id = str(course_doc.get("id") or course_doc.get("course_id") or "").strip()
    bp = course_doc.get("blueprint") if isinstance(course_doc.get("blueprint"), dict) else {}
    categories = bp.get("categories") if isinstance(bp.get("categories"), list) else []

    if uploads is None:
        uploads_list = db_persistence.list_assessment_uploads_db(course_id) if course_id else []
    else:
        uploads_list = list(uploads)

    clo_map, course_fallback_cdio = _resolve_course_clo_crosswalk(course_doc)

    slots: List[Dict[str, Any]] = []
    for c_idx, cat in enumerate(categories, start=1):
        if not isinstance(cat, dict):
            continue
        cat_id = str(cat.get("category_id") or f"CAT_{c_idx}").strip()
        cat_name = str(cat.get("name") or cat.get("assessment_code") or cat_id).strip()
        term = _normalize_term_label(cat)
        a_type = _normalize_assessment_type(cat)
        a_code = str(cat.get("assessment_code") or a_type).strip()
        lec_lab = str(cat.get("lec_lab") or "Lecture").strip()
        items = cat.get("items") if isinstance(cat.get("items"), list) else []

        for i_idx, it in enumerate(items, start=1):
            if not isinstance(it, dict):
                continue
            item_id = str(it.get("item_id") or f"ITEM_{i_idx}").strip()
            item_title = str(it.get("name") or it.get("title") or item_id).strip()
            assessment_key = f"{cat_id}::{item_id}"

            aligned_clos = _parse_item_clos(it)
            cdio_set: Set[str] = set()
            iga_set: Set[str] = set()
            for clo_c in aligned_clos:
                entry = clo_map.get(clo_c)
                if entry:
                    cdio_set.update(entry.get("cdio_standards") or [])
                    iga_set.update(entry.get("igas") or [])

            # Also check explicit CDIO tags on the item title / category name
            try:
                explicit_item_cdio = cdio_iga_engine._extract_explicit_cdio_from_text(
                    f"{item_title} {cat_name}"
                )
                cdio_set.update(explicit_item_cdio.keys())
            except Exception:
                pass

            if not cdio_set and course_fallback_cdio:
                cdio_set.update(course_fallback_cdio)

            slots.append({
                "assessment_key": assessment_key,
                "category_id": cat_id,
                "category_name": cat_name,
                "item_id": item_id,
                "title": item_title,
                "name": item_title,
                "assessment_code": a_code,
                "assessment_type": a_type,
                "term": term,
                "lec_lab": lec_lab,
                "max_score": it.get("max_score"),
                "weight_pct": it.get("weight_pct"),
                "date": str(it.get("date") or "").strip(),
                "aligned_clos": aligned_clos,
                "aligned_cdio": _sort_cdio_codes(cdio_set),
                "aligned_iga": _sort_iga_codes(iga_set),
                "status": "Pending Upload",
                "files": [],
                "file_count": 0,
            })

    # Strict 1-to-1 upload-to-slot matching:
    # 1. Exact assessment_key
    # 2. Fallback (category_id, item_id)
    # 3. Fallback item_id (disambiguated by term / assessment_code if duplicated across terms)
    slot_by_key: Dict[str, Dict[str, Any]] = {s["assessment_key"]: s for s in slots}
    slot_by_cat_item: Dict[Tuple[str, str], Dict[str, Any]] = {
        (s["category_id"].lower(), s["item_id"].lower()): s for s in slots
    }
    slots_by_item: Dict[str, List[Dict[str, Any]]] = {}
    for s in slots:
        slots_by_item.setdefault(s["item_id"].lower(), []).append(s)

    unlinked_uploads: List[Dict[str, Any]] = []
    for up in uploads_list:
        if not isinstance(up, dict):
            continue
        u_key = str(up.get("assessment_key") or "").strip()
        u_cat = str(up.get("category_id") or "").strip().lower()
        u_item = str(up.get("item_id") or "").strip().lower()
        u_term = str(up.get("term") or "").strip().lower()
        u_code = str(up.get("assessment_code") or "").strip().lower()

        target_slot: Optional[Dict[str, Any]] = None
        if u_key and u_key in slot_by_key:
            target_slot = slot_by_key[u_key]
        elif (u_cat or u_item) and (u_cat, u_item) in slot_by_cat_item:
            target_slot = slot_by_cat_item[(u_cat, u_item)]
        elif u_item and u_item in slots_by_item:
            candidates = slots_by_item[u_item]
            if len(candidates) == 1:
                target_slot = candidates[0]
            else:
                if u_term:
                    term_matches = [c for c in candidates if c["term"].lower() == u_term]
                    if len(term_matches) == 1:
                        target_slot = term_matches[0]
                if target_slot is None and u_code:
                    code_matches = [c for c in candidates if c["assessment_code"].lower() == u_code]
                    if len(code_matches) == 1:
                        target_slot = code_matches[0]

        if target_slot is not None:
            target_slot["files"].append(up)
        else:
            unlinked_uploads.append(up)

    # Finalize per-slot counts, sort files newest first, and group by Term + FA/SA
    uploaded_slots = 0
    for s in slots:
        s["files"].sort(
            key=lambda f: (str(f.get("uploaded_at") or ""), str(f.get("upload_id") or "")),
            reverse=True,
        )
        s["file_count"] = len(s["files"])
        if s["file_count"] > 0:
            s["status"] = "Uploaded"
            uploaded_slots += 1
        else:
            s["status"] = "Pending Upload"

    total_slots = len(slots)
    pending_slots = max(0, total_slots - uploaded_slots)
    completion_pct = round((uploaded_slots / total_slots) * 100.0, 1) if total_slots > 0 else 0.0
    total_files = sum(s["file_count"] for s in slots) + len(unlinked_uploads)

    # Group slots by Term (Midterm, Finals, Major Assessment, ...) and assessment_type (FA vs SA)
    term_order = ["Midterm", "Finals", "Major Assessment"]
    terms_seen: List[str] = []
    for t in term_order:
        if any(s["term"] == t for s in slots):
            terms_seen.append(t)
    for s in slots:
        if s["term"] not in terms_seen:
            terms_seen.append(s["term"])

    groups: List[Dict[str, Any]] = []
    for t_name in terms_seen:
        t_slots = [s for s in slots if s["term"] == t_name]
        fa_slots = [s for s in t_slots if s["assessment_type"] == "FA"]
        sa_slots = [s for s in t_slots if s["assessment_type"] != "FA"]
        t_uploaded = sum(1 for s in t_slots if s["file_count"] > 0)
        groups.append({
            "term": t_name,
            "total_slots": len(t_slots),
            "uploaded_slots": t_uploaded,
            "pending_slots": len(t_slots) - t_uploaded,
            "total_files": sum(s["file_count"] for s in t_slots),
            "by_type": {
                "FA": fa_slots,
                "SA": sa_slots,
            },
            "fa_slots": fa_slots,
            "sa_slots": sa_slots,
        })

    unlinked_uploads.sort(
        key=lambda f: (str(f.get("uploaded_at") or ""), str(f.get("upload_id") or "")),
        reverse=True,
    )

    stats = {
        "total_slots": total_slots,
        "uploaded_slots": uploaded_slots,
        "pending_slots": pending_slots,
        "completion_pct": completion_pct,
        "total_files": total_files,
        "unlinked_files": len(unlinked_uploads),
    }
    return {
        "course_id": course_id,
        "slots": slots,
        "groups": groups,
        "unlinked_uploads": unlinked_uploads,
        "stats": stats,
    }


def build_assessment_evidence_index(
    course_doc: Dict[str, Any],
    uploads: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Builds a normalized evidence index keyed by CLO, CDIO standard, IGA domain,
    and assessment_key for downstream CLO, CDIO/IGA, CQI, and archive engines.
    Always safe when 0 uploads exist.
    """
    declared = build_declared_assessment_slots(course_doc, uploads=uploads)
    course_id = declared.get("course_id") or ""
    slots = declared["slots"]
    stats = declared["stats"]

    bp = course_doc.get("blueprint") if isinstance(course_doc, dict) and isinstance(course_doc.get("blueprint"), dict) else {}
    outcomes = bp.get("course_outcomes") or bp.get("clos") or []

    def _new_bucket() -> Dict[str, Any]:
        return {
            "total_slots": 0,
            "uploaded_slots": 0,
            "pending_slots": 0,
            "file_count": 0,
            "coverage_pct": 0.0,
            "files": [],
            "uploaded_items": [],
            "missing_items": [],
            "context_snippets": [],
        }

    by_clo: Dict[str, Dict[str, Any]] = {}
    for co in outcomes:
        if isinstance(co, dict):
            cid = _normalize_clo_code(co.get("co_id") or co.get("code") or "")
            if cid:
                by_clo.setdefault(cid, _new_bucket())

    by_cdio: Dict[str, Dict[str, Any]] = {}
    by_iga: Dict[str, Dict[str, Any]] = {}
    by_assessment_key: Dict[str, Dict[str, Any]] = {}
    uploaded_items: List[Dict[str, Any]] = []
    missing_items: List[Dict[str, Any]] = []

    for s in slots:
        akey = s["assessment_key"]
        snippets = [
            str(f.get("extracted_context") or "").strip()
            for f in s["files"]
            if str(f.get("extracted_context") or "").strip()
        ]
        file_summaries = []
        for f in s["files"]:
            uid = str(f.get("upload_id") or "").strip()
            ctx_snip = str(f.get("extracted_context") or "").strip()
            dl_url = f"/api/courses/{course_id}/assessment-uploads/{uid}/file" if (course_id and uid) else ""
            file_summaries.append({
                "upload_id": uid,
                "assessment_key": akey,
                "item_id": s["item_id"],
                "assessment_code": s["assessment_code"],
                "assessment_type": s["assessment_type"],
                "term": s["term"],
                "title": s["title"],
                "filename": f.get("filename") or "",
                "aligned_clos": list(s["aligned_clos"]),
                "aligned_cdio": list(s["aligned_cdio"]),
                "aligned_iga": list(s["aligned_iga"]),
                "uploaded_at_display": f.get("uploaded_at_display") or "",
                "context_status": f.get("context_status") or "",
                "extracted_context": ctx_snip,
                "context_snippet": ctx_snip,
                "download_url": dl_url,
            })
        by_assessment_key[akey] = {
            "assessment_key": akey,
            "category_id": s["category_id"],
            "item_id": s["item_id"],
            "title": s["title"],
            "assessment_code": s["assessment_code"],
            "assessment_type": s["assessment_type"],
            "term": s["term"],
            "status": s["status"],
            "file_count": s["file_count"],
            "aligned_clos": s["aligned_clos"],
            "aligned_cdio": s["aligned_cdio"],
            "aligned_iga": s["aligned_iga"],
            "files": file_summaries,
        }

        summary_item = {
            "assessment_key": akey,
            "item_id": s["item_id"],
            "title": s["title"],
            "assessment_code": s["assessment_code"],
            "assessment_type": s["assessment_type"],
            "term": s["term"],
            "aligned_clos": s["aligned_clos"],
            "aligned_cdio": s["aligned_cdio"],
            "aligned_iga": s["aligned_iga"],
            "file_count": s["file_count"],
            "filenames": [f.get("filename") or "" for f in s["files"]],
            "context_snippets": snippets,
            "context_snippet": snippets[0] if snippets else "",
            "files": file_summaries,
        }

        is_uploaded = s["file_count"] > 0
        if is_uploaded:
            uploaded_items.append(summary_item)
        else:
            missing_items.append(summary_item)

        for bucket_map, keys in (
            (by_clo, s["aligned_clos"]),
            (by_cdio, s["aligned_cdio"]),
            (by_iga, s["aligned_iga"]),
        ):
            for k in keys:
                b = bucket_map.setdefault(k, _new_bucket())
                b["total_slots"] += 1
                b["file_count"] += s["file_count"]
                if is_uploaded:
                    b["uploaded_slots"] += 1
                    b["uploaded_items"].append(summary_item)
                    b["files"].extend(file_summaries)
                    for sn in snippets:
                        if sn not in b["context_snippets"]:
                            b["context_snippets"].append(sn)
                else:
                    b["pending_slots"] += 1
                    b["missing_items"].append(summary_item)

    for bucket_map in (by_clo, by_cdio, by_iga):
        for b in bucket_map.values():
            tot = b["total_slots"]
            b["coverage_pct"] = round((b["uploaded_slots"] / tot) * 100.0, 1) if tot > 0 else 0.0

    return {
        "by_clo": by_clo,
        "by_cdio": by_cdio,
        "by_iga": by_iga,
        "by_assessment_key": by_assessment_key,
        "uploaded_items": uploaded_items,
        "missing_items": missing_items,
        "stats": stats,
    }


# ==============================================================================
# 3-TIER PRIVATE BINARY STORAGE (GCS/Firebase Storage -> Firestore Blob -> Disk)
# ==============================================================================

def _is_mock_firestore_active() -> bool:
    try:
        import firebase_persistence
        client = getattr(firebase_persistence, "_FS_CLIENT", None)
        if client is None:
            return False
        mod = type(client).__module__ or ""
        return not mod.startswith("google.cloud.firestore")
    except Exception:
        return False


def _get_firebase_storage_bucket():
    import firebase_admin
    from firebase_admin import storage as fb_storage

    proj = getattr(config, "FIREBASE_PROJECT_ID", "") or "faculty-student-studio-usep"
    bucket_name = getattr(config, "FIREBASE_STORAGE_BUCKET", "") or f"{proj}.firebasestorage.app"
    if not firebase_admin._apps:
        firebase_admin.initialize_app(options={
            "projectId": proj,
            "storageBucket": bucket_name,
        })
    return fb_storage.bucket(bucket_name)


_DEFAULT_CONFIG_DATA_DIR = getattr(config, "DATA_DIR", "")
_DEFAULT_DB_DATA_DIR = getattr(db_persistence, "DATA_DIR", "")


def _local_storage_root() -> str:
    cfg_dir = getattr(config, "DATA_DIR", None)
    db_dir = getattr(db_persistence, "DATA_DIR", None)
    if cfg_dir and cfg_dir != _DEFAULT_CONFIG_DATA_DIR:
        data_dir = cfg_dir
    elif db_dir and db_dir != _DEFAULT_DB_DATA_DIR:
        data_dir = db_dir
    else:
        data_dir = cfg_dir or db_dir or "data"
    return os.path.join(data_dir, "assessment_uploads")


def _resolve_safe_local_path(storage_path: str) -> Optional[str]:
    raw_path = str(storage_path or "").strip()
    if not raw_path:
        return None
    root_real = os.path.realpath(_local_storage_root())
    candidate = raw_path if os.path.isabs(raw_path) else os.path.join(root_real, raw_path)
    cand_real = os.path.realpath(candidate)
    try:
        if os.path.commonpath([root_real, cand_real]) != root_real:
            logger.warning("Blocked path traversal attempt outside assessment_uploads root: %s", raw_path)
            return None
    except ValueError:
        return None
    if cand_real == root_real:
        return None
    return cand_real


def store_upload_binary(
    course_id: str,
    assessment_key: str,
    upload_id: str,
    filename: str,
    raw_bytes: bytes,
    content_type: str = "application/octet-stream",
) -> Dict[str, str]:
    """
    Stores binary bytes in private storage using 3-tier resolution:
      1. Private Firebase Storage / GCS bucket (NEVER calls make_public())
      2. Firestore chunked-blob fallback (`assessment_upload_blobs`)
      3. Local disk (`DATA_DIR/assessment_uploads/<safe_course_id>/<upload_id>_<safe_filename>`)
    """
    safe_cid = _safe_path_component(course_id, fallback="course")
    safe_key = _safe_path_component(assessment_key, fallback="item")
    safe_uid = _safe_path_component(upload_id, fallback="up")
    safe_fn = _sanitize_filename(filename)
    payload = bytes(raw_bytes or b"")

    if db_persistence._use_firebase():
        if not _is_mock_firestore_active():
            try:
                bucket = _get_firebase_storage_bucket()
                blob_path = f"assessment_uploads/{safe_cid}/{safe_key}/{safe_uid}_{safe_fn}"
                blob = bucket.blob(blob_path)
                blob.upload_from_string(
                    payload,
                    content_type=content_type or "application/octet-stream",
                )
                return {
                    "storage_backend": "firebase_storage",
                    "storage_path": blob_path,
                }
            except Exception as exc:
                logger.warning(
                    "Private Firebase Storage upload failed for %s (%s); falling back to firestore_blob.",
                    upload_id,
                    exc,
                )

        db_persistence.save_assessment_upload_blob_db(safe_uid, payload)
        return {
            "storage_backend": "firestore_blob",
            "storage_path": f"firestore_blob://{safe_uid}",
        }

    # Tier 3: Local disk
    target_dir = os.path.join(_local_storage_root(), safe_cid)
    os.makedirs(target_dir, exist_ok=True)
    target_path = os.path.join(target_dir, f"{safe_uid}_{safe_fn}")
    safe_resolved = _resolve_safe_local_path(target_path)
    if not safe_resolved:
        raise ValueError("Unsafe local storage path for upload.")
    with open(safe_resolved, "wb") as fh:
        fh.write(payload)
    return {
        "storage_backend": "local_disk",
        "storage_path": safe_resolved,
    }


def read_upload_binary(record: Dict[str, Any]) -> Optional[bytes]:
    """Reads binary bytes for an upload record across all 3 storage backends safely."""
    if not isinstance(record, dict):
        return None
    backend = str(record.get("storage_backend") or "").strip().lower()
    storage_path = str(record.get("storage_path") or "").strip()
    upload_id = str(record.get("upload_id") or "").strip()

    if backend in ("firebase_storage", "gcs"):
        if not storage_path:
            return None
        try:
            bucket = _get_firebase_storage_bucket()
            blob = bucket.blob(storage_path)
            return blob.download_as_bytes()
        except Exception as exc:
            logger.warning("Firebase Storage download failed for %s: %s", upload_id, exc)
            return None

    if backend == "firestore_blob":
        if not upload_id:
            return None
        return db_persistence.load_assessment_upload_blob_db(upload_id)

    if backend == "local_disk":
        safe_path = _resolve_safe_local_path(storage_path)
        if not safe_path or not os.path.isfile(safe_path):
            return None
        with open(safe_path, "rb") as fh:
            return fh.read()

    return None


def delete_upload_binary(record: Dict[str, Any]) -> bool:
    """Deletes binary bytes for an upload record across all 3 storage backends safely."""
    if not isinstance(record, dict):
        return False
    backend = str(record.get("storage_backend") or "").strip().lower()
    storage_path = str(record.get("storage_path") or "").strip()
    upload_id = str(record.get("upload_id") or "").strip()

    if backend in ("firebase_storage", "gcs"):
        if not storage_path:
            return False
        try:
            bucket = _get_firebase_storage_bucket()
            blob = bucket.blob(storage_path)
            blob.delete()
            return True
        except Exception as exc:
            logger.warning("Firebase Storage delete failed for %s: %s", upload_id, exc)
            return False

    if backend == "firestore_blob":
        if not upload_id:
            return False
        return bool(db_persistence.delete_assessment_upload_blob_db(upload_id))

    if backend == "local_disk":
        safe_path = _resolve_safe_local_path(storage_path)
        if not safe_path or not os.path.isfile(safe_path):
            return False
        try:
            os.remove(safe_path)
            return True
        except OSError as exc:
            logger.warning("Local disk delete failed for %s: %s", upload_id, exc)
            return False

    return False


# ==============================================================================
# NON-BLOCKING DOCUMENT CONTEXT EXTRACTION (MAX 600 CHARS)
# ==============================================================================

def _clean_extracted_snippet(text: str, max_chars: int = MAX_CONTEXT_CHARS) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]+", " ", str(text))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return ""
    if len(cleaned) <= max_chars:
        return cleaned
    cut = cleaned[: max(1, max_chars - 3)].rstrip()
    return f"{cut}..."


def extract_assessment_context(
    raw_bytes: bytes,
    filename: str,
    content_type: str = "",
    max_chars: int = MAX_CONTEXT_CHARS,
) -> Dict[str, str]:
    """
    Extracts a concise (<= 600 chars) clean topic/question/rubric snippet from
    `.pdf`, `.docx`, `.xlsx`, `.pptx`, or image files without failing on malformed inputs.
    Returns `{"extracted_context": str, "context_status": "extracted" | "empty" | "skipped"}`.
    """
    ext = _get_extension(filename)
    data = bytes(raw_bytes or b"")
    if not data:
        return {"extracted_context": "", "context_status": "empty"}

    raw_text = ""
    status = "empty"

    try:
        if ext == "pdf":
            import pypdf
            reader = pypdf.PdfReader(io.BytesIO(data))
            parts: List[str] = []
            for page in reader.pages[:3]:
                txt = page.extract_text() or ""
                if txt.strip():
                    parts.append(txt)
                if sum(len(p) for p in parts) >= max_chars * 2:
                    break
            raw_text = "\n".join(parts)

        elif ext == "docx":
            import docx
            doc = docx.Document(io.BytesIO(data))
            parts = [p.text for p in doc.paragraphs if p.text and p.text.strip()]
            if sum(len(p) for p in parts) < max_chars:
                for tbl in doc.tables[:3]:
                    for row in tbl.rows[:10]:
                        cells = [c.text.strip() for c in row.cells if c.text and c.text.strip()]
                        if cells:
                            parts.append(" | ".join(cells))
            raw_text = "\n".join(parts)

        elif ext == "xlsx":
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            try:
                parts = []
                for sname in wb.sheetnames[:2]:
                    ws = wb[sname]
                    for row in ws.iter_rows(max_row=30, max_col=12, values_only=True):
                        vals = [str(v).strip() for v in row if v is not None and str(v).strip()]
                        if vals:
                            parts.append(" | ".join(vals))
                        if sum(len(p) for p in parts) >= max_chars * 2:
                            break
                raw_text = "\n".join(parts)
            finally:
                wb.close()

        elif ext == "pptx":
            with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
                slide_names = [
                    n for n in zf.namelist()
                    if re.match(r"^ppt/slides/slide\d+\.xml$", n)
                ]
                slide_names.sort(
                    key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1))
                )
                parts = []
                for sname in slide_names[:5]:
                    xml_bytes = zf.read(sname)
                    root = ET.fromstring(xml_bytes)
                    slide_texts = [
                        elem.text.strip()
                        for elem in root.iter()
                        if elem.tag.endswith("}t") and elem.text and elem.text.strip()
                    ]
                    if slide_texts:
                        parts.append(" ".join(slide_texts))
                raw_text = "\n".join(parts)

        elif ext in ("png", "jpg", "jpeg"):
            ocr_ran = False
            try:
                import paddle_ocr_engine
                if paddle_ocr_engine.is_paddleocr_available():
                    ocr_ran = True
                    words, _, _ = paddle_ocr_engine.ocr_words_paddle(data)
                    raw_text = " ".join(
                        str(w.get("text") or "").strip()
                        for w in (words or [])
                        if str(w.get("text") or "").strip()
                    )
            except Exception:
                pass

            if not raw_text:
                try:
                    import pytesseract
                    from PIL import Image
                    ocr_ran = True
                    img = Image.open(io.BytesIO(data))
                    raw_text = pytesseract.image_to_string(img) or ""
                except Exception:
                    pass

            if not ocr_ran and not raw_text:
                return {"extracted_context": "", "context_status": "skipped"}

        else:
            return {"extracted_context": "", "context_status": "skipped"}

    except Exception as exc:
        logger.debug("Context extraction fallback for '%s': %s", filename, exc)
        return {"extracted_context": "", "context_status": "empty"}

    snippet = _clean_extracted_snippet(raw_text, max_chars=max_chars)
    status = "extracted" if snippet else "empty"
    return {"extracted_context": snippet, "context_status": status}


def schedule_context_extraction_async(
    upload_id: str,
    raw_bytes: bytes,
    filename: str,
    content_type: str = "",
    run_sync: bool = False,
) -> Optional[Dict[str, Any]]:
    """
    Runs context extraction in a non-blocking daemon thread (or synchronously when `run_sync=True`)
    and updates the upload's `extracted_context` and `context_status` in persistence.
    """
    uid = str(upload_id or "").strip()
    if not uid:
        return None
    payload = bytes(raw_bytes or b"")

    def _worker() -> Optional[Dict[str, Any]]:
        try:
            res = extract_assessment_context(payload, filename, content_type=content_type)
            rec = db_persistence.get_assessment_upload_db(uid)
            if not rec:
                return res
            rec["extracted_context"] = res.get("extracted_context") or ""
            rec["context_status"] = res.get("context_status") or "empty"
            return db_persistence.save_assessment_upload_db(rec)
        except Exception as exc:
            logger.debug("Async context extraction failed for %s: %s", uid, exc)
            return None

    if run_sync:
        return _worker()

    t = threading.Thread(target=_worker, name=f"assess-ctx-{uid[:12]}", daemon=True)
    t.start()
    return None


def build_assessment_uploads_payload(
    course_doc: Dict[str, Any],
    uploads: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Convenience helper returning both declared slot summary and evidence_index."""
    declared = build_declared_assessment_slots(course_doc, uploads=uploads)
    # Re-use already-resolved slots/uploads for evidence_index without re-querying DB
    all_uploads = uploads
    if all_uploads is None:
        all_uploads = []
        for s in declared["slots"]:
            all_uploads.extend(s["files"])
        all_uploads.extend(declared["unlinked_uploads"])
    ev_index = build_assessment_evidence_index(course_doc, uploads=all_uploads)
    return {
        **declared,
        "evidence_index": ev_index,
    }
