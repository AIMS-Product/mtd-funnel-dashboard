import copy
from datetime import date
import unittest
from unittest.mock import patch

import build
from lane2_booking_evidence import BookingEvidence
from reviewed_live_transfer import CALL_FIELD, CLOSE_ORG, OUTCOME_FIELD, SETTER_FIELD, TRANSFER_TYPE

BOOKED = "2026-11-17T07:59:59.829000Z"
AVAILABLE = "2026-11-23T06:18:11.150000Z"
CUTOFF = "2026-11-23T06:30:00Z"
ENTRY = {
    "activity_id": "acti_reviewed", "call_id": "acti_call", "lead_id": "lead_transfer",
    "contact_id": "cont_fixture", "closer_id": "user_closer", "setter_id": "user_setter",
    "activity_at": BOOKED, "available_at": AVAILABLE,
}


class Reader:
    def __init__(self):
        identity = {
            "organization_id": CLOSE_ORG, "lead_id": ENTRY["lead_id"],
            "contact_id": ENTRY["contact_id"], "user_id": ENTRY["closer_id"],
            "activity_at": BOOKED,
        }
        self.call = {**identity, "id": ENTRY["call_id"], "status": "completed",
                     "disposition": "answered", "date_created": BOOKED, "date_updated": BOOKED}
        self.activity = {
            **identity, "id": ENTRY["activity_id"], "date_created": AVAILABLE, "date_updated": AVAILABLE,
            "custom_activity_type_id": TRANSFER_TYPE, "status": "published",
            SETTER_FIELD: ENTRY["setter_id"], CALL_FIELD: ENTRY["call_id"], OUTCOME_FIELD: "Not completed",
        }
        self.transferred_meetings = []
        self.calendar = [
            {"id": f"acti_{source}", "lead_id": f"lead_{source}", "user_id": "user_closer",
             "status": "upcoming", "title": "Calendar booking",
             "starts_at": "2026-11-25T23:29:00Z", "date_created": "2026-11-22T21:00:00Z"}
            for source in ("calendly_utm", "calendar_creator")
        ]
        self.transfer_reads = 0

    def get(self, endpoint, _):
        if endpoint == f"activity/custom/{ENTRY['activity_id']}/":
            self.transfer_reads += 1
            return self.activity
        if endpoint == f"activity/call/{ENTRY['call_id']}/":
            self.transfer_reads += 1
            return self.call
        return {
            "id": endpoint.split("/")[1], "organization_id": CLOSE_ORG, "display_name": "Fixture",
            f"custom.{build.RULES['lead_fields']['offer']}": "Vendingpreneurs (VP)",
        }

    def pages(self, endpoint, _=None):
        return [
            {"id": "user_closer", "first_name": "Christian", "last_name": "Hartwell"},
            {"id": "user_setter", "first_name": "Fixture", "last_name": "Setter"},
        ] if endpoint == "user/" else []

    def meetings_created_in_window(self, *_):
        return self.calendar

    def meeting_history_for_leads(self, leads):
        return [row for row in self.calendar + self.transferred_meetings if row["lead_id"] in leads]


def run_report(reader, *, cutoff=CUTOFF, enabled=True, entries=None):
    evidence = BookingEvidence({
        "schema_version": "lane2.booking_evidence.preview.v1", "decision": "verified",
        "status": "active", "booking_id": row["id"], "original_booking_id": row["id"],
        "close_lead_id": row["lead_id"], "close_meeting_id": row["id"],
        "scheduled_at": row["starts_at"], "original_booked_at": row["date_created"],
        "offer": "Vendingpreneurs (VP)", "attribution_source": row["id"].removeprefix("acti_"),
        "original_setter_name": "Calendar Setter", "original_setter_id": "user_calendar_setter",
    } for row in reader.calendar)
    with patch.dict(build.RULES, {"reviewed_live_transfers": [ENTRY] if entries is None else entries}), patch(
        "lane2_mtd_shared_source.read_shared_bookings", return_value=evidence,
    ):
        return build.build_dataset(reader, build.parse_time(cutoff), date(2026, 11, 1),
                                   include_live_transfers=enabled)


