"""
Isolated tests verifying that `curriculum_flowchart`, `cdio_iga_engine`, and `pgo_assessment`
dynamically reflect updated `accdb_curriculum` PGO/PI/IGA/Course data (including EE 415L
with PIs c.2, e.3, f.2, g.3, h.2 and e.3->['IGA4'], g.3->['IGA1','IGA2','IGA5'])
without stale cached or hardcoded overrides.
"""

import copy
import unittest
from unittest.mock import patch

import cdio_iga_engine
import curriculum_flowchart
import pgo_assessment


def _build_mock_pgo_pi_tree(include_pi_igas: bool = True):
    """Builds a minimal BSEE PGO-PI tree matching PGO-PI-IGA.accdb."""
    tree = [
        {
            "pgo_id": "c",
            "pgo": "c",
            "label": "PGO C: Sustainable Systems Innovation",
            "keyword": "Sustainable Systems Innovation",
            "description": "Design a system, component, or process to meet desired needs.",
            "pis": [
                {
                    "pi_id": "c.2",
                    "pi": "c.2",
                    "pgo_id": "c",
                    "pgo": "c",
                    "description": "Design a system or process based on various constraints",
                    "label": "c.2: Design a system or process based on various constraints",
                },
            ],
        },
        {
            "pgo_id": "e",
            "pgo": "e",
            "label": "PGO E: Critical Analysis & Complex Problem Solving",
            "keyword": "Critical Analysis & Complex Problem Solving",
            "description": "Identify, formulate, and solve engineering problems",
            "pis": [
                {
                    "pi_id": "e.2",
                    "pi": "e.2",
                    "pgo_id": "e",
                    "pgo": "e",
                    "description": "Apply concepts, theories, and principles in solving engineering problem(s).",
                    "label": "e.2: Apply concepts, theories, and principles in solving engineering problem(s).",
                },
                {
                    "pi_id": "e.3",
                    "pi": "e.3",
                    "pgo_id": "e",
                    "pgo": "e",
                    "description": "Solve specific engineering problem related to discipline.",
                    "label": "e.3: Solve specific engineering problem related to discipline.",
                },
            ],
        },
        {
            "pgo_id": "f",
            "pgo": "f",
            "label": "PGO F: Conscience-Guided Ethics & Accountability",
            "keyword": "Conscience-Guided Ethics & Accountability",
            "description": "Understand professional, social, and ethical responsibility",
            "pis": [
                {
                    "pi_id": "f.2",
                    "pi": "f.2",
                    "pgo_id": "f",
                    "pgo": "f",
                    "description": "Applies the principles of professional ethical standard and social responsibility to actual practice.",
                    "label": "f.2: Applies the principles of professional ethical standard and social responsibility to actual practice.",
                },
            ],
        },
        {
            "pgo_id": "g",
            "pgo": "g",
            "label": "PGO G: Global Technical Communication",
            "keyword": "Global Technical Communication",
            "description": "Communicate effectively",
            "pis": [
                {
                    "pi_id": "g.2",
                    "pi": "g.2",
                    "pgo_id": "g",
                    "pgo": "g",
                    "description": "Articulate the convention and style in written communication.",
                    "label": "g.2: Articulate the convention and style in written communication.",
                },
                {
                    "pi_id": "g.3",
                    "pi": "g.3",
                    "pgo_id": "g",
                    "pgo": "g",
                    "description": "Demonstrate proficiency in using graphs, tables, drawings, symbols, etc. applicable in the discipline.",
                    "label": "g.3: Demonstrate proficiency in using graphs, tables, drawings, symbols, etc. applicable in the discipline.",
                },
            ],
        },
        {
            "pgo_id": "h",
            "pgo": "h",
            "label": "PGO H: Community Transformation & Sustainability",
            "keyword": "Community Transformation & Sustainability",
            "description": "Understand the impact of engineering solutions.",
            "pis": [
                {
                    "pi_id": "h.2",
                    "pi": "h.2",
                    "pgo_id": "h",
                    "pgo": "h",
                    "description": "Describe engineering solutions in application to global, economic, environmental, and societal context.",
                    "label": "h.2: Describe engineering solutions in application to global, economic, environmental, and societal context.",
                },
            ],
        },
        {
            "pgo_id": "i",
            "pgo": "i",
            "label": "PGO I: Continuous Learning & Adaptive Growth",
            "keyword": "Continuous Learning & Adaptive Growth",
            "description": "Engage in life-long learning",
            "pis": [
                {
                    "pi_id": "i.1",
                    "pi": "i.1",
                    "pgo_id": "i",
                    "pgo": "i",
                    "description": "Demonstrate ability to learn independently.",
                    "label": "i.1: Demonstrate ability to learn independently.",
                },
            ],
        },
    ]
    pi_iga = {
        "c.2": ["IGA3", "IGA4", "IGA5"],
        "e.2": ["IGA5"],
        "e.3": ["IGA4"],
        "f.2": ["IGA4", "IGA5"],
        "g.2": ["IGA5"],
        "g.3": ["IGA1", "IGA2", "IGA5"],
        "h.2": ["IGA4", "IGA5"],
        "i.1": ["IGA1", "IGA4"],
    }
    if include_pi_igas:
        for pgo in tree:
            for pi in pgo["pis"]:
                pi["igas"] = list(pi_iga.get(pi["pi_id"], []))
    return tree, pi_iga


