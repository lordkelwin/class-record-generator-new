import builtins
import copy
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

os.environ["USE_FIREBASE"] = "false"

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import accdb_curriculum
from scripts import sync_accdb_and_courses


class TestAccdbSyncAndCascade(unittest.TestCase):
    def setUp(self):
        accdb_curriculum._CACHED_CLOUD_BUNDLE = None
        accdb_curriculum._CACHED_BSEE_COURSES = None
        accdb_curriculum._CACHED_PGO_PI_TREE = None
        accdb_curriculum._CACHED_IGAS = None
        accdb_curriculum._CACHED_PGO_PI_IGA = None

    def test_fresh_bundle_matches_accdb_and_includes_igas(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "accdb_curriculum_bundle.json")
            bundle = accdb_curriculum.export_accdb_cloud_bundle(output_path=out_path, write_file=True)
            self.assertTrue(os.path.exists(out_path))

            self.assertEqual(bundle["source"], "PGO-PI-IGA.accdb")
            self.assertEqual(bundle["pgo_count"], 13)
            self.assertEqual(bundle["courses_count"], 81)
            self.assertEqual(len(bundle["igas"]), 5)
            self.assertEqual(
                [x["iga_id"] for x in bundle["igas"]],
                ["IGA1", "IGA2", "IGA3", "IGA4", "IGA5"],
            )
            for row in bundle["igas"]:
                self.assertTrue(row["keyword"])
                self.assertTrue(row["description"])

            total_pi_iga_links = sum(len(v) for v in bundle["pgo_pi_iga"].values())
            self.assertEqual(total_pi_iga_links, 50)
            self.assertEqual(bundle["pgo_pi_iga"]["e.3"], ["IGA4"])
            self.assertEqual(bundle["pgo_pi_iga"]["g.3"], ["IGA4"])

            ee415l = next(c for c in bundle["courses"] if c["code"] == "EE 415L")
            self.assertEqual(
                ee415l["pgo_pi"],
                "PGO c-c.2 [D]; PGO e-e.3 [E]; PGO f-f.2 [E]; PGO g-g.3 [E]; PGO h-h.2 [E]",
            )
            pis = {m["pi"]: m for m in ee415l["pgo_pi_mappings"]}
            self.assertIn("e.3", pis)
            self.assertIn("g.3", pis)
            self.assertNotIn("e.2", pis)
            self.assertNotIn("g.2", pis)
            self.assertEqual(pis["e.3"]["igas"], "IGA4")
            self.assertEqual(pis["g.3"]["igas"], "IGA4")

        # Also verify committed data/accdb_curriculum_bundle.json matches
        committed_path = os.path.join(ROOT_DIR, "data", "accdb_curriculum_bundle.json")
        with open(committed_path, "r", encoding="utf-8") as f:
            committed = json.load(f)
        diff = accdb_curriculum.diff_accdb_against_bundle(bundle, committed)
        self.assertFalse(diff["summary"]["has_changes"], f"Committed bundle out of sync: {diff}")

        # Verify program_catalogs/courses_ee.py static literal for EE 415L
        ee_py_path = os.path.join(ROOT_DIR, "program_catalogs", "courses_ee.py")
        with open(ee_py_path, "r", encoding="utf-8") as f:
            ee_py_src = f.read()
        self.assertIn("PGO c-c.2 [D]; PGO e-e.3 [E]; PGO f-f.2 [E]; PGO g-g.3 [E]; PGO h-h.2 [E]", ee_py_src)

    def test_diff_accdb_against_bundle_detects_ee415l_pi_transitions(self):
        fresh = accdb_curriculum.export_accdb_cloud_bundle(write_file=False)
        old = copy.deepcopy(fresh)
        old["exported_at"] = "2026-01-01T00:00:00"

        # Identical content with different timestamp must show no changes
        same_diff = accdb_curriculum.diff_accdb_against_bundle(fresh, old)
        self.assertFalse(same_diff["summary"]["has_changes"])

        # Simulate stale EE 415L (e.2 & g.2), stale tree PI, and stale IGA
        ee415l_old = next(c for c in old["courses"] if c["code"] == "EE 415L")
        ee415l_old["pgo_pi"] = "PGO c-c.2 [D]; PGO e-e.2 [E]; PGO f-f.2 [E]; PGO g-g.2 [E]; PGO h-h.2 [E]"
        for m in ee415l_old["pgo_pi_mappings"]:
            if m["pi"] == "e.3":
                m["pi"] = "e.2"
                m["igas"] = "IGA5"
            elif m["pi"] == "g.3":
                m["pi"] = "g.2"
                m["igas"] = "IGA5"
        old["pgo_pi_iga"]["e.3"] = ["IGA5"]
        old["pgo_pi_tree"][0]["pis"][0]["description"] = "Old description"

        diff = accdb_curriculum.diff_accdb_against_bundle(fresh, old)
        self.assertTrue(diff["summary"]["has_changes"])
        self.assertEqual(diff["summary"]["courses_modified"], 1)
        self.assertEqual(diff["summary"]["tree_changes"], 1)
        self.assertEqual(diff["summary"]["iga_changes"], 1)

        cd = diff["course_diffs"][0]
        self.assertEqual(cd["code"], "EE 415L")
        self.assertEqual(cd["status"], "modified")
        transitions = {(t["pgo_id"], t["old_pi"], t["new_pi"]) for t in cd["pi_transitions"]}
        self.assertEqual(transitions, {("e", "e.2", "e.3"), ("g", "g.2", "g.3")})

    def test_merge_accdb_into_course_doc_non_destructive_and_preserves_non_bsee(self):
        fresh = accdb_curriculum.export_accdb_cloud_bundle(write_file=False)
        fresh_by_code = {c["code"]: c for c in fresh["courses"]}
        fresh_tree = fresh["pgo_pi_tree"]
        fresh_pi_iga = fresh["pgo_pi_iga"]

        custom_desc = "Custom faculty outcome: Simulate distribution feeders and protection relays."
        students_fixture = [{"student_id": "2023-00101", "name": "Dela Cruz, Juan", "scores": {"Q1": 28}}]
        categories_fixture = [{"name": "Midterm", "items": [{"item_id": "Q1", "max_score": 30}]}]
        attendance_fixture = {"2026-09-01": {"2023-00101": "Present"}}
        workflow_fixture = {"status": "approved", "dean_approved_by": "dean_rejas"}
        ack_fixture = {"2023-00101": {"acknowledged_at": "2026-09-05T10:00:00"}}
        clo_wf_fixture = {"status": "submitted"}
        cqi_fixture = {"status": "submitted", "action_items": ["Add feeder simulation lab"]}

        ee415l_doc = {
            "id": "ee415l_doc_1",
            "course_code": "EE 415L",
            "program_code": "EE",
            "workflow": copy.deepcopy(workflow_fixture),
            "workflow_status": "approved",
            "acknowledgments": copy.deepcopy(ack_fixture),
            "clo_report_workflow": copy.deepcopy(clo_wf_fixture),
            "cqi_plan": copy.deepcopy(cqi_fixture),
            "blueprint": {
                "metadata": {
                    "course_code": "EE 415L",
                    "pgo_pi": "PGO c-c.2 [D]; PGO e-e.2 [E]; PGO f-f.2 [E]; PGO g-g.2 [E]; PGO h-h.2 [E]",
                    "pgo_pi_mappings": [],
                },
                "course_outcomes": [
                    {
                        "co_id": "CLO1",
                        "description": "Design distribution system models.",
                        "program_outcomes": "PGO c",
                        "graduate_outcome_desc": "c) Design a system...",
                        "performance_indicator": "c.2. Design a system or process based on various constraints",
                        "iga_aligned": "",  # missing -> should autofill from PGO_PI_IGA
                        "ied_level": "D",
                        "ied": "D",
                    },
                    {
                        "co_id": "CLO2",
                        "description": custom_desc,  # custom faculty text -> MUST be preserved!
                        "program_outcomes": "PGO e",
                        "graduate_outcome_desc": "e) Identify, formulate, and solve engineering problems",
                        "performance_indicator": "e.2. Apply concepts, theories, and principles in solving engineering problem(s).",
                        "iga_aligned": "IGA5",
                        "ied_level": "I",
                        "ied": "I",
                    },
                    {
                        "co_id": "CLO3",
                        # Verbatim old default description -> MUST update to e.3 / g.3 default!
                        "description": "Articulate the convention and style in written communication that conveys complete thought and information.",
                        "program_outcomes": "PGO g",
                        "graduate_outcome_desc": "g) Communicate effectively",
                        "performance_indicator": "g.2. Articulate the convention and style in written communication that conveys complete thought and information.",
                        "iga_aligned": "IGA5",
                        "ied_level": "E",
                        "ied": "E",
                    },
                ],
                "students": copy.deepcopy(students_fixture),
                "categories": copy.deepcopy(categories_fixture),
                "attendance": copy.deepcopy(attendance_fixture),
            },
        }

        changed, log = accdb_curriculum.merge_accdb_into_course_doc(
            ee415l_doc,
            fresh_courses_by_code=fresh_by_code,
            fresh_pgo_pi_tree=fresh_tree,
            fresh_pgo_pi_iga=fresh_pi_iga,
        )
        self.assertTrue(changed)
        self.assertTrue(len(log) >= 4)

        bp = ee415l_doc["blueprint"]
        self.assertEqual(
            bp["metadata"]["pgo_pi"],
            "PGO c-c.2 [D]; PGO e-e.3 [E]; PGO f-f.2 [E]; PGO g-g.3 [E]; PGO h-h.2 [E]",
        )
        self.assertEqual(len(bp["metadata"]["pgo_pi_mappings"]), 5)

        clo1, clo2, clo3 = bp["course_outcomes"]
        # CLO1: valid PI c.2 gets missing IGA autofilled
        self.assertEqual(clo1["iga_aligned"], "IGA3, IGA4, IGA5")
        # CLO2: e.2 -> e.3, IGA4, IED E, custom description preserved!
        self.assertEqual(clo2["performance_indicator"], "e.3. Solve specific engineering problem related to discipline.")
        self.assertEqual(clo2["iga_aligned"], "IGA4")
        self.assertEqual(clo2["ied"], "E")
        self.assertEqual(clo2["ied_level"], "E")
        self.assertEqual(clo2["description"], custom_desc)
        # CLO3: g.2 -> g.3, IGA4, default description updated!
        self.assertEqual(
            clo3["performance_indicator"],
            "g.3. Demonstrate proficiency in using graphs, tables, drawings, symbols, etc. applicable in the discipline.",
        )
        self.assertEqual(clo3["iga_aligned"], "IGA4")
        self.assertEqual(
            clo3["description"],
            "Demonstrate proficiency in using graphs, tables, drawings, symbols, etc. applicable in the discipline.",
        )

        # Protected fields untouched
        self.assertEqual(bp["students"], students_fixture)
        self.assertEqual(bp["categories"], categories_fixture)
        self.assertEqual(bp["attendance"], attendance_fixture)
        self.assertEqual(ee415l_doc["workflow"], workflow_fixture)
        self.assertEqual(ee415l_doc["workflow_status"], "approved")
        self.assertEqual(ee415l_doc["acknowledgments"], ack_fixture)
        self.assertEqual(ee415l_doc["clo_report_workflow"], clo_wf_fixture)
        self.assertEqual(ee415l_doc["cqi_plan"], cqi_fixture)

        # Idempotent on second run
        changed2, log2 = accdb_curriculum.merge_accdb_into_course_doc(
            ee415l_doc,
            fresh_courses_by_code=fresh_by_code,
            fresh_pgo_pi_tree=fresh_tree,
            fresh_pgo_pi_iga=fresh_pi_iga,
        )
        self.assertFalse(changed2)
        self.assertEqual(log2, [])

        # Non-BSEE course (AGEn 2) must remain untouched
        agen2_doc = {
            "id": "agen2_doc",
            "course_code": "AGEn 2",
            "program_code": "ABE",
            "blueprint": {
                "metadata": {"course_code": "AGEn 2", "pgo_pi": "PGO7-PI1 [I]"},
                "course_outcomes": [{"co_id": "CLO1", "performance_indicator": "7.1", "iga_aligned": "IGA1"}],
            },
        }
        agen2_before = copy.deepcopy(agen2_doc)
        c_agen, l_agen = accdb_curriculum.merge_accdb_into_course_doc(
            agen2_doc,
            fresh_courses_by_code=fresh_by_code,
            fresh_pgo_pi_tree=fresh_tree,
            fresh_pgo_pi_iga=fresh_pi_iga,
        )
        self.assertFalse(c_agen)
        self.assertEqual(l_agen, [])
        self.assertEqual(agen2_doc, agen2_before)

    def test_portable_mdbtools_fallback_when_pyodbc_unavailable(self):
        real_import = builtins.__import__

        def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "pyodbc":
                raise ImportError("No pyodbc on Linux")
            return real_import(name, globals, locals, fromlist, level)

        csv_tables = {
            "PGO": "ID,PGO ID,PGO Keyword,PGO Description\n1,e,Critical Analysis,Identify and solve problems\n",
            "PI": "ID,PGO ID,PI ID,PI Description\n1,e,e.3.,Solve specific engineering problem related to discipline.\n",
            "IGA": "ID,IGA ID,IGA Keywords,IGA Description\n1,IGA4,Lifelong Learning,Continuous development\n",
            "PGO_PI_IGA": "ID,PI ID,IGA ID\n1,e.3.,IGA4\n",
            "IED": "ID,IED ID,IED Name\n1,E,Enabling\n",
            "Courses_EE": (
                "ID,Course Code,Course Title,Course Description,Lecture Units,Laboratory Units,Year Level,Semester\n"
                "1,EE 415L,Distribution Systems and Substation Design Lab,Lab desc,0,1,4,1\n"
            ),
            "Course_PI": "ID,Course Code,PI ID,IED ID\n1,EE 415L,e.3.,E\n",
            "Prereq_Coreq": "ID,Course Code,Prereq Code,Coreq Code\n1,EE 415L,None,EE 415\n",
            "Semester": "ID,Semester\n1,1\n",
        }

        def fake_which(cmd):
            if cmd in ("mdb-tables", "mdb-export"):
                return f"/usr/bin/{cmd}"
            return None

        def fake_run(cmd, **kwargs):
            exe = cmd[0]
            if exe.endswith("mdb-tables"):
                return subprocess.CompletedProcess(cmd, 0, stdout="\n".join(csv_tables.keys()) + "\n", stderr="")
            if exe.endswith("mdb-export"):
                tbl = cmd[2]
                return subprocess.CompletedProcess(cmd, 0, stdout=csv_tables.get(tbl, ""), stderr="")
            raise AssertionError(f"Unexpected command: {cmd}")

        with patch("builtins.__import__", side_effect=fake_import), \
             patch("shutil.which", side_effect=fake_which), \
             patch("subprocess.run", side_effect=fake_run):
            accdb_curriculum._CACHED_BSEE_COURSES = None
            accdb_curriculum._CACHED_PGO_PI_TREE = None
            courses = accdb_curriculum.query_accdb_bsee_courses(force_refresh=True)
            tree = accdb_curriculum.get_accdb_pgo_pi_tree(force_refresh=True)

        self.assertEqual(len(courses), 1)
        self.assertEqual(courses[0]["code"], "EE 415L")
        self.assertEqual(courses[0]["pgo_pi"], "PGO e-e.3 [E]")
        self.assertEqual(courses[0]["pgo_pi_mappings"][0]["igas"], "IGA4")
        self.assertEqual(tree[0]["pis"][0]["pi_id"], "e.3")

    def test_portable_bundle_fallback_when_all_accdb_drivers_unavailable(self):
        real_import = builtins.__import__

        def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name in ("pyodbc", "access_parser"):
                raise ImportError(f"No {name}")
            return real_import(name, globals, locals, fromlist, level)

        with patch("builtins.__import__", side_effect=fake_import), \
             patch("shutil.which", return_value=None):
            accdb_curriculum._CACHED_CLOUD_BUNDLE = None
            accdb_curriculum._CACHED_BSEE_COURSES = None
            accdb_curriculum._CACHED_PGO_PI_TREE = None
            courses = accdb_curriculum.query_accdb_bsee_courses(force_refresh=True)
            tree = accdb_curriculum.get_accdb_pgo_pi_tree(force_refresh=True)
            igas = accdb_curriculum.get_accdb_igas(force_refresh=True)

        self.assertEqual(len(courses), 81)
        self.assertEqual(len(tree), 13)
        self.assertEqual(len(igas), 5)

    def test_sync_script_dry_run_and_firestore_apply_mock(self):
        fresh = accdb_curriculum.export_accdb_cloud_bundle(write_file=False)
        stale_bundle = copy.deepcopy(fresh)
        stale_ee415l = next(c for c in stale_bundle["courses"] if c["code"] == "EE 415L")
        stale_ee415l["pgo_pi"] = "PGO c-c.2 [D]; PGO e-e.2 [E]; PGO f-f.2 [E]; PGO g-g.2 [E]; PGO h-h.2 [E]"

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_bundle = os.path.join(tmpdir, "bundle.json")
            with open(tmp_bundle, "w", encoding="utf-8") as f:
                json.dump(stale_bundle, f)

            tmp_db = os.path.join(tmpdir, "catalog.db")
            conn = sqlite3.connect(tmp_db)
            conn.execute(
                "CREATE TABLE courses (program_code TEXT, course_code TEXT, course_title TEXT, "
                "credit_units TEXT, prerequisites TEXT, corequisites TEXT, description TEXT, pgo_pi TEXT)"
            )
            conn.execute(
                "INSERT INTO courses VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "BSEE",
                    "EE 415L",
                    "Distribution Systems and Substation Design Lab",
                    "1.0 Units \u2013 Laboratory",
                    "None",
                    "EE 415",
                    stale_ee415l["description"],
                    stale_ee415l["pgo_pi"],
                ),
            )
            conn.commit()
            conn.close()

            # Mock Firestore documents: curriculum_master/bsee + 2 courses (EE 415L stale, AGEn 2 non-BSEE)
            fs_bsee_doc = {
                "name": "projects/p/databases/(default)/documents/curriculum_master/bsee",
                "fields": {k: sync_accdb_and_courses._to_fs_val(v) for k, v in stale_bundle.items()},
            }
            fs_courses_list = {
                "documents": [
                    {
                        "name": "projects/p/databases/(default)/documents/courses/course_ee415l_1",
                        "fields": {
                            "id": sync_accdb_and_courses._to_fs_val("course_ee415l_1"),
                            "course_code": sync_accdb_and_courses._to_fs_val("EE 415L"),
                            "program_code": sync_accdb_and_courses._to_fs_val("EE"),
                            "workflow": sync_accdb_and_courses._to_fs_val({"status": "approved"}),
                            "blueprint": sync_accdb_and_courses._to_fs_val({
                                "metadata": {
                                    "course_code": "EE 415L",
                                    "pgo_pi": stale_ee415l["pgo_pi"],
                                    "pgo_pi_mappings": [],
                                },
                                "course_outcomes": [
                                    {
                                        "co_id": "CLO2",
                                        "description": "Custom faculty text",
                                        "program_outcomes": "PGO e",
                                        "performance_indicator": "e.2. Apply concepts...",
                                        "iga_aligned": "IGA5",
                                        "ied": "E",
                                        "ied_level": "E",
                                    }
                                ],
                                "students": [{"student_id": "2023-1", "scores": {"Q1": 20}}],
                            }),
                        },
                    },
                    {
                        "name": "projects/p/databases/(default)/documents/courses/course_agen2_1",
                        "fields": {
                            "id": sync_accdb_and_courses._to_fs_val("course_agen2_1"),
                            "course_code": sync_accdb_and_courses._to_fs_val("AGEn 2"),
                            "program_code": sync_accdb_and_courses._to_fs_val("ABE"),
                            "blueprint": sync_accdb_and_courses._to_fs_val({
                                "metadata": {"course_code": "AGEn 2", "pgo_pi": "PGO7-PI1 [I]"},
                                "course_outcomes": [{"co_id": "CLO1", "performance_indicator": "7.1"}],
                            }),
                        },
                    },
                ]
            }

            patched_calls = []

            def fake_get(url, headers=None, params=None, timeout=None):
                resp = MagicMock()
                resp.ok = True
                resp.status_code = 200
                if url.endswith("/curriculum_master/bsee"):
                    resp.json.return_value = fs_bsee_doc
                elif url.endswith("/courses"):
                    resp.json.return_value = fs_courses_list
                else:
                    resp.status_code = 404
                    resp.ok = False
                return resp

            def fake_patch(url, headers=None, params=None, json=None, timeout=None):
                patched_calls.append({"url": url, "params": params, "json": json})
                resp = MagicMock()
                resp.ok = True
                resp.status_code = 200
                return resp

            with patch.object(sync_accdb_and_courses, "_get_gcloud_access_token", return_value="fake-token"), \
                 patch("requests.get", side_effect=fake_get), \
                 patch("requests.patch", side_effect=fake_patch):
                # 1. Dry run must not PATCH Firestore or overwrite tmp_bundle
                dry_res = sync_accdb_and_courses.run_sync(
                    apply=False,
                    firestore=True,
                    bundle_path=tmp_bundle,
                    db_path=tmp_db,
                )
                self.assertEqual(len(patched_calls), 0)
                self.assertEqual(len(dry_res["firestore_affected_courses"]), 1)
                self.assertEqual(dry_res["firestore_affected_courses"][0]["id"], "course_ee415l_1")

                # 2. Apply + Firestore must PATCH curriculum_master/bsee and ONLY blueprint on course_ee415l_1
                sync_accdb_and_courses.run_sync(
                    apply=True,
                    firestore=True,
                    bundle_path=tmp_bundle,
                    db_path=tmp_db,
                )

            self.assertEqual(len(patched_calls), 2)
            master_patch, course_patch = patched_calls
            self.assertTrue(master_patch["url"].endswith("/curriculum_master/bsee"))
            self.assertTrue(course_patch["url"].endswith("/courses/course_ee415l_1"))
            self.assertEqual(course_patch["params"], [("updateMask.fieldPaths", "blueprint")])
            self.assertEqual(list(course_patch["json"]["fields"].keys()), ["blueprint"])


if __name__ == "__main__":
    unittest.main()
