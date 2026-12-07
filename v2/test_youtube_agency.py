import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from youtube_agency import load_release, render


CUTOFF = "2026-12-07T08:00:00-08:00"
YOUTUBE = {
    "channel": "YouTube",
    "leads_created": 48,
    "bookings": 21,
    "occurred_calls": 16,
    "showed": 12,
    "qualified": 8,
    "closed_won": 3,
    "revenue": 18750,
}


def monthly_report(channels):
    return {
        "metric_version": "calls-occurred.v1",
        "source_cutoff": CUTOFF,
        "view": {"kind": "month", "start": "2026-12-01", "end": "2026-12-07"},
        "channels": channels,
    }


class YouTubeAgencyTests(unittest.TestCase):
    def test_only_displays_organic_youtube_aggregates(self):
        organic = dict(YOUTUBE, drilldowns=[{"value": "internal-campaign"}])
        ads = dict(YOUTUBE, channel="YouTube Ads", revenue=987654)
        report = monthly_report([organic, ads])
        report["team"] = [{"value": "internal-roster"}]
        html = render(report, status="Saved snapshot")

        for value in ("$18,750", "75.0%", "50.0%", "18.8%", "Dec 7 at 8:00 AM PST"):
            self.assertIn(value, html)
        for value in ("$987,654", "internal-roster", "internal-campaign", "YouTube Ads"):
            self.assertNotIn(value, html)

    def test_missing_source_and_zero_denominator_are_distinct(self):
        missing = render(monthly_report([]), status="Saved snapshot")
        self.assertIn("no YouTube channel row", missing)
        zero = dict(YOUTUBE, occurred_calls=0, showed=0, qualified=0)
        html = render(monthly_report([zero]), status="Saved snapshot")
        self.assertNotIn("no YouTube channel row", html)
        self.assertIn("<td>0</td><td>—</td>", html)

    def test_rejects_duplicate_channel_and_incompatible_period(self):
        with self.assertRaisesRegex(ValueError, "duplicate YouTube"):
            render(monthly_report([YOUTUBE, YOUTUBE]), status="Saved snapshot")
        report = monthly_report([YOUTUBE])
        report["view"]["kind"] = "week"
        with self.assertRaisesRegex(ValueError, "monthly Calls Occurred"):
            render(report, status="Saved snapshot")

    def test_checks_live_release_digest_cutoff_and_path(self):
        report = monthly_report([YOUTUBE])
        payload = json.dumps(report).encode()
        release = "a" * 24
        pointer = {
            "schema_version": 2,
            "cutoff": CUTOFF,
            "release_id": release,
            "files": {"mtd.json": hashlib.sha256(payload).hexdigest()},
        }
        root = "https://aims-product.github.io/rep-dashboard/shared/"

        def read(url):
            if url == root + "current.json":
                return json.dumps(pointer).encode()
            self.assertEqual(url, f"{root}releases/{release}/mtd.json")
            return payload

        self.assertEqual(load_release(read), report)
        pointer["cutoff"] = "2026-12-07T07:30:00-08:00"
        with self.assertRaisesRegex(ValueError, "cutoffs did not match"):
            load_release(read)
        pointer["files"]["mtd.json"] = "b" * 64
        with self.assertRaisesRegex(ValueError, "checksum did not match"):
            load_release(read)
        pointer["release_id"] = "../unexpected"
        with self.assertRaisesRegex(ValueError, "Invalid MTD V2 release pointer"):
            load_release(read)

    def test_cli_replaces_html_only_after_valid_snapshot(self):
        script = Path(__file__).with_name("youtube_agency.py")
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / "mtd.json"
            output = Path(directory) / "report.html"
            snapshot.write_text(json.dumps(monthly_report([YOUTUBE])))
            command = [sys.executable, str(script), "--snapshot", str(snapshot), "--output", str(output)]
            subprocess.run(command, check=True, capture_output=True)
            original = output.read_bytes()
            self.assertIn(b"$18,750", original)

            snapshot.write_text(json.dumps(monthly_report([dict(YOUTUBE, revenue="invalid")])))
            error = subprocess.run(command, check=False, capture_output=True, text=True)
            self.assertNotEqual(error.returncode, 0)
            self.assertIn("Invalid YouTube metric: revenue", error.stderr)
            self.assertEqual(output.read_bytes(), original)