def _build_mock_bsee_courses():
    """Builds a minimal BSEE course list with updated EE 415L PIs and prerequisite/corequisite edges."""
    return [
        {
            "code": "EE 415",
            "title": "Distribution Systems and Substation Design",
            "description": "Design of primary and secondary distribution networks.",
            "lecture_units": 3,
            "lab_units": 0,
            "credit_units": "3.0 Units – Lecture",
            "lec_lab": "Lecture",
            "hours": "3 Hours/Week (3 hours Lecture)",
            "year_level": "Fourth Year",
            "semester": "1st Semester",
            "prereqs": "None",
            "coreqs": "EE 415L",
            "required_coreqs": [],
            "pgo_pi": "PGO c-c.2 [D]; PGO e-e.3 [D]; PGO f-f.2 [E]; PGO g-g.2 [E]; PGO h-h.2 [E]",
            "pgo_pi_mappings": [
                {"pgo": "PGO c", "pgo_id": "c", "pi": "c.2", "ied": "D", "ied_label": "Demonstrative", "igas": "IGA3, IGA4, IGA5"},
                {"pgo": "PGO e", "pgo_id": "e", "pi": "e.3", "ied": "D", "ied_label": "Demonstrative", "igas": "IGA4"},
                {"pgo": "PGO f", "pgo_id": "f", "pi": "f.2", "ied": "E", "ied_label": "Enabling", "igas": "IGA4, IGA5"},
                {"pgo": "PGO g", "pgo_id": "g", "pi": "g.2", "ied": "E", "ied_label": "Enabling", "igas": "IGA5"},
                {"pgo": "PGO h", "pgo_id": "h", "pi": "h.2", "ied": "E", "ied_label": "Enabling", "igas": "IGA4, IGA5"},
            ],
        },
        {
            "code": "EE 415L",
            "title": "Distribution Systems and Substation Design Lab",
            "description": "Laboratory component of Distribution Systems and Substation Design.",
            "lecture_units": 0,
            "lab_units": 1,
            "credit_units": "1.0 Units – Laboratory",
            "lec_lab": "Laboratory",
            "hours": "3 Hours/Week (3 hours Laboratory)",
            "year_level": "Fourth Year",
            "semester": "1st Semester",
            "prereqs": "None",
            "coreqs": "EE 415",
            "required_coreqs": ["EE 415"],
            "pgo_pi": "PGO c-c.2 [D]; PGO e-e.3 [E]; PGO f-f.2 [E]; PGO g-g.3 [E]; PGO h-h.2 [E]",
            "pgo_pi_mappings": [
                {"pgo": "PGO c", "pgo_id": "c", "pi": "c.2", "ied": "D", "ied_label": "Demonstrative", "igas": "IGA3, IGA4, IGA5"},
                {"pgo": "PGO e", "pgo_id": "e", "pi": "e.3", "ied": "E", "ied_label": "Enabling", "igas": "IGA4"},
                {"pgo": "PGO f", "pgo_id": "f", "pi": "f.2", "ied": "E", "ied_label": "Enabling", "igas": "IGA4, IGA5"},
                {"pgo": "PGO g", "pgo_id": "g", "pi": "g.3", "ied": "E", "ied_label": "Enabling", "igas": "IGA1, IGA2, IGA5"},
                {"pgo": "PGO h", "pgo_id": "h", "pi": "h.2", "ied": "E", "ied_label": "Enabling", "igas": "IGA4, IGA5"},
            ],
        },
        {
            "code": "EE 421",
            "title": "Research Project or Capstone Design",
            "description": "Capstone project.",
            "lecture_units": 0,
            "lab_units": 2,
            "credit_units": "2.0 Units – Laboratory",
            "lec_lab": "Laboratory",
            "hours": "6 Hours/Week (6 hours Laboratory)",
            "year_level": "Fourth Year",
            "semester": "2nd Semester",
            "prereqs": "EE 415, EE 415L",
            "coreqs": "None",
            "required_coreqs": [],
            "pgo_pi": "PGO i-i.1 [D]",
            "pgo_pi_mappings": [
                {"pgo": "PGO i", "pgo_id": "i", "pi": "i.1", "ied": "D", "ied_label": "Demonstrative", "igas": "IGA1, IGA4"},
            ],
        },
    ]


