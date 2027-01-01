"""
Non-destructive verification suite for the 'Load Existing Approved Syllabus' feature:
  1. Discovery, course-code normalization (EE 211 / EE211 / ee-211), newest-first
     sorting, strict approval filtering, ownership tagging, and has_cqi_plan flag.
  2. RBAC cross-program 403 enforcement & sanitized preview (zero e-signatures,
     rosters, scores, workflows, MID-02/07, or bypass logs).
  3. Deep-clone isolation (editing clone never mutates source), fresh internal ID
     remapping (preserving CLO <-> Assessment <-> TOS/Rubric links), and full
     workflow/signature/bypass/student/score reset + PST provenance.
  4. Overwrite confirmation (409 -> 200), In Review / Approved lock guards (423),
     and atomic POST /api/courses with source_syllabus_id (no orphan on 403).
  5. Non-blocking prior CQI Plan & curriculum drift advisories.
  6. Frontend JS, HTML & SW v14 syntax and contract checks.

Runs completely isolated against mocked stores / temp data with USE_FIREBASE=0.
"""

import copy
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["USE_FIREBASE"] = "false"

import app as app_mod
import approved_syllabus_loader as loader
import auth
import courses_store
import db_persistence

REPO_ROOT = Path(__file__).resolve().parent.parent


def _users():
    return {
        "fac_ee": {
            "username": "fac_ee",
            "full_name": "Engr. Juan Dela Cruz",
            "email": "juan@usep.edu.ph",
            "role": "faculty",
            "workflow_roles": ["faculty"],
            "program_codes": ["EE"],
            "can_access_faculty_tools": True,
            "must_change_password": False,
        },
        "fac_ee_peer": {
            "username": "fac_ee_peer",
            "full_name": "Engr. Peer EE",
            "email": "peer@usep.edu.ph",
            "role": "faculty",
            "workflow_roles": ["faculty"],
            "program_codes": ["EE"],
            "can_access_faculty_tools": True,
            "must_change_password": False,
        },
        "fac_ce": {
            "username": "fac_ce",
            "full_name": "Engr. CE Faculty",
            "email": "ce@usep.edu.ph",
            "role": "faculty",
            "workflow_roles": ["faculty"],
            "program_codes": ["CE"],
            "can_access_faculty_tools": True,
            "must_change_password": False,
        },
        "dean_coe": {
            "username": "dean_coe",
            "full_name": "Dr. Joie D. Cataytay",
            "email": "dean@usep.edu.ph",
            "role": "dean",
            "workflow_roles": ["dean", "faculty"],
            "program_codes": ["*"],
            "can_access_faculty_tools": True,
            "must_change_password": False,
        },
    }


