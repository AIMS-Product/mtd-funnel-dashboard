"""Exercise WeScale exclusions through the same Close reads used by MTD V2."""

import unittest
from datetime import date, datetime

from build import (
    PACIFIC,
    PROGRAM_TIER_FIELD,
    RULES,
    WESCALE_PARTNER_IMPORT,
    build_dataset,
    fetch_won_opportunities,
)


class CloseFixture:
    def __init__(self, leads, opportunities):
        self.leads = leads
        self.opportunities = opportunities
        self.fields = {}

    def pages(self, endpoint, params=None):
        if endpoint in {"lead/", "opportunity/"}:
            self.fields[endpoint] = params["_fields"].split(",")
        if endpoint == "lead/":
            return self.leads
        if endpoint == "opportunity/":
            return self.opportunities
        return []

    def meetings_created_in_window(self, *_):
        return []

    def meeting_history_for_leads(self, _):
        return []


class WeScalePartnerImportTests(unittest.TestCase):
    start = date(2026, 12, 1)
    cutoff = datetime(2026, 12, 3, 12, tzinfo=PACIFIC)

    def setUp(self):
        self.lead = {
            "id": "lead_shared",
            "date_created": "2026-12-01T18:00:00Z",
            f"custom.{RULES['lead_fields']['offer']}": "Vendingpreneurs (VP)",
            f"custom.{RULES['lead_fields']['funnel']}": "YouTube",
            f"custom.{PROGRAM_TIER_FIELD}": "Bronze - $5,997",
        }
        self.internal_win = {
            "id": "oppo_internal",
            "lead_id": self.lead["id"],
            "user_id": "user_closer",
            "status_id": "stat_internal",
            "pipeline_id": "pipe_internal",
            "date_won": "2026-12-02",
            "currency": "USD",
            "value": 599700,
        }

    def test_partner_input_does_not_change_internal_mtd_totals_or_drilldowns(self):
        expected = build_dataset(CloseFixture([self.lead], [self.internal_win]), self.cutoff, self.start)
        import_field = WESCALE_PARTNER_IMPORT["lead_field_id"]
        import_value = WESCALE_PARTNER_IMPORT["lead_field_value"]
        for fields in ({f"custom.{import_field}": import_value}, {"custom": {import_field: import_value}}):
            with self.subTest(fields=fields):
                new_buyer = {**self.lead, "id": "lead_partner", **fields}
                partner_win = {
                    **self.internal_win,
                    "id": "oppo_partner",
                    "pipeline_id": WESCALE_PARTNER_IMPORT["pipeline_id"],
                    "date_won": "2026-12-01",
                    "value": 1499700,
                }
                new_buyer_win = {**partner_win, "id": "oppo_new_partner", "lead_id": new_buyer["id"]}
                reader = CloseFixture([self.lead, new_buyer],
                                      [partner_win, self.internal_win, new_buyer_win])
                report = build_dataset(reader, self.cutoff, self.start)
                self.assertIn(f"custom.{import_field}", reader.fields["lead/"])
                self.assertEqual(report["totals"]["leads_created"], 1)
                self.assertEqual(report["totals"]["closed_won"], 1)
                self.assertEqual(report["totals"]["revenue"], 5997)
                for key in ("totals", "vendhub_arr", "won_rows", "breakdowns"):
                    self.assertEqual(report[key], expected[key], key)

    def test_won_read_excludes_exact_stage_and_preserves_older_identity_shapes(self):
        stage_only = {
            **self.internal_win, "id": "oppo_partner_stage", "pipeline_id": None,
            "status_id": WESCALE_PARTNER_IMPORT["won_status_id"],
        }
        older_internal = {**self.internal_win, "id": "oppo_older", "pipeline_id": None, "status_id": None}
        reader = CloseFixture([], [stage_only, older_internal, self.internal_win])
        result = fetch_won_opportunities(reader, self.start, self.cutoff)
        self.assertEqual(result, [older_internal, self.internal_win])
        self.assertTrue({"pipeline_id", "status_id"} <= set(reader.fields["opportunity/"]))


if __name__ == "__main__":
    unittest.main()
