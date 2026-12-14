"""No network or customer records needed to exercise Joe's Action."""
from copy import deepcopy
from datetime import date, datetime
from hashlib import sha256
import json
import unittest
from unittest.mock import patch

import joint_team_report as report

START = date(2026,12,7)
END = date(2026,12,13)
KEY = f"{START}/{END}"
AT = "2026-12-14T01:00:00-08:00"


def fixture():
    names = ["New Closer","No Activity"]
    active = [5,2,1,2,1,2,1,12500]
    historical = [1,1,0,0,0,0,0,0]
    team = [6,3,1,2,1,2,1,12500]
    rows = [active,[0]*8,historical,team]
    owners = [*names,"historical","team"]
    def rates(x):
        return dict(booked=x[0],wins=x[5],qualified_shown=x[4],qualified_wins=x[6],
                    total_rate=report.rate(x[5],x[0]),qualified_rate=report.rate(x[6],x[4]))
    groups = {n:dict(booked=v[0],wins=v[5],rate=report.rate(v[5],v[0]))
              for n,v in zip(owners,rows)}
    def detail(n,v):
        return dict(name=n,rep_owner_id=n,revenue=v[7],shown=v[1],no_shows=v[2],
                    qualified=v[3],qualified_shown=v[4],deals=v[5])
    pub = dict(roster=names, cutoff=AT, release_id="b"*24, rules_version="example")
    common = dict(version=report.VERSION, team=rates(team),historical=rates(historical),
                  start="2026-12-01",cutoff=AT,reps=dict(zip(names,map(rates,rows))),
                  targets={"total":15,"qualified":25})
    rep = dict(publication=pub,closer_rates=common,
               reps=[detail(n,v) for n,v in zip(names,rows)],
               historical_closers=detail("historical",historical),
               total_revenue=12500,total_deals=2,total_shown=3,total_no_shows=1,
               total_qualified=2,total_qualified_shown=1,
               first_call_leads=[dict(day=str(END),shown=i<3,rep_id="retired" if i==2 else names[0]) for i in range(4)],
               team_financial_details=dict(closed_leads=[
                   dict(date_won=str(START),opportunity_id=n,owner_id=names[0]) for n in (1,2)]),
               pip_close_rate=dict(status="verified_scope",unresolved_candidates=0,
                   source_cutoff=AT,selected=dict(start="2026-12-01",end="2026-12-14",
                                                   cutoff=AT,groups=groups)),
               team_periods=dict(version=1,cutoff=AT,roster=names,fields=list(report.FIELDS),
                                 ranges={KEY:rows,"2026-12-01/2026-12-14":deepcopy(rows)}))
    mtd = dict(publication=deepcopy(pub),closer_rates=deepcopy(common),
               totals=dict(revenue=12500,closed_won=2,showed=3,no_shows=1,
                           qualified=2,qualified_shown=1,qualified_wins=1))
    del mtd["closer_rates"]["reps"]["No Activity"]
    return rep,mtd


class ReportTests(unittest.TestCase):
    def test_new_roster_and_separate_denominators(self):
        r,m=fixture()
        rows=report.select(r,m,START,END)
        csv=report.render(rows,{"New Closer":2,"No Activity":1},START,END,
                          r["publication"],datetime.fromisoformat(AT))
        by_name={x[0]:x for x in csv if x}
        self.assertEqual(by_name["TOTAL"][8:12],[6,4,3,1])
        self.assertEqual(by_name["TOTAL"][-2:],["33.3%","100.0%"])
        self.assertEqual(by_name["New Closer"][6],"$2,800")
        self.assertEqual(by_name["No Activity"][-2:],["—","—"])
        self.assertEqual(by_name["Historical"][6],"—")
        self.assertEqual(by_name["TOTAL"][6],"$4,200")

    def test_no_partial_or_mixed_reports(self):
        for mutation in (
            lambda r,m:m["closer_rates"]["team"].update(booked=4),
            lambda r,m:r["team_periods"].update(cutoff="different"),
            lambda r,m:r["team_periods"]["ranges"].pop(KEY),
            lambda r,m:r["team_periods"]["ranges"][KEY][0].__setitem__(0,4),
            lambda r,m:r["team_periods"]["ranges"]["2026-12-01/2026-12-14"][0].__setitem__(0,4),
            lambda r,m:r["pip_close_rate"].update(unresolved_candidates=1),
            lambda r,m:r["first_call_leads"].pop(),
            lambda r,m:r["first_call_leads"][0].update(rep_id="retired"),
            lambda r,m:r["team_financial_details"]["closed_leads"].pop(),
        ):
            r,m=fixture()
            mutation(r,m)
            with self.assertRaises(ValueError):
                report.select(r,m,START,END)

    def test_immutable_release(self):
        r,m=fixture()
        payload=[json.dumps(x).encode() for x in (r,m)]
        pointer=dict(r["publication"],files={k:sha256(v).hexdigest()
                                             for k,v in zip(("rep.json","mtd.json"),payload)})
        with patch.object(report,"fetch",side_effect=[json.dumps(pointer),*payload]):
            self.assertEqual(report.release(),(r,m))
        with patch.object(report,"fetch",side_effect=[json.dumps(pointer),payload[0],b"{}"]):
            with self.assertRaisesRegex(ValueError,"hash"):
                report.release()

    def test_missing_pipeline_is_not_zero(self):
        r,m=fixture()
        rows=report.select(r,m,START,END)
        with self.assertRaisesRegex(ValueError,"pipeline"):
            report.render(rows,{},START,END,r["publication"],datetime.fromisoformat(AT))
