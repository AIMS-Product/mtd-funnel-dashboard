import unittest
from datetime import datetime, timezone

from outcome_core import ReportingReader


class ReportingCloserNamesTests(unittest.TestCase):
    def reader(self):
        rows = [
            {'id':'user_current','first_name':'','last_name':''},
            {'id':'user_previous','first_name':'Example','last_name':'Closer'},
            {'id':'user_named','first_name':'Existing','last_name':'Name'},
            {'id':'user_other','first_name':'','last_name':''},
        ]

        def read(endpoint, _params):
            self.assertEqual(endpoint, 'user/')
            return {'data': rows, 'has_more': False}

        return ReportingReader(read,'2026-12-01',datetime(2026,12,7,tzinfo=timezone.utc))

    def test_nameless_linked_closer_uses_roster_name_without_merging_former_account(self):
        reader = self.reader()
        roster = reader.bind_active_closers([
            {'close_user_id':'user_current','name':'Example Closer'},
            {'close_user_id':'user_named','name':'Earlier Name'},
        ])
        self.assertEqual([rep['name'] for rep in roster], ['Example Closer','Existing Name'])
        self.assertEqual(reader.user_map, {
            'user_current':'Example Closer','user_previous':'Example Closer (former Close account)',
            'user_named':'Existing Name','user_other':'',
        })
        self.assertEqual(reader.pages('user/')[0]['first_name'],'Example Closer')
        self.assertEqual(reader.get('user/')['data'][0]['first_name'],'')

    def test_unknown_or_unlabeled_close_id_still_rejects_build(self):
        with self.assertRaisesRegex(ValueError, 'missing from the linked Close'):
            self.reader().bind_active_closers([{'close_user_id':'user_unknown','name':'Example Closer'}])
        with self.assertRaisesRegex(ValueError, 'display name'):
            self.reader().bind_active_closers([{'close_user_id':'user_current','name':'team@example.test'}])
