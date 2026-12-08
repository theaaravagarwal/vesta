import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
read = lambda p: (ROOT / p).read_text()


class UiShellTests(unittest.TestCase):
    def test_pages_share_topbar_and_base_css(self):
        for name in ("review", "benchmarks", "annotated_review", "fence_setup"):
            html = read(f"templates/{name}.html")
            self.assertIn("_topbar.html", html, name)
            self.assertIn("base.css", html, name)
            self.assertIn('name="color-scheme"', html, name)
            self.assertIn("rel=\"icon\" href=\"data:image/svg+xml", html, name)

    def test_topbar_has_skip_link_and_tab_roles(self):
        bar = read("templates/_topbar.html")
        for needle in ('class="skip-link"', 'role="tablist"', 'role="tab"', "aria-controls", "aria-selected", "/review?workspace="):
            self.assertIn(needle, bar)
        review = read("templates/review.html")
        self.assertEqual(len(re.findall(r'role="tabpanel"', review)), 4)

    def test_review_js_handles_workspace_param_and_arrow_keys(self):
        js = read("static/review.js")
        self.assertIn("get('workspace')", js)
        self.assertIn("replaceState", js)
        for key in ("ArrowRight", "ArrowLeft", "Home", "End"):
            self.assertIn(key, js)

    def test_base_css_has_focus_and_reduced_motion(self):
        css = read("static/base.css")
        self.assertIn(":focus-visible", css)
        self.assertIn("prefers-reduced-motion: reduce", css)

    def test_page_css_has_no_private_palette(self):
        self.assertNotIn("system-ui,sans-serif;color:#182022", read("static/fence-setup.css"))
        self.assertNotIn("style=", read("templates/annotated_review.html"))


if __name__ == "__main__":
    unittest.main()
