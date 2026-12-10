"""Read cancellation evidence for the Rep Scorecard's first-call denominator."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import re

import build
from aggregates import vp_appointment_bookings
from lane2_mtd_shared_source import read_shared_bookings
from outcome_core import PACIFIC


def canceled_first_calls(reader, scheduled, start, closer_ids):
    labels = {row['id']: build.normalized(row.get('label') or row.get('name'))
              for row in reader.pages('outcome/')}
    active_slots = {(row['lead_id'], build.parse_time(row['starts_at'])) for row in scheduled}
    histories = defaultdict(list)
    candidates = []
    for meeting in reader.meetings:
        lead_id = meeting.get('lead_id')
        starts_at = build.parse_time(meeting.get('starts_at'))
        if not lead_id or starts_at is None:
            continue
        outcome = labels.get(meeting.get('outcome_id'), '')
        status = build.normalized(meeting.get('status'))
        if outcome == 'rescheduled' or status.startswith('rescheduled'):
            continue
        if not build.cancellation(meeting, outcome):
            histories[lead_id].append(meeting)
            continue
        if start <= starts_at < reader.cutoff and meeting.get('user_id') in closer_ids and (lead_id, starts_at) not in active_slots:
            title = re.sub(r'^\s*cancel(?:l)?ed\b[\s:–—-]*', '', meeting.get('title') or '', flags=re.I)
            candidates.append({**meeting, 'title': title})

    if not candidates:
        return []
    evidence = read_shared_bookings(candidates, reader.cutoff.astimezone(build.UTC),
                                    lambda identity: build.fetch_lead(reader, identity))
    users = reader.user_map

    def classify(meeting):
        tracked, hold = evidence.resolve(meeting) if meeting['id'] in evidence.by_meeting else (None, None)
        if hold or (not tracked and not build.preliminary_bucket(meeting)):
            return None
        lead_id = meeting['lead_id']
        lead = build.fetch_lead(reader, lead_id)
        if tracked:
            bucket, rule = 'Lane 2', build.SHARED_BOOKING_RULE
        else:
            bucket, _, rule = build.title_bucket(meeting, {**lead, 'contacts': build.fetch_contacts(reader, lead_id)})
        starts_at = build.parse_time(meeting['starts_at'])
        created = build.parse_time(meeting.get('date_created'))
        if not bucket or not created:
            return None
        row = {'lead_id': lead_id, 'starts_at': starts_at.isoformat(), 'bucket': bucket,
               'rule': rule, 'qa_booking': build.verified_esther_qa(tracked),
               'business_line': lead.get('business_line'), 'appointment_closer': meeting['user_id'],
               'booked_date_pt': created.astimezone(PACIFIC).date().isoformat()}
        history = histories[lead_id]
        if bucket in {'Lane 2', 'Social DMs'} or rule == build.MIKE_DIRECT_RULE:
            repeated = any(build.parse_time(item['starts_at']) < starts_at <=
                           build.parse_time(item['starts_at']) + build.REPEAT_WINDOW for item in history)
            if repeated and not build.repeat_exempt(row, meeting, history):
                return None
        accepted = vp_appointment_bookings([row], users, shared_closer_ids=closer_ids)
        return accepted[0] if accepted else None

    slots = {}
    with ThreadPoolExecutor(max_workers=build.MAX_WORKERS) as pool:
        for row in pool.map(classify, sorted(candidates, key=lambda item: item['id'])):
            if row:
                slots.setdefault((row['lead_id'], build.parse_time(row['starts_at'])), row)
    return list(slots.values())
