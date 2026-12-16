"""
Direct Curriculum Data Access Layer for PGO-PI-IGA.accdb (Microsoft Access).
Provides authoritative curriculum data for Bachelor of Science in Electrical Engineering (BSEE):
  - Course Codes & Titles
  - Authoritative Course Descriptions
  - Lecture, Lab, and Total Units / Hours
  - Pre-requisites and Co-requisites
  - PGO-PI-IGA (IED) Alignment Mappings

All queries use direct SQL through pyodbc with graceful caching and fallback.
"""

import os
import re
import io
import csv
import copy
import json
import shutil
import logging
import subprocess
import threading
from typing import Dict, List, Any, Optional, Tuple, Set

import time_utils

logger = logging.getLogger(__name__)
_ACCDB_LOCK = threading.RLock()

try:
    import config
    ACCDB_PATH = config.ACCDB_PATH
    CONN_STR = config.ACCDB_CONN_STR
    BUNDLE_PATH = getattr(config, "ACCDB_BUNDLE_PATH", os.path.join(config.DATA_DIR, "accdb_curriculum_bundle.json"))
except Exception:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    ACCDB_PATH = os.environ.get("ACCDB_PATH", os.path.join(BASE_DIR, "prospectus", "PGO-PI-IGA.accdb"))
    CONN_STR = os.environ.get(
        "ACCDB_CONN_STR",
        f"DRIVER={{Microsoft Access Driver (*.mdb, *.accdb)}};DBQ={ACCDB_PATH};"
    )
    BUNDLE_PATH = os.environ.get(
        "ACCDB_BUNDLE_PATH", os.path.join(BASE_DIR, "data", "accdb_curriculum_bundle.json")
    )

_CACHED_BSEE_COURSES: Optional[List[Dict[str, Any]]] = None
_CACHED_PGO_PI_TREE: Optional[List[Dict[str, Any]]] = None
_CACHED_IGAS: Optional[List[Dict[str, str]]] = None
_CACHED_PGO_PI_IGA: Optional[Dict[str, List[str]]] = None
_CACHED_CLOUD_BUNDLE: Optional[Dict[str, Any]] = None

_ACCDB_TABLES = (
    "PGO",
    "PI",
    "IGA",
    "PGO_PI_IGA",
    "IED",
    "Courses_EE",
    "Course_PI",
    "Prereq_Coreq",
    "Semester",
)


def _safe_int(val: Any, default: int = 0) -> int:
    if val is None or val == "":
        return default
    try:
        return int(float(str(val).strip()))
    except (ValueError, TypeError):
        return default


def _normalize_course_code(code: Any) -> str:
    return re.sub(r"\s+", " ", str(code or "")).strip().upper()


def _normalize_pi_id(pi_id: Any) -> str:
    return str(pi_id or "").strip().rstrip(".").lower()


def _normalize_iga_tokens(igas: Any) -> List[str]:
    if not igas:
        return []
    if isinstance(igas, (list, tuple, set)):
        raw_items = [str(x).strip() for x in igas]
    else:
        raw_items = [x.strip() for x in re.split(r"[,;/]+", str(igas))]
    tokens: List[str] = []
    for tok in raw_items:
        up = tok.upper()
        if up and up not in tokens:
            tokens.append(up)
    return sorted(tokens)


def _use_firebase_mode() -> bool:
    try:
        return bool(getattr(config, "USE_FIREBASE", False))
    except Exception:
        return os.environ.get("USE_FIREBASE", "false").lower() in ("true", "1", "yes")