def _make_course(
    cid,
    owner="fac_ee",
    course_code="EE 211",
    program_code="EE",
    semester_ay="1st Semester, A.Y. 2025-2026",
    wf_status="approved",
    approved_at="2025-08-15T10:00:00+08:00",
    with_sensitive=True,
    with_cqi=False,
    units="3.0 Units",
    prereqs="MATH 121",
    section="EE 2A",
):
    is_app = wf_status == "approved"
    bp = {
        "metadata": {
            "course_code": course_code,
            "course_title": "Electrical Circuits 1",
            "program_code": program_code,
            "programs": [program_code],
            "section": section,
            "semester_ay": semester_ay,
            "faculty_name": "Engr. Juan Dela Cruz" if owner == "fac_ee" else "Engr. Peer EE",
            "course_description": f"Approved description from {semester_ay}",
            "credit_units": units,
            "prerequisites": prereqs,
            "corequisites": "EE 211L",
            "midterm_weight": 50.0,
            "finals_weight": 50.0,
            "grading_system_type": "two_term",
            "syllabus_assessment_activities": [
                {"code": "SA1", "type": "Summative", "activity": "Quizzes", "weight_pct": 40, "clo_aligned": "CLO1", "rubric_id": "rub_src_1"},
                {"code": "SA2", "type": "Summative", "activity": "Exams", "weight_pct": 60, "clo_aligned": "CLO1, CLO2", "rubric_id": "rub_src_1"},
            ],
            "learning_plan_table": [
                {"ilo": "Orientation", "clo": "", "time_frame": "1 hour", "topics": "Intro", "tla": "Lecture", "required_reading": "Handbook", "assessment_activities": "N/A"},
                {"ilo": "Solve KVL/KCL", "clo": "CLO1", "time_frame": "6 hours", "topics": "Mesh/Nodal", "tla": "PBL", "required_reading": "Sadiku", "assessment_activities": "SA1"},
            ],
            "references_table": [{"ref_no": "Ref01", "citation": "Alexander & Sadiku"}],
            "policies_table": [{"policy": "Attendance", "details": "80% required"}],
            "course_assessment_plan": [{"code": "SA1", "component_name": "Quizzes (40%)", "clo_plans": {"CLO1": "Written"}}],
            "clo_report_data": {"stale": True},
        },
        "course_outcomes": [
            {"co_id": "CLO1", "clo_uid": "clo_src_1", "description": "Analyze DC circuits", "program_outcomes": "PGO a", "iga_aligned": "IGA2", "ied_level": "E"},
            {"co_id": "CLO2", "clo_uid": "clo_src_2", "description": "Analyze AC circuits", "program_outcomes": "PGO e", "iga_aligned": "IGA3", "ied_level": "D"},
        ],
        "categories": [
            {
                "category_id": "cat_src_1",
                "term": "Midterm",
                "assessment_type": "SA",
                "assessment_code": "SA1",
                "name": "Quizzes",
                "weight_pct": 40.0,
                "items": [{"item_id": "Q1", "item_uid": "item_src_1", "name": "Quiz 1", "co_id": "CLO1", "max_score": 50, "weight_pct": 40.0}],
            }
        ],
        "rubrics": [
            {"rubric_id": "rub_src_1", "title": "Problem Solving Rubric", "clo_ids": ["CLO1", "CLO2"], "criteria": [{"name": "Setup", "weight_pct": 100}]}
        ],
        "students": ([{"student_id": "2025-0001", "name": "Private Student", "scores": {"Q1": 45}}] if with_sensitive else []),
        "clo_report": ({"remarks_by_clo": {"CLO1": "Private old CLO report"}} if with_sensitive else {}),
        "cqi_plan": ({"action_plan": "Add guided nodal drills for next term.", "targeted_clos": ["CLO1"]} if with_cqi else {}),
    }
    doc = {
        "id": cid,
        "course_id": cid,
        "owner": owner,
        "course_code": course_code,
        "course_title": "Electrical Circuits 1",
        "program_code": program_code,
        "programs": [program_code],
        "section": section,
        "semester_ay": semester_ay,
        "faculty_name": bp["metadata"]["faculty_name"],
        "blueprint": bp,
        "workflow": {
            "status": wf_status,
            "is_locked": is_app or wf_status.startswith("for_"),
            "is_approved": is_app,
            "dean_approved": is_app,
            "approved_at": approved_at if is_app else None,
            "dean_approved_at": approved_at if is_app else None,
            "signatures": ([{"role_key": "dean", "signature_data": "data:image/png;base64,SECRET"}] if with_sensitive else []),
            "bypass_audit_log": ([{"reason": "old bypass"}] if with_sensitive else []),
            "approved_under_ack_bypass": bool(with_sensitive and is_app),
            "ack_rate_at_bypass": 60.0 if (with_sensitive and is_app) else None,
        },
        "workflow_status": wf_status,
        "is_locked": is_app or wf_status.startswith("for_"),
        "is_approved": is_app,
        "dean_approved": is_app,
        "author_signature_snapshot": "data:image/png;base64,AUTHOR_SECRET" if with_sensitive else None,
        "student_acknowledgments": [{"student_id": "2025-0001", "signed": True}] if with_sensitive else [],
        "evaluation_form": {"remarks": "private MID-02"} if with_sensitive else {},
        "bypass_audit_log": [{"reason": "old top bypass"}] if with_sensitive else [],
        "approval_requests": [{"status": "Approved"}] if with_sensitive else [],
        "attendance_sessions": [{"id": "att_1"}] if with_sensitive else [],
        "assessment_uploads": [{"id": "up_1"}] if with_sensitive else [],
        "tos": {
            "rows": [{"id": "tos_src_1", "topic": "Mesh", "co_id": "CLO1", "rubric_id": "rub_src_1"}],
            "signatures": [{"role": "dean", "signature_data": "SECRET_TOS"}],
        },
        "tos_workflow": {"status": "approved", "signatures": [{"role": "dean"}]},
        "approved_under_ack_bypass": bool(with_sensitive and is_app),
        "ack_rate_at_bypass": 60.0 if (with_sensitive and is_app) else None,
    }
    return doc