def _make_ee415l_course_doc(with_explicit_pis: bool = True):
    """Builds an in-memory EE 415L course document with Base-50 SA scores."""
    if with_explicit_pis:
        clos = [
            {
                "co_id": "CLO1",
                "description": "Design distribution feeder layout.",
                "program_outcomes": "PGO c",
                "performance_indicator": "c.2. Design a system or process based on various constraints",
                "ied_level": "D",
                "target_score_pct": 75.0,
                "target_class_pass_pct": 50.0,
            },
            {
                "co_id": "CLO2",
                "description": "Solve radial load-flow and voltage drop problems.",
                "program_outcomes": "PGO e",
                "performance_indicator": "e.3. Solve specific engineering problem related to discipline.",
                "ied_level": "E",
                "target_score_pct": 75.0,
                "target_class_pass_pct": 50.0,
            },
            {
                "co_id": "CLO3",
                "description": "Apply Philippine Distribution Code ethical standards.",
                "program_outcomes": "PGO f",
                "performance_indicator": "f.2. Applies the principles of professional ethical standard and social responsibility to actual practice.",
                "ied_level": "E",
                "target_score_pct": 75.0,
                "target_class_pass_pct": 50.0,
            },
            {
                "co_id": "CLO4",
                "description": "Prepare substation single-line diagrams and technical tables.",
                "program_outcomes": "PGO g",
                "performance_indicator": "g.3. Demonstrate proficiency in using graphs, tables, drawings, symbols, etc. applicable in the discipline.",
                "ied_level": "E",
                "target_score_pct": 75.0,
                "target_class_pass_pct": 50.0,
            },
            {
                "co_id": "CLO5",
                "description": "Assess reliability and sustainability impacts of substation siting.",
                "program_outcomes": "PGO h",
                "performance_indicator": "h.2. Describe engineering solutions in application to global, economic, environmental, and societal context.",
                "ied_level": "E",
                "target_score_pct": 75.0,
                "target_class_pass_pct": 50.0,
            },
        ]
    else:
        clos = [
            {
                "co_id": "CLO1",
                "description": "Laboratory synthesis matching ACCDB mappings.",
                "program_outcomes": "",
                "performance_indicator": "",
                "target_score_pct": 75.0,
                "target_class_pass_pct": 50.0,
            }
        ]

    items = []
    scores_pass = {}
    scores_mixed = {}
    for idx, co in enumerate(clos, 1):
        cid = co["co_id"]
        it_id = f"LAB{idx}"
        items.append({
            "item_id": it_id,
            "name": f"Lab Exercise {idx}",
            "max_score": 20.0,
            "co_id": cid,
            "weight_pct": round(100.0 / len(clos), 2),
            "clo_points": {cid: 20.0},
        })
        scores_pass[f"{it_id}__{cid}"] = 18.0  # Base-50 = 95.0
        scores_mixed[f"{it_id}__{cid}"] = 16.0 if cid in ("CLO1", "CLO2", "CLO4") else 6.0  # 90.0 vs 65.0

    return {
        "id": "c_sync_ee415l",
        "owner": "faculty_tano",
        "course_code": "EE 415L",
        "course_title": "Distribution Systems and Substation Design Lab",
        "section": "BSEE 4A",
        "program_code": "BSEE",
        "semester_ay": "1st Semester, A.Y. 2026-2027",
        "faculty_name": "Elwin Jay J. Tano",
        "blueprint": {
            "metadata": {
                "course_code": "EE 415L",
                "course_title": "Distribution Systems and Substation Design Lab",
                "section": "BSEE 4A",
                "program_code": "BSEE",
                "programs": ["BSEE"],
                "faculty_name": "Elwin Jay J. Tano",
                "semester_ay": "1st Semester, A.Y. 2026-2027",
            },
            "course_outcomes": clos,
            "categories": [
                {
                    "category_id": "SA1",
                    "term": "Midterm",
                    "assessment_type": "SA",
                    "assessment_code": "SA1",
                    "name": "Laboratory Summative Assessment",
                    "weight_pct": 100.0,
                    "items": items,
                }
            ],
            "students": [
                {"student_id": "2023-00011", "last_name": "Cruz", "first_name": "Maria", "scores": scores_pass},
                {"student_id": "2023-00012", "last_name": "Reyes", "first_name": "Jose", "scores": scores_mixed},
            ],
            "learning_plan": [],
        },
        "workflow": {"status": "approved", "cycle": 1, "signatures": {}},
    }


