#!/usr/bin/env python3
"""Build a local, read-only MTD V2 shadow report from Close."""

from __future__ import annotations

import concurrent.futures
import argparse
import json
import os
import re
import sys
import time
import threading
from collections import Counter, defaultdict
from datetime import date, datetime, time as day_time, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

import requests

from aggregates import (
    APPOINTMENT_BOOKING_SCOPE, MIKE_VPHQ_CLOSER_ID, SHARED_BOOKING_RULE, VP_BOOKING_CLOSERS, VPHQ_REP_RULE,
    build_breakdowns, vp_appointment_bookings, vp_business_line,
)
from reviewed_live_transfer import BOOKING_KIND, future_transfer_rows, reviewed_calendar_closer, reviewed_transfer_rows

ROOT = Path(__file__).resolve().parent
PACIFIC = ZoneInfo("America/Los_Angeles")
UTC = timezone.utc
RULES = json.loads((ROOT / "rules.json").read_text())
WESCALE_PARTNER_IMPORT = RULES["wescale_partner_import"]
API_ROOT = "https://api.close.com/api/v1/"
UTM_CAMPAIGN_FIELD = "cf_jnbd0xzUY3tuxzxiGxBs2hONuExeXMvAoTUM2R64Lq3"
UTM_CONTENT_FIELD = "cf_R7o66i0XPycLQHlxOLbIqk6c6j3oB8CzxF3e3apI1hn"
QUALIFIED_FIELD = "cf_ZDx7NBQaDzV1yYrFcBMzt6cIYj81dAcswpNN0CQzCPS"
PROGRAM_TIER_FIELD = "cf_XvdC8hcwyfkoOFn6ElNdGEWbd567Th65m4spLuugYm3"
VENDHUB_PLAN_FIELD = "cf_Y3lcmlnhjmmCCfDgWfoNbA7gXZgvTX7fCcvNNxD9TSp"
LEAD_OWNER_FIELD = "cf_gOfS9pFwext58oberEegLyix8hZzeHrxhCZOVh3P3rd"
# The existing MTD's VendHub contribution per won opportunity.
VENDHUB_ONLY_TIERS = {"VendHub - Basic $1,188", "VendHub - Pro $2,999", "Vendhub Renewal- $1,200"}
ARR_BY_TIER = {"Bronze - $5,997": 1200.0, "Silver - $8,997": 2998.0, "Scale - $14,997": 2998.0}
COMPLETED_OUTCOME_ID = "outcome_032Djn4dfeNuEoCunojA7K"
PAGE_SIZE = 100
MEETING_FIELDS = "id,lead_id,user_id,title,date_created,starts_at,status,outcome_id,calendar_event_uids,provider_calendar_event_id,provider_calendar_type"
REPORTING_MEETING_FIELDS = MEETING_FIELDS + ",users,activity_at,ends_at"
MAX_WORKERS = 5
REPEAT_WINDOW = timedelta(days=30)
FOLLOWUP = re.compile(r"follow[-\s]?up|fallow\s+up|\bf/u\b|next\s+steps|reschedul", re.I)
EXPLICIT_FOLLOWUP = re.compile(r"follow[-\s]?up|fallow\s+up|\bf/u\b|reschedul", re.I)
NON_BOOKING = re.compile(r"enrollment|silver\s+start\s+up|bronze\s+enrollment|\bq\s*&\s*a\b|walkthrough", re.I)
CANCEL_TITLE = re.compile(r"^\s*(canceled|cancelled)\b", re.I)


def load_api_key() -> str:
    key = os.environ.get("CLOSE_API_KEY")
    if key:
        return key
    env_file = ROOT.parent / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            if line.startswith("CLOSE_API_KEY="):
                return line.split("=", 1)[1].strip().strip("\"'")
    raise RuntimeError("Set CLOSE_API_KEY in the environment or repository .env")


