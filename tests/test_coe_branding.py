"""Non-destructive read-only tests for College of Engineering (CoE) branding assets and templates."""

from pathlib import Path
import unittest

import app


ROOT_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = ROOT_DIR / "templates"
STATIC_DIR = ROOT_DIR / "static"


class TestCoeBranding(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.app.config["TESTING"] = True
        cls.client = app.app.test_client()

    def test_01_static_coe_assets_exist_and_served(self):
        expected = {
            "coe_logo.png": b"\x89PNG\r\n\x1a\n",
            "coe_favicon.png": b"\x89PNG\r\n\x1a\n",
            "favicon.ico": b"\x00\x00\x01\x00",
            "image1.jpg": b"\xff\xd8\xff",
        }
        for filename, magic in expected.items():
            path = STATIC_DIR / filename
            self.assertTrue(path.is_file(), f"Missing static asset: {path}")
            resp = self.client.get(f"/static/{filename}")
            self.assertEqual(resp.status_code, 200, f"GET /static/{filename} failed")
            data = resp.get_data()
            self.assertTrue(len(data) > 0, f"Empty asset: {filename}")
            self.assertTrue(data.startswith(magic), f"Unexpected header for {filename}")
            resp.close()

    def test_02_login_and_student_login_pages_render_usep_seal_and_coe_favicon(self):
        for route in ("/login", "/student/login"):
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 200, f"GET {route} failed")
            html = resp.get_data(as_text=True)
            self.assertIn("image1.jpg", html)
            self.assertIn("University of Southeastern Philippines Official Logo", html)
            self.assertIn("coe_favicon.png", html)
            self.assertIn("favicon.ico", html)
            self.assertNotIn("coe_logo.png", html)
            self.assertNotIn("logo_1_Image39.jpg", html)

    def test_03_auth_and_student_templates_use_coe_assets_and_contain_sizing(self):
        auth_base = (TEMPLATES_DIR / "auth_base.html").read_text(encoding="utf-8")
        self.assertIn("coe_favicon.png", auth_base)
        self.assertIn("favicon.ico", auth_base)
        self.assertIn("apple-touch-icon", auth_base)
        self.assertIn("object-fit: contain", auth_base)
        self.assertIn("border-radius: 50%", auth_base)
        self.assertIn("max-width: 480px", auth_base)
        self.assertNotIn("logo_1_Image39.jpg", auth_base)

        for tpl_name in ("login.html", "student_login.html"):
            content = (TEMPLATES_DIR / tpl_name).read_text(encoding="utf-8")
            self.assertIn("image1.jpg", content, f"{tpl_name} missing image1.jpg")
            self.assertIn(
                "University of Southeastern Philippines Official Logo",
                content,
                f"{tpl_name} missing official USeP alt text",
            )
            self.assertNotIn("coe_logo.png", content, f"{tpl_name} should use USeP official logo instead of coe_logo.png")
            self.assertNotIn("logo_1_Image39.jpg", content, f"{tpl_name} still references legacy logo")

        for tpl_name in ("change_password.html", "admin_users.html"):
            content = (TEMPLATES_DIR / tpl_name).read_text(encoding="utf-8")
            self.assertIn("coe_logo.png", content, f"{tpl_name} missing coe_logo.png")
            self.assertIn("USeP College of Engineering Logo", content, f"{tpl_name} missing CoE alt text")
            self.assertNotIn("image1.jpg", content, f"{tpl_name} should preserve CoE branding")
            self.assertNotIn("logo_1_Image39.jpg", content, f"{tpl_name} still references legacy logo")

        student_dash = (TEMPLATES_DIR / "student_dashboard.html").read_text(encoding="utf-8")
        self.assertIn("coe_favicon.png", student_dash)
        self.assertIn("favicon.ico", student_dash)
        self.assertIn("apple-touch-icon", student_dash)
        self.assertIn("coe_logo.png", student_dash)
        self.assertIn("USeP College of Engineering Logo", student_dash)
        self.assertNotIn("image1.jpg", student_dash)
        self.assertNotIn("logo_1_Image39.jpg", student_dash)

        index_html = (TEMPLATES_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn("coe_favicon.png", index_html)
        self.assertIn("coe_logo.png", index_html)
        self.assertIn("College of Engineering Logo", index_html)
        self.assertNotIn("image1.jpg", index_html)

        styles_css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
        self.assertIn(".sp-brand img", styles_css)
        self.assertIn("object-fit: contain", styles_css)
        self.assertIn("width: auto;", styles_css)
        self.assertIn("height: auto;", styles_css)


if __name__ == "__main__":
    unittest.main()
