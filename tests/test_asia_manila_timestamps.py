"""
Non-destructive unit tests verifying Philippine Standard Time (Asia/Manila, UTC+8, PST)
standardization across time_utils, Dockerfile, backend modules, PDF/Excel generators,
and frontend templates.
"""

import json
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import auth
import class_record_workflow
import cqi_engine
import gantt_workflow
import notification_service
import oversight_report_generator
import student_store
import syllabus_acknowledgment_form
import syllabus_evaluation_form
import time_utils
import tos_workflow


class FakeUtcDatetime(datetime):
    """Simulates a container whose system local clock is UTC."""

    @classmethod
    def now(cls, tz=None):
        utc_instant = datetime(2026, 11, 26, 8, 30, 0, tzinfo=timezone.utc)
        if tz is None:
            return utc_instant.replace(tzinfo=None)
        return utc_instant.astimezone(tz)


class TestAsiaManilaTimestamps(unittest.TestCase):
    def test_time_utils_manila_offset_and_formatting(self):
        dt = time_utils.now_manila()
        self.assertIsNotNone(dt.tzinfo)
        self.assertEqual(dt.utcoffset(), timedelta(hours=8))

        iso = time_utils.now_iso()
        self.assertTrue(iso.endswith("+08:00"), f"Expected +08:00 suffix, got {iso}")

        self.assertEqual(
            time_utils.format_pst("2026-11-26T08:30:00Z"),
            "Nov 26, 2026 04:30 PM PST",
        )

        # parse_manila_dt must handle naive, Z, and +08:00 without TypeError on delta
        naive_dt = time_utils.parse_manila_dt("2026-11-26T16:30:00")
        z_dt = time_utils.parse_manila_dt("2026-11-26T08:30:00Z")
        offset_dt = time_utils.parse_manila_dt("2026-11-26T16:30:00+08:00")

        self.assertIsNotNone(naive_dt)
        self.assertIsNotNone(z_dt)
        self.assertIsNotNone(offset_dt)
        self.assertEqual(naive_dt.utcoffset(), timedelta(hours=8))
        self.assertEqual(z_dt.utcoffset(), timedelta(hours=8))
        self.assertEqual(offset_dt.utcoffset(), timedelta(hours=8))
        self.assertEqual(z_dt, offset_dt)
        self.assertEqual((dt - z_dt).tzinfo if hasattr(dt - z_dt, "tzinfo") else None, None)
        self.assertIsInstance((dt - naive_dt).total_seconds(), float)

    def test_dockerfile_sets_asia_manila_tzdata(self):
        dockerfile = (ROOT_DIR / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("tzdata", dockerfile)
        self.assertIn("TZ=Asia/Manila", dockerfile)
        self.assertIn("/usr/share/zoneinfo/Asia/Manila", dockerfile)
        self.assertIn("/etc/localtime", dockerfile)
        self.assertIn("/etc/timezone", dockerfile)

    def test_backend_workflows_emit_plus0800_under_utc_clock(self):
        with patch.object(time_utils, "datetime", FakeUtcDatetime):
            cr_ts = class_record_workflow._now()
            tos_ts = tos_workflow._now()
            gantt_ts = gantt_workflow._now_iso()

            self.assertEqual(cr_ts, "2026-11-26T16:30:00+08:00")
            self.assertEqual(tos_ts, "2026-11-26T16:30:00+08:00")
            self.assertEqual(gantt_ts, "2026-11-26T16:30:00+08:00")

            gantt_state = gantt_workflow.initialize_course_gantt(
                {"blueprint": {"metadata": {"semester_ay": "1st Semester, A.Y. 2026-2027"}}}
            )
            self.assertTrue(gantt_state["created_at"].endswith("+08:00"))
            self.assertTrue(gantt_state["updated_at"].endswith("+08:00"))

    def test_auth_and_student_store_use_plus0800_in_temp_dir(self):
        with tempfile.TemporaryDirectory() as tmpdir, patch.object(time_utils, "datetime", FakeUtcDatetime):
            users_path = os.path.join(tmpdir, "users.json")
            students_path = os.path.join(tmpdir, "students.json")

            with patch.object(auth, "DATA_DIR", tmpdir), patch.object(auth, "USERS_FILE", users_path), patch(
                "db_persistence.load_users_from_db", return_value={}
            ), patch("db_persistence.save_users_dict_to_db"):
                auth.ensure_default_admin()
                saved_users = auth._load_users()
                self.assertEqual(saved_users[auth.DEFAULT_ADMIN_USERNAME]["created_at"], "2026-11-26T16:30:00+08:00")

            fake_course = {
                "id": "course_test_pst",
                "course_code": "EE 211",
                "workflow": {"status": "for_student_acknowledgment", "step": 5, "signatures": []},
                "blueprint": {"metadata": {"course_code": "EE 211"}, "students": []},
                "student_acknowledgments": [],
            }
            with patch.object(student_store, "DATA_DIR", tmpdir), patch.object(
                student_store, "STUDENTS_FILE", students_path
            ), patch.object(student_store, "_load_students", return_value={}), patch.object(
                student_store, "_save_students"
            ), patch.object(
                notification_service, "DATA_DIR", tmpdir
            ), patch.object(
                notification_service, "NOTIFICATIONS_LOG_FILE", os.path.join(tmpdir, "sent_notifications.json")
            ), patch(
                "courses_store.find_course", return_value=fake_course
            ), patch(
                "courses_store.save_course_doc"
            ), patch(
                "syllabus_workflow.sync_student_ack_threshold_transition", return_value=(False, {})
            ):
                rec = student_store.register_or_update_student(
                    student_id="2026-00001",
                    last_name="Dela Cruz",
                    first_name="Juan",
                    course_id="course_test_pst",
                )
                self.assertEqual(rec["created_at"], "2026-11-26T16:30:00+08:00")

                ok, _msg, ack_obj = student_store.record_student_acknowledgment(
                    student_id="2026-00001",
                    course_id="course_test_pst",
                    signature_data="data:image/png;base64,iVBORw0KGgo=",
                    student_name="Dela Cruz, Juan",
                )
                self.assertTrue(ok)
                self.assertEqual(ack_obj["acknowledged_at"], "2026-11-26T16:30:00+08:00")
                self.assertEqual(ack_obj["date"], "November 26, 2026")

    def test_cqi_engine_and_notification_service_utc_resilient_deltas(self):
        with tempfile.TemporaryDirectory() as tmpdir, patch.object(time_utils, "datetime", FakeUtcDatetime):
            notif_log = os.path.join(tmpdir, "sent_notifications.json")
            with patch.object(notification_service, "DATA_DIR", tmpdir), patch.object(
                notification_service, "NOTIFICATIONS_LOG_FILE", notif_log
            ), patch.object(notification_service, "SMTP_HOST", ""):
                res = notification_service.send_email(
                    to_emails="test@usep.edu.ph",
                    subject="PST Check",
                    text_body="Testing Asia/Manila timestamp",
                )
                self.assertTrue(res["success"])
                logs = json.loads(Path(notif_log).read_text(encoding="utf-8"))
                self.assertTrue(logs)
                self.assertEqual(logs[0]["timestamp"], "2026-11-26T16:30:00+08:00")

            # Bottleneck check mixing naive, Z, and +08:00 timestamps must not raise TypeError
            fake_courses = [
                {
                    "id": "c_naive",
                    "doc_raw": {
                        "id": "c_naive",
                        "course_code": "EE 211",
                        "blueprint": {"metadata": {"course_code": "EE 211"}},
                        "workflow": {
                            "status": "for_program_head",
                            "last_reminder_sent_at": "2026-11-26T15:00:00",
                        },
                    },
                },
                {
                    "id": "c_utc",
                    "doc_raw": {
                        "id": "c_utc",
                        "course_code": "EE 212",
                        "blueprint": {"metadata": {"course_code": "EE 212"}},
                        "workflow": {
                            "status": "for_program_head",
                            "last_reminder_sent_at": "2026-11-26T07:00:00Z",
                        },
                    },
                },
            ]
            with patch("syllabus_workflow.get_queue_age", return_value={"days_in_queue": 5.0}), patch(
                "syllabus_workflow.get_reviewers_for_step", return_value=[]
            ):
                chk = notification_service.check_and_dispatch_bottleneck_reminders(all_courses=fake_courses)
                self.assertEqual(chk["checked_at"], "2026-11-26T16:30:00+08:00")

            # CQI engine handles naive submitted_dt and Manila today_str
            rev_date, rev_term = cqi_engine.compute_cqi_revisit_schedule(
                "1st Semester, A.Y. 2026-2027",
                submitted_dt=datetime(2026, 11, 26, 16, 30, 0),
            )
            self.assertEqual(rev_date, "2027-11-26")
            self.assertIn("2027-2028", rev_term)
            self.assertEqual(
                cqi_engine.evaluate_revisit_status({"status": "approved_scheduled", "revisit_date": "2026-11-26"}),
                "Due for Re-Evaluation",
            )

    def test_generators_and_templates_format_pst(self):
        with patch.object(time_utils, "datetime", FakeUtcDatetime):
            pdf_bytes = oversight_report_generator.generate_oversight_report_pdf(
                analytics_data={}, items=[], generated_by="Tester"
            )
            self.assertTrue(pdf_bytes.startswith(b"%PDF"))

            sig_str = syllabus_evaluation_form._format_sig_date({"signed_at": "2026-11-26T08:30:00Z"})
            self.assertEqual(sig_str, "Nov 26, 2026 04:30 PM PST")

            ack_pdf = syllabus_acknowledgment_form.generate_syllabus_acknowledgment_pdf(
                {
                    "course_code": "EE 211",
                    "course_title": "Circuits 1",
                    "blueprint": {
                        "metadata": {"course_code": "EE 211", "course_title": "Circuits 1"},
                        "students": [{"student_id": "2026-00001", "name": "Dela Cruz, Juan"}],
                    },
                    "student_acknowledgments": [
                        {
                            "student_id": "2026-00001",
                            "student_name": "Dela Cruz, Juan",
                            "acknowledged_at": "2026-11-26T08:30:00Z",
                        }
                    ],
                }
            )
            self.assertTrue(ack_pdf.startswith(b"%PDF"))

        index_html = (ROOT_DIR / "templates" / "index.html").read_text(encoding="utf-8")
        self.assertIn('timeZone: "Asia/Manila"', index_html)
        self.assertIn("function formatWorkflowTimestamp(isoStr)", index_html)
        self.assertIn('+ " PST"', index_html)

        student_html = (ROOT_DIR / "templates" / "student_dashboard.html").read_text(encoding="utf-8")
        self.assertIn('timeZone: "Asia/Manila"', student_html)
        self.assertIn("function formatManilaTimestamp(tsStr)", student_html)


if __name__ == "__main__":
    unittest.main()
