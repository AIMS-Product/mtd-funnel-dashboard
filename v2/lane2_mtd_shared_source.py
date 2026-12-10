"""Provide shared Lane 2 booking evidence at the native report cutoff."""
import json
import os
from urllib.request import Request, urlopen

from lane2_booking_evidence import BookingEvidence, instant

ENDPOINT = "https://calendly-close-receiver-production.up.railway.app/internal/lane2/vp-booking-snapshot"
VP_EVENT_TYPE = "https://api.calendly.com/event_types/51552e58-92e9-44fc-bc79-7603ad08a19c"
MAX_RESPONSE = 4 * 1024 * 1024
MANUAL_SCHEMA = "lane2.google_calendar_manual.v1"


def read_shared_bookings(meetings, cutoff, read_lead, *, environment=os.environ, open_url=urlopen):
    token = environment.get("LANE2_SHARED_SNAPSHOT_READ_TOKEN")
    if not token:
        return BookingEvidence(())
    start = instant(environment.get("LANE2_SHARED_VP_ACTIVATED_AT"))
    if start is None:
        raise ValueError("MTD shared booking source has no configured cutover")
    if cutoff <= start:
        return BookingEvidence(())
    manual_value = environment.get("LANE2_MANUAL_VP_ACTIVATED_AT")
    manual_start = instant(manual_value)
    if manual_value and (manual_start is None or manual_start < start):
        raise ValueError("Dashboard manual VP activation time is invalid")
    include_manual = bool(manual_start and manual_start < cutoff)
    additional_routes = json.loads(environment.get("LANE2_SHARED_ADDITIONAL_ROUTES_JSON", "{}"))
    if not isinstance(additional_routes, dict) or VP_EVENT_TYPE in additional_routes:
        raise ValueError("Additional shared event types are invalid")
    event_types = [VP_EVENT_TYPE]
    for event_type, configured_at in additional_routes.items():
        activation = instant(configured_at)
        if not event_type.startswith("https://api.calendly.com/event_types/") or activation is None or activation < start:
            raise ValueError("An additional shared event type or activation time is invalid")
        if activation < cutoff:
            event_types.append(event_type)
    event_types.sort()
    company = environment["LANE2_SHARED_COMPANY_ID"]
    org = environment["LANE2_SHARED_CLOSE_ORGANIZATION_ID"]
    rows, offers = [], {}
    for meeting in meetings:
        created = instant(meeting.get("date_created"))
        scheduled = instant(meeting.get("starts_at"))
        kind, calendar = meeting.get("provider_calendar_type"), meeting.get("provider_calendar_event_id")
        lead = meeting.get("lead_id")
        if not all((lead, kind, calendar, created, scheduled)) or created < start:
            continue
        if lead not in offers:
            offers[lead] = read_lead(lead).get("business_line")
        rows.append({"close_activity_id": meeting["id"], "provider_subject_id": lead,
                     "provider_calendar_type": kind, "provider_calendar_event_id": calendar,
                     "offer_bucket": offers[lead], "meeting_at": scheduled.isoformat()})
    request = Request(ENDPOINT, data=json.dumps({
        "company_id": company, "close_organization_id": org,
        "cutoff_at": cutoff.isoformat(), "close_rows": rows, "include_manual": include_manual,
        **({"event_types": event_types} if len(event_types) > 1 else {}),
    }, separators=(",", ":")).encode(), headers={"Content-Type": "application/json"}, method="POST")
    request.add_unredirected_header("Authorization", "Bearer "+token)
    with open_url(request, timeout=45) as response:
        if response.geturl() != ENDPOINT:
            raise ValueError("The MTD booking source redirected unexpectedly")
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError("The MTD booking snapshot exceeded its limit")
    snapshot = json.loads(raw)
    if (snapshot.get("schema_version"), snapshot.get("complete"), snapshot.get("company_id"),
        snapshot.get("close_organization_id"), snapshot.get("covered_event_types"),
        instant(snapshot.get("cutoff_at"))) != (
        "lane2.calendly_attribution_snapshot.v1", True, company, org, event_types, cutoff
    ):
        raise ValueError("The MTD booking snapshot differs from its required scope")
    occurrences = snapshot["occurrences"]
    if include_manual:
        manual = snapshot.get("manual_attribution") or {}
        if ((manual.get("schema_version"), manual.get("complete"), instant(manual.get("starts_at")))
                != (MANUAL_SCHEMA, True, manual_start) or not isinstance(manual.get("occurrences"), list)):
            raise ValueError("Dashboard Google snapshot differs from the required VP scope")
        occurrences = [*occurrences, *manual["occurrences"]]
    return BookingEvidence(row["preview"] for row in occurrences)
