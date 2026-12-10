"""Provider-independent decisions for published live handoffs."""

from collections import defaultdict
from datetime import timedelta

WINDOW = timedelta(hours=720)
CONSULTATION_OUTCOMES = {"Pending", "Qualified", "Not qualified", "Not completed"}


def unique_handoffs(activities, *, setter_field, call_field, outcome_field, instant):
    """Collapse exact repeats by answered call and hold conflicting attribution."""
    grouped = defaultdict(list)
    for record in activities:
        call_id = record.get(call_field)
        when = instant(record.get("activity_at"))
        if record.get("status") == "published" and call_id and when:
            grouped[call_id].append(record)
    for call_id, records in sorted(grouped.items()):
        attribution = {
            (r.get(setter_field), r.get("user_id"), r.get("lead_id"), r.get("contact_id"),
             instant(r.get("activity_at"))) for r in records
        }
        if len(attribution) != 1:
            continue
        selected = min(records, key=lambda record: record["id"])
        if selected.get(outcome_field) in CONSULTATION_OUTCOMES:
            yield call_id, selected


def same_handoff(call, activity, *, organization, instant):
    return (
        call.get("status") == "completed" and call.get("disposition") == "answered"
        and call.get("organization_id") == organization and activity.get("organization_id") == organization
        and bool(activity.get("lead_id")) and activity.get("lead_id") == call.get("lead_id")
        and activity.get("user_id") == call.get("user_id")
        and (not activity.get("contact_id") or not call.get("contact_id")
             or activity["contact_id"] == call["contact_id"])
        and instant(call.get("activity_at")) == instant(activity.get("activity_at"))
    )


def select_handoffs(rows, calendar_history, *, window_start, cutoff, instant):
    """Keep one connected handoff per prospect episode with verified booking evidence."""
    occupied = defaultdict(list)
    for lead_id, at in calendar_history:
        occupied[lead_id].append(at)
    seen = set()
    for row in sorted(rows, key=lambda item: (instant(item["booked_at"]), item["call_id"])):
        call_id, lead_id = row["call_id"], row["lead_id"]
        if call_id in seen:
            raise ValueError("Live handoff candidates repeat one call identity")
        seen.add(call_id)
        booked = instant(row["booked_at"])
        if booked >= cutoff or any(abs(booked - prior) <= WINDOW for prior in occupied[lead_id]):
            continue
        occupied[lead_id].append(booked)
        if booked >= window_start:
            yield row
