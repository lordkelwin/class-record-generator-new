"""
Programmatic WCAG 2.1 contrast, @media screen gating, @media print white-paper reset,
and semantic surface token tests for Night / Dark Mode CSS files:
- static/usep-design-tokens.css
- static/theme_and_shell.css
- static/styles.css
"""

import re
import unittest
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT_DIR / "static"
TOKENS_CSS = STATIC_DIR / "usep-design-tokens.css"
SHELL_CSS = STATIC_DIR / "theme_and_shell.css"
STYLES_CSS = STATIC_DIR / "styles.css"


def _strip_css_comments(css_text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css_text, flags=re.DOTALL)


def _srgb_channel_luminance(channel_255: int) -> float:
    c = channel_255 / 255.0
    if c <= 0.03928:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def _relative_luminance(hex_color: str) -> float:
    h = hex_color.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    r = int(h[0:2], 16)
    g = int(h[2:4], 16)
    b = int(h[4:6], 16)
    return (
        0.2126 * _srgb_channel_luminance(r)
        + 0.7152 * _srgb_channel_luminance(g)
        + 0.0722 * _srgb_channel_luminance(b)
    )


def wcag_contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    l1 = _relative_luminance(fg_hex)
    l2 = _relative_luminance(bg_hex)
    lighter = max(l1, l2)
    darker = min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def _extract_media_blocks(css_text: str, media_query_prefix: str) -> list[str]:
    cleaned = _strip_css_comments(css_text)
    blocks = []
    idx = 0
    while True:
        pos = cleaned.find(media_query_prefix, idx)
        if pos == -1:
            break
        brace_start = cleaned.find("{", pos)
        if brace_start == -1:
            break
        depth = 0
        end = brace_start
        for i in range(brace_start, len(cleaned)):
            ch = cleaned[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        blocks.append(cleaned[brace_start + 1 : end])
        idx = end + 1
    return blocks


def _remove_media_blocks(css_text: str, media_query_prefix: str) -> str:
    cleaned = _strip_css_comments(css_text)
    parts = []
    idx = 0
    while True:
        pos = cleaned.find(media_query_prefix, idx)
        if pos == -1:
            parts.append(cleaned[idx:])
            break
        parts.append(cleaned[idx:pos])
        brace_start = cleaned.find("{", pos)
        if brace_start == -1:
            break
        depth = 0
        end = brace_start
        for i in range(brace_start, len(cleaned)):
            ch = cleaned[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        idx = end + 1
    return "".join(parts)


def _parse_dark_tokens(tokens_css: str) -> dict[str, str]:
    screen_blocks = _extract_media_blocks(tokens_css, "@media screen")
    dark_block = ""
    for blk in screen_blocks:
        m = re.search(r':root\[data-theme="dark"\]\s*\{([^}]*)\}', blk, flags=re.DOTALL)
        if m:
            dark_block = m.group(1)
            break
    if not dark_block:
        raise AssertionError('Missing :root[data-theme="dark"] inside @media screen')

    tokens: dict[str, str] = {}
    for line in dark_block.splitlines():
        m = re.match(r"^\s*(--[a-zA-Z0-9_-]+)\s*:\s*(.+?)\s*;\s*$", line)
        if m:
            tokens[m.group(1)] = m.group(2)
    return tokens


class TestDarkModeContrastAndPrint(unittest.TestCase):
    def test_01_dark_tokens_wcag_contrast_ratios_and_no_pure_black(self):
        tokens_css = TOKENS_CSS.read_text(encoding="utf-8")
        tokens = _parse_dark_tokens(tokens_css)

        expected_surface_tokens = {
            "--usep-bg": "#0b1120",
            "--usep-surface": "#1e293b",
            "--usep-surface-subtle": "#162032",
            "--usep-surface-elevated": "#273549",
            "--usep-border": "#334155",
            "--usep-border-subtle": "#283548",
            "--usep-border-strong": "#475569",
            "--usep-text": "#f8fafc",
            "--usep-text-secondary": "#cbd5e1",
            "--usep-muted": "#94a3b8",
        }
        for name, expected in expected_surface_tokens.items():
            self.assertEqual(tokens.get(name), expected, f"Token {name} mismatch")

        # Verify zero #000000 canvas/surface/token values
        for name, value in tokens.items():
            self.assertNotIn("#000000", value.lower(), f"Pure #000000 forbidden in {name}")
            self.assertNotRegex(
                value.lower(),
                r"(?<![0-9a-f])#000(?![0-9a-f])",
                f"Pure #000 forbidden in {name}",
            )

        bg = tokens["--usep-bg"]
        surface = tokens["--usep-surface"]

        # Exact WCAG 2.1 contrast assertions against --usep-surface (#1e293b)
        self.assertGreaterEqual(wcag_contrast_ratio(tokens["--usep-text"], surface), 12.0)
        self.assertGreaterEqual(wcag_contrast_ratio(tokens["--usep-text-secondary"], surface), 7.0)
        self.assertGreaterEqual(wcag_contrast_ratio(tokens["--usep-muted"], surface), 4.5)

        for semantic_token in (
            "--usep-success-bright",
            "--usep-danger-bright",
            "--usep-warning-bright",
            "--usep-primary",
            "--usep-maroon",
            "--usep-info",
            "--usep-teal",
        ):
            fg = tokens[semantic_token]
            self.assertGreaterEqual(
                wcag_contrast_ratio(fg, surface),
                4.5,
                f"{semantic_token} ({fg}) failed 4.5:1 on {surface}",
            )
            self.assertGreaterEqual(
                wcag_contrast_ratio(fg, bg),
                4.5,
                f"{semantic_token} ({fg}) failed 4.5:1 on {bg}",
            )

    def test_02_dark_rules_gated_by_media_screen_and_print_forces_white_paper(self):
        tokens_css = TOKENS_CSS.read_text(encoding="utf-8")
        tokens_outside_screen = _remove_media_blocks(tokens_css, "@media screen")
        self.assertNotIn(
            '[data-theme="dark"]',
            tokens_outside_screen,
            'All :root[data-theme="dark"] rules in usep-design-tokens.css must be inside @media screen',
        )

        shell_css = SHELL_CSS.read_text(encoding="utf-8")
        shell_without_screen_and_print = _remove_media_blocks(
            _remove_media_blocks(shell_css, "@media screen"),
            "@media print",
        )
        self.assertNotIn(
            'html[data-theme="dark"]',
            shell_without_screen_and_print,
            'All html[data-theme="dark"] rules in theme_and_shell.css must be inside @media screen or @media print reset',
        )

        print_blocks = _extract_media_blocks(shell_css, "@media print")
        self.assertTrue(print_blocks, "@media print block missing in theme_and_shell.css")
        print_block = print_blocks[-1]
        self.assertIn("color-scheme: light !important;", print_block)
        self.assertIn("background: #ffffff !important;", print_block)
        self.assertIn("background-color: #ffffff !important;", print_block)
        self.assertIn("color: #0f172a !important;", print_block)
        self.assertIn('html[data-theme="dark"]', print_block)

    def test_03_styles_css_uses_semantic_tokens_for_student_portal(self):
        styles_css = STYLES_CSS.read_text(encoding="utf-8")
        self.assertNotIn("rgba(255, 255, 255, 0.96)", styles_css)
        for cls in (".sp-header", ".sp-card", ".sp-metric-card", ".sp-course-card", ".sp-user-info", ".sp-sig-banner", ".sp-modal"):
            self.assertIn(cls, styles_css, f"Missing {cls} in styles.css")
        for var_name in (
            "var(--usep-surface",
            "var(--usep-surface-subtle",
            "var(--usep-border",
            "var(--usep-text",
            "var(--usep-text-secondary",
        ):
            self.assertIn(var_name, styles_css, f"Missing {var_name} in styles.css")


if __name__ == "__main__":
    unittest.main()
