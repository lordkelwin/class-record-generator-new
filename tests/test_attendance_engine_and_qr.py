"""
Isolated unit tests for qr_codegen, attendance_engine, and attendance_sessions
persistence (SQLite + mock-Firestore).

All tests run strictly with USE_FIREBASE=false (except mock-Firestore test) and
tempfile.TemporaryDirectory(), leaving production `data/` untouched.
"""

import base64
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import openpyxl

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

os.environ["USE_FIREBASE"] = "false"

import config
import db_persistence
import firebase_persistence
import qr_codegen
import attendance_engine
import time_utils


# 1x1 transparent PNG data URI for testing portal/ack raster signatures
_SAMPLE_PNG_DATA_URI = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class _FakeSnap:
    def __init__(self, doc_id, data, ref=None):
        self.id = doc_id
        self._data = data
        self.reference = ref

    @property
    def exists(self):
        return self._data is not None

    def to_dict(self):
        return json.loads(json.dumps(self._data)) if self._data is not None else None


class _FakeDocRef:
    def __init__(self, store_dict, doc_id):
        self._store = store_dict
        self.id = doc_id

    def get(self):
        return _FakeSnap(self.id, self._store.get(self.id), ref=self)

    def set(self, data):
        self._store[self.id] = json.loads(json.dumps(data))

    def delete(self):
        self._store.pop(self.id, None)


class _FakeQuery:
    def __init__(self, store_dict, field, op, value):
        self._store = store_dict
        self._field = field
        self._op = op
        self._value = value

    def stream(self):
        out = []
        for did, data in list(self._store.items()):
            if self._op == "==" and data.get(self._field) == self._value:
                out.append(_FakeSnap(did, data, ref=_FakeDocRef(self._store, did)))
        return out


class _FakeCollection:
    def __init__(self, store_dict):
        self._store = store_dict

    def document(self, doc_id):
        return _FakeDocRef(self._store, doc_id)

    def stream(self):
        return [_FakeSnap(k, v, ref=_FakeDocRef(self._store, k)) for k, v in list(self._store.items())]

    def where(self, field, op, value):
        return _FakeQuery(self._store, field, op, value)


class _FakeFirestoreClient:
    def __init__(self):
        self._collections = {}

    def collection(self, name):
        col = self._collections.setdefault(name, {})
        return _FakeCollection(col)


def _sample_course_doc() -> dict:
    return {
        "course_id": "course_ee211_test",
        "id": "course_ee211_test",
        "course_code": "EE 211",
        "course_title": "Electrical Circuits 1",
        "section": "EE 2A",
        "owner": "faculty_cruz",
        "semester_ay": "1st Semester, A.Y. 2026-2027",
        "blueprint": {
            "metadata": {
                "course_code": "EE 211",
                "course_title": "Electrical Circuits 1",
                "section": "EE 2A",
                "faculty_name": "Engr. Maria Cruz",
                "semester_ay": "1st Semester, A.Y. 2026-2027",
            },
            "students": [
                {
                    "student_id": "2024-00101",
                    "last_name": "Dela Cruz",
                    "first_name": "Juan",
                    "program_year": "BSEE 2A",
                },
                {
                    "student_id": "2024-00102",
                    "last_name": "Santos",
                    "first_name": "Ana",
                    "program_year": "BSEE 2A",
                },
                {
                    "student_id": "2024-00103",
                    "last_name": "Reyes",
                    "first_name": "Mark & <Leo>",
                    "program_year": "BSEE 2A",
                },
            ],
        },
    }