class CloseReader:
    def __init__(self, key: str):
        self.key = key
        self.local = threading.local()

    def _session(self) -> requests.Session:
        if not getattr(self.local, "session", None):
            self.local.session = requests.Session()
            self.local.session.auth = (self.key, "")
            self.local.session.headers.update({"Content-Type": "application/json"})
        return self.local.session

    def get(self, endpoint: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        for attempt in range(6):
            try:
                response = self._session().get(API_ROOT + endpoint.lstrip("/"), params=params or {}, timeout=60)
            except (requests.Timeout, requests.ConnectionError):
                if attempt == 5:
                    raise
                time.sleep(min(2 ** attempt, 20))
                continue
            if response.status_code == 429:
                time.sleep(float(response.headers.get("Retry-After", min(2 ** attempt, 30))))
                continue
            response.raise_for_status()
            return response.json()
        raise RuntimeError(f"Close API kept rate limiting GET {endpoint}")

    def pages(self, endpoint: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        skip = 0
        while True:
            query = dict(params or {}, _limit=PAGE_SIZE, _skip=skip)
            page = self.get(endpoint, query)
            batch = page.get("data") or []
            rows.extend(batch)
            if endpoint == "contact/" and skip and skip % 5000 == 0:
                print(f"  Read {skip:,} MTD contacts...", flush=True)
            if endpoint == "activity/meeting/" and skip and skip % 5000 == 0:
                print(f"  Read {skip:,} Close meetings...", flush=True)
            if not page.get("has_more"):
                return rows
            if not batch:
                raise RuntimeError(f"Empty Close page with has_more=true at {endpoint} offset {skip}")
            skip += len(batch)

    def lead_booking_events(self, lead_id):
        from vp_booking_history import close_events
        return close_events(self, lead_id, 'lead')

    def meeting_catalog(self) -> list[dict[str, Any]]:
        rows = self.pages("activity/meeting/", {"_fields": REPORTING_MEETING_FIELDS})
        by_id: dict[str, dict[str, Any]] = {}
        for row in rows:
            activity_id = row.get("id")
            if not activity_id:
                raise RuntimeError("Close meeting row is missing its activity ID")
            if activity_id in by_id and by_id[activity_id] != row:
                raise RuntimeError(f"Conflicting duplicate meeting ID {activity_id}")
            by_id[activity_id] = row
        return list(by_id.values())

    def meetings_created_in_window(self, start_utc: str, end_utc: str) -> list[dict[str, Any]]:
        fields = MEETING_FIELDS
        return self.pages("activity/meeting/", {
            "date_created__gte": start_utc, "date_created__lte": end_utc, "_fields": fields,
        })

    def meeting_history_for_leads(self, lead_ids: set[str]) -> list[dict[str, Any]]:
        fields = MEETING_FIELDS
        rows_by_id: dict[str, dict[str, Any]] = {}
        lead_list = sorted(lead_ids)
        for offset in range(0, len(lead_list), 25):
            batch = lead_list[offset:offset + 25]
            for row in self.pages("activity/meeting/", {"lead_id": ",".join(batch), "_fields": fields}):
                activity_id = row.get("id")
                if not activity_id:
                    raise RuntimeError("Close meeting history row is missing its activity ID")
                if activity_id in rows_by_id and rows_by_id[activity_id] != row:
                    raise RuntimeError(f"Conflicting duplicate meeting ID {activity_id}")
                rows_by_id[activity_id] = row
        return list(rows_by_id.values())


def parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def custom(record: dict[str, Any], field_id: str) -> str | None:
    value = record.get(f"custom.{field_id}")
    if value is None:
        value = (record.get("custom") or {}).get(field_id)
    if isinstance(value, list):
        value = value[0] if value else None
    if isinstance(value, dict):
        value = value.get("name") or value.get("label")
    return str(value).strip() if value is not None and str(value).strip() else None


def normalized(value: Any) -> str:
    return str(value or "").strip().casefold()


def utc_window(start_day: date, end_exclusive: datetime) -> tuple[str, str]:
    start = datetime.combine(start_day, day_time.min, tzinfo=PACIFIC).astimezone(UTC)
    return start.isoformat().replace("+00:00", "Z"), end_exclusive.astimezone(UTC).isoformat().replace("+00:00", "Z")


def request_fields(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": record.get("id"),
        "lead_id": record.get("lead_id"),
        "display_name": record.get("display_name") or record.get("name") or "Unknown lead",
        "date_created": record.get("date_created"),
        "status_id": record.get("status_id"),
        "status_label": record.get("status_label"),
        "funnel": custom(record, RULES["lead_fields"]["funnel"]),
        "original_source": custom(record, RULES["lead_fields"]["original_source"]),
        "setter_name": custom(record, RULES["lead_fields"]["setter_name"]),
        "qualified": custom(record, QUALIFIED_FIELD),
        "program_tier": custom(record, PROGRAM_TIER_FIELD),
        "vendhub_plan": custom(record, VENDHUB_PLAN_FIELD),
        "lead_owner": record.get(f"custom.{LEAD_OWNER_FIELD}", (record.get("custom") or {}).get(LEAD_OWNER_FIELD)),
        "business_line": custom(record, RULES["lead_fields"]["offer"]),
    }


def fetch_lead(reader: CloseReader, lead_id: str) -> dict[str, Any]:
    fields = ["id", "display_name", "date_created", "status_id", "status_label", f"custom.{RULES['lead_fields']['funnel']}", f"custom.{RULES['lead_fields']['setter_name']}", f"custom.{QUALIFIED_FIELD}", f"custom.{RULES['lead_fields']['offer']}", f"custom.{PROGRAM_TIER_FIELD}"]
    fields.extend([f"custom.{VENDHUB_PLAN_FIELD}", f"custom.{LEAD_OWNER_FIELD}", f"custom.{RULES['lead_fields']['original_source']}"])
    result = reader.get(f"lead/{lead_id}/", {"_fields": ",".join(fields)})
    return request_fields(result)


def fetch_contacts(reader: CloseReader, lead_id: str) -> list[dict[str, Any]]:
    fields = f"id,custom.{RULES['contact_utm_fields']['source']},custom.{RULES['contact_utm_fields']['medium']},custom.{UTM_CAMPAIGN_FIELD},custom.{UTM_CONTENT_FIELD}"
    return reader.pages("contact/", {"lead_id": lead_id, "_fields": fields})


def fetch_contacts_created_in_window(reader: CloseReader, start_utc: str, end_utc: str) -> list[dict[str, Any]]:
    fields = f"id,lead_id,date_created,custom.{RULES['contact_utm_fields']['source']},custom.{RULES['contact_utm_fields']['medium']},custom.{UTM_CAMPAIGN_FIELD},custom.{UTM_CONTENT_FIELD}"
    start = datetime.fromisoformat(start_utc.replace("Z", "+00:00"))
    end = datetime.fromisoformat(end_utc.replace("Z", "+00:00"))
    cursor = start
    result: dict[str, dict[str, Any]] = {}
    while cursor < end:
        segment_end = min(cursor + timedelta(days=1), end)
        for contact in reader.pages("contact/", {
            "date_created__gte": cursor.isoformat().replace("+00:00", "Z"),
            "date_created__lte": segment_end.isoformat().replace("+00:00", "Z"),
            "_fields": fields,
        }):
            if contact.get("id"):
                result[str(contact["id"])] = contact
        cursor = segment_end
    return list(result.values())


def contact_origins(contacts: list[dict[str, Any]]) -> set[str | None]:
    fields = RULES["contact_utm_fields"]
    origins = set()
    for contact in contacts:
        raw = custom(contact, fields["source"])
        if not raw:
            continue
        source, *query = re.split(r"[&?]", raw.casefold(), maxsplit=1)
        target = RULES["utm_source_map"].get(source)
        overrides = RULES["source_medium_overrides"].get(source)
        if overrides:
            medium = (custom(contact, fields["medium"]) or "").casefold()
            if not medium and query:
                medium = parse_qs(query[0]).get("utm_medium", [""])[0]
            target = overrides.get(medium, target)
        origins.add(target)
    return origins


def source_resolve(lead: dict[str, Any], contacts: list[dict[str, Any]]) -> tuple[str, str]:
    labels = {label.casefold(): label for label in RULES["marketing_sources"]}
    for key, basis in (("original_source", "original_source"), ("funnel", "lead_funnel_origin")):
        current = lead.get(key)
        if current and current.casefold() in labels:
            return labels[current.casefold()], basis
    origins = contact_origins(contacts)
    if len(origins) == 1 and None not in origins:
        return next(iter(origins)), "contact_utm_origin"
    return "Unknown (Needs Review)", "unresolved_contact_origins"


def attribution_review(lead: dict[str, Any], contacts: list[dict[str, Any]]) -> tuple[str, str] | tuple[None, None]:
    """Record why a lead remains unresolved under the approved V2 source rules."""
    channel, _ = source_resolve(lead, contacts)
    if channel != "Unknown (Needs Review)":
        return None, None

    origins = contact_origins(contacts)
    if not origins:
        return "unrecoverable_under_v2_rules", "no_utm_source_value"
    if len(origins - {None}) > 1:
        reason = "conflicting_mapped_sources"
    elif len(origins) > 1:
        reason = "mapped_and_unmapped_source_values"
    else:
        reason = "utm_source_value_not_in_approved_map"
    return "unrecoverable_under_v2_rules", reason


def recognized_lead_source(lead: dict[str, Any]) -> bool:
    value = str(lead.get("funnel") or "").casefold()
    return value in {label.casefold() for label in RULES["marketing_sources"]}


def contact_utm(contacts: list[dict[str, Any]]) -> tuple[str, str]:
    campaign = content = None
    for contact in contacts:
        campaign = campaign or custom(contact, UTM_CAMPAIGN_FIELD)
        content = content or custom(contact, UTM_CONTENT_FIELD)
    return campaign or "Unattributed", content or "Unattributed"


def title_rule_bucket(rule: dict[str, Any]) -> str:
    if rule.get("bucket") == "Social DMs" or rule.get("setter_name") == RULES["candidate_policy"]["social_dm_setter"]:
        return "Social DMs"
    return "Lane 2"


MIKE_PRIORITY_RULE = "mike_vphq_priority_next_steps"
MIKE_DIRECT_RULE = "mike_vphq_direct_intro"
MIKE_PRIORITY_TITLE = re.compile(
    r"Vendingpreneurs\s*[-–—]\s*Next Steps\s*\(Priority\)\s+with\s+.+\s+and\s+Mike Hoffmann?", re.I,
)
MIKE_DIRECT_TITLE = re.compile(r"(.+)\s+and\s+Mike Hoffmann?", re.I)
# New VP closers take the same Next Steps calendar that Mike used, under their own
# Close accounts. Their copy of the template counts as Lane 2 like Mike's.
VPHQ_REPS = {
    "user_7Bg7rWFuBomUN6IfWKIERuinS0xDpwhu81bOKjE26OZ": r"(?:Sreeteja|Teja)\s+Pampati",
    "user_1ramZWt0VWCNvVmokoHMMimxJQvIivFjFyvzlnm6wRZ": r"Bella\s+Gregori",
    "user_Mt7JjTNTJeEDQurbg0YLPM3NXMbkm20x5aDmA7qj35n": r"Tadgh\s+Murphy",
    "user_99brLdFeojHZQNgqVKovZSD9pnqNrJvmvIsFkvjyIxR": r"Tyla\s+Housham",
    "user_DxnO9h9AtM0TNt2zNbP7tlN5m68OUiKKcE5z9u0NV1H": r"Danny\s+Santolaya",
}
LANE2_VPHQ_RULES = frozenset({MIKE_PRIORITY_RULE, VPHQ_REP_RULE})


def vphq_rep_title_rule(meeting: dict[str, Any], title: str) -> str | None:
    name = VPHQ_REPS.get(meeting.get("user_id"))
    pattern = name and rf"Vendingpreneurs\s*[-–—]\s*Next Steps(?:\s*\(Priority\))?\s+with\s+.+\s+and\s+{name}"
    return VPHQ_REP_RULE if pattern and re.fullmatch(pattern, title, re.I) else None


def mike_vphq_title_rule(meeting: dict[str, Any]) -> str | None:
    """Recognize Mike's VP calendar formats on his linked Close account."""
    created = parse_time(meeting.get("date_created"))
    if (meeting.get("user_id") not in {MIKE_VPHQ_CLOSER_ID, *VPHQ_REPS}
            or meeting.get("provider_calendar_type") != "google"
            or not meeting.get("provider_calendar_event_id")
            or created is None or created.astimezone(PACIFIC).date() < date(2026, 11, 30)):
        return None
    title = str(meeting.get("title") or "").strip()
    if CANCEL_TITLE.search(title) or EXPLICIT_FOLLOWUP.search(title) or NON_BOOKING.search(title):
        return None
    if meeting.get("user_id") != MIKE_VPHQ_CLOSER_ID:
        return vphq_rep_title_rule(meeting, title)
    if MIKE_PRIORITY_TITLE.fullmatch(title):
        return MIKE_PRIORITY_RULE
    if not FOLLOWUP.search(title) and MIKE_DIRECT_TITLE.fullmatch(title):
        return MIKE_DIRECT_RULE
    return None


def title_bucket(meeting: dict[str, Any], lead: dict[str, Any]) -> tuple[str, str | None, str | None]:
    title = str(meeting.get("title") or "")
    created_at = parse_time(meeting.get("date_created"))
    rules = RULES["title_rules"]
    for rule in rules:
        retired_at = parse_time(rule.get("retired_at_exclusive"))
        if retired_at and created_at and created_at >= retired_at:
            continue
        if re.search(rule["pattern"], title, re.I):
            required = rule.get("required_setter")
            if required and normalized(required) != normalized(lead.get("setter_name")):
                continue
            return title_rule_bucket(rule), rule.get("setter_name"), rule.get("key")
    mike_rule = mike_vphq_title_rule(meeting)
    if mike_rule and lead.get("business_line") == "Vendingpreneurs (VP)":
        if mike_rule in LANE2_VPHQ_RULES:
            return "Lane 2", None, mike_rule
        direct_title = MIKE_DIRECT_TITLE.fullmatch(title.strip())
        if direct_title and normalized(direct_title[1]) == normalized(lead.get("display_name")):
            return "Marketing", None, mike_rule
    contact_sources = {
        (custom(contact, RULES["contact_utm_fields"]["source"]) or "").casefold()
        for contact in lead.get("contacts", [])
    }
    if contact_sources.intersection(RULES.get("pearl_accepted_utm_sources", [])):
        if any(re.search(pattern, title, re.I) for pattern in RULES.get("pearl_source_title_patterns", [])):
            return "Social DMs", "Pearl Sathekge", "pearl_social_source_title"
    if FOLLOWUP.search(title) or NON_BOOKING.search(title) or CANCEL_TITLE.search(title):
        return "", None, None
    if any(re.search(pattern, title, re.I) for pattern in RULES["new_call_patterns"]):
        if meeting.get("user_id") in set(RULES["excluded_callers"] + RULES["setter_only_callers"]):
            return "", None, None
        return "Marketing", None, "new_call_pattern"
    return "", None, None


def preliminary_title_classification(meeting: dict[str, Any]) -> tuple[str, str | None]:
    """Return the preliminary bucket and the matching configured title rule."""
    title = str(meeting.get("title") or "")
    created = parse_time(meeting.get("date_created"))
    cutoff = parse_time(RULES.get("historical_cutoff_exclusive"))
    for rule in RULES["title_rules"]:
        retired_at = parse_time(rule.get("retired_at_exclusive"))
        if retired_at and created and created >= retired_at:
            continue
        if rule.get("historical") and created and cutoff and created >= cutoff:
            continue
        if re.search(rule["pattern"], title, re.I):
            return title_rule_bucket(rule), rule["key"]
    mike_rule = mike_vphq_title_rule(meeting)
    if mike_rule:
        return ("Lane 2" if mike_rule in LANE2_VPHQ_RULES else "Marketing"), mike_rule
    if any(re.search(pattern, title, re.I) for pattern in RULES.get("pearl_source_title_patterns", [])):
        return "Social DMs", None
    if FOLLOWUP.search(title) or NON_BOOKING.search(title) or CANCEL_TITLE.search(title):
        return "", None
    if meeting.get("user_id") in set(RULES["excluded_callers"] + RULES["setter_only_callers"]):
        return "", None
    if any(re.search(pattern, title, re.I) for pattern in RULES["new_call_patterns"]):
        return "Marketing", None
    return "", None



def preliminary_bucket(meeting: dict[str, Any]) -> str:
    """Fast title-only prefilter before lead/contact reads."""
    return preliminary_title_classification(meeting)[0]

def cancellation(meeting: dict[str, Any], outcome_label: str) -> bool:
    policy = RULES["candidate_policy"]
    status = normalized(meeting.get("status"))
    outcome = normalized(outcome_label)
    return (
        status in policy["cancellation_statuses"]
        or outcome in policy["cancellation_outcomes"]
        or bool(policy.get("canceled_title_prefix") and CANCEL_TITLE.search(str(meeting.get("title") or "")))
    )


def is_current_active(meeting: dict[str, Any]) -> bool:
    return normalized(meeting.get("status")) in {"upcoming", "in-progress", "completed"}


def calendar_keys(meeting: dict[str, Any]) -> set[tuple[str, ...]]:
    uids = meeting.get("calendar_event_uids") or []
    if not isinstance(uids, list) or any(not isinstance(uid, str) for uid in uids):
        raise ValueError("Invalid meeting calendar identities")
    keys = {("uid", uid) for uid in uids if uid}
    event = meeting.get("provider_calendar_event_id")
    if event:
        if not isinstance(event, str):
            raise ValueError("Invalid provider calendar identity")
        keys.add(("event", str(meeting.get("provider_calendar_type") or ""), event))
    return keys


def verified_esther_qa(tracked: dict[str, Any] | None) -> bool:
    """Classify only evidence already resolved against the exact meeting chain."""
    return bool(tracked and tracked.get("original_qa_marker") is True
                and tracked.get("attribution_source") == "calendly_utm"
                and tracked.get("original_setter_id") == "user_UPyg3oI9KcAWam5xykLT7YmzrbIWri8vHXLYNherkwZ")


def repeat_exempt(candidate: dict[str, Any], meeting: dict[str, Any], history: list[dict[str, Any]]) -> bool:
    """Apply dated setter exceptions while preserving the shared clock."""
    if candidate.get("bucket") != "Lane 2":
        return False
    if not candidate.get("qa_booking"):
        rule = next((rule for rule in RULES["title_rules"] if rule["key"] == candidate.get("rule")), None)
        if not rule:
            return False
        policy = RULES.get("repeat_exemptions", {}).get(rule.get("setter_user_id"))
        if not policy:
            return False
        eligible_rules = policy.get("title_rule_keys")
        if eligible_rules is not None and rule["key"] not in eligible_rules:
            return False
    else:
        policy = {"effective_booked_at": "2026-12-01T00:00:00Z"}
    if EXPLICIT_FOLLOWUP.search(str(meeting.get("title") or "")):
        return False
    booked = parse_time(meeting.get("date_created"))
    if not booked or booked < parse_time(policy["effective_booked_at"]):
        return False
    keys = calendar_keys(meeting)
    for prior in history:
        if prior.get("id") == meeting.get("id"):
            continue
        previous = parse_time(prior.get("date_created"))
        if previous and (previous, str(prior.get("id") or "")) < (booked, str(meeting.get("id") or "")):
            if keys & calendar_keys(prior):
                return False
    return True


def choose_bucket_credits(
    candidate_rows: list[dict[str, Any]], all_meetings: list[dict[str, Any]], outcomes: dict[str, str]
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    by_lead_all: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for meeting in all_meetings:
        if meeting.get("lead_id"):
            by_lead_all[str(meeting["lead_id"])].append(meeting)
    candidates_by_lead: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in candidate_rows:
        if row["bucket"] in {"Lane 2", "Social DMs"} or row["rule"] == MIKE_DIRECT_RULE:
            candidates_by_lead[row["lead_id"]].append(row)
    suppressed: Counter[str] = Counter()
    chosen_ids: set[str] = set()
    for lead_id, rows in candidates_by_lead.items():
        events = [
            meeting for meeting in by_lead_all.get(lead_id, [])
            if not cancellation(meeting, outcomes.get(str(meeting.get("outcome_id")) or "", ""))
            and parse_time(meeting.get("starts_at")) is not None
        ]
        # A qualifying episode is anchored by any non-canceled scheduled meeting.
        # The first qualifying title in each episode earns the single bucket credit.
        ordered = sorted(events, key=lambda item: (parse_time(item.get("starts_at")), parse_time(item.get("date_created")) or datetime.max.replace(tzinfo=UTC), str(item.get("id") or "")))
        last_meeting_start: datetime | None = None
        for event in ordered:
            start = parse_time(event.get("starts_at"))
            if start is None:
                continue
            candidate = next((row for row in rows if row["meeting_id"] == event.get("id")), None)
            if last_meeting_start is not None and start - last_meeting_start <= REPEAT_WINDOW:
                if candidate:
                    if repeat_exempt(candidate, event, events):
                        chosen_ids.add(candidate["meeting_id"])
                    else:
                        suppressed["within_30_day_episode"] += 1
                last_meeting_start = start
                continue
            last_meeting_start = start
            if candidate:
                chosen_ids.add(candidate["meeting_id"])
        # Every non-canceled scheduled meeting advances the lead's 30-day clock,
        # even when its title does not earn a first-call credit.
    counted = [
        row for row in candidate_rows
        if (row["bucket"] == "Marketing" and row["rule"] != MIKE_DIRECT_RULE) or row["meeting_id"] in chosen_ids
    ]
    return counted, dict(suppressed)


def fetch_created_leads(reader: CloseReader, start_date: date, as_of: datetime) -> list[dict[str, Any]]:
    start_utc, end_utc = utc_window(start_date, as_of)
    query = f'date_created >= "{start_utc}" AND date_created <= "{end_utc}"'
    fields = f"id,display_name,date_created,status_id,status_label,custom.{RULES['lead_fields']['funnel']},custom.{RULES['lead_fields']['setter_name']},custom.{QUALIFIED_FIELD},custom.{RULES['lead_fields']['offer']},custom.{PROGRAM_TIER_FIELD}"
    fields += f",custom.{VENDHUB_PLAN_FIELD},custom.{LEAD_OWNER_FIELD},custom.{RULES['lead_fields']['original_source']}"
    import_field_id = WESCALE_PARTNER_IMPORT["lead_field_id"]
    fields += f",custom.{import_field_id}"
    rows = reader.pages("lead/", {"query": query, "_fields": fields})
    return [row for row in rows if custom(row, import_field_id) != WESCALE_PARTNER_IMPORT["lead_field_value"]]


def fetch_won_opportunities(reader: CloseReader, start_date: date, as_of: datetime) -> list[dict[str, Any]]:
    start = datetime.combine(start_date, day_time.min, tzinfo=PACIFIC).date().isoformat()
    end = (as_of.astimezone(PACIFIC) - timedelta(microseconds=1)).date().isoformat()
    rows = reader.pages("opportunity/", {
        "status_type": "won", "date_won__gte": start, "date_won__lte": end,
        "_fields": "id,lead_id,value,date_won,user_id,currency,pipeline_id,status_id",
    })
    # Filter by opportunity before attributing wins to the lead's acquisition source.
    return [
        row for row in rows
        if row.get("pipeline_id") != WESCALE_PARTNER_IMPORT["pipeline_id"]
        and row.get("status_id") != WESCALE_PARTNER_IMPORT["won_status_id"]
    ]


def reportable_won_opportunities(opportunities):
    excluded_closers = set(RULES.get("excluded_closers", []))
    for row in opportunities:
        currency = str(row.get("currency") or "").strip().upper()
        if row.get("lead_id") and row.get("user_id") not in excluded_closers and currency in {"", "USD"}:
            yield row


def yes(value: Any) -> bool:
    return normalized(value) in {"yes", "true", "1"}


def safe_money(raw: Any) -> float:
    try:
        # Close values are cents in the established MTD reader.
        return float(str(raw).split()[0].replace(",", "").replace("$", "")) / 100
    except (ValueError, TypeError, IndexError):
        return 0.0


def won_setter(opportunity: dict[str, Any], lead: dict[str, Any]) -> str:
    """Apply the reviewed Solstice setter credit for Travis's won opportunity."""
    if (opportunity.get("id") == "oppo_wqNWF5184LxZM6zGXEK3AQuygg5AP6Ag7VccxkmB0nW"
            and opportunity.get("lead_id") == "lead_fUFzeyooWCodMmEiBoIeeNI4E5r0CKK5NBqiPtZiOP5"):
        return "Elias Arosemena"
    return lead.get("setter_name") or "Marketing / Unassigned"


def build_dataset(reader: CloseReader, as_of: datetime | None = None,
                  start_date: date | None = None, *, include_live_transfers: bool = False,
                  evidence_cutoff: datetime | None = None,
                  offer_scope_start: date | None = None,
                  shared_closer_ids: frozenset[str] = frozenset()) -> dict[str, Any]:
    as_of = as_of or datetime.now(PACIFIC)
    if as_of.tzinfo is None:
        raise ValueError("The source cutoff must include a timezone")
    as_of = as_of.astimezone(PACIFIC)
    start_date = start_date or as_of.date().replace(day=1)
    if datetime.combine(start_date, day_time.min, tzinfo=PACIFIC) >= as_of:
        raise ValueError("The report start must precede its exclusive cutoff")
    start_utc, end_utc = utc_window(start_date, as_of)
    start_bound = datetime.fromisoformat(start_utc.replace("Z", "+00:00"))
    end_bound = as_of.astimezone(UTC)
    if evidence_cutoff is not None and (evidence_cutoff.utcoffset() is None or evidence_cutoff < end_bound):
        raise ValueError("Booking evidence must cover the reporting cutoff")
    evidence_cutoff = evidence_cutoff or end_bound
    print("Reading MTD Close meetings (read-only)...", flush=True)
    mtd_meetings = reader.meetings_created_in_window(start_utc, end_utc)
    mtd_meetings = [
        meeting for meeting in mtd_meetings
        if (created := parse_time(meeting.get("date_created"))) is not None
        and start_bound <= created < end_bound
    ]
    outcomes = {str(item.get("id")): str(item.get("label") or item.get("name") or "") for item in reader.pages("outcome/")}
    from lane2_mtd_shared_source import read_shared_bookings
    from reviewed_lane2_appointments import include_reviewed_setters, closer_for_reviewed_appointment
    read_candidate_lead = lambda identity: fetch_lead(reader, identity)
    source = read_shared_bookings(mtd_meetings, end_bound, read_candidate_lead)
    source = include_reviewed_setters(source, mtd_meetings, evidence_cutoff, read_candidate_lead)
    shared_decisions = {row["id"]: source.resolve(row) for row in mtd_meetings
                        if row.get("id") in source.by_meeting}

    def booked_bucket(meeting):
        decision, hold = shared_decisions.get(meeting["id"], (None, None))
        if decision:
            return "Lane 2"
        return "" if hold else preliminary_bucket(meeting)

    candidate_meetings = [
        meeting for meeting in mtd_meetings
        if meeting.get("lead_id")
        and is_current_active(meeting)
        and not cancellation(meeting, outcomes.get(str(meeting.get("outcome_id") or ""), ""))
        and parse_time(meeting.get("starts_at")) is not None
        and booked_bucket(meeting)
    ]
    history_lead_ids = {
        str(row["lead_id"]) for row in candidate_meetings
        if booked_bucket(row) in {"Lane 2", "Social DMs"} or mike_vphq_title_rule(row) == MIKE_DIRECT_RULE
    }
    print(f"Candidate first-call meetings: {len(candidate_meetings)}; reading histories for {len(history_lead_ids)} Lane 2/Social DM leads...", flush=True)
    meeting_history = reader.meeting_history_for_leads(history_lead_ids)
    leads_created = fetch_created_leads(reader, start_date, as_of)
    leads_created = [
        lead for lead in leads_created
        if (created := parse_time(lead.get("date_created"))) is not None
        and start_bound <= created < end_bound
    ]
    excluded_lead_statuses = set(RULES.get("excluded_lead_status_ids", []))
    leads_created = [row for row in leads_created if row.get("status_id") not in excluded_lead_statuses
                     and vp_business_line(custom(row, RULES["lead_fields"]["offer"]))]
    won = fetch_won_opportunities(reader, start_date, as_of)
    lead_ids = {str(m["lead_id"]) for m in candidate_meetings}
    lead_ids.update(str(l["id"]) for l in leads_created if l.get("id"))
    lead_ids.update(str(row["lead_id"]) for row in won if row.get("lead_id"))
    lead_cache: dict[str, dict[str, Any]] = {str(row["id"]): request_fields(row) for row in leads_created if row.get("id")}
    missing = sorted(lead_ids - lead_cache.keys())
    print(f"Reading lead details for {len(missing)} booking leads...", flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        for result in pool.map(lambda lid: fetch_lead(reader, lid), missing):
            lead_cache[str(result["id"])] = result
    created_by_id = {str(row["id"]): lead_cache[str(row["id"])] for row in leads_created if row.get("id")}
    candidate_lead_ids = {str(row["lead_id"]) for row in candidate_meetings}
    won_lead_ids = {str(row["lead_id"]) for row in won if row.get("lead_id")}
    # Created leads with no recognized origin use the same all-contact fallback
    # as booked/won leads. Known origins are authoritative and need no extra read.
    # Date-filtering contacts would miss contacts moved from older leads.
    unresolved_created_ids = {lead_id for lead_id, lead in created_by_id.items()
                              if source_resolve(lead, [])[0] == "Unknown (Needs Review)"}
    contact_ids = candidate_lead_ids | won_lead_ids | unresolved_created_ids
    contact_cache: dict[str, list[dict[str, Any]]] = defaultdict(list)
    print(f"Reading contact attribution for {len(contact_ids)} created, booked, or won leads...", flush=True)
    if contact_ids:
        with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            for lead_id, contacts in zip(sorted(contact_ids), pool.map(lambda lid: fetch_contacts(reader, lid), sorted(contact_ids))):
                contact_cache[lead_id] = contacts

    from vp_booking_history import active_history, reviewed_booking_date

    candidate_rows: list[dict[str, Any]] = []
    calendar_closers = shared_closer_ids | {MIKE_VPHQ_CLOSER_ID}
    for meeting in candidate_meetings:
        lead_id = str(meeting["lead_id"])
        lead = lead_cache[lead_id]
        status = normalized(meeting.get("status"))
        outcome = outcomes.get(str(meeting.get("outcome_id") or ""), "")
        if cancellation(meeting, outcome) or not is_current_active(meeting):
            continue
        booked_at = parse_time(meeting.get("date_created"))
        starts_at = parse_time(meeting.get("starts_at"))
        if not booked_at or not starts_at:
            continue
        lead_for_title = {**lead, "contacts": contact_cache[lead_id]}
        tracked, _ = shared_decisions.get(meeting["id"], (None, None))
        if tracked:
            bucket, setter, rule = "Lane 2", tracked["original_setter_name"], SHARED_BOOKING_RULE
            booked_at = parse_time(tracked["original_booked_at"])
        else:
            booked_at = reviewed_booking_date(RULES, str(meeting["id"]), booked_at, parse_time)
            bucket, setter, rule = title_bucket(meeting, lead_for_title)
        if not bucket or booked_at is None or not start_bound <= booked_at < end_bound:
            continue
        campaign, content = contact_utm(contact_cache[lead_id])
        channel, source_basis = source_resolve(lead, contact_cache[lead_id])
        attribution_status, attribution_reason = attribution_review(lead, contact_cache[lead_id])
        candidate_rows.append({
            "meeting_id": str(meeting["id"]), "lead_id": lead_id,
            "lead_name": lead.get("display_name") or "Unknown lead", "title": meeting.get("title") or "",
            "booked_at": booked_at.isoformat(), "booked_date_pt": booked_at.astimezone(PACIFIC).date().isoformat(),
            "starts_at": starts_at.isoformat(), "scheduled_date_pt": starts_at.astimezone(PACIFIC).date().isoformat(),
            "status": status, "outcome": outcome or "No outcome", "bucket": bucket,
            "setter": setter or ("Marketing" if bucket == "Marketing" else "Unassigned"),
            "rule": rule or "", "channel": channel, "source_basis": source_basis,
            "qa_booking": verified_esther_qa(tracked),
            "attribution_status": attribution_status, "attribution_reason": attribution_reason,
            "utm_campaign": campaign, "utm_content": content,
            "close_url": f"https://app.close.com/lead/{lead_id}/",
            "showed": normalized(outcome) == "completed",
            "qualified": yes(lead.get("qualified")),
            "lead_status_id": lead.get("status_id"),
            "lead_status_label": lead.get("status_label"),
            "owner": lead.get("lead_owner"),
            "lead_owner": lead.get("lead_owner"),
            "appointment_closer": closer_for_reviewed_appointment(meeting, tracked, evidence_cutoff, calendar_closers)
                                  or meeting.get("user_id"),
            "business_line": lead.get("business_line"),
        })
    counted, suppressions = choose_bucket_credits(candidate_rows, meeting_history, outcomes)
    users = {row["id"]: " ".join(filter(None, [row.get("first_name"), row.get("last_name")]))
             for row in reader.pages("user/")}
    approved_closers = {identity for identity, name in users.items() if name in VP_BOOKING_CLOSERS}
    for row in candidate_rows:
        review = RULES.get("reviewed_calendar_closers", {}).get(row["meeting_id"])
        if review and row["bucket"] == "Lane 2":
            # Weekly metrics share the joint publisher's accepted evidence
            # snapshot. The period still filters which bookings are counted.
            row["appointment_closer"] = reviewed_calendar_closer(
                reader, row["meeting_id"], review, evidence_cutoff, approved_closers, parse_time,
            )
    policy = active_history(reader, candidate_rows, counted, users, RULES, LEAD_OWNER_FIELD, as_of, parse_time)
    # Appointment history can reach into an earlier month. Apply the offer
    # policy for the period this report presents.
    if (offer_scope_start or start_date).month != as_of.month:
        for row in candidate_rows:
            if row['bucket'] in {'Lane 2', 'Social DMs'}:
                row['business_line'] = policy.offer_at_booking(row)
    meeting_history = [meeting for meeting in meeting_history
                       if not cancellation(meeting, outcomes.get(str(meeting.get('outcome_id') or ''), ''))]
    counted = policy.apply_reassignments(candidate_rows, meeting_history, counted, as_of,
                                           reader=reader, rules=RULES, calendar_keys=calendar_keys)
    before_scope_count = len(counted)
    counted = vp_appointment_bookings(counted, users, shared_closer_ids=shared_closer_ids)

    if include_live_transfers:
        transfers = reviewed_transfer_rows(reader, RULES, start_bound, end_bound,
                                           outcomes, cancellation, users, parse_time)
        transfers += future_transfer_rows(reader, RULES, start_bound, end_bound,
                                          outcomes, cancellation, users, approved_closers, parse_time)
        for transfer in transfers:
            lead_id = transfer["lead_id"]
            if any(row["meeting_id"] == transfer["call_id"] for row in counted):
                raise ValueError("Reviewed Live Transfer identity collides with a booking")
            lead = lead_cache.get(lead_id) or fetch_lead(reader, lead_id)
            contacts = contact_cache[lead_id] if lead_id in contact_cache else fetch_contacts(reader, lead_id)
            channel, source_basis = source_resolve(lead, contacts)
            attribution_status, attribution_reason = attribution_review(lead, contacts)
            campaign, content = contact_utm(contacts)
            booked = transfer["booked_at"]
            row = {
                "meeting_id": transfer["call_id"], "booking_kind": BOOKING_KIND,
                "lead_id": lead_id, "lead_name": lead["display_name"], "title": "Live Transfer",
                "booked_at": booked.isoformat(), "booked_date_pt": booked.astimezone(PACIFIC).date().isoformat(),
                "starts_at": None, "scheduled_date_pt": None,
                "status": "published", "outcome": transfer.get("consultation_outcome", "Not completed"),
                "bucket": "Lane 2",
                "setter": transfer["setter"], "rule": "reviewed_live_transfer",
                "channel": channel, "source_basis": source_basis, "attribution_status": attribution_status,
                "attribution_reason": attribution_reason, "utm_campaign": campaign, "utm_content": content,
                "close_url": f"https://app.close.com/lead/{lead_id}/",
                "showed": False, "qualified": False,
                "lead_owner": lead.get("lead_owner"), "appointment_closer": transfer["closer_id"],
                "business_line": lead.get("business_line"),
            }
            booking = vp_appointment_bookings([row], users)
            if not booking:
                raise ValueError("Reviewed Live Transfer is outside the VP closer scope")
            counted.extend(booking)

    channel_rows: dict[str, dict[str, Any]] = defaultdict(lambda: {
        "leads_created": 0, "bookings": 0, "marketing": 0, "lane2": 0, "social_dms": 0, "qa_bookings": 0,
        "showed": 0, "qualified_leads": set(), "closed_won": 0, "revenue": 0.0, "drilldowns": {},
        "unrecoverable_leads": set(), "unrecoverable_reasons": defaultdict(set),
    })
    for lead in leads_created:
        lead_id = str(lead.get("id") or "")
        if not lead_id:
            continue
        channel, _ = source_resolve(lead_cache.get(lead_id, request_fields(lead)), contact_cache.get(lead_id, []))
        channel_rows[channel]["leads_created"] += 1
    for row in counted:
        entry = channel_rows[row["channel"]]
        if row.get("attribution_status") == "unrecoverable_under_v2_rules":
            entry["unrecoverable_leads"].add(row["lead_id"])
            entry["unrecoverable_reasons"][row["attribution_reason"]].add(row["lead_id"])
        entry["bookings"] += 1
        entry["qa_bookings"] += int(row.get("qa_booking") is True)
        entry[{"Marketing": "marketing", "Lane 2": "lane2", "Social DMs": "social_dms"}[row["bucket"]]] += 1
        entry["showed"] += int(row["showed"])
        if row["qualified"]:
            entry["qualified_leads"].add(row["lead_id"])
        campaign_key = row["utm_campaign"]
        content_key = row["utm_content"]
        drilldown = entry["drilldowns"].setdefault(campaign_key, {})
        details = drilldown.setdefault(content_key, {"bookings": 0, "marketing": 0, "lane2": 0, "social_dms": 0, "showed": 0, "rows": []})
        details["bookings"] += 1
        details[{"Marketing": "marketing", "Lane 2": "lane2", "Social DMs": "social_dms"}[row["bucket"]]] += 1
        details["showed"] += int(row["showed"])
        details["rows"].append(row)

    vendhub_arr = 0.0
    accepted_won = []
    for opportunity in reportable_won_opportunities(won):
        lead_id = str(opportunity["lead_id"])
        lead = lead_cache.get(lead_id)
        if not lead:
            lead = fetch_lead(reader, lead_id)
            lead_cache[lead_id] = lead
            if not recognized_lead_source(lead):
                contact_cache[lead_id] = fetch_contacts(reader, lead_id)
        channel, _ = source_resolve(lead, contact_cache.get(lead_id, []))
        channel_rows[channel]["closed_won"] += 1
        value = safe_money(opportunity.get("value"))
        channel_rows[channel]["revenue"] += value
        tier = lead.get("program_tier")
        vendhub_arr += value if tier in VENDHUB_ONLY_TIERS else ARR_BY_TIER.get(tier, 0.0)
        campaign, content = contact_utm(contact_cache.get(lead_id, []))
        plan = lead.get("vendhub_plan")
        accepted_won.append({
            "lead_id": lead_id, "opportunity_id": opportunity.get("id"),
            "lead_name": lead.get("display_name") or "Unknown lead",
            "lead_qualified": yes(lead.get("qualified")),
            "date_won": opportunity.get("date_won"),
            "channel": channel, "revenue": value,
            "utm_campaign": campaign, "utm_content": content,
            "package": (tier or "Unknown") + (f" · {plan}" if plan else ""),
            "setter": won_setter(opportunity, lead),
            # Display this reviewed win once, under its verified setter; retain its
            # original campaign on the private source row for auditability.
            "setter_display_credit": (opportunity.get("id") == "oppo_wqNWF5184LxZM6zGXEK3AQuygg5AP6Ag7VccxkmB0nW"
                                      and lead_id == "lead_fUFzeyooWCodMmEiBoIeeNI4E5r0CKK5NBqiPtZiOP5"),
            "owner": opportunity.get("user_id"),
        })

    output_rows = []
    for channel, entry in sorted(channel_rows.items(), key=lambda item: (-item[1]["bookings"], item[0])):
        entry["qualified"] = len(entry.pop("qualified_leads"))
        entry["unrecoverable_booked_leads"] = len(entry.pop("unrecoverable_leads"))
        entry["unrecoverable_reason_counts"] = {
            reason: len(lead_ids) for reason, lead_ids in entry.pop("unrecoverable_reasons").items()
        }
        entry["drilldowns"] = [
            {"campaign": campaign, "content": content_rows}
            for campaign, content_rows in sorted(entry["drilldowns"].items(), key=lambda item: (-sum(x["bookings"] for x in item[1].values()), item[0]))
        ]
        for group in entry["drilldowns"]:
            group["content"] = [
                {"name": content, **details}
                for content, details in sorted(group["content"].items(), key=lambda item: (-item[1]["bookings"], item[0]))
            ]
        output_rows.append({"channel": channel, **entry})
    totals = {key: sum(row[key] for row in output_rows) for key in ("leads_created", "bookings", "marketing", "lane2", "social_dms", "qa_bookings", "showed", "qualified", "closed_won", "revenue")}
    # These rollups consume the already-selected credits and won cohort above.
    breakdowns = build_breakdowns(counted, accepted_won, users, appointment_qualification=True)
    return {
        "generated_at": as_of.isoformat(), "cutoff_pt": as_of.strftime("%b %-d, %Y %I:%M %p PT"),
        "source_cutoff": as_of.isoformat(),
        "period": f"{start_date.isoformat()} through {(as_of - timedelta(microseconds=1)).date().isoformat()} PT",
        "vendhub_arr": vendhub_arr,
        "breakdowns": breakdowns,
        "rules_version": RULES["version"], "mtd_meetings_scanned": len(mtd_meetings),
        "booking_scope": APPOINTMENT_BOOKING_SCOPE,
        "excluded_scope_bookings": before_scope_count - len(counted),
        "meeting_history_rows_loaded": len(meeting_history),
        "candidate_meetings": len(candidate_rows),
        "counted_meetings": sum(row.get("booking_kind") != BOOKING_KIND for row in counted),
        "excluded_repeat_candidates": suppressions.get("within_30_day_episode", 0),
        "lead_source_note": "Lead-created total is complete. Source by channel uses the lead's Close funnel when recognized; contact UTM fallback is loaded for booked and won leads, so unbooked leads without a recognized funnel appear as Unknown (Needs Review). Booking campaign/content drilldowns use contact UTM data.",
        "attribution_reviewed_at": as_of.isoformat(),
        "rows": counted, "channels": output_rows, "totals": totals, "won_rows": accepted_won,
    }


def main() -> int:
    try:
        parser = argparse.ArgumentParser(description="Build the local MTD V2 shadow preview")
        parser.add_argument("--reuse-existing-data", action="store_true", help="Render the local preview from the last saved data.json without pulling Close")
        parser.add_argument("--as-of", help="Use an explicit ISO timestamp as the source cutoff")
        args = parser.parse_args()
        data_path = ROOT / "public" / "data.json"
        if args.reuse_existing_data:
            if not data_path.exists():
                raise RuntimeError("No existing public/data.json snapshot is available")
            data = json.loads(data_path.read_text())
        else:
            reader = CloseReader(load_api_key())
            as_of = datetime.fromisoformat(args.as_of) if args.as_of else None
            data = build_dataset(reader, as_of)
        output = ROOT / "public" / "data.json"
        serialized = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        output.write_text(serialized + "\n")
        from publish_shadow import public_data, render_report
        render_report(public_data(output), ROOT / "public" / "index.html")
        print(f"Built local V2 shadow preview: {ROOT / 'public' / 'index.html'}")
        print("Totals: " + json.dumps(data["totals"], sort_keys=True))
        print(f"Counted {data['counted_meetings']} qualifying first-call credits; no review rows emitted.")
        return 0
    except Exception as exc:
        print(f"V2 build failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
