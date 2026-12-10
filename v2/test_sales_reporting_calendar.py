from datetime import date, datetime
import unittest

from reporting import report_periods
from sales_reporting_calendar import week_end, week_start


class SalesReportingCalendarTests(unittest.TestCase):
    def test_preserves_the_last_completed_monday_week_and_bridges_the_remaining_days(self):
        weeks = {
            period.start: period.end for period in report_periods(datetime.fromisoformat("2026-11-28T00:00:00-08:00"))
            if period.kind == "week"
        }
        self.assertEqual(weeks[date(2026, 11, 16)], date(2026, 11, 23))
        self.assertEqual(weeks[date(2026, 11, 23)], date(2026, 11, 27))
        self.assertEqual(weeks[date(2026, 11, 27)], date(2026, 12, 4))

    def test_views_cap_active_weeks_and_freeze_at_pacific_friday_midnight(self):
        just_before = datetime.fromisoformat("2026-12-04T07:59:59+00:00")
        first_week = next(period for period in report_periods(just_before) if period.key == "week-2026-11-27")
        self.assertFalse(first_week.view(just_before)["frozen"])
        self.assertEqual(first_week.view(just_before)["label"], "Nov 27 – Dec 3, 2026")
        self.assertEqual(first_week.view(just_before)["end"], "2026-12-03")
        boundary = datetime.fromisoformat("2026-12-04T08:00:00+00:00")
        self.assertTrue(first_week.view(boundary)["frozen"])
        self.assertEqual(first_week.cutoff(boundary).isoformat(), "2026-12-04T00:00:00-08:00")

    def test_calendar_weeks_keep_friday_boundaries_across_dst(self):
        self.assertEqual(week_start(date(2027, 3, 18)), date(2027, 3, 12))
        self.assertEqual(week_end(date(2027, 3, 12)), date(2027, 3, 19))
        cutoff = datetime.fromisoformat("2027-03-19T07:00:00+00:00")
        period = next(period for period in report_periods(cutoff) if period.key == "week-2027-03-12")
        self.assertEqual(period.cutoff(cutoff).isoformat(), "2027-03-19T00:00:00-07:00")
        self.assertTrue(period.view(cutoff)["frozen"])