class TestQRCodeGenerator(unittest.TestCase):
    def test_qr_rs_syndromes_zero_across_v1_to_v10(self):
        boundary_lengths = [14, 26, 42, 62, 84, 106, 122, 152, 180, 213]
        for idx, length in enumerate(boundary_lengths, start=1):
            payload = ("https://usep.edu.ph/" + "x" * length)[:length]
            self.assertTrue(
                qr_codegen.verify_qr_rs_syndromes(payload),
                f"RS syndrome failed for V{idx} ({length} bytes)",
            )
            mat = qr_codegen.generate_qr_matrix(payload)
            expected_size = 4 * idx + 17
            self.assertEqual(len(mat), expected_size)
            self.assertEqual(len(mat[0]), expected_size)
            # Dark module check at (4*V + 9, 8)
            self.assertEqual(mat[4 * idx + 9][8], 1)

    def test_qr_svg_and_data_uri_and_capacity_guard(self):
        url = "https://faculty-student-studio-usep.web.app/attendance/check-in/abc1234567890_tokenXYZ"
        self.assertTrue(qr_codegen.verify_qr_rs_syndromes(url))
        svg = qr_codegen.generate_qr_svg(url, module_size=6, quiet_zone=4)
        self.assertIn("<svg", svg)
        self.assertIn('shape-rendering="crispEdges"', svg)
        self.assertIn('fill="#FFFFFF"', svg)
        self.assertIn('fill="#000000"', svg)

        uri = qr_codegen.generate_qr_data_uri(url)
        self.assertTrue(uri.startswith("data:image/svg+xml;base64,"))
        decoded = base64.b64decode(uri.split(",", 1)[1]).decode("utf-8")
        self.assertIn("<svg", decoded)

        with self.assertRaises(ValueError):
            qr_codegen.generate_qr_matrix("B" * 214)


