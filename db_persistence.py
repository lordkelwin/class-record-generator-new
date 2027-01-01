"""
db_persistence.py - Relational SQLite Persistence Layer for Courses, Blueprints,
Assessments, Grades, Users, and Students.

Consolidates persistence into `data/academic_catalog.db`.
Provides relational table schemas, automated migration from JSON files, and atomic CRUD operations.
"""

import os
import re
import copy
import json
import time
import secrets
import sqlite3
import logging
from pathlib import Path
from typing import Dict, List, Any, Optional

import time_utils

logger = logging.getLogger(__name__)

try:
    import config
    BASE_DIR = config.BASE_DIR
    DATA_DIR = config.DATA_DIR
    DB_PATH = config.DATABASE_PATH
    USERS_JSON_PATH = config.USERS_JSON_PATH
    STUDENTS_JSON_PATH = config.STUDENTS_JSON_PATH
    COURSES_BASE_DIR = config.COURSES_DIR
except Exception:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    DATA_DIR = os.environ.get("DATA_DIR", os.path.join(BASE_DIR, "data"))
    DB_PATH = os.environ.get("DATABASE_PATH", os.path.join(DATA_DIR, "academic_catalog.db"))
    USERS_JSON_PATH = os.environ.get("USERS_JSON_PATH", os.path.join(DATA_DIR, "users.json"))
    STUDENTS_JSON_PATH = os.environ.get("STUDENTS_JSON_PATH", os.path.join(DATA_DIR, "students.json"))
    COURSES_BASE_DIR = os.environ.get("COURSES_DIR", os.path.join(DATA_DIR, "courses"))


def _use_firebase() -> bool:
    """Returns True when Cloud Firestore backend is active (`USE_FIREBASE=true`)."""
    try:
        import config as _cfg
        return bool(getattr(_cfg, "USE_FIREBASE", False))
    except Exception:
        return os.environ.get("USE_FIREBASE", "false").lower() in ("true", "1", "yes")


