"""
CDIO Syllabus 3.0 & USeP IGA Quantification, Crosswalk, Export, and RBAC Dashboard Engine.

Implements:
  1. Full CDIO Syllabus 3.0 taxonomy (Sections 1-4, Standards 1.1-4.8) and USeP 5-IGA framework (IGA1-IGA5).
  2. Deterministic resolution of CDIO standards & IGA domains from:
       - Explicit `(CDIO Skills: x.y.z)` / `cdio_skills` / `iga_aligned` tags in CLOs, topics, and descriptions
       - Authoritative PGO-PI mappings (`a`-`m`, `PGO1`-`PGO13`, `PGO1`-`PGO22`) across all 9 CoE programs
       - I-E-D (`Introductory`, `Enabling`, `Demonstrative`) and CDIO I-T-U (`Introduce`, `Teach`, `Utilize`) levels
  3. Course-level CDIO & IGA quantification using the exact Base-50 CLO scoring formula
     from `pgo_assessment.compute_course_student_clo_metrics`.
  4. Multi-sheet XLSX and UTF-8 CSV exports for course CDIO & IGA reports.
  5. Strict 3-tier RBAC scoping (`faculty`, `program`, `college`) for the College/Program/Faculty
     IGA & CDIO Attainment Dashboards.
"""

import csv
import io
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

import accdb_curriculum
import courses_store
import pgo_assessment
from program_structures import NEW_USEP_IGAS, get_program_structure

logger = logging.getLogger(__name__)

# ==============================================================================
# 1. TAXONOMIES & PROGRAM NORMALIZATION
# ==============================================================================

IED_LABELS: Dict[str, str] = {
    "I": "Introductory",
    "E": "Enabling",
    "D": "Demonstrative",
}

ITU_LABELS: Dict[str, str] = {
    "I": "Introduce",
    "T": "Teach",
    "U": "Utilize",
}

IED_TO_ITU: Dict[str, str] = {
    "I": "I",
    "E": "T",
    "D": "U",
}

IED_ORDER: Dict[str, int] = {"I": 1, "E": 2, "D": 3}
ITU_ORDER: Dict[str, int] = {"I": 1, "T": 2, "U": 3}

CDIO_SECTIONS: List[Dict[str, str]] = [
    {
        "section_id": "1",
        "title": "Disciplinary Knowledge and Reasoning",
        "short_title": "1. Disciplinary Knowledge",
    },
    {
        "section_id": "2",
        "title": "Personal and Professional Skills and Attributes",
        "short_title": "2. Personal & Professional Skills",
    },
    {
        "section_id": "3",
        "title": "Interpersonal Skills: Teamwork and Communication",
        "short_title": "3. Teamwork & Communication",
    },
    {
        "section_id": "4",
        "title": "Conceiving, Designing, Implementing, and Operating Systems in the Enterprise, Societal and Environmental Context",
        "short_title": "4. CDIO Systems in Context",
    },
]

CDIO_STANDARDS: List[Dict[str, str]] = [
    {"code": "1.1", "section_id": "1", "title": "Underlying Sciences and Mathematics"},
    {"code": "1.2", "section_id": "1", "title": "Core Engineering Fundamental Knowledge"},
    {"code": "1.3", "section_id": "1", "title": "Advanced Engineering Fundamental Knowledge, Methods and Tools"},
    {"code": "2.1", "section_id": "2", "title": "Analytical Reasoning and Problem Solving"},
    {"code": "2.2", "section_id": "2", "title": "Experimentation, Investigation and Knowledge Discovery"},
    {"code": "2.3", "section_id": "2", "title": "System Thinking"},
    {"code": "2.4", "section_id": "2", "title": "Attitudes, Thought and Learning"},
    {"code": "2.5", "section_id": "2", "title": "Ethics, Equity and Other Responsibilities"},
    {"code": "3.1", "section_id": "3", "title": "Teamwork"},
    {"code": "3.2", "section_id": "3", "title": "Communications"},
    {"code": "3.3", "section_id": "3", "title": "Communications in Foreign Languages"},
    {"code": "4.1", "section_id": "4", "title": "External, Societal and Environmental Context"},
    {"code": "4.2", "section_id": "4", "title": "Enterprise and Business Context"},
    {"code": "4.3", "section_id": "4", "title": "Conceiving, Systems Engineering and Management"},
    {"code": "4.4", "section_id": "4", "title": "Designing"},
    {"code": "4.5", "section_id": "4", "title": "Implementing"},
    {"code": "4.6", "section_id": "4", "title": "Operating"},
    {"code": "4.7", "section_id": "4", "title": "Leading Engineering Endeavors"},
    {"code": "4.8", "section_id": "4", "title": "Engineering Entrepreneurship"},
]

CDIO_SECTION_BY_ID: Dict[str, Dict[str, str]] = {s["section_id"]: s for s in CDIO_SECTIONS}
CDIO_STANDARD_BY_CODE: Dict[str, Dict[str, str]] = {s["code"]: s for s in CDIO_STANDARDS}

IGA_BY_CODE: Dict[str, Dict[str, str]] = {g["code"]: g for g in NEW_USEP_IGAS}
IGA_CODES_ORDERED: List[str] = [g["code"] for g in NEW_USEP_IGAS]

# Canonical PGO -> CDIO Syllabus 3.0 crosswalk
# Covers Engineering letters (a-m, used by EE, CE, ECE, ME, SE, GE, MinE, and ABE PGO1-13)
LETTER_PGO_TO_CDIO: Dict[str, List[str]] = {
    "a": ["1.1", "1.2", "2.1"],
    "b": ["2.2", "1.2"],
    "c": ["4.3", "4.4", "2.3", "4.1"],
    "d": ["3.1", "3.2"],
    "e": ["2.1", "1.2", "1.3"],
    "f": ["2.5", "4.1"],
    "g": ["3.2", "3.3"],
    "h": ["4.1", "4.2", "2.3"],
    "i": ["2.4"],
    "j": ["4.1", "4.2", "2.5"],
    "k": ["1.3", "4.5", "4.6"],
    "l": ["4.7", "4.2", "3.1", "4.3"],
    "m": ["1.3", "4.4", "4.5", "4.6", "4.8"],
}

# BS Geology (BSGeo) numeric PGO1..PGO22 -> CDIO Syllabus 3.0 crosswalk
GEO_NUM_PGO_TO_CDIO: Dict[str, List[str]] = {
    "1": ["2.4"],
    "2": ["3.2", "3.3"],
    "3": ["3.1", "3.2"],
    "4": ["2.5", "4.1"],
    "5": ["4.1", "2.5"],
    "6": ["1.1", "1.2"],
    "7": ["2.1", "2.2"],
    "8": ["2.2", "2.5"],
    "9": ["1.1", "1.3", "2.1"],
    "10": ["3.2"],
    "11": ["1.1", "2.3"],
    "12": ["2.2", "4.5", "4.6"],
    "13": ["2.4", "3.1"],
    "14": ["4.1", "1.2"],
    "15": ["2.5", "2.2"],
    "16": ["2.2", "1.2"],
    "17": ["2.1", "1.3", "4.4"],
    "18": ["1.2", "2.1", "2.2"],
    "19": ["1.3", "2.3", "4.4"],
    "20": ["3.2"],
    "21": ["2.5"],
    "22": ["4.3", "4.4", "4.7"],
}

# Default fallback PGO -> IGA when explicit IGA is not populated on a CLO
LETTER_PGO_TO_IGA: Dict[str, List[str]] = {
    "a": ["IGA2", "IGA4", "IGA5"],
    "b": ["IGA2", "IGA4", "IGA5"],
    "c": ["IGA1", "IGA2", "IGA3", "IGA4", "IGA5"],
    "d": ["IGA1", "IGA3", "IGA4"],
    "e": ["IGA2", "IGA4", "IGA5"],
    "f": ["IGA4", "IGA5"],
    "g": ["IGA4", "IGA5"],
    "h": ["IGA2", "IGA3", "IGA4", "IGA5"],
    "i": ["IGA1", "IGA2", "IGA3", "IGA4", "IGA5"],
    "j": ["IGA1", "IGA3", "IGA4", "IGA5"],
    "k": ["IGA2", "IGA4", "IGA5"],
    "l": ["IGA1", "IGA2", "IGA3", "IGA4", "IGA5"],
    "m": ["IGA4"],
}

PROGRAM_DISPLAY_CATALOG: List[Dict[str, str]] = [
    {"code": "BSEE", "short": "EE", "label": "BSEE – Electrical Engineering"},
    {"code": "BSCE", "short": "CE", "label": "BSCE – Civil Engineering"},
    {"code": "BSECE", "short": "ECE", "label": "BSECE – Electronics Engineering"},
    {"code": "BSME", "short": "ME", "label": "BSME – Mechanical Engineering"},
    {"code": "BSSE", "short": "SE", "label": "BSSE – Sanitary Engineering"},
    {"code": "BSABE", "short": "ABE", "label": "BSABE – Agricultural & Biosystems Engineering"},
    {"code": "BSGE", "short": "GE", "label": "BSGE – Geodetic Engineering"},
    {"code": "BSMinE", "short": "MINE", "label": "BSMinE – Mining Engineering"},
    {"code": "BSGeo", "short": "BSGEO", "label": "BSGeo – Geology"},
]

PROGRAM_CODE_CANON_MAP: Dict[str, str] = {
    "EE": "BSEE", "BSEE": "BSEE",
    "CE": "BSCE", "BSCE": "BSCE",
    "ECE": "BSECE", "BSECE": "BSECE",
    "ME": "BSME", "BSME": "BSME",
    "SE": "BSSE", "BSSE": "BSSE",
    "ABE": "BSABE", "BSABE": "BSABE",
    "GE": "BSGE", "BSGE": "BSGE",
    "MINE": "BSMinE", "BSMINE": "BSMinE", "BSEM": "BSMinE",
    "GEO": "BSGeo", "BSGEO": "BSGeo",
}

PROGRAM_SHORT_MAP: Dict[str, str] = {
    "BSEE": "EE", "BSCE": "CE", "BSECE": "ECE", "BSME": "ME",
    "BSSE": "SE", "BSABE": "ABE", "BSGE": "GE", "BSMinE": "MINE", "BSGeo": "BSGEO",
}

PROGRAM_LABEL_BY_CANON: Dict[str, str] = {p["code"]: p["label"] for p in PROGRAM_DISPLAY_CATALOG}


def normalize_program_bs(code: Any) -> str:
    """Normalizes any program code variant ('EE', 'BSEE', 'bsece', 'MinE', 'BSGeo') to canonical BS code."""
    raw = str(code or "").strip().upper()
    if not raw:
        return "BSEE"
    if raw == "ALL" or raw == "*":
        return "ALL"
    if raw in PROGRAM_CODE_CANON_MAP:
        return PROGRAM_CODE_CANON_MAP[raw]
    if raw.startswith("BS") and raw[2:] in PROGRAM_CODE_CANON_MAP:
        return PROGRAM_CODE_CANON_MAP[raw[2:]]
    return raw


def normalize_program_short(code: Any) -> str:
    """Normalizes program code to short comparison token ('EE', 'ECE', 'MINE', 'BSGEO')."""
    bs = normalize_program_bs(code)
    if bs == "ALL":
        return "ALL"
    return PROGRAM_SHORT_MAP.get(bs, pgo_assessment.normalize_program_code(bs))


def get_cdio_catalog() -> Dict[str, Any]:
    """Returns the structured CDIO Syllabus 3.0 catalog grouped by Section 1-4."""
    sections_out: List[Dict[str, Any]] = []
    for sec in CDIO_SECTIONS:
        sid = sec["section_id"]
        stds = [
            {"code": st["code"], "title": st["title"]}
            for st in CDIO_STANDARDS
            if st["section_id"] == sid
        ]
        sections_out.append({
            "section_id": sid,
            "title": sec["title"],
            "short_title": sec["short_title"],
            "standards": stds,
        })
    return {"sections": sections_out}


# ==============================================================================
# 2. CDIO, IGA, I-E-D & I-T-U PARSING AND CROSSWALK RESOLUTION
# ==============================================================================

