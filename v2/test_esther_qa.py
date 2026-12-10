import unittest
from copy import deepcopy
from lane2_booking_evidence import BookingEvidence
from aggregates import rollup
from build import choose_bucket_credits, verified_esther_qa

class EstherQaTest(unittest.TestCase):
    def test_marker_requires_the_verified_esther_identity_and_calendly_source(self):
        row = {"original_qa_marker": True, "attribution_source": "calendly_utm", "original_setter_id": "user_UPyg3oI9KcAWam5xykLT7YmzrbIWri8vHXLYNherkwZ"}
        self.assertTrue(verified_esther_qa(row))
        for changed in ({"original_qa_marker": False}, {"original_qa_marker": "true"}, {"attribution_source": "calendar_creator"}, {"original_setter_id": "user_other"}):
            self.assertFalse(verified_esther_qa({**row, **changed}))
    def test_verified_qa_repeat_credit_and_duplicate_protection(self):
        prior = {'id':'prior', 'lead_id':'lead', 'status':'completed', 'date_created':'2026-12-01T08:00:00Z', 'starts_at':'2026-12-02T09:00:00Z', 'provider_calendar_event_id':'original'}
        current = {'id':'current', 'lead_id':'lead', 'status':'upcoming', 'date_created':'2026-12-03T08:00:00Z', 'starts_at':'2026-12-04T09:00:00Z', 'provider_calendar_event_id':'next'}
        candidate = {'meeting_id':'current', 'lead_id':'lead', 'bucket':'Lane 2', 'qa_booking':True}
        self.assertEqual(len(choose_bucket_credits([candidate], [prior,current], {})[0]), 1)
        self.assertEqual(len(choose_bucket_credits([{**candidate,'qa_booking':False}], [prior,current], {})[0]), 0)
        self.assertEqual(len(choose_bucket_credits([candidate], [prior,{**current,'provider_calendar_event_id':'original'}], {})[0]), 0)
        self.assertEqual(len(choose_bucket_credits([candidate], [prior,{**current,'status':'canceled'}], {})[0]), 0)
    def test_qa_marker_must_match_original_reschedule_chain(self):
        original = {'schema_version':'lane2.booking_evidence.preview.v1','decision':'verified','status':'canceled','booking_id':'a','original_booking_id':'a','close_lead_id':'lead','close_meeting_id':'old','scheduled_at':'2026-12-03T10:00:00Z','original_booked_at':'2026-12-01T10:00:00Z','offer':'VP','original_setter_id':'user_esther','original_setter_name':'Esther','attribution_source':'calendly_utm','original_qa_marker':True}
        replacement = {**original,'status':'active','booking_id':'b','close_meeting_id':'new','scheduled_at':'2026-12-04T10:00:00Z'}
        meeting = {'id':'new','lead_id':'lead','status':'upcoming','starts_at':replacement['scheduled_at']}
        self.assertIsNotNone(BookingEvidence([original,replacement]).resolve(meeting)[0])
        self.assertIsNone(BookingEvidence([{**original,'original_qa_marker':False},replacement]).resolve(meeting)[0])
    def test_qa_subtotal_is_within_lane2(self):
        row = {'bucket':'Lane 2','qa_booking':True,'showed':False,'qualified':False}
        totals = rollup([row], [], lambda _: 'Esther')[0]
        self.assertEqual((totals['bookings'], totals['lane2'], totals['qa_bookings']), (1,1,1))