def _load_cloud_curriculum_bundle() -> Optional[Dict[str, Any]]:
    """Loads portable exported .accdb replica from Firestore (if USE_FIREBASE) or bundled JSON."""
    global _CACHED_CLOUD_BUNDLE
    with _ACCDB_LOCK:
        if _CACHED_CLOUD_BUNDLE is not None:
            return _CACHED_CLOUD_BUNDLE
        try:
            use_fb = bool(getattr(config, "USE_FIREBASE", False))
        except Exception:
            use_fb = os.environ.get("USE_FIREBASE", "false").lower() in ("true", "1", "yes")
        if use_fb:
            try:
                import firebase_persistence
                fs_bundle = firebase_persistence.load_curriculum_bundle()
                if isinstance(fs_bundle, dict) and (fs_bundle.get("courses") or fs_bundle.get("pgo_pi_tree")):
                    _CACHED_CLOUD_BUNDLE = fs_bundle
                    return _CACHED_CLOUD_BUNDLE
            except Exception as exc:
                logger.debug("Firestore curriculum_master fallback to JSON bundle: %s", exc)
        if BUNDLE_PATH and os.path.exists(BUNDLE_PATH):
            try:
                with open(BUNDLE_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and (data.get("courses") or data.get("pgo_pi_tree")):
                    _CACHED_CLOUD_BUNDLE = data
                    return _CACHED_CLOUD_BUNDLE
            except Exception as exc:
                logger.warning("Could not read bundled curriculum JSON %s: %s", BUNDLE_PATH, exc)
        return None

# Authoritative BSEE PGO and Performance Indicator hierarchy fallback
FALLBACK_PGO_PI_TREE: List[Dict[str, Any]] = [
  {
    "pgo_id": "a",
    "label": "PGO A: Engineering Rigor & Foundational Competence",
    "keyword": "Engineering Rigor & Foundational Competence",
    "description": "Apply knowledge of mathematics and sciences to solve engineering problems",
    "pis": [
      {
        "pi_id": "a.1",
        "pgo_id": "a",
        "description": "Apply math and science to analyze technical systems",
        "label": "a.1: Apply math and science to analyze technical systems"
      },
      {
        "pi_id": "a.2",
        "pgo_id": "a",
        "description": "Apply principles in chemical sciences to solve engineering problems",
        "label": "a.2: Apply principles in chemical sciences to solve engineering problems"
      },
      {
        "pi_id": "a.3",
        "pgo_id": "a",
        "description": "Apply principles in physical sciences to solve engineering problems",
        "label": "a.3: Apply principles in physical sciences to solve engineering problems"
      }
    ]
  },
  {
    "pgo_id": "b",
    "label": "PGO B: Impactful Research & Empirical Investigation",
    "keyword": "Impactful Research & Empirical Investigation",
    "description": "Design and conduct experiments, as well as to analyze and interpret data",
    "pis": [
      {
        "pi_id": "b.1",
        "pgo_id": "b",
        "description": "Perform laboratory experiments as prescribed by standard procedures.",
        "label": "b.1: Perform laboratory experiments as prescribed by standard procedures."
      },
      {
        "pi_id": "b.2",
        "pgo_id": "b",
        "description": "Design an experiment to achieve a specific objective.",
        "label": "b.2: Design an experiment to achieve a specific objective."
      }
    ]
  },
  {
    "pgo_id": "c",
    "label": "PGO C: Sustainable Systems Innovation",
    "keyword": "Sustainable Systems Innovation",
    "description": "Design a system, component, or process to meet desired needs within realistic constraints such as economic, environmental, social, political, ethical, health and safety, manufacturability, and sustainability, in accordance with standards.",
    "pis": [
      {
        "pi_id": "c.1",
        "pgo_id": "c",
        "description": "Develop an engineering solution that have various constraints as factors",
        "label": "c.1: Develop an engineering solution that have various constraints as factors"
      },
      {
        "pi_id": "c.2",
        "pgo_id": "c",
        "description": "Design a system or process based on various constraints",
        "label": "c.2: Design a system or process based on various constraints"
      }
    ]
  },
  {
    "pgo_id": "d",
    "label": "PGO D: Inclusive Collaboration & Team Dynamics",
    "keyword": "Inclusive Collaboration & Team Dynamics",
    "description": "Function on multidisciplinary teams",
    "pis": [
      {
        "pi_id": "d.1",
        "pgo_id": "d",
        "description": "Shows tact in dealing with people he/she comes in contact with.",
        "label": "d.1: Shows tact in dealing with people he/she comes in contact with."
      },
      {
        "pi_id": "d.2",
        "pgo_id": "d",
        "description": "Capable of learning from and listening to co-members.",
        "label": "d.2: Capable of learning from and listening to co-members."
      },
      {
        "pi_id": "d.3",
        "pgo_id": "d",
        "description": "Shows respect and courtesy in dealing with peers and superiors.",
        "label": "d.3: Shows respect and courtesy in dealing with peers and superiors."
      }
    ]
  },
  {
    "pgo_id": "e",
    "label": "PGO E: Critical Analysis & Complex Problem Solving",
    "keyword": "Critical Analysis & Complex Problem Solving",
    "description": "Identify, formulate, and solve engineering problems",
    "pis": [
      {
        "pi_id": "e.1",
        "pgo_id": "e",
        "description": "Interpret statement problems into mathematical expressions.",
        "label": "e.1: Interpret statement problems into mathematical expressions."
      },
      {
        "pi_id": "e.2",
        "pgo_id": "e",
        "description": "Apply concepts, theories, and principles in solving engineering problem(s).",
        "label": "e.2: Apply concepts, theories, and principles in solving engineering problem(s)."
      },
      {
        "pi_id": "e.3",
        "pgo_id": "e",
        "description": "Solve specific engineering problem related to discipline.",
        "label": "e.3: Solve specific engineering problem related to discipline."
      }
    ]
  },
  {
    "pgo_id": "f",
    "label": "PGO F: Conscience-Guided Ethics & Accountability",
    "keyword": "Conscience-Guided Ethics & Accountability",
    "description": "Understand professional, social, and ethical responsibility",
    "pis": [
      {
        "pi_id": "f.1",
        "pgo_id": "f",
        "description": "Internalizes the professional code of ethics for specific discipline.",
        "label": "f.1: Internalizes the professional code of ethics for specific discipline."
      },
      {
        "pi_id": "f.2",
        "pgo_id": "f",
        "description": "Applies the principles of professional ethical standard and social responsibility to actual practice.",
        "label": "f.2: Applies the principles of professional ethical standard and social responsibility to actual practice."
      }
    ]
  },
  {
    "pgo_id": "g",
    "label": "PGO G: Global Technical Communication",
    "keyword": "Global Technical Communication",
    "description": "Communicate effectively",
    "pis": [
      {
        "pi_id": "g.1",
        "pgo_id": "g",
        "description": "Articulate the convention and style in oral communication that conveys complete thought and information.",
        "label": "g.1: Articulate the convention and style in oral communication that conveys complete thought and information."
      },
      {
        "pi_id": "g.2",
        "pgo_id": "g",
        "description": "Articulate the convention and style in written communication that conveys complete thought and information.",
        "label": "g.2: Articulate the convention and style in written communication that conveys complete thought and information."
      },
      {
        "pi_id": "g.3",
        "pgo_id": "g",
        "description": "Demonstrate proficiency in using graphs, tables, drawings, symbols, etc. applicable in the discipline.",
        "label": "g.3: Demonstrate proficiency in using graphs, tables, drawings, symbols, etc. applicable in the discipline."
      }
    ]
  },
  {
    "pgo_id": "h",
    "label": "PGO H: Community Transformation & Sustainability",
    "keyword": "Community Transformation & Sustainability",
    "description": "Understand the impact of engineering solutions in a global, economic, environmental, & societal context through broad education",
    "pis": [
      {
        "pi_id": "h.1",
        "pgo_id": "h",
        "description": "Relate engineering solutions to global, economic, environmental, and societal context.",
        "label": "h.1: Relate engineering solutions to global, economic, environmental, and societal context."
      },
      {
        "pi_id": "h.2",
        "pgo_id": "h",
        "description": "Describe engineering solutions in application to global, economic, environmental, and societal context.",
        "label": "h.2: Describe engineering solutions in application to global, economic, environmental, and societal context."
      }
    ]
  },
  {
    "pgo_id": "i",
    "label": "PGO I: Continuous Learning & Adaptive Growth",
    "keyword": "Continuous Learning & Adaptive Growth",
    "description": "Recognize the need for, and an ability to engage in life-long learning",
    "pis": [
      {
        "pi_id": "i.1",
        "pgo_id": "i",
        "description": "Demonstrate ability to learn independently.",
        "label": "i.1: Demonstrate ability to learn independently."
      },
      {
        "pi_id": "i.2",
        "pgo_id": "i",
        "description": "Shows appreciation and understanding of the engineering profession.",
        "label": "i.2: Shows appreciation and understanding of the engineering profession."
      },
      {
        "pi_id": "i.3",
        "pgo_id": "i",
        "description": "Understand the linkage or connection between his/her task to previous, intervening, and subsequent tasks.",
        "label": "i.3: Understand the linkage or connection between his/her task to previous, intervening, and subsequent tasks."
      }
    ]
  },
  {
    "pgo_id": "j",
    "label": "PGO J: Proactive Social Awareness",
    "keyword": "Proactive Social Awareness",
    "description": "Apply knowledge of contemporary issues",
    "pis": [
      {
        "pi_id": "j.1",
        "pgo_id": "j",
        "description": "Identify the socio-economic, political, and environmental issues related to the practice of engineering.",
        "label": "j.1: Identify the socio-economic, political, and environmental issues related to the practice of engineering."
      },
      {
        "pi_id": "j.2",
        "pgo_id": "j",
        "description": "Explain the possible impact of technology to local, national, and international issues.",
        "label": "j.2: Explain the possible impact of technology to local, national, and international issues."
      },
      {
        "pi_id": "j.3",
        "pgo_id": "j",
        "description": "Shows leadership skills in managing a multidisciplinary group.",
        "label": "j.3: Shows leadership skills in managing a multidisciplinary group."
      }
    ]
  },
  {
    "pgo_id": "k",
    "label": "PGO K: Modern Tool Mastery & Digital Innovation",
    "keyword": "Modern Tool Mastery & Digital Innovation",
    "description": "Use techniques, skills, and modern engineering tools necessary for engineering practice",
    "pis": [
      {
        "pi_id": "k.1",
        "pgo_id": "k",
        "description": "Handles the details of the work assigned to him/her",
        "label": "k.1: Handles the details of the work assigned to him/her"
      },
      {
        "pi_id": "k.2",
        "pgo_id": "k",
        "description": "Demonstrate the ability to operate the equipment needed in the engineering practice",
        "label": "k.2: Demonstrate the ability to operate the equipment needed in the engineering practice"
      },
      {
        "pi_id": "k.3",
        "pgo_id": "k",
        "description": "Use modern technology in performing engineering practice",
        "label": "k.3: Use modern technology in performing engineering practice"
      }
    ]
  },
  {
    "pgo_id": "l",
    "label": "PGO L: Transformative Leadership & Project Management",
    "keyword": "Transformative Leadership & Project Management",
    "description": "Apply knowledge of engineering and management principles as a member and leader in team, and to manage projects and in multidisciplinary environments",
    "pis": [
      {
        "pi_id": "l.1",
        "pgo_id": "l",
        "description": "Capable of learning from and listening to co-members.",
        "label": "l.1: Capable of learning from and listening to co-members."
      },
      {
        "pi_id": "l.2",
        "pgo_id": "l",
        "description": "Shows leadership skills in managing a multidisciplinary group.",
        "label": "l.2: Shows leadership skills in managing a multidisciplinary group."
      },
      {
        "pi_id": "l.3",
        "pgo_id": "l",
        "description": "Participates in discussions and comes up with sound suggestions to problems",
        "label": "l.3: Participates in discussions and comes up with sound suggestions to problems"
      }
    ]
  },
  {
    "pgo_id": "m",
    "label": "PGO M: Specialized Global Competence",
    "keyword": "Specialized Global Competence",
    "description": "Understand at least one specialized field of electrical engineering practice",
    "pis": [
      {
        "pi_id": "m.1",
        "pgo_id": "m",
        "description": "Demonstrate leadership and team management in a multidisciplinary group.",
        "label": "m.1: Demonstrate leadership and team management in a multidisciplinary group."
      },
      {
        "pi_id": "m.2",
        "pgo_id": "m",
        "description": "Capable of learning from and listening to co-members",
        "label": "m.2: Capable of learning from and listening to co-members"
      },
      {
        "pi_id": "m.3",
        "pgo_id": "m",
        "description": "Apply designed system to process to solve engineering problems.",
        "label": "m.3: Apply designed system to process to solve engineering problems."
      }
    ]
  }
]


def _tables_from_bundle(bundle: Optional[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """Reconstructs raw ACCDB-shaped tables from a portable JSON/Firestore bundle or static fallback."""
    if not isinstance(bundle, dict):
        bundle = {}
    tree = bundle.get("pgo_pi_tree") or FALLBACK_PGO_PI_TREE
    courses = bundle.get("courses")
    if not courses:
        try:
            from program_catalogs.courses_ee import BSEE_COURSES
            courses = BSEE_COURSES
        except Exception:
            courses = []

    pgo_rows: List[Dict[str, Any]] = []
    pi_rows: List[Dict[str, Any]] = []
    for p_idx, p in enumerate(tree, start=1):
        p_id = str(p.get("pgo_id") or p.get("pgo") or "").strip().lower()
        if not p_id:
            continue
        pgo_rows.append({
            "ID": p_idx,
            "PGO ID": p_id,
            "PGO Keyword": str(p.get("keyword") or "").strip(),
            "PGO Description": str(p.get("description") or "").strip(),
        })
        for pi in p.get("pis", []):
            pi_id = _normalize_pi_id(pi.get("pi_id") or pi.get("pi"))
            if not pi_id:
                continue
            pi_rows.append({
                "ID": len(pi_rows) + 1,
                "PGO ID": p_id,
                "PI ID": f"{pi_id}.",
                "PI Description": str(pi.get("description") or "").strip(),
            })

    iga_rows: List[Dict[str, Any]] = []
    for i_idx, iga in enumerate(bundle.get("igas") or [], start=1):
        iga_id = str(iga.get("iga_id") or "").strip()
        if not iga_id:
            continue
        iga_rows.append({
            "ID": i_idx,
            "IGA ID": iga_id,
            "IGA Keywords": str(iga.get("keyword") or "").strip(),
            "IGA Description": str(iga.get("description") or "").strip(),
        })

    pgo_pi_iga_map: Dict[str, List[str]] = {}
    raw_map = bundle.get("pgo_pi_iga")
    if isinstance(raw_map, dict):
        for k, v in raw_map.items():
            clean_pi = _normalize_pi_id(k)
            if clean_pi:
                pgo_pi_iga_map[clean_pi] = _normalize_iga_tokens(v)

    year_rev = {"First Year": 1, "Second Year": 2, "Third Year": 3, "Fourth Year": 4}
    sem_rev = {"1st Semester": 1, "2nd Semester": 2}
    courses_ee_rows: List[Dict[str, Any]] = []
    course_pi_rows: List[Dict[str, Any]] = []
    prereq_coreq_rows: List[Dict[str, Any]] = []

    for c_idx, c in enumerate(courses, start=1):
        code = str(c.get("code") or "").strip()
        if not code:
            continue
        yr = year_rev.get(str(c.get("year_level") or ""), 1)
        sem = sem_rev.get(str(c.get("semester") or ""), 1)
        courses_ee_rows.append({
            "ID": c_idx,
            "Course Code": code,
            "Course Title": str(c.get("title") or "").strip(),
            "Course Description": str(c.get("description") or "").strip(),
            "Lecture Units": _safe_int(c.get("lecture_units"), 0),
            "Laboratory Units": _safe_int(c.get("lab_units"), 0),
            "Year Level": yr,
            "Semester": sem,
        })

        mappings = c.get("pgo_pi_mappings") or parse_pgo_pi_string(c.get("pgo_pi", ""))
        for m in mappings:
            pi_clean = _normalize_pi_id(m.get("pi") or m.get("pi_id"))
            ied_code = str(m.get("ied") or "I").strip().upper()
            if not pi_clean:
                continue
            course_pi_rows.append({
                "ID": len(course_pi_rows) + 1,
                "Course Code": code,
                "PI ID": f"{pi_clean}.",
                "IED ID": ied_code,
            })
            if pi_clean not in pgo_pi_iga_map:
                toks = _normalize_iga_tokens(m.get("igas"))
                if toks:
                    pgo_pi_iga_map[pi_clean] = toks

        prereqs = [x.strip() for x in str(c.get("prereqs") or "").split(",") if x.strip() and x.strip().lower() != "none"]
        coreqs = c.get("required_coreqs")
        if coreqs is None:
            coreqs = [x.strip() for x in str(c.get("coreqs") or "").split(",") if x.strip() and x.strip().lower() != "none"]
        max_len = max(len(prereqs), len(coreqs), 0)
        for idx in range(max_len):
            prereq_coreq_rows.append({
                "ID": len(prereq_coreq_rows) + 1,
                "Course Code": code,
                "Prereq Code": prereqs[idx] if idx < len(prereqs) else "None",
                "Coreq Code": coreqs[idx] if idx < len(coreqs) else "None",
            })

    pgo_pi_iga_rows: List[Dict[str, Any]] = []
    for pi_clean in sorted(pgo_pi_iga_map.keys()):
        for iga_id in pgo_pi_iga_map[pi_clean]:
            pgo_pi_iga_rows.append({
                "ID": len(pgo_pi_iga_rows) + 1,
                "PI ID": f"{pi_clean}.",
                "IGA ID": iga_id,
            })

    ied_rows = [
        {"ID": 1, "IED ID": "I", "IED Name": "Introductory"},
        {"ID": 2, "IED ID": "E", "IED Name": "Enabling"},
        {"ID": 3, "IED ID": "D", "IED Name": "Demonstrative"},
    ]

    return {
        "PGO": pgo_rows,
        "PI": pi_rows,
        "IGA": iga_rows,
        "PGO_PI_IGA": pgo_pi_iga_rows,
        "IED": ied_rows,
        "Courses_EE": courses_ee_rows,
        "Course_PI": course_pi_rows,
        "Prereq_Coreq": prereq_coreq_rows,
        "Semester": [],
    }


def _read_accdb_tables_portable(accdb_path: Optional[str] = None) -> Dict[str, List[Dict[str, Any]]]:
    """
    Portable .accdb table extractor supporting Windows and Linux/Cloud environments.
    Tries in order:
      1. Windows pyodbc Microsoft Access ODBC driver
      2. Linux mdbtools (mdb-tables + mdb-export via shutil.which + subprocess)
      3. Optional access_parser library
      4. JSON/Firestore bundle fallback (or static catalog fallback)
    """
    target_path = accdb_path or ACCDB_PATH

    # 1. Windows pyodbc Access ODBC driver
    if target_path and os.path.exists(target_path):
        conn = None
        try:
            import pyodbc
            conn_str = (
                CONN_STR
                if os.path.abspath(target_path) == os.path.abspath(ACCDB_PATH)
                else f"DRIVER={{Microsoft Access Driver (*.mdb, *.accdb)}};DBQ={target_path};"
            )
            conn = pyodbc.connect(conn_str, autocommit=True)
            cur = conn.cursor()
            tables: Dict[str, List[Dict[str, Any]]] = {}
            for tbl in _ACCDB_TABLES:
                try:
                    cur.execute(f"SELECT * FROM [{tbl}]")
                    cols = [d[0] for d in cur.description]
                    tables[tbl] = [dict(zip(cols, row)) for row in cur.fetchall()]
                except Exception as tbl_exc:
                    logger.debug("pyodbc skipping table %s: %s", tbl, tbl_exc)
                    tables[tbl] = []
            if tables.get("Courses_EE") or tables.get("PGO"):
                return tables
        except Exception as exc:
            logger.debug("pyodbc ACCDB extraction unavailable (%s); trying portable readers.", exc)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    # 2. Linux mdbtools (mdb-tables + mdb-export)
    if target_path and os.path.exists(target_path):
        mdb_tables_bin = shutil.which("mdb-tables")
        mdb_export_bin = shutil.which("mdb-export")
        if mdb_tables_bin and mdb_export_bin:
            try:
                tbl_res = subprocess.run(
                    [mdb_tables_bin, "-1", target_path],
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=30,
                )
                raw_out = (tbl_res.stdout or "").strip()
                if "\n" in raw_out:
                    discovered = [ln.strip() for ln in raw_out.splitlines() if ln.strip()]
                else:
                    discovered = [tok.strip() for tok in raw_out.split() if tok.strip()]
                tables = {tbl: [] for tbl in _ACCDB_TABLES}
                for tbl in discovered:
                    if tbl not in tables and tbl not in _ACCDB_TABLES:
                        continue
                    exp_res = subprocess.run(
                        [mdb_export_bin, target_path, tbl],
                        capture_output=True,
                        text=True,
                        check=True,
                        timeout=30,
                    )
                    reader = csv.DictReader(io.StringIO(exp_res.stdout or ""))
                    tables[tbl] = [dict(row) for row in reader]
                if tables.get("Courses_EE") or tables.get("PGO"):
                    return tables
            except Exception as exc:
                logger.debug("mdbtools ACCDB extraction failed (%s); trying access_parser.", exc)

    # 3. Optional access_parser library
    if target_path and os.path.exists(target_path):
        try:
            from access_parser import AccessParser
            db = AccessParser(target_path)
            catalog = getattr(db, "catalog", {}) or {}
            tables = {tbl: [] for tbl in _ACCDB_TABLES}
            for tbl in _ACCDB_TABLES:
                if catalog and tbl not in catalog:
                    continue
                parsed = db.parse_table(tbl)
                if isinstance(parsed, dict) and parsed:
                    cols = list(parsed.keys())
                    row_count = max((len(parsed[c]) for c in cols if isinstance(parsed[c], (list, tuple))), default=0)
                    tables[tbl] = [
                        {c: (parsed[c][i] if i < len(parsed[c]) else None) for c in cols}
                        for i in range(row_count)
                    ]
                elif isinstance(parsed, list):
                    tables[tbl] = [dict(r) for r in parsed if isinstance(r, dict)]
            if tables.get("Courses_EE") or tables.get("PGO"):
                return tables
        except Exception as exc:
            logger.debug("access_parser ACCDB extraction failed (%s); falling back to bundle.", exc)

    # 4. JSON / Firestore bundle fallback (plus static catalog safety net)
    bundle = _load_cloud_curriculum_bundle()
    return _tables_from_bundle(bundle)


def _load_accdb_raw_tables(accdb_path: Optional[str] = None) -> Dict[str, List[Dict[str, Any]]]:
    """Loads raw ACCDB tables via Windows pyodbc or portable Linux/Cloud fallbacks."""
    return _read_accdb_tables_portable(accdb_path=accdb_path)


def _build_pgo_pi_tree_from_tables(tables: Dict[str, List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    pgo_rows = sorted(tables.get("PGO", []), key=lambda r: _safe_int(r.get("ID")))
    pi_rows = sorted(tables.get("PI", []), key=lambda r: _safe_int(r.get("ID")))

    pgo_lookup: Dict[str, Dict[str, Any]] = {}
    pgo_list: List[Dict[str, Any]] = []
    for r in pgo_rows:
        p_id = str(r.get("PGO ID") or "").strip().lower()
        if not p_id:
            continue
        kw = str(r.get("PGO Keyword") or "").strip()
        desc = str(r.get("PGO Description") or "").strip()
        item = {
            "pgo_id": p_id,
            "pgo": p_id,
            "label": f"PGO {p_id.upper()}: {kw}",
            "keyword": kw,
            "description": desc,
            "pis": [],
        }
        pgo_lookup[p_id] = item
        pgo_list.append(item)

    for r in pi_rows:
        clean_pi = _normalize_pi_id(r.get("PI ID"))
        p_id = str(r.get("PGO ID") or "").strip().lower()
        if not clean_pi:
            continue
        if not p_id:
            p_id = clean_pi.split(".")[0]
        desc = str(r.get("PI Description") or "").strip()
        pi_item = {
            "pi_id": clean_pi,
            "pi": clean_pi,
            "pgo_id": p_id,
            "pgo": p_id,
            "description": desc,
            "label": f"{clean_pi}: {desc}",
        }
        if p_id in pgo_lookup:
            pgo_lookup[p_id]["pis"].append(pi_item)
    return pgo_list


def _build_igas_from_tables(tables: Dict[str, List[Dict[str, Any]]]) -> List[Dict[str, str]]:
    iga_rows = sorted(tables.get("IGA", []), key=lambda r: _safe_int(r.get("ID")))
    igas: List[Dict[str, str]] = []
    for r in iga_rows:
        iga_id = str(r.get("IGA ID") or "").strip()
        if not iga_id:
            continue
        igas.append({
            "iga_id": iga_id,
            "keyword": str(r.get("IGA Keywords") or r.get("keyword") or "").strip(),
            "description": str(r.get("IGA Description") or r.get("description") or "").strip(),
        })
    return igas


def _build_pgo_pi_iga_from_tables(tables: Dict[str, List[Dict[str, Any]]]) -> Dict[str, List[str]]:
    mapping: Dict[str, Set[str]] = {}
    for r in tables.get("PGO_PI_IGA", []):
        pi_clean = _normalize_pi_id(r.get("PI ID"))
        iga_clean = str(r.get("IGA ID") or "").strip().upper()
        if pi_clean and iga_clean:
            mapping.setdefault(pi_clean, set()).add(iga_clean)
    return {k: sorted(mapping[k]) for k in sorted(mapping.keys())}


def _build_courses_from_tables(tables: Dict[str, List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    pi_to_igas = _build_pgo_pi_iga_from_tables(tables)

    course_prereqs: Dict[str, List[str]] = {}
    course_coreqs: Dict[str, List[str]] = {}
    course_required_coreqs: Dict[str, List[str]] = {}
    for r in tables.get("Prereq_Coreq", []):
        c_code = str(r.get("Course Code") or "").strip()
        p_code = str(r.get("Prereq Code") or "").strip()
        co_code = str(r.get("Coreq Code") or "").strip()
        if not c_code:
            continue
        course_prereqs.setdefault(c_code, [])
        if p_code and p_code.lower() != "none" and p_code not in course_prereqs[c_code]:
            course_prereqs[c_code].append(p_code)

        course_coreqs.setdefault(c_code, [])
        course_required_coreqs.setdefault(c_code, [])
        if co_code and co_code.lower() != "none":
            if co_code not in course_required_coreqs[c_code]:
                course_required_coreqs[c_code].append(co_code)
            if co_code not in course_coreqs[c_code]:
                course_coreqs[c_code].append(co_code)
            course_coreqs.setdefault(co_code, [])
            if c_code not in course_coreqs[co_code]:
                course_coreqs[co_code].append(c_code)

    pgo_lookup: Dict[str, Dict[str, str]] = {}
    for r in tables.get("PGO", []):
        p_id = str(r.get("PGO ID") or "").strip().lower()
        if p_id:
            pgo_lookup[p_id] = {
                "keyword": str(r.get("PGO Keyword") or "").strip(),
                "description": str(r.get("PGO Description") or "").strip(),
            }

    pi_lookup: Dict[str, Dict[str, str]] = {}
    for r in tables.get("PI", []):
        clean_pi = _normalize_pi_id(r.get("PI ID"))
        p_id = str(r.get("PGO ID") or "").strip().lower()
        if clean_pi:
            pi_lookup[clean_pi] = {
                "pgo_id": p_id or clean_pi.split(".")[0],
                "description": str(r.get("PI Description") or "").strip(),
            }

    course_pi_rows = sorted(
        tables.get("Course_PI", []),
        key=lambda r: (str(r.get("Course Code") or "").strip(), str(r.get("PI ID") or "").strip()),
    )
    course_pi_map: Dict[str, List[Dict[str, Any]]] = {}
    ied_name_map = {"I": "Introductory", "E": "Enabling", "D": "Demonstrative"}
    for r in course_pi_rows:
        c_code = str(r.get("Course Code") or "").strip()
        clean_pi = _normalize_pi_id(r.get("PI ID"))
        i_code = str(r.get("IED ID") or "").strip().upper()
        if not c_code or not clean_pi:
            continue
        if "D" in i_code:
            effective_ied = "D"
        elif "E" in i_code:
            effective_ied = "E"
        else:
            effective_ied = "I"
        ied_name = ied_name_map.get(effective_ied, "Introductory")

        pi_info = pi_lookup.get(clean_pi, {})
        pgo_clean = pi_info.get("pgo_id") or clean_pi.split(".")[0].lower()
        pgo_info = pgo_lookup.get(pgo_clean, {})
        igas_str = ", ".join(pi_to_igas.get(clean_pi, []))

        item = {
            "pgo": f"PGO {pgo_clean}",
            "pgo_id": pgo_clean,
            "pgo_keyword": pgo_info.get("keyword", ""),
            "pgo_description": pgo_info.get("description", ""),
            "pi": clean_pi,
            "pi_description": pi_info.get("description", ""),
            "ied": i_code,
            "ied_label": ied_name,
            "igas": igas_str,
        }
        norm_code = _normalize_course_code(c_code)
        norm_list = course_pi_map.setdefault(norm_code, [])
        if not any(
            x.get("pgo_id") == item["pgo_id"] and x.get("pi") == item["pi"] and x.get("ied") == item["ied"]
            for x in norm_list
        ):
            norm_list.append(item)
        if c_code and c_code != norm_code:
            raw_list = course_pi_map.setdefault(c_code, [])
            if not any(
                x.get("pgo_id") == item["pgo_id"] and x.get("pi") == item["pi"] and x.get("ied") == item["ied"]
                for x in raw_list
            ):
                raw_list.append(item)

    raw_courses = sorted(
        tables.get("Courses_EE", []),
        key=lambda r: (
            _safe_int(r.get("Year Level")),
            _safe_int(r.get("Semester")),
            str(r.get("Course Code") or "").strip(),
        ),
    )

    from program_catalogs.courses_ee import BSEE_COURSES as fallback_bsee
    fallback_lookup = {
        _normalize_course_code(c["code"].split(" - ")[0]): c
        for c in fallback_bsee
    }

    year_map = {1: "First Year", 2: "Second Year", 3: "Third Year", 4: "Fourth Year"}
    sem_map = {1: "1st Semester", 2: "2nd Semester"}

    courses: List[Dict[str, Any]] = []
    for r in raw_courses:
        c_code = str(r.get("Course Code") or "").strip()
        if not c_code:
            continue
        c_title = str(r.get("Course Title") or "").strip()
        c_desc = str(r.get("Course Description") or "").strip()
        norm_code = _normalize_course_code(c_code)

        lec_u = _safe_int(r.get("Lecture Units"), 0)
        lab_u = _safe_int(r.get("Laboratory Units"), 0)
        tot_u = lec_u + lab_u
        yr = _safe_int(r.get("Year Level"), 0)
        sem = _safe_int(r.get("Semester"), 0)

        lec_lab_type = (
            "Lecture and Laboratory"
            if (lec_u > 0 and lab_u > 0)
            else ("Laboratory" if lab_u > 0 else "Lecture")
        )
        credit_units_str = f"{tot_u}.0 Units \u2013 {lec_lab_type}"
        hrs_parts = []
        if lec_u > 0:
            hrs_parts.append(f"{lec_u} hours Lecture")
        if lab_u > 0:
            hrs_parts.append(f"{lab_u * 3} hours Laboratory")
        total_hrs = lec_u + (lab_u * 3)
        hours_str = f"{total_hrs} Hours/Week ({', '.join(hrs_parts)})" if hrs_parts else "3 Hours/Week"

        pr_list = course_prereqs.get(c_code, []) or course_prereqs.get(norm_code, [])
        prereq_str = ", ".join(pr_list) if pr_list else "None"

        co_list = course_coreqs.get(c_code, []) or course_coreqs.get(norm_code, [])
        coreq_str = ", ".join(co_list) if co_list else "None"
        req_co_list = course_required_coreqs.get(c_code, []) or course_required_coreqs.get(norm_code, [])

        pi_mappings = course_pi_map.get(norm_code, []) or course_pi_map.get(c_code, [])
        pgo_pi_summary = "; ".join([f"{m['pgo']}-{m['pi']} [{m['ied']}]" for m in pi_mappings]) if pi_mappings else ""

        fb = fallback_lookup.get(norm_code, {}) or fallback_lookup.get(c_code, {})
        final_pgo_pi = pgo_pi_summary if pgo_pi_summary else fb.get("pgo_pi", "")
        final_pgo_pi_mappings = pi_mappings if pi_mappings else fb.get("pgo_pi_mappings", [])
        if not final_pgo_pi_mappings and final_pgo_pi:
            final_pgo_pi_mappings = parse_pgo_pi_string(final_pgo_pi)

        final_desc = c_desc if c_desc else fb.get("description", "")
        topics = fb.get("topics", [])
        sdgs = fb.get("sdgs", "SDG 4: Quality Education")

        courses.append({
            "code": c_code,
            "title": c_title,
            "description": final_desc,
            "lecture_units": lec_u,
            "lab_units": lab_u,
            "credit_units": credit_units_str,
            "lec_lab": lec_lab_type,
            "hours": hours_str,
            "year_level": year_map.get(yr, f"Year {yr}"),
            "semester": sem_map.get(sem, f"Semester {sem}"),
            "prereqs": prereq_str,
            "coreqs": coreq_str,
            "required_coreqs": list(req_co_list),
            "pgo_pi": final_pgo_pi,
            "pgo_pi_mappings": final_pgo_pi_mappings,
            "topics": topics,
            "sdgs": sdgs,
        })
    return courses


def get_accdb_pgo_pi_tree(force_refresh: bool = False) -> List[Dict[str, Any]]:
    """
    Returns the authoritative hierarchy of Program Graduate Outcomes (PGOs)
    and Performance Indicators (PIs) directly from PGO-PI-IGA.accdb, or authoritative fallback.
    """
    global _CACHED_PGO_PI_TREE
    with _ACCDB_LOCK:
        if _CACHED_PGO_PI_TREE is not None and not force_refresh:
            return [copy.deepcopy(p) for p in _CACHED_PGO_PI_TREE]

        use_fb = _use_firebase_mode()
        if use_fb:
            bundle = _load_cloud_curriculum_bundle()
            if bundle and isinstance(bundle.get("pgo_pi_tree"), list) and bundle["pgo_pi_tree"]:
                _CACHED_PGO_PI_TREE = bundle["pgo_pi_tree"]
                return [copy.deepcopy(p) for p in _CACHED_PGO_PI_TREE]

        try:
            tables = _load_accdb_raw_tables()
            pgo_list = _build_pgo_pi_tree_from_tables(tables)
            if pgo_list:
                _CACHED_PGO_PI_TREE = pgo_list
                return [copy.deepcopy(p) for p in _CACHED_PGO_PI_TREE]
        except Exception as e:
            logger.warning(f"Could not read PGO tree via portable ACCDB loader: {e}. Using authoritative fallback.")

        for p in FALLBACK_PGO_PI_TREE:
            p.setdefault("pgo", p.get("pgo_id", ""))
            for pi in p.get("pis", []):
                pi.setdefault("pi", pi.get("pi_id", ""))
                pi.setdefault("pgo", p.get("pgo_id", ""))
        _CACHED_PGO_PI_TREE = FALLBACK_PGO_PI_TREE
        return [copy.deepcopy(p) for p in _CACHED_PGO_PI_TREE]


def get_accdb_igas(force_refresh: bool = False) -> List[Dict[str, str]]:
    """Returns the authoritative 5 IGA rows (iga_id, keyword, description) from PGO-PI-IGA.accdb or bundle."""
    global _CACHED_IGAS
    with _ACCDB_LOCK:
        if _CACHED_IGAS is not None and not force_refresh:
            return [copy.deepcopy(x) for x in _CACHED_IGAS]

        if _use_firebase_mode():
            bundle = _load_cloud_curriculum_bundle()
            if bundle and isinstance(bundle.get("igas"), list) and bundle["igas"]:
                _CACHED_IGAS = bundle["igas"]
                return [copy.deepcopy(x) for x in _CACHED_IGAS]

        try:
            tables = _load_accdb_raw_tables()
            igas = _build_igas_from_tables(tables)
            if igas:
                _CACHED_IGAS = igas
                return [copy.deepcopy(x) for x in _CACHED_IGAS]
        except Exception as e:
            logger.warning(f"Could not read IGAs via portable ACCDB loader: {e}.")
        return []


def get_accdb_pgo_pi_iga(force_refresh: bool = False) -> Dict[str, List[str]]:
    """Returns dict mapping normalized pi_id -> sorted list of iga_ids from PGO_PI_IGA."""
    global _CACHED_PGO_PI_IGA
    with _ACCDB_LOCK:
        if _CACHED_PGO_PI_IGA is not None and not force_refresh:
            return copy.deepcopy(_CACHED_PGO_PI_IGA)

        if _use_firebase_mode():
            bundle = _load_cloud_curriculum_bundle()
            if bundle and isinstance(bundle.get("pgo_pi_iga"), dict) and bundle["pgo_pi_iga"]:
                _CACHED_PGO_PI_IGA = {
                    _normalize_pi_id(k): _normalize_iga_tokens(v)
                    for k, v in bundle["pgo_pi_iga"].items()
                    if _normalize_pi_id(k)
                }
                return copy.deepcopy(_CACHED_PGO_PI_IGA)

        try:
            tables = _load_accdb_raw_tables()
            mapping = _build_pgo_pi_iga_from_tables(tables)
            if mapping:
                _CACHED_PGO_PI_IGA = mapping
                return copy.deepcopy(_CACHED_PGO_PI_IGA)
        except Exception as e:
            logger.warning(f"Could not read PGO_PI_IGA via portable ACCDB loader: {e}.")
        return {}


def parse_pgo_pi_string(pgo_pi_str: str) -> List[Dict[str, Any]]:
    """
    Parses composite or legacy pgo_pi string expressions into structured mapping dictionaries.
    Handles formats like:
      - 'PGO-d-d.1 [I], PGO-g-g.3 [I]'
      - 'PGO a-a.1 [E]; PGO e-e.1 [E]'
      - 'PGO1-PI3 [D], PGO5-PI2 [D]'
      - 'PGO -b.1 [E]; PGO c-c.1 [E]'
      - 'PGO-l-l.1 [E], PGO-d-d.1 [I/E]'
    """
    if not pgo_pi_str:
        return []
    mappings: List[Dict[str, Any]] = []
    parts = re.split(r"[;,]", str(pgo_pi_str))
    for part in parts:
        part = part.strip()
        if not part:
            continue
        m = re.search(r"PGO\s*[-]?\s*([a-zA-Z0-9]+)?(?:[- ](?:PI)?([a-zA-Z0-9]+(?:\.[0-9]+)?))?\s*\[([A-Za-z/]+)\]", part, re.I)
        if m:
            pgo_raw = (m.group(1) or "").strip().lower()
            pi_raw = (m.group(2) or "").strip().lower()
            ied_raw = (m.group(3) or "I").strip().upper()
            if not pgo_raw and pi_raw:
                pgo_raw = pi_raw.split(".")[0]
            if not pi_raw and pgo_raw:
                pi_raw = f"{pgo_raw}.1"
            elif pi_raw and pi_raw.isdigit() and pgo_raw and pgo_raw.isdigit():
                pi_raw = f"{pgo_raw}.{pi_raw}"
            elif pi_raw and "." not in pi_raw and not pi_raw.isdigit():
                m_sub = re.match(r"([a-zA-Z]+)(\d+)", pi_raw)
                if m_sub:
                    pi_raw = f"{m_sub.group(1)}.{m_sub.group(2)}"

            if "D" in ied_raw:
                primary_ied = "D"
            elif "E" in ied_raw:
                primary_ied = "E"
            else:
                primary_ied = "I"

            ied_label_map = {"I": "Introductory", "E": "Enabling", "D": "Demonstrative"}
            ied_label = ied_label_map.get(primary_ied, "Introductory")
            mappings.append({
                "pgo": f"PGO {pgo_raw}",
                "pgo_id": pgo_raw,
                "pi": pi_raw,
                "ied": ied_raw,
                "ied_label": ied_label
            })
    return mappings


def query_accdb_bsee_courses(force_refresh: bool = False) -> List[Dict[str, Any]]:
    """
    Direct SQL / portable extraction from PGO-PI-IGA.accdb.
    Fetches Courses_EE, Course_PI, PI, PGO, IED, PGO_PI_IGA, and Prereq_Coreq.
    """
    global _CACHED_BSEE_COURSES
    with _ACCDB_LOCK:
        if _CACHED_BSEE_COURSES is not None and not force_refresh:
            return [copy.deepcopy(c) for c in _CACHED_BSEE_COURSES]

        if _use_firebase_mode():
            bundle = _load_cloud_curriculum_bundle()
            if bundle and isinstance(bundle.get("courses"), list) and bundle["courses"]:
                _CACHED_BSEE_COURSES = bundle["courses"]
                return [copy.deepcopy(c) for c in _CACHED_BSEE_COURSES]

        try:
            tables = _load_accdb_raw_tables()
            courses = _build_courses_from_tables(tables)
            if courses:
                _CACHED_BSEE_COURSES = courses
                return [copy.deepcopy(c) for c in _CACHED_BSEE_COURSES]
        except Exception as e:
            logger.error(f"Error querying PGO-PI-IGA.accdb: {e}", exc_info=True)

        from program_catalogs.courses_ee import BSEE_COURSES
        fallback_courses = []
        for c in BSEE_COURSES:
            c_copy = copy.deepcopy(c)
            if not c_copy.get("pgo_pi_mappings") and c_copy.get("pgo_pi"):
                c_copy["pgo_pi_mappings"] = parse_pgo_pi_string(c_copy["pgo_pi"])
            fallback_courses.append(c_copy)
        _CACHED_BSEE_COURSES = fallback_courses
        return [copy.deepcopy(c) for c in _CACHED_BSEE_COURSES]


def sync_accdb_to_catalog_and_db() -> int:
    """
    Syncs the authoritative BSEE records from PGO-PI-IGA.accdb into:
      1. catalog_data.py runtime caches (COLLEGE_DEPARTMENT_CATALOG & BSEE_COURSES)
      2. data/academic_catalog.db (SQLite database)
    Returns number of BSEE courses synced.
    """
    courses = query_accdb_bsee_courses(force_refresh=True)
    if not courses:
        return 0

    # 1. Update catalog_data
    try:
        import catalog_data
        catalog_data.BSEE_COURSES = courses
        for college in catalog_data.COLLEGE_DEPARTMENT_CATALOG:
            for dept in college.get("departments", []):
                if dept.get("program_code") == "EE":
                    dept["courses"] = courses
    except Exception as e:
        logger.error(f"Failed to update catalog_data: {e}")

    # 2. Update SQLite database data/academic_catalog.db (skip in Firestore-only cloud mode)
    use_fb = bool(getattr(config, "USE_FIREBASE", False)) if "config" in globals() else False
    if not use_fb:
        try:
            import academic_db
            with academic_db.get_connection() as conn:
                cur = conn.cursor()
                cur.execute("DELETE FROM courses WHERE program_code = 'BSEE'")
                
                rows = []
                for c in courses:
                    rows.append((
                        "BSEE",
                        c.get("code", "").strip(),
                        c.get("title", "").strip(),
                        c.get("year_level", ""),
                        c.get("credit_units", ""),
                        c.get("lec_lab", "Lecture"),
                        c.get("hours", ""),
                        c.get("prereqs", "None"),
                        c.get("coreqs", "None"),
                        c.get("description", ""),
                        json.dumps(c.get("topics", [])),
                        c.get("sdgs", ""),
                        c.get("pgo_pi", "")
                    ))
                cur.executemany("""
                    INSERT INTO courses (program_code, course_code, course_title, year_level, credit_units, lec_lab, contact_hours, prerequisites, corequisites, description, topics, sdgs, pgo_pi)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, rows)
                conn.commit()
        except Exception as e:
            logger.error(f"Failed to update academic_db: {e}")

    return len(courses)


def export_accdb_cloud_bundle(output_path: Optional[str] = None, write_file: bool = True) -> Dict[str, Any]:
    """
    Exports authoritative BSEE courses, prerequisites, PGO-PI-IGA tree, IGAs, and
    PGO_PI_IGA mappings from PGO-PI-IGA.accdb into a portable JSON replica.
    """
    target = output_path or BUNDLE_PATH
    tree = get_accdb_pgo_pi_tree(force_refresh=True)
    courses = query_accdb_bsee_courses(force_refresh=True)
    igas = get_accdb_igas(force_refresh=True)
    pgo_pi_iga = get_accdb_pgo_pi_iga(force_refresh=True)
    bundle = {
        "source": "PGO-PI-IGA.accdb",
        "exported_at": time_utils.now_iso(),
        "pgo_count": len(tree),
        "courses_count": len(courses),
        "igas": igas,
        "pgo_pi_iga": pgo_pi_iga,
        "pgo_pi_tree": tree,
        "courses": courses,
    }
    if write_file:
        os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
        with open(target, "w", encoding="utf-8") as f:
            json.dump(bundle, f, indent=2, ensure_ascii=False)
        global _CACHED_CLOUD_BUNDLE
        _CACHED_CLOUD_BUNDLE = bundle
    return bundle


def _canonicalize_mappings_for_diff(mappings: Any) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for m in (mappings or []):
        if not isinstance(m, dict):
            continue
        pi = _normalize_pi_id(m.get("pi") or m.get("pi_id"))
        pgo_id = str(m.get("pgo_id") or "").strip().lower()
        if not pgo_id and pi:
            pgo_id = pi.split(".")[0]
        out.append({
            "pgo_id": pgo_id,
            "pi": pi,
            "ied": str(m.get("ied") or "").strip().upper(),
            "igas": ", ".join(_normalize_iga_tokens(m.get("igas"))),
        })
    return sorted(out, key=lambda x: (x["pgo_id"], x["pi"], x["ied"]))


def diff_accdb_against_bundle(
    fresh_bundle: Dict[str, Any],
    old_bundle: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Compares fresh_bundle against old_bundle across pgo_pi_tree, igas, pgo_pi_iga,
    and all courses (pgo_pi, pgo_pi_mappings, prereqs, coreqs, credit_units, title, description).
    Returns structured diffs with keys: summary, course_diffs, tree_diffs, iga_diffs.
    """
    old_b = old_bundle if isinstance(old_bundle, dict) else {}
    fresh_b = fresh_bundle if isinstance(fresh_bundle, dict) else {}

    # 1. Tree diffs (pgo_pi_tree)
    tree_diffs: List[Dict[str, Any]] = []
    old_pgos = {str(p.get("pgo_id") or p.get("pgo") or "").strip().lower(): p for p in (old_b.get("pgo_pi_tree") or [])}
    fresh_pgos = {str(p.get("pgo_id") or p.get("pgo") or "").strip().lower(): p for p in (fresh_b.get("pgo_pi_tree") or [])}
    for pgo_id in sorted(set(old_pgos.keys()) | set(fresh_pgos.keys())):
        if not pgo_id:
            continue
        if pgo_id not in old_pgos:
            tree_diffs.append({"type": "pgo_added", "pgo_id": pgo_id, "new": fresh_pgos[pgo_id]})
            continue
        if pgo_id not in fresh_pgos:
            tree_diffs.append({"type": "pgo_removed", "pgo_id": pgo_id, "old": old_pgos[pgo_id]})
            continue
        op, fp = old_pgos[pgo_id], fresh_pgos[pgo_id]
        for fld in ("keyword", "description"):
            if str(op.get(fld) or "").strip() != str(fp.get(fld) or "").strip():
                tree_diffs.append({
                    "type": "pgo_modified",
                    "pgo_id": pgo_id,
                    "field": fld,
                    "old": op.get(fld),
                    "new": fp.get(fld),
                })
        old_pis = {_normalize_pi_id(x.get("pi_id") or x.get("pi")): x for x in (op.get("pis") or [])}
        fresh_pis = {_normalize_pi_id(x.get("pi_id") or x.get("pi")): x for x in (fp.get("pis") or [])}
        for pi_id in sorted(set(old_pis.keys()) | set(fresh_pis.keys())):
            if not pi_id:
                continue
            if pi_id not in old_pis:
                tree_diffs.append({"type": "pi_added", "pgo_id": pgo_id, "pi_id": pi_id, "new": fresh_pis[pi_id]})
            elif pi_id not in fresh_pis:
                tree_diffs.append({"type": "pi_removed", "pgo_id": pgo_id, "pi_id": pi_id, "old": old_pis[pi_id]})
            else:
                od = str(old_pis[pi_id].get("description") or "").strip()
                fd = str(fresh_pis[pi_id].get("description") or "").strip()
                if od != fd:
                    tree_diffs.append({
                        "type": "pi_modified",
                        "pgo_id": pgo_id,
                        "pi_id": pi_id,
                        "field": "description",
                        "old": od,
                        "new": fd,
                    })

    # 2. IGA diffs (igas + pgo_pi_iga)
    iga_diffs: List[Dict[str, Any]] = []
    old_igas = {str(x.get("iga_id") or "").strip().upper(): x for x in (old_b.get("igas") or []) if x.get("iga_id")}
    fresh_igas = {str(x.get("iga_id") or "").strip().upper(): x for x in (fresh_b.get("igas") or []) if x.get("iga_id")}
    for iga_id in sorted(set(old_igas.keys()) | set(fresh_igas.keys())):
        if iga_id not in old_igas:
            iga_diffs.append({"type": "iga_added", "iga_id": iga_id, "new": fresh_igas[iga_id]})
        elif iga_id not in fresh_igas:
            iga_diffs.append({"type": "iga_removed", "iga_id": iga_id, "old": old_igas[iga_id]})
        else:
            for fld in ("keyword", "description"):
                ov = str(old_igas[iga_id].get(fld) or "").strip()
                fv = str(fresh_igas[iga_id].get(fld) or "").strip()
                if ov != fv:
                    iga_diffs.append({"type": "iga_modified", "iga_id": iga_id, "field": fld, "old": ov, "new": fv})

    old_pi_iga = {_normalize_pi_id(k): _normalize_iga_tokens(v) for k, v in (old_b.get("pgo_pi_iga") or {}).items()}
    fresh_pi_iga = {_normalize_pi_id(k): _normalize_iga_tokens(v) for k, v in (fresh_b.get("pgo_pi_iga") or {}).items()}
    for pi_id in sorted(set(old_pi_iga.keys()) | set(fresh_pi_iga.keys())):
        if pi_id not in old_pi_iga:
            iga_diffs.append({"type": "pgo_pi_iga_added", "pi_id": pi_id, "new": fresh_pi_iga[pi_id]})
        elif pi_id not in fresh_pi_iga:
            iga_diffs.append({"type": "pgo_pi_iga_removed", "pi_id": pi_id, "old": old_pi_iga[pi_id]})
        elif old_pi_iga[pi_id] != fresh_pi_iga[pi_id]:
            iga_diffs.append({
                "type": "pgo_pi_iga_modified",
                "pi_id": pi_id,
                "old": old_pi_iga[pi_id],
                "new": fresh_pi_iga[pi_id],
            })

    # 3. Course diffs
    course_diffs: List[Dict[str, Any]] = []
    old_courses = {_normalize_course_code(c.get("code")): c for c in (old_b.get("courses") or []) if c.get("code")}
    fresh_courses = {_normalize_course_code(c.get("code")): c for c in (fresh_b.get("courses") or []) if c.get("code")}
    compare_fields = ("pgo_pi", "pgo_pi_mappings", "prereqs", "coreqs", "credit_units", "title", "description")

    added_count = 0
    removed_count = 0
    modified_count = 0

    for norm_code in sorted(set(old_courses.keys()) | set(fresh_courses.keys())):
        if norm_code not in old_courses:
            added_count += 1
            course_diffs.append({
                "code": fresh_courses[norm_code].get("code", norm_code),
                "status": "added",
                "changed_fields": {},
                "pi_transitions": [],
            })
            continue
        if norm_code not in fresh_courses:
            removed_count += 1
            course_diffs.append({
                "code": old_courses[norm_code].get("code", norm_code),
                "status": "removed",
                "changed_fields": {},
                "pi_transitions": [],
            })
            continue

        oc = old_courses[norm_code]
        fc = fresh_courses[norm_code]
        changed_fields: Dict[str, Dict[str, Any]] = {}
        for fld in compare_fields:
            if fld == "pgo_pi_mappings":
                om_canon = _canonicalize_mappings_for_diff(oc.get(fld))
                fm_canon = _canonicalize_mappings_for_diff(fc.get(fld))
                if om_canon != fm_canon:
                    changed_fields[fld] = {"old": oc.get(fld) or [], "new": fc.get(fld) or []}
            else:
                ov = str(oc.get(fld) or "").strip()
                fv = str(fc.get(fld) or "").strip()
                if ov != fv:
                    changed_fields[fld] = {"old": oc.get(fld) or "", "new": fc.get(fld) or ""}

        if changed_fields:
            modified_count += 1
            pi_transitions: List[Dict[str, Any]] = []
            if "pgo_pi_mappings" in changed_fields or "pgo_pi" in changed_fields:
                om_list = _canonicalize_mappings_for_diff(oc.get("pgo_pi_mappings") or parse_pgo_pi_string(oc.get("pgo_pi", "")))
                fm_list = _canonicalize_mappings_for_diff(fc.get("pgo_pi_mappings") or parse_pgo_pi_string(fc.get("pgo_pi", "")))
                om_by_pgo: Dict[str, List[Dict[str, str]]] = {}
                fm_by_pgo: Dict[str, List[Dict[str, str]]] = {}
                for m in om_list:
                    om_by_pgo.setdefault(m["pgo_id"], []).append(m)
                for m in fm_list:
                    fm_by_pgo.setdefault(m["pgo_id"], []).append(m)
                for pgo_id in sorted(set(om_by_pgo.keys()) | set(fm_by_pgo.keys())):
                    old_pis = [m["pi"] for m in om_by_pgo.get(pgo_id, [])]
                    new_pis = [m["pi"] for m in fm_by_pgo.get(pgo_id, [])]
                    removed_pis = [p for p in old_pis if p not in new_pis]
                    added_pis = [p for p in new_pis if p not in old_pis]
                    for idx in range(max(len(removed_pis), len(added_pis))):
                        pi_transitions.append({
                            "pgo_id": pgo_id,
                            "old_pi": removed_pis[idx] if idx < len(removed_pis) else None,
                            "new_pi": added_pis[idx] if idx < len(added_pis) else None,
                        })
            course_diffs.append({
                "code": fc.get("code", norm_code),
                "status": "modified",
                "changed_fields": changed_fields,
                "pi_transitions": pi_transitions,
            })

    summary = {
        "has_changes": bool(course_diffs or tree_diffs or iga_diffs),
        "courses_added": added_count,
        "courses_removed": removed_count,
        "courses_modified": modified_count,
        "tree_changes": len(tree_diffs),
        "iga_changes": len(iga_diffs),
        "total_courses_fresh": len(fresh_courses),
        "total_courses_old": len(old_courses),
    }
    return {
        "summary": summary,
        "course_diffs": course_diffs,
        "tree_diffs": tree_diffs,
        "iga_diffs": iga_diffs,
    }


def _collect_default_pi_descriptions(
    pi_id: str,
    fresh_pgo_pi_tree: Optional[List[Dict[str, Any]]] = None,
) -> Set[str]:
    """Collects known default descriptions for a PI across fresh tree, fallback tree, and program_structures."""
    descs: Set[str] = set()
    target = _normalize_pi_id(pi_id)
    if not target:
        return descs

    for tree in (fresh_pgo_pi_tree or [], FALLBACK_PGO_PI_TREE):
        for p in tree:
            for pi in p.get("pis", []):
                if _normalize_pi_id(pi.get("pi_id") or pi.get("pi")) == target:
                    d = str(pi.get("description") or "").strip()
                    if d:
                        descs.add(d)
    try:
        import program_structures
        for p in getattr(program_structures, "BASE_ENGINEERING_PGOS", []):
            for pi in p.get("pis", []):
                if _normalize_pi_id(pi.get("pi_code") or pi.get("pi_id")) == target:
                    d = str(pi.get("description") or "").strip()
                    if d:
                        descs.add(d)
    except Exception:
        pass
    return descs


def merge_accdb_into_course_doc(
    course_doc: Dict[str, Any],
    fresh_courses_by_code: Dict[str, Dict[str, Any]],
    fresh_pgo_pi_tree: Optional[List[Dict[str, Any]]] = None,
    fresh_pgo_pi_iga: Optional[Dict[str, List[str]]] = None,
) -> Tuple[bool, List[str]]:
    """
    Non-destructively syncs authoritative BSEE ACCDB curriculum metadata & CLO PIs/IGAs
    into a course document. Never mutates students, categories, scores, attendance,
    workflow, workflow_status, acknowledgments, clo_report_workflow, or cqi_plan, and
    never overwrites custom faculty-authored CLO descriptions.
    """
    if not isinstance(course_doc, dict) or not isinstance(fresh_courses_by_code, dict):
        return False, []

    bp = course_doc.get("blueprint")
    if not isinstance(bp, dict):
        return False, []
    meta = bp.get("metadata")
    if not isinstance(meta, dict):
        meta = {}
        bp["metadata"] = meta

    # Skip explicitly non-BSEE courses (e.g., ABE, CE)
    explicit_programs: Set[str] = set()
    for p in (meta.get("programs") or course_doc.get("programs") or []):
        if str(p or "").strip():
            explicit_programs.add(str(p).strip().upper())
    raw_prog = str(meta.get("program_code") or course_doc.get("program_code") or "").strip()
    if raw_prog:
        for tok in re.split(r"[,;/]+", raw_prog):
            if tok.strip():
                explicit_programs.add(tok.strip().upper())
    if explicit_programs and not (explicit_programs & {"EE", "BSEE"}):
        return False, []

    raw_code = str(meta.get("course_code") or course_doc.get("course_code") or "").strip()
    norm_code = _normalize_course_code(raw_code)
    if not norm_code:
        return False, []

    norm_catalog = {
        _normalize_course_code(k): v
        for k, v in fresh_courses_by_code.items()
        if isinstance(v, dict)
    }
    accdb_course = norm_catalog.get(norm_code)
    if not accdb_course:
        return False, []

    changed = False
    change_log: List[str] = []

    # Build lookup tables from fresh tree & PGO_PI_IGA
    pgo_desc_lookup: Dict[str, str] = {}
    pi_desc_lookup: Dict[str, str] = {}
    for tree in (FALLBACK_PGO_PI_TREE, fresh_pgo_pi_tree or []):
        for p in tree:
            p_id = str(p.get("pgo_id") or p.get("pgo") or "").strip().lower()
            p_desc = str(p.get("description") or "").strip()
            if p_id and p_desc:
                pgo_desc_lookup[p_id] = p_desc
            for pi in p.get("pis", []):
                pi_id = _normalize_pi_id(pi.get("pi_id") or pi.get("pi"))
                pi_d = str(pi.get("description") or "").strip()
                if pi_id and pi_d:
                    pi_desc_lookup[pi_id] = pi_d

    norm_pi_iga: Dict[str, List[str]] = {}
    if isinstance(fresh_pgo_pi_iga, dict):
        for k, v in fresh_pgo_pi_iga.items():
            pi_k = _normalize_pi_id(k)
            if pi_k:
                norm_pi_iga[pi_k] = _normalize_iga_tokens(v)

    # 1. Sync blueprint.metadata["pgo_pi"] and blueprint.metadata["pgo_pi_mappings"]
    auth_pgo_pi = str(accdb_course.get("pgo_pi") or "").strip()
    auth_mappings = copy.deepcopy(accdb_course.get("pgo_pi_mappings") or [])
    if auth_pgo_pi and str(meta.get("pgo_pi") or "").strip() != auth_pgo_pi:
        change_log.append(f"metadata.pgo_pi: '{meta.get('pgo_pi', '')}' -> '{auth_pgo_pi}'")
        meta["pgo_pi"] = auth_pgo_pi
        changed = True

    if auth_mappings and _canonicalize_mappings_for_diff(meta.get("pgo_pi_mappings")) != _canonicalize_mappings_for_diff(auth_mappings):
        change_log.append("metadata.pgo_pi_mappings synced to ACCDB")
        meta["pgo_pi_mappings"] = auth_mappings
        changed = True
    elif auth_mappings and meta.get("pgo_pi_mappings") != auth_mappings:
        # Ensure full authoritative dicts (e.g. pi_description / igas format) are updated
        change_log.append("metadata.pgo_pi_mappings synced to ACCDB")
        meta["pgo_pi_mappings"] = auth_mappings
        changed = True

    # 2. Inspect and non-destructively update blueprint["course_outcomes"]
    auth_by_pi: Dict[str, Dict[str, Any]] = {}
    auth_by_pgo: Dict[str, List[Dict[str, Any]]] = {}
    for m in auth_mappings:
        if not isinstance(m, dict):
            continue
        pi_k = _normalize_pi_id(m.get("pi") or m.get("pi_id"))
        pgo_k = str(m.get("pgo_id") or "").strip().lower()
        if not pgo_k:
            raw_m_pgo = str(m.get("pgo") or "").strip()
            m_g = re.search(r"([a-m])\b", raw_m_pgo, re.I)
            pgo_k = m_g.group(1).lower() if m_g else (pi_k.split(".")[0] if pi_k else "")
        if pi_k:
            auth_by_pi[pi_k] = m
        if pgo_k:
            auth_by_pgo.setdefault(pgo_k, []).append(m)

    clos = bp.get("course_outcomes")
    if isinstance(clos, list):
        assigned_pis: Set[str] = set()
        # First pass: note PIs already valid in course_outcomes so multi-PI PGOs avoid collisions
        for co in clos:
            if not isinstance(co, dict):
                continue
            m_pi = re.search(r"\b([a-m]\.\d+)\b", str(co.get("performance_indicator") or ""), re.I)
            if m_pi:
                pi_val = m_pi.group(1).lower()
                if pi_val in auth_by_pi:
                    assigned_pis.add(pi_val)

        for idx, co in enumerate(clos):
            if not isinstance(co, dict):
                continue
            co_id = str(co.get("co_id") or f"CLO{idx + 1}").strip()

            raw_pgo = str(co.get("program_outcomes") or "").strip()
            m_pgo = re.search(r"(?:PGO\s*[-]?\s*)?([a-m])\b", raw_pgo, re.I)
            pgo_id = m_pgo.group(1).lower() if m_pgo else ""

            raw_pi = str(co.get("performance_indicator") or "").strip()
            m_pi = re.search(r"\b([a-m]\.\d+)\b", raw_pi, re.I)
            old_pi = m_pi.group(1).lower() if m_pi else ""
            if not pgo_id and old_pi:
                pgo_id = old_pi.split(".")[0]

            if not pgo_id:
                continue

            if old_pi and old_pi not in auth_by_pi and pgo_id in auth_by_pgo:
                # Stale PI for this PGO -> cascade to replacement PI from ACCDB
                candidates = auth_by_pgo[pgo_id]
                target_m = next(
                    (c for c in candidates if _normalize_pi_id(c.get("pi")) not in assigned_pis),
                    candidates[0],
                )
                new_pi = _normalize_pi_id(target_m.get("pi"))
                if not new_pi:
                    continue
                assigned_pis.add(new_pi)
                new_pi_desc = str(target_m.get("pi_description") or pi_desc_lookup.get(new_pi) or "").strip()
                new_perf_ind = f"{new_pi}. {new_pi_desc}".strip() if new_pi_desc else new_pi

                iga_tokens = norm_pi_iga.get(new_pi) or _normalize_iga_tokens(target_m.get("igas"))
                new_iga = ", ".join(iga_tokens)

                new_ied = str(target_m.get("ied") or "").strip().upper()
                pgo_desc = str(target_m.get("pgo_description") or pgo_desc_lookup.get(pgo_id) or "").strip()
                new_go_desc = (
                    pgo_desc
                    if (not pgo_desc or pgo_desc.lower().startswith(f"{pgo_id})"))
                    else f"{pgo_id}) {pgo_desc}"
                )

                # Non-destructive check on co["description"]
                cur_desc = str(co.get("description") or "").strip()
                old_defaults = _collect_default_pi_descriptions(old_pi, fresh_pgo_pi_tree=fresh_pgo_pi_tree)
                inline_old = re.sub(rf"^{re.escape(old_pi)}[\.\:\s-]+", "", raw_pi, flags=re.I).strip()
                if inline_old:
                    old_defaults.add(inline_old)
                desc_updated = False
                if (not cur_desc or cur_desc in old_defaults) and new_pi_desc:
                    co["description"] = new_pi_desc
                    desc_updated = True

                old_iga = str(co.get("iga_aligned") or "").strip()
                co["performance_indicator"] = new_perf_ind
                if new_iga:
                    co["iga_aligned"] = new_iga
                if new_ied:
                    co["ied"] = new_ied
                    co["ied_level"] = new_ied
                if new_go_desc:
                    co["graduate_outcome_desc"] = new_go_desc

                change_log.append(
                    f"{co_id}: PGO {pgo_id} PI {old_pi} -> {new_pi}; "
                    f"IGA '{old_iga}' -> '{co.get('iga_aligned', '')}'"
                    + ("; default description updated" if desc_updated else "; custom description preserved")
                )
                changed = True

            elif old_pi and old_pi in auth_by_pi:
                # PI is valid in ACCDB: check if iga_aligned is missing or stale vs PGO_PI_IGA
                target_m = auth_by_pi[old_pi]
                auth_iga_tokens = norm_pi_iga.get(old_pi) or _normalize_iga_tokens(target_m.get("igas"))
                if auth_iga_tokens:
                    cur_iga_tokens = _normalize_iga_tokens(co.get("iga_aligned"))
                    auth_iga_str = ", ".join(auth_iga_tokens)
                    if cur_iga_tokens != auth_iga_tokens:
                        old_iga = str(co.get("iga_aligned") or "").strip()
                        co["iga_aligned"] = auth_iga_str
                        change_log.append(f"{co_id}: PI {old_pi} iga_aligned '{old_iga}' -> '{auth_iga_str}'")
                        changed = True

    return changed, change_log