def get_db_connection() -> sqlite3.Connection:
    """Returns a connection with WAL mode and foreign keys enabled."""
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db() -> None:
    """Initializes relational tables if they do not exist."""
    conn = get_db_connection()
    try:
        cur = conn.cursor()

        # 1. App Users table
        cur.execute("""
            CREATE TABLE IF NOT EXISTS app_users (
                username TEXT PRIMARY KEY,
                password_hash TEXT,
                full_name TEXT NOT NULL,
                email TEXT,
                role TEXT,
                workflow_roles TEXT,
                program_codes TEXT,
                department TEXT,
                college TEXT,
                position_title TEXT,
                signature_data TEXT,
                can_access_faculty_tools INTEGER DEFAULT 1,
                is_staff INTEGER DEFAULT 0,
                extra_data TEXT,
                created_at TEXT,
                updated_at TEXT
            )
        """)

        # 2. App Students table
        cur.execute("""
            CREATE TABLE IF NOT EXISTS app_students (
                student_id TEXT PRIMARY KEY,
                username TEXT UNIQUE,
                password_hash TEXT,
                full_name TEXT NOT NULL,
                first_name TEXT,
                last_name TEXT,
                email TEXT,
                program_year TEXT,
                signature_data TEXT,
                signature_updated_at TEXT,
                enrolled_courses TEXT,
                assessment_acknowledgments TEXT,
                created_at TEXT,
                updated_at TEXT
            )
        """)

        # 3. Course Records table
        cur.execute("""
            CREATE TABLE IF NOT EXISTS course_records (
                course_id TEXT PRIMARY KEY,
                owner TEXT NOT NULL,
                course_code TEXT NOT NULL,
                course_title TEXT NOT NULL,
                section TEXT,
                semester_ay TEXT,
                schedule TEXT,
                program_code TEXT,
                year_level TEXT,
                credit_units REAL,
                workflow_status TEXT,
                blueprint_json TEXT NOT NULL,
                workflow_json TEXT,
                class_record_workflow_json TEXT,
                created_at TEXT,
                updated_at TEXT
            )
        """)

        # 4. Assessment Categories table
        cur.execute("""
            CREATE TABLE IF NOT EXISTS assessment_categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id TEXT NOT NULL,
                category_id TEXT NOT NULL,
                term TEXT NOT NULL,
                name TEXT NOT NULL,
                assessment_code TEXT,
                assessment_type TEXT,
                weight_pct REAL,
                is_major INTEGER DEFAULT 0,
                lec_lab TEXT DEFAULT 'Lecture',
                FOREIGN KEY (course_id) REFERENCES course_records(course_id) ON DELETE CASCADE
            )
        """)

        # 5. Assessment Items table
        cur.execute("""
            CREATE TABLE IF NOT EXISTS assessment_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id TEXT NOT NULL,
                category_id TEXT NOT NULL,
                item_id TEXT NOT NULL,
                name TEXT NOT NULL,
                max_score REAL,
                co_id TEXT,
                weight_pct REAL,
                clo_points_json TEXT,
                FOREIGN KEY (course_id) REFERENCES course_records(course_id) ON DELETE CASCADE
            )
        """)

        # 6. Student Course Grades table
        cur.execute("""
            CREATE TABLE IF NOT EXISTS student_course_grades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id TEXT NOT NULL,
                student_id TEXT NOT NULL,
                student_name TEXT,
                scores_json TEXT,
                midterm_grade REAL,
                finals_grade REAL,
                afg REAL,
                usep_grade TEXT,
                remarks TEXT,
                assessment_acknowledgments_json TEXT,
                updated_at TEXT,
                FOREIGN KEY (course_id) REFERENCES course_records(course_id) ON DELETE CASCADE,
                UNIQUE(course_id, student_id)
            )
        """)

        # 7. Syllabus Reviews and Signatures table
        cur.execute("""
            CREATE TABLE IF NOT EXISTS syllabus_reviews_and_signatures (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id TEXT NOT NULL,
                step TEXT NOT NULL,
                role TEXT NOT NULL,
                username TEXT NOT NULL,
                full_name TEXT,
                decision TEXT,
                remarks TEXT,
                signature_data TEXT,
                signed_at TEXT,
                content_hash TEXT,
                FOREIGN KEY (course_id) REFERENCES course_records(course_id) ON DELETE CASCADE
            )
        """)

        # 8. Syllabus Evaluation Checklist Responses table
        cur.execute("""
            CREATE TABLE IF NOT EXISTS syllabus_evaluations (
                course_id TEXT PRIMARY KEY,
                responses_json TEXT,
                comments_json TEXT,
                recommendations TEXT,
                general_remarks TEXT,
                faculty_action_taken TEXT,
                overall_recommendation TEXT,
                revision_type TEXT,
                other_comments TEXT,
                updated_by TEXT,
                updated_at TEXT,
                FOREIGN KEY (course_id) REFERENCES course_records(course_id) ON DELETE CASCADE
            )
        """)

        # 9. Course Exit Survey Responses table (Student Portal -> CQI Analytics)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS survey_responses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_id TEXT NOT NULL,
                subject_id TEXT NOT NULL,
                course_code TEXT,
                clo_ratings_json TEXT NOT NULL,
                general_ratings_json TEXT NOT NULL,
                cqi_anchors_json TEXT,
                challenging_topics TEXT,
                comments TEXT,
                submitted_at TEXT NOT NULL,
                is_completed INTEGER NOT NULL DEFAULT 1,
                FOREIGN KEY (subject_id) REFERENCES course_records(course_id) ON DELETE CASCADE,
                UNIQUE(student_id, subject_id)
            )
        """)

        # 10. Step 8 CQI Plans Submission & Revisit Tracking table
        cur.execute("""
            CREATE TABLE IF NOT EXISTS cqi_plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id TEXT UNIQUE NOT NULL,
                course_code TEXT NOT NULL,
                course_title TEXT,
                section TEXT,
                program_code TEXT,
                semester_ay TEXT,
                faculty_username TEXT NOT NULL,
                faculty_name TEXT,
                targeted_clos_json TEXT,
                synthesis_json TEXT,
                key_strengths TEXT,
                areas_for_improvement TEXT,
                gap_analysis TEXT,
                root_causes TEXT,
                action_plan TEXT,
                target_kpis TEXT,
                indicators_json TEXT,
                status TEXT NOT NULL DEFAULT 'draft',
                submitted_at TEXT,
                reviewed_by TEXT,
                reviewed_by_name TEXT,
                reviewed_at TEXT,
                program_head_remarks TEXT,
                revisit_date TEXT,
                revisit_term TEXT,
                revisit_status TEXT DEFAULT 'Upcoming',
                updated_at TEXT,
                FOREIGN KEY (course_id) REFERENCES course_records(course_id) ON DELETE CASCADE
            )
        """)

        # 11. User-Scoped In-App Notifications table
        cur.execute("""
            CREATE TABLE IF NOT EXISTS user_notifications (
                id TEXT PRIMARY KEY,
                recipient_username TEXT NOT NULL,
                event_type TEXT,
                title TEXT,
                message TEXT,
                course_id TEXT,
                course_code TEXT,
                course_title TEXT,
                target_tab TEXT,
                target_ribbon TEXT,
                actor_username TEXT,
                actor_name TEXT,
                dedupe_key TEXT,
                is_read INTEGER DEFAULT 0,
                created_at TEXT,
                read_at TEXT
            )
        """)

        # 12. Archived Completed CQI Cycles & 1-Year Revisit Tracking table
        cur.execute("""
            CREATE TABLE IF NOT EXISTS archived_cqi_cycles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                archive_id TEXT UNIQUE NOT NULL,
                course_id TEXT UNIQUE NOT NULL,
                course_code TEXT NOT NULL,
                course_title TEXT,
                program TEXT,
                section TEXT,
                academic_year TEXT,
                semester TEXT,
                faculty_username TEXT,
                faculty_name TEXT,
                clo_report_approved_at TEXT,
                clo_report_approved_by TEXT,
                cqi_plan_approved_at TEXT,
                cqi_plan_approved_by TEXT,
                archived_at TEXT NOT NULL,
                revisit_due_at TEXT NOT NULL,
                revisit_due_date TEXT NOT NULL,
                baseline_clo_metrics_json TEXT NOT NULL,
                recommended_actions_json TEXT NOT NULL,
                overall_revisit_status TEXT NOT NULL DEFAULT 'Pending',
                overall_effectiveness_summary TEXT DEFAULT '',
                revisit_reminder_sent_at TEXT,
                revisit_evaluated_by TEXT,
                revisit_evaluated_at TEXT,
                updated_at TEXT
            )
        """)

        # 13. QR Class Attendance Sessions table
        cur.execute("""
            CREATE TABLE IF NOT EXISTS attendance_sessions (
                session_id TEXT PRIMARY KEY,
                course_id TEXT NOT NULL,
                course_code TEXT,
                course_title TEXT,
                section TEXT,
                instructor_name TEXT,
                owner_username TEXT,
                session_date TEXT NOT NULL,
                session_type TEXT NOT NULL DEFAULT 'regular',
                session_label TEXT,
                no_class_reason TEXT,
                session_token TEXT UNIQUE NOT NULL,
                started_at TEXT,
                ended_at TEXT,
                status TEXT NOT NULL DEFAULT 'active',
                present_cutoff_min INTEGER NOT NULL DEFAULT 15,
                tardy_cutoff_min INTEGER NOT NULL DEFAULT 30,
                records_json TEXT NOT NULL DEFAULT '{}',
                device_locks_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT,
                updated_at TEXT
            )
        """)

        # 14. Assessment Uploads Metadata & Blob Fallback tables
        cur.execute("""
            CREATE TABLE IF NOT EXISTS assessment_uploads (
                upload_id TEXT PRIMARY KEY,
                course_id TEXT NOT NULL,
                assessment_key TEXT NOT NULL,
                category_id TEXT,
                item_id TEXT,
                assessment_code TEXT,
                assessment_type TEXT,
                term TEXT,
                title TEXT,
                filename TEXT NOT NULL,
                content_type TEXT,
                file_size INTEGER,
                storage_backend TEXT,
                storage_path TEXT,
                aligned_clos_json TEXT,
                aligned_cdio_json TEXT,
                aligned_iga_json TEXT,
                extracted_context TEXT,
                context_status TEXT,
                uploaded_by TEXT,
                uploaded_by_name TEXT,
                uploaded_at TEXT,
                uploaded_at_display TEXT
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS assessment_upload_blobs (
                upload_id TEXT PRIMARY KEY,
                raw_blob BLOB NOT NULL,
                updated_at TEXT
            )
        """)

        # 15. Admin-configurable Academic Policies table
        cur.execute("""
            CREATE TABLE IF NOT EXISTS academic_policies (
                policy_key TEXT PRIMARY KEY,
                policy_json TEXT NOT NULL,
                updated_at TEXT,
                updated_by TEXT
            )
        """)

        # 16. Student Manual Grades Overlay table (isolated from Consolidated Class Records)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS student_manual_grades (
                entry_id TEXT PRIMARY KEY,
                student_id TEXT NOT NULL,
                course_code TEXT NOT NULL,
                course_title TEXT NOT NULL,
                units REAL NOT NULL,
                academic_year TEXT NOT NULL,
                semester TEXT NOT NULL,
                transmuted_grade TEXT NOT NULL,
                afg REAL,
                afg_rounded INTEGER,
                source_mode TEXT NOT NULL DEFAULT 'curriculum',
                program_code TEXT,
                prescribed_year_level TEXT,
                prescribed_semester TEXT,
                source_institution TEXT,
                instructor_name TEXT,
                remarks TEXT,
                notes TEXT,
                verification_status TEXT NOT NULL DEFAULT 'Faculty Encoded',
                encoded_by_username TEXT NOT NULL,
                encoded_by_name TEXT,
                encoded_by_role TEXT,
                encoded_at_pst TEXT NOT NULL,
                updated_by_username TEXT,
                updated_by_name TEXT,
                updated_by_role TEXT,
                updated_at_pst TEXT,
                extra_json TEXT
            )
        """)

        # 17. Student Transcript Overrides table (non-destructive course exclusions)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS student_transcript_overrides (
                override_id TEXT PRIMARY KEY,
                student_id TEXT NOT NULL,
                action TEXT NOT NULL DEFAULT 'exclude',
                course_id TEXT,
                course_code TEXT NOT NULL,
                course_title TEXT,
                units REAL,
                academic_year TEXT NOT NULL,
                semester TEXT NOT NULL,
                section TEXT,
                transmuted_grade TEXT,
                reason TEXT,
                removed_by_username TEXT NOT NULL,
                removed_by_name TEXT,
                removed_by_role TEXT,
                removed_at_pst TEXT NOT NULL,
                extra_json TEXT
            )
        """)

        # 18. Official Delinquency Notices audit log table
        cur.execute("""
            CREATE TABLE IF NOT EXISTS delinquency_notices (
                notice_id TEXT PRIMARY KEY,
                student_id TEXT NOT NULL,
                student_name TEXT,
                program_code TEXT,
                academic_year TEXT,
                semester TEXT,
                delinquency_status TEXT NOT NULL,
                delinquency_sub_bases_json TEXT,
                advisory_action TEXT,
                reference_no TEXT,
                guardian_name TEXT,
                guardian_address TEXT,
                advising_remarks TEXT,
                consultation_schedule TEXT,
                dean_name TEXT,
                college_name TEXT,
                released_by TEXT,
                export_format TEXT NOT NULL DEFAULT 'docx',
                issued_by_username TEXT NOT NULL,
                issued_by_name TEXT,
                issued_by_role TEXT,
                issued_at_pst TEXT NOT NULL,
                extra_json TEXT
            )
        """)

        # 19. Student Leave of Absence (LOA) overlay records & attachment blobs
        cur.execute("""
            CREATE TABLE IF NOT EXISTS student_loa_records (
                loa_id TEXT PRIMARY KEY,
                student_id TEXT NOT NULL,
                program_code TEXT,
                duration_type TEXT,
                loa_status TEXT,
                academic_year TEXT,
                semester TEXT,
                is_cross_ay INTEGER NOT NULL DEFAULT 0,
                end_academic_year TEXT,
                end_semester TEXT,
                covered_terms_json TEXT,
                excluded_regular_semesters INTEGER NOT NULL DEFAULT 0,
                excluded_residency_years REAL NOT NULL DEFAULT 0.0,
                reference_no TEXT,
                approval_date TEXT,
                return_term TEXT,
                category TEXT,
                remarks TEXT,
                attachment_blob_id TEXT,
                attachment_filename TEXT,
                attachment_mimetype TEXT,
                attachment_size_bytes INTEGER NOT NULL DEFAULT 0,
                conflict_confirmed INTEGER NOT NULL DEFAULT 0,
                is_revoked INTEGER NOT NULL DEFAULT 0,
                revoke_reason TEXT,
                recorded_by_username TEXT,
                recorded_by_name TEXT,
                recorded_by_role TEXT,
                recorded_at_pst TEXT,
                updated_by_username TEXT,
                updated_by_name TEXT,
                updated_by_role TEXT,
                updated_at_pst TEXT,
                revoked_by_username TEXT,
                revoked_by_name TEXT,
                revoked_by_role TEXT,
                revoked_at_pst TEXT
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS student_loa_blobs (
                blob_id TEXT PRIMARY KEY,
                raw_blob BLOB NOT NULL,
                updated_at REAL NOT NULL
            )
        """)

        # 20. Semestral Program Report narrative & action-plan manual edit overlays
        cur.execute("""
            CREATE TABLE IF NOT EXISTS semestral_report_narratives (
                narrative_key TEXT PRIMARY KEY,
                program_code TEXT NOT NULL,
                academic_year TEXT NOT NULL,
                semester TEXT NOT NULL,
                revision_status TEXT NOT NULL DEFAULT 'draft',
                synthesis_mode TEXT NOT NULL DEFAULT 'Deterministic Analytical Summary',
                edited_by_username TEXT,
                edited_by_name TEXT,
                edited_by_role TEXT,
                created_at_pst TEXT,
                updated_at_pst TEXT,
                finalized_at_pst TEXT,
                finalized_by TEXT,
                payload_json TEXT NOT NULL
            )
        """)

        # Create helpful indexes
        cur.execute("CREATE INDEX IF NOT EXISTS idx_cr_owner ON course_records(owner);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_cr_code ON course_records(course_code);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_ac_cid ON assessment_categories(course_id);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_ai_cid ON assessment_items(course_id);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_scg_cid ON student_course_grades(course_id);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_srs_cid ON syllabus_reviews_and_signatures(course_id);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_sr_sub_sid ON survey_responses(subject_id, student_id);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_cqi_status_sem ON cqi_plans(status, semester_ay);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_un_recipient_created ON user_notifications(recipient_username, created_at DESC);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_un_dedupe ON user_notifications(recipient_username, dedupe_key);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_acc_code_ay ON archived_cqi_cycles(course_code, academic_year);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_acc_prog_status ON archived_cqi_cycles(program, overall_revisit_status);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_att_course_id ON attendance_sessions(course_id);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_att_session_token ON attendance_sessions(session_token);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_au_course_id ON assessment_uploads(course_id);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_student_manual_grades_sid ON student_manual_grades(student_id);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_sto_sid ON student_transcript_overrides(student_id);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_dn_sid ON delinquency_notices(student_id);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_student_loa_student_id ON student_loa_records(student_id);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_srn_program_code ON semestral_report_narratives(program_code);")

        # Dynamic schema migrations
        try:
            cur.execute("ALTER TABLE course_records ADD COLUMN student_acknowledgments_json TEXT;")
        except sqlite3.OperationalError:
            pass
        try:
            cur.execute("ALTER TABLE app_students ADD COLUMN syllabus_acknowledgments TEXT;")
        except sqlite3.OperationalError:
            pass
        try:
            cur.execute("ALTER TABLE app_students ADD COLUMN profile_meta_json TEXT;")
        except sqlite3.OperationalError:
            pass
        for alter_sql in (
            "ALTER TABLE survey_responses ADD COLUMN cqi_anchors_json TEXT;",
            "ALTER TABLE survey_responses ADD COLUMN challenging_topics TEXT;",
        ):
            try:
                cur.execute(alter_sql)
            except sqlite3.OperationalError:
                pass

        conn.commit()
    finally:
        conn.close()


# ==============================================================================
# USER CRUD OPERATIONS
# ==============================================================================

def load_users_from_db() -> Dict[str, Dict[str, Any]]:
    """Loads all users from app_users table (or Firestore when USE_FIREBASE=true)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.load_users_from_db()
    init_db()
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        rows = cur.execute("SELECT * FROM app_users").fetchall()
        result = {}
        for r in rows:
            u = {
                "username": r["username"],
                "password_hash": r["password_hash"],
                "full_name": r["full_name"],
                "email": r["email"],
                "role": r["role"],
                "workflow_roles": json.loads(r["workflow_roles"] or "[]"),
                "program_codes": json.loads(r["program_codes"] or "[]"),
                "department": r["department"],
                "college": r["college"],
                "position_title": r["position_title"],
                "signature_data": r["signature_data"],
                "can_access_faculty_tools": bool(r["can_access_faculty_tools"]),
                "is_staff": bool(r["is_staff"]),
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
            if r["extra_data"]:
                try:
                    extra = json.loads(r["extra_data"])
                    for k, v in extra.items():
                        if k not in u:
                            u[k] = v
                except Exception:
                    pass
            result[r["username"]] = u
        return result
    finally:
        conn.close()


def save_user_to_db(u: Dict[str, Any]) -> None:
    """Inserts or updates a single user into app_users (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.save_user_to_db(u)
    init_db()
    conn = get_db_connection()
    try:
        now_iso = time_utils.now_iso()
        username = u.get("username", "").strip()
        if not username:
            return

        known_keys = {
            "username", "password_hash", "full_name", "email", "role",
            "workflow_roles", "program_codes", "department", "college",
            "position_title", "signature_data", "can_access_faculty_tools",
            "is_staff", "created_at", "updated_at"
        }
        extra = {k: v for k, v in u.items() if k not in known_keys}

        cur = conn.cursor()
        cur.execute("""
            INSERT INTO app_users (
                username, password_hash, full_name, email, role,
                workflow_roles, program_codes, department, college,
                position_title, signature_data, can_access_faculty_tools,
                is_staff, extra_data, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(username) DO UPDATE SET
                password_hash = excluded.password_hash,
                full_name = excluded.full_name,
                email = excluded.email,
                role = excluded.role,
                workflow_roles = excluded.workflow_roles,
                program_codes = excluded.program_codes,
                department = excluded.department,
                college = excluded.college,
                position_title = excluded.position_title,
                signature_data = excluded.signature_data,
                can_access_faculty_tools = excluded.can_access_faculty_tools,
                is_staff = excluded.is_staff,
                extra_data = excluded.extra_data,
                updated_at = excluded.updated_at
        """, (
            username,
            u.get("password_hash"),
            u.get("full_name") or username,
            u.get("email"),
            u.get("role", "faculty"),
            json.dumps(u.get("workflow_roles") or []),
            json.dumps(u.get("program_codes") or []),
            u.get("department"),
            u.get("college"),
            u.get("position_title"),
            u.get("signature_data"),
            1 if u.get("can_access_faculty_tools", True) else 0,
            1 if u.get("is_staff", False) else 0,
            json.dumps(extra) if extra else None,
            u.get("created_at") or now_iso,
            now_iso
        ))
        conn.commit()
    finally:
        conn.close()


def delete_user_from_db(username: str) -> bool:
    """Deletes a user by username from app_users (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.delete_user_from_db(username)
    init_db()
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM app_users WHERE LOWER(username) = LOWER(?)", (username.strip(),))
        deleted = cur.rowcount > 0
        conn.commit()
        return deleted
    finally:
        conn.close()


def save_users_dict_to_db(users_dict: Dict[str, Dict[str, Any]], purge_missing: bool = True) -> None:
    """Saves multiple users into app_users in a single transaction (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.save_users_dict_to_db(users_dict, purge_missing=purge_missing)
    init_db()
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        now_iso = time_utils.now_iso()
        known_keys = {
            "username", "password_hash", "full_name", "email", "role",
            "workflow_roles", "program_codes", "department", "college",
            "position_title", "signature_data", "can_access_faculty_tools",
            "is_staff", "created_at", "updated_at"
        }
        if purge_missing and users_dict:
            valid_keys = [k.lower().strip() for k in users_dict.keys()]
            placeholders = ",".join("?" for _ in valid_keys)
            cur.execute(f"DELETE FROM app_users WHERE LOWER(username) NOT IN ({placeholders})", valid_keys)

        for uname, u in users_dict.items():
            username = (u.get("username") or uname).strip()
            if not username:
                continue
            extra = {k: v for k, v in u.items() if k not in known_keys}
            cur.execute("""
                INSERT INTO app_users (
                    username, password_hash, full_name, email, role,
                    workflow_roles, program_codes, department, college,
                    position_title, signature_data, can_access_faculty_tools,
                    is_staff, extra_data, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(username) DO UPDATE SET
                    password_hash = excluded.password_hash,
                    full_name = excluded.full_name,
                    email = excluded.email,
                    role = excluded.role,
                    workflow_roles = excluded.workflow_roles,
                    program_codes = excluded.program_codes,
                    department = excluded.department,
                    college = excluded.college,
                    position_title = excluded.position_title,
                    signature_data = excluded.signature_data,
                    can_access_faculty_tools = excluded.can_access_faculty_tools,
                    is_staff = excluded.is_staff,
                    extra_data = excluded.extra_data,
                    updated_at = excluded.updated_at
            """, (
                username,
                u.get("password_hash"),
                u.get("full_name") or username,
                u.get("email"),
                u.get("role", "faculty"),
                json.dumps(u.get("workflow_roles") or []),
                json.dumps(u.get("program_codes") or []),
                u.get("department"),
                u.get("college"),
                u.get("position_title"),
                u.get("signature_data"),
                1 if u.get("can_access_faculty_tools", True) else 0,
                1 if u.get("is_staff", False) else 0,
                json.dumps(extra) if extra else None,
                u.get("created_at") or now_iso,
                now_iso
            ))
        conn.commit()
    finally:
        conn.close()


# ==============================================================================
# STUDENT CRUD OPERATIONS
# ==============================================================================

STUDENT_EXTENDED_META_KEYS = (
    "middle_name",
    "suffix",
    "program_code",
    "year_level",
    "entry_academic_year",
    "entry_semester",
    "curriculum_version",
    "status",
    "is_active",
    "portal_access_enabled",
    "portal_access_status",
    "must_change_password",
    "credential_mode",
    "has_custom_password",
    "source",
    "created_by",
    "created_at_pst",
    "last_updated_at_pst",
    "updated_by",
    "last_login",
    "portal_access_updated_at_pst",
    "portal_access_updated_by",
    "password_set_at_pst",
    "role",
)


def _parse_profile_meta_json(raw_meta: Any) -> Dict[str, Any]:
    if isinstance(raw_meta, dict):
        return copy.deepcopy(raw_meta)
    if isinstance(raw_meta, str) and raw_meta.strip():
        try:
            parsed = json.loads(raw_meta)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return {}


def _merge_student_profile_meta(student: Dict[str, Any], existing_meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    meta = copy.deepcopy(existing_meta) if isinstance(existing_meta, dict) else {}
    raw_in_meta = student.get("profile_meta_json")
    if raw_in_meta:
        for k, v in _parse_profile_meta_json(raw_in_meta).items():
            meta[k] = v
    for k in STUDENT_EXTENDED_META_KEYS:
        if k in student and student[k] is not None:
            meta[k] = copy.deepcopy(student[k])
    return meta


def _apply_legacy_student_defaults(s: Dict[str, Any]) -> Dict[str, Any]:
    s.setdefault("status", "active")
    if "is_active" not in s or s.get("is_active") is None:
        s["is_active"] = 0 if str(s.get("status") or "").strip().lower() in ("inactive", "disabled", "suspended") else 1
    if "portal_access_enabled" not in s or s.get("portal_access_enabled") is None:
        is_act = s.get("is_active", 1)
        st_low = str(s.get("status") or "active").strip().lower()
        s["portal_access_enabled"] = not (
            is_act in (0, False, "0", "false") or st_low in ("inactive", "disabled", "suspended")
        )
    s.setdefault("role", "student")
    return s


def _hydrate_student_row(r: sqlite3.Row) -> Dict[str, Any]:
    keys = r.keys()
    sid = r["student_id"]
    s: Dict[str, Any] = {
        "student_id": sid,
        "username": r["username"] or sid,
        "password_hash": r["password_hash"],
        "full_name": r["full_name"],
        "name": r["full_name"],
        "first_name": r["first_name"],
        "last_name": r["last_name"],
        "email": r["email"],
        "program_year": r["program_year"],
        "signature_data": r["signature_data"],
        "signature_updated_at": r["signature_updated_at"],
        "enrolled_courses": json.loads(r["enrolled_courses"] or "[]"),
        "assessment_acknowledgments": json.loads(r["assessment_acknowledgments"] or "{}"),
        "syllabus_acknowledgments": json.loads(r["syllabus_acknowledgments"] or "{}") if ("syllabus_acknowledgments" in keys and r["syllabus_acknowledgments"]) else {},
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }
    if "profile_meta_json" in keys and r["profile_meta_json"]:
        meta = _parse_profile_meta_json(r["profile_meta_json"])
        for mk, mv in meta.items():
            if mk in STUDENT_EXTENDED_META_KEYS or mk not in s:
                s[mk] = mv
    return _apply_legacy_student_defaults(s)


def load_students_from_db() -> Dict[str, Dict[str, Any]]:
    """Loads all students from app_students table (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.load_students_from_db()
    init_db()
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        rows = cur.execute("SELECT * FROM app_students").fetchall()
        result = {}
        for r in rows:
            s = _hydrate_student_row(r)
            result[s["student_id"]] = s
        return result
    finally:
        conn.close()


def get_student_by_id(student_id: str) -> Optional[Dict[str, Any]]:
    """Loads a single student profile by student_id from app_students (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.get_student_by_id(student_id)
    sid = str(student_id or "").strip()
    if not sid:
        return None
    init_db()
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        row = cur.execute(
            "SELECT * FROM app_students WHERE LOWER(student_id) = ?",
            (sid.lower(),),
        ).fetchone()
        if not row:
            sid_norm = re.sub(r"\s*-\s*", "-", sid.lower())
            for r in cur.execute("SELECT * FROM app_students").fetchall():
                r_norm = re.sub(r"\s*-\s*", "-", str(r["student_id"] or "").strip().lower())
                if r_norm == sid_norm:
                    row = r
                    break
        if not row:
            return None
        return _hydrate_student_row(row)
    finally:
        conn.close()


def save_student_to_db(student: Dict[str, Any]) -> Dict[str, Any]:
    """Inserts or updates a single student record into app_students (or Firestore) without purging others."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.save_student_to_db(student)
    if not isinstance(student, dict):
        raise ValueError("student must be a dict")
    student_id = str(student.get("student_id") or "").strip()
    if not student_id:
        raise ValueError("student_id is required")

    init_db()
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        now_iso = time_utils.now_iso()
        existing_row = cur.execute(
            "SELECT * FROM app_students WHERE student_id = ? OR LOWER(student_id) = ?",
            (student_id, student_id.lower()),
        ).fetchone()

        existing_meta: Dict[str, Any] = {}
        if existing_row is not None:
            student_id = existing_row["student_id"]
            if "profile_meta_json" in existing_row.keys() and existing_row["profile_meta_json"]:
                existing_meta = _parse_profile_meta_json(existing_row["profile_meta_json"])

        merged_meta = _merge_student_profile_meta(student, existing_meta)
        meta_json = json.dumps(merged_meta, ensure_ascii=False) if merged_meta else None

        def _pick(col: str, default: Any = None) -> Any:
            if col in student and student[col] is not None:
                return student[col]
            if existing_row is not None and col in existing_row.keys() and existing_row[col] is not None:
                return existing_row[col]
            return default

        username = str(_pick("username", student_id) or student_id).strip()
        password_hash = _pick("password_hash", None)
        full_name = (
            student.get("full_name")
            if student.get("full_name") is not None
            else (
                student.get("name")
                if student.get("name") is not None
                else (existing_row["full_name"] if existing_row is not None else student_id)
            )
        ) or student_id
        first_name = _pick("first_name", None)
        last_name = _pick("last_name", None)
        email = _pick("email", None)
        program_year = _pick("program_year", None)
        signature_data = _pick("signature_data", None)
        signature_updated_at = _pick("signature_updated_at", None)

        if "enrolled_courses" in student and student["enrolled_courses"] is not None:
            enrolled_json = json.dumps(student["enrolled_courses"])
        elif existing_row is not None and existing_row["enrolled_courses"]:
            enrolled_json = existing_row["enrolled_courses"]
        else:
            enrolled_json = "[]"

        if "assessment_acknowledgments" in student and student["assessment_acknowledgments"] is not None:
            assess_acks_json = json.dumps(student["assessment_acknowledgments"])
        elif existing_row is not None and existing_row["assessment_acknowledgments"]:
            assess_acks_json = existing_row["assessment_acknowledgments"]
        else:
            assess_acks_json = "{}"

        if "syllabus_acknowledgments" in student and student["syllabus_acknowledgments"] is not None:
            syl_acks_json = json.dumps(student["syllabus_acknowledgments"])
        elif existing_row is not None and "syllabus_acknowledgments" in existing_row.keys() and existing_row["syllabus_acknowledgments"]:
            syl_acks_json = existing_row["syllabus_acknowledgments"]
        else:
            syl_acks_json = "{}"

        created_at = _pick("created_at", now_iso) or now_iso

        cur.execute("""
            INSERT INTO app_students (
                student_id, username, password_hash, full_name,
                first_name, last_name, email, program_year,
                signature_data, signature_updated_at, enrolled_courses,
                assessment_acknowledgments, syllabus_acknowledgments,
                profile_meta_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(student_id) DO UPDATE SET
                username = excluded.username,
                password_hash = excluded.password_hash,
                full_name = excluded.full_name,
                first_name = excluded.first_name,
                last_name = excluded.last_name,
                email = excluded.email,
                program_year = excluded.program_year,
                signature_data = excluded.signature_data,
                signature_updated_at = excluded.signature_updated_at,
                enrolled_courses = excluded.enrolled_courses,
                assessment_acknowledgments = excluded.assessment_acknowledgments,
                syllabus_acknowledgments = excluded.syllabus_acknowledgments,
                profile_meta_json = excluded.profile_meta_json,
                updated_at = excluded.updated_at
        """, (
            student_id,
            username,
            password_hash,
            full_name,
            first_name,
            last_name,
            email,
            program_year,
            signature_data,
            signature_updated_at,
            enrolled_json,
            assess_acks_json,
            syl_acks_json,
            meta_json,
            created_at,
            now_iso,
        ))
        conn.commit()
        saved_row = cur.execute("SELECT * FROM app_students WHERE student_id = ?", (student_id,)).fetchone()
        return _hydrate_student_row(saved_row)
    finally:
        conn.close()


def delete_student_from_db(student_id: str) -> bool:
    """Deletes a student by student_id from app_students (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.delete_student_from_db(student_id)
    init_db()
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM app_students WHERE student_id = ?", (str(student_id).strip(),))
        deleted = cur.rowcount > 0
        conn.commit()
        return deleted
    finally:
        conn.close()


def disenroll_student_from_course_db(student_id: str, course_id: str) -> bool:
    """
    Disenrolls a student from a course in SQLite (or Firestore):
    1. Deletes student's row from student_course_grades for this course_id.
    2. Updates app_students to remove course_id from enrolled_courses.
    3. Explicitly commits the SQLite transaction.
    """
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.disenroll_student_from_course_db(student_id, course_id)
    init_db()
    sid = str(student_id or "").strip()
    cid = str(course_id or "").strip()
    if not sid or not cid:
        return False

    conn = get_db_connection()
    try:
        cur = conn.cursor()
        # 1. Delete from student_course_grades
        cur.execute("""
            DELETE FROM student_course_grades 
            WHERE course_id = ? AND (student_id = ? OR student_id = ?)
        """, (cid, sid, sid.lower()))

        # 2. Update enrolled_courses in app_students
        cur.execute("SELECT student_id, enrolled_courses FROM app_students WHERE student_id = ? OR student_id = ?", (sid, sid.lower()))
        rows = cur.fetchall()
        for r in rows:
            r_sid = r["student_id"]
            try:
                enrolled = json.loads(r["enrolled_courses"] or "[]")
            except Exception:
                enrolled = []
            new_enrolled = [c for c in enrolled if str(c).strip().lower() != cid.lower()]
            cur.execute("UPDATE app_students SET enrolled_courses = ? WHERE student_id = ?", (json.dumps(new_enrolled), r_sid))

        conn.commit()
        return True
    finally:
        conn.close()


def save_students_dict_to_db(students_dict: Dict[str, Dict[str, Any]], purge_missing: bool = True) -> None:
    """Saves multiple students into app_students table (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.save_students_dict_to_db(students_dict, purge_missing=purge_missing)
    init_db()
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        now_iso = time_utils.now_iso()
        if purge_missing and students_dict:
            valid_sids = [str(k).strip() for k in students_dict.keys()]
            placeholders = ",".join("?" for _ in valid_sids)
            cur.execute(f"DELETE FROM app_students WHERE student_id NOT IN ({placeholders})", valid_sids)

        existing_meta_by_sid: Dict[str, Dict[str, Any]] = {}
        try:
            for mr in cur.execute("SELECT student_id, profile_meta_json FROM app_students").fetchall():
                if mr["profile_meta_json"]:
                    existing_meta_by_sid[str(mr["student_id"]).strip()] = _parse_profile_meta_json(mr["profile_meta_json"])
        except Exception:
            pass

        for sid, s in students_dict.items():
            student_id = str(s.get("student_id") or sid).strip()
            if not student_id:
                continue
            merged_meta = _merge_student_profile_meta(s, existing_meta_by_sid.get(student_id))
            meta_json = json.dumps(merged_meta, ensure_ascii=False) if merged_meta else None
            cur.execute("""
                INSERT INTO app_students (
                    student_id, username, password_hash, full_name,
                    first_name, last_name, email, program_year,
                    signature_data, signature_updated_at, enrolled_courses,
                    assessment_acknowledgments, syllabus_acknowledgments,
                    profile_meta_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(student_id) DO UPDATE SET
                    username = excluded.username,
                    password_hash = excluded.password_hash,
                    full_name = excluded.full_name,
                    first_name = excluded.first_name,
                    last_name = excluded.last_name,
                    email = excluded.email,
                    program_year = excluded.program_year,
                    signature_data = excluded.signature_data,
                    signature_updated_at = excluded.signature_updated_at,
                    enrolled_courses = excluded.enrolled_courses,
                    assessment_acknowledgments = excluded.assessment_acknowledgments,
                    syllabus_acknowledgments = excluded.syllabus_acknowledgments,
                    profile_meta_json = excluded.profile_meta_json,
                    updated_at = excluded.updated_at
            """, (
                student_id,
                s.get("username") or student_id,
                s.get("password_hash"),
                s.get("full_name") or s.get("name") or student_id,
                s.get("first_name"),
                s.get("last_name"),
                s.get("email"),
                s.get("program_year"),
                s.get("signature_data"),
                s.get("signature_updated_at"),
                json.dumps(s.get("enrolled_courses") or []),
                json.dumps(s.get("assessment_acknowledgments") or {}),
                json.dumps(s.get("syllabus_acknowledgments") or {}),
                meta_json,
                s.get("created_at") or now_iso,
                now_iso
            ))
        conn.commit()
    finally:
        conn.close()


# ==============================================================================
# COURSE DOCUMENT & RELATIONAL ASSESSMENT CRUD OPERATIONS
# ==============================================================================

def save_course_to_db(doc: Dict[str, Any]) -> None:
    """
    Saves course document and synchronizes child relational tables:
    - course_records
    - assessment_categories
    - assessment_items
    - student_course_grades
    - syllabus_reviews_and_signatures
    - syllabus_evaluations
    """
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.save_course_to_db(doc)
    init_db()
    cid = doc.get("id") or doc.get("course_id")
    if not cid:
        return

    bp = doc.get("blueprint") or {}
    meta = bp.get("metadata") or {}
    wf = doc.get("workflow") or {}
    cr_wf = doc.get("class_record_workflow") or {}

    owner = doc.get("owner") or "default"
    code = (doc.get("course_code") or meta.get("course_code") or "Course").strip()
    title = (doc.get("course_title") or meta.get("course_title") or "").strip()
    section = (doc.get("section") or meta.get("section") or "1A").strip()
    sem_ay = (doc.get("semester_ay") or meta.get("semester_ay") or "1st Semester, A.Y. 2026-2027").strip()
    schedule = meta.get("schedule") or doc.get("schedule") or ""
    prog_code = (meta.get("program_code") or doc.get("program") or "EE").strip().upper()
    yr_level = meta.get("year_level") or ""
    try:
        credit_units = float(meta.get("credit_units") or 3.0)
    except (ValueError, TypeError):
        credit_units = 3.0

    wf_status = str(wf.get("status") or doc.get("workflow_status") or "draft").strip()
    is_editable = wf_status in ("draft", "returned")
    is_approved_flag = (wf_status == "approved") or (
        not is_editable and bool(wf.get("dean_approved") or doc.get("dean_approved"))
    )
    is_locked_flag = not is_editable
    if isinstance(wf, dict):
        wf["status"] = wf_status
        wf["is_locked"] = is_locked_flag
        wf["approved"] = (wf_status == "approved")
        wf["dean_approved"] = bool(is_approved_flag)
        if is_approved_flag:
            if not wf.get("dean_approved_at"):
                wf["dean_approved_at"] = doc.get("dean_approved_at") or wf.get("approved_at")
            if not wf.get("dean_approved_by") and doc.get("dean_approved_by"):
                wf["dean_approved_by"] = doc.get("dean_approved_by")
        elif is_editable:
            wf["dean_approved"] = False
            wf["approved"] = False

    doc["workflow_status"] = wf_status
    doc["is_approved"] = (wf_status == "approved")
    doc["is_locked"] = is_locked_flag
    doc["dean_approved"] = bool(is_approved_flag)
    doc["dean_approved_at"] = wf.get("dean_approved_at") or doc.get("dean_approved_at") or wf.get("approved_at")
    doc["dean_approved_by"] = wf.get("dean_approved_by") or doc.get("dean_approved_by")
    doc["resolved"] = (wf_status == "approved")
    if wf_status == "approved":
        doc["status"] = "Approved"

    now_iso = time_utils.now_iso()
    created_at = doc.get("created_at") or now_iso

    # Ensure student_acknowledgments is preserved in workflow, blueprint, and doc
    acks = doc.get("student_acknowledgments") or wf.get("student_acknowledgments") or bp.get("student_acknowledgments") or []
    if acks:
        doc["student_acknowledgments"] = acks
        wf["student_acknowledgments"] = acks
        bp["student_acknowledgments"] = acks

    conn = get_db_connection()
    try:
        cur = conn.cursor()

        # 1. Upsert course_records
        cur.execute("""
            INSERT INTO course_records (
                course_id, owner, course_code, course_title, section,
                semester_ay, schedule, program_code, year_level,
                credit_units, workflow_status, blueprint_json,
                workflow_json, class_record_workflow_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(course_id) DO UPDATE SET
                owner = excluded.owner,
                course_code = excluded.course_code,
                course_title = excluded.course_title,
                section = excluded.section,
                semester_ay = excluded.semester_ay,
                schedule = excluded.schedule,
                program_code = excluded.program_code,
                year_level = excluded.year_level,
                credit_units = excluded.credit_units,
                workflow_status = excluded.workflow_status,
                blueprint_json = excluded.blueprint_json,
                workflow_json = excluded.workflow_json,
                class_record_workflow_json = excluded.class_record_workflow_json,
                updated_at = excluded.updated_at
        """, (
            cid, owner, code, title, section, sem_ay, schedule,
            prog_code, yr_level, credit_units, wf_status,
            json.dumps(bp), json.dumps(wf), json.dumps(cr_wf),
            created_at, now_iso
        ))

        try:
            cur.execute("UPDATE course_records SET student_acknowledgments_json = ? WHERE course_id = ?", (json.dumps(acks), cid))
        except Exception:
            pass

        # 2. Sync assessment_categories and assessment_items
        cur.execute("DELETE FROM assessment_items WHERE course_id = ?", (cid,))
        cur.execute("DELETE FROM assessment_categories WHERE course_id = ?", (cid,))

        categories = bp.get("categories") or []
        for cat in categories:
            cat_id = cat.get("category_id") or cat.get("assessment_code") or "CAT"
            term = cat.get("term") or "Midterm"
            name = cat.get("name") or "Category"
            a_code = cat.get("assessment_code") or ""
            a_type = cat.get("assessment_type") or "SA"
            try:
                wt = float(cat.get("weight_pct") or 0.0)
            except (ValueError, TypeError):
                wt = 0.0
            is_maj = 1 if cat.get("is_major_assessment") else 0
            lec_lab = cat.get("lec_lab") or "Lecture"

            cur.execute("""
                INSERT INTO assessment_categories (
                    course_id, category_id, term, name, assessment_code,
                    assessment_type, weight_pct, is_major, lec_lab
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (cid, cat_id, term, name, a_code, a_type, wt, is_maj, lec_lab))

            for it in cat.get("items", []):
                item_id = it.get("item_id") or "ITEM"
                it_name = it.get("name") or item_id
                try:
                    max_score = float(it.get("max_score") or 30.0)
                except (ValueError, TypeError):
                    max_score = 30.0
                co_id = it.get("co_id") or "CLO1"
                try:
                    it_wt = float(it.get("weight_pct") or 0.0)
                except (ValueError, TypeError):
                    it_wt = 0.0
                clo_pts_json = json.dumps(it.get("clo_points") or {})

                cur.execute("""
                    INSERT INTO assessment_items (
                        course_id, category_id, item_id, name, max_score,
                        co_id, weight_pct, clo_points_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (cid, cat_id, item_id, it_name, max_score, co_id, it_wt, clo_pts_json))

        # 3. Sync student_course_grades
        cur.execute("DELETE FROM student_course_grades WHERE course_id = ?", (cid,))
        students = bp.get("students") or []
        for st in students:
            st_id = str(st.get("student_id") or "").strip()
            if not st_id:
                continue
            st_name = st.get("name") or f"{st.get('last_name', '')}, {st.get('first_name', '')}".strip(", ")
            scores_json = json.dumps(st.get("scores") or {})
            acks_json = json.dumps(st.get("assessment_acknowledgments") or {})
            cur.execute("""
                INSERT INTO student_course_grades (
                    course_id, student_id, student_name, scores_json,
                    assessment_acknowledgments_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
            """, (cid, st_id, st_name, scores_json, acks_json, now_iso))

        # 4. Sync syllabus_reviews_and_signatures
        cur.execute("DELETE FROM syllabus_reviews_and_signatures WHERE course_id = ?", (cid,))
        signatures = wf.get("signatures") or []
        for s in signatures:
            cur.execute("""
                INSERT INTO syllabus_reviews_and_signatures (
                    course_id, step, role, username, full_name,
                    decision, remarks, signature_data, signed_at, content_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                cid,
                s.get("step", ""),
                s.get("role", ""),
                s.get("username", ""),
                s.get("full_name", ""),
                s.get("decision", "approved"),
                s.get("remarks", ""),
                s.get("signature_data", ""),
                s.get("signed_at", now_iso),
                s.get("content_hash", "")
            ))

        # 5. Sync syllabus_evaluations
        cl = wf.get("checklist") or {}
        if cl:
            cur.execute("""
                INSERT INTO syllabus_evaluations (
                    course_id, responses_json, comments_json, recommendations,
                    general_remarks, faculty_action_taken, overall_recommendation,
                    revision_type, other_comments, updated_by, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(course_id) DO UPDATE SET
                    responses_json = excluded.responses_json,
                    comments_json = excluded.comments_json,
                    recommendations = excluded.recommendations,
                    general_remarks = excluded.general_remarks,
                    faculty_action_taken = excluded.faculty_action_taken,
                    overall_recommendation = excluded.overall_recommendation,
                    revision_type = excluded.revision_type,
                    other_comments = excluded.other_comments,
                    updated_by = excluded.updated_by,
                    updated_at = excluded.updated_at
            """, (
                cid,
                json.dumps(cl.get("responses") or {}),
                json.dumps(cl.get("comments") or {}),
                cl.get("recommendations", ""),
                cl.get("general_remarks", ""),
                cl.get("faculty_action_taken", ""),
                cl.get("overall_recommendation", ""),
                cl.get("revision_type", ""),
                cl.get("other_comments", ""),
                cl.get("updated_by", ""),
                cl.get("updated_at", now_iso)
            ))

        conn.commit()
    finally:
        conn.close()


def get_enrolled_students_for_course(course_id: str, section: str = "", program_code: str = "", exclude_student_ids: Optional[Any] = None) -> List[Dict[str, Any]]:
    """
    Queries SQLite database (app_students joined with student_course_grades)
    to fetch all students enrolled in or associated with this course and section.
    
    Matches by:
      1. Student has a grade entry in student_course_grades for course_id
      2. Student's enrolled_courses list contains course_id
      3. Student's program_year matches the course section or its variants (e.g., 'EE 2A', 'BSEE 2A', '2A')
      4. Fallback to student_store / data/students.json
    
    Returns clean student records with scores and acknowledgments populated.
    """
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.get_enrolled_students_for_course(
            course_id, section=section, program_code=program_code, exclude_student_ids=exclude_student_ids
        )
    init_db()
    cid = (course_id or "").strip()
    sec = (section or "").strip()
    prog = (program_code or "").strip().upper()

    cid_like = f'%"{cid}"%'

    # Extract section tokens e.g. 'EE 2A', '2A', 'BSEE 2A'
    sec_tokens = [s.strip() for s in sec.split(",") if s.strip()]
    sec_variants = set()
    for s in sec_tokens:
        sec_variants.add(s)
        sec_variants.add(s.upper())
        clean = re.sub(r'^(BSEE|BSCE|BSCpE|BSECE|BSME|EE)\s*', '', s, flags=re.I).strip()
        if clean:
            sec_variants.add(clean)
            sec_variants.add(f"EE {clean}")
            sec_variants.add(f"BSEE {clean}")
            if prog:
                sec_variants.add(f"{prog} {clean}")

    def _norm(v: str) -> str:
        return re.sub(r"[^A-Za-z0-9]", "", str(v or "")).lower()

    enrolled_students: Dict[str, Dict[str, Any]] = {}

    conn = get_db_connection()
    try:
        cur = conn.cursor()

        # 1. Query app_students joined with student_course_grades
        conditions = ["s.enrolled_courses LIKE ?", "g.course_id = ?"]
        params = [cid_like, cid]

        for v in sec_variants:
            conditions.append("s.program_year = ?")
            params.append(v)
            conditions.append("s.program_year LIKE ?")
            params.append(f"%{v}%")

        where_clause = " OR ".join(conditions)
        query = f"""
            SELECT DISTINCT
                s.student_id,
                s.username,
                s.full_name,
                s.first_name,
                s.last_name,
                s.email,
                s.program_year,
                s.enrolled_courses,
                s.assessment_acknowledgments AS student_acks,
                g.scores_json,
                g.assessment_acknowledgments_json AS grade_acks
            FROM app_students s
            LEFT JOIN student_course_grades g ON (s.student_id = g.student_id AND g.course_id = ?)
            WHERE {where_clause}
            ORDER BY s.last_name, s.first_name, s.student_id
        """
        all_params = [cid] + params
        rows = cur.execute(query, all_params).fetchall()
        for r in rows:
            sid = str(r["student_id"] or "").strip()
            if not sid:
                continue

            if exclude_student_ids and str(sid).strip().lower() in [str(x).strip().lower() for x in exclude_student_ids]:
                continue

            norm_id = _norm(sid)
            scores = {}
            if r["scores_json"]:
                try:
                    scores = json.loads(r["scores_json"])
                except Exception:
                    pass
            acks = {}
            if r["grade_acks"]:
                try:
                    acks = json.loads(r["grade_acks"])
                except Exception:
                    pass
            elif r["student_acks"]:
                try:
                    all_s_acks = json.loads(r["student_acks"])
                    acks = all_s_acks.get(cid, {})
                except Exception:
                    pass

            first = (r["first_name"] or "").strip()
            last = (r["last_name"] or "").strip()
            full = (r["full_name"] or "").strip()
            if not last and full:
                if "," in full:
                    parts = [p.strip() for p in full.split(",", 1)]
                    last = parts[0]
                    first = parts[1]
                else:
                    parts = full.split()
                    last = parts[-1] if parts else ""
                    first = " ".join(parts[:-1]) if len(parts) > 1 else full

            enrolled_students[norm_id] = {
                "student_id": sid,
                "first_name": first,
                "last_name": last,
                "name": full or (f"{last}, {first}".strip(", ") if (last or first) else sid),
                "email": r["email"] or f"{sid.lower()}@usep.edu.ph",
                "program_year": r["program_year"] or sec,
                "scores": scores,
                "assessment_acknowledgments": acks,
            }

        # 2. Merge stored grades for enrolled students
        grade_rows = cur.execute(
            "SELECT student_id, scores_json, assessment_acknowledgments_json FROM student_course_grades WHERE course_id = ?",
            (cid,)
        ).fetchall()
        for gr in grade_rows:
            sid = str(gr["student_id"] or "").strip()
            if not sid:
                continue
            if exclude_student_ids and str(sid).strip().lower() in [str(x).strip().lower() for x in exclude_student_ids]:
                continue
            norm_id = _norm(sid)
            if norm_id in enrolled_students:
                if gr["scores_json"]:
                    try:
                        sc = json.loads(gr["scores_json"])
                        enrolled_students[norm_id]["scores"].update(sc)
                    except Exception:
                        pass
                if gr["assessment_acknowledgments_json"]:
                    try:
                        ga = json.loads(gr["assessment_acknowledgments_json"])
                        enrolled_students[norm_id].setdefault("assessment_acknowledgments", {}).update(ga)
                    except Exception:
                        pass
    finally:
        conn.close()

    # 3. Check JSON student_store fallback
    try:
        from student_store import _load_students
        json_students = _load_students()
        for s_norm, s_prof in json_students.items():
            sid = str(s_prof.get("student_id") or s_norm).strip()
            if not sid:
                continue
            if exclude_student_ids and str(sid).strip().lower() in [str(x).strip().lower() for x in exclude_student_ids]:
                continue
            norm_id = _norm(sid)
            c_enrolled = s_prof.get("enrolled_courses") or []
            py = str(s_prof.get("program_year") or "").strip()
            matches_course = (cid in c_enrolled)
            if not matches_course and sec_variants and (c_enrolled is None or len(c_enrolled) == 0):
                matches_course = any(v.lower() == py.lower() or v.lower() in py.lower() for v in sec_variants)

            if matches_course:
                if norm_id in enrolled_students:
                    c_acks = (s_prof.get("assessment_acknowledgments") or {}).get(cid) or {}
                    if c_acks:
                        enrolled_students[norm_id].setdefault("assessment_acknowledgments", {}).update(c_acks)
                else:
                    first = s_prof.get("first_name") or ""
                    last = s_prof.get("last_name") or ""
                    full = s_prof.get("full_name") or s_prof.get("name") or ""
                    enrolled_students[norm_id] = {
                        "student_id": sid,
                        "first_name": first,
                        "last_name": last,
                        "name": full or (f"{last}, {first}".strip(", ") if (last or first) else sid),
                        "email": s_prof.get("email") or f"{sid.lower()}@usep.edu.ph",
                        "program_year": py or sec,
                        "scores": {},
                        "assessment_acknowledgments": (s_prof.get("assessment_acknowledgments") or {}).get(cid) or {},
                    }
    except Exception as e:
        logger.debug("student_store check error: %s", e)

    return list(enrolled_students.values())


def load_course_from_db(course_id: str) -> Optional[Dict[str, Any]]:
    """Loads a course document by course_id from SQLite (or Firestore), ensuring categories and enrolled students are populated."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.load_course_from_db(course_id)
    init_db()
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        row = cur.execute("SELECT * FROM course_records WHERE course_id = ?", (course_id,)).fetchone()
        if not row:
            return None

        bp = json.loads(row["blueprint_json"] or "{}")
        wf = json.loads(row["workflow_json"] or "{}")
        cr_wf = json.loads(row["class_record_workflow_json"] or "{}")

        # 1. Ensure categories are populated if missing from blueprint_json
        if not bp.get("categories"):
            cat_rows = cur.execute("SELECT * FROM assessment_categories WHERE course_id = ? ORDER BY id", (course_id,)).fetchall()
            if cat_rows:
                cats = []
                for cr in cat_rows:
                    cat_id = cr["category_id"]
                    it_rows = cur.execute("SELECT * FROM assessment_items WHERE course_id = ? AND category_id = ? ORDER BY id", (course_id, cat_id)).fetchall()
                    items = []
                    for ir in it_rows:
                        clo_pts = {}
                        if ir["clo_points_json"]:
                            try:
                                clo_pts = json.loads(ir["clo_points_json"])
                            except Exception:
                                pass
                        items.append({
                            "item_id": ir["item_id"],
                            "name": ir["name"],
                            "max_score": float(ir["max_score"] or 30.0),
                            "co_id": ir["co_id"] or "CLO1",
                            "weight_pct": float(ir["weight_pct"] or 0.0),
                            "clo_points": clo_pts
                        })
                    cats.append({
                        "category_id": cat_id,
                        "term": cr["term"],
                        "name": cr["name"],
                        "assessment_code": cr["assessment_code"],
                        "assessment_type": cr["assessment_type"],
                        "weight_pct": float(cr["weight_pct"] or 0.0),
                        "is_major_assessment": bool(cr["is_major"]),
                        "lec_lab": cr["lec_lab"] or "Lecture",
                        "items": items
                    })
                bp["categories"] = cats

        # 2. Populate enrolled students from database if blueprint has no students yet and not yet initialized
        existing_sts = bp.setdefault("students", [])
        is_initialized = bool(bp.get("class_record_initialized") or bp.get("students_initialized"))
        if not existing_sts and not is_initialized:
            enrolled = get_enrolled_students_for_course(row["course_id"], row["section"], row["program_code"])
            if enrolled:
                bp["students"] = enrolled
                bp["class_record_initialized"] = True

        # 3. Restore student_acknowledgments
        acks = []
        try:
            if "student_acknowledgments_json" in row.keys() and row["student_acknowledgments_json"]:
                acks = json.loads(row["student_acknowledgments_json"])
        except Exception:
            pass
        if not acks:
            acks = wf.get("student_acknowledgments") or bp.get("student_acknowledgments") or []

        wf_status = wf.get("status") or row["workflow_status"] or "draft"
        if wf and not wf.get("status") and wf_status:
            wf["status"] = wf_status
        is_editable = wf_status in ("draft", "returned")
        is_approved_flag = (wf_status == "approved") or (not is_editable and bool(wf.get("dean_approved")))
        is_locked_flag = not is_editable

        doc = {
            "id": row["course_id"],
            "course_id": row["course_id"],
            "owner": row["owner"],
            "course_code": row["course_code"],
            "course_title": row["course_title"],
            "section": row["section"],
            "semester_ay": row["semester_ay"],
            "schedule": row["schedule"],
            "program": row["program_code"],
            "workflow_status": wf_status,
            "is_approved": (wf_status == "approved"),
            "is_locked": is_locked_flag,
            "dean_approved": is_approved_flag,
            "dean_approved_at": wf.get("dean_approved_at") or wf.get("approved_at"),
            "dean_approved_by": wf.get("dean_approved_by"),
            "resolved": (wf_status == "approved"),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "blueprint": bp,
            "workflow": wf,
            "class_record_workflow": cr_wf,
            "student_acknowledgments": acks
        }
        if wf_status == "approved":
            doc["status"] = "Approved"
        if isinstance(bp, dict) and "tos" in bp:
            doc["tos"] = bp["tos"]
        return doc
    finally:
        conn.close()


def list_courses_from_db_for_user(username: str) -> List[Dict[str, Any]]:
    """Lists courses owned or authored by username from SQLite (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.list_courses_from_db_for_user(username)
    init_db()
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        u_lower = username.strip().lower()
        rows = cur.execute("SELECT * FROM course_records").fetchall()
        courses = []
        for r in rows:
            owner = (r["owner"] or "").lower()
            bp = json.loads(r["blueprint_json"] or "{}")
            meta = bp.get("metadata") or {}
            authors = meta.get("authors") or []
            author_unames = [(a.get("username") or "").lower() for a in authors if isinstance(a, dict)]
            if u_lower in (owner, "admin") or u_lower in author_unames:
                courses.append({
                    "id": r["course_id"],
                    "course_id": r["course_id"],
                    "owner": r["owner"],
                    "course_code": r["course_code"],
                    "course_title": r["course_title"],
                    "section": r["section"],
                    "semester_ay": r["semester_ay"],
                    "schedule": r["schedule"],
                    "program": r["program_code"],
                    "workflow_status": r["workflow_status"],
                    "created_at": r["created_at"],
                    "updated_at": r["updated_at"],
                    "blueprint": bp,
                    "workflow": json.loads(r["workflow_json"] or "{}"),
                    "class_record_workflow": json.loads(r["class_record_workflow_json"] or "{}")
                })
        return courses
    finally:
        conn.close()


def list_all_courses_from_db() -> List[Dict[str, Any]]:
    """Lists all courses across all departments and programs (SQLite or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.list_all_courses_from_db()
    init_db()
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        rows = cur.execute("SELECT * FROM course_records ORDER BY course_code, section").fetchall()
        courses = []
        for r in rows:
            wf = json.loads(r["workflow_json"] or "{}")
            wf_status = wf.get("status") or r["workflow_status"] or "draft"
            is_editable = wf_status in ("draft", "returned")
            is_approved_flag = (wf_status == "approved") or (not is_editable and bool(wf.get("dean_approved")))
            acks = []
            try:
                if "student_acknowledgments_json" in r.keys() and r["student_acknowledgments_json"]:
                    acks = json.loads(r["student_acknowledgments_json"])
            except Exception:
                pass
            item = {
                "id": r["course_id"],
                "course_id": r["course_id"],
                "owner": r["owner"],
                "course_code": r["course_code"],
                "course_title": r["course_title"],
                "section": r["section"],
                "semester_ay": r["semester_ay"],
                "schedule": r["schedule"],
                "program": r["program_code"],
                "workflow_status": wf_status,
                "is_approved": (wf_status == "approved"),
                "is_locked": not is_editable,
                "dean_approved": is_approved_flag,
                "dean_approved_at": wf.get("dean_approved_at") or wf.get("approved_at"),
                "dean_approved_by": wf.get("dean_approved_by"),
                "resolved": (wf_status == "approved"),
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
                "blueprint": json.loads(r["blueprint_json"] or "{}"),
                "workflow": wf,
                "class_record_workflow": json.loads(r["class_record_workflow_json"] or "{}"),
                "student_acknowledgments": acks,
            }
            if wf_status == "approved":
                item["status"] = "Approved"
            courses.append(item)
        return courses
    finally:
        conn.close()


def delete_course_from_db(course_id: str) -> bool:
    """Deletes a course and all its cascaded relational rows (SQLite or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.delete_course_from_db(course_id)
    init_db()
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM course_records WHERE course_id = ?", (course_id,))
        deleted = cur.rowcount > 0
        conn.commit()
        return deleted
    finally:
        conn.close()


# ==============================================================================
# AUTOMATIC MIGRATION FROM JSON FILES TO SQLITE
# ==============================================================================

def migrate_all_from_json() -> None:
    """Migrates users, students, and courses from JSON into SQLite (skipped in Cloud Firestore mode)."""
    if _use_firebase():
        return
    init_db()

    # 1. Migrate Users
    if os.path.exists(USERS_JSON_PATH):
        try:
            with open(USERS_JSON_PATH, "r", encoding="utf-8") as f:
                u_data = json.load(f)
                if isinstance(u_data, dict):
                    save_users_dict_to_db(u_data)
        except Exception as e:
            logger.warning("Error migrating users.json to SQLite: %s", e)

    # 2. Migrate Students
    if os.path.exists(STUDENTS_JSON_PATH):
        try:
            with open(STUDENTS_JSON_PATH, "r", encoding="utf-8") as f:
                s_data = json.load(f)
                if isinstance(s_data, dict):
                    save_students_dict_to_db(s_data)
        except Exception as e:
            logger.warning("Error migrating students.json to SQLite: %s", e)

    # 3. Migrate Courses
    if os.path.exists(COURSES_BASE_DIR):
        try:
            for owner in os.listdir(COURSES_BASE_DIR):
                owner_dir = os.path.join(COURSES_BASE_DIR, owner)
                if not os.path.isdir(owner_dir):
                    continue
                for fn in os.listdir(owner_dir):
                    if fn.endswith(".json"):
                        fp = os.path.join(owner_dir, fn)
                        try:
                            with open(fp, "r", encoding="utf-8") as f:
                                doc = json.load(f)
                                if isinstance(doc, dict):
                                    if not doc.get("owner"):
                                        doc["owner"] = owner
                                    save_course_to_db(doc)
                        except Exception as e:
                            logger.warning("Error migrating course file %s: %s", fp, e)
        except Exception as e:
            logger.warning("Error scanning courses directory: %s", e)


# ==============================================================================
# COURSE EXIT SURVEY PERSISTENCE & CQI AGGREGATION
# ==============================================================================

def _norm_survey_sid(student_id: str) -> str:
    return re.sub(r"[\s]+", "", str(student_id or "").strip().lower())


def _sid_digits(student_id: str) -> str:
    return re.sub(r"\D", "", str(student_id or ""))


def save_survey_response_db(
    student_id: str,
    subject_id: str,
    course_code: str,
    clo_ratings: Dict[str, int],
    general_ratings: Dict[str, int],
    comments: str = "",
    cqi_anchors: Optional[Dict[str, int]] = None,
    challenging_topics: str = "",
) -> Dict[str, Any]:
    """Saves or updates a student's completed Course Exit Survey response in SQLite (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.save_survey_response_db(
            student_id=student_id,
            subject_id=subject_id,
            course_code=course_code,
            clo_ratings=clo_ratings,
            general_ratings=general_ratings,
            comments=comments,
            cqi_anchors=cqi_anchors,
            challenging_topics=challenging_topics,
        )
    init_db()
    sid_clean = str(student_id or "").strip()
    sub_clean = str(subject_id or "").strip()
    now_ts = time_utils.now_iso()

    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO survey_responses
                (student_id, subject_id, course_code, clo_ratings_json, general_ratings_json,
                 cqi_anchors_json, challenging_topics, comments, submitted_at, is_completed)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
            ON CONFLICT(student_id, subject_id) DO UPDATE SET
                course_code = excluded.course_code,
                clo_ratings_json = excluded.clo_ratings_json,
                general_ratings_json = excluded.general_ratings_json,
                cqi_anchors_json = excluded.cqi_anchors_json,
                challenging_topics = excluded.challenging_topics,
                comments = excluded.comments,
                submitted_at = excluded.submitted_at,
                is_completed = 1
            """,
            (
                sid_clean,
                sub_clean,
                str(course_code or "").strip(),
                json.dumps(clo_ratings or {}, ensure_ascii=False),
                json.dumps(general_ratings or {}, ensure_ascii=False),
                json.dumps(cqi_anchors or {}, ensure_ascii=False),
                str(challenging_topics or "").strip(),
                str(comments or "").strip(),
                now_ts,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "student_id": sid_clean,
        "subject_id": sub_clean,
        "course_code": str(course_code or "").strip(),
        "clo_ratings": clo_ratings or {},
        "general_ratings": general_ratings or {},
        "cqi_anchors": cqi_anchors or {},
        "challenging_topics": str(challenging_topics or "").strip(),
        "comments": str(comments or "").strip(),
        "submitted_at": now_ts,
        "is_completed": True,
    }


def _row_to_survey_dict(r: sqlite3.Row) -> Dict[str, Any]:
    return {
        "student_id": str(r["student_id"] or ""),
        "subject_id": r["subject_id"],
        "course_code": r["course_code"] or "",
        "clo_ratings": json.loads(r["clo_ratings_json"] or "{}"),
        "general_ratings": json.loads(r["general_ratings_json"] or "{}"),
        "cqi_anchors": json.loads(r["cqi_anchors_json"] or "{}") if "cqi_anchors_json" in r.keys() else {},
        "challenging_topics": (r["challenging_topics"] or "") if "challenging_topics" in r.keys() else "",
        "comments": r["comments"] or "",
        "submitted_at": r["submitted_at"],
        "is_completed": bool(r["is_completed"]),
    }


def get_student_survey_response_db(student_id: str, subject_id: str) -> Optional[Dict[str, Any]]:
    """Retrieves a student's survey response for a specific enrolled course (hyphen-tolerant)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.get_student_survey_response_db(student_id, subject_id)
    init_db()
    sid_norm = _norm_survey_sid(student_id)
    sid_dig = _sid_digits(student_id)
    sub_clean = str(subject_id or "").strip()
    if not sid_norm or not sub_clean:
        return None

    conn = get_db_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM survey_responses WHERE subject_id = ?",
            (sub_clean,),
        ).fetchall()
        for r in rows:
            r_sid = str(r["student_id"] or "")
            if _norm_survey_sid(r_sid) == sid_norm or (
                sid_dig and len(sid_dig) >= 4 and _sid_digits(r_sid) == sid_dig
            ):
                return _row_to_survey_dict(r)
        return None
    finally:
        conn.close()


def get_student_completed_surveys_map_db(student_id: str) -> Dict[str, Dict[str, Any]]:
    """Returns a mapping of subject_id -> completed survey response for a student."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.get_student_completed_surveys_map_db(student_id)
    init_db()
    sid_norm = _norm_survey_sid(student_id)
    sid_dig = _sid_digits(student_id)
    if not sid_norm:
        return {}

    conn = get_db_connection()
    try:
        rows = conn.execute("SELECT * FROM survey_responses WHERE is_completed = 1").fetchall()
        out: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            r_sid = str(r["student_id"] or "")
            if _norm_survey_sid(r_sid) == sid_norm or (
                sid_dig and len(sid_dig) >= 4 and _sid_digits(r_sid) == sid_dig
            ):
                out[r["subject_id"]] = _row_to_survey_dict(r)
        return out
    finally:
        conn.close()


def get_course_survey_aggregates_db(
    subject_id: str,
    clos: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Aggregates Course Exit Survey Likert ratings, CQI anchors & comments for faculty CQI / CLO analysis."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.get_course_survey_aggregates_db(subject_id, clos=clos)
    init_db()
    sub_clean = str(subject_id or "").strip()
    conn = get_db_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM survey_responses WHERE subject_id = ? AND is_completed = 1 ORDER BY submitted_at DESC",
            (sub_clean,),
        ).fetchall()
    finally:
        conn.close()

    total_resp = len(rows)
    clo_buckets: Dict[str, List[float]] = {}
    gen_buckets: Dict[str, List[float]] = {}
    anchor_buckets: Dict[str, List[float]] = {}
    challenging_list: List[str] = []
    comments_list: List[Dict[str, str]] = []

    for r in rows:
        try:
            c_map = json.loads(r["clo_ratings_json"] or "{}")
        except Exception:
            c_map = {}
        for cid, val in (c_map or {}).items():
            try:
                clo_buckets.setdefault(str(cid).upper(), []).append(float(val))
            except (TypeError, ValueError):
                pass

        try:
            g_map = json.loads(r["general_ratings_json"] or "{}")
        except Exception:
            g_map = {}
        for gk, val in (g_map or {}).items():
            try:
                gen_buckets.setdefault(str(gk), []).append(float(val))
            except (TypeError, ValueError):
                pass

        try:
            anc_raw = r["cqi_anchors_json"] if "cqi_anchors_json" in r.keys() else "{}"
            anc_map = json.loads(anc_raw or "{}")
        except Exception:
            anc_map = {}
        for ak, val in (anc_map or {}).items():
            try:
                anchor_buckets.setdefault(str(ak), []).append(float(val))
            except (TypeError, ValueError):
                pass

        chal = str(r["challenging_topics"] if "challenging_topics" in r.keys() else "" or "").strip()
        if chal:
            challenging_list.append(chal)

        cmt = str(r["comments"] or "").strip()
        if cmt:
            comments_list.append({
                "comment": cmt,
                "challenging_topics": chal,
                "submitted_at": r["submitted_at"],
            })
        elif chal:
            comments_list.append({
                "comment": f"[Challenging Topics/CLOs] {chal}",
                "challenging_topics": chal,
                "submitted_at": r["submitted_at"],
            })

    clo_desc_map = {
        str(c.get("co_id") or "").upper(): str(c.get("description") or "")
        for c in (clos or []) if c.get("co_id")
    }
    ordered_cids = list(clo_desc_map.keys()) + [k for k in sorted(clo_buckets.keys()) if k not in clo_desc_map]

    clo_summary = []
    for cid in ordered_cids:
        vals = clo_buckets.get(cid, [])
        avg_r = round(sum(vals) / len(vals), 2) if vals else None
        clo_summary.append({
            "co_id": cid,
            "description": clo_desc_map.get(cid, ""),
            "responses_count": len(vals),
            "avg_rating": avg_r,
            "pct_equivalent": round((avg_r / 5.0) * 100.0, 1) if avg_r is not None else None,
        })

    general_summary = {
        k: {
            "responses_count": len(v),
            "avg_rating": round(sum(v) / len(v), 2) if v else None,
        }
        for k, v in gen_buckets.items()
    }
    cqi_anchors_summary = {
        ak: {
            "responses_count": len(v),
            "avg_rating": round(sum(v) / len(v), 2) if v else None,
        }
        for ak, v in anchor_buckets.items()
    }

    all_vals = [x for vals in list(clo_buckets.values()) + list(gen_buckets.values()) for x in vals]
    overall_avg = round(sum(all_vals) / len(all_vals), 2) if all_vals else None

    return {
        "subject_id": sub_clean,
        "total_responses": total_resp,
        "overall_avg_rating": overall_avg,
        "clo_ratings_summary": clo_summary,
        "general_ratings_summary": general_summary,
        "cqi_anchors_summary": cqi_anchors_summary,
        "challenging_topics": challenging_list,
        "comments": comments_list,
    }


# ==============================================================================
# CQI PLANS WORKFLOW PERSISTENCE (Step 8 -> Program Head Approval & Revisit)
# ==============================================================================

def _row_to_cqi_plan_dict(r: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": r["id"],
        "course_id": r["course_id"],
        "course_code": r["course_code"],
        "course_title": r["course_title"] or "",
        "section": r["section"] or "",
        "program_code": r["program_code"] or "EE",
        "semester_ay": r["semester_ay"] or "",
        "faculty_username": r["faculty_username"],
        "faculty_name": r["faculty_name"] or r["faculty_username"],
        "targeted_clos": json.loads(r["targeted_clos_json"] or "[]"),
        "synthesis": json.loads(r["synthesis_json"] or "{}"),
        "key_strengths": r["key_strengths"] or "",
        "areas_for_improvement": r["areas_for_improvement"] or "",
        "gap_analysis": r["gap_analysis"] or "",
        "root_causes": r["root_causes"] or "",
        "action_plan": r["action_plan"] or "",
        "target_kpis": r["target_kpis"] or "",
        "indicators": json.loads(r["indicators_json"] or "[]"),
        "status": r["status"] or "draft",
        "submitted_at": r["submitted_at"],
        "reviewed_by": r["reviewed_by"],
        "reviewed_by_name": r["reviewed_by_name"],
        "reviewed_at": r["reviewed_at"],
        "program_head_remarks": r["program_head_remarks"] or "",
        "revisit_date": r["revisit_date"],
        "revisit_term": r["revisit_term"] or "",
        "revisit_status": r["revisit_status"] or "Upcoming",
        "updated_at": r["updated_at"],
    }


def save_cqi_plan_db(plan_data: Dict[str, Any]) -> Dict[str, Any]:
    """Upserts a course CQI Plan (draft, submitted, approved_scheduled, verified, returned)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.save_cqi_plan_db(plan_data)
    init_db()
    now_ts = time_utils.now_iso()
    cid = str(plan_data.get("course_id") or "").strip()
    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO cqi_plans (
                course_id, course_code, course_title, section, program_code, semester_ay,
                faculty_username, faculty_name, targeted_clos_json, synthesis_json,
                key_strengths, areas_for_improvement, gap_analysis, root_causes,
                action_plan, target_kpis, indicators_json, status,
                submitted_at, reviewed_by, reviewed_by_name, reviewed_at,
                program_head_remarks, revisit_date, revisit_term, revisit_status, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(course_id) DO UPDATE SET
                course_code = excluded.course_code,
                course_title = excluded.course_title,
                section = excluded.section,
                program_code = excluded.program_code,
                semester_ay = excluded.semester_ay,
                faculty_username = excluded.faculty_username,
                faculty_name = excluded.faculty_name,
                targeted_clos_json = excluded.targeted_clos_json,
                synthesis_json = excluded.synthesis_json,
                key_strengths = excluded.key_strengths,
                areas_for_improvement = excluded.areas_for_improvement,
                gap_analysis = excluded.gap_analysis,
                root_causes = excluded.root_causes,
                action_plan = excluded.action_plan,
                target_kpis = excluded.target_kpis,
                indicators_json = excluded.indicators_json,
                status = excluded.status,
                submitted_at = COALESCE(excluded.submitted_at, cqi_plans.submitted_at),
                reviewed_by = COALESCE(excluded.reviewed_by, cqi_plans.reviewed_by),
                reviewed_by_name = COALESCE(excluded.reviewed_by_name, cqi_plans.reviewed_by_name),
                reviewed_at = COALESCE(excluded.reviewed_at, cqi_plans.reviewed_at),
                program_head_remarks = COALESCE(excluded.program_head_remarks, cqi_plans.program_head_remarks),
                revisit_date = COALESCE(excluded.revisit_date, cqi_plans.revisit_date),
                revisit_term = COALESCE(excluded.revisit_term, cqi_plans.revisit_term),
                revisit_status = excluded.revisit_status,
                updated_at = excluded.updated_at
            """,
            (
                cid,
                str(plan_data.get("course_code") or "").strip(),
                str(plan_data.get("course_title") or "").strip(),
                str(plan_data.get("section") or "").strip(),
                str(plan_data.get("program_code") or "EE").strip(),
                str(plan_data.get("semester_ay") or "").strip(),
                str(plan_data.get("faculty_username") or "").strip(),
                str(plan_data.get("faculty_name") or "").strip(),
                json.dumps(plan_data.get("targeted_clos") or [], ensure_ascii=False),
                json.dumps(plan_data.get("synthesis") or {}, ensure_ascii=False),
                str(plan_data.get("key_strengths") or ""),
                str(plan_data.get("areas_for_improvement") or ""),
                str(plan_data.get("gap_analysis") or ""),
                str(plan_data.get("root_causes") or ""),
                str(plan_data.get("action_plan") or ""),
                str(plan_data.get("target_kpis") or ""),
                json.dumps(plan_data.get("indicators") or [], ensure_ascii=False),
                str(plan_data.get("status") or "draft"),
                plan_data.get("submitted_at"),
                plan_data.get("reviewed_by"),
                plan_data.get("reviewed_by_name"),
                plan_data.get("reviewed_at"),
                plan_data.get("program_head_remarks"),
                plan_data.get("revisit_date"),
                plan_data.get("revisit_term"),
                str(plan_data.get("revisit_status") or "Upcoming"),
                now_ts,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM cqi_plans WHERE course_id = ?", (cid,)).fetchone()
        return _row_to_cqi_plan_dict(row) if row else plan_data
    finally:
        conn.close()


def get_cqi_plan_db(course_id: str) -> Optional[Dict[str, Any]]:
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.get_cqi_plan_db(course_id)
    init_db()
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT * FROM cqi_plans WHERE course_id = ?", (str(course_id or "").strip(),)).fetchone()
        return _row_to_cqi_plan_dict(row) if row else None
    finally:
        conn.close()


def list_cqi_plans_db(include_drafts: bool = False) -> List[Dict[str, Any]]:
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.list_cqi_plans_db(include_drafts=include_drafts)
    init_db()
    conn = get_db_connection()
    try:
        if include_drafts:
            rows = conn.execute("SELECT * FROM cqi_plans ORDER BY updated_at DESC").fetchall()
        else:
            rows = conn.execute("SELECT * FROM cqi_plans WHERE status != 'draft' ORDER BY submitted_at DESC, updated_at DESC").fetchall()
        return [_row_to_cqi_plan_dict(r) for r in rows]
    finally:
        conn.close()


def update_cqi_plan_review_db(
    course_id: str,
    status: str,
    reviewed_by: str,
    reviewed_by_name: str,
    remarks: str = "",
    revisit_date: Optional[str] = None,
    revisit_status: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.update_cqi_plan_review_db(
            course_id=course_id,
            status=status,
            reviewed_by=reviewed_by,
            reviewed_by_name=reviewed_by_name,
            remarks=remarks,
            revisit_date=revisit_date,
            revisit_status=revisit_status,
        )
    init_db()
    now_ts = time_utils.now_iso()
    cid = str(course_id or "").strip()
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT * FROM cqi_plans WHERE course_id = ?", (cid,)).fetchone()
        if not row:
            return None
        new_revisit_date = revisit_date.strip() if revisit_date and revisit_date.strip() else row["revisit_date"]
        new_revisit_status = revisit_status.strip() if revisit_status and revisit_status.strip() else row["revisit_status"]
        conn.execute(
            """
            UPDATE cqi_plans
               SET status = ?, reviewed_by = ?, reviewed_by_name = ?, reviewed_at = ?,
                   program_head_remarks = ?, revisit_date = ?, revisit_status = ?, updated_at = ?
             WHERE course_id = ?
            """,
            (status, reviewed_by, reviewed_by_name, now_ts, remarks, new_revisit_date, new_revisit_status, now_ts, cid),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM cqi_plans WHERE course_id = ?", (cid,)).fetchone()
        return _row_to_cqi_plan_dict(updated) if updated else None
    finally:
        conn.close()


# ==============================================================================
# USER-SCOPED IN-APP NOTIFICATIONS PERSISTENCE
# ==============================================================================

def _row_to_user_notification_dict(r: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": r["id"],
        "recipient_username": r["recipient_username"],
        "event_type": r["event_type"] or "",
        "title": r["title"] or "",
        "message": r["message"] or "",
        "course_id": r["course_id"] or "",
        "course_code": r["course_code"] or "",
        "course_title": r["course_title"] or "",
        "target_tab": r["target_tab"] or "",
        "target_ribbon": r["target_ribbon"] or "",
        "actor_username": r["actor_username"] or "",
        "actor_name": r["actor_name"] or "",
        "dedupe_key": r["dedupe_key"] or "",
        "is_read": bool(r["is_read"]),
        "created_at": r["created_at"] or "",
        "read_at": r["read_at"],
    }


def save_user_notification_to_db(notif: Dict[str, Any]) -> Dict[str, Any]:
    """Persists a user-scoped notification (deduplicated by recipient + dedupe_key when provided)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.save_user_notification_to_db(notif)
    init_db()
    recipient = str(notif.get("recipient_username") or "").strip().lower()
    if not recipient:
        return notif
    dedupe_key = str(notif.get("dedupe_key") or "").strip()
    nid = str(notif.get("id") or "").strip()
    if not nid:
        import uuid
        nid = f"notif_{uuid.uuid4().hex[:16]}"
    created_at = str(notif.get("created_at") or "").strip() or time_utils.now_iso()
    is_read_int = 1 if notif.get("is_read") else 0
    read_at = notif.get("read_at")

    conn = get_db_connection()
    try:
        if dedupe_key:
            existing = conn.execute(
                "SELECT * FROM user_notifications WHERE recipient_username = ? AND dedupe_key = ? LIMIT 1",
                (recipient, dedupe_key),
            ).fetchone()
            if existing:
                return _row_to_user_notification_dict(existing)

        conn.execute(
            """
            INSERT INTO user_notifications (
                id, recipient_username, event_type, title, message,
                course_id, course_code, course_title, target_tab, target_ribbon,
                actor_username, actor_name, dedupe_key, is_read, created_at, read_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                title = excluded.title,
                message = excluded.message,
                is_read = excluded.is_read,
                read_at = excluded.read_at
            """,
            (
                nid,
                recipient,
                str(notif.get("event_type") or "").strip(),
                str(notif.get("title") or "").strip(),
                str(notif.get("message") or "").strip(),
                str(notif.get("course_id") or "").strip(),
                str(notif.get("course_code") or "").strip(),
                str(notif.get("course_title") or "").strip(),
                str(notif.get("target_tab") or "").strip(),
                str(notif.get("target_ribbon") or "").strip(),
                str(notif.get("actor_username") or "").strip(),
                str(notif.get("actor_name") or "").strip(),
                dedupe_key,
                is_read_int,
                created_at,
                read_at,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM user_notifications WHERE id = ?", (nid,)).fetchone()
        return _row_to_user_notification_dict(row) if row else dict(notif, id=nid, recipient_username=recipient, created_at=created_at)
    finally:
        conn.close()


def list_user_notifications_from_db(recipient_username: str, limit: int = 40) -> List[Dict[str, Any]]:
    """Lists persisted notifications scoped strictly to recipient_username, newest first."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.list_user_notifications_from_db(recipient_username, limit=limit)
    recipient = str(recipient_username or "").strip().lower()
    if not recipient:
        return []
    init_db()
    conn = get_db_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM user_notifications WHERE LOWER(recipient_username) = ? ORDER BY created_at DESC LIMIT ?",
            (recipient, max(1, int(limit or 40))),
        ).fetchall()
        return [_row_to_user_notification_dict(r) for r in rows]
    finally:
        conn.close()


def mark_user_notification_read_in_db(recipient_username: str, notif_id: str) -> bool:
    """Marks a single notification as read only if owned by recipient_username."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.mark_user_notification_read_in_db(recipient_username, notif_id)
    recipient = str(recipient_username or "").strip().lower()
    nid = str(notif_id or "").strip()
    if not recipient or not nid:
        return False
    init_db()
    now_ts = time_utils.now_iso()
    conn = get_db_connection()
    try:
        cur = conn.execute(
            "UPDATE user_notifications SET is_read = 1, read_at = COALESCE(read_at, ?) WHERE id = ? AND LOWER(recipient_username) = ?",
            (now_ts, nid, recipient),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def mark_all_user_notifications_read_in_db(recipient_username: str) -> int:
    """Marks all unread notifications for recipient_username as read."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.mark_all_user_notifications_read_in_db(recipient_username)
    recipient = str(recipient_username or "").strip().lower()
    if not recipient:
        return 0
    init_db()
    now_ts = time_utils.now_iso()
    conn = get_db_connection()
    try:
        cur = conn.execute(
            "UPDATE user_notifications SET is_read = 1, read_at = COALESCE(read_at, ?) WHERE LOWER(recipient_username) = ? AND is_read = 0",
            (now_ts, recipient),
        )
        conn.commit()
        return int(cur.rowcount or 0)
    finally:
        conn.close()


# ==============================================================================
# ARCHIVED CQI CYCLES & 1-YEAR REVISIT PERSISTENCE
# ==============================================================================

def _normalize_archive_program(prog: Any) -> str:
    p = str(prog or "").strip().upper()
    if p.startswith("BS") and len(p) > 2 and p not in ("BSGEO",):
        return p[2:]
    return p


def _normalize_archive_course_code(code: Any) -> str:
    return re.sub(r"\s+", " ", str(code or "").strip().upper())


def _row_to_archived_cqi_dict(r: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": r["id"],
        "archive_id": r["archive_id"],
        "course_id": r["course_id"],
        "course_code": r["course_code"] or "",
        "course_title": r["course_title"] or "",
        "program": r["program"] or "",
        "section": r["section"] or "",
        "academic_year": r["academic_year"] or "",
        "semester": r["semester"] or "",
        "faculty_username": r["faculty_username"] or "",
        "faculty_name": r["faculty_name"] or r["faculty_username"] or "",
        "clo_report_approved_at": r["clo_report_approved_at"],
        "clo_report_approved_by": r["clo_report_approved_by"],
        "cqi_plan_approved_at": r["cqi_plan_approved_at"],
        "cqi_plan_approved_by": r["cqi_plan_approved_by"],
        "archived_at": r["archived_at"] or "",
        "revisit_due_at": r["revisit_due_at"] or "",
        "revisit_due_date": r["revisit_due_date"] or "",
        "baseline_clo_metrics": json.loads(r["baseline_clo_metrics_json"] or "[]"),
        "recommended_actions": json.loads(r["recommended_actions_json"] or "[]"),
        "overall_revisit_status": r["overall_revisit_status"] or "Pending",
        "overall_effectiveness_summary": r["overall_effectiveness_summary"] or "",
        "revisit_reminder_sent_at": r["revisit_reminder_sent_at"],
        "revisit_evaluated_by": r["revisit_evaluated_by"],
        "revisit_evaluated_at": r["revisit_evaluated_at"],
        "updated_at": r["updated_at"] or "",
    }


def save_archived_cqi_cycle_db(archive_data: Dict[str, Any]) -> Dict[str, Any]:
    """Persists an archived completed CQI cycle (deterministic archive_id='arch_<course_id>')."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.save_archived_cqi_cycle_db(archive_data)
    init_db()
    cid = str(archive_data.get("course_id") or "").strip()
    aid = str(archive_data.get("archive_id") or (f"arch_{cid}" if cid else "")).strip()
    if not aid or not cid:
        raise ValueError("archive_id and course_id are required to save an archived CQI cycle.")

    now_ts = time_utils.now_iso()
    archived_at = str(archive_data.get("archived_at") or now_ts).strip()
    revisit_due_at = str(archive_data.get("revisit_due_at") or "").strip()
    revisit_due_date = str(archive_data.get("revisit_due_date") or (revisit_due_at[:10] if revisit_due_at else "")).strip()

    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO archived_cqi_cycles (
                archive_id, course_id, course_code, course_title, program, section,
                academic_year, semester, faculty_username, faculty_name,
                clo_report_approved_at, clo_report_approved_by,
                cqi_plan_approved_at, cqi_plan_approved_by,
                archived_at, revisit_due_at, revisit_due_date,
                baseline_clo_metrics_json, recommended_actions_json,
                overall_revisit_status, overall_effectiveness_summary,
                revisit_reminder_sent_at, revisit_evaluated_by, revisit_evaluated_at,
                updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(archive_id) DO UPDATE SET
                course_code = excluded.course_code,
                course_title = excluded.course_title,
                program = excluded.program,
                section = excluded.section,
                academic_year = excluded.academic_year,
                semester = excluded.semester,
                faculty_username = excluded.faculty_username,
                faculty_name = excluded.faculty_name,
                clo_report_approved_at = COALESCE(excluded.clo_report_approved_at, archived_cqi_cycles.clo_report_approved_at),
                clo_report_approved_by = COALESCE(excluded.clo_report_approved_by, archived_cqi_cycles.clo_report_approved_by),
                cqi_plan_approved_at = COALESCE(excluded.cqi_plan_approved_at, archived_cqi_cycles.cqi_plan_approved_at),
                cqi_plan_approved_by = COALESCE(excluded.cqi_plan_approved_by, archived_cqi_cycles.cqi_plan_approved_by),
                recommended_actions_json = excluded.recommended_actions_json,
                overall_revisit_status = excluded.overall_revisit_status,
                overall_effectiveness_summary = excluded.overall_effectiveness_summary,
                revisit_reminder_sent_at = COALESCE(excluded.revisit_reminder_sent_at, archived_cqi_cycles.revisit_reminder_sent_at),
                revisit_evaluated_by = COALESCE(excluded.revisit_evaluated_by, archived_cqi_cycles.revisit_evaluated_by),
                revisit_evaluated_at = COALESCE(excluded.revisit_evaluated_at, archived_cqi_cycles.revisit_evaluated_at),
                updated_at = excluded.updated_at
            """,
            (
                aid,
                cid,
                str(archive_data.get("course_code") or "").strip(),
                str(archive_data.get("course_title") or "").strip(),
                str(archive_data.get("program") or "").strip(),
                str(archive_data.get("section") or "").strip(),
                str(archive_data.get("academic_year") or "").strip(),
                str(archive_data.get("semester") or "").strip(),
                str(archive_data.get("faculty_username") or "").strip(),
                str(archive_data.get("faculty_name") or "").strip(),
                archive_data.get("clo_report_approved_at"),
                archive_data.get("clo_report_approved_by"),
                archive_data.get("cqi_plan_approved_at"),
                archive_data.get("cqi_plan_approved_by"),
                archived_at,
                revisit_due_at,
                revisit_due_date,
                json.dumps(archive_data.get("baseline_clo_metrics") or [], ensure_ascii=False),
                json.dumps(archive_data.get("recommended_actions") or [], ensure_ascii=False),
                str(archive_data.get("overall_revisit_status") or "Pending"),
                str(archive_data.get("overall_effectiveness_summary") or ""),
                archive_data.get("revisit_reminder_sent_at"),
                archive_data.get("revisit_evaluated_by"),
                archive_data.get("revisit_evaluated_at"),
                now_ts,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM archived_cqi_cycles WHERE archive_id = ?", (aid,)).fetchone()
        return _row_to_archived_cqi_dict(row) if row else dict(archive_data, archive_id=aid)
    finally:
        conn.close()


def get_archived_cqi_cycle_db(archive_id: str) -> Optional[Dict[str, Any]]:
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.get_archived_cqi_cycle_db(archive_id)
    aid = str(archive_id or "").strip()
    if not aid:
        return None
    init_db()
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT * FROM archived_cqi_cycles WHERE archive_id = ?", (aid,)).fetchone()
        return _row_to_archived_cqi_dict(row) if row else None
    finally:
        conn.close()


def get_archived_cqi_cycle_by_course_db(course_id: str) -> Optional[Dict[str, Any]]:
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.get_archived_cqi_cycle_by_course_db(course_id)
    cid = str(course_id or "").strip()
    if not cid:
        return None
    init_db()
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT * FROM archived_cqi_cycles WHERE course_id = ?", (cid,)).fetchone()
        return _row_to_archived_cqi_dict(row) if row else None
    finally:
        conn.close()


def list_archived_cqi_cycles_db(
    program: Optional[str] = None,
    course_code: Optional[str] = None,
) -> List[Dict[str, Any]]:
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.list_archived_cqi_cycles_db(program=program, course_code=course_code)
    init_db()
    conn = get_db_connection()
    try:
        rows = conn.execute("SELECT * FROM archived_cqi_cycles ORDER BY archived_at DESC, id DESC").fetchall()
        items = [_row_to_archived_cqi_dict(r) for r in rows]
    finally:
        conn.close()

    prog_flt = _normalize_archive_program(program) if program and str(program).strip().upper() != "ALL" else ""
    code_flt = _normalize_archive_course_code(course_code) if course_code and str(course_code).strip() else ""
    if prog_flt:
        items = [it for it in items if _normalize_archive_program(it.get("program")) == prog_flt]
    if code_flt:
        items = [it for it in items if _normalize_archive_course_code(it.get("course_code")) == code_flt]
    return items


def update_archived_cqi_revisit_db(
    archive_id: str,
    updates: Optional[Dict[str, Any]] = None,
    **kwargs: Any,
) -> Optional[Dict[str, Any]]:
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.update_archived_cqi_revisit_db(archive_id, updates=updates, **kwargs)
    aid = str(archive_id or "").strip()
    if not aid:
        return None
    merged_updates: Dict[str, Any] = {}
    if isinstance(updates, dict):
        merged_updates.update(updates)
    merged_updates.update(kwargs)

    init_db()
    now_ts = time_utils.now_iso()
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT * FROM archived_cqi_cycles WHERE archive_id = ?", (aid,)).fetchone()
        if not row:
            return None
        current = _row_to_archived_cqi_dict(row)
        rec_actions = merged_updates.get("recommended_actions", current["recommended_actions"])
        overall_status = merged_updates.get("overall_revisit_status", current["overall_revisit_status"])
        overall_summary = merged_updates.get("overall_effectiveness_summary", current["overall_effectiveness_summary"])
        reminder_sent_at = merged_updates.get("revisit_reminder_sent_at", current["revisit_reminder_sent_at"])
        evaluated_by = merged_updates.get("revisit_evaluated_by", current["revisit_evaluated_by"])
        evaluated_at = merged_updates.get("revisit_evaluated_at", current["revisit_evaluated_at"])

        conn.execute(
            """
            UPDATE archived_cqi_cycles
               SET recommended_actions_json = ?,
                   overall_revisit_status = ?,
                   overall_effectiveness_summary = ?,
                   revisit_reminder_sent_at = ?,
                   revisit_evaluated_by = ?,
                   revisit_evaluated_at = ?,
                   updated_at = ?
             WHERE archive_id = ?
            """,
            (
                json.dumps(rec_actions if isinstance(rec_actions, list) else [], ensure_ascii=False),
                str(overall_status or "Pending"),
                str(overall_summary or ""),
                reminder_sent_at,
                evaluated_by,
                evaluated_at,
                now_ts,
                aid,
            ),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM archived_cqi_cycles WHERE archive_id = ?", (aid,)).fetchone()
        return _row_to_archived_cqi_dict(updated) if updated else None
    finally:
        conn.close()


# ==============================================================================
# QR CLASS ATTENDANCE SESSIONS PERSISTENCE
# ==============================================================================

def _row_to_attendance_session_dict(r: sqlite3.Row) -> Dict[str, Any]:
    try:
        records = json.loads(r["records_json"] or "{}")
        if not isinstance(records, dict):
            records = {}
    except Exception:
        records = {}
    try:
        device_locks = json.loads(r["device_locks_json"] or "{}")
        if not isinstance(device_locks, dict):
            device_locks = {}
    except Exception:
        device_locks = {}

    return {
        "session_id": r["session_id"],
        "course_id": r["course_id"] or "",
        "course_code": r["course_code"] or "",
        "course_title": r["course_title"] or "",
        "section": r["section"] or "",
        "instructor_name": r["instructor_name"] or "",
        "owner_username": r["owner_username"] or "",
        "session_date": r["session_date"] or "",
        "session_type": r["session_type"] or "regular",
        "session_label": r["session_label"] or "",
        "no_class_reason": r["no_class_reason"] or "",
        "session_token": r["session_token"] or "",
        "started_at": r["started_at"] or "",
        "ended_at": r["ended_at"] or "",
        "status": r["status"] or "active",
        "present_cutoff_min": int(r["present_cutoff_min"] if r["present_cutoff_min"] is not None else 15),
        "tardy_cutoff_min": int(r["tardy_cutoff_min"] if r["tardy_cutoff_min"] is not None else 30),
        "records": records,
        "device_locks": device_locks,
        "created_at": r["created_at"] or "",
        "updated_at": r["updated_at"] or "",
    }


def save_attendance_session_db(session_data: Dict[str, Any]) -> Dict[str, Any]:
    """Inserts or updates an attendance session in SQLite (or Firestore when USE_FIREBASE=true)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.save_attendance_session_db(session_data)

    data = dict(session_data or {})
    cid = str(data.get("course_id") or "").strip()
    if not cid:
        raise ValueError("course_id is required to save an attendance session.")

    sid = str(data.get("session_id") or f"att_{secrets.token_hex(6)}").strip()
    tok = str(data.get("session_token") or secrets.token_urlsafe(24)).strip()
    now_ts = time_utils.now_iso()
    sdate = str(data.get("session_date") or time_utils.now_manila().strftime("%Y-%m-%d")).strip()
    stype = str(data.get("session_type") or "regular").strip()
    status_val = str(data.get("status") or ("no_class" if stype == "no_class" else "active")).strip()

    try:
        present_cutoff = int(data.get("present_cutoff_min", 15))
    except (TypeError, ValueError):
        present_cutoff = 15
    try:
        tardy_cutoff = int(data.get("tardy_cutoff_min", 30))
    except (TypeError, ValueError):
        tardy_cutoff = 30

    records = data.get("records") if isinstance(data.get("records"), dict) else {}
    device_locks = data.get("device_locks") if isinstance(data.get("device_locks"), dict) else {}
    created_at = str(data.get("created_at") or now_ts).strip()

    init_db()
    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO attendance_sessions (
                session_id, course_id, course_code, course_title, section,
                instructor_name, owner_username, session_date, session_type,
                session_label, no_class_reason, session_token, started_at,
                ended_at, status, present_cutoff_min, tardy_cutoff_min,
                records_json, device_locks_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                course_id = excluded.course_id,
                course_code = excluded.course_code,
                course_title = excluded.course_title,
                section = excluded.section,
                instructor_name = excluded.instructor_name,
                owner_username = excluded.owner_username,
                session_date = excluded.session_date,
                session_type = excluded.session_type,
                session_label = excluded.session_label,
                no_class_reason = excluded.no_class_reason,
                session_token = excluded.session_token,
                started_at = excluded.started_at,
                ended_at = excluded.ended_at,
                status = excluded.status,
                present_cutoff_min = excluded.present_cutoff_min,
                tardy_cutoff_min = excluded.tardy_cutoff_min,
                records_json = excluded.records_json,
                device_locks_json = excluded.device_locks_json,
                updated_at = excluded.updated_at
            """,
            (
                sid,
                cid,
                str(data.get("course_code") or "").strip(),
                str(data.get("course_title") or "").strip(),
                str(data.get("section") or "").strip(),
                str(data.get("instructor_name") or "").strip(),
                str(data.get("owner_username") or "").strip(),
                sdate,
                stype,
                str(data.get("session_label") or "").strip(),
                str(data.get("no_class_reason") or "").strip(),
                tok,
                str(data.get("started_at") or "").strip(),
                str(data.get("ended_at") or "").strip(),
                status_val,
                present_cutoff,
                tardy_cutoff,
                json.dumps(records, ensure_ascii=False),
                json.dumps(device_locks, ensure_ascii=False),
                created_at,
                now_ts,
            ),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM attendance_sessions WHERE session_id = ?", (sid,)
        ).fetchone()
        return _row_to_attendance_session_dict(row) if row else dict(data, session_id=sid, session_token=tok)
    finally:
        conn.close()


def get_attendance_session_db(session_id: str) -> Optional[Dict[str, Any]]:
    """Loads a single attendance session by session_id from SQLite (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.get_attendance_session_db(session_id)
    sid = str(session_id or "").strip()
    if not sid:
        return None
    init_db()
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT * FROM attendance_sessions WHERE session_id = ?", (sid,)
        ).fetchone()
        return _row_to_attendance_session_dict(row) if row else None
    finally:
        conn.close()


def get_attendance_session_by_token_db(session_token: str) -> Optional[Dict[str, Any]]:
    """Loads a single attendance session by its session_token from SQLite (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.get_attendance_session_by_token_db(session_token)
    tok = str(session_token or "").strip()
    if not tok:
        return None
    init_db()
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT * FROM attendance_sessions WHERE session_token = ?", (tok,)
        ).fetchone()
        return _row_to_attendance_session_dict(row) if row else None
    finally:
        conn.close()


def list_attendance_sessions_db(course_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Lists attendance sessions (optionally filtered by course_id), newest first."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.list_attendance_sessions_db(course_id=course_id)
    init_db()
    conn = get_db_connection()
    try:
        cid = str(course_id or "").strip() if course_id is not None else ""
        if cid:
            rows = conn.execute(
                "SELECT * FROM attendance_sessions WHERE course_id = ? ORDER BY session_date DESC, started_at DESC, created_at DESC",
                (cid,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM attendance_sessions ORDER BY session_date DESC, started_at DESC, created_at DESC"
            ).fetchall()
        return [_row_to_attendance_session_dict(r) for r in rows]
    finally:
        conn.close()


def delete_attendance_session_db(session_id: str) -> bool:
    """Deletes an attendance session by session_id from SQLite (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.delete_attendance_session_db(session_id)
    sid = str(session_id or "").strip()
    if not sid:
        return False
    init_db()
    conn = get_db_connection()
    try:
        cur = conn.execute("DELETE FROM attendance_sessions WHERE session_id = ?", (sid,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


# ==============================================================================
# ASSESSMENT UPLOADS METADATA & BLOB FALLBACK PERSISTENCE
# ==============================================================================

def _parse_json_str_list(raw_val: Any) -> List[str]:
    if isinstance(raw_val, list):
        return [str(x).strip() for x in raw_val if str(x).strip()]
    if isinstance(raw_val, str) and raw_val.strip():
        try:
            parsed = json.loads(raw_val)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            pass
    return []


def _normalize_assessment_upload_record(data: Dict[str, Any]) -> Dict[str, Any]:
    now_ts = time_utils.now_iso()
    uid = str(data.get("upload_id") or f"up_{secrets.token_hex(8)}").strip()
    cid = str(data.get("course_id") or "").strip()
    if not cid:
        raise ValueError("course_id is required to save an assessment upload.")
    akey = str(data.get("assessment_key") or "").strip()
    cat_id = str(data.get("category_id") or "").strip()
    item_id = str(data.get("item_id") or "").strip()
    if not akey:
        akey = f"{cat_id}::{item_id}" if (cat_id or item_id) else uid

    aligned_clos = _parse_json_str_list(
        data.get("aligned_clos") if data.get("aligned_clos") is not None else data.get("aligned_clos_json")
    )
    aligned_cdio = _parse_json_str_list(
        data.get("aligned_cdio") if data.get("aligned_cdio") is not None else data.get("aligned_cdio_json")
    )
    aligned_iga = _parse_json_str_list(
        data.get("aligned_iga") if data.get("aligned_iga") is not None else data.get("aligned_iga_json")
    )

    try:
        file_size = int(data.get("file_size") or 0)
    except (TypeError, ValueError):
        file_size = 0

    uploaded_at = str(data.get("uploaded_at") or now_ts).strip()
    uploaded_at_display = str(data.get("uploaded_at_display") or "").strip()
    if not uploaded_at_display:
        uploaded_at_display = time_utils.format_pst(uploaded_at)

    return {
        "upload_id": uid,
        "course_id": cid,
        "assessment_key": akey,
        "category_id": cat_id,
        "item_id": item_id,
        "assessment_code": str(data.get("assessment_code") or "").strip(),
        "assessment_type": str(data.get("assessment_type") or "").strip(),
        "term": str(data.get("term") or "").strip(),
        "title": str(data.get("title") or "").strip(),
        "filename": str(data.get("filename") or "upload.bin").strip() or "upload.bin",
        "content_type": str(data.get("content_type") or "application/octet-stream").strip(),
        "file_size": file_size,
        "storage_backend": str(data.get("storage_backend") or "local_disk").strip(),
        "storage_path": str(data.get("storage_path") or "").strip(),
        "aligned_clos": aligned_clos,
        "aligned_cdio": aligned_cdio,
        "aligned_iga": aligned_iga,
        "extracted_context": str(data.get("extracted_context") or ""),
        "context_status": str(data.get("context_status") or "pending").strip(),
        "uploaded_by": str(data.get("uploaded_by") or "").strip(),
        "uploaded_by_name": str(data.get("uploaded_by_name") or "").strip(),
        "uploaded_at": uploaded_at,
        "uploaded_at_display": uploaded_at_display,
    }


def _row_to_assessment_upload_dict(r: sqlite3.Row) -> Dict[str, Any]:
    return {
        "upload_id": r["upload_id"],
        "course_id": r["course_id"] or "",
        "assessment_key": r["assessment_key"] or "",
        "category_id": r["category_id"] or "",
        "item_id": r["item_id"] or "",
        "assessment_code": r["assessment_code"] or "",
        "assessment_type": r["assessment_type"] or "",
        "term": r["term"] or "",
        "title": r["title"] or "",
        "filename": r["filename"] or "",
        "content_type": r["content_type"] or "application/octet-stream",
        "file_size": int(r["file_size"] or 0),
        "storage_backend": r["storage_backend"] or "",
        "storage_path": r["storage_path"] or "",
        "aligned_clos": _parse_json_str_list(r["aligned_clos_json"]),
        "aligned_cdio": _parse_json_str_list(r["aligned_cdio_json"]),
        "aligned_iga": _parse_json_str_list(r["aligned_iga_json"]),
        "extracted_context": r["extracted_context"] or "",
        "context_status": r["context_status"] or "pending",
        "uploaded_by": r["uploaded_by"] or "",
        "uploaded_by_name": r["uploaded_by_name"] or "",
        "uploaded_at": r["uploaded_at"] or "",
        "uploaded_at_display": r["uploaded_at_display"] or "",
    }


def save_assessment_upload_db(record: Dict[str, Any]) -> Dict[str, Any]:
    """Inserts or updates an assessment upload metadata record in SQLite (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.save_assessment_upload_db(record)

    norm = _normalize_assessment_upload_record(dict(record or {}))
    init_db()
    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO assessment_uploads (
                upload_id, course_id, assessment_key, category_id, item_id,
                assessment_code, assessment_type, term, title, filename,
                content_type, file_size, storage_backend, storage_path,
                aligned_clos_json, aligned_cdio_json, aligned_iga_json,
                extracted_context, context_status, uploaded_by,
                uploaded_by_name, uploaded_at, uploaded_at_display
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(upload_id) DO UPDATE SET
                course_id = excluded.course_id,
                assessment_key = excluded.assessment_key,
                category_id = excluded.category_id,
                item_id = excluded.item_id,
                assessment_code = excluded.assessment_code,
                assessment_type = excluded.assessment_type,
                term = excluded.term,
                title = excluded.title,
                filename = excluded.filename,
                content_type = excluded.content_type,
                file_size = excluded.file_size,
                storage_backend = excluded.storage_backend,
                storage_path = excluded.storage_path,
                aligned_clos_json = excluded.aligned_clos_json,
                aligned_cdio_json = excluded.aligned_cdio_json,
                aligned_iga_json = excluded.aligned_iga_json,
                extracted_context = excluded.extracted_context,
                context_status = excluded.context_status,
                uploaded_by = excluded.uploaded_by,
                uploaded_by_name = excluded.uploaded_by_name,
                uploaded_at = excluded.uploaded_at,
                uploaded_at_display = excluded.uploaded_at_display
            """,
            (
                norm["upload_id"],
                norm["course_id"],
                norm["assessment_key"],
                norm["category_id"],
                norm["item_id"],
                norm["assessment_code"],
                norm["assessment_type"],
                norm["term"],
                norm["title"],
                norm["filename"],
                norm["content_type"],
                norm["file_size"],
                norm["storage_backend"],
                norm["storage_path"],
                json.dumps(norm["aligned_clos"], ensure_ascii=False),
                json.dumps(norm["aligned_cdio"], ensure_ascii=False),
                json.dumps(norm["aligned_iga"], ensure_ascii=False),
                norm["extracted_context"],
                norm["context_status"],
                norm["uploaded_by"],
                norm["uploaded_by_name"],
                norm["uploaded_at"],
                norm["uploaded_at_display"],
            ),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM assessment_uploads WHERE upload_id = ?", (norm["upload_id"],)
        ).fetchone()
        return _row_to_assessment_upload_dict(row) if row else norm
    finally:
        conn.close()


def list_assessment_uploads_db(course_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Lists assessment upload metadata records (optionally filtered by course_id), newest first."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.list_assessment_uploads_db(course_id=course_id)

    init_db()
    conn = get_db_connection()
    try:
        cid = str(course_id or "").strip() if course_id is not None else ""
        if cid:
            rows = conn.execute(
                "SELECT * FROM assessment_uploads WHERE course_id = ? ORDER BY uploaded_at DESC, upload_id DESC",
                (cid,),
            ).fetchall()
        elif course_id is not None:
            return []
        else:
            rows = conn.execute(
                "SELECT * FROM assessment_uploads ORDER BY uploaded_at DESC, upload_id DESC"
            ).fetchall()
        return [_row_to_assessment_upload_dict(r) for r in rows]
    finally:
        conn.close()


def get_assessment_upload_db(upload_id: str) -> Optional[Dict[str, Any]]:
    """Loads a single assessment upload metadata record by upload_id."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.get_assessment_upload_db(upload_id)

    uid = str(upload_id or "").strip()
    if not uid:
        return None
    init_db()
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT * FROM assessment_uploads WHERE upload_id = ?", (uid,)
        ).fetchone()
        return _row_to_assessment_upload_dict(row) if row else None
    finally:
        conn.close()


def delete_assessment_upload_db(upload_id: str) -> bool:
    """Deletes an assessment upload metadata record by upload_id."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.delete_assessment_upload_db(upload_id)

    uid = str(upload_id or "").strip()
    if not uid:
        return False
    init_db()
    conn = get_db_connection()
    try:
        cur = conn.execute("DELETE FROM assessment_uploads WHERE upload_id = ?", (uid,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def save_assessment_upload_blob_db(upload_id: str, raw_bytes: bytes) -> Dict[str, Any]:
    """Saves raw upload bytes into fallback blob storage (SQLite table or Firestore chunked docs)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.save_assessment_upload_blob_db(upload_id, raw_bytes)

    uid = str(upload_id or "").strip()
    if not uid:
        raise ValueError("upload_id is required to save an assessment upload blob.")
    payload = bytes(raw_bytes or b"")
    now_ts = time_utils.now_iso()
    init_db()
    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO assessment_upload_blobs (upload_id, raw_blob, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(upload_id) DO UPDATE SET
                raw_blob = excluded.raw_blob,
                updated_at = excluded.updated_at
            """,
            (uid, sqlite3.Binary(payload), now_ts),
        )
        conn.commit()
        return {"upload_id": uid, "byte_size": len(payload), "chunk_count": 1}
    finally:
        conn.close()


def load_assessment_upload_blob_db(upload_id: str) -> Optional[bytes]:
    """Loads raw upload bytes from fallback blob storage (SQLite table or Firestore chunked docs)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.load_assessment_upload_blob_db(upload_id)

    uid = str(upload_id or "").strip()
    if not uid:
        return None
    init_db()
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT raw_blob FROM assessment_upload_blobs WHERE upload_id = ?", (uid,)
        ).fetchone()
        if not row:
            return None
        return bytes(row["raw_blob"])
    finally:
        conn.close()


def delete_assessment_upload_blob_db(upload_id: str) -> bool:
    """Deletes raw upload bytes from fallback blob storage."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.delete_assessment_upload_blob_db(upload_id)

    uid = str(upload_id or "").strip()
    if not uid:
        return False
    init_db()
    conn = get_db_connection()
    try:
        cur = conn.execute("DELETE FROM assessment_upload_blobs WHERE upload_id = ?", (uid,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


# ==============================================================================
# ACADEMIC POLICIES PERSISTENCE (SQLite + Firestore)
# ==============================================================================

def load_academic_policy_db(policy_key: str) -> Optional[Dict[str, Any]]:
    """
    Loads an academic policy override by policy_key in strictly READ-ONLY mode.
    Returns None if not found. Never writes to the database during reads.
    """
    key = str(policy_key or "").strip()
    if not key:
        return None
    if _use_firebase():
        import firebase_persistence
        db = firebase_persistence._get_db()
        doc_id = firebase_persistence._safe_doc_id(key)
        snap = db.collection("academic_policies").document(doc_id).get()
        if not snap.exists:
            return None
        data = snap.to_dict() or {}
        raw_json = data.get("policy_json")
        if isinstance(data.get("policy_data"), dict):
            result = dict(data["policy_data"])
        elif isinstance(raw_json, str) and raw_json.strip():
            try:
                parsed = json.loads(raw_json)
                result = dict(parsed) if isinstance(parsed, dict) else {}
            except Exception:
                result = {}
        else:
            result = {k: v for k, v in data.items() if k not in ("policy_key", "policy_json")}
        if data.get("updated_at") is not None:
            result["updated_at"] = data.get("updated_at")
        if data.get("updated_by") is not None:
            result["updated_by"] = data.get("updated_by")
        return result

    if not os.path.exists(DB_PATH):
        return None
    conn = None
    try:
        conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=15.0)
        conn.row_factory = sqlite3.Row
    except Exception:
        try:
            conn = sqlite3.connect(DB_PATH, timeout=15.0)
            conn.row_factory = sqlite3.Row
        except Exception:
            return None
    try:
        tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='academic_policies'"
        ).fetchone()
        if not tbl:
            return None
        row = conn.execute(
            "SELECT policy_key, policy_json, updated_at, updated_by FROM academic_policies WHERE policy_key = ?",
            (key,),
        ).fetchone()
        if not row:
            return None
        try:
            parsed = json.loads(row["policy_json"] or "{}")
            result = dict(parsed) if isinstance(parsed, dict) else {}
        except Exception:
            result = {}
        if row["updated_at"] is not None:
            result["updated_at"] = row["updated_at"]
        if row["updated_by"] is not None:
            result["updated_by"] = row["updated_by"]
        return result
    finally:
        if conn is not None:
            conn.close()


def save_academic_policy_db(
    policy_key: str,
    policy_data: Dict[str, Any],
    updated_by: str = "",
) -> Dict[str, Any]:
    """
    Persists an academic policy configuration into SQLite (`academic_policies` table)
    or Cloud Firestore (`academic_policies` collection, doc ID `policy_key`).
    """
    key = str(policy_key or "").strip()
    if not key:
        raise ValueError("policy_key is required to save an academic policy.")
    actor = str(updated_by or "").strip() or "system"
    now_ts = time_utils.now_iso()
    payload = dict(policy_data or {})
    payload["updated_at"] = now_ts
    payload["updated_by"] = actor
    policy_json = json.dumps(payload, ensure_ascii=False)

    if _use_firebase():
        import firebase_persistence
        db = firebase_persistence._get_db()
        doc_id = firebase_persistence._safe_doc_id(key)
        db.collection("academic_policies").document(doc_id).set({
            "policy_key": key,
            "policy_data": payload,
            "policy_json": policy_json,
            "updated_at": now_ts,
            "updated_by": actor,
        })
        return payload

    init_db()
    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO academic_policies (policy_key, policy_json, updated_at, updated_by)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(policy_key) DO UPDATE SET
                policy_json = excluded.policy_json,
                updated_at = excluded.updated_at,
                updated_by = excluded.updated_by
            """,
            (key, policy_json, now_ts, actor),
        )
        conn.commit()
        return payload
    finally:
        conn.close()


# ==============================================================================
# STUDENT MANUAL GRADES OVERLAY PERSISTENCE (SQLite + Firestore)
# Isolated from Consolidated Class Records (`student_course_grades` / `course_records`).
# ==============================================================================

_MANUAL_GRADE_KNOWN_KEYS = frozenset({
    "entry_id",
    "student_id",
    "course_code",
    "course_title",
    "units",
    "academic_year",
    "semester",
    "transmuted_grade",
    "afg",
    "afg_rounded",
    "source_mode",
    "program_code",
    "prescribed_year_level",
    "prescribed_semester",
    "source_institution",
    "instructor_name",
    "remarks",
    "notes",
    "verification_status",
    "encoded_by_username",
    "encoded_by_name",
    "encoded_by_role",
    "encoded_at_pst",
    "updated_by_username",
    "updated_by_name",
    "updated_by_role",
    "updated_at_pst",
    "extra",
    "extra_json",
})


def _parse_manual_grade_extra(raw_val: Any) -> Dict[str, Any]:
    if isinstance(raw_val, dict):
        return dict(raw_val)
    if isinstance(raw_val, str) and raw_val.strip():
        try:
            parsed = json.loads(raw_val)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return {}


def _normalize_student_manual_grade_entry(entry: Dict[str, Any]) -> Dict[str, Any]:
    data = dict(entry or {})
    entry_id = str(data.get("entry_id") or f"mg_{secrets.token_hex(8)}").strip()
    student_id = str(data.get("student_id") or "").strip()
    if not student_id:
        raise ValueError("student_id is required to save a manual grade entry.")

    raw_units = data.get("units")
    if isinstance(raw_units, bool) or raw_units in (None, ""):
        units = 0.0
    else:
        try:
            units = float(raw_units)
        except (TypeError, ValueError):
            units = 0.0

    raw_afg = data.get("afg")
    afg: Optional[float] = None
    if not isinstance(raw_afg, bool) and raw_afg not in (None, ""):
        try:
            afg = float(raw_afg)
        except (TypeError, ValueError):
            afg = None

    raw_afg_rounded = data.get("afg_rounded")
    afg_rounded: Optional[int] = None
    if not isinstance(raw_afg_rounded, bool) and raw_afg_rounded not in (None, ""):
        try:
            afg_rounded = int(round(float(raw_afg_rounded)))
        except (TypeError, ValueError):
            afg_rounded = None

    extra: Dict[str, Any] = {}
    if data.get("extra_json") is not None:
        extra.update(_parse_manual_grade_extra(data.get("extra_json")))
    if data.get("extra") is not None:
        extra.update(_parse_manual_grade_extra(data.get("extra")))
    for k, v in data.items():
        if k not in _MANUAL_GRADE_KNOWN_KEYS:
            extra[k] = v

    encoded_at_pst = str(data.get("encoded_at_pst") or "").strip() or time_utils.now_iso()
    source_mode = str(data.get("source_mode") or "curriculum").strip() or "curriculum"
    verification_status = str(data.get("verification_status") or "Faculty Encoded").strip() or "Faculty Encoded"

    return {
        "entry_id": entry_id,
        "student_id": student_id,
        "course_code": str(data.get("course_code") or "").strip(),
        "course_title": str(data.get("course_title") or "").strip(),
        "units": units,
        "academic_year": str(data.get("academic_year") or "").strip(),
        "semester": str(data.get("semester") or "").strip(),
        "transmuted_grade": str(data.get("transmuted_grade") or "").strip(),
        "afg": afg,
        "afg_rounded": afg_rounded,
        "source_mode": source_mode,
        "program_code": str(data.get("program_code") or "").strip(),
        "prescribed_year_level": str(data.get("prescribed_year_level") or "").strip(),
        "prescribed_semester": str(data.get("prescribed_semester") or "").strip(),
        "source_institution": str(data.get("source_institution") or "").strip(),
        "instructor_name": str(data.get("instructor_name") or "").strip(),
        "remarks": str(data.get("remarks") or "").strip(),
        "notes": str(data.get("notes") or "").strip(),
        "verification_status": verification_status,
        "encoded_by_username": str(data.get("encoded_by_username") or "").strip(),
        "encoded_by_name": str(data.get("encoded_by_name") or "").strip(),
        "encoded_by_role": str(data.get("encoded_by_role") or "").strip(),
        "encoded_at_pst": encoded_at_pst,
        "updated_by_username": str(data.get("updated_by_username") or "").strip(),
        "updated_by_name": str(data.get("updated_by_name") or "").strip(),
        "updated_by_role": str(data.get("updated_by_role") or "").strip(),
        "updated_at_pst": str(data.get("updated_at_pst") or "").strip(),
        "extra": extra,
    }


def _row_to_student_manual_grade_dict(r: sqlite3.Row) -> Dict[str, Any]:
    raw_units = r["units"]
    try:
        units = float(raw_units) if raw_units not in (None, "") else 0.0
    except (TypeError, ValueError):
        units = 0.0

    raw_afg = r["afg"]
    afg: Optional[float] = None
    if raw_afg not in (None, ""):
        try:
            afg = float(raw_afg)
        except (TypeError, ValueError):
            afg = None

    raw_afg_rounded = r["afg_rounded"]
    afg_rounded: Optional[int] = None
    if raw_afg_rounded not in (None, ""):
        try:
            afg_rounded = int(round(float(raw_afg_rounded)))
        except (TypeError, ValueError):
            afg_rounded = None

    extra = _parse_manual_grade_extra(r["extra_json"])

    return {
        "entry_id": str(r["entry_id"] or "").strip(),
        "student_id": str(r["student_id"] or "").strip(),
        "course_code": r["course_code"] or "",
        "course_title": r["course_title"] or "",
        "units": units,
        "academic_year": r["academic_year"] or "",
        "semester": r["semester"] or "",
        "transmuted_grade": r["transmuted_grade"] or "",
        "afg": afg,
        "afg_rounded": afg_rounded,
        "source_mode": r["source_mode"] or "curriculum",
        "program_code": r["program_code"] or "",
        "prescribed_year_level": r["prescribed_year_level"] or "",
        "prescribed_semester": r["prescribed_semester"] or "",
        "source_institution": r["source_institution"] or "",
        "instructor_name": r["instructor_name"] or "",
        "remarks": r["remarks"] or "",
        "notes": r["notes"] or "",
        "verification_status": r["verification_status"] or "Faculty Encoded",
        "encoded_by_username": r["encoded_by_username"] or "",
        "encoded_by_name": r["encoded_by_name"] or "",
        "encoded_by_role": r["encoded_by_role"] or "",
        "encoded_at_pst": r["encoded_at_pst"] or "",
        "updated_by_username": r["updated_by_username"] or "",
        "updated_by_name": r["updated_by_name"] or "",
        "updated_by_role": r["updated_by_role"] or "",
        "updated_at_pst": r["updated_at_pst"] or "",
        "extra": extra,
    }


def list_student_manual_grades_db(student_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Lists manual grade overlay entries (optionally filtered by student_id, case-insensitive trimmed)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.list_student_manual_grades_db(student_id=student_id)

    init_db()
    conn = get_db_connection()
    try:
        if student_id is not None:
            sid = str(student_id or "").strip()
            if not sid:
                return []
            rows = conn.execute(
                """
                SELECT * FROM student_manual_grades
                WHERE LOWER(TRIM(student_id)) = LOWER(?)
                ORDER BY academic_year ASC, semester ASC, course_code ASC, encoded_at_pst ASC, entry_id ASC
                """,
                (sid,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM student_manual_grades
                ORDER BY academic_year ASC, semester ASC, course_code ASC, encoded_at_pst ASC, entry_id ASC
                """
            ).fetchall()
        return [_row_to_student_manual_grade_dict(r) for r in rows]
    finally:
        conn.close()


def get_student_manual_grade_db(entry_id: str) -> Optional[Dict[str, Any]]:
    """Loads a single manual grade overlay entry by entry_id from SQLite (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.get_student_manual_grade_db(entry_id)

    eid = str(entry_id or "").strip()
    if not eid:
        return None
    init_db()
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT * FROM student_manual_grades WHERE entry_id = ?", (eid,)
        ).fetchone()
        return _row_to_student_manual_grade_dict(row) if row else None
    finally:
        conn.close()


def save_student_manual_grade_db(entry: Dict[str, Any]) -> Dict[str, Any]:
    """Inserts or updates a manual grade overlay entry in SQLite (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.save_student_manual_grade_db(entry)

    norm = _normalize_student_manual_grade_entry(entry)
    extra_json = json.dumps(norm["extra"], ensure_ascii=False) if norm["extra"] else "{}"
    init_db()
    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO student_manual_grades (
                entry_id, student_id, course_code, course_title, units,
                academic_year, semester, transmuted_grade, afg, afg_rounded,
                source_mode, program_code, prescribed_year_level, prescribed_semester,
                source_institution, instructor_name, remarks, notes,
                verification_status, encoded_by_username, encoded_by_name,
                encoded_by_role, encoded_at_pst, updated_by_username,
                updated_by_name, updated_by_role, updated_at_pst, extra_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(entry_id) DO UPDATE SET
                student_id = excluded.student_id,
                course_code = excluded.course_code,
                course_title = excluded.course_title,
                units = excluded.units,
                academic_year = excluded.academic_year,
                semester = excluded.semester,
                transmuted_grade = excluded.transmuted_grade,
                afg = excluded.afg,
                afg_rounded = excluded.afg_rounded,
                source_mode = excluded.source_mode,
                program_code = excluded.program_code,
                prescribed_year_level = excluded.prescribed_year_level,
                prescribed_semester = excluded.prescribed_semester,
                source_institution = excluded.source_institution,
                instructor_name = excluded.instructor_name,
                remarks = excluded.remarks,
                notes = excluded.notes,
                verification_status = excluded.verification_status,
                updated_by_username = excluded.updated_by_username,
                updated_by_name = excluded.updated_by_name,
                updated_by_role = excluded.updated_by_role,
                updated_at_pst = excluded.updated_at_pst,
                extra_json = excluded.extra_json
            """,
            (
                norm["entry_id"],
                norm["student_id"],
                norm["course_code"],
                norm["course_title"],
                norm["units"],
                norm["academic_year"],
                norm["semester"],
                norm["transmuted_grade"],
                norm["afg"],
                norm["afg_rounded"],
                norm["source_mode"],
                norm["program_code"],
                norm["prescribed_year_level"],
                norm["prescribed_semester"],
                norm["source_institution"],
                norm["instructor_name"],
                norm["remarks"],
                norm["notes"],
                norm["verification_status"],
                norm["encoded_by_username"],
                norm["encoded_by_name"],
                norm["encoded_by_role"],
                norm["encoded_at_pst"],
                norm["updated_by_username"],
                norm["updated_by_name"],
                norm["updated_by_role"],
                norm["updated_at_pst"],
                extra_json,
            ),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM student_manual_grades WHERE entry_id = ?", (norm["entry_id"],)
        ).fetchone()
        return _row_to_student_manual_grade_dict(row) if row else norm
    finally:
        conn.close()


def delete_student_manual_grade_db(entry_id: str) -> bool:
    """Deletes a manual grade overlay entry by entry_id from SQLite (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.delete_student_manual_grade_db(entry_id)

    eid = str(entry_id or "").strip()
    if not eid:
        return False
    init_db()
    conn = get_db_connection()
    try:
        cur = conn.execute("DELETE FROM student_manual_grades WHERE entry_id = ?", (eid,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


# ==============================================================================
# STUDENT TRANSCRIPT OVERRIDES PERSISTENCE (SQLite + Firestore)
# Non-destructive Class Record exclusions from Unofficial TOR & standing calc.
# ==============================================================================

_TRANSCRIPT_OVERRIDE_KNOWN_KEYS = frozenset({
    "override_id",
    "student_id",
    "action",
    "course_id",
    "course_code",
    "course_title",
    "units",
    "academic_year",
    "semester",
    "section",
    "transmuted_grade",
    "reason",
    "removed_by_username",
    "removed_by_name",
    "removed_by_role",
    "removed_at_pst",
    "extra",
    "extra_json",
})


def _normalize_student_transcript_override(override: Dict[str, Any]) -> Dict[str, Any]:
    data = dict(override or {})
    override_id = str(data.get("override_id") or f"sto_{secrets.token_hex(8)}").strip()
    student_id = str(data.get("student_id") or "").strip()
    if not student_id:
        raise ValueError("student_id is required to save a transcript override.")

    raw_units = data.get("units")
    units: Optional[float] = None
    if not isinstance(raw_units, bool) and raw_units not in (None, ""):
        try:
            units = float(raw_units)
        except (TypeError, ValueError):
            units = None

    extra: Dict[str, Any] = {}
    if data.get("extra_json") is not None:
        extra.update(_parse_manual_grade_extra(data.get("extra_json")))
    if data.get("extra") is not None:
        extra.update(_parse_manual_grade_extra(data.get("extra")))
    for k, v in data.items():
        if k not in _TRANSCRIPT_OVERRIDE_KNOWN_KEYS:
            extra[k] = v

    return {
        "override_id": override_id,
        "student_id": student_id,
        "action": str(data.get("action") or "exclude").strip() or "exclude",
        "course_id": str(data.get("course_id") or "").strip(),
        "course_code": str(data.get("course_code") or "").strip(),
        "course_title": str(data.get("course_title") or "").strip(),
        "units": units,
        "academic_year": str(data.get("academic_year") or "").strip(),
        "semester": str(data.get("semester") or "").strip(),
        "section": str(data.get("section") or "").strip(),
        "transmuted_grade": str(data.get("transmuted_grade") or "").strip(),
        "reason": str(data.get("reason") or "").strip(),
        "removed_by_username": str(data.get("removed_by_username") or "").strip(),
        "removed_by_name": str(data.get("removed_by_name") or "").strip(),
        "removed_by_role": str(data.get("removed_by_role") or "").strip(),
        "removed_at_pst": str(data.get("removed_at_pst") or "").strip() or time_utils.now_iso(),
        "extra": extra,
    }


def _row_to_student_transcript_override_dict(r: sqlite3.Row) -> Dict[str, Any]:
    raw_units = r["units"]
    units: Optional[float] = None
    if raw_units not in (None, ""):
        try:
            units = float(raw_units)
        except (TypeError, ValueError):
            units = None
    return {
        "override_id": str(r["override_id"] or "").strip(),
        "student_id": str(r["student_id"] or "").strip(),
        "action": r["action"] or "exclude",
        "course_id": r["course_id"] or "",
        "course_code": r["course_code"] or "",
        "course_title": r["course_title"] or "",
        "units": units,
        "academic_year": r["academic_year"] or "",
        "semester": r["semester"] or "",
        "section": r["section"] or "",
        "transmuted_grade": r["transmuted_grade"] or "",
        "reason": r["reason"] or "",
        "removed_by_username": r["removed_by_username"] or "",
        "removed_by_name": r["removed_by_name"] or "",
        "removed_by_role": r["removed_by_role"] or "",
        "removed_at_pst": r["removed_at_pst"] or "",
        "extra": _parse_manual_grade_extra(r["extra_json"]),
    }


def list_student_transcript_overrides_db(student_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Lists transcript overrides (optionally filtered by student_id, case-insensitive trimmed)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.list_student_transcript_overrides_db(student_id=student_id)

    init_db()
    conn = get_db_connection()
    try:
        if student_id is not None:
            sid = str(student_id or "").strip()
            if not sid:
                return []
            rows = conn.execute(
                """
                SELECT * FROM student_transcript_overrides
                WHERE LOWER(TRIM(student_id)) = LOWER(?)
                ORDER BY academic_year ASC, semester ASC, course_code ASC, removed_at_pst ASC, override_id ASC
                """,
                (sid,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM student_transcript_overrides
                ORDER BY academic_year ASC, semester ASC, course_code ASC, removed_at_pst ASC, override_id ASC
                """
            ).fetchall()
        return [_row_to_student_transcript_override_dict(r) for r in rows]
    finally:
        conn.close()


def get_student_transcript_override_db(override_id: str) -> Optional[Dict[str, Any]]:
    """Loads a single transcript override by override_id from SQLite (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.get_student_transcript_override_db(override_id)

    oid = str(override_id or "").strip()
    if not oid:
        return None
    init_db()
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT * FROM student_transcript_overrides WHERE override_id = ?", (oid,)
        ).fetchone()
        return _row_to_student_transcript_override_dict(row) if row else None
    finally:
        conn.close()


def save_student_transcript_override_db(override: Dict[str, Any]) -> Dict[str, Any]:
    """Inserts or updates a student transcript override in SQLite (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.save_student_transcript_override_db(override)

    norm = _normalize_student_transcript_override(override)
    extra_json = json.dumps(norm["extra"], ensure_ascii=False) if norm["extra"] else "{}"
    init_db()
    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO student_transcript_overrides (
                override_id, student_id, action, course_id, course_code,
                course_title, units, academic_year, semester, section,
                transmuted_grade, reason, removed_by_username, removed_by_name,
                removed_by_role, removed_at_pst, extra_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(override_id) DO UPDATE SET
                student_id = excluded.student_id,
                action = excluded.action,
                course_id = excluded.course_id,
                course_code = excluded.course_code,
                course_title = excluded.course_title,
                units = excluded.units,
                academic_year = excluded.academic_year,
                semester = excluded.semester,
                section = excluded.section,
                transmuted_grade = excluded.transmuted_grade,
                reason = excluded.reason,
                extra_json = excluded.extra_json
            """,
            (
                norm["override_id"],
                norm["student_id"],
                norm["action"],
                norm["course_id"],
                norm["course_code"],
                norm["course_title"],
                norm["units"],
                norm["academic_year"],
                norm["semester"],
                norm["section"],
                norm["transmuted_grade"],
                norm["reason"],
                norm["removed_by_username"],
                norm["removed_by_name"],
                norm["removed_by_role"],
                norm["removed_at_pst"],
                extra_json,
            ),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM student_transcript_overrides WHERE override_id = ?", (norm["override_id"],)
        ).fetchone()
        return _row_to_student_transcript_override_dict(row) if row else norm
    finally:
        conn.close()


def delete_student_transcript_override_db(override_id: str) -> bool:
    """Deletes a student transcript override by override_id from SQLite (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.delete_student_transcript_override_db(override_id)

    oid = str(override_id or "").strip()
    if not oid:
        return False
    init_db()
    conn = get_db_connection()
    try:
        cur = conn.execute("DELETE FROM student_transcript_overrides WHERE override_id = ?", (oid,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


# ==============================================================================
# DELINQUENCY NOTICES PERSISTENCE (SQLite + Firestore)
# Immutable audit trail of issued Official Notices of Academic Delinquency.
# ==============================================================================

_DELINQUENCY_NOTICE_KNOWN_KEYS = frozenset({
    "notice_id",
    "student_id",
    "student_name",
    "program_code",
    "academic_year",
    "semester",
    "delinquency_status",
    "delinquency_sub_bases",
    "delinquency_sub_bases_json",
    "advisory_action",
    "reference_no",
    "guardian_name",
    "guardian_address",
    "advising_remarks",
    "consultation_schedule",
    "dean_name",
    "college_name",
    "released_by",
    "export_format",
    "issued_by_username",
    "issued_by_name",
    "issued_by_role",
    "issued_at_pst",
    "extra",
    "extra_json",
})


def _parse_str_list(raw_val: Any) -> List[str]:
    if isinstance(raw_val, list):
        return [str(x).strip() for x in raw_val if str(x).strip()]
    if isinstance(raw_val, str) and raw_val.strip():
        try:
            parsed = json.loads(raw_val)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            pass
    return []


def _normalize_delinquency_notice(notice: Dict[str, Any]) -> Dict[str, Any]:
    data = dict(notice or {})
    notice_id = str(data.get("notice_id") or f"dn_{secrets.token_hex(8)}").strip()
    student_id = str(data.get("student_id") or "").strip()
    if not student_id:
        raise ValueError("student_id is required to save a delinquency notice.")

    if data.get("delinquency_sub_bases") is not None:
        sub_bases = _parse_str_list(data.get("delinquency_sub_bases"))
    else:
        sub_bases = _parse_str_list(data.get("delinquency_sub_bases_json"))

    extra: Dict[str, Any] = {}
    if data.get("extra_json") is not None:
        extra.update(_parse_manual_grade_extra(data.get("extra_json")))
    if data.get("extra") is not None:
        extra.update(_parse_manual_grade_extra(data.get("extra")))
    for k, v in data.items():
        if k not in _DELINQUENCY_NOTICE_KNOWN_KEYS:
            extra[k] = v

    return {
        "notice_id": notice_id,
        "student_id": student_id,
        "student_name": str(data.get("student_name") or "").strip(),
        "program_code": str(data.get("program_code") or "").strip(),
        "academic_year": str(data.get("academic_year") or "").strip(),
        "semester": str(data.get("semester") or "").strip(),
        "delinquency_status": str(data.get("delinquency_status") or "").strip(),
        "delinquency_sub_bases": sub_bases,
        "advisory_action": str(data.get("advisory_action") or "").strip(),
        "reference_no": str(data.get("reference_no") or "").strip(),
        "guardian_name": str(data.get("guardian_name") or "").strip(),
        "guardian_address": str(data.get("guardian_address") or "").strip(),
        "advising_remarks": str(data.get("advising_remarks") or "").strip(),
        "consultation_schedule": str(data.get("consultation_schedule") or "").strip(),
        "dean_name": str(data.get("dean_name") or "").strip(),
        "college_name": str(data.get("college_name") or "").strip(),
        "released_by": str(data.get("released_by") or "").strip(),
        "export_format": str(data.get("export_format") or "docx").strip().lower() or "docx",
        "issued_by_username": str(data.get("issued_by_username") or "").strip(),
        "issued_by_name": str(data.get("issued_by_name") or "").strip(),
        "issued_by_role": str(data.get("issued_by_role") or "").strip(),
        "issued_at_pst": str(data.get("issued_at_pst") or "").strip() or time_utils.now_iso(),
        "extra": extra,
    }


def _row_to_delinquency_notice_dict(r: sqlite3.Row) -> Dict[str, Any]:
    return {
        "notice_id": str(r["notice_id"] or "").strip(),
        "student_id": str(r["student_id"] or "").strip(),
        "student_name": r["student_name"] or "",
        "program_code": r["program_code"] or "",
        "academic_year": r["academic_year"] or "",
        "semester": r["semester"] or "",
        "delinquency_status": r["delinquency_status"] or "",
        "delinquency_sub_bases": _parse_str_list(r["delinquency_sub_bases_json"]),
        "advisory_action": r["advisory_action"] or "",
        "reference_no": r["reference_no"] or "",
        "guardian_name": r["guardian_name"] or "",
        "guardian_address": r["guardian_address"] or "",
        "advising_remarks": r["advising_remarks"] or "",
        "consultation_schedule": r["consultation_schedule"] or "",
        "dean_name": r["dean_name"] or "",
        "college_name": r["college_name"] or "",
        "released_by": r["released_by"] or "",
        "export_format": r["export_format"] or "docx",
        "issued_by_username": r["issued_by_username"] or "",
        "issued_by_name": r["issued_by_name"] or "",
        "issued_by_role": r["issued_by_role"] or "",
        "issued_at_pst": r["issued_at_pst"] or "",
        "extra": _parse_manual_grade_extra(r["extra_json"]),
    }


def list_delinquency_notices_db(student_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Lists issued delinquency notices (optionally filtered by student_id, newest first)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.list_delinquency_notices_db(student_id=student_id)

    init_db()
    conn = get_db_connection()
    try:
        if student_id is not None:
            sid = str(student_id or "").strip()
            if not sid:
                return []
            rows = conn.execute(
                """
                SELECT * FROM delinquency_notices
                WHERE LOWER(TRIM(student_id)) = LOWER(?)
                ORDER BY issued_at_pst DESC, notice_id DESC
                """,
                (sid,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM delinquency_notices
                ORDER BY issued_at_pst DESC, notice_id DESC
                """
            ).fetchall()
        return [_row_to_delinquency_notice_dict(r) for r in rows]
    finally:
        conn.close()


def get_delinquency_notice_db(notice_id: str) -> Optional[Dict[str, Any]]:
    """Loads a single delinquency notice by notice_id from SQLite (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.get_delinquency_notice_db(notice_id)

    nid = str(notice_id or "").strip()
    if not nid:
        return None
    init_db()
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT * FROM delinquency_notices WHERE notice_id = ?", (nid,)
        ).fetchone()
        return _row_to_delinquency_notice_dict(row) if row else None
    finally:
        conn.close()


def save_delinquency_notice_db(notice: Dict[str, Any]) -> Dict[str, Any]:
    """Inserts or updates a delinquency notice audit record in SQLite (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.save_delinquency_notice_db(notice)

    norm = _normalize_delinquency_notice(notice)
    sub_bases_json = json.dumps(norm["delinquency_sub_bases"], ensure_ascii=False)
    extra_json = json.dumps(norm["extra"], ensure_ascii=False) if norm["extra"] else "{}"
    init_db()
    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO delinquency_notices (
                notice_id, student_id, student_name, program_code, academic_year,
                semester, delinquency_status, delinquency_sub_bases_json,
                advisory_action, reference_no, guardian_name, guardian_address,
                advising_remarks, consultation_schedule, dean_name, college_name,
                released_by, export_format, issued_by_username, issued_by_name,
                issued_by_role, issued_at_pst, extra_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(notice_id) DO UPDATE SET
                student_id = excluded.student_id,
                student_name = excluded.student_name,
                program_code = excluded.program_code,
                academic_year = excluded.academic_year,
                semester = excluded.semester,
                delinquency_status = excluded.delinquency_status,
                delinquency_sub_bases_json = excluded.delinquency_sub_bases_json,
                advisory_action = excluded.advisory_action,
                reference_no = excluded.reference_no,
                guardian_name = excluded.guardian_name,
                guardian_address = excluded.guardian_address,
                advising_remarks = excluded.advising_remarks,
                consultation_schedule = excluded.consultation_schedule,
                dean_name = excluded.dean_name,
                college_name = excluded.college_name,
                released_by = excluded.released_by,
                export_format = excluded.export_format,
                extra_json = excluded.extra_json
            """,
            (
                norm["notice_id"],
                norm["student_id"],
                norm["student_name"],
                norm["program_code"],
                norm["academic_year"],
                norm["semester"],
                norm["delinquency_status"],
                sub_bases_json,
                norm["advisory_action"],
                norm["reference_no"],
                norm["guardian_name"],
                norm["guardian_address"],
                norm["advising_remarks"],
                norm["consultation_schedule"],
                norm["dean_name"],
                norm["college_name"],
                norm["released_by"],
                norm["export_format"],
                norm["issued_by_username"],
                norm["issued_by_name"],
                norm["issued_by_role"],
                norm["issued_at_pst"],
                extra_json,
            ),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM delinquency_notices WHERE notice_id = ?", (norm["notice_id"],)
        ).fetchone()
        return _row_to_delinquency_notice_dict(row) if row else norm
    finally:
        conn.close()


# ==============================================================================
# STUDENT LEAVE OF ABSENCE (LOA) OVERLAY PERSISTENCE (SQLite + Firestore)
# Additive overlay records and binary attachment blobs for LOA tracking.
# ==============================================================================

def _parse_loa_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on")
    return False


def _parse_loa_int(val: Any, default: int = 0) -> int:
    if isinstance(val, bool) or val in (None, ""):
        return default
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return default


def _parse_loa_float(val: Any, default: float = 0.0) -> float:
    if isinstance(val, bool) or val in (None, ""):
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _parse_loa_covered_terms(raw_val: Any) -> List[Any]:
    if isinstance(raw_val, list):
        return [
            dict(item) if isinstance(item, dict) else item
            for item in raw_val
        ]
    if isinstance(raw_val, str) and raw_val.strip():
        try:
            parsed = json.loads(raw_val)
            if isinstance(parsed, list):
                return [
                    dict(item) if isinstance(item, dict) else item
                    for item in parsed
                ]
        except Exception:
            pass
    return []


def _open_readonly_sqlite_connection() -> Optional[sqlite3.Connection]:
    """Opens SQLite strictly in read-only URI mode (?mode=ro). Never writes or creates files."""
    if not DB_PATH or not os.path.exists(DB_PATH):
        return None
    try:
        ro_uri = f"{Path(os.path.abspath(DB_PATH)).as_uri()}?mode=ro"
        conn = sqlite3.connect(ro_uri, uri=True, timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn
    except Exception:
        return None


def _normalize_student_loa_record(record: Dict[str, Any]) -> Dict[str, Any]:
    data = dict(record or {})
    loa_id = str(data.get("loa_id") or f"loa_{secrets.token_hex(8)}").strip()
    student_id = str(data.get("student_id") or "").strip()
    if not student_id:
        raise ValueError("student_id is required to save a student LOA record.")

    if data.get("covered_terms") is not None:
        covered_terms = _parse_loa_covered_terms(data.get("covered_terms"))
    else:
        covered_terms = _parse_loa_covered_terms(data.get("covered_terms_json"))
    covered_terms_json = json.dumps(covered_terms, ensure_ascii=False)

    return {
        "loa_id": loa_id,
        "student_id": student_id,
        "program_code": str(data.get("program_code") or "").strip(),
        "duration_type": str(data.get("duration_type") or "").strip(),
        "loa_status": str(data.get("loa_status") or "").strip(),
        "academic_year": str(data.get("academic_year") or "").strip(),
        "semester": str(data.get("semester") or "").strip(),
        "is_cross_ay": _parse_loa_bool(data.get("is_cross_ay", False)),
        "end_academic_year": str(data.get("end_academic_year") or "").strip(),
        "end_semester": str(data.get("end_semester") or "").strip(),
        "covered_terms_json": covered_terms_json,
        "covered_terms": covered_terms,
        "excluded_regular_semesters": _parse_loa_int(data.get("excluded_regular_semesters"), 0),
        "excluded_residency_years": _parse_loa_float(data.get("excluded_residency_years"), 0.0),
        "reference_no": str(data.get("reference_no") or "").strip(),
        "approval_date": str(data.get("approval_date") or "").strip(),
        "return_term": str(data.get("return_term") or "").strip(),
        "category": str(data.get("category") or "").strip(),
        "remarks": str(data.get("remarks") or "").strip(),
        "attachment_blob_id": str(data.get("attachment_blob_id") or "").strip(),
        "attachment_filename": str(data.get("attachment_filename") or "").strip(),
        "attachment_mimetype": str(data.get("attachment_mimetype") or "").strip(),
        "attachment_size_bytes": _parse_loa_int(data.get("attachment_size_bytes"), 0),
        "conflict_confirmed": _parse_loa_bool(data.get("conflict_confirmed", False)),
        "is_revoked": _parse_loa_bool(data.get("is_revoked", False)),
        "revoke_reason": str(data.get("revoke_reason") or "").strip(),
        "recorded_by_username": str(data.get("recorded_by_username") or "").strip(),
        "recorded_by_name": str(data.get("recorded_by_name") or "").strip(),
        "recorded_by_role": str(data.get("recorded_by_role") or "").strip(),
        "recorded_at_pst": str(data.get("recorded_at_pst") or "").strip() or time_utils.now_iso(),
        "updated_by_username": str(data.get("updated_by_username") or "").strip(),
        "updated_by_name": str(data.get("updated_by_name") or "").strip(),
        "updated_by_role": str(data.get("updated_by_role") or "").strip(),
        "updated_at_pst": str(data.get("updated_at_pst") or "").strip(),
        "revoked_by_username": str(data.get("revoked_by_username") or "").strip(),
        "revoked_by_name": str(data.get("revoked_by_name") or "").strip(),
        "revoked_by_role": str(data.get("revoked_by_role") or "").strip(),
        "revoked_at_pst": str(data.get("revoked_at_pst") or "").strip(),
    }


def _row_to_student_loa_record_dict(r: sqlite3.Row) -> Dict[str, Any]:
    covered_terms = _parse_loa_covered_terms(r["covered_terms_json"])
    covered_terms_json = r["covered_terms_json"] if r["covered_terms_json"] is not None else "[]"
    return {
        "loa_id": str(r["loa_id"] or "").strip(),
        "student_id": str(r["student_id"] or "").strip(),
        "program_code": r["program_code"] or "",
        "duration_type": r["duration_type"] or "",
        "loa_status": r["loa_status"] or "",
        "academic_year": r["academic_year"] or "",
        "semester": r["semester"] or "",
        "is_cross_ay": bool(r["is_cross_ay"]),
        "end_academic_year": r["end_academic_year"] or "",
        "end_semester": r["end_semester"] or "",
        "covered_terms_json": covered_terms_json,
        "covered_terms": covered_terms,
        "excluded_regular_semesters": _parse_loa_int(r["excluded_regular_semesters"], 0),
        "excluded_residency_years": _parse_loa_float(r["excluded_residency_years"], 0.0),
        "reference_no": r["reference_no"] or "",
        "approval_date": r["approval_date"] or "",
        "return_term": r["return_term"] or "",
        "category": r["category"] or "",
        "remarks": r["remarks"] or "",
        "attachment_blob_id": r["attachment_blob_id"] or "",
        "attachment_filename": r["attachment_filename"] or "",
        "attachment_mimetype": r["attachment_mimetype"] or "",
        "attachment_size_bytes": _parse_loa_int(r["attachment_size_bytes"], 0),
        "conflict_confirmed": bool(r["conflict_confirmed"]),
        "is_revoked": bool(r["is_revoked"]),
        "revoke_reason": r["revoke_reason"] or "",
        "recorded_by_username": r["recorded_by_username"] or "",
        "recorded_by_name": r["recorded_by_name"] or "",
        "recorded_by_role": r["recorded_by_role"] or "",
        "recorded_at_pst": r["recorded_at_pst"] or "",
        "updated_by_username": r["updated_by_username"] or "",
        "updated_by_name": r["updated_by_name"] or "",
        "updated_by_role": r["updated_by_role"] or "",
        "updated_at_pst": r["updated_at_pst"] or "",
        "revoked_by_username": r["revoked_by_username"] or "",
        "revoked_by_name": r["revoked_by_name"] or "",
        "revoked_by_role": r["revoked_by_role"] or "",
        "revoked_at_pst": r["revoked_at_pst"] or "",
    }


def invalidate_loa_cache(student_id: Optional[str] = None) -> None:
    """Clears LOA record cache in the active persistence backend."""
    if _use_firebase():
        import firebase_persistence
        firebase_persistence.invalidate_loa_cache(student_id=student_id)


def list_student_loa_records_db(
    student_id: Optional[str] = None,
    include_revoked: bool = True,
) -> List[Dict[str, Any]]:
    """
    Lists student LOA overlay records in strictly READ-ONLY mode for SQLite (`?mode=ro`).
    Returns [] if the DB file or table does not exist yet (zero writes during reads).
    Case-insensitive student_id filter.
    """
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.list_student_loa_records_db(
            student_id=student_id,
            include_revoked=include_revoked,
        )

    sid: Optional[str] = None
    if student_id is not None:
        sid = str(student_id or "").strip()
        if not sid:
            return []

    conn = _open_readonly_sqlite_connection()
    if conn is None:
        return []
    try:
        tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='student_loa_records'"
        ).fetchone()
        if not tbl:
            return []

        clauses: List[str] = []
        params: List[Any] = []
        if sid is not None:
            clauses.append("LOWER(TRIM(student_id)) = LOWER(?)")
            params.append(sid)
        if not include_revoked:
            clauses.append("COALESCE(is_revoked, 0) = 0")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"""
            SELECT * FROM student_loa_records
            {where_sql}
            ORDER BY academic_year ASC, semester ASC, recorded_at_pst ASC, loa_id ASC
            """,
            params,
        ).fetchall()
        return [_row_to_student_loa_record_dict(r) for r in rows]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def get_student_loa_record_db(loa_id: str) -> Optional[Dict[str, Any]]:
    """Loads a single student LOA record by loa_id (strictly read-only on SQLite)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.get_student_loa_record_db(loa_id)

    lid = str(loa_id or "").strip()
    if not lid:
        return None
    conn = _open_readonly_sqlite_connection()
    if conn is None:
        return None
    try:
        tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='student_loa_records'"
        ).fetchone()
        if not tbl:
            return None
        row = conn.execute(
            "SELECT * FROM student_loa_records WHERE loa_id = ?", (lid,)
        ).fetchone()
        return _row_to_student_loa_record_dict(row) if row else None
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()


def save_student_loa_record_db(record: Dict[str, Any]) -> Dict[str, Any]:
    """Upserts a student LOA record in SQLite (or Firestore) and invalidates LOA cache."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.save_student_loa_record_db(record)

    norm = _normalize_student_loa_record(record)
    init_db()
    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO student_loa_records (
                loa_id, student_id, program_code, duration_type, loa_status,
                academic_year, semester, is_cross_ay, end_academic_year, end_semester,
                covered_terms_json, excluded_regular_semesters, excluded_residency_years,
                reference_no, approval_date, return_term, category, remarks,
                attachment_blob_id, attachment_filename, attachment_mimetype,
                attachment_size_bytes, conflict_confirmed, is_revoked, revoke_reason,
                recorded_by_username, recorded_by_name, recorded_by_role, recorded_at_pst,
                updated_by_username, updated_by_name, updated_by_role, updated_at_pst,
                revoked_by_username, revoked_by_name, revoked_by_role, revoked_at_pst
            ) VALUES (
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?
            )
            ON CONFLICT(loa_id) DO UPDATE SET
                student_id = excluded.student_id,
                program_code = excluded.program_code,
                duration_type = excluded.duration_type,
                loa_status = excluded.loa_status,
                academic_year = excluded.academic_year,
                semester = excluded.semester,
                is_cross_ay = excluded.is_cross_ay,
                end_academic_year = excluded.end_academic_year,
                end_semester = excluded.end_semester,
                covered_terms_json = excluded.covered_terms_json,
                excluded_regular_semesters = excluded.excluded_regular_semesters,
                excluded_residency_years = excluded.excluded_residency_years,
                reference_no = excluded.reference_no,
                approval_date = excluded.approval_date,
                return_term = excluded.return_term,
                category = excluded.category,
                remarks = excluded.remarks,
                attachment_blob_id = excluded.attachment_blob_id,
                attachment_filename = excluded.attachment_filename,
                attachment_mimetype = excluded.attachment_mimetype,
                attachment_size_bytes = excluded.attachment_size_bytes,
                conflict_confirmed = excluded.conflict_confirmed,
                is_revoked = excluded.is_revoked,
                revoke_reason = excluded.revoke_reason,
                recorded_by_username = COALESCE(NULLIF(student_loa_records.recorded_by_username, ''), excluded.recorded_by_username),
                recorded_by_name = COALESCE(NULLIF(student_loa_records.recorded_by_name, ''), excluded.recorded_by_name),
                recorded_by_role = COALESCE(NULLIF(student_loa_records.recorded_by_role, ''), excluded.recorded_by_role),
                recorded_at_pst = COALESCE(NULLIF(student_loa_records.recorded_at_pst, ''), excluded.recorded_at_pst),
                updated_by_username = excluded.updated_by_username,
                updated_by_name = excluded.updated_by_name,
                updated_by_role = excluded.updated_by_role,
                updated_at_pst = excluded.updated_at_pst,
                revoked_by_username = excluded.revoked_by_username,
                revoked_by_name = excluded.revoked_by_name,
                revoked_by_role = excluded.revoked_by_role,
                revoked_at_pst = excluded.revoked_at_pst
            """,
            (
                norm["loa_id"],
                norm["student_id"],
                norm["program_code"],
                norm["duration_type"],
                norm["loa_status"],
                norm["academic_year"],
                norm["semester"],
                1 if norm["is_cross_ay"] else 0,
                norm["end_academic_year"],
                norm["end_semester"],
                norm["covered_terms_json"],
                norm["excluded_regular_semesters"],
                norm["excluded_residency_years"],
                norm["reference_no"],
                norm["approval_date"],
                norm["return_term"],
                norm["category"],
                norm["remarks"],
                norm["attachment_blob_id"],
                norm["attachment_filename"],
                norm["attachment_mimetype"],
                norm["attachment_size_bytes"],
                1 if norm["conflict_confirmed"] else 0,
                1 if norm["is_revoked"] else 0,
                norm["revoke_reason"],
                norm["recorded_by_username"],
                norm["recorded_by_name"],
                norm["recorded_by_role"],
                norm["recorded_at_pst"],
                norm["updated_by_username"],
                norm["updated_by_name"],
                norm["updated_by_role"],
                norm["updated_at_pst"],
                norm["revoked_by_username"],
                norm["revoked_by_name"],
                norm["revoked_by_role"],
                norm["revoked_at_pst"],
            ),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM student_loa_records WHERE loa_id = ?", (norm["loa_id"],)
        ).fetchone()
        invalidate_loa_cache()
        return _row_to_student_loa_record_dict(row) if row else norm
    finally:
        conn.close()


def delete_student_loa_record_db(loa_id: str) -> bool:
    """Deletes a student LOA record by loa_id from SQLite (or Firestore) and invalidates cache."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.delete_student_loa_record_db(loa_id)

    lid = str(loa_id or "").strip()
    if not lid:
        return False
    init_db()
    conn = get_db_connection()
    try:
        cur = conn.execute("DELETE FROM student_loa_records WHERE loa_id = ?", (lid,))
        conn.commit()
        invalidate_loa_cache()
        return cur.rowcount > 0
    finally:
        conn.close()


def save_student_loa_blob_db(blob_id: str, raw_bytes: bytes) -> Dict[str, Any]:
    """Saves raw LOA attachment bytes in SQLite `student_loa_blobs` (or Firestore chunked docs)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.save_student_loa_blob_db(blob_id, raw_bytes)

    bid = str(blob_id or "").strip()
    if not bid:
        raise ValueError("blob_id is required to save a student LOA blob.")
    payload = bytes(raw_bytes or b"")
    now_ts = float(time.time())
    init_db()
    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO student_loa_blobs (blob_id, raw_blob, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(blob_id) DO UPDATE SET
                raw_blob = excluded.raw_blob,
                updated_at = excluded.updated_at
            """,
            (bid, sqlite3.Binary(payload), now_ts),
        )
        conn.commit()
        return {"blob_id": bid, "byte_size": len(payload), "chunk_count": 1}
    finally:
        conn.close()


def load_student_loa_blob_db(blob_id: str) -> Optional[bytes]:
    """Loads raw LOA attachment bytes from SQLite `student_loa_blobs` (strictly read-only) or Firestore."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.load_student_loa_blob_db(blob_id)

    bid = str(blob_id or "").strip()
    if not bid:
        return None
    conn = _open_readonly_sqlite_connection()
    if conn is None:
        return None
    try:
        tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='student_loa_blobs'"
        ).fetchone()
        if not tbl:
            return None
        row = conn.execute(
            "SELECT raw_blob FROM student_loa_blobs WHERE blob_id = ?", (bid,)
        ).fetchone()
        if not row:
            return None
        return bytes(row["raw_blob"])
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()


def delete_student_loa_blob_db(blob_id: str) -> bool:
    """Deletes raw LOA attachment bytes from SQLite `student_loa_blobs` (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.delete_student_loa_blob_db(blob_id)

    bid = str(blob_id or "").strip()
    if not bid:
        return False
    init_db()
    conn = get_db_connection()
    try:
        cur = conn.execute("DELETE FROM student_loa_blobs WHERE blob_id = ?", (bid,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


# ==============================================================================
# SEMESTRAL REPORT NARRATIVES OVERLAY (SQLite: semestral_report_narratives)
# ==============================================================================

_SEMESTRAL_REVISION_STATUSES = {"draft", "finalized"}
_SEMESTRAL_SYNTHESIS_MODES = {
    "AI-Enhanced Synthesis",
    "Deterministic Analytical Summary",
}


def make_semestral_narrative_key(
    program_code: str,
    academic_year: str,
    semester: str,
) -> str:
    """Builds the canonical narrative_key primary key for a semestral report overlay."""
    pc = str(program_code or "").strip().upper()
    ay = str(academic_year or "").strip()
    sem = str(semester or "").strip()
    return f"{pc}__{ay}__{sem}"


def _parse_json_dict(raw_val: Any) -> Dict[str, Any]:
    if isinstance(raw_val, dict):
        return copy.deepcopy(raw_val)
    if isinstance(raw_val, str) and raw_val.strip():
        try:
            parsed = json.loads(raw_val)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return {}


def _clean_str_list(raw_val: Any) -> List[str]:
    if isinstance(raw_val, str) and raw_val.strip():
        try:
            parsed = json.loads(raw_val)
            raw_val = parsed if isinstance(parsed, list) else []
        except Exception:
            raw_val = []
    if not isinstance(raw_val, list):
        return []
    out: List[str] = []
    seen = set()
    for item in raw_val:
        s = str(item or "").strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _normalize_semestral_narrative_record(record: Dict[str, Any]) -> Dict[str, Any]:
    """Normalizes a semestral report narrative overlay record for SQLite and Firestore."""
    data = dict(record or {})
    embedded = _parse_json_dict(data.get("payload_json"))
    merged = {**embedded, **{k: v for k, v in data.items() if k != "payload_json" and v is not None}}

    program_code = str(merged.get("program_code") or "").strip().upper()
    academic_year = str(merged.get("academic_year") or "").strip()
    semester = str(merged.get("semester") or "").strip()
    if not program_code or not academic_year or not semester:
        raise ValueError(
            "program_code, academic_year, and semester are required to save a semestral report narrative."
        )

    narrative_key = make_semestral_narrative_key(program_code, academic_year, semester)

    rev_raw = str(merged.get("revision_status") or "draft").strip().lower()
    revision_status = rev_raw if rev_raw in _SEMESTRAL_REVISION_STATUSES else "draft"

    mode_raw = str(merged.get("synthesis_mode") or "").strip()
    synthesis_mode = (
        mode_raw
        if mode_raw in _SEMESTRAL_SYNTHESIS_MODES
        else "Deterministic Analytical Summary"
    )

    raw_pp = _parse_json_dict(merged.get("per_program_overrides"))
    per_program_overrides: Dict[str, str] = {
        str(k): str(v) for k, v in raw_pp.items() if str(k).strip()
    }

    raw_pc = _parse_json_dict(merged.get("per_course_overrides"))
    per_course_overrides: Dict[str, Dict[str, str]] = {}
    for cid, sub_map in raw_pc.items():
        cid_s = str(cid).strip()
        if not cid_s or not isinstance(sub_map, dict):
            continue
        per_course_overrides[cid_s] = {
            str(sk): str(sv) for sk, sv in sub_map.items() if str(sk).strip()
        }

    raw_ap = _parse_json_dict(merged.get("action_plan_overrides"))
    action_plan_overrides: Dict[str, Dict[str, Any]] = {}
    for item_id, item_val in raw_ap.items():
        iid_s = str(item_id).strip()
        if not iid_s or not isinstance(item_val, dict):
            continue
        action_plan_overrides[iid_s] = copy.deepcopy(item_val)

    manual_edited_sections = _clean_str_list(merged.get("manual_edited_sections"))
    manual_edited_action_ids = _clean_str_list(merged.get("manual_edited_action_ids"))

    now_pst = time_utils.now_iso()
    created_at_pst = str(merged.get("created_at_pst") or "").strip() or now_pst
    updated_at_pst = str(merged.get("updated_at_pst") or "").strip() or now_pst
    finalized_at_pst = str(merged.get("finalized_at_pst") or "").strip()
    if revision_status == "finalized" and not finalized_at_pst:
        finalized_at_pst = now_pst

    return {
        "narrative_key": narrative_key,
        "program_code": program_code,
        "academic_year": academic_year,
        "semester": semester,
        "revision_status": revision_status,
        "synthesis_mode": synthesis_mode,
        "per_program_overrides": per_program_overrides,
        "per_course_overrides": per_course_overrides,
        "action_plan_overrides": action_plan_overrides,
        "manual_edited_sections": manual_edited_sections,
        "manual_edited_action_ids": manual_edited_action_ids,
        "edited_by_username": str(merged.get("edited_by_username") or "").strip(),
        "edited_by_name": str(merged.get("edited_by_name") or "").strip(),
        "edited_by_role": str(merged.get("edited_by_role") or "").strip(),
        "created_at_pst": created_at_pst,
        "updated_at_pst": updated_at_pst,
        "finalized_at_pst": finalized_at_pst,
        "finalized_by": str(merged.get("finalized_by") or "").strip(),
    }


def _row_to_semestral_narrative_dict(r: sqlite3.Row) -> Dict[str, Any]:
    embedded = _parse_json_dict(r["payload_json"])
    row_dict = {
        **embedded,
        "narrative_key": str(r["narrative_key"] or "").strip(),
        "program_code": str(r["program_code"] or "").strip().upper(),
        "academic_year": str(r["academic_year"] or "").strip(),
        "semester": str(r["semester"] or "").strip(),
        "revision_status": str(r["revision_status"] or "draft").strip(),
        "synthesis_mode": str(r["synthesis_mode"] or "Deterministic Analytical Summary").strip(),
        "edited_by_username": r["edited_by_username"] or "",
        "edited_by_name": r["edited_by_name"] or "",
        "edited_by_role": r["edited_by_role"] or "",
        "created_at_pst": r["created_at_pst"] or "",
        "updated_at_pst": r["updated_at_pst"] or "",
        "finalized_at_pst": r["finalized_at_pst"] or "",
        "finalized_by": r["finalized_by"] or "",
    }
    return _normalize_semestral_narrative_record(row_dict)


def invalidate_semestral_narratives_cache(narrative_key: Optional[str] = None) -> None:
    """Clears semestral report narrative cache in the active persistence backend."""
    if _use_firebase():
        import firebase_persistence
        firebase_persistence.invalidate_semestral_narratives_cache(narrative_key=narrative_key)


def get_semestral_report_narrative_db(
    program_code: str,
    academic_year: str,
    semester: str,
) -> Optional[Dict[str, Any]]:
    """Loads a single semestral report narrative overlay (strictly read-only `?mode=ro` on SQLite)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.get_semestral_report_narrative_db(
            program_code, academic_year, semester
        )

    pc = str(program_code or "").strip().upper()
    ay = str(academic_year or "").strip()
    sem = str(semester or "").strip()
    if not pc or not ay or not sem:
        return None
    nkey = make_semestral_narrative_key(pc, ay, sem)

    conn = _open_readonly_sqlite_connection()
    if conn is None:
        return None
    try:
        tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='semestral_report_narratives'"
        ).fetchone()
        if not tbl:
            return None
        row = conn.execute(
            "SELECT * FROM semestral_report_narratives WHERE narrative_key = ?",
            (nkey,),
        ).fetchone()
        return _row_to_semestral_narrative_dict(row) if row else None
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()


def save_semestral_report_narrative_db(record: Dict[str, Any]) -> Dict[str, Any]:
    """Upserts a semestral report narrative overlay in SQLite (or Firestore) with PST timestamps."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.save_semestral_report_narrative_db(record)

    norm = _normalize_semestral_narrative_record(record)
    now_pst = time_utils.now_iso()
    norm["updated_at_pst"] = now_pst
    if norm["revision_status"] == "finalized" and not norm["finalized_at_pst"]:
        norm["finalized_at_pst"] = now_pst
    payload_json = json.dumps(norm, ensure_ascii=False)

    init_db()
    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO semestral_report_narratives (
                narrative_key, program_code, academic_year, semester,
                revision_status, synthesis_mode,
                edited_by_username, edited_by_name, edited_by_role,
                created_at_pst, updated_at_pst, finalized_at_pst, finalized_by,
                payload_json
            ) VALUES (
                ?, ?, ?, ?,
                ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?,
                ?
            )
            ON CONFLICT(narrative_key) DO UPDATE SET
                program_code = excluded.program_code,
                academic_year = excluded.academic_year,
                semester = excluded.semester,
                revision_status = excluded.revision_status,
                synthesis_mode = excluded.synthesis_mode,
                edited_by_username = excluded.edited_by_username,
                edited_by_name = excluded.edited_by_name,
                edited_by_role = excluded.edited_by_role,
                created_at_pst = COALESCE(NULLIF(semestral_report_narratives.created_at_pst, ''), excluded.created_at_pst),
                updated_at_pst = excluded.updated_at_pst,
                finalized_at_pst = excluded.finalized_at_pst,
                finalized_by = excluded.finalized_by,
                payload_json = excluded.payload_json
            """,
            (
                norm["narrative_key"],
                norm["program_code"],
                norm["academic_year"],
                norm["semester"],
                norm["revision_status"],
                norm["synthesis_mode"],
                norm["edited_by_username"],
                norm["edited_by_name"],
                norm["edited_by_role"],
                norm["created_at_pst"],
                norm["updated_at_pst"],
                norm["finalized_at_pst"],
                norm["finalized_by"],
                payload_json,
            ),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM semestral_report_narratives WHERE narrative_key = ?",
            (norm["narrative_key"],),
        ).fetchone()
        invalidate_semestral_narratives_cache(narrative_key=norm["narrative_key"])
        return _row_to_semestral_narrative_dict(row) if row else norm
    finally:
        conn.close()


def list_semestral_report_narratives_db(
    program_code: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Lists semestral report narrative overlays (strictly read-only `?mode=ro` on SQLite)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.list_semestral_report_narratives_db(
            program_code=program_code
        )

    pc: Optional[str] = None
    if program_code is not None:
        pc = str(program_code or "").strip().upper()
        if not pc:
            return []

    conn = _open_readonly_sqlite_connection()
    if conn is None:
        return []
    try:
        tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='semestral_report_narratives'"
        ).fetchone()
        if not tbl:
            return []

        if pc is not None:
            rows = conn.execute(
                """
                SELECT * FROM semestral_report_narratives
                WHERE UPPER(TRIM(program_code)) = ?
                ORDER BY academic_year DESC, semester ASC, narrative_key ASC
                """,
                (pc,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM semestral_report_narratives
                ORDER BY program_code ASC, academic_year DESC, semester ASC, narrative_key ASC
                """
            ).fetchall()
        return [_row_to_semestral_narrative_dict(r) for r in rows]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def delete_semestral_report_narrative_db(
    program_code: str,
    academic_year: str,
    semester: str,
) -> bool:
    """Deletes a semestral report narrative overlay from SQLite (or Firestore)."""
    if _use_firebase():
        import firebase_persistence
        return firebase_persistence.delete_semestral_report_narrative_db(
            program_code, academic_year, semester
        )

    pc = str(program_code or "").strip().upper()
    ay = str(academic_year or "").strip()
    sem = str(semester or "").strip()
    if not pc or not ay or not sem:
        return False
    nkey = make_semestral_narrative_key(pc, ay, sem)

    init_db()
    conn = get_db_connection()
    try:
        cur = conn.execute(
            "DELETE FROM semestral_report_narratives WHERE narrative_key = ?",
            (nkey,),
        )
        conn.commit()
        invalidate_semestral_narratives_cache(narrative_key=nkey)
        return cur.rowcount > 0
    finally:
        conn.close()
