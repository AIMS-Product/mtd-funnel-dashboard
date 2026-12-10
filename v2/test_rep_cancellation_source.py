from datetime import datetime
from unittest import TestCase
from unittest.mock import patch

from lane2_booking_evidence import BookingEvidence
from rep_cancellation_source import canceled_first_calls


class RepCancellationTests(TestCase):
    def test_canceled_original_slots_exclude_reschedules_followups_and_replacements(self):
        start = '2026-12-02T10:00:00-08:00'
        canceled = dict(starts_at=start, date_created='2026-12-01T00:00:00-08:00', user_id='rep',
                        status='canceled', outcome_id='canceled', title='Canceled: First Sales Call')

        class Reader:
            cutoff = datetime.fromisoformat('2026-12-03T00:00:00-08:00')
            user_map = {'rep': 'Joe Dysert'}
            meetings = [
                {**canceled, 'id':'a', 'lead_id':'duplicate'},
                {**canceled, 'id':'b', 'lead_id':'duplicate'},
                {**canceled, 'id':'c', 'lead_id':'replaced'},
                {**canceled, 'id':'d', 'lead_id':'moved', 'outcome_id':'moved'},
                {**canceled, 'id':'e', 'lead_id':'followup', 'title':'Canceled: Follow-up'},
                {**canceled, 'id':'f', 'lead_id':'outside', 'user_id':'other'},
            ]

            def pages(self, endpoint):
                return [{'id':'canceled', 'name':'Cancelled'}, {'id':'moved', 'name':'Rescheduled'}]

        with (patch('rep_cancellation_source.read_shared_bookings', return_value=BookingEvidence(())),
              patch('rep_cancellation_source.build.preliminary_bucket', side_effect=lambda row: '' if 'Follow-up' in row['title'] else 'Marketing'),
              patch('rep_cancellation_source.build.title_bucket', return_value=('Marketing', None, 'new_call_pattern')),
              patch('rep_cancellation_source.build.fetch_lead', return_value={'business_line':'Vendingpreneurs (VP)'}),
              patch('rep_cancellation_source.build.fetch_contacts', return_value=[])):
            rows = canceled_first_calls(Reader(), [{'lead_id':'replaced', 'starts_at':start}],
                                        datetime.fromisoformat('2026-12-01T00:00:00-08:00'), frozenset({'rep'}))
        self.assertEqual([row['lead_id'] for row in rows], ['duplicate'])
