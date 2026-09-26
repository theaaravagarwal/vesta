import json
import tempfile
import unittest
import hashlib
from pathlib import Path

from flask import Flask
from jinja2 import DictLoader

from behavior.benchmark_showcase import register_benchmark_showcase


class BenchmarkShowcaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp())
        (self.temp / "clips").mkdir()
        (self.temp / "clips" / "clear.mp4").write_bytes(b"0123456789")
        (self.temp / "clips" / "evidence.mp4").write_bytes(b"evidence")
        self.report = {
            "hero": {"title": "Clear replay", "description": "A curated run.", "video_asset": "clear",
                     "evidence_asset": "evidence"},
            "assets": {"clear": "clips/clear.mp4", "evidence": "clips/evidence.mp4"},
            "runs": [{"id": "run-1", "label": "640px", "outcome": "candidate found",
                      "hits": 1, "expected": 1, "delivery_bound_s": 10.0, "notes": "review pending"}],
            "overall": {"qualified": False, "summary": "Showcase evidence only."},
            "dataset": {"name": "Public clip", "source_url": "https://example.invalid/source",
                         "attribution": "Example attribution"},
        }
        self.report["hero"].update({"line_start": [0.4, 0.2], "line_end": [0.4, 0.8], "crossing_s": 1.5})
        (self.temp / "report.json").write_text(json.dumps(self.report))
        self.app = Flask(__name__)
        self.app.jinja_loader = DictLoader({"benchmarks.html": """
        {% if report %}{{ report.hero.title }} {{ report.hero.description }}
        <video src="{{ url_for('benchmark_showcase.media', asset_id=report.hero.video_asset) }}"></video>
        {% if report.hero.evidence_asset %}<a href="{{ url_for('benchmark_showcase.media', asset_id=report.hero.evidence_asset) }}">Open evidence clip</a>{% endif %}
        {% if report.hero.line_start %}{{ report.hero.line_start[0] }} {{ report.hero.line_end[1] }}{% endif %}
        {% for run in report.runs %}{{ run.outcome }}{% endfor %}
        {% else %}No curated benchmark report{% endif %}"""})
        register_benchmark_showcase(self.app, self.temp)
        self.client = self.app.test_client()

    def test_page_results_and_conditional_media_are_curated(self):
        page = self.client.get("/benchmarks")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Clear replay", page.data)
        self.assertIn(b"candidate found", page.data)
        self.assertIn(b"Open evidence clip", page.data)
        results = self.client.get("/benchmarks/results.json")
        self.assertEqual(results.status_code, 200)
        self.assertEqual(results.get_json(), self.report)
        media = self.client.get("/benchmarks/media/clear")
        try:
            self.assertEqual(media.status_code, 200)
            self.assertEqual(media.data, b"0123456789")
        finally:
            media.close()
        ranged = self.client.get("/benchmarks/media/clear", headers={"Range": "bytes=2-5"})
        try:
            self.assertEqual(ranged.status_code, 206)
            self.assertEqual(ranged.data, b"2345")
            self.assertEqual(ranged.headers["Content-Range"], "bytes 2-5/10")
        finally:
            ranged.close()

    def test_optional_geometry_is_rendered_and_unsafe_source_url_is_omitted(self):
        self.report["dataset"]["source_url"] = "javascript:alert(1)"
        (self.temp / "report.json").write_text(json.dumps(self.report))
        response = self.client.get("/benchmarks/results.json")
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["dataset"]["source_url"], "")
        self.assertEqual(payload["hero"]["line_start"], [0.4, 0.2])
        self.assertEqual(payload["hero"]["crossing_s"], 1.5)

    def test_missing_report_is_safe_and_media_is_not_exposed(self):
        (self.temp / "report.json").unlink()
        page = self.client.get("/benchmarks")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"No curated benchmark report", page.data)
        self.assertEqual(self.client.get("/benchmarks/results.json").status_code, 404)
        self.assertEqual(self.client.get("/benchmarks/media/clear").status_code, 404)

    def test_bad_report_and_path_traversal_fail_closed(self):
        self.report["assets"]["escape"] = "../secret.mp4"
        outside = Path(tempfile.mkdtemp()) / "secret.mp4"
        outside.write_bytes(b"secret")
        (self.temp / "report.json").write_text(json.dumps(self.report))
        self.assertEqual(self.client.get("/benchmarks/media/escape").status_code, 404)
        self.report["assets"]["escape"] = "clips/link.mp4"
        try:
            (self.temp / "clips" / "link.mp4").symlink_to(outside)
        except OSError:
            self.skipTest("symlinks unavailable")
        (self.temp / "report.json").write_text(json.dumps(self.report))
        self.assertEqual(self.client.get("/benchmarks/media/escape").status_code, 404)
        self.report["assets"]["clear"] = "runtime/trace.jsonl"
        (self.temp / "report.json").write_text(json.dumps(self.report))
        self.assertEqual(self.client.get("/benchmarks/results.json").status_code, 200)
        self.assertEqual(self.client.get("/benchmarks/media/clear").status_code, 404)

    def test_none_delivery_bound_is_valid_for_missed_run(self):
        self.report["runs"][0]["delivery_bound_s"] = None
        (self.temp / "report.json").write_text(json.dumps(self.report))
        self.assertEqual(self.client.get("/benchmarks/results.json").status_code, 200)

    def test_app_before_request_auth_still_applies(self):
        app = Flask(__name__)
        app.jinja_loader = DictLoader({"benchmarks.html": "safe"})

        @app.before_request
        def deny():
            return "denied", 401

        register_benchmark_showcase(app, self.temp)
        self.assertEqual(app.test_client().get("/benchmarks").status_code, 401)

    def test_invalid_types_are_not_rendered_or_served(self):
        self.report["runs"][0]["hits"] = "1"
        (self.temp / "report.json").write_text(json.dumps(self.report))
        self.assertEqual(self.client.get("/benchmarks").status_code, 200)
        self.assertIn(b"No curated benchmark report", self.client.get("/benchmarks").data)
        self.assertEqual(self.client.get("/benchmarks/results.json").status_code, 404)

    def test_known_miss_comparison_annotation_is_hash_bound(self):
        video = self.temp / "clips" / "clear.mp4"
        annotation = {"schema_version": 1, "video_sha256": hashlib.sha256(video.read_bytes()).hexdigest(),
                      "run_id": "miss", "duration_s": 1.0,
                      "frames": [{"t": .1, "tracks": [], "decisions": []}],
                      "events": [{"id": "expected-1", "t": .1, "end_t": .5, "track_id": None,
                                  "label": "expected crossing", "kind": "expected", "reason": "reviewed reference"}],
                      "geometry": {"lines": [], "fences": []}}
        (self.temp / "comparison.json").write_text(json.dumps(annotation))
        self.report["comparison"] = {"title": "Known miss", "description": "Reviewed miss.",
                                      "video_asset": "clear", "annotation_file": "comparison.json"}
        (self.temp / "report.json").write_text(json.dumps(self.report))
        self.assertEqual(self.client.get("/benchmarks/comparison/annotations.json").status_code, 200)
        video.write_bytes(b"changed")
        self.assertEqual(self.client.get("/benchmarks/comparison/annotations.json").status_code, 409)


if __name__ == "__main__":
    unittest.main()
