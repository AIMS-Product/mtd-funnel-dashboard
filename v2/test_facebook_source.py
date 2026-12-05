"""Synthetic Facebook bookings through the MTD V2 source and report builders."""

import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

import build
from publish_shadow import public_data
from reports import funnel_rows


class FacebookSourceTests(unittest.TestCase):
    def test_facebook_contact_fallback_preserves_existing_attribution(self):
        fields = build.RULES['contact_utm_fields']
        organic = {f'custom.{fields["source"]}': 'facebook', f'custom.{fields["medium"]}': 'organic'}
        malformed = {f'custom.{fields["source"]}': 'facebook?utm_medium=organic'}
        paid = {**organic, f'custom.{fields["medium"]}': 'paid_social'}
        self.assertEqual(build.source_resolve({}, [organic]), ('Facebook', 'contact_utm_origin'))
        self.assertEqual(build.source_resolve({}, [malformed]), ('Facebook', 'contact_utm_origin'))
        self.assertEqual(build.source_resolve({}, [paid]), ('Meta Ads', 'contact_utm_origin'))
        self.assertEqual(build.source_resolve({'funnel': 'Facebook'}, [paid]), ('Facebook', 'lead_funnel_origin'))
        self.assertEqual(build.source_resolve({'funnel': 'Meta Ads'}, [organic]), ('Meta Ads', 'lead_funnel_origin'))
        self.assertEqual(build.source_resolve({'original_source': 'YouTube', 'funnel': 'Facebook'}, [organic]), ('YouTube', 'original_source'))
        self.assertEqual(build.attribution_review({}, [organic, paid]), ('unrecoverable_under_v2_rules', 'conflicting_mapped_sources'))

    def test_social_booking_counts_under_facebook_and_paid_booking_under_meta_ads(self):
        rules = build.RULES
        source_fields = rules['contact_utm_fields']
        lead_ids = ('organic_pending', 'organic_synced', 'paid')

        class Reader:
            def meetings_created_in_window(self, *args):
                return [dict(id=f'm_{lead_id}', lead_id=lead_id, user_id='user_vp',
                             title='Vendingpreneurs Consultation Call', status='upcoming',
                             date_created='2026-12-05T17:30:00Z', starts_at='2026-12-06T17:30:00Z')
                        for lead_id in lead_ids]

            def meeting_history_for_leads(self, ids):
                return self.meetings_created_in_window()

            def get(self, endpoint, params=None):
                lead_id = endpoint.split('/')[1]
                funnel = 'Facebook' if lead_id == 'organic_synced' else None
                return {'id': lead_id, f'custom.{rules["lead_fields"]["funnel"]}': funnel}

            def pages(self, endpoint, params=None):
                if endpoint == 'user/':
                    return [dict(id='user_vp', first_name='Luke', last_name='Herman')]
                if endpoint == 'contact/':
                    assert f'custom.{source_fields["medium"]}' in params['_fields']
                    organic = params['lead_id'] != 'paid'
                    return [{f'custom.{source_fields["source"]}': 'facebook',
                             f'custom.{source_fields["medium"]}': 'organic' if organic else 'paid_social',
                             f'custom.{build.UTM_CAMPAIGN_FIELD}': 'vp-facebook-bio' if organic else 'test-paid',
                             f'custom.{build.UTM_CONTENT_FIELD}': 'page-bio-v1' if organic else 'test-ad'}]
                return []

        report = build.build_dataset(Reader(), datetime(2026, 12, 5, 11, tzinfo=build.PACIFIC), date(2026, 12, 1))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'report.json'
            path.write_text(json.dumps(report))
            rows = {row[0]: row for row in funnel_rows(public_data(path))}
        self.assertEqual(rows['Facebook'][2], 2)
        self.assertEqual(rows['Meta Ads'][2], 1)
        self.assertEqual(rows['TOTAL'][2], 3)
