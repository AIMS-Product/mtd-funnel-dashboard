import unittest

from aggregates import vp_appointment_bookings
from build import VPHQ_REP_RULE, preliminary_bucket, title_bucket

BELLA = "user_1ramZWt0VWCNvVmokoHMMimxJQvIivFjFyvzlnm6wRZ"
DANNY = "user_DxnO9h9AtM0TNt2zNbP7tlN5m68OUiKKcE5z9u0NV1H"


class NewVpCloserCalls(unittest.TestCase):
    def setUp(self):
        self.meeting = {"id": "m1", "lead_id": "l1", "user_id": BELLA, "provider_calendar_type": "google",
                        "provider_calendar_event_id": "g1", "date_created": "2026-12-08T19:00:00Z",
                        "starts_at": "2026-12-09T14:30:00Z", "status": "completed"}
        self.lead = {"display_name": "Example Prospect", "business_line": "Vendingpreneurs (VP)"}

    def test_next_steps_template_counts_for_the_rep_on_the_calendar(self):
        for title in ("Vendingpreneurs - Next Steps with Example and Bella Gregori",
                      "Vendingpreneurs - Next Steps (Priority) with Example and Bella Gregori"):
            event = dict(self.meeting, title=title)
            self.assertEqual(preliminary_bucket(event), "Lane 2")
            self.assertEqual(title_bucket(event, self.lead), ("Lane 2", None, VPHQ_REP_RULE))

    def test_name_must_match_the_calendar_owner(self):
        event = dict(self.meeting, title="Vendingpreneurs - Next Steps with Example and Bella Gregori")
        self.assertEqual(preliminary_bucket(dict(event, user_id=DANNY)), "")
        self.assertEqual(preliminary_bucket(dict(event, user_id="someone_else")), "")
        self.assertEqual(preliminary_bucket(dict(event, provider_calendar_event_id=None)), "")
        self.assertEqual(title_bucket(event, dict(self.lead, business_line="Another offer")), ("", None, None))
        self.assertEqual(preliminary_bucket(dict(event, title="Canceled: " + event["title"])), "")

    def test_consultation_counts_for_roster_closers_only(self):
        row = {"appointment_closer": BELLA, "business_line": "Vendingpreneurs (VP)", "bucket": "Marketing",
               "rule": "", "booked_date_pt": "2026-12-08"}
        users = {BELLA: "Bella Gregori"}
        self.assertEqual(vp_appointment_bookings([row], users), [])
        roster = frozenset({BELLA})
        self.assertEqual(vp_appointment_bookings([row], users, shared_closer_ids=roster)[0]["owner"], BELLA)
        next_steps = dict(row, bucket="Lane 2", rule=VPHQ_REP_RULE)
        self.assertEqual(len(vp_appointment_bookings([next_steps], users, shared_closer_ids=roster)), 1)
        # Unverified setter Lane 2 bookings still need shared evidence.
        self.assertEqual(vp_appointment_bookings([dict(row, bucket="Lane 2")], users, shared_closer_ids=roster), [])


if __name__ == "__main__":
    unittest.main()
