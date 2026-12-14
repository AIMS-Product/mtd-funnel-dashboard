"""Joe's team export. Only aggregated counts leave the runner."""
import argparse
import csv
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import math
from pathlib import Path
import re
import sys

import requests
from reporting import ROOT, PACIFIC

BASE = "https://raw.githubusercontent.com/AIMS-Product/rep-dashboard"
FIELDS = ("booked", "shown", "no_shows", "qualified", "qualified_shown", "wins",
          "qualified_wins", "revenue")
RATE_FIELDS = ("booked", "wins", "qualified_shown", "qualified_wins")
VERSION = "unique-first-call-and-qualified-show.v1"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def fetch(path):
    response = requests.get(f"{BASE}/{path}", timeout=60)
    response.raise_for_status()
    return response.content


def release(ref="main"):
    pointer = json.loads(fetch(f"{ref}/shared/current.json"))
    key = pointer["release_id"]
    require(re.fullmatch("[a-f0-9]{24}", key), "Invalid release key")
    base = f"{ref}/shared/releases/{key}"
    result = []
    for file in ("rep.json", "mtd.json"):
        raw = fetch(f"{base}/{file}")
        require(hashlib.sha256(raw).hexdigest() == pointer["files"][file], "Release hash mismatch")
        result.append(json.loads(raw))
    rep, mtd = result
    pub = rep["publication"]
    require(pub == mtd["publication"] and
            all(pub[k] == pointer[k] for k in ("release_id", "cutoff", "rules_version")),
            "Mixed joint releases")
    return rep, mtd


def rate(wins, denominator):
    return round(100 * wins / denominator, 2) if denominator else None


def verify_view(rep, mtd, names, cutoff):
    pip = rep["pip_close_rate"]
    a, b = rep["closer_rates"], mtd["closer_rates"]
    require(pip["status"] == "verified_scope" and not pip["unresolved_candidates"]
            and pip["source_cutoff"] == cutoff and a["version"] == VERSION
            and a["start"] == pip["selected"]["start"]
            and a["cutoff"] == pip["selected"]["cutoff"]
            and a["targets"] == {"total":15, "qualified":25}
            and {k:v for k,v in a.items() if k != "reps"} ==
                {k:v for k,v in b.items() if k != "reps"}, "Unverified joint period")
    require(set(names) == set(a["reps"]) and set(b["reps"]) <= set(names),
            "Mismatched roster")
    detail = {x["name"]: x for x in rep["reps"]}
    require(set(detail) == set(names), "Missing rep")
    rows = {}
    for name in [*names, "Historical", "Team"]:
        r = a["reps"][name] if name in names else a[name.lower()]
        if name in names:
            other = b["reps"].get(name)
            require(other == r or (other is None and not any(r.values())),
                    "Rep and MTD closer rates differ")
        owner = detail[name]["rep_owner_id"] if name in names else name.lower()
        group = pip["selected"]["groups"][owner]
        require((r["booked"], r["wins"], r["total_rate"]) ==
                (group["booked"], group["wins"], group["rate"]) and
                r["qualified_rate"] == rate(r["qualified_wins"], r["qualified_shown"]),
                "Closer denominator mismatch")
        if name == "Team":
            d = {k: rep["total_"+k] for k in ("revenue","shown","no_shows","qualified","qualified_shown","deals")}
            t = mtd["totals"]
            require(all(t[k] == d[v] for k,v in (("revenue","revenue"), ("showed","shown"),
                        ("no_shows","no_shows"), ("qualified","qualified"), ("closed_won","deals"),
                        ("qualified_shown","qualified_shown"))) and t["qualified_wins"] == r["qualified_wins"],
                    "Joint team totals differ")
        else:
            d = detail.get(name, rep["historical_closers"])
        require(d["qualified_shown"] == r["qualified_shown"] and d["deals"] == r["wins"],
                "Qualifier or win disagreement")
        rows[name] = [r[k] if k in RATE_FIELDS else d[k] for k in FIELDS]
    return rows


def validate(names, values):
    require(len(values) == len(names)+2, "Incomplete groups")
    result = []
    for name, line in zip([*names, "Historical", "Team"], values):
        require(len(line) == len(FIELDS) and all(type(x) is int and x >= 0 for x in line[:-1])
                and type(line[-1]) in (int,float) and math.isfinite(line[-1]), "Invalid metrics")
        row = dict(zip(FIELDS, line), name=name)
        row["occurred"] = row["shown"] + row["no_shows"]
        require(row["qualified_shown"] <= row["shown"] and row["qualified_wins"] <= row["wins"]
                and row["qualified"] <= row["occurred"], "Impossible counts")
        result.append(row)
    for k in FIELDS:
        require(abs(sum(r[k] for r in result[:-1]) - result[-1][k]) < 0.005,
                "Active plus historical must equal team for " + k)
    return result


