"""Regression coverage for reading shared VP bookings with reassignment rules."""
import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

import build
import lane2_mtd_shared_source
from lane2_booking_evidence import BookingEvidence


class BookingCalculatorIntegrationTest(unittest.TestCase):
    cutoff = datetime(2026, 11, 23, tzinfo=timezone.utc)
    owner_field = f"custom.{build.LEAD_OWNER_FIELD}"

    def calculate(self, attribution_source, *, transferred=True, canceled=False, rescheduled=False,
                  assigned_name=("Christian", "Hartwell"), shared_closer_ids=frozenset(),
                  offer="Vendingpreneurs (VP)", verified=True):
        current = {
            "id": "acti_next", "lead_id": "lead_test", "user_id": "user_closer",
            "title": "Vendingpreneurs - Next Steps", "date_created": "2026-11-22T08:00:03Z",
            "starts_at": "2026-11-24T20:00:00Z", "status": "upcoming",
            "provider_calendar_type": "google", "provider_calendar_event_id": "replacement_event",
        }
        earlier = {
            **current, "id": "acti_earlier", "title": "Internal appointment",
            "date_created": "2026-11-10T08:00:03Z", "starts_at": "2026-11-11T20:00:00Z",
            "status": "completed", "provider_calendar_event_id": "earlier_event",
        }
        current_evidence = {
            "schema_version": "lane2.booking_evidence.preview.v1", "decision": "verified",
            "status": "canceled" if canceled else "active",
            "booking_id": "replacement" if rescheduled else "original",
            "original_booking_id": "original", "close_lead_id": "lead_test",
            "close_meeting_id": current["id"], "scheduled_at": current["starts_at"],
            "original_booked_at": "2026-11-22T07:59:58Z", "offer": "Vendingpreneurs (VP)",
            "attribution_source": attribution_source,
            "original_setter_name": "New Setter", "original_setter_id": "user_setter",
        }
        source_rows = [current_evidence] if verified else []
        meetings = [earlier, current]
        if rescheduled:
            original = {**current, "id": "acti_canceled", "status": "canceled",
                        "starts_at": "2026-11-23T20:00:00Z",
                        "provider_calendar_event_id": "canceled_event"}
            meetings.append(original)
            source_rows.append({**current_evidence, "status": "canceled", "booking_id": "original",
                                "close_meeting_id": original["id"], "scheduled_at": original["starts_at"]})
        evidence = BookingEvidence(source_rows)
        owner_field = self.owner_field

        class Reader:
            def meetings_created_in_window(self, *_):
                return meetings

            def meeting_history_for_leads(self, _):
                return meetings

            def pages(self, endpoint, params=None):
                if endpoint == "user/":
                    return [
                        {"id": "user_closer", "first_name": assigned_name[0], "last_name": assigned_name[1]},
                        {"id": "user_setter", "first_name": "New", "last_name": "Setter"},
                    ]
                return []

            def get(self, endpoint, params=None):
                return {
                    "id": "lead_test", "display_name": "Internal test",
                    owner_field: "user_setter",
                    f"custom.{build.RULES['lead_fields']['offer']}": offer,
                }

            def lead_booking_events(self, lead_id):
                if not transferred:
                    return []
                return [{
                    "id": "evt_verified_transfer", "date_created": "2026-11-15T12:00:00Z",
                    "date_updated": "2026-11-15T12:00:00Z", "changed_fields": [owner_field],
                    "previous_data": {owner_field: "user_old_setter"},
                    "data": {owner_field: "user_setter"},
                }]

        with patch.object(lane2_mtd_shared_source, "read_shared_bookings", return_value=evidence):
            return build.build_dataset(Reader(), self.cutoff, date(2026, 11, 1),
                                       shared_closer_ids=shared_closer_ids)

    def test_verified_outbound_with_active_pinned_closer_uses_the_same_scope(self):
        new_closer = {"assigned_name": ("Mike", "Hoffman"), "shared_closer_ids": frozenset({"user_closer"})}
        report = self.calculate("calendly_utm", **new_closer)
        credit, = report["rows"]
        self.assertEqual((credit["setter"], credit["appointment_closer"], report["totals"]["lane2"]),
                         ("New Setter", "user_closer", 1))
        self.assertEqual(self.calculate("calendly_utm", **{**new_closer, "shared_closer_ids": frozenset()})["totals"]["lane2"], 0)
        self.assertEqual(self.calculate("calendly_utm", **new_closer, verified=False)["totals"]["lane2"], 0)
        self.assertEqual(self.calculate("calendly_utm", **new_closer, offer=None)["totals"]["lane2"], 0)
        self.assertEqual(self.calculate("calendly_utm", **new_closer, offer="Ben Kelly (BK)")["totals"]["lane2"], 0)
        self.assertEqual(self.calculate("calendly_utm", **new_closer, transferred=False)["totals"]["lane2"], 0)
        self.assertEqual(self.calculate("calendly_utm", **new_closer, canceled=True)["totals"]["lane2"], 0)

    def test_both_verified_sources_keep_their_setter_and_original_day_after_transfer(self):
        for source in ("calendly_utm", "calendar_creator"):
            with self.subTest(source=source):
                report = self.calculate(source)
                self.assertEqual(report["totals"]["lane2"], 1)
                row, = report["rows"]
                self.assertEqual(
                    (row["meeting_id"], row["setter"], row["booked_date_pt"], row["appointment_closer"]),
                    ("acti_next", "New Setter", "2026-11-21", "user_closer"),
                )

    def test_shared_evidence_does_not_bypass_repeat_or_cancellation(self):
        for source in ("calendly_utm", "calendar_creator"):
            with self.subTest(source=source):
                self.assertEqual(self.calculate(source, transferred=False)["totals"]["lane2"], 0)
                self.assertEqual(self.calculate(source, canceled=True)["totals"]["lane2"], 0)

    def test_rescheduled_shared_booking_retains_one_credit_on_the_original_date(self):
        for source in ("calendly_utm", "calendar_creator"):
            with self.subTest(source=source):
                report = self.calculate(source, rescheduled=True)
                self.assertEqual(report["totals"]["lane2"], 1)
                row, = report["rows"]
                self.assertEqual((row["meeting_id"], row["booked_date_pt"]), ("acti_next", "2026-11-21"))
