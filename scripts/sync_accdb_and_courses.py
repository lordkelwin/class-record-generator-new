#!/usr/bin/env python3
"""
CLI Utility: Non-destructive ACCDB Curriculum Sync & Course Cascade Utility.

Compares authoritative PGO-PI-IGA.accdb against:
  1. data/accdb_curriculum_bundle.json
  2. data/academic_catalog.db (SQLite BSEE courses table)
  3. (Optional --firestore) Cloud Firestore curriculum_master/bsee & courses/*

Usage:
  python scripts/sync_accdb_and_courses.py --dry-run
  python scripts/sync_accdb_and_courses.py --dry-run --firestore
  python scripts/sync_accdb_and_courses.py --apply
  python scripts/sync_accdb_and_courses.py --apply --firestore
"""

import argparse
import copy
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import accdb_curriculum
import time_utils

DEFAULT_PROJECT_ID = "faculty-student-studio-usep"
DEFAULT_DATABASE_ID = "(default)"


def _to_fs_val(v: Any) -> Dict[str, Any]:
    """Encodes a Python value into a Firestore REST API TypedValue."""
    if v is None:
        return {"nullValue": None}
    if isinstance(v, bool):
        return {"booleanValue": v}
    if isinstance(v, int):
        return {"integerValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v}
    if isinstance(v, dict):
        return {"mapValue": {"fields": {str(k): _to_fs_val(val) for k, val in v.items()}}}
    if isinstance(v, (list, tuple)):
        return {"arrayValue": {"values": [_to_fs_val(item) for item in v]}}
    return {"stringValue": str(v)}


def _from_fs_val(fv: Any) -> Any:
    """Decodes a Firestore REST API TypedValue into a native Python value."""
    if not isinstance(fv, dict):
        return fv
    if "nullValue" in fv:
        return None
    if "booleanValue" in fv:
        return bool(fv["booleanValue"])
    if "integerValue" in fv:
        try:
            return int(fv["integerValue"])
        except (ValueError, TypeError):
            return fv["integerValue"]
    if "doubleValue" in fv:
        return float(fv["doubleValue"])
    if "timestampValue" in fv:
        return str(fv["timestampValue"])
    if "stringValue" in fv:
        return str(fv["stringValue"])
    if "bytesValue" in fv:
        return fv["bytesValue"]
    if "referenceValue" in fv:
        return fv["referenceValue"]
    if "geoPointValue" in fv:
        return fv["geoPointValue"]
    if "arrayValue" in fv:
        vals = (fv.get("arrayValue") or {}).get("values") or []
        return [_from_fs_val(x) for x in vals]
    if "mapValue" in fv:
        fields = (fv.get("mapValue") or {}).get("fields") or {}
        return {k: _from_fs_val(val) for k, val in fields.items()}
    return fv


def _decode_fs_doc(doc_json: Dict[str, Any]) -> Dict[str, Any]:
    fields = doc_json.get("fields") or {}
    decoded = {k: _from_fs_val(v) for k, v in fields.items()}
    name = str(doc_json.get("name") or "")
    if name and "id" not in decoded:
        decoded["id"] = name.rsplit("/", 1)[-1]
    return decoded


def _get_gcloud_access_token() -> str:
    """Obtains a Google Cloud OAuth access token via gcloud CLI."""
    candidates: List[str] = []
    for exe in ("gcloud", "gcloud.cmd"):
        found = shutil.which(exe)
        if found:
            candidates.append(found)
    candidates.extend([
        "gcloud",
        r"C:\Program Files (x86)\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd",
    ])
    seen = set()
    for exe in candidates:
        if not exe or exe in seen:
            continue
        seen.add(exe)
        try:
            res = subprocess.run(
                [exe, "auth", "print-access-token"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            tok = (res.stdout or "").strip()
            if res.returncode == 0 and tok:
                return tok
        except Exception:
            continue
    return ""


def _firestore_base_url(project_id: str, database_id: str) -> str:
    return (
        f"https://firestore.googleapis.com/v1/projects/{project_id}"
        f"/databases/{database_id}/documents"
    )


def _rest_get_doc(
    project_id: str,
    database_id: str,
    token: str,
    collection: str,
    doc_id: str,
) -> Optional[Dict[str, Any]]:
    import requests
    safe_id = urllib.parse.quote(str(doc_id).strip(), safe="")
    url = f"{_firestore_base_url(project_id, database_id)}/{collection}/{safe_id}"
    resp = requests.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=30)
    if resp.status_code == 404:
        return None
    if not resp.ok:
        raise RuntimeError(
            f"Firestore REST GET failed for {collection}/{doc_id} ({resp.status_code}): {resp.text[:300]}"
        )
    return _decode_fs_doc(resp.json())


def _rest_list_collection(
    project_id: str,
    database_id: str,
    token: str,
    collection: str,
    page_size: int = 300,
) -> List[Dict[str, Any]]:
    import requests
    docs: List[Dict[str, Any]] = []
    page_token: Optional[str] = None
    base = f"{_firestore_base_url(project_id, database_id)}/{collection}"
    while True:
        params: Dict[str, Any] = {"pageSize": page_size}
        if page_token:
            params["pageToken"] = page_token
        resp = requests.get(
            base,
            headers={"Authorization": f"Bearer {token}"},
            params=params,
            timeout=60,
        )
        if not resp.ok:
            raise RuntimeError(
                f"Firestore REST LIST failed for {collection} ({resp.status_code}): {resp.text[:300]}"
            )
        data = resp.json() or {}
        for item in data.get("documents") or []:
            decoded = _decode_fs_doc(item)
            name = str(item.get("name") or "")
            if name:
                decoded["_doc_id"] = name.rsplit("/", 1)[-1]
            docs.append(decoded)
        page_token = data.get("nextPageToken")
        if not page_token:
            break
    return docs


def _rest_patch_doc(
    project_id: str,
    database_id: str,
    token: str,
    collection: str,
    doc_id: str,
    payload: Dict[str, Any],
    update_mask_fields: Optional[List[str]] = None,
) -> None:
    import requests
    safe_id = urllib.parse.quote(str(doc_id).strip(), safe="")
    url = f"{_firestore_base_url(project_id, database_id)}/{collection}/{safe_id}"
    params = [("updateMask.fieldPaths", f) for f in (update_mask_fields or [])]
    body = {"fields": {str(k): _to_fs_val(v) for k, v in payload.items()}}
    resp = requests.patch(
        url,
        headers={"Authorization": f"Bearer {token}"},
        params=params or None,
        json=body,
        timeout=60,
    )
    if not resp.ok:
        raise RuntimeError(
            f"Firestore REST PATCH failed for {collection}/{doc_id} ({resp.status_code}): {resp.text[:300]}"
        )


def _diff_sqlite_bsee_courses(db_path: str, fresh_courses: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compares SQLite courses table (program_code='BSEE') against fresh ACCDB courses."""
    if not db_path or not os.path.exists(db_path):
        return {"exists": False, "added": [], "removed": [], "modified": []}

    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        tbl_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='courses'"
        ).fetchone()
        if not tbl_exists:
            return {"exists": False, "added": [], "removed": [], "modified": []}
        rows = conn.execute(
            "SELECT course_code, course_title, credit_units, prerequisites, corequisites, description, pgo_pi "
            "FROM courses WHERE program_code = 'BSEE'"
        ).fetchall()
    finally:
        conn.close()

    norm = accdb_curriculum._normalize_course_code
    db_map = {norm(r["course_code"]): dict(r) for r in rows}
    fresh_map = {norm(c.get("code")): c for c in fresh_courses}

    added = sorted(c["code"] for k, c in fresh_map.items() if k not in db_map)
    removed = sorted(r["course_code"] for k, r in db_map.items() if k not in fresh_map)
    modified: List[Dict[str, Any]] = []

    field_pairs = (
        ("title", "course_title"),
        ("credit_units", "credit_units"),
        ("prereqs", "prerequisites"),
        ("coreqs", "corequisites"),
        ("description", "description"),
        ("pgo_pi", "pgo_pi"),
    )
    for k in sorted(set(db_map.keys()) & set(fresh_map.keys())):
        old_r = db_map[k]
        new_c = fresh_map[k]
        diffs: Dict[str, Dict[str, str]] = {}
        for fresh_f, db_f in field_pairs:
            ov = str(old_r.get(db_f) or "").strip()
            nv = str(new_c.get(fresh_f) or "").strip()
            if ov != nv:
                diffs[fresh_f] = {"old": ov, "new": nv}
        if diffs:
            modified.append({"code": new_c.get("code", k), "changed_fields": diffs})

    return {"exists": True, "added": added, "removed": removed, "modified": modified}


def _print_bundle_diff(label: str, diff: Dict[str, Any]) -> None:
    s = diff.get("summary", {})
    print(f"\n--- {label} ---")
    print(
        f"  Courses: fresh={s.get('total_courses_fresh', 0)}, old={s.get('total_courses_old', 0)} | "
        f"added={s.get('courses_added', 0)}, removed={s.get('courses_removed', 0)}, "
        f"modified={s.get('courses_modified', 0)} | "
        f"tree_changes={s.get('tree_changes', 0)}, iga_changes={s.get('iga_changes', 0)}"
    )
    for td in diff.get("tree_diffs", []):
        print(f"  [TREE] {td.get('type')}: pgo={td.get('pgo_id')} pi={td.get('pi_id', '')}")
    for idiff in diff.get("iga_diffs", []):
        dtype = idiff.get("type")
        key = idiff.get("iga_id") or idiff.get("pi_id") or ""
        print(f"  [IGA]  {dtype}: {key}")
    for cd in diff.get("course_diffs", []):
        print(f"  [COURSE] {cd.get('code')} ({cd.get('status')}):")
        for tr in cd.get("pi_transitions", []):
            print(f"    - PGO {tr.get('pgo_id')}: {tr.get('old_pi')} -> {tr.get('new_pi')}")
        for fld, vals in (cd.get("changed_fields") or {}).items():
            if fld == "pgo_pi_mappings":
                print(f"    - {fld}: updated ({len(vals.get('old') or [])} -> {len(vals.get('new') or [])} mappings)")
            else:
                print(f"    - {fld}: '{vals.get('old')}' -> '{vals.get('new')}'")


def run_sync(
    apply: bool = False,
    firestore: bool = False,
    bundle_path: Optional[str] = None,
    db_path: Optional[str] = None,
    project_id: str = DEFAULT_PROJECT_ID,
    database_id: str = DEFAULT_DATABASE_ID,
) -> Dict[str, Any]:
    """Executes ACCDB curriculum diff and optional apply/cascade."""
    target_bundle = bundle_path or accdb_curriculum.BUNDLE_PATH
    if db_path is None:
        try:
            import config
            target_db = config.DATABASE_PATH
        except Exception:
            target_db = os.path.join(ROOT_DIR, "data", "academic_catalog.db")
    else:
        target_db = db_path

    mode_str = "APPLY" if apply else "DRY-RUN"
    print("=" * 72)
    print(f"  USeP OBE: ACCDB Curriculum Sync & Cascade [{mode_str}]")
    if firestore:
        print(f"  Firestore Target: projects/{project_id}/databases/{database_id}")
    print("=" * 72)

    # 1. Extract fresh in-memory bundle from PGO-PI-IGA.accdb
    fresh_bundle = accdb_curriculum.export_accdb_cloud_bundle(output_path=target_bundle, write_file=False)
    fresh_courses = fresh_bundle.get("courses") or []
    fresh_by_code = {
        accdb_curriculum._normalize_course_code(c.get("code")): c
        for c in fresh_courses
        if c.get("code")
    }
    fresh_tree = fresh_bundle.get("pgo_pi_tree") or []
    fresh_pgo_pi_iga = fresh_bundle.get("pgo_pi_iga") or {}

    # 2. Diff against existing JSON bundle
    old_bundle: Optional[Dict[str, Any]] = None
    if os.path.exists(target_bundle):
        with open(target_bundle, "r", encoding="utf-8") as f:
            old_bundle = json.load(f)
    bundle_diff = accdb_curriculum.diff_accdb_against_bundle(fresh_bundle, old_bundle)
    _print_bundle_diff(f"Bundle Diff ({os.path.relpath(target_bundle, ROOT_DIR) if target_bundle.startswith(ROOT_DIR) else target_bundle})", bundle_diff)

    # 3. Diff against SQLite academic_catalog.db
    sqlite_diff = _diff_sqlite_bsee_courses(target_db, fresh_courses)
    print(f"\n--- SQLite BSEE Courses Diff ({target_db}) ---")
    if not sqlite_diff["exists"]:
        print("  [INFO] SQLite courses table not present.")
    else:
        print(
            f"  added={len(sqlite_diff['added'])}, removed={len(sqlite_diff['removed'])}, "
            f"modified={len(sqlite_diff['modified'])}"
        )
        for m in sqlite_diff["modified"]:
            print(f"  [SQLITE] {m['code']}:")
            for fld, vals in m["changed_fields"].items():
                print(f"    - {fld}: '{vals['old']}' -> '{vals['new']}'")

    result: Dict[str, Any] = {
        "apply": apply,
        "firestore": firestore,
        "fresh_bundle": fresh_bundle,
        "bundle_diff": bundle_diff,
        "sqlite_diff": sqlite_diff,
        "sqlite_synced_count": 0,
        "firestore_bundle_diff": None,
        "firestore_affected_courses": [],
    }

    # 4. Apply local bundle + SQLite sync if requested
    if apply:
        accdb_curriculum.export_accdb_cloud_bundle(output_path=target_bundle, write_file=True)
        print(f"\n[APPLIED] Wrote bundle to {target_bundle}")
        if db_path is None:
            synced = accdb_curriculum.sync_accdb_to_catalog_and_db()
            result["sqlite_synced_count"] = synced
            print(f"[APPLIED] Synced {synced} BSEE courses to SQLite academic_catalog.db")

    # 5. Firestore inspection & optional apply
    if firestore:
        token = _get_gcloud_access_token()
        if not token:
            raise RuntimeError(
                "Could not obtain gcloud access token. Run 'gcloud auth login' or check gcloud installation."
            )

        fs_bundle = _rest_get_doc(project_id, database_id, token, "curriculum_master", "bsee")
        fs_bundle_diff = accdb_curriculum.diff_accdb_against_bundle(fresh_bundle, fs_bundle)
        result["firestore_bundle_diff"] = fs_bundle_diff
        _print_bundle_diff("Firestore curriculum_master/bsee Diff", fs_bundle_diff)

        fs_courses = _rest_list_collection(project_id, database_id, token, "courses")
        print(f"\n--- Firestore courses/* Cascade Inspection ({len(fs_courses)} documents) ---")
        affected_docs: List[Tuple[str, Dict[str, Any], List[str]]] = []
        for doc in fs_courses:
            doc_id = str(doc.get("_doc_id") or doc.get("id") or "").strip()
            working_doc = copy.deepcopy(doc)
            changed, change_log = accdb_curriculum.merge_accdb_into_course_doc(
                working_doc,
                fresh_courses_by_code=fresh_by_code,
                fresh_pgo_pi_tree=fresh_tree,
                fresh_pgo_pi_iga=fresh_pgo_pi_iga,
            )
            if changed:
                meta = (working_doc.get("blueprint") or {}).get("metadata") or {}
                ccode = meta.get("course_code") or working_doc.get("course_code") or doc_id
                affected_docs.append((doc_id, working_doc, change_log))
                result["firestore_affected_courses"].append({
                    "id": doc_id,
                    "course_code": ccode,
                    "change_log": change_log,
                })
                print(f"  [CASCADE] courses/{doc_id} ({ccode}):")
                for line in change_log:
                    print(f"    - {line}")

        if not affected_docs:
            print("  No Firestore course documents require updates.")

        if apply:
            bundle_payload = dict(fresh_bundle)
            bundle_payload["updated_at"] = time_utils.now_iso()
            _rest_patch_doc(
                project_id,
                database_id,
                token,
                "curriculum_master",
                "bsee",
                bundle_payload,
            )
            print("\n[APPLIED] Updated Firestore curriculum_master/bsee")

            for doc_id, updated_doc, _ in affected_docs:
                _rest_patch_doc(
                    project_id,
                    database_id,
                    token,
                    "courses",
                    doc_id,
                    {"blueprint": updated_doc["blueprint"]},
                    update_mask_fields=["blueprint"],
                )
                print(f"[APPLIED] Patched blueprint on Firestore courses/{doc_id}")

    return result


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync PGO-PI-IGA.accdb to cloud bundle, SQLite catalog, and Firestore courses."
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="Show full diff without modifying files, SQLite, or Firestore (default).",
    )
    mode_group.add_argument(
        "--apply",
        action="store_true",
        help="Write data/accdb_curriculum_bundle.json, sync SQLite, and (with --firestore) patch Firestore.",
    )
    parser.add_argument(
        "--firestore",
        action="store_true",
        help="Include live Cloud Firestore curriculum_master/bsee and courses/*.",
    )
    parser.add_argument("--project-id", default=DEFAULT_PROJECT_ID)
    parser.add_argument("--database-id", default=DEFAULT_DATABASE_ID)
    args = parser.parse_args(argv)

    apply_mode = bool(args.apply and not args.dry_run)
    run_sync(
        apply=apply_mode,
        firestore=bool(args.firestore),
        project_id=args.project_id,
        database_id=args.database_id,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