def pipeline(names, now):
    from build import CloseReader, load_api_key
    sys.path.insert(0, str(ROOT.parent))
    import generate_team_report as legacy
    reader = CloseReader(load_api_key())
    counts, _ = legacy.fetch_open_qualified_by_closer(now, roster=names, get=reader.get)
    return counts


def money(n):
    return "$" + format(Decimal(str(n)).quantize(Decimal("1"), rounding=ROUND_HALF_UP), ",f")


def pct(n, d, places=1):
    if not d:
        return "—"
    value = Decimal(str(n))*100 / Decimal(str(d))
    return f"{value.quantize(Decimal(1).scaleb(-places),rounding=ROUND_HALF_UP):.{places}f}%"


def render(rows, counts, start, end, pub, now):
    names = [x["name"] for x in rows[:-2]]
    require(set(counts) == set(names) and all(type(n) is int and n >= 0 for n in counts.values()),
            "Incomplete pipeline")
    t = rows[-1]
    opens = sum(counts.values())
    out = [["## REPORT METADATA"], ["Report", "VendingPreneurs — Team Performance, Closers"],
           ["Start Date", start], ["End Date", end], ["Time zone", "America/Los_Angeles"],
           ["Joint release", pub["release_id"]], ["Source cutoff", pub["cutoff"]],
           ["Booking rules", pub["rules_version"]], ["Active closers", ", ".join(names)],
           ["Booked", "Unique first-call leads scheduled in the period across all outcomes. Keep the original slot for replacements."],
           ["Show rate", "Shows / (shows + no-shows)"],
           ["Qualification rate", "Distinct qualified leads by source / calls occurred"],
           ["Total close rate", "Won opportunities by date won / unique booked leads"],
           ["Qualified close rate", "Qualified wins by date won / qualified shows. Wins and shows can fall in different periods."],
           ["Pipeline snapshot PT", now.isoformat()],
           ["Pipeline", "Open qualified leads assigned within 30 days to active closers × $1,400. Historical pipeline excluded."],
           ["Revenue goal", "Unique booked leads × 13% × $7,000"], [],
           ["## TEAM KPI TILES"], ["Metric", "Actual", "Goal", "% of goal", "Detail"]]
    for label, amount, target, note in (
        ("Team revenue", t["revenue"], 910*t["booked"], f"{t['wins']} wins"),
        ("Team pipeline", opens*1400, 840000, f"{opens} open qualified leads")):
        out.append([label, money(amount), money(target), pct(amount,target,0), note])
    for label, num, den, target, note in (
        ("Show rate", "shown", "occurred", 75, "shows / outcomes"),
        ("Total close rate", "wins", "booked", 15, "wins / unique booked leads"),
        ("Qualified close rate", "qualified_wins", "qualified_shown", 25, "qualified wins / qualified shows")):
        out.append([label,pct(t[num],t[den]),f"{target}%",pct(t[num],t[den]*target/100,0),
                    f"{t[num]}/{t[den]} {note}"])
    out.extend([[], ["## REP BREAKDOWN"],
                ["Rep","Revenue","Revenue Goal","% of Rev Goal","Closed Won","Avg Deal","Pipeline",
                 "Open Qualified Opps","Unique Booked Leads","Calls Occurred","Showed","No Show",
                 "Show %","Qualified","Qual %","Qualified Shows","Qualified Wins","Total Close Rate",
                 "Qualified Close Rate"]])
    for r in sorted(rows[:-2], key=lambda v:(-v["revenue"], -v["booked"], v["name"])) + rows[-2:]:
        n = opens if r is t else counts.get(r["name"])
        goal = 910*r["booked"]
        out.append(["TOTAL" if r is t else r["name"], money(r["revenue"]),money(goal),
                    pct(r["revenue"],goal,0),r["wins"],money(r["revenue"]/r["wins"]) if r["wins"] else "—",
                    money(n*1400) if n is not None else "—", n if n is not None else "—",
                    r["booked"],r["occurred"],r["shown"],r["no_shows"],pct(r["shown"],r["occurred"]),
                    r["qualified"],pct(r["qualified"],r["occurred"]),r["qualified_shown"],r["qualified_wins"],
                    pct(r["wins"],r["booked"]),pct(r["qualified_wins"],r["qualified_shown"])])
    out.extend([[], ["## RECONCILIATION"], ["Group",*FIELDS]])
    for label, group in (("Active closers", rows[:-2]), ("Historical closers",rows[-2:-1]), ("All closers",[t])):
        out.append([label,*[sum(r[k] for r in group) for k in FIELDS]])
    return out


