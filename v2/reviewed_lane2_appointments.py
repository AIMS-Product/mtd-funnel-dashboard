"""Bind reviewed Lane 2 booking credit to the exact Close and closer calendar event."""

from hashlib import sha256
import json
from pathlib import Path

from lane2_booking_evidence import BookingEvidence, SCHEMA_VERSION, instant

REGISTRY = json.loads(Path(__file__).with_name("reviewed_lane2_appointments.json").read_bytes())
REVIEWED_SOURCE = "reviewed_close_activity"
OFFER = "Vendingpreneurs (VP)"
REVIEWED_ACTIVITIES = REGISTRY["activities"]


def match_review(meeting, *, cutoff):
    item = REVIEWED_ACTIVITIES.get(meeting.get("id"))
    if not item or cutoff <= instant(REGISTRY["verified_at"]):
        return None
    calendar_ref = meeting.get("provider_calendar_event_id") or ""
    if (
        meeting.get("organization_id") != REGISTRY["close_organization_id"]
        or meeting.get("lead_id") != item["lead_id"]
        or meeting.get("provider_calendar_type") != "google"
        or sha256(calendar_ref.encode()).hexdigest() != item["calendar_ref_sha256"]
        or instant(meeting.get("starts_at")) != instant(item["scheduled_at"])
    ):
        return None
    return item


def include_reviewed_setters(source, meetings, cutoff, read_lead):
    """Fill missing original setter evidence while retaining positive provider decisions."""
    reviewed = {}
    for meeting in meetings:
        item = match_review(meeting, cutoff=cutoff)
        if not item or "booked_at" not in item:
            continue
        current, hold = source.resolve(meeting)
        if current or hold != item["required_provider_hold"]:
            continue
        booked = instant(item["booked_at"])
        created = instant(meeting.get("date_created"))
        if (
            not booked or not created or created != instant(item["close_created_at"])
            or not booked < min(instant(item["scheduled_at"]), cutoff) or created >= cutoff
            or read_lead(item["lead_id"]).get("business_line") != OFFER
        ):
            continue
        activity = meeting["id"]
        identity = "reviewed-close:" + sha256(activity.encode()).hexdigest()
        reviewed[activity] = {
            "schema_version": SCHEMA_VERSION,
            "booking_id": identity,
            "original_booking_id": identity,
            "offer": OFFER,
            "original_booked_at": item["booked_at"],
            "status": "active",
            "scheduled_at": item["scheduled_at"],
            "provider_event_id": None,
            "calendar_event_id": meeting["provider_calendar_event_id"],
            "close_lead_id": item["lead_id"],
            "close_meeting_id": activity,
            "original_setter_id": item["setter_id"],
            "original_setter_name": item["setter_name"],
            "attribution_source": REVIEWED_SOURCE,
            "decision": "verified",
            "reason": None,
        }
    if not reviewed:
        return source
    retained = [row for row in source.rows if row.get("close_meeting_id") not in reviewed]
    return BookingEvidence([*retained, *reviewed.values()])


def closer_for_reviewed_appointment(meeting, tracked, cutoff, active_closers):
    """Use the verified closer calendar instead of the setter-owned Close copy."""
    if not tracked or tracked.get("offer") != OFFER:
        return None
    item = match_review(meeting, cutoff=cutoff)
    if not item or item["setter_id"] != tracked.get("original_setter_id"):
        return None
    closer = item["closer_id"]
    return closer if closer in active_closers else None
