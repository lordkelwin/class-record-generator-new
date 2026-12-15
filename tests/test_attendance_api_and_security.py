"""
Tests for Attendance API routes, RBAC, Public QR Check-In exemptions,
Service Worker bypass, signed __session anti-proxy device lock, No-Class / Make-Up /
End-Session finalization, manual overrides, and Excel/PDF exports.

Runs completely isolated using USE_FIREBASE=false and tempfile.TemporaryDirectory()
so production data/ is never modified.
"""

import hashlib
import json
import os
import re
import secrets
import sqlite3
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack, closing
from datetime import timedelta
from unittest.mock import patch

from jinja2 import ChoiceLoader, DictLoader
from werkzeug.security import generate_password_hash

import app as flask_app
import auth
import config
import courses_store
import db_persistence
import session_tracker
import time_utils


_CAUTION_MSG = (
    "Attendance has already been recorded on this device for this class session. "
    "Only one student attendance per device is permitted."
)


def _build_test_course_doc(course_id: str = "att_course_1", owner: str = "faculty_owner") -> dict:
    return {
        "course_id": course_id,
        "owner": owner,
        "authors": [{"username": owner, "full_name": "Prof. Owner"}],
        "blueprint": {
            "metadata": {
                "course_code": "EE 311",
                "course_title": "Electromagnetics I",
                "section": "EE 3A",
                "instructor_name": "Prof. Owner",
                "semester_ay": "1st Sem SY 2026-2027",
            },
            "students": [
                {"student_id": "2024-00101", "name": "Dela Cruz, Juan", "full_name": "Juan Dela Cruz"},
                {"student_id": "2024-00102", "name": "Santos, Maria", "full_name": "Maria Santos"},
                {"student_id": "2024-00103", "name": "Reyes, Pedro", "full_name": "Pedro Reyes"},
            ],
        },
    }


