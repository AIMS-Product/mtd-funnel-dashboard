import json,sys,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parent))
from aggregates import vp_appointment_bookings
from outcome_core import HistoryReader
from publish_shadow import public_data, render_report, TOTAL_FIELDS


class SharedPublicationTests(unittest.TestCase):
    def test_marketing_view_uses_booking_credit_at_each_level(self):
        totals = dict(leads_created=10, bookings=9, marketing=3, lane2=4, social_dms=2,
                      showed=4, qualified=3, closed_won=2, revenue=3000, occurred_calls=6)
        campaign = dict(totals, value='Mixed campaign', bookings=6, marketing=2)
        setter = dict(totals, value='Lane 2 setter', bookings=4, marketing=0)
        channel = dict(totals, channel='YouTube', drilldowns=[campaign], setters=[setter], packages=[])
        report = {
            'totals': totals, 'channels': [channel], 'period': '2026-12-01 through 2026-12-08 PT',
            'generated_at': '2026-12-08T09:00:00-08:00', 'vendhub_arr': 0,
            'goals': {'bookings': 100, 'revenue': 10000, 'channels': {'YouTube': 50}},
            'progress': {'day': 8, 'days': 31, 'working_elapsed': 6, 'working_days': 23},
        }
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'mtd.html'
            render_report(report, output)
            html = output.read_text()

        self.assertIn('id="marketing-bookings-only" type="checkbox" role="switch"', html)
        self.assertEqual(html.count('data-marketing-text="3">9</span>'), 3)
        self.assertIn('data-marketing-text="2">6</span>', html)
        self.assertIn('data-marketing-text="12">35</span>', html)
        self.assertIn('data-marketing-text="0">4</span>', html)
        self.assertIn('data-marketing-text="Marketing 3">Marketing 3 · Lane 2 4 · Social DMs 2</span>', html)
        self.assertIn('"bookings":9,"marketing":3,"lane2":4,"social_dms":2', html)

    def test_mtd_keeps_historical_appointment_credit_without_reassignment(self):
        rows=[{'owner':'old','business_line':'Vendingpreneurs (VP)','appointment_closer':'scott'},
              {'owner':'scott','business_line':'','appointment_closer':'eric'},
              {'owner':'scott','business_line':'Ben Kelly (BK)','appointment_closer':'scott'}]
        selected=vp_appointment_bookings(rows,{'scott':'Scott Seymour','eric':'Eric Piccione'})
        self.assertEqual(len(selected),2)
        self.assertEqual([row['owner'] for row in selected],['scott','eric'])

    def test_private_won_evidence_is_not_in_public_mtd(self):
        raw={'totals':{key:0 for key in TOTAL_FIELDS},'channels':[],'breakdowns':{},'period':'2026-11-01 through 2026-11-19 PT',
             'source_cutoff':'2026-11-19T13:45:00-08:00','generated_at':'2026-11-19T13:45:00-08:00','rules_version':'approved',
             'counted_meetings':0,'excluded_repeat_candidates':0,'won_rows':[{'lead_name':'PRIVATE-CUSTOMER','lead_id':'private-lead'}]}
        with tempfile.TemporaryDirectory() as tmp:
            source=Path(tmp)/'raw.json';source.write_text(json.dumps(raw));public=public_data(source)
        self.assertNotIn('won_rows',public);self.assertNotIn('PRIVATE-CUSTOMER',json.dumps(public))