class TestAttendanceEngineAndPersistence(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.orig_data_dir = db_persistence.DATA_DIR
        self.orig_db_path = db_persistence.DB_PATH
        self.orig_use_fb = config.USE_FIREBASE
        db_persistence.DATA_DIR = self.tmpdir.name
        db_persistence.DB_PATH = os.path.join(self.tmpdir.name, "test_attendance.db")
        config.USE_FIREBASE = False
        db_persistence.init_db()

    def tearDown(self):
        config.USE_FIREBASE = self.orig_use_fb
        firebase_persistence.set_firestore_client_for_tests(None)
        db_persistence.DATA_DIR = self.orig_data_dir
        db_persistence.DB_PATH = self.orig_db_path
        self.tmpdir.cleanup()

    def test_pst_time_windows_and_custom_cutoffs(self):
        start_dt = datetime(2026, 12, 15, 14, 0, 0, tzinfo=time_utils.MANILA_TZ)
        sess = {
            "status": "active",
            "session_type": "regular",
            "started_at": start_dt.isoformat(timespec="seconds"),
            "present_cutoff_min": 15,
            "tardy_cutoff_min": 30,
        }

        w_0 = attendance_engine.evaluate_time_window(sess, now_dt=start_dt)
        self.assertEqual(w_0["window_status"], "Present")
        self.assertTrue(w_0["is_open"])

        w_15 = attendance_engine.evaluate_time_window(sess, now_dt=start_dt + timedelta(minutes=15))
        self.assertEqual(w_15["window_status"], "Present")
        self.assertTrue(w_15["is_open"])

        w_15_1 = attendance_engine.evaluate_time_window(sess, now_dt=start_dt + timedelta(minutes=15, seconds=6))
        self.assertEqual(w_15_1["window_status"], "Tardy")
        self.assertTrue(w_15_1["is_open"])

        w_30 = attendance_engine.evaluate_time_window(sess, now_dt=start_dt + timedelta(minutes=30))
        self.assertEqual(w_30["window_status"], "Tardy")
        self.assertTrue(w_30["is_open"])

        w_30_1 = attendance_engine.evaluate_time_window(sess, now_dt=start_dt + timedelta(minutes=30, seconds=6))
        self.assertEqual(w_30_1["window_status"], "Absent")
        self.assertFalse(w_30_1["is_open"])

        # Custom cutoffs (10m / 20m)
        custom_sess = dict(sess, present_cutoff_min=10, tardy_cutoff_min=20)
        self.assertEqual(
            attendance_engine.evaluate_time_window(custom_sess, now_dt=start_dt + timedelta(minutes=10))["window_status"],
            "Present",
        )
        self.assertEqual(
            attendance_engine.evaluate_time_window(custom_sess, now_dt=start_dt + timedelta(minutes=10, seconds=6))["window_status"],
            "Tardy",
        )
        self.assertFalse(
            attendance_engine.evaluate_time_window(custom_sess, now_dt=start_dt + timedelta(minutes=20, seconds=6))["is_open"]
        )

    def test_device_lock_409_duplicate_student_and_expired_410(self):
        doc = _sample_course_doc()
        start_dt = datetime(2026, 12, 15, 15, 0, 0, tzinfo=time_utils.MANILA_TZ)
        sess = attendance_engine.create_qr_session(
            doc, owner_user="faculty_cruz", session_date="2026-12-15", start_time_str="15:00"
        )

        # Student 1 checks in at +5m -> Present
        code1, res1 = attendance_engine.record_qr_checkin(
            sess,
            doc,
            "2024-00101",
            att_device_id="cookie_dev_1",
            device_fingerprint="fp_hash_1",
            now_dt=start_dt + timedelta(minutes=5),
        )
        self.assertEqual(code1, 200)
        self.assertTrue(res1["success"])
        self.assertEqual(res1["receipt"]["status"], "Present")
        self.assertIn("PST", res1["receipt"]["checked_in_display_pst"])

        loaded = db_persistence.get_attendance_session_db(sess["session_id"])
        # Re-checking in as same student on same device returns 200 already_recorded
        code_same, res_same = attendance_engine.record_qr_checkin(
            loaded,
            doc,
            "2024-00101",
            att_device_id="cookie_dev_1",
            device_fingerprint="fp_hash_1",
            now_dt=start_dt + timedelta(minutes=6),
        )
        self.assertEqual(code_same, 200)
        self.assertTrue(res_same["already_recorded"])
        self.assertEqual(res_same["receipt"]["student_id"], "2024-00101")

        # Student 2 tries same device cookie -> 409 with original receipt
        code_dev_409, res_dev_409 = attendance_engine.record_qr_checkin(
            loaded,
            doc,
            "2024-00102",
            att_device_id="cookie_dev_1",
            device_fingerprint="different_fp",
            now_dt=start_dt + timedelta(minutes=7),
        )
        self.assertEqual(code_dev_409, 409)
        self.assertEqual(res_dev_409["code"], "device_already_used")
        self.assertIn("Only one student attendance per device is permitted.", res_dev_409["error"])
        self.assertEqual(res_dev_409["already_confirmed"]["student_id"], "2024-00101")

        # Student 2 tries same fingerprint even if cookie cleared -> 409
        code_fp_409, res_fp_409 = attendance_engine.record_qr_checkin(
            loaded,
            doc,
            "2024-00102",
            att_device_id="new_cookie",
            device_fingerprint="fp_hash_1",
            now_dt=start_dt + timedelta(minutes=8),
        )
        self.assertEqual(code_fp_409, 409)
        self.assertEqual(res_fp_409["code"], "device_already_used")

        # Student 1 tries from completely different device -> 409 duplicate_student
        code_dup, res_dup = attendance_engine.record_qr_checkin(
            loaded,
            doc,
            "2024-00101",
            att_device_id="cookie_dev_2",
            device_fingerprint="fp_hash_2",
            now_dt=start_dt + timedelta(minutes=9),
        )
        self.assertEqual(code_dup, 409)
        self.assertEqual(res_dup["code"], "duplicate_student")

        # Student 2 tries after 30.1 minutes -> 410 session_closed
        code_exp, res_exp = attendance_engine.record_qr_checkin(
            loaded,
            doc,
            "2024-00102",
            att_device_id="cookie_dev_2",
            device_fingerprint="fp_hash_2",
            now_dt=start_dt + timedelta(minutes=31),
        )
        self.assertEqual(code_exp, 410)
        self.assertEqual(res_exp["code"], "session_closed")

    def test_no_class_makeup_finalize_absences_and_manual_override(self):
        doc = _sample_course_doc()
        # 1. No Class day -> zero absences
        nc = attendance_engine.create_no_class_session(
            doc, "faculty_cruz", session_date="2026-12-14", reason="Holiday", custom_note="City Charter Day"
        )
        self.assertEqual(nc["status"], "no_class")
        self.assertEqual(nc["session_type"], "no_class")
        nc_after = attendance_engine.finalize_session_absences(nc, doc)
        self.assertEqual(nc_after["status"], "no_class")
        self.assertEqual(nc_after["records"], {})

        # 2. Make-Up Class with custom PST time and cutoffs
        mu = attendance_engine.create_make_up_session(
            doc,
            "faculty_cruz",
            session_date="2026-12-15",
            start_time_str="14:00",
            present_cutoff_min=10,
            tardy_cutoff_min=20,
        )
        self.assertEqual(mu["session_type"], "make_up")
        self.assertTrue(mu["started_at"].endswith("+08:00"))
        self.assertIn("T14:00:00+08:00", mu["started_at"])

        # Student 1 Present (+5m), Student 2 Tardy (+15m), Student 3 unrecorded
        mu_start = time_utils.parse_manila_dt(mu["started_at"])
        attendance_engine.record_qr_checkin(mu, doc, "2024-00101", "d1", "f1", now_dt=mu_start + timedelta(minutes=5))
        mu = db_persistence.get_attendance_session_db(mu["session_id"])
        code2, res2 = attendance_engine.record_qr_checkin(
            mu, doc, "2024-00102", "d2", "f2", now_dt=mu_start + timedelta(minutes=15)
        )
        self.assertEqual(code2, 200)
        self.assertEqual(res2["receipt"]["status"], "Tardy")

        mu = db_persistence.get_attendance_session_db(mu["session_id"])
        closed_mu = attendance_engine.finalize_session_absences(mu, doc)
        self.assertEqual(closed_mu["status"], "closed")
        self.assertEqual(closed_mu["records"]["2024-00103"]["status"], "Absent")

        # Manual override for Student 3 -> Present
        adj_mu = attendance_engine.set_manual_attendance_record(
            closed_mu, doc, "2024-00103", "Present", actor_user="faculty_cruz"
        )
        self.assertEqual(adj_mu["records"]["2024-00103"]["status"], "Present")

        sessions = db_persistence.list_attendance_sessions_db(doc["course_id"])
        summary = attendance_engine.build_course_attendance_summary(
            doc, sessions, base_url="https://usep-obe.web.app"
        )
        # Denominator excludes no_class -> conducted_sessions == 1
        self.assertEqual(summary["kpis"]["conducted_sessions"], 1)
        self.assertEqual(summary["kpis"]["no_class_days"], 1)
        self.assertEqual(summary["kpis"]["make_up_classes"], 1)
        self.assertEqual(summary["kpis"]["average_attendance_pct"], 100.0)

    def test_signature_resolution_portal_ack_and_cursive_fallback(self):
        doc = _sample_course_doc()
        doc["acknowledgments"] = [
            {"student_id": "2024-00102", "student_name": "Santos, Ana", "signature_data": _SAMPLE_PNG_DATA_URI}
        ]
        # Save portal signature for 2024-00101 in SQLite
        db_persistence.save_students_dict_to_db(
            {
                "2024-00101": {
                    "student_id": "2024-00101",
                    "username": "2024-00101",
                    "full_name": "Dela Cruz, Juan",
                    "signature_data": _SAMPLE_PNG_DATA_URI,
                }
            },
            purge_missing=False,
        )

        sig1, src1 = attendance_engine.resolve_student_signature("2024-00101", "Dela Cruz, Juan", "HASH1111", doc)
        self.assertEqual(src1, "portal_saved")
        self.assertEqual(sig1, _SAMPLE_PNG_DATA_URI)

        sig2, src2 = attendance_engine.resolve_student_signature("2024-00102", "Santos, Ana", "HASH2222", doc)
        self.assertEqual(src2, "syllabus_ack_saved")
        self.assertEqual(sig2, _SAMPLE_PNG_DATA_URI)

        sig3, src3 = attendance_engine.resolve_student_signature("2024-00103", "Reyes, Mark & <Leo>", "HASH3333", doc)
        self.assertEqual(src3, "generated_cursive")
        self.assertTrue(sig3.startswith("data:image/svg+xml;base64,"))
        svg_xml = base64.b64decode(sig3.split(",", 1)[1]).decode("utf-8")
        self.assertIn("Reyes, Mark &amp; &lt;Leo&gt;", svg_xml)
        self.assertIn("HASH3333", svg_xml)

    def test_sqlite_and_mock_firestore_crud_and_cache_invalidation(self):
        doc = _sample_course_doc()
        s = attendance_engine.create_qr_session(doc, "faculty_cruz")
        by_id = db_persistence.get_attendance_session_db(s["session_id"])
        by_tok = db_persistence.get_attendance_session_by_token_db(s["session_token"])
        self.assertIsNotNone(by_id)
        self.assertIsNotNone(by_tok)
        self.assertEqual(by_id["session_id"], by_tok["session_id"])
        self.assertTrue(db_persistence.delete_attendance_session_db(s["session_id"]))
        self.assertIsNone(db_persistence.get_attendance_session_db(s["session_id"]))

        # Mock Firestore routing & cache invalidation
        fake_fs = _FakeFirestoreClient()
        firebase_persistence.set_firestore_client_for_tests(fake_fs)
        config.USE_FIREBASE = True

        saved_fs = db_persistence.save_attendance_session_db(s)
        self.assertEqual(saved_fs["session_id"], s["session_id"])
        self.assertEqual(
            db_persistence.get_attendance_session_by_token_db(s["session_token"])["session_id"],
            s["session_id"],
        )
        self.assertEqual(len(db_persistence.list_attendance_sessions_db(doc["course_id"])), 1)
        firebase_persistence.invalidate_all_caches()
        self.assertEqual(len(firebase_persistence._ATTENDANCE_CACHE), 0)
        self.assertTrue(db_persistence.delete_attendance_session_db(s["session_id"]))
        self.assertIsNone(db_persistence.get_attendance_session_db(s["session_id"]))

    def test_excel_and_pdf_exports(self):
        doc = _sample_course_doc()
        start_dt = datetime(2026, 12, 15, 10, 0, 0, tzinfo=time_utils.MANILA_TZ)
        sess = attendance_engine.create_qr_session(
            doc, "faculty_cruz", session_date="2026-12-15", start_time_str="10:00"
        )
        attendance_engine.record_qr_checkin(
            sess, doc, "2024-00101", "d1", "f1", now_dt=start_dt + timedelta(minutes=4)
        )
        sess = db_persistence.get_attendance_session_db(sess["session_id"])
        closed = attendance_engine.finalize_session_absences(sess, doc)
        nc = attendance_engine.create_no_class_session(doc, "faculty_cruz", session_date="2026-12-16", reason="Holiday")

        xlsx_bytes = attendance_engine.export_attendance_excel_bytes(doc, [closed, nc])
        self.assertGreater(len(xlsx_bytes), 2000)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
        self.assertIn("Attendance Matrix", wb.sheetnames)
        self.assertIn("Check-In Logs", wb.sheetnames)
        ws = wb["Attendance Matrix"]
        all_vals = "\n".join(
            str(c.value) for row in ws.iter_rows() for c in row if c.value is not None
        )
        self.assertIn("2024-00101", all_vals)
        self.assertIn("Present", all_vals)
        self.assertIn("No Class", all_vals)

        pdf_bytes = attendance_engine.export_attendance_pdf_bytes(doc, [closed, nc])
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        self.assertGreater(len(pdf_bytes), 2000)


if __name__ == "__main__":
    unittest.main()
