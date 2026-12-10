from datetime import datetime, timezone
from hashlib import sha256
from unittest import TestCase
from unittest.mock import patch

import reviewed_lane2_appointments as reviewed
from lane2_booking_evidence import BookingEvidence


class ReviewedLane2AppointmentTests(TestCase):
    def setUp(self):
        self.cutoff = datetime(2026, 12, 7, 8, tzinfo=timezone.utc)
        self.meeting = {
            "id": "acti_exact", "lead_id": "lead_exact", "organization_id": "orga_exact",
            "provider_calendar_type": "google", "provider_calendar_event_id": "native-event",
            "starts_at": "2026-12-09T00:00:00Z", "date_created": "2026-12-04T18:00:00Z",
            "status": "upcoming", "user_id": "user_setter",
        }
        self.item = {
            "lead_id": "lead_exact", "setter_id": "user_setter", "setter_name": "Setter Name",
            "closer_id": "user_closer", "calendar_ref_sha256": sha256(b"native-event").hexdigest(),
            "scheduled_at": "2026-12-09T00:00:00Z", "booked_at": "2026-12-04T17:55:00Z",
            "required_provider_hold": None, "close_created_at": "2026-12-04T18:00:00Z",
        }
        patch_registry = patch.multiple(
            reviewed, REGISTRY={"verified_at": "2026-12-06T22:40:00Z", "close_organization_id": "orga_exact"},
            REVIEWED_ACTIVITIES={"acti_exact": self.item},
        )
        patch_registry.start()
        self.addCleanup(patch_registry.stop)

    def test_reviewed_booker_gets_original_date_and_approved_closer(self):
        source = reviewed.include_reviewed_setters(
            BookingEvidence(()), [self.meeting], self.cutoff, lambda _: {"business_line": reviewed.OFFER}
        )
        tracked, hold = source.resolve(self.meeting)
        self.assertIsNone(hold)
        self.assertEqual(tracked["original_booked_at"], self.item["booked_at"])
        self.assertEqual(
            reviewed.closer_for_reviewed_appointment(self.meeting, tracked, self.cutoff, {"user_closer"}),
            "user_closer",
        )
        self.assertIsNone(reviewed.closer_for_reviewed_appointment(self.meeting, tracked, self.cutoff, set()))

    def test_wrong_calendar_and_mismatched_provider_remain_excluded(self):
        for key,value in (("lead_id","lead_conflict"),("provider_calendar_event_id","wrong"),("organization_id","orga_other")):
            meeting = {**self.meeting, key: value}
            source = reviewed.include_reviewed_setters(
                BookingEvidence(()), [meeting], self.cutoff, lambda _: self.fail("unexpected lead read")
            )
            self.assertFalse(source.rows)
        source = reviewed.include_reviewed_setters(
            BookingEvidence(()), [self.meeting], self.cutoff, lambda _: {"business_line": "Another offer"}
        )
        self.assertFalse(source.rows)
        wrong_setter = {"offer": reviewed.OFFER, "original_setter_id": "user_conflict"}
        self.assertIsNone(reviewed.closer_for_reviewed_appointment(self.meeting, wrong_setter, self.cutoff, {"user_closer"}))

    def test_current_provider_decision_wins_and_canceled_close_stays_held(self):
        original = reviewed.include_reviewed_setters(
            BookingEvidence(()), [self.meeting], self.cutoff, lambda _: {"business_line": reviewed.OFFER}
        )
        replacement = reviewed.include_reviewed_setters(
            original, [self.meeting], self.cutoff, lambda _: self.fail("stronger evidence should be retained")
        )
        self.assertIs(original, replacement)
        self.assertEqual(original.resolve({**self.meeting, "status": "canceled"}), (None, "close_meeting_inactive"))
