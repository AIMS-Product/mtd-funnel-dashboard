"""Consume an admitted Lane 2 evidence snapshot by exact Close activity identity."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import datetime

SCHEMA_VERSION = "lane2.booking_evidence.preview.v1"
CONSUMER_RULE_VERSION = "lane2.booking_evidence.consumer.v1"
VERIFIED_SOURCES = frozenset({"calendly_utm", "calendar_creator", "reviewed_close_activity"})
INACTIVE_STATUS_PREFIXES = ("canceled", "cancelled", "declined", "rescheduled")


def instant(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return timestamp if timestamp.tzinfo is not None else None


def inactive_close_meeting(meeting: Mapping) -> bool:
    return str(meeting.get("status") or "").strip().lower().startswith(INACTIVE_STATUS_PREFIXES)


class BookingEvidence:
    """Index one tenant-scoped, complete preview snapshot from the evidence resolver."""

    def __init__(self, rows: Iterable[Mapping]):
        self.by_meeting = defaultdict(list)
        self.by_chain = defaultdict(list)
        self.rows = []
        seen = {}
        for source_row in rows:
            row = dict(source_row)
            booking_id = row.get("booking_id")
            if (row.get("schema_version") != SCHEMA_VERSION or not booking_id
                    or row.get("decision") not in {"legacy", "review", "verified"}):
                raise ValueError("Invalid Lane 2 evidence envelope")
            if booking_id in seen:
                if seen[booking_id] != row:
                    raise ValueError(f"Conflicting evidence revisions for {booking_id}")
                continue
            seen[booking_id] = row
            self.rows.append(row)
            if row["decision"] == "legacy":
                continue
            if row.get("close_meeting_id"):
                self.by_meeting[row["close_meeting_id"]].append(row)
            if row.get("original_booking_id"):
                self.by_chain[row["original_booking_id"]].append(row)
        self.protected_leads = frozenset(
            row["close_lead_id"] for row in self.rows
            if row["decision"] != "legacy" and row.get("close_lead_id")
        )

    def resolve(self, meeting: Mapping) -> tuple[dict | None, str | None]:
        """Return current verified credit, a reason to withhold it, or legacy routing."""
        rows = self.by_meeting.get(meeting.get("id"))
        if not rows:
            return None, None
        if len(rows) != 1:
            return None, "conflicting_close_meeting_evidence"
        row = rows[0]
        if not row.get("close_lead_id") or row["close_lead_id"] != meeting.get("lead_id"):
            return None, "close_lead_mismatch"
        if row["decision"] == "review":
            return None, row.get("reason") or "attribution_review"
        if row.get("status") == "canceled":
            return None, "booking_inactive"
        if row.get("status") != "active":
            return None, "booking_status_unknown"
        if inactive_close_meeting(meeting):
            return None, "close_meeting_inactive"
        start = instant(meeting.get("starts_at"))
        if start is None or start != instant(row.get("scheduled_at")):
            return None, "close_scheduled_time_mismatch"
        if not self._verified_chain(row):
            return None, "booking_chain_unverified"
        return row, None

    def _verified_chain(self, row: dict) -> bool:
        chain_id = row.get("original_booking_id")
        chain = self.by_chain.get(chain_id, ())
        original_booked_at = instant(row.get("original_booked_at"))
        if (
            not original_booked_at
            or original_booked_at >= instant(row["scheduled_at"])
            or row.get("attribution_source") not in VERIFIED_SOURCES
            or not str(row.get("original_setter_id") or "").startswith("user_")
            or not all(row.get(key) for key in ("offer", "original_setter_name"))
        ):
            return False
        same_lineage = ("close_lead_id", "offer", "original_setter_id",
                        "original_setter_name", "attribution_source")
        return (
            sum(member.get("status") == "active" for member in chain) == 1
            and any(member["booking_id"] == chain_id for member in chain)
            and all(
                member["decision"] == "verified"
                and len(self.by_meeting.get(member.get("close_meeting_id"), ())) == 1
                and member.get("status") in {"active", "canceled"}
                and instant(member.get("original_booked_at")) == original_booked_at
                and all(member.get(key) == row[key] for key in same_lineage)
                and member.get("original_qa_marker") == row.get("original_qa_marker")
                for member in chain
            )
        )