_CDIO_EXPLICIT_BLOCK_RE = re.compile(
    r"(?:CDIO(?:\s*Skills?)?\s*[:\-]\s*)([0-9.,;\s/\[\]\(\)ITUitu]+)",
    re.IGNORECASE,
)
_CDIO_CODE_TOKEN_RE = re.compile(r"\b([1-4]\.[1-8])(?:\.(\d+))?\b")


def _normalize_ied(raw_ied: Any, default: str = "I") -> str:
    s = str(raw_ied or "").strip().upper()
    if "D" in s:
        return "D"
    if "E" in s:
        return "E"
    if "I" in s:
        return "I"
    return default


def _normalize_itu(raw_itu: Any, ied_fallback: str = "I") -> str:
    s = str(raw_itu or "").strip().upper()
    if "U" in s:
        return "U"
    if "T" in s:
        return "T"
    if s == "I":
        return "I"
    return IED_TO_ITU.get(_normalize_ied(ied_fallback), "I")


def _infer_ied_from_course_code(course_code: str) -> str:
    m = re.search(r"(\d{3})", str(course_code or ""))
    if m:
        num = int(m.group(1))
        if num >= 400:
            return "D"
        if num >= 300:
            return "E"
    return "I"


def _extract_explicit_cdio_from_text(text: str) -> Dict[str, List[str]]:
    """
    Parses explicit `(CDIO Skills: 1.2.1, 2.1.3)` or `CDIO: 4.4` tags from text.
    Returns {standard_code: [skill_subcodes...]}.
    """
    out: Dict[str, List[str]] = {}
    if not text:
        return out
    for m_block in _CDIO_EXPLICIT_BLOCK_RE.finditer(text):
        snippet = m_block.group(1) or ""
        for m_tok in _CDIO_CODE_TOKEN_RE.finditer(snippet):
            std = m_tok.group(1)
            sub = m_tok.group(2)
            if std not in CDIO_STANDARD_BY_CODE:
                continue
            bucket = out.setdefault(std, [])
            if sub:
                full_skill = f"{std}.{sub}"
                if full_skill not in bucket:
                    bucket.append(full_skill)
    return out


def _extract_explicit_cdio_from_list(raw_val: Any) -> Dict[str, List[str]]:
    """Parses explicit CDIO standard/skill tokens from list or string field (e.g. `cdio_skills`)."""
    out: Dict[str, List[str]] = {}
    if not raw_val:
        return out
    items = raw_val if isinstance(raw_val, list) else [raw_val]
    for item in items:
        if isinstance(item, dict):
            code_raw = str(item.get("code") or item.get("standard") or "").strip()
            skills_raw = item.get("skills") or []
            for m_tok in _CDIO_CODE_TOKEN_RE.finditer(code_raw):
                std = m_tok.group(1)
                if std in CDIO_STANDARD_BY_CODE:
                    b = out.setdefault(std, [])
                    if m_tok.group(2):
                        sk = f"{std}.{m_tok.group(2)}"
                        if sk not in b:
                            b.append(sk)
            for sk_item in (skills_raw if isinstance(skills_raw, list) else [skills_raw]):
                for m_tok in _CDIO_CODE_TOKEN_RE.finditer(str(sk_item or "")):
                    std = m_tok.group(1)
                    if std in CDIO_STANDARD_BY_CODE:
                        b = out.setdefault(std, [])
                        if m_tok.group(2):
                            sk = f"{std}.{m_tok.group(2)}"
                            if sk not in b:
                                b.append(sk)
        else:
            s = str(item or "").strip()
            for m_tok in _CDIO_CODE_TOKEN_RE.finditer(s):
                std = m_tok.group(1)
                if std in CDIO_STANDARD_BY_CODE:
                    b = out.setdefault(std, [])
                    if m_tok.group(2):
                        sk = f"{std}.{m_tok.group(2)}"
                        if sk not in b:
                            b.append(sk)
    return out


def _extract_pgo_keys_from_text(raw_pgo: str, raw_pi: str = "", program_code: str = "BSEE") -> List[str]:
    """
    Extracts normalized PGO identifiers across all 9 CoE programs:
      - Standard engineering / ABE: 'a'..'m' (maps PGO1..PGO13 -> a..m when non-Geo)
      - BSGeo: '1'..'22'
    """
    bs_prog = normalize_program_bs(program_code)
    is_geo = (bs_prog == "BSGeo")
    keys: List[str] = []

    def _add(k: str) -> None:
        if k and k not in keys:
            keys.append(k)

    combined = f"{raw_pgo or ''};{raw_pi or ''}"
    for tok in re.split(r"[;,\n/]+", combined):
        t = tok.strip()
        if not t:
            continue
        if is_geo:
            m_geo = re.search(r"(?:PGO\s*[-:]?\s*)?(\d{1,2})\b", t, re.I)
            if m_geo:
                num = int(m_geo.group(1))
                if 1 <= num <= 22:
                    _add(str(num))
                continue
        m_ltr = re.search(r"(?:PGO\s*[-:]?\s*)?([a-m])(?:\.\d+)?\b", t, re.I)
        if m_ltr:
            _add(m_ltr.group(1).lower())
            continue
        m_num = re.search(r"(?:PGO\s*[-:]?\s*|PI[-\s]*)?(\d{1,2})(?:\.\d+)?\b", t, re.I)
        if m_num:
            num = int(m_num.group(1))
            if is_geo and 1 <= num <= 22:
                _add(str(num))
            elif 1 <= num <= 13:
                _add(chr(ord("a") + num - 1))

    return keys


def _pgo_key_to_cdio_standards(pgo_key: str, program_code: str = "BSEE") -> List[str]:
    """Maps a normalized PGO key ('a'..'m' or '1'..'22') to CDIO standard codes."""
    bs_prog = normalize_program_bs(program_code)
    k = str(pgo_key or "").strip().lower()
    if not k:
        return []
    if bs_prog == "BSGeo" and k.isdigit():
        return list(GEO_NUM_PGO_TO_CDIO.get(k, []))
    if k in LETTER_PGO_TO_CDIO:
        return list(LETTER_PGO_TO_CDIO[k])
    if k.isdigit():
        idx = int(k)
        if 1 <= idx <= 13:
            return list(LETTER_PGO_TO_CDIO.get(chr(ord("a") + idx - 1), []))
    return []


_parse_iga_tokens = pgo_assessment._parse_iga_tokens
_get_accdb_pi_iga_maps = pgo_assessment._get_accdb_pi_iga_maps