def _install_attendance_shims_if_needed(stack: ExitStack, tmp_db_path: str) -> None:
    """
    If running in an isolated pre-merge worktree where attendance_engine.py,
    qr_codegen.py, db_persistence.*_attendance_session*, or templates/attendance_checkin.html
    are owned by sibling workers and not yet merged, install a faithful in-test
    implementation backed by tmp_db_path. Post-merge, real modules & templates are used.
    """
    if not hasattr(db_persistence, "save_attendance_session_db"):
        def _att_conn():
            conn = sqlite3.connect(tmp_db_path, timeout=15.0)
            conn.row_factory = sqlite3.Row
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS attendance_sessions (
                    session_id TEXT PRIMARY KEY,
                    course_id TEXT NOT NULL,
                    session_token TEXT UNIQUE NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT,
                    updated_at TEXT
                )
                """
            )
            conn.commit()
            return conn

        def save_attendance_session_db(sess: dict) -> dict:
            rec = json.loads(json.dumps(sess))
            now_iso = time_utils.now_iso()
            rec.setdefault("created_at", now_iso)
            rec["updated_at"] = now_iso
            with closing(_att_conn()) as conn:
                conn.execute(
                    """
                    INSERT INTO attendance_sessions (session_id, course_id, session_token, payload_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(session_id) DO UPDATE SET
                        course_id=excluded.course_id,
                        session_token=excluded.session_token,
                        payload_json=excluded.payload_json,
                        updated_at=excluded.updated_at
                    """,
                    (
                        rec["session_id"],
                        rec["course_id"],
                        rec["session_token"],
                        json.dumps(rec),
                        rec["created_at"],
                        rec["updated_at"],
                    ),
                )
                conn.commit()
            return rec

        def get_attendance_session_db(session_id: str):
            with closing(_att_conn()) as conn:
                row = conn.execute(
                    "SELECT payload_json FROM attendance_sessions WHERE session_id = ?",
                    (session_id,),
                ).fetchone()
            return json.loads(row["payload_json"]) if row else None

        def get_attendance_session_by_token_db(session_token: str):
            with closing(_att_conn()) as conn:
                row = conn.execute(
                    "SELECT payload_json FROM attendance_sessions WHERE session_token = ?",
                    (session_token,),
                ).fetchone()
            return json.loads(row["payload_json"]) if row else None

        def list_attendance_sessions_db(course_id: str):
            with closing(_att_conn()) as conn:
                rows = conn.execute(
                    "SELECT payload_json FROM attendance_sessions WHERE course_id = ? ORDER BY created_at ASC",
                    (course_id,),
                ).fetchall()
            return [json.loads(r["payload_json"]) for r in rows]

        def delete_attendance_session_db(session_id: str) -> bool:
            with closing(_att_conn()) as conn:
                cur = conn.execute("DELETE FROM attendance_sessions WHERE session_id = ?", (session_id,))
                conn.commit()
                return cur.rowcount > 0

        for name, fn in (
            ("save_attendance_session_db", save_attendance_session_db),
            ("get_attendance_session_db", get_attendance_session_db),
            ("get_attendance_session_by_token_db", get_attendance_session_by_token_db),
            ("list_attendance_sessions_db", list_attendance_sessions_db),
            ("delete_attendance_session_db", delete_attendance_session_db),
        ):
            stack.enter_context(patch.object(db_persistence, name, fn, create=True))

    if "qr_codegen" not in sys.modules:
        try:
            import qr_codegen  # noqa: F401
        except ImportError:
            qr_mod = types.ModuleType("qr_codegen")
            qr_mod.generate_qr_svg = lambda data, module_size=8, quiet_zone=4: (
                f'<svg xmlns="http://www.w3.org/2000/svg" data-url="{data}"><rect fill="#FFFFFF"/></svg>'
            )
            stack.enter_context(patch.dict(sys.modules, {"qr_codegen": qr_mod}))

    if "attendance_engine" not in sys.modules:
        try:
            import attendance_engine  # noqa: F401
        except ImportError:
            eng = types.ModuleType("attendance_engine")

            def _students_list(doc: dict) -> list:
                return ((doc.get("blueprint") or {}).get("students") or [])

            def format_pst_timestamp(val) -> str:
                return time_utils.format_pst(val, "%b %d, %Y %I:%M:%S %p PST")

            def evaluate_time_window(sess: dict, now_dt=None) -> dict:
                if sess.get("status") != "active":
                    return {
                        "elapsed_seconds": 0,
                        "elapsed_minutes": 0.0,
                        "present_remaining_sec": 0,
                        "tardy_remaining_sec": 0,
                        "window_status": "Absent",
                        "is_open": False,
                    }
                now_dt = now_dt or time_utils.now_manila()
                started = time_utils.parse_manila_dt(sess.get("started_at")) or now_dt
                elapsed_sec = max(0, int((now_dt - started).total_seconds()))
                elapsed_min = elapsed_sec / 60.0
                p_cut = int(sess.get("present_cutoff_min", 15))
                t_cut = int(sess.get("tardy_cutoff_min", 30))
                if elapsed_min <= p_cut:
                    w_status, is_open = "Present", True
                elif elapsed_min <= t_cut:
                    w_status, is_open = "Tardy", True
                else:
                    w_status, is_open = "Absent", False
                return {
                    "elapsed_seconds": elapsed_sec,
                    "elapsed_minutes": round(elapsed_min, 2),
                    "present_remaining_sec": max(0, p_cut * 60 - elapsed_sec),
                    "tardy_remaining_sec": max(0, t_cut * 60 - elapsed_sec),
                    "window_status": w_status,
                    "is_open": is_open,
                }

            def lookup_enrolled_student(doc: dict, sid_input: str):
                target = str(sid_input or "").strip().lower()
                for st in _students_list(doc):
                    if str(st.get("student_id") or "").strip().lower() == target:
                        return {
                            "student_id": st.get("student_id"),
                            "full_name": st.get("full_name") or st.get("name") or "",
                        }
                return None

            def create_qr_session(
                doc: dict,
                owner_user: dict,
                session_date: str = "",
                session_type: str = "regular",
                present_cutoff_min: int = 15,
                tardy_cutoff_min: int = 30,
                start_time: str = "",
                label: str = "",
            ) -> dict:
                meta = (doc.get("blueprint") or {}).get("metadata") or {}
                now_iso = time_utils.now_iso()
                sess = {
                    "session_id": f"att_{secrets.token_hex(6)}",
                    "course_id": doc.get("course_id"),
                    "course_code": meta.get("course_code", ""),
                    "course_title": meta.get("course_title", ""),
                    "section": meta.get("section", ""),
                    "instructor_name": meta.get("instructor_name", ""),
                    "owner_username": (owner_user or {}).get("username", ""),
                    "session_date": session_date or time_utils.now_manila().strftime("%Y-%m-%d"),
                    "session_type": session_type,
                    "session_label": label or start_time,
                    "no_class_reason": "",
                    "session_token": secrets.token_urlsafe(24),
                    "started_at": now_iso,
                    "ended_at": "",
                    "status": "active",
                    "present_cutoff_min": present_cutoff_min,
                    "tardy_cutoff_min": tardy_cutoff_min,
                    "records": {},
                    "device_locks": {},
                }
                return db_persistence.save_attendance_session_db(sess)

            def create_no_class_session(doc: dict, owner_user: dict, session_date: str, reason: str = "Holiday", custom_note: str = "") -> dict:
                meta = (doc.get("blueprint") or {}).get("metadata") or {}
                sess = {
                    "session_id": f"att_{secrets.token_hex(6)}",
                    "course_id": doc.get("course_id"),
                    "course_code": meta.get("course_code", ""),
                    "session_date": session_date,
                    "session_type": "no_class",
                    "session_label": custom_note or reason,
                    "no_class_reason": f"{reason}: {custom_note}" if custom_note else reason,
                    "session_token": secrets.token_urlsafe(24),
                    "started_at": time_utils.now_iso(),
                    "ended_at": time_utils.now_iso(),
                    "status": "no_class",
                    "present_cutoff_min": 0,
                    "tardy_cutoff_min": 0,
                    "records": {},
                    "device_locks": {},
                }
                return db_persistence.save_attendance_session_db(sess)

            def record_qr_checkin(session_rec: dict, doc: dict, student_id: str, att_device_id: str = "", device_fingerprint: str = "", now_dt=None):
                win = evaluate_time_window(session_rec, now_dt=now_dt)
                if not win["is_open"]:
                    return 410, {"error": "Attendance session is closed or expired."}

                st = lookup_enrolled_student(doc, student_id)
                if not st:
                    return 404, {"error": "Student not enrolled."}

                norm_sid = str(st["student_id"]).strip().lower()
                records = session_rec.setdefault("records", {})
                locks = session_rec.setdefault("device_locks", {})

                lock_keys = []
                if att_device_id:
                    lock_keys.append("sess:" + hashlib.sha256(att_device_id.encode("utf-8")).hexdigest())
                if device_fingerprint:
                    lock_keys.append("fp:" + hashlib.sha256(device_fingerprint.encode("utf-8")).hexdigest())

                for lk in lock_keys:
                    existing_sid = locks.get(lk)
                    if existing_sid and existing_sid != norm_sid:
                        return 409, {
                            "error": _CAUTION_MSG,
                            "code": "device_already_used",
                            "already_confirmed": records.get(existing_sid, {"student_id": existing_sid}),
                        }
                if norm_sid in records:
                    # Same device -> already_recorded, different device -> 409 duplicate
                    locked_here = any(locks.get(lk) == norm_sid for lk in lock_keys)
                    if locked_here:
                        return 200, {"success": True, "already_recorded": True, "receipt": records[norm_sid]}
                    return 409, {"error": "Attendance already recorded for this Student ID."}

                now_iso = time_utils.now_iso()
                vhash = hashlib.sha256(f"{session_rec['session_id']}|{norm_sid}|{now_iso}".encode()).hexdigest()[:12]
                rec = {
                    "student_id": st["student_id"],
                    "full_name": st["full_name"],
                    "status": win["window_status"],
                    "checked_in_at": now_iso,
                    "checked_in_display_pst": format_pst_timestamp(now_iso),
                    "verification_hash": vhash,
                    "signature_data": "data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=",
                }
                records[norm_sid] = rec
                for lk in lock_keys:
                    locks[lk] = norm_sid
                db_persistence.save_attendance_session_db(session_rec)
                return 200, {"success": True, "receipt": rec}

            def finalize_session_absences(session_rec: dict, doc: dict) -> dict:
                if session_rec.get("status") == "no_class":
                    return session_rec
                records = session_rec.setdefault("records", {})
                now_iso = time_utils.now_iso()
                for st in _students_list(doc):
                    sid = str(st.get("student_id") or "").strip()
                    key = sid.lower()
                    if key and key not in records:
                        records[key] = {
                            "student_id": sid,
                            "full_name": st.get("full_name") or st.get("name") or "",
                            "status": "Absent",
                            "checked_in_at": "",
                            "checked_in_display_pst": "",
                            "verification_hash": "",
                        }
                session_rec["status"] = "closed"
                session_rec["ended_at"] = now_iso
                return db_persistence.save_attendance_session_db(session_rec)

            def set_manual_attendance_record(session_rec: dict, doc: dict, student_id: str, status_val: str, actor_user: dict) -> dict:
                st = lookup_enrolled_student(doc, student_id)
                if not st:
                    raise ValueError("Student not found")
                key = str(st["student_id"]).strip().lower()
                records = session_rec.setdefault("records", {})
                now_iso = time_utils.now_iso()
                records[key] = {
                    "student_id": st["student_id"],
                    "full_name": st["full_name"],
                    "status": status_val,
                    "checked_in_at": now_iso,
                    "checked_in_display_pst": format_pst_timestamp(now_iso),
                    "verification_hash": "manual",
                    "updated_by": (actor_user or {}).get("username", ""),
                }
                return db_persistence.save_attendance_session_db(session_rec)

            def build_course_attendance_summary(doc: dict, sessions: list, base_url: str = "") -> dict:
                conducted = [s for s in sessions if s.get("status") != "no_class"]
                active = next((s for s in reversed(sessions) if s.get("status") == "active"), None)
                return {
                    "course_id": doc.get("course_id"),
                    "sessions": sessions,
                    "conducted_count": len(conducted),
                    "no_class_count": len([s for s in sessions if s.get("status") == "no_class"]),
                    "active_session": active,
                    "active_checkin_url": f"{base_url}/attendance/check-in/{active['session_token']}" if active else "",
                    "students": _students_list(doc),
                }

            def export_attendance_excel_bytes(doc: dict, sessions: list) -> bytes:
                return b"PK\x03\x04FAKE_XLSX_BYTES"

            def export_attendance_pdf_bytes(doc: dict, sessions: list) -> bytes:
                return b"%PDF-1.4\n%FAKE_PDF_BYTES\n%%EOF"

            eng.format_pst_timestamp = format_pst_timestamp
            eng.evaluate_time_window = evaluate_time_window
            eng.lookup_enrolled_student = lookup_enrolled_student
            eng.create_qr_session = create_qr_session
            eng.create_no_class_session = create_no_class_session
            eng.record_qr_checkin = record_qr_checkin
            eng.finalize_session_absences = finalize_session_absences
            eng.set_manual_attendance_record = set_manual_attendance_record
            eng.build_course_attendance_summary = build_course_attendance_summary
            eng.export_attendance_excel_bytes = export_attendance_excel_bytes
            eng.export_attendance_pdf_bytes = export_attendance_pdf_bytes
            stack.enter_context(patch.dict(sys.modules, {"attendance_engine": eng}))

    tmpl_path = os.path.join(flask_app.app.root_path, "templates", "attendance_checkin.html")
    if not os.path.exists(tmpl_path):
        stub_html = (
            "<!doctype html><html><body>"
            "{% if invalid_session %}<h1>Invalid Attendance Session</h1>"
            "{% else %}<h1>{{ course_info.course_code }}</h1>"
            "<span id='csrf'>{{ csrf_token() }}</span>"
            "{% if existing_receipt %}<div id='existing'>{{ existing_receipt.student_id }}</div>{% endif %}"
            "{% endif %}</body></html>"
        )
        orig_loader = flask_app.app.jinja_loader
        choice = ChoiceLoader([orig_loader, DictLoader({"attendance_checkin.html": stub_html})])
        stack.enter_context(patch.object(flask_app.app, "jinja_loader", choice))


class TestAttendanceApiAndSecurity(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = self._tmp.name
        self.db_path = os.path.join(self.tmp_dir, "att_test.db")
        self.users_file = os.path.join(self.tmp_dir, "users.json")
        self.course_doc = _build_test_course_doc()
        self.courses_mem = {self.course_doc["course_id"]: self.course_doc}

        self.test_users = {
            "faculty_owner": {
                "full_name": "Prof. Owner",
                "email": "owner@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": [],
                "password_hash": generate_password_hash("Password123!"),
                "must_change_password": False,
            },
            "faculty_other": {
                "full_name": "Prof. Other",
                "email": "other@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": [],
                "password_hash": generate_password_hash("Password123!"),
                "must_change_password": False,
            },
            "dean_user": {
                "full_name": "Dean User",
                "email": "dean@usep.edu.ph",
                "role": "faculty",
                "workflow_roles": ["dean"],
                "password_hash": generate_password_hash("Password123!"),
                "must_change_password": False,
            },
            "admin": {
                "full_name": "Admin User",
                "email": "admin@usep.edu.ph",
                "role": "admin",
                "workflow_roles": ["dean"],
                "password_hash": generate_password_hash("Password123!"),
                "must_change_password": False,
            },
        }
        with open(self.users_file, "w", encoding="utf-8") as f:
            json.dump(self.test_users, f)

        self._stack = ExitStack()
        self._stack.enter_context(patch.dict(os.environ, {"USE_FIREBASE": "false"}))
        self._stack.enter_context(patch.object(config, "USE_FIREBASE", False))
        self._stack.enter_context(patch.object(db_persistence, "DATA_DIR", self.tmp_dir))
        self._stack.enter_context(patch.object(db_persistence, "DB_PATH", self.db_path))
        self._stack.enter_context(patch.object(session_tracker, "DATA_DIR", self.tmp_dir))
        self._stack.enter_context(patch.object(auth, "DATA_DIR", self.tmp_dir))
        self._stack.enter_context(patch.object(auth, "USERS_FILE", self.users_file))
        self._stack.enter_context(patch("db_persistence.load_users_from_db", return_value={}))
        self._stack.enter_context(patch("db_persistence.save_users_dict_to_db"))
        self._stack.enter_context(
            patch.object(courses_store, "find_course", side_effect=lambda cid: self.courses_mem.get(cid))
        )

        _install_attendance_shims_if_needed(self._stack, self.db_path)
        db_persistence.init_db()

        flask_app.app.config["TESTING"] = True
        flask_app.app.config["WTF_CSRF_ENABLED"] = False

    def tearDown(self):
        self._stack.close()
        self._tmp.cleanup()

    def _login_as(self, client, username: str, role: str = "faculty"):
        with client.session_transaction() as sess:
            if role == "student":
                sess["student_id"] = username
                sess["username"] = username
                sess["role"] = "student"
                sess["full_name"] = "Juan Dela Cruz"
            else:
                u = self.test_users[username]
                sess["username"] = username
                sess["role"] = u["role"]
                sess["full_name"] = u["full_name"]
                sess["workflow_roles"] = u.get("workflow_roles", [])
                sess["must_change_password"] = False
            sess["last_activity"] = time_utils.now_manila().timestamp()

    def test_01_public_checkin_exempt_from_login_and_sw_network_only(self):
        sw_path = os.path.join(flask_app.app.root_path, "static", "sw.js")
        with open(sw_path, "r", encoding="utf-8") as f:
            sw_src = f.read()
        self.assertIn("'/attendance'", sw_src)

        owner_client = flask_app.app.test_client()
        self._login_as(owner_client, "faculty_owner")
        res_create = owner_client.post("/api/courses/att_course_1/attendance/sessions", json={})
        self.assertEqual(res_create.status_code, 201)
        tok = res_create.get_json()["session"]["session_token"]

        anon_client = flask_app.app.test_client()
        r_page = anon_client.get(f"/attendance/check-in/{tok}", follow_redirects=False)
        self.assertEqual(r_page.status_code, 200)
        self.assertIn("EE 311", r_page.get_data(as_text=True))
        set_cookie_hdr = "\n".join(r_page.headers.getlist("Set-Cookie"))
        self.assertIn("__session=", set_cookie_hdr)
        self.assertIn("HttpOnly", set_cookie_hdr)
        with anon_client.session_transaction() as sess:
            self.assertTrue(sess.get("att_device_id"))

        # Unknown token renders clean 404 invalid page without redirect to login
        r_bad = anon_client.get("/attendance/check-in/nonexistent_tok_123", follow_redirects=False)
        self.assertEqual(r_bad.status_code, 404)

        # Logged-in student scanning QR is NOT redirected away to /student
        stu_client = flask_app.app.test_client()
        self._login_as(stu_client, "2024-00101", role="student")
        r_stu = stu_client.get(f"/attendance/check-in/{tok}", follow_redirects=False)
        self.assertEqual(r_stu.status_code, 200)

    def test_02_faculty_rbac_blocks_unauth_student_and_other_faculty(self):
        anon = flask_app.app.test_client()
        self.assertEqual(anon.get("/api/courses/att_course_1/attendance").status_code, 401)
        self.assertEqual(anon.post("/api/courses/att_course_1/attendance/sessions", json={}).status_code, 401)

        stu = flask_app.app.test_client()
        self._login_as(stu, "2024-00101", role="student")
        self.assertEqual(stu.get("/api/courses/att_course_1/attendance").status_code, 403)
        self.assertEqual(stu.post("/api/courses/att_course_1/attendance/sessions", json={}).status_code, 403)

        other = flask_app.app.test_client()
        self._login_as(other, "faculty_other")
        self.assertEqual(other.get("/api/courses/att_course_1/attendance").status_code, 403)
        self.assertEqual(other.post("/api/courses/att_course_1/attendance/sessions", json={}).status_code, 403)

        for allowed in ("faculty_owner", "dean_user", "admin"):
            c = flask_app.app.test_client()
            self._login_as(c, allowed)
            self.assertEqual(c.get("/api/courses/att_course_1/attendance").status_code, 200)

    def test_03_create_qr_session_cutoff_validation_and_makeup_class(self):
        c = flask_app.app.test_client()
        self._login_as(c, "faculty_owner")

        # Invalid cutoffs / type / date
        self.assertEqual(
            c.post("/api/courses/att_course_1/attendance/sessions", json={"present_cutoff_min": 0}).status_code,
            400,
        )
        self.assertEqual(
            c.post(
                "/api/courses/att_course_1/attendance/sessions",
                json={"present_cutoff_min": 20, "tardy_cutoff_min": 10},
            ).status_code,
            400,
        )
        self.assertEqual(
            c.post("/api/courses/att_course_1/attendance/sessions", json={"session_type": "bogus"}).status_code,
            400,
        )
        self.assertEqual(
            c.post("/api/courses/att_course_1/attendance/sessions", json={"session_date": "12-15-2026"}).status_code,
            400,
        )

        r1 = c.post("/api/courses/att_course_1/attendance/sessions", json={})
        self.assertEqual(r1.status_code, 201)
        d1 = r1.get_json()
        self.assertIn("<svg", d1["qr_svg"])
        self.assertIn("/attendance/check-in/", d1["checkin_url"])

        # Make-up class closing previous active session
        r2 = c.post(
            "/api/courses/att_course_1/attendance/sessions",
            json={
                "session_type": "make_up",
                "session_date": "2026-12-20",
                "start_time": "14:00",
                "present_cutoff_min": 10,
                "tardy_cutoff_min": 25,
                "label": "Sat Make-Up Lab",
                "close_previous": True,
            },
        )
        self.assertEqual(r2.status_code, 201)
        d2 = r2.get_json()
        self.assertEqual(d2["session"]["session_type"], "make_up")
        prev = db_persistence.get_attendance_session_db(d1["session"]["session_id"])
        self.assertEqual(prev["status"], "closed")

    def test_04_two_step_lookup_confirm_pst_window_and_cookie_receipt(self):
        owner = flask_app.app.test_client()
        self._login_as(owner, "faculty_owner")
        sess_res = owner.post("/api/courses/att_course_1/attendance/sessions", json={}).get_json()
        tok = sess_res["session"]["session_token"]

        phone = flask_app.app.test_client()
        # Unenrolled -> 404
        r_miss = phone.post(
            f"/api/attendance/public/{tok}/lookup",
            json={"student_id": "2099-99999", "device_fingerprint": "fp-phone-1"},
        )
        self.assertEqual(r_miss.status_code, 404)

        # Enrolled lookup -> 200
        r_ok = phone.post(
            f"/api/attendance/public/{tok}/lookup",
            json={"student_id": "2024-00101", "device_fingerprint": "fp-phone-1"},
        )
        self.assertEqual(r_ok.status_code, 200)
        lk = r_ok.get_json()
        self.assertEqual(lk["student_id"], "2024-00101")
        self.assertEqual(lk["course_code"], "EE 311")
        self.assertEqual(lk["window"]["window_status"], "Present")

        # Confirm -> 200 + compact receipt stored in __session["att_receipts"]
        r_conf = phone.post(
            f"/api/attendance/public/{tok}/confirm",
            json={"student_id": "2024-00101", "device_fingerprint": "fp-phone-1"},
        )
        self.assertEqual(r_conf.status_code, 200)
        cf = r_conf.get_json()
        self.assertTrue(cf["success"])
        self.assertEqual(cf["receipt"]["status"], "Present")
        self.assertIn("PST", cf["receipt"].get("checked_in_display_pst", ""))
        with phone.session_transaction() as s:
            saved_receipt = (s.get("att_receipts") or {}).get(tok)
            self.assertIsNotNone(saved_receipt)
            self.assertEqual(saved_receipt["student_id"], "2024-00101")
            self.assertNotIn("signature_data", saved_receipt)

        # Backdate session start by 20 minutes -> second phone gets Tardy
        sess_obj = db_persistence.get_attendance_session_db(sess_res["session"]["session_id"])
        sess_obj["started_at"] = (time_utils.now_manila() - timedelta(minutes=20)).isoformat(timespec="seconds")
        db_persistence.save_attendance_session_db(sess_obj)

        phone2 = flask_app.app.test_client()
        r_tardy = phone2.post(
            f"/api/attendance/public/{tok}/confirm",
            json={"student_id": "2024-00102", "device_fingerprint": "fp-phone-2"},
        )
        self.assertEqual(r_tardy.status_code, 200)
        self.assertEqual(r_tardy.get_json()["receipt"]["status"], "Tardy")

    def test_05_anti_proxy_device_lock_session_cookie_and_fingerprint(self):
        owner = flask_app.app.test_client()
        self._login_as(owner, "faculty_owner")
        tok = owner.post("/api/courses/att_course_1/attendance/sessions", json={}).get_json()["session"]["session_token"]

        # Student A confirms on Phone 1
        phone1 = flask_app.app.test_client()
        phone1.get(f"/attendance/check-in/{tok}")
        res_a = phone1.post(
            f"/api/attendance/public/{tok}/confirm",
            json={"student_id": "2024-00101", "device_fingerprint": "fp-device-alpha"},
        )
        self.assertEqual(res_a.status_code, 200)

        # Student B tries lookup on same Phone 1 (__session cookie lock) -> 409
        res_b_lookup = phone1.post(
            f"/api/attendance/public/{tok}/lookup",
            json={"student_id": "2024-00102", "device_fingerprint": "fp-device-alpha-incognito"},
        )
        self.assertEqual(res_b_lookup.status_code, 409)
        body_lk = res_b_lookup.get_json()
        self.assertEqual(body_lk["code"], "device_already_used")
        self.assertEqual(body_lk["error"], _CAUTION_MSG)
        self.assertEqual(body_lk["already_confirmed"]["student_id"], "2024-00101")

        # Student B tries confirm directly on same Phone 1 -> 409
        res_b_conf = phone1.post(
            f"/api/attendance/public/{tok}/confirm",
            json={"student_id": "2024-00102", "device_fingerprint": "fp-device-alpha-changed"},
        )
        self.assertEqual(res_b_conf.status_code, 409)
        self.assertEqual(res_b_conf.get_json()["code"], "device_already_used")
        self.assertEqual(res_b_conf.get_json()["error"], _CAUTION_MSG)

        # Incognito tab (fresh cookies, same device_fingerprint) -> 409
        incognito = flask_app.app.test_client()
        res_inc = incognito.post(
            f"/api/attendance/public/{tok}/confirm",
            json={"student_id": "2024-00102", "device_fingerprint": "fp-device-alpha"},
        )
        self.assertEqual(res_inc.status_code, 409)
        self.assertEqual(res_inc.get_json()["code"], "device_already_used")
        self.assertEqual(res_inc.get_json()["already_confirmed"]["student_id"], "2024-00101")

        # Different device trying duplicate Student ID (2024-00101) -> 409
        other_phone = flask_app.app.test_client()
        res_dup = other_phone.post(
            f"/api/attendance/public/{tok}/confirm",
            json={"student_id": "2024-00101", "device_fingerprint": "fp-device-beta"},
        )
        self.assertEqual(res_dup.status_code, 409)

    def test_06_att_receipts_cookie_trims_to_10_most_recent(self):
        c = flask_app.app.test_client()
        with c.session_transaction() as sess:
            sess["att_device_id"] = "dev123"
        with flask_app.app.test_request_context("/"):
            from flask import session as fl_sess
            for idx in range(12):
                flask_app._store_session_att_receipt(
                    f"tok_{idx}",
                    {
                        "student_id": f"2024-0010{idx}",
                        "full_name": f"Student {idx}",
                        "status": "Present",
                        "checked_in_display_pst": "Dec 15, 2026 03:00 PM PST",
                        "verification_hash": f"hash{idx}",
                        "signature_data": "data:image/svg+xml;base64," + ("A" * 2000),
                    },
                )
            receipts = fl_sess["att_receipts"]
            self.assertEqual(len(receipts), 10)
            self.assertNotIn("tok_0", receipts)
            self.assertNotIn("tok_1", receipts)
            self.assertIn("tok_11", receipts)
            self.assertLess(len(json.dumps(receipts)), 3000)

    def test_07_no_class_end_session_manual_override_and_exports(self):
        c = flask_app.app.test_client()
        self._login_as(c, "faculty_owner")

        # No Class
        r_nc = c.post(
            "/api/courses/att_course_1/attendance/no-class",
            json={"session_date": "2026-12-16", "reason": "Holiday", "custom_note": "Foundation Day"},
        )
        self.assertEqual(r_nc.status_code, 200)
        nc_sess = r_nc.get_json()["session"]
        self.assertEqual(nc_sess["status"], "no_class")
        self.assertEqual(nc_sess["records"], {})

        # Cannot end or manual-override a No Class session
        self.assertEqual(
            c.post(f"/api/courses/att_course_1/attendance/sessions/{nc_sess['session_id']}/end").status_code,
            400,
        )
        self.assertEqual(
            c.put(
                f"/api/courses/att_course_1/attendance/sessions/{nc_sess['session_id']}/manual",
                json={"student_id": "2024-00101", "status": "Present"},
            ).status_code,
            400,
        )

        # Create regular session, check in 1 student, end session -> others marked Absent
        sess_data = c.post("/api/courses/att_course_1/attendance/sessions", json={}).get_json()["session"]
        sid = sess_data["session_id"]
        tok = sess_data["session_token"]

        phone = flask_app.app.test_client()
        self.assertEqual(
            phone.post(
                f"/api/attendance/public/{tok}/confirm",
                json={"student_id": "2024-00101", "device_fingerprint": "fp-1"},
            ).status_code,
            200,
        )

        r_end = c.post(f"/api/courses/att_course_1/attendance/sessions/{sid}/end")
        self.assertEqual(r_end.status_code, 200)
        ended = r_end.get_json()["session"]
        self.assertEqual(ended["status"], "closed")
        self.assertEqual(ended["records"]["2024-00101"]["status"], "Present")
        self.assertEqual(ended["records"]["2024-00102"]["status"], "Absent")
        self.assertEqual(ended["records"]["2024-00103"]["status"], "Absent")

        # Manual override
        self.assertEqual(
            c.put(
                f"/api/courses/att_course_1/attendance/sessions/{sid}/manual",
                json={"student_id": "2024-00102", "status": "InvalidStatus"},
            ).status_code,
            400,
        )
        r_man = c.put(
            f"/api/courses/att_course_1/attendance/sessions/{sid}/manual",
            json={"student_id": "2024-00102", "status": "Tardy"},
        )
        self.assertEqual(r_man.status_code, 200)
        self.assertEqual(r_man.get_json()["session"]["records"]["2024-00102"]["status"], "Tardy")

        # Excel & PDF exports
        r_xlsx = c.get("/api/courses/att_course_1/attendance/export.xlsx")
        self.assertEqual(r_xlsx.status_code, 200)
        self.assertIn("spreadsheetml.sheet", r_xlsx.headers.get("Content-Type", ""))
        self.assertIn("attachment;", r_xlsx.headers.get("Content-Disposition", ""))
        self.assertIn(".xlsx", r_xlsx.headers.get("Content-Disposition", ""))

        r_pdf = c.get("/api/courses/att_course_1/attendance/export.pdf")
        self.assertEqual(r_pdf.status_code, 200)
        self.assertIn("application/pdf", r_pdf.headers.get("Content-Type", ""))
        self.assertIn("attachment;", r_pdf.headers.get("Content-Disposition", ""))
        self.assertIn(".pdf", r_pdf.headers.get("Content-Disposition", ""))


if __name__ == "__main__":
    unittest.main()
