"""Tests for USeP CoE OBE Studio Progressive Web App (PWA) assets, configuration, and templates."""

import json
from pathlib import Path
import shutil
import subprocess
import unittest

from PIL import Image

import app


ROOT_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT_DIR / "static"
ICONS_DIR = STATIC_DIR / "icons"
TEMPLATES_DIR = ROOT_DIR / "templates"


class TestPwaSupport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.app.config["TESTING"] = True
        cls.client = app.app.test_client()

    def test_01_manifest_json_schema_and_values(self):
        manifest_path = STATIC_DIR / "manifest.json"
        self.assertTrue(manifest_path.is_file(), "Missing static/manifest.json")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(manifest["name"], "USeP CoE OBE Faculty & Student Studio")
        self.assertEqual(manifest["short_name"], "USeP OBE Studio")
        self.assertEqual(
            manifest["description"],
            "USeP College of Engineering OBE Syllabus Creator, Class Record, Curriculum Map & PGO/CDIO/IGA Assessment Studio",
        )
        self.assertEqual(manifest["start_url"], "/")
        self.assertEqual(manifest["scope"], "/")
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["orientation"], "any")
        self.assertEqual(manifest["theme_color"], "#7f1d1d")
        self.assertEqual(manifest["background_color"], "#f8fafc")

        icons = manifest.get("icons", [])
        self.assertEqual(len(icons), 4)
        expected_icons = [
            ("/static/icons/icon-192.png", "192x192", "any"),
            ("/static/icons/icon-512.png", "512x512", "any"),
            ("/static/icons/icon-192-maskable.png", "192x192", "maskable"),
            ("/static/icons/icon-512-maskable.png", "512x512", "maskable"),
        ]
        for entry, (src, sizes, purpose) in zip(icons, expected_icons):
            self.assertEqual(entry["src"], src)
            self.assertEqual(entry["sizes"], sizes)
            self.assertEqual(entry["type"], "image/png")
            self.assertEqual(entry["purpose"], purpose)

    def test_02_pwa_icons_exist_valid_rgba_dimensions_and_served(self):
        expected = {
            "icon-192.png": (192, 192),
            "icon-512.png": (512, 512),
            "icon-192-maskable.png": (192, 192),
            "icon-512-maskable.png": (512, 512),
        }
        for filename, dims in expected.items():
            icon_path = ICONS_DIR / filename
            self.assertTrue(icon_path.is_file(), f"Missing icon: {icon_path}")
            with Image.open(icon_path) as img:
                self.assertEqual(img.format, "PNG")
                self.assertEqual(img.mode, "RGBA")
                self.assertEqual(img.size, dims)

            resp = self.client.get(f"/static/icons/{filename}")
            self.assertEqual(resp.status_code, 200, f"GET /static/icons/{filename} failed")
            self.assertTrue(resp.get_data().startswith(b"\x89PNG\r\n\x1a\n"))
            resp.close()

    def test_03_firebase_json_preserves_existing_and_adds_pwa_headers(self):
        fb_path = ROOT_DIR / "firebase.json"
        config = json.loads(fb_path.read_text(encoding="utf-8"))

        self.assertIn("hosting", config)
        self.assertIn("firestore", config)
        hosting = config["hosting"]
        self.assertIn("rewrites", hosting)

        headers_by_source = {
            entry["source"]: {h["key"]: h["value"] for h in entry["headers"]}
            for entry in hosting.get("headers", [])
        }
        self.assertIn("/fonts/**", headers_by_source)
        self.assertIn("/static/**", headers_by_source)
        self.assertEqual(
            headers_by_source["/static/icons/**"]["Cache-Control"],
            "public, max-age=86400",
        )
        self.assertEqual(
            headers_by_source["/manifest.json"]["Content-Type"],
            "application/manifest+json; charset=utf-8",
        )
        self.assertEqual(headers_by_source["/manifest.json"]["Cache-Control"], "no-cache")
        self.assertEqual(
            headers_by_source["/sw.js"]["Content-Type"],
            "application/javascript; charset=utf-8",
        )
        self.assertEqual(headers_by_source["/sw.js"]["Service-Worker-Allowed"], "/")
        self.assertEqual(
            headers_by_source["/sw.js"]["Cache-Control"],
            "no-cache, no-store, must-revalidate",
        )
        self.assertEqual(headers_by_source["/offline.html"]["Cache-Control"], "no-cache")

    def test_04_service_worker_and_register_js_syntax_and_guardrails(self):
        sw_path = STATIC_DIR / "sw.js"
        reg_path = STATIC_DIR / "pwa-register.js"
        self.assertTrue(sw_path.is_file(), "Missing static/sw.js")
        self.assertTrue(reg_path.is_file(), "Missing static/pwa-register.js")

        node_bin = shutil.which("node")
        if node_bin:
            for js_file in (sw_path, reg_path):
                proc = subprocess.run(
                    [node_bin, "--check", str(js_file)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"node --check failed for {js_file.name}: {proc.stderr}",
                )

        sw_src = sw_path.read_text(encoding="utf-8")
        self.assertRegex(sw_src, r"const STATIC_CACHE = 'usep-obe-static-v\d+';")
        self.assertIn("self.skipWaiting()", sw_src)
        self.assertIn("self.clients.claim()", sw_src)
        self.assertIn("request.method !== 'GET'", sw_src)
        self.assertIn("url.origin !== self.location.origin", sw_src)
        for protected_path in (
            "/api/",
            "/healthz",
            "/login",
            "/logout",
            "/student/login",
            "/student/logout",
            "/change-password",
            "/admin",
            "/dashboard",
        ):
            self.assertIn(protected_path, sw_src, f"sw.js missing network-only rule for {protected_path}")
        self.assertIn("request.mode === 'navigate'", sw_src)
        self.assertIn("request.destination === 'document'", sw_src)
        self.assertIn("text/html", sw_src)
        self.assertIn("caches.match('/offline.html')", sw_src)

        reg_src = reg_path.read_text(encoding="utf-8")
        self.assertIn("navigator.serviceWorker", reg_src)
        self.assertIn("register('/sw.js', { scope: '/' })", reg_src)
        self.assertIn("beforeinstallprompt", reg_src)
        self.assertIn("appinstalled", reg_src)
        self.assertIn("sessionStorage", reg_src)
        self.assertIn("window.UsepPwa", reg_src)
        self.assertIn("triggerInstall", reg_src)
        self.assertIn("canInstall", reg_src)
        self.assertIn("isStandalone", reg_src)

    def test_05_offline_html_exists_and_is_branded(self):
        offline_path = STATIC_DIR / "offline.html"
        self.assertTrue(offline_path.is_file(), "Missing static/offline.html")
        html = offline_path.read_text(encoding="utf-8")
        self.assertIn("USeP", html)
        self.assertIn("College of Engineering", html)
        self.assertIn("Retry Connection", html)
        self.assertIn("window.location.reload()", html)
        self.assertIn("live connection", html.lower())

    def test_06_templates_include_pwa_meta_and_registration(self):
        for tpl_name in ("auth_base.html", "student_dashboard.html"):
            content = (TEMPLATES_DIR / tpl_name).read_text(encoding="utf-8")
            self.assertIn('<link rel="manifest" href="/manifest.json" />', content)
            self.assertIn('<meta name="theme-color" content="#7f1d1d" />', content)
            self.assertIn('<meta name="mobile-web-app-capable" content="yes" />', content)
            self.assertIn('<meta name="apple-mobile-web-app-capable" content="yes" />', content)
            self.assertIn(
                '<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />',
                content,
            )
            self.assertIn(
                '<meta name="apple-mobile-web-app-title" content="USeP OBE Studio" />',
                content,
            )
            self.assertIn("icons/icon-192.png", content)
            self.assertIn("coe_favicon.png", content)
            self.assertIn("favicon.ico", content)
            self.assertIn("pwa-register.js", content)

        for route in ("/login", "/student/login"):
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 200)
            html = resp.get_data(as_text=True)
            self.assertIn('/manifest.json', html)
            self.assertIn('name="theme-color" content="#7f1d1d"', html)
            self.assertIn('icons/icon-192.png', html)
            self.assertIn('pwa-register.js', html)
            resp.close()

    def test_07_root_pwa_routes_if_registered_in_app(self):
        rules = {rule.rule for rule in app.app.url_map.iter_rules()}
        expected_routes = {"/manifest.json", "/sw.js", "/offline.html"}
        if not expected_routes.issubset(rules):
            self.skipTest("Root PWA routes not yet merged into app.py")

        for route in sorted(expected_routes):
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 200, f"GET {route} failed")
            self.assertTrue(len(resp.get_data()) > 0)
            resp.close()


if __name__ == "__main__":
    unittest.main()
