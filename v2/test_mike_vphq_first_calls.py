import unittest

from aggregates import MIKE_VPHQ_CLOSER_ID, vp_appointment_bookings
from build import (MIKE_DIRECT_RULE, MIKE_PRIORITY_RULE, choose_bucket_credits,
                   preliminary_bucket, title_bucket)
from outcome_core import occurred_dataset, rate


class MikeVphqFirstCalls(unittest.TestCase):
    def setUp(self):
        self.meeting = {
            "id": "meeting-first",
            "lead_id": "first",
            "user_id": MIKE_VPHQ_CLOSER_ID,
            "provider_calendar_type": "google",
            "provider_calendar_event_id": "google-first",
            "date_created": "2026-11-30T19:00:00Z",
            "starts_at": "2026-12-02T18:30:00Z",
            "status": "completed",
        }
        self.lead = {"display_name": "Example Prospect", "business_line": "Vendingpreneurs (VP)"}

    def test_priority_and_direct_templates_require_the_vphq_account(self):
        for title, bucket, rule in [
            ("Vendingpreneurs - Next Steps (Priority) with Example and Mike Hoffmann", "Lane 2", MIKE_PRIORITY_RULE),
            ("Example Prospect and Mike Hoffmann", "Marketing", MIKE_DIRECT_RULE),
        ]:
            with self.subTest(title=title):
                event = dict(self.meeting, title=title)
                self.assertEqual(preliminary_bucket(event), bucket)
                self.assertEqual(title_bucket(event,self.lead), (bucket,None,rule))
                self.assertEqual(preliminary_bucket(dict(event,user_id="other")), "")
                self.assertEqual(preliminary_bucket(dict(event,provider_calendar_event_id=None)), "")
                self.assertEqual(title_bucket(event,dict(self.lead,business_line="Another offer")), ("",None,None))
        self.assertEqual(title_bucket(dict(self.meeting,title="Internal sync and Mike Hoffmann"),self.lead),
                         ("",None,None))

    def test_approved_appointment_gets_mike_credit(self):
        candidate = {"appointment_closer": MIKE_VPHQ_CLOSER_ID, "business_line": "Vendingpreneurs (VP)",
                     "bucket": "Marketing", "rule": MIKE_DIRECT_RULE, "booked_date_pt": "2026-12-02"}
        users = {MIKE_VPHQ_CLOSER_ID: "Mike Hoffman", "old_account": "Mike Hoffman"}
        self.assertEqual(vp_appointment_bookings([candidate],users)[0]["owner"], MIKE_VPHQ_CLOSER_ID)
        self.assertEqual(vp_appointment_bookings([dict(candidate,appointment_closer="old_account")],users), [])

    def test_direct_template_still_applies_repeat_call_filter(self):
        prior = dict(self.meeting,id="prior",starts_at="2026-12-01T18:30:00Z")
        candidate = {"meeting_id":self.meeting["id"],"lead_id":self.meeting["lead_id"],"bucket":"Marketing","rule":MIKE_DIRECT_RULE}
        self.assertEqual(choose_bucket_credits([candidate],[prior,self.meeting],{})[0], [])
        self.assertEqual(choose_bucket_credits([candidate],[self.meeting],{})[0], [candidate])

    def test_existing_show_rate_excludes_cancellations_and_rebooked_outcomes(self):
        rows = [
            dict(meeting_id=str(i),lead_id=str(i),channel="Unknown",status=status,outcome=outcome,qualified=False)
            for i,(status,outcome) in enumerate([
                ("completed","Completed"), ("completed","No Show"), ("completed","No Show"),
                ("canceled","Completed"), ("completed","Cancelled"), ("completed","Rescheduled"),
            ])
        ]
        counts = occurred_dataset({"rows":rows})["totals"]
        self.assertEqual((counts["showed"],counts["no_shows"],counts["occurred_calls"]),(1,2,3))
        self.assertEqual(rate(counts["showed"],counts["occurred_calls"]),33.3)