class ReviewedLiveTransfer(unittest.TestCase):
    def test_one_transfer_preserves_both_calendar_paths_and_is_a_booking_only(self):
        reader = Reader()
        before = run_report(reader, enabled=False)
        after = run_report(reader, entries=[ENTRY, copy.copy(ENTRY)])
        self.assertEqual(before["rows"], [row for row in after["rows"] if not row.get("booking_kind")])
        self.assertEqual({row["meeting_id"] for row in before["rows"]},
                         {"acti_calendly_utm", "acti_calendar_creator"})
        self.assertEqual(after["totals"]["lane2"], before["totals"]["lane2"] + 1)
        for key in ("social_dms", "showed", "qualified"):
            self.assertEqual(after["totals"][key], before["totals"][key])
        self.assertEqual(after["counted_meetings"], before["counted_meetings"])
        credit, = (row for row in after["rows"] if row.get("booking_kind"))
        self.assertEqual((credit["meeting_id"], credit["booked_date_pt"], credit["appointment_closer"],
                          credit["setter"], credit["starts_at"]),
                         ("acti_call", "2026-11-16", "user_closer", "Fixture Setter", None))

    def test_exclusive_cutoff_does_not_read_a_transfer_created_at_the_cutoff(self):
        reader = Reader()
        report = run_report(reader, cutoff=AVAILABLE)
        self.assertEqual(reader.transfer_reads, 0)
        self.assertEqual(report["totals"]["lane2"], 2)

    def test_stale_or_mismatched_source_evidence_holds_the_build(self):
        for record, field, value in (
            ("call", "disposition", "no-answer"), ("call", "user_id", "user_other"),
            ("call", "date_updated", CUTOFF), ("activity", SETTER_FIELD, "user_other"),
            ("activity", "contact_id", "cont_other"), ("activity", "status", "draft"),
        ):
            with self.subTest(record=record, field=field):
                reader = Reader()
                getattr(reader, record)[field] = value
                with self.assertRaisesRegex(ValueError, "Reviewed Live Transfer"):
                    run_report(reader)

    def test_competing_calendar_episode_requires_review(self):
        reader = Reader()
        reader.transferred_meetings = [{
            "id": "acti_competing", "lead_id": ENTRY["lead_id"],
            "date_created": "2026-11-06T00:00:00Z", "starts_at": "2026-11-07T00:00:00Z",
            "status": "completed",
        }]
        with self.assertRaisesRegex(ValueError, "competing calendar episode"):
            run_report(reader)
        reader.transferred_meetings[0]["status"] = "canceled"
        self.assertEqual(run_report(reader)["totals"]["lane2"], 3)

    def test_reviewed_google_organizer_keeps_setter_credit_with_confirmed_closer(self):
        from reviewed_live_transfer import reviewed_calendar_closer

        review = dict(organizer_id="user_setter", closer_id="user_closer", lead_id="lead_google",
                      google_event_id="google_fixture", created_at=BOOKED, starts_at=CUTOFF)
        appointment = dict(
            id="acti_google", organization_id=CLOSE_ORG, lead_id="lead_google",
            user_id="user_setter", created_by="user_setter",
            provider_calendar_type="google", provider_calendar_event_id="google_fixture",
            date_created=BOOKED, date_updated=BOOKED, starts_at=CUTOFF,
            attendees=[dict(user_id="user_setter", is_organizer=True, status="yes"),
                       dict(user_id="user_closer", is_organizer=False, status="yes")],
        )
        reader = Reader()
        with patch.object(reader, "get", return_value=appointment):
            decision = reviewed_calendar_closer(reader, "acti_google", review, build.parse_time(CUTOFF),
                                                {"user_closer", "user_other"}, build.parse_time)
            self.assertEqual(decision, "user_closer")

            appointment["user_id"] = "user_closer"
            self.assertEqual(reviewed_calendar_closer(reader, "acti_google", review, build.parse_time(CUTOFF),
                                                    {"user_closer", "user_other"}, build.parse_time), "user_closer")
            appointment["attendees"][0]["user_id"] = None
            self.assertEqual(reviewed_calendar_closer(reader, "acti_google", review, build.parse_time(CUTOFF),
                                                    {"user_closer", "user_other"}, build.parse_time), "user_closer")
            appointment["user_id"] = "user_setter"
            with self.assertRaisesRegex(ValueError, "ambiguous closer evidence"):
                reviewed_calendar_closer(reader, "acti_google", review, build.parse_time(CUTOFF),
                                         {"user_closer", "user_other"}, build.parse_time)

            appointment["user_id"] = "user_other"
            with self.assertRaisesRegex(ValueError, "differs from the approved source"):
                reviewed_calendar_closer(reader, "acti_google", review, build.parse_time(CUTOFF),
                                         {"user_closer", "user_other"}, build.parse_time)
            appointment["user_id"] = "user_closer"
            appointment["attendees"].append(dict(user_id="user_other", is_organizer=False, status="yes"))
            with self.assertRaisesRegex(ValueError, "ambiguous closer evidence"):
                reviewed_calendar_closer(reader, "acti_google", review, build.parse_time(CUTOFF),
                                         {"user_closer", "user_other"}, build.parse_time)

    def test_future_transfers_are_discovered_once_with_no_calendar_duplication(self):
        booked = "2026-11-25T19:00:00Z"
        cutoff = "2026-11-26T00:00:00Z"
        reader = Reader()
        reader.activity.update(activity_at=booked, date_created=booked, date_updated=booked,
                               **{OUTCOME_FIELD: "Pending"})
        reader.call.update(activity_at=booked, date_created=booked, date_updated=booked)
        activity_rows = [reader.activity, {**reader.activity, "id": "acti_repeat"}]
        regular_pages = reader.pages

        def pages(endpoint, params=None):
            if endpoint == "activity/custom/":
                self.assertNotIn("custom_activity_type_id", params)
                self.assertIn("date_created__gte", params)
                self.assertIn("date_created__lte", params)
                return [*activity_rows, {**reader.activity, "custom_activity_type_id": "actitype_other"}]
            return regular_pages(endpoint, params)

        with patch.object(reader, "pages", side_effect=pages), patch.dict(build.RULES, {
            "live_handoff_reporting": {"effective_at": "2026-11-23T08:00:00Z", "setter_ids": ["user_setter"]},
        }):
            report = run_report(reader, entries=[], cutoff=cutoff)
            transfer, = [row for row in report["rows"] if row.get("booking_kind") == "live_transfer"]
            self.assertEqual((transfer["booked_date_pt"], transfer["outcome"], transfer["showed"]),
                             ("2026-11-25", "Pending", False))
            duplicate = activity_rows[1]
            duplicate[SETTER_FIELD] = "user_other"
            self.assertFalse(any(row.get("booking_kind") for row in run_report(reader, entries=[], cutoff=cutoff)["rows"]))
            duplicate[SETTER_FIELD] = "user_setter"
            reader.transferred_meetings = [{
                "id": "acti_related", "lead_id": ENTRY["lead_id"], "starts_at": "2026-11-27T19:00:00Z",
                "date_created": "2026-11-25T15:00:00Z", "status": "upcoming",
            }]
            self.assertFalse(any(row.get("booking_kind") for row in run_report(reader, entries=[], cutoff=cutoff)["rows"]))
