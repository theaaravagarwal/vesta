import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from evaluation.fetch_crossing_corpus import (
    _trusted_source_url,
    existing_media_bytes,
    main,
    recorded_asset_hashes,
    select_urls,
)


def _url(date: str, camera: str, start: str = "10-00-00") -> str:
    name = f"{date}.{start}.10-05-00.school.G{camera}.r13.avi"
    return f"https://mevadata-public-01.s3.amazonaws.com/drops-123-r13/{date}/10/{name}"


class FetchCrossingCorpusTests(unittest.TestCase):
    def test_source_urls_are_allowlisted(self):
        self.assertTrue(_trusted_source_url(_url("2018-03-07", "339")))
        self.assertFalse(_trusted_source_url("https://example.invalid/clip.avi"))
        self.assertFalse(_trusted_source_url(_url("2018-03-07", "339") + "?download=1"))

    def test_default_stage_groups_are_disjoint_by_camera_and_date(self):
        dates = ("2018-03-07", "2018-03-09", "2018-05-14", "2018-05-16")
        urls = [_url(date, camera) for date in dates for camera in ("339", "419", "424", "336", "639", "420", "330")]
        development = select_urls(urls, stage="dev", count_per_view=1)
        held_out = select_urls(urls, stage="held_out", count_per_view=1)
        self.assertTrue({row["camera"] for row in development}.isdisjoint(row["camera"] for row in held_out))
        self.assertTrue({row["date"] for row in development}.isdisjoint(row["date"] for row in held_out))

    def test_held_out_rejects_development_only_view(self):
        with self.assertRaisesRegex(ValueError, "development-only"):
            select_urls([_url("2018-03-07", "339"), _url("2018-05-14", "339")],
                        stage="held_out", views=("339",), count_per_view=1)

    def test_existing_media_is_counted_once_when_resuming(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            media = root / "clip.avi"
            media.write_bytes(b"1234")
            (root / "crossing-dev.json").write_text(json.dumps({"bytes": 999999}))
            (root / "contact-sheets").mkdir()
            (root / "contact-sheets" / "clip.jpg").write_bytes(b"sheet")
            self.assertEqual(existing_media_bytes(root), 4)
            # A second invocation sees the same file and must not add its size.
            self.assertEqual(existing_media_bytes(root), 4)

    def test_main_can_resume_at_cap_without_double_counting(self):
        dates = ("2018-03-07", "2018-03-09", "2018-05-14", "2018-05-16")
        urls = [_url(date, camera) for date in dates for camera in ("336", "339", "419")]

        def fake_download(url, destination, *, remaining, deadline=None):
            if not destination.exists():
                destination.write_bytes(b"0123456789")

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "corpus"
            url_list = Path(temporary) / "urls.txt"
            url_list.write_text("\n".join(urls) + "\n")
            args = ["--stage", "dev", "--count-per-view", "1", "--download",
                    "--max-bytes", "30", "--url-list", str(url_list),
                    "--dataset-root", str(root), "--ffprobe", "/opt/ffprobe",
                    "--ffmpeg", "/opt/ffmpeg", "--cycle-ledger", str(Path(temporary) / "cycle.json")]
            with patch("evaluation.fetch_crossing_corpus.download", side_effect=fake_download), \
                 patch("evaluation.fetch_crossing_corpus._probe", return_value={"duration_s": 300}):
                self.assertEqual(main(args), 0)
                self.assertEqual(main(args), 0)
            self.assertEqual(existing_media_bytes(root), 30)
            manifest = json.loads((root / "crossing-dev.json").read_text())
            self.assertEqual(manifest["tooling"], {"ffprobe": "/opt/ffprobe", "ffmpeg": "/opt/ffmpeg"})

    def test_existing_asset_must_match_recorded_checksum(self):
        dates = ("2018-03-07", "2018-03-09", "2018-05-14", "2018-05-16")
        urls = [_url(date, camera) for date in dates for camera in ("336", "339", "419")]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "corpus"
            root.mkdir()
            source_name = "2018-03-07.10-00-00.10-05-00.school.G336.r13.avi"
            (root / source_name).write_bytes(b"local-file")
            (root / "prior.json").write_text(json.dumps({"assets": [{
                "path": source_name, "sha256": "0" * 64
            }]}))
            url_list = Path(temporary) / "urls.txt"
            url_list.write_text("\n".join(urls) + "\n")
            self.assertEqual(recorded_asset_hashes(root)[source_name], "0" * 64)
            with self.assertRaisesRegex(ValueError, "checksum changed"):
                main(["--stage", "dev", "--count-per-view", "1", "--url-list", str(url_list),
                      "--dataset-root", str(root), "--max-bytes", "30"])

    def test_insufficient_source_date_groups_fail_closed(self):
        urls = [_url("2018-03-07", camera) for camera in ("339", "419", "424", "336", "639", "420")]
        with self.assertRaisesRegex(ValueError, "two source date groups"):
            select_urls(urls, stage="dev", count_per_view=1)


if __name__ == "__main__":
    unittest.main()
