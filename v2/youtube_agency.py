#!/usr/bin/env python3
"""Render the organic YouTube dashboard from an accepted MTD V2 release."""

import argparse
from datetime import date, datetime
import hashlib
from html import escape
import json
import math
from pathlib import Path
import re
from string import Template
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen

from install_shared_entrypoint import PUBLICATION_ROOT
from reporting import PACIFIC


ROOT = Path(__file__).resolve().parent
DEFAULT_OUTPUT = ROOT / "public" / "youtube-agency.html"
SOURCE = "YouTube"
METRICS = {
    "leads_created": ("Leads created", "Attributed to YouTube in MTD V2"),
    "bookings": ("Calls booked", "By booking creation date"),
    "occurred_calls": ("Calls occurred", "Completed or no-show calls"),
    "showed": ("Calls shown", "Calls marked completed"),
    "qualified": ("Qualified leads", "Distinct qualified leads with an occurred call"),
    "closed_won": ("Closed won", "By opportunity won date"),
    "revenue": ("Revenue", "From closed-won opportunities"),
}
RATE_METRICS = {"showed", "qualified", "closed_won"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, help="Saved MTD V2 monthly aggregate JSON")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Local HTML output")
    args = parser.parse_args()

    try:
        if args.snapshot and args.snapshot.resolve() == args.output.resolve():
            raise ValueError("The snapshot and output must be different files.")
        report = json.loads(args.snapshot.read_bytes()) if args.snapshot else load_release()
        html = render(report, status="Saved snapshot" if args.snapshot else "MTD V2 release")
        write_html(args.output, html)
    except (KeyError, TypeError, ValueError, OSError) as error:
        parser.exit(1, f"Could not build the YouTube agency dashboard: {error}\n")
    print(args.output.resolve())


def load_release(read=None):
    """Read the published pointer once and verify its immutable MTD artifact."""
    read = read or read_url
    root = PUBLICATION_ROOT.rstrip("/") + "/"
    pointer = json.loads(read(root + "current.json"))
    release = pointer.get("release_id", "")
    digest = pointer.get("files", {}).get("mtd.json", "")
    if (pointer.get("schema_version") != 2 or not re.fullmatch(r"[a-f0-9]{24}", release)
            or not re.fullmatch(r"[a-f0-9]{64}", digest)):
        raise ValueError("Invalid MTD V2 release pointer.")
    payload = read(f"{root}releases/{release}/mtd.json")
    if hashlib.sha256(payload).hexdigest() != digest:
        raise ValueError("MTD V2 release checksum did not match.")
    report = json.loads(payload)
    if datetime.fromisoformat(pointer["cutoff"]) != datetime.fromisoformat(report["source_cutoff"]):
        raise ValueError("MTD V2 release and report cutoffs did not match.")
    return report


def read_url(url):
    request = Request(url, headers={"Cache-Control": "no-cache"})
    with urlopen(request, timeout=30) as response:
        return response.read()


def render(report, *, status):
    if report.get("metric_version") != "calls-occurred.v1" or report["view"]["kind"] != "month":
        raise ValueError("Use an MTD V2 monthly Calls Occurred aggregate snapshot.")
    cutoff = datetime.fromisoformat(report["source_cutoff"])
    if cutoff.utcoffset() is None:
        raise ValueError("The snapshot cutoff must include a time zone.")
    cutoff = cutoff.astimezone(PACIFIC)
    start = date.fromisoformat(report["view"]["start"])
    end = date.fromisoformat(report["view"]["end"])
    metrics = youtube_totals(report["channels"])
    occurred = metrics.get("occurred_calls", 0)

    rows = []
    for key, (label, description) in METRICS.items():
        value = metrics.get(key)
        total = "—"
        if value is not None:
            total = f"${value:,.0f}" if key == "revenue" else f"{value:,}"
        rate = f"{100 * value / occurred:.1f}%" if key in RATE_METRICS and occurred else "—"
        rows.append(
            f'<tr><th scope="row">{label}<small>{description}</small></th>'
            f'<td>{total}</td><td>{rate}</td></tr>'
        )

    # Snapshot strings never reach the page. Only formatted dates and selected numbers do.
    return Template((ROOT / "youtube_agency.html").read_text(encoding="utf-8")).substitute(
        month=f"{start:%B %Y}",
        period=f"{start:%b} {start.day} – {end:%b} {end.day}, {end.year}",
        cutoff=f"{cutoff:%b} {cutoff.day} at {cutoff:%-I:%M %p %Z}",
        status=escape(status),
        empty="" if metrics else '<p class="empty">This snapshot has no YouTube channel row.</p>',
        rows="\n".join(rows),
    )


def youtube_totals(channels):
    matches = [row for row in channels if row["channel"] == SOURCE]
    if not matches:
        return {}
    if len(matches) != 1:
        raise ValueError("The snapshot contains duplicate YouTube channel rows.")

    row = matches[0]
    selected = {}
    for key in METRICS:
        value = row[key]
        valid_count = type(value) is int and value >= 0
        valid_money = type(value) in (int, float) and math.isfinite(value)
        if not (valid_money if key == "revenue" else valid_count):
            raise ValueError(f"Invalid YouTube metric: {key}")
        selected[key] = value
    return selected


def write_html(output, html):
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent, delete=False) as temporary:
        path = Path(temporary.name)
        try:
            temporary.write(html)
            temporary.close()
            path.replace(output)
        finally:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
