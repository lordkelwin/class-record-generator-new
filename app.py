import config
import copy
import time_utils
import syllabus_workflow
import approved_syllabus_loader
import class_record_workflow
import clo_report_workflow
import clo_narrative_engine
import cqi_archive
import oversight_report_generator
import semestral_program_report
import student_monitoring_engine
import student_monitoring_exporter

from syllabus_evaluation_form import (

    FORM_INFO, CORE_EVALUATION_STATEMENTS, FRAMEWORK_INTEGRATION_AREAS,

    ANNEX_A_SECTIONS, generate_syllabus_evaluation_pdf

)

import csv
import hashlib
import inspect
import io
import math
import os
import secrets
import re
import tempfile
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

import pandas as pd

from flask import Flask, render_template, request, jsonify, send_file, Response, session, redirect, url_for, flash, make_response
from werkzeug.middleware.proxy_fix import ProxyFix







from models import (
    SyllabusBlueprint,
    StudentRecord,
    build_transmutation_table,
    compute_afg_from_components,
    normalize_student_special_status,
    round_afg_half_up,
    transmute_from_afg,
)

from sample_syllabus import get_default_blueprint, generate_sample_syllabus_pdf

from syllabus_parser import analyze_syllabus_pdf

from excel_generator import generate_class_record_workbook

from catalog_data import get_full_catalog, OFFICIAL_FACULTY_ROSTER

from syllabus_pdf_generator import generate_usep_syllabus_pdf

from clo_report_pdf_generator import generate_clo_report_pdf_bytes
from clo_evaluation_excel_generator import generate_clo_evaluation_excel_bytes

import auth

from auth import install_auth, current_user

import courses_store
import user_notifications

# Authoritative BSEE curriculum sync directly from PGO-PI-IGA.accdb via SQL
try:
    import accdb_curriculum
    accdb_curriculum.sync_accdb_to_catalog_and_db()
except Exception as _e:
    logging.getLogger(__name__).warning(f"Could not sync accdb curriculum on startup: {_e}")

# Automatic sync & backfill of all enrolled students into Student Portal authentication store
try:
    import student_store
    student_store.sync_all_course_students_to_store()
except Exception as _e:
    logging.getLogger(__name__).warning(f"Could not sync student store on startup: {_e}")







app = Flask(__name__)
# Trust X-Forwarded-* headers from Firebase Hosting / Cloud Run reverse proxy
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024  # 25 MB upload limit
app.config["TEMPLATES_AUTO_RELOAD"] = True

@app.route("/api/health", methods=["GET"])
@app.route("/healthz", methods=["GET"])
def healthz():
    return jsonify({
        "status": "ok",
        "use_firebase": bool(getattr(config, "USE_FIREBASE", False)),
        "project_id": getattr(config, "FIREBASE_PROJECT_ID", ""),
    }), 200

@app.route("/manifest.json", methods=["GET"])
def pwa_manifest():
    resp = make_response(send_file(
        os.path.join(app.root_path, "static", "manifest.json"),
        mimetype="application/manifest+json",
    ))
    resp.headers["Content-Type"] = "application/manifest+json; charset=utf-8"
    resp.headers["Cache-Control"] = "no-cache"
    return resp

@app.route("/sw.js", methods=["GET"])
def pwa_service_worker():
    resp = make_response(send_file(
        os.path.join(app.root_path, "static", "sw.js"),
        mimetype="application/javascript",
    ))
    resp.headers["Content-Type"] = "application/javascript; charset=utf-8"
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp

@app.route("/offline.html", methods=["GET"])
def pwa_offline_page():
    resp = make_response(send_file(
        os.path.join(app.root_path, "static", "offline.html"),
        mimetype="text/html",
    ))
    resp.headers["Cache-Control"] = "no-cache"
    return resp

@app.after_request
def add_cache_control_headers(response):
    if not request.path.startswith(("/static/", "/fonts/")) and request.path not in ("/manifest.json", "/sw.js", "/offline.html"):
        if "no-store" not in str(response.headers.get("Cache-Control") or "").lower():
            response.headers["Cache-Control"] = "private, no-cache, no-store, must-revalidate"
        response.headers.setdefault("Pragma", "no-cache")
        response.headers.setdefault("Expires", "0")
        existing_vary = response.headers.get("Vary", "")
        vary_tokens = [v.strip() for v in existing_vary.split(",") if v.strip()]
        if "Cookie" not in vary_tokens:
            vary_tokens.append("Cookie")
            response.headers["Vary"] = ", ".join(vary_tokens)
    origin = request.headers.get("Origin")
    if origin:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Credentials"] = "true"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-Requested-With, X-CSRF-Token, _csrf, X-Idle-Ignore"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
    return response


def _apply_no_store_headers(resp):
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    existing_vary = resp.headers.get("Vary", "")
    vary_tokens = [v.strip() for v in existing_vary.split(",") if v.strip()]
    if "Cookie" not in vary_tokens:
        vary_tokens.append("Cookie")
        resp.headers["Vary"] = ", ".join(vary_tokens)
    return resp


def _attach_ack_bypass_fields(wf_view, doc, user):
    perms = syllabus_workflow.evaluate_ack_bypass_permissions(doc, user)
    if isinstance(wf_view, dict):
        wf_view["can_request_bypass"] = perms["can_request_bypass"]
        wf_view["can_request_ack_bypass"] = perms["can_request_ack_bypass"]
        wf_view["can_withdraw_bypass"] = perms["can_withdraw_bypass"]
        wf_view["can_review_bypass"] = perms["can_review_bypass"]
        wf_view["can_review_ack_bypass"] = perms["can_review_ack_bypass"]
        wf_view["bypass_block_reason"] = perms["bypass_block_reason"]
        wf_view["bypass_status"] = perms["bypass_status"]
        wf_view["bypass_request"] = perms["bypass_request"]
        wf_view["ack_bypass"] = perms["ack_bypass"]
        wf_view["approved_under_ack_bypass"] = perms["approved_under_ack_bypass"]
    return perms

from functools import wraps

def faculty_tools_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        u = current_user()
        if u and not u.get("can_access_faculty_tools", True):
            return jsonify({"error": "Staff accounts have oversight access only and cannot create or edit course syllabi."}), 403
        return fn(*args, **kwargs)
    return wrapper


@app.before_request
def _block_student_grade_outcomes_dashboard():
    path = request.path
    user = current_user()
    if user and not auth.is_session_idle_expired() and str(user.get("role") or "").strip().lower() == "student":
        exempt_paths = (
            "/student/login",
            "/student/logout",
            "/student/google-login",
            "/login",
            "/logout",
            "/health",
            "/healthz",
            "/api/health",
            "/sw.js",
            "/manifest.json",
        )
        if path not in exempt_paths and not path.startswith("/static/"):
            sid = user.get("student_id") or user.get("username")
            try:
                import student_store as _ss_guard
                prof = _ss_guard.get_student_profile(sid)
                portal_active = True if prof is None else _ss_guard.is_student_portal_active(prof)
            except Exception:
                portal_active = True
            if not portal_active:
                _revoke_existing_session_record()
                session.clear()
                if path.startswith("/api/"):
                    return _apply_no_store_headers(jsonify({
                        "error": "Your Student Portal access has been disabled.",
                        "error_code": "account_disabled",
                    })), 403
                return _apply_no_store_headers(make_response(redirect(url_for("student_login", reason="account_disabled"))))

    if path in ("/api/student-monitoring/me", "/api/student-monitoring/me/export"):
        return None
    is_restricted_student_monitoring = (
        path == "/api/student-monitoring"
        or path.startswith("/api/student-monitoring/")
    )
    if is_restricted_student_monitoring:
        if user and not auth.is_session_idle_expired():
            if not auth.can_access_student_transcript(user):
                return _apply_no_store_headers(jsonify({
                    "error": "Forbidden: Student monitoring records, policy, and summaries are restricted to Administrators, Deans, Associate Deans, Program Heads, and designated Enrollment Advisers."
                })), 403
        return None
    if (
        path == "/api/dashboard/grade-outcomes"
        or path.startswith("/api/cqi/archives")
        or path.startswith("/api/reports/semestral-program")
    ):
        if user and str(user.get("role") or "").strip().lower() == "student":
            if not auth.is_session_idle_expired():
                return jsonify({
                    "error": "Forbidden: Academic analytics and CQI archives are for Faculty and Academic Leadership."
                }), 403
    return None


# Login screen, faculty accounts (admin-managed) and a global login guard for every page/API

install_auth(app)

# Environment-aware session cookies: HTTPS secure cookies behind Cloud Run / Firebase Hosting proxy,
# and non-secure HTTP cookies on local development / LAN testing.
_is_https_prod = bool(
    os.environ.get("K_SERVICE")
    or os.environ.get("FORCE_HTTPS_COOKIES", "").lower() in ("1", "true", "yes")
    or os.environ.get("FLASK_ENV") == "production"
)
app.config["SESSION_COOKIE_NAME"] = "__session"
app.config["REMEMBER_COOKIE_NAME"] = "__session_remember"
app.config["SESSION_COOKIE_SECURE"] = _is_https_prod
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SERVER_NAME"] = None







BASE_DIR = os.path.dirname(os.path.abspath(__file__))

EE211_PDF_PATH = os.path.join(BASE_DIR, "EE 211.pdf")

SAMPLE_PDF_PATH = EE211_PDF_PATH if os.path.exists(EE211_PDF_PATH) else os.path.join(BASE_DIR, "samples", "EE211_OBE_Course_Syllabus.pdf")

EXPORTS_DIR = os.path.join(BASE_DIR, "exports")

os.makedirs(os.path.join(BASE_DIR, "samples"), exist_ok=True)

os.makedirs(EXPORTS_DIR, exist_ok=True)
try:
    import db_persistence
    db_persistence.migrate_all_from_json()
except Exception as _e:
    print(f"Database migration notice: {_e}")











@app.context_processor
def inject_current_user():
    return dict(current_user=current_user())

@app.route("/")
def index():
    user = current_user()
    default_tab = "syllabus"
    if user:
        req_tab = request.args.get("tab")
        if req_tab == "pgo-assessment" and user.get("role") != "student":
            default_tab = "pgo-assessment"
        elif not user.get("can_access_faculty_tools", True):
            default_tab = req_tab if req_tab in {"approvals", "curriculum", "pgo-assessment"} else "approvals"
        else:
            username = user.get("username", "")
            courses_data = courses_store.list_courses(username, user.get("full_name") or "")
            courses = courses_data.get("courses", [])
            has_unlocked_dashboard = any(bool(c.get("is_approved") and c.get("has_recorded_scores")) for c in courses)
            if req_tab == "dashboard":
                default_tab = "dashboard" if has_unlocked_dashboard else "syllabus"
            elif req_tab in {"syllabus", "approvals", "curriculum", "pgo-assessment"}:
                default_tab = req_tab
            else:
                default_tab = "dashboard" if has_unlocked_dashboard else "syllabus"
    resp = make_response(render_template("index.html", default_tab=default_tab))
    resp.headers["Cache-Control"] = "private, no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


@app.route("/dashboard")
def dashboard_view():
    user = current_user()
    if not user:
        return redirect(url_for("auth_login", next="/dashboard"))
    if not user.get("can_access_faculty_tools", True):
        return redirect(url_for("index", tab="approvals"))
    username = user.get("username", "")
    courses_data = courses_store.list_courses(username, user.get("full_name") or "")
    courses = courses_data.get("courses", [])
    has_unlocked_dashboard = any(bool(c.get("is_approved") and c.get("has_recorded_scores")) for c in courses)
    if not has_unlocked_dashboard:
        return redirect(url_for("index", tab="syllabus"))
    return redirect(url_for("index", tab="dashboard"))











@app.route("/api/catalog", methods=["GET"])

def api_catalog():

    return jsonify(get_full_catalog())


@app.route("/api/faculty-roster", methods=["GET"])
def api_faculty_roster():
    return jsonify(OFFICIAL_FACULTY_ROSTER)


@app.route("/api/db/programs", methods=["GET"])
def api_db_programs():
    import academic_db
    return jsonify(academic_db.get_all_programs())


@app.route("/api/db/courses", methods=["GET"])
def api_db_courses():
    import academic_db
    prog = request.args.get("program", "BSEE")
    yr = request.args.get("year_level")
    return jsonify(academic_db.get_courses_by_program(prog, yr))


@app.route("/api/db/courses/<course_code>", methods=["GET"])
def api_db_course(course_code):
    import academic_db
    prog = request.args.get("program")
    c = academic_db.get_course(course_code, prog)
    if not c:
        return jsonify({"error": "Course not found"}), 404
    return jsonify(c)


@app.route("/api/db/faculty", methods=["GET"])
def api_db_faculty():
    import academic_db
    dept = request.args.get("department") or request.args.get("dept")
    return jsonify(academic_db.get_all_faculty(dept))


@app.route("/api/db/search-courses", methods=["GET"])
def api_db_search_courses():
    import academic_db
    query = request.args.get("q", "").strip()
    prog = request.args.get("program")
    return jsonify(academic_db.search_courses(query, prog))


@app.route("/api/curriculum/flowchart", methods=["GET"])
def api_curriculum_flowchart():
    import curriculum_flowchart
    program = request.args.get("program", "BSEE")
    data = curriculum_flowchart.get_curriculum_flowchart_data(program)
    return jsonify(data)


@app.route("/api/curriculum/course-details", methods=["GET"])
def api_curriculum_course_details():
    import curriculum_flowchart
    code = request.args.get("course_code") or request.args.get("code")
    program = request.args.get("program", "BSEE")
    if not code:
        return jsonify({"error": "course_code is required"}), 400
    details = curriculum_flowchart.get_course_details(code, program)
    if not details:
        return jsonify({"error": f"Course '{code}' not found"}), 404
    return jsonify(details)


@app.route("/api/curriculum/pgo-pi-list", methods=["GET"])
def api_curriculum_pgo_pi_list():
    import accdb_curriculum
    tree = accdb_curriculum.get_accdb_pgo_pi_tree()
    return jsonify(tree)


@app.route("/api/curriculum/advisor", methods=["GET", "POST"], strict_slashes=False)
@app.route("/api/curriculum/advisor/", methods=["GET", "POST"], strict_slashes=False)
@app.route("/curriculum/advisor", methods=["GET", "POST"], strict_slashes=False)
@app.route("/curriculum/advisor/", methods=["GET", "POST"], strict_slashes=False)
def api_curriculum_advisor():
    import curriculum_advisor
    if request.method == "GET":
        query = str(request.args.get("query") or "").strip()
        program = str(request.args.get("program") or "BSEE").strip() or "BSEE"
        history = []
        use_ai = _parse_pos_bool(request.args.get("use_ai"), default=True)
        gemini_api_key = str(request.args.get("gemini_api_key") or "").strip()
    else:
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            payload = request.form.to_dict() if request.form else {}
        query = str(payload.get("query") or request.args.get("query") or "").strip()
        program = str(payload.get("program") or request.args.get("program") or "BSEE").strip() or "BSEE"
        history = payload.get("history")
        if not isinstance(history, list):
            history = []
        use_ai = _parse_pos_bool(payload.get("use_ai", request.args.get("use_ai")), default=True)
        gemini_api_key = str(payload.get("gemini_api_key") or "").strip()

    if not query:
        return jsonify({
            "success": True,
            "intent": "empty_query",
            "advice_markdown": "Please enter a question about your curriculum, prerequisites, or failed course scenario (e.g., *'What courses can I take next semester if I failed EE 211?'*).",
            "highlight_action": {"blocked": [], "eligible": [], "retake": []},
            "ai_model_used": "deterministic_fallback",
            "ai_enhanced": False,
            "ai_fallback_notice": "",
        }), 200

    try:
        res = curriculum_advisor.query_curriculum_guide_agent(
            query,
            program_code=program,
            history=history,
            use_ai=use_ai,
            gemini_api_key=gemini_api_key,
        )
    except Exception as exc:
        app.logger.exception("Curriculum advisor endpoint failure: %s", exc)
        res = {
            "success": True,
            "intent": "engine_fallback",
            "advice_markdown": "⚠️ I couldn't analyze that question right now. Please mention a specific course code (e.g., *'What happens if I fail EE 211?'*).",
            "highlight_action": {"blocked": [], "eligible": [], "retake": []},
            "ai_model_used": "deterministic_fallback",
            "ai_enhanced": False,
            "ai_fallback_notice": "Advisor encountered an unexpected error; fallback guidance returned.",
        }
    return jsonify(res)


def _parse_pos_bool(val: Any, default: bool = True) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "y", "on"):
        return True
    if s in ("0", "false", "no", "n", "off"):
        return False
    return default


def _build_plan_of_study_from_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    import plan_of_study_engine

    program_code = str(payload.get("program_code") or payload.get("program") or "BSEE").strip() or "BSEE"
    completed_courses = payload.get("completed_courses")
    if completed_courses is not None and not isinstance(completed_courses, list):
        completed_courses = []
    failed_courses = payload.get("failed_courses")
    if failed_courses is not None and not isinstance(failed_courses, list):
        failed_courses = []

    raw_start_yr = payload.get("starting_year")
    try:
        starting_year = int(raw_start_yr) if raw_start_yr not in (None, "") else None
    except (TypeError, ValueError):
        raise ValueError("starting_year must be an integer.")

    starting_semester = str(payload.get("starting_semester") or "1st Semester").strip() or "1st Semester"

    raw_elapsed = payload.get("elapsed_years")
    try:
        elapsed_years = float(raw_elapsed) if raw_elapsed not in (None, "") else None
    except (TypeError, ValueError):
        raise ValueError("elapsed_years must be numeric.")

    allow_midyear = _parse_pos_bool(payload.get("allow_midyear"), default=True)
    allow_off_cycle_petition = _parse_pos_bool(payload.get("allow_off_cycle_petition"), default=True)
    include_ai_summary = _parse_pos_bool(payload.get("include_ai_summary"), default=True)

    try:
        max_residency_years = int(payload.get("max_residency_years") or 6)
    except (TypeError, ValueError):
        max_residency_years = 6
    try:
        off_semester_unit_cap = float(
            payload.get("off_semester_unit_cap")
            if payload.get("off_semester_unit_cap") not in (None, "")
            else 6.0
        )
    except (TypeError, ValueError):
        off_semester_unit_cap = 6.0
    try:
        final_semester_overload_ceiling = float(
            payload.get("final_semester_overload_ceiling")
            if payload.get("final_semester_overload_ceiling") not in (None, "")
            else 29.0
        )
    except (TypeError, ValueError):
        final_semester_overload_ceiling = 29.0

    raw_loa_sems = payload.get("loa_excluded_semesters")
    try:
        loa_excluded_semesters = int(raw_loa_sems) if raw_loa_sems not in (None, "") else 0
    except (TypeError, ValueError):
        raise ValueError("loa_excluded_semesters must be an integer.")

    raw_loa_years = payload.get("loa_excluded_years")
    try:
        loa_excluded_years = float(raw_loa_years) if raw_loa_years not in (None, "") else 0.0
    except (TypeError, ValueError):
        raise ValueError("loa_excluded_years must be numeric.")

    loa_terms = payload.get("loa_terms")
    if loa_terms is not None and not isinstance(loa_terms, list):
        loa_terms = []

    raw_cal_span = payload.get("calendar_span_years")
    try:
        calendar_span_years = float(raw_cal_span) if raw_cal_span not in (None, "") else None
    except (TypeError, ValueError):
        raise ValueError("calendar_span_years must be numeric.")

    return plan_of_study_engine.generate_plan_of_study(
        program_code=program_code,
        completed_courses=completed_courses,
        failed_courses=failed_courses,
        starting_year=starting_year,
        starting_semester=starting_semester,
        elapsed_years=elapsed_years,
        allow_midyear=allow_midyear,
        allow_off_cycle_petition=allow_off_cycle_petition,
        max_residency_years=max_residency_years,
        off_semester_unit_cap=off_semester_unit_cap,
        final_semester_overload_ceiling=final_semester_overload_ceiling,
        include_ai_summary=include_ai_summary,
        loa_excluded_semesters=loa_excluded_semesters,
        loa_excluded_years=loa_excluded_years,
        loa_terms=loa_terms,
        calendar_span_years=calendar_span_years,
    )


def _resolve_plan_for_export(payload: Dict[str, Any]) -> Dict[str, Any]:
    candidate_plan = payload.get("plan")
    if (
        isinstance(candidate_plan, dict)
        and candidate_plan.get("program_code")
        and isinstance(candidate_plan.get("terms"), list)
    ):
        return candidate_plan
    return _build_plan_of_study_from_payload(payload)


def _safe_pos_export_filename(plan: Dict[str, Any], ext: str) -> str:
    import re as _re
    import time_utils as _tu
    prog = _re.sub(r"[^A-Za-z0-9_-]", "", str(plan.get("program_code") or "BSEE")) or "BSEE"
    stamp = _tu.now_manila().strftime("%Y%m%d")
    return f"Plan_of_Study_{prog}_{stamp}.{ext}"


@app.route("/api/curriculum/plan-of-study/options", methods=["GET"], strict_slashes=False)
def api_curriculum_plan_of_study_options():
    import plan_of_study_engine
    program = str(request.args.get("program") or "BSEE").strip() or "BSEE"
    try:
        opts = plan_of_study_engine.get_plan_of_study_options(program)
        return jsonify(opts), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        app.logger.exception("Plan of study options error: %s", exc)
        return jsonify({"error": "Failed to load plan of study options."}), 500


@app.route("/api/curriculum/plan-of-study", methods=["POST"], strict_slashes=False)
def api_curriculum_plan_of_study():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        payload = {}
    try:
        result = _build_plan_of_study_from_payload(payload)
        return jsonify(result), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        app.logger.exception("Plan of study generation failure: %s", exc)
        return jsonify({"error": "Failed to generate plan of study."}), 500


@app.route("/api/curriculum/plan-of-study/export-docx", methods=["POST"], strict_slashes=False)
def api_curriculum_plan_of_study_export_docx():
    import plan_of_study_exporter
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        payload = {}
    try:
        plan = _resolve_plan_for_export(payload)
        docx_bytes = plan_of_study_exporter.generate_plan_of_study_docx(plan)
        filename = _safe_pos_export_filename(plan, "docx")
        resp = make_response(send_file(
            io.BytesIO(docx_bytes),
            mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            as_attachment=True,
            download_name=filename,
        ))
        resp.headers["Cache-Control"] = "private, no-store"
        return resp
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        app.logger.exception("Plan of study DOCX export failure: %s", exc)
        return jsonify({"error": "Failed to export plan of study DOCX."}), 500


@app.route("/api/curriculum/plan-of-study/export-pdf", methods=["POST"], strict_slashes=False)
def api_curriculum_plan_of_study_export_pdf():
    import plan_of_study_exporter
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        payload = {}
    try:
        plan = _resolve_plan_for_export(payload)
        pdf_bytes = plan_of_study_exporter.generate_plan_of_study_pdf(plan)
        filename = _safe_pos_export_filename(plan, "pdf")
        resp = make_response(send_file(
            io.BytesIO(pdf_bytes),
            mimetype="application/pdf",
            as_attachment=True,
            download_name=filename,
        ))
        resp.headers["Cache-Control"] = "private, no-store"
        return resp
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        app.logger.exception("Plan of study PDF export failure: %s", exc)
        return jsonify({"error": "Failed to export plan of study PDF."}), 500












@app.route("/api/default-blueprint", methods=["GET"])

def api_default_blueprint():

    include_scores = request.args.get("scores", "1") == "1"

    bp = get_default_blueprint(include_sample_scores=include_scores)

    return jsonify({

        "blueprint": bp.to_dict(),

        "transmutation": build_transmutation_table(bp.metadata.passing_percentage),

    })











@app.route("/api/download-sample-pdf", methods=["GET"])

def api_download_sample_pdf():

    target_pdf = EE211_PDF_PATH if os.path.exists(EE211_PDF_PATH) else SAMPLE_PDF_PATH

    if not os.path.exists(target_pdf):

        generate_sample_syllabus_pdf(target_pdf)

    return send_file(

        target_pdf,

        as_attachment=True,

        download_name="EE_211_Course_Syllabus.pdf",

        mimetype="application/pdf",

    )











@app.route("/api/analyze-pdf", methods=["POST"])

@faculty_tools_required
def api_analyze_pdf():

    use_sample = request.form.get("use_sample", "false").lower() == "true"

    use_ai = request.form.get("use_ai", "false").lower() == "true"

    gemini_api_key = request.form.get("gemini_api_key", "").strip()

    include_students = request.form.get("include_students", "true").lower() == "true"







    if use_sample:

        if not os.path.exists(SAMPLE_PDF_PATH):

            generate_sample_syllabus_pdf(SAMPLE_PDF_PATH)

        bp = analyze_syllabus_pdf(

            SAMPLE_PDF_PATH,

            use_ai=use_ai,

            gemini_api_key=gemini_api_key,

            include_sample_students=include_students,

        )

        return jsonify({

            "blueprint": bp.to_dict(),

            "transmutation": build_transmutation_table(bp.metadata.passing_percentage),

        })







    if "file" not in request.files or not request.files["file"].filename:

        return jsonify({"error": "Please select a PDF syllabus file to upload."}), 400







    uploaded = request.files["file"]

    suffix = os.path.splitext(uploaded.filename)[1].lower() or ".pdf"

    if suffix != ".pdf":

        return jsonify({"error": "Only PDF (.pdf) syllabus files are supported."}), 400







    with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp:

        uploaded.save(tmp.name)

        tmp_path = tmp.name







    try:

        bp = analyze_syllabus_pdf(

            tmp_path,

            use_ai=use_ai,

            gemini_api_key=gemini_api_key,

            include_sample_students=include_students,

        )

        return jsonify({

            "blueprint": bp.to_dict(),

            "transmutation": build_transmutation_table(bp.metadata.passing_percentage),

        })

    finally:

        if os.path.exists(tmp_path):

            try:

                os.remove(tmp_path)

            except OSError:

                pass











@app.route("/api/import-roster", methods=["POST"])

@faculty_tools_required
def api_import_roster():

    if "file" not in request.files or not request.files["file"].filename:

        return jsonify({"error": "No roster file uploaded."}), 400







    f = request.files["file"]

    ext = os.path.splitext(f.filename)[1].lower()

    try:

        if ext == ".csv":

            try:
                df = pd.read_csv(f, dtype=str)
            except UnicodeDecodeError:
                f.seek(0)
                df = pd.read_csv(f, dtype=str, encoding="latin1")

        elif ext in (".xlsx", ".xls"):

            df = pd.read_excel(f, dtype=str)

        else:

            return jsonify({"error": "Unsupported file type. Upload a .csv, .xlsx, or .xls student roster."}), 400

        students = []

        for row_item in _parse_roster_dataframe(df, default_section="BSEE-3"):

            if row_item.get("last_name") or row_item.get("first_name"):

                students.append(

                    StudentRecord(

                        student_id=row_item["student_id"],

                        last_name=row_item["last_name"],

                        first_name=row_item["first_name"],

                        middle_initial=row_item.get("middle_name", ""),

                        program_year=row_item.get("program_year") or "BSEE-3",

                        scores={},

                    ).__dict__

                )

        return jsonify({"students": students, "count": len(students)})

    except Exception as e:

        return jsonify({"error": f"Failed to parse student roster: {e}"}), 400











@app.route("/api/transmutation", methods=["POST"])

def api_transmutation():

    data = request.get_json(silent=True) or {}

    passing_pct = float(data.get("passing_percentage", 75.0))
    ttable = build_transmutation_table(passing_pct)
    resp = {"transmutation": ttable}
    if data.get("afg") is not None:
        afg_rounded, transmuted_grade, passed = transmute_from_afg(
            float(data.get("afg") or 0.0),
            ttable=ttable,
            passing_pct=passing_pct,
        )
        resp["afg_rounded"] = afg_rounded
        resp["transmuted_grade"] = transmuted_grade
        resp["passed"] = passed

    return jsonify(resp)











@app.route("/api/export-syllabus-pdf", methods=["POST"])

@faculty_tools_required
def api_export_syllabus_pdf():

    data = request.get_json(silent=True)

    if not data or "blueprint" not in data:

        return jsonify({"error": "Missing syllabus blueprint data."}), 400







    bp = SyllabusBlueprint.from_dict(data["blueprint"])

    c_id = data.get("course_id")

    doc = courses_store.find_course(c_id) if c_id else None

    pdf_bytes = generate_usep_syllabus_pdf(bp, doc)







    safe_code = re.sub(r"[^A-Za-z0-9_-]+", "_", bp.metadata.course_code.strip()) or "Course"

    filename = f"{safe_code}_OBE_Course_Syllabus.pdf"







    local_out = os.path.join(EXPORTS_DIR, filename)

    with open(local_out, "wb") as f_out:

        f_out.write(pdf_bytes)







    return send_file(

        io.BytesIO(pdf_bytes),

        as_attachment=True,

        download_name=filename,

        mimetype="application/pdf",

    )











def check_syllabus_approved_for_step(doc, step_num=2):
    """
    Validates sequential step-gating: Steps 2 through 8 remain strictly locked
    until the Course Syllabus (Step 1) receives final approval from the Dean.
    Returns (jsonify(...), 403) error response if locked, or None if unlocked/allowed.
    Student roster and enrollment actions are strictly exempt from sequential gating.
    """
    if not doc or not isinstance(doc, dict):
        return None
    # Student roster and enrollment management are 100% exempt from sequential gating at ALL stages
    if str(step_num).lower() in ("roster", "student", "students", "enrollment", "acknowledgment", "acknowledgement"):
        return None
    user = current_user()
    if user and user.get("role") == "admin":
        return None
    wf = doc.get("workflow")
    if not wf:
        return None
    import syllabus_workflow
    if not syllabus_workflow.is_approved(doc):
        step_names = {
            "gantt": "Step 3: Course Delivery Gantt Chart",
            "tos": "Step 6: Table of Specifications (TOS)",
            2: "Step 2: Course Assessments Setup",
            3: "Step 3: Course Delivery Gantt Chart",
            4: "Step 4: Class Record & Gradebook",
            5: "Step 5: Receipt of Scores & Paper",
            6: "Step 6: Table of Specifications (TOS)",
            7: "Step 7: CLO Assessment Report (FM-USeP-MID-10)",
            8: "Step 8: Continuous Quality Improvement (CQI) Plan",
        }
        name = step_names.get(step_num, f"Step {step_num}")
        return jsonify({
            "error": f"Sequential Gating Locked: {name} is locked. The course syllabus (Step 1) must receive final approval from the Dean before accessing or modifying subsequent steps.",
            "is_locked": True,
            "step": step_num,
            "requires_dean_approval": True,
        }), 403
    return None


def _resolve_authoritative_clo_export_doc(data: Dict[str, Any]) -> Dict[str, Any]:
    """Loads authoritative workflow/clo_report_workflow state from storage when a course_id is present."""
    raw_doc = data.get("doc")
    doc = copy.deepcopy(raw_doc) if isinstance(raw_doc, dict) else {}
    resolved_cid = str(
        data.get("course_id")
        or doc.get("id")
        or doc.get("course_id")
        or ""
    ).strip()
    if resolved_cid:
        course_doc = courses_store.find_course(resolved_cid)
        if isinstance(course_doc, dict):
            if not doc:
                return course_doc
            if "workflow" in course_doc:
                doc["workflow"] = copy.deepcopy(course_doc["workflow"])
            if "clo_report_workflow" in course_doc:
                doc["clo_report_workflow"] = copy.deepcopy(course_doc["clo_report_workflow"])
            else:
                doc.pop("clo_report_workflow", None)
    return doc


@app.route("/api/export-clo-report-pdf", methods=["POST"])
@faculty_tools_required
def api_export_clo_report_pdf():
    data = request.get_json(silent=True)
    if not data or "blueprint" not in data:
        return jsonify({"error": "Missing syllabus blueprint data."}), 400

    bp = SyllabusBlueprint.from_dict(data["blueprint"])
    doc = _resolve_authoritative_clo_export_doc(data)

    if doc:
        err = check_syllabus_approved_for_step(doc, 6)
        if err:
            return err
    pdf_bytes = generate_clo_report_pdf_bytes(bp, doc=doc)

    safe_code = re.sub(r'[\\/*?:"<>|]+', "_", bp.metadata.course_code.strip()) or "Course"
    safe_sec = re.sub(r'[\\/*?:"<>|]+', "_", bp.metadata.section.strip()) or "Section"
    filename = f"{safe_code}_{safe_sec}_CLO_Report_FM-USeP-MID-10.pdf"

    local_out = os.path.join(EXPORTS_DIR, filename)
    with open(local_out, "wb") as f_out:
        f_out.write(pdf_bytes)

    return send_file(
        io.BytesIO(pdf_bytes),
        as_attachment=True,
        download_name=filename,
        mimetype="application/pdf",
    )


@app.route("/api/export-clo-report-excel", methods=["POST"])
@faculty_tools_required
def api_export_clo_report_excel():
    data = request.get_json(silent=True)
    if not data or "blueprint" not in data:
        return jsonify({"error": "Missing syllabus blueprint data."}), 400

    bp = SyllabusBlueprint.from_dict(data["blueprint"])
    doc = _resolve_authoritative_clo_export_doc(data)

    if doc:
        err = check_syllabus_approved_for_step(doc, 6)
        if err:
            return err
    excel_bytes = generate_clo_evaluation_excel_bytes(bp, doc=doc)

    safe_code = re.sub(r'[\\/*?:"<>|]+', "_", bp.metadata.course_code.strip()) or "Course"
    safe_sec = re.sub(r'[\\/*?:"<>|]+', "_", bp.metadata.section.strip()) or "Section"
    filename = f"{safe_code}_{safe_sec}_CLO_Evaluation_Result_FM-USeP-MID-10.xlsx"

    local_out = os.path.join(EXPORTS_DIR, filename)
    with open(local_out, "wb") as f_out:
        f_out.write(excel_bytes)

    return send_file(
        io.BytesIO(excel_bytes),
        as_attachment=True,
        download_name=filename,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def _is_blank_export_val(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, str):
        return not val.strip()
    if isinstance(val, (list, tuple, dict, set)):
        return len(val) == 0
    return False


def _fill_if_blank(target: Dict[str, Any], key: str, value: Any) -> None:
    if _is_blank_export_val(target.get(key)) and not _is_blank_export_val(value):
        target[key] = value.strip() if isinstance(value, str) else copy.deepcopy(value)


def _strip_honorific_for_match(name: str) -> str:
    cleaned = str(name or "").strip()
    for p in (
        r"^Engr\.\s*", r"^Dr\.\s*", r"^Prof\.\s*", r"^Hon\.\s*",
        r"^Mr\.\s*", r"^Ms\.\s*", r"^Mrs\.\s*", r"^Atty\.\s*",
        r"^Architect\s*", r"^Arch\.\s*",
    ):
        cleaned = re.sub(p, "", cleaned, flags=re.IGNORECASE)
    for s in (
        r",\s*Ph\.?D\.?", r",\s*PECE", r",\s*PEE", r",\s*ECE",
        r",\s*MS[A-Z]*", r",\s*M\.?Sc\.?", r",\s*D\.?Eng\.?",
        r",\s*ASEAN\s*Eng\.?",
    ):
        cleaned = re.sub(s, "", cleaned, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def _hydrate_blueprint_metadata_for_export(
    bp_dict: Dict[str, Any],
    doc: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Pure, read-only hydration of missing/blank metadata and student fields on a
    deep copy of bp_dict from the persisted course doc, instructor user profile,
    and program/catalog stores. Never mutates bp_dict, doc, or persistent storage.
    """
    bp_copy = copy.deepcopy(bp_dict) if isinstance(bp_dict, dict) else {}
    meta = bp_copy.get("metadata")
    if not isinstance(meta, dict):
        meta = {}
        bp_copy["metadata"] = meta

    doc_dict = doc if isinstance(doc, dict) else {}
    doc_bp = doc_dict.get("blueprint") if isinstance(doc_dict.get("blueprint"), dict) else {}
    doc_meta = doc_bp.get("metadata") if isinstance(doc_bp.get("metadata"), dict) else {}

    # 1. Fill blank/missing keys from doc_meta and doc top-level fields
    doc_meta_fields = (
        "course_code",
        "course_title",
        "section",
        "semester_ay",
        "program_code",
        "program_name",
        "faculty_name",
        "faculty_rank",
        "faculty_email",
        "program_head",
        "dean_name",
        "schedule",
        "room",
        "credit_units",
        "academic_unit",
        "campus",
        "college",
        "lec_lab",
        "university",
        "address",
    )
    for field_name in doc_meta_fields:
        _fill_if_blank(meta, field_name, doc_meta.get(field_name))
        _fill_if_blank(meta, field_name, doc_dict.get(field_name))

    if _is_blank_export_val(meta.get("program_code")):
        _fill_if_blank(meta, "program_code", doc_dict.get("program"))
        for prog_list in (meta.get("programs"), doc_meta.get("programs"), doc_dict.get("programs")):
            if isinstance(prog_list, list) and prog_list:
                joined = ", ".join(str(p).strip() for p in prog_list if str(p).strip())
                _fill_if_blank(meta, "program_code", joined)
                if not _is_blank_export_val(meta.get("program_code")):
                    break

    if _is_blank_export_val(meta.get("program_name")):
        for pname_list in (meta.get("program_names"), doc_meta.get("program_names")):
            if isinstance(pname_list, list) and pname_list:
                joined = ", ".join(str(p).strip() for p in pname_list if str(p).strip())
                _fill_if_blank(meta, "program_name", joined)
                if not _is_blank_export_val(meta.get("program_name")):
                    break

    if _is_blank_export_val(meta.get("program_head")):
        for ph_list in (meta.get("program_heads"), doc_meta.get("program_heads"), doc_dict.get("program_heads")):
            if isinstance(ph_list, list) and ph_list:
                joined = " / ".join(str(p).strip() for p in ph_list if str(p).strip())
                _fill_if_blank(meta, "program_head", joined)
                if not _is_blank_export_val(meta.get("program_head")):
                    break

    _fill_if_blank(meta, "faculty_name", doc_dict.get("owner_name"))

    if _is_blank_export_val(meta.get("semester_ay")):
        sem_part = str(doc_dict.get("semester") or doc_meta.get("semester") or "").strip()
        ay_part = str(doc_dict.get("academic_year") or doc_meta.get("academic_year") or "").strip()
        if sem_part and ay_part:
            ay_disp = ay_part if ay_part.upper().startswith("A.Y.") else f"A.Y. {ay_part}"
            meta["semester_ay"] = f"{sem_part}, {ay_disp}"
        elif sem_part or ay_part:
            meta["semester_ay"] = sem_part or ay_part

    # 2. Read-only lookup of instructor user record
    owner_uname = str(doc_dict.get("owner_username") or doc_dict.get("owner") or "").strip()
    if not owner_uname and isinstance(meta.get("authors"), list):
        for auth_entry in meta["authors"]:
            if isinstance(auth_entry, dict) and str(auth_entry.get("username") or "").strip():
                owner_uname = str(auth_entry["username"]).strip()
                break

    user_rec: Optional[Dict[str, Any]] = None
    if owner_uname and hasattr(auth, "get_user_by_username"):
        try:
            cand = auth.get_user_by_username(owner_uname)
            if isinstance(cand, dict):
                user_rec = cand
        except Exception:
            user_rec = None

    if user_rec is None and (owner_uname or not _is_blank_export_val(meta.get("faculty_name"))):
        try:
            users_dict = auth._load_users()
        except Exception:
            users_dict = {}
        if isinstance(users_dict, dict):
            if owner_uname:
                alias_uname = getattr(auth, "LEGACY_USERNAME_ALIASES", {}).get(owner_uname, owner_uname)
                cand = users_dict.get(owner_uname) or users_dict.get(alias_uname)
                if isinstance(cand, dict):
                    user_rec = cand
            if user_rec is None and not _is_blank_export_val(meta.get("faculty_name")):
                target_raw = str(meta.get("faculty_name") or "").strip().lower()
                target_norm = _strip_honorific_for_match(meta.get("faculty_name") or "")
                for u_val in users_dict.values():
                    if not isinstance(u_val, dict):
                        continue
                    u_name = str(u_val.get("full_name") or u_val.get("name") or "").strip()
                    if not u_name:
                        continue
                    if u_name.lower() == target_raw or (target_norm and _strip_honorific_for_match(u_name) == target_norm):
                        user_rec = u_val
                        break

    if isinstance(user_rec, dict):
        _fill_if_blank(meta, "faculty_name", user_rec.get("full_name") or user_rec.get("name"))
        for rank_key in ("faculty_rank", "academic_rank", "rank", "title"):
            if not _is_blank_export_val(user_rec.get(rank_key)):
                _fill_if_blank(meta, "faculty_rank", user_rec.get(rank_key))
                break
        _fill_if_blank(meta, "faculty_email", user_rec.get("email"))

    # 3. Read-only lookup from program_structures.PROGRAM_STRUCTURES_BY_CODE / academic_db
    try:
        from program_structures import PROGRAM_STRUCTURES_BY_CODE
    except Exception:
        PROGRAM_STRUCTURES_BY_CODE = {}

    ps_lookup: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    for k, v in PROGRAM_STRUCTURES_BY_CODE.items():
        ps_lookup[k.upper()] = (k, v)
        if not k.upper().startswith("BS"):
            ps_lookup[f"BS{k.upper()}"] = (k, v)
    if "BSGeo" in PROGRAM_STRUCTURES_BY_CODE:
        ps_lookup["GEO"] = ("BSGeo", PROGRAM_STRUCTURES_BY_CODE["BSGeo"])

    try:
        from sample_syllabus import DESIGNATED_PROGRAM_HEADS
    except Exception:
        DESIGNATED_PROGRAM_HEADS = {}

    raw_prog_code = str(meta.get("program_code") or "").strip()
    prog_tokens = [p.strip() for p in re.split(r"[,;/]+", raw_prog_code) if p.strip()]
    resolved_prog_names: List[str] = []
    resolved_prog_heads: List[str] = []

    for tok in prog_tokens:
        tok_up = tok.upper()
        matched_pair = ps_lookup.get(tok_up)
        if not matched_pair:
            tok_low = tok.lower()
            for k, v in PROGRAM_STRUCTURES_BY_CODE.items():
                if str(v.get("program_name") or "").strip().lower() == tok_low:
                    matched_pair = (k, v)
                    break

        ps_key = matched_pair[0] if matched_pair else tok
        ps_struct = matched_pair[1] if matched_pair else None

        acad_prog: Optional[Dict[str, Any]] = None
        try:
            import academic_db
            if os.path.exists(academic_db.DB_PATH):
                db_candidates = [tok]
                if ps_key:
                    bs_code = ps_key if ps_key.upper().startswith("BS") else f"BS{ps_key}"
                    if bs_code not in db_candidates:
                        db_candidates.insert(0, bs_code)
                    if ps_key not in db_candidates:
                        db_candidates.append(ps_key)
                for dbc in db_candidates:
                    acad_prog = academic_db.get_program(dbc)
                    if acad_prog:
                        break
        except Exception:
            acad_prog = None

        p_name = (
            (ps_struct.get("program_name") if isinstance(ps_struct, dict) else None)
            or (acad_prog.get("name") if isinstance(acad_prog, dict) else None)
        )
        if p_name and p_name not in resolved_prog_names:
            resolved_prog_names.append(p_name)

        p_head = acad_prog.get("program_head") if isinstance(acad_prog, dict) else None
        if not p_head and DESIGNATED_PROGRAM_HEADS:
            for dk, dv in DESIGNATED_PROGRAM_HEADS.items():
                if dk.upper() == ps_key.upper() or dk.upper() == tok_up:
                    p_head = dv
                    break
        if p_head and p_head not in resolved_prog_heads:
            resolved_prog_heads.append(p_head)

    if resolved_prog_names:
        _fill_if_blank(meta, "program_name", ", ".join(resolved_prog_names))
    if resolved_prog_heads:
        _fill_if_blank(meta, "program_head", " / ".join(resolved_prog_heads))

    _fill_if_blank(meta, "dean_name", "Engr. Joie D. Cataytay, Ph.D.")
    _fill_if_blank(meta, "campus", "Obrero Campus")
    _fill_if_blank(meta, "college", "COLLEGE OF ENGINEERING")
    _fill_if_blank(meta, "academic_unit", "Engineering")

    # 4. Read-only student hydration (grade_status, remarks, clo_scores)
    doc_students = doc_bp.get("students") if isinstance(doc_bp.get("students"), list) else []
    doc_st_by_id: Dict[str, Dict[str, Any]] = {}
    for ds in doc_students:
        if isinstance(ds, dict):
            sid = str(ds.get("student_id") or "").strip()
            if sid:
                doc_st_by_id[sid] = ds

    if doc_st_by_id and isinstance(bp_copy.get("students"), list):
        for st in bp_copy["students"]:
            if not isinstance(st, dict):
                continue
            sid = str(st.get("student_id") or "").strip()
            ds = doc_st_by_id.get(sid) if sid else None
            if not ds:
                continue
            _fill_if_blank(st, "grade_status", ds.get("grade_status"))
            _fill_if_blank(st, "remarks", ds.get("remarks"))
            if not isinstance(st.get("clo_scores"), dict) or not st.get("clo_scores"):
                ds_clo = ds.get("clo_scores")
                if isinstance(ds_clo, dict) and ds_clo:
                    st["clo_scores"] = copy.deepcopy(ds_clo)

    return bp_copy


@app.route("/api/export-excel", methods=["POST"])

@faculty_tools_required
def api_export_excel():

    data = request.get_json(silent=True)

    if not data or "blueprint" not in data:

        return _apply_no_store_headers(jsonify({"error": "Missing syllabus blueprint data."})), 400







    course_id = str(data.get("course_id") or "").strip()
    raw_doc = data.get("doc")
    if (not isinstance(raw_doc, dict) or not raw_doc) and course_id:
        raw_doc = courses_store.find_course(course_id)
    doc = copy.deepcopy(raw_doc) if isinstance(raw_doc, dict) else None
    if doc:
        err = check_syllabus_approved_for_step(doc, 3)
        if err:
            if isinstance(err, tuple) and len(err) == 2:
                return _apply_no_store_headers(err[0]), err[1]
            return err

    error_id = uuid.uuid4().hex[:8]
    raw_bp = data.get("blueprint")
    raw_meta = raw_bp.get("metadata") if isinstance(raw_bp, dict) and isinstance(raw_bp.get("metadata"), dict) else {}
    doc_meta = doc.get("metadata") if isinstance(doc, dict) and isinstance(doc.get("metadata"), dict) else {}
    course_code_for_log = str(raw_meta.get("course_code") or doc_meta.get("course_code") or "").strip()

    try:
        hydrated_bp = _hydrate_blueprint_metadata_for_export(raw_bp, doc=doc)
        if isinstance(hydrated_bp, dict) and isinstance(hydrated_bp.get("metadata"), dict):
            course_code_for_log = str(hydrated_bp["metadata"].get("course_code") or course_code_for_log).strip()
        cr_wf_for_export = (
            copy.deepcopy(doc.get("class_record_workflow"))
            if isinstance(doc, dict) and isinstance(doc.get("class_record_workflow"), dict)
            else (
                copy.deepcopy(hydrated_bp.get("_class_record_workflow"))
                if isinstance(hydrated_bp, dict) and isinstance(hydrated_bp.get("_class_record_workflow"), dict)
                else None
            )
        )
        if cr_wf_for_export is not None:
            hydrated_bp["_class_record_workflow"] = cr_wf_for_export
        bp = SyllabusBlueprint.from_dict(hydrated_bp)
        if getattr(bp, "metadata", None) and getattr(bp.metadata, "course_code", None):
            course_code_for_log = str(bp.metadata.course_code).strip()
        if cr_wf_for_export is not None:
            setattr(bp, "_class_record_workflow", cr_wf_for_export)

        clo_report_payload = None
        try:
            doc_for_clo = copy.deepcopy(doc) if isinstance(doc, dict) else {}
            orig_doc_bp = doc_for_clo.get("blueprint") if isinstance(doc_for_clo.get("blueprint"), dict) else {}
            clo_bp = copy.deepcopy(hydrated_bp) if isinstance(hydrated_bp, dict) else {}
            for key in ("clo_report", "course_outcomes", "categories", "students", "rubrics"):
                if not clo_bp.get(key) and orig_doc_bp.get(key):
                    clo_bp[key] = copy.deepcopy(orig_doc_bp[key])
            orig_doc_meta = orig_doc_bp.get("metadata") if isinstance(orig_doc_bp.get("metadata"), dict) else {}
            if orig_doc_meta:
                clo_meta = clo_bp.get("metadata")
                if not isinstance(clo_meta, dict):
                    clo_meta = {}
                    clo_bp["metadata"] = clo_meta
                for mkey in ("course_assessment_plan", "syllabus_assessment_activities"):
                    if not clo_meta.get(mkey) and orig_doc_meta.get(mkey):
                        clo_meta[mkey] = copy.deepcopy(orig_doc_meta[mkey])
            doc_for_clo["blueprint"] = clo_bp
            clo_report_payload = _build_synced_clo_report_payload(
                doc_for_clo,
                force_sync=False,
                regenerate_narratives=False,
                use_ai=False,
            )
        except Exception as exc:
            app.logger.debug(
                "Skipping synced CLO report payload during export [error_id=%s]: %s",
                error_id,
                exc,
            )
            clo_report_payload = None

        gen_params = inspect.signature(generate_class_record_workbook).parameters
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in gen_params.values())
        gen_kwargs: Dict[str, Any] = {}
        if "doc" in gen_params or has_varkw:
            gen_kwargs["doc"] = doc
        if "cr_workflow" in gen_params or has_varkw:
            gen_kwargs["cr_workflow"] = cr_wf_for_export
        if "clo_report_payload" in gen_params or has_varkw:
            gen_kwargs["clo_report_payload"] = clo_report_payload
        xlsx_bytes = generate_class_record_workbook(bp, **gen_kwargs)
    except FileNotFoundError:
        app.logger.exception(
            "Class Record export failed [error_id=%s] missing template course_id=%s",
            error_id,
            course_id,
        )
        return _apply_no_store_headers(jsonify({
            "error": "Class record template file is unavailable on the server.",
            "reason": "missing_template",
            "error_id": error_id,
        })), 500
    except (ValueError, TypeError):
        app.logger.exception(
            "Class Record export failed [error_id=%s] invalid data course_id=%s",
            error_id,
            course_id,
        )
        return _apply_no_store_headers(jsonify({
            "error": "Invalid class record data supplied for Excel export.",
            "reason": "invalid_data",
            "error_id": error_id,
        })), 400
    except Exception:
        app.logger.exception(
            "Class Record export failed [error_id=%s] course_id=%s code=%s",
            error_id,
            course_id,
            course_code_for_log,
        )
        return _apply_no_store_headers(jsonify({
            "error": "Failed to generate Excel workbook.",
            "reason": "workbook_generation_error",
            "error_id": error_id,
        })), 500

    if not isinstance(xlsx_bytes, (bytes, bytearray)) or len(xlsx_bytes) == 0 or bytes(xlsx_bytes[:2]) != b"PK":
        app.logger.error(
            "Class Record export failed [error_id=%s] invalid workbook stream course_id=%s code=%s size=%s",
            error_id,
            course_id,
            course_code_for_log,
            len(xlsx_bytes) if isinstance(xlsx_bytes, (bytes, bytearray)) else type(xlsx_bytes).__name__,
        )
        return _apply_no_store_headers(jsonify({
            "error": "Generated Excel workbook stream is invalid.",
            "reason": "invalid_workbook_stream",
            "error_id": error_id,
        })), 500

    xlsx_bytes = bytes(xlsx_bytes)

    safe_code = re.sub(r"[^A-Za-z0-9_-]+", "_", (bp.metadata.course_code or "").strip()) or "Course"

    safe_sec = re.sub(r"[^A-Za-z0-9_-]+", "_", (bp.metadata.section or "").strip()) or "Section"

    filename = f"{safe_code}_{safe_sec}_OBE_Class_Record.xlsx"







    # Also save a local copy in exports/ (non-fatal on read-only filesystems)
    try:
        os.makedirs(EXPORTS_DIR, exist_ok=True)
        local_out = os.path.join(EXPORTS_DIR, filename)
        with open(local_out, "wb") as f_out:
            f_out.write(xlsx_bytes)
    except Exception as exc:
        app.logger.warning("Skipping local exports/ copy [error_id=%s]: %s", error_id, exc)







    resp = make_response(send_file(

        io.BytesIO(xlsx_bytes),

        as_attachment=True,

        download_name=filename,

        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",

    ))
    return _apply_no_store_headers(resp)











# ======================================================================

# MULTI-SUBJECT MANAGEMENT APIS (Grouped by School Year & Semester)

# ======================================================================


@app.route("/api/dashboard/status", methods=["GET"])
def api_dashboard_status():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    username = user.get("username", "")
    courses_data = courses_store.list_courses(username, user.get("full_name") or "")
    courses = courses_data.get("courses", [])
    has_subjects = len(courses) > 0
    has_scores = bool(courses_data.get("has_recorded_scores") or courses_data.get("has_any_recorded_scores"))
    has_approved = any(bool(c.get("is_approved")) for c in courses)
    is_dashboard_unlocked = any(bool(c.get("is_approved") and c.get("has_recorded_scores")) for c in courses)
    return jsonify({
        "success": True,
        "has_subjects": has_subjects,
        "has_recorded_scores": has_scores,
        "has_approved_syllabus": has_approved,
        "is_syllabus_unlocked": has_subjects,
        "is_dashboard_unlocked": is_dashboard_unlocked,
        "total_subjects": len(courses),
    })

@app.route("/api/courses", methods=["GET"])

def api_list_courses():

    user = current_user()

    username = user["username"] if user else "default"

    faculty_name = user.get("full_name", "") if user else ""

    return jsonify(courses_store.list_courses(username, faculty_name))











@app.route("/api/courses/<course_id>", methods=["GET"])

def api_get_course(course_id):

    user = current_user()

    username = user["username"] if user else "default"

    doc = courses_store.get_course(username, course_id) or courses_store.find_course(course_id)

    if not doc:

        return jsonify({"error": f"Subject '{course_id}' not found."}), 404

    bp_dict = doc.get("blueprint", {})

    passing_pct = bp_dict.get("metadata", {}).get("passing_percentage", 75.0)

    wf_view = syllabus_workflow.public_view(doc)

    authors = courses_store.get_doc_authors(doc)
    author_unames = [(a.get("username") or "").lower() for a in authors]
    u_lower = (username or "").lower()
    is_author = (u_lower == (doc.get("owner") or "").lower()) or (u_lower in author_unames) or (user and user.get("role") == "admin")
    user_has_submitted = (wf_view.get("status") != "returned") and (username in (wf_view.get("author_submissions") or {}))

    wf_view["is_author"] = is_author
    wf_view["user_has_submitted"] = user_has_submitted
    wf_view["can_submit"] = is_author and (not user_has_submitted) and (wf_view["status"] in syllabus_workflow.EDITABLE_STATUSES)
    wf_view["can_withdraw"] = is_author and (wf_view.get("is_awaiting_coauthors") or (wf_view["status"] == "for_committee_review" and not wf_view.get("signatures")))
    wf_view["can_sign"] = syllabus_workflow.user_can_act(user, doc)
    wf_view["user_can_act"] = syllabus_workflow.user_can_act(user, doc)
    wf_view["can_request_revision"] = is_author and (wf_view["status"] == "approved")
    bypass_perms = _attach_ack_bypass_fields(wf_view, doc, user)

    cr_view = class_record_workflow.public_cr_view(doc, user)
    clo_wf_view = clo_report_workflow.public_clo_report_workflow_view(doc, user)

    return jsonify({
        "course": doc,
        "blueprint": bp_dict,
        "workflow": wf_view,
        "class_record_workflow": cr_view,
        "clo_report_workflow": clo_wf_view,
        "transmutation": build_transmutation_table(passing_pct),
        "revision_ts": doc.get("updated_at") or "",
        "can_request_bypass": bypass_perms["can_request_bypass"],
        "bypass_status": bypass_perms["bypass_status"],
        "bypass_block_reason": bypass_perms["bypass_block_reason"],
    })











@app.route("/api/courses", methods=["POST"])

@faculty_tools_required
def api_create_course():

    user = current_user()

    username = user["username"] if user else "default"

    faculty_name = user.get("full_name", "") if user else ""

    data = request.get_json(silent=True) or {}

    source_syllabus_id = str(data.get("source_syllabus_id") or "").strip()
    source_doc = None
    if source_syllabus_id:
        if not user:
            return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
        source_doc = courses_store.find_course(source_syllabus_id)
        if not source_doc:
            return _apply_no_store_headers(jsonify({"error": f"Approved syllabus '{source_syllabus_id}' not found."})), 404
        if not approved_syllabus_loader.is_genuinely_approved_syllabus(source_doc):
            return _apply_no_store_headers(jsonify({"error": "Selected source syllabus is not approved."})), 400
        try:
            approved_syllabus_loader.build_approved_syllabus_preview(
                user, source_syllabus_id, source_doc=source_doc
            )
        except LookupError as exc:
            return _apply_no_store_headers(jsonify({"error": str(exc)})), 404
        except PermissionError as exc:
            return _apply_no_store_headers(jsonify({"error": str(exc)})), 403







    # If full blueprint is provided (e.g. from syllabus creator or imported PDF)

    if "blueprint" in data:

        bp_dict = data["blueprint"]

        meta = bp_dict.get("metadata", {})

        c_code = (data.get("course_code") or meta.get("course_code") or "New Course").strip()
        c_title = (data.get("course_title") or meta.get("course_title") or "Untitled Subject").strip()
        if " - " in c_code or " – " in c_code:
            delim = " - " if " - " in c_code else " – "
            parts = c_code.split(delim, 1)
            c_code = parts[0].strip()
            if not c_title or c_title in ("Untitled Subject", "New Subject", "Electrical Circuits 1"):
                c_title = parts[1].strip()
        meta["course_code"] = c_code
        meta["course_title"] = c_title
        if faculty_name and (not meta.get("faculty_name") or meta.get("faculty_name") in ("", "Faculty in Charge", "ELWIN JAY J. TANO")):
            meta["faculty_name"] = faculty_name
        if not meta.get("dean_name"):
            meta["dean_name"] = "Joie D. Cataytay"
        meta["passing_percentage"] = meta.get("passing_percentage") or 75.0

        sec = (data.get("section") or meta.get("section") or "1A").strip()

        sem_ay = (data.get("semester_ay") or meta.get("semester_ay") or "1st Semester, A.Y. 2026-2027").strip()

        if data.get("credit_units"):
            meta["credit_units"] = data.get("credit_units")
        if data.get("lec_lab"):
            meta["lec_lab"] = data.get("lec_lab")
        if data.get("contact_hours"):
            meta["contact_hours"] = data.get("contact_hours")
        if data.get("lecture_units") is not None:
            meta["lecture_units"] = float(data.get("lecture_units"))
        if data.get("lab_units") is not None:
            meta["lab_units"] = float(data.get("lab_units"))
        if data.get("schedule"):
            meta["schedule"] = str(data.get("schedule")).strip()

        progs = data.get("programs") or meta.get("programs") or []
        secs = data.get("sections") or meta.get("sections") or []
        new_doc = courses_store.save_course(
            username,
            course_id=f"c_{uuid.uuid4().hex[:10]}",
            payload={
                "course_code": c_code,
                "course_title": c_title,
                "section": sec,
                "sections": secs,
                "programs": progs,
                "semester_ay": sem_ay,
                "blueprint": bp_dict,
            }
        )

        if source_doc is not None:
            cloned_doc, drift_advisories = approved_syllabus_loader.clone_approved_syllabus_into_course(
                user, new_doc, source_doc, confirm_replace_draft=True
            )
            saved_doc = courses_store.save_course_doc(cloned_doc) or cloned_doc
            return _apply_no_store_headers(jsonify({
                "course": saved_doc,
                "provenance": saved_doc.get("syllabus_provenance"),
                "drift_advisories": drift_advisories,
                "message": f"Subject '{c_code} ({sec})' created under {sem_ay} from approved syllabus."
            })), 201

        return jsonify({

            "course": new_doc,

            "message": f"Subject '{c_code} ({sec})' created under {sem_ay}."

        }), 201







    # Standard creation (catalog or blank)

    from_cat = bool(data.get("from_catalog"))

    cat_course = data.get("catalog_course_data")

    c_code = (data.get("course_code") or (cat_course.get("code") if cat_course else "") or "EE 211").strip()
    c_title = (data.get("course_title") or (cat_course.get("title") if cat_course else "") or "Electrical Circuits 1").strip()
    if " - " in c_code or " – " in c_code:
        delim = " - " if " - " in c_code else " – "
        parts = c_code.split(delim, 1)
        c_code = parts[0].strip()
        if not c_title or c_title in ("Untitled Subject", "New Subject", "Electrical Circuits 1"):
            c_title = parts[1].strip()

    sec = (data.get("section") or "EE 2A").strip()

    sem_ay = (data.get("semester_ay") or "1st Semester, A.Y. 2026-2027").strip()







    progs = data.get("programs") or []
    secs = data.get("sections") or []
    doc = courses_store.create_course(
        username=username,
        course_code=c_code,
        course_title=c_title,
        section=sec,
        semester_ay=sem_ay,
        from_catalog=from_cat,
        catalog_course_data=cat_course,
        faculty_name=faculty_name,
        programs=progs,
        sections=secs,
        credit_units=data.get("credit_units"),
        lec_lab=data.get("lec_lab"),
        contact_hours=data.get("contact_hours"),
        lecture_units=data.get("lecture_units"),
        lab_units=data.get("lab_units"),
        schedule=data.get("schedule"),
    )

    if source_doc is not None:
        cloned_doc, drift_advisories = approved_syllabus_loader.clone_approved_syllabus_into_course(
            user, doc, source_doc, confirm_replace_draft=True
        )
        saved_doc = courses_store.save_course_doc(cloned_doc) or cloned_doc
        return _apply_no_store_headers(jsonify({
            "course": saved_doc,
            "provenance": saved_doc.get("syllabus_provenance"),
            "drift_advisories": drift_advisories,
            "message": f"Subject '{c_code} ({sec})' created under {sem_ay} from approved syllabus."
        })), 201

    return jsonify({

        "course": doc,

        "message": f"Subject '{c_code} ({sec})' created under {sem_ay}."

    }), 201











def _user_can_edit_course(user: Optional[Dict[str, Any]], doc: Dict[str, Any]) -> bool:
    """Checks course ownership/co-author/admin authorization."""
    if not user:
        return False
    if not user.get("can_access_faculty_tools", True):
        return False
    if user.get("role") == "admin":
        return True
    uname = (user.get("username") or "").strip().lower()
    owner = (doc.get("owner") or "").strip().lower()
    if not owner or owner == "default" or uname == owner:
        return True
    authors = courses_store.get_doc_authors(doc)
    author_unames = {(a.get("username") or "").strip().lower() for a in authors}
    return uname in author_unames


@app.route("/api/courses/<course_id>", methods=["PUT", "POST"])

@faculty_tools_required
def api_update_course(course_id):

    user = current_user()

    username = user["username"] if user else "default"

    data = request.get_json(silent=True) or {}

    existing = courses_store.find_course(course_id)
    if existing:
        if syllabus_workflow.is_syllabus_in_review(existing):
            incoming_bp = data.get("blueprint") if data.get("blueprint") is not None else data.get("blueprint_dict")
            locked_payload = {
                "error": "Syllabus is currently In Review and locked against edits. Edits require the syllabus to be returned for revision by a reviewer.",
                "locked": True,
                "in_review": True,
                "workflow_status": (existing.get("workflow") or {}).get("status"),
            }
            if incoming_bp is not None:
                if syllabus_workflow.has_syllabus_modifications(existing.get("blueprint") or {}, incoming_bp):
                    return jsonify(locked_payload), 423
            existing_meta = (existing.get("blueprint") or {}).get("metadata") or {}
            for _sk in ("course_code", "course_title", "semester_ay"):
                if _sk in data and data.get(_sk) is not None:
                    incoming_val = str(data.get(_sk)).strip()
                    stored_val = str(existing.get(_sk) or existing_meta.get(_sk) or "").strip()
                    if incoming_val != stored_val and (incoming_bp is None or incoming_val):
                        return jsonify(locked_payload), 423

        step_target = request.args.get("target_step") or request.args.get("step") or data.get("target_step")
        if step_target and str(step_target) in ["2", "3", "4", "5", "6", "7", "8", "gantt", "tos"]:
            is_roster_or_step1 = bool(data.get("is_roster_update") or data.get("is_student_update"))
            if not is_roster_or_step1:
                target_val = int(step_target) if str(step_target).isdigit() else str(step_target)
                err = check_syllabus_approved_for_step(existing, target_val)
                if err:
                    return err

    # Never allow client-supplied PUT payload to overwrite or revert workflow/lock state
    for _protected_key in ("workflow", "workflow_status", "approval_stage", "is_pending", "is_approved", "is_locked", "dean_approved", "dean_approved_at", "dean_approved_by", "resolved", "status", "clo_report_workflow"):
        data.pop(_protected_key, None)

    updated = courses_store.save_course(username, course_id, data)

    return jsonify({

        "course": updated,

        "message": f"Subject '{updated.get('course_code')} ({updated.get('section')})' saved."

    })


@app.route("/api/courses/<course_id>/delta", methods=["PATCH"])
@faculty_tools_required
def api_patch_course_delta(course_id):
    """Surgical delta save endpoint for fast low-latency score & subfield updates."""
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401
    username = user["username"]

    data = request.get_json(silent=True) or {}
    existing_doc = courses_store._find_course_raw(course_id)
    if not existing_doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    if not _user_can_edit_course(user, existing_doc):
        return jsonify({"error": "Forbidden: you do not own or co-author this course."}), 403

    step_target = request.args.get("target_step") or request.args.get("step") or data.get("target_step")
    if step_target and str(step_target) in ["2", "3", "4", "5", "6", "7", "8", "gantt", "tos"]:
        is_roster_or_step1 = bool(data.get("is_roster_update") or data.get("is_student_update"))
        if not is_roster_or_step1:
            target_val = int(step_target) if str(step_target).isdigit() else str(step_target)
            err = check_syllabus_approved_for_step(existing_doc, target_val)
            if err:
                return err

    # Strip server-authoritative workflow/approval keys
    clean_delta = dict(data)
    for _protected_key in (
        "workflow", "approval_workflow", "workflow_status", "approval_stage",
        "is_pending", "is_approved", "is_locked", "locked",
        "dean_approved", "dean_approved_at", "dean_approved_by",
        "resolved", "status", "class_record_workflow", "clo_report_workflow",
    ):
        clean_delta.pop(_protected_key, None)

    try:
        updated, err_msg = courses_store.patch_course_delta(course_id, clean_delta, actor=username)
    except syllabus_workflow.WorkflowLockedError as lock_err:
        return jsonify({
            "error": str(lock_err),
            "locked": True,
            "in_review": True,
            "workflow_status": (existing_doc.get("workflow") or {}).get("status"),
        }), 423
    if err_msg or not updated:
        code = 403 if err_msg and "locked" in err_msg.lower() else 400
        return jsonify({"error": err_msg or "Delta update failed."}), code

    lightweight_raw = request.args.get("lightweight")
    if lightweight_raw is None:
        lightweight_raw = data.get("lightweight", False)
    lightweight = str(lightweight_raw).strip().lower() in ("1", "true", "yes") if not isinstance(lightweight_raw, bool) else lightweight_raw

    bp_out = updated.get("blueprint") or {}
    wf_out = updated.get("workflow") or {}
    cr_wf_out = updated.get("class_record_workflow") or {}
    saved_at = updated.get("updated_at")
    resp: Dict[str, Any] = {
        "status": "ok",
        "success": True,
        "course_id": updated.get("id") or course_id,
        "saved_at": saved_at,
        "revision_ts": saved_at,
        "class_record_summary": {
            "student_count": len(bp_out.get("students") or []),
            "workflow_status": wf_out.get("status", "draft"),
            "class_record_status": cr_wf_out.get("status", "draft"),
            "is_locked": bool(wf_out.get("is_locked") or updated.get("is_locked")),
        },
    }
    if not lightweight:
        resp["course"] = {
            "id": updated.get("id") or course_id,
            "course_code": updated.get("course_code"),
            "course_title": updated.get("course_title"),
            "section": updated.get("section"),
            "semester_ay": updated.get("semester_ay"),
            "updated_at": saved_at,
            "workflow_status": updated.get("workflow_status"),
            "is_locked": updated.get("is_locked"),
            "dean_approved": updated.get("dean_approved"),
        }
    return jsonify(resp)











@app.route("/api/courses/<course_id>/duplicate", methods=["POST"])

@faculty_tools_required
def api_duplicate_course(course_id):

    user = current_user()

    username = user["username"] if user else "default"

    data = request.get_json(silent=True) or {}

    new_sec = data.get("section", "").strip()

    clear_scores = bool(data.get("clear_scores", True))

    dup = courses_store.duplicate_course(username, course_id, new_section=new_sec, clear_scores=clear_scores)

    if not dup:

        return jsonify({"error": f"Subject '{course_id}' not found."}), 404

    return jsonify({

        "course": dup,

        "message": f"Duplicated subject for Section '{dup.get('section')}'."

    }), 201


@app.route("/api/syllabi/approved-candidates", methods=["GET"])
@faculty_tools_required
def api_list_approved_syllabus_candidates():
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401

    course_code = (request.args.get("course_code") or "").strip()
    program_code = (request.args.get("program_code") or "").strip()
    exclude_course_id = (request.args.get("exclude_course_id") or "").strip()

    try:
        candidates = approved_syllabus_loader.list_approved_syllabus_candidates(
            user,
            course_code=course_code,
            program_code=program_code,
            exclude_course_id=exclude_course_id,
        )
    except PermissionError as exc:
        return _apply_no_store_headers(jsonify({"error": str(exc)})), 403

    return _apply_no_store_headers(jsonify({
        "success": True,
        "course_code": course_code,
        "normalized_code": approved_syllabus_loader.normalize_course_code(course_code),
        "candidates": candidates,
        "count": len(candidates),
    }))


@app.route("/api/syllabi/approved-candidates/<source_course_id>/preview", methods=["GET"])
@faculty_tools_required
def api_preview_approved_syllabus_candidate(source_course_id):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401

    try:
        preview = approved_syllabus_loader.build_approved_syllabus_preview(user, source_course_id)
    except LookupError as exc:
        return _apply_no_store_headers(jsonify({"error": str(exc)})), 404
    except PermissionError as exc:
        return _apply_no_store_headers(jsonify({"error": str(exc)})), 403

    return _apply_no_store_headers(jsonify({
        "success": True,
        "preview": preview,
    }))


@app.route("/api/courses/<target_course_id>/load-approved-syllabus", methods=["POST"])
@faculty_tools_required
def api_load_approved_syllabus_into_course(target_course_id):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401

    data = request.get_json(silent=True) or {}
    source_id = str(data.get("source_syllabus_id") or data.get("source_course_id") or "").strip()
    if not source_id:
        return _apply_no_store_headers(jsonify({"error": "source_syllabus_id is required."})), 400

    confirm_raw = data.get("confirm_replace_draft", False)
    if isinstance(confirm_raw, bool):
        confirm_replace = confirm_raw
    else:
        confirm_replace = str(confirm_raw).strip().lower() in ("1", "true", "yes")

    target_doc = courses_store.find_course(target_course_id)
    if not target_doc:
        return _apply_no_store_headers(jsonify({"error": f"Course '{target_course_id}' not found."})), 404

    if not _user_can_edit_course(user, target_doc):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: you do not own or co-author this course."})), 403

    source_doc = courses_store.find_course(source_id)
    if not source_doc:
        return _apply_no_store_headers(jsonify({"error": f"Approved syllabus '{source_id}' not found."})), 404

    try:
        cloned_doc, drift_advisories = approved_syllabus_loader.clone_approved_syllabus_into_course(
            user,
            target_doc,
            source_doc,
            confirm_replace_draft=confirm_replace,
        )
    except approved_syllabus_loader.SyllabusLockedError as exc:
        return _apply_no_store_headers(jsonify({"error": str(exc), "locked": True})), 423
    except approved_syllabus_loader.DraftReplaceConfirmationRequired as exc:
        return _apply_no_store_headers(jsonify({"error": str(exc), "requires_confirmation": True})), 409
    except PermissionError as exc:
        return _apply_no_store_headers(jsonify({"error": str(exc)})), 403
    except ValueError as exc:
        return _apply_no_store_headers(jsonify({"error": str(exc)})), 400

    saved_doc = courses_store.save_course_doc(cloned_doc) or cloned_doc
    passing_pct = float(((cloned_doc.get("blueprint") or {}).get("metadata") or {}).get("passing_percentage") or 75.0)
    transmutation = build_transmutation_table(passing_pct)

    return _apply_no_store_headers(jsonify({
        "success": True,
        "course": saved_doc,
        "blueprint": saved_doc.get("blueprint"),
        "workflow": saved_doc.get("workflow"),
        "class_record_workflow": saved_doc.get("class_record_workflow"),
        "provenance": saved_doc.get("syllabus_provenance"),
        "drift_advisories": drift_advisories,
        "transmutation": transmutation,
        "message": "Approved syllabus loaded into draft. Review and submit fresh for this term.",
    }))











@app.route("/api/courses/<course_id>", methods=["DELETE"])

@faculty_tools_required
def api_delete_course(course_id):

    user = current_user()

    username = user["username"] if user else "default"

    ok = courses_store.delete_course(username, course_id)

    if not ok:

        return jsonify({"error": "Failed to delete subject."}), 400

    return jsonify({"success": True, "message": "Subject deleted successfully."})















# ======================================================================

# SYLLABUS WORKFLOW & EVALUATION FORM APIS (Lock-in & Approval Chain)

# ======================================================================

@app.route("/api/courses/<course_id>/workflow", methods=["GET"])

def api_get_course_workflow(course_id):

    user = current_user()

    doc = courses_store.find_course(course_id)

    if not doc:

        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    wf_view = syllabus_workflow.public_view(doc)

    uname = user["username"] if user else ""

    authors = courses_store.get_doc_authors(doc)
    author_unames = [(a.get("username") or "").lower() for a in authors]
    u_lower = (uname or "").lower()
    is_author = (u_lower == (doc.get("owner") or "").lower()) or (u_lower in author_unames) or (user and user.get("role") == "admin")
    user_has_submitted = (wf_view.get("status") != "returned") and (uname in (wf_view.get("author_submissions") or {}))

    wf_view["is_author"] = is_author
    wf_view["user_has_submitted"] = user_has_submitted
    wf_view["can_submit"] = is_author and (not user_has_submitted) and (wf_view["status"] in syllabus_workflow.EDITABLE_STATUSES)
    wf_view["can_withdraw"] = is_author and (wf_view.get("is_awaiting_coauthors") or (wf_view["status"] == "for_committee_review" and not wf_view.get("signatures")))
    wf_view["can_sign"] = syllabus_workflow.user_can_act(user, doc)
    wf_view["user_can_act"] = syllabus_workflow.user_can_act(user, doc)
    wf_view["can_request_revision"] = is_author and (wf_view["status"] == "approved")

    wf_view["can_edit_checklist"] = (

        ("review_committee" in (user.get("workflow_roles") or [])) or (user.get("role") == "admin")

    )
    _attach_ack_bypass_fields(wf_view, doc, user)

    return jsonify(wf_view)











@app.route("/api/workflow/signatories", methods=["GET"])

def api_get_workflow_signatories():

    user = current_user()

    if not user:

        return jsonify({"error": "Unauthorized"}), 401

    users = auth._load_users()

    committee_members = []

    program_heads = []

    qa_heads = []

    deans = []

    for uname, udata in users.items():

        w_roles = udata.get("workflow_roles") or []

        is_admin = udata.get("role") == "admin"

        item = {

            "username": uname,

            "full_name": udata.get("full_name") or uname,

            "position_title": udata.get("position_title") or ("System Administrator" if is_admin else "Faculty Member"),

            "college": udata.get("college") or "COLLEGE OF ENGINEERING",

            "program_codes": udata.get("program_codes") or ["*"],

            "has_signature": bool(udata.get("signature_data")),

        }

        if "review_committee" in w_roles:
            committee_members.append(item)
        if "program_head" in w_roles or is_admin:
            program_heads.append(item)
        if "qa_head" in w_roles or is_admin:
            qa_heads.append(item)
        if "dean" in w_roles or "associate_dean" in w_roles or is_admin:
            deans.append(item)

    def _dedupe_items(items):
        seen = set()
        res = []
        for it in items:
            fn = (it.get("full_name") or "").strip().lower()
            if fn and fn not in seen:
                seen.add(fn)
                res.append(it)
        res.sort(key=lambda x: x.get("full_name", ""))
        return res

    return jsonify({
        "review_committee": _dedupe_items(committee_members),
        "program_heads": _dedupe_items(program_heads),
        "qa_heads": _dedupe_items(qa_heads),
        "deans": _dedupe_items(deans),
    })











def is_authorized_oversight_user(user):
    """
    Returns True only for Dean, Associate Dean, Program Heads, QA Head, Staffs, and Admin.
    Regular faculty without these designated institutional roles return False.
    """
    if not user:
        return False
    role = (user.get("role") or "").strip().lower()
    oversight_roles = {"dean", "associate_dean", "program_head", "qa_head", "staff"}
    if role in ("admin", "staff") or role in oversight_roles:
        return True
    w_roles = set(str(r).strip().lower() for r in (user.get("workflow_roles") or []))
    return bool(w_roles.intersection(oversight_roles))


@app.route("/api/workflow/requests", methods=["GET"])
def api_get_workflow_requests():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    all_courses = courses_store.list_all_workflow_courses()

    pending_action_for_me = []
    pending_cr_action_for_me = []
    my_submitted_requests = []
    my_submitted_class_records = []
    institutional_requests = []
    institutional_class_records = []

    w_roles = {str(r).strip().lower() for r in (user.get("workflow_roles") or []) if str(r).strip()}
    if user.get("role"):
        w_roles.add(str(user.get("role")).strip().lower())
    is_admin = (user.get("role") == "admin")
    is_staff = (user.get("role") == "staff" or "staff" in w_roles)
    user_uname_l = str(user.get("username") or "").strip().lower()
    can_view_institutional = is_authorized_oversight_user(user)

    for c in all_courses:
        doc_raw = c.pop("doc_raw", None)
        wf = c.get("workflow") or {}
        c["change_detected"] = bool(wf.get("change_detected"))
        c["diff_count"] = int(wf.get("diff_count") or 0)
        cr_wf = c.get("class_record_workflow") or {}
        is_owner = (c.get("owner") == user["username"])
        authors = c.get("authors") or (courses_store.get_doc_authors(doc_raw) if doc_raw else [])
        author_unames = [(a.get("username") or "").lower() for a in authors]
        is_coauthor = (not is_owner) and (user["username"].lower() in author_unames)
        is_author = is_owner or is_coauthor

        raw_wf = (doc_raw.get("workflow") or {}) if isinstance(doc_raw, dict) else {}
        wf_status = str(wf.get("status") or raw_wf.get("status") or "").strip().lower()
        approval_stage = str(
            wf.get("approval_stage")
            or raw_wf.get("approval_stage")
            or (doc_raw.get("approval_stage") if isinstance(doc_raw, dict) else "")
            or wf_status
        ).strip().lower()
        in_active_revision = wf_status in syllabus_workflow.REVISION_STATUSES
        is_explicitly_not_pending = (
            (wf.get("is_pending") is False)
            or (raw_wf.get("is_pending") is False)
            or (isinstance(doc_raw, dict) and doc_raw.get("is_pending") is False)
        )
        is_syl_approved_or_resolved = (
            wf_status == "approved"
            or approval_stage == "approved"
            or wf.get("dean_approved") is True
            or raw_wf.get("dean_approved") is True
            or (isinstance(doc_raw, dict) and (doc_raw.get("dean_approved") is True or doc_raw.get("resolved") is True))
            or (is_explicitly_not_pending and not in_active_revision)
        )

        can_act = False
        if doc_raw and (not is_syl_approved_or_resolved or in_active_revision) and (is_admin or not is_owner):
            can_act = syllabus_workflow.user_can_act(user, doc_raw)
        c["user_can_act"] = can_act

        if doc_raw:
            q_age = syllabus_workflow.get_queue_age(doc_raw)
            c["days_in_queue"] = q_age.get("days_in_queue", 0.0)
            c["is_bottleneck"] = q_age.get("is_overdue", False)
            c["step_entered_at"] = q_age.get("step_entered_at")
            c["last_reminder_sent_at"] = q_age.get("last_reminder_sent_at")
            c["student_ack_stats"] = syllabus_workflow.get_student_acknowledgment_stats(doc_raw)

        bypass_perms = _attach_ack_bypass_fields(c, doc_raw, user)
        if not isinstance(c.get("workflow"), dict):
            c["workflow"] = dict(wf)
        _attach_ack_bypass_fields(c["workflow"], doc_raw, user)
        ack_rate_at_bypass = (
            wf.get("ack_rate_at_bypass")
            or raw_wf.get("ack_rate_at_bypass")
            or (doc_raw.get("ack_rate_at_bypass") if isinstance(doc_raw, dict) else None)
        )
        c["ack_rate_at_bypass"] = ack_rate_at_bypass
        can_review_ack_bypass = bool(doc_raw and bypass_perms["can_review_ack_bypass"])

        raw_cr_wf = (doc_raw.get("class_record_workflow") or {}) if isinstance(doc_raw, dict) else {}
        cr_status = str(cr_wf.get("status") or raw_cr_wf.get("status") or "draft").strip().lower()
        cr_is_finalized = bool(
            cr_wf.get("is_finalized")
            or raw_cr_wf.get("is_finalized")
            or cr_status == "finalized"
        )
        cr_is_resolved = bool(
            cr_wf.get("resolved")
            or raw_cr_wf.get("resolved")
            or cr_is_finalized
        )
        can_sign_cr = False
        if (
            doc_raw
            and (is_admin or not is_owner)
            and cr_status in class_record_workflow.IN_REVIEW_CR_STATUSES
            and not cr_is_finalized
            and not cr_is_resolved
        ):
            can_sign_cr = class_record_workflow.user_can_sign_class_record(user, doc_raw)
        c["user_can_sign_cr"] = can_sign_cr
        c["is_owner"] = is_owner

        ACTIVE_SYL_REVIEW_STATUSES = {
            "for_committee_review", "for_committee_chair", "for_program_head",
            "for_qa_countersign", "for_student_acknowledgment", "for_dean_approval",
            "revision_for_program_head", "revision_for_associate_dean", "revision_for_dean"
        }
        if can_review_ack_bypass:
            c_bypass = dict(c)
            c_bypass["user_can_act"] = True
            c_bypass["action_type"] = "ack_bypass_review"
            c_bypass["action_label"] = "Review FM-USeP-MID-07 Bypass Request"
            pending_action_for_me.append(c_bypass)
        elif can_act and (not is_syl_approved_or_resolved or in_active_revision) and wf_status in ACTIVE_SYL_REVIEW_STATUSES:
            pending_action_for_me.append(c)
        elif doc_raw and wf.get("is_awaiting_coauthors") and is_author:
            user_has_sub = user["username"] in (wf.get("author_submissions") or {})
            if not user_has_sub:
                c_copy = dict(c)
                c_copy["user_can_act"] = True
                c_copy["action_label"] = "Co-Author Submission Confirmation Required"
                pending_action_for_me.append(c_copy)

        if is_author:
            my_submitted_requests.append(c)
            if is_owner:
                my_submitted_class_records.append(c)

        if (
            can_sign_cr
            and cr_status in class_record_workflow.IN_REVIEW_CR_STATUSES
            and not cr_is_finalized
            and not cr_is_resolved
        ):
            pending_cr_action_for_me.append(c)

        if can_view_institutional:
            # If program head without college-wide rights, only show their program's courses
            if "program_head" in w_roles and not (is_admin or is_staff or "dean" in w_roles or "associate_dean" in w_roles or "qa_head" in w_roles):
                p_codes = user.get("program_codes") or []
                c_prog = (c.get("program_code") or "").upper()
                if not p_codes or "*" in p_codes or c_prog in p_codes:
                    institutional_requests.append(c)
                    institutional_class_records.append(c)
            else:
                institutional_requests.append(c)
                institutional_class_records.append(c)

    analytics = class_record_workflow.compute_institutional_analytics(all_courses) if can_view_institutional else None

    # Check and dispatch automatic 3-day bottleneck reminders
    try:
        import notification_service
        notification_service.check_and_dispatch_bottleneck_reminders()
    except Exception as e:
        pass

    return jsonify({
        "pending_count": len(pending_action_for_me) + len(pending_cr_action_for_me),
        "pending_syl_count": len(pending_action_for_me),
        "pending_cr_count": len(pending_cr_action_for_me),
        "can_view_institutional": can_view_institutional,
        "is_staff": is_staff,
        "can_access_faculty_tools": user.get("can_access_faculty_tools", True),
        "pending_action_for_me": pending_action_for_me,
        "pending_cr_action_for_me": pending_cr_action_for_me,
        "my_submitted_requests": my_submitted_requests,
        "my_submitted_class_records": my_submitted_class_records,
        "institutional_requests": institutional_requests,
        "institutional_class_records": institutional_class_records,
        "analytics": analytics,
        "sla_guidelines": {
            "threshold_days": 3.0,
            "title": "Institutional Syllabus Review & Signature Queue SLA Guidelines",
            "description": "Assigned reviewers (Review Committee, Program Head, QA Head, and Dean) are requested to review and act upon syllabus endorsements within three (3) working days. Requests exceeding 3 days are flagged as queue bottlenecks with automated follow-up reminder notifications."
        },
        "user_info": {
            "username": user["username"],
            "email": user.get("email"),
            "is_staff": is_staff,
            "can_access_faculty_tools": user.get("can_access_faculty_tools", True),
            "full_name": user.get("full_name"),
            "role": user.get("role"),
            "workflow_roles": user.get("workflow_roles") or [],
            "position_title": user.get("position_title"),
            "has_signature": user.get("has_signature"),
        }
    })











@app.route("/api/courses/<course_id>/workflow/submit", methods=["POST"])

@faculty_tools_required
def api_submit_syllabus(course_id):

    user = current_user()

    doc = courses_store.find_course(course_id)

    if not doc:

        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    data = request.get_json(silent=True) or {}

    assigned_committee = data.get("assigned_committee")

    assigned_committee_name = data.get("assigned_committee_name")

    committee_members = data.get("committee_members")

    submission_notes = data.get("submission_notes")
    sig_data = (data.get("signature_data") or "").strip()
    if sig_data:
        from auth import _load_users, _save_users, _lock
        with _lock:
            all_users = _load_users()
            if user["username"] in all_users:
                all_users[user["username"]]["signature_data"] = sig_data
                all_users[user["username"]]["has_signature"] = True
                _save_users(all_users)
        user["has_signature"] = True
        user["signature_data"] = sig_data

    if not user.get("has_signature") and not user.get("signature_data"):
        return jsonify({"error": "A valid faculty digital signature is required before submitting the syllabus for committee review."}), 400

    try:

        wf = syllabus_workflow.submit(

            doc, user,

            assigned_committee=assigned_committee,

            assigned_committee_name=assigned_committee_name,

            committee_members=committee_members,

            submission_notes=submission_notes

        )

        courses_store.save_course_doc(doc)

        import notification_service
        pub_wf = syllabus_workflow.public_view(doc)
        ccode = str(doc.get("course_code") or (doc.get("blueprint") or {}).get("metadata", {}).get("course_code") or "Course")
        submitter_name = user.get("full_name") or user.get("username") or "Faculty"
        if wf.get("is_awaiting_coauthors"):
            pending_authors = pub_wf.get("pending_authors") or []
            notification_service.notify_coauthor_submission_needed(
                doc,
                submitter_user=user,
                pending_authors=pending_authors
            )
            user_notifications.notify_users(
                pending_authors,
                event_type="coauthor_submission_needed",
                title=f"Co-Author Submission Needed: {ccode}",
                message=f"{submitter_name} initiated syllabus submission for {ccode}. Your confirmation is needed.",
                target_ribbon="syllabus",
                target_tab="tab-syllabus",
                actor_username=user.get("username") or "",
                actor_name=submitter_name,
                doc=doc,
            )
            msg = f"Your individual submission has been recorded. Awaiting confirmation from {len(pending_authors)} remaining co-author(s): {', '.join(a['name'] for a in pending_authors)}."
        else:
            notification_service.notify_syllabus_submitted(
                doc,
                submitter_user=user,
                committee_members=wf.get("committee_members") or []
            )
            next_reviewers = syllabus_workflow.get_reviewers_for_step(doc) or (wf.get("committee_members") or [])
            user_notifications.notify_users(
                next_reviewers,
                event_type="syllabus_submitted",
                title=f"Syllabus Review Requested: {ccode}",
                message=f"{submitter_name} submitted {ccode} for review ({wf.get('status_label') or 'Committee Review'}).",
                target_ribbon="approvals",
                target_tab="tab-approvals",
                actor_username=user.get("username") or "",
                actor_name=submitter_name,
                doc=doc,
            )
            comm_name = wf.get("assigned_committee_name") or "the Review Committee"
            authors_count = len(pub_wf.get("authors") or [])
            if authors_count > 1:
                msg = f"All {authors_count} faculty authors confirmed submission! Syllabus forwarded to {comm_name}."
            else:
                msg = f"Syllabus submitted and notification sent to {comm_name}."

        return jsonify({
            "success": True,
            "awaiting_coauthors": wf.get("is_awaiting_coauthors", False),
            "message": msg,
            "workflow": pub_wf,
        })

    except syllabus_workflow.WorkflowError as e:

        return jsonify({"error": str(e)}), 400

    except Exception as e:

        return jsonify({"error": f"Failed to persist workflow decision: {e}"}), 500











@app.route("/api/courses/<course_id>/workflow/withdraw", methods=["POST"])

@faculty_tools_required
def api_withdraw_syllabus(course_id):

    user = current_user()

    doc = courses_store.find_course(course_id)

    if not doc:

        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    try:

        wf = syllabus_workflow.withdraw(doc, user)

        courses_store.save_course_doc(doc)

        return jsonify({

            "success": True,

            "message": "Syllabus submission withdrawn. Returned to draft status.",

            "workflow": syllabus_workflow.public_view(doc),

        })

    except syllabus_workflow.WorkflowError as e:

        return jsonify({"error": str(e)}), 400

    except Exception as e:

        return jsonify({"error": f"Failed to persist workflow decision: {e}"}), 500











@app.route("/api/courses/<course_id>/evaluation-form", methods=["GET"])

def api_get_evaluation_form(course_id):

    user = current_user()

    doc = courses_store.find_course(course_id)

    if not doc:

        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    wf = syllabus_workflow.get_workflow(doc)

    can_edit = (syllabus_workflow.user_can_act(user, doc) and wf.get("status") in ("for_committee_review", "for_committee_chair")) or (user.get("role") == "admin")

    return jsonify({

        "form_info": FORM_INFO,

        "core_statements": CORE_EVALUATION_STATEMENTS,

        "framework_integrations": FRAMEWORK_INTEGRATION_AREAS,

        "annex_a_sections": ANNEX_A_SECTIONS,

        "checklist": wf.get("checklist") or {},

        "is_reviewer": can_edit,

        "is_locked_for_user": not can_edit,

        "workflow_status": wf.get("status"),

        "author_signature_snapshot": syllabus_workflow.resolve_author_signature_snapshot(doc),

        "evaluation_validation": syllabus_workflow.validate_evaluation_form_completion(doc),

        "inspection_payload": syllabus_workflow.build_inspection_payload(doc),

    })











@app.route("/api/courses/<course_id>/evaluation-form", methods=["PUT"])

def api_save_evaluation_form(course_id):

    user = current_user()

    doc = courses_store.find_course(course_id)

    if not doc:

        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    data = request.get_json(silent=True) or {}

    try:

        wf = syllabus_workflow.save_checklist(doc, user, data)

        courses_store.save_course_doc(doc)

        return jsonify({

            "success": True,

            "message": "Syllabus review checklist saved successfully.",

            "checklist": wf.get("checklist"),

            "evaluation_validation": syllabus_workflow.validate_evaluation_form_completion(doc),

        })

    except syllabus_workflow.WorkflowError as e:

        return jsonify({"error": str(e)}), 400

    except Exception as e:

        return jsonify({"error": f"Failed to persist workflow decision: {e}"}), 500











@app.route("/api/courses/<course_id>/workflow/inspection", methods=["GET"])
def api_get_workflow_inspection(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401

    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    is_admin = (user.get("role") == "admin")
    u_lower = (user.get("username") or "").strip().lower()
    owner_lower = (doc.get("owner") or "").strip().lower()
    authors = courses_store.get_doc_authors(doc)
    author_unames = {(a.get("username") or "").strip().lower() for a in authors}
    is_author_or_owner = bool(u_lower) and (u_lower == owner_lower or u_lower in author_unames)
    is_oversight = is_authorized_oversight_user(user)
    can_act = syllabus_workflow.user_can_act(user, doc)

    if not (is_admin or is_author_or_owner or is_oversight or can_act):
        return jsonify({"error": "Forbidden: you are not authorized to inspect this syllabus."}), 403

    payload = syllabus_workflow.build_inspection_payload(doc)
    payload["user_can_act"] = bool(can_act)
    payload["can_sign"] = bool(can_act)
    payload["can_bypass_changes"] = bool(can_act or is_admin)
    payload["fetched_at"] = time_utils.now_iso()
    return jsonify(payload), 200


@app.route("/api/courses/<course_id>/workflow/bypass-changes", methods=["POST"])
def api_bypass_workflow_changes(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401

    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    data = request.get_json(silent=True) or {}
    remarks = (data.get("remarks") or data.get("bypass_remarks") or "").strip()

    try:
        res = syllabus_workflow.bypass_review_changes(doc, user, remarks=remarks)
        courses_store.save_course_doc(doc, raise_on_db_error=True if config.USE_FIREBASE else False)

        bypass_entry = res.get("bypass_entry")
        if bypass_entry:
            ccode = str(doc.get("course_code") or (doc.get("blueprint") or {}).get("metadata", {}).get("course_code") or "Course")
            signer_uname = user.get("username") or ""
            signer_name = user.get("full_name") or signer_uname or "Reviewer"
            pst_stamp = time_utils.format_pst(bypass_entry.get("timestamp") or time_utils.now_iso())
            authors = user_notifications.resolve_course_author_usernames(doc)
            remark_suffix = f" Remarks: {remarks}" if remarks else ""
            user_notifications.notify_users(
                authors,
                event_type="syllabus_changes_bypassed",
                title=f"Syllabus Changes Bypassed: {ccode}",
                message=f"{signer_name} acknowledged and bypassed syllabus changes during review for {ccode} at {pst_stamp}.{remark_suffix}",
                target_ribbon="syllabus",
                target_tab="tab-syllabus",
                actor_username=signer_uname,
                actor_name=signer_name,
                doc=doc,
            )

        msg = (
            "Detected syllabus changes acknowledged and bypassed with audit log entry."
            if bypass_entry
            else "Syllabus is already synchronized; no pending changes to bypass."
        )
        return jsonify({
            "success": True,
            "message": msg,
            "bypass_entry": bypass_entry,
            "workflow": syllabus_workflow.public_view(doc),
        }), 200

    except syllabus_workflow.WorkflowError as e:
        err_msg = str(e)
        is_perm_err = not (syllabus_workflow.user_can_act(user, doc) or user.get("role") == "admin")
        if syllabus_workflow.is_syllabus_in_review(doc) and is_perm_err:
            return jsonify({"error": err_msg}), 403
        msg_l = err_msg.lower()
        code = 403 if any(tok in msg_l for tok in ("only ", "authorized", "permission", "forbidden")) else 400
        return jsonify({"error": err_msg}), code

    except Exception as e:
        return jsonify({"error": f"Failed to bypass syllabus changes: {e}"}), 500


@app.route("/api/courses/<course_id>/workflow/ack-bypass/status", methods=["GET"])
def api_get_workflow_ack_bypass_status(course_id):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if str(user.get("role") or "").strip().lower() == "student":
        return _apply_no_store_headers(jsonify({"error": "Forbidden: Students cannot access bypass administration data."})), 403

    doc = courses_store.find_course(course_id)
    if not doc:
        return _apply_no_store_headers(jsonify({"error": f"Course '{course_id}' not found."})), 404

    is_admin = syllabus_workflow.is_valid_admin_for_ack_bypass(user)
    is_assigned_ph = syllabus_workflow.is_assigned_program_head_for_course(user, doc)
    u_lower = str(user.get("username") or "").strip().lower()
    owner_lower = str(doc.get("owner") or "").strip().lower()
    authors = courses_store.get_doc_authors(doc)
    author_unames = {str(a.get("username") or "").strip().lower() for a in authors if isinstance(a, dict)}
    is_author_or_owner = bool(u_lower) and (u_lower == owner_lower or u_lower in author_unames)
    is_oversight = is_authorized_oversight_user(user)
    can_act = syllabus_workflow.user_can_act(user, doc)

    if not (is_admin or is_assigned_ph or is_author_or_owner or is_oversight or can_act):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to view bypass status for this course."})), 403

    wf = doc.get("workflow") if isinstance(doc.get("workflow"), dict) else {}
    bypass_perms = syllabus_workflow.evaluate_ack_bypass_permissions(doc, user)
    ack_rate_at_bypass = wf.get("ack_rate_at_bypass") or doc.get("ack_rate_at_bypass")
    stats = bypass_perms["ack_stats"]
    unsigned_students = syllabus_workflow.get_unsigned_students_for_ack(doc)

    return _apply_no_store_headers(jsonify({
        "success": True,
        "ack_bypass": bypass_perms["ack_bypass"],
        "approved_under_ack_bypass": bypass_perms["approved_under_ack_bypass"],
        "ack_rate_at_bypass": ack_rate_at_bypass,
        "student_ack_stats": stats,
        "unsigned_students": unsigned_students,
        "can_request_bypass": bypass_perms["can_request_bypass"],
        "can_request_ack_bypass": bypass_perms["can_request_ack_bypass"],
        "can_withdraw_bypass": bypass_perms["can_withdraw_bypass"],
        "can_review_bypass": bypass_perms["can_review_bypass"],
        "can_review_ack_bypass": bypass_perms["can_review_ack_bypass"],
        "bypass_block_reason": bypass_perms["bypass_block_reason"],
        "bypass_status": bypass_perms["bypass_status"],
        "bypass_request": bypass_perms["bypass_request"],
        "bypass_reason_categories": list(syllabus_workflow.ACK_BYPASS_REASON_CATEGORIES),
    })), 200


@app.route("/api/courses/<course_id>/workflow/ack-bypass/request", methods=["POST"])
def api_request_workflow_ack_bypass(course_id):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    csrf_err = _verify_student_monitoring_csrf()
    if csrf_err:
        return csrf_err

    doc = courses_store.find_course(course_id)
    if not doc:
        return _apply_no_store_headers(jsonify({"error": f"Course '{course_id}' not found."})), 404

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return _apply_no_store_headers(jsonify({"error": "Invalid JSON object payload."})), 400

    reason_category = str(data.get("reason_category") or "").strip()
    bypass_reason = str(data.get("bypass_reason") or "").strip()
    memo_ref = str(data.get("memo_ref") or "").strip()
    confirmed = _parse_loa_bool(data.get("confirmed"))

    try:
        res = syllabus_workflow.request_student_ack_bypass(
            doc,
            user,
            reason_category=reason_category,
            bypass_reason=bypass_reason,
            memo_ref=memo_ref,
            confirmed=confirmed,
        )
        courses_store.save_course_doc(doc)
        wf_after = doc.get("workflow") if isinstance(doc.get("workflow"), dict) else {}
        ack_bypass = wf_after.get("ack_bypass") if isinstance(wf_after.get("ack_bypass"), dict) else res

        ccode = str(doc.get("course_code") or (doc.get("blueprint") or {}).get("metadata", {}).get("course_code") or "Course")
        actor_uname = str(user.get("username") or "").strip()
        actor_name = str(user.get("full_name") or actor_uname or "Administrator").strip()
        ph_recipients = user_notifications.resolve_oversight_usernames(doc=doc, roles=("program_head",))
        user_notifications.notify_users(
            ph_recipients,
            event_type="ack_bypass_requested",
            title=f"FM-USeP-MID-07 Bypass Authorization Needed: {ccode}",
            message=(
                f"{actor_name} requested a two-step FM-USeP-MID-07 acknowledgment bypass for {ccode} "
                f"({(ack_bypass or {}).get('actual_ack_count', 0)}/{(ack_bypass or {}).get('total_enrolled', 0)}, "
                f"{(ack_bypass or {}).get('actual_ack_pct', 0)}%). Category: {reason_category}."
            ),
            target_ribbon="approvals",
            target_tab="tab-approvals",
            actor_username=actor_uname,
            actor_name=actor_name,
            doc=doc,
            exclude_actor=True,
        )

        return _apply_no_store_headers(jsonify({
            "success": True,
            "ack_bypass": ack_bypass,
            "workflow": syllabus_workflow.public_view(doc),
        })), 201
    except PermissionError as pe:
        return _apply_no_store_headers(jsonify({"error": str(pe)})), 403
    except syllabus_workflow.WorkflowConflictError as ce:
        return _apply_no_store_headers(jsonify({"error": str(ce)})), 409
    except syllabus_workflow.WorkflowError as we:
        return _apply_no_store_headers(jsonify({"error": str(we)})), 400
    except Exception as exc:
        app.logger.exception("Failed to request MID-07 ack bypass for %s: %s", course_id, exc)
        return _apply_no_store_headers(jsonify({"error": f"Failed to request acknowledgment bypass: {exc}"})), 500


@app.route("/api/courses/<course_id>/workflow/ack-bypass/decision", methods=["POST"])
def api_decide_workflow_ack_bypass(course_id):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    csrf_err = _verify_student_monitoring_csrf()
    if csrf_err:
        return csrf_err

    doc = courses_store.find_course(course_id)
    if not doc:
        return _apply_no_store_headers(jsonify({"error": f"Course '{course_id}' not found."})), 404

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return _apply_no_store_headers(jsonify({"error": "Invalid JSON object payload."})), 400

    decision = str(data.get("decision") or "").strip().lower()
    remarks = str(data.get("remarks") or "").strip()
    confirmed = _parse_loa_bool(data.get("confirmed"))

    try:
        res = syllabus_workflow.decide_student_ack_bypass(
            doc,
            user,
            decision=decision,
            remarks=remarks,
            confirmed=confirmed,
        )
        courses_store.save_course_doc(doc)
        wf_after = doc.get("workflow") if isinstance(doc.get("workflow"), dict) else {}
        ack_bypass = wf_after.get("ack_bypass") if isinstance(wf_after.get("ack_bypass"), dict) else res

        ccode = str(doc.get("course_code") or (doc.get("blueprint") or {}).get("metadata", {}).get("course_code") or "Course")
        actor_uname = str(user.get("username") or "").strip()
        actor_name = str(user.get("full_name") or actor_uname or "Program Head").strip()
        requester_uname = str((ack_bypass or {}).get("requested_by") or "").strip()
        authors = user_notifications.resolve_course_author_usernames(doc)
        requester_and_authors = ([requester_uname] if requester_uname else []) + list(authors)
        remark_suffix = f" Remarks: {remarks}" if remarks else ""

        if decision == "authorize":
            dean_recipients = user_notifications.resolve_dean_usernames()
            dean_set = {str(u).strip().lower() for u in dean_recipients}
            user_notifications.notify_users(
                dean_recipients,
                event_type="ack_bypass_authorized",
                title=f"FM-USeP-MID-07 Bypass Authorized (Endorsed to Dean): {ccode}",
                message=(
                    f"{actor_name} authorized the FM-USeP-MID-07 bypass for {ccode} "
                    f"({(ack_bypass or {}).get('actual_ack_count', 0)}/{(ack_bypass or {}).get('total_enrolled', 0)}, "
                    f"{(ack_bypass or {}).get('actual_ack_pct', 0)}%) and endorsed it for Dean inspection and final approval.{remark_suffix}"
                ),
                target_ribbon="approvals",
                target_tab="tab-approvals",
                actor_username=actor_uname,
                actor_name=actor_name,
                doc=doc,
                exclude_actor=True,
            )
            non_dean_recipients = [u for u in requester_and_authors if str(u).strip().lower() not in dean_set]
            user_notifications.notify_users(
                non_dean_recipients,
                event_type="ack_bypass_authorized",
                title=f"FM-USeP-MID-07 Bypass Authorized: {ccode}",
                message=(
                    f"{actor_name} authorized the FM-USeP-MID-07 bypass for {ccode} and endorsed the syllabus to the Dean.{remark_suffix}"
                ),
                target_ribbon="syllabus",
                target_tab="tab-syllabus",
                actor_username=actor_uname,
                actor_name=actor_name,
                doc=doc,
                exclude_actor=True,
            )
        elif decision == "reject":
            user_notifications.notify_users(
                requester_and_authors,
                event_type="ack_bypass_rejected",
                title=f"FM-USeP-MID-07 Bypass Rejected: {ccode}",
                message=(
                    f"{actor_name} rejected the FM-USeP-MID-07 bypass request for {ccode}. "
                    f"The syllabus remains at Student Acknowledgment.{remark_suffix}"
                ),
                target_ribbon="syllabus",
                target_tab="tab-syllabus",
                actor_username=actor_uname,
                actor_name=actor_name,
                doc=doc,
                exclude_actor=True,
            )

        return _apply_no_store_headers(jsonify({
            "success": True,
            "ack_bypass": ack_bypass,
            "workflow": syllabus_workflow.public_view(doc),
        })), 200
    except PermissionError as pe:
        return _apply_no_store_headers(jsonify({"error": str(pe)})), 403
    except syllabus_workflow.WorkflowConflictError as ce:
        return _apply_no_store_headers(jsonify({"error": str(ce)})), 409
    except syllabus_workflow.WorkflowError as we:
        return _apply_no_store_headers(jsonify({"error": str(we)})), 400
    except Exception as exc:
        app.logger.exception("Failed to process MID-07 ack bypass decision for %s: %s", course_id, exc)
        return _apply_no_store_headers(jsonify({"error": f"Failed to process acknowledgment bypass decision: {exc}"})), 500


@app.route("/api/courses/<course_id>/workflow/ack-bypass/withdraw", methods=["POST"])
def api_withdraw_workflow_ack_bypass(course_id):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    csrf_err = _verify_student_monitoring_csrf()
    if csrf_err:
        return csrf_err

    doc = courses_store.find_course(course_id)
    if not doc:
        return _apply_no_store_headers(jsonify({"error": f"Course '{course_id}' not found."})), 404

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return _apply_no_store_headers(jsonify({"error": "Invalid JSON object payload."})), 400

    reason = str(data.get("reason") or "").strip()

    try:
        res = syllabus_workflow.withdraw_student_ack_bypass(doc, user, reason=reason)
        courses_store.save_course_doc(doc)
        wf_after = doc.get("workflow") if isinstance(doc.get("workflow"), dict) else {}
        ack_bypass = wf_after.get("ack_bypass") if isinstance(wf_after.get("ack_bypass"), dict) else res
        return _apply_no_store_headers(jsonify({
            "success": True,
            "ack_bypass": ack_bypass,
            "workflow": syllabus_workflow.public_view(doc),
        })), 200
    except PermissionError as pe:
        return _apply_no_store_headers(jsonify({"error": str(pe)})), 403
    except syllabus_workflow.WorkflowConflictError as ce:
        return _apply_no_store_headers(jsonify({"error": str(ce)})), 409
    except syllabus_workflow.WorkflowError as we:
        return _apply_no_store_headers(jsonify({"error": str(we)})), 400
    except Exception as exc:
        app.logger.exception("Failed to withdraw MID-07 ack bypass for %s: %s", course_id, exc)
        return _apply_no_store_headers(jsonify({"error": f"Failed to withdraw acknowledgment bypass request: {exc}"})), 500


@app.route("/api/courses/<course_id>/workflow/sign", methods=["POST"])

def api_sign_workflow_step(course_id):

    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401

    doc = courses_store.find_course(course_id)

    if not doc:

        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    data = request.get_json(silent=True) or {}

    decision = (data.get("decision") or "approve").strip().lower()

    remarks = (data.get("remarks") or "").strip()

    sig_data = data.get("signature_data") or ""







    # If signature image provided in request, save to user profile
    if sig_data:
        from auth import _load_users, _save_users, _lock
        with _lock:
            all_users = _load_users()
            if user["username"] in all_users:
                all_users[user["username"]]["signature_data"] = sig_data
                all_users[user["username"]]["has_signature"] = True
                _save_users(all_users)
        user["has_signature"] = True
        user["signature_data"] = sig_data

    overall_rec = (data.get("overall_recommendation") or "").strip()
    expected_hash = (data.get("expected_hash") or "").strip() or None
    _bypass_raw = data.get("bypass_changes")
    bypass_changes = (
        _bypass_raw
        if isinstance(_bypass_raw, bool)
        else str(_bypass_raw or "").strip().lower() in ("1", "true", "yes")
    )
    bypass_remarks = (data.get("bypass_remarks") or "").strip()
    _insp_raw = data.get("inspection_confirmed")
    inspection_confirmed = (
        _insp_raw
        if isinstance(_insp_raw, bool)
        else str(_insp_raw or "").strip().lower() in ("1", "true", "yes")
    )
    inspected_at = (data.get("inspected_at") or "").strip() or None

    # If syllabus already auto-transitioned to for_dean_approval and non-dean faculty author is endorsing student_ack
    wf_curr = syllabus_workflow.get_workflow(doc)
    if wf_curr.get("status") == "for_dean_approval" and decision == "approve":
        curr_s = syllabus_workflow.current_step(wf_curr)
        u_role = str(user.get("role") or "").strip().lower()
        u_wroles = {str(r).strip().lower() for r in (user.get("workflow_roles") or [])}
        is_dean_or_admin = (u_role in {"dean", "associate_dean", "admin"}) or bool(
            u_wroles.intersection({"dean", "associate_dean", "admin"})
        )
        step_hint = str(data.get("step") or data.get("step_key") or "").strip().lower()
        authors = courses_store.get_doc_authors(doc)
        author_unames = {(a.get("username") or "").strip().lower() for a in authors}
        u_lower = str(user.get("username") or "").strip().lower()
        is_owner_or_author = (u_lower == str(doc.get("owner") or "").strip().lower()) or (u_lower in author_unames)
        if curr_s and not is_dean_or_admin and not syllabus_workflow.user_can_act(user, doc, curr_s):
            if is_owner_or_author and step_hint in ("", "student_ack"):
                return jsonify({
                    "success": True,
                    "message": "Student acknowledgment criteria met. Syllabus has been endorsed to College Dean for approval.",
                    "workflow": syllabus_workflow.public_view(doc),
                })

    try:

        wf = syllabus_workflow.sign(
            doc,
            user,
            decision=decision,
            remarks=remarks,
            overall_recommendation=overall_rec,
            expected_hash=expected_hash,
            bypass_changes=bypass_changes,
            bypass_remarks=bypass_remarks,
            inspection_confirmed=inspection_confirmed,
            inspected_at=inspected_at,
        )

        courses_store.save_course_doc(doc)

        import notification_service
        status = wf.get("status")
        step_label = (syllabus_workflow.current_step(wf) or {}).get("label") or "Next Step"
        ccode = str(doc.get("course_code") or (doc.get("blueprint") or {}).get("metadata", {}).get("course_code") or "Course")
        signer_uname = user.get("username") or ""
        signer_name = user.get("full_name") or signer_uname or "Reviewer"
        authors = user_notifications.resolve_course_author_usernames(doc)

        if decision == "return":
            action_msg = "Syllabus returned for revision."
            notification_service.notify_syllabus_decision(doc, "return", user, remarks=remarks)
            user_notifications.notify_users(
                authors,
                event_type="syllabus_returned",
                title=f"Syllabus Returned: {ccode}",
                message=f"{signer_name} returned {ccode} for revision. Remarks: {remarks or 'See review notes.'}",
                target_ribbon="syllabus",
                target_tab="tab-syllabus",
                actor_username=signer_uname,
                actor_name=signer_name,
                doc=doc,
            )
        elif status == "approved":
            action_msg = "Syllabus approved and locked! Class record is now unlocked."
            notification_service.notify_syllabus_decision(doc, "approve", user, remarks=remarks)
            user_notifications.notify_users(
                authors,
                event_type="syllabus_approved",
                title=f"Syllabus Approved & Locked: {ccode}",
                message=f"{signer_name} approved and locked {ccode}. Class Record & Grade Scoring are now unlocked.",
                target_ribbon="syllabus",
                target_tab="tab-syllabus",
                actor_username=signer_uname,
                actor_name=signer_name,
                doc=doc,
            )
        elif status == "for_committee_chair":
            action_msg = "All committee members approved. Forwarded to Review Committee Chair for final committee endorsement."
            reviewers = syllabus_workflow.get_reviewers_for_step(doc)
            notification_service.notify_syllabus_forwarded(doc, "Review Committee Chair", reviewers, previous_signer=user, remarks=remarks)
            user_notifications.notify_users(
                reviewers,
                event_type="syllabus_review_pending",
                title=f"Committee Chair Endorsement Needed: {ccode}",
                message=f"{ccode} was endorsed by Review Committee and awaits Committee Chair sign-off.",
                target_ribbon="approvals",
                target_tab="tab-approvals",
                actor_username=signer_uname,
                actor_name=signer_name,
                doc=doc,
            )
            user_notifications.notify_users(
                authors,
                event_type="syllabus_endorsed",
                title=f"Syllabus Endorsed: {ccode}",
                message=f"{signer_name} endorsed {ccode}; forwarded to Review Committee Chair.",
                target_ribbon="syllabus",
                target_tab="tab-syllabus",
                actor_username=signer_uname,
                actor_name=signer_name,
                doc=doc,
                exclude_actor=True,
            )
        elif status == "for_committee_review":
            action_msg = "Member signature recorded. Waiting for other committee member(s) to sign."
            user_notifications.notify_users(
                authors,
                event_type="syllabus_endorsed",
                title=f"Committee Signature Recorded: {ccode}",
                message=f"{signer_name} signed {ccode}; awaiting remaining committee member(s).",
                target_ribbon="syllabus",
                target_tab="tab-syllabus",
                actor_username=signer_uname,
                actor_name=signer_name,
                doc=doc,
                exclude_actor=True,
            )
        else:
            action_msg = f"Step signed and forwarded to {step_label}."
            reviewers = syllabus_workflow.get_reviewers_for_step(doc)
            notification_service.notify_syllabus_forwarded(doc, step_label, reviewers, previous_signer=user, remarks=remarks)
            if status == "for_student_acknowledgment":
                user_notifications.notify_users(
                    authors,
                    event_type="student_ack_ready",
                    title=f"QA Counter-Signed: {ccode}",
                    message=f"{signer_name} counter-signed {ccode}. Student Acknowledgment (FM-USeP-MID-07) is now open.",
                    target_ribbon="syllabus",
                    target_tab="tab-syllabus",
                    actor_username=signer_uname,
                    actor_name=signer_name,
                    doc=doc,
                )
            else:
                user_notifications.notify_users(
                    reviewers,
                    event_type="syllabus_review_pending",
                    title=f"Syllabus Awaiting {step_label}: {ccode}",
                    message=f"{signer_name} endorsed {ccode}; now awaiting your action ({step_label}).",
                    target_ribbon="approvals",
                    target_tab="tab-approvals",
                    actor_username=signer_uname,
                    actor_name=signer_name,
                    doc=doc,
                )
                user_notifications.notify_users(
                    authors,
                    event_type="syllabus_endorsed",
                    title=f"Syllabus Forwarded to {step_label}: {ccode}",
                    message=f"{signer_name} endorsed {ccode} to {step_label}.",
                    target_ribbon="syllabus",
                    target_tab="tab-syllabus",
                    actor_username=signer_uname,
                    actor_name=signer_name,
                    doc=doc,
                    exclude_actor=True,
                ) 

        return jsonify({

            "success": True,

            "message": action_msg,

            "workflow": syllabus_workflow.public_view(doc),

        })

    except syllabus_workflow.WorkflowValidationError as ve:

        return jsonify({
            "error": str(ve),
            "code": "evaluation_form_incomplete",
            "details": getattr(ve, "details", {}),
        }), 422

    except syllabus_workflow.WorkflowConflictError as ce:

        return jsonify({"error": str(ce), **(ce.payload or {})}), 409

    except syllabus_workflow.WorkflowError as e:

        return jsonify({"error": str(e)}), 400

    except Exception as e:

        return jsonify({"error": f"Failed to persist workflow decision: {e}"}), 500











@app.route("/api/courses/<course_id>/export-evaluation-pdf", methods=["GET"])

def api_export_evaluation_pdf(course_id):

    user = current_user()

    doc = courses_store.find_course(course_id)

    if not doc:

        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    pdf_bytes = generate_syllabus_evaluation_pdf(doc, user)

    c_code = (doc.get("course_code") or "Course").replace(" ", "_")

    filename = f"{c_code}_FM-USeP-MID-02_Evaluation_Form.pdf"

    return send_file(

        io.BytesIO(pdf_bytes),

        as_attachment=True,

        download_name=filename,

        mimetype="application/pdf",

    )













# ======================================================================
# COURSE DELIVERY GANTT CHART (IDEAL VS. ACTUAL TIMELINE) APIS (STEP 3)
# ======================================================================

@app.route("/api/courses/<course_id>/gantt", methods=["GET"])
def api_get_course_gantt(course_id):
    user = current_user()
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    # Prerequisite Gating Lock: Syllabus must be approved by Dean in Step 1
    err = check_syllabus_approved_for_step(doc, "gantt")
    if err:
        return err

    import gantt_workflow
    gantt_data = gantt_workflow.get_course_gantt(doc)
    return jsonify({
        "success": True,
        "gantt": gantt_data,
    })


@app.route("/api/courses/<course_id>/gantt", methods=["PUT"])
@faculty_tools_required
def api_save_course_gantt(course_id):
    user = current_user()
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    err = check_syllabus_approved_for_step(doc, "gantt")
    if err:
        return err

    data = request.get_json(silent=True) or {}
    gantt_payload = data.get("gantt") or data

    import gantt_workflow
    updated_gantt = gantt_workflow.save_course_gantt(doc, gantt_payload)
    courses_store.save_course_doc(doc)

    return jsonify({
        "success": True,
        "message": "Course Delivery Gantt Chart updated successfully.",
        "gantt": updated_gantt,
    })


@app.route("/api/courses/<course_id>/gantt/sync", methods=["POST"])
@faculty_tools_required
def api_sync_course_gantt(course_id):
    user = current_user()
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    err = check_syllabus_approved_for_step(doc, "gantt")
    if err:
        return err

    import gantt_workflow
    synced_gantt = gantt_workflow.sync_gantt_from_syllabus(doc)
    courses_store.save_course_doc(doc)

    return jsonify({
        "success": True,
        "message": "Course Delivery Gantt Chart synchronized from syllabus learning plan.",
        "gantt": synced_gantt,
    })


# ======================================================================
# TABLE OF SPECIFICATIONS (TOS) & TOS TEST REVIEW APIS (FM-USeP-MID-03 & FM-USeP-MID-04)
# ======================================================================

@app.route("/api/courses/<course_id>/tos", methods=["GET"])
def api_get_course_tos(course_id):
    user = current_user()
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    # Prerequisite Gating Lock: Syllabus must be approved by Dean
    err = check_syllabus_approved_for_step(doc, "tos")
    if err:
        return err

    term = (request.args.get("term") or "midterm").lower()
    if term not in ["midterm", "final"]:
        term = "midterm"

    import tos_workflow
    tos = tos_workflow.get_course_tos(doc, term)
    perms = tos_workflow.get_tos_permissions(doc, term, user)

    return jsonify({
        "tos": tos,
        "permissions": perms,
        "term": term,
    })


@app.route("/api/courses/<course_id>/tos/sync", methods=["POST"])
@faculty_tools_required
def api_sync_course_tos(course_id):
    user = current_user()
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    err = check_syllabus_approved_for_step(doc, "tos")
    if err:
        return err

    data = request.get_json(silent=True) or {}
    term = (data.get("term") or "midterm").lower()
    if term not in ["midterm", "final"]:
        term = "midterm"

    import tos_workflow
    try:
        updated_tos = tos_workflow.sync_tos_from_syllabus(doc, term, user)
        courses_store.save_course_doc(doc)
        perms = tos_workflow.get_tos_permissions(doc, term, user)
        return jsonify({
            "success": True,
            "message": f"Successfully synchronized {term.title()} TOS from approved syllabus.",
            "tos": updated_tos,
            "permissions": perms,
            "term": term,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/courses/<course_id>/tos", methods=["PUT"])
@faculty_tools_required
def api_save_course_tos(course_id):
    user = current_user()
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    err = check_syllabus_approved_for_step(doc, "tos")
    if err:
        return err

    data = request.get_json(silent=True) or {}
    term = (data.get("term") or "midterm").lower()
    tos_payload = data.get("tos") or {}

    import tos_workflow
    try:
        updated_tos = tos_workflow.save_tos_draft(doc, term, tos_payload, user)
        courses_store.save_course_doc(doc)
        perms = tos_workflow.get_tos_permissions(doc, term, user)
        return jsonify({
            "success": True,
            "message": f"{term.title()} TOS draft saved successfully.",
            "tos": updated_tos,
            "permissions": perms,
            "term": term,
        })
    except PermissionError as pe:
        return jsonify({"error": str(pe)}), 403
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/courses/<course_id>/tos/submit", methods=["POST"])
@faculty_tools_required
def api_submit_course_tos(course_id):
    user = current_user()
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    err = check_syllabus_approved_for_step(doc, "tos")
    if err:
        return err

    data = request.get_json(silent=True) or {}
    term = (data.get("term") or "midterm").lower()
    signature_data = data.get("signature_data")

    import tos_workflow
    try:
        updated_tos = tos_workflow.submit_tos_to_committee(doc, term, user, signature_data)
        courses_store.save_course_doc(doc)
        perms = tos_workflow.get_tos_permissions(doc, term, user)
        return jsonify({
            "success": True,
            "message": f"{term.title()} TOS submitted to Review Committee with faculty digital signature.",
            "tos": updated_tos,
            "permissions": perms,
            "term": term,
        })
    except PermissionError as pe:
        return jsonify({"error": str(pe)}), 403
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/courses/<course_id>/tos/review", methods=["POST"])
def api_review_course_tos(course_id):
    user = current_user()
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    err = check_syllabus_approved_for_step(doc, "tos")
    if err:
        return err

    data = request.get_json(silent=True) or {}
    term = (data.get("term") or "midterm").lower()
    comments = data.get("comments", "")
    recommendation = data.get("recommendation", "approved_without_revision")
    signature_data = data.get("signature_data")
    decision = data.get("decision", "approved")
    remarks = data.get("remarks", "")

    import tos_workflow
    try:
        updated_tos = tos_workflow.review_tos_committee(
            doc, term, user, comments=comments, recommendation=recommendation,
            signature_data=signature_data, decision=decision, remarks=remarks
        )
        courses_store.save_course_doc(doc)
        perms = tos_workflow.get_tos_permissions(doc, term, user)
        return jsonify({
            "success": True,
            "message": f"TOS Review recorded ({decision}).",
            "tos": updated_tos,
            "permissions": perms,
            "term": term,
        })
    except PermissionError as pe:
        return jsonify({"error": str(pe)}), 403
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/courses/<course_id>/tos/endorse", methods=["POST"])
def api_endorse_course_tos(course_id):
    user = current_user()
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    err = check_syllabus_approved_for_step(doc, "tos")
    if err:
        return err

    data = request.get_json(silent=True) or {}
    term = (data.get("term") or "midterm").lower()
    signature_data = data.get("signature_data")
    decision = data.get("decision", "approved")
    remarks = data.get("remarks", "")

    import tos_workflow
    try:
        updated_tos = tos_workflow.endorse_tos_chair(
            doc, term, user, signature_data=signature_data, decision=decision, remarks=remarks
        )
        courses_store.save_course_doc(doc)
        perms = tos_workflow.get_tos_permissions(doc, term, user)
        return jsonify({
            "success": True,
            "message": f"TOS Endorsement recorded ({decision}).",
            "tos": updated_tos,
            "permissions": perms,
            "term": term,
        })
    except PermissionError as pe:
        return jsonify({"error": str(pe)}), 403
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/courses/<course_id>/tos/qa-review", methods=["POST"])
def api_qa_review_course_tos(course_id):
    user = current_user()
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    err = check_syllabus_approved_for_step(doc, "tos")
    if err:
        return err

    data = request.get_json(silent=True) or {}
    term = (data.get("term") or "midterm").lower()
    signature_data = data.get("signature_data")
    decision = data.get("decision", "approved")
    remarks = data.get("remarks", "")

    import tos_workflow
    try:
        updated_tos = tos_workflow.signoff_tos_qa(
            doc, term, user, signature_data=signature_data, decision=decision, remarks=remarks
        )
        courses_store.save_course_doc(doc)
        perms = tos_workflow.get_tos_permissions(doc, term, user)
        return jsonify({
            "success": True,
            "message": f"TOS QA Verification recorded ({decision}).",
            "tos": updated_tos,
            "permissions": perms,
            "term": term,
        })
    except PermissionError as pe:
        return jsonify({"error": str(pe)}), 403
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/courses/<course_id>/tos/approve", methods=["POST"])
def api_approve_course_tos(course_id):
    user = current_user()
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    err = check_syllabus_approved_for_step(doc, "tos")
    if err:
        return err

    data = request.get_json(silent=True) or {}
    term = (data.get("term") or "midterm").lower()
    signature_data = data.get("signature_data")
    decision = data.get("decision", "approved")
    remarks = data.get("remarks", "")

    import tos_workflow
    try:
        updated_tos = tos_workflow.approve_tos_dean(
            doc, term, user, signature_data=signature_data, decision=decision, remarks=remarks
        )
        courses_store.save_course_doc(doc)
        perms = tos_workflow.get_tos_permissions(doc, term, user)
        return jsonify({
            "success": True,
            "message": f"TOS officially approved and locked by College Dean.",
            "tos": updated_tos,
            "permissions": perms,
            "term": term,
        })
    except PermissionError as pe:
        return jsonify({"error": str(pe)}), 403
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/courses/<course_id>/tos/export-pdf", methods=["GET"])
def api_export_tos_pdf(course_id):
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    err = check_syllabus_approved_for_step(doc, "tos")
    if err:
        return err

    term = (request.args.get("term") or "midterm").lower()
    import tos_pdf_generator
    try:
        pdf_bytes = tos_pdf_generator.generate_tos_pdf_bytes(doc, term)
        c_code = (doc.get("course_code") or "Course").replace(" ", "_")
        filename = f"{c_code}_{term.title()}_FM-USeP-MID-03_Table_of_Specifications.pdf"
        return send_file(
            io.BytesIO(pdf_bytes),
            as_attachment=True,
            download_name=filename,
            mimetype="application/pdf",
        )
    except Exception as e:
        return jsonify({"error": f"Failed to generate TOS PDF: {str(e)}"}), 500


@app.route("/api/courses/<course_id>/tos/export-review-pdf", methods=["GET"])
def api_export_tos_review_pdf(course_id):
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    err = check_syllabus_approved_for_step(doc, "tos")
    if err:
        return err

    term = (request.args.get("term") or "midterm").lower()
    import tos_pdf_generator
    try:
        pdf_bytes = tos_pdf_generator.generate_tos_review_form_pdf_bytes(doc, term)
        c_code = (doc.get("course_code") or "Course").replace(" ", "_")
        filename = f"{c_code}_{term.title()}_FM-USeP-MID-04_TOS_Test_Review_Form.pdf"
        return send_file(
            io.BytesIO(pdf_bytes),
            as_attachment=True,
            download_name=filename,
            mimetype="application/pdf",
        )
    except Exception as e:
        return jsonify({"error": f"Failed to generate TOS Test Review Form PDF: {str(e)}"}), 500



@app.route("/api/courses/<course_id>/export-clo-report-excel", methods=["GET"])
def api_export_course_clo_report_excel(course_id):
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404
    err = check_syllabus_approved_for_step(doc, 6)
    if err:
        return err
    bp_dict = doc.get("blueprint") or {}
    bp = SyllabusBlueprint.from_dict(bp_dict)
    excel_bytes = generate_clo_evaluation_excel_bytes(bp, doc=doc)
    c_code = (doc.get("course_code") or "Course").replace(" ", "_")
    filename = f"{c_code}_FM-USeP-MID-10_CLO_Evaluation_Result.xlsx"
    return send_file(
        io.BytesIO(excel_bytes),
        as_attachment=True,
        download_name=filename,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.route("/api/courses/<course_id>/export-clo-report-pdf", methods=["GET"])
def api_export_course_clo_report_pdf(course_id):
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404
    err = check_syllabus_approved_for_step(doc, 6)
    if err:
        return err
    bp_dict = doc.get("blueprint") or {}
    bp = SyllabusBlueprint.from_dict(bp_dict)
    pdf_bytes = generate_clo_report_pdf_bytes(bp, doc=doc)
    c_code = (doc.get("course_code") or "Course").replace(" ", "_")
    filename = f"{c_code}_FM-USeP-MID-10_CLO_Report.pdf"
    return send_file(
        io.BytesIO(pdf_bytes),
        as_attachment=True,
        download_name=filename,
        mimetype="application/pdf",
    )


@app.route("/api/courses/<course_id>/export-pdf", methods=["GET"])

def api_export_course_syllabus_pdf(course_id):

    doc = courses_store.find_course(course_id)

    if not doc:

        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    bp_dict = doc.get("blueprint") or {}

    bp = SyllabusBlueprint.from_dict(bp_dict)

    pdf_bytes = generate_usep_syllabus_pdf(bp, doc)

    c_code = (doc.get("course_code") or "Course").replace(" ", "_")

    sec = (doc.get("section") or "1A").replace(" ", "_")

    filename = f"{c_code}_{sec}_USeP_Course_Syllabus.pdf"

    return send_file(

        io.BytesIO(pdf_bytes),

        as_attachment=True,

        download_name=filename,

        mimetype="application/pdf",

    )


def _notify_student_ack_threshold_if_transitioned(
    doc: Dict[str, Any],
    stats: Optional[Dict[str, Any]] = None,
    actor: Optional[Dict[str, Any]] = None,
) -> None:
    """Persists deduplicated in-app notifications to Dean and course authors when >=80% acks advance to Dean."""
    try:
        wf = doc.get("workflow") if isinstance(doc.get("workflow"), dict) else {}
        cid = str(doc.get("id") or doc.get("course_id") or "")
        bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
        meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
        ccode = str(doc.get("course_code") or meta.get("course_code") or "Course")
        st = stats or syllabus_workflow.get_student_acknowledgment_stats(doc)
        acked = st.get("total_acknowledged", 0)
        total = st.get("total_students", 0)
        pct = st.get("percentage", 0.0)
        dedupe_key = f"ack_80_{cid}_cycle{wf.get('cycle', 1)}"
        actor_uname = (actor or {}).get("username") or "system"
        actor_name = (actor or {}).get("full_name") or actor_uname

        dean_users = syllabus_workflow.get_reviewers_for_step(doc) or user_notifications.resolve_dean_usernames()
        user_notifications.notify_users(
            dean_users,
            event_type="student_ack_threshold_met",
            title=f"Dean Approval Ready: {ccode}",
            message=f"{ccode} reached {acked}/{total} ({pct}%) student acknowledgments and is ready for Dean approval.",
            target_ribbon="approvals",
            target_tab="tab-approvals",
            actor_username=actor_uname,
            actor_name=actor_name,
            dedupe_key=dedupe_key,
            doc=doc,
        )
        authors = user_notifications.resolve_course_author_usernames(doc)
        user_notifications.notify_users(
            authors,
            event_type="student_ack_threshold_met",
            title=f"80% Student Acknowledgment Met: {ccode}",
            message=f"{ccode} reached {acked}/{total} ({pct}%) student acknowledgments and was endorsed to the College Dean.",
            target_ribbon="syllabus",
            target_tab="tab-syllabus",
            actor_username=actor_uname,
            actor_name=actor_name,
            dedupe_key=dedupe_key,
            doc=doc,
        )
    except Exception:
        pass


@app.route("/api/notifications", methods=["GET"])
def api_get_notifications():
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401
    try:
        limit = min(100, max(1, int(request.args.get("limit", 40))))
    except (TypeError, ValueError):
        limit = 40
    data = user_notifications.list_for_user(user["username"], user=user, limit=limit)
    return jsonify({"success": True, **data})


@app.route("/api/notifications/<notif_id>/read", methods=["POST"])
def api_mark_notification_read(notif_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401
    ok = user_notifications.mark_read(user["username"], notif_id)
    if not ok:
        return jsonify({"error": "Notification not found."}), 404
    return jsonify({"success": True, "id": notif_id})


@app.route("/api/notifications/read-all", methods=["POST"])
def api_mark_all_notifications_read():
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401
    count = user_notifications.mark_all_read(user["username"])
    return jsonify({"success": True, "marked_count": count})


@app.route("/api/courses/<course_id>/student-acknowledgment", methods=["GET", "POST"])
def api_course_student_acknowledgment(course_id):
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    bp_dict = doc.get("blueprint") or {}
    students = bp_dict.get("students") or []
    acks, _, _ = syllabus_workflow._collect_active_student_acknowledgments(doc)
    user = current_user()

    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        student_id = (data.get("student_id") or "").strip()
        student_name = (data.get("student_name") or data.get("name") or "").strip()
        sig_data = (data.get("signature_data") or "").strip()
        email = (data.get("email") or "").strip()
        comment = (data.get("comment") or "").strip()
        now_ts = time_utils.now_iso()

        if not student_name:
            return jsonify({"error": "Student name is required."}), 400

        new_ack = {
            "student_id": student_id,
            "student_name": student_name,
            "email": email,
            "signature_data": sig_data,
            "acknowledged_at": now_ts,
            "date": now_ts[:10],
            "ip_address": request.remote_addr or "",
            "comment": comment,
        }

        norm_sid = _norm_ack_id(student_id)
        norm_sname = _norm_ack_name(student_name)
        updated = False
        for idx, a in enumerate(acks):
            if (norm_sid and _norm_ack_id(a.get("student_id")) == norm_sid) or (
                norm_sname and _norm_ack_name(a.get("student_name") or a.get("name")) == norm_sname
            ):
                acks[idx] = new_ack
                updated = True
                break
        if not updated:
            acks.append(new_ack)

        doc["student_acknowledgments"] = acks
        if "workflow" in doc and isinstance(doc["workflow"], dict):
            doc["workflow"]["student_acknowledgments"] = acks
        if "blueprint" in doc and isinstance(doc["blueprint"], dict):
            doc["blueprint"]["student_acknowledgments"] = acks

        if student_id:
            try:
                import student_store
                all_sts = student_store._load_students()
                st_entry = all_sts.get(student_id)
                if not st_entry:
                    for k, v in all_sts.items():
                        if _norm_ack_id(k) == norm_sid or _norm_ack_id(v.get("student_id")) == norm_sid:
                            st_entry = v
                            break
                if st_entry:
                    syl_acks = st_entry.setdefault("syllabus_acknowledgments", {})
                    syl_acks[course_id] = new_ack
                    if sig_data:
                        st_entry["signature_data"] = sig_data
                        st_entry["signature_updated_at"] = now_ts
                    student_store._save_students(all_sts)
            except Exception as _e:
                logger.debug("Error updating student_store in student-acknowledgment POST: %s", _e)

        triggered_by = (user or {}).get("username", "system")
        try:
            transitioned, stats = syllabus_workflow.sync_student_ack_threshold_transition(
                doc,
                triggered_by=triggered_by,
                persist_fn=courses_store.save_course_doc,
            )
            if not transitioned:
                courses_store.save_course_doc(doc)
        except Exception as _persist_err:
            return jsonify({"error": f"Failed to persist student acknowledgment: {_persist_err}"}), 500
        if transitioned:
            _notify_student_ack_threshold_if_transitioned(doc, stats=stats, actor=user)
        msg_suffix = (
            " 80% threshold reached: Automatically endorsed to Dean for approval!"
            if transitioned
            else ""
        )

        wf_view = syllabus_workflow.public_view(doc)
        if user:
            can_act = syllabus_workflow.user_can_act(user, doc)
            wf_view["can_sign"] = can_act
            wf_view["user_can_act"] = can_act
        bypass_perms = _attach_ack_bypass_fields(wf_view, doc, user)
        resp = jsonify({
            "success": True,
            "message": f"Syllabus acknowledgment recorded for {student_name}! {msg_suffix}".strip(),
            "acknowledgments": acks,
            "total_acknowledged": stats["total_acknowledged"],
            "total_students": stats["total_students"],
            "student_ack_stats": stats,
            "workflow": wf_view,
            "can_request_bypass": bypass_perms["can_request_bypass"],
            "can_request_ack_bypass": bypass_perms["can_request_ack_bypass"],
            "can_withdraw_bypass": bypass_perms["can_withdraw_bypass"],
            "can_review_bypass": bypass_perms["can_review_bypass"],
            "can_review_ack_bypass": bypass_perms["can_review_ack_bypass"],
            "bypass_block_reason": bypass_perms["bypass_block_reason"],
            "bypass_status": bypass_perms["bypass_status"],
            "bypass_request": bypass_perms["bypass_request"],
        })
        resp.headers["Cache-Control"] = "private, no-cache, no-store, must-revalidate"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
        return resp

    try:
        _, stats = syllabus_workflow.sync_student_ack_threshold_transition(
            doc,
            persist_fn=courses_store.save_course_doc,
        )
    except Exception as _sync_err:
        app.logger.warning("Retroactive student-ack transition persist failed for %s: %s", course_id, _sync_err)
        stats = syllabus_workflow.get_student_acknowledgment_stats(doc)

    # Combined roster view mapping each enrolled student to acknowledgment status, signature, and comments
    removed_ids = {_norm_ack_id(x) for x in (bp_dict.get("removed_student_ids") or []) if _norm_ack_id(x)}
    ack_by_id = {_norm_ack_id(a.get("student_id")): a for a in acks if _norm_ack_id(a.get("student_id"))}
    ack_by_name = {_norm_ack_name(a.get("student_name") or a.get("name")): a for a in acks if _norm_ack_name(a.get("student_name") or a.get("name"))}

    roster = []
    seen_roster_ids = set()
    for s in students:
        if not isinstance(s, dict):
            continue
        sid = str(s.get("student_id") or "").strip()
        nsid = _norm_ack_id(sid)
        if nsid and nsid in removed_ids:
            continue
        if nsid:
            if nsid in seen_roster_ids:
                continue
            seen_roster_ids.add(nsid)
        sname = str(s.get("name") or "").strip()
        if not sname:
            last = s.get("last_name") or ""
            first = s.get("first_name") or ""
            sname = f"{last}, {first}".strip(", ") if (last or first) else sid

        ack = ack_by_id.get(nsid) if nsid else None
        if ack is None:
            for nm_var in syllabus_workflow._student_name_variants(s):
                if nm_var in ack_by_name:
                    ack = ack_by_name[nm_var]
                    break
        roster.append({
            "student_id": sid,
            "name": sname,
            "last_name": s.get("last_name") or "",
            "first_name": s.get("first_name") or "",
            "program_year": s.get("program_year") or s.get("section") or "",
            "email": s.get("email") or "",
            "is_acknowledged": ack is not None,
            "acknowledged_at": ack.get("acknowledged_at") if ack else None,
            "signature_data": ack.get("signature_data") if ack else None,
            "comment": ack.get("comment", "") if ack else "",
        })

    if not roster:
        for a in acks:
            asid = _norm_ack_id(a.get("student_id"))
            if asid and asid in removed_ids:
                continue
            if asid and asid in seen_roster_ids:
                continue
            if asid:
                seen_roster_ids.add(asid)
            roster.append({
                "student_id": a.get("student_id") or "",
                "name": a.get("student_name") or "",
                "last_name": "",
                "first_name": "",
                "program_year": "",
                "email": a.get("email") or "",
                "is_acknowledged": True,
                "acknowledged_at": a.get("acknowledged_at"),
                "signature_data": a.get("signature_data"),
                "comment": a.get("comment", ""),
            })

    wf_view = syllabus_workflow.public_view(doc)
    if user:
        can_act = syllabus_workflow.user_can_act(user, doc)
        wf_view["can_sign"] = can_act
        wf_view["user_can_act"] = can_act
    bypass_perms = _attach_ack_bypass_fields(wf_view, doc, user)

    resp = jsonify({
        "course_id": course_id,
        "course_code": doc.get("course_code"),
        "course_title": doc.get("course_title"),
        "section": doc.get("section"),
        "semester_ay": doc.get("semester_ay"),
        "is_approved": (doc.get("workflow") or {}).get("status") == "approved",
        "workflow": wf_view,
        "student_ack_stats": stats,
        "students": students,
        "roster": roster,
        "acknowledgments": acks,
        "total_students": stats["total_students"],
        "total_acknowledged": stats["total_acknowledged"],
        "can_request_bypass": bypass_perms["can_request_bypass"],
        "can_request_ack_bypass": bypass_perms["can_request_ack_bypass"],
        "can_withdraw_bypass": bypass_perms["can_withdraw_bypass"],
        "can_review_bypass": bypass_perms["can_review_bypass"],
        "can_review_ack_bypass": bypass_perms["can_review_ack_bypass"],
        "bypass_block_reason": bypass_perms["bypass_block_reason"],
        "bypass_status": bypass_perms["bypass_status"],
        "bypass_request": bypass_perms["bypass_request"],
    })
    resp.headers["Cache-Control"] = "private, no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


def _norm_ack_id(val: str) -> str:
    return re.sub(r"[\s\-_]+", "", str(val or "").strip().lower())


def _norm_ack_name(val: str) -> str:
    s = re.sub(r"[^a-z0-9\s,]", " ", str(val or "").strip().lower())
    return re.sub(r"\s+", " ", s).strip()


def _parse_signed_rows_from_tabular(df) -> list:
    """Extracts acknowledgment rows from a CSV/Excel DataFrame."""
    df = df.copy()
    df.columns = [str(c).strip().lower() for c in df.columns]
    cols = set(df.columns)

    def _pick(row, candidates, default=""):
        for c in candidates:
            if c in cols:
                v = row.get(c)
                if pd.notna(v) and str(v).strip() not in ("", "nan", "None"):
                    return str(v).strip()
        return default

    out = []
    for _, row in df.iterrows():
        sid = _pick(row, ["student_id", "id", "id #", "id_no", "student no", "student number", "id number"])
        last = _pick(row, ["last_name", "lastname", "surname"])
        first = _pick(row, ["first_name", "firstname", "given name"])
        full = _pick(row, ["student_name", "name", "full_name", "student name"])
        if not full and (last or first):
            full = f"{last}, {first}".strip(", ")
        if not sid and not full:
            continue

        status_raw = _pick(row, ["status", "signed", "acknowledged", "acknowledgment", "is_acknowledged", "signature", "e-signature", "e_signature"])
        date_raw = _pick(row, ["acknowledged_at", "date", "date_signed", "signed_at", "timestamp"])
        comment = _pick(row, ["comment", "comments", "feedback", "remarks"])
        sig_data = _pick(row, ["signature_data", "signature_url"])
        email = _pick(row, ["email", "email_address"])

        st_low = status_raw.lower()
        explicitly_unsigned = any(tok in st_low for tok in ("pending", "unsigned", "not signed", "no", "false", "0", "awaiting"))
        if status_raw and explicitly_unsigned:
            continue
        out.append({
            "student_id": sid,
            "student_name": full,
            "last_name": last,
            "first_name": first,
            "acknowledged_at": date_raw,
            "comment": comment,
            "signature_data": sig_data,
            "email": email,
        })
    return out


def _extract_signed_rows_from_pdf(file_bytes: bytes, roster_students: list) -> list:
    """Extracts signed student IDs/names from a signed FM-USeP-MID-07 PDF via pdfplumber."""
    import pdfplumber
    extracted_lines = []
    out = []
    with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
        for page in pdf.pages:
            txt = page.extract_text() or ""
            extracted_lines.extend([ln.strip() for ln in txt.splitlines() if ln.strip()])
            for tbl in (page.extract_tables() or []):
                for r in tbl:
                    cells = [str(c or "").strip() for c in (r or [])]
                    joined = " | ".join(c for c in cells if c)
                    if joined:
                        extracted_lines.append(joined)

    full_text = "\n".join(extracted_lines)
    text_low = full_text.lower()
    seen_ids = set()

    # 1. Match known enrolled students appearing alongside signed/date markers or inside table rows
    for st in roster_students:
        sid = str(st.get("student_id") or "").strip()
        last = str(st.get("last_name") or "").strip()
        first = str(st.get("first_name") or "").strip()
        sname = str(st.get("name") or f"{last}, {first}".strip(", ")).strip()
        if not sid and not sname:
            continue
        sid_hit = bool(sid and (sid.lower() in text_low or _norm_ack_id(sid) in _norm_ack_id(text_low)))
        name_hit = bool(last and len(last) > 2 and last.lower() in text_low and (not first or first.split()[0].lower() in text_low))
        if sid_hit or name_hit:
            # Skip rows explicitly marked Pending / Awaiting on the line containing this ID/name
            line_match = [ln for ln in extracted_lines if (sid and sid.lower() in ln.lower()) or (last and last.lower() in ln.lower())]
            if line_match and all(any(w in ln.lower() for w in ("pending", "awaiting", "unsigned")) for ln in line_match):
                continue
            key = _norm_ack_id(sid) or _norm_ack_name(sname)
            if key not in seen_ids:
                seen_ids.add(key)
                date_m = re.search(r"(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4})", " ".join(line_match))
                out.append({
                    "student_id": sid,
                    "student_name": sname,
                    "acknowledged_at": date_m.group(1) if date_m else "",
                    "comment": "",
                    "signature_data": "",
                })

    # 2. Catch explicit student ID patterns in PDF (e.g. 2023-00011) if roster was partial
    for ln in extracted_lines:
        if any(w in ln.lower() for w in ("pending", "awaiting", "unsigned")):
            continue
        id_m = re.search(r"\b(20\d{2}-\d{4,6})\b", ln)
        if id_m:
            sid = id_m.group(1)
            key = _norm_ack_id(sid)
            if key not in seen_ids:
                seen_ids.add(key)
                date_m = re.search(r"(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4})", ln)
                out.append({
                    "student_id": sid,
                    "student_name": sid,
                    "acknowledged_at": date_m.group(1) if date_m else "",
                    "comment": "",
                    "signature_data": "",
                })
    return out


@app.route("/api/courses/<course_id>/student-acknowledgment/import", methods=["POST"])
@faculty_tools_required
def api_import_course_student_acknowledgment(course_id):
    """
    Imports an existing signed Student Acknowledgment file (FM-USeP-MID-07) in .csv, .xlsx,
    .pdf, or scanned image (.png/.jpg/.jpeg/.webp) format, matches enrolled students, and
    records verified acknowledgments & workflow endorsement across stores.
    """
    import base64
    import json as _json

    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    if "file" not in request.files or not request.files["file"].filename:
        return jsonify({"error": "No signed acknowledgment file was uploaded."}), 400

    f = request.files["file"]
    filename = os.path.basename(f.filename)
    ext = os.path.splitext(filename)[1].lower()
    raw_bytes = f.read()
    if not raw_bytes:
        return jsonify({"error": "Uploaded file is empty."}), 400

    bp_dict = doc.setdefault("blueprint", {})
    students = bp_dict.setdefault("students", [])
    acks = list(doc.get("student_acknowledgments") or (doc.get("workflow") or {}).get("student_acknowledgments") or [])

    enroll_unlisted = str(request.form.get("enroll_unlisted") or "").strip().lower() in ("1", "true", "yes")
    mark_all_on_scan = str(request.form.get("mark_all_on_scan") or "").strip().lower() in ("1", "true", "yes")
    selected_ids_raw = (request.form.get("selected_student_ids") or "").strip()
    gemini_key = (request.form.get("gemini_api_key") or os.environ.get("GEMINI_API_KEY") or "").strip()

    parsed_rows = []
    scan_preview_sig = ""

    try:
        if ext == ".csv":
            df = pd.read_csv(io.BytesIO(raw_bytes))
            parsed_rows = _parse_signed_rows_from_tabular(df)
        elif ext in (".xlsx", ".xls"):
            df = pd.read_excel(io.BytesIO(raw_bytes))
            parsed_rows = _parse_signed_rows_from_tabular(df)
        elif ext == ".pdf":
            parsed_rows = _extract_signed_rows_from_pdf(raw_bytes, students)
        elif ext in (".png", ".jpg", ".jpeg", ".webp"):
            mime = "image/png" if ext == ".png" else ("image/webp" if ext == ".webp" else "image/jpeg")
            if len(raw_bytes) <= 220_000:
                scan_preview_sig = f"data:{mime};base64," + base64.b64encode(raw_bytes).decode("ascii")
            # Try Gemini Vision OCR if key available
            if gemini_key:
                try:
                    import requests as _req
                    b64_img = base64.b64encode(raw_bytes).decode("ascii")
                    prompt = (
                        "Extract all signed students from this scanned USeP FM-USeP-MID-07 Student Acknowledgment sheet. "
                        "Return ONLY valid JSON array of objects with keys: student_id, student_name, acknowledged_at, signed (boolean), comment. "
                        "Include only rows that have a signature or checkmark."
                    )
                    resp_g = _req.post(
                        f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={gemini_key}",
                        json={"contents": [{"parts": [{"text": prompt}, {"inline_data": {"mime_type": mime, "data": b64_img}}]}]},
                        timeout=45,
                    )
                    if resp_g.ok:
                        cand_txt = resp_g.json().get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                        cand_txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", cand_txt.strip(), flags=re.IGNORECASE)
                        items = _json.loads(cand_txt)
                        if isinstance(items, list):
                            for it in items:
                                if isinstance(it, dict) and it.get("signed", True):
                                    parsed_rows.append({
                                        "student_id": str(it.get("student_id") or "").strip(),
                                        "student_name": str(it.get("student_name") or "").strip(),
                                        "acknowledged_at": str(it.get("acknowledged_at") or "").strip(),
                                        "comment": str(it.get("comment") or "").strip(),
                                        "signature_data": scan_preview_sig,
                                    })
                except Exception as _ocr_err:
                    logger.debug("Gemini scan acknowledgment fallback: %s", _ocr_err)

            if not parsed_rows and selected_ids_raw:
                try:
                    sel_ids = _json.loads(selected_ids_raw)
                except Exception:
                    sel_ids = [s.strip() for s in selected_ids_raw.split(",") if s.strip()]
                sel_norm = {_norm_ack_id(x) for x in sel_ids}
                for st in students:
                    sid = str(st.get("student_id") or "").strip()
                    if _norm_ack_id(sid) in sel_norm:
                        parsed_rows.append({
                            "student_id": sid,
                            "student_name": st.get("name") or f"{st.get('last_name', '')}, {st.get('first_name', '')}".strip(", "),
                            "acknowledged_at": "",
                            "comment": f"Signed file attached: {filename}",
                            "signature_data": scan_preview_sig,
                        })
            elif not parsed_rows and mark_all_on_scan:
                for st in students:
                    sid = str(st.get("student_id") or "").strip()
                    parsed_rows.append({
                        "student_id": sid,
                        "student_name": st.get("name") or f"{st.get('last_name', '')}, {st.get('first_name', '')}".strip(", "),
                        "acknowledged_at": "",
                        "comment": f"Verified signed sheet: {filename}",
                        "signature_data": scan_preview_sig,
                    })
        else:
            return jsonify({"error": f"Unsupported file type '{ext}'. Upload .csv, .xlsx, .pdf, or a scanned image (.png, .jpg, .webp)."}), 400
    except Exception as exc:
        logger.warning("Failed to parse signed acknowledgment file %s: %s", filename, exc)
        return jsonify({"error": f"Could not read signed acknowledgment file: {exc}"}), 400

    # Index existing roster & acknowledgments
    roster_by_id = {_norm_ack_id(s.get("student_id")): s for s in students if s.get("student_id")}
    roster_by_name = {}
    for s in students:
        nm = s.get("name") or f"{s.get('last_name', '')}, {s.get('first_name', '')}".strip(", ")
        if nm:
            roster_by_name[_norm_ack_name(nm)] = s
        first_last = f"{s.get('first_name', '')} {s.get('last_name', '')}".strip()
        if first_last:
            roster_by_name[_norm_ack_name(first_last)] = s

    now_ts = time_utils.now_iso()
    imported_count = 0
    matched_existing_count = 0
    added_students_count = 0
    skipped_rows = []

    for row in parsed_rows:
        raw_sid = str(row.get("student_id") or "").strip()
        raw_name = str(row.get("student_name") or "").strip()
        st_obj = roster_by_id.get(_norm_ack_id(raw_sid)) or roster_by_name.get(_norm_ack_name(raw_name))

        if st_obj:
            matched_existing_count += 1
            sid = str(st_obj.get("student_id") or raw_sid).strip()
            sname = str(st_obj.get("name") or f"{st_obj.get('last_name', '')}, {st_obj.get('first_name', '')}".strip(", ") or raw_name or sid).strip()
            email = str(row.get("email") or st_obj.get("email") or "").strip()
        elif enroll_unlisted and raw_sid and raw_name:
            if "," in raw_name:
                last_n, first_n = [p.strip() for p in raw_name.split(",", 1)]
            else:
                parts = raw_name.split()
                last_n = parts[-1] if parts else raw_name
                first_n = " ".join(parts[:-1]) if len(parts) > 1 else ""
            new_st = {
                "student_id": raw_sid,
                "last_name": row.get("last_name") or last_n,
                "first_name": row.get("first_name") or first_n,
                "name": raw_name,
                "program_year": doc.get("section") or "",
                "email": str(row.get("email") or "").strip(),
                "scores": {},
            }
            students.append(new_st)
            roster_by_id[_norm_ack_id(raw_sid)] = new_st
            sid = raw_sid
            sname = raw_name
            email = new_st["email"]
            added_students_count += 1
        else:
            skipped_rows.append(raw_sid or raw_name or "Unknown row")
            continue

        ack_ts = str(row.get("acknowledged_at") or "").strip() or now_ts
        if len(ack_ts) == 10 and ack_ts.count("-") == 2:
            ack_ts = f"{ack_ts}T08:00:00"
        new_ack = {
            "student_id": sid,
            "student_name": sname,
            "email": email,
            "signature_data": row.get("signature_data") or scan_preview_sig or "",
            "acknowledged_at": ack_ts,
            "date": ack_ts[:10],
            "ip_address": request.remote_addr or "",
            "comment": str(row.get("comment") or f"Imported from signed file ({filename})").strip(),
            "source": "imported_file",
            "import_filename": filename,
        }

        replaced = False
        for idx, ex in enumerate(acks):
            if (_norm_ack_id(sid) and _norm_ack_id(ex.get("student_id")) == _norm_ack_id(sid)) or (
                _norm_ack_name(sname) and _norm_ack_name(ex.get("student_name")) == _norm_ack_name(sname)
            ):
                if not new_ack["signature_data"] and ex.get("signature_data"):
                    new_ack["signature_data"] = ex["signature_data"]
                acks[idx] = new_ack
                replaced = True
                break
        if not replaced:
            acks.append(new_ack)
        imported_count += 1

        try:
            all_sts = student_store._load_students()
            st_entry = all_sts.get(sid)
            if not st_entry:
                for k, v in all_sts.items():
                    if _norm_ack_id(k) == _norm_ack_id(sid):
                        st_entry = v
                        break
            if st_entry:
                st_entry.setdefault("syllabus_acknowledgments", {})[course_id] = new_ack
                if new_ack["signature_data"]:
                    st_entry["signature_data"] = new_ack["signature_data"]
                    st_entry["signature_updated_at"] = now_ts
                student_store._save_students(all_sts)
        except Exception as _st_err:
            logger.debug("student_store sync on MID-07 import skipped: %s", _st_err)

    doc["student_acknowledgments"] = acks
    if isinstance(doc.get("workflow"), dict):
        doc["workflow"]["student_acknowledgments"] = acks
    if isinstance(doc.get("blueprint"), dict):
        doc["blueprint"]["student_acknowledgments"] = acks
        doc["blueprint"]["students"] = students

    user = current_user()
    triggered_by = (user or {}).get("username", "faculty")
    pre_stats = syllabus_workflow.get_student_acknowledgment_stats(doc)
    try:
        _transitioned, stats = syllabus_workflow.sync_student_ack_threshold_transition(
            doc,
            triggered_by=triggered_by,
            persist_fn=courses_store.save_course_doc,
            remarks=(
                f"Imported signed file '{filename}': "
                f"{pre_stats['total_acknowledged']}/{pre_stats['total_students']} signed "
                f"({pre_stats['percentage']}%). Automatically endorsed to Dean for approval."
            ),
        )
        if not _transitioned:
            courses_store.save_course_doc(doc)
        else:
            _notify_student_ack_threshold_if_transitioned(doc, stats=stats, actor=user)
    except Exception as _persist_err:
        return jsonify({"error": f"Failed to persist imported student acknowledgments: {_persist_err}"}), 500
    wf_view = syllabus_workflow.public_view(doc)
    if user:
        can_act = syllabus_workflow.user_can_act(user, doc)
        wf_view["can_sign"] = can_act
        wf_view["user_can_act"] = can_act

    return jsonify({
        "success": True,
        "filename": filename,
        "imported_count": imported_count,
        "matched_existing_count": matched_existing_count,
        "added_students_count": added_students_count,
        "skipped_count": len(skipped_rows),
        "needs_scan_selection": (ext in (".png", ".jpg", ".jpeg", ".webp") and imported_count == 0 and len(students) > 0),
        "acknowledgments": acks,
        "total_acknowledged": stats.get("total_acknowledged", len(acks)),
        "total_students": stats.get("total_students", len(students)),
        "student_ack_stats": stats,
        "workflow": wf_view,
        "message": (
            f"Imported {imported_count} signed acknowledgment record(s) from {filename}."
            if imported_count > 0
            else f"No matching signed rows auto-detected in {filename}. Use manual selection or upload CSV/XLSX/PDF."
        ),
    })


import student_store


@app.route("/api/roster-template.csv", methods=["GET"])
def api_download_roster_template():
    csv_data = (
        "student_id,last_name,first_name,program_year,email\n"
        "2024-00101,Dela Cruz,Juan,BSEE 3A,2024-00101@usep.edu.ph\n"
        "2024-00102,Santos,Maria,BSEE 3A,2024-00102@usep.edu.ph\n"
        "2024-00103,Reyes,Pedro,BSEE 3A,2024-00103@usep.edu.ph\n"
    )
    return send_file(
        io.BytesIO(csv_data.encode("utf-8")),
        mimetype="text/csv",
        as_attachment=True,
        download_name="student_roster_template.csv",
    )


def _clean_roster_cell(val: Any) -> str:
    """Safely normalizes a pandas/JSON cell value to a clean string, stripping NaN/None."""
    if val is None:
        return ""
    try:
        if pd.isna(val):
            return ""
    except Exception:
        pass
    s = " ".join(str(val).strip().split())
    if s.lower() in ("nan", "none", "null", "<na>", "nat"):
        return ""
    if re.fullmatch(r"\d+\.0", s):
        s = s[:-2]
    return s


def _pick_roster_col(row_dict: Dict[str, Any], candidates: List[str]) -> str:
    """Picks the first non-empty normalized cell value matching any candidate header."""
    norm_map = {re.sub(r"[\s_\-/]+", "", k.lower()): v for k, v in row_dict.items()}
    for cand in candidates:
        if cand in row_dict:
            cleaned = _clean_roster_cell(row_dict[cand])
            if cleaned:
                return cleaned
        norm_cand = re.sub(r"[\s_\-/]+", "", cand.lower())
        if norm_cand in norm_map:
            cleaned = _clean_roster_cell(norm_map[norm_cand])
            if cleaned:
                return cleaned
    return ""


def _parse_roster_dataframe(df: pd.DataFrame, default_section: str = "BSEE-3") -> List[Dict[str, str]]:
    """Parses a pandas DataFrame of student roster rows safely without NaN leakage."""
    df = df.copy()
    df.columns = [re.sub(r"\s+", " ", str(c).strip().lower()) for c in df.columns]
    parsed: List[Dict[str, str]] = []

    for idx, row in df.iterrows():
        row_dict = row.to_dict()
        raw_sid = _pick_roster_col(
            row_dict,
            [
                "student_id", "student id", "id", "id_no", "id no",
                "id_number", "id number", "student_no", "student no",
                "student_number", "student number",
            ],
        )
        sid = student_store.normalize_student_id(raw_sid) if raw_sid else ""
        last = _pick_roster_col(row_dict, ["last_name", "last name", "lastname", "surname", "family_name", "family name"])
        first = _pick_roster_col(row_dict, ["first_name", "first name", "firstname", "given_name", "given name"])
        middle = _pick_roster_col(
            row_dict,
            ["middle_name", "middle name", "middlename", "middle_initial", "middle initial", "middleinitial", "mi", "m.i.", "m_i", "middle"],
        )
        full = _pick_roster_col(row_dict, ["name", "student_name", "student name", "full_name", "full name"])
        prog = _pick_roster_col(
            row_dict,
            ["program_year", "program year", "program/year", "program / year", "program_sec", "program/sec", "program / sec", "program", "section", "year_section"],
        )
        email = _pick_roster_col(row_dict, ["email", "email_address", "email address", "e-mail"]).lower()

        if not any([sid, last, first, middle, full, email]):
            continue

        if not sid:
            row_num = int(idx) if isinstance(idx, (int, float)) else len(parsed)
            sid = f"2026-{1001 + row_num}"

        if (not last or not first) and full:
            if "," in full:
                parts = full.split(",", 1)
                last = last or parts[0].strip()
                rest = parts[1].strip()
                if not first and rest:
                    m_init = re.match(r"^(.+?)\s+([A-Za-z]\.)$", rest)
                    if not middle and m_init:
                        first = m_init.group(1).strip()
                        middle = m_init.group(2).strip()
                    else:
                        first = rest
            else:
                parts = full.split()
                if not last:
                    last = parts[-1] if parts else ""
                if not first:
                    given_parts = parts[:-1] if len(parts) > 1 else ([full] if full else [])
                    if not middle and len(given_parts) >= 2 and re.fullmatch(r"[A-Za-z]\.?", given_parts[-1]):
                        middle = given_parts[-1]
                        first = " ".join(given_parts[:-1])
                    else:
                        first = " ".join(given_parts)

        prog = prog or _clean_roster_cell(default_section) or "BSEE-3"
        email = email or f"{sid.lower()}@usep.edu.ph"

        if last or first:
            given = f"{first} {middle}".strip() if middle else first
            display_name = f"{last}, {given}".strip(", ") if (last and given) else (last or given)
        else:
            display_name = full or sid

        parsed.append({
            "student_id": sid,
            "last_name": last,
            "first_name": first,
            "middle_name": middle,
            "name": display_name,
            "program_year": prog,
            "email": email,
        })

    return parsed


@app.route("/api/courses/<course_id>/roster/import", methods=["POST"])
@faculty_tools_required
def api_course_roster_import(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    bp = doc.get("blueprint") or {}
    meta = bp.get("metadata") or {}
    default_sec = _clean_roster_cell(doc.get("section") or meta.get("section") or "BSEE-3")
    students = bp.get("students") or []
    existing_by_id = {}
    for s in students:
        raw_existing_sid = _clean_roster_cell(s.get("student_id"))
        if raw_existing_sid:
            norm_existing_sid = student_store.normalize_student_id(raw_existing_sid).lower()
            existing_by_id[norm_existing_sid] = s

    imported_list = []

    if "file" in request.files and request.files["file"].filename:
        f = request.files["file"]
        ext = os.path.splitext(f.filename or "")[1].lower()
        try:
            if ext == ".csv":
                try:
                    df = pd.read_csv(f, dtype=str)
                except UnicodeDecodeError:
                    f.seek(0)
                    df = pd.read_csv(f, dtype=str, encoding="latin1")
            elif ext in (".xlsx", ".xls"):
                df = pd.read_excel(f, dtype=str)
            else:
                return jsonify({"error": "Unsupported file format. Please upload a .csv, .xlsx, or .xls file."}), 400

            imported_list = _parse_roster_dataframe(df, default_section=default_sec)
        except Exception as e:
            return jsonify({"error": f"Failed to parse uploaded roster file: {e}"}), 400
    else:
        data = request.get_json(silent=True) or {}
        raw_students = data.get("students") or []
        paste_text = (data.get("paste_text") or "").strip()

        if paste_text:
            lines = paste_text.splitlines()
            for line in lines:
                line = line.strip()
                if not line or line.lower().startswith("student") or re.match(r"^id\s*[,\t]", line, re.I):
                    continue
                parts = [p.strip() for p in (line.split("\t") if "\t" in line else line.split(","))]
                if len(parts) == 1:
                    sid = student_store.normalize_student_id(_clean_roster_cell(parts[0]))
                    if sid:
                        imported_list.append({
                            "student_id": sid,
                            "name": sid,
                            "last_name": sid,
                            "first_name": "",
                            "middle_name": "",
                            "program_year": default_sec or "Engineering",
                            "email": f"{sid.lower()}@usep.edu.ph",
                        })
                elif len(parts) >= 2:
                    sid = student_store.normalize_student_id(_clean_roster_cell(parts[0]))
                    last = _clean_roster_cell(parts[1])
                    first = _clean_roster_cell(parts[2]) if len(parts) > 2 else ""
                    middle = ""
                    prog = default_sec or "Engineering"
                    email = ""
                    if len(parts) == 4:
                        prog = _clean_roster_cell(parts[3]) or prog
                    elif len(parts) >= 5:
                        # Support optional middle_name or email column
                        if "@" in parts[4]:
                            prog = _clean_roster_cell(parts[3]) or prog
                            email = _clean_roster_cell(parts[4]).lower()
                        else:
                            middle = _clean_roster_cell(parts[3])
                            prog = _clean_roster_cell(parts[4]) or prog
                            if len(parts) >= 6 and "@" in parts[5]:
                                email = _clean_roster_cell(parts[5]).lower()
                    if sid:
                        given = f"{first} {middle}".strip() if middle else first
                        disp_name = f"{last}, {given}".strip(", ") if (last or given) else sid
                        imported_list.append({
                            "student_id": sid,
                            "last_name": last,
                            "first_name": first,
                            "middle_name": middle,
                            "name": disp_name,
                            "program_year": prog,
                            "email": email or f"{sid.lower()}@usep.edu.ph",
                        })
        elif isinstance(raw_students, list):
            for s in raw_students:
                if isinstance(s, dict):
                    sid = student_store.normalize_student_id(_clean_roster_cell(s.get("student_id")))
                    last = _clean_roster_cell(s.get("last_name"))
                    first = _clean_roster_cell(s.get("first_name"))
                    middle = _clean_roster_cell(s.get("middle_name") or s.get("middle_initial"))
                    name = _clean_roster_cell(s.get("name"))
                    prog = _clean_roster_cell(s.get("program_year") or s.get("section")) or default_sec
                    email = _clean_roster_cell(s.get("email")).lower() or (f"{sid.lower()}@usep.edu.ph" if sid else "")
                    if sid:
                        given = f"{first} {middle}".strip() if middle else first
                        disp_name = name or (f"{last}, {given}".strip(", ") if (last or given) else sid)
                        imported_list.append({
                            "student_id": sid,
                            "last_name": last,
                            "first_name": first,
                            "middle_name": middle,
                            "name": disp_name,
                            "program_year": prog,
                            "email": email,
                        })

    if not imported_list:
        return jsonify({"error": "No valid student records found to import."}), 400

    added_count = 0
    updated_count = 0
    imported_sids_norm = set()

    for item in imported_list:
        sid = item.get("student_id")
        if not sid:
            continue
        sid_norm = sid.strip().lower()
        imported_sids_norm.add(sid_norm)

        student_store.register_or_update_student(
            student_id=sid,
            last_name=item.get("last_name") or "",
            first_name=item.get("first_name") or "",
            middle_name=item.get("middle_name") or "",
            full_name=item.get("name") or "",
            email=item.get("email") or "",
            program_year=item.get("program_year") or "",
            course_id=course_id,
        )

        if sid_norm in existing_by_id:
            existing = existing_by_id[sid_norm]
            existing["student_id"] = sid
            if item.get("last_name"):
                existing["last_name"] = item["last_name"]
            if item.get("first_name"):
                existing["first_name"] = item["first_name"]
            if item.get("middle_name"):
                existing["middle_name"] = item["middle_name"]
            if item.get("name"):
                existing["name"] = item["name"]
            if item.get("program_year"):
                existing["program_year"] = item["program_year"]
            if item.get("email"):
                existing["email"] = item["email"]
            updated_count += 1
        else:
            student_rec = {
                "student_id": sid,
                "last_name": item.get("last_name") or "",
                "first_name": item.get("first_name") or "",
                "middle_name": item.get("middle_name") or "",
                "name": item.get("name") or sid,
                "program_year": item.get("program_year") or "",
                "email": item.get("email") or "",
                "scores": {},
            }
            students.append(student_rec)
            existing_by_id[sid_norm] = student_rec
            added_count += 1

    bp["students"] = students
    removed = bp.get("removed_student_ids") or []
    bp["removed_student_ids"] = [
        x for x in removed
        if student_store.normalize_student_id(_clean_roster_cell(x)).lower() not in imported_sids_norm
    ]
    bp["class_record_initialized"] = True
    doc["blueprint"] = bp
    courses_store.save_course_doc(doc)

    return jsonify({
        "success": True,
        "message": f"Successfully processed {len(imported_list)} student(s): {added_count} newly enrolled, {updated_count} updated.",
        "total_students": len(students),
        "added_count": added_count,
        "updated_count": updated_count,
        "students": students,
    })


def _parse_item_clo_list(co_id_str: Any, valid_clos: List[str]) -> List[str]:
    """Python mirror of frontend parseCloList() for consistent score column keys."""
    raw = str(co_id_str or "").strip()
    if not raw:
        return [valid_clos[0] if valid_clos else "CLO1"]
    norm_fn = lambda s: re.sub(r"\s+", "", str(s or "")).upper()
    tokens = [t.split(":")[0].strip() for t in re.split(r"[,;/]+", raw) if t.split(":")[0].strip()]
    unique: List[str] = []
    for tok in tokens:
        t_norm = norm_fn(tok)
        matched = None
        for vc in valid_clos:
            vc_norm = norm_fn(vc)
            if vc_norm == t_norm or vc_norm.replace("CO", "CLO") == t_norm.replace("CO", "CLO"):
                matched = vc
                break
        cand = matched or tok.upper()
        if cand not in unique:
            unique.append(cand)
    return unique or [valid_clos[0] if valid_clos else "CLO1"]


def _build_course_score_columns(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Builds consolidated per-CLO assessment score columns matching renderLiveGradebookAndReports."""
    raw_bp = (doc or {}).get("blueprint") if isinstance(doc, dict) else {}
    bp = copy.deepcopy(raw_bp) if isinstance(raw_bp, dict) else {}
    categories = bp.get("categories")
    if not isinstance(categories, list):
        categories = []
    has_items = any(
        isinstance(c, dict)
        and isinstance(c.get("items"), list)
        and any(isinstance(it, dict) and it.get("item_id") for it in c.get("items"))
        for c in categories
    )
    if not has_items:
        courses_store.sync_blueprint_assessments_from_activities(bp)
        categories = bp.get("categories") if isinstance(bp.get("categories"), list) else []

    raw_outcomes = bp.get("course_outcomes")
    if not isinstance(raw_outcomes, list):
        raw_outcomes = []
    valid_clos = [
        str(c.get("co_id") or "").strip()
        for c in raw_outcomes
        if isinstance(c, dict) and str(c.get("co_id") or "").strip()
    ]
    if not valid_clos:
        valid_clos = ["CLO1"]

    def _term_order(c: Dict[str, Any]) -> Tuple[int, str]:
        t = str(c.get("term") or "Midterm").strip()
        if t == "Midterm":
            return (0, t)
        if t == "Finals":
            return (1, t)
        return (2, t)

    sorted_cats = sorted([c for c in categories if isinstance(c, dict)], key=_term_order)
    cols: List[Dict[str, Any]] = []
    for c_idx, cat in enumerate(sorted_cats):
        term = str(cat.get("term") or "Midterm").strip()
        a_type = str(cat.get("assessment_type") or "SA").strip().upper()
        a_code = str(cat.get("assessment_code") or f"{a_type}{c_idx + 1}").strip().upper()
        try:
            cat_wt = float(cat.get("weight_pct") or 0.0)
            if not math.isfinite(cat_wt):
                cat_wt = 0.0
        except (TypeError, ValueError):
            cat_wt = 0.0
        raw_items = cat.get("items")
        items = [it for it in raw_items if isinstance(it, dict) and it.get("item_id")] if isinstance(raw_items, list) else []
        n_items = max(1, len(items))
        def_wt = 0.0 if a_type == "FA" else (cat_wt / n_items)

        for it in items:
            item_id = str(it.get("item_id") or "").strip()
            if not item_id:
                continue
            title = str(it.get("name") or item_id).strip()
            clos = _parse_item_clo_list(it.get("co_id"), valid_clos)
            raw_pts = it.get("clo_points") or {}
            pts_map: Dict[str, float] = {}
            if isinstance(raw_pts, dict):
                for pk, pv in raw_pts.items():
                    try:
                        if pv is not None and str(pv).strip() != "":
                            f_pv = float(pv)
                            if math.isfinite(f_pv) and f_pv > 0:
                                pts_map[str(pk).strip().upper()] = f_pv
                    except (TypeError, ValueError):
                        pass

            try:
                base_max = float(it.get("max_score") or 30.0)
                if not math.isfinite(base_max) or base_max <= 0:
                    base_max = 30.0
            except (TypeError, ValueError):
                base_max = 30.0
            tot_max = sum(pts_map.get(c.upper(), 0.0) for c in clos)
            if tot_max <= 0:
                tot_max = base_max

            try:
                it_wt = 0.0 if a_type == "FA" else float(it.get("weight_pct") or def_wt)
                if not math.isfinite(it_wt):
                    it_wt = def_wt
            except (TypeError, ValueError):
                it_wt = def_wt

            for clo_id in clos:
                clo_upper = clo_id.upper()
                clo_max = pts_map.get(clo_upper) or round(tot_max / max(1, len(clos)), 2)
                frac_wt = round(it_wt * (clo_max / tot_max), 2) if tot_max > 0 else round(it_wt / max(1, len(clos)), 2)
                col_key = f"{item_id}__{clo_upper}"
                max_str = f"{clo_max:g}"
                header_label = f"{col_key} | {title} ({clo_upper}) [Max: {max_str}]"
                cols.append({
                    "col_key": col_key,
                    "item_id": item_id,
                    "clo_id": clo_upper,
                    "title": title,
                    "term": term,
                    "assessment_type": a_type,
                    "assessment_code": a_code,
                    "max_score": float(clo_max),
                    "total_item_max": float(tot_max),
                    "weight_pct": float(frac_wt),
                    "header_label": header_label,
                })

    if not cols:
        first_clo = valid_clos[0].upper() if valid_clos else "CLO1"
        default_specs = [
            ("Q1", "Quiz 1", "Midterm", "SA1", 30.0, 20.0),
            ("MT", "Midterm Exam", "Midterm", "SA2", 50.0, 30.0),
            ("FE", "Final Exam", "Finals", "SA3", 50.0, 50.0),
        ]
        for item_id, title, term, a_code, max_sc, wt_pct in default_specs:
            col_key = f"{item_id}__{first_clo}"
            cols.append({
                "col_key": col_key,
                "item_id": item_id,
                "clo_id": first_clo,
                "title": title,
                "term": term,
                "assessment_type": "SA",
                "assessment_code": a_code,
                "max_score": max_sc,
                "total_item_max": max_sc,
                "weight_pct": wt_pct,
                "header_label": f"{col_key} | {title} ({first_clo}) [Max: {max_sc:g}]",
            })

    return cols


def _existing_student_col_score(st: Dict[str, Any], col: Dict[str, Any]) -> Any:
    """Reads an existing student score for a col_key with legacy/item fallback."""
    if not isinstance(st, dict):
        return ""
    clo_scores = st.get("clo_scores") if isinstance(st.get("clo_scores"), dict) else {}
    scores = st.get("scores") if isinstance(st.get("scores"), dict) else {}
    col_key = col["col_key"]
    for src in (clo_scores, scores):
        if col_key in src and src[col_key] is not None and str(src[col_key]).strip() != "":
            return src[col_key]
    m_num = re.search(r"(\d+)$", col["clo_id"])
    if m_num:
        leg_key = f"{col['item_id']}_{m_num.group(1)}"
        for src in (clo_scores, scores):
            if leg_key in src and src[leg_key] is not None and str(src[leg_key]).strip() != "":
                return src[leg_key]
    item_id = col["item_id"]
    if item_id in scores and scores[item_id] is not None and str(scores[item_id]).strip() != "":
        try:
            raw_tot = float(scores[item_id])
            if not math.isfinite(raw_tot):
                return ""
            tot_max = col["total_item_max"]
            ratio = (col["max_score"] / tot_max) if tot_max > 0 else 1.0
            return round(raw_tot * ratio, 2)
        except (TypeError, ValueError):
            pass
    return ""


@app.route("/api/courses/<course_id>/scores/sample-template", methods=["GET"])
@faculty_tools_required
def api_course_score_sample_template(course_id):
    """Generates a pre-populated .xlsx or .csv sample score import template for a course."""
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401

    doc = courses_store._find_course_raw(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404
    if not _user_can_edit_course(user, doc):
        return jsonify({"error": "Forbidden: you do not own or co-author this course."}), 403

    fmt = (request.args.get("format") or "xlsx").strip().lower()
    if fmt not in ("xlsx", "csv"):
        return jsonify({"error": "Unsupported format. Use format=xlsx or format=csv."}), 400

    raw_bp = doc.get("blueprint")
    bp = raw_bp if isinstance(raw_bp, dict) else {}
    raw_students = bp.get("students")
    students = raw_students if isinstance(raw_students, list) else []
    cols = _build_course_score_columns(doc)

    headers = ["Student ID", "Student Name"] + [c["header_label"] for c in cols]
    ref_row = ["MAX SCORE / WEIGHT", "Reference Only (Do Not Edit)"] + [
        f"Max: {c['max_score']:g} | Wt: {c['weight_pct']:g}%" for c in cols
    ]

    data_rows: List[List[Any]] = []
    for st in students:
        if not isinstance(st, dict):
            continue
        sid = str(st.get("student_id") or "").strip()
        full_name = str(
            st.get("name")
            or f"{st.get('last_name', '')}, {st.get('first_name', '')}".strip(", ")
            or sid
        ).strip()
        row = [sid, full_name] + [_existing_student_col_score(st, c) for c in cols]
        data_rows.append(row)

    c_code = re.sub(r"[^A-Za-z0-9_-]+", "_", str(doc.get("course_code") or "Course").strip()).strip("_") or "Course"

    if fmt == "csv":
        sio = io.StringIO()
        writer = csv.writer(sio)
        writer.writerow(headers)
        writer.writerow(ref_row)
        for r in data_rows:
            writer.writerow(r)
        csv_bytes = sio.getvalue().encode("utf-8-sig")
        csv_filename = f"{c_code}_Sample_Score_Import.csv"
        resp = send_file(
            io.BytesIO(csv_bytes),
            as_attachment=True,
            download_name=csv_filename,
            mimetype="text/csv; charset=utf-8",
        )
        resp.headers["Content-Type"] = "text/csv; charset=utf-8"
        resp.headers["Content-Disposition"] = f'attachment; filename="{csv_filename}"'
        return resp

    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Score Import Template"

    header_fill = PatternFill(start_color="0F2942", end_color="0F2942", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF", size=10)
    ref_fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
    ref_font = Font(italic=True, bold=True, color="78350F", size=9)

    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center" if col_idx > 2 else "left", vertical="center", wrap_text=True)

    ws.append(ref_row)
    for col_idx in range(1, len(ref_row) + 1):
        cell = ws.cell(row=2, column=col_idx)
        cell.fill = ref_fill
        cell.font = ref_font
        cell.alignment = Alignment(horizontal="center" if col_idx > 2 else "left", vertical="center")

    for r in data_rows:
        ws.append(r)

    ws.freeze_panes = "C3"
    ws.column_dimensions["A"].width = 16
    ws.column_dimensions["B"].width = 28
    for idx in range(3, len(headers) + 1):
        col_letter = openpyxl.utils.get_column_letter(idx)
        ws.column_dimensions[col_letter].width = 24

    bio = io.BytesIO()
    wb.save(bio)
    bio.seek(0)
    xlsx_filename = f"{c_code}_Sample_Score_Import.xlsx"
    resp = send_file(
        bio,
        as_attachment=True,
        download_name=xlsx_filename,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp.headers["Content-Type"] = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    resp.headers["Content-Disposition"] = f'attachment; filename="{xlsx_filename}"'
    return resp


def _match_score_import_column(header_text: Any, cols: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Matches an uploaded spreadsheet header cell to a course score column definition."""
    raw = str(header_text or "").strip()
    if not raw:
        return None
    token_before_pipe = raw.split("|", 1)[0].strip()
    by_key_exact = {c["col_key"]: c for c in cols}
    by_key_lower = {c["col_key"].lower(): c for c in cols}

    if token_before_pipe in by_key_exact:
        return by_key_exact[token_before_pipe]
    if token_before_pipe.lower() in by_key_lower:
        return by_key_lower[token_before_pipe.lower()]
    if raw in by_key_exact:
        return by_key_exact[raw]
    if raw.lower() in by_key_lower:
        return by_key_lower[raw.lower()]

    # Fallback: unique item_id or "title (CLO)" match
    item_matches = [c for c in cols if c["item_id"].lower() == token_before_pipe.lower()]
    if len(item_matches) == 1:
        return item_matches[0]
    for c in cols:
        title_clo = f"{c['title']} ({c['clo_id']})".lower()
        if raw.lower() == title_clo or raw.lower().startswith(title_clo):
            return c
    return None


@app.route("/api/courses/<course_id>/scores/import", methods=["POST"])
@faculty_tools_required
def api_course_score_import(course_id):
    """Imports student assessment scores from .xlsx, .xls, or .csv via patch_course_delta."""
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401

    doc = courses_store._find_course_raw(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404
    if not _user_can_edit_course(user, doc):
        return jsonify({"error": "Forbidden: you do not own or co-author this course."}), 403
    if class_record_workflow.is_class_record_locked(doc):
        return jsonify({"error": "Class record is locked during sign-off or finalization."}), 403

    if "file" not in request.files or not request.files["file"].filename:
        return jsonify({"error": "No score import file uploaded."}), 400

    f = request.files["file"]
    ext = os.path.splitext(f.filename or "")[1].lower()
    if ext not in (".xlsx", ".xls", ".csv"):
        return jsonify({"error": "Unsupported file format. Please upload a .xlsx, .xls, or .csv file."}), 400

    raw_bytes = f.read()
    rows: List[List[Any]] = []
    try:
        if ext == ".csv":
            try:
                text = raw_bytes.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw_bytes.decode("latin1")
            rows = [list(r) for r in csv.reader(io.StringIO(text))]
        elif ext == ".xlsx":
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True)
            ws = wb.active
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
        else:
            df = pd.read_excel(io.BytesIO(raw_bytes), header=None, dtype=object)
            rows = df.values.tolist()
    except Exception as err:
        return jsonify({"error": f"Failed to parse score import file: {err}"}), 400

    if not rows:
        return jsonify({"error": "Uploaded file is empty."}), 400

    # Locate header row (first row containing a Student ID or Student Name column)
    header_idx = 0
    sid_col_idx: Optional[int] = None
    name_col_idx: Optional[int] = None
    for r_idx, row in enumerate(rows[:5]):
        tmp_sid = None
        tmp_name = None
        for c_idx, cell in enumerate(row):
            norm_h = re.sub(r"[\s_\-/]+", "", str(cell or "").strip().lower())
            if norm_h in ("studentid", "id", "id#", "idno", "idnumber", "studentno", "studentnumber") and tmp_sid is None:
                tmp_sid = c_idx
            elif norm_h in ("studentname", "name", "fullname") and tmp_name is None:
                tmp_name = c_idx
        if tmp_sid is not None or tmp_name is not None:
            header_idx = r_idx
            sid_col_idx = tmp_sid
            name_col_idx = tmp_name
            break

    if sid_col_idx is None and name_col_idx is None:
        return jsonify({"error": "Could not locate 'Student ID' or 'Student Name' column header."}), 400

    cols = _build_course_score_columns(doc)
    header_row = rows[header_idx]
    matched_cols: Dict[int, Dict[str, Any]] = {}
    for c_idx, h_val in enumerate(header_row):
        if c_idx in (sid_col_idx, name_col_idx):
            continue
        col_meta = _match_score_import_column(h_val, cols)
        if col_meta is not None:
            matched_cols[c_idx] = col_meta

    if not matched_cols:
        return jsonify({"error": "No matching assessment score columns were found in the uploaded file."}), 400

    students = (doc.get("blueprint") or {}).get("students") or []
    by_sid: Dict[str, Tuple[int, Dict[str, Any]]] = {}
    by_name: Dict[str, Tuple[int, Dict[str, Any]]] = {}
    for s_idx, st in enumerate(students):
        if not isinstance(st, dict):
            continue
        raw_sid = str(st.get("student_id") or "").strip()
        if raw_sid:
            norm_sid = student_store.normalize_student_id(raw_sid).lower()
            by_sid[norm_sid] = (s_idx, st)
            by_sid[raw_sid.lower()] = (s_idx, st)
        disp_name = str(
            st.get("name") or f"{st.get('last_name', '')}, {st.get('first_name', '')}".strip(", ")
        ).strip().lower()
        if disp_name:
            by_name[disp_name] = (s_idx, st)

    warnings: List[str] = []
    score_updates: List[Dict[str, Any]] = []
    updated_student_indices = set()

    for r_offset, row in enumerate(rows[header_idx + 1:], start=header_idx + 2):
        if not row or all(cell is None or str(cell).strip() == "" for cell in row):
            continue
        sid_cell = _clean_roster_cell(row[sid_col_idx]) if (sid_col_idx is not None and sid_col_idx < len(row)) else ""
        name_cell = _clean_roster_cell(row[name_col_idx]) if (name_col_idx is not None and name_col_idx < len(row)) else ""

        # Skip instructional / Max Score reference hint rows cleanly
        sid_upper = sid_cell.upper()
        name_upper = name_cell.upper()
        if (
            sid_upper.startswith(("MAX SCORE", "WEIGHT", "REFERENCE", "DO NOT", "INSTRUCTION"))
            or name_upper.startswith(("DO NOT OVERWRITE", "REFERENCE ONLY"))
        ):
            continue

        matched_entry = None
        if sid_cell:
            sid_norm = student_store.normalize_student_id(sid_cell).lower()
            matched_entry = by_sid.get(sid_norm) or by_sid.get(sid_cell.lower())
        if matched_entry is None and name_cell:
            matched_entry = by_name.get(name_cell.lower())

        if matched_entry is None:
            warnings.append(f"Row {r_offset}: Student '{sid_cell or name_cell}' not found in enrolled roster.")
            continue

        s_idx, st_obj = matched_entry
        for c_idx, col_meta in matched_cols.items():
            raw_cell = row[c_idx] if c_idx < len(row) else None
            if raw_cell is None:
                continue
            if isinstance(raw_cell, float) and math.isnan(raw_cell):
                continue
            cell_str = str(raw_cell).strip()
            if cell_str == "" or cell_str.lower() in ("nan", "none", "null"):
                continue

            try:
                num_val = float(cell_str)
                if math.isnan(num_val) or math.isinf(num_val):
                    raise ValueError("non-finite")
            except (TypeError, ValueError):
                warnings.append(
                    f"Row {r_offset}, column '{col_meta['col_key']}': invalid non-numeric score '{raw_cell}' ignored."
                )
                continue

            max_sc = float(col_meta["max_score"])
            if num_val < 0.0:
                warnings.append(
                    f"Row {r_offset}, column '{col_meta['col_key']}': score {num_val:g} clamped to 0."
                )
                num_val = 0.0
            elif max_sc > 0.0 and num_val > max_sc:
                warnings.append(
                    f"Row {r_offset}, column '{col_meta['col_key']}': score {num_val:g} clamped to max {max_sc:g}."
                )
                num_val = max_sc

            num_val = round(num_val, 2)
            score_updates.append({
                "student_index": s_idx,
                "student_id": st_obj.get("student_id"),
                "col_key": col_meta["col_key"],
                "score": num_val,
            })
            updated_student_indices.add(s_idx)

    if score_updates:
        updated_doc, err_msg = courses_store.patch_course_delta(
            course_id,
            {"score_updates": score_updates},
            actor=user["username"],
        )
        if err_msg or not updated_doc:
            return jsonify({"error": err_msg or "Failed to persist imported scores."}), 400
    else:
        updated_doc = doc

    return jsonify({
        "status": "ok",
        "success": True,
        "updated_students": len(updated_student_indices),
        "updated_cells": len(score_updates),
        "warnings": warnings,
        "students": (updated_doc.get("blueprint") or {}).get("students") or [],
    })


@app.route("/api/courses/<course_id>/roster/add-student", methods=["POST"])
@faculty_tools_required
def api_course_roster_add_student(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    data = request.get_json(silent=True) or {}
    sid = str(data.get("student_id") or "").strip()
    last = str(data.get("last_name") or "").strip()
    first = str(data.get("first_name") or "").strip()
    middle = str(data.get("middle_name") or "").strip()
    full = str(data.get("name") or "").strip()
    prog = str(data.get("program_year") or data.get("section") or doc.get("section") or "").strip()
    email = str(data.get("email") or (f"{sid.lower()}@usep.edu.ph" if sid else "")).strip()

    if not sid:
        return jsonify({"error": "Student ID is required (e.g. 2024-00101)."}), 400

    if not last and not full:
        return jsonify({"error": "Student Last Name is required."}), 400

    if not full:
        if middle:
            full = f"{last}, {first} {middle}".strip(", ")
        else:
            full = f"{last}, {first}".strip(", ") if (last or first) else sid
    if not last and full:
        last = full.split(",")[0].strip() if "," in full else full

    bp = doc.get("blueprint") or {}
    students = bp.get("students") or []

    student_store.register_or_update_student(
        student_id=sid,
        last_name=last,
        first_name=first,
        full_name=full,
        email=email,
        program_year=prog,
        middle_name=middle,
        course_id=course_id,
    )

    existing = None
    for s in students:
        if str(s.get("student_id") or "").strip().lower() == sid.lower():
            existing = s
            break

    if existing:
        existing["last_name"] = last
        existing["first_name"] = first
        existing["name"] = full
        existing["program_year"] = prog
        existing["email"] = email
        msg = f"Student '{sid}' roster information updated."
    else:
        new_s = {
            "student_id": sid,
            "last_name": last,
            "first_name": first,
            "middle_name": middle,
            "name": full,
            "program_year": prog,
            "email": email,
            "scores": {},
        }
        students.append(new_s)
        msg = f"Student '{sid}' ({full}) successfully enrolled in this course."

    bp["students"] = students
    removed = bp.get("removed_student_ids") or []
    bp["removed_student_ids"] = [x for x in removed if str(x).strip().lower() != sid.lower()]
    bp["class_record_initialized"] = True
    doc["blueprint"] = bp
    courses_store.save_course_doc(doc)

    resp = jsonify({
        "success": True,
        "message": msg,
        "total_students": len(students),
        "student": {
            "student_id": sid,
            "name": full,
            "last_name": last,
            "first_name": first,
            "middle_name": middle,
            "program_year": prog,
            "email": email,
        }
    })
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


@app.route("/api/courses/<course_id>/roster/remove-student", methods=["POST"])
@faculty_tools_required
def api_course_roster_remove_student(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    data = request.get_json(silent=True) or {}
    sid = str(data.get("student_id") or "").strip()
    if not sid:
        return jsonify({"error": "Student ID is required."}), 400

    bp = doc.get("blueprint") or {}
    students = bp.get("students") or []
    sid_norm = _norm_ack_id(sid)
    students = [s for s in students if _norm_ack_id(s.get("student_id")) != sid_norm]

    bp["students"] = students
    bp["class_record_initialized"] = True
    removed_list = bp.setdefault("removed_student_ids", [])
    if sid_norm not in [_norm_ack_id(x) for x in removed_list]:
        removed_list.append(sid)
    doc["blueprint"] = bp

    # Also clean up student_acknowledgments in doc, workflow, and blueprint
    if "student_acknowledgments" in doc and isinstance(doc["student_acknowledgments"], list):
        doc["student_acknowledgments"] = [a for a in doc["student_acknowledgments"] if _norm_ack_id(a.get("student_id")) != sid_norm]
    wf = doc.get("workflow") or {}
    if isinstance(wf, dict) and "student_acknowledgments" in wf and isinstance(wf["student_acknowledgments"], list):
        wf["student_acknowledgments"] = [a for a in wf["student_acknowledgments"] if _norm_ack_id(a.get("student_id")) != sid_norm]
    if "student_acknowledgments" in bp and isinstance(bp["student_acknowledgments"], list):
        bp["student_acknowledgments"] = [a for a in bp["student_acknowledgments"] if _norm_ack_id(a.get("student_id")) != sid_norm]

    # Disenroll from student_store & SQLite persistence
    try:
        import student_store
        student_store.disenroll_student_from_course(sid, course_id)
    except Exception as _e:
        logger.debug("Error disenrolling student in api_course_roster_remove_student: %s", _e)

    courses_store.save_course_doc(doc)
    stats = syllabus_workflow.get_student_acknowledgment_stats(doc)
    wf_view = syllabus_workflow.public_view(doc)
    can_act = syllabus_workflow.user_can_act(user, doc)
    wf_view["can_sign"] = can_act
    wf_view["user_can_act"] = can_act

    resp = jsonify({
        "success": True,
        "message": f"Student '{sid}' removed from course roster.",
        "total_students": len(students),
        "student_ack_stats": stats,
        "workflow": wf_view,
    })
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


@app.route("/api/session/keepalive", methods=["POST"])
def api_session_keepalive():
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required. Please sign in again.", "reason": "unauthenticated"}), 401
    auth.touch_session_activity(force=True)
    return jsonify({
        "ok": True,
        "timeout_seconds": auth.IDLE_TIMEOUT_SECONDS,
        "last_activity_pst": session.get("last_activity_pst"),
    }), 200


def _revoke_existing_session_record() -> None:
    """Best-effort revocation of any prior (account_key, session_id) currently inside Flask session."""
    sess_id = session.get("session_id")
    if not sess_id:
        return
    try:
        import session_tracker
        if session.get("role") == "student" or session.get("student_id"):
            uid = session.get("student_id") or session.get("username")
            ak = f"student:{uid}" if uid else ""
        else:
            uid = session.get("username")
            ak = session_tracker.make_account_key("faculty", uid) if uid else ""
        if ak:
            session_tracker.revoke_session(ak, sess_id)
    except Exception:
        pass


@app.route("/student/login", methods=["GET", "POST"], endpoint="student_login")
def student_login():
    reason = (request.args.get("reason") or "").strip()
    is_idle_timeout = (reason == "idle_timeout")
    is_signed_out_elsewhere = (reason == "signed_out_elsewhere")
    is_account_disabled = (reason == "account_disabled")
    is_signed_out = bool(request.args.get("signed_out"))
    if request.method == "GET" and (is_signed_out or is_idle_timeout or is_signed_out_elsewhere or is_account_disabled):
        _revoke_existing_session_record()
        session.clear()
        auth.get_csrf_token()
        session.modified = True

    user = current_user()
    if request.method == "GET" and user and user.get("role") == "student" and not (is_signed_out or is_idle_timeout or is_signed_out_elsewhere or is_account_disabled):
        return _apply_no_store_headers(make_response(redirect(url_for("student_dashboard"))))

    if request.method == "GET":
        auth.get_csrf_token()
        session.modified = True

    if is_account_disabled:
        error = "Your Student Portal access has been disabled. Please contact your Enrollment Adviser or Program Head."
    elif is_idle_timeout:
        error = "Your session timed out after 5 minutes of inactivity. Please sign in again."
    else:
        error = None
    info = "You were signed out because you signed out other devices or signed in elsewhere." if is_signed_out_elsewhere else None
    success = "You have been signed out from the Student Portal." if (is_signed_out and not is_idle_timeout and not is_signed_out_elsewhere and not is_account_disabled) else None
    student_id = ""
    next_url = (request.form.get("next") or request.args.get("next") or "").strip() if request.method == "POST" else (request.args.get("next") or "")

    if request.method == "POST":
        json_data = request.get_json(silent=True) if request.is_json else None
        if not isinstance(json_data, dict):
            json_data = {}
        student_id = (request.form.get("student_id") or json_data.get("student_id") or "").strip()
        secret = (
            request.form.get("secret")
            or request.form.get("student_secret")
            or json_data.get("secret")
            or json_data.get("student_secret")
            or ""
        ).strip()
        next_url = (request.form.get("next") or json_data.get("next") or request.args.get("next") or "").strip()
        csrf_required = app.config.get("WTF_CSRF_ENABLED", True)
        if csrf_required and not auth._is_csrf_valid():
            _revoke_existing_session_record()
            session.clear()
            tok = auth.get_csrf_token()
            session.modified = True
            success = None
            info = None
            error = "Your Student Portal sign-in token expired. A fresh security token has been issued — please submit again."
            if auth._wants_json_response():
                resp = make_response(jsonify({
                    "success": False,
                    "error_code": "csrf_expired",
                    "csrf_token": tok,
                    "error": error,
                }), 403)
                return _apply_no_store_headers(resp)
        else:
            key = auth._attempt_key(f"student:{student_id.lower()}") if student_id else ""
            wait = auth._locked_seconds_left(key) if key else 0
            if wait:
                error = f"Too many failed attempts. Please wait {wait} seconds and try again."
                if auth._wants_json_response():
                    resp = make_response(jsonify({
                        "success": False,
                        "error_code": "rate_limited",
                        "error": error,
                    }), 429)
                    return _apply_no_store_headers(resp)
            else:
                ok, st, err_msg = student_store.verify_student_login(student_id, secret)
                if ok and st:
                    if key:
                        auth._clear_failures(key)
                    _revoke_existing_session_record()
                    if hasattr(auth, "establish_student_session"):
                        auth.establish_student_session(st, auth_provider="password")
                    else:
                        session.clear()
                        session.permanent = True
                        session["username"] = st["student_id"]
                        session["student_id"] = st["student_id"]
                        session["student_name"] = st.get("full_name") or st.get("name") or st.get("student_id")
                        session["role"] = "student"
                        session["email"] = st.get("email") or f"{st['student_id']}@usep.edu.ph"
                        session["has_signature"] = bool(st.get("signature_data"))
                        session["auth_provider"] = "password"
                        session["session_id"] = secrets.token_urlsafe(24)
                        auth.touch_session_activity(force=True)
                        auth.get_csrf_token()
                    session["must_change_password"] = bool(st.get("must_change_password"))
                    session.modified = True

                    redirect_url = (
                        next_url
                        if (next_url and next_url.startswith("/student") and not next_url.startswith("//"))
                        else url_for("student_dashboard")
                    )
                    if auth._wants_json_response():
                        resp = make_response(jsonify({"success": True, "redirect": redirect_url}), 200)
                        return _apply_no_store_headers(resp)
                    return _apply_no_store_headers(make_response(redirect(redirect_url)))
                else:
                    if key:
                        auth._register_failure(key)
                    error = err_msg or "Authentication failed. Please verify your Student ID and password."
                    if auth._wants_json_response():
                        resp = make_response(jsonify({
                            "success": False,
                            "error_code": "invalid_credentials",
                            "error": error,
                        }), 401)
                        return _apply_no_store_headers(resp)

    resp = make_response(render_template("student_login.html", error=error, info=info, success=success, student_id=student_id, next_url=next_url))
    return _apply_no_store_headers(resp)


def _find_student_profile_by_email(email: str) -> Optional[Dict[str, Any]]:
    """Matches a verified @usep.edu.ph email against student_store and course rosters."""
    email_lower = str(email or "").strip().lower()
    if not email_lower:
        return None
    local_part = email_lower.split("@", 1)[0].strip()

    lookup_fn = getattr(student_store, "lookup_student_by_email", None)
    if callable(lookup_fn):
        prof = lookup_fn(email_lower)
        if isinstance(prof, dict) and prof.get("student_id"):
            return prof

    try:
        all_students = student_store._load_students() or {}
        for sid, rec in all_students.items():
            if not isinstance(rec, dict):
                continue
            rec_email = str(rec.get("email") or "").strip().lower()
            rec_sid = str(rec.get("student_id") or sid).strip().lower()
            if rec_email == email_lower or (local_part and rec_sid == local_part):
                return rec
    except Exception:
        pass

    try:
        for doc in (courses_store.list_all_workflow_courses() or []):
            bp = doc.get("blueprint") or {}
            for st in (bp.get("students") or []):
                if not isinstance(st, dict):
                    continue
                st_email = str(st.get("email") or "").strip().lower()
                raw_sid = str(st.get("student_id") or "").strip()
                norm_sid = student_store.normalize_student_id(raw_sid).lower()
                if (st_email and st_email == email_lower) or (local_part and norm_sid == local_part):
                    reg = student_store.get_or_register_student(raw_sid or local_part, last_name_guess=st.get("last_name") or "")
                    if isinstance(reg, dict) and reg.get("student_id"):
                        if not reg.get("email"):
                            reg["email"] = email_lower
                        return reg
                    last_n = (st.get("last_name") or "").strip()
                    first_n = (st.get("first_name") or "").strip()
                    full_name = st.get("full_name") or st.get("name") or (f"{last_n}, {first_n}".strip(", ") or raw_sid)
                    return {
                        "student_id": student_store.normalize_student_id(raw_sid) or local_part,
                        "full_name": full_name,
                        "last_name": last_n,
                        "first_name": first_n,
                        "email": st_email or email_lower,
                        "program_year": st.get("program_year") or bp.get("metadata", {}).get("section") or doc.get("section") or "Engineering",
                        "signature_data": st.get("signature_data") or "",
                        "status": "active",
                        "is_active": 1,
                    }
    except Exception:
        pass

    try:
        roster_match = student_store.find_student_in_course_rosters(email_lower)
        if isinstance(roster_match, dict) and roster_match.get("student_id"):
            reg = student_store.get_or_register_student(roster_match["student_id"], last_name_guess=roster_match.get("last_name") or "")
            return reg or roster_match
    except Exception:
        pass

    return None


@app.route("/student/google-login", methods=["POST"], endpoint="student_google_login")
def student_google_login():
    csrf_required = app.config.get("WTF_CSRF_ENABLED", True)
    if csrf_required and not auth._is_csrf_valid():
        _revoke_existing_session_record()
        session.clear()
        tok = auth.get_csrf_token()
        session.modified = True
        resp = make_response(jsonify({
            "success": False,
            "error_code": "csrf_expired",
            "csrf_token": tok,
            "error": "Your sign-in security token expired. Please try again.",
        }), 403)
        return _apply_no_store_headers(resp)

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = request.form.to_dict() if request.form else {}
    id_token = str(data.get("id_token") or "").strip()
    next_url = str(data.get("next") or request.args.get("next") or "").strip()
    if not id_token:
        return _apply_no_store_headers(make_response(jsonify({"error": "Missing Google ID token."}), 400))

    verify_fn = getattr(auth, "verify_usep_google_id_token", None)
    if not callable(verify_fn):
        return _apply_no_store_headers(make_response(jsonify({"error": "Institutional Google Sign-In verification is currently unavailable."}), 503))

    claims, err_msg = verify_fn(id_token)
    if err_msg or not isinstance(claims, dict):
        return _apply_no_store_headers(make_response(jsonify({"error": err_msg or "Only official @usep.edu.ph institutional Google accounts are permitted."}), 403))

    email = str(claims.get("email") or "").strip().lower()
    email_verified = bool(claims.get("email_verified", False))
    is_allowed_domain = (
        auth._is_allowed_usep_email(email)
        if hasattr(auth, "_is_allowed_usep_email")
        else (email.rsplit("@", 1)[-1] == "usep.edu.ph" if "@" in email else False)
    )
    if not email_verified or not is_allowed_domain or not email.split("@", 1)[0]:
        return _apply_no_store_headers(make_response(jsonify({"error": "Only official @usep.edu.ph institutional Google accounts are permitted."}), 403))

    profile = _find_student_profile_by_email(email)
    if not profile:
        return _apply_no_store_headers(make_response(jsonify({
            "error": (
                f"No enrolled student record matched '{email}'. "
                "Please ensure your @usep.edu.ph email is listed in your course roster or sign in with your Student ID."
            )
        }), 403))

    if not student_store.is_student_portal_active(profile):
        return _apply_no_store_headers(make_response(jsonify({
            "error": "Your Student Portal access has been disabled. Please contact your Enrollment Adviser or Program Head.",
            "error_code": "account_disabled",
        }), 403))

    if not profile.get("email"):
        profile["email"] = email

    _revoke_existing_session_record()
    if hasattr(auth, "establish_student_session"):
        auth.establish_student_session(profile, auth_provider="google")
    else:
        sid = profile["student_id"]
        session.clear()
        session.permanent = True
        session["username"] = sid
        session["student_id"] = sid
        session["student_name"] = profile.get("full_name") or profile.get("name") or sid
        session["role"] = "student"
        session["email"] = profile.get("email") or email
        session["has_signature"] = bool(profile.get("signature_data"))
        session["auth_provider"] = "google"
        session["session_id"] = secrets.token_urlsafe(24)
        auth.touch_session_activity(force=True)
        auth.get_csrf_token()
    session["must_change_password"] = False
    session.modified = True

    try:
        student_store._record_student_login(profile["student_id"], via_google=True)
    except Exception:
        pass

    redirect_url = next_url if (next_url.startswith("/student") and not next_url.startswith("//")) else url_for("student_dashboard")
    return _apply_no_store_headers(make_response(jsonify({
        "success": True,
        "redirect": redirect_url,
        "student": {
            "student_id": profile["student_id"],
            "full_name": profile.get("full_name") or profile["student_id"],
            "email": email,
        },
    }), 200))


@app.route("/student/logout", methods=["GET", "POST"], endpoint="student_logout")
def student_logout():
    reason = (request.args.get("reason") or request.form.get("reason") or "").strip()
    _revoke_existing_session_record()
    session.clear()
    session.modified = False
    target = url_for("student_login", reason=reason) if reason else url_for("student_login", signed_out=1)
    if auth._wants_json_response():
        resp = make_response(jsonify({"success": True, "redirect": target}), 200)
    else:
        resp = make_response(redirect(target))
    auth.expire_session_cookies(resp)
    return resp


@app.route("/student", methods=["GET"])
@app.route("/student/dashboard", methods=["GET"], endpoint="student_dashboard")
def student_dashboard():
    user = current_user()
    if not user:
        return redirect(url_for("student_login", next=request.path))

    # If faculty or admin logged in, allow them to view student dashboard using demo/first student or their profile
    sid = user.get("student_id") or user.get("username")
    cdata = student_store.find_courses_for_student(sid)

    # If user has no courses under username, but is faculty/admin, check if any student exists to demonstrate
    if cdata["stats"]["total"] == 0 and user.get("role") != "student":
        # Faculty preview mode
        preview_st = {
            "student_id": "Faculty Preview",
            "full_name": user.get("full_name"),
            "program_year": "Faculty Studio Oversight",
            "signature_data": user.get("signature_data", ""),
            "must_change_password": False,
        }
        return render_template(
            "student_dashboard.html",
            student=preview_st,
            must_change_password=False,
            pending=[],
            acknowledged=[],
            in_review=[],
            stats={"total": 0, "pending_count": 0, "acknowledged_count": 0, "in_review_count": 0, "terms_count": 0},
            groups=[],
            terms=[],
        )

    st_obj = dict(cdata.get("student") or {})
    if user.get("full_name") and user.get("full_name") != sid:
        st_obj["full_name"] = user.get("full_name")
    elif not st_obj.get("full_name") or st_obj.get("full_name") == sid:
        st_obj["full_name"] = user.get("student_name") or sid
    st_obj.setdefault("student_id", sid)
    st_obj.setdefault("signature_data", user.get("signature_data", ""))

    if session.get("auth_provider") == "google":
        must_change_password = bool(session.get("must_change_password") or user.get("must_change_password"))
    else:
        prof = None
        try:
            prof = student_store.get_student_profile(sid)
        except Exception:
            prof = None
        must_change_password = bool(
            st_obj.get("must_change_password")
            or (isinstance(prof, dict) and prof.get("must_change_password"))
            or session.get("must_change_password")
            or user.get("must_change_password")
        )
    st_obj["must_change_password"] = must_change_password

    return render_template(
        "student_dashboard.html",
        student=st_obj,
        must_change_password=must_change_password,
        pending=cdata["pending"],
        acknowledged=cdata["acknowledged"],
        in_review=cdata["in_review"],
        stats=cdata["stats"],
        groups=cdata.get("groups", []),
        terms=cdata.get("terms", [])
    )


@app.route("/api/student/courses", methods=["GET"])
def api_student_courses():
    user = current_user()
    if not user or user.get("role") != "student":
        return jsonify({"error": "Student authentication required."}), 401

    sid = user.get("student_id") or user.get("username")
    cdata = student_store.find_courses_for_student(sid)
    return jsonify(cdata)


@app.route("/api/student/sign-acknowledgment", methods=["POST"])
def api_student_sign_acknowledgment():
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required. Please sign in."}), 401

    data = request.get_json(silent=True) or {}
    course_id = (data.get("course_id") or "").strip()
    sig_data = (data.get("signature_data") or "").strip()
    comment = (data.get("comment") or "").strip()
    signed_source = (data.get("signed_source") or "").strip()

    if not course_id:
        return jsonify({"error": "Course ID is required."}), 400
    if not sig_data:
        return jsonify({"error": "Electronic signature is required."}), 400

    sid = user.get("student_id") or user.get("username")
    s_name = user.get("full_name") or sid

    pre_doc = courses_store.find_course(course_id)
    pre_status = ((pre_doc or {}).get("workflow") or {}).get("status", "").strip().lower()

    ok, msg, ack_rec = student_store.record_student_acknowledgment(
        student_id=sid,
        course_id=course_id,
        signature_data=sig_data,
        student_name=s_name,
        ip_address=request.remote_addr or "",
        comment=comment,
        signed_source=signed_source,
    )

    if not ok:
        return jsonify({"error": msg}), 400

    post_doc = courses_store.find_course(course_id)
    grade_gate = None
    student_ack_stats = None
    if post_doc:
        post_wf = post_doc.get("workflow") if isinstance(post_doc.get("workflow"), dict) else {}
        if (post_wf.get("status") or "").strip().lower() == "for_dean_approval" and (
            pre_status == "for_student_acknowledgment" or post_wf.get("auto_endorsed_to_dean")
        ):
            _notify_student_ack_threshold_if_transitioned(post_doc, actor=user)
        survey_rec = None
        try:
            import db_persistence
            survey_rec = db_persistence.get_student_survey_response_db(sid, course_id)
        except Exception:
            survey_rec = None
        survey_completed = bool(survey_rec and survey_rec.get("is_completed"))
        grade_gate = syllabus_workflow.evaluate_student_final_grade_gate(post_doc, sid, survey_completed)
        student_ack_stats = syllabus_workflow.get_student_acknowledgment_stats(post_doc)

    session["has_signature"] = True

    resp = jsonify({
        "success": True,
        "message": msg,
        "acknowledgment": ack_rec,
        "grade_gate": grade_gate,
        "student_ack_stats": student_ack_stats,
    })
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


@app.route("/api/student/save-signature", methods=["POST"])
def api_student_save_signature():
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401

    data = request.get_json(silent=True) or {}
    sig_data = (data.get("signature_data") or "").strip()
    if not sig_data:
        return jsonify({"error": "Signature data is required."}), 400

    sid = user.get("student_id") or user.get("username")
    saved = student_store.save_student_signature(sid, sig_data)
    if saved:
        session["has_signature"] = True
        return jsonify({"success": True, "message": "Electronic signature saved successfully!"})

    return jsonify({"error": "Failed to save signature."}), 500


@app.route("/api/student/change-password", methods=["POST"])
def api_student_change_password():
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if str(user.get("role") or "").strip().lower() != "student":
        return _apply_no_store_headers(jsonify({"error": "Forbidden: Student account required."})), 403
    csrf_err = _verify_student_monitoring_csrf()
    if csrf_err:
        return csrf_err

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _apply_no_store_headers(jsonify({"error": "Invalid JSON object payload."})), 400

    current_password = str(data.get("current_password") or "")
    new_password = str(data.get("new_password") or "")
    confirm_password = data.get("confirm_password")

    if not current_password:
        return _apply_no_store_headers(jsonify({
            "error": "Current password is required.",
            "error_code": "current_password_required",
        })), 400
    if not new_password:
        return _apply_no_store_headers(jsonify({
            "error": "New password is required.",
            "error_code": "new_password_required",
        })), 400
    if confirm_password is not None and new_password != str(confirm_password):
        return _apply_no_store_headers(jsonify({
            "error": "New password and confirmation password do not match.",
            "error_code": "password_mismatch",
        })), 400

    sid = user.get("student_id") or user.get("username")
    try:
        ok, msg = student_store.change_student_password(sid, current_password, new_password)
    except Exception as exc:
        app.logger.error("Student password change failed for %s: %s", sid, type(exc).__name__)
        return _apply_no_store_headers(jsonify({
            "error": "Unable to update password at this time. Please try again.",
            "error_code": "password_change_error",
        })), 500

    if not ok:
        return _apply_no_store_headers(jsonify({
            "error": msg or "Unable to update password.",
            "error_code": "password_change_failed",
        })), 400

    session["must_change_password"] = False
    session.modified = True
    return _apply_no_store_headers(jsonify({
        "success": True,
        "message": "Password updated successfully.",
    })), 200


@app.route("/api/courses/<course_id>/export-acknowledgment-pdf", methods=["GET"])
def api_export_course_acknowledgment_pdf(course_id):
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    import syllabus_acknowledgment_form
    bp_dict = doc.get("blueprint") or {}
    bp = SyllabusBlueprint.from_dict(bp_dict)
    user = current_user()
    pdf_bytes = syllabus_acknowledgment_form.generate_syllabus_acknowledgment_pdf(bp, doc, user=user)

    c_code = (doc.get("course_code") or "Course").replace(" ", "_")
    sec = (doc.get("section") or "1A").replace(" ", "_")
    filename = f"{c_code}_{sec}_FM-USeP-MID-07_Syllabus_Acknowledgment.pdf"

    return send_file(
        io.BytesIO(pdf_bytes),
        as_attachment=True,
        download_name=filename,
        mimetype="application/pdf",
    )

















@app.route("/api/courses/<course_id>/workflow/request-revision", methods=["POST"])
@faculty_tools_required
def api_request_syllabus_revision(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404
    data = request.get_json(silent=True) or {}
    reason = (data.get("reason") or data.get("revision_reason") or "").strip()
    try:
        wf = syllabus_workflow.request_revision(doc, user, reason=reason)
        courses_store.save_course_doc(doc)
        wf_view = syllabus_workflow.public_view(doc)
        wf_view["can_submit"] = False
        target_role = "Associate Dean" if (wf_view.get("revision_request") or {}).get("owner_is_program_head") else "Program Head"

        import notification_service
        reviewers = syllabus_workflow.get_reviewers_for_step(doc)
        notification_service.notify_revision_requested(doc, user, target_role, reviewers, reason)
        ccode = str(doc.get("course_code") or (doc.get("blueprint") or {}).get("metadata", {}).get("course_code") or "Course")
        req_name = user.get("full_name") or user.get("username") or "Faculty"
        user_notifications.notify_users(
            reviewers,
            event_type="revision_requested",
            title=f"Revision Request: {ccode} ({target_role})",
            message=f"{req_name} requested to unlock {ccode} for revision: {reason or 'No reason given.'}",
            target_ribbon="approvals",
            target_tab="tab-approvals",
            actor_username=user.get("username") or "",
            actor_name=req_name,
            doc=doc,
        )

        return jsonify({
            "success": True,
            "message": f"Syllabus revision request submitted successfully. Forwarded to {target_role} and Dean for approval.",
            "workflow": wf_view,
        })
    except syllabus_workflow.WorkflowError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/courses/<course_id>/workflow/revision-action", methods=["POST"])
@faculty_tools_required
def api_syllabus_revision_action(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404
    data = request.get_json(silent=True) or {}
    action = data.get("action") or data.get("decision") or ""
    remarks = (data.get("remarks") or "").strip()
    try:
        wf = syllabus_workflow.handle_revision_action(doc, user, action=action, remarks=remarks)
        courses_store.save_course_doc(doc)
        wf_view = syllabus_workflow.public_view(doc)
        status = wf_view.get("status")

        import notification_service
        ccode = str(doc.get("course_code") or (doc.get("blueprint") or {}).get("metadata", {}).get("course_code") or "Course")
        rev_name = user.get("full_name") or user.get("username") or "Reviewer"
        authors = user_notifications.resolve_course_author_usernames(doc)
        if status == "draft":
            msg = f"Syllabus revision request approved by Dean! Syllabus is now unlocked for Cycle {wf_view.get('cycle', 2)} updates."
            notification_service.notify_revision_decision(doc, "approved", user, remarks=remarks)
            user_notifications.notify_users(
                authors,
                event_type="revision_approved",
                title=f"Revision Request Approved: {ccode}",
                message=f"{rev_name} approved unlocking {ccode} for Cycle {wf_view.get('cycle', 2)} updates.",
                target_ribbon="syllabus",
                target_tab="tab-syllabus",
                actor_username=user.get("username") or "",
                actor_name=rev_name,
                doc=doc,
            )
        elif status == "revision_for_dean":
            msg = "Syllabus revision request endorsed and forwarded to the Dean for final approval."
            reviewers = syllabus_workflow.get_reviewers_for_step(doc)
            notification_service.notify_syllabus_forwarded(doc, "College Dean (Revision Approval)", reviewers, previous_signer=user, remarks=remarks)
            user_notifications.notify_users(
                reviewers,
                event_type="revision_endorsed",
                title=f"Dean Revision Approval Needed: {ccode}",
                message=f"{rev_name} endorsed the revision request for {ccode} to the College Dean.",
                target_ribbon="approvals",
                target_tab="tab-approvals",
                actor_username=user.get("username") or "",
                actor_name=rev_name,
                doc=doc,
            )
            user_notifications.notify_users(
                authors,
                event_type="revision_endorsed",
                title=f"Revision Request Endorsed: {ccode}",
                message=f"{rev_name} endorsed your revision request for {ccode} to the College Dean.",
                target_ribbon="syllabus",
                target_tab="tab-syllabus",
                actor_username=user.get("username") or "",
                actor_name=rev_name,
                doc=doc,
                exclude_actor=True,
            )
        elif status == "approved":
            msg = "Syllabus revision request was rejected. The syllabus remains approved and locked."
            notification_service.notify_revision_decision(doc, "rejected", user, remarks=remarks)
            user_notifications.notify_users(
                authors,
                event_type="revision_rejected",
                title=f"Revision Request Rejected: {ccode}",
                message=f"{rev_name} rejected the revision request for {ccode}. Remarks: {remarks or 'None provided.'}",
                target_ribbon="syllabus",
                target_tab="tab-syllabus",
                actor_username=user.get("username") or "",
                actor_name=rev_name,
                doc=doc,
            )
        else:
            msg = "Revision request updated."
        return jsonify({
            "success": True,
            "message": msg,
            "workflow": wf_view,
        })
    except syllabus_workflow.WorkflowError as e:
        return jsonify({"error": str(e)}), 400


# =========================================================================
# CLASS RECORD SEQUENTIAL SIGN-OFF & GRADE LOCK-IN APIS
# =========================================================================


@app.route("/api/workflow/dispatch-reminders", methods=["POST"])
def api_dispatch_workflow_reminders():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    if not is_authorized_oversight_user(user):
        return jsonify({"error": "Forbidden: Dispatching institutional bottleneck reminders is restricted to Dean, Associate Dean, Program Heads, QA Head, Staff, and Admin."}), 403
    import notification_service
    result = notification_service.check_and_dispatch_bottleneck_reminders(force=True)
    return jsonify({
        "success": True,
        "message": f"Successfully evaluated signature queues. Dispatched {result['reminded_count']} overdue bottleneck reminder notification(s).",
        "reminded_count": result["reminded_count"],
        "reminded_courses": result["reminded_courses"]
    })


@app.route("/api/courses/<course_id>/workflow/send-reminder", methods=["POST"])
def api_send_course_reminder(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404
    wf = syllabus_workflow.get_workflow(doc)
    if wf.get("status") in syllabus_workflow.EDITABLE_STATUSES or wf.get("status") == "approved":
        return jsonify({"error": "This course is not currently awaiting review sign-off."}), 400
    import notification_service
    reviewers = syllabus_workflow.get_reviewers_for_step(doc)
    if not reviewers:
        return jsonify({"error": "No pending reviewers found for the current step."}), 400
    q_age = syllabus_workflow.get_queue_age(doc)
    days = q_age.get("days_in_queue", 0.0)
    notification_service.notify_bottleneck_reminder(doc, reviewers, days)
    now_iso = time_utils.now_iso()
    wf["last_reminder_sent_at"] = now_iso
    syllabus_workflow._log(
        wf,
        by=user["username"],
        action="reminder_sent",
        remarks=f"Review reminder dispatched by {user.get('full_name') or user['username']} ({days} days in queue)",
        step=wf.get("current_step") or wf.get("status")
    )
    courses_store.save_course_doc(doc)
    return jsonify({
        "success": True,
        "message": f"Follow-up reminder sent to {len(reviewers)} reviewer(s) ({', '.join(r['full_name'] for r in reviewers)}).",
        "reviewers": reviewers,
        "days_in_queue": days
    })


@app.route("/api/notifications/log", methods=["GET"])
def api_get_notifications_log():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    import notification_service
    limit = request.args.get("limit", 50, type=int)
    return jsonify({
        "notifications": notification_service.get_recent_notifications(limit)
    })


@app.route("/api/courses/<course_id>/class-record/workflow", methods=["GET"])
def api_get_class_record_workflow(course_id):
    user = current_user()
    uname = user["username"] if user else "default"
    doc = courses_store.get_course(uname, course_id) or courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Subject '{course_id}' not found."}), 404
    cr_view = class_record_workflow.public_cr_view(doc, user)
    return jsonify({
        "course_id": course_id,
        "class_record_workflow": cr_view,
    })


@app.route("/api/courses/<course_id>/class-record/inspection", methods=["GET"])
def api_get_class_record_inspection(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401

    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Subject '{course_id}' not found."}), 404

    is_admin = (user.get("role") == "admin")
    u_lower = (user.get("username") or "").strip().lower()
    owner_lower = (doc.get("owner") or "").strip().lower()
    authors = courses_store.get_doc_authors(doc)
    author_unames = {(a.get("username") or "").strip().lower() for a in authors}
    is_author_or_owner = bool(u_lower) and (u_lower == owner_lower or u_lower in author_unames)
    is_oversight = is_authorized_oversight_user(user)
    can_sign = class_record_workflow.user_can_sign_class_record(user, doc)

    if not (is_admin or is_author_or_owner or is_oversight or can_sign):
        return jsonify({"error": "Forbidden: you are not authorized to inspect this Class Record."}), 403

    packet = class_record_workflow.build_class_record_inspection_packet(doc, user)
    return jsonify(packet), 200


@app.route("/api/courses/<course_id>/class-record/submit", methods=["POST"])
@faculty_tools_required
def api_submit_class_record(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Subject '{course_id}' not found."}), 404
    err = check_syllabus_approved_for_step(doc, 3)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    notes = (data.get("notes") or data.get("submission_notes") or "").strip()
    sig_data = data.get("signature_data") or user.get("signature_data") or ""
    try:
        cr_wf = class_record_workflow.submit_class_record(doc, user, notes=notes, signature_data=sig_data)
        courses_store.save_course_doc(doc, raise_on_db_error=True if config.USE_FIREBASE else False)
        cr_view = class_record_workflow.public_cr_view(doc, user)

        reviewers = class_record_workflow.get_cr_reviewers_for_step(doc)
        bp = doc.get("blueprint") or {}
        meta = bp.get("metadata") or {}
        ccode = str(doc.get("course_code") or meta.get("course_code") or "Course")
        sec = str(doc.get("section") or meta.get("section") or "")
        actor_uname = user.get("username") or ""
        actor_name = user.get("full_name") or actor_uname or "Faculty"
        step_lbl = (cr_view.get("current_step") or {}).get("label") or cr_view.get("current_step_label") or "Reviewer"
        user_notifications.notify_users(
            reviewers,
            event_type="class_record_submitted",
            title=f"Class Record Awaiting {step_lbl}: {ccode}",
            message=f"{actor_name} finalized and submitted the Class Record for {ccode} ({sec}) for your review.",
            target_ribbon="approvals",
            target_tab="tab-approvals",
            actor_username=actor_uname,
            actor_name=actor_name,
            doc=doc,
        )

        return jsonify({
            "success": True,
            "message": f"Class record finalized and submitted for institutional sign-off. ({cr_view['status_label']})",
            "class_record_workflow": cr_view,
        })
    except class_record_workflow.ClassRecordReceiptThresholdError as e:
        return jsonify({
            "error": str(e),
            "code": "receipt_completion_below_threshold",
            "receipt_stats": e.stats,
        }), 422
    except class_record_workflow.ClassRecordWorkflowError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/courses/<course_id>/class-record/sign", methods=["POST"])
def api_sign_class_record(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Subject '{course_id}' not found."}), 404
    err = check_syllabus_approved_for_step(doc, 3)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    decision = (data.get("decision") or "approve").strip().lower()
    remarks = (data.get("remarks") or "").strip()
    sig_data = data.get("signature_data") or user.get("signature_data") or ""
    _insp_raw = data.get("inspection_confirmed")
    inspection_confirmed = (
        _insp_raw
        if isinstance(_insp_raw, bool)
        else str(_insp_raw or "").strip().lower() in ("1", "true", "yes")
    )
    inspected_at = (data.get("inspected_at") or "").strip() or None
    try:
        cr_wf = class_record_workflow.sign_class_record(
            doc,
            user,
            decision=decision,
            remarks=remarks,
            signature_data=sig_data,
            inspection_confirmed=inspection_confirmed,
            inspected_at=inspected_at,
            require_inspection=True,
        )
        courses_store.save_course_doc(doc, raise_on_db_error=True if config.USE_FIREBASE else False)
        cr_view = class_record_workflow.public_cr_view(doc, user)

        authors = user_notifications.resolve_course_author_usernames(doc)
        bp = doc.get("blueprint") or {}
        meta = bp.get("metadata") or {}
        ccode = str(doc.get("course_code") or meta.get("course_code") or "Course")
        sec = str(doc.get("section") or meta.get("section") or "")
        actor_uname = user.get("username") or ""
        actor_name = user.get("full_name") or actor_uname or "Reviewer"
        archived_cycle = None

        if decision == "return":
            user_notifications.notify_users(
                authors,
                event_type="class_record_returned",
                title=f"Class Record Returned: {ccode}",
                message=f"{actor_name} returned the Class Record for {ccode} ({sec}) for grade revision. Remarks: {remarks}",
                target_ribbon="gradebook",
                target_tab="tab-gradebook",
                actor_username=actor_uname,
                actor_name=actor_name,
                doc=doc,
                exclude_actor=True,
            )
            action_msg = "returned for grade revision"
        elif cr_wf.get("status") == "finalized":
            user_notifications.notify_users(
                authors,
                event_type="class_record_finalized",
                title=f"Class Record Finalized & Locked: {ccode}",
                message=f"{actor_name} granted final approval and sealed official grades for {ccode} ({sec}).",
                target_ribbon="gradebook",
                target_tab="tab-gradebook",
                actor_username=actor_uname,
                actor_name=actor_name,
                doc=doc,
                exclude_actor=True,
            )
            try:
                archive_fn = getattr(cqi_archive, "maybe_archive_completed_cycle", None) or getattr(
                    cqi_archive, "maybe_archive_cqi_cycle", None
                )
                if callable(archive_fn):
                    archived_cycle = archive_fn(doc)
                    if archived_cycle:
                        _notify_cqi_cycle_archived(archived_cycle, doc=doc, actor=user)
            except Exception as arch_exc:
                app.logger.warning("CQI archive hook after CR finalization failed safely: %s", arch_exc)
            action_msg = "signed and finalized successfully"
        else:
            next_reviewers = class_record_workflow.get_cr_reviewers_for_step(doc)
            next_lbl = (cr_view.get("current_step") or {}).get("label") or cr_view.get("current_step_label") or "Next Reviewer"
            user_notifications.notify_users(
                next_reviewers,
                event_type="class_record_review_pending",
                title=f"Class Record Awaiting {next_lbl}: {ccode}",
                message=f"{actor_name} endorsed the Class Record for {ccode} ({sec}); now awaiting {next_lbl}.",
                target_ribbon="approvals",
                target_tab="tab-approvals",
                actor_username=actor_uname,
                actor_name=actor_name,
                doc=doc,
            )
            user_notifications.notify_users(
                authors,
                event_type="class_record_endorsed",
                title=f"Class Record Endorsed: {ccode}",
                message=f"{actor_name} endorsed the Class Record for {ccode} ({sec}) to {next_lbl}.",
                target_ribbon="gradebook",
                target_tab="tab-gradebook",
                actor_username=actor_uname,
                actor_name=actor_name,
                doc=doc,
                exclude_actor=True,
            )
            action_msg = "signed and endorsed successfully"

        return jsonify({
            "success": True,
            "message": f"Class record {action_msg}. (Current stage: {cr_view['status_label']})",
            "class_record_workflow": cr_view,
            "archived_cqi_cycle": archived_cycle,
        })
    except class_record_workflow.ClassRecordWorkflowError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/courses/<course_id>/class-record/request-revision", methods=["POST"])
@faculty_tools_required
def api_request_class_record_revision(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Subject '{course_id}' not found."}), 404
    err = check_syllabus_approved_for_step(doc, 3)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    reason = (data.get("reason") or data.get("revision_reason") or "").strip()
    try:
        cr_wf = class_record_workflow.request_class_record_revision(doc, user, reason=reason)
        courses_store.save_course_doc(doc)
        cr_view = class_record_workflow.public_cr_view(doc, user)
        return jsonify({
            "success": True,
            "message": "Class record unlocked for grade revision. You can now adjust student scores and re-submit.",
            "class_record_workflow": cr_view,
        })
    except class_record_workflow.ClassRecordWorkflowError as e:
        return jsonify({"error": str(e)}), 400


# =========================================================================
# CLO ASSESSMENT REPORT (FM-USeP-MID-10) AUTO-SYNC, PERSISTENCE & WORKFLOW
# =========================================================================

def _normalize_clo_report_state(
    clo_rep: Any,
    co_ids: Optional[List[str]] = None,
    default_last_synced_at: str = "",
) -> Dict[str, Any]:
    """Normalizes `blueprint['clo_report']` state so remarks, actions needed, and action taken maps are always well-formed."""
    out = copy.deepcopy(clo_rep) if isinstance(clo_rep, dict) else {}
    remarks_by_clo = copy.deepcopy(out.get("remarks_by_clo")) if isinstance(out.get("remarks_by_clo"), dict) else {}
    actions_by_clo = copy.deepcopy(out.get("actions_needed_by_clo")) if isinstance(out.get("actions_needed_by_clo"), dict) else {}
    action_taken_by_clo = copy.deepcopy(out.get("action_taken_by_clo")) if isinstance(out.get("action_taken_by_clo"), dict) else {}
    action_plans_by_clo = copy.deepcopy(out.get("action_plans_by_clo")) if isinstance(out.get("action_plans_by_clo"), dict) else {}
    target_overrides = copy.deepcopy(out.get("target_overrides")) if isinstance(out.get("target_overrides"), dict) else {}
    auto_by_clo = copy.deepcopy(out.get("auto_generated_by_clo")) if isinstance(out.get("auto_generated_by_clo"), dict) else {}

    per_clo = out.get("per_clo")
    if isinstance(per_clo, dict):
        for cid, entry in per_clo.items():
            if not isinstance(entry, dict):
                continue
            if cid not in remarks_by_clo and entry.get("remarks") is not None:
                remarks_by_clo[cid] = str(entry.get("remarks") or "")
            if cid not in actions_by_clo and entry.get("actions_needed") is not None:
                actions_by_clo[cid] = str(entry.get("actions_needed") or "")
            if cid not in action_taken_by_clo and entry.get("action_taken") is not None:
                action_taken_by_clo[cid] = str(entry.get("action_taken") or "")
            if cid not in action_plans_by_clo and isinstance(entry.get("action_plan"), dict):
                action_plans_by_clo[cid] = copy.deepcopy(entry["action_plan"])

    for co_id in (co_ids or []):
        if not co_id:
            continue
        remarks_by_clo.setdefault(co_id, "")
        actions_by_clo.setdefault(co_id, "")
        action_taken_by_clo.setdefault(co_id, "")
        if not isinstance(action_plans_by_clo.get(co_id), dict):
            action_plans_by_clo.setdefault(co_id, {})

    out["remarks_by_clo"] = remarks_by_clo
    out["actions_needed_by_clo"] = actions_by_clo
    out["action_taken_by_clo"] = action_taken_by_clo
    out["action_plans_by_clo"] = action_plans_by_clo
    out["general_remarks"] = str(out.get("general_remarks") or "")
    out["target_overrides"] = target_overrides
    out["auto_generated_by_clo"] = auto_by_clo
    out["updated_at"] = str(out.get("updated_at") or "")
    out["last_synced_at"] = str(out.get("last_synced_at") or default_last_synced_at or "")
    return out


def _build_synced_clo_report_payload(
    doc: Dict[str, Any],
    force_sync: bool = False,
    regenerate_narratives: bool = False,
    use_ai: bool = False,
    explicit_gemini_key: str = "",
) -> Dict[str, Any]:
    """
    Synchronizes approved syllabus course_outcomes, summative syllabus_assessment_activities,
    and rubrics with persisted metadata["course_assessment_plan"] and blueprint["clo_report"],
    computing live per-CLO metrics and data-driven (or optional Gemini AI) narratives.
    Preserves existing faculty manual edits unless force_sync=True or regenerate_narratives=True.
    """
    raw_bp = (doc or {}).get("blueprint") if isinstance(doc, dict) else {}
    bp = copy.deepcopy(raw_bp) if isinstance(raw_bp, dict) else {}
    meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}

    raw_outcomes = bp.get("course_outcomes")
    outcomes = [
        copy.deepcopy(co) for co in (raw_outcomes if isinstance(raw_outcomes, list) else [])
        if isinstance(co, dict) and str(co.get("co_id") or "").strip()
    ]
    raw_rubrics = bp.get("rubrics")
    rubrics = [
        copy.deepcopy(r) for r in (raw_rubrics if isinstance(raw_rubrics, list) else [])
        if isinstance(r, dict)
    ]

    raw_acts = meta.get("syllabus_assessment_activities")
    if not isinstance(raw_acts, list):
        raw_acts = []

    syl_acts: List[Dict[str, Any]] = []
    for a in raw_acts:
        if not isinstance(a, dict):
            continue
        code = str(a.get("code") or "").strip().upper()
        atype = str(a.get("type") or "").strip().lower()
        is_formative = atype.startswith("form") or code.startswith("FA")
        is_summative = atype.startswith("summ") or code.startswith("SA")
        try:
            wt_val = float(a.get("weight_pct") or 0.0)
        except (TypeError, ValueError):
            wt_val = 0.0
        if not is_formative and (is_summative or wt_val > 0) and (code or str(a.get("activity") or "").strip()):
            syl_acts.append(copy.deepcopy(a))

    if not syl_acts:
        seen_codes: Set[str] = set()
        for cat in (bp.get("categories") or []):
            if not isinstance(cat, dict):
                continue
            if str(cat.get("assessment_type") or "SA").strip().upper() != "SA":
                continue
            a_code = str(cat.get("assessment_code") or "").strip().upper()
            if not a_code or a_code in seen_codes:
                continue
            seen_codes.add(a_code)
            clos_found: List[str] = []
            for it in (cat.get("items") or []):
                if not isinstance(it, dict):
                    continue
                for tok in re.split(r"[,;/]+", str(it.get("co_id") or "")):
                    t_clean = tok.strip().upper()
                    if t_clean and t_clean not in clos_found:
                        clos_found.append(t_clean)
            try:
                wt_val = float(cat.get("weight_pct") or 0.0)
            except (TypeError, ValueError):
                wt_val = 0.0
            syl_acts.append({
                "code": a_code,
                "activity": str(cat.get("name") or a_code).strip(),
                "type": "Summative",
                "weight_pct": wt_val,
                "clo_aligned": ", ".join(clos_found),
            })

    def_rubric_text = (
        "Objective / Concept-type Items Score / Problem Solving Items Score "
        "(with Rubric in Problem Solving) / Short Essay Items Score (with Rubric in Short Essay)"
    )
    existing_plan_raw = meta.get("course_assessment_plan")
    existing_plan = [
        copy.deepcopy(r) for r in existing_plan_raw
        if isinstance(r, dict) and not str(r.get("code") or "").strip().upper().startswith("FA")
    ] if isinstance(existing_plan_raw, list) else []

    co_ids = [str(co.get("co_id") or "").strip() for co in outcomes]

    if existing_plan and not force_sync:
        cap_out = existing_plan
        for row in cap_out:
            c_plans = row.get("clo_plans")
            if not isinstance(c_plans, dict):
                c_plans = {}
                row["clo_plans"] = c_plans
            for co_id in co_ids:
                if co_id and co_id not in c_plans:
                    c_plans[co_id] = "N/A"
    else:
        existing_by_code = {
            str(r.get("code") or "").strip().upper(): r
            for r in existing_plan if str(r.get("code") or "").strip()
        }
        cap_out = []
        for idx, act in enumerate(syl_acts):
            code = str(act.get("code") or f"SA{idx + 1}").strip().upper()
            act_name = str(act.get("activity") or act.get("description") or code).strip()
            try:
                wt = float(act.get("weight_pct") or 0.0)
            except (TypeError, ValueError):
                wt = 0.0
            label = f"{act_name} ({wt:.0f}%)"
            aligned_raw = str(act.get("clo_aligned") or "").strip()
            aligned_clos = _parse_item_clo_list(aligned_raw, co_ids) if aligned_raw else []
            existing_row = existing_by_code.get(code) if not force_sync else None

            rubric_desc = def_rubric_text
            matched_rubric = next(
                (r for r in rubrics if any(str(ac).strip().upper() == code for ac in (r.get("assessment_codes") or []))),
                None,
            )
            if matched_rubric and str(matched_rubric.get("title") or "").strip():
                rubric_desc = f"{str(matched_rubric['title']).strip()} (Rubric-evaluated)"
            elif str(act.get("description") or "").strip():
                rubric_desc = str(act["description"]).strip()

            clo_plans: Dict[str, str] = {}
            for co_id in co_ids:
                if existing_row and isinstance(existing_row.get("clo_plans"), dict) and co_id in existing_row["clo_plans"]:
                    clo_plans[co_id] = existing_row["clo_plans"][co_id]
                else:
                    is_aligned = (not aligned_clos) or any(c.upper() == co_id.upper() for c in aligned_clos)
                    clo_plans[co_id] = rubric_desc if is_aligned else "N/A"

            cap_out.append({
                "code": code,
                "component_name": (existing_row.get("component_name") if existing_row and existing_row.get("component_name") else label),
                "weight_pct": wt if wt > 0 else (existing_row.get("weight_pct", 0.0) if existing_row else 0.0),
                "block_height": (existing_row.get("block_height") if existing_row and existing_row.get("block_height") else 70),
                "clo_plans": clo_plans,
            })

    now_iso = time_utils.now_iso()
    existing_clo_rep = bp.get("clo_report")
    clo_rep = _normalize_clo_report_state(existing_clo_rep, co_ids=co_ids, default_last_synced_at=now_iso)
    remarks_by_clo = clo_rep["remarks_by_clo"]
    actions_by_clo = clo_rep["actions_needed_by_clo"]
    action_taken_by_clo = clo_rep["action_taken_by_clo"]
    auto_by_clo = clo_rep["auto_generated_by_clo"]

    clo_rep_out = {
        **clo_rep,
        "last_synced_at": now_iso if (force_sync or not clo_rep.get("last_synced_at")) else str(clo_rep.get("last_synced_at")),
    }

    current_sig = clo_narrative_engine.compute_score_signature(bp)
    clo_metrics, sa_rows, overall_weighted = clo_narrative_engine.compute_clo_metrics(bp)

    has_missing_failed_action_taken = any(
        m.get("has_scores")
        and not m.get("attained")
        and not str(action_taken_by_clo.get(m.get("co_id") or "") or "").strip()
        and auto_by_clo.get(m.get("co_id") or "") is not False
        for m in clo_metrics
    )
    narratives_empty = bool(co_ids) and (
        not any(str(remarks_by_clo.get(c) or "").strip() for c in co_ids)
        or not any(str(actions_by_clo.get(c) or "").strip() for c in co_ids)
        or not str(clo_rep_out.get("general_remarks") or "").strip()
        or has_missing_failed_action_taken
    )
    sig_changed = bool(co_ids) and (str(clo_rep.get("score_signature") or "") != current_sig)
    is_locked = clo_report_workflow.is_clo_report_locked(doc) if isinstance(doc, dict) else False

    narratives_updated = False
    generation_source = str(clo_rep.get("generation_source") or "deterministic")
    should_generate = bool(co_ids) and (
        force_sync or regenerate_narratives or narratives_empty or sig_changed
    ) and (not is_locked or force_sync or regenerate_narratives)

    if should_generate:
        doc_ctx = copy.deepcopy(doc) if isinstance(doc, dict) else {}
        doc_ctx["blueprint"] = bp
        bp["clo_report"] = clo_rep_out
        gen_res = clo_narrative_engine.generate_clo_narratives(
            doc_ctx,
            force_regenerate=bool(regenerate_narratives),
            use_ai=bool(use_ai),
            gemini_api_key=explicit_gemini_key,
        )
        clo_rep_out["remarks_by_clo"] = gen_res["remarks_by_clo"]
        clo_rep_out["actions_needed_by_clo"] = gen_res["actions_needed_by_clo"]
        if isinstance(gen_res.get("action_plans_by_clo"), dict):
            clo_rep_out["action_plans_by_clo"] = copy.deepcopy(gen_res["action_plans_by_clo"])
        gen_action_taken = gen_res.get("action_taken_by_clo")
        if isinstance(gen_action_taken, dict):
            clo_rep_out["action_taken_by_clo"] = copy.deepcopy(gen_action_taken)
        else:
            existing_at = clo_rep_out.get("action_taken_by_clo") or {}
            auto_map = gen_res.get("auto_generated_by_clo") or {}
            metrics_by_id = {str(m.get("co_id") or "").strip(): m for m in (gen_res.get("clo_metrics") or [])}
            fallback_at: Dict[str, str] = {}
            for cid in co_ids:
                m = metrics_by_id.get(cid, {})
                is_failed = bool(m.get("has_scores") and not m.get("attained"))
                if not regenerate_narratives and auto_map.get(cid) is False:
                    fallback_at[cid] = str(existing_at.get(cid) or "")
                elif is_failed:
                    fallback_at[cid] = str(gen_res["actions_needed_by_clo"].get(cid) or existing_at.get(cid) or "")
                else:
                    fallback_at[cid] = str(existing_at.get(cid) or "") if auto_map.get(cid) is False else ""
            clo_rep_out["action_taken_by_clo"] = fallback_at
        clo_rep_out["general_remarks"] = gen_res["general_remarks"]
        clo_rep_out["auto_generated_by_clo"] = gen_res["auto_generated_by_clo"]
        clo_rep_out["auto_generated_general_remarks"] = gen_res["auto_generated_general_remarks"]
        clo_rep_out["manual_general_remarks"] = gen_res["manual_general_remarks"]
        clo_rep_out["score_signature"] = gen_res["score_signature"]
        clo_rep_out["generation_source"] = gen_res["generation_source"]
        clo_rep_out["last_auto_refreshed_at"] = now_iso
        clo_rep_out["updated_at"] = now_iso
        clo_metrics = gen_res["clo_metrics"]
        sa_rows = gen_res["sa_rows"]
        overall_weighted = gen_res["overall_weighted"]
        generation_source = gen_res["generation_source"]
        narratives_updated = True
    elif not clo_rep_out.get("score_signature"):
        clo_rep_out["score_signature"] = current_sig

    clo_rep_out = _normalize_clo_report_state(clo_rep_out, co_ids=co_ids, default_last_synced_at=now_iso)

    return {
        "course_outcomes": outcomes,
        "synced_outcomes": outcomes,
        "rubrics": rubrics,
        "syllabus_assessment_activities": syl_acts,
        "synced_assessments": syl_acts,
        "course_assessment_plan": cap_out,
        "clo_report": clo_rep_out,
        "sa_rows": sa_rows,
        "overall_weighted": overall_weighted,
        "clo_metrics": clo_metrics,
        "generation_source": generation_source,
        "narratives_updated": narratives_updated,
        "synced_hash": syllabus_workflow.compute_hash(bp) if bp else "",
    }


@app.route("/api/courses/<course_id>/clo-report", methods=["GET"])
def api_get_course_clo_report(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404
    if not (
        _user_can_edit_course(user, doc)
        or is_authorized_oversight_user(user)
        or clo_report_workflow.user_can_review_clo_report(user, doc)
    ):
        return jsonify({"error": "Forbidden: you do not have access to this course's CLO Report."}), 403

    force_raw = str(request.args.get("force_sync") or "").strip().lower()
    force_sync = force_raw in ("1", "true", "yes")
    synced = _build_synced_clo_report_payload(
        doc,
        force_sync=force_sync,
        regenerate_narratives=False,
        use_ai=False,
    )

    if (
        (force_sync or synced.get("narratives_updated"))
        and not clo_report_workflow.is_clo_report_locked(doc)
        and _user_can_edit_course(user, doc)
    ):
        try:
            updated, err_msg = courses_store.patch_course_delta(
                course_id,
                {
                    "course_assessment_plan": synced["course_assessment_plan"],
                    "clo_report_patch": synced["clo_report"],
                },
                actor=user["username"],
            )
            if updated and not err_msg:
                doc = updated
        except Exception as _persist_err:
            logger.debug("Non-fatal CLO report auto-sync persist error for %s: %s", course_id, _persist_err)

    clo_view = clo_report_workflow.public_clo_report_workflow_view(doc, user)
    bp = doc.get("blueprint") or {}
    meta = bp.get("metadata") or {}
    wf = doc.get("workflow") or {}
    ev_idx = _safe_course_assessment_evidence_index(doc)
    return jsonify({
        "success": True,
        "course_id": doc.get("id") or course_id,
        "course_code": doc.get("course_code") or meta.get("course_code") or "",
        "course_title": doc.get("course_title") or meta.get("course_title") or "",
        "section": doc.get("section") or meta.get("section") or "",
        "clo_report_workflow": clo_view,
        "approved_syllabus": {
            "status": wf.get("status", "draft"),
            "approved_at": wf.get("dean_approved_at") or wf.get("approved_at"),
        },
        "evidence_index": ev_idx,
        "assessment_evidence": ev_idx,
        **synced,
    })


@app.route("/api/courses/<course_id>/clo-report/sync", methods=["POST"])
@faculty_tools_required
def api_sync_course_clo_report(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404
    if not _user_can_edit_course(user, doc):
        return jsonify({"error": "Forbidden: you do not own or co-author this course."}), 403
    if clo_report_workflow.is_clo_report_locked(doc):
        return jsonify({"error": "CLO Report is locked during review or after approval."}), 409

    body = request.get_json(silent=True) or {}
    use_ai = bool(body.get("use_ai", True))
    explicit_gemini_key = str(body.get("gemini_api_key") or "").strip()

    synced = _build_synced_clo_report_payload(
        doc,
        force_sync=True,
        regenerate_narratives=True,
        use_ai=use_ai,
        explicit_gemini_key=explicit_gemini_key,
    )

    updated, err_msg = courses_store.patch_course_delta(
        course_id,
        {
            "course_assessment_plan": synced["course_assessment_plan"],
            "clo_report_patch": synced["clo_report"],
        },
        actor=user["username"],
    )
    if err_msg or not updated:
        code = 409 if err_msg and "locked" in err_msg.lower() else 400
        return jsonify({"error": err_msg or "Failed to persist synced CLO Report."}), code

    updated_bp = updated.get("blueprint") or {}
    updated_meta = updated_bp.get("metadata") or {}
    synced_co_ids = [str(co.get("co_id") or "").strip() for co in (synced.get("synced_outcomes") or []) if isinstance(co, dict)]
    clo_rep_resp = _normalize_clo_report_state(updated_bp.get("clo_report") or synced["clo_report"], co_ids=synced_co_ids)
    clo_view = clo_report_workflow.public_clo_report_workflow_view(updated, user)
    wf = updated.get("workflow") or {}
    ev_idx = _safe_course_assessment_evidence_index(updated)
    return jsonify({
        "success": True,
        "course_id": updated.get("id") or course_id,
        "course_assessment_plan": updated_meta.get("course_assessment_plan") or synced["course_assessment_plan"],
        "clo_report": clo_rep_resp,
        "clo_report_workflow": clo_view,
        "synced_outcomes": synced["synced_outcomes"],
        "synced_assessments": synced["synced_assessments"],
        "clo_metrics": synced["clo_metrics"],
        "generation_source": synced["generation_source"],
        "sa_rows": synced["sa_rows"],
        "overall_weighted": synced["overall_weighted"],
        "synced_hash": synced["synced_hash"],
        "approved_syllabus": {
            "status": wf.get("status", "draft"),
            "approved_at": wf.get("dean_approved_at") or wf.get("approved_at"),
        },
        "evidence_index": ev_idx,
        "assessment_evidence": ev_idx,
    })


@app.route("/api/courses/<course_id>/clo-report", methods=["PUT"])
@faculty_tools_required
def api_save_course_clo_report(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401
    doc = courses_store._find_course_raw(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404
    if not _user_can_edit_course(user, doc):
        return jsonify({"error": "Forbidden: you do not own or co-author this course."}), 403
    if clo_report_workflow.is_clo_report_locked(doc):
        return jsonify({"error": "CLO Report is locked during review or after approval."}), 409

    data = request.get_json(silent=True) or {}
    clo_patch: Dict[str, Any] = {}
    if isinstance(data.get("clo_report"), dict):
        clo_patch.update(data["clo_report"])
    for k in (
        "remarks_by_clo",
        "actions_needed_by_clo",
        "action_taken_by_clo",
        "action_plans_by_clo",
        "general_remarks",
        "target_overrides",
        "last_synced_at",
        "auto_generated_by_clo",
        "manual_general_remarks",
        "auto_generated_general_remarks",
    ):
        if k in data:
            clo_patch[k] = data[k]

    existing_bp = doc.get("blueprint") if isinstance(doc.get("blueprint"), dict) else {}
    existing_clo_rep = existing_bp.get("clo_report") if isinstance(existing_bp.get("clo_report"), dict) else {}
    existing_ap = existing_clo_rep.get("action_plans_by_clo") if isinstance(existing_clo_rep.get("action_plans_by_clo"), dict) else {}
    if isinstance(clo_patch.get("action_plans_by_clo"), dict):
        _ap_fields = (
            "observed_result_evidence",
            "concrete_actions",
            "target_metric",
            "responsible_person",
            "timeline",
            "required_resources",
            "verification_method",
        )
        merged_ap = copy.deepcopy(existing_ap)
        for co_k, plan_val in clo_patch["action_plans_by_clo"].items():
            if not isinstance(plan_val, dict):
                continue
            prev_entry = merged_ap.get(co_k) if isinstance(merged_ap.get(co_k), dict) else {}
            clean_entry = dict(prev_entry)
            for fk in _ap_fields:
                if fk in plan_val:
                    clean_entry[fk] = "" if plan_val[fk] is None else str(plan_val[fk])
                else:
                    clean_entry.setdefault(fk, "")
            merged_ap[co_k] = clean_entry
        clo_patch["action_plans_by_clo"] = merged_ap
    existing_at = existing_clo_rep.get("action_taken_by_clo") if isinstance(existing_clo_rep.get("action_taken_by_clo"), dict) else {}
    if isinstance(clo_patch.get("action_taken_by_clo"), dict):
        incoming_at = clo_patch["action_taken_by_clo"]
        merged_at = copy.deepcopy(existing_at)
        explicit_auto = clo_patch.get("auto_generated_by_clo") if isinstance(clo_patch.get("auto_generated_by_clo"), dict) else {}
        auto_patch = dict(explicit_auto)
        for co_k, new_val in incoming_at.items():
            clean_val = "" if new_val is None else str(new_val)
            merged_at[co_k] = clean_val
            if co_k not in explicit_auto and clean_val.strip() != str(existing_at.get(co_k) or "").strip():
                auto_patch[co_k] = False
        clo_patch["action_taken_by_clo"] = merged_at
        if auto_patch:
            clo_patch["auto_generated_by_clo"] = auto_patch

    delta_payload: Dict[str, Any] = {}
    if clo_patch:
        delta_payload["clo_report_patch"] = clo_patch
    if isinstance(data.get("course_assessment_plan"), list):
        delta_payload["course_assessment_plan"] = data["course_assessment_plan"]
    if not delta_payload:
        delta_payload["clo_report_patch"] = {}

    updated, err_msg = courses_store.patch_course_delta(course_id, delta_payload, actor=user["username"])
    if err_msg or not updated:
        code = 409 if err_msg and "locked" in err_msg.lower() else 400
        return jsonify({"error": err_msg or "Failed to save CLO Report."}), code

    updated_bp = updated.get("blueprint") or {}
    updated_meta = updated_bp.get("metadata") or {}
    updated_co_ids = [
        str(co.get("co_id") or "").strip()
        for co in (updated_bp.get("course_outcomes") or [])
        if isinstance(co, dict)
    ]
    clo_rep_resp = _normalize_clo_report_state(updated_bp.get("clo_report") or {}, co_ids=updated_co_ids)
    clo_view = clo_report_workflow.public_clo_report_workflow_view(updated, user)
    return jsonify({
        "success": True,
        "course_id": updated.get("id") or course_id,
        "clo_report": clo_rep_resp,
        "course_assessment_plan": updated_meta.get("course_assessment_plan") or [],
        "clo_report_workflow": clo_view,
        "updated_at": updated.get("updated_at"),
    })


@app.route("/api/courses/<course_id>/clo-report/submit", methods=["POST"])
@faculty_tools_required
def api_submit_course_clo_report(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    data = request.get_json(silent=True) or {}
    notes = (data.get("notes") or data.get("submission_notes") or "").strip()
    sig_data = data.get("signature_data") or user.get("signature_data") or ""
    try:
        clo_report_workflow.submit_clo_report(doc, user, notes=notes, signature_data=sig_data)
        courses_store.save_course_doc(doc)
        clo_view = clo_report_workflow.public_clo_report_workflow_view(doc, user)

        reviewers = clo_report_workflow.next_reviewers_for_clo_report(doc)
        bp = doc.get("blueprint") or {}
        meta = bp.get("metadata") or {}
        ccode = str(doc.get("course_code") or meta.get("course_code") or "Course")
        sec = str(doc.get("section") or meta.get("section") or "")
        actor_uname = user.get("username") or ""
        actor_name = user.get("full_name") or actor_uname or "Faculty"
        user_notifications.notify_users(
            reviewers,
            event_type="clo_report_submitted",
            title=f"CLO Report Awaiting {clo_view['target_reviewer_label']}: {ccode}",
            message=f"{actor_name} submitted the CLO Assessment Report for {ccode} ({sec}) for your review.",
            target_ribbon="approvals",
            target_tab="tab-approvals",
            actor_username=actor_uname,
            actor_name=actor_name,
            doc=doc,
        )
        return jsonify({
            "success": True,
            "message": f"CLO Report submitted for {clo_view['target_reviewer_label']} review.",
            "clo_report_workflow": clo_view,
        })
    except clo_report_workflow.CLOReportWorkflowError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/courses/<course_id>/clo-report/review", methods=["POST"])
def api_review_course_clo_report(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    data = request.get_json(silent=True) or {}
    decision = (data.get("decision") or "approve").strip().lower()
    remarks = (data.get("remarks") or "").strip()
    sig_data = data.get("signature_data") or user.get("signature_data") or ""
    try:
        clo_report_workflow.review_clo_report(doc, user, decision=decision, remarks=remarks, signature_data=sig_data)
        courses_store.save_course_doc(doc)
        clo_view = clo_report_workflow.public_clo_report_workflow_view(doc, user)

        authors = user_notifications.resolve_course_author_usernames(doc)
        bp = doc.get("blueprint") or {}
        meta = bp.get("metadata") or {}
        ccode = str(doc.get("course_code") or meta.get("course_code") or "Course")
        actor_uname = user.get("username") or ""
        actor_name = user.get("full_name") or actor_uname or "Reviewer"
        archived_cycle = None
        if decision == "return":
            user_notifications.notify_users(
                authors,
                event_type="clo_report_returned",
                title=f"CLO Report Returned: {ccode}",
                message=f"{actor_name} returned the CLO Assessment Report for {ccode}. Remarks: {remarks}",
                target_ribbon="clo_report",
                target_tab="tab-clo-report",
                actor_username=actor_uname,
                actor_name=actor_name,
                doc=doc,
                exclude_actor=True,
            )
            msg = f"CLO Report returned for revision. ({clo_view['status_label']})"
        else:
            user_notifications.notify_users(
                authors,
                event_type="clo_report_approved",
                title=f"CLO Report Approved: {ccode}",
                message=f"{actor_name} approved the CLO Assessment Report for {ccode}.",
                target_ribbon="clo_report",
                target_tab="tab-clo-report",
                actor_username=actor_uname,
                actor_name=actor_name,
                doc=doc,
                exclude_actor=True,
            )
            archived_cycle = cqi_archive.maybe_archive_completed_cycle(doc)
            if archived_cycle:
                _notify_cqi_cycle_archived(archived_cycle, doc=doc, actor=user)
            msg = f"CLO Report approved and locked. ({clo_view['status_label']})"
        return jsonify({
            "success": True,
            "message": msg,
            "clo_report_workflow": clo_view,
            "archived_cqi_cycle": archived_cycle,
        })
    except clo_report_workflow.CLOReportWorkflowError as e:
        err_str = str(e)
        status_code = 403 if "only the authorized" in err_str.lower() else 400
        return jsonify({"error": err_str}), status_code


@app.route("/api/workflow/clo-reports", methods=["GET"])
def api_get_workflow_clo_reports():
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401

    all_courses = courses_store.list_all_workflow_courses()
    pending_action_for_me: List[Dict[str, Any]] = []
    my_submitted_clo_reports: List[Dict[str, Any]] = []
    institutional_clo_reports: List[Dict[str, Any]] = []

    w_roles = {str(r).strip().lower() for r in (user.get("workflow_roles") or []) if str(r).strip()}
    if user.get("role"):
        w_roles.add(str(user.get("role")).strip().lower())
    is_admin = (user.get("role") == "admin")
    is_staff = (user.get("role") == "staff" or "staff" in w_roles)
    can_view_institutional = is_authorized_oversight_user(user)
    user_lower = (user.get("username") or "").strip().lower()

    for c in all_courses:
        doc_raw = c.pop("doc_raw", None)
        if not isinstance(doc_raw, dict):
            continue
        clo_view = clo_report_workflow.public_clo_report_workflow_view(doc_raw, user)
        c["clo_report_workflow"] = clo_view
        c["clo_report_status"] = clo_view.get("status", "draft")
        c["user_can_review_clo"] = bool(clo_view.get("can_review"))

        owner_lower = (c.get("owner") or "").strip().lower()
        is_owner = (owner_lower == user_lower)
        authors = c.get("authors") or courses_store.get_doc_authors(doc_raw)
        author_unames = {(a.get("username") or "").strip().lower() for a in authors if isinstance(a, dict)}
        is_author = is_owner or (user_lower in author_unames)
        c["is_owner"] = is_owner

        if clo_view.get("can_review") and clo_view.get("status") in {"for_program_head", "for_associate_dean"}:
            pending_action_for_me.append(c)

        if is_author:
            my_submitted_clo_reports.append(c)

        if can_view_institutional:
            if "program_head" in w_roles and not (
                is_admin or is_staff or "dean" in w_roles or "associate_dean" in w_roles or "qa_head" in w_roles
            ):
                p_codes = {str(p).strip().upper() for p in (user.get("program_codes") or []) if str(p).strip()}
                c_prog = str(c.get("program_code") or (doc_raw.get("program_code") or "")).strip().upper()
                if not p_codes or "*" in p_codes or c_prog in p_codes:
                    institutional_clo_reports.append(c)
            else:
                institutional_clo_reports.append(c)

    return jsonify({
        "pending_action_for_me": pending_action_for_me,
        "my_submitted_clo_reports": my_submitted_clo_reports,
        "institutional_clo_reports": institutional_clo_reports,
        "pending_count": len(pending_action_for_me),
    })


# =========================================================================
# STAFF OVERSIGHT ANALYTICS & AUTO-GENERATED AUDIT REPORTS
# =========================================================================

@app.route("/api/workflow/analytics", methods=["GET"])
def api_get_workflow_analytics():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    if not is_authorized_oversight_user(user):
        return jsonify({"error": "Forbidden: Institutional analytics is restricted to Dean, Associate Dean, Program Heads, QA Head, Staff, and Admin."}), 403
    all_courses = courses_store.list_all_workflow_courses()
    analytics = class_record_workflow.compute_institutional_analytics(all_courses)
    return jsonify(analytics)


@app.route("/api/workflow/oversight-report", methods=["GET"])
def api_download_oversight_report():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    if not is_authorized_oversight_user(user):
        return jsonify({"error": "Forbidden: Institutional oversight report is restricted to Dean, Associate Dean, Program Heads, QA Head, Staff, and Admin."}), 403
    all_courses = courses_store.list_all_workflow_courses()
    analytics = class_record_workflow.compute_institutional_analytics(all_courses)
    generated_by = user.get("full_name") or user.get("username") or "Academic Oversight Staff"
    pdf_bytes = oversight_report_generator.generate_oversight_report_pdf(analytics, all_courses, generated_by=generated_by)
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={
            "Content-Disposition": "inline; filename=\"USeP_Institutional_Oversight_Report.pdf\"",
            "Cache-Control": "no-cache, no-store, must-revalidate",
        }
    )


# =========================================================================
# SEMESTRAL REPORT PER PROGRAM (READ-ONLY CONSOLIDATION, NARRATIVE OVERLAY & EXPORTS)
# =========================================================================

_SEMESTRAL_ALLOWED_CHART_KEYS = frozenset({"pgo_attainment", "course_clo_stacked", "data_coverage"})
_SEMESTRAL_MAX_CHART_BYTES = 2 * 1024 * 1024  # 2 MB decoded per PNG
_SEMESTRAL_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_SEMESTRAL_EDIT_OVERSIGHT_ROLES = frozenset({"qa_head", "associate_dean", "dean", "admin"})


def _parse_bool_flag(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    return str(val or "").strip().lower() in ("1", "true", "yes", "on")


def _verify_semestral_report_csrf():
    if app.config.get("WTF_CSRF_ENABLED", True) and not auth._is_csrf_valid():
        return _apply_no_store_headers(make_response(jsonify({
            "error": "Invalid or missing security token. Please reload the page and try again."
        }), 403))
    return None


def _check_semestral_narrative_edit_access(user: Dict[str, Any], program_code: str) -> Tuple[bool, str]:
    checker = getattr(semestral_program_report, "can_user_edit_semestral_narrative", None)
    if callable(checker):
        try:
            res = checker(user, program_code)
            if isinstance(res, tuple) and len(res) >= 2:
                return bool(res[0]), str(res[1] or "")
            return bool(res), "" if res else "Forbidden: You do not have permission to edit this narrative."
        except Exception as exc:
            app.logger.warning("can_user_edit_semestral_narrative failed, using fallback: %s", exc)

    if not isinstance(user, dict) or not user.get("username"):
        return False, "Authentication required."
    base_role = str(user.get("role") or "").strip().lower()
    if base_role == "student":
        return False, "Forbidden: Students cannot edit Semestral Program Report narratives."
    wf_roles = [str(r).strip().lower() for r in (user.get("workflow_roles") or []) if str(r).strip()]
    extra_roles = [str(r).strip().lower() for r in (user.get("roles") or []) if str(r).strip()]
    merged_roles = {base_role} | set(wf_roles) | set(extra_roles)
    if merged_roles.intersection(_SEMESTRAL_EDIT_OVERSIGHT_ROLES):
        return True, ""

    req_prog = str(program_code or "").strip().upper()
    if not req_prog or req_prog == "ALL":
        return False, "Forbidden: Program Heads may only edit narratives for their assigned program (not ALL)."
    if "program_head" in merged_roles:
        raw_progs = user.get("program_codes") or []
        if not raw_progs:
            fallback_p = user.get("assigned_programs") or user.get("program_code") or user.get("program")
            if isinstance(fallback_p, list):
                raw_progs = fallback_p
            elif fallback_p:
                raw_progs = [fallback_p]
        norm_allowed = set()
        for p in raw_progs:
            sp = str(p or "").strip().upper()
            if not sp or sp == "*" or sp == "ALL":
                continue
            try:
                import cdio_iga_engine
                cp = cdio_iga_engine.normalize_program_bs(sp)
                if cp and cp != "ALL":
                    norm_allowed.add(cp.upper())
            except Exception:
                pass
            norm_allowed.add(sp)
        norm_req = req_prog
        try:
            import cdio_iga_engine
            cp_req = cdio_iga_engine.normalize_program_bs(req_prog)
            if cp_req:
                norm_req = cp_req.upper()
        except Exception:
            pass
        if norm_req in norm_allowed or req_prog in norm_allowed:
            return True, ""
        return False, f"Forbidden: Program Head is not assigned to program '{program_code}'."

    return False, "Forbidden: Narrative editing is restricted to Program Heads (assigned program), QA Head, Associate Dean, Dean, and Admin."


def _validate_semestral_chart_images(raw_chart_images: Any) -> Tuple[Optional[Dict[str, str]], Optional[str]]:
    if raw_chart_images is None:
        return None, None
    if not isinstance(raw_chart_images, dict):
        return None, "Invalid 'chart_images': expected a JSON object mapping chart keys to PNG data URLs."
    if len(raw_chart_images) > 3:
        return None, "Invalid 'chart_images': at most 3 chart images are allowed."
    import base64
    validated: Dict[str, str] = {}
    for k, v in raw_chart_images.items():
        key = str(k or "").strip()
        if key not in _SEMESTRAL_ALLOWED_CHART_KEYS:
            return None, f"Invalid chart key '{key}'. Allowed keys: {', '.join(sorted(_SEMESTRAL_ALLOWED_CHART_KEYS))}."
        if v is None or v == "":
            continue
        if not isinstance(v, str):
            return None, f"Invalid image value for '{key}': expected a PNG data URL string."
        if not v.startswith("data:image/png;base64,"):
            return None, f"Invalid image format for '{key}': only PNG data URLs (data:image/png;base64,...) are allowed."
        b64_part = v[len("data:image/png;base64,"):].strip()
        if not b64_part:
            return None, f"Empty PNG data URL for '{key}'."
        # Quick upper-bound check before decoding (~4/3 expansion + padding tolerance)
        if len(b64_part) > ((_SEMESTRAL_MAX_CHART_BYTES * 4) // 3) + 128:
            return None, f"Chart image '{key}' exceeds the 2 MB decoded size limit."
        try:
            decoded = base64.b64decode(b64_part, validate=True)
        except Exception:
            return None, f"Invalid base64 payload for chart image '{key}'."
        if len(decoded) > _SEMESTRAL_MAX_CHART_BYTES:
            return None, f"Chart image '{key}' exceeds the 2 MB decoded size limit."
        if not decoded.startswith(_SEMESTRAL_PNG_MAGIC):
            return None, f"Chart image '{key}' is not a valid PNG file."
        validated[key] = v
    return (validated if validated else None), None


def _current_pst_str() -> str:
    try:
        return time_utils.format_pst(time_utils.now_manila())
    except Exception:
        return time_utils.now_str()


def _merge_str_list_unique(base: Any, extra: Any) -> List[str]:
    out: List[str] = []
    seen: Set[str] = set()
    for src in (base, extra):
        if not isinstance(src, (list, tuple, set)):
            continue
        for item in src:
            s = str(item or "").strip()
            if s and s not in seen:
                seen.add(s)
                out.append(s)
    return out


def _extract_bundle_from_report(report: Dict[str, Any]) -> Dict[str, Any]:
    n_meta = report.get("narrative_meta") if isinstance(report.get("narrative_meta"), dict) else {}
    return {
        "descriptive_report": copy.deepcopy(report.get("descriptive_report") or {"per_program": [], "per_course": []}),
        "action_plan": copy.deepcopy(report.get("action_plan") or {"program_items": [], "course_items": [], "all_items": [], "counts_by_priority": {}, "counts_by_status": {}}),
        "pgo_pi_evaluation": copy.deepcopy(report.get("pgo_pi_evaluation") or {}),
        "data_completeness_register": copy.deepcopy(report.get("data_completeness_register") or {}),
        "synthesis_mode": str(n_meta.get("synthesis_mode") or "Deterministic Analytical Summary"),
        "synthesis_note": str(n_meta.get("synthesis_note") or ""),
    }


def _extract_merged_overlay_from_regen(
    regen_result: Any,
    existing_overlay: Dict[str, Any],
    fresh_bundle: Dict[str, Any],
    mode: str,
) -> Dict[str, Any]:
    fresh_mode = str(fresh_bundle.get("synthesis_mode") or "Deterministic Analytical Summary")
    if mode == "replace_all":
        return {
            "per_program_overrides": {},
            "per_course_overrides": {},
            "action_plan_overrides": {},
            "manual_edited_sections": [],
            "manual_edited_action_ids": [],
            "revision_status": "draft",
            "synthesis_mode": fresh_mode,
        }
    if isinstance(regen_result, dict):
        # Support either returning the overlay dict directly or a wrapper containing overlay/updated_overlay/overlay_meta
        candidate = None
        for k in ("overlay", "updated_overlay", "merged_overlay"):
            if isinstance(regen_result.get(k), dict):
                candidate = regen_result[k]
                break
        if candidate is None and any(k in regen_result for k in ("per_program_overrides", "per_course_overrides", "action_plan_overrides")):
            candidate = regen_result
        if candidate is not None:
            return {
                "per_program_overrides": copy.deepcopy(candidate.get("per_program_overrides") if isinstance(candidate.get("per_program_overrides"), dict) else (existing_overlay.get("per_program_overrides") or {})),
                "per_course_overrides": copy.deepcopy(candidate.get("per_course_overrides") if isinstance(candidate.get("per_course_overrides"), dict) else (existing_overlay.get("per_course_overrides") or {})),
                "action_plan_overrides": copy.deepcopy(candidate.get("action_plan_overrides") if isinstance(candidate.get("action_plan_overrides"), dict) else (existing_overlay.get("action_plan_overrides") or {})),
                "manual_edited_sections": _merge_str_list_unique(candidate.get("manual_edited_sections"), []),
                "manual_edited_action_ids": _merge_str_list_unique(candidate.get("manual_edited_action_ids"), []),
                "revision_status": str(candidate.get("revision_status") or existing_overlay.get("revision_status") or "draft"),
                "synthesis_mode": str(candidate.get("synthesis_mode") or fresh_mode),
            }
    return {
        "per_program_overrides": copy.deepcopy(existing_overlay.get("per_program_overrides") or {}),
        "per_course_overrides": copy.deepcopy(existing_overlay.get("per_course_overrides") or {}),
        "action_plan_overrides": copy.deepcopy(existing_overlay.get("action_plan_overrides") or {}),
        "manual_edited_sections": _merge_str_list_unique(existing_overlay.get("manual_edited_sections"), []),
        "manual_edited_action_ids": _merge_str_list_unique(existing_overlay.get("manual_edited_action_ids"), []),
        "revision_status": str(existing_overlay.get("revision_status") or "draft"),
        "synthesis_mode": fresh_mode,
    }


@app.route("/api/reports/semestral-program/options", methods=["GET"])
def api_semestral_program_report_options():
    user = current_user()
    if not user:
        return _apply_no_store_headers(make_response(jsonify({"error": "Authentication required."}), 401))
    if str(user.get("role") or "").strip().lower() == "student":
        return _apply_no_store_headers(make_response(jsonify({"error": "Forbidden: Students cannot access Semestral Program Reports."}), 403))
    try:
        opts = semestral_program_report.get_semestral_report_options(user, force_refresh=True)
        return _apply_no_store_headers(make_response(jsonify(opts), 200))
    except PermissionError as pe:
        return _apply_no_store_headers(make_response(jsonify({"error": str(pe)}), 403))
    except Exception as exc:
        app.logger.exception("Failed to load semestral program report options: %s", exc)
        return _apply_no_store_headers(make_response(jsonify({"error": f"Failed to load report options: {exc}"}), 500))


@app.route("/api/reports/semestral-program", methods=["GET"])
def api_get_semestral_program_report():
    user = current_user()
    if not user:
        return _apply_no_store_headers(make_response(jsonify({"error": "Authentication required."}), 401))
    if str(user.get("role") or "").strip().lower() == "student":
        return _apply_no_store_headers(make_response(jsonify({"error": "Forbidden: Students cannot access Semestral Program Reports."}), 403))
    program_code = (request.args.get("program") or request.args.get("program_code") or "").strip()
    academic_year = (request.args.get("academic_year") or request.args.get("ay") or "").strip()
    semester = (request.args.get("semester") or "").strip()
    include_ai = _parse_bool_flag(request.args.get("include_ai"))
    try:
        report = semestral_program_report.build_semestral_program_report(
            program_code=program_code,
            academic_year=academic_year,
            semester=semester,
            user=user,
            force_refresh=True,
            include_ai=include_ai,
        )
        return _apply_no_store_headers(make_response(jsonify(report), 200))
    except PermissionError as pe:
        return _apply_no_store_headers(make_response(jsonify({"error": str(pe)}), 403))
    except Exception as exc:
        app.logger.exception("Failed to build semestral program report: %s", exc)
        return _apply_no_store_headers(make_response(jsonify({"error": f"Failed to build semestral program report: {exc}"}), 500))


@app.route("/api/reports/semestral-program/export", methods=["GET", "POST"])
def api_export_semestral_program_report():
    user = current_user()
    if not user:
        return _apply_no_store_headers(make_response(jsonify({"error": "Authentication required."}), 401))
    if str(user.get("role") or "").strip().lower() == "student":
        return _apply_no_store_headers(make_response(jsonify({"error": "Forbidden: Students cannot export Semestral Program Reports."}), 403))

    validated_charts: Optional[Dict[str, str]] = None
    if request.method == "POST":
        csrf_err = _verify_semestral_report_csrf()
        if csrf_err is not None:
            return csrf_err
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return _apply_no_store_headers(make_response(jsonify({"error": "Invalid JSON body."}), 400))
        fmt = str(payload.get("format") or "pdf").strip().lower()
        program_code = str(payload.get("program_code") or payload.get("program") or "").strip()
        academic_year = str(payload.get("academic_year") or payload.get("ay") or "").strip()
        semester = str(payload.get("semester") or "").strip()
        export_scope = str(payload.get("export_scope") or "full").strip().lower()
        force_refresh = _parse_bool_flag(payload.get("force_refresh", True))
        include_ai = _parse_bool_flag(payload.get("include_ai", False))
        validated_charts, chart_err = _validate_semestral_chart_images(payload.get("chart_images"))
        if chart_err:
            return _apply_no_store_headers(make_response(jsonify({"error": chart_err}), 400))
    else:
        fmt = (request.args.get("format") or "pdf").strip().lower()
        program_code = (request.args.get("program") or request.args.get("program_code") or "").strip()
        academic_year = (request.args.get("academic_year") or request.args.get("ay") or "").strip()
        semester = (request.args.get("semester") or "").strip()
        export_scope = (request.args.get("export_scope") or "full").strip().lower()
        raw_fr = request.args.get("force_refresh")
        force_refresh = True if raw_fr is None else _parse_bool_flag(raw_fr)
        include_ai = _parse_bool_flag(request.args.get("include_ai"))

    if fmt not in ("pdf", "docx", "xlsx"):
        return _apply_no_store_headers(make_response(jsonify({"error": f"Unsupported export format '{fmt}'. Expected pdf, docx, or xlsx."}), 400))
    if export_scope not in ("full", "action_plan"):
        return _apply_no_store_headers(make_response(jsonify({"error": f"Unsupported export_scope '{export_scope}'. Expected full or action_plan."}), 400))

    try:
        report = semestral_program_report.build_semestral_program_report(
            program_code=program_code,
            academic_year=academic_year,
            semester=semester,
            user=user,
            force_refresh=force_refresh,
            include_ai=include_ai,
        )
        safe_prog = re.sub(r"[^A-Za-z0-9_-]+", "_", str(report.get("program_code") or "ALL"))
        safe_ay = re.sub(r"[^A-Za-z0-9_-]+", "_", str(report.get("academic_year") or "AY"))
        safe_sem = re.sub(r"[^A-Za-z0-9_-]+", "_", str(report.get("semester") or "Term"))
        scope_suffix = "_action_plan" if export_scope == "action_plan" else ""
        if fmt == "pdf":
            blob = semestral_program_report.export_semestral_report_pdf(report, chart_images=validated_charts)
            mime = "application/pdf"
            ext = "pdf"
        elif fmt == "docx":
            blob = semestral_program_report.export_semestral_report_docx(report, chart_images=validated_charts)
            mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            ext = "docx"
        else:
            blob = semestral_program_report.export_semestral_report_xlsx(report, export_scope=export_scope)
            mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ext = "xlsx"
        filename = f"USeP_Semestral_Report_{safe_prog}_{safe_sem}_AY{safe_ay}{scope_suffix}.{ext}"
        return _apply_no_store_headers(send_file(
            io.BytesIO(blob),
            as_attachment=True,
            download_name=filename,
            mimetype=mime,
        ))
    except PermissionError as pe:
        return _apply_no_store_headers(make_response(jsonify({"error": str(pe)}), 403))
    except Exception as exc:
        app.logger.exception("Failed to export semestral program report (%s): %s", fmt, exc)
        return _apply_no_store_headers(make_response(jsonify({"error": f"Failed to export semestral program report: {exc}"}), 500))


@app.route("/api/reports/semestral-program/narrative", methods=["PUT"])
def api_save_semestral_program_narrative():
    user = current_user()
    if not user:
        return _apply_no_store_headers(make_response(jsonify({"error": "Authentication required."}), 401))
    csrf_err = _verify_semestral_report_csrf()
    if csrf_err is not None:
        return csrf_err
    if str(user.get("role") or "").strip().lower() == "student":
        return _apply_no_store_headers(make_response(jsonify({"error": "Forbidden: Students cannot edit Semestral Program Reports."}), 403))

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _apply_no_store_headers(make_response(jsonify({"error": "Invalid JSON body."}), 400))

    program_code = str(payload.get("program_code") or payload.get("program") or "").strip()
    academic_year = str(payload.get("academic_year") or payload.get("ay") or "").strip()
    semester = str(payload.get("semester") or "").strip()
    if not program_code or not academic_year or not semester:
        return _apply_no_store_headers(make_response(jsonify({
            "error": "program_code, academic_year, and semester are required."
        }), 400))

    allowed, reason = _check_semestral_narrative_edit_access(user, program_code)
    if not allowed:
        return _apply_no_store_headers(make_response(jsonify({"error": reason or "Forbidden."}), 403))

    if "revision_status" in payload and payload.get("revision_status") is not None:
        req_rev_status = str(payload.get("revision_status") or "").strip().lower()
        if req_rev_status not in ("draft", "finalized"):
            return _apply_no_store_headers(make_response(jsonify({
                "error": "Invalid revision_status. Expected 'draft' or 'finalized'."
            }), 400))
    else:
        req_rev_status = None

    for dict_field in ("per_program_overrides", "per_course_overrides", "action_plan_overrides"):
        if dict_field in payload and payload.get(dict_field) is not None and not isinstance(payload.get(dict_field), dict):
            return _apply_no_store_headers(make_response(jsonify({
                "error": f"Invalid '{dict_field}': expected a JSON object."
            }), 400))
    for list_field in ("manual_edited_sections", "manual_edited_action_ids"):
        if list_field in payload and payload.get(list_field) is not None and not isinstance(payload.get(list_field), list):
            return _apply_no_store_headers(make_response(jsonify({
                "error": f"Invalid '{list_field}': expected a JSON array."
            }), 400))

    try:
        import db_persistence
        existing = db_persistence.get_semestral_report_narrative_db(program_code, academic_year, semester) or {}
        if not isinstance(existing, dict):
            existing = {}

        merged_per_program = copy.deepcopy(existing.get("per_program_overrides") if isinstance(existing.get("per_program_overrides"), dict) else {})
        touched_sections: List[str] = []
        if isinstance(payload.get("per_program_overrides"), dict):
            for sec_id, text in payload["per_program_overrides"].items():
                sk = str(sec_id or "").strip()
                if not sk:
                    continue
                if text is None:
                    merged_per_program.pop(sk, None)
                else:
                    merged_per_program[sk] = str(text)
                    touched_sections.append(sk)

        merged_per_course = copy.deepcopy(existing.get("per_course_overrides") if isinstance(existing.get("per_course_overrides"), dict) else {})
        if isinstance(payload.get("per_course_overrides"), dict):
            for cid, submap in payload["per_course_overrides"].items():
                ck = str(cid or "").strip()
                if not ck:
                    continue
                if submap is None:
                    merged_per_course.pop(ck, None)
                    continue
                if not isinstance(submap, dict):
                    return _apply_no_store_headers(make_response(jsonify({
                        "error": f"Invalid per_course_overrides['{ck}']: expected an object mapping subsection_id to text."
                    }), 400))
                cur_sub = copy.deepcopy(merged_per_course.get(ck) if isinstance(merged_per_course.get(ck), dict) else {})
                for sub_id, text in submap.items():
                    sbk = str(sub_id or "").strip()
                    if not sbk:
                        continue
                    if text is None:
                        cur_sub.pop(sbk, None)
                    else:
                        cur_sub[sbk] = str(text)
                        touched_sections.append(f"{ck}:{sbk}")
                merged_per_course[ck] = cur_sub

        merged_actions = copy.deepcopy(existing.get("action_plan_overrides") if isinstance(existing.get("action_plan_overrides"), dict) else {})
        touched_action_ids: List[str] = []
        if isinstance(payload.get("action_plan_overrides"), dict):
            for item_id, item_val in payload["action_plan_overrides"].items():
                ik = str(item_id or "").strip()
                if not ik:
                    continue
                if item_val is None:
                    merged_actions.pop(ik, None)
                elif isinstance(item_val, dict):
                    entry = copy.deepcopy(item_val)
                    entry.setdefault("item_id", ik)
                    entry["is_edited"] = True
                    entry["edited_by"] = user.get("full_name") or user.get("username") or ""
                    entry["updated_at_pst"] = _current_pst_str()
                    merged_actions[ik] = entry
                    touched_action_ids.append(ik)
                else:
                    return _apply_no_store_headers(make_response(jsonify({
                        "error": f"Invalid action_plan_overrides['{ik}']: expected an action item object."
                    }), 400))

        merged_edited_sections = _merge_str_list_unique(
            _merge_str_list_unique(existing.get("manual_edited_sections"), payload.get("manual_edited_sections")),
            touched_sections,
        )
        merged_edited_action_ids = _merge_str_list_unique(
            _merge_str_list_unique(existing.get("manual_edited_action_ids"), payload.get("manual_edited_action_ids")),
            touched_action_ids,
        )

        pst_now = _current_pst_str()
        editor_username = str(user.get("username") or "").strip()
        editor_name = str(user.get("full_name") or editor_username).strip()
        editor_role = str(user.get("role") or "").strip()
        final_rev_status = req_rev_status or str(existing.get("revision_status") or "draft")
        if final_rev_status == "finalized":
            finalized_at_pst = pst_now if (req_rev_status == "finalized" or not existing.get("finalized_at_pst")) else str(existing.get("finalized_at_pst"))
            finalized_by = editor_name if (req_rev_status == "finalized" or not existing.get("finalized_by")) else str(existing.get("finalized_by"))
        else:
            finalized_at_pst = ""
            finalized_by = ""

        key_fn = getattr(db_persistence, "make_semestral_narrative_key", None)
        narrative_key = key_fn(program_code, academic_year, semester) if callable(key_fn) else f"{program_code.upper()}__{academic_year}__{semester}"

        record = {
            "narrative_key": narrative_key,
            "program_code": program_code,
            "academic_year": academic_year,
            "semester": semester,
            "revision_status": final_rev_status,
            "synthesis_mode": str(existing.get("synthesis_mode") or payload.get("synthesis_mode") or "Deterministic Analytical Summary"),
            "per_program_overrides": merged_per_program,
            "per_course_overrides": merged_per_course,
            "action_plan_overrides": merged_actions,
            "manual_edited_sections": merged_edited_sections,
            "manual_edited_action_ids": merged_edited_action_ids,
            "edited_by_username": editor_username,
            "edited_by_name": editor_name,
            "edited_by_role": editor_role,
            "created_at_pst": str(existing.get("created_at_pst") or pst_now),
            "updated_at_pst": pst_now,
            "finalized_at_pst": finalized_at_pst,
            "finalized_by": finalized_by,
        }
        db_persistence.save_semestral_report_narrative_db(record)
        refreshed = semestral_program_report.build_semestral_program_report(
            program_code=program_code,
            academic_year=academic_year,
            semester=semester,
            user=user,
            force_refresh=False,
            include_ai=False,
        )
        return _apply_no_store_headers(make_response(jsonify(refreshed), 200))
    except PermissionError as pe:
        return _apply_no_store_headers(make_response(jsonify({"error": str(pe)}), 403))
    except Exception as exc:
        app.logger.exception("Failed to save semestral program narrative overlay: %s", exc)
        return _apply_no_store_headers(make_response(jsonify({"error": f"Failed to save narrative edits: {exc}"}), 500))


@app.route("/api/reports/semestral-program/narrative/regenerate", methods=["POST"])
def api_regenerate_semestral_program_narrative():
    user = current_user()
    if not user:
        return _apply_no_store_headers(make_response(jsonify({"error": "Authentication required."}), 401))
    csrf_err = _verify_semestral_report_csrf()
    if csrf_err is not None:
        return csrf_err
    if str(user.get("role") or "").strip().lower() == "student":
        return _apply_no_store_headers(make_response(jsonify({"error": "Forbidden: Students cannot regenerate Semestral Program Reports."}), 403))

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _apply_no_store_headers(make_response(jsonify({"error": "Invalid JSON body."}), 400))

    program_code = str(payload.get("program_code") or payload.get("program") or "").strip()
    academic_year = str(payload.get("academic_year") or payload.get("ay") or "").strip()
    semester = str(payload.get("semester") or "").strip()
    if not program_code or not academic_year or not semester:
        return _apply_no_store_headers(make_response(jsonify({
            "error": "program_code, academic_year, and semester are required."
        }), 400))

    allowed, reason = _check_semestral_narrative_edit_access(user, program_code)
    if not allowed:
        return _apply_no_store_headers(make_response(jsonify({"error": reason or "Forbidden."}), 403))

    mode = str(payload.get("mode") or "preserve_edits").strip().lower()
    if mode not in ("preserve_edits", "replace_all"):
        return _apply_no_store_headers(make_response(jsonify({
            "error": "Invalid mode. Expected 'preserve_edits' or 'replace_all'."
        }), 400))
    include_ai = _parse_bool_flag(payload.get("include_ai", False))

    try:
        import db_persistence
        import semestral_narrative_engine

        fresh_report = semestral_program_report.build_semestral_program_report(
            program_code=program_code,
            academic_year=academic_year,
            semester=semester,
            user=user,
            force_refresh=True,
            include_ai=include_ai,
        )
        existing_overlay = db_persistence.get_semestral_report_narrative_db(program_code, academic_year, semester) or {}
        if not isinstance(existing_overlay, dict):
            existing_overlay = {}

        fresh_bundle = _extract_bundle_from_report(fresh_report)
        regen_result = semestral_narrative_engine.merge_regenerated_narrative(
            fresh_bundle,
            existing_overlay,
            mode=mode,
        )
        merged_overlay = _extract_merged_overlay_from_regen(regen_result, existing_overlay, fresh_bundle, mode)

        pst_now = _current_pst_str()
        editor_username = str(user.get("username") or "").strip()
        editor_name = str(user.get("full_name") or editor_username).strip()
        editor_role = str(user.get("role") or "").strip()
        key_fn = getattr(db_persistence, "make_semestral_narrative_key", None)
        narrative_key = key_fn(program_code, academic_year, semester) if callable(key_fn) else f"{program_code.upper()}__{academic_year}__{semester}"

        record = {
            "narrative_key": narrative_key,
            "program_code": program_code,
            "academic_year": academic_year,
            "semester": semester,
            "revision_status": "draft" if mode == "replace_all" else str(merged_overlay.get("revision_status") or "draft"),
            "synthesis_mode": str(merged_overlay.get("synthesis_mode") or fresh_bundle.get("synthesis_mode") or "Deterministic Analytical Summary"),
            "per_program_overrides": merged_overlay["per_program_overrides"],
            "per_course_overrides": merged_overlay["per_course_overrides"],
            "action_plan_overrides": merged_overlay["action_plan_overrides"],
            "manual_edited_sections": merged_overlay["manual_edited_sections"],
            "manual_edited_action_ids": merged_overlay["manual_edited_action_ids"],
            "edited_by_username": editor_username,
            "edited_by_name": editor_name,
            "edited_by_role": editor_role,
            "created_at_pst": str(existing_overlay.get("created_at_pst") or pst_now),
            "updated_at_pst": pst_now,
            "finalized_at_pst": "" if mode == "replace_all" else str(existing_overlay.get("finalized_at_pst") or ""),
            "finalized_by": "" if mode == "replace_all" else str(existing_overlay.get("finalized_by") or ""),
        }
        db_persistence.save_semestral_report_narrative_db(record)

        refreshed = semestral_program_report.build_semestral_program_report(
            program_code=program_code,
            academic_year=academic_year,
            semester=semester,
            user=user,
            force_refresh=False,
            include_ai=False,
        )
        # Preserve freshly generated AI synthesis content/note in response without re-calling Gemini
        if include_ai and fresh_bundle.get("synthesis_mode") == "AI-Enhanced Synthesis":
            if isinstance(refreshed.get("narrative_meta"), dict):
                refreshed["narrative_meta"]["synthesis_mode"] = fresh_bundle["synthesis_mode"]
                refreshed["narrative_meta"]["synthesis_note"] = fresh_bundle.get("synthesis_note") or refreshed["narrative_meta"].get("synthesis_note")
        return _apply_no_store_headers(make_response(jsonify(refreshed), 200))
    except PermissionError as pe:
        return _apply_no_store_headers(make_response(jsonify({"error": str(pe)}), 403))
    except Exception as exc:
        app.logger.exception("Failed to regenerate semestral program narrative: %s", exc)
        return _apply_no_store_headers(make_response(jsonify({"error": f"Failed to regenerate narrative: {exc}"}), 500))


# =========================================================================
# STUDENT MONITORING & UNOFFICIAL TRANSCRIPT OF RECORDS (TOR)
# =========================================================================

def _collect_student_monitoring_filters() -> Dict[str, str]:
    return {
        "search": (request.args.get("search") or "").strip(),
        "program": (request.args.get("program") or "").strip(),
        "year_level": (request.args.get("year_level") or "").strip(),
        "academic_year": (request.args.get("academic_year") or "").strip(),
        "semester": (request.args.get("semester") or "").strip(),
        "standing": (request.args.get("standing") or "").strip(),
        "delinquency": (request.args.get("delinquency") or "").strip(),
        "loa_status": (request.args.get("loa_status") or "").strip(),
        "batch": (request.args.get("batch") or request.args.get("cohort") or "").strip(),
        "batch_order": (request.args.get("batch_order") or "newest").strip(),
        "sort_by": (request.args.get("sort_by") or "id_asc").strip(),
    }


def _export_student_tor_response(tor: Dict[str, Any], fmt: str):
    safe_id = re.sub(r"[^A-Za-z0-9_-]+", "_", str(tor.get("student_id") or "student"))
    if fmt == "pdf":
        blob = student_monitoring_exporter.export_student_tor_pdf(tor)
        mime = "application/pdf"
        ext = "pdf"
    else:
        blob = student_monitoring_exporter.export_student_tor_docx(tor)
        mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ext = "docx"
    filename = f"USeP_Unofficial_TOR_{safe_id}.{ext}"
    return send_file(
        io.BytesIO(blob),
        as_attachment=True,
        download_name=filename,
        mimetype=mime,
    )


def _verify_student_monitoring_csrf():
    if app.config.get("WTF_CSRF_ENABLED", True) and not auth._is_csrf_valid():
        return _apply_no_store_headers(jsonify({
            "error": "Invalid or missing security token. Please reload the page and try again."
        })), 403
    return None


@app.route("/api/student-monitoring/directory", methods=["GET"])
def api_student_monitoring_directory():
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to access the Student Monitoring directory."})), 403
    try:
        payload = student_monitoring_engine.get_student_monitoring_directory(
            user,
            filters=_collect_student_monitoring_filters(),
        )
        return _apply_no_store_headers(jsonify(payload)), 200
    except PermissionError as pe:
        return _apply_no_store_headers(jsonify({"error": str(pe)})), 403
    except KeyError as ke:
        return _apply_no_store_headers(jsonify({"error": str(ke)})), 404
    except ValueError as ve:
        return _apply_no_store_headers(jsonify({"error": str(ve)})), 400
    except Exception as exc:
        app.logger.exception("Failed to load student monitoring directory: %s", exc)
        return _apply_no_store_headers(jsonify({"error": f"Failed to load student monitoring directory: {exc}"})), 500


def _handle_student_provisioning_exception(exc: Exception, action_label: str, sp_mod: Any):
    val_cls = getattr(sp_mod, "StudentValidationError", None)
    conflict_cls = getattr(sp_mod, "StudentConflictError", None)
    prov_cls = getattr(sp_mod, "StudentProvisioningError", None)
    if val_cls and isinstance(exc, val_cls):
        return _apply_no_store_headers(jsonify({
            "error": str(exc),
            "error_code": getattr(exc, "error_code", "validation_error"),
            "details": getattr(exc, "details", None) or {},
        })), 400
    if isinstance(exc, PermissionError):
        return _apply_no_store_headers(jsonify({"error": str(exc)})), 403
    if isinstance(exc, KeyError):
        return _apply_no_store_headers(jsonify({"error": str(exc)})), 404
    if conflict_cls and isinstance(exc, conflict_cls):
        return _apply_no_store_headers(jsonify({
            "error": str(exc),
            "error_code": getattr(exc, "error_code", "conflict"),
        })), 409
    if prov_cls and isinstance(exc, prov_cls):
        app.logger.error("Student provisioning failure during %s: %s", action_label, type(exc).__name__)
        return _apply_no_store_headers(jsonify({
            "error": f"Failed to {action_label}. Please try again or contact the system administrator.",
            "error_code": "provisioning_error",
        })), 500
    app.logger.error("Unexpected error during %s: %s", action_label, type(exc).__name__)
    return _apply_no_store_headers(jsonify({
        "error": f"Failed to {action_label}.",
    })), 500


@app.route("/api/student-monitoring/students", methods=["POST"])
def api_student_monitoring_create_student():
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to add students."})), 403
    csrf_err = _verify_student_monitoring_csrf()
    if csrf_err:
        return csrf_err
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _apply_no_store_headers(jsonify({
            "error": "Invalid JSON object payload.",
            "error_code": "invalid_payload",
            "details": {},
        })), 400
    import student_provisioning
    try:
        result = student_provisioning.create_monitoring_student(user, data)
        return _apply_no_store_headers(jsonify(result)), 201
    except Exception as exc:
        return _handle_student_provisioning_exception(exc, "create student record", student_provisioning)


@app.route("/api/student-monitoring/students/<path:student_id>", methods=["PUT"])
def api_student_monitoring_update_student(student_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to update student records."})), 403
    csrf_err = _verify_student_monitoring_csrf()
    if csrf_err:
        return csrf_err
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _apply_no_store_headers(jsonify({
            "error": "Invalid JSON object payload.",
            "error_code": "invalid_payload",
            "details": {},
        })), 400
    import student_provisioning
    try:
        result = student_provisioning.update_monitoring_student(user, student_id, data)
        return _apply_no_store_headers(jsonify(result)), 200
    except Exception as exc:
        return _handle_student_provisioning_exception(exc, "update student record", student_provisioning)


@app.route("/api/student-monitoring/students/<path:student_id>/portal-access", methods=["POST"])
def api_student_monitoring_set_portal_access(student_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to manage student portal access."})), 403
    csrf_err = _verify_student_monitoring_csrf()
    if csrf_err:
        return csrf_err
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("enabled"), bool):
        return _apply_no_store_headers(jsonify({
            "error": "Field 'enabled' is required and must be an explicit boolean (true or false).",
            "error_code": "invalid_enabled_flag",
            "details": {},
        })), 400
    import student_provisioning
    try:
        result = student_provisioning.set_student_portal_access(user, student_id, data["enabled"])
        return _apply_no_store_headers(jsonify(result)), 200
    except Exception as exc:
        return _handle_student_provisioning_exception(exc, "update student portal access", student_provisioning)


@app.route("/api/student-monitoring/students/<path:student_id>/reset-portal-access", methods=["POST"])
def api_student_monitoring_reset_portal_access(student_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to reset student portal access."})), 403
    csrf_err = _verify_student_monitoring_csrf()
    if csrf_err:
        return csrf_err
    import student_provisioning
    try:
        result = student_provisioning.reset_student_portal_access(user, student_id)
        return _apply_no_store_headers(jsonify(result)), 200
    except Exception as exc:
        return _handle_student_provisioning_exception(exc, "reset student portal access", student_provisioning)


@app.route("/api/student-monitoring/students/<student_id>/tor", methods=["GET"])
def api_student_monitoring_tor(student_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to access student TOR records."})), 403
    try:
        tor = student_monitoring_engine.get_student_tor_record(user, student_id)
        return _apply_no_store_headers(jsonify(tor)), 200
    except PermissionError as pe:
        return _apply_no_store_headers(jsonify({"error": str(pe)})), 403
    except KeyError as ke:
        return _apply_no_store_headers(jsonify({"error": str(ke)})), 404
    except ValueError as ve:
        return _apply_no_store_headers(jsonify({"error": str(ve)})), 400
    except Exception as exc:
        app.logger.exception("Failed to load unofficial TOR for %s: %s", student_id, exc)
        return _apply_no_store_headers(jsonify({"error": f"Failed to load student TOR record: {exc}"})), 500


@app.route("/api/student-monitoring/students/<student_id>/export", methods=["GET"])
def api_student_monitoring_export_tor(student_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to export student TOR records."})), 403
    fmt = (request.args.get("format") or "pdf").strip().lower()
    if fmt not in ("pdf", "docx"):
        return _apply_no_store_headers(jsonify({"error": f"Unsupported export format '{fmt}'. Expected pdf or docx."})), 400
    try:
        tor = student_monitoring_engine.get_student_tor_record(user, student_id)
        return _apply_no_store_headers(make_response(_export_student_tor_response(tor, fmt)))
    except PermissionError as pe:
        return _apply_no_store_headers(jsonify({"error": str(pe)})), 403
    except KeyError as ke:
        return _apply_no_store_headers(jsonify({"error": str(ke)})), 404
    except ValueError as ve:
        return _apply_no_store_headers(jsonify({"error": str(ve)})), 400
    except Exception as exc:
        app.logger.exception("Failed to export unofficial TOR for %s (%s): %s", student_id, fmt, exc)
        return _apply_no_store_headers(jsonify({"error": f"Failed to export student TOR: {exc}"})), 500


@app.route("/api/student-monitoring/export-summary", methods=["GET"])
def api_student_monitoring_export_summary():
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to export program monitoring summaries."})), 403
    fmt = (request.args.get("format") or "xlsx").strip().lower()
    if fmt not in ("xlsx", "pdf"):
        return _apply_no_store_headers(jsonify({"error": f"Unsupported export format '{fmt}'. Expected xlsx or pdf."})), 400
    try:
        payload = student_monitoring_engine.get_student_monitoring_directory(
            user,
            filters=_collect_student_monitoring_filters(),
        )
        if not payload.get("can_export_summary"):
            return _apply_no_store_headers(jsonify({"error": "Forbidden: Summary workbook export is restricted to Program Heads, QA, Dean, and Administrators."})), 403
        safe_scope = re.sub(r"[^A-Za-z0-9_-]+", "_", str(request.args.get("program") or payload.get("scope") or "ALL"))
        if fmt == "pdf":
            blob = student_monitoring_exporter.export_program_monitoring_summary_pdf(payload)
            mimetype = "application/pdf"
            filename = f"USeP_Student_Monitoring_Summary_{safe_scope}.pdf"
        else:
            blob = student_monitoring_exporter.export_program_monitoring_summary_xlsx(payload)
            mimetype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            filename = f"USeP_Student_Monitoring_Summary_{safe_scope}.xlsx"
        return _apply_no_store_headers(make_response(send_file(
            io.BytesIO(blob),
            as_attachment=True,
            download_name=filename,
            mimetype=mimetype,
        )))
    except PermissionError as pe:
        return _apply_no_store_headers(jsonify({"error": str(pe)})), 403
    except KeyError as ke:
        return _apply_no_store_headers(jsonify({"error": str(ke)})), 404
    except ValueError as ve:
        return _apply_no_store_headers(jsonify({"error": str(ve)})), 400
    except Exception as exc:
        app.logger.exception("Failed to export student monitoring summary: %s", exc)
        return _apply_no_store_headers(jsonify({"error": f"Failed to export monitoring summary: {exc}"})), 500


@app.route("/api/student-monitoring/policy", methods=["GET"])
def api_student_monitoring_get_policy():
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to access delinquency policy configuration."})), 403
    try:
        return _apply_no_store_headers(jsonify({
            "policy": student_monitoring_engine.get_delinquency_policy(),
            "can_edit_policy": bool(student_monitoring_engine.can_edit_delinquency_policy(user)),
        })), 200
    except PermissionError as pe:
        return _apply_no_store_headers(jsonify({"error": str(pe)})), 403
    except KeyError as ke:
        return _apply_no_store_headers(jsonify({"error": str(ke)})), 404
    except ValueError as ve:
        return _apply_no_store_headers(jsonify({"error": str(ve)})), 400
    except Exception as exc:
        app.logger.exception("Failed to load delinquency policy: %s", exc)
        return _apply_no_store_headers(jsonify({"error": f"Failed to load delinquency policy: {exc}"})), 500


@app.route("/api/student-monitoring/policy", methods=["PUT"])
def api_student_monitoring_update_policy():
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to modify delinquency policy."})), 403
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _apply_no_store_headers(jsonify({"error": "Invalid JSON object payload."})), 400
    try:
        updated = student_monitoring_engine.update_delinquency_policy(user, payload)
        return _apply_no_store_headers(jsonify({
            "policy": updated,
            "can_edit_policy": True,
        })), 200
    except PermissionError as pe:
        return _apply_no_store_headers(jsonify({"error": str(pe)})), 403
    except KeyError as ke:
        return _apply_no_store_headers(jsonify({"error": str(ke)})), 404
    except ValueError as ve:
        return _apply_no_store_headers(jsonify({"error": str(ve)})), 400
    except Exception as exc:
        app.logger.exception("Failed to update delinquency policy: %s", exc)
        return _apply_no_store_headers(jsonify({"error": f"Failed to update delinquency policy: {exc}"})), 500


@app.route("/api/student-monitoring/curriculum-courses", methods=["GET"])
def api_student_monitoring_curriculum_courses():
    user = current_user()
    if not user:
        return _apply_no_store_headers(make_response(jsonify({"error": "Authentication required."}), 401))
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to access the curriculum course catalog."})), 403
    program = (request.args.get("program") or "").strip()
    try:
        catalog = student_monitoring_engine.get_curriculum_course_catalog(program_code=program)
        return _apply_no_store_headers(make_response(jsonify(catalog), 200))
    except PermissionError as pe:
        return _apply_no_store_headers(make_response(jsonify({"error": str(pe)}), 403))
    except KeyError as ke:
        return _apply_no_store_headers(make_response(jsonify({"error": str(ke)}), 404))
    except ValueError as ve:
        return _apply_no_store_headers(make_response(jsonify({"error": str(ve)}), 400))
    except Exception as exc:
        app.logger.exception("Failed to load curriculum course catalog: %s", exc)
        return _apply_no_store_headers(make_response(jsonify({"error": f"Failed to load curriculum course catalog: {exc}"}), 500))


@app.route("/api/student-monitoring/students/<student_id>/manual-grades", methods=["POST"])
def api_student_monitoring_add_manual_grade(student_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(make_response(jsonify({"error": "Authentication required."}), 401))
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to add manual grades."})), 403
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _apply_no_store_headers(make_response(jsonify({"error": "Invalid JSON object payload."}), 400))
    try:
        result = student_monitoring_engine.add_student_manual_grade(user, student_id, payload)
        return _apply_no_store_headers(make_response(jsonify(result), 201))
    except student_monitoring_engine.DuplicateGradeError as de:
        return _apply_no_store_headers(make_response(jsonify({"error": str(de)}), 409))
    except PermissionError as pe:
        return _apply_no_store_headers(make_response(jsonify({"error": str(pe)}), 403))
    except KeyError as ke:
        return _apply_no_store_headers(make_response(jsonify({"error": str(ke)}), 404))
    except ValueError as ve:
        return _apply_no_store_headers(make_response(jsonify({"error": str(ve)}), 400))
    except Exception as exc:
        app.logger.exception("Failed to add manual grade for %s: %s", student_id, exc)
        return _apply_no_store_headers(make_response(jsonify({"error": f"Failed to add manual grade: {exc}"}), 500))


@app.route("/api/student-monitoring/students/<student_id>/manual-grades/<entry_id>", methods=["PUT"])
def api_student_monitoring_update_manual_grade(student_id: str, entry_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(make_response(jsonify({"error": "Authentication required."}), 401))
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to modify manual grades."})), 403
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _apply_no_store_headers(make_response(jsonify({"error": "Invalid JSON object payload."}), 400))
    try:
        result = student_monitoring_engine.update_student_manual_grade(user, student_id, entry_id, payload)
        return _apply_no_store_headers(make_response(jsonify(result), 200))
    except student_monitoring_engine.DuplicateGradeError as de:
        return _apply_no_store_headers(make_response(jsonify({"error": str(de)}), 409))
    except PermissionError as pe:
        return _apply_no_store_headers(make_response(jsonify({"error": str(pe)}), 403))
    except KeyError as ke:
        return _apply_no_store_headers(make_response(jsonify({"error": str(ke)}), 404))
    except ValueError as ve:
        return _apply_no_store_headers(make_response(jsonify({"error": str(ve)}), 400))
    except Exception as exc:
        app.logger.exception("Failed to update manual grade %s for %s: %s", entry_id, student_id, exc)
        return _apply_no_store_headers(make_response(jsonify({"error": f"Failed to update manual grade: {exc}"}), 500))


@app.route("/api/student-monitoring/students/<student_id>/manual-grades/<entry_id>", methods=["DELETE"])
def api_student_monitoring_delete_manual_grade(student_id: str, entry_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(make_response(jsonify({"error": "Authentication required."}), 401))
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to delete manual grades."})), 403
    try:
        result = student_monitoring_engine.delete_student_manual_grade(user, student_id, entry_id)
        return _apply_no_store_headers(make_response(jsonify(result), 200))
    except student_monitoring_engine.DuplicateGradeError as de:
        return _apply_no_store_headers(make_response(jsonify({"error": str(de)}), 409))
    except PermissionError as pe:
        return _apply_no_store_headers(make_response(jsonify({"error": str(pe)}), 403))
    except KeyError as ke:
        return _apply_no_store_headers(make_response(jsonify({"error": str(ke)}), 404))
    except ValueError as ve:
        return _apply_no_store_headers(make_response(jsonify({"error": str(ve)}), 400))
    except Exception as exc:
        app.logger.exception("Failed to delete manual grade %s for %s: %s", entry_id, student_id, exc)
        return _apply_no_store_headers(make_response(jsonify({"error": f"Failed to delete manual grade: {exc}"}), 500))


@app.route("/api/student-monitoring/students/<student_id>/transcript-overrides", methods=["POST"])
def api_student_monitoring_exclude_transcript_course(student_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to modify student transcript records."})), 403
    csrf_err = _verify_student_monitoring_csrf()
    if csrf_err:
        return csrf_err
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _apply_no_store_headers(jsonify({"error": "Invalid JSON object payload."})), 400
    try:
        result = student_monitoring_engine.exclude_student_transcript_course(user, student_id, payload)
        return _apply_no_store_headers(jsonify(result)), 201
    except student_monitoring_engine.DuplicateGradeError as de:
        return _apply_no_store_headers(jsonify({"error": str(de)})), 409
    except PermissionError as pe:
        return _apply_no_store_headers(jsonify({"error": str(pe)})), 403
    except KeyError as ke:
        return _apply_no_store_headers(jsonify({"error": str(ke)})), 404
    except ValueError as ve:
        return _apply_no_store_headers(jsonify({"error": str(ve)})), 400
    except Exception as exc:
        app.logger.exception("Failed to exclude transcript course for %s: %s", student_id, exc)
        return _apply_no_store_headers(jsonify({"error": f"Failed to remove transcript course: {exc}"})), 500


@app.route("/api/student-monitoring/students/<student_id>/transcript-overrides/<override_id>", methods=["DELETE"])
def api_student_monitoring_restore_transcript_course(student_id: str, override_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to restore student transcript courses."})), 403
    csrf_err = _verify_student_monitoring_csrf()
    if csrf_err:
        return csrf_err
    try:
        result = student_monitoring_engine.restore_student_transcript_course(user, student_id, override_id)
        return _apply_no_store_headers(jsonify(result)), 200
    except student_monitoring_engine.DuplicateGradeError as de:
        return _apply_no_store_headers(jsonify({"error": str(de)})), 409
    except PermissionError as pe:
        return _apply_no_store_headers(jsonify({"error": str(pe)})), 403
    except KeyError as ke:
        return _apply_no_store_headers(jsonify({"error": str(ke)})), 404
    except ValueError as ve:
        return _apply_no_store_headers(jsonify({"error": str(ve)})), 400
    except Exception as exc:
        app.logger.exception("Failed to restore transcript override %s for %s: %s", override_id, student_id, exc)
        return _apply_no_store_headers(jsonify({"error": f"Failed to restore transcript course: {exc}"})), 500


@app.route("/api/student-monitoring/students/<student_id>/delinquency-notices", methods=["GET"])
def api_student_monitoring_get_delinquency_notices(student_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to view delinquency notices."})), 403
    try:
        data = student_monitoring_engine.get_student_delinquency_notice_data(user, student_id)
        return _apply_no_store_headers(jsonify(data)), 200
    except student_monitoring_engine.DuplicateGradeError as de:
        return _apply_no_store_headers(jsonify({"error": str(de)})), 409
    except PermissionError as pe:
        return _apply_no_store_headers(jsonify({"error": str(pe)})), 403
    except KeyError as ke:
        return _apply_no_store_headers(jsonify({"error": str(ke)})), 404
    except ValueError as ve:
        return _apply_no_store_headers(jsonify({"error": str(ve)})), 400
    except Exception as exc:
        app.logger.exception("Failed to load delinquency notice data for %s: %s", student_id, exc)
        return _apply_no_store_headers(jsonify({"error": f"Failed to load delinquency notices: {exc}"})), 500


@app.route("/api/student-monitoring/students/<student_id>/delinquency-notices/export", methods=["POST"])
def api_student_monitoring_export_delinquency_notice(student_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to issue delinquency notices."})), 403
    csrf_err = _verify_student_monitoring_csrf()
    if csrf_err:
        return csrf_err
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _apply_no_store_headers(jsonify({"error": "Invalid JSON object payload."})), 400
    try:
        result = student_monitoring_engine.issue_student_delinquency_notice(user, student_id, payload)
        if isinstance(result, tuple):
            blob, filename, mimetype, notice_meta = result
            notice = notice_meta if isinstance(notice_meta, dict) else {}
        elif isinstance(result, dict):
            blob = result.get("blob") or result.get("bytes") or result.get("content") or b""
            notice = result.get("notice") if isinstance(result.get("notice"), dict) else {}
            fmt = str(payload.get("format") or result.get("format") or "docx").strip().lower()
            default_ext = "pdf" if fmt == "pdf" else "docx"
            default_mime = (
                "application/pdf"
                if default_ext == "pdf"
                else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            )
            mimetype = result.get("mimetype") or result.get("mime") or default_mime
            safe_id = re.sub(r"[^A-Za-z0-9_-]+", "_", str(student_id or "student"))
            filename = result.get("filename") or f"Notice_of_Scholastic_Delinquency_{safe_id}.{default_ext}"
            if not notice:
                notice = {
                    "notice_id": result.get("notice_id") or "",
                    "reference_no": result.get("reference_no") or "",
                }
        else:
            raise ValueError("Unexpected delinquency notice export response format.")

        resp = make_response(send_file(
            io.BytesIO(blob),
            as_attachment=True,
            download_name=filename,
            mimetype=mimetype,
        ))
        resp.headers["X-Notice-Id"] = str(notice.get("notice_id") or (result.get("notice_id") if isinstance(result, dict) else "") or "")
        resp.headers["X-Reference-No"] = str(notice.get("reference_no") or (result.get("reference_no") if isinstance(result, dict) else "") or "")
        return _apply_no_store_headers(resp)
    except student_monitoring_engine.DuplicateGradeError as de:
        return _apply_no_store_headers(jsonify({"error": str(de)})), 409
    except PermissionError as pe:
        return _apply_no_store_headers(jsonify({"error": str(pe)})), 403
    except KeyError as ke:
        return _apply_no_store_headers(jsonify({"error": str(ke)})), 404
    except ValueError as ve:
        return _apply_no_store_headers(jsonify({"error": str(ve)})), 400
    except Exception as exc:
        app.logger.exception("Failed to issue delinquency notice for %s: %s", student_id, exc)
        return _apply_no_store_headers(jsonify({"error": f"Failed to issue delinquency notice: {exc}"})), 500


def _parse_loa_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val or "").strip().lower()
    return s in ("1", "true", "yes", "on")


def _extract_loa_attachment_from_request():
    file_obj = request.files.get("attachment") or request.files.get("file")
    if not file_obj or not str(getattr(file_obj, "filename", "") or "").strip():
        return None
    raw_bytes = file_obj.read()
    return {
        "filename": str(file_obj.filename).strip(),
        "mimetype": str(getattr(file_obj, "mimetype", "") or "application/octet-stream").strip(),
        "bytes": raw_bytes,
    }


def _parse_loa_request_payload_and_attachment():
    content_type = str(request.content_type or "").lower()
    is_multipart = content_type.startswith("multipart/form-data") or bool(request.files) or (
        bool(request.form) and not request.is_json
    )
    if is_multipart:
        payload = {k: v for k, v in request.form.to_dict().items() if k != "csrf_token"}
        if "covered_terms" in payload:
            raw_ct = payload.get("covered_terms")
            if isinstance(raw_ct, str):
                raw_ct_s = raw_ct.strip()
                if not raw_ct_s:
                    payload["covered_terms"] = []
                else:
                    try:
                        parsed_ct = json.loads(raw_ct_s)
                    except (TypeError, ValueError) as exc:
                        raise ValueError("Invalid JSON in form field 'covered_terms'.") from exc
                    if not isinstance(parsed_ct, list):
                        raise ValueError("Form field 'covered_terms' must be a JSON array.")
                    payload["covered_terms"] = parsed_ct
        if "confirm_conflict" in payload:
            payload["confirm_conflict"] = _parse_loa_bool(payload.get("confirm_conflict"))
        if "is_cross_ay" in payload:
            payload["is_cross_ay"] = _parse_loa_bool(payload.get("is_cross_ay"))
        attachment = _extract_loa_attachment_from_request()
        return payload, attachment

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise ValueError("Invalid JSON object payload.")
    return payload, None


def _sanitize_loa_download_filename(filename: str) -> str:
    raw = os.path.basename(str(filename or "loa_attachment.bin").replace("\\", "/"))
    raw = raw.replace("\r", "").replace("\n", "").replace('"', "_")
    safe = re.sub(r"[^A-Za-z0-9._ -]+", "_", raw).strip(" .")
    return safe or "loa_attachment.bin"


def _handle_loa_exception(exc: Exception, action_label: str, student_id: str):
    overlapping_cls = getattr(student_monitoring_engine, "OverlappingLOAError", None)
    conflict_cls = getattr(student_monitoring_engine, "LOAGradeConflictError", None)
    if overlapping_cls and isinstance(exc, overlapping_cls):
        return _apply_no_store_headers(jsonify({"error": str(exc)})), 409
    if conflict_cls and isinstance(exc, conflict_cls):
        return _apply_no_store_headers(jsonify({
            "error": str(exc),
            "requires_confirmation": True,
            "conflicts": list(getattr(exc, "conflicts", None) or []),
        })), 409
    if isinstance(exc, PermissionError):
        return _apply_no_store_headers(jsonify({"error": str(exc)})), 403
    if isinstance(exc, KeyError):
        return _apply_no_store_headers(jsonify({"error": str(exc)})), 404
    if isinstance(exc, ValueError):
        return _apply_no_store_headers(jsonify({"error": str(exc)})), 400
    app.logger.exception("Failed to %s for %s: %s", action_label, student_id, exc)
    return _apply_no_store_headers(jsonify({"error": f"Failed to {action_label}: {exc}"})), 500


@app.route("/api/student-monitoring/students/<path:student_id>/loa", methods=["GET"])
def api_student_monitoring_list_loa(student_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to access student LOA records."})), 403
    try:
        result = student_monitoring_engine.list_student_loa_records(user, student_id)
        return _apply_no_store_headers(jsonify(result)), 200
    except Exception as exc:
        return _handle_loa_exception(exc, "load LOA records", student_id)


@app.route("/api/student-monitoring/students/<path:student_id>/loa", methods=["POST"])
def api_student_monitoring_add_loa(student_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to record student LOA entries."})), 403
    csrf_err = _verify_student_monitoring_csrf()
    if csrf_err:
        return csrf_err
    try:
        payload, attachment = _parse_loa_request_payload_and_attachment()
        result = student_monitoring_engine.add_student_loa_record(
            user, student_id, payload, attachment=attachment
        )
        return _apply_no_store_headers(jsonify({
            "success": True,
            "record": result.get("record"),
            "tor": result.get("tor"),
        })), 201
    except Exception as exc:
        return _handle_loa_exception(exc, "record LOA entry", student_id)


@app.route("/api/student-monitoring/students/<path:student_id>/loa/<loa_id>", methods=["PUT"])
def api_student_monitoring_update_loa(student_id: str, loa_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to update student LOA entries."})), 403
    csrf_err = _verify_student_monitoring_csrf()
    if csrf_err:
        return csrf_err
    try:
        payload, attachment = _parse_loa_request_payload_and_attachment()
        result = student_monitoring_engine.update_student_loa_record(
            user, student_id, loa_id, payload, attachment=attachment
        )
        return _apply_no_store_headers(jsonify({
            "success": True,
            "record": result.get("record"),
            "tor": result.get("tor"),
        })), 200
    except Exception as exc:
        return _handle_loa_exception(exc, f"update LOA entry {loa_id}", student_id)


@app.route("/api/student-monitoring/students/<path:student_id>/loa/<loa_id>", methods=["DELETE"])
def api_student_monitoring_revoke_loa(student_id: str, loa_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to revoke student LOA entries."})), 403
    csrf_err = _verify_student_monitoring_csrf()
    if csrf_err:
        return csrf_err
    body = request.get_json(silent=True)
    revoke_reason = ""
    if isinstance(body, dict):
        revoke_reason = str(body.get("revoke_reason") or "").strip()
    elif request.form:
        revoke_reason = str(request.form.get("revoke_reason") or "").strip()
    else:
        revoke_reason = str(request.args.get("revoke_reason") or "").strip()
    try:
        result = student_monitoring_engine.revoke_student_loa_record(
            user, student_id, loa_id, revoke_reason=revoke_reason
        )
        return _apply_no_store_headers(jsonify({
            "success": True,
            "record": result.get("record"),
            "tor": result.get("tor"),
        })), 200
    except Exception as exc:
        return _handle_loa_exception(exc, f"revoke LOA entry {loa_id}", student_id)


@app.route("/api/student-monitoring/students/<path:student_id>/loa/<loa_id>/attachment", methods=["POST"])
def api_student_monitoring_upload_loa_attachment(student_id: str, loa_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to upload LOA attachments."})), 403
    csrf_err = _verify_student_monitoring_csrf()
    if csrf_err:
        return csrf_err
    attachment = _extract_loa_attachment_from_request()
    if not attachment:
        return _apply_no_store_headers(jsonify({"error": "No attachment file provided. Upload using field 'attachment' or 'file'."})), 400
    try:
        result = student_monitoring_engine.upload_student_loa_attachment(
            user,
            student_id,
            loa_id,
            attachment["filename"],
            attachment["mimetype"],
            attachment["bytes"],
        )
        return _apply_no_store_headers(jsonify({
            "success": True,
            "record": result.get("record"),
            "tor": result.get("tor"),
        })), 200
    except Exception as exc:
        return _handle_loa_exception(exc, f"upload attachment for LOA entry {loa_id}", student_id)


@app.route("/api/student-monitoring/students/<path:student_id>/loa/<loa_id>/attachment", methods=["GET"])
def api_student_monitoring_get_loa_attachment(student_id: str, loa_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to view LOA attachments."})), 403
    try:
        data = student_monitoring_engine.get_student_loa_attachment(user, student_id, loa_id)
        raw_bytes = data.get("bytes")
        if raw_bytes is None:
            return _apply_no_store_headers(jsonify({"error": "LOA attachment binary was not found."})), 404
        safe_fn = _sanitize_loa_download_filename(data.get("filename") or "loa_attachment.bin")
        mimetype = str(data.get("mimetype") or "application/octet-stream").strip()
        resp = Response(
            raw_bytes,
            status=200,
            mimetype=mimetype,
            headers={
                "Content-Disposition": f'inline; filename="{safe_fn}"',
                "X-Content-Type-Options": "nosniff",
            },
        )
        return _apply_no_store_headers(resp)
    except Exception as exc:
        return _handle_loa_exception(exc, f"load attachment for LOA entry {loa_id}", student_id)


@app.route("/api/student-monitoring/students/<path:student_id>/semester-report", methods=["GET"])
def api_student_monitoring_semester_report(student_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to access semester performance reports."})), 403
    term_key = (request.args.get("term_key") or "").strip() or None
    include_ai_raw = request.args.get("include_ai")
    include_ai = True if include_ai_raw is None else _parse_loa_bool(include_ai_raw)
    try:
        import semester_story_report
        report = semester_story_report.build_semester_story_report(
            user,
            student_id,
            term_key=term_key,
            include_ai=include_ai,
        )
        return _apply_no_store_headers(jsonify(report)), 200
    except PermissionError as pe:
        return _apply_no_store_headers(jsonify({"error": str(pe)})), 403
    except KeyError as ke:
        return _apply_no_store_headers(jsonify({"error": str(ke)})), 404
    except ValueError as ve:
        return _apply_no_store_headers(jsonify({"error": str(ve)})), 400
    except Exception as exc:
        app.logger.exception("Failed to build semester report for %s: %s", student_id, exc)
        return _apply_no_store_headers(jsonify({"error": f"Failed to build semester report: {exc}"})), 500


@app.route("/api/student-monitoring/students/<path:student_id>/semester-report/pdf", methods=["POST"])
def api_student_monitoring_semester_report_pdf(student_id: str):
    user = current_user()
    if not user:
        return _apply_no_store_headers(jsonify({"error": "Authentication required."})), 401
    if not auth.can_access_student_transcript(user):
        return _apply_no_store_headers(jsonify({"error": "Forbidden: You are not authorized to export semester performance reports."})), 403
    csrf_err = _verify_student_monitoring_csrf()
    if csrf_err:
        return csrf_err
    data = request.get_json(silent=True)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return _apply_no_store_headers(jsonify({"error": "Invalid JSON object payload."})), 400
    term_key = (data.get("term_key") or "").strip() or None
    include_ai = True if data.get("include_ai") is None else _parse_loa_bool(data.get("include_ai"))
    chart_images = data.get("chart_images") if isinstance(data.get("chart_images"), dict) else None
    try:
        import semester_story_report
        report = semester_story_report.build_semester_story_report(
            user,
            student_id,
            term_key=term_key,
            include_ai=include_ai,
        )
        pdf_bytes = semester_story_report.export_semester_story_report_pdf(
            report,
            chart_images=chart_images,
        )
        safe_sid = re.sub(r"[^A-Za-z0-9_-]+", "_", str(student_id or "student")).strip("_") or "student"
        sel_tk = str(report.get("selected_term_key") or term_key or "semester")
        safe_tk = re.sub(r"[^A-Za-z0-9_-]+", "_", sel_tk).strip("_") or "semester"
        filename = f"Semester_Performance_Report_{safe_sid}_{safe_tk}.pdf"
        resp = Response(
            pdf_bytes,
            status=200,
            mimetype="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Content-Type-Options": "nosniff",
            },
        )
        return _apply_no_store_headers(resp)
    except PermissionError as pe:
        return _apply_no_store_headers(jsonify({"error": str(pe)})), 403
    except KeyError as ke:
        return _apply_no_store_headers(jsonify({"error": str(ke)})), 404
    except ValueError as ve:
        return _apply_no_store_headers(jsonify({"error": str(ve)})), 400
    except Exception as exc:
        app.logger.exception("Failed to export semester report PDF for %s: %s", student_id, exc)
        return _apply_no_store_headers(jsonify({"error": f"Failed to export semester report PDF: {exc}"})), 500


@app.route("/api/student-monitoring/me", methods=["GET"])
def api_student_monitoring_me():
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401
    if str(user.get("role") or "").strip().lower() != "student":
        return jsonify({"error": "Forbidden: Self-record TOR endpoint is restricted to logged-in students."}), 403
    try:
        tor = student_monitoring_engine.get_student_self_tor_record(user)
        return jsonify(tor), 200
    except PermissionError as pe:
        return jsonify({"error": str(pe)}), 403
    except KeyError as ke:
        return jsonify({"error": str(ke)}), 404
    except ValueError as ve:
        return jsonify({"error": str(ve)}), 400
    except Exception as exc:
        app.logger.exception("Failed to load self-record TOR: %s", exc)
        return jsonify({"error": f"Failed to load your academic record: {exc}"}), 500


@app.route("/api/student-monitoring/me/export", methods=["GET"])
def api_student_monitoring_me_export():
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401
    if str(user.get("role") or "").strip().lower() != "student":
        return jsonify({"error": "Forbidden: Self-record TOR export is restricted to logged-in students."}), 403
    fmt = (request.args.get("format") or "pdf").strip().lower()
    if fmt not in ("pdf", "docx"):
        return jsonify({"error": f"Unsupported export format '{fmt}'. Expected pdf or docx."}), 400
    try:
        tor = student_monitoring_engine.get_student_self_tor_record(user)
        return _export_student_tor_response(tor, fmt)
    except PermissionError as pe:
        return jsonify({"error": str(pe)}), 403
    except KeyError as ke:
        return jsonify({"error": str(ke)}), 404
    except ValueError as ve:
        return jsonify({"error": str(ve)}), 400
    except Exception as exc:
        app.logger.exception("Failed to export self-record TOR (%s): %s", fmt, exc)
        return jsonify({"error": f"Failed to export your academic record: {exc}"}), 500


# =========================================================================
# PROGRAM GRADUATE OUTCOMES (PGO) ASSESSMENT & INTERACTIVE FLOWCHART API
# =========================================================================

@app.route("/api/pgo-assessment", methods=["GET"])
def api_get_pgo_assessment():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    if user.get("role") == "student":
        return jsonify({"error": "Forbidden: PGO Assessment is for Faculty and Academic Leadership."}), 403

    try:
        import pgo_assessment
        program_filter = request.args.get("program", "ALL")
        course_filter = request.args.get("course_id", "ALL")
        ied_filter = request.args.get("ied", "ALL")
        cohort_filter = request.args.get("cohort", "ALL")
        search_query = request.args.get("q", "")

        report = pgo_assessment.build_pgo_assessment_report(
            user=user,
            program_filter=program_filter,
            course_filter=course_filter,
            ied_filter=ied_filter,
            cohort_filter=cohort_filter,
            search_query=search_query,
        )
        return jsonify(report)
    except Exception as exc:
        app.logger.exception("PGO Assessment build failed: %s", exc)
        return jsonify({"error": f"Unable to compute PGO Assessment report: {exc}"}), 500


@app.route("/api/pgo-assessment/node-drilldown", methods=["GET"])
def api_get_pgo_node_drilldown():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    if user.get("role") == "student":
        return jsonify({"error": "Forbidden"}), 403

    try:
        import pgo_assessment
        node_type = (request.args.get("node_type") or "").strip().lower()
        node_id = (request.args.get("node_id") or "").strip()
        report = pgo_assessment.build_pgo_assessment_report(
            user=user,
            program_filter=request.args.get("program", "ALL"),
            course_filter=request.args.get("course_id", "ALL"),
            ied_filter=request.args.get("ied", "ALL"),
            cohort_filter=request.args.get("cohort", "ALL"),
            search_query=request.args.get("q", ""),
        )

        target = None
        if node_type == "pgo":
            pid = node_id.replace("pgo:", "").strip().lower()
            target = next((p for p in (report.get("pgos") or []) if p.get("pgo_id") == pid), None)
        elif node_type == "pi":
            pi_id = node_id.replace("pi:", "").strip().lower()
            target = next((p for p in (report.get("pis") or []) if p.get("pi_id") == pi_id), None)
        elif node_type in ("course_clo", "cclo"):
            cclo_nodes = (report.get("flowchart") or {}).get("course_clo_nodes") or []
            target = next((n for n in cclo_nodes if n.get("node_key") == node_id or f"{n.get('course_id')}:{n.get('clo_id')}" == node_id), None)
        elif node_type == "student":
            target = next((s for s in (report.get("students_matrix") or []) if str(s.get("student_id") or "").lower() == node_id.lower()), None)

        if not target:
            return jsonify({"error": "Requested node or record is not accessible within your role scope."}), 404

        return jsonify({"success": True, "node_type": node_type, "node": target, "scope": report.get("scope")})
    except Exception as exc:
        app.logger.exception("PGO Node Drilldown failed: %s", exc)
        return jsonify({"error": f"Unable to load PGO node details: {exc}"}), 500


# =========================================================================
# CDIO SYLLABUS 3.0 & IGA QUANTIFICATION, EXPORT, AND RBAC DASHBOARDS API
# =========================================================================

@app.route("/api/courses/<course_id>/cdio-iga-report", methods=["GET"])
def api_course_cdio_iga_report(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    if user.get("role") == "student":
        return jsonify({"error": "Forbidden: CDIO & IGA reports are for Faculty and Academic Leadership."}), 403

    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    import cdio_iga_engine
    if not cdio_iga_engine.user_can_view_course(user, doc):
        return jsonify({"error": "Forbidden: you do not have access to this course report."}), 403

    try:
        report = cdio_iga_engine.compute_course_cdio_iga_report(doc)
        ev_idx = _safe_course_assessment_evidence_index(doc)
        if isinstance(report, dict):
            report["evidence_index"] = ev_idx
            report["assessment_evidence"] = ev_idx
        return jsonify(report)
    except Exception as exc:
        app.logger.exception("Course CDIO/IGA report failed for %s: %s", course_id, exc)
        return jsonify({"error": f"Unable to compute CDIO & IGA report: {exc}"}), 500


@app.route("/api/courses/<course_id>/export-cdio-iga-report", methods=["GET"])
def api_export_course_cdio_iga_report(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    if user.get("role") == "student":
        return jsonify({"error": "Forbidden: CDIO & IGA exports are for Faculty and Academic Leadership."}), 403

    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    import cdio_iga_engine
    if not cdio_iga_engine.user_can_view_course(user, doc):
        return jsonify({"error": "Forbidden: you do not have access to export this course report."}), 403

    fmt = (request.args.get("format") or "xlsx").strip().lower()
    if fmt not in ("xlsx", "csv"):
        return jsonify({"error": f"Unsupported export format '{fmt}'. Use 'xlsx' or 'csv'."}), 400

    report = cdio_iga_engine.compute_course_cdio_iga_report(doc)
    safe_code = re.sub(r'[\\/*?:"<>|\s]+', "_", str(report.get("course_code") or "Course").strip()) or "Course"
    safe_sec = re.sub(r'[\\/*?:"<>|\s]+', "_", str(report.get("section") or "Section").strip()) or "Section"

    if fmt == "csv":
        csv_bytes = cdio_iga_engine.export_course_cdio_iga_csv(report)
        filename = f"{safe_code}_{safe_sec}_CDIO_IGA_Report.csv"
        return send_file(
            io.BytesIO(csv_bytes),
            as_attachment=True,
            download_name=filename,
            mimetype="text/csv; charset=utf-8",
        )

    xlsx_bytes = cdio_iga_engine.export_course_cdio_iga_xlsx(report)
    filename = f"{safe_code}_{safe_sec}_CDIO_IGA_Report.xlsx"
    return send_file(
        io.BytesIO(xlsx_bytes),
        as_attachment=True,
        download_name=filename,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.route("/api/dashboard/iga-cdio", methods=["GET"])
def api_dashboard_iga_cdio():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    if user.get("role") == "student":
        return jsonify({"error": "Forbidden: IGA & CDIO dashboards are for Faculty and Academic Leadership."}), 403

    try:
        import cdio_iga_engine
        program_filter = request.args.get("program", "ALL")
        course_filter = request.args.get("course_id", "ALL")
        payload = cdio_iga_engine.build_iga_cdio_dashboard(
            user=user,
            program_filter=program_filter,
            course_filter=course_filter,
        )
        return jsonify(payload)
    except Exception as exc:
        app.logger.exception("IGA & CDIO dashboard failed: %s", exc)
        return jsonify({"error": f"Unable to load IGA & CDIO dashboard: {exc}"}), 500


@app.route("/api/dashboard/grade-outcomes", methods=["GET"])
def api_dashboard_grade_outcomes():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    if str(user.get("role") or "").strip().lower() == "student":
        return jsonify({"error": "Forbidden: Grade outcome dashboards are for Faculty and Academic Leadership."}), 403

    try:
        import grade_analytics_engine
        program_filter = request.args.get("program", "ALL")
        course_filter = request.args.get("course_id", "ALL")
        payload = grade_analytics_engine.build_grade_outcomes_dashboard(
            user=user,
            program_filter=program_filter,
            course_filter=course_filter,
        )
        scope = payload.setdefault("scope", {})
        selected_cid = str((payload.get("filters") or {}).get("course_id") or "ALL").strip()
        is_single = bool(selected_cid and selected_cid.upper() != "ALL")
        scope["is_single_course"] = is_single
        if is_single:
            matched_course = next(
                (
                    c
                    for c in (payload.get("available_courses") or [])
                    if str(c.get("course_id") or c.get("id") or "") == selected_cid
                ),
                None,
            )
            if not matched_course and payload.get("courses_breakdown"):
                matched_course = payload["courses_breakdown"][0]
            scope["course_id"] = selected_cid
            scope["course_code"] = (matched_course or {}).get("course_code", "")
            scope["course_title"] = (matched_course or {}).get("course_title", "")
            scope["section"] = (matched_course or {}).get("section", "")
        else:
            scope.setdefault("course_id", "ALL")
            scope.setdefault("course_code", "")
            scope.setdefault("course_title", "")
            scope.setdefault("section", "")
        return jsonify(payload)
    except Exception as exc:
        app.logger.exception("Grade outcomes dashboard failed: %s", exc)
        return jsonify({"error": f"Unable to load grade outcomes dashboard: {exc}"}), 500


# =========================================================================
# COURSE SYLLABUS CREATOR (STEP 1) - PER-SECTION OCR / IMAGE EXTRACTION API
# =========================================================================

_SYLLABUS_OCR_SECTION_PROMPTS = {
    "course_info": (
        "Extract Part I Course & Faculty Metadata as JSON object with optional string keys: "
        "university, schedule, room, semester_ay, faculty_name, program_head, passing_pct."
    ),
    "course_outcomes": (
        "Extract Course Learning Outcomes (CLOs) as JSON object {\"course_outcomes\": [ "
        "{\"co_id\": \"CO1\", \"description\": \"...\", \"program_outcomes\": \"PGO a\", \"performance_indicator\": \"a.1 ...\", \"iga_aligned\": \"IGA1\", \"degree_target\": 75, \"target_pct\": 50} ]}."
    ),
    "course_desc": (
        "Extract Part III-V Course Description, Faculty Email, Consultation Hours, Workload Info as JSON object "
        "with optional keys: version_number, version_note, year_level, faculty_email, consultation_hours, consultation_venue, course_description, workload_description."
    ),
    "prereq_sdg": (
        "Extract Part V Pre-requisites/Co-requisites and SDG Alignments as JSON object: "
        "{\"prereq_coreq_table\": [{\"req_type\": \"Pre-requisite\"|\"Co-requisite\", \"course_code\": \"...\", \"course_title\": \"...\"}], "
        "\"sdg_table\": [{\"sdg\": \"SDG 7: Affordable and Clean Energy\", \"description\": \"...\"}]}."
    ),
    "assessment_activities": (
        "Extract Part VI Assessment Activities as JSON object {\"syllabus_assessment_activities\": [ "
        "{\"type\": \"Formative\"|\"Summative\", \"code\": \"FA1\"|\"SA1\", \"activity\": \"...\", \"description\": \"...\", \"clo_aligned\": \"CO1, CO2\", \"weight_pct\": 0, \"items_per_term\": 2} ]}."
    ),
    "rubrics": (
        "Extract Part VII Measurement System / Rubrics as JSON object {\"rubrics\": [ "
        "{\"title\": \"...\", \"linked_assessment\": \"...\", \"criteria\": [{\"criterion\": \"...\", \"weight\": 25, \"levels\": [\"...\"]}]} ]}."
    ),
    "grading_plan": (
        "Extract Part VIII Grading System & Passing Conditions as JSON object: "
        "{\"grading_system_type\": \"two_term\"|\"term_project\"|\"lecture_lab\", \"passing_grade_conditions\": \"...\"}."
    ),
    "learning_plan": (
        "Extract Part IX Course Learning Plan rows as JSON object {\"learning_plan_table\": [ "
        "{\"ilo\": \"...\", \"clo\": \"CO1\", \"time_frame\": \"Week 2 (3 hrs)\", \"topics\": \"...\", \"tla\": \"...\", \"required_reading\": \"...\", \"assessment_activities\": \"...\"} ]}."
    ),
    "references_policies": (
        "Extract Part X References and Part XI Classroom Policies as JSON object: "
        "{\"references_table\": [{\"code\": \"Ref01\", \"reference\": \"...\"}], "
        "\"policies_table\": [{\"no\": \"1\", \"area\": \"Attendance Policy\", \"details\": \"...\"}]}."
    ),
}


def _parse_ocr_raw_text_fallback(section_key: str, raw_text: str) -> dict:
    """Deterministic text parser when Vision JSON isn't directly structured or raw text is provided."""
    lines = [ln.strip() for ln in str(raw_text or "").splitlines() if ln.strip()]
    if section_key == "course_info":
        out = {}
        joined = "\n".join(lines)
        for key, pat in [
            ("schedule", r"(?:Schedule|Class\s*Schedule)\s*[:\-]\s*(.+)"),
            ("room", r"(?:Room|Venue)\s*[:\-]\s*(.+)"),
            ("semester_ay", r"(?:Semester|A\.?Y\.?|Academic\s*Year)\s*[:\-]\s*(.+)"),
            ("faculty_name", r"(?:Instructor|Faculty|Prepared\s*by)\s*[:\-]\s*(.+)"),
            ("program_head", r"(?:Program\s*Head|Department\s*Chair)\s*[:\-]\s*(.+)"),
        ]:
            m = re.search(pat, joined, flags=re.IGNORECASE)
            if m:
                out[key] = m.group(1).strip()
        return out
    if section_key == "course_outcomes":
        cos = []
        for idx, ln in enumerate(lines, 1):
            m = re.match(r"^(CO\s*\d+|CLO\s*\d+)[\s.:\-]+(.+)$", ln, flags=re.IGNORECASE)
            if m:
                co_code = re.sub(r"\s+", "", m.group(1).upper()).replace("CLO", "CO")
                cos.append({"co_id": co_code, "description": m.group(2).strip()})
            elif len(ln) > 18:
                cos.append({"co_id": f"CO{len(cos) + 1}", "description": ln})
        return {"course_outcomes": cos}
    if section_key == "course_desc":
        return {"course_description": "\n".join(lines)}
    if section_key == "prereq_sdg":
        reqs, sdgs = [], []
        for ln in lines:
            if re.search(r"\bSDG\s*\d+", ln, flags=re.IGNORECASE):
                parts = re.split(r"\s*[\-:|]\s*", ln, maxsplit=1)
                sdgs.append({"sdg": parts[0].strip(), "description": parts[1].strip() if len(parts) > 1 else ln})
            else:
                req_t = "Co-requisite" if "co-req" in ln.lower() or "coreq" in ln.lower() else "Pre-requisite"
                cm = re.search(r"\b([A-Z]{2,6}\s*\d{3}[A-Z]?)\b", ln)
                if cm:
                    code = cm.group(1).strip()
                    title = ln.replace(code, "", 1).strip(" -:|")
                    reqs.append({"req_type": req_t, "course_code": code, "course_title": title})
        return {"prereq_coreq_table": reqs, "sdg_table": sdgs}
    if section_key == "assessment_activities":
        acts = []
        for ln in lines:
            m = re.match(r"^(FA\d+|SA\d+)\b[\s.:\-]+(.+)$", ln, flags=re.IGNORECASE)
            if m:
                code = m.group(1).upper()
                acts.append({
                    "type": "Formative" if code.startswith("FA") else "Summative",
                    "code": code,
                    "activity": m.group(2).strip()[:60],
                    "description": m.group(2).strip(),
                })
        return {"syllabus_assessment_activities": acts}
    if section_key == "grading_plan":
        return {"passing_grade_conditions": "\n".join(lines)}
    if section_key == "learning_plan":
        rows = []
        for idx, ln in enumerate(lines, 1):
            parts = [p.strip() for p in re.split(r"\t+|\s*\|\s*", ln) if p.strip()]
            if len(parts) >= 3:
                rows.append({
                    "ilo": parts[0],
                    "clo": parts[1] if len(parts) > 3 else "",
                    "time_frame": parts[2] if len(parts) > 3 else f"Week {idx}",
                    "topics": parts[3] if len(parts) > 3 else parts[1],
                    "tla": parts[4] if len(parts) > 4 else "Lecture / Discussion",
                    "required_reading": parts[5] if len(parts) > 5 else "",
                    "assessment_activities": parts[6] if len(parts) > 6 else "",
                })
            elif len(ln) > 8:
                wm = re.search(r"(Week\s*\d+(?:\s*[-–]\s*\d+)?)", ln, flags=re.IGNORECASE)
                rows.append({
                    "ilo": f"Understand and apply {ln}",
                    "clo": "",
                    "time_frame": wm.group(1) if wm else f"Week {idx}",
                    "topics": ln,
                    "tla": "Lecture / Guided Discussion",
                    "required_reading": "",
                    "assessment_activities": "",
                })
        return {"learning_plan_table": rows}
    if section_key == "references_policies":
        refs, pols = [], []
        for ln in lines:
            if re.match(r"^(Ref\s*\d+|\[\d+\])", ln, flags=re.IGNORECASE):
                parts = re.split(r"\s+", ln, maxsplit=1)
                refs.append({"code": parts[0], "reference": parts[1] if len(parts) > 1 else ln})
            elif any(w in ln.lower() for w in ("policy", "attendance", "honesty", "late", "grading", "conduct")) or re.match(r"^\d+[\.)]\s+", ln):
                clean = re.sub(r"^\d+[\.)]\s*", "", ln)
                parts = re.split(r"\s*[:\-]\s*", clean, maxsplit=1)
                pols.append({
                    "no": str(len(pols) + 1),
                    "area": parts[0].strip()[:80],
                    "details": parts[1].strip() if len(parts) > 1 else clean,
                })
            else:
                refs.append({"code": f"Ref{len(refs) + 1:02d}", "reference": ln})
        return {"references_table": refs, "policies_table": pols}
    return {"raw_text": "\n".join(lines)}


def _run_built_in_local_ocr(raw_bytes: bytes) -> tuple:
    """
    Runs built-in out-of-the-box local OCR without requiring user API keys or setup:
      1) Local pytesseract if available on host
      2) Native Windows 10/11 WinRT OCR (Windows.Media.Ocr.OcrEngine) via PIL upscaling + PowerShell
    Returns (extracted_text, engine_name).
    """
    from PIL import Image, ImageOps
    import subprocess

    img_obj = Image.open(io.BytesIO(raw_bytes))
    # Upscale smaller captures for much cleaner OCR recognition
    if img_obj.width < 1100:
        scale = 2 if img_obj.width >= 450 else 3
        img_obj = img_obj.resize((img_obj.width * scale, img_obj.height * scale), Image.Resampling.LANCZOS)
    if img_obj.mode not in ("RGB", "L"):
        img_obj = img_obj.convert("RGB")

    # 0. Try PaddleOCR if installed
    try:
        import paddle_ocr_engine
        if hasattr(paddle_ocr_engine, "ocr_words_paddle") and (
            not hasattr(paddle_ocr_engine, "is_paddleocr_available")
            or paddle_ocr_engine.is_paddleocr_available()
        ):
            p_res = paddle_ocr_engine.ocr_words_paddle(img_obj)
            if isinstance(p_res, tuple) and p_res and isinstance(p_res[0], list):
                lines_map: Dict[int, List[str]] = {}
                for w in p_res[0]:
                    if isinstance(w, dict) and str(w.get("text") or "").strip():
                        ln_idx = int(w.get("line_num") or 0)
                        lines_map.setdefault(ln_idx, []).append(str(w["text"]).strip())
                p_txt = "\n".join(" ".join(lines_map[k]) for k in sorted(lines_map.keys())).strip()
                if p_txt:
                    return p_txt, "paddleocr"
        elif hasattr(paddle_ocr_engine, "extract_text_from_bytes"):
            p_txt = (paddle_ocr_engine.extract_text_from_bytes(raw_bytes) or "").strip()
            if p_txt:
                return p_txt, "paddle_ocr"
        elif hasattr(paddle_ocr_engine, "ocr_image"):
            p_res = paddle_ocr_engine.ocr_image(img_obj)
            p_txt = (p_res.get("text") if isinstance(p_res, dict) else str(p_res or "")).strip()
            if p_txt:
                return p_txt, "paddle_ocr"
    except Exception:
        pass

    # 1. Try pytesseract if installed
    try:
        import pytesseract
        txt = (pytesseract.image_to_string(img_obj) or "").strip()
        if txt:
            return txt, "tesseract_default_ocr"
    except Exception:
        pass

    # 2. Native Windows WinRT OCR fallback (pre-installed on Windows)
    if os.name == "nt":
        prep_buf = io.BytesIO()
        ImageOps.autocontrast(img_obj.convert("L")).save(prep_buf, format="PNG")
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                tf.write(prep_buf.getvalue())
                tmp_path = tf.name
            safe_path = tmp_path.replace("'", "''")
            ps_cmd = (
                "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
                "$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | "
                "Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and "
                "$_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]; "
                "function Await($WinRtTask, $ResultType) { "
                "$asTask = $asTaskGeneric.MakeGenericMethod($ResultType); "
                "$netTask = $asTask.Invoke($null, @($WinRtTask)); "
                "$netTask.Wait(-1) | Out-Null; $netTask.Result }; "
                "$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]; "
                "$null = [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]; "
                "$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]; "
                "$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]; "
                "$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]; "
                "$null = [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime]; "
                f"$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync('{safe_path}')) ([Windows.Storage.StorageFile]); "
                "$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream]); "
                "$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder]); "
                "$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap]); "
                "$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages(); "
                "if ($null -ne $engine) { "
                "$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult]); "
                "foreach ($ln in $result.Lines) { Write-Output $ln.Text } }; "
                "$stream.Dispose()"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=20,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip(), "built_in_default_ocr"
        except Exception as exc:
            logger.debug("WinRT local OCR error: %s", exc)
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass

    return "", ""


@app.route("/api/syllabus/ocr-extract", methods=["POST"])
@faculty_tools_required
def api_syllabus_section_ocr_extract():
    """
    Performs OCR / Vision extraction for a specific Course Syllabus Creator (Step 1)
    section (or `full_syllabus`) from an uploaded/clipboard-pasted image, PDF, or raw text.
    Delegates to `syllabus_parser.extract_syllabus_section_from_image_or_text` for
    multi-stage image preprocessing + layout-aware table/document extraction.
    """
    import base64
    from syllabus_parser import (
        SYLLABUS_OCR_SECTION_PROMPTS,
        extract_pdf_multipage_with_diagnostics,
        extract_syllabus_section_from_image_or_text,
        parse_syllabus_ocr_section,
    )

    payload = request.get_json(silent=True) if request.is_json else None
    image_bytes = None
    filename = ""
    if payload:
        section_key = str(payload.get("section_key") or "learning_plan").strip().lower()
        ocr_mode = str(payload.get("ocr_mode") or "default").strip().lower()
        explicit_req_key = str(payload.get("gemini_api_key") or "").strip()
        gemini_key = str(explicit_req_key or os.environ.get("GEMINI_API_KEY") or "").strip()
        raw_text_in = str(payload.get("raw_text") or "").strip()
        img_b64 = str(payload.get("image_base64") or "").strip()
        mime_type = str(payload.get("mime_type") or "image/png").strip()
        filename = str(payload.get("filename") or "").strip()
        program_code = str(payload.get("program_code") or "EE").strip() or "EE"
        if "," in img_b64 and img_b64.startswith("data:"):
            hdr, img_b64 = img_b64.split(",", 1)
            if ":" in hdr and ";" in hdr:
                mime_type = hdr.split(":", 1)[1].split(";", 1)[0]
    else:
        section_key = str(request.form.get("section_key") or "learning_plan").strip().lower()
        ocr_mode = str(request.form.get("ocr_mode") or "default").strip().lower()
        explicit_req_key = str(request.form.get("gemini_api_key") or "").strip()
        gemini_key = str(explicit_req_key or os.environ.get("GEMINI_API_KEY") or "").strip()
        raw_text_in = str(request.form.get("raw_text") or "").strip()
        program_code = str(request.form.get("program_code") or "EE").strip() or "EE"
        img_b64 = ""
        mime_type = "image/png"
        up_file = request.files.get("image") or request.files.get("file")
        if up_file and up_file.filename:
            filename = up_file.filename
            image_bytes = up_file.read()
            mime_type = up_file.mimetype or "image/png"

    if section_key not in SYLLABUS_OCR_SECTION_PROMPTS:
        return jsonify({"error": f"Unknown syllabus section '{section_key}'."}), 400

    # Handle PDF file uploads directly inside the OCR modal via hybrid multi-page PDF + OCR parser
    is_pdf = (
        (mime_type.lower() == "application/pdf")
        or filename.lower().endswith(".pdf")
        or (img_b64.startswith("JVBERi0"))
        or (image_bytes is not None and image_bytes[:5] == b"%PDF-")
    )
    if is_pdf and (image_bytes or img_b64):
        tmp_pdf = None
        try:
            pdf_raw = image_bytes if image_bytes else base64.b64decode(img_b64)
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                tf.write(pdf_raw)
                tmp_pdf = tf.name
            pdf_res = extract_pdf_multipage_with_diagnostics(
                tmp_pdf,
                section_key=section_key,
                ocr_mode=ocr_mode,
                gemini_api_key=gemini_key,
                explicit_gemini_key=explicit_req_key,
            )
            diagnostics = pdf_res.get("diagnostics") or {}
            if pdf_res.get("error") and ocr_mode.startswith("gemini"):
                return jsonify({
                    "success": False,
                    "section_key": section_key,
                    "error": pdf_res["error"],
                    "diagnostics": diagnostics,
                }), 502

            pdf_text = pdf_res.get("raw_text") or ""
            merged_tables = pdf_res.get("tables") or []
            eng_name = pdf_res.get("engine") or "pdf_native_layout"
            parsed = (
                parse_syllabus_ocr_section(section_key, pdf_text, merged_tables, program_code=program_code)
                if (pdf_text or merged_tables)
                else {}
            )

            resp_payload = {
                "success": True,
                "engine": eng_name,
                "section_key": section_key,
                "raw_text": pdf_text,
                "data": parsed,
                "diagnostics": diagnostics,
            }
            if pdf_res.get("model"):
                resp_payload["model"] = pdf_res["model"]
            if not pdf_text and not merged_tables:
                resp_payload["warning"] = (
                    "No readable text detected in this PDF. You can paste text in the Raw Text box "
                    "or select a specialized Vision model under Advanced."
                )
            return jsonify(resp_payload), 200
        except Exception as exc:
            return jsonify({
                "success": False,
                "section_key": section_key,
                "error": f"Could not extract syllabus PDF: {exc}",
            }), 400
        finally:
            if tmp_pdf and os.path.exists(tmp_pdf):
                try:
                    os.unlink(tmp_pdf)
                except OSError:
                    pass

    result, status_code = extract_syllabus_section_from_image_or_text(
        section_key=section_key,
        image_bytes=image_bytes,
        image_base64=img_b64,
        mime_type=mime_type,
        raw_text=raw_text_in,
        ocr_mode=ocr_mode,
        gemini_api_key=gemini_key,
        explicit_gemini_key=explicit_req_key,
        program_code=program_code,
    )
    return jsonify(result), status_code


def _is_college_exec_or_admin(user: Dict[str, Any]) -> bool:
    if not user:
        return False
    if str(user.get("role") or "").strip().lower() == "admin":
        return True
    wf = {str(r).strip().lower() for r in (user.get("workflow_roles") or [])}
    return bool({"admin", "dean", "associate_dean"} & wf)


def _norm_program_codes(codes: Any) -> Set[str]:
    if isinstance(codes, str):
        codes = [codes]
    return {str(c).strip().upper() for c in (codes or []) if str(c).strip()}


@app.route("/api/admin/faculty-list", methods=["GET"])
def api_admin_faculty_list():
    user = current_user()
    if not user or not auth.can_manage_advisers(user):
        return _apply_no_store_headers(jsonify({"error": "Admin, Dean, Associate Dean, or Program Head access required."})), 403
    from auth import _load_users
    users = _load_users()
    is_ph_only = not _is_college_exec_or_admin(user)
    caller_progs = _norm_program_codes(user.get("program_codes"))
    rows = []
    for uname, u in users.items():
        if uname.startswith("committee_") or uname.startswith("programhead_"):
            continue
        t_role = str(u.get("role") or "faculty").strip().lower()
        t_wf_raw = u.get("workflow_roles") or []
        t_wf = {str(r).strip().lower() for r in t_wf_raw}
        t_progs = _norm_program_codes(u.get("program_codes") or ["EE"])
        if is_ph_only:
            if t_role == "admin" or ({"admin", "dean", "associate_dean", "qa_head", "staff"} & t_wf):
                continue
            if "*" not in caller_progs and not (caller_progs & t_progs):
                continue
        is_adv = bool(u.get("is_enrollment_adviser")) or ("enrollment_adviser" in t_wf)
        rows.append({
            "username": uname,
            "full_name": u.get("full_name") or uname,
            "role": u.get("role") or "faculty",
            "position_title": u.get("position_title") or "Faculty Member",
            "workflow_roles": t_wf_raw,
            "program_codes": u.get("program_codes") or ["EE"],
            "college": u.get("college") or "COLLEGE OF ENGINEERING",
            "is_enrollment_adviser": is_adv,
        })
    rows.sort(key=lambda x: x["full_name"])
    return _apply_no_store_headers(jsonify({"faculty": rows}))


@app.route("/api/admin/users/<username>/update-role", methods=["POST"])
def api_admin_update_user_role(username):
    user = current_user()
    if not user or not auth.can_manage_advisers(user):
        return _apply_no_store_headers(jsonify({"error": "Admin, Dean, Associate Dean, or Program Head access required."})), 403
    if app.config.get("WTF_CSRF_ENABLED", True):
        json_peek = request.get_json(silent=True)
        sent_csrf = (
            request.headers.get("X-CSRF-Token")
            or request.headers.get("X-CSRFToken")
            or request.form.get("_csrf")
            or (json_peek.get("_csrf") if isinstance(json_peek, dict) else None)
        )
        if sent_csrf is not None and not auth._is_csrf_valid():
            return _apply_no_store_headers(jsonify({"error": "Invalid or missing security token. Please reload the page and try again."})), 403

    from auth import _load_users, _save_users, _lock
    data = request.get_json(silent=True) or {}
    is_ph_only = not _is_college_exec_or_admin(user)
    caller_progs = _norm_program_codes(user.get("program_codes"))

    roles = data.get("roles")
    if not roles and data.get("designation"):
        roles = [data.get("designation")]
    prog_codes = data.get("program_codes")
    if not prog_codes and data.get("program_code"):
        prog_codes = [data.get("program_code")]
    custom_title = (data.get("position_title") or "").strip()
    is_admin_flag = bool(data.get("is_admin")) or ("admin" in [str(r).strip().lower() for r in (roles or [])])

    has_adv_key = "is_enrollment_adviser" in data
    raw_adv = data.get("is_enrollment_adviser")
    if isinstance(raw_adv, str):
        adv_flag = raw_adv.strip().lower() in ("1", "true", "yes", "on")
    else:
        adv_flag = bool(raw_adv)

    protected_roles = {"admin", "dean", "associate_dean", "qa_head", "program_head", "staff"}

    with _lock:
        all_users = _load_users()
        uname = auth.LEGACY_USERNAME_ALIASES.get(username, username)
        if uname not in all_users:
            return _apply_no_store_headers(jsonify({"error": f"Faculty account '{username}' not found."})), 404
        target = all_users[uname]
        existing_role = str(target.get("role") or "faculty").strip().lower()
        existing_wf_list = list(target.get("workflow_roles") or [])
        existing_wf = {str(r).strip().lower() for r in existing_wf_list}
        existing_progs = _norm_program_codes(target.get("program_codes") or ["EE"])

        if is_ph_only:
            if existing_role in ("admin", "staff") or (protected_roles - {"program_head"}) & existing_wf:
                return _apply_no_store_headers(jsonify({"error": "Forbidden: Program Heads cannot modify privileged or cross-unit accounts."})), 403
            if "*" not in caller_progs and not (caller_progs & existing_progs):
                return _apply_no_store_headers(jsonify({"error": "Forbidden: Target faculty member is outside your assigned degree program(s)."})), 403
            if bool(data.get("is_admin")):
                return _apply_no_store_headers(jsonify({"error": "Forbidden: Program Heads cannot grant Administrator privileges."})), 403
            if roles is not None:
                req_wf = {str(r).strip().lower() for r in roles if str(r).strip()}
                if (req_wf & protected_roles) != (existing_wf & protected_roles):
                    return _apply_no_store_headers(jsonify({"error": "Forbidden: Program Heads may only toggle the Enrollment Adviser role."})), 403
                desired_adv = adv_flag if has_adv_key else ("enrollment_adviser" in req_wf)
            else:
                desired_adv = adv_flag if has_adv_key else (bool(target.get("is_enrollment_adviser")) or ("enrollment_adviser" in existing_wf))

            final_roles = [str(r).strip().lower() for r in existing_wf_list if str(r).strip().lower() != "enrollment_adviser"]
            if desired_adv:
                final_roles.append("enrollment_adviser")

            if prog_codes is not None:
                req_progs = _norm_program_codes(prog_codes)
                if not req_progs:
                    return _apply_no_store_headers(jsonify({"error": "At least one assigned degree program is required."})), 400
                if "*" not in caller_progs and ("*" in req_progs or not req_progs.issubset(caller_progs)):
                    return _apply_no_store_headers(jsonify({"error": "Forbidden: Program Heads may only assign degree programs within their own scope."})), 403
                final_progs = sorted(req_progs)
            else:
                final_progs = list(target.get("program_codes") or sorted(caller_progs) or ["EE"])

            final_title = target.get("position_title") or ""
            is_admin_flag = False
        else:
            final_roles = [str(r).strip().lower() for r in (roles or existing_wf_list) if str(r).strip()]
            desired_adv = adv_flag if has_adv_key else ("enrollment_adviser" in final_roles)
            if desired_adv and "enrollment_adviser" not in final_roles:
                final_roles.append("enrollment_adviser")
            elif has_adv_key and not adv_flag:
                final_roles = [r for r in final_roles if r != "enrollment_adviser"]
            final_progs = prog_codes
            final_title = custom_title

        auth.apply_roles_to_user_dict(target, final_roles, final_progs, final_title, is_admin_flag)
        target["is_enrollment_adviser"] = bool(desired_adv)

        _save_users(all_users)

    return _apply_no_store_headers(jsonify({
        "success": True,
        "message": f"Successfully updated role for {target.get('full_name') or uname} to {target.get('position_title')}.",
        "user": {
            "username": uname,
            "full_name": target.get("full_name"),
            "role": target.get("role"),
            "position_title": target.get("position_title"),
            "workflow_roles": target.get("workflow_roles"),
            "program_codes": target.get("program_codes"),
            "is_enrollment_adviser": bool(target.get("is_enrollment_adviser")),
        }
    }))

def _calculate_single_student_performance(st, categories, clos, meta, ttable, passing_pct, course_id=None):
    """
    Computes performance metrics, CLO competency grades, and item breakdown for a single student.
    """
    st_scores = st.get("scores") or {}
    st_clo_scores = st.get("clo_scores") or st.get("scores") or {}

    grading_type = str(meta.get("grading_system_type") or "two_term").lower()
    mid_wt = float(meta.get("midterm_weight") if meta.get("midterm_weight") is not None else 50.0)
    fin_wt = float(meta.get("finals_weight") if meta.get("finals_weight") is not None else 50.0)
    prj_wt = float(meta.get("project_weight") if meta.get("project_weight") is not None else 0.0)
    lec_wt = float(meta.get("lecture_weight") if meta.get("lecture_weight") is not None else 75.0)
    lab_wt = float(meta.get("lab_weight") if meta.get("lab_weight") is not None else 25.0)

    term_scores = {"Midterm": {"earned_wt": 0.0, "total_wt": 0.0}, "Finals": {"earned_wt": 0.0, "total_wt": 0.0}, "Major Assessment": {"earned_wt": 0.0, "total_wt": 0.0}}
    cats_data = []
    clo_points_earned = {co.get("co_id", "").upper(): 0.0 for co in clos}
    clo_points_possible = {co.get("co_id", "").upper(): 0.0 for co in clos}
    item_pcts = {}
    item_raw_scores = {}

    for cat in categories:
        term = cat.get("term", "Midterm")
        if term not in term_scores:
            term_scores[term] = {"earned_wt": 0.0, "total_wt": 0.0}
        a_type = (cat.get("assessment_type") or "SA").upper()
        cat_wt = float(cat.get("weight_pct") or 0.0)
        is_summative = (a_type in ("SA", "SUMMATIVE") or (a_type not in ("FA", "FORMATIVE") and cat_wt > 0))
        a_code = (cat.get("assessment_code") or ("SA1" if is_summative else "FA1")).upper()
        items = cat.get("items") or []
        n_items = max(1, len(items))
        def_item_wt = cat_wt / n_items if is_summative else 0.0

        items_breakdown = []
        for it in items:
            item_id = it.get("item_id", "")
            name = it.get("name") or item_id
            pts_map = it.get("clo_points") or {}
            raw_clos = it.get("co_id") or it.get("aligned_clos") or []
            if isinstance(raw_clos, str):
                aligned_clos = [c.strip().upper() for c in raw_clos.replace(";", ",").split(",") if c.strip()]
            else:
                aligned_clos = [str(c).strip().upper() for c in raw_clos if str(c).strip()]

            it_wt = float(it.get("weight_pct") or 0.0) if is_summative else 0.0
            if it_wt <= 0 and is_summative:
                it_wt = def_item_wt

            tot_max = sum(float(pts_map.get(c, 0.0)) for c in aligned_clos) if pts_map else float(it.get("max_score") or 30.0)
            if tot_max <= 0:
                tot_max = float(it.get("max_score") or 30.0)

            st_raw = 0.0
            has_clo_entry = False
            for c in aligned_clos:
                c_key = f"{item_id}__{c}"
                if c_key in st_clo_scores and st_clo_scores[c_key] is not None and str(st_clo_scores[c_key]).strip() != "":
                    st_raw += float(st_clo_scores[c_key] or 0.0)
                    has_clo_entry = True
                    clo_points_earned[c] = clo_points_earned.get(c, 0.0) + float(st_clo_scores[c_key] or 0.0)
                c_max = float(pts_map.get(c, 0.0)) if pts_map else (tot_max / max(1, len(aligned_clos)))
                clo_points_possible[c] = clo_points_possible.get(c, 0.0) + c_max

            has_direct_entry = False
            if not has_clo_entry and item_id in st_scores and st_scores[item_id] is not None and str(st_scores[item_id]).strip() != "":
                has_direct_entry = True
                st_raw = float(st_scores[item_id] or 0.0)
            is_recorded = bool(has_clo_entry or has_direct_entry)

            pct = (st_raw / tot_max * 100.0) if tot_max > 0 else 0.0
            item_pcts[item_id] = round(pct, 1)
            item_raw_scores[item_id] = round(st_raw, 1)

            if is_summative and tot_max > 0:
                is_standalone_project = (term == "Major Assessment" or (cat.get("major_scope") == "independent" and cat.get("is_major_assessment")))
                is_separate_project = (grading_type in ("term_project", "lecture_major") and is_standalone_project)
                if not is_separate_project:
                    term_scores[term]["earned_wt"] += (st_raw / tot_max) * it_wt
                    term_scores[term]["total_wt"] += it_wt

            # Check assessment score acknowledgment
            ack_map = st.get("assessment_acknowledgments") or {}
            item_ack = ack_map.get(item_id) or {}
            is_acked = bool(item_ack.get("acknowledged"))
            acked_at = item_ack.get("acknowledged_at") or ""
            sig_data = item_ack.get("signature_data") or ""
            if not is_acked or not sig_data:
                try:
                    from student_store import _load_students, _normalize_id
                    all_s = _load_students()
                    st_norm = _normalize_id(st.get("student_id") or "")
                    s_prof = all_s.get(st_norm) or {}
                    s_acks = (s_prof.get("assessment_acknowledgments") or {}).get(course_id) or {}
                    if item_id in s_acks and s_acks[item_id].get("acknowledged"):
                        is_acked = True
                        if not acked_at:
                            acked_at = s_acks[item_id].get("acknowledged_at") or ""
                        if not sig_data:
                            sig_data = s_acks[item_id].get("signature_data") or ""
                    if not sig_data:
                        sig_data = s_prof.get("signature_data") or ""
                except Exception:
                    pass

            items_breakdown.append({
                "item_id": item_id,
                "name": name,
                "max_score": round(tot_max, 1),
                "is_recorded": is_recorded,
                "student_score": round(st_raw, 1),
                "percentage": round(pct, 1),
                "weight_pct": round(it_wt, 1) if a_type == "SA" else 0.0,
                "aligned_clos": aligned_clos,
                "acknowledged": is_acked,
                "acknowledged_at": acked_at,
                "signature_data": sig_data,
            })

        cat_weighted_ratio_sum = 0.0
        cat_weight_sum = 0.0
        for it in items_breakdown:
            it_max = float(it.get("max_score", 0.0) or 0.0)
            it_sc = float(it.get("student_score", 0.0) or 0.0)
            it_w = float(it.get("weight_pct", 0.0) or 0.0)
            if it_w <= 0:
                it_w = 1.0
            if it_max > 0:
                cat_weighted_ratio_sum += (it_sc / it_max) * it_w
                cat_weight_sum += it_w

        cat_grade_exact = ((cat_weighted_ratio_sum / cat_weight_sum) * 50.0 + 50.0) if cat_weight_sum > 0 else 50.0
        cat_grade = round(cat_grade_exact, 2)
        cats_data.append({
            "term": term,
            "category_name": cat.get("name") or "Assessment Category",
            "assessment_type": a_type,
            "assessment_code": a_code,
            "lec_lab": cat.get("lec_lab") or "Lecture",
            "is_major_assessment": bool(cat.get("is_major_assessment")),
            "_exact_grade": cat_grade_exact,
            "assessment_grade": cat_grade,
            "weight_pct": cat_wt,
            "items": items_breakdown,
        })

    mg_exact, fg_exact, afg_exact = compute_afg_from_components(term_scores, cats_data, meta)
    for c_entry in cats_data:
        c_entry.pop("_exact_grade", None)
    mg = round(mg_exact, 2)
    fg = round(fg_exact, 2)
    afg = round(afg_exact, 2)
    afg_rounded, final_gp, passed = transmute_from_afg(afg_exact, ttable=ttable, passing_pct=passing_pct)
    special_status = normalize_student_special_status(st)
    if special_status == "INC":
        final_gp = "INC"
        passed = False
        perf_status = "INCOMPLETE"
    elif special_status == "DRP":
        final_gp = "DRP"
        passed = False
        perf_status = "DROPPED"
    else:
        perf_status = "PASSED" if passed else "FAILED"

    clo_summary = []
    clo_grades_map = {}
    for co in clos:
        cid = co.get("co_id", "").upper()
        matching_cols = []
        for cat in categories:
            a_type = (cat.get("assessment_type") or "SA").upper()
            cat_wt = float(cat.get("weight_pct") or 0.0)
            is_summative = (a_type in ("SA", "SUMMATIVE") or (a_type not in ("FA", "FORMATIVE") and cat_wt > 0))
            items = cat.get("items") or []
            n_items = max(1, len(items))
            def_item_wt = cat_wt / n_items if is_summative else 0.0
            for it in items:
                it_id = it.get("item_id", "")
                pts_map = it.get("clo_points") or {}
                raw_clos = it.get("co_id") or it.get("aligned_clos") or []
                if isinstance(raw_clos, str):
                    aligned = [c.strip().upper() for c in raw_clos.replace(";", ",").split(",") if c.strip()]
                else:
                    aligned = [str(c).strip().upper() for c in raw_clos if str(c).strip()]

                if cid in aligned:
                    tot_max = sum(float(pts_map.get(c, 0.0)) for c in aligned) if pts_map else float(it.get("max_score") or 30.0)
                    if tot_max <= 0:
                        tot_max = float(it.get("max_score") or 30.0)
                    clo_max = float(pts_map.get(cid, 0.0)) if pts_map else (tot_max / max(1, len(aligned)))
                    if clo_max <= 0:
                        clo_max = tot_max / max(1, len(aligned))

                    it_wt = float(it.get("weight_pct") or 0.0) if is_summative else 0.0
                    if it_wt <= 0 and is_summative:
                        it_wt = def_item_wt

                    c_key = f"{it_id}__{cid}"
                    if c_key in st_clo_scores:
                        st_sc = float(st_clo_scores[c_key] or 0.0)
                    else:
                        m_num = re.search(r"(\d+)$", cid)
                        legacy_key = f"{it_id}_{m_num.group(1)}" if m_num else None
                        if legacy_key and legacy_key in st_clo_scores:
                            st_sc = float(st_clo_scores[legacy_key] or 0.0)
                        elif it_id in st_scores:
                            st_sc = float(st_scores[it_id] or 0.0) * (clo_max / tot_max if tot_max > 0 else 1.0)
                        else:
                            st_sc = 0.0
                    matching_cols.append({
                        "a_type": "SA" if is_summative else "FA",
                        "weight": it_wt,
                        "score": st_sc,
                        "max_score": clo_max,
                    })

        sa_matching = [m for m in matching_cols if m["a_type"] == "SA"]
        calc_matching = sa_matching if sa_matching else matching_cols
        clo_num = sum((m["score"] / m["max_score"]) * m["weight"] for m in calc_matching if m["max_score"] > 0)
        clo_den = sum(m["weight"] for m in calc_matching)
        final_clo_grade = round((clo_num / clo_den * 50.0 + 50.0), 2) if clo_den > 0 else 50.0

        target = float(co.get("target_score_pct") or 75.0)
        is_competent = final_clo_grade >= target
        p_earned = clo_points_earned.get(cid, 0.0)
        p_poss = clo_points_possible.get(cid, 0.0)

        clo_grades_map[cid] = final_clo_grade
        clo_summary.append({
            "co_id": cid,
            "description": co.get("description", ""),
            "final_clo_grade": final_clo_grade,
            "target_score_pct": target,
            "is_competent": is_competent,
            "status_label": "Competent" if is_competent else "Developing",
            "points_earned": round(p_earned, 1),
            "points_possible": round(p_poss, 1),
        })

    return {
        "midterm_grade": mg,
        "finals_grade": fg,
        "average_final_grade": afg,
        "average_final_grade_rounded": afg_rounded,
        "afg_rounded": afg_rounded,
        "transmuted_grade": final_gp,
        "grade_status": special_status,
        "status": perf_status,
        "passed": passed,
        "clo_summary": clo_summary,
        "clo_grades": clo_grades_map,
        "categories": cats_data,
        "item_pcts": item_pcts,
        "item_raw_scores": item_raw_scores,
    }


def _compute_baseline_passing_recommendations(matched_st, categories, clos, meta, ttable, passing_pct, course_id):
    """
    Computes baseline scores on unrecorded summative assessments so the student
    knows how many points are needed to achieve a passing grade (AFG >= passing_pct / Grade 3.00).
    Assessments that already have a recorded score are automatically excluded from the recommendations.
    """
    st_scores = matched_st.get("scores") or {}
    st_clo_scores = matched_st.get("clo_scores") or {}

    unrecorded_items = []
    recorded_items = []

    for cat in categories:
        a_type = (cat.get("assessment_type") or "SA").upper()
        cat_wt = float(cat.get("weight_pct") or 0.0)
        is_summative = (a_type in ("SA", "SUMMATIVE") or (a_type not in ("FA", "FORMATIVE") and cat_wt > 0))
        if not is_summative:
            continue

        for it in (cat.get("items") or []):
            item_id = it.get("item_id", "")
            pts_map = it.get("clo_points") or {}
            raw_clos = it.get("co_id") or it.get("aligned_clos") or []
            if isinstance(raw_clos, str):
                aligned_clos = [c.strip().upper() for c in raw_clos.replace(";", ",").split(",") if c.strip()]
            else:
                aligned_clos = [str(c).strip().upper() for c in raw_clos if str(c).strip()]

            tot_max = sum(float(pts_map.get(c, 0.0)) for c in aligned_clos) if pts_map else float(it.get("max_score") or 30.0)
            if tot_max <= 0:
                tot_max = float(it.get("max_score") or 30.0)

            has_clo_entry = any(
                (f"{item_id}__{c}" in st_clo_scores and st_clo_scores[f"{item_id}__{c}"] is not None and str(st_clo_scores[f"{item_id}__{c}"]).strip() != "")
                for c in aligned_clos
            )
            has_direct_score = (
                item_id in st_scores and st_scores[item_id] is not None and str(st_scores[item_id]).strip() != ""
            )

            if has_clo_entry or has_direct_score:
                recorded_items.append({"item_id": item_id, "max_score": tot_max})
            else:
                unrecorded_items.append({"item_id": item_id, "max_score": tot_max, "term": cat.get("term") or "Midterm"})

    unrecorded_count = len(unrecorded_items)
    if unrecorded_count == 0:
        return {
            "unrecorded_count": 0,
            "passing_status": "all_recorded",
            "required_pct": None,
            "target_grade": passing_pct,
            "message": "All assessment activities have recorded grades.",
            "item_targets": {it["item_id"]: {"is_recorded": True, "target_score": None, "target_pct": None, "max_score": it["max_score"]} for it in recorded_items}
        }

    def _sim_afg(r_val):
        mock_st = copy.deepcopy(matched_st)
        mock_scores = dict(mock_st.get("scores") or {})
        mock_clo_scores = dict(mock_st.get("clo_scores") or {})
        for unrec in unrecorded_items:
            iid = unrec["item_id"]
            m_score = r_val * unrec["max_score"]
            mock_scores[iid] = m_score
            mock_clo_scores[iid] = m_score
        mock_st["scores"] = mock_scores
        mock_st["clo_scores"] = mock_clo_scores
        perf = _calculate_single_student_performance(mock_st, categories, clos, meta, ttable, passing_pct, course_id)
        return perf["average_final_grade"]

    afg_0 = _sim_afg(0.0)
    afg_1 = _sim_afg(1.0)

    if afg_0 >= passing_pct:
        status = "already_passed"
        r_req = 0.0
        r_pct = 0.0
        msg = f"Your recorded scores have already secured a passing mark for this course (AFG ≥ {passing_pct:.1f}%). 0 additional points needed to pass."
    elif afg_1 < passing_pct:
        status = "critical"
        r_req = 1.0
        r_pct = round(((passing_pct - afg_0) / max(0.01, afg_1 - afg_0)) * 100.0, 1)
        msg = f"Passing this course (AFG ≥ {passing_pct:.1f}%) requires maximum possible performance on all remaining unrecorded assessments. Please consult your instructor during consultation hours."
    else:
        status = "achievable"
        r_req = (passing_pct - afg_0) / max(0.001, (afg_1 - afg_0))
        r_req = max(0.0, min(1.0, r_req))
        r_pct = round(r_req * 100.0, 1)
        msg = f"To achieve a passing grade of {passing_pct:.1f}% (Grade 3.00), you need an average baseline score of {r_pct:.1f}% across your {unrecorded_count} unrecorded assessment(s)."

    item_targets = {}
    for it in recorded_items:
        item_targets[it["item_id"]] = {
            "is_recorded": True,
            "target_score": None,
            "target_pct": None,
            "max_score": it["max_score"]
        }

    for it in unrecorded_items:
        target_score = round(r_req * it["max_score"], 1)
        item_targets[it["item_id"]] = {
            "is_recorded": False,
            "target_score": target_score,
            "target_pct": r_pct,
            "max_score": it["max_score"]
        }

    return {
        "unrecorded_count": unrecorded_count,
        "passing_status": status,
        "required_pct": r_pct,
        "target_grade": passing_pct,
        "message": msg,
        "item_targets": item_targets
    }


@app.route("/api/student/courses/<course_id>/performance", methods=["GET"])
def api_student_course_performance(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401

    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    bp = doc.get("blueprint") or {}
    meta = bp.get("metadata") or {}
    students = bp.get("students") or []
    categories = bp.get("categories") or []
    clos = bp.get("course_outcomes") or bp.get("clos") or []

    passing_pct = float(meta.get("passing_percentage") or 75.0)
    from models import build_transmutation_table
    ttable = build_transmutation_table(passing_pct)

    req_sid = (request.args.get("student_id") or "").strip().lower()
    if req_sid and user.get("role") != "student":
        sid = req_sid
    else:
        sid = (user.get("student_id") or user.get("username") or "").strip().lower()

    sid_digits = re.sub(r"\D", "", sid)
    matched_st = None
    for st in students:
        curr_sid = str(st.get("student_id") or "").strip().lower()
        curr_digits = re.sub(r"\D", "", curr_sid)
        st_full = f"{st.get('last_name', '')}, {st.get('first_name', '')}".strip(", ").lower()
        st_name = str(st.get("name") or "").strip().lower()
        if (curr_sid and curr_sid == sid) or \
           (curr_digits and sid_digits and len(curr_digits) >= 4 and curr_digits == sid_digits) or \
           (user.get("full_name") and user["full_name"].lower() in (st_full, st_name)):
            matched_st = st
            break

    # If faculty/admin is previewing and not found, show first student or fallback
    if not matched_st and user.get("role") != "student" and students:
        matched_st = students[0]

    if not matched_st:
        matched_st = {
            "student_id": user.get("student_id") or user.get("username"),
            "name": user.get("full_name") or "Enrolled Student",
            "scores": {},
            "clo_scores": {},
        }

    # 1. Compute target student's individual performance
    matched_perf = _calculate_single_student_performance(matched_st, categories, clos, meta, ttable, passing_pct, course_id)

    # 2. Compute performance across all enrolled students in the class
    class_students = students if students else [matched_st]
    all_perf = []
    for s in class_students:
        p = _calculate_single_student_performance(s, categories, clos, meta, ttable, passing_pct, course_id)
        all_perf.append(p)

    n_st = len(all_perf)
    all_afg_list = [p["average_final_grade"] for p in all_perf]
    all_mg_list = [p["midterm_grade"] for p in all_perf]
    all_fg_list = [p["finals_grade"] for p in all_perf]

    raw_class_avg_afg = (sum(all_afg_list) / n_st) if n_st else matched_perf["average_final_grade"]
    class_avg_afg = round(raw_class_avg_afg, 2) if n_st else matched_perf["average_final_grade"]
    class_avg_midterm = round(sum(all_mg_list) / n_st, 2) if n_st else matched_perf["midterm_grade"]
    class_avg_finals = round(sum(all_fg_list) / n_st, 2) if n_st else matched_perf["finals_grade"]
    class_highest_afg = round(max(all_afg_list), 2) if all_afg_list else matched_perf["average_final_grade"]
    class_lowest_afg = round(min(all_afg_list), 2) if all_afg_list else matched_perf["average_final_grade"]
    pass_cnt = sum(1 for p in all_perf if p["passed"])
    class_passing_rate = round((pass_cnt / n_st * 100.0), 1) if n_st else 100.0

    class_avg_afg_rounded, class_avg_transmuted, _ = transmute_from_afg(
        raw_class_avg_afg, ttable=ttable, passing_pct=passing_pct
    )

    # CLO class averages
    class_clo_averages = {}
    for co in clos:
        cid = co.get("co_id", "").upper()
        c_vals = [p["clo_grades"].get(cid, 50.0) for p in all_perf]
        class_clo_averages[cid] = round(sum(c_vals) / len(c_vals), 2) if c_vals else 50.0

    # Assessment item class averages
    class_item_averages = {}
    for cat in categories:
        for it in (cat.get("items") or []):
            iid = it.get("item_id", "")
            p_vals = [p["item_pcts"].get(iid, 0.0) for p in all_perf]
            r_vals = [p["item_raw_scores"].get(iid, 0.0) for p in all_perf]
            class_item_averages[iid] = {
                "avg_percentage": round(sum(p_vals) / len(p_vals), 1) if p_vals else 0.0,
                "avg_score": round(sum(r_vals) / len(r_vals), 1) if r_vals else 0.0,
            }

    # 3. Student vs Class Comparison metrics
    afg_diff = round(matched_perf["average_final_grade"] - class_avg_afg, 1)
    mg_diff = round(matched_perf["midterm_grade"] - class_avg_midterm, 1)
    fg_diff = round(matched_perf["finals_grade"] - class_avg_finals, 1)

    sorted_afgs = sorted(all_afg_list, reverse=True)
    try:
        student_rank = sorted_afgs.index(matched_perf["average_final_grade"]) + 1
    except ValueError:
        student_rank = 1

    percentile = round((student_rank / max(1, n_st)) * 100.0, 1)

    if afg_diff >= 2.0:
        standing_label = "Above Class Average"
    elif afg_diff <= -2.0:
        standing_label = "Below Class Average"
    else:
        standing_label = "At Class Average"

    # Merge benchmark into CLO summary
    for c_entry in matched_perf["clo_summary"]:
        cid = c_entry["co_id"]
        c_avg = class_clo_averages.get(cid, 50.0)
        c_diff = round(c_entry["final_clo_grade"] - c_avg, 2)
        c_entry["class_avg_grade"] = c_avg
        c_entry["variance_vs_avg"] = c_diff
        c_entry["is_above_avg"] = (c_diff >= 0)

    # Merge benchmark into categories / items breakdown
    for cat_entry in matched_perf["categories"]:
        for it_entry in cat_entry.get("items", []):
            iid = it_entry["item_id"]
            c_stats = class_item_averages.get(iid, {"avg_percentage": 0.0, "avg_score": 0.0})
            it_diff = round(it_entry["percentage"] - c_stats["avg_percentage"], 1)
            it_entry["class_avg_percentage"] = c_stats["avg_percentage"]
            it_entry["class_avg_score"] = c_stats["avg_score"]
            it_entry["variance_vs_avg"] = it_diff
            it_entry["is_above_avg"] = (it_diff >= 0)

    # 3b. Compute baseline passing recommendations for unrecorded assessments
    passing_recommendation = _compute_baseline_passing_recommendations(
        matched_st, categories, clos, meta, ttable, passing_pct, course_id
    )
    item_targets = passing_recommendation.get("item_targets", {})
    for cat_entry in matched_perf["categories"]:
        for it_entry in cat_entry.get("items", []):
            iid = it_entry.get("item_id")
            rec_target = item_targets.get(iid)
            if rec_target:
                it_entry["is_recorded"] = rec_target.get("is_recorded", it_entry.get("is_recorded", False))
                it_entry["target_score"] = rec_target.get("target_score")
                it_entry["target_pct"] = rec_target.get("target_pct")
            else:
                it_entry["target_score"] = None
                it_entry["target_pct"] = None

    # 4. Enrolled courses list for fast switching between courses in dashboard
    all_enrolled_courses = []
    try:
        import student_store
        st_courses_data = student_store.find_courses_for_student(matched_st.get("student_id") or sid)
        seen_cids = set()
        for group_key in ("pending", "acknowledged", "in_review"):
            for sc in st_courses_data.get(group_key, []):
                cid_key = sc.get("course_id")
                if cid_key and cid_key not in seen_cids:
                    seen_cids.add(cid_key)
                    all_enrolled_courses.append({
                        "course_id": cid_key,
                        "course_code": sc.get("course_code"),
                        "course_title": sc.get("course_title"),
                        "section": sc.get("section"),
                        "semester_ay": sc.get("semester_ay"),
                        "is_current": (cid_key == course_id)
                    })
    except Exception:
        pass

    # 4b. Per-Course Exit Survey & Final Grade Visibility Gate
    unrecorded_count = int(passing_recommendation.get("unrecorded_count", 0))
    total_sa_items = sum(
        len(c.get("items") or [])
        for c in categories
        if (c.get("assessment_type") or "SA").upper() in ("SA", "SUMMATIVE")
        or ((c.get("assessment_type") or "SA").upper() not in ("FA", "FORMATIVE") and float(c.get("weight_pct") or 0.0) > 0)
    )
    cr_approved = ((doc.get("class_record_workflow") or {}).get("status") == "approved")
    all_assessments_finalized = bool((total_sa_items > 0 and unrecorded_count == 0) or cr_approved)

    matched_sid = str(matched_st.get("student_id") or user.get("student_id") or user.get("username") or "").strip()
    survey_rec = None
    try:
        import db_persistence
        survey_rec = db_persistence.get_student_survey_response_db(matched_sid, course_id)
    except Exception:
        survey_rec = None

    survey_completed = bool(survey_rec and survey_rec.get("is_completed"))
    is_student_caller = (str(user.get("role") or "").strip().lower() == "student")
    gate = syllabus_workflow.evaluate_student_final_grade_gate(doc, matched_sid, survey_completed)
    approved_under_ack_bypass = bool(gate.get("approved_under_ack_bypass"))
    ack_signed = bool(gate.get("ack_signed"))
    missing_requirements = list(gate.get("missing_requirements") or [])

    if is_student_caller:
        final_grade_unlocked = bool(gate.get("final_grade_unlocked"))
        final_grade_locked = bool(gate.get("final_grade_locked"))
        lock_reason_code = gate.get("lock_reason_code")
        lock_reason_codes = list(gate.get("lock_reason_codes") or [])
    else:
        # Keep Faculty/Admin preview unrestricted
        final_grade_unlocked = True
        final_grade_locked = False
        lock_reason_code = None
        lock_reason_codes = []

    if final_grade_locked:
        need_ack = "BYPASS_ACK_SIGNATURE_REQUIRED" in lock_reason_codes
        need_survey = "COURSE_EXIT_SURVEY_REQUIRED" in lock_reason_codes
        if need_ack and need_survey:
            locked_status_label = "LOCKED_SURVEY_AND_ACK_REQUIRED"
            final_grade_lock_reason = "Complete Course Exit Survey & Sign FM-USeP-MID-07 to View Final Grade"
            locked_standing_label = "Survey & FM-USeP-MID-07 Required"
        elif need_ack:
            locked_status_label = "LOCKED_ACK_SIGNATURE_REQUIRED"
            final_grade_lock_reason = "Sign Course Syllabus Student Acknowledgment (FM-USeP-MID-07) to View Final Grade"
            locked_standing_label = "FM-USeP-MID-07 Signature Required"
        else:
            locked_status_label = "LOCKED_SURVEY_REQUIRED"
            final_grade_lock_reason = "Complete Course Exit Survey to View Final Grade"
            locked_standing_label = "Survey Required"
        legacy_lock_reason = "survey_required" if (need_survey and not need_ack) else (lock_reason_code or "survey_required")
    else:
        locked_status_label = None
        final_grade_lock_reason = None
        locked_standing_label = None
        legacy_lock_reason = None

    unlocked_remarks_label = (
        "INCOMPLETE"
        if matched_perf.get("grade_status") == "INC"
        else (
            "DROPPED"
            if matched_perf.get("grade_status") == "DRP"
            else ("PASSED" if matched_perf["passed"] else "IN PROGRESS / DEFICIENT")
        )
    )

    grades_payload = {
        "midterm_grade": matched_perf["midterm_grade"],
        "finals_grade": matched_perf["finals_grade"],
        "average_final_grade": matched_perf["average_final_grade"] if final_grade_unlocked else None,
        "average_final_grade_rounded": matched_perf["average_final_grade_rounded"] if final_grade_unlocked else None,
        "afg_rounded": matched_perf["afg_rounded"] if final_grade_unlocked else None,
        "transmuted_grade": matched_perf["transmuted_grade"] if final_grade_unlocked else None,
        "passed": matched_perf["passed"] if final_grade_unlocked else None,
        "remarks": unlocked_remarks_label if final_grade_unlocked else locked_standing_label,
        "status_label": unlocked_remarks_label if final_grade_unlocked else locked_status_label,
        "final_grade_locked": final_grade_locked,
        "final_grade_unlocked": final_grade_unlocked,
        "lock_reason_code": lock_reason_code,
        "lock_reason_codes": lock_reason_codes,
        "final_grade_lock_reason": final_grade_lock_reason,
        "passing_cutoff": passing_pct,
    }

    return _apply_no_store_headers(jsonify({
        "success": True,
        "final_grade_locked": final_grade_locked,
        "final_grade_unlocked": final_grade_unlocked,
        "lock_reason_code": lock_reason_code,
        "lock_reason_codes": lock_reason_codes,
        "missing_requirements": missing_requirements,
        "approved_under_ack_bypass": approved_under_ack_bypass,
        "ack_signed": ack_signed,
        "student": {
            "student_id": matched_st.get("student_id"),
            "name": matched_st.get("name") or (f"{matched_st.get('last_name')}, {matched_st.get('first_name')}".strip(", ") if (matched_st.get('last_name') or matched_st.get('first_name')) else (matched_st.get('student_id') or "Student")),
            "program_year": matched_st.get("program_year") or meta.get("section") or "",
        },
        "course": {
            "course_id": course_id,
            "course_code": doc.get("course_code") or meta.get("course_code"),
            "course_title": doc.get("course_title") or meta.get("course_title"),
            "credit_units": doc.get("credit_units") or meta.get("credit_units"),
            "section": doc.get("section") or meta.get("section"),
            "semester_ay": doc.get("semester_ay") or meta.get("semester_ay"),
            "faculty_name": doc.get("faculty_name") or meta.get("faculty_name"),
            "consultation_hours": meta.get("consultation_hours") or "Monday-Friday 8:00 AM - 5:00 PM",
            "schedule": meta.get("schedule") or "TBA",
        },
        "all_enrolled_courses": all_enrolled_courses,
        "grade_visibility": {
            "all_assessments_finalized": all_assessments_finalized,
            "unrecorded_count": unrecorded_count,
            "total_sa_items": total_sa_items,
            "survey_completed": survey_completed,
            "survey_submitted_at": survey_rec.get("submitted_at") if survey_rec else None,
            "final_grade_locked": final_grade_locked,
            "final_grade_unlocked": final_grade_unlocked,
            "lock_reason": legacy_lock_reason,
            "lock_reason_code": lock_reason_code,
            "lock_reason_codes": lock_reason_codes,
            "missing_requirements": missing_requirements,
            "approved_under_ack_bypass": approved_under_ack_bypass,
            "ack_signed": ack_signed,
            "final_grade_lock_reason": final_grade_lock_reason,
        },
        "grades": grades_payload,
        "class_average": {
            "midterm_grade": class_avg_midterm,
            "finals_grade": class_avg_finals,
            "average_final_grade": class_avg_afg,
            "class_avg_midterm": class_avg_midterm,
            "class_avg_finals": class_avg_finals,
            "class_avg_afg": class_avg_afg,
            "class_avg_afg_rounded": class_avg_afg_rounded,
            "transmuted_grade": class_avg_transmuted,
            "class_avg_transmuted": class_avg_transmuted,
            "highest_afg": class_highest_afg,
            "lowest_afg": class_lowest_afg,
            "passing_rate": class_passing_rate,
            "total_students": n_st,
            "passing_cutoff": passing_pct,
        },
        "class_statistics": {
            "midterm_grade": class_avg_midterm,
            "finals_grade": class_avg_finals,
            "average_final_grade": class_avg_afg,
            "class_avg_midterm": class_avg_midterm,
            "class_avg_finals": class_avg_finals,
            "class_avg_afg": class_avg_afg,
            "class_avg_afg_rounded": class_avg_afg_rounded,
            "transmuted_grade": class_avg_transmuted,
            "class_avg_transmuted": class_avg_transmuted,
            "highest_afg": class_highest_afg,
            "lowest_afg": class_lowest_afg,
            "passing_rate": class_passing_rate,
            "total_students": n_st,
            "passing_cutoff": passing_pct,
        },
        "comparison": {
            "afg_diff": afg_diff if final_grade_unlocked else None,
            "average_final_grade": None if not final_grade_unlocked else matched_perf["average_final_grade"],
            "average_final_grade_rounded": None if not final_grade_unlocked else matched_perf["average_final_grade_rounded"],
            "afg_rounded": None if not final_grade_unlocked else matched_perf["afg_rounded"],
            "transmuted_grade": None if not final_grade_unlocked else matched_perf["transmuted_grade"],
            "passed": None if not final_grade_unlocked else matched_perf["passed"],
            "remarks": None if final_grade_unlocked else locked_standing_label,
            "midterm_diff": mg_diff,
            "finals_diff": fg_diff,
            "rank": student_rank if final_grade_unlocked else None,
            "total_students": n_st,
            "percentile": percentile if final_grade_unlocked else None,
            "standing_label": standing_label if final_grade_unlocked else locked_standing_label,
            "is_above_average": (afg_diff >= 0) if final_grade_unlocked else None,
        },
        "clo_attainment": matched_perf["clo_summary"],
        "categories": matched_perf["categories"],
        "passing_recommendation": passing_recommendation,
    }))


EXIT_SURVEY_GENERAL_QUESTIONS = [
    {
        "key": "syllabus_clarity",
        "label": "Syllabus & CLO Clarity",
        "cqi_anchor_key": "instructional_delivery_pacing",
        "cqi_category": "Category I: Instructional Delivery & Pacing",
        "prompt": "The syllabus clearly communicated Course Learning Outcomes (CLOs), grading policies, and requirements.",
        "required": True,
    },
    {
        "key": "teaching_delivery",
        "label": "Instructional Delivery & Weekly Pacing",
        "cqi_anchor_key": "instructional_delivery_pacing",
        "cqi_category": "Category I: Instructional Delivery & Pacing",
        "prompt": "Topic pacing followed the weekly delivery timeline effectively, and lectures/activities explained core concepts clearly.",
        "required": True,
    },
    {
        "key": "assessment_fairness",
        "label": "Assessment Fairness, Rubrics & TOS Alignment",
        "cqi_anchor_key": "assessment_tos_rubrics",
        "cqi_category": "Category II: Assessment Fairness, Rubrics & TOS Alignment",
        "prompt": "Formative tasks, summative exams, and measurement rubrics fairly and accurately measured the stated Course Learning Outcomes.",
        "required": True,
    },
    {
        "key": "resources_facilities",
        "label": "Learning Resources, Lab Equipment & Facilities",
        "cqi_anchor_key": "learning_resources_labs",
        "cqi_category": "Category III: Learning Resources, Lab Equipment & Facilities",
        "prompt": "References, instructional manuals, software tools, laboratory equipment, and lab hours were adequate for this course.",
        "required": False,
    },
    {
        "key": "feedback_consultation",
        "label": "Feedback, Transparency & Consultation Support",
        "cqi_anchor_key": "student_support_consultation",
        "cqi_category": "Category IV: Feedback & Student Support",
        "prompt": "Timely assessment feedback, transparent grading, and faculty consultation helped address learning difficulties.",
        "required": True,
    },
]


@app.route("/api/student/courses/<course_id>/exit-survey", methods=["GET", "POST"])
def api_student_course_exit_survey(course_id):
    """
    Dynamic per-course Student Exit Survey endpoint (CLOs pulled from course syllabus +
    CQI-anchored delivery/fairness/resource questions + diagnostic topic prompt).
    Persists submissions to SQLite `survey_responses` and unlocks Final Grade visibility.
    """
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401

    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    bp = doc.get("blueprint") or {}
    meta = bp.get("metadata") or {}
    clos_raw = bp.get("course_outcomes") or bp.get("clos") or []
    clos = [
        {
            "co_id": str(c.get("co_id") or f"CO{idx}").strip().upper(),
            "description": str(c.get("description") or "").strip(),
            "program_outcomes": str(c.get("program_outcomes") or "").strip(),
        }
        for idx, c in enumerate(clos_raw, 1)
    ]

    sid = str(user.get("student_id") or user.get("username") or "").strip()
    import db_persistence

    if request.method == "GET":
        existing = db_persistence.get_student_survey_response_db(sid, course_id)
        return jsonify({
            "success": True,
            "course": {
                "course_id": course_id,
                "course_code": doc.get("course_code") or meta.get("course_code") or "",
                "course_title": doc.get("course_title") or meta.get("course_title") or "",
                "section": doc.get("section") or meta.get("section") or "",
                "semester_ay": doc.get("semester_ay") or meta.get("semester_ay") or "",
                "faculty_name": doc.get("faculty_name") or meta.get("faculty_name") or "",
            },
            "clos": clos,
            "general_questions": EXIT_SURVEY_GENERAL_QUESTIONS,
            "response": existing,
            "is_completed": bool(existing and existing.get("is_completed")),
        })

    payload = request.get_json(silent=True) or {}
    raw_clo_ratings = payload.get("clo_ratings") or {}
    raw_gen_ratings = payload.get("general_ratings") or {}
    challenging_topics = str(payload.get("challenging_topics") or "").strip()
    comments = str(payload.get("comments") or "").strip()

    clo_ratings = {}
    for co in clos:
        cid = co["co_id"]
        val = raw_clo_ratings.get(cid)
        try:
            r_int = int(val)
        except (TypeError, ValueError):
            return jsonify({"error": f"Please select a rating (1 to 5) for {cid}."}), 400
        if not 1 <= r_int <= 5:
            return jsonify({"error": f"Rating for {cid} must be between 1 and 5."}), 400
        clo_ratings[cid] = r_int

    general_ratings = {}
    anchor_accum = {}
    for q in EXIT_SURVEY_GENERAL_QUESTIONS:
        qk = q["key"]
        val = raw_gen_ratings.get(qk)
        if val is None or val == "":
            if q.get("required", True):
                return jsonify({"error": f"Please rate '{q['label']}' (1 to 5)."}), 400
            continue
        try:
            r_int = int(val)
        except (TypeError, ValueError):
            return jsonify({"error": f"Please rate '{q['label']}' (1 to 5)."}), 400
        if not 1 <= r_int <= 5:
            return jsonify({"error": f"Rating for '{q['label']}' must be between 1 and 5."}), 400
        general_ratings[qk] = r_int
        anchor_accum.setdefault(q["cqi_anchor_key"], []).append(r_int)

    cqi_anchors = {
        ak: round(sum(vals) / len(vals), 2)
        for ak, vals in anchor_accum.items() if vals
    }

    saved = db_persistence.save_survey_response_db(
        student_id=sid,
        subject_id=course_id,
        course_code=doc.get("course_code") or meta.get("course_code") or "",
        clo_ratings=clo_ratings,
        general_ratings=general_ratings,
        comments=comments,
        cqi_anchors=cqi_anchors,
        challenging_topics=challenging_topics,
    )
    try:
        summary = db_persistence.get_course_survey_aggregates_db(course_id, clos)
        total_resp = int(summary.get("total_responses") or 0)
        removed_sids = {str(x).strip().lower() for x in (bp.get("removed_student_ids") or []) if str(x).strip()}
        enrolled_students = [
            s for s in (bp.get("students") or [])
            if isinstance(s, dict) and str(s.get("student_id") or "").strip().lower() not in removed_sids
        ]
        enrolled_count = len(enrolled_students)
        ccode = str(doc.get("course_code") or meta.get("course_code") or "Course")
        milestone_key = None
        milestone_title = ""
        milestone_msg = ""
        if enrolled_count > 0:
            for pct_target in (100, 80, 50):
                if total_resp * 100 >= enrolled_count * pct_target:
                    milestone_key = str(pct_target)
                    milestone_title = f"Exit Survey {pct_target}% Milestone: {ccode}"
                    milestone_msg = f"{total_resp}/{enrolled_count} enrolled students ({round((total_resp / enrolled_count) * 100, 1)}%) completed the Course Exit Survey for {ccode}."
                    break
        if milestone_key is None and total_resp >= 1:
            milestone_key = "first_response"
            milestone_title = f"First Exit Survey Response: {ccode}"
            milestone_msg = (
                f"First Course Exit Survey response received for {ccode} ({total_resp}/{enrolled_count} enrolled)."
                if enrolled_count > 0
                else f"First Course Exit Survey response received for {ccode}."
            )
        if milestone_key:
            authors = user_notifications.resolve_course_author_usernames(doc)
            user_notifications.notify_users(
                authors,
                event_type="exit_survey_milestone",
                title=milestone_title,
                message=milestone_msg,
                target_ribbon="syllabus",
                target_tab="tab-cqi",
                actor_username=sid,
                actor_name=user.get("full_name") or sid,
                dedupe_key=f"exit_milestone_{course_id}_{milestone_key}",
                doc=doc,
            )
    except Exception:
        pass
    return jsonify({
        "success": True,
        "survey": saved,
        "is_completed": True,
        "message": "Thank you! Your Course Exit Survey has been recorded.",
    })


@app.route("/api/courses/<course_id>/exit-survey-summary", methods=["GET"])
@faculty_tools_required
def api_course_exit_survey_summary(course_id):
    """Returns aggregated Course Exit Survey metrics & anonymized feedback for CQI / CLO analysis."""
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404
    bp = doc.get("blueprint") or {}
    clos = bp.get("course_outcomes") or bp.get("clos") or []
    import db_persistence
    summary = db_persistence.get_course_survey_aggregates_db(course_id, clos)
    return jsonify({
        "success": True,
        "course_id": course_id,
        "general_questions": EXIT_SURVEY_GENERAL_QUESTIONS,
        **summary,
    })


# =========================================================================
# STEP 8 CQI PLAN AUTO-SYNTHESIS & PROGRAM HEAD SUBMISSION / REVISIT WORKFLOW
# =========================================================================

@app.route("/api/courses/<course_id>/cqi/plan", methods=["GET"])
@faculty_tools_required
def api_get_course_cqi_plan(course_id):
    """Returns 3-source consolidated data and saved Step 8 CQI Plan submission status."""
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404
    import cqi_engine
    import db_persistence

    three_source = cqi_engine.collect_three_source_cqi_data(doc)
    plan_row = db_persistence.get_cqi_plan_db(course_id)
    if plan_row:
        plan_row["revisit_status"] = cqi_engine.evaluate_revisit_status(plan_row, courses_store.list_all_workflow_courses())

    bp_cqi = (doc.get("blueprint") or {}).get("cqi_plan") or {}
    return jsonify({
        "success": True,
        "course_id": course_id,
        "three_source_summary": three_source,
        "cdio_iga_gaps": three_source.get("cdio_iga_gaps") or [],
        "cqi_plan_record": plan_row,
        "blueprint_cqi": bp_cqi,
    })


@app.route("/api/courses/<course_id>/cqi/synthesize", methods=["POST"])
@faculty_tools_required
def api_synthesize_course_cqi_plan(course_id):
    """
    Auto-generates and synthesizes Step 8 CQI Plan fields by correlating Step 4 Class Record,
    Step 7 MID-10 CLO Attainment, and Student Course Exit Survey responses.
    """
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    payload = request.get_json(silent=True) or {}
    use_ai = bool(payload.get("use_ai"))
    gemini_key = str(payload.get("gemini_api_key") or "").strip()

    import cqi_engine
    import db_persistence

    draft = cqi_engine.synthesize_cqi_plan(doc, use_ai=use_ai, gemini_api_key=gemini_key)
    bp = doc.setdefault("blueprint", {})
    cqi_obj = bp.setdefault("cqi_plan", {})
    for field in ("key_strengths", "areas_for_improvement", "gap_analysis", "root_causes", "action_plan", "action_items", "action_plans_by_clo", "target_kpis", "indicators", "targeted_clos", "revisit_date", "revisit_term"):
        cqi_obj[field] = draft.get(field)

    existing = db_persistence.get_cqi_plan_db(course_id)
    user = current_user() or {}
    meta = bp.get("metadata") or {}
    plan_rec = db_persistence.save_cqi_plan_db({
        "course_id": course_id,
        "course_code": doc.get("course_code") or meta.get("course_code") or "",
        "course_title": doc.get("course_title") or meta.get("course_title") or "",
        "section": doc.get("section") or meta.get("section") or "",
        "program_code": doc.get("program_code") or meta.get("program_code") or "EE",
        "semester_ay": doc.get("semester_ay") or meta.get("semester_ay") or "",
        "faculty_username": doc.get("owner") or user.get("username") or "faculty",
        "faculty_name": doc.get("faculty_name") or meta.get("faculty_name") or user.get("full_name") or "",
        "targeted_clos": draft.get("targeted_clos") or [],
        "synthesis": {
            "engine": draft.get("engine"),
            "clo_correlations": draft["three_source_summary"]["clo_correlations"],
            "bottleneck_items": draft["three_source_summary"]["bottleneck_items"],
            "survey_total_responses": draft["three_source_summary"]["exit_survey"].get("total_responses", 0),
            "survey_overall_rating": draft["three_source_summary"]["exit_survey"].get("overall_avg_rating"),
        },
        "key_strengths": draft["key_strengths"],
        "areas_for_improvement": draft["areas_for_improvement"],
        "gap_analysis": draft["gap_analysis"],
        "root_causes": draft["root_causes"],
        "action_plan": draft["action_plan"],
        "target_kpis": draft["target_kpis"],
        "indicators": draft["indicators"],
        "status": existing["status"] if existing else "draft",
        "revisit_date": existing["revisit_date"] if (existing and existing.get("revisit_date")) else draft["revisit_date"],
        "revisit_term": existing["revisit_term"] if (existing and existing.get("revisit_term")) else draft["revisit_term"],
        "revisit_status": existing["revisit_status"] if existing else "Upcoming",
    })
    courses_store.save_course_doc(doc)
    ev_idx = _safe_course_assessment_evidence_index(doc)

    return jsonify({
        "success": True,
        "engine": draft["engine"],
        "cqi_plan": cqi_obj,
        "cqi_plan_record": plan_rec,
        "cdio_iga_gaps": draft.get("cdio_iga_gaps") or [],
        "three_source_summary": draft["three_source_summary"],
        "evidence_index": ev_idx,
        "assessment_evidence": ev_idx,
    })


@app.route("/api/courses/<course_id>/cqi/submit", methods=["POST"])
@faculty_tools_required
def api_submit_course_cqi_plan(course_id):
    """
    Submits a completed Step 8 CQI Plan to the Program Head, setting status='submitted',
    calculating the Mandatory Revisit Date (1 Year post-submission / Next AY Same Semester),
    and surfacing it inside Requests for Approval -> Submitted CQI Plans.
    """
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404

    payload = request.get_json(silent=True) or {}
    user = current_user() or {}
    bp = doc.setdefault("blueprint", {})
    meta = bp.get("metadata") or {}
    cqi_obj = bp.setdefault("cqi_plan", {})

    for fld in ("key_strengths", "areas_for_improvement", "gap_analysis", "root_causes", "action_plan", "target_kpis"):
        if fld in payload:
            cqi_obj[fld] = str(payload.get(fld) or "").strip()
    if isinstance(payload.get("indicators"), list):
        cqi_obj["indicators"] = payload["indicators"]

    import cqi_engine
    import db_persistence

    three_source = cqi_engine.collect_three_source_cqi_data(doc)
    now_dt = time_utils.now_manila()
    now_ts = now_dt.isoformat(timespec="seconds")
    sem_ay = doc.get("semester_ay") or meta.get("semester_ay") or ""
    default_revisit_date, revisit_term = cqi_engine.compute_cqi_revisit_schedule(sem_ay, now_dt)
    revisit_date = str(payload.get("revisit_date") or "").strip() or default_revisit_date

    targeted_clos = payload.get("targeted_clos") or [
        c["co_id"] for c in (three_source["unmet_clos"] or three_source["borderline_clos"])
    ] or [c["co_id"] for c in three_source["clo_correlations"]]

    cqi_obj["status"] = "submitted"
    cqi_obj["submitted_at"] = now_ts
    cqi_obj["revisit_date"] = revisit_date
    cqi_obj["revisit_term"] = revisit_term
    cqi_obj["revisit_status"] = "Upcoming"
    cqi_obj["targeted_clos"] = targeted_clos

    plan_rec = db_persistence.save_cqi_plan_db({
        "course_id": course_id,
        "course_code": doc.get("course_code") or meta.get("course_code") or "",
        "course_title": doc.get("course_title") or meta.get("course_title") or "",
        "section": doc.get("section") or meta.get("section") or "",
        "program_code": doc.get("program_code") or meta.get("program_code") or "EE",
        "semester_ay": sem_ay,
        "faculty_username": doc.get("owner") or user.get("username") or "faculty",
        "faculty_name": doc.get("faculty_name") or meta.get("faculty_name") or user.get("full_name") or "",
        "targeted_clos": targeted_clos,
        "synthesis": {
            "clo_correlations": three_source["clo_correlations"],
            "bottleneck_items": three_source["bottleneck_items"],
            "survey_total_responses": three_source["exit_survey"].get("total_responses", 0),
            "survey_overall_rating": three_source["exit_survey"].get("overall_avg_rating"),
        },
        "key_strengths": cqi_obj.get("key_strengths") or "",
        "areas_for_improvement": cqi_obj.get("areas_for_improvement") or "",
        "gap_analysis": cqi_obj.get("gap_analysis") or "",
        "root_causes": cqi_obj.get("root_causes") or "",
        "action_plan": cqi_obj.get("action_plan") or "",
        "target_kpis": cqi_obj.get("target_kpis") or "",
        "indicators": cqi_obj.get("indicators") or [],
        "status": "submitted",
        "submitted_at": now_ts,
        "revisit_date": revisit_date,
        "revisit_term": revisit_term,
        "revisit_status": "Upcoming",
    })
    courses_store.save_course_doc(doc)

    try:
        ccode = str(doc.get("course_code") or meta.get("course_code") or "Course")
        fac_name = user.get("full_name") or user.get("username") or "Faculty"
        oversight = user_notifications.resolve_oversight_usernames(
            doc,
            roles=("program_head", "qa_head", "dean", "associate_dean"),
            program_code=plan_rec.get("program_code"),
        )
        user_notifications.notify_users(
            oversight,
            event_type="cqi_submitted",
            title=f"CQI Plan Submitted: {ccode}",
            message=f"{fac_name} submitted Step 9 CQI Plan for {ccode} (Revisit scheduled: {revisit_date}).",
            target_ribbon="approvals",
            target_tab="tab-approvals",
            actor_username=user.get("username") or "",
            actor_name=fac_name,
            doc=doc,
            exclude_actor=True,
        )
    except Exception:
        pass

    return jsonify({
        "success": True,
        "message": f"CQI Plan submitted to Program Head! Mandatory Revisit scheduled for {revisit_date} ({revisit_term}).",
        "cqi_plan_record": plan_rec,
    })


def _can_review_cqi_plans(user: Optional[Dict[str, Any]]) -> bool:
    if not user:
        return False
    role = str(user.get("role") or "").strip().lower()
    wf_roles = {str(r).strip().lower() for r in (user.get("workflow_roles") or [])}
    return role == "admin" or bool(wf_roles.intersection({"program_head", "qa_head", "dean", "associate_dean"}))


@app.route("/api/workflow/cqi-plans", methods=["GET"])
def api_get_submitted_cqi_plans():
    """
    Returns Submitted CQI Plans segregated by Academic Year & Semester for the Program Head /
    Oversight Portal ('Submitted CQI Plans' sub-ribbon) and Faculty tracking.
    """
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    if user.get("role") == "student":
        return jsonify({"error": "Forbidden"}), 403

    import cqi_engine
    import db_persistence

    all_plans = db_persistence.list_cqi_plans_db(include_drafts=False)
    all_courses = courses_store.list_all_workflow_courses()
    can_view_all = is_authorized_oversight_user(user)
    can_review = _can_review_cqi_plans(user)

    wf_roles = {str(r).strip().lower() for r in (user.get("workflow_roles") or [])}
    is_college_wide = (
        user.get("role") in ("admin", "staff")
        or bool(wf_roles.intersection({"dean", "associate_dean", "qa_head", "staff"}))
    )
    user_progs = {str(p).strip().upper() for p in (user.get("program_codes") or []) if str(p).strip()}
    uname_low = str(user.get("username") or "").strip().lower()

    visible_plans = []
    for pl in all_plans:
        p_code = str(pl.get("program_code") or "EE").strip().upper()
        if p_code.startswith("BS") and len(p_code) > 2:
            p_code = p_code[2:]
        if not can_view_all:
            if str(pl.get("faculty_username") or "").strip().lower() != uname_low:
                continue
        elif not is_college_wide and user_progs and "*" not in user_progs:
            if p_code not in user_progs:
                continue
        pl["revisit_status"] = cqi_engine.evaluate_revisit_status(pl, all_courses)
        visible_plans.append(pl)

    # Group per Semester / Academic Year
    sem_rank = {"1st Semester": 1, "2nd Semester": 2, "3rd Trimester": 3, "Summer / Midyear": 4}
    groups_map: Dict[str, List[Dict[str, Any]]] = {}
    for pl in visible_plans:
        sem_raw = str(pl.get("semester_ay") or "Unassigned Term").strip()
        _, _, grp_lbl = courses_store.parse_semester_ay(sem_raw)
        key_lbl = sem_raw or grp_lbl
        groups_map.setdefault(key_lbl, []).append(pl)

    def _term_sort_key(item):
        lbl = item[0]
        sy, sem, _ = courses_store.parse_semester_ay(lbl)
        m_yr = re.search(r"(\d{4})", sy)
        yr = int(m_yr.group(1)) if m_yr else 0
        return (-yr, sem_rank.get(sem, 9), lbl)

    groups = [
        {"semester_ay": lbl, "plans": plist, "count": len(plist)}
        for lbl, plist in sorted(groups_map.items(), key=_term_sort_key)
    ]

    return jsonify({
        "success": True,
        "can_review": can_review,
        "can_view_all": can_view_all,
        "total_count": len(visible_plans),
        "plans": visible_plans,
        "groups": groups,
    })


@app.route("/api/workflow/cqi-plans/<course_id>/review", methods=["POST"])
def api_review_submitted_cqi_plan(course_id):
    """Program Head / QA Head / Dean action: Approve & Schedule Revisit, Verify/Close Revisit, Return, or Update Revisit Date."""
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    if not _can_review_cqi_plans(user):
        return jsonify({"error": "Forbidden: Only Program Heads, QA Head, Associate Dean, Dean, or Admin can review CQI Plans."}), 403

    payload = request.get_json(silent=True) or {}
    action = str(payload.get("action") or "approve").strip().lower()
    remarks = str(payload.get("remarks") or "").strip()
    revisit_date = str(payload.get("revisit_date") or "").strip() or None

    status_map = {
        "approve": ("approved_scheduled", "Upcoming"),
        "close": ("verified", "Closed/Verified"),
        "verify": ("verified", "Closed/Verified"),
        "return": ("returned", "Upcoming"),
    }
    if action in status_map:
        new_status, new_rev_status = status_map[action]
    elif action == "update_revisit":
        import db_persistence
        cur_row = db_persistence.get_cqi_plan_db(course_id)
        if not cur_row:
            return jsonify({"error": "Submitted CQI Plan not found."}), 404
        new_status = cur_row["status"]
        new_rev_status = str(payload.get("revisit_status") or cur_row.get("revisit_status") or "Upcoming")
    else:
        return jsonify({"error": f"Unknown CQI review action '{action}'."}), 400

    import cqi_engine
    import db_persistence

    updated = db_persistence.update_cqi_plan_review_db(
        course_id=course_id,
        status=new_status,
        reviewed_by=user.get("username") or "",
        reviewed_by_name=user.get("full_name") or user.get("username") or "",
        remarks=remarks,
        revisit_date=revisit_date,
        revisit_status=new_rev_status,
    )
    if not updated:
        return jsonify({"error": f"CQI Plan for course '{course_id}' not found."}), 404

    updated["revisit_status"] = cqi_engine.evaluate_revisit_status(updated, courses_store.list_all_workflow_courses())

    # Sync back onto course blueprint.cqi_plan
    doc = courses_store.find_course(course_id)
    if doc:
        bp = doc.setdefault("blueprint", {})
        bp_cqi = bp.setdefault("cqi_plan", {})
        bp_cqi["status"] = updated["status"]
        bp_cqi["revisit_date"] = updated["revisit_date"]
        bp_cqi["revisit_term"] = updated["revisit_term"]
        bp_cqi["revisit_status"] = updated["revisit_status"]
        bp_cqi["program_head_remarks"] = updated["program_head_remarks"]
        bp_cqi["reviewed_by_name"] = updated["reviewed_by_name"]
        courses_store.save_course_doc(doc)

    try:
        ccode = str(updated.get("course_code") or (doc.get("course_code") if doc else "") or "Course")
        rev_name = user.get("full_name") or user.get("username") or "Reviewer"
        recipients = user_notifications.resolve_course_author_usernames(doc) if doc else []
        if updated.get("faculty_username"):
            recipients.append(updated["faculty_username"])
        action_labels = {
            "approve": "Approved & Scheduled",
            "close": "Verified & Closed",
            "verify": "Verified & Closed",
            "return": "Returned for Revision",
            "update_revisit": "Revisit Schedule Updated",
        }
        act_lbl = action_labels.get(action, updated.get("status") or "Reviewed")
        user_notifications.notify_users(
            recipients,
            event_type=f"cqi_{action}",
            title=f"CQI Plan {act_lbl}: {ccode}",
            message=f"{rev_name} updated CQI Plan for {ccode} ({act_lbl}). Remarks: {remarks or 'None.'}",
            course_id=course_id,
            course_code=ccode,
            course_title=updated.get("course_title") or "",
            target_ribbon="syllabus",
            target_tab="tab-cqi",
            actor_username=user.get("username") or "",
            actor_name=rev_name,
            doc=doc,
        )
    except Exception:
        pass

    archived_cycle = None
    if action in ("approve", "close", "verify") and doc:
        archived_cycle = cqi_archive.maybe_archive_completed_cycle(doc, cqi_plan=updated)
        if archived_cycle:
            _notify_cqi_cycle_archived(archived_cycle, doc=doc, actor=user)

    return jsonify({
        "success": True,
        "cqi_plan_record": updated,
        "archived_cqi_cycle": archived_cycle,
        "message": f"CQI Plan updated ({updated['status']}) — Revisit Date: {updated.get('revisit_date')}.",
    })


def _notify_cqi_cycle_archived(
    archived_cycle: Dict[str, Any],
    doc: Optional[Dict[str, Any]] = None,
    actor: Optional[Dict[str, Any]] = None,
) -> None:
    """Notifies course authors and reviewers once when a completed CQI cycle is archived."""
    try:
        aid = str(archived_cycle.get("archive_id") or "").strip()
        cid = str(archived_cycle.get("course_id") or "").strip()
        ccode = str(archived_cycle.get("course_code") or "Course").strip()
        ctitle = str(archived_cycle.get("course_title") or "").strip()
        prog = str(archived_cycle.get("program") or "EE").strip()
        due_date = str(archived_cycle.get("revisit_due_date") or "").strip()

        recipients: List[Any] = []
        if archived_cycle.get("faculty_username"):
            recipients.append(archived_cycle["faculty_username"])
        if isinstance(doc, dict):
            recipients.extend(user_notifications.resolve_course_author_usernames(doc))
        recipients.extend(
            user_notifications.resolve_oversight_usernames(
                doc=doc,
                roles=("program_head", "qa_head"),
                program_code=prog,
            )
        )
        if isinstance(actor, dict) and actor.get("username"):
            recipients.append(actor["username"])

        actor_uname = str((actor or {}).get("username") or "").strip()
        actor_name = str((actor or {}).get("full_name") or actor_uname or "System").strip()
        user_notifications.notify_users(
            recipients,
            event_type="cqi_cycle_archived",
            title=f"CQI Cycle Archived: {ccode}",
            message=(
                f"Both CLO Assessment Report and CQI Plan are approved for {ccode}. "
                f"Baseline metrics archived; 1-Year Revisit scheduled for {due_date}."
            ),
            course_id=cid,
            course_code=ccode,
            course_title=ctitle,
            target_ribbon="syllabus",
            target_tab="tab-cqi",
            actor_username=actor_uname,
            actor_name=actor_name,
            dedupe_key=f"cqi_cycle_archived_{aid}",
            doc=doc,
        )
    except Exception:
        pass


def _user_can_access_cqi_archive(
    user: Optional[Dict[str, Any]],
    archive_rec: Dict[str, Any],
    course_doc: Optional[Dict[str, Any]] = None,
    require_write: bool = False,
) -> bool:
    """Checks RBAC visibility/editability for an archived CQI cycle."""
    if not isinstance(user, dict) or not isinstance(archive_rec, dict):
        return False
    role = str(user.get("role") or "").strip().lower()
    if role == "student":
        return False
    wf_roles = {str(r).strip().lower() for r in (user.get("workflow_roles") or []) if str(r).strip()}
    if role:
        wf_roles.add(role)

    is_admin = (role == "admin")
    is_college_oversight = is_admin or bool(wf_roles.intersection({"qa_head", "associate_dean", "dean"}))
    if not require_write and "staff" in wf_roles:
        is_college_oversight = True
    if is_college_oversight:
        return True

    uname_low = str(user.get("username") or "").strip().lower()
    arch_fac_low = str(archive_rec.get("faculty_username") or "").strip().lower()
    if uname_low and arch_fac_low and uname_low == arch_fac_low:
        return True

    if isinstance(course_doc, dict):
        owner_low = str(course_doc.get("owner") or "").strip().lower()
        if uname_low and owner_low and uname_low == owner_low:
            return True
        authors = courses_store.get_doc_authors(course_doc)
        if any(str(a.get("username") or "").strip().lower() == uname_low for a in authors):
            return True

    if "program_head" in wf_roles:
        user_progs = {
            cqi_archive.normalize_program_code(p)
            for p in (user.get("program_codes") or [])
            if str(p).strip()
        }
        arch_prog = cqi_archive.normalize_program_code(archive_rec.get("program") or "EE")
        if not user_progs or "*" in user_progs or arch_prog in user_progs:
            return True

    return False


@app.route("/api/cqi/archives", methods=["GET"])
def api_get_cqi_archives():
    """Lists RBAC-scoped archived CQI cycles enriched with 1-year revisit due status."""
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    if str(user.get("role") or "").strip().lower() == "student":
        return jsonify({"error": "Forbidden"}), 403

    import db_persistence

    program_flt = request.args.get("program", "").strip()
    course_code_flt = request.args.get("course_code", "").strip()
    notify_raw = request.args.get("notify", "1").strip().lower()
    should_notify = notify_raw not in ("0", "false", "no")

    all_archives = db_persistence.list_archived_cqi_cycles_db(
        program=program_flt or None,
        course_code=course_code_flt or None,
    )
    all_courses = courses_store.list_all_workflow_courses()
    course_by_id = {
        str(c.get("id") or c.get("course_id") or "").strip(): c
        for c in all_courses
        if isinstance(c, dict)
    }

    visible: List[Dict[str, Any]] = []
    for arch in all_archives:
        cid = str(arch.get("course_id") or "").strip()
        if not _user_can_access_cqi_archive(user, arch, course_doc=course_by_id.get(cid), require_write=False):
            continue
        visible.append(cqi_archive.evaluate_archive_revisit_due(arch, all_courses=all_courses))

    if should_notify and visible:
        cqi_archive.dispatch_due_revisit_notifications(visible, all_courses)

    due_count = sum(1 for a in visible if a.get("is_revisit_due"))
    return jsonify({
        "success": True,
        "archives": visible,
        "total_count": len(visible),
        "due_count": due_count,
    })


@app.route("/api/courses/<course_id>/cqi/revisit-comparison", methods=["GET"])
def api_get_course_cqi_revisit_comparison(course_id):
    """Returns side-by-side Baseline vs. Current Offering CLO attainment & CQI action status."""
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    if str(user.get("role") or "").strip().lower() == "student":
        return jsonify({"error": "Forbidden"}), 403

    import db_persistence

    archive_id = request.args.get("archive_id", "").strip()
    current_doc = courses_store.find_course(course_id)

    arch: Optional[Dict[str, Any]] = None
    if archive_id:
        arch = db_persistence.get_archived_cqi_cycle_db(archive_id)
    if arch is None:
        arch = db_persistence.get_archived_cqi_cycle_by_course_db(course_id)
    if arch is None and isinstance(current_doc, dict):
        bp = current_doc.get("blueprint") if isinstance(current_doc.get("blueprint"), dict) else {}
        meta = bp.get("metadata") if isinstance(bp.get("metadata"), dict) else {}
        ccode = str(current_doc.get("course_code") or meta.get("course_code") or "").strip()
        if ccode:
            candidates = db_persistence.list_archived_cqi_cycles_db(course_code=ccode)
            if candidates:
                other = next((a for a in candidates if str(a.get("course_id") or "") != str(course_id)), None)
                arch = other or candidates[0]

    if not arch:
        return jsonify({"error": "No archived CQI cycle found for this course.", "has_archive": False}), 404

    archived_doc = courses_store.find_course(str(arch.get("course_id") or "")) if arch.get("course_id") else None
    if not (
        _user_can_access_cqi_archive(user, arch, course_doc=archived_doc or current_doc, require_write=False)
        or (current_doc and _user_can_access_cqi_archive(user, arch, course_doc=current_doc, require_write=False))
    ):
        return jsonify({"error": "Forbidden: you do not have access to this CQI archive."}), 403

    all_courses = courses_store.list_all_workflow_courses()
    eval_info = cqi_archive.evaluate_archive_revisit_due(arch, all_courses=all_courses)

    comparison_doc = current_doc
    if (
        (not current_doc or str(current_doc.get("id") or current_doc.get("course_id") or "") == str(arch.get("course_id") or ""))
        and eval_info.get("reoffering_course_id")
    ):
        reoffer_doc = courses_store.find_course(eval_info["reoffering_course_id"])
        if reoffer_doc:
            comparison_doc = reoffer_doc

    comp = cqi_archive.build_revisit_comparison(arch, current_course_doc=comparison_doc)
    return jsonify({
        "success": True,
        **comp,
        "is_revisit_due": eval_info["is_revisit_due"],
        "revisit_trigger_reason": eval_info["revisit_trigger_reason"],
        "days_until_due": eval_info["days_until_due"],
    })


@app.route("/api/cqi/archives/<archive_id>/revisit", methods=["PUT"])
def api_update_cqi_archive_revisit(archive_id):
    """Validates and saves 1-Year CQI revisit action implementation statuses & effectiveness summary."""
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    if str(user.get("role") or "").strip().lower() == "student":
        return jsonify({"error": "Forbidden"}), 403

    import db_persistence

    arch = db_persistence.get_archived_cqi_cycle_db(archive_id)
    if not arch:
        return jsonify({"error": f"Archived CQI cycle '{archive_id}' not found."}), 404

    course_doc = courses_store.find_course(str(arch.get("course_id") or "")) if arch.get("course_id") else None
    if not _user_can_access_cqi_archive(user, arch, course_doc=course_doc, require_write=True):
        return jsonify({"error": "Forbidden: you are not authorized to evaluate this CQI revisit."}), 403

    payload = request.get_json(silent=True) or {}
    existing_actions = copy.deepcopy(arch.get("recommended_actions") or [])
    actions_in = payload.get("recommended_actions")
    if actions_in is not None:
        if not isinstance(actions_in, list):
            return jsonify({"error": "recommended_actions must be a list."}), 400
        by_id = {str(a.get("action_id") or ""): a for a in existing_actions if isinstance(a, dict) and a.get("action_id")}
        merged_actions: List[Dict[str, Any]] = []
        seen_ids = set()
        for idx, item in enumerate(actions_in):
            if not isinstance(item, dict):
                return jsonify({"error": "Each recommended_actions entry must be an object."}), 400
            impl_status = str(item.get("implementation_status") or "Pending").strip()
            if impl_status not in cqi_archive.VALID_ACTION_IMPLEMENTATION_STATUSES:
                return jsonify({
                    "error": (
                        f"Invalid implementation_status '{impl_status}'. "
                        f"Allowed: {sorted(cqi_archive.VALID_ACTION_IMPLEMENTATION_STATUSES)}"
                    )
                }), 400
            aid = str(item.get("action_id") or f"act_{idx + 1}").strip()
            base_item = dict(by_id.get(aid) or (existing_actions[idx] if idx < len(existing_actions) else {}))
            base_item["action_id"] = aid
            if "clo_id" in item and not base_item.get("clo_id"):
                base_item["clo_id"] = str(item.get("clo_id") or "ALL").strip()
            if "planned_action" in item and not base_item.get("planned_action"):
                base_item["planned_action"] = str(item.get("planned_action") or "").strip()
            if "target_outcome" in item and not base_item.get("target_outcome"):
                base_item["target_outcome"] = str(item.get("target_outcome") or "").strip()
            base_item["implementation_status"] = impl_status
            if "effectiveness_notes" in item:
                base_item["effectiveness_notes"] = str(item.get("effectiveness_notes") or "").strip()
            else:
                base_item.setdefault("effectiveness_notes", "")
            seen_ids.add(aid)
            merged_actions.append(base_item)
        for ex in existing_actions:
            if isinstance(ex, dict) and str(ex.get("action_id") or "") not in seen_ids:
                merged_actions.append(ex)
    else:
        merged_actions = existing_actions

    overall_summary = (
        str(payload.get("overall_effectiveness_summary") or "").strip()
        if "overall_effectiveness_summary" in payload
        else str(arch.get("overall_effectiveness_summary") or "")
    )

    if "overall_revisit_status" in payload and payload.get("overall_revisit_status") is not None:
        overall_status = str(payload.get("overall_revisit_status") or "").strip()
        if overall_status not in cqi_archive.VALID_OVERALL_REVISIT_STATUSES:
            return jsonify({
                "error": (
                    f"Invalid overall_revisit_status '{overall_status}'. "
                    f"Allowed: {sorted(cqi_archive.VALID_OVERALL_REVISIT_STATUSES)}"
                )
            }), 400
    else:
        if merged_actions and all(a.get("implementation_status") != "Pending" for a in merged_actions):
            overall_status = "Completed"
        elif any(a.get("implementation_status") != "Pending" for a in merged_actions) or bool(overall_summary):
            overall_status = "In Progress"
        else:
            overall_status = str(arch.get("overall_revisit_status") or "Pending")

    now_ts = time_utils.now_iso()
    updated = db_persistence.update_archived_cqi_revisit_db(
        archive_id,
        {
            "recommended_actions": merged_actions,
            "overall_revisit_status": overall_status,
            "overall_effectiveness_summary": overall_summary,
            "revisit_evaluated_by": user.get("username") or "",
            "revisit_evaluated_at": now_ts,
        },
    )
    if not updated:
        return jsonify({"error": f"Archived CQI cycle '{archive_id}' not found."}), 404

    return jsonify({
        "success": True,
        "archive": updated,
        "message": "1-Year CQI Revisit evaluation saved.",
    })


@app.route("/api/courses/<course_id>/assessment-acknowledgments", methods=["GET"])
def api_get_course_assessment_acknowledgments(course_id):
    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404
    err = check_syllabus_approved_for_step(doc, 4)
    if err:
        return err

    bp = doc.get("blueprint") or {}
    students = bp.get("students") or []

    # Map student_id -> dict of item_id -> ack_data
    ack_data = {}
    for st in students:
        sid = str(st.get("student_id") or "").strip()
        if sid:
            ack_data[sid] = st.get("assessment_acknowledgments") or {}

    return jsonify({
        "success": True,
        "course_id": course_id,
        "acknowledgments": ack_data,
    })


@app.route("/api/student/courses/<course_id>/acknowledge-assessment", methods=["POST"])
def api_student_acknowledge_assessment(course_id):
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401

    data = request.get_json(silent=True) or {}
    item_id = str(data.get("item_id") or "").strip()
    if not item_id:
        return jsonify({"error": "Assessment item_id is required."}), 400

    doc = courses_store.find_course(course_id)
    if not doc:
        return jsonify({"error": f"Course '{course_id}' not found."}), 404
    err = check_syllabus_approved_for_step(doc, 4)
    if err:
        return err

    bp = doc.get("blueprint") or {}
    students = bp.get("students") or []

    sid = (user.get("student_id") or user.get("username") or "").strip().lower()
    sid_digits = re.sub(r"\D", "", sid)
    matched_st = None
    for st in students:
        curr_sid = str(st.get("student_id") or "").strip().lower()
        curr_digits = re.sub(r"\D", "", curr_sid)
        st_full = f"{st.get('last_name', '')}, {st.get('first_name', '')}".strip(", ").lower()
        st_name = str(st.get("name") or "").strip().lower()
        if (curr_sid and curr_sid == sid) or            (curr_digits and sid_digits and len(curr_digits) >= 4 and curr_digits == sid_digits) or            (user.get("full_name") and user["full_name"].lower() in (st_full, st_name)):
            matched_st = st
            break

    if not matched_st and user.get("role") != "student" and students:
        req_sid = (data.get("student_id") or "").strip().lower()
        if req_sid:
            for st in students:
                if str(st.get("student_id") or "").strip().lower() == req_sid:
                    matched_st = st
                    break
        if not matched_st:
            matched_st = students[0]

    if not matched_st:
        return jsonify({"error": "Enrolled student record not found in this course."}), 404

    now_str = time_utils.now_str("%Y-%m-%d %I:%M:%S %p")
    now_iso = time_utils.now_iso()

    sig_data = (data.get("signature_data") or "").strip()
    if not sig_data:
        sig_data = (user.get("signature_data") or "").strip()
    if not sig_data:
        try:
            from student_store import _load_students, _normalize_id
            all_s = _load_students()
            st_norm = _normalize_id(matched_st.get("student_id") or sid)
            sig_data = (all_s.get(st_norm) or {}).get("signature_data") or ""
        except Exception:
            pass

    if "assessment_acknowledgments" not in matched_st:
        matched_st["assessment_acknowledgments"] = {}

    matched_st["assessment_acknowledgments"][item_id] = {
        "acknowledged": True,
        "acknowledged_at": now_str,
        "acknowledged_iso": now_iso,
        "signature_data": sig_data,
        "student_id": matched_st.get("student_id"),
        "student_name": matched_st.get("name") or f"{matched_st.get('last_name', '')}, {matched_st.get('first_name', '')}".strip(", "),
        "statement": "Student accepted the score, received test paper, and acknowledged that the score is final and reconsideration will not be entertained."
    }

    courses_store.save_course_doc(doc)

    # Also mirror into student store if registered
    try:
        from student_store import _load_students, _save_students, _normalize_id
        all_s = _load_students()
        st_norm = _normalize_id(matched_st.get("student_id") or sid)
        if st_norm in all_s:
            s_obj = all_s[st_norm]
            if "assessment_acknowledgments" not in s_obj:
                s_obj["assessment_acknowledgments"] = {}
            if course_id not in s_obj["assessment_acknowledgments"]:
                s_obj["assessment_acknowledgments"][course_id] = {}
            s_obj["assessment_acknowledgments"][course_id][item_id] = {
                "acknowledged": True,
                "acknowledged_at": now_str,
                "signature_data": sig_data,
            }
            if sig_data and not s_obj.get("signature_data"):
                s_obj["signature_data"] = sig_data
            _save_students(all_s)
    except Exception:
        pass

    return jsonify({
        "success": True,
        "message": f"Score for {item_id} successfully acknowledged with affixed signature.",
        "item_id": item_id,
        "acknowledged_at": now_str,
        "signature_data": sig_data,
    })


# =========================================================================
# STUDENT ATTENDANCE (QR CHECK-IN, ANTI-PROXY __session LOCK, EXPORTS)
# =========================================================================

_ATTENDANCE_DEVICE_LOCK_MSG = (
    "Attendance has already been recorded on this device for this class session. "
    "Only one student attendance per device is permitted."
)


def _get_attendance_engine():
    import attendance_engine
    return attendance_engine


def _ensure_att_device_id() -> str:
    """Return existing or newly minted __session-bound anti-proxy device token."""
    dev_id = str(session.get("att_device_id") or "").strip()
    if not dev_id:
        dev_id = secrets.token_hex(16)
        session["att_device_id"] = dev_id
        session.modified = True
    return dev_id


def _att_device_lock_key(att_device_id: str) -> str:
    raw = str(att_device_id or "").strip()
    if not raw:
        return ""
    return "sess:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _att_fingerprint_lock_key(device_fingerprint: str) -> str:
    raw = str(device_fingerprint or "").strip()
    if not raw:
        return ""
    return "fp:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _compact_att_receipt(rec: Dict[str, Any]) -> Dict[str, Any]:
    """Keep only compact receipt metadata so __session stays well under 4 KB."""
    return {
        "student_id": str(rec.get("student_id") or "").strip(),
        "full_name": str(rec.get("full_name") or rec.get("name") or "").strip(),
        "status": str(rec.get("status") or "").strip(),
        "checked_in_display_pst": str(
            rec.get("checked_in_display_pst")
            or rec.get("checked_in_pst")
            or rec.get("checked_in_at_pst")
            or ""
        ).strip(),
        "verification_hash": str(rec.get("verification_hash") or "").strip(),
    }


def _store_session_att_receipt(session_token: str, receipt: Dict[str, Any]) -> None:
    """Store compact check-in receipt in Flask's __session cookie (max 10 recent tokens)."""
    tok = str(session_token or "").strip()
    if not tok or not isinstance(receipt, dict):
        return
    receipts = dict(session.get("att_receipts") or {})
    if tok in receipts:
        receipts.pop(tok, None)
    receipts[tok] = _compact_att_receipt(receipt)
    while len(receipts) > 10:
        oldest_key = next(iter(receipts))
        receipts.pop(oldest_key, None)
    session["att_receipts"] = receipts
    session.modified = True


def _lookup_session_record_by_student_id(session_rec: Dict[str, Any], student_id: str) -> Optional[Dict[str, Any]]:
    records = session_rec.get("records") or {}
    if not isinstance(records, dict):
        return None
    target = str(student_id or "").strip().lower()
    if not target:
        return None
    direct = records.get(target)
    if isinstance(direct, dict):
        return direct
    for k, rec in records.items():
        if str(k).strip().lower() == target and isinstance(rec, dict):
            return rec
        if isinstance(rec, dict) and str(rec.get("student_id") or "").strip().lower() == target:
            return rec
    return None


def _resolve_device_existing_receipt(
    session_rec: Dict[str, Any],
    session_token: str,
    att_device_id: str,
    device_fingerprint: str = "",
) -> Optional[Dict[str, Any]]:
    """Resolve an existing check-in receipt for this browser __session or device fingerprint."""
    cookie_receipt = (session.get("att_receipts") or {}).get(session_token)
    if isinstance(cookie_receipt, dict) and cookie_receipt.get("student_id"):
        full_rec = _lookup_session_record_by_student_id(session_rec, cookie_receipt.get("student_id", ""))
        return full_rec or cookie_receipt

    device_locks = session_rec.get("device_locks") or {}
    if isinstance(device_locks, dict):
        for lock_key in (
            _att_device_lock_key(att_device_id),
            _att_fingerprint_lock_key(device_fingerprint),
        ):
            if not lock_key or lock_key not in device_locks:
                continue
            lock_val = device_locks.get(lock_key)
            if isinstance(lock_val, dict):
                locked_sid = str(lock_val.get("student_id") or "").strip()
                full_rec = _lookup_session_record_by_student_id(session_rec, locked_sid)
                return full_rec or lock_val
            locked_sid = str(lock_val or "").strip()
            if locked_sid:
                full_rec = _lookup_session_record_by_student_id(session_rec, locked_sid)
                if full_rec:
                    return full_rec
                return {"student_id": locked_sid}
    return None


def _user_can_access_course_attendance(user: Optional[Dict[str, Any]], doc: Dict[str, Any]) -> bool:
    """Allow course owner/co-author, admin, review, or leadership oversight roles; block students."""
    if not user:
        return False
    role = (user.get("role") or "").strip().lower()
    if role == "student":
        return False
    if _user_can_edit_course(user, doc):
        return True
    if is_authorized_oversight_user(user):
        return True
    if (
        syllabus_workflow.user_can_act(user, doc)
        or class_record_workflow.user_can_sign_class_record(user, doc)
        or clo_report_workflow.user_can_review_clo_report(user, doc)
    ):
        return True
    w_roles = {str(r).strip().lower() for r in (user.get("workflow_roles") or []) if str(r).strip()}
    if w_roles.intersection({"review_committee", "committee_chair"}):
        return True
    return False


def _require_course_attendance_access(
    course_id: str,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], Optional[Tuple[Any, int]]]:
    user = current_user()
    if not user:
        return None, None, (jsonify({"error": "Authentication required."}), 401)
    if (user.get("role") or "").strip().lower() == "student":
        return user, None, (
            jsonify({"error": "Forbidden: Attendance management is restricted to Faculty and Academic Leadership."}),
            403,
        )
    doc = courses_store.find_course(course_id)
    if not doc:
        return user, None, (jsonify({"error": f"Course '{course_id}' not found."}), 404)
    if not _user_can_access_course_attendance(user, doc):
        return user, doc, (
            jsonify({"error": "Forbidden: you do not have access to this course's attendance."}),
            403,
        )
    return user, doc, None


def _attendance_course_info(doc: Dict[str, Any]) -> Dict[str, Any]:
    meta = (doc.get("blueprint") or {}).get("metadata") or {}
    return {
        "course_id": doc.get("course_id") or "",
        "course_code": str(meta.get("course_code") or doc.get("course_code") or "").strip(),
        "course_title": str(meta.get("course_title") or doc.get("course_title") or "").strip(),
        "section": str(meta.get("section") or doc.get("section") or "").strip(),
        "instructor_name": str(meta.get("instructor_name") or doc.get("instructor_name") or "").strip(),
        "semester_ay": str(meta.get("semester_ay") or doc.get("semester_ay") or "").strip(),
    }


def _attendance_public_session_info(sess: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "session_id": sess.get("session_id") or "",
        "session_token": sess.get("session_token") or "",
        "session_date": sess.get("session_date") or "",
        "session_type": sess.get("session_type") or "regular",
        "session_label": sess.get("session_label") or "",
        "no_class_reason": sess.get("no_class_reason") or "",
        "status": sess.get("status") or "active",
        "started_at": sess.get("started_at") or "",
        "started_at_display_pst": time_utils.format_pst(sess.get("started_at") or ""),
        "ended_at": sess.get("ended_at") or "",
        "present_cutoff_min": sess.get("present_cutoff_min", 15),
        "tardy_cutoff_min": sess.get("tardy_cutoff_min", 30),
    }


def _invoke_attendance_fn(fn, *args, canonical_kwargs: Dict[str, Any], alias_kwargs: Optional[Dict[str, Any]] = None):
    """Invoke an attendance_engine function safely across minor parameter-name variants."""
    try:
        sig = inspect.signature(fn)
        params = sig.parameters
        accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):
        accepts_var_kw = True
        params = {}

    if accepts_var_kw:
        return fn(*args, **canonical_kwargs)

    merged = dict(canonical_kwargs)
    if alias_kwargs:
        for k, v in alias_kwargs.items():
            if k not in merged:
                merged[k] = v
    filtered = {k: v for k, v in merged.items() if k in params}
    return fn(*args, **filtered)


def _persist_attendance_session_if_needed(db_persistence, sess: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(sess, dict):
        return sess
    sid = sess.get("session_id")
    if sid:
        existing = db_persistence.get_attendance_session_db(sid)
        if not existing or existing != sess:
            saved = db_persistence.save_attendance_session_db(sess)
            if isinstance(saved, dict):
                return saved
    return sess


@app.route("/api/courses/<course_id>/attendance", methods=["GET"])
def api_get_course_attendance(course_id):
    _user, doc, err = _require_course_attendance_access(course_id)
    if err:
        return err

    import db_persistence
    att_engine = _get_attendance_engine()
    sessions = db_persistence.list_attendance_sessions_db(course_id)
    base_url = request.url_root.rstrip("/")
    summary = att_engine.build_course_attendance_summary(doc, sessions, base_url=base_url)
    if isinstance(summary, dict):
        payload = dict(summary)
        if "attendance" not in payload:
            payload["attendance"] = summary
        payload.setdefault("success", True)
        return jsonify(payload), 200
    return jsonify({"success": True, "attendance": summary}), 200


@app.route("/api/courses/<course_id>/attendance/sessions", methods=["POST"])
def api_create_course_attendance_session(course_id):
    user, doc, err = _require_course_attendance_access(course_id)
    if err:
        return err

    data = request.get_json(silent=True) or {}
    session_type = str(data.get("session_type") or "regular").strip().lower()
    if session_type == "makeup":
        session_type = "make_up"
    if session_type not in ("regular", "make_up"):
        return jsonify({"error": "Invalid session_type. Must be 'regular' or 'make_up'."}), 400

    raw_present = data.get("present_cutoff_min", 15)
    raw_tardy = data.get("tardy_cutoff_min", 30)
    if isinstance(raw_present, bool) or isinstance(raw_tardy, bool):
        return jsonify({"error": "present_cutoff_min and tardy_cutoff_min must be valid integer minutes."}), 400
    try:
        present_cutoff_min = int(raw_present)
        tardy_cutoff_min = int(raw_tardy)
    except (TypeError, ValueError):
        return jsonify({"error": "present_cutoff_min and tardy_cutoff_min must be valid integer minutes."}), 400

    if present_cutoff_min < 1 or present_cutoff_min > 480:
        return jsonify({"error": "present_cutoff_min must be between 1 and 480 minutes."}), 400
    if tardy_cutoff_min < present_cutoff_min or tardy_cutoff_min > 480:
        return jsonify({"error": "tardy_cutoff_min must be >= present_cutoff_min and <= 480 minutes."}), 400

    session_date = str(data.get("session_date") or "").strip()
    if not session_date:
        session_date = time_utils.now_manila().strftime("%Y-%m-%d")
    else:
        try:
            datetime.strptime(session_date, "%Y-%m-%d")
        except ValueError:
            return jsonify({"error": "Invalid session_date format. Expected YYYY-MM-DD."}), 400

    start_time = str(data.get("start_time") or data.get("start_time_str") or "").strip()
    label = str(data.get("label") or data.get("session_label") or "").strip()
    close_previous = bool(data.get("close_previous", False))

    import db_persistence
    att_engine = _get_attendance_engine()

    if close_previous:
        for existing_sess in db_persistence.list_attendance_sessions_db(course_id):
            if existing_sess.get("status") == "active":
                closed = att_engine.finalize_session_absences(existing_sess, doc)
                _persist_attendance_session_if_needed(db_persistence, closed or existing_sess)

    sess = _invoke_attendance_fn(
        att_engine.create_qr_session,
        doc,
        user,
        canonical_kwargs={
            "session_date": session_date,
            "session_type": session_type,
            "present_cutoff_min": present_cutoff_min,
            "tardy_cutoff_min": tardy_cutoff_min,
            "start_time": start_time,
            "label": label,
        },
        alias_kwargs={
            "start_time_str": start_time,
            "session_label": label,
        },
    )
    sess = _persist_attendance_session_if_needed(db_persistence, sess)

    base_url = request.url_root.rstrip("/")
    tok = str((sess or {}).get("session_token") or "")
    checkin_url = f"{base_url}/attendance/check-in/{tok}" if tok else ""
    qr_svg = str((sess or {}).get("qr_svg") or "")
    if not qr_svg and checkin_url:
        try:
            import qr_codegen
            qr_svg = qr_codegen.generate_qr_svg(checkin_url)
        except Exception:
            qr_svg = ""

    sessions = db_persistence.list_attendance_sessions_db(course_id)
    summary = att_engine.build_course_attendance_summary(doc, sessions, base_url=base_url)
    if not qr_svg and isinstance(summary, dict):
        qr_svg = str(summary.get("active_qr_svg") or "")

    return jsonify({
        "success": True,
        "session": sess,
        "qr_svg": qr_svg,
        "checkin_url": checkin_url,
        "attendance": summary,
    }), 201


@app.route("/api/courses/<course_id>/attendance/no-class", methods=["POST"])
def api_mark_course_no_class(course_id):
    user, doc, err = _require_course_attendance_access(course_id)
    if err:
        return err

    data = request.get_json(silent=True) or {}
    session_date = str(data.get("session_date") or "").strip()
    if not session_date:
        session_date = time_utils.now_manila().strftime("%Y-%m-%d")
    else:
        try:
            datetime.strptime(session_date, "%Y-%m-%d")
        except ValueError:
            return jsonify({"error": "Invalid session_date format. Expected YYYY-MM-DD."}), 400

    reason = str(data.get("reason") or "Holiday").strip() or "Holiday"
    custom_note = str(data.get("custom_note") or "").strip()

    import db_persistence
    att_engine = _get_attendance_engine()
    sess = att_engine.create_no_class_session(
        doc,
        user,
        session_date,
        reason=reason,
        custom_note=custom_note,
    )
    sess = _persist_attendance_session_if_needed(db_persistence, sess)

    base_url = request.url_root.rstrip("/")
    sessions = db_persistence.list_attendance_sessions_db(course_id)
    summary = att_engine.build_course_attendance_summary(doc, sessions, base_url=base_url)
    return jsonify({
        "success": True,
        "session": sess,
        "attendance": summary,
    }), 200


@app.route("/api/courses/<course_id>/attendance/sessions/<session_id>/end", methods=["POST"])
def api_end_course_attendance_session(course_id, session_id):
    _user, doc, err = _require_course_attendance_access(course_id)
    if err:
        return err

    import db_persistence
    sess = db_persistence.get_attendance_session_db(session_id)
    if not sess or sess.get("course_id") != course_id:
        return jsonify({"error": f"Attendance session '{session_id}' not found for this course."}), 404
    if sess.get("status") == "no_class":
        return jsonify({"error": "Cannot end a No Class Conducted day as an attendance session."}), 400

    att_engine = _get_attendance_engine()
    updated_sess = att_engine.finalize_session_absences(sess, doc)
    updated_sess = _persist_attendance_session_if_needed(db_persistence, updated_sess or sess)

    base_url = request.url_root.rstrip("/")
    sessions = db_persistence.list_attendance_sessions_db(course_id)
    summary = att_engine.build_course_attendance_summary(doc, sessions, base_url=base_url)
    return jsonify({
        "success": True,
        "session": updated_sess,
        "attendance": summary,
    }), 200


@app.route("/api/courses/<course_id>/attendance/sessions/<session_id>/manual", methods=["PUT"])
def api_manual_update_attendance_record(course_id, session_id):
    user, doc, err = _require_course_attendance_access(course_id)
    if err:
        return err

    data = request.get_json(silent=True) or {}
    student_id = str(data.get("student_id") or "").strip()
    raw_status = str(data.get("status") or "").strip().lower()
    status_map = {"present": "Present", "tardy": "Tardy", "absent": "Absent"}
    if not student_id:
        return jsonify({"error": "student_id is required."}), 400
    if raw_status not in status_map:
        return jsonify({"error": "Invalid status. Must be 'Present', 'Tardy', or 'Absent'."}), 400

    import db_persistence
    sess = db_persistence.get_attendance_session_db(session_id)
    if not sess or sess.get("course_id") != course_id:
        return jsonify({"error": f"Attendance session '{session_id}' not found for this course."}), 404
    if sess.get("status") == "no_class":
        return jsonify({"error": "Cannot record student attendance on a No Class Conducted day."}), 400

    att_engine = _get_attendance_engine()
    enrolled = att_engine.lookup_enrolled_student(doc, student_id)
    if not enrolled:
        return jsonify({"error": f"Student ID '{student_id}' is not enrolled in this course."}), 404

    result = att_engine.set_manual_attendance_record(
        sess,
        doc,
        student_id,
        status_map[raw_status],
        user,
    )
    if isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], int):
        code, payload = result
        if code >= 400:
            return jsonify(payload), code
        updated_sess = payload.get("session") if isinstance(payload, dict) else sess
    else:
        updated_sess = result if isinstance(result, dict) else sess

    updated_sess = _persist_attendance_session_if_needed(db_persistence, updated_sess)
    base_url = request.url_root.rstrip("/")
    sessions = db_persistence.list_attendance_sessions_db(course_id)
    summary = att_engine.build_course_attendance_summary(doc, sessions, base_url=base_url)
    return jsonify({
        "success": True,
        "session": updated_sess,
        "attendance": summary,
    }), 200


@app.route("/api/courses/<course_id>/attendance/export.xlsx", methods=["GET"])
def api_export_course_attendance_xlsx(course_id):
    _user, doc, err = _require_course_attendance_access(course_id)
    if err:
        return err

    import db_persistence
    att_engine = _get_attendance_engine()
    sessions = db_persistence.list_attendance_sessions_db(course_id)
    xlsx_bytes = att_engine.export_attendance_excel_bytes(doc, sessions)
    c_info = _attendance_course_info(doc)
    safe_code = re.sub(r"[^A-Za-z0-9._-]+", "_", c_info["course_code"] or course_id).strip("_") or course_id
    filename = f"{safe_code}_Attendance_Report.xlsx"
    return send_file(
        io.BytesIO(xlsx_bytes),
        as_attachment=True,
        download_name=filename,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.route("/api/courses/<course_id>/attendance/export.pdf", methods=["GET"])
def api_export_course_attendance_pdf(course_id):
    _user, doc, err = _require_course_attendance_access(course_id)
    if err:
        return err

    import db_persistence
    att_engine = _get_attendance_engine()
    sessions = db_persistence.list_attendance_sessions_db(course_id)
    pdf_bytes = att_engine.export_attendance_pdf_bytes(doc, sessions)
    c_info = _attendance_course_info(doc)
    safe_code = re.sub(r"[^A-Za-z0-9._-]+", "_", c_info["course_code"] or course_id).strip("_") or course_id
    filename = f"{safe_code}_Attendance_Report.pdf"
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-cache, no-store, must-revalidate",
        },
    )


@app.route("/attendance/check-in/<session_token>", methods=["GET"])
def attendance_public_checkin_page(session_token):
    _ensure_att_device_id()
    auth.get_csrf_token()

    import db_persistence
    sess = db_persistence.get_attendance_session_by_token_db(session_token)
    doc = courses_store.find_course(sess["course_id"]) if (sess and sess.get("course_id")) else None
    if not sess or not doc:
        return (
            render_template(
                "attendance_checkin.html",
                session_token=session_token,
                session_info={},
                course_info={},
                window_info={},
                existing_receipt=None,
                invalid_session=True,
            ),
            404,
        )

    att_engine = _get_attendance_engine()
    att_device_id = _ensure_att_device_id()
    window_info = att_engine.evaluate_time_window(sess)
    existing_receipt = _resolve_device_existing_receipt(sess, session_token, att_device_id)
    return render_template(
        "attendance_checkin.html",
        session_token=session_token,
        session_info=_attendance_public_session_info(sess),
        course_info=_attendance_course_info(doc),
        window_info=window_info,
        existing_receipt=existing_receipt,
        invalid_session=False,
    )


@app.route("/api/attendance/public/<session_token>/lookup", methods=["POST"])
def api_attendance_public_lookup(session_token):
    import db_persistence
    sess = db_persistence.get_attendance_session_by_token_db(session_token)
    doc = courses_store.find_course(sess["course_id"]) if (sess and sess.get("course_id")) else None
    if not sess or not doc:
        return jsonify({"error": "Attendance session not found or link is invalid."}), 404

    data = request.get_json(silent=True) or {}
    student_id = str(data.get("student_id") or "").strip()
    device_fingerprint = str(data.get("device_fingerprint") or "").strip()
    if not student_id:
        return jsonify({"error": "Student ID number is required."}), 400

    att_device_id = _ensure_att_device_id()
    existing_receipt = _resolve_device_existing_receipt(
        sess,
        session_token,
        att_device_id,
        device_fingerprint=device_fingerprint,
    )
    if existing_receipt:
        locked_sid = str(existing_receipt.get("student_id") or "").strip().lower()
        if locked_sid and locked_sid != student_id.lower():
            return jsonify({
                "error": _ATTENDANCE_DEVICE_LOCK_MSG,
                "code": "device_already_used",
                "already_confirmed": existing_receipt,
            }), 409

    att_engine = _get_attendance_engine()
    student = att_engine.lookup_enrolled_student(doc, student_id)
    if not student:
        return jsonify({"error": f"Student ID '{student_id}' is not enrolled in this course."}), 404

    window_info = att_engine.evaluate_time_window(sess)
    c_info = _attendance_course_info(doc)
    matched_sid = str(student.get("student_id") or student_id).strip()
    full_name = str(student.get("full_name") or student.get("name") or "").strip()
    same_student_existing = (
        existing_receipt
        if (existing_receipt and str(existing_receipt.get("student_id") or "").strip().lower() == matched_sid.lower())
        else None
    )
    return jsonify({
        "success": True,
        "student_id": matched_sid,
        "full_name": full_name,
        "course_code": c_info["course_code"],
        "course_title": c_info["course_title"],
        "section": c_info["section"],
        "window": window_info,
        "already_recorded": bool(same_student_existing),
        "existing_receipt": same_student_existing,
    }), 200


@app.route("/api/attendance/public/<session_token>/confirm", methods=["POST"])
def api_attendance_public_confirm(session_token):
    import db_persistence
    sess = db_persistence.get_attendance_session_by_token_db(session_token)
    doc = courses_store.find_course(sess["course_id"]) if (sess and sess.get("course_id")) else None
    if not sess or not doc:
        return jsonify({"error": "Attendance session not found or link is invalid."}), 404

    data = request.get_json(silent=True) or {}
    student_id = str(data.get("student_id") or "").strip()
    device_fingerprint = str(data.get("device_fingerprint") or "").strip()
    if not student_id:
        return jsonify({"error": "Student ID number is required."}), 400

    att_device_id = _ensure_att_device_id()
    cookie_receipt = (session.get("att_receipts") or {}).get(session_token)
    if isinstance(cookie_receipt, dict) and cookie_receipt.get("student_id"):
        locked_sid = str(cookie_receipt.get("student_id") or "").strip().lower()
        if locked_sid and locked_sid != student_id.lower():
            resolved = _lookup_session_record_by_student_id(sess, locked_sid) or cookie_receipt
            return jsonify({
                "error": _ATTENDANCE_DEVICE_LOCK_MSG,
                "code": "device_already_used",
                "already_confirmed": resolved,
            }), 409

    att_engine = _get_attendance_engine()
    status_code, payload = att_engine.record_qr_checkin(
        sess,
        doc,
        student_id,
        att_device_id=att_device_id,
        device_fingerprint=device_fingerprint,
    )
    if status_code == 200 and isinstance(payload, dict) and isinstance(payload.get("receipt"), dict):
        _store_session_att_receipt(session_token, payload["receipt"])
    elif (
        status_code == 409
        and isinstance(payload, dict)
        and payload.get("code") == "device_already_used"
        and isinstance(payload.get("already_confirmed"), dict)
    ):
        _store_session_att_receipt(session_token, payload["already_confirmed"])
    return jsonify(payload), status_code


# =========================================================================
# ASSESSMENT EVIDENCE UPLOADS (PRIVATE STORAGE + SLOT SYNC + RBAC)
# =========================================================================

def _safe_course_assessment_evidence_index(doc: Dict[str, Any]) -> Dict[str, Any]:
    try:
        import assessment_uploads_engine
        return assessment_uploads_engine.build_assessment_evidence_index(doc)
    except Exception as exc:
        app.logger.debug("Non-fatal assessment evidence index error: %s", exc)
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
                "unlinked_files": 0,
            },
        }


def _user_can_view_assessment_uploads(user: Optional[Dict[str, Any]], doc: Dict[str, Any]) -> bool:
    """Allow course owner/co-author, admin, review committee, or oversight leadership; block students & unrelated faculty."""
    if not user:
        return False
    role = (user.get("role") or "").strip().lower()
    if role == "student":
        return False
    if _user_can_edit_course(user, doc):
        return True
    if is_authorized_oversight_user(user):
        return True
    if (
        syllabus_workflow.user_can_act(user, doc)
        or class_record_workflow.user_can_sign_class_record(user, doc)
        or clo_report_workflow.user_can_review_clo_report(user, doc)
    ):
        return True
    w_roles = {str(r).strip().lower() for r in (user.get("workflow_roles") or []) if str(r).strip()}
    if w_roles.intersection({"review_committee", "committee_chair"}):
        return True
    return False


def _require_assessment_uploads_read(
    course_id: str,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], Optional[Tuple[Any, int]]]:
    user = current_user()
    if not user:
        return None, None, (jsonify({"error": "Authentication required."}), 401)
    if (user.get("role") or "").strip().lower() == "student":
        return user, None, (
            jsonify({"error": "Forbidden: Assessment uploads are restricted to Faculty and Academic Leadership."}),
            403,
        )
    doc = courses_store.find_course(course_id)
    if not doc:
        return user, None, (jsonify({"error": f"Course '{course_id}' not found."}), 404)
    if not _user_can_view_assessment_uploads(user, doc):
        return user, doc, (
            jsonify({"error": "Forbidden: you do not have access to this course's assessment uploads."}),
            403,
        )
    return user, doc, None


def _require_assessment_uploads_write(
    course_id: str,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], Optional[Tuple[Any, int]]]:
    user = current_user()
    if not user:
        return None, None, (jsonify({"error": "Authentication required."}), 401)
    if (user.get("role") or "").strip().lower() == "student":
        return user, None, (
            jsonify({"error": "Forbidden: Students cannot modify course assessment uploads."}),
            403,
        )
    if not user.get("can_access_faculty_tools", True):
        return user, None, (
            jsonify({"error": "Staff accounts have oversight access only and cannot modify course assessment uploads."}),
            403,
        )
    doc = courses_store.find_course(course_id)
    if not doc:
        return user, None, (jsonify({"error": f"Course '{course_id}' not found."}), 404)
    if not _user_can_edit_course(user, doc):
        return user, doc, (
            jsonify({"error": "Forbidden: you do not own or co-author this course."}),
            403,
        )
    return user, doc, None


def _upload_belongs_to_course(rec: Optional[Dict[str, Any]], doc: Dict[str, Any], route_course_id: str) -> bool:
    if not isinstance(rec, dict):
        return False
    rec_cid = str(rec.get("course_id") or "").strip()
    if not rec_cid:
        return False
    valid_cids = {
        str(doc.get("id") or "").strip(),
        str(doc.get("course_id") or "").strip(),
        str(route_course_id or "").strip(),
    }
    valid_cids.discard("")
    return rec_cid in valid_cids


@app.route("/api/courses/<course_id>/assessment-uploads", methods=["GET"])
def api_list_course_assessment_uploads(course_id):
    _user, doc, err = _require_assessment_uploads_read(course_id)
    if err:
        return err

    import assessment_uploads_engine
    payload = assessment_uploads_engine.build_assessment_uploads_payload(doc)
    return jsonify({"success": True, **payload}), 200


@app.route("/api/courses/<course_id>/assessment-uploads", methods=["POST"])
@faculty_tools_required
def api_upload_course_assessment_files(course_id):
    user, doc, err = _require_assessment_uploads_write(course_id)
    if err:
        return err

    import assessment_uploads_engine
    import db_persistence

    uploaded_files = [f for f in request.files.getlist("files") if f and f.filename]
    if not uploaded_files:
        uploaded_files = [f for f in request.files.getlist("file") if f and f.filename]
    if not uploaded_files:
        return jsonify({"error": "No file provided for upload."}), 400

    req_key = str(request.form.get("assessment_key") or "").strip()
    req_cat_id = str(request.form.get("category_id") or "").strip()
    req_item_id = str(request.form.get("item_id") or "").strip()
    replace_upload_id = str(request.form.get("replace_upload_id") or "").strip()
    extract_sync = str(request.form.get("extract_sync") or "").strip().lower() in ("1", "true", "yes")

    declared_pre = assessment_uploads_engine.build_declared_assessment_slots(doc, uploads=[])
    slots = declared_pre.get("slots") or []

    matched_slot: Optional[Dict[str, Any]] = None
    if req_key:
        matched_slot = next((s for s in slots if s["assessment_key"] == req_key), None)
    if matched_slot is None and (req_cat_id or req_item_id):
        matched_slot = next(
            (
                s for s in slots
                if s["category_id"].lower() == req_cat_id.lower()
                and s["item_id"].lower() == req_item_id.lower()
            ),
            None,
        )
    if matched_slot is None and req_item_id:
        item_matches = [s for s in slots if s["item_id"].lower() == req_item_id.lower()]
        if len(item_matches) == 1:
            matched_slot = item_matches[0]

    if matched_slot is None and not req_key and not req_item_id:
        return jsonify({"error": "assessment_key or item_id is required."}), 400

    # Validate every file before persisting any bytes
    validated_items: List[Tuple[bytes, Dict[str, Any]]] = []
    for f_storage in uploaded_files:
        raw_bytes = f_storage.read()
        raw_ct = str(getattr(f_storage, "mimetype", "") or getattr(f_storage, "content_type", "") or "").strip()
        try:
            meta_v = assessment_uploads_engine.validate_upload_file(
                f_storage.filename,
                raw_bytes,
                content_type=raw_ct,
            )
        except ValueError as val_err:
            return jsonify({"error": str(val_err)}), 400
        validated_items.append((raw_bytes, meta_v))

    eff_cid = str(doc.get("id") or doc.get("course_id") or course_id).strip()
    if matched_slot is not None:
        eff_key = matched_slot["assessment_key"]
        eff_cat_id = matched_slot["category_id"]
        eff_item_id = matched_slot["item_id"]
        eff_code = matched_slot["assessment_code"]
        eff_type = matched_slot["assessment_type"]
        eff_term = matched_slot["term"]
        eff_title = matched_slot["title"]
        eff_clos = list(matched_slot["aligned_clos"])
        eff_cdio = list(matched_slot["aligned_cdio"])
        eff_iga = list(matched_slot["aligned_iga"])
    else:
        eff_key = req_key or f"{req_cat_id}::{req_item_id}"
        eff_cat_id = req_cat_id or (eff_key.split("::", 1)[0] if "::" in eff_key else "")
        eff_item_id = req_item_id or (eff_key.split("::", 1)[1] if "::" in eff_key else eff_key)
        eff_code = str(request.form.get("assessment_code") or "").strip()
        eff_type = str(request.form.get("assessment_type") or "").strip()
        eff_term = str(request.form.get("term") or "").strip()
        eff_title = str(request.form.get("title") or eff_item_id).strip()
        eff_clos = []
        eff_cdio = []
        eff_iga = []

    if replace_upload_id:
        old_rec = db_persistence.get_assessment_upload_db(replace_upload_id)
        if _upload_belongs_to_course(old_rec, doc, course_id):
            assessment_uploads_engine.delete_upload_binary(old_rec)
            db_persistence.delete_assessment_upload_db(replace_upload_id)

    pst_fmt = getattr(time_utils, "format_pst_datetime", None) or time_utils.format_pst
    created_records: List[Dict[str, Any]] = []

    for raw_bytes, meta_v in validated_items:
        upload_id = f"up_{secrets.token_hex(8)}"
        safe_fn = meta_v["safe_filename"]
        ct = meta_v["content_type"]
        uploaded_at = time_utils.now_iso()
        uploaded_at_display = pst_fmt(uploaded_at)

        storage_info = assessment_uploads_engine.store_upload_binary(
            course_id=eff_cid,
            assessment_key=eff_key,
            upload_id=upload_id,
            filename=safe_fn,
            raw_bytes=raw_bytes,
            content_type=ct,
        )

        record = db_persistence.save_assessment_upload_db({
            "upload_id": upload_id,
            "course_id": eff_cid,
            "assessment_key": eff_key,
            "category_id": eff_cat_id,
            "item_id": eff_item_id,
            "assessment_code": eff_code,
            "assessment_type": eff_type,
            "term": eff_term,
            "title": eff_title,
            "filename": safe_fn,
            "content_type": ct,
            "file_size": meta_v["file_size"],
            "storage_backend": storage_info["storage_backend"],
            "storage_path": storage_info["storage_path"],
            "aligned_clos": eff_clos,
            "aligned_cdio": eff_cdio,
            "aligned_iga": eff_iga,
            "extracted_context": "",
            "context_status": "pending",
            "uploaded_by": user.get("username") or "",
            "uploaded_by_name": user.get("full_name") or user.get("username") or "",
            "uploaded_at": uploaded_at,
            "uploaded_at_display": uploaded_at_display,
        })

        assessment_uploads_engine.schedule_context_extraction_async(
            upload_id=upload_id,
            raw_bytes=raw_bytes,
            filename=safe_fn,
            content_type=ct,
            run_sync=extract_sync,
        )
        if extract_sync:
            refreshed = db_persistence.get_assessment_upload_db(upload_id)
            if refreshed:
                record = refreshed
        created_records.append(record)

    payload = assessment_uploads_engine.build_assessment_uploads_payload(doc)
    return jsonify({
        "success": True,
        "upload": created_records[0],
        "uploads": created_records,
        **payload,
    }), 201


@app.route("/api/courses/<course_id>/assessment-uploads/<upload_id>/file", methods=["GET"])
def api_download_course_assessment_file(course_id, upload_id):
    _user, doc, err = _require_assessment_uploads_read(course_id)
    if err:
        return err

    import assessment_uploads_engine
    import db_persistence

    rec = db_persistence.get_assessment_upload_db(upload_id)
    if not _upload_belongs_to_course(rec, doc, course_id):
        return jsonify({"error": f"Assessment upload '{upload_id}' not found for this course."}), 404

    raw_bytes = assessment_uploads_engine.read_upload_binary(rec)
    if raw_bytes is None:
        return jsonify({"error": "Uploaded file binary could not be located."}), 404

    is_download = str(request.args.get("download") or "").strip().lower() in ("1", "true", "yes")
    disp = "attachment" if is_download else "inline"
    safe_fn = assessment_uploads_engine._sanitize_filename(rec.get("filename") or "upload.bin")
    ct = str(rec.get("content_type") or "application/octet-stream").strip()

    return Response(
        raw_bytes,
        status=200,
        mimetype=ct,
        headers={
            "Content-Disposition": f'{disp}; filename="{safe_fn}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.route("/api/courses/<course_id>/assessment-uploads/<upload_id>", methods=["DELETE"])
@faculty_tools_required
def api_delete_course_assessment_upload(course_id, upload_id):
    _user, doc, err = _require_assessment_uploads_write(course_id)
    if err:
        return err

    import assessment_uploads_engine
    import db_persistence

    rec = db_persistence.get_assessment_upload_db(upload_id)
    if not _upload_belongs_to_course(rec, doc, course_id):
        return jsonify({"error": f"Assessment upload '{upload_id}' not found for this course."}), 404

    assessment_uploads_engine.delete_upload_binary(rec)
    db_persistence.delete_assessment_upload_db(upload_id)

    payload = assessment_uploads_engine.build_assessment_uploads_payload(doc)
    return jsonify({
        "success": True,
        "deleted_upload_id": upload_id,
        **payload,
    }), 200


if __name__ == "__main__":
    if not os.path.exists(SAMPLE_PDF_PATH):
        try:
            generate_sample_syllabus_pdf(SAMPLE_PDF_PATH)
        except Exception as _pdf_err:
            logging.getLogger(__name__).warning(f"Could not generate sample PDF: {_pdf_err}")

    host = config.HOST or "0.0.0.0"
    port = config.PORT
    debug = config.DEBUG
    local_ip = config.get_local_ip()

    print("=" * 72)
    print("  USeP OBE Syllabus-to-Class Record Generator - Local & LAN Server")
    print("=" * 72)
    print("  Server is active and bound to 0.0.0.0 (multi-device LAN enabled):")
    print()
    print(f"  [Local Machine (This PC)]")
    print(f"     Faculty / Admin Portal : http://127.0.0.1:{port}")
    print(f"     Student Portal         : http://127.0.0.1:{port}/student")
    print()
    print(f"  [Network / LAN Access (Same Wi-Fi or Local Network)]")
    print(f"     Faculty / Admin Portal : http://{local_ip}:{port}")
    print(f"     Student Portal         : http://{local_ip}:{port}/student")
    print(f"     Student Login Direct   : http://{local_ip}:{port}/student/login")
    print()
    print("  Default Faculty & Admin Credentials:")
    print("     Admin Username   : admin")
    print("     Admin Password   : admin123")
    print("=" * 72)

    app.run(host=host, port=port, debug=debug, threaded=True)