class TestCurriculumIgaCdioSync(unittest.TestCase):
    def test_01_curriculum_flowchart_reflects_updated_ee415l_pis_igas_and_links(self):
        tree, pi_iga = _build_mock_pgo_pi_tree(include_pi_igas=False)
        courses = _build_mock_bsee_courses()
        bundle = {"pgo_pi_tree": copy.deepcopy(tree), "pgo_pi_iga": dict(pi_iga), "courses": copy.deepcopy(courses)}

        with patch("accdb_curriculum.query_accdb_bsee_courses", return_value=copy.deepcopy(courses)), \
             patch("accdb_curriculum.get_accdb_pgo_pi_tree", return_value=copy.deepcopy(tree)), \
             patch("accdb_curriculum._load_cloud_curriculum_bundle", return_value=bundle):
            fc = curriculum_flowchart.get_curriculum_flowchart_data("BSEE")

        ee415l = next(c for c in fc["courses"] if c["code"] == "EE 415L")
        pi_list = [m["pi"] for m in ee415l["pgo_pi_mappings"]]
        self.assertEqual(pi_list, ["c.2", "e.3", "f.2", "g.3", "h.2"])
        self.assertNotIn("e.2", pi_list)
        self.assertNotIn("g.2", pi_list)

        by_pi = {m["pi"]: m for m in ee415l["pgo_pi_mappings"]}
        self.assertEqual(by_pi["e.3"]["igas"], "IGA4")
        self.assertEqual(by_pi["g.3"]["igas"], "IGA1, IGA2, IGA5")
        self.assertEqual(set(ee415l["iga_codes"]), {"IGA1", "IGA2", "IGA3", "IGA4", "IGA5"})

        # pgo_list should also be enriched from bundle pgo_pi_iga
        pgo_g = next(p for p in fc["pgo_list"] if p["pgo_id"] == "g")
        pi_g3 = next(pi for pi in pgo_g["pis"] if pi["pi_id"] == "g.3")
        self.assertEqual(pi_g3["igas"], ["IGA1", "IGA2", "IGA5"])

        # Prerequisite & Corequisite Flowchart edges remain accurate
        edge_tuples = {(e["source"], e["target"], e["type"]) for e in fc["edges"]}
        self.assertIn(("EE 415L", "EE 421", "prerequisite"), edge_tuples)
        self.assertIn(("EE 415", "EE 415L", "corequisite"), edge_tuples)
        self.assertIn("EE 421", ee415l["postrequisites"])

        # CDIO mappings derived cleanly from updated PGOs (c, e, f, g, h)
        self.assertTrue({"4.4", "2.1", "2.5", "3.2", "4.1"}.issubset(set(ee415l["cdio_codes"])))

    def test_02_cdio_iga_engine_uses_dynamic_pgo_pi_iga_over_static_tables(self):
        tree, pi_iga = _build_mock_pgo_pi_tree(include_pi_igas=False)
        courses = _build_mock_bsee_courses()
        bundle = {"pgo_pi_tree": copy.deepcopy(tree), "pgo_pi_iga": dict(pi_iga), "courses": copy.deepcopy(courses)}
        doc_explicit = _make_ee415l_course_doc(with_explicit_pis=True)
        doc_fallback = _make_ee415l_course_doc(with_explicit_pis=False)

        # (a) Dynamic resolution from bundle["pgo_pi_iga"] overriding static program_structures.py (where g.3 was only IGA4)
        with patch("accdb_curriculum.query_accdb_bsee_courses", return_value=copy.deepcopy(courses)), \
             patch("accdb_curriculum.get_accdb_pgo_pi_tree", return_value=copy.deepcopy(tree)), \
             patch("accdb_curriculum._load_cloud_curriculum_bundle", return_value=bundle):
            rep = cdio_iga_engine.compute_course_cdio_iga_report(doc_explicit)

        iga_map = {r["code"]: r for r in rep["iga_results"]}
        # g.3 -> ['IGA1', 'IGA2', 'IGA5'] must attach CLO4 to IGA1, IGA2, and IGA5
        self.assertEqual(iga_map["IGA1"]["aligned_clos"], ["CLO4"])
        self.assertEqual(iga_map["IGA2"]["aligned_clos"], ["CLO4"])
        # e.3 -> ['IGA4'] attaches CLO2 ONLY to IGA4 (not IGA2/IGA5!)
        self.assertIn("CLO2", iga_map["IGA4"]["aligned_clos"])
        self.assertNotIn("CLO2", iga_map["IGA2"]["aligned_clos"])
        self.assertNotIn("CLO2", iga_map["IGA5"]["aligned_clos"])
        # CLO4 (95.0 & 90.0) -> IGA1 avg_score = 92.5, attainment 100.0%
        self.assertEqual(iga_map["IGA1"]["avg_score"], 92.5)
        self.assertEqual(iga_map["IGA1"]["attainment_rate_pct"], 100.0)

        # (b) Dynamic resolution from get_accdb_pgo_pi_tree()[].pis[].igas when bundle is None
        tree_with_igas, _ = _build_mock_pgo_pi_tree(include_pi_igas=True)
        with patch("accdb_curriculum.query_accdb_bsee_courses", return_value=copy.deepcopy(courses)), \
             patch("accdb_curriculum.get_accdb_pgo_pi_tree", return_value=copy.deepcopy(tree_with_igas)), \
             patch("accdb_curriculum._load_cloud_curriculum_bundle", return_value=None):
            rep_tree = cdio_iga_engine.compute_course_cdio_iga_report(doc_explicit)
        iga_tree_map = {r["code"]: r for r in rep_tree["iga_results"]}
        self.assertEqual(iga_tree_map["IGA1"]["aligned_clos"], ["CLO4"])
        self.assertEqual(iga_tree_map["IGA2"]["aligned_clos"], ["CLO4"])

        # (c) Empty CLO PGO/PI strings fall back to updated EE 415L ACCDB mappings (c.2, e.3, f.2, g.3, h.2)
        with patch("accdb_curriculum.query_accdb_bsee_courses", return_value=copy.deepcopy(courses)), \
             patch("accdb_curriculum.get_accdb_pgo_pi_tree", return_value=copy.deepcopy(tree_with_igas)), \
             patch("accdb_curriculum._load_cloud_curriculum_bundle", return_value=bundle):
            rep_fb = cdio_iga_engine.compute_course_cdio_iga_report(doc_fallback)
        iga_fb_map = {r["code"]: r for r in rep_fb["iga_results"]}
        for g_code in ("IGA1", "IGA2", "IGA3", "IGA4", "IGA5"):
            self.assertEqual(iga_fb_map[g_code]["aligned_clos"], ["CLO1"])

    def test_03_pgo_assessment_and_dashboard_reflect_updated_ee415l_pis_and_igas(self):
        tree, pi_iga = _build_mock_pgo_pi_tree(include_pi_igas=False)
        courses = _build_mock_bsee_courses()
        bundle = {"pgo_pi_tree": copy.deepcopy(tree), "pgo_pi_iga": dict(pi_iga), "courses": copy.deepcopy(courses)}
        doc = _make_ee415l_course_doc(with_explicit_pis=True)
        # Add an extra CLO aligned to i.1 to verify PI-i.1 lookup works cleanly in program_directory
        doc["blueprint"]["course_outcomes"].append({
            "co_id": "CLO6",
            "description": "Engage in continuous self-directed study.",
            "program_outcomes": "PGO i",
            "performance_indicator": "i.1. Demonstrate ability to learn independently.",
            "ied_level": "E",
            "target_score_pct": 75.0,
            "target_class_pass_pct": 50.0,
        })

        dean_user = {
            "username": "dean_cataytay",
            "full_name": "Dr. Joie Cataytay",
            "role": "faculty",
            "workflow_roles": ["dean"],
            "program_codes": ["*"],
        }
        faculty_user = {
            "username": "faculty_tano",
            "full_name": "Elwin Jay J. Tano",
            "role": "faculty",
            "workflow_roles": ["faculty"],
            "program_codes": ["EE"],
        }

        with patch("accdb_curriculum.query_accdb_bsee_courses", return_value=copy.deepcopy(courses)), \
             patch("accdb_curriculum.get_accdb_pgo_pi_tree", return_value=copy.deepcopy(tree)), \
             patch("accdb_curriculum._load_cloud_curriculum_bundle", return_value=bundle), \
             patch("courses_store.list_all_workflow_courses", return_value=[{"doc_raw": doc}]), \
             patch("courses_store.list_courses", return_value={"courses": [{"id": doc["id"]}]}), \
             patch("courses_store.find_course", return_value=doc):
            rep_dean = pgo_assessment.build_pgo_assessment_report(dean_user)
            rep_fac = pgo_assessment.build_pgo_assessment_report(faculty_user)
            dash = cdio_iga_engine.build_iga_cdio_dashboard(faculty_user)

        for rep in (rep_dean, rep_fac):
            aligned_pis = {p["pi_id"]: p for p in rep["pis"] if p["is_aligned"]}
            self.assertEqual(set(aligned_pis.keys()), {"c.2", "e.3", "f.2", "g.3", "h.2", "i.1"})
            self.assertNotIn("e.2", aligned_pis)
            self.assertNotIn("g.2", aligned_pis)
            self.assertEqual(aligned_pis["e.3"]["igas"], ["IGA4"])
            self.assertEqual(aligned_pis["g.3"]["igas"], ["IGA1", "IGA2", "IGA5"])

            ee_dir = next(p for p in rep["program_directory"]["programs"] if p["program_code"] == "EE")
            dir_pis = {
                pi["pi_code"]: pi
                for pg in ee_dir["pgos"]
                for pi in pg["pis"]
            }
            self.assertEqual(dir_pis["e.3"]["igas"], "IGA4")
            self.assertEqual(dir_pis["g.3"]["igas"], "IGA1, IGA2, IGA5")
            self.assertTrue(dir_pis["i.1"]["is_aligned"])

        iga_doms = {d["code"]: d for d in dash["iga_dashboard"]["domains"]}
        self.assertEqual(iga_doms["IGA1"]["course_count"], 1)
        self.assertEqual(iga_doms["IGA2"]["course_count"], 1)
        self.assertEqual(iga_doms["IGA5"]["course_count"], 1)
        self.assertEqual(iga_doms["IGA1"]["avg_score"], 92.5)


if __name__ == "__main__":
    unittest.main()