def _make_blank_draft(cid="c_target_draft", owner="fac_ee", course_code="EE 211", section="EE 2B", sem="1st Semester, A.Y. 2026-2027"):
    return {
        "id": cid,
        "course_id": cid,
        "owner": owner,
        "course_code": course_code,
        "course_title": "Electrical Circuits 1",
        "program_code": "EE",
        "programs": ["EE"],
        "section": section,
        "semester_ay": sem,
        "schedule": "TTh 10:00 AM",
        "room": "EE-305",
        "faculty_name": "Engr. Juan Dela Cruz",
        "blueprint": {
            "metadata": {
                "course_code": course_code,
                "course_title": "Electrical Circuits 1",
                "program_code": "EE",
                "programs": ["EE"],
                "section": section,
                "semester_ay": sem,
                "schedule": "TTh 10:00 AM",
                "room": "EE-305",
                "course_description": "",
            },
            "course_outcomes": [],
            "categories": [],
            "rubrics": [],
            "students": [],
        },
        "workflow": {"status": "draft", "cycle": 1, "is_locked": False, "is_approved": False, "dean_approved": False, "signatures": [], "history": []},
        "workflow_status": "draft",
        "is_locked": False,
        "is_approved": False,
        "dean_approved": False,
    }


class TestLoadApprovedSyllabus(unittest.TestCase):
    def setUp(self):
        self.users = _users()
        self.store = {
            "c_ee_old": _make_course("c_ee_old", owner="fac_ee", course_code="EE 211", semester_ay="1st Semester, A.Y. 2024-2025", approved_at="2024-08-10T09:00:00+08:00"),
            "c_ee_new": _make_course("c_ee_new", owner="fac_ee_peer", course_code="ee-211", semester_ay="2nd Semester, A.Y. 2025-2026", approved_at="2026-01-12T09:00:00+08:00", with_cqi=True, units="4.0 Units"),
            "c_ee_draft": _make_course("c_ee_draft", owner="fac_ee", course_code="EE211", semester_ay="1st Semester, A.Y. 2026-2027", wf_status="draft"),
            "c_ee_rev": _make_course("c_ee_rev", owner="fac_ee", course_code="EE211", semester_ay="1st Semester, A.Y. 2026-2027", wf_status="for_dean_approval"),
            "c_ee_ret": _make_course("c_ee_ret", owner="fac_ee", course_code="EE211", semester_ay="1st Semester, A.Y. 2026-2027", wf_status="returned"),
            "c_ce_app": _make_course("c_ce_app", owner="fac_ce", course_code="EE 211", program_code="CE", semester_ay="1st Semester, A.Y. 2025-2026"),
            "c_target_draft": _make_blank_draft("c_target_draft"),
            "c_target_edited": _make_course("c_target_edited", owner="fac_ee", wf_status="draft", with_sensitive=False),
            "c_target_review": _make_course("c_target_review", owner="fac_ee", wf_status="for_program_head", with_sensitive=False),
            "c_target_locked": _make_course("c_target_locked", owner="fac_ee", wf_status="approved", with_sensitive=False),
        }
        self.saved = []

    def _find(self, cid):
        d = self.store.get(cid)
        return copy.deepcopy(d) if d else None

    def _save(self, doc, **kwargs):
        cp = copy.deepcopy(doc)
        self.store[cp["id"]] = cp
        self.saved.append(cp["id"])
        return cp

    def test_01_discovery_normalization_sorting_and_filtering(self):
        with mock.patch.object(courses_store, "list_all_workflow_courses", return_value=list(self.store.values())), \
             mock.patch.object(db_persistence, "get_cqi_plan_db", return_value=None), \
             mock.patch.object(db_persistence, "get_archived_cqi_cycle_by_course_db", return_value=None):
            # 0 matching
            none_found = loader.list_approved_syllabus_candidates(self.users["fac_ee"], "MATH 999")
            self.assertEqual(none_found, [])

            # EE211 matches both "ee-211" and "EE 211", excludes draft/in_review/returned/locked CE
            cands = loader.list_approved_syllabus_candidates(self.users["fac_ee"], "EE211", exclude_course_id="c_target_locked")
            ids = [c["course_id"] for c in cands]
            self.assertEqual(ids, ["c_ee_new", "c_ee_old"])
            self.assertEqual(cands[0]["ownership_scope"], "Same Program")
            self.assertEqual(cands[0]["scope_label"], "Program Reference")
            self.assertTrue(cands[0]["has_cqi_plan"])
            self.assertEqual(cands[1]["ownership_scope"], "Your Syllabus")
            self.assertEqual(cands[1]["scope_label"], "Your Syllabus")
            self.assertFalse(cands[1]["has_cqi_plan"])
            # Summary excludes sensitive fields
            for c in cands:
                for bad in ("students", "scores", "signature_data", "signatures"):
                    self.assertNotIn(bad, c)

    def test_02_rbac_and_sanitized_preview(self):
        client = app_mod.app.test_client()
        with mock.patch.object(app_mod, "current_user", return_value=self.users["fac_ee"]), \
             mock.patch.object(auth, "current_user", return_value=self.users["fac_ee"]), \
             mock.patch.object(auth, "is_session_idle_expired", return_value=False), \
             mock.patch.object(courses_store, "list_all_workflow_courses", return_value=list(self.store.values())), \
             mock.patch.object(courses_store, "find_course", side_effect=self._find):
            r_cross = client.get("/api/syllabi/approved-candidates?course_code=EE211&program_code=CE")
            self.assertEqual(r_cross.status_code, 403)

            r_prev_cross = client.get("/api/syllabi/approved-candidates/c_ce_app/preview")
            self.assertEqual(r_prev_cross.status_code, 403)

            r_prev = client.get("/api/syllabi/approved-candidates/c_ee_new/preview")
            self.assertEqual(r_prev.status_code, 200)
            self.assertIn("no-store", r_prev.headers.get("Cache-Control", ""))
            raw_json = r_prev.get_data(as_text=True)
            for forbidden in ("Private Student", "SECRET", "SECRET_TOS", "private MID-02", "old bypass", "Private old CLO report", "AUTHOR_SECRET"):
                self.assertNotIn(forbidden, raw_json, f"Preview leaked sensitive data: {forbidden}")
            prev = r_prev.get_json()["preview"]
            self.assertEqual(len(prev["course_outcomes"]), 2)
            self.assertTrue(prev["has_cqi_plan"])

    def test_03_deep_clone_isolation_id_remap_and_full_strip_reset(self):
        source_before = copy.deepcopy(self.store["c_ee_new"])
        with mock.patch.object(db_persistence, "get_cqi_plan_db", return_value=None), \
             mock.patch.object(db_persistence, "get_archived_cqi_cycle_by_course_db", return_value=None):
            cloned, advisories = loader.clone_approved_syllabus_into_course(
                self.users["fac_ee"], self.store["c_target_draft"], self.store["c_ee_new"], confirm_replace_draft=False
            )

        # Mutate cloned draft heavily and verify source is 100% untouched
        cloned["blueprint"]["course_outcomes"][0]["description"] = "MODIFIED IN CLONE"
        cloned["blueprint"]["metadata"]["course_description"] = "NEW TERM DESC"
        self.assertEqual(self.store["c_ee_new"], source_before)

        # Fresh internal UIDs with preserved rubric_id mapping
        self.assertNotEqual(cloned["blueprint"]["course_outcomes"][0]["clo_uid"], "clo_src_1")
        self.assertNotEqual(cloned["blueprint"]["categories"][0]["category_id"], "cat_src_1")
        self.assertNotEqual(cloned["blueprint"]["categories"][0]["items"][0]["item_uid"], "item_src_1")
        new_rub_id = cloned["blueprint"]["rubrics"][0]["rubric_id"]
        self.assertNotEqual(new_rub_id, "rub_src_1")
        self.assertEqual(cloned["blueprint"]["metadata"]["syllabus_assessment_activities"][0]["rubric_id"], new_rub_id)
        self.assertEqual(cloned["tos"]["rows"][0]["rubric_id"], new_rub_id)
        self.assertNotEqual(cloned["tos"]["rows"][0]["id"], "tos_src_1")

        # Preserves target offering metadata & binds current faculty
        self.assertEqual(cloned["id"], "c_target_draft")
        self.assertEqual(cloned["section"], "EE 2B")
        self.assertEqual(cloned["semester_ay"], "1st Semester, A.Y. 2026-2027")
        self.assertEqual(cloned["schedule"], "TTh 10:00 AM")
        self.assertEqual(cloned["room"], "EE-305")
        self.assertEqual(cloned["blueprint"]["metadata"]["faculty_name"], "Engr. Juan Dela Cruz")

        # Complete workflow/signature/bypass/operational reset
        self.assertEqual(cloned["workflow"]["status"], "draft")
        self.assertFalse(cloned["is_locked"])
        self.assertFalse(cloned["dean_approved"])
        self.assertFalse(cloned["approved_under_ack_bypass"])
        self.assertIsNone(cloned["ack_rate_at_bypass"])
        self.assertIsNone(cloned["author_signature_snapshot"])
        self.assertEqual(cloned["workflow"]["signatures"], [])
        self.assertEqual(cloned["blueprint"]["students"], [])
        self.assertEqual(cloned["blueprint"]["clo_report"], {})
        self.assertEqual(cloned["blueprint"]["cqi_plan"], {})
        self.assertEqual(cloned["blueprint"]["metadata"]["course_assessment_plan"], [])
        for stripped_key in ("student_acknowledgments", "evaluation_form", "bypass_audit_log", "approval_requests", "attendance_sessions", "assessment_uploads"):
            self.assertNotIn(stripped_key, cloned)

        # Provenance & non-blocking advisories
        prov = cloned["syllabus_provenance"]
        self.assertEqual(prov["cloned_from_course_id"], "c_ee_new")
        self.assertIn("PST", prov["cloned_at_pst"])
        adv_types = {a["type"] for a in advisories}
        self.assertIn("prior_cqi_plan", adv_types)

    def test_04_overwrite_confirm_lock_guards_and_create_endpoint(self):
        client = app_mod.app.test_client()
        with mock.patch.object(app_mod, "current_user", return_value=self.users["fac_ee"]), \
             mock.patch.object(auth, "current_user", return_value=self.users["fac_ee"]), \
             mock.patch.object(auth, "is_session_idle_expired", return_value=False), \
             mock.patch.object(courses_store, "find_course", side_effect=self._find), \
             mock.patch.object(courses_store, "save_course_doc", side_effect=self._save), \
             mock.patch.object(db_persistence, "get_cqi_plan_db", return_value=None), \
             mock.patch.object(db_persistence, "get_archived_cqi_cycle_by_course_db", return_value=None):
            # 409 confirmation required on non-empty draft
            r_409 = client.post("/api/courses/c_target_edited/load-approved-syllabus", json={"source_syllabus_id": "c_ee_old"})
            self.assertEqual(r_409.status_code, 409)
            self.assertTrue(r_409.get_json()["requires_confirmation"])

            # 200 with confirm_replace_draft=True
            r_200 = client.post("/api/courses/c_target_edited/load-approved-syllabus", json={"source_syllabus_id": "c_ee_old", "confirm_replace_draft": True})
            self.assertEqual(r_200.status_code, 200)
            self.assertEqual(r_200.get_json()["workflow"]["status"], "draft")
            self.assertIn("c_target_edited", self.saved)
            self.assertNotIn("c_ee_old", self.saved)

            # 423 Locked on In Review and Approved targets
            r_rev = client.post("/api/courses/c_target_review/load-approved-syllabus", json={"source_syllabus_id": "c_ee_old", "confirm_replace_draft": True})
            self.assertEqual(r_rev.status_code, 423)
            r_lck = client.post("/api/courses/c_target_locked/load-approved-syllabus", json={"source_syllabus_id": "c_ee_old", "confirm_replace_draft": True})
            self.assertEqual(r_lck.status_code, 423)

            # POST /api/courses with unauthorized cross-program source -> 403 and NO orphan created
            with mock.patch.object(courses_store, "create_course") as mock_create:
                r_bad_create = client.post("/api/courses", json={"course_code": "EE 211", "source_syllabus_id": "c_ce_app"})
                self.assertEqual(r_bad_create.status_code, 403)
                mock_create.assert_not_called()

    def test_05_frontend_js_html_and_sw_v14_contracts(self):
        js_path = REPO_ROOT / "static" / "approved_syllabus_loader.js"
        sw_path = REPO_ROOT / "static" / "sw.js"
        html_path = REPO_ROOT / "templates" / "index.html"
        js_txt = js_path.read_text(encoding="utf-8")
        sw_txt = sw_path.read_text(encoding="utf-8")
        html_txt = html_path.read_text(encoding="utf-8")

        for tok in ("window.ApprovedSyllabusLoader", "90dvh", "overflow-y: auto", "[data-theme=\"dark\"]", "_isLoadingApprovedSyllabus", "Replace Current Draft", "Your Approved Syllabi", "Program Approved Syllabi"):
            self.assertIn(tok, js_txt, f"Missing '{tok}' in approved_syllabus_loader.js")
        self.assertIn("usep-obe-static-v14", sw_txt)
        self.assertIn("'/static/approved_syllabus_loader.js'", sw_txt)
        for tok in ("btnLoadApprovedSyllabus", "syllabusProvenanceBanner", "addCourseApprovedSyllabusBox", "approved_syllabus_loader.js?v=20270101d"):
            self.assertIn(tok, html_txt, f"Missing '{tok}' in templates/index.html")

        node = shutil.which("node")
        self.assertIsNotNone(node)
        for p in (js_path, sw_path):
            r = subprocess.run([node, "--check", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"{p.name} failed node --check: {r.stderr}")


if __name__ == "__main__":
    unittest.main()