def select(rep, mtd, start, end):
    pub = rep["publication"]
    names = pub["roster"]
    cutoff = datetime.fromisoformat(pub["cutoff"])
    require(cutoff.tzinfo and end <= cutoff.astimezone(PACIFIC).date(), "Incomplete reporting period")
    require(len(set(names)) == len(names) and names and
            all(re.fullmatch(r"[\w][\w .’'\-]*", name) and name not in ("Team", "Historical", "TOTAL")
                for name in names), "Invalid closer name")
    feed = rep.get("team_periods")
    require(feed and feed["version"] == 1 and feed["cutoff"] == pub["cutoff"]
            and feed["roster"] == names and tuple(feed["fields"]) == FIELDS,
            "Missing or inconsistent joint period export")
    ranges = feed["ranges"]
    # Require parity for all overlapping, independently published reference periods.
    for key in (None, *rep.get("weeks", {})):
        a = rep if key is None else rep["weeks"][key]
        b = mtd if key is None else mtd.get("weeks", {}).get(key)
        if b is None:
            require(key in mtd.get("unconfirmed_weeks", []), "Missing MTD period")
            continue
        verified = verify_view(a,b,names,pub["cutoff"])
        interval = a["pip_close_rate"]["selected"]
        control = ranges[interval["start"]+"/"+interval["end"]]
        for name, values in zip([*names,"Historical","Team"], control, strict=True):
            require(all(abs(x-y) < 0.005 for x,y in zip(values,verified[name],strict=True)),
                    "Joint date-range export differs from published reporting")
    key = f"{start}/{end}"
    require(key in ranges, "Requested dates unavailable in this release")
    rows = validate(names,ranges[key])
    # Independent check on the custom period using published first-call and win details.
    # Monthly detail is complete only within the release month.
    if str(start) >= rep["closer_rates"]["start"]:
        calls = [x for x in rep["first_call_leads"] if str(start) <= x["day"] <= str(end)]
        deals = [x for x in rep["team_financial_details"]["closed_leads"]
                 if str(start) <= x["date_won"][:10] <= str(end)]
        require(len(calls) == rows[-1]["occurred"] and
                sum(bool(x["shown"]) for x in calls) == rows[-1]["shown"] and
                len({x["opportunity_id"] for x in deals}) == rows[-1]["wins"],
                "Selected range differs from the published call or win details")
        owners = {r["rep_owner_id"]:r["name"] for r in rep["reps"]}
        for row in rows[:-1]:
            own_calls = [x for x in calls if owners.get(x["rep_id"], "Historical") == row["name"]]
            own_wins = [x for x in deals if owners.get(x["owner_id"], "Historical") == row["name"]]
            require(len(own_calls) == row["occurred"] and
                    sum(bool(x["shown"]) for x in own_calls) == row["shown"] and
                    len(own_wins) == row["wins"], "Selected closer credit differs from the Rep Dashboard")
    return rows


def resolve(start, end, now):
    rep, mtd = release()
    key = f"{start}/{end}"
    if key not in rep.get("team_periods",{}).get("ranges",{}) and end < now.date():
        # Use a single historical release, never add daily or monthly distinct totals.
        until = datetime.combine(end + timedelta(days=2), datetime.min.time(), PACIFIC)
        response = requests.get("https://api.github.com/repos/AIMS-Product/rep-dashboard/commits",
            params={"path":"shared/current.json", "sha":"main", "until":until.isoformat(), "per_page":1},
            timeout=60)
        response.raise_for_status()
        history = response.json()
        require(history and re.fullmatch("[a-f0-9]{40}",history[0]["sha"]), "No archived release")
        rep, mtd = release(history[0]["sha"])
    cutoff = datetime.fromisoformat(rep["publication"]["cutoff"])
    require(cutoff.tzinfo is not None, "Unzoned cutoff")
    require(end == now.date() or cutoff.astimezone(PACIFIC).date() > end,
            "Wait for the first release covering the entire final day")
    return select(rep,mtd,start,end), rep["publication"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start",required=True)
    parser.add_argument("--end",required=True)
    parser.add_argument("--output-dir",type=Path,default=ROOT.parent/"reports")
    args = parser.parse_args()
    start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)
    now = datetime.now(PACIFIC)
    require(str(start) == args.start and str(end) == args.end and start <= end <= now.date(),
            "Choose inclusive YYYY-MM-DD Pacific dates, ending no later than today")
    rows, pub = resolve(start,end,now)
    now = datetime.now(PACIFIC)
    counts = pipeline(pub["roster"],now)
    report = render(rows,counts,start,end,pub,now)
    out = args.output_dir / f"team_report_{start}_{end}.csv"
    out.parent.mkdir(parents=True,exist_ok=True)
    tmp = out.with_suffix(".csv.tmp")
    with tmp.open("w",encoding="utf-8-sig",newline="") as f:
        csv.writer(f).writerows(report)
    tmp.replace(out)
    print(f"Verified {pub['release_id']} through {pub['cutoff']}. Wrote {out.name}")


if __name__ == "__main__":
    main()