def _resolve_iga_from_program_structure(
    pgo_keys: List[str],
    pi_codes: List[str],
    program_code: str = "BSEE",
    accdb_mappings: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    """
    Resolves aligned IGA1-IGA5 dynamically from `accdb_curriculum` (`pgo_pi_iga`,
    `pis[].igas`, and course `pgo_pi_mappings`) for BSEE, falling back gracefully
    to `program_structures.py` and `LETTER_PGO_TO_IGA` only when absent.
    """
    short_prog = normalize_program_short(program_code)
    struct = get_program_structure(short_prog)
    pgo_catalog = struct.get("pgo_pi_catalog") or []

    pi_iga_map: Dict[str, List[str]] = {}
    pgo_iga_map: Dict[str, List[str]] = {}
    for p_item in pgo_catalog:
        ltr = str(p_item.get("letter") or "").strip().lower()
        pcode = str(p_item.get("pgo_code") or "").strip().lower()
        m_num = re.search(r"(\d+)$", pcode)
        p_igas = _parse_iga_tokens(p_item.get("igas") or "")
        if ltr:
            pgo_iga_map[ltr] = p_igas
        if m_num:
            pgo_iga_map[m_num.group(1)] = p_igas
        for pi in (p_item.get("pis") or []):
            pc = str(pi.get("pi_code") or "").strip().lower().rstrip(".")
            if pc:
                pi_iga_map[pc] = _parse_iga_tokens(pi.get("igas") or "") or p_igas

    if short_prog == "EE":
        if accdb_mappings:
            course_pgo_iga: Dict[str, List[str]] = {}
            for m in accdb_mappings:
                if not isinstance(m, dict):
                    continue
                m_igas = _parse_iga_tokens(m.get("igas") or "")
                if not m_igas:
                    continue
                m_pi = str(m.get("pi") or m.get("pi_id") or "").strip().lower().rstrip(".")
                m_pgo = str(m.get("pgo_id") or m.get("pgo") or "").strip().lower()
                if m_pi:
                    pi_iga_map[m_pi] = m_igas
                if m_pgo:
                    b = course_pgo_iga.setdefault(m_pgo, [])
                    for g in m_igas:
                        if g not in b:
                            b.append(g)
            for pk, igas_v in course_pgo_iga.items():
                pgo_iga_map[pk] = igas_v

        acc_pi_iga, acc_pgo_iga = _get_accdb_pi_iga_maps()
        for pi_k, igas_v in acc_pi_iga.items():
            if igas_v:
                pi_iga_map[pi_k] = igas_v
        for pk, igas_v in acc_pgo_iga.items():
            if igas_v:
                pgo_iga_map[pk] = igas_v

    resolved: List[str] = []
    for pi_c in pi_codes:
        for g in pi_iga_map.get(pi_c.lower().rstrip("."), []):
            if g not in resolved:
                resolved.append(g)
    if not resolved:
        for pk in pgo_keys:
            for g in (pgo_iga_map.get(pk.lower()) or LETTER_PGO_TO_IGA.get(pk.lower(), [])):
                if g not in resolved:
                    resolved.append(g)
    return resolved


def _infer_cdio_from_keywords(text: str) -> List[str]:
    """Lightweight deterministic fallback when a course has neither explicit CDIO tags nor PGO mappings."""
    low = (text or "").lower()
    stds: List[str] = []
    rules = [
        (("calculus", "math", "differential", "algebra", "physics", "chemistry", "science", "statistics"), "1.1"),
        (("circuit", "mechanics", "thermodynamics", "fluid", "materials", "fundamentals", "engineering"), "1.2"),
        (("simulation", "cad", "matlab", "software", "modern tool", "microcontroller", "plc", "instrument"), "1.3"),
        (("analysis", "problem solving", "modeling", "optimization", "formulate"), "2.1"),
        (("laboratory", "experiment", "testing", "research", "investigation", "measurement"), "2.2"),
        (("system", "integration", "network", "power grid"), "2.3"),
        (("lifelong", "independent", "seminar", "career"), "2.4"),
        (("ethics", "safety", "rizal", "law", "integrity", "equity", "responsibility"), "2.5"),
        (("team", "group", "multidisciplinary", "collaborat"), "3.1"),
        (("communication", "writing", "speaking", "presentation", "report", "english"), "3.2"),
        (("society", "environment", "sustainab", "history", "global", "community", "sdg"), "4.1"),
        (("management", "economics", "business", "enterprise", "feasibility", "cost"), "4.2"),
        (("design", "capstone", "prototype", "synthesis"), "4.4"),
        (("implement", "fabricat", "construct", "install"), "4.5"),
        (("operat", "maintenance", "control"), "4.6"),
        (("project", "leadership", "lead"), "4.7"),
        (("entrepreneur", "startup", "commercial"), "4.8"),
    ]
    for keywords, std in rules:
        if any(kw in low for kw in keywords) and std not in stds:
            stds.append(std)
    if not stds:
        stds = ["1.2", "2.1"]
    return stds[:4]


def derive_course_cdio_mappings(
    course_item: Dict[str, Any],
    program_code: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Derives deterministic CDIO Syllabus 3.0 standard mappings for a curriculum or course record.
    Combines explicit `(CDIO Skills: x.y.z)` tags in topics/description/CLOs with PGO->CDIO crosswalk.
    Returns list of dicts:
      [{"code", "section_id", "section_title", "title", "skills", "ied", "itu", "itu_label"}]
    """
    if not isinstance(course_item, dict):
        return []

    c_code = str(course_item.get("code") or course_item.get("course_code") or "").strip()
    prog = normalize_program_bs(program_code or course_item.get("program_code") or "BSEE")
    default_ied = _infer_ied_from_course_code(c_code)

    # 1. Explicit CDIO skills across fields, topics, description, CLOs
    explicit_map: Dict[str, List[str]] = {}

    def _merge_explicit(src_map: Dict[str, List[str]]) -> None:
        for std, sk_list in src_map.items():
            dst = explicit_map.setdefault(std, [])
            for sk in sk_list:
                if sk not in dst:
                    dst.append(sk)

    _merge_explicit(_extract_explicit_cdio_from_list(course_item.get("cdio_skills")))
    _merge_explicit(_extract_explicit_cdio_from_list(course_item.get("cdio_mappings")))
    _merge_explicit(_extract_explicit_cdio_from_text(str(course_item.get("description") or "")))

    topics = course_item.get("topics") or []
    topic_texts: List[str] = []
    if isinstance(topics, list):
        for tp in topics:
            if isinstance(tp, dict):
                t_str = " ".join(str(tp.get(k) or "") for k in ("topic", "title", "description", "cdio_skills"))
            else:
                t_str = str(tp or "")
            topic_texts.append(t_str)
            _merge_explicit(_extract_explicit_cdio_from_text(t_str))
    elif isinstance(topics, str):
        topic_texts.append(topics)
        _merge_explicit(_extract_explicit_cdio_from_text(topics))

    for co in (course_item.get("course_outcomes") or []):
        if isinstance(co, dict):
            _merge_explicit(_extract_explicit_cdio_from_list(co.get("cdio_skills") or co.get("cdio_aligned")))
            _merge_explicit(_extract_explicit_cdio_from_text(str(co.get("description") or "")))
            _merge_explicit(_extract_explicit_cdio_from_text(str(co.get("performance_indicator") or "")))

    # 2. PGO -> CDIO crosswalk from pgo_pi_mappings & pgo_pi
    std_ied_map: Dict[str, str] = {}

    def _record_std_ied(std: str, ied_val: str) -> None:
        if std not in CDIO_STANDARD_BY_CODE:
            return
        cur = std_ied_map.get(std)
        if not cur or IED_ORDER.get(ied_val, 1) > IED_ORDER.get(cur, 1):
            std_ied_map[std] = ied_val

    raw_mappings = course_item.get("pgo_pi_mappings") or []
    if not raw_mappings and course_item.get("pgo_pi"):
        try:
            raw_mappings = accdb_curriculum.parse_pgo_pi_string(str(course_item.get("pgo_pi") or ""))
        except Exception:
            raw_mappings = []

    for m in raw_mappings:
        if not isinstance(m, dict):
            continue
        pgo_raw = str(m.get("pgo_id") or m.get("pgo") or "").strip()
        pi_raw = str(m.get("pi") or m.get("pi_id") or "").strip()
        ied = _normalize_ied(m.get("ied"), default=default_ied)
        p_keys = _extract_pgo_keys_from_text(pgo_raw, pi_raw, prog)
        for pk in p_keys:
            for std in _pgo_key_to_cdio_standards(pk, prog):
                _record_std_ied(std, ied)

    # Also parse raw pgo_pi string directly (handles PGO7-PI1, BSGeo numeric, etc.)
    raw_pgo_pi_str = str(course_item.get("pgo_pi") or "").strip()
    if raw_pgo_pi_str:
        for seg in re.split(r"[;,]+", raw_pgo_pi_str):
            seg_c = seg.strip()
            if not seg_c:
                continue
            m_ied = re.search(r"[\[\(]\s*([IED])(?:/([IED]))?\s*[\]\)]", seg_c, re.I)
            seg_ied = _normalize_ied(m_ied.group(2) or m_ied.group(1) if m_ied else "", default=default_ied)
            for pk in _extract_pgo_keys_from_text(seg_c, "", prog):
                for std in _pgo_key_to_cdio_standards(pk, prog):
                    _record_std_ied(std, seg_ied)

    # Ensure explicit CDIO tags are included with appropriate IED
    for std in explicit_map:
        if std not in std_ied_map:
            std_ied_map[std] = default_ied

    # Keyword fallback only when neither explicit tags nor PGO crosswalk yielded anything
    if not std_ied_map:
        combined_text = " ".join(
            [c_code, str(course_item.get("title") or course_item.get("course_title") or ""), str(course_item.get("description") or "")]
            + topic_texts
        )
        for std in _infer_cdio_from_keywords(combined_text):
            _record_std_ied(std, default_ied)

    # Build ordered output matching CDIO_STANDARDS order
    results: List[Dict[str, Any]] = []
    for std_meta in CDIO_STANDARDS:
        code = std_meta["code"]
        if code not in std_ied_map:
            continue
        ied = std_ied_map[code]
        itu = _normalize_itu("", ied_fallback=ied)
        sec_id = std_meta["section_id"]
        sec_meta = CDIO_SECTION_BY_ID[sec_id]
        results.append({
            "code": code,
            "section_id": sec_id,
            "section_title": sec_meta["title"],
            "title": std_meta["title"],
            "skills": list(explicit_map.get(code, [])),
            "ied": ied,
            "itu": itu,
            "itu_label": ITU_LABELS.get(itu, "Introduce"),
        })
    return results


def build_cdio_coverage_matrix(
    terms: List[Dict[str, Any]],
    courses: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Aggregates curriculum-wide CDIO Syllabus 3.0 coverage across sections 1-4 and chronological terms.
    """
    by_section: List[Dict[str, Any]] = []
    for sec in CDIO_SECTIONS:
        sid = sec["section_id"]
        sec_courses = [c for c in courses if sid in (c.get("cdio_sections") or [])]
        itu_counts = {"I": 0, "T": 0, "U": 0}
        ied_counts = {"I": 0, "E": 0, "D": 0}
        for c in sec_courses:
            for m in (c.get("cdio_mappings") or []):
                if m.get("section_id") == sid:
                    itu = m.get("itu", "I")
                    ied = m.get("ied", "I")
                    if itu in itu_counts:
                        itu_counts[itu] += 1
                    if ied in ied_counts:
                        ied_counts[ied] += 1
        by_section.append({
            "section_id": sid,
            "title": sec["title"],
            "short_title": sec["short_title"],
            "course_count": len(sec_courses),
            "itu_counts": itu_counts,
            "ied_counts": ied_counts,
        })

    by_term: List[Dict[str, Any]] = []
    for term in (terms or []):
        t_courses = term.get("courses") or []
        section_counts: Dict[str, int] = {"1": 0, "2": 0, "3": 0, "4": 0}
        itu_counts: Dict[str, int] = {"I": 0, "T": 0, "U": 0}
        for c in t_courses:
            for sid in (c.get("cdio_sections") or []):
                if sid in section_counts:
                    section_counts[sid] += 1
            for m in (c.get("cdio_mappings") or []):
                itu = m.get("itu", "I")
                if itu in itu_counts:
                    itu_counts[itu] += 1
        by_term.append({
            "term_key": term.get("key") or term.get("term_key") or "",
            "label": term.get("label") or "",
            "year": term.get("year") or "",
            "semester": term.get("semester") or "",
            "section_counts": section_counts,
            "itu_counts": itu_counts,
        })

    total_mapped = sum(1 for c in courses if c.get("cdio_mappings"))
    return {
        "by_section": by_section,
        "by_term": by_term,
        "total_mapped_courses": total_mapped,
    }


def _resolve_clo_iga_and_cdio(
    course_doc: Dict[str, Any],
    co: Dict[str, Any],
    accdb_lookup: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Resolves a single syllabus CLO dictionary to its aligned IGAs (`IGA1`-`IGA5`),
    CDIO Syllabus 3.0 standards (`1.1`-`4.8`), explicit skills, and IED/ITU levels.
    """
    bp = course_doc.get("blueprint") or {}
    meta = bp.get("metadata") or {}
    c_code = str(meta.get("course_code") or course_doc.get("course_code") or "").strip()
    raw_progs = meta.get("programs") or [meta.get("program_code") or course_doc.get("program_code") or "EE"]
    prog_code = normalize_program_bs(raw_progs[0] if isinstance(raw_progs, list) and raw_progs else raw_progs)
    default_ied = _infer_ied_from_course_code(c_code)

    raw_pgo = str(co.get("program_outcomes") or "").strip()
    raw_pi = str(co.get("performance_indicator") or "").strip()
    raw_desc = str(co.get("description") or "").strip()

    # Check explicit IED tag on CLO
    explicit_ied_val = co.get("ied_level") or co.get("ied") or ""
    if not explicit_ied_val:
        m_ied = re.search(r"[\[\(]\s*([IED])(?:/([IED]))?\s*[\]\)]", f"{raw_pgo} {raw_pi}", re.I)
        if m_ied:
            explicit_ied_val = m_ied.group(2) or m_ied.group(1)

    # Lookup ACCDB mappings for course fallback
    norm_cc = pgo_assessment.normalize_course_code(c_code)
    accdb_course = accdb_lookup.get(norm_cc) or accdb_lookup.get(f"{norm_cc}L") or {}
    accdb_mappings = accdb_course.get("pgo_pi_mappings") or []

    # Resolve PGO keys and PI codes
    pgo_keys = _extract_pgo_keys_from_text(raw_pgo, raw_pi, prog_code)
    pi_codes: List[str] = []
    if raw_pi:
        for line in re.split(r"[;\n]+", raw_pi):
            for m_pi in re.finditer(r"(?:^|,)\s*(?:PI[-\s]*)?([a-m]\.\d+|\d{1,2}\.\d+)\b", line.strip(), re.I):
                pc = m_pi.group(1).lower()
                if pc not in pi_codes:
                    pi_codes.append(pc)

    # Resolve IED from explicit CLO field, ACCDB, or course code
    ied = ""
    if explicit_ied_val:
        ied = _normalize_ied(explicit_ied_val, default=default_ied)
    elif accdb_mappings and pgo_keys:
        for m in accdb_mappings:
            mp = str(m.get("pgo_id") or "").strip().lower()
            mpi = str(m.get("pi") or "").strip().lower().rstrip(".")
            if mpi in pi_codes or (mp in pgo_keys and not ied):
                ied = _normalize_ied(m.get("ied"), default=default_ied)
                if mpi in pi_codes:
                    break
    if not ied and accdb_mappings and not pgo_keys:
        ied = _normalize_ied(accdb_mappings[0].get("ied"), default=default_ied)
    if not ied:
        ied = default_ied

    # Check explicit ITU tag if present on CLO
    raw_itu = co.get("itu_level") or co.get("itu") or ""
    if not raw_itu:
        m_itu = re.search(r"\bITU\s*[:\-]?\s*([ITU])\b", f"{raw_desc} {raw_pi}", re.I)
        if m_itu:
            raw_itu = m_itu.group(1)
    itu = _normalize_itu(raw_itu, ied_fallback=ied)

    # 1. Resolve IGAs: explicit fields first, else dynamic ACCDB / program_structures fallback
    igas = _parse_iga_tokens(co.get("iga_aligned") or co.get("iga") or co.get("igas") or "")
    if not igas:
        if not pgo_keys and accdb_mappings:
            fallback_pgo_keys = []
            fallback_pis = []
            for m in accdb_mappings:
                pk = str(m.get("pgo_id") or "").strip().lower()
                pi_c = str(m.get("pi") or "").strip().lower().rstrip(".")
                if pk and pk not in fallback_pgo_keys:
                    fallback_pgo_keys.append(pk)
                if pi_c and pi_c not in fallback_pis:
                    fallback_pis.append(pi_c)
            igas = _resolve_iga_from_program_structure(
                fallback_pgo_keys,
                fallback_pis,
                prog_code,
                accdb_mappings=accdb_mappings,
            )
        else:
            effective_pi_codes = list(pi_codes)
            if not effective_pi_codes and pgo_keys and accdb_mappings:
                for m in accdb_mappings:
                    pk = str(m.get("pgo_id") or "").strip().lower()
                    pi_c = str(m.get("pi") or "").strip().lower().rstrip(".")
                    if pk in pgo_keys and pi_c and pi_c not in effective_pi_codes:
                        effective_pi_codes.append(pi_c)
            igas = _resolve_iga_from_program_structure(
                pgo_keys,
                effective_pi_codes,
                prog_code,
                accdb_mappings=accdb_mappings,
            )

    # 2. Resolve CDIO standards & explicit skills
    cdio_skills_map: Dict[str, List[str]] = {}
    for src in (
        _extract_explicit_cdio_from_list(co.get("cdio_skills") or co.get("cdio_aligned") or co.get("cdio")),
        _extract_explicit_cdio_from_text(raw_desc),
        _extract_explicit_cdio_from_text(raw_pi),
    ):
        for std, sks in src.items():
            b = cdio_skills_map.setdefault(std, [])
            for sk in sks:
                if sk not in b:
                    b.append(sk)

    cdio_stds: List[str] = list(cdio_skills_map.keys())
    for pk in pgo_keys:
        for std in _pgo_key_to_cdio_standards(pk, prog_code):
            if std not in cdio_stds:
                cdio_stds.append(std)

    if not cdio_stds and accdb_mappings:
        for m in accdb_mappings:
            pk = str(m.get("pgo_id") or "").strip().lower()
            for std in _pgo_key_to_cdio_standards(pk, prog_code):
                if std not in cdio_stds:
                    cdio_stds.append(std)

    if not cdio_stds:
        course_cdio = derive_course_cdio_mappings(
            {
                "code": c_code,
                "title": meta.get("course_title") or course_doc.get("course_title") or "",
                "description": meta.get("course_description") or raw_desc,
                "pgo_pi": meta.get("pgo_pi") or "",
                "pgo_pi_mappings": meta.get("pgo_pi_mappings") or [],
                "topics": bp.get("learning_plan") or [],
            },
            program_code=prog_code,
        )
        for item in course_cdio:
            if item["code"] not in cdio_stds:
                cdio_stds.append(item["code"])

    # Order cdio_stds canonically
    std_order = {s["code"]: idx for idx, s in enumerate(CDIO_STANDARDS)}
    cdio_stds = [s for s in sorted(set(cdio_stds), key=lambda x: std_order.get(x, 999)) if s in CDIO_STANDARD_BY_CODE]

    return {
        "igas": igas,
        "cdio_standards": cdio_stds,
        "cdio_skills": cdio_skills_map,
        "ied": ied,
        "itu": itu,
    }


# ==============================================================================
# 3. COURSE-LEVEL CDIO & IGA QUANTIFICATION
# ==============================================================================

def _parse_clo_targets(co: Dict[str, Any]) -> Tuple[float, float]:
    """Extracts (target_score_pct, target_class_pass_pct) from a CLO dict."""
    try:
        score_tgt = float(co.get("target_score_pct") or co.get("degree_target") or 75.0)
    except (ValueError, TypeError):
        score_tgt = 75.0
    if score_tgt <= 0:
        score_tgt = 75.0
    elif score_tgt <= 1.0:
        score_tgt *= 100.0

    try:
        class_tgt = float(co.get("target_class_pass_pct") or co.get("target_pct") or 50.0)
    except (ValueError, TypeError):
        class_tgt = 50.0
    if class_tgt <= 0:
        class_tgt = 50.0
    elif class_tgt <= 1.0:
        class_tgt *= 100.0

    return round(score_tgt, 2), round(class_tgt, 2)


def _empty_evidence_index() -> Dict[str, Any]:
    return {
        "by_clo": {},
        "by_cdio": {},
        "by_iga": {},
        "by_assessment_key": {},
        "uploaded_items": [],
        "missing_items": [],
        "stats": {
            "total_slots": 0,
            "uploaded_slots": 0,
            "pending_slots": 0,
            "completion_pct": 0.0,
            "total_files": 0,
        },
    }


def _load_assessment_evidence_index(
    course_doc: Dict[str, Any],
    assessment_uploads: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Lazily fetches assessment upload evidence index; never fails when uploads or module are absent."""
    preloaded = assessment_uploads
    if preloaded is None and isinstance(course_doc, dict):
        if isinstance(course_doc.get("assessment_uploads"), list):
            preloaded = course_doc.get("assessment_uploads")
        else:
            bp = course_doc.get("blueprint")
            if isinstance(bp, dict) and isinstance(bp.get("assessment_uploads"), list):
                preloaded = bp.get("assessment_uploads")
    try:
        import assessment_uploads_engine
        if preloaded is not None:
            idx = assessment_uploads_engine.build_assessment_evidence_index(course_doc, uploads=preloaded)
        else:
            idx = assessment_uploads_engine.build_assessment_evidence_index(course_doc)
        if isinstance(idx, dict):
            return idx
    except Exception as exc:
        logger.debug("Assessment uploads evidence unavailable in cdio_iga_engine: %s", exc)
    return _empty_evidence_index()


def _format_missing_assessment_label(item: Any) -> str:
    if not isinstance(item, dict):
        return str(item or "").strip()
    a_code = str(item.get("assessment_code") or "").strip().upper()
    a_type = str(item.get("assessment_type") or "").strip().upper()
    item_id = str(item.get("item_id") or "").strip()
    title = str(item.get("title") or "").strip()
    prefix_parts: List[str] = []
    if a_code:
        prefix_parts.append(a_code)
    elif a_type:
        prefix_parts.append(a_type)
    if item_id and item_id.upper() != a_code:
        prefix_parts.append(item_id)
    prefix = " ".join(prefix_parts).strip()
    if title and title.lower() not in prefix.lower():
        return f"{prefix}: {title}" if prefix else title
    return prefix or title or "Assessment"


def _collect_outcome_evidence(
    evidence_index: Dict[str, Any],
    direct_bucket_key: str,
    outcome_code: str,
    aligned_clos: List[str],
    prefix_match: bool = False,
) -> Tuple[List[Dict[str, Any]], List[str], str]:
    """
    Collects deduplicated `evidence_files` and `missing_assessments` labels for an
    IGA or CDIO outcome (directly via `by_iga`/`by_cdio` or transitively via `aligned_clos`).
    """
    code_up = str(outcome_code or "").strip().upper()
    clos_up = {str(c or "").strip().upper() for c in (aligned_clos or []) if str(c or "").strip()}

    by_direct = evidence_index.get(direct_bucket_key) if isinstance(evidence_index.get(direct_bucket_key), dict) else {}
    by_clo = evidence_index.get("by_clo") if isinstance(evidence_index.get("by_clo"), dict) else {}

    def _matches_code(candidate: Any) -> bool:
        c_up = str(candidate or "").strip().upper()
        if not c_up or not code_up:
            return False
        if c_up == code_up:
            return True
        if prefix_match and c_up.startswith(f"{code_up}."):
            return True
        return False

    evidence_files: List[Dict[str, Any]] = []
    seen_files = set()

    def _add_upload(u: Any) -> None:
        if not isinstance(u, dict):
            return
        uid = str(u.get("upload_id") or "").strip()
        dedupe_k = uid or (
            str(u.get("assessment_key") or "").strip(),
            str(u.get("filename") or "").strip(),
            str(u.get("item_id") or "").strip(),
        )
        if dedupe_k in seen_files:
            return
        seen_files.add(dedupe_k)
        evidence_files.append(dict(u))

    def _unwrap_bucket_files(val: Any) -> List[Dict[str, Any]]:
        if isinstance(val, dict):
            raw = val.get("files") or val.get("uploaded_items") or []
            return [x for x in raw if isinstance(x, dict)]
        if isinstance(val, list):
            return [x for x in val if isinstance(x, dict)]
        return []

    for k, items in by_direct.items():
        if _matches_code(k):
            for u in _unwrap_bucket_files(items):
                _add_upload(u)

    for k, items in by_clo.items():
        if str(k or "").strip().upper() in clos_up:
            for u in _unwrap_bucket_files(items):
                _add_upload(u)

    missing_labels: List[str] = []
    seen_missing = set()
    missing_field = "aligned_iga" if direct_bucket_key == "by_iga" else "aligned_cdio"
    for mi in (evidence_index.get("missing_items") or []):
        if not isinstance(mi, dict):
            continue
        direct_codes = mi.get(missing_field) or []
        mi_clos = {str(c or "").strip().upper() for c in (mi.get("aligned_clos") or []) if str(c or "").strip()}
        if any(_matches_code(dc) for dc in direct_codes) or bool(clos_up & mi_clos):
            lbl = _format_missing_assessment_label(mi)
            if lbl and lbl not in seen_missing:
                seen_missing.add(lbl)
                missing_labels.append(lbl)

    evidence_status = "Evidenced" if evidence_files else "No file uploaded yet"
    return evidence_files, missing_labels, evidence_status


def compute_course_cdio_iga_report(
    course_doc: Dict[str, Any],
    accdb_lookup: Optional[Dict[str, Dict[str, Any]]] = None,
    assessment_uploads: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Computes bottom-up CDIO Syllabus 3.0 and USeP IGA quantification for a single course.
    Uses `pgo_assessment.compute_course_student_clo_metrics` for exact Base-50 CLO grades.
    """
    if not isinstance(course_doc, dict):
        course_doc = {}
    if accdb_lookup is None:
        accdb_lookup = pgo_assessment._build_accdb_course_lookup()

    evidence_index = _load_assessment_evidence_index(course_doc, assessment_uploads=assessment_uploads)

    cid = str(course_doc.get("id") or course_doc.get("course_id") or "")
    bp = course_doc.get("blueprint") if isinstance(course_doc.get("blueprint"), dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
    raw_progs = meta.get("programs") or [meta.get("program_code") or course_doc.get("program_code") or "EE"]
    prog_bs = normalize_program_bs(raw_progs[0] if isinstance(raw_progs, list) and raw_progs else raw_progs)

    clo_metrics = pgo_assessment.compute_course_student_clo_metrics(course_doc)
    outcomes = [co for co in (clo_metrics.get("outcomes") or []) if isinstance(co, dict)]
    students_m = clo_metrics.get("students") or []

    # Build per-CLO metadata & alignments
    clo_meta: Dict[str, Dict[str, Any]] = {}
    for co in outcomes:
        co_id = str(co.get("co_id") or co.get("code") or "CLO1").strip().upper()
        score_tgt, class_tgt = _parse_clo_targets(co)
        resolved = _resolve_clo_iga_and_cdio(course_doc, co, accdb_lookup)
        clo_meta[co_id] = {
            "co_id": co_id,
            "target_score_pct": score_tgt,
            "target_class_pass_pct": class_tgt,
            **resolved,
        }

    # Index IGA -> aligned CLOs & IEDs
    iga_acc: Dict[str, Dict[str, Any]] = {}
    for g in NEW_USEP_IGAS:
        iga_acc[g["code"]] = {
            "code": g["code"],
            "title": g["title"],
            "short_label": g["short_label"],
            "description": g["description"],
            "aligned_clos": [],
            "ied_levels": set(),
            "score_targets": [],
            "class_targets": [],
            "student_scores": [],
            "students_met": 0,
        }

    # Index CDIO standard -> aligned CLOs, skills, IEDs, ITUs
    cdio_acc: Dict[str, Dict[str, Any]] = {}

    for co_id, cm in clo_meta.items():
        for g_code in cm["igas"]:
            if g_code not in iga_acc:
                continue
            gb = iga_acc[g_code]
            if co_id not in gb["aligned_clos"]:
                gb["aligned_clos"].append(co_id)
            gb["ied_levels"].add(cm["ied"])
            gb["score_targets"].append(cm["target_score_pct"])
            gb["class_targets"].append(cm["target_class_pass_pct"])

        for std_code in cm["cdio_standards"]:
            std_info = CDIO_STANDARD_BY_CODE.get(std_code)
            if not std_info:
                continue
            sec_id = std_info["section_id"]
            cb = cdio_acc.setdefault(std_code, {
                "code": std_code,
                "section_id": sec_id,
                "section_title": CDIO_SECTION_BY_ID[sec_id]["title"],
                "title": std_info["title"],
                "skills": [],
                "aligned_clos": [],
                "ied_levels": set(),
                "itu_levels": set(),
                "score_targets": [],
                "class_targets": [],
                "student_scores": [],
                "students_met": 0,
            })
            if co_id not in cb["aligned_clos"]:
                cb["aligned_clos"].append(co_id)
            for sk in cm["cdio_skills"].get(std_code, []):
                if sk not in cb["skills"]:
                    cb["skills"].append(sk)
            cb["ied_levels"].add(cm["ied"])
            cb["itu_levels"].add(cm["itu"])
            cb["score_targets"].append(cm["target_score_pct"])
            cb["class_targets"].append(cm["target_class_pass_pct"])

    # Also merge course-level explicit CDIO skills from topics/description if not already on CLO
    course_cdio_fallback = derive_course_cdio_mappings(
        {
            "code": clo_metrics.get("course_code") or "",
            "title": clo_metrics.get("course_title") or "",
            "description": meta.get("course_description") or "",
            "topics": bp.get("learning_plan") or [],
            "pgo_pi": meta.get("pgo_pi") or "",
            "pgo_pi_mappings": meta.get("pgo_pi_mappings") or [],
        },
        program_code=prog_bs,
    )
    for item in course_cdio_fallback:
        std_code = item["code"]
        if std_code in cdio_acc:
            for sk in item.get("skills") or []:
                if sk not in cdio_acc[std_code]["skills"]:
                    cdio_acc[std_code]["skills"].append(sk)

    # Compute per-student breakdown
    student_rows: List[Dict[str, Any]] = []
    for st_m in students_m:
        sid = st_m["student_id"]
        sname = st_m["name"]
        clo_res = st_m.get("clo_results") or {}

        clo_grades: Dict[str, float] = {}
        for co_id in clo_meta:
            cr = clo_res.get(co_id) or {}
            if cr.get("has_scores") and cr.get("clo_final_grade") is not None:
                clo_grades[co_id] = round(float(cr["clo_final_grade"]), 2)

        # Student IGA scores
        iga_scores: Dict[str, float] = {}
        iga_met_cnt = 0
        iga_tot_cnt = 0
        for g_code in IGA_CODES_ORDERED:
            gb = iga_acc[g_code]
            if not gb["aligned_clos"]:
                continue
            vals = [clo_grades[c] for c in gb["aligned_clos"] if c in clo_grades]
            if vals:
                avg_v = round(sum(vals) / len(vals), 2)
                iga_scores[g_code] = avg_v
                tgt_s = round(sum(gb["score_targets"]) / len(gb["score_targets"]), 2) if gb["score_targets"] else 75.0
                gb["student_scores"].append(avg_v)
                iga_tot_cnt += 1
                if avg_v >= tgt_s:
                    gb["students_met"] += 1
                    iga_met_cnt += 1

        # Student CDIO scores
        cdio_scores: Dict[str, float] = {}
        cdio_met_cnt = 0
        cdio_tot_cnt = 0
        for std_meta in CDIO_STANDARDS:
            std_code = std_meta["code"]
            if std_code not in cdio_acc:
                continue
            cb = cdio_acc[std_code]
            vals = [clo_grades[c] for c in cb["aligned_clos"] if c in clo_grades]
            if vals:
                avg_v = round(sum(vals) / len(vals), 2)
                cdio_scores[std_code] = avg_v
                tgt_s = round(sum(cb["score_targets"]) / len(cb["score_targets"]), 2) if cb["score_targets"] else 75.0
                cb["student_scores"].append(avg_v)
                cdio_tot_cnt += 1
                if avg_v >= tgt_s:
                    cb["students_met"] += 1
                    cdio_met_cnt += 1

        iga_avg = round(sum(iga_scores.values()) / len(iga_scores), 2) if iga_scores else 0.0
        cdio_avg = round(sum(cdio_scores.values()) / len(cdio_scores), 2) if cdio_scores else 0.0

        student_rows.append({
            "student_id": sid,
            "student_name": sname,
            "clo_grades": clo_grades,
            "iga_scores": iga_scores,
            "cdio_scores": cdio_scores,
            "iga_avg": iga_avg,
            "cdio_avg": cdio_avg,
            "iga_met_count": iga_met_cnt,
            "iga_total_count": iga_tot_cnt,
            "cdio_met_count": cdio_met_cnt,
            "cdio_total_count": cdio_tot_cnt,
        })

    # Finalize IGA results
    iga_results: List[Dict[str, Any]] = []
    mapped_iga_att_rates: List[float] = []
    iga_mapped_count = 0
    iga_met_count = 0

    for g_code in IGA_CODES_ORDERED:
        gb = iga_acc[g_code]
        is_mapped = len(gb["aligned_clos"]) > 0
        tgt_score = round(sum(gb["score_targets"]) / len(gb["score_targets"]), 2) if gb["score_targets"] else 75.0
        tgt_class = round(sum(gb["class_targets"]) / len(gb["class_targets"]), 2) if gb["class_targets"] else 50.0
        n_eval = len(gb["student_scores"])
        avg_sc = round(sum(gb["student_scores"]) / n_eval, 2) if n_eval > 0 else 0.0
        att_rate = round((gb["students_met"] / n_eval) * 100.0, 1) if n_eval > 0 else 0.0

        if not is_mapped:
            status = "Unmapped"
        elif n_eval == 0:
            status = "No Data"
        elif att_rate >= tgt_class:
            status = "Met"
        else:
            status = "Not Met"

        if is_mapped:
            iga_mapped_count += 1
            if n_eval > 0:
                mapped_iga_att_rates.append(att_rate)
            if status == "Met":
                iga_met_count += 1

        ev_files, ev_missing, ev_status = _collect_outcome_evidence(
            evidence_index,
            "by_iga",
            g_code,
            gb["aligned_clos"],
            prefix_match=False,
        )

        iga_results.append({
            "code": g_code,
            "title": gb["title"],
            "short_label": gb["short_label"],
            "description": gb["description"],
            "aligned_clos": gb["aligned_clos"],
            "ied_levels": sorted(gb["ied_levels"], key=lambda x: IED_ORDER.get(x, 9)),
            "target_score_pct": tgt_score,
            "target_class_pass_pct": tgt_class,
            "avg_score": avg_sc,
            "attainment_rate_pct": att_rate,
            "students_met": gb["students_met"],
            "student_count": n_eval,
            "status": status,
            "evidence_files": ev_files,
            "missing_assessments": ev_missing,
            "evidence_status": ev_status,
        })

    # Finalize CDIO results
    cdio_results: List[Dict[str, Any]] = []
    mapped_cdio_att_rates: List[float] = []
    cdio_mapped_count = 0
    cdio_met_count = 0

    for std_meta in CDIO_STANDARDS:
        std_code = std_meta["code"]
        if std_code not in cdio_acc:
            continue
        cb = cdio_acc[std_code]
        tgt_score = round(sum(cb["score_targets"]) / len(cb["score_targets"]), 2) if cb["score_targets"] else 75.0
        tgt_class = round(sum(cb["class_targets"]) / len(cb["class_targets"]), 2) if cb["class_targets"] else 50.0
        n_eval = len(cb["student_scores"])
        avg_sc = round(sum(cb["student_scores"]) / n_eval, 2) if n_eval > 0 else 0.0
        att_rate = round((cb["students_met"] / n_eval) * 100.0, 1) if n_eval > 0 else 0.0

        if n_eval == 0:
            status = "No Data"
        elif att_rate >= tgt_class:
            status = "Met"
        else:
            status = "Not Met"

        cdio_mapped_count += 1
        if n_eval > 0:
            mapped_cdio_att_rates.append(att_rate)
        if status == "Met":
            cdio_met_count += 1

        ev_files, ev_missing, ev_status = _collect_outcome_evidence(
            evidence_index,
            "by_cdio",
            std_code,
            cb["aligned_clos"],
            prefix_match=True,
        )

        cdio_results.append({
            "code": std_code,
            "section_id": cb["section_id"],
            "section_title": cb["section_title"],
            "title": cb["title"],
            "skills": cb["skills"],
            "aligned_clos": cb["aligned_clos"],
            "ied_levels": sorted(cb["ied_levels"], key=lambda x: IED_ORDER.get(x, 9)),
            "itu_levels": sorted(cb["itu_levels"], key=lambda x: ITU_ORDER.get(x, 9)),
            "target_score_pct": tgt_score,
            "target_class_pass_pct": tgt_class,
            "avg_score": avg_sc,
            "attainment_rate_pct": att_rate,
            "students_met": cb["students_met"],
            "student_count": n_eval,
            "status": status,
            "evidence_files": ev_files,
            "missing_assessments": ev_missing,
            "evidence_status": ev_status,
        })

    # Finalize CDIO Sections (1-4)
    cdio_sections: List[Dict[str, Any]] = []
    for sec in CDIO_SECTIONS:
        sid = sec["section_id"]
        sec_stds = [r for r in cdio_results if r["section_id"] == sid]
        eval_stds = [r for r in sec_stds if r["student_count"] > 0]
        met_stds = [r for r in sec_stds if r["status"] == "Met"]
        sec_avg = round(sum(r["avg_score"] for r in eval_stds) / len(eval_stds), 2) if eval_stds else 0.0
        sec_att = round(sum(r["attainment_rate_pct"] for r in eval_stds) / len(eval_stds), 1) if eval_stds else 0.0
        sec_tgt = round(sum(r["target_class_pass_pct"] for r in eval_stds) / len(eval_stds), 1) if eval_stds else 50.0
        if not sec_stds or not eval_stds:
            sec_status = "No Data"
        elif sec_att >= sec_tgt:
            sec_status = "Met"
        else:
            sec_status = "Not Met"
        sec_ev_files: List[Dict[str, Any]] = []
        sec_seen_files = set()
        sec_ev_missing: List[str] = []
        sec_seen_missing = set()
        for r in sec_stds:
            for u in (r.get("evidence_files") or []):
                uid = str(u.get("upload_id") or "").strip()
                dk = uid or (str(u.get("assessment_key") or ""), str(u.get("filename") or ""), str(u.get("item_id") or ""))
                if dk not in sec_seen_files:
                    sec_seen_files.add(dk)
                    sec_ev_files.append(u)
            for lbl in (r.get("missing_assessments") or []):
                if lbl not in sec_seen_missing:
                    sec_seen_missing.add(lbl)
                    sec_ev_missing.append(lbl)

        cdio_sections.append({
            "section_id": sid,
            "title": sec["title"],
            "avg_score": sec_avg,
            "attainment_rate_pct": sec_att,
            "mapped_standards_count": len(sec_stds),
            "met_standards_count": len(met_stds),
            "status": sec_status,
            "evidence_files": sec_ev_files,
            "missing_assessments": sec_ev_missing,
            "evidence_status": "Evidenced" if sec_ev_files else "No file uploaded yet",
        })

    # CQI Gap Feed (actionable gaps for Not Met IGA & CDIO outcomes)
    cqi_gap_feed: List[Dict[str, Any]] = []
    for item in iga_results:
        if item["status"] == "Not Met" and item["student_count"] > 0:
            gap = round(max(0.0, item["target_class_pass_pct"] - item["attainment_rate_pct"]), 1)
            cqi_gap_feed.append({
                "framework": "IGA",
                "code": item["code"],
                "title": item["title"],
                "aligned_clos": item["aligned_clos"],
                "attainment_rate_pct": item["attainment_rate_pct"],
                "target_pct": item["target_class_pass_pct"],
                "gap_pct": gap,
                "recommendation": (
                    f"Strengthen {', '.join(item['aligned_clos'])} formative drills and rubric scaffolding for "
                    f"{item['code']} ({item['title']}); current attainment ({item['attainment_rate_pct']}%) is "
                    f"{gap}% below the {item['target_class_pass_pct']}% target."
                ),
            })
    for item in cdio_results:
        if item["status"] == "Not Met" and item["student_count"] > 0:
            gap = round(max(0.0, item["target_class_pass_pct"] - item["attainment_rate_pct"]), 1)
            cqi_gap_feed.append({
                "framework": "CDIO",
                "code": item["code"],
                "title": item["title"],
                "aligned_clos": item["aligned_clos"],
                "attainment_rate_pct": item["attainment_rate_pct"],
                "target_pct": item["target_class_pass_pct"],
                "gap_pct": gap,
                "recommendation": (
                    f"Integrate targeted CDIO {item['code']} ({item['title']}) activities in "
                    f"{', '.join(item['aligned_clos'])}; current attainment ({item['attainment_rate_pct']}%) is "
                    f"{gap}% below the {item['target_class_pass_pct']}% target."
                ),
            })
    cqi_gap_feed.sort(key=lambda x: (-x["gap_pct"], x["framework"], x["code"]))

    iga_avg_att = round(sum(mapped_iga_att_rates) / len(mapped_iga_att_rates), 1) if mapped_iga_att_rates else 0.0
    cdio_avg_att = round(sum(mapped_cdio_att_rates) / len(mapped_cdio_att_rates), 1) if mapped_cdio_att_rates else 0.0
    raw_stats = evidence_index.get("stats") if isinstance(evidence_index.get("stats"), dict) else {}
    evidence_summary = {
        "total_slots": int(raw_stats.get("total_slots") or 0),
        "uploaded_slots": int(raw_stats.get("uploaded_slots") or 0),
        "pending_slots": int(raw_stats.get("pending_slots") or 0),
        "completion_pct": float(raw_stats.get("completion_pct") or 0.0),
        "total_files": int(raw_stats.get("total_files") or 0),
    }

    return {
        "course_id": cid,
        "course_code": clo_metrics.get("course_code") or str(course_doc.get("course_code") or "").strip(),
        "course_title": clo_metrics.get("course_title") or str(course_doc.get("course_title") or "").strip(),
        "section": clo_metrics.get("section") or str(course_doc.get("section") or "").strip(),
        "semester_ay": clo_metrics.get("semester_ay") or str(course_doc.get("semester_ay") or "").strip(),
        "program_code": prog_bs,
        "summary": {
            "student_count": len(student_rows),
            "clo_count": len(clo_meta),
            "iga_mapped_count": iga_mapped_count,
            "iga_met_count": iga_met_count,
            "iga_avg_attainment_pct": iga_avg_att,
            "cdio_mapped_count": cdio_mapped_count,
            "cdio_met_count": cdio_met_count,
            "cdio_avg_attainment_pct": cdio_avg_att,
        },
        "evidence_summary": evidence_summary,
        "iga_results": iga_results,
        "cdio_sections": cdio_sections,
        "cdio_results": cdio_results,
        "student_rows": student_rows,
        "cqi_gap_feed": cqi_gap_feed,
    }


# ==============================================================================
# 4. COURSE EXPORT GENERATORS (XLSX & CSV)
# ==============================================================================

def export_course_cdio_iga_xlsx(report: Dict[str, Any]) -> bytes:
    """Builds a 4-sheet openpyxl workbook for a course's CDIO & IGA report."""
    wb = openpyxl.Workbook()

    maroon_fill = PatternFill(start_color="7F1D1D", end_color="7F1D1D", fill_type="solid")
    navy_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
    sub_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
    met_fill = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
    gap_fill = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
    hdr_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    title_font = Font(name="Calibri", size=14, bold=True, color="1E293B")
    bold_font = Font(name="Calibri", size=10, bold=True, color="1E293B")
    body_font = Font(name="Calibri", size=10, color="1E293B")
    thin_side = Side(style="thin", color="CBD5E1")
    border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    def _style_header(ws, row_idx: int, col_count: int, fill=navy_fill) -> None:
        for c in range(1, col_count + 1):
            cell = ws.cell(row=row_idx, column=c)
            cell.fill = fill
            cell.font = hdr_font
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = border

    def _auto_fit(ws, min_w: int = 12, max_w: int = 44) -> None:
        for col in ws.columns:
            col_letter = get_column_letter(col[0].column)
            longest = min_w
            for cell in col:
                val = str(cell.value or "")
                longest = max(longest, min(max_w, len(val) + 4))
            ws.column_dimensions[col_letter].width = longest

    # Sheet 1: Summary
    ws_sum = wb.active
    ws_sum.title = "Summary"
    ws_sum["A1"] = "USeP College of Engineering — CDIO Syllabus 3.0 & IGA Quantification Report"
    ws_sum["A1"].font = title_font
    meta_rows = [
        ("Course Code", report.get("course_code") or ""),
        ("Course Title", report.get("course_title") or ""),
        ("Section", report.get("section") or ""),
        ("Program", report.get("program_code") or ""),
        ("Semester / A.Y.", report.get("semester_ay") or ""),
        ("Students Enrolled", report["summary"]["student_count"]),
        ("Course Learning Outcomes", report["summary"]["clo_count"]),
        ("IGAs Mapped / Met", f"{report['summary']['iga_met_count']} / {report['summary']['iga_mapped_count']}"),
        ("IGA Average Attainment (%)", report["summary"]["iga_avg_attainment_pct"]),
        ("CDIO Standards Mapped / Met", f"{report['summary']['cdio_met_count']} / {report['summary']['cdio_mapped_count']}"),
        ("CDIO Average Attainment (%)", report["summary"]["cdio_avg_attainment_pct"]),
    ]
    r = 3
    for k, v in meta_rows:
        ws_sum.cell(row=r, column=1, value=k).font = bold_font
        ws_sum.cell(row=r, column=1).fill = sub_fill
        ws_sum.cell(row=r, column=1).border = border
        ws_sum.cell(row=r, column=2, value=v).font = body_font
        ws_sum.cell(row=r, column=2).border = border
        r += 1

    r += 1
    ws_sum.cell(row=r, column=1, value="CDIO Section Summary").font = bold_font
    r += 1
    sec_headers = ["Section", "Title", "Mapped Standards", "Met Standards", "Mean Score", "Attainment (%)", "Status"]
    for idx, h in enumerate(sec_headers, 1):
        ws_sum.cell(row=r, column=idx, value=h)
    _style_header(ws_sum, r, len(sec_headers), fill=maroon_fill)
    r += 1
    for sec in report.get("cdio_sections") or []:
        vals = [
            f"Section {sec['section_id']}",
            sec["title"],
            sec["mapped_standards_count"],
            sec["met_standards_count"],
            sec["avg_score"],
            sec["attainment_rate_pct"],
            sec["status"],
        ]
        for idx, val in enumerate(vals, 1):
            c = ws_sum.cell(row=r, column=idx, value=val)
            c.font = body_font
            c.border = border
            if idx == 7:
                c.fill = met_fill if val == "Met" else (gap_fill if val == "Not Met" else sub_fill)
        r += 1

    r += 1
    ws_sum.cell(row=r, column=1, value="CQI Gap Feed (Below Target Outcomes)").font = bold_font
    r += 1
    gap_headers = ["Framework", "Code", "Outcome Title", "Aligned CLOs", "Attainment (%)", "Target (%)", "Gap (%)", "Recommendation"]
    for idx, h in enumerate(gap_headers, 1):
        ws_sum.cell(row=r, column=idx, value=h)
    _style_header(ws_sum, r, len(gap_headers), fill=navy_fill)
    r += 1
    for g in (report.get("cqi_gap_feed") or []):
        vals = [
            g["framework"], g["code"], g["title"], ", ".join(g["aligned_clos"]),
            g["attainment_rate_pct"], g["target_pct"], g["gap_pct"], g["recommendation"],
        ]
        for idx, val in enumerate(vals, 1):
            c = ws_sum.cell(row=r, column=idx, value=val)
            c.font = body_font
            c.border = border
        r += 1
    _auto_fit(ws_sum)

    # Sheet 2: IGA Quantification
    ws_iga = wb.create_sheet(title="IGA Quantification")
    iga_headers = [
        "IGA Code", "Title", "Aligned CLOs", "I-E-D Levels", "Target Score",
        "Target Class Pass (%)", "Mean Score", "Attainment Rate (%)",
        "Students Met", "Students Evaluated", "Status",
    ]
    for idx, h in enumerate(iga_headers, 1):
        ws_iga.cell(row=1, column=idx, value=h)
    _style_header(ws_iga, 1, len(iga_headers), fill=maroon_fill)
    for r_idx, row in enumerate(report.get("iga_results") or [], 2):
        vals = [
            row["code"], row["title"], ", ".join(row["aligned_clos"]),
            ", ".join(row["ied_levels"]), row["target_score_pct"],
            row["target_class_pass_pct"], row["avg_score"], row["attainment_rate_pct"],
            row["students_met"], row["student_count"], row["status"],
        ]
        for c_idx, val in enumerate(vals, 1):
            cell = ws_iga.cell(row=r_idx, column=c_idx, value=val)
            cell.font = body_font
            cell.border = border
            if c_idx == 11:
                cell.fill = met_fill if val == "Met" else (gap_fill if val == "Not Met" else sub_fill)
    _auto_fit(ws_iga)

    # Sheet 3: CDIO Quantification
    ws_cdio = wb.create_sheet(title="CDIO Quantification")
    cdio_headers = [
        "Standard", "Section", "Standard Title", "Specific Skills", "Aligned CLOs",
        "I-E-D", "I-T-U", "Target Score", "Target Class Pass (%)",
        "Mean Score", "Attainment Rate (%)", "Students Met", "Students Evaluated", "Status",
    ]
    for idx, h in enumerate(cdio_headers, 1):
        ws_cdio.cell(row=1, column=idx, value=h)
    _style_header(ws_cdio, 1, len(cdio_headers), fill=navy_fill)
    for r_idx, row in enumerate(report.get("cdio_results") or [], 2):
        vals = [
            row["code"], f"{row['section_id']}. {row['section_title']}", row["title"],
            ", ".join(row["skills"]), ", ".join(row["aligned_clos"]),
            ", ".join(row["ied_levels"]), ", ".join(row["itu_levels"]),
            row["target_score_pct"], row["target_class_pass_pct"],
            row["avg_score"], row["attainment_rate_pct"],
            row["students_met"], row["student_count"], row["status"],
        ]
        for c_idx, val in enumerate(vals, 1):
            cell = ws_cdio.cell(row=r_idx, column=c_idx, value=val)
            cell.font = body_font
            cell.border = border
            if c_idx == 14:
                cell.fill = met_fill if val == "Met" else (gap_fill if val == "Not Met" else sub_fill)
    _auto_fit(ws_cdio)

    # Sheet 4: Student Breakdown
    ws_stu = wb.create_sheet(title="Student Breakdown")
    mapped_igas = [g["code"] for g in (report.get("iga_results") or []) if g["aligned_clos"]]
    mapped_cdios = [c["code"] for c in (report.get("cdio_results") or [])]
    clo_ids_all: List[str] = []
    for sr in (report.get("student_rows") or []):
        for k in (sr.get("clo_grades") or {}):
            if k not in clo_ids_all:
                clo_ids_all.append(k)
    stu_headers = (
        ["Student ID", "Student Name"]
        + clo_ids_all
        + [f"{g}" for g in mapped_igas]
        + ["IGA Avg", "IGA Met"]
        + [f"CDIO {c}" for c in mapped_cdios]
        + ["CDIO Avg", "CDIO Met"]
    )
    for idx, h in enumerate(stu_headers, 1):
        ws_stu.cell(row=1, column=idx, value=h)
    _style_header(ws_stu, 1, len(stu_headers), fill=navy_fill)
    for r_idx, sr in enumerate(report.get("student_rows") or [], 2):
        vals: List[Any] = [sr["student_id"], sr["student_name"]]
        for cid_k in clo_ids_all:
            vals.append(sr["clo_grades"].get(cid_k, ""))
        for g in mapped_igas:
            vals.append(sr["iga_scores"].get(g, ""))
        vals.append(sr["iga_avg"])
        vals.append(f"{sr['iga_met_count']}/{sr['iga_total_count']}")
        for c in mapped_cdios:
            vals.append(sr["cdio_scores"].get(c, ""))
        vals.append(sr["cdio_avg"])
        vals.append(f"{sr['cdio_met_count']}/{sr['cdio_total_count']}")
        for c_idx, val in enumerate(vals, 1):
            cell = ws_stu.cell(row=r_idx, column=c_idx, value=val)
            cell.font = body_font
            cell.border = border
    _auto_fit(ws_stu)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.getvalue()


def export_course_cdio_iga_csv(report: Dict[str, Any]) -> bytes:
    """Builds a clean UTF-8 CSV export containing summary, IGA, CDIO, and student breakdown."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["USeP CDIO Syllabus 3.0 & IGA Quantification Report"])
    writer.writerow(["Course Code", report.get("course_code", ""), "Course Title", report.get("course_title", "")])
    writer.writerow(["Section", report.get("section", ""), "Program", report.get("program_code", ""), "Semester", report.get("semester_ay", "")])
    writer.writerow([
        "Students", report["summary"]["student_count"],
        "CLOs", report["summary"]["clo_count"],
        "IGA Avg Attainment %", report["summary"]["iga_avg_attainment_pct"],
        "CDIO Avg Attainment %", report["summary"]["cdio_avg_attainment_pct"],
    ])
    writer.writerow([])

    writer.writerow(["[IGA Quantification]"])
    writer.writerow(["Code", "Title", "Aligned CLOs", "I-E-D", "Target Score", "Target Pass %", "Mean Score", "Attainment %", "Students Met", "Student Count", "Status"])
    for r in (report.get("iga_results") or []):
        writer.writerow([
            r["code"], r["title"], "; ".join(r["aligned_clos"]), "; ".join(r["ied_levels"]),
            r["target_score_pct"], r["target_class_pass_pct"], r["avg_score"],
            r["attainment_rate_pct"], r["students_met"], r["student_count"], r["status"],
        ])
    writer.writerow([])

    writer.writerow(["[CDIO Syllabus 3.0 Quantification]"])
    writer.writerow(["Code", "Section", "Title", "Skills", "Aligned CLOs", "I-E-D", "I-T-U", "Target Score", "Target Pass %", "Mean Score", "Attainment %", "Students Met", "Student Count", "Status"])
    for r in (report.get("cdio_results") or []):
        writer.writerow([
            r["code"], r["section_id"], r["title"], "; ".join(r["skills"]),
            "; ".join(r["aligned_clos"]), "; ".join(r["ied_levels"]), "; ".join(r["itu_levels"]),
            r["target_score_pct"], r["target_class_pass_pct"], r["avg_score"],
            r["attainment_rate_pct"], r["students_met"], r["student_count"], r["status"],
        ])
    writer.writerow([])

    writer.writerow(["[Student Breakdown]"])
    mapped_igas = [g["code"] for g in (report.get("iga_results") or []) if g["aligned_clos"]]
    mapped_cdios = [c["code"] for c in (report.get("cdio_results") or [])]
    writer.writerow(["Student ID", "Student Name"] + mapped_igas + ["IGA Avg"] + [f"CDIO {c}" for c in mapped_cdios] + ["CDIO Avg"])
    for sr in (report.get("student_rows") or []):
        row = [sr["student_id"], sr["student_name"]]
        for g in mapped_igas:
            row.append(sr["iga_scores"].get(g, ""))
        row.append(sr["iga_avg"])
        for c in mapped_cdios:
            row.append(sr["cdio_scores"].get(c, ""))
        row.append(sr["cdio_avg"])
        writer.writerow(row)

    return ("\ufeff" + buf.getvalue()).encode("utf-8")


# ==============================================================================
# 5. STRICT 3-TIER RBAC SCOPING & AGGREGATED IGA / CDIO DASHBOARD
# ==============================================================================

def _strip_honorific(name: str) -> str:
    s = re.sub(r"^(Engr\.|Dr\.|Prof\.|Dean|Atty\.|Mr\.|Ms\.|Mrs\.)\s*", "", str(name or "").strip(), flags=re.I)
    s = re.sub(r",\s*(Ph\.?D\.?|PECE|PEE|ECE|MS[A-Z]*|M\.?Sc\.?|D\.?Eng\.?)$", "", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip().lower()


def _faculty_handles_course(user: Optional[Dict[str, Any]], doc: Dict[str, Any]) -> bool:
    """Returns True iff user owns, co-authors, created, or is recorded instructor of `doc`."""
    if not user or not isinstance(doc, dict):
        return False
    uname = str(user.get("username") or "").strip().lower()
    if not uname:
        return False

    owner_candidates = {
        str(doc.get(k) or "").strip().lower()
        for k in ("owner", "owner_username", "created_by", "instructor_username", "faculty_username")
        if str(doc.get(k) or "").strip()
    }
    if uname in owner_candidates:
        return True

    authors = courses_store.get_doc_authors(doc)
    author_unames = {str(a.get("username") or "").strip().lower() for a in authors if a.get("username")}
    if uname in author_unames:
        return True

    full_name_clean = _strip_honorific(user.get("full_name") or "")
    if full_name_clean:
        bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
        meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
        instructor_candidates = [
            doc.get("faculty_name"),
            doc.get("instructor"),
            meta.get("faculty_name"),
            meta.get("instructor"),
        ] + [a.get("name") for a in authors]
        for cand in instructor_candidates:
            if cand and _strip_honorific(cand) == full_name_clean:
                return True
    return False


def get_iga_cdio_dashboard_scope(
    user: Optional[Dict[str, Any]],
    requested_program: str = "ALL",
) -> Dict[str, Any]:
    """
    Computes strict 3-tier RBAC scope for IGA & CDIO dashboards:
      1. College Oversight (`qa_head`, `associate_dean`, `dean`, `admin`, `staff`):
         `scope_tier='college'`, `can_select_program=True`, sees all college programs.
      2. Program Head (`program_head`, NOT college oversight):
         `scope_tier='program'`, `can_select_program=False`, locked strictly to assigned `program_codes`.
      3. Pure Faculty:
         `scope_tier='faculty'`, `can_select_program=False`, restricted strictly to handled courses.
    """
    if not user:
        return {
            "username": "",
            "full_name": "Guest",
            "role": "faculty",
            "scope_tier": "faculty",
            "scope_label": "Restricted",
            "role_badge": "Guest",
            "can_select_program": False,
            "locked_program": None,
            "selected_program": "ALL",
            "available_programs": [],
            "allowed_programs_canon": [],
        }

    username = str(user.get("username") or "").strip()
    full_name = str(user.get("full_name") or username).strip()
    base_role = str(user.get("role") or "faculty").strip().lower()
    wf_roles = [str(r).strip().lower() for r in (user.get("workflow_roles") or []) if str(r).strip()]
    merged_roles: Set[str] = {base_role} | set(wf_roles)
    if user.get("is_staff") or user.get("is_pure_staff"):
        merged_roles.add("staff")

    # Determine highest oversight tier
    if "admin" in merged_roles:
        effective_role = "admin"
        scope_tier = "college"
        role_badge = "System Admin"
        scope_label = "College-Wide Oversight (System Admin — All CoE Programs)"
    elif "dean" in merged_roles:
        effective_role = "dean"
        scope_tier = "college"
        role_badge = "College Dean"
        scope_label = "College-Wide Oversight (Dean — All CoE Programs)"
    elif "associate_dean" in merged_roles:
        effective_role = "associate_dean"
        scope_tier = "college"
        role_badge = "Associate Dean"
        scope_label = "College-Wide Oversight (Associate Dean — All CoE Programs)"
    elif "qa_head" in merged_roles:
        effective_role = "qa_head"
        scope_tier = "college"
        role_badge = "College QA Head"
        scope_label = "College-Wide Oversight (QA Head — All CoE Programs)"
    elif "staff" in merged_roles:
        effective_role = "staff"
        scope_tier = "college"
        role_badge = "Academic Staff"
        scope_label = "College-Wide Oversight (Academic Staff — All CoE Programs)"
    elif "program_head" in merged_roles:
        effective_role = "program_head"
        scope_tier = "program"
        raw_progs = [p for p in (user.get("program_codes") or []) if str(p).strip() and str(p).strip() != "*"]
        allowed_canon = []
        for p in raw_progs:
            cp = normalize_program_bs(p)
            if cp != "ALL" and cp not in allowed_canon:
                allowed_canon.append(cp)
        if not allowed_canon:
            allowed_canon = ["BSEE"]
        locked_prog = allowed_canon[0]
        role_badge = f"Program Head ({locked_prog})"
        scope_label = f"Program Head Scope — Locked to {', '.join(allowed_canon)}"
        return {
            "username": username,
            "full_name": full_name,
            "role": effective_role,
            "scope_tier": scope_tier,
            "scope_label": scope_label,
            "role_badge": role_badge,
            "can_select_program": False,
            "locked_program": locked_prog,
            "selected_program": locked_prog,
            "available_programs": [
                {"code": p, "label": PROGRAM_LABEL_BY_CANON.get(p, p)} for p in allowed_canon
            ],
            "allowed_programs_canon": allowed_canon,
        }
    else:
        return {
            "username": username,
            "full_name": full_name,
            "role": "faculty",
            "scope_tier": "faculty",
            "scope_label": f"Faculty Scope ({full_name} — Handled Courses Only)",
            "role_badge": "Faculty",
            "can_select_program": False,
            "locked_program": None,
            "selected_program": "ALL",
            "available_programs": [],
            "allowed_programs_canon": [],
        }

    # College Oversight return
    req_norm = normalize_program_bs(requested_program or "ALL")
    valid_codes = {"ALL"} | {p["code"] for p in PROGRAM_DISPLAY_CATALOG}
    selected_program = req_norm if req_norm in valid_codes else "ALL"
    available_programs = [{"code": "ALL", "label": "All College Programs"}] + [
        {"code": p["code"], "label": p["label"]} for p in PROGRAM_DISPLAY_CATALOG
    ]
    return {
        "username": username,
        "full_name": full_name,
        "role": effective_role,
        "scope_tier": scope_tier,
        "scope_label": scope_label,
        "role_badge": role_badge,
        "can_select_program": True,
        "locked_program": None,
        "selected_program": selected_program,
        "available_programs": available_programs,
        "allowed_programs_canon": ["*"],
    }


def user_can_view_course(user: Optional[Dict[str, Any]], doc: Dict[str, Any]) -> bool:
    """Verifies whether `user` can view course CDIO/IGA reports."""
    if not user or not isinstance(doc, dict):
        return False
    if str(user.get("role") or "").strip().lower() == "student":
        return False
    scope = get_iga_cdio_dashboard_scope(user)
    if scope["scope_tier"] == "college":
        return True
    if _faculty_handles_course(user, doc):
        return True
    if scope["scope_tier"] == "program":
        bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
        meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
        raw_progs = meta.get("programs") or [meta.get("program_code") or doc.get("program_code") or "EE"]
        c_progs = {normalize_program_bs(p) for p in raw_progs if str(p).strip()} or {"BSEE"}
        return bool(c_progs & set(scope.get("allowed_programs_canon") or []))
    return False


def _collect_dashboard_courses(user: Dict[str, Any], scope: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Collects RBAC-filtered course documents for the IGA & CDIO dashboard."""
    docs_by_id: Dict[str, Dict[str, Any]] = {}

    # Always inspect workflow courses (also respects unittest patches on list_all_workflow_courses)
    for entry in (courses_store.list_all_workflow_courses() or []):
        doc = entry.get("doc_raw") if isinstance(entry, dict) else None
        if isinstance(doc, dict) and doc.get("id"):
            docs_by_id[str(doc["id"])] = doc

    # For faculty, also merge courses_store.list_courses in case a workspace course isn't in workflow list
    if scope["scope_tier"] == "faculty":
        try:
            summ_res = courses_store.list_courses(scope["username"], scope["full_name"])
            for s in (summ_res.get("courses") or []):
                cid = str(s.get("id") or "")
                if cid and cid not in docs_by_id:
                    found = courses_store.find_course(cid)
                    if found:
                        docs_by_id[cid] = found
        except Exception:
            pass

    selected_prog = scope.get("selected_program") or "ALL"
    allowed_canon = set(scope.get("allowed_programs_canon") or [])
    filtered: List[Dict[str, Any]] = []

    for cid, doc in docs_by_id.items():
        bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
        meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
        raw_progs = meta.get("programs") or [meta.get("program_code") or doc.get("program_code") or "EE"]
        c_progs = {normalize_program_bs(p) for p in raw_progs if str(p).strip()} or {"BSEE"}

        if scope["scope_tier"] == "faculty":
            if not _faculty_handles_course(user, doc):
                continue
        elif scope["scope_tier"] == "program":
            if not (c_progs & allowed_canon):
                continue
        else:
            # college
            if selected_prog != "ALL" and selected_prog not in c_progs:
                continue

        filtered.append(doc)

    return filtered


def build_iga_cdio_dashboard(
    user: Optional[Dict[str, Any]],
    program_filter: str = "ALL",
    course_filter: str = "ALL",
) -> Dict[str, Any]:
    """
    Aggregates College-Wide, Program-Head, or Faculty-Scoped IGA & CDIO Attainment Dashboards.
    """
    scope = get_iga_cdio_dashboard_scope(user, requested_program=program_filter)
    scoped_docs = _collect_dashboard_courses(user or {}, scope)

    course_flt = str(course_filter or "ALL").strip()
    if course_flt and course_flt.upper() != "ALL":
        scoped_docs = [d for d in scoped_docs if str(d.get("id") or "") == course_flt]

    accdb_lookup = pgo_assessment._build_accdb_course_lookup()

    # Accumulators
    iga_agg: Dict[str, Dict[str, Any]] = {
        g["code"]: {
            "code": g["code"],
            "title": g["title"],
            "short_label": g["short_label"],
            "weighted_score_sum": 0.0,
            "students_met": 0,
            "student_count": 0,
            "course_count": 0,
            "target_pct_sum": 0.0,
            "ied_counts": {"I": 0, "E": 0, "D": 0},
        }
        for g in NEW_USEP_IGAS
    }

    cdio_std_agg: Dict[str, Dict[str, Any]] = {
        s["code"]: {
            "code": s["code"],
            "section_id": s["section_id"],
            "title": s["title"],
            "weighted_score_sum": 0.0,
            "students_met": 0,
            "student_count": 0,
            "course_count": 0,
            "target_pct_sum": 0.0,
            "ied_counts": {"I": 0, "E": 0, "D": 0},
            "itu_counts": {"I": 0, "T": 0, "U": 0},
        }
        for s in CDIO_STANDARDS
    }

    cdio_sec_agg: Dict[str, Dict[str, Any]] = {
        sec["section_id"]: {
            "section_id": sec["section_id"],
            "title": sec["title"],
            "short_title": sec["short_title"],
            "weighted_score_sum": 0.0,
            "students_met": 0,
            "student_count": 0,
            "course_ids": set(),
            "target_pct_sum": 0.0,
            "target_pct_n": 0,
            "itu_counts": {"I": 0, "T": 0, "U": 0},
        }
        for sec in CDIO_SECTIONS
    }

    iga_course_contributions: List[Dict[str, Any]] = []
    cdio_course_contributions: List[Dict[str, Any]] = []
    unique_eval_students: Set[str] = set()
    courses_evaluated = 0

    for doc in scoped_docs:
        rep = compute_course_cdio_iga_report(doc, accdb_lookup=accdb_lookup)
        cid = rep["course_id"]
        bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
        meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
        instructor = str(
            meta.get("faculty_name")
            or doc.get("faculty_name")
            or doc.get("instructor")
            or doc.get("owner")
            or ""
        ).strip()

        evaluated_students_in_course = [
            sr for sr in rep["student_rows"]
            if sr["iga_total_count"] > 0 or sr["cdio_total_count"] > 0
        ]
        n_eval_course = len(evaluated_students_in_course)
        if n_eval_course > 0:
            courses_evaluated += 1
            for sr in evaluated_students_in_course:
                unique_eval_students.add(str(sr["student_id"]))

        # IGA course contribution
        course_iga_scores: Dict[str, float] = {}
        course_ieds: Set[str] = set()
        for ir in rep["iga_results"]:
            if not ir["aligned_clos"]:
                continue
            gb = iga_agg[ir["code"]]
            gb["course_count"] += 1
            gb["target_pct_sum"] += ir["target_class_pass_pct"]
            for ied in ir["ied_levels"]:
                if ied in gb["ied_counts"]:
                    gb["ied_counts"][ied] += 1
                course_ieds.add(ied)
            if ir["student_count"] > 0:
                gb["weighted_score_sum"] += ir["avg_score"] * ir["student_count"]
                gb["students_met"] += ir["students_met"]
                gb["student_count"] += ir["student_count"]
                course_iga_scores[ir["code"]] = ir["avg_score"]

        iga_course_contributions.append({
            "course_id": cid,
            "course_code": rep["course_code"],
            "course_title": rep["course_title"],
            "section": rep["section"],
            "program_code": rep["program_code"],
            "instructor": instructor,
            "student_count": n_eval_course,
            "avg_attainment_pct": rep["summary"]["iga_avg_attainment_pct"],
            "iga_scores": course_iga_scores,
            "ied_levels": sorted(course_ieds, key=lambda x: IED_ORDER.get(x, 9)),
        })

        # CDIO course contribution
        course_cdio_codes: List[str] = []
        for cr in rep["cdio_results"]:
            sb = cdio_std_agg[cr["code"]]
            sb["course_count"] += 1
            sb["target_pct_sum"] += cr["target_class_pass_pct"]
            course_cdio_codes.append(cr["code"])
            sec_b = cdio_sec_agg[cr["section_id"]]
            sec_b["course_ids"].add(cid)
            for ied in cr["ied_levels"]:
                if ied in sb["ied_counts"]:
                    sb["ied_counts"][ied] += 1
            for itu in cr["itu_levels"]:
                if itu in sb["itu_counts"]:
                    sb["itu_counts"][itu] += 1
                if itu in sec_b["itu_counts"]:
                    sec_b["itu_counts"][itu] += 1
            if cr["student_count"] > 0:
                sb["weighted_score_sum"] += cr["avg_score"] * cr["student_count"]
                sb["students_met"] += cr["students_met"]
                sb["student_count"] += cr["student_count"]
                sec_b["weighted_score_sum"] += cr["avg_score"] * cr["student_count"]
                sec_b["students_met"] += cr["students_met"]
                sec_b["student_count"] += cr["student_count"]
                sec_b["target_pct_sum"] += cr["target_class_pass_pct"]
                sec_b["target_pct_n"] += 1

        sec_scores_map: Dict[str, float] = {}
        sec_avg_vals: List[float] = []
        for sr_sec in rep["cdio_sections"]:
            if sr_sec["mapped_standards_count"] > 0 and n_eval_course > 0:
                sec_scores_map[sr_sec["section_id"]] = sr_sec["avg_score"]
                sec_avg_vals.append(sr_sec["avg_score"])

        cdio_course_contributions.append({
            "course_id": cid,
            "course_code": rep["course_code"],
            "course_title": rep["course_title"],
            "section": rep["section"],
            "program_code": rep["program_code"],
            "instructor": instructor,
            "student_count": n_eval_course,
            "avg_score": round(sum(sec_avg_vals) / len(sec_avg_vals), 2) if sec_avg_vals else 0.0,
            "avg_attainment_pct": rep["summary"]["cdio_avg_attainment_pct"],
            "section_scores": sec_scores_map,
            "cdio_codes": course_cdio_codes,
        })

    # Finalize IGA Dashboard payload
    iga_domains_out: List[Dict[str, Any]] = []
    iga_eval_rates: List[float] = []
    iga_eval_scores: List[float] = []
    iga_met_domains = 0
    for g in NEW_USEP_IGAS:
        gb = iga_agg[g["code"]]
        sc_cnt = gb["student_count"]
        tgt_pct = round(gb["target_pct_sum"] / gb["course_count"], 1) if gb["course_count"] > 0 else 50.0
        avg_sc = round(gb["weighted_score_sum"] / sc_cnt, 2) if sc_cnt > 0 else 0.0
        att_pct = round((gb["students_met"] / sc_cnt) * 100.0, 1) if sc_cnt > 0 else 0.0
        if sc_cnt == 0:
            status = "No Data"
        elif att_pct >= tgt_pct:
            status = "Met"
            iga_met_domains += 1
        else:
            status = "Not Met"
        if sc_cnt > 0:
            iga_eval_rates.append(att_pct)
            iga_eval_scores.append(avg_sc)
        iga_domains_out.append({
            "code": gb["code"],
            "title": gb["title"],
            "short_label": gb["short_label"],
            "avg_score": avg_sc,
            "attainment_rate_pct": att_pct,
            "target_pct": tgt_pct,
            "status": status,
            "course_count": gb["course_count"],
            "student_count": sc_cnt,
            "ied_counts": gb["ied_counts"],
        })

    # Finalize CDIO Sections & Standards payloads
    cdio_sections_out: List[Dict[str, Any]] = []
    for sec in CDIO_SECTIONS:
        sb = cdio_sec_agg[sec["section_id"]]
        sc_cnt = sb["student_count"]
        tgt_pct = round(sb["target_pct_sum"] / sb["target_pct_n"], 1) if sb["target_pct_n"] > 0 else 50.0
        avg_sc = round(sb["weighted_score_sum"] / sc_cnt, 2) if sc_cnt > 0 else 0.0
        att_pct = round((sb["students_met"] / sc_cnt) * 100.0, 1) if sc_cnt > 0 else 0.0
        if sc_cnt == 0:
            status = "No Data"
        elif att_pct >= tgt_pct:
            status = "Met"
        else:
            status = "Not Met"
        cdio_sections_out.append({
            "section_id": sb["section_id"],
            "title": sb["title"],
            "short_title": sb["short_title"],
            "avg_score": avg_sc,
            "attainment_rate_pct": att_pct,
            "target_pct": tgt_pct,
            "status": status,
            "course_count": len(sb["course_ids"]),
            "student_count": sc_cnt,
            "itu_counts": sb["itu_counts"],
        })

    cdio_standards_out: List[Dict[str, Any]] = []
    cdio_eval_rates: List[float] = []
    cdio_eval_scores: List[float] = []
    cdio_mapped_stds = 0
    cdio_met_stds = 0
    for std_meta in CDIO_STANDARDS:
        sb = cdio_std_agg[std_meta["code"]]
        sc_cnt = sb["student_count"]
        tgt_pct = round(sb["target_pct_sum"] / sb["course_count"], 1) if sb["course_count"] > 0 else 50.0
        avg_sc = round(sb["weighted_score_sum"] / sc_cnt, 2) if sc_cnt > 0 else 0.0
        att_pct = round((sb["students_met"] / sc_cnt) * 100.0, 1) if sc_cnt > 0 else 0.0
        if sb["course_count"] > 0:
            cdio_mapped_stds += 1
        if sc_cnt == 0:
            status = "No Data"
        elif att_pct >= tgt_pct:
            status = "Met"
            cdio_met_stds += 1
        else:
            status = "Not Met"
        if sc_cnt > 0:
            cdio_eval_rates.append(att_pct)
            cdio_eval_scores.append(avg_sc)
        cdio_standards_out.append({
            "code": sb["code"],
            "section_id": sb["section_id"],
            "title": sb["title"],
            "avg_score": avg_sc,
            "attainment_rate_pct": att_pct,
            "target_pct": tgt_pct,
            "status": status,
            "course_count": sb["course_count"],
            "student_count": sc_cnt,
            "ied_counts": sb["ied_counts"],
            "itu_counts": sb["itu_counts"],
        })

    public_rbac = {k: v for k, v in scope.items() if k != "allowed_programs_canon"}

    return {
        "rbac": public_rbac,
        "iga_dashboard": {
            "kpis": {
                "overall_attainment_pct": round(sum(iga_eval_rates) / len(iga_eval_rates), 1) if iga_eval_rates else 0.0,
                "overall_avg_score": round(sum(iga_eval_scores) / len(iga_eval_scores), 2) if iga_eval_scores else 0.0,
                "met_count": iga_met_domains,
                "total_domains": len(NEW_USEP_IGAS),
                "courses_evaluated": courses_evaluated,
                "students_evaluated": len(unique_eval_students),
                "target_pct": 50.0,
            },
            "domains": iga_domains_out,
            "course_contributions": iga_course_contributions,
        },
        "cdio_dashboard": {
            "kpis": {
                "overall_attainment_pct": round(sum(cdio_eval_rates) / len(cdio_eval_rates), 1) if cdio_eval_rates else 0.0,
                "overall_avg_score": round(sum(cdio_eval_scores) / len(cdio_eval_scores), 2) if cdio_eval_scores else 0.0,
                "met_standards_count": cdio_met_stds,
                "mapped_standards_count": cdio_mapped_stds,
                "courses_evaluated": courses_evaluated,
                "students_evaluated": len(unique_eval_students),
                "target_pct": 50.0,
            },
            "sections": cdio_sections_out,
            "standards": cdio_standards_out,
            "course_contributions": cdio_course_contributions,
        },
    }
