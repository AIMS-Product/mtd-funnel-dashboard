"""Verify explicitly reviewed, call-backed historical VP booking credit."""

from datetime import datetime, timedelta

CLOSE_ORG = "orga_Qwbx9tyUrl7Jdjurg9xJ8N6w1MN4PD2NQOgIhd8r7rC"
TRANSFER_TYPE = "actitype_3GPahfnKS7Wdg2yHGOBfsK"
SETTER_FIELD = "custom.cf_ah9vRCaVXuLjvaB3dw7cdMeTMO8xxUd7hor2pKQJYw3"
CALL_FIELD = "custom.cf_7ke1sgliUtsfgJVwUKMIwi5sl7vRkkRAOm89e79CLAg"
OUTCOME_FIELD = "custom.cf_T8UQQ5NZJY7cEyiypddTpWwT770rqg23XVOEa3zLGBY"
IDENTITY_FIELDS = "id,organization_id,lead_id,contact_id,user_id,activity_at,date_created,date_updated"
BOOKING_KIND = "live_transfer"


def reviewed_transfer_rows(reader, rules, start, cutoff, outcomes, cancellation, users, parse_time):
    """Return each reviewed call once after verifying both source records."""
    result = {}
    for entry in rules.get("reviewed_live_transfers", []):
        booked = parse_time(entry["activity_at"])
        available = parse_time(entry["available_at"])
        if booked is None or available is None or available < booked:
            raise ValueError("Invalid reviewed Live Transfer cutoff")
        if not (start <= booked < cutoff and available < cutoff):
            continue

        activity_id = entry["activity_id"]
        call_id = entry["call_id"]
        lead_id = entry["lead_id"]
        closer_id = entry["closer_id"]
        setter_id = entry["setter_id"]
        activity = reader.get(f"activity/custom/{activity_id}/", {
            "_fields": f"{IDENTITY_FIELDS},status,custom_activity_type_id,{SETTER_FIELD},{CALL_FIELD},{OUTCOME_FIELD}",
        })
        call = reader.get(f"activity/call/{call_id}/", {
            "_fields": f"{IDENTITY_FIELDS},status,disposition",
        })

        for record in (activity, call):
            recorded = parse_time(record.get("date_created"))
            updated = parse_time(record.get("date_updated"))
            if (record.get("organization_id"), record.get("lead_id"), record.get("contact_id"),
                    record.get("user_id"), parse_time(record.get("activity_at"))) != (
                    CLOSE_ORG, lead_id, entry["contact_id"], closer_id, booked
            ) or not (recorded and updated and recorded <= updated < cutoff):
                raise ValueError("Reviewed Live Transfer has mismatched or out-of-cutoff Close evidence")
        if (activity.get("id"), activity.get("custom_activity_type_id"), activity.get("status"),
                activity.get(SETTER_FIELD), activity.get(CALL_FIELD), activity.get(OUTCOME_FIELD),
                parse_time(activity.get("date_created"))) != (
                activity_id, TRANSFER_TYPE, "published", setter_id, call_id, "Not completed", available
        ) or (call.get("id"), call.get("status"), call.get("disposition")) != (call_id, "completed", "answered"):
            raise ValueError("Reviewed Live Transfer differs from the approved answered handoff")
        if setter_id == closer_id or not users.get(setter_id):
            raise ValueError("Reviewed Live Transfer setter could not be resolved")

        offered = reader.get(f"lead/{lead_id}/", {
            "_fields": f"id,organization_id,custom.{rules['lead_fields']['offer']}",
        })
        if (offered.get("id"), offered.get("organization_id"),
                offered.get(f"custom.{rules['lead_fields']['offer']}")) != (
                lead_id, CLOSE_ORG, "Vendingpreneurs (VP)"
        ):
            raise ValueError("Reviewed Live Transfer requires an explicit VP lead")

        # The reviewed case has no appointment in this booking episode. Hold
        # later competing calendar evidence for review before awarding both.
        for meeting in reader.meeting_history_for_leads({lead_id}):
            created = parse_time(meeting.get("date_created"))
            starts = parse_time(meeting.get("starts_at"))
            if meeting.get("lead_id") != lead_id or created is None:
                raise ValueError("Reviewed Live Transfer has incomplete meeting history")
            if created < cutoff and not cancellation(meeting, outcomes.get(str(meeting.get("outcome_id") or ""), "")):
                if starts is None or abs(starts - booked) <= timedelta(days=30):
                    raise ValueError("Reviewed Live Transfer has a competing calendar episode")

        verified = {**entry, "booked_at": booked, "setter": users[setter_id]}
        if call_id in result and result[call_id] != verified:
            raise ValueError("Conflicting reviewed Live Transfers for one call")
        result[call_id] = verified
    return list(result.values())


def reviewed_calendar_closer(reader, meeting_id, review, cutoff, vp_closers, parse_time):
    """Validate the reviewed calendar invite where the setter is the organizer."""
    meeting = reader.get(f"activity/meeting/{meeting_id}/", {
        "_fields": "id,organization_id,lead_id,user_id,created_by,starts_at,date_created,date_updated,"
                   "provider_calendar_type,provider_calendar_event_id,attendees",
    })
    updated = parse_time(meeting.get("date_updated"))
    identity = (
        meeting.get("id"), meeting.get("organization_id"), meeting.get("lead_id"),
        meeting.get("created_by"), meeting.get("provider_calendar_type"), meeting.get("provider_calendar_event_id"),
        parse_time(meeting.get("date_created")), parse_time(meeting.get("starts_at")),
    )
    expected = (
        meeting_id, CLOSE_ORG, review["lead_id"], review["organizer_id"],
        "google", review["google_event_id"], parse_time(review["created_at"]), parse_time(review["starts_at"]),
    )
    permitted_actors = {review["organizer_id"], review["closer_id"]}
    if identity != expected or meeting.get("user_id") not in permitted_actors or not (updated and updated < cutoff):
        raise ValueError("Reviewed Google Calendar booking differs from the approved source")
    attendees = meeting.get("attendees") or []
    organizers = [attendee.get("user_id") for attendee in attendees if attendee.get("is_organizer") is True]
    closers = [attendee.get("user_id") for attendee in attendees if attendee.get("is_organizer") is False
               and attendee.get("status") == "yes" and attendee.get("user_id") in vp_closers]
    organizer_verified = organizers == [review["organizer_id"]] or (
        meeting.get("user_id") == review["closer_id"] and organizers == [None]
    )
    if not organizer_verified or closers != [review["closer_id"]]:
        raise ValueError("Reviewed Google Calendar booking has ambiguous closer evidence")
    return closers[0]


def future_transfer_rows(reader, rules, start, cutoff, outcomes, cancellation, users, closer_ids, parse_time):
    """Read future handoff evidence directly from Close, independent of Steel Trap."""
    from live_handoff_rules import WINDOW, same_handoff, select_handoffs, unique_handoffs

    policy = rules["live_handoff_reporting"]
    effective = parse_time(policy["effective_at"])
    if cutoff <= effective:
        return []
    discovery = max(effective, start - WINDOW)
    fields = f"{IDENTITY_FIELDS},status,custom_activity_type_id,{SETTER_FIELD},{CALL_FIELD},{OUTCOME_FIELD}"
    # Close requires a single lead to filter the custom activity list by
    # type. Ask for a bounded creation range, then select the exact type here.
    rows = reader.pages("activity/custom/", {
        "date_created__gte": discovery.isoformat(), "date_created__lte": cutoff.isoformat(), "_fields": fields,
    })
    visible = []
    for row in rows:
        if row.get("custom_activity_type_id") != TRANSFER_TYPE:
            continue
        if row.get("organization_id") != CLOSE_ORG:
            raise ValueError("Close Live Transfer discovery crossed its organization")
        booked = parse_time(row.get("activity_at"))
        created = parse_time(row.get("date_created"))
        updated = parse_time(row.get("date_updated"))
        if booked and discovery <= booked < cutoff and created and created < cutoff:
            if updated is None or updated >= cutoff:
                raise ValueError("Close Live Transfer changed after the report cutoff")
            visible.append(row)
    approved_setters = set(policy["setter_ids"])
    eligible = []
    offers = {}
    for call_id, activity in unique_handoffs(visible, setter_field=SETTER_FIELD, call_field=CALL_FIELD,
                                            outcome_field=OUTCOME_FIELD, instant=parse_time):
        if not isinstance(call_id, str) or not call_id.isascii() or not call_id.startswith("acti_") or not call_id[5:].isalnum():
            continue
        setter, closer, lead = activity.get(SETTER_FIELD), activity.get("user_id"), activity.get("lead_id")
        if (not isinstance(lead, str) or not lead.startswith("lead_") or not lead[5:].isalnum()
                or setter == closer or setter not in approved_setters or setter not in users
                or closer not in closer_ids):
            continue
        call = reader.get(f"activity/call/{call_id}/", {"_fields": f"{IDENTITY_FIELDS},status,disposition"})
        if call.get("id") != call_id or not same_handoff(call, activity, organization=CLOSE_ORG, instant=parse_time):
            continue
        updated = parse_time(call.get("date_updated"))
        if updated is None or updated >= cutoff:
            raise ValueError("Answered Live Transfer call changed after the report cutoff")
        if lead not in offers:
            offer_field = f"custom.{rules['lead_fields']['offer']}"
            lead_row = reader.get(f"lead/{lead}/", {"_fields": f"id,organization_id,{offer_field}"})
            offers[lead] = (lead_row.get("id"), lead_row.get("organization_id"), lead_row.get(offer_field))
        if offers[lead] != (lead, CLOSE_ORG, "Vendingpreneurs (VP)"):
            continue
        eligible.append({"activity_id": activity["id"], "call_id": call_id, "lead_id": lead,
                         "setter_id": setter, "setter": users[setter], "closer_id": closer,
                         "booked_at": parse_time(call["activity_at"]),
                         "consultation_outcome": activity[OUTCOME_FIELD]})
    calendar = []
    for meeting in reader.meeting_history_for_leads({row["lead_id"] for row in eligible}):
        created = parse_time(meeting.get("date_created"))
        starts = parse_time(meeting.get("starts_at"))
        if (created and created < cutoff and starts
                and not cancellation(meeting, outcomes.get(str(meeting.get("outcome_id") or ""), ""))):
            calendar.append((meeting["lead_id"], starts))
    return list(select_handoffs(eligible, calendar, window_start=start, cutoff=cutoff, instant=parse_time))
